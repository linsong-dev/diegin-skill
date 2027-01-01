# -*- coding: utf-8 -*-
"""P1.1 contract tests for the engine_state authority document."""
from __future__ import annotations

import json
import sqlite3

import engine_state


def _make_db(tmp_path, document=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "memory.db"
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "CREATE TABLE memory_units ("
            "uid TEXT PRIMARY KEY, space TEXT NOT NULL, text TEXT NOT NULL, "
            "source TEXT NOT NULL, path TEXT DEFAULT '', metadata TEXT DEFAULT '{}', "
            "timestamp REAL DEFAULT 0, embedding BLOB, strength REAL DEFAULT 1.0, "
            "status TEXT DEFAULT 'active', last_accessed REAL DEFAULT 0, "
            "access_count INTEGER DEFAULT 0)"
        )
        if document is not None:
            con.execute(
                "INSERT INTO memory_units(uid, space, text, source, timestamp) "
                "VALUES (?, ?, ?, ?, 0)",
                (
                    engine_state.DOC_UID,
                    engine_state.SPACE,
                    json.dumps(document, ensure_ascii=False),
                    "test",
                ),
            )
        con.commit()
    finally:
        con.close()
    return db_path


def _stored_document(db_path):
    con = sqlite3.connect(db_path)
    try:
        row = con.execute(
            "SELECT text FROM memory_units WHERE space=? AND uid=?",
            (engine_state.SPACE, engine_state.DOC_UID),
        ).fetchone()
    finally:
        con.close()
    return json.loads(row[0]) if row else None


def test_get_missing_optional_field_does_not_emit_false(tmp_path):
    db_path = _make_db(tmp_path, {"runtime": {}})
    fallback = object()

    result = engine_state.get_engine_state(
        "/runtime/checkpoint_count", default=fallback, db_path=db_path
    )

    assert result["value"] is fallback
    assert result["found"] is False
    assert result["source"] == "default"
    assert result["read_status"] == "default"
    assert result["schema_valid"] is True
    assert result["schema_issues"] == []


def test_schema_rejects_dirty_runtime_types():
    result = engine_state.validate_engine_state(
        {
            "runtime": {
                "checkpoint_count": "1",
                "current_round_id": 24751,
            }
        }
    )

    assert result["valid"] is False
    assert {
        issue["code"] for issue in result["issues"]
    } >= {"checkpoint_count_type", "current_round_id_type"}


def test_schema_rejects_simultaneous_lock_modes():
    result = engine_state.validate_engine_state(
        {
            "mode": {
                "silent_lockout": {"active": True},
                "conservative_running": {"active": True},
            }
        }
    )

    assert result["valid"] is False
    assert any(issue["code"] == "lock_state_conflict" for issue in result["issues"])


def test_schema_requires_replay_dedup_object_and_wal_size_integer():
    valid = engine_state.validate_engine_state(
        {
            "persistence": {
                "local_wal_size": 2,
                "replay_dedup": {
                    "client_request_id:abc": {
                        "audit_id": "audit_1",
                        "event_seq": 1,
                        "ack": {"ok": True},
                        "space": "audit",
                    }
                },
            }
        }
    )
    legacy_list = engine_state.validate_engine_state(
        {"persistence": {"replay_dedup": [{"key": "legacy"}]}}
    )
    bad_wal_size = engine_state.validate_engine_state(
        {"persistence": {"local_wal_size": "2", "replay_dedup": {}}}
    )

    assert valid["valid"] is True
    assert legacy_list["valid"] is False
    assert any(
        issue["code"] == "replay_dedup_type" for issue in legacy_list["issues"]
    )
    assert bad_wal_size["valid"] is False
    assert any(
        issue["code"] == "local_wal_size_type"
        for issue in bad_wal_size["issues"]
    )


