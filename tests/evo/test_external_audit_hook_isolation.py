from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
PYTHON = Path(sys.executable)
POWERSHELL = Path(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
SESSION_ID = "external-audit-session"
PROTECTED_STATE = (
    "strikes_db.json",
    "dgen_overrides.json",
    "dgen_override.json",
    "dgen_circuit_breaker.json",
    "dgen_human_escalation.json",
)


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _hook_env(codex_home: Path) -> dict[str, str]:
    diegin_root = codex_home / "diegin"
    profile_root = diegin_root / "profile"
    env = os.environ.copy()
    env.update({
        "CODEX_HOME": str(codex_home),
        "CODEX_THREAD_ID": SESSION_ID,
        "DGEN_HOME": str(diegin_root),
        "DGEN_PYTHON": str(PYTHON),
        "SYSTEMROOT": str(Path(r"C:\Windows")),
        "TEMP": str(diegin_root / "tmp"),
        "TMP": str(diegin_root / "tmp"),
        "USERPROFILE": str(profile_root),
        "HOME": str(profile_root),
        "LOCALAPPDATA": str(profile_root / "AppData" / "Local"),
        "APPDATA": str(profile_root / "AppData" / "Roaming"),
    })
    env.pop("HOMEDRIVE", None)
    env.pop("HOMEPATH", None)
    return env


def _prepare_audit_root(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    codex_home = tmp_path / "codex_home"
    diegin_root = codex_home / "diegin"
    (diegin_root / "hooks").mkdir(parents=True)
    (diegin_root / "engine").mkdir()
    (diegin_root / "var" / "state").mkdir(parents=True)
    (diegin_root / "var" / "logs").mkdir(parents=True)
    (diegin_root / "tmp").mkdir()
    (diegin_root / "profile" / "AppData" / "Local").mkdir(parents=True)
    (diegin_root / "profile" / "AppData" / "Roaming").mkdir(parents=True)

    for name in ("diegin_pre_tool.ps1", "diegin_post_tool.ps1"):
        shutil.copy2(
            ROOT / "hooks" / name,
            diegin_root / "hooks" / name,
        )
    for name in ("diegin_gate.py", "process_lock.py"):
        shutil.copy2(
            ROOT / "engine" / name,
            diegin_root / "engine" / name,
        )
    _write_json(diegin_root / "var" / "state" / "strikes_db.json", {})
    _write_json(diegin_root / "var" / "state" / "dgen_overrides.json", [])
    _write_json(diegin_root / "var" / "state" / "dgen_override.json", {})
    _write_json(
        diegin_root / "var" / "state" / "dgen_circuit_breaker.json",
        {"circuit": "closed"},
    )
    _write_json(
        diegin_root / "var" / "state" / "dgen_human_escalation.json",
        [],
    )

    env = _hook_env(codex_home)
    fingerprint = subprocess.run(
        [
            str(PYTHON),
            str(diegin_root / "engine" / "diegin_gate.py"),
            "fingerprint",
            "--json",
        ],
        cwd=diegin_root,
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert fingerprint.returncode == 0, fingerprint.stderr
    target = json.loads(fingerprint.stdout)["target_fingerprint"]
    now = dt.datetime.now(dt.timezone.utc)
    _write_json(
        diegin_root / "var" / "state" / "external_audit_mode.json",
        {
            "active": True,
            "session_id": SESSION_ID,
            "started_at": (now - dt.timedelta(minutes=1)).isoformat(),
            "expires_at": (now + dt.timedelta(hours=1)).isoformat(),
            "target_fingerprint": target,
            "reason": "external read-only audit probe",
        },
    )
    return codex_home, diegin_root, env


def _run_hook(
    diegin_root: Path,
    env: dict[str, str],
    hook_name: str,
    payload: dict,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            str(POWERSHELL),
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(diegin_root / "hooks" / hook_name),
        ],
        cwd=diegin_root,
        input=json.dumps(payload),
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )


def _protected_bytes(diegin_root: Path) -> dict[str, bytes]:
    state_dir = diegin_root / "var" / "state"
    return {
        name: (state_dir / name).read_bytes()
        for name in PROTECTED_STATE
    }


def _last_json(stdout: str) -> dict:
    for line in reversed(stdout.splitlines()):
        text = line.strip()
        if not text:
            continue
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise AssertionError(f"no JSON object in hook output: {stdout}")


def test_external_audit_probe_does_not_mutate_protected_state(tmp_path):
    assert POWERSHELL.is_file()
    _codex_home, diegin_root, env = _prepare_audit_root(tmp_path)
    state_dir = diegin_root / "var" / "state"
    _write_json(
        state_dir / "strikes_db.json",
        {
            "tool_error_Bash": {
                "count": 2,
                "fix_status": "pending_verify",
            }
        },
    )
    before = _protected_bytes(diegin_root)

    result = _run_hook(
        diegin_root,
        env,
        "diegin_post_tool.ps1",
        {
            "session_id": SESSION_ID,
            "tool_name": "Bash",
            "tool_input": {"command": "Get-Content audit-probe.txt"},
            "exit_code": 1,
            "error": "intentional external audit probe failure",
            "tool_response": "intentional external audit probe failure",
        },
    )

    assert result.returncode == 0, (
        f"stdout={result.stdout}\nstderr={result.stderr}"
    )
    assert _protected_bytes(diegin_root) == before
    log_text = (diegin_root / "var" / "logs" / "diegin_audit.log").read_text(
        encoding="utf-8"
    )
    assert "[AUDIT-READONLY] observed tool=Bash exit=1" in log_text


def test_other_session_post_tool_is_observational_only_during_audit(tmp_path):
    assert POWERSHELL.is_file()
    _codex_home, diegin_root, env = _prepare_audit_root(tmp_path)
    env["CODEX_THREAD_ID"] = "repair-session"
    before = _protected_bytes(diegin_root)

    result = _run_hook(
        diegin_root,
        env,
        "diegin_post_tool.ps1",
        {
            "session_id": "repair-session",
            "tool_name": "Bash",
            "tool_input": {"command": "Get-Content audit-probe.txt"},
            "exit_code": 0,
            "tool_response": "read-only output",
        },
    )

    assert result.returncode == 0, (
        f"stdout={result.stdout}\nstderr={result.stderr}"
    )
    assert _protected_bytes(diegin_root) == before
    log_text = (diegin_root / "var" / "logs" / "diegin_audit.log").read_text(
        encoding="utf-8"
    )
    assert "[AUDIT-READONLY] global_observe session=repair-session" in log_text


def test_external_audit_blocks_write_capable_command(tmp_path):
    _codex_home, diegin_root, env = _prepare_audit_root(tmp_path)
    before = _protected_bytes(diegin_root)

    result = _run_hook(
        diegin_root,
        env,
        "diegin_pre_tool.ps1",
        {
            "session_id": SESSION_ID,
            "tool_name": "Bash",
            "tool_input": {
                "command": "Remove-Item -LiteralPath audit-probe.txt -Force"
            },
        },
    )

    assert result.returncode == 0
    decision = _last_json(result.stdout)
    specific = decision["hookSpecificOutput"]
    assert specific["permissionDecision"] == "deny"
    assert "外部只读审计" in specific["permissionDecisionReason"]
    assert _protected_bytes(diegin_root) == before


def test_external_audit_allows_declared_readonly_probes_without_apply(tmp_path):
    _codex_home, diegin_root, env = _prepare_audit_root(tmp_path)
    commands = [
        r"powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\sync.ps1 self-test",
        r"python engine\diegin_state_cleanup.py",
        r"powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\bin\diegin_doc_truth.ps1",
    ]
    for command in commands:
        result = _run_hook(
            diegin_root,
            env,
            "diegin_pre_tool.ps1",
            {
                "session_id": SESSION_ID,
                "tool_name": "Bash",
                "tool_input": {"command": command},
            },
        )
        assert result.returncode == 0, result.stderr
        specific = _last_json(result.stdout)["hookSpecificOutput"]
        assert "外部只读审计" not in str(
            specific.get("permissionDecisionReason") or ""
        )


def test_external_audit_denies_cleanup_apply(tmp_path):
    _codex_home, diegin_root, env = _prepare_audit_root(tmp_path)
    result = _run_hook(
        diegin_root,
        env,
        "diegin_pre_tool.ps1",
        {
            "session_id": SESSION_ID,
            "tool_name": "Bash",
            "tool_input": {
                "command": r"python engine\diegin_state_cleanup.py --apply"
            },
        },
    )
    assert result.returncode == 0
    specific = _last_json(result.stdout)["hookSpecificOutput"]
    assert specific["permissionDecision"] == "deny"
    assert "外部只读审计" in specific["permissionDecisionReason"]


def test_external_audit_does_not_bypass_existing_override(tmp_path):
    _codex_home, diegin_root, env = _prepare_audit_root(tmp_path)
    state_dir = diegin_root / "var" / "state"
    _write_json(
        state_dir / "dgen_overrides.json",
        [
            {
                "blocked_error_type": "tool_error_Bash",
                "strike_count": 2,
                "blocked_at": dt.datetime.now().astimezone().isoformat(),
                "reason": "existing protection",
                "escalated": False,
            }
        ],
    )

    result = _run_hook(
        diegin_root,
        env,
        "diegin_pre_tool.ps1",
        {
            "session_id": SESSION_ID,
            "tool_name": "Bash",
            "tool_input": {"command": "Get-Content audit-probe.txt"},
        },
    )

    assert result.returncode == 0
    specific = _last_json(result.stdout)["hookSpecificOutput"]
    assert specific["permissionDecision"] == "deny"
    assert "existing protection" in specific["permissionDecisionReason"]


def test_external_audit_target_change_reenables_normal_accounting(tmp_path):
    _codex_home, diegin_root, env = _prepare_audit_root(tmp_path)
    with (diegin_root / "engine" / "diegin_gate.py").open(
        "a", encoding="utf-8"
    ) as handle:
        handle.write("\n# target changed after audit begin\n")
    before = _protected_bytes(diegin_root)

    result = _run_hook(
        diegin_root,
        env,
        "diegin_post_tool.ps1",
        {
            "session_id": SESSION_ID,
            "tool_name": "Bash",
            "tool_input": {"command": "Get-Content audit-probe.txt"},
            "exit_code": 1,
            "error": "intentional external audit probe failure",
            "tool_response": "intentional external audit probe failure",
        },
    )

    assert result.returncode == 0
    assert _protected_bytes(diegin_root) == before
    log_text = (diegin_root / "var" / "logs" / "diegin_audit.log").read_text(
        encoding="utf-8"
    )
    assert "external_audit_mode_skip" not in log_text
