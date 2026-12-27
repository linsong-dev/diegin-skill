# -*- coding: utf-8 -*-
"""[v1.3.1 阶段3] 审计契约实现（S3-02 / S3-04 / S3-05 / S3-06 / S3-07）。

对应规格
--------
· Shalou §4.1 W13：审计幂等键 `(id)`，`id = audit_{event_seq}`（S3-02）。
· Shalou §4.4：审计字段契约（**22 字段** = 必填 6 + 可选 16，S3-04）+ 事件类型枚举 34 类（S3-05）。
· 补充 I-05：`event_seq` 全局单调分配，W01–W15 共用单行计数器（由 Shalou 核心层
  `next_event_seq()` / `bump_meta_counter()` 提供，事务内原子递增）（S3-01）。
· S3-06：`round_i` / `round_id` 写入前必须非零，否则拒绝并告警。
· S3-07：审计日志每行加前缀 `[round=<round_id> seq=<event_seq>] `，旧行不重写。

设计纪律
--------
· 只加不改：本模块是**新增写入口**，不改动既有写入者（钩子 / 引擎）的行为；
  待 S3b 人工批次把既有写入者切到 `write_audit()`，届时前缀覆盖率才能到 100%。
· 不预分配：WAL 重放路径不预分配 event_seq（I-05）；本模块只在真正落盘时取号。
· 失败不阻塞：审计写失败只返回 ack=false，不抛给调用方（§ 命名空间约定）。
"""
from __future__ import annotations

import io
import json
import os
import sys
import datetime
import uuid
from typing import Any, Dict, List, Optional

