# -*- coding: utf-8 -*-
"""攻七成功候选队列（延迟一轮后验证）。

PostToolUse 只登记成功候选，不立即写 pattern。下一条用户消息进入
UserPromptSubmit 时，若候选已跨过至少一个轮次，再检查用户是否纠正、
计算意图一致性，满足真源三重判定后交给攻七质量门入库。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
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
        "method": method_text,
        "intent_summary": str(intent_summary or ""),
        "result_text": str(result_text or ""),
        "tool_ok": True,
        "user_negative": user_negative,
    }
    data["pending"].append(candidate)
    data["pending"] = data["pending"][-200:]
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
            candidate["status"] = "discarded"
            candidate["discard_reason"] = str(reason or "manual_cleanup")[:160]
            candidate["resolved_at"] = datetime.datetime.now().isoformat()
            moved.append(candidate)
        else:
            keep.append(candidate)
    data["pending"] = keep
    data["history"] = (data["history"] + moved)[-300:]
    _atomic_write(p, data)
    return {"ok": True, "discarded": len(moved), "pending": len(keep)}


def approve_success_candidate(
    candidate_id: str,
    *,
    approver: str,
    reason: str = "",
    path: Path | None = None,
) -> dict:
    """Approve one validated candidate for release-rule promotion."""
    candidate_id = str(candidate_id or "").strip()
    approver = str(approver or "").strip()
    if not candidate_id:
        return {"ok": False, "reason": "candidate_id_required"}
    if not approver:
        return {"ok": False, "reason": "approver_required"}
    p = path or state_path()
    data = _load(p)
    for candidate in data["pending"]:
        if candidate.get("id") != candidate_id:
            continue
        if candidate.get("status") != "validated_pending_approval":
            return {
                "ok": False,
                "reason": "candidate_not_validated",
                "status": candidate.get("status", ""),
            }
        candidate.update({
            "status": "release_approved",
            "release_approved": True,
            "approved_by": approver,
            "approved_at": datetime.datetime.now().isoformat(),
            "approval_reason": str(reason or "")[:200],
        })
        _atomic_write(p, data)
        return {
            "ok": True,
            "candidate_id": candidate_id,
            "approved_by": approver,
        }
    return {"ok": False, "reason": "candidate_not_found"}


def _promote_candidate(candidate: dict) -> dict:
    """经质量门写入可复用模式，并返回实际模式 ID。"""
    approved_by = str(candidate.get("approved_by") or "").strip()
    if candidate.get("release_approved") is not True or not approved_by:
        return {"ok": False, "reason": "release_approval_required"}
    from evo.main import auto_sandwich_trigger, _get_engine

    tool = str(candidate.get("tool_name") or "")
    task_type = "tool_" + tool.replace(".", "_")
    result = auto_sandwich_trigger(
        task_type,
        positive=[tool],
        negative=[],
        method=str(candidate.get("method") or ""),
    )
    engine = _get_engine()
    pid = f"pat_auto_{task_type}_1"
    pattern = engine.get_pattern_by_id(pid)
    if pattern is None:
        return {"ok": False, "reason": "quality_gate_or_empty_method", "result": result}
    engine.update_pattern(
        pid,
        lifecycle_status="active",
        intent_consistency=float(candidate.get("intent_consistency") or 0 or 0),
        success_context=str(candidate.get("intent_summary") or pattern.trigger_scenario),
        validated_round=int(candidate.get("verified_round") or 0),
    )
    return {"ok": True, "pattern_id": pid, "result": result}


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
        and c.get("status") in ("pending", "release_approved")
    ]
    due_ids = {str(c.get("id") or "") for c in due}
    not_due = [
        c for c in data["pending"]
        if str(c.get("id") or "") not in due_ids
    ]
    verified = []
    rejected = []
    pending_approval = []

    for candidate in due:
        if candidate.get("tool_ok") is not True:
            candidate["status"] = "rejected"
            candidate["reject_reason"] = "tool_result_not_successful"
            candidate["resolved_at"] = datetime.datetime.now().isoformat()
            rejected.append(candidate)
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
        if not ok:
            candidate["status"] = "rejected"
            candidate["resolved_at"] = datetime.datetime.now().isoformat()
            rejected.append(candidate)
            data["history"].append(candidate)
            continue
        approved_by = str(candidate.get("approved_by") or "").strip()
        if candidate.get("release_approved") is not True or not approved_by:
            candidate["status"] = "validated_pending_approval"
            candidate["requires_release_approval"] = True
            candidate["validation_complete"] = True
            candidate["validated_at"] = datetime.datetime.now().isoformat()
            pending_approval.append(candidate)
            not_due.append(candidate)
            continue
        try:
            promoted = _promote_candidate(candidate)
        except Exception as exc:
            promoted = {"ok": False, "reason": str(exc)[:180]}
        if promoted.get("ok"):
            candidate["status"] = "verified"
            candidate["pattern_id"] = promoted["pattern_id"]
            candidate["resolved_at"] = datetime.datetime.now().isoformat()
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
        else:
            candidate["status"] = "rejected"
            candidate["reject_reason"] = promoted.get("reason", "quality_gate")
            candidate["resolved_at"] = datetime.datetime.now().isoformat()
            rejected.append(candidate)
        data["history"].append(candidate)

    data["pending"] = not_due
    data["history"] = data["history"][-300:]
    data["updated_round"] = rnd
    _atomic_write(p, data)
    return {
        "ok": True,
        "round": rnd,
        "due_count": len(due),
        "verified_count": len(verified),
        "rejected_count": len(rejected),
        "pending_approval_count": len(pending_approval),
        "verified": verified,
        "rejected": rejected,
        "pending_approval": pending_approval,
    }
