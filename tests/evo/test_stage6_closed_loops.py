"""Stage 6 closure, decision-chain, signal and cleanup receipts."""
from __future__ import annotations

import json

from cleanup_ledger import record_cleanup
from evo import arbiter as arbiter_module
from evo.arbiter import ConflictArbiter, ResolutionType
from evo.closure import ClosureGate
from evo.decision_chain import persist_decision_chain
from evo.rule_engine import InterceptionRule, SuccessPattern


def test_decision_chain_records_p1_p3_p4_p4plus_p6_and_p5():
    arbiter = ConflictArbiter(None)
    blocking = InterceptionRule(
        id="strike_rule",
        trigger_condition="x",
        action="block",
        severity="high",
        lifecycle_status="blocking",
        tags=["self_error"],
    )
    result = arbiter.resolve(
        [blocking],
        [],
        constancy_state={"resumed": True, "tasks": [{"task_id": "task-1"}]},
    )
    assert result.decision == ResolutionType.BLOCK
    by_priority = {item["priority"]: item for item in result.decision_chain}
    assert list(by_priority) == ["P1", "P3", "P4", "P4+", "P6", "P5"]
    assert by_priority["P1"]["outcome"] == "selected"
    assert by_priority["P3"]["outcome"] == "selected"
    assert by_priority["P4+"]["outcome"] == "not_evaluated"

    staged = InterceptionRule(
        id="staged_rule",
        trigger_condition="x",
        action="block",
        severity="high",
        lifecycle_status="staging",
        tags=["举一反三"],
    )
    staged_result = arbiter.resolve([staged], [])
    p5 = next(
        item for item in staged_result.decision_chain
        if item["priority"] == "P5"
    )
    assert staged_result.decision == ResolutionType.ALLOW
    assert p5["outcome"] == "excluded_all"
    assert p5["excluded_rule_ids"] == ["staged_rule"]


def test_decision_chain_records_p6_adjustment_before_p4(monkeypatch):
    monkeypatch.setattr(arbiter_module, "audit_p6", lambda *_args, **_kwargs: None)
    arbiter = ConflictArbiter(None)
    rule = InterceptionRule(
        id="rule_alpha",
        trigger_condition="x",
        action="block",
        severity="high",
        confidence=4.0,
        lifecycle_status="active",
        tags=["守三"],
    )
    pattern = SuccessPattern(
        id="pattern_alpha",
        pattern_name="safe path",
        trigger_scenario="qa",
        decision_logic="allow",
        confidence=4.6,
        lifecycle_status="active",
    )
    result = arbiter.resolve(
        [rule],
        [pattern],
        shalou_hits=[{
            "uid": "mem-1",
            "space": "codex",
            "score": 0.95,
            "text": "rule_alpha block historical failure",
        }],
    )
    by_priority = {item["priority"]: item for item in result.decision_chain}
    assert result.decision == ResolutionType.ALLOW
    assert by_priority["P6"]["outcome"] == "applied"
    assert by_priority["P6"]["adjustments"][0]["rule_id"] == "rule_alpha"
    assert by_priority["P4"]["outcome"] == "selected"


def test_decision_chain_receipt_is_append_only_and_deduplicates_retry(tmp_path):
    chain = [
        {"priority": "P1", "outcome": "not_triggered"},
        {"priority": "P3", "outcome": "not_triggered"},
        {"priority": "P4", "outcome": "selected"},
        {"priority": "P4+", "outcome": "not_evaluated"},
        {"priority": "P6", "outcome": "no_memory"},
        {"priority": "P5", "outcome": "none_excluded"},
    ]
    first = persist_decision_chain(
        round_id=70,
        decision="allow",
        reason="ok",
        chain=chain,
        state_dir=tmp_path,
    )
    second = persist_decision_chain(
        round_id=70,
        decision="allow",
        reason="ok",
        chain=chain,
        state_dir=tmp_path,
    )
    assert first["ok"] is True
    assert second["deduped"] is True
    lines = (tmp_path / "decision_chain.jsonl").read_text(
        encoding="utf-8"
    ).splitlines()
    assert len(lines) == 1
    receipt = json.loads((tmp_path / "last_decision_chain.json").read_text(encoding="utf-8"))
    assert receipt["round_id"] == 70
    assert [item["priority"] for item in receipt["chain"]] == [
        "P1", "P3", "P4", "P4+", "P6", "P5"
    ]


