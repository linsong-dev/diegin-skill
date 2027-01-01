# -*- coding: utf-8 -*-
"""W13 audit writes use the canonical replay-dedup object before side effects."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import audit_v131


def _configure(tmp_path, monkeypatch):
    shalou_root = tmp_path / "shalou"
    shalou_engine = (
        Path(__file__).resolve().parents[2].parent / "shalou" / "engine"
    )
    monkeypatch.delitem(sys.modules, "shalou.core", raising=False)
    monkeypatch.delitem(sys.modules, "shalou", raising=False)
    monkeypatch.syspath_prepend(str(shalou_engine))
    from shalou.core import Shalou

    Shalou(storage_path=str(shalou_root), spaces=[]).close()
    diegin_root = tmp_path / "diegin"
    state_dir = diegin_root / "var" / "state"
    log_dir = diegin_root / "var" / "logs"
    state_dir.mkdir(parents=True)
    log_dir.mkdir(parents=True)
    (state_dir / "self_mirror.json").write_text(
        json.dumps({"round": 10}),
        encoding="utf-8",
    )
    monkeypatch.setattr(audit_v131, "RT", str(diegin_root))
    monkeypatch.setenv("DGEN_ROOT", str(diegin_root))
    monkeypatch.setenv("DGEN_HOME", str(diegin_root))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(audit_v131, "SHALOU_ROOT", str(shalou_root))
    monkeypatch.setattr(audit_v131, "LOG_DIR", str(log_dir))
    monkeypatch.setattr(audit_v131, "STATE_DIR", str(state_dir))
    monkeypatch.setattr(
        audit_v131,
        "EVENTS_PATH",
        str(log_dir / "dgen_events.jsonl"),
    )
    monkeypatch.setattr(
        audit_v131,
        "AUDIT_PATH",
        str(log_dir / "diegin_audit.log"),
    )
    monkeypatch.setattr(
        audit_v131,
        "ROUND_MAP_PATH",
        str(state_dir / "round_namespace_map.json"),
    )
    return shalou_root


def test_w13_replay_client_request_id_is_idempotent(tmp_path, monkeypatch):
    shalou_root = _configure(tmp_path, monkeypatch)
    kwargs = {
        "round_id": 10,
        "client_request_id": "req-w13-1",
        "extra": {"task_id": "task-1"},
    }

    first = audit_v131.write_audit(
        "task_restored", "engine", "constancy", **kwargs
    )
    second = audit_v131.write_audit(
        "task_restored", "engine", "constancy", **kwargs
    )

    assert first["ack"] is True, first
    assert second["ack"] is True
    assert second["deduped"] is True
    assert second["id"] == first["id"]
    events = Path(audit_v131.EVENTS_PATH).read_text(encoding="utf-8").splitlines()
    assert len(events) == 1
    con = sqlite3.connect(shalou_root / "memory.db")
    try:
        row = con.execute(
            "SELECT text FROM memory_units "
            "WHERE space='engine_state' AND uid='engine_state_doc'"
        ).fetchone()
    finally:
        con.close()
    document = json.loads(row[0])
    replay = document["persistence"]["replay_dedup"]
    assert isinstance(replay, dict)
    assert len(replay) == 1
    assert next(iter(replay.values()))["audit_id"] == first["id"]


def test_failed_w13_store_enqueues_stable_wal_request(tmp_path, monkeypatch):
    shalou_root = _configure(tmp_path, monkeypatch)
    wal_state = tmp_path / "diegin" / "var" / "local"
    wal_state.mkdir(parents=True)
    monkeypatch.setattr(
        audit_v131,
        "_store_replay_ack",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("db down")),
    )

    result = audit_v131.write_audit(
        "task_restored",
        "engine",
        "constancy",
        round_id=10,
        client_request_id="req-w13-fail",
    )

    assert result["ack"] is False
    wal = Path(shalou_root).parent / "diegin" / "var" / "local" / "wal.jsonl"
    assert wal.is_file()
    record = json.loads(wal.read_text(encoding="utf-8").splitlines()[-1])
    assert record["op"] == "w13_audit"
    assert record["payload"]["client_request_id"] == "req-w13-fail"
