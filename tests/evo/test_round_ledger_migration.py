from __future__ import annotations

import json

import diegin_cron
import due_tasks
import self_mirror
from evo import round_ns


def _write_json(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _seed_round_state(tmp_path, *, current_round=246):
    _write_json(tmp_path / "self_mirror.json", {"round": current_round})
    _write_json(
        tmp_path / "cron_state.json",
        {
            "last_run": {},
            "failures": {},
            "runs": {},
            "history": [],
            "last_run_round": {
                "health_report": 27219,
                "deep_review": 27218,
                "shalou_backup": 27192,
            },
            "last_attempt_round": {
                "health_report": 27219,
                "deep_review": 27218,
            },
            "last_dispatch_round": 27227,
            "last_dispatch_job": "digest_snapshot",
        },
    )


def test_future_round_records_are_due_not_fresh(tmp_path, monkeypatch):
    _seed_round_state(tmp_path)
    monkeypatch.setattr(due_tasks, "STATE", str(tmp_path))

    due = {item["name"]: item for item in due_tasks.due_list()}

    assert set(due) == set(due_tasks.PRIORITY)
    for name in ("health_report", "deep_review", "shalou_backup"):
        assert due[name]["reason"] == "future_round_after_reset"
        assert due[name]["invalid"] is True
        assert due[name]["delta"] < 0


def test_round_ledger_migration_preserves_old_values_and_requeues(tmp_path, monkeypatch):
    _seed_round_state(tmp_path)
    monkeypatch.setattr(due_tasks, "STATE", str(tmp_path))

    result = due_tasks.migrate_round_ledger(246)

    assert result["changed"] is True
    state = json.loads((tmp_path / "cron_state.json").read_text(encoding="utf-8"))
    assert state["last_run_round"] == {}
    assert state["last_attempt_round"] == {}
    assert "last_dispatch_round" not in state
    migration = state["round_migrations"][-1]
    assert migration["migrated_at_round"] == 246
    assert migration["reason"] == "future_round_after_main_namespace_reset"
    assert migration["last_run_round"]["health_report"] == 27219
    assert migration["last_attempt_round"]["deep_review"] == 27218
    assert migration["last_dispatch_round"] == 27227
    round_map = json.loads(
        (tmp_path / "round_namespace_map.json").read_text(encoding="utf-8")
    )
    assert round_map["namespaces"]["main"]["round"] == 246
    assert round_map["namespaces"]["main"]["authoritative"] is True


def test_cron_round_due_requeues_future_record(tmp_path, monkeypatch):
    _seed_round_state(tmp_path)
    monkeypatch.setattr(diegin_cron, "STATE", str(tmp_path))
    monkeypatch.setattr(diegin_cron, "CRON_STATE", str(tmp_path / "cron_state.json"))
    monkeypatch.setattr(diegin_cron, "AUDIT", str(tmp_path / "audit.log"))
    monkeypatch.setattr(diegin_cron, "_round_now", lambda: 246)
    monkeypatch.setattr(diegin_cron, "_rounds_for", lambda name: 10)

    assert diegin_cron._round_due("health_report") is True
    audit = (tmp_path / "audit.log").read_text(encoding="utf-8")
    assert "round_regression" in audit


def test_self_mirror_tick_refreshes_main_round_namespace(tmp_path, monkeypatch):
    state_dir = tmp_path / "var" / "state"
    state_dir.mkdir(parents=True)
    _write_json(state_dir / "self_mirror.json", {"round": 8})
    monkeypatch.setenv("DGEN_ROOT", str(tmp_path))
    monkeypatch.setattr(
        self_mirror, "_STATE_PATH", str(state_dir / "self_mirror.json")
    )

    mirror = self_mirror.SelfMirror()
    mirror._state["round"] = 8
    mirror.tick()

    round_map = json.loads(
        (state_dir / "round_namespace_map.json").read_text(encoding="utf-8")
    )
    assert mirror._state["round"] == 9
    assert round_map["namespaces"]["main"]["round"] == 9
    assert round_map["namespaces"]["main"]["carrier"] == (
        "var/state/self_mirror.json#round"
    )


def test_round_namespace_resolution_is_dynamic_after_import(tmp_path, monkeypatch):
    first = tmp_path / "first"
    second = tmp_path / "second"
    for root, value in ((first, 11), (second, 22)):
        state_dir = root / "var" / "state"
        state_dir.mkdir(parents=True)
        _write_json(state_dir / "self_mirror.json", {"round": value})

    monkeypatch.setenv("DGEN_ROOT", str(first))
    assert round_ns.main_round() == 11
    monkeypatch.setenv("DGEN_ROOT", str(second))
    assert round_ns.main_round() == 22
