"""The user interface: a web page served from this machine (specification 2.13).

The client of kind `web` gives a project's modules four elements: show, describe, enter, choose. `Session` serves the
page on 127.0.0.1 only, unless the user names another address at start. The page's address includes a token. `Session`
starts runs, each in its own thread. It refuses to start one until the current result of the pre-run check is accepted,
or, in the page in four steps, until each possible violation has an answer. The page displays the conversation, the runs,
the panes of ui.yaml, the pre-run result (accepted here, or at the terminal before), and the states of each workflow.

Every value is escaped where it is put into the page (`_e`), whatever it is and wherever it came from. The page runs
one script written here and the files of `static/` (watch.js, run.js, flow.js, cytoscape.min.js); nothing taken from a value is ever a
script, a style or an address.

Two servers can serve the page, with the same answers (`answer_get`, `answer_post`): the standard library's, and FastAPI's
(chaperone.live), which adds the tabs "Watch" and "Run" (`static/run.js` draws a workflow as its file is written). A run's refusals are displayed in red in the conversation as they
happen, and its counts beside it.
"""

from __future__ import annotations

import hashlib
import colorsys
import hmac
import html
import inspect
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path as FilePath
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from . import __version__, prerun
from .clients import Endpoint, Scripted, build_tools
from .engine import Outcome, Run
from .errors import ConfigError
from .load import Project, described_tools, put_values
from .store import Store
from .values import Problem, show_path
from .workflow import reference, successors

STATIC = FilePath(__file__).with_name("static")
REFUSED_SECONDS = 1.8                                       # extra wait after a refused or failed step, for a run that waits after each step
FIELD_TYPES = ("text", "email_list")                        # the types the enter element knows
_ADDRESS = re.compile(r"[^@\s,;<>\"']+@[^@\s,;<>\"']+\.[^@\s,;<>\"']+")


def _e(value: Any) -> str:
    """`value` as text that is safe anywhere in the page: in an element and in a quoted attribute."""
    return html.escape(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), quote=True)


# ---- the conversation: what the elements show and ask ----------------------------------------------------------------

class Page:
    def __init__(self) -> None:
        self._changed = threading.Condition()
        self.transcript: list[dict[str, Any]] = []
        self.pending: list[dict[str, Any]] = []            # elements waiting for the user
        self.version = 0
        self._ids = 0

    def _add(self, entry: dict[str, Any]) -> None:
        with self._changed:
            self.transcript.append(entry)
            self.version += 1

    def clear(self) -> None:
        """Empty the transcript and the pending elements, for a page that shows the conversation of one run. The
        version is incremented, so a page that polls it sees a change."""
        with self._changed:
            self.transcript, self.pending = [], []
            self.version += 1

    def show(self, report: Any, marks: Any, style: Any) -> None:
        self._add({"kind": "show", "report": report, "marks": marks, "style": style})

    def notice(self, event: dict[str, Any]) -> None:
        """A refusal, an error or a choice that is not valid: names and labels, never a value."""
        self._add({"kind": "notice", "event": event})

    def mark(self, text: str) -> None:
        """A line between runs: what changed for those after it."""
        self._add({"kind": "mark", "text": text})

    def ask(self, kind: str, prompt: str, **more: Any) -> Any:
        """Display an element and wait until the user presses its button or closes it."""
        with self._changed:
            self._ids += 1
            element = {"id": self._ids, "kind": kind, "prompt": prompt, "feedback": [], "typed": {}, "done": False, **more}
            self.pending.append(element)
            self.version += 1
            self._changed.wait_for(lambda: element["done"])
            self.pending.remove(element)
            self.transcript.append({"kind": "answered", "element": element})
            self.version += 1
            return element["answer"]

    def answer(self, element_id: int, form: dict[str, list[str]], closed: bool) -> None:
        """What the user sent for the element `element_id`. A value of an enter element that cannot be parsed keeps
        the element open, with what is wrong said beside what was typed."""
        with self._changed:
            element = next((e for e in self.pending if e["id"] == element_id and not e["done"]), None)
            if element is None:
                return
            kind = element["kind"]
            if closed:
                element["closed"] = True
                element["answer"] = ("" if kind == "describe" else [] if kind == "choose" else
                                     {name: [] if type_ == "email_list" else "" for name, type_ in element["fields"].items()})
            elif kind == "describe":
                element["answer"] = form.get("text", [""])[0]
            elif kind == "choose":
                ticked = {int(i) for i in form.get("item", []) if i.isdigit()}
                element["answer"] = [item for index, item in enumerate(element["items"])
                                     if index in ticked and item not in element["already"]]
            else:
                parsed, feedback = {}, []
                for name, type_ in element["fields"].items():
                    typed = form.get(f"field_{name}", [""])[0]
                    element["typed"][name] = typed
                    if type_ == "text":
                        parsed[name] = typed.strip()
                        continue
                    lines = [line.strip() for line in typed.splitlines() if line.strip()]
                    for number, line in enumerate(lines, 1):
                        if not _ADDRESS.fullmatch(line):
                            feedback.append(f"{name}, line {number}: “{line}” is not an address. Remove it or complete it.")
                    parsed[name] = lines
                element["feedback"] = feedback
                self.version += 1
                if feedback:
                    self._changed.notify_all()
                    return
                element["answer"] = parsed
            element["done"] = True
            self._changed.notify_all()


class WebClient:
    """What a module on a tool of kind `web` is passed as `ctx`."""

    def __init__(self, page: Page, show_updates: bool = False) -> None:
        self._page, self._show_updates = page, show_updates

    def show(self, report: Any, marks: Any, style: Any = None, update: bool = False) -> None:
        """Displays a value. With `update`, the value is news of what a run is doing, and it is displayed only when
        ui.yaml says `show_updates: true`; the call is checked and recorded either way."""
        if not update or self._show_updates:
            self._page.show(report, marks, style)

    def describe(self, prompt: str) -> str:
        return self._page.ask("describe", prompt)

    def enter(self, prompt: str, fields: dict[str, str]) -> dict[str, Any]:
        for name, type_ in fields.items():
            if type_ not in FIELD_TYPES:
                raise Problem("bad_field", f"the field {name} has the type {type_}; the types are {', '.join(FIELD_TYPES)}")
        return self._page.ask("enter", prompt, fields=dict(fields))

    def choose(self, items: list[Any], prompt: str, already: list[Any] | None = None) -> list[Any]:
        """The items the user ticks. An item equal to one of `already` is displayed ticked and locked, and is not
        returned."""
        return self._page.ask("choose", prompt, items=list(items), already=list(already or []))


# ---- a session: the project, its runs, the server --------------------------------------------------------------------

