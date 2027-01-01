from __future__ import annotations

import datetime as dt
import importlib.util
import json
from pathlib import Path
import shutil
import types


ROOT = Path(__file__).resolve().parents[2]


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_real_g1_adapter_and_due_list_share_adaptive_three_round_cadence(tmp_path):
    gate = _load_module("_dgen_gate_adaptive_integration", ROOT / "engine" / "diegin_gate.py")
    tree = tmp_path / "runtime"
    (tree / "engine").mkdir(parents=True)
    (tree / "var" / "state").mkdir(parents=True)
    shutil.copy2(ROOT / "engine" / "due_tasks.py", tree / "engine" / "due_tasks.py")

    state_dir = tree / "var" / "state"
    (state_dir / "self_mirror.json").write_text(
        json.dumps({"round": 100}), encoding="utf-8"
    )
    (state_dir / "strikes_db.json").write_text(
        json.dumps(
            {
                "probe_a": {"count": 2, "status": "active"},
                "probe_b": {"count": 3, "status": "active"},
            }
        ),
        encoding="utf-8",
    )
    cron_state = state_dir / "cron_state.json"
    cron_state.write_text(
        json.dumps(
            {
                "last_run": {},
                "history": [],
                "failures": {},
                "runs": {},
                "last_run_round": {
                    "deep_review": 95,
                    "health_report": 95,
                    "lockdown_recovery": 95,
                    "digest_snapshot": 95,
                    "downtime_maintenance": 95,
                    "shalou_backup": 95,
                },
            }
        ),
        encoding="utf-8",
    )
    doc_truth = tmp_path / "doc-truth-ok.ps1"
    doc_truth.write_text("exit 0\n", encoding="utf-8")

    due = _load_module("_dgen_due_adaptive_integration", tree / "engine" / "due_tasks.py")
    due_list = due.due_list()
    assert due.rounds_for("deep_review") == 3
    assert any(row["name"] == "deep_review" and row["delta"] == 5 for row in due_list)

    old_base = gate.BASE
    old_cron_state = gate.CRON_STATE
    old_baseline = gate.BASELINE
    old_os_schedule = gate._read_os_schedule
    old_load_cron = gate._load_cron_module
    old_doc_truth = gate.DOC_TRUTH_PS
    try:
        gate.BASE = str(tree)
        gate.CRON_STATE = str(cron_state)
        gate.BASELINE = str(tmp_path / "missing-baseline.json")
        gate.DOC_TRUTH_PS = str(doc_truth)
        gate._read_os_schedule = lambda *args, **kwargs: None
        gate._load_cron_module = lambda: types.SimpleNamespace(
            JOBS={name: {} for name in due.DUE_ROUNDS},
            _read_config=lambda: {},
            _load_state=lambda: json.loads(cron_state.read_text(encoding="utf-8")),
        )
        result = gate.gate_g1(now=dt.datetime(2026, 11, 29, 8, 30, 0))
    finally:
        gate.BASE = old_base
        gate.CRON_STATE = old_cron_state
        gate.BASELINE = old_baseline
        gate._read_os_schedule = old_os_schedule
        gate._load_cron_module = old_load_cron
        gate.DOC_TRUTH_PS = old_doc_truth

    checks = {row["id"]: row for row in result["checks"]}
    assert checks["rounds[deep_review]"]["ok"] is True
    assert "设计 3 轮" in checks["rounds[deep_review]"]["detail"]
