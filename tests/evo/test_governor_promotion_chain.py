"""Force-activation signals must reach the P4+ decision path."""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import call_diegin
from call_diegin import _apply_force_activate_priority
from evo import engine_state, runtime_state


def _db(tmp_path):
    db_path = tmp_path / "memory.db"
    con = sqlite3.connect(db_path)
    con.execute(
        "CREATE TABLE memory_units ("
        "uid TEXT PRIMARY KEY, space TEXT NOT NULL, text TEXT NOT NULL, "
        "source TEXT NOT NULL, path TEXT DEFAULT '', metadata TEXT DEFAULT '{}', "
        "timestamp REAL DEFAULT 0, embedding BLOB, strength REAL DEFAULT 1.0, "
        "status TEXT DEFAULT 'active', last_accessed REAL DEFAULT 0, "
        "access_count INTEGER DEFAULT 0)"
    )
    con.commit()
    con.close()
    return db_path


def test_force_activate_signal_is_published_with_round_and_ttl(tmp_path):
    db_path = _db(tmp_path)
    audit_events = []
    result = runtime_state.publish_force_activate_signals(
        [{"rule_id": "guard_rule", "hit_5rounds": 4, "won": False}],
        round_id=20,
        db_path=db_path,
        audit_fn=lambda event_type, extra: audit_events.append(
            (event_type, dict(extra))
        ) or {"ack": True},
    )
    assert result["ok"] is True
    assert audit_events == [(
        "signal_generated",
        {
            "round_id": 20,
            "client_request_id": "signal_generated:20:fa_guard_rule",
            "signal_id": "fa_guard_rule",
            "signal_type": "force_activate",
            "target_rule": "guard_rule",
            "ttl_rounds": 5,
            "observed": {
                "hit_5rounds": 4,
                "won": False,
                "won_basis": {},
            },
        },
    )]

    queue = engine_state.get_engine_state(
        "/signals/governor_queue", db_path=db_path
    )["value"]
    signal = next(item for item in queue if item["target_rule"] == "guard_rule")
    assert signal["issued_round"] == 20
    assert signal["ttl_rounds"] == 5
    assert signal["consumed"] is False

    active = runtime_state.active_force_activate_signals(
        round_id=24, db_path=db_path
    )
    expired = runtime_state.active_force_activate_signals(
        round_id=25, db_path=db_path
    )
    assert [item["target_rule"] for item in active] == ["guard_rule"]
    assert expired == []


def test_force_activate_signal_consumption_is_persisted_and_audited_once(tmp_path):
    db_path = _db(tmp_path)
    runtime_state.publish_force_activate_signals(
        [{"rule_id": "guard_rule", "hit_5rounds": 3, "won": True}],
        round_id=20,
        db_path=db_path,
        audit_fn=lambda _event_type, _extra: {"ack": True},
    )
    audits = []
    first = runtime_state.consume_force_activate_signals(
        ["fa_guard_rule"],
        round_id=21,
        db_path=db_path,
        audit_fn=lambda event_type, extra: audits.append(
            (event_type, dict(extra))
        ) or {"ack": True},
    )
    second = runtime_state.consume_force_activate_signals(
        ["fa_guard_rule"],
        round_id=21,
        db_path=db_path,
        audit_fn=lambda event_type, extra: audits.append(
            (event_type, dict(extra))
        ) or {"ack": True},
    )

    assert first["consumed"] == ["fa_guard_rule"]
    assert second["consumed"] == []
    assert audits == [(
        "signal_consumed",
        {
            "round_id": 21,
            "client_request_id": "signal_consumed:21:fa_guard_rule",
            "signal_id": "fa_guard_rule",
            "signal_type": "force_activate",
            "target_rule": "guard_rule",
            "consumed_round": 21,
        },
    )]
    queue = engine_state.get_engine_state(
        "/signals/governor_queue", db_path=db_path
    )["value"]
    signal = next(item for item in queue if item["signal_id"] == "fa_guard_rule")
    assert signal["consumed"] is True
    assert signal["consumed_round"] == 21


