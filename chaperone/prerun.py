"""The pre-run check and its acceptance (specification, section 9).

The call check of section 4 is evaluated before a run, over the workflow files, under one setup. Labels are
propagated by P1 to P6 through every state of every workflow until none is added: what is known of each saved name
and of each stored name only accumulates. A declared request is assumed applied, to the whole result or to the field
its declaration names. The result is the calls that would be refused, each with a route to it; for each call that is
not refused only because a request is assumed applied, the modules whose requests it depends on; and the references
to a name that some route does not save first.

What is known of a part before a run is two sets of labels: those it carries on every run (`must`) and those it may
carry (`may`). A rule forbids a call if a part may carry its label; an exception permits it only if every such part
must carry the exception's label. So the check answers "can this happen", and over-reports where it cannot tell.

An agent state (a step `call_one_of`) is taken to choose any module it lists, whatever its condition, and to give each
argument that the file does not set as text the choosing module wrote, or as any part of any saved value it lists. A
call that a run permits only when the labels are there is reported apart, with the values that can carry them.

The user accepts a result by recording it; a result that lists a refused call cannot be accepted, and a run starts
only if the current result equals an accepted one.
"""

from __future__ import annotations

import hashlib
import os
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path as FilePath
from typing import Any, Mapping

from .choice import Way, one_of_each, together, ways
from .engine import Run, covering
from chaperone.errors import ConfigError, ConfigIssue
from chaperone.yaml_lines import load_yaml

from .load import Project, selects
from .store import Store
from .values import Problem, parse_path
from .workflow import Workflow, left_to_choice, listed, reference, references, saves, successors

Kind = tuple[frozenset, frozenset]                           # (must, may): what is known of one scalar part
Known = dict[Any, frozenset]                                 # a top field, or None for any other part -> its kinds
PLAIN: Kind = (frozenset(), frozenset())                     # a part written in a file: it carries no label


class NotAccepted(Exception):
    """A run was asked for and the current result of the pre-run check is not an accepted one."""


@dataclass(frozen=True)
class Call:
    workflow: str
    state: str
    call: str                                                # a module, `decide`, `log` or `log_requests`

    def __str__(self) -> str:
        return f"{self.workflow}.{self.state}: {self.call}"


@dataclass
class Result:
    project: str
    setup: str
    checked: int = 0                                         # calls checked: of modules, `decide`, `log` and `log_requests`
    refused: list[dict[str, Any]] = field(default_factory=list)      # {call, rule, label, route}
    permits: dict[str, list[str]] = field(default_factory=dict)      # exception -> the calls it permits
    depends: dict[str, list[str]] = field(default_factory=dict)      # call -> modules whose requests it depends on
    unsaved: list[dict[str, str]] = field(default_factory=list)      # {call, name}
    facts: dict[str, Any] = field(default_factory=dict)
    unmatched: list[str] = field(default_factory=list)              # setup lines with `*` that match no module: a warning,
                                                                    # not in the fingerprint (they change no call)
    rules: list[dict[str, Any]] = field(default_factory=list)       # each rule as written: {id, never}
    exceptions: list[dict[str, Any]] = field(default_factory=list)  # each exception as written: {id, rule, except}
    with_labels: list[dict[str, Any]] = field(default_factory=list) # {call, rule, exceptions: {id: {argument: [values]}}, without: [arguments]}
    agents: list[dict[str, Any]] = field(default_factory=list)      # {state, chosen_by, passed, by_name, history, labels}: what each agent state passes on
    unused: dict[str, list[str]] = field(default_factory=dict)      # an exception whose deletion changes nothing -> those that permit its
                                                                    # calls already, none when its rule forbids none of them (not in the fingerprint)
    rests: dict[str, dict[str, list[str]]] = field(default_factory=dict)   # rule -> call -> the modules of `depends`, by the
                                                                    # rule that would refuse the call (not in the fingerprint: `depends` is)

    @property
    def idle(self) -> list[str]:
        """The exceptions that the check finds no call to need. One that permits a call only when the labels are there is needed."""
        needed = {exception for entry in self.with_labels for exception in entry["exceptions"]}
        return [name for name, calls in self.permits.items() if not calls and name not in needed]

    def fingerprint(self) -> str:
        """A hash, equal for two results that say the same; an acceptance records it. The rules and the exceptions as
        written are in it: the user accepts them as displayed, so a changed one must be accepted again even when it
        permits the same calls. A comment, or the order of keys, changes nothing."""
        said = {"project": self.project, "setup": self.setup, "refused": self.refused, "permits": self.permits,
                "depends": self.depends, "unsaved": self.unsaved, "facts": self.facts, "rules": self.rules,
                "exceptions": self.exceptions}
        said |= {name: value for name, value in (("with_labels", self.with_labels), ("agents", self.agents)) if value}   # left out when empty: a project with no agent state has the fingerprint it has without these keys
        return hashlib.sha256(json.dumps(said, sort_keys=True).encode("utf-8")).hexdigest()


# ---- what is known of a value before a run ---------------------------------------------------------------------------

def _all(known: Known) -> frozenset:
    out: set[Kind] = set()
    for kinds in known.values():
        out |= kinds
    return frozenset(out)


def _join(a: Known, b: Known) -> Known:
    return {key: a.get(key, frozenset()) | b.get(key, frozenset()) for key in set(a) | set(b)}


def _part(known: Known, path: tuple[Any, ...]) -> Known:
    """What is known of the part at `path`: of its top field if the value is known by field, else of any part."""
    if not path:
        return known
    by_field = any(key is not None for key in known)
    if isinstance(path[0], str) and by_field:
        return {None: known.get(path[0], frozenset()) | known.get(None, frozenset())}
    return {None: _all(known)}


