# 确保交付件可打开.ps1 · 通用版（2026-09-12 由 legacy 硬编码版升级）  UTF8-BOM
# 为什么需要（实测三次复发，非推测）：
#   Codex 桌面 UI 里 Markdown 链接 [名](outputs/xxx.md) 是**相对会话 cwd** 解析的。
#   交付件真实位置 = <本次会话交付目录>；若会话 cwd 漂移到上层（如 projectless-tasks），
#   cwd 下没有 outputs ⇒ 点链接打不开（右栏空白）。
#   2026-09-05 按"相对路径"修过一次 → 09-11 复发 → 09-12 复发（根因：会话 cwd 漂移）。
#   ⇒ 修「写法」不等于修「环境」：凡"上次修过又复发"的故障，先查环境漂移。
# 作用：在指定工作区根下建立 outputs 目录联接 → 本次交付目录。幂等；**绝不删除/覆盖真实文件**。
# 用法：
#   powershell -NoProfile -ExecutionPolicy Bypass -File 确保交付件可打开.ps1 -DeliveryDir "E:\...\dgen-xxxx\outputs"
#   powershell -NoProfile -ExecutionPolicy Bypass -File 确保交付件可打开.ps1          # 默认取 cwd 下唯一的 outputs 候选
param([string]$DeliveryDir = "", [string]$WorkspaceRoot = "", [string]$ProbeFile = "")
$ErrorActionPreference = 'Stop'

if (-not $DeliveryDir) { throw "必须指定 -DeliveryDir（本次交付目录的绝对路径）" }
if (-not (Test-Path -LiteralPath $DeliveryDir)) { throw "交付目录不存在：$DeliveryDir" }
$real = (Get-Item -LiteralPath $DeliveryDir -Force).FullName
if (-not $WorkspaceRoot -or $WorkspaceRoot.Trim() -eq "") { $WorkspaceRoot = (Get-Location).Path }
$link = Join-Path $WorkspaceRoot "outputs"

if ($real -eq $link) { Write-Output "本目录自带 outputs，无需联接。"; exit 0 }
# [2026-09-14 09:2x 防自引用·实测] 若「工作区根」就是交付目录本身(或在其内部), 建联会落在交付目录里,
# 形成 outputs\outputs -> outputs 的**自引用联接** ⇒ 任何递归扫描都会 outputs/outputs/outputs/... 爆炸
# (实测 2026-09-12 14:16 已生成过一份, 直至 09-14 收归时才发现)。此处直接退出, 绝不建联/改指向。
if ($WorkspaceRoot.TrimEnd('\') -eq $real -or $WorkspaceRoot.TrimEnd('\').StartsWith($real + '\')) {
  Write-Output ("跳过：工作区根与交付目录相同或在其内部，建联会形成自引用：{0}" -f $WorkspaceRoot)
  exit 0
}


if (Test-Path -LiteralPath $link) {
  $it = Get-Item -LiteralPath $link -Force
  if (-not $it.LinkType) {
    Write-Output ("注意：{0} 是真实目录（非联接），**未触碰**。" -f $link); exit 0
  }
  $tgt = @($it.Target)[0]
  if ($tgt -and (Test-Path -LiteralPath $tgt)) {
    if ($real -eq (Get-Item -LiteralPath $tgt -Force).FullName) {
      Write-Output ("已就绪：{0} -> {1}" -f $link, $tgt)
    } else {
      # ★ 跨会话防误伤（原文）：联接指向别的会话交付目录 -> 默认只报告，不擅自改（改了会破坏那个会话）。
      # ★★ 2026-09-14 加固（实测卡死）：原判定只看「目标目录是否存在」⇒ 只要联接被指到**任何**
      #   存在的目录，就永远报 MISMATCH 并 exit 2，交付链**永久卡死**（实证：联接被改指到文档目录后，
      #   交易轨所有 [名](outputs/x.md) 全部打不开，且自愈门每次都 exit 2 却不修复）。
      #   现改为**证据判定**：若本次要交付的那个文件（-ProbeFile）**穿不过现有联接**
      #   （即 <link>\<文件名> 不存在），说明这条联接服务不了本次交付 —— 那就改指到 -DeliveryDir；
      #   反之（旧联接也能解析到同名文件）保持原样，绝不擅动。
      $canServe = $false
      if ($ProbeFile) {
        $pn = Split-Path -Leaf $ProbeFile
        if ($pn -and (Test-Path -LiteralPath (Join-Path $link $pn))) { $canServe = $true }
      } else {
        # 未给探针时保守处理：旧目标里若有同名 .md 可能服务得了，仍只报告不改
        $canServe = $true
      }
      if ($canServe) {
        Write-Output ("⚠ 联接已存在但指向【其它目录】：{0} -> {1}" -f $link, $tgt)
        Write-Output ("  本次需要的目标：{0}" -f $real)
        Write-Output  "  处置：若确认旧联接已无会话在用，请人工删除后再跑本脚本；本脚本不自动改指向。"
        exit 2
      }
      $tgt0 = $tgt
      [System.IO.Directory]::Delete($link, $false)   # 只删重解析点, 不动目标内容
      New-Item -ItemType Junction -Path $link -Target $real | Out-Null
      Write-Output ("已改指（原联接 {0} 解析不到本次交付件）：{1} -> {2}" -f $tgt0, $link, $real)
    }
  } else {
    cmd /c rmdir "$link" | Out-Null
    New-Item -ItemType Junction -Path $link -Target $real | Out-Null
    Write-Output ("断链联接已重建：{0} -> {1}" -f $link, $real)
  }
} else {
  New-Item -ItemType Junction -Path $link -Target $real | Out-Null
  Write-Output ("已建立：{0} -> {1}" -f $link, $real)
}

# 收尾自检：用相对路径真实解析一次（至少一个 .md）
$probe = Get-ChildItem -LiteralPath $link -Filter *.md -EA 0 | Select-Object -First 1
if ($probe) {
  $rel = "outputs/" + $probe.Name
  if (Test-Path -LiteralPath (Join-Path $WorkspaceRoot $rel)) { Write-Output ("自检通过：{0} 可解析。" -f $rel) }
  else { Write-Output "自检未通过：请人工检查。" }
} else { Write-Output "目录已就绪（暂无 .md 可自检）。" }