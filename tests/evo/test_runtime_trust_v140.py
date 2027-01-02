"""Runtime trust-state contracts introduced by spec v1.4.0."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_pretool_fastpath_is_round_and_trust_bounded():
    text = (ROOT / "hooks" / "diegin_pre_tool.ps1").read_text(
        encoding="utf-8-sig"
    )
    assert "TotalSeconds -lt 120" not in text
    assert "$fpv.trust_state -eq \"verified\"" in text
    assert "[int]$fpv.round -eq $fastPathRound" in text
    assert "$trustedAllow" in text
    assert "本次放行但不进入快速通道" in text


def test_contract_parse_failure_is_explicitly_unverified():
    contract = ROOT / "engine" / "contract.py"
    completed = subprocess.run(
        [sys.executable, str(contract)],
        input='{"contract":"1.0","event":"tool_pre"}X',
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=20,
    )
    assert completed.returncode == 0
    payload = json.loads(completed.stdout)
    assert payload["decision"] == "allow"
    assert payload["trust_state"] == "unverified"
    assert payload["error_code"] == "CONTRACT_PARSE_ERROR"


def test_contract_budget_fits_host_hook_budget():
    text = (ROOT / "engine" / "contract.py").read_text(encoding="utf-8")
    assert "def _run(py, engine_py, mode, payload: dict, timeout=25)" in text
