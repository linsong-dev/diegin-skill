# -*- coding: utf-8 -*-
"""engine/evo/p1_diag.py - P1 诊断协议配置化（v1.3.1 S8-06 · 报告 I-07）。

问题（报告 I-07 / S-03）：三错锁的 override 在 fix_status=verified 之后仍不放行，把**只读审计整条通道**
锁死；整改条件 = ① 解除条件改为「fix_status=verified 即放行」；② 只读命令开豁免白名单。

本模块把该协议**从散落实现收拢为配置声明**，并给出可复核的诊断读数：
  · 声明处：engine/config/config.toml::[p1_diagnostics]
      override_release_on_fix_verified / readonly_exempt_enabled / readonly_exempt_file / diagnostic_marker
  · 数据真源：var/state/readonly_exempt.json（豁免白名单）、var/state/strikes_db.json（fix_status）、
      var/state/dgen_overrides.json（在效 override 数组）
  · 输出：protocol() 结构化协议；diagnose(error_type) 单类型诊断；emit() 落 var/logs/p1_diag.jsonl

口径：读不到一律给 unknown（不猜、不默认 True）；声明缺失 ⇒ declared=False 且显式列出缺键。
**边界（诚实登记）**：真正执行阻断的是受保护钩子（hooks/*.ps1，仅人工显式修改）。本模块提供引擎侧
同一协议的**可判读真源与诊断**，不改钩子、不替代钩子判据。
"""
from __future__ import annotations

import datetime
import io
import json
import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
_RT = os.path.dirname(os.path.dirname(_HERE))
_STATE = os.path.join(_RT, "var", "state")
_LOGS = os.path.join(_RT, "var", "logs")
CFG = os.path.join(_RT, "engine", "config", "config.toml")
SECTION = "p1_diagnostics"
KEYS = ("override_release_on_fix_verified", "readonly_exempt_enabled",
        "readonly_exempt_file", "diagnostic_marker")
DIAG_LOG = "p1_diag.jsonl"
DIAG_SCHEMA = "p1_diag/1"


def _read(path):
    try:
        return io.open(path, encoding="utf-8-sig").read()
    except Exception:
        return None


def _state_dir() -> str:
    return os.environ.get("DGEN_STATE_DIR") or _STATE


def _coerce(v: str):
    s = str(v).strip().strip('"').strip("'")
    if s.lower() in ("true", "false"):
        return s.lower() == "true"
    m = re.match(r"^-?\d+$", s)
    if m:
        return int(s)
    m = re.match(r"^-?\d+\.\d+$", s)
    if m:
        return float(s)
    return s


def declared() -> dict:
    """读 config.toml::[p1_diagnostics]：返回 {declared, <key>...}。缺键 ⇒ declared=False。"""
    txt = _read(CFG)
    out = {"config_path": CFG, "section": SECTION, "declared": False}
    if txt is None:
        out["read_error"] = "config.toml 读不到"
        out["missing_keys"] = list(KEYS)
        return out
    cur, vals = None, {}
    for line in txt.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            cur = s.strip("[]").strip()
            continue
        if cur != SECTION or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        v = v.split("#", 1)[0].strip()
        if k:
            vals[k] = _coerce(v)
    for k in KEYS:
        out[k] = vals.get(k)
    out["missing_keys"] = [k for k in KEYS if vals.get(k) is None]
    out["declared"] = not out["missing_keys"]
    return out


def whitelist() -> dict:
    """只读豁免白名单读数（真源 var/state/readonly_exempt.json）。读不到 ⇒ known=False（不猜）。"""
    txt = _read(os.path.join(_state_dir(), "readonly_exempt.json"))
    if txt is None:
        return {"known": False, "why": "readonly_exempt.json 读不到"}
    try:
        d = json.loads(txt)
    except Exception as e:
        return {"known": False, "why": "JSON 解析失败: %s" % str(e)[:60]}
    any_ = d.get("match_any") or []
    none_ = d.get("match_none") or []
    return {"known": True, "path": os.path.join(_state_dir(), "readonly_exempt.json"),
            "schema_version": d.get("schema_version"), "match_any": len(any_),
            "match_none": len(none_), "applied_at": (d.get("evaluation") or {}).get("applied_at")}


