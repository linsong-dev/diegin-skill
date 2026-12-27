$script:utf8NoBOM = [System.Text.UTF8Encoding]::new($false)
try { $OutputEncoding = $script:utf8NoBOM } catch {}
try { [Console]::OutputEncoding = $script:utf8NoBOM } catch {}

function Add-NoBOMLog {
    param([string]$Path,[string]$Message)
    $ts=Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"
    $d=Split-Path $Path -Parent
    if($d -and -not(Test-Path -LiteralPath $d)){New-Item -ItemType Directory -Force -Path $d | Out-Null}
    $mtx = New-Object System.Threading.Mutex($false, "Global\DieginLogMutex")
    $mtx.WaitOne(5000) | Out-Null
    try {
        [System.IO.File]::AppendAllText($Path,"$ts $Message`r`n",$script:utf8NoBOM)
    } finally {
        $mtx.ReleaseMutex()
    }
}

$g_pr=Split-Path -Parent (Split-Path -Parent $PSCommandPath)
$auditLog=Join-Path $g_pr "var\logs\diegin_audit.log"
$time=Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"

$hookInput=$null
try {
    $raw=[System.IO.StreamReader]::new([System.Console]::OpenStandardInput()).ReadToEnd()
    if($raw){$hookInput=$raw|ConvertFrom-Json}
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SubagentStop] INPUT_PARSE_ERROR=$($_.Exception.Message)"
}

$agentId=""
$agentType=""
$parentSessionId=""
$lastMessage=""
$stopHookActive=$false
if($hookInput){
    $agentId=[string]$hookInput.agent_id
    $agentType=[string]$hookInput.agent_type
    $parentSessionId=[string]$hookInput.session_id
    $lastMessage=[string]$hookInput.last_assistant_message
    $stopHookActive=[bool]$hookInput.stop_hook_active
}

$markerRequired=(-not [string]::IsNullOrWhiteSpace($lastMessage))
$hasMarker=$false
if($markerRequired){$hasMarker=$lastMessage.TrimStart().StartsWith("[DGEN]")}
$messageLen=$lastMessage.Length

if($markerRequired -and -not $hasMarker -and -not $stopHookActive){
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SubagentStop] BLOCK_MARKER agent_id=$agentId agent_type=$agentType session=$parentSessionId len=$messageLen"
    $out=[ordered]@{
        decision="block"
        reason="子会话结束回复缺少行首 [DGEN] 标记。请先补齐实际结果、验证证据、失败项与剩余风险，再以 [DGEN] 开头结束。"
        suppressOutput=$true
    } | ConvertTo-Json -Depth 5 -Compress
} else {
    $mode="allow"
    if($markerRequired -and -not $hasMarker -and $stopHookActive){$mode="allow_stop_active"}
    elseif(-not $markerRequired){$mode="allow_no_message"}
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SubagentStop] $mode agent_id=$agentId agent_type=$agentType session=$parentSessionId len=$messageLen marker=$hasMarker stop_active=$stopHookActive"
    $out=[ordered]@{
        continue=$true
        suppressOutput=$true
    } | ConvertTo-Json -Depth 5 -Compress
}
Write-Output $out
exit 0
