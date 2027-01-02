$script:utf8NoBOM = [System.Text.UTF8Encoding]::new($false)
# [2026-08-09] 中文传输加固：PS5.1 默认 $OutputEncoding=ASCII/控制台GBK 会破坏管道中文
# → 强制 UTF-8，保证 PS->Python stdin / Python stdout->PS 均无损（防 prompt 入库乱码、pre_reply JSON 解析失败）
try { $OutputEncoding = $script:utf8NoBOM } catch {}
try { [Console]::OutputEncoding = $script:utf8NoBOM } catch {}

# ============================================================
# [平台契约适配层 2026-09-12] Codex PreToolUse 钩子输出契约（真机实测 + codex.exe 内嵌 schema）
#   · stdout 必须是**单个 JSON 对象**才会被解析；裸文本 Write-Output 不会被注入模型上下文
#   · 进入模型上下文的通道 = hookSpecificOutput.additionalContext
#   · 阻断必须 permissionDecision="deny"（需非空 reason）或 exit 2（stderr 写理由）
#   · exit 1 只是"非阻断性错误" ⇒ 旧写的 exit 1 阻断**根本拦不住**（实测：交付写命令照样落盘）
#   ⇒ 迭进的"记忆注入"与"阻断门禁"过去在平台边界上是空管道，本层补上这条管道。
# ============================================================
$script:DgenMessages = New-Object System.Collections.ArrayList
function Add-DgenMessage {
    param([string]$Text)
    if ($null -ne $Text -and ([string]$Text).Trim() -ne "") { [void]$script:DgenMessages.Add([string]$Text) }
}
function Write-DgenHookResponse {
    param([string]$Decision = "allow", [string]$Reason = "")
    # [契约校正 2026-09-13] 真机实测（codex exec 探针）：PreToolUse 只接受下面这些字段，
    # 多写一个就整条被拒（引擎日志 hook: PreToolUse Failed，注入与阻断同时失效）：
    #   · suppressOutput  → "PreToolUse hook returned unsupported suppressOutput"
    #   · reason（顶层）  → "PreToolUse hook returned reason without decision"
    #   · decision:approve / permissionDecision:allow|ask → unsupported
    # 合法形态：{hookSpecificOutput:{hookEventName:"PreToolUse"[, permissionDecision:"deny",
    #            permissionDecisionReason:"..."][, additionalContext:"..."]}}
    $ctx = ([string]::Join("`n", $script:DgenMessages.ToArray()))
    $hso = [ordered]@{ hookEventName = "PreToolUse" }
    if ($Decision -eq "deny") {
        if (-not $Reason) { $Reason = "迭进阻断（未提供理由）" }
        $hso.permissionDecision = "deny"
        $hso.permissionDecisionReason = $Reason
    }
    # [运行边界] PreToolUse additionalContext 固定禁用。
    # 2026-09-13 实测该位置夹在 function_call 与 output 之间会触发上游 400；
    # 运行上下文只保留在本地审计/消息缓冲，不得写入 hookSpecificOutput。
    $obj = [ordered]@{ hookSpecificOutput = $hso }
    try {
        [Console]::Out.Write(($obj | ConvertTo-Json -Compress -Depth 6))
        [Console]::Out.Write("`n")
        [Console]::Out.Flush()
    } catch {}
}


function Write-AtomicFile {
    param([string]$Path,[string]$Content)
    # [C2] 原子写：tmp+Replace(真实备份) 防读半截；失败兜底 Delete+Move；任何情况清理 tmp 防残留
    $tmp = $Path + ".tmp_" + [System.Guid]::NewGuid().ToString("N")
    $bak = $Path + ".bak"
    [System.IO.File]::WriteAllText($tmp, $Content, $script:utf8NoBOM)
    $ok = $false
    try {
        if ([System.IO.File]::Exists($Path)) {
            [System.IO.File]::Replace($tmp, $Path, $bak)
            if ([System.IO.File]::Exists($bak)) { [System.IO.File]::Delete($bak) }
        } else {
            [System.IO.File]::Move($tmp, $Path)
        }
        $ok = $true
    } catch {
        # 兜底：非原子但保证不失败不残留
        if ([System.IO.File]::Exists($Path)) { [System.IO.File]::Delete($Path) }
        [System.IO.File]::Move($tmp, $Path)
        $ok = $true
    }
    if ([System.IO.File]::Exists($tmp)) { [System.IO.File]::Delete($tmp) }
}

function Read-ThrottledCounter {
    param([string]$Path)
    $value = 0
    try {
        if (-not (Test-Path -LiteralPath $Path)) { return 0 }
        $raw = [System.IO.File]::ReadAllText($Path, $script:utf8NoBOM).Trim()
        if (-not $raw) { return 0 }
        if (-not [int]::TryParse($raw, [ref]$value)) { return 0 }
        return [Math]::Max(0, $value)
    } catch {
        return 0
    }
}

function Add-NoBOMLog {
    param([string]$Path,[string]$Message)
    $ts=Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"
    $d=Split-Path $Path -Parent
    if($d -and -not(Test-Path $d)){New-Item $d -Force|Out-Null}
    $mtx = New-Object System.Threading.Mutex($false, "Global\DieginLogMutex")
    $mtx.WaitOne(5000) | Out-Null
    try {
        # [PERF] append 追加写，不再整文件读改写
        # [PERF] 超 8MB 自动归档为 .1，防止单文件无限膨胀
        if(Test-Path $Path){
            $len=(Get-Item $Path).Length
            if($len -gt 8388608){
                $arc = $Path + ".1"
                if(Test-Path $arc){Remove-Item $arc -Force}
                Move-Item $Path $arc -Force
            }
        }
        # [v1.3.1 S3-07] 审计行前缀（trace 行 seq=- ，不分配全局 event_seq）。
        if ($Message -notmatch '\[round=') {
            $__rd = 0
            try {
                if (Get-Command Get-DgenRoundLazy -ErrorAction SilentlyContinue) { $__rd = Get-DgenRoundLazy } else {
                    $__smf = Join-Path (Split-Path (Split-Path $Path -Parent) -Parent) "state\self_mirror.json"
                    if (Test-Path $__smf) { $__rd = [int](([System.IO.File]::ReadAllText($__smf, $script:utf8NoBOM) | ConvertFrom-Json).round) }
                }
            } catch {}
            $Message = "[round=$__rd seq=-] " + $Message
        }
        [System.IO.File]::AppendAllText($Path,"$ts $Message`r`n",$script:utf8NoBOM)
    } finally {
        $mtx.ReleaseMutex()
    }
}

function Write-PhaseState {
    param([string]$Phase,[string]$Status,[hashtable]$Data=@{})
    $d=Split-Path $g_sf -Parent
    if(-not(Test-Path $d)){New-Item $d -Force|Out-Null}
    $s=$null
    if(Test-Path $g_sf){try{$r=[System.IO.File]::ReadAllText($g_sf,$script:utf8NoBOM);$s=$r|ConvertFrom-Json}catch{}}
    if(-not$s){$s=[PSCustomObject]@{session_id="";phases=[PSCustomObject]@{};last_update=""}}
    if(-not$s.phases){$s|Add-Member NoteProperty "phases" ([PSCustomObject]@{}) -Force}
    $o=[PSCustomObject]@{ts=(Get-Date -Format "o");status=$Status}
    $Data.Keys|ForEach-Object{$o|Add-Member NoteProperty $_ $Data[$_] -Force}
    $s.phases|Add-Member NoteProperty $Phase $o -Force
    $s.last_update=(Get-Date -Format "o")
    Write-AtomicFile -Path $g_sf -Content ($s|ConvertTo-Json -Depth 5)
}



function Write-DGENContextAndExit {
    param([int]$ExitCode=1, [string]$DenyReason="")
    $ctxTool = Join-Path $script:g_pr "var\state\diegin_pre_tool_context.json"
    $dc="unknown"; $dm=0; $tn="unknown"
    if (Test-Path $script:gateFile) {
        try { $g = Get-Content $script:gateFile -Raw -Encoding UTF8 | ConvertFrom-Json; $dc = $g.decision; $dm = $g.matched_count } catch { }
    }
    try { $tn = $script:toolName } catch { }
    $toolCtxStr = '{"ts":"' + (Get-Date -Format "o") + '","decision":"' + $dc + '","matched_count":' + $dm + ',"tool_name":"' + $tn + '"}'
    try { [System.IO.File]::WriteAllText($ctxTool, $toolCtxStr, $script:utf8NoBOM) } catch { }
    # [平台契约] ExitCode 1 / 带 DenyReason ⇒ 真阻断（JSON permissionDecision=deny；exit 0 即可）
    if ($DenyReason -or $ExitCode -eq 1) {
        $r = $DenyReason
        if (-not $r) { $r = "迭进阻断（未提供理由）" }
        Write-DgenHookResponse -Decision "deny" -Reason $r
        try { [Console]::Error.Write($r + "`n") } catch {}
        exit 0
    }
    Write-DgenHookResponse -Decision "allow"
    exit $ExitCode
}

