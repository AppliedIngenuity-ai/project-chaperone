"""Commands of the framework.

    python -m chaperone facts  <project folder> [--setup NAME] [--sources]
    python -m chaperone check  <project folder> [--setup NAME] [--state DIR] [--all] [--warnings]
    python -m chaperone accept <project folder> [--setup NAME] [--state DIR] --by NAME
    python -m chaperone run    <project folder> [--setup NAME] [--state DIR] [--port N] [--host ADDRESS] [--approve page|terminal] [--warnings] [--old-page]
    python -m chaperone start  [START FILE] [--state DIR] [--port N] [--host ADDRESS]
    python -m chaperone once   <project folder> [--setup NAME] [--state DIR] [--workflow NAME] [--scenario NAME]
    python -m chaperone signin <project folder> [--setup NAME] [--port N]
    python -m chaperone check-install

`check-install` checks Python, the packages and the files from other projects. It prints the command that fixes each
problem, and the exit code is then 1. It installs nothing and contacts no server. Every other command also takes --config FILE (the user's changes, by default private/local.yaml) or --defaults-only.

`facts` prints every module's facts under one setup; with --sources, where each value was stated. `check` runs the
pre-run check and prints its result; with --all, the calls each exception permits. `accept` records that NAME accepts
the current result with no questions: the old page starts a run only under an accepted result. The state folder holds the acceptance, the exceptions approved
and the risks acknowledged on a page or at a start, the store and the access log. By default it is
state/<project folder's name>/<setup>, one per setup, so the made-up data of one setup never mixes with the real data of another.

`run` and `start` serve the page in four steps, on this machine, and print its address: project, scenario, approve, run.
`start` lists the projects of a start file (by default default_start.yaml), and `run` the one project. A possible
violation (a call that would violate a rule and has no exception) is answered on the step Approve: Block, and the
harness blocks the call; or Except, which adds an exception that permits it. A run starts when each has an answer.

With `--old-page`, `run` serves the old page, with its tabs. Without it, `run` and `start` need FastAPI, uvicorn and
websockets: when one is not installed they do not start, and print what to install. The old page needs the result of the
pre-run check to be accepted first. By default, or with `--approve terminal`, the result is accepted at the terminal,
before the page is served: every rule is printed with its exceptions, and each rule is accepted in turn, or nothing
starts. With `approve_on_page: true` in the project's ui.yaml, or with `--approve page`, the result is accepted on the
page, and no run starts before.

`once` runs one workflow once, for tests, with no page and no person, and prints how it ended. Nothing is accepted or
asked first. Only the configuration's exceptions are in force: exceptions approved on a page, kept in the state
folder, are not read. A call that a rule forbids is refused, and the run takes its error route or ends, as the workflow
file and system.yaml say. A module that asks the user gets an error. The exit code is 0 when the run reached an end state.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from chaperone.errors import ConfigError

from . import check_install                                  # modules that need PyYAML are imported after check-install

if TYPE_CHECKING:
    from .load import Project


def facts_report(project: Project, sources: bool = False) -> str:
    own = [p for p in project.properties if p not in project.tools and p not in project.profiles]
    lines = [f"project {project.folder.name}, setup {project.setup}: {len(project.facts)} modules, "
             f"{len(project.tools)} tools, {len(project.labels)} labels, {len(project.rules)} rules, "
             f"{len(project.exceptions)} exceptions"]
    for prop in own:
        took = [m for m, f in project.facts.items() if f.sources[prop] == "default"]
        if took:
            default = "true" if project.properties[prop]["default"] else "false"
            lines.append(f"default taken: {prop} is {default} by default for {len(took)} of {len(project.facts)} modules")
    for key in project.unmatched_patterns:
        lines.append(f"no module matches the line `{key}` of the setup")
    lines.append("")
    width = max(len(m) for m in project.facts)
    for name, f in sorted(project.facts.items()):
        true = [p for p in own if f.values[p]]
        lines.append(f"{name:{width}}  tool {f.tool or 'none':16} true: {', '.join(true) or 'none':28} "
                     f"adds: {', '.join(f.adds) or 'none'}")
        if sources:
            for prop in own:
                lines.append(f"    {prop} is {'true' if f.values[prop] else 'false'}: {f.sources[prop]}")
            for label, source in f.adds.items():
                lines.append(f"    adds {label}: {source}")
    return "\n".join(lines)


LOCAL_FILE = Path("private") / "local.yaml"      # the user's changes to the shipped files, read when it exists
CONFIG_HELP = "a file of your changes to the shipped files; by default private/local.yaml, when it exists"
SETUP_HELP = "the setup, a file setups/NAME.yaml of the project; by default demo when the project has one, otherwise local"
PROJECT_HELP = "a project folder, such as examples/deliveries"
DESCRIPTION = ("Checks every route of a project's workflows against its rules before a run, and every call while it "
               "runs. A call that would violate a rule and has no exception is refused.")
EXAMPLES = """examples, from the folder project-chaperone:
  python -m chaperone start                         the page, with every example project, on made-up data
  python -m chaperone run examples/share_notes      the page with one project: the smallest, the rules refuse its e-mail
  python -m chaperone check examples/deliveries     the pre-run check only
