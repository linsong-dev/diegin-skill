# -*- coding: utf-8 -*-
"""轮次驱动的到期检查聚合入口（全去时间化 · W3，2026-10-04）

纪律：
  * 只聚合、不夺权：只**调用** diegin_cron.py 的既有 run 通道，不重实现任何 JOB 逻辑。
  * 不新增时钟：到期判定只读 self_mirror.json::round 与 cron_state.json::last_run_round。
  * 不做重量任务：gates / sync_guard / proc_audit 明确列为按需能力（见方案 W3-0 D-1）。
  * 幂等：同一轮内重复调用不会重复执行 —— run_job 成功后推进 last_run_round，
    该轮再次调用时轮次差为 0 < 阈值，判为 not_due。
  * keysync_extract 已因 Codex-DS 直联废弃，仅保留 diegin_cron 的手动历史取证入口。
"""
import json, os, subprocess, sys, time
from process_lock import FileProcessLock

BASE  = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # 运行版根
STATE = os.path.join(BASE, "var", "state")
CRON  = os.path.join(BASE, "engine", "diegin_cron.py")

# 到期刻度（轮）。W0-4 的换算口径仅用于设定默认值，运行时只看轮次。
DUE_ROUNDS = {
    "health_report":        10,   # ← 原 6h
    "lockdown_recovery":     5,   # ← 原 6h（真实门是连续 2 次诊断）
    "digest_snapshot":      40,   # ← 原 24h
    "downtime_maintenance": 40,   # ← 原 24h
    "deep_review":          10,   # ← 原 24h（应急路径另算）；[P1-1 2026-10-04] 对齐规范 §5.6「守三深度复盘 = 10 轮」
    "shalou_maintenance":   20,   # 自动清理：工具流水条数封顶 + 记忆衰减（软休眠）
    "state_cleanup":        20,   # 自动清理：已休眠且验证通过的三错锁移入历史归档
    "housekeeping":         20,   # 自动清理：仅隔离 var/tmp 超龄临时件；状态/备份只报告
    "shalou_compaction":    40,   # 自动清理：精确去重 + 沉淀 + 空间轮次压缩
    "shalou_backup":        40,   # ← [B1 2026-10-05] Shalou memory.db 全量快照（轮次口径；原拟「每日」）
}
COLD_START_DEEP_REVIEW_ROUNDS = 20
# 明确不自动执行的重量任务（能力保留 = 命令可跑，见 W3-0）。
# 语义名优先使用 ON_DEMAND_ONLY：按需不等于必须人工；“人”不是运行依赖。
# [DGEN 2026-10-08 整改 4.1] 补入 doc_truth：它同样**没有任何轮次驱动入口**，
#   且文档一致性由 G1·C0b 每次闸门直接判（见 diegin_gate.gate_g1 的 doc_truth_consistent）
#   ⇒ 声明「按需能力」，G1 才不会再拿时间口径去判一个本就不按时间跑的任务。
ON_DEMAND_ONLY = ("gates", "sync_guard", "proc_audit", "doc_truth")
# 兼容旧导入名；新代码必须优先读取 ON_DEMAND_ONLY。
MANUAL_ONLY = ON_DEMAND_ONLY
PRIORITY = ("lockdown_recovery", "deep_review", "downtime_maintenance",
            "shalou_maintenance", "state_cleanup", "housekeeping", "shalou_backup",
            "shalou_compaction", "digest_snapshot", "health_report")


def _load(p, d=None):
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return d if d is not None else {}


