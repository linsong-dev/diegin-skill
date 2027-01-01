# -*- coding: utf-8 -*-
"""攻七候选策略的独立确定性验证器。

验证器不调用复盘入口，也不信任复盘者填写的 verdict。它重新读取候选证据，
只对声明式策略做可复核检查，并独立返回 true / false / pending。
"""
from __future__ import annotations

import re


VERIFIER_ID = "gongqi_deterministic_verifier_v1"
SEMANTIC_OVERLAP_MIN = 0.18

_TOOL_ONLY_TRIGGER_RE = re.compile(
    r"^\s*tool_name\s*==\s*['\"][^'\"]+['\"]\s*$",
    re.IGNORECASE,
)
_EXECUTABLE_LOGIC_RE = re.compile(
    r"(?is)(?:\*\*\*\s*begin patch|```|"
    r"powershell(?:\.exe)?|\bpython(?:\.exe)?\b|\bapply_patch\b|"
    r"\b(?:get|set|remove|move|copy|new|write)-[a-z]+|"
    r"\$\s*[a-z_][\w:]*\s*=|&&|\|\||;\s*[a-z-]+\s+)"
)


def _terms(text: str) -> set[str]:
    value = str(text or "").lower()
    terms = set(re.findall(r"[a-z][a-z0-9_-]{2,}", value))
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", value):
        if len(run) <= 2:
            terms.add(run)
            continue
        terms.update(run[i:i + 2] for i in range(len(run) - 1))
    return terms


def evidence_overlap(intent_summary: str, strategy: dict) -> float:
    intent_terms = _terms(intent_summary)
    proposal = " ".join((
        str(strategy.get("pattern_name") or ""),
        str(strategy.get("trigger_scenario") or ""),
        str(strategy.get("decision_logic") or ""),
    ))
    strategy_terms = _terms(proposal)
    if not intent_terms or not strategy_terms:
        return 0.0
    return round(len(intent_terms & strategy_terms) / len(intent_terms), 4)


def verify_strategy(candidate: dict, strategy: dict) -> dict:
    """独立检查候选证据与声明式策略；返回可直接写 W10 的裁决。"""
    checks = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    candidate = candidate if isinstance(candidate, dict) else {}
    strategy = strategy if isinstance(strategy, dict) else {}
    decision_logic = str(strategy.get("decision_logic") or "").strip()
    trigger_scenario = str(strategy.get("trigger_scenario") or "").strip()
    trigger_condition = str(strategy.get("trigger_condition") or "").strip()
    boundaries = strategy.get("boundary_conditions") or []
    overlap = evidence_overlap(candidate.get("intent_summary", ""), strategy)

    add("tool_result_success", candidate.get("tool_ok") is True)
    add(
        "user_not_negative",
        not bool((candidate.get("feedback_check") or {}).get("negative")),
    )
    add(
        "method_evidence_hash",
        bool(str(candidate.get("method_sha256") or "").strip()),
    )
    add(
        "declarative_scenario",
        len(trigger_scenario) >= 8,
        "%d chars" % len(trigger_scenario),
    )
    add(
        "declarative_logic",
        len(decision_logic) >= 12 and not _EXECUTABLE_LOGIC_RE.search(decision_logic),
        "executable marker requires review" if _EXECUTABLE_LOGIC_RE.search(decision_logic) else "",
    )
    add(
        "non_tool_only_trigger",
        not bool(trigger_condition and _TOOL_ONLY_TRIGGER_RE.match(trigger_condition)),
    )
    add(
        "applicability_boundary",
        isinstance(boundaries, list) and any(str(x).strip() for x in boundaries),
    )
    add(
        "evidence_to_strategy_overlap",
        overlap >= SEMANTIC_OVERLAP_MIN,
        "overlap=%.4f threshold=%.2f" % (overlap, SEMANTIC_OVERLAP_MIN),
    )

    hard_failures = {
        "tool_result_success",
        "user_not_negative",
        "declarative_logic",
        "non_tool_only_trigger",
    }
    failed = {item["check"] for item in checks if not item["ok"]}
    if failed & hard_failures:
        verdict = "false"
        reason = "hard_check_failed:" + ",".join(sorted(failed & hard_failures))
    elif failed:
        verdict = "pending"
        reason = "insufficient_evidence:" + ",".join(sorted(failed))
    else:
        verdict = "true"
        reason = "all_independent_checks_passed"

    return {
        "verifier": VERIFIER_ID,
        "verdict": verdict,
        "reason": reason,
        "evidence_overlap": overlap,
        "checks": checks,
    }
