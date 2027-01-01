# -*- coding: utf-8 -*-
# This regression fixture is exercised before sync.ps1 deploys the runtime copy.
from __future__ import annotations

import json
from pathlib import Path

import change_validation


def _workspace(tmp_path: Path) -> tuple[Path, Path, str]:
    root = tmp_path / "repo"
    state = root / "var" / "state"
    (root / "engine").mkdir(parents=True)
    (root / "hooks").mkdir()
    (root / "config").mkdir()
    (root / "engine" / "runner.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "hooks" / "post.ps1").write_text("Write-Output ok\n", encoding="utf-8")
    (root / "config" / "settings.toml").write_text("enabled = true\n", encoding="utf-8")
    state.mkdir(parents=True)
    task_id = "task_validation_test"
    (state / "current_intent.json").write_text(json.dumps({
        "task_id": task_id,
        "turn_id": "turn-1",
        "prompt": "修改钩子并检查沙漏检索",
    }, ensure_ascii=False), encoding="utf-8")
    (state / "constancy_tasks.json").write_text(json.dumps({
        task_id: {
            "task_id": task_id,
            "status": "paused",
            "blocker_report": "",
            "context": {},
        }
    }, ensure_ascii=False), encoding="utf-8")
    (state / "constancy_sessions.json").write_text(json.dumps({
        "current": "session-1",
        "sessions": {
            "session-1": {
                "task_ids": [task_id],
                "last_seen": "2026-11-02T00:00:00",
            }
        },
    }, ensure_ascii=False), encoding="utf-8")
    return root, state, task_id


def _payload() -> dict:
    return {
        "session_id": "session-1",
        "turn_id": "turn-1",
        "tool_name": "apply_patch",
        "tool_input": {
            "patch": (
                "*** Begin Patch\n"
                "*** Update File: engine/runner.py\n"
                "@@\n"
                "-VALUE = 1\n"
                "+VALUE = 2\n"
                "*** End Patch\n"
            )
        },
        "command": "apply_patch engine/runner.py",
    }


def test_mark_binds_task_and_extracts_changed_path(tmp_path: Path) -> None:
    root, state, task_id = _workspace(tmp_path)

    result = change_validation.mark_change(
        _payload(), root=root, state_dir=state
    )

    assert result["status"] == "marked"
    assert result["task_id"] == task_id
    pending = json.loads(
        (state / "dgen_validation_pending.json").read_text(encoding="utf-8")
    )
    episode = pending["episodes"][task_id]
    assert episode["changed_paths"] == ["engine/runner.py"]
    assert episode["source_health_required"] is True


def test_mark_accepts_precomputed_hash_without_raw_command(tmp_path: Path) -> None:
    root, state, task_id = _workspace(tmp_path)
    payload = _payload()
    payload["changed_paths"] = ["engine/runner.py"]
    payload.pop("command")
    payload.pop("tool_input")
    payload["command_hash"] = "0123456789abcdef"

    result = change_validation.mark_change(payload, root=root, state_dir=state)

    assert result["task_id"] == task_id
    pending = json.loads(
        (state / "dgen_validation_pending.json").read_text(encoding="utf-8")
    )
    episode = pending["episodes"][task_id]
    assert episode["command_hashes"] == ["0123456789abcdef"]


def test_mark_cli_payload_file_preserves_utf8_json(tmp_path: Path) -> None:
    payload_file = tmp_path / "payload.json"
    payload = {
        "session_id": "session-utf8",
        "turn_id": "turn-utf8",
        "task_id": "task-utf8",
        "tool_name": "apply_patch",
        "changed_paths": ["engine/中文路径.py"],
        "command": "PowerShell → Python：保留引号 \" 和反斜杠 \\",
    }
    payload_file.write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8-sig",
    )

    assert change_validation._read_stdin_json(str(payload_file)) == payload


def test_mark_ignores_unbound_current_intent(tmp_path: Path) -> None:
    root, state, _ = _workspace(tmp_path)
    (state / "current_intent.json").write_text(json.dumps({
        "task_id": "task_from_another_session",
        "turn_id": "other-turn",
        "prompt": "另一个并行任务",
    }, ensure_ascii=False), encoding="utf-8")

    result = change_validation.mark_change(
        _payload(), root=root, state_dir=state
    )

    assert result["task_id"] == "task_validation_test"
    pending = json.loads(
        (state / "dgen_validation_pending.json").read_text(encoding="utf-8")
    )
    assert "task_from_another_session" not in pending["episodes"]


