# -*- coding: utf-8 -*-
"""holder.py - 持行章(第十章·律令章)最小信号源 + 沙漏侧压系数（2026-09-05 终稿落地）

第十章是迭进运行过程的固有监控视角：附着在九章运行之上，贯穿所有环节，持续检视
九章的执行是否到位。持行章作为信号源生成三类信号（强制激活→预策律 / 阻断盲区→守三 /
规则沉积→举一反三），注入 pre_check 入口；作为资源感知层在侧放状态下计算侧压系数。

落地范围（2026-09-05 核验后最小批）：
- 只读规则库/阻断记录/激活统计，产出 JSON 信号与状态文件；
- 不自动改规则、不参与实时仲裁（staging + 人工确认门禁沿用）；
- 侧压系数只在侧放状态生效；P3 恢复期间挂起；深侧放(>0.75)只记录不强制降级动作。
"""
from __future__ import annotations

import datetime
import json
import os
import sqlite3

_VAR_DIR = None
_STATE_DIR = None


def _var_dir() -> str:
    global _VAR_DIR
    if _VAR_DIR is None:
        _VAR_DIR = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "var")
    return _VAR_DIR


def _state_dir() -> str:
    global _STATE_DIR
    if _STATE_DIR is None:
        _STATE_DIR = os.path.join(_var_dir(), "state")
    return _STATE_DIR


def _load_json(path, default):
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data is not None:
                return data
    except Exception:
        pass
    return default


def _save_json(path, data) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _audit(event: str, payload: dict) -> None:
    try:
        log_dir = os.path.join(_var_dir(), "logs")
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "holder_audit.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": datetime.datetime.now().isoformat(),
                                "event": event, **payload}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _round_now() -> int:
    sm = _load_json(os.path.join(_state_dir(), "self_mirror.json"), {})
    if isinstance(sm, dict):
        return int(sm.get("round", 0) or 0)
    return 0


def round_now() -> int:
    """公开轮次读取（全去时间化 · W0-1，2026-10-04）。

    供跨模块按轮次判定使用，与自照镜轮次单一真源保持一致。
    内部转调 _round_now()，不改任何既有调用点，保持向后兼容。
    """
    return _round_now()


def _holder_state() -> dict:
    st = _load_json(os.path.join(_state_dir(), "holder_state.json"), {})
    return st if isinstance(st, dict) else {}


def _save_holder_state(st: dict) -> None:
    _save_json(os.path.join(_state_dir(), "holder_state.json"), st)


# ────────────────────────────────────────────────
# ① 该用则用：激活统计 + 强制激活信号
# ────────────────────────────────────────────────
def record_activation(matched_ids, decision: str = "", win_id: str = "") -> None:
    """每轮 pre_check 记录：命中规则 ID、裁决方向、胜出规则 ID（仅计数，不调权重）"""
    try:
        if not matched_ids:
            return
        st = _holder_state()
        ring = st.get("activation_ring", [])
        rnd = _round_now()
        ring.append({"round": rnd,
                     "matched": [str(x) for x in matched_ids][:40],
                     "decision": str(decision)[:16],
                     "win_id": str(win_id or "")[:80]})
        st["activation_ring"] = ring[-100:]
        _save_holder_state(st)
    except Exception:
        pass


def _normalize_win_id(value) -> str:
    """[S10-04] 统一胜出 ID 口径。

    activation_ring 里 matched 使用 `pat_rule_*`，而 arbiter 的 winning_rule_id
    使用去掉 `pat_rule_` 前缀的模式 ID。旧实现直接按原字符串比对，导致真实胜出
    永远计不到候选规则上；此处只做身份归一，不改变任何裁决结果。
    """
    text = str(value or "").strip()
    if text.startswith("pat_rule_"):
        return text[len("pat_rule_"):]
    return text


def force_activate_candidates(top: int = 10) -> list:
    """守三规则 5 **轮**内命中>=3 次但从未胜出 → '强制激活'候选（P4+ 权重，仅信号）

    [S7-04] 修正原实现的两处缺陷：
      ① 窗口口径：原为「ring 里 round >= rnd-5 的条目」，而 ring 按轮次写、钩子每轮
         多次进入 ⇒ 同一轮在环中重复出现，旧口径把上百条同轮记录都算作「5 轮内」，
         hit 数虚高（实测 hit_5rounds=74 即源于此，与 S6-H2 同根）。
         现改为「最近 5 个**不同轮次**」。
      ② `won` 归因：原为硬编码 0（既不是计数，也没有依据）。现输出 won=false 并附
         won_basis（窗口轮次/窗口条目数/命中数/胜出数/判据文字）。候选按定义就是
         「hit>=3 且 0 胜出」，故 won 恒为 False —— 但**字段必有值、必有据**。
    """
    st = _holder_state()
    ring = st.get("activation_ring", []) or []
    rnd = _round_now()
    rounds = sorted({int(r.get("round", 0) or 0) for r in ring if int(r.get("round", 0) or 0) > 0})
    window_rounds = rounds[-5:] if rounds else ([rnd] if rnd else [])
    window = set(window_rounds)
    recent = [r for r in ring if int(r.get("round", 0) or 0) in window] if window else []
    if not recent:
        return []
    hit = {}
    won = {}
    ever_won = {}
    for r in recent:
        for rid in r.get("matched", []) or []:
            hit[rid] = hit.get(rid, 0) + 1
        w = r.get("win_id", "")
        if w:
            won[_normalize_win_id(w)] = won.get(_normalize_win_id(w), 0) + 1
    for r in ring:
        w = r.get("win_id", "")
        if w:
            ever_won[_normalize_win_id(w)] = ever_won.get(_normalize_win_id(w), 0) + 1
    out = []
    for rid, cnt in hit.items():
        normalized = _normalize_win_id(rid)
        wins_window = int(won.get(normalized, 0) or 0)
        if cnt >= 3 and wins_window == 0:
            out.append({"rule_id": rid, "hit_5rounds": cnt, "won": False,
                        "won_basis": {"window_rounds": window_rounds,
                                      "window_entries": len(recent),
                                      "hits": cnt, "wins": wins_window,
                                      "ever_won": int(ever_won.get(normalized, 0) or 0),
                                      "normalized_id": normalized,
                                      "won_semantics": ("候选判据要求窗口胜出数为 0；"
                                                        "won=false 表示窗口内未胜出，"
                                                        "ever_won 单独记录历史胜出"),
                                      "basis": ("最近 %d 个轮次窗口内命中 %d 次且 0 次胜出"
                                                "（win_id 已按去 pat_rule_ 前缀归一）"
                                                % (len(window_rounds), cnt))}})
    out.sort(key=lambda x: -x["hit_5rounds"])
    return out[:top]


def log_force_activate(cands: list, round_id: int = 0) -> int:
    """[S7-04] 每次 force_activate 后强制落账（含 won 与依据），供「连续 N 次信号 won 非空」验收。

    字段：round / ts / rule_id / hit_5rounds / won / won_basis。
    落点：var/state/force_activate_log.jsonl（CREATE/APPEND，不动既有结构）。
    """
    if not cands:
        return 0
    try:
        p = os.path.join(_state_dir(), "force_activate_log.jsonl")
        rnd = int(round_id or _round_now() or 0)
        st = _holder_state()
        logged = st.get("force_activate_logged") or {}
        if not isinstance(logged, dict):
            logged = {}
        _seen = set(str(x) for x in (logged.get(str(rnd)) or []))
        _todo = [c for c in cands if str(c.get("rule_id") or "") not in _seen]
        if not _todo:
            return 0
        n = 0
        with open(p, "a", encoding="utf-8") as f:
            for c in _todo:
                f.write(json.dumps({"round": rnd,
                                    "ts": datetime.datetime.now().isoformat(),
                                    "rule_id": c.get("rule_id"),
                                    "hit_5rounds": c.get("hit_5rounds"),
                                    "won": c.get("won"),
                                    "won_basis": c.get("won_basis"),
                                    "source": "S7-04 force_activate log"},
                                   ensure_ascii=False) + "\n")
                n += 1
        _seen.update(str(c.get("rule_id") or "") for c in _todo)
        logged[str(rnd)] = sorted(_seen)
        if len(logged) > 20:
            for _k in sorted(logged.keys(), key=lambda x: int(x) if str(x).isdigit() else 0)[:-20]:
                logged.pop(_k, None)
        st["force_activate_logged"] = logged
        _save_holder_state(st)
        return n
    except Exception:
        return 0