# ── 路径推导（<RT>\engine\evo\audit_v131.py）────────────────────────────────
_THIS = os.path.abspath(__file__)
_DECLARED_RT_FALLBACK = os.environ.get("DGEN_RT_ROOT") or os.path.join(
    os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"), "diegin")


_AUTHORITY_PROBE = os.path.join("var", "state", "self_mirror.json")


def resolve_rt() -> str:
    env = (os.environ.get("DGEN_ROOT") or "").strip()
    cand = [c for c in (env, os.path.dirname(os.path.dirname(os.path.dirname(_THIS))),
                        _DECLARED_RT_FALLBACK) if c]
    for c in cand:
        try:
            if os.path.isfile(os.path.join(c, _AUTHORITY_PROBE)):
                return c
        except Exception:
            continue
    for c in cand:
        try:
            if os.path.isdir(os.path.join(c, "var", "state")):
                return c
        except Exception:
            continue
    return cand[-1]


RT = resolve_rt()                                                      # …\.codex\diegin
CODEX_HOME = os.path.dirname(RT)                                        # …\.codex
SHALOU_ROOT = os.path.join(CODEX_HOME, "shalou")
LOG_DIR = os.path.join(RT, "var", "logs")
STATE_DIR = os.path.join(RT, "var", "state")
EVENTS_PATH = os.path.join(LOG_DIR, "dgen_events.jsonl")
AUDIT_PATH = os.path.join(LOG_DIR, "diegin_audit.log")
ROUND_MAP_PATH = os.path.join(STATE_DIR, "round_namespace_map.json")

# ── S3-05 事件类型枚举（34 类，Shalou §4.4）────────────────────────────────
EVENT_TYPES: List[str] = [
    "rule_created", "rule_adjusted", "rule_oscillation_locked", "rule_rehabilitated",
    "pattern_created", "abstract_promoted", "goal_snapshot", "task_restored",
    "task_sealed", "signal_generated", "signal_consumed", "hearing_triggered",
    "hearing_rollback", "explore_started", "explore_ended", "zombie_recovery",
    "audit_readonly", "audit_readonly_exit", "schema_migration", "restore_drift",
    "nested_overflow", "flip", "pending_enqueued", "pending_confirmed",
    "pending_rejected", "pending_expired", "pending_overflow", "entropy_alert",
    "mode_dwell_exceeded", "mode_dwell_soft_timeout", "config_changed", "config_validation_failed",
    "config_dependency_conflict", "cold_start_ended", "fatal_error_recorded",
]
# 本仓既有写法（S1 起已在用）的兼容别名：映射到 §4.4 等价类，不新增枚举。
EVENT_TYPE_ALIASES: Dict[str, str] = {
    "strike_window_reset": "config_changed",   # strikes_db 窗口持久化重置
    "strike_recorded": "config_changed",
    "rule_removed": "rule_rehabilitated",
    "interception_hit": "rule_adjusted",
}
LEGACY_EVENT_TYPES: List[str] = sorted(EVENT_TYPE_ALIASES)

SEVERITIES = ["info", "warn", "error", "critical"]
ACTORS = ["user", "system", "governor", "manual"]

# ── S3-04 审计字段契约（Shalou §4.4）──────────────────────────────────────
REQUIRED_FIELDS = ["round_id", "event_seq", "event_type", "source", "target", "user_visible"]
OPTIONAL_FIELDS = [
    "task_id", "goal_id", "rule_id", "pattern_id", "pending_id", "dropped_priority",
    "queue_length", "confidence_delta", "reason", "timestamp", "severity", "error_code",
    "tags", "actor", "old_value", "new_value",
]
AUDIT_FIELDS: List[str] = REQUIRED_FIELDS + OPTIONAL_FIELDS   # 22 字段（§4.4）
PENDING_OVERFLOW_FIELDS = ["pending_id", "dropped_priority", "queue_length"]

# ── 轮次命名空间（S3-03）────────────────────────────────────────────────
MAIN_NAMESPACE = "main"


def _now_iso() -> str:
    return datetime.datetime.now().isoformat()


def _read_json(path: str, default: Any = None) -> Any:
    try:
        with io.open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def load_round_map() -> Dict[str, Any]:
    """读取 var/state/round_namespace_map.json；缺失时回落内置默认（不写盘）。"""
    m = _read_json(ROUND_MAP_PATH)
    if isinstance(m, dict) and m.get("namespaces"):
        return m
    return {"schema_version": "1.0", "kind": "round_namespace_map",
            "main_namespace": MAIN_NAMESPACE,
            "namespaces": {"main": {"round": _raw_main_round(), "authoritative": True}},
            "_source": "fallback_builtin"}


def _raw_main_round() -> int:
    d = _read_json(os.path.join(STATE_DIR, "self_mirror.json"), {}) or {}
    try:
        return int(d.get("round") or 0)
    except Exception:
        return 0


def main_round() -> int:
    """主命名空间当前轮次（唯一权威：self_mirror.json 的 round）。"""
    return _raw_main_round()


def resolve_round_id(round_id: Any = None) -> int:
    """把任意命名空间的轮次折算到主命名空间；主库缺失时原样返回。

    折算口径：主 = self_mirror.round；各旧命名空间取其**登记偏移**（map 文件里记 start/
    offset），旧值 + offset。偏移未知则不做折算（返回原值）并标记为未登记。
    """
    if round_id in (None, "", 0):
        return main_round()
    try:
        rid = int(round_id)
    except Exception:
        return main_round()
    m = load_round_map()
    ns = (m.get("namespaces") or {})
    for name, ent in ns.items():
        if not isinstance(ent, dict):
            continue
        try:
            if int(ent.get("round") or -1) == rid or int(ent.get("last_value") or -1) == rid:
                off = ent.get("offset_to_main")
                if off is None:
                    return rid
                return rid + int(off)
        except Exception:
            continue
    return rid


def assert_main_namespace(round_id: Any) -> Dict[str, Any]:
    """S3-03 守卫：新写入必须落在主命名空间。

    判定：给定轮次与**任一非主命名空间**的当前值相等 ⇒ 拒绝（那是旧命名空间的号）。
    主命名空间轮次在 `main_round()` 附近 ±5 轮内视为合法（允许同轮多次写入）。
    """
    try:
        rid = int(round_id)
    except Exception:
        return {"ok": False, "reason": "round_id 非整数", "round_id": round_id}
    m = load_round_map()
    ns = (m.get("namespaces") or {})
    for name, ent in ns.items():
        if name == MAIN_NAMESPACE or not isinstance(ent, dict):
            continue
        for key in ("round", "last_value"):
            try:
                if ent.get(key) is not None and int(ent[key]) == rid:
                    return {"ok": False, "reason": "非主命名空间轮次 (%s)" % name,
                            "round_id": rid, "namespace": name}
            except Exception:
                continue
    mr = main_round()
    if mr and abs(rid - mr) > 5:
        return {"ok": False, "reason": "与主命名空间(%d)相差 >5 轮" % mr, "round_id": rid}
    return {"ok": True, "round_id": rid, "main_round": mr}


# ── S3-06 round_i 守卫 ──────────────────────────────────────────────────
def guard_round_i(round_i: Any, where: str = "") -> Dict[str, Any]:
    """写入前必须非零，否则拒绝并告警（写审计告警，不改调用方状态）。"""
    try:
        v = int(round_i)
    except Exception:
        v = 0
    if v == 0:
        try:
            warn_round_i_zero(where)
        except Exception:
            pass
        return {"ok": False, "reason": "round_i 为 0/缺失：拒绝写入并告警", "round_i": round_i}
    return {"ok": True, "round_i": v}


_warned_round_i_zero: List[str] = []


def warn_round_i_zero(where: str = "") -> str:
    """round_i=0 告警（写 var/state 告警文件 + 审计；同源同轮只留痕一次）。"""
    tag = "%s@%s" % (where, main_round())
    path = os.path.join(STATE_DIR, "round_i_zero_warnings.json")
    d = _read_json(path, {}) or {}
    items = d.get("items") if isinstance(d.get("items"), list) else []
    items.append({"ts": _now_iso(), "where": where, "round": main_round()})
    d = {"schema_version": "1.0", "kind": "round_i_zero_warnings",
         "contract": "Shalou §4.4 / v1.3.1 S3-06",
         "rule": "round_i 写入前必须非零，否则拒绝并告警",
         "count": len(items), "items": items[-50:], "updated_at": _now_iso()}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with io.open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps(d, ensure_ascii=False, indent=2))
    except Exception:
        pass
    return tag


