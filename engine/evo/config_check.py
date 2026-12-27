# -*- coding: utf-8 -*-
"""engine/evo/config_check.py - 配置校验 C01–C31 + 配置审计（v1.3.1 S8-04 / S8-05）。

口径：
  · 校验对象 = **配置面**：engine/config/config.toml、var/state/thresholds.json、
    var/state/readonly_exempt.json、var/state/dgen_enforcement_mode.json、
    var/state/dgen_circuit_breaker.json，以及它们的**消费方声明**
    （engine/evo/thresholds.py::CFG_DEFAULTS/CFG_RANGES、constancy.MAX_NEST_DEPTH、源码库模板）。
  · 三态判据：PASS / FAIL / UNKNOWN。**读不到 = 不可判（UNKNOWN），不是通过**——
    「读不到当没有」是本仓反复出现的缺陷，配置面尤其不能这样。
  · 只报告：不写配置、不静默夹取（夹取会把配置错误藏起来，且改变行为）。
  · C31 = 汇总项：任一 FAIL ⇒ FAIL；无 FAIL 而有 UNKNOWN ⇒ PASS 并附 unknown 清单。
S8-05 配置审计：
  · `audit`：本轮各配置文件 sha256 + 校验摘要落 var/logs/config_audit.jsonl（CREATE，追加）。
  · 文件台账是逐次配置面快照主账；首次基线、文件哈希变化或校验失败/UNKNOWN
    另发 W13 `config_changed` / `config_validation_failed`，并把 `event_seq`
    回写到同一条文件台账。稳态无变化不刷 W13 事件。
  · `drift`：与台账末条比对，报出新增/改动的文件（只报告不修复）。
用法：python engine/evo/config_check.py [check|audit|drift]
"""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_RT = os.path.dirname(os.path.dirname(_HERE))
_STATE = os.path.join(_RT, "var", "state")
_LOGS = os.path.join(_RT, "var", "logs")
def _resolve_src_repo():
    configured = os.environ.get("DGEN_SRC_ROOT")
    if configured:
        return os.path.abspath(configured)
    codex_home = os.path.abspath(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"))
    project_root = os.path.dirname(os.path.dirname(codex_home))
    return os.path.join(project_root, "开发", "本地源码库", "Diegin")


SRC_REPO = _resolve_src_repo()

CFG = os.path.join(_RT, "engine", "config", "config.toml")
SRC_CFG = os.path.join(SRC_REPO, "engine", "config", "config.toml")
TH = os.path.join(_STATE, "thresholds.json")
RO = os.path.join(_STATE, "readonly_exempt.json")
EM = os.path.join(_STATE, "dgen_enforcement_mode.json")
CB = os.path.join(_STATE, "dgen_circuit_breaker.json")
OV = os.path.join(_STATE, "dgen_overrides.json")
PQ = os.path.join(_STATE, "pending_queue.json")
AUDIT_LOG = os.path.join(_LOGS, "config_audit.jsonl")
AUDIT_SCHEMA = "config_audit/1"

MODE_DOMAIN = ("enforce", "audit", "bypass")
CIRCUIT_DOMAIN = ("open", "closed", "half_open")
P1_KEYS = ("override_release_on_fix_verified", "readonly_exempt_enabled",
           "readonly_exempt_file", "diagnostic_marker")
# 轮次键无同名日历退化键的**豁免集**（声明性：轮次口径本身即唯一口径）
ROUNDS_NO_DAYS = ("quarterly_falsification_rounds", "failure_ttl_rounds", "archived_retention_rounds")


def _state_dir() -> str:
    return os.environ.get("DGEN_STATE_DIR") or _STATE


def _read(path):
    try:
        return io.open(path, encoding="utf-8-sig").read()
    except Exception:
        return None


def _sha16(path):
    try:
        return hashlib.sha256(io.open(path, "rb").read()).hexdigest()[:16]
    except Exception:
        return None


def _cfg_keys(text):
    """(段落, 键) 列表 —— 键行 = `^\\s*key\\s*=`（注释里的同名子串不算声明）。"""
    out, sec = [], ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            sec = s.strip("[]").strip()
            continue
        if s.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z_][\w.-]*)\s*=", s)
        if m:
            out.append((sec, m.group(1)))
    return out


def _leaf_keys(d, prefix=""):
    out = []
    if isinstance(d, dict):
        for k, v in d.items():
            out.extend(_leaf_keys(v, prefix + str(k) + "."))
    else:
        out.append(prefix.rstrip("."))
    return out