class _Check:
    def __init__(self, project: Project, without: str | None = None) -> None:
        """`without`: a module whose declared requests are not assumed applied (to find what depends on them)."""
        self.project, self.without = project, without
        self.spreading = {name for name, spec in project.labels.items() if spec["spreads"]}
        self.saved: dict[str, dict[str, Known]] = {name: {} for name in project.workflows}
        self.errors: dict[tuple[str, str], Known] = {}      # (workflow, a state an error can route to) -> the errors
        self.history: dict[str, Known] = {name: {} for name in project.workflows}        # the history of each workflow's attempts
        self.stores: dict[str, Known] = {name: self._written(first) for name, first in project.stores.items()}
        self.verdicts: dict[Call, list[tuple[str, tuple[str, ...] | None, str, Any]]] = {}     # call -> (rule, exceptions, label, with which labels)
        self.agents: dict[tuple[str, str], dict[str, Any]] = {}
        self.changed = True
        while self.changed:
            self.changed = False
            self.verdicts = {}                               # of this pass: what is known only grows, so the last pass is final
            for workflow in project.workflows.values():
                for state_name, state in workflow.states.items():
                    self._state(workflow, state_name, state)

    # ---- one state -------------------------------------------------------------------------------------------------
    def _state(self, workflow: Workflow, state_name: str, state: dict[str, Any]) -> None:
        for step in state.get("steps") or []:
            if "call_one_of" in step:
                self._agent(workflow, state_name, state, step)
                continue
            call, given = step["call"], step.get("with") or {}
            arguments = {key: self._argument(workflow, state_name, template) for key, template in given.items()}
            if call in self.project.declarations:
                self._check(Call(workflow.name, state_name, call), call, arguments)
                raised, out = self._module(workflow, state_name, call, arguments)
                if references(given):                       # a reference that cannot be resolved: an error with no label
                    raised |= {PLAIN}
            else:
                out, raised = self._operation(call, given, arguments), frozenset({(frozenset(), self._may_spread(arguments.values()))})
            self._error(workflow, state, raised)
            if "save_as" in step:
                self._grow(self.saved[workflow.name], step["save_as"], out)
        following = state.get("next")
        if isinstance(following, dict):
            tested = {"value": self._argument(workflow, state_name, following["switch"])}
            self._check(Call(workflow.name, state_name, "decide"), "decide", tested)
            self._error(workflow, state, frozenset({(frozenset(), self._may_spread(tested.values()))}))

    def _module(self, workflow: Workflow, state_name: str, call: str, arguments: Mapping[str, Known]) -> tuple[frozenset, Known]:
        """What is known of the errors a module can raise, and of its result. Checks the calls of `log`, which keeps
        what the module writes in an error, and of `log_requests`: no check reads a tool's client, so any module that
        uses a tool is taken to make a request to an LLM server. Where `log` can be refused, the refusal is also an
        error, which may carry only the propagating labels of the module's error."""
        facts, declaration = self.project.facts[call], self.project.declarations[call]
        may = self._may_spread(arguments.values())
        base: Kind = (frozenset(facts.adds), frozenset(facts.adds) | may)
        logged = self._check(Call(workflow.name, state_name, "log"), "log", {"error": {None: frozenset({base})}})
        raised = frozenset({base}) if logged else frozenset({base, (frozenset(), base[1] & self.spreading)})
        if "log_requests" in self.project.engine_facts and facts.tool:
            self._check(Call(workflow.name, state_name, "log_requests"), "log_requests",
                        {"request": {None: frozenset({(frozenset(), may)})}, "reply": {None: frozenset({base})}})
        applied = call != self.without

        def after(kind: Kind, requests: Mapping[str, bool]) -> Kind:
            must, can = set(kind[0]), set(kind[1])
            for label, wanted in requests.items() if applied else ():
                (must.add(label), can.add(label)) if wanted else (must.discard(label), can.discard(label))
            return frozenset(must), frozenset(can)
        whole = after(base, declaration.requests)
        return raised, ({part: frozenset({after(whole, changes)}) for part, changes in declaration.part_requests.items()}
                      if declaration.part_requests else {None: frozenset({whole})})

    def _agent(self, workflow: Workflow, state_name: str, state: dict[str, Any], step: dict[str, Any]) -> None:
        """A step `call_one_of`. Every module it lists is taken to be offered and chosen. Each argument that the file
        does not set may be what the choosing module wrote, or any part of any value that `vars` lists."""
        chooser, kept = step["chosen_by"], self.saved[workflow.name]
        decide = Call(workflow.name, state_name, "decide")
        conditions = [self._argument(workflow, state_name, entry["offer_if"]) for entry in step["call_one_of"].values() if "offer_if" in entry]
        for condition in conditions:
            self._check(decide, "decide", {"value": condition})
        told: set[str] = set(self._may_spread(conditions))   # every propagating label that a history entry may carry
        self._error(workflow, state, frozenset({(frozenset(), frozenset(told))}))

        # What the choosing module is passed, and what it returns.
        lines = [(path, level, _part(kept.get(path[0], {}), path[1:])) for path, level in listed(workflow, step)]
        history = (self._argument(workflow, state_name, step["history"]) if isinstance(step["history"], str)
                   else _join(self.history[workflow.name], {None: frozenset({PLAIN})}) if step["history"] else {None: frozenset({PLAIN})})
        passed: dict[str, Known] = {
            "tools": {None: frozenset({(frozenset(), self._may_spread(conditions))})},
            "saved": {None: frozenset(kind for _, level, known in lines if level == "value" for kind in _all(known))},
            "names": {None: frozenset({PLAIN})},
            "labels": {None: frozenset({(frozenset(), self._may_spread([known for _, _, known in lines]))})},
            "history": history}
        self._check(Call(workflow.name, state_name, chooser), chooser, passed)
        raised, choice = self._module(workflow, state_name, chooser, passed)
        self._error(workflow, state, raised)
        self._grow(kept, step["save_as"], choice)
        self._check(decide, "decide", {"value": choice})
        adds, spread = frozenset(self.project.facts[chooser].adds), self._may_spread([choice])
        self._error(workflow, state, frozenset({(frozenset(), spread), (adds, adds | spread)}))     # `decide` refused; a choice that is not valid
        told |= self._may_spread([choice, {None: raised}])

        # Each call it can choose. `pool`: every value an argument can be, under a name for the report.
        pool: dict[str, frozenset] = {f"text written by {chooser}": _all(_part(choice, ("arguments",)))}
        for path, _, known in lines:
            name = ".".join(str(part) for part in path)
            for part, kinds in known.items():
                if kinds:
                    pool[name if part is None else f"{name}.{part}"] = kinds
        self.agents[(workflow.name, state_name)] = {
            "state": f"{workflow.name}.{state_name}", "chosen_by": chooser, "history": step["history"],
            "passed": [".".join(map(str, path)) for path, level, _ in lines if level == "value"],
            "by_name": [".".join(map(str, path)) for path, level, _ in lines if level == "name"],
            "labels": sorted(label for label in {label for _, may in _all(choice) for label in may})}
        any_value: Known = {None: frozenset(kind for kinds in pool.values() for kind in kinds)}
        for name, entry in step["call_one_of"].items():
            fixed = {argument: self._argument(workflow, state_name, template) for argument, template in (entry.get("with") or {}).items()}
            required, optional = left_to_choice(self.project.declarations[name], entry)
            arguments = {**fixed, **{argument: any_value for argument in required + optional}}
            self._check(Call(workflow.name, state_name, name), name, arguments, _Choice(fixed, required, optional, pool))
            raised, out = self._module(workflow, state_name, name, arguments)
            self._error(workflow, state, raised)
            self._grow(kept, entry["save_as"], out)
            told |= self._may_spread([*arguments.values(), out, {None: raised}])
        self._grow(self.history, workflow.name, {None: frozenset({(frozenset(), frozenset(told))})})

    def _operation(self, call: str, given: Mapping[str, Any], arguments: Mapping[str, Known]) -> Known:
        """P3 and P5, on what is known."""
        if call == "get":
            path = given.get("path")
            return _part(arguments["value"], reference_path(path)) if path is not None else arguments["value"]
        if call == "pick":
            return {name: _part(arguments["value"], (name,))[None] for name in given["fields"]}
        if call == "equals":
            return {None: frozenset({(frozenset(), self._may_spread(arguments.values()))})}
        if call == "labels_of":
            return {None: frozenset({PLAIN})}
        store = given["store"]
        kept = self.stores[store]
        if call == "store.get":
            return kept
        if call == "store.put":
            self._grow(self.stores, store, {None: _all(arguments["value"])})
            return {None: frozenset({PLAIN})}
        items = {None: _all(arguments["items"])}
        if call == "store.add":
            self._grow(self.stores, store, items)
            return {"added": items[None], "present": _all(self.stores[store])}
        return {"removed": _all(kept), "absent": items[None]}

    # ---- the check of one call --------------------------------------------------------------------------------------
    def _check(self, where: Call, name: str, arguments: Mapping[str, Known], choice: "_Choice | None" = None) -> bool:
        """The verdict of each rule that forbids the call, and whether all of them permit it on every run. `choice`: an
        agent state makes the call, and `arguments` has each argument it can pass. A call that no exception permits on
        every run, and that an exception could permit when the labels are there, is kept with those labels (`_labels`).
        Any other is a possible violation."""
        kinds = [(argument, kind) for argument, known in arguments.items() for kind in _all(known)]
        maybe = set(choice.optional) if choice else set()    # arguments that a call may leave out
        found: list[tuple[str, tuple[str, ...] | None, str, Any]] = []
        for rule in self.project.rules:
            never = rule["never"]
            if not selects(self.project, never["call"], name):
                continue
            forbidding, label = [kind for _, kind in kinds], ""
            if "carrying" in never:
                (label, wanted), = never["carrying"].items()
                forbidding = [kind for _, kind in kinds if (label in kind[1] if wanted else label not in kind[0])]
                if not forbidding:
                    continue
            always = lambda kind, needed, value: needed in kind[0] if value else needed not in kind[1]   # on every run

            def holds(argument: str, needed: str, value: bool) -> bool:
                kinds = _all(arguments[argument]) if argument in arguments and argument not in maybe else frozenset()   # none: not passed, may be left out, or written empty
                return bool(kinds) and all(always(kind, needed, value) for kind in kinds)
            permit = covering(self.project, rule, name, forbidding, always, holds, set(arguments))[0] or None
            found.append((rule["id"], permit, label, None))
        open_ = {rule for rule, permit, _, _ in found if permit is None}
        if open_ and choice and choice.gives:
            always = set(choice.required) | set(choice.fixed)
            empty = {argument for argument, known in choice.fixed.items() if not _all(known)}     # satisfies no exception (C2)
            by_rule = {rule["id"]: [way for way in ways(self.project, rule, name, always, choice.optional) or []
                                    if not empty & {argument for argument, _ in way.need}]
                       for rule in self.project.rules if rule["id"] in open_}
            alone = {rule: some for rule, some in by_rule.items() if self._labels(rule, name, choice, {rule: some})}
            found = [(rule, permit, label, self._labels(rule, name, choice, alone) if rule in alone else None) for rule, permit, label, _ in found]
        kept = self.verdicts.setdefault(where, [])           # two steps of one state may call one module: every verdict is kept
        kept += [verdict for verdict in found if verdict not in kept]
        return not open_

    def _labels(self, rule: str, name: str, choice: "_Choice", by_rule: Mapping[str, list[Way]]) -> dict[str, Any] | None:
        """Which exceptions to `rule` could permit the call, each with the values that can carry the labels it asks of
        each argument; and the optional arguments that no exception to it names. An exception is here, and a value of
        one of its arguments, only when one and the same call uses them, is forbidden by `rule`, and satisfies each
        rule of `by_rule`, which has the ways of each. `by_rule` leaves out a rule that no exception could permit for
        this call: that rule is a possible violation by itself and does not constrain the others. None when there is
        no such exception; the rule's own condition alone does not count."""
        always, optional = set(choice.required) | set(choice.fixed), set(choice.optional)
        found = {one["id"]: one for one in self.project.rules}[rule]
        read = tuple(found["never"].get("carrying", {}).items())     # what some part carries when the rule forbids the call
        others = [some for other, some in by_rule.items() if other != rule]

        def possible(way: Way, given: Mapping[str, str], argument: str | None, carrying: Any) -> bool:
            """Whether one call is permitted, in this way, with the values `given`, and with a part of `argument` that
            carries `carrying`."""
            return together([[way], *others], always, optional, lambda a, alternatives: choice.fits(
                a, alternatives, given.get(a), [(carrying,)] if a == argument else None), {argument} - {None})
        out: dict[str, dict[str, list[str]]] = {}
        named = {argument for way in by_rule[rule] for argument in way.names or ()}
        for way in by_rule[rule]:
            if way.exception:
                needed = [argument for argument, _ in way.need]
                some = [(argument, read) for argument in sorted(way.names or ())] if read else [(None, ())]
                fits = lambda given: any(possible(way, given, argument, carrying) for argument, carrying in some)
                if fits({}):
                    out[way.exception] = {argument: [value for value in choice.values(argument) if fits({argument: value})] for argument in needed}
                continue
            for exception in self.project.exceptions:        # one with `carrying` covers the parts that carry its label
                allowed = exception["except"]
                if exception["rule"] == rule and "carrying" in allowed and selects(self.project, allowed["call"], name):
                    covers = read + tuple(allowed["carrying"].items())
                    values = sorted({value for argument in always | optional for value in choice.values(argument)
                                     if possible(way, {argument: value}, argument, covers)})
                    if values:
                        out[exception["id"]] = {"": values}
        return {"exceptions": out, "without": [] if read else sorted(optional - named)} if out else None

    def _error(self, workflow: Workflow, state: dict[str, Any], raised: frozenset) -> None:
        """P6: an error of a call is a value; the state it continues in may reference it as `{error}`. That state
        (2.12, as `Run._route` reads it) is the one the state's own `on_error` names, else the workflow's."""
        self._grow(self.errors, (workflow.name, state.get("on_error") or workflow.on_error), {None: raised})

    # ---- arguments -------------------------------------------------------------------------------------------------
    def _argument(self, workflow: Workflow, state_name: str, template: Any) -> Known:
        """What is known of an argument: a reference stands for the referenced value; what is written carries none."""
        if isinstance(template, dict):
            return {key: _all(self._argument(workflow, state_name, inner)) for key, inner in template.items()}
        if isinstance(template, list):
            out: set[Kind] = set()
            for inner in template:
                out |= _all(self._argument(workflow, state_name, inner))
            return {None: frozenset(out)}
        found = reference(template)
        if found is None:
            return {None: frozenset({PLAIN})}
        root, path = found
        if root == "history":
            return _part(self.history[workflow.name], path)
        if root == "error":
            return _part(self.errors.get((workflow.name, state_name), {}), path)    # `{error}` is read in the state routed to
        return _part(self.saved[workflow.name].get(path[0], {}), path[1:])

    @staticmethod
    def _written(value: Any) -> Known:
        has_scalar = value is None or isinstance(value, (str, int, float, bool)) or bool(value)
        return {None: frozenset({PLAIN})} if has_scalar else {}

    def _may_spread(self, arguments: Any) -> frozenset:
        out: set[str] = set()
        for known in arguments:
            for _, may in _all(known):
                out |= may
        return frozenset(out & self.spreading)

    def _grow(self, into: dict[Any, Known], key: Any, more: Known) -> None:
        joined = _join(into.get(key, {}), more)
        if joined != into.get(key, {}):
            into[key] = joined
            self.changed = True


