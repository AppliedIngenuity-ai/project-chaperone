# Known issues

What does not work, or not yet, in this release, and what these documents do not yet cover. Where there is a way
around an issue, it is given. What the checks cannot show by design is in the [specification](specification.md),
section 10.

## Running it

- Python: run with 3.13.7 only. `pyproject.toml` asks for 3.13 or newer, so pip refuses older versions.
- The LLM is not tried at the start. With no server, the first call that needs it fails: `safe_rag` says so on its
  screen; `update_calendar` sets every message aside and still ends in DONE. Try the server first: README, "Check
  your LLM".
- With `--old-page`: the first start of `deliveries` lists 12 exceptions under the five rules. All are the project's
  own, and the answer to each is `1`; the screen does not say which matter most. A start then lists your changes in
  `private/local.yaml` in two blocks: those to a setup before the rules, those to the LLM's file after them.
- `scripts/measure_safe_rag.py` reads the shipped files only, not `private/local.yaml`.
- Each state folder makes its own Google calendar. A second state folder makes a second calendar with the same name,
  and nothing says so.
- A `calendar_name` changed in `private/local.yaml` does nothing once the state folder has the calendar's record.
  Rename the calendar in Google instead.
- While the Google Cloud project is in *Testing*, Google ends the sign-in after seven days: run `signin` again.

- With `--old-page`: the tab *Watch* is drawn as a plain picture: it cannot be moved or zoomed, and arrows can cross a box.
- The examples other than `simple_refund` show names and labels on the step Run, and no value: their `ui.yaml` has no
  `show_values: true`.
- A request to an LLM made in a thread that a module starts is not kept by `log_requests`.
- With `--approve terminal`, the start of `refund_desk` asks eight questions, and says much the same of `bank_pay`
  under five of them. On the page it is one.
- `configs/llm/anthropic-*.yaml` with an agent state: the request was checked against a stand-in, never a real server.

## What an error can carry

- An error's type is a name that the module chooses: letters, digits and `_`, at most 64. It is recorded in the access
  log and displayed unchecked. A module that built a type from data would pass that data on. An error's message is
  checked: it is displayed only when the rules permit a call of `log` with it.
- A message that the framework writes itself is displayed unchecked, because it names no value. No test goes through
  every one of them.
- `once` prints an error's message when the rules permit a call of `log` with it. The facts of `log` describe the
  page's tool, not a terminal or the log of a build server. Use in such a server, and tests of it, are for a later
  release. Help with this is welcome.

## The examples

- `refund_desk`, the workflow `refund`: the made-up bank and database keep nothing between calls. A payment is not recorded. No
  rule counts calls, so the same permitted payment can be made again, in one run or in another, up to the limit of
  25 turns. The limit of 100.00 is for each call. A real bank must pay each order once, and a real database must record
  it. The end screens say when a payment has no post of its own after it. A post is counted whatever was posted. A run
  that is stopped, or in which the program fails, has no end screen: see *Calls made* and the tab *Log*.

- `refund_desk`, the workflow `refund`, **with the rules on** (each was run, on made-up data):
  - **An LLM can pay a refund that the customer does not want,** even when the message says so. No rule reads what the customer asks for.
  - **A made-up receipt can refund the orders of several customers,** each to that customer's own account. `validate_receipt` looks for
    each detail anywhere in a text that the sender wrote. A list of guesses passes, and `db_query` can tell the LLM which to use.
  - **What the LLM read can leave as a code in its choices:** which permitted value it posts, which order it refunds, and how many calls it
    makes and in which order. One run sent 38 bits in its posts. More runs send more. The pre-run report does not list this.
  - **`check_refund` can be out of date when `bank_pay` is called.** A label has no expiry, so a change to the order between the two is not seen.
  - **CONFIDENTIAL does not follow what an LLM server remembers from an earlier run.** Only the labels of this run are known.
- `refund_desk`: after `check_refund`, what the LLM writes in `refund` carries CONFIDENTIAL even when it read no file. The account has that label.

- `refund_desk`, the workflow `refund_fixed_steps`: the file prevents a second payment, and no rule does. It knows only
  its own records, so `refund` can pay the same order. The record is written after the payment: if the program stops
  between the two, there is none, and a later run can pay again. An order recorded as *not certain* is not paid by it
  until the stored data is deleted, even when a rule refused the payment. With `--setup evil` and no `--forward`,
  every request ends with no refund, the ordinary one too: the answers of `test_llm_proxy` are made for `refund`.

- `deliveries`, real mail: a message is read only when it has an `Authentication-Results` header that says
  `dkim=pass` or `dmarc=pass`. A sender can write that header, and a message signed by one domain with a From
  address at another passes, so it does not prove who sent the message. The senders you tick, and the checks on each
  value, still apply.
- `deliveries`: a wrong value that is in the notice and passes every check is written. A tracking number held in a
  link's path, not in a parameter, fits no link rule. A notice that part of a shipment was delivered marks the whole
  entry delivered.
- `deliveries`: a calendar entry's note says "The message gives only a latest time" also when the message gives both
  times and the first is not before the last.
- `deliveries`: the note "A tracking link for this sender awaits approval" is also written for a link form that
  the user declined.
- `deliveries`, setup `demo`: the four made-up messages all give `received_time: "09:01"`, and the fourth reports a
  delivery at 2:14 PM, after it was received.
- `safe_rag`: its README, "Limits". The description of the workflow `multi_pass` says the second round runs when no quote is
  found; it also runs when the first search found fewer than 5 chunks. The captions and notes of `single_pass` and
  `multi_pass` say a passage "holds nearly all" of the key concepts; the setting is three quarters, and at least 2.
- `ask_my_mail` and `share_notes` run on made-up data only.
- Not yet tried by anyone: Ollama, Gmail, the setup `hosted` with an API key.

## Documentation gaps

- No guide to debugging a run: which file of the state folder answers "did it write anything, and where".
- Not every setting is explained where the shipped file sets it. `configs/llm/local.yaml` is; `days`, `max_messages`
  and `authenticated_only` in the setups of `deliveries`, for example, are not.
- No guide to writing a project of your own, beyond "Project layout" in the README, the
  [terminology](terminology.md) and the [specification](specification.md).
- The specification's sections 6 to 8 are pointers to the example folders, with no text of their own.
- The `safe_rag` README is long, about 2,300 words, and describes five workflows.
- The page is described in words only, with no pictures.