# ────────────────────────────────────────────────
# ② 该总结则总结：阻断盲区信号（→守三）
# ────────────────────────────────────────────────
def _aggregate_blind_zones(breach) -> list:
    """阻断盲区聚合（纯函数可测）：支持 dict{error_type:count} 与 list[{error_type,...}] 两种历史格式。
    同 error_type 计数累计>=2 → 提示守三复查同类判定条件。"""
    out = {}
    if isinstance(breach, list):
        for e in breach:
            if not isinstance(e, dict):
                continue
            et = str(e.get("error_type", ""))
            if not et:
                continue
            ent = out.setdefault(et, {"error_type": et, "breach_count": 0, "detail": ""})
            ent["breach_count"] += 1
            if not ent["detail"] and (e.get("detail") or e.get("last_detail")):
                ent["detail"] = str(e.get("detail") or e.get("last_detail"))[:120]
    elif isinstance(breach, dict):
        for k, v in breach.items():
            if isinstance(v, dict):
                cnt = int(v.get("count", 0) or 0)
                detail = str(v.get("detail") or v.get("last_detail") or "")[:120]
            elif isinstance(v, list):
                cnt = len(v)
                detail = ""
            else:
                cnt = int(v or 0)
                detail = ""
            if cnt >= 1:
                ent = out.setdefault(k, {"error_type": k, "breach_count": 0, "detail": detail})
                ent["breach_count"] += cnt
    return [v for v in out.values() if v["breach_count"] >= 2]


def blind_zone_candidates(top: int = 10) -> list:
    """一二不过三阻断记录中同类重复>=2 的条目 → 提示守三复查同类判定条件（→守三/复盘参考）"""
    breach = _load_json(os.path.join(_state_dir(), "dgen_breach_log.json"), None)
    if breach is None:
        return []
    out = _aggregate_blind_zones(breach)
    out.sort(key=lambda x: -x["breach_count"])
    return out[:top]



def _active_rules() -> list:
    """守三(拦截)规则源：读 engine/evo/rules/interception_rules.json 中非归档规则（兼容数组与 {rules:[]} 形态）。
    供规则沉积/阻断等信号统计；读取失败返回空（只读信号不阻断主链路）。"""
    try:
        _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules", "interception_rules.json")
        if not os.path.exists(_p):
            return []
        with open(_p, "r", encoding="utf-8") as _f:
            _data = json.load(_f)
        if isinstance(_data, list):
            _arr = _data
        elif isinstance(_data, dict):
            _arr = _data.get("rules") or _data.get("interceptions") or []
        else:
            _arr = []
        return [r for r in _arr if isinstance(r, dict)
                and str(r.get("lifecycle_status", "") or "").lower() not in ("archived", "")]
    except Exception:
        return []


def deposition_signal() -> dict:
    """守三规则激活率统计：激活率<20% 生成'规则沉积警告'，触发举一反三批处理优先处理。

    [W1-B 2026-10-04 全去时间化] 成熟窗由「14 天」改为「40 轮」：运行时只比较轮次。
    规则当前不携带 created_round（InterceptionRule 未含该字段），故在 holder_state.json
    的 rule_created_rounds 里维护 rule_id → **首次观测轮次**。首见即以当前轮次为基线登记
    （迁移基线法：不回算时钟，避免历史规则被追溯误判为陈旧），此后判定不再读时钟。
    """
    rules = _active_rules()
    if not rules:
        return {"warning": False, "activation_rate": None, "candidates": []}
    rnd = _round_now()
    st = _holder_state()
    _map = st.get("rule_created_rounds")
    if not isinstance(_map, dict):
        _map = {}
    _dirty = False
    for r in rules:
        _rid = str(r.get("id", "") or "")
        if not _rid or _rid in _map:
            continue
        _cr = int(r.get("created_round", 0) or 0)
        if not _cr:
            _cr = rnd       # 迁移基线：首次观测即记当前轮次（不读时钟）
        _map[_rid] = _cr
        _dirty = True
    if _dirty:
        st["rule_created_rounds"] = _map
        _save_holder_state(st)
    mature = [r for r in rules
              if (rnd - int(_map.get(str(r.get("id", "") or ""), rnd) or rnd)) >= DEPOSITION_MATURE_ROUNDS]
    if not mature:
        return {"warning": False, "activation_rate": None, "candidates": [],
                "note": "成熟规则不足（需 %d 轮）" % DEPOSITION_MATURE_ROUNDS}
    activated = [r for r in mature if int(r.get("triggered_count", 0) or 0) > 0]
    rate = round(len(activated) / len(mature), 3)
    cands = []
    if rate < 0.2:
        never = [r for r in mature if int(r.get("triggered_count", 0) or 0) == 0]
        never.sort(key=lambda r: int(_map.get(str(r.get("id", "") or ""), 0) or 0))
        cands = [{"rule_id": r.get("id", ""),
                  "created_round": int(_map.get(str(r.get("id", "") or ""), 0) or 0),
                  "severity": r.get("severity", "")} for r in never[:15]]
    return {"warning": rate < 0.2, "activation_rate": rate,
            "active_total": len(mature), "activated": len(activated),
            "candidates": cands}


# [W1-B 2026-10-04 全去时间化] 规则沉积成熟窗（轮次，原 14 天）。
# W0-4 换算口径仅用于「首见规则时一次性回填」，不作为运行时判据。
DEPOSITION_MATURE_ROUNDS = 40
ROUNDS_PER_DAY_EST = 1700


def hyperparam_review_needed() -> dict:
    """规则沉积/阻断频繁 连续 3 次评估触发 → 生成超参数审视报告(仅报告, 不自动调参)"""
    st = _holder_state()
    streak = int(st.get("deposition_streak", 0) or 0)
    sig = deposition_signal()
    if sig.get("warning"):
        streak += 1
    else:
        streak = 0
    st["deposition_streak"] = streak
    _save_holder_state(st)
    if streak >= 3:
        return {"needed": True, "streak": streak,
                "note": "连续3次规则沉积/阻断频繁评估触发，生成超参数审视报告供人工审阅（不自动调整阈值）"}
    return {"needed": False, "streak": streak}


# ────────────────────────────────────────────────
# ④ 该省则省：沙漏侧压系数（五项输入，仅侧放状态生效）
# ────────────────────────────────────────────────
# 权重(运维手册参数表 2026-09-05 权威)：延迟0.3 + 快照0.25 + Token0.25 + 积压0.2
SIDE_P_W_DELAY = 0.30
SIDE_P_W_SNAP = 0.25
SIDE_P_W_TOKEN = 0.25
SIDE_P_W_BACKLOG = 0.20
SIDE_P_TRIGGER = 0.75        # >0.75 深侧放
MODE_RESIDENCY_HARD_CAP = 30  # 活跃模式硬上限（轮）：防状态标志永久置位（异常恢复路径）
SNAP_THRESHOLD = 30          # 活跃快照阈值(个)
TOKEN_THRESHOLD = 0.70       # Token 占用阈值
BACKLOG_THRESHOLD = 3        # 自照镜报告积压阈值(份)
SNAP_WINDOW = 30             # 快照全集保留窗口（对齐 constancy.SNAPSHOT_FULL_KEEP）
MALIGNANT_IDLE_ROUNDS = 5    # 恶性空闲：连续 5 轮无输入

MODE_SOFT_TIMEOUT_ROUNDS = 3    # [S5-02] 软超时：连续 3 轮无产出且无用户输入
MODE_HARD_CAP_ROUNDS = 30       # [S5-03] 硬上限，仅作兜底（正常退出应 < 10）
MODE_NORMAL_EXIT_MAX = 10       # [S5-04] 正常退出参考线


