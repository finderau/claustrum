"""Per-session reads for local broadcasts in the `claustrum` CLI client.

A broadcast (messages.to_uid IS NULL) gets a message_recipients row for each
live session at send time and is read per session, so every recipient sees it
once. Directed messages keep using messages.read_at.

No DB server, no cloud: local sqlite goes to a tmp dir and every _cloud_* call
is stubbed.
"""
import importlib.machinery
import importlib.util
import io
import json
import sqlite3
import sys
import types
from pathlib import Path

import pytest

_CLI_PATH = Path(__file__).resolve().parents[3] / "claustrum"


def _load_cli():
    loader = importlib.machinery.SourceFileLoader("claustrum_cli_acks", str(_CLI_PATH))
    spec = importlib.util.spec_from_loader("claustrum_cli_acks", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["claustrum_cli_acks"] = mod
    loader.exec_module(mod)
    return mod


claustrum = _load_cli()


@pytest.fixture
def m(tmp_path, monkeypatch):
    monkeypatch.setattr(claustrum, "DB_DIR", tmp_path)
    monkeypatch.setattr(claustrum, "DB_PATH", tmp_path / "state.db")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    for k in ("CLAUSTRUM_NO_INJECT", "WA_CLEAN_SESSION", "CLAUSTRUM_SOCKET_PUSH",
              "TMUX_PANE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CLAUSTRUM_DUPLICATE_WORK", "0")
    monkeypatch.setattr(claustrum, "_should_cloud_send", lambda *a, **k: False)
    monkeypatch.setattr(claustrum, "_nested_headless", lambda *a, **k: False)
    monkeypatch.setattr(claustrum, "_close_intents_on_merge", lambda *a, **k: None)
    monkeypatch.setattr(claustrum, "_reap_dead", lambda db, now: [])
    monkeypatch.setattr(claustrum, "_get_session_label", lambda: "acks-test")
    monkeypatch.setattr(claustrum, "_self_rename_if_generic", lambda *a, **k: None)
    monkeypatch.setattr(claustrum, "_spawn_cloud_sync", lambda u, c: None)
    monkeypatch.setattr(claustrum, "_cloud_cache_path",
                        lambda u: tmp_path / "cloud-cache" / f"{u}.json")
    monkeypatch.setattr(claustrum, "_inbox_path",
                        lambda u: tmp_path / "inbox" / f"{u}.json")
    return claustrum


def _start(m, *uids):
    db = m.get_db()
    for uid in uids:
        m._ensure_session(db, uid, "/tmp/x")
    db.commit()
    db.close()


def _send(m, from_uid, to, body, at=None):
    db = m.get_db()
    m._insert_message(db, from_uid, None if to == "all" else to, "info", body, at)
    db.commit()
    db.close()


def _prompt(m, monkeypatch, uid):
    payload = {"session_id": uid, "cwd": "/tmp/x", "prompt": "carry on",
               "transcript_path": None}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    buf = io.StringIO()
    monkeypatch.setattr("sys.stdout", buf)
    m.hook_prompt(None)
    return buf.getvalue()


def _read(m, uid):
    """Bodies `uid` is shown on its next prompt, marking them read."""
    db = m.get_db()
    rows = m._unread_messages(db, uid)
    m._mark_read(db, uid, rows, m.time.time())
    db.commit()
    db.close()
    return [r["body"] for r in rows]


def _purge(m, cutoff):
    db = m.get_db()
    n = m._purge_messages(db, cutoff)
    db.commit()
    db.close()
    return n


def _register_clean(m, uid, event):
    path = Path(m._clean_registry_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"1700000000\t$1\t1700000000\tclaude\t{uid}\tclean-test\t{event}\n")


def _count(m, sql, *params):
    db = m.get_db()
    try:
        return db.execute(sql, params).fetchone()[0]
    finally:
        db.close()


def test_each_session_reads_a_broadcast_once(m, monkeypatch):
    _start(m, "a", "b", "sender")
    _send(m, "sender", "all", "renamed UserService")
    assert "renamed UserService" in _prompt(m, monkeypatch, "a")
    assert "renamed UserService" in _prompt(m, monkeypatch, "b")
    assert "renamed UserService" not in _prompt(m, monkeypatch, "a")
    assert "renamed UserService" not in _prompt(m, monkeypatch, "b")
    assert _count(m, "SELECT COUNT(*) FROM message_recipients WHERE read_at IS NOT NULL") == 2
    assert _count(m, "SELECT COUNT(*) FROM messages WHERE read_at IS NOT NULL") == 0


def test_send_command_broadcast_reaches_every_session(m, capsys):
    _start(m, "a", "b", "sender")
    m.cmd_send(types.SimpleNamespace(uid="sender", to="all", to_email=None,
                                     type="info", body="heads up"))
    assert _read(m, "a") == ["heads up"]
    assert _read(m, "b") == ["heads up"]
    assert _read(m, "sender") == []


def test_placeholders_and_finished_sessions_are_not_recipients(m):
    _start(m, "a", "tmux-host-%3-1234", "finished", "paused", "sender")
    db = m.get_db()
    db.execute("UPDATE sessions SET status = 'done' WHERE uid = 'finished'")
    db.execute("UPDATE sessions SET status = 'paused' WHERE uid = 'paused'")
    db.commit()
    db.close()
    _send(m, "sender", "all", "hello")
    uids = {r[0] for r in sqlite3.connect(str(m.DB_PATH)).execute(
        "SELECT uid FROM message_recipients")}
    assert uids == {"a", "paused"}


def test_pane_successor_inherits_unread_broadcasts(m, monkeypatch):
    monkeypatch.setattr(m, "_host", lambda: "host-1")
    monkeypatch.setattr(m, "_boot_id", lambda: "boot-1")
    monkeypatch.setattr(m, "_is_live_peer", lambda *a, **k: False)
    monkeypatch.setenv("TMUX_PANE", "%5")
    _start(m, "before")
    monkeypatch.delenv("TMUX_PANE")
    _start(m, "sender")
    _send(m, "sender", "all", "renamed UserService", at=m.time.time() - 900)
    monkeypatch.setenv("TMUX_PANE", "%5")
    _start(m, "after")
    assert _read(m, "after") == ["renamed UserService"]
    db = m.get_db()
    assert db.execute("SELECT status FROM sessions WHERE uid = 'before'").fetchone()[0] \
        == "superseded"
    assert m._purge_messages(db, m.time.time()) == 1
    db.close()


def test_pane_successor_inherits_from_reaped_predecessor(m, monkeypatch):
    monkeypatch.setattr(m, "_host", lambda: "host-1")
    monkeypatch.setattr(m, "_boot_id", lambda: "boot-1")
    monkeypatch.setenv("TMUX_PANE", "%5")
    _start(m, "before")
    monkeypatch.delenv("TMUX_PANE")
    _start(m, "sender")
    _send(m, "sender", "all", "renamed UserService")
    db = m.get_db()
    db.execute("UPDATE sessions SET status = 'dead' WHERE uid = 'before'")
    db.commit()
    db.close()
    monkeypatch.setenv("TMUX_PANE", "%5")
    _start(m, "after")
    assert _read(m, "after") == ["renamed UserService"]


def _pane_with_live_predecessor(m, monkeypatch, successor):
    """'before' is still running in pane %5 when `successor` registers there,
    so the checkin can't retire it; then it ends. Returns with a broadcast
    'before' never read, sent before `successor` existed."""
    monkeypatch.setattr(m, "_host", lambda: "host-1")
    monkeypatch.setattr(m, "_boot_id", lambda: "boot-1")
    monkeypatch.setattr(m, "_is_live_peer", lambda *a, **k: True)
    monkeypatch.setenv("TMUX_PANE", "%5")
    _start(m, "before")
    monkeypatch.delenv("TMUX_PANE")
    _start(m, "sender")
    _send(m, "sender", "all", "renamed UserService", at=m.time.time() - 900)
    monkeypatch.setenv("TMUX_PANE", "%5")
    _start(m, successor)
    db = m.get_db()
    assert db.execute("SELECT status FROM sessions WHERE uid = 'before'").fetchone()[0] \
        == "active"
    db.execute("UPDATE sessions SET status = 'done' WHERE uid = 'before'")
    db.commit()
    db.close()


def _heartbeat_retire(m):
    db = m.get_db()
    retired = m._retire_superseded_panes(db)
    m._purge_messages(db, m.time.time() - m.CLEANUP_SECONDS)
    db.commit()
    db.close()
    return retired


def test_heartbeat_retire_hands_unread_broadcasts_to_pane_successor(m, monkeypatch):
    _pane_with_live_predecessor(m, monkeypatch, "after")
    assert _heartbeat_retire(m) == ["before"]
    assert _read(m, "after") == ["renamed UserService"]
    assert _count(m, "SELECT COUNT(*) FROM message_recipients WHERE uid = 'before'") == 0


def test_successor_is_not_handed_its_own_broadcast(m, monkeypatch):
    monkeypatch.setattr(m, "_host", lambda: "host-1")
    monkeypatch.setattr(m, "_boot_id", lambda: "boot-1")
    monkeypatch.setattr(m, "_is_live_peer", lambda *a, **k: True)
    monkeypatch.setenv("TMUX_PANE", "%5")
    _start(m, "before", "after")
    _send(m, "after", "all", "pushed the fix")
    db = m.get_db()
    db.execute("UPDATE sessions SET status = 'done' WHERE uid = 'before'")
    db.commit()
    db.close()
    assert _heartbeat_retire(m) == ["before"]
    assert _read(m, "after") == []
    assert _count(m, "SELECT COUNT(*) FROM message_recipients WHERE uid = 'before'") == 0


def test_heartbeat_retire_relays_through_placeholder(m, monkeypatch):
    _pane_with_live_predecessor(m, monkeypatch, "tmux-host-1-%5-1")
    assert _heartbeat_retire(m) == ["before"]
    monkeypatch.setattr(m, "_is_live_peer", lambda *a, **k: False)
    _start(m, "after")
    assert _read(m, "after") == ["renamed UserService"]


def test_successor_takes_broadcasts_of_a_predecessor_dedup_reaped(m, monkeypatch):
    _pane_with_live_predecessor(m, monkeypatch, "after")
    db = m.get_db()
    db.execute("UPDATE sessions SET status = 'dead' WHERE uid = 'before'")
    db.commit()
    db.close()
    _heartbeat_retire(m)
    _start(m, "after")
    assert _read(m, "after") == ["renamed UserService"]


def test_heartbeat_retire_gives_nothing_to_a_pane_reused_after_reboot(m, monkeypatch):
    _pane_with_live_predecessor(m, monkeypatch, "after")
    db = m.get_db()
    db.execute("UPDATE sessions SET boot_id = 'boot-0' WHERE uid = 'before'")
    db.commit()
    db.close()
    assert _heartbeat_retire(m) == ["before"]
    assert _read(m, "after") == []


def test_heartbeat_retire_keeps_a_predecessor_of_unknown_boot_pending(m, monkeypatch):
    _pane_with_live_predecessor(m, monkeypatch, "after")
    db = m.get_db()
    db.execute("UPDATE sessions SET boot_id = NULL WHERE uid = 'before'")
    db.commit()
    db.close()
    assert _heartbeat_retire(m) == []
    assert _count(m, "SELECT COUNT(*) FROM messages") == 1
    assert _count(m, "SELECT COUNT(*) FROM message_recipients "
                     "WHERE uid = 'before' AND read_at IS NULL") == 1


def test_heartbeat_retire_supersedes_unknown_boot_with_nothing_pending(m, monkeypatch):
    _pane_with_live_predecessor(m, monkeypatch, "after")
    db = m.get_db()
    db.execute("UPDATE sessions SET boot_id = NULL WHERE uid = 'before'")
    db.execute("UPDATE message_recipients SET read_at = 1 WHERE uid = 'before'")
    db.commit()
    db.close()
    assert _heartbeat_retire(m) == ["before"]


def test_heartbeat_retire_prefers_the_longest_running_live_peer(m, monkeypatch):
    _pane_with_live_predecessor(m, monkeypatch, "after")
    _start(m, "headless")
    db = m.get_db()
    db.execute("UPDATE sessions SET started_at = started_at + 60 WHERE uid = 'headless'")
    db.commit()
    db.close()
    _heartbeat_retire(m)
    assert _read(m, "headless") == []
    assert _read(m, "after") == ["renamed UserService"]


def test_broadcast_past_ttl_is_not_shown(m):
    _start(m, "a", "sender")
    db = m.get_db()
    db.execute("UPDATE sessions SET started_at = 0")
    db.commit()
    db.close()
    _send(m, "sender", "all", "ancient",
          at=m.time.time() - claustrum.BROADCAST_TTL_SECONDS - 10)
    _send(m, "sender", "all", "fresh")
    assert _read(m, "a") == ["fresh"]


def test_clean_room_still_gets_broadcast_another_session_read(m, monkeypatch):
    _register_clean(m, "clean", "clean")
    _start(m, "clean", "a", "sender")
    _send(m, "sender", "all", "deploy finished")
    assert "deploy finished" not in _prompt(m, monkeypatch, "clean")
    assert "deploy finished" in _prompt(m, monkeypatch, "a")
    _register_clean(m, "clean", "reconnected")
    assert "deploy finished" in _prompt(m, monkeypatch, "clean")


def test_session_started_after_a_broadcast_does_not_get_it(m):
    _start(m, "sender")
    _send(m, "sender", "all", "old news")
    _start(m, "late")
    assert _read(m, "late") == []


def test_recipient_whose_row_was_gc_deleted_still_gets_broadcast(m):
    _start(m, "idle", "sender")
    _send(m, "sender", "all", "breaking change")
    db = m.get_db()
    db.execute("DELETE FROM sessions WHERE uid = 'idle'")
    db.commit()
    db.close()
    _start(m, "idle")
    assert _read(m, "idle") == ["breaking change"]


def test_directed_message_still_uses_read_at(m):
    _start(m, "a", "b", "sender")
    _send(m, "sender", "a", "just for a")
    assert _read(m, "b") == []
    assert _read(m, "a") == ["just for a"]
    assert _read(m, "a") == []
    assert _count(m, "SELECT COUNT(*) FROM messages WHERE read_at IS NOT NULL") == 1
    assert _count(m, "SELECT COUNT(*) FROM message_recipients") == 0


def test_mark_read_leaves_messages_that_arrived_after_the_read(m):
    _start(m, "a", "sender")
    _send(m, "sender", "a", "first")
    db = m.get_db()
    rows = m._unread_messages(db, "a")
    m._insert_message(db, "sender", None, "info", "second")
    m._mark_read(db, "a", rows, m.time.time())
    db.commit()
    db.close()
    assert _read(m, "a") == ["second"]


def test_upgrade_backfills_unread_broadcasts_and_keeps_read_ones_read(m):
    t = int(m.time.time()) - 100
    con = sqlite3.connect(str(m.DB_PATH))
    con.executescript(f"""
        CREATE TABLE sessions (uid TEXT PRIMARY KEY, label TEXT, task TEXT,
            working_on TEXT, status TEXT DEFAULT 'active', cwd TEXT,
            last_seen REAL NOT NULL, started_at REAL NOT NULL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, from_uid TEXT,
            to_uid TEXT, type TEXT NOT NULL DEFAULT 'info', body TEXT NOT NULL,
            created_at REAL NOT NULL, read_at REAL);
        CREATE TABLE claims (filepath TEXT NOT NULL, uid TEXT NOT NULL,
            claimed_at REAL NOT NULL, PRIMARY KEY (filepath, uid));
        INSERT INTO sessions (uid, status, last_seen, started_at) VALUES
            ('a', 'active', 1, 1), ('b', 'stale', 1, 1), ('x', 'active', 1, 1),
            ('gone', 'done', 1, 1);
        INSERT INTO messages (from_uid, to_uid, body, created_at, read_at)
            VALUES ('x', NULL, 'read before upgrade', {t}, {t + 1});
        INSERT INTO messages (from_uid, to_uid, body, created_at)
            VALUES ('x', NULL, 'unread before upgrade', {t});
        INSERT INTO messages (from_uid, to_uid, body, created_at)
            VALUES ('x', 'a', 'directed before upgrade', {t});
        INSERT INTO messages (from_uid, to_uid, body, created_at)
            VALUES ('x', NULL, 'expired before upgrade', {t - m.BROADCAST_TTL_SECONDS});
    """)
    con.commit()
    con.close()
    assert _count(m, "SELECT COUNT(*) FROM message_recipients r JOIN messages m "
                     "ON m.id = r.message_id WHERE m.body = 'expired before upgrade'") == 0
    assert _read(m, "a") == ["unread before upgrade", "directed before upgrade"]
    assert _read(m, "b") == ["unread before upgrade"]
    assert _read(m, "x") == []
    assert _read(m, "gone") == []


def test_purge_keeps_broadcast_until_every_recipient_reads(m):
    _start(m, "a", "b", "sender")
    _send(m, "sender", "all", "hello", at=m.time.time() - 900)
    _read(m, "a")
    assert _purge(m, m.time.time()) == 0
    _read(m, "b")
    assert _purge(m, m.time.time()) == 1
    assert _count(m, "SELECT COUNT(*) FROM messages") == 0
    assert _count(m, "SELECT COUNT(*) FROM message_recipients") == 0


def test_purge_keeps_recent_broadcast_even_when_all_read(m):
    _start(m, "a", "sender")
    _send(m, "sender", "all", "hello", at=m.time.time() - 10)
    _read(m, "a")
    assert _purge(m, m.time.time()) == 0


def test_heartbeat_cutoff_still_purges_fully_read_broadcast(m):
    _start(m, "a", "sender")
    _send(m, "sender", "all", "hello", at=m.time.time() - 900)
    _read(m, "a")
    assert _purge(m, m.time.time() - claustrum.CLEANUP_SECONDS) == 1


def test_gc_between_exit_and_relaunch_keeps_pane_handoff(m, monkeypatch, capsys):
    monkeypatch.setattr(m, "_host", lambda: "host-1")
    monkeypatch.setattr(m, "_boot_id", lambda: "boot-1")
    monkeypatch.setenv("TMUX_PANE", "%5")
    _start(m, "before")
    monkeypatch.delenv("TMUX_PANE")
    _start(m, "a", "sender")
    _send(m, "sender", "all", "renamed UserService", at=m.time.time() - 900)
    _read(m, "a")
    db = m.get_db()
    db.execute("UPDATE sessions SET status = 'dead' WHERE uid = 'before'")
    db.commit()
    db.close()
    m.cmd_gc(None)
    monkeypatch.setenv("TMUX_PANE", "%5")
    _start(m, "after")
    assert _read(m, "after") == ["renamed UserService"]
    m.cmd_gc(None)
    assert _count(m, "SELECT COUNT(*) FROM sessions WHERE uid = 'before'") == 0
    assert _count(m, "SELECT COUNT(*) FROM messages") == 0


def test_purge_drops_unread_broadcast_after_ttl(m):
    _start(m, "a", "sender")
    _send(m, "sender", "all", "hello",
          at=m.time.time() - claustrum.BROADCAST_TTL_SECONDS - 10)
    assert _purge(m, m.time.time() - claustrum.CLEANUP_SECONDS) == 1
    assert _count(m, "SELECT COUNT(*) FROM message_recipients") == 0


def test_purge_ignores_recipients_that_handed_off(m):
    _start(m, "a", "retired", "sender")
    _send(m, "sender", "all", "hello", at=m.time.time() - 900)
    _read(m, "a")
    db = m.get_db()
    db.execute("UPDATE sessions SET status = 'superseded' WHERE uid = 'retired'")
    db.commit()
    db.close()
    assert _purge(m, m.time.time()) == 1


def test_gc_keeps_broadcast_an_idle_session_has_not_read(m, capsys):
    _start(m, "a", "idle", "sender")
    _send(m, "sender", "all", "hello", at=m.time.time() - 900)
    _read(m, "a")
    db = m.get_db()
    db.execute("UPDATE sessions SET status = 'stale' WHERE uid = 'idle'")
    db.commit()
    db.close()
    m.cmd_gc(None)
    _start(m, "idle")
    assert _read(m, "idle") == ["hello"]


def test_status_counts_broadcast_only_while_a_live_recipient_has_it(m, capsys):
    _start(m, "a", "b", "sender")
    _send(m, "sender", "all", "hello")
    _read(m, "a")
    m.cmd_status(None)
    assert "1 unread message(s)" in capsys.readouterr().out
    _read(m, "b")
    m.cmd_status(None)
    assert "unread message" not in capsys.readouterr().out


def test_reset_clears_recipients(m, capsys):
    _start(m, "a", "sender")
    _send(m, "sender", "all", "hello")
    m.cmd_reset(types.SimpleNamespace(cloud=False))
    assert _count(m, "SELECT COUNT(*) FROM message_recipients") == 0
