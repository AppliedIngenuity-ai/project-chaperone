# Exceptions, and the answers on the page

A rule says what must never happen. An exception permits some of the calls that one rule forbids. The full
definitions are in the [specification](specification.md), 2.10 and 2.11; the terms in [terminology.md](terminology.md).

## Two places an exception is written

- **In the project:** its `exceptions.yaml`.
- **Added on the page:** `user_exceptions.yaml` in the state folder, written when you answer *Except* to a possible
  violation. No file of the project changes. It is in force as the project's exceptions are.

An exception selects the calls it permits:

| Form | Permits |
|---|---|
| `{call: [calendar.write_entry]}` | every call of the modules named |
| `{call: {where: {BROWSER: true}}}` | every call of the modules with that property (here, those that use the tool BROWSER) |
| `{call: [...], carrying: {CHECKED: true}}` | the parts of a call that carry the label; a call is permitted when each part the rule forbids is covered by such an exception |
| `{call: [...], arguments: {to: {APPROVED_RECIPIENT: true}, body: {}}}` | a call whose named arguments carry the labels (`{}`: none needed) and that passes no other argument. The conditions of one call go in one exception: of two, either one permits the call |

## An LLM that chooses the calls

In an agent state the same call can be permitted or not, by the arguments the LLM gives. When an exception could
permit it, the full report lists it as **permitted only with labels**, with the saved values that can carry them. On the
page it is a possible violation that remains until you answer it. A run refuses it whenever the labels are not there.

## Where you answer

On the page's step 3, Approve. It lists each module that could violate a rule. A run starts when each has an answer.

| Answer | What it does |
|---|---|
| *Block* | The harness blocks this call. |
| *Except* | Adds an exception, so the call is permitted. |
| *Block all possible violations not addressed* | Blocks every call that has no answer yet. |
| *Except all that remain, for a demonstration* | Permits every call that has no answer yet. Offered only when the project's `ui.yaml` has `offer_permit_all: true`. |
| *Reset*, on a line | Removes your answer for that module. |
| *Reset approvals* | Removes all your answers. |

Some calls are permitted only when their data carries the right labels, such as `pay_refund` with a PAYABLE refund.
*Block* keeps that: the call is made with the labels and blocked without them. *Except* permits it with or without.

## The files in the state folder

`state/<project>/<setup>/` holds:

- `user_exceptions.yaml`: the exceptions you added with *Except*.
- `acknowledged_risks.yaml`: the risks you acknowledged with *Block*.
- `accepted.json`: each answer, with who gave it, when and how.

The same folder holds what the project stores and its logs.

## Changing an answer

- **On the page:** *Reset* on the line, or *Reset approvals*.
- **By hand:** delete the line in `user_exceptions.yaml` or in `acknowledged_risks.yaml`.
- **Everything:** delete the folder. This also forgets what the project stored.

## With no page

`python -m chaperone once <project>` runs one workflow once and asks nothing. Only the exceptions of the project's
`exceptions.yaml` are in force: those added on a page are not read. A call that a rule forbids is refused.

## The old page

`python -m chaperone run <project> --old-page` serves the earlier page, with its tabs. There the whole result
of the pre-run check is accepted before any run: at the terminal, one rule at a time, or on the page, in the box
"Approvals required" (`approve_on_page: true` in the project's `ui.yaml`, or `--approve page`).

The answers at the terminal:

A rule with exceptions only: `[1] Accept`, `[2] More details`, `[3] Skip for now` (the program does not start).

A possible violation (a call that would violate a rule and has no exception):

| Answer | What it does |
|---|---|
| `[1] Permit` | adds the exception shown, `USER_<RULE>_EX`, naming the modules called, to `user_exceptions.yaml` |
| `[2] More details` | lists each call, and asks again |
| `[3] Skip for now` | the program does not start; nothing is recorded |
| `[4] Keep forbidden, as an acknowledged risk` | the program starts; a run refuses the call each time the rule forbids it. One line in `acknowledged_risks.yaml` |

Nothing is written until every rule is answered and a name is given.

Nothing more is asked until the project changes: `accepted.json` keeps the result that was accepted.
`python -m chaperone accept <project> --by NAME` records the acceptance with no questions, for a script. It adds no
exception and acknowledges no risk.