def _mode_thresholds() -> dict:
    """[S5-00/S5-05] 阈值单一真源：var/state/thresholds.json。

    读不到就回落本模块常量（不允许因为读不到阈值而放宽：回落值 == 常量值）。
    """
    out = {"soft": MODE_SOFT_TIMEOUT_ROUNDS, "hard": MODE_HARD_CAP_ROUNDS,
           "normal": MODE_NORMAL_EXIT_MAX, "nested_max": 3, "_source": "module_const"}
    try:
        th = _load_json(os.path.join(_state_dir(), "thresholds.json"), {})
        if isinstance(th, dict) and th:
            mr = th.get("mode_residency") or {}
            if isinstance(mr, dict):
                for k, dst in (("soft_timeout_rounds", "soft"), ("hard_cap_rounds", "hard"),
                               ("normal_exit_max_rounds", "normal")):
                    v = mr.get(k)
                    if isinstance(v, int) and v > 0:
                        out[dst] = v
            nd = th.get("nested") or {}
            if isinstance(nd, dict) and isinstance(nd.get("max_depth"), int):
                out["nested_max"] = nd["max_depth"]
            out["_source"] = "thresholds.json"
    except Exception:
        pass
    return out


def _bump_hard_cap_counter() -> int:
    """[S5-00] 新计数口径：mode_residency_hard_cap_resets（自本口径建立轮次起累计）。

    只增本字段，不改 thresholds.json 其它内容；写失败不影响本轮复位判定。
    """
    p = os.path.join(_state_dir(), "thresholds.json")
    try:
        th = _load_json(p, {})
        if not isinstance(th, dict):
            return -1
        n = int(th.get("mode_residency_hard_cap_resets", 0) or 0) + 1
        th["mode_residency_hard_cap_resets"] = n
        th["mode_residency_hard_cap_resets_updated_at"] = datetime.datetime.now().isoformat()
        _save_json(p, th)
        return n
    except Exception:
        return -1


def _snapshot_ratio() -> float:
    """活跃快照占比。

    [2026-09-13 口径修正] 原实现把全部非终态任务都算作「活跃快照」，但恒常门会把历史任务
    压缩为冷存储指针（cold_stored=True，见 constancy.archive_old_snapshots）。指针不是快照——
    实测 930 条任务中 637 条已是冷存储指针，仍被计入 ⇒ 该分量恒为 1.0，
    深侧放常驻、资源被永久降级。现排除 cold_stored。
    """
    tasks = _load_json(os.path.join(_state_dir(), "constancy_tasks.json"), {})
    active = 0
    items = tasks.values() if isinstance(tasks, dict) else (tasks if isinstance(tasks, list) else [])
    for t in items:
        if not isinstance(t, dict):
            continue
        if t.get("status") in ("completed", "abandoned", "blocked"):
            continue
        if t.get("cold_stored"):
            continue
        active += 1
    # 阈值与常态相等 = 报警常驻：保留窗口内（≤30）是正常水位，
    # 故以「溢出窗口量」为压力：不超窗口 = 0，超出则按窗口归一。
    _over = max(0, active - SNAP_WINDOW)
    return round(min(1.0, _over / SNAP_THRESHOLD), 3)


def _token_ratio() -> float:
    warn = _load_json(os.path.join(_state_dir(), "token_budget_warn.json"), {})
    if isinstance(warn, dict):
        for k in ("ratio", "token_ratio", "occupancy"):
            v = warn.get(k)
            try:
                fv = float(v)
                if 0 <= fv <= 1:
                    return round(fv, 3)
            except Exception:
                pass
    return 0.3


def _backlog_ratio() -> float:
    """自照镜报告积压占比。

    [2026-09-13 口径修正] state.reports 是**滚动日志**（self_mirror.py 硬上限 10 条），
    不是待办队列；原实现直接取 len() ⇒ 列表一满即恒为 1.0（实测 10 条 / 阈值 3）。
    现改读 watermark `last_reviewed_ts`：报告是「九章素材全量快照」，新报告即覆盖旧报告，
    故只把**新报告生成后尚未复核**的那一份计入积压。
    """
    sm = _load_json(os.path.join(_state_dir(), "self_mirror.json"), {})
    n = 0
    if isinstance(sm, dict):
        reps = sm.get("reports", [])
        if isinstance(reps, list):
            _seen = str(sm.get("last_reviewed_ts") or "")
            n = sum(1 for r in reps
                    if isinstance(r, dict) and str(r.get("ts") or "") > _seen)
    return round(min(1.0, n / BACKLOG_THRESHOLD), 3)


def _latency_ratio() -> float:
    st = _holder_state()
    last = st.get("latency_sample", {})
    age = 999
    try:
        if last and last.get("ts"):
            age = (datetime.datetime.now() - datetime.datetime.fromisoformat(last["ts"])).total_seconds()
    except Exception:
        pass
    if age < 60:
        return float(last.get("score", 0.2) or 0.2)
    # 每 60 秒实测一次 Shalou(Shalou) 检索延迟（只读探测，失败回落默认 0.2）
    score = 0.2
    try:
        import time as _t
        from shalou import core as _core
        _t0 = _t.time()
        try:
            _core.search("迭进", top_k=1)
        except Exception:
            pass
        ms = (_t.time() - _t0) * 1000
        score = round(min(1.0, ms / 500.0), 3)
    except Exception:
        pass
    st["latency_sample"] = {"ts": datetime.datetime.now().isoformat(), "score": score}
    _save_holder_state(st)
    return score


def side_pressure(suspended: bool = False) -> dict:
    """侧压系数 = 延迟×0.3 + 快照×0.25 + Token×0.25 + 积压×0.2（恶性空闲时权重翻倍加速）"""
    if suspended:
        return {"suspended": True,
                "note": "P3(恒常门任务恢复)执行期间侧压系数挂起，恢复完成后恢复监测"}
    st = _holder_state()
    idle = int(st.get("idle_rounds", 0) or 0)
    d = _latency_ratio()
    s = _snapshot_ratio()
    t = _token_ratio()
    b = _backlog_ratio()
    malignant = idle >= MALIGNANT_IDLE_ROUNDS and s <= 0 and True  # 活跃任务=0 由 s<=0 近似 + strike 门下方
    strikes = _load_json(os.path.join(_state_dir(), "strikes_db.json"), {})
    strike_hits_3 = 0
    if isinstance(strikes, dict):
        for v in strikes.values():
            if isinstance(v, dict) and int(v.get("count", 0) or 0) > 0:
                strike_hits_3 += 1
    malignant = malignant and strike_hits_3 == 0
    mult = 2.0 if malignant else 1.0
    raw = d * SIDE_P_W_DELAY + s * SIDE_P_W_SNAP + t * SIDE_P_W_TOKEN + b * SIDE_P_W_BACKLOG
    coeff = min(1.0, raw * mult)
    return {
        "side_pressure": round(coeff, 3),
        "raw": round(raw, 3),
        "components": {"latency": d, "snapshot": s, "token": t, "backlog": b},
        "malignant_idle": malignant,
        "idle_rounds": idle,
        "deep_side": coeff > SIDE_P_TRIGGER,
        "note": "深侧放: 自照镜顺延/降级事件记录(卸载CoT、未验证staging、未命中strike轻量日志)；绝对保留P6基准+goal快照+活跃task指纹" if coeff > SIDE_P_TRIGGER else "",
    }


