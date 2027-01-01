"""v1.3.5 Shalou read/write boundary for Diegin rule-engine callers."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "engine"))

import shalou.core as shalou_core

from evo.rule_engine import RuleEngine


def test_rule_engine_does_not_load_legacy_state(monkeypatch):
    captured = {}

    def _load(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(shalou_core, "load_with_retry", _load)
    engine = object.__new__(RuleEngine)
    engine._shalou = None
    engine._init_shalou()

    spaces = set(captured["spaces"])
    assert engine._shalou is not None
    assert "state" not in spaces
    assert "raw_file" not in spaces
    assert "engine_state" not in spaces
    assert {"rule", "pattern", "trade", "goal", "verification"} <= spaces


def test_rule_engine_legacy_state_sync_is_noop():
    engine = object.__new__(RuleEngine)
    assert engine._shalou_sync_strikes({"probe": {"count": 3}})["skipped"] == (
        "legacy_state_space_removed"
    )
    assert engine._shalou_sync_state({"active_rules": 1})["skipped"] == (
        "legacy_state_space_removed"
    )
