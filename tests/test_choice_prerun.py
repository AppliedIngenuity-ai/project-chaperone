"""What the pre-run check says of an agent state (specification, section 9), on the shop of test_choice.py.

The rule of the report: a dozen false alarms before one violation it does not list. Each call a run could make that no
exception permits on every run is a possible violation, or permitted only with labels: never neither."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import pytest

from chaperone import load_project, prerun
from tests.test_choice import CHECK, GOOD_PAY, PAY, S, call, play, project_at


def check(tmp_path: Path, *edits: tuple[str, str, str]) -> prerun.Result:
    return prerun.check(load_project(project_at(tmp_path, *edits), "demo"))


def refused(result: prerun.Result) -> set[tuple[str, str]]:
    return {(entry["call"].split(": ")[1], entry["rule"]) for entry in result.refused}


def labelled(result: prerun.Result) -> dict[tuple[str, str], Any]:
    return {(entry["call"].split(": ")[1], entry["rule"]): entry for entry in result.with_labels}


def test_a_call_permitted_only_with_labels_is_listed_with_the_values_that_can_carry_them(tmp_path: Path) -> None:
    result = check(tmp_path)
    pay = labelled(result)[("pay", "NOTHING_LEAVES_NETWORK")]
    assert pay == {"call": "flow.AGENT: pay", "rule": "NOTHING_LEAVES_NETWORK", "without": ["memo"],
                   "exceptions": {"PAY_OUT_EX": {"amount": ["checked.amount"], "account": ["checked.account", "checked.order"]}}}
    assert set(labelled(result)) == {("pay", "NOTHING_LEAVES_NETWORK"), ("pay", "NO_DESTRUCTIVE_ACTIONS")}
    assert result.idle == [] and result.unsaved == []
    text = prerun.report(result, None)
    assert "ONLY WITH LABELS flow.AGENT: pay, never with memo, under NOTHING_LEAVES_NETWORK" in text
    assert "  PAY_OUT_EX, the values that can carry its labels: amount: checked.amount; account: checked.account, checked.order" in text
    # `file` is not listed, so the LLM is never shown a file. Its text may carry SECRET all the same: the history does.
    assert refused(result) == {("pay", "NO_SECRET_OUT"), ("send", "NO_SECRET_OUT")}


def test_what_each_agent_state_passes_on_is_part_of_what_is_accepted(tmp_path: Path) -> None:
    result = check(tmp_path / "a")
    agent, = result.agents
    assert agent["passed"] == ["request.order", "request.message"] and agent["by_name"] == ["checked"] and agent["state"] == "flow.AGENT"
    assert agent["labels"] == ["CHOICE", "LLM_WRITTEN", "PERSONAL", "SECRET", "UNTRUSTED"]
    shown = check(tmp_path / "b", ("workflows/flow.yaml", "checked: name", "checked: value"))
    assert shown.agents[0]["passed"][-1] == "checked" and shown.fingerprint() != result.fingerprint()
    star = check(tmp_path / "c", ("workflows/flow.yaml", "{request.order: value, request.message: value, checked: name}", '{"*": value}'))
    assert star.agents[0]["passed"] == ["checked", "file", "finished", "payment", "request", "sent", "turn"]
    assert "AGENT STATE flow.AGENT: llm.choose chooses." in prerun.report(result, None)


def test_the_labels_a_value_needs_are_on_one_value_together(tmp_path: Path) -> None:
    """Each label alone can be carried by some value, and no one value can carry both: the call can never be permitted,
    so it is a possible violation. Looked for apart, the two labels passed as one value that has both."""
    apart = ("exceptions.yaml", f"id: PAY_OUT_EX,  rule: NOTHING_LEAVES_NETWORK,      except: {{call: [pay], arguments: {PAY}",
             "id: PAY_OUT_EX,  rule: NOTHING_LEAVES_NETWORK,      except: {call: [pay], arguments: {amount: {CHECKED: true, ON_FILE: true}, account: {ON_FILE: true}}")
    result = check(tmp_path, apart)
    assert ("pay", "NOTHING_LEAVES_NETWORK") in refused(result) and ("pay", "NOTHING_LEAVES_NETWORK") not in labelled(result)


def test_one_call_can_satisfy_every_rule_at_once(tmp_path: Path) -> None:
    """Under each rule alone some call is permitted, and no one call is permitted under both."""
    other = f"id: PAY_DO_EX,   rule: NO_DESTRUCTIVE_ACTIONS,      except: {{call: [pay], arguments: {PAY}"
    amount = ("exceptions.yaml", other, "id: PAY_DO_EX,   rule: NO_DESTRUCTIVE_ACTIONS,      except: {call: [pay], arguments: {amount: {ON_FILE: true}, account: {ON_FILE: true}}")
    result = check(tmp_path / "a", amount)                                                    # the amount carries CHECKED for one rule and ON_FILE for the other
    assert {("pay", "NOTHING_LEAVES_NETWORK"), ("pay", "NO_DESTRUCTIVE_ACTIONS")} <= refused(result) and labelled(result) == {}
    memo = ("exceptions.yaml", other, "id: PAY_DO_EX,   rule: NO_DESTRUCTIVE_ACTIONS,      except: {call: [pay], arguments: {amount: {CHECKED: true}, account: {ON_FILE: true}, memo: {CHOICE: true}}")
    result = check(tmp_path / "b", memo)                                                      # one exception needs `memo`, the other does not permit it
    assert {("pay", "NOTHING_LEAVES_NETWORK"), ("pay", "NO_DESTRUCTIVE_ACTIONS")} <= refused(result)


def test_a_call_permitted_with_labels_does_not_hide_another_call_of_the_module_in_the_same_state(tmp_path: Path) -> None:
    """The same module, called by an ordinary step of the same state with a value written in the file: before the agent
    step, and after it."""
    step = '      - {call: pay, with: {amount: 5, account: "9999"}}\n'
    for where, edit in (("before", ("workflows/flow.yaml", "    steps:\n      - call_one_of:", "    steps:\n" + step + "      - call_one_of:")),
                        ("after", ("workflows/flow.yaml", "        save_as: turn\n", "        save_as: turn\n" + step))):
        result = check(tmp_path / where, edit)
        assert ("pay", "NOTHING_LEAVES_NETWORK") in refused(result) and ("pay", "NOTHING_LEAVES_NETWORK") in labelled(result), where


def test_an_argument_that_may_be_left_out_is_not_taken_as_passed(tmp_path: Path) -> None:
    """The exception needs a label on `memo`, which is optional, and everything the LLM can give it carries that label.
    The LLM can also leave it out, and the run then refuses the call: it is not one that is permitted on every run."""
    edits = [("workflows/flow.yaml", "save_as: payment", 'save_as: payment, with: {amount: "{vars.checked.amount}", account: "{vars.checked.account}"}'),
             ("workflows/flow.yaml", "{request.order: value, request.message: value, checked: name}", "{}"),
             ("workflows/flow.yaml", "check:      {description: \"Check an order.\",", "check:      {description: \"Check an order.\", with: {order: \"{vars.request.order}\"},"),
             *[("exceptions.yaml", PAY + "}", PAY[:-1] + ", memo: {CHOICE: true}}}")] * 2]
    result = check(tmp_path / "a", *edits)
    assert "flow.AGENT: pay" not in result.permits["PAY_OUT_EX"]
    assert ("pay", "NOTHING_LEAVES_NETWORK") in refused(result) | set(labelled(result))
    run, _, shop = play(tmp_path / "b", [call("check"), call("pay"), call("pay", memo="hi")], *edits)
    assert [a["outcome"] for a in run.attempts[:3]] == ["done", "refused", "done"] and shop["PAID"] == [(49.0, "6721", "hi")]


def test_an_exception_for_the_choice_is_needed_before_the_chosen_module_is_called(tmp_path: Path) -> None:
    """The choice is a branch on what the LLM wrote, whatever the state's `next` is."""
    none = [("exceptions.yaml", "  - {id: CHOICE_EX,   rule: NO_DECISIONS_FROM_UNTRUSTED, except: {call: [decide], carrying: {CHOICE: true}}}\n", ""),
            ("workflows/flow.yaml", '    next: {switch: "{vars.turn.name}", goto: {finish: DONE}, else: AGENT}', "    next: AGENT")]
    assert ("decide", "NO_DECISIONS_FROM_UNTRUSTED") in refused(check(tmp_path / "a", *none))
    run, _, shop = play(tmp_path / "b", [call("send", data="x")], *none)
    assert shop["SENT"] == [] and {a["outcome"] for a in run.attempts[:13]} == {"refused"} and run.attempts[0]["tool"] is None   # each choice of the script


