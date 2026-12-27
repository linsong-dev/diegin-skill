# -*- coding: utf-8 -*-
"""[S7-03 / I-02] 探索代价·收益 同源计权 Schema。

v1.3.1 第十章：探索（举一反三/泛化/探险）必须有代价与收益的**同源**读数，
否则「探索」会变成只花代价、不结账的黑箱。

Schema（每轮一条）：
  round_id, cost_breakdown{strike_penalty, resource_penalty, pending_penalty,
  side_pressure_penalty}, benefit_breakdown{new_rules, new_patterns,
  goal_progress_delta}, cost_total, benefit_total, net, verdict

公式（同源计权；权重不得合并）：
  cost_total    = 0.4*strike_penalty + 0.3*resource_penalty
                + 0.2*pending_penalty + 0.1*side_pressure_penalty
  benefit_total = 0.4*min(1,new_rules/3) + 0.3*min(1,new_patterns/3)
                + 0.3*goal_progress_delta
  resource_penalty(0.3) 与 side_pressure_penalty(0.1) **分别记录**，不得合并。
clamp：cost_total / benefit_total 均 [0,1]。
触发：连续 3 次 cost_total > benefit_total ⇒ explore_cooldown。

诚实口径：任何一项读不到 ⇒ 记 None 并把 verdict 标为 insufficient_readings，
**不猜、不默认 0**（默认 0 会凭空造出「探索很划算」的假绿）。
"""
import datetime
import io
import json
import os

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATE = os.path.join(BASE, "var", "state")
SCHEMA = "explore_cost_history/1"
W_STRIKE, W_RESOURCE, W_PENDING, W_SIDE = 0.4, 0.3, 0.2, 0.1
B_RULES, B_PATTERNS, B_GOAL = 0.4, 0.3, 0.3
COOLDOWN_STREAK = 3


def history_path():
    return os.path.join(STATE, "explore_cost_history.jsonl")


def cooldown_path():
    return os.path.join(STATE, "explore_cooldown.json")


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


def _clamp01(x):
    try:
        return max(0.0, min(1.0, float(x)))
    except Exception:
        return None


def _round_now():
    try:
        with io.open(os.path.join(STATE, "self_mirror.json"), encoding="utf-8") as f:
            return int((json.load(f) or {}).get("round", 0) or 0)
    except Exception:
        return 0


def cost_total(breakdown):
    """四项分别计权，**不得合并**；任一项为 None ⇒ 返回 None（不猜）。"""
    vals = [breakdown.get("strike_penalty"), breakdown.get("resource_penalty"),
            breakdown.get("pending_penalty"), breakdown.get("side_pressure_penalty")]
    if any(v is None for v in vals):
        return None
    c = (W_STRIKE * _clamp01(vals[0]) + W_RESOURCE * _clamp01(vals[1])
         + W_PENDING * _clamp01(vals[2]) + W_SIDE * _clamp01(vals[3]))
    return round(_clamp01(c), 4)


def benefit_total(breakdown):
    nr, np_, gp = (breakdown.get("new_rules"), breakdown.get("new_patterns"),
                   breakdown.get("goal_progress_delta"))
    if nr is None or np_ is None or gp is None:
        return None
    b = (B_RULES * min(1.0, float(nr) / 3.0) + B_PATTERNS * min(1.0, float(np_) / 3.0)
         + B_GOAL * _clamp01(gp))
    return round(_clamp01(b), 4)


def compute(round_id, cost_breakdown, benefit_breakdown):
    """纯函数：算一条记录。读数缺失 ⇒ verdict=insufficient_readings。"""
    cb = dict(cost_breakdown or {})
    bb = dict(benefit_breakdown or {})
    ct = cost_total(cb)
    bt = benefit_total(bb)
    if ct is None or bt is None:
        missing = [k for k, v in list(cb.items()) if v is None] + \
                  [("benefit." + k) for k, v in list(bb.items()) if v is None]
        return {"schema": SCHEMA, "round_id": int(round_id or 0),
                "ts": datetime.datetime.now().isoformat(),
                "cost_breakdown": cb, "benefit_breakdown": bb,
                "cost_total": ct, "benefit_total": bt, "net": None,
                "verdict": "insufficient_readings", "missing_readings": missing,
                "weights": {"strike": W_STRIKE, "resource": W_RESOURCE, "pending": W_PENDING,
                            "side_pressure": W_SIDE, "new_rules": B_RULES,
                            "new_patterns": B_PATTERNS, "goal_progress": B_GOAL}}
    net = round(bt - ct, 4)
    return {"schema": SCHEMA, "round_id": int(round_id or 0),
            "ts": datetime.datetime.now().isoformat(),
            "cost_breakdown": cb, "benefit_breakdown": bb,
            "cost_total": ct, "benefit_total": bt, "net": net,
            "verdict": "benefit" if bt >= ct else "cost",
            "weights": {"strike": W_STRIKE, "resource": W_RESOURCE, "pending": W_PENDING,
                        "side_pressure": W_SIDE, "new_rules": B_RULES,
                        "new_patterns": B_PATTERNS, "goal_progress": B_GOAL}}


