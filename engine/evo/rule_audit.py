# -*- coding: utf-8 -*-
"""规则库与成功模式静态审计。

审计口径以《迭进》与《沙漏》真源为准：
- 真源未定义 ``principle:`` 标签，不据此批量告警。
- 只有可实时加载规则之间的“阻断 / 放行”互斥才算真实冲突。
- 相同触发条件但动作不互斥，归为重复触发组，交给持行与举一反三整理。
- staging、deprecating、archived 等非实时加载规则不参与冲突判定（P5）。
- 成功模式保留兼容 ID，同时必须有 canonical_id 与 shalou.pattern.v1 核心字段。
"""

from itertools import combinations


_VALID_SEVERITIES = {"critical", "high", "medium", "low"}
_BLOCK_PREFIXES = ("block", "deny", "reject", "iron_wall")
_ALLOW_PREFIXES = ("allow", "permit", "pass")
_PATTERN_REQUIRED = (
    "canonical_id",
    "source",
    "success_context",
    "confidence",
    "status",
    "layer",
)


def _action_class(action):
    """把动作字符串归为 block / allow / advisory / other。"""
    head = str(action or "").split(";", 1)[0].strip().lower()
    if head.startswith(_BLOCK_PREFIXES):
        return "block"
    if head.startswith(_ALLOW_PREFIXES):
        return "allow"
    if head.startswith((
        "suggest", "audit", "remind", "warn", "pre_check", "dry_run",
        "verify_", "check_", "建议", "提示",
    )):
        return "advisory"
    return "other"


def _is_realtime_loadable(rule):
    """按真源口径判断规则是否会进入实时加载。"""
    status = rule.get("status")
    layer = rule.get("layer")
    if status is not None:
        return status == "active" and (layer is None or layer == "active")
    return rule.get("lifecycle_status") == "active"


def _rule_id(rule):
    return str(rule.get("id") or "?")


def _schema_items(rule):
    """检查真源明确要求的核心字段，不引入未定义标签门槛。"""
    rid = _rule_id(rule)
    items = []
    if not rule.get("trigger_condition"):
        items.append({"severity": "error", "msg": f"{rid}: 缺少 trigger_condition"})
    if not rule.get("action"):
        items.append({"severity": "error", "msg": f"{rid}: 缺少 action"})

    confidence = rule.get("confidence", 0)
    if confidence <= 0:
        items.append({"severity": "error", "msg": f"{rid}: 置信度为0，规则无效"})
    elif confidence < 2.0:
        items.append({
            "severity": "warning",
            "msg": f"{rid}: 置信度过低({confidence})，建议降权",
        })

    severity = rule.get("severity", "")
    if severity not in _VALID_SEVERITIES:
        items.append({
            "severity": "warning",
            "msg": f"{rid}: 严重度'{severity}'非标准值(critical/high/medium/low)",
        })
    return items


