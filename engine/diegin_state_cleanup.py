#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清理迭进状态文件中的已结案噪声（默认 dry-run）。

只把 dormant + fix_status=verified 的三错锁条目移动到
``strikes_db_archive.json``，不物理删除历史。这样主库继续受
``thresholds.json::strikes_max`` 约束，历史仍可追溯。

用法:
  python engine/diegin_state_cleanup.py
  python engine/diegin_state_cleanup.py --apply
"""

import argparse
import datetime
import io
import json
import os
import shutil
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass


BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _default_state_dir():
    configured = os.environ.get("DGEN_ROOT") or os.environ.get("DGEN_HOME")
    if configured:
        return os.path.join(os.path.abspath(configured), "var", "state")
    codex_home = os.environ.get("CODEX_HOME")
    if codex_home:
        return os.path.join(os.path.abspath(codex_home), "diegin", "var", "state")
    return os.path.join(BASE, "var", "state")


STATE = _default_state_dir()


def _read(path, default):
    try:
        with io.open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _unique_archive_key(base, archived, stamp):
    """Preserve an existing archive record instead of overwriting it."""
    if base not in archived:
        return base
    candidate = "%s__%s" % (base, stamp)
    suffix = 2
    while candidate in archived:
        candidate = "%s__%s__%d" % (base, stamp, suffix)
        suffix += 1
    return candidate


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true",
                        help="emit exactly one compact machine-readable result")
    args = parser.parse_args(argv)
    live_path = os.path.join(STATE, "strikes_db.json")
    archive_path = os.path.join(STATE, "strikes_db_archive.json")
    live = _read(live_path, {})
    archived = _read(archive_path, {})
    if not isinstance(live, dict):
        print(json.dumps({"ok": False, "error": "strikes_db_not_object"}, ensure_ascii=False))
        return 1
    moving = [
        key for key, value in live.items()
        if isinstance(value, dict)
        and value.get("status") == "dormant"
        and value.get("fix_status") == "verified"
    ]
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    planned_archive_keys = {
        key: _unique_archive_key(key, archived, stamp)
        for key in moving
    }
    preview = {
        "ok": True,
        "mode": "apply" if args.apply else "dry-run",
        "live_count": len(live),
        "archive_count": len(archived),
        "move_count": len(moving),
        "moving_keys": moving,
        "planned_archive_keys": planned_archive_keys,
    }
    if not args.json:
        print(json.dumps(preview, ensure_ascii=False, indent=2))
    if not args.apply or not moving:
        if args.json:
            print(json.dumps({**preview, "moved": 0}, ensure_ascii=False))
        return 0

    shutil.copy2(live_path, live_path + ".bak_cleanup_" + stamp)
    if os.path.exists(archive_path):
        shutil.copy2(archive_path, archive_path + ".bak_cleanup_" + stamp)
    for key in moving:
        record = dict(live.pop(key))
        record["archived_at"] = datetime.datetime.now().isoformat()
        record["archive_reason"] = "resolved_dormant_cleanup"
        record["archive_original_key"] = key
        archived[planned_archive_keys[key]] = record
    _write(live_path, live)
    _write(archive_path, archived)
    result = {
        "ok": True,
        "mode": "apply",
        "live_count": len(live),
        "archive_count": len(archived),
        "moved": len(moving),
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