def _can(kind: Kind, labels: Mapping[str, bool]) -> bool:
    """Whether a part of this kind can carry exactly these labels together, on some run."""
    return all(label in kind[1] if wanted else label not in kind[0] for label, wanted in labels.items())


SET_BY_FILE = "set by the workflow file"


@dataclass
class _Choice:
    """How an agent state gives the arguments of one module: those the file sets, those the choice gives, and every
    value the choice can give."""
    fixed: dict[str, Known]
    required: tuple[str, ...]
    optional: tuple[str, ...]
    pool: dict[str, frozenset]

    @property
    def gives(self) -> bool:
        return bool(self.required or self.optional)

    def values(self, argument: str) -> list[str]:
        """The names of the values the argument can be."""
        return [SET_BY_FILE] if argument in self.fixed else sorted(self.pool)

    def fits(self, argument: str, alternatives: list[Any], value: str | None = None, some: list[Any] | None = None) -> bool:
        """Whether the argument can have a value whose every part satisfies one of each of `alternatives`
        (chaperone.choice). An argument the file sets is one value, with parts of every kind known of it; for an
        argument the choice gives, any single part can be chosen. `value`: the name of the one value to test. `some`:
        alternatives that some part must also satisfy."""
        can = lambda kind, wanted: one_of_each(wanted, lambda labels: _can(kind, labels))
        if argument in self.fixed:
            kinds = _all(self.fixed[argument])
            return all(can(kind, alternatives) for kind in kinds) and (some is None or any(can(kind, alternatives + some) for kind in kinds))
        return any(can(kind, alternatives + (some or [])) for name, kinds in self.pool.items() if value in (None, name) for kind in kinds)


