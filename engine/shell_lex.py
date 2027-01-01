# 迭进DGEN shell_lex - 从工具命令中提取「真正的代码」与「真正被调用的命令」
"""shell_lex.py - 命令解析：区分「提及」与「调用」。

背景（2026-09-15，ACC-OPS-019）：
拦截规则原先把整条命令当纯文本做子串匹配（如 ``'Set-Content' in command``），
于是**仅仅提及**该命令也会命中 —— 注释、here-string 正文、文档文本、乃至
用 rg 搜索该命令名，全都算命中。拦截理由与被拦行为**不对应**（误报）。

本模块给出两个产物：
- ``code``        剥离注释与 here-string 正文后的代码文本（非代码区填空格，长度不变，便于定位）；
- ``invocations`` **真正处于调用位**的命令名（小写、去引号、去 .exe、去重保序）。

单点实现：contract.py 与 call_diegin.py 均调用本模块，**禁止各自复刻**（分叉即双份真相）。
"""

import re

__all__ = ["split_code_and_invocations", "code_only", "invocations_of", "comments_only"]

# 语句分隔符（这些字符在代码区出现即视为一段结束）
_SEPARATORS = set(";|&\n\r")
# 调用头里应忽略的记号：重定向、纯数字、纯符号
_SKIP_HEAD = re.compile(r"^[>0-9\-\+%\(\)\[\]\{\}=,\.@\^\*&]+$")
# `[类型]::成员(` 形式
_MEMBER = re.compile(r"::([A-Za-z_][A-Za-z0-9_]*)\s*\(")
# 变量赋值左值
_ASSIGN_LHS = re.compile(r"^\s*[$A-Za-z_][\w:\.\[\]]*\s*(?<![=!<>+\-*/])=(?!=)")
# 会「再套一层命令」的宿主：其 -Command / -c / /c 载荷要递归解析
_HOSTS = {"powershell", "powershell.exe", "pwsh", "pwsh.exe", "cmd", "cmd.exe",
          "bash", "sh", "wsl", "wsl.exe"}
_HOST_SWITCH = re.compile(
    r"(?i)(?:-command|-c|/c)\s+(?P<q>['\"])"
    r"(?P<body>.+?)(?P=q)", re.DOTALL)


def _here_string_end(cmd, quote, from_index):
    """定位 here-string 终结符。返回终结符 ``'@`` / ``"@`` 的起始索引，未找到返回 -1。

    here-string 形如 ``@'...'@`` / ``@"..."@``，终结符必须**独占行首**。
    注意：终结符本身也属于「非代码」，调用方必须一并置空 —— 否则 ``'@`` 的引号会被
    当成字符串起始，把其后全部真实代码吞进字符串（实测踩到过）。
    """
    n = len(cmd)
    i = from_index
    while i < n:
        j = cmd.find(quote + "@", i)
        if j < 0:
            return -1
        k = j - 1
        if k >= 0 and cmd[k] == "\r":
            k -= 1
        if k < 0 or cmd[k] == "\n":
            return j
        i = j + 2
    return -1


def _is_comment_start(cmd, i, out):
    """`#` 是否开启注释：处于词首（行首/空白/分隔符之后）才算，避免误伤 a#b 之类。"""
    if cmd[i] != "#":
        return False
    j = i - 1
    while j >= 0 and out[j] in " \t":
        j -= 1
    if j < 0:
        return True
    return out[j] in _SEPARATORS or out[j] == "("


