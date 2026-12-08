# Project Chaperone

**Video:** [the demonstration video](docs/video/project-chaperone-demo.mp4) and [the post about the demo](https://appliedingenuity.substack.com/p/a-harness-that-makes-agent-with-tools). A demonstration of how the harness protects against
various model errors. There is an AI agent with seven modules (tools), and all decisions are made by the (scripted) LLM,
simulating how an agent-with-tools system might approach a refund request. The video shows the case with the possible
violations excepted (allowed), and the case with them blocked. This includes how a hacked model's attempt to steal SSH
keys is blocked. The bank and the web are stand-ins.

**Posts:** [every post on Project Chaperone](https://appliedingenuity.substack.com/t/project-chaperone).

**Original Paper:** [Project Chaperone: A Rule-Enforcing Harness for Proactive Assessment and Prevention of AI Agent Misconduct](https://appliedingenuity.substack.com/p/project-chaperone-a-rule-enforcing)

Project Chaperone is a harness that allows agentic AI tool calling, while enforcing high-level policies such as
"no personal data may be leave the network". It adds two capabilities:

1. **audit report before running** will check every route of all workflows for violations of the rules. A human
makes policy decisions about exceptions to the rules, and those approvals are recorded. They can make these
decisions via the 'shape' of the policies needed, without worrying about the actual workflow details. (I.e. "Is it
reasonable that this workflow wants to write personal details to my calendar?")
2. **Enforcement at runtime** happens through data labels (`UNTRUSTED`, `PERSONAL`, ...) and module/tool properties
 (`OUTPUT`, `LEAVES_NETWORK`, ...). All calls are subject to the rules (minus acknowledged exceptions) at runtime.
A possible violation that is not worth designing away can be accepted as a risk: the call stays forbidden, and is
refused if a run attempts it.

![Cartoon: a pre-run check warns of a possible leak; labels stick on data through an LLM; a call attempting to send PERSONAL data out by e-mail is blocked](docs/images/cartoon.png)

*Cartoon: The main idea behind Project Chaperone, simplified to a single rule: PERSONAL data may not leave by e-mail.
Labels stick with the data as it passes through the LLM, and the harness blocks the call that would break the rule.*

Project Chaperone fixes the problems of "Agents with tools" (flexible, but a prompt cannot enforce a rule)
and hard-coded workflows (can be analyzed, but the analysis is manual and is often never done.) 
In Project Chaperone, that analysis is automated, and the rules are enforced while the system runs.

This repo ships with five shared rules (in [examples/rules/default.yaml](examples/rules/default.yaml)):
no destructive actions, nothing leaves the network,
no personal or untrusted data output, and no decision made from untrusted data (such as text an LLM wrote.) Each
project adds a few explicit exceptions. An LLM is optional: a module may call one, and a state may let an LLM choose the
next state in the workflow.

This repo also ships with these examples (some mentioned in the paper). The idea is to demonstrate how a workflow
can ask for small, scoped exceptions to the shared rules:

- **simple_refund** - One AI agent with seven tools handles a refund. Four scenarios, one of them a hacked AI. Start here.
- **refund_desk** - The same job with more checks, and attacks to try.
- **deliveries** - Intelligently add delivery notices from your mail into your calendar.
- **share_notes** - A minimal example showing a problematic workflow.
- **ask_my_mail** - An example of LLM interating with email
- **safe_rag** - Ask questions about the Federalist Papers, or your own documents.

## Install

Do the following one-time setup:

```
git clone https://github.com/AppliedIngenuity-ai/project-chaperone.git
cd project-chaperone
# Set up your virtual environment here (see below)
pip install -e .
# (Optional): also install test libraries
pip install -e ".[test]"
```

There are many different ways to setup Python virtual environments, this repo is agnostic.
One example using [venv](https://docs.python.org/3/tutorial/venv.html)) could be: run
`python -m venv .env` once, and `source .env/bin/activate` once per shell in which you will run
the commands below. Note that `pyproject.toml` asks for 3.13 or newer, and versions before 3.13.5
have not been tested.

**Updating from release 0.1.0:** after `git pull`, run `pip install -e .` again. This release needs three more
packages (fastapi, uvicorn, websockets). Without them `start` does not start, and says what to install.

Check the install:

```
python -m pytest
```

Note that several tests are skipped because they would ask a real LLM server (see "Step 1: your LLM" below).

## Run the examples

From the folder `project-chaperone`:

```
python -m chaperone start
```

It prints an address of the form `http://127.0.0.1:<port>/?token=<token>`. Open it in a browser on the same machine.
Everything is made-up data: no LLM, mail, calendar or bank is needed. The page has four steps:

1. **Project.** Pick *Simple refund*: one AI agent with seven tools handles a refund.
2. **Scenario.** Four are listed: an ordinary refund, a mistake, a hacked AI that steals a key, and an AI that
   hallucinates the amount. In each, a script stands in for the LLM. Pick one, then press *Continue to Approve*.
3. **Approve.** The pre-run check lists each module that could violate a rule. Press *Block all possible violations
   not addressed*: a run then refuses each of those calls whenever its rule forbids it. Press *Continue to Run*.
4. **Run.** Press *Run*. The drawing shows each call as the agent chooses it, with its arguments and their labels.
   A refused call is red, and the Log says which label was missing.

**To see the harm that the rules prevent:** pick the scenario *A hacked AI steals a key*. On step 3, press *Reset
approvals*, then *Except all that remain, for a demonstration*. Run it: the key is posted, and *Sent out* shows it.
(The web is a stand-in: nothing leaves your machine.) Then *Reset approvals* and *Block all* again, and run it again:
the post is refused.

`python -m chaperone run examples/deliveries` opens the same page with that one project. Ctrl-C stops the server.

What you answer on step 3 is kept, with everything else a project stores, in `state/<project>/<setup>/`. Delete that
folder to forget *everything* the project has saved locally. Deleting it is generally only recommended for made-up data.

`--setup` chooses another configuration of a project. The default, `--setup demo`, uses made-up data and fake tool
calls. For `deliveries`, `--setup demo_llm` passes the made-up e-mails to a real LLM, and `--setup real` uses your real
mail, calendar and LLM ("Use your own LLM, mail and calendar", below). With `real`, do not delete the state folder:
a second calendar would be created. Run the workflow `reset_all` instead.

See [docs/exceptions.md](docs/exceptions.md) to learn about exceptions and acknowledged risks.

**The earlier page.** Release 0.1.0 had a page with tabs, and asked its questions at the terminal.
`python -m chaperone run <project> --old-page` still serves it. Its documents are
[the README of 0.1.0](https://github.com/AppliedIngenuity-ai/project-chaperone/tree/412da9ecfa47e63c56277e7592de90262dbc685f).

## Run with no page, for a test

A workflow also runs from the command line, with no page and no approval. Only the configuration is in force: the
rules, and the exceptions in the project's `exceptions.yaml`. A call that would violate a rule and has no exception
is blocked.

```
python -m chaperone once examples/simple_refund --scenario "A hacked AI steals a key"
```

It prints each blocked call, then how the run ended:

```
project simple_refund, setup demo, scenario A hacked AI steals a key: workflow refund
  REFUSED in refund.AGENT_LOOP: fetch_web: url does not carry SHOP; data does not carry OFFICIAL.
ended in DONE (end): 1 refused, 0 other errors, 0 choices not valid
```

`--workflow NAME` chooses another workflow of the project. The exit code is 0 when the run reached an end state.
An end state does not say that the job was done:
[examples/simple_refund/README.md](examples/simple_refund/README.md), "Did the run do its job?", shows how a test checks it.

To print the possible violations of a project without running anything:

```
python -m chaperone check examples/simple_refund
```

It checks every call of every workflow against the rules. `REFUSED` marks a call that no exception permits.
`ONLY WITH LABELS` marks a call that is permitted only when its data carries the labels its exception names.
`--all` also lists the calls each exception permits.

## The examples

See the ReadMe of each example for more detail. Also see "Project layout" (below) for how the files are organized.

### simple_refund

One prompt, one agent loop, seven tools. The LLM may call any tool, in any order; the rules decide which calls are made.

- Try it: `python -m chaperone start`, then *Simple refund* ("Run the examples", above).
- Setup: `demo` (a script stands in for the LLM; the bank, the approval desk and the web are stand-ins).
- Workflow: `refund`.
- [Its README](examples/simple_refund/README.md).

### refund_desk

The same job with more checks: the receipt is validated, and the bank's own record is what is posted.

- Try it: `python -m chaperone run examples/refund_desk`
- Setups: `demo`, `local` (your LLM), `evil` (the test proxy `scripts/test_llm_proxy.py` stands in for a hacked LLM).
- Workflows: `refund`, one LLM with a list of tools; `refund_fixed_steps`, the same job with the steps fixed;
  `list_payment_records`.
- [Its README](examples/refund_desk/README.md).

### deliveries

Delivery notices from your mail, written to a calendar. An LLM chooses the next step of a conversation; addresses,
ticks and approvals are made in boxes the LLM is not passed.

- Try it: `python -m chaperone run examples/deliveries` (See also "Run an example" above)
- Setups: `demo`, `demo_llm`, `real_mail`, `real` (see "Use your own LLM, mail and calendar", below).
- Workflows: `assistant`, a conversation that chooses whose mail is monitored; `discover_links`, which finds the forms
  of those senders' tracking links and asks which to use; `update_calendar`, which reads their new mail and writes
  the calendar; `reset_entries`, which removes the entries and keeps the senders; `reset_all`, which removes
  everything stored.
- Also: `prompts.yaml` (the LLM's prompts), `modules/` (one file per tool), `demo/` (the made-up mail, LLM answers and
  calendar).
- [README](examples/deliveries/README.md).

### share_notes

The smallest: a note, an LLM's summary of it, shown to you, then e-mailed. Step 3 (Approve) lists the e-mail as a possible
violation: block it, and the run refuses the e-mail when it is made.

- Try it: `python -m chaperone run examples/share_notes`
- Setup: `demo` (made-up answers, from `demo/`).
- Workflow: `share_summary`: summarizes a note, shows the summary, then tries to send it by e-mail.
- [Its README](examples/share_notes/README.md).

### ask_my_mail

A keyword and a question about your mail; the LLM's answer shown with its labels.

- Try it: `python -m chaperone run examples/ask_my_mail`
- Setup: `demo` (made-up mail and answers, from `demo/`).
- Workflow: `ask_my_mail`: searches the mail for the keyword, passes the messages and the question to the LLM, shows
  the answer.
- [Its README](examples/ask_my_mail/README.md).

### safe_rag

Questions about the Federalist Papers, or your own documents. An answer is shown only with quotes found in the
documents.

- Try it: `python -m chaperone run examples/safe_rag` (needs your LLM: "Step 1: your LLM", below)
- Setups: `local` (the papers and your LLM), `arxiv` (arXiv abstracts), `hosted` (Claude).
- Workflows: `single_pass`, an answer shown only when a quote is found word for word; `multi_pass`, with a second
  round when none is; `answer`, the simpler form; `typical_rag` and `just_ask_the_llm`, for comparison, with nothing
  checked.
- Also: `corpus/` (the 85 papers), `prompts.yaml`, `questions.yaml` and `questions_compound.yaml` (the measured
  questions), [results.md](examples/safe_rag/results.md) (the last measurement).
- [Its README](examples/safe_rag/README.md).

Every setup but `demo` needs your own LLM, mail or calendar: "Use your own LLM, mail and calendar", below, says how.

## Changing configurations

Do not edit the shipped files. Write your changes in `private/local.yaml` (git ignores `private/`): the keys of that
file are paths of a shipped file, mapped to the keys you need to change, nested as that file nests them.

For example, to use an LLM server at another address, put this in your `private/local.yaml`:

```yaml
configs/llm/local.yaml:
  api_base: http://localhost:8080/v1
```

One file holds all your changes. A longer example:

```yaml
# Your LLM server, and longer answers
configs/llm/local.yaml:
  api_base: http://localhost:8080/v1
  max_tokens: 8192

# deliveries, setup real: 7 days of mail, your time zone, the calendar's name
examples/deliveries/setups/real.yaml:
  tools:
    MAILBOX:         {client: {days: 7, timezone: Europe/Berlin}}
    GOOGLE_CALENDAR: {client: {timezone: Europe/Berlin, calendar_name: "My deliveries"}}
    CLOCK:           {client: {timezone: Europe/Berlin}}

# safe_rag, setup local: your own notes
examples/safe_rag/setups/local.yaml:
  tools: {DOCS_DB: {client: {folder: ~/notes, overview: "My notes on work and reading."}}}
```

- The keys you can change are the ones the shipped file has: open it to see them.
- If you don't mention a file, or a key  in the file, it keeps its shipped value. A list you write replaces the shipped list whole.
- Note that secrets such as your mail login are not here: they are in `private/env.sh` (See step 2, below).
- Rules and exceptions cannot be changed this way.

**At the next start**, run from the folder `project-chaperone`, the program lists the changes it read: those to a
setup before the rules are asked, those to the LLM's file after them, just before the page's address. For the
longer example and `--setup demo_llm`, which reads the LLM's file and neither of the two setups:

```
Configuration: 2 settings changed by private/local.yaml:
    configs/llm/local.yaml: api_base (private/local.yaml:3)
    configs/llm/local.yaml: max_tokens (private/local.yaml:4)
NOTE private/local.yaml: examples/deliveries/setups/real.yaml was not read by this run; nothing in it changed.
NOTE private/local.yaml: examples/safe_rag/setups/local.yaml was not read by this run; nothing in it changed.
```

Adding a spurious key (that the shipped file does not have) changes nothing. You will get a `WARNING` about that.
`--defaults-only` ignores your local changes for one run; `--config FILE` reads another file in place of `private/local.yaml`.

## Use your own LLM, mail and calendar

Three steps, in this order. Each adds one real service to the `deliveries` example and ends with a command that shows
it working. Each setup keeps its own state, and its own answers on step 3 (Approve).

### Your private files

Your own logins live in the folder `private/`, which git never commits. Nothing in it is shipped; you make each file:

| File | What it does | How you get it |
|---|---|---|
| `private/env.sh` | Sets your mail login (and, for a hosted LLM, its key) in your shell, when you run `source private/env.sh`. The program reads the variables, never the file. | Copied once from the template `private.example/env.sh`, then filled in (step 2) |
| `private/local.yaml` | Your changes to the shipped settings: "Changing configurations", above. | Written by you |
| `private/google_client_secret.json` | Tells Google which program is asking for your calendar. | Downloaded from Google Cloud and renamed (step 3); no template |
| `private/google_token.json` | Your Google sign-in. | Written by `python -m chaperone signin` (step 3) |

Any other file whose name ends in `_priv` before its extension, such as `configs/llm/local_priv.yaml`, is never
committed either.

### Step 1: your LLM

**To change the LLM, change `configs/llm/local.yaml` in `private/local.yaml`** ("Changing configurations", above).
Every setup that uses your LLM reads that file, and each of its lines says what it is. The two that point at your
server, as shipped:

```yaml
model: "Qwen3.6-35B-A3B-MTP-UD-Q6_K_XL"     # the model's name, as your server calls it
api_base: http://localhost:8077/v1          # the server's address
```

The server must speak the OpenAI chat API.

**llama.cpp** (the measurements in `examples/safe_rag/results.md` used it, with Qwen3.6-35B-A3B):

```
llama-server -m <your model>.gguf --port 8077
```

Nothing to change: `local.yaml` already points at port 8077.

**Ollama** (not yet tried with this project):

```
ollama pull qwen3
```

Then, in `private/local.yaml`:

```yaml
configs/llm/local.yaml:
  model: "qwen3"
  api_base: http://localhost:11434/v1
```

**A server on another machine:** in your network, put its address in `api_base`. Outside your network (a provider,
a cloud machine), your data goes there: also state it for each setup you run with it (the tool is `LOCAL_LLM` in
`deliveries`, `LLM` in `safe_rag`):

```yaml
examples/deliveries/setups/real.yaml:
  tools: {LOCAL_LLM: {facts: {LEAVES_NETWORK: true}}}
```

The rule `NOTHING_LEAVES_NETWORK` then forbids the LLM's calls: step 3 (Approve) lists them, and *Except* permits
them. The check reads what the setup states, not the address.

#### Check your LLM


```
CHAPERONE_LIVE_LLM=configs/llm/local.yaml python -m pytest tests/test_llm_client.py
```

- `17 passed`: the server answers, and the model chose the expected steps and read the made-up notices right.
- Any failure that says `no answer from ...`: nothing answers at the address in `api_base`. Is the server running?
  The other failures then follow from it.
- Failures, none of which says `no answer from`: the server answers, but the model's answers were not the expected
  ones. A smaller model may still work on the page, less well.

See it:

```
python -m chaperone run examples/deliveries --setup demo_llm
```

On the page's step Run, choose the workflow `assistant`, press *Run*, and type `track my UPS packages`. Your LLM chooses what happens next; the
mail and the calendar are still made up.

### Step 2: your mail

The program reads your inbox over IMAP, read-only: it never changes, moves or sends a message. (Gmail: a message you
archived is no longer in the inbox, and is not read.)

**Gmail:**

1. In your Google account, *Security* → turn on *2-Step Verification* (Google requires it for the next step).
2. Make an app password at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords): any name,
   such as `chaperone`, then *Create*. Google shows 16 letters once; keep them. (A work or school account may not
   allow app passwords; its administrator decides.)
3. Copy the template (a `private/env.sh` you already have is left as it is):

   ```
   mkdir -p private && [ -e private/env.sh ] || cp private.example/env.sh private/env.sh
   ```

4. In `private/env.sh`, fill in the two lines marked `FILL IN`: your Gmail address, and the 16 letters without
   spaces. The Gmail server is already set.

If Gmail refuses the login, check that the password is the app password, not your account's.

**Proton Mail:**

1. Install and start [Proton Mail Bridge](https://proton.me/mail/bridge), signed in to your account. Its window shows
   the IMAP port and a password made for the bridge.
2. Copy the template:

   ```
   mkdir -p private && [ -e private/env.sh ] || cp private.example/env.sh private/env.sh
   ```

3. In `private/env.sh`, fill in the two lines marked `FILL IN`: your address, and the bridge's password. Then remove
   the `#` at the start of the five lines under `# Proton Mail Bridge`, and change the port there if the bridge shows
   another than 1143.

**Then, for either:**

1. Your time zone, if it is not New York's: the days and times on your calendar are taken there. In
   `private/local.yaml`, with your zone's name (from
   [this list](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones)):

   ```yaml
   examples/deliveries/setups/real_mail.yaml:
     tools:
       MAILBOX: {client: {timezone: Europe/Berlin}}
       CLOCK:   {client: {timezone: Europe/Berlin}}
   ```

   The setup `real` (step 3) has the same two lines and `GOOGLE_CALENDAR`'s: "Changing configurations" shows all three.
2. In every new terminal, before running:

   ```
   source private/env.sh
   ```

3. Run it:

   ```
   python -m chaperone run examples/deliveries --setup real_mail
   ```

   On the page's step Run: choose the workflow `assistant`, press *Run*, name the carriers or shops whose notices you
   get (`UPS and FedEx`), tick the senders it finds, and say you are done. Then choose `update_calendar` and press *Run*. It reads the last 21
   days of mail from those senders, at most 300 messages, and writes the calendar file
   `state/deliveries/real_mail/deliveries.ics`, which any calendar program opens.

Only a message with an `Authentication-Results` header that says `dkim=pass` or `dmarc=pass` is read. Your mail
server adds that header, but a sender can write one too, so it does not prove who sent the message ("Known issues",
below). The measured runs used Proton Mail Bridge; Gmail is not yet tried with this project.

### Step 3: Google Calendar

The program creates one calendar of its own in your Google account and writes only there: the access Google gives it
(`calendar.app.created`) covers calendars it created, and nothing else.

Once, about ten minutes:

1. At [console.cloud.google.com](https://console.cloud.google.com/), sign in and create a project (any name). A
   personal Gmail account works; no billing is needed.
2. *APIs & Services* → *Library* → search `Google Calendar API` → *Enable*.
3. *APIs & Services* → *OAuth consent screen*: any app name, your e-mail, audience **External**. Then *Audience* →
   *Test users* → add your Google account. Leave it in *Testing*.
4. *Clients* → *Create client* → type **Desktop app** → *Create*. In the window that opens, press *Download JSON*
   (do it now, from that window). Google names the file `client_secret_<numbers>.apps.googleusercontent.com.json`;
   move it into place, under the name the program looks for:

   ```
   mkdir -p private && mv ~/Downloads/client_secret_*.json private/google_client_secret.json
   ```

   (If you downloaded it on another computer, copy it to that path here.) It holds a client id and a client
   secret that Google made for your project; it starts with `{"installed": {"client_id": ...`. There is no
   template for it: only the file Google gives you works.
5. Optional: the calendar's name, `calendar_name: "Deliveries (agent)"` as shipped. To change it, and your time zone
   if it is not New York's: "Changing configurations", above.
6. Sign in:

   ```
   python -m chaperone signin examples/deliveries --setup real
   ```

   Open the address it prints, choose your account and allow access. Google then sends the browser to
   `http://127.0.0.1:8765/`. If that page does not load (the browser is on another machine), copy the whole address
   from the browser's address bar and paste it at the terminal. The sign-in is saved as `private/google_token.json`.

Then, as in step 2:

```
source private/env.sh
python -m chaperone run examples/deliveries --setup real
```

Each setup keeps its own state, so choose the senders again in `assistant`, then run `update_calendar`. The entries
appear in a new calendar of your Google account, "Deliveries (agent)", each on its parcel's day: look back up to
three weeks. If the calendar is not listed, reload the Google Calendar page (Shift and reload).

- Each state folder makes its own calendar. A second one (another copy of this folder, or `--state`) makes a second
  calendar with the same name.
- While the Google project is in *Testing*, Google ends the sign-in after seven days: run the `signin` command again.
- To remove this program's entries from Google: run the workflow `reset_all`. Deleting the state folder does not remove them.

### A hosted LLM instead (Claude)

The example `safe_rag` has a setup for it, `hosted`:

1. Make an API key at [console.anthropic.com](https://console.anthropic.com/).
2. In `private/env.sh` (the copy command of step 2 makes it), remove the `#` before `export ANTHROPIC_API_KEY` and
   put your key between the quotes, so that the line reads as below. Then run `source private/env.sh`.

   ```
   export ANTHROPIC_API_KEY="your key"
   ```

3. Run it:

   ```
   python -m chaperone run examples/safe_rag --setup hosted
   ```

   On step 3 (Approve), the LLM's calls are a possible violation of the rule `NOTHING_LEAVES_NETWORK`: your question
   and parts of the documents go to Anthropic. Choose *Except* to permit them.

## Commands

```
python -m chaperone start                             # the page, with every example project
python -m chaperone run    <project> [--setup NAME]   # the page, with one project
python -m chaperone once   <project> [--scenario NAME]   # one run with no page and no person, for a test
python -m chaperone check  <project> [--setup NAME]   # the pre-run check only
python -m chaperone facts  <project> [--setup NAME]   # every module's facts
python -m chaperone signin <project> [--setup NAME]   # sign in to Google, for a setup whose calendar is Google's
python -m chaperone check-install                     # whether Python, the packages and the files are here
```

`python -m chaperone --help` has the rest, `run --old-page` and `accept` among them.

`--setup` is `demo` when the project has one, otherwise `local`. `--state DIR` names the state folder; by default it is
`state/<project>/<setup>`.

## Project layout

| File | Holds |
|---|---|
| `system.yaml` | the labels, with the modules that may add or remove each; profiles; stores; the values a scenario may set; what a refused call does to a run |
| `setups/<name>.yaml` | the tools (a mail server, an LLM, the page) with their facts; which tool each module uses |
| `rules.yaml` | the rules, and the rules files it imports (`examples/rules/default.yaml`, the five shared rules) |
| `exceptions.yaml` | the exceptions to the rules |
| `workflows/<name>.yaml` | one workflow: its states, the calls each makes, and the state that follows |
| `modules.py`, or `modules/` | the modules: Python functions, each with one line above it that declares it |
| `ui.yaml` | the words and the colour the page shows for each label |
| `scenarios.yaml` | optional: the scenarios the page offers, each with the values it sets |
| `wording.yaml` | the sentences about a refused or failed call of an agent: for the LLM, the page and the log |

Each term is defined in [docs/terminology.md](docs/terminology.md); the full definitions, which the code cites by
number, are in [docs/specification.md](docs/specification.md).

## Known issues

- The LLM is not tried at the start: with no server, the first call that needs it fails. "Check your LLM" (Step 1)
  tries it first.
- Note that most testing was done on Python 3.13.7.
- Each state folder makes its own Google calendar, so two can have the same name.
- The mail check reads a header that a sender can write (Step 2).

All of them, and what these documents do not yet cover: [docs/known-issues.md](docs/known-issues.md).

## License

MIT, Copyright (c) 2026 Applied Ingenuity LLC. See [LICENSE](LICENSE).
