# -*- coding: utf-8 -*-
"""Append-only receipts for the ordered P1–P6 decision chain.

Replay rule (reproducible):

* ``receipt_id`` is the semantic key of
  ``(round_id, final decision, normalized priority chain)``;
  reason text and task metadata are descriptive, not part of the key.
* ``first_seen_at`` is the ``recorded_at`` of the earliest existing JSONL row
  with that receipt ID, measured in append order.
* A consecutive repeat returns ``deduped=true`` and appends nothing.
* The same receipt ID after a different receipt is retained as a new
  occurrence with ``semantic_replay=true`` and the original
  ``first_seen_at``. Historical rows written before this rule remain
  unmodified and may lack the marker.
"""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
import tempfile
from pathlib import Path


_RUNTIME_ROOT = Path(__file__).resolve().parents[2]


def _state_dir(state_dir=None):
    if state_dir is not None:
        return Path(state_dir).expanduser().resolve()
    explicit = str(os.environ.get("DGEN_DECISION_CHAIN_DIR") or "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    return _RUNTIME_ROOT / "var" / "state"


def _receipt_id(round_id, decision, chain):
    canonical = json.dumps(
        {
            "round_id": round_id,
            "decision": decision,
            "decision_chain": chain,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "dc_" + hashlib.sha256(canonical).hexdigest()[:20]


def _last_receipt_id(path):
    try:
        with io.open(path, "r", encoding="utf-8") as handle:
            lines = handle.readlines()
        if not lines:
            return ""
        value = json.loads(lines[-1])
        return str(value.get("receipt_id") or "")
    except Exception:
        return ""


def _receipt_first_seen(path, receipt_id):
    """Return first timestamp for a semantic receipt already present."""
    try:
        with io.open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                try:
                    value = json.loads(line)
                except Exception:
                    continue
                if str(value.get("receipt_id") or "") == receipt_id:
                    return str(value.get("recorded_at") or "unknown")
    except Exception:
        pass
    return ""


def _atomic_json_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".decision_chain.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def persist_decision_chain(
    *,
    round_id,
    decision,
    chain,
    reason="",
    task_id="",
    tool_name="",
    state_dir=None,
):
    """Persist one deduplicated receipt without modifying runtime decisions."""
    try:
        round_number = int(round_id)
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "error": "round_id_invalid"}
    if round_number <= 0:
        return {"ok": False, "error": "round_id_nonpositive"}
    normalized_chain = [dict(item) for item in (chain or []) if isinstance(item, dict)]
    if not normalized_chain:
        return {"ok": False, "error": "decision_chain_empty"}

    directory = _state_dir(state_dir)
    ledger_path = directory / "decision_chain.jsonl"
    last_path = directory / "last_decision_chain.json"
    receipt_id = _receipt_id(round_number, str(decision or ""), normalized_chain)
    if _last_receipt_id(ledger_path) == receipt_id:
        return {
            "ok": True,
            "deduped": True,
            "receipt_id": receipt_id,
            "ledger": str(ledger_path),
            "last": str(last_path),
        }
    first_seen_at = _receipt_first_seen(ledger_path, receipt_id)

    receipt = {
        "schema": "diegin.decision_chain.v1",
        "receipt_id": receipt_id,
        "recorded_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "round_id": round_number,
        "task_id": str(task_id or "")[:160],
        "tool_name": str(tool_name or "")[:100],
        "decision": str(decision or ""),
        "reason": str(reason or "")[:500],
        "chain": normalized_chain,
    }
    if first_seen_at:
        # The ID identifies semantic content. A later non-consecutive
        # observation is retained as an explicit replay occurrence.
        receipt["semantic_replay"] = True
        receipt["first_seen_at"] = first_seen_at
    directory.mkdir(parents=True, exist_ok=True)
    with io.open(ledger_path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(receipt, ensure_ascii=False, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    _atomic_json_write(last_path, receipt)
    return {
        "ok": True,
        "deduped": False,
        "receipt_id": receipt_id,
        "ledger": str(ledger_path),
        "last": str(last_path),
    }