# [ACC-OPS-056 2026-09-25] 规则数**共享快照**：修「RULES: ?」遥测盲区。
#   病根：$activeRules 只在**慢路径**的一次 health 调用里填值（pre_tool:698 / post_tool:565），
#   而快路径（FASTPATH reuse）只回放 matched_count ⇒ dgen_status.txt 长期写「RULES: ?」
#   —— 状态文件是 AI 判断「当前有几条规则在管」的唯一入口，写 ? 等于该遥测不存在。
#   修法：谁学到真值谁写快照；读不到时**先读快照**，仍无才退回 health 调用（最贵，放最后）。
#   注意：快照只是**遥测缓存**，不参与任何裁决（裁决真源仍是规则库）。
function Write-RulesSnapshot {
    param([string]$Rules,[string]$Source)
    try {
        if ([string]::IsNullOrEmpty($Rules) -or $Rules -eq "?") { return }
        $sf = Join-Path $script:stateDir "dgen_rules_snapshot.json"
        $rec = @{active_rules=[string]$Rules; ts=(Get-Date -Format "o"); source=$Source} | ConvertTo-Json -Compress
        [System.IO.File]::WriteAllText($sf, $rec, $script:utf8NoBOM)
    } catch {}
}

function Read-RulesSnapshot {
    try {
        $sf = Join-Path $script:stateDir "dgen_rules_snapshot.json"
        if (-not (Test-Path $sf)) { return "" }
        $r = [System.IO.File]::ReadAllText($sf, $script:utf8NoBOM) | ConvertFrom-Json
        if ($r -and $r.active_rules) { return [string]$r.active_rules }
    } catch {}
    return ""
}
function Write-DGENStatusFile {
    param([string]$Status,[string]$Rules,[string]$Decision,[string]$Matched)
    try {
        $sf = Join-Path $script:g_pr "var\state\dgen_status.txt"
        $s = "=== DGEN STATUS ==="
        $s += "`nSTATUS: $Status"
        $s += "`nRULES: $Rules"
        $s += "`nDECISION: $Decision"
        $s += "`nMATCHED: $Matched"
        $s += "`nTS: " + (Get-Date -Format "o")
        $s += "`n=================="
        Write-AtomicFile -Path $sf -Content $s
    } catch {}
}

$g_scriptDir = if ($PSCommandPath) { Split-Path $PSCommandPath -Parent } else { $null }
$g_pluginRoot = if ($g_scriptDir) { Split-Path $g_scriptDir -Parent } else { $null }
$g_fallback_root = if ($g_pluginRoot) { $g_pluginRoot } else { $env:CODEX_HOME + "\diegin" }
$g_psPath = $PSCommandPath
if ([string]::IsNullOrEmpty($g_psPath)) { $g_psPath = Join-Path $g_fallback_root "hooks\diegin_pre_tool.ps1" }
$g_pr = Split-Path -Parent (Split-Path -Parent $g_psPath)
if ([string]::IsNullOrEmpty($g_pr)) { $g_pr = $g_fallback_root }
$g_sf=Join-Path $g_pr "var\state\phase_state.json"