# ────────────────────────────────────────────────
# 模式驻留超时检测（攻七/守三状态标志 >3 轮复位）
# ────────────────────────────────────────────────
def _active_modes_from_state() -> list:
    """[S5-01 判据改写] 从「历史上曾发生过」改为「仍未了结」。

    旧判据（S5 前）：只要 dgen_enforcement_mode.json 的 mode == "audit" 就认定
    shousan_audit_mode 激活。而 mode=audit 是状态标志，置位后不会自己回到 enforce
    ⇒ 判据恒真 ⇒ 两条正常退出路径（用户输入 / 软超时）永远等不到判据转假，
    只能靠 30 轮硬上限兜底复位（实测 92 次复位里 91 次是 hard_cap，stuck_rounds 恒为 31/32）。

    新判据（三条了结条件，仍有未了结就挂模式）：
      a) 未确认的人工介入请求 → dgen_human_escalation.json status in {awaiting_human, silent_locked}
      b) fix_status != verified 的 override → dgen_overrides.json（拦截仍在生效的机器判据）
      c) 未恢复的熔断 → dgen_circuit_breaker.json（escalated 且未 closed）
    另保留「未结案 fatal」判据（同属仍未了结家族）。
    全部了结 ⇒ 不挂任何模式 ⇒ 走 mode_residency_check 的主动复位（exit_reason=resolved）。

    防过度放宽：本函数只决定「挂不挂模式」，不参与任何阻断判定；规则/拦截闸门一字未动。
    """
    out = []
    try:
        esc = _load_json(os.path.join(_state_dir(), "dgen_human_escalation.json"), {})
        if isinstance(esc, dict):
            _pending = [k for k, v in esc.items() if isinstance(v, dict)
                        and v.get("status") in ("awaiting_human", "silent_locked")]
            if _pending:
                out.append("shousan_human_wait")
    except Exception:
        pass
    try:
        ov = _load_json(os.path.join(_state_dir(), "dgen_overrides.json"), [])
        _items = []
        if isinstance(ov, list):
            _items = [x for x in ov if isinstance(x, dict)]
        elif isinstance(ov, dict):
            _items = [v for v in ov.values() if isinstance(v, dict)]
        _unverified = [x for x in _items
                       if str(x.get("fix_status", "") or "") != "verified"]
        if _unverified:
            out.append("shousan_audit_mode")
    except Exception:
        pass
    try:
        cb = _load_json(os.path.join(_state_dir(), "dgen_circuit_breaker.json"), {})
        if isinstance(cb, dict) and cb:
            _closed = bool(cb.get("closed_at")) or str(cb.get("circuit", "") or "") == "closed"
            if bool(cb.get("escalated")) and not _closed:
                out.append("shousan_circuit_open")
    except Exception:
        pass
    try:
        fatal = _load_json(os.path.join(_state_dir(), "dgen_fatal_errors.json"), {})
        esc = _load_json(os.path.join(_state_dir(), "dgen_human_escalation.json"), {})
        if isinstance(fatal, dict) and fatal:
            _unresolved = []
            for _et in fatal.keys():
                _e = esc.get(_et) if isinstance(esc, dict) else None
                _closed = isinstance(_e, dict) and (
                    str(_e.get("status", "")) in ("confirmed", "resolved")
                    or bool(_e.get("confirmed_at")))
                if not _closed:
                    _unresolved.append(_et)
            if _unresolved:
                out.append("shousan_fatal")
    except Exception:
        pass
    return out


# ────────────────────────────────────────────────
# [S5-06 · S28] 低功耗待机（low_power_standby）
# ────────────────────────────────────────────────
def _active_task_count() -> int:
    """活跃任务数 = 非终态且非冷存指针的任务条数（终态: completed/abandoned/expired/archived）。"""
    tasks = _load_json(os.path.join(_state_dir(), "constancy_tasks.json"), {})
    n = 0
    items = tasks.values() if isinstance(tasks, dict) else (tasks if isinstance(tasks, list) else [])
    for t in items:
        if not isinstance(t, dict):
            continue
        if str(t.get("status", "") or "") in ("completed", "abandoned", "expired", "archived"):
            continue
        if t.get("cold_stored"):
            continue
        n += 1
    return n


def _recoverable_count() -> int:
    """无待恢复任务判据：非终态、非冷存、status in {paused, blocked}（与恒常门续而接同口径）。"""
    tasks = _load_json(os.path.join(_state_dir(), "constancy_tasks.json"), {})
    n = 0
    items = tasks.values() if isinstance(tasks, dict) else (tasks if isinstance(tasks, list) else [])
    for t in items:
        if not isinstance(t, dict):
            continue
        if str(t.get("status", "") or "") not in ("paused", "blocked"):
            continue
        if t.get("cold_stored"):
            continue
        n += 1
    return n


def _staging_pending_count() -> int:
    q = _load_json(os.path.join(_state_dir(), "staging_queue.json"), [])
    if isinstance(q, list):
        return len(q)
    if isinstance(q, dict):
        return len(q.get("items") or q.get("queue") or q)
    return 0


def _pending_confirm_count() -> int:
    q = _load_json(os.path.join(_state_dir(), "detect_pending.json"), [])
    if isinstance(q, list):
        return len(q)
    if isinstance(q, dict):
        return len(q.get("items") or q.get("queue") or q)
    return 0


def low_power_condition(has_user_input: bool = False) -> dict:
    """[S5-06] 进入低功耗待机的三条件 + 唤醒条件。

    唤醒优先级：用户输入 > 新任务 > 待确认非空 > staging 非空 > 侧压超阈值。
    """
    act = _active_task_count()
    rec = _recoverable_count()
    stg = _staging_pending_count()
    pnd = _pending_confirm_count()
    try:
        sp = side_pressure()
        deep = bool(sp.get("deep_side"))
        coeff = sp.get("side_pressure")
    except Exception:
        deep, coeff = False, None
    eligible = (act == 0 and stg == 0 and rec == 0) and not has_user_input
    wake = None
    if has_user_input:
        wake = "user_input"
    elif act > 0:
        wake = "new_task"
    elif pnd > 0:
        wake = "pending_not_empty"
    elif stg > 0:
        wake = "staging_not_empty"
    elif deep:
        wake = "side_pressure_over_threshold"
    return {"eligible": eligible, "active_task_count": act, "recoverable_count": rec,
            "staging_pending": stg, "pending_confirm": pnd,
            "side_pressure": coeff, "side_pressure_over": deep,
            "wake_condition": wake,
            "suppress": {"rule_load": True, "self_mirror": True, "ch10_signals": True}}


def low_power_standby(has_user_input: bool = False, round_hint: int = 0) -> dict:
    """[S5-06 · S28] 低功耗待机状态机（与 malignant_idle 可同真：前者是运行模式，
    后者是侧压加速器，两者互不排斥）。

    行为落地范围：不产生持行信号 —— 已在 ch10_entry 内接线（信号块整体跳过并留 wake_condition）。
    不加载规则库 / 不执行自照镜 —— 本函数只给出 suppress 标志与判定，消费端接线待用户裁决
    （理由：规则库是阻断判定的载体，跳过加载等于闸门失效；属安全性变更，不自行决定）。
    """
    st = _holder_state()
    modes = st.get("modes", {}) or {}
    rnd = round_hint or _round_now()
    cond = low_power_condition(has_user_input)
    th = _mode_thresholds()
    rec = modes.get("low_power_standby")
    changed = False
    if cond["eligible"]:
        if not isinstance(rec, dict) or not rec.get("active"):
            rec = {"active": True, "since_round": rnd, "dwell_rounds": 0,
                   "soft_timeout_rounds": th["soft"], "hard_cap_rounds": th["hard"],
                   "wake_condition": None, "entered_at": datetime.datetime.now().isoformat()}
            changed = True
        else:
            rec = dict(rec)
            rec["dwell_rounds"] = rnd - int(rec.get("since_round", rnd) or rnd)
            rec["checked_round"] = rnd
    else:
        if isinstance(rec, dict) and rec.get("active"):
            rec = dict(rec)
            rec["active"] = False
            rec["woke_at"] = datetime.datetime.now().isoformat()
            rec["woke_round"] = rnd
            rec["wake_condition"] = cond.get("wake_condition") or "condition_false"
            _audit("low_power_wake", {"round": rnd, "wake_condition": rec["wake_condition"],
                                      "dwell_rounds": rec.get("dwell_rounds"),
                                      "target_mode": "low_power_standby"})
            changed = True
        elif isinstance(rec, dict):
            rec = dict(rec)
            rec["wake_condition"] = cond.get("wake_condition")
            rec["checked_round"] = rnd
            changed = True
    if isinstance(rec, dict):
        modes["low_power_standby"] = rec
        st["modes"] = modes
        st["low_power_standby"] = {"active": bool(rec.get("active")),
                                   "since_round": rec.get("since_round"),
                                   "wake_condition": rec.get("wake_condition"),
                                   "checked_round": rnd}
        if changed:
            _save_holder_state(st)
    out = dict(cond)
    out.update({"active": bool(isinstance(rec, dict) and rec.get("active")),
                "since_round": (rec or {}).get("since_round") if isinstance(rec, dict) else None,
                "dwell_rounds": (rec or {}).get("dwell_rounds") if isinstance(rec, dict) else None,
                "round": rnd})
    return out


