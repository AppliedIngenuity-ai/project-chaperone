"""Read a project's workflow files and refuse what the specification (2.12) does not permit.

A workflow is a finite state machine with no expressions: an argument is a reference or a value written in the file.
Every workflow names its states, its first state and the state an error continues in: a file of `workflow` and
`steps` alone is refused.

Checked when the project is loaded: every key, every state a `next` or an `on_error` names, every call and its
argument names, every store, the form of every reference, and `max_states` where a route can enter a state twice.
A step `call_one_of` (an agent state) is checked too: each module it lists, the module that chooses, the saved values
it is passed or can use, and every key.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chaperone.errors import ConfigIssue
from chaperone.yaml_lines import load_yaml

from .values import Problem, parse_path

FILE_KEYS = ("workflow", "description", "start", "states", "on_error", "max_states")
STATE_KEYS = ("steps", "next", "end", "on_error")
STEP_KEYS = ("call", "with", "save_as")
CHOICE_KEYS = ("call_one_of", "chosen_by", "vars", "history", "max_chars", "save_as")       # of a step call_one_of: all required
ENTRY_KEYS = ("description", "save_as", "with", "offer_if", "errors")                       # of each module it lists
CHOOSER_ARGUMENTS = ("tools", "saved", "names", "labels", "history")                        # what `chosen_by` is passed
LEVELS = ("value", "name")                                   # `vars`: the value itself is passed, or its name only
ERROR_TYPE = re.compile(r"[A-Za-z0-9_]{1,64}")               # the type of an error is a name (2.3)
RESERVED = {key.lower() for key in FILE_KEYS + STATE_KEYS + STEP_KEYS + ("switch", "goto", "else", "default")}
OPERATIONS = {                                              # engine operation -> (required arguments, optional ones)
    "get": (("value",), ("path",)), "pick": (("value", "fields"), ()), "equals": (("a", "b"), ()),
    "labels_of": (("value",), ()), "store.put": (("store", "value"), ()), "store.get": (("store",), ()),
    "store.add": (("store", "items"), ()), "store.remove": (("store", "items"), ()),
}
REFERENCE = re.compile(r"\{(vars|error|history)((?:\.[A-Za-z_]\w*|\[\d+\])*)\}")
_BEGINS = re.compile(r"\{vars|\{error|\{history[.\[}]")        # a text that holds one of these holds a reference


@dataclass
class Workflow:
    name: str
    file: Path
    start: str
    states: dict[str, dict[str, Any]]
    on_error: str                                          # the state an error continues in
    max_states: int | None
    description: str = ""                                   # one line for whoever reads the page; no check reads it


def reference(text: Any) -> tuple[str, tuple[str | int, ...]] | None:
    """("vars", "error" or "history", path) when `text` is a reference, None when it is a value written in the file.
    A text that contains a reference and anything else is refused (Problem)."""
    if not isinstance(text, str) or not _BEGINS.search(text):
        return None
    whole = REFERENCE.fullmatch(text)
    if whole is None:
        raise Problem("bad_reference", f"`{text}` mixes a reference with other text, or is not a reference: a "
                                       f"reference is the whole of a quoted text, \"{{vars.name.field}}\", \"{{error}}\" or \"{{history}}\"")
    return whole.group(1), parse_path(whole.group(2).lstrip("."))


def references(template: Any) -> list[tuple[str, tuple[str | int, ...]]]:
    if isinstance(template, dict):
        return [r for inner in template.values() for r in references(inner)]
    if isinstance(template, list):
        return [r for inner in template for r in references(inner)]
    found = reference(template)
    return [found] if found else []


def saves(step: Any) -> list[str]:
    """Every name a step may save: its own, and for a step `call_one_of` that of each module it lists."""
    if not isinstance(step, dict):
        return []
    entries = step.get("call_one_of")
    names = [step.get("save_as")] + [e.get("save_as") for e in (entries.values() if isinstance(entries, dict) else ()) if isinstance(e, dict)]
    return [name for name in names if isinstance(name, str)]


def every_saved(workflow: "Workflow") -> list[str]:
    """Every name some step of the workflow saves, each once: what `"*"` of `vars` stands for."""
    return sorted({name for state in workflow.states.values() for step in state.get("steps") or [] for name in saves(step)})


def listed(workflow: "Workflow", step: dict[str, Any]) -> list[tuple[tuple[str | int, ...], str]]:
    """(path, `value` or `name`) for each saved value that a step `call_one_of` lists under `vars`."""
    out: list[tuple[tuple[str | int, ...], str]] = []
    for written, level in step["vars"].items():
        out += [((name,), level) for name in every_saved(workflow)] if written == "*" else [(parse_path(written), level)]
    return out


def parameters_of(declaration: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(required, optional): the names of the arguments of a module's function, `ctx` left out."""
    parameters = list(inspect.signature(declaration.function).parameters.values())[int(declaration.takes_ctx):]
    return (tuple(p.name for p in parameters if p.default is inspect.Parameter.empty),
            tuple(p.name for p in parameters if p.default is not inspect.Parameter.empty))


