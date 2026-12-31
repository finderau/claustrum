"""An Orchestrator keeps one Claustrum identity across rollovers: each rollover is a new
conversation (new uid) for the same Conductor record.

Local sqlite in a tmp dir; tmux, processes and the cloud are stubbed.
"""
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import types
from pathlib import Path

import pytest

_CLI_PATH = Path(__file__).resolve().parents[3] / "claustrum"


def _load_cli():
    loader = importlib.machinery.SourceFileLoader("claustrum_cli_lineage", str(_CLI_PATH))
    spec = importlib.util.spec_from_loader("claustrum_cli_lineage", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["claustrum_cli_lineage"] = mod
    loader.exec_module(mod)
    return mod


claustrum = _load_cli()

RECORD = "449001cd-0000-4000-8000-000000000001"
OTHER_RECORD = "449001cd-0000-4000-8000-000000000002"
OLD = "aaaaaaaa-1111-4222-8333-444444444444"
NEW = "bbbbbbbb-1111-4222-8333-444444444444"
THIRD = "cccccccc-1111-4222-8333-444444444444"
CHILD = "dddddddd-1111-4222-8333-444444444444"
PANE = "%5"


class World:
    """The machine state the CLI reads: rich panes, live pids, and this process's env."""

    def __init__(self, m, tmp_path, monkeypatch):
        self.m, self.tmp, self.mp = m, tmp_path, monkeypatch
        self.bases, self.alive, self.pid, self.label = {}, set(), None, "orch"
        self.classified = []

    def orchestrator(self, pane=PANE, record=RECORD):
        base = str(self.tmp / f"rich-{pane[1:]}")
        path = Path(f"{base}.orchestrator-mcp.json")
        path.write_text(json.dumps({"mcpServers": {"conductor-orchestrator": {"env": {
            "CONDUCTOR_ORCHESTRATOR_ID": record, "CONDUCTOR_ORCHESTRATOR_RICH_BASE": base}}}}))
        path.chmod(0o600)
        self.bases[pane] = base
        return path

    def process(self, pid, pane=PANE, label="orch", replaces=None):
        self.alive.discard(replaces)
        self.alive.add(pid)
        self.pid, self.label = pid, label
        self.mp.setenv("TMUX_PANE", pane)

    def hook(self, fn, uid, **payload):
        self.mp.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": uid, "cwd": "/tmp/x", **payload})))
        out = io.StringIO()
        self.mp.setattr("sys.stdout", out)
        fn(None)
        return out.getvalue()

    def start(self, uid, source="startup"):
        return self.hook(self.m.hook_start, uid, source=source)

    def prompt(self, uid, text="carry on"):
        return self.hook(self.m.hook_prompt, uid, prompt=text)

    def stop(self, uid):
        return self.hook(self.m.hook_stop, uid, reason="other")

    def run(self, fn, **kw):
        out = io.StringIO()
        self.mp.setattr("sys.stdout", out)
        fn(types.SimpleNamespace(**kw))
        return out.getvalue()

    def sql(self, query, *args):
        db = self.m.get_db()
        try:
            rows = db.execute(query, args).fetchall()
            db.commit()
            return rows
        finally:
            db.close()

    def row(self, uid):
        return dict(self.sql("SELECT * FROM sessions WHERE uid = ?", uid)[0])

    def classify(self, uid, topic="conductor-orchestration", domain="conductor"):
        self.sql("UPDATE sessions SET topic = ?, domain = ?, topic_confidence = 90, "
                 "classify_locked = 1 WHERE uid = ?", topic, domain, uid)

    def live(self):
        return [r["uid"] for r in self.sql("SELECT uid FROM sessions WHERE status = 'active' ORDER BY uid")]


@pytest.fixture
def w(tmp_path, monkeypatch):
    m = claustrum
    world = World(m, tmp_path, monkeypatch)
    monkeypatch.setattr(m, "DB_DIR", tmp_path)
    monkeypatch.setattr(m, "DB_PATH", tmp_path / "state.db")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    for k in ("CLAUSTRUM_NO_INJECT", "WA_CLEAN_SESSION", "CLAUSTRUM_SOCKET_PUSH", "CLAUSTRUM_NESTED",
              "CLAUDE_CODE_SESSION_ID", "CLAUSTRUM_CLASSIFY_CMD", "CLAUSTRUM_DUPLICATE_WORK",
              "CLAUSTRUM_PRIVATE", "WA_PRIVATE_SESSION"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(m, "_host", lambda: "h")
    monkeypatch.setattr(m, "_boot_id", lambda: "b")
    monkeypatch.setattr(m, "_hook_agent_pid", lambda: world.pid)
    monkeypatch.setattr(m, "_pid_alive", lambda pid, *a: not pid or pid in world.alive)
    monkeypatch.setattr(m, "_get_session_label", lambda: world.label)
    monkeypatch.setattr(m, "_pane_rich_name", lambda p: (True, "orch" if p in world.bases else None))
    monkeypatch.setattr(m, "_pane_rich_bases", lambda: dict(world.bases))
    monkeypatch.setattr(m, "_nested_headless", lambda *a, **k: False)
    monkeypatch.setattr(m, "_live_tmux_panes", lambda: {PANE, "%6", "%7"})
    monkeypatch.setattr(m, "_live_tmux_sessions", lambda: None)
    monkeypatch.setattr(m, "_pane_session_names", lambda: {})
    monkeypatch.setattr(m, "_live_agent_panes", lambda: None)
    monkeypatch.setattr(m, "_write_footer_state", lambda *a: None)
    monkeypatch.setattr(m, "_should_cloud_send", lambda *a, **k: False)
    monkeypatch.setattr(m, "_cloud_checkin", lambda *a, **k: None)
    monkeypatch.setattr(m, "_cloud_update", lambda *a, **k: None)
    monkeypatch.setattr(m, "_cloud_classify_self",
                        lambda uid, topic, **k: world.classified.append((uid, topic, k["domain"])))
    monkeypatch.setattr(m, "_spawn_cloud_sync", lambda *a: None)
    monkeypatch.setattr(m, "_spawn_push_watch", lambda *a, **k: None)
    monkeypatch.setattr(m, "_spawn_push_all", lambda: None)
    monkeypatch.setattr(m, "_push_prompt", lambda *a: False)
    monkeypatch.setattr(m, "_self_rename_if_generic", lambda *a, **k: None)
    monkeypatch.setattr(m, "_close_intents_on_merge", lambda *a, **k: None)
    return world


def _rolled(w, label="orch", ended=True):
    """One classified Orchestrator conversation, replaced by a new one."""
    w.orchestrator()
    w.process(100)
    w.start(OLD)
    w.classify(OLD)
    if ended:
        w.stop(OLD)
    w.process(200, label=label, replaces=100)
    w.start(NEW)


def test_rollover_keeps_one_identity(w):
    _rolled(w)
    old, new = w.row(OLD), w.row(NEW)
    assert old["orchestrator_id"] == new["orchestrator_id"] == RECORD
    assert (old["status"], new["status"]) == ("superseded", "active")
    assert (new["topic"], new["domain"], new["classify_locked"]) == \
        ("conductor-orchestration", "conductor", 1)


@pytest.mark.parametrize("status", ["done", "dead", "paused", "stale"])
def test_rename_and_reaped_predecessor_still_carry(w, status):
    w.orchestrator()
    w.process(100)
    w.start(OLD)
    w.classify(OLD)
    w.sql("UPDATE sessions SET status = ?, task = 'plan the soak' WHERE uid = ?", status, OLD)
    w.process(200, label="renamed", replaces=100)
    w.start(NEW)
    assert w.row(NEW)["topic"] == "conductor-orchestration"
    assert w.row(NEW)["task"] == "plan the soak"
    assert w.row(OLD)["status"] == "superseded"


def test_carries_across_many_rollovers_without_extra_rows(w):
    w.orchestrator()
    uids = [f"{n:08x}-1111-4222-8333-444444444444" for n in range(1, 7)]
    for n, uid in enumerate(uids):
        w.process(100 + n, label=f"name-{n}", replaces=99 + n)
        w.start(uid)
        if n == 0:
            w.classify(uid)
        w.prompt(uid)
        assert w.live() == [uid]
        assert w.row(uid)["topic"] == "conductor-orchestration"
        w.stop(uid)
    assert len(w.sql("SELECT uid FROM sessions")) == len(uids)


def test_first_wake_after_a_rollover_is_not_a_duplicate_opening(w):
    brief = "Read /tmp/plans/brief.md and build it on branch fix/x. " + "Details follow. " * 10
    w.process(300, pane="%6", label="child")
    w.start(CHILD)
    w.prompt(CHILD, brief)
    _rolled(w)
    w.prompt(NEW, "[child worker finished] Done per /tmp/plans/brief.md: pushed branch fix/x. " + "Notes. " * 20)
    assert not w.sql("SELECT 1 FROM work_starts WHERE uid = ?", NEW)


def test_first_wake_while_the_old_process_still_exits_is_not_blocked(w):
    brief = "Read /tmp/plans/brief.md and build it on branch fix/x. " + "Details follow. " * 10
    w.process(300, pane="%6", label="child")
    w.start(CHILD)
    w.prompt(CHILD, brief)
    w.orchestrator()
    w.process(100)
    w.start(OLD)
    w.process(200)
    w.start(NEW)
    assert w.row(OLD)["status"] == "active"
    w.prompt(NEW, brief)
    w.alive.discard(100)
    w.prompt(NEW)
    assert w.row(OLD)["status"] == "superseded"


def test_an_ordinary_session_is_still_checked_for_duplicate_work(w):
    brief = "Read /tmp/plans/brief.md and build it on branch fix/x. " + "Details follow. " * 10
    w.process(300, pane="%6", label="one")
    w.start(CHILD)
    w.prompt(CHILD, brief)
    w.process(301, pane="%7", label="two")
    w.start(THIRD)
    with pytest.raises(SystemExit) as blocked:
        w.prompt(THIRD, brief)
    assert blocked.value.code == 2


def test_late_session_end_leaves_the_replaced_row_superseded(w):
    _rolled(w, ended=False)
    w.stop(OLD)
    assert w.row(OLD)["status"] == "superseded"
    assert w.row(NEW)["status"] == "active"


def test_unread_messages_move_to_the_new_conversation(w):
    w.orchestrator()
    w.process(100)
    w.start(OLD)
    w.process(300, pane="%6", label="child")
    w.start(CHILD)
    w.run(w.m.cmd_send, uid=CHILD, to=OLD, type="info", body="before the rollover")
    w.process(200, replaces=100)
    w.start(NEW)
    assert "before the rollover" in w.prompt(NEW)


@pytest.mark.parametrize("target", [OLD, OLD[:12]])
def test_send_to_an_earlier_uid_reaches_the_current_conversation(w, target):
    _rolled(w)
    w.process(300, pane="%6", label="child")
    w.start(CHILD)
    out = w.run(w.m.cmd_send, uid=CHILD, to=target, type="info", body="to the old uid")
    assert "(local)" in out
    w.process(200)
    assert "to the old uid" in w.prompt(NEW)


def test_send_between_conversations_waits_for_the_next_one(w):
    w.orchestrator()
    w.process(100)
    w.start(OLD)
    w.stop(OLD)
    w.process(300, pane="%6", label="child")
    w.start(CHILD)
    out = w.run(w.m.cmd_send, uid=CHILD, to=OLD, type="info", body="in the gap")
    assert out.startswith("Queued for")
    w.process(200, replaces=100)
    w.start(NEW)
    assert "in the gap" in w.prompt(NEW)


def test_answers_cross_a_rollover_both_ways(w):
    w.orchestrator()
    w.process(100)
    w.start(OLD)
    w.process(300, pane="%6", label="child")
    w.start(CHILD)
    w.run(w.m.cmd_ask, uid=OLD, to=CHILD, body="which port?")
    w.run(w.m.cmd_ask, uid=CHILD, to=OLD, body="which branch?")
    from_old, from_child = [r["id"] for r in w.sql("SELECT id FROM messages WHERE type = 'question' ORDER BY id")]
    w.sql("UPDATE messages SET read_at = 1 WHERE id = ?", from_child)
    w.process(200, replaces=100)
    w.start(NEW)
    w.run(w.m.cmd_reply, uid=CHILD, re=from_old, body="5432")
    assert "5432" in w.prompt(NEW)
    w.run(w.m.cmd_reply, uid=NEW, re=from_child, body="main")
    assert w.sql("SELECT 1 FROM messages WHERE type = 'reply' AND to_uid = ?", CHILD)


def test_two_orchestrators_stay_separate(w):
    _rolled(w)
    w.orchestrator(pane="%6", record=OTHER_RECORD)
    w.process(400, pane="%6", label="orch")
    w.start(THIRD)
    assert w.live() == sorted([NEW, THIRD])
    assert not w.row(THIRD)["topic"]


def test_a_running_earlier_conversation_is_not_retired(w):
    w.orchestrator()
    w.orchestrator(pane="%6")
    w.process(100)
    w.start(OLD)
    w.process(200, pane="%6")
    w.start(NEW)
    assert w.live() == sorted([OLD, NEW])


def _codex_tick(w, monkeypatch, panes):
    monkeypatch.setattr(w.m, "_find_codex_by_pid", lambda pid: None)
    monkeypatch.setattr(w.m, "_live_agent_panes",
                        lambda: {pane: (pid, "codex", "/tmp/x") for pane, pid in panes.items()})
    w.run(w.m.cmd_heartbeat, tmux_session=None)


def test_a_running_codex_conversation_in_another_pane_is_not_retired(w, monkeypatch):
    w.orchestrator()
    w.orchestrator(pane="%6")
    w.alive |= {100, 200}
    _codex_tick(w, monkeypatch, {PANE: 100})
    _codex_tick(w, monkeypatch, {PANE: 100, "%6": 200})
    assert w.live() == [f"tmux-h-{PANE}-100", "tmux-h-%6-200"]
    w.alive.discard(100)
    _codex_tick(w, monkeypatch, {"%6": 200})
    assert w.live() == ["tmux-h-%6-200"]


@pytest.mark.parametrize("attempts, pending", [(claustrum.PUSH_RETRIES, 0), (3, 1)])
def test_an_undelivered_message_is_pushed_to_a_codex_successor(w, monkeypatch, attempts, pending):
    w.orchestrator()
    w.process(300, pane="%6", label="child")
    w.start(CHILD)
    w.process(100)
    _codex_tick(w, monkeypatch, {PANE: 100})
    old, new = f"tmux-h-{PANE}-100", f"tmux-h-{PANE}-200"
    w.run(w.m.cmd_send, uid=CHILD, to=old, type="info", body="still unread")
    w.sql("UPDATE messages SET push_attempts = ?, push_pending = ?, read_at = NULL WHERE to_uid = ?",
          attempts, pending, old)
    w.process(200, replaces=100)
    _codex_tick(w, monkeypatch, {PANE: 200})
    pushed = []
    monkeypatch.setattr(w.m, "_push_prompt", lambda session, text, qid=None: pushed.append(text) or True)
    db = w.m.get_db()
    try:
        w.m._drain_all_pushes(db)
        w.m._drain_all_pushes(db)
    finally:
        db.close()
    assert len(pushed) == 1 and "still unread" in pushed[0]
    assert dict(w.sql("SELECT to_uid, push_pending FROM messages WHERE body = 'still unread'")[0]) == \
        {"to_uid": new, "push_pending": 0}


def test_nested_run_in_the_orchestrator_pane_is_not_the_orchestrator(w, monkeypatch):
    w.orchestrator()
    w.process(100)
    w.start(OLD)
    monkeypatch.setenv("CLAUSTRUM_NESTED", "1")
    monkeypatch.setattr(w.m, "_nested_headless", lambda *a, **k: True)
    w.process(500)
    w.start(THIRD)
    w.run(w.m.cmd_heartbeat, tmux_session=None)
    assert w.row(THIRD)["orchestrator_id"] is None
    assert w.row(OLD)["status"] == "active"


def test_private_conversation_does_not_leak_into_a_public_one(w, monkeypatch):
    w.orchestrator()
    w.process(100)
    monkeypatch.setenv("CLAUSTRUM_PRIVATE", "1")
    w.start(OLD)
    w.classify(OLD, topic="secret-topic")
    w.sql("UPDATE sessions SET task = 'secret task' WHERE uid = ?", OLD)
    monkeypatch.delenv("CLAUSTRUM_PRIVATE")
    w.process(200, label="renamed", replaces=100)
    w.start(NEW)
    assert not w.row(NEW)["topic"] and not w.row(NEW)["task"]


def test_nothing_is_carried_from_before_a_clear(w):
    w.orchestrator()
    w.process(100)
    w.start(OLD)
    w.classify(OLD)
    w.sql("UPDATE sessions SET status = 'done', task = 'before the clear', last_seen = 1 WHERE uid = ?", OLD)
    w.sql("INSERT INTO sessions (uid, status, last_seen, started_at, host, orchestrator_id, end_reason, "
          "task) VALUES (?, 'done', 2, 2, 'h', ?, 'clear', 'cleared')", THIRD, RECORD)
    w.process(200, label="renamed", replaces=100)
    w.start(NEW)
    assert not w.row(NEW)["topic"] and not w.row(NEW)["task"]


def test_config_is_trusted_only_when_private_and_naming_its_base(w, tmp_path):
    path = w.orchestrator()
    base = w.bases[PANE]
    assert w.m._orchestrator_of_base(base) == RECORD
    path.chmod(0o644)
    assert w.m._orchestrator_of_base(base) is None
    path.chmod(0o600)
    copy = tmp_path / "copy.orchestrator-mcp.json"
    copy.write_text(path.read_text())
    copy.chmod(0o600)
    assert w.m._orchestrator_of_base(str(tmp_path / "copy")) is None
    link = str(tmp_path / "link")
    target = tmp_path / "target.json"
    target.write_text(path.read_text().replace(base, link))
    target.chmod(0o600)
    os.symlink(target, f"{link}.orchestrator-mcp.json")
    assert w.m._orchestrator_of_base(link) is None
    os.unlink(f"{link}.orchestrator-mcp.json")
    os.rename(target, f"{link}.orchestrator-mcp.json")
    assert w.m._orchestrator_of_base(link) == RECORD, "only the symlink was refused"
    os.mkfifo(tmp_path / "fifo.orchestrator-mcp.json", 0o600)
    assert w.m._orchestrator_of_base(str(tmp_path / "fifo")) is None
    path.write_text("not json")
    assert w.m._orchestrator_of_base(base) is None
    assert w.m._orchestrator_of_base(None) is None


def test_codex_placeholders_carry_through_the_heartbeat(w, monkeypatch):
    w.orchestrator()
    monkeypatch.setattr(w.m, "_find_codex_by_pid", lambda pid: None)
    for pid, before in ((100, None), (200, 100)):
        w.process(pid, replaces=before)
        monkeypatch.setattr(w.m, "_live_agent_panes", lambda pid=pid: {PANE: (pid, "codex", "/tmp/x")})
        w.run(w.m.cmd_heartbeat, tmux_session=None)
        if before is None:
            w.classify(f"tmux-h-{PANE}-100")
    old, new = w.row(f"tmux-h-{PANE}-100"), w.row(f"tmux-h-{PANE}-200")
    assert w.live() == [new["uid"]]
    assert old["status"] == "superseded"
    assert (new["orchestrator_id"], new["topic"]) == (RECORD, "conductor-orchestration")


def test_antigravity_checkins_carry(w):
    w.orchestrator()
    for pid, uid in ((100, OLD), (200, NEW)):
        w.process(pid, label=f"agy-{pid}", replaces=100)
        w.sql("UPDATE sessions SET status = 'done'")
        w.run(w.m.cmd_checkin, uid=uid, task="agy session", files=None, cwd="/tmp/x", private=False)
        if uid == OLD:
            w.classify(OLD)
    assert w.live() == [NEW]
    assert w.row(NEW)["topic"] == "conductor-orchestration"


def test_a_placeholder_guess_stays_open_to_reclassification(w, monkeypatch):
    w.orchestrator()
    w.process(100)
    monkeypatch.setattr(w.m, "_find_antigravity_by_pid", lambda pid: None)
    monkeypatch.setattr(w.m, "_live_agent_panes", lambda: {PANE: (100, "antigravity", "/tmp/x")})
    w.run(w.m.cmd_heartbeat, tmux_session=None)
    w.classify(f"tmux-h-{PANE}-100")
    w.run(w.m.cmd_checkin, uid=NEW, task="agy session", files=None, cwd="/tmp/x", private=False)
    assert w.row(NEW)["topic"] == "conductor-orchestration"
    assert not w.row(NEW)["classify_locked"]


def test_gemini_hooks_carry(w):
    w.orchestrator()
    for pid, uid in ((100, OLD), (200, NEW)):
        w.process(pid, label=f"gemini-{pid}", replaces=100)
        w.hook(w.m.hook_start, uid, source="startup", hook_event_name="SessionStart")
        w.hook(w.m.hook_prompt, uid, prompt="carry on", hook_event_name="BeforeAgent")
        if uid == OLD:
            w.classify(OLD)
    assert w.live() == [NEW]
    assert w.row(NEW)["topic"] == "conductor-orchestration"


def test_heartbeat_links_a_session_registered_before_the_upgrade(w):
    w.process(100)
    w.start(OLD)
    w.sql("UPDATE sessions SET rich = 1 WHERE uid = ?", OLD)
    w.orchestrator()
    w.run(w.m.cmd_heartbeat, tmux_session=None)
    assert w.row(OLD)["orchestrator_id"] == RECORD


def test_cloud_learns_the_carried_topic_once(w):
    _rolled(w)
    w.m._publish_carried_topic(NEW, {"topic": None})
    w.m._publish_carried_topic(NEW, {"topic": "conductor-orchestration"})
    w.m._publish_carried_topic(NEW, None)
    assert w.classified == [(NEW, "conductor-orchestration", "conductor")]


def test_cloud_topic_is_not_pushed_for_ordinary_or_private_sessions(w):
    w.process(100, pane="%6")
    w.start(THIRD)
    w.classify(THIRD)
    _rolled(w)
    w.sql("UPDATE sessions SET private = 1 WHERE uid = ?", NEW)
    for uid in (THIRD, NEW):
        w.m._publish_carried_topic(uid, {"topic": None})
    assert w.classified == []