# ── S3-01 取号（Shalou 核心层）──────────────────────────────────────────
def next_event_seq(key: str = "event_seq") -> int:
    """从 Shalou 核心层原子取一个全局事件序号（I-05）。失败抛异常，由调用方降级。"""
    if SHALOU_ROOT not in sys.path:
        sys.path.insert(0, os.path.join(SHALOU_ROOT, "engine"))
    from shalou.core import bump_meta_counter   # 局部导入：避免引擎冷启动硬依赖
    return bump_meta_counter(SHALOU_ROOT, key=key)


def peek_event_seq(key: str = "event_seq") -> int:
    if SHALOU_ROOT not in sys.path:
        sys.path.insert(0, os.path.join(SHALOU_ROOT, "engine"))
    from shalou.core import peek_meta_counter
    return peek_meta_counter(SHALOU_ROOT, key=key)


# ── S3-07 前缀 ─────────────────────────────────────────────────────────
def audit_prefix(round_id: int, event_seq: Optional[int]) -> str:
    seq = "?" if event_seq is None else str(event_seq)
    return "[round=%s seq=%s] " % (round_id, seq)


def format_audit_line(round_id: int, event_seq: Optional[int], message: str) -> str:
    return audit_prefix(round_id, event_seq) + str(message)


_HAS_PREFIX = None


def has_prefix(line: str) -> bool:
    """判定审计行是否带 S3-07 前缀。

    注意：审计行以**时间戳**开头（既有格式 `YYYY-MM-DD HH:MM:SS.mmm <正文>`），
    故不能在行首找 `[round=`；前缀出现在时间戳之后（前 80 字符窗口内）。
    """
    head = line[:80]
    return ("[round=" in head) and (" seq=" in head)


# ── W13 幂等键 ─────────────────────────────────────────────────────────
def audit_id(event_seq: int) -> str:
    """W13：`id = audit_{event_seq}`（幂等键即 id）。"""
    return "audit_%d" % int(event_seq)


def event_id_exists(eid: str, tail: int = 4000) -> bool:
    """在事件流尾部窗口内查重（W13：按 id 幂等）。"""
    try:
        with io.open(EVENTS_PATH, encoding="utf-8-sig", errors="replace") as f:
            lines = f.readlines()[-tail:]
    except Exception:
        return False
    needle = '"id": "%s"' % eid
    needle2 = '"id":"%s"' % eid
    for ln in lines:
        if needle in ln or needle2 in ln:
            return True
    return False


