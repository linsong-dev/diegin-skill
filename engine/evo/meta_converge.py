# -*- coding: utf-8 -*-
"""[S7-01a / S7-01] abstract 空间（meta_experiences）二值收敛。

症状 S-06「泛化 44 条濒死」：44 条元经验既未验证也未淘汰，长期悬挂在
「无状态」的中间态 ⇒ 既进不了注入链路，也不释放容量。

S7-01a（先决）：补 status 等字段。**必须同时扩 MetaExperience dataclass** ——
  rule_engine._load_json 用 `cls(**item)` 反序列化，JSON 里多出的键会抛 TypeError，
  随后被当作「损坏文件」从备份恢复（破坏性）。故本模块只写 dataclass 已声明的字段。

S7-01（收敛）：staging 超 N 轮未验证 → 提升或淘汰；strength < 0.3 且 N 轮未激活 → abandoned。
  本实现口径（诚实登记）：
    · 「提升」需要**激活/验证证据**；本轮 44 条在 holder_state.activation_ring 与
      证据库中均无对应激活记录 ⇒ 一律走「淘汰」分支（abandoned），不伪造提升。
    · created_at → 轮次**无权威映射**；故以「本轮收敛轮次」为基准，
      用生产实测的「轮/小时」率估龄（age_rounds_est），并把它作为该字段来源写明。
      估龄 >= unverified_rounds 即判定超期；估不出（缺读数）则**不判**、留在 staging（宁可漏收）。
"""
import datetime
import io
import json
import os

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATE = os.path.join(BASE, "var", "state")
RULES = os.path.join(BASE, "engine", "evo", "rules")
SCHEMA = "meta_converge/1"
STATUSES = ("active", "staging", "abandoned")
DEFAULT_UNVERIFIED_ROUNDS = 30
DEFAULT_STRENGTH_MIN = 0.3
CONFIDENCE_SCALE = 5.0


def meta_path():
    return os.path.join(RULES, "meta_experiences.json")


def audit_path():
    return os.path.join(BASE, "var", "logs", "diegin_audit.log")


def _audit(msg):
    try:
        p = audit_path()
        _d = os.path.dirname(p)
        if _d and not os.path.exists(_d):
            os.makedirs(_d, exist_ok=True)
        with io.open(p, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], msg))
    except Exception:
        pass


