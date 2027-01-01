# -*- coding: utf-8 -*-
"""P1.7 WAL replay must consult Shalou replay_dedup before side effects."""
from __future__ import annotations

import local_wal


def _base(tmp_path):
    base = tmp_path / "diegin"
    base.mkdir()
    return base


def test_append_records_stable_business_idempotency_key(tmp_path, monkeypatch):
    base = _base(tmp_path)
    monkeypatch.setattr(
        local_wal, "replay_key_for_record", lambda rec, b=None: "stable-key"
    )
    first = local_wal.append(
        "shalou_write",
        {"id": "rule-1", "text": "same payload", "space": "rule"},
        round_id=17,
        b=str(base),
    )
    second = local_wal.append(
        "shalou_write",
        {"id": "rule-1", "text": "same payload", "space": "rule"},
        round_id=17,
        b=str(base),
    )

    assert first["idempotency_key"]
    assert first["idempotency_key"] == second["idempotency_key"]


def test_replay_commits_ack_and_skips_duplicate_side_effect(tmp_path, monkeypatch):
    base = _base(tmp_path)
    stored = {}
    monkeypatch.setattr(
        local_wal, "replay_key_for_record", lambda rec, b=None: "stable-key"
    )
    monkeypatch.setattr(
        local_wal, "_replay_lookup", lambda rec, b=None: stored.get("stable-key")
    )

    def commit(record, why, b=None):
        stored["stable-key"] = {
            "key": "stable-key",
            "audit_id": "audit_17",
            "ack": {"ok": True, "reason": why},
        }
        return {"status": "inserted", "record": stored["stable-key"]}

    monkeypatch.setattr(local_wal, "_replay_commit", commit)
    payload = {
        "id": "rule-2",
        "client_request_id": "req-w01-rule-2",
        "text": "write once",
        "space": "rule",
    }
    local_wal.append("shalou_write", payload, round_id=18, b=str(base))
    calls = []

    first = local_wal.replay(
        round_id=18,
        handler=lambda record: calls.append(record["wal_seq"]) or (True, "written"),
        b=str(base),
    )
    assert first["resolved"] == 1
    assert len(calls) == 1
    assert stored["stable-key"]["ack"]["ok"] is True
    assert stored["stable-key"]["audit_id"] == "audit_17"

    local_wal.append("shalou_write", payload, round_id=18, b=str(base))
    second = local_wal.replay(
        round_id=19,
        handler=lambda record: calls.append(record["wal_seq"]) or (True, "written"),
        b=str(base),
    )

    assert second["resolved"] == 1
    assert len(calls) == 1


def test_retry_shalou_write_uses_non_exiting_record_once(tmp_path):
    base = tmp_path / "diegin"
    bridge = base / "engine" / "shalou_bridge.py"
    bridge.parent.mkdir(parents=True)
    bridge.write_text(
        "def record_once(source, text, space='codex', uid=None, "
        "client_request_id=''):\n"
        "    return True, 'written'\n",
        encoding="utf-8",
    )

    ok, why = local_wal._retry_shalou_write(
        {
            "_base": str(base),
            "source": "pre_tool",
            "text": "payload",
            "space": "rule",
            "client_request_id": "req-1",
        }
    )

    assert (ok, why) == (True, "rewritten")


def test_terminal_detect_drop_is_archived_without_dead_letter(tmp_path, monkeypatch):
    base = _base(tmp_path)
    calls = []
    monkeypatch.setattr(
        local_wal,
        "sync_shalou_local_wal_size",
        lambda count=None, b=None: calls.append(count) or True,
    )
    local_wal.append(
        "detect_drop",
        {"id": "call-1", "reason": "output_no_exit", "tpath": ""},
        round_id=19,
        b=str(base),
    )

    result = local_wal.replay(round_id=19, b=str(base))

    assert result["resolved"] == 1
    assert result["dead_lettered"] == 0
    assert result["remaining"] == 0
    assert calls[-1] == 0


def test_append_and_replay_mirror_actual_wal_size(tmp_path, monkeypatch):
    base = _base(tmp_path)
    calls = []
    monkeypatch.setattr(
        local_wal,
        "sync_shalou_local_wal_size",
        lambda count=None, b=None: calls.append(count) or True,
    )
    local_wal.append(
        "shalou_write",
        {"client_request_id": "req-size", "text": "x", "space": "rule"},
        round_id=20,
        b=str(base),
    )
    local_wal.replay(
        round_id=20,
        handler=lambda record: (True, "written"),
        b=str(base),
    )

    assert calls == [1, 0]