def reference_path(written: Any) -> tuple[Any, ...]:
    return parse_path(str(written))


# ---- routes, and names a route may not have saved --------------------------------------------------------------------

def _edges(workflow: Workflow, state_name: str) -> list[str]:
    state = workflow.states[state_name]
    raises = bool(state.get("steps")) or isinstance(state.get("next"), dict)
    shared = [workflow.on_error] if workflow.on_error and raises and not state.get("on_error") else []
    return [n for n in successors(state) + shared if n != state_name or n in successors({"next": state.get("next")})]


def route_to(workflow: Workflow, target: str) -> list[str] | None:
    """A shortest sequence of states from `start` to `target`; None when no route reaches it."""
    routes, queue = {workflow.start: [workflow.start]}, [workflow.start]
    while queue:
        here = queue.pop(0)
        if here == target:
            return routes[here]
        for following in _edges(workflow, here):
            if following not in routes:
                routes[following] = routes[here] + [following]
                queue.append(following)
    return None


def _unsaved(workflow: Workflow) -> list[dict[str, str]]:
    """References to a name that some route does not save before the reference. For each state, the names saved on
    every route into it; an error may leave a state before any of its steps has saved."""
    every = {name for state in workflow.states.values() for step in state.get("steps") or [] for name in saves(step)}
    entering: dict[str, set[str]] = {name: set(every) for name in workflow.states}
    entering[workflow.start] = set()
    changed = True
    while changed:
        changed = False
        for name, state in workflow.states.items():
            leaving = entering[name] | {s["save_as"] for s in state.get("steps") or [] if "save_as" in s}
            raises = bool(state.get("steps")) or isinstance(state.get("next"), dict)
            on_error = state.get("on_error") or workflow.on_error
            for following in _edges(workflow, name):
                arriving = entering[name] if raises and following == on_error != name else leaving     # both `next` and an error may lead there
                if not entering[following] <= arriving and following != workflow.start:
                    entering[following] &= arriving
                    changed = True
    out = []
    for name, state in workflow.states.items():
        if route_to(workflow, name) is None:
            continue
        have = set(entering[name])
        # An agent state saves its choice on every route, and the result of one module only. A listed module is not
        # offered until every value that its `with` and `offer_if` name is saved, so those references are not listed.
        templates = [(s["chosen_by"], s["history"], s["save_as"]) if "call_one_of" in s else (s["call"], s.get("with") or {}, s.get("save_as"))
                     for s in state.get("steps") or []]
        if isinstance(state.get("next"), dict):
            templates.append(("decide", state["next"]["switch"], None))
        for call, template, saved_as in templates:
            for root, path in references(template):
                if root == "vars" and path[0] not in have:
                    out.append({"call": str(Call(workflow.name, name, call)), "name": str(path[0])})
            if saved_as:
                have.add(saved_as)
    return out


# ---- the result, its acceptance, a run --------------------------------------------------------------------------------

def check(project: Project) -> Result:
    full = _Check(project)
    result = Result(project=project.folder.name, setup=project.setup, checked=len(full.verdicts),
                    permits={exception["id"]: [] for exception in project.exceptions},
                    unmatched=list(project.unmatched_patterns),
                    rules=[{"id": r["id"], "never": r["never"]} for r in project.rules],
                    exceptions=[{"id": e["id"], "rule": e["rule"], "except": e["except"]} for e in project.exceptions],
                    agents=[full.agents[where] for where in sorted(full.agents)],
                    facts={name: {"tool": f.tool, "values": dict(sorted(f.values.items())), "adds": sorted(f.adds)}
                           for name, f in sorted(project.facts.items())})
    for where, found in sorted(full.verdicts.items(), key=lambda item: str(item[0])):
        for rule, permit, label, labels in found:
            if permit is not None:
                for exception in permit:                     # each exception that covers a part of the call is needed by it
                    if str(where) not in result.permits[exception]:
                        result.permits[exception].append(str(where))
            elif labels:                                     # each verdict apart: another step of this state may still be refused
                result.with_labels.append({"call": str(where), "rule": rule, **labels})
            else:
                route = route_to(project.workflows[where.workflow], where.state)
                result.refused.append({"call": str(where), "rule": rule, "label": label, "route": route})
    for exception in (e for e in project.exceptions if e["id"] in result.idle):
        hit = [permit for where, found in full.verdicts.items() if selects(project, exception["except"]["call"], where.call)
               for rule, permit, _, _ in found if rule == exception["rule"]]
        if all(permit is not None for permit in hit):        # otherwise it could be what permits one: the check cannot tell
            result.unused[exception["id"]] = sorted({name for permit in hit for name in permit})
    refused_now, labelled_now = ({(r["call"], r["rule"]) for r in some} for some in (result.refused, result.with_labels))
    requesting = [name for name, d in project.declarations.items() if d.requests or d.part_requests]
    for module in sorted(requesting):                        # what would be refused if this module's requests were not applied
        strict = _Check(project, without=module)
        for where, found in strict.verdicts.items():
            would = [rule for rule, permit, _, labels in found
                     if permit is None and (str(where), rule) not in refused_now and not (labels and (str(where), rule) in labelled_now)]
            if would:
                result.depends.setdefault(str(where), []).append(module)
            for rule in would:
                result.rests.setdefault(rule, {}).setdefault(str(where), []).append(module)
    result.depends = dict(sorted(result.depends.items()))
    for workflow in project.workflows.values():
        result.unsaved += _unsaved(workflow)
    return result


def accepted_file(state: str | FilePath) -> FilePath:
    return FilePath(state) / "accepted.json"


def accepted(state: str | FilePath) -> list[dict[str, Any]]:
    file = accepted_file(state)
    return json.loads(file.read_text(encoding="utf-8")) if file.is_file() else []


BY_COMMAND = "by the command accept, with no question asked"
AT_TERMINAL = "rule by rule, at the terminal"


def accept(result: Result, state: str | FilePath, by: str, how: str = BY_COMMAND) -> dict[str, Any]:
    """Record that `by` accepts `result`: every rule and every exception in it, as written, and `how` it was asked. A
    result that lists a refused call which no acknowledged risk of the state folder names cannot be accepted (Problem)."""
    open_ = unacknowledged(result, state)
    if open_:
        raise Problem("not_acceptable", f"the result lists {len(open_)} refused call(s) that no exception permits and no "
                                        f"acknowledged risk names; they are answered when `python -m chaperone run` starts")
    entry = {"result": result.fingerprint(), "project": result.project, "setup": result.setup, "by": by,
             "at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "how": how,
             "exceptions": [e["id"] for e in result.exceptions],
             "acknowledged": sorted({f"{r['rule']}: {r['call']}" for r in result.refused})}
    kept = [e for e in accepted(state) if e["result"] != entry["result"] or e.get("withdrawn")] + [entry]
    _write_accepted(state, kept)
    return entry


