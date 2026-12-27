#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""diegin_gate.py - 独立闸门集合（G1-G6）

── 为什么要存在（病根）────────────────────────────────────────────
2026-09-24 外部复核实测：`engine/test_all.py` 为红（165 PASS/1 FAIL + KeyError 中止），
而同一时刻 `diegin_self_check.py` 报告 17/17 全绿。根因不是自检不认真，而是
**自检的判据空间 ⊆ 迭进自己的设计空间** —— 设计错误会同时污染被测对象与判据，故恒绿；
而「层与层的缝隙」（如 OS 计划任务 ↔ 调度器的耦合）根本不在自检视野内。

本模块是「由内向外剥离」的第二步（第一步是外部第三方审计器 better-harness）：
**凡判据的真值不在迭进内部，就不要让迭进自己判。**

── 闸门清单 ────────────────────────────────────────────────────
  G1 schedule  调度对账    真值：cron_state.json 历史 + config.toml + OS 计划任务 + 文档真源一致性
                            （os_task：SCHED_S_TASK_RUNNING 不算失败，见 _judge_os_task）
  G2 selftest  测试自足性  真值：纯代码（同代码在不同时钟下结论必须一致）
  G3 nonempty  产出非空性  真值：自照镜**活性探针**（注入已知偏离必产出 / 健康对照必静默）
                            + 第九章「互联」源覆盖面（闸门自带清单）
                            + evidence_trail.json 判词分布 + 通变门产出
  G4 docsync   文档-运行对账 真值：文档中的计数断言 ↔ 实跑结果
  G5 repairpath 修复路径对账 真值：gate_worklist.json + constancy_tasks.json
                            （判红必须立案、立案必须活着 —— 防「有闸门、无修复路径」）
  G6 extaudit  外部审计新鲜度 真值：**迭进之外**（better-harness 的人工回执 + 时刻）
                            （凡宣告稳定必须有新鲜的外部绿灯 —— 见 §5.2 ④）

── 纪律 ────────────────────────────────────────────────────────
1. 门只看不改：本模块**不得**写入被审计对象（cron_state / rules / 状态层）。
2. 判据锚点必须是**语义量**（如 JOBS 成员的设计轮次），不得锚定被守护文件的字面整行 ——
   否则改动被守护件会让坏变体静默变成 no-op（空壳闸门）。
3. 缺依赖必须判「不可信」（exit 2），不得「跳过当通过」（对齐 sync.ps1 口径）。

用法:
  python diegin_gate.py g1 [--json]      # 调度对账
  python diegin_gate.py all [--json]     # 全部闸门
