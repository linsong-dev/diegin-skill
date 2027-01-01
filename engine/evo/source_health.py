# -*- coding: utf-8 -*-
"""[ACC-OPS-078 2026-09-26] 外部数据源失能降级（P0 级）—— 运维手册 §3.17 的运行实现。

落地前状态：该条款在 §二 / §14.2 长期是纸面条款（引擎与钩子全仓 0 命中）。本轮落地为可跑机制，
并**同轮收口三处**（缺一即被 G4·C4 判红，这是设计）：§二 该行撤「运行未实现」标记；
§14.2 删除对应登记行；退出声明表 PAPER_CLAUSE_ROWS（16 → 15 行）。

判据（照 §3.17 原文）：
  ① 连续 FAIL_THRESHOLD 次超时/异常 ⇒ 进入「数据源降级模式」；
  ② 降级期间：依赖该源的决策暂停（gate() 拒放行，调用方走回退并留痕）、输出阻断报告、
     记录事件（source_degrade_events.jsonl + 审计日志）、通知人工；
  ③ 连续 RECOVER_THRESHOLD 次正常响应 ⇒ 自动解除降级。

设计约束（比判据更重要）：
  · 本模块自身不得成为新的失败源 —— 调用方（call_diegin 的四个薄包装）一律 fail-open：
    守护机制自己崩掉，比被守护的源崩掉更坏。
  · 判据用「连续次数」这个**可回落**量（成功即清零），不是单调累计量 ——
    后者越过阈值即恒真，不能作判据（同自照镜资源判据的纪律）。
  · 阈值可配（L2）：DGEN_SOURCE_FAIL_THRESHOLD / DGEN_SOURCE_RECOVER_THRESHOLD（默认 3 / 3）。
  · 「通知人工」只在**状态跃迁**时产生一次（take_notice 取走即清空），不每轮刷屏。
"""
import datetime
import io
import json
import os
import sqlite3
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATE = os.path.join(BASE, "var", "state")

# 已接入降级判定的外部数据源清单。新增源时：① 在此登记；② 给调用点加 gate 判定；
# ③ 在手册 §3.17 与 §十四 同步 —— 否则又是一条只写在纸上的源。
SOURCES = ("shalou",)

FAIL_THRESHOLD = int(os.environ.get("DGEN_SOURCE_FAIL_THRESHOLD", "3") or 3)
RECOVER_THRESHOLD = int(os.environ.get("DGEN_SOURCE_RECOVER_THRESHOLD", "3") or 3)
# SHALOU-READ-FAIL 的用户可见升级门槛：连续失败轮次。降级门槛仍由
# FAIL_THRESHOLD 控制；二者职责不同，不能拿“三次调用失败”冒充“五轮读失败”。
READ_ALERT_ROUNDS = 5

DEGRADED = "degraded"
NORMAL = "normal"

# 该源一旦降级，哪些决策必须暂停（写进阻断报告，供人工判断影响面）
DEPENDENT_DECISIONS = (
    "pre_check·语义检索注入（memory_search / memory_format_context）",
    "裁决律·P6 语义记忆权重（arbiter P6）",
    "恒常门·续而接的语义检索回退（constancy）",
    "去伪存真·主张核验的语义检索（claim_checker）",
)


def _now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def _state_path():
    return os.path.join(STATE, "source_health.json")


def _report_path():
    return os.path.join(STATE, "source_degrade_report.json")


def _events_path():
    return os.path.join(STATE, "source_degrade_events.jsonl")


def _audit_path():
    return os.path.join(BASE, "var", "logs", "diegin_audit.log")


def _load():
    try:
        with io.open(_state_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d):
    tmp = ""
    try:
        os.makedirs(STATE, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            prefix=".source_health.", suffix=".tmp", dir=STATE)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _state_path())
        return True
    except Exception as exc:
        if tmp:
            try:
                os.remove(tmp)
            except Exception:
                pass
        _audit("[SOURCE-HEALTH] state write failed: %s" % str(exc)[:160])
        return False


def _entry(d, source):
    e = d.get(source)
    if not isinstance(e, dict):
        e = {}
    e.setdefault("mode", NORMAL)
    e.setdefault("consecutive_fail", 0)
    e.setdefault("consecutive_ok", 0)
    e.setdefault("consecutive_failed_rounds", 0)
    e.setdefault("total_fail", 0)
    e.setdefault("total_ok", 0)
    e.setdefault("skips", 0)
    e.setdefault("last_failed_round", None)
    e.setdefault("last_success_round", None)
    e.setdefault("last_detail", "")
    e.setdefault("last_failure_reason", "")
    e.setdefault("entered_degraded_at", "")
    e.setdefault("degraded_at", e.get("entered_degraded_at", ""))
    e.setdefault("recovered_at", "")
    d[source] = e
    return e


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