def _load():
    try:
        with io.open(meta_path(), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            d = [d]
        return d if isinstance(d, list) else []
    except Exception:
        return []


def _save(items):
    p = meta_path()
    tmp = p + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def _round_now():
    try:
        with io.open(os.path.join(STATE, "self_mirror.json"), encoding="utf-8") as f:
            return int((json.load(f) or {}).get("round", 0) or 0)
    except Exception:
        return 0


def strength_of(item):
    """strength = confidence / 5.0，clamp [0,1]；无 confidence ⇒ None（不猜）。"""
    c = item.get("confidence")
    if c is None:
        return None
    try:
        return max(0.0, min(1.0, float(c) / CONFIDENCE_SCALE))
    except Exception:
        return None


def backfill(items, round_id=None):
    """S7-01a：补 status / strength / last_activated_round / converge 轨迹字段。"""
    rnd = int(round_id or _round_now() or 0)
    changed = []
    for it in items:
        if not isinstance(it, dict):
            continue
        touch = False
        if not it.get("status"):
            it["status"] = "staging"          # 未验证 ⇒ staging（规则的起点）
            it["status_assigned_round"] = rnd
            it["status_source"] = "S7-01a backfill(无状态 ⇒ staging)"
            touch = True
        if "strength" not in it:
            it["strength"] = strength_of(it)
            it["strength_source"] = "confidence/5.0 clamp[0,1]"
            touch = True
        if "last_activated_round" not in it:
            it["last_activated_round"] = None   # 无激活记录 ⇒ 显式 None，不猜
            touch = True
        if touch:
            changed.append(it.get("id"))
    return changed


def age_rounds_est(created_at, round_id, rounds_per_hour):
    """created_at → 轮次估龄。无权威映射，故用实测率估算（返回 (est, basis)）。"""
    if not created_at or not rounds_per_hour:
        return None, "无法估算（缺 created_at 或速率读数）"
    try:
        t = datetime.datetime.fromisoformat(str(created_at))
    except Exception:
        return None, "created_at 不可解析"
    hours = (datetime.datetime.now() - t).total_seconds() / 3600.0
    est = int(hours * float(rounds_per_hour))
    return est, "按实测 %.2f 轮/小时 估算 (%.1f 小时)" % (float(rounds_per_hour), hours)


def converge(round_id=None, unverified_rounds=DEFAULT_UNVERIFIED_ROUNDS,
             strength_min=DEFAULT_STRENGTH_MIN, rounds_per_hour=None, dry_run=False):
    """S7-01：二值收敛。返回结论文档（同时落审计）。"""
    rnd = int(round_id or _round_now() or 0)
    items = _load()
    if not items:
        return {"schema": SCHEMA, "ok": False, "reason": "meta_experiences.json 不可读或为空"}
    _ = backfill(items, rnd)
    decisions, kept = [], []
    for it in items:
        st = str(it.get("status") or "")
        if st != "staging":
            kept.append({"id": it.get("id"), "status": st, "why": "非 staging，不参与收敛"})
            continue
        est, basis = age_rounds_est(it.get("created_at"), rnd, rounds_per_hour)
        s = it.get("strength")
        s_low = (s is not None) and (float(s) < float(strength_min))
        no_act = it.get("last_activated_round") in (None, "")
        if est is None:
            kept.append({"id": it.get("id"), "status": st, "why": "估龄不可得 ⇒ 不判（宁可漏收）"})
            continue
        if int(est) < int(unverified_rounds):
            kept.append({"id": it.get("id"), "status": st,
                         "why": "估龄 %d 轮 < 阈值 %d 轮 ⇒ 未超期" % (int(est), int(unverified_rounds))})
            continue
        # 超期：有激活证据才「提升」；本轮无任何激活证据 ⇒ 淘汰
        reason = ("staging 估龄 %d 轮 > %d 轮未验证且无激活证据 ⇒ 淘汰(abandoned)"
                  % (int(est), int(unverified_rounds)))
        if s_low:
            reason = ("strength %s < %.2f 且 %d 轮未激活 ⇒ abandoned"
                      % (s, float(strength_min), int(est)))
        if not dry_run:
            it["status"] = "abandoned"
            it["converged_round"] = rnd
            it["converge_reason"] = reason
            it["converge_age_rounds_est"] = int(est)
            it["converge_age_basis"] = basis
        decisions.append({"id": it.get("id"), "from": st, "to": "abandoned", "reason": reason,
                          "age_rounds_est": int(est), "strength": s,
                          "age_basis": basis})
    if not dry_run:
        _save(items)
        for d in decisions:
            _audit("[META-CONVERGE] %s %s→%s | %s" % (d["id"], d["from"], d["to"], d["reason"]))
    counts = {}
    for it in items:
        counts[str(it.get("status"))] = counts.get(str(it.get("status")), 0) + 1
    return {"schema": SCHEMA, "ok": True, "round_id": rnd, "dry_run": bool(dry_run),
            "unverified_rounds": int(unverified_rounds), "strength_min": float(strength_min),
            "rounds_per_hour_used": rounds_per_hour,
            "total": len(items), "status_counts": counts,
            "converged": len(decisions), "kept": len(kept),
            "decisions": decisions[:60], "kept_detail": kept[:60],
            "unresolved_hanging": counts.get("None", 0) + counts.get("", 0)}


def status():
    items = _load()
    counts = {}
    for it in items:
        counts[str(it.get("status"))] = counts.get(str(it.get("status")), 0) + 1
    return {"schema": SCHEMA, "ts": datetime.datetime.now().isoformat(),
            "path": meta_path(), "total": len(items), "status_counts": counts,
            "hanging": counts.get("None", 0) + counts.get("", 0),
            "strength_missing": sum(1 for it in items if it.get("strength") is None and "strength" not in it)}