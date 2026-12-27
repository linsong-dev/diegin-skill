# -*- coding: utf-8 -*-
# error_detector.py - 一二不过三·第一环：错误发现与记录
# 归属原则：一二不过三（三错锁）
#   第1步：检测错误（check_file / check_cmd）
#   第2步：记录strike（recording_self_error → strikes_db）
#   第3步：触发阻断（第2次strike后 → dgen_overrides.json）
#   (注：立改+改毕验 由 P1-3 实现)
# ============================================


import os, sys, io, json, datetime, re

# 编码乱码特征
MOJIBAKE_CHARS = set(range(0x0080, 0x00A0)) | set(range(0x2000, 0x2070))

# 失败关键词
FAIL_GIT = ["connection was reset","connection reset","connection timed out",
            "could not resolve host","fatal: unable to access","recv failure",
            "could not read from remote","authentication failed"]

FAIL_CMD = ["command not found","is not recognized","access is denied",
            "permission denied","cannot find","timed out","timeout"]


def _is_probe_command(cmd: str) -> bool:
    """探测类命令判定（[P0-20260825] 误伤豁免）：
    端口/连通性/HTTP状态码/健康检查类探测失败是"探测结果"而非 AI 错误。
    例如 curl 127.0.0.1:9222（浏览器未开时 exit=1）、curl -o NUL -w "%{http_code}"（代理未开时 exit=1）、
    Test-NetConnection 连通性测试。这类失败记 strike 会污染一二不过三并误升级熔断/override。
    """
    c = (cmd or "").lower()
    if not c or not c.strip():
        return False
    probe_markers = (
        "-o nul",                    # curl 静默输出到 NUL（只看状态码/连通性）
        "%{http_code}",              # curl 仅取 HTTP 状态码
        "--connect-timeout",         # 显式连接超时探测
        "-connecttimeout",
        "test-netconnection",        # PowerShell 连通性测试
        "test-connection",
        "get-process chrome",        # 进程存在性探测（发布流程常查）
        "--version",                 # 工具版本探测（环境检查，失败=未安装而非 AI 错误）
        "-version",
        "get-command",               # 命令存在性探测
        "where.exe",
        "where ",                    # where 命令探测
    )
    if any(m in c for m in probe_markers):
        return True
    # 纯环境探测命令：仅查询工具/解释器是否存在（node/python/codex/py 等）
    env_probe = (
        "python --version", "py --version", "node --version", "node -v",
        "codex --version", "git --version", "npm --version", "python -v",
        "py -", "py -0",
    )
    if any(e in c for e in env_probe):
        return True
    # 本机/回环地址探测：curl/请求类命令指向 localhost/127.0.0.1 属服务可用性探测
    local_marks = ("127.0.0.1", "localhost", "[::1]")
    if any(m in c for m in local_marks):
        if any(k in c for k in ("curl", "invoke-webrequest", "invoke-restmethod", "test-netconnection")):
            return True
        if "http://" in c or "https://" in c:
            return True
    return False


# [DGEN 2026-10-08 整改 ③-a] 「设计退出码」（designed_exit）声明表。
#   病根：一批**判据 / 对账类**入口用非零退出表达「有差异 / 有发现」—— 退出码本身就是
#     判据的**返回值**，不是执行者的失误。旧口径「exit != 0 ⇒ 兜底 command_failure」
#     把它们一并记成 strike：实测 2026-10-08 00:45 / 01:00 / 01:11 连续三次跑验收命令
#     （sync.ps1 check / 别名护栏 / 闸门+自检）⇒ command_failure 计满 3
#     ⇒ 一二不过三**全量阻断全部 Bash**（连 echo 都进不去），而三条没有一条是缺陷。
#   为什么该豁免：三错锁记的是**执行者的失误**；判据返回值是**外部状态**
#     （差异在不在、闸门红不红、别名有没有被遮蔽）。混记 = 把「世界的事实」记成「我的错」，
#     与 truncation_notice / probe_command 同族（都是同类误伤）。
#   防过度放宽（三条同时成立才豁免，缺一不可）：
#     ① 入口必须在**本声明表**内；② 子命令必须命中（如 sync.ps1 只认 check）；
#     ③ 豁免**不静默** —— 打 [DESIGNED-EXIT-SKIP] 行留痕，且记 _exempt_reason。
#   未命中者口径**一行未动**（含 FAIL_CMD 关键词与兜底 command_failure）。
DESIGNED_EXIT_PATTERNS = (
    # (入口正则, 必需出现的子命令关键词元组；空元组=不限定, 允许的退出码元组；None=任意非零)
    (r"sync\.ps1", ("check",), None),
    (r"sync_shalou\.ps1", ("check",), None),
    (r"diegin_gate\.py", ("g1", "g2", "g3", "g4", "g5", "g6", "all"), None),
    (r"diegin_self_check\.py", (), None),
    (r"真源校验\.py", (), None),
    (r"T_检查别名遮蔽\.ps1", (), None),
    # [DGEN 2026-10-08 整改 4.2-①] 搜索族：`rg`/`grep`/`findstr` 无匹配时退出码 = **1**
    #   —— 那是「搜索这一动作的判据返回值」（无匹配），不是执行者失误。
    #   实测病根（2026-10-08 10:50）：本会话连续两条 `rg` 搜索**未命中** ⇒ exit=1
    #   ⇒ 被记 command_failure ×2 ⇒ 一二不过三全量阻断全部工具（含它自己宣称的修复通道）。
    #   防过度放宽（关键）：**只豁免 exit == 1**。exit ≥2 是 rg 的真故障
    #   （用法错 / 正则错 / 文件不可读），仍按原口径判失败。
    (r"(?:^|[\s;&|()\"'=])"
     r"rg(?:\.exe)?"
     r"(?:\s|$)", (), (1,)),
    (r"(?:^|[\s;&|()\"'=])"
     r"(?:grep|egrep|fgrep)"
     r"(?:\.exe)?(?:\s|$)", (), (1,)),
    (r"findstr(?:\.exe)?(?:\s|$)", (), (1,)),
)


