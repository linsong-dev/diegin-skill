"""Stop summaries must be derived from current phases only."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path


def test_stop_summary_excludes_previous_stop_verification(tmp_path):
    hook = Path(__file__).resolve().parents[2] / "hooks" / "diegin_stop.ps1"
    text = hook.read_text(encoding="utf-8-sig")
    match = re.search(
        r"(?ms)^function\s+Get-CurrentPhaseSummary\b.*?(?=^function\s|\Z)",
        text,
    )
    assert match, "Get-CurrentPhaseSummary must exist and derive the Stop summary"

    state_path = tmp_path / "phase_state.json"
    state_path.write_text(
        json.dumps(
            {
                "phases": {
                    "stop_verification": {
                        "status": "verified",
                        "summary": "stale previous stop",
                    },
                    "session_start": {"status": "passed"},
                    "pre_reply": {"status": "completed"},
                    "post_tool": {"status": "completed"},
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    harness = tmp_path / "check_summary.ps1"
    harness.write_text(
        "$state = [System.IO.File]::ReadAllText("
        + repr(str(state_path))
        + ", [System.Text.Encoding]::UTF8) | ConvertFrom-Json\n"
        + match.group(0)
        + "\nGet-CurrentPhaseSummary -State $state\n",
        encoding="utf-8-sig",
        newline="\r\n",
    )
    shell = None
    for candidate in ("pwsh", "powershell.exe"):
        try:
            subprocess.run(
                [candidate, "-NoProfile", "-Command", "exit 0"],
                capture_output=True,
                timeout=30,
                check=True,
            )
            shell = candidate
            break
        except Exception:
            continue
    assert shell, "PowerShell host is unavailable"

    completed = subprocess.run(
        [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
        capture_output=True,
        timeout=30,
        check=True,
    )
    summary = completed.stdout.decode("utf-8", "replace").strip()
    assert "session_start=passed" in summary
    assert "pre_reply=completed" in summary
    assert "post_tool=completed" in summary
    assert "stop_verification=" not in summary
    assert "stale previous stop" not in summary
