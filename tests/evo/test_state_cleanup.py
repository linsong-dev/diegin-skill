from __future__ import annotations

import json
from pathlib import Path

import diegin_state_cleanup


def _write(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def test_cleanup_preserves_colliding_archive_history(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setattr(diegin_state_cleanup, "STATE", str(state_dir))
    _write(
        state_dir / "strikes_db.json",
        {
            "command_failure": {
                "status": "dormant",
                "fix_status": "verified",
                "count": 0,
            },
            "keep_me": {
                "status": "active",
                "fix_status": "pending_verify",
            },
        },
    )
    original_archive = {
        "command_failure": {
            "archived_at": "2026-01-01T00:00:00",
            "legacy": True,
        }
    }
    _write(state_dir / "strikes_db_archive.json", original_archive)

    assert diegin_state_cleanup.main(["--apply"]) == 0

    live = json.loads((state_dir / "strikes_db.json").read_text(encoding="utf-8"))
    archived = json.loads(
        (state_dir / "strikes_db_archive.json").read_text(encoding="utf-8")
    )
    assert live == {
        "keep_me": {
            "status": "active",
            "fix_status": "pending_verify",
        }
    }
    assert archived["command_failure"] == original_archive["command_failure"]
    moved_keys = [
        key for key in archived
        if key.startswith("command_failure__") and key != "command_failure"
    ]
    assert len(moved_keys) == 1
    moved = archived[moved_keys[0]]
    assert moved["archive_original_key"] == "command_failure"
    assert moved["archive_reason"] == "resolved_dormant_cleanup"
    assert list(state_dir.glob("strikes_db.json.bak_cleanup_*"))
    archive_backups = list(state_dir.glob("strikes_db_archive.json.bak_cleanup_*"))
    assert len(archive_backups) == 1
    assert json.loads(archive_backups[0].read_text(encoding="utf-8")) == original_archive


def test_cleanup_is_idempotent_after_collision_safe_apply(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setattr(diegin_state_cleanup, "STATE", str(state_dir))
    _write(
        state_dir / "strikes_db.json",
        {"command_failure": {"status": "dormant", "fix_status": "verified"}},
    )
    _write(
        state_dir / "strikes_db_archive.json",
        {"command_failure": {"legacy": True}},
    )

    assert diegin_state_cleanup.main(["--apply"]) == 0
    before = (state_dir / "strikes_db_archive.json").read_bytes()
    assert diegin_state_cleanup.main(["--apply"]) == 0
    after = (state_dir / "strikes_db_archive.json").read_bytes()

    assert after == before