def test_update_returns_deep_copied_document():
    original = {"runtime": {"checkpoint_count": 1}}

    result = engine_state.update_engine_state_document(
        original, "/runtime/checkpoint_count", 2
    )

    assert result["ok"] is True
    assert result["document"]["runtime"]["checkpoint_count"] == 2
    assert result["document"] is not original
    assert result["document"]["runtime"] is not original["runtime"]
    assert original["runtime"]["checkpoint_count"] == 1


def test_invalid_update_fails_before_storage_write(tmp_path):
    db_path = _make_db(
        tmp_path,
        {
            "mode": {
                "silent_lockout": {"active": True},
                "conservative_running": {"active": False},
            }
        },
    )
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "CREATE TRIGGER reject_engine_state_write "
            "BEFORE UPDATE ON memory_units "
            "BEGIN SELECT RAISE(ABORT, 'write must not be attempted'); END"
        )
        con.commit()
    finally:
        con.close()

    result = engine_state.set_engine_state(
        "/mode/conservative_running/active", True, db_path=db_path
    )

    assert result["ok"] is False
    assert result["stage"] == "validation"
    assert result["schema_valid"] is False
    assert any(
        issue["code"] == "lock_state_conflict"
        for issue in result["schema_issues"]
    )
    assert _stored_document(db_path)["mode"]["conservative_running"]["active"] is False


def test_write_failure_leaves_authoritative_document_unchanged(tmp_path):
    original = {"runtime": {"checkpoint_count": 1}}
    db_path = _make_db(tmp_path, original)
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "CREATE TRIGGER reject_engine_state_write "
            "BEFORE UPDATE ON memory_units "
            "BEGIN SELECT RAISE(ABORT, 'forced write failure'); END"
        )
        con.commit()
    finally:
        con.close()

    result = engine_state.set_engine_state(
        "/runtime/checkpoint_count", 2, db_path=db_path
    )

    assert result["ok"] is False
    assert result["stage"] == "write"
    assert result["document"]["runtime"]["checkpoint_count"] == 1
    assert _stored_document(db_path) == original


def test_read_error_missing_and_default_are_distinct(tmp_path):
    missing_db = tmp_path / "missing" / "memory.db"
    read_error = engine_state.get_engine_state(
        "/runtime/checkpoint_count", db_path=missing_db
    )
    assert read_error["read_status"] == "read_error"
    assert read_error["source"] == "unavailable"
    assert read_error["schema_valid"] is False

    empty_db = _make_db(tmp_path / "empty")
    missing_doc = engine_state.get_engine_state(
        "/runtime/checkpoint_count", db_path=empty_db
    )
    assert missing_doc["read_status"] == "missing"
    assert missing_doc["source"] == "default"
    assert missing_doc["value"] is None

    present_db = _make_db(tmp_path / "present", {"runtime": {}})
    missing_field = engine_state.get_engine_state(
        "/runtime/checkpoint_count", db_path=present_db
    )
    assert missing_field["read_status"] == "default"
    assert missing_field["source"] == "default"
    assert missing_field["value"] is None


def test_json_pointer_escapes_work_for_read_and_update(tmp_path):
    document = {"a/b": {"~key": {"checkpoint_count": 3}}}
    db_path = _make_db(tmp_path, document)

    read = engine_state.get_engine_state(
        "/a~1b/~0key/checkpoint_count", db_path=db_path
    )
    assert read["value"] == 3

    write = engine_state.set_engine_state(
        "/a~1b/~0key/checkpoint_count", 4, db_path=db_path
    )
    assert write["ok"] is True
    assert write["document"]["a/b"]["~key"]["checkpoint_count"] == 4


def test_legacy_fallback_is_distinct_and_uses_longest_match(tmp_path):
    db_path = _make_db(tmp_path)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "self_mirror.json").write_text(
        json.dumps({"round": 42}), encoding="utf-8"
    )

    result = engine_state.get_engine_state(
        "/runtime/current_round_id",
        db_path=db_path,
        state_dir=state_dir,
    )

    assert result["read_status"] == "legacy"
    assert result["source"] == "legacy"
    assert result["value"] == 42
    assert result["legacy_file"].endswith("self_mirror.json")
    assert result["schema_valid"] is None