def _split3(command, depth=0):
    """把命令拆成 (code, invocations)。

    code        —— 注释与 here-string 正文置空后的文本（长度与原文一致）；
    invocations —— 各语句段首个「调用位」命令名（小写、去 .exe、去重保序）；
    """
    if not isinstance(command, str) or not command:
        return "", [], ""
    cmd = command
    out = list(cmd)
    cmt = [" "] * len(cmd)   # [ACC-OPS-025] 注释面：**只**在注释位置填原文，其余置空（长度同原文）
    n = len(cmd)
    segments = []
    seg_start = 0
    state = "code"  # code | sq | dq | here
    here_quote = ""
    i = 0
    while i < n:
        ch = cmd[i]
        if state == "here":
            j = _here_string_end(cmd, here_quote, i)
            if j < 0:
                j = n
            for k in range(i, min(j, n)):
                if out[k] not in "\r\n":
                    out[k] = " "
            if j < n:
                out[j] = " "
                if j + 1 < n:
                    out[j + 1] = " "
                i = j + 2
            else:
                i = n
            state = "code"
            continue
        if state == "sq":
            if ch == "'":
                state = "code"
            i += 1
            continue
        if state == "dq":
            if ch == "`" and i + 1 < n:
                i += 2
                continue
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                state = "code"
            i += 1
            continue
        # ── 代码区 ──
        if ch == "`" and i + 1 < n:            # PowerShell 转义
            i += 2
            continue
        if _is_comment_start(cmd, i, out):      # 注释：吞到行尾（out 置空；cmt 保留正文）
            j = i
            while j < n and cmd[j] not in "\r\n":
                out[j] = " "
                cmt[j] = cmd[j]
                j += 1
            i = j
            continue
        if ch == "@" and i + 1 < n and cmd[i + 1] in "'\"":
            # here-string 起始要求「本行其后无内容」
            j = i + 2
            while j < n and cmd[j] in " \t\r":
                j += 1
            if j >= n or cmd[j] == "\n":
                here_quote = cmd[i + 1]
                state = "here"
                i += 2
                continue
        if ch in _SEPARATORS:
            segments.append(("".join(out[seg_start:i]), seg_start))
            seg_start = i + 1
            i += 1
            continue
        if ch == "'":
            state = "sq"
        elif ch == '"':
            state = "dq"
        i += 1
    segments.append(("".join(out[seg_start:n]), seg_start))

    invocations = []
    for seg, offset in segments:
        for name in _segment_heads(seg, depth):
            if name and name not in invocations:
                invocations.append(name)
    return "".join(out), invocations, "".join(cmt)


def _strip_assignment(seg):
    """丢掉 `$x = ` / `name = ` 这类赋值左值，让调用头浮出来。"""
    m = _ASSIGN_LHS.match(seg)
    if not m:
        return seg
    tail = seg[m.end():]
    # 纯赋值（右侧不是调用）时，tail 可能仍含调用，继续解析无妨
    return tail


def _segment_heads(seg, depth=0):
    """取一个语句段的调用头（可能多个：赋值右值 + 递归载荷）。"""
    heads = []
    s = _strip_assignment(seg).strip()
    if not s:
        return heads
    # 取调用算子 `&` / `.` 之后的第一个词
    while s[:1] in ("&", ".") and len(s) > 1 and (s[1].isspace() or s[1] in "'\""):
        s = s[1:].strip()
    if not s:
        return heads
    raw_token = re.split(r"[\s]+", s, 1)[0]
    # 管道/重定向残留（理论上已被切段，这里兜底）
    token = raw_token.strip().strip("'\"").rstrip(",;)")
    if not token or _SKIP_HEAD.match(token):
        # 形如 `2>&1` / `>` / `@` / 纯数字 → 跳过本词看下一个
        # 注意：必须按**原始词长**切片，且要求严格变短，否则会无限递归（实测踩到过 RecursionError）
        rest = s[len(raw_token):].strip()
        if rest and rest != s:
            return _segment_heads(rest, depth)
        return heads
    name = token
    member = _MEMBER.search(token)
    if member:
        name = member.group(1)
    name = name.split("=")[0]
    name = name.strip().strip("'\"").lower()
    if name.endswith(".exe"):
        name = name[:-4]
    if name and not _SKIP_HEAD.match(name):
        heads.append(name)
        # 宿主命令：递归解析其 -Command / -c 载荷
        if name in _HOSTS and depth < 2:
            for m in _HOST_SWITCH.finditer(s):
                body = m.group("body")
                if body:
                    for sub in _segment_heads(body, depth + 1):
                        if sub not in heads:
                            heads.append(sub)
            if name in _HOSTS:
                _, inv = split_code_and_invocations(s, depth + 1)
                for sub in inv:
                    if sub not in heads:
                        heads.append(sub)
    return heads


def split_code_and_invocations(command, depth=0):
    """兼容入口：只取 (code, invocations) 两面。单点实现在 _split3。"""
    _code, _inv, _ = _split3(command, depth)
    return _code, _inv


def comments_only(command):
    """只取**注释正文**（# 到行尾；here-string 正文与代码文本一律置空）。

    用途（ACC-OPS-025）：声明式标记（如 A-1 交付标记 A1_DELIVER_PRE）常写在注释里，
    而 code 面会剥掉注释 ⇒ 判定「标记是否存在」必须看注释面，否则「注释式标记」永远不满足。
    与 code 面同源（同一次词法走查），保证「剥注释」与「取注释」不会分叉。
    """
    _code, _inv, _cm = _split3(command, 0)
    return _cm


def code_only(command):
    """只取剥离注释 / here-string 正文后的代码文本。"""
    return split_code_and_invocations(command)[0]


def invocations_of(command):
    """只取真正处于调用位的命令名（小写、去重保序）。"""
    return split_code_and_invocations(command)[1]
