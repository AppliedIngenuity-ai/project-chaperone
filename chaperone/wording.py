"""The sentences of an agent state (specification 2.12), read from the project's `wording.yaml`.

`notices` has one sentence for each kind of failure and for each reader: `chosen_by` (the module that chooses, usually
an LLM), `page` and `log`. `words` has the short texts the facts are built from; each is one text for every reader, or
one text for each. In a sentence, `{name}` is replaced by the fact of that name. This file says which facts each
sentence may use: `{call}` holds what the choosing module wrote, so no sentence for the page or the log may use it.

A missing sentence, a sentence of no known name, and a fact the sentence may not use, each make the project invalid.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from chaperone.yaml_lines import load_yaml

READERS = ("chosen_by", "page", "log")
PLACE = re.compile(r"\{([A-Za-z_]\w*)\}")

# kind of failure -> the facts every reader's sentence may use
NOTICES: dict[str, tuple[str, ...]] = {
    "refused": ("tool", "reason", "sources", "rule", "exception"),            # a rule forbids the call; it was not made
    "not_permitted": ("tool", "reason", "sources", "rule", "exception"),      # the same, and no arguments could be permitted
    "error": ("tool", "sources"),                                             # the call was made and failed
    "listed_error": ("tool", "sources", "error"),                             # the same; `errors` lists the error's type
    "no_choice": (),                                                          # the choosing module failed
    "choice_refused": (),                                                     # a rule refused asking for the choice, or acting on it
    "bad_condition": ("tool",), "nothing_offered": (), "too_long": ("reason",),
    "invalid_choice": (), "invalid_tool": (), "invalid_arguments": ("tool", "reason"),
    "no_such_value": ("tool", "reason"),
}
CHOICE_ERRORS = ("invalid_choice", "invalid_tool", "invalid_arguments", "no_such_value")      # the choice itself is not valid
MORE_FACTS = {                                               # (reader, kind) -> facts for that reader alone
    **{("chosen_by", kind): ("call",) for kind in ("refused", "not_permitted", "error", "listed_error", "invalid_tool",
                                                   "invalid_arguments", "no_such_value")},
    **{(reader, kind): ("error",) for reader in ("page", "log") for kind in ("error", "no_choice")},
    **{(reader, "choice_refused"): ("reason",) for reader in ("page", "log")},
}
# a word -> the facts it may use
WORDS: dict[str, tuple[str, ...]] = {
    # why a call was refused
    "lacks": ("argument", "source", "labels"), "lacks_in_part": ("argument", "source", "labels"),
    "carries": ("argument", "source", "labels"), "absent": ("argument",), "not_named": ("argument",),
    "forbidden": ("rule",), "either": (), "also": (),
    # where an argument came from
    "from_choice": (), "from_file": (), "from_saved": ("name",), "source": ("argument", "source", "labels"),
    # why a choice is not valid
    "missing": ("argument",), "unknown": (), "nested": ("argument",), "empty_inside": ("argument",), "no_value": ("argument",),
    "too_long": ("lengths", "limit"),
    # what is told at every turn: what a tool needs, and the labels of each saved value
    "needs": ("needs",), "argument_needs": ("argument", "condition"), "every_part": ("condition",),
    "carrying": ("labels",), "not_carrying": ("labels",), "must_not_give": ("argument",), "never": (),
    "labels": ("labels",), "labels_differ": ("labels",), "no_label": (),
}


class Wording:
    def __init__(self, data: Mapping[str, Any]) -> None:
        self._notices, self._words = data["notices"], data["words"]

    def notice(self, kind: str, reader: str, facts: Mapping[str, str]) -> str:
        return fill(self._notices[kind][reader], facts)

    def word(self, which: str, reader: str, /, **facts: str) -> str:
        text = self._words[which]
        return fill(text if isinstance(text, str) else text[reader], facts)


def fill(text: str, facts: Mapping[str, str]) -> str:
    """Each `{name}` replaced once by its fact: a fact that holds `{...}` is not read again."""
    return PLACE.sub(lambda found: facts.get(found.group(1), ""), text)


def load_wording(bad: Any, file: Path) -> Wording | None:
    """`wording.yaml`, required when a workflow has a step `call_one_of`. Problems are added to `bad`."""
    if not file.is_file():
        bad.add(file, None, None, "a workflow has a step `call_one_of`, which needs the file wording.yaml (specification 2.12). "
                                  "The file is missing.")
        return None
    data, before = load_yaml(file), len(bad.issues)
    if not bad.keys(file, data, "wording.yaml", ("notices", "words"), ("notices", "words")):
        return None
    if bad.keys(file, data.get("notices"), "wording.yaml, notices", tuple(NOTICES), tuple(NOTICES)):
        for kind, by_reader in data["notices"].items():
            if kind in NOTICES and bad.keys(file, by_reader, f"wording.yaml, {kind}", READERS, READERS):
                for reader in READERS:
                    _sentence(bad, file, by_reader, reader, f"{kind}, {reader}", NOTICES[kind] + MORE_FACTS.get((reader, kind), ()))
    if bad.keys(file, data.get("words"), "wording.yaml, words", tuple(WORDS), tuple(WORDS)):
        for name, text in data["words"].items():
            if name not in WORDS:
                continue
            if isinstance(text, dict):
                if bad.keys(file, text, f"wording.yaml, {name}", READERS, READERS):
                    for reader in READERS:
                        _sentence(bad, file, text, reader, f"{name}, {reader}", WORDS[name])
            else:
                _sentence(bad, file, data["words"], name, name, WORDS[name])
    return Wording(data) if len(bad.issues) == before else None


def _sentence(bad: Any, file: Path, node: Any, key: str, what: str, facts: tuple[str, ...]) -> None:
    text = node.get(key)
    if key in node and not isinstance(text, str):
        bad.add(file, node, key, f"wording.yaml, {what}: a text is expected")
    for used in PLACE.findall(text) if isinstance(text, str) else []:
        if used not in facts:
            bad.add(file, node, key, f"wording.yaml, {what}: {{{used}}} cannot be used here; "
                                     + (f"what can is {', '.join('{' + fact + '}' for fact in facts)}" if facts else "no fact can"))
