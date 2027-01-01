# -*- coding: utf-8 -*-
"""engine/evo/thresholds.py - 阈值/配置的**单一读取入口**（v1.3.1 S6-01 / S6-06）。

口径（用户裁决 S6-01 · I-01）：
  · 唯一生效源 = `var/state/thresholds.json`（持久层），键路径用点号，如 `pending.max_size`。
  · 运行时统一 `get_config("pending.max_size")`；本模块**不保留第二配置键** ——
    默认值与范围只在本文件声明一次，其它模块不得再写字面量。
  · 读不到文件/键 ⇒ 返回 CFG_DEFAULTS 的值（回落值 == 声明值，不允许因读不到而放宽）。

C21 校验（S6-06 · 沙漏 §7.5）：
  · `pending.max_size` ∈ [20, 200]
  · `pending.retention` ≥ 50
  校验只**报告**，不在读路径上静默夹取（夹取会把配置错误藏起来，且改变行为）。
"""
from __future__ import annotations

import io
import json
import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
_RT = os.path.dirname(os.path.dirname(_HERE))          # .../diegin
_STATE = os.path.join(_RT, "var", "state")

# ── 声明（唯一处）：键 → 默认值 ───────────────────────────────
CFG_DEFAULTS = {
    "pending.max_size": 100,          # S6-01/S6-02：待确认队列上限（maxItems）
    "pending.retention": 50,          # S6-06：保留窗（条），C21 要求 ≥ 50
    "pending.overflow_policy": "drop_oldest_lowest_priority",   # S6-03 / I-08
    "mode_residency.hard_cap_rounds": 30,
    "mode_residency.soft_timeout_rounds": 3,
    "mode_residency.normal_exit_max_rounds": 10,
    "nested.max_depth": 3,
    "generalize.similarity_threshold": 0.7,   # S7-06：语义相似度（余弦 [0,1]）阈值真源
    # [v1.3.1 S8-01] 补正：本键在 thresholds.json 里早已生效，却从未在声明表登记
    #   （=「读了却没声明」的镜像）—— S8 起入册。
    "mode_residency.soft_timeout_produced_grace": 0,
    # [v1.3.1 S8-01] 真源收拢：以下两键此前只在 var/state/system_baseline.json 里声明，
    #   代码侧各自硬编默认（explore_cost 回落 3、diegin_self_check 直读基线）⇒ 同一键两个默认值。
    #   S8 起：声明只在本文件一次，消费方一律 get_config；基线退化为「真源读不到时」的回落读数。
    "strikes_max": 5,           # 错误类型数上限（self-check 回归护栏 / explore_cost 罚分分母）
    "empty_shell_max": 27,      # 空壳模式数上限（self-check 回归护栏）
    "cold_start.length": 50,
    "rounds.offline_autonomous_threshold": 10,
    "governor.audit_lock_window": 20,
    "audit.lock_trigger_count": 3,
    "governor.audit_readonly_exit_rounds": 10,
    "zombie.checkpoints": 24,
    "zombie.diagnosis_count": 3,
    "zombie.diagnosis_side_pressure_max": 0.75,
    "zombie.diagnosis_pending_max": 50,
    "zombie.diagnosis_no_p1_rounds": 10,
    "p6.window": 10,
    "p6.range": 0.3,
    "p6.single_round_max": 0.1,
    "p6.defend3_ratio_cap": 0.5,
    "courage.ttl": 5,
    "courage.decay": 0.6,
    "mirror.light_freq": 5,
    "mirror.deep_freq": 10,
    "mirror.min_interval": 3,
    "cold_start.deep_review_freq": 20,
    "defend3.deep_review_freq": 10,
    "verification.retention_rounds": 90,
    "verification.retention_count": 1000,
    "rule.active_layer_rounds": 30,
    "rule.freshness_half_life_rounds": 7,
    "pattern.active_layer_rounds": 30,
    "abstract.staging_ttl_rounds": 30,
    "side.deep_rest_threshold": 0.75,
    "side.readonly_threshold": 0.85,
}

