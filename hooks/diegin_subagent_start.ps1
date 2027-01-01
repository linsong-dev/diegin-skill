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
$stateDir=Join-Path $g_pr "var\state"
$auditLog=Join-Path $g_pr "var\logs\diegin_audit.log"
$time=Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"

$hookInput=$null
$agentId=""
$agentType=""
$parentSessionId=""
$turnId=""
try {
    $raw=[System.IO.StreamReader]::new([System.Console]::OpenStandardInput()).ReadToEnd()
    if($raw){$hookInput=$raw|ConvertFrom-Json}
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SubagentStart] INPUT_PARSE_ERROR=$($_.Exception.Message)"
}
if($hookInput){
    $agentId=[string]$hookInput.agent_id
    $agentType=[string]$hookInput.agent_type
    $parentSessionId=[string]$hookInput.session_id
    $turnId=[string]$hookInput.turn_id
}

$round=0
try {
    $p=Join-Path $stateDir "self_mirror.json"
    if(Test-Path -LiteralPath $p){$round=[int](([System.IO.File]::ReadAllText($p,$script:utf8NoBOM)|ConvertFrom-Json).round)}
} catch {}
$rules="?"
try {
    $p=Join-Path $stateDir "dgen_rules_snapshot.json"
    if(Test-Path -LiteralPath $p){$rules=[string](([System.IO.File]::ReadAllText($p,$script:utf8NoBOM)|ConvertFrom-Json).active_rules)}
} catch {}
if(-not $rules){$rules="?"}

$context=@"
[DGEN] 子会话已由 SubagentStart 自动挂载。round=$round rules=$rules agent_id=$agentId agent_type=$agentType
执行约束：
1. 命令与脚本一律使用 PowerShell；禁止 bash/sh/zsh/fish/WSL。
2. 运行判据使用轮次、检查点、条数、状态门或显式命令，不以自然时间替代。
3. 命令结果必须核对真实退出码与输出；不得把未执行、读取失败或缺失证据当作成功。
4. 仅修改任务明确授权的范围；源码变更只落在源码库，不擅改运行配置、受保护状态或凭据。
5. 完成时必须报告实际验证、证据文件、失败项与仍存在的风险，不得用测试自证代替独立判据。
6. 最终回复必须以 [DGEN] 开头；SubagentStop 会核验该标记。
"@

Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SubagentStart] FIRED agent_id=$agentId agent_type=$agentType session=$parentSessionId turn=$turnId round=$round rules=$rules"
$out=[ordered]@{
    hookSpecificOutput=[ordered]@{
        hookEventName="SubagentStart"
        additionalContext=$context
    }
} | ConvertTo-Json -Depth 5 -Compress
Write-Output $out
exit 0
