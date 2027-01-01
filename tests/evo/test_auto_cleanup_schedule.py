from __future__ import annotations

import json
import os
import sqlite3
import sys
import types

import diegin_cron
import due_tasks
import shalou_compaction
import shalou_maintenance


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def test_cleanup_jobs_are_round_scheduled_and_registered():
    assert due_tasks.DUE_ROUNDS["shalou_maintenance"] == 20
    assert due_tasks.DUE_ROUNDS["state_cleanup"] == 20
    assert due_tasks.DUE_ROUNDS["shalou_compaction"] == 40
    assert "shalou_maintenance" in due_tasks.PRIORITY
    assert "state_cleanup" in due_tasks.PRIORITY
    assert "shalou_compaction" in due_tasks.PRIORITY
    assert "shalou_maintenance" in due_tasks.DETACHED_JOBS
    assert "shalou_compaction" in due_tasks.DETACHED_JOBS
    assert "shalou_maintenance" in diegin_cron.JOBS
    assert "state_cleanup" in diegin_cron.JOBS
    assert "shalou_compaction" in diegin_cron.JOBS


def test_shalou_maintenance_soft_dormants_oldest_and_is_idempotent(
    isolated_paths, monkeypatch, capsys
):
    db_path = isolated_paths["default_db"]
    con = sqlite3.connect(db_path)
    try:
        for index in range(5):
            con.execute(
                "INSERT INTO memory_units "
                "(uid, space, text, source, timestamp, strength, status, metadata) "
                "VALUES (?, 'state', ?, 'hook_pre_tool', ?, 1.0, 'active', '{}')",
                ("unit-%d" % index, "entry-%d" % index, float(index)),
            )
        con.commit()
    finally:
        con.close()

    fake_integration = types.ModuleType("shalou.diegin_integration")
    fake_integration.memory_decay = lambda round_no=None: {
        "round": round_no,
        "dry_run": False,
    }
    fake_mapping = types.ModuleType("evo.mapping_lock")
    fake_mapping.check = lambda: {"ok": True}
    monkeypatch.setitem(sys.modules, "shalou.diegin_integration", fake_integration)
    monkeypatch.setitem(sys.modules, "evo.mapping_lock", fake_mapping)
    monkeypatch.setitem(
        shalou_maintenance.RETENTION_UNITS,
        "hook_pre_tool",
        2,
    )

    assert shalou_maintenance.main(["--apply", "--round", "77"]) == 0
    output = capsys.readouterr().out
    assert "RESULT " in output
    first_result = json.loads(output.split("RESULT ", 1)[1].splitlines()[0])
    assert first_result["ok"] is True
    assert first_result["applied"] == 3
    assert first_result["active_before"] == 5
    assert first_result["active_after"] == 2

    con = sqlite3.connect(db_path)
    try:
        active = con.execute(
            "SELECT COUNT(*) FROM memory_units "
            "WHERE source='hook_pre_tool' AND status='active'"
        ).fetchone()[0]
        dormant = con.execute(
            "SELECT COUNT(*) FROM memory_units "
            "WHERE source='hook_pre_tool' AND status='dormant'"
        ).fetchone()[0]
    finally:
        con.close()
    assert active == 2
    assert dormant == 3

    assert shalou_maintenance.main(["--apply", "--round", "78"]) == 0
    second_output = capsys.readouterr().out
    second_result = json.loads(
        second_output.split("RESULT ", 1)[1].splitlines()[0]
    )
    assert second_result["applied"] == 0


def test_state_cleanup_helper_emits_machine_result(isolated_paths):
    state_dir = isolated_paths["state_dir"]
    _write_json(
        state_dir / "strikes_db.json",
        {
            "resolved": {
                "status": "dormant",
                "fix_status": "verified",
                "count": 0,
            },
            "active": {
                "status": "active",
                "fix_status": "pending_verify",
                "count": 1,
            },
        },
    )
    _write_json(state_dir / "strikes_db_archive.json", {})

    parsed = diegin_cron._run_python_json(
        "diegin_state_cleanup.py",
        ["--apply", "--json"],
        timeout=30,
    )

    assert parsed["ok"] is True
    assert parsed["result"]["moved"] == 1
    live = json.loads((state_dir / "strikes_db.json").read_text(encoding="utf-8"))
    assert set(live) == {"active"}