def _g(d, path, default=None):
    cur = d
    for p in str(path).split("."):
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        else:
            return default
    return cur


def _num(v):
    try:
        if isinstance(v, bool) or v is None:
            return None
        return float(v)
    except Exception:
        return None


def checks():
    """跑 C01–C31，返回 {id: {title,status,detail,evidence}}。"""
    r = {}

    def put(cid, title, status, detail="", evidence=None):
        r[cid] = {"id": cid, "title": title, "status": status, "detail": detail,
                  "evidence": evidence}

    # ── config 面 ──────────────────────────────────────────────
    cfg_txt = _read(CFG)
    if cfg_txt is None:
        put("C01", "config.toml 可解析", "UNKNOWN", "文件读不到: %s" % CFG)
        kv = []
    else:
        kv = _cfg_keys(cfg_txt)
        put("C01", "config.toml 可解析（键集非空）", "PASS" if len(kv) >= 20 else "FAIL",
            "keys=%d sections=%d" % (len(kv), len({s for s, _ in kv})))
    dup = [k for k in {k for _s, k in kv} if [x for _s, x in kv].count(k) > 1]
    put("C02", "config.toml 无重复键", "FAIL" if dup else "PASS", "duplicates=%s" % (dup or "none"))
    src_txt = _read(SRC_CFG)
    if src_txt is None:
        put("C03", "运行体键集 ⊇ 源码库模板", "UNKNOWN", "源码库模板读不到（不可判）")
    else:
        miss = sorted({k for _s, k in _cfg_keys(src_txt)} - {k for _s, k in kv})
        put("C03", "运行体键集 ⊇ 源码库模板（缺键=静默回落）",
            "FAIL" if miss else "PASS", "missing=%s" % (miss or "none"))
    bom_crlf = None
    try:
        b = io.open(CFG, "rb").read()
        bom_crlf = {"bom": b[:3] == b"\xef\xbb\xbf", "crlf": b"\r\n" in b}
    except Exception:
        pass
    if bom_crlf is None:
        put("C22", "config.toml 编码/行尾规范", "UNKNOWN", "不可读")
    else:
        ok = (not bom_crlf["bom"]) and (not bom_crlf["crlf"])
        put("C22", "config.toml 编码/行尾规范（UTF-8 无 BOM + LF）",
            "PASS" if ok else "FAIL", json.dumps(bom_crlf))

    # 日历退化键成对（轮次优先，日历退化）
    days = sorted({k for _s, k in kv if k.endswith("_days")})
    rounds = {k for _s, k in kv if k.endswith("_rounds")}

    def _rounds_counterpart(k):
        """日历键 → 同名轮次键：`X_age_days` → `X_rounds`；其余 `X_days` → `X_rounds`。"""
        base = k[:-9] if k.endswith("_age_days") else k[:-5]
        return base + "_rounds"

    def _days_counterpart(k):
        base = k[:-7]
        for cand in (base + "_age_days", base + "_days"):
            if cand in {x for _s, x in kv}:
                return cand
        return None

    # C16/C17 are defined by the v1.3.5 configuration contract below.
    # The former *_days/_rounds pairing checks were the obsolete C16/C17.

    # 配置目录清理面
    try:
        cfgd = os.path.join(_RT, "engine", "config")
        junk = [f for f in os.listdir(cfgd) if (".bak" in f or ".tmp" in f or f.endswith("~"))]
        put("C26", "engine/config 无 .bak/.tmp 残留", "FAIL" if junk else "PASS", "junk=%s" % (junk or "none"))
    except Exception as e:
        put("C26", "engine/config 无 .bak/.tmp 残留", "UNKNOWN", "不可列目录: %s" % type(e).__name__)

    # ── thresholds 面 ─────────────────────────────────────────
    th_txt = _read(TH)
    th = {}
    if th_txt is None:
        put("C04", "thresholds.json 可解析", "UNKNOWN", "读不到: %s" % TH)
    else:
        try:
            th = json.loads(th_txt)
            ok = isinstance(th, dict) and bool(th.get("schema")) and bool(th.get("updated_by"))
            put("C04", "thresholds.json 可解析且含元字段（schema/updated_by）",
                "PASS" if ok else "FAIL", "keys=%d schema=%s" % (len(th), th.get("schema")))
        except Exception as e:
            put("C04", "thresholds.json 可解析", "FAIL", "json: %s" % str(e)[:60])
    try:
        if _HERE not in sys.path:
            sys.path.insert(0, _HERE)
        import thresholds as _thm
        decl_keys = set(_thm.CFG_DEFAULTS.keys())
        meta_keys = set(getattr(_thm, "KNOWN_META_KEYS", ()))
        meta_blocks = tuple(getattr(_thm, "KNOWN_META_BLOCKS", ()))
        extra = [k for k in _leaf_keys(th) if k not in decl_keys and k not in meta_keys
                 and k.split(".")[0] not in meta_keys
                 and not any(k == b or k.startswith(b + ".") for b in meta_blocks)]
        put("C05", "thresholds.json 无未声明键（第二真源检测）",
            "FAIL" if extra else "PASS", "undeclared=%s" % (extra[:8] or "none"))
        missing = sorted(k for k in decl_keys if _g(th, k) is None)
        put("C06", "声明键全部落地（缺 = 静默用默认）",
            "FAIL" if missing else "PASS", "declared=%d missing=%s" % (len(decl_keys), missing or "none"))
        rng = {
            "C07": ("pending.max_size", _thm.CFG_RANGES["pending.max_size"], True),
            "C10": ("strikes_max", _thm.CFG_RANGES["strikes_max"], True),
            "C11": ("empty_shell_max", _thm.CFG_RANGES["empty_shell_max"], True),
        }
        for cid, (key, (lo, hi), needfile) in rng.items():
            v = _num(_thm.get_config(key))
            ok_r = (v is not None and (lo is None or v >= lo) and (hi is None or v <= hi))
            in_file = _g(th, key) is not None
            st = "FAIL" if (not ok_r or (needfile and not in_file)) else "PASS"
            put(cid, "%s 取值范围/落地" % key, st,
                "value=%s range=[%s,%s] in_file=%s" % (v, lo, hi, in_file))
        rt_v = _num(_thm.get_config("pending.retention"))
        put("C08", "pending.retention ≥ 50", "PASS" if (rt_v is not None and rt_v >= 50) else "FAIL",
            "value=%s" % rt_v)
        mnd = _g(th, "nested.max_depth")
        put("C09", "nested.max_depth ∈ [1,5]", "PASS" if (_num(mnd) is not None and 1 <= _num(mnd) <= 5) else "FAIL",
            "value=%s" % mnd)
        hc = _num(_g(th, "mode_residency.hard_cap_rounds"))
        stv = _num(_g(th, "mode_residency.soft_timeout_rounds"))
        put("C12", "mode_residency.hard_cap_rounds > soft_timeout_rounds",
            "PASS" if (hc is not None and stv is not None and hc > stv) else "FAIL",
            "hard=%s soft=%s" % (hc, stv))
        ne = _num(_g(th, "mode_residency.normal_exit_max_rounds"))
        put("C13", "normal_exit_max_rounds ≤ hard_cap_rounds",
            "PASS" if (ne is not None and hc is not None and ne <= hc) else "FAIL", "normal=%s hard=%s" % (ne, hc))
        gv = _num(_thm.get_config("generalize.similarity_threshold"))
        put("C14", "generalize.similarity_threshold ∈ (0.5,0.95)",
            "PASS" if (gv is not None and 0.5 < gv < 0.95) else "FAIL", "value=%s" % gv)
        ds = _thm.duplicate_key_scan()
        put("C15", "pending 键只在 thresholds.py 声明一次（无第二处字面量）",
            "PASS" if ds.get("pass") else "FAIL", "hits=%d" % len(ds.get("hits") or []))
        par = _thm.validate_parity()
        put("C20", "真源 vs 消费方一致（parity）",
            "PASS" if par.get("pass") else "FAIL",
            "mismatches=%s" % (par.get("mismatches") or "none"))
        p6_window = _num(_thm.get_config("p6.window"))
        mirror_min = _num(_thm.get_config("mirror.min_interval"))
        put(
            "C16",
            "p6.window >= mirror.min_interval",
            "PASS" if (
                p6_window is not None
                and mirror_min is not None
                and p6_window >= mirror_min
            ) else "FAIL",
            "p6.window=%s mirror.min_interval=%s"
            % (p6_window, mirror_min),
        )
        courage_ttl = _num(_thm.get_config("courage.ttl"))
        courage_decay = _num(_thm.get_config("courage.decay"))
        put(
            "C17",
            "courage.ttl >= 3 且 courage.decay ∈ (0,1)",
            "PASS" if (
                courage_ttl is not None
                and courage_ttl >= 3
                and courage_decay is not None
                and 0 < courage_decay < 1
            ) else "FAIL",
            "courage.ttl=%s courage.decay=%s"
            % (courage_ttl, courage_decay),
        )
        unit_bad = [
            k for k in _leaf_keys(th)
            if k.endswith(("_days", "_hours", "_minutes", "_seconds"))
        ]
        put(
            "C32b",
            "配置中心键均已声明且单位合规",
            "PASS" if not extra and not unit_bad else "FAIL",
            "undeclared=%s invalid_units=%s"
            % (extra[:8] or "none", unit_bad[:8] or "none"),
        )
    except Exception as e:
        for cid, t in (("C05", "thresholds 未声明键检测"), ("C06", "声明键落地"), ("C07", "pending.max_size 范围"),
                       ("C08", "pending.retention"), ("C09", "nested.max_depth"), ("C10", "strikes_max 范围"),
                       ("C11", "empty_shell_max 范围"), ("C12", "驻留硬上限>软超时"), ("C13", "正常退出≤硬上限"),
                       ("C14", "相似度阈值范围"), ("C15", "第二处键字面量"), ("C20", "真源一致性"),
                       ("C16", "p6.window 与 mirror.min_interval"), ("C17", "courage 参数"),
                       ("C32b", "配置中心键定义与单位")):
            put(cid, t, "UNKNOWN", "thresholds 校验异常: %s" % type(e).__name__)

    # ── 豁免/模式/熔断/载体 面 ────────────────────────────────
    ro = None
    try:
        ro = json.loads(_read(RO) or "")
    except Exception:
        ro = None
    if not isinstance(ro, dict):
        put("C18", "readonly_exempt.json 可读且两侧非空", "UNKNOWN", "读不到或非 JSON 对象")
        put("C19", "豁免表声明完整（schema + applied_at 三处）", "UNKNOWN", "同 C18")
    else:
        a, n = ro.get("match_any"), ro.get("match_none")
        ok = isinstance(a, list) and isinstance(n, list) and len(a) > 0 and len(n) > 0
        put("C18", "readonly_exempt.json 可读且两侧非空", "PASS" if ok else "FAIL",
            "match_any=%d match_none=%d" % (len(a or []), len(n or [])))
        ap = (ro.get("evaluation") or {}).get("applied_at") or []
        need = {"pre_tool:override_block", "post_tool:strike_record", "error_detector:classify"}
        put("C19", "豁免表声明完整（schema_version + applied_at 覆盖三处）",
            "PASS" if (ro.get("schema_version") and need <= set(ap)) else "FAIL",
            "schema=%s applied_at=%s" % (ro.get("schema_version"), ap))

    em = None
    try:
        em = json.loads(_read(EM) or "")
    except Exception:
        em = None
    if not isinstance(em, dict):
        put("C23", "enforcement mode 取值在域内", "UNKNOWN", "读不到")
        put("C24", "available_modes ⊆ 域且非空", "UNKNOWN", "读不到")
    else:
        put("C23", "enforcement mode 取值在域内", "PASS" if em.get("mode") in MODE_DOMAIN else "FAIL",
            "mode=%s" % em.get("mode"))
        am = em.get("available_modes") or []
        ok = bool(am) and set(am) <= set(MODE_DOMAIN)
        put("C24", "available_modes ⊆ 域且非空", "PASS" if ok else "FAIL", "available=%s" % am)

    cb = None
    try:
        cb = json.loads(_read(CB) or "")
    except Exception:
        cb = None
    if not isinstance(cb, dict):
        put("C25", "circuit_breaker 状态在域内", "UNKNOWN", "读不到")
    else:
        put("C25", "circuit_breaker 状态在域内", "PASS" if cb.get("circuit") in CIRCUIT_DOMAIN else "FAIL",
            "circuit=%s" % cb.get("circuit"))

    try:
        pq = json.loads(_read(PQ) or "")
        ok = isinstance(pq, dict) and pq.get("schema_version") == "pending_queue/1" and pq.get("max_size") is not None
        put("C21", "pending 载体落地且 schema 一致", "PASS" if ok else "FAIL",
            "exists=True schema=%s max_size=%s" % (pq.get("schema_version"), pq.get("max_size")))
    except Exception:
        put("C21", "pending 载体落地且 schema 一致", "FAIL", "缺文件或不可解析: %s" % PQ)

    try:
        junk = [f for f in os.listdir(_state_dir()) if "c1tmp" in f]
        put("C27", "var/state 无 *c1tmp* 残留", "FAIL" if junk else "PASS", "junk=%s" % (junk or "none"))
    except Exception as e:
        put("C27", "var/state 无 *c1tmp* 残留", "UNKNOWN", type(e).__name__)

    # ── P1 诊断协议（S8-06 / I-07） ────────────────────────────
    p1 = {}
    try:
        if _HERE not in sys.path:
            sys.path.insert(0, _HERE)
        import p1_diag as _p1
        p1 = _p1.protocol()
    except Exception as e:
        put("C28", "P1 诊断协议声明齐备", "UNKNOWN", "p1_diag 不可用: %s" % type(e).__name__)
        put("C29", "P1 协议与实况一致（verified ⇒ 不再阻断）", "UNKNOWN", "同 C28")
    else:
        miss = [k for k in P1_KEYS if p1.get("declared", {}).get(k) is None]
        put("C28", "P1 诊断协议声明齐备（config.toml::[p1_diagnostics]）",
            "FAIL" if miss else ("PASS" if p1.get("declared", {}).get("declared") else "FAIL"),
            "missing=%s source=%s" % (miss or "none", p1.get("config_path")))
        resid = p1.get("residual_override_types") or []
        rel = p1.get("declared", {}).get("override_release_on_fix_verified")
        st = "PASS" if (not resid or rel) else "FAIL"
        put("C29", "P1 协议与实况一致（fix_status=verified ⇒ 不再阻断）", st,
            "residual_override_types=%s release_on_verified=%s" % (resid or "none", rel))

    try:
        last = None
        for line in io.open(AUDIT_LOG, encoding="utf-8"):
            if line.strip():
                last = line
        if last is None:
            put("C30", "配置审计台账在场（末条 schema 正确）", "FAIL", "台账为空: %s" % AUDIT_LOG)
        else:
            rec = json.loads(last)
            ok = rec.get("schema") == AUDIT_SCHEMA and isinstance(rec.get("files"), dict)
            put("C30", "配置审计台账在场（末条 schema 正确）", "PASS" if ok else "FAIL",
                "schema=%s files=%d" % (rec.get("schema"), len(rec.get("files") or {})))
    except Exception as e:
        put("C30", "配置审计台账在场（末条 schema 正确）", "FAIL", "不可读: %s" % type(e).__name__)

    bad_time = [
        "%s.%s" % (sec, key) if sec else key
        for sec, key in kv
        if key.endswith(("_days", "_hours", "_minutes", "_seconds"))
    ]
    put(
        "C32a",
        "禁止 *_days/*_hours/*_minutes/*_seconds 运行键",
        "FAIL" if bad_time else "PASS",
        "bad=%s" % (bad_time or "none"),
    )

    order = ["C%02d" % i for i in range(1, 31)] + ["C32a", "C32b"]
    fails = [c for c in order if r.get(c, {}).get("status") == "FAIL"]
    unk = [c for c in order if r.get(c, {}).get("status") == "UNKNOWN"]
    st31 = "FAIL" if fails else "PASS"
    put("C31", "汇总（C01–C30 + C32a/C32b）", st31,
        "FAIL=%d UNKNOWN=%d" % (len(fails), len(unk)),
        {"fails": fails, "unknown": unk})
    return r


