# -*- coding: utf-8 -*-
"""Shalou 维护（[PERF-C 2026-08-20] P3 / [ACC-OPS-104 2026-10-11] 无时间化）
分档保留期 dormant 化 + 记忆衰减（decay_and_dormancy）+ 主动统计。

保留期分档（按「该用的用，该省的省」；**刻度=条数上限，不读时钟**）：
  - 工具中间日志 hook_pre_tool/hook_post_tool/dgen_archive/hook_stop → 最新 200 条
  - 自回声 post_tool/chat_post_tool → 最新 200 条（[整改⑥] 本就是本例自己的命令回灌，非对话）
  - 对话上下文 hook_raw_chat/raw_chat → 最新 2000 条
  - rule/trade/pattern/user/abstract/state 永不清理

幂等：已 dormant 的记录不再处理；软删除可恢复（status=dormant）。
用法: python shalou_maintenance.py [--apply] [--round N]
默认 --dry-run 只输出统计；--apply 才实际 dormant 化。
--round 仅用于审计留痕（由钩子按轮次驱动传入）；本脚本判定不依赖该值、也不读时钟。
"""
import sys, os, sqlite3, datetime, json

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass


def _runtime_root():
    """Resolve the Diegin runtime that owns logs/state, never the source tree in tests."""
    configured = os.environ.get("DGEN_ROOT") or os.environ.get("DGEN_HOME")
    if configured:
        return os.path.abspath(configured)
    codex_home = os.environ.get("CODEX_HOME")
    if codex_home:
        return os.path.join(os.path.abspath(codex_home), "diegin")
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def log(msg):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    print(f"{ts} {msg}")
    try:
        _logp = os.path.join(_runtime_root(), "var", "logs", "diegin_audit.log")
        try:
            from _audit_rotate import rotate_audit_log
            rotate_audit_log(_logp)
        except Exception:
            pass
        with open(_logp, "a", encoding="utf-8") as f:
            f.write(f"{ts} [SHALOU-MAINT] {msg}\n")
    except Exception:
        pass


def _emit_result(result):
    """Emit one machine-readable receipt consumed by diegin_cron."""
    log("RESULT " + json.dumps(result, ensure_ascii=False, sort_keys=True))

# [ACC-OPS-104 2026-10-11 无时间化] 保留期刻度由「天」改「条数上限」：本脚本不再读时钟
#   （原 `time.time()` + `timestamp < now - days*86400`）。口径 = 每 source 只保留**最新 N 条**
#   （按 timestamp 倒序，同刻按 rowid），更旧的 active 件 → dormant（留库可恢复）。
#   与天刻度的对应关系（W0-4 换算 1 轮≈50s，仅用于设默认阈值）：1 天 ≈ 1728 轮 ≈ 该源日均写入量。
RETENTION_UNITS = {
    "hook_pre_tool": 200, "hook_post_tool": 200, "dgen_archive": 200, "hook_stop": 200,
    "post_tool": 200, "chat_post_tool": 200,
    "hook_raw_chat": 2000, "raw_chat": 2000,
}
# 永不清理
PROTECTED = {"rule", "trade", "pattern", "abstract", "state", "user", "chat_user", "diegin_rule", "diegin_pattern", "diegin_meta", "diegin_strike", "hook_trade"}
# [ACC-OPS-104] 按**空间**二次豁免：沉淀产物（pattern/abstract 等耐久件）即便 source 为
#   `<源>_consolidated`（不属上面的同名词）也不得被条数刻度清掉 —— 只清「经验流水」空间。
#   注：`state` 不列入 —— post_tool 等运维流水大量落在 state 空间，列进去等于把「防再膨胀」整段豁免。
PROTECTED_SPACES = {"rule", "trade", "pattern", "abstract", "goal",
                    "case_prototype", "anomaly_vault", "verification"}
# 其它未知 source 一律视为工具日志（默认 1 天），防漏网
DEFAULT_UNITS = 200