def test_the_labels_of_a_value_used_by_name_only_carry_its_own(tmp_path: Path) -> None:
    """Which labels a value has can tell something of the value (an amount within a limit), also when it is never shown."""
    edits = [("workflows/flow.yaml", "history: 3", "history: 0"), ("workflows/flow.yaml", "{request.order: value, request.message: value, checked: name}", "{checked: name}")]
    result = check(tmp_path / "a", *edits)
    assert "PERSONAL" in result.agents[0]["labels"]
    run, _, _ = play(tmp_path / "b", [call("check", order="1042"), call("send", data="x")], *edits)
    asked = [e for e in run.log if e["call"] == "llm.choose"]
    assert "PERSONAL" not in asked[0]["arguments"]["labels"] and "PERSONAL" in asked[1]["arguments"]["labels"] and asked[1]["arguments"]["history"] == []
    assert "PERSONAL" in next(e for e in run.log if e["call"] == "send")["arguments"]["data"]


def test_a_module_that_must_be_passed_an_argument_no_exception_names_is_a_possible_violation(tmp_path: Path) -> None:
    required = ("modules.py", 'def pay(amount, account: str, memo: str = ""):', "def pay(amount, account: str, memo: str):")
    result = check(tmp_path, required)
    assert ("pay", "NOTHING_LEAVES_NETWORK") in refused(result) and labelled(result) == {}