def left_to_choice(declaration: Any, entry: dict[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(required, optional): the arguments of a listed module that the file does not set with `with`."""
    fixed = entry.get("with") or {}
    required, optional = parameters_of(declaration)
    return tuple(p for p in required if p not in fixed), tuple(p for p in optional if p not in fixed)


def successors(state: dict[str, Any]) -> list[str]:
    """Every state that may follow `state`: by its `next`, and by its own `on_error`."""
    own = state.get("on_error")
    following = state.get("next")
    out = [following] if isinstance(following, str) else []
    if isinstance(following, dict):
        out += list((following.get("goto") or {}).values()) + ([following["else"]] if "else" in following else [])
    return out + ([own] if isinstance(own, str) else [])


def load_workflows(project: Any, bad: Any) -> dict[str, Workflow]:
    """Every file of the project's folder `workflows/`. Problems are added to `bad` (chaperone.load's collector)."""
    out: dict[str, Workflow] = {}
    folder = project.folder / "workflows"
    for file in sorted(folder.glob("*.yaml")) if folder.is_dir() else []:
        data = load_yaml(file)
        before = len(bad.issues)
        workflow = _read(project, bad, file, data)
        if workflow is not None and len(bad.issues) == before:
            out[workflow.name] = workflow
    return out


def _read(project: Any, bad: Any, file: Path, data: Any) -> Workflow | None:
    if isinstance(data, dict) and "states" not in data and "steps" in data:
        bad.add(file, data, "steps", "a workflow: `steps` are written inside a named state. Write `start: MAIN`, `on_error: FAILED` and "
                                     "`states: {MAIN: {steps: [...], end: true}, FAILED: {end: true}}`")
        return None
    required = ("workflow", "start", "states", "on_error")
    if not bad.keys(file, data, "a workflow", FILE_KEYS, required) or not set(required) <= set(data):
        return None
    states, start, on_error, limit = data["states"], data["start"], data["on_error"], data.get("max_states")
    if not isinstance(states, dict):
        bad.add(file, data, "states", "a workflow: `states` is a mapping")
        return None
    if not isinstance(on_error, str):
        bad.add(file, data, "on_error", "a workflow: `on_error` names one state; a map by error type is not accepted")
        return None
    if start not in states:
        bad.add(file, data, "start", f"a workflow: start names {start}, which is not a state")
    if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 1):
        bad.add(file, data, "max_states", "a workflow: max_states is a whole number above zero")
    name = data.get("workflow")
    if not isinstance(data.get("description", ""), str):
        bad.add(file, data, "description", "a workflow: `description` is a text")
    if name != file.stem:
        bad.add(file, data, "workflow", f"a workflow: its name is {name} and its file is {file.name}; the two are the same")
    saved = {name for state in states.values() if isinstance(state, dict) for step in state.get("steps") or [] for name in saves(step)}
    if on_error is not None and on_error not in states:
        bad.add(file, data, "on_error", f"on_error names {on_error}, which is not a state")
    for state_name, state in states.items():
        where = f"{name}.{state_name}"
        if str(state_name).lower() in RESERVED:
            bad.add(file, states, state_name, f"{where}: a state may not have the name of a key")
        if not bad.keys(file, state, where, STATE_KEYS):
            continue
        if ("next" in state) == bool(state.get("end")):
            bad.add(file, states, state_name, f"{where}: a state has `next` or `end: true`, one of the two")
        _next(bad, file, state, where, states, saved)
        target = state.get("on_error")
        if target is not None and not isinstance(target, str):
            bad.add(file, state, "on_error", f"{where}: on_error names one state; a map by error type is not accepted")
        elif target is not None and target not in states:
            bad.add(file, state, "on_error", f"{where}: on_error names {target}, which is not a state")
        for step in state.get("steps") or []:
            _step(project, bad, file, step, where, saved)
    if limit is None and _has_cycle(states, on_error, start):
        bad.add(file, data, "start", f"{name}: a route can enter a state twice, and max_states is not given")
    return Workflow(name=name, file=file, start=start, states=states, on_error=on_error, max_states=limit,
                    description=data.get("description") if isinstance(data.get("description"), str) else "")


def _next(bad: Any, file: Path, state: dict[str, Any], where: str, states: dict[str, Any], saved: set[Any]) -> None:
    following = state.get("next")
    if following is None:
        return
    if isinstance(following, str):
        if following not in states:
            bad.add(file, state, "next", f"{where}: next names {following}, which is not a state")
        return
    if not bad.keys(file, following, f"{where}, next", ("switch", "goto", "else"), ("switch", "goto")):
        return
    if "switch" not in following or "goto" not in following:
        return
    _references(bad, file, following, "switch", following["switch"], where, saved)
    if not isinstance(following["goto"], dict) or not following["goto"]:
        bad.add(file, following, "goto", f"{where}: `goto` maps each key to a state")
        return
    for key, target in list(following["goto"].items()) + ([("else", following["else"])] if "else" in following else []):
        if isinstance(key, (dict, list)) or key is None:
            bad.add(file, following, "goto", f"{where}: a key of `goto` is a text, a number, true or false")
        if target not in states:
            bad.add(file, following, "goto", f"{where}: {key} goes to {target}, which is not a state")


def _references(bad: Any, file: Path, node: Any, key: Any, template: Any, where: str, saved: set[Any]) -> None:
    try:
        for root, path in references(template):
            if root == "vars" and (not path or path[0] not in saved):
                bad.add(file, node, key, f"{where}: a reference names {path[0] if path else 'no name'}, which no "
                                         f"step of the workflow saves")
    except Problem as problem:
        bad.add(file, node, key, f"{where}: {problem}")


def _choice(project: Any, bad: Any, file: Path, step: Any, where: str, saved: set[Any]) -> None:
    """A step `call_one_of`: a module chooses which of the listed modules is called (2.12, "Agent state")."""
    if not bad.keys(file, step, f"{where}, a step call_one_of", CHOICE_KEYS, CHOICE_KEYS):
        return
    if any(key not in step for key in CHOICE_KEYS):
        return
    chooser, entries, shown = step["chosen_by"], step["call_one_of"], step["vars"]
    if chooser not in project.declarations:
        bad.add(file, step, "chosen_by", f"{where}: chosen_by names {chooser}, which is not a module of the project")
    elif set(sum(parameters_of(project.declarations[chooser]), ())) != set(CHOOSER_ARGUMENTS):
        bad.add(file, step, "chosen_by", f"{where}: {chooser} is called with the arguments {', '.join(CHOOSER_ARGUMENTS)}; its function takes others")
    if not isinstance(step["save_as"], str) or not re.fullmatch(r"[A-Za-z_]\w*", step["save_as"]):
        bad.add(file, step, "save_as", f"{where}: save_as is a name")
    limit = step["max_chars"]
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        bad.add(file, step, "max_chars", f"{where}: max_chars is a whole number above zero")
    told = step["history"]
    if isinstance(told, str):
        _references(bad, file, step, "history", told, where, saved)
        if _whole(told) is None:
            bad.add(file, step, "history", f"{where}: history is a number of attempts, 0 or more, or a reference to a saved list")
    elif not isinstance(told, int) or isinstance(told, bool) or told < 0:
        bad.add(file, step, "history", f"{where}: history is a number of attempts, 0 or more, or a reference to a saved list")
    _vars(bad, file, step, shown, where, saved)
    if not isinstance(entries, dict) or not entries:
        bad.add(file, step, "call_one_of", f"{where}: call_one_of maps each module that can be chosen to its description and its save_as")
        return
    for name, entry in entries.items():
        what = f"{where}, {name}"
        if name not in project.declarations:
            hint = " (it is a tool of the setup; a module is expected)" if name in project.tools else ""
            bad.add(file, entries, name, f"{what}: this is not a module of the project{hint}")
        if not bad.keys(file, entry, what, ENTRY_KEYS, ("description", "save_as")):
            continue
        if not isinstance(entry.get("description", ""), str):
            bad.add(file, entry, "description", f"{what}: `description` is a text")
        if "save_as" in entry and (not isinstance(entry["save_as"], str) or not re.fullmatch(r"[A-Za-z_]\w*", entry["save_as"])):
            bad.add(file, entry, "save_as", f"{what}: save_as is a name")
        elif entry.get("save_as") == step["save_as"]:
            bad.add(file, entry, "save_as", f"{what}: its result would replace the choice, which is saved as {step['save_as']}")
        fixed = entry.get("with") or {}
        if not isinstance(fixed, dict):
            bad.add(file, entry, "with", f"{what}: `with` gives the arguments by name")
            fixed = {}
        _references(bad, file, entry, "with", fixed, what, saved)
        if name in project.declarations:
            known = sum(parameters_of(project.declarations[name]), ())
            for argument in fixed:
                if argument not in known:
                    bad.add(file, entry, "with", f"{what}: it has no argument {argument}; its arguments are {', '.join(known) or 'none'}")
        if "offer_if" in entry:
            _references(bad, file, entry, "offer_if", entry["offer_if"], what, saved)
            found = _whole(entry["offer_if"])
            if found is None or found[0] != "vars":
                bad.add(file, entry, "offer_if", f"{what}: offer_if is a reference to a saved true or false, \"{{vars.name.field}}\"")
        types = entry.get("errors", [])
        if not isinstance(types, list) or not all(isinstance(t, str) and ERROR_TYPE.fullmatch(t) for t in types):
            bad.add(file, entry, "errors", f"{what}: `errors` is a list of types of error, each a name of letters, digits and _")


def _whole(text: Any) -> tuple[str, tuple[str | int, ...]] | None:
    """`reference(text)`, or None for a text that is no reference or a wrong one (which `_references` reports)."""
    try:
        return reference(text)
    except Problem:
        return None


def _vars(bad: Any, file: Path, step: Any, shown: Any, where: str, saved: set[Any]) -> None:
    if not isinstance(shown, dict):
        bad.add(file, step, "vars", f"{where}: `vars` maps each saved value, or a part of one, to `value` or `name`")
        return
    paths: dict[Any, tuple[str | int, ...]] = {}
    for written, level in shown.items():
        if level not in LEVELS:
            bad.add(file, shown, written, f"{where}, vars: {written} is followed by `value` (it is passed) or `name` (only its name is)")
        if written == "*":
            if len(shown) > 1:
                bad.add(file, shown, written, f"{where}, vars: \"*\" stands for every saved name and is written alone")
            continue
        try:
            paths[written] = parse_path(written) if isinstance(written, str) else ()
        except Problem as problem:
            bad.add(file, shown, written, f"{where}, vars: {problem}")
            continue
        if not paths[written] or paths[written][0] not in saved:
            bad.add(file, shown, written, f"{where}, vars: no step of the workflow saves {written}")
    for written, path in paths.items():
        for other, outer in paths.items():
            if written != other and path[:len(outer)] == outer:
                bad.add(file, shown, written, f"{where}, vars: {written} is a part of {other}, which is listed too")


def _step(project: Any, bad: Any, file: Path, step: Any, where: str, saved: set[Any]) -> None:
    if isinstance(step, dict) and "call_one_of" in step:
        return _choice(project, bad, file, step, where, saved)
    if not bad.keys(file, step, f"{where}, a step", STEP_KEYS, ("call",)):
        return
    call, given = step["call"], step.get("with") or {}
    what = f"{where}, {call}"
    if not isinstance(given, dict):
        bad.add(file, step, "with", f"{what}: `with` gives the arguments by name")
        return
    _references(bad, file, step, "with", given, what, saved)
    if call in OPERATIONS:
        required, optional = OPERATIONS[call]
        if call.startswith("store.") and given.get("store") not in project.stores:
            bad.add(file, step, "with", f"{what}: the store {given.get('store')} is not declared in system.yaml")
        _written_parts(bad, file, step, given, call, what)
    elif call in project.declarations:
        required, optional = parameters_of(project.declarations[call])
    else:
        bad.add(file, step, "call", f"{what}: this is not a module of the project, nor an engine operation that is "
                                    f"written as a step")
        return
    for argument in given:
        if argument not in required + optional:
            bad.add(file, step, "with", f"{what}: it has no argument {argument}; its arguments are "
                                        f"{', '.join(required + optional) or 'none'}")
    for argument in required:
        if argument not in given:
            bad.add(file, step, "with" if "with" in step else "call", f"{what}: the argument {argument} is not given")


def _written_parts(bad: Any, file: Path, step: Any, given: dict[str, Any], call: str, what: str) -> None:
    """`path` of `get` and `fields` of `pick` are written in the file, never taken from a value: a value that selected
    the part would choose what is passed on, and the pre-run check could not follow it."""
    if call == "get" and "path" in given:
        path = given["path"]
        try:
            written = isinstance(path, str) and reference(path) is None
            parse_path(path) if written else None
        except Problem as problem:
            bad.add(file, step, "with", f"{what}: {problem}")
            return
        if not written:
            bad.add(file, step, "with", f"{what}: `path` is written in the file, as a.b[2]; a reference is not accepted there")
    if call == "pick" and "fields" in given:
        fields = given["fields"]
        if not isinstance(fields, list) or not all(isinstance(f, str) and "{" not in f for f in fields):
            bad.add(file, step, "with", f"{what}: `fields` is a list of names written in the file; a reference is not accepted there")


def _has_cycle(states: dict[str, Any], on_error: str | None, start: str) -> bool:
    """Whether a route can enter a state twice. An error raised in the state its own error route names ends the run
    (chaperone.engine), so that route is no cycle; a state with no step and no branch raises nothing."""
    seen: set[str] = set()
    stack: set[str] = set()

    def visit(name: str) -> bool:
        if name in stack:
            return True
        if name in seen or name not in states or not isinstance(states[name], dict):
            return False
        seen.add(name)
        stack.add(name)
        state = states[name]
        raises = bool(state.get("steps")) or isinstance(state.get("next"), dict)     # else no error can arise in it
        own = state.get("on_error") if isinstance(state.get("on_error"), str) else on_error
        routes = [own] if own and own != name else []
        nexts = [n for n in successors({"next": state.get("next")})]
        found = any(visit(n) for n in nexts + (routes if raises else []))
        stack.discard(name)
        return found
    return visit(start)
