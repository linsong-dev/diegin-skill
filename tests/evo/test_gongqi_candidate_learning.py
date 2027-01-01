# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "engine"
EVO = ENGINE / "evo"
for entry in (str(ENGINE), str(EVO)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from evo import gongqi_candidates as gc
from evo.gongqi_verifier import verify_strategy
from evo.verdict_anchor import intent_consistency_score


def _strategy(suffix: str = "one") -> dict:
    return {
        "strategy_key": "utf8-write-readback-" + suffix,
        "pattern_name": "UTF-8 写入后读回验证",
        "trigger_scenario": "写入含中文文件后核对编码和字节",
        "decision_logic": "按目标编码写入，再读回核对 BOM、编码和内容字节，保留失败证据。",
        "trigger_condition": "'writealltext' in cmdlets_invoked and '.md' in cmd_code",
        "boundary_conditions": ["内容语义仍需另行检查"],
    }


def _valid_inputs(round_no: int = 10) -> dict:
    intent = "修复中文文件编码并验证 UTF-8 字节"
    result = "修复中文文件编码并验证 UTF-8 字节成功"
    assert intent_consistency_score(intent, result) >= 0.7
    return {
        "tool_name": "apply_patch",
        "method": "write bytes then read back and verify utf-8 encoding",
        "intent_summary": intent,
        "result_text": result,
        "round_no": round_no,
    }


def test_internal_high_risk_and_context_free_inputs_do_not_enter_queue(tmp_path):
    path = tmp_path / "success_candidates.json"
    base = _valid_inputs()

    internal = gc.enqueue_success_candidate(
        **{**base, "intent_summary": "## Memory Writing Agent: Phase 2"},
        path=path,
    )
    automation = gc.enqueue_success_candidate(
        **{**base, "intent_summary": "Automation: 主杆盘后运行"},
        path=path,
    )
    ack = gc.enqueue_success_candidate(
        **{**base, "intent_summary": "继续"},
        path=path,
    )
    context_dependent = gc.enqueue_success_candidate(
        **{**base, "intent_summary": "审视上述，无误后推进修正"},
        path=path,
    )
    risky = gc.enqueue_success_candidate(
        **{
            **base,
            "intent_summary": "把交易模式切换为 live_candidate 并提交真实订单",
        },
        path=path,
    )

    assert internal["reason"] == "internal_memory_writer"
    assert automation["reason"] == "routine_automation"
    assert ack["reason"] == "context_free_acknowledgement"
    assert context_dependent["reason"] == "context_dependent_intent"
    assert risky["action"] == "skipped_high_risk"
    assert not path.exists()


def test_candidate_text_is_bounded_and_overflow_is_archived(tmp_path):
    path = tmp_path / "success_candidates.json"
    first = gc.enqueue_success_candidate(**_valid_inputs(round_no=1), path=path)
    assert first["action"] == "queued"

    for i in range(2, 202):
        inputs = _valid_inputs(round_no=i)
        inputs["method"] += " variant-%d" % i
        assert gc.enqueue_success_candidate(**inputs, path=path)["action"] == "queued"

    data = json.loads(path.read_text(encoding="utf-8"))
    archive = gc.archive_path(path)
    assert len(data["pending"]) == gc._MAX_PENDING
    assert archive.is_file()
    rows = [json.loads(line) for line in archive.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["archive_reason"] == "queue_capacity_archived"
    assert rows[0]["candidate"]["id"] == first["candidate_id"]


def test_two_of_three_success_waits_for_reflection_not_human_gate(tmp_path):
    assert "super-secret-value" not in gc._sanitize_text(
        "token=super-secret-value api_key='abc123'", 200
    )

    path = tmp_path / "success_candidates.json"
    queued = gc.enqueue_success_candidate(
        tool_name="apply_patch",
        method="write bytes then verify",
        intent_summary="修复中文文件编码",
        result_text="完全不同的输出文本",
        round_no=10,
        path=path,
    )
    result = gc.process_due_success_candidates(
        "继续",
        round_no=11,
        path=path,
        telemetry_recorder=lambda *a, **k: None,
    )
    assert result["pending_reflection_count"] == 1
    candidate = result["pending_reflection"][0]
    assert candidate["status"] == "validated_pending_reflection"
    injected = gc.pending_reflection_items(limit=2, path=path)
    assert len(injected) == 1
    assert injected[0]["id"] == queued["candidate_id"]
    premature = gc.record_success_reflection(
        queued["candidate_id"],
        reflector="攻七复盘",
        reason="尚未注入",
        strategy=_strategy(),
        path=path,
    )
    assert premature["reason"] == "candidate_not_injected_for_reflection"
    claimed = gc.claim_pending_reflection_items(
        limit=2, path=path, round_no=11
    )
    assert len(claimed) == 1
    assert claimed[0]["injection_count"] == 1
    reflection = gc.record_success_reflection(
        queued["candidate_id"],
        reflector="攻七复盘",
        reason="提炼为声明式复测策略",
        strategy=_strategy(),
        path=path,
    )
    assert reflection["ok"] is True


def test_reflection_claim_records_injection_cooldown_and_limit(tmp_path):
    path = tmp_path / "success_candidates.json"
    queued = gc.enqueue_success_candidate(**_valid_inputs(), path=path)
    gc.process_due_success_candidates(
        "继续",
        round_no=11,
        path=path,
        telemetry_recorder=lambda *a, **k: None,
    )

    assert len(gc.claim_pending_reflection_items(
        limit=2, round_no=11, path=path
    )) == 1
    assert gc.claim_pending_reflection_items(
        limit=2, round_no=12, path=path
    ) == []
    assert len(gc.claim_pending_reflection_items(
        limit=2, round_no=13, path=path
    )) == 1
    assert len(gc.claim_pending_reflection_items(
        limit=2, round_no=15, path=path
    )) == 1

    data = json.loads(path.read_text(encoding="utf-8"))
    active = next(x for x in data["pending"] if x["id"] == queued["candidate_id"])
    assert active["injection_count"] == 3
    assert gc.claim_pending_reflection_items(
        limit=2, round_no=16, path=path
    ) == []
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["pending"] == []
    assert data["history"][-1]["status"] == "stalled_unverified"
    assert data["history"][-1]["stall_reason"] == "injection_limit"


def test_reflection_scheduler_reserves_fresh_and_retry_slots(tmp_path):
    path = tmp_path / "success_candidates.json"

    def candidate(cid, created, injections=0, last=None, pending=0):
        return {
            "id": cid,
            "status": "validated_pending_reflection",
            "created_round": created,
            "injection_count": injections,
            "last_injected_round": last,
            "verification_pending_count": pending,
            "verification_pending": pending > 0,
            "intent_summary": cid,
            "method": "method-%s" % cid,
            "result_text": "result-%s" % cid,
        }

    data = {
        "schema": 1,
        "pending": [
            candidate("fresh_a", 1),
            candidate("fresh_b", 2),
            candidate("retry_c", 3, 1, 10, 1),
            candidate("retry_d", 4, 1, 10, 1),
        ],
        "history": [],
    }
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    first = gc.claim_pending_reflection_items(
        limit=2, round_no=20, path=path
    )
    second = gc.claim_pending_reflection_items(
        limit=2, round_no=21, path=path
    )
    assert [x["id"] for x in first] == ["fresh_a", "retry_c"]
    assert [x["id"] for x in second] == ["fresh_b", "retry_d"]


def test_read_only_reflection_metrics_aggregate_without_mutating(tmp_path):
    path = tmp_path / "success_candidates.json"
    payload = {
        "schema": 1,
        "pending": [{
            "id": "candidate_pending",
            "status": "validated_pending_reflection",
            "created_round": 1,
            "injection_count": 1,
            "reflection_submission_count": 1,
            "verification_pending_count": 1,
        }],
        "history": [
            {
                "id": "candidate_verified",
                "status": "verified",
                "created_round": 1,
                "resolved_round": 3,
                "injection_count": 2,
                "reflection_submission_count": 1,
                "verification_verdict": "true",
            },
            {
                "id": "candidate_stalled",
                "status": "stalled_unverified",
                "stall_reason": "verification_pending_limit",
                "created_round": 1,
                "resolved_round": 4,
                "injection_count": 1,
                "verification_pending_count": 3,
            },
            {
                "id": "candidate_rejected",
                "status": "rejected",
                "created_round": 5,
                "verification_verdict": "false",
            },
        ],
    }
    original = json.dumps(payload, ensure_ascii=False)
    path.write_text(original, encoding="utf-8")

    metrics = gc.reflection_metrics(path=path)

    assert path.read_text(encoding="utf-8") == original
    assert metrics["pending_total"] == 1
    assert metrics["injected_total"] == 3
    assert metrics["submitted_total"] == 2
    assert metrics["injection_to_submission_rate"] == 0.6667
    assert metrics["injection_count_histogram"] == {
        "0": 1, "1": 2, "2": 1, "3+": 0
    }
    assert metrics["verification_verdict_counts"] == {
        "true": 1, "false": 1, "pending": 0
    }
    assert metrics["verification_pass_rate"] == 0.5
    assert metrics["stalled_reason_counts"] == {
        "verification_pending_limit": 1
    }
    assert metrics["stalled_without_submission"] == 1
    assert metrics["stalled_pending_at_limit"] == 1
    assert metrics["exit_round_avg"] == 2.5


def test_stalled_reopen_schema_keeps_manual_authority_and_read_only_original():
    schema_path = (
        ROOT / "references" / "攻七停滞候选重开请求_Schema_v1.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    required = set(schema["required"])

    assert {
        "source_record_sha256",
        "original_record_ref",
        "original_record_mode",
        "actor_type",
        "model_callable",
        "new_evidence",
        "human_confirmation",
        "new_attempt_chain_id",
    } <= required
    assert schema["properties"]["model_callable"]["const"] is False
    assert schema["properties"]["original_record_mode"]["const"] == "read_only"
    assert schema["properties"]["actor_type"]["enum"] == [
        "human_operator", "controlled_script"
    ]
    assert schema["properties"]["new_evidence"]["minItems"] == 1


def test_three_pending_verifications_stall_without_marking_false(
    tmp_path, monkeypatch
):
    path = tmp_path / "success_candidates.json"
    queued = gc.enqueue_success_candidate(**_valid_inputs(), path=path)
    gc.process_due_success_candidates(
        "继续",
        round_no=11,
        path=path,
        telemetry_recorder=lambda *a, **k: None,
    )
    monkeypatch.setattr(
        gc,
        "_promote_candidate",
        lambda candidate: {
            "ok": False,
            "reason": "verification_pending",
            "verification_id": "verification_pending_%s"
            % candidate.get("verification_attempt_count", 0),
            "verification_reason": "insufficient_evidence:boundary",
        },
    )

    for claim_round, verify_round in ((11, 12), (13, 14), (15, 16)):
        claimed = gc.claim_pending_reflection_items(
            limit=2, round_no=claim_round, path=path
        )
        assert [x["id"] for x in claimed] == [queued["candidate_id"]]
        assert gc.record_success_reflection(
            queued["candidate_id"],
            reflector="攻七复盘",
            reason="第 %d 次提炼" % claim_round,
            strategy=_strategy("pending-%d" % claim_round),
            path=path,
        )["ok"] is True
        result = gc.process_due_success_candidates(
            "继续",
            round_no=verify_round,
            path=path,
            telemetry_recorder=lambda *a, **k: None,
        )

    assert result["stalled_count"] == 1
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["pending"] == []
    assert data["history"][-1]["status"] == "stalled_unverified"
    assert data["history"][-1]["stall_reason"] == "verification_pending_limit"
    assert data["history"][-1]["verification_pending_count"] == 3


def test_independent_verifier_ignores_reflector_self_verdict():
    candidate = {
        **_valid_inputs(),
        "id": "candidate_verify",
        "tool_ok": True,
        "feedback_check": {"negative": False},
        "method_sha256": "a" * 64,
        "claimed_verdict": "true",
    }
    strategy = {**_strategy(), "verdict": "true"}
    accepted = verify_strategy(candidate, strategy)
    assert accepted["verifier"] == "gongqi_deterministic_verifier_v1"
    assert accepted["verdict"] == "true"

    unrelated = {
        "strategy_key": "unrelated-calendar-summary",
        "pattern_name": "总结日历",
        "trigger_scenario": "用户需要汇总未来会议安排",
        "decision_logic": "读取会议清单后按日期整理并输出摘要。",
        "boundary_conditions": ["不得代表用户接受会议"],
        "verdict": "true",
    }
    rejected = verify_strategy(candidate, unrelated)
    assert rejected["verdict"] == "pending"

    executable = {**_strategy(), "decision_logic": "powershell.exe -File run.ps1 && exit"}
    hard_rejected = verify_strategy(candidate, executable)
    assert hard_rejected["verdict"] == "false"


def test_w10_writer_uses_independent_verifier_verdict(monkeypatch):
    import shalou.diegin_integration as integration

    captured = []

    def fake_write(document):
        captured.append(document)
        return {"ok": True, "id": document["id"]}

    monkeypatch.setattr(integration, "memory_write_verification", fake_write)
    candidate = {
        **_valid_inputs(),
        "id": "candidate_w10",
        "tool_ok": True,
        "feedback_check": {"negative": False},
        "method_sha256": "b" * 64,
    }

    accepted = gc._write_candidate_verification(
        candidate, _strategy(), "pattern_0_123456789abc"
    )
    assert accepted["ok"] is True
    assert accepted["verdict"] == "true"
    assert captured[-1]["verdict"] == "true"
    assert captured[-1]["metadata"]["evaluator"] == "gongqi_deterministic_verifier_v1"

    unrelated = {
        "strategy_key": "unrelated-calendar-summary",
        "pattern_name": "总结日历",
        "trigger_scenario": "用户需要汇总未来会议安排",
        "decision_logic": "读取会议清单后按日期整理并输出摘要。",
        "boundary_conditions": ["不得代表用户接受会议"],
    }
    pending = gc._write_candidate_verification(
        candidate, unrelated, "pattern_0_abcdef123456"
    )
    assert pending["ok"] is True
    assert pending["verdict"] == "pending"
    assert captured[-1]["status"] == "pending"


def test_history_capacity_archives_oldest_instead_of_truncating(tmp_path):
    path = tmp_path / "success_candidates.json"
    payload = {
        "schema": 1,
        "updated_round": 1,
        "pending": [{
            "id": "candidate_discard",
            "status": "validated_pending_approval",
            "method": "password=secret-value",
            "intent_summary": "清理候选",
        }],
        "history": [
            {"id": "old_%03d" % i, "status": "verified"}
            for i in range(gc._MAX_HISTORY)
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    result = gc.discard_candidates(
        ["candidate_discard"],
        "test_cleanup",
        path=path,
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = [
        json.loads(line)
        for line in gc.archive_path(path).read_text(encoding="utf-8").splitlines()
    ]
    assert result["discarded"] == 1
    assert len(data["history"]) == gc._MAX_HISTORY
    assert data["history"][0]["id"] == "old_001"
    assert "secret-value" not in data["history"][-1]["method"]
    assert data["history"][-1]["method_sha256"]
    assert any(
        row["archive_reason"] == "history_capacity_archived"
        and row["candidate"]["id"] == "old_000"
        for row in rows
    )
    discarded = [row for row in rows if row["candidate"]["id"] == "candidate_discard"]
    assert discarded
    assert "secret-value" not in discarded[0]["candidate"]["method"]


def test_tool_only_trigger_is_rejected(tmp_path):
    path = tmp_path / "success_candidates.json"
    queued = gc.enqueue_success_candidate(**_valid_inputs(), path=path)
    gc.process_due_success_candidates(
        "继续",
        round_no=11,
        path=path,
        telemetry_recorder=lambda *a, **k: None,
    )
    gc.claim_pending_reflection_items(limit=2, path=path, round_no=11)
    strategy = _strategy()
    strategy["trigger_condition"] = "tool_name == 'Bash'"
    reflection = gc.record_success_reflection(
        queued["candidate_id"],
        reflector="攻七复盘",
        reason="提炼策略",
        strategy=strategy,
        path=path,
    )
    assert reflection == {"ok": False, "reason": "tool_only_trigger_rejected"}


def test_promotion_writes_w10_before_active_w02_without_staging(monkeypatch):
    class FakeEngine:
        def __init__(self):
            self.patterns = {}
            self.events = []

        def get_pattern_by_id(self, pattern_id):
            return self.patterns.get(pattern_id)

        def add_pattern(self, pattern):
            self.events.append("W02")
            self.patterns[pattern.id] = pattern
            return pattern.id

        def update_pattern(self, pattern_id, **kwargs):
            pattern = self.patterns[pattern_id]
            for key, value in kwargs.items():
                setattr(pattern, key, value)
            return True

    engine = FakeEngine()
    import evo.main as main_mod
    monkeypatch.setattr(main_mod, "_get_engine", lambda: engine)
    monkeypatch.setattr(
        gc,
        "_write_candidate_verification",
        lambda candidate, strategy, pattern_id: (
            engine.events.append("W10")
            or {
                "ok": True,
                "verification_id": "verification_11_" + candidate["id"][-8:],
                    "verdict": "true",
                    "reason": "all_independent_checks_passed",
                    "checks": [],
            }
        ),
    )

    ids = []
    for suffix in ("one", "two"):
        candidate = {
            **_valid_inputs(),
            "id": "candidate_" + suffix,
            "tool_ok": True,
            "created_round": 10,
            "verified_round": 11,
            "intent_consistency": 0.9,
            "feedback_check": {"negative": False},
            "status": "reflection_complete",
            "reflection_complete": True,
            "reflected_by": "攻七复盘",
            "reflection_reason": "提炼策略",
            "promotion_strategy": _strategy(suffix),
        }
        promoted = gc._promote_candidate(candidate)
        assert promoted["ok"] is True, promoted
        assert promoted["lifecycle_status"] == "active"
        assert promoted["pattern_id"].startswith("pattern_0_")
        assert promoted["verification_id"].startswith("verification_")
        ids.append(promoted["pattern_id"])

    assert ids[0] != ids[1]
    assert len(engine.patterns) == 2
    assert engine.events == ["W10", "W02", "W10", "W02"]
    assert all(p.lifecycle_status == "active" for p in engine.patterns.values())
    assert all(p.status == "active" and p.layer == "active"
               for p in engine.patterns.values())
    assert all(p.canonical_id == p.id for p in engine.patterns.values())
    assert all(
        p.trigger_condition != "tool_name == 'Bash'"
        for p in engine.patterns.values()
    )