def main(argv=None):
    args = list(sys.argv if argv is None else argv)
    apply = "--apply" in args
    # [ACC-OPS-104 无时间化] 接受轮次入参（钩子按轮次驱动传入）；本脚本判定不读时钟，round 仅入审计。
    _round = None
    for _i, _a in enumerate(args):
        if _a == "--round" and _i + 1 < len(args):
            try:
                _round = int(args[_i + 1])
            except Exception:
                _round = None
    db_path = os.path.join(os.environ.get("CODEX_HOME", ""), "shalou", "memory.db")
    if not os.path.exists(db_path):
        # 兜底：便携版相对路径
        db_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "shalou", "memory.db")
    result = {
        "ok": False,
        "mode": "apply" if apply else "dry-run",
        "round": _round,
        "active_before": None,
        "active_after": None,
        "planned": 0,
        "applied": 0,
        "sources": [],
    }
    if not os.path.exists(db_path):
        result["error"] = "memory_db_not_found"
        log(f"ERROR memory.db not found: {db_path}")
        _emit_result(result)
        return 1
    db = None
    try:
        db = sqlite3.connect(db_path, timeout=30.0)
        db.execute("PRAGMA busy_timeout=30000")
        cur = db.cursor()
        # 统计各 source 分布
        rows = cur.execute("SELECT source, status, COUNT(*) FROM memory_units GROUP BY source, status").fetchall()
        src_total = {}
        src_active = {}
        for s, st, n in rows:
            src_total[s] = src_total.get(s, 0) + n
            if st == "active":
                src_active[s] = src_active.get(s, 0) + n
        plan = []  # (source, units_cap, count, to_dormant_rowids)
        for s, total in src_total.items():
            if s in PROTECTED:
                continue
            cap = RETENTION_UNITS.get(s, DEFAULT_UNITS)
            # 条数刻度：按 (timestamp, rowid) 倒序保留最新 cap 条 active 件，其余转 dormant（不读时钟）
            _ids = [r[0] for r in cur.execute(
                "SELECT rowid FROM memory_units WHERE source=? AND status='active' "
                "AND space NOT IN (%s) ORDER BY timestamp DESC, rowid DESC"
                % ",".join("?" * len(PROTECTED_SPACES)), [s] + sorted(PROTECTED_SPACES)).fetchall()]
            _drop = _ids[cap:]
            if _drop:
                plan.append((s, cap, len(_drop), _drop))
        plan.sort(key=lambda x: -x[2])
        active_total = sum(src_active.values())
        result.update({
            "active_before": active_total,
            "active_after": active_total,
            "planned": sum(x[2] for x in plan),
            "sources": [
                {"source": s, "cap": cap, "count": n}
                for s, cap, n, _drop in plan
            ],
        })
        log(f"active_total={active_total} apply={apply} round={_round}")
        for s, cap, n, _drop in plan:
            log(f"  will_dormant source={s} units={cap} count={n}")
        if not apply:
            result["ok"] = True
            log("DRY-RUN: 加 --apply 实际执行")
            _emit_result(result)
            return 0
        # 执行：只做可恢复的 active -> dormant，不物理删除记忆。
        for s, cap, n, _drop in plan:
            for _i in range(0, len(_drop), 500):
                _chunk = _drop[_i:_i + 500]
                cur.execute("UPDATE memory_units SET status='dormant' WHERE rowid IN (%s)"
                            % ",".join("?" * len(_chunk)), _chunk)
        # 记忆衰减与保留期更新共用同一 SQLite writer/transaction，
        # 不再在未提交写锁存在时另开连接。
        try:
            from shalou.core import decay_database
            decay = decay_database(db, _round)
            log(f"decay={decay}")
            result["decay"] = decay
        except Exception as e:
            log(f"decay_skip: {e}")
            result["decay_error"] = str(e)[:200]
        # [ACC-OPS-079 2026-09-26] 语义映射版本锁定（沙漏 §3）：指纹变化即开并存期窗口并跑分歧探针
        try:
            from evo import mapping_lock as _ml
            mapping = _ml.check()
            log("mapping_lock=%s" % json.dumps(mapping, ensure_ascii=False))
            result["mapping_lock"] = mapping
        except Exception as _mle:
            log("mapping_lock_skip: %s" % _mle)
            result["mapping_lock_error"] = str(_mle)[:200]
        db.commit()
        after = cur.execute("SELECT COUNT(*) FROM memory_units WHERE status='active'").fetchone()[0]
        result.update({
            "ok": True,
            "active_after": after,
            "applied": sum(x[2] for x in plan),
        })
        log(f"done active_before={active_total} active_after={after} dormant_plan={sum(x[2] for x in plan)}")
        _emit_result(result)
        return 0
    except Exception as e:
        if db is not None:
            try:
                db.rollback()
            except Exception:
                pass
        result["error"] = str(e)[:200]
        log(f"ERROR maintenance failed: {e}")
        _emit_result(result)
        return 1
    finally:
        if db is not None:
            db.close()

if __name__ == "__main__":
    sys.exit(main())