$auditLog = Join-Path $g_pr "var\logs\diegin_audit.log"
$time = Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"
$pythonExe = $env:DGEN_PYTHON; if (-not $pythonExe) { $pythonExe = Join-Path $g_pr "bin\.venv\Scripts\python.exe"; if (-not (Test-Path $pythonExe)) { $pythonExe = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" } }
$enginePy = Join-Path $g_pr "engine\call_diegin.py"
$stateDir = Join-Path $g_pr "var\state"
$gateFile = Join-Path $g_pr "var/state/dgen_last_reply.json"
$markerFile = Join-Path $g_pr "var\state\dgen_marker_pending.json"

# ============================================================
# [v1.3.1 S1-02/S1-05] 只读/审计通道豁免 + 结构化事件
#   病根（2026-10-15 全量状态提取实测）：本钩子把只读审计命令（sqlite3 mode=ro、
#   Get-Content 读日志、rg 扫描）的退出码也当失败计数 ⇒ command_failure 累积 ⇒
#   三错锁把审计通道自己锁死（提取期间三次锁死，只能由人从系统外解开）。
#   现做法：读 var/state/readonly_exempt.json（单一真源）判定豁免；命中者：
#     ① override 硬阻断（二级/三级）放行 ② post_tool / 引擎侧不计 strike。
#   截断线：DGEN 规则门（rule 库对破坏性操作的拦截）一行未动；豁免不静默（留痕+事件）。
# ============================================================
$script:DGEN_READONLY_FALLBACK = @(
    'sqlite3(?:\.exe)?[^\r\n]{0,400}mode=ro'
        ('(?:^|[\s;&|()=])(?:cat|type|dir|ls)(?:\.exe)?' +
         '(?:\s|$)')
        ('(?:^|[\s;&|()=])(?:grep|rg|findstr|where)(?:\.exe)?' +
         '(?:\s|$)')
    '(?:^|[\s;&|()=])Get-(?:Item|ChildItem|Content|FileHash)(?:\s|$)'
)
$script:DGEN_READONLY_DENY = @(
    '(?:^|[\s;&|()=])(?:Set|Add|Clear|Remove|Move|Copy|Rename)-[A-Za-z]'
    'WriteAll(?:Text|Bytes|Lines)'
    '(?:^|[^>|])(?:>>|>)(?!&)'
)
function Test-DieginReadonlyExempt {
    param([string]$Cmd)
    if (-not $Cmd) { return "" }
    $any = @(); $none = @()
    try {
        $rxPath = Join-Path $script:stateDir "readonly_exempt.json"
        if (Test-Path $rxPath) {
            $rx = [System.IO.File]::ReadAllText($rxPath, $script:utf8NoBOM) | ConvertFrom-Json
            if ($rx) {
                if ($rx.match_any)  { $any  = @($rx.match_any) }
                if ($rx.match_none) { $none = @($rx.match_none) }
            }
        }
    } catch {}
    if ($any.Count -eq 0) { $any = $script:DGEN_READONLY_FALLBACK; $none = $script:DGEN_READONLY_DENY }
    $hit = ""
    foreach ($p in $any) { try { if ($Cmd -match $p) { $hit = [string]$p; break } } catch {} }
    if (-not $hit) { return "" }
    foreach ($p in $none) { try { if ($Cmd -match $p) { return "" } } catch {} }
    return $hit
}

# 协作工具在 Codex 载荷中会呈现为 collaborationlist_agents 这类紧凑名称。
# sync.ps1 部署到运行版后，PreTool 与 PostTool 共用同一归类口径。
$script:DGEN_COORDINATION_READONLY_ACTIONS = @("list_agents", "wait_agent")
function Get-DieginCoordinationAction {
    param([string]$ToolName)
    $normalized = ([string]$ToolName).Trim().ToLowerInvariant()
    if (-not $normalized) { return "" }
    $normalized = $normalized -replace '[^a-z0-9_]+', '_'
    $marker = "collaboration"
    $idx = $normalized.LastIndexOf($marker)
    if ($idx -lt 0) { return "" }
    $action = $normalized.Substring($idx + $marker.Length).Trim('_')
    if (-not $action) { return "collaboration" }
    return $action
}
function Test-DieginCoordinationReadonly {
    param([string]$ToolName)
    $action = Get-DieginCoordinationAction $ToolName
    return ($action -and ($script:DGEN_COORDINATION_READONLY_ACTIONS -contains $action))
}
function Test-DieginExternalAuditMode {
    param([string]$SessionId)
    if (-not $SessionId) { return $false }
    try {
        $p = Join-Path $script:stateDir "external_audit_mode.json"
        if (-not (Test-Path $p)) { return $false }
        $doc = [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json
        if (-not $doc.active) { return $false }
        if ([string]$doc.session_id -ne [string]$SessionId) { return $false }
        $expires = [datetime]::Parse([string]$doc.expires_at)
        if ($expires -le (Get-Date)) { return $false }
        $gate = Join-Path $g_pr "engine\diegin_gate.py"
        if (-not (Test-Path -LiteralPath $gate)) { return $false }
        $statusRaw = [string](& $pythonExe $gate audit-status --session-id $SessionId 2>&1)
        if ([string]::IsNullOrWhiteSpace($statusRaw)) { return $false }
        $status = $statusRaw | ConvertFrom-Json
        return [bool]$status.active -and [bool]$status.target_match
    } catch {
        return $false
    }
}
function Test-DieginExternalAuditProbe {
    param([string]$ToolName, [string]$Cmd)
    if (Test-DieginCoordinationReadonly $ToolName) { return $true }
    if (-not $Cmd) { return $false }
    foreach ($p in $script:DGEN_READONLY_DENY) {
        try { if ($Cmd -match $p) { return $false } } catch {}
    }
    if (Test-DieginReadonlyExempt $Cmd) { return $true }
    $probePatterns = @(
        '(?i)(?:^|[\s;&|()"''=])(?:git(?:\.exe)?\s+(?:status|diff|show|log|rev-parse))(?:\s|$)',
        '(?i)(?:^|[\s;&|()"''=])(?:python|py)(?:\.exe)?\s+-m\s+pytest(?:\s|$)',
        '(?i)(?:^|[\s;&|()"''=])(?:pytest|py\.test)(?:\.exe)?(?:\s|$)',
        '(?i)diegin_gate\.py(?:\s|["''])+(?:fingerprint|g[1-6]|all|audit-begin|audit-end|audit-status)(?:\s|$)',
        '(?i)diegin_self_check\.py(?:\s|["'']|$)',
        '(?i)diegin_doc_truth\.ps1(?:\s|["'']|$)',
        '(?i)engine[\\/]+test_all\.py(?:\s|["'']|$)',
        '(?i)sync(?:\.ps1|_shalou\.ps1).*?\b(?:check|self-test)\b',
        '(?i)diegin_state_cleanup\.py(?![^\r\n]*--apply)(?:\s|["'']|$)',
        '(?i)dgen-hook-verify\.ps1(?:\s|["'']|$)',
        '(?i)better-harness\.mjs.*?\bevidence-bundle\b',
        '(?i)(?:^|[\s;&|()"''=])(?:Get|Resolve|Select)-[A-Za-z]+(?:\s|$)'
    )
    foreach ($p in $probePatterns) {
        try { if ($Cmd -match $p) { return $true } } catch {}
    }
    return $false
}

function Get-DgenRoundLazy {
    if ($null -ne $script:DGEN_ROUND_CACHE) { return $script:DGEN_ROUND_CACHE }
    $script:DGEN_ROUND_CACHE = 0
    try {
        $smf = Join-Path $script:stateDir "self_mirror.json"
        if (Test-Path $smf) {
            $smj = [System.IO.File]::ReadAllText($smf, $script:utf8NoBOM) | ConvertFrom-Json
            if ($smj -and $smj.round) { $script:DGEN_ROUND_CACHE = [int]$smj.round }
        }
    } catch {}
    return $script:DGEN_ROUND_CACHE
}
function Add-DgenEvent {
    param([string]$EventType, [string]$Source, [string]$Target, [string]$Severity = "info", [hashtable]$Extra = @{})
    try {
        $evDir = Join-Path $script:g_pr "var\logs"
        if (-not (Test-Path $evDir)) { New-Item -ItemType Directory -Path $evDir -Force | Out-Null }
        $evPath = Join-Path $evDir "dgen_events.jsonl"
        $rec = [ordered]@{
            round_id        = (Get-DgenRoundLazy)
            event_seq       = $null
            event_seq_state = "pending_S3"
            event_type      = $EventType
            source          = $Source
            target          = $Target
            user_visible    = $true
            severity        = $Severity
            ts              = (Get-Date -Format "o")
            detail          = $Extra
        }
        # [v1.3.1 S3-02/S3-04] 走引擎取号：event_seq 全局单调 + 幂等键 id=audit_{event_seq} + §4.4 全字段。
        $__ok = $false
        try {
            if ($pythonExe -and (Test-Path $pythonExe)) {
                $__cli = Join-Path $script:g_pr "engine\audit_cli.py"
                if (Test-Path $__cli) {
                    $__pay = @{ event_type = $EventType; source = $Source; target = $Target;
                                severity = $Severity; extra = @{ detail = $Extra } } |
                             ConvertTo-Json -Compress -Depth 8
                    $__b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($__pay))
                    $__out = & $pythonExe $__cli emit-b64 $__b64 2>$null
                    if ($__out -match '"ack"\s*:\s*true') { $__ok = $true }
                }
            }
        } catch {}
        if (-not $__ok) {
            # 回落：审计写失败不阻塞当前轮（命名空间约定）；event_seq 留待 backfill 补号。
            [System.IO.File]::AppendAllText($evPath, (($rec | ConvertTo-Json -Compress -Depth 6) + "`n"), $script:utf8NoBOM)
        }
    } catch {}
}

Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:PreToolUse] FIRED"
 

# ========== 一二不过三：读阻断文件（实时拦截·支持数组格式）==========
function Test-DieginOverride {
    $overridesPath = Join-Path $script:stateDir "dgen_overrides.json"
    $legacyPath = Join-Path $script:stateDir "dgen_override.json"
    $entries = @()
    $now = Get-Date
    $overrideTTL = [TimeSpan]::FromHours(72)   # TTL: 3天
    $cleaned = $false
    if (Test-Path $overridesPath) {
        try {
            $data = Get-Content $overridesPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($data -is [array]) {
                # [P0-20260806] 闭环: 对应错误类型在 strikes_db 中 fix_status=verified → 跳过该 override（修复已验证不再 72h 残留阻断）
                $strikes = $null
                try { $strikes = Get-Content (Join-Path $script:stateDir "strikes_db.json") -Raw -Encoding UTF8 | ConvertFrom-Json } catch {}
                $entries = @($data | Where-Object {
                    # [P0-20260806] verified 跳过前置：避免 blocked_at 无时区 ParseExact 异常导致跳过失效（TTL 自愈也因此失效）
                    try {
                        $errType = [string]$_.blocked_error_type
                        if ($errType -and $strikes -and $strikes.$errType -and $strikes.$errType.fix_status -eq "verified") {
                            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:OVERRIDE] SKIP verified type=$errType"
                            return $false
                        }
                    } catch {}
                    if ($_.blocked_at) {
                        try {
                            $blockedAt = [DateTime]::ParseExact($_.blocked_at, 'o', $null)
                            $age = $now - $blockedAt
                            if ($age -gt $overrideTTL) { $cleaned = $true; return $false }
                        } catch { return $true }
                    }
                    return $true
                })
                if ($entries.Count -eq 0 -and @($data).Count -gt 0) {
                    try {
                        [System.IO.File]::WriteAllText($overridesPath, "[]", $script:utf8NoBOM)
                        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:OVERRIDE] CLEANED all_verified"
                    } catch {}
                    # [ACC-OPS-045 2026-09-24] 闸门清空时把「熔断留痕」一起收口。
                    #   病根：dgen_circuit_breaker.json 只在升级时被写(open)，**从没人关**，
                    #   于是闸门早解除了，文件里还留着 circuit=open/escalated=true ⇒ 谁读它都会
                    #   以为"还锁着"（本仓纪律：不留假状态；与 ACC-OPS-040「不许长期声明仍在阻断」同族）。
                    #   本文件不是闸门(pre_tool 不读它)，故此处只做**状态对齐**，不改任何判定。
                    try {
                        $cbPath = Join-Path $script:stateDir "dgen_circuit_breaker.json"
                        if (Test-Path $cbPath) {
                            $cb = Get-Content $cbPath -Raw -Encoding UTF8 | ConvertFrom-Json
                            $circuitClosedNow = $false
                            if ($cb -and $cb.circuit -eq "open") {
                                $cb.circuit = "closed"
                                $cb | Add-Member -NotePropertyName closed_at -NotePropertyValue (Get-Date -Format "o") -Force
                                $cb | Add-Member -NotePropertyName closed_reason -NotePropertyValue "override 已清空(对应错误类型 fix_status=verified)" -Force
                                $cb | Add-Member -NotePropertyName enforced_by -NotePropertyValue "(none) 已收口" -Force
                                Write-AtomicFile -Path $cbPath -Content ($cb | ConvertTo-Json -Depth 6)
                                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:OVERRIDE] CIRCUIT-CLOSED type=$($cb.error_type)"
                            }
                            $circuitClosedNow = [bool]($cb -and (
                                [string]$cb.circuit -eq "closed" -or [string]$cb.closed_at
                            ))
                            # 自动收口也必须复位配套声明，避免 breaker=closed 而 mode 仍显示 audit。
                            # 同时覆盖已有残留：只要看到的断路器已关闭，下一轮就把模式拉回 enforce。
                            if ($circuitClosedNow) {
                                $modePath = Join-Path $script:stateDir "dgen_enforcement_mode.json"
                                if (Test-Path $modePath) {
                                    $modeState = Get-Content $modePath -Raw -Encoding UTF8 | ConvertFrom-Json
                                    if ($modeState -and [string]$modeState.mode -ne "enforce") {
                                        $modeState | Add-Member -NotePropertyName previous_mode -NotePropertyValue ([string]$modeState.mode) -Force
                                        $modeState | Add-Member -NotePropertyName mode -NotePropertyValue "enforce" -Force
                                        $modeState | Add-Member -NotePropertyName reason -NotePropertyValue "熔断已关闭，模式声明同步复位为 enforce" -Force
                                        $modeState | Add-Member -NotePropertyName reset_at -NotePropertyValue (Get-Date -Format "o") -Force
                                        $modeState | Add-Member -NotePropertyName reset_by -NotePropertyValue "circuit_auto_close" -Force
                                        Write-AtomicFile -Path $modePath -Content ($modeState | ConvertTo-Json -Depth 6)
                                        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:OVERRIDE] MODE-RESET previous=$($modeState.previous_mode) current=enforce"
                                    }
                                }
                            }
                        }
                    } catch {}
                }
            } elseif ($data -is [pscustomobject]) { $entries = @($data) }
        } catch {}
    }
    # 自愈：全部过期则自动清空归档
    if ($cleaned) {
        try {
            $emptyJson = "[]"
            [System.IO.File]::WriteAllText($overridesPath, $emptyJson, $script:utf8NoBOM)
        } catch {}
    }
    if ($entries.Count -eq 0 -and (Test-Path $legacyPath)) {
        try {
            $data = Get-Content $legacyPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($data -and $data.blocked_error_type) {
                if ($data.blocked_at) {
                    try {
                        $blockedAt = [DateTime]::ParseExact($data.blocked_at, 'o', $null)
                        $age = $now - $blockedAt
                        if ($age -gt $overrideTTL) {
                            $nullJson = @{blocked_error_type="";strike_count=0;blocked_at=$null;last_detail="";decision="allow"} | ConvertTo-Json
                            [System.IO.File]::WriteAllText($legacyPath, $nullJson, $script:utf8NoBOM)
                            return @()
                        }
                    } catch {}
                }
# [ACC-OPS-028 2026-09-19] 旧格式 dgen_override.json 缺 verified 跳过分支 => 错误修好后仍被 72h 残留阻断（实测：hooks_ps1_bom 修复后仍 deny）。
                $verType = [string]$data.blocked_error_type
                if ($verType) {
                    try {
                        $sdb = Get-Content (Join-Path $script:stateDir "strikes_db.json") -Raw -Encoding UTF8 | ConvertFrom-Json
                        if ($sdb.$verType -and $sdb.$verType.fix_status -eq "verified") {
                            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:OVERRIDE] SKIP verified type=$verType (legacy)"
                            $nullLegacy = @{blocked_error_type="";strike_count=0;blocked_at=$null;last_detail="";decision="allow"} | ConvertTo-Json
                            [System.IO.File]::WriteAllText($legacyPath, $nullLegacy, $script:utf8NoBOM)
                            return @()
                        }
                    } catch {}
                }
                $entries = @($data)
            }
        } catch {}
    }
    return $entries
}

