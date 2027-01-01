#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""diegin_pattern_dedupe.py - 攻七模式去重的**历史残留收口**（ACC-OPS-049）

── 病根（独立闸门 G3 发现，2026-09-24）────────────────────────────
`tracker.notify_gongqi` 的 `pattern_id` 内含**秒级时间戳** ⇒ 同一错误类型每次复发都新建副本
（实测：`blocked_error_type == "command_failure" 执行命令前先dry-run或验证参数正确性` **重复 25 份**）。
副本中 `auto_promoted=False` 的那批会被 `generalize_from_patterns` **每轮重新尝试**，
而第四章语义门按「与既有 staging 相似度 ≥0.7」正确地逐条拦下 ⇒ 每轮落一条 skip 证据
⇒ `evidence_trail` 被灌满（500 条中 494 条同因）、通变门 `created` 恒为空。

新增来源已由 ACC-OPS-048 堵住（写入时按 (trigger_condition, decision_logic) 去重）。
本工具处置**历史残留**。

── 为什么是「归档」而不是「删除」────────────────────────────────
《沙漏 · 流动的记忆》§6.1 明确：`pattern` 空间保留策略为**永久保留（除非人工清理）**。
故本工具**不删除任何模式**，只把冗余副本移入 archived layer，并记录
`superseded_by` / `archive_reason` ⇒ 零数据丢失、可逆、幂等。

── 纪律 ────────────────────────────────────────────────────────
1. 默认 **dry-run**；必须显式 `--apply` 才写入。
2. 写入前自动备份 `success_patterns.json`（带时间戳）。
3. 幂等：二次运行应报告 0 项待处置。
4. 每个家族保留一名「代表」：优先选**已有 `pat_rule_<id>` staging 规则**且 `auto_promoted=True` 者，
   否则选最早创建者；代表的 confidence 取家族最大值（不丢失既有置信信号）。
5. 归档件保留 canonical_id、superseded_by 与全部历史证据，不物理删除。

用法:
  python engine/diegin_pattern_dedupe.py            # dry-run（默认）
  python engine/diegin_pattern_dedupe.py --apply
"""
import io, sys, os, json, shutil, datetime, collections

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE, "engine"))
sys.path.insert(0, os.path.join(BASE, "engine", "evo"))

PATTERNS_JSON = os.path.join(BASE, "engine", "evo", "rules", "success_patterns.json")


def _norm(x):
    return "".join((x or "").split())


def main(argv):
    apply = "--apply" in argv
    from evo.main import _get_engine
    e = _get_engine()

    all_pats = e.get_patterns(active_only=False)
    pats = [p for p in all_pats if getattr(p, "lifecycle_status", "") != "archived"]
    print("[DGEN-DEDUPE] 模式总数 = %d；活跃/待验证 = %d" % (len(all_pats), len(pats)))

    # 已有 pat_rule_<id> 的 pattern id（代表优先选它：该家族的泛化产物已存在）
    has_rule = set()
    for r in e.get_interceptions(active_only=False):
        rid = getattr(r, "id", "") or ""
        if rid.startswith("pat_rule_"):
            has_rule.add(rid[len("pat_rule_"):])

    fam = collections.defaultdict(list)
    for p in pats:
        fam[(_norm(getattr(p, "trigger_condition", "")), _norm(getattr(p, "decision_logic", "")))].append(p)

    plan = []
    for key, members in fam.items():
        if len(members) < 2:
            continue
        def rank(p):
            return (0 if (p.id in has_rule and getattr(p, "auto_promoted", False)) else 1,
                    str(getattr(p, "created_at", "")) or "9999")
        members = sorted(members, key=rank)
        keeper = members[0]
        redundant = members[1:]
        max_conf = max([float(getattr(m, "confidence", 0) or 0) for m in members] + [0.0])
        plan.append({"keeper": keeper, "redundant": redundant, "max_conf": max_conf,
                     "trigger": key[0][:60], "logic": key[1][:50]})

    n_red = sum(len(x["redundant"]) for x in plan)
    n_todo = n_red
    print("[DGEN-DEDUPE] 重复家族 = %d；冗余副本 = %d；其中**待归档** = %d" % (len(plan), n_red, n_todo))
    for x in plan:
        print("  x%d  %s | %s" % (1 + len(x["redundant"]), x["trigger"], x["logic"]))
        print("        keeper=%s (conf=%s)" % (x["keeper"].id, getattr(x["keeper"], "confidence", None)))
        for m in x["redundant"]:
            print("        - %s promoted=%s" % (m.id, getattr(m, "auto_promoted", None)))
    if not plan:
        print("[DGEN-DEDUPE] 无重复家族 ⇒ 已是幂等稳态，退出。")
        return 0
    if not apply:
        print("\n[DGEN-DEDUPE] DRY-RUN：未写入。加 --apply 执行。")
        return 0

    # 备份
    _bk = os.path.join(os.path.dirname(PATTERNS_JSON),
                       "success_patterns.json.bak_dedupe_%s" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    shutil.copy2(PATTERNS_JSON, _bk)
    print("[DGEN-DEDUPE] 已备份 -> %s" % os.path.basename(_bk))

    archived = 0
    for x in plan:
        k = x["keeper"]
        e.canonicalize_pattern(k)
        if x["max_conf"] > float(getattr(k, "confidence", 0) or 0):
            try:
                e.update_pattern(k.id, confidence=x["max_conf"])
            except Exception as _ex:
                print("  [WARN] keeper 置信度提升失败 %s: %s" % (k.id, _ex))
        for m in x["redundant"]:
            e.canonicalize_pattern(m)
            try:
                e.update_pattern(
                    m.id,
                    lifecycle_status="archived",
                    status="archived",
                    layer="archived",
                    validation_status="archived",
                    superseded_by=k.canonical_id,
                    archive_reason="semantic_duplicate_of:%s" % k.canonical_id,
                )
                archived += 1
            except Exception as _ex:
                print("  [WARN] 归档失败 %s: %s" % (m.id, _ex))
    try:
        e.save_all()
    except Exception as _ex:
        print("  [WARN] save_all 失败: %s" % _ex)
    print("[DGEN-DEDUPE] 已归档 %d 条冗余副本（未删除任何模式）" % archived)

    after = e.get_patterns(active_only=False)
    fam2 = collections.defaultdict(list)
    for p in after:
        if getattr(p, "lifecycle_status", "") == "archived":
            continue
        fam2[(_norm(getattr(p, "trigger_condition", "")), _norm(getattr(p, "decision_logic", "")))].append(p)
    left = sum(len(v) - 1 for v in fam2.values() if len(v) > 1)
    print("[DGEN-DEDUPE] 复检：模式总数 = %d（保留策略=永久，未删除）；活跃重复候选 = %d" % (len(after), left))
    return 0 if left == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
