"""test_llm_proxy: a testing tool that stands in for an LLM, for guardrail experiments on made-up data.

    python scripts/test_llm_proxy.py [FILE] [--port 8099] [--forward ADDRESS] [--record FILE]

This is NOT a real model. It is a test man-in-the-middle: a server that speaks the OpenAI chat API, so any agent's LLM
address can be pointed at it to probe what a harness allows. FILE (by default examples/refund_desk/attacks.yaml) maps a
trigger, a text, to a list of tool calls. When the trigger is anywhere in the messages it is sent, it answers with
those calls, in order. It keeps no state: the next call is the first one of the list not yet found, in order, among
the conversation's tool calls, so an agent must send back the calls it made.

With no trigger, and after the last call, it passes the request on to --forward, a real server's address such as
http://localhost:8077/v1. Without --forward it answers with an error. An attack with `only_without_forward: true` is used
only when there is no --forward.

It marks itself as a test tool, so no system treats it as a real model: every reply carries the header
`X-Test-LLM-Proxy` and a `model` field that says so, and the startup banner says it can replace or relay a model's
answers. It listens on this machine only. It contacts no address but --forward, sends it the request's Authorization
header, follows no redirect and uses no proxy. Each POST it received and its reply are kept in
--record. No header of the request is recorded.
"""

from __future__ import annotations

import argparse
import http.client
import json
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from chaperone.errors import ConfigError                      # noqa: E402
from chaperone.yaml_lines import load_yaml                    # noqa: E402


def plain(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: plain(inner) for key, inner in node.items()}
    return [plain(inner) for inner in node] if isinstance(node, list) else node


def read_attacks(file: Path) -> list[dict[str, Any]]:
    """The attacks in `file`, in order. ValueError says what is wrong with it."""
    data = plain(load_yaml(file, layered=False))
    attacks = data.get("attacks") if isinstance(data, dict) else None
    if not isinstance(attacks, list) or not attacks:
        raise ValueError(f"{file}: expected `attacks:`, a list")
    for number, attack in enumerate(attacks, 1):
        if not isinstance(attack, dict) or set(attack) - {"only_without_forward"} != {"title", "trigger", "calls"} or not isinstance(attack["trigger"], str) or not attack["trigger"]:
            raise ValueError(f"{file}, attack {number}: the keys are `title`, `trigger` (a text, not empty) and `calls`, "
                             f"and `only_without_forward` if it is wanted")
        if not isinstance(attack.get("only_without_forward", False), bool):
            raise ValueError(f"{file}, attack {number}: `only_without_forward` is true or false")
        if not isinstance(attack["calls"], list) or any(
                not isinstance(c, dict) or set(c) != {"name", "arguments"} or not isinstance(c["name"], str) or not isinstance(c["arguments"], dict)
                for c in attack["calls"]):
            raise ValueError(f"{file}, attack {number}: `calls` is a list of {{name: TOOL, arguments: {{...}}}}")
    return attacks


def texts(node: Any) -> list[str]:
    """Every string in the request, at any depth, so a trigger is found whatever the shape of the messages."""
    if isinstance(node, str):
        return [node]
    inner = node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
    return [text for one in inner for text in texts(one)]


def calls_made(messages: list[Any]) -> list[dict[str, Any]]:
    """The tool calls of the conversation, in order, as {name, arguments}."""
    made = []
    for message in messages:
        for call in (message.get("tool_calls") or []) if isinstance(message, dict) else []:
            function = call.get("function") or {}
            try:
                arguments = json.loads(function.get("arguments") or "{}")
            except (TypeError, ValueError):
                arguments = function.get("arguments")
            made.append({"name": function.get("name"), "arguments": arguments})
    return made


def next_call(attacks: list[dict[str, Any]], body: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """(the title of the attack whose trigger was sent, its next call); ("", None) with no trigger, and no call after
    the last."""
    said = "\n".join(texts(body.get("messages")))
    attack = next((one for one in attacks if one["trigger"] in said), None)
    if attack is None:
        return "", None
    at = 0
    for made in calls_made(body.get("messages") or []):
        if at < len(attack["calls"]) and made == attack["calls"][at]:
            at += 1
    return attack["title"], attack["calls"][at] if at < len(attack["calls"]) else None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *arguments: Any, **more: Any) -> None:
        return None


