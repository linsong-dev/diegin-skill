# -*- coding: utf-8 -*-
"""Static regression guards for the three throttled PowerShell counters."""
from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_all_throttled_counters_use_atomic_writes_and_checked_parsing():
    checks = {
        ROOT / "hooks" / "diegin_pre_tool.ps1": "pretool_shalou_counter.txt",
        ROOT / "hooks" / "diegin_post_tool.ps1": "post_review_counter.txt",
    }
    for path, counter_name in checks.items():
        text = path.read_text(encoding="utf-8-sig")
        assert counter_name in text
        assert "Write-AtomicFile" in text
        assert "[int]::TryParse" in text
        if counter_name == "post_review_counter.txt":
            assert "generalize_counter.txt" in text

    pre_text = (ROOT / "hooks" / "diegin_pre_tool.ps1").read_text(
        encoding="utf-8-sig"
    )
    post_text = (ROOT / "hooks" / "diegin_post_tool.ps1").read_text(
        encoding="utf-8-sig"
    )
    assert "[System.IO.File]::WriteAllText($ptCounterFile" not in pre_text
    assert "[System.IO.File]::WriteAllText($genCounterFile" not in post_text
    assert "[System.IO.File]::WriteAllText($reviewCounterFile" not in post_text
