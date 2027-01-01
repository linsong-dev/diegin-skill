from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
from pathlib import Path
import sys


def _load_gate():
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    original_dont_write_bytecode = sys.dont_write_bytecode
    sink = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    try:
        sys.stdout = sink
        sys.stderr = sink
        sys.dont_write_bytecode = True
        path = Path(__file__).resolve().parents[2] / "engine" / "diegin_gate.py"
        spec = importlib.util.spec_from_file_location("_dgen_gate_target_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.stdout = original_stdout
        sys.stderr = original_stderr
        sys.dont_write_bytecode = original_dont_write_bytecode
        sink.close()


def _write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _fixture_root(tmp_path):
    root = tmp_path / "release"
    _write(root, "engine/call.py", "VALUE = 1\n")
    _write(root, "hooks/hook.ps1", "Write-Output ok\n")
    _write(root, "config/settings.toml", "enabled = true\n")
    _write(root, "SKILL.md", "skill\n")
    _write(
        root,
        "engine/evo/rules/interception_rules.json",
        json.dumps(
            [
                {
                    "id": "rule_a",
                    "trigger_condition": "tool_name == 'Bash'",
                    "action": "block",
                    "severity": "high",
                    "triggered_count": 10,
                    "last_triggered": "2026-11-23T10:00:00",
                    "updated_round": 10,
                    "active_layer_rounds": 4,
                }
            ]
        ),
    )
    _write(
        root,
        "engine/evo/rules/domain_rules/domain_fixture.json",
        json.dumps(
            [
                {
                    "id": "domain_cap",
                    "trigger_condition": "'position' in context",
                    "action": "warn",
                    "severity": "high",
                    "logic": {"expected": "single position <= 20%"},
                    "triggered_count": 1,
                }
            ]
        ),
    )
    return root


def test_release_target_fingerprint_is_semantic_and_path_stable(tmp_path):
    gate = _load_gate()
    manifest_fn = getattr(gate, "_release_target_manifest")
    root = _fixture_root(tmp_path)
    first = manifest_fn(root)
    second = manifest_fn(root)

    assert first == second
    assert first["target_fingerprint"].startswith("sha256:")

    _write(root, "bin/.venv/dependency.py", "VALUE = 'environment-only'\n")
    assert manifest_fn(root) == first

    rules_path = root / "engine" / "evo" / "rules" / "interception_rules.json"
    rules = json.loads(rules_path.read_text(encoding="utf-8"))
    rules[0]["triggered_count"] = 999
    rules[0]["last_triggered"] = "2026-11-24T10:00:00"
    rules[0]["updated_round"] = 9999
    rules[0]["active_layer_rounds"] = 77
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    assert manifest_fn(root)["target_fingerprint"] == first["target_fingerprint"]

    rules[0]["trigger_condition"] = "tool_name == 'Read'"
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    rule_changed = manifest_fn(root)
    assert rule_changed["rules_fingerprint"] != first["rules_fingerprint"]
    assert rule_changed["target_fingerprint"] != first["target_fingerprint"]

    domain_path = (
        root / "engine" / "evo" / "rules" / "domain_rules" / "domain_fixture.json"
    )
    domain = json.loads(domain_path.read_text(encoding="utf-8"))
    domain[0]["triggered_count"] = 999
    domain_path.write_text(json.dumps(domain), encoding="utf-8")
    assert manifest_fn(root) == rule_changed
    domain[0]["logic"]["expected"] = "single position <= 10%"
    domain_path.write_text(json.dumps(domain), encoding="utf-8")
    domain_changed = manifest_fn(root)
    assert domain_changed["rules_fingerprint"] != rule_changed["rules_fingerprint"]
    assert domain_changed["target_fingerprint"] != rule_changed["target_fingerprint"]

    _write(root, "engine/call.py", "VALUE = 2\n")
    code_changed = manifest_fn(root)
    assert code_changed["code_fingerprint"] != first["code_fingerprint"]
    assert code_changed["target_fingerprint"] != domain_changed["target_fingerprint"]


def test_external_audit_mode_is_session_scoped(tmp_path, monkeypatch):
    gate = _load_gate()
    expected = "sha256:" + "a" * 64
    snapshots = iter([
        {"C:/protected/state.json": {"sha256": "a", "mtime_ns": 1}},
        {"C:/protected/state.json": {"sha256": "a", "mtime_ns": 1}},
    ])
    monkeypatch.setattr(gate, "STATE", str(tmp_path / "state"))
    monkeypatch.setattr(
        gate, "_release_target_manifest",
        lambda _root=None: {"target_fingerprint": expected},
    )
    monkeypatch.setattr(
        gate, "_external_audit_snapshot", lambda: next(snapshots)
    )

    start = gate._external_audit_mode("begin", session_id="audit-session")
    status = gate._external_audit_mode("status", session_id="audit-session")
    end = gate._external_audit_mode("end", session_id="audit-session")

    assert start["active"] is True
    assert start["target_fingerprint"] == expected
    assert status["active"] is True
    assert status["session_id"] == "audit-session"
    assert end["active"] is False
    assert end["boundary_ok"] is True
    assert end["protected_changes"] == []


def test_external_audit_status_invalidates_on_target_change(
    tmp_path, monkeypatch
):
    gate = _load_gate()
    first = "sha256:" + "a" * 64
    second = "sha256:" + "b" * 64
    monkeypatch.setattr(gate, "STATE", str(tmp_path / "state"))
    monkeypatch.setattr(
        gate,
        "_release_target_manifest",
        lambda _root=None: {"target_fingerprint": first},
    )
    monkeypatch.setattr(
        gate, "_external_audit_snapshot", lambda: {"state": {"sha256": "a"}}
    )
    gate._external_audit_mode("begin", session_id="audit-session")

    monkeypatch.setattr(
        gate,
        "_release_target_manifest",
        lambda _root=None: {"target_fingerprint": second},
    )
    status = gate._external_audit_mode(
        "status", session_id="audit-session"
    )

    assert status["registered_active"] is True
    assert status["target_match"] is False
    assert status["active"] is False
    assert status["target_fingerprint"] == first
    assert status["current_target_fingerprint"] == second


def test_external_audit_end_detects_protected_file_change(tmp_path, monkeypatch):
    gate = _load_gate()
    expected = "sha256:" + "c" * 64
    before = {"C:/protected/state.json": {"sha256": "a", "mtime_ns": 1}}
    after = {"C:/protected/state.json": {"sha256": "b", "mtime_ns": 2}}
    snapshots = iter([before, after])
    monkeypatch.setattr(gate, "STATE", str(tmp_path / "state"))
    monkeypatch.setattr(
        gate,
        "_release_target_manifest",
        lambda _root=None: {"target_fingerprint": expected},
    )
    monkeypatch.setattr(
        gate, "_external_audit_snapshot", lambda: next(snapshots)
    )

    gate._external_audit_mode("begin", session_id="audit-session")
    end = gate._external_audit_mode("end", session_id="audit-session")

    assert end["boundary_ok"] is False
    assert end["protected_changes"] == ["C:/protected/state.json"]


def test_hooks_consume_external_audit_mode_without_strike_mutation():
    root = Path(__file__).resolve().parents[2]
    pre_text = (root / "hooks" / "diegin_pre_tool.ps1").read_text(
        encoding="utf-8-sig"
    )
    post_text = (root / "hooks" / "diegin_post_tool.ps1").read_text(
        encoding="utf-8-sig"
    )

    assert "Test-DieginExternalAuditMode" in pre_text
    assert "Test-DieginExternalAuditProbe" in pre_text
    assert "[AUDIT-READONLY] DENY" in pre_text
    assert "sync(?:\\.ps1|_shalou\\.ps1)" in pre_text
    assert "better-harness\\.mjs" in pre_text
    assert "audit-end" in pre_text
    assert "Test-DieginExternalAuditMode" in post_text
    assert "Test-DieginExternalAuditProbe" in post_text
    assert "[AUDIT-READONLY] observed" in post_text
    assert "external_audit_mode_skip" in post_text
    assert "external_audit_mode_late_skip" in post_text


def test_external_receipt_requires_matching_target():
    gate = _load_gate()
    now = dt.datetime(2026, 11, 23, 12, 0, 0)
    fresh = (now - dt.timedelta(hours=1)).isoformat()
    expected = "sha256:" + "a" * 64
    receipt_base = {
        "ts": fresh,
        "verdict": "ok",
        "blocking": 0,
        "checkpoint_count": 970,
    }

    missing = gate._judge_external_receipt(
        receipt_base,
        now=now,
        current_checkpoint=1000,
        expected_target=expected,
    )
    mismatch = gate._judge_external_receipt(
        dict(receipt_base, target_fingerprint="sha256:" + "b" * 64),
        now=now,
        current_checkpoint=1000,
        expected_target=expected,
    )
    match = gate._judge_external_receipt(
        dict(receipt_base, target_fingerprint=expected),
        now=now,
        current_checkpoint=1000,
        expected_target=expected,
    )

    assert missing[:2] == (False, "target_missing")
    assert mismatch[:2] == (False, "target_mismatch")
    assert match[:2] == (True, "ok")


def test_gate_g2_rejects_zero_executed_nonzero_suite(tmp_path, monkeypatch):
    gate = _load_gate()
    monkeypatch.setattr(gate, "STATE", str(tmp_path / "state"))
    monkeypatch.setattr(
        gate,
        "_run_suite",
        lambda force: {
            "passed": 0,
            "failed": 0,
            "names": [],
            "returncode": 1,
            "total": 0,
            "excerpt": "Traceback",
        },
    )

    result = gate.gate_g2()

    assert result["verdict"] == "fail"
    suite = next(item for item in result["checks"] if item["id"] == "suite_green")
    assert suite["ok"] is False
    assert "rc=1" in suite["detail"]


def test_gate_g2_records_target_bound_suite_evidence(tmp_path, monkeypatch):
    gate = _load_gate()
    state = tmp_path / "state"
    target = {
        "target_fingerprint": "sha256:" + "1" * 64,
        "code_fingerprint": "sha256:" + "2" * 64,
        "rules_fingerprint": "sha256:" + "3" * 64,
    }
    monkeypatch.setattr(gate, "STATE", str(state))
    monkeypatch.setattr(
        gate, "_release_target_manifest", lambda _root=None: target
    )
    monkeypatch.setattr(
        gate,
        "_run_suite",
        lambda force: {
            "passed": 12,
            "failed": 0,
            "names": [],
            "returncode": 0,
            "total": 12,
            "excerpt": "",
        },
    )

    result = gate.gate_g2()
    suite = json.loads((state / "gate_last_suite.json").read_text("utf-8"))

    assert result["verdict"] == "ok"
    assert suite["schema"] == "dgen-suite-evidence/v2"
    assert suite["target_fingerprint"] == target["target_fingerprint"]
    assert suite["code_fingerprint"] == target["code_fingerprint"]
    assert suite["rules_fingerprint"] == target["rules_fingerprint"]
    assert suite["target_stable"] is True


def test_gate_g4_rejects_unbound_stale_and_mismatched_suite(
    tmp_path, monkeypatch
):
    gate = _load_gate()
    release = tmp_path / "release"
    state = tmp_path / "state"
    state.mkdir(parents=True)
    release.mkdir()
    manual = release / "manual.txt"
    manual.write_text(
        "| `test_all.py` | engine/ | Python 3.10+ | 0/非 0 | 当前 12/12 |\n",
        encoding="utf-8",
    )
    for name in ("README.md", "README.en.md"):
        (release / name).write_text(
            "结果: 12/12 通过 (0 失败)\n"
            "│   ├── test_all.py       12 end-to-end tests\n",
            encoding="utf-8",
        )
    target = {
        "target_fingerprint": "sha256:" + "1" * 64,
        "code_fingerprint": "sha256:" + "2" * 64,
        "rules_fingerprint": "sha256:" + "3" * 64,
    }
    monkeypatch.setattr(gate, "BASE", release)
    monkeypatch.setattr(gate, "STATE", str(state))
    monkeypatch.setattr(
        gate, "_release_target_manifest", lambda _root=None: target
    )
    monkeypatch.setattr(gate, "_runtime_checkpoint_count", lambda: 100)
    monkeypatch.setenv("DGEN_MANUAL", str(manual))

    def write_suite(**overrides):
        record = {
            "schema": "dgen-suite-evidence/v2",
            "ts": dt.datetime.now().astimezone().isoformat(),
            "target_fingerprint": target["target_fingerprint"],
            "code_fingerprint": target["code_fingerprint"],
            "rules_fingerprint": target["rules_fingerprint"],
            "target_stable": True,
            "passed": 12,
            "failed": 0,
            "total": 12,
            "normal_returncode": 0,
            "forced_hint_returncode": 0,
            "checkpoint_count": 100,
        }
        record.update(overrides)
        (state / "gate_last_suite.json").write_text(
            json.dumps(record), encoding="utf-8"
        )

    def detail():
        result = gate.gate_g4()
        return next(
            item for item in result["checks"] if item["id"] == "doc_test_count"
        )

    write_suite()
    record = json.loads((state / "gate_last_suite.json").read_text("utf-8"))
    record.pop("target_fingerprint")
    (state / "gate_last_suite.json").write_text(json.dumps(record), "utf-8")
    assert detail()["ok"] is False
    assert "suite_target_missing" in detail()["detail"]

    write_suite(checkpoint_count=60)
    assert detail()["ok"] is False
    assert "suite_checkpoint_stale" in detail()["detail"]

    write_suite(checkpoint_count=101)
    assert detail()["ok"] is False
    assert "suite_checkpoint_future" in detail()["detail"]

    write_suite(target_fingerprint="sha256:" + "f" * 64)
    assert detail()["ok"] is False
    assert "suite_target_mismatch" in detail()["detail"]

    write_suite()
    assert detail()["ok"] is True


def test_gate_g5_rejects_expired_task_as_live_repair_path(tmp_path, monkeypatch):
    gate = _load_gate()
    state = tmp_path / "state"
    state.mkdir()
    (state / "gate_worklist.json").write_text(
        json.dumps(
            {
                "G1:broken": {
                    "status": "open",
                    "red_runs": 3,
                    "task_id": "task_expired",
                }
            }
        ),
        encoding="utf-8",
    )
    (state / "constancy_tasks.json").write_text(
        json.dumps({"task_expired": {"task_id": "task_expired", "status": "expired"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(gate, "STATE", str(state))

    result = gate.gate_g5()

    assert result["verdict"] == "fail"
    alive = next(item for item in result["checks"] if item["id"] == "gate_task_alive")
    assert alive["ok"] is False


def test_gate_g6_rejects_old_receipt_after_target_change(tmp_path, monkeypatch):
    gate = _load_gate()
    receipt_path = tmp_path / "receipt.json"
    expected = "sha256:" + "c" * 64
    monkeypatch.setattr(
        gate,
        "_release_target_manifest",
        lambda _root=None: {"target_fingerprint": expected},
    )
    monkeypatch.setattr(gate, "EXTERNAL_RECEIPT", str(receipt_path))
    monkeypatch.setattr(gate, "_runtime_checkpoint_count", lambda: 1000)
    receipt_path.write_text(
        json.dumps(
            {
                "ts": dt.datetime.now().isoformat(),
                "verdict": "ok",
                "blocking": 0,
                "checkpoint_count": 970,
                "target_fingerprint": "sha256:" + "d" * 64,
            }
        ),
        encoding="utf-8",
    )

    result = gate.gate_g6()

    assert result["verdict"] == "fail"
    assert result["target_fingerprint"] == expected
    assert result["checks"][0]["id"] == "external_audit_fresh_green"
    assert "target_mismatch" in result["checks"][0]["detail"]


def test_gate_g6_rejects_unverified_report_and_future_time(tmp_path, monkeypatch):
    gate = _load_gate()
    receipt_path = tmp_path / "receipt.json"
    report_path = tmp_path / "report.json"
    expected = "sha256:" + "a" * 64
    now = _FixedDatetime.now()
    monkeypatch.setattr(
        gate,
        "_release_target_manifest",
        lambda _root=None: {"target_fingerprint": expected},
    )
    monkeypatch.setattr(gate, "EXTERNAL_RECEIPT", str(receipt_path))
    monkeypatch.setattr(gate, "_runtime_checkpoint_count", lambda: 1000)
    monkeypatch.setattr(gate.datetime, "datetime", _FixedDatetime)
    receipt_path.write_text(
        json.dumps(
            {
                "ts": now.isoformat(),
                "verdict": "ok",
                "blocking": 0,
                "checkpoint_count": 970,
                "target_fingerprint": expected,
                "report": str(report_path),
                "report_sha256": "0" * 64,
                "auditor": "independent-auditor",
            }
        ),
        encoding="utf-8",
    )

    missing = gate.gate_g6()
    assert missing["verdict"] == "fail"
    assert "report_invalid" in missing["checks"][0]["detail"]

    report_path.write_text(
        json.dumps(
            {
                "verdict": "ok",
                "blocking": 0,
                "target_fingerprint": expected,
                "audited_at": now.isoformat(),
                "auditor": "independent-auditor",
            }
        ),
        encoding="utf-8",
    )
    report_sha = gate._load_external_report(str(report_path))[1]
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["report_sha256"] = report_sha
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    future_ts = (now + dt.timedelta(days=30)).isoformat()
    report_path.write_text(
        json.dumps(
            {
                "verdict": "ok",
                "blocking": 0,
                "target_fingerprint": expected,
                "audited_at": future_ts,
                "auditor": "independent-auditor",
            }
        ),
        encoding="utf-8",
    )
    future_sha = gate._load_external_report(str(report_path))[1]
    future = gate._judge_external_receipt(
        {
            "ts": future_ts,
            "verdict": "ok",
            "blocking": 0,
            "checkpoint_count": 1000,
            "target_fingerprint": expected,
            "report": str(report_path),
            "report_sha256": future_sha,
            "auditor": "independent-auditor",
        },
        now=now,
        current_checkpoint=1000,
        expected_target=expected,
        require_report=True,
    )
    assert future[:2] == (False, "future")


def test_receipt_recorder_accepts_only_current_target(tmp_path, monkeypatch):
    gate = _load_gate()
    receipt_path = tmp_path / "receipt.json"
    report_path = tmp_path / "external.json"
    expected = "sha256:" + "e" * 64
    monkeypatch.setattr(
        gate,
        "_release_target_manifest",
        lambda _root=None: {"target_fingerprint": expected},
    )
    monkeypatch.setattr(gate, "EXTERNAL_RECEIPT", str(receipt_path))
    monkeypatch.setattr(gate, "_runtime_checkpoint_count", lambda: 1000)
    monkeypatch.setattr(gate.datetime, "datetime", _FixedDatetime)
    audited_at = _FixedDatetime.now().isoformat()
    report_path.write_text(
        json.dumps(
            {
                "verdict": "ok",
                "blocking": 0,
                "target_fingerprint": expected,
                "audited_at": audited_at,
                "auditor": "independent-auditor",
            }
        ),
        encoding="utf-8",
    )
    report_sha = gate._load_external_report(str(report_path))[1]

    missing = gate.main(["receipt", "--verdict", "ok", "--blocking", "0"])
    assert missing == 2
    assert not receipt_path.exists()

    mismatch = gate.main(
        [
            "receipt",
            "--verdict",
            "ok",
            "--blocking",
            "0",
            "--report",
            str(report_path),
            "--target-fingerprint",
            "sha256:" + "f" * 64,
        ]
    )
    assert mismatch == 2
    assert not receipt_path.exists()

    accepted = gate.main(
        [
            "receipt",
            "--verdict",
            "ok",
            "--blocking",
            "0",
            "--report",
            str(report_path),
            "--target-fingerprint",
            expected,
        ]
    )
    assert accepted == 0
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["target_fingerprint"] == expected
    assert receipt["checkpoint_count"] == 1000
    assert receipt["report"] == str(report_path)
    assert receipt["report_sha256"] == report_sha
    assert receipt["auditor"] == "independent-auditor"


class _FixedDatetime(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        value = cls(2026, 11, 23, 12, 0, 0)
        return value if tz is None else value.replace(tzinfo=tz)
