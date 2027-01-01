"""Formal maintenance commands must remain available while a repair lock is active."""
from __future__ import annotations

import call_diegin


def test_audit_staging_is_a_repair_channel() -> None:
    assert (
        call_diegin._repair_channel_hit(
            "python engine/call_diegin.py audit_staging"
        )
        == "audit_staging"
    )


def test_ordinary_command_is_not_a_repair_channel() -> None:
    assert call_diegin._repair_channel_hit("git status --short --branch") == ""
