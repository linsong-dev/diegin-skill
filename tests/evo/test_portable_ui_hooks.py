from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
REQUIRED_EVENTS = {
    "SessionStart",
    "PreToolUse",
    "UserPromptSubmit",
    "PostToolUse",
    "PostCompact",
    "SubagentStart",
    "SubagentStop",
    "Stop",
}


def _extract_function(text: str, name: str) -> str:
    match = re.search(r"(?m)^function\s+" + re.escape(name) + r"\b", text)
    assert match, f"function not found: {name}"
    brace = text.find("{", match.end())
    assert brace >= 0, f"function body not found: {name}"

    depth = 0
    quote = ""
    block_comment = False
    line_comment = False
    index = brace
    while index < len(text):
        char = text[index]
        nxt = text[index + 1] if index + 1 < len(text) else ""
        if block_comment:
            if char == "#" and nxt == ">":
                block_comment = False
                index += 2
                continue
        elif line_comment:
            if char == "\n":
                line_comment = False
        elif quote == "'":
            if char == "'" and nxt == "'":
                index += 2
                continue
            if char == "'":
                quote = ""
        elif quote == '"':
            if char == "`":
                index += 2
                continue
            if char == '"':
                quote = ""
        elif char == "<" and nxt == "#":
            block_comment = True
            index += 2
            continue
        elif char == "#":
            line_comment = True
        elif char in {"'", '"'}:
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[match.start() : index + 1]
        index += 1
    raise AssertionError(f"unterminated function body: {name}")


def test_portable_ui_hook_contract_has_six_registered_scripts():
    document = json.loads(
        (ROOT / "config" / "hooks.ui.json").read_text(encoding="utf-8-sig")
    )
    hooks = document["hooks"]
    assert set(hooks) == REQUIRED_EVENTS
    expected_scripts = {
        "SessionStart": "diegin_session_start.ps1",
        "PreToolUse": "diegin_pre_tool.ps1",
        "UserPromptSubmit": "diegin_pre_reply.ps1",
        "PostToolUse": "diegin_post_tool.ps1",
        "PostCompact": "diegin_post_compact.ps1",
        "SubagentStart": "diegin_subagent_start.ps1",
        "SubagentStop": "diegin_subagent_stop.ps1",
        "Stop": "diegin_stop.ps1",
    }
    for event, script in expected_scripts.items():
        command = hooks[event][0]["hooks"][0]["command"]
        assert command.startswith("powershell -ExecutionPolicy Bypass -File ")
        assert command.rstrip('"').endswith(script)
        assert (ROOT / "hooks" / script).is_file()

    assert hooks["SessionStart"][0]["matcher"] == "startup|resume|clear"


def test_portable_bootstrap_reads_utf8_and_repairs_legacy_paths():
    text = (ROOT / "bin" / "portable_diegin_bootstrap.ps1").read_text(
        encoding="utf-8"
    )
    assert "function Read-Utf8Text" in text
    assert "[System.IO.File]::ReadAllText($Path, $utf8)" in text
    assert "Get-Content -Raw -LiteralPath" not in text
    assert "$runtimeConfigText = Read-Utf8Text $runtimeConfigPath" in text
    assert "$config = Read-Utf8Text $configPath" in text
    assert "$version = (Read-Utf8Text $manifest | ConvertFrom-Json).version" in text
    assert "Repair path values that were damaged" in text
    assert "marketplaces\\.openai-primary-runtime" in text
    assert "$hookConfigPath = Join-Path $codexHome 'hooks.json'" in text


def test_sync_gate_validates_portable_ui_hooks():
    text = (ROOT / "sync.ps1").read_text(encoding="utf-8-sig")
    assert "function UIHOOKS-Check" in text
    assert "function UIHOOKS-Sync" in text
    assert '"sync-ui-hooks"' in text
    assert "CODEX_HOME/hooks.json" in text
    assert "diegin_subagent_start.ps1" in text
    assert "diegin_subagent_stop.ps1" in text
    assert "$marketDir = Join-Path $codexHome" in text
    assert "if (Test-Path -LiteralPath $marketDir)" in text

    verifier = (ROOT / "bin" / "dgen-hook-verify.ps1").read_text(
        encoding="utf-8-sig"
    )
    assert "SubagentStart" in verifier
    assert "SubagentStop" in verifier
    assert "Get-CodexLiveHooks" in verifier
    assert "Get-DgenLiveMatches" in verifier
    assert "hooks/list" in verifier
    assert "trustStatus" in verifier

    for hook_name in ("diegin_pre_tool.ps1", "diegin_post_tool.ps1"):
        hook_text = (ROOT / "hooks" / hook_name).read_text(encoding="utf-8-sig")
        assert "dgen-hook-verify\\.ps1" in hook_text