# 检查所有阻断条目：任何未过期的条目都触发阻断
$overrideEntries = Test-DieginOverride
$blockedType = ""
$strikeCount = 0
$reason = ""
$escalated = $false

foreach ($entry in $overrideEntries) {
    $bt = $entry.blocked_error_type
    if ($bt) {
        if (-not $blockedType) { $blockedType = $bt }
        $strikeCount = [Math]::Max($strikeCount, [int]($entry.strike_count))
        $reason = $entry.reason
        if ($entry.escalated) { $escalated = $true }
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:OVERRIDE] FOUND type=$bt strike=$($entry.strike_count) escalated=$($entry.escalated)"
    }
}

# [ACC-OPS-027 2026-09-19] 全通道冻结只保留给「已升级」(第3次) — 对齐第三章「三犯剑落下」。
#   第2次的硬阻断改为带命令上下文的定向判定（见下方 DGEN-BLOCK-OVERRIDE 段）。
#   病根：此处位于读 stdin 之前，无命令上下文，原判定等于「任何 2 次 strike 即全局冻结」，
#   连证明修复的自检/verify_fix 通道一并锁死 → 自我死锁（2026-09-19 实测：hooks_ps1_bom 2 次即锁死全部工具调用）。
# [ACC-OPS-038 2026-09-20] 三级（已升级）也必须留钥匙。
#   病根：全通道冻结放在**读 stdin 之前**，而修复通道豁免（下方 DGEN-BLOCK-OVERRIDE 段的 REPAIR-CHANNEL-PASS）
#   只作用于二级 ⇒ 一次升级即锁死全部工具调用，连 diegin_self_check / verify_fix / sync.ps1 都进不去，
#   只能由人从系统外解锁（2026-09-20 实测：command_failure 升至三级后 echo/Write-Output 均被拦）。
#   现做法：提前读一次 stdin（只读一次，缓存给第1步复用），三级同样放行修复通道四项。
$stdinRaw = ""
try { $stdinRaw = [System.IO.StreamReader]::new([System.Console]::OpenStandardInput()).ReadToEnd() } catch {}
$earlyCommand = ""
$earlyToolName = ""
$earlySessionId = ""
$earlyShell = ""
if ($stdinRaw) {
    try {
        $earlyInput = $stdinRaw | ConvertFrom-Json
        if ($earlyInput.tool_name) { $earlyToolName = [string]$earlyInput.tool_name }
        if ($earlyInput.session_id) { $earlySessionId = [string]$earlyInput.session_id }
        elseif ($earlyInput.thread_id) { $earlySessionId = [string]$earlyInput.thread_id }
        if ($earlyInput.tool_input -and $earlyInput.tool_input.shell) {
            $earlyShell = [string]$earlyInput.tool_input.shell
        }
        if ($earlyInput.tool_input -and $earlyInput.tool_input.command) { $earlyCommand = [string]$earlyInput.tool_input.command }
        elseif ($earlyInput.command) { $earlyCommand = [string]$earlyInput.command }
        elseif ($earlyInput.cmd) { $earlyCommand = [string]$earlyInput.cmd }
    } catch {}
}
if (
    [System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT -and
    $earlyShell -match '^(?i:bash|sh|zsh|fish|wsl)(?:\.exe)?$'
) {
    $shellDeny = "[DGEN 执行器拒绝] Windows 运行环境只允许 PowerShell；bash/sh/WSL 不可作为执行器候选。请显式使用 shell=powershell。"
    Add-NoBOMLog -Path $auditLog -Message ("$time [HOOK:EXECUTOR-DENY] requested_shell=" + $earlyShell + " tool=" + $earlyToolName)
    Write-DGENContextAndExit -ExitCode 1 -DenyReason $shellDeny
}
$readonlyHit = Test-DieginReadonlyExempt $earlyCommand
$externalAuditMode = Test-DieginExternalAuditMode $earlySessionId
$externalAuditProbe = $externalAuditMode -and (Test-DieginExternalAuditProbe $earlyToolName $earlyCommand)
# 协作状态查询没有 shell command，无法命中命令文本豁免；但它也只读，
# 不能让某个会话的 Bash/命令错误桶锁死整个团队的结果回收通道。
$coordinationReadonly = Test-DieginCoordinationReadonly $earlyToolName
if ($externalAuditMode -and -not $externalAuditProbe) {
    $auditDeny = "[外部只读审计] 仅允许目标未漂移的只读证据探针；当前命令不在白名单或含写入意图，已阻断。"
    Add-NoBOMLog -Path $auditLog -Message ("$time [AUDIT-READONLY] DENY tool=" + $earlyToolName + " cmd=" + $earlyCommand)
    Write-DGENContextAndExit -ExitCode 1 -DenyReason $auditDeny
}
if ($blockedType -and $escalated) {
    $repairHitL3 = ""
    if ($earlyCommand) {
        foreach ($rp in @('diegin_self_check', 'verify_fix', 'sync.ps1', 'dgen-hook-verify')) {
            if ($earlyCommand -like ('*' + $rp + '*')) { $repairHitL3 = $rp; break }
        }
    }
    if (-not $externalAuditMode -and ($readonlyHit -or $coordinationReadonly)) {
        Add-NoBOMLog -Path $auditLog -Message ("$time [HOOK:READONLY-EXEMPT] level=3 pass type=" + $blockedType + " pat=" + $(if ($readonlyHit) { $readonlyHit } else { "coordination:" + $earlyToolName }))
        Add-DgenEvent -EventType "audit_readonly" -Source "governor" -Target "codex.type=audit_log" -Severity "info" -Extra @{gate="pre_tool"; level=3; blocked_type=$blockedType; pattern=$readonlyHit}
        Add-DgenMessage ("[一二不过三] 三级阻断中(类型 " + $blockedType + ")，本次命中只读/审计豁免 -> 放行")
    } elseif ($repairHitL3) {

        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:OVERRIDE] REPAIR-CHANNEL-PASS level=3 type=$blockedType hit=$repairHitL3"
        Add-DgenMessage ("[一二不过三] 三级阻断中(类型 " + $blockedType + ")，本次为修复验证通道 -> 放行")
    } else {
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:OVERRIDE] BLOCK type=$blockedType strike=$strikeCount escalated=$escalated"
        Write-DGENStatusFile -Status "OVERRIDE_BLOCKED" -Rules "0" -Decision "block" -Matched "0"
        # [ACC-OPS-045 2026-09-24] 阻断理由必须**自带钥匙**。
        #   病根：修复通道其实一直是放行的（上面 REPAIR-CHANNEL-PASS），但那句提示只写进
        #   Add-DgenMessage —— 旧版 PreToolUse 的 additionalContext 曾被停用，
        #   于是它**送不到模型/人眼前**；PreToolUse additionalContext 固定禁用，
        #   因此 DenyReason 必须自带钥匙，避免输出通道退化。
        #   实测后果（本轮）：deny 文案只说「已被拦截」，被拦者据此判定"只能人工解锁"，
        #   而系统里本来就有的解锁路径谁也不知道 ⇒ 一次误升级 = 看起来像全锁死。
        #   现在把钥匙与解锁判据一起写进 DenyReason（这才是真正可见的那条通道）。
        # 注意：本串是 PS 双引号串，反引号是转义符 —— `v 会被吃成竖tab（实测把 verify_fix 印成
        # "erify_fix"）。命令名一律不加反引号，或写成双反引号。
        $repairHint = "[可自救] 修复通道仍放行: diegin_self_check / verify_fix / sync.ps1 / dgen-hook-verify; " +
                      "跑通修复后执行 verify_fix " + $blockedType + " true 把 fix_status 置为 verified, " +
                      "本钩子会据此自动放行该 override（无需人工改文件）"
        Add-DgenMessage ("[一二不过三] 阻断: 错误类型 '" + $blockedType + "' 已被系统拦截（已触发 " + $strikeCount + "次）")
        Add-DgenMessage ("  " + $reason)
        Add-DgenMessage ("  " + $repairHint)
        Write-Error ("DGEN_BLOCK|reason=" + $reason + "|rule=ai_override")
        Write-DGENContextAndExit -ExitCode 1 -DenyReason ("[一二不过三] 错误类型 '" + $blockedType + "' 已被系统拦截（已触发 " + $strikeCount + "次）: " + $reason + "  ｜ " + $repairHint)
    }
}

