# [DGEN] dgen-hook-verify — 钩子注入健康体检
#   1) PostCompact 是否真实触发（区分隔离探针 vs 真实压缩）
#   2) 行动时刻记忆在 UserPromptSubmit 的投递判定（含 skip_* 归因）
#   3) CODEX-DS 直联：KeySync-Bridge strip-proxy 已废弃，不做 400 检查
#   4) hooks.json 注册 + config.toml 信任状态
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File .\dgen-hook-verify.ps1 [-Minutes 30]
param([int]$Minutes = 30, [string]$CodexHome = "")

$ErrorActionPreference = 'Continue'
$scriptCodexHome = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
if ($CodexHome) {
    $codexHome = $CodexHome
} elseif ($env:CODEX_HOME -and (Test-Path (Join-Path $env:CODEX_HOME 'diegin\var\logs\diegin_audit.log'))) {
    $codexHome = $env:CODEX_HOME
} else {
    # 便携版在独立 PowerShell 中通常没有 CODEX_HOME；以脚本自身位置为准。
    $codexHome = $scriptCodexHome
}
$dieginRoot = Join-Path $codexHome 'diegin'
$auditDir   = Join-Path $dieginRoot 'var\logs'
$auditLog   = Join-Path $auditDir 'diegin_audit.log'
# [2026-09-13] 原此处硬编码个人路径回退，但其值与上一行 Join-Path 推导完全相同（重复），删除。

$since = (Get-Date).AddMinutes(-1 * $Minutes)
function Emit { param([string]$Tag,[string]$Msg,[string]$Color='Gray') Write-Host ("  [" + $Tag + "] " + $Msg) -ForegroundColor $Color }
function CountOf { param($Lines,[string]$Pat) @($Lines | Where-Object { $_.Line -match $Pat }).Count }
function Get-AuditWindowLines {
    param([object[]]$LogFiles,[datetime]$Since,[string]$Pattern)
    $rows = @()
    foreach ($file in @($LogFiles)) {
        foreach ($hit in @(Select-String -LiteralPath $file.FullName -Pattern $Pattern -ErrorAction SilentlyContinue)) {
            if ($hit.Line -match '^(?<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})') {
                try {
                    $stamp = [datetime]::ParseExact(
                        $matches['ts'], 'yyyy-MM-dd HH:mm:ss.fff', $null)
                    if ($stamp -ge $Since) { $rows += $hit }
                } catch {}
            }
        }
    }
    return @($rows | Sort-Object { $_.Line.Substring(0, 23) })
}
$script:VerifyFailures = 0

Write-Host ("=== DGEN Hook Verify ===  (window: last " + $Minutes + " min, since " + $since.ToString('yyyy-MM-dd HH:mm:ss') + ")") -ForegroundColor Cyan
Write-Host ("  codex home: " + $codexHome)
Write-Host ("  audit: " + $auditLog)
Write-Host ""

if (-not (Test-Path -LiteralPath $auditLog)) {
    Write-Host ("  [ERROR] audit log not found: " + $auditLog) -ForegroundColor Red
    Write-Host "  [HINT] 显式传 -CodexHome 或设置正确的 CODEX_HOME；不得把缺失日志当 PENDING。" -ForegroundColor Yellow
    exit 2
}
$auditFiles = @(Get-ChildItem -LiteralPath $auditDir -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match '^diegin_audit\.log(?:\.\d+)?$' } |
    Sort-Object Name)
if ($auditFiles.Count -eq 0) {
    $auditFiles = @(Get-Item -LiteralPath $auditLog)
}
if ($auditFiles.Count -gt 1) {
    Write-Host ("  rotated: " + ($auditFiles.Count - 1) + " 个轮转日志一并取证")
}

# ---- 1) PostCompact ----
$pcAll   = @(Get-AuditWindowLines -LogFiles $auditFiles -Since $since -Pattern '\[HOOK:PostCompact\]')
$pcFired = @($pcAll | Where-Object { $_.Line -match 'FIRED' })
$pcReal  = @($pcFired | Where-Object { $_.Line -notmatch 'session=probe' })
Write-Host "-- 1) PostCompact 触发 --" -ForegroundColor White
if ($pcAll.Count -eq 0) {
    Emit 'PENDING' "审计时间窗内没有 [HOOK:PostCompact] 记录（含轮转日志）" 'Yellow'
    Emit 'ACTION'  "先重启一次 Codex 让 hooks.json 重载，再触发一次压缩（自动或手动 /compact）" 'Yellow'
} else {
    Emit 'SEEN' ("记录 " + $pcAll.Count + " 条；FIRED " + $pcFired.Count + " 条；其中真实压缩 " + $pcReal.Count + " 条") $(if ($pcReal.Count -gt 0) { 'Green' } else { 'Yellow' })
    $pcAll | Select-Object -Last 4 | ForEach-Object { Write-Host ("      " + $_.Line) -ForegroundColor DarkGray }
}
Write-Host ""