def read_all(limit=None):
    p = history_path()
    if not os.path.isfile(p):
        return []
    out = []
    for ln in io.open(p, encoding="utf-8"):
        ln = ln.strip()
        if ln:
            try:
                out.append(json.loads(ln))
            except Exception:
                pass
    return out[-limit:] if limit else out


def record(round_id=None, cost_breakdown=None, benefit_breakdown=None):
    """追写一条并评估冷却；返回 (record, cooldown_info)。"""
    rnd = int(round_id or _round_now() or 0)
    rec = compute(rnd, cost_breakdown or {}, benefit_breakdown or {})
    p = history_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    rows = [r for r in read_all() if r.get("cost_total") is not None and r.get("benefit_total") is not None]
    tail = rows[-COOLDOWN_STREAK:]
    cd = {"schema": "explore_cooldown/1", "ts": rec["ts"], "round_id": rnd,
          "streak_needed": COOLDOWN_STREAK, "evaluated": len(tail),
          "in_cooldown": False}
    if len(tail) == COOLDOWN_STREAK and all(r["cost_total"] > r["benefit_total"] for r in tail):
        cd["in_cooldown"] = True
        cd["reason"] = "连续 %d 次 cost > benefit ⇒ explore_cooldown" % COOLDOWN_STREAK
        cd["streak_rounds"] = [r.get("round_id") for r in tail]
        _audit("[EXPLORE-COST] cooldown 触发：%s" % cd["reason"])
    with io.open(cooldown_path(), "w", encoding="utf-8") as f:
        f.write(json.dumps(cd, ensure_ascii=False, indent=1))
    return rec, cd


def cooldown_state():
    try:
        with io.open(cooldown_path(), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"schema": "explore_cooldown/1", "in_cooldown": False, "reason": "无冷却文件（未触发过）"}


