# -*- coding: utf-8 -*-
"""engine/evo/pending_queue.py - 待确认队列（v1.3.1 S6-02/S6-03/S6-04/S6-05）。

Schema（沙漏 §3.10）：字段 pending_id, type, priority, payload, created_round, status
  类型  ：courage_confirm / zombie_confirm / restore_confirm / hearing_request
  优先级：critical / high / normal / low
  上限  ：pending.max_size（唯一真源 var/state/thresholds.json，默认 100）
  状态  ：pending / confirmed / rejected / expired

溢出仲裁（S6-03 · I-08）：按优先级从低到高丢弃**最旧**项；同优先级丢最旧
  审计事件 pending_overflow，字段 pending_id / dropped_priority / queue_length
  计数 pending_overflow_count 递增

用户回归批量确认顺序（S6-04）：zombie_confirm > restore_confirm > courage_confirm > hearing_request
  落点 pending.conflict_resolution

错误码（S6-05）：PENDING_QUEUE_OVERFLOW → 丢弃最旧低优先级项

落点：`var/state/pending_queue.json`（**新增件**，CREATE；既有 detect_pending.json 是
      工具退出码解析队列，语义不同，保留不动，作 legacy 对照）。
"""
from __future__ import annotations

import datetime
import hashlib
import importlib
import io
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_RT = os.path.dirname(os.path.dirname(_HERE))
_STATE = os.path.join(_RT, "var", "state")

# ── 类型与优先级（S6-02，唯一声明处）─────────────────────────
TYPES = ("courage_confirm", "zombie_confirm", "restore_confirm", "hearing_request")
PRIORITIES = ("critical", "high", "normal", "low")
STATUSES = ("pending", "confirmed", "rejected", "expired")

# 数值越大越重要（仲裁按升序丢弃 ⇒ 先丢 rank 最小者）
PRIORITY_RANK = {"critical": 3, "high": 2, "normal": 1, "low": 0}
DEFAULT_PRIORITY = "normal"

# S6-04：用户回归批量确认顺序（先确认者在前）
CONFIRM_ORDER = ("zombie_confirm", "restore_confirm", "courage_confirm", "hearing_request")

_SCHEMA = "pending_queue/1"


def _state_dir() -> str:
    return os.environ.get("DGEN_STATE_DIR") or _STATE


def queue_path() -> str:
    return os.path.join(_state_dir(), "pending_queue.json")


def legacy_path() -> str:
    """旧载体：工具退出码解析队列（非真 pending）。只读对照，不写。"""
    return os.path.join(_state_dir(), "detect_pending.json")


def _now_iso() -> str:
    return datetime.datetime.now().isoformat()


def _round_now() -> int:
    try:
        p = os.path.join(_state_dir(), "self_mirror.json")
        return int((json.load(io.open(p, encoding="utf-8-sig")) or {}).get("round") or 0)
    except Exception:
        return 0


def _cfg_int(key: str, default=None):
    """惰性取 thresholds.get_config_int（避免导入期的 sys.path 依赖）。"""
    try:
        if _HERE not in sys.path:
            sys.path.insert(0, _HERE)
        return importlib.import_module("thresholds").get_config_int(key, default)
    except Exception:
        return default


def max_size() -> int:
    """S6-01：上限唯一真源 = thresholds.json 的 pending.max_size（默认 100）。"""
    try:
        return int(_cfg_int("pending.max_size", 100))
    except Exception:
        return 100


def _empty() -> dict:
    return {"schema_version": _SCHEMA, "kind": "pending_queue", "created_round": _round_now(),
            "max_size": max_size(), "items": [], "pending_overflow_count": 0,
            "conflict_resolution": {"order": list(CONFIRM_ORDER),
                                    "note": "S6-04 用户回归批量确认顺序（先确认者在前）；"
                                            "本字段是**声明**，消费端按序取用。"},
            "updated_at": _now_iso()}


def load() -> dict:
    try:
        d = json.load(io.open(queue_path(), encoding="utf-8-sig"))
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            d.setdefault("schema_version", _SCHEMA)
            d.setdefault("kind", "pending_queue")
            d.setdefault("pending_overflow_count", 0)
            d.setdefault("conflict_resolution", {"order": list(CONFIRM_ORDER)})
            return d
    except Exception:
        pass
    return _empty()


def save(d: dict) -> bool:
    try:
        p = queue_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        d["updated_at"] = _now_iso()
        d["max_size"] = max_size()
        tmp = p + ".tmp"
        io.open(tmp, "w", encoding="utf-8").write(json.dumps(d, ensure_ascii=False, indent=1))
        os.replace(tmp, p)
        return True
    except Exception:
        return False