# [ACC-OPS-090 2026-10-08] 「命令**未执行**」不是执行者失误 —— 两类信号，同一族。
#   ① 平台安全策略拒绝（harness 侧）：harness 对「枚举 → 管道删除」一类跨壳命令**直接拒绝执行**，
#      返回文案形态固定 —— 结论缀在命令文本之后：`<cmd> ... rejected: blocked by policy`。
#      取证：会话 jsonl 内该文案 **174 次 / 4 个会话**（2026-09-16、10-05、10-07、10-08）。
#   ② 迭进自身阻断（hook 侧）：`Command blocked by PreToolUse hook: …`。该提示由钩子返回、
#      **被平台当作工具输出回灌** ⇒ 于是「被自己拦住」也会记一条 command_failure ⇒ 计数不降
#      ⇒ 解锁后立刻重新锁死（2026-10-08 12:27 / 12:37 / 12:38 实测三轮，其中一轮只是
#      `Write-Output "alive"` 探针）。这是最恶劣的一种：**安全阀自带正反馈**。
#   为什么必须豁免：这两类里**命令根本没跑**；把平台/hook 的拒绝计成执行者失误，
#   等于让安全阀自己把计数推向阈值 —— 「有判据、无修复路径」的自我实现版。
#   防过度放宽（ACC-OPS-025 治过的同一个漏洞：读到含该词的数据 ≠ 命令失败）：
#     · ① 短语须落在文本**尾部 200 字符**内，且响应体量 ≤ 8000（拒绝文案只含命令文本）；
#     · ② 短语须落在文本**头部 200 字符**内（正常输出不可能以该阻断提示开头）。
#   边界：本判据只在「已判定非零退出、正准备记失败」之后生效 ⇒ 不可能掩盖正常路径。
NOT_EXECUTED_MAXLEN = 8000
NOT_EXECUTED_SPAN = 200
NOT_EXECUTED_POLICY_RE = re.compile(r"rejected:\s*blocked by policy", re.IGNORECASE)
NOT_EXECUTED_SELFBLOCK_RE = re.compile(r"command blocked by[^\r\n]{0,60}hook", re.IGNORECASE)


def _not_executed_notice(text: str) -> str:
    """文本是否命中「命令未执行」提示。命中返回类别串，未命中返回 ""。

    ⚠ 与 `hooks/diegin_post_tool.ps1` 的 not-executed 分支**同口径**：两处必须同时改
      （同 DESIGNED_EXIT_PATTERNS 的纪律）。
    """
    s = (text or "").strip()
    if not s:
        return ""
    if len(s) <= NOT_EXECUTED_MAXLEN and NOT_EXECUTED_POLICY_RE.search(s[-NOT_EXECUTED_SPAN:]):
        return "platform_policy_reject"
    if NOT_EXECUTED_SELFBLOCK_RE.search(s[:NOT_EXECUTED_SPAN]):
        return "dgen_self_block"
    return ""


# ============================================================
# [v1.3.1 S1-03] 只读/审计通道豁免（与 hooks 侧同口径；两处必须同时改）
#   hooks/diegin_pre_tool.ps1 Test-DieginReadonlyExempt
#   hooks/diegin_post_tool.ps1 $roExempt 分支
#   真源: var/state/readonly_exempt.json（缺失时用本表兜底）
# ============================================================
READONLY_EXEMPT_ANY = (
    r"sqlite3(?:\.exe)?[^\r\n]{0,400}mode=ro",
    (r"(?:^|[\s;&|()=])"
     r"(?:cat|type|dir|ls)"
     r"(?:\.exe)?(?:\s|$)"),
    (r"(?:^|[\s;&|()=])"
     r"(?:grep|rg|findstr|where)"
     r"(?:\.exe)?(?:\s|$)"),
    r"(?:^|[\s;&|()=])Get-(?:Item|ChildItem|Content|FileHash)(?:\s|$)",
)
READONLY_EXEMPT_DENY = (
    r"(?:^|[\s;&|()=])(?:Set|Add|Clear|Remove|Move|Copy|Rename)-[A-Za-z]",
    r"WriteAll(?:Text|Bytes|Lines)",
    r"(?:^|[^>|])(?:>>|>)(?!&)",
)

