"""Verification runners must wait briefly for concurrent verification."""
from __future__ import annotations

import ast
from pathlib import Path


ENGINE = Path(__file__).resolve().parents[2] / "engine"


def _verification_acquire_calls(filename: str) -> list[ast.Call]:
    source = (ENGINE / filename).read_text(encoding="utf-8-sig")
    tree = ast.parse(source, filename=filename)
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and node.func.attr == "acquire":
            calls.append(node)
    return calls


def test_verification_runners_use_bounded_lock_wait():
    for filename in ("diegin_self_check.py", "diegin_gate.py"):
        calls = _verification_acquire_calls(filename)
        waiting = []
        for call in calls:
            keywords = {item.arg: item.value for item in call.keywords}
            attempts = keywords.get("attempts")
            delay = keywords.get("retry_delay")
            if (
                isinstance(attempts, ast.Constant)
                and isinstance(attempts.value, int)
                and attempts.value >= 30
                and isinstance(delay, ast.Constant)
                and isinstance(delay.value, (int, float))
                and delay.value > 0
            ):
                waiting.append(call)
        assert waiting, f"{filename} must wait for the active verification"