# ============================================================
# 第1步：读取 stdin，获取命令详情
# ============================================================
$toolName = "unknown"
$command = ""
$sessionId = ""
try {
    $stdin = $stdinRaw   # [ACC-OPS-038] 复用上方提前读取的原始 stdin（stdin 只能读一次）
    if (-not $stdin) { $stdin = [System.IO.StreamReader]::new([System.Console]::OpenStandardInput()).ReadToEnd() }
    if ($stdin) {
        $hookInput = $stdin | ConvertFrom-Json
        $toolName = $hookInput.tool_name
        $sessionId = $hookInput.session_id
        if (-not $sessionId) { $sessionId = $hookInput.turn_id }
        $toolInput = $hookInput.tool_input
        if ($toolInput) {
            if ($toolInput.command) { $command = $toolInput.command }
            elseif ($toolInput.tool_input -and $toolInput.tool_input.command) { $command = $toolInput.tool_input.command }
        }
    }
} catch {}

Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:PreToolUse] tool=$toolName cmd_len=$($command.Length)"

# ============================================================
# 第2步：DGEN 标志强制检查（自举 + 过期重置）
#   marker 生命周期:
#     无 marker → 自动创建"pending"
#     pending → 检查命令含 [DGEN STATUS: xxx] 才放行
#     allowed → 等待 PostToolUse 升级
#     verified → 检查是否过期（5分钟）→ 过期则重置 pending
# ============================================================
$markerStatus = ""
$markerMissing = $false  # 由标记检查设置，引擎据此裁决
$markerTs = $null
$markerHas = $false      # [B方案] 本次命令是否含 [DGEN] 标记（验证闭环输入）
if (Test-Path $markerFile) {
    try {
        $m = Get-Content $markerFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $markerStatus = $m.status
        if ($m.ts) { $markerTs = $m.ts }
    } catch {}
} else {
    # [B方案] 自举：无 marker 文件 → 创建 pending，启动标记状态机
    try {
        $newMarker = @{status="pending";turn_id="auto";ts=(Get-Date -Format "o")}
        [System.IO.File]::WriteAllText($markerFile, ($newMarker | ConvertTo-Json -Compress), $script:utf8NoBOM)
        $markerStatus = "pending"
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-MARKER] BOOTSTRAP created_pending"
    } catch {
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-MARKER] BOOTSTRAP_ERROR $($_.Exception.Message)"
    }
}

# verified 过期检查：超过5分钟重置为 pending
if ($markerStatus -eq "verified" -and $markerTs) {
    try {
        $age = [DateTime]::Now - [DateTime]::Parse($markerTs)
        if ($age.TotalSeconds -gt 300) {
            $markerState = @{status="pending";turn_id="expired";ts=(Get-Date -Format "o")}
            [System.IO.File]::WriteAllText($markerFile, ($markerState | ConvertTo-Json -Compress), $script:utf8NoBOM)
            $markerStatus = "pending"
            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-MARKER] EXPIRED verified_gt5min_reset_pending"
        } else {
            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-MARKER] VERIFIED_SKIP fresh_verified_no_check"
        }
    } catch {}
}

if ($markerStatus -eq "") {
    # 无 dgen_marker_pending.json → 非迭进线程，跳过标记检查
    $markerStatus = "skip"
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-MARKER] SKIP no_marker_file"
}

if ($markerStatus -eq "pending") {
    # [A方案] 审计模式：不因缺标记阻断，引擎裁决由后面的 Python pre_check 处理
    # [B方案] verify 闭环：检查命令是否含 [DGEN] 标记 → 记录验证结果（绝不阻断）
    try {
        $markerHas = ($command -match "\[DGEN\]")
        $verifyFile = Join-Path $stateDir "dgen_verify_result.json"
        $vRec = @{ts=(Get-Date -Format "o");tool=$toolName;has_marker=$markerHas;status="record_only";decision="allow"}
        [System.IO.File]::WriteAllText($verifyFile, ($vRec | ConvertTo-Json -Compress), $script:utf8NoBOM)
        if ($markerHas) {
            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-VERIFY] marker_found tool=$toolName record_only"
        } else {
            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-VERIFY] marker_missing tool=$toolName record_only_no_block"
        }
    } catch {
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-VERIFY] RECORD_ERROR $($_.Exception.Message)"
    }
    $newMarker = @{status="allowed";turn_id="auto";ts=(Get-Date -Format "o")}
    [System.IO.File]::WriteAllText($markerFile, ($newMarker | ConvertTo-Json -Compress), $script:utf8NoBOM)
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-MARKER] AUDIT_MODE skip_marker_check tool=$toolName"
}

# ============================================================
# 第3步：Soft Gate 状态检查
# ============================================================
function Check-StateFile($fp) {
    if (-not (Test-Path $fp)) { return $null }
    try { $raw=[System.IO.File]::ReadAllText($fp,$script:utf8NoBOM); $s=$raw|ConvertFrom-Json
        $age=[DateTime]::Now-[DateTime]::Parse($s.ts)
        if($age.TotalSeconds -gt 120) { return $null }
        # [v3.6.6] 自阻断修复：source=pre_tool 的记录是本次钩子自己写的引擎裁决，
        # 已通过 exit 1 生效；relay 仅对 pre_reply 的决策生效，避免 120 秒幽灵阻断
        if($s.source -eq "pre_tool") { return $null }
        if($s.decision -in @("block","iron_wall_block")) { return $s }
    } catch{}; return $null
}

if (-not (Test-Path $gateFile)) {
    $initState = @{ts=(Get-Date -Format "o");decision="allow";reason="pre_tool_auto_init";winning_rule="";matched_count=0}
    [System.IO.File]::WriteAllText($gateFile, ($initState | ConvertTo-Json -Compress), $script:utf8NoBOM)
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-GATE] AUTO_INIT"
}

$replyFile = Join-Path $stateDir "dgen_last_reply.json"
$replyState = Check-StateFile $replyFile
if ($replyState) {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-BLOCK-RELAY] $($replyState.reason)"
    Write-Error ("DGEN_BLOCK|reason=" + $replyState.reason + "|rule=pre_reply_relay")
    Write-DGENContextAndExit -ExitCode 1 -DenyReason ("[迭进·pre_reply 阻断转达] " + $replyState.reason)
}

# 一二不过三：检查数组+旧格式（重用函数）
$overrideEntries = Test-DieginOverride
$blockedType = ""
foreach ($entry in $overrideEntries) {
    $bt = $entry.blocked_error_type
    if ($bt) {
        if (-not $blockedType) { $blockedType = $bt }
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-BLOCK-OVERRIDE] type=$bt strike=$($entry.strike_count) escalated=$($entry.escalated)"
    }
}
# [ACC-OPS-027 2026-09-19] 修复通道豁免：阻断不得锁死「能证明修复」的路径。
#   豁免面 = 自检 / 改毕验 / 同步 / 钩子体检 四个既有工具，命令串精确命中才放行，其余照常阻断。
$repairHit = ""
if ($command) {
    foreach ($rp in @('diegin_self_check', 'verify_fix', 'sync.ps1', 'dgen-hook-verify')) {
        if ($command -like ('*' + $rp + '*')) { $repairHit = $rp; break }
    }
}
$readonlyHit2 = Test-DieginReadonlyExempt $command
$externalAuditMode = Test-DieginExternalAuditMode $(if ($sessionId) { $sessionId } else { $earlySessionId })
$externalAuditProbe = $externalAuditMode -and (Test-DieginExternalAuditProbe $toolName $command)
$coordinationReadonly2 = Test-DieginCoordinationReadonly $toolName
if ($externalAuditMode -and -not $externalAuditProbe) {
    $auditDeny = "[外部只读审计] 仅允许目标未漂移的只读证据探针；当前命令不在白名单或含写入意图，已阻断。"
    Add-NoBOMLog -Path $auditLog -Message ("$time [AUDIT-READONLY] DENY tool=" + $toolName + " cmd=" + $command)
    Write-DGENContextAndExit -ExitCode 1 -DenyReason $auditDeny
}
$engineBlockedType = if (-not $externalAuditMode -and ($readonlyHit2 -or $coordinationReadonly2)) { "" } else { $blockedType }
if ($blockedType -and -not $externalAuditMode -and ($readonlyHit2 -or $coordinationReadonly2)) {
    $exemptPattern = $readonlyHit2
    Add-NoBOMLog -Path $auditLog -Message ("$time [HOOK:READONLY-EXEMPT] level=2 pass type=" + $blockedType + " pat=" + $exemptPattern)
    Add-DgenEvent -EventType "audit_readonly" -Source "governor" -Target "codex.type=audit_log" -Severity "info" -Extra @{gate="pre_tool"; level=2; blocked_type=$blockedType; pattern=$exemptPattern}
    Add-DgenMessage ("[一二不过三] 阻断中(类型 " + $blockedType + ")，本次命中只读/审计豁免 -> 放行")
} elseif ($blockedType -and $repairHit) {

    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:OVERRIDE] REPAIR-CHANNEL-PASS type=$blockedType hit=$repairHit"
    Add-DgenMessage ("[一二不过三] 阻断中(类型 " + $blockedType + " · 已触发 " + $overrideEntries[0].strike_count + " 次)，本次为修复验证通道 -> 放行")
} elseif ($blockedType) {
    # [ACC-OPS-042 2026-09-22] 二级阻断原先只报「已阻断」，不报「怎么解」——
    #   修复通道（verify_fix 等四项）其实一直放行，但只有三级阻断的文案写了它，
    #   于是二级阻断对 AI 而言是"没有出口的墙"（实测 2026-09-22：11:11 起全部工具被拦，
    #   只能由人从系统外关闭钩子）。现补齐与三级同款的解锁指引。
    Write-DGENStatusFile -Status "OVERRIDE_BLOCKED" -Rules "0" -Decision "block" -Matched "0"
    Add-DgenMessage ("[一二不过三] 阻断: 错误类型 '" + $blockedType + "' 已被系统拦截（已触发 " + $overrideEntries[0].strike_count + " 次）")
    Add-DgenMessage ("  " + $overrideEntries[0].reason)
    Add-DgenMessage ("  （修复通道 diegin_self_check / verify_fix / sync.ps1 / dgen-hook-verify 仍放行）")
    Add-DgenMessage ("  解锁: python engine/call_diegin.py verify_fix " + $blockedType + " true <证据>")
    Write-Error ("DGEN_BLOCK|reason=" + $overrideEntries[0].reason + "|rule=ai_override")
    Write-DGENContextAndExit -ExitCode 1 -DenyReason ("[一二不过三·override] " + $overrideEntries[0].reason + "；解锁: python engine/call_diegin.py verify_fix " + $blockedType + " true <证据>（修复通道放行）")
}

