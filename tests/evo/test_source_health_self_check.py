import os
import sys

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "..", "engine"))

from diegin_self_check import _source_health_observation


def test_realtime_degraded_cannot_be_reported_as_green():
    snapshot, realtime, ok = _source_health_observation(
        {
            "ok": True,
            "ts": "probe-time",
            "state": {
                "mode": "degraded",
                "consecutive_failed_rounds": 3,
                "last_failure_reason": "timeout",
                "recovery_progress": "1/3",
                "degraded_at": "degrade-time",
            },
        },
        "snapshot-time",
    )
    assert ok is False
    assert snapshot == {"ts": "snapshot-time", "probe_ts": "probe-time"}
    assert realtime["mode"] == "degraded"
    assert realtime["recovery_progress"] == "1/3"


def test_realtime_normal_carries_snapshot_time():
    snapshot, realtime, ok = _source_health_observation(
        {
            "ok": True,
            "ts": "probe-time",
            "state": {"mode": "normal", "recovery_progress": "3/3"},
        },
        "snapshot-time",
    )
    assert ok is True
    assert snapshot["ts"] == "snapshot-time"
    assert realtime["mode"] == "normal"
