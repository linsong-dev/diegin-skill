#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""迁移攻七模式到 Shalou pattern v1 兼容字段。

默认 dry-run。保留原 id 作为历史引用键，新增 canonical_id；旧的
staging/cached/deprecating 模式不进入 active pattern layer，转为归档并
保留原因，防止未验证模式继续参与推荐。

用法:
  python engine/diegin_pattern_migrate.py
  python engine/diegin_pattern_migrate.py --apply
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
sys.path.insert(0, os.path.join(BASE, "engine"))
sys.path.insert(0, os.path.join(BASE, "engine", "evo"))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--archive-deprecating", action="store_true")
    args = parser.parse_args(argv)

    from evo.main import _get_engine
    from evo.rule_audit import audit_pattern_library

    engine = _get_engine()
    patterns = engine.get_patterns(active_only=False)
    changes = []
    for pattern in patterns:
        before = {
            "lifecycle_status": pattern.lifecycle_status,
            "canonical_id": pattern.canonical_id,
            "status": pattern.status,
            "layer": pattern.layer,
        }
        engine.canonicalize_pattern(pattern)
        if (pattern.lifecycle_status in ("staging", "cached")
                or (args.archive_deprecating and pattern.lifecycle_status == "deprecating")):
            pattern.lifecycle_status = "archived"
            pattern.status = "archived"
            pattern.layer = "archived"
            pattern.validation_status = "legacy_unverified"
            pattern.archive_reason = "legacy_non_active_pattern_moved_to_archive"
        after = {
            "lifecycle_status": pattern.lifecycle_status,
            "canonical_id": pattern.canonical_id,
            "status": pattern.status,
            "layer": pattern.layer,
        }
        if before != after:
            changes.append((pattern.id, before, after))

    preview = audit_pattern_library(patterns)
    print(json.dumps({
        "mode": "apply" if args.apply else "dry-run",
        "pattern_count": len(patterns),
        "change_count": len(changes),
        "changes_preview": changes[:20],
        "audit_preview": {
            "schema_ok": preview["schema_ok"],
            "missing_required_count": preview["missing_required_count"],
            "semantic_duplicate_count": preview["semantic_duplicate_count"],
        },
    }, ensure_ascii=False, indent=2))
    if not args.apply:
        return 0

    rules_dir = os.path.join(BASE, "engine", "evo", "rules")
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    for name in ("success_patterns.json", "success_patterns_archive.json"):
        src = os.path.join(rules_dir, name)
        if os.path.exists(src):
            shutil.copy2(src, src + ".bak_migrate_" + stamp)
    engine.save_all(force=True)
    print("[MIGRATE] 已写入 pattern v1 兼容字段与归档层")
    return 0


if __name__ == "__main__":
    sys.exit(main())
