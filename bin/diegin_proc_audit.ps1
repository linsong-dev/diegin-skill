# DGEN 进程卫生审计（迭进缺失的 OS 层治理过程）
# ── 2026-09-15 事故与整改 ──────────────────────────────────────────────
# 事故：初版回收逻辑用 `$WHITELIST -contains $_.Name` 匹配保护名单，而名单写的是 'explorer'/'winlogon'
#       而进程名是 'explorer.exe'/'winlogon.exe' ⇒ **匹配全部失败**，导致误杀 winlogon.exe 与 explorer.exe，
#       连带 csrss/dwm 会话被重置（表现为 shell 报 0xC0000142）。系统靠 Windows 自身关键进程保护自动重启恢复。
# 根因：① 白名单匹配方式错误（未归一化名字）；② 没有**不可回收的硬黑名单**；③ 默认就允许回收，缺少"先看后动"。
# 调度：迭进单点调度 engine/diegin_cron.py 的 `proc_audit` 任务调用，**不传 -Reap**（即默认只审计）。
# 整改：① 名字归一化（去 .exe、小写）+ 硬黑名单双重拦截；② **默认只审计，不回收**；
#       回收必须显式传 `-Reap`，且回收前打印计划、逐条复核黑名单；③ 记录每次判定与跳过原因。
param([switch]$Reap)
$ErrorActionPreference = 'Continue'
$devRoot = $env:DGEN_DEV_ROOT
if (-not $devRoot) { $devRoot = $env:DEV_ROOT }
if (-not $devRoot) {
    $codexHome = $env:CODEX_HOME
    if (-not $codexHome) {
        $codexHome = Join-Path $PSScriptRoot '..\..'
    }
    $devRoot = Join-Path (Split-Path (Split-Path $codexHome -Parent) -Parent) '开发'
}
$logDir = Join-Path $devRoot '备份\proc_audit'
if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
$log = Join-Path $logDir ('proc_{0}.log' -f (Get-Date -Format 'yyyyMM'))
function Write-Log { param([string]$m)
    Add-Content -LiteralPath $log -Value ("[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m) -Encoding UTF8 }
function Get-NormName { param([string]$n) return ($n -replace '\.exe$','').ToLowerInvariant() }

# 【不可回收】硬黑名单：系统关键/桌面外壳/安全/本机在用软件，任何情况下都不回收
$HARD_BLOCK = @('csrss','winlogon','wininit','services','lsass','smss','explorer','svchost','system',
    'registry','dwm','fontdrvhost','ctfmon','conhost','wmiprvse','audiodg','spoolsv','taskhostw',
    'runtimebroker','startmenuexperiencehost','textinputhost','shellexperiencehost','searchindexer',
    'searchhost','sihost','taskhost','dllhost','lsaiso','securityhealthservice','sgrmbroker',
    'tc','tdxw','tdxclaw','tim','chatgpt','codex','wechat','bifrost-http','presentmonservice',
    'noderepl','node_repl','explorer.exe','powershell','pwsh','cmd','node','python','pythonw')
# 【需人工确认】非系统但非本迭进用途的进程，只报告不回收
$REPORT_ONLY = @('chrome','msedge','firefox','excel','winword','powerpnt','outlook','wps','et','notepad')

$all = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
$live = @{}; foreach ($x in $all) { $live[[int]$x.ProcessId] = $true }
$ports = @{}
try { foreach ($c in (Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue)) { $ports[[int]$c.OwningProcess] = $true } } catch {}

$orphans = @(); $dupGroups = @()
foreach ($x in $all) {
    if ($x.ProcessId -eq $PID) { continue }
    $isOrphan = (-not $live.ContainsKey([int]$x.ParentProcessId)) -and ($x.ParentProcessId -ne 0)
    $ageH = ((Get-Date) - $x.CreationDate).TotalHours
    if ($isOrphan -and $ageH -gt 24 -and -not $ports.ContainsKey([int]$x.ProcessId)) {
        $orphans += [pscustomobject]@{ PID=$x.ProcessId; Name=$x.Name; AgeH=[math]::Round($ageH,1); MB=[math]::Round($x.WorkingSetSize/1MB,0); Cmd=$x.CommandLine }
    }
}
$byKey = @{}
foreach ($x in $all) {
    if (-not $x.CommandLine) { continue }
    $k = ($x.CommandLine -replace '[\\/][^\\/ ]+\.(mjs|js|exe|dll)', '').Trim() + '|' + $x.Name
    if (-not $byKey.ContainsKey($k)) { $byKey[$k] = New-Object System.Collections.ArrayList }
    [void]$byKey[$k].Add($x)
}
foreach ($k in $byKey.Keys) {
    $g = $byKey[$k]
    if ($g.Count -ge 4) { $dupGroups += [pscustomobject]@{ Count=$g.Count; Name=$g[0].Name; MB=[math]::Round(($g|Measure-Object WorkingSetSize -Sum).Sum/1MB,0); Sample=$g[0].CommandLine } }
}

$total = $all.Count
$memGB = [math]::Round(($all | Measure-Object WorkingSetSize -Sum).Sum/1GB, 2)
Write-Log ("=== proc audit (Reap=" + [bool]$Reap + ") === 进程总数=$total 总内存=${memGB}GB")
Write-Log ("孤儿(父亡/活>24h/不占端口) = " + $orphans.Count)
foreach ($o in $orphans) { Write-Log ("  ORPHAN PID={0} {1} 龄{2}h {3}MB :: {4}" -f $o.PID,$o.Name,$o.AgeH,$o.MB,(($o.Cmd -replace '\s+',' ').Substring(0,[Math]::Min(110,($o.Cmd -replace '\s+',' ').Length)))) }
Write-Log ("重复实例组(>=4) = " + $dupGroups.Count)
foreach ($d in $dupGroups) { Write-Log ("  DUP x{0} {1} 共{2}MB :: {3}" -f $d.Count,$d.Name,$d.MB,(($d.Sample -replace '\s+',' ').Substring(0,[Math]::Min(100,($d.Sample -replace '\s+',' ').Length)))) }

$reaped = 0; $blocked = 0; $reportOnly = 0
foreach ($o in $orphans) {
    $norm = Get-NormName $o.Name
    if ($HARD_BLOCK -contains $norm) { Write-Log ("  HARD-BLOCK PID=" + $o.PID + " " + $o.Name + " (不可回收)"); $blocked++; continue }
    if ($REPORT_ONLY -contains $norm) { Write-Log ("  REPORT-ONLY PID=" + $o.PID + " " + $o.Name + " (仅报告)"); $reportOnly++; continue }
    if ($ports.ContainsKey([int]$o.PID)) { Write-Log ("  SKIP(占端口) PID=" + $o.PID + " " + $o.Name); $blocked++; continue }
    if (-not $Reap) { Write-Log ("  CANDIDATE PID=" + $o.PID + " " + $o.Name + " (未回收：需显式 -Reap)"); continue }
    Stop-Process -Id $o.PID -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 300
    $gone = -not (Get-CimInstance Win32_Process -Filter ("ProcessId=" + $o.PID) -ErrorAction SilentlyContinue)
    Write-Log ("  REAP PID={0} {1} 龄{2}h 成功={3}" -f $o.PID,$o.Name,$o.AgeH,$gone)
    if ($gone) { $reaped++ }
}
$st = "AUDIT  orphans=$($orphans.Count) hard-blocked=$blocked report-only=$reportOnly reaped=$reaped"
if (-not $Reap -and $orphans.Count -gt 0) { $st += "  (默认不回收，需 -Reap)" }
($(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "  " + $st + "  procs=$total  mem=${memGB}GB") | Set-Content -LiteralPath (Join-Path $logDir 'last_status.txt') -Encoding UTF8
Write-Log "=== proc audit end ==="
