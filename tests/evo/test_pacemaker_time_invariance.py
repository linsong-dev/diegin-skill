from __future__ import annotations

from pathlib import Path
import inspect
import sys


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "engine"
EVO = ENGINE / "evo"
for path in (ENGINE, EVO):
    value = str(path)
    if value not in sys.path:
        sys.path.insert(0, value)


def test_classify_downtime_is_observation_only(monkeypatch):
    import closure
    from pacemaker import PaceMaker

    def _forbidden_closure():
        raise AssertionError("classify() must not mutate closure state")

    monkeypatch.setattr(closure, "get_closure", _forbidden_closure)
    pm = PaceMaker(downtime_start="00:00", downtime_end="23:59")
    pm.downtime_start = "00:00"
    pm.downtime_end = "23:59"
    result = pm.classify({"task": "日常提交"})
    assert result["channel"] == "normal"
    assert result["time_hint_only"] is True
    source = inspect.getsource(PaceMaker._check_downtime)
    assert "cleanup_old" not in source
    assert "get_closure" not in source


def test_deep_task_not_suppressed_inside_downtime_window():
    from pacemaker import PaceMaker

    pm = PaceMaker(downtime_start="00:00", downtime_end="23:59")
    pm.downtime_start = "00:00"
    pm.downtime_end = "23:59"
    result = pm.classify({"task": "分析现状并设计整改方案"})
    assert result["channel"] == "full_path"
    assert result["action"] == "trigger_deep_review"
    assert result["downtime"] is True
    assert result["time_hint_only"] is True
    assert pm.should_skip_deep_review({"task": "分析现状并设计整改方案"}) is False


def test_closure_maintenance_is_round_only(monkeypatch):
    import closure
    import evo.closure as evo_closure
    import evo.holder as evo_holder
    from pacemaker import PaceMaker

    class FakeClosure:
        def __init__(self):
            self.cleanup_args = None
            self.closed = []
            self.items = [
                {"id": "old", "opened_round": 1},
                {"id": "young", "opened_round": 99},
            ]

        def cleanup_old(self, **kwargs):
            self.cleanup_args = kwargs
            return 0

        def get_open_items(self):
            return list(self.items)

        def close(self, item_id, *args, **kwargs):
            self.closed.append((item_id, args, kwargs))

    fake = FakeClosure()
    monkeypatch.setattr(closure, "get_closure", lambda: fake)
    monkeypatch.setattr(evo_closure, "get_closure", lambda: fake)
    monkeypatch.setattr(evo_holder, "round_now", lambda: 100)

    result = PaceMaker().run_closure_maintenance()
    assert result["ok"] is True
    assert result["round"] == 100
    assert fake.cleanup_args["max_age_days"] == 0
    assert fake.cleanup_args["rounds_only"] is True
    assert [record[0] for record in fake.closed] == ["old"]
    assert fake.closed[0][2]["round_no"] == 100

    maintenance_source = inspect.getsource(PaceMaker.run_closure_maintenance)
    assert "rounds_only=True" in maintenance_source
    main_source = (ROOT / "engine" / "evo" / "main.py").read_text(
        encoding="utf-8-sig"
    )
    assert "run_closure_maintenance()" in main_source
