# -*- coding: utf-8 -*-
"""Model-visible authority text must match the v1.3.5 ten-chapter contract."""
from __future__ import annotations

import call_diegin


def test_authority_injection_has_ten_chapters_and_p4plus():
    text = call_diegin.DGEN_AUTHORITY_SELF_DESC
    chapters = (
        "1攻七·行知律",
        "2守三·省知律",
        "3一二不过三·三错锁",
        "4举一反三·通变门",
        "5去伪存真·真伪门",
        "6预策·裁决律",
        "7持存·恒常门",
        "8止观·完形律",
        "9自照镜·方向之镜",
        "10持行·律令章",
    )

    assert text.startswith("[迭进·v1.4.0·十章]")
    assert all(chapter in text for chapter in chapters)
    assert "律令九章" not in text
    assert text.index("P3恒常门恢复") < text.index("P4+持行强制激活")
    assert text.index("P4+持行强制激活") < text.index("P4守三/攻七")
    assert text.index("P4守三/攻七") < text.index("P5 staging")
    assert text.index("P5 staging") < text.index("P6语义权重")


def test_authority_injection_enumerations_are_explicit():
    text = call_diegin.DGEN_AUTHORITY_SELF_DESC
    required = (
        "active/dormant/archived/oscillation_locked/deposit_warned",
        "rule.layer=active/archived",
        "pattern.status=active/archived",
        "staging/active/abandoned/pending_manual",
        "active/paused/completed/abandoned",
        "completed/abandoned/paused/blocked",
        "true/false/pending",
    )
    assert all(value in text for value in required)
    assert "律令九章" in call_diegin.DGEN_STALE_SELF_WORDS
    assert "十章" in call_diegin.DGEN_SELF_QUERY_HINTS