def _save_state(st):
    path = os.path.join(STATE, "cron_state.json")
    os.makedirs(STATE, exist_ok=True)
    tmp = path + ".tmp_%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _sync_round_namespace(round_no):
    """迁移后刷新主命名空间登记，避免账本已迁移而登记表仍指向旧轮次。"""
    path = os.path.join(STATE, "round_namespace_map.json")
    data = _load(path, {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("schema_version", "1.0")
    data.setdefault("kind", "round_namespace_map")
    data["main_namespace"] = "main"
    spaces = data.get("namespaces")
    if not isinstance(spaces, dict):
        spaces = {}
    main = spaces.get("main")
    if not isinstance(main, dict):
        main = {}
    main.update({
        "round": int(round_no),
        "last_value": int(round_no),
        "authoritative": True,
        "legacy": False,
        "offset_to_main": 0,
        "carrier": "var/state/self_mirror.json#round",
    })
    spaces["main"] = main
    data["namespaces"] = spaces
    data["updated_at_round"] = int(round_no)
    data["writes_allowed"] = ["main"]
    os.makedirs(STATE, exist_ok=True)
    tmp = path + ".tmp_%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _round_now() -> int:
    return int(_load(os.path.join(STATE, "self_mirror.json"), {}).get("round", 0) or 0)


def _coerce_round(value):
    """轮次账本容错：空值、布尔值、脏字符串不得被静默转换成有效轮次。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def classify_round_record(round_now, last_round, designed_rounds):
    """统一解释主命名空间轮次账本。

    轮次命名空间重置后，旧账本可能大于当前轮次。该状态表示“不可比较且应补跑”，
    绝不是“刚跑过”。调用方必须使用 `due`，不能自行用负数差判定新鲜度。
    """
    rnd = _coerce_round(round_now)
    designed = _coerce_round(designed_rounds)
    if rnd is None or rnd <= 0:
        return {"state": "round_unavailable", "valid": False, "due": False,
                "reason": "round_unavailable", "delta": None,
                "designed_rounds": designed}
    if designed is None or designed <= 0:
        return {"state": "designed_rounds_unavailable", "valid": False, "due": False,
                "reason": "designed_rounds_unavailable", "delta": None,
                "designed_rounds": designed}
    if last_round is None:
        return {"state": "missing", "valid": False, "due": True,
                "reason": "no_round_record", "delta": None,
                "designed_rounds": designed}
    last = _coerce_round(last_round)
    if last is None or last < 0:
        return {"state": "invalid", "valid": False, "due": True,
                "reason": "invalid_round_record", "delta": None,
                "designed_rounds": designed}
    delta = rnd - last
    if delta < 0:
        return {"state": "future", "valid": False, "due": True,
                "reason": "future_round_after_reset", "delta": delta,
                "designed_rounds": designed}
    return {"state": "due" if delta >= designed else "fresh",
            "valid": True, "due": delta >= designed,
            "reason": "rounds>=%d" % designed if delta >= designed else "not_due",
            "delta": delta, "designed_rounds": designed}


def migrate_round_ledger(round_now=None, state=None, persist=True):
    """迁移轮次命名空间重置前的未来账本，保留原值并重新进入待执行队列。

    仅迁移“不可比较”的记账：非整数、负数或大于当前主轮次的值。正常旧账本原样保留。
    迁移完成后，成功任务由既有 run_job 写入当前主轮次；失败任务仍不推进账本。
    """
    rnd = _coerce_round(_round_now() if round_now is None else round_now)
    if rnd is None or rnd <= 0:
        return {"changed": False, "reason": "round_unavailable"}
    st = state if isinstance(state, dict) else _load(
        os.path.join(STATE, "cron_state.json"), {})
    if not isinstance(st, dict):
        st = {}

    moved_runs = {}
    moved_attempts = {}
    moved_dispatch = None
    for key, destination in (
        ("last_run_round", moved_runs),
        ("last_attempt_round", moved_attempts),
    ):
        ledger = st.get(key)
        if not isinstance(ledger, dict):
            continue
        for name, value in list(ledger.items()):
            parsed = _coerce_round(value)
            if parsed is None or parsed < 0 or parsed > rnd:
                destination[name] = value
                ledger.pop(name, None)
        st[key] = ledger

    dispatch = st.get("last_dispatch_round")
    parsed_dispatch = _coerce_round(dispatch)
    if dispatch is not None and (
        parsed_dispatch is None or parsed_dispatch < 0 or parsed_dispatch > rnd
    ):
        moved_dispatch = dispatch
        st.pop("last_dispatch_round", None)
        st.pop("last_dispatch_job", None)

    if not moved_runs and not moved_attempts and moved_dispatch is None:
        return {"changed": False, "round": rnd}

    history = st.get("round_migrations")
    if not isinstance(history, list):
        history = []
    history.append({
        "migrated_at_round": rnd,
        "reason": "future_round_after_main_namespace_reset",
        "last_run_round": moved_runs,
        "last_attempt_round": moved_attempts,
        "last_dispatch_round": moved_dispatch,
    })
    st["round_migrations"] = history[-20:]
    if persist:
        _save_state(st)
        _sync_round_namespace(rnd)
    return {
        "changed": True,
        "round": rnd,
        "last_run_round": moved_runs,
        "last_attempt_round": moved_attempts,
        "last_dispatch_round": moved_dispatch,
    }


def rounds_for(name: str):
    """轮次刻度的**唯一读取口**（diegin_cron 与 G1 同源，防两处各写一套刻度）。

    返回该任务的设计轮次；**不自动执行**的任务（ON_DEMAND_ONLY）或未登记任务 ⇒ None
    （调用方据此判「不跑 / 不判」，绝不回落到时间口径）。
    深度复盘保留 P1b「缓急律」自适应：高错误态势 ⇒ 3 轮，否则 DUE_ROUNDS 基准。
    """
    if name in ON_DEMAND_ONLY:
        return None
    base = DUE_ROUNDS.get(name)
    if not base:
        return None
    if name == "deep_review":
        if _authoritative_cold_start() is True:
            return COLD_START_DEEP_REVIEW_ROUNDS
        # [2026-10-11 · ACC-OPS-092] 去时钟：原口径「活跃未修复>=2 **或** 24h 内有复发」中的
        #   第二项是一个**运行时钟读数**（time.time() 对比 last_seen），与零定时器口径冲突；
        #   且实测该 OR 项在活跃期恒真 ⇒ 「基准 10 轮」永不生效（自适应退化成固定 3 轮，
        #   与 DUE_ROUNDS 的声明不符）。现口径 = 原设计主判据「活跃未修复错误 >= 2」，纯计数。
        try:
            _st = _load(os.path.join(STATE, "strikes_db.json"), {})
            if isinstance(_st, dict):
                _active = 0
                for _k, _v in _st.items():
                    if not isinstance(_v, dict) or _v.get("status") == "dormant":
                        continue
                    if int(_v.get("count", 0) or 0) >= 2:
                        _active += 1
                if _active >= 2:
                    return 3
        except Exception:
            pass
    return int(base)


def _authoritative_cold_start():
    """Read runtime.cold_start from engine_state; mirror is fallback only."""
    try:
        evo_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "evo")
        if evo_dir not in sys.path:
            sys.path.insert(0, evo_dir)
        from engine_state import get_engine_state
        result = get_engine_state("/runtime/cold_start")
        if result.get("found") and isinstance(result.get("value"), bool):
            return result["value"]
    except Exception:
        pass
    mirror = _load(os.path.join(STATE, "self_mirror.json"), {})
    value = mirror.get("cold_start") if isinstance(mirror, dict) else None
    return value if isinstance(value, bool) else None


def due_list() -> list:
    rnd = _round_now()
    st  = _load(os.path.join(STATE, "cron_state.json"), {})
    lrr = st.get("last_run_round", {}) or {}
    out = []
    for name in PRIORITY:
        designed = rounds_for(name)
        if designed is None:
            continue
        record = classify_round_record(rnd, lrr.get(name), designed)
        if record["due"]:
            out.append({"name": name, "reason": record["reason"],
                        "delta": record["delta"],
                        "invalid": not record["valid"]})
    return out


# [ACC-OPS-106 2026-10-13 · 去饿死]
# 长任务 = **实跑必然超出钩子预算**者。实测：`keysync_extract` 71s（logs.db 已达 10.67 GB，
#   远超设计口径「~0.65 GB/天 × 3 天」）≫ 钩子预算 15/20s ⇒ 在钩子内**不可能跑完**。
# 处置：仍由**轮次/交互**触发（不是定时器、不是常驻循环），但**进程与钩子解耦**（detached）；
#   完成时由 diegin_cron 自己推进 last_run_round ⇒ 判据仍是轮次，不是墙上时钟。
DETACHED_JOBS = ("shalou_maintenance", "shalou_compaction")
# 在飞锁**不是判据**，只是并发保护（防同一长任务被叠加启动）；留自过期是防崩溃后永久卡住。
DETACHED_LOCK_TTL_S = 900


def _attempt_rounds() -> dict:
    st = _load(os.path.join(STATE, "cron_state.json"), {})
    v = st.get("last_attempt_round")
    return v if isinstance(v, dict) else {}


def _mark_attempt(name: str, rnd: int) -> None:
    """记「本轮尝试过」（成功与否都记）。失败**不推进** last_run_round，但绝不独占队首。"""
    p = os.path.join(STATE, "cron_state.json")
    try:
        st = _load(p, {})
        if not isinstance(st, dict):
            st = {}
        m = st.get("last_attempt_round")
        if not isinstance(m, dict):
            m = {}
        m[name] = int(rnd)
        st["last_attempt_round"] = m
        tmp = p + ".tmp_%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except Exception:
        pass


def _dispatch_round() -> int:
    st = _load(os.path.join(STATE, "cron_state.json"), {})
    try:
        return int(st.get("last_dispatch_round", 0) or 0)
    except Exception:
        return 0


def _mark_dispatch(rnd: int, name: str) -> None:
    p = os.path.join(STATE, "cron_state.json")
    try:
        st = _load(p, {})
        if not isinstance(st, dict):
            st = {}
        st["last_dispatch_round"] = int(rnd)
        st["last_dispatch_job"] = str(name)
        tmp = p + ".tmp_%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except Exception:
        pass


def _detached_inflight(name: str) -> bool:
    lk = os.path.join(STATE, ".longjob_%s.lock" % name)
    try:
        return (time.time() - os.path.getmtime(lk)) < DETACHED_LOCK_TTL_S
    except Exception:
        return False


def _spawn_detached(name: str, reason: str) -> dict:
    """脱离钩子预算执行（一次性进程，非常驻）。失败**如实报错**，不假装跑过。"""
    lk = os.path.join(STATE, ".longjob_%s.lock" % name)
    flags = 0
    for _f in ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP"):
        flags |= int(getattr(subprocess, _f, 0) or 0)
    try:
        with open(lk, "w", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "reason": reason}))
        subprocess.Popen([sys.executable, CRON, "run", name],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=flags, close_fds=True)
    except Exception as e:  # noqa: BLE001
        return {"ran": True, "name": name, "ok": False, "detached": False,
                "note": "detached spawn 失败: %s" % str(e)[:200]}
    return {"ran": True, "name": name, "ok": True, "detached": True,
            "note": "长任务已脱离钩子预算后台执行（完成由 diegin_cron 记 last_run_round）"}


def run_one(budget_s: int = 20) -> dict:
    """每轮最多跑 1 个到期 JOB。返回 {ran, name, ok, note}。

    [ACC-OPS-106 2026-10-13 去饿死] 选谁跑 = **最久未「尝试」者优先**
    （`cron_state::last_attempt_round` 最小；从未尝试 ⇒ -1），PRIORITY 仅作同值时次序。
    病根（实测）：固定取 PRIORITY 队首时，一个**永远跑不完**的任务会**恒居队首**，
    把同队列任务一起饿死 —— 2026-10-11 20:00 注销批任务后，keysync_extract 每轮超时、
    last_run_round 永不推进 ⇒ shalou_backup 被饿死 426 轮，G1 判红且**无修复路径**。
    纪律不变：失败**绝不假装成功**（不推进 last_run_round），只是**不再独占队首**。
    """
    scheduler_lock = FileProcessLock(os.path.join(STATE, ".scheduler.lock"))
    if not scheduler_lock.acquire():
        return {"ran": False, "skipped": [], "locked": True,
                "note": "另一自动调度进程持有运行锁，本轮 skipped"}
    try:
        # 拿锁后再判到期；另一进程可能已在锁外完成了本轮调度。
        rnd = _round_now()
        migration = migrate_round_ledger(rnd)
        if _dispatch_round() == rnd:
            return {"ran": False, "skipped": [], "migration": migration,
                    "note": "本轮自动调度已执行（round=%d）" % rnd}
        d = due_list()
        if not d:
            return {"ran": False, "skipped": [], "migration": migration,
                    "note": "无到期（轮次口径）"}
        att = _attempt_rounds()
        prio = {n: i for i, n in enumerate(PRIORITY)}
        d.sort(key=lambda x: (int(att.get(x["name"], -1)), prio.get(x["name"], 99)))
        pick = d[0]["name"]
        delta = int(d[0].get("delta", 0) or 0)
        skipped = [x["name"] for x in sorted(
            d[1:], key=lambda y: prio.get(y["name"], 99))]
        _mark_attempt(pick, rnd)
        if pick in DETACHED_JOBS:
            if _detached_inflight(pick):
                return {"ran": False, "skipped": skipped, "delta": delta,
                        "migration": migration,
                        "note": "长任务在飞（%s），本轮不叠发" % pick}
            r = _spawn_detached(pick, "rounds>=%s" % delta)
            if r.get("ok") and not r.get("skipped"):
                _mark_dispatch(rnd, pick)
            r.update({"skipped": skipped, "delta": delta,
                      "attempt_round": rnd, "migration": migration})
            return r
        t0 = time.time()
        try:
            p = subprocess.run(
                [sys.executable, CRON, "run-due", pick],
                capture_output=True, timeout=budget_s,
                text=True, encoding="utf-8", errors="replace")
            payload = {}
            for line in reversed((p.stdout or "").splitlines()):
                try:
                    candidate = json.loads(line)
                    if isinstance(candidate, dict):
                        payload = candidate
                        break
                except Exception:
                    continue
            if payload:
                ran = bool(payload.get("ran"))
                ok = bool(payload.get("ok")) if ran else (p.returncode == 0)
            else:
                # run-due 协议受损/子进程崩溃：必须作为失败暴露，不能伪装 skipped。
                ran, ok = True, False
            note = (payload.get("note") or p.stdout or p.stderr or "")[-300:]
            if ran:
                _mark_dispatch(rnd, pick)
        except subprocess.TimeoutExpired:
            ran, ok = False, False
            note = "timeout>%ds（已放弃，轮次不推进，下轮重试）" % budget_s
        return {"ran": ran, "name": pick, "ok": ok, "skipped": skipped,
                "delta": delta, "attempt_round": rnd,
                "elapsed": round(time.time() - t0, 1), "migration": migration,
                "note": note}
    finally:
        scheduler_lock.release()


def _emit(line: str) -> None:
    """[P0-3 2026-10-04 全去时间化] 统一打印入口：强制 UTF-8 落地。
    病根：带 emoji 的 note 在 GBK 控制台/管道下 print 抛 UnicodeEncodeError ⇒ 该轮 [SCHED:*] 标签整条丢失。"""
    try:
        print(line)
    except UnicodeEncodeError:
        try:
            sys.stdout.write(line.encode("utf-8", "replace").decode("utf-8") + "\n")
        except Exception:
            pass


def check_due_tasks(src: str = "hook", budget_s: int = 20) -> dict:
    """[P0-2 2026-10-04 全去时间化] 轮次驱动到期检查的唯一入口（G1 入口固化）。

    挂载点：**SessionStart + UserPromptSubmit**（UserPromptSubmit 计轮 ⇒ 轮次推进后立即到期检查）；
    Stop 不再调用（回合收尾不推进轮次，无需检查）。
    幂等：同一轮内重复调用不重复执行 —— run 成功后 diegin_cron 推进 last_run_round，轮次差归零。
    标签：5 个 [SCHED:*]（HOOK / DUE / SKIP / OVERDUE / DONE），全部经 _emit 强制 UTF-8。
    """
    _emit("[SCHED:HOOK] tick src=%s" % (src or "hook"))
    try:
        r = run_one(budget_s=budget_s)
    except Exception as e:  # noqa: BLE001 钩子路径：调度检查异常绝不阻断会话
        _emit("[SCHED:OVERDUE] <scheduler> fail %s" % str(e)[:200])
        return {"ran": False, "error": str(e)[:200]}
    if not r.get("ran"):
        _emit("[SCHED:SKIP] none")
        return r
    _emit("[SCHED:DUE] run %s delta=%s" % (r.get("name"), r.get("delta")))
    if r.get("ok"):
        _emit("[SCHED:DONE] %s ok elapsed=%ss" % (r.get("name"), r.get("elapsed")))
    else:
        _emit("[SCHED:OVERDUE] %s fail %s" % (r.get("name"), str(r.get("note", ""))[-160:]))
    for _s in (r.get("skipped") or []):
        _emit("[SCHED:SKIP] %s" % _s)
    return r


if __name__ == "__main__":
    # [P0-3] 强制 UTF-8 输出（管道/GBK 控制台兜底），保证 [SCHED:*] 标签必落地。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    _src = sys.argv[1] if len(sys.argv) > 1 else "hook"
    try:
        _budget = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    except Exception:
        _budget = 20
    _r = check_due_tasks(src=_src, budget_s=_budget)
    _emit("[SCHED:RESULT] " + json.dumps(_r, ensure_ascii=False))