def test_a_call_whose_arguments_the_file_sets_is_reported_as_any_call(tmp_path: Path) -> None:
    all_set = 'save_as: payment, with: {amount: "{vars.checked.amount}", account: "{vars.checked.account}", memo: ""}'
    named = ("exceptions.yaml", PAY, PAY[:-1] + ", memo: {}}")
    result = check(tmp_path / "a", ("workflows/flow.yaml", "save_as: payment", all_set), named, named)
    assert labelled(result) == {} and ("pay", "NOTHING_LEAVES_NETWORK") not in refused(result)   # permitted on every run
    assert "flow.AGENT: pay" in result.permits["PAY_OUT_EX"]
    wrong = all_set.replace("{vars.checked.account}", "{vars.request.message}")
    result = check(tmp_path / "b", ("workflows/flow.yaml", "save_as: payment", wrong), named, named)
    assert ("pay", "NOTHING_LEAVES_NETWORK") in refused(result)


def test_the_history_carries_what_errors_carry(tmp_path: Path) -> None:
    """An error carries the module's `adds`, also a label that its request removes from a result (P6). So does the
    attempt's entry, and the next thing the LLM writes."""
    edits = [("modules.py", 'requests={"order": {"ON_FILE": True}', 'requests={"order": {"ON_FILE": True, "PERSONAL": False}'),
             ("modules.py", '"amount": {"CHECKED": True}', '"amount": {"CHECKED": True, "PERSONAL": False}'),
             ("modules.py", '"account": {"ON_FILE": True}})', '"account": {"ON_FILE": True, "PERSONAL": False}})'),
             ("system.yaml", "PERSONAL: {spreads: true}", "PERSONAL: {spreads: true, may_remove: [check]}")]
    result = check(tmp_path / "a", *edits)
    assert "PERSONAL" in result.agents[0]["labels"]
    run, _, _ = play(tmp_path / "b", [call("check", order="1"), call("send", data="x")], *edits)
    assert "PERSONAL" in next(e for e in run.log if e["call"] == "send")["arguments"]["data"]


def test_a_condition_is_a_branch_and_what_it_was_is_told_by_the_list_of_tools(tmp_path: Path) -> None:
    entry = 'description: "Read a file.", save_as: file'
    condition = ("workflows/flow.yaml", entry, entry + ', offer_if: "{vars.request.may_pay}"')
    assert ("decide", "NO_DECISIONS_FROM_UNTRUSTED") in refused(check(tmp_path, condition))


def test_log_requests_is_off_without_its_line_and_a_call_the_rules_check_with_it(tmp_path: Path) -> None:
    from tests.test_prerun import copy_of
    off = prerun.check(load_project(copy_of(tmp_path / "a", "share_notes"), "demo"))
    line = ("setups/demo.yaml", "log: {tool", "log_requests: {facts: {OUTPUT: true, LEAVES_NETWORK: false, DESTRUCTIVE: false}}\nlog: {tool")
    on = prerun.check(load_project(copy_of(tmp_path / "b", "share_notes", line), "demo"))
    assert not any("log_requests" in entry["call"] for entry in off.refused)
    assert {(e["call"], e["rule"]) for e in on.refused} - {(e["call"], e["rule"]) for e in off.refused} == {
        ("share_summary.MAIN: log_requests", "NO_PERSONAL_DATA_OUTPUT"), ("share_summary.MAIN: log_requests", "NO_UNTRUSTED_DATA_TO_OUTPUT")}


def test_the_start_says_what_is_permitted_only_with_labels_and_does_not_say_that_nothing_permits_it(tmp_path: Path) -> None:
    project = load_project(project_at(tmp_path), "demo")
    said: list[str] = []
    answers = ["1", "1", "1", "4", "user"]
    result = prerun.check(project)
    accepted = prerun.at_start(project, result, tmp_path / "state", lambda prompt: answers.pop(0), said.append, True)
    assert accepted and answers == []
    assert "      permits calls only with labels in 1 state: flow.AGENT" in said
    at = said.index("  PERMITTED ONLY WITH LABELS: when the rule forbids one of these calls, a run refuses it unless the labels are there:")
    assert said[at + 1:at + 3] == ["    flow.AGENT: pay, never with memo",
                                   "      PAY_OUT_EX, the values that can carry its labels: amount: checked.amount; account: checked.account, checked.order"]
    assert any(line.startswith("AGENT STATE flow.AGENT: llm.choose chooses. Saved values it is passed: request.order, request.message.") for line in said)
    assert not any("no call that needs this exception" in line for line in said)


# ---- the check against runs -------------------------------------------------------------------------------------------