def low_power_active() -> bool:
    """供外部消费的只读查询（不改状态）。"""
    st = _holder_state()
    r = st.get("low_power_standby") or {}
    return bool(isinstance(r, dict) and r.get("active"))

def _dwell_event(mode_name: str, exit_reason: str, dwell: int, rnd: int, extra: dict = None) -> dict:
    """[S5-08] 模式复位审计。

    事件：mode_dwell_exceeded（hard_cap / resolved / user_switch）
          mode_dwell_soft_timeout（soft_timeout）
    字段：{round_id, event_seq, mode_name, exit_reason, dwell_rounds}（+ 可选补充）
    落点：var/logs/dgen_events.jsonl（§4.4 全字段契约，带 round_id/event_seq）
          + holder_audit.jsonl 沿旧口径补 mode_residency_reset（只在两种超时路径，续历史 92 条）
    """
    payload = {"mode_name": str(mode_name), "exit_reason": str(exit_reason),
               "dwell_rounds": int(dwell or 0)}
    if extra:
        for k, v in extra.items():
            if k not in payload:
                payload[k] = v
    ev = "mode_dwell_soft_timeout" if exit_reason == "soft_timeout" else "mode_dwell_exceeded"
    try:
        from evo.audit_v131 import write_audit
        return {"event": ev, "audit": write_audit(ev, "governor", "codex.type=holder_mode",
                                                 round_id=rnd,
                                                 severity="warn" if exit_reason == "hard_cap" else "info",
                                                 actor="governor", extra=payload)}
    except Exception as e:
        return {"event": ev, "audit": {"ack": False, "error_code": "AUDIT_UNAVAILABLE",
                                       "detail": str(e)[:120]}}


def _audit_mode_exit(mode_name: str, exit_reason: str, dwell: int, rnd: int,
                     extra: dict = None, produced: bool = False) -> None:
    """[S10-02] 模式退出的单一口径：结构化事件 + holder_audit 同源留痕。

    produced=True → mode_residency_completed（自然完成）
    其它退出      → mode_residency_reset + exit_reason（user_switch/soft_timeout/
                    hard_cap/resolved），确保 132/91 这类历史计数不再混用两套事件。
    """
    _dwell_event(mode_name, exit_reason, dwell, rnd, extra)
    if produced:
        _audit("mode_residency_completed", {"mode": mode_name, "round": rnd,
                                            "dwell_rounds": dwell})
        return
    payload = {"mode": mode_name, "round": rnd, "stuck_rounds": dwell,
               "exit_reason": exit_reason}
    if extra:
        for k, v in extra.items():
            if k not in payload:
                payload[k] = v
    _audit("mode_residency_reset", payload)


def mode_residency_check(active_modes: list, has_user_input: bool,
                         produced: bool = False, report_round: int = 0) -> list:
    """[S5-02/03/04/05/08] 每轮入口：模式驻留超时检测。

    判据次序（用户裁决：soft_timeout 判定在 hard_cap 之前，优先触发）：
      ① 已产出 → resolved（自然完成）
      ② 有用户输入 → user_switch（上下文切换）
      ③ 连续 N **轮**无产出且无输入 → soft_timeout（N=thresholds.soft，默认 3）
         [S7 前置-A] 计数单位是轮次：同一轮内的重复调用不重复计数（S6-H2 修正）
      ④ 驻留 > 硬上限 → hard_cap（兜底，默认 30）
      ⑤ 判据已否（不在 active_modes）→ resolved（S5-01 的主动复位）

    dwell_rounds 记实际驻留轮次（rnd - since_round），不再用「与上次活动轮次之差」近似。
    低功耗待机条目由自身状态机管理，不参与本循环。
    """
    st = _holder_state()
    modes = st.get("modes", {}) or {}
    rnd = report_round or _round_now()
    th = _mode_thresholds()
    soft_n, hard_n = int(th["soft"]), int(th["hard"])
    resets = []
    for m in list(modes.keys()):
        if m == "low_power_standby":
            continue
        info = modes[m] if isinstance(modes[m], dict) else {}
        start = int(info.get("since_round", info.get("start_round", 0)) or 0) or rnd
        info["since_round"] = start
        info["soft_timeout_rounds"] = soft_n
        info["hard_cap_rounds"] = hard_n
        dwell = rnd - start
        info["dwell_rounds"] = dwell
        if m in (active_modes or []):
            if produced:
                modes.pop(m, None)
                _audit_mode_exit(m, "resolved", dwell, rnd, {"trigger": "produced"}, produced=True)
                continue
            if has_user_input:
                modes.pop(m, None)
                _audit_mode_exit(m, "user_switch", dwell, rnd, {"trigger": "user_input"})
                resets.append({"mode": m, "stuck_rounds": dwell, "exit_reason": "user_switch",
                               "reason": "新用户输入，上下文切换"})
                continue
            info["active"] = True
            # [S7 前置-A · S6-H2 甲] 计数单位由「调用次数」改回「轮次」。
            #   本函数经 ch10_entry → pre_check 由钩子在**每次工具调用**触发，同一轮内会重复进入；
            #   原实现每进入一次 no_output_streak += 1 ⇒ soft(3) 实为「3 次调用」而非「3 轮」，
            #   且 dwell = rnd - since_round 在同一轮内恒为 0（round 不推进）。
            #   现口径：仅当轮次较上次计数推进、或该模式尚无计数基线时，才递增与判定；
            #   同一轮内的重复调用只登记 skip_same_round_calls，不重复计数、不重复判定。
            #   轮次不可用（rnd <= 0）时退回旧的按调用计数，并显式登记 counting_unit="call"。
            _prev_rc = info.get("last_counted_round")
            if rnd > 0 and _prev_rc is not None and int(_prev_rc) >= rnd:
                info["skip_same_round_calls"] = int(info.get("skip_same_round_calls", 0) or 0) + 1
                modes[m] = info
                continue
            info["last_counted_round"] = rnd
            info["counting_unit"] = "round" if rnd > 0 else "call"
            info["no_output_streak"] = int(info.get("no_output_streak", 0) or 0) + 1
            modes[m] = info
            if int(info["no_output_streak"]) >= soft_n and not has_user_input:
                modes.pop(m, None)
                _audit_mode_exit(m, "soft_timeout", dwell, rnd,
                                 {"no_output_streak": int(info["no_output_streak"])})
                resets.append({"mode": m, "stuck_rounds": dwell, "exit_reason": "soft_timeout",
                               "reason": "模式连续%d轮无产出且无用户输入，软超时复位" % soft_n})
                continue
            if dwell > hard_n:
                modes.pop(m, None)
                _audit_mode_exit(m, "hard_cap", dwell, rnd,
                                 {"hard_cap_rounds": hard_n, "hard_cap": True})
                _bump_hard_cap_counter()
                resets.append({"mode": m, "stuck_rounds": dwell, "exit_reason": "hard_cap",
                               "reason": "模式驻留超过%d轮硬上限，兜底复位" % hard_n})
                continue
            continue
        modes.pop(m, None)
        reason = "user_switch" if has_user_input else "resolved"
        _audit_mode_exit(m, reason, dwell, rnd,
                         {"trigger": "user_input" if has_user_input else "condition_cleared"})
        resets.append({"mode": m, "stuck_rounds": dwell, "exit_reason": reason,
                       "reason": "新用户输入，上下文切换" if has_user_input
                                 else "判据转假（仍未了结→已了结），主动复位"})
    for m in (active_modes or []):
        if m == "low_power_standby":
            continue
        if m not in modes:
            modes[m] = {"active": True, "since_round": rnd, "dwell_rounds": 0,
                        "soft_timeout_rounds": soft_n, "hard_cap_rounds": hard_n,
                        "last_activity_round": rnd, "no_output_streak": 0,
                        "last_counted_round": rnd, "counting_unit": "round" if rnd > 0 else "call",
                        "activated_at": datetime.datetime.now().isoformat()}
        else:
            modes[m]["active"] = True
    st["modes"] = modes
    st["mode_residency"] = {"soft_timeout_rounds": soft_n, "hard_cap_rounds": hard_n,
                            "normal_exit_max_rounds": int(th["normal"]),
                            "thresholds_source": th.get("_source"), "last_checked_round": rnd,
                            "counting_unit": "round" if rnd > 0 else "call",
                            "counting_note": ("soft_timeout_rounds/hard_cap_rounds 均以**轮次**为单位"
                                              "（S7 前置-A 修正 S6-H2：原实现按钩子调用次数计）")}
    _save_holder_state(st)
    return resets