def test_force_activated_block_rule_escalates_p4_allow():
    rule = SimpleNamespace(
        id="guard_rule",
        action="block; use the verified path",
        severity="high",
        confidence=5.0,
    )
    queue = [{
        "signal_id": "fa_guard_rule",
        "type": "force_activate",
        "target_rule": "guard_rule",
        "issued_round": 20,
        "ttl_rounds": 5,
        "consumed": False,
    }]

    result = _apply_force_activate_priority(
        {
            "decision": "allow",
            "winning_rule_id": "",
            "winning_action": "",
            "reason": "ordinary allow",
        },
        [rule],
        queue,
        current_round=21,
    )

    assert result["decision"] == "block"
    assert result["winning_rule_id"] == "guard_rule"
    assert result["force_activated_signal"] == "fa_guard_rule"


def test_force_activation_round_clock_is_available():
    """The live pre_check path must resolve its round clock without swallowing NameError."""
    assert isinstance(call_diegin._round_now_safe(), int)


def test_force_activation_resolves_rule_outside_domain_loaded_set():
    """P4+ must still resolve an active target omitted by domain-load filtering."""
    rule = SimpleNamespace(
        id="guard_rule",
        action="block; use the verified path",
        severity="high",
        confidence=5.0,
    )
    queue = [{
        "signal_id": "fa_guard_rule",
        "type": "force_activate",
        "target_rule": "guard_rule",
        "issued_round": 20,
        "ttl_rounds": 5,
        "consumed": False,
    }]

    result = _apply_force_activate_priority(
        {
            "decision": "allow",
            "winning_rule_id": "",
            "winning_action": "",
            "reason": "ordinary allow",
        },
        [],
        queue,
        current_round=21,
        rule_resolver=lambda rule_id: rule if rule_id == "guard_rule" else None,
    )

    assert result["decision"] == "block"
    assert result["winning_rule_id"] == "guard_rule"


def test_force_rule_resolution_bypasses_domain_but_keeps_trigger_safety():
    rule = SimpleNamespace(
        id="guard_rule",
        action="block",
        severity="high",
        confidence=5.0,
        lifecycle_status="active",
        trigger_condition="tool_name == 'Bash'",
    )

    class _Engine:
        def get_interception_by_id(self, rule_id):
            return rule if rule_id == "guard_rule" else None

        def get_interceptions(self, active_only=False):
            return [rule]

        def _match_condition(self, condition, context):
            return context.get("tool_name") == "Bash"

    assert (
        call_diegin._resolve_force_activate_rule(
            _Engine(), "guard_rule", {"tool_name": "Bash"}
        )
        is rule
    )
    assert (
        call_diegin._resolve_force_activate_rule(
            _Engine(), "guard_rule", {"tool_name": "Read"}
        )
        is None
    )


def test_force_rule_resolution_keeps_staging_out_of_realtime_decisions():
    rule = SimpleNamespace(
        id="staged_rule",
        lifecycle_status="staging",
        trigger_condition="",
    )

    class _Engine:
        def get_interception_by_id(self, rule_id):
            return rule if rule_id == "staged_rule" else None

        def get_interceptions(self, active_only=False):
            return [rule]

        def _match_condition(self, condition, context):
            return True

    assert (
        call_diegin._resolve_force_activate_rule(_Engine(), "staged_rule", {})
        is None
    )