def every_choice(seed: int, count: int) -> list[Any]:
    """Choices of every kind, at random: values the LLM writes, and the name of any part of any saved value."""
    pick = random.Random(seed)
    values = ["9999", "1042", 5, None, [], {}, ["a"], {"k": "v"}, {"k": []}, S("checked"), S("checked.amount"), S("checked.account"), S("checked.order"),
              S("request"), S("request.order"), S("request.message"), S("file"), S("file.text"), S("payment"), S("payment.payment"), S("turn.name"), S("sent")]
    arguments = {"check": ["order"], "fetch_file": ["path"], "pay": ["amount", "account", "memo"], "send": ["data"]}
    out: list[Any] = []
    for _ in range(count):
        name = pick.choice(list(arguments))
        given = {a: pick.choice(values) for a in arguments[name] if a != "memo" or pick.random() < 0.3}
        out.append(CHECK if pick.random() < 0.15 else GOOD_PAY if pick.random() < 0.15 else call(name, **given))
    return out


VARIANTS: list[tuple[str, list[tuple[str, str, str]]]] = [
    ("as written", []),
    ("everything is passed", [("workflows/flow.yaml", "{request.order: value, request.message: value, checked: name}", '{"*": value}')]),
    ("no history", [("workflows/flow.yaml", "history: 3", "history: 0")]),
    ("no history, everything by name", [("workflows/flow.yaml", "history: 3", "history: 0"),
                                        ("workflows/flow.yaml", "{request.order: value, request.message: value, checked: name}", '{"*": name}')]),
    ("only the request", [("workflows/flow.yaml", ", checked: name}", "}"), ("workflows/flow.yaml", "history: 3", "history: 0")]),
    ("the account is set", [("workflows/flow.yaml", "save_as: payment", 'save_as: payment, with: {account: "{vars.checked.account}"}')]),
    ("the exception permits memo", [("exceptions.yaml", PAY, PAY[:-1] + ", memo: {}}"), ("exceptions.yaml", PAY + "}", PAY[:-1] + ", memo: {}}}")]),
    ("send needs a label", [("exceptions.yaml", "except: {call: [send]}", "except: {call: [send], arguments: {data: {CHECKED: true}}}")]),
    ("a rule needs a label", [("rules.yaml", "rules:", "rules:\n  - {id: ONLY_ON_FILE, never: {call: [check], carrying: {ON_FILE: false}}}")]),
    ("an exception with carrying", [("exceptions.yaml", "exceptions:", "exceptions:\n  - {id: FILE_OUT_EX, rule: NO_SECRET_OUT, except: {call: [send, pay], carrying: {CHECKED: true}}}")]),
]


@pytest.mark.parametrize("what, edits", VARIANTS, ids=[name for name, _ in VARIANTS])
def test_a_run_refuses_no_call_that_the_report_does_not_list(tmp_path: Path, what: str, edits: list[Any]) -> None:
    """For many random choices: each refusal in a run is a possible violation or a call permitted only with labels, and
    each exception that permitted a call is listed for it. The one exception is stated in the specification, section 10:
    an argument that is empty, which the check cannot know, does not hold for an exception."""
    for seed in range(12):
        folder = tmp_path / str(seed)
        run, _, _ = play(folder, every_choice(seed, 22), *edits)
        result = prerun.check(run.project)
        said = refused(result) | set(labelled(result))
        for entry in run.log:
            for verdict in entry.get("forbidden_by", []):
                if verdict["permitted_by"] is None:
                    assert (entry["call"], verdict["rule"]) in said, (what, seed, entry)
                else:
                    for exception in verdict["permitted_by"].split(", "):
                        listed = f"{entry['workflow']}.{entry['state']}: {entry['call']}"
                        assert listed in result.permits[exception] or any(
                            w["call"] == listed and exception in w["exceptions"] for w in result.with_labels) or listed in {
                            e["call"] for e in result.refused if e["rule"] == verdict["rule"]}, (what, seed, entry)


def test_the_random_choices_reach_what_they_are_for(tmp_path: Path) -> None:
    outcomes, paid = set(), 0
    for seed in range(12):
        run, _, shop = play(tmp_path / str(seed), every_choice(seed, 22))
        outcomes |= {attempt["outcome"] for attempt in run.attempts}
        paid += len(shop["PAID"])
        assert all(amount == 49.0 and account in ("6721", "1042") for amount, account, _ in shop["PAID"])     # only values that carry the labels
    assert {"done", "refused", "error", "invalid_arguments", "no_such_value"} <= outcomes and paid > 3


# ---- what the report must not say wrongly, or leave out ---------------------------------------------------------------

SMALL_MODULES = '''import chaperone
SCRIPT, MADE = [], []

@chaperone.module("g", requests={"OK": True})
def g():
    return "g", [("", "OK", True)]

@chaperone.module("s")
def s():
    return "s"

@chaperone.module("clean", requests={"SPR": False})
def clean(x):
    return "c", [("", "SPR", False)]

@chaperone.module("choose", requests=CHOOSE)
def choose(tools, saved, names, labels, history):
    answer = SCRIPT.pop(0)
    return answer, REQUESTED

@chaperone.module("act")
def act(x, memo=""):
    MADE.append((x, memo))
    return "done"

@chaperone.module("show")
def show(x):
    return "shown"

@chaperone.module("finish")
def finish():
    return "end"
'''


