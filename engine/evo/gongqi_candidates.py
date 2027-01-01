# -*- coding: utf-8 -*-
"""攻七成功候选队列（延迟一轮后验证）。

PostToolUse 只登记真实用户任务中的低风险成功候选，不立即写 pattern。
下一条用户消息进入 UserPromptSubmit 时，若候选已跨过至少一个轮次，再检查
用户是否纠正并计算意图一致性。候选先等待攻七复盘提炼声明式策略；随后按
真源顺序写 W10 verification，再通过 W02 写 active pattern。pattern 不设
staging；需要跨场景泛化时另走 abstract 的 W03 staging 流程。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sys
from pathlib import Path


_NEGATIVE_MARKERS = (
    "不对", "错了", "不是这样", "还是不行", "没有成功", "并没有成功",
    "重做", "回滚", "有问题", "你刚才弄错", "你理解错", "不适用",
)
_READONLY_HINT_RE = re.compile(
    r"(?i)(?:^\s*\$[^=]+=|^\s*(?:get-|test-path|select-|format-|measure-|sort-)|"
    r"\b(?:rg|git\s+status|python(?:\.exe)?\s+-c)\b)"
)
_MUTATION_HINT_RE = re.compile(
    r"(?i)(?:apply_patch|set-content|writeall(?:text|bytes|lines)|new-item|"
    r"remove-item|move-item|copy-item|git\s+(?:commit|push)|--apply)"
)

_MAX_PENDING = 200
_MAX_HISTORY = 300
_MAX_METHOD_CHARS = 2000
_MAX_INTENT_CHARS = 500
_MAX_RESULT_CHARS = 800
_REFLECTION_INJECT_LIMIT = 2
_REFLECTION_MAX_INJECTIONS = 3
_REFLECTION_MAX_PENDING = 3
_REFLECTION_COOLDOWN_ROUNDS = 2

_INTERNAL_INTENT_PREFIXES = (
    "## memory writing agent:",
    "automation:",
    "[dgen]",
)
_CONTEXT_FREE_ACKS = {
    "继续", "执行", "推进", "进行修正", "同意建议",
    "按照建议执行", "好的", "可以", "确认", "是的",
}
_CONTEXT_DEPENDENT_RE = re.compile(
    r"(上述|前述|前面|刚才|按照建议|按建议|无误后|继续推进|推进修正)"
)

_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|token|api[_-]?key|secret|authorization)"
    r"(\s*[:=]\s*)(['\"]?)[^\s,;}\]\n]+"
)
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]+")
_URL_AUTH_RE = re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@")

_RISK_PATTERNS = {
    "credential_or_login": re.compile(
        r"(?i)(password|passwd|api[_-]?key|bearer|authorization|credential|"
        r"cookie|secret|login_field|login|passwordField)"
    ),
    "money_or_live": re.compile(
        r"(?i)(live_candidate|真实订单|实盘|下单|撤单|券商|order_|"
        r"broker|资金划转|real_order)"
    ),
    "destructive_operation": re.compile(
        r"(?i)(remove-item|\brm\s+-|permanent|永久删除|删除数据|drop\s+table)"
    ),
    "external_publish": re.compile(
        r"(?i)(git\s+push|gh\s+release|github\.com/.+/(?:releases|publish)|"
        r"公开发布|下架)"
    ),
    "schedule_or_service": re.compile(
        r"(?i)(schtasks|register-scheduledtask|\bcron\b|计划任务|服务守护|"
        r"startup|启动项)"
    ),
}

_TOOL_ONLY_TRIGGER_RE = re.compile(
    r"^\s*tool_name\s*==\s*['\"][^'\"]+['\"]\s*$",
    re.IGNORECASE,
)


def archive_path(path: Path | None = None) -> Path:
    """候选处置的追加式归档；不参与容量截断。"""
    p = path or state_path()
    return p.with_name("success_candidates_archive.jsonl")


def _normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip())


def _sanitize_text(text: str, limit: int) -> str:
    """移除常见凭据形态并限制原文长度，保留可复核的方法骨架。"""
    value = str(text or "")
    value = _URL_AUTH_RE.sub(r"\1<redacted>@", value)
    value = _BEARER_RE.sub(r"\1 <redacted>", value)
    value = _SECRET_ASSIGN_RE.sub(
        lambda m: m.group(1) + m.group(2) + "<redacted>",
        value,
    )
    return value[:limit]


def _internal_intent_reason(intent_summary: str) -> str:
    intent = _normalize_space(intent_summary)
    if not intent:
        return "empty_intent"
    low = intent.lower()
    if low.startswith(_INTERNAL_INTENT_PREFIXES):
        if low.startswith("## memory writing agent:"):
            return "internal_memory_writer"
        if low.startswith("automation:"):
            return "routine_automation"
        return "system_wrapper"
    compact = re.sub(r"[\s。.!！?？]+", "", intent)
    if compact in _CONTEXT_FREE_ACKS:
        return "context_free_acknowledgement"
    if len(compact) < 60 and _CONTEXT_DEPENDENT_RE.search(compact):
        return "context_dependent_intent"
    if len(compact) < 2:
        return "intent_too_short"
    return ""


def _risk_flags(intent_summary: str, method: str) -> list[str]:
    haystack = "%s\n%s" % (intent_summary or "", method or "")
    return sorted(name for name, rx in _RISK_PATTERNS.items() if rx.search(haystack))


def _sanitize_candidate_record(record: dict) -> dict:
    safe_record = dict(record)
    raw_method = str(safe_record.get("method") or "")
    if raw_method:
        if not safe_record.get("method_sha256"):
            safe_record["method_sha256"] = hashlib.sha256(
                raw_method.encode("utf-8")
            ).hexdigest()
        if safe_record.get("method_original_length") is None:
            safe_record["method_original_length"] = len(raw_method)
        safe_record["method"] = _sanitize_text(
            raw_method, _MAX_METHOD_CHARS
        ).strip()
    safe_record["intent_summary"] = _sanitize_text(
        str(safe_record.get("intent_summary") or ""),
        _MAX_INTENT_CHARS,
    ).strip()
    safe_record["result_text"] = _sanitize_text(
        str(safe_record.get("result_text") or ""),
        _MAX_RESULT_CHARS,
    ).strip()
    return safe_record


def _append_archive(
    records: list[dict],
    reason: str,
    path: Path | None = None,
) -> None:
    """把处置记录追加到不截断的 JSONL；写失败时禁止静默丢弃调用方数据。"""
    if not records:
        return
    p = archive_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8", newline="\n") as f:
        for record in records:
            safe_record = _sanitize_candidate_record(
                record if isinstance(record, dict) else {"value": record}
            )
            row = {
                "archived_at": datetime.datetime.now().isoformat(),
                "archive_reason": str(reason or "unspecified")[:160],
                "candidate": safe_record,
            }
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _make_history_capacity(
    data: dict,
    incoming: int,
    path: Path | None = None,
) -> None:
    """历史容量不足时先把最旧记录追加归档，禁止截断即丢失。"""
    history = data.setdefault("history", [])
    excess = max(0, len(history) + max(0, int(incoming)) - _MAX_HISTORY)
    if not excess:
        return
    evicted = history[:excess]
    _append_archive(evicted, "history_capacity_archived", path)
    data["history"] = history[excess:]


def _stall_candidate(
    data: dict,
    candidate: dict,
    reason: str,
    path: Path | None = None,
    round_no: int | None = None,
) -> dict:
    """将有界重试耗尽的候选移入停滞档案；不冒充验证为 false。"""
    candidate["status"] = "stalled_unverified"
    candidate["stall_reason"] = str(reason or "reflection_budget_exhausted")[:160]
    if round_no is not None:
        candidate["resolved_round"] = int(round_no)
    candidate["resolved_at"] = datetime.datetime.now().isoformat()
    _append_archive([candidate], "reflection_stalled:" + candidate["stall_reason"], path)
    _make_history_capacity(data, 1, path)
    data["history"].append(candidate)
    return candidate


def _promotion_block_reasons(candidate: dict) -> list[str]:
    reasons = []
    internal = _internal_intent_reason(str(candidate.get("intent_summary") or ""))
    if internal:
        reasons.append(internal)
    risks = _risk_flags(
        str(candidate.get("intent_summary") or ""),
        str(candidate.get("method") or ""),
    )
    if risks:
        reasons.append("high_risk:" + ",".join(risks))
    if candidate.get("tool_ok") is not True:
        reasons.append("tool_result_not_successful")
    feedback = candidate.get("feedback_check") or {}
    if isinstance(feedback, dict) and feedback.get("negative") is True:
        reasons.append("user_negative_feedback")
    if len(str(candidate.get("method") or "").strip()) < 8:
        reasons.append("method_missing_or_too_short")
    return reasons


def _strategy_payload(raw: dict) -> tuple[dict | None, str]:
    """攻七复盘须提供声明式策略；禁止把整段命令或工具名当作可复用经验。"""
    if not isinstance(raw, dict):
        return None, "promotion_strategy_required"
    strategy_key = _normalize_space(raw.get("strategy_key"))[:240]
    pattern_name = _normalize_space(raw.get("pattern_name"))[:120]
    trigger_scenario = _normalize_space(raw.get("trigger_scenario"))[:300]
    decision_logic = _sanitize_text(raw.get("decision_logic"), 1200).strip()
    trigger_condition = _sanitize_text(raw.get("trigger_condition"), 500).strip()
    micro_template = _sanitize_text(raw.get("micro_template"), 240).strip()
    if len(strategy_key) < 8:
        return None, "strategy_key_too_short"
    if len(trigger_scenario) < 8:
        return None, "trigger_scenario_too_short"
    if len(decision_logic) < 12:
        return None, "decision_logic_too_short"
    if trigger_condition and _TOOL_ONLY_TRIGGER_RE.match(trigger_condition):
        return None, "tool_only_trigger_rejected"

    def _string_list(value) -> list[str]:
        if not isinstance(value, list):
            return []
        return [
            _sanitize_text(x, 300).strip()
            for x in value[:12]
            if _sanitize_text(x, 300).strip()
        ]

    return {
        "strategy_key": strategy_key,
        "pattern_name": pattern_name or strategy_key[:80],
        "trigger_scenario": trigger_scenario,
        "decision_logic": decision_logic,
        "trigger_condition": trigger_condition,
        "micro_template": micro_template or decision_logic[:80],
        "preconditions": _string_list(raw.get("preconditions")),
        "boundary_conditions": _string_list(raw.get("boundary_conditions")),
    }, ""


def _strategy_pattern_id(strategy_key: str) -> str:
    normalized = _normalize_space(strategy_key).lower()
    digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:12]
    return "pattern_0_" + digest


def _root() -> Path:
    return Path(__file__).resolve().parents[2]


def state_path() -> Path:
    return _root() / "var" / "state" / "success_candidates.json"


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _load(path: Path | None = None) -> dict:
    p = path or state_path()
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("schema", 1)
            data.setdefault("pending", [])
            data.setdefault("history", [])
            return data
    except Exception:
        pass
    return {"schema": 1, "updated_round": 0, "pending": [], "history": []}


def current_round() -> int:
    """读取真源规定的唯一轮次：var/state/self_mirror.json::round。"""
    p = _root() / "var" / "state" / "self_mirror.json"
    try:
        with open(p, "r", encoding="utf-8") as f:
            return int((json.load(f) or {}).get("round") or 0)
    except Exception:
        return 0


def detect_negative_feedback(prompt: str) -> dict:
    """识别对上一轮结果的明确纠正；普通问题中的“失败”不算用户否决。"""
    text = str(prompt or "").strip()
    hits = [word for word in _NEGATIVE_MARKERS if word in text]
    return {"negative": bool(hits), "matched": hits}


def enqueue_success_candidate(
    *,
    tool_name: str,
    method: str,
    intent_summary: str = "",
    result_text: str = "",
    user_negative: bool | None = None,
    tool_ok: bool = True,
    round_no: int | None = None,
    path: Path | None = None,
) -> dict:
    """登记一个 PostToolUse 成功候选；同轮同做法幂等。"""
    p = path or state_path()
    method_text = str(method or "").strip()
    if tool_ok is not True:
        return {
            "action": "skipped_tool_failure",
            "reason": "tool_result_not_successful",
        }
    if not method_text:
        return {"action": "skipped_nonreusable", "reason": "empty_method"}
    if str(tool_name or "").startswith("mcp__"):
        return {"action": "skipped_nonreusable", "reason": "mcp_tool_has_no_reusable_shell_action"}
    if _READONLY_HINT_RE.search(method_text) and not _MUTATION_HINT_RE.search(method_text):
        return {"action": "skipped_nonreusable", "reason": "readonly_operation"}
    internal_reason = _internal_intent_reason(intent_summary)
    if internal_reason:
        return {"action": "skipped_nonreusable", "reason": internal_reason}
    risk_flags = _risk_flags(intent_summary, method_text)
    if risk_flags:
        return {
            "action": "skipped_high_risk",
            "reason": "candidate_requires_governed_capability_review",
            "risk_flags": risk_flags,
        }
    data = _load(p)
    rnd = current_round() if round_no is None else int(round_no)
    signature = "\x1f".join((
        str(tool_name or ""), str(method or ""), str(intent_summary or ""), str(rnd),
    ))
    cid = "candidate_" + hashlib.sha1(signature.encode("utf-8")).hexdigest()[:16]
    for item in data["pending"]:
        if item.get("id") == cid:
            return {"action": "duplicate", "candidate_id": cid}
    candidate = {
        "id": cid,
        "status": "pending",
        "created_at": datetime.datetime.now().isoformat(),
        "created_round": rnd,
        "tool_name": str(tool_name or ""),
        "method": _sanitize_text(method_text, _MAX_METHOD_CHARS).strip(),
        "method_sha256": hashlib.sha256(method_text.encode("utf-8")).hexdigest(),
        "method_original_length": len(method_text),
        "intent_summary": _sanitize_text(
            str(intent_summary or ""), _MAX_INTENT_CHARS
        ).strip(),
        "result_text": _sanitize_text(
            str(result_text or ""), _MAX_RESULT_CHARS
        ).strip(),
        "tool_ok": True,
        "user_negative": user_negative,
        "risk_flags": [],
    }
    data["pending"].append(candidate)
    overflow = data["pending"][:-_MAX_PENDING] if len(data["pending"]) > _MAX_PENDING else []
    if overflow:
        _append_archive(overflow, "queue_capacity_archived", p)
        data["pending"] = data["pending"][-_MAX_PENDING:]
    data["updated_round"] = rnd
    _atomic_write(p, data)
    return {"action": "queued", "candidate_id": cid, "created_round": rnd}


def discard_candidates(candidate_ids, reason: str, path: Path | None = None) -> dict:
    """把人工判定为噪声的候选移入 history；不物理删除。"""
    ids = {str(x) for x in (candidate_ids or []) if x}
    p = path or state_path()
    data = _load(p)
    keep, moved = [], []
    for candidate in data["pending"]:
        if candidate.get("id") in ids:
            safe_candidate = _sanitize_candidate_record(candidate)
            safe_candidate["status"] = "discarded"
            safe_candidate["discard_reason"] = str(reason or "manual_cleanup")[:160]
            safe_candidate["resolved_at"] = datetime.datetime.now().isoformat()
            safe_candidate["resolved_round"] = current_round()
            moved.append(safe_candidate)
        else:
            keep.append(candidate)
    data["pending"] = keep
    if moved:
        _append_archive(moved, "discarded:" + str(reason or "manual_cleanup"), p)
        _make_history_capacity(data, len(moved), p)
        data["history"].extend(moved)
    _atomic_write(p, data)
    return {"ok": True, "discarded": len(moved), "pending": len(keep)}


def record_success_reflection(
    candidate_id: str,
    *,
    reflector: str = "攻七复盘",
    reason: str = "",
    strategy: dict | None = None,
    path: Path | None = None,
) -> dict:
    """记录攻七对已验证候选的策略提炼；这不是外部能力权限审批。"""
    candidate_id = str(candidate_id or "").strip()
    reflector = str(reflector or "").strip()
    if not candidate_id:
        return {"ok": False, "reason": "candidate_id_required"}
    if not reflector:
        return {"ok": False, "reason": "reflector_required"}
    p = path or state_path()
    data = _load(p)
    for candidate in data["pending"]:
        if candidate.get("id") != candidate_id:
            continue
        if candidate.get("status") not in (
            "validated_pending_reflection",
            "validated_pending_approval",
        ):
            return {
                "ok": False,
                "reason": "candidate_not_validated",
                "status": candidate.get("status", ""),
            }
        if int(candidate.get("injection_count") or 0) < 1:
            return {
                "ok": False,
                "reason": "candidate_not_injected_for_reflection",
            }
        blocks = _promotion_block_reasons(candidate)
        candidate["promotion_eligible"] = not blocks
        candidate["promotion_block_reasons"] = blocks
        if blocks:
            return {
                "ok": False,
                "reason": "candidate_not_promotion_eligible",
                "block_reasons": blocks,
            }
        strategy_data, strategy_error = _strategy_payload(strategy or {})
        if strategy_error:
            return {
                "ok": False,
                "reason": strategy_error,
            }
        candidate.update({
            "status": "reflection_complete",
            "reflection_complete": True,
            "reflected_by": reflector,
            "reflected_at": datetime.datetime.now().isoformat(),
            "reflection_reason": str(reason or "")[:200],
            "reflection_submission_count": int(
                candidate.get("reflection_submission_count") or 0
            ) + 1,
            "last_submitted_round": current_round(),
            "verification_pending": False,
            "promotion_strategy": strategy_data,
        })
        _atomic_write(p, data)
        return {
            "ok": True,
            "candidate_id": candidate_id,
            "reflected_by": reflector,
            "strategy_pattern_id": _strategy_pattern_id(
                strategy_data["strategy_key"]
            ),
        }
    return {"ok": False, "reason": "candidate_not_found"}


def approve_success_candidate(
    candidate_id: str,
    *,
    approver: str = "攻七复盘",
    reason: str = "",
    strategy: dict | None = None,
    path: Path | None = None,
) -> dict:
    """兼容旧调用：仅登记认知提炼，不构成外部能力或部署审批。"""
    return record_success_reflection(
        candidate_id,
        reflector=approver,
        reason=reason,
        strategy=strategy,
        path=path,
    )


def _write_candidate_verification(
    candidate: dict,
    strategy_data: dict,
    pattern_id: str,
) -> dict:
    """先由独立验证器裁决，再固化 W10；本函数不信任复盘者声明。"""
    try:
        from evo.abstract_chain import verification_id
        from evo.gongqi_verifier import verify_strategy
        from shalou.diegin_integration import memory_write_verification
    except ImportError:
        from abstract_chain import verification_id
        from gongqi_verifier import verify_strategy
        from shalou.diegin_integration import memory_write_verification

    verification_result = verify_strategy(candidate, strategy_data)
    verdict = verification_result["verdict"]
    created_round = int(
        candidate.get("verified_round")
        or candidate.get("created_round")
        or 0
    )
    evidence = [{
        "kind": "success_candidate",
        "candidate_id": str(candidate.get("id") or ""),
        "tool_name": str(candidate.get("tool_name") or ""),
        "tool_ok": candidate.get("tool_ok") is True,
        "intent_consistency": float(candidate.get("intent_consistency") or 0),
        "method_sha256": str(candidate.get("method_sha256") or ""),
        "validation_reasons": list(candidate.get("validation_reasons") or []),
        "strategy_key": str(strategy_data.get("strategy_key") or ""),
        "verification_result": verification_result,
    }]
    verification = {
        "id": verification_id(created_round, pattern_id, verdict, evidence),
        "source": "去伪存真",
        "target": pattern_id,
        "verdict": verdict,
        "evidence": evidence,
        "derivation_chain_length": 1,
        "support_score": None,
        "created_round": str(created_round),
        "expire_round": None,
        "reset_count": 0,
        "status": "pending" if verdict == "pending" else "resolved",
        "metadata": {
            "schema_version": "1.0",
            "writer": "W10",
            "evaluator": verification_result["verifier"],
            "verification_reason": verification_result["reason"],
        },
    }
    ack = memory_write_verification(verification)
    return {
        "ok": bool(ack.get("ok")),
        "verification_id": verification["id"],
        "verdict": verdict,
        "reason": verification_result["reason"],
        "checks": verification_result["checks"],
        "ack": ack,
    }


def _promote_candidate(candidate: dict) -> dict:
    """按攻七真源先写 W10，再通过 W02 写 active pattern。"""
    reflected_by = str(
        candidate.get("reflected_by")
        or candidate.get("approved_by")
        or ""
    ).strip()
    reflected = (
        candidate.get("reflection_complete") is True
        or candidate.get("release_approved") is True
    )
    if not reflected or not reflected_by:
        return {"ok": False, "reason": "reflection_required"}
    blocks = _promotion_block_reasons(candidate)
    if blocks:
        return {
            "ok": False,
            "reason": "candidate_not_promotion_eligible",
            "block_reasons": blocks,
        }
    strategy_data, strategy_error = _strategy_payload(
        candidate.get("promotion_strategy") or {}
    )
    if strategy_error:
        return {"ok": False, "reason": strategy_error}

    try:
        from evo.main import _get_engine
        from evo.rule_engine import SuccessPattern
    except ImportError:
        from main import _get_engine
        from rule_engine import SuccessPattern

    engine = _get_engine()
    pid = _strategy_pattern_id(strategy_data["strategy_key"])
    verification = _write_candidate_verification(
        candidate, strategy_data, pid
    )
    if not verification.get("ok"):
        return {
            "ok": False,
            "reason": "verification_write_failed",
            "verification_ack": verification.get("ack"),
        }
    verification_id = verification["verification_id"]
    verdict = verification.get("verdict")
    if verdict != "true":
        return {
            "ok": False,
            "reason": (
                "verification_pending"
                if verdict == "pending"
                else "verification_failed"
            ),
            "verification_id": verification_id,
            "verdict": verdict,
            "verification_reason": verification.get("reason", ""),
            "checks": verification.get("checks", []),
        }
    pattern = engine.get_pattern_by_id(pid)
    if pattern is not None:
        if pattern.lifecycle_status == "archived":
            return {"ok": False, "reason": "strategy_pattern_archived"}
        engine.update_pattern(
            pid,
            verified_use_count=int(
                getattr(pattern, "verified_use_count", 0) or 0
            ) + 1,
            confidence=min(
                5.0,
                float(getattr(pattern, "confidence", 0) or 0) + 0.3,
            ),
            intent_consistency=float(candidate.get("intent_consistency") or 0),
            validated_round=int(candidate.get("verified_round") or 0),
        )
        return {
            "ok": True,
            "pattern_id": pid,
            "lifecycle_status": pattern.lifecycle_status,
            "verification_id": verification_id,
            "verdict": "true",
            "created": False,
        }

    new_pattern = SuccessPattern(
        id=pid,
        canonical_id=pid,
        pattern_name=strategy_data["pattern_name"],
        trigger_scenario=strategy_data["trigger_scenario"],
        decision_logic=strategy_data["decision_logic"],
        micro_template=strategy_data["micro_template"],
        trigger_condition=strategy_data["trigger_condition"],
        preconditions=strategy_data["preconditions"],
        boundary_conditions=strategy_data["boundary_conditions"],
        logic_score=4.0,
        outcome_score=3.5,
        confidence=3.8,
        source="攻七",
        legacy_source="gongqi_success_candidate",
        lifecycle_status="active",
        created_at=datetime.datetime.now().isoformat(),
        triggered_count=1,
        success_context=strategy_data["trigger_scenario"],
        reusable_condition=strategy_data["trigger_condition"],
        validation_status="verified",
        status="active",
        layer="active",
        created_round=int(candidate.get("created_round") or 0),
        updated_round=int(candidate.get("verified_round") or 0),
        validated_round=int(candidate.get("verified_round") or 0),
        intent_consistency=float(candidate.get("intent_consistency") or 0),
        promoted_from=str(candidate.get("id") or ""),
        promoted_at=datetime.datetime.now().isoformat(),
    )
    actual_id = engine.add_pattern(new_pattern)
    return {
        "ok": bool(actual_id),
        "pattern_id": actual_id or pid,
        "lifecycle_status": "active",
        "verification_id": verification_id,
        "verdict": "true",
        "created": True,
    }


def process_due_success_candidates(
    prompt: str,
    *,
    round_no: int | None = None,
    path: Path | None = None,
    telemetry_recorder=None,
) -> dict:
    """处理已跨过一轮的候选；未到期候选保持不变。"""
    from evo.verdict_anchor import intent_consistency_score, judge_success

    p = path or state_path()
    data = _load(p)
    rnd = current_round() if round_no is None else int(round_no)
    feedback = detect_negative_feedback(prompt)
    due = [
        c for c in data["pending"]
        if int(c.get("created_round") or 0) < rnd
        and c.get("status") in (
            "pending",
            "reflection_complete",
            "release_approved",
        )
    ]
    due_ids = {str(c.get("id") or "") for c in due}
    not_due = [
        c for c in data["pending"]
        if str(c.get("id") or "") not in due_ids
    ]
    verified = []
    rejected = []
    pending_reflection = []
    stalled = []

    for candidate in due:
        candidate.update(_sanitize_candidate_record(candidate))
        if candidate.get("tool_ok") is not True:
            candidate["status"] = "rejected"
            candidate["reject_reason"] = "tool_result_not_successful"
            candidate["resolved_at"] = datetime.datetime.now().isoformat()
            candidate["resolved_round"] = rnd
            rejected.append(candidate)
            _append_archive([candidate], "validation_rejected", p)
            _make_history_capacity(data, 1, p)
            data["history"].append(candidate)
            continue
        consistency = intent_consistency_score(
            candidate.get("intent_summary", ""),
            candidate.get("result_text", ""),
        )
        candidate["intent_consistency"] = consistency
        candidate["verified_round"] = rnd
        candidate["feedback_check"] = feedback
        user_not_negative = (
            not bool(candidate["user_negative"])
            if candidate.get("user_negative") is not None
            else not feedback["negative"]
        )
        ok, reasons = judge_success(True, user_not_negative, consistency)
        candidate["validation_reasons"] = reasons
        candidate["risk_flags"] = _risk_flags(
            str(candidate.get("intent_summary") or ""),
            str(candidate.get("method") or ""),
        )
        candidate["promotion_block_reasons"] = _promotion_block_reasons(candidate)
        candidate["promotion_eligible"] = not candidate["promotion_block_reasons"]
        if not ok:
            candidate["status"] = "rejected"
            candidate["resolved_at"] = datetime.datetime.now().isoformat()
            candidate["resolved_round"] = rnd
            rejected.append(candidate)
            _append_archive([candidate], "validation_rejected", p)
            _make_history_capacity(data, 1, p)
            data["history"].append(candidate)
            continue
        reflected_by = str(
            candidate.get("reflected_by")
            or candidate.get("approved_by")
            or ""
        ).strip()
        reflected = (
            candidate.get("reflection_complete") is True
            or candidate.get("release_approved") is True
        )
        if (
            not reflected
            or not reflected_by
            or not candidate.get("promotion_strategy")
        ):
            candidate["status"] = "validated_pending_reflection"
            candidate["requires_reflection"] = True
            candidate["validation_complete"] = True
            candidate["validated_at"] = datetime.datetime.now().isoformat()
            pending_reflection.append(candidate)
            not_due.append(candidate)
            continue
        try:
            promoted = _promote_candidate(candidate)
        except Exception as exc:
            promoted = {"ok": False, "reason": str(exc)[:180]}
        if promoted.get("verification_id"):
            candidate["verification_id"] = promoted["verification_id"]
            candidate["verification_attempt_count"] = int(
                candidate.get("verification_attempt_count") or 0
            ) + 1
            candidate["last_verification_round"] = rnd
        if promoted.get("verification_reason"):
            candidate["verification_reason"] = promoted["verification_reason"]
        if promoted.get("verdict"):
            candidate["verification_verdict"] = promoted["verdict"]
        if promoted.get("ok"):
            candidate["status"] = "verified"
            candidate["pattern_id"] = promoted["pattern_id"]
            candidate["verification_id"] = promoted.get("verification_id", "")
            candidate["resolved_at"] = datetime.datetime.now().isoformat()
            candidate["resolved_round"] = rnd
            verified.append(candidate)
            try:
                _record = telemetry_recorder
                if _record is None:
                    from evo.gongqi_telemetry import record_event as _record
                _record(
                    "verified_use",
                    [promoted["pattern_id"]],
                    round_no=rnd,
                    source="success_candidate",
                    metadata={"candidate_id": candidate["id"]},
                )
            except Exception:
                pass
        elif promoted.get("reason") == "verification_write_failed":
            candidate["status"] = "reflection_complete"
            candidate["verification_retry_reason"] = promoted.get("reason")
            pending_reflection.append(candidate)
            not_due.append(candidate)
            continue
        elif promoted.get("reason") == "verification_pending":
            candidate["status"] = "validated_pending_reflection"
            candidate["requires_reflection"] = True
            candidate["verification_pending"] = True
            candidate["verification_pending_count"] = int(
                candidate.get("verification_pending_count") or 0
            ) + 1
            if candidate["verification_pending_count"] >= _REFLECTION_MAX_PENDING:
                stalled.append(_stall_candidate(
                    data,
                    candidate,
                    "verification_pending_limit",
                    p,
                    rnd,
                ))
                continue
            pending_reflection.append(candidate)
            not_due.append(candidate)
            continue
        else:
            candidate["status"] = "rejected"
            candidate["reject_reason"] = promoted.get("reason", "quality_gate")
            candidate["resolved_at"] = datetime.datetime.now().isoformat()
            candidate["resolved_round"] = rnd
            rejected.append(candidate)
        _append_archive([candidate], "promotion_" + candidate["status"], p)
        _make_history_capacity(data, 1, p)
        data["history"].append(candidate)

    data["pending"] = not_due
    data["updated_round"] = rnd
    _atomic_write(p, data)
    return {
        "ok": True,
        "round": rnd,
        "due_count": len(due),
        "verified_count": len(verified),
        "rejected_count": len(rejected),
        "stalled_count": len(stalled),
        "pending_reflection_count": len(pending_reflection),
        "pending_approval_count": len(pending_reflection),
        "verified": verified,
        "rejected": rejected,
        "stalled": stalled,
        "pending_reflection": pending_reflection,
        "pending_approval": pending_reflection,
    }


def triage_candidates(path: Path | None = None) -> dict:
    """只读分诊：区分内部噪声、高风险、证据不足与可进入攻七复盘的候选。"""
    data = _load(path)
    items = []
    counts = {
        "quarantine_internal": 0,
        "quarantine_sensitive": 0,
        "needs_evidence": 0,
        "ready_for_reflection": 0,
    }
    for candidate in data.get("pending", []):
        if not isinstance(candidate, dict):
            continue
        internal = _internal_intent_reason(
            str(candidate.get("intent_summary") or "")
        )
        risks = _risk_flags(
            str(candidate.get("intent_summary") or ""),
            str(candidate.get("method") or ""),
        )
        try:
            consistency = float(candidate.get("intent_consistency") or 0)
        except Exception:
            consistency = 0.0
        blocks = _promotion_block_reasons(candidate)
        if internal:
            disposition = "quarantine_internal"
        elif risks:
            disposition = "quarantine_sensitive"
        elif blocks:
            disposition = "needs_evidence"
        else:
            disposition = "ready_for_reflection"
        counts[disposition] += 1
        items.append({
            "id": str(candidate.get("id") or ""),
            "disposition": disposition,
            "reasons": blocks or [internal] if (blocks or internal) else [],
            "risk_flags": risks,
            "intent_consistency": consistency,
            "tool_name": str(candidate.get("tool_name") or ""),
            "intent_preview": _normalize_space(
                str(candidate.get("intent_summary") or "")
            )[:160],
        })
    return {
        "ok": True,
        "count": len(items),
        "counts": counts,
        "items": items,
    }


def _reflection_view(candidate: dict) -> dict:
    return {
        "id": str(candidate.get("id") or ""),
        "tool_name": str(candidate.get("tool_name") or ""),
        "intent": _normalize_space(
            str(candidate.get("intent_summary") or "")
        )[:180],
        "method_summary": _normalize_space(
            str(candidate.get("method") or "")
        )[:320],
        "result_summary": _normalize_space(
            str(candidate.get("result_text") or "")
        )[:220],
        "intent_consistency": float(
            candidate.get("intent_consistency") or 0
        ),
        "verification_pending": bool(
            candidate.get("verification_pending")
        ),
        "verification_reason": str(
            candidate.get("verification_reason") or ""
        )[:180],
        "created_round": int(candidate.get("created_round") or 0),
        "injection_count": int(candidate.get("injection_count") or 0),
        "verification_pending_count": int(
            candidate.get("verification_pending_count") or 0
        ),
    }


def _reflection_sort_key(candidate: dict) -> tuple:
    last_injected = candidate.get("last_injected_round")
    last_injected = int(last_injected) if last_injected is not None else -1
    return (
        int(candidate.get("injection_count") or 0),
        last_injected,
        int(candidate.get("created_round") or 0),
        str(candidate.get("id") or ""),
    )


def _select_reflection_candidates(
    data: dict,
    *,
    round_no: int,
    limit: int,
) -> list[dict]:
    effective_limit = max(1, min(_REFLECTION_INJECT_LIMIT, int(limit or 1)))
    eligible = []
    for candidate in data.get("pending", []):
        if not isinstance(candidate, dict):
            continue
        if candidate.get("status") != "validated_pending_reflection":
            continue
        injections = int(candidate.get("injection_count") or 0)
        pending_count = int(candidate.get("verification_pending_count") or 0)
        if (
            injections >= _REFLECTION_MAX_INJECTIONS
            or pending_count >= _REFLECTION_MAX_PENDING
        ):
            continue
        last_injected = candidate.get("last_injected_round")
        if last_injected is not None:
            delta = int(round_no) - int(last_injected)
            if 0 <= delta < _REFLECTION_COOLDOWN_ROUNDS:
                continue
        eligible.append(candidate)

    fresh = [
        c for c in eligible
        if int(c.get("injection_count") or 0) == 0
        and int(c.get("verification_pending_count") or 0) == 0
    ]
    fresh_ids = {str(c.get("id") or "") for c in fresh}
    retry = [
        c for c in eligible
        if str(c.get("id") or "") not in fresh_ids
    ]
    fresh.sort(key=_reflection_sort_key)
    retry.sort(key=_reflection_sort_key)
    selected = []
    if effective_limit >= 2 and fresh and retry:
        selected.extend((fresh.pop(0), retry.pop(0)))
    pool = fresh + retry
    pool.sort(key=_reflection_sort_key)
    for candidate in pool:
        if len(selected) >= effective_limit:
            break
        selected.append(candidate)
    return selected[:effective_limit]


def pending_reflection_items(
    limit: int = _REFLECTION_INJECT_LIMIT,
    path: Path | None = None,
    round_no: int | None = None,
) -> list[dict]:
    """只读预览本轮有资格进入攻七复盘的候选。"""
    data = _load(path)
    rnd = current_round() if round_no is None else int(round_no)
    rows = _select_reflection_candidates(
        data,
        round_no=rnd,
        limit=limit,
    )
    return [_reflection_view(candidate) for candidate in rows]


def claim_pending_reflection_items(
    limit: int = _REFLECTION_INJECT_LIMIT,
    path: Path | None = None,
    round_no: int | None = None,
) -> list[dict]:
    """选择本轮复盘候选并记录真实注入次数、轮次与冷却。"""
    p = path or state_path()
    data = _load(p)
    rnd = current_round() if round_no is None else int(round_no)
    changed = False
    keep = []
    for candidate in data.get("pending", []):
        if not isinstance(candidate, dict):
            keep.append(candidate)
            continue
        if (
            candidate.get("status") == "validated_pending_reflection"
            and (
                int(candidate.get("injection_count") or 0) >= _REFLECTION_MAX_INJECTIONS
                or int(candidate.get("verification_pending_count") or 0)
                >= _REFLECTION_MAX_PENDING
            )
        ):
            reason = (
                "injection_limit"
                if int(candidate.get("injection_count") or 0)
                >= _REFLECTION_MAX_INJECTIONS
                else "verification_pending_limit"
            )
            _stall_candidate(data, candidate, reason, p, rnd)
            changed = True
            continue
        keep.append(candidate)
    data["pending"] = keep
    selected = _select_reflection_candidates(
        data,
        round_no=rnd,
        limit=limit,
    )
    for candidate in selected:
        candidate["injection_count"] = int(
            candidate.get("injection_count") or 0
        ) + 1
        candidate["last_injected_round"] = rnd
        changed = True
    if changed:
        _atomic_write(p, data)
    return [_reflection_view(candidate) for candidate in selected]


def sanitize_candidate_store(path: Path | None = None) -> dict:
    """对现有 pending/history 做一次性脱敏与限长；记录哈希保留可追溯性。"""
    data = _load(path)
    changed = 0
    total = 0
    for section in ("pending", "history"):
        rows = data.get(section) or []
        for index, candidate in enumerate(rows):
            if not isinstance(candidate, dict):
                continue
            total += 1
            safe = _sanitize_candidate_record(candidate)
            if safe != candidate:
                rows[index] = safe
                changed += 1
        data[section] = rows
    if changed:
        _atomic_write(path or state_path(), data)
    return {"ok": True, "checked": total, "changed": changed}


def reflection_metrics(path: Path | None = None) -> dict:
    """只读聚合候选观测值；不设阈值、不自动调整调度。"""
    p = path or state_path()
    data = _load(p)
    records = {}
    for section in ("pending", "history"):
        for index, record in enumerate(data.get(section) or []):
            if not isinstance(record, dict):
                continue
            key = str(record.get("id") or "%s_%d" % (section, index))
            records[key] = dict(record)
    archive = archive_path(p)
    if archive.is_file():
        with open(archive, "r", encoding="utf-8") as f:
            for index, line in enumerate(f):
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                record = row.get("candidate") if isinstance(row, dict) else None
                if not isinstance(record, dict):
                    continue
                key = str(record.get("id") or "archive_%d" % index)
                records.setdefault(key, dict(record))

    def histogram(field: str) -> dict:
        values = [
            max(0, int(record.get(field) or 0))
            for record in records.values()
        ]
        return {
            str(bucket): (
                sum(1 for value in values if value >= 3)
                if bucket == "3+"
                else sum(1 for value in values if value == int(bucket))
            )
            for bucket in ("0", "1", "2", "3+")
        }

    pending_records = [
        record for record in records.values()
        if record.get("status") in (
            "pending",
            "validated_pending_reflection",
            "reflection_complete",
        )
    ]
    terminal_records = [
        record for record in records.values()
        if record.get("status") in (
            "verified", "rejected", "discarded", "stalled_unverified",
        )
    ]
    injected = [
        record for record in records.values()
        if int(record.get("injection_count") or 0) > 0
    ]
    submitted = [
        record for record in records.values()
        if int(record.get("reflection_submission_count") or 0) > 0
    ]
    verdicts = {
        verdict: sum(
            1 for record in records.values()
            if str(record.get("verification_verdict") or "") == verdict
        )
        for verdict in ("true", "false", "pending")
    }
    verification_denominator = sum(verdicts.values())
    stalled = [
        record for record in terminal_records
        if record.get("status") == "stalled_unverified"
    ]
    exit_rounds = []
    for record in terminal_records:
        try:
            created = int(record.get("created_round") or 0)
            resolved = int(record.get("resolved_round") or 0)
        except Exception:
            continue
        if created > 0 and resolved >= created:
            exit_rounds.append(resolved - created)
    return {
        "ok": True,
        "pending_total": len(pending_records),
        "pending_status_counts": {
            status: sum(
                1 for record in pending_records
                if record.get("status") == status
            )
            for status in (
                "pending",
                "validated_pending_reflection",
                "reflection_complete",
            )
        },
        "terminal_total": len(terminal_records),
        "injected_total": len(injected),
        "submitted_total": len(submitted),
        "injection_to_submission_rate": (
            round(len(submitted) / len(injected), 4) if injected else None
        ),
        "injection_count_histogram": histogram("injection_count"),
        "verification_pending_count_histogram": histogram(
            "verification_pending_count"
        ),
        "verification_verdict_counts": verdicts,
        "verification_pass_rate": (
            round(verdicts["true"] / verification_denominator, 4)
            if verification_denominator else None
        ),
        "stalled_total": len(stalled),
        "stalled_ratio": (
            round(len(stalled) / len(terminal_records), 4)
            if terminal_records else None
        ),
        "stalled_reason_counts": {
            reason: sum(
                1 for record in stalled
                if str(record.get("stall_reason") or "") == reason
            )
            for reason in sorted({
                str(record.get("stall_reason") or "")
                for record in stalled
                if str(record.get("stall_reason") or "")
            })
        },
        "stalled_without_submission": sum(
            1 for record in stalled
            if int(record.get("reflection_submission_count") or 0) == 0
        ),
        "stalled_pending_at_limit": sum(
            1 for record in stalled
            if int(record.get("verification_pending_count") or 0)
            >= _REFLECTION_MAX_PENDING
        ),
        "exit_round_count": len(exit_rounds),
        "exit_round_avg": (
            round(sum(exit_rounds) / len(exit_rounds), 2)
            if exit_rounds else None
        ),
        "exit_round_min": min(exit_rounds) if exit_rounds else None,
        "exit_round_max": max(exit_rounds) if exit_rounds else None,
    }


def _main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="攻七成功候选分诊与受约束复盘入口")
    parser.add_argument("action", choices=("triage", "pending", "metrics", "reflect"))
    parser.add_argument("--path", default="")
    parser.add_argument("--candidate-id", default="")
    parser.add_argument("--reflector", default="攻七复盘")
    parser.add_argument("--reason", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    path = Path(args.path) if args.path else None
    if args.action == "triage":
        result = triage_candidates(path)
    elif args.action == "pending":
        items = pending_reflection_items(path=path)
        result = {
            "ok": True,
            "count": len(items),
            "items": items,
        }
    elif args.action == "metrics":
        result = reflection_metrics(path=path)
    else:
        if not args.candidate_id:
            print(json.dumps({
                "ok": False,
                "reason": "candidate_id_required",
            }, ensure_ascii=False))
            return 2
        try:
            strategy = json.load(sys.stdin)
        except Exception as exc:
            print(json.dumps({
                "ok": False,
                "reason": "strategy_json_invalid",
                "detail": str(exc)[:120],
            }, ensure_ascii=False))
            return 2
        result = record_success_reflection(
            args.candidate_id,
            reflector=args.reflector,
            reason=args.reason,
            strategy=strategy,
            path=path,
        )
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("ok") else 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if args.action == "triage":
            print(json.dumps({
                "count": result["count"],
                "counts": result["counts"],
            }, ensure_ascii=False))
        else:
            print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