def test_nonconsecutive_decision_receipt_is_marked_as_semantic_replay(tmp_path):
    chain = [
        {"priority": "P1", "outcome": "not_triggered"},
        {"priority": "P3", "outcome": "not_triggered"},
        {"priority": "P4", "outcome": "selected"},
        {"priority": "P4+", "outcome": "not_evaluated"},
        {"priority": "P6", "outcome": "no_memory"},
        {"priority": "P5", "outcome": "none_excluded"},
    ]
    first = persist_decision_chain(
        round_id=70,
        decision="allow",
        reason="ok",
        chain=chain,
        state_dir=tmp_path,
    )
    persist_decision_chain(
        round_id=70,
        decision="block",
        reason="different decision",
        chain=chain,
        state_dir=tmp_path,
    )
    replay = persist_decision_chain(
        round_id=70,
        decision="allow",
        reason="same semantic decision observed again",
        chain=chain,
        state_dir=tmp_path,
    )
    rows = [
        json.loads(line)
        for line in (tmp_path / "decision_chain.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
    ]
    assert replay["deduped"] is False
    assert rows[-1]["receipt_id"] == first["receipt_id"]
    assert rows[-1]["semantic_replay"] is True
    assert rows[-1]["first_seen_at"] == rows[0]["recorded_at"]


def test_task_close_writes_one_w08_package_and_one_task_sealed_receipt(
    tmp_path, monkeypatch
):
    from evo import closure as closure_module

    monkeypatch.setattr(closure_module, "_CLOSURE_DIR", str(tmp_path))
    packages = []
    audits = []
    gate = ClosureGate()

    def writer(package):
        packages.append(dict(package))
        return {"ok": True, "uid": package["id"]}

    def audit(event_type, extra):
        audits.append((event_type, dict(extra)))
        return {"ack": True, "id": "audit_1"}

    for _ in range(2):
        item = gate.close(
            "task-close-1",
            summary="finished",
            status="completed",
            completion_criteria="all checks pass",
            round_no=72,
            seal=True,
            seal_writer=writer,
            audit_fn=audit,
        )

    assert len(packages) == 1
    assert packages[0]["type"] == "封存包"
    assert packages[0]["content"]["task_id"] == "task-close-1"
    assert packages[0]["content"]["completion_criteria"] == "all checks pass"
    assert audits == [(
        "task_sealed",
        {
            "round_id": 72,
            "client_request_id": "task_sealed:%s:72" % packages[0]["id"],
            "package_id": packages[0]["id"],
            "task_id": "task-close-1",
            "task_status": "completed",
            "result": "completed",
        },
    )]
    assert item["seal"]["written"] is True
    assert item["seal"]["audit"]["ack"] is True


def test_cleanup_ledger_keeps_counts_backup_paths_and_append_history(tmp_path):
    ledger = tmp_path / "logs" / "cleanup_ledger.jsonl"
    result = {
        "ok": True,
        "mode": "apply",
        "planned": 3,
        "applied": 2,
        "backup": "D:/backups/one.db",
        "nested": {"active_before": 10, "active_after": 8},
    }
    first = record_cleanup("shalou_maintenance", round_id=73, result=result, ledger_path=ledger)
    second = record_cleanup("shalou_maintenance", round_id=73, result=result, ledger_path=ledger)
    assert first["recorded"] is True
    assert second["recorded"] is True
    entries = [
        json.loads(line)
        for line in ledger.read_text(encoding="utf-8").splitlines()
    ]
    assert len(entries) == 2
    assert entries[0]["counts"]["planned"] == 3
    assert entries[0]["counts"]["nested.active_after"] == 8
    assert "D:/backups/one.db" in entries[0]["paths"]