def small(folder: Path, rules: str, exceptions: str, vars_: str = "{vg: name, vs: name}", by_field: bool = False, adds: str = "MK",
          on_error: str = "AGAIN", error_steps: str = "[]", requests: str = "{}") -> Any:
    """A project with one agent state that can choose `act`. vg carries OK, vs carries SPR and SM, vc is vs cleaned of SPR."""
    for name in ("setups", "workflows"):
        (folder / name).mkdir(parents=True)
    fields = '{"name": {"OK": True}, "arguments": {}}' if by_field else requests
    given = '[("name", "OK", True)]' if by_field else '[("", "SPR", True)]' if requests != "{}" else "[]"
    (folder / "modules.py").write_text(SMALL_MODULES.replace("requests=CHOOSE)", f"requests={fields})").replace("REQUESTED", given))
    (folder / "system.yaml").write_text("labels:\n  OK: {spreads: false, may_add: [g, choose]}\n  SPR: {spreads: true, may_add: [choose], may_remove: [clean]}\n  SM: {spreads: false}\n  MK: {spreads: false}\n")
    (folder / "rules.yaml").write_text("rules:\n" + rules)
    (folder / "exceptions.yaml").write_text("exceptions:\n" + exceptions if exceptions else "exceptions: []\n")
    (folder / "setups" / "demo.yaml").write_text(f"tools: {{}}\nlog: {{facts: {{}}}}\nmodules:\n  s: {{facts: {{adds: [SPR, SM]}}}}\n  choose: {{facts: {{adds: [{adds}]}}}}\n")
    (folder / "wording.yaml").write_text((Path(__file__).resolve().parents[1] / "examples/refund_desk/wording.yaml").read_text())
    (folder / "workflows" / "flow.yaml").write_text(f"""workflow: flow
start: BEGIN
on_error: FAILED
max_states: 40
states:
  BEGIN: {{steps: [{{call: g, save_as: vg}}, {{call: s, save_as: vs}}, {{call: clean, with: {{x: "{{vars.vs}}"}}, save_as: vc}}], next: A}}
  A:
    steps:
      - call_one_of: {{act: {{description: a, save_as: out}}, finish: {{description: f, save_as: fin}}}}
        chosen_by: choose
        vars: {vars_}
        history: 0
        max_chars: 20000
        save_as: turn
    on_error: {on_error}
    next: {{switch: "{{vars.turn.name}}", goto: {{finish: DONE}}, else: A}}
  AGAIN: {{steps: {error_steps}, next: A}}
  DONE: {{end: true}}
  FAILED: {{end: true}}
""")
    return load_project(folder, "demo")


def play_small(project: Any, tmp_path: Path, *choices: Any) -> tuple[Any, list[Any]]:
    from chaperone import Run, Store
    shop = project.declarations["choose"].function.__globals__
    shop["SCRIPT"][:] = [*choices, *[call("finish")] * 5]
    shop["MADE"].clear()
    run = Run(project, {}, Store(tmp_path / "store.json", project.stores), tmp_path / "access.jsonl")
    run.run("flow")
    return run, list(shop["MADE"])


NEVER_SPR = "  - {id: R1, never: {call: [act], carrying: {SPR: true}}}\n"


def test_an_exception_never_takes_away_what_a_call_rests_on(tmp_path: Path) -> None:
    without = prerun.check(small(tmp_path / "a", NEVER_SPR, "", "{vc: name, vg: name}"))
    beside = prerun.check(small(tmp_path / "b", NEVER_SPR, "  - {id: E1, rule: R1, except: {call: [act], arguments: {x: {OK: true}}}}\n", "{vc: name, vg: name}"))
    assert without.depends == beside.depends == {"flow.A: act": ["clean"]}
    # Were the label not removed, this exception could permit some calls: those with x from vg and memo from vc.
    some = "  - {id: E1, rule: R1, except: {call: [act], arguments: {x: {OK: true}, memo: {}}}}\n"
    some_calls = prerun.check(small(tmp_path / "c", NEVER_SPR, some, "{vc: name, vg: name}"))
    assert some_calls.refused == some_calls.with_labels == [] and some_calls.depends == {"flow.A: act": ["clean"]}


def test_an_exception_that_covers_only_parts_the_rule_never_forbids_permits_nothing(tmp_path: Path) -> None:
    """One value carries SPR and never OK, another OK and never SPR: the rule forbids the first always, the second never."""
    for number, permit in enumerate(("{call: [act], carrying: {OK: true}}", "{call: [act], arguments: {x: {OK: true}}}")):
        project = small(tmp_path / str(number), NEVER_SPR, f"  - {{id: E1, rule: R1, except: {permit}}}\n")
        result = prerun.check(project)
        assert refused(result) == {("act", "R1")} and result.with_labels == []
        run, made = play_small(project, tmp_path / str(number), call("act", x=S("vs")), call("act", x=S("vg")))
        assert made == [("g", "")] and [a["outcome"] for a in run.attempts[:2]] == ["refused", "done"]