def summarize(r=None):
    r = r or checks()
    order = ["C%02d" % i for i in range(1, 32)] + ["C32a", "C32b"]
    cnt = {"PASS": 0, "FAIL": 0, "UNKNOWN": 0}
    for c in order:
        cnt[r.get(c, {}).get("status", "UNKNOWN")] += 1
    return {"schema": "config_check/1", "ts": datetime.datetime.now().isoformat(),
            "round": _round(), "summary": cnt, "verdict": r.get("C31", {}).get("status"),
            "checks": {c: r.get(c) for c in order}}


def _round():
    try:
        return int((json.loads(_read(os.path.join(_state_dir(), "self_mirror.json")) or "{}") or {}).get("round") or 0)
    except Exception:
        return 0


def _config_files():
    return {"engine/config/config.toml": CFG, "var/state/thresholds.json": TH,
            "var/state/readonly_exempt.json": RO, "var/state/dgen_enforcement_mode.json": EM,
            "var/state/dgen_circuit_breaker.json": CB, "var/state/pending_queue.json": PQ}


def _last_audit_record():
    last = None
    try:
        for line in io.open(AUDIT_LOG, encoding="utf-8"):
            if line.strip():
                last = json.loads(line)
    except Exception:
        last = None
    return last if isinstance(last, dict) else None


