# -*- coding: utf-8 -*-
"""Stage 3 case_prototype consumer compatibility."""
from __future__ import annotations

import json
import sqlite3

import holder


def test_scan_case_prototypes_reads_json_narrative(tmp_path, monkeypatch, isolated_paths):
    db_path = tmp_path / "memory.db"
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "CREATE TABLE memory_units ("
            "uid TEXT PRIMARY KEY, space TEXT NOT NULL, text TEXT NOT NULL, "
                "metadata TEXT, status TEXT NOT NULL)"
        )
        document = {
            "id": "case_11_0123456789abcdef",
            "source": "叙事类比通道",
            "narrative_summary": "已完成三次同类验证",
            "similarity_threshold": 0.7,
            "hit_count": 3,
            "success_count": 3,
            "failure_count": 0,
            "consecutive_success": 3,
            "last_hit_round": "11",
            "created_round": "8",
            "expire_round": "58",
            "ttl_rounds": 50,
            "status": "ready_to_convert",
            "environment_signature": None,
            "metadata": {
                "schema_version": "1.0",
                "conversion_target": "abstract",
            },
        }
        con.execute(
                "INSERT INTO memory_units(uid,space,text,metadata,status) "
                "VALUES (?,?,?,?,?)",
            (
                "0123456789abcdef",
                "case_prototype",
                json.dumps(document, ensure_ascii=False),
                    "{}",
                "active",
            ),
        )
        con.commit()
    finally:
        con.close()

    monkeypatch.setattr(holder, "_memory_db_path", lambda: str(db_path))
    monkeypatch.setattr(holder, "_state_dir", lambda: str(tmp_path / "state"))
    (tmp_path / "state").mkdir()

    result = holder.scan_case_prototypes()

    assert result["found"] == 1
    assert result["promotions"][0]["text"] == "已完成三次同类验证"
    assert result["promotions"][0]["consecutive_success"] == 3
