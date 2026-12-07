"""What an agent state (a step `call_one_of`, specification 2.12) is built from, beside the engine that runs it.

`ways` says how each rule can leave a call permitted. Three places use it, so that they cannot disagree: what the
choosing module is told that a tool needs (`tools_for`), the notice of a refusal, and the pre-run check.

Nothing here reads a value to decide anything but its form. The sentences are in the project's `wording.yaml`
(chaperone.wording).
"""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from .load import Project, selects
from .values import Value, scalar_paths
from .wording import Wording
from .workflow import left_to_choice

Literals = tuple[tuple[str, bool], ...]                      # labels, each with the value a part must carry it with
TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}


@dataclass(frozen=True)
class Way:
    """One way in which a rule leaves a call permitted: an exception with `arguments` (`exception` is its id), or the
    labels of the parts themselves, including those that exceptions with `carrying` name (`exception` is "")."""
    exception: str
    need: tuple[tuple[str, Literals], ...]                   # an argument -> what each of its parts must carry
    names: frozenset[str] | None                             # the call may pass no other argument; None: any
    each: tuple[Literals, ...]                               # every part of every argument satisfies one of these


def ways(project: Project, rule: Mapping[str, Any], name: str, always: Iterable[str], optional: Iterable[str]) -> list[Way] | None:
    """The ways in which `rule` leaves a call of `name` permitted. `always` are the arguments every such call passes,
    `optional` those it may pass. None: an exception permits every call. An empty list: no call can be permitted. An
    exception that can never hold, because it does not name an argument that is always passed, is left out."""
    always, optional = set(always), set(optional)
    each: list[Literals] = [((label, not wanted),) for label, wanted in rule["never"].get("carrying", {}).items()]
    out: list[Way] = []
    for exception in project.exceptions:
        allowed = exception["except"]
        if exception["rule"] != rule["id"] or not selects(project, allowed["call"], name):
            continue
        if "arguments" in allowed:
            need = tuple((argument, tuple(labels.items())) for argument, labels in allowed["arguments"].items() if labels)
            if always <= set(allowed["arguments"]) and {argument for argument, _ in need} <= always | optional:
                out.append(Way(exception["id"], need, frozenset(allowed["arguments"]), ((),)))
        elif "carrying" in allowed:
            each.append(tuple(allowed["carrying"].items()))
        else:
            return None
    return ([Way("", (), None, tuple(each))] if each else []) + out


def together(choices: Iterable[list[Way]], always: Iterable[str], optional: Iterable[str], fits: Any, also: Iterable[str] = ()) -> bool:
    """Whether one and the same call can satisfy a way of every rule, and pass the arguments `also`. `choices` has the
    ways of each rule. `fits(argument, labels)` says whether an argument can have a value that carries all of `labels`
    (a list of sets of alternatives, one to be taken from each). Each rule alone can be satisfied by a call that
    another one forbids. The ways are taken rule by rule: each only adds conditions, so when one cannot be met, no way
    of a later rule is tried."""
    rules, every = list(choices), set(always) | set(optional)

    def search(taken: list[Way]) -> bool:
        needed = {argument for way in taken for argument, _ in way.need} | set(also)
        passed = set(always) | needed                        # the smallest call: each further argument only adds conditions
        if not needed <= every or any(way.names is not None and not passed <= way.names for way in taken):
            return False
        if not all(fits(argument, [(literals,) for way in taken for a, literals in way.need if a == argument] + [way.each for way in taken])
                   for argument in passed):
            return False
        return len(taken) == len(rules) or any(search(taken + [way]) for way in rules[len(taken)])
    return search([])


def one_of_each(alternatives: list[tuple[Literals, ...]], possible: Any, labels: Mapping[str, bool] | None = None) -> bool:
    """Whether one literal set can be taken from each of `alternatives` so that they agree and `possible(labels)` says
    that some part can carry exactly that. `labels`: those taken so far. When these are not possible, no more is tried."""
    if not possible(labels or {}):
        return False
    if not alternatives:
        return True
    for literals in alternatives[0]:
        taken = dict(labels or {})
        if all(taken.setdefault(label, wanted) is wanted for label, wanted in literals) and one_of_each(alternatives[1:], possible, taken):
            return True
    return False


# ---- what the choosing module is passed --------------------------------------------------------------------------------

