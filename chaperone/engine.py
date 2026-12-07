"""The call check and the workflow engine (specification, section 4: C1 to C4; 2.12; rules P1 to P6).

`check_call` is C1 and C2: which rules forbid a call with these arguments, and which exception permits each.
`Run` runs one workflow: before every call of a module or of `decide` it checks the call; a call
that a rule forbids and no exception permits is refused before the module runs. After a module returns, the labels of
its result are computed by P1, P2 and P4. The access log (C4) records names and labels, never a value.

A module is passed plain data. Its tool is the object given for the tool's name in `tools`; building that object from
the setup's `client` is `chaperone.clients.build_tools`.

A step `call_one_of` is one attempt: a module chooses which of the listed modules is called and gives its arguments
(chaperone.choice). Every attempt is kept in the history, the failed ones included. A run counts its refused calls,
its other errors and the choices that were not valid, and reports each thing it does as an event, for a display.
"""

from __future__ import annotations

import contextlib
import copy
import re
import json
import secrets
import threading
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path as FilePath
from typing import Any, Callable, Mapping

from chaperone.connect.llm import EXCHANGES

from .choice import Attempt, facts, holds_empty, holds_reference, is_reference, labels_for, tools_for, ways
from .load import Project, selects
from .store import Store
from .values import DEEPEST, Problem, Value, apply_requests, equals, error, parse_path, result, scalar_paths, show_path, spreading_of, too_deep
from .wording import CHOICE_ERRORS
from .workflow import ERROR_TYPE, Workflow, left_to_choice, listed, reference

SHOWN_CHARS = 400                                             # the longest text of one value that a display is given
_REQUEST_FILES = threading.Lock()                             # each file of llm_requests gets its own number, across runs


class ModuleError(Exception):
    """What a module raises to report an error, with its type (2.3): a name of letters, digits and _, at most 64.
    The state the error continues in may read the type as `{error.type}`."""

    def __init__(self, type: str, message: str = "", detail: Any = None) -> None:
        super().__init__(message or type)
        self.type, self.message, self.detail = type, message or type, detail


@dataclass(frozen=True)
class Forbidden:
    rule: str
    exceptions: tuple[str, ...]                             # the exceptions that together permit the call; none: refused
    arguments: tuple[str, ...] = ()                         # of a refused call: each argument with a part that forbade it and no exception covers
    label: str = ""                                         # the rule's label, when it has one
    faults: tuple[tuple[str, tuple[tuple[str, str, tuple[str, ...]], ...]], ...] = ()
    # Of a refused call: what is at fault for each way it could be permitted. First "", for the labels the rule itself
    # reads, then the id of each exception, each with its faults: (argument, why, labels). `why` is `lacks`,
    # `lacks_in_part`, `carries`, `absent` (not passed, or empty) or `not_named` (the exception does not name it).

    @property
    def exception(self) -> str | None:
        """The ids of the exceptions that permit the call, as one text; None when the call is refused."""
        return ", ".join(self.exceptions) or None


WHY = {"lacks": "{0} does not carry {1}", "lacks_in_part": "not every part of {0} carries {1}", "carries": "{0} carries {1}",
       "absent": "{0} is not passed, or is empty", "not_named": "{0} is passed, and the exception does not name it"}


def why_refused(verdict: Forbidden) -> str:
    """What a refusal says after the rule's name: the arguments at fault for the rule, and what each exception lacks."""
    own = next((faults for exception, faults in verdict.faults if not exception), ())
    said = [{"carries": f"the argument {argument}, which carries {label}", "lacks": f"the argument {argument}, which does not carry {label}",
             "lacks_in_part": f"the argument {argument}, not every part of which carries {label}"}[why]
            for argument, why, labels in own for label in labels]
    text = (" for " + " and ".join(said) if said else "") + "; no exception permits it"
    for exception, faults in verdict.faults:
        if exception:
            text += f"; {exception} does not: " + ", ".join(WHY[why].format(argument, " and ".join(labels)) for argument, why, labels in faults)
    return text


def check_call(project: Project, name: str, arguments: Mapping[str, Value]) -> list[Forbidden]:
    """C1 and C2 for a call of the module or engine call `name`: one entry for each rule that forbids the call."""
    out: list[Forbidden] = []
    for rule in project.rules:
        never = rule["never"]
        if not selects(project, never["call"], name):
            continue
        forbidding: list[tuple[str, Value, tuple[Any, ...]]] = []          # (argument, its value, a scalar part)
        label = ""
        if "carrying" in never:
            (label, wanted), = never["carrying"].items()
            for argument, value in arguments.items():
                forbidding += [(argument, value, part) for part in _scalar_parts(value)
                               if (label in value.labels.get(part, ())) is wanted]
            if not forbidding:
                continue
        def holds(argument: str, needed: str, wanted: bool) -> bool:
            value = arguments.get(argument)                  # an argument not passed, or with no scalar part, does not hold:
            parts = _scalar_parts(value) if value is not None else []                        # the module would act on a value of its own
            return bool(parts) and all((needed in value.labels.get(part, ())) is wanted for part in parts)
        used, left = covering(project, rule, name, forbidding,
                              lambda part, needed, wanted: (needed in part[1].labels.get(part[2], ())) is wanted, holds, set(arguments))
        if used:
            out.append(Forbidden(rule["id"], used, (), label))
        else:
            out.append(Forbidden(rule["id"], (), tuple(dict.fromkeys(argument for argument, _, _ in left)), label,
                                 _faults(project, rule, name, arguments, left)))
    return out