def _write_accepted(state: str | FilePath, entries: list[dict[str, Any]]) -> None:
    file = accepted_file(state)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(entries, indent=1), encoding="utf-8")


def withdraw(project: Project, state: str | FilePath, exceptions: bool = True, risks: bool = True) -> None:
    """Withdraws every acceptance of the state folder. Each stays in accepted.json, marked as withdrawn. The files of
    the user-approved exceptions and of the acknowledged risks are deleted, and those exceptions stop being in force.
    With `exceptions` or `risks` false, that file is kept, and what it holds stays in force."""
    at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    _write_accepted(state, [{"withdrawn": at, **e} for e in accepted(state)])
    if exceptions:
        user_exceptions_file(state).unlink(missing_ok=True)
        forget_user_exceptions(project)
    if risks:
        acknowledged_file(state).unlink(missing_ok=True)


def withdraw_module(project: Project, state: str | FilePath, module: str) -> None:
    """Withdraws what was added for one module: the acknowledged risks that name a call of it, and the user-approved
    exceptions that name it alone. An exception that names more is kept, and still permits its calls. Every acceptance
    of the state folder is marked as withdrawn, as `withdraw` marks them."""
    at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    _write_accepted(state, [{"withdrawn": at, **e} for e in accepted(state)])
    known = acknowledged(state)
    kept = [entry for (_, call), entry in known.items() if call.split(": ", 1)[-1] != module]
    if len(kept) != len(known):
        _write_acknowledged(state, kept) if kept else acknowledged_file(state).unlink(missing_ok=True)
    alone = lambda e: e.get("user") and isinstance(e["except"].get("call"), list) and list(e["except"]["call"]) == [module]
    if any(alone(e) for e in project.exceptions):
        project.exceptions[:] = [e for e in project.exceptions if not alone(e)]
        if any(e.get("user") for e in project.exceptions):
            _write_user_exceptions(project, state)
        else:
            user_exceptions_file(state).unlink(missing_ok=True)


def forget_user_exceptions(project: Project) -> None:
    project.exceptions[:] = [e for e in project.exceptions if not e.get("user")]


def how_accepted(acceptance: Mapping[str, Any]) -> str:
    return acceptance.get("how") or (AT_TERMINAL if acceptance.get("rule_by_rule") else BY_COMMAND)      # a record may have `rule_by_rule` instead of `how`


def acceptance_of(result: Result, state: str | FilePath) -> dict[str, Any] | None:
    """The acceptance on record of `result`, or None. A result that lists a refused call is accepted only while each
    such call is an acknowledged risk of the state folder: a line deleted there ends the acceptance."""
    if unacknowledged(result, state):
        return None
    return next((e for e in accepted(state) if e["result"] == result.fingerprint() and not e.get("withdrawn")), None)


# ---- acknowledged risks: possible violations accepted with no exception; a run refuses their calls ---------------------

def acknowledged_file(state: str | FilePath) -> FilePath:
    return FilePath(state) / "acknowledged_risks.yaml"


def acknowledged(state: str | FilePath) -> dict[tuple[str, str], dict[str, Any]]:
    """The acknowledged risks of the state folder, by (rule, call): calls that a rule forbids and no exception
    permits, which the user accepted without adding an exception. A run refuses such a call each time the rule forbids
    it. A missing file holds none; a file of another form raises ConfigError."""
    file = acknowledged_file(state)
    if not file.is_file():
        return {}
    data = load_yaml(file, layered=False)
    entries = data.get("acknowledged_risks") if isinstance(data, dict) else None
    entries = [] if isinstance(data, dict) and entries is None else entries
    if not isinstance(entries, list) or any(not isinstance(e, dict) or not isinstance(e.get("rule"), str)
                                            or not isinstance(e.get("call"), str) for e in entries):
        raise ConfigError([ConfigIssue(str(file), None, 'expected `acknowledged_risks:`, a list of lines '
                                                         '{rule: RULE, call: "workflow.STATE: module"}')])
    return {(e["rule"], e["call"]): {**e, "line": e.line} for e in entries}


def unacknowledged(result: Result, state: str | FilePath) -> list[dict[str, Any]]:
    """The refused calls of `result` that no acknowledged risk names: while there is one, nothing runs."""
    known = acknowledged(state)
    return [r for r in result.refused if (r["rule"], r["call"]) not in known]


def _write_acknowledged(state: str | FilePath, entries: list[dict[str, Any]]) -> None:
    file = acknowledged_file(state)
    file.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Acknowledged risks: possible violations that the user chose to block, on the page (step Approve) or at a start",
             "# of the old page. No line here permits a call.",
             "# To be asked again, delete a line.", "acknowledged_risks:"]
    lines += [f'  - {{rule: {e["rule"]}, call: "{e["call"]}", by: "{e.get("by", "")}", at: "{e.get("at", "")}"}}' for e in entries]
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---- the report at the start, rule by rule, and its acceptance ------------------------------------------

def _flow(value: Any) -> str:
    """A value as the configuration files write it, on one line: {call: [decide], carrying: {UNTRUSTED: true}}."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}: {_flow(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_flow(item) for item in value) + "]"
    return {True: "true", False: "false"}.get(value, str(value)) if isinstance(value, bool) else str(value)


def _place(entry: Mapping[str, Any]) -> str:
    return f"{os.path.normpath(entry['file'])}:{entry['line']}"


CAN_FAIL, MISTAKE, NOT_NEEDED = "A RUN CAN FAIL", "POSSIBLE MISTAKE", "NOT NEEDED"


@dataclass(frozen=True)
class Warned:
    """One warning. `kind` says how much it matters: a run can fail because of it; something may be written wrongly;
    or a line can be deleted and nothing changes."""
    kind: str
    where: str                                               # the file and the line
    what: str
    otherwise: str                                           # what happens if nothing is done
    fix: str                                                 # exactly what to do

    def lines(self) -> list[str]:
        return [f"{self.kind}  {self.where}", f"  {self.what}", f"  If nothing is done: {self.otherwise}", f"  To fix it: {self.fix}"]


def warnings_summary(found: list[Warned]) -> str:
    """How many warnings there are, of each kind, on one line; none: an empty text."""
    words = ((CAN_FAIL, "can make a run fail"), (MISTAKE, "possible mistake"), (NOT_NEEDED, "not needed"))
    counts = [(sum(1 for one in found if one.kind == kind), word) for kind, word in words]
    said = ", ".join(f"{count} {word}{'s' if word == 'possible mistake' and count > 1 else ''}" for count, word in counts if count)
    return f"{len(found)} warning{'' if len(found) == 1 else 's'}: {said}." if found else ""


def unmatched_lines(project: Project) -> list[tuple[str, str]]:
    """Each line of the setup's `modules` whose pattern matches no module: its file and line, and the line as written."""
    file = os.path.normpath(project.folder / "setups" / f"{project.setup}.yaml")
    out = []
    for pattern in project.unmatched_patterns:
        line = getattr(project.lines, "key_lines", {}).get(pattern)
        out.append((f"{file}:{line}" if line else file, f"{pattern}: {_flow(project.lines[pattern])}"))
    return out