def _default_config_w13(event_type, **kwargs):
    try:
        from audit_v131 import write_audit
    except ImportError:
        from evo.audit_v131 import write_audit
    return write_audit(event_type, **kwargs)


def audit(write=True, audit_fn=None):
    """S8-05：配置审计（哈希 + 校验摘要）。默认追写台账；write=False 只算不写。"""
    files = {k: {"sha16": _sha16(v), "exists": os.path.isfile(v)} for k, v in _config_files().items()}
    s = summarize()
    rec = {"schema": AUDIT_SCHEMA, "ts": datetime.datetime.now().isoformat(), "round": s["round"],
           "files": files, "summary": s["summary"], "verdict": s["verdict"],
           "fails": s["checks"]["C31"]["evidence"]["fails"],
           "unknown": s["checks"]["C31"]["evidence"]["unknown"]}
    if write:
        previous = _last_audit_record()
        previous_files = (
            previous.get("files") if isinstance(previous, dict) else {}
        ) or {}
        changed = [
            path for path, item in files.items()
            if path in previous_files
            and previous_files[path].get("sha16") != item.get("sha16")
        ]
        added = [path for path in files if path not in previous_files]
        failed = bool(
            rec.get("fails")
            or rec.get("unknown")
            or str(rec.get("verdict") or "").upper() != "PASS"
        )
        event_type = None
        event_reason = ""
        severity = "info"
        if failed:
            event_type = "config_validation_failed"
            event_reason = "configuration validation has FAIL or UNKNOWN findings"
            severity = "error" if rec.get("fails") else "warn"
        elif previous is None:
            event_type = "config_changed"
            event_reason = "initial configuration audit baseline"
        elif changed or added:
            event_type = "config_changed"
            event_reason = "configuration file hashes changed"
        elif previous is not None and previous.get("event_seq") is None:
            event_type = "config_changed"
            event_reason = "W13 linkage baseline for pre-link configuration audit ledger"
        w13 = {
            "event_type": event_type,
            "event_seq": None,
            "status": "not_applicable_no_state_change",
        }
        if event_type:
            signature = hashlib.sha256(
                json.dumps(files, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()[:16]
            try:
                ack = (audit_fn or _default_config_w13)(
                    event_type,
                    source="config_check",
                    target="config_surface",
                    round_id=rec.get("round"),
                    severity=severity,
                    client_request_id="config_audit:%s:%s:%s"
                    % (rec.get("round"), signature, event_type),
                    extra={
                        "reason": event_reason,
                        "verdict": rec.get("verdict"),
                        "changed": changed,
                        "added": added,
                        "fails": rec.get("fails") or [],
                        "unknown": rec.get("unknown") or [],
                        "files": files,
                    },
                ) or {}
            except Exception as exc:
                ack = {
                    "ack": False,
                    "error_code": type(exc).__name__,
                }
            w13 = {
                "event_type": event_type,
                "event_seq": ack.get("event_seq"),
                "status": "written" if ack.get("ack") else "failed",
                "ack": ack,
            }
        rec["event_type"] = event_type
        rec["event_seq"] = w13.get("event_seq")
        rec["w13"] = w13
        os.makedirs(_LOGS, exist_ok=True)
        io.open(AUDIT_LOG, "a", encoding="utf-8").write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def drift():
    """与台账末条比对：报出新增/改动/缺失的配置文件（只报告不修复）。"""
    last = _last_audit_record()
    if not last:
        return {"schema": "config_drift/1", "comparable": False, "why": "台账无历史记录"}
    cur = {k: {"sha16": _sha16(v), "exists": os.path.isfile(v)} for k, v in _config_files().items()}
    changed, added = [], []
    for k, v in cur.items():
        old = (last.get("files") or {}).get(k)
        if old is None:
            added.append(k)
        elif old.get("sha16") != v["sha16"]:
            changed.append({"file": k, "before": old.get("sha16"), "after": v["sha16"]})
    return {"schema": "config_drift/1", "comparable": True, "baseline_ts": last.get("ts"),
            "changed": changed, "added": added, "changed_count": len(changed), "added_count": len(added)}


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "check"
    if mode == "audit":
        print(json.dumps(audit(), ensure_ascii=False, indent=1))
    elif mode == "drift":
        print(json.dumps(drift(), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(summarize(), ensure_ascii=False, indent=1))