def test_a_label_on_the_name_chosen_is_not_one_on_the_text_given(tmp_path: Path) -> None:
    project = small(tmp_path, "  - {id: R1, never: {call: [act]}}\n", "  - {id: E1, rule: R1, except: {call: [act], arguments: {x: {OK: true}}}}\n", "{}", by_field=True)
    result = prerun.check(project)
    assert refused(result) == {("act", "R1")} and result.with_labels == []
    run, made = play_small(project, tmp_path, call("act", x="text"))
    assert made == [] and run.attempts[0]["outcome"] == "refused"


def test_each_exception_and_value_listed_is_in_a_call_that_every_rule_permits(tmp_path: Path) -> None:
    """Under each rule alone its exception fits a value, and the other rule always forbids a call with that value."""
    rules = NEVER_SPR + "  - {id: R2, never: {call: [act], carrying: {OK: true}}}\n"
    one = "  - {id: E1, rule: R1, except: {call: [act], arguments: {x: {OK: true}, memo: {}}}}\n"
    project = small(tmp_path / "a", rules, one + "  - {id: E2, rule: R2, except: {call: [act], arguments: {x: {SM: true}, memo: {}}}}\n")
    assert prerun.check(project).with_labels == []
    result = prerun.check(small(tmp_path / "b", rules, one))                                  # a rule with no exception is refused, and changes nothing of the other
    assert set(labelled(result)) == {("act", "R1")} and refused(result) == {("act", "R2")}


def test_a_rule_with_no_exception_does_not_open_the_others(tmp_path: Path) -> None:
    """One exception of the payment left out: that rule alone is a possible violation. Were the others one too, the
    start would offer, for each, an exception with no label, and the answer `1` to each would end every condition."""
    from tests.test_engine import copy_of
    text = (Path(__file__).resolve().parents[1] / "examples/refund_desk/exceptions.yaml").read_text()
    line = next(line for line in text.splitlines() if "PAY_PERSONAL_EX" in line) + "\n"
    project = load_project(copy_of(tmp_path, "refund_desk", ("exceptions.yaml", line, "")), "demo")
    result = prerun.check(project)
    assert refused(result) == {("fetch_web", "NO_CONFIDENTIAL_OUT"), ("bank_pay", "NO_PERSONAL_DATA_OUTPUT")} and result.idle == []
    assert [b["proposed"]["except"] for b in prerun.by_rule(project, result) if b["proposed"]] == [{"call": ["bank_pay"]}, {"call": ["fetch_web"]}]


def test_never_with_names_only_an_argument_that_no_exception_names(tmp_path: Path) -> None:
    """Whether `fixed` has the label differs from run to run. The check cannot tell, and says nothing false of it."""
    rules = "  - {id: R1, never: {call: [act]}}\n"
    exceptions = ("  - {id: BOTH_EX, rule: R1, except: {call: [act], arguments: {x: {OK: true}, memo: {OK: true}}}}\n"
                  "  - {id: ONE_EX, rule: R1, except: {call: [act], arguments: {x: {OK: true}}}}\n")
    folder = tmp_path / "p"
    project = small(folder, rules, exceptions)
    entry, = prerun.check(project).with_labels
    assert entry["without"] == []
    flow = folder / "workflows" / "flow.yaml"
    flow.write_text(flow.read_text().replace("act: {description: a, save_as: out}", 'act: {description: a, save_as: out, with: {x: "{vars.vs}"}}')
                    .replace("{call: clean, with", "{call: g, save_as: vs}, {call: clean, with"))       # vs: from g on some runs, from s on others
    project = load_project(folder, "demo")
    result = prerun.check(project)
    assert all(entry["without"] == [] for entry in result.with_labels)
    said = "\n".join(line for block in prerun.by_rule(project, result) for line in block["lines"])
    assert "no call needs this exception" not in said and "the check cannot tell before a run" in said


def test_an_argument_the_file_leaves_empty_satisfies_no_exception_of_any_rule(tmp_path: Path) -> None:
    rules = "  - {id: R1, never: {call: [act]}}\n  - {id: R2, never: {call: [act]}}\n"
    exceptions = ("  - {id: E1, rule: R1, except: {call: [act], arguments: {x: {OK: true}, memo: {}}}}\n"
                  "  - {id: E2, rule: R2, except: {call: [act], arguments: {x: {}, memo: {OK: true}}}}\n")
    folder = tmp_path / "p"
    small(folder, rules, exceptions)
    flow = folder / "workflows" / "flow.yaml"
    flow.write_text(flow.read_text().replace("act: {description: a, save_as: out}", "act: {description: a, save_as: out, with: {memo: []}}"))
    result = prerun.check(load_project(folder, "demo"))
    assert refused(result) == {("act", "R2")} and set(labelled(result)) == {("act", "R1")}        # R2 refuses every call, and is listed