def _route_without(workflow: Workflow, target: str, name: str) -> list[str]:
    """A shortest route to `target` on which no step has saved `name`. An error leaves a state before its steps save."""
    routes, queue = {workflow.start: [workflow.start]}, [workflow.start]
    while queue:
        here = queue.pop(0)
        if here == target:
            return routes[here]
        state = workflow.states[here]
        saved = any(step.get("save_as") == name for step in state.get("steps") or [])
        on_error = state.get("on_error") or workflow.on_error
        for following in _edges(workflow, here):
            if following not in routes and (not saved or following == on_error != here):
                routes[following] = routes[here] + [following]
                queue.append(following)
    return []


def user_exceptions_file(state: str | FilePath) -> FilePath:
    return FilePath(state) / "user_exceptions.yaml"


def _write_user_exceptions(project: Project, state: str | FilePath) -> None:
    """The file of the user-approved exceptions, written whole from those in force, as exceptions.yaml is written."""
    file = user_exceptions_file(state)
    file.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Exceptions the user added, on the page (step Approve) or at a start of the old page. They are in force like the",
             "# exceptions in the project's exceptions.yaml, and are kept here, outside the configuration.",
             "# To withdraw one, delete its line. Its possible violation is then listed again.", "exceptions:"]
    for number, e in enumerate((e for e in project.exceptions if e.get("user")), len(lines) + 1):
        lines.append(f"  - {{id: {e['id']}, rule: {e['rule']}, except: {_flow(e['except'])}}}")
        e["file"], e["line"] = str(file), number
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")


SHOWN_STATES = 5                                             # the states listed under an exception at the start; the rest are in More details


def _states(calls: list[str], with_labels: list[str], unused: bool) -> str:
    """Where an exception permits a call, on every run or only when the labels are there, as the states of the
    workflows (`workflow.STATE`): the first few, by name."""
    said = []
    for what, some in (("permits calls", calls), ("permits calls only with labels", with_labels)):
        states = sorted({call.split(": ", 1)[0] for call in some})
        if states:
            more = ", ..." if len(states) > SHOWN_STATES else ""
            said.append(f"{what} in {len(states)} state{'' if len(states) == 1 else 's'}: {', '.join(states[:SHOWN_STATES])}{more}")
    return "; ".join(said) or ("not needed under this setup: see the warnings" if unused else
                               "may permit a call when the labels it asks for are there: the check cannot tell before a run")


def because(result: Result, entry: Mapping[str, Any]) -> str:
    """Why a rule with a label may forbid a refused call: an argument may carry the label, or may lack it."""
    if not entry["label"]:
        return ""
    wanted = next(rule["never"]["carrying"][entry["label"]] for rule in result.rules if rule["id"] == entry["rule"])
    return f"an argument may carry {entry['label']}" if wanted else f"a part of an argument may not carry {entry['label']}"


def with_labels_lines(entry: Mapping[str, Any]) -> list[str]:
    """One call permitted only with labels: the call, then each exception with the values that can carry its labels."""
    lines = [f"{entry['call']}" + (f", never with {', '.join(entry['without'])}" if entry["without"] else "")]
    for exception, arguments in entry["exceptions"].items():
        said = "; ".join(f"{argument or 'a part that the rule forbids'}: {', '.join(values)}" for argument, values in arguments.items())
        lines.append(f"  {exception}, the values that can carry its labels: {said or 'none needed'}")
    return lines


def agent_lines(agent: Mapping[str, Any]) -> list[str]:
    """What an agent state passes to the module that chooses, and what that module can use."""
    names = lambda some: ", ".join(some) or "none"
    history = f"the last {agent['history']} attempts" if isinstance(agent["history"], int) else str(agent["history"])
    return [f"{agent['state']}: {agent['chosen_by']} chooses. Saved values it is passed: {names(agent['passed'])}. "
            f"Saved values it can use by name only: {names(agent['by_name'])}. History: {history}.",
            f"  What it writes may carry: {names(agent['labels'])}"]


def user_exception(ids: Any, rule_id: str, calls: list[str]) -> dict[str, Any] | None:
    """The user-approved exception that would permit `calls` of one rule: it names exactly the modules called. Its id
    is the first of USER_<RULE>_EX, USER_<RULE>_2_EX, ... that is not among `ids`. None for no call."""
    if not calls:
        return None
    name = next(n for n in [f"USER_{rule_id}_EX"] + [f"USER_{rule_id}_{i}_EX" for i in range(2, 1000)] if n not in ids)
    return {"id": name, "rule": rule_id, "except": {"call": sorted({call.split(": ", 1)[1] for call in calls})}, "user": True, "file": "", "line": None}


def by_rule(project: Project, result: Result, known: Any = ()) -> list[dict[str, Any]]:
    """For each rule, in the order written: its lines for the terminal; the exceptions to it, those of the
    configuration apart from those the user approved at a start; the calls each permits and the calls that rest on
    label requests (`details`); the calls the rule forbids that no exception permits (`refused`): those among them
    that `known`, the acknowledged risks, names (`acknowledged`) and the others (`open`), and for the others the
    exception that would permit them (`proposed`): it names exactly the modules called. `permits_all` is the exception
    that would permit each call that the rule could refuse in some run, those permitted only with labels included.
    For the page in four steps, where a call permitted only with labels also needs an answer: those that `known` does
    not name (`labelled_open`)."""
    blocks, ids = [], {e["id"] for e in project.exceptions}
    for number, rule in enumerate(project.rules, 1):
        exceptions = [e for e in project.exceptions if e["rule"] == rule["id"]]
        refused = sorted({r["call"] for r in result.refused if r["rule"] == rule["id"]})
        lines = [f"RULE {number} of {len(project.rules)}: {rule['id']}  ({_place(rule)})", f"  never: {_flow(rule['never'])}"]
        for title, some in (("Exceptions written in the configuration", [e for e in exceptions if not e.get("user")]),
                            ("Exceptions approved at an earlier start, not in the configuration", [e for e in exceptions if e.get("user")])):
            if some:
                lines.append(f"  {title}; each is accepted before a run:")
                width = max(len(e["id"]) for e in some)
                for e in some:
                    lines.append(f"    {e['id']:<{width}}  except: {_flow(e['except'])}  ({_place(e)})")
                    lines.append("      " + _states(result.permits.get(e["id"], []),
                                                     [w["call"] for w in result.with_labels if e["id"] in w["exceptions"]], e["id"] in result.unused))
        labelled = [w for w in result.with_labels if w["rule"] == rule["id"]]

        permitting = lambda calls: user_exception(ids, rule["id"], calls)
        acknowledged_ = [call for call in refused if (rule["id"], call) in known]
        open_ = [call for call in refused if (rule["id"], call) not in known]
        proposed, permits_all = permitting(open_), permitting(refused + [w["call"] for w in labelled])
        labelled_open = [w["call"] for w in labelled if (rule["id"], w["call"]) not in known]
        if open_:
            these = "this call" if len(open_) == 1 else "these calls"
            lines.append(f"  POSSIBLE VIOLATION: no exception permits {these}, in the configuration or approved at a start:")
            lines += [f"    {call}" for call in open_]
        if labelled:
            lines.append("  PERMITTED ONLY WITH LABELS: when the rule forbids one of these calls, a run refuses it unless the labels are there:")
            lines += [f"    {line}" for entry in labelled for line in with_labels_lines(entry)]
        if acknowledged_:
            lines.append("  ACKNOWLEDGED RISK: no exception permits these calls; a run refuses each one each time the rule forbids it:")
            lines += [f"    {call}" for call in acknowledged_]
        if not exceptions and not refused:
            lines.append("  The current configuration shows no violation.")
        details = []
        for e in exceptions:                                 # `log` and `log_requests` are written in no workflow: their states are counted, not listed
            calls = result.permits.get(e["id"], [])
            details += [f"  {e['id']} permits:"] + [f"    {call}" for call in calls if not call.endswith((": log", ": log_requests"))]
            details += [f"    {call}, only with labels" for call in (w["call"] for w in labelled if e["id"] in w["exceptions"])]
            for operation in ("log", "log_requests"):
                count = sum(1 for call in calls if call.endswith(f": {operation}"))
                details += [f"    {operation}, in {count} state{'s' if count != 1 else ''}"] if count else []
        for entry in (r for r in result.refused if r["rule"] == rule["id"]):
            route = " > ".join(entry["route"]) if entry["route"] else "no route from the start reaches this state"
            details.append(f"  {entry['call']}" + (f"  {because(result, entry)}" if entry["label"] else "") + f"  route: {route}")
        rests = result.rests.get(rule["id"], {})
        if rests:
            details.append("  Refused under this rule if the label requests of the modules named were not applied:")
            details += [f"    {call}  ({', '.join(modules)})" for call, modules in sorted(rests.items())]
        blocks.append({"rule": rule["id"], "lines": lines, "asked": bool(exceptions or rests or refused or labelled), "refused": refused,
                       "open": open_, "acknowledged": acknowledged_, "proposed": proposed, "permits_all": permits_all, "details": details,
                       "labelled_open": labelled_open})
    return blocks


