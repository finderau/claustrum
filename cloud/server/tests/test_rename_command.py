"""CLAUSTRUM_RENAME_CMD: an optional command told about each rename tmux confirmed."""

import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest

from test_session_naming import cli, env  # noqa: F401

pytestmark = pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")


@pytest.fixture()
def tmux(monkeypatch):
    """A private tmux server, so nothing here can reach the one the tests may run in."""
    folder = tempfile.TemporaryDirectory(dir="/tmp", prefix="claustrum-test-")
    real, socket = subprocess.run, f"{folder.name}/s"
    monkeypatch.delenv("CLAUSTRUM_RENAME_CMD", raising=False)

    def run(cmd, **kw):
        return real(["tmux", "-S", socket, *cmd[1:]] if cmd[0] == "tmux" else cmd, **kw)

    def call(*args):
        return run(["tmux", *args], capture_output=True, text=True, check=True).stdout.strip()

    call("-f", "/dev/null", "new-session", "-d", "-s", "session01", "-x", "80", "-y", "24")
    pane = call("display-message", "-p", "-t", "session01", "#{pane_id}")
    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setenv("TMUX", f"{socket},1,0")
    monkeypatch.setenv("TMUX_PANE", pane)
    yield SimpleNamespace(call=call, pane=pane, name=lambda: call("display-message", "-p", "-t", pane, "#{session_name}"))
    real(["tmux", "-S", socket, "kill-server"], capture_output=True)
    folder.cleanup()


@pytest.fixture()
def told(tmp_path, monkeypatch):
    """Set the command, and return what it was told so far."""
    out = tmp_path / "told.jsonl"
    script = tmp_path / "a listener.py"
    script.write_text(f"import sys\nopen({str(out)!r}, 'a').write(sys.stdin.read() + chr(10))\n")
    monkeypatch.setenv("CLAUSTRUM_RENAME_CMD", shlex.join([sys.executable, str(script)]))
    return lambda: [json.loads(line) for line in out.read_text().splitlines()] if out.exists() else []


def test_first_prompt_name_is_reported_once(tmux, told):
    assert cli._self_rename_if_generic("migrate the billing cron") == "migrate-billing-cron"
    assert told() == [{"pane": tmux.pane, "old": "session01", "new": "migrate-billing-cron", "automatic": True}]
    assert cli._self_rename_if_generic("migrate the billing cron") is None
    assert len(told()) == 1


def test_the_name_that_stuck_is_reported(tmux, told):
    tmux.call("new-session", "-d", "-s", "migrate-billing-cron")
    assert cli._self_rename_if_generic("migrate the billing cron") == "migrate-billing-cron-2"
    assert [row["new"] for row in told()] == [tmux.name()] == ["migrate-billing-cron-2"]


def test_a_requested_name_is_not_called_automatic(tmux, told):
    assert cli._rename_tmux_session(tmux.pane, "chosen-name") == "chosen-name"
    assert told() == [{"pane": tmux.pane, "old": "session01", "new": "chosen-name", "automatic": False}]


def test_a_rename_that_did_not_happen_is_not_reported(tmux, told):
    assert cli._rename_tmux_session(tmux.pane, "late-name", expected="another-name") is None
    assert cli._rename_tmux_session("%999", "no-pane") is None
    assert cli._rename_tmux_session(tmux.pane, "session01") == "session01"
    assert told() == []


@pytest.mark.parametrize("command", ["", "/no/such/command", "false", "'unbalanced", None])
def test_a_missing_or_failing_command_never_stops_the_rename(tmux, monkeypatch, command):
    if command is not None:
        monkeypatch.setenv("CLAUSTRUM_RENAME_CMD", command)
    assert cli._self_rename_if_generic("migrate the billing cron") == tmux.name() == "migrate-billing-cron"


def test_a_slow_command_is_cut_off(tmux, monkeypatch):
    monkeypatch.setattr(cli, "RENAME_CMD_TIMEOUT", 0.2)
    monkeypatch.setenv("CLAUSTRUM_RENAME_CMD", shlex.join([sys.executable, "-c", "import time; time.sleep(30)"]))
    began = time.monotonic()
    assert cli._self_rename_if_generic("migrate the billing cron") == "migrate-billing-cron"
    assert time.monotonic() - began < 5


def test_a_refined_name_is_reported(env, monkeypatch):  # noqa: F811
    rows = []
    monkeypatch.setattr(cli, "_report_rename", lambda *args, **kw: rows.append((*args, kw["automatic"])))
    assert cli._refine_auto_name("u1") == "claustrum-session-naming"
    assert rows == [("%9", "yo-still-think-have", "claustrum-session-naming", True)]


def test_the_prompt_hook_holds_no_database_lock_while_the_command_runs(tmux, tmp_path, monkeypatch):
    out, database = tmp_path / "lock", tmp_path / ".claustrum" / "state.db"
    script = tmp_path / "writer.py"
    script.write_text(
        "import sqlite3, sys\n"
        f"db = sqlite3.connect({str(database)!r}, timeout=0.2)\n"
        "try: db.execute('BEGIN IMMEDIATE'); result = 'free'\n"
        "except sqlite3.OperationalError as error: result = str(error)\n"
        f"open({str(out)!r}, 'w').write(result)\n")
    hook = {"session_id": "11111111-2222-4333-8444-555555555555", "prompt": "migrate the billing cron", "cwd": str(tmp_path)}
    done = cli.subprocess.run(
        [sys.executable, str(cli.__file__), "hook", "prompt"], input=json.dumps(hook), text=True, capture_output=True, timeout=60,
        env={"PATH": cli.os.environ["PATH"], "HOME": str(tmp_path), "TMUX": cli.os.environ["TMUX"], "TMUX_PANE": tmux.pane,
             "CLAUSTRUM_RENAME_CMD": shlex.join([sys.executable, str(script)])})
    assert (done.returncode, tmux.name()) == (0, "migrate-billing-cron"), done.stderr
    assert out.read_text() == "free"