def _overrides():
    try:
        d = json.loads(_read(os.path.join(_state_dir(), "dgen_overrides.json")) or "[]")
        return d if isinstance(d, list) else []
    except Exception:
        return None


def _strikes():
    try:
        d = json.loads(_read(os.path.join(_state_dir(), "strikes_db.json")) or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def residual_override_types() -> list:
    """在效 override 中，对应错误类型已 fix_status=verified 的类型（I-07 的滞留面）。
    读不到 override 文件 ⇒ 返回 [] 但同记录 override_known=False（不把「读不到」当「没有」）。"""
    ov = _overrides()
    if ov is None:
        return []
    sdb = _strikes()
    out = []
    for e in ov:
        if not isinstance(e, dict):
            continue
        t = e.get("error_type") or e.get("type") or e.get("blocked_type")
        if not t:
            continue
        if str((sdb.get(t) or {}).get("fix_status") or "") == "verified":
            out.append({"error_type": t, "override_id": e.get("id"), "fix_status": "verified"})
    return out


def protocol() -> dict:
    """P1 诊断协议全量读数（配置声明 + 数据真源 + 滞留面）。"""
    d = declared()
    p = {"schema": DIAG_SCHEMA, "ts": datetime.datetime.now().isoformat(), "round": _round(),
         "declared": d, "whitelist": whitelist(),
         "override_known": _overrides() is not None,
         "residual_override_types": residual_override_types()}
    p["effective"] = {
        "release_on_fix_verified": d.get("override_release_on_fix_verified"),
        "readonly_exempt_enabled": d.get("readonly_exempt_enabled"),
        "marker": d.get("diagnostic_marker"),
    }
    return p


def diagnose(error_type: str) -> dict:
    """单错误类型的 P1 诊断行：override 是否仍在、按协议是否应当放行。"""
    d = declared()
    sdb = _strikes()
    ent = sdb.get(error_type) or {}
    ov = _overrides()
    present = None if ov is None else any(
        (str((e or {}).get("error_type") or (e or {}).get("type") or "") == str(error_type)) for e in ov)
    rel = d.get("override_release_on_fix_verified")
    fix = str(ent.get("fix_status") or "") or None
    would = None if (present is None or rel is None) else bool(present and fix == "verified" and rel)
    marker = d.get("diagnostic_marker") or "[P1-DIAG]"
    return {"schema": DIAG_SCHEMA, "marker": marker, "error_type": error_type,
            "fix_status": fix, "status": ent.get("status"), "count": ent.get("count"),
            "override_present": present, "release_on_fix_verified": rel, "would_release": would}


def emit(error_types=None) -> dict:
    """把诊断行落 var/logs/p1_diag.jsonl（CREATE，追加）。默认对 strikes_db 全部类型出诊断。"""
    sdb = _strikes()
    types = list(error_types or sdb.keys())
    rec = {"schema": DIAG_SCHEMA, "ts": datetime.datetime.now().isoformat(), "round": _round(),
           "protocol": protocol(), "rows": [diagnose(t) for t in types]}
    os.makedirs(_LOGS, exist_ok=True)
    io.open(os.path.join(_LOGS, DIAG_LOG), "a", encoding="utf-8").write(
        json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def _round():
    try:
        return int((json.loads(_read(os.path.join(_state_dir(), "self_mirror.json")) or "{}") or {}).get("round") or 0)
    except Exception:
        return 0


if __name__ == "__main__":
    import sys
    mode = sys.argv[1] if len(sys.argv) > 1 else "protocol"
    if mode == "emit":
        print(json.dumps({"emitted_rows": len(emit().get("rows") or []),
                          "log": os.path.join(_LOGS, DIAG_LOG)}, ensure_ascii=False, indent=1))
    elif mode == "row":
        print(json.dumps(diagnose(sys.argv[2] if len(sys.argv) > 2 else ""), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(protocol(), ensure_ascii=False, indent=1))