@pytest.mark.skipif(os.name != "nt", reason="portable hooks run on Windows PowerShell")
def test_hook_verify_ignores_unrelated_plugin_hooks_for_same_event(tmp_path: Path):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("powershell.exe unavailable")

    verifier = (ROOT / "bin" / "dgen-hook-verify.ps1").read_text(
        encoding="utf-8-sig"
    )
    expected_path = str(tmp_path / ".codex" / "diegin" / "hooks" / "diegin_stop.ps1")
    expected = (
        'powershell -ExecutionPolicy Bypass -File '
        + json.dumps(expected_path, ensure_ascii=False)
    )
    harness = "\n\n".join(
        [
            '$ErrorActionPreference = "Stop"',
            _extract_function(verifier, "Get-DgenLiveMatches"),
            (
                "$live = @("
                "[pscustomobject]@{eventName='stop';source='user';"
                f"command='{expected}';trustStatus='trusted';enabled=$true"
                "},"
                "[pscustomobject]@{eventName='stop';source='plugin';"
                "command='plugin-stop';trustStatus='trusted';enabled=$true}"
                ")"
            ),
            f"$expected = @('{expected}')",
            (
                "$matches = @(Get-DgenLiveMatches "
                "-LiveHooks $live -WireName 'stop' -ExpectedCommands $expected)"
            ),
            "[ordered]@{count=$matches.Count;source=$matches[0].source} | ConvertTo-Json -Compress",
        ]
    )
    harness_path = tmp_path / "live-hook-filter-contract.ps1"
    harness_path.write_text(harness, encoding="utf-8-sig")
    completed = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(harness_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result == {"count": 1, "source": "user"}


def test_session_start_parses_multiline_self_check_as_one_document():
    text = (ROOT / "hooks" / "diegin_session_start.ps1").read_text(
        encoding="utf-8-sig"
    )
    assert "function Convert-SelfCheckOutput" in text
    assert "$scJson = Convert-SelfCheckOutput $scOut" in text


@pytest.mark.skipif(os.name != "nt", reason="portable hooks run on Windows PowerShell")
def test_session_start_extracts_self_check_json_after_noise(tmp_path: Path):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("powershell.exe unavailable")

    session_start = (ROOT / "hooks" / "diegin_session_start.ps1").read_text(
        encoding="utf-8-sig"
    )
    harness = "\n\n".join(
        [
            '$ErrorActionPreference = "Stop"',
            _extract_function(session_start, "Convert-SelfCheckOutput"),
            (
                '$doc = Convert-SelfCheckOutput @('
                "'WARN: channel noise', "
                "'{', "
                '\'  "status": "ok",\', '
                "'  \"failed_checks\": []', "
                "'}'"
                ");"
            ),
            "$doc | Select-Object status,failed_checks | ConvertTo-Json -Compress",
        ]
    )
    harness_path = tmp_path / "session-start-selfcheck.ps1"
    harness_path.write_text(harness, encoding="utf-8-sig")
    completed = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(harness_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result == {"status": "ok", "failed_checks": []}


@pytest.mark.skipif(os.name != "nt", reason="portable hooks run on Windows PowerShell")
def test_structured_item_completed_is_seen_and_non_command_is_not_exit_tracked(
    tmp_path: Path,
):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("powershell.exe unavailable")

    post_tool = (ROOT / "hooks" / "diegin_post_tool.ps1").read_text(
        encoding="utf-8-sig"
    )
    transcript = tmp_path / "custom-tool.jsonl"
    call_id = "call_custom"
    records = [
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "call_id": call_id,
                "name": "apply_patch",
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "item_completed",
                "item": {"type": "FileChange", "id": call_id},
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "item_completed",
                "item": {
                    "type": "CommandExecution",
                    "id": call_id,
                    "status": "completed",
                    "exit_code": 0,
                },
            },
        },
    ]
    transcript.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in records) + "\n",
        encoding="utf-8",
    )

    harness = "\n\n".join(
        [
            '$ErrorActionPreference = "Stop"',
            _extract_function(post_tool, "Test-ExitEvidenceTool"),
            _extract_function(post_tool, "Get-TranscriptExitCode"),
            _extract_function(post_tool, "Test-TranscriptCallSeen"),
            (
                "$result = [ordered]@{"
                f"seen=(Test-TranscriptCallSeen -TranscriptPath '{transcript}' "
                f"-ToolUseId '{call_id}');"
                f"exit=(Get-TranscriptExitCode -TranscriptPath '{transcript}' "
                f"-ToolUseId '{call_id}');"
                "bash=(Test-ExitEvidenceTool -ToolName 'Bash' -Cmd '');"
                "patch=(Test-ExitEvidenceTool -ToolName 'apply_patch' -Cmd '');"
                "mcp=(Test-ExitEvidenceTool -ToolName 'mcp__demo__read' -Cmd '')"
                "}"
            ),
            "$result | ConvertTo-Json -Compress",
        ]
    )
    harness_path = tmp_path / "hook-contract.ps1"
    harness_path.write_text(harness, encoding="utf-8-sig")
    completed = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(harness_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result == {
        "seen": True,
        "exit": 0,
        "bash": True,
        "patch": False,
        "mcp": False,
    }


def test_detect_health_clears_old_notice_after_success():
    text = (ROOT / "hooks" / "diegin_post_tool.ps1").read_text(
        encoding="utf-8-sig"
    )
    assert '$h.pending_notice = ""' in text


@pytest.mark.skipif(os.name != "nt", reason="portable hooks run on Windows PowerShell")
def test_hook_verify_reads_rotated_audit_logs_within_window(tmp_path: Path):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("powershell.exe unavailable")

    verifier = (ROOT / "bin" / "dgen-hook-verify.ps1").read_text(
        encoding="utf-8-sig"
    )
    rotated = tmp_path / "diegin_audit.log.1"
    rotated.write_text(
        "\n".join(
            [
                "2026-11-29 08:53:55.914 [round=267] [HOOK:PostCompact] FIRED trigger=auto",
                "2026-11-29 07:00:00.000 [round=266] [HOOK:PostCompact] FIRED trigger=old",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    harness = "\n\n".join(
        [
            '$ErrorActionPreference = "Stop"',
            _extract_function(verifier, "Get-AuditWindowLines"),
            (
                "$since = [datetime]::ParseExact('2026-11-29 08:00:00.000', "
                "'yyyy-MM-dd HH:mm:ss.fff', $null)"
            ),
            (
                f"$rows = @(Get-AuditWindowLines "
                f"-LogFiles @(Get-Item -LiteralPath '{rotated}') "
                "-Since $since "
                "-Pattern '\\[HOOK:PostCompact\\]')"
            ),
            "[ordered]@{count=$rows.Count;line=$rows[0].Line} | ConvertTo-Json -Compress",
        ]
    )
    harness_path = tmp_path / "rotated-audit-contract.ps1"
    harness_path.write_text(harness, encoding="utf-8-sig")
    completed = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(harness_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["count"] == 1
    assert "trigger=auto" in result["line"]


@pytest.mark.skipif(os.name != "nt", reason="portable hooks run on Windows PowerShell")
def test_subagent_hooks_emit_schema_shaped_start_context_and_stop_guard(tmp_path: Path):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("powershell.exe unavailable")

    home = tmp_path / "home"
    hooks_dir = home / "hooks"
    (home / "var" / "state").mkdir(parents=True)
    (home / "var" / "logs").mkdir(parents=True)
    hooks_dir.mkdir()
    for name in ("diegin_subagent_start.ps1", "diegin_subagent_stop.ps1"):
        shutil.copy2(ROOT / "hooks" / name, hooks_dir / name)

    start_payload = {
        "agent_id": "agent-test",
        "agent_type": "audit",
        "cwd": str(tmp_path),
        "hook_event_name": "SubagentStart",
        "model": "test",
        "permission_mode": "default",
        "session_id": "parent-test",
        "transcript_path": None,
        "turn_id": "turn-test",
    }
    stop_payload = {
        "agent_id": "agent-test",
        "agent_transcript_path": None,
        "agent_type": "audit",
        "cwd": str(tmp_path),
        "hook_event_name": "SubagentStop",
        "last_assistant_message": "缺少标记",
        "model": "test",
        "permission_mode": "default",
        "session_id": "parent-test",
        "stop_hook_active": False,
        "transcript_path": None,
        "turn_id": "turn-test",
    }

    def run_hook(name: str, payload: dict) -> dict:
        completed = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(hooks_dir / name),
            ],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        assert completed.returncode == 0, completed.stderr
        return json.loads(completed.stdout.strip().splitlines()[-1])

    started = run_hook("diegin_subagent_start.ps1", start_payload)
    assert started["hookSpecificOutput"]["hookEventName"] == "SubagentStart"
    assert "[DGEN]" in started["hookSpecificOutput"]["additionalContext"]
    assert "PowerShell" in started["hookSpecificOutput"]["additionalContext"]

    blocked = run_hook("diegin_subagent_stop.ps1", stop_payload)
    assert blocked["decision"] == "block"
    assert "[DGEN]" in blocked["reason"]

    stop_payload["last_assistant_message"] = "[DGEN] 已完成并有证据"
    allowed = run_hook("diegin_subagent_stop.ps1", stop_payload)
    assert allowed == {"continue": True, "suppressOutput": True}