# ── 主写入口 ───────────────────────────────────────────────────────────
def build_event(event_type: str, source: str, target: str,
                round_id: Any = None, event_seq: Optional[int] = None,
                user_visible: bool = True, severity: str = "info",
                extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """构造一条符合 §4.4 的审计事件（不落盘）。"""
    if event_type in EVENT_TYPE_ALIASES:
        event_type = EVENT_TYPE_ALIASES[event_type]
    if event_type not in EVENT_TYPES:
        raise ValueError("unknown event_type: %s (见 Shalou §4.4 34 类)" % event_type)
    if severity not in SEVERITIES:
        severity = "info"
    rid = resolve_round_id(round_id)
    ev: Dict[str, Any] = {k: None for k in OPTIONAL_FIELDS}
    ev.update({"round_id": rid, "event_seq": event_seq, "event_type": event_type,
               "source": source, "target": target, "user_visible": bool(user_visible),
               "severity": severity, "timestamp": _now_iso()})
    if extra:
        for k, v in extra.items():
            if k in AUDIT_FIELDS or k in ("detail", "id"):
                ev[k] = v
    if event_seq is not None:
        ev["id"] = audit_id(event_seq)
    return ev


def _replay_core():
    shalou_engine = os.path.join(SHALOU_ROOT, "engine")
    if shalou_engine not in sys.path:
        sys.path.insert(0, shalou_engine)
    from shalou import core
    return core


def _replay_lookup(client_request_id: str):
    try:
        core = _replay_core()
        replay_key = core.replay_dedup_key(client_request_id=client_request_id)
        return replay_key, core.replay_dedup_get(SHALOU_ROOT, replay_key)
    except Exception:
        return "", None


def _store_replay_ack(
    client_request_id: str,
    round_id: Any,
    audit_id_value: str,
    event_seq: int,
    ack: Dict[str, Any],
):
    core = _replay_core()
    return core.replay_dedup_put(
        SHALOU_ROOT,
        core.replay_dedup_key(client_request_id=client_request_id),
        workflow_id="W13",
        client_request_id=client_request_id,
        object_id=audit_id_value,
        round_id=round_id,
        audit_id=audit_id_value,
        event_seq=event_seq,
        ack=ack,
        space="audit",
    )


def _wal_degrade_w13(payload: Dict[str, Any], round_id: Any, error: Any):
    try:
        engine_root = os.path.join(RT, "engine")
        if engine_root not in sys.path:
            sys.path.insert(0, engine_root)
        from local_wal import append
        append(
            "w13_audit",
            payload,
            round_id=round_id,
            error_code="AUDIT_WRITE_FAILED",
        )
    except Exception:
        pass


def write_audit(event_type: str, source: str, target: str,
                round_id: Any = None, user_visible: bool = True, severity: str = "info",
                actor: str = "governor", extra: Optional[Dict[str, Any]] = None,
                audit_log_message: Optional[str] = None,
                client_request_id: Optional[str] = None,
                wal_fallback: bool = True,
                _replay_event_seq: Optional[int] = None) -> Dict[str, Any]:
    """W13 主写入口。

    返回 `{ack, id, round_id, event_seq}` 或 `{ack: False, error_code}`（不抛异常）。
    落盘两处：
      · var/logs/dgen_events.jsonl —— 结构化事件（§4.4 全字段）
      · var/logs/diegin_audit.log  —— 人类可读行，**带前缀**（S3-07，只写新行，不重写旧行）
    """
    request_id = str(client_request_id or ("w13_%s" % uuid.uuid4().hex))
    replay_key, replay_hit = _replay_lookup(request_id)
    if replay_hit:
        original = dict(replay_hit.get("ack") or {})
        original.setdefault("ack", True)
        original["deduped"] = True
        return original

    payload_for_wal = {
        "_base": RT,
        "client_request_id": request_id,
        "event_type": event_type,
        "source": source,
        "target": target,
        "round_id": round_id,
        "user_visible": bool(user_visible),
        "severity": severity,
        "actor": actor,
        "extra": extra if isinstance(extra, dict) else {},
        "audit_log_message": audit_log_message or "",
    }
    try:
        ev = build_event(event_type, source, target, round_id=round_id,
                         user_visible=user_visible, severity=severity, extra=extra)
        if actor in ACTORS:
            ev["actor"] = actor
        # S3-03 守卫：非主命名空间拒绝
        gate = assert_main_namespace(ev["round_id"])
        if not gate.get("ok"):
            return {"ack": False, "error_code": "NON_MAIN_NAMESPACE", "detail": gate}
        # S3-01 取号（原子） + S3-02 幂等键
        seq = (
            int(_replay_event_seq)
            if _replay_event_seq is not None
            else next_event_seq()
        )
        ev["event_seq"] = seq
        ev["id"] = audit_id(seq)
        if event_id_exists(ev["id"]):
            ack = {
                "ack": True,
                "id": ev["id"],
                "round_id": ev["round_id"],
                "event_seq": seq,
                "deduped": True,
            }
        else:
            os.makedirs(LOG_DIR, exist_ok=True)
            with io.open(EVENTS_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
            msg = audit_log_message or (
                "[AUDIT:%s] source=%s target=%s"
                % (ev["event_type"], source, target)
            )
            with io.open(AUDIT_PATH, "a", encoding="utf-8") as f:
                f.write(
                    datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                    + " "
                    + format_audit_line(ev["round_id"], seq, msg)
                    + "\n"
                )
            ack = {
                "ack": True,
                "id": ev["id"],
                "round_id": ev["round_id"],
                "event_seq": seq,
            }
        _store_replay_ack(
            request_id,
            ev["round_id"],
            ev["id"],
            seq,
            ack,
        )
        return ack
    except Exception as e:      # 审计失败不阻塞当前轮
        payload_for_wal.update(
            {
                "event_seq": (
                    int(_replay_event_seq)
                    if _replay_event_seq is not None
                    else None
                ),
                "error": str(e)[:300],
            }
        )
        if wal_fallback:
            _wal_degrade_w13(payload_for_wal, round_id, e)
        return {"ack": False, "error_code": "AUDIT_WRITE_FAILED", "detail": str(e)}


def retry_audit(payload: Dict[str, Any]):
    """Replay one W13 payload without recursively enqueueing another WAL row."""
    if not isinstance(payload, dict):
        return False, "invalid_payload"
    result = write_audit(
        str(payload.get("event_type") or ""),
        str(payload.get("source") or "wal_replay"),
        str(payload.get("target") or "audit"),
        round_id=payload.get("round_id"),
        user_visible=bool(payload.get("user_visible", True)),
        severity=str(payload.get("severity") or "info"),
        actor=str(payload.get("actor") or "governor"),
        extra=(
            payload.get("extra")
            if isinstance(payload.get("extra"), dict)
            else {}
        ),
        audit_log_message=str(payload.get("audit_log_message") or "") or None,
        client_request_id=str(payload.get("client_request_id") or ""),
        wal_fallback=False,
        _replay_event_seq=payload.get("event_seq"),
    )
    if result.get("ack"):
        return True, "w13_audit:%s" % (result.get("id") or result.get("event_seq"))
    return False, str(result.get("error_code") or "audit_write_failed")


def backfill_event_seq(limit: int = 0) -> Dict[str, Any]:
    """把 `event_seq_state = pending_S3` 的既有事件补上全局序号（S3-01 生效后一次性）。"""
    if not os.path.exists(EVENTS_PATH):
        return {"ack": True, "rewritten": 0, "note": "events file absent"}
    with io.open(EVENTS_PATH, encoding="utf-8-sig", errors="replace") as f:
        lines = [ln for ln in f.read().splitlines() if ln.strip()]
    out, fixed = [], 0
    for ln in lines:
        try:
            d = json.loads(ln)
        except Exception:
            out.append(ln); continue
        if d.get("event_seq_state") == "pending_S3" or d.get("event_seq") is None:
            seq = next_event_seq()
            d["event_seq"] = seq
            d["id"] = audit_id(seq)
            d.pop("event_seq_state", None)
            fixed += 1
            if limit and fixed >= limit:
                pass
        out.append(json.dumps(d, ensure_ascii=False))
    tmp = EVENTS_PATH + ".s3tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, EVENTS_PATH)
    return {"ack": True, "rewritten": fixed, "total": len(out)}