COORDINATION_READONLY_ACTIONS = frozenset({"list_agents", "wait_agent"})


def _coordination_action(tool_name: str) -> str:
    """Return the collaboration action from compact or dotted host names."""
    normalized = re.sub(r"[^a-z0-9_]+", "_", str(tool_name or "").strip().lower())
    marker = "collaboration"
    index = normalized.rfind(marker)
    if index < 0:
        return ""
    action = normalized[index + len(marker):].strip("_")
    return action or "collaboration"


def _is_coordination_readonly(tool_name: str) -> bool:
    return _coordination_action(tool_name) in COORDINATION_READONLY_ACTIONS


def _readonly_exempt_config():
    """优先读真源 JSON；不可读时返回 (None, None) 走内嵌兜底。"""
    try:
        _p = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))), "var", "state", "readonly_exempt.json")
        with io.open(_p, "r", encoding="utf-8") as _f:
            _d = json.load(_f)
        return tuple(_d.get("match_any") or ()), tuple(_d.get("match_none") or ())
    except Exception:
        return None, None


def _is_readonly_exempt(cmd: str) -> str:
    """只读/审计命令豁免判定。命中返回模式串，未命中返回 ""。

    ⚠ 与 hooks 侧 Test-DieginReadonlyExempt 同口径：两处必须同时改。
    """
    if not cmd:
        return ""
    _any, _none = _readonly_exempt_config()
    if not _any:
        _any, _none = READONLY_EXEMPT_ANY, READONLY_EXEMPT_DENY
    _hit = ""
    for _p in _any:
        try:
            if re.search(_p, cmd, re.IGNORECASE):
                _hit = _p
                break
        except Exception:
            continue
    if not _hit:
        return ""
    for _p in (_none or ()):
        try:
            if re.search(_p, cmd, re.IGNORECASE):
                return ""
        except Exception:
            continue
    return _hit


def _is_designed_exit(cmd: str, exit_code=None) -> str:
    """命令是否命中「设计退出码」声明表。命中返回模式串，未命中返回 ""。

    ⚠ 与 hooks/diegin_post_tool.ps1 的 $script:DGEN_DESIGNED_EXIT **同口径**：
      两处必须同时改，否则钩子与引擎判据分叉（一边豁免、一边照记 strike）。

    [2026-10-08 整改 4.2-①] 新增 `exit_code` 之门：声明表第三元为**允许的退出码**。
      · None  ⇒ 该入口的任意非零退出都属判据返回值（旧口径，保持不变）；
      · (1,)  ⇒ 只有 exit == 1 豁免（搜索族「无匹配」）；exit ≥2 / 未知 ⇒ 不豁免。
      · 调用方不传 exit_code 时，受限声明**一律不豁免**（不能凭一句命令文本就放行）。
    """
    c = (cmd or "").lower()
    if not c.strip():
        return ""
    for _pat, _subs, _exits in DESIGNED_EXIT_PATTERNS:
        # 大小写不敏感：与钩子侧 PowerShell 的 `-match`（默认忽略大小写）**同口径**，
        # 否则 `T_检查别名遮蔽.ps1` 在引擎侧（已 lower）永不命中 ⇒ 两处判据分叉。
        if not re.search(_pat, c, re.IGNORECASE):
            continue
        if not _subs or any(_s in c for _s in _subs):
            if _exits is not None:
                if exit_code is None:
                    continue
                try:
                    if int(exit_code) not in _exits:
                        continue
                except Exception:
                    continue
            return _pat
    return ""


# [ACC-OPS-038 2026-09-20] 错误记录形态判据（与钩子 ACC-OPS-025/031 同口径）。
#   病根：引擎侧 `check_cmd` 首句是 `if exit_code != 0:`，而 ``None != 0`` 为真 ⇒
#   「退出码未知」被当成「退出码非 0」，再因无 FAIL_CMD 关键词命中，落进兜底的
#   `command_failure(medium, matched="")`。钩子早就不猜了（不合成 exit），引擎一直在猜，
#   于是**一条执行成功的命令被判成失败**，并触发一二不过三锁死全部通道（2026-09-20 实测 3 次）。
#   本函数给出「不猜」时的唯一合法判据：只有输出里带 PowerShell 真实错误记录形态才算失败。
_ERROR_RECORD_MARKERS = (
    "+ categoryinfo",
    "+ fullyqualifiederrorid",
    "nativecommanderror",
    "at line:",
    "pssecurityexception",
    "unauthorizedaccessexception",
    "parsererror",
    "cannot find drive",
    "drivenotfound",
)


