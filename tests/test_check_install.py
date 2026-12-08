"""`python -m chaperone check-install` (chaperone.check_install). Each package here is made by a test, so the tests pass
whatever is installed."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from chaperone import check_install
from chaperone.__main__ import main

REPO = Path(__file__).resolve().parents[1]
HIDE = "import runpy, sys; sys.modules['yaml'] = None; sys.argv = ['chaperone', *sys.argv[1:]]; runpy.run_module('chaperone', run_name='__main__')"


@pytest.fixture
def made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`made(name, version, code)`: a package of that version, whose module `made_<name>` runs `code`. It is the only one checked
    until another is made. With no version it has no metadata; with no code there is no module."""
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(check_install, "PACKAGES", ())
    monkeypatch.setattr(check_install, "FILES", ())

    def _made(name: str, version: str | None, code: str | None) -> None:
        if code is not None:
            (tmp_path / f"made_{name}.py").write_text(code, encoding="utf-8")
        if version is not None:
            info = tmp_path / f"{name}-{version}.dist-info"
            info.mkdir()
            (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
        importlib.invalidate_caches()
        check_install.PACKAGES += ((name, "2.10", f"made_{name}", "what is missing", "what is broken"),)
    yield _made
    for module in [name for name in sys.modules if name.startswith("made_")]:
        del sys.modules[module]


def test_what_is_checked_is_what_pyproject_asks_for() -> None:
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["requires-python"] == ">=" + ".".join(map(str, check_install.PYTHON))
    assert sorted(f"{name}>={oldest}" for name, oldest, *_ in check_install.PACKAGES) == sorted(project["dependencies"])


def test_the_recorded_hash_of_a_file_is_that_of_the_file_shipped() -> None:
    for path, version, sha256, address, _ in check_install.FILES:
        assert hashlib.sha256((REPO / "chaperone" / path).read_bytes()).hexdigest() == sha256
        assert f"@{version}/" in address


@pytest.mark.parametrize(("version", "code", "status", "effect"), [
    ("2.10", "", "OK", ""), ("2.10.1", "", "OK", ""), ("3", "", "OK", ""), ("2.10.0", "", "OK", ""),
    ("2.9.9", "", "TOO OLD", "some things may not work"), ("2", "", "TOO OLD", "some things may not work"),
    (None, None, "MISSING", "what is missing"),
    (None, "", "VERSION NOT KNOWN", "some things may not work"),
    ("2.10", None, "CANNOT BE LOADED", "what is broken"),
    ("2.10", "raise RuntimeError('no')", "CANNOT BE LOADED", "what is broken"),
    ("2.10", "import nothing_of_this_name", "CANNOT BE LOADED", "what is broken"),
    (None, "import nothing_of_this_name", "CANNOT BE LOADED", "what is broken"),
])
def test_the_status_of_a_package(made: Any, version: str | None, code: str | None, status: str, effect: str) -> None:
    made("one", version, code)
    python, package = check_install.check()
    assert (python.status, package.status) == ("OK", status)
    assert effect in package.effect and bool(package.fix) == (status != "OK")
    assert ("--force-reinstall" in package.fix) == (status == "CANNOT BE LOADED")


def test_versions_are_compared_by_their_numbers() -> None:
    numbers = check_install._numbers
    assert numbers("6") == numbers("6.0") == numbers("6.0.0") and numbers("0.9") < numbers("0.30") < numbers("1")
    assert numbers("4.12.0rc1") == numbers("4.12") and numbers("unknown") == []


def test_one_command_fixes_every_package(made: Any, capsys: pytest.CaptureFixture[str]) -> None:
    made("one", None, None)
    made("two", "2.10", "")
    made("three", "1", "")
    assert main(["check-install"]) == 1
    out = capsys.readouterr().out
    command = f'{check_install._quoted(sys.executable)} -m pip install "one>=2.10" "three>=2.10"'
    assert out.startswith("NOT COMPLETE: 2 problems.") and out.count(command) == out.count("pip install") == 1
    assert f"To fix 1 and 2:\n  {command}\n" in out and "\nOK  two 2.10\n" in out
    assert "Then check again:" in out


def test_everything_there_is_said_and_the_exit_code_is_0(made: Any, capsys: pytest.CaptureFixture[str]) -> None:
    made("one", "2.10", "")
    assert main(["check-install"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("OK: nothing is missing.\n") and "To fix" not in out and "check again" not in out


def test_a_python_that_is_too_old_is_said_and_its_packages_are_not_checked(made: Any, monkeypatch, capsys: pytest.CaptureFixture[str]) -> None:
    made("one", None, None)
    monkeypatch.setattr(check_install.sys, "version_info", (3, 12, 9))
    assert main(["check-install"]) == 1
    out = capsys.readouterr().out
    assert "1. Python: TOO OLD. This is 3.12.9" in out and "The packages were not checked" in out
    assert "MISSING" not in out and "pip install" not in out
    assert "Then check again" not in out                     # it would name the Python that is too old


def test_a_file_that_is_missing_changed_or_not_readable(tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(check_install, "PACKAGES", ())
    monkeypatch.setattr(check_install, "__file__", str(tmp_path / "a folder" / "check_install.py"))
    monkeypatch.setattr(check_install, "FILES", (("static/lib.js", "1.2", hashlib.sha256(b"the file").hexdigest(), "https://example.com/lib@1.2.js", "nothing is drawn"),))
    (tmp_path / "a folder" / "static").mkdir(parents=True)
    file = tmp_path / "a folder" / "static" / "lib.js"

    def found() -> tuple[check_install.Found, int, str]:
        code = main(["check-install"])
        return check_install.check()[1], code, capsys.readouterr().out
    one, code, out = found()
    assert (one.status, code) == ("MISSING", 1) and "Without it, nothing is drawn." in out
    assert f"curl -fL -o {check_install._quoted(str(file))} https://example.com/lib@1.2.js" in out
    file.write_bytes(b"the file ")                           # one more character is another file
    one, code, out = found()
    assert (one.status, code) == ("CHANGED", 1) and hashlib.sha256(b"the file ").hexdigest() in out
    file.write_bytes(b"the file")
    assert (found()[0].status, found()[1]) == ("OK", 0)
    file.unlink()
    file.mkdir()                                             # it is there, and cannot be read as a file
    assert (found()[0].status, found()[1]) == ("CANNOT BE READ", 1)


def test_it_answers_when_pyyaml_cannot_be_imported() -> None:
    """In another program, from the start: nothing that `python -m chaperone` imports first may need PyYAML."""
    environment = {name: value for name, value in os.environ.items() if not name.startswith("CHAPERONE_")}
    answer = subprocess.run([sys.executable, "-B", "-c", HIDE, "check-install"], cwd=REPO, env=environment, capture_output=True, text=True, timeout=60)
    assert answer.returncode == 1 and "PyYAML: " in answer.stdout and "only check-install works" in answer.stdout
    assert "Traceback" not in answer.stderr
    imported = subprocess.run([sys.executable, "-B", "-c", "import json, sys, chaperone.__main__; print(json.dumps(sorted(sys.modules)))"],
                              cwd=REPO, env=environment, capture_output=True, text=True, timeout=60, check=True)
    assert "yaml" not in json.loads(imported.stdout)


def test_every_name_of_the_package_is_found_and_no_other() -> None:
    import chaperone
    assert set(chaperone.__all__) == set(chaperone._WHERE)
    for name in chaperone.__all__:
        assert getattr(chaperone, name).__name__ == name
    with pytest.raises(AttributeError, match="no attribute 'nothing'"):
        chaperone.nothing


@pytest.mark.parametrize("command", [["start"], ["run", "examples/simple_refund"]])
def test_without_a_package_of_the_page_nothing_starts_and_the_old_page_is_not_served(command: list[str], tmp_path: Path, monkeypatch,
                                                                                    capsys: pytest.CaptureFixture[str]) -> None:
    find = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *more: None if name == "uvicorn" else find(name, *more))
    monkeypatch.chdir(REPO)
    assert main([*command, "--defaults-only", "--state", str(tmp_path / "state")]) == 2
    out = capsys.readouterr().out
    assert out.startswith("NOT STARTED: uvicorn not installed. The page needs it.\n")
    assert "pip install -e ." in out and "python -m chaperone check-install" in out and "the page is at" not in out


def test_the_version_the_page_displays_is_the_one_of_pyproject() -> None:
    import chaperone
    assert chaperone.__version__ == tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
