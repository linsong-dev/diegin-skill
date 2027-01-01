$script:utf8NoBOM = [System.Text.UTF8Encoding]::new($false)
# [2026-08-09] 中文传输加固：PS5.1 默认 $OutputEncoding=ASCII/控制台GBK 会破坏管道中文
# → 强制 UTF-8，保证 PS->Python stdin / Python stdout->PS 均无损（防 prompt 入库乱码、pre_reply JSON 解析失败）
try { $OutputEncoding = $script:utf8NoBOM } catch {}
try { [Console]::OutputEncoding = $script:utf8NoBOM } catch {}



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





function Read-PhaseState {

    if(-not(Test-Path $g_sf)){return $null}

    try{$r=[System.IO.File]::ReadAllText($g_sf,$script:utf8NoBOM);return($r|ConvertFrom-Json)}catch{}return $null

}



function Get-CurrentPhaseSummary {

    param($State)

    if(-not $State -or -not $State.phases){return ""}

    $names=$State.phases.PSObject.Properties | ForEach-Object{$_.Name} | Where-Object{$_ -ne "stop_verification"}

    return (($names | ForEach-Object{"$_=$($State.phases.$_.status)"}) -join " | ")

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



$g_pr=Split-Path -Parent (Split-Path -Parent $PSCommandPath)

$g_sf=Join-Path $g_pr "var\state\phase_state.json"

# 引擎调用路径
$pythonExe = $env:DGEN_PYTHON; if (-not $pythonExe) { $pythonExe = Join-Path $g_pr "bin\.venv\Scripts\python.exe"; if (-not (Test-Path $pythonExe)) { $pythonExe = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" } }
$enginePy = Join-Path $g_pr "engine\call_diegin.py"

$auditLog=Join-Path $g_pr "var\logs\diegin_audit.log"

$time=Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"

# Stop 载荷只读取一次，用于把验证记录绑定到同一 Episode。
$hookInput = $null
$hookSessionId = ""
$hookTurnId = ""
try {
    $hookRaw = [System.IO.StreamReader]::new([System.Console]::OpenStandardInput()).ReadToEnd()
    if ($hookRaw) {
        $hookInput = $hookRaw | ConvertFrom-Json
        if ($hookInput.session_id) { $hookSessionId = [string]$hookInput.session_id }
        if (-not $hookSessionId -and $hookInput.thread_id) { $hookSessionId = [string]$hookInput.thread_id }
        if ($hookInput.turn_id) { $hookTurnId = [string]$hookInput.turn_id }
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:Stop] INPUT_PARSE_ERROR=$($_.Exception.Message)"
}

$stableSessionId = $env:CODEX_THREAD_ID
if (-not $stableSessionId) { $stableSessionId = $env:CODEX_SESSION_ID }
if (-not $stableSessionId) { $stableSessionId = $hookSessionId }
if ($stableSessionId) { $hookSessionId = [string]$stableSessionId }

function Invoke-DieginEpisodeValidation {
    # sync.ps1 owns deployment; this gate owns runtime finalization.
    $pending = Join-Path $g_pr "var\state\dgen_validation_pending.json"
    $marker = Join-Path $g_pr "var\state\dgen_validation_wire_error.json"
    if (Test-Path -LiteralPath $marker) {
        try {
            $wire = Get-Content -LiteralPath $marker -Raw -Encoding UTF8 | ConvertFrom-Json
            if (-not $hookSessionId -or -not $wire.session_id -or [string]$wire.session_id -eq $hookSessionId) {
                return [PSCustomObject]@{
                    status = "failed"
                    delivery = "blocked"
                    validation_id = ""
                    failure_reason = "validation_mark_error: $($wire.reason)"
                }
            }
        } catch {
            return [PSCustomObject]@{
                status = "failed"
                delivery = "blocked"
                validation_id = ""
                failure_reason = "validation_wire_state_unreadable"
            }
        }
    }
    if (-not (Test-Path -LiteralPath $pending)) {
        return [PSCustomObject]@{status="none";delivery="normal";validation_id="";failure_reason=""}
    }
    $validator = Join-Path $g_pr "engine\change_validation.py"
    if (-not (Test-Path -LiteralPath $validator) -or -not (Test-Path -LiteralPath $pythonExe)) {
        return [PSCustomObject]@{
            status = "failed"
            delivery = "blocked"
            validation_id = ""
            failure_reason = "validation_runtime_missing"
        }
    }
    $payload = @{
        session_id = $hookSessionId
        turn_id = $hookTurnId
        payload = $hookInput
    } | ConvertTo-Json -Depth 20 -Compress
    try {
        $raw = ($payload | & $pythonExe $validator finalize --session-id $hookSessionId --turn-id $hookTurnId 2>&1 | Out-String).Trim()
        $result = $null
        try { $result = $raw | ConvertFrom-Json } catch {
            $jsonLine = ($raw -split "`r?`n" | Where-Object { $_.TrimStart().StartsWith("{") } | Select-Object -Last 1)
            if ($jsonLine) { $result = $jsonLine | ConvertFrom-Json }
        }
        if (-not $result) {
            return [PSCustomObject]@{
                status = "failed"
                delivery = "blocked"
                validation_id = ""
                failure_reason = ("validation_output_unparseable: " + $raw.Substring(0, [Math]::Min(300, $raw.Length)))
            }
        }
        if ($result.status -eq "passed") {
            if (Test-Path -LiteralPath $marker) { Remove-Item -LiteralPath $marker -Force }
            Add-NoBOMLog -Path $auditLog -Message "$time [B1-CHANGE] finalized episode=$($result.episode_id) validation=$($result.validation_id) binding=$($result.binding_kind) state=$($result.state_hash)"
        } elseif ($result.status -eq "failed") {
            Add-NoBOMLog -Path $auditLog -Message "$time [B1-CHANGE] BLOCKED episode=$($result.episode_id) validation=$($result.validation_id) binding=$($result.binding_kind) reason=$($result.failure_reason)"
        }
        return $result
    } catch {
        return [PSCustomObject]@{
            status = "failed"
            delivery = "blocked"
            validation_id = ""
            failure_reason = "validation_invocation_error: $($_.Exception.Message)"
        }
    }
}

$episodeValidation = Invoke-DieginEpisodeValidation



$state=Read-PhaseState

$integrity="NO_STATE"

if($state -and $state.phases){

    $integrity="OK"

    $bad=@()

    $state.phases.PSObject.Properties|ForEach-Object{if($_.Value.status -in @("stalled","error")){$bad+=$_.Name}}

    if($bad.Count -gt 0){$integrity="STALLED:$($bad -join ',')"}

}



$summary=""

$summary=Get-CurrentPhaseSummary -State $state

if($episodeValidation.status -eq "failed"){
    $integrity = "VALIDATION_FAILED"
    $summary = "validation=failed | " + $summary
} elseif($episodeValidation.status -eq "passed"){
    $summary = "validation=passed:$($episodeValidation.validation_id) | " + $summary
}


if($integrity -eq "VALIDATION_FAILED"){

    $failureDetail = [string]$episodeValidation.failure_reason
    if($failureDetail -eq "episode_identity_missing"){
        $failureDetail = "episode_identity_missing（既无 task_id，也无完整 session_id/turn_id）"
    }
    $reason = "代码变更验证失败，Episode 不得以正常状态交付: " + $failureDetail

    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:Stop] VALIDATION_FAILED | $reason"

    Write-PhaseState -Phase "stop_verification" -Status "validation_failed" -Data @{
        integrity=$integrity
        summary=$summary
        validation_id=$episodeValidation.validation_id
        failure_reason=$episodeValidation.failure_reason
    }

    @{decision="block";reason=$reason} | ConvertTo-Json -Compress

    exit 0

}elseif($integrity -eq "NO_STATE" -or -not $state){

    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:Stop] CLEAN_NO_TASK"

}elseif($integrity -like "STALLED*"){

    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:Stop] STALLED integrity=$integrity | $summary"

    Write-PhaseState -Phase "stop_verification" -Status "stalled" -Data @{integrity=$integrity;summary=$summary}

}else{

    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:Stop] VERIFIED | $summary"

    Write-PhaseState -Phase "stop_verification" -Status "verified" -Data @{integrity=$integrity;summary=$summary}

}

