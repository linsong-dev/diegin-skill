# -*- coding: utf-8 -*-
"""一二不过三·升级三步（定稿第三章）：dgen_fatal_errors 永久记录 + 人工介入通知
去时间化后，awaiting_human 常驻，只有人工确认或后续真实故障才能推进。
2026-08-13 完整终版细则
"""
import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "engine"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "engine", "evo"))

from evo.tracker import BehaviorTracker
from evo.rule_engine import RuleEngine
import evo.tracker as tracker_module
import evo.runtime_state as runtime_state


def _make_tracker(tmp_path, monkeypatch):
    eng = RuleEngine(rules_dir=str(tmp_path / "rules"))
    tr = BehaviorTracker(eng)
    sp = str(tmp_path / "strikes_db.json")
    monkeypatch.setattr(tr, "_strikes_db_path", lambda: sp)
    return tr


class _EscalationRuleEngineStub:
    def __init__(self):
        self.rule = SimpleNamespace(
            id="self_error_tool_error_Bash",
            lifecycle_status="active",
            triggered_count=0,
            last_triggered="",
            confidence=4.0,
        )

    def get_interception_by_id(self, rule_id):
        return self.rule if rule_id == self.rule.id else None

    def get_pattern_by_id(self, pattern_id):
        return None

    def update_interception(self, rule_id, **updates):
        if rule_id != self.rule.id:
            return
        for name, value in updates.items():
            setattr(self.rule, name, value)

    def save_all(self):
        return None


def _strike3(tr, et="test_escalation_x"):
    """连续 3 次同类错误 → 触发升级三步"""
    for _ in range(3):
        tr.record_self_error(et, "测试内部错误详情")
    return et


# ── 升级三步①：dgen_fatal_errors 永久记录 ──

def test_fatal_errors_recorded_on_third_breach(tmp_path, monkeypatch):
    tr = _make_tracker(tmp_path, monkeypatch)
    et = _strike3(tr)
    fatal = tr._load_json_safe(tr._fatal_errors_path(), {})
    assert et in fatal
    e = fatal[et]
    assert e.get("permanent") is True
    assert e.get("confidence") == 0.0
    assert e.get("strike_count") == 3
    assert e["prototype"]["rule_id"].startswith("self_error_")
    assert "trigger" in e["prototype"]


# ── 升级三步③：人工介入通知 ──

def test_human_escalation_has_no_wall_clock_deadline(tmp_path, monkeypatch):
    tr = _make_tracker(tmp_path, monkeypatch)
    et = _strike3(tr)
    esc = tr._load_json_safe(tr._human_escalation_path(), {})
    assert et in esc
    e = esc[et]
    assert e.get("status") == "awaiting_human"
    assert "deadline" not in e
    assert "不设时窗" in e.get("escalation_report", "")


