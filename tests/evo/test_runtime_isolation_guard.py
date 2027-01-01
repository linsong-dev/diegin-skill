"""Contracts for the live-runtime write audit used by pytest isolation."""
from __future__ import annotations

import os
import json

import conftest as runtime_guard
import pytest
from evo.rule_engine import RuleEngine


def test_live_write_guard_rejects_open_for_write(tmp_path):
    live_root = (tmp_path / "live").resolve()
    target = live_root / "var" / "state" / "state.json"

    assert runtime_guard._is_live_runtime_write(
        "open",
        (str(target), "w", os.O_WRONLY | os.O_CREAT | os.O_TRUNC),
        (live_root,),
    )


def test_live_write_guard_allows_read_only_open(tmp_path):
    live_root = (tmp_path / "live").resolve()
    target = live_root / "var" / "state" / "state.json"

    assert not runtime_guard._is_live_runtime_write(
        "open",
        (str(target), "r", os.O_RDONLY),
        (live_root,),
    )


def test_live_write_guard_distinguishes_sqlite_uri_modes(tmp_path):
    live_root = (tmp_path / "live").resolve()
    db = live_root / "shalou" / "memory.db"
    read_only = db.as_uri() + "?mode=ro"
    writable = db.as_uri()

    assert not runtime_guard._is_live_runtime_write(
        "sqlite3.connect",
        (read_only,),
        (live_root,),
    )
    assert runtime_guard._is_live_runtime_write(
        "sqlite3.connect",
        (writable,),
        (live_root,),
    )


def test_live_write_guard_treats_rename_as_two_write_targets(tmp_path):
    live_root = (tmp_path / "live").resolve()
    outside = (tmp_path / "outside").resolve()
    source = live_root / "var" / "state" / "state.json"
    destination = outside / "state.json"

    assert runtime_guard._is_live_runtime_write(
        "os.rename",
        (str(source), str(destination)),
        (live_root,),
    )


def test_live_write_guard_blocks_write_before_it_reaches_disk(
    tmp_path, monkeypatch
):
    live_root = (tmp_path / "live").resolve()
    target = live_root / "var" / "state" / "state.json"
    violations = []
    monkeypatch.setattr(runtime_guard, "_LIVE_WRITE_ROOTS", [live_root])
    monkeypatch.setattr(runtime_guard, "_LIVE_WRITE_VIOLATIONS", violations)

    with pytest.raises(PermissionError, match="blocked a live runtime write"):
        runtime_guard._audit_live_runtime_write(
            "open",
            (str(target), "w", os.O_WRONLY | os.O_CREAT | os.O_TRUNC),
        )

    assert violations == [f"open:{target}"]
    assert not target.exists()


def test_external_audit_suppresses_only_protected_rule_writes(
    tmp_path, monkeypatch
):
    codex_home = tmp_path / "codex_home"
    state_dir = codex_home / "diegin" / "var" / "state"
    state_dir.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_THREAD_ID", "audit-session")
    (state_dir / "external_audit_mode.json").write_text(
        json.dumps(
            {
                "active": True,
                "session_id": "audit-session",
                "expires_at": "2999-01-01T00:00:00+08:00",
            }
        ),
        encoding="utf-8",
    )
    protected = (
        codex_home / "diegin" / "engine" / "evo" / "rules" / "rules.json"
    )
    disposable = tmp_path / "copy" / "engine" / "evo" / "rules" / "rules.json"

    assert runtime_guard._LIVE_WRITE_ROOTS is not None
    assert RuleEngine.__name__ == "RuleEngine"
    assert protected.resolve() != disposable.resolve()
    from evo import rule_engine

    assert rule_engine._audit_protected_rule_write(protected) is True
    assert rule_engine._audit_protected_rule_write(disposable) is False
    monkeypatch.setenv("CODEX_THREAD_ID", "repair-session")
    assert rule_engine._audit_protected_rule_write(protected) is True

    engine = object.__new__(RuleEngine)
    engine.rules_dir = protected.parent
    engine._save_json("interception_rules.json", [])
    assert not (protected.parent / "interception_rules.json").exists()


def test_self_check_recognizes_external_audit_session(tmp_path, monkeypatch):
    import diegin_self_check

    codex_home = tmp_path / "codex_home"
    state_dir = codex_home / "diegin" / "var" / "state"
    state_dir.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_THREAD_ID", "audit-session")
    (state_dir / "external_audit_mode.json").write_text(
        json.dumps(
            {
                "active": True,
                "session_id": "audit-session",
                "expires_at": "2999-01-01T00:00:00+08:00",
            }
        ),
        encoding="utf-8",
    )

    assert diegin_self_check._external_audit_readonly_active() is True
