$script:utf8NoBOM = [System.Text.UTF8Encoding]::new($false)
# [2026-08-09] 中文传输加固：PS5.1 默认 $OutputEncoding=ASCII/控制台GBK 会破坏管道中文
# → 强制 UTF-8，保证 PS->Python stdin / Python stdout->PS 均无损（防 prompt 入库乱码、pre_reply JSON 解析失败）
try { $OutputEncoding = $script:utf8NoBOM } catch {}
try { [Console]::OutputEncoding = $script:utf8NoBOM } catch {}

# [DGEN 2026-10-08 整改 ③-a] 「设计退出码」（designed_exit）声明表。
#   与 engine/evo/error_detector.py 的 DESIGNED_EXIT_PATTERNS **同口径** —— 两处必须同时改，
#   否则两边判据分叉（一边豁免、一边照记 strike）。
#   病根：判据 / 对账类入口用非零退出表达「有差异 / 有发现」，那是**判据的返回值**，
#   不是执行者的失误。旧口径把它当"工具失败"喂给攻七/预策（$toolOkFlag=false），
#   等于用「世界的事实」污染「我的行为模式库」。
#   防过度放宽：只认本表内的入口；豁免**不静默**（留 [DETECT] designed_exit + 计数遥测）。
$script:DGEN_DESIGNED_EXIT = @(
    @{ P = 'sync\.ps1';              S = @('check'); X = $null },
    @{ P = 'sync_shalou\.ps1';       S = @('check'); X = $null },
    @{ P = 'diegin_gate\.py';        S = @('g1','g2','g3','g4','g5','g6','all'); X = $null },
    @{ P = 'diegin_self_check\.py';  S = @(); X = $null },
    @{ P = '真源校验\.py';            S = @(); X = $null },
    @{ P = 'T_检查别名遮蔽\.ps1';      S = @(); X = $null },
    # [DGEN 2026-10-08 整改 4.2-①] 搜索族：`rg`/`grep`/`findstr` **无匹配**时退出码 = 1，
    #   那是搜索这一动作的判据返回值，不是执行者失误。
    #   实测病根（2026-10-08 10:50）：连续两条 rg 搜索未命中 ⇒ exit=1 ⇒ 记 command_failure ×2
    #   ⇒ 一二不过三全量阻断全部工具（含它自己宣称的修复通道）。
    #   防过度放宽：**只豁免 exit == 1**；exit ≥2（用法/正则错、文件不可读）照旧判失败。
    @{ P = '(?:^|[\s;&|()"''=])rg(?:\.exe)?(?:\s|$)'; S = @(); X = @(1) },
    @{ P = '(?:^|[\s;&|()"''=])(?:grep|egrep|fgrep)(?:\.exe)?(?:\s|$)'; S = @(); X = @(1) },
    @{ P = 'findstr(?:\.exe)?(?:\s|$)';                       S = @(); X = @(1) }
)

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

