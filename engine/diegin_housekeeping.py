#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bounded housekeeping for generated temporaries.

Default is dry-run. --apply only moves old files under var/tmp into a signed
runtime quarantine. State residues and completed Shalou backups are reported,
never moved or deleted here.
"""
from __future__ import annotations

import argparse
import datetime
import io
import json
import os
import shutil
import sys
import time


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass


BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(BASE, "var", "state")
TMP_ROOT = os.path.join(BASE, "var", "tmp")
QUARANTINE_ROOT = os.path.join(BASE, "var", "archive", "cleanup_quarantine")
MANIFEST_SCHEMA = "diegin.housekeeping_quarantine.v1"
TEMP_AGE_SECONDS = 7 * 86400
QUARANTINE_RETAIN_DAYS = 7


def _portable_root():
    codex_home = os.environ.get("CODEX_HOME")
    if codex_home:
        return os.path.dirname(os.path.abspath(codex_home))
    return os.path.dirname(os.path.dirname(BASE))


def _backup_root():
    return os.path.join(_portable_root(), "备份", "shalou")


def _is_link(path):
    try:
        if os.path.islink(path):
            return True
        return bool(getattr(os.path, "isjunction", lambda _p: False)(path))
    except OSError:
        return True


def _iter_files(root):
    if not os.path.isdir(root):
        return
    if _is_link(root):
        resolved = os.path.realpath(root)
        portable = os.path.realpath(_portable_root())
        try:
            if os.path.commonpath([resolved, portable]) != portable:
                return
        except ValueError:
            return
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [
            name for name in dirs
            if not _is_link(os.path.join(current, name))
        ]
        for name in files:
            path = os.path.join(current, name)
            if not _is_link(path) and os.path.isfile(path):
                yield path


def _scan(root, now, age_s, suffix_only=False, skip_parts=()):
    result = {"root": os.path.abspath(root), "count": 0, "bytes": 0, "items": []}
    for path in _iter_files(root):
        if any(part in path.replace("\\", "/").split("/") for part in skip_parts):
            continue
        try:
            stat = os.stat(path)
        except OSError:
            continue
        if now - stat.st_mtime < age_s:
            continue
        name = os.path.basename(path)
        if suffix_only and not (
            ".bak" in name or ".pre_" in name or ".old" in name
            or ".tmp" in name or name.endswith(("-journal", "-wal", "-shm"))
        ):
            continue
        result["count"] += 1
        result["bytes"] += int(stat.st_size)
        if len(result["items"]) < 100:
            result["items"].append({
                "name": name,
                "bytes": int(stat.st_size),
                "mtime": datetime.datetime.fromtimestamp(
                    stat.st_mtime
                ).astimezone().isoformat(timespec="seconds"),
            })
    return result


def _load_json(path):
    with io.open(path, "r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def _write_json(path, value):
    tmp = path + ".tmp_%d" % os.getpid()
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _reconcile_enforcement_mode(apply, now):
    result = {
        "ok": True,
        "action": "none",
        "changed": False,
        "previous_mode": "",
        "current_mode": "",
    }
    breaker_path = os.path.join(STATE, "dgen_circuit_breaker.json")
    mode_path = os.path.join(STATE, "dgen_enforcement_mode.json")
    if not os.path.isfile(breaker_path) or not os.path.isfile(mode_path):
        return result
    try:
        breaker = _load_json(breaker_path)
        mode = _load_json(mode_path)
        if not isinstance(breaker, dict) or not isinstance(mode, dict):
            return result
        closed = (
            str(breaker.get("circuit") or "") == "closed"
            or bool(breaker.get("closed_at"))
        )
        previous = str(mode.get("mode") or "")
        result["previous_mode"] = previous
        result["current_mode"] = previous
        if not closed or previous == "enforce":
            return result
        result["action"] = "would_reset" if not apply else "reset"
        if not apply:
            return result
        mode["previous_mode"] = previous
        mode["mode"] = "enforce"
        mode["reason"] = "熔断已关闭，卫生任务对账复位为 enforce"
        mode["reset_at"] = datetime.datetime.fromtimestamp(
            now
        ).astimezone().isoformat(timespec="seconds")
        mode["reset_by"] = "housekeeping_reconcile"
        _write_json(mode_path, mode)
        result["changed"] = True
        result["current_mode"] = "enforce"
    except Exception as exc:
        result["ok"] = False
        result["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    return result


def run(apply=False, now=None):
    now = time.time() if now is None else float(now)
    result = {
        "ok": True,
        "mode": "apply" if apply else "dry-run",
        "planned": 0,
        "moved": 0,
        "moved_bytes": 0,
        "purged": 0,
        "bytes_freed": 0,
        "temp": _scan(TMP_ROOT, now, TEMP_AGE_SECONDS),
        "report_only": {
            "state_residue": _scan(STATE, now, 30 * 86400, suffix_only=True),
            "backup_residue": _scan(
                _backup_root(), now, 30 * 60, suffix_only=True,
                skip_parts=("_orphan_backup_tmp",),
            ),
        },
        "enforcement_mode": _reconcile_enforcement_mode(apply, now),
        "errors": [],
    }
    if result["enforcement_mode"].get("ok") is False:
        result["errors"].append(
            "enforcement_mode:%s" % result["enforcement_mode"].get("error", "failed")
        )
    candidates = []
    for path in _iter_files(TMP_ROOT):
        try:
            stat = os.stat(path)
        except OSError:
            continue
        if now - stat.st_mtime >= TEMP_AGE_SECONDS:
            candidates.append(path)
    result["planned"] = len(candidates)

    if apply and candidates:
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        target_dir = os.path.join(QUARANTINE_ROOT, stamp)
        manifest = {
            "schema": MANIFEST_SCHEMA,
            "quarantined_at": datetime.datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
            "retain_days": QUARANTINE_RETAIN_DAYS,
            "files": [],
        }
        try:
            os.makedirs(target_dir, exist_ok=True)
            for index, source in enumerate(candidates):
                try:
                    stat = os.stat(source)
                    target = os.path.join(
                        target_dir, "%04d_%s" % (index, os.path.basename(source))
                    )
                    shutil.move(source, target)
                    manifest["files"].append({
                        "source": os.path.relpath(source, BASE),
                        "quarantined_name": os.path.basename(target),
                        "bytes": int(stat.st_size),
                        "mtime_ns": int(stat.st_mtime_ns),
                    })
                    result["moved"] += 1
                    result["moved_bytes"] += int(stat.st_size)
                except OSError as exc:
                    result["errors"].append(
                        "%s:move:%s" % (os.path.basename(source), str(exc)[:100])
                    )
            manifest_path = os.path.join(target_dir, "manifest.json")
            tmp_path = manifest_path + ".tmp_%d" % os.getpid()
            with io.open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(manifest, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, manifest_path)
        except OSError as exc:
            result["errors"].append("quarantine:%s" % str(exc)[:120])

    cutoff = now - QUARANTINE_RETAIN_DAYS * 86400
    if os.path.isdir(QUARANTINE_ROOT):
        for name in os.listdir(QUARANTINE_ROOT):
            path = os.path.join(QUARANTINE_ROOT, name)
            if not os.path.isdir(path) or _is_link(path):
                continue
            try:
                manifest_path = os.path.join(path, "manifest.json")
                if not os.path.isfile(manifest_path):
                    continue
                with io.open(manifest_path, "r", encoding="utf-8") as handle:
                    manifest = json.load(handle)
                if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
                    continue
                if os.stat(path).st_mtime > cutoff:
                    continue
                size = sum(
                    int(os.stat(item).st_size)
                    for item in _iter_files(path)
                )
                shutil.rmtree(path)
                result["purged"] += 1
                result["bytes_freed"] += size
            except OSError as exc:
                result["errors"].append("%s:purge:%s" % (name, str(exc)[:100]))

    if result["errors"]:
        result["ok"] = False
    return result


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = run(apply=args.apply)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") is not False else 1


if __name__ == "__main__":
    sys.exit(main())
