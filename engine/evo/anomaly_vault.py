# -*- coding: utf-8 -*-
"""[ACC-OPS-079 2026-09-26] 突变实验舱（anomaly_vault）**入舱判据**—— 沙漏 §2.3 / 手册 §3.18。

条款原文：入舱判据 =「**置信度 >4.8 且历史成功率 <30%**」（置信度阈值见手册 §6.2「突变实验舱置信度门槛」）。

实现口径（本轮只落地**判据**，不碰注入链路）：
  · `confidence_of(rules)`：从规则/模式库取最高置信度（取不到 = None，**不猜**）；
  · `historical_success_rate(rules)`：证据库里 pass / (pass + fail)，**无证据 = None**；
  · `should_enter()`：两者都取到、且满足判据才入舱。**「取不到」不是「不满足」** ——
    读数缺失一律**不入舱**（宁可漏收，也不把「无数据」当「成功率低」的证据写进舱里）；
  · `enter()`：写入 `anomaly_vault` 空间（writer 可注入，测试用）+ 审计 + 事件流水。

**未实现（诚实登记，见手册 §6.6「突变实验舱相似度阈值」= 运行未实现）**：探险信号按相似度 >0.8 注入 P4、守三 strike 挂起。
"""
import datetime
import io
import json
import os

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATE = os.path.join(BASE, "var", "state")

CONFIDENCE_MIN = 4.8          # 手册 §6.2「突变实验舱置信度门槛」
SUCCESS_RATE_MAX = 0.30       # 条款「历史成功率 <30%」
SPACE = "anomaly_vault"


def _now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def _audit_path():
    return os.path.join(BASE, "var", "logs", "diegin_audit.log")


def _audit(msg):
    try:
        p = _audit_path()
        _d = os.path.dirname(p)
        if _d and not os.path.exists(_d):
            os.makedirs(_d, exist_ok=True)
        with io.open(p, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], msg))
    except Exception:
        pass


