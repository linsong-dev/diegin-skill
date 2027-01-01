# -*- coding: utf-8 -*-
"""Bounded housekeeping only moves generated temp files and signed quarantine."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine"))

import diegin_housekeeping as hk  # noqa: E402


def _setup(tmp_path: Path, monkeypatch=None):
    base = tmp_path / "runtime"
    tmp = base / "var" / "tmp"
    state = base / "var" / "state"
    quarantine = base / "var" / "archive" / "cleanup_quarantine"
    backup = tmp_path / "backup"
    for path in (tmp, state, quarantine, backup):
        path.mkdir(parents=True, exist_ok=True)
    hk.BASE = str(base)
    hk.TMP_ROOT = str(tmp)
    hk.STATE = str(state)
    hk.QUARANTINE_ROOT = str(quarantine)
    hk._backup_root = lambda: str(backup)
    return base, tmp, state, quarantine, backup


def test_dry_run_plans_but_never_moves(tmp_path: Path):
    _base, tmp, _state, _quarantine, _backup = _setup(tmp_path)
    stale = tmp / "old.tmp"
    stale.write_bytes(b"x" * 32)
    old = time.time() - 8 * 86400
    os.utime(stale, (old, old))

    result = hk.run(apply=False)

    assert result["planned"] == 1
    assert result["moved"] == 0
    assert stale.exists()


def test_apply_quarantines_only_old_runtime_temps(tmp_path: Path):
    _base, tmp, state, _quarantine, backup = _setup(tmp_path)
    stale = tmp / "old.tmp"
    young = tmp / "young.tmp"
    state_bak = state / "important.json.bak_old"
    backup_tmp = backup / "memory_r1_e1.db.tmp_999999"
    for path in (stale, young, state_bak, backup_tmp):
        path.write_bytes(b"x" * 16)
    old = time.time() - 40 * 86400
    os.utime(stale, (old, old))
    os.utime(state_bak, (old, old))

    result = hk.run(apply=True)

    assert result["ok"] is True
    assert result["moved"] == 1
    assert result["moved_bytes"] == 16
    assert not stale.exists()
    assert young.exists()
    assert state_bak.exists()
    assert backup_tmp.exists()
    manifests = list(
        (Path(hk.QUARANTINE_ROOT)).glob("*/manifest.json")
    )
    manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
    assert manifest["schema"] == hk.MANIFEST_SCHEMA
    assert len(manifest["files"]) == 1


def test_only_signed_old_quarantine_is_purged(tmp_path: Path):
    _base, _tmp, _state, quarantine, _backup = _setup(tmp_path)
    signed = quarantine / "20200101_000000_000000"
    unsigned = quarantine / "manual"
    signed.mkdir()
    unsigned.mkdir()
    payload = signed / "old.tmp"
    payload.write_bytes(b"x" * 64)
    (unsigned / "keep.txt").write_text("keep", encoding="utf-8")
    manifest = signed / "manifest.json"
    manifest.write_text(
        json.dumps({
            "schema": hk.MANIFEST_SCHEMA,
            "files": [],
        }),
        encoding="utf-8",
    )
    old = time.time() - 8 * 86400
    for path in (payload, manifest, signed, unsigned):
        os.utime(path, (old, old))
    expected = payload.stat().st_size + manifest.stat().st_size

    result = hk.run(apply=False)

    assert result["purged"] == 1
    assert result["bytes_freed"] == expected
    assert not signed.exists()
    assert (unsigned / "keep.txt").exists()


def test_closed_breaker_reconciles_stale_audit_mode(tmp_path: Path):
    _base, _tmp, state, _quarantine, _backup = _setup(tmp_path)
    (state / "dgen_circuit_breaker.json").write_text(
        json.dumps({"circuit": "closed", "closed_at": "now"}),
        encoding="utf-8",
    )
    mode_path = state / "dgen_enforcement_mode.json"
    mode_path.write_text(
        json.dumps({"mode": "audit", "previous_mode": "enforce"}),
        encoding="utf-8",
    )

    preview = hk.run(apply=False)
    assert preview["enforcement_mode"]["action"] == "would_reset"
    assert json.loads(mode_path.read_text(encoding="utf-8"))["mode"] == "audit"

    applied = hk.run(apply=True)
    mode = json.loads(mode_path.read_text(encoding="utf-8"))
    assert applied["enforcement_mode"]["changed"] is True
    assert mode["mode"] == "enforce"
    assert mode["previous_mode"] == "audit"
    assert mode["reset_by"] == "housekeeping_reconcile"