def snapshot_inputs(round_id=None):
    """从生产文件读取可得的读数；取不到的显式 None（不猜）。"""
    out = {"round_id": int(round_id or _round_now() or 0), "sources": {}}
    # ① strike_penalty：strikes_db 中非 dormant 的 strike 数 / strikes_max
    try:
        db = json.load(io.open(os.path.join(STATE, "strikes_db.json"), encoding="utf-8"))
        th = json.load(io.open(os.path.join(STATE, "thresholds.json"), encoding="utf-8"))
        # [v1.3.1 S8-01/S8-02] 同一键不得有两个默认值：旧代码在此硬编回落 3，与声明值 5 冲突
        #   （=第二真源）。统一走 thresholds.get_config（真源 var/state/thresholds.json）。
        try:
            import thresholds as _th_mod
            mx = float(_th_mod.get_config("strikes_max", doc=th) or 0)
        except Exception:
            mx = float(th.get("strikes_max", 5) or 5)
        act = [k for k, v in db.items() if isinstance(v, dict)
               and str(v.get("status")) in ("active", "pending_dormant", "pending")]
        out["sources"]["strikes_db"] = {"active_strikes": len(act), "strikes_max": mx}
        out["strike_penalty"] = _clamp01(len(act) / mx) if mx else None
    except Exception as e:
        out["strike_penalty"] = None
        out["sources"]["strikes_db"] = "读取失败: %s" % type(e).__name__
    # ② pending_penalty：队列长度 / pending.max_size
    try:
        th = json.load(io.open(os.path.join(STATE, "thresholds.json"), encoding="utf-8"))
        mx = float((th.get("pending") or {}).get("max_size", 0) or 0)
        q = None
        qp = os.path.join(STATE, "pending_queue.json")
        if os.path.isfile(qp):
            q = json.load(io.open(qp, encoding="utf-8")).get("items") or []
        else:
            q = []
        out["sources"]["pending_queue"] = {"length": len(q), "max_size": mx}
        out["pending_penalty"] = _clamp01(len(q) / mx) if mx else None
    except Exception as e:
        out["pending_penalty"] = None
        out["sources"]["pending_queue"] = "读取失败: %s" % type(e).__name__
    # ③ side_pressure_penalty：ch10_signals.side_pressure
    try:
        cs = json.load(io.open(os.path.join(STATE, "ch10_signals.json"), encoding="utf-8"))
        sp = ((cs.get("side_pressure") or {}) if isinstance(cs.get("side_pressure"), dict)
              else {"value": cs.get("side_pressure")}).get("value")
        if sp is None and isinstance(cs.get("low_power_standby"), dict):
            sp = cs["low_power_standby"].get("side_pressure")
        out["sources"]["ch10_signals"] = {"side_pressure": sp}
        out["side_pressure_penalty"] = _clamp01(sp) if sp is not None else None
    except Exception as e:
        out["side_pressure_penalty"] = None
        out["sources"]["ch10_signals"] = "读取失败: %s" % type(e).__name__
    # ④ resource_penalty：本轮工具失败率（recent_failures）——无读数则 None
    try:
        stp = os.path.join(STATE, "strikes_db.json")
        db = json.load(io.open(stp, encoding="utf-8"))
        cf = db.get("command_failure") or {}
        mx = 3.0
        out["resource_penalty"] = _clamp01(int(cf.get("count", 0) or 0) / mx)
        out["sources"]["resource"] = {"command_failure_count": cf.get("count")}
    except Exception:
        out["resource_penalty"] = None
        out["sources"]["resource"] = "读取失败"
    # ⑤ 收益侧 [v1.3.1 S8-11 接入权威读数源]：
    #    · new_rules —— 真源 var/state/holder_state.json::rule_created_rounds（**轮次**口径，
    #      由规则门自己登记）⇒ 窗口 = (上次记录的 round_id, 本次 round]。
    #    · new_patterns —— 真源 engine/evo/rules/success_patterns.json::created_at（**墙钟**口径）
    #      ⇒ 窗口 = (上次记录的 ts, 本次 ts]。两个时间戳都是**真实记录**，不做轮次换算、不外推。
    #    · goal_progress_delta —— 目标进度需 goal 空间 progress_history，实测**不存在**（C-19 已登记，
    #      goal 空间 3 条 metadata={}）⇒ 保持 None（不猜）。任一项 None ⇒ benefit_total 仍为 None。
    _prev = {}
    try:
        _rows = read_all()
        _prev = _rows[-1] if _rows else {}
    except Exception:
        _prev = {}
    _now_round = int(out.get("round_id") or 0)
    _prev_round = int(_prev.get("round_id") or 0)
    try:
        _hs = json.load(io.open(os.path.join(STATE, "holder_state.json"), encoding="utf-8-sig"))
        _rc = _hs.get("rule_created_rounds") or {}
        _lo = _prev_round if _prev_round else _now_round - 1
        _nr = sum(1 for _v in _rc.values()
                  if isinstance(_v, (int, float)) and _lo < int(_v) <= _now_round)
        out["new_rules"] = _nr
        out["sources"]["benefit_rules"] = {"window": "(%s, %s]" % (_lo, _now_round),
                                          "carrier": "var/state/holder_state.json:rule_created_rounds"}
    except Exception as e:
        out["new_rules"] = None
        out["sources"]["benefit_rules"] = "读取失败: %s" % type(e).__name__
    _prev_ts = str(_prev.get("ts") or "")
    _now_ts = datetime.datetime.now().isoformat()
    try:
        _pats = json.load(io.open(os.path.join(BASE, "engine", "evo", "rules", "success_patterns.json"),
                                  encoding="utf-8"))
        _pats = _pats if isinstance(_pats, list) else list((_pats or {}).values())
        _np = 0
        for _p in _pats:
            _t = str((_p or {}).get("created_at") or "")
            if _t and (not _prev_ts or _t > _prev_ts):
                _np += 1
        out["new_patterns"] = _np if _prev_ts else None
        out["sources"]["benefit_patterns"] = {"window": "(%s, %s]" % (_prev_ts, _now_ts),
                                              "carrier": "engine/evo/rules/success_patterns.json:created_at"}
    except Exception as e:
        out["new_patterns"] = None
        out["sources"]["benefit_patterns"] = "读取失败: %s" % type(e).__name__
    out["goal_progress_delta"] = None
    out["sources"]["benefit_goal"] = ("goal 空间无 progress_history（C-19 已登记）⇒ 保持 None（不猜）；"
                                      "轮次窗口定义见 benefit_rules/benefit_patterns")
    return out
