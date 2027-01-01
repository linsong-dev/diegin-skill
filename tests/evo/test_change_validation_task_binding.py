"""Stop must recover a task binding established after PostToolUse changed."""
from __future__ import annotations

import json
from pathlib import Path

import change_validation


def _unbound_workspace(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "repo"
    state = root / "var" / "state"
    (root / "engine").mkdir(parents=True)
    (root / "hooks").mkdir()
    (root / "config").mkdir()
    (root / "engine" / "runner.py").write_text("VALUE = 1\n", encoding="utf-8")
    state.mkdir(parents=True)
    (state / "constancy_tasks.json").write_text("{}", encoding="utf-8")
    (state / "constancy_sessions.json").write_text(
        json.dumps({"sessions": {}}),
        encoding="utf-8",
    )
    (state / "current_intent.json").write_text(
        json.dumps(
            {
                "task_id": "",
                "session_id": "session-1",
                "turn_id": "turn-1",
                "prompt": "修复钩子验证",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return root, state


def _mark_unbound(
    root: Path,
    state: Path,
    *,
    turn_id: str = "turn-1",
) -> dict:
    return change_validation.mark_change(
        {
            "session_id": "session-1",
            "turn_id": turn_id,
            "tool_name": "apply_patch",
            "tool_input": {"path": "engine/runner.py"},
        },
        root=root,
        state_dir=state,
    )


def _pass_check(_root: Path) -> dict:
    return {
        "passed": True,
        "command": "fake-check",
        "exit_code": 0,
        "status": "ok",
        "failed_checks": [],
    }


def test_finalize_recovers_task_from_live_session_binding(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    state = root / "var" / "state"
    (root / "engine").mkdir(parents=True)
    (root / "hooks").mkdir()
    (root / "config").mkdir()
    (root / "engine" / "runner.py").write_text("VALUE = 1\n", encoding="utf-8")
    state.mkdir(parents=True)
    task_id = "task_validation_test"
    (state / "constancy_tasks.json").write_text(
        json.dumps(
            {
                task_id: {
                    "task_id": task_id,
                    "status": "paused",
                    "blocker_report": "",
                    "context": {},
                }
            }
        ),
        encoding="utf-8",
    )
    (state / "constancy_sessions.json").write_text(
        json.dumps({"sessions": {}}),
        encoding="utf-8",
    )

    marked = change_validation.mark_change(
        {
            "session_id": "session-1",
            "turn_id": "turn-1",
            "tool_name": "apply_patch",
            "tool_input": {"path": "engine/runner.py"},
        },
        root=root,
        state_dir=state,
    )
    assert marked["task_id"] == ""

    (state / "constancy_sessions.json").write_text(
        json.dumps(
            {
                "sessions": {
                    "session-1": {
                        "task_ids": [task_id],
                        "last_seen": "2026-11-06T15:00:00",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    tasks_path = state / "constancy_tasks.json"
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
    tasks[task_id]["status"] = "completed"
    tasks_path.write_text(json.dumps(tasks), encoding="utf-8")

    result = change_validation.finalize_pending(
        root=root,
        state_dir=state,
        session_id="session-1",
        turn_id="turn-1",
        check_runner=lambda _root: {
            "passed": True,
            "command": "fake-check",
            "exit_code": 0,
            "status": "ok",
            "failed_checks": [],
        },
    )

    assert result["status"] == "passed"
    assert result["task_id"] == task_id
    assert result["failure_reason"] == ""


def test_finalize_accepts_stable_session_turn_episode_without_task(
    tmp_path: Path,
) -> None:
    root, state = _unbound_workspace(tmp_path)
    marked = _mark_unbound(root, state)
    assert marked["task_id"] == ""

    result = change_validation.finalize_pending(
        root=root,
        state_dir=state,
        session_id="session-1",
        turn_id="turn-1",
        check_runner=_pass_check,
    )

    assert result["status"] == "passed"
    assert result["delivery"] == "normal"
    assert result["failure_reason"] == ""
    assert result["binding_kind"] == "session_turn"

    record = json.loads(
        (state / "dgen_episode_validation_log.json").read_text(encoding="utf-8")
    )["records"][-1]
    assert record["task_id"] == ""
    assert record["binding_kind"] == "session_turn"


def test_exact_unbound_turn_does_not_steal_stale_session_task(
    tmp_path: Path,
) -> None:
    root, state = _unbound_workspace(tmp_path)
    stale_task_id = "task_stale_session_work"
    (state / "constancy_tasks.json").write_text(
        json.dumps(
            {
                stale_task_id: {
                    "task_id": stale_task_id,
                    "status": "blocked",
                    "blocker_report": "old failure",
                    "context": {
                        "session_id": "session-1",
                        "turn_id": "old-turn",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    (state / "constancy_sessions.json").write_text(
        json.dumps(
            {
                "sessions": {
                    "session-1": {
                        "task_ids": [stale_task_id],
                        "last_seen": "2026-11-23T12:00:00",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    marked = _mark_unbound(root, state)
    assert marked["task_id"] == ""

    result = change_validation.finalize_pending(
        root=root,
        state_dir=state,
        session_id="session-1",
        turn_id="turn-1",
        check_runner=_pass_check,
    )

    assert result["status"] == "passed"
    assert result["task_id"] == ""
    assert result["binding_kind"] == "session_turn"


def test_task_matched_legacy_intent_keeps_prompt_health_requirement(
    tmp_path: Path,
) -> None:
    root, state = _unbound_workspace(tmp_path)
    task_id = "task_legacy_intent"
    (state / "constancy_tasks.json").write_text(
        json.dumps(
            {
                task_id: {
                    "task_id": task_id,
                    "status": "paused",
                    "blocker_report": "",
                    "context": {},
                }
            }
        ),
        encoding="utf-8",
    )
    (state / "constancy_sessions.json").write_text(
        json.dumps(
            {
                "sessions": {
                    "session-1": {
                        "task_ids": [task_id],
                        "last_seen": "2026-11-23T12:00:00",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (state / "current_intent.json").write_text(
        json.dumps(
            {
                "task_id": task_id,
                "turn_id": "turn-1",
                "prompt": "修改钩子并检查沙漏检索",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    marked = _mark_unbound(root, state)

    assert marked["task_id"] == task_id
    pending = json.loads(
        (state / "dgen_validation_pending.json").read_text(encoding="utf-8")
    )["episodes"]
    assert pending[task_id]["source_health_required"] is True


def test_finalize_blocks_when_task_and_episode_identity_are_missing(
    tmp_path: Path,
) -> None:
    root, state = _unbound_workspace(tmp_path)
    intent_path = state / "current_intent.json"
    intent = json.loads(intent_path.read_text(encoding="utf-8"))
    intent["turn_id"] = ""
    intent_path.write_text(json.dumps(intent, ensure_ascii=False), encoding="utf-8")
    marked = _mark_unbound(root, state, turn_id="")
    assert marked["task_id"] == ""

    result = change_validation.finalize_pending(
        root=root,
        state_dir=state,
        session_id="session-1",
        turn_id="",
        check_runner=_pass_check,
    )

    assert result["status"] == "failed"
    assert result["delivery"] == "blocked"
    assert result["binding_kind"] == "missing"
    assert result["failure_reason"] == "episode_identity_missing"