# ── 声明（唯一处）：键 → 合法范围（None 表示该侧不设限）───────
CFG_RANGES = {
    "pending.max_size": (20, 200),
    "pending.retention": (50, None),
    "nested.max_depth": (1, 5),
    "generalize.similarity_threshold": (0.5, 0.95),
    "mode_residency.soft_timeout_produced_grace": (0, 10),   # S8-01
    "strikes_max": (1, 20),           # S8-02
    "empty_shell_max": (0, 200),      # S8-01
    "cold_start.length": (20, 100),
    "rounds.offline_autonomous_threshold": (1, 100),
    "governor.audit_lock_window": (5, 100),
    "audit.lock_trigger_count": (1, 20),
    "governor.audit_readonly_exit_rounds": (3, 50),
    "zombie.checkpoints": (1, 100),
    "zombie.diagnosis_count": (1, 10),
    "zombie.diagnosis_pending_max": (1, 500),
    "zombie.diagnosis_no_p1_rounds": (1, 100),
    "p6.window": (5, 30),
    "p6.range": (0.1, 0.5),
    "p6.single_round_max": (0.05, 0.2),
    "p6.defend3_ratio_cap": (0.3, 0.7),
    "courage.ttl": (3, 10),
    "courage.decay": (0.3, 0.8),
    "mirror.light_freq": (3, 20),
    "mirror.deep_freq": (5, 50),
    "mirror.min_interval": (1, 10),
    "cold_start.deep_review_freq": (10, 50),
    "defend3.deep_review_freq": (5, 50),
    "verification.retention_rounds": (50, 200),
    "verification.retention_count": (500, 5000),
    "rule.active_layer_rounds": (10, 60),
    "rule.freshness_half_life_rounds": (3, 30),
    "pattern.active_layer_rounds": (10, 60),
    "abstract.staging_ttl_rounds": (10, 60),
    "side.deep_rest_threshold": (0.6, 0.9),
    "side.readonly_threshold": (0.7, 0.95),
}

# ── C21 单条规则（沙漏 §7.5）─────────────────────────────────
C21_MIN_MAX_SIZE = 20
C21_MIN_RETENTION = 50

# 允许的键前缀白名单：用于 C-21b「不得建立第二配置键」的静态对账
ALLOWED_KEYS = tuple(CFG_DEFAULTS.keys())

# ── 登记性元数据（非阈值）：S5-00 起在 thresholds.json 里留痕的读数与口径说明 ──
#   [v1.3.1 S8-04] 显式声明，避免配置校验把「登记性元数据」误判为**第二真源**（假红）。
KNOWN_META_KEYS = (
    "schema", "created_at", "created_round", "created_by", "purpose", "updated_at",
    "updated_by", "mirrors", "strikes_max_semantics", "mode_residency_hard_cap_resets",
    "hard_cap_resets_legacy",
    # 块内说明性元数据（键路径与文件内一致；S8-04 显式登记，避免假红）
    "pending.schema", "pending.note", "pending.range",
    "generalize.note", "generalize.range",
)
KNOWN_META_BLOCKS = (
    "mode_residency_counting_rule",
    "runtime_value_exceptions",
)   # 整块为口径说明/运行值例外（其叶子键按块放行）


def _state_dir() -> str:
    return os.environ.get("DGEN_STATE_DIR") or _STATE


def _load_thresholds() -> dict:
    try:
        return json.load(io.open(os.path.join(_state_dir(), "thresholds.json"), encoding="utf-8-sig")) or {}
    except Exception:
        return {}


def get_config(key_path: str, default=None, doc: dict = None):
    """按点号路径取配置值。未命中 ⇒ CFG_DEFAULTS 的声明值 ⇒ 调用方 default。"""
    kp = str(key_path or "").strip().strip(".")
    if not kp:
        return default
    d = doc if isinstance(doc, dict) else _load_thresholds()
    parts = [x for x in kp.split(".") if x]
    cur = d
    for k in parts:
        if isinstance(cur, dict) and k in cur:
            cur = cur[k]
        else:
            cur = None
            break
    if cur is not None:
        return cur
    if kp in CFG_DEFAULTS:
        return CFG_DEFAULTS[kp]
    return default


