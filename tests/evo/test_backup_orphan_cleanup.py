# -*- coding: utf-8 -*-
"""Interrupted Shalou backups are quarantined without touching live work."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine"))

import diegin_cron  # noqa: E402


def test_dead_stale_backup_temp_is_quarantined(tmp_path: Path):
    backup = tmp_path / "backup"
    archive = backup / "archive"
    archive.mkdir(parents=True)
    stale = backup / "memory_r000001_e000001.db.tmp_999999"
    sidecar = backup / "memory_r000001_e000001.db.tmp_999999-wal"
    young = backup / "memory_r000002_e000002.db.tmp_999998"
    live = backup / ("memory_r000003_e000003.db.tmp_%d" % os.getpid())
    for path in (stale, sidecar, young, live):
        path.write_bytes(b"x" * 16)
    old = time.time() - 86400
    os.utime(stale, (old, old))
    os.utime(sidecar, (old, old))
    os.utime(live, (old, old))

    result = diegin_cron._quarantine_stale_backup_temps(
        str(backup), str(archive), min_age_s=3600, retain_days=7
    )

    assert result["ok"] is True
    assert result["quarantined"] == 2
    assert result["quarantined_bytes"] == 32
    assert result["young_skipped"] == 1
    assert result["live_skipped"] == 1
    assert not stale.exists() and not sidecar.exists()
    assert young.exists() and live.exists()
    manifests = list((archive / "_orphan_backup_tmp").glob("*/manifest.json"))
    assert len(manifests) == 1
    manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
    assert len(manifest["files"]) == 2
    assert all(item["pid"] == 999999 for item in manifest["files"])


def test_old_quarantine_is_purged_and_reclaims_bytes(tmp_path: Path):
    backup = tmp_path / "backup"
    archive = backup / "archive"
    old_dir = archive / "_orphan_backup_tmp" / "20200101_000000_000000"
    old_dir.mkdir(parents=True)
    payload = old_dir / "memory_r000001_e000001.db.tmp_999999"
    payload.write_bytes(b"x" * 64)
    manifest_path = old_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps({
            "schema": "diegin.backup_orphan_quarantine.v1",
            "files": [],
        }),
        encoding="utf-8",
    )
    manifest_bytes = manifest_path.stat().st_size
    old = time.time() - 8 * 86400
    os.utime(payload, (old, old))
    os.utime(old_dir, (old, old))

    result = diegin_cron._quarantine_stale_backup_temps(
        str(backup), str(archive), min_age_s=3600, retain_days=7
    )

    assert result["ok"] is True
    assert result["purged"] == 1
    assert result["bytes_freed"] == 64 + manifest_bytes
    assert not old_dir.exists()


def test_cleanup_ledger_captures_byte_metrics(tmp_path: Path):
    from cleanup_ledger import record_cleanup

    ledger = tmp_path / "cleanup.jsonl"
    receipt = record_cleanup(
        "shalou_backup",
        round_id=7,
        result={
            "ok": True,
            "orphan_reconcile": {
                "quarantined": 2,
                "quarantined_bytes": 1024,
                "purged": 1,
                "bytes_freed": 2048,
            },
        },
        ledger_path=ledger,
    )
    entry = json.loads(ledger.read_text(encoding="utf-8"))
    assert receipt["recorded"] is True
    assert entry["counts"]["orphan_reconcile.quarantined"] == 2
    assert entry["counts"]["orphan_reconcile.quarantined_bytes"] == 1024
    assert entry["counts"]["orphan_reconcile.bytes_freed"] == 2048