# [A-1 攻七强制前置 2026-09-04] 人读交付文档(.md/.txt 写入 outputs/交付目录)的写命令必须带 A1_DELIVER_PRE 合规标记
# 平台级硬门：先于引擎与快速通道执行，避免 P3 恒常门(有待恢复任务)短路导致不拦截
$isA1Delivery = $false
if ($command) {
    try {
        $c = [string]$command
        $isMdTxt = ($c.Contains('.md') -or $c.Contains('.txt'))
        $isOuts = ($c.Contains('outputs') -or $c.Contains('deliver') -or $c.Contains([char]0x4EA4 + [char]0x4ED8))
        $isWrite = ($c.Contains('Set-Content') -or $c.Contains('WriteAllText') -or $c.Contains('io.open') -or $c.Contains('Out-File') -or $c.Contains('open(') -or $c.Contains('Add File') -or $c.Contains('Update File'))
        $isRead  = ($c.Contains('Get-Content') -or $c.Contains('read(') -or $c.Contains('ReadAllText'))
        if ($isMdTxt -and $isOuts -and $isWrite -and -not $isRead) { $isA1Delivery = $true }
    } catch { $isA1Delivery = $false }
}
if ($isA1Delivery -and -not $command.Contains('A1_DELIVER_PRE')) {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:A1-BLOCK] delivery-write without A1_DELIVER_PRE"
    $a1Reason = "攻七A-1强制前置: 交付人读文档(.md/.txt)写命令必须带 A1_DELIVER_PRE 标记并实际执行(人读UTF8 BOM+CRLF/写后校验EF BB BF/检查扩展名关联/实测打开一次)"
    Write-Error ("DGEN_BLOCK|reason=" + $a1Reason + " |rule=rule_gongqi_delivery_precheck")
    Write-DGENContextAndExit -ExitCode 1 -DenyReason $a1Reason
}

# [A-1H 交付环境自愈门 2026-09-12] 链接按「会话 cwd」解析 ⇒ 执行前自动校验并修复环境，不再事后告警
# 病根（实测三度复发）：会话 cwd 漂到上层，cwd 下没有 outputs ⇒ [名](outputs/x.md) 点不开（右栏空白）。
# 依据：凡「上次修过又复发」的故障，先查环境漂移，再查代码；把「靠人记住」换成「门自动做」。
# 免误伤：目标在 cwd 之内（链接本就可解析）或交付目录尚未创建时不阻断，只记录。
if ($isA1Delivery) {
    try {
        $wsRoot = (Get-Location).Path
        # [2026-09-13] 路径外置 + 插件自带：发布体不得内嵌个人绝对路径（checkpush audit SENSITIVE 阻断），
        # 同时让插件自包含、可移植。解析顺序（取第一个实际存在者）：
        #   ① $env:DGEN_DELIVER_HEAL_SCRIPT（显式指定，用于覆盖）
        #   ② $env:DGEN_DEV_ROOT / $env:DEV_ROOT + TOOL\确保交付件可打开.ps1（开发机共享工具）
        #   ③ <插件根>\bin\确保交付件可打开.ps1（随插件发布；便携、无个人路径依赖）
        # 三者皆无 → 保持空 → 下游记 SKIP heal_script_missing（仅记录，不阻断）。
        # 注：2026-09-13 实测，若此处解析为空而下游直接 Test-Path，会抛
        #     "Cannot bind argument to parameter 'LiteralPath' because it is null" ⇒ 下游已加空值短路。
        $healScript = $env:DGEN_DELIVER_HEAL_SCRIPT
        if (-not $healScript) {
            $devRoot = if ($env:DGEN_DEV_ROOT) { $env:DGEN_DEV_ROOT } else { $env:DEV_ROOT }
            if ($devRoot) {
                $cand = Join-Path $devRoot 'TOOL\确保交付件可打开.ps1'
                if (Test-Path -LiteralPath $cand) { $healScript = $cand }
            }
        }
        if (-not $healScript) {
            $cand = Join-Path $g_pr 'bin\确保交付件可打开.ps1'
            if (Test-Path -LiteralPath $cand) { $healScript = $cand }
        }
        $deliverAbs = ""
        # [A-1H-PATHPICK-2026-09-14 实测五度复发] 原实现取「命令里第一个绝对 .md/.txt」当交付件 ⇒
        #   只要命令开头用了 %TEMP% 下的临时 .md/.txt（本机 TEMP = S:\TEMP），自愈就会把会话
        #   outputs 联接改指到临时目录 ⇒ 之后所有 [名](outputs/x.md) 一律打不开。
        #   现只认「父目录名为 outputs 或 交付」的绝对 .md/.txt；找不到则 SKIP（不自愈、不误伤）。
        $mAll = [regex]::Matches([string]$command, '(?i)([A-Za-z]:[\\/][^\s"''<>|;)\],]*?\.(?:md|txt))')
        foreach ($mm in $mAll) {
            $candAbs = ($mm.Groups[1].Value -replace '/', '\')
            $candPar = Split-Path -Parent $candAbs
            if ($candPar -and ((Split-Path -Leaf $candPar) -match '(?i)^(outputs|交付)$')) { $deliverAbs = $candAbs; break }
        }
        if (-not $deliverAbs) {
            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:A1-HEAL] SKIP no_abs_path cwd=$wsRoot"
        } elseif (-not $healScript -or -not (Test-Path -LiteralPath $healScript)) {
            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:A1-HEAL] SKIP heal_script_missing"
        } else {
            $deliverDirAbs = Split-Path -Parent $deliverAbs
            if (-not (Test-Path -LiteralPath $deliverDirAbs)) {
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:A1-HEAL] SKIP dir_missing dir=$deliverDirAbs"
            } else {
                $underCwd = $deliverAbs.ToLower().StartsWith(($wsRoot.TrimEnd('\') + '\').ToLower())
                # [A-1H 加固 2026-09-14] 必须带 -ProbeFile = 本次要交付的那个文件。
                #   原调用不带探针 ⇒ 自愈脚本只能保守「只报告不改」(exit 2) ⇒ 联接一旦被改指到任何存在的目录，
                #   交付链永久卡死（实测四度复发）。带探针后升级为证据判定：探针穿不过现有联接即自动改指。
                $healOut = & powershell -NoProfile -ExecutionPolicy Bypass -File $healScript -DeliveryDir $deliverDirAbs -WorkspaceRoot $wsRoot -ProbeFile $deliverAbs 2>&1
                $healCode = $LASTEXITCODE
                $healTxt = (($healOut | Out-String) -replace '\r?\n', ' / ').Trim()
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:A1-HEAL] dir=$deliverDirAbs cwd=$wsRoot under_cwd=$underCwd exit=$healCode out=$healTxt"
                if ($healCode -ne 0 -and -not $underCwd) {
                    Add-DgenMessage ("🔗 [迭进] 交付环境自愈失败：链接按会话 cwd 解析，缺 outputs 即点不开")
                    Add-DgenMessage ("  " + $healTxt)
                    $healReason = "交付目录自愈失败(exit=$healCode): cwd=$wsRoot 下 outputs 解析不到本次交付目录 $deliverDirAbs；改用从 cwd 起的完整相对路径 2026-XX-XX/<task>/outputs/x.md，或人工处置联接后重发"
                    Write-Error ("DGEN_BLOCK|reason=" + $healReason + " |rule=rule_delivery_dir_heal")
                    Write-DGENContextAndExit -ExitCode 1 -DenyReason $healReason
                }
                # [A-1H 记忆 2026-09-14] 记下本次「交付目录 + 会话工作区根」⇒ 下次开工(SessionStart)
                #   主动核对并修联接，在用户点链接之前就恢复（治「上次修过又复发」）。
                try {
                    $linkStateFile = Join-Path $g_pr 'var\state\deliver_link.json'
                    $linkStateDir = Split-Path $linkStateFile -Parent
                    if (-not (Test-Path -LiteralPath $linkStateDir)) { New-Item -ItemType Directory -Path $linkStateDir -Force | Out-Null }
                    $linkStateObj = [ordered]@{ ts=(Get-Date -Format 'o'); delivery_dir=$deliverDirAbs; workspace_root=$wsRoot; heal_exit=$healCode }
                    Write-AtomicFile -Path $linkStateFile -Content ($linkStateObj | ConvertTo-Json -Compress)
                } catch { }
                if ($healTxt -match '已建立|已重建|断链') {
                    Add-DgenMessage ("🔗 [迭进] 交付环境自愈 | " + (($healTxt -split ' / ')[0]))
                }
            }
        }
    } catch {
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:A1-HEAL] ERROR $($_.Exception.Message)"
    }
}

