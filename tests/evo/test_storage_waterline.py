# -*- coding: utf-8 -*-
"""Storage telemetry covers sibling Shalou data, backups and quarantine."""
from __future__ import annotations

import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine"))

from evo.self_mirror import SelfMirror  # noqa: E402


def test_storage_report_includes_external_waterline(tmp_path: Path):
    portable = tmp_path / "portable"
    diegin = portable / ".codex" / "diegin"
    state = diegin / "var" / "state"
    logs = diegin / "var" / "logs"
    shalou = portable / ".codex" / "shalou"
    backup = portable / "备份" / "shalou"
    orphan = backup / "archive" / "_orphan_backup_tmp" / "run1"
    runtime_q = diegin / "var" / "archive" / "cleanup_quarantine" / "run1"
    for path in (state, logs, shalou, orphan, runtime_q):
        path.mkdir(parents=True, exist_ok=True)
    (logs / "audit.log").write_bytes(b"l" * 1024)
    (shalou / "memory.db").write_bytes(b"s" * 2048)
    (backup / "memory_r1.db").write_bytes(b"b" * 4096)
    (orphan / "old.tmp").write_bytes(b"o" * 512)
    (runtime_q / "old.tmp").write_bytes(b"q" * 256)

    mirror = SelfMirror.__new__(SelfMirror)
    mirror._path = str(state / "self_mirror.json")
    report = mirror._collect_storage()

    assert report["unavailable"] is False
    assert report["沙漏MB"] > 0
    assert report["备份MB"] > report["隔离区MB"] > 0
    assert report["日志MB"] > 0
    assert report["全量MB"] > report["总MB"]
    history = json.loads(
        (state / "storage_size_history.json").read_text(encoding="utf-8")
    )
    latest = next(iter(history.values()))
    assert latest["all_total_mb"] == report["全量MB"]
    assert latest["backup_mb"] == report["备份MB"]
    assert latest["quarantine_mb"] == report["隔离区MB"]
