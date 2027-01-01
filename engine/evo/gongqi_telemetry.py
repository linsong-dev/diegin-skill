# -*- coding: utf-8 -*-
"""攻七推荐漏斗遥测。

只记录“建出、送达、明确采用、验证复用、回归失败”等事实，不自行改变
规则或模式置信度。权威累计指标写入成功模式字段，状态文件提供事件审计。
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from typing import Iterable


MAX_EVENTS = 500
METRIC_BY_EVENT = {
    "built": "offered_count",
    "delivered": "delivered_count",
    "explicit_adopt": "adopt_count",
    "explicit_veto": "veto_count",
    "verified_use": "verified_use_count",
    "regression": "regression_count",
}


def state_path() -> Path:
    return Path(__file__).resolve().parents[2] / "var" / "state" / "gongqi_telemetry.json"


def _empty_state() -> dict:
    return {
        "schema": 1,
        "updated_at": "",
        "patterns": {},
        "events": [],
    }


def _read(path: Path | None = None) -> dict:
    p = path or state_path()
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("schema", 1)
            data.setdefault("patterns", {})
            data.setdefault("events", [])
            return data
    except Exception:
        pass
    return _empty_state()


def _write(data: dict, path: Path | None = None) -> None:
    p = path or state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def record_event(
    event_type: str,
    pattern_ids: Iterable[str] | str,
    *,
    round_no: int | None = None,
    source: str = "",
    session_id: str = "",
    metadata: dict | None = None,
) -> dict:
    """记录一次攻七事件并返回当前指标快照。"""
    ids = [pattern_ids] if isinstance(pattern_ids, str) else list(pattern_ids)
    ids = [str(x) for x in ids if x]
    data = _read()
    now = datetime.datetime.now().isoformat()
    metric = METRIC_BY_EVENT.get(event_type)
    for pid in ids:
        rec = data["patterns"].setdefault(pid, {})
        rec.setdefault("offered_count", 0)
        rec.setdefault("delivered_count", 0)
        rec.setdefault("adopt_count", 0)
        rec.setdefault("veto_count", 0)
        rec.setdefault("verified_use_count", 0)
        rec.setdefault("regression_count", 0)
        rec["last_event"] = event_type
        rec["last_event_at"] = now
        if metric:
            rec[metric] = int(rec.get(metric, 0) or 0) + 1
    data["events"].append({
        "ts": now,
        "round": round_no,
        "event": event_type,
        "pattern_ids": ids,
        "source": source,
        "session_id": session_id,
        "metadata": metadata or {},
    })
    data["events"] = data["events"][-MAX_EVENTS:]
    data["updated_at"] = now
    _write(data)
    return data


def summary(path: Path | None = None) -> dict:
    """返回漏斗汇总；只读，不产生事件。"""
    data = _read(path)
    patterns = data.get("patterns", {})
    totals = {v: 0 for v in METRIC_BY_EVENT.values()}
    for rec in patterns.values():
        for key in totals:
            totals[key] += int(rec.get(key, 0) or 0)
    totals["event_count"] = len(data.get("events", []))
    totals["pattern_count"] = len(patterns)
    return totals


def pattern_metrics(pattern_id: str, path: Path | None = None) -> dict:
    """返回单个模式的漏斗指标；缺失字段按 0 返回。"""
    data = _read(path)
    rec = dict(data.get("patterns", {}).get(str(pattern_id), {}) or {})
    for key in METRIC_BY_EVENT.values():
        rec.setdefault(key, 0)
    return rec