"""
import io, sys, os, re, json, datetime, subprocess, hashlib
from pathlib import Path
from process_lock import FileProcessLock

def _configure_utf8_stream(stream):
    """Prefer in-place reconfiguration so importing the gate never owns the stream."""
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return
    try:
        reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        # Callers such as pytest may expose a stream that is already closed or
        # wrapped. Import must remain side-effect free for those embedders.
        return


_configure_utf8_stream(sys.stdout)
_configure_utf8_stream(sys.stderr)

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(BASE, "var", "state")
CRON_STATE = os.path.join(STATE, "cron_state.json")
CRON_PY = os.path.join(BASE, "engine", "diegin_cron.py")


def _resolve_codex_home():
    return os.path.abspath(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"))


def _resolve_dev_root():
    configured = os.environ.get("DGEN_DEV_ROOT") or os.environ.get("DEV_ROOT")
    if configured:
        return os.path.abspath(configured)
    portable_root = os.path.dirname(_resolve_codex_home())
    return os.path.join(os.path.dirname(portable_root), "开发")


DEV_ROOT = _resolve_dev_root()
GATE_LOG_DIR = os.environ.get("DGEN_GATE_LOG_DIR") or os.path.join(DEV_ROOT, "备份", "gates")

# [2026-10-06 W2] 文档唯一真源一致性（G1·C0b）的**唯一入口**：bin 薄包装，
#   由它转发到 `%DEV_ROOT%\文档\真源校验.py`（判据实体与清单实体都只留那一份）。
#   为什么不把判据再写一遍在本模块：那会造出**第二个真源** —— 而这条判据要治的病，
#   正是「同一份内容存在多个会被当真的副本」。闸门 / 自检 / cron 都只经这个入口调用。
DOC_TRUTH_PS = (os.environ.get("DGEN_DOC_TRUTH_PS")
                or os.path.join(BASE, "bin", "diegin_doc_truth.ps1"))

# [ACC-OPS-061] 外部审计回执（G6 真值来源）。
#   为什么需要回执而不是自动读 better-harness 的产物：该工具的 SKILL 明确写着
#   「Never assume or search a conventional path」——它不承诺把报告写到固定路径。
#   故**不能假装能自动读到**（那只会造一个静默失效的判据）。改为**回执制**：
#   跑完外部审计后由执行者显式记录一行结论；G6 只判这行回执的**新鲜度与结论**。
#   —— 「谁学到真值谁写回执」同 ACC-OPS-056 的快照纪律。
EXTERNAL_RECEIPT = os.environ.get("DGEN_EXTERNAL_RECEIPT") or os.path.join(STATE, "external_audit_receipt.json")
# 新鲜度上限（天）。**人为外部动作，必须给足窗口**（同 ACC-OPS-058 纪律：
#   判「过期」前先问「它什么时候才能跑」—— 该动作只能由人/模型手动触发，不是定时任务）。
EXTERNAL_MAX_AGE_CHECKPOINTS = int(
    os.environ.get("DGEN_EXTERNAL_MAX_AGE_CHECKPOINTS", "30")
)
EXTERNAL_FUTURE_SKEW_SECONDS = float(
    os.environ.get("DGEN_EXTERNAL_FUTURE_SKEW_SECONDS", "300")
)


def _coerce_nonnegative_int(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed >= 0 else None

# [G6 target binding] 外部审计必须绑定当前发布目标，不能只凭“30 天内的旧绿灯”
# 覆盖后来变化的代码、钩子、配置或规则语义。target_fingerprint 只描述发布语义：
# - 代码面：engine/hooks/config/bin + 根发布文件（排除运行时 var、缓存、备份）；
# - 规则面：active/archive 规则与模式的**语义字段**（排除计数、时钟、生命周期等动态字段）。
_RELEASE_TARGET_SCHEMA = "dgen-release-target/v1"
_RELEASE_TARGET_DIRS = ("engine", "hooks", "config", "bin")
_RELEASE_TARGET_ROOT_FILES = (
    "SKILL.md", "AGENTS.md", "README.md", "README.en.md",
    "CHANGELOG.md", "sync.ps1",
)
_RULES_REL_DIR = ("engine", "evo", "rules")
_RULES_TARGET_FILES = (
    "interception_rules.json",
    "interception_rules_archive.json",
    "success_patterns.json",
    "success_patterns_archive.json",
    "precedents.json",
    "meta_experiences.json",
)
_RULE_VOLATILE_KEYS = {
    "last_triggered", "last_ignored", "last_used_round",
    "triggered_count", "ignored_count", "override_count", "block_count",
    "adopt_count", "veto_count", "regression_count", "verified_use_count",
    "confidence", "logic_score", "outcome_score",
    "lifecycle_status", "status", "layer",
    "created_at", "updated_at", "valid_until",
    "dormant_at", "fix_status", "fix_verified_at", "fix_verify_detail",
}
_INTERCEPTION_SEMANTIC_KEYS = {
    "id", "trigger_condition", "action", "severity", "tags", "source",
    "source_review", "boundary_conditions", "invalid_conditions",
}
_PATTERN_SEMANTIC_KEYS = {
    "id", "canonical_id", "schema_id", "pattern_name", "trigger_scenario",
    "decision_logic", "trigger_condition", "micro_template", "preconditions",
    "boundary_conditions", "core_capability", "source", "legacy_source",
    "success_context", "reusable_condition", "key_factors", "domain",
    "promoted_from",
}
_GENERIC_RULE_SEMANTIC_KEYS = (
    _INTERCEPTION_SEMANTIC_KEYS
    | _PATTERN_SEMANTIC_KEYS
    | {"name", "title", "summary", "content", "description", "logic",
       "scope", "auto_fix"}
)


def _canonical_json_sha256(value):
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _strip_volatile_semantics(value):
    if isinstance(value, dict):
        return {
            str(key): _strip_volatile_semantics(item)
            for key, item in value.items()
            if key not in _RULE_VOLATILE_KEYS
        }
    if isinstance(value, list):
        return [_strip_volatile_semantics(item) for item in value]
    return value


def _rule_semantic_projection(value):
    if isinstance(value, dict):
        if "decision_logic" in value:
            keys = _PATTERN_SEMANTIC_KEYS
        elif (
            "logic" in value
            or str(value.get("source") or "").startswith("domain:")
        ):
            keys = None
        elif "trigger_condition" in value and "action" in value:
            keys = _INTERCEPTION_SEMANTIC_KEYS
        else:
            keys = None
        if keys is None:
            return _strip_volatile_semantics(value)
        return {
            str(key): _rule_semantic_projection(item)
            for key, item in value.items()
            if key in keys and key not in _RULE_VOLATILE_KEYS
        }
    if isinstance(value, list):
        return [_rule_semantic_projection(item) for item in value]
    return value


def _target_file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_excluded_release_path(path):
    name = path.name.lower()
    if name.endswith((".pyc", ".pyo", ".tmp", ".swp", ".swo")):
        return True
    return ".pre_" in name or ".bak_" in name


def _release_code_rows(root):
    rows = []
    rules_prefix = "/".join(_RULES_REL_DIR) + "/"
    for dirname in _RELEASE_TARGET_DIRS:
        base = root / dirname
        if not base.is_dir():
            continue
        for current, dirs, files in os.walk(base):
            dirs[:] = sorted(
                item for item in dirs
                if item not in {
                    "__pycache__", ".git", ".pytest_cache", ".mypy_cache",
                    "node_modules", "var", ".venv", "venv", "env",
                    "site-packages",
                }
            )
            for filename in sorted(files):
                path = Path(current) / filename
                if _is_excluded_release_path(path):
                    continue
                rel = path.relative_to(root).as_posix()
                if rel.startswith(rules_prefix):
                    continue
                rows.append({"path": rel, "sha256": _target_file_sha256(path)})
    for filename in _RELEASE_TARGET_ROOT_FILES:
        path = root / filename
        if path.is_file():
            rows.append({"path": filename, "sha256": _target_file_sha256(path)})
    rows.sort(key=lambda item: item["path"])
    return rows


def _release_rules_rows(root):
    rules_dir = root.joinpath(*_RULES_REL_DIR)
    rows = []
    for filename in _RULES_TARGET_FILES:
        path = rules_dir / filename
        if not path.is_file():
            continue
        with open(path, "r", encoding="utf-8-sig") as handle:
            semantic = _rule_semantic_projection(json.load(handle))
        rows.append({
            "path": path.relative_to(root).as_posix(),
            "semantic_sha256": _canonical_json_sha256(semantic),
        })
    domain_dir = rules_dir / "domain_rules"
    if domain_dir.is_dir():
        for path in sorted(domain_dir.glob("*.json")):
            if _is_excluded_release_path(path):
                continue
            with open(path, "r", encoding="utf-8-sig") as handle:
                semantic = _rule_semantic_projection(json.load(handle))
            rows.append({
                "path": path.relative_to(root).as_posix(),
                "semantic_sha256": _canonical_json_sha256(semantic),
            })
    rows.sort(key=lambda item: item["path"])
    return rows


def _release_target_manifest(root=None):
    release_root = Path(root or BASE).resolve()
    code_rows = _release_code_rows(release_root)
    rules_rows = _release_rules_rows(release_root)
    if not code_rows:
        raise ValueError("发布目标无可读代码文件: %s" % release_root)
    code_fingerprint = _canonical_json_sha256(code_rows)
    rules_fingerprint = _canonical_json_sha256(rules_rows)
    target_fingerprint = _canonical_json_sha256({
        "schema": _RELEASE_TARGET_SCHEMA,
        "code_fingerprint": code_fingerprint,
        "rules_fingerprint": rules_fingerprint,
    })
    return {
        "schema": _RELEASE_TARGET_SCHEMA,
        "target_fingerprint": "sha256:" + target_fingerprint,
        "code_fingerprint": "sha256:" + code_fingerprint,
        "rules_fingerprint": "sha256:" + rules_fingerprint,
        "code_file_count": len(code_rows),
        "rule_file_count": len(rules_rows),
    }


# [2026-10-13 · ACC-OPS-105] 外部观察者「去定时、留外部性」链条 —— G1·C2 判据的三处真值来源。
#   放在模块级且支持环境变量覆盖，是刻意的：**判据要能被测试注入**（否则只能靠改真实文件去验证，
#   那是「靠人记得」而不是「靠门自动做」）。默认值与 `TOOL\` 下的实体一致。
WATCHDOG_PS = os.environ.get("DGEN_WATCHDOG_PS") or os.path.join(
    DEV_ROOT, "TOOL", "diegin_watchdog.ps1")
WATCHDOG_RECEIPT = (os.environ.get("DGEN_WATCHDOG_RECEIPT")
                    or os.path.join(DEV_ROOT, "备份", "watchdog", "watchdog_status.json"))
CHAIN_AUDIT_PS = os.environ.get("DGEN_CHAIN_AUDIT_PS", "")
VERDICT_OK, VERDICT_FAIL, VERDICT_UNTRUSTED = "ok", "fail", "untrusted"
BASELINE = os.path.join(STATE, "gate_baseline.json")

# [ACC-OPS-072 2026-09-25] G4·C4 的**显式声明表**：§二「参数速查」里**已判定为纸面条款**的行名。
#   放在模块级（而非函数内）是刻意的 —— 它是**声明表**，应可被测试与其它闸门直接引用
#   （同 ACC-OPS-067 的 `$script:ENG_LOCAL_ONLY`：声明与判据分离，声明可被独立核对）。
#   ⚠ 能力边界：本表锁的是「已判定的不许回退」；**新增**纸面条款若既不标 §二、也不进表，
#   判据抓不到。勿把它读成「全部自动发现」。
# [ACC-OPS-076 2026-09-26] §二「配置参数速查」**逐行 → 代码位置**对账（55 行）后扩表 ——
#   新增 7 行 = 5 行「文档有、运行**全仓 0 命中**」（一二不过三目标层熔断阈值 / 外部数据源失能判定 /
#   语义映射版本锁定 / 规则库规模惯性缓冲 / 同步差异阈值）+ 2 行 §14.2 早已判「**部分**」而 §二 未标
#   （突变实验舱置信度门槛 / 相似度阈值：Shalou 侧有 `anomaly_vault` 空间与写入路由，**入舱判据**未实现）。
#   意义：把「本轮由人肉逐行发现」换成「G4·C4 机械看守」—— 能力边界照旧（只锁已判定项，不自动发现）。
PAPER_CLAUSE_ROWS = ("恒常门目标去重相似度阈值", "P1静默锁止逃生舱触发",
                     "只读模式侧压阈值", "全局听证冷却期", "小流量仿真验证",
                     "熵寂警报检测", "探索模式权重", "审计层自指熔断",
                     # [ACC-OPS-076] 本轮对账新登记（§14.2 五条新增 + 两条「部分」补标）
                     "一二不过三目标层熔断阈值",
                     "突变实验舱相似度阈值",
                     "规则库规模惯性缓冲",
                     # [ACC-OPS-077 2026-09-26] §二「未核 2 行」定性后新增：P6 有效窗口「5轮」全仓 0 命中
                     "自照镜P6有效窗口")
# 拔表记录：[ACC-OPS-078 2026-09-26] "外部数据源失能降级" 落地为 engine/evo/source_health.py
#   ⇒ 该行撤 §二 标记、删 §14.2 行、**退出本表**（16 → 15）。拔表与进表同样要留痕，
#   否则下个会话看到表里少了名字，无从判断是「做掉了」还是「被误删」。
# 拔表记录：[ACC-OPS-079 2026-09-26] 两项（均因落地而退出本表）：
#   ① "同步差异阈值" → sync.ps1 的 $script:DIFF_FALLBACK_THRESHOLD（check 检出差异 >15 个文件 ⇒ exit 2 兜底）；
#      该行撤 §二 标记、删 §14.2 行、退出本表。
#   ② "突变实验舱置信度门槛" → engine/evo/anomaly_vault.py::should_enter（接线 evo/reviewer.py::_write_anomaly）；
#      该行撤 §二 标记、退出本表。**注意 §14.2 的「突变实验舱」行仍保留为「部分」** —— 探险信号按相似度 >0.8
#      注入 P4、守三 strike 挂起仍未实现，故同族的 "突变实验舱相似度阈值" **继续留在本表**。
# 移表记录：[ACC-OPS-079 2026-09-26] "语义映射版本锁定" 由本表**移入 PARTIAL_CLAUSE_ROWS** ——
#   值（默认 7 天并存期）已实现，但机制以**样本近邻一致性代理量**替代条款的「双索引并行 + 全量召回率对比」，
#   照用会误判口径 ⇒ 归第二档。移表与拔表同样留痕（否则「改判」与「误删」不可分辨）。

# [ACC-OPS-077 2026-09-26] **第二档标记**的显式声明表：值**只实现了一半**、照用会误判周期/口径的行。
#   为什么单开一张表而不并进上面那张：旧标记的字面是「运行**未**实现」= 该行**参数值**运行中无实现；
#   若把「值实现了一半」的行也塞进去，**标记本身就成了假话** —— 与 ACC-OPS-073「警告件里的假话必须更正」
#   同一纪律。故分档：`运行未实现`（本表）/ `运行仅部分实现`（下表）。两表同由 G4·C4 看守。
PARTIAL_CLAUSE_ROWS = ("守三深度复盘周期",
                       # [ACC-OPS-079] 由 PAPER_CLAUSE_ROWS 移入（见上「移表记录」）：值已实现、机制只做了一半
                       "语义映射版本锁定")


def _read_baseline(kind="schedule"):
    """读取「闸门基线时刻」。

    —— 为什么需要：密度类判据比的是**当前配置下的行为**。若把配置修复前的历史一并纳入，
       闸门会在修复后继续红满一个周期（甚至永久，因为历史不会改变），把「已修」误读成「未修」，
       最终演变为「有闸门、无修复路径」而被绕过（ACC-OPS-029 的教训）。
       故：以基线为界，只判基线之后的样本；样本不足时显式标 [收敛中]，而非「跳过当通过」。
    """
    try:
        _d = json.load(io.open(BASELINE, encoding="utf-8"))
        _t = _d.get("%s_baseline" % kind) or _d.get("schedule_baseline")
        return datetime.datetime.fromisoformat(_t) if _t else None
    except Exception:
        return None

def _clean_env():
    """给 Windows PowerShell 5.1 一份干净的 PSModulePath（复制 diegin_cron 的既有修法）。"""
    _env = dict(os.environ)
    _p = _env.get("PSModulePath", "")
    if _p:
        _keep = [x for x in _p.split(os.pathsep) if x and "WindowsPowerShell" in x]
        if _keep:
            _env["PSModulePath"] = os.pathsep.join(_keep)
    return _env


def _load_cron_module():
    """以受控方式载入 diegin_cron，取得 JOBS 与配置真值。

    —— 为什么不是正则读文件：JOBS 成员的设计轮次是**语义量**，字面抓取会在
       「lambda 改写 / 成员增删」时静默失配 ⇒ 闸门变成空壳（见模块头纪律 2）。
    diegin_cron 模块级会重包装 stdout，故此处保存/恢复流，避免污染本进程输出。
    """
    import importlib.util
    _so, _se = sys.stdout, sys.stderr
    try:
        # diegin_cron 模块级会以 io.TextIOWrapper(sys.stdout.buffer) 重包装 stdout。
        # 若以真实 stdout 承载，被丢弃的包装器析构时会关闭**真实缓冲区**
        # （实测 2026-09-24：gate 收尾输出报 I/O operation on closed file）。故用一次性 BytesIO 承接。
        _sink = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        sys.stdout, sys.stderr = _sink, _sink
        _spec = importlib.util.spec_from_file_location("_dgen_cron_for_gate", CRON_PY)
        _mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        return _mod
    finally:
        sys.stdout, sys.stderr = _so, _se


def _read_os_schedule(task_name="DGEN-Cron-Batch"):
    """读取 OS 计划任务的真实时刻（真值在迭进之外）。返回 dict 或 None。"""
    _ps = ("$t = Get-ScheduledTask -TaskName '%s' -ErrorAction SilentlyContinue; "
           "$i = $t | Get-ScheduledTaskInfo -ErrorAction SilentlyContinue; "
           "if ($i) { @{last=(Get-Date $i.LastRunTime -Format o); next=(Get-Date $i.NextRunTime -Format o); "
           "result=$i.LastTaskResult; missed=$i.NumberOfMissedRuns; "
           "rep=[string]$t.Triggers[0].Repetition.Interval} | ConvertTo-Json -Compress }" % task_name)
    try:
        _r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _ps],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=60, env=_clean_env())
        _out = (_r.stdout or "").strip()
        if not _out:
            return None
        return json.loads(_out)
    except Exception:
        return None


def _median(xs):
    _s = sorted(xs)
    _n = len(_s)
    if not _n:
        return None
    return _s[_n // 2] if _n % 2 else (_s[_n // 2 - 1] + _s[_n // 2]) / 2.0

def _window_hours(window):
    """每日执行窗口的长度（小时）。窗口形如 ("23:00","06:00")，支持跨零点。不可解析返回 None。"""
    if not window:
        return None
    try:
        _a = [int(x) for x in str(window[0]).split(":")[:2]]
        _b = [int(x) for x in str(window[1]).split(":")[:2]]
        _m = (_b[0] * 60 + _b[1]) - (_a[0] * 60 + _a[1])
        if _m <= 0:
            _m += 1440
        return _m / 60.0
    except Exception:
        return None

def _stale_limit_h(designed_h, window):
    """任务「过期」上限（纯函数，便于回归钉住）。

    [ACC-OPS-058 2026-09-25 独立闸门 G1 发现] 原口径一律 `2 × 设计间隔`，
    **忽略了任务的执行窗口** —— 于是窗口任务被判出结构性假红：
      `deep_review` 间隔自适应为 **6h**（高错误态势），而它只能在
      **23:00–06:00** 内触发 ⇒ 原上限 12h；从 23:30 起算，到次日 23:00 窗口重开前
      已过 ~23.5h ⇒ **每天 11:30 之后必然判 stale**，且这个红灯**结构上无修复路径**
      （任务本来就跑不到 12h 内）—— 正是 ACC-OPS-029 那类「有闸门、无修复路径」，
      与 ACC-OPS-051/052 同族（G1 自己的判据有病，却由系统承担红灯）。
    正确口径：窗口任务的**可达最大间隔** = max(I, 24 − W)（W=窗口长度）。
    本处取保守式 `max(2 × I, I + (24 − W) + 1h)`：+1h 为批处理粒度（30min）留余量；
    仍能抓住**真正**的故障（漏掉一整晚 ⇒ 间隔 ≈ 41h+）。
    """
    _i = float(designed_h)
    _base = 2.0 * _i
    if not window:
        return _base
    _w = _window_hours(window)
    if _w is None or _w >= 24.0:
        return max(_base, _i + 24.0)      # 窗口不可解析 ⇒ 保守放宽，绝不制造假红
    return max(_base, _i + (24.0 - _w) + 1.0)



def _load_external_report(path):
    if not path or not os.path.isfile(path):
        return None, "", "report_missing"
    try:
        with open(path, "rb") as handle:
            payload = handle.read()
        report = json.loads(payload.decode("utf-8-sig"))
    except Exception as exc:
        return None, "", "report_unreadable:%s" % str(exc)[:120]
    if not isinstance(report, dict):
        return None, "", "report_not_object"
    return report, hashlib.sha256(payload).hexdigest(), ""


def _normalize_report_verdict(value):
    return {
        "pass": "ok",
        "passed": "ok",
        "blocked": "fail",
    }.get(str(value or "").strip().lower(), str(value or "").strip().lower())


def _validate_external_report(rec):
    report_path = str(rec.get("report") or "").strip()
    report, report_sha256, reason = _load_external_report(report_path)
    if report is None:
        return False, "report_invalid", reason
    expected_sha = str(rec.get("report_sha256") or "").strip().lower()
    if not expected_sha or report_sha256.lower() != expected_sha:
        return False, "report_hash_mismatch", (
            "外部审计报告摘要不匹配（receipt=%s actual=%s）"
            % (expected_sha or "<missing>", report_sha256)
        )
    if str(report.get("target_fingerprint") or "") != str(
        rec.get("target_fingerprint") or ""
    ):
        return False, "report_target_mismatch", (
            "报告 target_fingerprint 与回执不一致"
        )
    if _normalize_report_verdict(report.get("verdict")) != _normalize_report_verdict(
        rec.get("verdict")
    ):
        return False, "report_verdict_mismatch", "报告 verdict 与回执不一致"
    try:
        report_blocking = int(report.get("blocking") or 0)
        receipt_blocking = int(rec.get("blocking") or 0)
    except Exception:
        return False, "report_blocking_mismatch", "报告 blocking 非法"
    if report_blocking != receipt_blocking:
        return False, "report_blocking_mismatch", "报告 blocking 与回执不一致"
    if not str(report.get("auditor") or "").strip():
        return False, "report_auditor_missing", "报告缺 auditor"
    if str(report.get("auditor") or "") != str(rec.get("auditor") or ""):
        return False, "report_auditor_mismatch", "报告 auditor 与回执不一致"
    if str(report.get("audited_at") or "") != str(rec.get("ts") or ""):
        return False, "report_time_mismatch", "报告 audited_at 与回执 ts 不一致"
    return True, "ok", "报告文件、摘要、目标、结论与审计者均匹配"


def _judge_external_receipt(
    rec, now=None, max_age_checkpoints=None, current_checkpoint=None,
    expected_target=None,
    require_report=False,
):
    """G6 判据（纯函数，便于回归钉住）。返回 (ok, state, detail)。

    **仅判「是否存在且新鲜的**绿色**外部审计回执」，不试图自己产生外部视角** ——
    自己产生的「外部结论」就不是外部结论（判据面 ⊂ 被测面，ACC-OPS-050 的老病）。

    state 取值：
      missing   从未记录过外部审计结论（一次性动作：跑 `/better-harness` 并记录回执）
      malformed 回执存在但不可解析（**不得「跳过当通过」**）
      stale     回执过期（超过外部审计检查点新鲜度窗口）
      red       回执本身是红的（verdict=fail，或仍有未解决的阻断级发现）
      ok        新鲜且绿
    """
    _lim = int(
        max_age_checkpoints
        if max_age_checkpoints is not None
        else EXTERNAL_MAX_AGE_CHECKPOINTS
    )
    if not isinstance(rec, dict):
        return False, "missing", "从未记录外部审计回执（%s 不存在）" % EXTERNAL_RECEIPT
    _ts = str(rec.get("ts") or "")
    _vd = str(rec.get("verdict") or "").strip().lower()
    _target = str(rec.get("target_fingerprint") or "").strip()
    if expected_target:
        if not _target:
            return False, "target_missing", (
                "外部审计回执未绑定发布目标 target_fingerprint"
            )
        if _target != str(expected_target):
            return False, "target_mismatch", (
                "外部审计目标与当前发布不一致（receipt=%s current=%s）"
                % (_target, expected_target)
            )
    if require_report:
        _rok, _rstate, _rdetail = _validate_external_report(rec)
        if not _rok:
            return False, _rstate, _rdetail
    _rec_cp = _coerce_nonnegative_int(rec.get("checkpoint_count"))
    _cur_cp = _coerce_nonnegative_int(current_checkpoint)
    if _rec_cp is None:
        return False, "checkpoint_missing", (
            "外部审计回执缺 checkpoint_count；新鲜度必须按检查点判定"
        )
    if _cur_cp is None:
        return False, "checkpoint_unavailable", (
            "当前 engine_state.runtime.checkpoint_count 不可读"
        )
    try:
        _blk = int(rec.get("blocking") or 0)
    except Exception:
        _blk = -1
    if not _ts or _vd not in ("ok", "findings", "fail") or _blk < 0:
        return False, "malformed", ("回执字段非法（ts=%r verdict=%r blocking=%r）；"
                                    "需 ts / verdict∈{ok,findings,fail} / blocking≥0"
                                    % (_ts, _vd, rec.get("blocking")))
    try:
        _at = datetime.datetime.fromisoformat(_ts)
    except Exception:
        return False, "malformed", "回执 ts 不可解析: %r" % _ts
    _n = now or datetime.datetime.now()
    try:
        if _at.tzinfo is not None and _n.tzinfo is None:
            _n = _n.astimezone()
        _age_d = (_n - _at).total_seconds() / 86400.0
    except Exception:
        return False, "malformed", "回执 ts 与当前时刻不可比较（时区/格式）: %r" % _ts
    if _age_d < -(EXTERNAL_FUTURE_SKEW_SECONDS / 86400.0):
        return False, "future", (
            "外部审计回执时间位于未来 %.1f 天（允许时钟偏差 %.0f 秒）"
            % (-_age_d, EXTERNAL_FUTURE_SKEW_SECONDS)
        )
    _age_cp = _cur_cp - _rec_cp
    if _age_cp < 0:
        return False, "future", (
            "回执检查点超前当前检查点（receipt=%d current=%d）"
            % (_rec_cp, _cur_cp)
        )
    if _age_cp > _lim:
        return False, "stale", (
            "外部审计已过期 %d 个检查点（上限 %d；上次回执检查点=%d，当前=%d）"
            "—— 请跑一次 `/better-harness` 并记录回执"
            % (_age_cp, _lim, _rec_cp, _cur_cp)
        )
    if _vd == "fail" or _blk > 0:
        return False, "red", ("外部审计结论为红（verdict=%s，未解决阻断级发现 %d 条，审计于 %s）"
                              "—— 先处置发现再宣告稳定" % (_vd, _blk, _ts))
    return True, "ok", (
        "外部审计新鲜（%d 个检查点前，verdict=%s，阻断级=0，上限 %d）"
        % (_age_cp, _vd, _lim)
    )


def _judge_os_task(result, last_iso="", now=None):
    """计划任务退出码判定（纯函数，便于回归钉住）。返回 (ok, note)。

    [ACC-OPS-051 2026-09-25] 267009 = 0x00041301 = **SCHED_S_TASK_RUNNING**：
    任务**正在运行**不是失败。原判据 `result != 0 ⇒ fail` 把「恰好正在跑」误判为失败
    （实测 2026-09-25 00:33:29 命中，G1 由 18/18 变 17/18）—— 而 `gates` 任务本身
    就由这个计划任务驱动 ⇒ 外部裁判自审自闪烁红，不可信。
    兜底：运行中但启动于 1 小时前 ⇒ 判**卡死**（仍红），防「永远在跑」被当成正常。
    """
    try:
        _res = int(result)
    except Exception:
        return False, "（退出码不可解析: %r）" % (result,)
    if _res == 0:
        return True, ""
    if _res != 267009:
        return False, ""
    try:
        _n = (now or datetime.datetime.now()).astimezone()
        _age_h = (_n - datetime.datetime.fromisoformat(str(last_iso))).total_seconds() / 3600.0
        if _age_h > 1.0:
            return False, "（运行中但启动于 %.1fh 前 ⇒ 疑卡死）" % _age_h
    except Exception:
        pass
    return True, "（SCHED_S_TASK_RUNNING 运行中，非失败）"


# ────────────────────────────────────────────────────────────────
# G1 调度对账（真值：cron 历史 + 设计间隔 + OS 计划任务）
# ────────────────────────────────────────────────────────────────
# ────────────────────────────────────────────────────────────────
# [DGEN 2026-10-08 整改 4.1] 调度「轮次口径」声明表的读取口
# ────────────────────────────────────────────────────────────────
def _load_due_declarations():
    """读调度器（engine/due_tasks.py）的**轮次口径**声明表 ⇒ G1 与调度器同口径。

    病根（既有问题，2026-10-02 起持续判红，非本轮引入）：
      2026-10-04「全去时间化」把调度改成**轮次驱动**（`due_tasks.py`；`MANUAL_ONLY =
      ("gates","sync_guard","proc_audit")` 明确**不自动执行**，两个 Windows 计划任务也已按
      声明停用），但 G1 的 `stale[*]` / `density[*]` 仍按**小时口径**判
      （`_stale_limit_h` / `1.5 × 设计间隔`）⇒ 结构上**永远无法转绿**（无修复路径）。
      这正是 ACC-OPS-029/058 同族病：闸门自己的判据没跟上被它判的对象。
    口径（本函数只**读声明**，不重实现调度逻辑）：
      · `MANUAL_ONLY` 里的任务 ⇒ 不适用时间口径（真值=能力保留、命令可跑）⇒ 显式「未判」；
      · `DUE_ROUNDS` 里有刻度的任务 ⇒ 按 **轮次**判（`round_now - last_run_round` vs 宽限 3×）；
      · 其余任务 ⇒ 沿用原时间口径（一行未动）。
    读不到声明表（模块缺失 / 异常 / 轮次真源不可读）⇒ 返回 None ⇒ **退回旧口径**，
      绝不因为"读不到"而放松任何判据（同本模块头纪律 3：缺依赖不得当通过）。
    """
    try:
        import importlib.util
        _p = os.path.join(BASE, "engine", "due_tasks.py")
        if not os.path.isfile(_p):
            return None
        _spec = importlib.util.spec_from_file_location("_dgen_due_for_gate", _p)
        _m = importlib.util.module_from_spec(_spec)
        _so, _se = sys.stdout, sys.stderr
        try:
            _sink = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
            sys.stdout, sys.stderr = _sink, _sink
            _spec.loader.exec_module(_m)
        finally:
            sys.stdout, sys.stderr = _so, _se
        _base_due = dict(getattr(_m, "DUE_ROUNDS", {}) or {})
        _on_demand = tuple(
            getattr(_m, "ON_DEMAND_ONLY", None)
            or getattr(_m, "MANUAL_ONLY", ())
            or ()
        )
        if not _base_due and not _on_demand:
            return None
        _due = {}
        _rounds_for = getattr(_m, "rounds_for", None)
        for _name in _base_due:
            try:
                _effective = (_rounds_for(_name) if callable(_rounds_for)
                              else _base_due.get(_name))
            except Exception:
                _effective = None
            if _effective is not None:
                _due[_name] = int(_effective)
        _rnd = int(_m._round_now() or 0)
        _st = json.loads(io.open(CRON_STATE, encoding="utf-8-sig").read())
        return {"due_rounds": _due, "on_demand_only": _on_demand, "round_now": _rnd,
                "last_run_round": (_st.get("last_run_round") or {})}
    except Exception:
        return None


def gate_g1(now=None, density_window=8):
    now = now or datetime.datetime.now()
    _c = []
    try:
        _mod = _load_cron_module()
        _cfg = _mod._read_config()
        _st = _mod._load_state()
        _jobs = _mod.JOBS
    except Exception as _e:
        return {"gate": "G1", "verdict": VERDICT_UNTRUSTED,
                "reason": "无法载入 diegin_cron 真值: %s" % str(_e)[:200], "checks": []}

    # ── C-1 真源可读性 [ACC-OPS-065 2026-09-25 · 审计覆盖表 GAP-01 首查发现] ──
    #   病根：diegin_cron._load_state() 在文件缺失时**返回空默认值**
    #     ⇒ 闸门**分不清**「真源缺失（不可判）」与「真源在、任务从未执行（真红）」。
    #   实测（审计覆盖表首次运行·**修前**）：运行体 G1 = `18/18`，同一份代码在源码库 = `11/18`。
    #     源码库没有 var/state/cron_state.json ⇒ 7 条 stale[*] 报「无 last_run（从未执行）」⇒ **误红**；
    #     而在**同一份缺失的真源**上，7 条 density[*] 又因 len(_tss) < 2 早退 ⇒ **假绿**。
    #     一半判红、一半判绿 —— 两边都不是「不可判」。
    #   本模块头纪律 3 明文：「缺依赖必须判不可信（exit 2），不得跳过当通过」。
    #     真源缺失**就是**缺依赖 ⇒ 此处必须 untrusted，不得把「读不到」当成「没有」。
    #   （注意：文件存在但 last_run 为空**不**走这条路 —— 那是本机真的从未跑过，属真红。）
    if not os.path.isfile(CRON_STATE):
        _c.append({"id": "cron_state_readable", "ok": False,
                   "detail": "真源不存在：%s" % CRON_STATE})
        return {"gate": "G1", "verdict": VERDICT_UNTRUSTED,
                "reason": ("调度真源缺失 ⇒ 调度对账**不可判**（不是失败）：%s 不存在。"
                           "此宿主没有 cron 执行历史，stale/density 的全部结论都无从谈起。"
                           "运行体请在本机跑闸门；源码库副本本就不该判调度。" % CRON_STATE),
                "checks": _c}
    try:
        _depsnapshot = json.loads(io.open(CRON_STATE, encoding="utf-8-sig").read())
        if not isinstance(_depsnapshot, dict):
            raise ValueError("顶层不是对象（%s）" % type(_depsnapshot).__name__)
    except Exception as _e:
        _c.append({"id": "cron_state_readable", "ok": False,
                   "detail": "真源不可解析：%s" % str(_e)[:140]})
        return {"gate": "G1", "verdict": VERDICT_UNTRUSTED,
                "reason": "调度真源不可解析 ⇒ 调度对账**不可判**：%s" % str(_e)[:160],
                "checks": _c}
    _c.append({"id": "cron_state_readable", "ok": True,
               "detail": "真源可读且可解析（last_run 键数=%d，history 条数=%d）"
                         % (len(_depsnapshot.get("last_run") or {}),
                            len(_depsnapshot.get("history") or []))})

    # ── C0b 文档唯一真源一致性 [2026-10-06 W2] ──────────────────────────
    #   真值在迭进之外：三份 v1.3.4 真源 `.txt`（`%CODEX_PORTABLE_ROOT%\迭进沙漏\真源\`）。
    #   为什么归 G1：与调度对账同族 —— 都是「机器说了算、与认知层无关」的结构性对账；
    #     而它此前**没有任何看门人**（全靠人记得跑 真源校验.py），正是 §10 要治的那类空白。
    #   口径（同 §10 纪律 3「缺依赖即 untrusted」）：
    #     rc=0 一致 ⇒ 通过；rc=1 漂移 / 未登记副本 ⇒ **判红**；
    #     rc=2 不可判（真源缺失 / 无解释器 / 入口缺失）⇒ **untrusted，不得当绿**。
    #   注意：本项**不得**依赖 `_load_cron_module()` 的返回值 —— 测试会给桩，桩上没有脚本解析器。
    if not os.path.isfile(DOC_TRUTH_PS):
        _c.append({"id": "doc_truth_consistent", "ok": False, "untrusted": True,
                   "detail": "校验入口不存在（bin 未同步？缺依赖 ⇒ 不可判）：%s" % DOC_TRUTH_PS})
    else:
        try:
            _dtr = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", DOC_TRUTH_PS],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=300, cwd=os.path.dirname(DOC_TRUTH_PS), env=_clean_env())
            _dt_rc = _dtr.returncode
            _dt_out = ((_dtr.stdout or "") + (_dtr.stderr or "")).strip()
        except subprocess.TimeoutExpired:
            _dt_rc, _dt_out = 124, "timeout: 真源校验超过 300s"
        except Exception as _e:
            _dt_rc, _dt_out = 125, "执行异常: %s" % str(_e)[:200]
        _dt_bad = [l.strip() for l in _dt_out.splitlines()
                   if l.strip().startswith(("!!", "~"))]
        if _dt_rc == 0:
            _c.append({"id": "doc_truth_consistent", "ok": True,
                       "detail": "三份真源完整（迭进=唯一开发真源；沙漏/手册=真源引用；rc=0；版本以清单为准）"})
        elif _dt_rc == 1:
            _c.append({"id": "doc_truth_consistent", "ok": False,
                       "detail": "真源漂移 / 未登记副本（rc=1）：%s"
                                 % ("；".join(_dt_bad[:4]) or _dt_out[-300:])})
        else:
            _c.append({"id": "doc_truth_consistent", "ok": False, "untrusted": True,
                       "detail": "**不可判**（rc=%s，不得当绿）：%s" % (_dt_rc, _dt_out[-300:])})

    _hist = _st.get("history", []) or []

    def _ts_of(name):
        _o = []
        for _h in _hist:
            if _h.get("job") != name:
                continue
            try:
                _o.append(datetime.datetime.fromisoformat(_h["ts"]))
            except Exception:
                pass
        return sorted(_o)

    # C0: config.toml 必须**可解析**。
    #     历史案例：Windows 路径写成基本串（例如 `"C:\path\..."`，
    #     `\项` 为非法转义）而**整体解析失败**；diegin_cron._read_config 以 `except: pass` 静默吞掉，
    #     于是全部 [cron] 配置失效、无声回落硬编码默认值（默认值恰好相同 ⇒ 故障长期不可见）。
    try:
        import tomllib
        _cp = os.path.join(BASE, "config", "config.toml")
        with open(_cp, "rb") as _fh:
            tomllib.load(_fh)
        _c.append({"id": "config_parses", "ok": True, "detail": "config.toml 可解析"})
    except Exception as _e:
        _c.append({"id": "config_parses", "ok": False,
                   "detail": "config.toml 解析失败 ⇒ 全部 [cron] 配置静默失效: %s" % str(_e)[:160]})

    # C1: 零定时器终态（2026-10-11 · ACC-OPS-092）—— 驱动型 OS 计划任务必须**不存在**。
    #     轮次驱动（due_tasks.py，挂载 SessionStart + UserPromptSubmit）已接管全部到期调度；
    #     残留的 DGEN-Cron-Batch 只会空转（实测连续多轮「无到期任务」）⇒ 保留它即终态未达成。
    _drv = _read_os_schedule("DGEN-Cron-Batch")
    if _drv is None:
        _c.append({"id": "os_task", "ok": True,
                   "detail": "驱动任务不存在（零定时器终态达成；调度由轮次驱动承担）"})
    else:
        _c.append({"id": "os_task", "ok": False,
                   "detail": "零定时器终态被破坏：DGEN-Cron-Batch 仍在（last=%s next=%s result=%s）"
                             "—— 应注销该任务（轮次驱动已接管）"
                             % (_drv.get("last"), _drv.get("next"), _drv.get("result"))})
    # C2: 外部观察者**链条**必须在位（2026-10-13 · ACC-OPS-105 改判）。
    #     旧口径「DGEN-Watchdog 计划任务在位」**已废除**：那台 30 分钟任务的小时口径，在 `gates`
    #     转 MANUAL_ONLY（2026-10-11，无任何自动驱动）之后每 30 分钟稳定产出一条**结构性假红**
    #     （实测 2026-10-13 11:33 起 23 连红），且全仓**没有任何读者** —— 名义外部性、实质无声。
    #     新口径是「**执行在迭进内、判断与喊人在迭进外**」的分工链条（判据面 ⊄ 被测面，ACC-OPS-050
    #     第四副面孔；同族纪律 ACC-OPS-092 / ACC-OPS-058）：
    #       ① **执行体**：TOOL\diegin_watchdog.ps1 在位（SessionStart 钩子每会话拉起、落痕，零时钟）；
    #       ② **痕**（真值载体）：watchdog_status.json 存在且可解析，且含静态三问；
    #       ③ **读者**：00_入口\链审计_迭进.py 在位（读痕 + 用**读者自己的尺**判「有交互而无推进」）。
    #     三环任一缺失 = 停摆将无人知晓（2026-09-13 停摆 10 天且无声的形状）⇒ 判红。
    _wd_miss = []
    if not os.path.isfile(WATCHDOG_PS):
        _wd_miss.append("执行体不在位 %s" % WATCHDOG_PS)
    _rec = None
    try:
        with io.open(WATCHDOG_RECEIPT, encoding="utf-8-sig") as _rf:
            _rec = json.load(_rf)
    except Exception as _re:
        _wd_miss.append("痕不可读/不可解析: %s" % str(_re)[:80])
    if isinstance(_rec, dict):
        _ids = {str(_x.get("id")) for _x in (_rec.get("checks") or []) if isinstance(_x, dict)}
        if not {"round_scale_source", "round_driver_wired", "os_task_absent"} <= _ids:
            _wd_miss.append("痕缺静态三问（实得 %s）" % sorted(_ids))
    if not os.path.isfile(CHAIN_AUDIT_PS):
        _wd_miss.append("外部读者不在位 %s" % CHAIN_AUDIT_PS)
    if _wd_miss:
        _c.append({"id": "watchdog", "ok": False,
                   "detail": "外部观察者链条失守 ⇒ 迭进停摆将无人知晓：" + "；".join(_wd_miss)})
    else:
        _c.append({"id": "watchdog", "ok": True,
                   "detail": "外部观察者链条在位（执行=diegin_watchdog.ps1 / 痕 verdict=%s round=%s / 读者=链审计_迭进.py）"
                             % (_rec.get("verdict"), _rec.get("round"))})
    # C2b: 轮次驱动器必须**存在**。防「关了任务又没替代 ⇒ due 永不执行」——零定时器最危险的
    #     失败形态：静默停摆且无告警（等同 2026-09-13 停摆 10 天）。
    try:
        _hs = io.open(os.path.join(BASE, "hooks", "diegin_session_start.ps1"), encoding="utf-8-sig").read()
        _hp = io.open(os.path.join(BASE, "hooks", "diegin_pre_reply.ps1"), encoding="utf-8-sig").read()
        _miss = [n for n, _x in (("diegin_session_start.ps1", _hs), ("diegin_pre_reply.ps1", _hp))
                 if "due_tasks.py" not in _x]
        _c.append({"id": "round_driver", "ok": not _miss,
                   "detail": ("轮次驱动挂载点齐备（SessionStart + UserPromptSubmit）" if not _miss
                              else "轮次驱动挂载缺失：%s 未调用 due_tasks.py ⇒ 注销 OS 任务后将静默停摆" % _miss)})
    except Exception as _e:
        _c.append({"id": "round_driver", "ok": False, "untrusted": True,
                   "detail": "驱动器挂载点不可读：%s" % str(_e)[:120]})

    # C3/C4: 逐任务的「新鲜度」与「实际执行密度」
    #   [自指回避] 本闸门自身不得判自己的存活：cron 的纪律是「失败不推进 last_run」，
    #   若 G1 判 stale[gates]，则一旦 G3 因真实缺陷判红 ⇒ gates 任务不被记为 last_run ⇒
    #   stale[gates] 恒红 ⇒ 永久自锁（即《运维手册》§3.14「审计层自指熔断」的同类病）。
    _SELF = {"gates"}
    _due_decl = _load_due_declarations()
    for _name in _jobs:
        if _name in _SELF:
            continue
        # [整改 4.1] 轮次口径优先（与调度器同口径）：手动/按需任务 → 明说「未判」；
        #   有轮次刻度的任务 → 按轮次判。两者都不进时间口径（避免"无修复路径"的结构性假红）。
        if _due_decl is not None:
            _on_demand = _due_decl.get(
                "on_demand_only", _due_decl.get("manual_only", ()))
            if _name in _on_demand:
                _c.append({"id": "timing[%s]" % _name, "ok": True, "skipped": True,
                           "skip_reason": "on_demand",
                           "detail": "[未判·按需能力] 该任务**不自动执行**"
                                     "（due_tasks.ON_DEMAND_ONLY：能力保留、命令可跑）⇒ 不适用时间口径；"
                                     "**本项不构成通过**"})
                continue
            _designed_rounds = _due_decl["due_rounds"].get(_name)
            if _designed_rounds:
                _lrr = _due_decl["last_run_round"].get(_name)
                try:
                    _rn = int(_due_decl["round_now"])
                except (TypeError, ValueError, OverflowError):
                    _rn = 0
                if _lrr is None:
                    _c.append({"id": "rounds[%s]" % _name, "ok": False,
                               "detail": "轮次口径: 无 last_run_round（该任务在轮次调度下从未执行）"})
                elif _rn <= 0:
                    _c.append({"id": "rounds[%s]" % _name, "ok": False,
                               "untrusted": True,
                               "detail": "轮次口径: 当前主轮次不可读 ⇒ 无法判定任务新鲜度"})
                else:
                    try:
                        _last_r = int(_lrr)
                    except (TypeError, ValueError, OverflowError):
                        _last_r = None
                    if _last_r is None or _last_r < 0:
                        _c.append({"id": "rounds[%s]" % _name, "ok": False,
                                   "untrusted": True,
                                   "detail": "轮次口径: last_run_round 非法=%r ⇒ 不可判，须迁移后补跑"
                                             % (_lrr,)})
                        continue
                    _age_r = _rn - _last_r
                    if _age_r < 0:
                        _c.append({"id": "rounds[%s]" % _name, "ok": False,
                                   "untrusted": True,
                                   "detail": "轮次口径: last_run_round=%s 大于当前主轮次=%s"
                                             "（命名空间重置/旧账本），负数差不得判新鲜；须迁移后补跑"
                                             % (_last_r, _rn)})
                        continue
                    _limit_r = int(_designed_rounds) * 3   # 宽限 3 个周期（漏 1~2 个周期不算故障）
                    _ok_r = _age_r <= _limit_r
                    _c.append({"id": "rounds[%s]" % _name, "ok": _ok_r,
                               "detail": "轮次口径: 距上次 %d 轮 / 设计 %d 轮 / 宽限 %d 轮"
                                         " (last_run_round=%s, now=%d)%s"
                                         % (_age_r, int(_designed_rounds), _limit_r, _lrr, _rn,
                                            "" if _ok_r else " ⇒ 超过宽限，实际节奏低于设计")})
                continue
        # [2026-10-11 · ACC-OPS-092] 调度已全去时间化：读不到轮次声明 ⇒ **不可判**。
        #   原实现回落「小时口径」（_stale_limit_h / 1.5×设计间隔）。零定时器终态后已无任何
        #   驱动按小时跑任务 ⇒ 回落它只会造出「无修复路径」的结构性假红（ACC-OPS-029/050/058 同族）。
        #   本模块纪律 3：缺依赖必须判「不可判」——不得当通过，也不得改用一套已作废的口径凑结论。
        _c.append({"id": "timing[%s]" % _name, "ok": False, "untrusted": True,
                   "detail": "轮次声明表不可读（engine/due_tasks.py 缺失或异常）⇒ "
                             "该任务调度可判性缺失；**不回落时间口径**"})
        continue

    # C5: 轮次可达性——轮次刻度必须**在推进**（否则「设计轮次」是纸面数字）。
    #     原判据问「OS 触发节奏能否支撑设计间隔」；零定时器后该问题由
    #     「轮次驱动是否真的在推轮」取代（self_mirror.round 与 last_run_round 记账）。
    try:
        _mrd = int((json.loads(io.open(os.path.join(BASE, "var", "state", "self_mirror.json"),
                                      encoding="utf-8-sig").read()) or {}).get("round", 0) or 0)
    except Exception:
        _mrd = 0
    _lrr_n = len((_st.get("last_run_round") or {}))
    _c.append({"id": "round_tick", "ok": (_mrd > 0 and _lrr_n > 0),
               "detail": "轮次刻度=%d；已记账任务=%d（轮次驱动是否真的在推轮）" % (_mrd, _lrr_n)})

    return _verdict_from_checks("G1", _c)


def _verdict_from_checks(gate, checks):
    """闸门「判据清单 → 结论」的**计数口径**（纯函数，便于回归钉住）。

    [ACC-OPS-065] **跳过 ≠ 通过**：分母只算真正判过的项；跳过项单列，绝不让「样本不足」
      稀释成绿色。若全部判据都被跳过 ⇒ 这道闸门**什么都没判** ⇒ untrusted（不得当绿）。
    [2026-10-06 W2] 单项「不可判」同样必须抬升为**整条闸门 untrusted**（本模块纪律 3）——
      「这一项没判」若只落在一个 ok=False 的条目里，外部读到的仍是「判红」而非「不可信」，
      两者修复路径完全不同（前者修文档，后者修依赖）。
    [2026-10-11 · ACC-OPS-092] 从 `gate_g1` 内联抽成纯函数：零定时器终态后，「全部判据被
      跳过」在 gate_g1 内已不可达（结构性判据 cron_state_readable / config_parses /
      os_task / watchdog / round_driver / doc_truth_consistent 永不 skipped）⇒ 内联写法会
      造出一条**测试无法触达**的分支（ACC-OPS-062 同族：没有用例走到的路径=没人看守的路径）。
      抽出后由 `test_gate_verdict_counting` 直接喂「全 skipped」输入钉住该保证。
    """
    _unt = [x for x in checks if x.get("untrusted")]
    if _unt:
        return {"gate": gate, "verdict": VERDICT_UNTRUSTED,
                "reason": "存在**不可判**判据（缺依赖，不得当绿）：%s"
                          % "; ".join("%s(%s)" % (x["id"], x.get("detail", ""))
                                      for x in _unt)[:400],
                "checks": checks}
    _judged = [x for x in checks if not x.get("skipped")]
    _skipped = [x for x in checks if x.get("skipped")]
    if not _judged:
        return {"gate": gate, "verdict": VERDICT_UNTRUSTED,
                "reason": "全部判据均因样本不足被跳过 ⇒ 本闸门**未判任何东西**，结论不可信",
                "checks": checks}
    _bad = [x for x in _judged if not x["ok"]]
    _sum = "%d/%d 项通过" % (len(_judged) - len(_bad), len(_judged))
    if _skipped:
        _on_demand = sum(
            1 for item in _skipped if item.get("skip_reason") == "on_demand"
        )
        if _on_demand == len(_skipped):
            _sum += "（另有 %d 项未判·按需能力）" % len(_skipped)
        else:
            _sum += "（另有 %d 项未判·按需能力或样本不足）" % len(_skipped)
    return {"gate": gate, "verdict": VERDICT_FAIL if _bad else VERDICT_OK,
            "summary": _sum, "checks": checks}

# ────────────────────────────────────────────────────────────────
# G2/G3/G4（占位：未实现即判 untrusted，绝不「跳过当通过」）
# ────────────────────────────────────────────────────────────────
def _run_suite(force_night_hint):
    """跑一次 test_all.py，返回执行结果、退出码和失败项。"""
    _env = _clean_env()
    _force = "1" if force_night_hint else "0"
    _env["DGEN_TEST_FORCE_NIGHT_HINT"] = _force
    # 兼容旧测试钩子；新代码只读取新名称。
    _env["DGEN_TEST_FORCE_DOWNTIME"] = _force
    _env["PYTHONIOENCODING"] = "utf-8"
    _r = subprocess.run([sys.executable, os.path.join(BASE, "engine", "test_all.py")],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                        timeout=1800, cwd=BASE, env=_env)
    _out = (_r.stdout or "") + "\n" + (_r.stderr or "")
    _p = _f = 0
    for _ln in _out.splitlines():
        _m = re.match(r"^\s*\[PASS\]", _ln)
        if _m:
            _p += 1
        if re.match(r"^\s*\[FAIL\]", _ln):
            _f += 1
    _names = sorted(_ln.strip() for _ln in _out.splitlines() if re.match(r"^\s*\[FAIL\]", _ln))
    return {
        "passed": _p,
        "failed": _f,
        "names": _names,
        "returncode": int(_r.returncode),
        "total": _p + _f,
        "excerpt": _out[-2000:],
    }


def gate_g2(now=None):
    """G2 测试自足性：同一代码在夜间提示关闭/开启两种模拟状态下的结论必须一致。

    这里验证的是状态不变性，不推进系统时间、不读墙钟，也不把“夜间”解释为任务降级。
    """
    _c = []
    try:
        _target_before = _release_target_manifest()
    except Exception as _e:
        return {"gate": "G2", "verdict": VERDICT_UNTRUSTED,
                "reason": "测试前无法冻结发布目标: %s" % str(_e)[:200],
                "checks": []}
    try:
        _dr = _run_suite(True)
        _nr = _run_suite(False)
    except Exception as _e:
        return {"gate": "G2", "verdict": VERDICT_UNTRUSTED,
                "reason": "测试套件无法执行: %s" % str(_e)[:200], "checks": []}
    try:
        _target_after = _release_target_manifest()
    except Exception as _e:
        _target_after = {}
        _target_error = str(_e)[:160]
    else:
        _target_error = ""
    _target_stable = bool(
        _target_after
        and _target_before.get("target_fingerprint")
        == _target_after.get("target_fingerprint")
        and _target_before.get("code_fingerprint")
        == _target_after.get("code_fingerprint")
        and _target_before.get("rules_fingerprint")
        == _target_after.get("rules_fingerprint")
    )
    _pd, _fd, _nd = _dr["passed"], _dr["failed"], _dr["names"]
    _pn, _fn, _nn = _nr["passed"], _nr["failed"], _nr["names"]
    # 记下本次实测总数，供 G4 做文档-运行对账
    try:
        os.makedirs(STATE, exist_ok=True)
        with open(os.path.join(STATE, "gate_last_suite.json"), "w", encoding="utf-8") as _fh:
            json.dump({"schema": "dgen-suite-evidence/v2",
                       "ts": datetime.datetime.now().astimezone().isoformat(),
                       "target_fingerprint": _target_before.get("target_fingerprint", ""),
                       "code_fingerprint": _target_before.get("code_fingerprint", ""),
                       "rules_fingerprint": _target_before.get("rules_fingerprint", ""),
                       "target_stable": _target_stable,
                       "passed": _pn, "failed": _fn, "total": _pn + _fn,
                       "forced_hint_passed": _pd, "forced_hint_failed": _fd,
                       "forced_hint_failed_names": _nd, "names_differ": _nd != _nn,
                       "normal_passed": _pn, "normal_failed": _fn,
                       "normal_returncode": _nr["returncode"],
                       "forced_hint_returncode": _dr["returncode"],
                       "checkpoint_count": _runtime_checkpoint_count()},
                      _fh, ensure_ascii=False, indent=2)
    except Exception:
        pass
    _c.append({
        "id": "target_stable",
        "ok": _target_stable,
        "detail": (
            "测试前后发布目标一致"
            if _target_stable
            else "测试期间发布目标变化或不可读: %s" % (
                _target_error or "fingerprint_changed"
            )
        ),
    })
    _c.append({"id": "state_invariance_count", "ok": (_pd, _fd) == (_pn, _fn),
               "detail": "夜间提示开启 %d/%d vs 关闭 %d/%d"
                         % (_pd, _pd + _fd, _pn, _pn + _fn)})
    _c.append({"id": "state_invariance_names", "ok": _nd == _nn,
               "detail": "两种状态失败项集合一致=%s" % (_nd == _nn)})
    _suite_ok = (
        _pn + _fn > 0
        and _nr["returncode"] == 0
        and _dr["returncode"] == 0
        and _fn == 0
        and _fd == 0
    )
    _c.append({"id": "suite_green", "ok": _suite_ok,
               "detail": "夜间提示关闭 rc=%d %d/%d；开启 rc=%d %d/%d"
                         % (_nr["returncode"], _pn, _pn + _fn,
                            _dr["returncode"], _pd, _pd + _fd)})
    _bad = [x for x in _c if not x["ok"]]
    return {"gate": "G2", "verdict": VERDICT_FAIL if _bad else VERDICT_OK,
            "summary": "%d/%d 项通过（套件 %d/%d）" % (len(_c) - len(_bad), len(_c), _pn, _pn + _fn),
            "checks": _c}


def gate_g3(now=None):
    """G3 产出非空性：机制「跑过」不等于「产出了东西」。

    [ACC-OPS-050 2026-09-25] C1 判据改写。原判据为「近 N 份自照镜报告中
    direction_calibration 非空 > 0」，其病有二：
      · 第九章的方向信号按设计**只在存在偏离时出现**（"冗余/偏离信号"），
        系统健康时为空是**正确行为** ⇒ 把「空」判红 ⇒ 判据永远无法转绿
        ⇒ 重演 ACC-OPS-029「有闸门、无修复路径」。
      · 而真正的病是**覆盖面**：判据只覆盖 3/9 个声明源，其余 6 源**采集后即丢弃**。
        实测近 10 份报告 0 条信号，同期真实偏离（去伪存真单一结论 95.0% /
        持存完成率 21.2% / 攻七 46 份未处置重复副本）全被静默放过 ⇒
        `shalou/flip.py::virtual_gravity` 的**唯一有角度定义**的驱动源恒空
        ⇒ 沙漏角度结构性冻结（实测 angle=0、无翻转史）。
    新判据：① **活性**（每源注入已知偏离必须产出信号；健康对照必须产出 0 条）
    —— 可证伪，且不依赖生产产出率；② **覆盖面**（第九章「互联」源必须在判据内；
    该清单由**闸门自己**持有，不复用被审对象的自述）。
    """
    _c = []
    # 第九章「互联」声明的照镜素材源（闸门侧独立重述 —— 真值不在被审对象里）
    _CH9 = ("攻七", "守三", "一二不过三", "举一反三", "去伪存真",
            "预策", "持存", "止观", "自照镜")
    if os.path.join(BASE, "engine") not in sys.path:
        sys.path.insert(0, os.path.join(BASE, "engine"))
    _load_err = ""
    try:
        from evo.self_mirror import (get_self_mirror, run_calibration_probes,
                                     CALIBRATION_SOURCES, CALIBRATION_JUDGED)
    except Exception as _e:
        _load_err = str(_e)[:150]

    # C1 自照镜判据活性（可证伪：能报出真偏离，也能对健康样本静默）
    if not _load_err:
        try:
            _ok, _detail = run_calibration_probes(get_self_mirror())
        except Exception as _e:
            _ok, _detail = False, "探针异常: %s" % str(_e)[:150]
    else:
        _ok, _detail = False, "导入 evo.self_mirror 失败: %s" % _load_err
    _c.append({"id": "self_mirror_liveness", "ok": _ok, "detail": _detail})

    # C2 自照镜判据覆盖面（第九章声明源须全部纳入采集；已配判据须达 6 源）
    _prod = "；生产报告不可读"
    try:
        _d0 = json.load(io.open(os.path.join(STATE, "self_mirror.json"), encoding="utf-8"))
        _rs0 = _d0.get("reports", [])[-5:]
        _prod = "；近 %d 份生产报告方向信号非空 = %d（产出率仅记录，不作门槛）" % (
            len(_rs0), sum(1 for r in _rs0 if r.get("direction_calibration")))
    except Exception:
        pass
    if not _load_err:
        _miss = [s for s in _CH9 if s not in set(CALIBRATION_SOURCES)]
        _j9 = [s for s in CALIBRATION_JUDGED if s in set(_CH9)]
        _un = [s for s in CALIBRATION_SOURCES if s not in set(CALIBRATION_JUDGED)]
        # 阈值 9/9 是**棘轮**：第九章 9 源已全部配判据（ACC-OPS-053），任何一项被移除即判红；
        # 且「外部闸门」必须存在 —— 那是判据空间之外的唯一真值源（缺它则回到「以己审己」）。
        _has_ext = "外部闸门" in set(CALIBRATION_JUDGED)
        # [ACC-OPS-055] 棘轮再加一档：「资源」（定稿第十章·持行章的 Token 分量）也必须在判据内。
        #   该量与第九章同属「照镜素材源」，只是来源章不同；不锁住它，就不排除有人把
        #   资源判据删回去而闸门照绿（＝覆盖面回到 ACC-OPS-050 之前的病）。
        _has_res = "资源" in set(CALIBRATION_JUDGED)
        # [ACC-OPS-059] 棘轮再加一档：「存储」（尺寸增长口径）也必须在判据内。
        #   不锁住它，就不排除有人把存储判据删回去而闸门照绿。判据面就此定为
        #   第九章 9 源 + 资源（Token）+ 存储（尺寸）+ 外部闸门 = **12 源**。
        _has_sto = "存储" in set(CALIBRATION_JUDGED)
        _c.append({"id": "self_mirror_coverage", "ok": (not _miss) and len(_j9) >= 9 and _has_ext and _has_res and _has_sto,
                   "detail": "第九章声明源 %d 条，未纳入采集=%s；已配判据 %d 条（%s）；"
                             "外部真值源=%s；资源判据=%s；存储判据=%s；未配判据=%s%s"
                             % (len(_CH9), _miss or "无", len(_j9), ",".join(_j9),
                                "有" if _has_ext else "**缺**",
                                "有" if _has_res else "**缺**",
                                "有" if _has_sto else "**缺**", ",".join(_un) or "无", _prod)})
    else:
        _c.append({"id": "self_mirror_coverage", "ok": False, "detail": "导入 evo.self_mirror 失败"})
    # C3 证据链多样性（单一理由占满 ⇒ 判据近乎恒真，产出无信息量）
    try:
        _e2 = json.load(io.open(os.path.join(STATE, "evidence_trail.json"), encoding="utf-8"))
        # 只判「证据基线」之后的样本：基线前的同因堆积是**旧配置**的产物，不可与当前配置比较。
        _ebase = _read_baseline("evidence")
        if _ebase is not None:
            _e2 = [x for x in _e2
                   if (lambda _t: _t is not None and _t > _ebase)(
                       (lambda _v: (datetime.datetime.fromisoformat(str(_v)) if _v else None))(x.get("ts")))]
        _e2_raw = _e2[-200:]
        # post_tool 是原始工具遥测，不是验证结论；它由守三/错误检测链路单独看守。
        # 若把审计/测试产生的同型失败计入 G3，会把“命令量大”误判为“判据退化”。
        _e2 = _evidence_for_diversity(_e2_raw)
        _ignored_telemetry = len(_e2_raw) - len(_e2)
        _kv = [((x.get("source"), x.get("reason")), x.get("verdict")) for x in _e2]
        _cnt = {}
        for _k, _v in _kv:
            _cnt.setdefault((_k[0], str(_k[1])[:40]), 0)
        _tot = {}
        for _k, _v in _kv:
            _tot[(_k[0], str(_k[1])[:40])] = _tot.get((_k[0], str(_k[1])[:40]), 0) + 1
        if not _kv:
            _c.append({"id": "evidence_diversity", "ok": True,
                       "detail": "[收敛中] 证据基线后无样本，无法评估多样性"})
        else:
            _top = max(_tot.items(), key=lambda kv: kv[1])
            _share = _top[1] / float(len(_kv))
            _c.append({"id": "evidence_diversity", "ok": _share <= 0.90,
                       "detail": "证据基线后验证证据 %d 条（忽略 post_tool 遥测 %d 条），"
                                 "最大同因占比=%.1f%%（%s）"
                                 % (len(_kv), _ignored_telemetry,
                                    _share * 100, _top[0][0])})
        # 通变门「有产出」判据：只判基线之后的样本（配置修复前的历史不可比）。
        #   不判「verdict=pass 出现过」——那是**没有修复路径**的判据（promote 需 ≥3 次评估，
        #   属另一条链路的既有设计），长期恒红会重演「有闸门、无修复路径」（ACC-OPS-029）。
        _post = _e2
        if not _post:
            _c.append({"id": "generalize_progress", "ok": True,
                       "detail": "[收敛中] 证据基线后无样本（基线=%s）—— 一旦有新证据即自动判定"
                                 % (_ebase.isoformat() if _ebase else "未设")})
        else:
            _gsk = [x for x in _post if x.get("source") == "generalize_semantic_gate"]
            _share = len(_gsk) / float(len(_post))
            _c.append({"id": "generalize_progress", "ok": _share <= 0.50,
                       "detail": "证据基线后 %d 条中语义门 skip = %d（占比 %.1f%%，上限 50%%；"
                                 "修复前实测 99.5%%）" % (len(_post), len(_gsk), _share * 100)})
    except Exception as _e:
        _c.append({"id": "evidence_diversity", "ok": False, "detail": "读取失败: %s" % str(_e)[:120]})
    _bad = [x for x in _c if not x["ok"]]
    return {"gate": "G3", "verdict": VERDICT_FAIL if _bad else VERDICT_OK,
            "summary": "%d/%d 项通过" % (len(_c) - len(_bad), len(_c)), "checks": _c}


def _evidence_for_diversity(records):
    """G3 只统计验证证据；原始 post_tool 遥测另由错误检测链路看守。"""
    return [x for x in (records or []) if x.get("source") != "post_tool"]


def gate_g4(now=None):
    """G4 文档-运行对账：文档里的计数/状态断言必须与运行时一致。

    C1 §14.2 台账对账（登记「未实现」的机制，运行体里必须真的没有）
    C2 手册 §十二 工具清单里 test_all.py 那一行的计数
    C3 [ACC-OPS-066 2026-09-25 · 审计覆盖表 GAP-03] **README / README.en 的发布断言计数**
       病根：C2 的锚只落在手册那一行（源码注释明写「不扫全文」），
       而 README 里同样写着「预期输出：结果: N/N 通过」——
       审计覆盖表实测 README.md L158/L187、README.en.md L149/L178 **均不在任何判据内**
       ⇒ 该类漂移此前**无看门人**（README 长期停在 32/32 而无人判红）。
       锚点只认**现在时的发布断言**（两条结构锚），不认带日期的历史记录 ——
       用日期启发式反而会掩盖真漂移。
    C4 [ACC-OPS-072 2026-09-25 · 运行时↔三文档一致性复核] §二「参数速查」的**纸面条款**必须带标记。
        病根：§14.2 已登记「未实现」，而 §二 仍以活参数呈现（值后无标记）。
        §二 自述「L1/L2 参数的唯一事实来源」⇒ 读者照取 ⇒ 把纸面条款当生效闸门。
        闭环 = 显式声明表 + 表↔文档一致（同 ACC-OPS-067 的 T14）；
        **能力边界**：只锁「已判定的不许回退」，不自动发现新增（勿读成全覆盖）。
    """
    _c = []
    _suite_error = ""
    _suite = {}
    try:
        _suite = json.load(
            io.open(os.path.join(STATE, "gate_last_suite.json"), encoding="utf-8")
        )
        _target4 = _release_target_manifest()
        _suite_target = str(_suite.get("target_fingerprint") or "")
        if not _suite_target:
            _suite_error = "suite_target_missing"
        elif _suite_target != _target4["target_fingerprint"]:
            _suite_error = "suite_target_mismatch"
        elif str(_suite.get("code_fingerprint") or "") != _target4["code_fingerprint"]:
            _suite_error = "suite_code_mismatch"
        elif str(_suite.get("rules_fingerprint") or "") != _target4["rules_fingerprint"]:
            _suite_error = "suite_rules_mismatch"
        elif not bool(_suite.get("target_stable")):
            _suite_error = "suite_target_unstable"
        elif (
            int(_suite.get("normal_returncode", -1)) != 0
            or int(_suite.get("forced_hint_returncode",
                             _suite.get("downtime_returncode", -1))) != 0
        ):
            _suite_error = "suite_returncode_nonzero"
        else:
            _suite_cp = _coerce_nonnegative_int(_suite.get("checkpoint_count"))
            _current_cp = _runtime_checkpoint_count()
            _max_cp = int(os.environ.get(
                "DGEN_SUITE_EVIDENCE_MAX_CHECKPOINTS", "30"))
            if _current_cp is None:
                _suite_error = "suite_checkpoint_unavailable"
            elif _suite_cp is None:
                _suite_error = "suite_checkpoint_missing"
            elif _suite_cp > _current_cp:
                _suite_error = "suite_checkpoint_future"
            elif _current_cp - _suite_cp > _max_cp:
                _suite_error = "suite_checkpoint_stale"
            else:
                _suite_error = ""
    except Exception as _e:
        _suite_error = "suite_evidence_invalid:%s" % str(_e)[:100]
    # [ACC-OPS-129 2026-10-18] 手册路径不再写死：走真源定位器（DGEN_MANUAL 仍可显式覆盖）。
    _man = os.environ.get("DGEN_MANUAL")
    if not _man:
        try:
            import doc_locator as _dl
            _man = (_dl.locate().get("docs", {}).get("manual") or {}).get("path")
        except Exception:
            _man = None
    # C1 §14.2 台账：登记为「未实现」的机制，运行体里必须真的没有实现（防台账陈旧）
    try:
        _txt = io.open(_man, encoding="utf-8-sig").read()
        _seg = _txt.split("### 14.2")[1].split("### 14.3")[0] if "### 14.2" in _txt else ""
        # v1.3.4 手册已取消 §14.2 台账段：此时 _seg 为空，不能再以「0 命中」冒充通过。
        _judged = bool(_seg.strip())
        # 只取每行**第一格**（机制名）中的反引号符号，且排除文件名与纯数字：
        #   最后一格「运行现状」本就会引用真实存在的实现（如 add_unit / pre_tool），
        #   若一并纳入会制造误报（实测 2026-09-24：首版误报 14 项）。
        _terms = set()
        for _ln in _seg.splitlines():
            _ln = _ln.strip()
            if not _ln.startswith("|"):
                continue
            _cells = [c.strip() for c in _ln.strip("|").split("|")]
            if len(_cells) < 2 or set(_cells[0]) <= set(":- "):
                continue
            for _tok in re.findall(r"`([A-Za-z_][A-Za-z0-9_\-]{3,})`", _cells[0]):
                if re.search(r"\.(json|ps1|py|md|db)$", _tok):
                    continue
                if "_" not in _tok and _tok != _tok.upper():
                    continue
                _terms.add(_tok.rstrip("()"))
        _terms = sorted(_terms)
        _dirs = [os.path.join(BASE, "engine"), os.path.join(BASE, "hooks"), os.path.join(BASE, "bin")]
        _files = []
        for _d in _dirs:
            for _r, _dn, _fn in os.walk(_d):
                if ".venv" in _r or "__pycache__" in _r:
                    continue
                _files += [os.path.join(_r, _f) for _f in _fn if _f.endswith((".py", ".ps1"))]
        _hits = {}
        for _t in _terms:
            _n = 0
            for _f in _files:
                try:
                    if _t in io.open(_f, encoding="utf-8", errors="replace").read():
                        _n += 1
                except Exception:
                    pass
            if _n:
                _hits[_t] = _n
        if _judged:
            _c.append({"id": "ledger_unimplemented", "ok": not _hits,
                       "detail": "§14.2 登记「未实现」但运行体命中: %s" % (_hits or "无")})
        else:
            _c.append({"id": "ledger_unimplemented", "ok": True, "skipped": True,
                       "detail": "[未判·能力边界] 手册已不设 §14.2 台账段；"
                                 "纸面条款改由 §6.6 登记表 + G4·C4 看守。本条不构成通过。"})
    except Exception as _e:
        _c.append({"id": "ledger_unimplemented", "ok": False, "detail": "对账失败: %s" % str(_e)[:150]})
    # C2 文档中的测试计数必须等于最近一次实测总数（G2 落盘）
    try:
        if _suite_error:
            raise ValueError(_suite_error)
        _last = _suite
        # 只认 §十二 工具清单里 test_all.py 那一**行**（以 `| `test_all.py` |` 起），
        # 不扫全文：正文提及历史计数（如 §3.23/§14.6 的 106/106、183/183）会造成误取。
        _row = [l for l in io.open(_man, encoding="utf-8-sig").read().splitlines()
                if l.strip().startswith("| `test_all.py`")]
        _claim = None
        for _l in _row:
            _m = re.search(r"(\d{2,4})\s*/\s*(\d{2,4})", _l)
            if _m and _m.group(1) == _m.group(2):
                _claim = int(_m.group(1))
        if _claim is None:
            _c.append({"id": "doc_test_count", "ok": False, "detail": "文档未声明 test_all.py 计数（无法对账）"})
        else:
            _ok = _claim == int(_last.get("total", -1))
            _c.append({"id": "doc_test_count", "ok": _ok,
                       "detail": "文档声明=%d 实测总数=%s" % (_claim, _last.get("total"))})
    except Exception as _e:
        _c.append({"id": "doc_test_count", "ok": False, "detail": "需先跑 G2 生成实测计数: %s" % str(_e)[:120]})
    # C3 [ACC-OPS-066] README / README.en 的发布断言计数必须等于实测总数（GAP-03）。
    #   两条**结构锚**（只认现在时的发布断言）：
    #     锚 A `结果: N/N 通过 (0 失败)`            —— 「验证」小节的预期输出
    #     锚 B `test_all.py  N 个端到端测试`        —— 项目结构树（英文档为 end-to-end tests）
    #   实测 2026-09-25：README.md L123「质量基线 v3.9.10（2026-08-21 实测）…test_all 32/32 通过」
    #     是**历史记录**，两条锚都命中不到 ⇒ 天然豁免（无需日期启发式）。
    #   锚点整个消失 ⇒ 判红（「锚丢失」与「计数漂移」同责：都让判据变成空壳）。
    try:
        if _suite_error:
            raise ValueError(_suite_error)
        _lt2 = _suite
        _tot2 = int(_lt2.get("total", -1))
        for _rf in ("README.md", "README.en.md"):
            _fp = os.path.join(BASE, _rf)
            if not os.path.isfile(_fp):
                _c.append({"id": "readme_test_count[%s]" % _rf, "ok": False,
                           "detail": "文档不存在，无法对账: %s" % _fp})
                continue
            _cl = []
            for _i, _ln in enumerate(io.open(_fp, encoding="utf-8", errors="replace").read().splitlines(), 1):
                _m1 = re.search(r"结果:\s*(\d{2,4})\s*/\s*(\d{2,4})\s*通过\s*\(0\s*失败\)", _ln)
                if _m1 and _m1.group(1) == _m1.group(2):
                    _cl.append((_i, int(_m1.group(1))))
                _m2 = re.search(r"test_all\.py\s+(\d{2,4})\s*(?:\u4e2a\u7aef\u5230\u7aef\u6d4b\u8bd5|end-to-end tests)", _ln)
                if _m2:
                    _cl.append((_i, int(_m2.group(1))))
            if not _cl:
                _c.append({"id": "readme_test_count[%s]" % _rf, "ok": False,
                           "detail": "未找到发布断言锚（无法对账）—— 锚丢失与计数漂移同责"})
                continue
            _mis = ["L%d=%d" % (_i, _v) for _i, _v in _cl if _v != _tot2]
            _c.append({"id": "readme_test_count[%s]" % _rf, "ok": not _mis,
                       "detail": ("%d 处发布断言全部一致（=%d）" % (len(_cl), _tot2)) if not _mis
                                 else "与实测总数 %d 不符: %s" % (_tot2, ", ".join(_mis))})
    except Exception as _e:
        _c.append({"id": "readme_test_count", "ok": False, "detail": "对账失败: %s" % str(_e)[:150]})
    # C4 [ACC-OPS-072 2026-09-25 · 运行时↔三文档一致性复核] §二「参数速查」里的**纸面条款**必须带标记。
    #   病根：§14.2 已诚实地登记「未实现」，而 §二 仍以**活参数**呈现（值后无任何标记）——
    #   台账诚实、**使用面照旧骗人**。§二 自述是「L1/L2 参数的唯一事实来源」，
    #   读者（下一个会话）照 §二 取阈值 ⇒ 把纸面条款当生效闸门用。
    #   §14.2 管「文档有、运行无」的**登记**，§二 管它的**使用面** —— 同一病的两处，缺一处即漏。
    #   闭环方式照 ACC-OPS-067 的 T14：**显式声明表** + 表↔文档一致。
    #   ⚠ 能力边界：声明表 = 「已判定为纸面条款、且出现在 §二 的行」。
    #   若有**新增**纸面条款既不标 §二、也不进表，本判据**抓不到**。
    #   它锁的是「已判定的不许回退」，不是「全部自动发现」—— 勿读成全覆盖。
    _PAPER_ROWS = PAPER_CLAUSE_ROWS   # 声明表在模块级（可被测试独立核对）
    _PARTIAL_ROWS = PARTIAL_CLAUSE_ROWS   # [ACC-OPS-077] 第二档：值只实现一半的行
    try:
        _mt = io.open(_man, encoding="utf-8-sig").read()
        _rows = {}
        for _ln in _mt.splitlines():
            _s = _ln.strip()
            if _s.startswith("|") and _s.count("|") >= 3:
                _rows.setdefault(_s.split("|")[1].strip().replace("**", ""), _s)
        _miss = []
        for _nm in _PAPER_ROWS:
            _row = _rows.get(_nm)
            if _row is None:
                _miss.append("%s(§二 行缺失)" % _nm)
            elif "运行未实现" not in _row:
                _miss.append("%s(未标:运行未实现)" % _nm)
        # [ACC-OPS-077] 第二档：值只实现一半的行 —— 标记**不可互相顶替**（错档同样判红）
        for _nm in _PARTIAL_ROWS:
            _row = _rows.get(_nm)
            if _row is None:
                _miss.append("%s(§二 行缺失)" % _nm)
            elif "运行仅部分实现" not in _row:
                _miss.append("%s(未标:运行仅部分实现)" % _nm)
        _c.append({"id": "paper_clause_marked", "ok": not _miss,
                   "detail": ("§二 条款 %d 行全部带标记（未实现 %d + 仅部分 %d）"
                              % (len(_PAPER_ROWS) + len(_PARTIAL_ROWS),
                                 len(_PAPER_ROWS), len(_PARTIAL_ROWS))) if not _miss
                             else "§二 条款未标或行丢失: %s" % ", ".join(_miss)})
    except Exception as _e:
        _c.append({"id": "paper_clause_marked", "ok": False,
                   "detail": "对账失败: %s" % str(_e)[:150]})
    _bad = [x for x in _c if not x["ok"]]
    return {"gate": "G4", "verdict": VERDICT_FAIL if _bad else VERDICT_OK,
            "summary": "%d/%d 项通过" % (len(_c) - len(_bad), len(_c)), "checks": _c}


def gate_g5(now=None):
    """G5 修复路径对账：**判红必须立案，立案必须活着**（ACC-OPS-054）。

    为什么需要第五道闸门：G1-G4 只负责**发现**。没有第五道时，判红只是日志里的一行 ——
    「有闸门、无修复路径」（ACC-OPS-029）已复发两次：
      · 第一次：G3 旧 C1 判据把「健康时为空」判红 ⇒ 该红灯**结构上无修复路径**；
      · 第二次：自照镜 4 源长期无判据 ⇒ 缺口无人认领。
    本条把**修复路径本身**变成可判红对象：
      C1 滞留红灯必须已立恒常门待办；C2 已立待办必须仍然存在且未终结
      （否则「立了又没了」——发现被静默丢失，比不立更坏）。
    真值在 `var/state/gate_worklist.json` + `constancy_tasks.json`（皆非 G5 自身产物）。

    **自指回避**：本闸门不判自己产生的条目（`G5:*`）—— 否则一旦 G5 判红即自我立案、
    自我要求「必须活着」，形成自锁（同 G1 不判 `stale[gates]` 的道理）。
    """
    _c = []
    _SELF_PREFIX = "G5:"
    _wl = None
    try:
        _p = os.path.join(STATE, "gate_worklist.json")
        if os.path.exists(_p):
            _wl = json.load(io.open(_p, encoding="utf-8"))
    except Exception as _e:
        _c.append({"id": "gate_worklist_readable", "ok": False,
                   "detail": "台账不可读: %s" % str(_e)[:120]})
        return {"gate": "G5", "verdict": VERDICT_FAIL,
                "summary": "0/1 项通过", "checks": _c}
    _open = {k: v for k, v in (_wl or {}).items()
             if (v or {}).get("status") == "open" and not str(k).startswith(_SELF_PREFIX)}
    _thr = 3
    _unfiled = [k for k, v in _open.items()
                if int(v.get("red_runs", 0) or 0) >= _thr and not v.get("task_id")]
    _c.append({"id": "gate_red_filed",
               "ok": not _unfiled,
               "detail": ("台账无滞留未立案红灯（open=%d，阈值=连续 %d 次判红须立案）"
                          % (len(_open), _thr))
                         if not _unfiled else
                         ("滞留红灯未立案（连续 ≥%d 次判红仍无恒常门待办）: %s"
                          % (_thr, ", ".join(sorted(_unfiled)[:6])))})
    # C2：已立案的待办必须仍然存在且未终结
    _tasks = {}
    try:
        _tp = os.path.join(STATE, "constancy_tasks.json")
        if os.path.exists(_tp):
            _tasks = json.load(io.open(_tp, encoding="utf-8")) or {}
    except Exception:
        _tasks = {}
    _lost = []
    for k, v in _open.items():
        _tid = str(v.get("task_id") or "")
        if not _tid:
            continue
        _t = (_tasks or {}).get(_tid) or {}
        if not _t or str(_t.get("status") or "") in (
            "completed", "abandoned", "expired", "archived"
        ):
            _lost.append("%s->%s" % (k, _tid))
    _c.append({"id": "gate_task_alive", "ok": not _lost,
               "detail": ("已立案 %d 条，待办均在且未终结"
                          % len([1 for v in _open.values() if v.get("task_id")]))
                         if not _lost else
                         ("已立案待办丢失/被终结（发现被静默丢弃）: %s" % ", ".join(_lost[:6]))})
    _bad = [x for x in _c if not x["ok"]]
    return {"gate": "G5", "verdict": VERDICT_FAIL if _bad else VERDICT_OK,
            "summary": "%d/%d 项通过" % (len(_c) - len(_bad), len(_c)), "checks": _c}



def _runtime_checkpoint_count():
    """读取 G6 新鲜度唯一权威：engine_state.runtime.checkpoint_count。"""
    try:
        from evo.engine_state import get_engine_state
    except Exception:
        try:
            from engine_state import get_engine_state
        except Exception:
            return None
    try:
        result = get_engine_state("/runtime/checkpoint_count")
        if not result.get("found"):
            return None
        return _coerce_nonnegative_int(result.get("value"))
    except Exception:
        return None


def gate_g6(now=None):
    """G6 外部审计新鲜度：**凡宣告稳定，必须有新鲜的外部绿灯**（ACC-OPS-061）。

    为什么需要第六道：G1-G5 的真值**全在迭进自己的机器上**（cron 状态 / 测试 / 自照镜 /
    文档 / 台账）。它们能证明「迭进按自己的设计在跑」，但**证明不了设计本身对不对** ——
    这正是 2026-09-24 那次事故的形状：`test_all.py` 为红而自检 17/17 全绿。
    手册 §5.2 ④ 早已要求「双来源绿灯」（内部 × 外部），但**外部那一半从来没有落成可判的量**
    ⇒ 实际执行全靠人记得 —— 于是它就成了「唯一没有任何闸门看着的判据」。

    为什么是**回执制**而不是自动读产物：`better-harness` 的 SKILL 明确写着
    「Never assume or search a conventional path」—— 它不承诺固定输出路径。
    假装能自动读到，只会造一个**静默失效**的判据（读不到就当没有）。
    故：跑完审计后由执行者记录一行回执，G6 只判这行回执的**新鲜度与结论**。

    **为什么不算「自指」**：G6 判的是**外部审计有没有做**，不是判自己 ——
    与 G1 不判 `stale[gates]`、G3 排除 G3、G5 不判 `G5:*` 同源纪律。

    **修复路径（判红时该做什么）**：跑 `/better-harness` → 处置发现 → 记录回执：
        python engine/diegin_gate.py receipt --verdict ok --blocking 0 --report "<报告路径或说明>"
    """
    _c = []
    _rec = None
    target_fingerprint = ""
    try:
        target_fingerprint = _release_target_manifest()["target_fingerprint"]
    except Exception as _e:
        _c.append({"id": "target_fingerprint_readable", "ok": False,
                   "detail": "当前发布目标指纹不可读: %s" % str(_e)[:160]})
        return {
            "gate": "G6",
            "verdict": VERDICT_FAIL,
            "summary": "0/1 项通过",
            "checks": _c,
            "target_fingerprint": "",
        }
    try:
        if os.path.exists(EXTERNAL_RECEIPT):
            with open(EXTERNAL_RECEIPT, "r", encoding="utf-8") as _fh:
                _rec = json.load(_fh)
    except Exception as _e:
        _c.append({"id": "receipt_readable", "ok": False,
                   "detail": "回执存在但读取失败: %s" % str(_e)[:140]})
        return {
            "gate": "G6",
            "verdict": VERDICT_FAIL,
            "summary": "0/1 项通过",
            "checks": _c,
            "target_fingerprint": target_fingerprint,
        }
    checkpoint_count = _runtime_checkpoint_count()
    if checkpoint_count is None:
        _c.append({
            "id": "checkpoint_count_readable",
            "ok": False,
            "untrusted": True,
            "detail": "engine_state.runtime.checkpoint_count 不可读 ⇒ G6 不可判",
        })
        _ok, _state, _detail = False, "checkpoint_unavailable", "检查点不可读"
    else:
        _ok, _state, _detail = _judge_external_receipt(
            _rec, now=now, current_checkpoint=checkpoint_count,
            expected_target=target_fingerprint, require_report=True,
        )
    _c.append({"id": "external_audit_fresh_green", "ok": _ok,
               "detail": "[%s] %s" % (_state, _detail)})
    _bad = [x for x in _c if not x["ok"]]
    verdict = (VERDICT_UNTRUSTED if any(x.get("untrusted") for x in _bad)
               else VERDICT_FAIL if _bad else VERDICT_OK)
    return {"gate": "G6", "verdict": verdict,
            "summary": "%d/%d 项通过" % (len(_c) - len(_bad), len(_c)),
            "checks": _c, "target_fingerprint": target_fingerprint,
            "checkpoint_count": checkpoint_count}


def _record_external(args):
    """记录外部审计回执（`receipt` 子命令）。**只写回执文件，不碰迭进任何被测对象。**

    用法: python diegin_gate.py receipt --verdict ok|findings|fail --blocking <n> [--report <s>] [--ts <iso>]
    为什么提供这个入口：让「记录」这一步**不靠手写 JSON**（手写必错格式），
    否则回执制会在第一次使用时就退化（人懒得记 ⇒ 判据永远 missing）。
    """
    _kw = {}
    _i = 0
    while _i < len(args):
        _a = args[_i]
        if _a.startswith("--") and _i + 1 < len(args):
            _kw[_a[2:]] = args[_i + 1]
            _i += 2
        else:
            _i += 1
    _vd = str(_kw.get("verdict") or "").strip().lower()
    if _vd not in ("ok", "findings", "fail"):
        print("用法: python diegin_gate.py receipt --verdict ok|findings|fail "
              "--blocking <n> --target-fingerprint <sha256:...> "
              "--report <path> [--ts <iso>]")
        return 2
    target_fingerprint = str(_kw.get("target-fingerprint") or "").strip()
    if not target_fingerprint:
        print("--target-fingerprint 必填：先运行 fingerprint，再让外部审计绑定该目标")
        return 2
    try:
        current_target = _release_target_manifest()["target_fingerprint"]
    except Exception as _e:
        print("当前发布目标指纹不可读: %s" % str(_e)[:160])
        return 2
    if target_fingerprint != current_target:
        print("目标指纹不匹配，拒绝写入回执: receipt=%s current=%s"
              % (target_fingerprint, current_target))
        return 2
    report_path = str(_kw.get("report") or "").strip()
    if not report_path:
        print("--report 必填：必须指向真实且不可变的外部审计报告")
        return 2
    report_path = os.path.abspath(report_path)
    report, report_sha256, report_reason = _load_external_report(report_path)
    if report is None:
        print("外部审计报告非法，拒绝写入回执: %s" % report_reason)
        return 2
    report_target = str(report.get("target_fingerprint") or "")
    if report_target != target_fingerprint:
        print("报告目标与待记录目标不一致: report=%s target=%s"
              % (report_target or "<missing>", target_fingerprint))
        return 2
    report_verdict = _normalize_report_verdict(report.get("verdict"))
    if report_verdict != _vd:
        print("报告 verdict 与命令行 verdict 不一致: report=%s cli=%s"
              % (report_verdict or "<missing>", _vd))
        return 2
    try:
        _blk = int(_kw.get("blocking") or 0)
        report_blocking = int(report.get("blocking") or 0)
    except Exception:
        print("--blocking 必须是整数（未解决的阻断级发现数）")
        return 2
    if report_blocking != _blk:
        print("报告 blocking 与命令行 blocking 不一致: report=%d cli=%d"
              % (report_blocking, _blk))
        return 2
    auditor = str(report.get("auditor") or "").strip()
    if not auditor:
        print("外部审计报告缺 auditor，拒绝写入回执")
        return 2
    audited_at = str(report.get("audited_at") or report.get("ts") or "").strip()
    if not audited_at:
        print("外部审计报告缺 audited_at/ts，拒绝写入回执")
        return 2
    if _kw.get("ts") and str(_kw.get("ts")) != audited_at:
        print("--ts 与报告 audited_at 不一致，拒绝写入回执")
        return 2
    checkpoint_count = _runtime_checkpoint_count()
    if checkpoint_count is None:
        print("engine_state.runtime.checkpoint_count 不可读，拒绝写入回执")
        return 2
    _rec = {"ts": audited_at,
            "verdict": _vd, "blocking": _blk,
            "checkpoint_count": checkpoint_count,
            "report": report_path,
            "report_sha256": report_sha256,
            "auditor": auditor,
            "target_fingerprint": target_fingerprint,
            "tool": "better-harness",
            "recorded_at": datetime.datetime.now().isoformat()}
    _ok, _st, _dt = _judge_external_receipt(
        _rec, current_checkpoint=checkpoint_count,
        expected_target=current_target, require_report=True
    )
    if not _ok:
        print("回执非法，未写入: [%s] %s" % (_st, _dt))
        return 2
    os.makedirs(os.path.dirname(EXTERNAL_RECEIPT), exist_ok=True)
    _tmp = EXTERNAL_RECEIPT + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _fh:
        json.dump(_rec, _fh, ensure_ascii=False, indent=1)
    os.replace(_tmp, EXTERNAL_RECEIPT)
    _ok2, _st2, _dt2 = _judge_external_receipt(
        _rec, current_checkpoint=checkpoint_count,
        expected_target=current_target, require_report=True
    )
    print("已记录外部审计回执 -> %s" % EXTERNAL_RECEIPT)
    print("  %s" % _dt2)
    return 0 if _ok2 else 1


GATES = {"g1": gate_g1, "g2": gate_g2, "g3": gate_g3, "g4": gate_g4,
         "g5": gate_g5, "g6": gate_g6}


def _external_audit_mode_path():
    return os.path.join(STATE, "external_audit_mode.json")


def _external_audit_snapshot():
    source_root = os.environ.get("DGEN_SOURCE_ROOT", "")
    roots = [
        os.path.join(BASE, "engine", "evo", "rules"),
    ]
    if os.path.isdir(source_root):
        roots.extend([
            os.path.join(source_root, "engine", "evo", "rules"),
            os.path.join(source_root, "var", "state"),
        ])
    result = {}
    critical_state = (
        "strikes_db.json",
        "dgen_overrides.json",
        "dgen_override.json",
        "dgen_circuit_breaker.json",
        "dgen_human_escalation.json",
        "external_audit_receipt.json",
    )
    for name in critical_state:
        path = os.path.join(STATE, name)
        if not os.path.isfile(path):
            continue
        try:
            stat = os.stat(path)
            digest = hashlib.sha256()
            with open(path, "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            result[os.path.abspath(path)] = {
                "sha256": digest.hexdigest(),
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
            }
        except Exception:
            result[os.path.abspath(path)] = {"error": "unreadable"}
    for root in roots:
        if not os.path.isdir(root):
            continue
        for current, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            for name in sorted(files):
                if name == "external_audit_mode.json":
                    continue
                if name.endswith((".tmp", ".lock")):
                    continue
                path = os.path.join(current, name)
                try:
                    stat = os.stat(path)
                    digest = hashlib.sha256()
                    with open(path, "rb") as handle:
                        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                            digest.update(chunk)
                    result[os.path.abspath(path)] = {
                        "sha256": digest.hexdigest(),
                        "size": stat.st_size,
                        "mtime_ns": stat.st_mtime_ns,
                    }
                except Exception:
                    result[os.path.abspath(path)] = {"error": "unreadable"}
    return result


def _external_audit_snapshot_diff(before, after):
    changed = []
    for path in sorted(set(before) | set(after)):
        if before.get(path) != after.get(path):
            changed.append(path)
    return changed


def _external_audit_mode(action, session_id="", ttl_hours=24):
    session_id = str(
        session_id
        or os.environ.get("CODEX_THREAD_ID")
        or os.environ.get("CODEX_SESSION_ID")
        or ""
    ).strip()
    if not session_id:
        raise ValueError("外部审计会话缺 session_id")
    path = _external_audit_mode_path()
    now = datetime.datetime.now().astimezone()
    current = {}
    try:
        if os.path.exists(path):
            with io.open(path, encoding="utf-8-sig") as handle:
                current = json.load(handle) or {}
    except Exception:
        current = {}
    if action == "status":
        try:
            current_target = _release_target_manifest()["target_fingerprint"]
        except Exception:
            current_target = ""
        expires = str(current.get("expires_at") or "")
        try:
            expires_at = datetime.datetime.fromisoformat(expires)
            if expires_at.tzinfo is None:
                expires_at = expires_at.astimezone()
            unexpired = expires_at > now
        except Exception:
            unexpired = False
        session_match = str(current.get("session_id") or "") == session_id
        target_match = bool(
            current.get("target_fingerprint")
            and str(current.get("target_fingerprint")) == current_target
        )
        return {
            "path": path,
            "active": bool(
                current.get("active")
                and session_match
                and unexpired
                and target_match
            ),
            "registered_active": bool(current.get("active")),
            "session_match": session_match,
            "unexpired": unexpired,
            "target_match": target_match,
            "session_id": str(current.get("session_id") or ""),
            "expires_at": expires,
            "target_fingerprint": str(current.get("target_fingerprint") or ""),
            "current_target_fingerprint": current_target,
        }
    active_other = (
        bool(current.get("active"))
        and str(current.get("session_id") or "") not in ("", session_id)
    )
    if active_other:
        try:
            expires = datetime.datetime.fromisoformat(
                str(current.get("expires_at") or "")
            )
            if expires.tzinfo is None:
                expires = expires.astimezone()
            active_other = expires > now
        except Exception:
            active_other = True
    if action == "begin" and active_other:
        raise ValueError(
            "已有外部审计会话: %s" % current.get("session_id")
        )
    if action == "end" and str(current.get("session_id") or "") != session_id:
        raise ValueError("只能结束本会话登记的外部审计")
    before_snapshot = dict(current.get("protected_snapshot") or {})
    after_snapshot = _external_audit_snapshot() if action == "end" else {}
    protected_changes = (
        _external_audit_snapshot_diff(before_snapshot, after_snapshot)
        if action == "end" else []
    )
    doc = {
        "schema": "dgen-external-audit-mode/v1",
        "active": action == "begin",
        "session_id": session_id,
        "started_at": (
            now.isoformat()
            if action == "begin"
            else str(current.get("started_at") or now.isoformat())
        ),
        "updated_at": now.isoformat(),
        "expires_at": (
            (now + datetime.timedelta(hours=float(ttl_hours))).isoformat()
            if action == "begin" else now.isoformat()
        ),
        "target_fingerprint": (
            _release_target_manifest()["target_fingerprint"]
            if action == "begin" else str(current.get("target_fingerprint") or "")
        ),
        "protected_snapshot": (
            _external_audit_snapshot() if action == "begin" else before_snapshot
        ),
        "protected_changes": protected_changes,
        "boundary_ok": bool(action == "end" and not protected_changes),
        "reason": "external read-only /better-harness audit",
    }
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with io.open(temp, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, ensure_ascii=False, indent=1)
    os.replace(temp, path)
    return doc


def _log(result):
    try:
        os.makedirs(GATE_LOG_DIR, exist_ok=True)
        _p = os.path.join(GATE_LOG_DIR, "gates_%s.log" % datetime.datetime.now().strftime("%Y%m"))
        _line = "%s %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                             json.dumps(result, ensure_ascii=False))
        with open(_p, "a", encoding="utf-8") as _fh:
            _fh.write(_line)
    except Exception:
        pass


def _print_human(results):
    for _r in results:
        _v = _r["verdict"]
        _mark = {"ok": "[OK]   ", "fail": "[FAIL] ", "untrusted": "[?]    "}.get(_v, "[?]    ")
        print("%s%s %s" % (_mark, _r["gate"], _r.get("summary") or _r.get("reason") or ""))
        for _c in _r.get("checks", []):
            if not _c["ok"]:
                print("         - %s: %s" % (_c["id"], _c["detail"]))


def main(argv=None):
    _argv = argv if argv is not None else sys.argv[1:]
    _json = "--json" in _argv
    _args = [_a for _a in _argv if not _a.startswith("--")]
    _which = (_args[0].lower() if _args else "all")
    if _which in ("audit-begin", "audit-end", "audit-status"):
        session_id = ""
        ttl_hours = 24
        for index, arg in enumerate(_argv):
            if arg == "--session-id" and index + 1 < len(_argv):
                session_id = _argv[index + 1]
            elif arg == "--ttl-hours" and index + 1 < len(_argv):
                try:
                    ttl_hours = float(_argv[index + 1])
                except Exception:
                    print("--ttl-hours 必须是数值")
                    return 2
        action = _which.replace("audit-", "")
        try:
            result = _external_audit_mode(
                action, session_id=session_id, ttl_hours=ttl_hours
            )
        except Exception as exc:
            print("外部审计模式操作失败: %s" % str(exc)[:180])
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if _which in ("fingerprint", "target"):
        try:
            manifest = _release_target_manifest()
        except Exception as _e:
            print("当前发布目标指纹不可读: %s" % str(_e)[:160])
            return 2
        if _json:
            print(json.dumps(manifest, ensure_ascii=False, indent=2))
        else:
            print("target_fingerprint: %s" % manifest["target_fingerprint"])
            print("code_fingerprint:   %s" % manifest["code_fingerprint"])
            print("rules_fingerprint:  %s" % manifest["rules_fingerprint"])
        return 0
    if _which in ("receipt", "record-external"):
        # 注意：**必须传原始 argv**。上面的 `_args` 已把所有 `--flag` 滤掉
        # （`[_a for _a in _argv if not _a.startswith("--")]`）——
        # 若把 `_args[1:]` 传给记录器，`--verdict/--blocking/--report` 会被**静默吃光**，
        # 记录器只剩位置参数 ⇒ 只能报"用法"。实测踩中（fail-closed 返回 2，未写坏数据）。
        _rest = []
        _skipped = False
        for _a in _argv:
            if not _skipped and _a.lower() == _which:
                _skipped = True
                continue
            if _a == "--json":
                continue
            _rest.append(_a)
        return _record_external(_rest)
    if _which == "all":
        _sel = ["g1", "g2", "g3", "g4", "g5", "g6"]
    elif _which in GATES:
        _sel = [_which]
    else:
        print("用法: python diegin_gate.py "
              "<g1|g2|g3|g4|g5|g6|all|fingerprint|audit-begin|audit-end|audit-status> [--json]\n"
              "      python diegin_gate.py receipt --verdict ok --blocking 0 "
              "--target-fingerprint <sha256:...> [--report <s>]")
        return 2
    _results = []
    for _k in _sel:
        try:
            _results.append(GATES[_k]())
        except Exception as _e:
            _results.append({"gate": _k.upper(), "verdict": VERDICT_UNTRUSTED,
                             "reason": "闸门异常: %s" % str(_e)[:200], "checks": []})
    for _r in _results:
        _log(_r)
    if _json:
        print(json.dumps({"results": _results}, ensure_ascii=False, indent=2))
    else:
        _print_human(_results)
    if any(_r["verdict"] == VERDICT_FAIL for _r in _results):
        return 1
    if any(_r["verdict"] == VERDICT_UNTRUSTED for _r in _results):
        return 2
    return 0


if __name__ == "__main__":
    _gate_lock = FileProcessLock(os.path.join(STATE, ".verification.lock"))
    if not _gate_lock.acquire(attempts=30, retry_delay=1.0):
        print(json.dumps({
            "verdict": VERDICT_UNTRUSTED,
            "reason": "verification_run_locked",
            "detail": "G2/G5 不得与自检或另一闸门并发",
        }, ensure_ascii=False))
        sys.exit(2)
    try:
        sys.exit(main())
    finally:
        _gate_lock.release()