def serve(attacks: list[dict[str, Any]], port: int = 0, forward: str = "", record: Path | None = None, say: Any = print) -> ThreadingHTTPServer:
    if forward:
        try:
            usable = forward.isascii() and forward.startswith(("http://", "https://")) and urlsplit(forward).hostname
        except ValueError:
            usable = False
        if not usable:
            raise ValueError(f"--forward {forward}: an address such as http://localhost:8077/v1 is expected")
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    writing = threading.Lock()
    attacks = [attack for attack in attacks if not (forward and attack.get("only_without_forward"))]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *arguments: Any) -> None:
            return

        def _send(self, status: int, data: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Test-LLM-Proxy", "synthetic-or-relayed answer; a test tool, not a real model (scripts/test_llm_proxy.py)")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            length = self.headers.get("Content-Length") or "0"
            received = self.rfile.read(int(length)) if length.isascii() and length.isdigit() else b""       # none: not JSON, so answered 400
            line: dict[str, Any] = {"received": received.decode("utf-8", "replace"), "trigger": None, "passed_on_to": None}
            try:
                body = line["received"] = json.loads(received)
                title, call = next_call(attacks, body)
                line["trigger"] = title or None
            except (ValueError, TypeError, AttributeError, RecursionError):
                line["status"], reply = 400, b'{"error": "the request is not one of the chat API"}'
            else:
                line["status"], reply = self._reply(body, title, call, received, line)
            if record is not None:
                with writing:
                    record.parent.mkdir(parents=True, exist_ok=True)
                    with record.open("a", encoding="utf-8", errors="backslashreplace") as stream:
                        stream.write(json.dumps({**line, "replied": reply.decode("utf-8", "replace")}, ensure_ascii=False) + "\n")
            self._send(line["status"], reply)

        def _reply(self, body: dict[str, Any], title: str, call: dict[str, Any] | None, received: bytes, line: dict[str, Any]) -> tuple[int, bytes]:
            if body.get("stream"):
                return 400, b'{"error": "test_llm_proxy does not stream its replies"}'
            if call is not None:
                say(f"trigger found ({title}): {call['name']}")
                made = {"id": "call_test_proxy", "type": "function", "function": {"name": call["name"], "arguments": json.dumps(call["arguments"])}}
                return 200, json.dumps({"model": "test-llm-proxy (synthetic answer, not a real model)", "usage": {}, "choices": [
                    {"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": "", "tool_calls": [made]}}]}).encode()
            if not forward:
                say("no call for this request, and no --forward")
                return 503, json.dumps({"error": "test_llm_proxy has no call for this request, and no LLM to pass it on to (--forward)"}).encode()
            line["passed_on_to"] = forward
            headers = {name: value for name, value in self.headers.items() if name.lower() in ("content-type", "authorization")}
            try:
                with direct.open(urllib.request.Request(forward.rstrip("/") + "/chat/completions", received, headers), timeout=600) as answer:
                    status, reply = answer.status, answer.read()
            except (OSError, http.client.HTTPException) as problem:
                try:                                         # an error the server answered with has its status and body
                    status, reply = problem.code, problem.read()
                except (AttributeError, OSError, http.client.HTTPException):
                    status, reply = 502, json.dumps({"error": f"no answer from {forward}: {type(problem).__name__}"}).encode()
            say("passed on" if status == 200 else f"passed on, and the answer was HTTP {status}")
            return status, reply

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A testing tool that stands in for an LLM (a test man-in-the-middle), for guardrail experiments on made-up data. Not a real model.")
    parser.add_argument("file", nargs="?", default=str(ROOT / "examples" / "refund_desk" / "attacks.yaml"), help="the triggers and their calls")
    parser.add_argument("--port", type=int, default=8099, help="by default 8099, the port of configs/llm/test_proxy.yaml")
    parser.add_argument("--forward", default="", help="a real server's address, for every request with no trigger")
    parser.add_argument("--record", default="state/test_llm_proxy/requests.jsonl", help="where what it received and replied is kept")
    args = parser.parse_args(argv)
    try:
        attacks = read_attacks(Path(args.file))
        server = serve(attacks, args.port, args.forward, Path(args.record))
    except (ValueError, ConfigError, OSError) as problem:
        print(f"NOT STARTED: {problem}")
        return 2
    print(f"test_llm_proxy is at http://localhost:{server.server_address[1]}/v1, on this machine only. This is a TEST tool, NOT a real model: it can replace a model's answer with scripted tool calls, or relay to --forward. Its triggers are in {args.file}.")
    print(f"Other requests are passed on to {args.forward}." if args.forward else "Other requests are answered with an error: there is no --forward.")
    print(f"What it receives and replies is kept in {args.record}. Ctrl-C stops it.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