# ---- 2) 行动记忆投递 ----
Write-Host "-- 2) 行动时刻记忆投递（UserPromptSubmit） --" -ForegroundColor White
$am = @(Get-AuditWindowLines -LogFiles $auditFiles -Since $since -Pattern '\[HOOK:ACTION-MEMORY\]\[pre_reply\]')
if ($am.Count -eq 0) {
    Emit 'PENDING' "尚无 pre_reply 记录 -> 该会话未在 UserPromptSubmit 上跑过此特征" 'Yellow'
} else {
    Emit 'STAT' ("deliver=" + (CountOf $am ' deliver ') + " skip_seen=" + (CountOf $am 'skip_seen') +
                 " redeliver_window=" + (CountOf $am 'redeliver_window') + " skip_stale=" + (CountOf $am 'skip_stale') +
                 " session_mismatch=" + (CountOf $am 'skip_session_mismatch') + " no_file=" + (CountOf $am 'skip_no_file') +
                 " no_inject=" + (CountOf $am 'skip_no_inject') + " no_key=" + (CountOf $am 'skip_no_key')) 'Green'
    $am | Select-Object -Last 6 | ForEach-Object { Write-Host ("      " + $_.Line) -ForegroundColor DarkGray }
    if ((CountOf $am 'skip_session_mismatch') -gt 0 -and (CountOf $am ' deliver ') -eq 0) {
        Emit 'HINT' "只有 mismatch：说明 pre_tool 最近一次命中的会话不是当前会话（多会话共用同一 CODEX_HOME 时正常）" 'Yellow'
    }
}
Write-Host ""

# ---- 3) 废弃通道说明 ----
Write-Host "-- 3) 孤儿 400（已废弃通道） --" -ForegroundColor White
Emit 'N/A' "CODEX-DS 直联；KeySync-Bridge strip-proxy.log 已废弃，本项按设计不适用" 'Green'
Write-Host ""

# ---- 4) 便携 UI 八事件注册与信任 ----
Write-Host "-- 4) 便携 UI 八事件注册与信任 --" -ForegroundColor White
$requiredEvents = @("SessionStart", "PreToolUse", "UserPromptSubmit", "PostToolUse", "PostCompact", "SubagentStart", "SubagentStop", "Stop")
$canonicalHooks = Join-Path $dieginRoot "config\hooks.ui.json"
$hooksJson = Join-Path $codexHome "hooks.json"
function Get-UiHookSignature {
    param($Document)
    if ($null -eq $Document -or $null -eq $Document.hooks) { return "" }
    $rows = @()
    foreach ($eventProp in @($Document.hooks.PSObject.Properties | Sort-Object Name)) {
        foreach ($group in @($eventProp.Value)) {
            foreach ($hook in @($group.hooks)) {
                $rows += ($eventProp.Name + "|" + [string]$group.matcher + "|" +
                          [string]$hook.type + "|" + [string]$hook.timeout + "|" +
                          [string]$hook.command + "|" + [string]$hook.statusMessage)
            }
        }
    }
    return ($rows -join "`n")
}

function Get-DgenLiveMatches {
    param(
        [object[]]$LiveHooks,
        [string]$WireName,
        [string[]]$ExpectedCommands
    )
    # hooks/list includes unrelated plugin hooks on the same lifecycle event.
    # Count only the exact user-hook command registered by DGEN's UI contract.
    return @($LiveHooks | Where-Object {
        ([string]$_.eventName -eq $WireName) -and
        ([string]$_.source -eq 'user') -and
        ($ExpectedCommands -contains [string]$_.command)
    })
}