def test_check_human_escalation_before_deadline_no_lock(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    tr = _make_tracker(tmp_path, monkeypatch)
    et = _strike3(tr)
    esc = tr._load_json_safe(tr._human_escalation_path(), {})
    esc[et]["deadline"] = (datetime.now() + timedelta(hours=1)).isoformat()
    tr._save_json_safe(tr._human_escalation_path(), esc)
    lockdown = tr.check_human_escalation()
    assert et not in lockdown
    assert tr._load_json_safe(tr._silent_lockdown_path(), {}).get(et) is None


def test_check_human_escalation_ignores_legacy_deadline(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    tr = _make_tracker(tmp_path, monkeypatch)
    et = _strike3(tr)
    esc = tr._load_json_safe(tr._human_escalation_path(), {})
    esc[et]["deadline"] = (datetime.now() - timedelta(minutes=1)).isoformat()
    tr._save_json_safe(tr._human_escalation_path(), esc)
    lockdown = tr.check_human_escalation()
    assert et in lockdown["awaiting"]
    assert lockdown["locked"] == []
    esc2 = tr._load_json_safe(tr._human_escalation_path(), {})
    assert esc2[et]["status"] == "awaiting_human"


# ── 人工确认 ──

def test_human_confirm_clears_escalation_and_lockdown(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    tr = _make_tracker(tmp_path, monkeypatch)
    et = _strike3(tr)
    esc = tr._load_json_safe(tr._human_escalation_path(), {})
    esc[et]["deadline"] = (datetime.now() - timedelta(minutes=1)).isoformat()
    tr._save_json_safe(tr._human_escalation_path(), esc)
    tr.check_human_escalation()
    r = tr.human_confirm(et, "已人工复核：根因为外部配置，调整策略")
    assert r["confirmed"] is True
    esc2 = tr._load_json_safe(tr._human_escalation_path(), {})
    assert esc2[et]["status"] == "confirmed"
    assert esc2[et].get("note", "") != ""
    assert et not in tr._load_json_safe(tr._silent_lockdown_path(), {})


def test_human_confirm_unknown_type(tmp_path, monkeypatch):
    tr = _make_tracker(tmp_path, monkeypatch)
    r = tr.human_confirm("no_such_error")
    assert r["confirmed"] is False


# ── 状态查询 ──

def test_get_escalation_status_awaiting_and_confirmed(tmp_path, monkeypatch):
    tr = _make_tracker(tmp_path, monkeypatch)
    et1 = _strike3(tr, "test_algo_x")
    et2 = _strike3(tr, "test_db_y")
    tr.human_confirm(et1, "人工已复核")
    tr.check_human_escalation()
    st = tr.get_escalation_status()
    awaiting = [a["error_type"] for a in st["awaiting"]]
    confirmed = [c["error_type"] for c in st["confirmed"]]
    assert et1 not in awaiting
    assert et2 in awaiting
    assert et1 in confirmed
    assert st["locked"] == []


def test_third_breach_writes_engine_state_lock(tmp_path, monkeypatch):
    tr = _make_tracker(tmp_path, monkeypatch)
    calls = []

    def fake_apply(error_type, **kwargs):
        calls.append((error_type, kwargs))
        return {"ok": True}

    monkeypatch.setattr(runtime_state, "apply_third_strike_lock", fake_apply)
    et = _strike3(tr, "test_engine_lock")

    assert calls
    assert calls[-1][0] == et


def test_human_confirm_clears_engine_state_lock(tmp_path, monkeypatch):
    import sqlite3

    tr = _make_tracker(tmp_path, monkeypatch)
    con = sqlite3.connect(tmp_path / "memory.db")
    try:
        con.execute(
            "CREATE TABLE memory_units ("
            "uid TEXT PRIMARY KEY, space TEXT NOT NULL, text TEXT NOT NULL, "
            "source TEXT NOT NULL, path TEXT DEFAULT '', metadata TEXT DEFAULT '{}', "
            "timestamp REAL DEFAULT 0, embedding BLOB, strength REAL DEFAULT 1.0, "
            "status TEXT DEFAULT 'active', last_accessed REAL DEFAULT 0, "
            "access_count INTEGER DEFAULT 0)"
        )
        con.execute(
            "INSERT INTO memory_units(uid,space,text,source) VALUES (?,?,?,?)",
            (
                "engine_state_doc",
                "engine_state",
                json.dumps(
                    {
                        "mode": {
                            "silent_lockout": {
                                "active": True,
                                "error_type": "manual_lock",
                            },
                            "conservative_running": {"active": False},
                        }
                    }
                ),
                "test",
            ),
        )
        con.commit()
    finally:
        con.close()

    tr.human_confirm("manual_lock", "人工复核完成")
    con = sqlite3.connect(tmp_path / "memory.db")
    try:
        text = con.execute(
            "SELECT text FROM memory_units WHERE uid='engine_state_doc'"
        ).fetchone()[0]
    finally:
        con.close()
    document = json.loads(text)
    assert document["mode"]["silent_lockout"]["active"] is False
    assert document["mode"]["silent_lockout"]["clear_reason"] == "manual"


@pytest.mark.parametrize("status", ["pending_dormant", "dormant"])
def test_verified_recidivism_opens_new_signature_window(
    tmp_path, monkeypatch, status
):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    strikes_path = state_dir / "strikes_db.json"
    tr = BehaviorTracker(_EscalationRuleEngineStub())
    monkeypatch.setattr(tr, "_strikes_db_path", lambda: str(strikes_path))
    monkeypatch.setattr(tr, "_generate_fix_plan", lambda *args, **kwargs: {})
    monkeypatch.setattr(tr, "_record_case_prototype", lambda *args, **kwargs: {})
    monkeypatch.setattr(tracker_module, "_diag", lambda message: None)
    monkeypatch.setattr(tracker_module, "_round_now_safe", lambda: 42)
    monkeypatch.setattr(
        tracker_module, "_audit_strike_lifetime_fold", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        tracker_module, "_audit_strike_window_reset", lambda *args, **kwargs: None
    )
    et = "tool_error_Bash"
    tr._save_json_safe(
        tr._strikes_db_path(),
        {
            et: {
                "count": 0,
                "bucket_count": 3,
                "first_seen": "2026-11-23T16:00:00",
                "last_seen": "2026-11-23T16:30:00",
                "severity": "high",
                "details": [],
                "last_seen_round": 1,
                "sig": "tool_error_bash|exit=<n>|exit=<n> (late)",
                "sig_count": 3,
                "status": status,
                "fix_status": "verified",
                "dormant_confirm": "required",
                "window_start_round": 1,
            }
        },
    )
    tr._save_json_safe(
        tr._human_escalation_path(),
        {
            et: {
                "status": "resolved_by_verify_fix",
                "resolved_by": "fix_verified",
            }
        },
    )

    result = tr.record_self_error(
        et,
        detail="exit=1 (late)",
        task_context={"severity": "high"},
    )

    entry = tr._load_strikes_db()[et]
    escalation = tr._load_json_safe(tr._human_escalation_path(), {})
    assert result["action"] == "first_warning"
    assert result["strike"] == 1
    assert entry["status"] == "active"
    assert entry["fix_status"] == "pending_reverify"
    assert entry["wake_reason"] == "recidivism"
    assert entry["count"] == 1
    assert entry["sig_count"] == 1
    assert escalation[et]["status"] == "resolved_by_verify_fix"