class Session:
    def __init__(self, project: Project, state: str | FilePath, port: int = 0, host: str = "127.0.0.1", live: bool = False,
                 approve_on_page: bool = False, loader: Callable[[Any, str | None], tuple[Project, str]] | None = None,
                 flow: bool = False, projects: list[dict[str, str]] | None = None) -> None:
        """`live`: served by FastAPI, with the tabs "Watch" and "Run" (chaperone.live). `approve_on_page`: the pre-run
        result is accepted on the page, by whoever has its address, instead of at the terminal. `host`: the address the
        page is served on. The default serves this machine only. With another address, such as 0.0.0.0 for every
        network the machine is on, the token is the only protection between that network and the page, and it
        travels unencrypted."""
        self.project, self.state, self.approve_on_page = project, FilePath(state), approve_on_page
        # `flow`: the page is four steps (project, scenario, approve, run) and the old page's tabs are not served. `projects`: what the
        # first step lists. `loader(folder, setup)`: returns a project loaded under a setup, and its state folder; used to open another project or a scenario's setup.
        self.flow, self.projects, self._loader = flow, projects or [], loader
        self.initialized = False                             # the step Run was entered: from then only the editable values can be set
        # The scenario in force (scenarios.yaml): at a start, the first one of this setup. `edits`: the values the user set after it was chosen.
        self.chosen: dict[str, Any] | None = next((one for one in project.scenarios if one["setup"] in (None, project.setup)), None)
        self.edits: dict[str, Any] = {}
        self.watchers: list[Callable[[dict[str, Any]], None]] = []           # told of each event of each run, as it happens
        self._one_at_a_time = threading.RLock()             # whatever changes the project, the scenario, a value, the approval or the runs
        # Set by the tab "Run" (`pace`): how long a run waits after each step that tab displays, and whether it is held there.
        # Initially no wait and not held, so a run started without that tab (by a test or the old page) never waits.
        self._pace = threading.Condition()
        self.step_seconds, self.held, self._steps = 0.0, False, 0
        self._checked: tuple[str, prerun.Result] | None = None
        self._fresh()
        self._apply()
        self.token = secrets.token_urlsafe(24)
        self.live = live
        try:
            if live:
                from .live import LiveServer
                self.server: Any = LiveServer(self, host, port)
            else:
                self.server = ThreadingHTTPServer((host, port), _handler(self))
        except OSError as problem:
            raise Problem("not_served", f"the page cannot be served at {host}, port {port}: {problem.strerror or problem}") from None
        self.host, self.port = host, self.server.server_address[1]
        self.local_only = host in ("127.0.0.1", "localhost", "::1")
        shown = "<this machine's address>" if host in ("0.0.0.0", "::") else f"[{host}]" if ":" in host else host
        self.address = f"http://{shown}:{self.port}/?token={self.token}"

    def _fresh(self) -> None:
        page = Page()                                        # the tools first: a tool that cannot be built raises before the session changes
        tools = build_tools(self.project, lambda tool: WebClient(page, bool(self.project.ui.get("show_updates"))), self.state)
        self.page, self.tools = page, tools
        self.store = Store(self.state / "store.json", self.project.stores)
        self.runs: dict[str, dict[str, Any]] = {}          # workflow -> {run, thread, outcome}

    def running(self) -> list[str]:
        return [name for name, entry in self.runs.items() if entry["thread"].is_alive()]

    def stop(self, workflow: str) -> str:
        """Ask the run of `workflow` to stop. It ends before its next step: a call in progress finishes first. Every
        element that waits for the user is closed, so a run that waits on one goes on to its next step and ends."""
        if workflow not in self.running():
            return f"{workflow} is not running."
        self.runs[workflow]["run"].stop = True
        for element in list(self.page.pending):
            self.page.answer(element["id"], {}, closed=True)
        return ""

    def pace(self, how: str, milliseconds: str = "") -> str:
        """From the tab "Run". `run`: each run waits `milliseconds` after each step that tab displays. `pause`: each run
        is held after its next step. `step`: a held run goes on by one step. Returns what to tell the user, or ""."""
        with self._pace:
            if how == "run" and milliseconds.isdigit() and int(milliseconds) <= 10000:
                self.step_seconds, self.held, self._steps = int(milliseconds) / 1000, False, 0
            elif how == "pause":
                self.held, self._steps = True, 0
            elif how == "step":
                self.held, self._steps = True, self._steps + 1
            else:
                return "Not changed: the speed is `run` with a number of milliseconds up to 10000, `pause` or `step`."
            self._pace.notify_all()
        return ""

    def _wait(self, entry: dict[str, Any], event: dict[str, Any]) -> None:
        """In a run's own thread, before an event is told. The tab "Run" displays a run as steps (run.js, `build`): a
        state with no step call_one_of is one step; in a state with one, each call of the module that chooses or of a
        module offered is a step, and so is a choice that called nothing. When this event starts the next step and the
        previous step is displayed, wait as `pace` set, so a module is called only after the step before it was
        displayed for that long. A refused call is not made, and its step waits the same way. A stop ends the wait."""
        chooser, offered = entry["agents"].get(event.get("state"), (None, ()))
        kind = event["event"]
        mine = kind in ("calling", "call") and (event["call"] == chooser or event["call"] in offered)
        if not (kind == "state" or mine or kind == "attempt" and chooser is not None and not entry["picked"]):
            return
        if entry["displayed"]:
            with self._pace:
                until = time.monotonic() + self.step_seconds + (REFUSED_SECONDS if self.step_seconds and entry["bad"] else 0)
                while not entry["run"].stop:
                    if self.held and self._steps:
                        self._steps -= 1
                        break
                    left = until - time.monotonic()
                    if not self.held and left <= 0:
                        break
                    self._pace.wait(0.2 if self.held else min(left, 0.2))
        entry["displayed"] = kind in ("call", "attempt") or kind == "state" and chooser is None
        entry["bad"] = kind == "attempt" or bool(event.get("error"))
        if kind == "call":
            entry["picked"] = event["call"] != chooser

    def kept_files(self) -> list[FilePath]:
        """The files this system keeps in the state folder: the store, the acceptance, the logs, a calendar file with
        its record and history. A file the user wrote (the lines of a `text_file` client) is not among them."""
        names = ["store.json", "accepted.json", "user_exceptions.yaml", "acknowledged_risks.yaml", "access.jsonl", "llm.jsonl", "mail.jsonl", "calendar.jsonl"]
        for spec in self.project.tools.values():
            kind = spec["client"].get("kind")
            if kind in ("calendar_file", "google_calendar"):  # for Google, the record of the calendar's id is kept:
                base = FilePath(str(spec["client"]["file"]))  # without it the next write would make a second calendar
                names += ([base.name] if kind == "calendar_file" else []) + [base.with_suffix(".entries.json").name, base.with_suffix(".history.jsonl").name]
        requests = self.state / "llm_requests"              # each request to an LLM server, when the setup keeps them
        return ([self.state / name for name in names if (self.state / name).is_file()]
                + (sorted(requests.glob("*.json")) if requests.is_dir() else []))

    def reset(self) -> str:
        """Delete every file of `kept_files`, and begin again: no run, no conversation, no acceptance. Refused while
        a run is in progress. Returns what to tell the user."""
        with self._one_at_a_time:
            return self._reset()

    def _reset(self) -> str:
        if self.running():
            return f"Not reset: {', '.join(self.running())} is running. Stop it first."
        for name, spec in self.project.tools.items():       # entries on Google would be left there with no record of them
            if spec["client"].get("kind") == "google_calendar" and self.tools[name].entries():
                return (f"Not reset: {len(self.tools[name].entries())} entries of this system are on Google Calendar. "
                        f"Run a workflow that removes them first.")
        files = self.kept_files()
        for file in files:
            file.unlink()
        prerun.forget_user_exceptions(self.project)          # user_exceptions.yaml was among the deleted files
        self._fresh()
        self._tell({"runs": []})
        return f"Reset: {len(files)} file(s) deleted from {self.state}. Nothing is accepted, monitored or handled."

    def result(self) -> tuple[prerun.Result, dict[str, Any] | None]:
        """The result of the pre-run check, and its acceptance, read now. The check is made again when the exceptions,
        or a value that names a tool, changed."""
        self._apply()                                        # the values in force first: one that names a tool decides the facts that are checked
        in_force = json.dumps([[e["id"], e["rule"], e["except"]] for e in self.project.exceptions])
        if self._checked is None or self._checked[0] != in_force:
            self._checked = (in_force, prerun.check(self.project))
        return self._checked[1], prerun.acceptance_of(self._checked[1], self.state)

    def start(self, workflow: str, paced: bool = False) -> str:
        """Start a run of `workflow` in its own thread. `paced`: from the tab "Run", so the run waits as `pace` set.
        Any other start resets the pace to no wait. Returns what to tell the user, or "" when it started."""
        with self._one_at_a_time:                            # two concurrent starts would make two runs, one of them not on the page
            return self._start(workflow, paced)

    def _start(self, workflow: str, paced: bool = False) -> str:
        if not paced:
            self.pace("run", "0")
        if workflow not in self.project.workflows:
            return f"{workflow} is not a workflow of this project."
        if self.flow:                                        # a run starts when each possible violation has an answer: an exception, or kept forbidden
            if _unresolved(self, self.result()[0]):
                return "Nothing runs until each possible violation has an answer: see the step Approve."
            self.initialized = True
        elif self.result()[1] is None:
            return ("Nothing runs until it is approved: see “Approvals required” on the tab Conversation." if self.approve_on_page else
                    "Nothing runs until the result of the pre-run check is accepted, at the terminal: stop the program and start it again.")
        if workflow in self.runs and self.runs[workflow]["thread"].is_alive():
            return f"{workflow} is already running."
        if self.flow and paced and not self.running():       # in the four steps, the conversation above the drawing is of the run that starts now
            self.page.clear()
        self._apply()
        tools = {name: tool.fresh() if isinstance(tool, Scripted) else tool for name, tool in self.tools.items()}
        run = Run(self.project, tools, self.store, self.state / "access.jsonl")
        run.observer = lambda event: self._observe(workflow, run.id, event)
        # For `_wait`. `agents`: for each state with a step call_one_of, the module that chooses and the modules offered. `picked`: the
        # last choice called a module. `displayed`: the tab "Run" displays a step that the run has not waited after. `bad`: that step was
        # refused or failed. `told`: how many of the run's events the pages were told.
        agents = {name: (step["chosen_by"], set(step["call_one_of"])) for name, state in self.project.workflows[workflow].states.items()
                  for step in state.get("steps") or [] if "call_one_of" in step}
        entry: dict[str, Any] = {"run": run, "outcome": None, "shown": [], "agents": agents, "picked": False, "displayed": False, "bad": False, "told": 0, "said": []}
        if self.live and self.project.ui.get("show_values"):   # the tab "Run": what the rules permit of each value (Run._shown)
            run.display = lambda item: (entry["shown"].append(item), self._tell({"workflow": workflow, "run": run.id, "shown": item}))

        def work() -> None:
            try:
                entry["outcome"] = run.run(workflow)
            finally:
                with self.page._changed:
                    self.page.version += 1
        entry["thread"] = threading.Thread(target=work, name=f"run {workflow}", daemon=True)
        self.runs[workflow] = entry
        entry["thread"].start()
        return ""

    def scenario(self, name: str) -> str:
        """Put the scenario `name` (scenarios.yaml) in force: its values, and its setup when it names another one. The
        project is then loaded under that setup, with that setup's state folder, before any check or run. Refused
        while a run is in progress. Returns what to tell the user, or ""."""
        with self._one_at_a_time:
            chosen = next((one for one in self.project.scenarios if one["name"] == name), None)
            if chosen is None:
                return f"{name} is not a scenario of this project."
            told = self._under(chosen["setup"] or self.project.setup, "the scenario needs")
            if told:
                return told
            self.chosen, self.edits, self.runs, self.initialized = chosen, {}, {}, False
            self.page.clear()                                # what the runs of another scenario displayed is not of this one
            self._apply()
            self._tell({"runs": []})
            return ""

    def _under(self, setup: str, why: str) -> str:
        """Load this project under `setup`, with that setup's state folder, when it is another one. Returns what to
        tell the user when it was not done, or ""."""
        if self.running():
            return f"Not changed: {', '.join(self.running())} is running. Stop it first."
        if setup == self.project.setup:
            return ""
        if self._loader is None:
            return f"Not changed: {why} the setup {setup}. Start the program with --setup {setup}."
        before = self.project, self.state, self._checked
        try:
            project, state = self._loader(self.project.folder, setup)
            self.project, self.state, self._checked = project, FilePath(state), None
            self._fresh()
        except ConfigError as error:
            return f"Not changed: the setup {setup} has {len(error.issues)} problem(s). The first: {error.issues[0]}"
        except Problem as problem:                           # a tool of that setup cannot be built, such as a database that is not there
            self.project, self.state, self._checked = before
            return f"Not changed: {problem}"
        return ""

    def open(self, folder: str) -> str:
        """Load another project of the list (the page's first step), under its default setup. Refused while a run
        is in progress. Returns what to tell the user, or \"\"."""
        with self._one_at_a_time:
            if self._loader is None or folder not in [one["folder"] for one in self.projects]:
                return f"{folder} is not a project of this page."
            if self.running():
                return f"Not changed: {', '.join(self.running())} is running. Stop it first."
            before = self.project, self.state, self._checked
            try:
                project, state = self._loader(folder, None)
                self.project, self.state, self._checked = project, FilePath(state), None
                self._fresh()
            except ConfigError as error:
                return f"Not opened: {folder} has {len(error.issues)} problem(s). The first: {error.issues[0]}"
            except Problem as problem:                       # a tool of that project cannot be built: the project that was open stays open
                self.project, self.state, self._checked = before
                return f"Not opened: {problem}"
            self.chosen = next((one for one in project.scenarios if one["setup"] in (None, project.setup)), None)
            self.edits, self.initialized = {}, False
            self._apply()
            self._tell({"runs": []})
            return ""

    def _apply(self) -> None:
        """What each declared value is now: its default, then the scenario's, then what the user set. When a value
        that names a tool changed (`from_value`), the modules have other facts, and the pre-run check is made again."""
        if put_values(self.project, {name: spec["default"] for name, spec in self.project.values.items()}
                      | (self.chosen or {}).get("values", {}) | self.edits):
            self._checked = None

    def editable(self) -> list[dict[str, Any]]:
        """The values the user may set on the page (system.yaml, `editable: true`), each with what it is now."""
        self._apply()
        return [{"name": name, "value": self.project.values_now[name], "description": spec["description"]}
                for name, spec in self.project.values.items() if spec["editable"]]

    def every_value(self) -> list[dict[str, Any]]:
        """Every declared value, with what it is now and its labels: for the page's step Scenario. `one_of`: the allowed
        values, each with what the setup says of the tool of that name, if any."""
        self._apply()
        return [{"name": name, "value": self.project.values_now[name], "description": spec["description"], "adds": spec["adds"],
                 "editable": spec["editable"], "one_of": _choices(self.project, spec["one_of"]) if spec["one_of"] else None}
                for name, spec in self.project.values.items()]

    def set_value(self, name: str, text: str) -> str:
        """Set a value from what the user typed. An editable one at any time: a list is given with commas, and each
        part is read as the default's parts are (a text, a whole number, a number, true or false). Any declared one in the
        page's step Scenario, before the step Run is entered: one that is not a text, a number or a list of those is
        typed as JSON, and must be of the default's kind. Refused while a run is in progress."""
        def read(part: str, like: Any) -> Any:
            if isinstance(like, bool):
                if part.strip().lower() not in ("true", "false"):
                    raise ValueError("true or false")
                return part.strip().lower() == "true"
            return int(part) if isinstance(like, int) else float(part) if isinstance(like, float) else part
        with self._one_at_a_time:
            spec = self.project.values.get(name)
            if spec is None or not (spec["editable"] or self.flow and not self.initialized):
                return f"{name} is not a value that can be set here."
            if self.running():
                return f"Not changed: {', '.join(self.running())} is running. Stop it first."
            default = spec["default"]
            if spec["one_of"]:                               # one of those, written as the file writes it
                chosen = [option for option in spec["one_of"] if str(option) == text]
                if not chosen:
                    return f"Not changed: {name} must be one of {', '.join(str(option) for option in spec['one_of'])}."
                self.edits[name] = chosen[0]
                self._apply()
                return ""
            scalar = lambda value: isinstance(value, (str, int, float, bool))
            if not (scalar(default) or isinstance(default, list) and all(scalar(item) for item in default)):
                try:
                    typed = json.loads(text)
                except ValueError:
                    typed = None
                if type(typed) is not type(default):
                    return f"Not changed: {name} is typed as JSON, and is a {'mapping' if isinstance(default, dict) else 'list'}."
                self.edits[name] = typed
                self._apply()
                return ""
            try:
                self.edits[name] = ([read(part.strip(), default[0] if default else "") for part in text.split(",") if part.strip()]
                                    if isinstance(default, list) else read(text, default))
            except ValueError as problem:
                return f"Not changed: {name} is {'a list of ' if isinstance(default, list) else ''}{type(default[0] if isinstance(default, list) and default else default).__name__} values ({problem})."
            self._apply()
            return ""

    def begin(self) -> str:
        """The step Run is entered. Refused while a possible violation has no answer. Returns what to tell the user, or \"\"."""
        with self._one_at_a_time:
            if _unresolved(self, self.result()[0]):
                return "Each possible violation needs an answer first."
            self.initialized = True
            return ""

    def approve(self, form: dict[str, list[str]]) -> str:
        """The answer to the box "Approvals required". Only what that box displayed is accepted. Returns what to tell
        the user, or "" when it was recorded; on the old page, a project with one workflow is then started."""
        field = lambda name: form.get(name, [""])[0]
        with self._one_at_a_time:
            if self.running():
                return f"Nothing was recorded: {', '.join(self.running())} is running."
            result, acceptance = self.result()
            if acceptance and not self.flow:                 # in the four steps an answer can follow another: "Permit everything" after a risk was acknowledged
                return f"Nothing was recorded: it is already approved, by {acceptance['by']}, {acceptance['at']}."
            blocks = prerun.by_rule(self.project, result, prerun.acknowledged(self.state))
            if not hmac.compare_digest(field("result").encode(), asked(result, blocks).encode()):
                return "Nothing was recorded: what is approved changed after this page was drawn. It is displayed again below."
            choice = field("choice")
            if self.flow:                                    # one answer for a module, under each rule that it could violate and that remains
                open_ = {module: {rule: one["open"] for rule, one in rules.items() if one["open"]} for module, rules in _found(self, result).items() if _state(rules) == "unresolved"}
                answers = {module: field(f"module:{module}") if choice == "each" else choice for module in open_}
            else:
                open_ = [block for block in blocks if block["open"]]
                answers = {block["rule"]: field(f"rule:{block['rule']}") if choice == "each" else choice for block in open_}
            if (choice not in ("forbid", "permit", "each") or any(answer not in ("permit", "forbid") for answer in answers.values())
                    or choice == "permit" and not self.project.ui.get("offer_permit_all")):
                return "Nothing was recorded: each possible violation needs an answer."
            how = {"each": "on the page: one answer for each possible violation", "permit": "on the page: everything permitted",
                   "forbid": "on the page: every possible violation kept forbidden" if open_ else "on the page"}[choice]
            if self.flow:                                    # Except: one exception per remaining rule, naming only this module, so Reset can remove it per module
                ids, added = {e["id"] for e in self.project.exceptions}, []
                for module, rules in open_.items():
                    for rule, calls in rules.items() if answers[module] == "permit" else []:
                        added.append(prerun.user_exception(ids, rule, calls))
                        ids.add(added[-1]["id"])
                risked = [(rule, call) for module, rules in open_.items() if answers[module] == "forbid" for rule, calls in rules.items() for call in calls]
            elif choice == "permit":
                added, risked = [block["permits_all"] for block in blocks if block["permits_all"]], []
            else:
                added = [block["proposed"] for block in open_ if answers[block["rule"]] == "permit"]
                risked = [(block["rule"], call) for block in open_ for call in block["open"] if answers[block["rule"]] == "forbid"]
            before = list(self.project.exceptions)
            try:
                entry, said = prerun.approve(self.project, result, self.state, added, risked, field("by").strip() or "unnamed", how)
            except OSError as problem:                       # a file that was written is read at the next start, and is accepted before a run
                self.project.exceptions[:] = before
                return f"Not approved: the approval could not be written in {self.state} ({type(problem).__name__})."
            if entry is None:
                return " ".join(said)
            self.page.mark(f"Approved {how}.")
            return self._start(next(iter(self.project.workflows))) if len(self.project.workflows) == 1 and not self.flow else ""

    def withdraw(self, what: str = "") -> str:
        """Withdraws the approval, so that it can be given again. `what`, from the step Approve: "exceptions" or "risks",
        and only the user-approved exceptions, or only the acknowledged risks, are deleted; or "module:NAME", and only
        what was added for that module is. Returns what to tell the user, or ""."""
        with self._one_at_a_time:
            if self.running():
                return f"Not withdrawn: {', '.join(self.running())} is running. Stop it first."
            if what.startswith("module:"):                   # the Reset button of one module, on the step Approve
                prerun.withdraw_module(self.project, self.state, what.split(":", 1)[1])
            else:
                prerun.withdraw(self.project, self.state, exceptions=what != "risks", risks=what != "exceptions")
            if not self.flow:                                # the four steps display what is in force; their conversation is of one run
                self.page.mark("The approval was withdrawn.")
            return ""

    def _observe(self, workflow: str, run: str, event: dict[str, Any]) -> None:
        """Told by a run of each thing it does, in the run's own thread."""
        entry = self.runs.get(workflow)
        if entry is not None and entry["run"].id == run:
            self._wait(entry, event)
            entry["told"] = event["n_event"]                 # set after `_wait`: a page that opens now is not sent an event the run is held before
        mine = entry is not None and entry["run"].id == run
        if event["event"] == "notice":                       # add the error's message, which the notice lacks (it has only the type), unless the error is a refusal
            why = entry.pop("why", "") if mine and event["what"] != "refused" else ""
            self.page.notice({**event, "text": f"{event['text']} {why}"} if why else event)
        self._tell({"workflow": workflow, "run": run, "event": event})
        if event["event"] == "call" and event.get("error") and mine:
            # The error's message, as the tab Log displays it (`_said`). What a module wrote is in it only when the rules permit a call of `log` with it.
            said = {"n_event": event["n_event"], "text": _said(entry["run"].reasons.get(event["n"] - 1, {}))}
            entry["said"].append(said)
            if event["error"]["type"] != "refused" and said["text"]:
                entry["why"] = f"The error {event['error']['type']} of {event['call']}: {said['text']}."
            self._tell({"workflow": workflow, "run": run, "said": said})

    def _tell(self, message: dict[str, Any]) -> None:
        for tell in list(self.watchers):
            tell(message)

    def serve_forever(self) -> None:
        self.server.serve_forever()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# ---- drawing ------------------------------------------------------------------------------------------------------------

def _labels_at(marks: Any, path: tuple[Any, ...]) -> list[str]:
    for step in path:
        if isinstance(marks, dict) and step in marks:
            marks = marks[step]
        elif isinstance(marks, list) and isinstance(step, int) and step < len(marks):
            marks = marks[step]
        else:
            return []
    return [m for m in marks if isinstance(m, str)] if isinstance(marks, list) and all(isinstance(m, str) for m in marks) else []


