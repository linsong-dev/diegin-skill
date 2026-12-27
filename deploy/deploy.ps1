# 迭进·DGEN — AI 全域常驻自我迭代进化系统 一键部署脚本
# 用法: powershell -ExecutionPolicy Bypass -File deploy.ps1
# 注意：本脚本使用 Write-NoBOM 安全写入，不产生 BOM

$ErrorActionPreference = "Stop"

# ── 内置 NoBOM 安全写入函数（不依赖外部模块） ──
$script:utf8NoBOM = [System.Text.UTF8Encoding]::new($false)
function Write-NoBOM { param([string]$Path, [string]$Content) [System.IO.File]::WriteAllText($Path, $Content, $script:utf8NoBOM) }
function Write-NoBOMJson { param([string]$Path, $Object, [int]$Depth=10) $j = $Object | ConvertTo-Json -Depth $Depth; [System.IO.File]::WriteAllText($Path, $j, $script:utf8NoBOM) }
function Test-BOM { param([string]$Path) if (-not (Test-Path $Path)) { return $false }; $b = [System.IO.File]::ReadAllBytes($Path); return ($b.Length -ge 3 -and $b[0] -eq 239 -and $b[1] -eq 187 -and $b[2] -eq 191) }

function Write-Step {
    param([string]$Msg, [string]$Status = "INFO")
    $colors = @{INFO="White"; OK="Green"; WARN="Yellow"; ERR="Red"; STEP="Cyan"}
    Write-Host ("[{0}] {1}" -f @{INFO=".."; OK="OK"; WARN="!!"; ERR="XX"; STEP=">>"}[$Status], $Msg) -ForegroundColor $colors[$Status]
}

Write-Host "============================================" -ForegroundColor Cyan
Write-Host "  迭进·DGEN 一键部署" -ForegroundColor Cyan
Write-Host "  全域常驻 - AI 不可绕过 - 自我进化" -ForegroundColor Cyan
Write-Host "============================================" -ForegroundColor Cyan

# ── 1. 路径检测 ──
Write-Step "阶段 1/7: 检测环境路径" "STEP"
$srcRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
# Portable-aware: prefer CODEX_HOME, fallback to USERPROFILE\.codex
if ($env:CODEX_HOME) { $codexHome = $env:CODEX_HOME } else { $codexHome = "$env:USERPROFILE\.codex" }
$runtimeRoot = "$codexHome\diegin"
# Portable-aware: agents dir is sibling of .codex in portable mode
if ($env:CODEX_HOME) { $portableRoot = Split-Path $env:CODEX_HOME -Parent; $agentsDir = Join-Path $portableRoot ".agents" } else { $agentsDir = "$env:USERPROFILE\.agents" }
$pluginMarketDir = "$agentsDir\plugins\diegin"
# [2026-09-13] 真实市场源：本地 plugin install 实际从 CODEX_HOME\marketplaces\personal\.agents\plugins\diegin 读取
$personalMarketDir = Join-Path $codexHome "marketplaces\personal\.agents\plugins\diegin"
if (Test-Path $personalMarketDir) { $pluginMarketDir = $personalMarketDir }
Write-Step "源码目录: $srcRoot" "OK"
Write-Step "运行时目录: $runtimeRoot" "OK"

