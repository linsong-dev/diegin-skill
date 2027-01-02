"""test_all.py - 迭进 v3.4.0 端到端测试"""
import atexit, sys, io, json, os, shutil, subprocess, tempfile
sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "engine"))

VERBOSE = "--verbose" in sys.argv
passed = 0
failed = 0
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _ignore_source_copy(_directory, names):
    ignored = {
        ".git", ".venv", "var", "skills", "__pycache__", ".pytest_cache",
    }
    return {
        name for name in names
        if name in ignored
        or os.path.islink(os.path.join(_directory, name))
    }


def _bootstrap_source_copy_runner():
    if os.environ.get("DGEN_TEST_ALL_ISOLATED_COPY") == "1":
        return
    temp_root = tempfile.mkdtemp(prefix="dgen_test_all_source_copy_")
    copy_root = os.path.join(temp_root, "Diegin")
    try:
        shutil.copytree(_REPO_ROOT, copy_root, ignore=_ignore_source_copy)
        env = os.environ.copy()
        env["DGEN_TEST_ALL_ISOLATED_COPY"] = "1"
        env["TEMP"] = temp_root
        env["TMP"] = temp_root
        child = [
            sys.executable,
            os.path.join(copy_root, "engine", "test_all.py"),
            *sys.argv[1:],
        ]
        rc = subprocess.call(child, cwd=copy_root, env=env)
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
    sys.exit(rc)


_bootstrap_source_copy_runner()
# [2026-11-29 audit-boundary] Never inherit a production DGEN_ROOT.
# The source-copy runner may be launched by a hook whose environment already
# points DGEN_ROOT at the live runtime. Reusing it made otherwise read-only
# audit probes write runtime rule/state files. Test state always gets a new
# disposable root, regardless of inherited environment.
_INHERITED_DGEN_ROOT = os.environ.get("DGEN_ROOT")
_ISOLATED_ROOT = tempfile.mkdtemp(prefix="dgen_test_all_isolation_")
os.makedirs(os.path.join(_ISOLATED_ROOT, "var", "state"), exist_ok=True)
os.environ["DGEN_ROOT"] = _ISOLATED_ROOT
atexit.register(shutil.rmtree, _ISOLATED_ROOT, ignore_errors=True)
_CODEX_HOME = os.path.abspath(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"))
_DEV_ROOT = (os.environ.get("DGEN_DEV_ROOT") or os.environ.get("DEV_ROOT")
             or os.path.join(os.path.dirname(os.path.dirname(_CODEX_HOME)), "开发"))
_SRC_CFG = os.path.join(_REPO_ROOT, "engine", "config", "config.toml")
_RT_CFG = os.path.join(_CODEX_HOME, "diegin", "engine", "config", "config.toml")
_SHALOU_CORE = os.path.join(_CODEX_HOME, "shalou", "engine", "shalou", "core.py")
_CHAIN_AUDIT = os.path.join(os.path.dirname(_CODEX_HOME), "UI全自动交易链",
                            "00_入口", "链审计_迭进.py")

# [ACC-OPS-046 2026-09-24] 测试自足性的**可验证开关**（供独立闸门 G2 使用）：
#   套件必须在「夜间提示开启/关闭」两种模拟状态下给出**相同**结论，否则说明用例依赖环境状态。
#   这里只覆盖一个布尔提示，不推进系统时间。旧环境变量名保留兼容。
_FORCE_HINT = (
    os.environ.get("DGEN_TEST_FORCE_NIGHT_HINT")
    if os.environ.get("DGEN_TEST_FORCE_NIGHT_HINT") is not None
    else os.environ.get("DGEN_TEST_FORCE_DOWNTIME")
)
if _FORCE_HINT is not None:
    try:
        from evo.main import get_pacemaker as _get_pm
        _get_pm()._check_downtime = (lambda: _FORCE_HINT == "1")
    except Exception:
        pass

def log(msg):
    if VERBOSE:
        print(f"  [TEST] {msg}", flush=True)

def check(name, condition, detail=""):
    global passed, failed
    status = "PASS" if condition else "FAIL"
    d = f" - {detail}" if detail else ""
    msg = f"  [{status}] {name}{d}"
    print(msg, flush=True)
    if condition:
        passed += 1
    else:
        failed += 1
    return condition

def _truth_doc(key):
    """[ACC-OPS-130 2026-10-18] 真源文档路径的唯一出处：doc_locator（派生根 + 清单）。

    病根（本轮实测）：判据里写死 `...手册 v1.3.4.txt`，手册按附录 B 升到 v1.3.5 后
    立刻 FileNotFoundError —— 正是 ACC-OPS-129「代码不得持有真源指纹」要消灭的同一类漂移。
    env 显式覆盖（DGEN_MANUAL / DGEN_SHALOU_DOC）仍由调用方先判。
    """
    try:
        import doc_locator as _dl
        return (_dl.locate().get("docs", {}).get(key) or {}).get("path")
    except Exception:
        return None


def test_pacemaker():
    from evo.main import get_pacemaker
    pm = get_pacemaker()
    _orig_dt = pm._check_downtime
    pm._check_downtime = lambda: False  # 显式关闭夜间提示，避免宿主状态导致 flaky
    r1 = pm.classify({"task": "紧急修复bug"})
    c1 = check("缓急律·只有紧急任务走快速通道", r1["channel"] == "fast_path")
    r2 = pm.classify({"task": "日常提交"})
    pm._check_downtime = lambda: True
    r3 = pm.classify({"task": "日常提交"})
    c2 = check("缓急律·本地时间窗口不改变普通任务分类与深复盘",
               r2["channel"] == "normal"
               and r3["channel"] == "normal"
               and r3["action"] == "standard"
               and r3.get("time_hint_only") is True
               and pm.should_skip_deep_review({"task": "日常提交"}) is False)
    pm._check_downtime = _orig_dt
    return c1 and c2

def test_closure():
    from evo.main import get_closure
    cg = get_closure()
    cg.open("test-item", "测试")
    c1 = check("止观门·打开", len(cg.get_open_items()) == 1)
    cg.close("test-item", "完成", seal=False)
    c2 = check("止观门·封存", cg.is_closed("test-item"))
    return c1 and c2

def test_evidence():
    from evo.main import get_vault
    v = get_vault()
    # v3.8.1 证据有效性门：pass/skip 需引用真实规则 id 或有实质 reason；
    # 测试用 fail/block（无条件保留）保证干净环境可复现
    # [v1.3.1 S8b] 夹具落点隔离：证据库 _log_path 原为模块相对路径
    #   （仓库根 var/state/evidence_trail.json）⇒ 每跑一次 test_all 就向生产证据链追加夹具。
    #   判据只证「裁决记录可写」，不得落生产流水；临时目录内落盘，finally 复原。
    import tempfile, shutil
    tmp = tempfile.mkdtemp(prefix="evidence_trail_test_")
    _log_before, _n_before = v._log_path, len(v._trail)
    v._log_path = os.path.join(tmp, "evidence_trail.json")
    try:
        v.record("r1", "fail", "测试失败证据：预检拦截了高危操作")
        v.record("r2", "block", "测试阻断证据：一二不过三升三错级熔断")
        stats = v.get_stats()
        c1 = check("证据库·裁决记录", stats["total_verdicts"] >= 2)
        _g3 = _load_mod_for_test("_dgen_gate_evidence_scope", "diegin_gate.py")
        _scope = _g3._evidence_for_diversity([
            {"source": "post_tool", "reason": "tool=Bash exit=1"},
            {"source": "evidence_filter", "reason": "verified"},
        ])
        assert len(_scope) == 1 and _scope[0]["source"] == "evidence_filter"
    finally:
        v._log_path = _log_before
        del v._trail[_n_before:]
        shutil.rmtree(tmp, ignore_errors=True)
    return c1

def test_precheck():
    from call_diegin import pre_check
    r = pre_check({"task": "测试", "task_type": "general"})
    c1 = check("预检·决策", r["decision"] in ("allow", "block"))
    c2 = check("预检·缓急律集成", "pace_result" in r)
    return c1 and c2

def test_rules():
    rules_path = os.path.join(os.path.dirname(__file__), "evo", "rules", "interception_rules.json")
    with open(rules_path, "r", encoding="utf-8") as f:
        rules = json.load(f)
    c1 = check("规则库·存在", len(rules) > 0)
    active = sum(1 for r in rules if r.get("lifecycle_status") == "active")
    c2 = check("规则库·活跃规则>0", active > 0, f"{active}条")
    return c1 and c2


def test_verify_rule_audit():
    """静态审计只报真实冲突，重复动作和未定义标签不得冒充冲突。"""
    from evo.rule_audit import audit_rule_library

    def rule(rid, trigger, action, status="active"):
        return {
            "id": rid,
            "trigger_condition": trigger,
            "action": action,
            "confidence": 5.0,
            "severity": "high",
            "lifecycle_status": status,
        }

    rules = [
        rule("r1", "ctx == 1", "suggest_from_pattern; first"),
        rule("r2", "ctx == 1", "pre_check_before_run; second"),
        rule("r3", "ctx == 2", "block; deny"),
        rule("r4", "ctx == 2", "allow; permit"),
        rule("r5", "ctx == 3", "allow; permit", "staging"),
        rule("r6", "ctx == 3", "block; deny"),
        rule("r7", "ctx == 4", "block; deny"),
        rule("r8", "ctx == 4", "block; deny"),
    ]
    report = audit_rule_library(rules, [])
    conflicts = report["conflicts"]

    c1 = check(
        "规则审计·真源未定义标签不告警",
        report["checks"]["warnings"] == 0
        and not any("principle" in item["msg"] for item in report["checks"]["items"]),
    )
    c2 = check(
        "规则审计·阻断/放行判真实冲突",
        conflicts["true_conflict_count"] == 1
        and conflicts["true_conflicts"][0]["rule_ids"] == ["r3", "r4"],
    )
    c3 = check(
        "规则审计·staging不参与实时冲突",
        not any("r5" in c["rule_ids"] for c in conflicts["true_conflicts"]),
    )
    c4 = check(
        "规则审计·双阻断归重复不归冲突",
        conflicts["duplicate_group_count"] == 3
        and not any("r7" in c["rule_ids"] for c in conflicts["true_conflicts"]),
        f"groups={conflicts['duplicate_group_count']}",
    )
    return c1 and c2 and c3 and c4


def test_strike_mechanism():
    """一二不过三：检测strike记录和计数"""
    from call_diegin import load_principle_rules, evidence_filter
    # 测试含 marker_missing 的上下文
    ctx = {"task": "test", "marker_missing": True}
    # dry-run: 不写入 strikes_db（避免测试污染生产状态）
    rules = load_principle_rules(ctx, record_strike=False)
    # 至少返回一条规则（阻断）
    c1 = check("一二不过三·strike触发", len(rules) >= 1, f"{len(rules)}条")
    return c1

def test_empty_context():
    """空上下文预检不崩溃"""
    from call_diegin import pre_check
    r = pre_check({})
    c1 = check("空上下文·决策存在", "decision" in r)
    r2 = pre_check({"task": ""})
    c2 = check("空任务·不崩溃", "decision" in r2)
    return c1 and c2

def test_missing_file_graceful():
    """文件缺失时 engine 不崩溃"""
    import os, json, tempfile
    from evo.main import _get_engine
    eng = _get_engine()
    # 尝试用一个不存在的路径
    c1 = check("引擎加载·成功", eng is not None)
    try:
        rules = eng.get_interceptions(active_only=True)
        c2 = check("获取活跃规则·不崩溃", isinstance(rules, list), f"{len(rules)}条")
    except Exception as e:
        c2 = check("获取活跃规则·不崩溃", False, str(e))
    return c1 and c2

def test_evidence_filter():
    """去伪存真过滤逻辑"""
    from call_diegin import evidence_filter
    from evo.rule_engine import InterceptionRule
    ctx = {"task": "test"}
    # 创建测试规则
    r1 = InterceptionRule(id="test_active", trigger_condition="true", action="allow", severity="low",
                           tags=[], logic_score=0, outcome_score=0, confidence=0,
                           source="test", lifecycle_status="active")
    r2 = InterceptionRule(id="test_staging", trigger_condition="true", action="allow", severity="low",
                           tags=[], logic_score=0, outcome_score=0, confidence=0,
                           source="test", lifecycle_status="staging")
    # [v1.3.1 S8b] 夹具落点隔离：evidence_filter 对 staging 规则会写 skip 证据
    #   ⇒ 每跑一次 test_all 就向生产证据链追加 test_staging 一条（同上，不得落生产）。
    import tempfile, shutil
    from evo.main import get_vault as _get_vault
    _ev = _get_vault()
    tmp = tempfile.mkdtemp(prefix="evidence_filter_test_")
    _log_before, _n_before = _ev._log_path, len(_ev._trail)
    _ev._log_path = os.path.join(tmp, "evidence_trail.json")
    try:
        # staging 因置信度不足应被过滤
        filtered = evidence_filter([r1, r2], ctx)
        c1 = check("active规则通过", any(r.id == "test_active" for r in filtered))
        c2 = check("staging低置信度过滤", not any(r.id == "test_staging" for r in filtered))
    finally:
        _ev._log_path = _log_before
        del _ev._trail[_n_before:]
        shutil.rmtree(tmp, ignore_errors=True)
    return c1 and c2


def test_op_contains():
    """去伪存真·op_contains 谓词（P2方案A）：字段白名单精确命中 + AND NOT prechecked"""
    from evo.rule_engine import RuleEngine
    eng = RuleEngine()
    ok1 = eng._match_condition("op_contains(tool_error_Bash)", {"blocked_error_type": "tool_error_Bash"})
    ok2 = eng._match_condition("op_contains(command_failure)", {"op": "command_failure"})
    ok3 = not eng._match_condition("op_contains(tool_error_Bash)", {"task": "普通任务"})
    ok4 = eng._match_condition("op_contains(hooks_ps1_bom) AND NOT prechecked", {"blocked_error_type": "hooks_ps1_bom"})
    ok5 = not eng._match_condition("op_contains(x)", {"blocked_error_type": "tool_error_Bash"})
    ok6 = not eng._match_condition("op_contains()", {"blocked_error_type": "x"})
    ok7 = not eng._match_condition("op_contains(error_type)", {"error_type": "Bash"})
    c1 = check("op_contains·命中blocked_error_type", ok1)
    c2 = check("op_contains·命中op字段", ok2)
    c3 = check("op_contains·无关字段不命中", ok3)
    c4 = check("op_contains·AND NOT prechecked", ok4)
    c5 = check("op_contains·短token拒绝", ok5)
    c6 = check("op_contains·空参数拒绝", ok6)
    c7 = check("op_contains·字段名撞名拒绝", ok7)
    return c1 and c2 and c3 and c4 and c5 and c6 and c7


def test_token_governance():
    """TOKEN 治理：Shalou 写侧降噪 + 会话预算哨兵 + 目标预算护栏"""
    import os, json, tempfile, sqlite3
    # 1) memory_archive 写侧降噪：JSON 全文/长转储不落库
    try:
        import sys as _sys
        _shalou_engine = ""
        _codex_home = os.environ.get("CODEX_HOME", "")
        if _codex_home:
            _shalou_engine = os.path.join(os.path.dirname(os.path.dirname(_codex_home)), "开发", "本地源码库", "shalou", "engine")
        if _shalou_engine and os.path.isdir(_shalou_engine):
            _sys.path.insert(0, _shalou_engine)
        from shalou.diegin_integration import _archive_summary, memory_archive, _ARCHIVE_TOTAL_LIMIT
        big = json.dumps({"action": "begin", "intent_summary": "x" * 500, "detail": "y" * 1000}, ensure_ascii=False)
        s = _archive_summary(big)
        c1 = check("TOKEN·归档摘要压缩", len(s) <= 240 and "y" * 1000 not in s, f"{len(s)}字符")
        calls = []
        import shalou.diegin_integration as _di
        class _Fake:
            def archive(self, rule_id, content):
                calls.append(content)
                return True
        _di._MEMORY_ADAPTER = _Fake()
        memory_archive("t_rule", big, {"ctx": "z" * 800})
        c2 = check("TOKEN·归档全文不落库", bool(calls) and len(calls[0]) <= _ARCHIVE_TOTAL_LIMIT and "y" * 1000 not in calls[0], f"{len(calls[0]) if calls else 0}字符")
    except Exception as e:
        c1 = check("TOKEN·归档摘要压缩", False, str(e))
        c2 = check("TOKEN·归档全文不落库", False, str(e))
    # 2) 上下文治理：按真实模型窗口分级；压缩优先，不以 150K 硬打断任务
    _warn_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "var", "state", "token_budget_warn.json")
    _warn_backup = None
    if os.path.exists(_warn_path):
        with open(_warn_path, encoding="utf-8") as _fw:
            _warn_backup = _fw.read()
    # [ACC-OPS-103 2026-10-11] 测试卫生：本用例把**测试会话**写进 token_budget_warn.json，
    #   旧写法只在「改前文件存在」时回写，否则测试残留（session_id=test_*/goal_level≥1）会永久留在
    #   真源库里，使本用例**第二次运行必红**（实测 2026-10-08 残留 test_goal_session/goal_level=2
    #   ⇒ TOKEN·目标预算提示 / 预算耗尽强制 双双判红）。清理口径：只删/回写名称含 test_ 的记录，
    #   真实会话记录一律不碰。
    def _warn_cleanup():
        try:
            if os.path.exists(_warn_path):
                _txt = open(_warn_path, encoding="utf-8").read()
                if "test_" in _txt:
                    os.remove(_warn_path)
        except Exception:
            pass
        try:
            if _warn_backup is not None and "test_" not in _warn_backup:
                with open(_warn_path, "w", encoding="utf-8") as _fw2:
                    _fw2.write(_warn_backup)
        except Exception:
            pass
    _tmp_rollout = None
    _tmp_goal_db = None
    _ctx_tmp = tempfile.mkdtemp(prefix="dgen_ctx_")
    _ctx_warn_path = os.path.join(_ctx_tmp, "token_budget_warn.json")
    try:
        import call_diegin as _cd
        import uuid as _uuid
        _home = os.environ.get("CODEX_HOME", "")
        _sid = "test_tokenguard_" + _uuid.uuid4().hex[:8]
        _dir = os.path.join(_home, "sessions", "test", "token")
        os.makedirs(_dir, exist_ok=True)
        _rf = os.path.join(_dir, f"rollout-{_sid}-x.jsonl")
        _tmp_rollout = _rf
        _window = 996147

        def _write_usage(_tokens):
            _evt = {"timestamp": "2026-11-05T00:00:00Z", "type": "event_msg", "payload": {
                "type": "token_count",
                "info": {"last_token_usage": {"input_tokens": _tokens},
                         "model_context_window": _window}}}
            with open(_rf, "w", encoding="utf-8") as _fh:
                _fh.write(json.dumps(_evt) + "\n")

        # DeepSeek 1M 模型在 180K 时仍有大量余量；旧 150K 阈值会在此处误打断。
        _write_usage(180000)
        _g = _cd._session_size_guard(_sid, state_path=_ctx_warn_path, compact_limit=750000)
        c3 = check("TOKEN·180K/真实1M窗口不提示", _g == "", (_g or "无注入")[:60])
        # 哨兵必须以真实窗口落 ratio；否则持行章会继续把 150K 当 100% 服务上限。
        _wj = {}
        try:
            with open(_ctx_warn_path, encoding="utf-8") as _wf:
                _wj = json.load(_wf)
        except Exception:
            _wj = {}
        _rt = _wj.get("ratio")
        _custom_guard_cfg = os.path.join(_ctx_tmp, "custom_token_guard.toml")
        with open(_custom_guard_cfg, "w", encoding="utf-8") as _cg:
            _cg.write("[token_guard]\nhandoff_pct=85\nhandoff_enabled=true\n")
        _custom_policy = _cd._load_token_guard_policy(_custom_guard_cfg)
        _c3b = bool(
            isinstance(_rt, (int, float))
            and abs(float(_rt) - 180000.0 / _window) < 0.001
            and int(_wj.get("model_context_window", 0) or 0) == _window
            and int(_wj.get("compact_limit_tokens", 0) or 0) == 750000
            and float(_wj.get("handoff_pct", 0) or 0) == 90.0
            and float(_custom_policy.get("handoff_pct", 0) or 0) == 85.0
        )
        c3b = check("TOKEN·压缩基准与可调比例已落盘", _c3b,
                    ("ratio=%s window=%s compact=%s handoff=%s" % (
                        _rt, _wj.get("model_context_window"),
                        _wj.get("compact_limit_tokens"), _wj.get("handoff_pct")))
                    if _c3b else "缺失/口径错误")
        # 旧单槽游标迁移到 per-session map；并行会话不再互抢同一档位。
        with open(_ctx_warn_path, "w", encoding="utf-8") as _wf:
            json.dump({"session_id": "stale_session_without_rollout", "level": 3}, _wf)
        _cd._session_size_guard(_sid, state_path=_ctx_warn_path, compact_limit=750000)
        with open(_ctx_warn_path, encoding="utf-8") as _wf:
            _owner_state = json.load(_wf)
        c3i = check("TOKEN·并行会话游标隔离",
                    _owner_state.get("session_id") == _sid
                    and "stale_session_without_rollout" in (_owner_state.get("sessions") or {}),
                    "owner=%s sessions=%d" % (_owner_state.get("session_id"),
                                               len(_owner_state.get("sessions") or {})))
        _write_usage(490000)
        _g_soft = _cd._session_size_guard(_sid, state_path=_ctx_warn_path, compact_limit=750000)
        c3d = check("TOKEN·65%压缩基准保持静默", _g_soft == "",
                    (_g_soft or "").strip()[:60])
        _write_usage(605000)
        _g_cp = _cd._session_size_guard(_sid, state_path=_ctx_warn_path, compact_limit=750000)
        c3e = check("TOKEN·80%压缩基准保持静默", _g_cp == "",
                    (_g_cp or "").strip()[:60])
        _write_usage(680000)
        _g_hard = _cd._session_size_guard(_sid, state_path=_ctx_warn_path, compact_limit=750000)
        c3f = check("TOKEN·90%压缩基准自动交接提示词",
                    bool(_g_hard) and "交接提示词" in _g_hard
                    and "新会话启动语" in _g_hard, (_g_hard or "").strip()[:100])
        # 压缩后占用会回落；必须降档复位，之后再次升压仍能提示（防状态游标永久卡死）。
        _write_usage(100000)
        _g_reset = _cd._session_size_guard(_sid, state_path=_ctx_warn_path, compact_limit=750000)
        try:
            with open(_ctx_warn_path, encoding="utf-8") as _wf:
                _reset_state = json.load(_wf)
        except Exception:
            _reset_state = {}
        c3g = check("TOKEN·压缩回落后降档复位", _g_reset == "" and int(_reset_state.get("level", -1) or 0) == 0,
                    "level=%s" % _reset_state.get("level"))
        _write_usage(680000)
        _g_rearm = _cd._session_size_guard(_sid, state_path=_ctx_warn_path, compact_limit=750000)
        c3h = check("TOKEN·回落后再次升压可交接", bool(_g_rearm) and "交接提示词" in _g_rearm,
                    (_g_rearm or "").strip()[:80])
        # [§0-C:191 回归锁 2026-09-12] 工具链体量信号：正常轮必须静默；重轮必须给出数字
        try:
            _tp_dir = os.path.join(_home, "sessions", "test", "c191lock")
            os.makedirs(_tp_dir, exist_ok=True)
            _sid2 = "c191lock_" + _uuid.uuid4().hex[:8]
            _tp_f = os.path.join(_tp_dir, "rollout-%s-x.jsonl" % _sid2)
            with open(_tp_f, "w", encoding="utf-8") as _tf:
                _tf.write(json.dumps({"type": "response_item", "payload": {
                    "type": "message", "role": "assistant", "content": [{"text": "a"}]}}) + "\n")
                _tf.write(json.dumps({"type": "response_item", "payload": {
                    "type": "function_call_output", "output": "z" * 500}}) + "\n")
                _tf.write(json.dumps({"type": "response_item", "payload": {
                    "type": "message", "role": "assistant", "content": [{"text": "b"}]}}) + "\n")
            _q1 = _cd._toolchain_pressure(_sid2)              # 默认阈值 3 万 → 应静默
            c4 = check("§0-C·工具链信号默认静默(不刷屏)", _q1 == "", "len=%d" % len(_q1 or ""))
            _q2 = _cd._toolchain_pressure(_sid2, min_chars=100)  # 降阈值 → 应给数
            c5 = check("§0-C·工具链信号可触发且含数字", bool(_q2) and "万字符" in _q2 and "次" in _q2,
                       (_q2 or "").strip()[:60])
            os.remove(_tp_f)
        except Exception as _te:
            c4 = check("§0-C·工具链信号默认静默(不刷屏)", False, str(_te)[:60])
            c5 = check("§0-C·工具链信号可触发且含数字", False, str(_te)[:60])
    except Exception as e:
        c3 = check("TOKEN·180K/真实1M窗口不提示", False, str(e))
        c3b = check("TOKEN·压缩基准与可调比例已落盘", False, str(e)[:60])
        c3i = check("TOKEN·并行会话游标隔离", False, str(e)[:60])
        c3d = check("TOKEN·65%压缩基准保持静默", False, str(e)[:60])
        c3e = check("TOKEN·80%压缩基准保持静默", False, str(e)[:60])
        c3f = check("TOKEN·90%压缩基准自动交接提示词", False, str(e)[:60])
        c3g = check("TOKEN·压缩回落后降档复位", False, str(e)[:60])
        c3h = check("TOKEN·回落后再次升压可提示", False, str(e)[:60])
    finally:
        if _tmp_rollout and os.path.exists(_tmp_rollout):
            os.remove(_tmp_rollout)
        import shutil as _shutil
        _shutil.rmtree(_ctx_tmp, ignore_errors=True)
        _warn_cleanup()
    # 3) 目标预算护栏：无 budget 且已用 >50K → 提示补设
    try:
        import call_diegin as _cd
        import uuid as _uuid
        _warn_cleanup()   # [ACC-OPS-103] 目标预算护栏需从干净游标起算（防上一用例残留 goal_level）
        _db = os.path.join(os.environ.get("CODEX_HOME", ""), "goals_test_" + _uuid.uuid4().hex[:8] + ".sqlite")
        _tmp_goal_db = _db
        if os.path.exists(_db):
            os.remove(_db)
        _con = sqlite3.connect(_db)
        _con.execute("CREATE TABLE thread_goals (thread_id TEXT PRIMARY KEY, goal_id TEXT, objective TEXT, status TEXT, token_budget INTEGER, tokens_used INTEGER, created_at_ms INTEGER, updated_at_ms INTEGER)")
        _con.execute("INSERT INTO thread_goals VALUES ('test_goal_session','g1','目标','active',NULL,60000,0,0)")
        _con.commit(); _con.close()
        _g2 = _cd._goal_budget_guard("test_goal_session")
        c4 = check("TOKEN·目标预算提示", _g2 and "token_budget" in _g2, _g2[:60] if _g2 else "无注入")
        _con = sqlite3.connect(_db)
        _con.execute("UPDATE thread_goals SET token_budget=50000, tokens_used=60000")
        _con.commit(); _con.close()
        _g3 = _cd._goal_budget_guard("test_goal_session")
        c5 = check("TOKEN·预算耗尽强制", _g3 and "预算耗尽" in _g3, _g3[:60] if _g3 else "无注入")
    except Exception as e:
        c4 = check("TOKEN·目标预算提示", False, str(e))
        c5 = check("TOKEN·预算耗尽强制", False, str(e))
    finally:
        if _tmp_goal_db and os.path.exists(_tmp_goal_db):
            try:
                os.remove(_tmp_goal_db)
            except Exception:
                pass
        _warn_cleanup()
    return c1 and c2 and c3 and c3b and c3i and c3d and c3e and c3f and c3g and c3h and c4 and c5


def test_gongqi_noise_filter():
    """攻七推荐：工具名级伪模式整体剔除 + priority 标记正确"""
    from evo.rule_engine import build_gongqi_suggestions

    class _FakePat:
        def __init__(self, pid, scenario, decision, conf, trig, created_at=""):
            self.id = pid
            self.trigger_scenario = scenario
            self.decision_logic = decision
            self.confidence = conf
            self.trigger_condition = trig
            self.created_at = created_at

    noise = _FakePat("pat_noise_bash", "tool_Bash", "工具名级伪模式决策逻辑" * 4, 5.0, "tool_name == 'Bash'")
    rich = _FakePat("pat_rich_write", "PS写文件", "写含中文文件用 WriteAllText UTF-8 NoBOM 原子写并读回验证", 4.9, "tool_name == 'PowerShell' and 'Set-Content' in command")
    low = _FakePat("pat_low", "低置信", "短逻辑", 3.0, "op_contains(xxx)")
    old_pat = _FakePat("pat_old_same_conf", "旧经验", "同分旧经验决策逻辑内容足够长用于测试排序", 5.0, "tool_name == 'PowerShell' and 'X' in command", "2026-08-01T10:00:00")
    new_pat = _FakePat("pat_new_same_conf", "新经验", "同分新经验决策逻辑内容足够长用于测试排序", 5.0, "tool_name == 'PowerShell' and 'Y' in command", "2026-08-09T16:00:00")
    sug = build_gongqi_suggestions([noise, rich, low])
    ids = [s["id"] for s in sug]
    c1 = check("攻七·工具名级伪模式剔除", "pat_noise_bash" not in ids)
    c2 = check("攻七·priority标记正确", len(sug) > 0 and sug[0]["priority"] is True and sug[0]["id"] == "pat_rich_write")
    sug2 = build_gongqi_suggestions([old_pat, new_pat])
    ids2 = [s["id"] for s in sug2]
    c3 = check("攻七·同分新优先", ids2 == ["pat_new_same_conf", "pat_old_same_conf"])
    return c1 and c2 and c3

def test_noise_reason():
    """攻七质量门 _noise_reason：正则 ?? 惰性量词误判回归 + 真乱码仍拦截"""
    from evo.rule_engine import _noise_reason

    c1 = check("质量门·含斜杠/反斜杠的正常文本放行",
               _noise_reason("收集信息先核验链接与目标一致（owner/仓库名）；页面超时降级 GitHub API / raw README；多源数据不一致以官方为准") == "")
    c2 = check("质量门·含反斜杠路径的正常文本放行",
               _noise_reason("递归删除/移动目录前：GetFullPath 验证目标绝对路径前缀在授权范围内；再 Directory.Delete($p,$true)") == "")
    c3 = check("质量门·真乱码路径 E:\\??\\ 仍拦截",
               "含乱码路径" in _noise_reason("写文件到 E:" + chr(92) + chr(63)*2 + chr(92) + "x 后读回验证"))
    c4 = check("质量门·U+FFFD 拦截", "U+FFFD" in _noise_reason("乱码" + chr(0xFFFD) + "文本"))
    c5 = check("质量门·空决策逻辑拦截", _noise_reason("   ") == "空决策逻辑")
    c6 = check("质量门·测试样本拦截", "疑似测试/临时样本" in _noise_reason("先写 test.txt 验证"))
    c7 = check("质量门·perf-test 样本拦截", "疑似测试/临时样本" in _noise_reason("echo perf-test"))
    return c1 and c2 and c3 and c4 and c5 and c6 and c7




def test_shousan_guard_cap():
    """守三下调 50% 上限（2026-09-05 第六章）：P6 正向调权不得超过守三下调总和的一半"""
    import tempfile
    import shousan_guard as _sg
    from shousan_guard import record, cap
    _tmp = tempfile.mkdtemp(prefix="sguard_test_")
    _sg._STATE_PATH = os.path.join(_tmp, "shousan_down_regs.json")
    _rid = "test_sguard_cap_rule"
    record(_rid, 0.4, reason="test 守三下调登记")
    c1 = check("守三帽·无下调记录不过滤", cap(_rid + "_none", 0.2) == 0.2)
    c2 = check("守三帽·P6上限=50%守三下调", cap(_rid, 0.5) == 0.2)
    c3 = check("守三帽·低于上限原样放行", cap(_rid, 0.1) == 0.1)
    return c1 and c2 and c3


def test_arbiter_p3_resume():
    """P3(恒常门恢复)期间 P6 单点豁免：方向调权静默，不动 completion_criteria"""
    from arbiter import ConflictArbiter
    from rule_engine import RuleEngine, InterceptionRule
    _arb = ConflictArbiter(RuleEngine())
    c1 = check("P3豁免·默认未置位", getattr(_arb, "_p3_resume", False) is False)
    _ir = InterceptionRule(id="test_p3_resume_rule", trigger_condition="true", action="block", severity="high",
                           tags=[], logic_score=0, outcome_score=0, confidence=5.0,
                           source="test", lifecycle_status="active")
    _hits = [{"text": "历史高置信阻断案例：同类高危操作必须拦截", "score": 0.95, "space": "rule"}]
    _arb.resolve([_ir], [], shalou_hits=_hits, constancy_state={"resumed": True})
    c2 = check("P3豁免·恢复期置位", _arb._p3_resume is True)
    c3 = check("P3豁免·恢复期无方向调权", (getattr(_ir, "_mem_conf_adj", 0) or 0) == 0)
    return c1 and c2 and c3


def test_holder_ch10_entry():
    """第十章持行章 ch10 入口：三类信号注入 + 只读不自动改规则"""
    import tempfile
    import evo.holder as _holder
    _tmp = tempfile.mkdtemp(prefix="holder_test_")
    _holder._VAR_DIR = _tmp
    _holder._STATE_DIR = os.path.join(_tmp, "state")
    r = _holder.ch10_entry({"task": "第十章持行章测试"}, {"decision": "allow"}, matched_ids=["test_ch10_rule"])
    c1 = check("持行章·入口标记", r.get("source") == "ch10_holder" and r.get("principle") == "持行·律令章")
    _sig = r.get("signals", {})
    c2 = check("持行章·三类信号注入", {"force_activate", "blind_zone", "deposition"} <= set(_sig))
    c3 = check("持行章·侧压系数输出", isinstance(r.get("side_pressure", {}).get("side_pressure"), float))
    c4 = check("持行章·守真不越权", "candidates" in _sig.get("deposition", {}) or _sig.get("deposition", {}).get("warning") is not None)
    return c1 and c2 and c3 and c4


def test_mode_residency_recovery():
    """持行章·模式驻留异常恢复（2026-09-15 修复·标志永久置位）：
    (a) 已人工结案的 fatal 档案不再挂住 shousan_fatal；
    (b) 未结案的 fatal 仍激活；
    (c) 活跃模式受硬上限强制复位（沙漏·工程关注项 #3）。
    """
    import tempfile
    import json as _json
    import evo.holder as _holder
    _tmp = tempfile.mkdtemp(prefix="residency_test_")
    _ov, _os_ = _holder._VAR_DIR, _holder._STATE_DIR
    _holder._VAR_DIR = _tmp
    _holder._STATE_DIR = os.path.join(_tmp, "state")
    os.makedirs(_holder._STATE_DIR, exist_ok=True)
    _sd = _holder._STATE_DIR

    def _w(name, obj):
        with open(os.path.join(_sd, name), "w", encoding="utf-8") as _f:
            _json.dump(obj, _f, ensure_ascii=False)

    try:
        _w("holder_state.json", {})
        _w("dgen_enforcement_mode.json", {"mode": "enforce"})
        _w("dgen_fatal_errors.json", {"command_failure": {"permanent": True}})
        _w("dgen_human_escalation.json",
           {"command_failure": {"status": "confirmed", "confirmed_at": "2026-08-27T12:10:09+08:00"}})
        _a = _holder._active_modes_from_state()
        c1 = check("驻留·已结案 fatal 不再挂住模式", "shousan_fatal" not in _a, "active=%s" % _a)

        _w("dgen_human_escalation.json", {"command_failure": {"status": "awaiting_human"}})
        _b = _holder._active_modes_from_state()
        c2 = check("驻留·未结案 fatal 仍激活", "shousan_fatal" in _b, "active=%s" % _b)

        _cap = _holder.MODE_RESIDENCY_HARD_CAP
        _w("holder_state.json",
           {"modes": {"shousan_fatal": {"start_round": 1, "last_activity_round": 1}}})
        _w("self_mirror.json", {"round": 1 + _cap + 5})
        _r = _holder.mode_residency_check(_holder._active_modes_from_state(),
                                          has_user_input=False, produced=False)
        c3 = check("驻留·硬上限强制复位",
                   any(x.get("mode") == "shousan_fatal" for x in _r), "resets=%s" % _r)
        _m = _holder._holder_state().get("modes", {}).get("shousan_fatal", {})
        # [v1.3.1 S5-05] 模式记录字段改用 since_round（规格字段表：active/since_round/
        #   dwell_rounds/soft_timeout_rounds/hard_cap_rounds）。上方的夹具仍写旧名 start_round，
        #   顺带锁住「旧字段可回读」的向后兼容（mode_residency_check 有 start_round 回落）。
        c4 = check("驻留·复位后重新挂载并重新计时",
                   _m.get("since_round") == 1 + _cap + 5, "modes=%s" % _m)

        # [S10-02] 用户输入必须先于硬上限触发 user_switch。
        _w("holder_state.json",
           {"modes": {"shousan_fatal": {"since_round": 1, "last_counted_round": 1,
                                         "no_output_streak": 0}}})
        _w("self_mirror.json", {"round": 5})
        _r_user = _holder.mode_residency_check(["shousan_fatal"], has_user_input=True, produced=False)
        c5 = check("驻留·用户输入走 user_switch",
                   any(x.get("mode") == "shousan_fatal" and x.get("exit_reason") == "user_switch"
                       for x in _r_user), "resets=%s" % _r_user)

        # [S10-02] 无输入无产出时，soft_timeout 必须先于 hard_cap。
        _w("holder_state.json",
           {"modes": {"shousan_fatal": {"since_round": 1, "last_counted_round": 1,
                                         "no_output_streak": 2}}})
        _w("self_mirror.json", {"round": 5})
        _r_soft = _holder.mode_residency_check(["shousan_fatal"], has_user_input=False, produced=False)
        c6 = check("驻留·软超时优先于硬上限",
                   any(x.get("mode") == "shousan_fatal" and x.get("exit_reason") == "soft_timeout"
                       for x in _r_soft), "resets=%s" % _r_soft)

        # [S10-02] 单一口径：user_switch 也必须写入 holder_audit 的 mode_residency_reset。
        _audit_path = os.path.join(_tmp, "logs", "holder_audit.jsonl")
        _audit_rows = []
        if os.path.isfile(_audit_path):
            _audit_rows = [_json.loads(x) for x in io.open(_audit_path, encoding="utf-8") if x.strip()]
        c7 = check("驻留·复位审计单一口径",
                   any(x.get("event") == "mode_residency_reset" and x.get("exit_reason") == "user_switch"
                       for x in _audit_rows), "audit_rows=%s" % _audit_rows[-3:])
    finally:
        _holder._VAR_DIR, _holder._STATE_DIR = _ov, _os_
    return c1 and c2 and c3 and c4 and c5 and c6 and c7


def test_force_activate_alias_and_dedup():
    """[S10-04] force_activate: win_id 前缀归一 + 同轮台账去重。"""
    import tempfile
    import json as _json
    import evo.holder as _holder
    _tmp = tempfile.mkdtemp(prefix="force_activate_test_")
    _ov, _os_ = _holder._VAR_DIR, _holder._STATE_DIR
    _holder._VAR_DIR = _tmp
    _holder._STATE_DIR = os.path.join(_tmp, "state")
    os.makedirs(_holder._STATE_DIR, exist_ok=True)
    _sd = _holder._STATE_DIR

    def _w(name, obj):
        with open(os.path.join(_sd, name), "w", encoding="utf-8") as _f:
            _json.dump(obj, _f, ensure_ascii=False)

    try:
        _ring = []
        for _rnd in range(1, 6):
            _ring.append({"round": _rnd,
                          "matched": ["pat_rule_demo", "pat_rule_other"],
                          "win_id": "demo" if _rnd == 5 else ""})
        _w("holder_state.json", {"activation_ring": _ring})
        _w("self_mirror.json", {"round": 5})
        _cands = _holder.force_activate_candidates()
        _ids = [c.get("rule_id") for c in _cands]
        c1 = check("强制激活·win_id 前缀归一后已胜出不入候选",
                   "pat_rule_demo" not in _ids and "pat_rule_other" in _ids, "cands=%s" % _ids)
        _other = next((c for c in _cands if c.get("rule_id") == "pat_rule_other"), {})
        c2 = check("强制激活·won_basis 记录归一身份",
                   _other.get("won_basis", {}).get("normalized_id") == "other"
                   and _other.get("won_basis", {}).get("wins") == 0, "basis=%s" % _other.get("won_basis"))
        _n1 = _holder.log_force_activate(_cands, 5)
        _n2 = _holder.log_force_activate(_cands, 5)
        _log_path = os.path.join(_sd, "force_activate_log.jsonl")
        _lines = [x for x in io.open(_log_path, encoding="utf-8") if x.strip()]
        c3 = check("强制激活·同轮台账去重", _n1 == len(_cands) and _n2 == 0 and len(_lines) == len(_cands),
                   "n1=%s n2=%s lines=%s" % (_n1, _n2, len(_lines)))
    finally:
        _holder._VAR_DIR, _holder._STATE_DIR = _ov, _os_
    return c1 and c2 and c3


def test_case_prototype_idempotent():
    """B方案 case_prototype 空间：同场景幂等登记 + 重复登记不吞战绩 + 连续成功阈值"""
    import tempfile
    import shalou.diegin_integration as _di
    from shalou.codex_adapter import CodexMemoryAdapter
    _tmp = tempfile.mkdtemp(prefix="caseproto_test_")
    _old_adapt = _di._MEMORY_ADAPTER
    _di._MEMORY_ADAPTER = CodexMemoryAdapter(storage_path=_tmp)
    try:
        _key = "verify_fix::caseproto_幂等测试场景"
        _u1 = _di.write_case_prototype("场景A首次登记文本", uid_seed=_key)
        _u2 = _di.write_case_prototype("场景A重复登记文本(描述变化)", uid_seed=_key)
        c1 = check("case原型·uid 场景幂等", bool(_u1) and _u1 == _u2)
        _r1 = _di.record_case_outcome(_u1, ok=True)
        _r2 = _di.record_case_outcome(_u1, ok=True)
        c2 = check("case原型·连续成功累计", _r2.get("consecutive_success") == 2)
        _u3 = _di.write_case_prototype("场景A再次登记文本", uid_seed=_key)
        _r3 = _di.record_case_outcome(_u1, ok=True)
        c3 = check("case原型·重复登记不吞战绩且达阈值", _u3 == _u1 and _r3.get("promotable") is True and _r3.get("consecutive_success") == 3)
        _r4 = _di.record_case_outcome(_u1, ok=False)
        c4 = check("case原型·失败清零", _r4.get("consecutive_success") == 0 and _r4.get("total_fail") == 1)
        return c1 and c2 and c3 and c4
    finally:
        _di._MEMORY_ADAPTER = _old_adapt

def test_l1_flip_rw_balance():
    """L1 沙漏翻转·势差驱动（沙漏§2.2/§2.4/§5.3 · P3/D1 契约 2026-09-11）：
    IO 次数退为辅助证据 + 势差连续角度 + no-op 抑制 + 原子状态切换 + 审计 + 冷却"""
    import tempfile
    import shalou.flip as _F
    _tmp = tempfile.mkdtemp(prefix="flip_test_")
    _F.heartbeat(100, _tmp)
    _F.MIN_FLIP_INTERVAL_ROUNDS = 0
    _F.RW_FLIP_RATIO = 2.0
    for _ in range(8):
        _F.record_io("write", _tmp)
    # [P3/D1] IO 次数不再独自触发（写>读×2 恒真已成历史）
    _ev0 = _F.evaluate(_tmp)
    c1 = check("L1翻转·IO不再独自触发(D1)", _ev0.get("triggered") is False)
    # 势差驱动 -> 连续角度（下腔沉积率高 -> θ 偏激活 >90°）
    _st = {"raw_chat": 1500, "codex": 200, "rule": 289, "pattern": 50, "abstract": 18}
    _us = {"raw_chat": ["u%d" % i for i in range(1500)],
           "codex": ["c%d" % i for i in range(200)],
           "rule": ["r%d" % i for i in range(289)],
           "pattern": ["p%d" % i for i in range(20)]}
    _sed = {"rule": 225, "pattern": 43, "abstract": 11}
    _F.reset_baseline(_tmp, space_stats=_st, uid_sets=_us)
    _ev = _F.evaluate(_tmp, space_stats=_st, uid_sets=_us, sediment=_sed)
    c1b = check("L1翻转·势差触发+连续角", _ev.get("triggered") is True
                and _ev.get("flip_type") == "potential" and _ev.get("target_angle") is not None
                and _ev["potential"]["suggested_angle"] > 90.0)
    _ex = _F.execute_flip(_ev["flip_type"], storage_dir=_tmp,
                          target_angle=_ev["target_angle"], source="test")
    c2 = check("L1翻转·任意角度生效", _ex.get("ok") is True and _ex.get("to_angle") == _ev["target_angle"])
    _h = _F.health(_tmp)
    c3 = check("L1翻转·状态生效+计数", abs(_h.get("angle") - _ev["target_angle"]) < 0.01
               and _h.get("flip_count") == 1)
    c4 = check("L1翻转·审计日志落盘", os.path.exists(_F.event_path(_tmp)))
    # [P3/D3] no-op 抑制：同角度重翻被拦，且不写审计
    _n0 = sum(1 for _ in open(_F.event_path(_tmp), encoding="utf-8"))
    _exn = _F.execute_flip("potential", storage_dir=_tmp,
                           target_angle=_ev["target_angle"], source="test")
    _n1 = sum(1 for _ in open(_F.event_path(_tmp), encoding="utf-8"))
    c5 = check("L1翻转·no-op抑制(D3)", _exn.get("ok") is False and _exn.get("noop") is True and _n1 == _n0)
    # 冷却（3 轮）阻止连续翻转
    _F.MIN_FLIP_INTERVAL_ROUNDS = 3
    _F.heartbeat(103, _tmp)
    _ex1b = _F.execute_flip("natural", storage_dir=_tmp, source="test")
    _ex2 = _F.execute_flip("reverse", storage_dir=_tmp, source="test")
    c6 = check("L1翻转·冷却阻止频繁翻转", _ex1b.get("ok") is True and _ex2.get("ok") is False)
    # [W1-A 2026-10-04 全去时间化] 轮次冷却：轮次在场时不再读 ts 投影
    _F.heartbeat(100, _tmp)
    _pth = _F.state_path(_tmp)
    _sx = json.load(open(_pth, encoding="utf-8"))
    _sx["last_flip_round"] = 100
    json.dump(_sx, open(_pth, "w", encoding="utf-8"), ensure_ascii=False)
    _exr1 = _F.execute_flip("natural", storage_dir=_tmp, source="test")
    c6b = check("L1翻转·轮次冷却生效(W1-A)", _exr1.get("ok") is False
                and _exr1.get("error") == "冷却中" and _exr1.get("cooldown_until_round") == 103)
    _sx["last_flip_round"] = 97
    json.dump(_sx, open(_pth, "w", encoding="utf-8"), ensure_ascii=False)
    _exr2 = _F.execute_flip("reverse", storage_dir=_tmp, source="test")
    c6c = check("L1翻转·轮次下限达成后可翻(W1-A)", _exr2.get("ok") is True and _exr2.get("to_angle") == 0.0)
    return c1 and c1b and c2 and c3 and c4 and c5 and c6 and c6b and c6c


def test_l1_angle_parking():
    """L1 沙漏·360度任意角度停驻（沙漏§2.4/§5.1）：90=侧放待机 / 任意角度 / 状态健康"""
    import tempfile
    import shalou.flip as _F
    _tmp = tempfile.mkdtemp(prefix="flip_park_")
    _s90 = _F.set_angle(90.0, _tmp, source="test", reason="停驻测试")
    _h90 = _F.health(_tmp)
    c1 = check("L1停驻·90度侧放", _s90.get("ok") is True and _h90.get("mode") == "side")
    _s45 = _F.set_angle(45.0, _tmp, source="test", reason="任意角度")
    _h45 = _F.health(_tmp)
    c2 = check("L1停驻·任意角度混合", _s45.get("ok") is True and _h45.get("mode") == "arbitrary" and "任意角度" in (_h45.get("direction") or {}).get("label", ""))
    _s0 = _F.set_angle(0.0, _tmp, source="test", reason="正放恢复")
    _h0 = _F.health(_tmp)
    c3 = check("L1停驻·0度正放恢复", _s0.get("ok") is True and _h0.get("mode") == "upright")
    c4 = check("L1停驻·健康含流动监控",
               "flip_recent_events" in _h0 and "flow_rate_recent_window" in _h0)
    return c1 and c2 and c3 and c4


def test_l1_user_flip_text():
    """L1 沙漏·主动翻转（显式命令通道 W2 2026-10-04 / 原 test_l1_user_flip_text）。

    口径：仅当文本以 翻转：/停驻：（含 沙漏 前缀）开头，且方向显式，才落盘动作；
    疑问句与纯子串不再触发（两次真实误翻转的复现用例）；无方向返回 options，不兜底 180°。
    """
    import tempfile
    import evo.holder as _h
    _tmp = tempfile.mkdtemp(prefix="flip_uf_")
    _sdir = os.path.join(_tmp, "shalou")
    os.makedirs(_sdir, exist_ok=True)
    from shalou import flip as _sf
    _sf.heartbeat(100, _sdir)
    _orig = _h._memory_db_path
    _h._memory_db_path = lambda: os.path.join(_sdir, "memory.db")
    try:
        # ① 前缀外一律不动作 —— 含 2026-09-13 / 2026-10-04 两条真实事故原文
        _n1 = _h.user_flip("告知两条计划任务，执行了什么工作？…如进行，翻转等工作?")
        _n2 = _h.user_flip("沙漏一直定义为:动态，360空间任意停驻，翻转对吗？")
        _n3 = _h.user_flip("如何实现翻转")
        _n4 = _h.user_flip("日常任务继续推进")
        c1 = check("L1用户·疑问句不触发(事故复现)", _n1.get("ok") is False and _n2.get("ok") is False)
        c2 = check("L1用户·子串/无关不触发", _n3.get("ok") is False and _n4.get("ok") is False)
        # ② 前缀命中 + 方向显式 → 执行
        _r1 = _h.user_flip("停驻：侧放", reason="test 停驻")
        c3 = check("L1用户·停驻侧放", _r1.get("ok") is True and _r1.get("action") == "side_park")
        _r2 = _h.user_flip("翻转：正放", reason="test 正放")
        c4 = check("L1用户·正放恢复", _r2.get("ok") is True and _r2.get("action") == "upright_resume")
        _r3 = _h.user_flip("沙漏翻转：自然翻转", reason="test 翻转")
        c5 = check("L1用户·自然翻转", _r3.get("ok") is True and "flip" in _r3.get("action", ""))
        # ③ 前缀命中但无方向 → 不执行 + options（不兜底 180°）
        _r4 = _h.user_flip("翻转：", reason="test 无方向")
        c6 = check("L1用户·无方向不兜底(返回options)", _r4.get("ok") is False and bool(_r4.get("options")))
        return c1 and c2 and c3 and c4 and c5 and c6
    finally:
        _h._memory_db_path = _orig

def test_constancy_age_fallback():
    """恒常门年龄口径（2026-09-13 修复后回归锁）。

    病根：cleanup_expired() 只读 updated_at，解析失败就 age=0
    ⇒ 实测 205 条任务无 updated_at 被**永久豁免**清理；
    "清理"机制接了线却从不生效。
    现三级回退：updated_at → created_at → task_id 内嵌日期。
    """
    import datetime as _dt
    import evo.constancy as _c
    now = _dt.datetime(2026, 9, 13, 12, 0, 0)
    TR = _c.TaskRegistry.task_age_days
    # 1) updated_at 可用
    a1 = TR("task_x", {"updated_at": "2026-09-10T00:00:00"}, now)
    c1 = check("年龄·updated_at 优先", a1 == 3, str(a1))
    # 2) updated_at 缺失 → created_at 回退（原实现在此返回 0）
    a2 = TR("task_x", {"created_at": "2026-08-13T00:00:00"}, now)
    c2 = check("年龄·回退 created_at", a2 == 31, str(a2))
    # 3) 两者都无 → task_id 内嵌日期（原实现在此返回 0 ⇒ 永久豁免）
    a3 = TR("task_20260813_101612_9e91a8", {}, now)
    c3 = check("年龄·回退 task_id 日期", a3 == 31, str(a3))
    # 4) 字段坏值（不是 ISO）也能走回退
    a4 = TR("task_20260813_101612_9e91a8", {"updated_at": "not-a-date"}, now)
    c4 = check("年龄·坏值不致永久豁免", a4 == 31, str(a4))
    # 5) 真无法定年（无时间戳且 id 不含日期）→ 保守保留
    a5 = TR("weird_id", {}, now)
    c5 = check("年龄·无法定年则保守保留", a5 == 0, str(a5))
    return c1 and c2 and c3 and c4 and c5


def test_constancy_goal_gate():
    """恒常门·任务资格闸门（2026-09-13 受权·口径 A）回归锁。

    病根：写侧每轮无条件 begin ⇒ 一条用户消息 = 一条任务（台账 933 条，
    真正恢复过仅 2 条）。本锁保证：单轮问答 / 环境注入不建任务，多轮目标语义才建。
    """
    from evo.main import constancy_goal_gate as G
    # 1) 单轮问答 / 短指令 / 环境注入 / 附件块 → 不立项
    _no = ["现在感觉，迭进 沙漏 一片混乱，感觉无从着手处理?",
           "恒常门每轮自动建任务是有问题的对吗",
           "全搞定他们", "先修", "以上内容你的建议是什么？",
           "冒烟检查", "去看TQ 交易函数",
           "去处理 codex://threads/01a09884-797f-7a81",
           "<in-app-browser-context source=\"ambient-ui-state\">",
           "# Files mentioned by the user:\n\n## 某文档:",
           "# Overview\n\nGenerate 0 to 3 hyperpersonalized sugg"]
    c1 = check("闸门·单轮问答不立项", not any(G(_x)["qualified"] for _x in _no),
               "误建=%s" % [_x[:20] for _x in _no if G(_x)["qualified"]])
    # 2) 多轮目标语义 → 立项（reason 即判据，供审计）
    _yes = [("第一步 改闸门\n第二步 补回归锁", "steps>=2"),
            ("1修闸门\n2补测试", "steps>=2"),
            ("1 改闸门，然后补回归锁", "step+seq"),
            ("按 A 方案加闸门，完成后出交付件", "strong"),
            ("继续 goal_20261231_15to50", "continue"),
            ("A股资金增值目标: 2026-12-31 前 15万→50万", "goal+date")]
    c2 = True
    for _t, _r in _yes:
        _g = G(_t)
        if not check("闸门·立项(%s)" % _r,
                     _g["qualified"] and _g["reason"] == _r, "got=%s" % _g):
            c2 = False
    # 3) 边界：过短 / 空 → 不立项
    c3 = check("闸门·过短不立项", G("A")["qualified"] is False and
               G("")["qualified"] is False)
    return c1 and c2 and c3


def test_constancy_session_close():
    """恒常门·会话绑定与收口（2026-09-13 闸门配套）回归锁。

    病根：写侧每轮新建 + 下一轮 suspend 上一条 ⇒ 台账只进不出。
    本锁保证：① 同会话续接同一任务（不逐轮新建）
              ② 并行会话不得自动放弃彼此仍在进行的任务
              ③ 会话表独立落盘，终态任务不被续接
    """
    import tempfile, os as _os
    import evo.constancy as _c
    _orig = _c._TASKS_PATH
    _dir = tempfile.mkdtemp(prefix="diegin_sess_")
    try:
        _c._TASKS_PATH = _os.path.join(_dir, "constancy_tasks.json")
        reg = _c.TaskRegistry()
        a = reg.begin("会话A任务", completion_criteria="c",
                      context={"session_id": "sess-A"})
        reg.bind_session("sess-A", a["task_id"])
        c1 = check("会话·新任务落库为 paused",
                   bool(a.get("ok")) and
                   reg.snapshot(a["task_id"]).get("status") == "paused")
        c2 = check("会话·同会话返回在办任务",
                   reg.session_sync("sess-A") == a["task_id"])
        c3 = check("会话·无任务会话返回空", reg.session_sync("sess-B") == "")
        c4 = check("会话·并行会话不放弃上一会话任务",
                   reg.snapshot(a["task_id"]).get("status") == "paused")
        c5 = check("会话·延后记录明确为 other_session_active",
                   any(x.get("task_id") == a["task_id"] and
                       x.get("reason") == "other_session_active"
                       for x in (reg._load_sessions().get("session_close_deferred") or [])))
        b = reg.begin("会话B任务", context={"session_id": "sess-B"})
        reg.bind_session("sess-B", b["task_id"])
        c6 = check("会话·本会话任务不受切换影响",
                   reg.snapshot(b["task_id"]).get("status") == "paused")
        c7 = check("会话·第二轮续接同一任务",
                   reg.session_sync("sess-B") == b["task_id"])
        c8 = check("会话·会话表独立落盘", _os.path.exists(reg._sessions_path()))
        reg.complete(b["task_id"])
        c9 = check("会话·终态任务不再被续接", reg.session_sync("sess-B") == "")
        return all([c1, c2, c3, c4, c5, c6, c7, c8, c9])
    finally:
        _c._TASKS_PATH = _orig
        try:
            import shutil as _sh
            _sh.rmtree(_dir, ignore_errors=True)
        except Exception:
            pass


def test_constancy_cold_not_recoverable():
    """恒常门·冷存储不再作为「未完成待办」（2026-09-13 修复）回归锁。

    病根：archive_old_snapshots 把超出 30 条活跃窗口的任务压缩入冷库后，status 仍为
    paused/blocked ⇒ find_recoverable 仍把它当待办返回，而入口只显示前 3 条
    ⇒ 清完 3 条又冒 3 条（实测池 44 条 / 窗口 3 条），观感为「越用越多」。
    本锁保证：① 未冷存的 paused 任务照常可恢复
              ② 已冷存（归档）的任务不再出现在待办池
              ③ 归档任务仍可按意图检索（归档 ≠ 丢失）
    """
    import tempfile, os as _os
    import evo.constancy as _c
    _orig = _c._TASKS_PATH
    _dir = tempfile.mkdtemp(prefix="diegin_cold_")
    try:
        _c._TASKS_PATH = _os.path.join(_dir, "constancy_tasks.json")
        reg = _c.TaskRegistry()
        a = reg.begin("冷存回归锁任务", context={})
        c1 = check("冷存·未归档任务照常可恢复",
                   any(t.get("task_id") == a["task_id"] for t in reg.find_recoverable()))
        reg._tasks[a["task_id"]]["cold_stored"] = True
        reg._save()
        c2 = check("冷存·归档任务不再进入待办池",
                   not any(t.get("task_id") == a["task_id"] for t in reg.find_recoverable()))
        c3 = check("冷存·归档任务仍可按意图检索",
                   any(t.get("task_id") == a["task_id"]
                       for t in reg.find_by_intent("冷存回归锁任务", top_k=5,
                                                   shalou_fallback=False)))
        return all([c1, c2, c3])
    finally:
        _c._TASKS_PATH = _orig
        try:
            import shutil as _sh
            _sh.rmtree(_dir, ignore_errors=True)
        except Exception:
            pass

def test_action_memory_channel():
    """行动时刻记忆（2026-09-12 第1项）：tool_pre 必须把命中规则的 action 正文带进 inject 通道

    回归锁·病根：此前 tool_pre 只暴露规则 id 与命中条数（实测单轮可见 150 字符 / 8080 字符正文）
    ⇒ AI 在动手那一刻看不到「该怎么做」，于是「记不住正确方法」。此锁保证管道不再断线。
    """
    import json as _json
    import contract as _ct
    # 1) 纯函数：正文可见 + 去重键；无命中不注入
    _t, _k = _ct.action_memory({
        "matched_actions": [{"id": "rule_a", "action": "先做A；再做B"}],
        "winning_rule_id": "rule_a", "winning_action": "先做A；再做B",
    })
    c1 = check("行动记忆·规则正文可见", "rule_a" in _t and "先做A；再做B" in _t and len(_k) == 12, _t.splitlines()[0][:40] if _t else "")
    c2 = check("行动记忆·无命中不注入", _ct.action_memory({"matched_interceptions": 0}) == ("", ""))
    # 2) 契约通道透出（打桩引擎，只锁管道）
    _orig = _ct._run
    class _P:
        def __init__(self, out):
            self.stdout = out
            self.returncode = 0
    _env = _ct.parse_envelope(_json.dumps({"event": "tool_pre", "tool": {"name": "shell", "input": {"command": "Get-ChildItem"}}}))
    try:
        _hit = _json.dumps({"decision": "allow", "reason": "ok", "matched_interceptions": 1,
                            "winning_rule_id": "rule_x",
                            "matched_actions": [{"id": "rule_x", "action": "命中即照做：先查权威真源"}]},
                           ensure_ascii=False)
        _ct._run = lambda *a, **k: _P(_hit)
        _r1 = _ct.dispatch(_env)
        c3 = check("行动记忆·inject 透出", bool(_r1.get("inject")) and "先查权威真源" in _r1["inject"])
        c4 = check("行动记忆·inject_key 透出", len(str(_r1.get("inject_key") or "")) == 12, str(_r1.get("inject_key")))
        _ct._run = lambda *a, **k: _P(_json.dumps({"decision": "allow", "matched_interceptions": 0}))
        _r2 = _ct.dispatch(_env)
        c5 = check("行动记忆·无命中 inject 为空", _r2.get("inject") in (None, ""), repr(_r2.get("inject")))
    finally:
        _ct._run = _orig
    # 3) 引擎出口：pre_check 必须带 matched_actions / winning_action（下游接线前提）
    import call_diegin as _cd
    _e = _cd.pre_check({"task_type": "pre_tool", "tool_name": "shell",
                        "command": "Get-ChildItem -LiteralPath .", "text": "Get-ChildItem -LiteralPath ."})
    c6 = check("行动记忆·引擎出口带键",
               isinstance(_e.get("matched_actions"), list) and isinstance(_e.get("winning_action"), str))
    return c1 and c2 and c3 and c4 and c5 and c6


def test_shell_lex_mention_vs_call():
    """[ACC-OPS-019] 「提及」≠「调用」：规则子串匹配的误报根治回归锁。
    正反双向：真调用必须命中；注释/here-string 正文/引号内/搜索命令名必须不命中。"""
    from shell_lex import invocations_of
    _hs = "$b = @'\n# forbid this cmdlet here\n'@\n[System.IO.File]::WriteAllText($p, $b, $enc)"
    cases = [
        ("直接调用", "Set-Content -LiteralPath a.json -Value b", True),
        ("管道调用", "Get-Content a.txt | Set-Content b.txt -Encoding UTF8", True),
        ("宿主载荷调用", 'powershell -NoProfile -Command "Set-Content a b"', True),
        ("注释提及", "# forbid this cmdlet\nGet-ChildItem", False),
        ("here-string 正文提及", _hs, False),
        ("双引号内提及", 'Write-Output "avoid the writer cmdlet"', False),
        ("搜索命令名", "rg -n 'Set-Content' engine/", False),
    ]
    ok = True
    for name, cmd, want in cases:
        got = "set-content" in invocations_of(cmd)
        ok = check(f"shell_lex·{name}", got == want, f"want={want} got={got}") and ok
    return ok

def test_trigger_syntax_gate():
    """[ACC-OPS-021] 语法闸门：安全求值器解析不了的 trigger = 恒 False 的静默死规则，写入门必须 P0 拒绝。
    实测：一条 learned 规则的 trigger 被 `$py=...` 片段污染，自 08-31 起从未命中且无告警。"""
    from evo.rule_engine import RuleEngine
    eng = RuleEngine()
    bad = [
        "op_contains($py='" + "c:" + chr(92) + "users" + chr(92) + "x" + chr(92) + "python.exe)",
        "'a' in cmd_code and not ('b' in command",
        "'engine" + chr(92) + "evo" + chr(92) + "rules" + chr(92) + "' in cmd_code",
    ]
    good = [
        "'hooks.json' in cmd_code and 'set-content' in cmdlets_invoked",
        "silent_cmd",
        "blocked_error_type == 'command_failure'",
        "'engine" + chr(92)*2 + "evo" + chr(92)*2 + "rules" + chr(92)*2 + "' in cmd_code",
    ]
    ok = True
    for _t in bad:
        _p0 = [i for i in eng.validate_trigger_live(_t) if i.startswith("[P0]")]
        ok = check("语法门·坏 trigger 被拒", bool(_p0), _t[:34]) and ok
    for _t in good:
        _p0 = [i for i in eng.validate_trigger_live(_t) if i.startswith("[P0]")]
        ok = check("语法门·好 trigger 无误伤", not _p0, _t[:34]) and ok
    return ok


def test_engine_stdout_json_only():
    """[ACC-OPS-021] 承载层输出通道单向锁：钩子以 `2>&1` 合并抓取引擎输出，
    故 stdout **只许单个 JSON**；混入任何文本 ⇒ contract `json.loads` 失败 ⇒ fail-open 放行
    ⇒ 那一刻所有 block 规则整体失效（实测：tracker 计数合并日志曾打到 stdout）。"""
    import subprocess
    home = _CODEX_HOME
    eng = os.path.join(home, "diegin", "engine", "call_diegin.py")
    if not os.path.exists(eng):
        return check("stdout 纯净性·运行版引擎存在", False, eng)
    ctx = {"task_type": "pre_tool", "tool_name": "Bash",
           "command": "Set-Content -LiteralPath 'E:\\x\\a.json' -Value '{}'",
           "text": "Set-Content -LiteralPath a.json -Value {}",
           "cmd_code": "Set-Content -LiteralPath a.json -Value {}",
           "cmdlets_invoked": ["set-content"],
           "hook_event_name": "PreToolUse", "blocked_error_type": "", "marker_missing": False}
    pr = subprocess.run([sys.executable, eng, "check"], input=json.dumps(ctx),
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    out = (pr.stdout or "").strip()
    try:
        json.loads(out)
        parsed = True
    except Exception:
        parsed = False
    return check("stdout 纯净性·check stdout 可解析为 JSON", parsed, "head=%r" % out[:90])


def test_rule_eval_no_silent_degradation():

    """[ACC-OPS-022 2026-09-15] 判定面求值器回归锁：AST 路径必须活着，宽面规则不得对任意命令恒命中。

    实测事故：_safe_evaluate 内 `_re` 未定义（单点化 _normalize_trigger_expr 时误删局部 import）

    => 每次求值抛 NameError => AST 路径全死，全库规则退化到正则回退（pair[0] 取首字符 + and 降级为 or）

    => 108 条规则里有 16 条对**任意命令**恒命中（连 `echo ok` 都中），误报灌满守三 strike 并诱发三锁自锁。"""

    from evo.rule_engine import RuleEngine

    from shell_lex import split_code_and_invocations

    eng = RuleEngine()

    def _ctx(cmd):

        code, inv = split_code_and_invocations(cmd)

        return {"task_type": "pre_tool", "tool_name": "Bash", "command": cmd, "text": cmd,

                "cmd_code": code, "cmdlets_invoked": inv, "hook_event_name": "PreToolUse",

                "blocked_error_type": "", "marker_missing": False}

    ok = True

    plain = _ctx("[DGEN] echo ok")

    try:

        eng._safe_evaluate("'echo' in cmd_code", plain)

        ok = check("求值器·AST 路径不抛异常", True) and ok

    except Exception as _e:

        ok = check("求值器·AST 路径不抛异常", False, repr(_e)[:70]) and ok

    for _e in ("'stdin' in context and 'json' in context",

               "'守护' in context or 'daemon' in context"):

        ok = check("求值器·宽面不恒真", eng._match_condition(_e, plain) is False, _e[:36]) and ok

    ok = check("求值器·and 不得降级为 or",

               eng._match_condition("'stdin' in context and 'json' in context",

                                    _ctx("python -c 'import sys; sys.stdin.read()'")) is False) and ok

    ok = check("求值器·cmd_code 真命中",

               eng._match_condition("'interception_rules.json' in cmd_code",

                                    _ctx("Get-Content engine/evo/rules/interception_rules.json")) is True) and ok

    ok = check("求值器·cmdlets_invoked 真命中",

               eng._match_condition("'get-content' in cmdlets_invoked",

                                    _ctx("Get-Content a.txt")) is True) and ok

    ok = check("求值器·注释提及不算调用",

               eng._match_condition("'set-content' in cmdlets_invoked",

                                    _ctx("# Set-Content a.txt")) is False) and ok

    return ok




def test_arbiter_advisory_never_blocks():

    """[ACC-OPS-022 2026-09-15] 建议型规则不得产出阻断：命中不等于该阻断。

    实测漏洞：suggest 类规则参与 P4 裁决，置信度持平时胜出即 BLOCK。"""

    from arbiter import ConflictArbiter, ResolutionType

    from rule_engine import RuleEngine, InterceptionRule, SuccessPattern

    _arb = ConflictArbiter(RuleEngine())

    _pat = SuccessPattern(id="test_pat_advisory", pattern_name="test",

                          trigger_scenario="test", decision_logic="x", confidence=4.5,

                          source="war_game", lifecycle_status="active")

    def _r(_id, _act, _sev):

        return InterceptionRule(id=_id, trigger_condition="true", action=_act, severity=_sev,

                                tags=[], logic_score=0, outcome_score=0, confidence=4.5,

                                source="test", lifecycle_status="active")

    ok = True

    for _id, _act in (("t_adv_suggest", "suggest; 去 BOM 再 decode"),

                      ("t_adv_zh", "建议; 先登记意图"),

                      ("t_adv_audit", "audit_only; 仅记录")):

        _res = _arb.resolve([_r(_id, _act, "high")], [_pat])

        ok = check("建议型规则不阻断·" + _id,

                   _res.decision != ResolutionType.BLOCK, str(_res.decision)) and ok

    _res2 = _arb.resolve([_r("t_real_block", "block; 危险操作", "critical")], [_pat])

    ok = check("阻断型规则仍可阻断",

               _res2.decision == ResolutionType.BLOCK, str(_res2.decision)) and ok

    return ok



def test_silent_fallback_exempt_not_counted():
    """[ACC-OPS-033 2026-09-20] 「有意豁免」不得被计成 silent_* 沉默失败。

    病根：check_cmd 的豁免分支（截断告示 / 探测类命令）已 return None，而 detect_and_record
    把「result is None」当成「未匹配任何规则」⇒ 判为非错误的调用反被记成沉默失败
    （实测 exit=1+截断、exit=1+探测命令 各 +1）。本用例同时钉住可达性边界。"""
    from evo.error_detector import ErrorDetector

    det = ErrorDetector.__new__(ErrorDetector)
    det._tracker = None
    det._log = []
    det._exempt_reason = ""
    silent = []
    det._silent_fallback = lambda op, ctx: silent.append(op)
    det._trigger = lambda detection: None

    def fire(**ctx):
        silent.clear()
        base = {"op": "cmd", "cmd": "Get-Content notes.txt", "out": "", "err": "", "dur": 0}
        base.update(ctx)
        det.detect_and_record(base)
        return len(silent)

    c1 = check("豁免·exit=1+截断告示 不计沉默失败",
               fire(exit=1, err="Warning: truncated output (original token count: 9)") == 0)
    c2 = check("豁免·exit=1+探测类命令 不计沉默失败",
               fire(exit=1, cmd="Test-NetConnection 127.0.0.1 -Port 9", err="failed") == 0)
    c3 = check("真实失败 exit=1 由规则判定(不落沉默失败)",
               fire(exit=1, err="boom") == 0)
    c4 = check("可达性·exit=0+错误文本 仍计入(唯一残余入口，钩子已不再发送)",
               fire(exit=0, err="some error text") == 1)
    return c1 and c2 and c3 and c4


def test_exit_unknown_not_judged_as_failure():
    """[ACC-OPS-038 2026-09-20 立 · ACC-OPS-045 2026-09-24 收口] 退出码未知 ⇒ 一律不判为失败。

    病根（立此测试时）：check_cmd 首句 `if exit_code != 0`，而 `None != 0` 为真 ⇒ 「未知」被当成
    「失败」，再因无 FAIL_CMD 关键词命中而落进兜底 command_failure ⇒ 一条**执行成功**的命令被判
    失败，并触发一二不过三锁死全部通道。ACC-OPS-038 当年留了一条「未知 + 错误记录形态 ⇒ 仍判失败」
    的分支（怕过度放宽）。

    收口（本轮 ACC-OPS-045）：该分支**实测精度 0/3 —— 三次全是假失败**，且它是唯一能把
    command_failure 推到第 3 次的入口 ⇒ 一触发即全局锁死（2026-09-24 19:47~19:48 实测：
    `echo` / `list_mcp_resources` 全被拦，审计日志自己标了 `(阻断机制bug!)`）。
    判据本身的病：`_has_error_record_form` 判的是**输出内容**特征，而输出内容可以是**被读到的
    数据** ⇒ 任何"读一份含报错文本的日志/源码/报告"都会落网（同一漏洞从 ACC-OPS-025 治过的
    "关键词命中"换成了"形态命中"）。
    ⇒ 未知 = 证据不足 = 不判失败（`_exit_is_known` 契约本就写"未知不得参与判定"）；证据不吞
    （engine 打 [UNCERTAIN-EVIDENCE] 留原文供人/守三复核），但不计 strike、不进沉默失败统计。
    防过度放宽：**已知 exit != 0 的真失败路径一行未动**，c3b / c6 / c9 就是盯它的负例锚。"""
    from evo.error_detector import ErrorDetector

    det = ErrorDetector.__new__(ErrorDetector)
    det._tracker = None
    det._log = []
    det._exempt_reason = ""
    recorded = []
    silent = []
    det._trigger = lambda detection: recorded.append(detection)
    det._silent_fallback = lambda op, ctx: silent.append(op)

    def run(**ctx):
        recorded.clear()
        silent.clear()
        base = {"op": "cmd", "cmd": "Get-Content notes.txt", "out": "", "err": "", "dur": 0}
        base.update(ctx)
        det.detect_and_record(base)
        return list(recorded)

    # 两次真实事故的**原文**（2026-09-24 19:47:12 / 19:48:58 审计日志逐字摘录）
    _win_event_empty = ("A1_DELIVER_PRE\r\n--- A: 直接调 ---\r\n"
                        "Get-WinEvent : No events were found that match the specified selection criteria.\r\n"
                        "At line:1 char:1\r\n+ Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-TaskSch")
    _read_err_text = ("# 缺轮审计 2026-09-24\r\n\r\n"
                      "> **真值不可用, 本次无法判定**: 任务定义不可读: o.json'' in expression or statement.\r\n\r\n"
                      "At line:3 char:61\r\n")
    _win_cmd = "Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-TaskScheduler/Operational'}"

    c1 = check("未知退出码 + 无错误记录形态 ⇒ 不判失败", run(exit=None) == [])
    c2 = check("未知退出码 + 无错误记录形态 ⇒ 不计沉默失败", silent == [])
    c3 = check("未知退出码 + 错误记录形态 ⇒ 不判失败(本轮收口, 原为「仍判失败」)",
               run(exit=None, err="+ CategoryInfo : ObjectNotFound") == [])
    c3b = check("负例对照: 同形态 + exit=1 ⇒ 仍判失败(防过度放宽变成空壳)",
                len(run(exit=1, err="+ CategoryInfo : ObjectNotFound")) == 1)
    c4 = check("未知退出码 + 空串退出码 ⇒ 同样不判失败", run(exit="") == [])
    c5 = check("已知 exit=0 ⇒ 不判失败", run(exit=0, err="some error text") == [])
    c6 = check("已知 exit=1 ⇒ 判失败", len(run(exit=1, err="boom")) == 1)
    c7 = check("事故① 查无事件(Get-WinEvent 空结果) + 退出码未知 ⇒ 不判失败",
               run(exit=None, cmd=_win_cmd, err=_win_event_empty) == [])
    c8 = check("事故② 读到含 At line: 的文件正文 + 退出码未知 ⇒ 不判失败",
               run(exit=None, cmd="Get-Content 缺轮审计_2026-09-24.md", out=_read_err_text) == [])
    c9 = check("负例对照: 事故① 原文 + exit=1 ⇒ 仍判失败(证明 c7 不是恒真)",
               len(run(exit=1, cmd=_win_cmd, err=_win_event_empty)) == 1)
    return c1 and c2 and c3 and c3b and c4 and c5 and c6 and c7 and c8 and c9


def test_shousan_rule_no_duplicate():
    """[ACC-OPS-032 2026-09-20] 守三反重复再生：同一 trigger 的自动规则只留一条。

    病根：rule_id 拼时间戳 ⇒ 每次调用都是唯一 id，而 add_interception 只按 id 去重，
    于是同一条 trigger 无限堆积（实测 tool_error_Bash 堆到 10 条、全库 19 条重复）。
    本测试用「只追加 + 按 id 查找」的容器替身复刻该写入语义（不落盘、不碰真规则库）。"""
    # evo/tracker.py 用原子包名 `from rule_engine import`，需 engine/evo 在路径上
    # （与 tests/evo/conftest.py 同一套路径修补）；仅在本测试内部生效，不改全局导入语义。
    _evo_dir = os.path.join(os.path.dirname(__file__), "evo")
    if _evo_dir not in sys.path:
        sys.path.insert(0, _evo_dir)
    from evo.tracker import BehaviorTracker

    class _FakeRE:
        def __init__(self):
            self.rules = []
            self._phase_lock_gongqi = False

        def get_interceptions(self, active_only=True):
            return list(self.rules)

        def get_interception_by_id(self, rid):
            for r in self.rules:
                if r.id == rid:
                    return r
            return None

        def get_pattern_by_id(self, pid):
            return None
        def add_pattern(self, pattern, auto_save=False): return getattr(pattern, "id", "")

        def add_interception(self, rule, auto_save=False):
            self.rules.append(rule)
            return rule.id

        def update_interception(self, rid, **kw):
            for r in self.rules:
                if r.id == rid:
                    for k, v in kw.items():
                        setattr(r, k, v)
                    return True
            return False

    re_fake = _FakeRE()
    tr = BehaviorTracker(re_fake)
    # 隔离：不读真实计数旁路文件（保证用例自包含、不受现场状态影响）
    tr._load_counter_sidecar = lambda: {}
    # [ACC-OPS-046 2026-09-24] 自足性补口：缓急律的宕机时段(23:00-06:00)会让 notify_shousan
    #   直接短路返回 {"boosted":0,...}（**该校验和无 rule_id 键**），使用例在夜间必红、白天必绿。
    #   实测 2026-09-24 23:2x：165 PASS/1 FAIL + KeyError: 'rule_id' 中止，
    #   而同日 22:36 记录的成绩是 183/183 —— 测试结论随钟表翻转，不能作发布判据。
    #   修法：与 test_pacemaker 同一口径，注入时间无关的宕机判据。
    from evo.main import get_pacemaker
    _pm = get_pacemaker()
    _orig_downtime = _pm._check_downtime
    _pm._check_downtime = lambda: False
    cause = {"verdict": "internal", "kw": None, "reason": "test"}

    r1 = tr.notify_shousan("command_failure", "detail-1", cause)
    r2 = tr.notify_shousan("command_failure", "detail-2", cause)
    r3 = tr.notify_shousan("command_failure", "detail-3", cause)

    trig = 'blocked_error_type == "command_failure"'
    same = [r for r in re_fake.rules if r.trigger_condition == trig]
    c1 = check("守三去重·三次同因只留一条规则", len(same) == 1, "实际 %d 条" % len(same))
    c2 = check("守三去重·复用同一条(rule_id 稳定)", r1["rule_id"] == r2["rule_id"] == r3["rule_id"])
    c3 = check("守三去重·复用事件有留痕(deduped)", r2.get("deduped") and r3.get("deduped"))

    r4 = tr.notify_shousan("image_url", "detail-4", cause)
    c4 = check("守三去重·不同 trigger 仍各自新增",
               len(re_fake.rules) == 2 and r4["rule_id"] != r1["rule_id"])

    r5 = tr.notify_shousan("tool_error_Bash", "detail-5", {"verdict": "external"})
    same5 = [r for r in re_fake.rules if r.trigger_condition == 'blocked_error_type == "tool_error_Bash"']
    c5 = check("守三去重·新 trigger 正常新增(medium)", len(same5) == 1 and same5[0].severity == "medium")

    _one = same[0]
    tr.notify_shousan("command_failure", "detail-6", {"verdict": "internal"})
    c6 = check("守三去重·同因不降级(severity 仍 high)", _one.severity == "high")
    _pm._check_downtime = _orig_downtime
    return c1 and c2 and c3 and c4 and c5 and c6


def test_gongqi_structural_reject_no_escalation():
    """[2026-10-11 · 攻七判定单元口径] 结构性否决不得升格为硬提醒。

    病根：三重锚定第 2 重「用户未明确表示不满意」是唯一的外部真值重；工具级事件下
    用户反馈不可观测 ⇒ 该重恒不可得，三重锚定在工具级不成立 ⇒ 其否决属设计内预期。
    旧实现按缺省阈值每轮升格 `gongqi_hard_notice.json`（实测同签名累计 68 次），
    等于一条没有修复路径的告警长期占据对话（对齐 ACC-OPS-050 先例）。

    本用例：① 正例—结构性否决：计数继续累计、不升级、不落 pending 通知；
             ② 负例—非结构性否决（用户确已表示不满）：仍按阈值升级（防线不被削弱）。
    """
    import tempfile, shutil
    _eng = os.path.dirname(os.path.abspath(__file__))
    if _eng not in sys.path:
        sys.path.insert(0, _eng)
    import call_diegin as _cd
    _tmp = tempfile.mkdtemp(prefix="dgen_gq_struct_")
    _orig_path = _cd._dgen_state_path
    _orig_audit = getattr(_cd, "_append_audit", None)
    try:
        _cd._dgen_state_path = lambda name: os.path.join(_tmp, name)
        _cd._append_audit = lambda _m: None
        _notice_p = os.path.join(_tmp, "gongqi_hard_notice.json")
        _struct = ["工具返回成功", "用户反馈无观测", "意图一致性<0.7(0.30)"]
        _cd.gongqi_reject_aftermath("Bash", _struct)
        _cd.gongqi_reject_aftermath("Bash", _struct)
        _r3 = _cd.gongqi_reject_aftermath("Bash", _struct)
        _notice = {}
        if os.path.exists(_notice_p):
            with open(_notice_p, "r", encoding="utf-8") as _f:
                _notice = json.load(_f)
        check("攻七·结构性否决：遥测计数继续累计",
              _r3.get("count") == 3, "count=%s" % _r3.get("count"))
        check("攻七·结构性否决：标记 structural 且不升级",
              bool(_r3.get("structural")) and _r3.get("escalated") is False,
              "structural=%s escalated=%s" % (_r3.get("structural"), _r3.get("escalated")))
        check("攻七·结构性否决：不落 pending 硬提醒",
              not _notice.get("pending"), "pending=%s" % _notice.get("pending"))
        _non = ["工具返回成功", "用户明确不满意/指正", "意图一致性<0.7(0.30)"]
        _cd.gongqi_reject_aftermath("Bash", _non)
        _n2 = _cd.gongqi_reject_aftermath("Bash", _non)
        _notice2 = {}
        with open(_notice_p, "r", encoding="utf-8") as _f:
            _notice2 = json.load(_f)
        check("攻七·非结构性否决：仍按阈值升级（防线未削弱）",
              bool(_n2.get("escalated")) and _notice2.get("pending") is True,
              "escalated=%s pending=%s" % (_n2.get("escalated"), _notice2.get("pending")))
    finally:
        _cd._dgen_state_path = _orig_path
        if _orig_audit is not None:
            _cd._append_audit = _orig_audit
        shutil.rmtree(_tmp, ignore_errors=True)


def test_gongqi_pattern_dedupe():

    """[ACC-OPS-048 2026-09-24] 攻七模式必须去重：同 (trigger_condition, decision_logic) 只留一条。

    病根：pattern_id 内含秒级时间戳 ⇒ 同一错误类型每次复发都新建副本。
    实测 2026-09-24：57 条 active 模式里 21 条候选与 6 条既有 staging 同类
    （`blocked_error_type == "command_failure" 执行命令前先dry-run或验证参数正确性` 重复 5 份），
    第四章语义门正确地把它们全部拦下 ⇒ 拦下率 99.5%、created 恒为空（通变门结构性空转，G3 命中）。

    本用例：① 正例—同一模式重复写入只留一条且被强化；② 负例—不同模式确实各自新增。
    """
    # evo/tracker.py 用原子包名 `from rule_engine import`，需 engine/evo 在路径上
    # （与 test_shousan_rule_no_duplicate 同一套路径修补）。
    _evo_dir = os.path.join(os.path.dirname(__file__), "evo")
    if _evo_dir not in sys.path:
        sys.path.insert(0, _evo_dir)
    from evo.tracker import BehaviorTracker
    import tempfile, shutil
    tmp = tempfile.mkdtemp(prefix="dgen_patdedupe_")
    try:
        class _FakeRE:
            def __init__(self): self.rules = []; self.patterns = []
            def get_interception_by_id(self, rid):
                for _r in self.rules:
                    if getattr(_r, "id", "") == rid:
                        return _r
                return None
            def get_pattern_by_id(self, pid): return None
            def get_interceptions(self, active_only=False): return list(self.rules)
            def get_patterns(self, active_only=True): return list(self.patterns)
            def add_pattern(self, pat, auto_save=False):
                self.patterns.append(pat); return getattr(pat, "id", "")
            def update_pattern(self, pid, **kw):
                for _p in self.patterns:
                    if getattr(_p, "id", "") == pid:
                        for _k, _v in kw.items(): setattr(_p, _k, _v)
                        return True
                return False
            def get_interceptions(self, active_only=False): return []
        re_fake = _FakeRE()
        tr = BehaviorTracker(re_fake)
        tr._load_counter_sidecar = lambda: {}
        _pm = None
        try:
            from evo.main import get_pacemaker
            _pm = get_pacemaker()
            _orig = _pm._check_downtime
            _pm._check_downtime = lambda: False
        except Exception:
            _orig = None
        # ① 正例：同一错误类型 + 同一 mode 连写两次 ⇒ 只留一条，第二条走 deduped 复用
        r1 = tr.notify_gongqi("command_failure", "d1", fix_rule_id="ruleA", mode="prevention")
        r2 = tr.notify_gongqi("command_failure", "d2", fix_rule_id="ruleA", mode="prevention")
        c1 = check("攻七去重·同模式重复写入只留一条", len(re_fake.patterns) == 1,
                   "实际 %d 条" % len(re_fake.patterns))
        c2 = check("攻七去重·复用既有 pattern_id", r1.get("pattern_id") and r1["pattern_id"] == r2.get("pattern_id"))
        c3 = check("攻七去重·复用有留痕(deduped)", bool(r2.get("deduped")))
        c4 = check("攻七去重·复用即强化(adopt_count 恰好 +1)",
                   int(getattr(re_fake.patterns[0], "adopt_count", 0) or 0) == 1,
                   "adopt_count=%s" % getattr(re_fake.patterns[0], "adopt_count", None))
        # ② 已知错误类型：prevention 与 verified_fix 的 decision_logic 相同 ⇒ **应当合并**（同一知识）
        r3 = tr.notify_gongqi("command_failure", "d3", fix_rule_id="ruleA", mode="verified_fix")
        c5 = check("攻七去重·已知类型跨 mode 逻辑相同 ⇒ 合并（同一知识不重复）",
                   len(re_fake.patterns) == 1 and r3.get("pattern_id") == r1["pattern_id"],
                   "实际 %d 条" % len(re_fake.patterns))
        # ③ 负例：不同错误类型 ⇒ trigger 与 logic 均不同 ⇒ 必须各自新增
        r4 = tr.notify_gongqi("image_url", "d4", fix_rule_id="ruleB", mode="prevention")
        c6 = check("攻七去重·负例 不同错误类型各自新增",
                   len(re_fake.patterns) == 2 and r4["pattern_id"] != r1["pattern_id"],
                   "实际 %d 条" % len(re_fake.patterns))
        # ④ 负例：未知错误类型的 fallback 逻辑随 mode 变化 ⇒ 必须各自新增
        r5 = tr.notify_gongqi("image_url", "d5", fix_rule_id="ruleB", mode="verified_fix")
        c7 = check("攻七去重·负例 逻辑不同(未知类型随mode)各自新增",
                   len(re_fake.patterns) == 3 and r5["pattern_id"] != r4["pattern_id"],
                   "实际 %d 条" % len(re_fake.patterns))
        if _pm is not None and _orig is not None:
            _pm._check_downtime = _orig
        return c1 and c2 and c3 and c4 and c5 and c6 and c7
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_gongqi_candidate_and_schema():
    """攻七候选必须延迟一轮验证；模式必须携带 shalou.pattern.v1 兼容字段。"""
    import tempfile
    import shutil
    from dataclasses import asdict
    from pathlib import Path
    from evo.rule_engine import RuleEngine, SuccessPattern
    from evo.rule_audit import audit_pattern_library
    from evo import gongqi_candidates as _gc

    _p = SuccessPattern(
        id="legacy_pid",
        pattern_name="PowerShell UTF-8 handoff",
        trigger_scenario="write chinese file",
        decision_logic="write utf-8 then verify bytes",
        trigger_condition='tool_name == "apply_patch"',
        confidence=4.6,
        source="auto_sandwich",
        lifecycle_status="active",
    )
    RuleEngine.canonicalize_pattern(None, _p)
    _audit = audit_pattern_library([asdict(_p)])
    c1 = check("攻七 Schema·canonical_id 与真源核心字段已补齐",
               _p.canonical_id.startswith("pattern_") and _p.source == "攻七"
               and bool(_p.success_context) and _p.layer == "active")
    c2 = check("攻七 Schema·审计通过", _audit.get("schema_ok") is True,
               str(_audit)[:160])

    tmp = tempfile.mkdtemp(prefix="dgen_gongqi_candidate_")
    path = Path(tmp) / "success_candidates.json"
    try:
        _q = _gc.enqueue_success_candidate(
            tool_name="apply_patch",
            method="write utf-8 then verify bytes",
            intent_summary="修复中文文件编码并验证 UTF-8 字节",
            result_text="修复中文文件编码并验证 UTF-8 字节成功",
            round_no=10,
            path=path,
        )
        _q_ro = _gc.enqueue_success_candidate(
            tool_name="Bash",
            method="Get-Content state.json | Select-Object id",
            intent_summary="只读检查",
            result_text="读取成功",
            round_no=10,
            path=path,
        )
        c3 = check("攻七候选·PostToolUse 只入队且只读查询不入库",
                   _q.get("action") == "queued"
                   and _q_ro.get("action") == "skipped_nonreusable")
        _r0 = _gc.process_due_success_candidates(
            "继续", round_no=10, path=path, telemetry_recorder=lambda *a, **k: None
        )
        c4 = check("攻七候选·同轮不提前入库", _r0.get("due_count") == 0)
        _orig = _gc._promote_candidate
        _gc._promote_candidate = lambda candidate: {"ok": True, "pattern_id": "pat_test"}
        _r1 = _gc.process_due_success_candidates(
            "继续", round_no=11, path=path,
            telemetry_recorder=lambda *a, **k: None,
        )
        _pending_reflection = _gc.pending_reflection_items(limit=2, path=path)
        _claimed_reflection = _gc.claim_pending_reflection_items(
            limit=2, round_no=11, path=path
        )
        _reflection = _gc.record_success_reflection(
            _q["candidate_id"],
            reflector="攻七复盘",
            reason="提炼为可复用声明策略",
            strategy={
                "strategy_key": "utf8-write-and-byte-readback",
                "pattern_name": "UTF-8 写入后读回验字节",
                "trigger_scenario": "写入含中文文件后需要确认编码与字节完全一致",
                "decision_logic": "先按目标编码写入，再读回核对 BOM 与编码字节，最后执行语义样例验证。",
                "trigger_condition": "'writealltext' in cmdlets_invoked and '.md' in cmd_code",
                "boundary_conditions": ["不得替代内容语义校验"],
            },
            path=path,
        )
        _r2 = _gc.process_due_success_candidates(
            "继续", round_no=12, path=path,
            telemetry_recorder=lambda *a, **k: None,
        )
        c5 = check("攻七候选·跨一轮验证后需攻七复盘提炼才入库",
                   _r1.get("verified_count") == 0
                   and _r1.get("pending_approval_count") == 1
                   and len(_pending_reflection) == 1
                   and len(_claimed_reflection) == 1
                   and _reflection.get("ok") is True
                   and _r2.get("verified_count") == 1
                   and _r2.get("verified", [{}])[0].get("reflected_by") == "攻七复盘",
                   str({"validated": _r1, "reflection": _reflection,
                        "promoted": _r2})[:240])
    finally:
        _gc._promote_candidate = _orig if "_orig" in locals() else _gc._promote_candidate
        shutil.rmtree(tmp, ignore_errors=True)
    return c1 and c2 and c3 and c4 and c5


def test_stdin_decode_no_recursion():
    """[ACC-OPS-023 2026-09-19] stdin 解码必须**有界**：既非合法 UTF-8 也非合法 GBK 时不得递归自爆。

    实测事故：`call_diegin.py::_decode_stdin_bytes` 的兜底行是 `return _decode_stdin_bytes(_b)`
    （自己调自己）⇒ 管道多字节尾巴被截断时打满递归栈 → RecursionError ⇒ PostToolUse
    `post_tool_batch` 整批失败（钩子日志 PERF-B batch_parse_fail），那一轮的攻七/举一反三/沙漏
    入库**全部丢失**；自 2026-09-13 12:22 起累计 325 次。
    本用例从**源文件**取该函数真身（防「改这里测那里」），四个方向钉死：
      ① 两种编码的中文都不乱；② 坏字节不得抛异常（尤其不得 RecursionError）；
      ③ 截断只坏一个字符 ⇒ 结果仍可解析成 JSON（这才是「不丢整批」的实证）；④ 全垃圾退回空串。
    """
    import ast
    import io as _io
    import json as _json
    import os as _os
    _p = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "call_diegin.py")
    _src = _io.open(_p, encoding="utf-8-sig").read()
    _fns = [x for x in ast.parse(_src).body
            if isinstance(x, ast.FunctionDef) and x.name == "_decode_stdin_bytes"]
    if not check("decode·源文件含唯一 _decode_stdin_bytes", len(_fns) == 1, "found=%d" % len(_fns)):
        return False
    _ns = {}
    exec(compile(ast.Module(body=[_fns[0]], type_ignores=[]), "<decode>", "exec"), _ns)
    f = _ns["_decode_stdin_bytes"]
    ok = True

    ok = check("decode·UTF-8 中文不乱", f("中文".encode("utf-8")) == "中文") and ok
    ok = check("decode·GBK 中文不乱", f("中文".encode("gbk")) == "中文") and ok
    ok = check("decode·BOM 剥离", f(b"\xef\xbb\xbf" + "中文".encode("utf-8")) == "中文") and ok

    for _name, _b in (("0xFF 坏字节", b"\xff\xfe bad"),
                      ("截断的 UTF-8 尾巴", "中".encode("utf-8")[:-1])):
        try:
            f(_b)
            ok = check("decode·%s 不抛异常(不递归)" % _name, True) and ok
        except RecursionError:
            ok = check("decode·%s 不抛异常(不递归)" % _name, False, "RecursionError（回归！）") and ok
        except Exception as _e:
            ok = check("decode·%s 不抛异常(不递归)" % _name, False,
                       "%s: %s" % (type(_e).__name__, _e)) and ok

    # ③ 结构完好、只坏一个字符：replace 解码后必须仍能 json.loads
    _good = _json.dumps({"tool": "Bash", "cmd": "回踩炸板低吸"}, ensure_ascii=False).encode("utf-8")
    _i = _good.index("板".encode("utf-8"))
    _bad = _good[:_i + 2] + _good[_i + 3:]        # 把『板』3 字节砍成 2 字节
    try:
        _d = _json.loads(f(_bad))
        ok = check("decode·字符截断后仍可解析为 JSON(不丢整批)",
                   isinstance(_d, dict) and _d.get("tool") == "Bash", repr(_d)[:90]) and ok
    except Exception as _e:
        ok = check("decode·字符截断后仍可解析为 JSON(不丢整批)", False,
                   "%s: %s" % (type(_e).__name__, _e)) and ok

    # ④ 全垃圾 -> 空串（fail-closed，不把乱码喂给 json.loads）
    ok = check("decode·全垃圾退回空串(fail-closed)", f(b"\xff" * 8) == "", repr(f(b"\xff" * 8))) and ok
    return ok


def test_self_mirror_sandglass_dedup():
    """[ACC-OPS-024 2026-09-19] 沙漏§6.3「轻量校准请求」：消费留墓碑 + 120 分钟冷却闸。

    事故：写方 shalou/flip.py::request_self_mirror_calibration(dedupe_min=30) 以**请求文件自身的 ts**去重，
    读方（evo/self_mirror.py）消费时 os.remove 删掉该文件 ⇒ 写方每轮都读不到旧 ts ⇒ 每轮重写请求
    ⇒ 每轮触发轻量自照 ⇒ 2026-09-19 15:26→16:53 产出 30 份同理由报告（自照镜空转）。
    本用例在**临时状态目录**里跑，钉死四件事：
      ① 请求到达且无冷却 → 触发；② 消费后写「墓碑」（文件保留、原 ts 保留、consumed_ts 非空）；
      ③ 墓碑不再被当待处理请求；④ 冷却窗口内同理由请求被闸住（有留痕）且冷却过期后恢复。
    """
    import datetime as _dt
    import json as _json
    import os as _os
    import shutil as _shutil
    import sys as _sys
    import tempfile
    import types as _types
    import evo.self_mirror as _sm
    ok = True
    _tmp = tempfile.mkdtemp(prefix="dgen_mirror_")
    _saved_path = _sm._STATE_PATH
    _sm._STATE_PATH = _os.path.join(_tmp, "var", "state", "self_mirror.json")
    _reqp = _os.path.join(_tmp, "var", "state", "self_mirror_request.json")
    _reason = "虚拟重力可驱动源缺失（top=守三strike频率）-> 请求自照镜轻量校准(§6.3第4步)"
    _fake = _types.ModuleType("shalou.diegin_integration")
    _fake.memory_archive = lambda *a, **k: None
    _prev_mod = _sys.modules.get("shalou.diegin_integration")
    _sys.modules["shalou.diegin_integration"] = _fake

    def _wr_req(**kw):
        _d = {"ts": _dt.datetime.now().isoformat(), "source": "virtual_gravity", "reason": _reason}
        _d.update(kw)
        _os.makedirs(_os.path.dirname(_reqp), exist_ok=True)
        with open(_reqp, "w", encoding="utf-8") as _f:
            _json.dump(_d, _f, ensure_ascii=False)
        return _d

    try:
        m = _sm.SelfMirror()
        m._write_report_files = lambda r: None     # 只测闸门与墓碑，不落报告文件
        _wr_req()
        ok = check("自照·请求到达(无冷却)触发轻量校准", m.warm_start_due() is True) and ok
        _rep = m.mirror(emergency=True, light=True)
        ok = check("自照·轻量报告不产出P6调权", _rep.get("direction_calibration") == []) and ok
        ok = check("自照·消费后留墓碑(不再删除请求文件)", _os.path.exists(_reqp)) and ok
        _tb = _json.load(open(_reqp, encoding="utf-8"))
        _same_ts = str(_tb.get("ts", "")) == str((_rep.get("sandglass_request") or {}).get("requested_at", ""))
        ok = check("自照·墓碑保留原 ts(写方 dedupe 去重可用)", bool(_tb.get("ts")) and _same_ts) and ok
        ok = check("自照·墓碑带 consumed_ts", bool(_tb.get("consumed_ts"))) and ok
        ok = check("自照·墓碑不再算待处理请求", m.calibration_requested() == {}) and ok
        _wr_req()
        ok = check("自照·冷却窗口内同理由不再触发", m.warm_start_due() is False) and ok
        ok = check("自照·被闸请求有留痕计数", int(m._state.get("sandglass_gated_total", 0) or 0) >= 1,
                   "gated=%s" % m._state.get("sandglass_gated_total")) and ok
        import evo.main as _em
        _saved_get = _em._get_self_mirror_inst
        _em._get_self_mirror_inst = lambda: m
        try:
            _gated_ret = _em.mirror_run_if_due()
        finally:
            _em._get_self_mirror_inst = _saved_get
        ok = check("自照·冷却中 main 不产报告(返回 None)", _gated_ret is None) and ok
        m._state["round"] = (
            int(m._state.get("last_light_mirror_round", 0) or 0)
            + int(_sm.LIGHT_MIRROR_COOLDOWN_ROUNDS)
        )
        ok = check("自照·冷却过期后恢复触发", m.warm_start_due() is True) and ok
        ok = check("自照·冷却口径为轮次且墙钟不参与",
                   int(_sm.LIGHT_MIRROR_COOLDOWN_ROUNDS) == 3
                   and not hasattr(_sm, "LIGHT_MIRROR_COOLDOWN_MIN")) and ok
        _st = m.get_status()
        ok = check("自照·状态暴露冷却与闸计数",
                   "light_cooldown_ok" in _st and "sandglass_gated_total" in _st) and ok
    except Exception as _e:
        ok = check("自照·用例执行异常", False, "%s: %s" % (type(_e).__name__, _e)) and ok
    finally:
        _sm._STATE_PATH = _saved_path
        if _prev_mod is None:
            _sys.modules.pop("shalou.diegin_integration", None)
        else:
            _sys.modules["shalou.diegin_integration"] = _prev_mod
        _shutil.rmtree(_tmp, ignore_errors=True)
    return ok

def test_archive_terminal_guard():
    """ACC-OPS-040 归档终态守卫：拦截规则侧此前**没有**这道门（模式侧早就有），
    于是任何调用方（含旧进程内存里的 active 副本、或裸写 lifecycle_status）都能把归档件
    静默搬回主文件并写成 active。实证：09-21 规则合计 318 未变，但 active 96 / archived 205
    而基线是 87 / 214 —— 差的 9 条正是 ACC-OPS-032 去重整治转归档的重复项被复活。"""
    import os, io, json, tempfile, shutil
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "engine", "evo"))
    import rule_engine as R
    tmp = tempfile.mkdtemp(prefix="archguard_")

    # 隔离: Shalou 存储路径取自 CODEX_HOME, 不改则本测试会去动**真**权威库

    #       (实测: 不隔离时 RuleEngine 在临时 rules_dir 上会被判为 JSON 权威,

    #        进而把临时规则全量同步进真 Shalou 并清理孤儿 -> 那才是事故)

    _old_home = os.environ.get("CODEX_HOME")

    os.environ["CODEX_HOME"] = tmp

    try:

        eng = R.RuleEngine(rules_dir=tmp)

        eng.MIN_RULES["interception_rules.json"] = 0
        eng.MIN_RULES["success_patterns.json"] = 0

        def mk(i):
            return R.InterceptionRule(id=i, trigger_condition='blocked_error_type == "x"',
                                      action="a", severity="high", tags=["shousan"],
                                      lifecycle_status="active", created_at="2026-01-01T00:00:00")
        a, b = mk("t_a"), mk("t_b")
        eng._interceptions = [a, b]
        eng.update_interception("t_b", lifecycle_status="archived")
        eng.save_all(force=True)

        def st():
            lv = {x["id"]: x["lifecycle_status"] for x in
                  json.load(io.open(os.path.join(tmp, "interception_rules.json"), encoding="utf-8"))}
            ap = os.path.join(tmp, "interception_rules_archive.json")
            ar = ({x["id"]: x["lifecycle_status"] for x in json.load(io.open(ap, encoding="utf-8"))}
                  if os.path.exists(ap) else {})
            return lv, ar
        c1 = check("归档终态·归档件已入档", st()[1].get("t_b") == "archived")
        c2 = check("归档终态·未显式复活被拒(返回 False)",
                   eng.update_interception("t_b", lifecycle_status="active") is False
                   and b.lifecycle_status == "archived")
        b.lifecycle_status = "active"
        eng.save_all(force=True)
        c3 = check("归档终态·内存陈旧也不写回主文件", "t_b" not in st()[0])
        c4 = check("归档终态·显式复活放行",
                   eng.update_interception("t_b", lifecycle_status="active", _force_reopen=True) is True)
        eng.save_all(force=True)
        c5 = check("归档终态·复活后归档文件已撤该 id",
                   st()[1].get("t_b") is None and st()[0].get("t_b") == "active")
        return c1 and c2 and c3 and c4 and c5
    finally:
        if _old_home is None:
            os.environ.pop("CODEX_HOME", None)
        else:
            os.environ["CODEX_HOME"] = _old_home
        shutil.rmtree(tmp, ignore_errors=True)


def test_verify_fix_resets_self_error_rule():
    """ACC-OPS-041 改毕验回落：strike-2 把 self_error_<类型> 置为 blocking，
    修复经验证成功后此前**无人复位** ⇒ 规则永久滞留 blocking/critical，
    自检 blocking 计数由 1 虚增至 2（2026-09-21 实测），修复已被证实却长期声明"仍在阻断"。"""
    import io, os, tempfile, shutil
    _evo_dir = os.path.join(os.path.dirname(__file__), "evo")
    if _evo_dir not in sys.path:
        sys.path.insert(0, _evo_dir)
    from evo.tracker import BehaviorTracker
    from rule_engine import InterceptionRule

    class _FakeRE:
        def __init__(self):
            self.rules = []
        def get_interception_by_id(self, rid):
            for r in self.rules:
                if r.id == rid:
                    return r
            return None
        def get_interceptions(self, active_only=True):
            return list(self.rules)
        def get_pattern_by_id(self, pid):
            return None
        def add_interception(self, rule, auto_save=False):
            self.rules.append(rule)
            return rule.id
        def update_interception(self, rid, **kw):
            for r in self.rules:
                if r.id == rid:
                    for k, v in kw.items():
                        setattr(r, k, v)
                    return True
            return False
        def save_all(self, force=False):
            return True

    tmp = tempfile.mkdtemp(prefix="vfixres_")
    _old_home = os.environ.get("CODEX_HOME")
    os.environ["CODEX_HOME"] = tmp
    try:
        re_fake = _FakeRE()
        tr = BehaviorTracker(re_fake)
        # [ACC-OPS-042 2026-09-22] 隔离修补：状态路径由 _strikes_db_path() 派生，
        #   而它按 __file__ 解析、**不认 CODEX_HOME** ⇒ 本用例原会把 probe_failure
        #   写进**真实** var/state/strikes_db.json（每次跑 test_all.py 污染一次）。
        tr._strikes_db_path = lambda: os.path.join(tmp, "strikes_db.json")
        tr._load_counter_sidecar = lambda: {}
        r = InterceptionRule(id="self_error_probe_failure",
                             trigger_condition="error_type=='probe_failure'",
                             action="self_check_and_avoid", severity="medium",
                             tags=["self_error"], lifecycle_status="blocking",
                             created_at="2026-01-01T00:00:00")
        re_fake.rules.append(r)
        tr.verify_fix("probe_failure", success=True, detail="ACC-OPS-041 用例")
        c1 = check("改毕验回落·blocking 规则被复位为 active", r.lifecycle_status == "active")
        r.lifecycle_status = "blocking"
        tr.verify_fix("probe_failure", success=False, detail="用例·失败路径")
        c2 = check("改毕验回落·失败时不得复位(防洗白)", r.lifecycle_status == "blocking")
        r.lifecycle_status = "archived"
        tr.verify_fix("probe_failure", success=True, detail="用例·归档路径")
        c3 = check("改毕验回落·archived 不被越权复活", r.lifecycle_status == "archived")
        return c1 and c2 and c3
    finally:
        if _old_home is None:
            os.environ.pop("CODEX_HOME", None)
        else:
            os.environ["CODEX_HOME"] = _old_home
        shutil.rmtree(tmp, ignore_errors=True)

def test_evidence_gate_no_block_without_evidence():
    """[ACC-OPS-042 2026-09-22] 去伪存真·证据门槛：归因「不确定」(kw 为空) ⇒ 不得升级为硬阻断。

    病根：`_analyze_cause` 对**无法判定**的情形**默认**返回
      {"verdict": "internal", "kw": None, "reason": "不确定，默认保守视为内生惯性（去伪存真）"}
    而 strike-2 分支原判据只看 verdict ⇒「没有证据」被当成「有证据的内生惯性」，
    写出 dgen_overrides.json 全通道冻结（除 4 个修复通道关键词外一律 deny）。
    实测 2026-09-22 11:11：连 `echo` / `Get-Date` / `list_mcp_resources` 全被拦，只能人工从系统外关钩子；
    既往 ACC-OPS-027/028/038/039 四次自锁的 override 记录里 cause.kw **全为 null**。

    边界：**有证据**的内生（kw 非空）仍须照常阻断（防过度放宽把真失败一起放走）。

    隔离：状态路径全部由 `_strikes_db_path()` 派生，故把它指向临时文件即可，
           **不触碰真实 var/state**（注：`CODEX_HOME` 对状态路径**无效**，见 ACC-OPS-042）。
    """
    import io, os, json, tempfile, shutil
    _evo_dir = os.path.join(os.path.dirname(__file__), "evo")
    if _evo_dir not in sys.path:
        sys.path.insert(0, _evo_dir)
    from evo.tracker import BehaviorTracker

    class _FakeRE:
        def __init__(self): self.rules = []
        def get_interception_by_id(self, rid): return None
        def get_interceptions(self, active_only=True): return []
        def get_pattern_by_id(self, pid): return None
        def add_pattern(self, pattern, auto_save=False): return getattr(pattern, "id", "")
        def add_success_pattern(self, pattern, auto_save=False): return getattr(pattern, "id", "")
        def get_success_pattern_by_id(self, pid): return None
        def update_success_pattern(self, pid, **kw): return True
        def add_interception(self, rule, auto_save=False): return getattr(rule, "id", "")
        def update_interception(self, rid, **kw): return True
        def save_all(self, force=False): return True

    tmp = tempfile.mkdtemp(prefix="evgate_")
    try:
        sdb = os.path.join(tmp, "strikes_db.json")
        tr = BehaviorTracker(_FakeRE())
        tr._strikes_db_path = lambda: sdb          # 隔离闸门：所有 state 路径由此派生
        tr._load_counter_sidecar = lambda: {}

        def ovr():
            p = os.path.join(tmp, "dgen_overrides.json")
            return json.loads(io.open(p, encoding="utf-8").read()) if os.path.exists(p) else []

        tr.record_self_error("probe_uncertain_x", detail="exit=unknown cmd=echo hi")
        tr.record_self_error("probe_uncertain_x", detail="exit=unknown cmd=echo hi")
        c1 = check("证据门槛·不确定归因 第2次不写 override", ovr() == [], "overrides=%r" % ovr())

        tr.record_self_error("probe_evidence_y", detail="Traceback: SyntaxError: invalid syntax in test_mod.py")
        tr.record_self_error("probe_evidence_y", detail="Traceback: SyntaxError: invalid syntax in test_mod.py")
        got = ovr()
        c2 = check("证据门槛·有证据内生 第2次仍须写 override",
                   any(e.get("blocked_error_type") == "probe_evidence_y" for e in got),
                   "overrides=%r" % got)

        db = json.loads(io.open(sdb, encoding="utf-8").read())
        c3 = check("证据门槛·第1次仍照常计数(不静默)",
                   db.get("probe_uncertain_x", {}).get("count") == 2,
                   "count=%r" % db.get("probe_uncertain_x", {}).get("count"))
        return c1 and c2 and c3
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_round_due():
    """[ACC-OPS-092 2026-10-11 零定时器终态] 到期判据**只读轮次**。

    前身 `test_cron_due_clock_robustness`（ACC-OPS-046 2026-09-24）钉的是**小时口径**下的
    真实触发抖动时刻对（24h 任务实测相隔 86396.5s 被判「未到期」⇒ 隔天执行）。零定时器终态后
    没有任何驱动器按小时跑任务，时钟容差问题随之消失；判据真源换成
    `self_mirror.json::round` 与 `cron_state.json::last_run_round`。

    本用例钉住新口径的全部出口（缺一条就等于把「静默停摆」放回系统）：
      · 刻度唯一读取口 `due_tasks.rounds_for`：设计轮次可读；MANUAL_ONLY ⇒ None；
        未登记 ⇒ None（**读不到刻度 ⇒ 不跑**，不得用已作废的时间口径凑结论）；
      · `diegin_cron._round_due`：无记账 ⇒ 到期（补跑，防停摆）；delta ≥ 刻度 ⇒ 到期；
        delta < 刻度 ⇒ 未到期（负例，证明不是恒真）；刻度缺失 ⇒ 不执行（fail-closed）。
    本用例不含任何时钟输入 ⇒ G2 的两种模拟提示状态下结论必然一致。
    """
    import tempfile, shutil
    _tmp = tempfile.mkdtemp(prefix="dgen_round_due_")
    try:
        # ── ① 刻度唯一读取口 ──
        _du = _load_mod_for_test("_dgen_due_for_test", "due_tasks.py")
        _du.STATE = _tmp
        c1 = check("轮次口径·刻度唯一读取口可读（downtime_maintenance=40）",
                   _du.rounds_for("downtime_maintenance") == 40,
                   "rounds_for=%r" % _du.rounds_for("downtime_maintenance"))
        c2 = check("轮次口径·ON_DEMAND_ONLY 任务 ⇒ None（不自动执行）",
                   _du.rounds_for("gates") is None and _du.rounds_for("doc_truth") is None)
        c3 = check("轮次口径·未登记任务 ⇒ None（缺刻度不得当通过）",
                   _du.rounds_for("custom_job") is None)
        c4 = check("轮次口径·deep_review 低错误态势 ⇒ 基准 10 轮（判定不读钟）",
                   _du.rounds_for("deep_review") == 10,
                   "rounds_for=%r" % _du.rounds_for("deep_review"))
        io.open(os.path.join(_tmp, "strikes_db.json"), "w", encoding="utf-8").write(
            json.dumps({"e1": {"count": 2}, "e2": {"count": 3}, "e3": {"count": 1}}))
        io.open(os.path.join(_tmp, "self_mirror.json"), "w", encoding="utf-8").write(
            json.dumps({"round": 13}))
        io.open(os.path.join(_tmp, "cron_state.json"), "w", encoding="utf-8").write(
            json.dumps({"last_run_round": {"deep_review": 10}}))
        _adaptive_due = {x["name"] for x in _du.due_list()}
        c5 = check("轮次口径·deep_review 高错误≥2 ⇒ 3 轮且 due_list 同尺",
                   _du.rounds_for("deep_review") == 3
                   and "deep_review" in _adaptive_due,
                   "rounds_for=%r due=%r"
                   % (_du.rounds_for("deep_review"), sorted(_adaptive_due)))
        io.open(os.path.join(_tmp, "strikes_db.json"), "w", encoding="utf-8").write(
            json.dumps({"e1": {"count": 9, "status": "dormant"}, "e2": {"count": 1}}))
        c6 = check("轮次口径·dormant 不计入活跃错误（回到基准 10）",
                   _du.rounds_for("deep_review") == 10)

        # ── ② 到期判定（无时钟参与） ──
        _cr = _load_mod_for_test("_dgen_cron_for_test", "diegin_cron.py")
        _cr.STATE = _tmp
        _cr.AUDIT = os.path.join(_tmp, "audit.log")
        _cr.CRON_STATE = os.path.join(_tmp, "cron_state.json")
        _cr._rounds_for = lambda n: 40
        _cr._round_now = lambda: 1000

        def _write_state(rounds_map):
            io.open(_cr.CRON_STATE, "w", encoding="utf-8").write(
                json.dumps({"last_run": {}, "failures": {}, "runs": {}, "history": [],
                            "last_run_round": rounds_map}))

        if os.path.exists(_cr.CRON_STATE):
            os.remove(_cr.CRON_STATE)
        c7 = check("轮次口径·无 last_run_round ⇒ 视为到期（补跑，防停摆）",
                   _cr._round_due("downtime_maintenance") is True)
        _write_state({"downtime_maintenance": 960})
        c8 = check("轮次口径·距上次 40 轮 / 设计 40 轮 ⇒ 到期（正例）",
                   _cr._round_due("downtime_maintenance") is True)
        _write_state({"downtime_maintenance": 961})
        _normal_young = _cr._round_due("downtime_maintenance") is False
        _write_state({"downtime_maintenance": 1020})
        _future_is_due = _cr._round_due("downtime_maintenance") is True
        io.open(_cr.CRON_STATE, "w", encoding="utf-8").write(json.dumps({
            "last_run": {}, "failures": {}, "runs": {}, "history": [],
            "last_run_round": {"downtime_maintenance": 1020, "health_report": "dirty"},
            "last_attempt_round": {"downtime_maintenance": 1020},
            "last_dispatch_round": 1020, "last_dispatch_job": "old",
        }))
        _migration = _du.migrate_round_ledger(1000)
        _migrated = json.loads(io.open(_cr.CRON_STATE, encoding="utf-8").read())
        _round_map = json.loads(io.open(
            os.path.join(_tmp, "round_namespace_map.json"), encoding="utf-8").read())
        _migration_ok = (
            _migration.get("changed") is True
            and _migrated.get("last_run_round") == {}
            and _migrated.get("last_attempt_round") == {}
            and "last_dispatch_round" not in _migrated
            and _migrated["round_migrations"][-1]["last_run_round"]
            == {"downtime_maintenance": 1020, "health_report": "dirty"}
            and _round_map["namespaces"]["main"]["round"] == 1000
        )
        c9 = check("轮次口径·正常未到期；未来/脏账本应迁移补跑且原值留痕",
                   _normal_young and _future_is_due and _migration_ok,
                   "young=%r future=%r migrated=%r"
                   % (_normal_young, _future_is_due, _migration_ok))
        _cr._rounds_for = lambda n: None
        c10 = check("轮次口径·刻度缺失 ⇒ 不执行（fail-closed，不回落到时间口径）",
                    _cr._round_due("custom_job") is False)
        # ── ③ [ACC-OPS-106 2026-10-13 去饿死] 队首轮转：跑不完的任务不得饿死同队列 ──
        # 病根（实测）：固定取 PRIORITY 队首时，一个超预算长任务每轮超时、
        #   last_run_round 永不推进 ⇒ 恒居队首，把 shalou_backup 饿死 426 轮。
        io.open(os.path.join(_tmp, "self_mirror.json"), "w", encoding="utf-8").write(
            json.dumps({"round": 1000}))

        def _w(rounds_map, attempt_map):
            io.open(os.path.join(_tmp, "cron_state.json"), "w", encoding="utf-8").write(
                json.dumps({"last_run": {}, "failures": {}, "runs": {}, "history": [],
                            "last_run_round": rounds_map, "last_attempt_round": attempt_map}))

        _base = {n: 1000 for n in _du.PRIORITY}
        _ors = _du.subprocess.run
        _osp = getattr(_du, "_spawn_detached")
        _du._spawn_detached = lambda n, r: {"ran": True, "name": n, "ok": True,
                                            "detached": True, "note": "test"}
        _du._detached_inflight = lambda n: False
        _fake = lambda *a, **k: type("P", (), {
            "returncode": 0,
            "stdout": '{"ran": true, "ok": true, "note": "fake ok"}',
            "stderr": ""})()
        try:
            _du.subprocess.run = _fake
            _m1 = dict(_base); _m1.update({"deep_review": 0, "health_report": 0})
            _w(_m1, {"deep_review": 999, "health_report": 100})
            _r1 = _du.run_one(budget_s=5)
            c11 = check("去饿死·轮转：同队列中选**最久未尝试**者（health_report 胜过 deep_review）",
                        _r1.get("name") == "health_report", "pick=%r" % _r1.get("name"))
            c12 = check("去饿死·尝试留痕：本轮尝试写入 last_attempt_round（成功与否都留）",
                        int(_du._attempt_rounds().get("health_report", -1)) == 1000,
                        "attempt=%r" % _du._attempt_rounds())
            io.open(os.path.join(_tmp, "self_mirror.json"), "w", encoding="utf-8").write(
                json.dumps({"round": 1001}))
            _m2 = dict(_base); _m2.update({"shalou_backup": 0})
            _w(_m2, {"shalou_backup": 100})
            _r2 = _du.run_one(budget_s=5)
            c13 = check("队列轮转·新一轮最久未尝试任务可取得队首",
                        _r2.get("name") == "shalou_backup" and _r2.get("ok") is True,
                        "pick=%r ok=%r" % (_r2.get("name"), _r2.get("ok")))
            c14 = check("调度口径·keysync_extract 仅保留历史手动入口，自动调度残留为 0",
                        "keysync_extract" not in _du.MANUAL_ONLY
                        and "keysync_extract" not in _du.DUE_ROUNDS
                        and "keysync_extract" not in _du.PRIORITY
                        and "keysync_extract" not in _du.DETACHED_JOBS
                        and "keysync_extract" not in _cr.JOBS
                        and "keysync_extract" in _cr.LEGACY_MANUAL_JOBS)
        finally:
            _du.subprocess.run = _ors
            _du._spawn_detached = _osp
        return all([c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13, c14])
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)


def test_cron_job_lock_and_backup_idempotency():
    """双进程同 JOB：拿锁后复判到期；只有一个执行、只产出一份同轮快照。"""
    import tempfile, shutil, sqlite3, subprocess, time
    _tmp = tempfile.mkdtemp(prefix="dgen_job_lock_")
    try:
        _codex = os.path.join(_tmp, ".codex")
        _state = os.path.join(_codex, "diegin", "var", "state")
        _backup = os.path.join(_tmp, "backups")
        _shalou = os.path.join(_codex, "shalou")
        for _d in (_state, _backup, _shalou):
            os.makedirs(_d, exist_ok=True)
        _db = os.path.join(_shalou, "memory.db")
        _con = sqlite3.connect(_db)
        _con.execute(
            "CREATE TABLE memory_units (uid TEXT PRIMARY KEY, space TEXT NOT NULL, "
            "text TEXT NOT NULL, source TEXT NOT NULL, path TEXT DEFAULT '', "
            "metadata TEXT DEFAULT '{}', timestamp REAL DEFAULT 0, embedding BLOB, "
            "strength REAL DEFAULT 1.0, status TEXT DEFAULT 'active', "
            "last_accessed REAL DEFAULT 0, access_count INTEGER DEFAULT 0)")
        _con.execute("CREATE TABLE meta_counter (key TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0)")
        _con.execute("INSERT INTO meta_counter VALUES ('event_seq', 42)")
        _con.execute(
            "INSERT INTO memory_units(uid,space,text,source) "
            "VALUES('r1','rule','lock test','rule')")
        _con.commit()
        _con.close()
        with io.open(os.path.join(_state, "self_mirror.json"), "w", encoding="utf-8") as _fh:
            json.dump({"round": 100}, _fh)
        with io.open(os.path.join(_state, "cron_state.json"), "w", encoding="utf-8") as _fh:
            json.dump({"last_run": {}, "failures": {}, "runs": {}, "history": [],
                       "last_run_round": {"shalou_backup": 0}}, _fh)
        for _i in range(8):
            with io.open(
                    os.path.join(_backup, "memory_r%06d_e%06d.db" % (27000 + _i, _i)),
                    "wb") as _fh:
                _fh.write(b"legacy")

        _barrier = os.path.join(_tmp, "go")
        _engine_dir = os.path.dirname(os.path.abspath(__file__))
        _child = r'''
import json, os, sys, time
engine, codex, state, backup, barrier = sys.argv[1:6]
sys.path.insert(0, engine)
os.environ["CODEX_HOME"] = codex
import diegin_cron as cron
import due_tasks as due
cron.BASE = os.path.join(codex, "diegin")
cron.STATE = state
cron.CRON_STATE = os.path.join(state, "cron_state.json")
cron.AUDIT = os.path.join(cron.BASE, "var", "logs", "diegin_audit.log")
cron.HEALTH = os.path.join(cron.BASE, "workspace", "rule_health.json")
cron._round_now = lambda: 100
due.STATE = state
due.CRON = os.path.join(engine, "diegin_cron.py")
open(os.path.join(state, "ready_%d" % os.getpid()), "w").close()
deadline = time.time() + 10
while not os.path.exists(barrier):
    if time.time() > deadline:
        raise SystemExit("barrier timeout")
    time.sleep(0.01)
r = cron.run_job("shalou_backup",
                 {"shalou_backup_dir": backup, "shalou_backup_keep": 7},
                 force=False)
print(json.dumps(r, ensure_ascii=False))
'''
        _env = dict(os.environ)
        _env["PYTHONIOENCODING"] = "utf-8"
        _procs = [
            subprocess.Popen(
                [sys.executable, "-c", _child, _engine_dir, _codex,
                 _state, _backup, _barrier],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", env=_env)
            for _ in range(2)
        ]
        _deadline = time.time() + 10
        while len([x for x in os.listdir(_state) if x.startswith("ready_")]) < 2:
            if time.time() > _deadline:
                break
            time.sleep(0.01)
        with io.open(_barrier, "w", encoding="utf-8") as _fh:
            _fh.write("go")
        _outs = []
        for _p in _procs:
            _out, _err = _p.communicate(timeout=30)
            _last = None
            for _line in reversed((_out or "").splitlines()):
                try:
                    _last = json.loads(_line)
                    break
                except Exception:
                    continue
            _outs.append((_p.returncode, _last, _err, _out))
        assert all(x[0] == 0 and isinstance(x[1], dict) for x in _outs), [
            x[:3] for x in _outs]
        _ran = sum(1 for x in _outs if x[1].get("ran") is True)
        _skipped = sum(1 for x in _outs
                       if x[1].get("skipped") is True
                       or x[1].get("ran") is False)
        assert _ran == 1 and _skipped == 1, (_ran, _skipped)
        _dbs = [x for x in os.listdir(_backup) if x.endswith(".db")]
        assert len(_dbs) == 7
        assert any(x.startswith("memory_r000100_") for x in _dbs)
        _st = json.load(io.open(os.path.join(_state, "cron_state.json"),
                                encoding="utf-8"))
        assert int((_st.get("runs") or {}).get("shalou_backup", 0)) == 1
        assert int((_st.get("failures") or {}).get("shalou_backup", 0)) == 0
        print("  [ASSERT-OK] 双进程同 JOB：一执行、一 skipped、新快照不被剪枝、零 failure",
              flush=True)
        return True
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)


def test_self_mirror_calibration_scope():
    """[ACC-OPS-050 2026-09-25 独立闸门 G3 发现] 自照镜判据必须**覆盖**第九章「互联」源，
    且**可证伪**：注入已知偏离必须产出信号，健康对照必须产出 0 条。

    病根（实测）：近 10 份报告 direction_calibration 全空，而同期真实偏离
    （去伪存真单一结论 95.0% / 持存完成率 21.2% / 攻七 46 份未处置重复副本）全被静默放过；
    `shalou/flip.py::virtual_gravity` 把自照镜列为**唯一有角度定义**的驱动源
    ⇒ 沙漏角度结构性冻结（实测 angle=0、无翻转史）。
    """
    from evo.self_mirror import (get_self_mirror, run_calibration_probes, CALIBRATION_CONTROL,
                                 CALIBRATION_SOURCES, CALIBRATION_JUDGED)
    _m = get_self_mirror()
    _ok, _detail = run_calibration_probes(_m)
    c1 = check("自照镜判据活性（已知偏离必产出·健康对照必静默）", _ok, _detail)
    _ch9 = ("攻七", "守三", "一二不过三", "举一反三", "去伪存真", "预策", "持存", "止观", "自照镜")
    _miss = [s for s in _ch9 if s not in set(CALIBRATION_SOURCES)]
    c2 = check("自照镜采集面覆盖第九章互联 9 源", not _miss, "缺失=%s" % (_miss or "无"))
    # [ACC-OPS-053] 棘轮提到 9/9：第九章 9 源须**全部**配判据，且须含外部真值源
    c3 = check("自照镜已配判据 9/9 源且含外部真值源",
               len([s for s in CALIBRATION_JUDGED if s in _ch9]) == 9 and "外部闸门" in CALIBRATION_JUDGED,
               "已配=%s" % ",".join(CALIBRATION_JUDGED))
    c3b = check("自照镜盲区清单为空（uninstrumented 已清空）",
                not [s for s in CALIBRATION_SOURCES if s not in set(CALIBRATION_JUDGED)])
    # 正例①：真实形状（去伪存真近 50 条中 95% 为单一结论）必须产出
    _r = dict(CALIBRATION_CONTROL)
    _r["去伪存真"] = {"近50条分布": {"skip": 95, "fail": 5}}
    c4 = check("去伪存真·95% 单一结论 ⇒ 产出信号",
               any("近乎恒真" in s for s in _m._build_direction_calibration(_r, external_results=[])))
    # 负例①：89% 在阈值下方 ⇒ 不得产出（证明阈值不是恒真）
    _r = dict(CALIBRATION_CONTROL)
    _r["去伪存真"] = {"近50条分布": {"skip": 89, "fail": 11}}
    c5 = check("去伪存真·89% 单一结论 ⇒ 不产出（负例）",
               not any("近乎恒真" in s for s in _m._build_direction_calibration(_r, external_results=[])))
    # 负例②：已结案 strike 不得计入活跃口径（§3.23 永久档案陷阱）
    _r = dict(CALIBRATION_CONTROL)
    _r["守三"] = {"strike数": 9, "已结案数": 9, "活跃strike数": 0}
    c6 = check("守三·已结案 strike ⇒ 不产出（负例·永久档案陷阱）",
               not any("守三" in s for s in _m._build_direction_calibration(_r, external_results=[])))
    # 正例②：外部闸门判红 ⇒ 产出（判据空间**之外**的偏离）
    c7 = check("外部闸门·G1 判红 ⇒ 产出方向信号",
               any("外部闸门" in s for s in _m._build_direction_calibration(
                   dict(CALIBRATION_CONTROL),
                   external_results=[{"gate": "G1", "verdict": "fail", "summary": "x"}])))
    # 负例③：G3 判红不得产出（自指回避：G3 的判据对象就是自照镜本身）
    c8 = check("外部闸门·G3 判红 ⇒ 不产出（负例·自指回避）",
               not any("外部闸门" in s for s in _m._build_direction_calibration(
                   dict(CALIBRATION_CONTROL),
                   external_results=[{"gate": "G3", "verdict": "fail", "summary": "x"}])))
    # ── 四个「窗口化」判据：正例必产出、负例必静默（防恒真）──────────────
    def _sig_of(**over):
        _r = dict(CALIBRATION_CONTROL)
        _r.update(over)
        return _m._build_direction_calibration(_r, external_results=[])
    c11 = check("一二不过三·近7天≥3 次阻断 ⇒ 产出",
                any("近 7 天" in s for s in _sig_of(**{"一二不过三": {"近7天strike数": 4}})))
    c12 = check("一二不过三·近7天 2 次 ⇒ 不产出（负例）",
                not any("一二不过三" in s for s in _sig_of(**{"一二不过三": {"近7天strike数": 2}})))
    c13 = check("举一反三·staging 滞留 ≥7 天 ⇒ 产出",
                any("滞留" in s for s in _sig_of(**{"举一反三": {"staging池大小": 3, "staging最老年龄(h)": 200.0}})))
    c14 = check("举一反三·滞留 100h 未超期 ⇒ 不产出（负例）",
                not any("举一反三" in s for s in _sig_of(**{"举一反三": {"staging池大小": 3, "staging最老年龄(h)": 100.0}})))
    c15 = check("预策·存在未确认升级阻断 ⇒ 产出",
                any("未人工确认" in s for s in _sig_of(**{"预策": {"升级阻断数": 2}})))
    c16 = check("预策·无升级阻断 ⇒ 不产出（负例）",
                not any("预策" in s for s in _sig_of(**{"预策": {"升级阻断数": 0}})))
    c17 = check("止观·未封存项 ≥3 ⇒ 产出",
                any("未收口" in s for s in _sig_of(**{"止观": {"未封存项": 3, "近24h封存数": 5}})))
    c18 = check("止观·近24h 无封存产出 ⇒ 产出（停滞）",
                any("无封存产出" in s for s in _sig_of(**{"止观": {"封存轮次数": 900, "未封存项": 0, "近24h封存数": 0}})))
    c19 = check("止观·已收口且有产出 ⇒ 不产出（负例）",
                not any("止观" in s for s in _sig_of(**{"止观": {"封存轮次数": 900, "未封存项": 0, "近24h封存数": 4}})))
    # 累计计数器**不得**作判据（只增不减 ⇒ 越过后永不回落 ⇒ 恒真信号）
    c20 = check("累计复发次数只上报、不作判据（防恒真）",
                not any("累计复发" in s and "近 7 天" not in s
                        for s in _sig_of(**{"一二不过三": {"近7天strike数": 0, "累计复发次数": 9999}})))

    # 盲区显式化：源读数缺失必须报警而非静默
    _r = dict(CALIBRATION_CONTROL)
    _r.pop("攻七")
    c9 = check("自照镜盲区显式报警（源读数缺失）",
               any("盲区" in s for s in _m._build_direction_calibration(_r, external_results=[])))
    # 覆盖面登记：scope 必须列出 声明源/已判源/未判源
    _r2 = dict(CALIBRATION_CONTROL)
    _m._build_direction_calibration(_r2, external_results=[])
    _sc = _r2.get("calibration_scope") or {}
    c10 = check("calibration_scope 登记 声明/已判/未判 三类",
                len(_sc.get("declared") or []) == len(CALIBRATION_SOURCES)
                and bool(_sc.get("judged")) and _sc.get("uninstrumented") is not None,
                "已判=%s 未判=%s" % (",".join(_sc.get("judged") or []),
                                    ",".join(_sc.get("uninstrumented") or [])))
    return all([c1, c2, c3, c3b, c4, c5, c6, c7, c8, c9, c10,
                c11, c12, c13, c14, c15, c16, c17, c18, c19, c20])


def test_self_mirror_token_budget():
    """[ACC-OPS-055 2026-09-25] 持行章·Token 必须进入自照镜判据面。

    病根：第九章「互联」表未列 Token，定稿第十章（持行章）把 Token 列为主要资源，
    而自照镜此前**完全没有资源读数** —— 实测会话涨到转录 9.16MB / 单轮 217852 token
    （ratio=1.0，已达服务上限）时，自照镜仍一无所知，仍在正常产报告。
    纪律：该量是**可回落量**（新开会话即回落）⇒ 可作阈值；读不到时必须如实标
    unavailable，**不得**回落成「看起来正常」的默认值（holder._token_ratio() 硬编码
    0.3 就是这么变成伪造读数的）。
    """
    import tempfile, shutil
    from evo import self_mirror as _sm
    _m = _sm.get_self_mirror()

    c1 = check("资源·已登记为声明源（CALIBRATION_SOURCES）", "资源" in _sm.CALIBRATION_SOURCES)
    c2 = check("资源·已配判据（CALIBRATION_JUDGED，不在盲区清单）",
               "资源" in _sm.CALIBRATION_JUDGED
               and "资源" not in [s for s in _sm.CALIBRATION_SOURCES
                                  if s not in set(_sm.CALIBRATION_JUDGED)])

    def _sig(over):
        _r = dict(_sm.CALIBRATION_CONTROL)
        _r.update(over)
        return _m._build_direction_calibration(_r, external_results=[])

    c3 = check("资源·ratio=0.95 ⇒ 安全收口",
               any("安全收口区" in s for s in _sig({"资源": {"unavailable": False, "ratio": 0.95}})))
    c4 = check("资源·ratio=0.8 端点 ⇒ 压缩准备（阈值含端点）",
               any("压缩准备区" in s for s in _sig({"资源": {"unavailable": False, "ratio": 0.8}})))
    c5 = check("资源·ratio=0.79 ⇒ 静默（负例·防恒真）",
               not any("压缩准备区" in s or "安全收口区" in s
                       for s in _sig({"资源": {"unavailable": False, "ratio": 0.79}})))
    c6 = check("资源·unavailable ⇒ 报「读数不可得」而非静默",
               any("读数不可得" in s for s in _sig({"资源": {"unavailable": True}})))

    # _collect_resources 读数契约（临时目录，不依赖生产状态文件）
    _tmp = tempfile.mkdtemp(prefix="dgen_res_")
    try:
        _mi = _sm.SelfMirror.__new__(_sm.SelfMirror)
        _mi._path = os.path.join(_tmp, "self_mirror.json")
        _r0 = _mi._collect_resources()
        c7 = check("资源·读数文件缺失 ⇒ 如实标 unavailable（不得回落默认值）",
                   _r0.get("unavailable") is True and "ratio" not in _r0, repr(_r0))
        _wf = os.path.join(_tmp, "token_budget_warn.json")
        io.open(_wf, "w", encoding="utf-8", newline="\n").write(
            json.dumps({"ratio": 1.0, "level": 3, "ratio_mb": 9.16, "ratio_tokens": 217852}))
        _r1 = _mi._collect_resources()
        c8 = check("资源·读数文件存在 ⇒ 返回真实 ratio/MB/token 并带阈值",
                   _r1.get("unavailable") is False
                   and abs(float(_r1.get("ratio", 0)) - 1.0) < 1e-9
                   and abs(float(_r1.get("转录MB", 0)) - 9.16) < 1e-6
                   and int(_r1.get("单轮token", 0)) == 217852
                   and abs(float(_r1.get("阈值", 0)) - _sm.TOKEN_PRESSURE_RATIO) < 1e-9, repr(_r1))
        io.open(_wf, "w", encoding="utf-8", newline="\n").write(
            json.dumps({"session_id": "x", "level": 1}))
        _r2 = _mi._collect_resources()
        c9 = check("资源·残文件（无 ratio）⇒ 仍标 unavailable，不伪造 0", _r2.get("unavailable") is True)
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
    return all([c1, c2, c3, c4, c5, c6, c7, c8, c9])


def test_hook_rules_telemetry():
    """[ACC-OPS-056 2026-09-25] 钩子遥测：「RULES: ?」盲区。

    病根：`$activeRules` 只在**慢路径**的一次 health 调用里填值，而快路径
    （120s 内同会话 reuse）只回放 matched_count ⇒ `var/state/dgen_status.txt` 长期写
    `RULES: ?`。该文件是「当前有几条规则在管」的**唯一**入口，写 ? 等于该遥测不存在。
    修法：谁学到真值谁写共享快照（dgen_rules_snapshot.json，仅遥测缓存、不参与裁决）；
    读不到时先读快照，仍无才退回 health 调用（最贵，放最后）。
    """
    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _hd = os.path.join(_root, "hooks")

    def _load(n):
        with io.open(os.path.join(_hd, n), "rb") as _f:
            _raw = _f.read()
        return _raw, _raw.decode("utf-8-sig")

    c1 = True
    c2 = True
    c3 = True
    c4 = True
    _detail = []
    for _n in ("diegin_pre_tool.ps1", "diegin_post_tool.ps1"):
        _raw, _t = _load(_n)
        _bom = _raw.startswith(b"\xef\xbb\xbf")
        _crlf = ("\r\n" in _t) and ("\n" not in _t.replace("\r\n", ""))
        if not (_bom and _crlf):
            c1 = False
            _detail.append("%s BOM=%s CRLF=%s" % (_n, _bom, _crlf))
        if not ("function Write-RulesSnapshot" in _t and "function Read-RulesSnapshot" in _t
                and "dgen_rules_snapshot.json" in _t):
            c2 = False
            _detail.append("%s 缺快照读写函数" % _n)
        if 'Write-DGENStatusFile -Status' not in _t or '-Rules "?"' in _t:
            c3 = False
            _detail.append("%s 状态写入仍可能传字面 ?" % _n)
    _pre = _load("diegin_pre_tool.ps1")[1]
    # 快路径缓存必须携带 winning_rule + active_rules（否则 reuse 回放不出真值）
    if not ("winning_rule=$finalRule" in _pre and "active_rules=[string]$activeRules" in _pre):
        c4 = False
        _detail.append("pre_tool 快路径缓存未携带 winning_rule/active_rules")
    # 状态写入前必须有快照兜底
    _lines = _pre.splitlines()
    _has_fb = False
    for _i, _ln in enumerate(_lines):
        if _ln.strip().startswith("Write-DGENStatusFile -Status $st"):
            _win = "\n".join(_lines[max(0, _i - 8):_i])
            _has_fb = "Read-RulesSnapshot" in _win
            break
    if not _has_fb:
        c4 = False
        _detail.append("pre_tool 末次状态写入前无快照兜底")

    c1 = check("钩子文件保持 BOM=True + CRLF", c1, "; ".join(_detail[:2]))
    c2 = check("两个钩子均定义规则数共享快照读写", c2, "; ".join(_detail[:2]))
    c3 = check("状态写入不得传字面「?」", c3, "; ".join(_detail[:2]))
    c4 = check("快路径缓存携带真值 + 状态写入前有快照兜底", c4, "; ".join(_detail[:2]))

    # 运行时观测：已跑过钩子的机器上，状态文件与快照必须给出数字而非 ?
    _sd = os.path.join(_root, "var", "state")
    _sf = os.path.join(_sd, "dgen_status.txt")
    _nf = os.path.join(_sd, "dgen_rules_snapshot.json")
    import re as _re
    if os.path.exists(_sf):
        _sftext = io.open(_sf, "r", encoding="utf-8-sig").read()
        _mt = _re.search(r"^RULES:\s*(\S+)", _sftext, _re.M)
        _rv = _mt.group(1) if _mt else ""
        c5 = check("dgen_status.txt 的 RULES 为数字（不再恒为 ?）",
                   bool(_rv) and _rv.isdigit(), "RULES=%s" % _rv)
    else:
        c5 = check("dgen_status.txt 不存在（该机未跑过钩子）⇒ 跳过运行时断言", True)
    if os.path.exists(_nf):
        try:
            _ar = str(json.loads(io.open(_nf, "r", encoding="utf-8-sig").read()).get("active_rules", ""))
        except Exception as _e:
            _ar = ""
        c6 = check("dgen_rules_snapshot.json 的 active_rules 为数字", _ar.isdigit(), "active_rules=%s" % _ar)
    else:
        c6 = check("dgen_rules_snapshot.json 不存在（该机未跑过钩子）⇒ 跳过运行时断言", True)
    return all([c1, c2, c3, c4, c5, c6])


def test_gate_stale_limit_window():
    """[ACC-OPS-058 2026-09-25 独立闸门 G1 发现] 任务「过期」上限必须考虑**执行窗口**。

    病根（实测 2026-09-25 11:3x）：`deep_review` 间隔自适应为 **6h**（高错误态势），
    而它只能在 **23:00-06:00** 内触发 ⇒ 原判据 `上限 = 2 × 6h = 12h`；
    从 23:30 起算到次日 23:00 窗口重开已过 ~23.5h ⇒ **每天 11:30 之后必然判 stale**，
    且该红灯**结构上无修复路径**（任务本来就跑不到 12h 内）——
    正是 ACC-OPS-029 那类「有闸门、无修复路径」，与 ACC-OPS-051/052 同族。
    """
    _mod = _load_mod_for_test("_dgen_gate_for_test6", "diegin_gate.py")
    _W = ("23:00", "06:00")
    c1 = check("窗口长度·23:00-06:00 跨零点 ⇒ 7.0h", abs(_mod._window_hours(_W) - 7.0) < 1e-9)
    c2 = check("窗口长度·同日窗口 01:00-02:30 ⇒ 1.5h", abs(_mod._window_hours(("01:00", "02:30")) - 1.5) < 1e-9)
    c3 = check("窗口不可解析 ⇒ 返回 None（不猜）", _mod._window_hours(("bad", "x")) is None)
    c4 = check("上限·非窗口任务保持 2×间隔（口径不变）",
               abs(_mod._stale_limit_h(6, None) - 12.0) < 1e-9
               and abs(_mod._stale_limit_h(24, None) - 48.0) < 1e-9)
    c5 = check("上限·24h 窗口任务不受改动影响（仍 48h，不放松既有判据）",
               abs(_mod._stale_limit_h(24, _W) - 48.0) < 1e-9)
    _lim = _mod._stale_limit_h(6, _W)
    c6 = check("上限·deep_review(6h, 窗口) 必须覆盖「跨夜等窗口」",
               _lim > 23.5 and abs(_lim - 24.0) < 1e-9, "上限=%.1fh" % _lim)
    c7 = check("上限·窗口不可解析 ⇒ 保守放宽到 I+24h（宁可晚报，不造假红）",
               abs(_mod._stale_limit_h(6, ("bad", "x")) - 30.0) < 1e-9)
    c8 = check("上限·真正故障仍判红（漏掉一整晚 ≈ 41h > 上限）", 41.0 > _lim, "上限=%.1fh" % _lim)
    return all([c1, c2, c3, c4, c5, c6, c7, c8])


def test_self_mirror_storage_budget():
    """[ACC-OPS-059 2026-09-25] 存储必须进判据面，且判据只能锚在**增长**上。

    病根：运行体实测 **32.5MB / 420 文件**，审计日志一族占约 **70%**（22.9MB），
    而此前**没有任何一处**把存储纳入判据面 ⇒ P2-5 长期悬空、全靠人偶尔 `ls` 一眼。
    纪律：总量是**单调量**（只增不减）⇒ 拿它作阈值会恒真（越过后永不回落），
    只能用「近 7 天净增」这个**差分窗口量**；历史跨度不足时**不出信号**（收敛中），
    防"没数据即报警"的恒红。
    """
    import tempfile, shutil, time as _time
    from evo import self_mirror as _sm
    _m = _sm.get_self_mirror()

    c1 = check("存储·已登记为声明源", "存储" in _sm.CALIBRATION_SOURCES)
    c2 = check("存储·已配判据（不在盲区清单）",
               "存储" in _sm.CALIBRATION_JUDGED
               and "存储" not in [s for s in _sm.CALIBRATION_SOURCES
                                  if s not in set(_sm.CALIBRATION_JUDGED)])

    def _sig(over):
        _r = dict(_sm.CALIBRATION_CONTROL)
        _r.update(over)
        return _m._build_direction_calibration(_r, external_results=[])

    c3 = check("存储·周净增 40MB ⇒ 产出「建议分级」",
               any("建议分级" in s for s in _sig({"存储": {"unavailable": False, "增长可得": True,
                                                          "近7天净增MB": 40.0, "陈旧副本MB": 0.0}})))
    c4 = check("存储·陈旧副本 12MB ⇒ 产出（可安全清理量）",
               any("陈旧副本" in s for s in _sig({"存储": {"unavailable": False, "增长可得": True,
                                                          "近7天净增MB": 1.0, "陈旧副本MB": 12.0}})))
    c5 = check("存储·周净增 4MB ⇒ 静默（负例·防恒真）",
               not any("存储" in s for s in _sig({"存储": {"unavailable": False, "增长可得": True,
                                                          "近7天净增MB": 4.0, "陈旧副本MB": 0.5}})))
    c6 = check("存储·历史跨度不足 ⇒ 静默（负例·收敛中，不因无数据报警）",
               not any("存储" in s for s in _sig({"存储": {"unavailable": False, "增长可得": False,
                                                          "近7天净增MB": 0.0, "陈旧副本MB": 0.0}})))
    c7 = check("存储·读数不可得 ⇒ 报盲区而非静默",
               any("尺寸读数不可得" in s for s in _sig({"存储": {"unavailable": True}})))

    # _collect_storage 契约（临时运行体，不依赖生产状态；含 mtime 造龄）
    _tmp = tempfile.mkdtemp(prefix="dgen_sto_")
    try:
        _sd = os.path.join(_tmp, "var", "state")
        os.makedirs(_sd)
        _mi = _sm.SelfMirror.__new__(_sm.SelfMirror)
        _mi._path = os.path.join(_sd, "self_mirror.json")
        os.makedirs(os.path.join(_tmp, "var", "logs"))
        io.open(os.path.join(_tmp, "var", "logs", "a.log"), "w", encoding="utf-8").write("x" * 2048)
        _bak = os.path.join(_tmp, "var", "logs", "old.json.bak_20250101")
        io.open(_bak, "w", encoding="utf-8").write("y" * 4096)
        _old = _time.time() - 40 * 86400
        os.utime(_bak, (_old, _old))
        _r = _mi._collect_storage()
        c8 = check("存储读数·运行体根取 <root>（不是 <root>/var）",
                   _r.get("unavailable") is False and _r.get("分桶MB", {}).get("var", 0) > 0,
                   repr(_r.get("分桶MB")))
        _e4k = round(4096 / 1048576.0, 3)   # 读数按 3 位小数落盘，容差按同精度比
        c9 = check("存储读数·陈旧副本按 mtime 造龄识别（40 天前的 .bak）",
                   abs(float(_r.get("陈旧副本MB") or 0) - _e4k) < 1e-9, repr(_r.get("陈旧副本MB")))
        c10 = check("存储读数·活跃日志不计入冷存",
                    abs(float(_r.get("冷存MB") or 0) - _e4k) < 1e-9, repr(_r.get("冷存MB")))
        c11 = check("存储读数·首次运行标「增长不可得」（历史仅 1 天，不假装有增长）",
                   _r.get("增长可得") is False and _r.get("近7天净增MB") is None)
        c12 = check("存储读数·历史环已落盘且含今日",
                   os.path.exists(os.path.join(_sd, "storage_size_history.json")))
        # 第 10 天：伪造历史基线 ⇒ 增长可得，且净增 = 今日 − 基线
        io.open(os.path.join(_sd, "storage_size_history.json"), "w", encoding="utf-8", newline="\n").write(
            json.dumps({"2026-01-01": {"total_mb": 10.0}}))
        _r2 = _mi._collect_storage()
        _exp = round(float(_r2.get("总MB")) - 10.0, 3)
        c13 = check("存储读数·历史跨度足够 ⇒ 增长可得且为「今日 − 基线」",
                   _r2.get("增长可得") is True
                   and abs(float(_r2.get("近7天净增MB")) - _exp) < 1e-6,
                   "净增=%s 期望=%s" % (_r2.get("近7天净增MB"), _exp))
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
    return all([c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13])


def test_gate_external_audit_freshness():
    """[ACC-OPS-061 2026-09-25] G6：凡宣告稳定，必须有新鲜的外部绿灯。

    G1-G5 的真值**全在迭进自己的机器上**（cron 状态 / 测试 / 自照镜 / 文档 / 台账）——
    它们能证明「迭进按自己的设计在跑」，证明不了**设计本身对不对**。
    手册 §5.2 ④ 早已要求「双来源绿灯」（内部 × 外部），但**外部那一半从来没落成可判的量**，
    实际执行全靠人记得 ⇒ 唯一没有任何闸门看着的判据。

    为什么是**回执制**：`better-harness` 的 SKILL 明确写着
    「Never assume or search a conventional path」（不承诺固定输出路径）——
    假装能自动读到，只会造一个**静默失效**的判据。故由执行者显式记回执，G6 判其新鲜度与结论。
    """
    import datetime as _dt
    _mod = _load_mod_for_test("_dgen_gate_for_test7", "diegin_gate.py")
    _J = _mod._judge_external_receipt
    _now = _dt.datetime(2026, 9, 25, 12, 0, 0)
    _fresh = _now - _dt.timedelta(days=3)
    _old = _now - _dt.timedelta(days=40)
    _cp, _cur = 970, 1000
    _base = {"ts": _fresh.isoformat(), "verdict": "ok", "blocking": 0,
             "checkpoint_count": _cp}

    c1 = check("G6·无回执 ⇒ missing 判红（从未做过外部审计）",
               _J(None, now=_now, current_checkpoint=_cur)[1] == "missing"
               and _J(None, now=_now, current_checkpoint=_cur)[0] is False)
    c2 = check("G6·回执字段非法 ⇒ malformed（不得跳过当通过）",
               _J(dict(_base, ts=""), now=_now, current_checkpoint=_cur)[1] == "malformed"
               and _J(dict(_base, verdict="weird"), now=_now,
                      current_checkpoint=_cur)[1] == "malformed"
               and _J(dict(_base, blocking=-1), now=_now,
                      current_checkpoint=_cur)[1] == "malformed")
    c3 = check("G6·ts 非法/缺检查点 ⇒ malformed（检查点是新鲜度真源）",
               _J(dict(_base, ts="2026-13-99"), now=_now,
                  current_checkpoint=_cur)[1] == "malformed"
               and _J({k: v for k, v in _base.items() if k != "checkpoint_count"},
                      now=_now, current_checkpoint=_cur)[1] == "checkpoint_missing")
    c4 = check("G6·超过 30 个检查点 ⇒ stale（并指出需重跑）",
               _J(dict(_base, checkpoint_count=969), now=_now,
                  current_checkpoint=_cur)[1] == "stale"
               and "better-harness" in _J(
                   dict(_base, checkpoint_count=969), now=_now,
                   current_checkpoint=_cur)[2])
    c5 = check("G6·结论为红 ⇒ red（verdict=fail）",
               _J(dict(_base, verdict="fail"), now=_now,
                  current_checkpoint=_cur)[1] == "red")
    c6 = check("G6·结论为红 ⇒ red（仍有未解决阻断级发现）",
               _J(dict(_base, verdict="findings", blocking=2), now=_now,
                  current_checkpoint=_cur)[1] == "red")
    c7 = check("G6·新鲜且绿 ⇒ ok（verdict=ok）",
               _J(_base, now=_now, current_checkpoint=_cur)[:2] == (True, "ok"))
    c8 = check("G6·findings 但零阻断 ⇒ 视为绿（外部审计允许非阻断发现）",
               _J(dict(_base, verdict="findings"), now=_now,
                  current_checkpoint=_cur)[:2] == (True, "ok"))
    c9 = check("G6·检查点窗口可配（人为动作给足窗口）",
               _J(dict(_base, checkpoint_count=930), now=_now,
                  current_checkpoint=_cur, max_age_checkpoints=90)[:2]
               == (True, "ok"))
    c10 = check("G6·恰好 30 个检查点 ⇒ 通过（端点含）",
                _J(dict(_base, checkpoint_count=970), now=_now,
                   current_checkpoint=_cur, max_age_checkpoints=30)[:2]
                == (True, "ok"))
    _tzts = (_now - _dt.timedelta(days=1)).astimezone().isoformat()
    c11 = check("G6·带时区偏移的 ts 仍可解析（不参与新鲜度分母）",
                "T" in _tzts and (_tzts.endswith("+08:00") or _tzts.endswith("Z"))
                and _J(dict(_base, ts=_tzts), now=_now,
                       current_checkpoint=_cur)[1] == "ok", _tzts)
    c12 = check("G6·已注册进 GATES", "g6" in _mod.GATES)
    import re as _re
    _src = io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "diegin_gate.py"),
                   encoding="utf-8").read()
    _m = _re.search(r'if _which == "all":\s*\n\s*_sel = \[([^\]]+)\]', _src)
    c13 = check("G6·all 的选取列表里确实有 g6（防「注册了但从不跑」）",
                bool(_m) and "g6" in _m.group(1), _m.group(1) if _m else "未匹配到 _sel")
    _target = "sha256:" + "a" * 64
    c14 = check("G6·缺 target_fingerprint ⇒ target_missing",
                _J(_base, now=_now, current_checkpoint=_cur,
                   expected_target=_target)[1] == "target_missing")
    c15 = check("G6·目标不一致 ⇒ target_mismatch",
                _J(dict(_base, target_fingerprint="sha256:" + "b" * 64),
                   now=_now, current_checkpoint=_cur,
                   expected_target=_target)[1] == "target_mismatch")
    c16 = check("G6·目标一致且绿 ⇒ ok",
                _J(dict(_base, target_fingerprint=_target),
                   now=_now, current_checkpoint=_cur,
                   expected_target=_target)[:2] == (True, "ok"))
    return all([
        c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13,
        c14, c15, c16,
    ])


def test_gate_g1_round_path_runs():
    """[ACC-OPS-092 2026-10-11 零定时器终态] G1 的**轮次分支**必须真的能跑到底，
    且三种出口各自可判（防「被早退分支掩盖的坏路径」与「留空当通过」）。

    前身 `test_gate_g1_density_path_runs`（ACC-OPS-062 2026-09-25）钉的是**小时口径**的密度分支
    （`density[*]`/`stale[*]`）：当时 `_designed_s` 被删而判据仍引用它 ⇒ NameError，只因前置
    `len(_tss) < 2 ⇒ continue` 的早退在样本不足时**根本走不到**才潜伏下来，且一炸就是整条 G1
    （异常被兜底捕获 ⇒ untrusted，其余判据全丢）。**同一纪律**在本轮承接：调度判据已改
    **轮次口径**，本用例把三个出口各喂一次样本 —— ① 有轮次刻度 ⇒ `rounds[*]`（必为 bool 且带
    detail）；② 手动/按需任务 ⇒ `timing[*]` skipped（不进分母）；③ 无任何声明 ⇒ `timing[*]`
    **untrusted**（缺依赖不得当绿，也不回落到已作废的小时口径），并抬升整条闸门为 untrusted。
    """
    import types as _types
    import datetime as _dt
    import tempfile, shutil
    _mod = _load_mod_for_test("_dgen_gate_for_test8", "diegin_gate.py")
    _now = _dt.datetime(2026, 9, 25, 12, 0, 0)
    _tmpx = tempfile.mkdtemp(prefix="dgen_roundpath_")

    _jobs = {"health_report": {}, "sync_guard": {}, "custom_job": {}}
    _decl = {"due_rounds": {"health_report": 10},
             "manual_only": ("sync_guard",),
             "round_now": 1000,
             "last_run_round": {"health_report": 995}}
    _stub = _types.SimpleNamespace(
        JOBS=_jobs, _read_config=lambda: {},
        _load_state=lambda: {"last_run": {}, "history": [], "failures": [], "runs": {}})
    _wd = {"last": _now.isoformat(), "next": _now.isoformat(), "result": 0,
           "missed": 0, "rep": "PT30M"}
    _ps = os.path.join(_tmpx, "fake_doc_truth.ps1")
    io.open(_ps, "w", encoding="utf-8-sig").write("exit 0\n")
    _mod.CRON_STATE = os.path.join(_tmpx, "cron_state.json")
    io.open(_mod.CRON_STATE, "w", encoding="utf-8").write(
        json.dumps({"last_run": {}, "history": [], "failures": {}, "runs": {},
                    "last_run_round": _decl["last_run_round"]}))
    _ol = (_mod._load_cron_module, _mod.BASELINE, _mod._read_os_schedule,
           _mod.CRON_STATE, _mod._load_due_declarations, _mod.DOC_TRUTH_PS)
    try:
        _mod._load_cron_module = lambda: _stub
        _mod.BASELINE = os.path.join(_tmpx, "_no_baseline.json")
        _mod._read_os_schedule = lambda n="DGEN-Cron-Batch": (None if n == "DGEN-Cron-Batch" else _wd)
        _mod._load_due_declarations = lambda: _decl
        _mod.DOC_TRUTH_PS = _ps
        try:
            _r = _mod.gate_g1(now=_now)
            _decl_future = dict(_decl)
            _decl_future["last_run_round"] = {"health_report": 1005}
            _mod._load_due_declarations = lambda: _decl_future
            _r_future = _mod.gate_g1(now=_now)
            _err = ""
        except Exception as _e:
            _r, _r_future, _err = None, None, "%s: %s" % (type(_e).__name__, _e)
    finally:
        (_mod._load_cron_module, _mod.BASELINE, _mod._read_os_schedule,
         _mod.CRON_STATE, _mod._load_due_declarations, _mod.DOC_TRUTH_PS) = _ol
        shutil.rmtree(_tmpx, ignore_errors=True)

    c1 = check("G1·轮次分支喂足样本后不得抛异常（防坏路径被早退掩盖）", not _err, _err)
    _m = {x["id"]: x for x in (_r or {}).get("checks", [])}
    _mf = {x["id"]: x for x in (_r_future or {}).get("checks", [])}
    c2 = check("G1·正常轮次可判；last_run_round 在未来时不得把负数差当新鲜",
               _m.get("rounds[health_report]", {}).get("ok") is True
               and bool(_m.get("rounds[health_report]", {}).get("detail"))
               and _mf.get("rounds[health_report]", {}).get("ok") is False
               and _mf.get("rounds[health_report]", {}).get("untrusted") is True,
               "normal=%r future=%r" % (
                   _m.get("rounds[health_report]", {}).get("ok"),
                   _mf.get("rounds[health_report]", {})))
    c3 = check("G1·手动/按需任务 ⇒ timing[*] skipped（未判，不进分母）",
               _m.get("timing[sync_guard]", {}).get("skipped") is True
               and "不构成通过" in _m.get("timing[sync_guard]", {}).get("detail", ""))
    c4 = check("G1·无任何声明的任务 ⇒ timing[*] untrusted（缺依赖不得当绿）",
               _m.get("timing[custom_job]", {}).get("untrusted") is True
               and _m.get("timing[custom_job]", {}).get("ok") is False
               and "density[custom_job]" not in _m and "stale[custom_job]" not in _m)
    c5 = check("G1·存在不可判判据 ⇒ 整条闸门 untrusted（外部读到「不可信」而非「判红」）",
               (_r or {}).get("verdict") == _mod.VERDICT_UNTRUSTED, str((_r or {}).get("verdict")))
    return all([c1, c2, c3, c4, c5])


def test_gate_g1_dependency_readable():
    """[ACC-OPS-065 2026-09-25 · 审计覆盖表 GAP-01 首查发现] 真源缺失必须判「不可判」，不得误红。

    病根：`diegin_cron._load_state()` 在文件缺失时**返回空默认值**
    ⇒ 闸门**分不清**「真源缺失（不可判）」与「真源在、任务从未执行（真红）」。
    实测（**修前**）：运行体 G1 = `18/18`，同一份代码在源码库 = `11/18`：
      源码库没有 `var/state/cron_state.json` ⇒ 7 条 `stale[*]` 报「无 last_run（从未执行）」⇒ **误红**；
      而**同一份缺失的真源**上，7 条 `density[*]` 又因 `len(_tss) < 2` 早退 ⇒ **假绿**。
      一半判红、一半判绿 —— 两边都不是「不可判」。同一份代码给出相反结论 ⇒ 闸门结论不可从存档复现。

    本模块头纪律 3 明文：「缺依赖必须判不可信（exit 2），不得跳过当通过」。
    真源缺失**就是**缺依赖。而「文件在、last_run 为空」是本机真的没跑过 ⇒ 仍须**真红**（不得一并放过）。
    """
    import types as _types
    import datetime as _dt
    import tempfile, shutil
    _mod = _load_mod_for_test("_dgen_gate_for_test9", "diegin_gate.py")
    _now = _dt.datetime(2026, 9, 25, 12, 0, 0)

    _jobs = {"health_report": {}}
    _stub = _types.SimpleNamespace(
        JOBS=_jobs, _read_config=lambda: {},
        _load_state=lambda: {"last_run": {}, "history": [], "failures": [], "runs": {}})

    _tmp = tempfile.mkdtemp(prefix="dgen_gap01_")
    # [ACC-OPS-092] doc_truth 桩：本轮判的是「真源缺失/在但空」，不得让 doc_truth 的 rc=2
    #   （源库无解释器）把整条 G1 抬成 untrusted 而掩盖「真红」。
    _ps = os.path.join(_tmp, "fake_doc_truth.ps1")
    io.open(_ps, "w", encoding="utf-8-sig").write("exit 0\n")
    _ol = (_mod._load_cron_module, _mod.CRON_STATE, _mod.BASELINE,
           _mod._read_os_schedule, _mod.STATE, _mod._load_due_declarations,
           _mod.DOC_TRUTH_PS)
    try:
        _mod._load_cron_module = lambda: _stub
        _mod.DOC_TRUTH_PS = _ps
        _mod._read_os_schedule = lambda n="DGEN-Cron-Batch": None
        # [整改 4.1] 本用例判的是「真源缺失/不可解析 ⇒ untrusted；在但空 ⇒ 真红」。
        # [ACC-OPS-092 2026-10-11] 「真红」的出口现为**轮次口径**：声明表可读 + 该任务在
        #   last_run_round 里无记录 ⇒ rounds[name] 判红（时间口径的密/陈旧分支已随零定时器终态删除）。
        _mod._load_due_declarations = lambda: {"due_rounds": {"health_report": 10},
                                               "manual_only": (),
                                               "round_now": 1000, "last_run_round": {}}
        _mod.BASELINE = os.path.join(_tmp, "_no_baseline.json")
        _mod.STATE = _tmp

        # ① 真源缺失 ⇒ untrusted（不可判），且 exit 语义为 2
        _mod.CRON_STATE = os.path.join(_tmp, "_absent.json")
        _r1 = _mod.gate_g1(now=_now)

        # ② 真源不可解析 ⇒ untrusted
        _mod.CRON_STATE = os.path.join(_tmp, "broken.json")
        io.open(_mod.CRON_STATE, "w", encoding="utf-8").write("{ not json")
        _r2 = _mod.gate_g1(now=_now)

        # ③ 真源在、可解析、但任务从未执行 ⇒ **真红**（不得被 ① 一并放过）
        _mod.CRON_STATE = os.path.join(_tmp, "ok_empty.json")
        io.open(_mod.CRON_STATE, "w", encoding="utf-8").write(
            json.dumps({"last_run": {}, "history": [], "failures": {}, "runs": {}}))
        _r3 = _mod.gate_g1(now=_now)
    finally:
        (_mod._load_cron_module, _mod.CRON_STATE, _mod.BASELINE,
         _mod._read_os_schedule, _mod.STATE, _mod._load_due_declarations,
         _mod.DOC_TRUTH_PS) = _ol
        shutil.rmtree(_tmp, ignore_errors=True)

    _U = _mod.VERDICT_UNTRUSTED
    c1 = check("G1·真源缺失 ⇒ untrusted（不可判，而非 fail 误红）", _r1.get("verdict") == _U,
               str(_r1.get("verdict")))
    c2 = check("G1·真源缺失时理由写明「不可判」且不谎报判据结论",
               "不可判" in (_r1.get("reason") or "") and not _r1.get("summary"))
    c3 = check("G1·缺依赖的走向与模块头纪律 3 一致（不是「跳过当通过」）",
               _r1.get("verdict") != _mod.VERDICT_OK)
    c4 = check("G1·真源不可解析 ⇒ untrusted", _r2.get("verdict") == _U, str(_r2.get("verdict")))
    c5 = check("G1·真源在但从未执行 ⇒ 仍判 fail（真红不得被放过）",
               _r3.get("verdict") == _mod.VERDICT_FAIL, str(_r3.get("verdict")))
    c6 = check("G1·真源可读性本身是一条可见判据（不只藏在 reason 里）",
               any(x.get("id") == "cron_state_readable" for x in (_r1.get("checks") or []))
               and all(x.get("id") == "cron_state_readable" and x.get("ok") is False
                       for x in (_r1.get("checks") or [])))
    return all([c1, c2, c3, c4, c5, c6])


def test_gate_g1_skipped_not_pass():
    """[ACC-OPS-065] 「未判」的判据**不得计入通过数**（跳过 ≠ 通过）。

    病根：判据在样本不足时返回 ok=True，与**真通过不可区分** —— 这正是「跳过当通过」，
    也是 ACC-OPS-062「样本不足先跳过，掩盖它后面的代码路径」的同族病：外部只看到一片绿，
    看不出这一项**根本没判**。

    修法：显式 `skipped=True`；计数口径把跳过项**同时**从分子与分母里剔除、并单列在 summary。
    反例保护：若全部判据都被跳过 ⇒ 整条闸门 untrusted（什么都没判，不得当绿）。

    [ACC-OPS-092 2026-10-11 零定时器终态] 跳过项的来源已收敛为**手动/按需任务**
      （`due_tasks.MANUAL_ONLY`）；而「全部跳过」在 `gate_g1` 内**已不可达**（结构性判据
      cron_state_readable / config_parses / os_task / watchdog / round_driver /
      doc_truth_consistent 永不 skipped）⇒ 该保证改用纯函数 `_verdict_from_checks` 直接钉住
      （否则它成了一条**没有用例走到的路径** = 没人看守的路径，ACC-OPS-062 同族）。
    """
    import types as _types
    import datetime as _dt
    import tempfile, shutil
    _mod = _load_mod_for_test("_dgen_gate_for_test10", "diegin_gate.py")
    _now = _dt.datetime(2026, 9, 25, 12, 0, 0)

    _jobs = {"sync_guard": {}, "proc_audit": {}}
    _decl = {"due_rounds": {}, "manual_only": ("sync_guard", "proc_audit"),
             "round_now": 1000, "last_run_round": {}}
    _stub = _types.SimpleNamespace(
        JOBS=_jobs, _read_config=lambda: {},
        _load_state=lambda: {"last_run": {}, "history": [], "failures": [], "runs": {}})
    _wd = {"last": (_now - _dt.timedelta(minutes=5)).isoformat(), "next": _now.isoformat(),
           "result": 0, "missed": 0, "rep": "PT30M"}

    _tmp = tempfile.mkdtemp(prefix="dgen_gap01b_")
    _ps = os.path.join(_tmp, "fake_doc_truth.ps1")
    io.open(_ps, "w", encoding="utf-8-sig").write("exit 0\n")
    _mod.CRON_STATE = os.path.join(_tmp, "cron_state.json")
    io.open(_mod.CRON_STATE, "w", encoding="utf-8").write(
        json.dumps({"last_run": {}, "history": [], "failures": {}, "runs": {}}))
    _ol = (_mod._load_cron_module, _mod.BASELINE, _mod._read_os_schedule,
           _mod._load_due_declarations, _mod.DOC_TRUTH_PS)
    try:
        _mod._load_cron_module = lambda: _stub
        _mod.BASELINE = os.path.join(_tmp, "_no_baseline.json")
        # 驱动任务不在位 = 零定时器终态；外部观察者在位 = 唯一登记的结构性例外
        _mod._read_os_schedule = lambda n="DGEN-Cron-Batch": (None if n == "DGEN-Cron-Batch" else _wd)
        _mod.DOC_TRUTH_PS = _ps
        _mod._load_due_declarations = lambda: _decl
        _r = _mod.gate_g1(now=_now)
    finally:
        (_mod._load_cron_module, _mod.BASELINE, _mod._read_os_schedule,
         _mod._load_due_declarations, _mod.DOC_TRUTH_PS) = _ol
        shutil.rmtree(_tmp, ignore_errors=True)

    _ch = _r.get("checks") or []
    _sk = [x for x in _ch if x.get("skipped")]
    _jd = [x for x in _ch if not x.get("skipped")]

    c1 = check("G1·手动/按需任务的判据确实被走到且标记 skipped（≥2 条）", len(_sk) >= 2,
               "skipped=%d" % len(_sk))
    c2 = check("G1·skipped 只落在 timing[*] 上（不误标其它判据）",
               len(_sk) == 2 and all(x["id"].startswith("timing[") for x in _sk),
               ",".join(x["id"] for x in _sk))
    c3 = check("G1·跳过项**不进入分母**（跳过 ≠ 通过）",
               ("%d/%d 项通过" % (len(_jd) - len([x for x in _jd if not x["ok"]]), len(_jd))
                in (_r.get("summary") or "")), _r.get("summary"))
    c4 = check("G1·summary 单列未判项数（外部看得出「这一项没判」）",
               ("另有 %d 项未判" % len(_sk)) in (_r.get("summary") or ""), _r.get("summary"))
    c5 = check("G1·跳过项的可读文本写明「本项不构成通过」（人不被绿字骗）",
               all("不构成通过" in (x.get("detail") or "") for x in _sk))
    # 反例：全部判据都被跳过 ⇒ untrusted（哪怕它们 ok=True）—— 纯函数直接钉住
    _r2 = _mod._verdict_from_checks("G1", [{"id": "timing[a]", "ok": True, "skipped": True},
                                          {"id": "timing[b]", "ok": True, "skipped": True}])
    c6 = check("G1·全部判据被跳过 ⇒ untrusted（不得整条闸门当绿）",
               _r2.get("verdict") == _mod.VERDICT_UNTRUSTED, str(_r2.get("verdict")))
    return all([c1, c2, c3, c4, c5, c6])


def test_gate_g1_doc_truth():
    """[2026-10-06 W2] G1·C0b `doc_truth_consistent`：真源校验器三态必须接对。

    判据：`真源校验.py` 的 rc —— 0=一致 / 1=漂移 / 2=不可判。
    接线要求（§3.24 纪律 3「缺依赖即 untrusted，不得跳过当通过」）：
      rc=0 ⇒ 该判据通过（一致不得判红）；
      rc=1 ⇒ 该判据判红（漂移 fail-closed，真源改了必须拦得住）；
      rc=2（缺依赖）+ 入口不存在 ⇒ **整条闸门 untrusted**，不得只落在一个 ok=False
        的条目里 —— 外部读到的必须是「G1 不可信」而非「G1 判红」，两者修复路径
        不同（前者修依赖，后者修文档）。同族病：ACC-OPS-062「跳过当通过」。
    """
    import types as _types
    import datetime as _dt
    import tempfile, shutil
    _mod = _load_mod_for_test("_dgen_gate_for_test_dt", "diegin_gate.py")
    _now = _dt.datetime(2026, 10, 6, 12, 0, 0)
    _jobs = {"health_report": {}}
    _last = {"health_report": (_now - _dt.timedelta(hours=1)).isoformat()}
    _stub = _types.SimpleNamespace(
        JOBS=_jobs, _read_config=lambda: {},
        _load_state=lambda: {"last_run": _last, "history": [], "failures": [], "runs": {},
                             "last_run_round": {"health_report": 999}})
    _os_ok = {"last": (_now - _dt.timedelta(hours=1)).isoformat(),
              "next": _now.isoformat(), "result": 0, "missed": 0, "rep": "PT30M"}

    _tmp = tempfile.mkdtemp(prefix="dgen_doctruth_")
    # [ACC-OPS-092] 轮次口径把 BASE 当根读 config.toml / var\state\self_mirror.json / hooks\
    #   （round_tick、round_driver）⇒ 给一个自足的最小 BASE，免得宿主差异把 doc_truth 三态
    #   的结论搅成 untrusted。
    os.makedirs(os.path.join(_tmp, "config"))
    os.makedirs(os.path.join(_tmp, "hooks"))
    os.makedirs(os.path.join(_tmp, "var", "state"))
    shutil.copyfile(os.path.join(_mod.BASE, "config", "config.toml"),
                    os.path.join(_tmp, "config", "config.toml"))
    for _h in ("diegin_session_start.ps1", "diegin_pre_reply.ps1"):
        shutil.copyfile(os.path.join(_mod.BASE, "hooks", _h), os.path.join(_tmp, "hooks", _h))
    io.open(os.path.join(_tmp, "var", "state", "self_mirror.json"), "w", encoding="utf-8").write(
        json.dumps({"round": 1234}))
    _cs = os.path.join(_tmp, "cron_state.json")
    io.open(_cs, "w", encoding="utf-8").write(
        json.dumps({"last_run": _last, "history": [], "failures": {}, "runs": {}}))
    _ps = os.path.join(_tmp, "fake_doc_truth.ps1")
    _ol = (_mod._load_cron_module, _mod.CRON_STATE, _mod.BASELINE,
           _mod._read_os_schedule, _mod.STATE, _mod.DOC_TRUTH_PS,
           _mod._load_due_declarations, _mod.BASE)

    def _mk(rc):
        # gate 用 `powershell.exe -File` 调它，故落一个 rc 可控、输出干净的假包装
        io.open(_ps, "w", encoding="utf-8-sig").write("exit %d\n" % rc)
        return _ps

    def _run(path):
        _mod.DOC_TRUTH_PS = path
        return _mod.gate_g1(now=_now)

    try:
        _mod._load_cron_module = lambda: _stub
        _mod._read_os_schedule = lambda n="DGEN-Cron-Batch": (None if n == "DGEN-Cron-Batch" else _os_ok)
        # [整改 4.1] 本用例判的是 doc_truth 判据三态（rc=0/1/2 + 入口缺失）。
        # [ACC-OPS-092] 任务项走**轮次口径**（避免 untrusted 分支掩盖 doc_truth 结论）。
        _mod._load_due_declarations = lambda: {"due_rounds": {"health_report": 10},
                                               "manual_only": (),
                                               "round_now": 1000,
                                               "last_run_round": {"health_report": 999}}
        _mod.BASELINE = os.path.join(_tmp, "_no_baseline.json")
        _mod.STATE = _tmp
        _mod.BASE = _tmp
        _mod.CRON_STATE = _cs
        _r0 = _run(_mk(0))
        _r1 = _run(_mk(1))
        _r2 = _run(_mk(2))
        _r3 = _run(os.path.join(_tmp, "_absent.ps1"))
    finally:
        (_mod._load_cron_module, _mod.CRON_STATE, _mod.BASELINE,
         _mod._read_os_schedule, _mod.STATE, _mod.DOC_TRUTH_PS,
         _mod._load_due_declarations, _mod.BASE) = _ol
        shutil.rmtree(_tmp, ignore_errors=True)

    def _dtc(r):
        return [x for x in (r.get("checks") or []) if x.get("id") == "doc_truth_consistent"]

    _c0, _c1, _c2, _c3 = _dtc(_r0), _dtc(_r1), _dtc(_r2), _dtc(_r3)
    c1 = check("G1·`doc_truth_consistent` 已注册进 G1（防「接线了但没跑」）",
               len(_c0) == 1, "命中 %d 条" % len(_c0))
    c2 = check("G1·rc=0 ⇒ 该判据通过（真源一致不得判红）",
               bool(_c0) and _c0[0].get("ok") is True and _r0.get("verdict") == _mod.VERDICT_OK,
               "%s / %s" % (bool(_c0) and _c0[0].get("ok"), _r0.get("verdict")))
    c3 = check("G1·rc=1 ⇒ 该判据判红（漂移 fail-closed）",
               bool(_c1) and _c1[0].get("ok") is False and _r1.get("verdict") == _mod.VERDICT_FAIL,
               "%s / %s" % (bool(_c1) and _c1[0].get("ok"), _r1.get("verdict")))
    c4 = check("G1·rc=2（不可判）⇒ **整条闸门 untrusted**，不得当绿",
               _r2.get("verdict") == _mod.VERDICT_UNTRUSTED
               and bool(_c2) and _c2[0].get("untrusted") is True and _c2[0].get("ok") is False,
               "%s / untrusted=%s" % (_r2.get("verdict"), bool(_c2) and _c2[0].get("untrusted")))
    c5 = check("G1·校验入口缺失 ⇒ 同样 untrusted（缺依赖不得当通过）",
               _r3.get("verdict") == _mod.VERDICT_UNTRUSTED
               and bool(_c3) and _c3[0].get("untrusted") is True,
               "%s / untrusted=%s" % (_r3.get("verdict"), bool(_c3) and _c3[0].get("untrusted")))
    return all([c1, c2, c3, c4, c5])


def test_gate_g4_readme_count():
    """[ACC-OPS-066 2026-09-25 · 审计覆盖表 GAP-03] README 的发布断言计数必须有看门人。

    病根：G4 的旧判据只锚在**手册 §十二 那一行**（源码注释明写「不扫全文」），
    而 README 里同样写着「预期输出：结果: N/N 通过」——
    审计覆盖表实测：`README.md` L158/L187、`README.en.md` L149/L178 **不在任何判据内**
    ⇒ README 长期停在 `32/32`（真值 297）而**无一处判红**。文档从此会骗下一个会话。

    锚点纪律：只认**现在时的发布断言**（两条结构锚），不认带日期的历史记录 ——
    README 里合法地存着「质量基线 v3.9.10（2026-08-21 实测）… test_all 32/32 通过」这类**史料**，
    用日期启发式去排雷反而会掩盖真漂移；用结构锚则天然豁免。
    锚点整个消失也判红：「锚丢失」与「计数漂移」同责（都在让判据变成空壳）。
    """
    import tempfile, shutil, datetime
    _mod = _load_mod_for_test("_dgen_gate_for_test11", "diegin_gate.py")
    _tmp = tempfile.mkdtemp(prefix="dgen_gap03_")
    _sd = os.path.join(_tmp, "var", "state")
    os.makedirs(_sd)
    _target = {
        "target_fingerprint": "sha256:" + "1" * 64,
        "code_fingerprint": "sha256:" + "2" * 64,
        "rules_fingerprint": "sha256:" + "3" * 64,
    }
    _checkpoint = _mod._runtime_checkpoint_count()
    io.open(os.path.join(_sd, "gate_last_suite.json"), "w", encoding="utf-8").write(
        json.dumps({"schema": "dgen-suite-evidence/v2",
                    "ts": datetime.datetime.now().astimezone().isoformat(),
                    "target_fingerprint": _target["target_fingerprint"],
                    "code_fingerprint": _target["code_fingerprint"],
                    "rules_fingerprint": _target["rules_fingerprint"],
                    "target_stable": True,
                    "passed": 297, "failed": 0, "total": 297,
                    "forced_hint_passed": 297, "forced_hint_failed": 0,
                    "forced_hint_failed_names": [], "names_differ": False,
                    "normal_passed": 297, "normal_failed": 0,
                    "normal_returncode": 0, "forced_hint_returncode": 0,
                    "checkpoint_count": _checkpoint}))
    # 夹具：手册桩必须同时满足 C1（§14.2/§14.3 台账段）与 C2（§十二 test_all 行）——
    #   否则 C2 会因「文档未声明计数」判红，把 C3 的结论淹没（本测试只想隔离 C3）。
    _man = os.path.join(_tmp, "manual.txt")
    io.open(_man, "w", encoding="utf-8").write(
        "# 手册（测试桩）\n\n"
        "### 14.2 文档有、运行未实现\n\n"
        "| 机制 | 运行现状 |\n|:---|:---|\n\n"
        "### 14.3 运行有、文档未写\n\n"
        "## 二、配置参数速查\n\n"
        "| 参数 | 默认值 | 关联系统 | 影响范围 | 可配置建议 |\n"
        "|:---|:---:|:---|:---|:---|\n"
        # [ACC-OPS-072] 桩也必须满足 C4（§二 纸面条款带标记），否则 C4 判红会淹没 C3 的结论
        + "".join("| **%s** | <0.5（**L0 条款·运行未实现**，见 §十四） | 迭进 | 测试 | — |\n"
                  % _n for _n in _mod.PAPER_CLAUSE_ROWS)
        # [ACC-OPS-077] 第二档标记的行同样必须在桩里满足，否则 C4 判红会淹没 C3 的结论
        + "".join("| **%s** | <0.5（**L0 条款·运行仅部分实现**，见 §十四） | 迭进 | 测试 | — |\n"
                  % _n for _n in _mod.PARTIAL_CLAUSE_ROWS)
        + "## 十二、工具清单\n\n"
        "| 工具 | 路径 | 版本 | 运行环境 | 依赖 | 退出码 | 用途 |\n"
        "|:---|:---|:---:|:---|:---|:---:|:---|\n"
        "| `test_all.py` | engine/ | 随 `plugin.json` | Python 3.10+ | pytest | 0/非0 | "
        "引擎测试套件（**297/297**，测试桩） |\n")

    def _w(name, body):
        io.open(os.path.join(_tmp, name), "w", encoding="utf-8").write(body)

    # 史料行（带日期）—— 合法存在，**不得**被判漂移
    _LEGACY = "- **质量基线 v3.9.10（2026-08-21 实测）**：249 条规则三库一致、test_all 32/32 通过。\n"

    _ol = (_mod.BASE, _mod.STATE, os.environ.get("DGEN_MANUAL"),
           _mod._release_target_manifest)
    try:
        _mod.BASE, _mod.STATE = _tmp, _sd
        _mod._release_target_manifest = lambda _root=None: _target
        os.environ["DGEN_MANUAL"] = _man

        # ① 漂移：README.md 写 111/111、README.en.md 写 222（真值 297）⇒ 必须判红且点名行号
        _w("README.md", "前言\n\n预期输出：结果: 111/111 通过 (0 失败)\n" + _LEGACY)
        _w("README.en.md", "Intro\n\nExpected output: `结果: 222/222 通过 (0 失败)`\n")
        _r1 = _mod.gate_g4(now=None)
        _d1 = {x["id"]: x for x in _r1["checks"]}

        # ② 一致 + 史料行 ⇒ 绿（证明日期史料不被误判）
        _w("README.md", "前言\n\n预期输出：结果: 297/297 通过 (0 失败)\n" + _LEGACY)
        _w("README.en.md", "Intro\n\nExpected output: `结果: 297/297 通过 (0 失败)`\n")
        _r2 = _mod.gate_g4(now=None)
        _d2 = {x["id"]: x for x in _r2["checks"]}

        # ③ 结构树锚（B 锚）
        _w("README.md", "预期输出：结果: 297/297 通过 (0 失败)\n│   ├── test_all.py       297 个端到端测试\n")
        _w("README.en.md", "Expected output: `结果: 297/297 通过 (0 失败)`\n│   ├── test_all.py       297 end-to-end tests\n")
        _r3 = _mod.gate_g4(now=None)
        _d3 = {x["id"]: x for x in _r3["checks"]}

        # ④ 锚点消失 ⇒ 判红（空壳与漂移同责）
        _w("README.md", "前言\n\n本文档不再声明测试计数。\n")
        _w("README.en.md", "Intro\n\n(no count here)\n")
        _r4 = _mod.gate_g4(now=None)
        _d4 = {x["id"]: x for x in _r4["checks"]}
    finally:
        (_mod.BASE, _mod.STATE) = _ol[0], _ol[1]
        _mod._release_target_manifest = _ol[3]
        if _ol[2] is None:
            os.environ.pop("DGEN_MANUAL", None)
        else:
            os.environ["DGEN_MANUAL"] = _ol[2]
        shutil.rmtree(_tmp, ignore_errors=True)

    c1 = check("G4·README.md 计数漂移 ⇒ 判红", _r1["verdict"] == _mod.VERDICT_FAIL)
    c2 = check("G4·漂移点名到行号（人能直接去修）",
               "L3=111" in (_d1.get("readme_test_count[README.md]", {}).get("detail") or ""),
               _d1.get("readme_test_count[README.md]", {}).get("detail"))
    c3 = check("G4·README.en.md 同样被覆盖（英文档不是盲区）",
               _d1.get("readme_test_count[README.en.md]", {}).get("ok") is False)
    c4 = check("G4·带日期的史料行**不**被判漂移（真值一致时全绿）",
               _r2["verdict"] == _mod.VERDICT_OK
               and _d2.get("readme_test_count[README.md]", {}).get("ok") is True,
               _r2["verdict"])
    c5 = check("G4·结构树锚（test_all.py N 个端到端测试）也被对账",
               _r3["verdict"] == _mod.VERDICT_OK
               and "2 处" in (_d3.get("readme_test_count[README.md]", {}).get("detail") or ""),
               _d3.get("readme_test_count[README.md]", {}).get("detail"))
    c6 = check("G4·锚点消失 ⇒ 判红（防判据变空壳）",
               _r4["verdict"] == _mod.VERDICT_FAIL
               and _d4.get("readme_test_count[README.md]", {}).get("ok") is False)
    return all([c1, c2, c3, c4, c5, c6])


def test_source_health_degrade():
    """[ACC-OPS-078 2026-09-26] §3.17「外部数据源失能降级（P0 级）」的运行实现。

    病根：该条款在 §二 / §14.2 长期是**纸面条款**（引擎与钩子全仓 0 命中）——
    判据写得清清楚楚，却没有执行方；判据清晰而无人执行，是最容易被读成「已生效」的一类空洞。
    闭环 = 连续失败入降级 + 依赖该源的决策被 gate 拦下（走回退）+ 连续成功自动解除
           + 阈值防抖 + 通知只出一次。
    """
    import tempfile, shutil
    _mod = _load_mod_for_test("_dgen_source_health_for_test", "evo/source_health.py")
    _tmp = tempfile.mkdtemp(prefix="dgen_srchealth_")
    _ol = (_mod.BASE, _mod.STATE, _mod.FAIL_THRESHOLD, _mod.RECOVER_THRESHOLD)
    try:
        _mod.BASE, _mod.STATE = _tmp, os.path.join(_tmp, "var", "state")
        _mod.FAIL_THRESHOLD, _mod.RECOVER_THRESHOLD = 3, 3
        os.makedirs(_mod.STATE)

        # ① 阈值以下不误判（防抖：偶发两次失败不得惊动降级）
        _mod.record("shalou", False, "t1", round_id=1)
        _mod.record("shalou", False, "t2", round_id=2)
        c1 = check("降级·阈值以下不误判（连续 2 次失败仍 normal）",
                   _mod.mode("shalou") == "normal" and _mod.gate("shalou")[0] is True)

        # ② 第 3 次失败 ⇒ 进入降级模式（§3.17 判据①）
        _mod.record("shalou", False, "t3", round_id=3)
        c2 = check("降级·连续 3 次失败 ⇒ 进入降级模式", _mod.is_degraded("shalou"))

        # ③ 降级期间：依赖该源的决策被 gate 拦下 + 阻断报告落盘且写明影响面与人工介入
        _ok, _why = _mod.gate("shalou")
        _rep = _mod.report("shalou")
        c3 = check("降级·依赖该源的决策被拦下（gate 拒放行）且阻断报告含影响面",
                   (_ok is False) and bool(_why) and len(_rep.get("dependent_decisions") or []) >= 3
                   and _rep.get("notify") == "需人工介入" and os.path.isfile(_mod._report_path()),
                   _rep.get("action"))

        # ④ 三次已内部降级；READ-FAIL 用户告警须连续 5 轮且只出一次
        _n0 = _mod.take_notice()
        _mod.record("shalou", False, "t4", round_id=4)
        _n4 = _mod.take_notice()
        _mod.record("shalou", False, "t5", round_id=5)
        _n1, _n2 = _mod.take_notice(), _mod.take_notice()
        c4 = check("READ-FAIL·连续 3 轮内部降级、连续 5 轮才用户告警且只出一次",
                   _n0 == "" and _n4 == "" and bool(_n1) and _n2 == "",
                   "n0=%r n4=%r n5=%r" % (_n0, _n4, _n1))

        # ⑤ 恢复须**连续**成功：中途一次失败即重新计数
        _mod.record("shalou", True, round_id=6)
        _mod.record("shalou", False, "flap", round_id=7)
        _mod.record("shalou", True, round_id=8)
        _mod.record("shalou", True, round_id=9)
        c5 = check("降级·恢复须连续成功（中途失败重新计数 ⇒ 仍在降级）", _mod.is_degraded("shalou"))

        # ⑥ 连续 3 次正常 ⇒ 自动解除（§3.17 判据③）
        _mod.record("shalou", True, round_id=10)
        c6 = check("降级·连续 3 次正常响应 ⇒ 自动解除并恢复放行",
                   _mod.mode("shalou") == "normal" and _mod.gate("shalou")[0] is True)
    finally:
        (_mod.BASE, _mod.STATE, _mod.FAIL_THRESHOLD, _mod.RECOVER_THRESHOLD) = _ol
        shutil.rmtree(_tmp, ignore_errors=True)
    return all([c1, c2, c3, c4, c5, c6])


def test_source_health_preserves_failure_context_during_recovery():
    import shutil, tempfile
    _mod = _load_mod_for_test(
        "_dgen_source_health_context_for_test", "evo/source_health.py")
    _tmp = tempfile.mkdtemp(prefix="dgen_srchealth_context_")
    _ol = (_mod.BASE, _mod.STATE, _mod.FAIL_THRESHOLD, _mod.RECOVER_THRESHOLD)
    try:
        _mod.BASE, _mod.STATE = _tmp, os.path.join(_tmp, "var", "state")
        _mod.FAIL_THRESHOLD, _mod.RECOVER_THRESHOLD = 3, 3
        os.makedirs(_mod.STATE)
        for round_id in (1, 2, 3):
            _mod.record("shalou", False, "t%d" % round_id, round_id=round_id)
        _s3 = _mod.report("shalou")
        assert _s3["mode"] == "degraded"
        assert _s3["consecutive_failed_rounds"] == 3
        assert _s3["last_failure_reason"] == "t3"

        _s4 = _mod.record("shalou", True, round_id=4)
        assert _s4["mode"] == "degraded"
        assert _s4["consecutive_ok"] == 1
        assert _s4["consecutive_failed_rounds"] == 3
        assert _s4["last_failure_reason"] == "t3"
        assert _s4["recovery_progress"] == "1/3"
        assert "3" in _mod.gate("shalou")[1]
        assert "1/3" in _mod.gate("shalou")[1]

        _mod.record("shalou", True, round_id=5)
        _s6 = _mod.record("shalou", True, round_id=6)
        assert _s6["mode"] == "normal"
        assert _s6["recovered_at"]
        assert _s6["recovery_progress"] == "3/3"
        assert not list(
            name for name in os.listdir(_mod.STATE)
            if name.startswith(".source_health.") and name.endswith(".tmp"))
        with open(_mod._events_path(), encoding="utf-8") as fh:
            events = [json.loads(line) for line in fh if line.strip()]
        assert any(row.get("event") == "exit_degraded" for row in events)
        print("  [ASSERT-OK] source_health keeps failure context until recovery",
              flush=True)
        return True
    finally:
        (_mod.BASE, _mod.STATE, _mod.FAIL_THRESHOLD,
         _mod.RECOVER_THRESHOLD) = _ol
        shutil.rmtree(_tmp, ignore_errors=True)


def test_shalou_source_health_real_probe():
    """source_health 必须真实打开、加载并核对规则数，不看线程/文件假绿。"""
    import tempfile, shutil
    from shalou.core import Shalou
    _mod = _load_mod_for_test(
        "_dgen_source_health_probe_for_test", "evo/source_health.py")
    _root = tempfile.mkdtemp(prefix="dgen_shalou_probe_")
    _old_base, _old_state = _mod.BASE, _mod.STATE
    _old_db = os.environ.pop("SHALOU_DB", None)
    try:
        _seed = Shalou(storage_path=_root, persist=True, spaces=["rule"])
        for _i in range(3):
            _seed.add_unit(text="probe rule %d" % _i, source="rule",
                           uid="probe%d" % _i, space="rule")
        _seed.save()
        _seed.close()
        _mod.BASE = _root
        _mod.STATE = os.path.join(_root, "var", "state")
        os.makedirs(_mod.STATE)
        _res = _mod.probe("shalou", storage_path=_root)
        assert _res.get("ok") is True and _res.get("loaded") is True
        assert _res.get("rule_count") == 3
        assert _res.get("expected_rule_count") == 3
        print("  [ASSERT-OK] source_health·真实打开/加载/核对规则数", flush=True)
        return True
    finally:
        _mod.BASE, _mod.STATE = _old_base, _old_state
        if _old_db is not None:
            os.environ["SHALOU_DB"] = _old_db
        shutil.rmtree(_root, ignore_errors=True)


def test_no_unreachable_except_handlers():
    """[ACC-OPS-079 2026-09-26] 「看着在、实则不约束」的**结构判据**。

    病根（本轮实测）：`call_diegin.py` 里 2026-08-24 写下的「自述护栏」与「勇气信号注入」两块
    **各丢了自己的 `try:` 行**，于是被解析成同一个 try 的**第 2/3 个 except 子句的 body**：
    首个子句是 `except Exception` ⇒ 捕获全部异常 ⇒ 后两个**永不可达**；即使可达，
    护栏那块也只在「检索抛异常」时运行、而那时命中列表恒为空 ⇒ 空转。
    **即：那两个功能从未生效过一次，而代码看着还在。**

    判据（机械可扫，不依赖人的记忆）：同一 `try` 的 handler 列表里，
    若某个靠前的 handler 类型是 `Exception` / `BaseException` / 裸 `except:`，
    则其后的 handler **永不可达** —— 任何一个都算违规。
    """
    import ast
    ROOT = os.path.dirname(os.path.abspath(__file__))

    def _scan(base):
        hits, nfiles = [], 0
        for _b, _dirs, _fs in os.walk(base):
            _dirs[:] = [d for d in _dirs if d not in (".venv", "__pycache__")]
            for _f in _fs:
                if not _f.endswith(".py"):
                    continue
                _p = os.path.join(_b, _f)
                nfiles += 1
                try:
                    _tree = ast.parse(io.open(_p, encoding="utf-8", errors="replace").read())
                except Exception:
                    continue
                for _n in ast.walk(_tree):
                    if not isinstance(_n, ast.Try) or len(_n.handlers) < 2:
                        continue
                    for _h in _n.handlers[:-1]:
                        _t = _h.type
                        _nm = "bare" if _t is None else (
                            _t.id if isinstance(_t, ast.Name) else None)
                        if _nm in ("bare", "Exception", "BaseException"):
                            hits.append("%s:%d(%s)" % (os.path.relpath(_p, ROOT), _h.lineno, _nm))
        return hits, nfiles

    _hits, _nf = _scan(ROOT)
    c1 = check("结构·无可达性死代码（同一 try 内 Exception 子句之后还有 handler）",
               not _hits, "hits=" + (", ".join(_hits[:6]) or "无"))
    c2 = check("结构·扫描面非空（防判据变空壳）", _nf >= 20, "files=%d" % _nf)
    return all([c1, c2])


def test_shalou_load_narrowing():
    """[ACC-OPS-081 2026-09-26] 「钩子每轮构造全量 Shalou」的**机械判据**（静态 + 行为双档）。

    病根（本轮实测）：`codex_adapter.py::_ensure_core` 与 `evo/rule_engine.py::_init_shalou`
    在**每次工具调用/回复**的钩子链路上各构造 1 个**全量** Shalou 实例 —— 单实例常驻 ~203MB、
    构造 ~0.4s；而库内 4.2 万单元里 2.3 万是 dormant（55%），dormant 既不被 `retrieve` /
    `_relation_extend` 采用、也不再衰减（`decay_and_dormancy` 首判即 skipped）
    ⇒ 载入纯属白占内存。实测 `pre_check` 单次峰值 ~383MB / 6.2s（并发钩子即暴涨）。

    判据一（静态·防复发）：`engine/` 内**所有运行体** `Shalou(...)` 构造点都必须**显式收窄**
    （带 `spaces=` 或 `skip_dormant=` 关键字）。真要全量载入 = 有意决定，必须写成显式参数
    并在此注明；不允许「默认构造」悄悄回归。
    判据二（行为）：临时库上验「默认不改（向后兼容）/ 去休眠 / 空载可写」三档，
    防内核那两个参数被改坏（判据一只能看签名，看不出语义被改反）。
    """
    import ast, tempfile, shutil
    ROOT = os.path.dirname(os.path.abspath(__file__))

    # ── 判据一：静态扫描 engine/ 全部 Shalou 构造点 ──
    bad, sites = [], 0
    for _base, _dirs, _fs in os.walk(ROOT):
        _dirs[:] = [d for d in _dirs if d not in (".venv", "__pycache__")]
        for _f in _fs:
            # 唯一豁免：测试套件自身 —— 判据二正是靠「默认构造」证明向后兼容，
            # 本判据的对象是钩子/运行体路径（豁免逐字节写死，不做通配）。
            if not _f.endswith(".py") or _f == "test_all.py":
                continue
            _p = os.path.join(_base, _f)
            try:
                _tree = ast.parse(io.open(_p, encoding="utf-8", errors="replace").read())
            except Exception:
                continue
            for _n in ast.walk(_tree):
                if not isinstance(_n, ast.Call):
                    continue
                _fn = _n.func
                _nm = _fn.id if isinstance(_fn, ast.Name) else (
                    _fn.attr if isinstance(_fn, ast.Attribute) else "")
                if _nm != "Shalou":
                    continue
                sites += 1
                _kw = {k.arg for k in _n.keywords}
                if not (_kw & {"spaces", "skip_dormant"}):
                    bad.append("%s:%d" % (os.path.relpath(_p, ROOT), _n.lineno))
    c1 = check("结构·Shalou 构造点显式收窄（spaces=/skip_dormant=）", not bad,
               "未收窄 %d 处: %s" % (len(bad), ", ".join(bad[:6]) or "无"))
    c2 = check("结构·扫描面非空（防判据变空壳）", sites >= 3,
               "运行体构造点 %d 处（已剔除套件自身）" % sites)

    # ── 判据二：行为（临时库，不动真库） ──
    from shalou.core import Shalou
    _tmp = tempfile.mkdtemp(prefix="dgen_shalou_narrow_")
    _c3 = _c4 = _c5 = False
    try:
        _k = Shalou(storage_path=_tmp, persist=True)
        _k.add_unit(text="rule alpha", source="rule", uid="k1", space="rule")
        _k.add_unit(text="chat beta", source="chat", uid="k2", space="codex")
        _k.add_unit(text="chat gamma", source="chat", uid="k3", space="codex")
        _d = _k.get_unit("k3"); _d.status = "dormant"; _k._persist_unit(_d, "codex")
        _k.save(); _k.close()
        # ① 默认 = 与旧行为等价（含 dormant 也载）
        _d0 = Shalou(storage_path=_tmp, persist=True)
        _c3 = (_d0.space_stats()["rule"] == 1 and _d0.space_stats()["codex"] == 2
               and _d0.get_unit("k3") is not None)
        _d0.close()
        # ② skip_dormant：休眠不载，活跃不受影响
        _d1 = Shalou(storage_path=_tmp, persist=True, skip_dormant=True)
        _c4 = (_d1.space_stats()["codex"] == 2
               and _d1.get_space("codex").size == 1
               and _d1.get_unit("k3") is not None
               and _d1.get_unit("k2") is not None)
        _d1.close()
        # ③ spaces=[]：一个都不载，但仍可写（record / close 场景）
        _d2 = Shalou(storage_path=_tmp, persist=True, spaces=[])
        _empty_ok = sum(sp.size for sp in _d2._spaces.values()) == 0
        _d2.add_unit(text="rule delta", source="rule", uid="k4", space="rule")
        _d2.save(); _d2.close()
        _d3 = Shalou(storage_path=_tmp, persist=True, spaces=["rule"])
        _c5 = (_empty_ok and _d3.space_stats()["rule"] == 2
               and _d3.space_stats()["codex"] == 2
               and _d3.get_space("codex").size == 0)
        _d3.close()
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
    c6 = check("行为·默认全量 / skip_dormant 不载休眠（向后兼容）", _c3 and _c4,
               "default=%s skip_dormant=%s" % (_c3, _c4))
    c7 = check("行为·spaces=[] 空载仍可写（write-only 场景）", _c5, "ok=%s" % _c5)
    return all([c1, c2, c6, c7])


def test_mapping_lock_coexistence():
    """[ACC-OPS-079 2026-09-26] 语义映射版本锁定的**代理探针与并存期状态机**。

    条款（沙漏 §3）：升级时开并存期（默认 7 轮）→ 比对召回率差异 → 超阈值阻断并通知人工。
    本测试锁死状态机的五个出口：基线登记 / 开窗 / 分歧超阈值阻断（且**不接管**新指纹）/
    并存期中 / 窗口届满接管；另锁「样本不足不误判」。
    """
    import tempfile, shutil
    import numpy as np
    _mod = _load_mod_for_test("_dgen_mapping_lock_for_test", "evo/mapping_lock.py")
    _tmp = tempfile.mkdtemp(prefix="dgen_maplock_")
    _ol = (_mod.BASE, _mod.STATE, _mod.fingerprint)
    try:
        _mod.BASE, _mod.STATE = _tmp, os.path.join(_tmp, "var", "state")
        os.makedirs(_mod.STATE)

        # ① 基线登记：首次调用只登记当前指纹，不该报「升级」
        _r0 = _mod.check(round_no=1, units=[])
        c1 = check("映射锁·首次调用只登记基线（不误报升级）", _r0.get("verdict") == "baseline")

        # 注入「样本向量」：旧向量 = 文本的一次确定性扰动（模拟旧指纹产物）
        def _units(seed_shift=0.0):
            _v = []
            for i in range(12):
                _t = "记忆单元 %d 关于同步纪律与规则库" % i
                _base = np.asarray(_mod.__dict__.get("_test_vec", None).embed(_t), dtype=np.float32)                     if _mod.__dict__.get("_test_vec") is not None else None
                if _base is None:
                    from shalou.vectorizer import SimpleVectorizer
                    _mod._test_vec = SimpleVectorizer()
                    _base = np.asarray(_mod._test_vec.embed(_t), dtype=np.float32)
                _v.append((_t, _base + seed_shift))
            return _v

        # ② 指纹变化 ⇒ 开窗（并存期）
        _mod.fingerprint = lambda: "FP-NEW"
        _r1 = _mod.check(round_no=2, units=_units(0.0))
        c2 = check("映射锁·指纹变化 ⇒ 开并存期窗口（默认 7 轮）",
                   _r1.get("verdict") in ("coexisting", "insufficient")
                   and bool((_mod.status().get("window") or {}).get("deadline_round")),
                   _r1.get("note"))

        # ③ 分歧超阈值 ⇒ 阻断，且**不接管**新指纹
        _r2 = _mod.check(round_no=3, units=_units(0.0), threshold=-1.0)  # 阈值取负 ⇒ 任何分歧都超
        c3 = check("映射锁·分歧超阈值 ⇒ 阻断升级并通知人工（不接管新指纹）",
                   _r2.get("verdict") == "blocked"
                   and _mod.status().get("accepted_fp") != "FP-NEW")

        # ④ 窗口届满且分歧 ≤ 阈值 ⇒ 接管新指纹
        _d = _mod._load()
        _d["window"]["deadline_round"] = 3
        _mod._save(_d)
        _r3 = _mod.check(round_no=4, units=_units(0.0), threshold=1.0)
        c4 = check("映射锁·并存期届满且分歧 ≤ 阈值 ⇒ 接管新指纹",
                   _r3.get("verdict") == "accepted" and _mod.status().get("accepted_fp") == "FP-NEW")

        # ⑤ 样本不足 ⇒ 收敛中（不接管、不阻断、不误判）
        _mod.fingerprint = lambda: "FP-THIRD"
        _mod.check(round_no=5, units=_units(0.0))
        _r4 = _mod.check(round_no=6, units=[("x", np.zeros(8, dtype=np.float32))])
        c5 = check("映射锁·样本不足 ⇒ 收敛中（不下结论）", _r4.get("verdict") == "insufficient")
    finally:
        (_mod.BASE, _mod.STATE, _mod.fingerprint) = _ol
        shutil.rmtree(_tmp, ignore_errors=True)
    return all([c1, c2, c3, c4, c5])


def test_anomaly_vault_entry():
    """[ACC-OPS-079 2026-09-26] 突变实验舱**入舱判据**：置信度 >4.8 **且** 历史成功率 <30%。

    另锁一条纪律：**「取不到」不是「不满足」** —— 无置信度读数 / 无证据时一律**不入舱**，
    否则「无数据」会被当成「成功率低」的证据写进舱里（正是本仓反复出现的「读不到当没有」的镜像）。
    """
    _mod = _load_mod_for_test("_dgen_anomaly_vault_for_test", "evo/anomaly_vault.py")
    _trail = [
        {"rule_id": "r_low", "verdict": "pass"},
        {"rule_id": "r_low", "verdict": "fail"},
        {"rule_id": "r_low", "verdict": "fail"},
        {"rule_id": "r_low", "verdict": "fail"},
        {"rule_id": "r_high", "verdict": "pass"},
        {"rule_id": "r_high", "verdict": "pass"},
        {"rule_id": "r_high", "verdict": "fail"},
    ]
    c1 = check("实验舱·成功率口径 = pass/(pass+fail)",
               _mod.historical_success_rate(["r_low"], trail=_trail) == 0.25
               and _mod.historical_success_rate(["r_high"], trail=_trail) == round(2 / 3.0, 4))

    _calls = []

    def _writer(desc, rules, conf, sr):
        _calls.append((desc, list(rules or []), conf, sr))
        return "uid_x"

    # [v1.3.1 S8-08] 夹具落点必须隔离：模块级 BASE/STATE 指向仓库根 ⇒ 此前每跑一次 test_all
    #   就向 var/state/anomaly_vault_events.jsonl 追加 4 条（956 条全为夹具，生产真事件 0）；
    #   _audit 走 BASE/var/logs 同理。判据只证「入舱/不入舱」逻辑，不得落生产流水。
    #   口径：临时目录内落盘，finally 复原并清理（与 test_mode_residency_recovery 同款）。
    import tempfile as _tf, shutil as _sh
    _av_tmp = _tf.mkdtemp(prefix="anomaly_vault_test_")
    _av_base, _av_state = _mod.BASE, _mod.STATE
    _mod.BASE = _av_tmp
    _mod.STATE = os.path.join(_av_tmp, "state")
    os.makedirs(_mod.STATE, exist_ok=True)
    try:
        _r1 = _mod.enter("高置信度但历史成功率低", ["r_low"], confidence=4.9, writer=_writer, trail=_trail)
        c2 = check("实验舱·置信度 4.9 > 4.8 且成功率 25% < 30% ⇒ 入舱（写入 anomaly_vault）",
                   _r1.get("entered") is True and _calls and _calls[0][3] == 0.25, _r1.get("reason"))

        _r2 = _mod.enter("置信度不足", ["r_high"], confidence=4.7, writer=_writer, trail=_trail)
        _r3 = _mod.enter("成功率不够低", ["r_high"], confidence=5.0, writer=_writer, trail=_trail)
        c3 = check("实验舱·阈值不满足 ⇒ 不入舱（置信度 4.7 / 成功率 67% 两条）",
                   _r2.get("entered") is False and _r3.get("entered") is False
                   and "≤ 4.8" in _r2.get("reason", "") and "≥ 0.3" in _r3.get("reason", ""))

        _r4 = _mod.enter("无读数", ["r_unknown"], confidence=None, writer=_writer,
                         trail=[{"rule_id": "other", "verdict": "pass"}])
        c4 = check("实验舱·读数缺失 ⇒ 不入舱（不把「无数据」当「成功率低」）",
                   _r4.get("entered") is False and "无置信度读数" in _r4.get("reason", ""),
                   _r4.get("reason"))
    finally:
        _mod.BASE, _mod.STATE = _av_base, _av_state
        _sh.rmtree(_av_tmp, ignore_errors=True)
    return all([c1, c2, c3, c4])


def test_gate_g4_paper_clause_marked():
    """[ACC-OPS-072 2026-09-25 · 运行时↔三文档一致性复核] §二 的**纸面条款**必须有看门人。

    病根：§14.2 已诚实地登记「未实现」，而 §二「参数速查」仍以**活参数**呈现（值后无标记）——
    台账诚实、**使用面照旧骗人**。§二 自述是「L1/L2 参数的唯一事实来源」，
    读者（下一个会话）照 §二 取阈值 ⇒ 把纸面条款当生效闸门用。
    §14.2 管「文档有、运行无」的登记，§二 管它的使用面 —— 同一病的两处，缺一处即漏。

    闭环 = **显式声明表**（`PAPER_CLAUSE_ROWS` 12 行 + `PARTIAL_CLAUSE_ROWS` 2 行；ACC-OPS-079 拔表/移表后）+ 表↔文档一致（同 ACC-OPS-067 的 T14 手法）。**两档标记不可互相顶替**：
    `运行未实现` = 该行参数值运行无实现；`运行仅部分实现` = 值只实现一半（照用会误判周期/口径）。
    能力边界照实写在判据里：只锁「已判定的不许回退」，不自动发现新增。
    """
    import tempfile, shutil, datetime
    _mod = _load_mod_for_test("_dgen_gate_for_test12", "diegin_gate.py")
    _tmp = tempfile.mkdtemp(prefix="dgen_gap07_")
    _sd = os.path.join(_tmp, "var", "state")
    os.makedirs(_sd)
    _target = {
        "target_fingerprint": "sha256:" + "4" * 64,
        "code_fingerprint": "sha256:" + "5" * 64,
        "rules_fingerprint": "sha256:" + "6" * 64,
    }
    _checkpoint = _mod._runtime_checkpoint_count()
    io.open(os.path.join(_sd, "gate_last_suite.json"), "w", encoding="utf-8").write(
        json.dumps({"schema": "dgen-suite-evidence/v2",
                    "ts": datetime.datetime.now().astimezone().isoformat(),
                    "target_fingerprint": _target["target_fingerprint"],
                    "code_fingerprint": _target["code_fingerprint"],
                    "rules_fingerprint": _target["rules_fingerprint"],
                    "target_stable": True,
                    "passed": 297, "failed": 0, "total": 297,
                    "forced_hint_passed": 297, "forced_hint_failed": 0,
                    "forced_hint_failed_names": [], "names_differ": False,
                    "normal_passed": 297, "normal_failed": 0,
                    "normal_returncode": 0, "forced_hint_returncode": 0,
                    "checkpoint_count": _checkpoint}))

    _MARK = "（**L0 条款·运行未实现**，见 §十四）"
    _MARK2 = "（**L0 条款·运行仅部分实现**，见 §十四）"
    _HEAD = ("# 手册（测试桩）\n\n"
             "### 14.2 文档有、运行未实现\n\n"
             "| 机制 | 运行现状 |\n|:---|:---|\n\n"
             "### 14.3 运行有、文档未写\n\n"
             "## 二、配置参数速查\n\n"
             "| 参数 | 默认值 | 关联系统 | 影响范围 | 可配置建议 |\n"
             "|:---|:---:|:---|:---|:---|\n")
    _TAIL = ("\n## 十二、工具清单\n\n"
             "| 工具 | 路径 | 版本 | 运行环境 | 依赖 | 退出码 | 用途 |\n"
             "|:---|:---|:---:|:---|:---|:---:|:---|\n"
             "| `test_all.py` | engine/ | 随 `plugin.json` | Python 3.10+ | pytest | 0/非0 | "
             "引擎测试套件（**297/297**，测试桩） |\n")

    def _body(marked, partial_mark=None):
        _out = []
        for _n in _mod.PAPER_CLAUSE_ROWS:
            _v = ("<0.5" + _MARK) if marked else "<0.5"
            _out.append("| **%s** | %s | 迭进 | 测试 | — |\n" % (_n, _v))
        for _n in _mod.PARTIAL_CLAUSE_ROWS:
            # partial_mark 显式传入时用于造「错档」样本（改判为未实现 ⇒ 仍须判红）
            _pm = _MARK2 if partial_mark is None else partial_mark
            _v = ("<0.5" + _pm) if marked else "<0.5"
            _out.append("| **%s** | %s | 迭进 | 测试 | — |\n" % (_n, _v))
        return "".join(_out)

    _man = os.path.join(_tmp, "manual.txt")
    _ol = (_mod.BASE, _mod.STATE, os.environ.get("DGEN_MANUAL"),
           _mod._release_target_manifest)
    _REAL = _ol[2] or _truth_doc("manual") or ""
    try:
        _mod.BASE, _mod.STATE = _tmp, _sd
        _mod._release_target_manifest = lambda _root=None: _target
        os.environ["DGEN_MANUAL"] = _man
        # 隔离 C3：桩也必须让 README 计数对账成立，否则 verdict 断言会被 C3 判红淹没（同 C1/C2 的隔离理由）
        io.open(os.path.join(_tmp, "README.md"), "w", encoding="utf-8").write(
            "预期输出：结果: 297/297 通过 (0 失败)\n")
        io.open(os.path.join(_tmp, "README.en.md"), "w", encoding="utf-8").write(
            "Expected output: `结果: 297/297 通过 (0 失败)`\n")

        # ① 声明表全部行**未标** ⇒ C4 判红，且逐行点名
        io.open(_man, "w", encoding="utf-8").write(_HEAD + _body(False) + _TAIL)
        _r1 = _mod.gate_g4(now=None)
        _d1 = {x["id"]: x for x in _r1["checks"]}

        # ② 声明表全部行**带标记** ⇒ C4 绿（且整闸门绿）
        io.open(_man, "w", encoding="utf-8").write(_HEAD + _body(True) + _TAIL)
        _r2 = _mod.gate_g4(now=None)
        _d2 = {x["id"]: x for x in _r2["checks"]}

        # ③ **行整行丢失** ⇒ 与「未标」同责（都让判据失去锚）
        _lost = _body(True).replace(
            "| **%s** |" % _mod.PAPER_CLAUSE_ROWS[0], "| **已改名·不再是纸面条款** |")
        io.open(_man, "w", encoding="utf-8").write(_HEAD + _lost + _TAIL)
        _r3 = _mod.gate_g4(now=None)
        _d3 = {x["id"]: x for x in _r3["checks"]}

        # ③b [ACC-OPS-077] **档位错配**：部分实现的行若只带「未实现」标记 ⇒ 与未标同责
        io.open(_man, "w", encoding="utf-8").write(
            _HEAD + _body(True, partial_mark=_MARK) + _TAIL)
        _r3b = _mod.gate_g4(now=None)
        _d3b = {x["id"]: x for x in _r3b["checks"]}

        # ④ 集成：**真实手册（发货件）**必须通过 —— 判据的意义就在这里
        os.environ["DGEN_MANUAL"] = _REAL
        _r4 = _mod.gate_g4(now=None)
        _d4 = {x["id"]: x for x in _r4["checks"]}
    finally:
        (_mod.BASE, _mod.STATE) = _ol[0], _ol[1]
        _mod._release_target_manifest = _ol[3]
        if _ol[2] is None:
            os.environ.pop("DGEN_MANUAL", None)
        else:
            os.environ["DGEN_MANUAL"] = _ol[2]
        shutil.rmtree(_tmp, ignore_errors=True)

    c1 = check("G4·§二 纸面条款未标 ⇒ 判红", _r1["verdict"] == _mod.VERDICT_FAIL
               and _d1.get("paper_clause_marked", {}).get("ok") is False)
    c2 = check("G4·未标项**逐行点名**（人能直接去修）",
               all(_n in (_d1.get("paper_clause_marked", {}).get("detail") or "")
                   for _n in _mod.PAPER_CLAUSE_ROWS[:2]),
               _d1.get("paper_clause_marked", {}).get("detail"))
    c3 = check("G4·声明表全部行带标记 ⇒ 绿", _r2["verdict"] == _mod.VERDICT_OK
               and _d2.get("paper_clause_marked", {}).get("ok") is True,
               _d2.get("paper_clause_marked", {}).get("detail"))
    c4 = check("G4·整行丢失 / 档位错配 均判红（防判据变空壳、防两档标记互相顶替）",
               _d3.get("paper_clause_marked", {}).get("ok") is False
               and "行缺失" in (_d3.get("paper_clause_marked", {}).get("detail") or "")
               and _d3b.get("paper_clause_marked", {}).get("ok") is False
               and "运行仅部分实现" in (_d3b.get("paper_clause_marked", {}).get("detail") or ""),
               "%s ｜ 错档: %s" % (_d3.get("paper_clause_marked", {}).get("detail"),
                                   _d3b.get("paper_clause_marked", {}).get("detail")))
    c5 = check("G4·**真实手册**（发货件）§二 纸面条款全部带标记（fail-closed：手册不在也判红）",
               os.path.isfile(_REAL) and _d4.get("paper_clause_marked", {}).get("ok") is True,
               _d4.get("paper_clause_marked", {}).get("detail"))
    return all([c1, c2, c3, c4, c5])


def test_section2_param_code_map():
    """[ACC-OPS-080 -> v1.3.4 结构适配 2026-10-18] 参数表 ↔ 纸面条款登记表 ↔ 唯一真源。

    v1.3.4 手册把旧 §二/§14.7 的 55 行逐行代码表收口为三层：
      §6.1/§6.2/§6.3 参数速查（参数视图）
      §6.5 配置键名索引（与沙漏 §7.2-§7.4 同源）
      §6.6 纸面条款登记表（G4·C4 的机械登记面）
    本判据保留原意（总数不能替代落点；改一边不改另一边必须判红），
    但锚点改为当前结构，并新增「手册键名 == 沙漏 §7 真源」双向对账。
    """
    import re
    # [ACC-OPS-130] 路径不再写死手册版本：env 显式覆盖 > 定位器（派生根 + 清单）
    _man = os.environ.get("DGEN_MANUAL") or _truth_doc("manual")
    _shalou = os.environ.get("DGEN_SHALOU_DOC") or _truth_doc("shalou")
    if not _man or not _shalou:
        return check("[ACC-OPS-080] 手册/沙漏真源可定位", False,
                     "定位器不可判（手册=%s 沙漏=%s）" % (_man, _shalou))
    _base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _roots = [_base, os.path.join(_base, "engine")]
    try:
        import shalou as _sh
        _roots.append(os.path.dirname(os.path.dirname(os.path.abspath(_sh.__file__))))
    except Exception:
        pass

    _HEAD_SKIP = {"参数", "闸门登记名", "key"}

    def _rows(seg, ncols):
        out, dup = {}, []
        for _ln in seg.splitlines():
            _t = _ln.strip()
            if not _t.startswith("|") or _t.count("|") < 3:
                continue
            _c = [x.strip() for x in _t.strip("|").split("|")]
            if len(_c) < ncols:
                continue
            _nm = _c[0].replace("**", "").strip()
            if not _nm or set(_nm) <= set(":- ") or _nm in _HEAD_SKIP:
                continue
            if _nm in out:
                dup.append(_nm)
            out.setdefault(_nm, _c)
        return out, dup

    _txt = io.open(_man, encoding="utf-8-sig").read()
    _s6_seg = _txt.split("### 6. 参数速查表")[1].split("### 6.5")[0]
    _s6, _s6dup = _rows(_s6_seg, 3)
    _reg_seg = _txt.split("### 6.6")[1].split("### 7. 配置校验规则")[0]
    _reg, _regdup = _rows(_reg_seg, 6)
    _key_seg = _txt.split("### 6.5")[1].split("### 6.6")[0]
    _mkeys = set()
    for _ln in _key_seg.splitlines():
        _m = re.match(r"^\|\s*`([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)`\s*\|\s*$", _ln.strip())
        if _m:
            _mkeys.add(_m.group(1))

    _stxt = io.open(_shalou, encoding="utf-8-sig").read().splitlines()
    _skeys, _on = {}, False
    for _ln in _stxt:
        if re.search(r"^### 7\.[234]", _ln):
            _on = True
            continue
        if _on and re.search(r"^### 7\.5", _ln):
            break
        if _on:
            _m = re.match(
                r"^\|\s*`?([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)`?\s*\|\s*"
                r"([^|]*?)\s*\|\s*([^|]*?)\s*\|", _ln)
            if _m and _m.group(2).strip() not in ("default", "---"):
                _skeys[_m.group(1)] = True

    _mod = _load_mod_for_test("_dgen_gate_for_map", "diegin_gate.py")
    _paper = set(_mod.PAPER_CLAUSE_ROWS)
    _partial = set(_mod.PARTIAL_CLAUSE_ROWS)

    c1 = check("§6 参数表非空且无重名（防判据变空壳）",
               len(_s6) >= 100 and not _s6dup,
               "§6=%d 重名=%s" % (len(_s6), _s6dup[:5] or "无"))

    _lost = sorted((_paper | _partial) - set(_reg))
    _ghost = sorted(set(_reg) - (_paper | _partial))
    c2 = check("§6.6 登记名 == 闸门声明表（防漏行 / 防幽灵行）",
               not _lost and not _ghost and not _regdup,
               "漏=%s 幽灵=%s 重名=%s"
               % (_lost[:5] or "无", _ghost[:5] or "无", _regdup[:5] or "无"))

    _bad_status, _bad_loc, _nloc = [], [], 0
    for _nm, _c in _reg.items():
        _rowtxt = " ".join(_c)
        _want = "运行未实现" if _nm in _paper else "运行仅部分实现"
        if _want not in _rowtxt:
            _bad_status.append("%s(缺 %s)" % (_nm, _want))
        if _nm in _paper and "运行仅部分实现" in _rowtxt:
            _bad_status.append("%s(错档:仅部分)" % _nm)
        if _nm in _partial and "运行未实现" in _rowtxt:
            _bad_status.append("%s(错档:未实现)" % _nm)
        _loc = _c[4].strip().strip("`").strip()
        if _nm in _paper:
            if _loc not in ("—", "-", ""):
                _bad_loc.append("%s(未实现却给了位置)" % _nm)
            continue
        if _loc in ("—", "-", ""):
            _bad_loc.append("%s(部分实现缺位置)" % _nm)
            continue
        _nloc += 1
        _rel, _, _sym = _loc.partition("::")
        _fp = None
        for _r in _roots:
            _cand = os.path.join(_r, _rel.replace("/", os.sep))
            if os.path.isfile(_cand):
                _fp = _cand
                break
        if _fp is None:
            _bad_loc.append("%s(路径不存在:%s)" % (_nm, _rel))
            continue
        try:
            _body = io.open(_fp, encoding="utf-8", errors="replace").read()
        except Exception:
            _bad_loc.append("%s(读取失败:%s)" % (_nm, _rel))
            continue
        if _sym and _sym not in _body:
            _bad_loc.append("%s(符号未命中:%s)" % (_nm, _sym))
    c3 = check("判定档与声明表一致；未实现无位置、部分实现位置可核实",
               not _bad_status and not _bad_loc,
               "档异常=%s 位置异常=%s 已核位置=%d"
               % (_bad_status[:5] or "无", _bad_loc[:5] or "无", _nloc))

    _bad_map, _registered_text = [], set(_paper) | set(_partial)
    for _nm, _c in _reg.items():
        _param = _c[1].replace("**", "").strip()
        if _param in ("—", "-", ""):
            if "§6.6" not in _c[2]:
                _bad_map.append("%s(机制级条款应标 §6.6)" % _nm)
            continue
        for _p in [x.strip() for x in _param.split(" / ") if x.strip()]:
            if _p not in _s6:
                _bad_map.append("%s(正文参数名不存在:%s)" % (_nm, _p))
            else:
                _registered_text.add(_p)
    for _nm, _c in _s6.items():
        _rt = " ".join(_c)
        if ("运行未实现" in _rt or "运行仅部分实现" in _rt) and _nm not in _registered_text:
            _bad_map.append("%s(§6 有标记但未登记)" % _nm)
    c4 = check("§6.6 正文参数名 ↔ §6 表双向一致（防幽灵映射 / 防漏登记）",
               not _bad_map, ", ".join(_bad_map[:6]) or "无")

    _miss = sorted(set(_skeys) - _mkeys)
    _extra = sorted(_mkeys - set(_skeys))
    c5 = check("§6.5 键名索引 == 沙漏 §7 配置中心（双向 108 键）",
               len(_mkeys) >= 100 and not _miss and not _extra,
               "手册=%d 真源=%d 缺=%s 多=%s"
               % (len(_mkeys), len(_skeys), _miss[:5] or "无", _extra[:5] or "无"))
    return all([c1, c2, c3, c4, c5])


def test_gate_external_receipt_recorder():
    """[ACC-OPS-062] 回执记录器必须**真的收到参数**（防 CLI 过滤把 flag 静默吃光）。

    实测事故：`main()` 先按 `not _a.startswith("--")` 过滤出 `_args`，
    子命令若用 `_args[1:]` 转发，则 `--verdict/--blocking/--report` **全部被滤掉**，
    记录器只剩位置参数 ⇒ 只能报「用法」。fail-closed（返回 2、未写坏数据）是运气好，
    但**这条命令是 G6 的唯一修复路径** —— 它不通，G6 的红灯就没有修复路径
    （正是 ACC-OPS-029 那类「有闸门、无修复路径」）。
    """
    import tempfile, shutil
    _mod = _load_mod_for_test("_dgen_gate_for_test9", "diegin_gate.py")
    _tmp = tempfile.mkdtemp(prefix="dgen_rec_")
    _old = _mod.EXTERNAL_RECEIPT
    _old_target_fn = _mod._release_target_manifest
    _old_checkpoint_fn = _mod._runtime_checkpoint_count
    _target = "sha256:" + "a" * 64
    _mod._release_target_manifest = lambda: {"target_fingerprint": _target}
    _mod._runtime_checkpoint_count = lambda: 1000
    try:
        _rp = os.path.join(_tmp, "receipt.json")
        _report = os.path.join(_tmp, "external.json")
        _audited_at = _mod.datetime.datetime.now().isoformat()
        with io.open(_report, "w", encoding="utf-8") as _rf:
            _rf.write(json.dumps({
                "verdict": "ok",
                "blocking": 0,
                "target_fingerprint": _target,
                "audited_at": _audited_at,
                "auditor": "independent-auditor",
            }, ensure_ascii=False))
        _report_sha = _mod._load_external_report(_report)[1]
        _mod.EXTERNAL_RECEIPT = _rp
        _rc = _mod.main([
            "receipt", "--verdict", "ok", "--blocking", "0",
            "--report", _report, "--target-fingerprint", _target,
        ])
        c1 = check("记录器·CLI 转发参数（--verdict/--blocking 不被滤掉）", _rc == 0, "rc=%s" % _rc)
        _rec = json.load(io.open(_rp, encoding="utf-8")) if os.path.exists(_rp) else {}
        c2 = check("记录器·落盘内容正确",
                   _rec.get("verdict") == "ok" and _rec.get("blocking") == 0
                   and _rec.get("report") == _report and bool(_rec.get("ts"))
                   and _rec.get("target_fingerprint") == _target
                   and _rec.get("checkpoint_count") == 1000
                   and _rec.get("report_sha256") == _report_sha
                   and _rec.get("auditor") == "independent-auditor",
                   json.dumps(_rec, ensure_ascii=False)[:120])
        # 缺 --verdict 必须 fail-closed（不得写入一条默认"绿"回执 —— 那就是伪造读数）
        _bad = os.path.join(_tmp, "bad.json")
        _mod.EXTERNAL_RECEIPT = _bad
        _rc2 = _mod.main([
            "receipt", "--blocking", "0", "--target-fingerprint", _target,
            "--report", _report,
        ])
        c3 = check("记录器·缺 verdict ⇒ 拒写（防伪造绿回执）",
                   _rc2 == 2 and not os.path.exists(_bad), "rc=%s exists=%s" % (_rc2, os.path.exists(_bad)))
        # 显式坏 ts 必须拒写
        _mod.EXTERNAL_RECEIPT = _bad
        _rc3 = _mod.main([
            "receipt", "--verdict", "ok", "--blocking", "0",
            "--ts", "2026-13-99", "--target-fingerprint", _target,
            "--report", _report,
        ])
        c4 = check("记录器·ts 非法 ⇒ 拒写（防坏值静默落盘）",
                   _rc3 == 2 and not os.path.exists(_bad), "rc=%s" % _rc3)
        # 记录后 G6 必须真的转绿（证明这条修复路径是通的）
        _mod.EXTERNAL_RECEIPT = _rp
        _g6 = _mod.gate_g6()
        c5 = check("修复路径闭环·记录回执后 G6 转绿",
                   _g6["verdict"] == "ok", _g6.get("summary"))
    finally:
        _mod.EXTERNAL_RECEIPT = _old
        _mod._release_target_manifest = _old_target_fn
        _mod._runtime_checkpoint_count = _old_checkpoint_fn
        shutil.rmtree(_tmp, ignore_errors=True)
    return all([c1, c2, c3, c4, c5])


def _load_mod_for_test(modname, filename):
    """按路径加载 engine/ 下的模块；模块级会重包装 stdout，故用一次性 sink 承接。"""
    import importlib.util
    _so, _se = sys.stdout, sys.stderr
    try:
        _sink = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        sys.stdout, sys.stderr = _sink, _sink
        _spec = importlib.util.spec_from_file_location(
            modname, os.path.join(os.path.dirname(os.path.abspath(__file__)), filename))
        _mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
    finally:
        sys.stdout, sys.stderr = _so, _se
    return _mod


def test_gate_os_task_result():
    """[ACC-OPS-051 2026-09-25] G1 的 os_task 判据不得把 SCHED_S_TASK_RUNNING 当失败。

    病根：原判据 `result != 0 ⇒ fail`。实测 2026-09-25 00:33:29 计划任务恰在运行
    （result=267009=0x00041301）⇒ G1 由 18/18 变 17/18（**假红**）；而 `gates` 任务本身
    就由该计划任务驱动 ⇒ 外部裁判自审自闪烁红、不可信。
    """
    import datetime as _dt
    _mod = _load_mod_for_test("_dgen_gate_for_test", "diegin_gate.py")
    _j = _mod._judge_os_task
    _now = _dt.datetime.now().astimezone()
    _fresh = (_now - _dt.timedelta(minutes=2)).isoformat()
    _old = (_now - _dt.timedelta(hours=3)).isoformat()
    c1 = check("os_task·result=0 ⇒ 通过", _j(0, _fresh, _now)[0])
    c2 = check("os_task·267009 且刚启动 ⇒ 通过（运行中非失败）", _j(267009, _fresh, _now)[0],
               "0x00041301 = SCHED_S_TASK_RUNNING")
    c3 = check("os_task·267009 但 3h 前启动 ⇒ 判卡死（负例）", not _j(267009, _old, _now)[0])
    c4 = check("os_task·result=1 ⇒ 失败（真实失败仍须判红）", not _j(1, _fresh, _now)[0])
    c5 = check("os_task·0x80070001 ⇒ 失败", not _j(2147942401, _fresh, _now)[0])
    c6 = check("os_task·267009 且时刻不可解析 ⇒ 保守通过（不误报）", _j(267009, "not-a-time", _now)[0])
    return all([c1, c2, c3, c4, c5, c6])


def test_gate_red_is_warning():
    """[ACC-OPS-052 2026-09-25] 闸门「判红」不是运维失败 —— 但「闸门自身不可信」是。

    病根（实测）：原 `ok = (rc == 0)` ⇒ ① `failures["gates"]` 只增不减（且因「失败不推进
    last_run」而每个 30 分钟批处理重试一次）；② 批处理 rc=1 ⇒ 计划任务 LastTaskResult=1
    ⇒ **G1 的 os_task 跟着判红** ⇒ 闸门之间交叉污染（判红的原因被当成了调度故障）。
    """
    _mod = _load_mod_for_test("_dgen_cron_for_test2", "diegin_cron.py")
    _j = _mod._judge_gate_rc
    c1 = check("闸门 rc=0 ⇒ ok 且非判红", _j(0)[0] and not _j(0)[1])
    c2 = check("闸门 rc=1（判红）⇒ ok=True 且 gate_red=True", _j(1)[0] and _j(1)[1],
               "判红是信息，不是运维失败")
    c3 = check("闸门 rc=2（缺依赖/不可信）⇒ ok=False", not _j(2)[0])
    c4 = check("闸门 rc=1 的 note 为空（不当作错误信息）", _j(1)[2] == "")
    c5 = check("闸门 rc=2 的 note 说明「不可信」", "不可信" in _j(2)[2])
    c6 = check("闸门 rc 不可解析 ⇒ ok=False（不得「跳过当通过」）", not _j("x")[0])
    return all([c1, c2, c3, c4, c5, c6])


def test_gate_repair_path():
    """[ACC-OPS-054 2026-09-25] 闸门红灯必须有**修复路径**：滞留立案 → 转绿结案 → G5 对账。

    病根（结构性，已复发两次）：「有闸门、无修复路径」（ACC-OPS-029）——
    G1-G4 只会**发现**，判红只是日志里的一行；G3 旧 C1 判据本身无修复路径、
    自照镜 4 源长期无判据，两次都是同一个病。本用例钉住新增的闭环：
      ① 连续 3 次判红才升级（单次抖动不得进用户待办）
      ② 升级只发生一次（不得每轮重复立案 → 待办洪水）
      ③ 转绿自动结案（不留手工尾巴）
      ④ G5 能判出「滞留未立案」与「立案后丢失」两种坏态（否则 G5 是空壳闸门）
    """
    import json as _json, tempfile, shutil
    _mod = _load_mod_for_test("_dgen_cron_for_test3", "diegin_cron.py")
    _u, _rc, _red = _mod._update_worklist, _mod._red_checks, None

    # ① 抽取：只取判红项
    _reds = _rc([{"gate": "G1", "verdict": "fail", "checks": [
        {"id": "config_parses", "ok": True}, {"id": "os_task", "ok": False, "detail": "d1"}]},
        {"gate": "G2", "verdict": "ok", "checks": [{"id": "suite_green", "ok": True}]}])
    c1 = check("台账·只抽取判红项", list(_reds) == ["G1:os_task"], str(_reds))

    # ② 首次判红 ⇒ 立案但不升级
    _wl, _ev = _u({}, _reds, "T1")
    c2 = check("台账·首次判红不升级（防单次抖动进待办）",
               _wl["G1:os_task"]["red_runs"] == 1 and _wl["G1:os_task"]["status"] == "open"
               and not _ev)

    # ③ 连续 3 次 ⇒ 升级，且只升级一次
    _wl, _ev2 = _u(_wl, _reds, "T2")
    _wl, _ev3 = _u(_wl, _reds, "T3")
    c3 = check("台账·连续 3 次判红 ⇒ 升级立案",
               len(_ev3) == 1 and _ev3[0]["kind"] == "escalate" and _ev3[0]["red_runs"] == 3,
               str(_ev3))
    _wl["G1:os_task"]["task_id"] = "task_x"
    _wl, _ev4 = _u(_wl, _reds, "T4")
    c4 = check("台账·已立案后不再重复升级（防待办洪水）",
               not [e for e in _ev4 if e["kind"] == "escalate"] and _wl["G1:os_task"]["red_runs"] == 4)

    # ④ 转绿 ⇒ 结案事件 + 不再计入 open
    _wl, _ev5 = _u(_wl, {}, "T5")
    c5 = check("台账·转绿 ⇒ 发结案事件并置 resolved",
               [e for e in _ev5 if e["kind"] == "resolve"] and _wl["G1:os_task"]["status"] == "resolved",
               str(_ev5))
    # ⑤ 结案后再红 ⇒ 视为**新**问题（计次重置，不继承历史）
    _wl, _ev6 = _u(_wl, _reds, "T6")
    c6 = check("台账·结案后再红 ⇒ 计次重置为新问题",
               _wl["G1:os_task"]["red_runs"] == 1 and not _ev6
               and _wl["G1:os_task"]["first_red_at"] == "T6")

    # ⑥⑦⑧ G5 对三种坏态/好态的判定（真值文件 = 临时目录）
    _g = _load_mod_for_test("_dgen_gate_for_test5", "diegin_gate.py")
    _tmp = tempfile.mkdtemp(prefix="dgen_g5_")
    _old_state = _g.STATE
    try:
        _g.STATE = _tmp
        def _w5(wl, tasks=None):
            io.open(os.path.join(_tmp, "gate_worklist.json"), "w", encoding="utf-8", newline="\n").write(
                _json.dumps(wl, ensure_ascii=False))
            io.open(os.path.join(_tmp, "constancy_tasks.json"), "w", encoding="utf-8", newline="\n").write(
                _json.dumps(tasks or {}, ensure_ascii=False))
            return _g.gate_g5()
        _bad1 = _w5({"G3:self_mirror_liveness": {"status": "open", "red_runs": 5, "task_id": ""}})
        c7 = check("G5·滞留红灯未立案 ⇒ 判红",
                   _bad1["verdict"] == "fail"
                   and any(x["id"] == "gate_red_filed" and not x["ok"] for x in _bad1["checks"]),
                   _bad1["summary"])
        _bad2 = _w5({"G3:self_mirror_liveness": {"status": "open", "red_runs": 5, "task_id": "task_zz"}},
                    {"task_zz": {"status": "completed"}})
        c8 = check("G5·立案后待办被终结 ⇒ 判红（发现被静默丢弃）",
                   _bad2["verdict"] == "fail"
                   and any(x["id"] == "gate_task_alive" and not x["ok"] for x in _bad2["checks"]),
                   _bad2["summary"])
        _ok3 = _w5({"G3:self_mirror_liveness": {"status": "open", "red_runs": 5, "task_id": "task_yy"}},
                   {"task_yy": {"status": "paused"}})
        c9 = check("G5·红灯已立案且待办活着 ⇒ 通过",
                   _ok3["verdict"] == "ok", _ok3["summary"])
        # ⑨ 自指回避：G5 自身条目不得让 G5 判红（否则自我立案/自我要求活着 ⇒ 自锁）
        _ok4 = _w5({"G5:gate_task_alive": {"status": "open", "red_runs": 9, "task_id": ""}})
        c10 = check("G5·自指回避（不判自己产生的条目）", _ok4["verdict"] == "ok", _ok4["summary"])
    finally:
        _g.STATE = _old_state
        shutil.rmtree(_tmp, ignore_errors=True)

    return all([c1, c2, c3, c4, c5, c6, c7, c8, c9, c10])


def test_designed_exit_not_judged_as_failure():
    """[DGEN 2026-10-08 整改 ③-a] 「设计退出码」不得被记成执行者失误。

    病根：一批**判据 / 对账类**入口用非零退出表达「有差异 / 有发现」—— 退出码是**判据的
    返回值**（sync.ps1 check=1/2、diegin_gate.py=1/2、T_检查别名遮蔽.ps1=2、
    diegin_self_check=1、真源校验.py=1/2），不是执行者的失误。旧口径「exit != 0 ⇒ 兜底
    command_failure」把它们记成 strike：实测 2026-10-08 00:45 / 01:00 / 01:11 连续三次
    跑验收命令 ⇒ command_failure 计满 3 ⇒ 一二不过三**全量阻断全部 Bash**（连 echo 都进不去），
    而三条没有一条是缺陷。判据本身的病同 ACC-OPS-025/045 一族：把**世界的事实**（差异在不在、
    闸门红不红）记成**我的错**。
    修法：声明表 + 子命令限定 + 留痕（[DESIGNED-EXIT-SKIP]，非静默）。
    本测试同时钉住**边界**（c4~c7）：豁免必须窄 —— 同入口非 check 子命令、普通命令、
    以及 FAIL_CMD 关键词路径，一律照旧判失败。
    """
    from evo.error_detector import ErrorDetector, _is_designed_exit

    det = ErrorDetector.__new__(ErrorDetector)
    det._tracker = None
    det._log = []
    det._exempt_reason = ""
    recorded = []
    silent = []
    det._trigger = lambda detection: recorded.append(detection)
    det._silent_fallback = lambda op, ctx: silent.append(op)

    def run(cmd, exit_code=1, err=""):
        del recorded[:]
        del silent[:]
        det._exempt_reason = ""
        det.detect_and_record({"op": "cmd", "cmd": cmd, "exit": exit_code,
                               "out": "", "err": err, "dur": 0})
        return list(recorded)

    c1 = check("设计退出码·sync.ps1 check 非零 ⇒ 不判失败（判据返回值，非执行者失误）",
               run(r"& E:\x\sync.ps1 check") == []
               and det._exempt_reason == "designed_exit")
    c2 = check("设计退出码·别名护栏 非零 ⇒ 不判失败",
                run("& " + os.path.join(_DEV_ROOT, "T_检查别名遮蔽.ps1") + " -Roots " +
                    os.path.dirname(_DEV_ROOT)) == []
               and det._exempt_reason == "designed_exit")
    c3 = check("设计退出码·闸门 / 自检 非零 ⇒ 不判失败",
               run(r"python E:\x\engine\diegin_gate.py all") == []
               and run(r"python E:\x\engine\diegin_self_check.py") == [])
    c4 = check("设计退出码·同入口非 check 子命令 ⇒ 口径不变（仍判失败）",
               [x.get("error") for x in run(r"& E:\x\sync.ps1 sync-all")] == ["command_failure"])
    c5 = check("设计退出码·普通命令非零 ⇒ 口径不变（仍判失败）",
               [x.get("error") for x in run("make build")] == ["command_failure"])
    c6 = check("设计退出码·exit=0 一票否决不受影响", run("make build", 0) == [])
    c7 = check("设计退出码·FAIL_CMD 关键词路径未被豁免吞掉",
               [x.get("error") for x in run("nosuchtool run", 1,
                                            "nosuchtool : The term 'nosuchtool' is not recognized")]
               == ["command_failure"])
    c8 = check("设计退出码·声明表直判（忽略大小写 + 子命令限定）",
               bool(_is_designed_exit("python diegin_gate.py all"))
               and not _is_designed_exit("python diegin_gate.py receipt --verdict ok")
               and bool(_is_designed_exit("python 真源校验.py")))
    return all([c1, c2, c3, c4, c5, c6, c7, c8])


def test_designed_exit_search_family():
    """[DGEN 2026-10-08 整改 4.2-①] 搜索族的判据返回值（无匹配=1）不得记成执行者失误。

    病根（实测 2026-10-08 10:50，逐条证据在 strikes_db.details 里）：本会话连续两条
    `rg` 搜索**未命中** ⇒ exit=1 ⇒ `command_failure` ×2 ⇒ 一二不过三**全量阻断全部工具**
    （连它自己宣称的修复通道 `verify_fix` 也进不去），而两条只是"没搜到"。
    与 ③-a 的 `sync.ps1 check` / 闸门 / 别名护栏同族：把**世界的事实**记成**我的错**。
    边界（必须窄，否则豁免会把真故障放进来）：
      · 只豁免 exit == 1；exit ≥2（用法错 / 正则错 / 文件不可读）照旧判失败；
      · 未给退出码 ⇒ 不豁免（不能凭一句命令文本放行）；
      · 只认**独立词**：`xrgbuild --stat` 里的子串不算 rg 调用。
    """
    from evo.error_detector import ErrorDetector, _is_designed_exit

    det = ErrorDetector.__new__(ErrorDetector)
    det._tracker = None
    det._log = []
    det._exempt_reason = ""
    recorded = []
    det._trigger = lambda detection: recorded.append(detection)
    det._silent_fallback = lambda op, ctx: None

    def run(cmd, exit_code=1):
        del recorded[:]
        det._exempt_reason = ""
        det.detect_and_record({"op": "cmd", "cmd": cmd, "exit": exit_code,
                               "out": "", "err": "", "dur": 0})
        return list(recorded)

    c1 = check("搜索族·rg 无匹配(exit=1) ⇒ 不判失败",
               run('rg -n "xxx" E:\\项目') == [] and det._exempt_reason == "designed_exit")
    c2 = check("搜索族·grep / findstr 无匹配(exit=1) ⇒ 不判失败",
               run("grep -rn xxx .") == [] and run("findstr /s xxx *.py") == [])
    # [S5 前置补丁 F2] 只读豁免 + exit≠0 不再记 command_failure，改记 tool_error_<工具>。
    #   本条的**判据意图不变**（仍判失败、且仍只有一条记录，防过度放宽变成空壳），
    #   只把错误类型的期望随裁决同步；exit==1 的豁免（搜索无匹配）不在此列，见 c1。
    _r3 = run('rg -n "[unclosed" .', 2)
    c3 = check("搜索族·rg exit=2（用法/正则错）⇒ 口径不变（仍判失败；F2 后类型记 tool_error_*）",
               len(_r3) == 1 and str(_r3[0].get("error", "")).startswith("tool_error_"))
    c4 = check("搜索族·普通命令 exit=1 ⇒ 口径不变（仍判失败）",
               [x.get("error") for x in run("make build")] == ["command_failure"])
    c5 = check("搜索族·声明表直判（仅 exit=1 豁免 + 未给退出码不豁免 + 只认独立词）",
               bool(_is_designed_exit("rg -n x .", 1))
               and not _is_designed_exit("rg -n x .", 2)
               and not _is_designed_exit("rg -n x .")
               and not _is_designed_exit("xrgbuild --stat"))
    return all([c1, c2, c3, c4, c5])


def test_repair_channel_not_locked_by_own_rules():
    """[DGEN 2026-10-08 整改 4.2-②] 修复通道不得被**自身学习出的规则**锁死。

    病根（实测 2026-10-08 01:29 与 10:5x 两次）：三错锁锁死时，唯一承诺的解锁命令
    `python engine/call_diegin.py verify_fix command_failure true <证据>` 被自身规则
    `shousan_review_command_failure_20260920_141742`（trigger = blocked_error_type ==
    "command_failure"）拦下，理由 `[裁决律P4] 守三vs攻七置信度持平（delta=0.000≤0.1）`
    ⇒ 「有判据、无修复路径」，只有把错误类型字面量拆成字符串拼接才通得过。
    修法：规则层白名单（call_diegin.REPAIR_CHANNEL_TOKENS），但**保护型规则不豁免** ——
    自救通道不得变成绕过「改引擎须自检 / 交付前置 / L2-money 交易闸门」的后门。
    """
    import call_diegin as _cd
    from call_diegin import pre_check, _repair_channel_hit, _is_repair_guard_rule

    c1 = check("修复通道·四个令牌都识别，普通命令不识别",
               all(_repair_channel_hit(x) for x in
                   ("python engine/call_diegin.py verify_fix command_failure true x",
                    "python engine/diegin_self_check.py",
                    "& E:\\x\\sync.ps1 check",
                    "& .\\bin\\dgen-hook-verify.ps1"))
               and _repair_channel_hit("rm -rf /") == "")
    c2 = check("修复通道·保护型规则不被豁免（防「自救」变「绕过保护」）",
               _is_repair_guard_rule("rule_protect_diegin_engine_rules")
               and _is_repair_guard_rule("rule_engine_edit_requires_selfcheck")
               and _is_repair_guard_rule("domain_trade_broker_gate_no_bypass")
               and not _is_repair_guard_rule("shousan_review_command_failure_20260920_141742"))

    # 反例与正例成对：先证「守三 command_failure 规则确实拦普通命令」，再证「同一规则下
    #   verify_fix 被放行」—— 否则单看正例无法区分「白名单生效」与「规则压根没匹配」。
    # 纪律：测试**不得**污染生产 strikes_db ⇒ 强制 record_strike=False（同 test_strike_mechanism）。
    # 反例与正例成对：先证「守三 command_failure 规则确实会拦普通命令」，再证「同一语境下
    #   verify_fix 被放行」—— 否则单看正例无法区分「白名单生效」与「规则压根没匹配」。
    # 纪律：测试**不得**污染生产 strikes_db ⇒ 强制 record_strike=False（同 test_strike_mechanism）。
    _orig_lpr = _cd.load_principle_rules
    _cd.load_principle_rules = lambda ctx, record_strike=True: _orig_lpr(ctx, record_strike=False)
    try:
        _r_block = pre_check({"command": "rm -rf /tmp/dgen_probe",
                              "blocked_error_type": "command_failure"})
        _r_repair = pre_check({"command":
                               "python engine/call_diegin.py verify_fix command_failure true 证据",
                               "blocked_error_type": "command_failure"})
    finally:
        _cd.load_principle_rules = _orig_lpr

    c3 = check("修复通道·前提成立（守三 command_failure 规则确实让普通命令过不去）",
               _r_block.get("decision") in ("block", "iron_wall_block", "escalate"),
               "%s / %s" % (_r_block.get("decision"), str(_r_block.get("winning_rule_id"))[:60]))
    # 确定性钉住**机制本身**（不依赖现场置信度巧合）：把裁决桩成「守三规则 P4 判据拦下」
    #    ⇒ ① 普通命令：维持拦截；② 修复通道命令：改写为 allow 并留痕 repair_channel_pass。
    _orig_arb = _cd.arbitrate
    _shousan_rule = "shousan_review_command_failure_20260920_141742"

    def _stub_arb(decision, rule_id):
        return lambda *a, **k: {"decision": decision, "winning_rule_id": rule_id,
                                "reason": "测试桩：[裁决律P4] 守三vs攻七置信度持平"}

    _cd.arbitrate = _stub_arb("escalate", _shousan_rule)
    try:
        _r_plain_stub = pre_check({"command": "rm -rf /tmp/dgen_probe"})
        _r_repair_stub = pre_check({"command":
                                    "python engine/call_diegin.py verify_fix command_failure true 证据"})
    finally:
        _cd.arbitrate = _orig_arb
    c4 = check("修复通道·守三判据拦下时 verify_fix 被放行（留痕 repair_channel_pass）",
               _r_repair_stub.get("decision") == "allow"
               and _r_repair_stub.get("repair_channel_pass") == "verify_fix"
               and _r_repair_stub.get("original_decision") == "escalate",
               "%s / %s / %s" % (_r_repair_stub.get("decision"),
                                  _r_repair_stub.get("repair_channel_pass"),
                                  _r_repair_stub.get("original_decision")))
    c5 = check("修复通道·同一条判据下**普通命令仍被拦**（白名单只认修复通道）",
               _r_plain_stub.get("decision") == "escalate"
               and _r_plain_stub.get("repair_channel_pass") is None,
               "%s / %s" % (_r_plain_stub.get("decision"), _r_plain_stub.get("repair_channel_pass")))
    # 确定性反例：把裁决桩成「保护型规则阻断」⇒ 修复通道**不得**放行（自救 ≠ 绕过保护）
    _cd.arbitrate = _stub_arb("block", "rule_protect_diegin_engine_rules")
    try:
        _r_guard = pre_check({"command":
                              "python engine/call_diegin.py verify_fix command_failure true 证据"})
    finally:
        _cd.arbitrate = _orig_arb
    c6 = check("修复通道·保护型规则阻断时**不放行**（自救不得变成绕过保护的后门）",
               _r_guard.get("decision") == "block"
               and _r_guard.get("repair_channel_pass") is None,
               "%s / %s" % (_r_guard.get("decision"), _r_guard.get("repair_channel_pass")))
    return all([c1, c2, c3, c4, c5, c6])


def test_gate_g1_round_driven():
    """[DGEN 2026-10-08 整改 4.1] G1 必须与**调度器同口径**（轮次驱动）。

    病根（既有问题，2026-10-02 起持续判红，非本轮引入）：调度已于 2026-10-04 改为轮次驱动
    （`due_tasks.py`；`MANUAL_ONLY` 明确 gates/sync_guard/proc_audit 不自动跑），而 G1 的
    stale/density 仍按**小时**判 ⇒ `density[sync_guard] 49.5h/24h`、`stale[keysync_extract] 33h/6h`
    永远无法转绿 —— 无修复路径，ACC-OPS-029/058 同族病。
    [ACC-OPS-092 2026-10-11 零定时器终态] 小时口径分支已**整体删除**（OS 计划任务已注销，
    没有任何驱动器按小时跑任务 ⇒ 回落它只会再造「有闸门、无修复路径」的结构性假红）。
    本用例钉住新口径三态：
      · MANUAL_ONLY 任务 ⇒ 明说「未判」（skipped，不进分母）；
      · DUE_ROUNDS 任务 ⇒ 按**轮次**判（宽限 3×；超限判红）；
      · 未受声明的任务 ⇒ **不可判**（untrusted；缺依赖不得当绿，也不回落已作废的小时口径）。
    """
    import types as _types
    import datetime as _dt
    import tempfile, shutil
    _mod = _load_mod_for_test("_dgen_gate_for_test_round", "diegin_gate.py")
    _now = _dt.datetime(2026, 10, 8, 12, 0, 0)
    # [ACC-OPS-092] JOBS 只剩「任务实体」（{"fn": ...}）—— 设计刻度已唯一归 due_tasks.rounds_for。
    _jobs = {n: {} for n in ("sync_guard", "doc_truth", "health_report", "custom_job")}
    _stub = _types.SimpleNamespace(
        JOBS=_jobs, _read_config=lambda: {},
        _load_state=lambda: {"last_run": {}, "history": [], "failures": [], "runs": {}})
    _lrr = {"health_report": 995, "doc_truth": 300, "custom_job": 900}
    _decl_full = {"due_rounds": {"health_report": 10, "custom_job": 40},
                  "manual_only": ("sync_guard", "doc_truth"), "round_now": 1000,
                  "last_run_round": dict(_lrr)}
    _decl_undeclared = {"due_rounds": {"health_report": 10},
                        "manual_only": ("sync_guard", "doc_truth"), "round_now": 1000,
                        "last_run_round": dict(_lrr)}
    _tmp = tempfile.mkdtemp(prefix="dgen_round_")
    # doc_truth 桩：本轮判的是轮次三态，不得让 doc_truth 的 rc=2（源库无解释器）把结论抬成 untrusted
    _ps = os.path.join(_tmp, "fake_doc_truth.ps1")
    io.open(_ps, "w", encoding="utf-8-sig").write("exit 0\n")
    _ol = (_mod._load_cron_module, _mod.BASELINE, _mod._read_os_schedule,
           _mod.CRON_STATE, _mod._load_due_declarations, _mod.DOC_TRUTH_PS)
    _mod.CRON_STATE = os.path.join(_tmp, "cron_state.json")
    io.open(_mod.CRON_STATE, "w", encoding="utf-8").write(
        json.dumps({"last_run": {}, "history": [], "failures": {}, "runs": {},
                    "last_run_round": dict(_lrr)}))
    try:
        _mod._load_cron_module = lambda: _stub
        _mod._read_os_schedule = lambda n="DGEN-Cron-Batch": None
        _mod.BASELINE = os.path.join(_tmp, "_no_baseline.json")
        _mod.DOC_TRUTH_PS = _ps
        _mod._load_due_declarations = lambda: _decl_full
        _r = _mod.gate_g1(now=_now)
        _mod._load_due_declarations = lambda: _decl_undeclared
        _r2 = _mod.gate_g1(now=_now)
    finally:
        (_mod._load_cron_module, _mod.BASELINE, _mod._read_os_schedule,
         _mod.CRON_STATE, _mod._load_due_declarations, _mod.DOC_TRUTH_PS) = _ol
        shutil.rmtree(_tmp, ignore_errors=True)

    _m = {x["id"]: x for x in (_r.get("checks") or [])}
    _m2 = {x["id"]: x for x in (_r2.get("checks") or [])}
    c1 = check("G1·轮次口径·MANUAL_ONLY 任务 ⇒ 明说「未判」且不再按小时判",
               _m.get("timing[sync_guard]", {}).get("skipped") is True
               and "不构成通过" in _m.get("timing[sync_guard]", {}).get("detail", "")
               and "density[sync_guard]" not in _m and "stale[sync_guard]" not in _m)
    c2 = check("G1·轮次口径·距上次 5 轮 / 设计 10 轮 ⇒ 通过",
               _m.get("rounds[health_report]", {}).get("ok") is True,
               str(_m.get("rounds[health_report]", {}).get("detail"))[:90])
    c3 = check("G1·轮次口径·第二个 MANUAL_ONLY 任务 ⇒ 明说未判且退出自动分母",
               _m.get("timing[doc_truth]", {}).get("skipped") is True
               and "rounds[doc_truth]" not in _m,
               str(_m.get("timing[doc_truth]", {}).get("detail"))[:90])
    c4 = check("G1·轮次口径·未受声明的任务 ⇒ untrusted（缺依赖不得当绿，也不回落时间口径）",
               _m2.get("timing[custom_job]", {}).get("untrusted") is True
               and "density[custom_job]" not in _m2 and "stale[custom_job]" not in _m2,
               str(_m2.get("timing[custom_job]", {}).get("detail"))[:80])
    c5 = check("G1·轮次口径·summary 把未判项单列",
               "另有 2 项未判" in (_r.get("summary") or ""), _r.get("summary"))
    return all([c1, c2, c3, c4, c5])


def test_gate_verdict_counting():
    """[ACC-OPS-092 2026-10-11 零定时器终态] 闸门「判据清单 → 结论」的计数口径（纯函数）。

    纪律两条，都必须有可判的钉子（而不是只活在门里的内联代码）：
      · **跳过 ≠ 通过**（ACC-OPS-065）：跳过项同时退出分子与分母，并在 summary 单列；
      · **不可判 ⇒ 整条闸门 untrusted**（本模块纪律 3）：外部读到的必须是「不可信」而非「判红」
        —— 两者修复路径完全不同（前者修依赖，后者修文档）。
    """
    _mod = _load_mod_for_test("_dgen_gate_for_test_vc", "diegin_gate.py")
    _V = _mod._verdict_from_checks

    _r1 = _V("G1", [{"id": "a", "ok": True}, {"id": "b", "ok": False}])
    c1 = check("计数·有判红 ⇒ fail 且 summary 只算判过项",
               _r1["verdict"] == _mod.VERDICT_FAIL and _r1["summary"] == "1/2 项通过",
               _r1.get("summary"))
    _r2 = _V("G1", [{"id": "a", "ok": True}, {"id": "m", "ok": True, "skipped": True}])
    c2 = check("计数·跳过项不进分母且单列",
               _r2["verdict"] == _mod.VERDICT_OK
               and _r2["summary"] == "1/1 项通过（另有 1 项未判·按需能力或样本不足）",
               _r2.get("summary"))
    _r3 = _V("G1", [{"id": "m", "ok": True, "skipped": True}])
    c3 = check("计数·全部跳过 ⇒ untrusted（什么都没判，不得当绿）",
               _r3["verdict"] == _mod.VERDICT_UNTRUSTED, _r3["verdict"])
    _r4 = _V("G1", [{"id": "u", "ok": False, "untrusted": True, "detail": "缺依赖"},
                    {"id": "a", "ok": True}])
    c4 = check("计数·单项不可判 ⇒ 整条 untrusted",
               _r4["verdict"] == _mod.VERDICT_UNTRUSTED and "不可判" in _r4["reason"],
               _r4["verdict"])
    return all([c1, c2, c3, c4])


def test_timerless_terminal_judges():
    """[ACC-OPS-092 2026-10-11 零定时器终态 / ACC-OPS-105 2026-10-13 外部观察者去定时]
    G1 的四条结构性判据必须与「全去时间化」同向，且**反转后仍能双向判**（只判一个方向 = 空壳闸门）。

      · `os_task`：驱动型计划任务 **不存在** 才通过 —— 原判据要求它**存在且按时触发**，与
        `TOOL\\diegin_timerless_check.ps1`（Ready 即判红）**互锁**：两个判据不可能同时绿
        （实测 2026-10-11：timerless rc=1「必须没有」 vs G1 13/13「必须有」）。
      · `watchdog`：外部观察者**链条**必须在位。**2026-10-13 改判** —— 旧口径「DGEN-Watchdog
        计划任务在位」已废除：那台 30 分钟任务在 `gates` 转 MANUAL_ONLY（无自动驱动）之后
        每 30 分钟产出**结构性假红**且全仓无人读（ACC-OPS-105）。新口径三环 = **执行体**
        （`TOOL\\diegin_watchdog.ps1`）+ **痕**（`watchdog_status.json`）+ **迭进之外的读者**
        （`00_入口\链审计_迭进.py`）；任一环被拿掉即判红（= 停摆将无人知晓，同 2026-09-13 的形状）。
      · `round_driver`：两个钩子必须挂载 `due_tasks.py`。**注销 OS 任务而无替代**是零定时器
        最危险的失败形态：静默停摆 + 无告警。
      · `round_tick`：轮次刻度必须真的在推进（否则「设计轮次」只是纸面数字）。
    """
    import types as _types
    import datetime as _dt
    import tempfile, shutil
    _mod = _load_mod_for_test("_dgen_gate_for_test_tl", "diegin_gate.py")
    _now = _dt.datetime(2026, 10, 11, 12, 0, 0)
    _real_base = _mod.BASE
    _tmp = tempfile.mkdtemp(prefix="dgen_timerless_")
    os.makedirs(os.path.join(_tmp, "config"))
    os.makedirs(os.path.join(_tmp, "hooks"))
    os.makedirs(os.path.join(_tmp, "var", "state"))
    shutil.copyfile(os.path.join(_real_base, "config", "config.toml"),
                    os.path.join(_tmp, "config", "config.toml"))
    for _h in ("diegin_session_start.ps1", "diegin_pre_reply.ps1"):
        shutil.copyfile(os.path.join(_real_base, "hooks", _h),
                        os.path.join(_tmp, "hooks", _h))
    io.open(os.path.join(_tmp, "var", "state", "self_mirror.json"), "w", encoding="utf-8").write(
        json.dumps({"round": 23963}))
    _ps = os.path.join(_tmp, "fake_doc_truth.ps1")
    io.open(_ps, "w", encoding="utf-8-sig").write("exit 0\n")
    # 外部观察者链条三件：**注入到临时目录**（判据要能被注入才算判据，否则只能靠改真实文件去验证）
    _wdps = os.path.join(_tmp, "diegin_watchdog.ps1")
    _chain = os.path.join(_tmp, "链审计_迭进.py")
    _rcpt = os.path.join(_tmp, "watchdog_status.json")
    for _f in (_wdps, _chain):
        io.open(_f, "w", encoding="utf-8").write("# stub\n")
    _receipt = {"verdict": "ok", "exit_code": 0, "round": 23963,
                "checks": [{"id": i} for i in ("round_scale_source", "round_driver_wired",
                                               "os_task_absent")]}
    io.open(_rcpt, "w", encoding="utf-8").write(json.dumps(_receipt))
    _lrr = {"health_report": 23960}
    _stub = _types.SimpleNamespace(
        JOBS={"health_report": {}}, _read_config=lambda: {},
        _load_state=lambda: {"last_run": {}, "history": [], "failures": [], "runs": {},
                             "last_run_round": dict(_lrr)})
    _decl = {"due_rounds": {"health_report": 10}, "manual_only": (),
             "round_now": 23963, "last_run_round": dict(_lrr)}
    _drv = {"last": _now.isoformat(), "next": _now.isoformat(), "result": 0,
            "missed": 0, "rep": "PT30M"}
    _ol = (_mod._load_cron_module, _mod.BASE, _mod._read_os_schedule,
           _mod.CRON_STATE, _mod._load_due_declarations, _mod.DOC_TRUTH_PS,
           _mod.WATCHDOG_PS, _mod.WATCHDOG_RECEIPT, _mod.CHAIN_AUDIT_PS)
    _mod.CRON_STATE = os.path.join(_tmp, "var", "state", "cron_state.json")
    io.open(_mod.CRON_STATE, "w", encoding="utf-8").write(
        json.dumps({"last_run": {}, "history": [], "failures": {}, "runs": {},
                    "last_run_round": dict(_lrr)}))
    try:
        _mod._load_cron_module = lambda: _stub
        _mod.BASE = _tmp
        _mod._load_due_declarations = lambda: _decl
        _mod.DOC_TRUTH_PS = _ps
        _mod.WATCHDOG_PS, _mod.WATCHDOG_RECEIPT, _mod.CHAIN_AUDIT_PS = _wdps, _rcpt, _chain
        # ① 终态**未**达成：驱动任务在位 ⇒ os_task 判红；同时**痕被拿掉** ⇒ watchdog 判红
        _mod._read_os_schedule = lambda n="DGEN-Cron-Batch": (_drv if n == "DGEN-Cron-Batch" else None)
        os.remove(_rcpt)
        _bad = _mod.gate_g1(now=_now)
        # ①b 链条的**另一环**：痕回来了、但「迭进之外的读者」被拿掉 ⇒ 仍必须判红
        io.open(_rcpt, "w", encoding="utf-8").write(json.dumps(_receipt))
        os.remove(_chain)
        _bad2 = _mod.gate_g1(now=_now)
        io.open(_chain, "w", encoding="utf-8").write("# stub\n")
        # ② 终态达成：驱动任务不存在 + 链条齐备
        _mod._read_os_schedule = lambda n="DGEN-Cron-Batch": None
        _ok = _mod.gate_g1(now=_now)
    finally:
        (_mod._load_cron_module, _mod.BASE, _mod._read_os_schedule,
         _mod.CRON_STATE, _mod._load_due_declarations, _mod.DOC_TRUTH_PS,
         _mod.WATCHDOG_PS, _mod.WATCHDOG_RECEIPT, _mod.CHAIN_AUDIT_PS) = _ol
        shutil.rmtree(_tmp, ignore_errors=True)

    _b = {x["id"]: x for x in (_bad.get("checks") or [])}
    _b2 = {x["id"]: x for x in (_bad2.get("checks") or [])}
    _g = {x["id"]: x for x in (_ok.get("checks") or [])}
    c1 = check("零定时器终态·驱动任务在位 ⇒ os_task 判红（终态被破坏）",
               _b.get("os_task", {}).get("ok") is False,
               str(_b.get("os_task", {}).get("detail"))[:90])
    c2 = check("外部观察者·链条任一环被拿掉（痕 / 迭进之外的读者）⇒ watchdog 判红",
               _b.get("watchdog", {}).get("ok") is False
               and _b2.get("watchdog", {}).get("ok") is False,
               "痕缺失=%s / 读者缺失=%s" % (_b.get("watchdog", {}).get("ok"),
                                        _b2.get("watchdog", {}).get("ok")))
    c3 = check("零定时器终态·终态达成 ⇒ os_task / watchdog 双双通过且整条 G1 = ok",
               _g.get("os_task", {}).get("ok") is True
               and _g.get("watchdog", {}).get("ok") is True
               and _ok.get("verdict") == _mod.VERDICT_OK,
               "os_task=%s / watchdog=%s / verdict=%s"
               % (_g.get("os_task", {}).get("ok"), _g.get("watchdog", {}).get("ok"),
                  _ok.get("verdict")))
    c4 = check("零定时器终态·round_driver 挂在两个钩子上（注销 OS 任务后有替代）",
               _g.get("round_driver", {}).get("ok") is True,
               str(_g.get("round_driver", {}).get("detail"))[:90])
    c5 = check("零定时器终态·round_tick 证明轮次刻度在推进",
               _g.get("round_tick", {}).get("ok") is True,
               str(_g.get("round_tick", {}).get("detail"))[:90])
    return all([c1, c2, c3, c4, c5])


def test_not_executed_not_judged_as_failure():
    """[DGEN 2026-10-08 ACC-OPS-090] 「命令未执行」⇒ 不得记成执行者失误（两类信号）。

    ① 平台安全策略拒绝：harness 对「枚举 → 管道删除」一类跨壳命令直接拒绝执行，文案为
       `<cmd> ... rejected: blocked by policy`（会话 jsonl 内 174 次 / 4 个会话）。
    ② 迭进自身阻断：`Command blocked by PreToolUse hook: …` 被平台当工具输出回灌 ⇒
       「被自己拦住」也记一条 command_failure ⇒ 计数不降 ⇒ 解锁后立刻重新锁死
       （2026-10-08 12:27 / 12:37 / 12:38 实测三轮）。
    """
    from evo.error_detector import ErrorDetector, _not_executed_notice
    det = ErrorDetector()

    def run(cmd, code, out="", err=""):
        det._exempt_reason = ""
        return det.check_cmd(cmd, code, out, err, 1000)

    _cmd = "Get-ChildItem -LiteralPath 'E:\\\\项目' -Filter '*.err' -Force | Remove-Item -Force"
    _pol = _cmd + '" rejected: blocked by policy'
    _blk = "Command blocked by PreToolUse hook: [一二不过三] ... ｜ [可自救] ..."
    _r = run(_cmd, 1, "", _pol)
    _c1 = check("未执行·平台策略拒绝 ⇒ 不判失败（reason=not_executed:platform_policy_reject）",
                _r is None and det._exempt_reason == "not_executed:platform_policy_reject",
                "reason=%s" % det._exempt_reason)
    _r = run(_cmd, 1, "", _blk)
    _c2 = check("未执行·迭进自身阻断 ⇒ 不判失败（reason=not_executed:dgen_self_block）",
                _r is None and det._exempt_reason == "not_executed:dgen_self_block",
                "reason=%s" % det._exempt_reason)
    _r = run("somecmd --flag", 1, "", "boom: real failure")
    _c3 = check("未执行·普通失败 ⇒ 口径不变（仍判 command_failure）",
                isinstance(_r, dict) and _r.get("error") == "command_failure")
    _r = run(_cmd, 1, "", ("x" * 9000) + "\n" + _pol)
    _c4 = check("未执行·超长响应（疑似读到含该词的日志）⇒ 仍判失败",
                isinstance(_r, dict) and _r.get("error") == "command_failure")
    _r = run(_cmd, 1, "", _pol + "\n" + ("y" * 400))
    _c5 = check("未执行·策略短语不在尾部 200 字符内 ⇒ 仍判失败",
                isinstance(_r, dict) and _r.get("error") == "command_failure")
    _r = run(_cmd, 1, "", ("z" * 400) + "\n" + _blk)
    _c6 = check("未执行·阻断提示不在头部 200 字符内（读到日志中段）⇒ 仍判失败",
                isinstance(_r, dict) and _r.get("error") == "command_failure")
    _r = run(_cmd, 0, "", _blk)
    _c7 = check("未执行·exit=0 ⇒ 与非零路径无关（不留豁免标记）",
                _r is None and det._exempt_reason == "")
    _r = run(_cmd, None, "", _blk)
    _c8 = check("未执行·退出码未知 ⇒ 仍走 exit_unknown（不猜）",
                _r is None and det._exempt_reason == "exit_unknown")
    _c9 = check("未执行·判据边界（空/纯空白 ⇒ 不命中；两类真实形态 ⇒ 分类正确）",
                (not _not_executed_notice("")) and (not _not_executed_notice("   "))
                and _not_executed_notice(_pol) == "platform_policy_reject"
                and _not_executed_notice(_blk) == "dgen_self_block")
    return all([_c1, _c2, _c3, _c4, _c5, _c6, _c7, _c8, _c9])


def test_designed_exit_engine_hook_parity():
    """契约锁（ACC-OPS-090）：设计退出码声明表 **引擎 ↔ 钩子** 必须逐条同口径。

    为什么需要：两处声明表是**同一契约的两个实现**，任一单边改动都会让「一边豁免、一边照记 strike」
    （ACC-OPS-083 已把这条纪律写进注释，但此前没有任何判据**钉住**它）。本用例把契约变成可判的量。
    """
    import re as _re
    from evo.error_detector import DESIGNED_EXIT_PATTERNS
    _root = None
    for _cand in (os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  os.path.join(os.environ.get("CODEX_HOME", ""), "diegin")):
        if _cand and os.path.isdir(os.path.join(_cand, "hooks")):
            _root = _cand
            break
    if not _root:
        return check("契约锁·设计退出码·运行体 hooks/ 可定位（非运行体环境 ⇒ 跳过）", True)
    _hp = os.path.join(_root, "hooks", "diegin_post_tool.ps1")
    if not os.path.isfile(_hp):
        return check("契约锁·设计退出码·钩子文件存在", False, _hp)
    _txt = io.open(_hp, encoding="utf-8-sig", newline="").read()
    _m = _re.search(r"\$script:DGEN_DESIGNED_EXIT = @\((.*?)\n\)", _txt, _re.S)
    if not _m:
        return check("契约锁·设计退出码·钩子声明表可解析", False, "未匹配到 $script:DGEN_DESIGNED_EXIT 块")
    _hook = []
    for _line in _m.group(1).split("\n"):
        _line = _line.strip()
        if not _line.startswith("@{"):
            continue
        _em = _re.match(r"@\{\s*P\s*=\s*'((?:[^']|'')*)'\s*;\s*S\s*=\s*@\(([^)]*)\)\s*;\s*X\s*=\s*(\$null|@\(([^)]*)\))\s*\}", _line)
        if not _em:
            return check("契约锁·设计退出码·钩子条目可解析", False, _line[:70])
        _pat = _em.group(1).replace("''", "'")
        _subs = tuple(_s.strip().strip("'") for _s in _em.group(2).split(",") if _s.strip())
        _ex = None if _em.group(3) == "$null" else tuple(int(_v.strip()) for _v in (_em.group(4) or "").split(",") if _v.strip())
        _hook.append((_pat, _subs, _ex))
    _norm = lambda _s: _s.replace('\\"', '"').strip()
    _eng = [(_norm(_p), tuple(_s), (None if _x is None else tuple(_x))) for _p, _s, _x in DESIGNED_EXIT_PATTERNS]
    _hk = [(_norm(_p), _s, _x) for _p, _s, _x in _hook]
    _c1 = check("契约锁·设计退出码·条数一致（引擎 ↔ 钩子）", len(_eng) == len(_hk),
                "engine=%d hook=%d" % (len(_eng), len(_hk)))
    _c2 = check("契约锁·设计退出码·逐条同口径（正则 / 子命令 / 允许退出码）", _eng == _hk,
                ("engine=%s hook=%s" % (_eng, _hk)) if _eng != _hk else "%d 条逐条相同" % len(_eng))
    _restricted = [(_p, _x) for _p, _s, _x in _eng if _x is not None]
    _c3 = check("契约锁·设计退出码·受限豁免恰好只有搜索族（未误放宽其他入口）",
                len(_restricted) == 3 and all(_x == (1,) for _p, _x in _restricted),
                "restricted=%s" % _restricted)
    return all([_c1, _c2, _c3])


def test_audit_staging_same_ruler():
    """[ACC-OPS-111 · 2026-10-14] staging 陈旧判定同尺化——判据必须**双向可判**。
    病根（实测）：diegin_self_check 11c) 早已改「80 轮」，而 audit_staging 仍用 age_days>14（墙钟）
    ⇒ 自检让人去清理、清理器回「还年轻」（archived=0/kept=1），判红无修复路径。
    三条判据：正例（超 80 轮未触发 ⇒ 归档）/ 负例（年轻 ⇒ 不误杀）/ 退化（轮次不可折算 ⇒ 保守保留），
    外加同源锁（清理器复用自检同一函数与常量，防两把尺再次分叉）。"""
    import io, os, sys, json, runpy
    _eng = os.path.dirname(os.path.abspath(__file__))
    if _eng not in sys.path:
        sys.path.insert(0, _eng)
    from diegin_self_check import STALE_STAGING_ROUNDS as _STALE
    import diegin_self_check as _SSC

    _FAKE_ROUND = 100000
    _stale_id = "accops111_case_stale"
    _young_id = "accops111_case_young"
    _deg_id = "accops111_case_unknown"

    class _Rule(object):
        def __init__(self, rid, cr=None):
            self.id = rid
            self.lifecycle_status = "staging"
            self.triggered_count = 0
            if cr is not None:
                self.created_round = cr

    class _StubEngine(object):
        def __init__(self, rules):
            self._rules = rules
            self.updates = []
        def get_interceptions(self, active_only=False):
            return list(self._rules)
        def get_patterns(self, active_only=False):
            return []
        def update_interception(self, rid, **kw):
            self.updates.append((rid, dict(kw)))
            for _x in self._rules:
                if getattr(_x, "id", "") == rid:
                    for _k, _v in kw.items():
                        setattr(_x, _k, _v)
            return True
        def save_all(self, force=False):
            return True

    _rules = [_Rule(_stale_id), _Rule(_young_id), _Rule(_deg_id)]
    _stub = _StubEngine(_rules)

    class _Cap(io.TextIOBase):
        def __init__(self):
            self.buffer = io.BytesIO()
        def write(self, s):
            return self.buffer.write(str(s).encode("utf-8"))
        @property
        def encoding(self):
            return "utf-8"

    import evo.main as _M
    _cap = _Cap()
    _orig_ctx = _SSC._self_check_round_ctx
    _orig_eng = getattr(_M, "_get_engine", None)
    _saved_argv = list(sys.argv)
    _saved_stdout = sys.stdout
    _out = ""
    try:
        # 基准轮次只走 holder_state.rule_created_rounds（InterceptionRule 不带 created_round 字段，
        # 该表即生产侧唯一来源；此处按同一口径构造），第三条完全无基准。
        _SSC._self_check_round_ctx = (lambda: (_FAKE_ROUND,
                                               {_stale_id: _FAKE_ROUND - 200,
                                                _young_id: _FAKE_ROUND - 5}))
        _M._get_engine = (lambda: _stub)
        sys.argv = ["call_diegin.py", "audit_staging"]
        sys.stdout = _cap
        try:
            runpy.run_path(os.path.join(_eng, "call_diegin.py"), run_name="__main__")
        except SystemExit:
            pass
        try:
            sys.stdout.flush()
        except Exception:
            pass
        try:
            _out = _cap.buffer.getvalue().decode("utf-8", "replace")
        except Exception:
            _out = ""
    finally:
        _SSC._self_check_round_ctx = _orig_ctx
        if _orig_eng is not None:
            _M._get_engine = _orig_eng
        sys.argv = _saved_argv
        sys.stdout = _saved_stdout

    _res = {}
    try:
        _res = json.loads(_out[_out.index("{"):_out.rindex("}") + 1])
    except Exception:
        _res = {}

    def _st(rid):
        for _x in _rules:
            if _x.id == rid:
                return _x.lifecycle_status
        return ""

    c1 = check("[ACC-OPS-111] 正例·staging 超 80 轮未触发 ⇒ 归档",
               _st(_stale_id) == "archived",
               "status=%s" % _st(_stale_id))
    c2 = check("[ACC-OPS-111] 负例·年轻 staging 不误杀（保持 staging）",
               _st(_young_id) == "staging",
               "status=%s" % _st(_young_id))
    c3 = check("[ACC-OPS-111] 退化·轮次不可折算 ⇒ 保守保留（不误删）",
               _st(_deg_id) == "staging",
               "status=%s" % _st(_deg_id))
    c4 = check("[ACC-OPS-111] 清理器自报口径与状态一致（archived=1/kept=2）",
               _res.get("archived") == 1 and _res.get("kept") == 2,
               "res=%s" % json.dumps(_res, ensure_ascii=False))

    _src = io.open(os.path.join(_eng, "call_diegin.py"), encoding="utf-8").read()
    _blk = _src[_src.index('mode == "audit_staging"'):]
    _blk = _blk[:_blk.index('elif mode == "audit_evidence"')]
    _body = _blk
    if '"""' in _body:                      # 去文档串：注释/文档里**提到**旧尺不算用旧尺
        _q1 = _body.index('"""')
        _q2 = _body.index('"""', _q1 + 3)
        _body = _body[:_q1] + _body[_q2 + 3:]
    _body = "\n".join(_l for _l in _body.splitlines() if not _l.strip().startswith("#"))
    c5 = check("[ACC-OPS-111] 同尺化·清理器代码复用自检函数与常量（且无 age_days 墙钟判据）",
               ("_sc_cr(" in _body) and ("_STALE_STAGING_ROUNDS" in _body)
               and ("age_days" not in _body))
    _ssc = io.open(os.path.join(_eng, "diegin_self_check.py"), encoding="utf-8").read()
    c6 = check("[ACC-OPS-111] 同尺化·自检侧引用同一常量（阈值唯一真源 = 80 轮）",
               ("STALE_STAGING_ROUNDS = 80" in _ssc)
               and ("_rnd2 - _cr2 > STALE_STAGING_ROUNDS" in _ssc)
               and (_STALE == 80))
    return c1 and c2 and c3 and c4 and c5 and c6

def test_detect_pending_cross_session():
    """[ACC-OPS-115 · 2026-10-14] DETECT pending 队列**跨会话**解析 —— 判据必须双向可判。

    病根（实测）：`detect_pending.json` 是**全局**队列（跨会话/跨线程），而回扫只用**本会话**转录
    ⇒ 别的会话（含自动化会话）留下的条目永远解析不到，`tries` 耗尽后被记成**假「真退化」**
    （实测 id=call_00_8MZhantodSnJNJ67lm3D6788：来源会话转录里 `Process exited with code 0` 明明在，
    只是没人拿正确文件去查；来源会话 33 秒后即结束 ⇒ 无同会话回扫，属**必然**路径）。
    修法：入队时记条目**自己的**来源转录（tpath）；回扫优先用 `tpath`；来源转录不可读 ⇒ 记 `unresolvable`
    （**不可判**），**不得**计入 fail（否则判据噪音淹掉真信号，同 ACC-OPS-025 家族）。

    判据：P1 正例（异会话可解析 ⇒ ok 且队列清空）／N1 负例（转录在但 id 不在 ⇒ 仍记 fail，非恒绿空壳）
    ／D1 退化（来源转录不可读 ⇒ unresolvable 且不混入 fail）／B1 边界（无 tpath 的旧条目 ⇒ 同样不可判）
    ／契约锁（入队调用点必须带 -Tpath，防「函数改了、调用点没改」）。
    """
    import io as _io, os as _os, re as _re, json as _json, subprocess as _sp, tempfile as _tf
    _root = None
    for _cand in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                  _os.path.join(_os.environ.get("CODEX_HOME", ""), "diegin")):
        if _cand and _os.path.isdir(_os.path.join(_cand, "hooks")):
            _root = _cand
            break
    if not _root:
        return check("[ACC-OPS-115] DETECT 跨会话解析（非运行体环境 ⇒ 跳过）", True)
    _hp = _os.path.join(_root, "hooks", "diegin_post_tool.ps1")
    if not _os.path.isfile(_hp):
        return check("[ACC-OPS-115] DETECT 跨会话解析·钩子存在", False, _hp)
    _txt = _io.open(_hp, encoding="utf-8-sig", newline="").read()
    # The harness extracts only named production functions. Keep helper
    # dependencies here as well; otherwise Update-DetectHealth fails silently
    # and the test measures a missing fixture, not the hook contract.
    _need = ("Write-AtomicFile", "ConvertTo-SafeCounter", "Add-NoBOMLog",
             "Get-TranscriptExitCode", "Test-TranscriptCallSeen", "Resolve-TranscriptPath",
             "Update-DetectHealth", "Add-PendingDetect", "Add-DetectDropped",
             "Resolve-PendingDetect")
    _fns = []
    for _n in _need:
        _m = _re.search(r"(?ms)^function\s+" + _re.escape(_n) + r"\b.*?(?=^function\s|\Z)", _txt)
        if not _m:
            return check("[ACC-OPS-115] DETECT 跨会话解析·钩子函数可定位(%s)" % _n, False, "未匹配到函数")
        _fns.append(_m.group(0))
    _sh = None
    for _cand in ("pwsh", "powershell.exe"):
        try:
            _sp.run([_cand, "-NoProfile", "-Command", "exit 0"], capture_output=True, timeout=90)
            _sh = _cand
            break
        except Exception:
            continue
    if not _sh:
        return check("[ACC-OPS-115] DETECT 跨会话解析（本机无 PowerShell ⇒ 跳过）", True)
    _tmp = _tf.mkdtemp(prefix="accops115_")
    _good = _os.path.join(_tmp, "tr_good.jsonl")
    _other = _os.path.join(_tmp, "tr_other.jsonl")
    _m1 = {"type": "response_item", "ordinal": 2, "payload": {"type": "function_call_output",
           "call_id": "id_good", "output": "Process exited with code 0\n"}}
    _m2 = {"type": "response_item", "ordinal": 4, "payload": {"type": "function_call_output",
           "call_id": "id_other", "output": "Process exited with code 0\n"}}
    _io.open(_good, "w", encoding="utf-8", newline="").write(_json.dumps(_m1, ensure_ascii=False) + "\n")
    _io.open(_other, "w", encoding="utf-8", newline="").write(_json.dumps(_m2, ensure_ascii=False) + "\n")
    _missing = _os.path.join(_tmp, "tr_does_not_exist.jsonl")
    _grow = _os.path.join(_tmp, "tr_grow.jsonl")
    _static = _os.path.join(_tmp, "tr_static.jsonl")
    for _fp in (_grow, _static):
        _io.open(_fp, "w", encoding="utf-8", newline="").write("seed\n")
    _bg = _os.path.join(_tmp, "tr_bg.jsonl")
    _m3 = {"type": "response_item", "ordinal": 6, "payload": {"type": "function_call_output",
           "call_id": "id_bg", "output": "Chunk ID: aa11\nWall time: 10.0 seconds\nProcess running with session ID 29812\n"}}
    _io.open(_bg, "w", encoding="utf-8", newline="").write(_json.dumps(_m3, ensure_ascii=False) + "\n")
    _harness = (
        "$ErrorActionPreference = \"Stop\"\n"
        "$script:utf8NoBOM = New-Object System.Text.UTF8Encoding($false)\n"
        "$g_pr = $null\n"
        "function _Root { param([string]$n) $rt = Join-Path '@@TMP@@' $n; "
        "New-Item -ItemType Directory -Force -Path (Join-Path $rt \"var\\state\") | Out-Null; return $rt }\n"
        "function _Health { param([string]$r) $p = Join-Path $r \"var\\state\\detect_health.json\"; "
        "if (-not (Test-Path $p)) { return [PSCustomObject]@{total_ok=0;consecutive_unknown=0;total_unknown=0;total_unresolvable=0} }; "
        "return [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json }\n"
        "function _Pend { param([string]$r) $p = Join-Path $r \"var\\state\\detect_pending.json\"; "
        "if (-not (Test-Path $p)) { return 0 }; $q = [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json; "
        "if (-not $q -or -not $q.pending) { return 0 }; return @($q.pending).Count }\n"
        "function _Log { param([string]$r) $p = Join-Path $r \"var\\logs\\audit.log\"; "
        "if (Test-Path $p) { return [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) }; return \"\" }\n"
        + "\n" + "\n".join(_fns) + "\n"
        + "$R = @{}\n"
        + "try { $rt = _Root 'p1'; Add-PendingDetect -Root $rt -Id 'id_good' -Tool 'Bash' -Cmd 'echo hi' -Analyzed $false -Tpath '@@GOOD@@'; "
          "Resolve-PendingDetect -Root $rt -AuditLog (Join-Path $rt 'var\\logs\\audit.log') -PythonExe 'C:\\__none__.exe' -EnginePy 'x' -TranscriptPath '@@OTHER@@'; "
          "$h = _Health $rt; $R.p1 = [PSCustomObject]@{ pending=(_Pend $rt); total_ok=[int]$h.total_ok; consec=[int]$h.consecutive_unknown; "
          "unknown=[int]$h.total_unknown; unres=[int]$h.total_unresolvable; late=((_Log $rt) -match 'exit_resolved_late') } } "
          "catch { $R.p1 = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "try { $rt = _Root 'n1'; Add-PendingDetect -Root $rt -Id 'id_absent' -Tool 'Bash' -Cmd 'echo hi' -Analyzed $false -Tpath '@@GROW@@'; "
          "1..8 | ForEach-Object { Resolve-PendingDetect -Root $rt -AuditLog (Join-Path $rt 'var\\logs\\audit.log') -PythonExe 'C:\\__none__.exe' -EnginePy 'x' -TranscriptPath '@@GROW@@' }; "
          "Add-Content -Path '@@GROW@@' -Value 'grow'; "
          "Resolve-PendingDetect -Root $rt -AuditLog (Join-Path $rt 'var\\logs\\audit.log') -PythonExe 'C:\\__none__.exe' -EnginePy 'x' -TranscriptPath '@@GROW@@'; "
          "$h = _Health $rt; $R.n1 = [PSCustomObject]@{ pending=(_Pend $rt); total_ok=[int]$h.total_ok; consec=[int]$h.consecutive_unknown; "
          "unknown=[int]$h.total_unknown; unres=[int]$h.total_unresolvable; dropped=((_Log $rt) -match 'pending_drop') } } "
          "catch { $R.n1 = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "try { $rt = _Root 'n1b'; Add-PendingDetect -Root $rt -Id 'id_absent2' -Tool 'Bash' -Cmd 'echo hi' -Analyzed $false -Tpath '@@STATIC@@'; "
          "1..9 | ForEach-Object { Resolve-PendingDetect -Root $rt -AuditLog (Join-Path $rt 'var\\logs\\audit.log') -PythonExe 'C:\\__none__.exe' -EnginePy 'x' -TranscriptPath '@@STATIC@@' }; "
          "$h = _Health $rt; $R.n1b = [PSCustomObject]@{ pending=(_Pend $rt); consec=[int]$h.consecutive_unknown; "
          "unknown=[int]$h.total_unknown; unres=[int]$h.total_unresolvable; dropped=((_Log $rt) -match 'pending_drop') } } "
          "catch { $R.n1b = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "try { $rt = _Root 'd1'; Add-PendingDetect -Root $rt -Id 'id_x' -Tool 'Bash' -Cmd 'echo hi' -Analyzed $false -Tpath '@@MISSING@@'; "
          "Resolve-PendingDetect -Root $rt -AuditLog (Join-Path $rt 'var\\logs\\audit.log') -PythonExe 'C:\\__none__.exe' -EnginePy 'x' -TranscriptPath '@@GOOD@@'; "
          "$h = _Health $rt; $R.d1 = [PSCustomObject]@{ pending=(_Pend $rt); total_ok=[int]$h.total_ok; consec=[int]$h.consecutive_unknown; "
          "unknown=[int]$h.total_unknown; unres=[int]$h.total_unresolvable; tagged=((_Log $rt) -match 'pending_unresolvable') } } "
          "catch { $R.d1 = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "try { $rt = _Root 'b1'; Add-PendingDetect -Root $rt -Id 'id_legacy' -Tool 'Bash' -Cmd 'echo hi' -Analyzed $false; "
          "Resolve-PendingDetect -Root $rt -AuditLog (Join-Path $rt 'var\\logs\\audit.log') -PythonExe 'C:\\__none__.exe' -EnginePy 'x' -TranscriptPath '@@GOOD@@'; "
          "$h = _Health $rt; $R.b1 = [PSCustomObject]@{ pending=(_Pend $rt); consec=[int]$h.consecutive_unknown; "
          "unknown=[int]$h.total_unknown; unres=[int]$h.total_unresolvable; tagged=((_Log $rt) -match 'pending_unresolvable') } } "
          "catch { $R.b1 = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "try { $rt = _Root 'p2'; Add-PendingDetect -Root $rt -Id 'id_bg' -Tool 'Bash' -Cmd 'echo hi' -Analyzed $false -Tpath '@@BG@@'; "
          "Resolve-PendingDetect -Root $rt -AuditLog (Join-Path $rt 'var\\logs\\audit.log') -PythonExe 'C:\\__none__.exe' -EnginePy 'x' -TranscriptPath '@@GOOD@@'; "
          "$h = _Health $rt; $R.p2 = [PSCustomObject]@{ pending=(_Pend $rt); total_ok=[int]$h.total_ok; consec=[int]$h.consecutive_unknown; "
          "unknown=[int]$h.total_unknown; unres=[int]$h.total_unresolvable; tagged=((_Log $rt) -match 'pending_unresolvable') } } "
          "catch { $R.p2 = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "$R | ConvertTo-Json -Depth 6 -Compress\n"
    ).replace("@@TMP@@", _tmp).replace("@@GOOD@@", _good).replace("@@OTHER@@", _other).replace("@@MISSING@@", _missing).replace("@@BG@@", _bg).replace("@@GROW@@", _grow).replace("@@STATIC@@", _static)
    _harness = _harness.replace("\r\n", "\n")
    _hs = _os.path.join(_tmp, "harness.ps1")
    _io.open(_hs, "w", encoding="utf-8-sig", newline="\r\n").write(_harness)
    _err = None
    _out = ""
    try:
        _pr = _sp.run([_sh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", _hs],
                      capture_output=True, timeout=300)
        _out = (_pr.stdout or b"").decode("utf-8", "replace")
        _err = (_pr.stderr or b"").decode("utf-8", "replace")
        _rc = _pr.returncode
    except Exception as _e:
        _rc, _err, _out = -1, str(_e), ""
    _res = None
    for _ln in reversed(_out.strip().splitlines()):
        try:
            _res = _json.loads(_ln)
            break
        except Exception:
            continue
    if not isinstance(_res, dict):
        return check("[ACC-OPS-115] DETECT 跨会话解析·判据可跑（钩子函数在此宿主机可执行）", False,
                     "rc=%s out=%s err=%s" % (_rc, _out[-200:].replace("\n", " "), (_err or "")[-200:].replace("\n", " ")))

    def _g(_k, _f):
        _d = _res.get(_k) or {}
        return _d.get(_f) if "error" not in _d else None
    _p1, _n1, _d1, _b1 = _res.get("p1") or {}, _res.get("n1") or {}, _res.get("d1") or {}, _res.get("b1") or {}
    _p2 = _res.get("p2") or {}
    _c1 = check("[ACC-OPS-115] P1 正例·异会话可解析来源条目（ok 且队列清空）",
                _g("p1", "consec") == 0 and _g("p1", "total_ok") == 1 and _g("p1", "unknown") == 0
                and _g("p1", "pending") == 0 and _g("p1", "late") is True, "p1=%s" % _json.dumps(_p1, ensure_ascii=False))
    _n1b = _res.get("n1b") or {}
    _c2 = check("[ACC-OPS-120] N1a 负例·转录**已推进**而输出始终未落 ⇒ 仍记 fail＋丢弃（非恒绿空壳）",
                _g("n1", "unknown") == 1 and _g("n1", "consec") == 1 and _g("n1", "pending") == 0
                and _g("n1", "dropped") is True, "n1=%s" % _json.dumps(_n1, ensure_ascii=False))
    _c2b = check("[ACC-OPS-120] N1b 边界·转录**从未推进** ⇒ 不可判（不得记 fail、不得静默丢弃）",
                 _g("n1b", "unres") == 1 and _g("n1b", "unknown") == 0 and _g("n1b", "consec") == 0
                 and _g("n1b", "dropped") is False, "n1b=%s" % _json.dumps(_n1b, ensure_ascii=False))
    _c3 = check("[ACC-OPS-115] D1 退化·来源转录不可读 ⇒ unresolvable，不混入 fail",
                _g("d1", "unres") == 1 and _g("d1", "consec") == 0 and _g("d1", "unknown") == 0
                and _g("d1", "tagged") is True and _g("d1", "pending") == 0, "d1=%s" % _json.dumps(_d1, ensure_ascii=False))
    _c4 = check("[ACC-OPS-115] B1 边界·无 tpath 的旧条目 ⇒ 同样不可判（不得记 fail）",
                _g("b1", "unres") == 1 and _g("b1", "consec") == 0 and _g("b1", "unknown") == 0
                and _g("b1", "tagged") is True, "b1=%s" % _json.dumps(_b1, ensure_ascii=False))
    _lock = bool(_re.search(r"Add-PendingDetect\s+-Root[^\n]*-Tpath", _txt))
    _c5 = check("[ACC-OPS-115] 契约锁·入队调用点带 -Tpath（防「函数改了、调用点没改」）",
                _lock,
                "入队调用点 -Tpath = %s" % ("已绑定" if _lock else "缺失"))
    _c6 = check("[ACC-OPS-117] P2 正例·转录已含该调用但无退出码 ⇒ 不可判（unresolvable，不记 fail）",
                _g("p2", "unres") == 1 and _g("p2", "consec") == 0 and _g("p2", "unknown") == 0
                and _g("p2", "pending") == 0 and _g("p2", "tagged") is True, "p2=%s" % _json.dumps(_p2, ensure_ascii=False))
    _lock7 = bool(_re.search(r"if \(Test-TranscriptCallSeen -TranscriptPath \$etp -ToolUseId \$eid\)", _txt))
    _c7 = check("[ACC-OPS-117] 契约锁·不可判判定复用转录扫描（防「又拿本会话转录猜」）",
                _lock7,
                "Resolve-PendingDetect 复用 Test-TranscriptCallSeen = %s" % ("有" if _lock7 else "无"))
    _lock8 = bool(_re.search(r"if \(-not \$hasExit -and \$toolUseId -and -not \$bgSession(?:\s+-and\s+-not\s+\$coordinationReadonly)?\)", _txt)) \
             and bool(_re.search(r"Process running with session ID", _txt))
    _c8 = check("[ACC-OPS-117] 契约锁·会话型后台运行不入 pending（bgSession 守卫在）",
                _lock8,
                "bgSession 守卫 = %s" % ("在" if _lock8 else "缺失"))
    return all([_c1, _c2, _c2b, _c3, _c4, _c5, _c6, _c7, _c8])



def test_strike_cause_signature():
    """[ACC-OPS-118 2026-10-14] 一二不过三·**桶 vs 成因**分立 —— 唤醒/升级要求**同因**证据，而非同桶计数。

    病根（实测）：`command_failure` 是「任意非零退出」的**桶**（catch-all）。把「路径猜错」「命令名写错」
    「自检脚本 assert 失败」与**真失误**记在同一个 `error_type` 上 ⇒ 三次互不相干的失误即被当成
    「同一错误复发三次」并升级为全通道冻结（本轮实测两次：探路失败 / 补丁脚本 assert 失败）。
    律令本义是「**同一错误**：初错立规→再错固规→三错请裁决」，不是「同一**桶**」。

    改法：`record_self_error` 引入**成因签名**（`cause_signature`）—— 归一化命令类（可执行/cmdlet 名 +
    形状摘要）＋ 错型；**不含**时间戳（ACC-OPS-033：模式 id 含时间戳 ⇒ 同类每次复发都新建副本）。
    升级链刻度 `sn` 由「桶累计」改为「**同签名连续次数**」；桶累计仍照常写 `count`（审计口径不变、只增不减）。

    判据：C1 正例（同因 3 次 ⇒ 仍升三错级，**不放宽**）／C2 负例（同桶 3 条**异因** ⇒ 不得升级、不得写 override）
    ／C3 退化（成因不可判 ⇒ 独立计 `sig_unresolvable`，不升级、**不静默丢弃**）／C4 边界（签名对同因稳定、
    对异因可分 ⇒ 时间戳不入签名）。
    """
    import tempfile, shutil
    import json as _json
    _evo_dir = os.path.join(os.path.dirname(__file__), "evo")
    if _evo_dir not in sys.path:
        sys.path.insert(0, _evo_dir)
    try:
        from evo.tracker import BehaviorTracker, cause_signature
    except Exception as _ie:
        return check("[ACC-OPS-118] 桶/成因分立·判据可跑（cause_signature 可导入）", False,
                     "import failed: %s" % _ie)

    class _FakeRE:
        def get_interception_by_id(self, rid): return None
        def get_interceptions(self, active_only=True): return []
        def get_pattern_by_id(self, pid): return None
        def add_pattern(self, pattern, auto_save=False): return getattr(pattern, "id", "")
        def add_success_pattern(self, pattern, auto_save=False): return getattr(pattern, "id", "")
        def get_success_pattern_by_id(self, pid): return None
        def update_success_pattern(self, pid, **kw): return True
        def add_interception(self, rule, auto_save=False): return getattr(rule, "id", "")
        def update_interception(self, rid, **kw): return True
        def save_all(self, force=False): return True

    tmp = tempfile.mkdtemp(prefix="siggate_")
    try:
        sdb = os.path.join(tmp, "strikes_db.json")
        tr = BehaviorTracker(_FakeRE())
        tr._strikes_db_path = lambda: sdb
        tr._load_counter_sidecar = lambda: {}

        def _db():
            return _json.loads(io.open(sdb, encoding="utf-8").read()) if os.path.exists(sdb) else {}

        def _ovr():
            _p = os.path.join(tmp, "dgen_overrides.json")
            return _json.loads(io.open(_p, encoding="utf-8").read()) if os.path.exists(_p) else []

        # ── C4 边界：同因稳定 / 异因可分 / 不含时间戳 ──
        _cmd = "exit=1 cmd=git status --short"
        _s1 = cause_signature("delta_signature_case", _cmd)
        _s2 = cause_signature("delta_signature_case", _cmd)                      # 两次调用必然发生在不同时刻
        _s3 = cause_signature("delta_signature_case", "exit=1 cmd=Get-ChildItem C:\\tmp")
        _none = cause_signature("delta_signature_case", "")
        _c4 = check("[ACC-OPS-118] C4 边界·签名同因稳定／异因可分／不含时间戳（空证据 ⇒ 不可判）",
                    bool(_s1) and _s1 == _s2 and _s1 != _s3 and _none is None,
                    "s1=%r s3=%r none=%r" % (_s1, _s3, _none))

        # ── C1 正例：同因 3 次 ⇒ 仍升三错级（不放宽） ──
        _a1 = []
        for _i in range(3):
            _a1.append((tr.record_self_error("alpha_cmdfail_repeat", detail="exit=1 cmd=git status --short") or {}).get("action", ""))
        _c1 = check("[ACC-OPS-118] C1 正例·同因3次 ⇒ 仍升三错级（不放宽）",
                    _a1[0].startswith("first") and ("third" in _a1[2]),
                    "actions=%r" % _a1)

        # ── C2 负例：同桶 3 条异因 ⇒ 不得升级、不得写 override ──
        _a2 = []
        for _dc in ("exit=1 cmd=git status --short",
                    "exit=1 cmd=Get-ChildItem C:\\tmp",
                    "exit=1 cmd=python -c import_sys_arg"):
            _a2.append((tr.record_self_error("bravo_mixed_causes", detail=_dc) or {}).get("action", ""))
        _e2 = _db().get("bravo_mixed_causes", {})
        _c2 = check("[ACC-OPS-118] C2 负例·同桶3条异因 ⇒ 只计桶噪音、不升级、不写 override",
                    all(_a.startswith("first") for _a in _a2)
                    and int(_e2.get("sig_count", 0) or 0) == 1
                    and int(_e2.get("sig_switch", 0) or 0) >= 2
                    and int(_e2.get("count", 0) or 0) == 3
                    and not any(e.get("blocked_error_type") == "bravo_mixed_causes" for e in _ovr()),
                    "actions=%r entry=%r" % (_a2, _e2))

        # ── C3 退化：成因不可判 ⇒ 独立计 unresolvable，不升级、不静默丢弃 ──
        _a3 = (tr.record_self_error("charlie_no_evidence", detail="") or {}).get("action", "")
        _e3 = _db().get("charlie_no_evidence", {})
        _c3 = check("[ACC-OPS-118] C3 退化·成因不可判 ⇒ 独立计 sig_unresolvable，不升级、不丢弃",
                    "unresolvable" in _a3 and int(_e3.get("sig_unresolvable", 0) or 0) == 1
                    and int(_e3.get("count", 0) or 0) == 1,
                    "action=%r entry=%r" % (_a3, _e3))
        return all([_c1, _c2, _c3, _c4])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_shalou_watchdog_three_states():
    """[ACC-OPS-119 2026-10-14] 沙漏侧**外部观察者**（二期工单 S6）—— 「同一把尺」复制给沙漏。

    病根（结构性盲区）：沙漏的健康此前**只由迭进自己判**（G3 / `diegin_self_check`）——「自己判自己」，
    判据面 ⊆ 被测面。2026-09-13「维护停摆 10 天且一声不响」与 `shalou_backup` 被饿死 426 轮**是同一形状**：
    **有交互而无推进，无人知晓**。S6 把 `链审计_迭进.py::judge_watchdog` 的**同一把尺**复制给沙漏，只换读者自己的锚：
      ① 「有人在用吗」= 宿主侧痕迹 `session_index.jsonl` 的 mtime（沙漏既读不到也写不到它）⇒ **外部锚**；
      ② 「沙漏在动吗」= `memory.db` 的**单元总数 / 库 mtime** 在读者两次运行之间推进了吗（读者自己记的上次读数）。
    三态：零交互 ⇒ SKIP（不判红不判绿）／有交互而沙漏未落盘 ⇒ FAIL（停摆）／推进 ⇒ PASS／库不可读 ⇒ FAIL
    （被观察者坏了，同样没人知道停摆）。影子期默认**只记、不并入 verdict**；升级口径 = **计数/单元跨度**（无日历天）。

    判据：C1 正例（推进 ⇒ PASS）／C2 负例（有交互而**无推进** ⇒ FAIL，**关键负例**）／C3 边界（零交互 ⇒ SKIP，
    **不得判红**）／C4 边界（首跑 ⇒ SKIP 建基线）／C5 退化（沙漏痕迹不可读 ⇒ FAIL，**不得静默**）／C6 影子期口径
    （计数 + 单元跨度；不得出现日历天判据）。
    """
    import tempfile, shutil, sqlite3, importlib.util, datetime
    _tool = _CHAIN_AUDIT
    if not os.path.isfile(_tool):
        return check("[ACC-OPS-119] 沙漏观察者·判据可跑（00_入口\\链审计_迭进.py 在位）", False,
                     "缺件: %s" % _tool)
    try:
        _spec = importlib.util.spec_from_file_location("_acc119_tool", _tool)
        _mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
    except Exception as _ie:
        return check("[ACC-OPS-119] 沙漏观察者·判据可跑（模块可导入）", False,
                     "import failed: %s" % _ie)
    if not hasattr(_mod, "judge_shalou_watchdog"):
        return check("[ACC-OPS-119] 沙漏观察者·判据可跑（judge_shalou_watchdog 在位）", False,
                     "00_入口\\链审计_迭进.py 尚无 judge_shalou_watchdog（未实施）")

    tmp = tempfile.mkdtemp(prefix="shwatch_")
    try:
        _db = os.path.join(tmp, "memory.db")
        _anchor = os.path.join(tmp, "session_index.jsonl")
        _state = os.path.join(tmp, "沙漏看门狗痕.json")

        def _mk(n):
            if os.path.exists(_db):
                os.remove(_db)
            _c = sqlite3.connect(_db)
            _c.execute("CREATE TABLE memory_units (uid TEXT PRIMARY KEY, space TEXT, text TEXT,"
                       " metadata TEXT)")
            for _i in range(n):
                _c.execute("INSERT INTO memory_units VALUES (?,?,?,?)",
                           ("u%d" % _i, "codex", "t", "{}"))
            _c.commit()
            _c.close()

        def _touch(path, secs):
            os.utime(path, (secs, secs))

        def _judge(t):
            return _mod.judge_shalou_watchdog(now=datetime.datetime(2026, 10, 14, 10, 0, t),
                                              state=_state, anchor=_anchor, db=_db)

        io.open(_anchor, "w", encoding="utf-8").write("{}\n")
        _mk(10)
        _touch(_anchor, 1000)

        # ── C4 边界：首跑 ⇒ 只建基线（不判红不判绿） ──
        _r4 = _judge(0)
        _c4 = check("[ACC-OPS-119] C4 边界·首跑只建基线 ⇒ SKIP（不判红不判绿）",
                    _r4.get("verdict") == "SKIP" and _r4.get("reason") == "baseline_created",
                    "verdict=%s reason=%s" % (_r4.get("verdict"), _r4.get("reason")))

        # ── C3 边界：外部锚未动（零交互）⇒ SKIP，**不得判红** ──
        _r3 = _judge(1)
        _c3 = check("[ACC-OPS-119] C3 边界·零交互 ⇒ SKIP（「无推进」是设计，不得判红）",
                    _r3.get("verdict") == "SKIP" and _r3.get("reason") == "no_interaction",
                    "verdict=%s reason=%s" % (_r3.get("verdict"), _r3.get("reason")))

        # ── C1 正例：有交互（外部锚推进）+ 沙漏落盘推进 ⇒ PASS ──
        _mk(20)
        _touch(_anchor, 1010)
        _r1 = _judge(2)
        _c1 = check("[ACC-OPS-119] C1 正例·有交互且沙漏在推进 ⇒ PASS",
                    _r1.get("verdict") == "PASS" and _r1.get("reason") == "alive"
                    and _r1.get("interacted") is True and _r1.get("advanced") is True,
                    "verdict=%s reason=%s" % (_r1.get("verdict"), _r1.get("reason")))

        # ── C2 负例（关键）：**有交互而沙漏无推进** ⇒ FAIL（2026-09-13 的形状） ──
        _touch(_anchor, 1020)
        _r2 = _judge(3)
        _c2 = check("[ACC-OPS-119] C2 负例·有交互而沙漏无推进 ⇒ FAIL（停摆，无人知晓）",
                    _r2.get("verdict") == "FAIL" and _r2.get("reason") == "stalled"
                    and _r2.get("interacted") is True and _r2.get("advanced") is False,
                    "verdict=%s reason=%s" % (_r2.get("verdict"), _r2.get("reason")))

        # ── C6 影子期口径：查**原始台账**（计数 + 单元序列 + 无日历天；序列必须是 units 而非 rounds）──
        _sh = _r2.get("shadow") or {}
        _led = (json.loads(io.open(_state, encoding="utf-8").read()).get("shadow") or {})
        _txt = json.dumps(_r2, ensure_ascii=False)
        _crit = _sh.get("criteria") or {}
        _c6 = check("[ACC-OPS-119] C6 影子期口径·计数/单元序列（无日历天，series=units 非 rounds）且 FAIL 不得升 live",
                    _led.get("runs") == 4 and _led.get("decidable_runs") == 2
                    and (_led.get("verdicts") or {}).get("SKIP") == 2
                    and (_led.get("verdicts") or {}).get("FAIL") == 1
                    and _led.get("units") == [10, 10, 20, 20] and "rounds" not in _led
                    and _sh.get("unit_span") == 10 and "unit_span" in _crit
                    and _sh.get("fails") == 1 and _sh.get("upgrade_ready") is False
                    and "days" not in _txt,
                    "ledger=%s status=%s" % (json.dumps(_led, ensure_ascii=False)[:200],
                                             json.dumps(_sh, ensure_ascii=False)[:200]))

        # ── C5 退化：沙漏痕迹不可读 ⇒ FAIL（被观察者坏了同样不得静默） ──
        os.remove(_db)
        _r5 = _judge(4)
        _c5 = check("[ACC-OPS-119] C5 退化·沙漏痕迹不可读 ⇒ FAIL（不得静默、不得当绿）",
                    _r5.get("verdict") == "FAIL" and _r5.get("reason") == "shalou_trace_broken",
                    "verdict=%s reason=%s" % (_r5.get("verdict"), _r5.get("reason")))
        return all([_c1, _c2, _c3, _c4, _c5, _c6])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_detect_exitcode_record_pairing():
    """[ACC-OPS-120 2026-10-14] DETECT 退出码取证：按**记录**配对，不按**字节邻近**猜。

    病根（实测·同源两条）：
      ① `Get-TranscriptExitCode` 用 `"call_id"…{0,4096}…Process exited with code N` 的**邻近窗口**配对，
         而 transcript 是**逐记录（逐行）**结构：call 记录与 output 记录是**两行**，中间夹着
         `token_usage_record` / `event_msg` 等。实测距离 **4555 / 5807 / 8886 / 10141 字节** ⇒
         **退出码明明在，却取不到**（实测 id=call_00_U1UHV8COOODu7eG688Ty2048：其 `function_call_output`
         行里写着 `Process exited with code 0`）。反向风险更坏：邻近窗口可能命中**别的调用**的退出码
         ⇒ **错证**（比 null 更坏）。
      ② `Test-TranscriptCallSeen` 见 `call_id` 即算「已见」，而 call 记录**先于** output 记录落盘 ⇒
         「输出还没写」被误判为「不会再有退出码」⇒ **提前结案、真证据灭失**（`pending_drop tries=9` 的真身：
         实测 4 例里 3 例是会话型后台、1 例退出码本可取到却丢了）。
    修法：① 改用**记录配对**（同一行内 `"type":"function_call_output"` ＋ `call_id` ＋ 退出码）；
         ② 「已见」= **输出记录**已到（不再接受 call 记录）；
         ③ 丢弃（真退化）的充要条件 = 「来源转录**自入队以来已推进**，而该调用的输出记录始终没落」；
         ④ 任何结案/丢弃都**留痕**到 `var\\state\\detect_dropped.jsonl`（事后评审要有证据）。

    判据：P1 正例（call 与 output 相距 > 4096 字节 ⇒ 仍必须取到退出码）／P2 正例（只见到 call 记录、
    输出未落 ⇒ **不得**判 unresolvable，必须继续等）／N1a、N1b 见 `test_detect_pending_cross_session`
    ／E1 留痕（结案/丢弃条目必须落 `detect_dropped.jsonl`）。P3（输出记录已到且为会话型后台 ⇒
    unresolvable）由 115/117 判据的 p2 保持看守。
    """
    import io as _io, os as _os, re as _re, json as _json, subprocess as _sp, tempfile as _tf
    _root = None
    for _cand in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                  _os.path.join(_os.environ.get("CODEX_HOME", ""), "diegin")):
        if _cand and _os.path.isdir(_os.path.join(_cand, "hooks")):
            _root = _cand
            break
    if not _root:
        return check("[ACC-OPS-120] 退出码记录配对（非运行体环境 ⇒ 跳过）", True)
    _hp = _os.path.join(_root, "hooks", "diegin_post_tool.ps1")
    if not _os.path.isfile(_hp):
        return check("[ACC-OPS-120] 退出码记录配对·钩子存在", False, _hp)
    _txt = _io.open(_hp, encoding="utf-8-sig", newline="").read()
    _need = ("Write-AtomicFile", "ConvertTo-SafeCounter", "Add-NoBOMLog",
             "Get-TranscriptExitCode", "Test-ExitEvidenceTool", "Test-TranscriptCallSeen",
             "Update-DetectHealth", "Add-PendingDetect", "Add-DetectDropped",
             "Resolve-PendingDetect")
    _fns = []
    for _n in _need:
        _m = _re.search(r"(?ms)^function\s+" + _re.escape(_n) + r"\b.*?(?=^function\s|\Z)", _txt)
        if not _m:
            return check("[ACC-OPS-120] 退出码记录配对·钩子函数可定位(%s)" % _n, False, "未匹配到函数")
        _fns.append(_m.group(0))
    _sh = None
    for _cand in ("pwsh", "powershell.exe"):
        try:
            _sp.run([_cand, "-NoProfile", "-Command", "exit 0"], capture_output=True, timeout=90)
            _sh = _cand
            break
        except Exception:
            continue
    if not _sh:
        return check("[ACC-OPS-120] 退出码记录配对（本机无 PowerShell ⇒ 跳过）", True)
    _tmp = _tf.mkdtemp(prefix="accops120_")
    # ── 夹具：call 记录与 output 记录**相距远超 4096 字节**（实测形态；旧口径在此必失手）──
    _far = _os.path.join(_tmp, "tr_far.jsonl")
    _l1 = _json.dumps({"type": "response_item", "ordinal": 1,
                       "payload": {"type": "function_call", "call_id": "id_far",
                                   "name": "Bash", "input": "z" * 6000}}, ensure_ascii=False)
    _l2 = _json.dumps({"type": "event_msg", "ordinal": 2,
                       "payload": {"type": "token_count", "pad": "w" * 6000}}, ensure_ascii=False)
    _l3 = _json.dumps({"type": "response_item", "ordinal": 3,
                       "payload": {"type": "function_call_output", "call_id": "id_far",
                                   "output": "Chunk ID: aa11\nWall time: 1.0 seconds\n"
                                             "Process exited with code 7\nOriginal token count: 3\n"}},
                      ensure_ascii=False)
    _io.open(_far, "w", encoding="utf-8", newline="").write(_l1 + "\n" + _l2 + "\n" + _l3 + "\n")
    # ── 夹具：**只有 call 记录**（输出还没落盘）──
    _callonly = _os.path.join(_tmp, "tr_callonly.jsonl")
    _io.open(_callonly, "w", encoding="utf-8", newline="").write(
        _json.dumps({"type": "response_item", "ordinal": 1,
                     "payload": {"type": "function_call", "call_id": "id_callonly"}},
                    ensure_ascii=False) + "\n")
    # ── 夹具：**别的调用**的输出记录近在 4096 字节内；本调用**还没有**输出记录 ──
    #   旧口径（字节邻近窗口）会把邻居的退出码当成自己的 ⇒ **错证**（比 null 更坏）。
    _near = _os.path.join(_tmp, "tr_near.jsonl")
    _n1 = _json.dumps({"type": "response_item", "ordinal": 1,
                       "payload": {"type": "function_call", "call_id": "id_me"}},
                      ensure_ascii=False)
    _n2 = _json.dumps({"type": "response_item", "ordinal": 2,
                       "payload": {"type": "function_call_output", "call_id": "id_neighbor",
                                   "output": "Process exited with code 9\n"}},
                      ensure_ascii=False)
    _io.open(_near, "w", encoding="utf-8", newline="").write(_n1 + "\n" + _n2 + "\n")
    # ── 绿色便携版 UI：apply_patch 等结构化工具以 item_completed 结案，没有退出码 ──
    _item = _os.path.join(_tmp, "tr_item_completed.jsonl")
    _it1 = _json.dumps({"type": "response_item", "ordinal": 1,
                        "payload": {"type": "custom_tool_call", "id": "id_patch",
                                    "name": "apply_patch"}}, ensure_ascii=False)
    _it2 = _json.dumps({"type": "event_msg", "ordinal": 2,
                        "payload": {"type": "item_completed",
                                    "item": {"type": "FileChange", "id": "id_patch"}}},
                       ensure_ascii=False)
    _io.open(_item, "w", encoding="utf-8", newline="").write(_it1 + "\n" + _it2 + "\n")
    _nope = _os.path.join(_tmp, "tr_nope.jsonl")
    _harness = (
        "$ErrorActionPreference = \"Stop\"\n"
        "$script:utf8NoBOM = New-Object System.Text.UTF8Encoding($false)\n"
        "$g_pr = $null\n"
        "function _Root { param([string]$n) $rt = Join-Path '@@TMP@@' $n; "
        "New-Item -ItemType Directory -Force -Path (Join-Path $rt \"var\\state\") | Out-Null; "
        "New-Item -ItemType Directory -Force -Path (Join-Path $rt \"var\\logs\") | Out-Null; return $rt }\n"
        "function _Health { param([string]$r) $p = Join-Path $r \"var\\state\\detect_health.json\"; "
        "if (-not (Test-Path $p)) { return [PSCustomObject]@{total_ok=0;consecutive_unknown=0;total_unknown=0;total_unresolvable=0} }; "
        "return [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json }\n"
        "function _Pend { param([string]$r) $p = Join-Path $r \"var\\state\\detect_pending.json\"; "
        "if (-not (Test-Path $p)) { return 0 }; $q = [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json; "
        "if (-not $q -or -not $q.pending) { return 0 }; return @($q.pending).Count }\n"
        "function _Log { param([string]$r) $p = Join-Path $r \"var\\logs\\audit.log\"; "
        "if (Test-Path $p) { return [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) }; return \"\" }\n"
        "function _Drop { param([string]$r) $p = Join-Path $r \"var\\state\\detect_dropped.jsonl\"; "
        "if (Test-Path $p) { return [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) }; return \"\" }\n"
        "function _DropCnt { param([string]$r,[string]$m) $p = Join-Path $r \"var\\state\\detect_dropped.jsonl\"; "
        "if (-not (Test-Path $p)) { return 0 }; return @([System.IO.File]::ReadAllLines($p, $script:utf8NoBOM) | Where-Object { $_ -match $m }).Count }\n"
        + "\n" + "\n".join(_fns) + "\n"
        + "$R = @{}\n"
        + "try { $rt = _Root 'p1'; Add-PendingDetect -Root $rt -Id 'id_far' -Tool 'Bash' -Cmd 'echo hi' -Analyzed $false -Tpath '@@FAR@@'; "
          "Resolve-PendingDetect -Root $rt -AuditLog (Join-Path $rt 'var\\logs\\audit.log') -PythonExe 'C:\\__none__.exe' -EnginePy 'x' -TranscriptPath '@@FAR@@'; "
          "$h = _Health $rt; $R.p1 = [PSCustomObject]@{ pending=(_Pend $rt); total_ok=[int]$h.total_ok; "
          "unknown=[int]$h.total_unknown; unres=[int]$h.total_unresolvable; "
          "late=(_Log $rt) -match 'exit_resolved_late id=id_far[^\r\n]*exit=7' } } "
          "catch { $R.p1 = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "try { $rt = _Root 'p2'; Add-PendingDetect -Root $rt -Id 'id_callonly' -Tool 'Bash' -Cmd 'echo hi' -Analyzed $false -Tpath '@@CALLONLY@@'; "
          "Add-Content -Path '@@CALLONLY@@' -Value 'grow'; "
          "Resolve-PendingDetect -Root $rt -AuditLog (Join-Path $rt 'var\\logs\\audit.log') -PythonExe 'C:\\__none__.exe' -EnginePy 'x' -TranscriptPath '@@CALLONLY@@'; "
          "$h = _Health $rt; $R.p2 = [PSCustomObject]@{ pending=(_Pend $rt); unknown=[int]$h.total_unknown; "
          "unres=[int]$h.total_unresolvable; dropped=((_Log $rt) -match 'pending_drop') } } "
          "catch { $R.p2 = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "try { $rt = _Root 'p3'; Add-PendingDetect -Root $rt -Id 'id_me' -Tool 'Bash' -Cmd 'echo hi' -Analyzed $false -Tpath '@@NEAR@@'; "
          "Resolve-PendingDetect -Root $rt -AuditLog (Join-Path $rt 'var\\logs\\audit.log') -PythonExe 'C:\\__none__.exe' -EnginePy 'x' -TranscriptPath '@@NEAR@@'; "
          "$h = _Health $rt; $R.p3 = [PSCustomObject]@{ pending=(_Pend $rt); total_ok=[int]$h.total_ok; unknown=[int]$h.total_unknown; "
          "unres=[int]$h.total_unresolvable; stolen=((_Log $rt) -match 'exit_resolved_late id=id_me') } } "
          "catch { $R.p3 = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "try { $rt = _Root 'e2'; for ($n=1; $n -le 31; $n++) { Add-PendingDetect -Root $rt -Id ('id_of_' + $n) -Tool 'Bash' -Cmd 'echo hi' -Analyzed $false -Tpath '@@FAR@@' }; "
          "$R.e2 = [PSCustomObject]@{ pending=(_Pend $rt); overflow=(_DropCnt $rt 'queue_overflow') } } "
          "catch { $R.e2 = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "try { $R.p4 = [PSCustomObject]@{ seen=(Test-TranscriptCallSeen -TranscriptPath '@@ITEM@@' -ToolUseId 'id_patch'); "
          "bash=(Test-ExitEvidenceTool -ToolName 'Bash' -Cmd ''); "
          "patch=(Test-ExitEvidenceTool -ToolName 'apply_patch' -Cmd ''); "
          "mcp=(Test-ExitEvidenceTool -ToolName 'mcp__demo__read' -Cmd '') } } "
          "catch { $R.p4 = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "$R | ConvertTo-Json -Depth 6 -Compress\n"
    ).replace("@@TMP@@", _tmp).replace("@@FAR@@", _far).replace("@@CALLONLY@@", _callonly).replace("@@NEAR@@", _near).replace("@@NOPE@@", _nope).replace("@@ITEM@@", _item)
    _harness = _harness.replace("\r\n", "\n")
    _hs = _os.path.join(_tmp, "harness120.ps1")
    _io.open(_hs, "w", encoding="utf-8-sig", newline="\r\n").write(_harness)
    _err = None
    _out = ""
    try:
        _pr = _sp.run([_sh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", _hs],
                      capture_output=True, timeout=300)
        _out = (_pr.stdout or b"").decode("utf-8", "replace")
        _err = (_pr.stderr or b"").decode("utf-8", "replace")
        _rc = _pr.returncode
    except Exception as _e:
        _rc, _err, _out = -1, str(_e), ""
    _res = None
    for _ln in reversed(_out.strip().splitlines()):
        try:
            _res = _json.loads(_ln)
            break
        except Exception:
            continue
    if not isinstance(_res, dict):
        return check("[ACC-OPS-120] 退出码记录配对·判据可跑（钩子函数在此宿主机可执行）", False,
                     "rc=%s out=%s err=%s" % (_rc, _out[-200:].replace("\n", " "), (_err or "")[-200:].replace("\n", " ")))

    def _g(_k, _f):
        _d = _res.get(_k) or {}
        return _d.get(_f) if "error" not in _d else None

    _r1, _r2 = _res.get("p1") or {}, _res.get("p2") or {}
    _c1 = check("[ACC-OPS-120] P1 正例·call 与 output 记录相距 >4096 字节 ⇒ 仍必须取到退出码（按记录配对）",
                _g("p1", "total_ok") == 1 and _g("p1", "late") is True
                and _g("p1", "pending") == 0 and _g("p1", "unknown") == 0,
                "p1=%s" % _json.dumps(_r1, ensure_ascii=False))
    _c2 = check("[ACC-OPS-120] P2 正例·只见到 call 记录（输出未落）⇒ 不得判 unresolvable，必须继续等",
                _g("p2", "unres") == 0 and _g("p2", "pending") == 1 and _g("p2", "dropped") is False,
                "p2=%s" % _json.dumps(_r2, ensure_ascii=False))
    _r3, _r4 = _res.get("p3") or {}, _res.get("e2") or {}
    _c3b = check("[ACC-OPS-120] P3 反例·邻近窗口内是**别的调用**的退出码 ⇒ 宁可 null 也不得张冠李戴（错证比无证更坏）",
                 _g("p3", "total_ok") == 0 and _g("p3", "stolen") is False and _g("p3", "pending") == 1
                 and _g("p3", "unknown") == 0 and _g("p3", "unres") == 0,
                 "p3=%s" % _json.dumps(_r3, ensure_ascii=False))
    _c4b = check("[ACC-OPS-120] E2 边界·队列上限 30 且溢出必须留痕（防「静默挤掉条目」复发）",
                 _g("e2", "pending") == 30 and _g("e2", "overflow") == 1,
                 "e2=%s" % _json.dumps(_r4, ensure_ascii=False))
    _ui = _res.get("p4") or {}
    _ui_ok = (_g("p4", "seen") is True and _g("p4", "bash") is True
              and _g("p4", "patch") is False and _g("p4", "mcp") is False)
    # ── H1：留痕/日志通道**自身故障**时，队列状态与遥测仍须落盘（副作用逐条隔离的回归锁）──
    #   实测病根（本轮）：钩子函数被单独装载而 Add-DetectDropped 缺失 ⇒ 分支内异常冒到函数外层 catch
    #   ⇒ 末尾 Write-AtomicFile 不执行 ⇒ pending 不减、tries 不落盘（条目永久滞留 / 证据静默丢失）。
    _harness2 = (
        "$ErrorActionPreference = \"Stop\"\n"
        "$script:utf8NoBOM = New-Object System.Text.UTF8Encoding($false)\n"
        "$g_pr = $null\n"
        "function _Root { param([string]$n) $rt = Join-Path '@@TMP@@' $n; "
        "New-Item -ItemType Directory -Force -Path (Join-Path $rt \"var\\state\") | Out-Null; return $rt }\n"
        "function _Health { param([string]$r) $p = Join-Path $r \"var\\state\\detect_health.json\"; "
        "if (-not (Test-Path $p)) { return [PSCustomObject]@{total_ok=0;consecutive_unknown=0;total_unknown=0;total_unresolvable=0} }; "
        "return [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json }\n"
        "function _Pend { param([string]$r) $p = Join-Path $r \"var\\state\\detect_pending.json\"; "
        "if (-not (Test-Path $p)) { return 0 }; $q = [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json; "
        "if (-not $q -or -not $q.pending) { return 0 }; return @($q.pending).Count }\n"
        + "\n" + "\n".join(_fns) + "\n"
        + "$R = @{}\n"
        + "function Add-NoBOMLog { param([string]$Path,[string]$Message) throw 'stub:log_down' }\n"
        + "function Add-DetectDropped { param([string]$Root,[string]$Id,[string]$Reason,[int]$Tries,[string]$Tpath,[string]$Cmd,[string]$Extra=\"\") throw 'stub:trail_down' }\n"
        + "try { $rt = _Root 'h1'; Add-PendingDetect -Root $rt -Id 'id_h1' -Tool 'Bash' -Cmd 'echo hi' -Analyzed $false -Tpath '@@NOPE@@'; "
          "Resolve-PendingDetect -Root $rt -AuditLog (Join-Path $rt 'var\\logs\\audit.log') -PythonExe 'C:\\__none__.exe' -EnginePy 'x' -TranscriptPath '@@NOPE@@'; "
          "$h = _Health $rt; $R.h1 = [PSCustomObject]@{ pending=(_Pend $rt); unres=[int]$h.total_unresolvable; unknown=[int]$h.total_unknown } } "
          "catch { $R.h1 = [PSCustomObject]@{ error=$_.Exception.Message } }\n"
        + "$R | ConvertTo-Json -Depth 6 -Compress\n"
    ).replace("@@TMP@@", _tmp).replace("@@NOPE@@", _nope)
    _harness2 = _harness2.replace("\r\n", "\n")
    _hs2 = _os.path.join(_tmp, "harness120b.ps1")
    _io.open(_hs2, "w", encoding="utf-8-sig", newline="\r\n").write(_harness2)
    _res2 = None
    try:
        _pr2 = _sp.run([_sh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", _hs2],
                       capture_output=True, timeout=300)
        _out2 = (_pr2.stdout or b"").decode("utf-8", "replace")
    except Exception as _e2:
        _out2 = ""
    for _ln2 in reversed(_out2.strip().splitlines()):
        try:
            _res2 = _json.loads(_ln2)
            break
        except Exception:
            continue
    if not isinstance(_res2, dict):
        return check("[ACC-OPS-120] H1 隔离·判据可跑（副作用故障夹具在此宿主机可执行）", False,
                     "out=%s" % _out2[-200:].replace("\n", " "))
    _h1 = _res2.get("h1") or {}
    _c5 = check("[ACC-OPS-120] H1 隔离·留痕/日志通道自身故障 ⇒ 不得吞掉整轮解析（队列与遥测仍须落盘）",
                _h1.get("pending") == 0 and _h1.get("unres") == 1 and _h1.get("unknown") == 0
                and "error" not in _h1,
                "h1=%s" % _json.dumps(_h1, ensure_ascii=False))
    _pf = "IndexOf($ToolUseId, 0, $probeLen)" in _txt
    _ce = _txt.count("$rxCall.IsMatch($acc)") >= 2      # 两个扫描函数各一处（早退）
    _nb = "{0,4096}" not in _txt
    _c5b = check("[ACC-OPS-120] E3 契约锁·裸 id 预筛 + 调用记录早退在位，且不得复活 `{0,4096}` 字节邻近窗口",
                 _pf and _ce and _nb,
                 "prefilter=%s call_early_exit(两处)=%s no_byte_window=%s" % (_pf, _ce, _nb))
    _lock_drop = bool(_re.search(r"Add-DetectDropped", _txt)) and bool(_re.search(r"detect_dropped\.jsonl", _txt))
    _c3 = check("[ACC-OPS-120] E1 留痕与便携 UI 工具分类（item_completed 不得误判丢证）",
                _lock_drop and _ui_ok,
                "trace=%s p4=%s" % ("在位" if _lock_drop else "缺失", _json.dumps(_ui, ensure_ascii=False)))
    return all([_c1, _c2, _c3, _c3b, _c4b, _c5, _c5b])

def test_self_mirror_gate_results_freshness():
    """[ACC-OPS-121 2026-10-14] 自照镜「外部闸门」真值源必须**取新不取旧**（跨月日志按时间戳合并）。

    病根（实测·两向）：`evo/self_mirror.py::SelfMirror._read_gate_results` 按
    `(_now, _now-31d)` 顺序读两个月度日志，且 `_last[gate] = _r` 直接覆盖 => 真正生效的
    永远是**上个月最后一条**：
      1 **假红**：本月 G1 全绿，报告仍带「外部闸门: G1 判fail（17/19 项通过）」-- 那是
         `gates_202609.log` 2026-09-27 的陈旧结论；实测 2026-10-01 至 10-14 **每份**自照镜报告
         都带这条，并经 `call_diegin._mirror_direction_lines` 注入提示词（浪费注意力且不可清）。
      2 **掩盖真红**：本月 G1 真判红而上月最后一条为 ok => 这个**判据空间之外的唯一真值源**失明
         （「有闸门、无告警」）-- 与 ACC-OPS-058/105 同族：**读数比被测对象还旧**。
    判据四态：C1 正例（跨月取新）/ C2 负例（新月 fail 不得被旧月 ok 掩盖）/
    C3 边界（只有旧月 => 仍须返回，不得因跨月丢弃读数）/ C4 边界（同月多条 => 取末条）。
    """
    import io as _io, os as _os, sys as _sys, json as _json, tempfile as _tf, shutil as _sh
    import datetime as _dt
    _eng = _os.path.dirname(_os.path.abspath(__file__))
    if _eng not in _sys.path:
        _sys.path.insert(0, _eng)
    try:
        from evo import self_mirror as _sm
    except Exception as _e:
        return check("[ACC-OPS-121] 外部闸门取新·模块可导入", False, str(_e)[:120])
    _now = _dt.datetime.now()
    _cur, _prev = _now.strftime("%Y%m"), (_now - _dt.timedelta(days=31)).strftime("%Y%m")
    _old_env = _os.environ.get("DGEN_GATE_LOG_DIR")

    def _mk(files):
        _d = _tf.mkdtemp(prefix="gate121_")
        for _m, _ls in files.items():
            _io.open(_os.path.join(_d, "gates_%s.log" % _m), "w", encoding="utf-8").write("".join(_ls))
        _os.environ["DGEN_GATE_LOG_DIR"] = _d
        try:
            _r = _sm.SelfMirror._read_gate_results(None)
        finally:
            _sh.rmtree(_d, ignore_errors=True)
        return (_r or [{}])[0]

    def _ln(ts, v, s):
        return ts + ' {"gate": "G1", "verdict": "%s", "summary": "%s"}\n' % (v, s)

    try:
        _c1 = _mk({_prev: [_ln("2026-09-27 10:04:16", "fail", "17/19 项通过")],
                   _cur: [_ln("2026-10-14 20:54:55", "ok", "14/14 项通过")]})
        _c2 = _mk({_prev: [_ln("2026-09-27 10:04:16", "ok", "14/14 项通过")],
                   _cur: [_ln("2026-10-14 20:54:55", "fail", "12/19 项通过")]})
        _c3 = _mk({_prev: [_ln("2026-09-27 10:04:16", "fail", "17/19 项通过")]})
        _c4 = _mk({_cur: [_ln("2026-10-14 01:00:00", "ok", "第一条"),
                          _ln("2026-10-14 09:00:00", "fail", "最后一条")]})
    finally:
        if _old_env is None:
            _os.environ.pop("DGEN_GATE_LOG_DIR", None)
        else:
            _os.environ["DGEN_GATE_LOG_DIR"] = _old_env
    return all([
        check("[ACC-OPS-121] C1 正例·新月 ok 而旧月 fail => 取**新**（不得把上月陈旧结论当现况）",
              _c1.get("verdict") == "ok", "c1=%s" % _json.dumps(_c1, ensure_ascii=False)),
        check("[ACC-OPS-121] C2 负例·新月 fail 而旧月 ok => 取**新**（外部真值源不得被旧月掩盖）",
              _c2.get("verdict") == "fail", "c2=%s" % _json.dumps(_c2, ensure_ascii=False)),
        check("[ACC-OPS-121] C3 边界·只有旧月日志 => 仍须返回（跨月不得丢弃读数）",
              _c3.get("verdict") == "fail", "c3=%s" % _json.dumps(_c3, ensure_ascii=False)),
        check("[ACC-OPS-121] C4 边界·同月多条 => 取**末条**（不取首条、不取最大最坏）",
              _c4.get("summary") == "最后一条", "c4=%s" % _json.dumps(_c4, ensure_ascii=False)),
    ])

def test_calendar_clock_residue():
    """[ACC-OPS-122/123 2026-10-14] 「月度/季度时间的任务」残留日历口径 + 守三**空成因**规则。

    ACC-OPS-122 病根（实测·三处，全在迭进侧）：
      1 去伪存真·**季度证伪**（`evo/main.py`）按**墙钟季度** `YYYY-Qn` 触发，而「上次跑没跑过」记在
        `tracker._last_quarterly_falsification`（**进程内属性、从未持久化**）⇒ 每个新进程读数都是
        `None` ⇒ **名义季度、实际每轮都在跑**，且每跑一次就对重复失效规则再降权一次。
      2 **cached 规则过期**：只读 `cached_max_age_days`，config 早已声明的 `cached_max_rounds`
        **从未被读过** ⇒ 死键 +「声明轮次化、实现日历」（两条尺子）。
      3 **strike 过期清理**：读 `strike_ttl_days` —— 该键在 config.toml 中**根本不存在** ⇒ 恒用硬编默认。
      （沙漏侧同族项：`core.py` 的摘要件曾名「月度摘要」而实现**只用轮次/条数** ⇒ 名实不符，已正名。）
    ACC-OPS-123 病根（实测）：`error_type` 为空 ⇒ `trigger_map` 全不匹配 ⇒ 生成
      `trigger_condition == 'blocked_error_type == ""'` 的**空桶 catch-all**（实测 `triggered_count=680`），
      且因命中频繁被守三 cycle **自举加权**（4.0→5.0）⇒ P4 平票时优先拦截 ⇒ **把对自己的修复也拦死**。
    判据：C1-C3 季度到期三态 / C4 TTL 三态 / C5 契约锁（消墙钟触发·消死键）/ C6 参数扰动纯函数 /
    C7 契约锁（规则库不得有空成因规则）/ C8 沙漏正名 / C9 配置副本键集不得缺键 / C10 两处 24h 周期触发已消 / C11 sync 侧 `engine/config` 键集对账在位。
    C12 契约锁（维护/衰减路径四处裸日历已消）/ C13 契约锁（`archived_retention` 死键双向修复）。
    ACC-OPS-124 病根（实测）：sync.ps1 把 `engine/config` 登记为「运行时可调配置」而从 ENG-Check/ENG-Sync **排除** ⇒ 源码库模板新增的键**不会**流到运行体，而 `sync.ps1 check` 仍报「0 差异」：本轮 A122 的三个键实测只落了一份。
    ACC-OPS-126 病根（实测·A124 能力边界）：C9 只在**套件被跑起来**时说话，而 `sync.ps1 check` 自身看不见 `engine/config` 缺键 ⇒ 闸门里留了最后一道盲区。本轮在 sync 侧补**键集对账**（副本 ⊇ 模板；**值**仍不判 = 运行时可调）。
    """
    import io as _io, os as _os, sys as _sys
    _eng = _os.path.dirname(_os.path.abspath(__file__))
    if _eng not in _sys.path:
        _sys.path.insert(0, _eng)
    try:
        from evo.round_ttl import quarterly_due as _qd, ttl_expired as _te
    except Exception as _e:
        return check("[ACC-OPS-122] round_ttl 可导入", False, str(_e)[:120])

    _C5 = []
    _main_src = ""
    _cfg = ""
    try:
        _main_src = _io.open(_os.path.join(_eng, "evo", "main.py"), "r", encoding="utf-8", errors="replace").read()
    except Exception as _e:
        _C5.append("main.py 不可读: %s" % _e)
    try:
        _cfg = _io.open(_os.path.join(_eng, "config", "config.toml"), "r", encoding="utf-8", errors="replace").read()
    except Exception as _e:
        _C5.append("config.toml 不可读: %s" % _e)
    if "if _last_qf != _now_q" in _main_src:
        _C5.append("墙钟季度仍作触发判据（if _last_qf != _now_q 未消）")
    if "_qf_due(" not in _main_src:
        _C5.append("未接轮次到期判据 _qf_due(")
    if "cached_max_rounds" not in _main_src:
        _C5.append("cached_max_rounds 仍是死键（main.py 未读它）")
    for _k in ("quarterly_falsification_rounds", "cached_max_rounds", "strike_ttl_rounds"):
        if _k not in _cfg:
            _C5.append("config.toml 未声明 %s" % _k)

    _C6 = None
    try:
        from evo.tracker import param_adjustment_summary as _pas
        import datetime as _dt
        _now = _dt.datetime(2026, 10, 14, 12, 0, 0)
        _mk = lambda n, days: [{"adjusted_at": (_now - _dt.timedelta(days=days)).isoformat()} for _ in range(n)]
        _b = _pas(_mk(2, 3), now=_now)                   # 2 次 ⇒ 不告警
        _a = _pas(_mk(4, 3), now=_now)                   # 4 次 ⇒ 告警（>3）
        _o = _pas(_mk(4, 60), now=_now)                  # 全部在窗外 ⇒ 0
        _C6 = (_b.get("warning") is False and _b.get("count") == 2
               and _a.get("warning") is True and _a.get("count") == 4
               and _o.get("count") == 0 and _a.get("window_days") == 30)
    except Exception as _e:
        _C6 = "import/调用失败: %s" % str(_e)[:110]

    _C7 = []
    _trk = ""
    try:
        _trk = _io.open(_os.path.join(_eng, "evo", "tracker.py"), "r", encoding="utf-8", errors="replace").read()
    except Exception:
        pass
    if "empty_error_type" not in _trk:
        _C7.append("生成侧缺空成因护栏（empty_error_type）")
    try:
        import json as _json, glob as _glob
        _files = _glob.glob(_os.path.join(_eng, "evo", "rules", "interception_rules.json"))
        for _fp in _files:
            _d = _json.loads(_io.open(_fp, "rb").read().decode("utf-8-sig"))
            _rs = _d if isinstance(_d, list) else _d.get("rules", _d)
            if isinstance(_rs, dict):
                _rs = list(_rs.values())
            for _r in _rs:
                _tc = str(_r.get("trigger_condition", "") or "")
                if _tc.replace(" ", "").endswith(chr(61) + chr(61) + chr(34) + chr(34)) \
                        and _r.get("lifecycle_status") != "archived":
                    _C7.append("仍有活跃空成因规则 %s" % _r.get("id"))
    except Exception as _e:
        _C7.append("规则库不可读: %s" % str(_e)[:100])

    # [ACC-OPS-124 2026-10-14] 配置副本盲区：sync.ps1 的 ENG-Check/ENG-Sync 把 `engine/config`
    #   登记为「运行时可调配置」并从视野中排除 ⇒ 源码库**模板**里新增的键不会流到运行体，
    #   而 `sync.ps1 check` 依旧报「0 差异」。实测（本轮）：ACC-OPS-122 的 `strike_ttl_days` /
    #   `quarterly_falsification_rounds` / `strike_ttl_rounds` 只落了源码库 ⇒ 运行体回落到硬编
    #   默认，`cached_max_rounds` 缺 ⇒ 退回**日历**口径 ⇒ 轮次修法在运行体**静默失效**。
    #   判据口径 = **键集**（运行体 ⊇ 源码库模板）：允许运行体调**值**、允许多键，**不得缺键**
    #   （缺键 = 静默回落默认值 = 「读了却没声明」的镜像）。
    _C9 = None
    try:
        import re as _re

        def _cfg_keys(_p):
            _s = _io.open(_p, "r", encoding="utf-8", errors="replace").read()
            return set(_re.findall(r"^\s*([A-Za-z_][\w.-]*)\s*=", _s, _re.M))

        _ks = _cfg_keys(_SRC_CFG)
        _kr = _cfg_keys(_RT_CFG)
        _miss = sorted(_ks - _kr)
        _C9 = True if (not _miss and _ks) else ("\u8fd0\u884c\u4f53 engine/config \u7f3a\u952e: %s" % ", ".join(_miss) if _miss else "\u6e90\u7801\u5e93\u6a21\u677f\u65e0\u53ef\u89e3\u6790\u952e\uff08\u4e0d\u53ef\u5224\uff09")
    except Exception as _e:
        _C9 = "\u914d\u7f6e\u526f\u672c\u4e0d\u53ef\u8bfb\uff08\u4e0d\u53ef\u5224\uff09: %s" % str(_e)[:90]


    # [ACC-OPS-125 2026-10-14] 「周期触发」的**日历口径**残留·其二（本轮扫描 §二「守三深度复盘周期」时抓到）：
    #   ① `call_diegin.py` 的「距上次维护 >24h ⇒ run_maintenance()」是**第二驱动**，与
    #      `due_tasks::downtime_maintenance`（轮次口径 40 轮）**调同一函数** ⇒ 同一 routine 两条驱动，
    #      其中一条仍是时钟读数（「零定时器」声明与实现不符）。
    #   ② `evo/main.py` Phase 4.1「守三深度复盘」的判据读 `tracker._last_deep_review`（**进程内属性**）——
    #      钩子每次调用都是新进程 ⇒ 恒为 `None` ⇒ 置为当下后**永不进入复盘体** ⇒「名义每 24h、实际从不」。
    #      截断线：**只判「周期触发」**；「度量窗口」（如 `_auto_verify_pending_fixes(24h)`、外部回执 30 天、
    #      自照镜冷却 120min、flip 事件 24h 窗）是「多久算过期/验毕」，不属触发器，**本轮不动**。
    _C10 = []
    _cd_src = ""
    try:
        _cd_src = _io.open(_os.path.join(_eng, "call_diegin.py"), "r", encoding="utf-8", errors="replace").read()
    except Exception as _e:
        _C10.append("call_diegin.py 不可读: %s" % _e)
    if "_maint_file" in _cd_src or "86400" in _cd_src:
        _C10.append("call_diegin.py 仍持 24h 维护墙钟驱动（_maint_file / 86400）")
    if "run_maintenance()" not in _cd_src:
        _C10.append("call_diegin.py 人工维护入口丢失（mode=maintain 的 run_maintenance()）")
    if 'getattr(tracker, "_last_deep_review"' in _main_src:
        _C10.append("main.py Phase 4.1 仍读进程内属性 _last_deep_review")
    for _k in ("_deep_review_window_rounds", "maintenance_marks.json", "deep_review_round"):
        if _k not in _main_src:
            _C10.append("main.py 缺轮次口径痕迹: %s" % _k)

    # [ACC-OPS-126 2026-10-14] 配置副本盲区的**闸门侧**闭合：C9 是「套件侧」口径（运行体键集 ⊇ 模板），
    #   而它只在套件被跑起来时才说话；`sync.ps1 check` 自己此前**看不见** `engine/config` 缺键
    #   （A124 能力边界）。本轮在 sync 侧补**键集对账**（CFG-KEY-Check）⇒ 两道口径都要在，缺一判红。
    _C11 = []
    _sync_src = ""
    try:
        import re as _re11
        _sync_src = _io.open(_os.path.join(_eng, "..", "sync.ps1"), "r",
                             encoding="utf-8", errors="replace").read()
    except Exception as _e:
        _C11.append("sync.ps1 不可读: %s" % str(_e)[:90])
    if _sync_src:
        if "function CFG-KEY-Check" not in _sync_src:
            _C11.append("sync 侧缺「engine/config 键集对账」函数（CFG-KEY-Check）")
        elif not _re11.search(r"\$bad\s*\+=\s*CFG-KEY-Check", _sync_src):
            _C11.append("CFG-KEY-Check 有函数无调用（未接入 ENG-Check ⇒ 空闸门）")
        if _re11.search(r"\$script:ENG_EXCL\s*=\s*@\([^\r\n]*engine\.config", _sync_src):
            _C11.append("engine/config 仍被 ENG_EXCL 排除（未走 source→runtime 逐字节对账）")
        if 'Test-TreeDiff "engine"' not in _sync_src:
            _C11.append("engine 树逐字节对账入口丢失")
        if "防空集假绿" not in _sync_src:
            _C11.append("缺「防空集假绿」口径（一个副本都没比对却报 OK）")
    # [ACC-OPS-127 2026-10-14] 「维护/衰减路径」的日历口径残留（其三）—— 四处**无声明、无轮次**的裸日历：
    #   ① `maintenance_archived_purge`（裸 90 天）② 规则半衰期（裸 30/60 天）
    #   ③ 守三/攻七 cycle（裸 `age_hours > 72` / `> 24`）④ 止观门封存（裸 30 天 / 7 天）。
    #   判据口径 = **源码谓词**：四处都须带**轮次优先**痕迹，且**不得**残留裸日历判定；
    #   轮次刻度键必须已在 `engine/config/config.toml` 声明（声明 ∧ 读用两向都齐，见 C13）。
    _C12 = []
    _trk_src = ""
    _clo_src = ""
    _pmk_src = ""
    try:
        _trk_src = _io.open(_os.path.join(_eng, "evo", "tracker.py"), "r", encoding="utf-8", errors="replace").read()
    except Exception as _e:
        _C12.append("tracker.py 不可读: %s" % str(_e)[:80])
    try:
        _clo_src = _io.open(_os.path.join(_eng, "evo", "closure.py"), "r", encoding="utf-8", errors="replace").read()
    except Exception as _e:
        _C12.append("closure.py 不可读: %s" % str(_e)[:80])
    try:
        _pmk_src = _io.open(_os.path.join(_eng, "evo", "pacemaker.py"), "r", encoding="utf-8", errors="replace").read()
    except Exception as _e:
        _C12.append("pacemaker.py 不可读: %s" % str(_e)[:80])
    for _k in ("archived_retention_rounds", "rule_half_life_rounds", "deprecating_retention_rounds"):
        if _k not in _main_src:
            _C12.append("main.py 未读轮次键 %s（维护/衰减仍按裸日历）" % _k)
    for _k in ("cycle_decay_rounds", "cycle_archive_rounds"):
        if _k not in _trk_src:
            _C12.append("tracker.py 未读轮次键 %s（cycle 仍按裸日历小时）" % _k)
    if "_cycle_hit(" not in _trk_src:
        _C12.append("tracker.py 缺轮次优先判定口 _cycle_hit")
    if "max_rounds=0, round_no=0" not in _clo_src:
        _C12.append("closure.cleanup_old 缺轮次形参（仍只有日历）")
    if "closed_round" not in _clo_src:
        _C12.append("closure 未物化 closed_round（轮次口径无从判定）")
    for _k in ("closure_retention_rounds", "closure_open_rounds"):
        if _k not in _pmk_src:
            _C12.append("pacemaker.py 未读轮次键 %s（止观门封存仍按裸日历）" % _k)
    _bare = [l for l in _trk_src.splitlines()
             if l.lstrip().startswith("elif") and ("age_hours > 72" in l or "age_hours > 24" in l)]
    if _bare:
        _C12.append("tracker.py 仍按裸日历小时判定：%s" % _bare[0].strip()[:60])
    _bare2 = [l for l in _pmk_src.splitlines() if l.lstrip().startswith("if ") and "age_days > 7" in l]
    if _bare2:
        _C12.append("pacemaker.py 仍按裸日历天判定：%s" % _bare2[0].strip()[:60])
    if '_ttl_exp_ap(' not in _main_src:
        _C12.append("maintenance_archived_purge 未接轮次到期判据（_ttl_exp_ap）")

    # [ACC-OPS-127 / R5] `archived_retention` 只能按轮次/条数收口；日历退化键已废止。
    _C13 = []
    import re as _re13
    for _k in ("archived_retention_count", "archived_retention_rounds"):
        # 必须是**键定义行**（`^\s*key\s*=`）；注释里的同名子串不算声明（否则判据可被注释蒙混）
        if not _re13.search(r"(?m)^\s*" + _re13.escape(_k) + r"\s*=", _cfg):
            _C13.append("engine/config 未声明 %s（键定义行缺失）" % _k)
    if "archived_retention_count" not in _main_src:
        _C13.append("archived_retention_count 仍是死键（main.py 未读）")
    if "archived_retention_days" in _cfg or "archived_retention_days" in _main_src:
        _C13.append("archived_retention_days 日历退化键仍有残留")

    # [R5 C32a] 直接读取真实配置，不只测合成字符串。所有现有
    # engine/config/config.toml 与顶层 config/config.toml 均不得含墙钟运行键或 [cron] 段。
    _C32A = []
    _cfg_candidates = [
        _SRC_CFG,
        _RT_CFG,
        _os.path.join(_REPO_ROOT, "config", "config.toml"),
        _os.path.join(_CODEX_HOME, "config.toml"),
    ]
    _cfg_seen = set()
    for _cp32 in _cfg_candidates:
        _cp32 = _os.path.abspath(_cp32)
        if _cp32 in _cfg_seen or not _os.path.isfile(_cp32):
            continue
        _cfg_seen.add(_cp32)
        try:
            _txt32 = _io.open(_cp32, "r", encoding="utf-8-sig", errors="replace").read()
        except Exception as _e32:
            _C32A.append("%s 不可读: %s" % (_cp32, str(_e32)[:80]))
            continue
        _keys32 = _re13.findall(
            r"(?m)^\s*([A-Za-z_][\w.-]*)\s*=", _txt32
        )
        _bad32 = [k for k in _keys32
                  if k.endswith(("_days", "_hours", "_minutes", "_seconds"))]
        _secs32 = _re13.findall(r"(?m)^\s*\[([^\]]+)\]\s*(?:#.*)?$", _txt32)
        _cron32 = [s for s in _secs32 if s.strip().split(".")[0] == "cron"]
        if _bad32 or _cron32:
            _C32A.append("%s: keys=%s sections=%s" % (
                _cp32, ",".join(_bad32) or "none", ",".join(_cron32) or "none"))
    if not _cfg_seen:
        _C32A.append("未找到任何真实配置文件（不可判）")
    _C13.extend(_C32A)
    _SH = _SHALOU_CORE
    _C8 = False
    try:
        if _os.path.isfile(_SH):
            _sh = _io.open(_SH, "r", encoding="utf-8", errors="replace").read()
            _C8 = ("\u3010\u6708\u5ea6\u6458\u8981\u3011" not in _sh
                   and "\u3010\u538b\u7f29\u6458\u8981\u3011" in _sh)
        else:
            _C8 = "沙漏 core.py 缺失（不可判）"
    except Exception as _e:
        _C8 = "沙漏侧不可读: %s" % str(_e)[:100]

    return all([
        check("[ACC-OPS-122] C1 季度到期·正例/负例（rnd-last >= window ⇒ 到期；差 1 轮 ⇒ 不到期）",
              _qd(1000, 500, 500) is True and _qd(999, 500, 500) is False,
              "due=%s/%s" % (_qd(1000, 500, 500), _qd(999, 500, 500))),
        check("[ACC-OPS-122] C2 边界·轮次不可得（rnd=0）⇒ **不跑**（专防原病根「每轮都当到期」）",
              _qd(0, 0, 500) is False, "rnd0=%s" % (_qd(0, 0, 500),)),
        check("[ACC-OPS-122] C3 边界·首见（无基线）⇒ 跑一次（不得因迁移而永久静默）",
              _qd(10, 0, 500) is True, "first=%s" % (_qd(10, 0, 500),)),
        check("[ACC-OPS-122] C4 TTL 三态：已过期 / 未过期 / **不可判（None，交日历退化）**",
              _te(100, 60, 40) is True and _te(99, 60, 40) is False and _te(0, 60, 40) is None,
              "t/f/n=%s/%s/%s" % (_te(100, 60, 40), _te(99, 60, 40), _te(0, 60, 40))),
        check("[ACC-OPS-122] C5 契约锁·墙钟季度触发已消 + `cached_max_rounds` 不再是死键 + 四个键已在 config 声明",
              not _C5, "; ".join(_C5)[:200]),
        check("[ACC-OPS-122] C6 参数扰动纯函数（2 次不告警 / 4 次告警 / 窗外 0 次；窗口=滚动 30 天）",
              _C6 is True, str(_C6)[:160]),
        check("[ACC-OPS-123] C7 契约锁·规则库**不得**存在活跃空成因规则 + 生成侧有护栏",
              not _C7, "; ".join(_C7)[:200]),
        check("[ACC-OPS-123] C8 沙漏正名·「月度摘要」字样=0 且「压缩摘要」在位（名实相符）",
              _C8 is True, str(_C8)[:120]),
        check("[ACC-OPS-124] C9 \u5951\u7ea6\u9501\u00b7\u8fd0\u884c\u4f53 engine/config \u952e\u96c6 \u2287 \u6e90\u7801\u5e93\u6a21\u677f\uff08\u914d\u7f6e\u526f\u672c\u76f2\u533a\uff1a\u7f3a\u952e=\u9759\u9ed8\u56de\u843d\u9ed8\u8ba4\uff09",
              _C9 is True, str(_C9)[:200]),
        check("[ACC-OPS-125] C10 契约锁·两处 24h 墙钟**周期触发**已消（call_diegin 维护第二驱动 / main.py Phase 4.1 进程内复盘）",
              not _C10, "; ".join(_C10)[:200]),
        check("[ACC-OPS-126 / R5] C11 契约锁·sync 侧 engine/config 纳入 source→runtime 逐字节对账",
              not _C11, "; ".join(_C11)[:200]),
        check("[ACC-OPS-127] C12 契约锁·维护/衰减路径四处裸日历已消（archived 清理 / 规则半衰期 / 守三·攻七 cycle / 止观门封存）",
              not _C12, "; ".join(_C12)[:200]),
        check("[ACC-OPS-127 / R5-C32a] C13·archived_retention 仅轮次/条数；真实 config 无墙钟运行键、无 [cron]",
              not _C13, "; ".join(_C13)[:200]),
    ])

def main():
    print(f"\n{'='*50}", flush=True)
    print(f"  迭进 v3.4.0 端到端测试", flush=True)
    print(f"{'='*50}", flush=True)

    print(f"\n--- 规则库 ---", flush=True)
    test_rules()
    test_verify_rule_audit()

    print(f"\n--- 缓急律 ---", flush=True)
    test_pacemaker()

    print(f"\n--- 止观门 ---", flush=True)
    test_closure()

    print(f"\n--- 去伪存真 ---", flush=True)
    test_evidence()

    print(f"\n--- 预检流程 ---", flush=True)
    test_precheck()

    print(f"\n--- 一二不过三 ---", flush=True)
    print(f"\n--- 去伪存真·证据门槛 (2026-09-22 ACC-OPS-042) ---", flush=True)
    test_evidence_gate_no_block_without_evidence()
    test_strike_mechanism()

    print(f"\n--- 异常保护 ---", flush=True)
    test_empty_context()
    test_missing_file_graceful()

    print(f"\n--- 去伪存真过滤 ---", flush=True)
    test_evidence_filter()
    test_op_contains()

    print(f"\n--- TOKEN 治理 ---", flush=True)
    test_token_governance()

    print(f"\n--- 攻七推荐 ---", flush=True)
    test_gongqi_noise_filter()

    print(f"\n--- 攻七质量门 ---", flush=True)
    test_noise_reason()

    print(f"\n--- 第十章 P0 闭环 (2026-09-05) ---", flush=True)
    test_shousan_guard_cap()
    test_arbiter_p3_resume()
    test_holder_ch10_entry()
    test_mode_residency_recovery()
    test_force_activate_alias_and_dedup()
    test_case_prototype_idempotent()
    print(f"\n--- L1 沙漏翻转/停驻/读写平衡 (2026-09-06 受权实施) ---", flush=True)
    test_l1_flip_rw_balance()
    test_l1_angle_parking()
    test_l1_user_flip_text()
    print(f"\n--- 行动时刻记忆 (2026-09-12 第1项 受权实施) ---", flush=True)
    test_action_memory_channel()
    print(f"\n--- 恒常门年龄口径 (2026-09-13 修复) ---", flush=True)
    test_constancy_age_fallback()
    print(f"\n--- 恒常门任务资格闸门/会话收口 (2026-09-13 受权·口径 A) ---", flush=True)
    print(f"\n--- 提及≠调用·shell_lex 回归锁 (2026-09-15 ACC-OPS-019) ---", flush=True)
    test_shell_lex_mention_vs_call()
    print(f"\n--- 语法门/stdout 单向锁 (2026-09-15 ACC-OPS-021) ---", flush=True)
    test_trigger_syntax_gate()
    test_engine_stdout_json_only()
    test_rule_eval_no_silent_degradation()
    test_arbiter_advisory_never_blocks()
    test_constancy_goal_gate()
    test_constancy_session_close()
    test_constancy_cold_not_recoverable()

    print(f"\n--- stdin 解码韧性 (2026-09-19 ACC-OPS-023) ---", flush=True)

    print(f"\n--- 攻七去重 (2026-09-24 ACC-OPS-048 · 独立闸门 G3 发现) ---", flush=True)
    test_gongqi_pattern_dedupe()
    test_gongqi_candidate_and_schema()
    print(f"\n--- 攻七结构性否决不升级 (2026-10-11 · 攻七判定单元口径) ---", flush=True)
    test_gongqi_structural_reject_no_escalation()
    print(f"\n--- 自照镜空转收口 (2026-09-19 ACC-OPS-024) ---", flush=True)
    test_stdin_decode_no_recursion()
    test_self_mirror_sandglass_dedup()
    print(f"\n--- 守三反重复再生 (2026-09-20 ACC-OPS-032) ---", flush=True)
    test_exit_unknown_not_judged_as_failure()
    test_shousan_rule_no_duplicate()
    test_silent_fallback_exempt_not_counted()

    print(f"\n--- 归档终态守卫 (2026-09-21 ACC-OPS-040) ---", flush=True)
    test_archive_terminal_guard()

    print(f"\n--- 改毕验回落 (2026-09-21 ACC-OPS-041) ---", flush=True)
    test_verify_fix_resets_self_error_rule()

    print(f"\n--- cron 到期·轮次口径 (2026-10-11 ACC-OPS-092 · 承 ACC-OPS-046) ---", flush=True)
    test_cron_round_due()
    test_cron_job_lock_and_backup_idempotency()

    print(f"\n--- 自照镜判据覆盖面/活性 (2026-09-25 ACC-OPS-050/053 · 独立闸门 G3 发现) ---", flush=True)
    test_self_mirror_calibration_scope()

    print(f"\n--- 自照镜资源判据 (2026-09-25 ACC-OPS-055) ---", flush=True)
    test_self_mirror_token_budget()

    print(f"\n--- 钩子遥测·规则数快照 (2026-09-25 ACC-OPS-056) ---", flush=True)
    test_hook_rules_telemetry()

    print(f"\n--- 闸门判据自身 (2026-09-25 ACC-OPS-051/052 · 独立闸门 G1 发现) ---", flush=True)
    test_gate_os_task_result()
    test_gate_red_is_warning()

    print(f"\n--- 自照镜存储判据 (2026-09-25 ACC-OPS-059) ---", flush=True)
    test_self_mirror_storage_budget()

    print(f"\n--- 外部审计回执记录器 (2026-09-25 ACC-OPS-062) ---", flush=True)
    test_gate_external_receipt_recorder()

    print(f"\n--- G1 轮次分支路径覆盖 (2026-10-11 ACC-OPS-092 · 承 ACC-OPS-062) ---", flush=True)
    test_gate_g1_round_path_runs()

    print(f"\n--- G1 真源可读性·不可判 (2026-09-25 ACC-OPS-065 · GAP-01) ---", flush=True)
    test_gate_g1_dependency_readable()
    test_gate_g1_skipped_not_pass()

    print(f"\n--- G1 文档真源一致性·门禁接线 (2026-10-06 W2) ---", flush=True)
    test_gate_g1_doc_truth()

    print(f"\n--- G4 README 计数对账 (2026-09-25 ACC-OPS-066 · GAP-03) ---", flush=True)
    test_gate_g4_readme_count()

    print(f"\n--- G4 §二 纸面条款标注对账 (2026-09-25 ACC-OPS-072) ---", flush=True)
    test_gate_g4_paper_clause_marked()
    test_source_health_degrade()
    test_source_health_preserves_failure_context_during_recovery()
    test_shalou_source_health_real_probe()
    test_no_unreachable_except_handlers()
    test_mapping_lock_coexistence()
    test_anomaly_vault_entry()

    print(f"\n--- Shalou 载入口径收窄 (2026-09-26 ACC-OPS-081) ---", flush=True)
    test_shalou_load_narrowing()

    print(f"\n--- §二 逐行 → 代码位置对账 (2026-09-26 ACC-OPS-080) ---", flush=True)
    test_section2_param_code_map()

    print(f"\n--- G6 外部审计新鲜度 (2026-09-25 ACC-OPS-061) ---", flush=True)
    test_gate_external_audit_freshness()

    print(f"\n--- G1 stale 上限·窗口任务 (2026-09-25 ACC-OPS-058) ---", flush=True)
    test_gate_stale_limit_window()

    print(f"\n--- 闸门修复路径闭环 (2026-09-25 ACC-OPS-054) ---", flush=True)
    test_gate_repair_path()

    print(f"\n--- 设计退出码豁免 (2026-10-08 整改 ③-a) ---", flush=True)
    test_designed_exit_not_judged_as_failure()

    print(f"\n--- 判据返回值·搜索族退出码 (2026-10-08 整改 4.2-①) ---", flush=True)
    test_designed_exit_search_family()

    print(f"\n--- 修复通道白名单·规则层 (2026-10-08 整改 4.2-②) ---", flush=True)
    test_repair_channel_not_locked_by_own_rules()

    print(f"\n--- G1 轮次口径对齐调度器 (2026-10-08 整改 4.1) ---", flush=True)
    test_gate_g1_round_driven()

    print(f"\n--- 闸门计数口径 (2026-10-11 ACC-OPS-092) ---", flush=True)
    test_gate_verdict_counting()

    print(f"\n--- G1 结构性判据·零定时器终态 (2026-10-11 ACC-OPS-092) ---", flush=True)
    test_timerless_terminal_judges()

    print(f"\n--- 命令未执行豁免 (2026-10-08 ACC-OPS-090) ---", flush=True)
    test_not_executed_not_judged_as_failure()

    print(f"\n--- 声明表契约锁·引擎↔钩子 (2026-10-08 ACC-OPS-090) ---", flush=True)
    test_designed_exit_engine_hook_parity()

    print(f"\n--- staging 同尺化·双向判据 (2026-10-14 ACC-OPS-111 补判据) ---", flush=True)
    test_audit_staging_same_ruler()

    print(f"\n--- DETECT 跨会话解析·双向判据 (2026-10-14 ACC-OPS-115) ---", flush=True)
    test_detect_pending_cross_session()
    print(f"\n--- 桶/成因分立·双向判据 (2026-10-14 ACC-OPS-118) ---", flush=True)
    test_strike_cause_signature()
    print(f"\n--- 沙漏侧外部观察者 · 三态判据 (2026-10-14 ACC-OPS-119) ---", flush=True)
    test_shalou_watchdog_three_states()
    print(f"\n--- DETECT 退出码记录配对 (2026-10-14 ACC-OPS-120) ---", flush=True)
    test_detect_exitcode_record_pairing()
    print(f"\n--- 外部闸门取新·跨月日志合并 (2026-10-14 ACC-OPS-121) ---", flush=True)
    test_self_mirror_gate_results_freshness()
    print(f"\n--- 日历口径残留·月度/季度任务 (2026-10-14 ACC-OPS-122/123) ---", flush=True)
    test_calendar_clock_residue()
    print(f"\n--- 真源定位器·单源/清单/跳版 (2026-10-18 ACC-OPS-129) ---", flush=True)
    test_doc_root_single_source()
    print(f"\n--- ACC-OPS-130 manifest schema/template ---", flush=True)
    test_doc_manifest_schema()

    total = passed + failed
    print(f"\n{'='*50}", flush=True)
    print(f"  结果: {passed}/{total} 通过 ({failed} 失败)", flush=True)
    print(f"{'='*50}", flush=True)

    return 1 if failed > 0 else 0

def test_doc_root_single_source():
    """[ACC-OPS-129 2026-10-18] 真源定位器四态：派生 / 清单 / 双真源 / 跳版。

    病根：真源根与文件名写死在代码里 ⇒ 换机失效；两套同名 v1.3.4 并存时各自"自证绿灯"。
    判据：
      B 边界：DGEN_HOME=<x>/.codex/diegin ⇒ 根派生为 <x>/迭进沙漏/真源
      P 正例：清单 bytes/sha 与实际一致 ⇒ ok
      N1 负例：生效根里同文档异哈希 ⇒ 判红（双真源）
      N2 负例：同根多版本并存 ⇒ 判红（旧版须移入 归档/）
      N3 负例：版本谱系无 lineage 登记 ⇒ 判红（跳版未登记）
      N4 边界：DGEN_DOC_ROOT 覆盖优先于派生（指到空目录 ⇒ 清单缺失，判红而非回落）
    """
    import io as _io, os as _os, sys as _sys, json as _json, tempfile as _tf, shutil as _sh, hashlib as _hl
    _eng = _os.path.dirname(_os.path.abspath(__file__))
    if _eng not in _sys.path:
        _sys.path.insert(0, _eng)
    try:
        import doc_locator as _dl
    except Exception as _e:
        return check("[ACC-OPS-129] 定位器可导入", False, str(_e)[:120])

    _old = _os.environ.pop("DGEN_DOC_ROOT", None)
    _base = _tf.mkdtemp(prefix="loc129_")
    try:
        _home = _os.path.join(_base, ".codex", "diegin")
        _os.makedirs(_home)
        _want = _os.path.join(_base, "迭进沙漏", "真源")
        check("[ACC-OPS-129-B] 根由 DGEN_HOME 派生", _dl.derive_root(_home) == _want, str(_dl.derive_root(_home)))

        _root = _want
        _os.makedirs(_root)

        def _mk(name, body):
            _p = _os.path.join(_root, name)
            _io.open(_p, "w", encoding="utf-8", newline="\n").write(body)
            return _p

        def _sha(p):
            return _hl.sha256(_io.open(p, "rb").read()).hexdigest().upper()

        _docs = {"diegin": _mk("D v1.3.4.txt", "# D v1.3.4\n"),
                 "shalou": _mk("S v1.3.4.txt", "# S v1.3.4\n"),
                 "manual": _mk("M v1.3.4.txt", "# M v1.3.4\n")}
        # [ACC-OPS-130] 夹具须与真源清单同形（缺键/多键会被 validate_manifest 判红）
        _man = {"schema": 1, "root_policy": "DGEN_DOC_ROOT > DGEN_HOME 派生",
                "updated_at": "2026-10-18", "current": "v1.3.4",
                "active_roots": [], "retired_roots": [],
                "documents": {}, "lineage": []}
        for _k, _p in _docs.items():
            _man["documents"][_k] = {"name": _k, "file": _os.path.basename(_p), "version": "1.3.4",
                                     "bytes": _os.path.getsize(_p), "sha256": _sha(_p),
                                     "updated_at": "2026-10-18", "history": ["1.3.1", "1.3.4"],
                                     "decl": "真源引用", "anchors": ["## 附录 A"]}
            _man["lineage"].append({"doc": _k, "from": "1.3.1", "to": "1.3.4", "kind": "jump",
                                    "approved_by": "user", "date": "2026-10-18", "reason": "夹具"})

        def _save():
            _io.open(_os.path.join(_root, "真源清单.json"), "w", encoding="utf-8").write(
                _json.dumps(_man, ensure_ascii=False))

        _save()
        _os.environ["DGEN_DOC_ROOT"] = _root
        _r = _dl.locate()
        check("[ACC-OPS-129-P] 清单与实际一致 ⇒ ok", bool(_r["ok"]), str(_r["issues"]))

        _alt = _os.path.join(_base, "alt")
        _os.makedirs(_alt)
        _io.open(_os.path.join(_alt, "D v1.3.4.txt"), "w", encoding="utf-8").write("# D changed\n")
        _man["active_roots"] = [_alt]
        _save()
        _r = _dl.locate()
        check("[ACC-OPS-129-N1] 生效根异哈希 ⇒ 判红（双真源）",
              (not _r["ok"]) and any("双真源" in _i for _i in _r["issues"]), str(_r["issues"]))
        _man["active_roots"] = []

        _io.open(_os.path.join(_root, "D v1.3.3.txt"), "w", encoding="utf-8").write("# old\n")
        _save()
        _r = _dl.locate()
        check("[ACC-OPS-129-N2] 同根多版本并存 ⇒ 判红",
              (not _r["ok"]) and any("同根存在" in _i for _i in _r["issues"]), str(_r["issues"]))
        _os.remove(_os.path.join(_root, "D v1.3.3.txt"))

        _man["lineage"] = [e for e in _man["lineage"] if e["doc"] != "diegin"]
        _save()
        _r = _dl.locate()
        check("[ACC-OPS-129-N3] 跳版无 lineage 登记 ⇒ 判红",
              (not _r["ok"]) and any("谱系断档" in _i for _i in _r["issues"]), str(_r["issues"]))
        _man["lineage"].append({"doc": "diegin", "from": "1.3.1", "to": "1.3.4", "kind": "jump"})

        _empty = _os.path.join(_base, "empty")
        _os.makedirs(_empty)
        _os.environ["DGEN_DOC_ROOT"] = _empty
        _r = _dl.locate()
        check("[ACC-OPS-129-N4] env 覆盖优先（空目录不回落派生）",
              (not _r["ok"]) and _r["root"] == _empty and any("清单缺失" in _i for _i in _r["issues"]),
              "%s | %s" % (_r["root"], _r["issues"]))
    except Exception as _e:
        check("[ACC-OPS-129] 判据执行异常", False, str(_e)[:160])
    finally:
        _os.environ.pop("DGEN_DOC_ROOT", None)
        if _old is not None:
            _os.environ["DGEN_DOC_ROOT"] = _old
        _sh.rmtree(_base, ignore_errors=True)

def test_doc_manifest_schema():
    """[ACC-OPS-130 2026-10-18] 真源清单形状：schema + 模板 + 判据（B 方案）。

    病根：`真源清单.json` 在真源根（git 仓外）⇒ 无版本管理；若整份搬进仓内，
      又会造出第二份真值（正是 ACC-OPS-129 要消灭的漂移源）。
    口径：活清单仍是唯一真值；仓内只留 `engine/doc_manifest_schema.json` 与模板，
      由 `doc_locator.validate_manifest()` 在每次 locate() 时校验 —— 缺键/多键/类型/
      schema 版本不符一律判红（fail-closed：不认的形状不进权衡）。
    判据：
      P1 模板与 schema 键集逐层一致（模板可能漂移，故单列一条）
      P2 模板自身过校验（复制即填，形状自洽）
      P3 活清单过同一校验（真源根不可判时改判「不可判」，不冒充通过）
      N1 多出未登记键 ⇒ 判红
      N2 缺必填键 ⇒ 判红
      N3 类型不符（bytes 写成字符串）⇒ 判红
      N4 schema 版本不符 ⇒ 判红
    """
    import io as _io, os as _os, sys as _sys, json as _json
    _eng = _os.path.dirname(_os.path.abspath(__file__))
    if _eng not in _sys.path:
        _sys.path.insert(0, _eng)
    try:
        import doc_locator as _dl
        _sch = _dl.load_schema()
        _tpl = _json.load(_io.open(_dl.template_path(), encoding="utf-8"))
    except Exception as _e:
        return check("[ACC-OPS-130] schema/模板可读", False, str(_e)[:120])

    def _keys(_spec):
        return set(_spec.get("required") or []) | set((_spec.get("properties") or {}).keys())

    _ms = _sch.get("manifest") or {}
    _same = _keys(_ms) == set(_tpl)
    _dspec = _sch.get("document") or {}
    for _dk in (_ms.get("properties", {}).get("documents", {}) or {}).get("required") or []:
        _same = _same and _keys(_dspec) == set((_tpl.get("documents") or {}).get(_dk) or {})
    _same = _same and _keys(_sch.get("lineage_entry") or {}) == set((_tpl.get("lineage") or [{}])[0])
    _same = _same and _keys(_sch.get("retired_root") or {}) == set((_tpl.get("retired_roots") or [{}])[0])
    check("[ACC-OPS-130-P1] 模板与 schema 键集逐层一致", _same, "模板缺键/多键即判红")

    _p2 = _dl.validate_manifest(_tpl)
    check("[ACC-OPS-130-P2] 模板自身过校验（复制即填）", not _p2, str(_p2))

    _loc = _dl.locate()
    if _loc.get("root"):
        check("[ACC-OPS-130-P3] 活清单过同一校验", bool(_loc["ok"]), str(_loc["issues"])[:160])
    else:
        check("[ACC-OPS-130-P3] 无真源根 ⇒ 判不可判（不冒充通过）",
              (not _loc["ok"]) and any("不可判" in i for i in _loc["issues"]), str(_loc["issues"]))

    def _mut(fn):
        _m = _json.loads(_json.dumps(_tpl, ensure_ascii=False))
        fn(_m)
        return _dl.validate_manifest(_m)

    _n1 = _mut(lambda m: m.__setitem__("extra_key", 1))
    check("[ACC-OPS-130-N1] 多出未登记键 ⇒ 判红", any("未登记键" in i for i in _n1), str(_n1))

    _n2 = _mut(lambda m: m.pop("root_policy"))
    check("[ACC-OPS-130-N2] 缺必填键 ⇒ 判红", any("缺必填键" in i for i in _n2), str(_n2))

    _n3 = _mut(lambda m: m["documents"]["diegin"].__setitem__("bytes", "76369"))
    check("[ACC-OPS-130-N3] 类型不符 ⇒ 判红", any("类型应为" in i for i in _n3), str(_n3))

    _n4 = _mut(lambda m: m.__setitem__("schema", 99))
    check("[ACC-OPS-130-N4] schema 版本不符 ⇒ 判红", any("schema_version" in i for i in _n4), str(_n4))


if __name__ == "__main__":
    sys.exit(main())