def _event(rec):
    try:
        os.makedirs(STATE, exist_ok=True)
        with io.open(os.path.join(STATE, "anomaly_vault_events.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def confidence_of(rules):
    """取相关规则/模式中的**最高**置信度；取不到返回 None（不猜、不默认）。"""
    try:
        from evo.rule_engine import RuleEngine
        eng = RuleEngine()
        out = []
        for r in (rules or []):
            for _get in (getattr(eng, "get_interception_by_id", None), getattr(eng, "get_pattern_by_id", None)):
                if not _get:
                    continue
                try:
                    o = _get(r)
                except Exception:
                    o = None
                if o is not None and getattr(o, "confidence", None) is not None:
                    out.append(float(o.confidence))
        return max(out) if out else None
    except Exception:
        return None


def historical_success_rate(rules, trail=None):
    """证据库口径的成功率 = pass / (pass + fail)；**无证据返回 None**（不是 0）。"""
    try:
        if trail is None:
            from evo.evidence_vault import get_vault
            trail = getattr(get_vault(), "_trail", []) or []
        _rs = set(str(r) for r in (rules or []))
        _pass = _fail = 0
        for e in trail:
            if _rs and str(e.get("rule_id", "")) not in _rs:
                continue
            v = str(e.get("verdict", "") or "")
            if v in ("pass", "allow"):
                _pass += 1
            elif v in ("fail", "block"):
                _fail += 1
        if _pass + _fail == 0:
            return None
        return round(_pass / float(_pass + _fail), 4)
    except Exception:
        return None


def should_enter(confidence, success_rate):
    """判据：置信度 >4.8 **且** 历史成功率 <30%。任一读数缺失 ⇒ 不入舱。"""
    if confidence is None:
        return False, "无置信度读数（不猜）⇒ 不入舱"
    if success_rate is None:
        return False, "无历史成功率证据（不把「无数据」当「成功率低」）⇒ 不入舱"
    if float(confidence) <= CONFIDENCE_MIN:
        return False, "置信度 %.2f ≤ %.1f ⇒ 不入舱" % (float(confidence), CONFIDENCE_MIN)
    if float(success_rate) >= SUCCESS_RATE_MAX:
        return False, "历史成功率 %.2f ≥ %.2f ⇒ 不入舱" % (float(success_rate), SUCCESS_RATE_MAX)
    return True, "置信度 %.2f > %.1f 且历史成功率 %.2f < %.2f ⇒ 入舱" % (
        float(confidence), CONFIDENCE_MIN, float(success_rate), SUCCESS_RATE_MAX)


def _default_writer(desc, rules, confidence, success_rate):
    from shalou.diegin_integration import memory_archive  # noqa: F401  (确保 shalou 可用)
    from shalou import core as _core
    # [ACC-OPS-081 2026-09-26] 只写实验舱空间 ⇒ 只载该空间（不白载 4 万单元对话记忆）
    _ci = _core.Shalou(storage_path=os.path.join(os.environ.get("CODEX_HOME", ""), "shalou"),
                       spaces=[SPACE])
    uid = "anomaly_%s" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    _ci.add_unit(text=str(desc)[:400], source=SPACE, uid=uid, space=SPACE,
                 metadata={"confidence": confidence, "success_rate": success_rate,
                           "linked_rules": list(rules or []), "entered_at": _now()})
    return uid


def enter(description, rules=None, confidence=None, success_rate=None, writer=None, trail=None):
    """入舱（或记录「为何不入舱」）。writer 可注入；异常一律吞（fail-open）。"""
    try:
        _conf = confidence if confidence is not None else confidence_of(rules)
        _sr = success_rate if success_rate is not None else historical_success_rate(rules, trail=trail)
        _ok, _why = should_enter(_conf, _sr)
        # [S7-02] 出口状态：事件自写入起即带 status（不再是事后才补）
        rec = {"ts": _now(), "space": SPACE, "entered": bool(_ok), "reason": _why,
               "confidence": _conf, "success_rate": _sr, "linked_rules": list(rules or []),
               "description": str(description or "")[:200],
               "status": "converted" if _ok else "active",
               "status_source": "enter() 自写入即定（S7-02）"}
        if _ok:
            try:
                rec["uid"] = (writer or _default_writer)(description, rules, _conf, _sr)
            except Exception as e:
                rec["entered"] = False
                rec["reason"] = _why + "｜写入失败：" + "%s: %s" % (type(e).__name__, str(e)[:80])
        _audit("[ANOMALY-VAULT] %s | %s" % ("入舱" if rec["entered"] else "不入舱", rec["reason"]))
        _event(rec)
        return rec
    except Exception as e:
        return {"entered": False, "reason": "%s: %s" % (type(e).__name__, str(e)[:120])}


def status():
    return {"ts": _now(), "space": SPACE, "confidence_min": CONFIDENCE_MIN,
            "success_rate_max": SUCCESS_RATE_MAX}


# ────────────────────────────────────────────────────────────
# [S7-02] 突变实验舱**出口**（原实现只进不出：952 条历史事件无状态字段）
#   状态 ∈ {active, expired, converted, rejected}
#   规则：已入舱 ⇒ converted；无置信度读数 ⇒ rejected；
#        其余（未入舱但确有读数）超过 expired_rounds（默认 30 轮）仍未转 converted ⇒ expired；
#        未超期者留 active（**不提前判死**，宁可少收）。
#   轮次换算：ts → 轮次无权威映射，沿用生产实测的 rounds_per_hour 估龄（与 S7-01 同法）。
# ────────────────────────────────────────────────────────────
STATUSES = ("active", "expired", "converted", "rejected")
EXPIRED_ROUNDS = 30


def _events_path():
    return os.path.join(STATE, "anomaly_vault_events.jsonl")


def _round_now():
    try:
        with io.open(os.path.join(STATE, "self_mirror.json"), encoding="utf-8") as _f:
            return int((json.load(_f) or {}).get("round", 0) or 0)
    except Exception:
        return 0


def rate_from_audit():
    """从 var/logs/diegin_audit.log 的 [round=...] 行实测「轮/小时」；取不到返回 None。"""
    import re
    try:
        _p = os.path.join(BASE, "var", "logs", "diegin_audit.log")
        _pat = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\.\d{3} \[round=(\d+)")
        _by = {}
        with io.open(_p, encoding="utf-8", errors="replace") as _f:
            for _ln in _f:
                _m = _pat.match(_ln)
                if _m and int(_m.group(2)) > 0:
                    _by.setdefault(int(_m.group(2)), _m.group(1))
        _rs = sorted(_by.items())
        if len(_rs) < 2:
            return None
        _t0 = datetime.datetime.strptime(_rs[0][1], "%Y-%m-%d %H:%M:%S")
        _t1 = datetime.datetime.strptime(_rs[-1][1], "%Y-%m-%d %H:%M:%S")
        _h = (_t1 - _t0).total_seconds() / 3600.0
        if _h <= 0:
            return None
        return round((_rs[-1][0] - _rs[0][0]) / _h, 3)
    except Exception:
        return None


def age_rounds_est(ts, rounds_per_hour):
    try:
        _t = datetime.datetime.fromisoformat(str(ts))
    except Exception:
        return None
    if not rounds_per_hour:
        return None
    _h = (datetime.datetime.now() - _t).total_seconds() / 3600.0
    return int(_h * float(rounds_per_hour))


def classify(rec, rounds_per_hour=None, expired_rounds=EXPIRED_ROUNDS):
    """返回 (status, reason)。读数缺失 ⇒ rejected / 未超期 ⇒ active（不提前判死）。"""
    if rec.get("entered"):
        return "converted", "已入舱（converted）"
    if rec.get("confidence") is None:
        return "rejected", "无置信度读数 ⇒ rejected（不把「无数据」当低成功率）"
    _age = age_rounds_est(rec.get("ts"), rounds_per_hour)
    if _age is None:
        return "active", "估龄不可得 ⇒ 留 active（宁可漏收）"
    if _age >= int(expired_rounds):
        return "expired", "未转 converted 且估龄 %d 轮 ≥ %d 轮 ⇒ expired" % (_age, int(expired_rounds))
    return "active", "未超期（估龄 %d 轮 < %d 轮）⇒ 留 active" % (_age, int(expired_rounds))


def converge_status(rounds_per_hour=None, expired_rounds=EXPIRED_ROUNDS, dry_run=False):
    """S7-02 回扫：逐条补 status（原子重写 + 审计）。"""
    _p = _events_path()
    if not os.path.isfile(_p):
        return {"ok": False, "reason": "事件文件不存在"}
    _rows = []
    for _ln in io.open(_p, encoding="utf-8"):
        _ln = _ln.strip()
        if _ln:
            try:
                _rows.append(json.loads(_ln))
            except Exception:
                pass
    _rph = rounds_per_hour if rounds_per_hour is not None else rate_from_audit()
    _rnd = _round_now()
    _counts = {}
    _changed = 0
    for _r in _rows:
        _st, _why = classify(_r, _rph, expired_rounds)
        _prev = _r.get("status")
        if _prev != _st:
            _changed += 1
        if not dry_run:
            _r["status"] = _st
            _r["status_round"] = _rnd
            _r["status_reason"] = _why
            _r["status_rounds_per_hour"] = _rph
            _r["status_source"] = "S7-02 converge_status"
        _counts[_st] = _counts.get(_st, 0) + 1
    if not dry_run:
        _tmp = _p + ".tmp"
        with io.open(_tmp, "w", encoding="utf-8") as _f:
            for _r in _rows:
                _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
        os.replace(_tmp, _p)
        _audit("[ANOMALY-EXIT] 回扫 %d 条：%s（rounds_per_hour=%s）"
               % (len(_rows), json.dumps(_counts, ensure_ascii=False), _rph))
    return {"ok": True, "total": len(_rows), "changed": _changed, "rounds_per_hour": _rph,
            "expired_rounds": int(expired_rounds), "status_counts": _counts,
            "dry_run": bool(dry_run)}


def exit_status():
    _p = _events_path()
    _rows = []
    if os.path.isfile(_p):
        for _ln in io.open(_p, encoding="utf-8"):
            _ln = _ln.strip()
            if _ln:
                try:
                    _rows.append(json.loads(_ln))
                except Exception:
                    pass
    _c = {}
    for _r in _rows:
        _c[str(_r.get("status"))] = _c.get(str(_r.get("status")), 0) + 1
    return {"total": len(_rows), "status_counts": _c,
            "missing_status": _c.get("None", 0) + _c.get("", 0)}
