"""CLIs from before and after `sessions.orchestrator_id` share one local database: everybody
upgrades at their own pace, and a hook, a heartbeat and a shell can run different versions.

The earlier CLI is the last commit without the column, read from git history.
"""
import importlib.machinery
import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from test_orchestrator_lineage import CHILD, NEW, OLD, PANE, RECORD, THIRD, World, claustrum, w  # noqa: F401

BEFORE = "8409ba1ea61ecc00ba0802ba482f3d7cf35017f6"
ROOT = Path(__file__).resolve().parents[3]
BRIEF = "Read /tmp/plans/brief.md and build it on branch fix/x. " + "Details follow. " * 10


@pytest.fixture(scope="session")
def before_source(tmp_path_factory):
    found = subprocess.run(["git", "-C", str(ROOT), "show", f"{BEFORE}:claustrum"], capture_output=True)
    if found.returncode:
        pytest.skip(f"{BEFORE} is not in this clone's history")
    path = tmp_path_factory.mktemp("before") / "claustrum"
    path.write_bytes(found.stdout)
    return path


@pytest.fixture
def before(w, before_source, monkeypatch):  # noqa: F811
    """The earlier CLI on the same database and stubbed machine as `w`."""
    loader = importlib.machinery.SourceFileLoader("claustrum_cli_before", str(before_source))
    spec = importlib.util.spec_from_loader("claustrum_cli_before", loader)
    m = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "claustrum_cli_before", m)
    loader.exec_module(m)
    assert not hasattr(m, "_stamp_orchestrator")
    for name in ("DB_DIR", "DB_PATH", "_host", "_boot_id", "_hook_agent_pid", "_pid_alive",
                 "_get_session_label", "_pane_rich_name", "_nested_headless", "_live_tmux_panes",
                 "_live_tmux_sessions", "_pane_session_names", "_live_agent_panes",
                 "_write_footer_state", "_should_cloud_send", "_cloud_checkin", "_cloud_update",
                 "_cloud_classify_self", "_spawn_cloud_sync", "_spawn_push_watch", "_spawn_push_all",
                 "_push_prompt", "_self_rename_if_generic", "_close_intents_on_merge"):
        monkeypatch.setattr(m, name, getattr(w.m, name))
    return m


def _use(w, m):  # noqa: F811
    w.m = m
    return w


def _dump(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [{k: r[k] for k in r.keys() if k != "orchestrator_id"}
                for r in db.execute("SELECT * FROM sessions ORDER BY uid")]
    finally:
        db.close()


def test_new_cli_reads_a_database_the_earlier_cli_wrote(w, before):  # noqa: F811
    new = w.m
    _use(w, before)
    w.process(300, pane="%6", label="ordinary")
    w.start(CHILD)
    w.prompt(CHILD, BRIEF)
    w.classify(CHILD)
    rows = _dump(new.DB_PATH)
    db = new.get_db()
    try:
        assert "orchestrator_id" in {r["name"] for r in db.execute("PRAGMA table_info(sessions)")}
        assert db.execute("SELECT COUNT(*) FROM sessions WHERE orchestrator_id IS NOT NULL").fetchone()[0] == 0
    finally:
        db.close()
    assert _dump(new.DB_PATH) == rows, "adding the column rewrote existing rows"
    _use(w, new)
    w.prompt(CHILD)
    assert w.live() == [CHILD]


def test_earlier_cli_works_on_rows_the_new_cli_wrote(w, before):  # noqa: F811
    new = w.m
    w.orchestrator()
    w.process(100)
    w.start(OLD)
    w.classify(OLD)
    _use(w, before)
    w.prompt(OLD)
    w.process(300, pane="%6", label="ordinary")
    w.start(CHILD)
    assert "(local)" in w.run(before.cmd_send, uid=CHILD, to=OLD, type="info", body="hello from before")
    w.run(before.cmd_heartbeat, tmux_session=None)
    assert w.live() == sorted([OLD, CHILD])
    w.process(100)
    assert "hello from before" in w.prompt(OLD)
    w.stop(OLD)
    assert w.row(OLD)["status"] == "done"
    assert w.row(OLD)["orchestrator_id"] == RECORD
    # A rollover handled entirely by the earlier CLI is picked up by the new one.
    w.process(200, replaces=100)
    w.start(NEW)
    assert w.row(NEW)["orchestrator_id"] is None
    _use(w, new)
    w.run(new.cmd_heartbeat, tmux_session=None)
    assert w.row(NEW)["orchestrator_id"] == RECORD
    assert w.live() == sorted([NEW, CHILD])


def _ordinary_day(w):  # noqa: F811
    """Ordinary sessions doing everything this change touches: rich and plain panes, a relaunch,
    a rename, a late SessionEnd, a manual checkin, messages, a duplicate brief and heartbeats."""
    m, seen = w.m, []
    w.bases["%6"] = str(w.tmp / "rich-ordinary")
    w.process(100)
    seen.append(w.start(OLD))
    seen.append(w.prompt(OLD, BRIEF))
    w.classify(OLD)
    w.process(300, pane="%6", label="rich")
    seen.append(w.start(CHILD))
    seen.append(w.run(m.cmd_send, uid=CHILD, to=OLD, type="info", body="one"))
    seen.append(w.run(m.cmd_ask, uid=OLD, to=CHILD, body="two?"))
    seen.append(w.prompt(CHILD))
    seen.append(w.run(m.cmd_reply, uid=CHILD, re=2, body="two"))
    w.process(200, replaces=100)
    seen.append(w.start(NEW))
    seen.append(w.stop(OLD))
    seen.append(w.run(m.cmd_send, uid=CHILD, to=OLD, type="info", body="to a replaced uid"))
    seen.append(w.prompt(NEW))
    w.process(301, pane="%7", label="renamed")
    seen.append(w.start(THIRD))
    with pytest.raises(SystemExit) as blocked:
        w.prompt(THIRD, BRIEF)
    seen.append(blocked.value.code)
    seen.append(w.run(m.cmd_checkin, uid=THIRD, task="t", files=None, cwd="/tmp/x", private=False))
    seen.append(w.run(m.cmd_heartbeat, tmux_session=None))
    w.process(200)
    seen.append(w.stop(NEW))
    seen.append(w.run(m.cmd_heartbeat, tmux_session=None))
    return seen


def test_ordinary_sessions_behave_exactly_as_before(w, before, tmp_path, monkeypatch):  # noqa: F811
    results = []
    for n, m in enumerate((before, w.m)):
        _use(w, m)
        clock = iter(range(1_800_000_000, 1_900_000_000))
        monkeypatch.setattr(m.time, "time", lambda clock=clock: float(next(clock)))
        ids = iter(range(10_000))
        monkeypatch.setattr(m.uuid, "uuid4", lambda ids=ids: type("U", (), {"hex": f"{next(ids):032x}"}))
        where = tmp_path / f"run-{n}"
        where.mkdir()
        monkeypatch.setattr(m, "DB_DIR", where)
        monkeypatch.setattr(m, "DB_PATH", where / "state.db")
        w.alive.clear()
        output = _ordinary_day(w)
        db = m.get_db()
        try:
            tables = {t: [dict(r) for r in db.execute(f"SELECT * FROM {t}")]
                      for t in ("messages", "message_recipients", "claims", "work_starts")}
        finally:
            db.close()
        results.append({"output": output, "sessions": _dump(where / "state.db"), **tables})
    # Timestamps count clock reads, so equal ones also mean the same steps in the same order.
    assert json.dumps(results[0], sort_keys=True) == json.dumps(results[1], sort_keys=True)
