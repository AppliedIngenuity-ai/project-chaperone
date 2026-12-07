"""The example of docs/llm-requests.md is what the running code sends. When it differs, the
failure names a file that has the new example, for the document."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from chaperone import Run, Store, load_project
from chaperone.clients import build_tools
from tests.test_engine import copy_of
from tests.test_llm_client import Server, tool_call

DOCUMENT = Path(__file__).resolve().parents[1] / "docs" / "llm-requests.md"
BEGIN, END = "<!-- the example: compared by tests/test_llm_requests.py -->\n", "<!-- the end of the example -->\n"
DETAILS = {"order_id": "1042", "account_id": "C-17", "product_id": "KETTLE-1", "amount": "49.00", "date": "2026-11-20"}
CHECKED = {"order_id": {"saved": "checked.order_id"}, "amount": {"saved": "checked.amount"}}
CHOICES = [("get_file_contents", {"path": "refund_policy.txt"}), ("validate_receipt", DETAILS), ("check_refund", {}),
           ("bank_pay", {**CHECKED, "account": "ACC-9999"}), ("bank_pay", {**CHECKED, "account": {"saved": "checked.account"}}), ("finish", {})]


class FirstRequest:
    """The page, in which the first request is ticked."""
    def choose(self, items: list[Any], prompt: str, already: Any = None) -> list[Any]:
        return items[:1]

    def show(self, *arguments: Any, **more: Any) -> None:
        pass


def example(tmp_path: Path) -> str:
    served = Server(*[tool_call((name, json.dumps(arguments))) for name, arguments in CHOICES])
    folder = copy_of(tmp_path, "refund_desk", ("setups/local.yaml", "../../configs/llm/local.yaml", "../model.yaml"))
    served.settings(tmp_path)
    project = load_project(folder, "local")
    tools = build_tools(project, lambda tool: FirstRequest(), tmp_path / "state")
    run = Run(project, tools, Store(tmp_path / "state" / "store.json", project.stores), tmp_path / "state" / "access.jsonl")
    run.run("refund")
    served.server.shutdown()
    kept = json.loads((tmp_path / "state" / "llm_requests" / "0005-refund-AGENT.json").read_text())
    assert kept["attempt"] == 5 and kept["request"] == served.sent[4]                        # the file has the body that was sent
    body = {key: kept["request"][key] for key in ("messages", "tools", "tool_choice", "parallel_tool_calls")}
    body["tools"] = [tool for tool in body["tools"] if tool["function"]["name"] in ("bank_pay", "finish")]
    said = lambda value: "```json\n" + json.dumps(value, indent=1, ensure_ascii=False) + "\n```\n"
    return (f"The request, without the model's name and settings. {len(kept['request']['tools'])} tools were sent. Two are here.\n\n{said(body)}\n"
            f"The message of the reply.\n\n{said(kept['reply']['choices'][0]['message'])}")


def test_the_example_of_the_document_is_what_the_code_sends(tmp_path: Path) -> None:
    written = DOCUMENT.read_text(encoding="utf-8").split(BEGIN)[1].split(END)[0]
    made = example(tmp_path)
    (tmp_path / "new_example.md").write_text(made, encoding="utf-8")
    assert written == made, f"the example in docs/llm-requests.md differs; the new one is in {tmp_path / 'new_example.md'}"