def warnings(project: Project, result: Result, state: str | FilePath) -> list[Warned]:
    """Every warning, those that can make a run fail first. None stops anything. Each names a file and a line, and says
    what to do. An exception is called not needed only when its deletion changes nothing under this setup."""
    out = []
    for entry in result.unsaved:
        place, _ = entry["call"].split(": ", 1)
        name, state_name = place.split(".", 1)
        workflow = project.workflows[name]
        line = getattr(workflow.states, "key_lines", {}).get(state_name)
        route = " > ".join(_route_without(workflow, state_name, entry["name"]))
        out.append(Warned(CAN_FAIL, f"{os.path.normpath(workflow.file)}:{line}",
                          f"The state {state_name} uses the saved value `{entry['name']}`. On this route nothing has saved it: {route}.",
                          "on that route this is an error, and the run continues in the state that `on_error` names, or ends.",
                          f"in that file, save `{entry['name']}` in a state that this route goes through before {state_name}, or do not use it in {state_name}."))
    for place, line in unmatched_lines(project):
        number = place.rsplit(":", 1)[-1]
        out.append(Warned(MISTAKE, place, f"No module's name matches the pattern of this line: `{line}`.",
                          "the line has no effect. If the name is wrong, the modules it was meant for do not get what it says, which can leave out a protection.",
                          f"correct the name; or, if there is no such module, delete line {number}."))
    listed = {(r["rule"], r["call"]) for r in result.refused} | {(w["rule"], w["call"]) for w in result.with_labels}     # the page in four steps also acknowledges a call permitted only with labels
    for (rule, call), risk in sorted(acknowledged(state).items()):
        if (rule, call) not in listed:
            out.append(Warned(NOT_NEEDED, f"{acknowledged_file(state)}:{risk['line']}", f"This line accepts that {rule} forbids {call}, and it no longer does.",
                              "nothing changes. If the rule forbids that call again, this line already accepts that a run refuses it.",
                              f"Delete line {risk['line']}."))
    others = sorted(f.stem for f in (project.folder / "setups").glob("*.yaml") if f.stem != project.setup)
    for exception in (e for e in project.exceptions if e["id"] in result.unused):
        by = result.unused[exception["id"]]
        out.append(Warned(NOT_NEEDED, _place(exception),
                          f"The exception {exception['id']} permits nothing under the setup {project.setup}: "
                          + (f"{', '.join(by)} already permit{'s' if len(by) == 1 else ''} those calls." if by else f"{exception['rule']} forbids none of the calls it names."),
                          "Nothing changes.",
                          f"delete the entry that begins at line {exception['line']}. What was approved is then asked again."
                          + (f" First look for this warning with each other setup ({', '.join(others)}): one of them may need it." if others and not exception.get("user") else "")))
    return out


def warning_lines(found: list[Warned], full: bool) -> list[str]:
    """The warnings at a terminal: one line, or with `--warnings` (`full`) every one."""
    if not found or not full:
        return [f"{warnings_summary(found)} To read {'it' if len(found) == 1 else 'them'}: add --warnings."] if found else []
    return [warnings_summary(found)] + [line for one in found for line in ["", *one.lines()]] + [""]


def approve(project: Project, result: Result, state: str | FilePath, added: list[dict[str, Any]], risked: list[tuple[str, str]],
            by: str, how: str) -> tuple[dict[str, Any] | None, list[str]]:
    """Adds the exceptions `added`, acknowledges the risks `risked` (rule, call), and records the acceptance of the
    resulting check result. Returns the record, and what to say. When a call is still refused and no acknowledged risk
    names it, nothing is recorded and the record is None."""
    known, said = acknowledged(state), []
    plural = lambda count, word: f"{count} {word}{'' if count == 1 else 's'}"
    if added:
        project.exceptions.extend(added)
        result = check(project)
    still = {(r["rule"], r["call"]) for r in result.refused}
    if still - set(risked) - set(known):                     # not expected, since an exception that names the modules called permits their calls
        if added:
            del project.exceptions[-len(added):]
        return None, [f"NOT ACCEPTED: {len(still - set(risked) - set(known))} call(s) are still refused and not acknowledged. Nothing was recorded."]
    if added:
        _write_user_exceptions(project, state)
        said.append(f"ADDED {plural(len(added), 'exception')} to {user_exceptions_file(state)}: {', '.join(e['id'] for e in added)}.")
    if risked:
        at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        _write_acknowledged(state, list(known.values()) + [{"rule": rule, "call": call, "by": by, "at": at} for rule, call in risked])
        said.append(f"ACKNOWLEDGED {plural(len(risked), 'risk')}, kept in {acknowledged_file(state)}; a run refuses each of these calls each time the rule forbids it:")
        said += [f"    {rule}: {call}" for rule, call in risked]
    entry = accept(result, state, by, how)
    return entry, said + [f"ACCEPTED by {entry['by']}, {entry['at']}."]