def tools_for(project: Project, wording: Wording, offered: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """`tools`: for each module offered, its name, its description with what its arguments need, and a JSON Schema of
    the arguments that the choice can give."""
    out = []
    for name, entry in offered.items():
        declaration = project.declarations[name]
        required, optional = left_to_choice(declaration, dict(entry))
        needs = needs_of(project, wording, name, required, optional, tuple(entry.get("with") or {}))
        parameters = inspect.signature(declaration.function).parameters
        out.append({"name": name, "description": entry["description"] + (" " + needs if needs else ""),
                    "parameters": {"type": "object", "required": list(required), "additionalProperties": False,
                                   "properties": {p: _schema(parameters[p].annotation) for p in required + optional}}})
    return out


def _schema(annotation: Any) -> dict[str, Any]:
    """An argument is a reference to a saved value, or a value of the type the function's parameter states, if any."""
    named = {kind.__name__: text for kind, text in TYPES.items()}
    type_ = TYPES.get(annotation) if isinstance(annotation, type) else named.get(annotation) if isinstance(annotation, str) else None
    reference = {"type": "object", "properties": {"saved": {"type": "string"}}, "required": ["saved"], "additionalProperties": False}
    return {"anyOf": [reference, {"type": type_} if type_ else {}]}


def needs_of(project: Project, wording: Wording, name: str, required: tuple[str, ...], optional: tuple[str, ...], fixed: tuple[str, ...]) -> str:
    """What the rules and their exceptions ask of a call of `name`, for the arguments the choice gives, in the words of
    wording.yaml; "" when nothing is asked of them."""
    word = lambda which, **facts: wording.word(which, "chosen_by", **facts)
    condition = lambda literals: word("also").join(
        word("carrying" if wanted else "not_carrying", labels=", ".join(sorted(label for label, w in literals if w is wanted)))
        for wanted in (True, False) if any(w is wanted for _, w in literals))
    clauses: list[list[tuple[str, ...]]] = []
    for rule in project.rules:
        if not selects(project, rule["never"]["call"], name):
            continue
        found = ways(project, rule, name, required + fixed, optional)
        if found is None:
            continue
        if not found:
            return word("never")
        clause = []
        for way in found:
            texts = [word("argument_needs", argument=argument, condition=condition(literals)) for argument, literals in way.need if argument not in fixed]
            if way.names is not None:
                texts += [word("must_not_give", argument=argument) for argument in optional if argument not in way.names]
            elif required or optional:
                texts.append(word("every_part", condition=word("either").join(condition(literals) for literals in way.each)))
            clause.append(tuple(sorted(texts)))
        clauses.append(clause)
    said = [word("either").join(word("also").join(texts) for texts in clause) for clause in absorbed(clauses) if all(clause)]
    return word("needs", needs=word("also").join(said)) if said else ""


def absorbed(clauses: list[list[Any]]) -> list[list[Any]]:
    """Each clause is a list of alternatives, and all clauses hold together. One that has an alternative which another
    clause already demands adds nothing. Repeats are left out."""
    demanded = [clause[0] for clause in clauses if len(clause) == 1]
    out: list[list[Any]] = []
    for clause in clauses:
        if clause not in out and (len(clause) == 1 or not any(alternative in demanded for alternative in clause)):
            out.append(clause)
    return out


def labels_for(wording: Wording, values: Mapping[str, Value]) -> dict[str, str]:
    """`labels`: for each saved value listed, the labels that all its parts carry, and whether its parts differ."""
    out = {}
    for name, value in values.items():
        sets = [frozenset(value.labels.get(path, ())) for path in scalar_paths(value.data)]
        common = sorted(frozenset.intersection(*sets)) if sets else []
        said = ", ".join(common) or wording.word("no_label", "chosen_by")
        out[name] = wording.word("labels_differ" if len(set(sets)) > 1 else "labels", "chosen_by", labels=said)
    return out


# ---- whether a choice has the right form -------------------------------------------------------------------------------

def is_reference(given: Any) -> bool:
    return isinstance(given, dict) and set(given) == {"saved"}


def holds_reference(given: Any) -> bool:
    """Whether a reference is inside another value. A reference must be a whole argument: in a value the choice
    builds, the keys around a reference carry no label, yet are text the choosing module wrote."""
    inner = given.values() if isinstance(given, dict) else given if isinstance(given, list) else ()
    return any(is_reference(one) or holds_reference(one) for one in inner)


def holds_empty(given: Any) -> bool:
    """Whether an empty list or dictionary is inside another. Labels are on scalar parts, so the text of a key with
    none under it, or a message in the shape of empty lists, would be passed on with no label at all."""
    inner = given.values() if isinstance(given, dict) else given if isinstance(given, list) else ()
    return any(isinstance(one, (dict, list)) and (not one or holds_empty(one)) for one in inner)


# ---- one attempt, and the facts of its notice --------------------------------------------------------------------------

@dataclass
class Attempt:
    """One attempt of a step `call_one_of`, while it is made: what its history entry, its notice and its line of the
    log are made from."""
    entry: dict[str, Any]                                    # the history entry so far
    values: list[Value] = field(default_factory=list)        # the entry carries the propagating labels of these
    offered: list[str] = field(default_factory=list)
    withheld: dict[str, str] = field(default_factory=dict)   # a module not offered -> `not_saved` or `condition`
    tool: str = ""                                           # the module at fault or chosen, when the step lists it
    called: bool = False                                     # whether the chosen module's call was reached
    arguments: dict[str, Value] = field(default_factory=dict)
    sources: dict[str, tuple[str, str, str]] = field(default_factory=dict)   # argument -> (word, the listed name, the path as chosen)
    why: list[tuple[str, dict[str, str]]] = field(default_factory=list)      # words and their facts, for {reason}
    stopped: str = ""                                        # the framework's message when a rule stops the choice, for {reason}

    def source(self, wording: Wording, reader: str, argument: str) -> str:
        """Where an argument came from. The path a choice wrote can hold a value's keys, which are data. Only the
        `chosen_by` reader is told that path; the others are told the name that the file lists."""
        which, listed, path = self.sources.get(argument, ("from_file", "", ""))
        return wording.word(which, reader, **({"name": path if reader == "chosen_by" else listed} if which == "from_saved" else {}))

    def labels(self, wording: Wording, reader: str, argument: str) -> str:
        carried = self.arguments[argument].carried() if argument in self.arguments else ()
        return ", ".join(sorted(carried)) or wording.word("no_label", reader)

    def call(self) -> str:
        """The call as it was chosen: each reference by its name. For the module that chose it, and no other reader."""
        given = self.entry.get("arguments")
        said = ", ".join(f"{name}={value['saved'] if is_reference(value) and isinstance(value['saved'], str) else json.dumps(value, ensure_ascii=False)}"
                         for name, value in given.items()) if isinstance(given, dict) else ""
        return f"{self.entry.get('name', '')}({said})"


def faults_text(wording: Wording, reader: str, refused: Iterable[Any], attempt: Attempt) -> str:
    """{reason} of a refusal: for each rule that forbids the call, each argument at fault with the labels it lacks or
    may not carry; where the call could be permitted in several ways, what is at fault for each."""
    clauses: list[list[tuple[str, ...]]] = []
    for verdict in refused:
        clause = [tuple(wording.word(why, reader, argument=argument, **({} if why in ("absent", "not_named") else
                        {"source": attempt.source(wording, reader, argument), "labels": ", ".join(labels)}))
                        for argument, why, labels in faults) for _, faults in verdict.faults]
        clauses.append(clause or [(wording.word("forbidden", reader, rule=verdict.rule),)])
    also, either = wording.word("also", reader), wording.word("either", reader)
    return also.join(either.join(also.join(texts) for texts in clause) for clause in absorbed(clauses))


def facts(wording: Wording, reader: str, attempt: Attempt, refused: list[Any], error_type: str) -> dict[str, str]:
    """Every fact a notice may use. Which of them the sentence for this reader may name is checked when the project is
    loaded (chaperone.wording)."""
    also = wording.word("also", reader)
    reason = attempt.stopped or faults_text(wording, reader, refused, attempt) if refused else also.join(wording.word(which, reader, **told) for which, told in attempt.why)
    sources = also.join(wording.word("source", reader, argument=a, source=attempt.source(wording, reader, a), labels=attempt.labels(wording, reader, a))
                        for a in attempt.arguments)
    return {"call": attempt.call() if reader == "chosen_by" else "", "tool": attempt.tool, "reason": reason, "sources": sources,
            "rule": ", ".join(dict.fromkeys(v.rule for v in refused)),
            "exception": ", ".join(dict.fromkeys(e for v in refused for e, _ in v.faults if e)),
            "error": error_type}
