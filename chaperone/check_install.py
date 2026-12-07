"""`python -m chaperone check-install`: whether what Chaperone needs is here, and the command that fixes each problem.

It installs nothing, contacts no server, and reads no project and no settings. It must answer when a package is
missing or Python is too old, so this file uses only the standard library, and nothing newer than Python 3.8.
"""

from __future__ import annotations

import hashlib
import importlib
import os
import re
import shlex
import sys
from dataclasses import dataclass, replace
from itertools import groupby
from pathlib import Path

PYTHON = (3, 13)                                            # the oldest Python supported, as in pyproject.toml (a test compares them)

# Each package in pyproject.toml's `dependencies` (a test compares them): its name, the oldest version, the module that
# is imported, what does not work when it is missing, and what does not when it is there and cannot be loaded.
PACKAGES = (
    ("PyYAML", "6.0", "yaml", "only check-install works", "only check-install works"),
    ("beautifulsoup4", "4.12", "bs4", "run and signin do not start", "run and signin do not start"),
    ("fastapi", "0.115", "fastapi", "`run` and `start` cannot serve the page in four steps; `run` serves the old page instead", "run does not start"),
    ("uvicorn", "0.30", "uvicorn", "`run` and `start` cannot serve the page in four steps; `run` serves the old page instead", "run does not start"),
    ("websockets", "13", "websockets", "`run` and `start` cannot serve the page in four steps; `run` serves the old page instead", "the page displays no run as it happens"),
)

# Each file from another project that is in this one: its path in this folder, its version, its SHA-256, where that
# version is downloaded from, and what does not work without it.
FILES = (
    ("static/cytoscape.min.js", "3.34.3", "5f3b5b529546d5af1fc5628590af033b74511a5b6f789f5f4682845863228b91",
     "https://unpkg.com/cytoscape@3.34.3/dist/cytoscape.min.js", "the workflow viewer does not work: it is drawn with this library"),
)


@dataclass(frozen=True)
class Found:
    """What was found of one thing. `fix` is the exact command, or what to do where no one command fits."""

    name: str
    status: str                                             # OK, or what is wrong
    said: str
    effect: str = ""                                        # what does not work because of it
    fix: str = ""


def _quoted(text: str) -> str:
    return shlex.quote(text) if os.name == "posix" else f'"{text}"' if " " in text else text


def _numbers(version: str) -> list[int]:
    """The numbers that a version begins with, for comparing two: "6.0.2" is [6, 0, 2], and "6.0" is [6]."""
    numbers = [int(number) for number in re.findall(r"\d+", (re.match(r"\d+(\.\d+)*", version) or [""])[0])]
    while numbers and not numbers[-1]:
        numbers.pop()
    return numbers


def _python() -> Found:
    here, needed = ".".join(str(n) for n in sys.version_info[:3]), ".".join(str(n) for n in PYTHON)
    if tuple(sys.version_info[:2]) >= PYTHON:
        return Found("Python", "OK", f"{here}, {sys.executable}")
    return Found("Python", "TOO OLD", f"This is {here}, {sys.executable}. {needed} or newer is needed.",
                 "Chaperone is not tested with it, and pip does not install Chaperone for it. The packages were not checked: each Python has its own.",
                 f"Install Python {needed} or newer (https://www.python.org/downloads/). Make an environment with it "
                 f"(README.md, \"Install\"), and run check-install there.")


def _package(name: str, oldest: str, module: str, missing: str, broken: str) -> Found:
    from importlib import metadata                          # not in Python 3.7; `check` skips the packages when Python is too old
    try:
        version = metadata.version(name)
    except metadata.PackageNotFoundError:
        version = ""
    wanted = f'"{name}>={oldest}"'                          # `check` makes one command for all the packages
    try:
        importlib.import_module(module)                     # installed is not enough: it must load
    except Exception as problem:
        if not version and isinstance(problem, ModuleNotFoundError) and problem.name == module:
            return Found(name, "MISSING", f"{oldest} or newer is needed.", f"Without it, {missing}.", wanted)
        return Found(name, "CANNOT BE LOADED", f"{type(problem).__name__}: {problem}", f"Until it loads, {broken}.", wanted)
    if not version:
        return Found(name, "VERSION NOT KNOWN", f"It loads. {oldest} or newer is needed.", "With an older one, some things may not work.", wanted)
    if _numbers(version) < _numbers(oldest):
        return Found(name, "TOO OLD", f"This is {version}. {oldest} or newer is needed.", "With an older one, some things may not work.", wanted)
    return Found(name, "OK", version)


def _file(path: str, version: str, sha256: str, address: str, without: str) -> Found:
    file = Path(__file__).resolve().parent / path
    fix = f"curl -fL -o {_quoted(str(file))} {address}"
    try:
        found = hashlib.sha256(file.read_bytes()).hexdigest()
    except FileNotFoundError:
        return Found(file.name, "MISSING", f"It should be {file}", f"Without it, {without}.", fix)
    except OSError as problem:
        return Found(file.name, "CANNOT BE READ", f"{file} ({type(problem).__name__})", f"Until it can be read, {without}.", fix)
    if found != sha256:
        return Found(file.name, "CHANGED", f"{file} is not the file of version {version}. Its SHA-256 is {found}, and it should be {sha256}.",
                     f"With another file there, {without}.", fix)
    return Found(file.name, "OK", f"{version}, the recorded SHA-256")


def check() -> list[Found]:
    """Everything that was checked, in order. With a Python that is too old, the packages are not."""
    python = _python()
    packages = [_package(*one) for one in PACKAGES] if python.status == "OK" else []
    again = " --force-reinstall" if any(one.status == "CANNOT BE LOADED" for one in packages) else ""
    command = " ".join([f"{_quoted(sys.executable)} -m pip install{again}", *(one.fix for one in packages if one.fix)])
    packages = [replace(one, fix=command) if one.fix else one for one in packages]
    return [python, *packages, *(_file(*one) for one in FILES)]


def report(found: list[Found]) -> str:
    """What the command prints: the verdict, each problem with its command, and what is OK."""
    bad, good = [one for one in found if one.status != "OK"], [one for one in found if one.status == "OK"]
    lines = [f"NOT COMPLETE: {len(bad)} problem{'' if len(bad) == 1 else 's'}." if bad else "OK: nothing is missing.", ""]
    for fix, group in groupby(enumerate(bad, 1), lambda numbered: numbered[1].fix):
        numbers = []
        for number, one in group:
            lines += [f"{number}. {one.name}: {one.status}. {one.said}", f"   {one.effect}"]
            numbers.append(str(number))
        lines += [f"To fix {' and '.join(filter(None, [', '.join(numbers[:-1]), numbers[-1]]))}:", f"  {fix}", ""]
    lines += [f"OK  {one.name} {one.said}" for one in good]
    if bad and found[0].status == "OK":                      # with a Python that is too old, its own line says where to check again
        lines += ["", f"Then check again: {_quoted(sys.executable)} -m chaperone check-install"]
    return "\n".join(lines)


def main() -> int:
    found = check()
    print(report(found))
    return 1 if any(one.status != "OK" for one in found) else 0
