# Portable Diegin/Shalou preflight for the green launcher.
param(
    [Parameter(Mandatory = $true)][string]$Root,
    [string]$DieginSource = '',
    [string]$ShalouSource = ''
)

$ErrorActionPreference = 'Stop'
$utf8 = [System.Text.UTF8Encoding]::new($false)
$codexHome = Join-Path $Root '.codex'
$runtime = Join-Path $codexHome 'diegin'
$pluginRoot = Join-Path $Root '.agents\plugins'
$workspace = Join-Path $Root 'workspace\projectless'
$legacyWorkspace = Join-Path $Root '稳定观察工作区'
$python = Join-Path $codexHome 'profile\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'

function Write-NoBOM([string]$Path, [string]$Text) {
    $parent = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($Path, $Text, $utf8)
}

function Read-Utf8Text([string]$Path) {
    return [System.IO.File]::ReadAllText($Path, $utf8)
}

function ConvertTo-TomlSingleQuoted([string]$Text) {
    return "'" + $Text.Replace("'", "''") + "'"
}

function Copy-Tree([string]$Source, [string]$Destination) {
    if (-not (Test-Path -LiteralPath $Source)) { return }
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    Copy-Item -Path (Join-Path $Source '*') -Destination $Destination -Recurse -Force
}

if (-not (Test-Path -LiteralPath $DieginSource)) {
    throw "Diegin source missing: $DieginSource"
}
if (-not (Test-Path -LiteralPath $ShalouSource)) {
    throw "Shalou source missing: $ShalouSource"
}
if (-not (Test-Path -LiteralPath $python)) {
    throw "Portable runtime Python missing: $python"
}

foreach ($dir in @(
    $codexHome,
    $runtime,
    (Join-Path $runtime 'engine'),
    (Join-Path $runtime 'hooks'),
    (Join-Path $runtime 'config'),
    (Join-Path $runtime 'bin'),
    (Join-Path $codexHome 'shalou'),
    $pluginRoot,
    $workspace
)) {
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
}

# Older launchers created a top-level observation project. Keep its contents if
# any exist, but remove the empty legacy directory after moving the default
# project root under the managed workspace tree.
if (Test-Path -LiteralPath $legacyWorkspace -PathType Container) {
    $legacyChildren = @(Get-ChildItem -LiteralPath $legacyWorkspace -Force -ErrorAction SilentlyContinue)
    if ($legacyChildren.Count -eq 0) {
        Remove-Item -LiteralPath $legacyWorkspace -Force
    } else {
        Write-Output "Legacy workspace retained because it is not empty: $legacyWorkspace"
    }
}

foreach ($name in @('engine', 'hooks', 'config', 'bin')) {
    Copy-Tree (Join-Path $DieginSource $name) (Join-Path $runtime $name)
}
$runtimeConfigPath = Join-Path $runtime 'config\config.toml'
$runtimeConfigText = Read-Utf8Text $runtimeConfigPath
$runtimeConfigText = $runtimeConfigText.Replace('%DEV_ROOT%', $Root)
Write-NoBOM $runtimeConfigPath $runtimeConfigText
foreach ($name in @('SKILL.md', 'README.md', 'AGENTS.md')) {
    $source = Join-Path $DieginSource $name
    if (Test-Path -LiteralPath $source) {
        Copy-Item -LiteralPath $source -Destination (Join-Path $runtime $name) -Force
    }
}

$dieginPlugin = Join-Path $pluginRoot 'diegin'
Copy-Tree (Join-Path $DieginSource '.codex-plugin') (Join-Path $dieginPlugin '.codex-plugin')
Copy-Tree (Join-Path $DieginSource 'skills') (Join-Path $dieginPlugin 'skills')
foreach ($name in @('SKILL.md', 'README.md', 'AGENTS.md')) {
    $source = Join-Path $DieginSource $name
    if (Test-Path -LiteralPath $source) {
        Copy-Item -LiteralPath $source -Destination (Join-Path $dieginPlugin $name) -Force
    }
}