def audit_rule_library(rules, patterns):
    """生成规则库审计结果。

    保留 checks.errors / checks.warnings 兼容旧调用方，同时把重复触发和
    真实冲突拆成独立字段，避免 UI 将全部 warning 误称为“规则冲突”。
    """
    checks = {"passed": 0, "warnings": 0, "errors": 0, "items": []}

    for rule in rules:
        items = _schema_items(rule)
        for item in items:
            if item["severity"] == "error":
                checks["errors"] += 1
            elif item["severity"] == "warning":
                checks["warnings"] += 1
            if item not in checks["items"]:
                checks["items"].append(item)
        if not items:
            checks["passed"] += 1

    loadable = [r for r in rules if _is_realtime_loadable(r)]
    by_trigger = {}
    for rule in loadable:
        trigger = str(rule.get("trigger_condition") or "").strip()
        if trigger:
            by_trigger.setdefault(trigger, []).append(rule)

    duplicate_groups = []
    true_conflicts = []
    for trigger, group in by_trigger.items():
        if len(group) < 2:
            continue

        ids = [_rule_id(r) for r in group]
        actions = [str(r.get("action") or "") for r in group]
        action_classes = [_action_class(r.get("action")) for r in group]
        duplicate_groups.append({
            "trigger_condition": trigger,
            "rule_ids": ids,
            "actions": actions,
            "action_classes": action_classes,
            "pair_count": len(group) * (len(group) - 1) // 2,
        })

        for left, right in combinations(zip(group, ids, action_classes), 2):
            r1, id1, class1 = left
            r2, id2, class2 = right
            if {class1, class2} == {"block", "allow"}:
                true_conflicts.append({
                    "trigger_condition": trigger,
                    "rule_ids": [id1, id2],
                    "actions": [
                        str(r1.get("action") or ""),
                        str(r2.get("action") or ""),
                    ],
                    "action_classes": [class1, class2],
                })

    duplicate_pair_count = sum(g["pair_count"] for g in duplicate_groups)
    return {
        "principle": "去伪存真·规则验证",
        "total_rules": len(rules),
        "total_patterns": len(patterns),
        "checks": checks,
        "conflicts": {
            "true_conflict_count": len(true_conflicts),
            "true_conflicts": true_conflicts,
            "duplicate_group_count": len(duplicate_groups),
            "duplicate_pair_count": duplicate_pair_count,
            "duplicate_trigger_groups": duplicate_groups,
        },
        "patterns": audit_pattern_library(patterns),
        "health": (
            "good"
            if checks["errors"] == 0 and not true_conflicts
            else "needs_attention"
        ),
    }


def _pattern_get(pattern, key, default=None):
    if isinstance(pattern, dict):
        return pattern.get(key, default)
    return getattr(pattern, key, default)


def audit_pattern_library(patterns):
    """验证 pattern 真源字段、兼容 ID 与语义重复。

    旧 ID 不强制改写，避免破坏历史引用；新写入和迁移对象必须携带
    canonical_id。语义重复按 (trigger_condition, decision_logic) 归一化判定。
    """
    missing = []
    invalid = []
    duplicate_groups = []
    by_semantic_key = {}
    active = 0

    for pattern in patterns:
        pid = str(_pattern_get(pattern, "id", "") or "?")
        lifecycle = str(_pattern_get(pattern, "lifecycle_status", "") or "")
        layer = str(_pattern_get(pattern, "layer", "") or "")
        if lifecycle == "active" and layer != "archived":
            active += 1
        absent = [k for k in _PATTERN_REQUIRED if not _pattern_get(pattern, k)]
        if absent:
            missing.append({"pattern_id": pid, "fields": absent})
        cid = str(_pattern_get(pattern, "canonical_id", "") or "")
        if cid and not (
            cid.startswith("pattern_") and len(cid.split("_")) >= 3
        ):
            invalid.append({"pattern_id": pid, "field": "canonical_id", "value": cid})
        trigger = "".join(str(_pattern_get(pattern, "trigger_condition", "") or "").split())
        decision = "".join(str(_pattern_get(pattern, "decision_logic", "") or "").split())
        if trigger and decision and lifecycle == "active":
            by_semantic_key.setdefault((trigger, decision), []).append(pid)

    for (trigger, decision), ids in by_semantic_key.items():
        if len(ids) < 2:
            continue
        duplicate_groups.append({
            "trigger_condition": trigger,
            "decision_logic": decision[:160],
            "pattern_ids": ids,
            "duplicate_count": len(ids) - 1,
        })

    return {
        "total": len(patterns),
        "active": active,
        "missing_required_count": len(missing),
        "missing_required": missing,
        "invalid_canonical_id_count": len(invalid),
        "invalid_canonical_ids": invalid,
        "semantic_duplicate_group_count": len(duplicate_groups),
        "semantic_duplicate_count": sum(g["duplicate_count"] for g in duplicate_groups),
        "semantic_duplicate_groups": duplicate_groups,
        "schema_ok": not missing and not invalid,
    }