README.md has the rest."""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m chaperone", description=DESCRIPTION, epilog=EXAMPLES,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    facts = commands.add_parser("facts", help="every module's facts under one setup")
    facts.add_argument("project", help=PROJECT_HELP)
    facts.add_argument("--setup", help=SETUP_HELP)
    facts.add_argument("--config", help=CONFIG_HELP)
    facts.add_argument("--defaults-only", action="store_true", help="read the shipped files only: no private/local.yaml, no --config")
    facts.add_argument("--sources", action="store_true", help="also where each value was stated")
    for name, text in (("check", "the pre-run check only: its result, with no questions; nothing starts"),
                       ("accept", "accept the current result of the pre-run check with no questions, for a script")):
        command = commands.add_parser(name, help=text)
        command.add_argument("project", help=PROJECT_HELP)
        command.add_argument("--setup", help=SETUP_HELP)
        command.add_argument("--config", help=CONFIG_HELP)
        command.add_argument("--defaults-only", action="store_true", help="read the shipped files only: no private/local.yaml, no --config")
        command.add_argument("--state", help="the state folder; by default state/<project folder's name>/<setup>")
        if name == "check":
            command.add_argument("--warnings", action="store_true", help="every warning: where, what, and what to do")
            command.add_argument("--all", action="store_true", help="also the calls each exception permits")
        else:
            command.add_argument("--by", required=True, help="who accepts")
    serve = commands.add_parser("run", help="the project's page on this machine, in four steps: project, scenario, approve, run")
    serve.add_argument("project", help=PROJECT_HELP)
    serve.add_argument("--setup", help=SETUP_HELP)
    serve.add_argument("--config", help=CONFIG_HELP)
    serve.add_argument("--defaults-only", action="store_true", help="read the shipped files only: no private/local.yaml, no --config")
    serve.add_argument("--state", help="the state folder; by default state/<project folder's name>/<setup>")
    serve.add_argument("--port", type=int, default=0, help="by default a free port")
    serve.add_argument("--host", default="127.0.0.1", help="the address to serve on; by default this machine only. "
                                                           "0.0.0.0 serves every network the machine is on")
    serve.add_argument("--warnings", action="store_true", help="every warning, when the result is accepted at the terminal")
    serve.add_argument("--old-page", action="store_true", help="the old page, with its tabs, in place of the four steps")
    serve.add_argument("--approve", choices=("page", "terminal"), help="with --old-page: where the result of the pre-run check is accepted; by default "
                                                                       "where the project's ui.yaml says (approve_on_page), otherwise at the terminal")
    once = commands.add_parser("once", help="one workflow, once, with no page and no person, for a test. Nothing is accepted first. "
                                             "A call that would violate a rule and has no exception in the configuration is refused")
    once.add_argument("project", help=PROJECT_HELP)
    once.add_argument("--setup", help=SETUP_HELP + "; or the setup of --scenario")
    once.add_argument("--config", help=CONFIG_HELP)
    once.add_argument("--defaults-only", action="store_true", help="read the shipped files only: no private/local.yaml, no --config")
    once.add_argument("--state", help="the state folder; by default state/<project folder's name>/<setup>")
    once.add_argument("--workflow", help="by default the project's first workflow")
    once.add_argument("--scenario", help="a scenario of the project's scenarios.yaml: its values, and its setup")
    begin = commands.add_parser("start", help="the page in four steps, for the projects that a start file lists")
    begin.add_argument("file", nargs="?", default="default_start.yaml", help="the start file; by default default_start.yaml in this folder")
    begin.add_argument("--config", help=CONFIG_HELP)
    begin.add_argument("--defaults-only", action="store_true", help="read the shipped files only: no private/local.yaml, no --config")
    begin.add_argument("--state", help="where the state folders are; by default state/<project folder's name>/<setup>")
    begin.add_argument("--port", type=int, default=0, help="by default a free port")
    begin.add_argument("--host", default="127.0.0.1", help="the address to serve on; by default this machine only")
    signin = commands.add_parser("signin", help="sign in to Google, for a setup whose calendar is Google's. "
                                                "Run it again when Google ends the sign-in")
    signin.add_argument("project", help=PROJECT_HELP)
    signin.add_argument("--setup", help=SETUP_HELP)
    signin.add_argument("--config", help=CONFIG_HELP)
    signin.add_argument("--defaults-only", action="store_true", help="read the shipped files only: no private/local.yaml, no --config")
    signin.add_argument("--port", type=int, default=8765, help="where the browser is sent back to on this machine")
    commands.add_parser("check-install", help="whether Python, the packages and the files are here, and the command that fixes each problem")
    if not (sys.argv[1:] if argv is None else argv):        # no command: the help, with the examples
        parser.print_help()
        return 2
    args = parser.parse_args(argv)
    if args.command == "check-install":
        return check_install.main()
    from . import yaml_lines
    from .overrides import read_layer
    if args.command == "start":                             # the start file's projects; the first is loaded, and the page lists them all
        listed = _start_file(Path(args.file))
        if isinstance(listed, str):
            print(listed)
            return 2
        args.projects, args.project, args.command = listed, listed[0]["folder"], "run"
        args.setup = args.approve = None
        args.warnings = args.old_page = False
    folder = Path(args.project)
    if not (folder / "system.yaml").is_file():              # not a project: say so, and suggest a project folder of that name one level down
        meant = sorted(str(found.parent) for found in Path(".").glob(f"*/{folder.name}/system.yaml"))
        print(f"NO SUCH PROJECT: {args.project} is not a project folder (it has no system.yaml)."
              + (f" Did you mean {' or '.join(meant)}?" if meant else ""))
        return 2
    layer_file = None if args.defaults_only else Path(args.config) if args.config else LOCAL_FILE if LOCAL_FILE.is_file() else None
    if args.config and not args.defaults_only and not Path(args.config).is_file():
        print(f"NO SUCH FILE: {args.config} (--config).")
        return 2
    try:
        yaml_lines.LAYER = read_layer(layer_file) if layer_file else None
    except ConfigError as error:
        print(f"INVALID CHANGES: {len(error.issues)} problem(s) in {layer_file}. Nothing runs.")
        for issue in error.issues:
            print(f"  {issue}")
        return 2
    try:
        return _command(args)
    finally:
        yaml_lines.LAYER = None


def _command(args: argparse.Namespace) -> int:
    """The command, once the user's changes (if any) are set for the loader."""
    from . import prerun, yaml_lines
    from .load import add_user_exceptions, default_setup, load_project
    from .values import Problem
    layer = yaml_lines.LAYER
    setup = args.setup or default_setup(args.project)
    if args.command == "once" and args.scenario and not args.setup:      # the scenario's setup, read from scenarios.yaml before the project is loaded
        from .yaml_lines import load_yaml
        listed = load_yaml(Path(args.project) / "scenarios.yaml") if (Path(args.project) / "scenarios.yaml").is_file() else {}
        named = [one for one in (listed.get("scenarios") or [] if isinstance(listed, dict) else []) if isinstance(one, dict) and one.get("name") == args.scenario]
        setup = named[0]["setup"] if named and isinstance(named[0].get("setup"), str) else setup
    if not (Path(args.project) / "setups" / f"{setup}.yaml").is_file():
        names = sorted(f.stem for f in (Path(args.project) / "setups").glob("*.yaml"))
        print(f"NO SUCH SETUP: {args.project} has no setup {setup}. Name one with --setup NAME: {', '.join(names) or 'none'}.")
        return 2
    try:
        project = load_project(args.project, setup)
    except ConfigError as error:
        for line in layer.report() if layer else []:
            print(line)
        print(f"INVALID CONFIGURATION: {len(error.issues)} problem(s). Nothing runs.")
        for issue in error.issues:
            print(f"  {issue}")
        return 2
    for line in layer.report() if layer else []:
        print(line)
    if args.command == "signin":
        from chaperone.connect.google_calendar import CalendarUnavailable, sign_in
        from .clients import google_auth
        found = {name: spec["client"] for name, spec in project.tools.items() if spec["client"].get("kind") == "google_calendar"}
        if not found:
            print(f"NOT SIGNED IN: the setup {project.setup} has no tool whose client is of kind google_calendar.")
            return 2
        for name, client in found.items():
            auth = google_auth(project, client)
            if not auth.client_secret_path.is_file():
                print(f"NOT SIGNED IN: tool {name}: {auth.client_secret_path} does not exist: the OAuth client file downloaded "
                      f"from Google Cloud (a client of type Desktop app).")
                return 2
            print(f"tool {name}: signing in to Google. The token is written to {auth.token_path}.")
            try:
                sign_in(auth, port=args.port)
            except (CalendarUnavailable, ValueError) as problem:
                print(f"NOT SIGNED IN: {problem}")
                return 1
        return 0
    if args.command == "facts":
        print(facts_report(project, args.sources))
        return 0
    state = args.state or f"state/{project.folder.resolve().name}/{project.setup}"
    if args.command == "once":
        return _once(args, project, state)
    try:                                                     # the exceptions the user approved at a start, kept in the state folder
        add_user_exceptions(project, prerun.user_exceptions_file(state))
    except ConfigError as error:
        print(f"INVALID USER-APPROVED EXCEPTIONS: {len(error.issues)} problem(s). Nothing runs. Correct or delete the line.")
        for issue in error.issues:
            print(f"  {issue}")
        return 2
    try:                                                     # the acknowledged risks, also in the state folder: refused calls accepted with no exception
        known = prerun.acknowledged(state)
    except ConfigError as error:
        print(f"INVALID ACKNOWLEDGED RISKS: {len(error.issues)} problem(s). Nothing runs. Correct or delete the line.")
        for issue in error.issues:
            print(f"  {issue}")
        return 2
    if args.command == "run":
        from .web import Session
        missing = [name for name in ("fastapi", "uvicorn", "websockets") if importlib.util.find_spec(name) is None]
        if missing and not args.old_page:                    # the old page is served only when --old-page asks for it
            print(f"NOT STARTED: {', '.join(missing)} not installed. The page needs {'it' if len(missing) == 1 else 'them'}.")
            print("  To install: pip install -e .   (in the folder that holds pyproject.toml)")
            print("  To list what is missing: python -m chaperone check-install")
            return 2
        flow = not args.old_page                             # the page in four steps; with --old-page, the old page
        on_page = flow or (args.approve == "page" if args.approve else bool(project.ui.get("approve_on_page")))
        if not on_page:                                      # the report, and the acceptance of what it lists, come first
            if not prerun.at_start(project, prerun.check(project), state, input, print, sys.stdin.isatty(), args.warnings):
                print("NOT STARTED.")
                return 1
            print()
        try:
            def loader(folder: Any, setup: Any) -> tuple:
                """For the page: another project of its list, or this one under a scenario's setup, loaded as a start loads it."""
                other = load_project(folder, setup or default_setup(folder))
                name, same = other.folder.resolve().name, other.folder.resolve() == project.folder.resolve()
                where = (state if same and other.setup == project.setup else f"state/{name}/{other.setup}" if not args.state
                         else f"{args.state}.{other.setup}" if same else f"{args.state}.{name}.{other.setup}")
                add_user_exceptions(other, prerun.user_exceptions_file(where))
                prerun.acknowledged(where)
                return other, where
            listed = getattr(args, "projects", None) or [{"folder": str(args.project), "name": project.folder.resolve().name, "description": ""}]
            session = Session(project, state, args.port, args.host, live=not missing, approve_on_page=on_page, loader=loader, flow=flow, projects=listed)
        except Problem as problem:
            print(f"NOT STARTED: {problem}")
            return 2
        for line in (layer.report() + layer.unused()) if layer else []:     # files read when the tools were built, such as an LLM's
            print(line)
        print(f"project {project.folder.resolve().name}, setup {project.setup}: the page is at")
        print(f"  {session.address}")
        if flow:
            print("The page has four steps: project, scenario, approve, run. A run starts when each possible violation has an answer.")
        elif on_page:
            print("The result of the pre-run check is accepted on that page, before any run starts.")
        if not session.local_only:
            print(f"WARNING: served on {session.host}, not on this machine only. Any machine that can reach port "
                  f"{session.port} and has the token can use the page{', and approve on it' if on_page else ''}; the token is sent unencrypted.")
        print(f"What it keeps (the stored values, the logs, the files clients write there) is in {state}/." + ("" if flow else " The tab Log lists the files."))
        print("Ctrl-C stops it.", flush=True)
        try:
            session.serve_forever()
        except KeyboardInterrupt:
            session.close()
        return 0
    result = prerun.check(project)
    if args.command == "accept":
        try:
            prerun.accept(result, state, args.by)
        except Problem as refused:
            print(prerun.report(result, None, known=known))
            print(f"NOT ACCEPTED: {refused}")
            return 1
    print(prerun.report(result, prerun.acceptance_of(result, state), detail=getattr(args, "all", False), known=known,
                        warned=prerun.warning_lines(prerun.warnings(project, result, state), getattr(args, "warnings", False))))
    return 1 if prerun.unacknowledged(result, state) else 0


