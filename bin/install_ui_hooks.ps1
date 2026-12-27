# Install the portable Codex UI hook registration from the canonical contract.
# This script never writes config.toml trusted hashes; hooks must be re-approved
# in the UI whenever their command text changes.
param([string]$CodexHome = "")

$ErrorActionPreference = "Stop"
try {
    if (-not $CodexHome) {
        $CodexHome = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
    }
    $dieginRoot = Join-Path $CodexHome "diegin"
    $canonicalPath = Join-Path $dieginRoot "config\hooks.ui.json"
    $uiPath = Join-Path $CodexHome "hooks.json"
    if (-not (Test-Path -LiteralPath $canonicalPath)) {
        throw "portable hook contract missing: $canonicalPath"
    }

    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $text = [System.IO.File]::ReadAllText($canonicalPath, $utf8)
    $legacyRoot = '$env:USERPROFILE\\.codex\\diegin'
    $jsonRuntimeRoot = (Join-Path $CodexHome "diegin").Replace('\', '\\')
    if ($text.Contains($legacyRoot)) {
        $text = $text.Replace($legacyRoot, $jsonRuntimeRoot)
    }
    $doc = $text | ConvertFrom-Json
    $required = @("SessionStart", "PreToolUse", "UserPromptSubmit", "PostToolUse", "PostCompact", "SubagentStart", "SubagentStop", "Stop")
    $events = @($doc.hooks.PSObject.Properties.Name)
    $missing = @($required | Where-Object { $events -notcontains $_ })
    if ($missing.Count -gt 0) { throw ("hook events missing: " + ($missing -join ",")) }

    foreach ($event in $required) {
        foreach ($group in @($doc.hooks.$event)) {
            foreach ($hook in @($group.hooks)) {
                if ([string]$hook.type -ne "command") { throw "non-command hook: $event" }
                if ([string]$hook.command -notmatch '"([^"]+\.ps1)"') {
                    throw "hook script path missing: $event"
                }
                if (-not (Test-Path -LiteralPath $Matches[1])) {
                    throw "hook script not found: $($Matches[1])"
                }
            }
        }
    }

    [System.IO.File]::WriteAllText($canonicalPath, $text, $utf8)
    $tmp = $uiPath + ".tmp_" + [Guid]::NewGuid().ToString("N")
    [System.IO.File]::WriteAllText($tmp, $text, $utf8)
    if ([System.IO.File]::Exists($uiPath)) {
        $bak = $uiPath + ".bak_" + [Guid]::NewGuid().ToString("N")
        [System.IO.File]::Replace($tmp, $uiPath, $bak)
        if ([System.IO.File]::Exists($bak)) { [System.IO.File]::Delete($bak) }
    } else {
        [System.IO.File]::Move($tmp, $uiPath)
    }
    Write-Output ("UI hooks installed: " + $uiPath)
    Write-Output "If command text changed, re-approve hooks in Codex settings."
    exit 0
} catch {
    Write-Error $_
    exit 1
}
