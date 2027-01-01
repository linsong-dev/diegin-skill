# -*- coding: utf-8 -*-
"""断路器自动关闭时必须同步复位陈旧的 enforcement mode 声明。"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


@pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="Windows PowerShell required")
def test_verified_override_cleanup_reconciles_stale_audit_mode(tmp_path: Path):
    root = tmp_path / "diegin"
    state = root / "var" / "state"
    (root / "hooks").mkdir(parents=True)
    (root / "engine").mkdir()
    (root / "var" / "logs").mkdir(parents=True)
    (root / "tmp").mkdir()
    (root / "profile").mkdir()
    shutil.copy2(ROOT / "hooks" / "diegin_pre_tool.ps1", root / "hooks")
    for name in ("diegin_gate.py", "process_lock.py"):
        shutil.copy2(ROOT / "engine" / name, root / "engine")

    _write_json(
        state / "strikes_db.json",
        {"tool_error_Bash": {"fix_status": "verified"}},
    )
    _write_json(
        state / "dgen_overrides.json",
        [{
            "blocked_error_type": "tool_error_Bash",
            "strike_count": 3,
            "blocked_at": "2027-01-01T00:00:00.0000000+00:00",
            "escalated": True,
        }],
    )
    _write_json(
        state / "dgen_circuit_breaker.json",
        {"error_type": "tool_error_Bash", "circuit": "open", "escalated": True},
    )
    _write_json(
        state / "dgen_enforcement_mode.json",
        {"mode": "audit", "previous_mode": "enforce"},
    )
    _write_json(state / "dgen_override.json", {})

    completed = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(root / "hooks" / "diegin_pre_tool.ps1"),
        ],
        cwd=root,
        input=json.dumps({
            "session_id": "circuit-mode-reconciliation",
            "tool_name": "Bash",
            "tool_input": {"command": "Write-Output ok"},
        }),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    breaker = json.loads(
        (state / "dgen_circuit_breaker.json").read_text(encoding="utf-8-sig")
    )
    mode = json.loads(
        (state / "dgen_enforcement_mode.json").read_text(encoding="utf-8-sig")
    )
    assert breaker["circuit"] == "closed"
    assert breaker["closed_at"]
    assert mode["mode"] == "enforce"
    assert mode["previous_mode"] == "audit"
    assert mode["reset_by"] == "circuit_auto_close"
    assert mode["reset_at"]