def covering(project: Project, rule: Mapping[str, Any], name: str, forbidding: list[Any], carries: Any, holds: Any,
             passed: set[str]) -> tuple[tuple[str, ...], list[Any]]:
    """C2: the exceptions that together permit a call of `name` that `rule` forbids, in the order written, none when
    the call is refused; and the forbidding parts that no exception covers. An exception with neither `carrying` nor
    `arguments` permits the whole call. One with `arguments` permits the whole call when the call passes no argument
    that it does not name (`passed`: every argument the call may pass), and each argument it names with a label has a
    scalar part and every scalar part of it carries each label stated for it (`holds(argument, label, value)`; an
    argument not passed, or empty, does not hold). One with `carrying` covers the forbidding parts that carry its label
    (`carries(part, label, value)`); the call is permitted when every forbidding part is covered by some exception.
    An exception that covers no part still uncovered is not named."""
    used: list[str] = []
    left = list(forbidding)
    for exception in project.exceptions:
        allowed = exception["except"]
        if exception["rule"] != rule["id"] or not selects(project, allowed["call"], name):
            continue
        if "arguments" in allowed:
            if passed <= set(allowed["arguments"]) and all(holds(argument, needed, wanted) for argument, labels in allowed["arguments"].items()
                                                           for needed, wanted in labels.items()):
                return (*used, exception["id"]), []
            continue
        if "carrying" not in allowed:
            return (*used, exception["id"]), []
        (needed, wanted), = allowed["carrying"].items()
        still = [part for part in left if not carries(part, needed, wanted)]
        if len(still) < len(left):
            used.append(exception["id"])
            left = still
        if not left:
            return tuple(used), []
    return (), left


def _fault(value: Value | None, argument: str, label: str, wanted: bool) -> tuple[str, str, str]:
    """(argument, why, label): why `value` is not one whose every scalar part carries `label` as `wanted`."""
    parts = _scalar_parts(value) if value is not None else []
    if not parts:
        return argument, "absent", label
    carrying = sum(1 for part in parts if label in value.labels.get(part, ()))
    return argument, ("carries" if not wanted else "lacks_in_part" if carrying else "lacks"), label


def _faults(project: Project, rule: Mapping[str, Any], name: str, arguments: Mapping[str, Value], left: list[Any]) -> tuple[Any, ...]:
    """`Forbidden.faults` of a refused call. Two faults of one argument for one reason are one, with both labels."""
    def together(exception: str, faults: list[tuple[str, str, str]]) -> tuple[str, tuple[Any, ...]]:
        merged: dict[tuple[str, str], list[str]] = {}
        for argument, why, label in faults:
            merged.setdefault((argument, why), []).append(label)
        return exception, tuple((argument, why, () if why in ("absent", "not_named") else tuple(dict.fromkeys(labels)))
                                for (argument, why), labels in merged.items())
    at_fault = list(dict.fromkeys(argument for argument, _, _ in left))
    out = [together("", [_fault(arguments[a], a, label, not wanted) for a in at_fault])
           for label, wanted in rule["never"].get("carrying", {}).items()]
    for exception in project.exceptions:
        allowed = exception["except"]
        if exception["rule"] != rule["id"] or not selects(project, allowed["call"], name):
            continue
        if "arguments" in allowed:
            named = allowed["arguments"]
            faults = [(argument, "not_named", "") for argument in arguments if argument not in named]
            for argument, labels in named.items():
                value = arguments.get(argument)
                for label, wanted in labels.items():
                    parts = _scalar_parts(value) if value is not None else []
                    if not parts or any((label in value.labels.get(part, ())) is not wanted for part in parts):
                        faults.append(_fault(value, argument, label, wanted))
        else:                                                # `carrying`: the parts that no exception covers lack its label
            faults = [_fault(arguments[a], a, label, wanted)
                      for label, wanted in allowed["carrying"].items() for a in at_fault]
        out.append(together(exception["id"], faults))
    return tuple(out)


def _scalar_parts(value: Value) -> list[tuple[Any, ...]]:
    return list(scalar_paths(value.data))


@dataclass
class Outcome:
    workflow: str
    ended: str                                              # "end", "error", "too_many_states", "stopped"
    state: str                                              # the last state entered
    error: Value | None = None                              # the error that ended the run, if one did
    saved: dict[str, Value] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)    # refused calls, other errors, choices that were not valid