# ── 2. 部署运行时 ──
Write-Step "阶段 2/7: 部署引擎和钩子" "STEP"
@($runtimeRoot, "$runtimeRoot\engine", "$runtimeRoot\hooks", "$runtimeRoot\config", "$runtimeRoot\bin",
  "$runtimeRoot\var\logs", "$runtimeRoot\var\state", "$runtimeRoot\var\workspace",
  $pluginMarketDir) | ForEach-Object {
    if (-not (Test-Path $_)) { New-Item -ItemType Directory -Path $_ -Force | Out-Null }
}
Copy-Item "$srcRoot\engine\*" "$runtimeRoot\engine" -Recurse -Force
Copy-Item "$srcRoot\hooks\*" "$runtimeRoot\hooks" -Recurse -Force
Copy-Item "$srcRoot\config\*" "$runtimeRoot\config" -Recurse -Force
Copy-Item "$srcRoot\bin\*" "$runtimeRoot\bin" -Recurse -Force
if ($env:CODEX_HOME) {
    $portableSupportDir = Join-Path $portableRoot "绿色启动套件\应用支持"
    $portableBootstrap = Join-Path $srcRoot "bin\portable_diegin_bootstrap.ps1"
    if ((Test-Path -LiteralPath $portableSupportDir) -and (Test-Path -LiteralPath $portableBootstrap)) {
        Copy-Item -LiteralPath $portableBootstrap -Destination (Join-Path $portableSupportDir "portable_diegin_bootstrap.ps1") -Force
        Write-Step "  绿色启动预配器已同步" "OK"
    }
}
if ($env:CODEX_HOME) {
    $runtimeConfigPath = Join-Path $runtimeRoot "config\config.toml"
    $runtimeConfigText = [System.IO.File]::ReadAllText($runtimeConfigPath, [System.Text.Encoding]::UTF8)
    $runtimeConfigText = $runtimeConfigText.Replace('%DEV_ROOT%', $portableRoot)
    Write-NoBOM -Path $runtimeConfigPath -Content $runtimeConfigText
}
if (Test-Path "$srcRoot\SKILL.md") { Copy-Item "$srcRoot\SKILL.md" "$runtimeRoot\SKILL.md" -Force }
# [2026-09-13] 单一真源修复：原先只拷根 SKILL.md、从不覆盖 skills\diegin\SKILL.md，
# 而模型实际加载的是 plugin skills\ 下那份 -> 修复写进了模型读不到的文件。
$srcRootResolved = (Resolve-Path $srcRoot).Path.TrimEnd('\')
$mktResolved = if (Test-Path $pluginMarketDir) { (Resolve-Path $pluginMarketDir).Path.TrimEnd('\') } else { "" }
if ($mktResolved -ne "" -and $mktResolved -ne $srcRootResolved) {
    Copy-Item "$srcRoot\SKILL.md" (Join-Path $pluginMarketDir "SKILL.md") -Force
    New-Item -ItemType Directory -Path (Join-Path $pluginMarketDir "skills\diegin") -Force | Out-Null
    Copy-Item "$srcRoot\skills\diegin\SKILL.md" (Join-Path $pluginMarketDir "skills\diegin\SKILL.md") -Force
    Write-Step "  SKILL.md 双写（市场源根 + skills\diegin\）" "OK"
} elseif ($mktResolved -eq $srcRootResolved) {
    Write-Step "  市场源即源码库（junction）：SKILL 双副本天然一致" "OK"
} else {
    Write-Step "  未找到市场源目录，跳过 SKILL 双写" "WARN"
}
Write-Step "  引擎 + 钩子 已部署" "OK"

# ── 3. Marketplace 注册 ──
Write-Step "阶段 3/7: 注册 Personal Marketplace" "STEP"
$pluginContent = Get-Content "$srcRoot\.codex-plugin\plugin.json" -Encoding UTF8 -Raw
$ver = ($pluginContent | ConvertFrom-Json).version
$ts = Get-Date -Format "yyyyMMddHHmmss"
$newVer = "$ver+codex.$ts"
$pluginContent = $pluginContent -replace '"version":\s*"[^"]+"', ('"version": "' + $newVer + '"')
New-Item -ItemType Directory -Path "$pluginMarketDir\.codex-plugin" -Force | Out-Null
Write-NoBOM -Path "$pluginMarketDir\.codex-plugin\plugin.json" -Content $pluginContent
Write-Step "  版本: $newVer" "OK"

$mktplFile = "$agentsDir\.agents\plugins\marketplace.json"
if (-not (Test-Path $mktplFile)) {
    New-Item -ItemType Directory -Path "$agentsDir\.agents\plugins" -Force | Out-Null
    $m = @{ name="personal"; interface=@{displayName="Personal"}; plugins=@(
        @{ name="diegin"; source=@{source="local"; path="./plugins/diegin"}; policy=@{installation="AVAILABLE";authentication="ON_INSTALL"}; category="Productivity" }
    )}
    Write-NoBOMJson -Path $mktplFile -Object $m
    Write-Step "  marketplace.json 已创建" "OK"
} else {
    $m = Get-Content $mktplFile -Encoding UTF8 -Raw | ConvertFrom-Json
    if ($m.plugins.name -notcontains "diegin") {
        $m.plugins += @{ name="diegin"; source=@{source="local"; path="./plugins/diegin"}; policy=@{installation="AVAILABLE";authentication="ON_INSTALL"}; category="Productivity" }
        Write-NoBOMJson -Path $mktplFile -Object $m
        Write-Step "  已添加 diegin" "OK"
    } else {
        Write-Step "  已存在" "OK"
    }
}

Write-Step "阶段 4/7: 部署系统级 Hook" "STEP"
if (Test-Path "$srcRoot\deploy\hooks-template.json") {
    $h = Get-Content "$srcRoot\deploy\hooks-template.json" -Encoding UTF8 -Raw
    $jsonRuntimeRoot = $runtimeRoot.Replace('\', '\\')
    $beforeHooks = $h
    $h = $h.Replace('$env:USERPROFILE\\.codex\\diegin', $jsonRuntimeRoot)
    if ($h -ne $beforeHooks) {
        Write-Step "  路径已适配: $runtimeRoot" "OK"
    } else {
        throw "hooks-template.json 中未找到可适配的运行路径"
    }
    Write-NoBOM -Path "$codexHome\hooks.json" -Content $h
    Write-Step "  hooks.json 已部署" "OK"
}
$uiHookInstaller = Join-Path $runtimeRoot "bin\install_ui_hooks.ps1"
if (Test-Path -LiteralPath $uiHookInstaller) {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $uiHookInstaller -CodexHome $codexHome
    if ($LASTEXITCODE -ne 0) { throw "UI Hook 契约适配失败" }
    Write-Step "  hooks.json 与运行时契约已对齐" "OK"
}

# ── 5. AGENTS.md ──
Write-Step "阶段 5/7: 部署 AGENTS.md" "STEP"
if (Test-Path "$srcRoot\AGENTS.md") {
    $a = Get-Content "$srcRoot\AGENTS.md" -Encoding UTF8 -Raw
    Write-NoBOM -Path "$codexHome\AGENTS.md" -Content $a
    Write-Step "  AGENTS.md 已部署" "OK"
}

# ── 6. Codex 配置 ──
Write-Step "阶段 6/7: 更新 Codex 配置" "STEP"
$configPath = "$codexHome\config.toml"
$config = Get-Content $configPath -Encoding UTF8 -Raw
if ($config -notmatch 'hooks\s*=\s*true') {
    $config = $config -replace '(\[features\][^\[]*)', "`$1`nhooks = true`n"
}
if ($config -notmatch 'diegin@personal') {
    $entry = "`n[plugins.`"diegin@personal`"]`nenabled = true`n"
    if ($config -match "(\[mcp_servers)") {
        $config = $config -replace "(\[mcp_servers)", "$entry`$1"
    } else {
        $config += $entry
    }
}
if ($config -notmatch 'marketplace.*personal') {
    $mktplEntry = "`n[marketplaces.personal]`nsource_type = `"local`"`nsource = '$agentsDir'`n"
    if ($config -match "(\[marketplaces.openai-bundled)") {
        $config = $config -replace "(\[marketplaces.openai-bundled)", "$mktplEntry`$1"
    } else {
        $config += $mktplEntry
    }
}
Write-NoBOM -Path $configPath -Content $config
Write-Step "  config.toml 已更新" "OK"

# ── 6.5 刷新技能镜像（修复「读写旧内容」）──
# [2026-09-13] 插件安装会把市场源（=本仓库）整份拷贝到缓存，
# 而模型实际加载的是缓存里的 skills\diegin\SKILL.md。
# 若 skills\diegin \u91cc的 engine/config/hooks 是旧副本 ⇒ 模型读到旧代码。
# 故在安装前先把本仓库的 engine/config/hooks 镜像进去。
$skillMirror = Join-Path $srcRoot "skills\diegin"
if (Test-Path $skillMirror) {
    $mirrored = 0
    foreach ($sub in @("engine", "config", "hooks")) {
        $s = Join-Path $srcRoot $sub; $dd = Join-Path $skillMirror $sub
        if (-not (Test-Path $s)) { continue }
        Get-ChildItem $s -Recurse -File -EA 0 | Where-Object {
            $_.FullName -notmatch "\.pre_|\.bak|\.tmp|__pycache__|\.pyc$" -and
            $_.FullName -notmatch "engine\\evo\\rules|engine\\workspace|engine\\var"
        } | ForEach-Object {
            $rel = $_.FullName.Substring($s.Length)
            $df = Join-Path $dd $rel
            $dp = Split-Path $df -Parent
            if (-not (Test-Path $dp)) { New-Item -ItemType Directory -Path $dp -Force | Out-Null }
            $need = $true
            if (Test-Path $df) {
                if ((Get-FileHash -LiteralPath $df -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash) { $need = $false }
            }
            if ($need) { Copy-Item $_.FullName $df -Force; $mirrored++ }
        }
    }
    Write-Step ("  技能镜像已刷新: " + $mirrored + " 个文件") "OK"
} else {
    Write-Step "  未找到 skills\diegin，跳过镜像" "WARN"
}

# ── 7. 安装插件 ──
Write-Step "阶段 7/7: 安装插件" "STEP"
# Portable-aware codex CLI detection
# Portable-aware codex CLI detection
if ($env:CODEX_HOME) { $portableRoot = Split-Path $env:CODEX_HOME -Parent; $codexCli = Get-ChildItem $portableRoot -Recurse -Filter "codex.exe" -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName } else { $codexCli = Get-ChildItem "$env:LOCALAPPDATA\OpenAI\Codex\bin" -Recurse -Filter "codex.exe" -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName }
if ($codexCli) {
    & $codexCli plugin remove "diegin@personal" 2>&1 | Out-Null
    $out = & $codexCli plugin add "diegin@personal" 2>&1
    if ($LASTEXITCODE -eq 0) { Write-Step "  diegin@personal 安装成功" "OK" }
    else { Write-Step "  安装输出: $out" "WARN" }
} else { Write-Step "  未找到 codex CLI" "WARN" }

# ── BOM 门禁：部署后自检 ──
Write-Step "BOM 自检..." "STEP"
$bomFiles = @($codexHome, $runtimeRoot, $pluginMarketDir)
$hookBomFailures = @()
Get-ChildItem $bomFiles -Recurse -Include "*.json","*.ps1","*.toml","*.md" -ErrorAction SilentlyContinue | Where-Object { $_.FullName -notmatch '\\.git\\' } | ForEach-Object {
    $isHook = ($_.Extension -ieq ".ps1" -and $_.FullName -match '\\diegin\\hooks\\')
    if ($isHook -and -not (Test-BOM $_.FullName)) {
        $hookBomFailures += $_.FullName
        Write-Host "  ❌ Hook 缺少 BOM: $($_.FullName)" -ForegroundColor Red
    } elseif (-not $isHook -and (Test-BOM $_.FullName)) {
        Write-Host "  ❌ BOM: $(Split-Path $_.FullName -Leaf)" -ForegroundColor Red
        # 自动修复
        $c = [System.IO.File]::ReadAllText($_.FullName, [System.Text.Encoding]::UTF8)
        Write-NoBOM -Path $_.FullName -Content $c
    }
}
if ($hookBomFailures.Count -gt 0) {
    throw "钩子 BOM 契约失败: $($hookBomFailures.Count) 个文件"
}
Write-Step "  BOM 契约通过（普通配置 NoBOM，hooks/*.ps1 保留 BOM）" "OK"

Write-Host ""
Write-Host "============================================" -ForegroundColor Green
Write-Host "  部署完成！重启 Codex 生效" -ForegroundColor Green
Write-Host "============================================" -ForegroundColor Cyan
