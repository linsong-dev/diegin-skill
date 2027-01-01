# -*- coding: utf-8 -*-
"""Round-driven Shalou compaction with a machine-readable receipt.

The helper is dry-run by default. ``--apply`` performs reversible archive,
consolidation and compaction operations only; physical memory rows are not
deleted.
"""
from __future__ import annotations

import datetime
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass


def _runtime_root():
    configured = os.environ.get("DGEN_ROOT") or os.environ.get("DGEN_HOME")
    if configured:
        return os.path.abspath(configured)
    codex_home = os.environ.get("CODEX_HOME")
    if codex_home:
        return os.path.join(os.path.abspath(codex_home), "diegin")
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _round_now():
    path = os.path.join(_runtime_root(), "var", "state", "self_mirror.json")
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return int((json.load(handle) or {}).get("round", 0) or 0)
    except Exception:
        return 0


def _summary(result):
    dedupe = result.get("dedupe") or {}
    consolidate = result.get("consolidate") or {}
    compact = result.get("compact") or {}
    return {
        "ok": result.get("ok"),
        "mode": result.get("mode"),
        "round": result.get("round"),
        "receipt_path": result.get("receipt_path"),
        "error": result.get("error"),
        "dedupe": {
            "scanned": dedupe.get("scanned", 0),
            "groups": dedupe.get("groups", 0),
            "redundant": dedupe.get("redundant", 0),
            "archived": dedupe.get("archived", 0),
        },
        "consolidate": {
            "units": consolidate.get("units", 0),
            "buckets": consolidate.get("buckets", 0),
            "promoted": consolidate.get("promoted", 0),
            "updated": consolidate.get("updated", 0),
        },
        "compact": {
            space: {
                "action": item.get(
                    "action",
                    "cold_store" if "eligible" in item else None,
                ),
                "scanned": item.get("scanned", 0),
                "affected": item.get(
                    "affected",
                    item.get("eligible", 0),
                ),
                "appended": item.get("appended", 0),
                "bytes_estimated_saved": item.get(
                    "bytes_estimated_saved", 0
                ),
            }
            for space, item in compact.items()
            if isinstance(item, dict)
        },
    }


def _emit(result):
    print("SHALOU_COMPACTION_RESULT=" + json.dumps(
        _summary(result), ensure_ascii=False, sort_keys=True
    ))


def run(core, round_no, apply=False):
    """Run conservative compaction stages and return their receipts."""
    dry_run = not bool(apply)
    spaces = [core.SPACE_STATE, core.SPACE_RAW_CHAT, core.SPACE_CODEX]
    dedupe = core.dedupe_units(spaces=spaces, near=False, dry_run=dry_run)
    consolidate = core.consolidate(dry_run=dry_run)
    compact = {
        core.SPACE_CODEX: core.compact_codex(
            round_no=int(round_no or 0),
            dry_run=dry_run,
        )
    }
    for space in (
        core.SPACE_CASE_PROTOTYPE,
        core.SPACE_ANOMALY_VAULT,
        core.SPACE_VERIFICATION,
        core.SPACE_GOAL,
    ):
        compact[space] = core.compact_space(
            space,
            round_no=int(round_no or 0),
            dry_run=dry_run,
        )
    return {
        "dedupe": dedupe,
        "consolidate": consolidate,
        "compact": compact,
    }


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    apply = "--apply" in args
    round_no = None
    for index, value in enumerate(args):
        if value == "--round" and index + 1 < len(args):
            try:
                round_no = int(args[index + 1])
            except (TypeError, ValueError, OverflowError):
                round_no = None
    if round_no is None:
        round_no = _round_now()
    result = {
        "ok": False,
        "mode": "apply" if apply else "dry-run",
        "round": round_no,
        "started_at": datetime.datetime.now().isoformat(),
    }
    core = None
    try:
        from shalou import core as shalou_core

        storage_path = os.path.join(
            os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex")),
            "shalou",
        )
        core = shalou_core.Shalou(
            storage_path=storage_path,
            persist=True,
            spaces=[],
            skip_dormant=True,
        )
        result.update(run(core, round_no=round_no, apply=apply))
        result["ok"] = True
    except Exception as exc:
        result["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:240])
    finally:
        if core is not None:
            try:
                core.close()
            except Exception:
                pass
    result["finished_at"] = datetime.datetime.now().isoformat()
    receipt_path = os.path.join(
        _runtime_root(), "var", "state", "shalou_compaction_last.json"
    )
    try:
        os.makedirs(os.path.dirname(receipt_path), exist_ok=True)
        temp_path = receipt_path + ".tmp_%d" % os.getpid()
        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
        os.replace(temp_path, receipt_path)
        result["receipt_path"] = receipt_path
    except Exception as exc:
        result["ok"] = False
        result["receipt_error"] = str(exc)[:200]
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except Exception:
            pass
    _emit(result)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
