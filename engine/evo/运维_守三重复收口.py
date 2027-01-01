# -*- coding: utf-8 -*-
"""守三重复项收口（ACC-OPS-040 / 2026-09-21）—— 可复跑, 默认只报不改。

病（实测 09-21）: ACC-OPS-032 已把「守三每次错误事件生成一条规则」造成的同 trigger 重复项
整治过一次（保留最早一条为规范件, 其余转 archived, 15 条）。但**归档不是终态**——当时
`update_interception` 没有这道门（模式侧早就有）, 于是任何调用方/陈旧内存都能把归档件搬回
主文件并写成 active。结果是: 规则合计 318 未变, 而 active 96 / archived 205, 基线 87 / 214;
按 trigger 家族看, tool_error_Bash active=8、image_url active=3（整治目标各为 1）, 归档文件
同步少了 9 条（214→205）。

本件做两件事, 都只碰规则库自身:
  ① 把「同 trigger 家族里非最早的那几条」恢复为 archived（规范件 = 最早创建的那条, 与
     ACC-OPS-032 同一口径）—— 走 `update_interception` + `save_all`, 归档分区随之正确;
  ② 先备份、后落盘, 落盘前 assert「派生计数 == 实际计数」, 落盘后复核一次（防"改数字"）。

用法:
  python 运维_守三重复收口.py            # dry-run: 只报将动哪几条 + 当前计数
  python 运维_守三重复收口.py --apply    # 备份 + 落盘 + 断言
  python 运维_守三重复收口.py --check    # 只报计数(含与基线比对), 不改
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
except Exception:
    pass

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

RULES = os.path.join(BASE, "rules")
F_MAIN = os.path.join(RULES, "interception_rules.json")
F_ARCH = os.path.join(RULES, "interception_rules_archive.json")
F_BASE = os.path.abspath(os.path.join(BASE, "..", "..", "var", "state", "system_baseline.json"))
FAMILY_PREFIX = "shousan_review_"          # 守三自动生成的家族（本次收口范围）


def _load(p):
    if not os.path.exists(p):
        return []
    return json.loads(io.open(p, encoding="utf-8").read())


def counts():
    """按 id 合并主+归档(归档为终态, 同 id 归档胜), 返回状态计数。"""
    m = {}
    for x in _load(F_MAIN):
        m[x["id"]] = x.get("lifecycle_status")
    for x in _load(F_ARCH):
        m[x["id"]] = x.get("lifecycle_status")
    c = {}
    for v in m.values():
        c[v or "?"] = c.get(v or "?", 0) + 1
    return c, len(m)


def families():
    """守三家族里 active 且同 trigger 有多条的 → 返回将被收口的 id 列表(保留最早)。"""
    live = _load(F_MAIN)
    fam = {}
    for x in live:
        if not str(x.get("id", "")).startswith(FAMILY_PREFIX):
            continue
        if x.get("lifecycle_status") not in ("active", "staging"):
            continue
        fam.setdefault(x.get("trigger_condition") or "", []).append(x)
    targets, keepers = [], []
    for trig, items in sorted(fam.items()):
        if len(items) < 2:
            continue
        items.sort(key=lambda x: str(x.get("created_at") or ""))
        keepers.append((trig, items[0]["id"], len(items)))
        targets += [x["id"] for x in items[1:]]
    return targets, keepers


def report(tag):
    c, tot = counts()
    print("[%s] 合计=%d 各状态=%s" % (tag, tot, dict(sorted(c.items()))))
    if os.path.exists(F_BASE):
        b = json.loads(io.open(F_BASE, encoding="utf-8").read())
        for k, key in (("active", "rules_active"), ("staging", "rules_staging"),
                       ("archived", "rules_archived")):
            bv, cv = b.get(key), c.get(k, 0)
            if bv is not None:
                print("      基线 %-8s=%-4s 实测=%-4s 差=%+d" % (k, bv, cv, cv - bv))
        bt = b.get("rules_total")
        if bt is not None:
            print("      基线 合计=%-4s 实测=%-4d 差=%+d" % (bt, tot, tot - bt))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="备份后落盘")
    ap.add_argument("--check", action="store_true", help="只报计数")
    a = ap.parse_args()

    targets, keepers = families()
    print("守三家族(同 trigger 多条 active)家族数=%d, 待收口=%d 条" % (len(keepers), len(targets)))
    for trig, kid, n in keepers:
        print("  规范件=%-56s 家族共 %d 条 | trigger=%s" % (kid, n, trig[:60]))
    for t in targets:
        print("   -> 待归档: %s" % t)
    report("收口前")
    if a.check or not a.apply:
        if not a.apply:
            print("\n(dry-run: 未改动。要落盘请加 --apply)")
        else:
            print("\n(--check: 未改动)")
        return 0
    if not targets:
        print("\n无待收口项(已幂等)。")
        return 0

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    for f in (F_MAIN, F_ARCH):
        if os.path.exists(f):
            shutil.copy2(f, f + ".pre_dedup_%s" % ts)
    print("\n已备份: *.pre_dedup_%s" % ts)

    import rule_engine as R
    eng = R.RuleEngine(rules_dir=RULES)
    done = []
    for rid in targets:
        if eng.update_interception(rid, lifecycle_status="archived"):
            done.append(rid)
        else:
            print("  !! 未生效: %s" % rid)
    eng.save_all(force=True)

    c, tot = counts()
    exp = json.load(io.open(os.path.join(RULES, "interception_rules.json"), encoding="utf-8"))
    arc = _load(F_ARCH)
    assert sum(1 for x in exp if x.get("lifecycle_status") == "archived") == 0, "主文件不该残留 archived"
    assert not any(x["id"] in done for x in exp), "被收口项仍在主文件"
    assert all(any(y["id"] == i for y in arc) for i in done), "被收口项未进归档文件"
    derived = {}
    for x in exp + arc:
        s = x.get("lifecycle_status") or "?"
        derived[s] = derived.get(s, 0) + 1
    assert derived == c, "assert 派生计数 != 实际计数: %s vs %s" % (derived, c)
    print("\n断言通过: 派生计数 == 实际计数 = %s" % dict(sorted(c.items())))
    report("收口后")
    return 0


if __name__ == "__main__":
    sys.exit(main())