# Collaboration tool names arrive as `collaboration<action>` in this host.
# Keep the classification shared with PreToolUse; sync.ps1 deploys both files.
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
    param([string]$SessionId, [switch]$AnySession)
    if (-not $SessionId) { return $false }
    try {
        $p = Join-Path $script:stateDir "external_audit_mode.json"
        if (-not (Test-Path -LiteralPath $p)) {
            try { Add-NoBOMLog -Path $auditLog -Message "external_audit_mode_missing path=$p" } catch {}
            return $false
        }
        $doc = [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json
        if (-not $doc.active) {
            try { Add-NoBOMLog -Path $auditLog -Message "external_audit_mode_inactive" } catch {}
            return $false
        }
        if (-not $AnySession -and [string]$doc.session_id -ne [string]$SessionId) {
            try { Add-NoBOMLog -Path $auditLog -Message "external_audit_mode_session_mismatch expected=$SessionId actual=$($doc.session_id)" } catch {}
            return $false
        }
        $expires = [datetime]::Parse([string]$doc.expires_at)
        if ($expires -le (Get-Date)) {
            try { Add-NoBOMLog -Path $auditLog -Message "external_audit_mode_expired expires=$expires" } catch {}
            return $false
        }
        $gate = Join-Path $g_pr "engine\diegin_gate.py"
        if (-not (Test-Path -LiteralPath $gate)) { return $false }
        $statusSessionId = if ($AnySession) { [string]$doc.session_id } else { $SessionId }
        $statusRaw = [string](& $pythonExe $gate audit-status --session-id $statusSessionId 2>&1)
        $statusExit = $LASTEXITCODE
        try { Add-NoBOMLog -Path $auditLog -Message ("external_audit_status_probe python_exists=" + (Test-Path -LiteralPath $pythonExe) + " gate_exists=" + (Test-Path -LiteralPath $gate) + " exit=" + $statusExit + " len=" + $statusRaw.Length) } catch {}
        if ([string]::IsNullOrWhiteSpace($statusRaw)) {
            try { Add-NoBOMLog -Path $auditLog -Message "external_audit_status_empty python=$pythonExe gate=$gate" } catch {}
            return $false
        }
        $status = $statusRaw | ConvertFrom-Json
        try { Add-NoBOMLog -Path $auditLog -Message ("external_audit_status active=" + [bool]$status.active + " target_match=" + [bool]$status.target_match + " session_match=" + [bool]$status.session_match + " unexpired=" + [bool]$status.unexpired) } catch {}
        return [bool]$status.active -and [bool]$status.target_match
    } catch {
        try { Add-NoBOMLog -Path $auditLog -Message "external_audit_mode_error=$($_.Exception.Message)" } catch {}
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
function Get-DieginEvidenceErrorType {
    param([string]$ToolName)
    $action = Get-DieginCoordinationAction $ToolName
    if ($action) { return "tool_error_coordination" }
    $safe = ([string]$ToolName).Trim() -replace '[^A-Za-z0-9_.-]', '_'
    if (-not $safe) { $safe = "unknown" }
    return "tool_error_$safe"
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
function Test-DesignedExit {
    param([string]$Cmd, [int]$ExitCode = -999999)
    if (-not $Cmd) { return $false }
    $c = $Cmd.ToLower()
    foreach ($ent in $script:DGEN_DESIGNED_EXIT) {
        if ($c -match $ent.P) {
            $subs = @($ent.S)
            $subOk = $true
            if ($subs.Count -gt 0) {
                $subOk = $false
                foreach ($sub in $subs) { if ($c.Contains([string]$sub)) { $subOk = $true; break } }
            }
            if (-not $subOk) { continue }
            # X = 允许的退出码集合；$null / 空 ⇒ 任意非零（旧口径）
            if ($null -ne $ent.X) {
                $xs = @($ent.X)
                if ($xs.Count -gt 0) {
                    if ($ExitCode -eq -999999) { continue }   # 退出码未知 ⇒ 不豁免
                    if ($xs -notcontains $ExitCode) { continue }
                }
            }
            return $true
        }
    }
    return $false
}

function Write-AtomicFile {
    param([string]$Path,[string]$Content)
    # [C2] 原子写：tmp+Replace(真实备份) 防读半截；失败兜底 Delete+Move；任何情况清理 tmp 防残留
    # [ACC-OPS-120 2026-10-14] 开写前先清**陈旧**残留 tmp（防再生·实测：钩子进程被强杀会在
    #   `Path.tmp_<guid>` 留下半成品；`diegin_self_check` 的 no_tmp_residue 因此判红，连触 3 次
    #   「一二不过三」⇒ 升级为最高优先级阻断，连只读命令都进不来）。
    #   只清 **>5 分钟**的：并发写同一文件的活进程持 tmp 仅毫秒级，不会被误删。
    try {
        $tdir = Split-Path $Path -Parent
        if ($tdir) {
            Get-ChildItem -LiteralPath $tdir -Filter ((Split-Path $Path -Leaf) + ".tmp_*") -File -ErrorAction SilentlyContinue |
                Where-Object { ((Get-Date) - $_.LastWriteTime).TotalMinutes -gt 5 } |
                ForEach-Object { try { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction Stop } catch {} }
        }
    } catch {}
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

function ConvertTo-SafeCounter {
    param($Value)
    $number = 0
    try {
        $text = ([string]$Value).Trim()
        if (-not $text) { return 0 }
        if (-not [int]::TryParse($text, [ref]$number)) { return 0 }
        return [Math]::Max(0, $number)
    } catch {
        return 0
    }
}

function Add-NoBOMLog {
    param([string]$Path,[string]$Message)
    $ts=Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"
    $d=Split-Path $Path -Parent
    # [ACC-OPS-115 同批 2026-10-14] 必须显式 `-ItemType Directory`：
    #   旧写法 `New-Item $d -Force`（无 -ItemType）在目录不存在时会建出**同名文件**
    #   （实测：New-Item 'X\var\logs' -Force ⇒ is-file=True / is-dir=False）
    #   ⇒ 紧随其后的 AppendAllText 因「父级是文件」抛 DirectoryNotFoundException，
    #   被调用方的 catch 吞掉 ⇒ **日志静默全失效**（活体环境 var\logs 恒存在，故长期潜伏）。
    if($d -and -not(Test-Path $d)){New-Item -ItemType Directory -Force -Path $d | Out-Null}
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
function Get-TranscriptExitCode {
    param([string]$TranscriptPath,[string]$ToolUseId,[int]$MaxBytes=8388608,[int]$ChunkBytes=262144)
    # [ACC-OPS-031 2026-09-20] 工具退出码的唯一可靠来源 = 会话 transcript（实测结论）。
    #   真实 PostToolUse 载荷不含 exit_code / error / stderr，tool_response 也没有 harness 的
    #   `Process exited with code N` 头；该头由 harness 写在会话 jsonl 的 function_call_output.output
    #   开头（实测记录形如 `..."type":"function_call_output","id":"fco_...","call_id":"call_...","output":
    #   "...Process exited with code 0\n..."`），payload.tool_use_id 与 jsonl 的 call_id 是同一个 id。
    # [ACC-OPS-120 2026-10-14] 两处修正，都是**实测**所得：
    #   ① 取证口径：**按记录配对**（同一行内同时有 输出记录标记 + 该 call_id + 退出码），
    #      不再用「call_id 前后 4096 字节内找退出码」的**字节邻近**窗口 —— 邻近窗口会命中
    #      **别的调用**的退出码 ⇒ **错证**（判据 P3 实测：改前把邻居的 code 9 记成本调用的退出码）。
    #   ② 代价口径：旧实现每读一块就对**累积全文**跑一次正则 ⇒ 一旦取不到退出码就必然把 8MB
    #      额度跑满（实测单次 1.2–1.5 秒；而 `exit_unknown` 占全部探针的一半 ⇒ 每次工具调用都在交税）。
    #      现在：先用**裸 id 预筛**（IndexOf，线性、只查新读入的那一块）⇒ id 没出现就整块跳过；
    #      再用「输出记录」定论；**并额外用「调用记录」早退**：输出记录必然排在调用记录**之后**，
    #      故「调用记录已在累积窗口内、输出记录却不在」⇒ 输出**还没落盘** ⇒ 立刻返回，不必扫满额度。
    #   返回 [int] 退出码；取不到 / 不可读 ⇒ $null（调用方按「不可判」处理，**绝不猜**）。
    if (-not $TranscriptPath -or -not $ToolUseId) { return $null }
    if (-not [System.IO.File]::Exists($TranscriptPath)) { return $null }
    $fs = $null
    try {
        $fs = [System.IO.File]::Open($TranscriptPath,[System.IO.FileMode]::Open,[System.IO.FileAccess]::Read,[System.IO.FileShare]::ReadWrite)
        $pos = $fs.Length
        if ($pos -le 0) { return $null }
        $idEsc = [System.Text.RegularExpressions.Regex]::Escape($ToolUseId)
        $rxOut  = [System.Text.RegularExpressions.Regex]::new('(?m)^(?=[^\n]*"type"\s*:\s*"function_call_output")(?=[^\n]*"call_id"\s*:\s*"' + $idEsc + '")[^\n]*$')
        # [绿色便携版 UI 适配 2026-11-28] 统一执行工具的结果先以
        # item_completed(CommandExecution) 落盘；该记录直接携带 exit_code，
        # 不会总是出现 harness 的 `Process exited with code N` 文头。
        # 只接受与同一 id 配对的 CommandExecution 行，避免把相邻调用的退出码当本调用证据。
        $rxItemDone = [System.Text.RegularExpressions.Regex]::new('(?m)^(?=[^\n]*"type"\s*:\s*"item_completed")(?=[^\n]*"item"\s*:\s*\{[^\n]*"type"\s*:\s*"CommandExecution")(?=[^\n]*"id"\s*:\s*"' + $idEsc + '")[^\n]*$')
        $rxCall = [System.Text.RegularExpressions.Regex]::new('(?m)^(?=[^\n]*"type"\s*:\s*"function_call")(?=[^\n]*"call_id"\s*:\s*"' + $idEsc + '")[^\n]*$')
        $rxCode = [System.Text.RegularExpressions.Regex]::new('Process exited with code (\d+)')
        $rxItemCode = [System.Text.RegularExpressions.Regex]::new('"exit_code"\s*:\s*(-?\d+)')
        $buf = New-Object byte[] $ChunkBytes
        $acc = ""
        $scanned = 0
        while ($pos -gt 0 -and $scanned -lt $MaxBytes) {
            $start = [Math]::Max(0, $pos - $ChunkBytes)
            $n = [int]($pos - $start)
            $fs.Position = $start
            $read = 0
            while ($read -lt $n) {
                $got = $fs.Read($buf, $read, $n - $read)
                if ($got -le 0) { break }
                $read += $got
            }
            $acc = [System.Text.Encoding]::UTF8.GetString($buf, 0, $read) + $acc
            $scanned += $read
            # 预筛只查新读入的那一块（+1KB 重叠，防 id 恰好跨块被切成两半）。
            $probeLen = [Math]::Min($acc.Length, $read + 1024)
            if ($probeLen -gt 0 -and $acc.IndexOf($ToolUseId, 0, $probeLen) -ge 0) {
                $msItem = $rxItemDone.Matches($acc)
                if ($msItem.Count -gt 0) {
                    $mcItem = $rxItemCode.Match($msItem[$msItem.Count - 1].Value)
                    if ($mcItem.Success) { return [int]$mcItem.Groups[1].Value }
                }
                $msOut = $rxOut.Matches($acc)
                if ($msOut.Count -gt 0) {
                    $mc = $rxCode.Match($msOut[$msOut.Count - 1].Value)
                    if ($mc.Success) { return [int]$mc.Groups[1].Value }
                    return $null
                }
                if ($rxCall.IsMatch($acc)) { return $null }
            }
            $pos = $start
        }
        return $null
    } catch {
        return $null
    } finally {
        if ($fs) { $fs.Dispose() }
    }
}

function Test-ExitEvidenceTool {
    param([string]$ToolName, [string]$Cmd)
    # UI 中并非所有 PostToolUse 都是命令执行：
    # - Bash / PowerShell / unified exec 等工具有 Process exited with code N；
    # - apply_patch、MCP、文件变更等工具天然没有退出码，结果记录是 item_completed。
    # 对后者进入 pending 只会等待一个永远不存在的退出码，最终制造 output_no_exit 假红。
    if (-not [string]::IsNullOrWhiteSpace($Cmd)) { return $true }
    return ($ToolName -match '^(?i:Bash|Shell|PowerShell|exec|exec_command|unified_exec|functions\.exec_command)$')
}


function Test-TranscriptCallSeen {
    param([string]$TranscriptPath,[string]$ToolUseId,[int]$MaxBytes=8388608,[int]$ChunkBytes=262144)
    # [ACC-OPS-117 2026-10-14] 「该调用在转录里出现过吗」—— 区分两种取不到退出码的形态：
    #   ① 转录里**有该调用的输出记录**、但其输出不含退出码（会话型后台运行 / 被拒未执行 / 非 shell 工具）
    #      ⇒ 退出码在本转录里不可能出现 ⇒ 不可判（不得记真退化）；
    #   ② 转录里没有该 id ⇒ 仍按 tries 计数，耗尽才记真退化（真信号，不得变绿）。
    # [ACC-OPS-120 2026-10-14] 「已见」= 该调用的**输出记录**已落盘。
    # [绿色便携版 UI 适配] 自定义工具（如 apply_patch）使用 item_completed，
    #   不是 function_call_output；也必须视为结果已到，只是退出码不可判。
    #   **不再接受调用记录**：调用记录**先于**输出记录落盘 ⇒ 拿调用记录当「已见」会把「输出还没写」
    #   误判成「不会再有退出码」，**提前结案、真证据灭失**（判据 P2 实测：改前 seen=true ⇒ 误记 unresolvable）。
    #   代价口径与 Get-TranscriptExitCode 同源：裸 id 预筛（线性）+ 调用记录早退（输出记录必在其后）。
    if (-not $TranscriptPath -or -not $ToolUseId) { return $false }
    if (-not [System.IO.File]::Exists($TranscriptPath)) { return $false }
    $fs = $null
    try {
        $fs = [System.IO.File]::Open($TranscriptPath,[System.IO.FileMode]::Open,[System.IO.FileAccess]::Read,[System.IO.FileShare]::ReadWrite)
        $pos = $fs.Length
        if ($pos -le 0) { return $false }
        $idEsc = [System.Text.RegularExpressions.Regex]::Escape($ToolUseId)
        $rxOut  = [System.Text.RegularExpressions.Regex]::new('(?m)^(?=[^\n]*"type"\s*:\s*"function_call_output")(?=[^\n]*"call_id"\s*:\s*"' + $idEsc + '")[^\n]*$')
        $rxItemDone = [System.Text.RegularExpressions.Regex]::new('(?m)^(?=[^\n]*"type"\s*:\s*"item_completed")(?=[^\n]*"id"\s*:\s*"' + $idEsc + '")[^\n]*$')
        $rxCall = [System.Text.RegularExpressions.Regex]::new('(?m)^(?=[^\n]*"type"\s*:\s*"function_call")(?=[^\n]*"call_id"\s*:\s*"' + $idEsc + '")[^\n]*$')
        $buf = New-Object byte[] $ChunkBytes
        $acc = ""
        $scanned = 0
        while ($pos -gt 0 -and $scanned -lt $MaxBytes) {
            $start = [Math]::Max(0, $pos - $ChunkBytes)
            $n = [int]($pos - $start)
            $fs.Position = $start
            $read = 0
            while ($read -lt $n) {
                $got = $fs.Read($buf, $read, $n - $read)
                if ($got -le 0) { break }
                $read += $got
            }
            $acc = [System.Text.Encoding]::UTF8.GetString($buf, 0, $read) + $acc
            $scanned += $read
            $probeLen = [Math]::Min($acc.Length, $read + 1024)
            if ($probeLen -gt 0 -and $acc.IndexOf($ToolUseId, 0, $probeLen) -ge 0) {
                if ($rxOut.IsMatch($acc) -or $rxItemDone.IsMatch($acc)) { return $true }
                if ($rxCall.IsMatch($acc)) { return $false }
            }
            $pos = $start
        }
        return $false
    } catch {
        return $false
    } finally {
        if ($fs) { $fs.Dispose() }
    }
}


function Resolve-TranscriptPath {
    param([string]$RawPath,[string]$SessionId)
    # [DGEN 2026-10-08 整改 ③] transcript 取不到 ⇒ 事后评审形同虚设（取证：exit_from_transcript=0，
    #   exit_unknown 累计 283 次）。旧实现只认 hook 传入的 transcript_path：该字段一旦缺失/过期就恒
    #   返回 $null，且只留一行「未取到」，无法区分「字段缺失 / 路径过期 / id 不匹配」三种病根。
    #   现口径：① 传入路径可用 ⇒ 直接用；② 否则由 session_id 在 sessions\<yyyy>\<MM>\<dd> 下推导
    #   （rollout 文件名含 session_id），再退化为当月目录递归；③ 全失败返回原值，交调用方留遥测。
    if ($RawPath -and [System.IO.File]::Exists($RawPath)) { return $RawPath }
    if (-not $SessionId) { return $RawPath }
    try {
        $codexHome = Split-Path -Parent $g_pr
        $sessionsRoot = Join-Path $codexHome "sessions"
        if (-not (Test-Path $sessionsRoot)) { return $RawPath }
        $pat = "rollout-*" + $SessionId + "*.jsonl"
        $now = Get-Date
        foreach ($d in @($now, $now.AddDays(-1), $now.AddDays(-2))) {
            $dir = Join-Path $sessionsRoot ($d.ToString("yyyy") + "\" + $d.ToString("MM") + "\" + $d.ToString("dd"))
            if (-not (Test-Path $dir)) { continue }
            $hit = Get-ChildItem -Path $dir -Filter $pat -ErrorAction SilentlyContinue |
                   Sort-Object LastWriteTime -Descending | Select-Object -First 1
            if ($hit) { return $hit.FullName }
        }
        $monthDir = Join-Path $sessionsRoot ($now.ToString("yyyy") + "\" + $now.ToString("MM"))
        if (Test-Path $monthDir) {
            $hit = Get-ChildItem -Path $monthDir -Recurse -Filter $pat -ErrorAction SilentlyContinue |
                   Sort-Object LastWriteTime -Descending | Select-Object -First 1
            if ($hit) { return $hit.FullName }
        }
    } catch {}
    return $RawPath
}

function Update-DetectHealth {
    param([string]$Root,[string]$Mode = "ok",[string]$Note)
    # [DGEN 2026-10-08 整改 ③] DETECT 健康遥测（**三态**）：
    #   ok    = 当轮取到退出码 / 滞后补记成功 ⇒ 清零连续计数
    #   defer = 当轮未取到（**预期行为**：harness 写 function_call_output 晚于 PostToolUse）
    #           ⇒ 只计数留痕，**不计失败、不落 pending_notice**
    #   fail  = 连补记都失败（pending_drop / tries 用尽）= 真退化 ⇒ 计连续次数，≥3 落 pending_notice
    #   unresolvable = **不可判**（条目来源转录不可读 ⇒ 拿不到正确的文件去查）⇒ 独立计数，
    #                  不计 fail、不落 pending_notice（ACC-OPS-115 新增；防「不可判」混进「失败」）
    #   口径修正的病根（实测 2026-10-08 02:0x）：补记通道修好之后，「当轮取不到」是**常态**；
    #   若继续按原口径（每次当轮未取到都算失败）计数，则 consecutive_unknown **恒增长**、
    #   每轮重新武装 pending_notice ⇒ 注入对话的「DETECT 取转录失败」变成**狼来了** ——
    #   正是本项目反复治的「判据噪音淹掉真信号」（同 ACC-OPS-025 家族）。
    try {
        $p = Join-Path $Root "var\state\detect_health.json"
        $h = $null
        if ([System.IO.File]::Exists($p)) {
            try { $h = [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json } catch { $h = $null }
        }
        if (-not $h) { $h = [PSCustomObject]@{} }
        foreach ($k in @("consecutive_unknown","total_unknown","total_ok","total_defer","total_unresolvable","total_processed",
                         "denominator_expected","denominator_delta","denominator_rule","denominator_ok","denominator_checked_round",
                         "last_defer_note","pending_notice","last_note","last_at")) {
            if (-not ($h.PSObject.Properties.Name -contains $k)) { $h | Add-Member NoteProperty $k $null -Force }
        }
        $h.last_at = (Get-Date -Format "o")
        if ($Mode -eq "ok") {
            $h.consecutive_unknown = 0
            $h.total_ok = (ConvertTo-SafeCounter $h.total_ok) + 1
            # 补记通道恢复后清除旧的假告警；历史失败仍保留在 detect_dropped/audit 中。
            $h.pending_notice = ""
        } elseif ($Mode -eq "fail") {
            $c = (ConvertTo-SafeCounter $h.consecutive_unknown) + 1
            $h.consecutive_unknown = $c
            $h.total_unknown = (ConvertTo-SafeCounter $h.total_unknown) + 1
            $h.last_note = $Note
            if ($c -ge 3 -and -not $h.pending_notice) { $h.pending_notice = $Note }
        } elseif ($Mode -eq "unresolvable") {
            # [ACC-OPS-115 2026-10-14] 条目来源转录不可读 ⇒ **不可判**（既非成功、亦非真退化）⇒ 独立计数。
            #   不得计 consecutive_unknown / total_unknown、不得落 pending_notice
            #   —— 否则「不可判」混进「失败」，判据噪音淹掉真信号（同 ACC-OPS-025 家族）。
            $h.total_unresolvable = (ConvertTo-SafeCounter $h.total_unresolvable) + 1
            $h.last_note = $Note
        } else {
            $h.total_defer = (ConvertTo-SafeCounter $h.total_defer) + 1
            $h.last_defer_note = $Note
        }
        $h.total_processed = [int]$h.total_processed + 1
        $denominatorExpected = (
            (ConvertTo-SafeCounter $h.total_unknown) +
            (ConvertTo-SafeCounter $h.total_ok) +
            (ConvertTo-SafeCounter $h.total_defer) +
            (ConvertTo-SafeCounter $h.total_unresolvable)
        )
        $h.denominator_expected = $denominatorExpected
        $h.denominator_delta = $h.total_processed - $denominatorExpected
        $h.denominator_rule = "total_unknown + total_ok + total_defer + total_unresolvable == total_processed"
        $h.denominator_ok = ($h.denominator_delta -eq 0)
        try {
            $mirrorPath = Join-Path $Root "var\state\self_mirror.json"
            $h.denominator_checked_round = [int]((
                [System.IO.File]::ReadAllText($mirrorPath, $script:utf8NoBOM) |
                ConvertFrom-Json
            ).round)
        } catch {
            $h.denominator_checked_round = 0
        }
        Write-AtomicFile -Path $p -Content ($h | ConvertTo-Json -Depth 5)
    } catch {}
}

function Update-DesignedExit {
    param([string]$Root,[int]$ExitCode,[string]$Cmd)
    # [DGEN 2026-10-08 整改 ③-a] 设计退出码遥测。
    #   为什么连"豁免"也要记账：豁免若不留痕，就成了「检测器悄悄不干活」——
    #   与 detect_health 的纪律同源（跳过 / 豁免 / 不可判都必须可被外部审计看见）。
    try {
        $p = Join-Path $Root "var\state\detect_designed_exit.json"
        $h = $null
        if ([System.IO.File]::Exists($p)) {
            try { $h = [System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json } catch { $h = $null }
        }
        if (-not $h) { $h = [PSCustomObject]@{} }
        foreach ($k in @("total","last_at","last_exit","last_cmd")) {
            if (-not ($h.PSObject.Properties.Name -contains $k)) { $h | Add-Member NoteProperty $k $null -Force }
        }
        $h.total = [int]$h.total + 1
        $h.last_at = (Get-Date -Format "o")
        $h.last_exit = $ExitCode
        $lc = ([string]$Cmd)
        if ($lc.Length -gt 200) { $lc = $lc.Substring(0, 200) }
        $h.last_cmd = $lc
        Write-AtomicFile -Path $p -Content ($h | ConvertTo-Json -Depth 5)
    } catch {}
}

function Add-PendingDetect {
    param([string]$Root,[string]$Id,[string]$Tool,[string]$Cmd,[bool]$Analyzed,[string]$Tpath)
    # [DGEN 2026-10-08 整改 ③] 当轮取不到退出码 ⇒ 入 pending 队列（时序原因见 Resolve-PendingDetect）
    # [ACC-OPS-115 2026-10-14] 必须记下条目**自己的**来源转录（tpath）：队列是全局的，
    #   回扫若无 tpath 就只能拿"当轮调用者"的转录去查 ⇒ 跨会话条目永远解析不到（实测病根）。
    try {
        $p = Join-Path $Root "var\state\detect_pending.json"
        $q = @()
        if ([System.IO.File]::Exists($p)) {
            try { $q = @(([System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json).pending) } catch { $q = @() }
        }
        $q = @($q | Where-Object { $_ -and ([string]$_.id) -ne $Id })
        # [ACC-OPS-120] 记来源转录的**基准尺寸**：丢弃（真退化）的充要条件之一是「来源转录自入队以来**已推进**」。
        #   写成独立语句（而非 `$(try{}catch{})` 子表达式）：字段初始化只做取值，取不到一律 0。
        $bsize = [int64]0
        if ($Tpath) { try { $bsize = [int64](Get-Item -LiteralPath $Tpath -ErrorAction Stop).Length } catch { $bsize = [int64]0 } }
        $q += [PSCustomObject]@{
            id = $Id; tool = $Tool; cmd = $Cmd; analyzed = $Analyzed;
            tpath = $Tpath; tries = 0; ts = (Get-Date -Format "o"); bsize = $bsize
        }
        # [ACC-OPS-120] 上限 10→30：突发时旧口径会把**还没到解析时机**的条目静默挤掉（= 丢证据）。
        if ($q.Count -gt 30) {
            $evicted = @($q[0..($q.Count - 31)])
            foreach ($_ev in $evicted) {
                Add-DetectDropped -Root $Root -Id ([string]$_ev.id) -Reason "queue_overflow" `
                    -Tries ([int]$_ev.tries) -Tpath ([string]$_ev.tpath) -Cmd ([string]$_ev.cmd)
            }
            $q = @($q[($q.Count - 30)..($q.Count - 1)])
        }
        Write-AtomicFile -Path $p -Content (@{ pending = @($q) } | ConvertTo-Json -Depth 6)
    } catch {}
}

function Add-DetectDropped {
    param([string]$Root,[string]$Id,[string]$Reason,[int]$Tries,[string]$Tpath,[string]$Cmd,[string]$Extra="")
    # [ACC-OPS-120 2026-10-14] 任何**结案/丢弃**都必须**留痕**：病根之一是「条目被静默移出队列
    #   ⇒ 事后评审缺证据」。证据落 `var\state\detect_dropped.jsonl`（滚动保留最近 200 条）。
    try {
        if (-not $Id) { return }
        $p = Join-Path $Root "var\state\detect_dropped.jsonl"
        $d = [PSCustomObject]@{ ts = (Get-Date -Format "o"); id = $Id; reason = $Reason;
                                tries = $Tries; tpath = $Tpath; cmd = [string]$Cmd; note = $Extra }
        $all = @()
        if ([System.IO.File]::Exists($p)) {
            try { $all = @([System.IO.File]::ReadAllLines($p, $script:utf8NoBOM)) } catch { $all = @() }
        }
        $all += ($d | ConvertTo-Json -Compress)
        if ($all.Count -gt 200) { $all = @($all[($all.Count - 200)..($all.Count - 1)]) }
        Write-AtomicFile -Path $p -Content (($all -join "`n") + "`n")
    } catch {}
}

function Resolve-PendingDetect {
    param([string]$Root,[string]$AuditLog,[string]$PythonExe,[string]$EnginePy,[string]$TranscriptPath)
    # [DGEN 2026-10-08 整改 ③] 「事后评审形同虚设」的真实病根是**时序**，不是正则/路径：
    #   harness 把工具输出记录（function_call_output，含 `Process exited with code N`）追加进
    #   transcript 的时机**晚于** PostToolUse 钩子 ⇒ 钩子当轮永远查不到自己的退出码。
    #   取证（本会话 00:55-00:56）：[DETECT] transcript_probe src=raw exists=True 恒不命中；
    #   而把同一 id 在钩子**之后**重新检索则必然命中（fwd 匹配 ['0']，全局 exit_from_transcript=0）。
    #   修法：当轮取不到 ⇒ 入 pending；由**下一次** post_tool 事件回扫并补记真实 exit / strike
    #   （一轮滞后，但数据为真，且不再需要"猜"）。
    try {
        $p = Join-Path $Root "var\state\detect_pending.json"
        if (-not [System.IO.File]::Exists($p)) { return }
        $q = @()
        try { $q = @(([System.IO.File]::ReadAllText($p, $script:utf8NoBOM) | ConvertFrom-Json).pending) } catch { return }
        if (-not $q -or $q.Count -eq 0) { return }
        $keep = @()
        try {
            foreach ($e in $q) {
            if (-not $e) { continue }
            $eid = [string]$e.id
            if (-not $eid) { continue }
            # [ACC-OPS-115 2026-10-14] 队列是**全局**的（跨会话/跨线程）：解析必须用**条目自己**的来源转录。
            #   旧实现用调用方（本会话）的转录查**所有**条目 ⇒ 别的会话留下的条目永远解析不到，
            #   tries 被反复消耗直至丢弃，并被记成假「真退化」（实测 id=call_00_8MZhantodSnJNJ67lm3D6788：
            #   来源会话 01a13904 的转录里 `Process exited with code 0` 明明在，只是没人拿正确文件去查；
            #   来源会话 33 秒后即结束 ⇒ 无同会话回扫，属**必然**路径）。
            $etp = [string]$e.tpath
            if (-not $etp -or -not [System.IO.File]::Exists($etp)) {
                    # 来源转录不可读 ⇒ **不可判**（不是失败）⇒ 独立计数后丢弃（它永远解析不到）
                # [ACC-OPS-120] 副作用**逐条隔离**：留痕/日志/遥测任一失败都不得冒到函数外层 catch，
            #   否则末尾 Write-AtomicFile 不执行 ⇒ 队列状态与 tries 永不落盘（条目永久滞留 / 证据静默丢失）。
                try { Add-DetectDropped -Root $Root -Id $eid -Reason "tpath_unreadable" -Tries ([int]$e.tries) -Tpath $etp -Cmd ([string]$e.cmd) } catch {}
                try { Add-NoBOMLog -Path $AuditLog -Message ("$time [DETECT] pending_unresolvable id=" + $eid + " tpath=" + $etp + " caller=" + $TranscriptPath) } catch {}
                try { Update-DetectHealth -Root $Root -Mode "unresolvable" -Note ("条目来源转录不可读 ⇒ 退出码不可判（id=" + $eid + "）—— 不计失败，独立计数") } catch {}
                continue
            }
            $ecode = Get-TranscriptExitCode -TranscriptPath $etp -ToolUseId $eid
            if ($null -eq $ecode) {
                # [ACC-OPS-117 2026-10-14] 转录里已见到该调用、但其输出本就不含退出码
                #   （会话型后台运行 / 被拒未执行 / 非 shell 工具）⇒ 退出码在本转录里不可能出现
                #   ⇒ **不可判**（不是真退化）；只有转录里根本没有该 id 时才按 tries 计数。
                if (Test-TranscriptCallSeen -TranscriptPath $etp -ToolUseId $eid) {
                    try { Add-DetectDropped -Root $Root -Id $eid -Reason "output_no_exit" -Tries ([int]$e.tries) -Tpath $etp -Cmd ([string]$e.cmd) } catch {}
                    try { Add-NoBOMLog -Path $AuditLog -Message ("$time [DETECT] pending_unresolvable id=" + $eid + " seen_no_exit tpath=" + $etp) } catch {}
                    try { Update-DetectHealth -Root $Root -Mode "unresolvable" -Note ("条目来源转录的**输出记录**已到但无退出码（会话型/被拒/非 shell）⇒ 不可判（id=" + $eid + "）—— 不计失败，独立计数") } catch {}
                    continue
                }
                $e.tries = [int]$e.tries + 1
                # [ACC-OPS-120 2026-10-14] 丢失（真退化）的**充要条件** = 「来源转录**自入队以来已推进**，
                #   而该调用的**输出记录**始终没落」。转录一动不动 ⇒ 没有新信息可得，是**不可判**，不是真退化
                #   （旧口径把「忙碌会话里被别的会话的钩子烧掉 tries」误记成真退化：实测 90 秒烧完 9 次）。
                $bnow = 0
                try { $bnow = [int64](Get-Item -LiteralPath $etp -ErrorAction Stop).Length } catch { $bnow = 0 }
                $bwas = 0
                try { $bwas = [int64]$e.bsize } catch { $bwas = 0 }
                $advanced = ($bnow -ne $bwas)
                if ([int]$e.tries -le 8) { $keep += $e }
                elseif (-not $advanced) {
                    try { Add-DetectDropped -Root $Root -Id $eid -Reason "not_advanced" -Tries ([int]$e.tries) -Tpath $etp -Cmd ([string]$e.cmd) } catch {}
                    try { Add-NoBOMLog -Path $AuditLog -Message ("$time [DETECT] pending_unresolvable id=" + $eid + " not_advanced tries=" + $e.tries + " tpath=" + $etp) } catch {}
                    try { Update-DetectHealth -Root $Root -Mode "unresolvable" -Note ("来源转录自入队以来**从未推进** ⇒ 退出码不可判（id=" + $eid + "）—— 不计失败，独立计数并留痕") } catch {}
                }
                else {
                    try { Add-DetectDropped -Root $Root -Id $eid -Reason "dropped" -Tries ([int]$e.tries) -Tpath $etp -Cmd ([string]$e.cmd) } catch {}
                    try { Add-NoBOMLog -Path $AuditLog -Message ("$time [DETECT] pending_drop id=" + $eid + " tries=" + $e.tries) } catch {}
                    # [整改 ③ + ACC-OPS-120] 转录**在推进**而输出记录始终没落 = **真退化**（唯一该告警的形态）
                    try { Update-DetectHealth -Root $Root -Mode "fail" -Note ("DETECT 转录在推进而该调用的**输出记录**始终没落（tries=" + $e.tries + " id=" + $eid + "）—— 事后评审缺退出码证据，须人工核查") } catch {}
                }
                continue
            }
            try { Add-NoBOMLog -Path $AuditLog -Message ("$time [DETECT] exit_resolved_late id=" + $eid + " tool=" + [string]$e.tool + " exit=" + $ecode + " (滞后补记)") } catch {}
            # [整改 ③] 补记成功 = 通道在干活 ⇒ 清零连续失败计数（不落 pending_notice）
            try { Update-DetectHealth -Root $Root -Mode "ok" -Note "" } catch {}
            $lateTool = [string]$e.tool
            $lateCoordReadonly = Test-DieginCoordinationReadonly $lateTool
            $lateAuditMode = Test-DieginExternalAuditMode $hookSessionId
            $lateAuditProbe = $lateAuditMode -and (Test-DieginExternalAuditProbe $lateTool ([string]$e.cmd))
            if ($ecode -ne 0 -and $lateAuditProbe) {
                try { Add-NoBOMLog -Path $AuditLog -Message ("$time [DETECT] external_audit_mode_late_skip tool=" + $lateTool + " exit=" + $ecode) } catch {}
            } elseif ($ecode -ne 0 -and $lateCoordReadonly) {
                try { Add-NoBOMLog -Path $AuditLog -Message ("$time [DETECT] coordination_readonly_exempt_late tool=" + $lateTool + " exit=" + $ecode) } catch {}
            } elseif ($ecode -ne 0) {
                try {
                    if ($e.analyzed) {
                        Add-NoBOMLog -Path $AuditLog -Message ("$time [DETECT] late_analyze_skip id=" + $eid + " (当轮已按错误形态记过，仅补 exit)")
                    } elseif (Test-Path $PythonExe) {
                        $ctx = @{
                            tool_name = if ($e.tool) { [string]$e.tool } else { "unknown" }
                            exit_code = $ecode
                            error = ""
                            cmd = [string]$e.cmd
                        } | ConvertTo-Json -Compress
                        $res = ($ctx | & $PythonExe $EnginePy analyze 2>&1 | Out-String).Trim()
                        Add-NoBOMLog -Path $AuditLog -Message ("$time [DETECT] late_analyze tool=" + [string]$e.tool + " exit=" + $ecode + " result=" + $res.Replace("`n"," ").Replace("`r",""))
                        if ($res -match '"error"\s*:') {
                            $lerrType = Get-DieginEvidenceErrorType $lateTool
                            if ($lerrType -eq "tool_error_coordination" -and $res -match '"error"\s*:\s*"tool_error_coordination"') {
                                Add-NoBOMLog -Path $AuditLog -Message ("$time [TRACKER] analyze_owned type=" + $lerrType)
                            } else {
                                $rc = @{ error_type = $lerrType; detail = ("exit=" + $ecode + " (late)"); severity = "high"; cmd = [string]$e.cmd } | ConvertTo-Json -Compress
                                $rr = ($rc | & $PythonExe $EnginePy record_error 2>&1 | Out-String).Trim()
                                Add-NoBOMLog -Path $AuditLog -Message ("$time [TRACKER] record_error type=" + $lerrType + " result=" + $rr.Replace("`n"," ").Replace("`r",""))
                            }
                        }
                    }
                } catch {
                    try { Add-NoBOMLog -Path $AuditLog -Message ("$time [DETECT] late_analyze_error id=" + $eid + " err=" + $_.Exception.Message) } catch {}
                }
            }
            }
        } finally {
            # Always persist the consumed queue, even when a processing branch
            # uses `continue` or a downstream diagnostic call fails.
            Write-AtomicFile -Path $p -Content (@{ pending = @($keep) } | ConvertTo-Json -Depth 6)
        }
    } catch {}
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
        $sf = Join-Path $script:stateDir "dgen_status.txt"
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

$g_pr=Split-Path -Parent (Split-Path -Parent $PSCommandPath)
$g_sf=Join-Path $g_pr "var\state\phase_state.json"
$auditLog=Join-Path $g_pr "var\logs\diegin_audit.log"
$time=Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"

$pythonExe = $env:DGEN_PYTHON; if (-not $pythonExe) { $pythonExe = Join-Path $g_pr "bin\.venv\Scripts\python.exe"; if (-not (Test-Path $pythonExe)) { $pythonExe = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" } }
$enginePy=Join-Path $g_pr "engine\call_diegin.py"
$stateDir=Join-Path $g_pr "var\state"

Write-PhaseState -Phase "post_tool" -Status "completed"
# [P1.2] 统一读取 hook 输入（stdin 只读一次，供 detect/record_error/closure 复用）
$stdin = ""
$hookInput = $null
$toolName = ""
$toolCmd = ""
$toolExitCode = $null
$toolError = ""
$transcriptPath = ""
$toolUseId = ""
$hookSessionId = ""
$snapshotExit = $LASTEXITCODE   # [ACC-OPS-031] 钩子自身退出码快照——**不作**工具退出码使用（真实退出码见下方 Get-TranscriptExitCode）
$truncNotice = $false   # [ACC-OPS-038 2026-09-20] 响应被 CLI 截断的标记：
                      #   截断是**体量事件**不是失败；旧代码只写日志、不留标记，
                      #   于是下方第二解析块照旧按「错误记录形态」把响应判成 sniff（读 PS 源码/日志时必中）⇒ 假失败。
try {
    $stdin = [System.IO.StreamReader]::new([System.Console]::OpenStandardInput()).ReadToEnd()
    if ($stdin) {
        $hookInput = $stdin | ConvertFrom-Json
        $toolName = $hookInput.tool_name
        if ($hookInput.tool_input) { if ($hookInput.tool_input.command) { $toolCmd = $hookInput.tool_input.command } }
        if ($hookInput.command) { $toolCmd = $hookInput.command }
        if ($hookInput.cmd) { $toolCmd = $hookInput.cmd }
        if ($hookInput.transcript_path) { $transcriptPath = [string]$hookInput.transcript_path }
        if ($hookInput.tool_use_id) { $toolUseId = [string]$hookInput.tool_use_id }
        if ($hookInput.session_id) { $hookSessionId = [string]$hookInput.session_id }
        if (-not $hookSessionId -and $hookInput.thread_id) { $hookSessionId = [string]$hookInput.thread_id }
        if ($null -ne $hookInput.exit_code) { $toolExitCode = $hookInput.exit_code }
        if ($hookInput.error) { $toolError = $hookInput.error }
        if ($hookInput.stderr) { $toolError = $hookInput.stderr }
        if ($hookInput.tool_response) {
            $resp = [string]$hookInput.tool_response
            # [P0-20260825] 误伤豁免：CLI 输出截断警告（truncated output）不是工具错误；
            # 工具输出全文（如查看源码/日志）含错误关键词也不构成错误——仅当退出码**已明确非0**时才认定。
            # [ACC-OPS-025 2026-09-20] 关键词命中不再"凭猜合成 exit"（旧逻辑 `if ($null -eq $toolExitCode) { $toolExitCode = 1 }`
            #   会让"读到含关键词的文本"变成一条假失败，并绕过 exit 硬门槛）。
            if ($resp -match 'Warning: truncated output|original token count') {
                $truncNotice = $true   # [ACC-OPS-038] 留标记，供下方判据与该分支共用
                Add-NoBOMLog -Path $auditLog -Message "$time [DETECT] resp_truncated_skip"
            } elseif (($null -ne $toolExitCode) -and ("$toolExitCode").Trim() -ne "" -and $toolExitCode -ne 0 -and (-not $toolError)) {
                # [ACC-OPS-025 2026-09-20] exit 已明确非 0 且无结构化 error 字段 → 才把响应正文收作错误详情。
                #   exit **缺失** ⇒ 不猜（交下方第二解析块的「错误记录形态」判据：+ CategoryInfo / + FullyQualifiedErrorId /
                #   NativeCommandError / At line: / Microsoft.PowerShell.Commands.*）。
                if ($resp -match 'Cannot find drive|DriveNotFound|not recognized|command not found|Access is denied|Permission denied|Cannot find path|is not recognized|不是内部或外部命令|找不到路径|拒绝访问|未能找到') {
                    $toolError = $resp; if ($toolError.Length -gt 400) { $toolError = $toolError.Substring(0, 400) }
                }
            }
        }
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [DETECT] hook_input_parse_error=$($_.Exception.Message)"
}

$stableSessionId = $env:CODEX_THREAD_ID
if (-not $stableSessionId) { $stableSessionId = $env:CODEX_SESSION_ID }
if (-not $stableSessionId) { $stableSessionId = $hookSessionId }
if ($stableSessionId) { $hookSessionId = [string]$stableSessionId }
$externalAuditMode = Test-DieginExternalAuditMode $hookSessionId
$externalAuditProbe = $externalAuditMode -and (Test-DieginExternalAuditProbe $toolName $toolCmd)
$externalAuditFreeze = Test-DieginExternalAuditMode $hookSessionId -AnySession
$auditControlEnd = [bool]($toolCmd -match '(?i)diegin_gate\.py(?:\s|["''])+audit-end(?:\s|["'']|$)')
if ($externalAuditMode) {
    Add-NoBOMLog -Path $auditLog -Message ("$time [AUDIT-READONLY] mode=active probe=" + [bool]$externalAuditProbe + " tool=" + $toolName + " cmd_len=" + ([string]$toolCmd).Length)
}
if ($externalAuditProbe -or $auditControlEnd) {
    Add-NoBOMLog -Path $auditLog -Message ("$time [AUDIT-READONLY] observed tool=" + $toolName + " exit=" + $toolExitCode)
    exit 0
}
if ($externalAuditFreeze) {
    Add-NoBOMLog -Path $auditLog -Message ("$time [AUDIT-READONLY] global_observe session=" + $hookSessionId + " tool=" + $toolName + " exit=" + $toolExitCode)
    exit 0
}


# [进度锚点 v3.9.13] 写侧：工具执行后记录当前轮进度（step 计数 + 最后动作摘要）
# 目的：压缩/新会话后，恒常门恢复提示可附带「上次进行到哪一步」，避免 AI 从头探测重复执行。
try {
    $anchorFile = Join-Path $stateDir "progress_anchor.json"
    $anchorMap = @{}
    if (Test-Path $anchorFile) {
        try {
            $rawMap = Get-Content $anchorFile -Raw -Encoding UTF8 | ConvertFrom-Json
            # JSON 反序列化为 PSCustomObject，属性只读 → 平铺为 Hashtable 再写
            if ($rawMap) { $rawMap.PSObject.Properties | ForEach-Object { $anchorMap[$_.Name] = $_.Value } }
        } catch {}
    }
    if (-not $anchorMap) { $anchorMap = @{} }
    $anchorKey = if ($hookSessionId) { [string]$hookSessionId } else { "default" }
    if (-not $anchorKey) { $anchorKey = "default" }
    $lastAction = ""
    if ($toolName) { $lastAction = [string]$toolName }
    if ($toolCmd) {
        $ac = [string]$toolCmd
        $ac = $ac -replace "\s+", " "
        if ($ac.Length -gt 80) { $ac = $ac.Substring(0, 80) }
        if ($lastAction) { $lastAction = "$lastAction | $ac" } else { $lastAction = $ac }
    }
    $exitOk = ($null -eq $toolExitCode -or $toolExitCode -eq 0)
    $prev = $anchorMap[$anchorKey]
    $newStep = 1
    if ($prev) { try { $newStep = [int]$prev.step + 1 } catch {} }
    $rec = @{ step = $newStep; last_action = $lastAction; ok = $exitOk; ts = (Get-Date -Format "o") }
    $anchorMap[$anchorKey] = $rec
    # 环形保留最近 5 个 session，防膨胀
    $anchorObj = @{}
    $anchorMap.GetEnumerator() | Sort-Object -Property @{Expression={ if($_.Value.ts){[DateTime]::Parse($_.Value.ts)} else {[DateTime]::MinValue} }; Descending=$true} | Select-Object -First 5 | ForEach-Object { $anchorObj[$_.Key] = $_.Value }
    [System.IO.File]::WriteAllText($anchorFile, ($anchorObj | ConvertTo-Json -Compress), $script:utf8NoBOM)
} catch { Add-NoBOMLog -Path $auditLog -Message "$time [ANCHOR] write_error=$($_.Exception.Message)" }

# [PERF-B 2026-08-19] health/feedback_adopt/record_success/closure/shalou/evidence
# → 全部并入 post_tool_batch 单次 Python 进程调用（下方 batch 段），消除 5 次独立进程启动 + contract.py 双层 subprocess
# DGEN 标志状态升级（allowed -> verified）移至 batch 调用之后，复用其返回的 active_rules
$markerFile = Join-Path $stateDir "dgen_marker_pending.json"
$activeRules = "?"

Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:PostToolUse] ACTIVE"
# [B1-20260806] 变更-验证绑定（ACC-QRY-004）：检测源码变更 → 最小验证 → 可审计记录
function Test-DieginChangeEvent {
    param([string]$ToolName,[string]$Cmd,[int]$ExitCode)
    if ($ToolName -match 'apply_patch|edit|write') { return $true }
    if ($ToolName -notin @('shell_command','exec_command','shell','bash')) { return $false }
    if ($null -ne $ExitCode -and $ExitCode -ne 0) { return $false }
    if (-not $Cmd) { return $false }
    # 只认写文件语义（排除只读/查询 → 防 better-harness 式误判）
    if ($Cmd -match '(>>|Set-Content|WriteAllText|Add-Content|Out-File|Move-Item|Remove-Item|New-Item|Copy-Item|apply_patch|git\s+add|git\s+commit)') { return $true }
    return $false
}

function Write-DieginChangeRecord {
    param([string]$ToolName,[string]$Cmd,[int]$ExitCode,[object]$ToolInput,[string]$SessionId,[string]$TurnId)
    try {
        $validator = Join-Path $g_pr "engine\change_validation.py"
        if (-not (Test-Path -LiteralPath $validator)) { throw "validator_missing" }
        $changedPaths = @()
        if ($ToolInput) {
            foreach ($key in @("path", "file_path", "target_path")) {
                $value = [string]$ToolInput.$key
                if ($value) { $changedPaths += $value }
            }
            $patchText = [string]$ToolInput.patch
            if (-not $patchText) { $patchText = [string]$Cmd }
            foreach ($m in [regex]::Matches($patchText, '(?m)^\*\*\*\s+(?:Update|Add|Delete) File:\s*(.+?)\s*$')) {
                if ($m.Groups[1].Value) { $changedPaths += $m.Groups[1].Value }
            }
        }
        $changedPaths = @($changedPaths | Where-Object { $_ } | Select-Object -Unique)
        $commandHash = ""
        if ($Cmd) {
            $hashBytes = [System.Security.Cryptography.SHA256]::Create().ComputeHash([System.Text.Encoding]::UTF8.GetBytes($Cmd))
            $commandHash = ([System.BitConverter]::ToString($hashBytes)).Replace("-", "").Substring(0, 16).ToLowerInvariant()
        }
        $payload = [ordered]@{
            session_id = $SessionId
            turn_id = $TurnId
            tool_name = $ToolName
            command_hash = $commandHash
            exit_code = $ExitCode
            changed_paths = @($changedPaths)
        }
        $raw = $payload | ConvertTo-Json -Depth 20 -Compress
        # Windows PowerShell's text pipeline can corrupt UTF-8 and JSON escapes.
        # Hand the exact UTF-8 payload to Python through a short-lived file.
        $payloadPath = Join-Path $stateDir (".dgen_change_payload_" + [guid]::NewGuid().ToString("N") + ".json")
        [System.IO.File]::WriteAllText($payloadPath, $raw, $script:utf8NoBOM)
        try {
            $out = (& $pythonExe $validator mark --payload-file $payloadPath 2>&1 | Out-String).Trim()
        } finally {
            if (Test-Path -LiteralPath $payloadPath) {
                Remove-Item -LiteralPath $payloadPath -Force -ErrorAction SilentlyContinue
            }
        }
        $result = $out | ConvertFrom-Json
        if ($result.status -ne "marked") { throw ("mark_failed=" + $out) }
        $wireErrorPath = Join-Path $stateDir "dgen_validation_wire_error.json"
        if (Test-Path -LiteralPath $wireErrorPath) {
            try {
                $wireError = Get-Content -LiteralPath $wireErrorPath -Raw -Encoding UTF8 | ConvertFrom-Json
                if (
                    (-not $wireError.session_id -or [string]$wireError.session_id -eq [string]$SessionId) -and
                    (-not $wireError.turn_id -or -not $TurnId -or [string]$wireError.turn_id -eq [string]$TurnId)
                ) {
                    Remove-Item -LiteralPath $wireErrorPath -Force -ErrorAction SilentlyContinue
                }
            } catch {}
        }
        Add-NoBOMLog -Path $auditLog -Message "$time [B1-CHANGE] pending episode=$($result.episode_id) task=$($result.task_id) changes=$($result.change_count)"
    } catch {
        $err = [string]$_.Exception.Message
        $marker = @{
            schema = "dgen-validation-wire-error/v1"
            session_id = $SessionId
            turn_id = $TurnId
            reason = $err.Substring(0, [Math]::Min(500, $err.Length))
            ts = (Get-Date -Format "o")
        } | ConvertTo-Json -Depth 5
        Write-AtomicFile -Path (Join-Path $stateDir "dgen_validation_wire_error.json") -Content $marker
        Add-NoBOMLog -Path $auditLog -Message "$time [B1-CHANGE] mark_error=$err"
    }
}

try {
    if (Test-DieginChangeEvent -ToolName $toolName -Cmd $toolCmd -ExitCode $toolExitCode) {
        $turnId = ""
        if ($hookInput.turn_id) { $turnId = [string]$hookInput.turn_id }
        # Stop finalizes the pending Episode after sync.ps1 deploys the runtime copy.
        Write-DieginChangeRecord -ToolName $toolName -Cmd $toolCmd -ExitCode $toolExitCode -ToolInput $hookInput.tool_input -SessionId $hookSessionId -TurnId $turnId
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [B1-CHANGE] detect_error=$($_.Exception.Message)"
}


# 会话图片清理
$cleanScript = Join-Path $g_pr "hooks\diegin_session_image_clean.ps1"
if (Test-Path $cleanScript) { & $cleanScript }

# 举一反三：跨域泛化（每5次触发一次）
$genCounterFile = Join-Path $stateDir "generalize_counter.txt"
$genCount = Read-ThrottledCounter -Path $genCounterFile
$genCount++
Write-AtomicFile -Path $genCounterFile -Content "$genCount"
if ($genCount -ge 5) {
    Write-AtomicFile -Path $genCounterFile -Content "0"
    if (Test-Path $pythonExe) {
        $genResult = & $pythonExe $enginePy generalize_cross_domain 2>&1
        Add-NoBOMLog -Path $auditLog -Message "$time 举一反三 generalize_result=$genResult"
        # 攻七·泛化提速：从成功模式泛化为拦截规则（门槛 复用≥2次 或 conf≥4.5，函数内已过滤）
        $genPatResult = & $pythonExe $enginePy generalize_patterns 2>&1
        Add-NoBOMLog -Path $auditLog -Message "$time 攻七 generalize_patterns_result=$genPatResult"
    }
}

# 一二不过三：错误检测（读取工具执行结果，如有错误则记录strike）
try {
    # [ACC-OPS-031 2026-09-20] 移除 `$toolExitCode = $snapshotExit` 兜底：那是**钩子自身进程**的退出码，
    #   与工具无关（实测恒为 $null），留着只会制造假信号。真实退出码改由 transcript 提取（下方）。
    $errSource = ""      # error_field | sniff  —— 错误证据来源（用于 exit 缺失时的判据）
    $stderrSeen = $false # stderr 出现过（**不单独构成**工具错误；只作留痕）
    $bgSession = $false # [ACC-OPS-117 2026-10-14] 会话型（后台）运行 ⇒ 退出码在本转录里不可能出现
    
    # 从 stdin 读取更多上下文
    if ($stdin) {
        try {
            $hookInput = $stdin | ConvertFrom-Json
            if ($hookInput.exit_code -or $hookInput.exit_code -eq 0) { $toolExitCode = $hookInput.exit_code }
            if ($hookInput.error) { $toolError = $hookInput.error; $errSource = "error_field" }
            if ($hookInput.stderr) { if (-not $toolError) { $toolError = $hookInput.stderr }; $stderrSeen = $true }
        if ($hookInput.tool_response) {
            $resp = [string]$hookInput.tool_response
            # [ACC-OPS-117 2026-10-14] 会话型（后台）运行：harness 在超时前返回 `Process running with
            #   session ID N`，该调用的 function_call_output 永远不含 `Process exited with code N`
            #   ⇒ 退出码在本转录里不可能出现。若照样入 pending，必然走到 tries 用尽、被记成假「真退化」
            #   （实测 id=call_00_shk8hSgDVIKcM395lcTy4274 = 本会话的 diegin_gate.py all 后台运行）。
            if ($resp -match 'Process running with session ID') { $bgSession = $true }
            # [ACC-OPS-025 2026-09-19] 判据升级：从「词组命中」改为「错误记录形态」。
            #   病根：旧判据只按关键词命中 tool_response 文本 ⇒ **读一段含该词的文件/日志**也算工具错误
            #   （实测 2026-09-19 09:47:38 读 diegin_post_tool.ps1 自身源码，因其内含 not recognized 字样 ⇒ 记了一条假失败），
            #   且旧代码 `if ($null -eq $toolExitCode) { $toolExitCode = 1 }` 会**凭空合成 exit=1** 绕过 exit 门槛。
            #   现判据：PowerShell 真实错误记录必带 + CategoryInfo / + FullyQualifiedErrorId / NativeCommandError / At line: 之一。
            # [ACC-OPS-038 2026-09-20] 截断响应不得进 sniff：截断会**削掉**正文尾部（含截断告示本身），
            #   被切掉的部分可能只剩「错误记录形态」字样 ⇒ 旧代码在这里把一份被截断的成功输出判成工具错误。
            if ((-not $truncNotice) -and ($resp -like "*+ CategoryInfo*" -or $resp -like "*+ FullyQualifiedErrorId*" -or $resp -like "*NativeCommandError*" -or $resp -like "*At line:*" -or $resp -like "*Microsoft.PowerShell.Commands.*")) {
                if (-not $toolError) { $toolError = $resp; if ($toolError.Length -gt 400) { $toolError = $toolError.Substring(0, 400) } }
                $errSource = "sniff"
            }
        }
            if ($hookInput.command) { $toolCmd = $hookInput.command }
            if ($hookInput.cmd) { $toolCmd = $hookInput.cmd }
        } catch {}
    }
    
    # 有错误时调用 analyze 模式记录 strike
    # [P0-20260827] 误报修复：exit=0 且仅 stderr/工具输出含错误字样不是工具错误；
    # 只有 exit_code 非 0 才认定（与 08-25 truncated 豁免同口径）
    # [ACC-OPS-025 2026-09-19] exit != 0 是**硬门槛**（与 08-27 口径一致，堵住旧 elseif 的绕过口）：
    #   ① exit 有值且 != 0 → 认定；② exit 有值且 == 0 → **一票否决**（命令成功，输出里的错误字样不算工具错误）；
    #   ③ exit 缺失 → 只认「结构化 error 字段」或「错误记录形态」（$errSource），不再靠关键词命中，
    #      也不再凭空合成 exit（旧代码把词组命中当 exit=1，是 2026-09-19 误报的直接来源）。
    # 空/未设的 exit 视为**未知**（PS 里 "" -eq 0 为真，直接比较会把"未知"误判成"成功"）
    $hasExit = $false
    if ($null -ne $toolExitCode -and ("$toolExitCode").Trim() -ne "") { $hasExit = $true }
    # [ACC-OPS-031 2026-09-20] exit 缺失 ⇒ 从 transcript_path 取**真实**退出码（唯一可靠来源，实测确认）。
    #   取到后 exit 硬门槛才真正生效：exit==0 一票否决、exit!=0 认定。取不到 ⇒ 维持"未知"，
    #   交回下方「错误记录形态」判据（**不猜、不合成**，这是 ACC-OPS-025 假失败的病根）。
    $exitSource = "unknown"
    # [DGEN 2026-10-08 整改 ③] 取转录：先自愈路径，再留可诊断遥测（三种病根可区分）
    $probeSrc = "raw"
    if (-not $transcriptPath) { $probeSrc = "raw_empty" }
    if (-not $transcriptPath -or -not [System.IO.File]::Exists($transcriptPath)) {
        $resolved = Resolve-TranscriptPath -RawPath $transcriptPath -SessionId $hookSessionId
        if ($resolved -and $resolved -ne $transcriptPath) { $transcriptPath = $resolved; $probeSrc = "derived" }
    }
    $trExists = [System.IO.File]::Exists($transcriptPath)
    Add-NoBOMLog -Path $auditLog -Message ("$time [DETECT] transcript_probe src=" + $probeSrc + " exists=" + $trExists + " session=" + $hookSessionId + " id=" + $toolUseId + " path=" + $transcriptPath)
    Resolve-PendingDetect -Root $g_pr -AuditLog $auditLog -PythonExe $pythonExe -EnginePy $enginePy -TranscriptPath $transcriptPath
    if ($transcriptPath -and $toolUseId) {
        $tExit = Get-TranscriptExitCode -TranscriptPath $transcriptPath -ToolUseId $toolUseId
        if ($null -ne $tExit) {
            $toolExitCode = $tExit
            $hasExit = $true
            $exitSource = "transcript"
            Add-NoBOMLog -Path $auditLog -Message ("$time [DETECT] exit_from_transcript=" + $tExit + " tool=" + $toolName)
            Update-DetectHealth -Root $g_pr -Mode "ok" -Note ""
        } else {
            # [整改 ③ 口径修正] 当轮取不到 = **预期**（时序竞态，交由下一轮补记）⇒ defer：
            #   留痕但不计失败、不武装 pending_notice（否则「DETECT 失败」变成狼来了）。
            Update-DetectHealth -Root $g_pr -Mode "defer" -Note ("DETECT 当轮未取到退出码（预期，待下一轮补记）：src=" + $probeSrc + " exists=" + $trExists + " id=" + $toolUseId)
        }
    } else {
        Update-DetectHealth -Root $g_pr -Mode "defer" -Note ("DETECT 当轮未取到退出码（无 transcript_path / tool_use_id，src=" + $probeSrc + "）")
    }
    if (-not $hasExit) {
        Add-NoBOMLog -Path $auditLog -Message ("$time [DETECT] exit_unknown tool=" + $toolName + " id=" + $toolUseId + " (transcript 未取到 ⇒ 退回错误记录形态判据)")
    }
    $shouldAnalyze = $false
    # [DGEN 2026-10-08 整改 ③-a] 设计退出码：判据返回值（有差异 / 有发现）不是执行者失误 ⇒
    #   不记 strike、不当"工具失败"（口径见本文件顶部 $script:DGEN_DESIGNED_EXIT）。
    #   实测病根：2026-10-08 00:45 / 01:00 / 01:11 连续三次跑验收命令（sync check / 别名护栏 /
    #   闸门+自检）被判 command_failure ×3 ⇒ 一二不过三全量阻断全部 Bash（连 echo 都进不去）。
    $designedExit = $false
    if ($hasExit -and $toolExitCode -ne 0 -and (Test-DesignedExit -Cmd $toolCmd -ExitCode ([int]$toolExitCode))) {
        $designedExit = $true
        $dc = ([string]$toolCmd)
        if ($dc.Length -gt 100) { $dc = $dc.Substring(0, 100) }
        Add-NoBOMLog -Path $auditLog -Message ("$time [DETECT] designed_exit tool=" + $toolName + " exit=" + $toolExitCode + " (判据返回值，不记 strike) cmd=" + $dc)
        Update-DesignedExit -Root $g_pr -ExitCode ([int]$toolExitCode) -Cmd $toolCmd
    }
    if ($hasExit -and $toolExitCode -ne 0 -and -not $designedExit) { $shouldAnalyze = $true }
    elseif (-not $hasExit -and ($errSource -eq "error_field" -or $errSource -eq "sniff")) { $shouldAnalyze = $true }
    # 非静默：判否也要留痕（防「检测器悄悄不干活」）
    if (-not $shouldAnalyze -and ($toolError -or $stderrSeen)) {
        Add-NoBOMLog -Path $auditLog -Message ("$time [DETECT-SKIP] tool=" + $toolName + " exit=" + $toolExitCode + " errSource=" + $errSource + " stderrSeen=" + $stderrSeen + " (exit!=0 硬门槛)")
    }
    # [2026-09-13 §0-C 计量口径修正] 「输出过大被截断」是体量事件，不是工具错误：
    # 实测 'Warning: truncated output (original token count: N)' 曾被计成 tool_error_Bash（累计 7 次），
    # 既污染 strikes/盲区统计，又误导守三归因。截断改由 _toolchain_pressure 分级处理（L2/L4）。
    # [ACC-OPS-031 2026-09-20] 截断豁免**不得吞掉真失败**（A/B F2 实证：exit=1 且带真实错误记录形态时，
    #   曾被 truncation-notice 静默丢弃）。真实退出码已知非 0 ⇒ 一律记录；仅"退出码未知"才按截断豁免。
    if ($shouldAnalyze -and ($truncNotice -or $toolError -match 'truncated output|original token count|output truncated|输出已截断') -and -not ($hasExit -and $toolExitCode -ne 0)) {
        Add-NoBOMLog -Path $auditLog -Message "$time [TRACKER] truncation-notice skip_record (0-C metering)"
        $shouldAnalyze = $false
    }
    # [ACC-OPS-025 2026-09-19] A-1 交付标记写成裸词时会被 PowerShell 当命令执行（非终止错误）：
    #   命令其余部分照跑、交付照完成，却会凭空记一条 tool_error_Bash（2026-09-18 实测 4 条，family=a1_deliver_pre）。
    #   这是**自家标记词**的噪音，不是真实失败 ⇒ 与 truncated 同口径豁免；正解是把标记写进注释（钩子只查命令文本含该词）。
    if ($shouldAnalyze -and $toolError -like "*A1_DELIVER_PRE*is not recognized*") {
        Add-NoBOMLog -Path $auditLog -Message "$time [TRACKER] a1-marker-as-command skip_record (ACC-OPS-025)"
        $shouldAnalyze = $false
    }
    # [ACC-OPS-090 2026-10-08] 「命令**未执行**」不是执行者失误 —— 两类信号，同一族：
    #   ① 平台安全策略拒绝（harness 侧）：`<cmd> ... rejected: blocked by policy`
    #      （取证：会话 jsonl 174 次 / 4 个会话，命令均为未执行的「枚举 → 管道删除」）；
    #   ② 迭进自身阻断（钩子侧）：`Command blocked by PreToolUse hook: …` —— 该提示由钩子返回、
    #      被平台当工具输出回灌 ⇒ 「被自己拦住」也记一条 command_failure ⇒ 计数不降
    #      ⇒ 解锁后立刻重新锁死（2026-10-08 12:27 / 12:37 / 12:38 实测三轮，其中一轮只是
    #      `Write-Output "alive"` 探针）—— 安全阀自带正反馈。
    #   与引擎侧 _not_executed_notice **同口径**：两处必须同时改（同 $script:DGEN_DESIGNED_EXIT 纪律）。
    #   防过度放宽（ACC-OPS-025 教训：读到含该词的数据 ≠ 命令失败）：
    #   ① 短语须落在**尾部 200** 且响应 ≤ 8000；② 短语须落在**头部 200**（正常输出不会以此开头）。
    if ($shouldAnalyze -and (-not $truncNotice)) {
        $neText = [string]$resp
        if ($neText) {
            $neTrim = $neText.Trim()
            if ($neTrim.Length -gt 200) { $neHead = $neTrim.Substring(0, 200) } else { $neHead = $neTrim }
            if ($neTrim.Length -gt 200) { $neTail = $neTrim.Substring($neTrim.Length - 200) } else { $neTail = $neTrim }
            $neKind = ""
            if (($neTrim.Length -le 8000) -and ($neTail -match 'rejected:\s*blocked by policy')) { $neKind = "platform_policy_reject" }
            if ((-not $neKind) -and ($neHead -match 'Command blocked by [^\r\n]{0,60}hook')) { $neKind = "dgen_self_block" }
            if ($neKind) {
                Add-NoBOMLog -Path $auditLog -Message ("$time [TRACKER] not-executed skip_record (ACC-OPS-090) kind=" + $neKind)
                $shouldAnalyze = $false
            }
        }
    }

    # [v1.3.1 S1-03] 只读/审计通道豁免：只读审计命令的失败不计 strike（防安全阀自锁）
    #   与 pre_tool 的 Test-DieginReadonlyExempt / engine 的 READONLY_EXEMPT_PATTERNS 同源同口径。
    $roExempt = Test-DieginReadonlyExempt $toolCmd
    if ($shouldAnalyze -and $externalAuditProbe) {
        Add-NoBOMLog -Path $auditLog -Message ("$time [DETECT] external_audit_mode_skip tool=" + $toolName + " exit=" + $toolExitCode)
        Add-DgenEvent -EventType "external_audit_mode" -Source "governor" -Target "codex.type=audit_log" -Severity "info" -Extra @{gate="post_tool"; tool=$toolName; exit_code=$toolExitCode; session_id=$hookSessionId}
        $shouldAnalyze = $false
    }
    if ($shouldAnalyze -and $roExempt -and $null -ne $toolExitCode -and $toolExitCode -ne 0) {
        Add-NoBOMLog -Path $auditLog -Message ("$time [DETECT] readonly_exempt tool=" + $toolName + " exit=" + $toolExitCode + " pat=" + $roExempt)
        Add-DgenEvent -EventType "audit_readonly_exit" -Source "governor" -Target "codex.type=audit_log" -Severity "info" -Extra @{gate="post_tool"; tool=$toolName; exit_code=$toolExitCode; pattern=$roExempt}
        $shouldAnalyze = $false
    }
    # Read-only collaboration is evidence, not a shell failure. Exempt it from
    # strike accounting in both immediate and late transcript resolution.
    $coordinationReadonly = Test-DieginCoordinationReadonly $toolName
    if ($shouldAnalyze -and $coordinationReadonly) {
        Add-NoBOMLog -Path $auditLog -Message ("$time [DETECT] coordination_readonly_exempt tool=" + $toolName + " exit=" + $toolExitCode)
        Add-DgenEvent -EventType "audit_readonly" -Source "governor" -Target "codex.type=audit_log" -Severity "info" -Extra @{gate="post_tool"; tool=$toolName; exit_code=$toolExitCode; pattern="coordination"}
        $shouldAnalyze = $false
    }
    if ($shouldAnalyze -and (Test-Path $pythonExe)) {
        $analyzeCtx = @{
            tool_name = if ($toolName) { $toolName } else { "unknown" }
            exit_code = $toolExitCode
            error = $toolError
            cmd = $toolCmd
        } | ConvertTo-Json -Compress
        $analyzeResult = $analyzeCtx | & $pythonExe $enginePy analyze 2>&1
        $analyzeText = ($analyzeResult | Out-String).Trim()
        $flat = $analyzeText.Replace("`n", " ").Replace("`r", "")
        Add-NoBOMLog -Path $auditLog -Message "$time [DETECT] tool=$toolName exit=$toolExitCode result=$flat"
        if ($analyzeText -match '"error"\s*:') {
            # v3.8 修复：条件倒挂（原 -notmatch 导致检测到错误反而跳过记录）
            # 现在：analyze 检测到错误（含 "error" 字段）→ 立即记录一二不过三 strike
            $errType = Get-DieginEvidenceErrorType $toolName
            if ($errType -eq "tool_error_coordination" -and $analyzeText -match '"error"\s*:\s*"tool_error_coordination"') {
                Add-NoBOMLog -Path $auditLog -Message "$time [TRACKER] analyze_owned type=$errType"
            } else {
                $errDetail = "exit=" + $toolExitCode
                if ($toolError) { $errDetail = $toolError }
                if ($errDetail.Length -gt 200) { $errDetail = $errDetail.Substring(0, 200) }
                $recErrCtx = @{
                    error_type = $errType
                    detail = $errDetail
                    severity = "high"
                    cmd = $toolCmd
                } | ConvertTo-Json -Compress
                $recErrResult = $recErrCtx | & $pythonExe $enginePy record_error 2>&1
                $flatRec = $recErrResult.Replace("`n", " ").Replace("`r", "")
                Add-NoBOMLog -Path $auditLog -Message "$time [TRACKER] record_error type=$errType result=$flatRec"
            }
        } else {
            Add-NoBOMLog -Path $auditLog -Message "$time [TRACKER] analyze no_error skip_record"
        }
        # 即时重检：analyze 后立即检查 strike 状态，如已达第2次则确保 override 已写入
        $strikesFile = Join-Path $g_pr "var\state\strikes_db.json"
        if (Test-Path $strikesFile) {
            try {
                $strikes = Get-Content $strikesFile -Raw -Encoding UTF8 | ConvertFrom-Json
                foreach ($etype in $strikes.PSObject.Properties) {
                    $count = $etype.Value.count
                    if ($count -ge 2) {
                        Add-NoBOMLog -Path $auditLog -Message "$time [TRACKER] RE-CHECK error_type=$($etype.Name) count=$count"
                    }
                }
            } catch {}
        }
    }
    # [DGEN 2026-10-08 整改 ③] 当轮取不到退出码 ⇒ 入 pending，交由下一次 post_tool 回扫补记（时序原因）
    # [ACC-OPS-117 2026-10-14] 会话型（后台）运行 ⇒ 本转录里**永远**不会有退出码：不入 pending
    #   （入则必然走到 tries 用尽、被记成假「真退化」）。留痕以便事后可诊断。
    $tracksExit = Test-ExitEvidenceTool -ToolName $toolName -Cmd $toolCmd
    if (-not $hasExit -and $toolUseId -and -not $bgSession -and -not $coordinationReadonly) {
        if ($tracksExit) {
            Add-PendingDetect -Root $g_pr -Id $toolUseId -Tool $toolName -Cmd $toolCmd -Analyzed $shouldAnalyze -Tpath $transcriptPath
        } else {
            Add-NoBOMLog -Path $auditLog -Message "$time [DETECT] pending_skip_no_exit_semantics tool=$toolName id=$toolUseId (非命令工具以 item_completed 结案)"
        }
    } elseif (-not $hasExit -and $toolUseId -and $coordinationReadonly) {
        Add-NoBOMLog -Path $auditLog -Message "$time [DETECT] coordination_pending_skip tool=$toolName id=$toolUseId"
    } elseif (-not $hasExit -and $toolUseId -and $bgSession) {
        Add-NoBOMLog -Path $auditLog -Message ("$time [DETECT] pending_skip_bgsession id=" + $toolUseId + " (会话型运行，退出码在本转录里不可得)")
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [TRACKER] analyze error=$($_.Exception.Message)"
}

# ============================================================
# [PERF-B 2026-08-19] post_tool_batch：单进程合并 6 动作
#   health + feedback_adopt(条件) + record_success(条件) + closure_close + shalou×2 + record_evidence
#   替代原 5 次独立 Python 进程启动（contract→health 双层 subprocess / feedback_adopt / record_success / closure_close / shalou+evidence）
# ============================================================
$batchCtx = @{}
$learnings = @()
$prioPatternId = ""
$prioReady = $false
try {
    # 1) 攻七遥测：工具成功只能记为隐式成功，不能等同用户明确采纳。
    $prioFile = Join-Path $stateDir "dgen_priority_pattern.json"
    # [ACC-OPS-045 2026-09-24] `-not $toolError` 会**连 sniff 来的"错误"一起算**。
    #   病根同 ACC-OPS-045 那条：sniff（错误记录形态）判的是**输出内容**特征，而输出内容可以是
    #   **被读到的数据** —— 读一份含报错文本的日志/源码/报告，就会把 $toolError 置上
    #   ⇒ 该次"工具确实成功了"却**不采纳 priority 推荐** ⇒ 攻七学得更少（用户 09-24 观察
    #   "攻七的作用弱了很多"，这是其中一个可解释的漏斗）。
    #   修法：退出码未知时，sniff 派生出的 $toolError **不作为失败证据**（与引擎侧同一口径）；
    #   结构化 error 字段（$errSource -eq "error_field"）与已知 exit!=0 仍然照旧拦住。
    $sniffOnlyErr = ($errSource -eq "sniff") -and (-not $hasExit)
    $prioReady = (Test-Path $prioFile) -and ((-not $toolError) -or $sniffOnlyErr) -and ($null -eq $toolExitCode -or $toolExitCode -eq 0)
    if ($prioReady) {
        $prioRec = Get-Content $prioFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($prioRec.pattern_id) { $prioPatternId = [string]$prioRec.pattern_id }
    }
    if ($prioPatternId) {
        $batchCtx.prio_pattern_id = $prioPatternId
        $batchCtx.implicit_success = $true
        $batchCtx.explicit_adopted = $false
    }

    # 2) 攻七：记录工具调用成功（v3.6.1 传递命令文本，实质化模式库）+ 预策·③ 三重判定意图上下文
    $intentSummary = ""
    $intentNegative = $null
    $resultText = ""
    try {
        $intentFile = Join-Path $stateDir "current_intent.json"
        if (Test-Path $intentFile) {
            $ii = Get-Content $intentFile -Raw -Encoding UTF8 | ConvertFrom-Json
            $iiAgeMin = 999
            try {
                $iiTs = [DateTime]::Parse([string]$ii.ts)
                $iiAgeMin = ((Get-Date) - $iiTs).TotalMinutes
            } catch {}
            if ($iiAgeMin -le 60) {
                $intentSummary = [string]$ii.intent_summary
                if ($null -ne $ii.user_negative) { $intentNegative = [bool]$ii.user_negative }
            }
        }
        if ($hookInput.tool_response) {
            $resultText = [string]$hookInput.tool_response
            if ($resultText.Length -gt 800) { $resultText = $resultText.Substring(0, 800) }
        }
    } catch {}
    # [DGEN 2026-10-08 整改 ③-a] 设计退出码也算"调用达成契约"：判据类命令以非零退出
    #   表达"有差异/有发现"，它**成功了**。若在这里判 false，攻七会把一条正常验收
    #   记成失败样本（用"世界的事实"污染"我的行为模式库"）。
    if ($null -ne $toolExitCode) {
        $toolOkFlag = ($toolExitCode -eq 0 -or $designedExit)
    } else {
        $toolOkFlag = ((-not $toolError) -or $sniffOnlyErr)
    }
    if ($toolName) {
        $batchCtx.tool_name = $toolName
        $batchCtx.method = $toolCmd
        $batchCtx.intent_summary = $intentSummary
        $batchCtx.result_text = $resultText
        if ($null -ne $intentNegative) { $batchCtx.user_negative = $intentNegative }
        $batchCtx.tool_ok = $toolOkFlag
        $batchCtx.error_type = $toolError
        $batchCtx.tool_exit_code = $toolExitCode
    }

    # 3) 止观门：post_tool 封存本次工具调用（[CLOSURE] 配对 + archive 增长 + learnings 打包）
    $closureId = "post_tool_" + $toolName + "_" + (Get-Date -Format "yyyyMMddHHmmssfff")
    $closeSummary = "tool=" + $toolName + " exit=" + $toolExitCode
    $learnings = @()
    $learnings += ("tool=" + $toolName)
    $learnings += ("exit=" + $toolExitCode)
    if ($toolError) {
        $lkErr = $toolError
        if ($lkErr.Length -gt 150) { $lkErr = $lkErr.Substring(0, 150) }
        $learnings += ("error: " + $lkErr)
    }
    # 定稿第八章：执行轨迹只读快照（阻断记录/工具调用序列/裁决日志摘要）→ 供守三应急复盘只读访问
    $snapBlock = @()
    if ($analyzeText -match '"error"') {
        $sb = "tool=" + $toolName + " exit=" + $toolExitCode
        if ($toolError) { $sb += " err=" + $toolError }
        if ($sb.Length -gt 500) { $sb = $sb.Substring(0, 500) }
        $snapBlock += $sb
    }
    $snapSeq = @()
    if ($toolName) {
        $sq = $toolName
        if ($toolCmd) { $sq += ": " + $toolCmd }
        if ($sq.Length -gt 500) { $sq = $sq.Substring(0, 500) }
        $snapSeq += $sq
    }
    $snapArb = "exit=" + $toolExitCode + " decision=" + $decision + " matched=" + $matched
    if ($toolError) { $snapArb += " error=" + $toolError }
    if ($snapArb.Length -gt 2000) { $snapArb = $snapArb.Substring(0, 2000) }
    $batchCtx.closure = @{
        item_id = $closureId
        summary = $closeSummary
        learnings = $learnings
        snapshot = @{
            block_records = $snapBlock
            tool_call_sequence = $snapSeq
            arbitration_log = $snapArb
        }
    }

    # 4) Shalou 语义记忆写入 + 去伪存真证据裁决（并入 batch；引擎内 save_chat 同步 codex/raw_chat 双空间）
    $batchCtx.shalou_post_text = "tool=$toolName decision=$decision matched=$matched snippet=$cmdSnippet"
    if ($batchCtx.shalou_post_text.Length -gt 500) { $batchCtx.shalou_post_text = $batchCtx.shalou_post_text.Substring(0, 500) }
    $chatText = "tool=$toolName cmd=$toolCmd exit=$toolExitCode"
    if ($chatText.Length -gt 450) { $chatText = $chatText.Substring(0, 450) }
    $batchCtx.shalou_raw_chat_text = $chatText
    $batchCtx.evidence = @{
        rule_id = if ($toolName) { $toolName } else { "unknown" }
        verdict = if ($toolExitCode -eq 0 -or $toolExitCode -eq $null) { "pass" } else { "fail" }
        reason = "tool=$toolName exit=$toolExitCode"
        source = "post_tool"
        detail = $toolCmd
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [PERF-B] batch_ctx_error=$($_.Exception.Message)"
}

# 单进程聚合调用（替代原 5 次进程启动；stdin JSON 无损传递中文）
if (Test-Path $pythonExe) {
    try {
        $batchJson = $batchCtx | ConvertTo-Json -Compress -Depth 8
        $batchOut = (($batchJson | & $pythonExe $enginePy post_tool_batch 2>&1) | Out-String).Trim()
        $batchObj = $null
        try { $batchObj = $batchOut | ConvertFrom-Json } catch {}
        if ($batchObj) {
            # health → DGEN 状态（active_rules）
            if ($batchObj.health) { $activeRules = [string]$batchObj.health.active_rules }
            # [ACC-OPS-056] 学到真值即写共享快照（post_tool 是另一处真值来源）
            Write-RulesSnapshot -Rules $activeRules -Source "post_tool"
            # 攻七记录回写
            if ($batchObj.record_success) {
                if ($batchObj.record_success.action -eq "saved") {
                    Add-NoBOMLog -Path $auditLog -Message "$time 攻七 post_tool tool=$toolName pattern_saved"
                }
                $rsFlat = ($batchObj.record_success | ConvertTo-Json -Compress).Replace("`n", " ").Replace("`r", "")
                if ($rsFlat.Length -gt 200) { $rsFlat = $rsFlat.Substring(0, 200) }
                Add-NoBOMLog -Path $auditLog -Message "$time 攻七 post_tool tool=$toolName sandwich=$rsFlat"
            }
            # 反馈闭环回写
            if ($batchObj.feedback_adopt) {
                $adoptFlat = ($batchObj.feedback_adopt | ConvertTo-Json -Compress).Replace("`n", " ").Replace("`r", "")
                if ($adoptFlat.Length -gt 150) { $adoptFlat = $adoptFlat.Substring(0, 150) }
                Add-NoBOMLog -Path $auditLog -Message "$time [FEEDBACK-ADOPT] auto_adopt pattern=$prioPatternId result=$adoptFlat"
            }
            # 止观封存回写
            if ($batchObj.closure) {
                $flatClose = ($batchObj.closure | ConvertTo-Json -Compress).Replace("`n", " ").Replace("`r", "")
                Add-NoBOMLog -Path $auditLog -Message "$time [CLOSURE] post_tool close id=$closureId learnings=$($learnings.Count) result=$flatClose"
            }
        } else {
            Add-NoBOMLog -Path $auditLog -Message "$time [PERF-B] batch_parse_fail out=$batchOut"
        }
        # 采纳完成后删除 priority 文件（保持原语义：满足条件即删）
        if ($prioReady) {
            try { if (Test-Path $prioFile) { [System.IO.File]::Delete($prioFile) } } catch {}
        }
    } catch {
        Add-NoBOMLog -Path $auditLog -Message "$time [PERF-B] batch_error=$($_.Exception.Message)"
    }
}

# DGEN 标志状态升级：allowed -> verified（置于 batch 之后，复用其返回的 active_rules）
if (Test-Path $markerFile) {
    try {
        $m = Get-Content $markerFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($m.status -eq "allowed") {
            $verified = @{status="verified";turn_id=$m.turn_id;ts=(Get-Date -Format "o")}
            [System.IO.File]::WriteAllText($markerFile, ($verified | ConvertTo-Json -Compress), $script:utf8NoBOM)
            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-MARKER] UPGRADED allowed_to_verified"
            if ([string]::IsNullOrEmpty($activeRules) -or $activeRules -eq "?") {
                $snapR2 = Read-RulesSnapshot
                if (-not [string]::IsNullOrEmpty($snapR2)) { $activeRules = $snapR2 }
            }
            Write-DGENStatusFile -Status "VERIFIED" -Rules $activeRules -Decision "allow" -Matched "0"
            # [B方案] 验证闭环完成：标记生命周期 verified（回复含标记 → 工具链执行完毕）
            try {
                $vRec = @{ts=(Get-Date -Format "o");tool="post_tool";has_marker=$true;status="verified";decision="allow"}
                [System.IO.File]::WriteAllText((Join-Path $stateDir "dgen_verify_result.json"), ($vRec | ConvertTo-Json -Compress), $script:utf8NoBOM)
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-VERIFY] verified_marker_cycle_complete"
            } catch {
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-VERIFY] UPGRADE_RECORD_ERROR $($_.Exception.Message)"
            }
        }
    } catch {
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:DGEN-MARKER] UPGRADE_ERROR $($_.Exception.Message)"
    }
}
try {
    $reviewCounterFile = Join-Path $stateDir "post_review_counter.txt"
    $reviewCount = Read-ThrottledCounter -Path $reviewCounterFile
    $reviewCount++
    Write-AtomicFile -Path $reviewCounterFile -Content "$reviewCount"
    $isSuccess = ($toolExitCode -eq 0 -or $toolExitCode -eq $null)
    if ($reviewCount -ge 5 -and $isSuccess -and (Test-Path $pythonExe)) {
        Write-AtomicFile -Path $reviewCounterFile -Content "0"
        $reviewToolName = "unknown"
        if ($toolName) { $reviewToolName = $toolName }
        $reviewCtx = @{
            task_type = "post_tool_review"
            tool_name = $reviewToolName
            cmd = $toolCmd
        } | ConvertTo-Json -Compress
        $reviewResult = @{status="completed"; tool=$toolName; exit_code=$toolExitCode} | ConvertTo-Json -Compress
        # v3.6.1: 经临时文件传 JSON（Windows argv/管道对长 JSON+中文+引号会损坏）
        $reviewTmp = Join-Path $env:TEMP ("diegin_review_" + [System.Guid]::NewGuid().ToString("N") + ".json")
        [System.IO.File]::WriteAllText($reviewTmp, (@($reviewCtx, $reviewResult) | ConvertTo-Json -Compress -Depth 6), $script:utf8NoBOM)
        $rv = & $pythonExe $enginePy review ("@" + $reviewTmp) 2>&1
        if (Test-Path $reviewTmp) { Remove-Item -LiteralPath $reviewTmp -Force -ErrorAction SilentlyContinue }
        $rvText = ($rv | Out-String).Trim()
        Add-NoBOMLog -Path $auditLog -Message "$time v3.6 post_review triggered tool=$toolName result=$rvText"
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time v3.6 post_review error=$($_.Exception.Message)"
}

# Shalou 语义记忆写入与证据裁决已并入 post_tool_batch（见上方 batch 段）

exit 0