def _has_error_record_form(text: str) -> bool:
    """输出中是否含 PowerShell 真实错误记录形态（读文件读到错误字样**不算**）。"""
    t = (text or "").lower()
    return any(m in t for m in _ERROR_RECORD_MARKERS)


def _exit_is_known(exit_code) -> bool:
    """退出码是否已知（None/空串视为未知 —— 未知不得参与判定）。"""
    if exit_code is None:
        return False
    if isinstance(exit_code, str) and not exit_code.strip():
        return False
    return True


def build_success_baseline(success_log_path=None, patterns_path=None, evidence_path=None):
    """P3-11 守三期望行为来源：从 success_log / success_patterns / evidence_trail 提取成功基线。
    返回 {key: {"source","count","expectation","confidence"}}，key=op/tool/scenario"""
    import json as _json
    from collections import Counter as _Counter
    _base = os.path.dirname(os.path.abspath(__file__))
    baseline = {}
    # 源1: success_log.json（成功操作签名：op -> 成功理由）
    _sl = success_log_path or os.path.join(_base, "..", "workspace", "success_log.json")
    try:
        with open(_sl, "r", encoding="utf-8") as _f:
            _logs = _json.load(_f)
        _op_cnt = _Counter()
        _op_notes = {}
        for _x in _logs:
            if not isinstance(_x, dict):
                continue
            _op = str(_x.get("op", "") or "")
            if not _op:
                continue
            _op_cnt[_op] += 1
            _rs = _x.get("reasons") or []
            _note = ";".join(str(r) for r in _rs[:3])
            _op_notes[_op] = _note or _op_notes.get(_op, "")
        for _op, _c in _op_cnt.items():
            baseline[_op] = {"source": "success_log", "count": _c,
                             "expectation": _op_notes.get(_op, "") or "success",
                             "confidence": min(5.0, 3.0 + _c * 0.5)}
    except Exception:
        pass
    # 源2: success_patterns.json 非空 decision_logic（期望行为=决策逻辑）
    _sp = patterns_path or os.path.join(_base, "rules", "success_patterns.json")
    try:
        with open(_sp, "r", encoding="utf-8") as _f:
            _pats = _json.load(_f)
        for _p in _pats:
            _logic = str(_p.get("decision_logic", "") or "").strip()
            if not _logic:
                continue
            _scene = str(_p.get("trigger_scenario", "") or "")
            _key = _scene if _scene else str(_p.get("pattern_name", "") or "")
            if _key:
                baseline[_key] = {"source": "pattern", "count": _p.get("triggered_count", 0) or 0,
                                  "expectation": _logic, "confidence": _p.get("confidence", 0) or 0}
    except Exception:
        pass
    # 源3: evidence_trail pass 记录（工具级已验证成功基线）
    _ev = evidence_path or os.path.join(_base, "..", "..", "var", "state", "evidence_trail.json")
    try:
        with open(_ev, "r", encoding="utf-8") as _f:
            _evs = _json.load(_f)
        _tool_cnt = _Counter()
        for _x in _evs:
            if isinstance(_x, dict) and _x.get("verdict") == "pass":
                _ctx = _x.get("context", {}) or {}
                _tool = _ctx.get("tool") or _x.get("rule_id") or ""
                if _tool and _tool not in ("r1", "r2", "test_active", "test_staging"):
                    _tool_cnt[_tool] += 1
        for _tool, _c in _tool_cnt.items():
            if _c >= 3 and _tool not in baseline:
                baseline[_tool] = {"source": "evidence", "count": _c,
                                   "expectation": "exit_0", "confidence": 5.0}
    except Exception:
        pass
    return baseline


