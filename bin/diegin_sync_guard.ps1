# DGEN 同步守卫（每日）：巡检 → 发现分叉即自动收敛 → 复检 → 告警留痕
# 由迭进单点调度调用：engine/diegin_cron.py 的 `sync_guard` 任务（原为独立计划任务 DGEN-Sync-Guard-Daily，2026-09-15 注销）。
# 编码 UTF8 BOM + 纯 CRLF（PS5.1 中文要求）。
# 设计：把"人是否记得跑同步"这个唯一剩余变量消除 —— 分叉若出现，最迟 1 天内自愈并留痕。
# [2026-09-15 事故] 必须在任何嵌套调用之前净化 PSModulePath：
# 本脚本常由 python（非 PowerShell 父进程）启动，会继承 PowerShell 7 的模块路径；
# Windows PowerShell 5.1 会误加载 PS7 版 Microsoft.PowerShell.Utility 而失败 ⇒ Get-FileHash 消失
# ⇒ sync.ps1 的哈希比对参照集为空 ⇒ **逐树报 OK（空集假绿）** ⇒ 本守卫会恒报 CLEAN、分叉永不告警。
$env:PSModulePath = (@(
    (Join-Path $env:USERPROFILE 'Documents\WindowsPowerShell\Modules'),
    (Join-Path $env:ProgramFiles 'WindowsPowerShell\Modules'),
    (Join-Path $env:SystemRoot 'system32\WindowsPowerShell\v1.0\Modules')
) | Where-Object { Test-Path $_ }) -join ';'
$ErrorActionPreference = 'Continue'
if (-not $env:CODEX_HOME) {
    $candidate = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
    if ((Split-Path $candidate -Leaf) -ne '.codex') {
        throw 'CODEX_HOME is required outside the portable runtime tree'
    }
    $env:CODEX_HOME = $candidate
}
$portableRoot = Split-Path $env:CODEX_HOME -Parent
$devRoot = $env:DGEN_DEV_ROOT
if (-not $devRoot) { $devRoot = $env:DEV_ROOT }
if (-not $devRoot) { $devRoot = Join-Path (Split-Path $portableRoot -Parent) '开发' }
$src = $env:DGEN_SRC_ROOT
if (-not $src) { $src = Join-Path $devRoot '本地源码库\Diegin' }
$sync = Join-Path $src 'sync.ps1'
$logDir = Join-Path $devRoot '备份\sync_guard'
if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
$log = Join-Path $logDir ('guard_{0}.log' -f (Get-Date -Format 'yyyyMM'))
$status = Join-Path $logDir 'last_status.txt'
function Write-Log { param([string]$m)
    Add-Content -LiteralPath $log -Value ("[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m) -Encoding UTF8 }
function Invoke-Dgen { param([string]$act)
    Push-Location $src
    try { return (& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $sync $act 2>&1 | Out-String) }
    finally { Pop-Location } }
function Count-Diff { param([string]$o) return ([regex]::Matches($o, '(?m)^\s*\[!\]')).Count }

Write-Log "=== guard start ==="
$check1 = Invoke-Dgen 'check'
$d1 = Count-Diff $check1
Write-Log ("check#1 diffs=" + $d1)
if ($d1 -gt 0) {
    foreach ($l in ($check1 -split "`n" | Where-Object { $_ -match '^\s*\[!\]' })) { Write-Log ("  diff: " + $l.Trim()) }
    Invoke-Dgen 'sync-rules' | Out-Null
    Invoke-Dgen 'sync-refs'  | Out-Null
    # [2026-09-15] 自愈集合必须与 check 的闸门集合一致：原先只补 rules/refs/cache，
    # 而 engine/config/hooks/bin 只有 ENG-Sync 会写 ⇒ 那三类漂移永远不会被自愈。
    Invoke-Dgen 'sync-skill' | Out-Null
    Invoke-Dgen 'sync-hooks' | Out-Null   # 钩子以运行版为作者（rt→src），须先于 sync-eng
    Invoke-Dgen 'sync-eng'   | Out-Null
    Invoke-Dgen 'sync-cache' | Out-Null
    $check2 = Invoke-Dgen 'check'
    $d2 = Count-Diff $check2
    Write-Log ("auto-heal done; check#2 diffs=" + $d2)
    if ($d2 -gt 0) {
        Write-Log "!! 自动收敛后仍有差异 —— 需人工介入（可能存在非收敛型分叉）"
        foreach ($l in ($check2 -split "`n" | Where-Object { $_ -match '^\s*\[!\]' })) { Write-Log ("  remain: " + $l.Trim()) }
        ($(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "  HEAL_FAILED  remaining=" + $d2) | Set-Content -LiteralPath $status -Encoding UTF8
    } else {
        ($(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "  AUTO_HEALED  was=" + $d1) | Set-Content -LiteralPath $status -Encoding UTF8
    }
} else {
    ($(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "  CLEAN") | Set-Content -LiteralPath $status -Encoding UTF8
}
Write-Log "=== guard end ==="
