"""Talk to a language model. One small client, two kinds of server.

A model is described by a settings file, one per model:

    name: "a local model (8077)"
    provider: openai                 # any server with the common chat-completions interface; or: anthropic
    model: "<the model's name on its server>"
    api_base: http://localhost:8077/v1
    api_key_env: null                # the NAME of an environment variable; the key itself is never in a file
    temperature: 0.0
    max_tokens: 1024
    timeout: 300
    extra:
      request_body: {seed: 42}       # merged into every request

A settings file describes an endpoint that any project may use. The project's setup names the tool and states its
facts.

Every call is written to the access log: which model, the kind of question, how
long it took and how many tokens. The question and the answer are not logged. A caller can keep each request and
reply through `EXCHANGES`.

`choose` asks the model for one tool call, in the standard notation of its server.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import threading
import difflib
import time
import urllib.error
import urllib.request
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chaperone.yaml_lines import read_yaml

from chaperone.connect.access_log import AccessLog
from chaperone.values import DEEPEST, too_deep

# Every setting a model's file may have, and what it is: the file is refused otherwise, so a text such as
# `temperature: "0.5"` is never sent on to the server.
KNOWN = {"name": "text", "provider": "text", "model": "text", "api_base": "text or null", "api_key_env": "text or null",
         "temperature": "a number", "max_tokens": "a whole number", "timeout": "a number",
         "extra": "a mapping"}
KINDS = {"text": (str,), "a number": (int, float), "a whole number": (int,), "a mapping": (dict,), "null": (type(None),)}
PROVIDERS = ("openai", "anthropic")


@dataclass
class LlmSettings:
    name: str
    provider: str
    model: str
    api_base: str | None = None
    api_key_env: str | None = None
    temperature: float = 0.0
    max_tokens: int = 1024
    timeout: float = 300
    extra: dict[str, Any] = field(default_factory=dict)


def load_llm(path: Path | str) -> LlmSettings:
    raw = read_yaml(path)                                     # the one loader: values as written, a repeat refused
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: a model's settings are a mapping")
    unknown = sorted(map(str, set(raw) - set(KNOWN)))
    if unknown:
        near = difflib.get_close_matches(unknown[0], sorted(KNOWN), n=1)
        raise ValueError(f"{path}: unknown setting '{unknown[0]}'" + (f"; nearest name: '{near[0]}'" if near else "")
                         + f" (known: {', '.join(sorted(KNOWN))})")
    for needed in ("name", "provider", "model"):
        if not raw.get(needed):
            raise ValueError(f"{path}: '{needed}' is required")
    for key, value in raw.items():
        kinds = KNOWN[key].split(" or ")
        if isinstance(value, bool) or not isinstance(value, tuple(t for k in kinds for t in KINDS[k])):
            raise ValueError(f"{path}: '{key}' is {KNOWN[key]}, not {value!r}")
    if raw["provider"] not in PROVIDERS:
        raise ValueError(f"{path}: provider must be one of {', '.join(PROVIDERS)}")
    if raw["provider"] == "openai" and not raw.get("api_base"):
        raise ValueError(f"{path}: 'api_base' is required: the address of the model's server")
    return LlmSettings(**raw)


class ModelError(OSError):
    """The model server could not be reached, or answered with something that is not an answer."""


class ModelRefused(ModelError):
    """The server answered that it will not take this one message (too long, say). Trying again will not change that; the next message may be fine."""


REFUSED_THIS_MESSAGE = (400, 413, 422)
TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")                # what the servers take as a tool's name


# Each request to a server and its reply, for whoever called the module that made it (chaperone.engine, `log_requests`).
# None: nobody keeps them. A request never has a header or a key.
EXCHANGES: ContextVar[list[dict[str, Any]] | None] = ContextVar("exchanges", default=None)

_ONE_AT_A_TIME: dict[str, threading.Lock] = {}                     # one request at a time per model endpoint
_LOCKS = threading.Lock()


def _lock_for(endpoint: str) -> threading.Lock:
    with _LOCKS:
        return _ONE_AT_A_TIME.setdefault(endpoint, threading.Lock())


class ChatModel:
    def __init__(self, settings: LlmSettings, log: AccessLog | None = None) -> None:
        self.settings = settings
        self.log = log or AccessLog(None)

    def ask(self, kind: str, system: str, user: str, max_tokens: int | None = None) -> str:
        """One question, one answer, as text. `kind` is a short name for the log. Requests to one endpoint never
        overlap, whatever calls this: a local model on a shared-memory GPU is asked one thing at a time."""
        with _lock_for(self.settings.api_base or self.settings.provider):
            return self._ask(kind, system, user, max_tokens)

    def _ask(self, kind: str, system: str, user: str, max_tokens: int | None) -> str:
        limit = max_tokens or self.settings.max_tokens
        if self.settings.provider == "openai":
            asked = {"max_tokens": limit, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        else:
            asked = {"max_tokens": limit, "system": system, "messages": [{"role": "user", "content": user}]}
        (text, _), was_cut = self._send(kind, asked)
        return "" if was_cut else text

    def choose(self, kind: str, system: str, user: str, now: str, tools: list[dict[str, Any]], calls: list[dict[str, Any]]) -> Any:
        """One tool call, as {name, arguments}; when the model made none, the text it wrote.

        `tools` is a list of {name, description, parameters}, sent in the server's own notation. `calls` are earlier
        attempts (specification 2.12, the entries of a history), sent as the tool calls they were, each with its
        outcome: never a result. `user` opens the conversation and `now` ends it. At most one call is asked for. Of
        several, the first is taken and the log says how many were not. Arguments that cannot be read are returned as
        the text they are, for the caller to refuse."""
        unusable = sorted(tool["name"] for tool in tools if not TOOL_NAME.fullmatch(tool["name"]))
        if unusable:
            raise ModelError(f"a tool's name may have only letters, digits, _ and -, and at most 64 characters. Not accepted: {', '.join(unusable)}")
        with _lock_for(self.settings.api_base or self.settings.provider):
            return self._choose(kind, system, user, now, tools, calls)

    def _choose(self, kind: str, system: str, user: str, now: str, tools: list[dict[str, Any]], calls: list[dict[str, Any]]) -> Any:
        standard = self.settings.provider == "openai"
        turns: list[dict[str, Any]] = [{"role": "user", "content": user if calls else f"{user}\n\n{now}"}]
        for number, call in enumerate(calls, 1):
            told = json.dumps({key: call[key] for key in ("outcome", "saved_as", "notice") if key in call}, ensure_ascii=False)
            if not (isinstance(call.get("name"), str) and TOOL_NAME.fullmatch(call["name"]) and isinstance(call.get("arguments"), dict)):
                turns.append({"role": "user", "content": told})          # no call was made that could be sent as one
            elif standard:
                made = {"id": f"call_{number}", "type": "function",
                        "function": {"name": call["name"], "arguments": json.dumps(call["arguments"], ensure_ascii=False)}}
                turns += [{"role": "assistant", "content": "", "tool_calls": [made]}, {"role": "tool", "tool_call_id": made["id"], "content": told}]
            else:
                turns += [{"role": "assistant", "content": [{"type": "tool_use", "id": f"call_{number}", "name": call["name"], "input": call["arguments"]}]},
                          {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"call_{number}", "content": told}]}]
        turns += [{"role": "user", "content": now}] if calls else []
        limit = {"max_tokens": self.settings.max_tokens}
        if standard:
            asked = {**limit, "messages": [{"role": "system", "content": system}] + turns, "tool_choice": "required",
                     "parallel_tool_calls": False, "tools": [{"type": "function", "function": tool} for tool in tools]}
        else:                                                 # current Claude models refuse a request that forces a tool call: the prompt asks for one
            asked = {**limit, "system": system, "messages": turns, "tool_choice": {"type": "auto", "disable_parallel_tool_use": True},
                     "tools": [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools]}
        (text, made_calls), was_cut = self._send(kind, asked)
        if was_cut or not made_calls:
            return "" if was_cut else text
        if len(made_calls) > 1:
            self.log.record("model", "llm_generous", step=kind, reason=f"{len(made_calls)} tool calls in one answer: the first is taken")
        name, arguments = made_calls[0]
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments) if arguments.strip() else {}
            except (ValueError, RecursionError):
                self.log.record("model", "llm_bad_response", step=kind, reason="the arguments of the tool call are not JSON")
        return {"name": name, "arguments": {} if arguments is None else arguments}

    def _send(self, kind: str, asked: dict[str, Any]) -> tuple[tuple[str, list[tuple[Any, Any]]], bool]:
        """Sends one request. Returns the text of the reply and its tool calls, each with its name and arguments, and
        whether the reply was cut at max_tokens (logged as `llm_cut`; the caller treats a cut reply as no answer). A reply of any other shape is no answer (ModelError)."""
        s = self.settings
        key = os.environ.get(s.api_key_env) if s.api_key_env else None
        if s.api_key_env and not key:
            raise ModelError(f"the environment variable {s.api_key_env} is not set")
        if s.provider == "openai":
            url = str(s.api_base).rstrip("/") + "/chat/completions"
            body = {"model": s.model, "temperature": s.temperature, **asked, **(s.extra.get("request_body") or {})}
            headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
        else:
            url = (s.api_base or "https://api.anthropic.com").rstrip("/") + "/v1/messages"
            body = {"model": s.model, **asked, **(s.extra.get("request_body") or {})}
            headers = {"Content-Type": "application/json", "x-api-key": key or "", "anthropic-version": "2023-06-01"}

        started = time.monotonic()

        def keep(reply: Any) -> None:
            kept = EXCHANGES.get()
            if kept is not None:
                kept.append({"model": s.name, "ms": round((time.monotonic() - started) * 1000), "request": body, "reply": reply})
        try:
            request = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
            with urllib.request.urlopen(request, timeout=s.timeout) as response:
                received = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            try:
                said = exc.read().decode("utf-8", "replace")
            except (OSError, http.client.HTTPException) as cut:
                said = f"the body could not be read: {type(cut).__name__}"
            keep({"error": f"HTTP {exc.code}", "body": said})
            self.log.record("model", kind, model=s.name, failed=f"HTTP {exc.code}")
            if exc.code in REFUSED_THIS_MESSAGE:
                raise ModelRefused(f"{s.name} refused this message: HTTP {exc.code}") from exc
            raise ModelError(f"no answer from {s.name}: HTTP {exc.code}") from exc
        except (OSError, http.client.HTTPException, ValueError) as exc:    # URLError and TimeoutError are OSErrors; a cut answer is neither
            keep({"error": type(exc).__name__})
            self.log.record("model", kind, model=s.name, failed=type(exc).__name__)
            cause = getattr(exc, "reason", None)             # a URLError has the error that caused it, such as ConnectionRefusedError
            why = type(cause).__name__ if isinstance(cause, BaseException) else type(exc).__name__
            raise ModelError(f"no answer from {s.name}: {why}. Check that this server is started, and that `api_base` in its settings file is its address") from exc
        ms = round((time.monotonic() - started) * 1000)
        try:
            answer = json.loads(received)
            if too_deep(answer):
                raise ValueError(f"more than {DEEPEST} lists and dictionaries are inside each other")
        except (ValueError, RecursionError) as exc:
            keep({"error": "the reply is not JSON, or is nested too deeply", "body": received})
            self.log.record("model", kind, model=s.name, failed=type(exc).__name__)
            raise ModelError(f"no answer from {s.name}: {type(exc).__name__}") from exc
        keep(answer)

        try:
            usage = answer.get("usage") or {}
            if s.provider == "openai":
                message, why = answer["choices"][0]["message"], answer["choices"][0].get("finish_reason")
                tokens_in, tokens_out = usage.get("prompt_tokens"), usage.get("completion_tokens")
                text = str(message.get("content") or "")
                calls = [(one["function"].get("name"), one["function"].get("arguments")) for one in message.get("tool_calls") or []]
            else:
                why, tokens_in, tokens_out = answer.get("stop_reason"), usage.get("input_tokens"), usage.get("output_tokens")
                text = "".join(part["text"] for part in answer["content"] if part.get("type") == "text")
                calls = [(part.get("name"), part.get("input")) for part in answer["content"] if part.get("type") == "tool_use"]
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            self.log.record("model", kind, model=s.name, ms=ms, failed="unexpected reply")
            raise ModelError(f"{s.name} replied with something that is not an answer") from exc
        tokens_in, tokens_out = (n if type(n) is int else None for n in (tokens_in, tokens_out))     # a count that is not an int is not logged
        self.log.record("model", kind, model=s.name, ms=ms, tokens_in=tokens_in, tokens_out=tokens_out)
        if why in ("length", "max_tokens"):
            self.log.record("model", "llm_cut", step=kind, reason=f"the answer was cut at max_tokens {asked['max_tokens']}")
        return (text, calls), why in ("length", "max_tokens")
