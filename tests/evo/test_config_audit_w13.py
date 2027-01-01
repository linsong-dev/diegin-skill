"""Configuration audit keeps its hash ledger and links state changes to W13."""
from __future__ import annotations

import json

import config_check


def _summary(round_id=60, verdict="PASS", fails=None, unknown=None):
    return {
        "round": round_id,
        "summary": {"PASS": 33, "FAIL": len(fails or []), "UNKNOWN": len(unknown or [])},
        "verdict": verdict,
        "checks": {
            "C31": {
                "evidence": {
                    "fails": list(fails or []),
                    "unknown": list(unknown or []),
                }
            }
        },
    }


def test_config_audit_links_changes_and_failures_to_w13(tmp_path, monkeypatch):
    config_file = tmp_path / "config.toml"
    config_file.write_text("value = 1\n", encoding="utf-8")
    audit_log = tmp_path / "logs" / "config_audit.jsonl"
    monkeypatch.setattr(config_check, "AUDIT_LOG", str(audit_log))
    monkeypatch.setattr(config_check, "_LOGS", str(audit_log.parent))
    monkeypatch.setattr(
        config_check,
        "_config_files",
        lambda: {"engine/config/config.toml": str(config_file)},
    )
    events = []

    def audit_fn(event_type, **kwargs):
        events.append((event_type, kwargs))
        return {"ack": True, "event_seq": len(events)}

    monkeypatch.setattr(config_check, "summarize", lambda: _summary())
    first = config_check.audit(audit_fn=audit_fn)
    assert first["event_type"] == "config_changed"
    assert first["event_seq"] == 1
    assert first["w13"]["status"] == "written"

    unchanged = config_check.audit(audit_fn=audit_fn)
    assert unchanged["event_type"] is None
    assert unchanged["w13"]["status"] == "not_applicable_no_state_change"
    assert [event_type for event_type, _ in events] == ["config_changed"]

    config_file.write_text("value = 2\n", encoding="utf-8")
    changed = config_check.audit(audit_fn=audit_fn)
    assert changed["event_type"] == "config_changed"
    assert changed["event_seq"] == 2
    assert events[-1][1]["extra"]["changed"] == ["engine/config/config.toml"]

    monkeypatch.setattr(
        config_check,
        "summarize",
        lambda: _summary(verdict="FAIL", fails=["C01:example"]),
    )
    failed = config_check.audit(audit_fn=audit_fn)
    assert failed["event_type"] == "config_validation_failed"
    assert failed["event_seq"] == 3
    assert failed["w13"]["ack"]["ack"] is True

    rows = [
        json.loads(line)
        for line in audit_log.read_text(encoding="utf-8").splitlines()
    ]
    assert [row.get("event_seq") for row in rows] == [1, None, 2, 3]
    assert [event_type for event_type, _ in events] == [
        "config_changed",
        "config_changed",
        "config_validation_failed",
    ]
