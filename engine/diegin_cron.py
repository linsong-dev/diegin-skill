#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""diegin_cron.py - P3-12 cron 批处理调度器（宕机时段维护 + 深度复盘 + 健康刷新）
用法:
  python diegin_cron.py due        # 检查并运行到期任务（供 Windows 计划任务调用）
  python diegin_cron.py run <job>  # 强制运行指定任务
  python diegin_cron.py status     # 查看 cron 状态
"""
import io, sys, os, json, datetime, subprocess, hashlib, shutil, re, time
from process_lock import FileProcessLock

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(BASE, "var", "state")
CRON_STATE = os.path.join(STATE, "cron_state.json")
HEALTH = os.path.join(BASE, "workspace", "rule_health.json")
AUDIT = os.path.join(BASE, "var", "logs", "diegin_audit.log")

def _resolve_codex_home():
    return os.path.abspath(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"))


def _resolve_dev_root():
    configured = os.environ.get("DGEN_DEV_ROOT") or os.environ.get("DEV_ROOT")
    if configured:
        return os.path.abspath(configured)
    portable_root = os.path.dirname(_resolve_codex_home())
    project_root = os.path.dirname(portable_root)
    return os.path.join(project_root, "开发")


# 维护任务的外部脚本根：运行版优先，回退源码库（脚本经 sync-eng/缓存同步落 bin）。
DEV_ROOT = _resolve_dev_root()
SRC_ROOT = os.environ.get("DGEN_SRC_ROOT") or os.path.join(DEV_ROOT, "本地源码库", "Diegin")


def _append_audit(msg):
    try:
        os.makedirs(os.path.dirname(AUDIT), exist_ok=True)
        try:
            from _audit_rotate import rotate_audit_log
            rotate_audit_log(AUDIT)
        except Exception:
            pass
        _ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        # [v1.3.1 S3-07] trace 行前缀：seq=- 不分配全局 event_seq（同钩子层口径）
        _pfx = ""
        if "[round=" not in msg:
            try:
                from evo.audit_v131 import resolve_round_id as _rri
                _ri = int(_rri(None))
                if _ri > 0:
                    _pfx = "[round=%d seq=-] " % _ri
            except Exception:
                _pfx = ""
        _line = _ts + " " + _pfx + msg + "\n"
        with open(AUDIT, "a", encoding="utf-8") as f:
            f.write(_line)
    except Exception:
        pass


def _load_state():
    if os.path.exists(CRON_STATE):
        try:
            with open(CRON_STATE, "r", encoding="utf-8-sig") as f:
                return json.load(f)
        except Exception:
            pass
    return {"last_run": {}, "failures": {}, "runs": {}, "history": [],
            "last_run_round": {}, "last_result": {}}


def _save_state(st):
    os.makedirs(STATE, exist_ok=True)
    tmp = CRON_STATE + ".tmp_%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CRON_STATE)


def _round_now():
    """读轮次单一真源（自照镜 round）。全去时间化 W0-2：到期判定只读轮次。

    不 import evo.holder，避免 cron 反向依赖认知层；只读同一份状态文件。
    """
    try:
        with open(os.path.join(STATE, "self_mirror.json"), "r", encoding="utf-8-sig") as f:
            return int((json.load(f) or {}).get("round", 0) or 0)
    except Exception:
        return 0


def _read_config():
    cfg = {}
    _cp = os.path.join(BASE, "config", "config.toml")
    if os.path.isfile(_cp):
        try:
            import tomllib
            with open(_cp, "rb") as f:
                cfg = tomllib.load(f)
        except Exception:
            pass
    # 零时间化后维护参数在 [maintenance]；兼容读取旧 [cron] 仅用于迁移期。
    cron_cfg = cfg.get("maintenance", {}) or cfg.get("cron", {}) or {}
    # [2026-10-11 · ACC-OPS-092 全去时间化终态] **不再读任何时钟刻度**。
    #   原 maintenance / deep_review / health / sync_guard / proc_audit /
    #   digest_snapshot / gates / doc_truth 的**小时刻度键**与宕机起止时刻 共九项，
    #   随 OS 计划任务注销一并退出运行 —— 调度刻度的唯一定义在 due_tasks.rounds_for（轮次）。
    #   此处只保留**非刻度**配置（脚本路径 / 快照目录与保留份数）。
    def _expand_path(value):
        text = str(value or "")
        return (text.replace("%DEV_ROOT%", DEV_ROOT)
                    .replace("%CODEX_HOME%", _resolve_codex_home()))

    return {
        "digest_snapshot_script": _expand_path(cron_cfg.get("digest_snapshot_script", "")),
        "shalou_backup_dir": _expand_path(cron_cfg.get(
            "shalou_backup_dir", os.path.join(DEV_ROOT, "备份", "shalou"))),
        "shalou_backup_keep": int(cron_cfg.get("shalou_backup_keep", 7) or 7),
        "shalou_backup_archive_keep": int(
            cron_cfg.get("shalou_backup_archive_keep", 7) or 7),
        "shalou_maintenance_apply": bool(cron_cfg.get("shalou_maintenance_apply", True)),
        "state_cleanup_apply": bool(cron_cfg.get("state_cleanup_apply", True)),
        "housekeeping_apply": bool(cron_cfg.get("housekeeping_apply", True)),
        "shalou_compaction_apply": bool(cron_cfg.get("shalou_compaction_apply", True)),
    }


def _job_downtime_maintenance(cfg):
    """宕机时段维护：规则 TTL/淘汰/复审 + 全量维护（run_maintenance）"""
    sys.path.insert(0, os.path.join(BASE, "engine"))
    sys.path.insert(0, os.path.join(BASE, "engine", "evo"))
    from evo.main import run_maintenance
    run_maintenance()
    return {"ok": True, "note": "宕机时段维护完成"}


def _job_deep_review(cfg):
    """深度复盘：对 strikes_db 失败教训做负向深挖，产出复盘报告（不新建规则）"""
    _st = {}
    _sp = os.path.join(STATE, "strikes_db.json")
    if os.path.exists(_sp):
        try:
            with open(_sp, "r", encoding="utf-8-sig") as f:
                _st = json.load(f)
        except Exception:
            pass
    sys.path.insert(0, os.path.join(BASE, "engine"))
    sys.path.insert(0, os.path.join(BASE, "engine", "evo"))
    from evo.reviewer import Reviewer
    from evo.main import _get_engine
    _rv = Reviewer(_get_engine())
    report = []
    for _etype, _info in _st.items():
        if not isinstance(_info, dict):
            continue
        _detail = str(_info.get("last_detail") or "")[:200]
        _signals = _rv._negative_deep_review({"status": "failed", "error_type": _etype, "detail": _detail, "error": _detail})
        report.append({"error_type": _etype, "count": _info.get("count", 0),
                       "detail": _detail, "signals": len(_signals)})
    _rp = os.path.join(STATE, "deep_review_report.json")
    _out = {"ts": datetime.datetime.now().isoformat(), "reviewed": report}
    with open(_rp, "w", encoding="utf-8") as f:
        json.dump(_out, f, ensure_ascii=False, indent=2)
    _append_audit(f"[CRON] deep_review 完成: {len(report)} 项失败教训复盘")
    return {"ok": True, "reviewed": len(report)}


def _job_lockdown_recovery(cfg):
    """运维手册 2.12 P1熔断恢复诊断：静默锁止后每6小时只读环境诊断；连续2次通过自动解除锁止"""
    sys.path.insert(0, os.path.join(BASE, "engine"))
    sys.path.insert(0, os.path.join(BASE, "engine", "evo"))
    from evo.tracker import BehaviorTracker
    from evo.main import _get_engine
    _bt = BehaviorTracker(_get_engine())
    _res = _bt.check_silent_lockdown_recovery()
    _append_audit("[CRON] lockdown_recovery 诊断: %s" % json.dumps(_res, ensure_ascii=False)[:200])
    return {"ok": True, "diagnosis": _res}


def _job_health_report(cfg):
    """健康刷新：cronFailureRate 由硬编码改为真实统计"""
    st = _load_state()
    # keysync_extract 已废弃为仅手动取证任务；历史失败只保留在审计里，
    # 不再作为当前自动调度健康率的分母或分子。
    excluded = set(LEGACY_MANUAL_JOBS)
    runs = sum(int(v or 0) for k, v in st.get("runs", {}).items()
               if k not in excluded)
    fails = sum(int(v or 0) for k, v in st.get("failures", {}).items()
                if k not in excluded)
    historical_fails = sum(int(v or 0) for k, v in st.get("failures", {}).items()
                           if k in excluded)
    rate = round(100.0 * fails / max(runs, 1))
    if os.path.exists(HEALTH):
        try:
            with open(HEALTH, "r", encoding="utf-8-sig") as f:
                health = json.load(f)
            health.setdefault("metrics", {})["cronFailureRate"] = {
                "value": rate, "count": runs,
                "desc": "当前自动调度失败率(失败%d/总%d；历史手动任务失败%d已隔离)"
                        % (fails, runs, historical_fails),
            }
            health["lastUpdated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
            with open(HEALTH, "w", encoding="utf-8") as f:
                json.dump(health, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
    return {"ok": True, "cronFailureRate": rate, "runs": runs,
            "failures": fails, "excluded_jobs": sorted(excluded),
            "excluded_historical_failures": historical_fails}




# ── 维护任务（2026-09-15 收口：由散落的独立 Windows 计划任务改为 cron JOBS 登记）──
# 背景：一致性守卫、进程审计、待办快照原先是**三个各自独立的计划任务**，散落在系统计划任务里，
#       既不在迭进的调度视野内，也无法统一观察成败（cron_state.json 只记 diegin_cron 自己的任务）。
#       现统一登记为 JOBS 成员 ⇒ 由 `DGEN-Cron-Batch` 单点驱动、统一留痕、统一健康统计。
# 约定：外部脚本一律走 bin\\（运行版优先、回退源码库）；均设超时；失败不抛出以免拖垮整批。

def _script_path(name):
    """解析维护脚本路径：运行版 bin 优先，回退源码库 bin。"""
    for _base in (BASE, SRC_ROOT):
        _p = os.path.join(_base, "bin", name)
        if os.path.isfile(_p):
            return _p
    return None


def _clean_env():
    """给 Windows PowerShell 5.1 一份干净的 PSModulePath。

    真实事故（2026-09-15）：从**非 PowerShell 父进程**（python）启动 powershell.exe 时，会继承
    PowerShell 7 的 PSModulePath（含 PS7 与 Codex 运行时的 Modules 路径）。Windows PowerShell 5.1
    会误加载 PS7 版 Microsoft.PowerShell.Utility 而失败 ⇒ `Get-FileHash` 直接消失 ⇒ sync.ps1 的
    Test-TreeDiff 参照集恒为空 ⇒ **每棵树都报 OK**（空集假绿）⇒ 自愈守卫恒报 CLEAN、差异永不告警。
    故：只保留 WindowsPowerShell 系路径。
    """
    _env = dict(os.environ)
    _p = _env.get("PSModulePath", "")
    if _p:
        _keep = [x for x in _p.split(os.pathsep) if x and "WindowsPowerShell" in x]
        if _keep:
            _env["PSModulePath"] = os.pathsep.join(_keep)
    return _env

def _run_ps(script, extra_args=None, timeout=1800):
    """以 Windows PowerShell 5.1 执行 .ps1，返回 (rc, stdout 尾部, stderr 尾部)。"""
    _args = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script]
    if extra_args:
        _args += list(extra_args)
    try:
        _r = subprocess.run(_args, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout, cwd=os.path.dirname(script),
                            env=_clean_env())
        return _r.returncode, (_r.stdout or "")[-1200:], (_r.stderr or "")[-400:]
    except subprocess.TimeoutExpired:
        return 124, "", "timeout after %ds" % timeout
    except Exception as _e:
        return 1, "", str(_e)[:300]


def _job_sync_guard(cfg):
    """一致性守卫：巡检规则/文档/缓存副本是否分叉，发现分叉即自动收敛并复检（消费 bin\\diegin_sync_guard.ps1）"""
    _sp = _script_path("diegin_sync_guard.ps1")
    if not _sp:
        return {"ok": False, "note": "diegin_sync_guard.ps1 未找到（bin 未同步？）"}
    _rc, _out, _err = _run_ps(_sp, None, 1800)
    _append_audit("[CRON] sync_guard rc=%s %s" % (_rc, (_out or _err or "").strip()[:200]))
    # 自愈后仍失败（守卫写 HEAL_FAILED）⇒ 本任务必须记为失败：
    # 否则「自动收敛失败」会以 ok=true 静默通过 —— 正是 ACC-OPS-016 要治的「失败无人知晓」。
    _ok = _rc == 0
    _note = ""
    _stp = os.path.join(os.path.dirname(os.path.dirname(SRC_ROOT)), "备份", "sync_guard", "last_status.txt")
    try:
        if _rc == 0 and os.path.isfile(_stp):
            # utf-8-sig：Windows PowerShell 5.1 的 Set-Content -Encoding UTF8 会写入 BOM，
            # 否则 note 首字符会带出 \ufeff（会污染审计日志与告警文本）。
            with open(_stp, "r", encoding="utf-8-sig", errors="replace") as _fh:
                _txt = (_fh.read() or "").strip()
            _line = _txt.splitlines()[-1] if _txt else ""
            if "HEAL_FAILED" in _line:
                _ok = False
                _note = _line[:200]
                _append_audit("[CRON] sync_guard 自愈失败：%s" % _note)
    except Exception as _e:
        _note = "status read failed: %s" % str(_e)[:120]
    return {"ok": _ok, "rc": _rc, "tail": _out.strip()[-600:], "note": _note}


def _job_proc_audit(cfg):
    """进程卫生审计（只审计不回收）：孤儿进程与重复实例组留痕，供人工判断。
    注意：脚本默认 -Reap 关闭；本任务**刻意不传 -Reap**（2026-09-15 误杀系统进程事故后定的纪律）。"""
    _sp = _script_path("diegin_proc_audit.ps1")
    if not _sp:
        return {"ok": False, "note": "diegin_proc_audit.ps1 未找到（bin 未同步？）"}
    _rc, _out, _err = _run_ps(_sp, None, 600)
    _append_audit("[CRON] proc_audit rc=%s %s" % (_rc, (_out or _err or "").strip()[:200]))
    return {"ok": _rc == 0, "rc": _rc, "tail": _out.strip()[-600:]}


def _job_digest_snapshot(cfg):
    """待办与断点每日快照（保留最近 14 份），原始为独立计划任务 DGEN-Digest-Snapshot。"""
    _cands = []
    if cfg.get("digest_snapshot_script"):
        _cands.append(cfg["digest_snapshot_script"])
    _cands += [
        os.path.join(os.path.dirname(os.path.dirname(SRC_ROOT)), "文档", "_snapshot_digest.ps1"),
        os.path.join(SRC_ROOT, "文档", "_snapshot_digest.ps1"),
        os.path.join(BASE, "文档", "_snapshot_digest.ps1"),
    ]
    _sp = None
    for _cand in _cands:
        if _cand and os.path.isfile(_cand):
            _sp = _cand
            break
    if not _sp:
        return {"ok": False, "note": "_snapshot_digest.ps1 未找到"}
    _rc, _out, _err = _run_ps(_sp, None, 300)
    _append_audit("[CRON] digest_snapshot rc=%s %s" % (_rc, (_out or _err or "").strip()[:200]))
    return {"ok": _rc == 0, "rc": _rc, "tail": _out.strip()[-400:]}

def _judge_gate_rc(rc):
    """闸门退出码 → (ok, gate_red, note)。纯函数，便于回归钉住。

    [ACC-OPS-052 2026-09-25] rc: 0=全绿 / 1=有闸门判红 / 2=闸门自身不可信（缺依赖）。
    **判红(1)是信息，不是运维失败** —— 否则 failures 长期非空、且批处理 rc=1 会让
    G1 的 os_task 判据跟着判红（闸门间交叉污染）。
    """
    try:
        _rc = int(rc)
    except Exception:
        return False, False, "闸门退出码不可解析: %r" % (rc,)
    return (_rc in (0, 1), _rc == 1,
            "" if _rc in (0, 1) else "闸门自身不可信（rc=%s：缺依赖/崩溃）" % _rc)


WORKLIST = os.path.join(STATE, "gate_worklist.json")
GATE_ESCALATE_AFTER = 3      # 连续 N 次判红 → 升级为恒常门待办（未修的红灯不允许无声滞留）


def _load_worklist():
    try:
        with open(WORKLIST, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_worklist(wl):
    try:
        with open(WORKLIST, "w", encoding="utf-8") as f:
            json.dump(wl, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _red_checks(results):
    """闸门 JSON 结果 → {「G1:os_task」: detail}（只取判红项）。"""
    out = {}
    for r in (results or []):
        g = str((r or {}).get("gate", "") or "").upper()
        if not g:
            continue
        _cs = (r or {}).get("checks") or []
        for ck in _cs:
            if not (ck or {}).get("ok"):
                out["%s:%s" % (g, (ck or {}).get("id"))] = str((ck or {}).get("detail") or "")[:200]
        if not _cs and str((r or {}).get("verdict") or "") not in ("ok", ""):
            out["%s:*" % g] = str((r or {}).get("reason") or (r or {}).get("summary") or "")[:200]
    return out


def _update_worklist(prev, red, now_iso, escalate_after=GATE_ESCALATE_AFTER):
    """闸门红灯台账：立案 / 计次 / 转绿结案。**纯函数**，便于回归钉住。

    返回 (worklist, events)；escalate/resolve 的副作用由调用方执行（保持可测）。

    ── 设计要点（ACC-OPS-054）────────────────────────────────────
    · 这是 G1-G5 的「修复路径」：只有「发现」没有「路径」时，红灯要么被无视、
      要么沦为无修复路径的恒红判据（ACC-OPS-029 已复发两次）。
    · **不立刻升级**：连续 `escalate_after` 次判红才立恒常门任务 ——
      单次抖动不该进用户待办（防噪声），但**连续不修必须进**。
    · **转绿自动结案**：修复一旦生效即闭环，不留手工尾巴。
    · 结案条目保留作审计（按 resolved_at 保留最近 40 条）。
    """
    wl = {k: dict(v) for k, v in (prev or {}).items()}
    events = []
    for k, detail in (red or {}).items():
        e = wl.get(k)
        if not e or e.get("status") != "open":
            e = {"first_red_at": now_iso, "red_runs": 0, "task_id": "", "status": "open"}
            wl[k] = e
        e["red_runs"] = int(e.get("red_runs", 0) or 0) + 1
        e["last_red_at"] = now_iso
        e["detail"] = detail
        if e["red_runs"] >= escalate_after and not e.get("task_id"):
            events.append({"kind": "escalate", "key": k, "detail": detail,
                           "red_runs": e["red_runs"]})
    for k, e in list(wl.items()):
        if e.get("status") != "open" or k in (red or {}):
            continue
        e["status"] = "resolved"
        e["resolved_at"] = now_iso
        if e.get("task_id"):
            events.append({"kind": "resolve", "key": k, "task_id": e.get("task_id")})
    _res = sorted([k for k, e in wl.items() if e.get("status") == "resolved"],
                  key=lambda _k: wl[_k].get("resolved_at") or "")
    for k in _res[:-40]:
        wl.pop(k, None)
    return wl, events


def _constancy():
    """恒常门实例（延迟导入：cron 平时不载引擎）。"""
    sys.path.insert(0, os.path.join(BASE, "engine"))
    sys.path.insert(0, os.path.join(BASE, "engine", "evo"))
    from evo.main import _get_constancy_inst
    return _get_constancy_inst()


def _escalate_to_constancy(ev):
    """把滞留的红灯立成恒常门待办（用户可见的修复入口）。返回 task_id 或 ""。"""
    try:
        _r = _constancy().begin(
            intent_summary="闸门红灯 %s（连续 %d 次判红）" % (ev.get("key"), ev.get("red_runs", 0)),
            completion_criteria=("判据转绿即由 diegin_cron 自动结案。判据=%s；现状=%s"
                                 % (ev.get("key"), ev.get("detail", "")))[:400],
            context={"source": "gate_worklist", "gate_check": ev.get("key", "")})
        return (_r or {}).get("task_id") or ""
    except Exception:
        return ""


def _complete_constancy(tid):
    if not tid:
        return False
    try:
        return bool(_constancy().complete(tid))
    except Exception:
        return False


def _job_gates(cfg):
    """独立闸门 G1-G6（2026-09-24 外部复核落地；G5/G6 见 ACC-OPS-054/061）。

    定位：**作者外部的裁判**。迭进自检（diegin_self_check）的判据空间 ⊆ 自己的设计空间，
    设计错误会同时污染被测对象与判据；本任务把「真值不在迭进内部」的判据外置成独立闸门。
    """
    _gp = os.path.join(BASE, "engine", "diegin_gate.py")
    if not os.path.isfile(_gp):
        return {"ok": False, "note": "diegin_gate.py 未找到"}
    try:
        # [ACC-OPS-054] 用 --json：台账要按 check 粒度立案，人读输出只作留痕
        _r = subprocess.run([sys.executable, _gp, "all", "--json"], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=1800, cwd=BASE, env=_clean_env())
    except subprocess.TimeoutExpired:
        return {"ok": False, "note": "闸门执行超时(1800s)"}
    _rc = _r.returncode
    _tail = ((_r.stdout or "") + ( _r.stderr or "")).strip()
    _res = []
    try:
        _res = (json.loads(_tail[_tail.index("{"):]) or {}).get("results") or []
    except Exception:
        _res = []
    _human = " | ".join("%s %s" % (x.get("gate"), x.get("summary") or x.get("verdict"))
                        for x in _res) or _tail.replace("\n", " ")[:200]
    _append_audit("[GATES] rc=%s %s" % (_rc, _human[:400]))
    # rc: 0=全绿 / 1=有闸门判红 / 2=闸门自身不可信（缺依赖）——三者都必须可见，不得「跳过当通过」。
    # ── [ACC-OPS-052 2026-09-25] 「判红」≠「运维失败」──────────────────────────
    # 病根：原实现 `ok = (rc == 0)` ⇒
    #   ① `failures["gates"]` 长期非空（实测 2 次），且因「失败不推进 last_run」而**每个
    #      批处理（30 分钟）重试一次**、只增不减 —— 与运维手册「failures 应恒为空」冲突；
    #   ② 批处理因此 rc=1 ⇒ 计划任务 `LastTaskResult=1` ⇒ **G1 的 os_task 判据判红**
    #      （实测 2026-09-25 00:33:29 G1 17/18）⇒ 闸门之间**交叉污染**：外部裁判的
    #      独立性被「判红这件事本身」破坏（判红的原因被当成了调度故障）。
    # 修法：rc=1 记为**警告**（判红是信息，不是运维失败），且仍**处处可见**：闸门日志
    #   （%DEV_ROOT%\备份\gates）+ 本处 `var/state/gate_warnings.json` + 审计行 +
    #   自照镜「外部闸门」真值源；rc=2/崩溃才是故障（缺依赖不得「跳过当通过」）。
    try:
        with open(os.path.join(STATE, "gate_warnings.json"), "w", encoding="utf-8") as _wf:
            json.dump({"ts": datetime.datetime.now().isoformat(), "rc": _rc,
                       "red": _rc == 1, "tail": _tail[-400:]}, _wf, ensure_ascii=False, indent=1)
    except Exception:
        pass
    # ── [ACC-OPS-054] 修复路径：红灯立案 / 连续判红升级 / 转绿自动结案 ──────────
    #   无此环时判红只进日志 ⇒「有闸门、无修复路径」（ACC-OPS-029 已复发两次：
    #   第一次是 G3 旧 C1 判据本身无修复路径；第二次是本轮 4 源长期无判据）。
    _now = datetime.datetime.now().isoformat()
    _wl, _events = _update_worklist(_load_worklist(), _red_checks(_res), _now)
    _esc, _closed = [], []
    for _e in _events:
        if _e["kind"] == "escalate":
            _tid = _escalate_to_constancy(_e)
            if _tid:
                _wl[_e["key"]]["task_id"] = _tid
                _esc.append("%s->%s" % (_e["key"], _tid))
        else:
            if _complete_constancy(_e.get("task_id")):
                _closed.append(_e["key"])
            else:
                _wl.get(_e["key"], {})["task_id"] = ""
    _save_worklist(_wl)
    if _esc:
        _append_audit("[GATES] 红灯升级为恒常门待办: %s" % ", ".join(_esc))
    if _closed:
        _append_audit("[GATES] 转绿自动结案: %s" % ", ".join(_closed))
    _ok, _red, _note = _judge_gate_rc(_rc)
    return {"ok": _ok, "rc": _rc, "gate_red": _red, "note": _note,
            "worklist_open": sum(1 for _e in _wl.values() if _e.get("status") == "open"),
            "escalated": _esc, "closed": _closed, "tail": _human[-800:]}


def _job_doc_truth(cfg):
    """文档完整性 [2026-10-18]：三份 v1.3.4 真源（迭进=唯一开发真源；沙漏/手册=真源引用），漂移即记为失败并写入 cron_state。

    真值在迭进之外：三份真源 `.txt`（`%真源目录%`）。判据实体（`真源校验.py`）
    留在 `%DEV_ROOT%\\文档\\`，本任务**只调 bin 薄包装**，不复制判据
    —— 复制即制造第二个真源，正是这条判据要治的病。
    退出码三态必须都可见，不得「跳过当通过」：
      0 = 一致（通过）｜ 1 = 漂移 / 未登记副本（失败）｜ 2 = 不可判（缺依赖，**失败**）
    """
    _sp = _script_path("diegin_doc_truth.ps1")
    if not _sp:
        return {"ok": False, "note": "diegin_doc_truth.ps1 未找到（bin 未同步？缺依赖 ⇒ 不可判）"}
    _rc, _out, _err = _run_ps(_sp, None, 600)
    _tail = (_out or _err or "").strip()
    _bad = [l.strip() for l in _tail.splitlines() if l.strip().startswith(("!!", "~"))]
    _append_audit("[CRON] doc_truth rc=%s %s" % (_rc, " | ".join(_bad[:4]) or _tail[-200:]))
    if _rc == 0:
        return {"ok": True, "rc": 0, "tail": _tail[-400:]}
    if _rc == 1:
        return {"ok": False, "rc": 1,
                "note": "真源漂移 / 未登记副本：%s" % ("；".join(_bad[:4]) or _tail[-300:]),
                "tail": _tail[-400:]}
    return {"ok": False, "rc": _rc,
            "note": "**不可判**（rc=%s，不得当绿）：%s" % (_rc, _tail[-300:]),
            "tail": _tail[-400:]}


def _job_keysync_extract(cfg):
    """[A1 2026-10-05] logs.db 只读提取：真独有内容沉淀为长期小台账。

    病根：logs.db（bifrost-http）是 3 天滚动窗（config.json::logs_store.retention_days=3），
    记录生成后 3 天内不提取即永久丢失。工具自身只读（mode=ro + query_only=1），
    写入带时间戳的新目录，绝不改动源库、绝不覆盖旧产物。
    轮次刻度见 due_tasks.DUE_ROUNDS["keysync_extract"]=200（≈2.8h ≪ 3 天窗口）。
    """
    _script = os.path.join(DEV_ROOT, "TOOL", "keysync_extract_logs.py")
    if not os.path.isfile(_script):
        return {"ok": False, "note": "提取器不存在: %s" % _script}
    try:
        _p = subprocess.run([sys.executable, _script], capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return {"ok": False, "note": "提取超时(>120s)；轮次不推进，下轮重试"}
    _lines = (getattr(_p, "stdout", b"") or b"").decode("utf-8", "replace").strip().splitlines()
    _note = _lines[-1].strip() if _lines else ""
    if _p.returncode != 0:
        _err = (getattr(_p, "stderr", b"") or b"").decode("utf-8", "replace").strip().splitlines()
        _note = (_err[-1].strip() if _err else _note) or _note
    return {"ok": _p.returncode == 0, "rc": _p.returncode, "note": _note[:200]}


def _purge_backup_archive(archive_dir, keep):
    """Physically remove only old complete archive pairs under the explicit archive dir."""
    keep = max(1, int(keep or 1))
    result = {
        "ok": True,
        "archive_dir": os.path.abspath(archive_dir),
        "keep": keep,
        "candidates": 0,
        "deleted": 0,
        "bytes_freed": 0,
        "deleted_files": [],
        "errors": [],
    }
    if not os.path.isdir(archive_dir):
        result["errors"].append("archive_dir_missing")
        result["ok"] = False
        return result
    name_re = re.compile(r"^memory_r\d+_e(?:\d+|timestamp_\d{8}_\d{6})\.db$")
    rows = []
    for name in os.listdir(archive_dir):
        if not name_re.fullmatch(name):
            continue
        path = os.path.join(archive_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            rows.append((os.stat(path).st_mtime_ns, name))
        except OSError as exc:
            result["errors"].append("%s:stat:%s" % (name, str(exc)[:80]))
    rows.sort(reverse=True)
    result["candidates"] = len(rows)
    for _, name in rows[keep:]:
        path = os.path.join(archive_dir, name)
        sidecar = path + ".json"
        try:
            size = os.path.getsize(path)
            os.remove(path)
            result["deleted"] += 1
            result["bytes_freed"] += size
            result["deleted_files"].append(name)
            if os.path.isfile(sidecar):
                os.remove(sidecar)
        except OSError as exc:
            result["errors"].append("%s:%s" % (name, str(exc)[:120]))
    if result["errors"]:
        result["ok"] = False
    return result


_BACKUP_TMP_RE = re.compile(
    r"^(memory_r\d+_e(?:\d+|timestamp_\d{8}_\d{6})\.db)"
    r"\.tmp_(\d+)(?:-(?:shm|wal|journal))?$"
)


def _pid_is_alive(pid):
    """Conservative PID liveness probe used only to protect in-flight backups."""
    try:
        pid = int(pid)
    except Exception:
        return True
    if pid <= 0:
        return True
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return ctypes.get_last_error() == 5
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True
                return int(code.value) == 259
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _quarantine_stale_backup_temps(
    backup_dir, archive_dir, *, now=None, min_age_s=1800, retain_days=7
):
    """Move dead-PID backup temporaries to recoverable quarantine, then age-purge."""
    now = time.time() if now is None else float(now)
    quarantine_root = os.path.join(archive_dir, "_orphan_backup_tmp")
    result = {
        "ok": True,
        "candidates": 0,
        "quarantined": 0,
        "quarantined_bytes": 0,
        "purged": 0,
        "bytes_freed": 0,
        "live_skipped": 0,
        "young_skipped": 0,
        "quarantine_dir": quarantine_root,
        "errors": [],
    }
    groups = {}
    try:
        names = os.listdir(backup_dir)
    except OSError as exc:
        result["ok"] = False
        result["errors"].append("list:%s" % str(exc)[:120])
        return result
    for name in names:
        match = _BACKUP_TMP_RE.fullmatch(name)
        if not match:
            continue
        path = os.path.join(backup_dir, name)
        if not os.path.isfile(path):
            continue
        key = (match.group(1), int(match.group(2)))
        groups.setdefault(key, []).append(path)

    movable = []
    for (_stem, pid), paths in groups.items():
        result["candidates"] += len(paths)
        if _pid_is_alive(pid):
            result["live_skipped"] += len(paths)
            continue
        ages = []
        for path in paths:
            try:
                ages.append(now - os.stat(path).st_mtime)
            except OSError as exc:
                result["errors"].append(
                    "%s:stat:%s" % (os.path.basename(path), str(exc)[:80])
                )
        if len(ages) != len(paths):
            continue
        if min(ages) < float(min_age_s):
            result["young_skipped"] += len(paths)
            continue
        movable.append((pid, paths))

    if movable:
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        target_dir = os.path.join(quarantine_root, stamp)
        manifest = {
            "schema": "diegin.backup_orphan_quarantine.v1",
            "quarantined_at": datetime.datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
            "retain_days": int(retain_days),
            "files": [],
        }
        try:
            os.makedirs(target_dir, exist_ok=True)
            for pid, paths in movable:
                for source in paths:
                    try:
                        stat = os.stat(source)
                        target = os.path.join(target_dir, os.path.basename(source))
                        if os.path.exists(target):
                            target += ".%d" % len(manifest["files"])
                        os.replace(source, target)
                        manifest["files"].append({
                            "source_name": os.path.basename(source),
                            "quarantined_name": os.path.basename(target),
                            "pid": pid,
                            "bytes": int(stat.st_size),
                            "mtime_ns": int(stat.st_mtime_ns),
                        })
                        result["quarantined"] += 1
                        result["quarantined_bytes"] += int(stat.st_size)
                    except OSError as exc:
                        result["errors"].append(
                            "%s:move:%s" % (os.path.basename(source), str(exc)[:80])
                        )
            manifest_path = os.path.join(target_dir, "manifest.json")
            tmp_manifest = manifest_path + ".tmp_%d" % os.getpid()
            with open(tmp_manifest, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(manifest, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_manifest, manifest_path)
        except OSError as exc:
            result["errors"].append("quarantine:%s" % str(exc)[:120])

    cutoff = now - max(1, int(retain_days)) * 86400
    if os.path.isdir(quarantine_root):
        for name in os.listdir(quarantine_root):
            path = os.path.join(quarantine_root, name)
            if not os.path.isdir(path):
                continue
            try:
                manifest_path = os.path.join(path, "manifest.json")
                if not os.path.isfile(manifest_path):
                    continue
                with open(manifest_path, "r", encoding="utf-8") as handle:
                    manifest = json.load(handle)
                if not isinstance(manifest, dict) or (
                    manifest.get("schema") != "diegin.backup_orphan_quarantine.v1"
                ):
                    continue
                if os.stat(path).st_mtime > cutoff:
                    continue
                size = sum(
                    int(os.stat(os.path.join(root, file_name)).st_size)
                    for root, _dirs, files in os.walk(path)
                    for file_name in files
                )
                shutil.rmtree(path)
                result["purged"] += 1
                result["bytes_freed"] += size
            except OSError as exc:
                result["errors"].append(
                    "%s:purge:%s" % (name, str(exc)[:80])
                )
    if result["errors"]:
        result["ok"] = False
    return result


def _job_shalou_backup(cfg):
    """[B1 2026-10-05] Shalou memory.db 在线快照（轮次驱动，零定时器）。

    病根：memory.db 是 **WAL 模式** —— Copy-Item 会拷到未经 checkpoint 的**半截库**；
    且全仓从未设过 memory.db 备份机制（沙漏真源 §7.3 原为纸面条款，运行未实现）。
    正确原语：sqlite3 在线备份 API（只读源库 + 原子落盘），与运行时并发安全。
    刻度：due_tasks.DUE_ROUNDS["shalou_backup"]=40（轮次口径；不新增任何定时器）。
    """
    import sqlite3
    _ch = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    _src = os.path.join(_ch, "shalou", "memory.db")
    if not os.path.isfile(_src):
        return {"ok": False, "note": "memory.db 不存在: %s" % _src}
    _dir = cfg.get("shalou_backup_dir") or os.path.join(DEV_ROOT, "备份", "shalou")
    try:
        _keep = int(cfg.get("shalou_backup_keep") or 7)
    except Exception:
        _keep = 7
    try:
        _archive_keep = int(cfg.get("shalou_backup_archive_keep") or 7)
    except Exception:
        _archive_keep = 7
    os.makedirs(_dir, exist_ok=True)
    _archive = os.path.join(_dir, "archive")
    os.makedirs(_archive, exist_ok=True)
    _orphan_result = _quarantine_stale_backup_temps(_dir, _archive)
    _append_audit(
        "[CRON] shalou_backup orphan_tmp candidates=%s quarantined=%s "
        "quarantined_bytes=%s purged=%s bytes_freed=%s ok=%s"
        % (
            _orphan_result.get("candidates"), _orphan_result.get("quarantined"),
            _orphan_result.get("quarantined_bytes"), _orphan_result.get("purged"),
            _orphan_result.get("bytes_freed"), _orphan_result.get("ok"),
        )
    )
    _rnd = _round_now()
    # 同一轮已有完整快照：复用，绝不因重试生成内容相同的新文件。
    _prior = sorted(
        f for f in os.listdir(_dir)
        if re.fullmatch(r"memory_r%06d_e\d+\.db" % _rnd, f))
    for _name in _prior:
        _path = os.path.join(_dir, _name)
        try:
            _con = sqlite3.connect(
                "file:" + os.path.abspath(_path).replace("\\", "/") + "?mode=ro",
                uri=True, timeout=2.0)
            try:
                _ok = str(_con.execute("PRAGMA quick_check").fetchone()[0]).lower() == "ok"
            finally:
                _con.close()
            if _ok:
                _archive_result = _purge_backup_archive(_archive, _archive_keep)
                _append_audit("[CRON] shalou_backup 复用本轮快照 %s" % _name)
                _append_audit(
                    "[CRON] shalou_backup archive_purge keep=%s deleted=%s bytes=%s ok=%s"
                    % (_archive_keep, _archive_result.get("deleted"),
                       _archive_result.get("bytes_freed"), _archive_result.get("ok")))
                return {"ok": bool(_archive_result.get("ok")),
                        "note": (None if _archive_result.get("ok")
                                 else "archive_purge_failed"),
                        "file": _name, "reused": True,
                        "round": _rnd, "kept": len(_prior),
                        "orphan_reconcile": _orphan_result,
                        "archive_purge": _archive_result}
            raise RuntimeError("stale round snapshot failed quick_check")
        except Exception:
            # 坏快照移入可恢复归档；不能拿它冒充成功，也不能直接删除。
            try:
                _bad = os.path.join(_archive, _name + ".invalid")
                if os.path.exists(_bad):
                    _bad += ".%d" % os.getpid()
                os.replace(_path, _bad)
            except Exception:
                pass

    _seq = None
    try:
        _con = sqlite3.connect(
            "file:" + os.path.abspath(_src).replace("\\", "/") + "?mode=ro",
            uri=True, timeout=2.0)
        try:
            _row = _con.execute(
                "SELECT value FROM meta_counter WHERE key='event_seq'").fetchone()
            _seq = int(_row[0]) if _row else None
        finally:
            _con.close()
    except Exception:
        _seq = None
    if _seq is None:
        # 仅文件名兜底，不参与任何运行判据（真源 §15.2 允许）。
        _name = "memory_r%06d_e_timestamp_%s.db" % (
            _rnd, datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    else:
        _name = "memory_r%06d_e%06d.db" % (_rnd, _seq)
    _dst = os.path.join(_dir, _name)
    if os.path.exists(_dst):
        return {"ok": False, "note": "目标快照已存在但未通过复用校验: %s" % _name}
    _tmp = _dst + ".tmp_%d" % os.getpid()
    _s = None
    _d = None
    try:
        _s = sqlite3.connect(
            "file:" + os.path.abspath(_src).replace("\\", "/") + "?mode=ro",
            uri=True, timeout=30.0)
        _s.execute("PRAGMA query_only=1")
        _d = sqlite3.connect(_tmp, timeout=30.0)
        _s.backup(_d)
        _d.commit()
        _check = str(_d.execute("PRAGMA integrity_check").fetchone()[0]).lower()
        if _check != "ok":
            raise RuntimeError("backup integrity_check=%s" % _check)
        _d.close(); _d = None
        _s.close(); _s = None
        os.replace(_tmp, _dst)
    except Exception as _e:
        if _d is not None:
            try: _d.close()
            except Exception: pass
        if _s is not None:
            try: _s.close()
            except Exception: pass
        try:
            if os.path.exists(_tmp):
                _bad = os.path.join(
                    _archive, os.path.basename(_tmp) + ".rejected")
                os.replace(_tmp, _bad)
        except Exception:
            pass
        return {"ok": False, "note": "快照失败: %s" % str(_e)[:160]}

    with open(_dst, "rb") as _fh:
        _h = hashlib.sha256()
        for _chunk in iter(lambda: _fh.read(1024 * 1024), b""):
            _h.update(_chunk)
    _sha = _h.hexdigest()
    _receipt = {
        "round": _rnd, "event_seq": _seq, "file": _name,
        "sha256": _sha, "bytes": os.path.getsize(_dst),
        "integrity_check": "ok",
        "filename_note": ("round+event_seq" if _seq is not None
                          else "timestamp only; filename is not a runtime criterion"),
    }
    _rp = _dst + ".json"
    _rtmp = _rp + ".tmp_%d" % os.getpid()
    try:
        with open(_rtmp, "w", encoding="utf-8") as _fh:
            json.dump(_receipt, _fh, ensure_ascii=False, indent=2)
        os.replace(_rtmp, _rp)
    except Exception:
        pass

    _all = sorted(f for f in os.listdir(_dir) if f.startswith("memory_") and f.endswith(".db"))
    _pruned = 0
    if len(_all) > _keep:
        def _order(f):
            _m = re.search(r"memory_r(\d+)_e(\d+)\.db$", f)
            if _m:
                return (int(_m.group(1)), int(_m.group(2)), f)
            _m = re.search(r"memory_(\d+)", f)
            return (int(_m.group(1)) if _m else -1, -1, f)
        # 当前新建快照必须永远排除在候选外。轮次命名空间重置后，新轮次数字
        # 会小于旧账本；若直接按轮次升序剪枝，新快照会被误判为最旧并移走。
        _candidates = [f for f in _all if f != os.path.basename(_dst)]
        _ordered = sorted(_candidates, key=_order)
        for _f in _ordered[:max(0, len(_all) - _keep)]:
            try:
                _target = os.path.join(_archive, _f)
                if os.path.exists(_target):
                    _target += ".%d" % os.getpid()
                os.replace(os.path.join(_dir, _f), _target)
                _side = os.path.join(_dir, _f + ".json")
                if os.path.exists(_side):
                    os.replace(_side, _target + ".json")
                _pruned += 1
            except Exception:
                pass
    _mb = os.path.getsize(_dst) / 1048576.0
    _archive_result = _purge_backup_archive(_archive, _archive_keep)
    _append_audit("[CRON] shalou_backup -> %s (%.1f MB, 归档旧快照 %d, sha256=%s)"
                  % (os.path.basename(_dst), _mb, _pruned, _sha[:12]))
    _append_audit(
        "[CRON] shalou_backup archive_purge keep=%s deleted=%s bytes=%s ok=%s"
        % (_archive_keep, _archive_result.get("deleted"),
           _archive_result.get("bytes_freed"), _archive_result.get("ok")))
    return {"ok": bool(_archive_result.get("ok")),
            "note": (None if _archive_result.get("ok")
                     else "archive_purge_failed"),
            "file": os.path.basename(_dst), "mb": round(_mb, 1),
            "sha256": _sha, "event_seq": _seq, "round": _rnd,
            "kept": min(len(_all), _keep), "archived_old": _pruned,
            "orphan_reconcile": _orphan_result,
            "archive_purge": _archive_result}


def _run_python_json(script_name, args, *, marker=None, timeout=180):
    """Run a maintenance helper and parse its single machine-readable result."""
    script = os.path.join(BASE, "engine", script_name)
    if not os.path.isfile(script):
        return {"ok": False, "note": "helper_not_found", "script": script}
    try:
        proc = subprocess.run(
            [sys.executable, script, *args],
            cwd=BASE,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1, int(timeout)),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "note": "timeout", "timeout_s": int(timeout)}
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    if proc.returncode != 0:
        return {
            "ok": False,
            "rc": proc.returncode,
            "note": (stderr or stdout)[-400:] or "helper_failed",
        }
    try:
        if marker:
            rows = [line for line in stdout.splitlines() if marker in line]
            if not rows:
                raise ValueError("result marker not found")
            payload = rows[-1].split(marker, 1)[1].strip()
        else:
            payload = stdout.splitlines()[-1].strip()
        result = json.loads(payload)
    except Exception as exc:
        return {"ok": False, "note": "invalid_json_result: %s" % str(exc)[:160],
                "stdout_tail": stdout[-400:], "stderr_tail": stderr[-200:]}
    if not isinstance(result, dict):
        return {"ok": False, "note": "json_result_not_object"}
    return {"ok": True, "result": result}


def _job_shalou_maintenance(cfg):
    """Apply bounded, reversible Shalou cleanup on the round schedule."""
    apply = bool(cfg.get("shalou_maintenance_apply", True))
    args = (["--apply"] if apply else []) + ["--round", str(_round_now())]
    out = _run_python_json("shalou_maintenance.py", args,
                           marker="RESULT ", timeout=180)
    if not out.get("ok"):
        return out
    result = out["result"]
    _append_audit(
        "[CRON] shalou_maintenance mode=%s active=%s->%s planned=%s applied=%s"
        % (result.get("mode"), result.get("active_before"),
           result.get("active_after"), result.get("planned"),
           result.get("applied"))
    )
    if result.get("ok") is False:
        return {"ok": False, "note": result.get("error") or "maintenance_failed",
                "result": result}
    return {
        "ok": True,
        "mode": result.get("mode"),
        "active_before": result.get("active_before"),
        "active_after": result.get("active_after"),
        "planned": result.get("planned", 0),
        "applied": result.get("applied", 0),
        "sources": result.get("sources", []),
    }


def _job_state_cleanup(cfg):
    """Archive resolved dormant strikes without physically deleting history."""
    apply = bool(cfg.get("state_cleanup_apply", True))
    args = (["--apply"] if apply else []) + ["--json"]
    out = _run_python_json("diegin_state_cleanup.py", args, timeout=60)
    if not out.get("ok"):
        return out
    result = out["result"]
    _append_audit(
        "[CRON] state_cleanup mode=%s live=%s->%s moved=%s"
        % (result.get("mode"), result.get("live_count"),
           result.get("live_count_after", result.get("live_count")),
           result.get("moved", result.get("move_count", 0)))
    )
    if result.get("ok") is False:
        return {"ok": False, "note": result.get("error") or "state_cleanup_failed",
                "result": result}
    return {
        "ok": True,
        "mode": result.get("mode"),
        "live_count": result.get("live_count"),
        "archive_count": result.get("archive_count"),
        "moved": result.get("moved", result.get("move_count", 0)),
    }


def _job_housekeeping(cfg):
    """Quarantine generated temporaries; state/backups are report-only."""
    apply = bool(cfg.get("housekeeping_apply", True))
    args = (["--apply"] if apply else []) + ["--json"]
    out = _run_python_json("diegin_housekeeping.py", args, timeout=120)
    if not out.get("ok"):
        return out
    result = out["result"]
    _append_audit(
        "[CRON] housekeeping mode=%s planned=%s moved=%s bytes=%s purged=%s freed=%s"
        % (
            result.get("mode"), result.get("planned"), result.get("moved"),
            result.get("moved_bytes"), result.get("purged"),
            result.get("bytes_freed"),
        )
    )
    if result.get("ok") is False:
        return {
            "ok": False,
            "note": result.get("error") or "housekeeping_failed",
            "result": result,
        }
    return result


def _job_shalou_compaction(cfg):
    """Back up first, then run reversible dedupe/consolidation/compaction."""
    apply = bool(cfg.get("shalou_compaction_apply", True))
    backup = None
    if apply:
        backup = _job_shalou_backup(cfg)
        if not backup.get("ok"):
            return {
                "ok": False,
                "note": "pre_compaction_backup_failed",
                "backup": backup,
            }
    args = (["--apply"] if apply else []) + ["--round", str(_round_now())]
    out = _run_python_json(
        "shalou_compaction.py",
        args,
        marker="SHALOU_COMPACTION_RESULT=",
        timeout=600,
    )
    if not out.get("ok"):
        return out
    result = out["result"]
    dedupe = result.get("dedupe") or {}
    consolidate = result.get("consolidate") or {}
    compact = result.get("compact") or {}
    affected = sum(
        int((item or {}).get("affected", 0) or 0)
        for item in compact.values()
        if isinstance(item, dict)
    )
    _append_audit(
        "[CRON] shalou_compaction mode=%s dedupe=%s consolidated=%s compact_affected=%s"
        % (result.get("mode"), dedupe.get("archived", 0),
           consolidate.get("promoted", 0), affected)
    )
    if result.get("ok") is False:
        return {
            "ok": False,
            "note": result.get("error") or "compaction_failed",
            "result": result,
            "backup": backup,
        }
    return {
        "ok": True,
        "mode": result.get("mode"),
        "round": result.get("round"),
        "dedupe": dedupe,
        "consolidate": consolidate,
        "compact": compact,
        "backup": backup,
    }


JOBS = {
    # [2026-10-11 · ACC-OPS-092] 只保留**任务实体**；设计刻度一律走 due_tasks.rounds_for（轮次）。
    #   原先每项的**小时刻度**与执行窗口（含 23:00-06:00）已随零定时器终态删除。
    "gates": {"fn": _job_gates},
    "doc_truth": {"fn": _job_doc_truth},
    "downtime_maintenance": {"fn": _job_downtime_maintenance},
    "deep_review": {"fn": _job_deep_review},
    "health_report": {"fn": _job_health_report},
    "lockdown_recovery": {"fn": _job_lockdown_recovery},
    "sync_guard": {"fn": _job_sync_guard},
    "proc_audit": {"fn": _job_proc_audit},
    "digest_snapshot": {"fn": _job_digest_snapshot},
    "shalou_backup": {"fn": _job_shalou_backup},
    "shalou_maintenance": {"fn": _job_shalou_maintenance},
    "state_cleanup": {"fn": _job_state_cleanup},
    "housekeeping": {"fn": _job_housekeeping},
    "shalou_compaction": {"fn": _job_shalou_compaction},
}

# 已废弃能力仅保留显式历史命令；自动 due 只遍历 JOBS，绝不会触达此表。
LEGACY_MANUAL_JOBS = {
    "keysync_extract": {"fn": _job_keysync_extract},
}


def _record_failure(st, name, err, result=None):
    """统一的失败记账（异常与「任务自报 ok=False」两路共用）。"""
    st["failures"][name] = st["failures"].get(name, 0) + 1
    st["history"].append({"job": name, "ts": datetime.datetime.now().isoformat(),
                          "ok": False, "error": str(err)[:200]})
    st["history"] = st["history"][-200:]
    if result is not None:
        st.setdefault("last_result", {})[name] = result
    _save_state(st)
    _append_audit(f"[CRON] {name} 失败: {err}")
    print(f"[CRON] {name} 失败: {err}")
    out = {"job": name, "ran": True, "ok": False, "error": str(err)[:200]}
    if result is not None:
        out["result"] = result
    return out


def _rounds_for(name):
    """设计轮次（唯一真源：due_tasks.rounds_for）。读不到 ⇒ None（缺依赖不得当通过）。"""
    try:
        _ed = os.path.join(BASE, "engine")
        if _ed not in sys.path:
            sys.path.insert(0, _ed)
        import due_tasks as _dt  # noqa: E402
        return _dt.rounds_for(name)
    except Exception:
        return None


def _round_due(name):
    """轮次到期判定（唯一口径，已无任何时钟参与）。

    读不到刻度 ⇒ **不执行**并留审计（缺依赖不得当通过；绝不用时间口径凑结论）。
    无记账 ⇒ 视为到期（补跑）；成功后 run_job 写 last_run_round。
    """
    _n = _rounds_for(name)
    if _n is None:
        _append_audit("[CRON] rounds_unavailable %s => skip（缺依赖，不得当通过）" % name)
        return False
    _st = _load_state()
    _lrr = (_st.get("last_run_round") or {}).get(name)
    if _lrr is None:
        return True
    _rnd = int(_round_now() or 0)
    if _rnd <= 0:
        _append_audit("[CRON] round_unavailable %s => requeue" % name)
        return False
    try:
        _last = int(_lrr)
    except (TypeError, ValueError, OverflowError):
        _append_audit(
            "[CRON] invalid_last_run_round %s value=%r => requeue"
            % (name, _lrr))
        return True
    if _last < 0 or _last > _rnd:
        _append_audit(
            "[CRON] round_regression %s last=%s now=%s => requeue"
            % (name, _last, _rnd))
        return True
    return (_rnd - _last) >= int(_n)


_RETAINED_CLEANUP_JOBS = {
    "shalou_maintenance",
    "shalou_backup",
    "state_cleanup",
    "housekeeping",
    "shalou_compaction",
}


def _attach_cleanup_ledger(name, result):
    if name not in _RETAINED_CLEANUP_JOBS:
        return result
    try:
        from cleanup_ledger import record_cleanup
        receipt = record_cleanup(name, round_id=_round_now(), result=result)
    except Exception as exc:
        receipt = {
            "ok": False,
            "recorded": False,
            "error": type(exc).__name__,
        }
    if isinstance(result, dict):
        output = dict(result)
        output["cleanup_ledger"] = receipt
        return output
    return {"result": result, "cleanup_ledger": receipt}


def run_job(name, cfg, force=False):
    job = JOBS[name]
    lock = FileProcessLock(os.path.join(STATE, ".job_%s.lock" % name))
    if not lock.acquire():
        return {"job": name, "ran": False, "skipped": True,
                "reason": "job_locked", "lock_conflict": True}
    try:
        # 拿锁后重新读取状态并再次判到期，避免“锁外预判后被另一进程跑掉”。
        st = _load_state()
        if not force and not _round_due(name):
            return {"job": name, "ran": False, "skipped": True,
                    "reason": "not_due"}
        st["runs"][name] = st["runs"].get(name, 0) + 1
        try:
            result = job["fn"](cfg)
        except Exception as e:
            result = _attach_cleanup_ledger(
                name,
                {"ok": False, "error": str(e)[:200]},
            )
            return _record_failure(st, name, str(e)[:200])
        result = _attach_cleanup_ledger(name, result)
        # 任务自报失败也记失败；锁冲突与未到期不算失败。
        if isinstance(result, dict) and result.get("ok") is False:
            return _record_failure(
                st, name, str(result.get("note") or result)[:200], result)
        st["last_run"][name] = datetime.datetime.now().isoformat()
        st.setdefault("last_run_round", {})[name] = _round_now()
        st.setdefault("last_result", {})[name] = result
        st["history"].append({"job": name,
                              "ts": datetime.datetime.now().isoformat(),
                              "ok": True})
        st["history"] = st["history"][-200:]
        _save_state(st)
        _append_audit(f"[CRON] {name} 成功")
        print(f"[CRON] {name} 完成: {json.dumps(result, ensure_ascii=False)[:200]}")
        return {"job": name, "ran": True, "ok": True, "result": result}
    finally:
        lock.release()


def main():
    cfg = _read_config()
    mode = sys.argv[1] if len(sys.argv) > 1 else "due"
    if mode == "due":
        ran = []
        failed = []
        for name in JOBS:
            r = run_job(name, cfg)
            if r["ran"]:
                ran.append(name)
                if not r.get("ok"):
                    failed.append(name)
        if not ran:
            print("[CRON] 无到期任务（轮次口径）")
        _job_health_report(cfg)  # 每次执行后刷新健康指标
        # [2026-09-15] 失败必须让**承载**也失败：否则计划任务只会看到 exit 0，
        # 「自愈失败」在任务历史里依旧不可见（与台账同源的问题）。
        if failed:
            print(f"[CRON] 有任务失败: {failed} —— 退出码 1")
            sys.exit(1)
    elif mode in ("run", "run-due"):
        name = sys.argv[2] if len(sys.argv) > 2 else ""
        if mode == "run" and name in LEGACY_MANUAL_JOBS:
            print("[CRON] 提示：%s 已废弃，仅供手动历史回放；不写入自动调度状态" % name)
            result = LEGACY_MANUAL_JOBS[name]["fn"](cfg)
            print("[CRON] %s 手动执行: %s"
                  % (name, json.dumps(result, ensure_ascii=False)[:200]))
            if not result.get("ok"):
                sys.exit(1)
            return
        if name not in JOBS:
            print(f"[CRON] 未知任务: {name}，可选: {list(JOBS.keys())}")
            sys.exit(2)
        r = run_job(name, cfg, force=(mode == "run"))
        _job_health_report(cfg)
        print(json.dumps(r, ensure_ascii=False))
        if r.get("skipped") or not r.get("ran"):
            sys.exit(0)
        if not r.get("ok"):
            print(f"[CRON] {name} 未通过 —— 退出码 1")
            sys.exit(1)
    elif mode == "status":
        st = _load_state()
        _gw = {}
        try:
            with open(os.path.join(STATE, "gate_warnings.json"), "r", encoding="utf-8") as _gf:
                _gw = json.load(_gf)
        except Exception:
            pass
        # [ACC-OPS-052] 判红是警告，须在 status 里可见（否则「可见性」只是口号）
        print(json.dumps({"last_run": st.get("last_run", {}), "failures": st.get("failures", {}),
                          "runs": st.get("runs", {}), "last_result": st.get("last_result", {}),
                          "gate_warnings": _gw},
                         ensure_ascii=False, indent=2))
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