def note_round(has_user_input: bool) -> None:
    """记录空闲轮次（恶性空闲判定输入）"""
    st = _holder_state()
    idle = int(st.get("idle_rounds", 0) or 0)
    st["idle_rounds"] = 0 if has_user_input else min(100, idle + 1)
    _save_holder_state(st)


# ────────────────────────────────────────────────
# ⑤ 该保留则保留：case_prototype 空间扫描（守三深度复盘 → 举一反三迁移申请）
# ────────────────────────────────────────────────
def _memory_db_path() -> str:
    explicit = os.environ.get("SHALOU_DB")
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    codex_home = os.environ.get("CODEX_HOME")
    if codex_home:
        return os.path.join(
            os.path.abspath(os.path.expanduser(codex_home)),
            "shalou",
            "memory.db",
        )
    return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))), "shalou", "memory.db")


def scan_case_prototypes() -> dict:
    """扫描 Shalou(Shalou) case_prototype 空间：连续3次相似场景成功 → 向举一反三发'原型转规则'申请
    申请仅写入状态文件，迁移进 staging 仍需去伪存真 + 人工确认门禁。
    正文兼容 shalou.case_prototype.v1 JSON 与旧版纯文本+外层 metadata 两种格式。"""
    db_path = _memory_db_path()
    if not os.path.exists(db_path):
        return {"found": 0, "promotions": [], "note": "memory.db 不存在"}
    try:
        con = sqlite3.connect(db_path)
        cur = con.cursor()
        rows = cur.execute(
            "SELECT uid, text, metadata FROM memory_units WHERE space='case_prototype' AND status='active'"
        ).fetchall()
        con.close()
    except Exception:
        return {"found": 0, "promotions": [], "note": "读取失败"}
    promotions = []
    for uid, text, meta in rows:
        try:
            m = json.loads(meta) if meta else {}
        except Exception:
            m = {}
        document = None
        raw_text = str(text or "")
        if raw_text.lstrip().startswith("{"):
            try:
                candidate = json.loads(raw_text)
                if isinstance(candidate, dict) and candidate.get("narrative_summary"):
                    document = candidate
            except Exception:
                document = None
        source = document if document is not None else m
        succ = int(source.get("consecutive_success", 0) or 0)
        if succ >= 3:
            narrative = (
                document.get("narrative_summary")
                if document is not None else text
            )
            promotions.append({"uid": uid, "text": str(narrative or "")[:120],
                               "consecutive_success": succ,
                               "case_status": str(source.get("status", "") or ""),
                               "request": "原型转规则申请：举一反三按标准流程迁移为候选规则写入 staging"})
    path = os.path.join(_state_dir(), "case_prototype_promotions.json")
    if promotions:
        _save_json(path, {"ts": datetime.datetime.now().isoformat(), "promotions": promotions})
    return {"found": len(rows), "promotions": promotions, "note": ""}


# ────────────────────────────────────────────────
# ────────────────────────────────────────────────
# 沙漏流动模型协调（L1：翻转/360度停驻/读写平衡）—— 供 pre_check ch10 每轮调用
# ────────────────────────────────────────────────
# [W2 2026-10-04 全去时间化] 用户翻转改为**显式命令通道**：只有以下前缀才进入翻转路径，
# 且方向必须显式给出（不再对纯“翻转”二字兜底 180°）。理由：真源对翻转的定义全是状态量
# （势差/沉积率/读写份额/虚拟重力），无「说了某个词就翻」的法理；词路径曾两次误触发真实翻转。
# 命中判定顺序：长前缀优先（沙漏翻转： → 翻转： / 停驻：）。
_EXPLICIT_PREFIXES = (
    "沙漏翻转：", "沙漏翻转:", "沙漏停驻：", "沙漏停驻:",
    "翻转：", "翻转:", "停驻：", "停驻:",
)
_FLIP_DIRECTION_OPTIONS = [
    "自然翻转", "逆向翻转", "方向翻转", "蓄势翻转", "侧放", "正放", "90度", "180度",
]


_FLIP_USER_WORDS = {
    "natural": ("自然翻转",),
    "reverse": ("逆向翻转", "倒放", "180度"),
    "direction": ("方向翻转",),
    "accumulate": ("蓄势翻转", "蓄势"),
    "side": ("侧放", "停驻", "待机停驻", "90度"),
    "upright": ("正放", "0度"),
}


def _flip_storage_dir() -> str:
    """Shalou 存储目录（flip_state.json 所在）：与 memory.db 同目录。"""
    _d = os.path.dirname(_memory_db_path())
    return _d if os.path.isdir(_d) else ""


def _pose_sync_kwargs(storage_dir):
    return {
        "flip_state_path": os.path.join(storage_dir, "flip_state.json"),
        "db_path": os.path.join(storage_dir, "memory.db"),
    }


def _reconcile_pose(storage_dir):
    """Authority-first preflight before Shalou reads its legacy flip mirror."""
    try:
        try:
            from .runtime_state import reconcile_pose_authority
        except ImportError:
            from runtime_state import reconcile_pose_authority
        return reconcile_pose_authority(
            **_pose_sync_kwargs(storage_dir)
        )
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


def _record_pose_after_flip(storage_dir):
    """Promote a completed flip write into the engine_state authority."""
    try:
        try:
            from .runtime_state import record_pose_authority_from_flip_state
        except ImportError:
            from runtime_state import record_pose_authority_from_flip_state
        return record_pose_authority_from_flip_state(
            **_pose_sync_kwargs(storage_dir)
        )
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


def _shalou_cavity_facts(round_no: int = None) -> dict:
    """P3 供数（只读 memory.db）：{space_stats: 条数, uid_sets: 各空间 uid 集合,
    sediment: 从未调用数（裸计数，对照）, fresh: {空间: {fresh_sum: Σ新鲜度, n}}}。
    uid 集合用于「自上次翻转以来的真增量」精确差分（避开 timestamp 被同步刷新之坑）；
    fresh 用于 D5/建议2 的「新鲜度加权沉积率」：
      有轮次戳（last_access_round / metadata.round）且知当前轮 ⇒ 按 **Δ轮次** 算；
      无轮次戳 ⇒ 回退**裸计数**并记入 n_unstamped。禁止墙钟回退。
    失败静默返回 {}（引擎会退化为计数差兜底，不误翻转）。"""
    db = ""
    try:
        db = _memory_db_path()
    except Exception:
        return {}
    if not db or not os.path.exists(db):
        return {}
    try:
        import sqlite3, pathlib
        try:
            from shalou import flip as _sflip
            _freshrndfn = getattr(_sflip, "freshness_round", None)
        except Exception:
            _freshrndfn = None
        uri = pathlib.Path(db).absolute().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=3.0)
        stats, uids, sed, fresh = {}, {}, {}, {}
        for sp, uid, ac, la, ts, mj in con.execute(
                "SELECT space, uid, COALESCE(access_count, 0), COALESCE(last_accessed, 0),"
                " COALESCE(timestamp, 0), COALESCE(metadata, '{}') FROM memory_units"):
            sp = sp or "?"
            stats[sp] = stats.get(sp, 0) + 1
            uids.setdefault(sp, []).append(uid)
            if int(ac or 0) == 0:
                sed[sp] = sed.get(sp, 0) + 1
            _d = fresh.setdefault(sp, {"fresh_sum": 0.0, "n": 0})
            _d["n"] += 1
            _rr = None
            if round_no is not None and _freshrndfn is not None:
                try:
                    _m = json.loads(mj) if mj else {}
                    if isinstance(_m, dict):
                        _rr = _m.get("last_access_round") or _m.get("round")
                except Exception:
                    _rr = None
            if _rr is not None:
                _d["fresh_sum"] += _freshrndfn(_rr, round_no)
                _d["n_round"] = _d.get("n_round", 0) + 1
            else:
                _d["fresh_sum"] += 1.0 if int(ac or 0) > 0 else 0.0
                _d["n_unstamped"] = _d.get("n_unstamped", 0) + 1
        con.close()
        return {"space_stats": stats, "uid_sets": uids, "sediment": sed, "fresh": fresh}
    except Exception:
        return {}


