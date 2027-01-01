# -*- coding: utf-8 -*-
"""Stage 4 scheduler, configuration contract, and P6 ratio checks."""
from __future__ import annotations

import json

import config_check
import due_tasks
import shousan_guard


def test_cold_start_deep_review_is_20_rounds(monkeypatch):
    monkeypatch.setattr(
        due_tasks,
        "_authoritative_cold_start",
        lambda: True,
    )
    assert due_tasks.rounds_for("deep_review") == 20
    assert due_tasks.classify_round_record(49, 30, 20)["due"] is False
    assert due_tasks.classify_round_record(50, 30, 20)["due"] is True


def test_non_cold_deep_review_keeps_adaptive_period(tmp_path, monkeypatch):
    (tmp_path / "strikes_db.json").write_text(
        json.dumps(
            {
                "a": {"count": 2},
                "b": {"count": 2},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(due_tasks, "STATE", str(tmp_path))
    monkeypatch.setattr(
        due_tasks,
        "_authoritative_cold_start",
        lambda: False,
    )

    assert due_tasks.rounds_for("deep_review") == 3
    (tmp_path / "strikes_db.json").write_text("{}", encoding="utf-8")
    assert due_tasks.rounds_for("deep_review") == 10


def _write_contract_files(tmp_path, config_text, thresholds):
    cfg = tmp_path / "config.toml"
    cfg.write_text(config_text, encoding="utf-8")
    th = tmp_path / "thresholds.json"
    th.write_text(json.dumps(thresholds), encoding="utf-8")
    ro = tmp_path / "readonly_exempt.json"
    ro.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "match_any": ["Get-Content"],
                "match_none": ["Set-Content"],
                "evaluation": {
                    "applied_at": [
                        "pre_tool:override_block",
                        "post_tool:strike_record",
                        "error_detector:classify",
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    em = tmp_path / "enforcement.json"
    em.write_text(
        json.dumps(
            {"mode": "enforce", "available_modes": ["enforce", "audit"]}
        ),
        encoding="utf-8",
    )
    cb = tmp_path / "breaker.json"
    cb.write_text(json.dumps({"circuit": "closed"}), encoding="utf-8")
    pq = tmp_path / "pending.json"
    pq.write_text(
        json.dumps(
            {"schema_version": "pending_queue/1", "max_size": 100}
        ),
        encoding="utf-8",
    )
    return cfg, th, ro, em, cb, pq


def _bind_config_files(monkeypatch, files, tmp_path):
    cfg, th, ro, em, cb, pq = files
    monkeypatch.setenv("DGEN_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(config_check, "CFG", str(cfg))
    monkeypatch.setattr(config_check, "SRC_CFG", str(cfg))
    monkeypatch.setattr(config_check, "TH", str(th))
    monkeypatch.setattr(config_check, "RO", str(ro))
    monkeypatch.setattr(config_check, "EM", str(em))
    monkeypatch.setattr(config_check, "CB", str(cb))
    monkeypatch.setattr(config_check, "PQ", str(pq))
    monkeypatch.setattr(
        config_check,
        "AUDIT_LOG",
        str(tmp_path / "config_audit.jsonl"),
    )


def test_spec_c16_c17_and_c32_contract(tmp_path, monkeypatch):
    thresholds = {
        "schema": "thresholds/2",
        "updated_by": "test",
        "pending": {"max_size": 100, "retention": 50},
        "p6": {"window": 10},
        "mirror": {"min_interval": 3},
        "courage": {"ttl": 5, "decay": 0.6},
    }
    files = _write_contract_files(
        tmp_path,
        "[maintenance]\nstaging_max_rounds = 40\n",
        thresholds,
    )
    _bind_config_files(monkeypatch, files, tmp_path)

    result = config_check.checks()
    assert result["C16"]["status"] == "PASS"
    assert result["C17"]["status"] == "PASS"
    assert result["C32a"]["status"] == "PASS"
    assert result["C32b"]["status"] == "PASS"

    thresholds["bad_days"] = 1
    thresholds["courage"] = {"ttl": 2, "decay": 0.6}
    thresholds["mirror"] = {"min_interval": 20}
    files = _write_contract_files(
        tmp_path,
        "[maintenance]\nstaging_max_rounds = 40\ncycle_days = 1\n",
        thresholds,
    )
    _bind_config_files(monkeypatch, files, tmp_path)
    result = config_check.checks()
    assert result["C16"]["status"] == "FAIL"
    assert result["C17"]["status"] == "FAIL"
    assert result["C32a"]["status"] == "FAIL"
    assert result["C32b"]["status"] == "FAIL"


def test_p6_cap_reads_configured_ratio(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "thresholds.json").write_text(
        json.dumps({"p6": {"defend3_ratio_cap": 0.4}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("DGEN_STATE_DIR", str(state_dir))
    monkeypatch.setattr(shousan_guard, "_STATE_PATH", None)
    guarded = tmp_path / "guard.json"
    guarded.write_text(
        json.dumps({"rule-1": {"total_recent": 0.2}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(shousan_guard, "_STATE_PATH", str(guarded))

    assert shousan_guard.cap("rule-1", 0.1) == 0.08