def get_config_int(key_path: str, default=None):
    """整数取值；非法（非整数/布尔）⇒ 回落声明默认值。"""
    v = get_config(key_path, default)
    try:
        if isinstance(v, bool):
            raise ValueError("bool")
        return int(v)
    except Exception:
        return CFG_DEFAULTS.get(str(key_path).strip(), default)


def config_source(key_path: str) -> str:
    """该键当前取值的来源：thresholds.json / defaults。"""
    d = _load_thresholds()
    parts = [x for x in str(key_path or "").strip().strip(".").split(".") if x]
    cur = d
    for k in parts:
        if isinstance(cur, dict) and k in cur:
            cur = cur[k]
        else:
            cur = None
            break
    return "thresholds.json" if cur is not None else "defaults"


def validate_c21() -> dict:
    """S6-06 · C21 校验：pending.max_size ≥ 20 且 pending.retention ≥ 50（含范围检查）。"""
    d = _load_thresholds()
    checks = []
    ok = True

    ms = get_config("pending.max_size", doc=d)
    try:
        ms_i = int(ms)
    except Exception:
        ms_i = None
    c1 = (ms_i is not None and ms_i >= C21_MIN_MAX_SIZE)
    lo, hi = CFG_RANGES["pending.max_size"]
    c1b = (ms_i is not None and (lo is None or ms_i >= lo) and (hi is None or ms_i <= hi))
    checks.append({"key": "pending.max_size", "value": ms, "min": C21_MIN_MAX_SIZE,
                   "range": [lo, hi], "pass": bool(c1 and c1b),
                   "why": "S6-06 C21：pending.max_size ≥ 20 且 20–200"})
    ok = ok and c1 and c1b

    rt = get_config("pending.retention", doc=d)
    try:
        rt_i = int(rt)
    except Exception:
        rt_i = None
    c2 = (rt_i is not None and rt_i >= C21_MIN_RETENTION)
    checks.append({"key": "pending.retention", "value": rt, "min": C21_MIN_RETENTION,
                   "pass": bool(c2), "why": "S6-06 C21：pending.retention ≥ 50"})
    ok = ok and c2

    return {"check": "C21", "pass": bool(ok), "checks": checks,
            "source": "var/state/thresholds.json",
            "policy": "校验只报告，不静默夹取（夹取会隐藏配置错误）"}


_DEF_PAT = re.compile(r"(?:^|\s)(?:[A-Z0-9_]*PENDING[A-Z0-9_]*|pending_(?:max_size|limit))\s*[:=]\s*\d+")


def duplicate_key_scan() -> dict:
    """C-21b：静态对账 —— 除本模块外，是否还有第二处配置键字面量定义。

    只扫扫描得到的可疑字面量，不做修复（报告用）。
    """
    hits = []
    root = os.path.join(_RT, "engine")
    for dirpath, _dirs, files in os.walk(root):
        if os.sep + ".venv" in dirpath or os.sep + "__pycache__" in dirpath:
            continue
        for fn in files:
            if not fn.endswith(".py"):
                continue
            fp = os.path.join(dirpath, fn)
            if os.path.abspath(fp) == os.path.abspath(__file__):
                continue
            try:
                for i, line in enumerate(io.open(fp, encoding="utf-8", errors="replace"), 1):
                    s = line.strip()
                    if s.startswith("#"):
                        continue
                    # 只认「对 pending 上限的**字面量定义**」：
                    #   FOO_PENDING_MAX = 100 / pending_max_size: 100 / pending_max_size = 100
                    #   纯读取（get_config("pending.max_size")）不算第二处定义。
                    if _DEF_PAT.search(s):
                        hits.append({"file": os.path.relpath(fp, _RT).replace(os.sep, "/"),
                                     "line": i, "text": s[:120]})
            except Exception:
                continue
    return {"check": "C-21b", "pass": not hits, "hits": hits,
            "note": "S6-01：pending.max_size 只允许 thresholds.py 声明一次；其它模块一律走 get_config"}