# ── Schema 归一（S6-02）─────────────────────────────────────
def normalize_item(raw: dict, created_round=None) -> dict:
    """按 §3.10 六字段归一；缺失/非法值补默认（不抛）。"""
    r = raw if isinstance(raw, dict) else {}
    typ = str(r.get("type") or "hearing_request")
    if typ not in TYPES:
        typ = "hearing_request"
    pri = str(r.get("priority") or DEFAULT_PRIORITY).lower()
    if pri not in PRIORITIES:
        pri = DEFAULT_PRIORITY
    st = str(r.get("status") or "pending")
    if st not in STATUSES:
        st = "pending"
    cr = r.get("created_round")
    try:
        cr = int(cr)
    except Exception:
        cr = int(created_round if created_round is not None else _round_now() or 0)
    pid = str(r.get("pending_id") or "")
    if not pid:
        _seed = "%s|%s|%s|%s" % (typ, pri, cr, _now_iso())
        pid = "pend_%s_%s" % (datetime.datetime.now().strftime("%Y%m%d%H%M%S"),
                              hashlib.sha1(_seed.encode("utf-8")).hexdigest()[:8])
    return {"pending_id": pid, "type": typ, "priority": pri,
            "payload": r.get("payload") if isinstance(r.get("payload"), dict) else {},
            "created_round": cr, "status": st,
            "created_at": r.get("created_at") or _now_iso()}


def _drop_index(items):
    """S6-03：选一个可丢弃项的下标 —— 优先级最低者中**最旧**的那个。

    并列（同优先级）比 created_round；再并列比入队次序（下标小者更旧）。
    """
    if not items:
        return None
    best = None
    for i, it in enumerate(items):
        rank = PRIORITY_RANK.get(str(it.get("priority") or DEFAULT_PRIORITY), 1)
        cr = int(it.get("created_round") or 0)
        key = (rank, cr, i)
        if best is None or key < best[0]:
            best = (key, i)
    return best[1]


def fallback_path() -> str:
    """溢出回退台账（审计通道不可用时）。"""
    return os.path.join(_state_dir(), "..", "logs", "pending_overflow_fallback.jsonl")


def _fallback(rec: dict) -> None:
    try:
        p = os.path.abspath(fallback_path())
        os.makedirs(os.path.dirname(p), exist_ok=True)
        rec = dict(rec)
        rec["ts"] = _now_iso()
        io.open(p, "a", encoding="utf-8").write(json.dumps(rec, ensure_ascii=False) + chr(10))
    except Exception:
        pass


def arbitrate(d: dict, round_id=None, limit=None):
    """S6-03 溢出仲裁：超出上限即按规则**真实丢弃**并留痕。

    limit 缺省取 max_size()（唯一真源 thresholds.json）。
    返回 {dropped:[...], queue_length, limit, overflow, error_code}
    """
    lim = int(limit or max_size())
    items = d.setdefault("items", [])
    dropped = []
    while len(items) > lim:
        i = _drop_index(items)
        if i is None:
            break
        it = items.pop(i)
        dropped.append(it)
        try:
            from evo.audit_v131 import write_audit
        except Exception:
            try:
                if _HERE not in sys.path:
                    sys.path.insert(0, _HERE)
                from audit_v131 import write_audit
            except Exception:
                write_audit = None
        _rid = int(round_id if round_id is not None else _round_now() or 0)
        _acked = False
        if write_audit is not None:
            try:
                _res = write_audit("pending_overflow", "engine", "pending",
                                   round_id=_rid, severity="warn",
                                   extra={"pending_id": it.get("pending_id"),
                                          "dropped_priority": it.get("priority"),
                                          "queue_length": len(items) + 1,
                                          "reason": "dropped type=%s created_round=%s"
                                                    % (it.get("type"), it.get("created_round")),
                                          "error_code": "PENDING_QUEUE_OVERFLOW"})
                _acked = bool(isinstance(_res, dict) and _res.get("ack"))
            except Exception:
                _acked = False
        if not _acked:
            # [S6 补丁] 留痕不可静默：审计通道不可用（如 event_seq 取号失败/审计落盘异常）时
            #   落本地回退台账，保证「丢了一条」永远有账可查。
            #   实证：隔离环境缺 shalou/memory.db 时 write_audit 返回 AUDIT_WRITE_FAILED，
            #   原实现直接 pass ⇒ 溢出无痕。
            _fallback({"event_type": "pending_overflow", "round_id": _rid,
                       "pending_id": it.get("pending_id"),
                       "dropped_priority": it.get("priority"),
                       "queue_length": len(items) + 1, "dropped_type": it.get("type"),
                       "error_code": "PENDING_QUEUE_OVERFLOW",
                       "reason": "audit_channel_unavailable"})
    if dropped:
        d["pending_overflow_count"] = int(d.get("pending_overflow_count", 0) or 0) + len(dropped)
    return {"dropped": dropped, "dropped_n": len(dropped), "queue_length": len(items),
            "limit": lim, "overflow": bool(dropped), "error_code": "PENDING_QUEUE_OVERFLOW"}


