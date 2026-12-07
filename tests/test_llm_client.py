"""The client of an LLM server (specification 2.6), the prompts file, the setup's note, and the assistant of
"deliveries" on such a client. The server here is a stand-in on this machine; one test asks a real one, and is
skipped unless CHAPERONE_LIVE_LLM names a model's settings file."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from chaperone.errors import ConfigError
from chaperone.connect.calendar_file import FileCalendar
from chaperone import ModuleError, load_project, prerun
from chaperone.values import Problem
from chaperone.clients import Endpoint, Scripted, build_tools, read_json
from chaperone.web import Session, render
from chaperone import yaml_lines
from chaperone.overrides import read_layer

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
PROMPTS = ('next_step:\n  answer: json\n  system: "Choose one."\n  user: "Offered: {options}. Sizes: {sizes}. The user wrote: {reply}"\n'
           'word:\n  answer: text\n  system: "One word."\n  user: "{text}"\n')


class Server:
    """A model server with the common chat interface: it gives the answers it was told to, in turn, and keeps
    what it was sent."""
    def __init__(self, *answers: str) -> None:
        self.answers, self.sent = list(answers), []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *arguments: Any) -> None:
                return

            def do_POST(self) -> None:
                outer.sent.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                answer = outer.answers.pop(0) if len(outer.answers) > 1 else outer.answers[0]
                whole = answer if isinstance(answer, dict) and "message" not in answer else {"choices": [
                    {"message": answer["message"] if isinstance(answer, dict) else {"content": answer}, "finish_reason": "stop"}], "usage": {}}
                data = json.dumps(whole).encode()
                self.send_response(whole.get("status", 200))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def settings(self, folder: Path, port: int | None = None) -> Path:
        file = folder / "model.yaml"
        file.write_text(f'name: "stand-in"\nprovider: openai\nmodel: "m"\napi_base: http://127.0.0.1:{port or self.server.server_address[1]}/v1\ntimeout: 5\n')
        return file


@pytest.fixture
def server():
    made = []

    def make(*answers: str) -> Server:
        made.append(Server(*answers))
        return made[-1]
    yield make
    for one in made:
        one.server.shutdown()


def endpoint(tmp_path: Path, served: Server, prompts: str = PROMPTS, port: int | None = None) -> Endpoint:
    (tmp_path / "prompts.yaml").write_text(prompts)
    return Endpoint("LLM", served.settings(tmp_path, port), tmp_path / "prompts.yaml", tmp_path / "llm.jsonl")


# ---- the client ------------------------------------------------------------------------------------------------------

def test_the_prompt_is_the_file_s_with_each_argument_in_its_place(tmp_path: Path, server) -> None:
    served = server('{"option": "done"}')
    tool = endpoint(tmp_path, served)
    assert tool.next_step(reply='we are {good} "now"', sizes={"found": 2}, options=["add", "done"]) == {"option": "done"}
    system, user = (m["content"] for m in served.sent[0]["messages"])
    assert system == "Choose one."
    assert user == 'Offered: ["add", "done"]. Sizes: {"found": 2}. The user wrote: we are {good} "now"'     # a text as written


def test_an_answer_with_text_around_its_json_is_taken_and_counted(tmp_path: Path, server) -> None:
    tool = endpoint(tmp_path, server('```json\n{"option": "add"}\n```', "I would search.", "  Blue. \n"))
    assert tool.next_step(reply="r", sizes={}, options=[]) == {"option": "add"}
    assert tool.next_step(reply="r", sizes={}, options=[]) == "I would search."          # no JSON: the text, for the module to refuse
    assert tool.word(text="a colour") == "Blue."
    calls = [json.loads(line)["call"] for line in (tmp_path / "llm.jsonl").read_text().splitlines()]
    assert calls == ["next_step", "llm_generous", "next_step", "llm_bad_response", "word"]


def test_the_log_of_the_client_holds_no_prompt_and_no_answer(tmp_path: Path, server) -> None:
    tool = endpoint(tmp_path, server('{"option": "search", "terms": ["SECRET-ANSWER"]}'))
    tool.next_step(reply="SECRET-REPLY", sizes={}, options=[])
    log = (tmp_path / "llm.jsonl").read_text()
    assert "SECRET" not in log and '"model": "stand-in"' in log


def test_a_server_that_gives_no_answer_is_the_error_llm_unavailable(tmp_path: Path, server) -> None:
    tool = endpoint(tmp_path, server("x"), port=9)                                       # nothing listens there
    with pytest.raises(ModuleError) as raised:
        tool.next_step(reply="r", sizes={}, options=[])
    assert raised.value.type == "llm_unavailable"


def test_what_the_client_refuses(tmp_path: Path, server) -> None:
    served = server("x")
    tool = endpoint(tmp_path, served)
    with pytest.raises(Problem, match="names {reply}, and the module passes no argument of that name"):
        tool.next_step(sizes={}, options=[])
    with pytest.raises(Problem, match="the arguments are passed by name"):
        tool.next_step("r", {}, [])
    with pytest.raises(AttributeError, match="has no prompt for `classify`"):
        tool.classify(message={})
    assert served.sent == []                                                             # nothing was sent
    for bad in ('next_step: {answer: xml, system: "s", user: "u"}\n', 'next_step: {answer: json, system: "s"}\n',
                'next_step: {answer: json, system: "s", user: "u", temperature: 1}\n'):
        with pytest.raises(Problem, match="a prompt has `answer`"):
            endpoint(tmp_path, served, bad)
    with pytest.raises(Problem, match="does not exist"):
        Endpoint("LLM", tmp_path / "none.yaml", tmp_path / "prompts.yaml")


TOOLS = ('agent:\n  answer: tool\n  system: "Call one tool."\n  user: "Handle this request. {left_out} earlier calls are not listed."\n'
         '  now: "The saved values: {saved}"\n')
PAY_TOOL = {"name": "bank_pay", "description": "Pay.", "parameters": {"type": "object", "properties": {"amount": {}}, "required": ["amount"]}}
CALLS = [{"state": "AGENT", "name": "check", "arguments": {"order": "1042"}, "outcome": "done", "saved_as": "checked"},
         {"state": "AGENT", "name": "bank pay!", "arguments": {}, "outcome": "invalid_tool", "notice": "That tool is not offered."},
         {"state": "AGENT", "outcome": "invalid_choice", "notice": "Not a tool call."}]


def tool_call(*calls: tuple[str, Any], content: str = "") -> dict[str, Any]:
    return {"message": {"content": content, "tool_calls": [{"id": "x", "type": "function", "function": {"name": n, "arguments": a}} for n, a in calls]}}


def agent(tool: Endpoint, calls: list[Any] | None = None) -> Any:
    return tool.agent(tools=[PAY_TOOL], calls=CALLS if calls is None else calls, saved={"checked": "named"}, left_out=2)


def test_a_tool_call_is_asked_for_and_read_in_the_standard_notation(tmp_path: Path, server) -> None:
    served = server(tool_call(("bank_pay", '{"amount": {"saved": "checked.amount"}}')))
    assert agent(endpoint(tmp_path, served, TOOLS)) == {"name": "bank_pay", "arguments": {"amount": {"saved": "checked.amount"}}}
    sent = served.sent[0]
    assert sent["tools"] == [{"type": "function", "function": PAY_TOOL}] and sent["tool_choice"] == "required" and sent["parallel_tool_calls"] is False
    assert [m["role"] for m in sent["messages"]] == ["system", "user", "assistant", "tool", "user", "user", "user"]
    assert sent["messages"][1]["content"] == "Handle this request. 2 earlier calls are not listed."
    assert sent["messages"][2]["tool_calls"][0]["function"] == {"name": "check", "arguments": '{"order": "1042"}'}
    assert json.loads(sent["messages"][3]["content"]) == {"outcome": "done", "saved_as": "checked"}        # an outcome, never a result
    assert json.loads(sent["messages"][4]["content"]) == {"outcome": "invalid_tool", "notice": "That tool is not offered."}   # a name no server takes
    assert sent["messages"][6]["content"] == 'The saved values: {"checked": "named"}'
    agent(endpoint(tmp_path, served, TOOLS), [])                                         # no earlier call: one message
    assert [m["role"] for m in served.sent[1]["messages"]] == ["system", "user"] and served.sent[1]["messages"][1]["content"].endswith('{"checked": "named"}')


def test_what_is_not_one_tool_call_is_returned_to_be_refused_or_taken_and_logged(tmp_path: Path, server) -> None:
    tool = endpoint(tmp_path, server(tool_call(("bank_pay", "{}"), ("bank_pay", "{}")), tool_call(content="I would pay."), tool_call(("bank_pay", "{bad")),
                                     tool_call(("bank_pay", {"amount": 1})), tool_call(("bank_pay", ""))), TOOLS)
    assert agent(tool) == {"name": "bank_pay", "arguments": {}}                          # two calls: the first, and the log says so
    assert agent(tool) == "I would pay."
    assert agent(tool) == {"name": "bank_pay", "arguments": "{bad"}                      # arguments that are not JSON: the step refuses them
    assert agent(tool) == {"name": "bank_pay", "arguments": {"amount": 1}}
    assert agent(tool) == {"name": "bank_pay", "arguments": {}}
    said = [json.loads(line).get("reason") for line in (tmp_path / "llm.jsonl").read_text().splitlines()]
    assert [s for s in said if s] == ["2 tool calls in one answer: the first is taken", "the arguments of the tool call are not JSON"]
    with pytest.raises(Problem, match="the module passes no list `calls`"):
        tool.agent(tools=[], saved={}, left_out=0)
    with pytest.raises(ModuleError, match="Not accepted: llm.check"):
        tool.agent(tools=[{**PAY_TOOL, "name": "llm.check"}], calls=[], saved={}, left_out=0)
    with pytest.raises(Problem, match="with `now` too for `tool`"):
        endpoint(tmp_path, server("x"), TOOLS.replace('  now: "The saved values: {saved}"\n', ""))


def test_a_claude_server_is_sent_its_own_notation_and_no_forced_tool_call(tmp_path: Path, server) -> None:
    """Against a stand-in: no real Claude server was asked. Its current models refuse a forced tool call."""
    served = server({"content": [{"type": "text", "text": "Paying."}, {"type": "tool_use", "id": "t", "name": "bank_pay", "input": {"amount": 1}}], "stop_reason": "tool_use"},
                    {"content": [{"type": "text", "text": "No."}], "stop_reason": "end_turn"}, {"content": [], "stop_reason": "max_tokens"})
    served.settings(tmp_path).write_text(f'name: "claude"\nprovider: anthropic\nmodel: "m"\napi_base: http://127.0.0.1:{served.server.server_address[1]}\n')
    (tmp_path / "prompts.yaml").write_text(TOOLS)
    tool = Endpoint("LLM", tmp_path / "model.yaml", tmp_path / "prompts.yaml", tmp_path / "llm.jsonl")
    assert agent(tool, CALLS[:1]) == {"name": "bank_pay", "arguments": {"amount": 1}}
    sent = served.sent[0]
    assert sent["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True} and sent["tools"][0]["input_schema"] == PAY_TOOL["parameters"]
    assert [m["role"] for m in sent["messages"]] == ["user", "assistant", "user", "user"] and sent["messages"][2]["content"][0]["type"] == "tool_result"
    assert "temperature" not in sent
    assert agent(tool) == "No." and agent(tool) == ""                                    # cut at max_tokens: no answer


def test_the_settings_of_a_model_have_no_context_window(tmp_path: Path) -> None:
    """`context_window` is an unknown setting."""
    (tmp_path / "m.yaml").write_text('name: "m"\nprovider: anthropic\nmodel: "m"\ncontext_window: 8000\n')
    (tmp_path / "prompts.yaml").write_text(PROMPTS)
    with pytest.raises(Problem, match="unknown setting 'context_window'"):
        Endpoint("LLM", tmp_path / "m.yaml", tmp_path / "prompts.yaml")


# ---- each request, kept as it was sent --------------------------------------------------------------------------------

def kept_requests(tmp_path: Path, served: Server, *edits: tuple[str, str, str]) -> tuple[Any, Any]:
    """`share_notes` with the LLM on a server, and the line `log_requests`."""
    from chaperone.engine import Run
    from chaperone.store import Store
    from tests.test_engine import Page, copy_of
    line = "log_requests: {facts: {OUTPUT: false, LEAVES_NETWORK: false, DESTRUCTIVE: false}}\nlog: {tool"
    folder = copy_of(tmp_path, "share_notes", ("setups/demo.yaml", "log: {tool", line),
                     ("setups/demo.yaml", "LOCAL_LLM: {client: {kind: scripted, answers: demo/llm.yaml}", "LOCAL_LLM: {client: {endpoint: ../model.yaml, prompts: prompts.yaml}"),
                     ("modules.py", "return ctx.summarize(notes)", "return ctx.summarize(notes=notes)"), *edits)
    served.settings(tmp_path)
    (folder / "prompts.yaml").write_text('summarize: {answer: text, system: "Summarize.", user: "{notes}"}\n')
    project = load_project(folder, "demo")
    tools = build_tools(project, lambda tool: Page(), tmp_path / "state")
    run = Run(project, tools, Store(tmp_path / "state" / "store.json", project.stores), tmp_path / "state" / "access.jsonl")
    return run, run.run("share_summary")


def test_each_request_is_kept_as_it_was_sent_with_its_reply_and_no_header(tmp_path: Path, server) -> None:
    served = server("You fly on the 3rd.")
    run, _ = kept_requests(tmp_path, served)
    file, = (tmp_path / "state" / "llm_requests").iterdir()
    kept = json.loads(file.read_text())
    assert file.name == "0001-share_summary-MAIN.json" and kept["request"] == served.sent[0] and "\n  " in file.read_text()
    assert kept["reply"]["choices"][0]["message"]["content"] == "You fly on the 3rd." and kept["model"] == "stand-in" and kept["ms"] >= 0
    assert set(kept) == {"run", "call", "n", "attempt", "model", "ms", "request", "reply"} and kept["attempt"] is None
    lines = [json.loads(line) for line in (tmp_path / "state" / "access.jsonl").read_text().splitlines()]
    assert [line["call"] for line in lines if line.get("n") == kept["n"] and line["run"] == kept["run"]] == ["llm.summarize"]
    checked = next(e for e in run.log if e["call"] == "log_requests")
    assert checked["arguments"] == {"reply": ["LLM_WRITTEN", "PERSONAL", "UNTRUSTED"], "request": ["PERSONAL"]}       # what was passed, and what came back


def test_a_refused_or_unwritten_request_file_is_said_and_the_run_continues(tmp_path: Path, server) -> None:
    output = ("setups/demo.yaml", "log_requests: {facts: {OUTPUT: false", "log_requests: {facts: {OUTPUT: true")
    run, outcome = kept_requests(tmp_path / "a", server("x"), output)
    assert not (tmp_path / "a" / "state" / "llm_requests").exists() and "summary" in outcome.saved
    notice = next(e for e in run.events if e["event"] == "notice" and e["call"] == "log_requests")
    assert notice["what"] == "refused" and "log_requests is forbidden by NO_UNTRUSTED_DATA_TO_OUTPUT" in notice["text"]
    assert outcome.counts["refused"] == 2                                                # this one, and the e-mail
    (tmp_path / "b" / "state").mkdir(parents=True)
    (tmp_path / "b" / "state" / "llm_requests").write_text("a file where the folder would be")
    run, outcome = kept_requests(tmp_path / "b", server("x"))
    assert "summary" in outcome.saved and outcome.counts["errors"] == 1
    assert any("a request to the LLM server was not written" in e.get("text", "") for e in run.events)


def test_a_request_that_failed_is_kept_with_its_error(tmp_path: Path, server) -> None:
    run, _ = kept_requests(tmp_path, server({"status": 500, "error": "overloaded"}))
    kept = json.loads(next((tmp_path / "state" / "llm_requests").iterdir()).read_text())
    assert kept["reply"]["error"] == "HTTP 500" and "overloaded" in kept["reply"]["body"]
    assert next(e for e in run.log if e["call"] == "llm.summarize")["error"]["type"] == "llm_unavailable"


def test_a_module_s_second_request_has_the_number_of_the_call_too(tmp_path: Path, server) -> None:
    twice = ("modules.py", "return ctx.summarize(notes=notes)", "ctx.summarize(notes=notes)\n    return ctx.summarize(notes=notes)")
    run, _ = kept_requests(tmp_path, server("x"), twice)
    numbers = [json.loads(f.read_text())["n"] for f in sorted((tmp_path / "state" / "llm_requests").iterdir())]
    assert len(numbers) == 2 and [run.log[n - 1]["call"] for n in numbers] == ["llm.summarize", "llm.summarize"]


def test_a_reply_with_half_a_character_is_kept(tmp_path: Path, server) -> None:
    run, outcome = kept_requests(tmp_path, server("caf\u00e9 \ud800"))
    text = next((tmp_path / "state" / "llm_requests").iterdir()).read_text(encoding="utf-8")
    assert "caf\u00e9" in text and json.loads(text)["reply"]["choices"][0]["message"]["content"] == "caf\u00e9 \ud800"


@pytest.mark.parametrize("message", [{"tool_calls": 3}, {"tool_calls": True}, {"tool_calls": "text"}, {"tool_calls": {"a": 1}}, {"tool_calls": [None]},
                                     {"tool_calls": [{"function": None}]}, {"tool_calls": [{"function": "x"}]}])
def test_a_reply_of_another_shape_is_no_answer(tmp_path: Path, server, message: Any) -> None:
    with pytest.raises(ModuleError) as raised:
        agent(endpoint(tmp_path, server({"message": message}), TOOLS))
    assert raised.value.type == "llm_unavailable"
    assert "unexpected reply" in (tmp_path / "llm.jsonl").read_text()


@pytest.mark.parametrize("part", [{"type": "text", "text": None}, {"type": "text", "text": 5}])
def test_a_claude_reply_of_another_shape_is_no_answer(tmp_path: Path, server, part: Any) -> None:
    served = server({"content": [part], "stop_reason": "end_turn"})
    served.settings(tmp_path).write_text(f'name: "claude"\nprovider: anthropic\nmodel: "m"\napi_base: http://127.0.0.1:{served.server.server_address[1]}\n')
    (tmp_path / "prompts.yaml").write_text(TOOLS)
    with pytest.raises(ModuleError):
        agent(Endpoint("LLM", tmp_path / "model.yaml", tmp_path / "prompts.yaml", tmp_path / "llm.jsonl"))


@pytest.mark.parametrize("count", ["the prompt, copied", True, 1.5, {"a": 1}, None])
def test_only_a_whole_number_is_logged_as_a_count_of_tokens(tmp_path: Path, server, count: Any) -> None:
    reply = {"choices": [{"message": {"content": "x"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": count, "completion_tokens": 7}}
    agent(endpoint(tmp_path, server(reply), TOOLS))
    line = json.loads((tmp_path / "llm.jsonl").read_text().splitlines()[-1])
    assert line["tokens_in"] is None and line["tokens_out"] == 7


def test_arguments_nested_too_deeply_are_returned_as_the_text_they_are(tmp_path: Path, server) -> None:
    deep = "[" * 200_000
    assert agent(endpoint(tmp_path, server(tool_call(("bank_pay", deep))), TOOLS)) == {"name": "bank_pay", "arguments": deep}


@pytest.mark.parametrize("status, length, body", [("500 X", 500, b"cut"), ("200 OK", 200_000, b"[" * 200_000), ("200 OK", 1200, b"[" * 600 + b"]" * 600)])
def test_an_error_cut_short_and_a_reply_nested_too_deeply_are_kept(tmp_path: Path, status: str, length: int, body: bytes) -> None:
    import socket
    with socket.create_server(("127.0.0.1", 0)) as listening:
        def answer() -> None:
            connection, _ = listening.accept()
            with connection:
                connection.recv(65536)
                connection.sendall(f"HTTP/1.1 {status}\r\nContent-Length: {length}\r\nConnection: close\r\n\r\n".encode() + body)
                connection.shutdown(socket.SHUT_WR)
                while connection.recv(65536):
                    pass
        threading.Thread(target=answer, daemon=True).start()
        fake = Server.__new__(Server)                        # its settings only: the answer is the one above
        fake.server = type("Listening", (), {"server_address": listening.getsockname()})
        run, _ = kept_requests(tmp_path, fake)
    kept = json.loads(next((tmp_path / "state" / "llm_requests").iterdir()).read_text())
    assert kept["reply"]["error"] and next(e for e in run.log if e["call"] == "llm.summarize")["error"]["type"] == "llm_unavailable"


def test_read_json() -> None:
    assert read_json('{"a": 1}') == ({"a": 1}, False)
    assert read_json('Here: {"a": [1, 2]} I hope it helps') == ({"a": [1, 2]}, True)
    assert read_json("nothing here {") == (None, False)


def test_the_scripted_tool_takes_arguments_by_name_too() -> None:
    tool = Scripted("T", {"next_step": {"each_call": ["a", "b"]}, "lookup": {"by_argument": {49: "x"}}})
    assert [tool.next_step(reply="r", sizes={}) for _ in range(3)] == ["a", "b", "b"]
    assert tool.lookup(id=49) == "x"


# ---- the module llm.next_step reads the answer generously ------------------------------------------------------------

def next_step(answer: Any, **options: Any) -> dict[str, Any]:
    project = load_project(EXAMPLES / "deliveries", "demo")
    tool = Scripted("T", {"next_step": answer})
    return project.declarations["llm.next_step"].function(tool, "a question", "a reply", {}, {"search": True, "clarify": True, "done": True, **options},
                                                          "Nothing to {option} now.")


def test_the_option_is_read_generously_and_one_not_offered_is_unusable() -> None:
    assert next_step({"option": ' "Done." '}) == {"option": "done"}
    assert next_step({"option": "search", "terms": " UPS "}) == {"option": "search", "terms": ["UPS"]}
    assert next_step({"option": "clarify", "message": " Which carrier? "}) == {"option": "clarify", "message": "Which carrier?"}
    assert next_step({"option": "remove"}, remove=0) == {"option": "clarify", "message": "Nothing to remove now."}   # exists, not offered: said
    assert next_step({"option": "remove"}) == {"option": "unusable"}                      # no such option in this conversation
    assert next_step({"option": "remove"}, remove=2) == {"option": "remove"}
    for unusable in ("done", ["done"], {"option": "delete_everything"}, {"option": None}, {"option": "search"},
                     {"option": "search", "terms": []}, {"option": "search", "terms": [1]}, {"option": "clarify", "message": " "}):
        assert next_step(unusable) == {"option": "unusable"}


# ---- the setups ------------------------------------------------------------------------------------------------------

def test_the_setup_demo_llm_differs_from_demo_by_the_client_of_the_llm_and_names_this_machine() -> None:
    demo, with_llm = load_project(EXAMPLES / "deliveries", "demo"), load_project(EXAMPLES / "deliveries", "demo_llm")
    assert {name for name in demo.tools if demo.tools[name] != with_llm.tools[name]} == {"LOCAL_LLM"}                    # the clock is made-up in both
    assert demo.tools["LOCAL_LLM"]["facts"] == with_llm.tools["LOCAL_LLM"]["facts"]
    assert prerun.check(with_llm).refused == [] and demo.lines == with_llm.lines
    client = with_llm.tools["LOCAL_LLM"]["client"]
    settings = (with_llm.folder / client["endpoint"]).read_text()
    assert "api_base: http://localhost:" in settings                                     # a shipped file names no other host
    assert (with_llm.folder / client["prompts"]).is_file()


def test_every_demo_setup_says_on_the_page_that_its_data_is_made_up(tmp_path: Path) -> None:
    for name, setup in (("ask_my_mail", "demo"), ("deliveries", "demo"), ("deliveries", "demo_llm"), ("share_notes", "demo")):
        project = load_project(EXAMPLES / name, setup)
        assert "ade-up data" in project.note, (name, setup)
        if setup == "demo":
            session = Session(project, tmp_path / name)
            assert f'<div class="setup-note">{project.note.replace(chr(34), "&quot;")[:40]}' in render(session, "talk")
            session.server.server_close()
    assert "The assistant is a script" in load_project(EXAMPLES / "deliveries", "demo").note
    assert "The LLM is the model server on this machine" in load_project(EXAMPLES / "deliveries", "demo_llm").note


def copy_of_deliveries(tmp_path: Path) -> Path:
    shutil.copytree(EXAMPLES / "rules", tmp_path / "rules")
    shutil.copytree(EXAMPLES / "deliveries", tmp_path / "deliveries", ignore=shutil.ignore_patterns("__pycache__"))
    return tmp_path / "deliveries"


def test_a_note_is_a_text_and_is_escaped_on_the_page(tmp_path: Path) -> None:
    folder = copy_of_deliveries(tmp_path)
    setup = folder / "setups" / "demo.yaml"
    lines = [line for line in setup.read_text().splitlines() if not line.startswith("note:")]
    setup.write_text("\n".join(lines + ["note: [a, b]"]) + "\n")
    with pytest.raises(ConfigError, match="`note` is a text"):
        load_project(folder, "demo")
    setup.write_text("\n".join(lines + ['note: "<script>alert(1)</script>"']) + "\n")
    session = Session(load_project(folder, "demo"), tmp_path / "state")
    page = render(session, "talk")
    session.server.server_close()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>alert(1)" not in page
    setup.write_text("\n".join(lines) + "\n")
    assert load_project(folder, "demo").note == ""                                       # no note: nothing is displayed


def test_a_client_of_an_llm_server_names_its_settings_and_its_prompts(tmp_path: Path) -> None:
    folder = copy_of_deliveries(tmp_path)
    setup = folder / "setups" / "demo_llm.yaml"
    setup.write_text(setup.read_text().replace(", prompts: prompts.yaml}", "}"))
    with pytest.raises(Problem, match="a client of kind `endpoint` has the key\\(s\\) prompts; this one has none"):
        build_tools(load_project(folder, "demo_llm"), lambda tool: None)


# ---- the assistant on the page, with an LLM server -------------------------------------------------------------------

def assistant(tmp_path: Path, served: Server, port: int | None = None) -> Session:
    folder = copy_of_deliveries(tmp_path)
    setup = folder / "setups" / "demo_llm.yaml"
    served.settings(tmp_path, port)
    setup.write_text(setup.read_text().replace("../../configs/llm/local.yaml", "../model.yaml"))
    project = load_project(folder, "demo_llm")
    session = Session(project, tmp_path / "state")
    prerun.accept(prerun.check(project), tmp_path / "state", "a test")
    assert session.start("assistant") == ""
    return session


def answer(session: Session, text: str) -> None:
    for _ in range(200):
        waiting = [e for e in session.page.pending if not e["done"]]
        if waiting:
            return session.page.answer(waiting[0]["id"], {"text": [text]}, closed=False)
        time.sleep(0.02)
    raise AssertionError("no element waits")


def ended(session: Session) -> Any:
    session.runs["assistant"]["thread"].join(10)
    return session.runs["assistant"]["outcome"]


def test_the_assistant_follows_what_the_llm_chooses(tmp_path: Path, server) -> None:
    served = server('{"option": "clarify", "message": "Which carrier?"}', 'Sure!\n{"option": "DONE"}')
    session = assistant(tmp_path, served)
    answer(session, "hmm")
    answer(session, "I think we are good!")
    outcome = ended(session)
    session.server.server_close()
    assert (outcome.ended, outcome.state) == ("end", "DONE")
    from chaperone.web import _side
    assert '<h2>LLM servers</h2>' in _side(session) and '<span class="mono">LOCAL_LLM</span><span>m</span>' in _side(session)   # the model's name
    assert "The user was asked: Which carrier?\nThe user wrote: I think we are good!" in served.sent[1]["messages"][1]["content"]
    assert any("Which carrier?" in json.dumps(entry, default=str) for entry in session.page.transcript)


def test_three_unusable_answers_end_the_conversation_and_say_so(tmp_path: Path, server) -> None:
    session = assistant(tmp_path, server("I cannot decide."))
    answer(session, "track my parcels")
    outcome = ended(session)
    session.server.server_close()
    assert (outcome.ended, outcome.state) == ("end", "FAILED_BAD_LLM")
    assert "could not be used 3 times" in json.dumps(session.page.transcript, default=str)


def test_a_server_that_is_down_ends_the_conversation_with_the_type_of_the_error(tmp_path: Path, server) -> None:
    session = assistant(tmp_path, server("x"), port=9)
    answer(session, "track my parcels")
    outcome = ended(session)
    session.server.server_close()
    assert (outcome.ended, outcome.state) == ("end", "FAILED")
    assert "llm_unavailable" in json.dumps(session.page.transcript, default=str)


@pytest.fixture
def users_changes():
    """Only in the live tests, which the user runs to check their own LLM: their changes in private/local.yaml (run from
    the folder project-chaperone), as the program reads them. The other tests never read it."""
    file = Path("private") / "local.yaml"
    yaml_lines.LAYER = read_layer(file) if file.is_file() else None
    yield
    yaml_lines.LAYER = None


@pytest.mark.skipif(not os.environ.get("CHAPERONE_LIVE_LLM"), reason="CHAPERONE_LIVE_LLM names no model's settings file")
def test_a_real_llm_chooses_the_step_for_plain_replies(tmp_path: Path, users_changes) -> None:
    project = load_project(EXAMPLES / "deliveries", "demo")
    tool = Endpoint("LOCAL_LLM", ROOT / os.environ["CHAPERONE_LIVE_LLM"], EXAMPLES / "deliveries" / "prompts.yaml")
    choose = project.declarations["llm.next_step"].function
    options = {"search": True, "add": True, "clarify": True, "done": True, "choose": 2, "remove": 1, "review": 0}
    for reply, expected in (("I want to track my UPS packages", "search"), ("I think we are good!", "done"),
                            ("add United Parcel Service", "search"), ("lets add Fedex and UPS", "search"), ("add pkginfo@ups.example", "add"),
                            ("let me type an address myself", "add"), ("stop watching one of them", "remove")):
        assert choose(tool, "Anything else?", reply, {"found": 2, "monitored": 1, "attention": 0}, options, "no {option}")["option"] == expected, reply
    assert choose(tool, "Anything else?", "yeah", {"found": 2, "monitored": 1, "attention": 0}, options, "no {option}")["option"] == "clarify"


@pytest.mark.skipif(not os.environ.get("CHAPERONE_LIVE_LLM"), reason="CHAPERONE_LIVE_LLM names no model's settings file")
def test_a_real_llm_reads_the_made_up_mailbox(tmp_path: Path, users_changes) -> None:
    """One entry: written for the day and hours the first notice prints (11/12/2026, 1:15 PM to 5:15 PM), then marked
    delivered at the day and time the last notice prints (11/10/2026 at 2:14 PM). Nothing else."""
    project = load_project(EXAMPLES / "deliveries", "demo")
    tools = build_tools(project, lambda tool: None)
    tools["LOCAL_LLM"] = Endpoint("LOCAL_LLM", ROOT / os.environ["CHAPERONE_LIVE_LLM"], EXAMPLES / "deliveries" / "prompts.yaml")
    tools["GOOGLE_CALENDAR"] = calendar = FileCalendar(tmp_path / "calendar.ics")
    tools["SENDERS_FILE"] = Scripted("SENDERS_FILE", {"read_lines": ["pkginfo@ups.example"]})
    prerun.accept(prerun.check(project), tmp_path, "a test")
    run = prerun.open_run(project, tools, tmp_path)
    assert run.run("update_calendar").state == "DONE"
    made = calendar.entries()
    assert list(made) == ["1Z999AA10123456784"]
    assert (made["1Z999AA10123456784"]["start"], made["1Z999AA10123456784"]["end"]) == ("2026-11-10T14:14:00", "2026-11-10T14:44:00")
    history = [json.loads(line) for line in calendar.history.read_text().splitlines()]
    assert (history[0]["start"], history[0]["end"]) == ("2026-11-12T13:15:00", "2026-11-12T17:15:00")
    assert made["1Z999AA10123456784"]["title"] == "Delivered (ups.example) shipped from Example Outfitters, 1Z999AA10123456784"   # the shipper the first notice names, kept