def test_passed_validation_records_one_final_state(tmp_path: Path) -> None:
    root, state, task_id = _workspace(tmp_path)
    change_validation.mark_change(_payload(), root=root, state_dir=state)

    result = change_validation.finalize_pending(
        root=root,
        state_dir=state,
        session_id="session-1",
        turn_id="turn-1",
        check_runner=lambda _root: {
            "passed": True,
            "command": change_validation.CHECK_COMMAND,
            "exit_code": 0,
            "status": "ok",
            "failed_checks": [],
            "reason": "",
        },
        source_probe=lambda: {
            "required": True,
            "ok": True,
            "source": "shalou",
            "loaded": True,
            "mode": "normal",
        },
    )

    assert result["status"] == "passed"
    assert result["delivery"] == "normal"
    log = json.loads(
        (state / "dgen_episode_validation_log.json").read_text(encoding="utf-8")
    )
    assert len(log["records"]) == 1
    record = log["records"][0]
    assert record["task_id"] == task_id
    assert record["check"]["command"] == change_validation.CHECK_COMMAND
    assert record["final_state"]["status"] == "passed"
    assert record["final_state"]["state_hash"]
    task = json.loads(
        (state / "constancy_tasks.json").read_text(encoding="utf-8")
    )[task_id]
    assert task["last_validation"]["validation_id"] == result["validation_id"]


def test_forced_check_failure_blocks_delivery_and_preserves_reason(
    tmp_path: Path,
) -> None:
    root, state, task_id = _workspace(tmp_path)
    change_validation.mark_change(_payload(), root=root, state_dir=state)

    result = change_validation.finalize_pending(
        root=root,
        state_dir=state,
        session_id="session-1",
        turn_id="turn-1",
        check_runner=lambda _root: {
            "passed": False,
            "command": change_validation.CHECK_COMMAND,
            "exit_code": 1,
            "status": "FAIL",
            "failed_checks": ["forced_validation_failure"],
            "reason": "self_check failed: forced_validation_failure",
        },
        source_probe=lambda: {
            "required": True,
            "ok": True,
            "source": "shalou",
            "loaded": True,
            "mode": "normal",
        },
    )

    assert result["status"] == "failed"
    assert result["delivery"] == "blocked"
    assert "forced_validation_failure" in result["failure_reason"]
    record = json.loads(
        (state / "dgen_episode_validation_log.json").read_text(encoding="utf-8")
    )["records"][0]
    assert record["final_state"]["delivery"] == "blocked"
    assert record["failure_reason"]
    task = json.loads(
        (state / "constancy_tasks.json").read_text(encoding="utf-8")
    )[task_id]
    assert task["status"] == "blocked"
    assert task["blocker_report"].startswith(
        change_validation.VALIDATION_FAILURE_PREFIX
    )
    assert "forced_validation_failure" in task["blocker_report"]


def test_session_binding_ignores_concurrent_current_intent_switch(
    tmp_path: Path,
) -> None:
    root, state, task_id = _workspace(tmp_path)
    change_validation.mark_change(_payload(), root=root, state_dir=state)
    (state / "current_intent.json").write_text(json.dumps({
        "task_id": "task_from_another_automation",
        "turn_id": "other-turn",
        "prompt": "concurrent automation",
    }, ensure_ascii=False), encoding="utf-8")

    result = change_validation.finalize_pending(
        root=root,
        state_dir=state,
        session_id="session-1",
        turn_id="turn-1",
        check_runner=lambda _root: {
            "passed": True,
            "command": change_validation.CHECK_COMMAND,
            "exit_code": 0,
            "status": "ok",
            "failed_checks": [],
            "reason": "",
        },
        source_probe=lambda: {
            "required": True,
            "ok": True,
            "source": "shalou",
            "loaded": True,
            "mode": "normal",
        },
    )

    assert result["status"] == "passed"
    assert result["task_id"] == task_id


def test_new_change_supersedes_prior_validation_acceptance(tmp_path: Path) -> None:
    root, state, task_id = _workspace(tmp_path)
    tasks_path = state / "constancy_tasks.json"
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
    tasks[task_id]["last_validation"] = {
        "validation_id": "validation-old",
        "status": "passed",
        "state_hash": "old-state",
    }
    tasks_path.write_text(
        json.dumps(tasks, ensure_ascii=False), encoding="utf-8"
    )

    change_validation.mark_change(_payload(), root=root, state_dir=state)

    updated = json.loads(tasks_path.read_text(encoding="utf-8"))[task_id]
    assert updated["last_validation"]["status"] == "superseded"
    assert updated["context"]["last_validation_status"] == "superseded"
    assert updated["context"]["validation_dirty_at"]