def _scalars(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    if isinstance(value, dict):
        return [p for key, inner in value.items() for p in _scalars(inner, path + (key,))]
    if isinstance(value, list):
        return [p for index, inner in enumerate(value) for p in _scalars(inner, path + (index,))]
    return [path]


def _chips(labels: list[str], ui: dict[str, Any]) -> str:
    order = list(ui.get("labels", {}))
    known = sorted((l for l in labels if l in order), key=order.index) + [l for l in labels if l not in order]
    return "".join(f'<span class="chip lab{order.index(l) if l in order else "x"}">{_e(ui["labels"][l]["words"] if l in order else l)}</span>'
                   for l in known)


def _first(labels: list[str], ui: dict[str, Any]) -> str:
    order = list(ui.get("labels", {}))
    known = sorted((l for l in labels if l in order), key=order.index)
    return f"lab{order.index(known[0])}" if known else "labx"


def render_report(report: Any, marks: Any, ui: dict[str, Any], style: Any = None) -> str:
    """A shown value. A part with labels is one outline that holds the value and the words of its labels, in the
    colour of the first of them ui.yaml lists. When every part has the same labels, the box has one bar in that
    colour and the labels once, in its heading."""
    layout = (ui.get("styles", {}).get(style or ui.get("default_style"), {}) or {}).get("layout")
    sets = [tuple(sorted(_labels_at(marks, path))) for path in _scalars(report)]
    whole = list(sets[0]) if sets and sets[0] and all(s == sets[0] for s in sets) and len(sets) > 1 else []

    def scalar(value: Any, path: tuple[Any, ...]) -> str:
        labels = [] if whole else _labels_at(marks, path)
        text = f'<span class="val">{_e(value)}</span>'
        return f'<span class="lv {_first(labels, ui)}">{text}{_chips(labels, ui)}</span>' if labels else text

    def node(value: Any, path: tuple[Any, ...]) -> str:
        if isinstance(value, dict):
            return '<div class="fields">' + "".join(
                f'<div class="part"><span class="key">{_e(str(key))}</span>{node(inner, path + (key,))}</div>'
                for key, inner in value.items()) + "</div>"
        if isinstance(value, list):
            if layout == "table" and value and all(isinstance(item, dict) for item in value):
                columns = list(dict.fromkeys(key for item in value for key in item))
                head = "".join(f"<th>{_e(str(c))}</th>" for c in columns)
                rows = "".join("<tr>" + "".join(f"<td>{node(item[c], path + (i, c)) if c in item else ''}</td>" for c in columns) + "</tr>"
                               for i, item in enumerate(value))
                return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>'
            if not value:
                return '<span class="key">none</span>'
            return '<div class="items">' + "".join(f'<div class="part">{node(item, path + (i,))}</div>' for i, item in enumerate(value)) + "</div>"
        return scalar(value, path)

    if layout == "passages" and _is_passages(report):
        return '<div class="report">' + "".join(_group(group, marks, (i,), ui) or f'<div class="part">{node(group, (i,))}</div>'
                                                for i, group in enumerate(report)) + "</div>"
    heading = f'<div class="rhead">{_chips(whole, ui)}<span class="key">every part</span></div>' if whole else ""
    return f'<div class="report{" whole " + _first(whole, ui) if whole else ""}">{heading}{node(report, ())}</div>'


def _is_passages(report: Any) -> bool:
    """Whether a shown value has the form the layout `passages` draws (specification 2.13): a list of groups, each a
    dictionary whose `passages` is a list of dictionaries, each with `pieces`, a list of dictionaries with a text
    under `text`; every other value of a group and of a passage is a scalar."""
    def scalars_but(value: dict[str, Any], key: str) -> bool:
        return all(not isinstance(inner, (dict, list)) for name, inner in value.items() if name != key)
    return (isinstance(report, list) and bool(report) and all(
        isinstance(group, dict) and isinstance(group.get("passages"), list) and scalars_but(group, "passages") and all(
            isinstance(passage, dict) and isinstance(passage.get("pieces"), list) and scalars_but(passage, "pieces") and all(
                isinstance(piece, dict) and isinstance(piece.get("text"), str) and scalars_but(piece, "")
                for piece in passage["pieces"])
            for passage in group["passages"])
        for group in report))


def _group(group: dict[str, Any], marks: Any, path: tuple[Any, ...], ui: dict[str, Any]) -> str:
    """One group of the layout `passages`: a box in the colour of its labels, with the labels once; its heading is the
    group's own values; each passage is closed on its pieces marked `first`, and opens to all of its pieces. The page
    writes the mark of a gap; every text is a value, escaped. Returns "" when the parts of the group do not all
    carry the same labels: the group is then drawn as any value, each part with its own labels."""
    sets = {tuple(sorted(_labels_at(marks, path + inner))) for inner in _scalars(group)}
    if len(sets) != 1:
        return ""
    labels = list(sets.pop())

    def piece(one: dict[str, Any], opened: bool) -> str:
        level = one.get("level") if isinstance(one.get("level"), int) and not isinstance(one.get("level"), bool) and 0 <= one.get("level") <= 3 else 0
        classes = [f"em{level}"] + (["quoted"] if one.get("quoted") is True else []) + (["rest"] if opened and one.get("first") is not True else [])
        return f'<span class="{" ".join(classes)}">{_e(one["text"])}</span>'

    def passage(one: dict[str, Any]) -> str:
        caption = " · ".join(_e(value) for name, value in one.items() if name != "pieces")
        closed, hidden = [], False
        for each in one["pieces"]:
            if each.get("first") is True:
                closed.append(('<span class="gap">[…]</span> ' if hidden else "") + piece(each, False))
                hidden = False
            else:
                hidden = True
        if hidden:
            closed.append(' <span class="gap">[…]</span>')
        return (f'<details class="passage"><summary><span class="key">{caption}</span><span class="first">{"".join(closed)}</span></summary>'
                f'<div class="whole">{"".join(piece(each, True) for each in one["pieces"])}</div></details>')

    own = [_e(value) for name, value in group.items() if name != "passages"]
    heading = (f"<b>{own[0]}</b> " if own else "") + " ".join(f'<span class="key">{value}</span>' for value in own[1:])
    return (f'<div class="group {_first(labels, ui)}"><div class="rhead">{_chips(labels, ui)}{heading}</div>'
            f'{"".join(passage(one) for one in group["passages"])}</div>')


def _item(item: Any) -> str:
    if isinstance(item, dict):                               # the first value, then each other with its key; a list one item per line
        plain = " ".join(f'<span class="val">{_e(v)}</span>' if i == 0 else f'<span class="key">{_e(str(k))} {_e(v)}</span>'
                         for i, (k, v) in enumerate(item.items()) if not isinstance(v, list))
        lists = "".join(f'<div class="sub"><span class="key">{_e(str(k))}</span>' + "".join(f"<div>{_e(one)}</div>" for one in v) + "</div>"
                        for k, v in item.items() if isinstance(v, list) and v)
        return plain + lists
    return f'<span class="val">{_e(item)}</span>'


def _element(element: dict[str, Any], token: str) -> str:
    kind, done = element["kind"], element["done"]
    words = {"describe": "describe · free text", "enter": "enter · fixed format", "choose": "choose"}[kind]
    head = f'<div class="ehead"><span>{_e(element["prompt"])}</span><span class="ekind {kind}">{words}</span></div>'
    if done:
        if element.get("closed"):
            body = '<span class="done">Closed.</span>'
        elif kind == "describe":
            return f'<div class="turn"><span class="who">assistant</span><div class="said">{_e(element["prompt"])}</div></div>' \
                   f'<div class="turn user"><span class="who">you</span><div class="said">{_e(element["answer"])}</div></div>'
        elif kind == "choose":
            body = "".join(f'<div class="row">{_item(item)}</div>' for item in element["answer"]) or '<span class="done">Nothing chosen.</span>'
        else:
            body = "".join(f'<div class="row"><span class="key">{_e(name)}</span> '
                           + (" ".join(_item(one) for one in value) if isinstance(value, list) and value else _item("none" if value == [] else value))
                           + "</div>" for name, value in element["answer"].items())
        return f'<div class="element">{head}<div class="ebody">{body}</div></div>'
    if kind == "describe":
        inner = '<textarea name="text" rows="2" autofocus></textarea>'
    elif kind == "choose":
        inner = "".join(f'<label class="row"><input type="checkbox" checked disabled> {_item(item)} <span class="done">already chosen</span></label>'
                        if item in element["already"] else
                        f'<label class="row"><input type="checkbox" name="item" value="{index}"> {_item(item)}</label>'
                        for index, item in enumerate(element["items"])) or '<span class="done">The list is empty.</span>'
    else:
        inner = ""
        for name, type_ in element["fields"].items():
            typed = _e(element["typed"].get(name, ""))
            box = (f'<textarea name="field_{_e(name)}" rows="3">{typed}</textarea>' if type_ == "email_list"
                   else f'<input type="text" name="field_{_e(name)}" value="{typed}">')
            inner += f'<label class="field"><span class="key">{_e(name)}</span>{box}</label>'
        inner += '<div class="feedback">' + "".join(f'<span class="bad">{_e(line)}</span>' for line in element["feedback"]) + "</div>"
    button = {"describe": "Send", "enter": "Save", "choose": "Confirm"}[kind]
    return (f'<form class="element active" method="post" action="/answer">{head}<div class="ebody">'
            f'<input type="hidden" name="token" value="{_e(token)}"><input type="hidden" name="element" value="{element["id"]}">'
            f'{inner}<div class="actions"><button class="btn go" name="act" value="send">{button}</button>'
            f'<button class="btn" name="act" value="close">Close</button></div></div></form>')


NOTICES = {"refused": "Refused", "error": "Error", "invalid_choice": "Choice not valid"}


def _notice(event: dict[str, Any], ui: dict[str, Any]) -> str:
    """What a run refused, or what failed: a word beside the colour, why, and each argument with where it came from and
    its labels."""
    rows = "".join(f'<div class="part"><span class="key">{_e(argument)}</span>'
                   + (f'<span class="val">{_e(told["from"])}</span>' if "from" in told else "") + f'{_chips(told["labels"], ui)}</div>'
                   for argument, told in event["sources"].items())
    return (f'<div class="notice {_e(event["what"])}"><div><strong>{NOTICES[event["what"]]}</strong> <span class="mono">{_e(event["state"])}'
            f'{" · " + _e(event["call"]) if event["call"] else ""}</span></div><div>{_e(event["text"])}</div>{rows}</div>')


def _counted(counts: dict[str, int]) -> str:
    """A run's counts: refused calls, other errors, and choices that were not valid."""
    return (f'{counts["refused"]} call{"" if counts["refused"] == 1 else "s"} refused, {counts["errors"]} other error{"" if counts["errors"] == 1 else "s"}, '
            f'{counts["invalid_choices"]} choice{"" if counts["invalid_choices"] == 1 else "s"} not valid')


def _warnings(found: list[prerun.Warned]) -> str:
    """The warnings: a count, and when opened, each one's place, problem, consequence if ignored, and fix."""
    return (f'<details class="warnings"><summary>{_e(prerun.warnings_summary(found))}</summary>' + "".join(
        f'<div class="held"><div><strong>{_e(one.kind)}</strong> <span class="mono">{_e(one.where)}</span></div><div>{_e(one.what)}</div>'
        f'<div>If nothing is done: {_e(one.otherwise)}</div><div>To fix it: {_e(one.fix)}</div></div>' for one in found) + "</details>") if found else ""


def asked(result: prerun.Result, blocks: list[dict[str, Any]]) -> str:
    """A digest of what a box "Approvals required" asks: the result, and the calls that each answer is about. The
    acknowledged risks change those, and are not part of the result."""
    said = [(block["rule"], block["open"], block["proposed"], block["permits_all"], block["labelled_open"]) for block in blocks]
    return hashlib.sha256(json.dumps([result.fingerprint(), said], sort_keys=True).encode()).hexdigest()


def _approvals(session: Session, result: prerun.Result) -> str:
    """The box "Approvals required": what is accepted, in counts, each possible violation, and the answers. The first
    button keeps every call forbidden: it is the one that the Enter key presses. Every rule and exception, as at the
    terminal, is one click down."""
    project, known = session.project, prerun.acknowledged(session.state)
    blocks = prerun.by_rule(project, result, known)
    open_ = [block for block in blocks if block["open"]]
    count = lambda number, word: f"{number} {word}{'' if number == 1 else 's'}"
    earlier = [e for e in prerun.accepted(session.state) if e["project"] == result.project and e["setup"] == result.setup]
    last = earlier[-1] if earlier else None
    out = ['<div class="pane approvals"><h2>Approvals required</h2><div class="in"><div>Nothing runs until this is approved.</div>']
    if last:
        out.append(f'<div class="done">Last approval: by {_e(last["by"])}, {_e(last["at"])}, {_e(prerun.how_accepted(last))}'
                   + (f'; withdrawn {_e(last["withdrawn"])}' if last.get("withdrawn") else ". The result is another one now.") + "</div>")
        newest = max((f for f in project.folder.rglob("*") if f.suffix in (".yaml", ".py") and f.is_file()), key=lambda f: f.stat().st_mtime)
        changed = datetime.fromtimestamp(newest.stat().st_mtime, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        out.append(f'<div class="done">The newest file of the project\'s folder: {_e(str(newest.relative_to(project.folder)))}, {changed}.</div>')
    else:
        out.append('<div class="done">Last approval: none.</div>')
    out.append(_warnings(prerun.warnings(project, result, session.state)))
    users = sum(1 for e in project.exceptions if e.get("user"))
    labelled = sorted({entry["call"] for entry in result.with_labels})
    out.append(f'<div>{count(len(project.rules), "rule")}, {count(len(project.exceptions) - users, "exception")} in the configuration'
               + (f", {users} approved earlier" if users else "") + f', <strong>{count(len(open_), "possible violation")}</strong>.</div>')
    if labelled:
        out.append(f'<div>Permitted only with labels: {_e(", ".join(labelled))}.</div>')
    if known:
        out.append(f'<div>Kept forbidden already, as acknowledged risks: {len(known)}.</div>')
    for block in open_:
        calls = [entry for entry in result.refused if entry["rule"] == block["rule"] and entry["call"] in block["open"]]
        out.append('<div class="refused">' + "".join(
            f'<div><strong>{_e(entry["call"])}</strong>{": " + _e(prerun.because(result, entry)) if entry["label"] else ""}</div>' for entry in calls)
            + f'<div>Forbidden by {_e(block["rule"])}. No exception permits {"it" if len(calls) == 1 else "them"}.</div></div>')
    only = next(iter(project.workflows)) if len(project.workflows) == 1 else ""
    then = f", and start {only}" if only else ""
    these, all_ = ("it", "it") if len(open_) == 1 else ("them", f"all {len(open_)}")
    additions = [block["permits_all"] for block in blocks if block["permits_all"]]
    out.append(f'<form method="post" action="/approve"><input type="hidden" name="token" value="{_e(session.token)}">'
               f'<input type="hidden" name="result" value="{asked(result, blocks)}">'
               f'<div>Each button approves every rule and every exception, as written below. It is recorded in {_e(str(prerun.accepted_file(session.state)))}.</div>'
               f'<label>Approved by (optional) <input type="text" name="by" value="{_e(last["by"] if last and last["by"] != "unnamed" else "")}"></label>'
               f'<div class="actions"><button class="btn" name="choice" value="forbid">{_e((f"Keep {all_} forbidden" if open_ else "Approve") + then)}</button>'
               + (f'<span class="done">A run refuses {these} each time the rule forbids it.</span>' if open_ else "") + "</div>")
    if additions and project.ui.get("offer_permit_all"):
        out.append(f'<div class="actions"><button class="btn small" name="choice" value="permit">{_e("Permit everything" + then)}</button>'
                   f'<span class="done">For a demonstration. Adds {count(len(additions), "exception")} to {_e(str(prerun.user_exceptions_file(session.state)))}: '
                   f'every call above is then permitted, whatever labels its arguments carry.</span></div>'
                   "<details><summary>The exceptions it adds</summary>" + "".join(
                       f'<div class="mono">{_e(e["id"])}: {_e(e["rule"])}, except: {_e(prerun._flow(e["except"]))}</div>' for e in additions) + "</details>")
    if open_:
        out.append("<details><summary>Decide one by one</summary>")
        for block in open_:
            proposed = block["proposed"]
            out.append(f'<div class="held"><div><strong>{_e(block["rule"])}</strong>: {_e(", ".join(block["open"]))}</div>'
                       f'<label><input type="radio" name="rule:{_e(block["rule"])}" value="forbid" checked> Keep forbidden</label>'
                       f'<label><input type="radio" name="rule:{_e(block["rule"])}" value="permit"> Permit: add {_e(proposed["id"])}, '
                       f'<span class="mono">except: {_e(prerun._flow(proposed["except"]))}</span></label></div>')
        out.append(f'<button class="btn small" name="choice" value="each">{_e("Approve these answers" + then)}</button></details>')
    out.append("</form><details><summary>Every rule and exception, as written, and the calls each permits</summary>"
               + "".join(f'<div class="done">{_e(line.strip())}</div>' for agent in result.agents for line in prerun.agent_lines(agent))
               + "".join(f'<pre>{_e(chr(10).join(block["lines"]))}</pre><details><summary>More details of {_e(block["rule"])}</summary>'
                         f'<pre>{_e(chr(10).join(block["details"]) or "  None.")}</pre></details>' for block in blocks)
               + "</details></div></div>")
    return "".join(out)


def _talk(session: Session) -> str:
    ui, page, out = session.project.ui, session.page, []
    result, acceptance = session.result()
    if session.approve_on_page and not acceptance:
        out.append(_approvals(session, result))
    users = [e["id"] for e in session.project.exceptions if e.get("user")]
    if users:                                                # while they are in force, a run permits more than the configuration does
        out.append(f'<div class="setup-note">{len(users)} exception{" approved by the user is" if len(users) == 1 else "s approved by the user are"} '
                   f'in force, beyond those of the configuration: {_e(", ".join(users))}.</div>')
    with page._changed:
        transcript, pending = list(page.transcript), list(page.pending)
    for entry in transcript:
        out.append(render_report(entry["report"], entry["marks"], ui, entry["style"]) if entry["kind"] == "show"
                   else f'<div class="marker">{_e(entry["text"])}</div>' if entry["kind"] == "mark"
                   else _notice(entry["event"], ui) if entry["kind"] == "notice" else _element(entry["element"], session.token))
    out += [_element(element, session.token) for element in pending]
    if not transcript and not pending and (acceptance or not session.approve_on_page):
        out.append('<p class="done">Nothing is running. Start a workflow from “Runs”.</p>')
    return "".join(out)


def _side(session: Session) -> str:
    ui, out = session.project.ui, ['<div class="pane"><h2>Runs</h2><div class="in">']
    counts: dict[str, int] = {}
    for name in session.project.workflows:
        entry = session.runs.get(name)
        if entry is None:
            status, dot = "not started", "off"
        elif entry["thread"].is_alive():
            waiting = any(not e["done"] for e in session.page.pending)
            at = entry["run"].at
            status, dot = f'state {at[1] if at else "…"} · {"waiting for you" if waiting else "running"}', "wait" if waiting else "on"
        elif entry["outcome"] is None:                       # its thread ended with no outcome
            status, dot = "stopped: the program failed; the terminal says where", "off"
        else:
            outcome: Outcome = entry["outcome"]
            ended = {"end": "ended", "error": "stopped on an error", "too_many_states": "stopped: too many states",
                     "stopped": "stopped by the user"}[outcome.ended]
            kind = f' ({outcome.error.data["type"]})' if outcome.error is not None else ""
            status, dot = f"{ended} in {outcome.state}{kind}", "off"
        if entry is not None:
            for event in list(entry["run"].events):          # the calls made; a refused call is logged but not made, so not counted
                if event["event"] == "calling":
                    counts[event["call"]] = counts.get(event["call"], 0) + 1
        start = (f'<form method="post" action="/stop"><input type="hidden" name="token" value="{_e(session.token)}">'
                 f'<input type="hidden" name="workflow" value="{_e(name)}"><button class="btn small">Stop</button></form>'
                 ) if entry is not None and entry["thread"].is_alive() else (
            f'<form method="post" action="/start"><input type="hidden" name="token" value="{_e(session.token)}">'
            f'<input type="hidden" name="workflow" value="{_e(name)}"><button class="btn small">Start</button></form>')
        about = session.project.workflows[name].description
        out.append(f'<div class="run"><div><span class="dot {dot}"></span><strong>{_e(name)}</strong>'
                   + (f'<div class="done">{_e(about)}</div>' if about else "") +
                   f'<div class="state">{_e(status)}</div>'
                   + (f'<div class="state{" bad" if entry["run"].counts["refused"] else ""}">{_counted(entry["run"].counts)}</div>' if entry is not None else "")
                   + f'</div>{start}</div>')
    out.append("</div></div>")
    models = [(name, tool._model.settings) for name, tool in session.tools.items() if isinstance(tool, Endpoint)]
    if models:
        out.append('<div class="pane"><h2>LLM servers</h2><div class="in">' + "".join(
            f'<div class="kv"><span class="mono">{_e(name)}</span><span>{_e(settings.model)}</span></div>' for name, settings in models) + "</div></div>")
    for pane in ui.get("panes") or []:
        out.append(f'<div class="pane"><h2>{_e(pane["title"])}</h2><div class="in">')
        for store in pane["stores"]:
            kept = session.store.get(store).data
            out.append(f'<div class="kv"><span>{_e(store)}</span><span>{_e(len(kept) if isinstance(kept, (list, dict)) else kept)}</span></div>')
        out.append("</div></div>")
    for name, entry in session.runs.items():
        run = entry["run"]
        log = [(index, record) for index, record in enumerate(list(run.log)) if record["workflow"] == name]
        errors = [(index, record) for index, record in log if "error" in record]
        rows = "".join(f'<div class="act"><span class="mono">{_e(record["state"])} · {_e(record["call"])}</span></div>' for _, record in log[-8:])
        said = "".join(f'<div class="act bad"><span class="mono">{_e(record["state"])} · {_e(record["call"])} · {_e(record["error"]["type"])}</span>'
                       f'<div>{_e(_said(run.reasons.get(index, {})))}</div></div>' for index, record in errors[-3:])
        out.append(f'<div class="pane"><h2>Activity · {_e(name)}</h2><div class="in"><div class="done">{len(log)} lines of the log so far; the last {min(len(log), 8)}:</div>'
                   f'{rows}<div class="done">{len(errors)} error(s){"; the last " + str(min(len(errors), 3)) + " (all of them: the tab Log):" if errors else ""}</div>{said}</div></div>')
    if counts:
        out.append('<div class="pane"><h2>Calls made</h2><div class="in">' + "".join(
            f'<div class="kv"><span class="mono">{_e(call)}</span><span>{number}</span></div>' for call, number in sorted(counts.items())) + "</div></div>")
    out.append('<div class="pane"><h2>Labels</h2><div class="in">' + "".join(
        f'<div>{_chips([label], ui)}</div>' for label in ui.get("labels", {})) + "</div></div>")
    return "".join(out)


def _exception_rows(exceptions: list[dict[str, Any]], result: Any, accepted: str) -> str:
    rows = []
    for exception in exceptions:
        calls = result.permits.get(exception["id"], [])
        labelled = [w["call"] for w in result.with_labels if exception["id"] in w["exceptions"]]
        listed = "".join(f"<div>{_e(call)}</div>" for call in calls) + "".join(f"<div>{_e(call)}, only with labels</div>" for call in labelled)
        rows.append(f'<tr><td><code>{_e(exception["id"])}</code></td><td><code>{_e(exception["rule"])}</code></td>'
                    f'<td class="mono">except: {_e(prerun._flow(exception["except"]))}</td><td class="mono">{_e(prerun._place(exception))}</td>'
                    f'<td><details><summary>{len(calls) + len(labelled) if calls or labelled else "not needed" if exception["id"] in result.unused else "the check cannot tell"}</summary>{listed}</details></td><td>{_e(accepted)}</td></tr>')
    return ('<div class="scroll"><table><thead><tr><th>Exception</th><th>Rule</th><th>As written</th><th>Where</th><th>Calls it permits</th>'
            f'<th>Accepted</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def _check(session: Session) -> str:
    """The tab "Rules and exceptions". Four parts: the configuration (the rules and its exceptions, as written, with
    where); the exceptions the user approved at a start, which are not in the configuration; the risks acknowledged at a start; the state now (the
    acceptance, the calls refused in runs, and, closed until opened, details for whoever runs the system). Nothing is
    accepted on this tab: the result is accepted at the terminal when the program starts, or on the tab Conversation."""
    project = session.project
    result, acceptance = session.result()
    known = prerun.acknowledged(session.state)
    risks = [entry for entry in result.refused if (entry["rule"], entry["call"]) in known]
    violations = len({entry["rule"] for entry in result.refused})
    configured = [e for e in project.exceptions if not e.get("user")]
    approved = [e for e in project.exceptions if e.get("user")]
    accepted = f'{acceptance["by"]}, {acceptance["at"]}' if acceptance else "not accepted"
    out = ['<div class="verdict">',
           f'<div class="stat"><span class="big">{len(project.rules)}</span><small>rules</small></div>',
           f'<div class="stat"><span class="big">{len(configured)}</span><small>exceptions in the configuration</small></div>',
           f'<div class="stat"><span class="big">{len(approved)}</span><small>exceptions approved at a start</small></div>',
           f'<div class="stat"><span class="big {"zero" if not violations else "some"}">{violations}</span><small>possible violations</small></div>',
           f'<div class="stat"><span class="big {"zero" if not risks else "some"}">{len(risks)}</span><small>calls acknowledged as a risk: refused each time the rule forbids them</small></div>',
           "</div>"]
    out.append(_warnings(prerun.warnings(project, result, session.state)))
    out.append('<h2 class="part">1. The configuration</h2>')
    out.append('<div class="pane"><h2>Rules</h2><div class="in">')
    for rule in project.rules:
        refused = [entry for entry in result.refused if entry["rule"] == rule["id"]]
        named = lambda some: ", ".join(f"<code>{_e(e['id'])}</code>" for e in some if e["rule"] == rule["id"]) or "none"
        inside = [f'<div class="mono">never: {_e(prerun._flow(rule["never"]))}</div>',
                  f'<div>Exceptions to this rule, in the configuration: {named(configured)}</div>',
                  f'<div>Exceptions to this rule, approved at a start, not in the configuration: {named(approved)}</div>']
        for entry in refused:
            route = " > ".join(entry["route"]) if entry["route"] else "no route from the start reaches this state"
            because = f" ({prerun.because(result, entry)})" if entry["label"] else ""
            risk = " Acknowledged risk: a run refuses this call each time the rule forbids it." if (entry["rule"], entry["call"]) in known else ""
            inside.append(f'<div class="refused">Possible violation: <strong>{_e(entry["call"])}</strong>{_e(because)}; no exception permits it. Route: {_e(route)}.{risk}</div>')
        for entry in (w for w in result.with_labels if w["rule"] == rule["id"]):
            first, *more = prerun.with_labels_lines(entry)
            inside.append(f'<div>Permitted only with labels: <strong>{_e(first)}</strong>. A run refuses it otherwise.'
                          + "".join(f'<div class="mono">{_e(line.strip())}</div>' for line in more) + "</div>")
        out.append(f'<details{" open" if refused else ""}><summary><code>{_e(rule["id"])}</code> <span class="done">{_e(prerun._place(rule))}'
                   f'{" · possible violation" if refused else ""}</span></summary><div class="in">{"".join(inside)}</div></details>')
    out.append("</div></div>")
    if result.agents:
        out.append('<div class="pane"><h2>Agent states: what each is passed and can use</h2><div class="in">' + "".join(
            f'<div>{_e(line.strip())}</div>' for agent in result.agents for line in prerun.agent_lines(agent)) + "</div></div>")
    out.append('<div class="pane"><h2>Exceptions in the configuration</h2>' + (_exception_rows(configured, result, accepted) if configured
               else '<div class="in"><span class="done">None.</span></div>') + "</div>")

    out.append('<h2 class="part">2. Exceptions approved at a start, not in the configuration</h2>')
    out.append('<div class="pane"><h2>' + _e(str(prerun.user_exceptions_file(session.state))) + '</h2>' + (_exception_rows(approved, result, accepted) if approved
               else '<div class="in"><span class="done">None: every exception in force is in the configuration.</span></div>') + "</div>")

    out.append('<h2 class="part">3. Risks acknowledged at a start: no exception; a run refuses each call each time the rule forbids it</h2>')
    rows = "".join(f'<tr><td class="mono">{_e(rule)}</td><td class="mono">{_e(call)}</td><td>{_e(str(line.get("by", "")))}, {_e(str(line.get("at", "")))}</td>'
                   f'<td>{"yes" if (rule, call) in {(e["rule"], e["call"]) for e in result.refused} else "no: the call is not refused now; the line has no effect"}</td></tr>'
                   for (rule, call), line in known.items())
    out.append('<div class="pane"><h2>' + _e(str(prerun.acknowledged_file(session.state))) + '</h2>' + (
        f'<div class="scroll"><table><thead><tr><th>Rule</th><th>Call</th><th>Acknowledged by</th><th>In force</th></tr></thead><tbody>{rows}</tbody></table></div>'
        if known else '<div class="in"><span class="done">None: every call a rule forbids is permitted by an exception.</span></div>') + "</div>")

    out.append('<h2 class="part">4. The state now</h2>')
    to_accept = "To accept: the tab Conversation." if session.approve_on_page else "To accept: stop the program and start it again."
    if acceptance:
        said = (f'<span class="done">Accepted by {_e(acceptance["by"])}, {_e(acceptance["at"])}, {_e(prerun.how_accepted(acceptance))}: every rule and '
                f'every exception above, as written{f", and {len(risks)} call(s) acknowledged as a risk, which a run refuses" if risks else ""}. Runs may start under the setup {_e(result.setup)}.</span>')
    elif len(risks) < len(result.refused):
        said = f'<span class="bad">Not accepted: a possible violation is listed under its rule. Nothing runs. {to_accept}</span>'
    else:
        said = f'<span class="bad">Not accepted. Nothing runs. {to_accept}</span>'
    out.append(f'<div class="pane"><h2>Acceptance</h2><div class="in"><div>{said}</div>'
               f'<div class="kv"><span>result</span><span>{_e(result.fingerprint()[:12])}</span></div>'
               f'<div class="kv"><span>kept in</span><span>{_e(str(prerun.accepted_file(session.state)))}</span></div>'
               + (f'<form class="actions" method="post" action="/withdraw"><input type="hidden" name="token" value="{_e(session.token)}">'
                  f'<button class="btn small">Withdraw this approval, to give it again</button><span class="done">Its record stays, marked as withdrawn. '
                  f'The exceptions approved and the risks acknowledged are deleted. Refused while a run is in progress.</span></form>'
                  if acceptance and session.approve_on_page else "") + "</div></div>")
    refusals = [(name, entry) for name, kept in session.runs.items() for entry in kept["run"].log
                if (entry.get("error") or {}).get("type") == "refused" and any(not v["permitted_by"] for v in entry.get("forbidden_by", []))]
    carried = lambda entry: "; ".join(f"{argument}: {', '.join(labels) or 'no label'}" for argument, labels in entry.get("arguments", {}).items())
    risked = lambda name, entry: all((v["rule"], f'{name}.{entry.get("state", "")}: {entry.get("call", "")}') in known
                                     for v in entry.get("forbidden_by", []) if not v["permitted_by"])
    rows = "".join(f'<tr><td class="mono">{_e(name)}.{_e(entry.get("state", ""))}</td><td class="mono">{_e(entry.get("call", ""))}</td><td class="mono">'
                   f'{_e(", ".join(v["rule"] for v in entry.get("forbidden_by", []) if not v["permitted_by"]))}</td>'
                   f'<td class="mono">{_e(carried(entry))}</td><td>{"yes" if risked(name, entry) else "no"}</td></tr>' for name, entry in refusals)
    out.append('<div class="pane"><h2>Calls refused in the runs since the program started</h2>' + (
        f'<div class="scroll"><table><thead><tr><th>State</th><th>Call</th><th>Rule that forbids it; no exception permits it</th>'
        f'<th>Each argument, and the labels it carries</th><th>Acknowledged as a risk at a start</th></tr></thead><tbody>{rows}</tbody></table></div>'
        if refusals else '<div class="in"><span class="done">None.</span></div>') + "</div>")
    more = [f'<div class="kv"><span>calls checked</span><span>{result.checked}</span></div>',
            '<div>Calls that rest on label requests: each is not refused only while the label requests of the modules named are applied.'
            + ("" if result.depends else " None.") + "</div>"]
    more += [f'<div class="kv"><span class="mono">{_e(call)}</span><span>{_e(", ".join(modules))}</span></div>' for call, modules in result.depends.items()]
    out.append(f'<details class="pane"><summary><h2 style="display:inline">More details, for whoever runs the system</h2></summary><div class="in">{"".join(more)}</div></details>')
    return '<div class="stack">' + "".join(out) + "</div>"


def _workflows(session: Session) -> str:
    out = []
    for workflow in session.project.workflows.values():
        rows = ""
        for name, state in workflow.states.items():
            calls = ", ".join(f"{step['chosen_by']} chooses one of: {', '.join(step['call_one_of'])}" if "call_one_of" in step else step["call"]
                              for step in state.get("steps") or []) or "none"
            following = state.get("next")
            if isinstance(following, dict):
                after = "; ".join(f"{key}: {target}" for key, target in following["goto"].items())
                after += f"; else: {following['else']}" if "else" in following else ""
            else:
                after = following or "the workflow ends"
            routes = state.get("on_error") or ""
            rows += f"<tr><td><code>{_e(name)}</code></td><td>{_e(calls)}</td><td>{_e(after)}</td><td>{_e(routes)}</td></tr>"
        shared = workflow.on_error or "none: an error ends the run"
        out.append(f'<div class="pane"><h2>{_e(workflow.name)} · starts at {_e(workflow.start)} · error routes {_e(shared)}</h2>'
                   + (f'<div class="in">{_e(workflow.description)}</div>' if workflow.description else "") +
                   f'<div class="scroll"><table><thead><tr><th>State</th><th>Calls</th><th>Next</th><th>Its error routes</th></tr></thead>'
                   f'<tbody>{rows}</tbody></table></div></div>')
    return '<div class="stack">' + "".join(out) + "</div>"


def _values(session: Session) -> str:
    """The tab "State" (ui.yaml, `state_tab: true`): every stored value, and what each run's steps saved so far, each
    drawn with its labels as a shown value is. Closed until the user opens one."""
    ui = session.project.ui

    def one(name: str, value: Any) -> str:
        data = value.data                                     # what the line says before it is opened: a list's length, a
        if isinstance(data, list):                            # record's number of fields, or a short value itself (0 is 0)
            size = f"list, {len(data)} item{'' if len(data) == 1 else 's'}"
        elif isinstance(data, dict):
            size = f"one record, {len(data)} field{'' if len(data) == 1 else 's'}"
        else:
            text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
            size = _e(text) if len(text) <= 40 else "one value"
        return (f'<details class="held"><summary><span class="mono">{_e(name)}</span> <span class="done">{size}</span> '
                f'{_chips(sorted(value.carried()), ui)}</summary>{render_report({name: value.data}, {name: value.marks().data}, ui)}</details>')
    out = ['<div class="pane"><h2>Stored values · kept between runs</h2><div class="in">'
           + ("".join(one(name, session.store.get(name)) for name in session.project.stores) or '<span class="done">The project declares no store.</span>')
           + "</div></div>"]
    for workflow, entry in session.runs.items():
        saved = dict(entry["run"].saved)
        out.append(f'<div class="pane"><h2>Saved by the steps of the run of {_e(workflow)}</h2><div class="in">'
                   + ("".join(one(name, value) for name, value in saved.items()) or '<span class="done">Nothing saved yet.</span>') + "</div></div>")
    if ui.get("reset_control"):
        kept = session.kept_files()
        requests = [file for file in kept if file.parent.name == "llm_requests"]
        files = "".join(f"<li><code>{_e(file.name)}</code></li>" for file in kept if file not in requests)
        files = (files + (f"<li><code>llm_requests/</code>: {len(requests)} files</li>" if requests else "")) or "<li>none yet</li>"
        out.append(f'<div class="pane"><h2>Start from nothing</h2><div class="in"><div>Deletes what this system keeps in '
                   f'<code>{_e(str(session.state))}</code>: the stored values, the acceptance, the logs, the kept requests to an LLM, the calendar file. '
                   f'Refused while a run is in progress. The files:</div><ul>{files}</ul>'
                   f'<form class="actions" method="post" action="/reset"><input type="hidden" name="token" value="{_e(session.token)}">'
                   f'<label><input type="checkbox" name="sure" value="yes" required> Delete these files</label>'
                   f'<button class="btn">Start from nothing</button></form></div></div>')
    return '<div class="stack">' + "".join(out) + "</div>"


def _said(reason: dict[str, Any]) -> str:
    """What the page displays of an error beside its type: the message, and, when a rule refused the call of `log`
    (2.12), that what the module wrote is not shown, with the rule."""
    withheld = reason.get("withheld")
    if not withheld:
        return reason.get("message") or ""
    return ((reason.get("message") + ". " if reason.get("message") else "")
            + f"What the module wrote is not shown: {withheld['rule']} forbids the call of log{withheld['why']}.")


def _log(session: Session) -> str:
    """The tab "Log": every call of every run since the page started, and each error with its message and detail. It
    does not refresh by itself, so its text can be selected and copied. The detail of an error may hold values."""
    what = {"store.json": "the stored values", "accepted.json": "the accepted results of the pre-run check",
            "access.jsonl": "every call of every run: names and labels, no value", "llm.jsonl": "each LLM call: model, time, tokens",
            "mail.jsonl": "each mail search: ids and counts", "calendar.jsonl": "each calendar write: key and outcome"}
    files = ""
    kept = session.kept_files()
    requests = [file for file in kept if file.parent.name == "llm_requests"]
    if requests:
        files += f"<tr><td><code>{_e(str(requests[0].parent))}</code></td><td>{len(requests)} requests to an LLM server, each as it was sent, with its reply: they hold values</td></tr>"
    for file in (file for file in kept if file not in requests):
        about = what.get(file.name) or ("the calendar’s history: every write with its title, times and description" if file.name.endswith(".history.jsonl")
                                         else "the calendar’s entries now, by key" if file.name.endswith(".entries.json") else "the calendar file")
        files += f"<tr><td><code>{_e(str(file))}</code></td><td>{_e(about)}</td></tr>"
    out = [f'<div class="pane"><h2>Files of this setup · {_e(str(session.state))}</h2><div class="scroll"><table><tbody>'
           f'{files or "<tr><td>none yet</td></tr>"}</tbody></table></div></div>']
    for name, entry in session.runs.items():
        run = entry["run"]
        log = [(index, record) for index, record in enumerate(list(run.log)) if record["workflow"] == name]
        errors, rows = "", ""
        for index, record in log:
            failed = record.get("error")
            reason = run.reasons.get(index, {})
            if failed:
                detail = json.dumps(reason.get("detail"), ensure_ascii=False, default=str) if reason.get("detail") is not None else ""
                errors += (f'<tr><td>{index + 1}</td><td><code>{_e(record["state"])}</code></td><td><code>{_e(record["call"])}</code></td>'
                           f'<td>{_e(failed["type"])}</td><td>{_e(_said(reason))}</td><td><code>{_e(detail)}</code></td></tr>')
            labels = ", ".join(record.get("result", [])) if "result" in record else ""
            rows += (f'<tr><td>{index + 1}</td><td><code>{_e(record["state"])}</code></td><td><code>{_e(record["call"])}</code></td>'
                     f'<td>{_e(labels)}</td><td>{_e(failed["type"]) if failed else ""}</td></tr>')
        out.append(f'<div class="pane"><h2>{_e(name)} · {len(log)} lines · errors</h2><div class="scroll"><table><thead><tr><th>#</th><th>State</th>'
                   f'<th>Call</th><th>Type</th><th>Message</th><th>Detail</th></tr></thead><tbody>{errors}</tbody></table></div></div>'
                   f'<details class="pane"><summary><h2 style="display:inline">{_e(name)} · every line</h2></summary><div class="scroll"><table><thead><tr><th>#</th>'
                   f'<th>State</th><th>Call</th><th>Labels of the result</th><th>Error</th></tr></thead><tbody>{rows}</tbody></table></div></details>')
    if not session.runs:
        out.append('<div class="pane"><div class="in">No run since the page started. Earlier runs: access.jsonl, above.</div></div>')
    return '<div class="stack">' + "".join(out) + "</div>"


_CSS = """
:root{--bg:#f3f5f7;--surface:#fff;--sunk:#e9edf1;--line:#cfd6de;--fg:#18212b;--muted:#5b6876;--accent:#0b6b6f;--accent-fg:#fff;
--attention:#8a5a00;--attention-bg:#fbf0d6;--good:#1e6f3a;--bad:#b3261e}
@media (prefers-color-scheme:dark){:root{--bg:#12171d;--surface:#1a212a;--sunk:#232c37;--line:#36414e;--fg:#e6ebf0;--muted:#9aa7b5;
--accent:#4fc3c7;--accent-fg:#06282a;--attention:#f0c060;--attention-bg:#3a2e12;--good:#7fd49a;--bad:#ff8a80;color-scheme:dark}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;padding:18px 16px 40px}
.wrap{max-width:1120px;margin:0 auto;display:flex;flex-direction:column;gap:14px}
header{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 16px}h1{font-size:20px;margin:0}
.sub,.done{color:var(--muted);font-size:13px}.mono,code,.key,.val,.who,.state,.chip,.ekind,th,.pane h2{font-family:ui-monospace,Menlo,Consolas,monospace}
nav{display:flex;gap:4px;border-bottom:1px solid var(--line)}nav a{color:var(--muted);text-decoration:none;font-weight:500;padding:8px 12px;border-bottom:3px solid transparent}
nav a.on{color:var(--fg);border-bottom-color:var(--accent)}
.cols{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:18px;align-items:start}@media (max-width:820px){.cols{grid-template-columns:minmax(0,1fr)}}
.talk,.side,.stack{display:flex;flex-direction:column;gap:10px;min-width:0}.stack{gap:14px}
.gone{position:sticky;top:0;z-index:5}.gone[hidden]{display:none}h2.part{font-size:15px;margin:10px 0 0;padding-top:12px;border-top:2px solid var(--line)}.pane details>summary{cursor:pointer}
@media (min-width:821px){body.fixed{height:100vh;box-sizing:border-box;overflow:hidden;padding-bottom:18px}body.fixed .wrap{height:100%}body.fixed .cols{flex:1;min-height:0;align-items:stretch}body.fixed .talk,body.fixed .side{overflow-y:auto;min-height:0;padding-right:6px}body.fixed .talk>*,body.fixed .side>*{flex-shrink:0}}
.turn{display:flex;flex-direction:column;gap:4px}.who{font-size:11px;letter-spacing:.04em;text-transform:uppercase;color:var(--muted)}
.said{background:var(--surface);border:1px solid var(--line);border-radius:4px;padding:9px 12px;white-space:pre-wrap;overflow-wrap:anywhere}
.turn.user .said{background:var(--sunk);align-self:flex-end;max-width:85%}.turn.user .who{align-self:flex-end}
.report{background:var(--surface);border:1px solid var(--line);border-radius:4px;padding:8px 12px;display:flex;flex-direction:column;gap:6px}
.report.whole{border-left-width:6px}.rhead,.part{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:baseline}
.fields,.items{display:flex;flex-direction:column;gap:5px;min-width:0}.key{font-size:12px;color:var(--muted)}.val{font-size:13px;overflow-wrap:anywhere;white-space:pre-wrap}
.lv{display:inline-flex;flex-wrap:wrap;gap:3px 6px;align-items:baseline;border:1px solid var(--line);border-radius:3px;padding:1px 4px 1px 7px;min-width:0}
.chip{font-size:11px;padding:0 6px;border-radius:3px;white-space:nowrap;background:var(--surface);border:1px solid currentColor}
.element{background:var(--surface);border:1px solid var(--line);border-radius:4px;display:flex;flex-direction:column}
.element.active{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent)}
.ehead{display:flex;flex-wrap:wrap;justify-content:space-between;gap:4px 12px;padding:7px 12px;border-bottom:1px solid var(--line);font-size:13px}
.ekind{font-size:11px;letter-spacing:.04em;text-transform:uppercase;color:var(--muted)}.ekind.enter,.ekind.choose{color:var(--good)}
.ebody{padding:10px 12px;display:flex;flex-direction:column;gap:8px}.row{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.field{display:flex;flex-direction:column;gap:3px}textarea,input[type=text]{font:13px ui-monospace,Menlo,Consolas,monospace;width:100%;box-sizing:border-box;
background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:3px;padding:7px 9px}
.feedback{display:flex;flex-direction:column;gap:2px;font-size:12px}.bad{color:var(--attention);background:var(--attention-bg);padding:1px 6px;border-radius:3px;align-self:flex-start}
.actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.btn{font:inherit;font-weight:500;border-radius:3px;padding:6px 14px;cursor:pointer;border:1px solid var(--line);background:var(--surface);color:var(--fg)}
.btn.go{background:var(--accent);color:var(--accent-fg);border-color:var(--accent)}.btn.small{padding:2px 10px;font-size:13px}
button:focus-visible,input:focus-visible,textarea:focus-visible,a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.pane{background:var(--surface);border:1px solid var(--line);border-radius:4px}.pane h2{font-size:12px;font-weight:500;letter-spacing:.04em;text-transform:uppercase;color:var(--muted);margin:0;padding:7px 12px;border-bottom:1px solid var(--line)}
.pane .in{padding:9px 12px;display:flex;flex-direction:column;gap:7px;font-size:13px}.kv,.run{display:flex;justify-content:space-between;gap:10px;align-items:center}
.kv span:last-child{font-family:ui-monospace,Menlo,Consolas,monospace;font-variant-numeric:tabular-nums;text-align:right}.state{font-size:12px;color:var(--muted)}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--line);margin-right:6px}.dot.on{background:var(--good)}.dot.wait{background:var(--attention)}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:6px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:11px;font-weight:500;letter-spacing:.04em;text-transform:uppercase;color:var(--muted)}
.verdict{display:flex;flex-wrap:wrap;gap:10px 28px;align-items:center;background:var(--surface);border:1px solid var(--line);border-radius:4px;padding:12px 14px}
.big{font-size:26px;font-weight:600;font-variant-numeric:tabular-nums}.big.zero{color:var(--good)}.big.some{color:var(--bad)}.stat{display:flex;flex-direction:column}.stat small{color:var(--muted);font-size:12px}
.sub{margin:2px 0 6px 26px;font-size:12px;color:var(--muted)}
.act{font-size:12px;padding:1px 0}.act.bad{display:block;margin:3px 0}
.held{border-bottom:1px solid var(--line);padding:6px 0}.held summary{cursor:pointer}.held[open] summary{margin-bottom:6px}
.group{border:2px solid var(--line);border-radius:6px;padding:8px 10px;display:flex;flex-direction:column;gap:6px}
.passage{border:1px solid var(--line);border-radius:4px;padding:4px 8px}.passage summary{cursor:pointer}.passage summary .key{display:block}
.passage[open] .first{display:none}.passage .whole{margin-top:4px}.passage .rest{color:var(--muted)}.gap{color:var(--muted)}
.em1{background:rgba(255,200,0,.18)}.em2{background:rgba(255,190,0,.42)}.em3{background:rgba(255,160,0,.7);font-weight:600}
.quoted{text-decoration:underline;text-decoration-thickness:2px}
.setup-note{border:1px solid var(--attention);color:var(--attention);border-radius:4px;padding:6px 12px;font-size:13px;margin-bottom:8px}
.notice{border:2px solid var(--attention);border-left-width:8px;border-radius:4px;padding:8px 12px;background:var(--surface);display:flex;flex-direction:column;gap:4px;font-size:13px}
.notice strong{color:var(--attention)}.notice.refused{border-color:var(--bad);background:color-mix(in srgb,var(--bad) 8%,var(--surface));color:var(--fg)}.notice.refused strong{color:var(--bad);font-size:15px}
.state.bad{background:none;color:var(--bad);padding:0}
.watchbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.watchbar input[type=range]{flex:1;min-width:140px}
.watch{display:grid;grid-template-columns:minmax(0,1fr) 340px;gap:14px;align-items:start}@media (max-width:900px){.watch{grid-template-columns:minmax(0,1fr)}}
#events{max-height:340px;overflow-y:auto;gap:2px}#saved{max-height:300px;overflow-y:auto;gap:3px}
.event{font:12px ui-monospace,Menlo,Consolas,monospace;overflow-wrap:anywhere;padding:2px 6px;border-left:3px solid transparent}
.event.state{color:var(--fg);font-weight:600}.event.refused{border-color:var(--bad);color:var(--bad);font-weight:600}.event.error,.event.invalid_choice{border-color:var(--attention);color:var(--attention)}
.event.chosen{border-color:var(--accent)}.event.old{color:var(--muted)}.event.just{border-color:var(--good);background:color-mix(in srgb,var(--good) 14%,transparent)}
.event.here{border-color:#c9a400}.event.before{border-color:#c46a1a}
svg text{font:12px ui-monospace,Menlo,Consolas,monospace;fill:var(--fg)}svg .note,svg .key{font-size:10px;fill:var(--muted)}
.state-box rect{fill:var(--surface);stroke:var(--line);stroke-width:1.5}.state-box.agent rect{stroke:var(--accent);stroke-dasharray:none}
.state-box.now rect{stroke:var(--good);stroke-width:4;fill:color-mix(in srgb,var(--good) 18%,var(--surface))}
.module rect{fill:var(--sunk);stroke:var(--line)}.module.here rect{stroke:var(--accent)}.module.called rect{stroke:var(--good);stroke-width:3;fill:color-mix(in srgb,var(--good) 18%,var(--surface))}
.arrow{fill:none;stroke:var(--muted);stroke-width:1.2}.arrow.error{stroke-dasharray:5 4}.arrow.from{stroke:var(--good);stroke-width:2}
.arrow.call{stroke:var(--line)}.arrow.call.called{stroke:var(--good);stroke-width:2}.tip{fill:var(--muted)}
.warnings{font-size:13px}.warnings summary{cursor:pointer;color:var(--muted)}
.marker{border-top:2px solid var(--accent);color:var(--accent);padding-top:6px;margin-top:8px;font-weight:600}
.approvals{border:2px solid var(--accent)}.approvals form,.approvals .in{display:flex;flex-direction:column;gap:8px}.approvals label{display:block}
.approvals pre{white-space:pre-wrap;overflow-wrap:anywhere;font:12px ui-monospace,Menlo,Consolas,monospace;margin:6px 0}.approvals summary{cursor:pointer}
.refused,.message{background:var(--attention-bg);color:var(--attention);border-radius:4px;padding:8px 12px;font-size:13px}
.labx{color:var(--muted)}
"""


def _label_css(ui: dict[str, Any]) -> str:
    """One class for each label of ui.yaml; its colour was checked to be #rrggbb when the project was loaded, and is checked
    again here, where it is written into a style."""
    out = ""
    for index, spec in enumerate(ui.get("labels", {}).values()):
        colour = spec["colour"] if re.fullmatch(r"#[0-9a-fA-F]{6}", str(spec["colour"])) else "#777777"
        out += (f".chip.lab{index}{{color:{colour}}}.lv.lab{index}{{border-color:{colour};background:color-mix(in srgb,{colour} 12%,transparent)}}"
                f".report.whole.lab{index}{{border-left-color:{colour}}}.group.lab{index}{{border-color:{colour}}}")
        # On a dark ground the same hue, lighter, so that it can be read (as static/run.js: `seen`).
        hue, light, saturation = colorsys.rgb_to_hls(*(int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)))
        seen = "#" + "".join(f"{round(part * 255):02x}" for part in colorsys.hls_to_rgb(hue, max(light, .74), max(saturation, .7) if saturation else 0))
        out += (f"@media (prefers-color-scheme:dark){{.chip.lab{index}{{color:{seen}}}.lv.lab{index}{{border-color:{seen}}}"
                f".report.whole.lab{index}{{border-left-color:{seen}}}.group.lab{index}{{border-color:{seen}}}}}")
    return out


# The conversation follows its newest part: each time the page is drawn, its last part (the element that waits, or the
# newest output) is brought into the window, its end at the bottom, or its start at the top when it is taller than the
# window. The page is drawn again only when the conversation changed, and a position the user had scrolled to is
# not kept.
_FOLLOW = ('history.scrollRestoration="manual";'
           'const last=document.getElementById("talk")&&document.getElementById("talk").lastElementChild;'
           'const show=()=>{if(last)last.scrollIntoView({block:last.offsetHeight>innerHeight?"start":"end"})};'
           'show();addEventListener("load",show)')


# The tab "Watch": what static/watch.js fills in. It is sent names, labels and verdicts, never a value.
WATCH = ('<div class="stack"><div class="watchbar"><label>Run <select id="which"></select></label>'
         '<button class="btn small" id="back" type="button">Back</button><button class="btn small" id="forward" type="button">Forward</button>'
         '<button class="btn small" id="play" type="button">Play</button><input type="range" id="at" min="0" max="0" value="0" aria-label="Place in the run">'
         '<button class="btn small" id="now" type="button">Follow the run</button><span class="state" id="place"></span></div>'
         '<div class="watch"><div class="pane"><h2 id="title">Workflow</h2><div class="scroll" id="graph"></div>'
         '<div class="in done">The state of the run has a thick green border and the word “now”. A module being called has the word “called”. '
         'A dashed arrow is where an error continues. Where system.yaml says so, a refused call ends the run instead.</div></div>'
         '<div class="side"><div class="pane"><h2>What happened</h2><div class="in" id="events"></div></div>'
         '<div class="pane"><h2>Saved values · names and labels</h2><div class="in" id="saved"></div></div></div></div></div>')


# The tab "Run": what static/run.js fills in. Its own style rules have names that start with `rv-`.
RUN = """<div class="rv" id="rv" data-token="{token}"><style>
body.wide .wrap{max-width:1500px}
.rv{display:flex;flex-direction:column;gap:12px;--rv-lab:#3d4f9c}.rv [hidden]{display:none!important}
.rv h2{margin:0;font-size:15px;font-weight:700}.rv p{margin:0}.rv button,.rv select{font:inherit;color:inherit}
.rv-row{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center}.rv-row label{display:flex;gap:6px;align-items:center;font-weight:700}
.rv-dim{color:var(--rv-dim)}.rv-small{font-size:13px}.rv-mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px;overflow-wrap:anywhere}
.rv-btn{background:var(--rv-panel);border:2px solid var(--rv-line);border-radius:999px;padding:6px 14px;min-height:38px;font-weight:700;cursor:pointer}
.rv-btn:hover{border-color:var(--rv-ink)}.rv-btn.rv-main{background:var(--rv-ink);color:var(--rv-panel);border-color:var(--rv-ink)}.rv-btn:disabled{opacity:.45;cursor:default}
.rv-btn.rv-sm,.rv select.rv-sm{min-height:30px;padding:2px 12px}
.rv-field{font:inherit;color:inherit;font-weight:400;border:2px solid var(--rv-line);background:var(--rv-sunk);border-radius:999px;padding:6px 12px;min-height:38px;width:9em}
.rv select{font-weight:400;border:2px solid var(--rv-line);background:var(--rv-sunk);border-radius:999px;padding:6px 12px;min-height:38px;max-width:100%}
.rv-pill{font-size:12.5px;font-weight:700;border-radius:999px;padding:2px 10px;border:1px solid currentColor}
.rv-pill.rv-on{color:var(--rv-on);background:var(--rv-onbg)}.rv-pill.rv-off{color:var(--rv-panel);background:var(--rv-bad);border-color:var(--rv-bad)}
.rv-lab{display:inline-block;font-size:11.5px;font-weight:600;line-height:1.5;border-radius:999px;padding:0 7px;color:var(--rv-lab);border:1.5px solid currentColor;white-space:nowrap;background:color-mix(in srgb,currentColor 14%,transparent)}
.rv-w{background:var(--rv-panel);border:1px solid var(--rv-line);border-radius:18px 18px 4px 18px;min-width:0;overflow:hidden}
.rv-w>header{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center;padding:8px 14px;cursor:pointer;user-select:none}
.rv-tog{margin-left:auto;border:1px solid var(--rv-line);border-radius:50%;width:26px;height:26px;background:var(--rv-sunk);font-weight:700;line-height:1;cursor:pointer}
.rv-in{padding:10px 14px 14px;border-top:1px solid var(--rv-line);display:flex;flex-direction:column;gap:10px;overflow:auto;resize:both;box-sizing:border-box;min-height:85px;min-width:160px;max-width:100%}
.rv-below{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-start}.rv-below>.rv-w{flex:1 1 300px;max-width:100%}
.rv-below>.rv-w:has(>.rv-in[style*="width"]){flex:none}  /* dragged by its corner: as wide as the user made it; the others share the rest of the row, or go to the next */
.rv-cywrap{position:relative;height:620px;resize:both;max-width:100%;min-width:300px;overflow:hidden;border-top:1px solid var(--rv-line);background:var(--rv-sunk)}
#rv-cy{position:absolute;inset:0}#rv-ov{position:absolute;inset:0;pointer-events:none;overflow:hidden}
.rv-ov{position:absolute;left:0;top:0;transform-origin:0 0;padding:3px 7px;display:flex;flex-direction:column;gap:3px;font-size:12px;color:var(--rv-ink);
  border:4px solid transparent;border-radius:9px;background:var(--rv-panel) padding-box}
.rv-ov.rv-bad{background-color:var(--rv-badbg)}.rv-ov.rv-good{background-color:var(--rv-onbg)}
.rv-name{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-weight:600;font-size:12.5px}.rv-head{display:flex;gap:6px;align-items:baseline}
.rv-ref{border:1.5px solid currentColor;border-radius:4px;padding:0 4px;color:var(--rv-lab);font-weight:700;white-space:nowrap;background:color-mix(in srgb,currentColor 14%,transparent)}.rv-ref.rv-file{border-style:dashed}
.rv-ov .rv-mono{font-size:11.5px}.rv-ov .rv-lab{font-size:10.5px}.rv-ov .rv-small{font-size:11.5px}
.rv-ov.rv-spec .rv-mono,.rv-ov.rv-spec .rv-small{font-size:10.5px}.rv-ov.rv-spec .rv-lab{font-size:10px}.rv-ov.rv-spec .rv-arg{padding:2px 0}
.rv-verdict{font-weight:800;font-size:12px;margin-left:auto;white-space:nowrap}.rv-ok{color:var(--rv-on)}.rv-no{color:var(--rv-bad)}
.rv-arg{display:flex;flex-wrap:wrap;gap:3px 6px;align-items:baseline;padding:3px 0;border-top:1px solid var(--rv-line)}
.rv-yes{color:var(--rv-on);font-weight:700}.rv-no2{color:var(--rv-bad);font-weight:700}.rv-redacted{color:var(--rv-dim)}
.rv-bar{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;padding:6px 14px}
.rv-tree{display:flex;flex-direction:column;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px}
.rv-st{font-weight:700;padding:6px 0 2px}.rv-tree button{all:unset;display:flex;gap:8px;align-items:baseline;padding:3px 0 3px 22px;cursor:pointer;width:100%;box-sizing:border-box}
.rv-tree button.rv-top{padding-left:0}.rv-tree button:hover{background:var(--rv-sunk)}.rv-plus{margin-left:auto;color:var(--rv-dim)}
.rv-said{margin:0 0 3px 22px;color:var(--rv-bad);white-space:normal;overflow-wrap:anywhere}.rv-ended{font-weight:700;padding:6px 0 2px}
.rv-det{margin:2px 0 6px 22px;padding:6px 10px;border-left:3px solid var(--rv-line);font-size:13px;display:flex;flex-direction:column;gap:4px}
.rv-tree button.rv-sub{padding-left:0;font-weight:700}.rv-sent{padding:2px 0 6px 8px;font-size:12px;overflow-wrap:anywhere}
.rv-kv{display:flex;gap:8px;align-items:baseline;padding:1px 0}.rv-kv>b{flex:none;color:var(--rv-dim);font-weight:600}
.rv-kv.rv-under{display:block}.rv-kv.rv-under>.rv-kvs{margin-left:12px}.rv-kvs{min-width:0}
.rv-text{white-space:pre-wrap;background:var(--rv-sunk);border-radius:4px;padding:0 4px;min-width:0}.rv-kv.rv-under>.rv-text{display:block;margin-left:12px}
.rv table{border-collapse:collapse;width:100%}.rv th,.rv td{text-align:left;vertical-align:top;padding:5px 10px 5px 0;border-top:1px solid var(--rv-line);font-size:13.5px}
.rv th{border-top:0;font-size:12.5px;color:var(--rv-dim);font-weight:600}.rv-tbl{overflow-x:auto}#rv-vars td:first-child{white-space:nowrap}#rv-vars td.rv-val{min-width:9em}
.rv-nolabels #rv-ov .rv-lab,.rv-nolabels #rv-ov .rv-need{display:none}  /* "Labels" off: the Viewer draws no label; the Log and Saved values keep theirs */
.rv-glow{position:absolute;left:0;top:0;width:14px;height:14px;margin:-7px 0 0 -7px;border-radius:50%;background:var(--rv-go);box-shadow:0 0 14px 7px var(--rv-go);z-index:20}
</style>
<section class="rv-w"><header><h2>Setup</h2><span class="rv-small rv-dim" id="rv-setupline"></span><button class="rv-tog" aria-label="Open or close Setup">−</button></header>
<div class="rv-in" style="min-height:0;resize:none"><div class="rv-row"><label id="rv-scn">Scenario <select id="rv-scenario"></select></label><label id="rv-wfl">Workflow <select id="rv-workflow"></select></label>
<label>Speed <select id="rv-speed"><option value="3000">Slow</option><option value="1500">Normal</option><option value="500">Fast</option></select></label>
<span class="rv-row" id="rv-values"></span></div></div></section>
<div class="rv-row"><button class="rv-btn rv-main" id="rv-run">Run</button><button class="rv-btn" id="rv-pause" disabled>Pause</button>
<button class="rv-btn" id="rv-step">One step</button><button class="rv-btn" id="rv-reset">Start over</button><span class="rv-small rv-dim" id="rv-where"></span>
<span class="rv-small rv-no2" id="rv-msg"></span><span id="rv-prot" style="margin-left:auto"></span></div>
<section class="rv-w"><header><h2>Viewer</h2><button class="rv-tog" aria-label="Open or close Viewer">−</button></header>
<div class="rv-in" style="padding:0;gap:0;resize:none"><div class="rv-bar rv-small">
<label><input type="checkbox" id="rv-follow"> Follow the run</label><label for="rv-zoom">Zoom</label>
<select id="rv-zoom" class="rv-sm"><option value="fit">Fit</option><option value="0.75">75%</option><option value="1">100%</option><option value="1.25">125%</option><option value="1.5">150%</option></select>
<button class="rv-btn rv-sm" id="rv-zout" aria-label="Zoom out">−</button><button class="rv-btn rv-sm" id="rv-zin" aria-label="Zoom in">+</button>
<label><input type="checkbox" id="rv-errs"> Error routes</label><label><input type="checkbox" id="rv-labels"> Labels</label>
<label><input type="checkbox" id="rv-details"> Call details</label><label for="rv-prev">Previous shown</label>
<select id="rv-prev" class="rv-sm"><option>0</option><option>1</option><option>2</option><option>3</option></select>
<button class="rv-btn rv-sm" id="rv-places">Default places</button></div>
<div class="rv-cywrap"><div id="rv-cy"></div><div id="rv-ov"></div></div></div></section>
<div class="rv-below">
<section class="rv-w"><header><h2>Log</h2><span class="rv-small rv-dim" id="rv-logline"></span><button class="rv-tog" aria-label="Open or close Log">−</button></header>
<div class="rv-in" style="height:255px"><div class="rv-tree" id="rv-log"></div></div></section>
<section class="rv-w"><header><h2>Sent out</h2><span class="rv-small rv-dim" id="rv-worldline"></span><button class="rv-tog" aria-label="Open or close Sent out">−</button></header>
<div class="rv-in"><div id="rv-world"></div></div></section>
<section class="rv-w"><header><h2>Saved values</h2><span class="rv-small rv-dim" id="rv-varsline"></span><button class="rv-tog" aria-label="Open or close Saved values">−</button></header>
<div class="rv-in"><div class="rv-tbl"><table id="rv-vars"></table></div></div></section>
</div></div>"""


def _as_written(given: dict[str, Any], project: Project) -> dict[str, str]:
    """Each argument that the workflow file sets (`with`), as the page draws it in a call: a reference as `$` and its path;
    a value written in the file as its text, only when the page is sent values (`show_values`), else "workflow file"."""
    out = {}
    for name, written in given.items():
        found = reference(written)
        if found:                                   # "{vars.request}" is $request; "{history}" is $history
            root, path = found
            inside = show_path(path) if path else ""
            out[name] = "$" + (inside or root if root == "vars" else root + ("." + inside if inside else ""))
        else:
            out[name] = json.dumps(written, ensure_ascii=False) if project.ui.get("show_values") else "workflow file"
    return out


def graph(project: Project) -> dict[str, Any]:
    """What the tabs "Watch" and "Run" and the page in four steps draw of each workflow: its states in rows by their distance from the start, the modules
    each one calls, and the arrows. Every name is the configuration's."""
    out = {}
    for workflow in project.workflows.values():
        rows, seen = [[workflow.start]], {workflow.start}
        while rows[-1]:
            following = []
            for name in rows[-1]:
                state = workflow.states[name]
                for target in successors(state) + [workflow.on_error]:
                    if target not in seen:
                        seen.add(target)
                        following.append(target)
            rows.append(following)
        rows[-1] = [name for name in workflow.states if name not in seen]                 # states no route reaches, last
        states, arrows, modules = [], [], []
        for row, names in enumerate(rows):
            for column, name in enumerate(names):
                state = workflow.states[name]
                called: list[str] = []
                for step in state.get("steps") or []:
                    called += [step["chosen_by"], *step["call_one_of"]] if "call_one_of" in step else [step["call"]]
                called = [call for call in dict.fromkeys(called) if call in project.declarations]
                modules += called
                steps = [{"chosen_by": step["chosen_by"], "save_as": step.get("save_as"),
                          "one_of": [{"name": tool, "save_as": spec.get("save_as"), "fixed": _as_written(spec.get("with") or {}, project)}
                                     for tool, spec in step["call_one_of"].items()]} if "call_one_of" in step else
                         {"call": step["call"], "save_as": step.get("save_as")} for step in state.get("steps") or []]
                states.append({"name": name, "row": row, "column": column, "end": bool(state.get("end")), "calls": called,
                               "agent": any("call_one_of" in step for step in state.get("steps") or []), "steps": steps})
                following = state.get("next")
                if isinstance(following, str):
                    arrows.append({"from": name, "to": following, "key": "", "error": False})
                elif isinstance(following, dict):
                    keys: dict[str, list[str]] = {}
                    for key, target in [*following["goto"].items(), *([("else", following["else"])] if "else" in following else [])]:
                        keys.setdefault(target, []).append("true" if key is True else "false" if key is False else str(key))
                    arrows += [{"from": name, "to": target, "key": ", ".join(some), "error": False} for target, some in keys.items()]
                if state.get("on_error") not in (None, name):     # an error in the state its route names ends the run
                    arrows.append({"from": name, "to": state["on_error"], "key": "error", "error": True})
        out[workflow.name] = {"start": workflow.start, "on_error": workflow.on_error, "states": states, "arrows": arrows,
                              "modules": list(dict.fromkeys(modules))}
    return {"workflows": out, "labels": {label: spec["words"] for label, spec in project.ui.get("labels", {}).items()},
            "colours": {label: spec["colour"] for label, spec in project.ui.get("labels", {}).items()}, "tools": _tools(project), "setup": project.setup,
            "keeps_requests": "log_requests" in project.engine_facts,      # the setup has the line `log_requests` (2.7)
            "scenarios": [{"name": one["name"], "description": one["description"], "setup": one["setup"],
                           # each value with `one_of`: what it is in this scenario, and what the setup says of the tool of that name
                           "chooses": [{"name": name, **_choices(project, [one["values"].get(name, spec["default"])])[0]}
                                       for name, spec in project.values.items() if spec["one_of"]]} for one in project.scenarios]}


def _choices(project: Project, options: list[Any]) -> list[dict[str, Any]]:
    """For the page: each thing a value may be, with what the setup says of the tool of that name (2.6, `description`):
    the kind of its client, and the description. "" when no tool has that name, or it states none."""
    said = described_tools(project)
    return [{"value": option, "says": f"({said[option]['kind']}): {said[option]['description']}" if isinstance(option, str) and option in said else ""}
            for option in options]


def _tools(project: Project) -> dict[str, Any]:
    """For the tab "Run", each module as a tool: its parameters; the labels that an argument needs (those of the
    exceptions that name the module, for each rule that no exception lifts whatever the arguments carry); the labels
    its result may get; whether a call of it is an output or leaves the network; and the tool it uses now, with the
    kind of that tool's client as the setup states it."""
    out = {}
    for name, declaration in project.declarations.items():
        named = [e for e in project.exceptions if isinstance(e["except"].get("call"), list) and name in e["except"]["call"]]
        lifted = {e["rule"] for e in named if "arguments" not in e["except"] and "carrying" not in e["except"]}
        needs: dict[str, set[str]] = {}
        for e in named:
            for argument, labels in (e["except"].get("arguments") or {}).items() if e["rule"] not in lifted else []:
                needs.setdefault(argument, set()).update(label for label, wanted in labels.items() if wanted is True)
        may_get = {label for label, wanted in declaration.requests.items() if wanted}
        may_get.update(label for part in declaration.part_requests.values() for label, wanted in part.items() if wanted)
        facts = project.facts[name].values if name in project.facts else {}
        tool = project.facts[name].tool if name in project.facts else None
        out[name] = {"parameters": [p for p in inspect.signature(declaration.function).parameters if p != "ctx"],
                     "needs": {argument: sorted(labels) for argument, labels in needs.items() if labels}, "may_get": sorted(may_get),
                     "sends_out": bool(facts.get("OUTPUT") or facts.get("LEAVES_NETWORK")),
                     "tool": tool or None, "kind": str(project.tools[tool]["client"].get("kind", "endpoint")) if tool else None}
    return out


def render(session: Session, tab: str, message: str = "", nonce: str = "") -> str:
    project = session.project
    tabs = "".join(f'<a href="{path}"{" class=\"on\"" if tab == name else ""}>{title}</a>'
                   for name, path, title in (("talk", "/", "Conversation"), ("check", "/check", "Rules and exceptions"), ("workflows", "/workflows", "Workflows"))
                   + ((("watch", "/watch", "Watch"), ("run", "/run", "Run")) if session.live else ()) + (("log", "/log", "Log"),) + ((("values", "/values", "State"),) if project.ui.get("state_tab") else ()))
    if tab == "talk":
        body = f'<div class="cols"><div class="talk" id="talk">{_talk(session)}</div><aside class="side" id="side">{_side(session)}</aside></div>'
    elif tab == "watch":
        body = WATCH
    elif tab == "run":
        body = RUN.replace("{token}", _e(session.token))
    else:
        body = {"check": _check, "workflows": _workflows, "values": _values, "log": _log}[tab](session)
    note = f'<div class="message">{_e(message)}</div>' if message else ""
    note = (f'<div class="setup-note">{_e(project.note)}</div>' if project.note else "") + note
    # Every tab asks the program, every 1.5 seconds, whether it still answers; when it does not (stopped, or the
    # connection is gone), a bar at the top says so, since a link or a button would then do nothing. On the
    # conversation's tab the same answer brings the side up to date and draws the page again when it changed.
    talk = ('const side=document.getElementById("side");if(side)side.innerHTML=s.side;'
            'const busy=document.activeElement&&["TEXTAREA","INPUT"].includes(document.activeElement.tagName)&&document.activeElement.value;'
            'if(s.version!==seen&&!busy)location.reload();') if tab == "talk" else ""
    script = (f'<script nonce="{nonce}">let seen={session.page.version};const gone=document.getElementById("gone");'
              f'setInterval(async()=>{{try{{const r=await fetch("/state",{{signal:AbortSignal.timeout(4000)}});'
              f'gone.hidden=r.ok;if(!r.ok)return;const s=await r.json();{talk}}}catch(e){{gone.hidden=false}}}},1500);'
              f'{_FOLLOW if tab == "talk" else ""}</script>'
              + (f'<script nonce="{nonce}" src="/static/watch.js"></script>' if tab == "watch" else "")
              + (f'<script nonce="{nonce}" src="/static/cytoscape.min.js"></script><script nonce="{nonce}" src="/static/run.js"></script>' if tab == "run" else ""))
    gone = ('<div id="gone" class="message bad gone" hidden>The program does not answer: it was stopped, or the connection to it is lost. '
            'Nothing on this page works until it answers again. What is displayed is from before.</div>')
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{_e(project.folder.name)}</title><style>{_CSS}{_label_css(project.ui)}</style></head><body{" class=\"fixed\"" if tab == "talk" else " class=\"wide\"" if tab == "run" else ""}><div class="wrap">'
            f'<header><h1>{_e(project.folder.name)}</h1><span class="sub">setup <span class="mono">{_e(project.setup)}</span></span><span class="sub">Project Chaperone <span class="mono">{__version__}</span></span></header>'
            f'<nav>{tabs}</nav>{gone}{note}{body}</div>{script}</body></html>')


# ---- the page in four steps (Session.flow): project, scenario, approve, run ---------------------------------------------

FLOW = """<div class="fl" id="fl" data-token="{token}" data-step="{step}"><style>
.fl{display:flex;flex-direction:column;gap:14px}.fl [hidden]{display:none!important}
.fl-steps{display:flex;flex-wrap:wrap;gap:8px}.fl-steps button{font:inherit;color:inherit;background:var(--surface);border:2px solid var(--line);border-radius:999px;padding:6px 16px;min-height:38px;font-weight:700;cursor:pointer}
.fl-steps button.on{background:var(--fg);color:var(--surface);border-color:var(--fg)}
.fl-card{background:var(--surface);border:2px solid var(--line);border-radius:16px;padding:12px 16px;display:flex;flex-direction:column;gap:6px;cursor:pointer;text-align:left;font:inherit;color:inherit}
.fl-card.on{border-color:var(--good);cursor:default}.fl-two{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 28px;align-items:start}@media(max-width:860px){.fl-two{grid-template-columns:1fr}}.fl-card b{font-size:16px}.fl-list{display:flex;flex-direction:column;gap:10px;max-width:760px}
.fl-next{font:inherit;background:var(--fg);color:var(--surface);border:2px solid var(--fg);border-radius:999px;padding:8px 22px;min-height:40px;font-weight:700;cursor:pointer;align-self:flex-start}
.fl-next:disabled{opacity:.45;cursor:default}.fl-value{display:flex;flex-direction:column;gap:4px;max-width:760px}
.fl-value input,.fl-value textarea,.fl-value select{font:13px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:inherit;background:var(--sunk);border:2px solid var(--line);border-radius:10px;padding:6px 10px}
.fl-small{font-size:13px;color:var(--muted)}.fl-bad{color:var(--bad);font-weight:700}.fl h2{margin:0;font-size:17px}
.fl-row{display:flex;flex-wrap:wrap;gap:6px 16px;align-items:flex-start}.fl-row>details{min-width:260px}
.fl-must{border:2px solid var(--bad);border-radius:4px;padding:8px 12px;display:flex;flex-direction:column;gap:8px}.fl-must>div>strong{color:var(--bad)}
.fl-none{border:2px solid var(--good);border-radius:4px;padding:8px 12px}.fl-none strong{color:var(--good)}
.fl-reset{background:var(--surface);color:var(--bad);border-color:var(--bad)}.fl-row{align-items:center}
.fl-link{all:unset;cursor:pointer;text-decoration:underline;text-underline-offset:3px}.fl-link.on{font-weight:700}.fl-line{font-size:14px}
.fl-panel{border-left:3px solid var(--line);padding:4px 0 4px 12px;display:flex;flex-direction:column;gap:4px}
.fl-case{display:flex;flex-wrap:wrap;gap:4px 20px;align-items:baseline}.fl-case .fl-name{font-weight:600}.fl-case .fl-what{min-width:470px}.approvals .fl-case label{display:inline}
</style>
<div class="fl-steps" id="fl-steps"><button data-step="1">1 Project</button><button data-step="2">2 Scenario</button><button data-step="3">3 Approve</button><button data-step="4">4 Run</button></div>
<div class="fl-bad" id="fl-msg">{message}</div>
<section id="fl-1" hidden><h2>Project</h2><div class="fl-list" id="fl-projects"></div></section>
<section id="fl-2" hidden><div class="fl-two"><div class="fl"><h2>Scenario</h2><div class="fl-list" id="fl-scenarios"></div></div>
<div class="fl"><h2 id="fl-vh">Values</h2><div class="fl-list" id="fl-values"></div></div></div></section>
<section id="fl-3" hidden class="fl"><h2>Pre-run check: rules and possible violations</h2><div class="fl-row"><button class="fl-next" id="fl-begin" disabled>Continue to Run</button>
<button class="fl-next" id="fl-blockall" form="fl-answers" name="choice" value="forbid" hidden>Block all possible violations not addressed</button>
<form method="post" action="/withdraw"><input type="hidden" name="token" value="{token}"><button class="fl-next fl-reset" id="fl-reset" disabled title="Deletes every user-approved exception and every acknowledged risk that was added on this page. With none, there is nothing to reset.">Reset approvals</button></form></div>
<div id="fl-risks"></div></section>
<section id="fl-4" hidden class="fl"><div id="fl-talk"></div>{run}</section>
</div>"""


def _flow_page(session: Session, message: str = "", step: int = 0) -> Answer:
    """The one page of a session in four steps. Its script (static/flow.js) fills the first three; static/run.js the last.
    `step`: the step to open on, when this page is the answer to a form of that step."""
    project, nonce = session.project, secrets.token_urlsafe(12)
    body = FLOW.replace("{run}", RUN).replace("{token}", _e(session.token)).replace("{message}", _e(message)).replace("{step}", str(step or ""))
    scripts = "".join(f'<script nonce="{nonce}" src="/static/{name}"></script>' for name in ("cytoscape.min.js", "run.js", "flow.js"))
    note = f'<div class="setup-note">{_e(project.note)}</div>' if project.note else ""
    return Answer(200, (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{_e(project.folder.name)}</title><style>{_CSS}{_label_css(project.ui)}</style></head><body class="wide"><div class="wrap">'
        f'<header><h1>{_e(project.folder.name)}</h1><span class="sub">setup <span class="mono">{_e(project.setup)}</span></span><span class="sub">Project Chaperone <span class="mono">{__version__}</span></span></header>'
        f'{note}{body}</div>{scripts}</body></html>'), nonce=nonce)


def _flow_projects(session: Session) -> Answer:
    return Answer(200, json.dumps({"projects": session.projects, "open": next(
        (one["folder"] for one in session.projects if FilePath(one["folder"]).resolve() == session.project.folder.resolve()), None)}), "application/json")


ADDRESSED = ("unresolved", "acknowledged", "user", "listed")    # of several, the least addressed one counts


def _state(rules: dict[str, dict[str, Any]]) -> str:
    return min((one["kind"] for one in rules.values()), key=ADDRESSED.index)


def _found(session: Session, result: prerun.Result) -> dict[str, dict[str, dict[str, Any]]]:
    """Every possible violation, as the pre-run check found it: for each module, each rule that forbids a call of it,
    with how that is covered (`kind`, and `how` in a few words) and the calls that remain (`open`). `listed`: an
    exception of the configuration permits the call on every run. `user`: a user-approved exception does.
    `acknowledged`: an acknowledged risk names it, so it stays blocked. `unresolved`: it remains. In the four steps a
    call that an exception permits only with labels remains until it is acknowledged; on the old page it is
    `listed`, and nothing is asked of it."""
    project, known = session.project, prerun.acknowledged(session.state)
    by_id = {e["id"]: e for e in project.exceptions}

    def needs(name: str) -> str:
        """What the exception `name` asks of a call: "POST_LEAVES_EX permits it only when url carries SHOP and data carries OFFICIAL"."""
        permit = by_id[name]["except"]
        asked_ = [f'{argument} {"carries" if value else "does not carry"} {label}' for argument, labels in permit.get("arguments", {}).items() for label, value in labels.items()]
        asked_ += [f'the data {"carries" if value else "does not carry"} {label}' for label, value in permit.get("carrying", {}).items()]
        return f'{name} permits it only when {" and ".join(asked_) or "it passes no other argument than those the exception names"}'
    pairs: dict[tuple[str, str], tuple[str, str]] = {}
    for e in project.exceptions:
        for call in result.permits.get(e["id"], []):
            pairs[(e["rule"], call)] = ("user", f'covered: excepted on this page, by {e["id"]}') if e.get("user") else ("listed", f'covered: excepted in the configuration, by {e["id"]}')
    for entry in result.with_labels:
        key, only = (entry["rule"], entry["call"]), "; ".join(needs(name) for name in entry["exceptions"])
        pairs[key] = ("acknowledged", f"covered: blocked on this page. {only}") if key in known else ("unresolved", f"remains. {only}") if session.flow else ("listed", only)
    for entry in result.refused:
        key = (entry["rule"], entry["call"])
        pairs[key] = ("acknowledged", "covered: blocked on this page") if key in known else (
            "unresolved", "remains. No exception permits it" + (f": {prerun.because(result, entry)}" if entry["label"] else ""))
    cases: dict[str, dict[str, dict[str, Any]]] = {}
    for (rule, call), (kind, how) in pairs.items():         # a module called in several states: one line, as its least covered call
        one = cases.setdefault(call.split(": ", 1)[1], {}).setdefault(rule, {"kind": kind, "how": how, "open": [], "calls": []})
        if ADDRESSED.index(kind) < ADDRESSED.index(one["kind"]):
            one["kind"], one["how"] = kind, how
        one["calls"].append(call)
        one["open"] += [call] if kind == "unresolved" else []
    return cases


def _unresolved(session: Session, result: prerun.Result) -> int:
    """The number of modules that need an answer: those with a possible violation that remains."""
    return sum(1 for rules in _found(session, result).values() if _state(rules) == "unresolved")


def _risks(session: Session, result: prerun.Result) -> str:
    """The step Approve, the pre-run check, in its short form. One line of counts. Then one line for each module that
    could violate a rule: how many rules, how many of them are covered, how many remain; with the choice Block or
    Except where some remain, and Reset where something was added on this page for it. The modules that the
    configuration covers whole are one click away, as is every detail (`data-show` opens the `data-panel` of that
    name: static/flow.js). A possible violation is one module and one rule that forbids a call of it."""
    project, known = session.project, prerun.acknowledged(session.state)
    blocks, cases = prerun.by_rule(project, result, known), _found(session, result)
    count = lambda number, word: f"{number} {word}{'' if number == 1 else 's'}"
    token = f'<input type="hidden" name="token" value="{_e(session.token)}">'
    written = lambda e: (f'<div class="mono">{_e(e["id"])}: {_e(e["rule"])}, except: {_e(prerun._flow(e["except"]))}'
                         + (f' <span class="done">{_e(prerun._place(e))}</span>' if e.get("line") else "") + "</div>")
    link = lambda name, text: f'<button type="button" class="fl-link" data-show="{name}">{_e(text)}</button>'
    panel = lambda name, lines: f'<div class="fl-panel" data-panel="{name}" hidden>{"".join(lines) or "<div>None.</div>"}</div>'
    configured = [e for e in project.exceptions if not e.get("user")]
    kinds = [one["kind"] for rules in cases.values() for one in rules.values()]
    here = sum(1 for kind in kinds if kind in ("user", "acknowledged"))
    alone = {e["except"]["call"][0] for e in project.exceptions if e.get("user") and isinstance(e["except"].get("call"), list) and len(e["except"]["call"]) == 1}
    added = alone | {call.split(": ", 1)[-1] for _, call in known}                    # the modules that Reset has something to delete for

    def row(place: int, module: str) -> str:
        rules = cases[module]
        remain = {rule: one for rule, one in rules.items() if one["kind"] == "unresolved"}
        states = sorted({call.split(": ", 1)[0] for one in rules.values() for call in one["calls"]})
        return (f'<div class="fl-case"><span class="fl-what"><span class="mono fl-name">{_e(module)}</span> could violate {count(len(rules), "rule")}, '
                f'{len(rules) - len(remain)} already covered, {len(remain)} remain{"s" if len(remain) == 1 else ""}</span>'
                + "".join(f'<span class="fl-small">{word}</span>' for kind, word in (("acknowledged", "blocked"), ("user", "excepted")) if any(one["kind"] == kind for one in rules.values()))
                + (f'<label><input type="radio" name="module:{_e(module)}" value="forbid" checked> Block</label>'
                   f'<label><input type="radio" name="module:{_e(module)}" value="permit"> Except</label>' if remain else "")
                + (f'<button class="btn small" form="fl-resets" name="what" value="module:{_e(module)}">Reset</button>' if module in added else "")
                + link(f"case{place}", "details") + "</div>"
                + panel(f"case{place}", [f'<div><span class="mono">{_e(rule)}</span>: {_e(one["how"])}.</div>' for rule, one in rules.items()]
                        + [f'<div class="done">Called in {_e(", ".join(states))}.</div>']
                        + (['<div class="done">Block adds an acknowledged risk for each rule that remains. Except adds:</div>']
                           + [f'<div class="mono">rule: {_e(rule)}, except: {{call: [{_e(module)}]}}</div>' for rule in remain] if remain else [])))
    order = sorted(cases, key=lambda module: (ADDRESSED.index(_state(cases[module])), module))
    open_ = [module for module in order if _state(cases[module]) == "unresolved"]
    on_page = [module for module in order if module not in open_ and (module in added or any(one["kind"] != "listed" for one in cases[module].values()))]
    in_file = [module for module in order if module not in open_ and module not in on_page]
    out = ['<div class="pane approvals"><div class="in">',
           f'<div class="fl-line">{link("rules", count(len(project.rules), "rule"))} · {link("listed", count(len(configured), "exception"))} · '
           f'{count(len(kinds), "possible violation")}: {link("file", str(kinds.count("listed")) + " covered in the configuration")}, '
           f'{here} covered on this page, <strong>{kinds.count("unresolved")} remain{"s" if kinds.count("unresolved") == 1 else ""}</strong></div>',
           f'<form method="post" action="/withdraw" id="fl-resets" hidden>{token}</form>',
           panel("rules", [f'<div class="mono">{_e(rule["id"])}: never: {_e(prerun._flow(rule["never"]))} <span class="done">{_e(prerun._place(rule))}</span></div>'
                           for rule in project.rules]),
           panel("listed", [written(e) for e in configured] + (['<div class="done">Changed in the file, not on this page.</div>'] if configured else [])),
           panel("file", [row(order.index(module), module) for module in in_file]),
           f'<form method="post" action="/approve" id="fl-answers">{token}<input type="hidden" name="result" value="{asked(result, blocks)}">']
    if open_:
        out.append('<div class="fl-must"><div><strong>ACTION REQUIRED:</strong> block or except each.</div>' + "".join(row(order.index(module), module) for module in open_)
                   + '<div class="actions"><button class="btn go" name="choice" value="each">Apply</button></div></div>')
    else:
        out.append('<div class="fl-none"><strong>No action required.</strong></div>')
    out += [row(order.index(module), module) for module in on_page]
    optional = []
    if open_ and project.ui.get("offer_permit_all"):
        optional.append(f'<button class="btn small" name="choice" value="permit">Except all that remain, for a demonstration</button>')
    earlier = [e for e in prerun.accepted(session.state) if e["project"] == result.project and e["setup"] == result.setup]
    last = earlier[-1]["by"] if earlier and earlier[-1]["by"] != "unnamed" else ""
    optional += [link("who", f"who answered ({len(earlier)})"), link("full", "full report")]
    out.append(f'<div class="fl-line"><span class="done">Optional:</span> {" · ".join(optional)}</div></form>')
    out.append(panel("who", [f'<label>The name on the record of the next answer <input type="text" name="by" form="fl-answers" value="{_e(last)}"></label>',
                             f'<div class="done">Kept in {_e(str(prerun.accepted_file(session.state)))}.</div>']
                     + [f'<div class="mono">{_e(e["by"])}, {_e(e["at"])}, {_e(prerun.how_accepted(e))}' + (f'; withdrawn {_e(e["withdrawn"])}' if e.get("withdrawn") else "") + "</div>"
                        for e in earlier]))
    out.append(panel("full", [_warnings(prerun.warnings(project, result, session.state))]
                     + [f'<div class="done">{_e(text.strip())}</div>' for agent in result.agents for text in prerun.agent_lines(agent)]
                     + [f'<pre>{_e(chr(10).join(block["lines"]))}</pre><details><summary>More details of {_e(block["rule"])}</summary>'
                        f'<pre>{_e(chr(10).join(block["details"]) or "  None.")}</pre></details>' for block in blocks]) + "</div></div>")
    return "".join(out)


def _flow_risks(session: Session) -> Answer:
    """The step Approve. `open`: the possible violations that need an answer before a run. `added`: the user-approved
    exceptions and the acknowledged risks, which "Reset approvals" deletes."""
    result = session.result()[0]
    added = sum(1 for e in session.project.exceptions if e.get("user")) + len(prerun.acknowledged(session.state))
    return Answer(200, json.dumps({"html": _risks(session, result), "open": _unresolved(session, result), "added": added}), "application/json")


def _flow_talk(session: Session) -> Answer:
    """What the workflows displayed and asked: the conversation of the old page, for the step Run."""
    page, ui = session.page, session.project.ui
    with page._changed:
        transcript, pending = list(page.transcript), list(page.pending)
    parts = [render_report(e["report"], e["marks"], ui, e["style"]) if e["kind"] == "show" else f'<div class="marker">{_e(e["text"])}</div>' if e["kind"] == "mark"
             else _notice(e["event"], ui) if e["kind"] == "notice" else _element(e["element"], session.token) for e in transcript]
    parts += [_element(element, session.token) for element in pending]
    return Answer(200, json.dumps({"html": "".join(parts), "version": page.version}), "application/json")


FLOW_GET = {"/": _flow_page, "/flow/projects": _flow_projects, "/flow/risks": _flow_risks, "/flow/talk": _flow_talk}


# ---- the answers, whichever server sends them --------------------------------------------------------------------------

@dataclass
class Answer:
    status: int
    body: str
    kind: str = "text/html; charset=utf-8"
    nonce: str = ""
    more: dict[str, str] = field(default_factory=dict)

    def data(self) -> bytes:
        """The body as UTF-8. A lone surrogate, which a value can hold, is sent as a backslash escape."""
        return self.body.encode("utf-8", errors="backslashreplace")

    def headers(self) -> dict[str, str]:
        return {"Content-Type": self.kind, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": f"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{self.nonce}'; "
                                           "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'", **self.more}


PLAIN = "text/plain; charset=utf-8"
TOO_MUCH = 1_000_000                                         # the longest form that is read


def cookie_ok(session: Session, cookies: str) -> bool:
    """Whether a request's Cookie header has this session's token."""
    cookie = SimpleCookie(cookies or "")
    return "guard_token" in cookie and hmac.compare_digest(cookie["guard_token"].value.encode(), session.token.encode())


def _answer_page(session: Session, tab: str, message: str = "") -> Answer:
    nonce = secrets.token_urlsafe(12)
    return Answer(200, render(session, tab, message, nonce), nonce=nonce)


def answer_get(session: Session, target: str, cookies: str) -> Answer:
    """The answer to GET `target` (a path and its query). Nothing is answered without the session's token."""
    url = urlsplit(target)
    given = parse_qs(url.query).get("token", [""])[0]
    if given:
        if not hmac.compare_digest(given.encode(), session.token.encode()):
            return Answer(403, "The token in the address is not this session's.", PLAIN)
        path = "/" + url.path.lstrip("/")                    # never an address of another host
        return Answer(303, "", more={"Location": path, "Set-Cookie": f"guard_token={session.token}; HttpOnly; SameSite=Strict; Path=/"})
    if not cookie_ok(session, cookies):
        return Answer(403, "Open the address printed when the project started; it includes a token.", PLAIN)
    if session.flow and url.path in FLOW_GET:
        return FLOW_GET[url.path](session)
    if url.path == "/state":
        return Answer(200, json.dumps({"version": session.page.version, "side": _side(session)}), "application/json")
    if session.live and url.path == "/graph":
        return Answer(200, json.dumps(graph(session.project)), "application/json")
    if session.live and url.path in ("/static/watch.js", "/static/run.js", "/static/flow.js", "/static/cytoscape.min.js"):
        return Answer(200, (STATIC / url.path.rsplit("/", 1)[1]).read_text(encoding="utf-8"), "text/javascript; charset=utf-8")
    if session.live and url.path == "/run/state":
        acceptance = session.result()[1]
        return Answer(200, json.dumps({"approved": prerun.how_accepted(acceptance) if acceptance else None, "running": session.running(),
                                       "show_values": bool(session.project.ui.get("show_values")),
                                       "scenario": session.chosen["name"] if session.chosen else None, "values": session.editable(),
                                       "every_value": session.every_value(), "initialized": session.initialized, "flow": session.flow, "held": session.held, "step_ms": round(session.step_seconds * 1000),
                                       "open": _unresolved(session, session.result()[0]),
                                       "user_exceptions": sum(1 for e in session.project.exceptions if e.get("user"))}), "application/json")
    if session.flow:                                         # the old page's tabs are not served
        return Answer(404, "There is no such page.", PLAIN)
    tab = {"/": "talk", "/check": "check", "/workflows": "workflows", "/log": "log", **({"/watch": "watch", "/run": "run"} if session.live else {}),
           **({"/values": "values"} if session.project.ui.get("state_tab") else {})}.get(url.path)
    return Answer(404, "There is no such page.", PLAIN) if tab is None else _answer_page(session, tab)


def answer_post(session: Session, target: str, cookies: str, body: bytes) -> Answer:
    """The answer to a form. It needs the token twice: in the cookie and in the form."""
    form = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    if not cookie_ok(session, cookies) or not hmac.compare_digest(form.get("token", [""])[0].encode(), session.token.encode()):
        return Answer(403, "The token is missing or is not this session's.", PLAIN)
    # In the four steps, every form but those of the step Approve (below) is on the step Run, so the answer returns to step 4.
    path, home = urlsplit(target).path, Answer(303, "", more={"Location": "/?step=4" if session.flow else "/"})
    if path == "/answer":
        element = form.get("element", [""])[0]
        if element.isdigit():
            session.page.answer(int(element), form, closed=form.get("act", [""])[0] == "close")
        return home
    if path in ("/start", "/stop"):
        message = (session.start if path == "/start" else session.stop)(form.get("workflow", [""])[0])
        return _answer_page(session, "talk", message) if message else home
    if session.live and path in ("/run/start", "/run/stop", "/run/scenario", "/run/value", "/run/pace"):     # the tab "Run": the answer is what to tell the user, or ""
        name = form.get("name", [""])[0]
        told = session.pace(name, form.get("value", [""])[0]) if path == "/run/pace" else session.set_value(name, form.get("value", [""])[0]) if path == "/run/value" else {
            "/run/start": lambda name: session.start(name, paced=True), "/run/stop": session.stop, "/run/scenario": session.scenario}[path](name)
        return Answer(200, json.dumps({"message": told}), "application/json")
    if session.flow and path in ("/flow/project", "/flow/begin"):
        told = session.open(form.get("name", [""])[0]) if path == "/flow/project" else session.begin()
        return Answer(200, json.dumps({"message": told}), "application/json")
    if session.flow and path in ("/approve", "/withdraw"):   # the step Approve: back to the page, with what there is to tell
        message = session.approve(form) if path == "/approve" else session.withdraw(form.get("what", [""])[0])
        return _flow_page(session, message, step=3) if message else Answer(303, "", more={"Location": "/?step=3"})
    if session.approve_on_page and path in ("/approve", "/withdraw"):
        message = session.approve(form) if path == "/approve" else session.withdraw()
        return _answer_page(session, "talk" if path == "/approve" else "check", message) if message else home
    if path == "/reset" and session.project.ui.get("reset_control") and form.get("sure", [""])[0] == "yes":
        return _answer_page(session, "values", session.reset())
    return Answer(404, "There is no such page.", PLAIN)


# ---- the standard library's server -------------------------------------------------------------------------------------

def _handler(session: Session) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *arguments: Any) -> None:    # the access log (C4) is the record; the HTTP server's own log is not kept
            return

        def _send(self, answer: Answer) -> None:
            data = answer.data()
            self.send_response(answer.status)
            for key, value in {**answer.headers(), "Content-Length": str(len(data))}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self._send(answer_get(session, self.path, self.headers.get("Cookie", "")))

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > TOO_MUCH:
                return self._send(Answer(413, "Too much was sent.", PLAIN))
            self._send(answer_post(session, self.path, self.headers.get("Cookie", ""), self.rfile.read(length)))
    return Handler