# ============================================================
# 第4步：引擎检查 + 写状态文件供 AI 读取
# ============================================================
$finalDecision = "allow"
$finalMatched = 0
$finalRule = ""
$activeRules = "?"
$engineError = $false
# 会话内快速通道：同会话、同轮次且上次裁决为已验证 allow → 跳过重复引擎检查
# （阻断安全仍由前置 override/gate 检查保障；快速通道不产出攻七建议，控制转录增量）
$fastPathUsed = $false
$fastPathFile = Join-Path $stateDir "pre_tool_fastpath.json"
$fastPathRound = 0
try {
    if (Get-Command Get-DgenRoundLazy -ErrorAction SilentlyContinue) {
        $fastPathRound = [int](Get-DgenRoundLazy)
    }
} catch {}
if ($sessionId) {
    try {
        if (Test-Path $fastPathFile) {
            $fpv = Get-Content $fastPathFile -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($fpv -and $fpv.session_id -eq $sessionId -and $fpv.decision -eq "allow" -and $fpv.trust_state -eq "verified" -and [int]$fpv.round -eq $fastPathRound -and $fastPathRound -gt 0 -and -not $isA1Delivery) {
                $fastPathUsed = $true
                $finalDecision = "allow"
                $finalMatched = [int]$fpv.matched_count
                # 快路径回放 winning_rule/active_rules；缓存缺则读共享快照。
                try {
                    $finalRule = [string]$fpv.winning_rule
                    $activeRules = [string]$fpv.active_rules
                } catch {}
                if ([string]::IsNullOrEmpty($activeRules) -or $activeRules -eq "?") {
                    $activeRules = Read-RulesSnapshot
                }
                Add-NoBOMLog -Path $auditLog -Message ($time + " [HOOK:PreToolUse] FASTPATH reuse round=" + $fastPathRound + " matched=" + $finalMatched + " rule=" + $finalRule + " rules=" + $activeRules)
            }
        }
    } catch {}
}
try {
    if ($fastPathUsed) {
        $engineError = $false
    } elseif (Test-Path $pythonExe) {
        # [M1 契约通道 v1.0] Codex 适配器：Codex 事件 → 统一信封 → contract.py（三态响应）
        $contractPy = Join-Path $g_pr "engine\contract.py"
        $dgEnv = [ordered]@{
            contract="1.0"
            event="tool_pre"
            ts=(Get-Date -Format "o")
            tool=@{ name=$toolName; input=@{ command=$command } }
            context=@{ platform="codex"; hook="PreToolUse"; blocked_error_type=$engineBlockedType }
        }
        $envJson = $dgEnv | ConvertTo-Json -Compress -Depth 5
        $checkResult = $null
        for ($_attempt = 1; $_attempt -le 3; $_attempt++) {
            $rawOutput = $envJson | & $pythonExe $contractPy 2>&1
            try { $checkResult = $rawOutput | ConvertFrom-Json } catch { $checkResult = $null }
            if ($null -ne $checkResult -and -not [string]::IsNullOrEmpty($checkResult.decision)) { break }
            if ($_attempt -lt 3) {
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-RETRY] contract tool_pre attempt=$_attempt"
                Start-Sleep -Milliseconds 300
            }
        }
        if ($null -eq $checkResult -or [string]::IsNullOrEmpty($checkResult.decision)) {
            $engineError = $true
            # v3.8.3: fail-open 补异常详情日志，便于定位引擎预检失败根因
            $errDetail = ($rawOutput -join ' ')
            if ([string]::IsNullOrWhiteSpace($errDetail)) { $errDetail = '(no output)' }
            if ($errDetail.Length -gt 500) { $errDetail = $errDetail.Substring(0, 500) + '...(truncated)' }
            Add-NoBOMLog -Path $auditLog -Message ($time + ' [HOOK:DGEN-ENGINE-ERROR] 引擎异常，本次放行但状态未验证 | python=' + $pythonExe + ' | output=' + $errDetail)
        } else {
            $finalDecision = $checkResult.decision
            $finalMatched = $checkResult.matched_count
            $finalRule = $checkResult.winning_rule
            $trustedAllow = ($checkResult.trust_state -eq "verified" -and [string]::IsNullOrEmpty([string]$checkResult.error_code))
            if ($finalDecision -eq "allow" -and -not $trustedAllow) {
                $engineError = $true
                Add-NoBOMLog -Path $auditLog -Message ($time + ' [HOOK:DGEN-ENGINE-ERROR] 契约返回未验证 allow；本次放行但不进入快速通道')
            }
            # 只有已验证 allow 可在同会话同轮次内复用
            if ($sessionId -and $finalDecision -eq "allow" -and $trustedAllow -and $fastPathRound -gt 0) {
                try {
                    $fpw = @{session_id=$sessionId; round=$fastPathRound; trust_state="verified"; decision=$finalDecision; matched_count=$finalMatched; winning_rule=$finalRule; ts=(Get-Date -Format "o")}
                    [System.IO.File]::WriteAllText($fastPathFile, ($fpw | ConvertTo-Json -Compress), $script:utf8NoBOM)
                } catch {}
            }

            $s2=@{ts=(Get-Date -Format "o");decision=$finalDecision;reason=$checkResult.reason;winning_rule=$finalRule;matched_count=$finalMatched;source="pre_tool"}
            [System.IO.File]::WriteAllText($replyFile,($s2|ConvertTo-Json -Compress),$script:utf8NoBOM)

            if($finalDecision -eq "block"){
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-BLOCK] rule=$finalRule"
                $blockRule = $finalRule
                if ([string]::IsNullOrEmpty($blockRule)) { $blockRule = "unknown" }
        Add-DgenMessage ("⚠️ [迭进] 规则阻断 | 规则: " + $blockRule + " | 原因: " + $checkResult.reason)
        if ($checkResult.inject) { Add-DgenMessage ([string]$checkResult.inject) }
                Write-Error ("DGEN_BLOCK|reason=" + $checkResult.reason + "|rule=" + $blockRule)
                Write-DGENStatusFile -Status "BLOCKED" -Rules $activeRules -Decision $finalDecision -Matched $finalMatched
                Write-DGENContextAndExit -ExitCode 1 -DenyReason ("[迭进] 规则阻断 规则:" + $blockRule + " | 原因: " + $checkResult.reason)
            }
            
            # 读取活跃规则数
            try { $h = & $pythonExe $enginePy health 2>&1 | ConvertFrom-Json; $activeRules = $h.active_rules } catch {}
            # [ACC-OPS-056] 学到真值即写共享快照，并回填快路径缓存（供后续 reuse 回放）
            Write-RulesSnapshot -Rules $activeRules -Source "pre_tool"
            try {
                if ($sessionId -and $finalDecision -eq "allow" -and $trustedAllow -and $fastPathRound -gt 0 -and -not [string]::IsNullOrEmpty($activeRules) -and $activeRules -ne "?") {
                    $fpw2 = @{session_id=$sessionId; round=$fastPathRound; trust_state="verified"; decision=$finalDecision; matched_count=$finalMatched; winning_rule=$finalRule; active_rules=[string]$activeRules; ts=(Get-Date -Format "o")}
                    [System.IO.File]::WriteAllText($fastPathFile, ($fpw2 | ConvertTo-Json -Compress), $script:utf8NoBOM)
                }
            } catch {}
            
            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-ALLOW] decision=$finalDecision matched=$finalMatched"
            # v3.8 攻七强化 Q1: 建议注入（高置信度模式优先推荐采用）
            $sugText = ""
            $priorityText = ""
            $priorityPatternId = ""
            try {
                if ($checkResult.suggestions -and $checkResult.suggestions.Count -gt 0) {
                    $sugLines = @()
                    foreach ($s in $checkResult.suggestions) {
                        # [TOKEN 治理 2026-08-28] 建议注入瘦身：最多 2 条（防转录膨胀）
                        if ($sugLines.Count -ge 2) { break }
                        $sugName = if ($s.scenario) { $s.scenario } else { $s.id }
                        if ($sugName.Length -gt 40) { $sugName = $sugName.Substring(0, 40) + "…" }
                        $sugLine = "  - " + $sugName + " (置信度 " + $s.confidence + ")"
                        if ($s.decision) {
                            $dText = [string]$s.decision
                            if ($dText.Length -gt 60) { $dText = $dText.Substring(0, 60) + "…" }
                            $sugLine += " 做法: " + $dText
                        }
                        $sugLines += $sugLine
                        # 攻七·优先采用判定：以引擎 priority 字段为准（v3.9 单一事实源）
                        # 引擎 build_gongqi_suggestions 已剔除工具名级噪音 + conf>=4.5 + 实质决策逻辑
                        $sDec = ""
                        if ($s.decision) { $sDec = [string]$s.decision }
                        $sIsPriority = $false
                        if ($null -ne $s.priority) {
                            try { $sIsPriority = [bool]$s.priority } catch { $sIsPriority = $false }
                        } else {
                            # 旧引擎回退：高置信度 + 实质决策逻辑
                            $sConf = 0.0
                            try { $sConf = [double]$s.confidence } catch { $sConf = 0.0 }
                            if ($sConf -ge 4.5 -and $sDec.Length -ge 6) { $sIsPriority = $true }
                        }
                        if ($sIsPriority) {
                            $pText = $sDec
                            if ($pText.Length -gt 100) { $pText = $pText.Substring(0, 100) + "…" }
                            if (-not $priorityText) { $priorityText = $pText }
                            # 攻七反馈闭环 Q4: 记录推荐 pattern_id（post_tool 成功后自动采纳）
                            if (-not $priorityPatternId -and $s.id) {
                                $priorityPatternId = [string]$s.id
                            }
                        }
                    }
                    if ($sugLines.Count -gt 0) {
                        $sugText = "`n攻七·推荐:" + ($sugLines -join "`n")
                    }
                }
            } catch {}
            if ($finalMatched -gt 0) {
                Add-DgenMessage ("ℹ️ [迭进] 预检完成 | 匹配 " + $finalMatched + " 条规则 | 放行" + $sugText)
            } elseif ($sugText) {
                Add-DgenMessage ("ℹ️ [迭进] 预检放行" + $sugText)
            }
            # 守三·应急触发 AI 可见性（定稿第二章）：触发时显式提示立即深度复盘
            if ($checkResult.deep_review_required) {
                Add-DgenMessage ("⚠️ [迭进] 守三应急复盘触发：连续3轮内≥2次阻断，建议立即执行深度复盘")
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-EMERGENCY-REVIEW] triggered=true"
            }
            if ($priorityText) {
                Add-DgenMessage ("✅ [迭进] 攻七·推荐优先采用: " + $priorityText)
                # 攻七反馈闭环 Q4: 记录推荐 pattern_id（post_tool 工具成功时自动采纳）
                if ($priorityPatternId) {
                    try {
                        $prioRec = @{pattern_id=$priorityPatternId; ts=(Get-Date -Format "o")}
                        [System.IO.File]::WriteAllText((Join-Path $stateDir "dgen_priority_pattern.json"), ($prioRec | ConvertTo-Json -Compress), $script:utf8NoBOM)
                        Add-NoBOMLog -Path $auditLog -Message "$time [FEEDBACK-ADOPT] recommend pattern=$priorityPatternId"
                    } catch {
                        Add-NoBOMLog -Path $auditLog -Message "$time [FEEDBACK-ADOPT] write_error=$($_.Exception.Message)"
                    }
                }
            }
            # v3.9 无优先推荐时清理旧推荐文件：防止 post_tool 采纳过期的伪模式推荐
            if (-not $priorityPatternId) {
                try {
                    $prioFileTmp = Join-Path $stateDir "dgen_priority_pattern.json"
                    if (Test-Path $prioFileTmp) {
                        [System.IO.File]::Delete($prioFileTmp)
                        Add-NoBOMLog -Path $auditLog -Message "$time [FEEDBACK-ADOPT] clear_stale_priority"
                    }
                } catch { }
            }
        }
    } else {
        $engineError = $true
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-ERROR] $($_.Exception.Message)"
    $engineError = $true
}