# ── 恒常门：会话结束挂起最近任务（保活可恢复，写侧接线） ──
try {
    if (Test-Path $pythonExe) {
        $constancySession = $env:CODEX_THREAD_ID
        if (-not $constancySession) { $constancySession = $env:CODEX_SESSION_ID }
        if (-not $constancySession) { $constancySession = $hookSessionId }
        $constancyOut = & $pythonExe $enginePy constancy_suspend_latest $constancySession 2>&1 | Out-String
        $constancyOut = $constancyOut.Trim()
        if ($constancyOut) { Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:Stop] CONSTANCY $constancyOut" }
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:Stop] CONSTANCY-ERROR $($_.Exception.Message)"
}



# ── 🧹 日志库自动清理（当 >200MB 时删 7 天前的 TRACE） ──

$logDb = "$env:USERPROFILE\.codex\logs_2.sqlite"

if (Test-Path $logDb) {

    $dbSize = (Get-Item $logDb).Length

    if ($dbSize -gt 200MB) {

        $cleanScript = @"

import sqlite3, os, sys

sys.stdout.reconfigure(encoding="utf-8")

db = r"$logDb"

try:

    before = os.path.getsize(db)

    conn = sqlite3.connect(db, timeout=30000)

    deleted = conn.execute("DELETE FROM logs WHERE level='TRACE' AND ts < strftime('%s','now','-7 day')").rowcount

    conn.execute("VACUUM")

    conn.close()

    after = os.path.getsize(db)

    saved = (before - after) // (1024*1024)

    print(f"OK deleted={deleted} saved={saved}MB")

except Exception as e:

    print(f"SKIP {e}")

"@

        $tmpFile = Join-Path $env:TEMP "clean_logs_$([Guid]::NewGuid().ToString('N')).py"

        [System.IO.File]::WriteAllText($tmpFile, $cleanScript, $script:utf8NoBOM)

        $pythonExe = $env:DGEN_PYTHON; if (-not $pythonExe) { $pythonExe = Join-Path $g_pr "bin\.venv\Scripts\python.exe"; if (-not (Test-Path $pythonExe)) { $pythonExe = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" } }

        if (Test-Path $pythonExe) {

            $cleanResult = & $pythonExe $tmpFile 2>&1

            Add-NoBOMLog -Path $auditLog -Message "$time 🧹 log_cleanup db=$(($dbSize/1MB -as [int]))MB result=$cleanResult"

        }

        if (Test-Path $tmpFile) { Remove-Item $tmpFile -Force }

    } elseif ($dbSize -gt 100MB) {

        Add-NoBOMLog -Path $auditLog -Message "$time 🧹 log_cleanup db=$(($dbSize/1MB -as [int]))MB under_threshold"

    }

}


# 去伪存真·硬地板: 将阶段状态传给引擎规则匹配
$phaseJson = ""
if (Test-Path $g_sf) {
    try { $phaseJson = [System.IO.File]::ReadAllText($g_sf, $script:utf8NoBOM) } catch {}
}
if ($phaseJson -and (Test-Path $pythonExe)) {
    try {
        # [M1 契约通道 v1.0] Stop → 统一信封 → contract.py（stop + phase_state 硬地板检查）
        $contractPy = Join-Path $g_pr "engine\contract.py"
        $dgEnv = [ordered]@{
            contract="1.0"
            event="stop"
            ts=(Get-Date -Format "o")
            context=@{ platform="codex"; hook="Stop"; phase_state=$phaseJson }
        }
        $envJson = $dgEnv | ConvertTo-Json -Compress -Depth 6
        $engineResult = $envJson | & $pythonExe $contractPy 2>&1
        $engineDecision = $engineResult | ConvertFrom-Json
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:Stop] HARD_FLOOR_CHECK decision=$($engineDecision.decision) matched=$($engineDecision.matched_count)"
        if ($engineDecision.decision -eq "block") {
            Write-PhaseState -Phase "stop_verification" -Status "hard_floor_blocked" -Data @{engine_decision=$engineDecision.decision;reason=$engineDecision.reason}
            # 硬地板阻断是正常机制，不作为 strike 记录（已修复）
            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:Stop] HARD_FLOOR_BLOCK (expected, no strike)"
        }
    } catch {
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:Stop] HARD_FLOOR_ERROR $_"
    }
}
# ---- Shalou 语义记忆写入（Stop事件） ----
# ensure engineDecision exists, default to 'no_check'
if (-not $engineDecision) { $engineDecision = @{decision='no_check'} }
$shalouBridge = Join-Path $g_pr "engine\shalou_bridge.py"
if (Test-Path $shalouBridge) {
    $shalouText = "phase=stop priority=stop hardFloor=" + $engineDecision.decision + " phaseJson=" + [System.Convert]::ToBoolean($phaseJson -ne "")
    if ($shalouText.Length -gt 500) { $shalouText = $shalouText.Substring(0, 500) }
    $null = & $pythonExe $shalouBridge record stop $shalouText 2>&1
}

# ---- [P0-2 2026-10-04 全去时间化 · G1 入口固化] 到期 JOB 惰性执行已迁出 Stop ----
# 原 W3-2 挂在 Stop；按规范 §5.7，触发点必须是 SessionStart / UserPromptSubmit（计轮事件）。
# Stop 是回合收尾、不推进轮次 ⇒ 此处不再触发调度（判据④：收尾日志不再出现调度批次标记）。
# 现行挂载：diegin_session_start.ps1 与 diegin_pre_reply.ps1。
