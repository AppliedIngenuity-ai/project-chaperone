"""The page served by FastAPI, and the tab "Watch" (chaperone.live, static/watch.js). Skipped when FastAPI, uvicorn or
websockets is not installed. The answers it shares with the other server are tested in test_web.py, on both."""

from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

for name in ("fastapi", "uvicorn", "websockets"):
    pytest.importorskip(name)

from websockets.exceptions import ConnectionClosed, InvalidStatus    # noqa: E402
from websockets.sync.client import connect                           # noqa: E402

from chaperone import load_project, prerun                           # noqa: E402
from chaperone.values import Problem                                # noqa: E402
from chaperone.web import Session, graph                             # noqa: E402
from tests.test_web import EXAMPLES, Visitor, element_id             # noqa: E402


@pytest.fixture
def desk(tmp_path: Path):
    project = load_project(EXAMPLES / "refund_desk", "demo")
    result = prerun.check(project)
    prerun._write_acknowledged(tmp_path, [{"rule": r["rule"], "call": r["call"]} for r in result.refused])
    prerun.accept(result, tmp_path, "a test")
    session = Session(project, tmp_path, live=True)
    thread = threading.Thread(target=session.serve_forever, daemon=True)
    thread.start()
    for _ in range(100):
        try:
            urllib.request.urlopen(session.address.split("?")[0] + "nothing", timeout=2)
        except urllib.error.HTTPError:
            break
        except OSError:
            time.sleep(0.05)
    yield session, Visitor(session)
    session.close()
    thread.join(5)
    assert not thread.is_alive()


def opened(session: Session, cookie: str | None = None, origin: str | None = None) -> Any:
    base = f"127.0.0.1:{session.port}"
    headers = {"Cookie": cookie if cookie is not None else f"guard_token={session.token}"}
    return connect(f"ws://{base}/ws", origin=origin if origin is not None else f"http://{base}", additional_headers=headers, open_timeout=5)


def test_nothing_is_answered_without_the_token_and_the_headers_are_those_of_the_other_server(desk) -> None:
    session, visitor = desk
    for path in ("/", "/graph", "/watch", "/static/watch.js", "/state", "/values", "/docs", "/openapi.json"):
        assert visitor.request(path)[0] == 403, path
    assert visitor.request("/?token=wrong")[0] == 403
    visitor.enter()
    status, body, headers = visitor.request("/watch")
    assert status == 200 and "default-src 'none'" in headers["Content-Security-Policy"] and headers["X-Content-Type-Options"] == "nosniff"
    nonce = headers["Content-Security-Policy"].split("'nonce-")[1].split("'")[0]
    assert f'<script nonce="{nonce}" src="/static/watch.js"></script>' in body and 'class="on">Watch' in body
    assert visitor.request("/docs")[0] == 404 and visitor.request("/static/../web.py")[0] == 404
    assert visitor.request("/start", {"workflow": "refund"}, token=False)[0] == 403
    assert visitor.request("/start", {"workflow": "x" * 1_100_000})[0] == 413


def test_the_events_are_for_this_page_only(desk) -> None:
    session, _ = desk
    for cookie, origin in (("", None), ("guard_token=wrong", None), (None, "http://evil.example"), (None, f"http://127.0.0.1:{session.port + 1}")):
        with pytest.raises(InvalidStatus) as refused:
            opened(session, cookie, origin)
        assert refused.value.response.status_code == 403
    assert session.watchers == []


def test_a_run_is_sent_as_it_happens_whole_to_a_page_that_joins_late_and_holds_no_value(desk) -> None:
    session, visitor = desk
    visitor.enter()
    with opened(session) as early:
        assert json.loads(early.recv(timeout=5)) == {"runs": []}
        assert visitor.request("/start", {"workflow": "refund"})[0] == 200
        body = visitor.wait_for('name="item"')
        visitor.request("/answer", {"element": element_id(body), "item": "0", "act": "send"})
        live = []
        while not live or live[-1]["event"] != "end":
            told = json.loads(early.recv(timeout=10))
            assert told["workflow"] == "refund" and told["run"] == session.runs["refund"]["run"].id
            live.append(told["event"])
    with opened(session) as late:
        run, = json.loads(late.recv(timeout=5))["runs"]
    assert run["events"] == live and [e["n_event"] for e in live] == list(range(1, len(live) + 1))
    assert live[-1]["counts"] == {"refused": 0, "errors": 0, "invalid_choices": 0} and live[-1]["state"] == "DONE"
    assert {"start", "state", "offered", "calling", "call", "saved", "attempt", "end"} == {e["event"] for e in live}
    for secret in ("1042", "C-17", "ACC-6721", "49.00", "KETTLE", "receipts.example", "refund_policy", "kettle arrived"):
        assert secret not in json.dumps(live), secret
    for _ in range(50):
        if not session.watchers:
            break
        time.sleep(0.05)
    assert session.watchers == []                                                        # a page that has gone is told nothing


