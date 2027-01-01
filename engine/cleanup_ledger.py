#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Append-only operational ledger for bounded retention/cleanup jobs."""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
from pathlib import Path


_RUNTIME_ROOT = Path(__file__).resolve().parents[1]


def _default_path():
    explicit = str(os.environ.get("DGEN_CLEANUP_LEDGER") or "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    return _RUNTIME_ROOT / "var" / "logs" / "cleanup_ledger.jsonl"


def _walk_metrics(value, prefix="", counts=None, paths=None):
    counts = counts if counts is not None else {}
    paths = paths if paths is not None else []
    if isinstance(value, dict):
        for key, item in value.items():
            dotted = "%s.%s" % (prefix, key) if prefix else str(key)
            _walk_metrics(item, dotted, counts, paths)
        return counts, paths
    if isinstance(value, list):
        for index, item in enumerate(value):
            _walk_metrics(item, "%s[%d]" % (prefix, index), counts, paths)
        return counts, paths
    key = prefix.rsplit(".", 1)[-1].lower()
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        if any(token in key for token in (
            "count", "before", "after", "planned", "applied", "moved",
            "archived", "promoted", "affected", "pinned",
            "quarantined", "purged", "bytes", "size",
        )):
            counts[prefix] = value
    if isinstance(value, str) and any(token in key for token in (
        "path", "backup", "source", "archive",
    )):
        text = value.strip()
        if text and len(text) <= 500 and text not in paths:
            paths.append(text)
    return counts, paths


def record_cleanup(job, *, round_id, result, ledger_path=None):
    """Record one cleanup attempt without deleting or rewriting prior entries."""
    try:
        round_number = int(round_id)
    except (TypeError, ValueError, OverflowError):
        round_number = 0
    payload = result if isinstance(result, dict) else {"value": result}
    counts, paths = _walk_metrics(payload)
    recorded_at = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    canonical = json.dumps(
        {
            "job": str(job),
            "round_id": round_number,
            "result": payload,
        },
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    entry_id = "cl_" + hashlib.sha256(
        (recorded_at + canonical).encode("utf-8")
    ).hexdigest()[:20]
    entry = {
        "schema": "diegin.cleanup_ledger.v1",
        "entry_id": entry_id,
        "recorded_at": recorded_at,
        "job": str(job),
        "round_id": round_number,
        "ok": payload.get("ok") is not False,
        "mode": str(payload.get("mode") or ""),
        "counts": counts,
        "paths": paths,
        "result": payload,
    }
    path = (
        Path(ledger_path).expanduser().resolve()
        if ledger_path is not None
        else _default_path()
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with io.open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return {
            "ok": True,
            "entry_id": entry_id,
            "path": str(path),
            "recorded": True,
        }
    except Exception as exc:
        return {
            "ok": False,
            "entry_id": entry_id,
            "path": str(path),
            "recorded": False,
            "error": type(exc).__name__,
        }
