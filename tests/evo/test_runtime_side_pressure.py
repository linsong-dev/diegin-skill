"""W09: current ch10 side pressure must be persisted to engine_state."""
from __future__ import annotations

import json
from pathlib import Path

from evo import engine_state, holder, runtime_state


def _read_resource(db_path):
    return engine_state.get_engine_state(
        "/resource", db_path=db_path
    )["value"]


def test_holder_memory_db_path_honors_isolated_environment(
    tmp_path, monkeypatch
):
    explicit_db = tmp_path / "explicit" / "memory.db"
    monkeypatch.setenv("SHALOU_DB", str(explicit_db))
    assert Path(holder._memory_db_path()) == explicit_db

    codex_home = tmp_path / "codex_home"
    monkeypatch.delenv("SHALOU_DB")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    assert Path(holder._memory_db_path()) == (
        codex_home / "shalou" / "memory.db"
    )


def test_persist_side_pressure_contract_preserves_reading_and_flags(
    tmp_path, isolated_paths
):
    db_path = isolated_paths["default_db"]
    reading = {
        "side_pressure": 0.647,
        "raw": 0.647,
        "components": {
            "latency": 0.2,
            "snapshot": 0.8,
            "token": 0.748,
            "backlog": 1.0,
        },
        "malignant_idle": False,
        "idle_rounds": 5,
        "deep_side": False,
        "note": "",
    }

    result = runtime_state.persist_side_pressure(
        reading, round_id=101, db_path=db_path
    )
    assert result["ok"] is True
    resource = _read_resource(db_path)
    assert resource["side_pressure"] == 0.647
    assert resource["pressure_components"] == reading["components"]
    assert resource["malignant_idle"] is False
    assert resource["deep_side"] is False
    assert resource["p3_suspended"] is False
    assert resource["source_round"] == "101"

    suspended = runtime_state.persist_side_pressure(
        {"suspended": True, "note": "P3 recovery active"},
        round_id=102,
        db_path=db_path,
    )
    assert suspended["ok"] is True
    resource = _read_resource(db_path)
    assert resource["side_pressure"] == 0.647
    assert resource["pressure_components"] == reading["components"]
    assert resource["p3_suspended"] is True
    assert resource["status"] == "suspended"
    assert resource["source_round"] == "102"


def test_ch10_entry_persists_the_same_instantaneous_reading(
    tmp_path, monkeypatch, isolated_paths
):
    monkeypatch.setattr(holder, "_VAR_DIR", str(tmp_path))
    monkeypatch.setattr(holder, "_STATE_DIR", str(tmp_path / "state"))
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "self_mirror.json").write_text(
        json.dumps({"round": 101}), encoding="utf-8"
    )

    result = holder.ch10_entry(
        {"task": "side-pressure persistence contract"},
        {"decision": "allow"},
    )
    reading = result["side_pressure"]
    resource = _read_resource(isolated_paths["default_db"])

    assert resource["side_pressure"] == reading["side_pressure"]
    assert resource["pressure_components"] == reading["components"]
    assert resource["malignant_idle"] is reading["malignant_idle"]
    assert resource["deep_side"] is reading["deep_side"]
    assert resource["p3_suspended"] is False