def _start_file(file: Path) -> Any:
    """The projects of a start file, each with its folder, a name and a description; or what to print when it has none.
    A folder is written from the start file's own folder."""
    from .yaml_lines import load_yaml
    if not file.is_file():
        return f"NO SUCH FILE: {file}. A start file lists projects: `projects: [{{folder: examples/simple_refund, name: ..., description: ...}}]`."
    data = load_yaml(file, layered=False)
    listed = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(listed, list) or not listed:
        return f"INVALID START FILE: {file} has no list `projects`."
    out = []
    for one in listed:
        folder = file.parent / str(one.get("folder", "")) if isinstance(one, dict) else None
        if folder is None or not (folder / "system.yaml").is_file() or any(not isinstance(one.get(key, ""), str) for key in ("name", "description")):
            return f"INVALID START FILE: {file}: each project has a `folder` that holds a system.yaml, and optionally a `name` and a `description`, both texts."
        out.append({"folder": str(folder), "name": one.get("name") or folder.resolve().name, "description": one.get("description", "")})
    return out


def _once(args: argparse.Namespace, project: Any, state: str) -> int:
    """One workflow, once, with no page: what it did is printed. No saved value or argument is printed. An error's
    message is printed as a page displays it: what a module wrote only when the rules permit a call of `log` (2.12)
    with it, and otherwise the rule that forbids it. Returns the exit code."""
    from .clients import NoUser, build_tools
    from .load import put_values
    from .engine import Run
    from .store import Store
    from .values import Problem
    workflow = args.workflow or next(iter(project.workflows), "")
    if workflow not in project.workflows:
        print(f"NO SUCH WORKFLOW: {workflow or 'none'}. The workflows: {', '.join(project.workflows) or 'none'}.")
        return 2
    scenario = next((one for one in project.scenarios if one["name"] == args.scenario), None)
    if args.scenario and (scenario is None or scenario["setup"] not in (None, project.setup)):
        print(f"NO SUCH SCENARIO under the setup {project.setup}: {args.scenario}. The scenarios: "
              f"{', '.join(one['name'] for one in project.scenarios if one['setup'] in (None, project.setup)) or 'none'}.")
        return 2
    put_values(project, (scenario or {}).get("values", {}))       # a value that names a tool decides the facts of its modules
    try:
        tools = build_tools(project, lambda tool: NoUser(), state)
    except Problem as problem:
        print(f"NOT STARTED: {problem}")
        return 2
    run = Run(project, tools, Store(Path(state) / "store.json", project.stores), Path(state) / "access.jsonl")
    outcome = run.run(workflow)
    print(f"project {project.folder.resolve().name}, setup {project.setup}{', scenario ' + scenario['name'] if scenario else ''}: workflow {workflow}")
    from .web import _said
    for event in run.events:
        if event["event"] == "notice":
            print(f"  {event['what'].upper()} in {event['workflow']}.{event['state']}: {event['text']}")
        elif event["event"] == "call" and event.get("error") and event["error"]["type"] != "refused":    # what the error said; a module's own words only when the rules permit a call of `log` with them
            print(f"  ERROR in {event['workflow']}.{event['state']}, {event['call']}: {event['error']['type']}: {_said(run.reasons.get(event['n'] - 1, {}))}")
    counts = outcome.counts
    print(f"ended in {outcome.state} ({outcome.ended}): {counts['refused']} refused, {counts['errors']} other errors, {counts['invalid_choices']} choices not valid")
    print(f"The access log, with each call: {Path(state) / 'access.jsonl'}")
    return 0 if outcome.ended == "end" else 1


if __name__ == "__main__":
    sys.exit(main())