$shalouPlugin = Join-Path $pluginRoot 'shalou'
foreach ($name in @('.codex-plugin', 'engine', 'skills', 'scripts', 'assets')) {
    Copy-Tree (Join-Path $ShalouSource $name) (Join-Path $shalouPlugin $name)
}
foreach ($name in @(
    'README.md', 'README.en.md', 'CHANGELOG.md', 'LICENSE',
    'pyproject.toml', 'requirements.txt', 'sync_shalou.ps1'
)) {
    $source = Join-Path $ShalouSource $name
    if (Test-Path -LiteralPath $source) {
        Copy-Item -LiteralPath $source -Destination (Join-Path $shalouPlugin $name) -Force
    }
}
Copy-Tree (Join-Path $ShalouSource 'engine') (Join-Path $codexHome 'shalou\engine')

$marketplacePath = Join-Path $Root '.agents\.agents\plugins\marketplace.json'
$marketplace = $null
if (Test-Path -LiteralPath $marketplacePath) {
    try { $marketplace = Read-Utf8Text $marketplacePath | ConvertFrom-Json }
    catch { $marketplace = $null }
}
if ($null -eq $marketplace) {
    $marketplace = [pscustomobject]@{
        name = 'personal'
        interface = [pscustomobject]@{ displayName = 'Personal' }
        plugins = @()
    }
}
$names = @($marketplace.plugins | ForEach-Object { $_.name })
$plugins = @($marketplace.plugins)
foreach ($name in @('diegin', 'shalou')) {
    if ($names -notcontains $name) {
        $plugins += [pscustomobject]@{
            name = $name
            source = [pscustomobject]@{ source = 'local'; path = "./plugins/$name" }
            policy = [pscustomobject]@{
                installation = 'AVAILABLE'
                authentication = 'ON_INSTALL'
            }
            category = 'Productivity'
        }
    }
}
$marketplace.plugins = $plugins
Write-NoBOM $marketplacePath ($marketplace | ConvertTo-Json -Depth 12)

$sitePackages = Join-Path (Split-Path -Parent $python) 'Lib\site-packages'
$shalouPathFiles = @(Get-ChildItem -LiteralPath $sitePackages -Filter '__editable__.shalou*.pth' -File -ErrorAction SilentlyContinue)
if ($shalouPathFiles.Count -eq 0) {
    $shalouPathFiles = @([pscustomobject]@{
        FullName = Join-Path $sitePackages '__editable__.shalou-portable.pth'
    })
}
foreach ($pathFile in $shalouPathFiles) {
    Write-NoBOM $pathFile.FullName (Join-Path $codexHome 'shalou\engine')
}