def enqueue(raw: dict, round_id=None, save_after=True) -> dict:
    """入队 + 立即仲裁（CREATE/APPEND 语义，不动既有件）。"""
    d = load()
    it = normalize_item(raw, created_round=round_id)
    d.setdefault("items", []).append(it)
    arb = arbitrate(d, round_id=round_id)
    if save_after:
        save(d)
    return {"item": it, "arbitration": arb, "queue_length": len(d.get("items", []))}


def items(status="pending", order="seq"):
    """列出条目。order='confirm'（S6-04 顺序）或 'seq'。"""
    d = load()
    out = [x for x in d.get("items", []) if isinstance(x, dict)
           and (status is None or str(x.get("status") or "pending") == status)]
    if order == "confirm":
        out = sort_confirm(out)
    return out


def sort_confirm(lst):
    """S6-04：用户回归批量确认顺序 —— zombie > restore > courage > hearing。

    同类型内：优先级高者先，再按 created_round 升序（先到先确认）。
    """
    seq = {t: i for i, t in enumerate(CONFIRM_ORDER)}
    return sorted(lst, key=lambda x: (seq.get(str(x.get("type") or ""), len(CONFIRM_ORDER)),
                                      -PRIORITY_RANK.get(str(x.get("priority") or DEFAULT_PRIORITY), 1),
                                      int(x.get("created_round") or 0),
                                      str(x.get("pending_id") or "")))


def confirm_order() -> dict:
    """S6-04 落点：pending.conflict_resolution。"""
    d = load()
    pend = sort_confirm([x for x in d.get("items", []) if isinstance(x, dict)
                         and str(x.get("status") or "pending") == "pending"])
    return {"order": list(CONFIRM_ORDER),
            "queue": [{"pending_id": x.get("pending_id"), "type": x.get("type"),
                       "priority": x.get("priority"),
                       "created_round": x.get("created_round")} for x in pend],
            "queue_length": len(pend),
            "conflict_resolution": d.get("conflict_resolution")}


def resolve(pending_id: str, status: str = "confirmed", round_id=None) -> dict:
    """确认/拒绝一条（状态机：pending → confirmed/rejected）。"""
    d = load()
    hit = None
    for x in d.get("items", []):
        if isinstance(x, dict) and str(x.get("pending_id")) == str(pending_id):
            x["status"] = status if status in STATUSES else "confirmed"
            x["resolved_at"] = _now_iso()
            x["resolved_round"] = int(round_id if round_id is not None else _round_now() or 0)
            hit = x
            break
    if hit is None:
        return {"ok": False, "error": "not_found", "pending_id": pending_id}
    save(d)
    return {"ok": True, "item": hit}


def bootstrap() -> dict:
    """[v1.3.1 S8-03] 载体落地：队列文件不存在时按声明 Schema 落一份空队列（CREATE，幂等）。

    此前 `pending_queue.json` 只在第一次 enqueue 时才生成 ⇒ 上限与来源在**空队列期不可观测**
    （外部闸门只能看到文件缺失）。落地后：max_size / source_of_max_size / schema_version 可外部核对。
    """
    created = False
    if not os.path.isfile(queue_path()):
        created = bool(save(_empty()))
    st = status()
    st["bootstrap_created"] = created
    return st


def status() -> dict:
    d = load()
    its = [x for x in d.get("items", []) if isinstance(x, dict)]
    by_status, by_type, by_pri = {}, {}, {}
    for x in its:
        by_status[str(x.get("status"))] = by_status.get(str(x.get("status")), 0) + 1
        by_type[str(x.get("type"))] = by_type.get(str(x.get("type")), 0) + 1
        by_pri[str(x.get("priority"))] = by_pri.get(str(x.get("priority")), 0) + 1
    return {"queue_path": queue_path(), "exists": os.path.isfile(queue_path()),
            "max_size": max_size(), "source_of_max_size": "thresholds.json: pending.max_size",
            "queue_length": len(its), "by_status": by_status, "by_type": by_type,
            "by_priority": by_pri,
            "pending_overflow_count": int(d.get("pending_overflow_count", 0) or 0),
            "schema_version": d.get("schema_version")}


if __name__ == "__main__":
    print(json.dumps(bootstrap(), ensure_ascii=False, indent=2))
