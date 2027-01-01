#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Migrate legacy Shalou pattern rows to the W02-only boundary.

Default mode is read-only dry-run. Apply mode creates an online SQLite backup,
moves consolidated general memory back to its source space, and rewrites the
81 attack-7 rows with canonical IDs and ``shalou.pattern.v1`` fields. The
operation changes rows in place and never deletes memory units.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import sqlite3
import sys
import time


BASE = pathlib.Path(__file__).resolve().parent.parent
GENERIC_SOURCES = {
    "raw_chat_consolidated": "raw_chat",
    "codex_consolidated": "codex",
}
COUNTERS = (
    "adopt_count",
    "veto_count",
    "offered_count",
    "delivered_count",
    "verified_use_count",
    "regression_count",
    "triggered_count",
)


def _read_json(path: pathlib.Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _load_patterns(rules_dir: pathlib.Path):
    patterns = {}
    for name in ("success_patterns.json", "success_patterns_archive.json"):
        rows = _read_json(rules_dir / name, [])
        if not isinstance(rows, list):
            raise RuntimeError("%s is not a JSON array" % name)
        for item in rows:
            if not isinstance(item, dict) or not item.get("id"):
                raise RuntimeError("%s contains a pattern without id" % name)
            pid = str(item["id"])
            if pid in patterns:
                raise RuntimeError("duplicate pattern id in JSON: %s" % pid)
            patterns[pid] = dict(item)
    return patterns


def _canonical_uid(payload):
    reference = str(payload.get("id") or payload.get("canonical_id") or "").strip()
    return reference if reference.startswith("pat_") else "pat_" + reference


def _json_object(raw):
    try:
        value = json.loads(raw or "{}")
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _merged_payload(source_payload, old_meta):
    payload = dict(source_payload)
    for key in COUNTERS:
        try:
            payload[key] = max(
                int(payload.get(key, 0) or 0),
                int(old_meta.get(key, 0) or 0),
            )
        except (TypeError, ValueError):
            payload[key] = max(int(payload.get(key, 0) or 0), 0)
    return payload


def _pattern_meta(payload, old_meta):
    meta = {"schema": "shalou.pattern.v1", "writer": "W02", **payload}
    for key in ("round", "last_access_round", "created_at"):
        if old_meta.get(key) is not None:
            meta[key] = old_meta[key]
    meta["synced_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    return meta


def _backup_database(db_path: pathlib.Path, backup_dir: pathlib.Path):
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = backup_dir / ("memory_pre_pattern_boundary_%s.db" % stamp)
    if backup.exists():
        backup = backup_dir / (
            "memory_pre_pattern_boundary_%s_%d.db"
            % (stamp, os.getpid())
        )
    source = sqlite3.connect(db_path)
    target = sqlite3.connect(backup)
    try:
        source.backup(target)
        target.commit()
    finally:
        target.close()
        source.close()
    check = sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)
    try:
        if str(check.execute("PRAGMA quick_check").fetchone()[0]).lower() != "ok":
            raise RuntimeError("backup quick_check failed")
    finally:
        check.close()
    return backup


def _build_plan(conn, patterns):
    rows = list(
        conn.execute(
            "SELECT uid,space,source,status,text,metadata "
            "FROM memory_units WHERE space='pattern'"
        )
    )
    generic = []
    attack = []
    for uid, space, source, status, text, metadata in rows:
        old_meta = _json_object(metadata)
        if source in GENERIC_SOURCES:
            expected = GENERIC_SOURCES[source]
            actual = str(old_meta.get("source_space") or "")
            if actual and actual != expected:
                raise RuntimeError(
                    "consolidated source mismatch: uid=%s source=%s source_space=%s"
                    % (uid, source, actual)
                )
            generic.append(
                {
                    "uid": uid,
                    "from_space": "pattern",
                    "to_space": expected,
                    "source": source,
                }
            )
            continue
        body = _json_object(text)
        pid = str(body.get("id") or "")
        if pid not in patterns:
            raise RuntimeError(
                "attack-7 row has no JSON truth: uid=%s id=%s" % (uid, pid)
            )
        payload = _merged_payload(patterns[pid], old_meta)
        canonical_id = str(payload.get("canonical_id") or "")
        if not canonical_id.startswith("pattern_"):
            raise RuntimeError("invalid canonical_id for %s" % pid)
        if payload.get("source") != "攻七":
            raise RuntimeError("JSON truth source is not 攻七 for %s" % pid)
        if payload.get("status") not in ("active", "archived"):
            raise RuntimeError("invalid pattern status for %s" % pid)
        if payload.get("layer") not in ("active", "archived"):
            raise RuntimeError("invalid pattern layer for %s" % pid)
        new_uid = _canonical_uid(payload)
        meta = _pattern_meta(payload, old_meta)
        attack.append(
            {
                "old_uid": uid,
                "new_uid": new_uid,
                "pattern_id": pid,
                "old_status": status,
                "new_status": payload["status"],
                "old_source": source,
                "new_source": "攻七",
                "old_schema": old_meta.get("schema"),
                "text": json.dumps(payload, ensure_ascii=False),
                "metadata": json.dumps(meta, ensure_ascii=False),
            }
        )

    if not attack:
        raise RuntimeError("no attack-7 rows found")
    planned_uids = [item["new_uid"] for item in attack]
    if len(set(planned_uids)) != len(planned_uids):
        raise RuntimeError("canonical UID collision inside attack-7 migration")
    old_attack_uids = {item["old_uid"] for item in attack}
    occupied = {
        row[0]
        for row in conn.execute(
            "SELECT uid FROM memory_units WHERE space<>'pattern'"
        )
    }
    collisions = sorted(set(planned_uids) & occupied)
    if collisions:
        raise RuntimeError("canonical UID collision: %s" % collisions[:10])

    attack_uids = {item["old_uid"] for item in attack}
    body_ids = {str(_json_object(row[4]).get("id") or "") for row in rows
                if row[0] in attack_uids}
    truth_ids = set(patterns)
    if body_ids != truth_ids:
        raise RuntimeError(
            "attack row ids differ from JSON truth: rows=%d truth=%d"
            % (len(body_ids), len(truth_ids))
        )
    return rows, generic, attack


def _verify(conn, expected_total, generic, attack):
    generic_sources = {}
    for item in generic:
        generic_sources[item["source"]] = item["to_space"]
    for source, target in generic_sources.items():
        wrong = conn.execute(
            "SELECT COUNT(*) FROM memory_units "
            "WHERE source=? AND space<>?",
            (source, target),
        ).fetchone()[0]
        if wrong:
            raise RuntimeError(
                "%d %s rows remain outside %s" % (wrong, source, target)
            )

    rows = list(
        conn.execute(
            "SELECT uid,source,status,text,metadata "
            "FROM memory_units WHERE space='pattern'"
        )
    )
    if len(rows) != len(attack):
        raise RuntimeError(
            "pattern count mismatch: actual=%d expected=%d"
            % (len(rows), len(attack))
        )
    conflicts = 0
    invalid = []
    for uid, source, status, text, metadata in rows:
        body = _json_object(text)
        meta = _json_object(metadata)
        if source != "攻七":
            invalid.append("%s source=%s" % (uid, source))
        if meta.get("schema") != "shalou.pattern.v1":
            invalid.append("%s schema=%s" % (uid, meta.get("schema")))
        if not str(body.get("canonical_id") or "").startswith("pattern_"):
            invalid.append("%s canonical_id" % uid)
        if uid != _canonical_uid(body):
            invalid.append("%s uid=%s" % (uid, _canonical_uid(body)))
        if status != body.get("status"):
            conflicts += 1
        if status not in ("active", "archived"):
            invalid.append("%s status=%s" % (uid, status))
    total = conn.execute("SELECT COUNT(*) FROM memory_units").fetchone()[0]
    if total != expected_total:
        raise RuntimeError(
            "memory unit count changed: before=%d after=%d"
            % (expected_total, total)
        )
    if conflicts or invalid:
        raise RuntimeError(
            "post-check failed: conflicts=%d invalid=%s"
            % (conflicts, invalid[:10])
        )
    return {
        "total_units": total,
        "pattern_units": len(rows),
        "pattern_sources": {"攻七": len(rows)},
        "status_conflicts": 0,
        "invalid": 0,
    }


def run(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--db",
        default=str(
            pathlib.Path(
                os.environ.get("CODEX_HOME")
                or pathlib.Path.home() / ".codex"
            )
            / "shalou"
            / "memory.db"
        ),
    )
    parser.add_argument(
        "--rules-dir",
        default=str(BASE / "engine" / "evo" / "rules"),
    )
    parser.add_argument("--backup-dir", default="")
    parser.add_argument("--receipt", default="")
    args = parser.parse_args(argv)

    db_path = pathlib.Path(args.db)
    rules_dir = pathlib.Path(args.rules_dir)
    if not db_path.is_file():
        raise FileNotFoundError(db_path)
    patterns = _load_patterns(rules_dir)

    backup = None
    if args.apply:
        if not args.backup_dir:
            raise ValueError("--backup-dir is required with --apply")
        backup = _backup_database(db_path, pathlib.Path(args.backup_dir))

    connect_path = (
        db_path.as_uri() + "?mode=ro" if not args.apply else str(db_path)
    )
    conn = sqlite3.connect(connect_path, uri=not args.apply, timeout=10.0)
    try:
        if args.apply:
            conn.execute("PRAGMA busy_timeout=10000")
            conn.execute("BEGIN IMMEDIATE")
        expected_total = conn.execute(
            "SELECT COUNT(*) FROM memory_units"
        ).fetchone()[0]
        rows, generic, attack = _build_plan(conn, patterns)
        preview = {
            "pattern_rows_before": len(rows),
            "generic_rows": len(generic),
            "attack7_rows": len(attack),
            "generic_targets": {
                target: sum(1 for item in generic if item["to_space"] == target)
                for target in sorted({item["to_space"] for item in generic})
            },
            "uid_renames": [
                {
                    "old": item["old_uid"],
                    "new": item["new_uid"],
                }
                for item in attack
                if item["old_uid"] != item["new_uid"]
            ],
            "schema_rewrites": sum(
                1 for item in attack
                if item["old_schema"] != "shalou.pattern.v1"
            ),
            "status_conflicts_before": sum(
                1 for item in attack
                if item["old_status"] != item["new_status"]
            ),
        }
        verification = None
        if args.apply:
            for item in generic:
                conn.execute(
                    "UPDATE memory_units SET space=? "
                    "WHERE uid=? AND space='pattern'",
                    (item["to_space"], item["uid"]),
                )
            for item in attack:
                cursor = conn.execute(
                    "UPDATE memory_units SET uid=?, source=?, status=?, "
                    "text=?, metadata=? "
                    "WHERE uid=? AND space='pattern'",
                    (
                        item["new_uid"],
                        item["new_source"],
                        item["new_status"],
                        item["text"],
                        item["metadata"],
                        item["old_uid"],
                    ),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError(
                        "expected one row update for %s, got %d"
                        % (item["old_uid"], cursor.rowcount)
                    )
            verification = _verify(conn, expected_total, generic, attack)
            conn.commit()
        else:
            verification = {
                "mode": "dry_run_no_write",
                "projected_total_units": expected_total,
                "projected_pattern_units": len(attack),
                "projected_status_conflicts": 0,
            }
        result = {
            "schema": 1,
            "mode": "apply" if args.apply else "dry-run",
            "db": str(db_path),
            "rules_dir": str(rules_dir),
            "backup": str(backup) if backup else None,
            "preview": preview,
            "verification": verification,
            "ok": True,
        }
    except Exception:
        if args.apply:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        raise
    finally:
        conn.close()

    if args.receipt:
        receipt = pathlib.Path(args.receipt)
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(run())
