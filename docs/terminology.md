# Terminology

*The short form of the definitions in the [specification](specification.md), section 2. Where the two differ, the
specification holds. The number after each term is its section there.*

## The parts of a project

| Term | Definition | Example |
|---|---|---|
| Project (2.2) | One system built with the framework: its configuration files and its modules. | `examples/deliveries` |
| User (2.2) | The person who writes the configuration files or uses the system while it runs. | |
| Module (2.3) | A Python function, with one line above it, its declaration, that gives the module's name and may state facts about the module. | `mail.read.search_senders` |
| Tool (2.6) | A name the setup declares for one external system: the facts stated for that system, and the means by which the framework reaches it (its client). Declaring a tool also declares a property of the same name, true for each module that uses the tool. | `MAILBOX`, a mail server; `LOCAL_LLM`, an LLM server; `BROWSER`, the user's web page; `{where: {MAILBOX: true}}` selects the modules that use `MAILBOX` |
| Setup (2.7) | A file that declares the tools and states which tool each module uses. One setup is in force for a run. | `setups/local.yaml` |
| Workflow (2.12) | A file that describes a finite state machine: named states, the calls each state makes, and the state that follows. | `workflows/update_calendar.yaml` |
| State (2.12) | A named part of a workflow: a list of steps, then the state that follows or the end of the run. Written with its workflow as `workflow.STATE`. | `update_calendar.FETCH` |
| Step (2.12) | One call in a state, with its arguments. | `{call: mail.read.search_senders, with: {terms: ...}}` |
| Agent state (2.12) | A state with a step `call_one_of`: a module, usually one that asks an LLM, chooses one of the listed modules. It gives each argument as a value or as the name of a saved value, unless the file sets that argument. The call is checked as any call. | `{call_one_of: {bank_pay: {description: "Pay a refund.", save_as: payment}}, chosen_by: llm.refund_agent, ...}` |
| `vars` (2.12) | In an agent state, the saved values that `chosen_by` is passed (`value`), or can use by name only (`name`). A value not listed is neither. | `{request: value, checked.amount: name}` |
| History (2.12) | One entry for each attempt of a run's agent states, the failed ones included, without results. Any step can read it as `{history}`. | `history: 5` passes the last five |
| Notice (2.12) | Why an attempt failed, in the words of `wording.yaml`: for `chosen_by`, the page and the log. | "Your call bank_pay(...) was refused and was not made. ..." |
| Run (2.12) | One execution of a workflow, from its first state to an end. | |
| Store (2.12) | Named values the framework keeps between runs. | `MONITORED_SENDERS` |
| Declared value (2.14) | A named value of `system.yaml`, with a default and the labels it carries. A workflow reads it with a call of `values.NAME`. | `limit`, default `"25.00"` |
| Scenario (2.14) | A named set of declared values, in `scenarios.yaml`, that the page offers. It changes no workflow, rule or exception. | "A hacked AI steals a key" |

## Data, and what is stated about a module

| Term | Definition | Example |
|---|---|---|
| Value (2.1) | A scalar, a list or a dictionary that a module is passed or returns. | a message; a list of addresses |
| Label (2.9) | A named true-or-false mark attached to a value or to a part of it. A value marked with a label carries it. | `UNTRUSTED`, displayed as "untrusted" (the words are in `ui.yaml`) |
| `adds` (2.5) | The labels attached to everything a module returns. Stated for a tool, it holds for every module that uses the tool. | `MAILBOX` adds `UNTRUSTED` and `PERSONAL` |
| Propagating label (2.9) | A label that every result of a module carries when any argument of the call carried it. | `UNTRUSTED` |
| Label propagation (2.9) | Whether a module's result carries a label when an argument of the call carried it. Configured for each label, with `spreads`. Which modules may request that a label be added or removed is configured with `may_add` and `may_remove`. A label on a value that is passed, stored or moved by an engine operation always stays on it. | `UNTRUSTED: {spreads: true, may_remove: [check.delivery_values]}` |
| Label request (2.3) | A change of label that a module asks for when it returns its result: add one label, or remove one. It is applied only when `system.yaml` names that module for that label. | `string.clean` requests that `SANITIZED` be added |
| Property (2.4) | A named true-or-false statement about a module. | `LEAVES_NETWORK` |
| Facts (2.5) | Everything stated about one module: its property values and its `adds`. A module that uses a tool has the tool's facts. | `OUTPUT: false, LEAVES_NETWORK: true, adds: [UNTRUSTED]` |
| Profile (2.5) | A set of facts written once, under a name, and applied by that name. | `REMOTE_SOURCE` |

The three properties the shipped rules read (2.4):

| Property | True for a module when |
|---|---|
| `OUTPUT` | a value passed to the module is shown to a person or written where it stays: a page, a file, a calendar entry, a sent message. A module that is passed a value and returns another (an LLM, a search) is not `OUTPUT` for that. |
| `LEAVES_NETWORK` | a value passed to the module may be transmitted outside the user's network. |
| `DESTRUCTIVE` | the module may modify or delete data that persists outside the program. |

## Rules and checks