def _event(source, event, detail=""):
    try:
        os.makedirs(STATE, exist_ok=True)
        with io.open(_events_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": _now(), "source": source, "event": event,
                                "detail": str(detail)[:200]}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _write_report(source, e, recovered=False):
    """阻断报告（§3.17 要求「输出阻断报告」）——降级/恢复各写一次，供人工介入时读。"""
    try:
        r = {"ts": _now(), "source": source, "mode": e.get("mode", NORMAL),
             "consecutive_fail": int(e.get("consecutive_fail", 0) or 0),
             "consecutive_ok": int(e.get("consecutive_ok", 0) or 0),
             "consecutive_failed_rounds": int(e.get("consecutive_failed_rounds", 0) or 0),
             "recovery_progress": "%d/%d" % (
                 int(e.get("consecutive_ok", 0) or 0), RECOVER_THRESHOLD),
             "last_detail": e.get("last_detail", ""),
             "last_failure_reason": e.get("last_failure_reason", e.get("last_detail", "")),
             "entered_degraded_at": e.get("entered_degraded_at", ""),
             "degraded_at": e.get("degraded_at", e.get("entered_degraded_at", "")),
             "dependent_decisions": list(DEPENDENT_DECISIONS),
             "action": "暂停依赖该数据源的决策（调用方 gate 拒放行 → 走回退），主链路不受影响",
             "notify": "已自动解除，无需介入" if recovered else "需人工介入",
             "recovered": bool(recovered)}
        os.makedirs(STATE, exist_ok=True)
        target = _report_path()
        fd, tmp = tempfile.mkstemp(
            prefix=".source_health_report.", suffix=".tmp", dir=STATE)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(r, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
        return r
    except Exception:
        return {}


def _current_round():
    try:
        with io.open(os.path.join(STATE, "self_mirror.json"),
                     encoding="utf-8-sig") as fh:
            value = (json.load(fh) or {}).get("round")
        return int(value) if value is not None else None
    except Exception:
        return None


def record(source, ok, detail="", round_id=None):
    """记一次该源的真实响应结果；返回该源当前状态。异常一律吞掉（fail-open）。"""
    d = _load()
    e = _entry(d, source)
    ts = _now()
    try:
        round_id = int(round_id) if round_id is not None else _current_round()
    except Exception:
        round_id = None
    if ok:
        e["consecutive_ok"] = int(e.get("consecutive_ok", 0) or 0) + 1
        e["consecutive_fail"] = 0
        if e["mode"] != DEGRADED:
            e["consecutive_failed_rounds"] = 0
            e["read_alert_round"] = None
            e["last_detail"] = ""
            e["last_failure_reason"] = ""
        e["total_ok"] = int(e.get("total_ok", 0) or 0) + 1
        if round_id is not None:
            e["last_success_round"] = round_id
        e["last_ok_ts"] = ts
        e["recovery_progress"] = (
            "%d/%d" % (
                min(e["consecutive_ok"], RECOVER_THRESHOLD),
                RECOVER_THRESHOLD,
            )
            if e["mode"] == DEGRADED else "normal"
        )
        if e["mode"] == DEGRADED and e["consecutive_ok"] >= RECOVER_THRESHOLD:
            e["mode"] = NORMAL
            e["recovered_at"] = ts
            e["last_recovery_reason"] = e.get("last_failure_reason", "")
            e["consecutive_failed_rounds"] = 0
            e["recovery_progress"] = "%d/%d" % (
                RECOVER_THRESHOLD, RECOVER_THRESHOLD)
            d["_pending_notice"] = ("数据源 %s 已恢复（连续 %d 次正常响应），降级解除"
                                    % (source, e["consecutive_ok"]))
            _write_report(source, e, recovered=True)
            _event(source, "exit_degraded", "%d 连正常" % e["consecutive_ok"])
            _audit("[SOURCE-HEALTH] %s 解除降级（连续 %d 次正常）" % (source, e["consecutive_ok"]))
    else:
        e["consecutive_fail"] = int(e.get("consecutive_fail", 0) or 0) + 1
        e["consecutive_ok"] = 0
        if round_id is not None and e.get("last_failed_round") != round_id:
            previous_round = e.get("last_failed_round")
            if previous_round is not None and round_id == int(previous_round) + 1:
                e["consecutive_failed_rounds"] = (
                    int(e.get("consecutive_failed_rounds", 0) or 0) + 1)
            else:
                e["consecutive_failed_rounds"] = 1
            e["last_failed_round"] = round_id
        e["total_fail"] = int(e.get("total_fail", 0) or 0) + 1
        e["last_fail_ts"] = ts
        e["last_detail"] = str(detail)[:200]
        e["last_failure_reason"] = e["last_detail"]
        e["recovery_progress"] = "0/%d" % RECOVER_THRESHOLD
        if e["mode"] != DEGRADED and e["consecutive_fail"] >= FAIL_THRESHOLD:
            e["mode"] = DEGRADED
            e["entered_degraded_at"] = ts
            e["degraded_at"] = ts
            e["skips"] = 0
            _write_report(source, e)
            _event(source, "enter_degraded", e["last_detail"])
            _audit("[SOURCE-HEALTH] %s 进入失能降级（连续 %d 次异常：%s）"
                   % (source, e["consecutive_fail"], e["last_detail"][:80]))
        # 用户可见告警只在 SHALOU-READ-FAIL 连续 5 个不同轮次后出现。
        if (source == "shalou"
                and int(e.get("consecutive_failed_rounds", 0) or 0) >= READ_ALERT_ROUNDS
                and not e.get("read_alert_round")):
            e["read_alert_round"] = round_id
            d["_pending_notice"] = (
                "数据源 shalou 连续 %d 轮读取失败，已按保守默认策略降级，请人工检查"
                % int(e.get("consecutive_failed_rounds", 0) or 0))
    _save(d)
    return dict(e)


def record_skip(source, why=""):
    """降级期间调用方跳过一次依赖该源的决策（留痕，不逐轮刷审计）。"""
    d = _load()
    e = _entry(d, source)
    e["skips"] = int(e.get("skips", 0) or 0) + 1
    e["last_skip_ts"] = _now()
    _save(d)
    if e["skips"] <= 1 or e["skips"] % 10 == 0:
        _audit("[SOURCE-DEGRADED] %s 降级期间跳过依赖该源的决策（第 %d 次%s）"
               % (source, e["skips"], ("：" + str(why)[:80]) if why else ""))
        _event(source, "skip", why)
    return dict(e)


def mode(source):
    return str(_entry(_load(), source).get("mode", NORMAL))


def is_degraded(source):
    return mode(source) == DEGRADED


def degraded_sources():
    d = _load()
    return sorted([k for k in d if not str(k).startswith("_")
                   and str((d[k] or {}).get("mode", NORMAL)) == DEGRADED])


def gate(source):
    """(allowed, reason)：降级中 ⇒ (False, 原因)。调用方据此**跳过**依赖该源的决策（走回退）。"""
    e = _entry(_load(), source)
    if str(e.get("mode", NORMAL)) == DEGRADED:
        e["consecutive_fail"] = int(
            e.get("consecutive_failed_rounds", 0) or 0)
        e["entered_degraded_at"] = (
            "%s recovery=%s last_failure=%s"
            % (
                e.get("entered_degraded_at", ""),
                e.get("recovery_progress") or "%d/%d" % (
                    int(e.get("consecutive_ok", 0) or 0),
                    RECOVER_THRESHOLD,
                ),
                e.get("last_failure_reason") or e.get("last_detail") or "unknown",
            ))
        return False, ("数据源 %s 处于降级模式（连续 %d 次异常，始于 %s）"
                       % (source, int(e.get("consecutive_fail", 0) or 0), e.get("entered_degraded_at", "")))
    return True, ""


def report(source=None):
    d = _load()
    _src = source or (degraded_sources() or list(SOURCES))[0]
    e = _entry(d, _src)
    _deg = str(e.get("mode", NORMAL)) == DEGRADED
    return {"ts": _now(), "source": _src, "mode": e.get("mode", NORMAL),
            "consecutive_fail": int(e.get("consecutive_fail", 0) or 0),
            "consecutive_ok": int(e.get("consecutive_ok", 0) or 0),
            "consecutive_failed_rounds": int(e.get("consecutive_failed_rounds", 0) or 0),
            "recovery_progress": e.get("recovery_progress") or "%d/%d" % (
                int(e.get("consecutive_ok", 0) or 0), RECOVER_THRESHOLD),
            "last_detail": e.get("last_detail", ""),
            "last_failure_reason": e.get("last_failure_reason") or e.get("last_detail", ""),
            "entered_degraded_at": e.get("entered_degraded_at", ""),
            "degraded_at": e.get("degraded_at") or e.get("entered_degraded_at", ""),
            "recovered_at": e.get("recovered_at", ""),
            "skips": int(e.get("skips", 0) or 0),
            "dependent_decisions": list(DEPENDENT_DECISIONS),
            "action": "暂停依赖该数据源的决策（调用方 gate 拒放行 → 走回退），主链路不受影响",
            "notify": "需人工介入" if _deg else "无需介入"}


def take_notice():
    """取走「状态跃迁通知」（取走即清空 ⇒ 同一件事不会每轮刷屏）。"""
    d = _load()
    n = str(d.pop("_pending_notice", "") or "")
    if n:
        _save(d)
    return n


def status():
    d = _load()
    out = {"ts": _now(), "sources": {}, "degraded": degraded_sources(),
           "fail_threshold": FAIL_THRESHOLD, "recover_threshold": RECOVER_THRESHOLD}
    for k in d:
        if str(k).startswith("_"):
            continue
        e = d[k] or {}
        out["sources"][k] = {"mode": e.get("mode", NORMAL),
                             "consecutive_fail": int(e.get("consecutive_fail", 0) or 0),
                             "consecutive_ok": int(e.get("consecutive_ok", 0) or 0),
                             "consecutive_failed_rounds": int(e.get("consecutive_failed_rounds", 0) or 0),
                             "recovery_progress": e.get("recovery_progress") or "%d/%d" % (
                                 int(e.get("consecutive_ok", 0) or 0), RECOVER_THRESHOLD),
                             "last_failure_reason": e.get("last_failure_reason") or e.get("last_detail", ""),
                             "degraded_at": e.get("degraded_at") or e.get("entered_degraded_at", ""),
                             "recovered_at": e.get("recovered_at", ""),
                             "total_fail": int(e.get("total_fail", 0) or 0),
                             "total_ok": int(e.get("total_ok", 0) or 0),
                             "skips": int(e.get("skips", 0) or 0)}
    return out


def probe(source="shalou", storage_path=None):
    """真实打开、加载并核对规则数的健康探针。

    不能只看线程存活或文件存在：那样会在数据库锁住/半加载时仍显示正常。
    规则数同时从内存实例和只读 SQLite 查询核对，任一为空或不一致即失败。
    """
    if source != "shalou":
        result = {"ok": False, "source": source, "detail": "unsupported source",
                  "ts": _now()}
        record(source, False, result["detail"])
        return result
    db_hint = os.environ.get("SHALOU_DB") or ""
    root = (os.path.dirname(os.path.abspath(db_hint)) if db_hint
            else storage_path)
    if not root:
        codex_home = os.path.abspath(
            os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"))
        root = os.path.join(codex_home, "shalou")
    core_obj = None
    try:
        from shalou.core import load_with_retry
        core_obj = load_with_retry(
            storage_path=root, attempts=3, persist=True,
            spaces=["rule"])
        loaded = int(core_obj.get_space(core_obj.SPACE_RULE).size)
        db_path = os.path.join(root, "memory.db")
        db_uri = "file:" + os.path.abspath(db_path).replace("\\", "/") + "?mode=ro"
        con = sqlite3.connect(db_uri, uri=True, timeout=2.0)
        try:
            con.execute("PRAGMA query_only=ON")
            expected = int(con.execute(
                "SELECT COUNT(*) FROM memory_units WHERE space='rule'"
            ).fetchone()[0] or 0)
        finally:
            con.close()
        if loaded <= 0 or loaded != expected:
            raise RuntimeError(
                "rule count mismatch loaded=%d expected=%d" % (loaded, expected))
        result = {"ok": True, "source": source, "loaded": True,
                  "ts": _now(),
                  "rule_count": loaded, "expected_rule_count": expected}
        rec = record(source, True, "")
    except Exception as exc:
        result = {"ok": False, "source": source, "loaded": False,
                  "ts": _now(),
                  "detail": "%s: %s" % (type(exc).__name__, str(exc)[:180])}
        rec = record(source, False, result["detail"])
    finally:
        if core_obj is not None:
            try:
                core_obj.close()
            except Exception:
                pass
    result["state"] = dict(rec or {})
    return result


def reset(source=None):
    """人工复位（也供测试）：清计数与降级态。"""
    d = _load()
    for k in ([source] if source else [x for x in d if not str(x).startswith("_")]):
        d[k] = _entry({}, k)
    d.pop("_pending_notice", None)
    _save(d)
    return status()
