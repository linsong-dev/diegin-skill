"""Generic polling monitor template.

This module intentionally contains no business-specific API, account, symbol or
trading logic. Hosts may replace get_resource_state() and evaluate().
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


WORKSPACE = Path(__file__).resolve().parents[1] / "workspace"
STATE_FILE = WORKSPACE / "state.json"
CONTEXT_FILE = WORKSPACE / "context.json"


def get_resource_state() -> tuple[list[dict], float]:
    if not STATE_FILE.is_file():
        return [], 0.0
    data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return list(data.get("resources") or []), float(data.get("capacity") or 0.0)


def evaluate(resources: list[dict], capacity: float) -> dict:
    alerts = []
    for item in resources:
        value = float(item.get("value", 0.0))
        limit = float(item.get("limit", 0.0))
        if limit > 0 and value > limit:
            alerts.append({"id": item.get("id", ""), "reason": "threshold_exceeded"})
    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "capacity": capacity,
        "resources": resources,
        "alerts": alerts,
    }


def run_check() -> dict:
    resources, capacity = get_resource_state()
    result = evaluate(resources, capacity)
    CONTEXT_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONTEXT_FILE.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result


if __name__ == "__main__":
    print(json.dumps(run_check(), ensure_ascii=False))