# [A1] 去伪存真：引擎故障必须显式标注 ENGINE_ERROR，不得伪装 VERIFIED
# 放行（audit 精神·不阻断业务），但状态文件与上下文如实记录
if ($engineError) {
    $snapR = Read-RulesSnapshot
    if ([string]::IsNullOrEmpty($snapR)) { $snapR = "?" }
    Write-DGENStatusFile -Status "ENGINE_ERROR" -Rules $snapR -Decision "unknown" -Matched "0"
    $toolCtxStr = '{"ts":"' + (Get-Date -Format "o") + '","decision":"engine_error","matched_count":0,"tool_name":"' + $toolName + '","error":"engine_unavailable"}'
    try { [System.IO.File]::WriteAllText((Join-Path $stateDir "diegin_pre_tool_context.json"), $toolCtxStr, $script:utf8NoBOM) } catch {}
    Add-DgenMessage ("⚠️ [迭进] 引擎异常（预检未执行），本次放行但状态未验证")
    Write-DGENContextAndExit -ExitCode 0
}

# [行动时刻记忆 2026-09-12] 命中规则的 action 正文必须可见（原只暴露规则 id）
# 病根实测：91 条规则 8080 字符正文，单轮可见约 150 字符（1.86%）⇒ AI 看不到「该怎么做」，自然记不住。
# 2026-09-13 曾因旧版平台把 PreToolUse 上下文插在 call/output 之间而迁至 UserPromptSubmit；
# 2026-10-29 在当前 0.163 schema 复核后恢复 PreToolUse 即时投递，
# pre_reply 仍保留同一状态文件作为回合边界兜底。
# 去重：同一会话同一规则集只投递一次（规则集变化才再投递），避免每轮刷屏（该用则用，该省则省）。
$injectText = ""
$injectKey = ""
try {
    $injectCacheFile = Join-Path $stateDir "pre_tool_inject_cache.json"
    if ($checkResult -and $checkResult.decision) {
        # 引擎本轮跑了 → 以本轮为准刷新缓存（含「无命中」→ 清空，防快速通道复用陈旧记忆）
        if ($checkResult.inject) { $injectText = [string]$checkResult.inject } else { $injectText = "" }
        if ($checkResult.inject_key) { $injectKey = [string]$checkResult.inject_key } else { $injectKey = "" }
        try {
            $ic = @{session_id=$sessionId; inject=$injectText; inject_key=$injectKey; ts=(Get-Date -Format "o")}
            [System.IO.File]::WriteAllText($injectCacheFile, ($ic | ConvertTo-Json -Compress), $script:utf8NoBOM)
        } catch {}
        # [迁移配套 2026-09-13] 持久化「最近一次非空行动记忆」供 pre_reply（UserPromptSubmit）投递。
        # 独立于 injectCacheFile：后者在无命中时会被清空（原为防本钩子复用陈旧记忆），
        # 若沿用它投递，行动记忆会在多数轮次消失。此处只在有命中时写入，ts 不随快速通道刷新，
        # 由 pre_reply 侧 30 分钟陈旧门把关。
        if ($injectText) {
            try {
                $lm = @{session_id=$sessionId; inject=$injectText; inject_key=$injectKey; ts=(Get-Date -Format "o")}
                [System.IO.File]::WriteAllText((Join-Path $stateDir "action_memory_last.json"), ($lm | ConvertTo-Json -Compress), $script:utf8NoBOM)
            } catch {}
        }
    } elseif ($fastPathUsed -and (Test-Path $injectCacheFile)) {
        # 快速通道跳过引擎 → 复用缓存（否则 120 秒窗口内同一规则集会静默）
        $ic = Get-Content $injectCacheFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($ic -and $ic.session_id -eq $sessionId) {
            $injectText = [string]$ic.inject
            $injectKey = [string]$ic.inject_key
        }
    }
} catch {}
if ($injectText) {
    $injectSeenFile = Join-Path $stateDir "pre_tool_inject_seen.json"
    $seenKey = ""
    try {
        if (Test-Path $injectSeenFile) {
            $sj = Get-Content $injectSeenFile -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($sj -and $sj.session_id -eq $sessionId) { $seenKey = [string]$sj.key }
        }
    } catch {}
    if ($injectKey -and $injectKey -eq $seenKey) {
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:ACTION-MEMORY][pre_tool] store_skip key=$injectKey"
    } else {
        Add-DgenMessage ($injectText)
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:ACTION-MEMORY][pre_tool] store key=$injectKey len=$($injectText.Length)"
        try {
            $seenRec = @{session_id=$sessionId; key=$injectKey; ts=(Get-Date -Format "o")}
            [System.IO.File]::WriteAllText($injectSeenFile, ($seenRec | ConvertTo-Json -Compress), $script:utf8NoBOM)
        } catch {}
    }
}


# 写状态文件供 AI 读取
$st = $markerStatus
if ($st -eq "allowed") { $st = "ALLOWED" }
elseif ($st -eq "verified") { $st = "VERIFIED" }
elseif ($st -eq "pending") { $st = "PENDING" }
# [ACC-OPS-056] 状态文件兜底：慢/快路径都没学到真值（首次运行、快照缺失）时再读一次共享快照
if ([string]::IsNullOrEmpty($activeRules) -or $activeRules -eq "?") {
    $snapF = Read-RulesSnapshot
    if (-not [string]::IsNullOrEmpty($snapF)) { $activeRules = $snapF }
}
Write-DGENStatusFile -Status $st -Rules $activeRules -Decision $finalDecision -Matched $finalMatched
# ---- Shalou 语义记忆 ----
# [PERF-C 2026-08-20] pre_tool 裁决摘要降频：每 5 次工具调用写 1 条（原每次 1 条；审计日志已全量覆盖，Shalou 只需低频采样）
$shalouBridge = Join-Path $g_pr "engine\shalou_bridge.py"
if (Test-Path $shalouBridge) {
    $ptCounterFile = Join-Path $stateDir "pretool_shalou_counter.txt"
    $ptCount = Read-ThrottledCounter -Path $ptCounterFile
    $ptCount++
    Write-AtomicFile -Path $ptCounterFile -Content "$ptCount"
    if ($ptCount -ge 5) {
        Write-AtomicFile -Path $ptCounterFile -Content "0"
        & $pythonExe $shalouBridge record pre_tool "decision=$finalDecision matched=$finalMatched status=$st" codex 2>&1 | Out-Null
    }
}
Write-DGENContextAndExit -ExitCode 0

# 阶段状态写入: pre_tool
Write-PhaseState -Phase "pre_tool" -Status "completed" -Data @{ts=(Get-Date -Format "o")}
