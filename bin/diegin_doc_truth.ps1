# DGEN 文档唯一真源校验（薄包装 · 2026-10-06 W2）
# 本体：%DEV_ROOT%\文档\真源校验.py ｜ 判据：三份 v1.3.4 真源（迭进=唯一开发真源；沙漏/手册=真源引用）；结构不变量，不内置指纹
# 调用方：engine/diegin_cron.py 的 doc_truth 任务；engine/diegin_gate.py 的 G1·doc_truth_consistent；
#         engine/diegin_self_check.py 的 doc_truth_consistent。
# 编码 UTF8 BOM + 纯 CRLF（PS5.1 中文要求）。
#
# 为什么是"薄包装"而不是把校验器复制进仓：本任务要治的病就是「同一份内容存在多个会被当权威的副本」。
#   复制校验器 = 亲手制造第二个真源，与病根同构。故这里**只转发**；判据实体只留那一份。
#
# 退出码口径（与手册 §10 闸门纪律 3 / §11.1 一致）：
#   0 = 一致 ｜ 1 = 漂移 / 未登记副本 ｜ 2 = 不可判（缺依赖，**不得当绿**）
$ErrorActionPreference = 'Continue'

# 净化 PSModulePath（同 bin\diegin_sync_guard.ps1 的 2026-09-15 事故纪律）：
#   由 python 等非 PowerShell 父进程启动 PS5.1 时会继承 PS7 的模块路径 ⇒ 误加载 PS7 版
#   Microsoft.PowerShell.Utility 而失败。此处只留 WindowsPowerShell 系路径。
$env:PSModulePath = (@(
    (Join-Path $env:USERPROFILE 'Documents\WindowsPowerShell\Modules'),
    (Join-Path $env:ProgramFiles 'WindowsPowerShell\Modules'),
    (Join-Path $env:SystemRoot 'system32\WindowsPowerShell\v1.0\Modules')
) | Where-Object { Test-Path $_ }) -join ';'

$devRoot = $env:DGEN_DEV_ROOT
if (-not $devRoot) { $devRoot = $env:DEV_ROOT }
if (-not $devRoot) {
    $codexHome = $env:CODEX_HOME
    if (-not $codexHome) {
        $codexHome = Join-Path $PSScriptRoot '..\..'
    }
    $devRoot = Join-Path (Split-Path (Split-Path $codexHome -Parent) -Parent) '开发'
}
$checker = Join-Path $devRoot '文档\真源校验.py'

if (-not (Test-Path -LiteralPath $checker)) {
    Write-Output ('[DOC-TRUTH] 不可判：校验器本体不在本机 => ' + $checker)
    exit 2
}

# 解释器：优先本目录自带 venv（随仓分发），回退 PATH。候选必须**自证**是 Python 3 ——
#   "看起来像 python" 不算证明（同手册"不猜"纪律）。
function Resolve-Python {
    $cands = @($env:DGEN_PYTHON, $env:PYTHON_EXE,
               (Join-Path $PSScriptRoot '.venv\Scripts\python.exe'),
               'python.exe', 'py.exe')
    foreach ($c in $cands) {
        if (-not $c) { continue }
        if ($c -match '\\') { if (-not (Test-Path -LiteralPath $c)) { continue } }
        else { if (-not (Get-Command $c -ErrorAction SilentlyContinue)) { continue } }
        $v = & $c -c 'import sys; print(sys.version_info[0])' 2>$null
        if ($LASTEXITCODE -eq 0 -and ("$v".Trim() -eq '3')) { return $c }
    }
    return $null
}

$py = Resolve-Python
if (-not $py) {
    Write-Output '[DOC-TRUTH] 不可判：找不到可用的 Python 3 解释器'
    exit 2
}

# 校验器以 UTF-8 输出；PS5.1 默认按控制台代码页解码会花屏 ⇒ 显式对齐（失败不影响判定）。
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }
try { $OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

$out = & $py $checker 2>&1
$rc = $LASTEXITCODE
foreach ($line in $out) { Write-Output $line }
Write-Output ('[DOC-TRUTH] rc=' + $rc)
exit $rc