class ErrorDetector:
    """全局操作监控器。"""
    
    def __init__(self, tracker_or_engine=None):
        self._tracker = None
        if tracker_or_engine is not None:
            # Support passing either a BehaviorTracker or a RuleEngine
            from tracker import BehaviorTracker
            if isinstance(tracker_or_engine, BehaviorTracker):
                self._tracker = tracker_or_engine
            else:
                # Assume it's a RuleEngine, create tracker from it
                self._tracker = BehaviorTracker(tracker_or_engine)
        self._log = []
        # [ACC-OPS-033 2026-09-20] 豁免标记：check_cmd 的「截断/探测类」豁免分支是有意判**非错误**，
        #   但它们已 return None；而 detect_and_record 把「result is None」当成「未匹配任何规则」
        #   ⇒ 被豁免的调用反被记成 silent_* 沉默失败（实测：exit=1+截断、exit=1+探测命令 各 +1）。
        #   记下豁免原因，供 detect_and_record 区分「豁免」与「真的没有规则可判」。
        self._exempt_reason = ""
        self._tool_name = ""            # [F2] 只读豁免转 tool_error 时用于拼错误类型
    
    def _get_tracker(self):
        if self._tracker is None:
            try:
                from evo.main import _get_tracker as _gt
                self._tracker = _gt()
            except ImportError:
                try:
                    from tracker import BehaviorTracker
                    from evo.main import _get_engine as _ge
                    re = _ge()
                    self._tracker = BehaviorTracker(re)
                except ImportError:
                    return None
        return self._tracker
    
    def check_file(self, path, data):
        """检测文件编码问题。"""
        issues = []
        if data[:3] == b"\xef\xbb\xbf":
            issues.append("BOM")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            issues.append("INVALID_UTF8")
            return {"error":"encoding_write_corruption","severity":"critical",
                    "detail":"非UTF-8: " + os.path.basename(path),"checks":issues}
        repl = text.count("\ufffd")
        if repl:
            issues.append("REPLACE_" + str(repl))
        na = [c for c in text if ord(c) > 127]
        if len(na) >= 5:
            cjk = sum(1 for c in na if 0x4E00 <= ord(c) <= 0x9FFF)
            moji = sum(1 for c in na if ord(c) in MOJIBAKE_CHARS)
            if moji > 0 and cjk == 0:
                issues.append("MOJIBAKE")
        if issues:
            sev = "critical" if any("BOM" in i or "REPLACE" in i or "MOJIBAKE" in i for i in issues) else "high"
            return {"error":"encoding_write_corruption","severity":sev,
                    "detail":os.path.basename(path) + ": " + ", ".join(issues), "checks":issues}
        return None
    
    def check_cmd(self, cmd, exit_code, out, err, dur):
        """检测命令失败。"""
        combined = (out + " " + err).lower()
        # [ACC-OPS-038 2026-09-20] 退出码未知 ⇒ **不猜**（与钩子 ACC-OPS-025/031 同口径）。
        # [ACC-OPS-045 2026-09-24] 收口：未知退出码 **一律不判失败**，撤掉 ACC-OPS-038 留的
        #   「未知 + 错误记录形态 ⇒ 仍判失败」那条分支。
        #   撤它的依据（实测，不是推理）—— 该分支真实触发 3 次，**精度 0/3，全部是假失败**，
        #   而它是唯一能把 command_failure 推到第 3 次的入口 ⇒ 一触发即全局锁死，且锁死时
        #   连修复通道都进不去（2026-09-24 19:47~19:48 实测：echo / list_mcp_resources 全被拦，
        #   日志自己都标了 `(阻断机制bug!)`）。三次原文：
        #     ① `Get-WinEvent ... : No events were found that match the specified selection criteria`
        #        —— 这是**"查无事件"的正常空结果**，命令执行成功、结论有效，却被判命令失败；
        #     ② 一条**读取**命令，其输出是 `# 缺轮审计 ...`（文件正文），只因正文里含
        #        `At line:3 char:61` 就当成了命令失败 —— 读到错误**字样** ≠ 命令失败；
        #     ③ 同族（A1 交付标记写成裸词被 PS 当命令执行，钩子侧已豁免，引擎侧又判一次）。
        #   判据本身的病：`_has_error_record_form` 判的是**输出内容**特征，而输出内容可以是
        #   **被读到的数据**（日志/源码/报告/查空结果）⇒ 任何"读一份包含报错文本的文件"都会落网。
        #   这与 ACC-OPS-025 治过的是同一个漏洞，只是从"关键词命中"换成了"形态命中"（换了门面）。
        #   新口径：未知 ⇒ 不判失败（`_exit_is_known` 的契约本就写着"未知不得参与判定"），
        #   但**不吞证据** —— 带错误记录形态时另打 [UNCERTAIN-EVIDENCE] 行把原文留在审计日志里，
        #   供人 / 守三复核；它**不计 strike**、**不进** silent_cmd 沉默失败统计（_exempt_reason）。
        #   防过度放宽：已知 exit != 0 的真失败路径**一行未动**（含 FAIL_CMD 关键词与兜底 command_failure）。
        if not _exit_is_known(exit_code):
            self._exempt_reason = "exit_unknown"
            if _has_error_record_form(out + " " + err):
                ev = (out + " " + err).strip().replace("\r", " ").replace("\n", " ")
                print("[UNCERTAIN-EVIDENCE] 退出码未知 + 输出含错误记录形态 -> 留痕待核, 不判失败: "
                      + str(cmd)[:60] + " || " + ev[:160])
            print("[EXIT-UNKNOWN-SKIP] 退出码未知 -> 不判失败(不猜): " + str(cmd)[:80])
            return None
        if exit_code != 0:
            # [P0-20260827] CLI 输出截断警告豁免：命令输出超长被 Codex CLI 截断（Warning: truncated output / original token count）时
            # exit 可能非 0，但属输出展示问题而非命令失败（8-25 豁免仅覆盖 resp 文本检测，此处覆盖 exit 判定链路）
            if 'warning: truncated output' in combined or 'original token count' in combined:
                print('[TRUNC-SKIP] CLI 输出截断警告豁免（非命令失败）: ' + str(cmd)[:80])
                self._exempt_reason = "truncation_notice"   # [ACC-OPS-033]
                return None
            # [P0-20260825] 探测类命令豁免：端口/连通性/状态码探测失败是预期结果，不记 strike
            if _is_probe_command(cmd):
                print("[PROBE-SKIP] 探测类命令失败豁免（非 AI 错误）: " + str(cmd)[:80])
                self._exempt_reason = "probe_command"   # [ACC-OPS-033]
                return None
            # [DGEN 2026-10-08 整改 ③-a] 设计退出码豁免（判据返回值，不是执行者失误）
            #   声明表见模块顶部 DESIGNED_EXIT_PATTERNS；豁免必须留痕（非静默）。
            _des = _is_designed_exit(cmd, exit_code)
            if _des:
                print("[DESIGNED-EXIT-SKIP] 判据返回值型退出码豁免（非执行者失误）pat=%s cmd=%s"
                      % (_des, str(cmd)[:80]))
                self._exempt_reason = "designed_exit"
                return None
            # [ACC-OPS-090 2026-10-08] 「命令未执行」豁免（平台策略拒绝 / 迭进自身阻断）——
            #   命令根本没跑，不是执行者失误。取证与边界见模块顶部 _not_executed_notice 头注。
            _neKind = _not_executed_notice(out + " " + err)
            if _neKind:
                print("[NOT-EXECUTED-SKIP] 命令未执行豁免（非执行者失误）kind=%s : %s"
                      % (_neKind, str(cmd)[:70]))
                self._exempt_reason = "not_executed:" + _neKind
                return None
            # [v1.3.1 S1-03 立 · S5 前置补丁 F2 改] 只读/审计通道豁免
            #   原实现：命中只读豁免即 return None ⇒ 退出码判定被短路在豁免之前，只读类命令的
            #   真失败（不是被拦，而是自己执行失败）从此不再计数（三错锁盲区）。
            #   实测证据：契约测试三例全红 ——「只读形态 + exit=1 ⇒ 仍判失败」的负例对照、
            #   「已知 exit=1 ⇒ 判失败」、「搜索族 rg exit=2 ⇒ 口径不变」，日志均显示先打
            #   READONLY-EXEMPT-SKIP 就返回了。
            #   新口径（用户裁决）：
            #     · 只读豁免 + exit=0 → 不计数（原设计；本分支只在 exit != 0 才进入）
            #     · 只读豁免 + exit≠0 → 记 tool_error_<工具>，不记 command_failure
            #   ⇒ 既保住豁免本意（不因只读探测失败推高 command_failure 三错锁），
            #     又消除「只读类真失败无人计数」的盲区。
            _ro = _is_readonly_exempt(cmd)
            if _ro:
                _tool = str(getattr(self, "_tool_name", "") or "Bash")
                print("[READONLY-EXEMPT-FAIL] 只读豁免 command_failure 但记 tool_error pat=%s "
                      "exit=%s cmd=%s" % (_ro, exit_code, str(cmd)[:80]))
                self._exempt_reason = "readonly_exempt_tool_error"
                return {"error": "tool_error_" + _tool, "severity": "medium",
                        "detail": "exit=" + str(exit_code) + " readonly_exempt=" + str(_ro)
                                  + " cmd=" + cmd[:40],
                        "matched": "readonly_exempt", "readonly_exempt": str(_ro)}
            for kw in FAIL_GIT + FAIL_CMD:
                if kw.lower() in combined:
                    etype = "git_push_failure" if kw in FAIL_GIT else "command_failure"
                    # [P0-20260826] 命令不存在/环境损坏类失败 → 归因 external（外因），不升级熔断
                    if kw.lower() in ("is not recognized", "command not found",
                                      "not recognized as a name", "access is denied",
                                      "permission denied", "cannot find", "not found"):
                        return {"error": etype, "severity": "low", "external": True,
                                "detail": "exit=" + str(exit_code) + " cmd=" + cmd[:40],
                                "matched": kw}
                    return {"error":etype,"severity":"high",
                            "detail":"exit=" + str(exit_code) + " cmd=" + cmd[:40],
                            "matched":kw}
            return {"error":"command_failure","severity":"medium",
                    "detail":"exit=" + str(exit_code) + " cmd=" + cmd[:40],"matched":""}
        if dur > 120000:
            return {"error":"command_timeout","severity":"medium",
                    "detail":"timeout=" + str(dur) + "ms cmd=" + cmd[:40],"matched":"timeout"}
        return None
    
    def _check_success_deviation(self, ctx, baseline):
        """守三·期望行为偏离：成功基线强的可靠操作突发失败 → 标记 baseline_regression + 附期望行为"""
        op = ctx.get("op", "")
        if int(ctx.get("exit", 0) or 0) == 0 or op not in ("cmd", "git_push", "file_write"):
            return None
        entry = baseline.get(op)
        if not entry:
            tool = ctx.get("tool_name", ctx.get("tool", ""))
            entry = baseline.get(tool) if tool else None
        if not entry:
            return None
        count = int(entry.get("count", 0) or 0)
        source = str(entry.get("source", "") or "")
        # 基线强度门槛：pattern 任意 / success_log>=2 / evidence>=10
        strong = (source == "pattern") or (source == "success_log" and count >= 2) or (source == "evidence" and count >= 10)
        if not strong:
            return None
        return {
            "deviation": "baseline_regression",
            "expected_behavior": str(entry.get("expectation", "") or "")[:120],
            "baseline_source": source,
            "baseline_count": count,
        }

    def detect_and_record(self, ctx, baseline=None):
        """P3-11 守三检测：失败检测 + 成功基线偏离增强（期望行为喂给守三 strike 记录）"""
        op = ctx.get("op","")
        result = None
        self._exempt_reason = ""   # [ACC-OPS-033] 每轮重置豁免标记
        self._tool_name = str(ctx.get("tool_name") or ctx.get("tool") or "Bash")   # [F2]
        coordination_action = _coordination_action(self._tool_name)
        if coordination_action in COORDINATION_READONLY_ACTIONS:
            # Collaboration status/wait tools have no shell exit code or command
            # text. They are evidence readers, never members of a Bash error bucket.
            self._exempt_reason = "coordination_readonly"
            print("[COORDINATION-READONLY-SKIP] tool=%s action=%s"
                  % (self._tool_name, coordination_action))
            return None
        if coordination_action:
            exit_value = ctx.get("exit")
            exit_known = exit_value is not None and str(exit_value).strip() != ""
            error_text = str(ctx.get("err") or ctx.get("error") or "")
            try:
                failed = int(exit_value) != 0 if exit_known else False
            except Exception:
                failed = False
            if not exit_known:
                self._exempt_reason = "coordination_exit_unknown"
                return None
            if failed or error_text:
                result = {
                    "error": "tool_error_coordination",
                    "severity": "medium",
                    "detail": "tool=%s action=%s exit=%s"
                              % (self._tool_name, coordination_action, exit_value),
                    "tool_name": self._tool_name,
                }
            else:
                self._exempt_reason = "coordination_ok"
        # 如果有 force_error，直接触发一二不过三
        force_error = ctx.get("force_error", None)
        if result is None and force_error:
            result = {
                "error": force_error,
                "severity": ctx.get("force_severity", "high"),
                "detail": ctx.get("force_detail", "")
            }
        # 正常检测（修复：移到 return 之前）
        if result is None:
            if op == "file_write":
                result = self.check_file(ctx.get("path",""), ctx.get("data",b""))
            elif op in ("cmd","git_push"):
                result = self.check_cmd(ctx.get("cmd",""), ctx.get("exit",0),
                                       ctx.get("out",""), ctx.get("err",""), ctx.get("dur",0))
                if result and op == "git_push":
                    result["error"] = "git_push_failure"
        # P3-11 成功基线偏离增强（触发前附加期望行为，喂给守三）
        if result is not None and not force_error:
            try:
                if baseline is None:
                    baseline = build_success_baseline()
                _dev = self._check_success_deviation(ctx, baseline)
                if _dev:
                    result["deviation"] = _dev["deviation"]
                    result["expected_behavior"] = _dev["expected_behavior"]
                    result["baseline_source"] = _dev["baseline_source"]
                    result["baseline_count"] = _dev["baseline_count"]
            except Exception:
                pass
        if result:
            self._trigger(result)
            self._log.append({"t":datetime.datetime.now().isoformat(),"r":result})
        # 沉默失败检测：未匹配任何规则的调用也追踪
        # [ACC-OPS-033 2026-09-20] 但「被有意豁免」不算沉默失败：豁免分支已 return None，
        #   若不加这个排除，截断/探测类豁免会被计成 silent_*（把「判为非错误」记成「沉默失败」）。
        if result is None and op and not self._exempt_reason:
            self._silent_fallback(op, ctx)
        return result
    
    def _trigger(self, detection):
        tracker = self._get_tracker()
        if tracker is None:
            return
        try:
            _task_ctx = {"auto_detected": True, "severity": detection.get("severity", "")}
            # [P0-20260826] 外因标记传递：命令不存在/环境损坏类失败 → 一二不过三按外因处理，不升级
            if detection.get("external"):
                _task_ctx["external_cause"] = True
            if detection.get("expected_behavior"):
                _task_ctx["expected_behavior"] = detection.get("expected_behavior")
                _task_ctx["baseline_deviation"] = detection.get("deviation", "")
            r = tracker.record_self_error(
                error_type=detection["error"],
                detail=detection.get("detail",""),
                task_context=_task_ctx
            )
            a = r.get("action","")
            tag = ""
            if "breach" in a: tag = " (阻断机制bug!)"
            elif "block" in a: tag = " (阻断!)"
            elif "warning" in a: tag = " (警告)"
            elif "third" in a: tag = " (第3次)"
            elif "second" in a: tag = " (第2次)"
            elif "first" in a: tag = " (第1次)"
            print("[DETECT] " + detection["error"] + tag)
            
            # 一二不过三·立改: 首次错误自动修复 + 输出到攻七
            if "first" in a or "warning" in a:
                _fix = self.disarm(detection)
                if _fix.get("disarmed"):
                    try:
                        from evo.main import auto_sandwich_trigger
                        auto_sandwich_trigger(
                            "auto_fix_" + detection.get("error", "unknown"),
                            positive=["disarm:" + _fix.get("fix_action", "?")],
                            negative=[]
                        )
                        print("[DETECT] -> 攻七: " + str(_fix.get("detail", ""))[:60])
                    except Exception as _fe:
                        print("[DETECT] -> 攻七 error: " + str(_fe))
        except Exception as e:
            print("[DETECT] err: " + str(e))
    

    def disarm(self, detection: dict) -> dict:
        """一二不过三·立改: 首次错误自动修复"""
        import datetime as _dt
        error = detection.get("error", "")
        detail = detection.get("detail", "")
        path = detection.get("path", "")
        
        fix_result = {"disarmed": False, "fix_action": "", "detail": ""}
        
        # case 1: 编码写入错误 -> 重写为UTF-8 NoBOM
        if "encoding" in error and path and os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    raw = f.read()
                if raw[:3] == b"\xef\xbb\xbf":
                    raw = raw[3:]
                text = raw.decode("utf-8")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                fix_result["disarmed"] = True
                fix_result["fix_action"] = "rewrite_as_utf8_nobom"
                fix_result["detail"] = f"auto_fix: {os.path.basename(path)} rewritten as UTF-8 NoBOM"
                print(f"[DISARM] {fix_result['detail']}")
            except Exception as e:
                fix_result["detail"] = f"auto_fix failed: {e}"
                print(f"[DISARM] fix failed: {e}")
        
        # case 2: git推送失败 -> 检查git状态
        elif "git" in error:
            import subprocess
            try:
                result = subprocess.run(["git", "remote", "-v"], capture_output=True, text=True, timeout=10)
                if result.returncode == 0:
                    fix_result["disarmed"] = True
                    fix_result["fix_action"] = "git_remote_check"
                    fix_result["detail"] = "git remote OK, suggest retry push"
                    print("[DISARM] git状态正常，可重试推送")
            except Exception as e:
                fix_result["detail"] = f"git check failed: {e}"
        
        # case 3: 命令失败 -> 记录建议
        elif "command" in error:
            fix_result["disarmed"] = True
            fix_result["fix_action"] = "suggest_precheck"
            fix_result["detail"] = "suggest: dry-run before exec"
            print("[DISARM] 命令失败建议: dry-run预检")
        
        return fix_result

    def wrap_write(self, path, data):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return self.detect_and_record({"op":"file_write","path":path,"data":data}) is not None


    def _silent_fallback(self, op, ctx):
        """沉默失败：未匹配规则的错误操作追踪（三错阀兜底）"""
        import datetime as _dt
        key = "silent_" + op
        db = self._get_tracker()._load_strikes_db() if self._get_tracker() else {}
        now = _dt.datetime.now().isoformat()
        if key not in db:
            db[key] = {"count": 0, "first_seen": now, "last_seen": now, "last_detail": "", "severity": "low"}
        db[key]["count"] += 1
        db[key]["last_seen"] = now
        db[key]["last_detail"] = ctx.get("detail", op)[:60]
        try:
            import json, os
            p = self._get_tracker()._strikes_db_path() if self._get_tracker() else ""
            if p:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(db, f, ensure_ascii=False, indent=2)
        except:
            pass
        print(f"[SILENT] unmatched op={op} strikes={db[key]['count']}")
        tracker = self._get_tracker()
        if tracker and db[key]["count"] >= 3:
            try:
                tracker.record_self_error(
                    error_type="silent_" + op,
                    detail=f"沉默失败x{db[key]['count']}: {op} 未匹配任何规则",
                    task_context={"auto_detected": True, "severity": "medium"}
                )
            except:
                pass
_inst = None

def get(tracker=None):
    global _inst
    if _inst is None:
        _inst = ErrorDetector(tracker)
    return _inst
