# -*- coding: utf-8 -*-
"""P1.2-P1.6 / P1.8 runtime state contracts."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

import runtime_state


def _seed(tmp_path, document=None, mirror=None):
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
                "INSERT INTO memory_units(uid, space, text, source) VALUES (?, ?, ?, ?)",
                (
                    "engine_state_doc",
                    "engine_state",
                    json.dumps(document, ensure_ascii=False),
                    "test",
                ),
            )
        con.commit()
    finally:
        con.close()

    state_dir = tmp_path / "var" / "state"
    state_dir.mkdir(parents=True)
    (state_dir / "self_mirror.json").write_text(
        json.dumps(mirror or {"round": 1}, ensure_ascii=False),
        encoding="utf-8",
    )
    return db_path, state_dir


def _document(db_path):
    con = sqlite3.connect(db_path)
    try:
        row = con.execute(
            "SELECT text FROM memory_units WHERE space='engine_state' AND uid='engine_state_doc'"
        ).fetchone()
    finally:
        con.close()
    return json.loads(row[0]) if row else {}


def test_checkpoint_is_incremented_once_per_complete_entry(tmp_path):
    db_path, state_dir = _seed(
        tmp_path,
        {
            "runtime": {
                "checkpoint_count": 0,
                "current_round_id": "30",
                "cold_start": True,
                "autonomous_mode": False,
                "offline_rounds": 4,
            }
        },
        {"round": 51, "cold_start": True},
    )
    audits = []
    audit_ids = set()
    reports = {}

    def audit_fn(event_type, extra):
        request_id = extra.get("client_request_id")
        if request_id and request_id in audit_ids:
            return {"ack": True, "deduped": True}
        if request_id:
            audit_ids.add(request_id)
        audits.append((event_type, extra))
        return {"ack": True}

    def report_reader(report_id):
        return reports.get(report_id)

    def report_writer(report):
        reports[report["id"]] = report
        return {"ok": True, "uid": report["id"]}

    first = runtime_state.advance_entry_checkpoint(
        round_id=51,
        has_user_input=True,
        db_path=db_path,
        state_dir=state_dir,
        cold_start_length=50,
        offline_autonomous_threshold=10,
        audit_fn=audit_fn,
        report_reader=report_reader,
        report_writer=report_writer,
    )
    second = runtime_state.advance_entry_checkpoint(
        round_id=51,
        has_user_input=True,
        db_path=db_path,
        state_dir=state_dir,
        cold_start_length=50,
        offline_autonomous_threshold=10,
        audit_fn=audit_fn,
        report_reader=report_reader,
        report_writer=report_writer,
    )

    document = _document(db_path)
    assert first["ok"] is True
    assert first["checkpoint_incremented"] is True
    assert second["ok"] is True
    assert second["checkpoint_incremented"] is False
    assert document["runtime"]["checkpoint_count"] == 1
    assert document["runtime"]["current_round_id"] == "51"
    assert document["runtime"]["cold_start"] is False
    assert document["runtime"]["offline_rounds"] == 0
    assert document["runtime"]["autonomous_mode"] is False
    assert json.loads((state_dir / "self_mirror.json").read_text(encoding="utf-8"))[
        "cold_start"
    ] is False
    assert "schema_migration" in [event for event, _ in audits]
    assert "config_dependency_conflict" in [event for event, _ in audits]
    assert [event for event, _ in audits].count("cold_start_ended") == 1
    assert first["cold_start_closure"]["ok"] is True
    assert len(reports) == 1
    report = next(iter(reports.values()))
    assert report["type"] == "冷启动结束报告"
    assert report["content"]["report_body"]["cold_start_end_round"] == 50


def test_offline_autonomy_uses_engine_counter_and_user_input_resets(tmp_path):
    db_path, state_dir = _seed(
        tmp_path,
        {
            "runtime": {
                "checkpoint_count": 10,
                "current_round_id": "10",
                "cold_start": False,
                "autonomous_mode": False,
                "offline_rounds": 8,
            }
        },
        {"round": 10, "cold_start": False},
    )

    runtime_state.advance_entry_checkpoint(
        round_id=11,
        has_user_input=False,
        db_path=db_path,
        state_dir=state_dir,
        cold_start_length=50,
        offline_autonomous_threshold=10,
        audit_fn=lambda *_args: None,
    )
    assert _document(db_path)["runtime"]["autonomous_mode"] is False

    runtime_state.advance_entry_checkpoint(
        round_id=12,
        has_user_input=False,
        db_path=db_path,
        state_dir=state_dir,
        cold_start_length=50,
        offline_autonomous_threshold=10,
        audit_fn=lambda *_args: None,
    )
    assert _document(db_path)["runtime"]["autonomous_mode"] is True

    runtime_state.advance_entry_checkpoint(
        round_id=13,
        has_user_input=True,
        db_path=db_path,
        state_dir=state_dir,
        cold_start_length=50,
        offline_autonomous_threshold=10,
        audit_fn=lambda *_args: None,
    )
    runtime = _document(db_path)["runtime"]
    assert runtime["autonomous_mode"] is False
    assert runtime["offline_rounds"] == 0

    runtime_state.apply_third_strike_lock(
        "tool_error_Bash",
        autonomous=True,
        db_path=db_path,
        state_dir=state_dir,
        audit_fn=lambda *_args: None,
    )
    runtime_state.advance_entry_checkpoint(
        round_id=14,
        has_user_input=True,
        db_path=db_path,
        state_dir=state_dir,
        cold_start_length=50,
        offline_autonomous_threshold=10,
        audit_fn=lambda *_args: None,
    )
    document = _document(db_path)
    assert document["mode"]["conservative_running"]["active"] is False
    assert document["mode"]["conservative_running"]["clear_reason"] == "user_returned"


def test_third_strike_locks_are_mutually_exclusive(tmp_path):
    db_path, state_dir = _seed(
        tmp_path,
        {
            "runtime": {
                "checkpoint_count": 7,
                "current_round_id": "7",
                "autonomous_mode": False,
                "offline_rounds": 0,
            }
        },
        {"round": 7},
    )

    result = runtime_state.apply_third_strike_lock(
        "tool_error_Bash",
        autonomous=False,
        db_path=db_path,
        state_dir=state_dir,
        audit_fn=lambda *_args: None,
    )
    document = _document(db_path)
    assert result["ok"] is True
    assert document["mode"]["silent_lockout"]["active"] is True
    assert document["mode"]["conservative_running"]["active"] is False
    assert document["zombie_recovery"]["checkpoints_elapsed"] == 0
    assert document["zombie_recovery"]["error_type"] == "tool_error_Bash"

    runtime_state.apply_third_strike_lock(
        "tool_error_Bash",
        autonomous=True,
        db_path=db_path,
        state_dir=state_dir,
        audit_fn=lambda *_args: None,
    )
    document = _document(db_path)
    assert document["mode"]["silent_lockout"]["active"] is False
    assert document["mode"]["conservative_running"]["active"] is True


def test_human_confirmation_clears_engine_state_lock(tmp_path):
    db_path, state_dir = _seed(
        tmp_path,
        {
            "runtime": {"autonomous_mode": False},
            "mode": {
                "silent_lockout": {"active": True, "error_type": "err"},
                "conservative_running": {"active": False},
            },
        },
        {"round": 7},
    )

    result = runtime_state.clear_runtime_lock(
        error_type="err",
        actor="manual",
        db_path=db_path,
        state_dir=state_dir,
        audit_fn=lambda *_args: None,
    )

    document = _document(db_path)
    assert result["ok"] is True
    assert document["mode"]["silent_lockout"]["active"] is False
    assert document["mode"]["silent_lockout"]["clear_reason"] == "manual"


def test_silent_recovery_uses_mode_counter_not_snapshot(tmp_path):
    db_path, state_dir = _seed(
        tmp_path,
        {
            "runtime": {
                "checkpoint_count": 100,
                "current_round_id": "100",
                "autonomous_mode": False,
                "offline_rounds": 0,
            },
            "mode": {
                "silent_lockout": {
                    "active": True,
                    "since_round": "100",
                    "checkpoints_elapsed": 0,
                    "diagnosis_passed_count": 0,
                },
                "conservative_running": {"active": False},
            },
            "zombie_recovery": {"checkpoints_elapsed": 999},
        },
        {"round": 100},
    )

    first = runtime_state.advance_silent_lockout_recovery(
        round_id=101,
        diagnosis_ok=True,
        db_path=db_path,
        state_dir=state_dir,
        checkpoints_required=24,
        diagnoses_required=3,
        audit_fn=lambda *_args: None,
    )
    document = _document(db_path)
    assert first["ok"] is True
    assert document["mode"]["silent_lockout"]["checkpoints_elapsed"] == 1
    assert document["mode"]["silent_lockout"]["active"] is True
    assert document["zombie_recovery"]["checkpoints_elapsed"] == 1

    for round_id in range(102, 125):
        runtime_state.advance_silent_lockout_recovery(
            round_id=round_id,
            diagnosis_ok=True,
            db_path=db_path,
            state_dir=state_dir,
            checkpoints_required=24,
            diagnoses_required=3,
            audit_fn=lambda *_args: None,
        )
    document = _document(db_path)
    assert document["mode"]["silent_lockout"]["active"] is False
    assert document["zombie_recovery"]["checkpoints_elapsed"] == 24
    assert document["zombie_recovery"]["recovered_at"]


def test_p1_diagnosis_is_fail_closed_and_checks_all_state_conditions(tmp_path):
    document = {
        "runtime": {},
        "mode": {"audit_readonly": False},
        "resource": {"side_pressure": 0.4},
        "pending": {"pending_queue": []},
        "governance": {"oscillation_locks": []},
    }
    db_path, state_dir = _seed(tmp_path, document, {"round": 101})

    good = runtime_state.p1_diagnosis(
        "tool_error_Bash",
        db_path=db_path,
        state_dir=state_dir,
        max_side_pressure=0.75,
        max_pending=50,
        no_p1_rounds=10,
    )
    assert good["ok"] is True

    document["mode"]["audit_readonly"] = True
    db_path2, state_dir2 = _seed(tmp_path / "audit", document, {"round": 101})
    assert runtime_state.p1_diagnosis(
        "tool_error_Bash",
        db_path=db_path2,
        state_dir=state_dir2,
    )["ok"] is False

    document["mode"]["audit_readonly"] = False
    document["governance"]["oscillation_locks"] = [{"rule_id": "r1"}]
    db_path3, state_dir3 = _seed(tmp_path / "osc", document, {"round": 101})
    assert runtime_state.p1_diagnosis(
        "tool_error_Bash",
        db_path=db_path3,
        state_dir=state_dir3,
    )["ok"] is False

    document["governance"]["oscillation_locks"] = []
    document["pending"]["pending_queue"] = [{} for _ in range(50)]
    db_path4, state_dir4 = _seed(tmp_path / "pending", document, {"round": 101})
    assert runtime_state.p1_diagnosis(
        "tool_error_Bash",
        db_path=db_path4,
        state_dir=state_dir4,
    )["ok"] is False

    document["pending"]["pending_queue"] = []
    document["resource"]["side_pressure"] = 0.8
    db_path5, state_dir5 = _seed(tmp_path / "side", document, {"round": 101})
    assert runtime_state.p1_diagnosis(
        "tool_error_Bash",
        db_path=db_path5,
        state_dir=state_dir5,
    )["ok"] is False


def test_audit_readonly_needs_three_signals_in_20_and_exits_after_10_quiet(tmp_path):
    db_path, state_dir = _seed(tmp_path, {"runtime": {}}, {"round": 1})
    audits = []

    for round_id in (1, 2):
        result = runtime_state.observe_audit_signals(
            round_id=round_id,
            deposition_warning=True,
            db_path=db_path,
            state_dir=state_dir,
            audit_fn=lambda event_type, extra: audits.append((event_type, extra)),
        )
        assert result["audit_readonly"] is False

    result = runtime_state.observe_audit_signals(
        round_id=3,
        deposition_warning=True,
        db_path=db_path,
        state_dir=state_dir,
        audit_fn=lambda event_type, extra: audits.append((event_type, extra)),
    )
    assert result["audit_readonly"] is True
    assert _document(db_path)["mode"]["audit_readonly"] is True

    for round_id in range(4, 13):
        result = runtime_state.observe_audit_signals(
            round_id=round_id,
            deposition_warning=False,
            db_path=db_path,
            state_dir=state_dir,
            audit_fn=lambda event_type, extra: audits.append((event_type, extra)),
        )
        assert result["audit_readonly"] is True

    result = runtime_state.observe_audit_signals(
        round_id=13,
        deposition_warning=False,
        db_path=db_path,
        state_dir=state_dir,
        audit_fn=lambda event_type, extra: audits.append((event_type, extra)),
    )
    assert result["audit_readonly"] is False
    assert _document(db_path)["mode"]["audit_readonly"] is False
    assert "audit_readonly" in [event for event, _ in audits]
    assert "audit_readonly_exit" in [event for event, _ in audits]


def test_audit_text_events_do_not_substitute_for_state_signals(tmp_path):
    db_path, state_dir = _seed(tmp_path, {"runtime": {}}, {"round": 1})
    logs = state_dir.parent / "logs"
    logs.mkdir()
    (logs / "dgen_events.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"event_type": "audit_readonly", "round_id": 1}),
                json.dumps({"event_type": "audit_readonly", "round_id": 2}),
                json.dumps({"event_type": "audit_readonly", "round_id": 3}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    for round_id in (1, 2, 3):
        result = runtime_state.observe_audit_signals(
            round_id=round_id,
            deposition_warning=False,
            oscillation_locked_count=0,
            db_path=db_path,
            state_dir=state_dir,
            audit_fn=lambda *_args: None,
        )
    assert result["audit_readonly"] is False


def test_audit_signals_outside_window_do_not_trigger(tmp_path):
    db_path, state_dir = _seed(tmp_path, {"runtime": {}}, {"round": 1})
    for round_id in (1, 10, 21):
        result = runtime_state.observe_audit_signals(
            round_id=round_id,
            deposition_warning=True,
            db_path=db_path,
            state_dir=state_dir,
            window_rounds=20,
            audit_fn=lambda *_args: None,
        )
    assert result["audit_readonly"] is False


def test_pose_authority_one_time_migration_requires_legacy_event_evidence(tmp_path):
    db_path, state_dir = _seed(
        tmp_path,
        {
            "runtime": {"current_round_id": "59"},
            "pose": {
                "angle": 0.0,
                "frozen": False,
                "last_flip_round": None,
                "flip_cooldown": 0,
                "observed": {"mode": "upright", "direction": {}, "schema": 1},
            },
        },
        {"round": 59},
    )
    flip_path = tmp_path / "shalou" / "flip_state.json"
    flip_path.parent.mkdir()
    flip_path.write_text(
        json.dumps({
            "angle": 31.75,
            "mode": "arbitrary",
            "direction": {"label": "任意"},
            "last_flip_round": 57,
            "cooldown_until_round": 60,
            "flip": {"last": {"at_round": 57}, "events": [{"at_round": 57}]},
        }),
        encoding="utf-8",
    )
    result = runtime_state.migrate_pose_authority_from_verified_legacy(
        flip_state_path=flip_path,
        db_path=db_path,
        state_dir=state_dir,
    )
    assert result["ok"] is True
    assert result["migrated"] is True
    pose = _document(db_path)["pose"]
    assert pose["angle"] == 31.75
    assert pose["observed"]["mode"] == "arbitrary"
    assert pose["observed"]["direction"] == {"label": "任意"}
    assert pose["last_flip_round"] == 57
    assert pose["flip_cooldown"] == 60
    assert pose["migration"]["evidence"] == "flip.last/events at_round"

    reconciled = runtime_state.reconcile_pose_authority(
        flip_state_path=flip_path,
        db_path=db_path,
        state_dir=state_dir,
        audit_fn=lambda *_args: {"ack": True},
    )
    assert reconciled["ok"] is True
    assert reconciled["conflict"] is False


def test_pose_conflict_authority_wins_and_appends_conflict_receipt(tmp_path):
    db_path, state_dir = _seed(
        tmp_path,
        {
            "runtime": {"current_round_id": "59"},
            "pose": {
                "angle": 0.0,
                "frozen": False,
                "last_flip_round": 57,
                "flip_cooldown": 60,
                "observed": {"mode": "upright", "direction": {}, "schema": 1},
            },
        },
        {"round": 59},
    )
    flip_path = tmp_path / "shalou" / "flip_state.json"
    flip_path.parent.mkdir()
    flip_path.write_text(
        json.dumps({
            "angle": 0.0,
            "mode": "upright",
            "last_flip_round": 50,
            "cooldown_until_round": 53,
        }),
        encoding="utf-8",
    )
    audits = []
    result = runtime_state.reconcile_pose_authority(
        flip_state_path=flip_path,
        db_path=db_path,
        state_dir=state_dir,
        audit_fn=lambda event_type, extra: audits.append((event_type, extra)) or {"ack": True},
    )
    assert result["ok"] is True
    assert result["conflict"] is True
    mirror = json.loads(flip_path.read_text(encoding="utf-8"))
    assert mirror["last_flip_round"] == 57
    assert mirror["cooldown_until_round"] == 60
    assert _document(db_path)["pose"]["last_flip_round"] == 57
    assert _document(db_path)["pose"]["flip_cooldown"] == 60
    conflict_lines = (
        state_dir / "pose_conflicts.jsonl"
    ).read_text(encoding="utf-8").splitlines()
    assert len(conflict_lines) == 1
    receipt = json.loads(conflict_lines[0])
    assert receipt["resolution"] == "engine_state_authority_wins"
    assert receipt["mirror_before"] == {
        "last_flip_round": 50,
        "cooldown_until_round": 53,
    }
    assert audits[0][0] == "restore_drift"
    assert audits[0][1]["client_request_id"] == "pose_conflict:57:60:53"


def test_newer_corroborated_mirror_is_promoted_not_rolled_back(tmp_path):
    """R81 回放：首翻已写 mirror=81/84，旧 authority=78/81 不得回滚冷却。"""
    db_path, state_dir = _seed(
        tmp_path,
        {
            "runtime": {"current_round_id": "81"},
            "pose": {
                "angle": 27.85,
                "frozen": False,
                "last_flip_round": 78,
                "flip_cooldown": 81,
                "observed": {
                    "mode": "arbitrary",
                    "direction": {"label": "任意"},
                    "schema": 1,
                },
            },
        },
        {"round": 81},
    )
    flip_path = tmp_path / "shalou" / "flip_state.json"
    flip_path.parent.mkdir()
    flip_path.write_text(
        json.dumps({
            "angle": 0.0,
            "mode": "upright",
            "direction": {"label": "正放"},
            "last_flip_round": 81,
            "cooldown_until_round": 84,
            "flip": {
                "last": {"at_round": 81, "type": "reverse"},
                "events": [{"at_round": 81, "type": "reverse"}],
            },
        }),
        encoding="utf-8",
    )
    audits = []
    reconciled = runtime_state.reconcile_pose_authority(
        flip_state_path=flip_path,
        db_path=db_path,
        state_dir=state_dir,
        audit_fn=lambda event_type, extra: audits.append(
            (event_type, extra)
        ) or {"ack": True},
    )
    assert reconciled["ok"] is True
    assert reconciled["conflict"] is True
    assert reconciled["resolution"] == "newer_corroborated_mirror_promoted"

    mirror = json.loads(flip_path.read_text(encoding="utf-8"))
    assert mirror["last_flip_round"] == 81
    assert mirror["cooldown_until_round"] == 84
    pose = _document(db_path)["pose"]
    assert pose["last_flip_round"] == 81
    assert pose["flip_cooldown"] == 84
    assert pose["angle"] == 0.0

    receipt = json.loads(
        (state_dir / "pose_conflicts.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()[0]
    )
    assert receipt["resolution"] == "newer_corroborated_mirror_promoted"
    assert receipt["authority_before"] == {
        "last_flip_round": 78,
        "flip_cooldown": 81,
    }
    assert receipt["authority"] == {
        "last_flip_round": 81,
        "flip_cooldown": 84,
    }
    assert receipt["mirror_before"] == {
        "last_flip_round": 81,
        "cooldown_until_round": 84,
    }
    assert audits[0][0] == "restore_drift"
    assert "did not roll back cooldown" in audits[0][1]["reason"]

    # 即使迟到的旧 mirror 随后再次出现，也不能把 authority 降回 78/81。
    flip_path.write_text(
        json.dumps({
            "angle": 0.0,
            "mode": "upright",
            "last_flip_round": 78,
            "cooldown_until_round": 81,
            "flip": {
                "last": {"at_round": 78},
                "events": [{"at_round": 78}],
            },
        }),
        encoding="utf-8",
    )
    stale = runtime_state.record_pose_authority_from_flip_state(
        flip_state_path=flip_path,
        db_path=db_path,
        state_dir=state_dir,
    )
    assert stale["ok"] is True
    assert stale["recorded"] is False
    assert stale["ignored"] == "not_newer"
    pose = _document(db_path)["pose"]
    assert pose["last_flip_round"] == 81
    assert pose["flip_cooldown"] == 84


def test_r81_timeline_replay_reconcile_then_second_flip_is_rejected(
    tmp_path,
):
    """R81 三时点回放：旧 authority 不得使同轮 potential 通过冷却门。"""
    db_path, state_dir = _seed(
        tmp_path,
        {
            "runtime": {"current_round_id": "81"},
            "pose": {
                "angle": 27.85,
                "frozen": False,
                "last_flip_round": 78,
                "flip_cooldown": 81,
                "observed": {
                    "mode": "arbitrary",
                    "direction": {"label": "任意"},
                    "schema": 1,
                },
            },
        },
        {"round": 81},
    )
    storage_dir = tmp_path / "shalou"
    storage_dir.mkdir()
    flip_path = storage_dir / "flip_state.json"
    reverse_event = {
        "ts": "2026-12-21T00:38:40.541575",
        "type": "reverse",
        "from_angle": 27.85,
        "to_angle": 0.0,
        "count": 22,
        "at_round": 81,
    }
    flip_path.write_text(
        json.dumps({
            "angle": 0.0,
            "mode": "upright",
            "direction": {"label": "正放"},
            "last_flip_round": 81,
            "cooldown_until_round": 84,
            "round": {"last": 81, "user_input_last": 81},
            "flow": {
                "total_read": 0,
                "total_write": 0,
                "io": [],
                "last_io_round": 81,
            },
            "flip": {
                "count": 22,
                "last": reverse_event,
                "events": [reverse_event],
            },
        }),
        encoding="utf-8",
    )
    print(
        "R81_REPLAY stage=mirror_written "
        "mirror=81/84 authority=78/81"
    )

    reconciled = runtime_state.reconcile_pose_authority(
        flip_state_path=flip_path,
        db_path=db_path,
        state_dir=state_dir,
        audit_fn=lambda *_args: {"ack": True},
    )
    assert reconciled["resolution"] == "newer_corroborated_mirror_promoted"
    print(
        "R81_REPLAY stage=reconciled "
        "resolution=%s authority=81/84 mirror=81/84"
        % reconciled["resolution"]
    )

    flip_source = (
        Path(__file__).resolve().parents[2].parent
        / "shalou"
        / "engine"
        / "shalou"
        / "flip.py"
    )
    spec = importlib.util.spec_from_file_location(
        "shalou_flip_r81_replay", flip_source
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    second = module.execute_flip(
        "potential",
        storage_dir=str(storage_dir),
        source="r81-replay",
        target_angle=27.85,
    )
    assert second["ok"] is False
    assert second["error"] == "冷却中"
    assert second["cooldown_until_round"] == 84
    print(
        "R81_REPLAY stage=second_checked "
        "ok=False error=冷却中 cooldown_until=84"
    )

    final_mirror = json.loads(flip_path.read_text(encoding="utf-8"))
    assert final_mirror["angle"] == 0.0
    assert final_mirror["last_flip_round"] == 81
    assert final_mirror["cooldown_until_round"] == 84
    assert final_mirror["flip"]["count"] == 22


def test_completed_flip_write_is_promoted_to_pose_authority(tmp_path):
    db_path, state_dir = _seed(
        tmp_path,
        {
            "runtime": {"current_round_id": "59"},
            "pose": {
                "angle": 0.0,
                "frozen": False,
                "last_flip_round": 57,
                "flip_cooldown": 60,
                "observed": {"mode": "upright", "direction": {}, "schema": 1},
            },
        },
        {"round": 59},
    )
    flip_path = tmp_path / "shalou" / "flip_state.json"
    flip_path.parent.mkdir()
    flip_path.write_text(
        json.dumps({
            "angle": 44.13,
            "mode": "arbitrary",
            "direction": {"label": "任意"},
            "last_flip_round": 59,
            "cooldown_until_round": 62,
        }),
        encoding="utf-8",
    )
    result = runtime_state.record_pose_authority_from_flip_state(
        flip_state_path=flip_path,
        db_path=db_path,
        state_dir=state_dir,
    )
    assert result["ok"] is True
    pose = _document(db_path)["pose"]
    assert pose["angle"] == 44.13
    assert pose["last_flip_round"] == 59
    assert pose["flip_cooldown"] == 62
    assert pose["observed"]["mode"] == "arbitrary"
    assert runtime_state.reconcile_pose_authority(
        flip_state_path=flip_path,
        db_path=db_path,
        state_dir=state_dir,
        audit_fn=lambda *_args: {"ack": True},
    )["conflict"] is False