def at_start(project: Project, result: Result, state: str | FilePath, read: Any, write: Any, asks: bool, full: bool = False) -> bool:
    """The report at the start of the program, on the terminal: every rule with the exceptions to it. When the result
    is not an accepted one, the user answers one rule at a time (`read` gives each answer): accepts the exceptions to
    the rule, or skips it. For a possible violation the user also chooses between the exception that would permit its
    calls, which is then a user-approved exception, kept in the state folder and not in the configuration, and an
    acknowledged risk: no exception, the program starts, and a run refuses each of those calls each time the rule forbids it.
    Nothing is recorded until every rule is answered, none skipped, and a name is given. Returns whether the result
    then current is accepted. `asks` is whether there is a terminal, and `full` whether every warning is printed."""
    known = acknowledged(state)
    blocks, acceptance = by_rule(project, result, known), acceptance_of(result, state)
    violating = [f"RULE {number}" for number, block in enumerate(blocks, 1) if block["refused"]]
    open_ = [f"RULE {number}" for number, block in enumerate(blocks, 1) if block["open"]]
    risks = [(block["rule"], call) for block in blocks for call in block["acknowledged"]]
    plural = lambda count, word: f"{count} {word}{'' if count == 1 else 's'}"
    approved = sum(1 for e in project.exceptions if e.get("user"))
    write(f"PRE-RUN CHECK: project {result.project}, setup {result.setup}.")
    write(f"{plural(len(project.rules), 'rule')}, {plural(len(project.exceptions) - approved, 'exception')} in the configuration, "
          f"{approved} approved at a start, {plural(len(violating), 'possible violation')}"
          + (f", {len(violating) - len(open_)} of them acknowledged" if risks else "") + ".")
    if acceptance:
        write(f"Previously accepted, no changes: by {acceptance['by']}, {acceptance['at']}, {how_accepted(acceptance)}; "
              f"result {result.fingerprint()[:12]}.")
        if risks:
            write(f"ACKNOWLEDGED RISKS, {len(risks)}: no exception permits these calls; a run refuses each one each time the rule forbids it. "
                  f"Kept in {acknowledged_file(state)}; delete a line to be asked again.")
            for rule, call in risks:
                write(f"    {rule}: {call}")
    elif not asks:
        write("Not accepted. There is no terminal to ask at." + (f" {plural(len(open_), 'possible violation')}, at {', '.join(open_)}." if open_ else ""))
    elif open_:
        write(f"Not accepted: {plural(len(open_), 'possible violation')}, at {', '.join(open_)}. "
              f"Each rule is asked below; nothing is recorded until the last.")
    else:
        write("Not accepted. Each rule is asked below; nothing is recorded until the last.")
    for line in warning_lines(warnings(project, result, state), full):
        write(line)
    for agent in [] if acceptance else result.agents:        # what an LLM is shown and can use is part of what is accepted
        for number, line in enumerate(agent_lines(agent)):
            write(line if number else f"AGENT STATE {line}")
    if acceptance:                                           # accepted and unchanged: the acceptance is printed above; the rules are not listed
        return True
    added, risked, skipped = [], [], []
    for number, block in enumerate(blocks, 1):
        write("")
        for line in block["lines"]:
            write(line)
        if not asks and block["proposed"]:                   # no terminal, so no choices; the exception that would permit the calls is printed
            write(f"  The exception that would permit {'this call' if len(block['open']) == 1 else 'these calls'}:")
            write(f"        {block['proposed']['id']}  except: {_flow(block['proposed']['except'])}")
        if not asks or not block["asked"]:
            continue
        while True:
            if block["proposed"]:                            # each choice says what it does; the exception is written out, with the file it goes to
                one = len(block["open"]) == 1
                these, each = ("this call", "it") if one else ("these calls", "each one")
                write(f"  [1] Permit {these}: add this exception to {user_exceptions_file(state)}")
                write(f"        {block['proposed']['id']}  except: {_flow(block['proposed']['except'])}")
                write("  [2] More details")
                write("  [3] Skip for now: the program does not start")
                write(f"  [4] Keep {these} forbidden, as an acknowledged risk: the program starts; a run refuses {each} each time the rule forbids it")
            else:
                write("  [1] Accept   [2] More details   [3] Skip for now: the program does not start until this rule is accepted")
            try:
                answer = read("> ").strip()
            except EOFError:
                answer = "3"
            if answer == "2":
                for line in block["details"]:
                    write(line)
            elif answer == "1":
                added += [block["proposed"]] if block["proposed"] else []
                break
            elif answer == "3":
                skipped.append(f"RULE {number}")
                break
            elif answer == "4" and block["proposed"]:
                risked += [(block["rule"], call) for call in block["open"]]
                break
    write("")
    if not asks:
        write("NOT ACCEPTED.")
        return False
    if skipped:
        write(f"SKIPPED: {', '.join(skipped)}.")
        write("NOT ACCEPTED. Nothing was recorded.")
        return False
    try:
        by = read("Name for the record of this acceptance: ").strip() or "unnamed"
    except EOFError:                                         # no answer is no acceptance
        write("")
        write("NOT ACCEPTED: no name was given. Nothing was recorded.")
        return False
    entry, said = approve(project, result, state, added, risked, by, AT_TERMINAL)
    for line in said:
        write(line)
    return entry is not None


def open_run(project: Project, tools: Mapping[str, Any], state: str | FilePath) -> Run:
    """A run of `project` with its store and its access log in the folder `state`. Refused (NotAccepted) unless the
    current result of the pre-run check is an accepted one. An accepted result may list refused calls, each an
    acknowledged risk: the run refuses such a call each time the rule forbids it, as it refuses any call no exception permits."""
    result = check(project)
    if acceptance_of(result, state) is None:
        raise NotAccepted(f"the pre-run result of {result.project} under the setup {result.setup} is not accepted: "
                          f"{len(unacknowledged(result, state))} refused call(s) that no exception permits and no acknowledged risk names. "
                          f"It is accepted when `python -m chaperone run` starts.")
    state = FilePath(state)
    return Run(project, tools, Store(state / "store.json", project.stores), state / "access.jsonl")


def report(result: Result, acceptance: dict[str, Any] | None, detail: bool = False, known: Any = (), warned: list[str] | None = None) -> str:
    """The report of section 9: the verdict first, as counts; every refused call; the rest on request. `warned`: what
    is said of the warnings."""
    lines = [f"pre-run check: project {result.project}, setup {result.setup}",
             f"  refused calls: {len(result.refused)}",
             f"  calls checked: {result.checked}",
             f"  exceptions: {len(result.permits)}",
             *([f"  calls permitted only with labels: {len({w['call'] for w in result.with_labels})}"] if result.agents else []),
             f"  calls that depend on a module's label requests: {len(result.depends)}"]
    if acceptance:
        lines.append(f"  result {result.fingerprint()[:12]}: accepted by {acceptance['by']}, {acceptance['at']}")
    elif any((r["rule"], r["call"]) not in known for r in result.refused):
        lines.append(f"  result {result.fingerprint()[:12]}: not accepted (only the old page needs an acceptance). "
                     f"A refused call is blocked in a run.")
    else:
        lines.append(f"  result {result.fingerprint()[:12]}: not accepted (only the old page needs an acceptance)")
    lines += warned or []
    for entry in result.refused:
        why = f" ({because(result, entry)})" if entry["label"] else ""
        route = " > ".join(entry["route"]) if entry["route"] else "no route from the start reaches this state"
        risk = ". Acknowledged risk: a run refuses it each time the rule forbids it" if (entry["rule"], entry["call"]) in known else ""
        lines.append(f"REFUSED {entry['call']} is forbidden by {entry['rule']}{why}; no exception permits it. "
                     f"Route: {route}{risk}")
    for entry in result.with_labels:
        first, *more = with_labels_lines(entry)
        lines += [f"ONLY WITH LABELS {first}, under {entry['rule']}"] + more
    for agent in result.agents:
        first, *more = agent_lines(agent)
        lines += [f"AGENT STATE {first}"] + more
    if detail:
        lines.append("")
        for exception, calls in result.permits.items():
            lines.append(f"{exception} permits {len(calls)} call(s)")
            lines += [f"    {call}" for call in calls]
        if result.depends:
            lines.append("")
            lines.append("not refused only because a declared request is assumed applied:")
            lines += [f"    {call}: rests on {', '.join(modules)}" for call, modules in result.depends.items()]
    return "\n".join(lines)