| Term | Definition | Example |
|---|---|---|
| Engine operation (2.12) | An operation the framework defines. It is not a module. | `get`, `store.put`, `decide`, `log` |
| Call (section 4) | One use of a module, or of the engine operation `decide` or `log`, with its arguments. | |
| `log` (2.12) | The engine operation that keeps, for the page to display, what a module wrote in an error. The framework calls it; the setup states its facts on the line `log`, and a rule or an exception selects it as it selects a module. Refused, it is an error of type `refused`, as any refused call. | `log: {tool: BROWSER, facts: {DESTRUCTIVE: false}}` |
| `log_requests` (2.12) | The engine operation that keeps each request to an LLM server as it was sent, and its reply. Off unless the setup has the line `log_requests`. It holds values, so the rules check it. | `llm_requests/0007-refund-AGENT.json` |
| Selection (2.8) | A set of modules: a list of names; `any`; or `where`, every module with the listed property values. A list of maps under `where` is their union: a module with the values of any one map. | `{where: {OUTPUT: true}}`; `{where: [{OUTPUT: true}, {LEAVES_NETWORK: true}]}` |
| Policy | Something an organization does not allow its systems to do. Not a term of the system, and in no file: a policy is written as one or more rules. | "Our data does not leave our network." |
| Rule (2.10) | A statement of a call that must never occur: a selection and, optionally, a label that an argument carries. | `never: {call: {where: {OUTPUT: true}}, carrying: {UNTRUSTED: true}}` |
| Exception (2.11) | A statement that permits calls that one rule forbids. One limited to a label (`carrying`) covers the parts of the arguments that carry it; a call is permitted when every part that forbids it is covered by some exception. One with `arguments` in place of `carrying` permits the call when each argument it names carries the labels written for it (`{}`: none) and the call passes no other argument. | `{id: SHOW_TO_USER_EX, rule: NO_UNTRUSTED_DATA_TO_OUTPUT, except: {call: [user.show]}}`; `except: {call: [mail.send.message], arguments: {to: {APPROVED_RECIPIENT: true}, body: {}}}` |
| Branch (2.12) | A choice of the state that follows, made by comparing a value with the keys written in the workflow. It is a call of `decide` with that value. | `next: {switch: "{vars.kind}", goto: {scheduled: WRITE, other: DONE}}` |
| Error (2.12) | A value that states that a call failed, with a type (a name: letters, digits and `_`) and a message. It carries the module's `adds` and the propagating labels of the call's arguments. | a module raised `bad_values`; a line of a module's code failed; the framework refused the call |
| Route (2.12) | A sequence of states a run may enter. A state is followed by the state its `next` names, by the state a branch chooses, or, after an error, by its error route. | `FETCH`, `CLASSIFY`, `SET_ASIDE` |
| Error route (2.12) | The one state a workflow names, under `on_error`, to continue in after an error; a state may name its own. The file fixes it: no error chooses among states, and no rule is checked when it is taken. | `on_error: FAILED` |
| Configured exception (section 9) | An exception written in the project's `exceptions.yaml`. | |
| User-approved exception (section 9) | An exception the user adds on the page (*Except*), or at the terminal on the old page, for a possible violation. In force as a configured exception is; kept in `user_exceptions.yaml` in the state folder, outside the configuration. | |
| Possible violation (section 9) | A call that would violate a rule, found by the pre-run check before anything runs. The check runs nothing, so some possible violations never happen in a run. It is covered when an exception permits it or the user blocked it. The old page and the terminal use the term only for a call that has no exception at all. | `fetch_web could violate 3 rules, 0 already covered, 3 remain` |
| Acknowledged risk (section 9) | A possible violation that the user chose to block (*Block* on the page). The harness blocks the call in a run. Kept in `acknowledged_risks.yaml` in the state folder; deleting its line makes the next start ask again. | `{rule: NO_PERSONAL_DATA_OUTPUT, call: "share_summary.MAIN: mail.send.message"}` |
| Call permitted only with labels (section 9) | A call that an agent state can make, that a rule forbids, and that an exception permits only when the labels are there. One value can carry all the labels that one argument needs. A run permits the call then, and refuses it otherwise. Listed with the exception and those values. On the page it is a possible violation that remains until it is answered. | `bank_pay`, when `amount` carries `DB_VERIFIED` and `WITHIN_LIMIT` |
| Call check (section 4) | The test made before each call: a call that a rule forbids and no exception permits is refused. | |
| Pre-run check (section 9) | The call check, made before anything runs, on every call of every workflow under one setup. | `python -m chaperone check examples/deliveries` |
| Acceptance (section 9) | On the old page: the user's recorded yes to the whole result of the pre-run check, given at the terminal, one rule at a time, or on that page, at once. A run there starts only when the current result is an accepted one. On the page in four steps a run starts when no possible violation remains. | |

## Where each is written

| File or folder | Holds |
|---|---|
| `system.yaml` | labels, with the modules that may request each; profiles; stores; a project's own properties; `exit_run_on_refusal`, what a refused call does to the run |
| `setups/<name>.yaml` | tools; each module's tool and facts; the facts of `log` |
| `rules.yaml`, and the rules files it imports | rules, and the properties they read |
| `exceptions.yaml` | exceptions |
| `workflows/<name>.yaml` | one workflow |
| `modules.py`, or the `.py` files of the folder `modules/` | the modules, each with its declaration |
| `ui.yaml` | the words and the colour the page displays for each label |
| `wording.yaml` | the sentences about an agent state's attempts, for the LLM, the page and the log; only with an agent state |
| `scenarios.yaml` | the scenarios; optional |
| `state/<project>/<setup>/` | what the system keeps for one setup: the stored values, the answers of step 3, the logs |