def test_a_page_that_goes_away_does_not_stop_a_run(desk) -> None:
    session, visitor = desk
    visitor.enter()
    with contextlib.suppress(OSError, ConnectionClosed), opened(session) as gone:
        gone.recv(timeout=5)
        visitor.request("/start", {"workflow": "refund"})
        body = visitor.wait_for('name="item"')
        gone.socket.close()
    visitor.request("/answer", {"element": element_id(body), "item": "0", "act": "send"})
    session.runs["refund"]["thread"].join(10)
    assert session.runs["refund"]["outcome"].state == "DONE"
    assert "0 calls refused, 0 other errors, 0 choices not valid" in visitor.request("/")[1]


def test_the_drawing_has_every_state_module_and_arrow_of_every_example() -> None:
    for folder, setup in (("refund_desk", "demo"), ("deliveries", "demo"), ("safe_rag", "local"), ("ask_my_mail", "demo"), ("share_notes", "demo")):
        project = load_project(EXAMPLES / folder, setup)
        drawn = graph(project)["workflows"]
        assert set(drawn) == set(project.workflows)
        for name, workflow in project.workflows.items():
            states = drawn[name]["states"]
            assert sorted(s["name"] for s in states) == sorted(workflow.states)
            assert len({(s["row"], s["column"]) for s in states}) == len(states)         # no two in one place
            for arrow in drawn[name]["arrows"]:
                assert arrow["from"] in workflow.states and arrow["to"] in workflow.states
    agent = next(s for s in graph(load_project(EXAMPLES / "refund_desk", "demo"))["workflows"]["refund"]["states"] if s["name"] == "AGENT")
    assert agent["agent"] and "bank_pay" in agent["calls"] and "llm.refund_agent" in agent["calls"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_script_shows_a_run_at_any_place_in_it(tmp_path: Path) -> None:
    """The functions of watch.js that say what is drawn, run by node. The drawing itself is seen only in a browser."""
    events = [{"event": "start", "workflow": "w"}, {"event": "state", "state": "A"}, {"event": "calling", "call": "m"},
              {"event": "call", "call": "m", "forbidden_by": [{"rule": "R", "permitted_by": "X_EX, Y_EX"}]}, {"event": "saved", "name": "v", "labels": ["L"]},
              {"event": "state", "state": "B"}, {"event": "notice", "what": "refused", "text": "why"}, {"event": "saved", "name": "w", "labels": []},
              {"event": "call", "call": "n", "error": {"type": "refused"}, "made": False, "noticed": True},
              {"event": "call", "call": "n", "error": {"type": "refused"}, "made": True, "noticed": False},
              {"event": "call", "call": "n", "error": {"type": "no_such_part"}, "made": False, "noticed": False},
              {"event": "end", "ended": "end", "state": "B", "counts": {"refused": 1, "errors": 0, "invalid_choices": 2}}]
    events = [{"n_event": n, **e} for n, e in enumerate(events, 1)]
    script = tmp_path / "try.js"
    script.write_text(f"""const w = require({json.dumps(str(EXAMPLES.parent / 'chaperone' / 'static' / 'watch.js'))});
const events = {json.dumps(events)};
const at = n => w.replay(events, n);
console.log(JSON.stringify({{calling: at(3).calling, after: at(4).calling, first: [at(2).state, at(6).state],
  ages: [w.age(at(5).saved.v, at(5), 5)[0], w.age(at(6).saved.v, at(6), 6)[0], w.age(at(8).saved.w, at(8), 8)[0], w.age(at(11).saved.w, at(11), 11)[0]],
  ended: at(12).ended.state, said: events.map(w.say)}}));""")
    told = json.loads(subprocess.run(["node", str(script)], capture_output=True, text=True, check=True).stdout)
    assert (told["calling"], told["after"], told["first"], told["ended"]) == ("m", None, ["A", "B"], "B")
    assert told["ages"] == ["just", "before", "just", "here"]
    assert told["said"][3] == ["", "m, permitted by X_EX, Y_EX"] and told["said"][6] == ["refused", "why"] and told["said"][8] is None        # the notice says it
    assert told["said"][9] == ["error", "n was called and failed: refused"] and told["said"][10] == ["error", "n: no_such_part"]
    assert told["said"][11] == ["state", "ended in B: 1 refused, 0 other errors, 2 choices not valid"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_script_never_mixes_runs_and_says_what_it_does_not_know(tmp_path: Path) -> None:
    script = tmp_path / "try.js"
    script.write_text(f"""const w = require({json.dumps(str(EXAMPLES.parent / 'chaperone' / 'static' / 'watch.js'))});
const e = (n, event) => ({{n_event: n, event}});
let runs = {{}}; const out = [];
const look = () => out.push([runs.f.run, runs.f.events.length, runs.f.newer ? [runs.f.newer.run, runs.f.newer.events.length] : null]);
w.take(runs, 'f', 'one', [e(1, 'start'), e(2, 'state')], true); look();
w.take(runs, 'f', 'two', [e(3, 'state')], true); look();                       // another run's event, with no start: not this run's
w.take(runs, 'f', 'one', [e(2, 'state'), e(3, 'end')], true); look();          // one it has, and a new one
w.take(runs, 'f', 'two', [e(1, 'start')], false); look();                      // a new run while another place is looked at
w.take(runs, 'f', 'two', [e(2, 'state')], false); look();
w.newest(runs, 'f'); look();
w.take(runs, 'f', 'three', [e(1, 'start')], true); look();
console.log(JSON.stringify({{out, said: [w.where(false, null, 0, true), w.where(false, {{run: 'r', events: [1, 2]}}, 2, true), w.where(true, null, 0, true),
  w.where(true, {{run: 'r', events: [1, 2]}}, 1, false), w.where(true, {{run: 'r', events: [1, 2], newer: {{run: 's'}}}}, 1, false), w.where(true, {{run: 'r', events: [1, 2]}}, 2, true)]}}));""")
    told = json.loads(subprocess.run(["node", str(script)], capture_output=True, text=True, check=True).stdout)
    assert told["out"] == [["one", 2, None], ["one", 2, None], ["one", 3, None], ["one", 3, ["two", 1]], ["one", 3, ["two", 2]], ["two", 2, None], ["three", 1, None]]
    assert told["said"] == ["Not connected: no event arrives.", "Not connected: no event arrives. Run r, event 2 of 2.", "No run is kept.",
                            "Run r, event 1 of 2.", "Run r, event 1 of 2. A newer run has started: “Follow the run” shows it.",
                            "Run r, event 2 of 2, following."]


def test_a_reset_is_told_to_every_open_page(desk) -> None:
    session, visitor = desk
    visitor.enter()
    with opened(session) as page:
        assert json.loads(page.recv(timeout=5)) == {"runs": []}
        assert session.reset().startswith("Reset:")
        assert json.loads(page.recv(timeout=5)) == {"runs": []}


def test_an_error_route_to_the_state_itself_is_not_drawn(tmp_path: Path) -> None:
    from tests.test_engine import copy_of
    folder = copy_of(tmp_path, "refund_desk", ("workflows/refund.yaml", "on_error: AGENT_ERROR", "on_error: AGENT"))
    arrows = graph(load_project(folder, "demo"))["workflows"]["refund"]["arrows"]
    assert not [a for a in arrows if a["error"] and a["from"] == a["to"]]


def test_a_port_is_taken_once_and_an_address_can_be_opened(tmp_path: Path) -> None:
    project = load_project(EXAMPLES / "refund_desk", "demo")
    first = Session(project, tmp_path / "a", live=True)
    with pytest.raises(Problem, match=f"port {first.port}: Address already in use"):      # before the first has begun to serve
        Session(project, tmp_path / "b", port=first.port, live=True)
    first.server.server_close()
    other = Session(project, tmp_path / "c", host="::1", live=True)
    assert other.address.startswith(f"http://[::1]:{other.port}/?token=")
    other.server.server_close()