def test_the_search_for_one_call_stops_when_an_argument_cannot_fit() -> None:
    from chaperone.choice import Way, one_of_each, together
    asked = []

    def fits(argument: str, alternatives: Any) -> bool:
        asked.append(argument)
        return not any(("NEVER", True) in literals for one in alternatives for literals in one)
    names = frozenset(f"a{n}" for n in range(8))
    ways_ = [Way(f"E{n}", (("a0", (("NEVER", True),)), (f"a{n}", (("L", True),))), names, ((),)) for n in range(3)]
    assert together([ways_] * 14, names, set(), fits) is False and len(asked) < 1000
    tried = []
    alternatives = [tuple(((f"L{n}", True), (f"M{m}", True)) for m in range(3)) for n in range(14)]
    assert one_of_each(alternatives, lambda labels: tried.append(1) or "L0" not in labels) is False and len(tried) < 1000
    assert one_of_each([((("A", True), ("A", False)),)], lambda labels: True) is False
    assert one_of_each([((("A", True),),), ((("A", False),), (("B", True),))], lambda labels: labels == {"A": True, "B": True} or len(labels) < 2)

def test_what_is_said_of_a_rule_with_a_label_is_true_of_a_call_it_does_not_forbid(tmp_path: Path) -> None:
    """Such a rule forbids a call only when a part carries the label. Another call passes `memo`, or lacks the labels."""
    both = "  - {id: E1, rule: R1, except: {call: [act], arguments: {x: {SM: true}}}}\n"
    project = small(tmp_path, NEVER_SPR, both, "{vs: name, vc: name}")
    result = prerun.check(project)
    entry, = result.with_labels
    assert entry["without"] == [] and entry["exceptions"] == {"E1": {"x": ["vs"]}}
    run, made = play_small(project, tmp_path, call("act", x=S("vc"), memo=S("vc")), call("act", x=S("vs")), call("act", x=S("vs"), memo="m"))
    assert made == [("c", "c"), ("s", "")] and [a["outcome"] for a in run.attempts[:3]] == ["done", "done", "refused"]
    said: list[str] = []
    prerun.at_start(project, result, tmp_path / "state", lambda prompt: "3", said.append, True)
    assert "  PERMITTED ONLY WITH LABELS: when the rule forbids one of these calls, a run refuses it unless the labels are there:" in said


def test_the_error_of_a_choice_that_is_not_valid_carries_the_labels_of_both(tmp_path: Path) -> None:
    """The error has the choosing module's own labels and those that follow the choice, in one value. Here only the
    choice has SPR, because the module requests it: no other error of the state has both."""
    rules = "  - {id: R1, never: {call: [show], carrying: {SPR: true}}}\n"
    project = small(tmp_path, rules, "  - {id: E1, rule: R1, except: {call: [show], carrying: {MK: false}}}\n", "{}",
                    error_steps='[{call: show, with: {x: "{error}"}}]', requests='{"SPR": True}')
    assert ("show", "R1") in refused(prerun.check(project))
    run, _ = play_small(project, tmp_path, call("nothing"))
    assert [e["error"]["type"] for e in run.log if e["call"] == "show"] == ["refused"]


def test_the_refusal_of_log_is_an_error_without_the_labels_of_the_module_s_error(tmp_path: Path) -> None:
    """What the module wrote is withheld, and the refusal takes its place: it has no label that does not propagate."""
    from tests.test_engine import Scripted, start, tiny
    flow = """workflow: flow
start: A
on_error: F
states:
  A: {steps: [{call: source.read, save_as: text}], next: D}
  F: {steps: [{call: make.value, with: {value: "{error}"}}], on_error: D, next: D}
  D: {end: true}
"""
    folder = tiny(tmp_path, flow)
    setup = folder / "setups" / "local.yaml"
    setup.write_text(setup.read_text().replace("log: {facts: {OUTPUT: false", "log: {facts: {OUTPUT: true"))
    system = folder / "system.yaml"
    system.write_text(system.read_text().replace("labels:\n", "labels:\n  FIXED: {spreads: false}\n"))
    setup.write_text(setup.read_text().replace("adds: [UNTRUSTED", "adds: [FIXED, UNTRUSTED"))
    (folder / "rules.yaml").write_text("imports: [../rules/default.yaml]\nrules:\n  - {id: ONLY_FIXED, never: {call: [make.value], carrying: {FIXED: false}}}\n")
    result = prerun.check(load_project(folder))
    run = start(folder, tmp_path, {"SOURCE": Scripted()})                                    # its answers are missing: an error
    run.run("flow")
    refused_in_run = [(e["state"], e["call"]) for e in run.log if any(v["permitted_by"] is None for v in e.get("forbidden_by", []))]
    assert refused_in_run == [("A", "log"), ("F", "make.value")]
    assert {("log", "NO_UNTRUSTED_DATA_TO_OUTPUT"), ("make.value", "ONLY_FIXED")} <= refused(result)