def validate_strikes() -> dict:
    """S8-02 校准：`strikes_max` 的语义 = **错误类型数上限**（不是「单类连续次数」）。

    依据：diegin_self_check 用 `len(strikes_db)` 与之比对（类型数），explore_cost 用「活跃类型数」当分子。
    两者同族（都数**类型**），此前却各有默认值（直读基线 5 / 硬编回落 3）⇒ 本函数把它钉在单一语义上，
    并逐类对账（类型、当前窗口 count、lifetime_count、状态）。超限 ⇒ pass=False：**要么修数据，
    要么按完整对账流程重定上限**（先对账再动数字），不得直接改数字让红灯变绿。
    """
    d = _load_thresholds()
    mx = get_config("strikes_max", doc=d)
    try:
        mx_i = int(mx)
    except Exception:
        mx_i = None
    lo, hi = CFG_RANGES["strikes_max"]
    in_range = (mx_i is not None and (lo is None or mx_i >= lo) and (hi is None or mx_i <= hi))
    types = []
    err = None
    try:
        db = json.load(io.open(os.path.join(_state_dir(), "strikes_db.json"), encoding="utf-8"))
        if isinstance(db, dict):
            for k, v in db.items():
                v = v if isinstance(v, dict) else {}
                types.append({"error_type": k, "count": v.get("count"),
                              "lifetime_count": v.get("lifetime_count"),
                              "status": v.get("status"), "fix_status": v.get("fix_status")})
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, str(e)[:60])
    within = (mx_i is not None and len(types) <= mx_i)
    return {"check": "S8-02", "semantics": "错误类型数上限", "strikes_max": mx,
            "source": config_source("strikes_max"), "range": [lo, hi], "in_range": bool(in_range),
            "types_count": len(types), "within_max": bool(within), "types": types,
            "read_error": err,
            "pass": bool(mx_i is not None and in_range and within and not err)}


def validate_parity() -> dict:
    """S8-01 真源收拢校验：thresholds.json（真源）vs 各消费方声明（基线 / 代码常量）。

    只报告不修复：不一致 ⇒ pass=False（要么改消费方读真源，要么走对账流程同步真源）。
    """
    import sys as _sys
    d = _load_thresholds()
    items = []

    def _cmp(key, truth, other, ref):
        m = (truth == other) if (truth is not None and other is not None) else None
        items.append({"key": key, "truth": truth, "consumer": other, "consumer_ref": ref, "match": m})

    bl = {}
    try:
        bl = json.load(io.open(os.path.join(_state_dir(), "system_baseline.json"), encoding="utf-8-sig")) or {}
    except Exception:
        bl = {}
    _cmp("strikes_max", get_config("strikes_max", doc=d), bl.get("strikes_max"),
         "var/state/system_baseline.json")
    _cmp("empty_shell_max", get_config("empty_shell_max", doc=d), bl.get("empty_shell_max"),
         "var/state/system_baseline.json")
    mnd = None
    try:
        import importlib as _il
        if _HERE not in _sys.path:
            _sys.path.insert(0, _HERE)
        mnd = getattr(_il.import_module("constancy"), "MAX_NEST_DEPTH", None)
    except Exception:
        mnd = None
    _cmp("nested.max_depth", get_config("nested.max_depth", doc=d), mnd,
         "engine/evo/constancy.py::MAX_NEST_DEPTH")
    mism = [i for i in items if i["match"] is False]
    return {"check": "S8-01", "truth": "var/state/thresholds.json", "items": items,
            "mismatches": mism, "pass": not mism,
            "note": "consumer=None ⇒ 该侧读不到，不下结论（不判红也不判绿）"}


if __name__ == "__main__":
    import sys
    _k = sys.argv[1] if len(sys.argv) > 1 else ""
    if _k == "c21":
        print(json.dumps(validate_c21(), ensure_ascii=False, indent=2))
    elif _k == "dupes":
        print(json.dumps(duplicate_key_scan(), ensure_ascii=False, indent=2))
    elif _k == "strikes":
        print(json.dumps(validate_strikes(), ensure_ascii=False, indent=2))
    elif _k == "parity":
        print(json.dumps(validate_parity(), ensure_ascii=False, indent=2))
    else:
        print(json.dumps({k: get_config(k) for k in CFG_DEFAULTS}, ensure_ascii=False, indent=2))