$configPath = Join-Path $codexHome 'config.toml'
$config = Read-Utf8Text $configPath
if ($config -notmatch '(?m)^\s*hooks\s*=\s*true\s*$') {
    $config = $config -replace '(\[features\][^\[]*)', "`$1`nhooks = true`n"
}
foreach ($pluginId in @('diegin@personal', 'shalou@personal')) {
    if ($config -notmatch [regex]::Escape("[plugins.`"$pluginId`"]")) {
        $config += "`n[plugins.`"$pluginId`"]`nenabled = true`n"
    }
}
$marketSource = (Join-Path $Root '.agents').Replace('\', '/')
if ($config -notmatch '(?m)^\s*\[marketplaces\.personal\]\s*$') {
    $config += "`n[marketplaces.personal]`nsource_type = `"local`"`nsource = '$marketSource'`n"
} else {
    $config = [regex]::Replace(
        $config,
        '(?ms)(\[marketplaces\.personal\][^\[]*?source\s*=\s*)[^\r\n]+',
        ('$1' + "'" + $marketSource + "'"),
        1
    )
}

# Repair path values that were damaged by older preflight versions that read
# NoBOM files with the Windows PowerShell 5.1 default ANSI decoder. Only known
# path-bearing settings are rewritten; model selection, API settings, plugin
# enablement, and trusted hook values remain untouched.
$modelCatalogPath = (Join-Path $codexHome 'models.json').Replace('\', '/')
$modelCatalogReplacement = '"' + $modelCatalogPath.Replace('"', '\"') + '"'
$config = [regex]::Replace(
    $config,
    '(?m)^(\s*model_catalog_json\s*=\s*)".*"\s*$',
    [System.Text.RegularExpressions.MatchEvaluator]{
        param($match)
        return $match.Groups[1].Value + $modelCatalogReplacement
    },
    1
)
$primaryRuntime = Join-Path $codexHome 'profile\.cache\codex-runtimes\codex-primary-runtime'
$runtimeMarketSource = '\\?\' + $primaryRuntime + '\plugins\openai-primary-runtime'
if ($config -match '(?m)^\s*\[marketplaces\.openai-primary-runtime\]\s*$') {
    $config = [regex]::Replace(
        $config,
        '(?ms)(\[marketplaces\.openai-primary-runtime\][^\[]*?source\s*=\s*)[^\r\n]+',
        [System.Text.RegularExpressions.MatchEvaluator]{
            param($match)
            return $match.Groups[1].Value + (ConvertTo-TomlSingleQuoted $runtimeMarketSource)
        },
        1
    )
}
$hookConfigPath = Join-Path $codexHome 'hooks.json'
foreach ($eventName in @(
    'pre_tool_use',
    'post_tool_use',
    'post_compact',
    'session_start',
    'user_prompt_submit',
    'subagent_start',
    'subagent_stop',
    'stop'
)) {
    $expectedHeader = "[hooks.state.'$hookConfigPath`:$eventName`:0:0']"
    $config = [regex]::Replace(
        $config,
        "(?m)^\[hooks\.state\.'[^']*\\hooks\.json:$([regex]::Escape($eventName)):0:0'\]\s*$",
        [System.Text.RegularExpressions.MatchEvaluator]{
            param($match)
            return $expectedHeader
        }
    )
}
Write-NoBOM $configPath $config

$hookInstaller = Join-Path $runtime 'bin\install_ui_hooks.ps1'
if (Test-Path -LiteralPath $hookInstaller) {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $hookInstaller -CodexHome $codexHome
    if ($LASTEXITCODE -ne 0) { throw 'Hook contract installation failed' }
}

$dbPath = Join-Path $codexHome 'shalou\memory.db'
if (-not (Test-Path -LiteralPath $dbPath)) {
    $env:CODEX_HOME = $codexHome
    $env:PYTHONPATH = Join-Path $codexHome 'shalou\engine'
    # Pass the storage path as argv instead of embedding double quotes inside
    # the native -c argument. Windows PowerShell 5.1 can strip those quotes
    # when forwarding the command to Python, producing NameError for the
    # environment key on a first launch.
    $shalouStorage = Join-Path $codexHome 'shalou'
    $code = 'import sys; from shalou.core import Shalou; s=Shalou(storage_path=sys.argv[1],persist=True,spaces=[]); s.close()'
    & $python -c $code $shalouStorage
    if ($LASTEXITCODE -ne 0) { throw "Shalou database initialization failed: $shalouStorage" }
}

$env:CODEX_HOME = $codexHome
$env:DGEN_ROOT = $runtime
$env:DGEN_DEV_ROOT = $Root
$env:PYTHONPATH = Join-Path $codexHome 'shalou\engine'
$activate = Join-Path $runtime 'engine\call_diegin.py'
& $python $activate activate | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Diegin activation failed' }

$bindScript = Join-Path $runtime 'bin\portable_project_bind.py'
if (Test-Path -LiteralPath $bindScript) {
    & $python $bindScript --root $Root --codex-home $codexHome --workspace $workspace --name '稳定观察' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Project binding failed' }
}

$versionDirectories = @()
foreach ($name in @('diegin', 'shalou')) {
    $manifest = Join-Path $pluginRoot "$name\.codex-plugin\plugin.json"
    if (-not (Test-Path -LiteralPath $manifest)) { continue }
    $version = (Read-Utf8Text $manifest | ConvertFrom-Json).version
    if (-not $version) { continue }
    $cacheDir = Join-Path $codexHome "plugins\cache\personal\$name\$version"
    Copy-Tree (Join-Path $pluginRoot $name) $cacheDir
    $versionDirectories += $cacheDir
}

[pscustomobject]@{
    ok = $true
    root = $Root
    workspace = $workspace
    plugin_cache = $versionDirectories
    requires_hook_approval = $true
} | ConvertTo-Json -Depth 6