def shalou_flow_tick(round_no: int, has_user_input: bool, out: dict, result: dict) -> dict:
    """沙漏流动模型每轮协调：心跳 + 健康快照 + 自动翻转（势差/规则沉积/方向信号）。
    只更新方向/停驻状态与审计，不改 Shalou 存储与规则。"""
    try:
        from shalou import flip as _sflip
    except Exception:
        return {}
    _sd = _flip_storage_dir()
    if not _sd:
        return {}
    try:
        _sflip.heartbeat(round_no, _sd, has_user_input=bool(has_user_input))
        out["pose_reconcile"] = _reconcile_pose(_sd)
        # P3/D1：供数给引擎（只读）——各空间条数 / uid 集合（势差差分）/ 从未调用数（沉积率）
        _facts = _shalou_cavity_facts(round_no)
        out["flow"] = _sflip.health(_sd, space_stats=_facts.get("space_stats"),
                                    uid_sets=_facts.get("uid_sets"),
                                    sediment=_facts.get("sediment"), state_dir=_state_dir(),
                                    fresh=_facts.get("fresh"))
        _sig = out.get("signals") or {}
        _dep = _sig.get("deposition") or {}
        _mrr = result.get("mirror_report") or {}
        _dev = bool(_mrr.get("direction_calibration"))
        _auto = _sflip.maybe_flip(_sd, signals={"deposition_warning": bool(_dep.get("warning")),
                                                "direction_deviation": _dev},
                                  space_stats=_facts.get("space_stats"),
                                  uid_sets=_facts.get("uid_sets"),
                                  sediment=_facts.get("sediment"),
                                  fresh=_facts.get("fresh"),
                                  state_dir=_state_dir(),
                                  has_user_input=bool(has_user_input))
        if _auto and _auto.get("ok") and _auto.get("event"):
            out["pose_authority"] = _record_pose_after_flip(_sd)
            out["flip"] = _auto
            _ev = _auto["event"]
            _audit("shalou_flip", {"type": _ev.get("type"), "from_angle": _ev.get("from_angle"),
                                     "to_angle": _ev.get("to_angle"), "count": _ev.get("count"),
                                     "reason": str(_ev.get("reason", ""))[:120]})
        return out.get("flip") or {}
    except Exception:
        return {}


def user_flip(text: str, reason: str = "") -> dict:
    """主动翻转（用户触发，沙漏§2.2/§2.4）——**显式命令通道**（W2 2026-10-04）。

    仅当文本以 _EXPLICIT_PREFIXES 之一开头才进入本路径；前缀后必须给出可识别方向，
    否则返回 ok=False + options（**不兜底 180°**）。返回 {ok, action, angle|flip_type, ...}。
    """
    try:
        from shalou import flip as _sflip
    except Exception:
        return {"ok": False, "error": "shalou 不可用"}
    _sd = _flip_storage_dir()
    if not _sd:
        return {"ok": False, "error": "存储目录不可用"}
    _reconcile_pose(_sd)
    _t = str(text or "").strip()
    if not _t:
        return {"ok": False, "reason": "空文本"}
    _cmd = None
    for _p in _EXPLICIT_PREFIXES:
        if _t.startswith(_p):
            _cmd = _t[len(_p):].strip()
            break
    if _cmd is None:
        return {"ok": False, "reason": "非显式翻转命令（需以 翻转：/停驻： 开头）"}
    _src = reason[:200] or ("用户显式命令: " + _t[:80])
    for _kind, _words in _FLIP_USER_WORDS.items():
        if any(w in _cmd for w in _words):
            if _kind == "side":
                _r = _sflip.set_angle(90.0, _sd, source="user", reason=_src)
                if _r.get("ok"):
                    _record_pose_after_flip(_sd)
                return {"ok": bool(_r.get("ok")), "action": "side_park", "angle": 90.0, "result": _r}
            if _kind == "upright":
                _r = _sflip.set_angle(0.0, _sd, source="user", reason=_src)
                if _r.get("ok"):
                    _record_pose_after_flip(_sd)
                return {"ok": bool(_r.get("ok")), "action": "upright_resume", "angle": 0.0, "result": _r}
            _r = _sflip.execute_flip(_kind, storage_dir=_sd, source="user", reason=_src)
            if _r.get("ok"):
                _record_pose_after_flip(_sd)
            return {"ok": bool(_r.get("ok")), "action": _kind + "_flip", "result": _r}
    # 已识别为翻转命令但未指定方向：不执行，回执可选方向（W2 去掉 180° 兜底）
    return {"ok": False, "reason": "已识别为翻转命令但未指定方向",
            "options": list(_FLIP_DIRECTION_OPTIONS)}


