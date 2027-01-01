# -*- coding: utf-8 -*-
from evo import error_detector


class _Tracker:
    def __init__(self):
        self.calls = []

    def record_self_error(self, **kwargs):
        self.calls.append(kwargs)
        return {"action": "suppressed_for_test"}


def _detector():
    tracker = _Tracker()
    detector = error_detector.ErrorDetector()
    detector._tracker = tracker
    return detector, tracker


def test_compact_collaboration_names_are_normalized():
    assert error_detector._coordination_action("collaborationlist_agents") == "list_agents"
    assert error_detector._coordination_action(
        "functions.collaboration.wait_agent"
    ) == "wait_agent"


def test_readonly_collaboration_never_records_a_strike():
    detector, tracker = _detector()

    result = detector.detect_and_record(
        {
            "op": "cmd",
            "tool_name": "collaborationlist_agents",
            "exit": 1,
            "cmd": "",
            "out": "failed",
            "err": "failed",
        },
        baseline={},
    )

    assert result is None
    assert tracker.calls == []
    assert detector._exempt_reason == "coordination_readonly"


def test_mutable_collaboration_uses_its_own_error_category():
    detector, tracker = _detector()

    result = detector.detect_and_record(
        {
            "op": "cmd",
            "tool_name": "collaborationspawn_agent",
            "exit": 1,
            "cmd": "",
            "out": "",
            "err": "failed",
        },
        baseline={},
    )

    assert result["error"] == "tool_error_coordination"
    assert tracker.calls[0]["error_type"] == "tool_error_coordination"


def test_bash_failure_keeps_the_command_failure_path():
    detector, tracker = _detector()

    result = detector.detect_and_record(
        {
            "op": "cmd",
            "tool_name": "Bash",
            "exit": 1,
            "cmd": "python -c \"raise SystemExit(1)\"",
            "out": "",
            "err": "",
        },
        baseline={},
    )

    assert result["error"] == "command_failure"
    assert result["error"] != "tool_error_coordination"
    assert tracker.calls[0]["error_type"] == "command_failure"