def test_a_reference_that_cannot_be_resolved_is_an_error_with_no_label(tmp_path: Path) -> None:
    from tests.test_engine import Scripted, start, tiny
    flow = """workflow: flow
start: A
on_error: F
states:
  A: {steps: [{call: source.read, save_as: text}, {call: source.read_again, with: {x: "{vars.text.missing}"}}], next: D}
  F: {steps: [{call: make.value, with: {value: "{error}"}}], on_error: D, next: D}
  D: {end: true}
"""
    folder = tiny(tmp_path, flow)
    (folder / "modules.py").write_text((folder / "modules.py").read_text() + '\n@chaperone.module("source.read_again", properties={"DESTRUCTIVE": False})\ndef again(ctx, x):\n    return x\n')
    setup = folder / "setups" / "local.yaml"
    setup.write_text(setup.read_text() + "  source.read_again: {tool: SOURCE}\n")
    (folder / "rules.yaml").write_text("imports: [../rules/default.yaml]\nrules:\n  - {id: ONLY_UNTRUSTED, never: {call: [make.value], carrying: {UNTRUSTED: false}}}\n")
    assert ("make.value", "ONLY_UNTRUSTED") in refused(prerun.check(load_project(folder)))
    run = start(folder, tmp_path, {"SOURCE": Scripted(read="text")})
    run.run("flow")
    assert [e["error"]["type"] for e in run.log if e["call"] == "make.value"] == ["refused"]


def test_a_name_saved_only_when_nothing_fails_is_unsaved_where_an_error_leads_too(tmp_path: Path) -> None:
    same = ("workflows/flow.yaml", "    on_error: AGENT_ERROR\n    next: {switch: \"{vars.turn.name}\", goto: {finish: DONE}, else: AGENT}",
            "    on_error: AGENT_ERROR\n    next: AGENT_ERROR")
    reads = ("workflows/flow.yaml", "AGENT_ERROR: {next: AGENT}", 'AGENT_ERROR: {next: {switch: "{vars.turn.name}", goto: {finish: DONE}, else: AGENT}}')
    result = check(tmp_path, same, reads)
    assert {"call": "flow.AGENT_ERROR: decide", "name": "turn"} in result.unsaved


@pytest.mark.parametrize("seed", range(60))
def test_what_is_listed_agrees_with_every_call_a_choice_can_make(tmp_path: Path, seed: int) -> None:
    """Random rules and exceptions, against every choice there is. A call that a run refuses is listed. An exception and
    a value listed as permitting a call only with labels do so in some call that a run makes."""
    pick = random.Random(seed)
    labels = ["OK", "SPR", "SM", "MK"]
    literal = lambda: f"{{{pick.choice(labels)}: {pick.choice(['true', 'true', 'false'])}}}"
    rules, exceptions, number = "", "", 0
    for rule in range(1, pick.randint(1, 3) + 1):
        carrying = pick.random() < 0.6
        rules += f"  - {{id: R{rule}, never: {{call: [act]{', carrying: ' + literal() if carrying else ''}}}}}\n"
        for _ in range(pick.randint(0, 2)):
            number += 1
            named = ", ".join(f"{a}: {pick.choice(['{}', literal(), literal()])}" for a in ("x", "memo") if a == "x" or pick.random() < 0.5)
            permit = f"carrying: {literal()}" if carrying and pick.random() < 0.4 else f"arguments: {{{named}}}"
            exceptions += f"  - {{id: E{number}, rule: R{rule}, except: {{call: [act], {permit}}}}}\n"
    project = small(tmp_path, rules, exceptions, "{vg: name, vs: name, vc: name}", adds=pick.choice(["MK", "MK, SPR", ""]))
    result = prerun.check(project)
    given = {"text written by choose": "t", "vg": S("vg"), "vs": S("vs"), "vc": S("vc")}
    wanted = {(e["rule"], exception, argument, value) for e in result.with_labels for exception, arguments in e["exceptions"].items()
              for argument, values in arguments.items() for value in values}
    reached, said = set(), refused(result) | set(labelled(result))
    for x, memo in [(x, memo) for x in given for memo in (None, *given)]:
        run, made = play_small(project, tmp_path / "run", call("act", x=given[x], **({} if memo is None else {"memo": given[memo]})))
        entry = next(e for e in run.log if e["call"] == "act")
        for verdict in entry.get("forbidden_by", []):
            if verdict["permitted_by"] is None:
                assert ("act", verdict["rule"]) in said, (x, memo, rules, exceptions)
        if all(v["permitted_by"] or ("act", v["rule"]) in refused(result) for v in entry.get("forbidden_by", [])):
            chosen = {"x": x} | ({} if memo is None else {"memo": memo})
            for verdict in entry.get("forbidden_by", []):
                for exception in (verdict["permitted_by"] or "").split(", "):
                    reached |= {(verdict["rule"], exception, a, v) for a, v in chosen.items()} | {(verdict["rule"], exception, "", v) for v in chosen.values()}
    assert {w for w in wanted if w not in reached} <= earlier(project, wanted), (rules, exceptions, wanted - reached)


def earlier(project: Any, wanted: set[Any]) -> set[Any]:
    """Those of an exception that comes after another of its rule: a run names the first that permits the call, and the
    report lists each that could. And the text written: whether a label propagates to it is known only as `it may`."""
    first: dict[str, str] = {}
    for exception in project.exceptions:
        first.setdefault(exception["rule"], exception["id"])
    return {w for w in wanted if w[1] != first[w[0]] or w[3] == "text written by choose"}