# ────────────────────────────────────────────────
# pre_check 入口集成（信号注入）—— 第十章 P0 闭环入口
# ────────────────────────────────────────────────
def ch10_entry(context: dict, result: dict, matched_ids=None,
               deep_review_required: bool = False,
               deep_review_report=None) -> dict:
    """持行章每轮入口动作：激活统计 → 模式驻留超时(真实状态) → 三类信号 → 侧压系数(深侧放每日≤1次降级日志) → 案例原型扫描。

    守真·不越权：全程只读/落 JSON 状态，不自动改规则；阻断盲区/强制激活仅作为提示信号注入结果供裁决层参考。
    """
    out = {"principle": "持行·律令章", "source": "ch10_holder"}
    text = str(context.get("context", context.get("prompt", context.get("cmd", context.get("task", "")))))
    # [S10-02] 只有提示词/会话入口才算“用户输入”；PreToolUse 的 command/text
    # 不是上下文切换，否则每个工具调用都会被误判成 user_switch，软超时永远不可达。
    _event = str(context.get("hook_event_name") or "")
    _is_prompt_surface = (_event in ("UserPromptSubmit", "SessionStart", "prompt_pre")
                          or (not context.get("command") and not context.get("cmd")))
    has_input = bool(text and str(text).strip()) and _is_prompt_surface
    rnd = _round_now()
    out["round"] = rnd
    note_round(has_input)
    if matched_ids:
        record_activation(list(matched_ids), result.get("decision", ""), result.get("winning_rule_id", ""))
    # 模式驻留超时复位：真实状态文件(强制/审计/人工等待) + 应急标记；本回合已产出(deep_review_report)视为自然完成
    active_modes = _active_modes_from_state()
    if deep_review_required and "shousan_emergency" not in active_modes:
        active_modes.append("shousan_emergency")
    produced = bool(deep_review_report)
    if produced:
        out["mode_produced"] = True
    resets = mode_residency_check(active_modes, has_input, produced=produced)
    if resets:
        out["mode_resets"] = resets
    # [S5-06 · S28] 低功耗待机：激活时不产生持行信号（唤醒优先级见 low_power_standby）
    _lp = low_power_standby(has_user_input=has_input, round_hint=rnd)
    out["low_power_standby"] = _lp
    _audit_readonly = False
    if _event:
        try:
            try:
                from evo.engine_state import get_engine_state
            except ImportError:
                from engine_state import get_engine_state
            _ar = get_engine_state("/mode/audit_readonly")
            _audit_readonly = (
                _ar.get("found") is True
                and _ar.get("schema_valid") is not False
                and _ar.get("value") is True
            )
        except Exception:
            _audit_readonly = False
    if _lp.get("active"):
        out["signals"] = {"suppressed": "low_power_standby",
                          "wake_condition": _lp.get("wake_condition"),
                          "reason": "低功耗待机：不产生持行信号（不加载规则库/不执行自照镜待裁决）"}
    elif _audit_readonly:
        out["signals"] = {
            "suppressed": "audit_readonly",
            "reason": "审计层只读：停止生成强制激活与盲区反馈，仅保留侧压系数计算",
        }
    else:
        _fa = force_activate_candidates()
        out["signals"] = {
            "force_activate": _fa,
            "blind_zone": blind_zone_candidates(),
            "deposition": deposition_signal(),
            "hyperparam_review": hyperparam_review_needed(),
        }
        # [S7-04] 每次信号强制落账（won + 依据），不留空字段
        try:
            out["force_activate_logged"] = log_force_activate(_fa, rnd)
        except Exception:
            out["force_activate_logged"] = 0
        # W11: force_activate is an authority signal consumed by P4+, not a
        # display-only hint. Publish it to engine_state for the next precheck.
        try:
            try:
                from evo.runtime_state import publish_force_activate_signals
            except ImportError:
                from runtime_state import publish_force_activate_signals
            out["force_activate_published"] = publish_force_activate_signals(
                _fa, round_id=rnd
            )
        except Exception as exc:
            out["force_activate_publish_error"] = (
                type(exc).__name__ + ": " + str(exc)
            )[:300]
    # 该省则省：P3(恒常门恢复)期间侧压系数挂起；深侧放(>0.75)每日≤1次降级事件日志（只记录不强制动作）
    p3_active = bool(result.get("constancy_recovery") and
                     (result["constancy_recovery"].get("resumed") or
                      result["constancy_recovery"].get("resume_requested")))
    out["side_pressure"] = side_pressure(suspended=p3_active)
    _sp = out["side_pressure"]
    try:
        try:
            from evo.runtime_state import persist_side_pressure
        except ImportError:
            from runtime_state import persist_side_pressure
        _saved = persist_side_pressure(_sp, round_id=rnd)
        if not _saved.get("ok"):
            out["side_pressure_persist_error"] = str(
                _saved.get("error") or _saved.get("stage") or "W09 write failed"
            )[:300]
    except Exception as exc:
        out["side_pressure_persist_error"] = (
            type(exc).__name__ + ": " + str(exc)
        )[:300]
    if _sp.get("deep_side") and not _sp.get("suspended"):
        _today = datetime.datetime.now().strftime("%Y-%m-%d")
        _st = _holder_state()
        _dse = _st.get("deep_side_events") or {}
        if not isinstance(_dse, dict) or _dse.get("date") != _today:
            _st["deep_side_events"] = {"date": _today, "count": 1,
                                         "coeff": _sp.get("side_pressure"),
                                         "round": rnd,
                                         "ts": datetime.datetime.now().isoformat()}
            _save_holder_state(_st)
            _audit("deep_side_demotion_log",
                   {"date": _today, "coeff": _sp.get("side_pressure"),
                    "daily_cap": 1, "round": rnd})
            out["deep_side_log"] = {"date": _today, "count": 1,
                                      "note": "深侧放(>0.75)：当日降级事件日志已记1次（上限每日1次）"}
        else:
            out["deep_side_log"] = {"date": _today, "count": int(_dse.get("count", 0) or 0),
                                      "skipped": True,
                                      "note": "深侧放(>0.75)：当日已达1次降级事件日志上限，本轮仅提示不重复记录"}
    # 案例原型扫描：守三深度复盘(应急)时执行 → 举一反三迁移申请
    if deep_review_required:
        out["case_prototypes"] = scan_case_prototypes()
    # 沙漏流动模型(L1)：心跳/健康/自动翻转协调（只更新方向状态，不改存储与规则）
    try:
        _flow = shalou_flow_tick(rnd, has_input, out, result)
        if _flow:
            out["flip_auto"] = _flow
    except Exception:
        pass
    # 主动翻转（用户指令：翻转/倒放/正放/侧放/停驻/蓄势）
    try:
        _uf = user_flip(text)
        if _uf.get("options") or _uf.get("reason"):
            out["user_flip_intent"] = {"ok": bool(_uf.get("ok")),
                                       "reason": _uf.get("reason", ""),
                                       "options": _uf.get("options") or []}
        if _uf.get("ok"):
            out["user_flip"] = _uf
            _audit("shalou_flip_user", {"action": _uf.get("action"), "ts": datetime.datetime.now().isoformat()})
    except Exception:
        pass
    _save_json(os.path.join(_state_dir(), "ch10_signals.json"), out)
    return out


# ────────────────────────────────────────────────
# 该留则留：case_prototype 登记/战绩（verify_fix 改毕验 → 连续成功 → 举一反三迁移申请）
# ────────────────────────────────────────────────
def register_case_prototype(scenario_key: str, text: str = "", source: str = "case_prototype") -> dict:
    """case_prototype 幂等登记：uid 由场景键(scenario_key)派生，同场景重复登记只写一次（战绩保留不重置）。
    已存在 → 直接沿用；新增 → 写入 shalou.diegin_integration（沙漏权威存储）。"""
    try:
        from shalou import diegin_integration as _di
    except Exception:
        return {"uid": "", "created": False, "error": "shalou 不可用"}
    _key = str(scenario_key or "").strip()
    if not _key:
        return {"uid": "", "created": False, "error": "空场景键"}
    try:
        _uid = _di.case_uid(str(_key))
        _existing = _di._get_adapter()._ensure_core().get_unit(_uid)
        if _existing is not None:
            return {"uid": _uid, "created": False, "existing": True}
        _stored = str(text or _key)[:2000]
        _uid2 = _di.write_case_prototype(
            _stored, source=source, uid_seed=str(_key),
            metadata={"round": round_now()})
        return {"uid": _uid2 or _uid, "created": True}
    except Exception as _e:
        return {"uid": "", "created": False, "error": str(_e)[:120]}


def record_case_success(uid: str, ok: bool = True, note: str = "") -> dict:
    """case_prototype 战绩记录：成功 → consecutive_success+1；失败 → 清零。
    达阈值(promotable, >=3 连续成功) → 刷新 case_prototype_promotions.json 迁移申请（只写申请，门禁不变）。"""
    try:
        from shalou import diegin_integration as _di
    except Exception:
        return {"found": False, "error": "shalou 不可用"}
    if not uid:
        return {"found": False, "error": "空 uid"}
    try:
        _r = _di.record_case_outcome(
            uid, ok=bool(ok), note=str(note)[:120], round_id=round_now())
        if _r.get("found") and _r.get("promotable"):
            _append_promotion_candidate(uid, _r)
            _audit("case_prototype_promotable",
                   {"uid": uid, "consecutive_success": _r.get("consecutive_success", 0)})
        return _r
    except Exception as _e:
        return {"found": False, "uid": uid, "error": str(_e)[:120]}


def _append_promotion_candidate(uid: str, outcome: dict) -> None:
    """达晋升阈值的 case_prototype → 写入迁移申请文件（重复晋升刷新条目，不重复累积）。"""
    _path = os.path.join(_state_dir(), "case_prototype_promotions.json")
    _cur = _load_json(_path, {})
    if not isinstance(_cur, dict):
        _cur = {}
    _pros = _cur.get("promotions") if isinstance(_cur.get("promotions"), list) else []
    _pros = [x for x in _pros if x.get("uid") != uid]
    _pros.append({"uid": uid,
                  "text": _case_unit_text(uid),
                  "consecutive_success": int(outcome.get("consecutive_success", 0) or 0),
                  "total_success": int(outcome.get("total_success", 0) or 0),
                  "total_fail": int(outcome.get("total_fail", 0) or 0),
                  "request": "原型转规则申请：举一反三按标准流程迁移为候选规则写入 staging",
                  "ts": datetime.datetime.now().isoformat()})
    _cur["ts"] = datetime.datetime.now().isoformat()
    _cur["promotions"] = _pros[-50:]
    _save_json(_path, _cur)


def _case_unit_text(uid: str) -> str:
    try:
        from shalou import diegin_integration as _di
        _u = _di._get_adapter()._ensure_core().get_unit(uid)
        if _u is not None:
            return str(getattr(_u, "text", ""))[:200]
    except Exception:
        pass
    return ""
