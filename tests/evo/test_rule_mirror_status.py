"""Rule mirror lifecycle status must track the authoritative body."""
from __future__ import annotations

import sqlite3

from rule_engine import InterceptionRule, RuleEngine
from shalou.core import load_with_retry


def _outer_status(db_path, uid):
    con = sqlite3.connect(db_path)
    try:
        row = con.execute(
            "SELECT status FROM memory_units WHERE uid=?", (uid,)
        ).fetchone()
        return row[0] if row else None
    finally:
        con.close()


def test_single_rule_sync_updates_outer_lifecycle_status(
    tmp_path, isolated_paths
):
    storage = tmp_path / "shalou"
    core = load_with_retry(
        storage_path=str(storage), attempts=1, persist=True, spaces=["rule"]
    )
    engine = RuleEngine.__new__(RuleEngine)
    engine.rules_dir = tmp_path
    engine._shalou = core
    engine._interceptions = []
    engine._patterns = []
    engine._metas = []
    engine._precedents = []
    engine._dirty = set()
    engine._reopened_ids = set()

    rule = InterceptionRule(
        id="self_error_tool_error_Bash",
        trigger_condition="error_type=='tool_error_Bash'",
        action="self_check_and_avoid",
        severity="high",
        tags=["self_error"],
        confidence=5.0,
        source="auto_self_error",
        lifecycle_status="active",
        created_at="2026-11-06T00:00:00",
    )
    try:
        engine._sync_one_rule_to_shalou(rule)
        db_path = storage / "memory.db"
        assert _outer_status(db_path, "rule_self_error_tool_error_Bash") == "active"

        rule.lifecycle_status = "critical"
        engine._sync_one_rule_to_shalou(rule)
        assert _outer_status(db_path, "rule_self_error_tool_error_Bash") == "critical"

        rule.lifecycle_status = "active"
        engine._sync_one_rule_to_shalou(rule)
        assert _outer_status(db_path, "rule_self_error_tool_error_Bash") == "active"
    finally:
        core.close()