class Run:
    def __init__(self, project: Project, tools: Mapping[str, Any], store: Store,
                 log_file: str | FilePath | None = None) -> None:
        self.project, self.tools, self.store = project, tools, store
        self.spreading = {name for name, spec in project.labels.items() if spec["spreads"]}
        self.log: list[dict[str, Any]] = []                 # the access log of this run (C4)
        self.log_file = FilePath(log_file) if log_file else None
        self.at: tuple[str, str] | None = None             # the workflow and the state now being run, for a display
        self.saved: dict[str, Value] = {}
        self.reasons: dict[int, dict[str, Any]] = {}        # the message and detail of each error, by its place in the log; in memory only
        self.history: list[Value] = []                      # one entry for each attempt of a step call_one_of
        self.attempts: list[dict[str, Any]] = []            # the same attempts for the page and the log: no text a choice wrote, no value
        self.counts = {"refused": 0, "errors": 0, "invalid_choices": 0}
        self.events: list[dict[str, Any]] = []              # what the run did, in order: names, labels and verdicts, never a value
        self.observer: Callable[[dict[str, Any]], None] | None = None       # told of each event as it happens, for a display
        self.display: Callable[[dict[str, Any]], None] | None = None        # told what `_shown` permits of each value; never set unless ui.yaml has show_values
        self.id = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ-") + secrets.token_hex(2)    # on each line this run writes to the log file
        self.stop = False                                   # set by the caller: the run ends before its next step
        self._attempt: Attempt | None = None                # the attempt being made, if one is
        missing = sorted({f.tool for f in project.facts.values() if f.tool and f.tool not in tools})
        if missing:
            raise ValueError(f"no object was given for the tool(s) {', '.join(missing)}")

    # ---- one workflow ----------------------------------------------------------------------------------------------
    def run(self, name: str) -> Outcome:
        self.history, self.attempts, self.counts = [], [], dict.fromkeys(self.counts, 0)
        self._event("start", workflow=name)
        interrupted: BaseException | None = None

        def told(outcome: Outcome) -> dict[str, Any]:
            outcome.counts = dict(self.counts)
            return {"workflow": name, "ended": outcome.ended, "state": outcome.state, "counts": outcome.counts}
        try:
            outcome = self._run(name)
            self._write(told(outcome))
        except BaseException as unexpected:                  # a defect of the program, a log that cannot be written, or Ctrl-C
            interrupted = unexpected if isinstance(unexpected, KeyboardInterrupt) else None
            outcome = self._program_failed(name, unexpected)
            with contextlib.suppress(OSError):               # the outcome already says that the program failed
                self._write(told(outcome))
        self._event("end", **told(outcome))
        if interrupted:
            raise interrupted
        return outcome

    def _program_failed(self, name: str, unexpected: BaseException) -> Outcome:
        """The run ends here. The message has the error's Python type and source line, not its text, which can hold data."""
        last = traceback.extract_tb(unexpected.__traceback__)[-1]
        workflow, (_, state) = self.project.workflows[name], self.at or (name, self.project.workflows[name].start)
        message = f"the program failed: {type(unexpected).__name__} at {FilePath(last.filename).name}:{last.lineno}"
        value = error("program_failed", message, state=state, call="run", adds=[], arguments=[], spreading=self.spreading)
        self.counts["errors"] += 1
        self.reasons[len(self.log)] = {"message": message, "detail": None}
        with contextlib.suppress(OSError):
            self._record(workflow, state, "run", error_type="program_failed", noticed=True)
        self._notice("error", name, state, "run", f"{message}. The last call may have been made, with no line in the log.", {})
        return Outcome(name, "error", state, value, self.saved)

    def _run(self, name: str) -> Outcome:
        workflow: Workflow = self.project.workflows[name]
        saved: dict[str, Value] = {}
        self.saved = saved                                  # what the steps of this run saved so far, for a display
        state_name, entries, raised = workflow.start, 0, None
        while True:
            entries += 1
            if workflow.max_states is not None and entries > workflow.max_states:
                self._record(workflow, state_name, "too_many_states", error_type="too_many_states", error_labels=[])
                return Outcome(name, "too_many_states", state_name, None, saved)
            state = workflow.states[state_name]
            self.at = (name, state_name)
            self._event("state", workflow=name, state=state_name)
            try:
                for step in state.get("steps") or []:
                    if self.stop:
                        raise _Stopped
                    if "call_one_of" in step:
                        self._call_one_of(workflow, state_name, step, saved, raised)
                        continue
                    value = self._step(workflow, state_name, step, saved, raised)
                    if "save_as" in step:
                        self._save(saved, state_name, step["save_as"], value)
                if state.get("end"):
                    return Outcome(name, "end", state_name, None, saved)
                state_name, raised = self._next(workflow, state_name, state, saved, raised), None
            except _Stopped:
                self._record(workflow, state_name, "stopped")
                return Outcome(name, "stopped", state_name, None, saved)
            except _Raised as problem:
                target = None if self._ends(problem.error) else self._route(workflow, state_name, state)
                if target is None:
                    return Outcome(name, "error", state_name, problem.error, saved)
                state_name, raised = target, problem.error

    # ---- a step ----------------------------------------------------------------------------------------------------
    def _step(self, workflow: Workflow, state: str, step: dict[str, Any], saved: dict[str, Value],
              raised: Value | None) -> Value:
        call, given = step["call"], step.get("with") or {}
        try:
            arguments = {key: self._resolve(template, saved, raised) for key, template in given.items()}
        except Problem as problem:
            raise self._error(workflow, state, call, problem.type, str(problem), [], {}) from None
        if call not in self.project.declarations:
            return self._operation(workflow, state, call, arguments)
        return self._call(workflow, state, call, arguments)

    def _call(self, workflow: Workflow, state: str, call: str, arguments: dict[str, Value]) -> Value:
        """One call of a module, checked. The requests it makes to an LLM server are kept when the setup says so."""
        exchanges: list[dict[str, Any]] | None = [] if "log_requests" in self.project.engine_facts else None
        token = EXCHANGES.set(exchanges)
        try:
            return self._checked_call(workflow, state, call, arguments)
        finally:
            EXCHANGES.reset(token)
            number = len(self.log)                           # the call's own line
            for exchange in exchanges or []:
                self._keep_request(workflow, state, call, arguments, number, exchange)

    def _checked_call(self, workflow: Workflow, state: str, call: str, arguments: dict[str, Value]) -> Value:
        declaration, facts = self.project.declarations[call], self.project.facts[call]
        verdicts = check_call(self.project, call, arguments)
        refused = next((v for v in verdicts if v.exception is None), None)
        if refused is not None:                              # C2: refused before the module runs
            raise self._error(workflow, state, call, "refused", f"the call of {call} is forbidden by {refused.rule}{why_refused(refused)}",
                              facts.adds, arguments, verdicts)
        plain = {key: copy.deepcopy(value.data) for key, value in arguments.items()}
        self._event("calling", workflow=workflow.name, state=state, call=call)
        try:
            returned = (declaration.function(self.tools[facts.tool], **plain) if declaration.takes_ctx
                        else declaration.function(**plain))
            raw, requests = returned if isinstance(returned, tuple) and len(returned) == 2 else (returned, [])
            requests = list(requests)                        # an iterator is read once; apply_requests and the log both read it
            if too_deep(raw):
                raise Problem("not_a_value", f"more than {DEEPEST} lists and dictionaries are inside each other")
            fields = declaration.part_requests
            if fields and (not isinstance(raw, dict) or set(raw) - set(fields)):
                raise Problem("bad_request", f"the declaration of {call} states requests for the fields "
                                             f"{', '.join(fields)}; its result is a dictionary with no other field")
            value = result(raw, facts.adds, arguments.values(), self.spreading)                       # P1, P2
            value = apply_requests(value, requests, declaration.requests, declaration.part_requests)  # P4
        except ModuleError as raised_by_module:
            if not _usable(raised_by_module):
                raise self._error(workflow, state, call, "module_failed", f"{call} raised an error whose type does not match "
                                  f"{ERROR_TYPE.pattern}, whose message is not a text, or whose detail is not a value; "
                                  f"none of it is shown, because it may hold data", facts.adds, arguments, verdicts, made=True) from None
            raise self._error(workflow, state, call, raised_by_module.type, raised_by_module.message, facts.adds,
                              arguments, verdicts, raised_by_module.detail, written_by_module="message", made=True) from None
        except Problem as problem:                           # C3: the result is discarded, no label is changed
            kind = "refused" if problem.type == "bad_request" else problem.type
            raise self._error(workflow, state, call, kind, str(problem), facts.adds, arguments, verdicts, made=True) from None
        except KeyboardInterrupt:
            raise
        except BaseException as unexpected:                  # any other exception from the module, SystemExit and cancellation included
            raise self._error(workflow, state, call, "module_failed", f"{call} raised {type(unexpected).__name__}",
                              facts.adds, arguments, verdicts,
                              {"python": type(unexpected).__name__, "text": str(unexpected)}, written_by_module="detail", made=True) from None
        self._record(workflow, state, call, arguments=arguments, result=value, requests=requests, verdicts=verdicts)
        return value

    # ---- an agent state: a module chooses which module is called ---------------------------------------------------
    def _call_one_of(self, workflow: Workflow, state: str, step: dict[str, Any], saved: dict[str, Value], raised: Value | None) -> None:
        """One attempt. Its history entry never holds a result. It carries each propagating label of the choice, of the
        call's arguments, and of its result or error. Why an attempt failed is said in the words of wording.yaml, to
        the module that chooses (in the entry), to the page and to the log."""
        attempt = self._attempt = Attempt({"state": state})
        kind, refused, error_type = "", [], ""               # stays "" if the run stops or another exception escapes: then no entry is kept
        try:
            self._choose(workflow, state, step, saved, raised, attempt)
            kind = "done"
        except _Raised as problem:
            attempt.values.append(problem.error)
            error_type = problem.type
            if problem.step_error:
                kind = problem.type
            elif not attempt.called and problem.refused:     # a rule refused the choosing module's call, or a call of `decide`
                kind, refused, attempt.stopped = "choice_refused", problem.refused, problem.error.data["message"]
            elif not attempt.called:
                kind = "no_choice"
            elif problem.refused:                            # refused before the module ran (C2); a C3 refusal takes the branch below
                required, optional = left_to_choice(self.project.declarations[attempt.tool], step["call_one_of"][attempt.tool])
                always = required + tuple(step["call_one_of"][attempt.tool].get("with") or {})
                refused = problem.refused
                never = any(rule["id"] == v.rule and ways(self.project, rule, attempt.tool, always, optional) == []
                            for rule in self.project.rules for v in refused)
                kind = "not_permitted" if never else "refused"
            else:
                kind = "listed_error" if error_type in step["call_one_of"][attempt.tool].get("errors", []) else "error"
            raise
        finally:
            self._attempt = None
            if kind:
                self._keep_attempt(workflow, state, attempt, kind, refused, error_type)

    def _keep_attempt(self, workflow: Workflow, state: str, attempt: Attempt, kind: str, refused: list[Forbidden], error_type: str) -> None:
        wording = self.project.wording
        outcome = {"not_permitted": "refused", "listed_error": "error", "no_choice": "error", "choice_refused": "refused"}.get(kind, kind)
        attempt.entry["outcome"] = outcome
        kept: dict[str, Any] = {"workflow": workflow.name, "state": state, "attempt": len(self.history) + 1, "tool": attempt.tool or None,
                                "outcome": outcome, "offered": attempt.offered, "withheld": attempt.withheld,
                                # `kind`: from_saved, a saved value given by its name; from_choice, what the choice itself wrote; from_file, set by the workflow file
                                "sources": {a: {"from": attempt.source(wording, "page", a), "labels": sorted(attempt.arguments[a].carried()),
                                                "kind": attempt.sources.get(a, ("from_file", "", ""))[0]}
                                            for a in attempt.arguments}}
        if kind != "done":
            told = {reader: wording.notice(kind, reader, facts(wording, reader, attempt, refused, error_type)) for reader in ("chosen_by", "page", "log")}
            attempt.entry["notice"] = told["chosen_by"]
            kept |= {"page": told["page"], "log": told["log"]}
            self._notice("refused" if outcome == "refused" else "invalid_choice" if kind in CHOICE_ERRORS else "error",
                         workflow.name, state, attempt.tool, told["page"], kept["sources"])
        self.history.append(result(attempt.entry, (), attempt.values, self.spreading))
        self.attempts.append(kept)
        self._write({key: value for key, value in kept.items() if key not in ("page", "log")} | ({"notice": kept["log"]} if "log" in kept else {}))
        self._event("attempt", **kept)

    def _choose(self, workflow: Workflow, state: str, step: dict[str, Any], saved: dict[str, Value], raised: Value | None, attempt: Attempt) -> None:
        chooser, entries = step["chosen_by"], step["call_one_of"]
        adds = self.project.facts[chooser].adds

        def failed(kind: str, message: str, arguments: Mapping[str, Value], *why: tuple[str, dict[str, str]], labels: Any = adds) -> _Raised:
            attempt.why = list(why)
            return self._error(workflow, state, "call_one_of", kind, message, labels, arguments, step_error=True)

        # Which modules are offered: one whose values are all saved, and whose condition is true.
        fixed: dict[str, dict[str, Value]] = {}
        conditions: list[Value] = []
        for name, entry in entries.items():
            try:
                given = {key: self._resolve(template, saved, raised) for key, template in (entry.get("with") or {}).items()}
                condition = self._resolve(entry["offer_if"], saved, raised) if "offer_if" in entry else None
            except Problem:
                attempt.withheld[name] = "not_saved"
                continue
            if condition is not None:
                conditions.append(condition)
                self._decide(workflow, state, condition, f"the condition for offering {name}")
                if not isinstance(condition.data, bool):
                    attempt.tool = name
                    raise failed("bad_condition", f"`offer_if` of {name} is neither true nor false", {"offer_if": condition}, labels=())
                if not condition.data:
                    attempt.withheld[name] = "condition"
                    continue
            fixed[name] = given
        attempt.offered = list(fixed)
        attempt.values += conditions
        offers = result(tools_for(self.project, self.project.wording, {name: entries[name] for name in fixed}), (), conditions, self.spreading)
        self._event("offered", workflow=workflow.name, state=state, offered=attempt.offered, withheld=attempt.withheld)
        if not fixed:
            raise failed("nothing_offered", "no module of the step is offered", {"offer_if": Value.build(conditions)}, labels=())

        # What the choosing module is passed.
        there = [(path, level) for path, level in listed(workflow, step) if path[0] in saved and saved[path[0]].has_part(path[1:])]
        values = {show_path(path): saved[path[0]].get(path[1:]) for path, _ in there}
        try:
            told = self._resolve(step["history"], saved, raised) if isinstance(step["history"], str) else self._last(step["history"])
        except Problem as problem:
            raise self._error(workflow, state, "call_one_of", problem.type, str(problem), [], {}) from None
        passed = {"tools": offers, "saved": Value.build({show_path(path): values[show_path(path)] for path, level in there if level == "value"}),
                  "names": Value.of([show_path(path) for path, level in there if level == "name"]),
                  "labels": Value.of(labels_for(self.project.wording, values), spreading_of(values.values(), self.spreading)), "history": told}
        lengths = {name: len(json.dumps(value.data, ensure_ascii=False)) for name, value in passed.items()}
        if sum(lengths.values()) > step["max_chars"]:
            said = ", ".join(f"{name} {length}" for name, length in lengths.items())
            raise failed("too_long", f"{said} characters; the limit for all of them is {step['max_chars']}", passed,
                         ("too_long", {"lengths": said, "limit": str(step["max_chars"])}))

        # The choice, and whether it is one.
        turn = self._call(workflow, state, chooser, passed)
        attempt.values.append(turn)
        self._save(saved, state, step["save_as"], turn)
        self._decide(workflow, state, turn, "the choice")
        chosen = turn.data
        if not (isinstance(chosen, dict) and set(chosen) == {"name", "arguments"} and isinstance(chosen["name"], str) and isinstance(chosen["arguments"], dict)):
            raise failed("invalid_choice", "what was returned is not {name, arguments}", {"choice": turn})
        name, given = chosen["name"], chosen["arguments"]
        attempt.entry |= {"name": name, "arguments": copy.deepcopy(given)}
        if name not in fixed:
            raise failed("invalid_tool", "the choice names a module that is not offered", {"choice": turn})
        attempt.tool = name
        required, optional = left_to_choice(self.project.declarations[name], entries[name])
        why = [("missing", {"argument": argument}) for argument in required if argument not in given]
        why += [("unknown", {})] if set(given) - set(required + optional) else []
        for argument in (a for a in required + optional if a in given and not is_reference(given[a])):
            why += [("nested", {"argument": argument})] if holds_reference(given[argument]) else []
            why += [("empty_inside", {"argument": argument})] if holds_empty(given[argument]) else []
        if why:
            raise failed("invalid_arguments", f"the choice does not give the arguments of {name} in a form that can be used", {"choice": turn}, *why)

        # The call, checked as any call.
        arguments = dict(fixed[name])
        for argument, how in given.items():
            if not is_reference(how):
                arguments[argument] = turn.get(("arguments", argument))
                attempt.sources[argument] = ("from_choice", "", "")
                continue
            try:
                path = parse_path(how["saved"]) if isinstance(how["saved"], str) else ()
                within = next((listed_ for listed_, _ in there if path[:len(listed_)] == listed_), None)
                if within is None:                           # not saved, or a value that the step does not list
                    raise Problem("no_such_value", "")
                arguments[argument] = saved[path[0]].get(path[1:])
            except Problem:
                raise failed("no_such_value", f"the argument {argument} of {name} names a saved value that is not there or cannot be used",
                             {"choice": turn}, ("no_value", {"argument": argument})) from None
            attempt.sources[argument] = ("from_saved", show_path(within), show_path(path))
        if self.stop:                                        # stop was set while the choice was made: the chosen call is not started
            raise _Stopped
        attempt.arguments, attempt.called = arguments, True
        attempt.values += list(arguments.values())
        out = self._call(workflow, state, name, arguments)
        attempt.values.append(out)
        attempt.entry["saved_as"] = entries[name]["save_as"]
        self._save(saved, state, entries[name]["save_as"], out)

    def _last(self, count: int) -> Value:
        """The last attempts, whole, and how many earlier ones are left out."""
        calls = self.history[len(self.history) - count:] if 0 < count < len(self.history) else self.history if count else []
        return Value.build({"left_out": len(self.history) - len(calls), "calls": list(calls)})

    def _decide(self, workflow: Workflow, state: str, value: Value, what: str) -> None:
        """One call of `decide` with `value`, checked and recorded."""
        verdicts = self._check_decide(workflow, state, value, what)
        self._record(workflow, state, "decide", arguments={"value": value}, verdicts=verdicts)

    def _check_decide(self, workflow: Workflow, state: str, value: Value, what: str) -> list[Forbidden]:
        verdicts = check_call(self.project, "decide", {"value": value})
        refused = next((v for v in verdicts if v.exception is None), None)
        if refused is not None:
            raise self._error(workflow, state, "decide", "refused", f"{what} is forbidden by {refused.rule}{why_refused(refused)}", [],
                              {"value": value}, verdicts)
        return verdicts

    def _operation(self, workflow: Workflow, state: str, call: str, arguments: dict[str, Value]) -> Value:
        """The engine operations written as steps (2.12, P3). No rule selects them."""
        try:
            if call == "get":
                value = arguments["value"]
                out = value.get(parse_path(str(arguments["path"].data))) if "path" in arguments else value
            elif call == "pick":
                out = arguments["value"].pick(arguments["fields"].data)
            elif call == "equals":
                out = equals(arguments["a"], arguments["b"], self.spreading)
            elif call == "labels_of":
                out = arguments["value"].marks()
            elif call == "store.get":
                out = self.store.get(arguments["store"].data)
            elif call == "store.put":
                self.store.put(arguments["store"].data, arguments["value"])
                out = Value.of(None)
            elif call == "store.add":
                out = self.store.add(arguments["store"].data, arguments["items"])
            else:
                out = self.store.remove(arguments["store"].data, arguments["items"])
        except Problem as problem:
            raise self._error(workflow, state, call, problem.type, str(problem), [], arguments) from None
        self._record(workflow, state, call, arguments=arguments, result=out)
        return out

    # ---- a branch, an error route ----------------------------------------------------------------------------------
    def _next(self, workflow: Workflow, state_name: str, state: dict[str, Any], saved: dict[str, Value],
              raised: Value | None) -> str:
        following = state["next"]
        if isinstance(following, str):
            return following
        try:
            tested = self._resolve(following["switch"], saved, raised)
        except Problem as problem:
            raise self._error(workflow, state_name, "decide", problem.type, str(problem), [], {}) from None
        arguments = {"value": tested}
        verdicts = self._check_decide(workflow, state_name, tested, "the branch")
        for key, target in following["goto"].items():
            if type(key) is type(tested.data) and key == tested.data:
                self._record(workflow, state_name, "decide", arguments=arguments, verdicts=verdicts)
                return target
        if "else" in following:
            self._record(workflow, state_name, "decide", arguments=arguments, verdicts=verdicts)
            return following["else"]
        raise self._error(workflow, state_name, "decide", "no_match", "the value the branch tests is equal to no key "
                          "of `goto`, and the branch has no `else`", [], arguments, verdicts)

    def _route(self, workflow: Workflow, state_name: str, state: dict[str, Any]) -> str | None:
        """The state an error continues in, or None when the run ends. The state's own `on_error` is taken before the
        workflow's. An error raised in the state its route names ends the run. The file names the route, not an error
        or a value, so no rule is checked here. What that state does with the error is checked, call by call."""
        target = state.get("on_error") or workflow.on_error
        return None if target == state_name else target

    # ---- references, errors, the access log ------------------------------------------------------------------------
    def _resolve(self, template: Any, saved: dict[str, Value], raised: Value | None) -> Value:
        """An argument: a reference stands for the referenced value with its labels; what is written carries none."""
        def place(node: Any) -> Any:
            if isinstance(node, dict):
                return {key: place(inner) for key, inner in node.items()}
            if isinstance(node, list):
                return [place(inner) for inner in node]
            found = reference(node)
            if found is None:
                return copy.deepcopy(node) if isinstance(node, (dict, list)) else node
            root, path = found
            if root == "error":
                if raised is None:
                    raise Problem("no_such_value", "`{error}` is referenced in a state no error routed to")
                return raised.get(path)
            if root == "history":
                return Value.build(list(self.history)).get(path)
            if path[0] not in saved:
                raise Problem("no_such_value", f"{path[0]} is referenced before a step saved it")
            return saved[path[0]].get(path[1:])
        return Value.build(place(_plain(template)))

    def _error(self, workflow: Workflow, state: str, call: str, kind: str, message: str, adds: Any,
               arguments: Mapping[str, Value], verdicts: list[Forbidden] | None = None, detail: Any = None,
               written_by_module: str = "", made: bool = False, step_error: bool = False) -> "_Raised":
        """An error, recorded. `written_by_module`: "message" when a module wrote the message and the detail, "detail"
        when it wrote the detail only (the text of an error of the programming language), "" when the framework wrote
        both, which then name no value. What a module wrote is kept for display only through a call of the engine
        operation `log` (2.12), checked like any call. If that call is refused, the refusal (type `refused`) becomes
        the error, and the display has the module's error type and the rule, not what the module wrote.
        `made`: the module ran. `step_error`: an error of a step call_one_of itself (specification 2.12)."""
        refused = [v for v in verdicts or [] if v.exception is None] if not made else []
        self.counts["refused" if refused else "invalid_choices" if step_error and kind in CHOICE_ERRORS else "errors"] += 1
        value = error(kind, message, state=state, call=call, adds=adds, arguments=arguments.values(),
                      spreading=self.spreading, detail=detail)
        kept: dict[str, Any] = {"message": message, "detail": detail}
        refusal: Value | None = None
        if written_by_module:
            logged = check_call(self.project, "log", {"error": value})
            stopped = next((verdict for verdict in logged if verdict.exception is None), None)
            if stopped is not None:
                said = f"the call of log is forbidden by {stopped.rule}{why_refused(stopped)}"
                refusal = error("refused", said, state=state, call="log", adds=[], arguments=[value], spreading=self.spreading)
                kept = {"message": None if written_by_module == "message" else message, "detail": None,
                        "withheld": {"rule": stopped.rule, "why": why_refused(stopped)}}
                self.counts["refused"] += 1
                self._notice("refused", workflow.name, state, "log", said, {})
            self._record(workflow, state, "log", arguments={"error": value}, verdicts=logged,
                         error_type="refused" if refusal else None, error_labels=sorted(refusal.carried()) if refusal else None, noticed=True)
        self.reasons[len(self.log)] = kept                  # for a display; the access log has the type only. Set before `_record`, so the event's observer can read it
        self._record(workflow, state, call, arguments=arguments, verdicts=verdicts or [], error_type=kind,
                     error_labels=sorted(value.carried()), made=made, noticed=bool(refused) or self._attempt is not None)
        if refused and self._attempt is None:                # in an attempt, _keep_attempt gives the notice, in the words of wording.yaml
            self._notice("refused", workflow.name, state, call, message, {a: {"labels": sorted(v.carried())} for a, v in arguments.items()})
        return _Raised(value if refusal is None else refusal, kind, refused, step_error)

    def _ends(self, raised: Value) -> bool:
        """A refused call ends the run when system.yaml's `exit_run_on_refusal` says so (2.12): `always`, or a list
        that names the call (a module, `decide` or `log`). Any other error takes the error route."""
        exit_on = self.project.exit_run_on_refusal
        if raised.data.get("type") != "refused" or exit_on == "never":
            return False
        return exit_on == "always" or raised.data.get("call") in exit_on

    def _record(self, workflow: Workflow, state: str, call: str, *, arguments: Mapping[str, Value] | None = None,
                result: Value | None = None, requests: Any = (), verdicts: list[Forbidden] | None = None,
                error_type: str | None = None, error_labels: list[str] | None = None, made: bool = False, noticed: bool = False) -> None:
        """C4: names and labels, never a value. For a display only, of an error: `made`, whether the module ran, and
        `noticed`, whether a notice says it."""
        entry: dict[str, Any] = {"workflow": workflow.name, "state": state, "call": call,
                                 "arguments": {key: sorted(value.carried()) for key, value in (arguments or {}).items()}}
        if result is not None:
            entry["result"] = sorted(result.carried())
        if requests:
            entry["requests"] = [[show_path(parse_path(path)), label, wanted] for path, label, wanted in requests]
        if verdicts:
            entry["forbidden_by"] = [{"rule": v.rule, "permitted_by": v.exception} for v in verdicts]
        if error_type is not None:
            entry["error"] = {"type": error_type, "labels": error_labels or []}
        self.log.append(entry)
        self._write({"n": len(self.log), **entry})
        self._event("call", n=len(self.log), **entry, **({"made": made, "noticed": noticed} if error_type is not None else {}))
        if self.display is not None and arguments:
            # `paths`: for an argument a choice gave by reference, the path as written (`request.order_number`). A path's keys can be data of the
            # saved value it starts at, so the path is sent only when `_shown` permits that whole value, and never goes in an event or the log.
            given = self._attempt.sources if self._attempt is not None and self._attempt.tool == call else {}
            roots = {key: re.split(r"[.\[]", path, maxsplit=1)[0] for key, (which, _, path) in given.items() if which == "from_saved" and key in arguments}
            self.display({"n_event": len(self.events), "arguments": {key: self._shown(value) for key, value in arguments.items()},
                          "paths": {key: given[key][2][:SHOWN_CHARS] for key, root in roots.items() if root in self.saved and "text" in self._shown(self.saved[root])}})

    def _write(self, line: dict[str, Any]) -> None:
        """One line of the access log's file, with the run it is of."""
        if self.log_file is not None:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            with self.log_file.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"run": self.id, **line}, ensure_ascii=False) + "\n")

    def _event(self, kind: str, **told: Any) -> None:
        event = {"n_event": len(self.events) + 1, "event": kind, **told}
        self.events.append(event)
        if self.observer is not None:
            self.observer(event)

    def _notice(self, what: str, workflow: str, state: str, call: str, text: str, sources: Mapping[str, Any]) -> None:
        """Something the page displays: `refused`, `error` or `invalid_choice`, and why, with no value."""
        self._event("notice", what=what, workflow=workflow, state=state, call=call, text=text, sources=sources)

    def _save(self, saved: dict[str, Value], state: str, name: str, value: Value) -> None:
        saved[name] = value
        self._event("saved", state=state, name=name, labels=sorted(value.carried()))
        if self.display is not None:
            self.display({"n_event": len(self.events), "saved": name, **self._shown(value)})

    def _shown(self, value: Value, whole: bool = False) -> dict[str, Any]:
        """What a display may show of a value, checked as a call of the engine operation `log` (2.12). If permitted:
        the value's text, cut at SHOWN_CHARS unless `whole`. If forbidden: the rule, and no text. The check is not
        counted or recorded, because the events, the attempts and the access log hold no value."""
        if "log" not in self.project.engine_facts:
            return {"redacted": "the setup has no line `log`"}
        stopped = next((verdict for verdict in check_call(self.project, "log", {"value": value}) if verdict.exception is None), None)
        if stopped is not None:
            return {"redacted": stopped.rule}
        text = json.dumps(value.data, ensure_ascii=False, default=str)
        return {"text": text, "cut": False} if whole else {"text": text[:SHOWN_CHARS], "cut": len(text) > SHOWN_CHARS}

    def _keep_request(self, workflow: Workflow, state: str, call: str, arguments: Mapping[str, Value], number: int, exchange: dict[str, Any]) -> None:
        """The engine operation `log_requests` (2.12): one request to an LLM server, as it was sent, and its reply, in
        one file of `llm_requests`. The file holds values, so writing it is a call the rules check. If the call is
        refused or the file is not written, the page and the log say so, and the run continues. If kept, a display is
        told the request and the reply, whole, each as `_shown` permits. `request_of` is the line of the call that made
        the request."""
        attempt = len(self.history) + 1 if self._attempt is not None else None
        spread = spreading_of(arguments.values(), self.spreading)
        checked = {"request": Value.of(exchange["request"], spread), "reply": Value.of(exchange["reply"], spread | set(self.project.facts[call].adds))}
        verdicts = check_call(self.project, "log_requests", checked)
        refused = next((v for v in verdicts if v.exception is None), None)
        problem = f"the call of log_requests is forbidden by {refused.rule}{why_refused(refused)}" if refused else ""
        if not refused:
            try:
                if self.log_file is None:
                    raise OSError("there is no state folder")
                folder = self.log_file.parent / "llm_requests"
                with _REQUEST_FILES:
                    folder.mkdir(parents=True, exist_ok=True)
                    last = max((int(found.group(1)) for found in (re.match(r"(\d+)-", f.name) for f in folder.iterdir()) if found), default=0)
                    file = folder / re.sub(r"[^\w.-]", "_", f"{last + 1:04d}-{workflow.name}-{state}.json")
                    file.write_text(json.dumps({"run": self.id, "call": call, "n": number, "attempt": attempt, **exchange},
                                               indent=2, ensure_ascii=False), encoding="utf-8", errors="backslashreplace")   # a lone surrogate as \udXXXX, as JSON writes it
            except OSError as unwritten:
                problem = f"a request to the LLM server was not written: {type(unwritten).__name__}"
        kind = "refused" if refused else "not_written" if problem else None
        if problem:
            self.reasons[len(self.log)] = {"message": problem, "detail": None}
        self._record(workflow, state, "log_requests", arguments=checked, verdicts=verdicts, error_type=kind, noticed=True)
        if problem:
            self.counts["refused" if refused else "errors"] += 1
            self._notice("refused" if refused else "error", workflow.name, state, "log_requests", problem, {})
        elif self.display is not None:
            self.display({"n_event": len(self.events), "request_of": number, "model": exchange["model"], "ms": exchange["ms"],
                          "request": self._shown(checked["request"], whole=True), "reply": self._shown(checked["reply"], whole=True)})


def _usable(raised: ModuleError) -> bool:
    """Whether the parts of an error that a module raised are what they must be (2.3)."""
    try:
        return (isinstance(raised.type, str) and ERROR_TYPE.fullmatch(raised.type) is not None and isinstance(raised.message, str)
                and not too_deep(raised.detail) and list(scalar_paths(raised.detail)) is not None)
    except Problem:
        return False


class _Stopped(Exception):
    """The run was told to stop (`Run.stop`): it ends before its next call."""


class _Raised(Exception):
    """An error on its way to the error route. `type` is the type of the error itself, also when `error` is the refusal
    of the call of `log`. `refused` has the verdicts that refused the call before it was made."""
    def __init__(self, error: Value, type: str = "", refused: list[Forbidden] | None = None, step_error: bool = False) -> None:
        super().__init__(error.data.get("type"))
        self.error, self.type, self.refused, self.step_error = error, type, refused or [], step_error


def _plain(node: Any) -> Any:
    """The loader's dictionaries and lists as plain ones, so a value written in a workflow is ordinary data."""
    if isinstance(node, dict):
        return {key: _plain(inner) for key, inner in node.items()}
    if isinstance(node, list):
        return [_plain(inner) for inner in node]
    return node