def test_backup_archive_purge_only_removes_old_complete_pairs(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    names = [
        "memory_r001_e000001.db",
        "memory_r002_e000002.db",
        "memory_r003_e000003.db",
    ]
    for index, name in enumerate(names):
        path = archive / name
        path.write_bytes(b"x" * (10 * (index + 1)))
        path.with_name(name + ".json").write_text("{}", encoding="utf-8")
        os.utime(path, (100 + index, 100 + index))
        os.utime(path.with_name(name + ".json"), (100 + index, 100 + index))
    unrelated = archive / "notes.txt"
    unrelated.write_text("keep", encoding="utf-8")

    result = diegin_cron._purge_backup_archive(str(archive), 2)

    assert result["ok"] is True
    assert result["deleted"] == 1
    assert result["bytes_freed"] == 10
    assert not (archive / names[0]).exists()
    assert not (archive / (names[0] + ".json")).exists()
    assert (archive / names[1]).exists()
    assert (archive / names[2]).exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"

    second = diegin_cron._purge_backup_archive(str(archive), 2)
    assert second["ok"] is True
    assert second["deleted"] == 0


class _FakeCore:
    SPACE_STATE = "state"
    SPACE_RAW_CHAT = "raw_chat"
    SPACE_CODEX = "codex"
    SPACE_CASE_PROTOTYPE = "case_prototype"
    SPACE_ANOMALY_VAULT = "anomaly_vault"
    SPACE_VERIFICATION = "verification"
    SPACE_ABSTRACT = "abstract"
    SPACE_GOAL = "goal"

    def __init__(self):
        self.calls = []

    def dedupe_units(self, **kwargs):
        self.calls.append(("dedupe", kwargs))
        return {"archived": 0}

    def consolidate(self, **kwargs):
        self.calls.append(("consolidate", kwargs))
        return {"promoted": 0}

    def compact_codex(self, round_no, **kwargs):
        self.calls.append(("compact_codex", round_no, kwargs))
        return {
            "space": "codex",
            "scanned": 0,
            "eligible": 0,
            "appended": 0,
            "bytes_estimated_saved": 0,
        }

    def compact_space(self, space, **kwargs):
        self.calls.append(("compact", space, kwargs))
        return {"space": space, "affected": 0}


def test_compaction_dry_run_is_default_and_apply_controls_all_stages():
    core = _FakeCore()
    result = shalou_compaction.run(core, round_no=77)
    assert result["dedupe"]["archived"] == 0
    assert core.calls[0][0] == "dedupe"
    assert core.calls[0][1]["dry_run"] is True
    assert core.calls[0][1]["near"] is False
    assert core.calls[1][1]["dry_run"] is True
    assert all(call[2]["dry_run"] is True for call in core.calls[2:])
    assert core.calls[2] == (
        "compact_codex",
        77,
        {"dry_run": True},
    )
    compact_spaces = {
        call[1]
        for call in core.calls[2:]
        if call[0] == "compact"
    }
    assert "abstract" not in compact_spaces

    core = _FakeCore()
    shalou_compaction.run(core, round_no=78, apply=True)
    assert core.calls[0][1]["dry_run"] is False
    assert core.calls[1][1]["dry_run"] is False
    assert all(call[2]["dry_run"] is False for call in core.calls[2:])
    assert core.calls[2] == (
        "compact_codex",
        78,
        {"dry_run": False},
    )


def test_compaction_job_aborts_when_pre_compaction_backup_fails(
    monkeypatch,
):
    called = {"compaction": False}

    monkeypatch.setattr(
        diegin_cron,
        "_job_shalou_backup",
        lambda cfg: {"ok": False, "note": "backup_failed"},
    )

    def _unexpected(*args, **kwargs):
        called["compaction"] = True
        raise AssertionError("compaction helper must not run")

    monkeypatch.setattr(diegin_cron, "_run_python_json", _unexpected)

    result = diegin_cron._job_shalou_compaction(
        {"shalou_compaction_apply": True}
    )

    assert result["ok"] is False
    assert result["note"] == "pre_compaction_backup_failed"
    assert called["compaction"] is False


def test_compaction_cli_writes_full_receipt_and_emits_only_summary(
    isolated_paths, monkeypatch, capsys
):
    class _FakeShalou(_FakeCore):
        def __init__(self, **kwargs):
            super().__init__()
            self.kwargs = kwargs
            self.closed = False

        def close(self):
            self.closed = True

    fake_package = types.ModuleType("shalou")
    fake_package.core = types.SimpleNamespace(Shalou=_FakeShalou)
    monkeypatch.setitem(sys.modules, "shalou", fake_package)

    assert shalou_compaction.main(["--round", "88"]) == 0
    output = capsys.readouterr().out
    assert len(output) < 5000
    summary = json.loads(
        output.split("SHALOU_COMPACTION_RESULT=", 1)[1].splitlines()[0]
    )
    assert summary["ok"] is True
    assert summary["mode"] == "dry-run"
    receipt_path = isolated_paths["state_dir"] / "shalou_compaction_last.json"
    assert summary["receipt_path"] == str(receipt_path)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["round"] == 88
    assert "dedupe" in receipt


def test_cron_state_records_latest_machine_result(tmp_path, monkeypatch):
    monkeypatch.setattr(diegin_cron, "STATE", str(tmp_path))
    monkeypatch.setattr(diegin_cron, "CRON_STATE", str(tmp_path / "cron_state.json"))
    monkeypatch.setattr(diegin_cron, "AUDIT", str(tmp_path / "audit.log"))
    monkeypatch.setattr(diegin_cron, "_round_now", lambda: 9)
    monkeypatch.setitem(
        diegin_cron.JOBS,
        "probe_cleanup",
        {"fn": lambda cfg: {"ok": True, "deleted": 3}},
    )

    outcome = diegin_cron.run_job("probe_cleanup", {}, force=True)

    assert outcome["ok"] is True
    state = json.loads(
        (tmp_path / "cron_state.json").read_text(encoding="utf-8")
    )
    assert state["last_result"]["probe_cleanup"] == {
        "ok": True,
        "deleted": 3,
    }