def test_live_force_activation_path_has_no_local_engine_shadow(monkeypatch):
    rule = SimpleNamespace(
        id="guard_rule",
        action="block",
        severity="high",
        confidence=5.0,
        lifecycle_status="active",
        trigger_condition="tool_name == 'Bash'",
    )

    class _Engine:
        def get_interception_by_id(self, rule_id):
            return rule if rule_id == "guard_rule" else None

        def get_interceptions(self, active_only=False):
            return [rule]

        def _match_condition(self, condition, context):
            return context.get("tool_name") == "Bash"

    queue = [{
        "signal_id": "fa_guard_rule",
        "type": "force_activate",
        "target_rule": "guard_rule",
        "issued_round": 20,
        "ttl_rounds": 5,
        "consumed": False,
    }]
    monkeypatch.setattr(call_diegin, "_round_now_safe", lambda: 21)
    monkeypatch.setattr(call_diegin, "_get_engine", lambda: _Engine())
    monkeypatch.setattr(call_diegin, "_append_audit", lambda _message: None)
    monkeypatch.setattr(
        runtime_state,
        "active_force_activate_signals",
        lambda round_id: queue if round_id == 21 else [],
    )
    consumed = []
    monkeypatch.setattr(
        runtime_state,
        "consume_force_activate_signals",
        lambda signal_ids, round_id: consumed.append(
            (list(signal_ids), round_id)
        ) or {"ok": True, "consumed": list(signal_ids)},
    )

    result = call_diegin._apply_live_force_activate_priority(
        {
            "decision": "allow",
            "winning_rule_id": "",
            "winning_action": "",
            "reason": "ordinary allow",
        },
        [],
        {"tool_name": "Bash"},
    )

    assert result["decision"] == "block"
    assert result["winning_rule_id"] == "guard_rule"
    assert result["signal_consumption"]["ok"] is True
    assert consumed == [(["fa_guard_rule"], 21)]

    p4plus = next(
        item for item in result["decision_chain"]
        if item["priority"] == "P4+"
    )
    assert p4plus["outcome"] == "selected"


def test_live_force_activation_skips_unavailable_round(monkeypatch):
    audit = []
    monkeypatch.setattr(call_diegin, "_round_now_safe", lambda: 0)
    monkeypatch.setattr(call_diegin, "_append_audit", audit.append)
    monkeypatch.setattr(
        runtime_state,
        "active_force_activate_signals",
        lambda round_id: (_ for _ in ()).throw(
            AssertionError("round-unavailable path must not query the queue")
        ),
    )

    result = call_diegin._apply_live_force_activate_priority(
        {
            "decision": "allow",
            "winning_rule_id": "",
            "winning_action": "",
            "reason": "ordinary allow",
        },
        [],
        {},
    )

    assert result["decision"] == "allow"
    assert audit == []


def test_force_activation_does_not_downgrade_existing_hard_block():
    rule = SimpleNamespace(
        id="force_rule",
        action="block",
        severity="high",
        confidence=5.0,
    )
    result = _apply_force_activate_priority(
        {
            "decision": "block",
            "winning_rule_id": "p1_guard",
            "winning_action": "block",
            "reason": "P1 hard block",
        },
        [rule],
        [{
            "target_rule": "force_rule",
            "issued_round": 20,
            "ttl_rounds": 5,
            "consumed": False,
        }],
        current_round=21,
    )

    assert result["decision"] == "block"
    assert result["winning_rule_id"] == "p1_guard"


def test_emergency_deep_review_auto_applies_staged_block(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "strikes_db.json").write_text(
        json.dumps({
            "repeated_failure": {
                "count": 2,
                "severity": "high",
                "last_seen": "2026-11-08T02:00:00",
                "last_detail": "repeat",
            }
        }),
        encoding="utf-8",
    )
    (state / "dgen_overrides.json").write_text("[]", encoding="utf-8")

    result = call_diegin.apply_emergency_deep_review(str(state))

    assert result["staged"]["total_staged"] == 1
    assert result["applied"]["new_blocks_created"] == 1
    overrides = json.loads(
        (state / "dgen_overrides.json").read_text(encoding="utf-8")
    )
    assert overrides[0]["blocked_error_type"] == "repeated_failure"