function Get-CodexLiveHooks {
    param([string]$CodexHome)
    $codexExe = Join-Path (Split-Path $CodexHome -Parent) 'OpenAI.Codex\app\resources\codex.exe'
    if (-not (Test-Path -LiteralPath $codexExe)) {
        throw "codex.exe not found: $codexExe"
    }
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $codexExe
    $psi.Arguments = 'app-server --stdio'
    $psi.WorkingDirectory = Split-Path $CodexHome -Parent
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.EnvironmentVariables['CODEX_HOME'] = $CodexHome
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    if (-not $proc.Start()) { throw 'app-server failed to start' }
    try {
        $utf8 = New-Object System.Text.UTF8Encoding($false)
        $initLine = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"clientInfo":{"name":"dgen-hook-verify","version":"1.0"}}}' + "`n"
        $initBytes = $utf8.GetBytes($initLine)
        $proc.StandardInput.BaseStream.Write($initBytes, 0, $initBytes.Length)
        $proc.StandardInput.BaseStream.Flush()
        $initResp = $null
        for ($i = 0; $i -lt 30; $i++) {
            $task = $proc.StandardOutput.ReadLineAsync()
            if (-not $task.Wait(20000)) { throw 'app-server initialize timeout' }
            $line = $task.Result
            if ($null -eq $line) { break }
            try {
                $obj = $line | ConvertFrom-Json
                if ($obj.id -eq 1) { $initResp = $obj; break }
            } catch {}
        }
        if (-not $initResp) { throw 'app-server initialize response missing' }
        $initializedLine = '{"jsonrpc":"2.0","method":"initialized","params":{}}' + "`n"
        $initializedBytes = $utf8.GetBytes($initializedLine)
        $proc.StandardInput.BaseStream.Write($initializedBytes, 0, $initializedBytes.Length)
        $payload = @{
            jsonrpc = '2.0'
            id = 2
            method = 'hooks/list'
            params = @{ cwds = @((Split-Path $CodexHome -Parent)) }
        } | ConvertTo-Json -Depth 6 -Compress
        $payloadLine = $payload + "`n"
        $payloadBytes = $utf8.GetBytes($payloadLine)
        $proc.StandardInput.BaseStream.Write($payloadBytes, 0, $payloadBytes.Length)
        $proc.StandardInput.BaseStream.Flush()
        for ($i = 0; $i -lt 90; $i++) {
            $task = $proc.StandardOutput.ReadLineAsync()
            if (-not $task.Wait(20000)) { throw 'app-server hooks/list timeout' }
            $line = $task.Result
            if ($null -eq $line) { break }
            try {
                $obj = $line | ConvertFrom-Json
                if ($obj.id -eq 2) {
                    if ($obj.error) { throw ("hooks/list error: " + ($obj.error | ConvertTo-Json -Compress)) }
                    return @($obj.result.data | ForEach-Object { $_.hooks })
                }
            } catch {
                if ($_.Exception.Message -like 'hooks/list error:*') { throw }
            }
        }
        throw 'app-server hooks/list response missing'
    } finally {
        try { $proc.StandardInput.BaseStream.Close() } catch {}
        try {
            if (-not $proc.WaitForExit(3000)) { $proc.Kill() }
        } catch {}
        $proc.Dispose()
    }
}
if (-not (Test-Path -LiteralPath $canonicalHooks)) {
    Emit 'FAIL' "缺少便携 UI 钩子契约: $canonicalHooks" 'Red'
    $script:VerifyFailures++
} elseif (-not (Test-Path -LiteralPath $hooksJson)) {
    Emit 'FAIL' "缺少 CODEX_HOME/hooks.json: $hooksJson" 'Red'
    $script:VerifyFailures++
} else {
    try {
        $canonicalDoc = [IO.File]::ReadAllText($canonicalHooks, [Text.Encoding]::UTF8) | ConvertFrom-Json
        $uiDoc = [IO.File]::ReadAllText($hooksJson, [Text.Encoding]::UTF8) | ConvertFrom-Json
        $events = @($uiDoc.hooks.PSObject.Properties.Name)
        $missingEvents = @($requiredEvents | Where-Object { $events -notcontains $_ })
        if ($missingEvents.Count -gt 0) {
            Emit 'FAIL' ("UI 缺事件: " + ($missingEvents -join ",")) 'Red'
            $script:VerifyFailures++
        } else {
            Emit 'OK' ("八事件齐全: " + ($requiredEvents -join ",")) 'Green'
        }
        if ((Get-UiHookSignature $canonicalDoc) -ne (Get-UiHookSignature $uiDoc)) {
            Emit 'FAIL' "CODEX_HOME/hooks.json 与 config/hooks.ui.json 不一致" 'Red'
            $script:VerifyFailures++
        } else {
            Emit 'OK' "UI 注册与便携契约一致" 'Green'
        }
        $scriptPaths = @()
        foreach ($event in $requiredEvents) {
            foreach ($group in @($uiDoc.hooks.$event)) {
                foreach ($hook in @($group.hooks)) {
                    if ([string]$hook.command -match '"([^"]+\.ps1)"') { $scriptPaths += $Matches[1] }
                }
            }
        }
        $missingScripts = @($scriptPaths | Where-Object { -not (Test-Path -LiteralPath $_) })
        if ($missingScripts.Count -gt 0) {
            Emit 'FAIL' ("脚本不存在: " + ($missingScripts -join ",")) 'Red'
            $script:VerifyFailures++
        } else {
            Emit 'OK' ("八个脚本路径均存在 (" + $scriptPaths.Count + "/8)") 'Green'
        }
    } catch {
        Emit 'FAIL' ("UI 钩子 JSON 不可解析: " + $_.Exception.Message) 'Red'
        $script:VerifyFailures++
    }
}
try {
    $liveHooks = @(Get-CodexLiveHooks -CodexHome $codexHome)
    if ($liveHooks.Count -eq 0) { throw 'hooks/list returned zero hooks' }
    $eventMap = @{
        SessionStart = 'sessionStart'; PreToolUse = 'preToolUse'
        UserPromptSubmit = 'userPromptSubmit'; PostToolUse = 'postToolUse'
        PostCompact = 'postCompact'; SubagentStart = 'subagentStart'
        SubagentStop = 'subagentStop'; Stop = 'stop'
    }
    $badTrust = 0
    foreach ($event in $requiredEvents) {
        $wireName = $eventMap[$event]
        $expectedCommands = @(
            foreach ($group in @($uiDoc.hooks.$event)) {
                foreach ($hook in @($group.hooks)) {
                    $command = [string]$hook.command
                    if ($command -match '(?i)\\diegin\\hooks\\') {
                        $command
                    }
                }
            }
        )
        if ($expectedCommands.Count -eq 0) {
            Emit 'LIVE-FAIL' ($event + " UI 契约缺少 DGEN 命令") 'Red'
            $script:VerifyFailures++
            $badTrust++
            continue
        }
        $matches = @(Get-DgenLiveMatches -LiveHooks $liveHooks -WireName $wireName -ExpectedCommands $expectedCommands)
        if ($matches.Count -ne $expectedCommands.Count) {
            Emit 'LIVE-FAIL' ($event + " DGEN hooks/list 匹配数=" + $matches.Count + "/" + $expectedCommands.Count) 'Red'
            $script:VerifyFailures++
            $badTrust++
        } elseif ([string]$matches[0].trustStatus -ne 'trusted' -or -not [bool]$matches[0].enabled) {
            Emit 'TRUST-FAIL' ($event + " trustStatus=" + [string]$matches[0].trustStatus + " enabled=" + [string]$matches[0].enabled) 'Red'
            $script:VerifyFailures++
            $badTrust++
        }
    }
    if ($badTrust -eq 0) {
        Emit 'LIVE-TRUST' "hooks/list：八事件均为 trusted + enabled" 'Green'
    }
} catch {
    Emit 'FAIL' ("hooks/list 不可判: " + $_.Exception.Message) 'Red'
    $script:VerifyFailures++
}
Write-Host ""

Write-Host "=== 判定 ===" -ForegroundColor Cyan
if ($pcReal.Count -eq 0) { Write-Host "  PostCompact：未验证真实压缩（隔离探针不算）" -ForegroundColor Yellow }
else { Write-Host "  PostCompact：已随真实压缩触发" -ForegroundColor Green }
if ((CountOf $am ' deliver ') -gt 0) { Write-Host "  行动时刻记忆：已在回合边界成功投递" -ForegroundColor Green }
else { Write-Host "  行动时刻记忆：本窗口无成功投递（看上面 skip_* 归因）" -ForegroundColor Yellow }
Write-Host "  注入位置：PreToolUse 禁注入 / UserPromptSubmit 主力 / PostToolUse 未实杀" -ForegroundColor DarkGray
Write-Host "  契约依据：references/钩子事件契约与注入位置矩阵_2026-09-13.md" -ForegroundColor DarkGray
if ($script:VerifyFailures -gt 0) {
    Write-Host ("  注册/信任：FAIL（" + $script:VerifyFailures + " 项）") -ForegroundColor Red
    exit 1
}
Write-Host "  注册/信任：OK" -ForegroundColor Green
