# ============================================
# 迭进路DGEN 核心引擎
# 元原则框架(全域常驻不可绕过):
#   守三(负向纠错): 观不足->省其因->正其行
#   攻七(正向强化): 识长处->炼精华->固其用
#   一二不过三(三错阀): 初错立规->再错固规->三错请裁决
#   举一反三(跨域泛化): 举一->反三->通百
#   去伪存真(真伪门): 言必有证->证必可验->验证为真
# ============================================

#!/usr/bin/env python3


# -*- coding: utf-8 -*-


"""


diegin-evo 统一入口模块


迭进自主生成和维护


"""


import os


import sys


import json


from pathlib import Path


from typing import Dict, List, Any, Optional


sys.path.insert(0, str(Path(__file__).parent))


from rule_engine import (


    RuleEngine,


    InterceptionRule,


    SuccessPattern,


    MetaExperience,


    Precedent,


    get_seed_interceptions,


    init_rules_if_empty


)


from arbiter import ConflictArbiter, ResolutionType, ArbitrationResult


from reviewer import Reviewer, ROIReviewer, ReviewSignal, ReviewResult


from tracker import BehaviorTracker


from war_game import WarGameEngine


from dashboard import HealthDashboard, run_health_check

from pacemaker import PaceMaker, get_pacemaker as _get_pacemaker_inst
from closure import ClosureGate, get_closure as _get_closure_inst
from evidence_vault import EvidenceVault, get_vault as _get_vault_inst
from constancy import TaskRegistry, get_constancy as _get_constancy_inst
from self_mirror import SelfMirror, get_self_mirror as _get_self_mirror_inst


# ============================================================


# Memory V2 适配层（迭进 ↔ 长期记忆）— 替代 MemPalace

# ============================================================

_ENGINE_DIR = str(Path(__file__).parent.parent)  # engine/
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)
from shalou.diegin_integration import (
    memory_search as mempalace_search,
    memory_archive as dgen_archive,
    get_memory_stats,
    close_memory,
    memory_format_context,
)
_MEMPALACE_AVAILABLE = True

#


import datetime


try:

    from error_detector import ErrorDetector, get as get_detector

    _detector = ErrorDetector()


    # 初始化 tracker

    try:

        _tk = None

        _detector._tracker = _tk

    except Exception:

        pass


    _detector_active = True

except Exception:

    _detector = None

    _detector_active = False


# detect_success 全局成功模式检测入口

def detect_failure(ctx: dict) -> dict:

    """

    全局操作失败检测

    检测

    ctx = {

        "op": "file_write" | "cmd" | "git_push",

        "path": "...",           # file path (for file_write)

        "data": b"...",          # written content (for file_write)

        "cmd": "...",            # command (for cmd/git_push)

        "exit": 0,               # exit code

        "out": "...",            # stdout

        "err": "...",            # stderr

        "dur": 1234              # duration ms

    }

    返回检测结果dict

    """

    if not _detector_active or _detector is None:

        return {}

    return _detector.detect_and_record(ctx) or {}


# detect_success 全局成功模式检测入口

_SUCCESS_LOG_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "workspace", "success_log.json")

def _load_success_log():
    try:
        if os.path.exists(_SUCCESS_LOG_FILE):
            with open(_SUCCESS_LOG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return []

def _save_success_log(log):
    try:
        os.makedirs(os.path.dirname(_SUCCESS_LOG_FILE), exist_ok=True)
        with open(_SUCCESS_LOG_FILE, "w", encoding="utf-8") as f:
            json.dump(log, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

_success_log = _load_success_log()   # file-backed


def detect_success(ctx: dict) -> dict:

    """检测操作成功并持久化到 success_patterns.json"""

    global _success_log


    if not _detector_active:

        return {}


    score = 0

    reasons = []


    # 时间因素

    dur = ctx.get("duration_ms", 0)

    if dur > 0 and dur < 10000:

        score += 1

        reasons.append("fast")


    # 零重试

    retry = ctx.get("retry_count", 0)

    if retry == 0:

        score += 1

        reasons.append("no_retry")


    # 复杂操作成功

    op = ctx.get("op", "")

    if op in ("git_push", "release", "file_write"):

        if retry == 0 and dur < 60000:

            score += 2

            reasons.append("complex_ops_success")


    if score >= 2:

        entry = {

            "time": datetime.datetime.now().isoformat(),

            "op": op,

            "detail": ctx.get("detail", "")[:80],

            "score": score,

            "reasons": reasons

        }

        _success_log.append(entry)
        _save_success_log(_success_log)


        # 持久化到 success_patterns.json

        if score >= 3:

            try:

                from rule_engine import RuleEngine, SuccessPattern

                import datetime as dt

                engine = _get_engine()

                pattern_id = f"auto_success_{op}_{len(_success_log)}"

                # 检查是否已有同类模式，有则加强置信度

                existing_pattern = engine.get_pattern_by_id(pattern_id)

                if existing_pattern:

                    engine.update_pattern(pattern_id, confidence=min(5.0, existing_pattern.confidence + 0.5),

                                          triggered_count=existing_pattern.triggered_count + 1)

                else:

                    new_pattern = SuccessPattern(

                        id=pattern_id,

                        pattern_name=f"自动提取: {op} 成功模式",

                        trigger_scenario=f"{op} 操作成功",

                        decision_logic=f"op={op} score={score} reasons={','.join(reasons)}",

                        micro_template=f"{op}成功: {','.join(reasons)}",

                        logic_score=4.0,

                        outcome_score=4.0,

                        confidence=min(5.0, score + 1.0),

                        source="auto_detect",

                        lifecycle_status="active",

                        created_at=dt.datetime.now().isoformat(),

                        triggered_count=1

                    )

                    engine.add_pattern(new_pattern)

                engine.save_all()

            except Exception:

                pass


        return {"detected": True, "score": score, "reasons": reasons}


    return {"detected": False}


def ensure_three_strikes(error_type: str, detail: str = "", severity: str = "high") -> dict:

    """

    ??检测

    检测

    由 detect_failure 自动调用


    示例:

        ensure_three_strikes("encoding_write_corruption", "PowerShell写入编码错误")

    """

    if not _detector_active or _detector is None:

        return {}

    return _detector.detect_and_record({

        "op": "file_write",

        "path": "",

        "data": b"",

        "force_error": error_type,

        "force_detail": detail,
        "force_severity": severity

    }) or {}


def get_strike_status(error_type: str = None) -> dict:

    """获取错误触发状态"""

    try:

        try:

            from main import _get_tracker as _gt

            tracker = _gt()

        except:

            tracker = None

        if tracker is None:

            return {"status": "tracker_not_available"}

        if error_type:

            rule = tracker.rule_engine.get_interception_by_id(f"self_error_{error_type}")

            if rule:

                return {

                    "error_type": error_type,

                    "triggered_count": getattr(rule, "triggered_count", 0),

                    "severity": getattr(rule, "severity", "unknown"),

                    "confidence": getattr(rule, "confidence", 0),

                    "lifecycle": getattr(rule, "lifecycle_status", "unknown")

                }

            return {"error_type": error_type, "status": "never_triggered"}

        # ??全局操作失败检测

        rules = tracker.rule_engine.get_interceptions(active_only=False)

        strikes = []

        for r in rules:

            if getattr(r, "triggered_count", 0) > 0:

                strikes.append({

                    "id": getattr(r, "id", ""),

                    "triggered": getattr(r, "triggered_count", 0),

                    "severity": getattr(r, "severity", ""),

                    "lifecycle": getattr(r, "lifecycle_status", "")

                })

        return {"status": "ok", "strike_rules": strikes}

    except Exception as e:

        return {"status": "error", "detail": str(e)}


# [自动修复] 迭进引擎注释

_last_generalization_check = None


def _dgen_manifest_path() -> str:
    """泛化源清单路径（var/state/dgen_generalized.json）"""
    return os.path.join(os.path.dirname(__file__), "..", "..", "var", "state", "dgen_generalized.json")


def _load_dgen_manifest() -> dict:
    """读取泛化源清单：{src_name: [rule_id, ...]}"""
    import json as _json
    try:
        with open(_dgen_manifest_path(), "r", encoding="utf-8") as _f:
            _m = _json.load(_f)
            return _m if isinstance(_m, dict) else {}
    except Exception:
        return {}


def _mark_dgen_generalized(src_name: str, rule_id: str) -> None:
    """记录已泛化源（防删除后再生）"""
    import json as _json
    try:
        _m = _load_dgen_manifest()
        _m.setdefault(src_name, [])
        if rule_id not in _m[src_name]:
            _m[src_name].append(rule_id)
        with open(_dgen_manifest_path(), "w", encoding="utf-8") as _f:
            _json.dump(_m, _f, ensure_ascii=False, indent=2)
    except Exception:
        pass


_VECTORIZER = None

def _get_vectorizer():
    """语义距离向量器（懒加载单例）"""
    global _VECTORIZER
    if _VECTORIZER is None:
        try:
            from shalou.vectorizer import SimpleVectorizer
            _VECTORIZER = SimpleVectorizer()
        except Exception:
            _VECTORIZER = None
    return _VECTORIZER

def _is_pseudo_generalization(candidate_text: str, existing_texts: List[str],
                              threshold: float = None) -> Optional[str]:
    """定稿第四章：推导的跨场景候选规则之间须满足语义距离阈值，否则判定伪泛化
    （复制而非泛化），不进入 staging。返回与之过度相似的既有候选文本。

    [S7-06] 命名与真源统一：本函数不再直连 `vz.calc_similarity`，改为委托唯一入口
      `evo.similarity.is_pseudo_generalization()`（度量名 semantic_similarity，余弦，[0,1]）；
      阈值改由阈值真源 `generalize.similarity_threshold` 提供（threshold=None 时读取）。
      **方向未改**：仍为 similarity >= 阈值 ⇒ 伪泛化（原文方向歧义已登记听证）。
      向量器仍走本模块的 `_get_vectorizer()`（保留注入缝：tests/evo/test_generalize_guard.py
      与宿主替换均 monkeypatch 该函数；若删掉它，既有回归会断）。
    """
    try:
        from evo import similarity as _sim
        return _sim.is_pseudo_generalization(candidate_text, existing_texts, threshold,
                                            vectorizer=_get_vectorizer())
    except Exception:
        return None


def generalize_cross_domain() -> list:
    """举一反三：跨域泛化（v3.7 多领域合并 + 迁移性证明）
    将一个领域的 domain_rule 合并泛化到其余全部领域
    置信度 3.0 → 7.0；created 带迁移理由（src→targets + 适配说明）
    """
    import json
    domain_dir = os.path.join(os.path.dirname(__file__), "rules", "domain_rules")
    if not os.path.exists(domain_dir):
        return []
    domain_files = [f for f in os.listdir(domain_dir) if f.endswith(".json") and f != ".gitkeep" and not f.startswith("session")]
    if not domain_files:
        return []
    all_domains = {}
    for df in domain_files:
        dpath = os.path.join(domain_dir, df)
        with open(dpath, "r", encoding="utf-8") as f:
            try:
                rules = json.load(f)
                if isinstance(rules, list):
                    all_domains[df.replace(".json", "")] = rules
            except Exception:
                pass
    if len(all_domains) < 2:
        return []
    domain_names = list(all_domains.keys())
    engine = _get_engine()
    _all_rule_ids = [r.id for r in engine.get_interceptions(active_only=False)]
    manifest = _load_dgen_manifest()
    created = []
    for src_name in domain_names:
        src_rules = all_domains[src_name]
        src_manifest = manifest.get(src_name, [])
        tgts = [t for t in domain_names if t != src_name]
        if not tgts:
            continue
        tgt_labels = [t.replace("domain_", "").replace("_", " ") for t in tgts]
        for src_rule in src_rules:
            name = src_rule.get("name", "")
            _src_id = src_rule.get("id", name)
            if _src_id in src_manifest:
                continue
            # P4-13 泛化源兜底：任何状态已有规则 ID 含该领域规则 id（如 L4 归档 xdomain_*）→ 视为已泛化，防新环境无 manifest 时再生
            if any(_src_id in _rid or _rid.endswith(_src_id[:20]) for _rid in _all_rule_ids):
                _mark_dgen_generalized(src_name, _src_id)
                continue
            desc = src_rule.get("description", "")
            adapted_desc = desc
            for _t in tgts:
                _tl = _t.replace("domain_", "").replace("_", " ")
                adapted_desc = adapted_desc.replace("code", _tl).replace("data", _tl).replace("writing", _tl)
            if adapted_desc == desc:
                adapted_desc = "跨域: " + desc
            rid = "xdomain_merged_" + src_name.replace("domain_", "") + "_" + _src_id[:20]
            existing = engine.get_interception_by_id(rid)
            if existing:
                _mark_dgen_generalized(src_name, _src_id)
                continue
            trig = "domain in " + repr(tgts)
            import datetime as dt
            from rule_engine import InterceptionRule
            reason = "从 " + src_name.replace("domain_", "") + " 泛化到 " + str(len(tgts)) + " 个领域: " + ", ".join(tgt_labels)
            new_rule = InterceptionRule(
                id=rid,
                trigger_condition=trig,
                action="suggest_cross_domain; " + adapted_desc[:80],
                severity="low",
                tags=["attack", "举一反三", "cross_domain", "merged"] + tgts,
                logic_score=7.0, outcome_score=7.0, confidence=7.0,
                source="learned",
                source_review=reason,
                lifecycle_status="staging",
                created_at=dt.datetime.now().isoformat(),
                valid_until="", last_triggered="",
                boundary_conditions=[adapted_desc[:120]],
                invalid_conditions=[], triggered_count=0, ignored_count=0, override_count=0,
                last_ignored="", block_count=0, blocked_rules=[]
            )
            engine.add_interception(new_rule)
            created.append({"id": rid, "src": src_name, "targets": list(tgts), "reason": reason})
            _mark_dgen_generalized(src_name, _src_id)
    if created:
        engine.save_all()
    return created


def generalize_from_patterns() -> list:
    """举一反三：从成功模式泛化为拦截规则
    将 high-confidence success_patterns 转化为 seed 类型的拦截规则
    让 AI 在正确行为被检测到时获得正向引导
    """
    from rule_engine import InterceptionRule, SuccessPattern
    import datetime as dt
    engine = _get_engine()
    patterns = engine.get_patterns(active_only=True)
    created = []
    for p in patterns:
        # P4-13 泛化源拦截①：空壳模式（decision_logic 为空）不泛化，避免复制无实质决策逻辑的空壳规则
        if not (getattr(p, "decision_logic", "") or "").strip():
            continue
        # P4-13 泛化源拦截②：已泛化过的模式（auto_promoted）不重复泛化，防删除后再生
        if getattr(p, "auto_promoted", False):
            continue
        # [P4-20260806] 自动提取质量门：噪音模式不派生规则（去伪存真·证必可验）
        try:
            from rule_engine import _noise_reason as _nr
            _why = _nr(getattr(p, "decision_logic", "") or "")
            if _why:
                continue
        except Exception:
            pass
        tc = getattr(p, "triggered_count", 0) or 0
        conf = getattr(p, "confidence", 0) or 0
        os_val = getattr(p, "outcome_score", 0) or 0
        # 攻七强化 Q3: 泛化提速 - 同场景复用≥2次 或 高置信度(≥4.5) 即触发泛化
        # 复用本身即验证信号（人类跨域迁移也是先快后验证）
        if tc < 2 and conf < 4.5:
            continue
        cond = getattr(p, "trigger_condition", "") or p.trigger_scenario
        # [P2-20260825] 钩子上下文适配：op_contains(错误类型) → blocked_error_type == "X"
        # success pattern 的 trigger 在引擎内部上下文(op 含错误类型名)可命中；但派生拦截规则在
        # 钩子 pre_tool 上下文(command/text=命令文本)评估，错误类型名不会出现在命令文本 → 死规则。
        # 改写后若能在 RULE-GUARD 真实钩子模板下命中(blocked_error_type 模板已覆盖 command_failure/tool_error_Bash)则采用。
        import re as _re_tc
        _err_m = _re_tc.fullmatch(r"op_contains\((\w+)\)", cond.strip())
        if _err_m:
            _alt = 'blocked_error_type == "%s"' % _err_m.group(1)
            try:
                _live_issues = engine.validate_trigger_live(_alt)
                if not any(i.startswith("[P2]") for i in _live_issues):
                    cond = _alt
            except Exception:
                pass
        rid = "pat_rule_" + p.id
        existing = engine.get_interception_by_id(rid)
        if existing:
            continue
        # 定稿第四章：语义距离阈值——候选与既有 staging 候选相似度≥0.7 → 伪泛化，不入 staging
        _existing_staging_texts = [
            (str(getattr(r, "trigger_condition", "") or "") + " " + str(getattr(r, "action", "") or ""))
            for r in engine.get_interceptions(active_only=False)
            if getattr(r, "lifecycle_status", "") == "staging"
        ]
        _cand_text = (cond + " " + str(getattr(p, "decision_logic", "") or ""))[:200]
        _pseudo_sim = _is_pseudo_generalization(_cand_text, _existing_staging_texts)
        if _pseudo_sim is not None:
            # 伪泛化记录边界（去伪存真·证必可验）：不进入 staging
            try:
                _v = _get_vault_inst()
                _v.record(rid, "skip", f"伪泛化拦截: 与既有staging候选语义相似度≥0.7", source="generalize_semantic_gate")
            except Exception:
                pass
            continue
        new_rule = InterceptionRule(
            id=rid,
            trigger_condition=cond,
            action="suggest_from_pattern; " + (p.decision_logic[:60] if hasattr(p, "decision_logic") else ""),
            severity="low",  # [FIX v3.8.1] suggest_from_pattern 为正向建议语义, 固定 low 防 medium→escalate 误判
            tags=["attack", "举一反三", "from_pattern"],
            logic_score=conf, outcome_score=os_val, confidence=conf,
            source="learned",
            source_review="generalize_from_patterns: " + p.id,
            lifecycle_status="staging",
            created_at=dt.datetime.now().isoformat(),
            valid_until="", last_triggered="",
            boundary_conditions=[p.micro_template if hasattr(p, "micro_template") else ""],
            invalid_conditions=[], triggered_count=0, ignored_count=0, override_count=0,
            last_ignored="", block_count=0, blocked_rules=[]
        )
        engine.add_interception(new_rule)
        created.append(rid)
        try:
            from rule_engine import _state_round as _ac_state_round
            from abstract_chain import stage_abstract as _stage_abstract
            _ac_round = int(_ac_state_round() or 0)
            _ac_result = _stage_abstract(
                base_rule_id=rid,
                generalized_condition=cond,
                generalized_action=new_rule.action,
                confidence=conf,
                created_round=_ac_round,
                support_score=min(1.0, float(tc or 0) / 3.0),
                semantic_similarity=0.0,
                source_pattern_id=p.id,
            )
            if not _ac_result.get("ok"):
                print("  [W03] abstract staging skipped: %s" % _ac_result)
        except Exception as _ac_exc:
            print("  [W03] abstract staging error: %s" % type(_ac_exc).__name__)
        engine.update_pattern(p.id, auto_promoted=True, promoted_from="generalize", promoted_at=dt.datetime.now().isoformat())
    if created:
        engine.save_all()
    return created


def generalize_rule(new_rule_id: str = None) -> list:

    """举一反三：从单条规则推导跨场景通用候选规则

    步骤:

    1. 解析源规则的 trigger_condition + action + severity

    2. 判断源规则所属类别

    3. 查找其他类别中是否有同类规则

    4. 为缺失类别生成适配候选规则

    5. 结果写入 _last_generalization_check 供外部读取

    """

    global _last_generalization_check


    try:

        from rule_engine import InterceptionRule

        engine = _get_engine()

        all_rules = engine.get_interceptions(active_only=False)


        if not all_rules:

            _last_generalization_check = {"time": "", "candidates": [], "groups": {}}

            return []


        # Step 1: 分类规则

        groups = {}  # category -> [(rule_id, severity, trigger_condition, action)]

        cat_map = {}  # rule_id -> category


        for r in all_rules:

            rid = getattr(r, 'id', '') or ''

            sev = getattr(r, 'severity', 'medium') or 'medium'

            trig = getattr(r, 'trigger_condition', '') or ''

            act = getattr(r, 'action', '') or ''

            tags = getattr(r, 'tags', []) or []


            # deduce category from tags & id (priority: specific -> general)

            # Check specific tags FIRST, 'global' is too broad

            if 'self_error' in tags or '一二不过三' in tags:

                cat = 'self_healing'

            elif 'irreversible' in tags or 'risk_control' in tags:

                cat = 'risk_security'

            elif 'filesystem' in tags or 'io' in tags or 'encoding' in tags:

                cat = 'io_filesystem'

            elif 'toolchain' in tags or 'execution' in tags or 'shell' in tags or 'powershell' in tags:

                cat = 'toolchain'

            elif 'marker' in tags or 'decision_enforcement' in tags or 'routing_coverage' in tags or 'marker_enforcement' in tags:

                cat = 'marker_coverage'

            elif 'safety_valve' in tags or 'loop' in tags:

                cat = 'loop_protection'

            elif 'context_guard' in tags or 'interruption' in tags or 'subagent' in tags:

                cat = 'context_guard'

            elif 'communication' in tags or 'logic' in tags or 'task_management' in tags:

                cat = 'communication_logic'

            elif 'safety' in tags or 'quality' in tags or 'delivery' in tags:

                cat = 'quality_delivery'

            elif 'system_safety' in tags:

                cat = 'system_safety'

            else:

                cat = 'general'


            key = f"{sev}/{cat}"

            if key not in groups:

                groups[key] = []

            groups[key].append((rid, sev, trig, act))

            cat_map[rid] = cat


        # Step 2: 获取所有类别

        all_cats = set()

        for key in groups:

            _, cat = key.split('/', 1)

            all_cats.add(cat)

        all_sevs = {'critical', 'high', 'medium', 'low'}


        candidates = []


        # Strategy A: 严重度缺失泛化 (existing logic enhanced)

        for cat in all_cats:

            cat_sevs = set()

            for key in groups:

                k_sev, k_cat = key.split('/', 1)

                if k_cat == cat:

                    cat_sevs.add(k_sev)

            missing = all_sevs - cat_sevs

            if missing:

                # Find a similar rule from another category to use as template

                template_rule = None

                template_cat = None

                for key in groups:

                    k_sev, k_cat = key.split('/', 1)

                    if k_sev in missing and k_cat != cat:

                        template_rule = groups[key][0]

                        template_cat = k_cat

                        break

                if template_rule:

                    rid, sev, trig, act = template_rule

                    candidates.append({

                        "type": "severity_gap",

                        "source": rid,

                        "source_cat": template_cat,

                        "target_cat": cat,

                        "missing_severity": list(missing),

                        "suggested_condition": trig.replace(template_cat, cat) if template_cat in trig else f"{cat}_related_issue",

                        "action": "review_and_adapt",

                        "reason": f"类别 [{cat}] 缺少 {list(missing)} 严重度规则，建议从 [{template_cat}] 的 {rid} 适配"

                    })


        # Strategy B: 跨类别触发条件泛化

        for cat in all_cats:

            cat_rules = []

            for key in groups:

                k_sev, k_cat = key.split('/', 1)

                if k_cat == cat:

                    cat_rules.extend(groups[key])


            if not cat_rules:

                continue


            # Pick the highest severity rule as the "seed" for this category

            seed = max(cat_rules, key=lambda x: ('critical','high','medium','low').index(x[1]) if x[1] in ('critical','high','medium','low') else 99)

            seed_rid, seed_sev, seed_trig, seed_act = seed


            # Check other categories for similar patterns

            for other_cat in all_cats:

                if other_cat == cat:

                    continue


                # Count how many rules other_cat has at this severity

                other_key = f"{seed_sev}/{other_cat}"

                other_rules_count = len(groups.get(other_key, []))


                if other_rules_count == 0:

                    # This category doesn't have a similar high-severity rule - candidate!

                    candidates.append({

                        "type": "cross_domain_adapt",

                        "source": seed_rid,

                        "source_cat": cat,

                        "target_cat": other_cat,

                        "target_severity": seed_sev,

                        "suggested_condition": f"{other_cat}_related_{seed_trig.split('_')[-1] if '_' in seed_trig else seed_trig[:20]}",

                        "suggested_action": seed_act,

                        "reason": f"[{cat}] 有 {seed_sev} 规则 {seed_rid}，但 [{other_cat}] 无同等级规则，建议适配"

                    })


        # Strategy C: 一二不过三模式泛化

        self_error_rules = [r for r in all_rules if 'self_error' in (getattr(r, 'id', '') or '')]

        if len(self_error_rules) >= 2:

            # Key insight: two+ self-error rules detected → create a general "error pattern detection" rule

            error_types = set()

            for r in self_error_rules:

                rid = getattr(r, 'id', '') or ''

                etype = rid.replace('self_error_', '')

                error_types.add(etype)

            if len(error_types) >= 2:

                candidates.append({

                    "type": "self_healing_generalization",

                    "source": ', '.join([getattr(r, 'id', '') or '' for r in self_error_rules[:3]]),

                    "source_cat": "self_healing",

                    "target_cat": "general",

                    "target_severity": "medium",

                    "suggested_condition": "detected_known_error_pattern",

                    "suggested_action": "auto_apply_一二不过三",

                    "reason": f"已检测到 {len(self_error_rules)} 个自愈规则 ({', '.join(list(error_types)[:3])})，建议创建通用错误模式检测规则"

                })


        # Deduplicate

        seen = set()

        unique_candidates = []

        for c in candidates:

            key = f"{c['type']}|{c.get('target_cat','')}|{c.get('source','')}"

            if key not in seen:

                seen.add(key)

                unique_candidates.append(c)


        _last_generalization_check = {

            "time": __import__('datetime').datetime.now().isoformat(),

            "candidates": unique_candidates,

            "groups": {k: len(v) for k, v in groups.items()},

            "strategies": ["severity_gap", "cross_domain_adapt", "self_healing_generalization"]

        }


        # [规则] 自动泛化规则超过10条critical/high时，清理旧规则
        _auto_written = []
        _high_sev = {"critical", "high"}
        
        # 规则数量达到30条时触发清理
        try:
            old_auto = [r for r in engine.get_interceptions(active_only=False) if r.source == "auto_generalized"]
            if len(old_auto) >= 30:
                old_auto.sort(key=lambda r: getattr(r, "created_at", "") or "")
                to_remove = old_auto[:-20]  # 保留最新20条规则
                for r in to_remove:
                    try:
                        engine.delete_interception(r.id)
                    except Exception:
                        pass
        except Exception:
            pass
        
        for c in unique_candidates:
            if len(_auto_written) >= 10:
                break
            # 清理完成
            sev = c.get("target_severity", None)
            if sev is None and "missing_severity" in c:
                sev_list = c["missing_severity"]
                sev = sev_list[0] if sev_list else "medium"
            if sev is None:
                sev = "medium"
            # ?? critical/high
            if str(sev) not in _high_sev:
                continue
            try:
                from rule_engine import InterceptionRule
                import datetime as dt
                target_cat = c.get("target_cat", "general")
                source_id = c.get("source", "auto")
                rid = f"gen_{source_id[:20]}_{target_cat[:15]}_{dt.datetime.now().strftime('%H%M%S%f')[:10]}"
                existing = engine.get_interception_by_id(rid)
                if not existing:
                    # Determine severity
                    sev = c.get("target_severity", None)
                    if sev is None and "missing_severity" in c:
                        sev_list = c["missing_severity"]
                        sev = sev_list[0] if sev_list else "medium"
                    if sev is None:
                        sev = "medium"
                    # Determine trigger condition
                    trig = c.get("suggested_condition", c.get("source", "auto"))
                    # Determine action
                    act = c.get("suggested_action", "check_and_auto_resolve")
                    new_rule = InterceptionRule(
                        id=rid,
                        trigger_condition=str(trig),
                        action=str(act),
                        severity=str(sev),
                        tags=["auto_generalized", target_cat],
                        logic_score=3.0, outcome_score=3.0, confidence=3.0,
                        source="auto_generalized",
                        lifecycle_status="cached",
                        created_at=dt.datetime.now().isoformat(),
                    )
                    engine.add_interception(new_rule)
                    _auto_written.append(rid)
            except Exception:
                pass

        if _auto_written:
            try:
                engine.save_all()
                _last_generalization_check["auto_written"] = _auto_written
                print(f"[DGEN:AUTO] 自动写入 {len(_auto_written)} 条规则")
            except Exception:
                pass


        return unique_candidates


    except Exception as e:

        return []


def get_generalization_status() -> dict:

    """获取泛化状态"""

    return {

        "last_check": _last_generalization_check,

        "detector_active": _detector_active,

        "success_log_count": len(_success_log)

    }


# [自动修复] 迭进引擎注释

def quad_health() -> dict:

    """四引擎健康度报告"""

    return {

        "detector": {

            "active": _detector_active,

            "detections": len(_detector._log) if _detector and _detector_active else 0

        },

        "success": {

            "logged": len(_success_log)

        },

        "three_strikes": get_strike_status().get("strike_rules", []),

        "generalization": get_generalization_status()

    }

# ============================================================


# 全局单例（懒加载）


# ============================================================


_engine: Optional[RuleEngine] = None


_arbiter: Optional[ConflictArbiter] = None


_reviewer: Optional[Reviewer] = None


_tracker: Optional[BehaviorTracker] = None


_wargame: Optional[WarGameEngine] = None


def _get_engine() -> RuleEngine:


    global _engine


    if _engine is None:


        _engine = RuleEngine()


        init_rules_if_empty(_engine)


    return _engine


def _get_arbiter() -> ConflictArbiter:


    global _arbiter


    if _arbiter is None:


        _arbiter = ConflictArbiter(_get_engine())


    return _arbiter


def _get_reviewer() -> Reviewer:


    global _reviewer


    if _reviewer is None:


        _reviewer = Reviewer(_get_engine())


    return _reviewer


def _get_tracker() -> BehaviorTracker:


    global _tracker


    if _tracker is None:


        _tracker = BehaviorTracker(_get_engine())


    return _tracker


def _get_wargame() -> WarGameEngine:


    global _wargame


    if _wargame is None:


        _wargame = WarGameEngine(_get_engine())


    return _wargame


# ============================================================


# 对外暴露的公共 API


# ============================================================


def get_rules_for_task(task_context: Dict[str, Any]) -> Dict[str, List]:


    """根据任务上下文检索匹配的规则"""


    engine = _get_engine()


    return engine.retrieve_for_task(task_context)


def arbitrate(interceptions: List[InterceptionRule],
              patterns: List[SuccessPattern],
              shalou_hits: Optional[List[Dict]] = None,
              closure_state: Optional[Dict] = None,
              pace_channel: Optional[Dict] = None,
              context: Optional[Dict] = None,
              constancy_state: Optional[Dict] = None,
              fast_path: bool = False) -> Dict[str, Any]:


    """冲突仲裁 — 使用 arbiter.to_display() 对齐 AGENTS.md 裁决格式"""


    import dataclasses


    arbiter_obj = _get_arbiter()


    result = arbiter_obj.resolve(interceptions, patterns, shalou_hits=shalou_hits,
                                closure_state=closure_state, pace_channel=pace_channel,
                                context=context, constancy_state=constancy_state,
                                fast_path=fast_path)


    display = arbiter_obj.to_display(result)


    response = {


        "decision": display["decision"],


        "display_line": display["display_line"],


        "reason": result.reason,


        "winning_rule": None,


        "winning_rule_id": display.get("winning_rule_id"),


        "conflict_set": [],
        "shalou_memory_note": getattr(result, "reason", "") if shalou_hits and "P6记忆" in getattr(result, "reason", "") else "",
        "decision_chain": list(getattr(result, "decision_chain", []) or display.get("decision_chain", []) or []),


    }


    if result.winning_rule:


        if hasattr(result.winning_rule, '__dataclass_fields__'):


            response["winning_rule"] = dataclasses.asdict(result.winning_rule)


        else:


            response["winning_rule"] = result.winning_rule


    if result.conflict_set:


        response["conflict_set"] = [


            dataclasses.asdict(r) if hasattr(r, '__dataclass_fields__') else r


            for r in result.conflict_set


        ]


    if result.requires_precedent:


        engine = _get_engine()


        precedent = Precedent(


            id="",


            conflict_rules=[r.id for r in result.conflict_set] if result.conflict_set else [],


            resolution="auto_degraded",


            degradation_reason=result.reason,


            winning_rule=response["winning_rule"].get("id", "") if response["winning_rule"] else "",


            winning_rule_type="interception" if response["winning_rule"] and "severity" in response["winning_rule"] else "success_pattern",


            decision_logic=result.reason


        )


        engine.add_precedent(precedent)


    return response


def full_review(task_context: Dict[str, Any],


                task_result: Dict[str, Any]) -> Dict[str, Any]:


    """执行完整的三明治复盘（自动归档到Memory V2）"""


    reviewer = _get_reviewer()


    result = reviewer.full_review(task_context, task_result)


    # Memory V2 归档：复盘后自动同步


    if _MEMPALACE_AVAILABLE:


        dgen_archive("review", "completed", {


            "task_type": task_context.get("task_type", ""),


            "clean": len(result.clean_signals),


            "filtered": len(result.filtered_signals),


            "fused": len(result.fused_outputs)


        })


    return {


        "clean_signals_count": len(result.clean_signals),


        "filtered_signals_count": len(result.filtered_signals),


        "fused_outputs_count": len(result.fused_outputs),


        "meta_insights_count": len(result.meta_insights),


        "anomalies_count": len(result.anomaly_observations),


        "fused_outputs": result.fused_outputs,


        "filtered_signals": result.filtered_signals


    }


def auto_sandwich(positive: List[str], negative: List[str], task_type: str = "general", method: str = "") -> Dict:


    """


    守三攻七：重要工作后自动复盘


    先负向纠错 → 再正向强化


    """


    from datetime import datetime


    ts = datetime.now().strftime("%Y-%m-%d %H:%M")


    tracker = _get_tracker()


    engine = _get_engine()


    report_lines = [f"# 迭进复盘 | {ts}\n"]


    # 负向纠错（守三）


    report_lines.append("## 守三·纠错\n")


    for i, n in enumerate(negative, 1):


        report_lines.append(f"{i}. {n}\n")


        # 为每个负向点创建或加固拦截规则


        error_key = f"auto_{task_type}_error_{i}"


        result = tracker.record_self_error(


            error_type=f"{task_type}_{i}",


            detail=n,


            task_context={"task_type": task_type}


        )


        if result.get("warning"):


            report_lines.append(f"   ⚠️ {result['warning']}\n")


        if result.get("alert"):


            report_lines.append(f"   🔴 {result['alert']}\n")


    # 正向强化（攻七）


    report_lines.append("\n## 攻七·强化\n")


    for i, p in enumerate(positive, 1):


        report_lines.append(f"{i}. {p}\n")


        # 为每个正向点尝试提炼成功模式


        pat_id = f"pat_auto_{task_type}_{i}"


        existing = engine.get_pattern_by_id(pat_id)


        if existing:
            # [L4-防再生] archived 为终态：跳过一切强化/补全/promote，防自动复活
            if getattr(existing, "lifecycle_status", "") == "archived":
                report_lines.append(f"   ⛔ 已归档模式，跳过强化（archived 终态）\n")
                continue


            # 已存在 → 置信度+0.3


            existing.confidence = min(5.0, existing.confidence + 0.3)


            existing.triggered_count += 1


            _upd = {


                "confidence": existing.confidence,


                "triggered_count": existing.triggered_count,


            }


            # v3.6.1 攻七·模式实质化：空壳模式（无方法内容）用本次成功做法补全


            if method and (not existing.decision_logic or existing.decision_logic.strip() == "" or existing.decision_logic.strip() == p):


                _upd["decision_logic"] = method[:200]


                _upd["micro_template"] = method[:80]


                if task_type.startswith("tool_"):


                    _upd["trigger_condition"] = "tool_name == " + repr(p)


            engine.update_pattern(pat_id, **_upd)


            # v3.6.3 攻七⑤验证门：staging 第2次成功 → active；active 达标 → auto_promoted


            _promoted = engine.promote_pattern(pat_id)


            if _promoted and (getattr(existing, "lifecycle_status", "") == "staging"):


                _upd2 = {"lifecycle_status": "active"}


                engine.update_pattern(pat_id, **_upd2)


                report_lines.append(f"   🟢 验证门通过：staging→active\n")


            report_lines.append(f"   ✅ 已有模式，置信度+0.3 → {existing.confidence}\n")


        else:


            # 新模式


            from rule_engine import SuccessPattern


            # v3.7 攻七质量门槛：仅实质方法文本入库（工具名/状态词不算决策逻辑）
            if not method or len(method.strip()) < 8:
                report_lines.append(f"   ⚠️ 跳过空壳模式（无实质决策逻辑）\n")
                continue
            _dl_hollow = method.strip().replace(" ", "").replace(chr(0x3000), "").lower()
            if len(_dl_hollow) < 6 or any(_h in _dl_hollow for _h in ("成功完成exit=0", "completedexit=0", "工具成功完成")):
                report_lines.append(f"   ⚠️ 跳过空壳模式（决策逻辑无学习价值）\n")
                continue
                report_lines.append(f"   ⚠️ 跳过空壳模式（决策逻辑无学习价值）\n")
                continue
            _dl = method[:200] if method else p


            # [P4-20260806] 自动提取质量门：噪音内容不建模式（乱码/测试样本/只读查询）
            try:
                from rule_engine import _noise_reason as _nr2
                _why2 = _nr2(_dl)
                if _why2:
                    report_lines.append(f"   \u26a0\ufe0f 跳过噪音模式（{_why2}）\n")
                    continue
            except Exception:
                pass


            _mt = method[:80] if method else p[:80]


            _tc = ("tool_name == " + repr(p)) if (task_type.startswith("tool_") and method) else ""


            new_pat = SuccessPattern(


                id=pat_id,


                pattern_name=f"auto_{task_type}_{i}",


                trigger_scenario=task_type,


                decision_logic=_dl,


                micro_template=_mt,


                trigger_condition=_tc,


                logic_score=4.0,


                outcome_score=3.5,


                confidence=3.8,


                source="auto_sandwich",


                # v3.6.3 攻七⑤验证门：新模式先进 staging，第2次成功触发转 active


                lifecycle_status="staging",


                created_at=datetime.now().isoformat(),


                triggered_count=1


            )


            engine.add_pattern(new_pat)


            report_lines.append(f"   ✅ 已创建新模式(staging待验证), conf=3.8\n")


    engine.save_all()


    # v3.6.3 攻七⑥生命周期维护：staging验证转正 / 无效模式淘汰


    try:


        engine.auto_promote_all()


        engine.demote_patterns()


    except Exception:


        pass


    # v3.6.3 攻七→举一反三互联：满足条件的模式泛化为 staging 拦截规则


    _gen_count = 0


    try:


        if any((getattr(p, "triggered_count", 0) or 0) >= 3 for p in engine.get_patterns(active_only=True)):


            _gen_count = len(generalize_from_patterns() or [])


    except Exception:


        pass


    if _gen_count:


        report_lines.append(f"\n   🔗 举一反三: 泛化出 {_gen_count} 条 staging 规则\n")


    report = "".join(report_lines)


    # 归档到Memory V2


    if _MEMPALACE_AVAILABLE:


        dgen_archive(f"[迭进] {task_type}", report, "auto_review")


    return {


        "task_type": task_type,


        "negative_count": len(negative),


        "positive_count": len(positive),


        "report": report


    }


def record_user_feedback(rule_id: str, feedback: str, user_action: str = None) -> Dict[str, Any]:


    """


    用户反馈三态模型


    feedback: 'agree' | 'veto' | 'silent'


    user_action: None | 'consistent' | 'inconsistent'


    """


    tracker = _get_tracker()


    result = tracker.record_user_feedback(rule_id, feedback, user_action)

    try:
        if _get_engine().get_pattern_by_id(rule_id):
            from evo.gongqi_telemetry import record_event
            event = {
                "agree": "explicit_adopt",
                "veto": "explicit_veto",
            }.get(feedback)
            if feedback == "silent" and user_action == "consistent":
                event = "verified_use"
            elif feedback == "silent" and user_action == "inconsistent":
                event = "regression"
            if event:
                record_event(event, [rule_id], source="record_user_feedback")
    except Exception:
        pass


    if _MEMPALACE_AVAILABLE and result.get("action") not in ("not_found",):


        dgen_archive(rule_id, f"user_feedback_{feedback}_{result.get('action', 'unknown')}", {})


    return result


def record_behavior(rule_id: str, action: str) -> Dict[str, Any]:


    """记录对规则的隐性行为（触发/无视/覆盖）自动归档到Memory V2"""


    tracker = _get_tracker()


    if action == "ignored":


        result = tracker.record_ignore(rule_id)


    elif action == "override":


        result = tracker.record_override(rule_id)


    elif action == "triggered":


        result = tracker.record_triggered(rule_id)


    else:


        return {"action": "unknown", "error": f"不支持的操作: {action}"}


    # Memory V2 归档


    if _MEMPALACE_AVAILABLE:


        dgen_archive(rule_id, action, {})


    return result


def run_war_game(portfolio: Dict, macro_data: Dict) -> List[Dict]:


    """运行沙盘推演"""


    wargame = _get_wargame()


    return wargame.run_scenarios(portfolio, macro_data)


def adjust_rule_confidence(rule_id: str, delta: float, reason: str = "", source: str = "post_review") -> bool:
    """复盘/反馈回流：调整规则或模式的置信度（双向反馈闭环）"""
    try:
        engine = _get_engine()
        rule = engine.get_interception_by_id(rule_id)
        if rule:
            new_conf = max(0.5, min(5.0, (rule.confidence or 5.0) + delta))
            engine.update_interception(rule.id, confidence=new_conf)
            try:
                from evidence_vault import get_vault
                get_vault().record(rule_id, "review_adjust", f"{source}: conf {rule.confidence:.2f}->{new_conf:.2f} | {reason[:80]}", source=source)
            except Exception:
                pass
            return True
        pattern = engine.get_pattern_by_id(rule_id)
        if pattern:
            new_conf = max(0.5, min(5.0, (pattern.confidence or 5.0) + delta))
            engine.update_pattern(pattern.id, confidence=new_conf)
            return True
    except Exception:
        pass
    return False


def audit_strike_summary(strikes: dict) -> dict:
    """一二不过三审核口径（v3.8.2 对齐）：fix_status=verified 视为已修复闭环。

    供 audit 标准审核使用，与 principle_health 的待干预口径一致：
    已修复验证的 strike 不列为"已达阈值"告警（防误报），
    未修复且 count>=3 仍须高亮待干预。
    返回:
        total: 记录总数
        verified: [{"error_type","count"}] 已修复闭环
        pending_high: [{"error_type","count"}] 未修复且 count>=3
        pending_warn: [{"error_type","count"}] 未修复且 count==2
        pending_ok: [{"error_type","count"}] 未修复且 count<2
    """
    summary = {"total": 0, "verified": [], "pending_high": [], "pending_warn": [], "pending_ok": []}
    for _et, _v in (strikes or {}).items():
        if not isinstance(_v, dict):
            continue
        summary["total"] += 1
        _cnt = int(_v.get("count", 0) or 0)
        _item = {"error_type": _et, "count": _cnt}
        if (_v.get("fix_status") or "") == "verified":
            summary["verified"].append(_item)
        elif _cnt >= 3:
            summary["pending_high"].append(_item)
        elif _cnt == 2:
            summary["pending_warn"].append(_item)
        else:
            summary["pending_ok"].append(_item)
    return summary


def principle_health() -> dict:
    """P2 八原则健康看板：每个原则一个健康报告（🟢正常 / 🟡关注 / 🔴干预）"""
    try:
        engine = _get_engine()
        tracker = _get_tracker()
    except Exception:
        return {"error": "engine_unavailable"}

    report = {}

    # 守三：规则命中率与无视率
    try:
        rules = engine.get_interceptions(active_only=True)
        total_trig = sum(getattr(r, "triggered_count", 0) or 0 for r in rules)
        total_ign = sum(getattr(r, "ignored_count", 0) or 0 for r in rules)
        ignore_rate = total_ign / total_trig if total_trig > 0 else 0.0
        report["守三"] = {
            "active_rules": len(rules),
            "total_triggers": total_trig,
            "ignore_rate": round(ignore_rate, 3),
            "health": "🟢" if ignore_rate < 0.3 else ("🟡" if ignore_rate < 0.5 else "🔴"),
        }
    except Exception as e:
        report["守三"] = {"error": str(e)[:80]}

    # 攻七：模式数量与晋升率
    try:
        pats = engine.get_patterns(active_only=True)
        promoted = len([p for p in pats if getattr(p, "auto_promoted", False)])
        report["攻七"] = {
            "patterns": len(pats),
            "promoted_rate": round(promoted / len(pats), 3) if pats else 0.0,
            "health": "🟢" if len(pats) >= 5 else "🟡",
        }
    except Exception as e:
        report["攻七"] = {"error": str(e)[:80]}

    # 一二不过三：升级率
    try:
        db = tracker._load_strikes_db()
        # v3.8.2: fix_status=verified 视为已修复闭环，不计入待干预升级率（防误报）
        pending = {k: v for k, v in db.items() if (v.get("fix_status") or "") != "verified"}
        types = len(pending)
        escalated = len([e for e in pending.values() if (e.get("count", 0) or 0) >= 3])
        report["一二不过三"] = {
            "strike_types": types,
            "strikes_total": len(db),
            "strikes_verified": len(db) - types,
            "escalation_rate": round(escalated / types, 3) if types else 0.0,
            "health": "🟢" if types == 0 or escalated / types < 0.2 else ("🟡" if escalated / types < 0.4 else "🔴"),
        }
    except Exception as e:
        report["一二不过三"] = {"error": str(e)[:80]}

    # 举一反三：staging 通过率
    try:
        all_r = engine.get_interceptions(active_only=False)
        staging = [r for r in all_r if getattr(r, "lifecycle_status", "") == "staging"]
        staging_ok = [r for r in staging if (getattr(r, "triggered_count", 0) or 0) >= 2]
        report["举一反三"] = {
            "staging_count": len(staging),
            "staging_pass_rate": round(len(staging_ok) / len(staging), 3) if staging else 0.0,
            "health": "🟢" if not staging or len(staging_ok) / len(staging) >= 0.3 else "🟡",
        }
    except Exception as e:
        report["举一反三"] = {"error": str(e)[:80]}

    # 去伪存真：证据链规模与归因
    try:
        from evidence_vault import get_vault
        vault = get_vault()
        stats = vault.get_stats()
        report["去伪存真"] = {
            "evidence_verdicts": stats.get("total_verdicts", 0),
            "attributions": len(vault._attribution_log) if hasattr(vault, "_attribution_log") else 0,
            "health": "🟢",
        }
    except Exception as e:
        report["去伪存真"] = {"error": str(e)[:80]}

    # 裁决律：待决冲突
    try:
        arb = _get_arbiter()
        pending = len(getattr(arb, "pending_conflicts", []))
        report["裁决律"] = {
            "pending_conflicts": pending,
            "health": "🟢" if pending < 3 else ("🟡" if pending < 6 else "🔴"),
        }
    except Exception as e:
        report["裁决律"] = {"error": str(e)[:80]}

    # 缓急律：分类次数与宕机
    try:
        pm = _get_pacemaker_inst()
        log = getattr(pm, "_classify_log", [])
        report["缓急律"] = {
            "total_classifications": len(log),
            "downtime_active": pm._check_downtime() if hasattr(pm, "_check_downtime") else False,
            "health": "🟢",
        }
    except Exception as e:
        report["缓急律"] = {"error": str(e)[:80]}

    # 止观门：开放事项
    try:
        cg = _get_closure_inst()
        open_items = len(cg.get_open_items())
        report["止观门"] = {
            "open_items": open_items,
            "closed_items": cg.get_closed_count(),
            "health": "🟢" if open_items < 10 else ("🟡" if open_items < 20 else "🔴"),
        }
    except Exception as e:
        report["止观门"] = {"error": str(e)[:80]}

    report["generated_at"] = datetime.datetime.now().isoformat()
    return report


def health_check(verbose: bool = True) -> Dict[str, Any]:


    """运行健康度检查"""


    engine = _get_engine()


    return run_health_check(engine)


def maintenance_staging_ttl(engine):
    """B1 防再生：staging 规则超过声明的轮次窗未验证 → 弃用并记边界。"""
    _cfg_path = os.path.join(os.path.dirname(__file__), '..', 'config', 'config.toml')
    _max_rounds = 0
    try:
        if os.path.isfile(_cfg_path):
            import tomllib
            with open(_cfg_path, 'r', encoding='utf-8-sig') as _f:
                _cfg = tomllib.loads(_f.read())
            _max_rounds = int((_cfg.get('maintenance', {}).get('rounds', {}) or {}).get('staging_max_rounds', 0) or 0)
    except Exception:
        _max_rounds = 0
    try:
        from evo.holder import round_now as _rnow_st
        _rnd_st = _rnow_st()
    except Exception:
        _rnd_st = 0
    _dep = 0
    for rule in engine.get_interceptions(active_only=False):
        if rule.lifecycle_status != 'staging':
            continue
        # 已有 TTL 边界记录则跳过（幂等）
        if any('staging_ttl' in str(b) for b in (getattr(rule, 'boundary_conditions', None) or [])):
            continue
        _cr_st = int(getattr(rule, 'created_round', 0) or 0)
        if _max_rounds <= 0 or _cr_st <= 0 or _rnd_st <= 0:
            continue
        if (_rnd_st - _cr_st) >= _max_rounds:
            _bc = list(getattr(rule, 'boundary_conditions', None) or [])
            _bc.append('staging_ttl: %d rounds unverified @ r%d' % (_rnd_st - _cr_st, _rnd_st))
            engine.update_interception(rule.id, lifecycle_status='deprecating', boundary_conditions=_bc)
            print('  [STAGING-TTL] deprecate staging %s (%d rounds >= %d)' % (rule.id, _rnd_st - _cr_st, _max_rounds))
            _dep += 1
    if _dep > 0:
        print('  [STAGING-TTL] %d 条 staging 因超期未验证被弃用（边界已记录）' % _dep)
    try:
        from abstract_chain import expire_stale_abstract as _expire_abstract
        _ac_expired = _expire_abstract(_rnd_st, dry_run=False)
        _dep += int(_ac_expired.get("count") or 0)
        if _ac_expired.get("count"):
            print(
                "  [ABSTRACT-TTL] %d 条 abstract staging 超期未验证 → abandoned"
                % _ac_expired["count"]
            )
    except Exception as _ac_ttl_exc:
        print(
            "  [ABSTRACT-TTL] skipped: %s"
            % type(_ac_ttl_exc).__name__
        )
    return _dep


def maintenance_failure_ttl(engine):
    """A2 守三·失败模式 TTL：超过声明的轮次窗未复现 → 阶梯降级。"""
    _cfg_path = os.path.join(os.path.dirname(__file__), '..', 'config', 'config.toml')
    _ttl_rounds = 0
    try:
        if os.path.isfile(_cfg_path):
            import tomllib
            with open(_cfg_path, 'r', encoding='utf-8-sig') as _f:
                _cfg = tomllib.loads(_f.read())
            _ttl_rounds = int((_cfg.get('maintenance', {}).get('rounds', {}) or {}).get('failure_ttl_rounds', 0) or 0)
    except Exception:
        _ttl_rounds = 0
    try:
        from evo.holder import round_now as _rnow_ft
        _rnd_ft = _rnow_ft()
    except Exception:
        _rnd_ft = 0
    _down = 0
    for rule in engine.get_interceptions(active_only=False):
        if rule.lifecycle_status not in ('blocking', 'critical', 'alerting'):
            continue
        _src = str(getattr(rule, 'source', '') or '')
        _tags = ' '.join(getattr(rule, 'tags', []) or [])
        if 'self_error' not in _src and 'self_error' not in _tags:
            continue
        if any('failure_ttl' in str(b) for b in (getattr(rule, 'boundary_conditions', None) or [])):
            continue
        _ref_round = int(getattr(rule, 'last_triggered_round', 0) or 0) or int(getattr(rule, 'created_round', 0) or 0)
        if _ttl_rounds <= 0 or _ref_round <= 0 or _rnd_ft <= 0:
            continue
        if (_rnd_ft - _ref_round) >= _ttl_rounds:
            _bc_ft = list(getattr(rule, 'boundary_conditions', None) or [])
            _bc_ft.append('failure_ttl: %d rounds no-recur @ r%d' % (_rnd_ft - _ref_round, _rnd_ft))
            _old_lc_ft = rule.lifecycle_status
            _target_ft = 'deprecating' if _old_lc_ft == 'alerting' else 'alerting'
            engine.update_interception(rule.id, lifecycle_status=_target_ft, boundary_conditions=_bc_ft)
            print('  [FAILURE-TTL] %s: %s->%s (%d rounds)' % (rule.id, _old_lc_ft, _target_ft, _rnd_ft - _ref_round))
            _down += 1
    if _down > 0:
        print(f"  [FAILURE-TTL] {_down} 条失败模式规则达到轮次 TTL 后降级")
    return _down


def maintenance_archived_purge(engine):
    """P3-10 archived 清理：只按轮次窗或条数窗删除零触发归档件。"""
    _cfg_path = os.path.join(os.path.dirname(__file__), '..', 'config', 'config.toml')
    _retention_count = 0
    _retention_rounds = 0
    try:
        if os.path.isfile(_cfg_path):
            import tomllib
            with open(_cfg_path, 'r', encoding='utf-8-sig') as _f:
                _cfg = tomllib.loads(_f.read())
            _mnt = _cfg.get('maintenance', {}) or {}
            _retention_count = int(_mnt.get('archived_retention_count', 0) or 0)
            _retention_rounds = int((_mnt.get('rounds', {}) or {}).get(
                'archived_retention_rounds', 0) or 0)
    except Exception:
        _retention_count = 0
        _retention_rounds = 0
    try:
        from evo.round_ttl import ttl_expired as _ttl_exp_ap
    except Exception:
        try:
            from round_ttl import ttl_expired as _ttl_exp_ap
        except Exception:
            _ttl_exp_ap = None
    try:
        from evo.holder import round_now as _rnow_ap
    except Exception:
        try:
            from holder import round_now as _rnow_ap
        except Exception:
            _rnow_ap = None
    try:
        _rnd_ap = int(_rnow_ap()) if _rnow_ap is not None else 0
    except Exception:
        _rnd_ap = 0
    _cmap_ap = {}
    try:
        with open(os.path.join(os.path.dirname(__file__), '..', '..', 'var', 'state',
                               'holder_state.json'), 'r', encoding='utf-8-sig') as _hs_ap:
            _cmap_ap = (json.load(_hs_ap) or {}).get('rule_created_rounds') or {}
        if not isinstance(_cmap_ap, dict):
            _cmap_ap = {}
    except Exception:
        _cmap_ap = {}
    _del = 0
    _cands = []
    for rule in engine.get_interceptions(active_only=False):
        if rule.lifecycle_status != 'archived':
            continue
        if (rule.triggered_count or 0) > 0 or (rule.ignored_count or 0) > 0 or (rule.block_count or 0) > 0:
            continue  # 有历史触发的保留
        _rid_c = str(getattr(rule, 'id', '') or '')
        _ref_round_c = int(getattr(rule, 'created_round', 0) or 0) or int(
            _cmap_ap.get(_rid_c, 0) or 0
        )
        _cands.append((rule, _ref_round_c))
    _over = set()
    if _retention_count > 0 and len(_cands) > _retention_count:
        _ordered = sorted(_cands, key=lambda x: (x[1], str(x[0].id)), reverse=True)
        for _ru, _bb in _ordered[_retention_count:]:
            _over.add(str(_ru.id))
    for rule, _ref_round_c in _cands:
        _rid = str(getattr(rule, 'id', '') or '')
        _hit = _ttl_exp_ap(_rnd_ap, _ref_round_c, _retention_rounds) if _ttl_exp_ap else None
        _why = ''
        if _hit is True:
            _why = '未触发 %d 轮 (>= %d)' % (_rnd_ap - _ref_round_c, _retention_rounds)
        elif _hit is False:
            continue
        elif _retention_count > 0:
            if _rid in _over:
                _why = '超出条数窗 %d 条' % _retention_count
            else:
                continue
        else:
            continue
        print(f"  [ARCHIVE-PURGE] 物理删除零触发 archived: {rule.id} ({_why})")
        engine.delete_interception(rule.id)
        _del += 1
    if _del > 0:
        print(f"  [ARCHIVE-PURGE] {_del} 条零触发 archived 规则已物理清理（Shalou 语义记忆保留）")
    return _del


def maintenance_staging_queue(engine):
    """P3-10 staging 校验队列：汇总待验证 staging 规则 + 写 var/state/staging_queue.json 供复审"""
    from datetime import datetime as _dt
    from collections import Counter as _Counter
    _now = _dt.now()
    queue = []
    for rule in engine.get_interceptions(active_only=False):
        if rule.lifecycle_status != 'staging':
            continue
        total = (rule.triggered_count or 0) + (rule.ignored_count or 0) + (rule.block_count or 0)
        age = None
        if rule.created_at:
            try:
                _base = _dt.fromisoformat(rule.created_at)
                if _base.tzinfo is not None:
                    _base = _base.replace(tzinfo=None)
                age = (_now - _base).days
            except Exception:
                pass
        status = 'hold'
        if total >= 3:
            rate = ((rule.triggered_count or 0) + (rule.block_count or 0)) / total
            status = 'promote' if rate >= 0.667 else 'archive'
        queue.append({
            "id": rule.id, "created_at": rule.created_at, "age_days": age,
            "triggered_count": rule.triggered_count or 0,
            "ignored_count": rule.ignored_count or 0,
            "block_count": rule.block_count or 0,
            "eval_total": total, "status": status,
            "confidence": rule.confidence, "source": rule.source,
        })
    queue.sort(key=lambda x: (-(x['age_days'] or 0), x['id']))
    _qpath = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'var', 'state', 'staging_queue.json')
    try:
        os.makedirs(os.path.dirname(_qpath), exist_ok=True)
        with open(_qpath, 'w', encoding='utf-8') as _f:
            import json as _json
            _json.dump(queue, _f, ensure_ascii=False, indent=1)
    except Exception as _e:
        print(f"  [STAGING-QUEUE] 写队列文件失败: {_e}")
    _cnt = _Counter(q['status'] for q in queue)
    _n = len(queue)
    if _n > 0:
        print(f"  [STAGING-QUEUE] 待校验 {_n} 条: hold={_cnt.get('hold',0)} promote={_cnt.get('promote',0)} archive={_cnt.get('archive',0)}")
    return _n


# [ACC-OPS-125 2026-10-14] 守三深度复盘的**轮次窗**：
#   刻度取自 `engine/due_tasks.py::rounds_for('deep_review')`（全仓「轮次刻度的唯一读取口」，
#   与 §二「10轮」同源）—— 不在本文件另写一套刻度（ACC-OPS-122「两条尺子」同族教训）。
#   `due_tasks` 不可 import（引擎被单独装载时）⇒ 退化为常量 10（与 DUE_ROUNDS 同值，语义不变）。
_DEEP_REVIEW_ROUNDS_DEFAULT = 10


def _deep_review_window_rounds():
    """[ACC-OPS-125] 守三深度复盘的轮次窗（读 `due_tasks.rounds_for`；不可读 ⇒ 10）。"""
    try:
        import sys as _sys
        _eng = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if _eng not in _sys.path:
            _sys.path.append(_eng)
        from due_tasks import rounds_for as _rf
        _w = int(_rf('deep_review') or _DEEP_REVIEW_ROUNDS_DEFAULT)
        return _w if _w > 0 else _DEEP_REVIEW_ROUNDS_DEFAULT
    except Exception:
        return _DEEP_REVIEW_ROUNDS_DEFAULT


def run_maintenance():


    from datetime import datetime  # 维护函数统一导入
    """执行定期维护（降权/归档/软淘汰）"""


    engine = _get_engine()


    tracker = _get_tracker()


    print("[TOOL] 开始执行定期维护...")

    # 止观门封存维护属于本 JOB，而不是 pacemaker.classify() 的隐藏副作用。
    # 该 JOB 只由 due_tasks 的 40 轮刻度触发；helper 内部也只读轮次戳。
    try:
        _closure_maint = _get_pacemaker_inst().run_closure_maintenance()
        if not _closure_maint.get("ok"):
            print(f"  [CLOSURE] 轮次维护跳过: {_closure_maint}")
    except Exception as _ce:
        print(f"  [CLOSURE] 轮次维护异常: {_ce}")


    ignored_rules = tracker.get_ignored_rules(threshold=0.8)


    for item in ignored_rules:


        rule_id = item["id"]


        tracker.record_ignore(rule_id)


        print(f"  [DOWN] 软淘汰: {rule_id} (无视率 {item['ignore_rate']:.1%})")


    for pattern in engine.get_patterns(active_only=False):


        if pattern.lifecycle_status == "cached" and pattern.valid_until:


            from datetime import datetime


            if datetime.now().isoformat() > pattern.valid_until:


                engine.update_pattern(pattern.id, lifecycle_status="archived")


                print(f"  [ARCHIVE] 归档过期缓存: {pattern.id}")

    # 4.3 生命周期管理: cached 规则超期自动归档
    try:
        _cfg_path = os.path.join(os.path.dirname(__file__), '..', 'config', 'config.toml')
        _cached_max_rounds = 0
        _cfg = {}
        if os.path.isfile(_cfg_path):
            import tomllib
            with open(_cfg_path, 'r', encoding='utf-8-sig') as _f:
                _cfg = tomllib.loads(_f.read())
            # [ACC-OPS-122 2026-10-14] 补上**被漏读**的轮次键：config 早已声明 `cached_max_rounds`
            #   （W1-G 2026-10-04 全去时间化），但本处**从未读过它** ⇒ 死键 +「声明轮次化、实现日历」
            #   （与 ACC-OPS-111 同族：同一语义两把尺子）。
            try:
                _cached_max_rounds = int((_cfg.get('maintenance', {}).get('rounds', {}) or {}).get(
                    'cached_max_rounds', 0) or 0)
            except Exception:
                _cached_max_rounds = 0
    except Exception:
        _cached_max_rounds = 0
    try:
        from evo.round_ttl import ttl_expired as _ttl_exp
    except Exception:
        from round_ttl import ttl_expired as _ttl_exp
    try:
        from evo.holder import round_now as _rnow_ca
    except Exception:
        try:
            from holder import round_now as _rnow_ca
        except Exception:
            _rnow_ca = None
    try:
        _rnd_ca = int(_rnow_ca()) if _rnow_ca is not None else 0
    except Exception:
        _rnd_ca = 0
    _cmap_ca = {}
    try:
        with open(os.path.join(os.path.dirname(__file__), '..', '..', 'var', 'state',
                               'holder_state.json'), 'r', encoding='utf-8-sig') as _hs_ca:
            _cmap_ca = (json.load(_hs_ca) or {}).get('rule_created_rounds') or {}
        if not isinstance(_cmap_ca, dict):
            _cmap_ca = {}
    except Exception:
        _cmap_ca = {}
    for rule in engine.get_interceptions(active_only=False):
        if rule.lifecycle_status != 'cached':
            continue
        # [ACC-OPS-122 2026-10-14] **轮次优先**：基准轮次 = `rule.created_round` →
        #   `var/state/holder_state.json::rule_created_rounds`（holder 物化的首见轮次）。
        #   轮次不可判时保守跳过，不读取自然时间。
        _ca_ref = int(getattr(rule, 'created_round', 0) or 0) or int(
            _cmap_ca.get(str(getattr(rule, 'id', '') or ''), 0) or 0)
        _ca_hit = _ttl_exp(_rnd_ca, _ca_ref, _cached_max_rounds)
        if _ca_hit is True:
            engine.update_interception(rule.id, lifecycle_status='archived')
            print(f"  [ARCHIVE] cached 规则未触发 {_rnd_ca - _ca_ref}轮 (>= {_cached_max_rounds}): {rule.id}")
            continue
        if _ca_hit is False:
            continue

    # 攻七空闲生命周期不在每轮 maintenance 中消费。
    # self_mirror.round 会随钩子事件高速推进，直接套用
    # pattern.active_layer_rounds 会在单会话内把经验库误判为长期未使用。
    # 该窗口仅允许后续由专用维护任务按用户轮次口径执行。

    for rule in engine.get_interceptions(active_only=True):


        if rule.confidence < 2.0:


            engine.update_interception(rule.id, lifecycle_status="deprecating")


            print(f"  [DOWN] 降权: {rule.id} (置信度 {rule.confidence:.2f})")


    # P1 #1: 规则半衰期(简化版)
    # [ACC-OPS-127 2026-10-14] 规则半衰期与 deprecating 保留窗只使用轮次口径。
    try:
        _hl_rounds = 0
        _dep_rounds = 0
        try:
            _rr_hf = (_cfg.get('maintenance', {}) or {}).get('rounds', {}) or {}
            _hl_rounds = int(_rr_hf.get('rule_half_life_rounds', 0) or 0)
            _dep_rounds = int(_rr_hf.get('deprecating_retention_rounds', 0) or 0)
        except Exception:
            _hl_rounds = 0
            _dep_rounds = 0
        _dep_count = 0
        _arc_count = 0
        for rule in engine.get_interceptions(active_only=True):
            if (rule.triggered_count or 0) > 1:
                continue
            if not rule.last_triggered and not rule.created_at:
                continue
            _rid_hf = str(getattr(rule, 'id', '') or '')
            _ref_round_hf = int(getattr(rule, 'last_triggered_round', 0) or 0) or int(
                getattr(rule, 'created_round', 0) or 0) or int(_cmap_ca.get(_rid_hf, 0) or 0)
            _hl_hit = _ttl_exp(_rnd_ca, _ref_round_hf, _hl_rounds)
            if _hl_hit is True:
                _why_hf = f"未触发 {_rnd_ca - _ref_round_hf}轮 (>= {_hl_rounds})"
            else:
                continue
            engine.update_interception(rule.id, lifecycle_status="deprecating")
            print(f"  [DECAY] 降权: {rule.id} ({_why_hf})")
            _dep_count += 1
        # deprecating 超期 → 归档（仅轮次）
        for rule in engine.get_interceptions(active_only=False):
            if rule.lifecycle_status != "deprecating" or not rule.created_at:
                continue
            _rid_dp = str(getattr(rule, 'id', '') or '')
            _ref_round_dp = int(getattr(rule, 'created_round', 0) or 0) or int(
                _cmap_ca.get(_rid_dp, 0) or 0)
            _da_hit = _ttl_exp(_rnd_ca, _ref_round_dp, _dep_rounds)
            if _da_hit is True:
                _why_dp = f"创建 {_rnd_ca - _ref_round_dp}轮 (>= {_dep_rounds})"
            else:
                continue
            engine.update_interception(rule.id, lifecycle_status="archived")
            print(f"  [ARCHIVE] deprecating→归档: {rule.id} ({_why_dp})")
            _arc_count += 1
        if _dep_count > 0 or _arc_count > 0:
            print(f"  [DECAY] {_dep_count} 降权, {_arc_count} 归档")
    except Exception as e:
        print(f"  [DECAY] 规则半衰期跳过: {e}")

    # 举一反三: 从成功模式泛化
    from_patterns = generalize_from_patterns()
    if from_patterns:
        print(f"  [DGEN] 举一反三: 从成功模式创建 {len(from_patterns)} 条规则")
        # P1: 元经验同步写入通用 codex；abstract 仅由 W03 写入
        for _rp in from_patterns[:3]:
            try:
                _insight = _rp.get("action", _rp.get("trigger_condition", ""))[:100]
                if _insight:
                    from datetime import datetime as _dt2
                    _meta = type("MetaExperience", (), {"id": "", "insight": _insight, "created_at": _dt2.now().isoformat()})()
                    engine.add_meta(_meta)
                    if hasattr(engine, "_shalou") and engine._shalou:
                        _muid = f"meta_auto_{_dt2.now().strftime('%Y%m%d_%H%M%S')}"
                        engine._shalou.add_unit(
                            text=_insight,
                            source="diegin_meta",
                            uid=_muid,
                            space=engine._shalou.SPACE_CODEX,
                            metadata={
                                "schema": "diegin.meta_experience.v1",
                                "semantic_kind": "meta_experience",
                                "writer": "diegin_meta_auto",
                            },
                        )
                print(f"    [META] codex: {_insight[:50]}")
            except Exception:
                pass

    # 举一反三: 跨域泛化
    cross = generalize_cross_domain()
    if cross:
        print(f"  [DGEN] 跨域泛化: 创建 {len(cross)} 条新规则")

    # 举一反三活化：评估 cached gen_rule，去重后激活
    activated = 0
    cleaned = 0
    for rule in engine.get_interceptions(active_only=False):
        if rule.lifecycle_status == "cached" and rule.source == "auto_generalized":
            # 去重检查：是否已有 active 规则用相同 action
            existing_same_action = [
                r for r in engine.get_interceptions(active_only=True)
                if r.action == rule.action and r.id != rule.id
            ]
            if existing_same_action:
                engine.delete_interception(rule.id)
                cleaned += 1
                print(f"  [CLEAN] 删除重复 cached: {rule.id}")
            else:
                engine.update_interception(rule.id, lifecycle_status="active")
                activated += 1
                print(f"  [ACTIVATE] cached→active: {rule.id}")
    if activated > 0 or cleaned > 0:
        print(f"  [DGEN] 举一反三: +{activated} active / 删{cleaned} 重复")
    # 举一反三->去伪存真验证门: staging 规则需验证通过>=2/3才晋升
    staging_rules = [r for r in engine.get_interceptions(active_only=False) if r.lifecycle_status == "staging"]
    promoted = 0
    archived = 0
    try:
        from rule_engine import _state_round as _ac_state_round2
        from abstract_chain import (
            existing_abstract_for_rule as _existing_abstract_for_rule,
            verify_abstract as _verify_abstract_chain,
        )
        _ac_verify_round = int(_ac_state_round2() or 0)
    except Exception:
        _existing_abstract_for_rule = None
        _verify_abstract_chain = None
        _ac_verify_round = 0
    for rule in staging_rules:
        total = rule.triggered_count + rule.ignored_count + rule.block_count
        if total >= 3:
            success = rule.triggered_count + rule.block_count
            rate = success / total
            if rate >= 0.667:
                engine.update_interception(rule.id, lifecycle_status="active")
                promoted += 1
                if _existing_abstract_for_rule is not None:
                    try:
                        _acid = _existing_abstract_for_rule(
                            base_rule_id=rule.id,
                            generalized_condition=rule.trigger_condition,
                            generalized_action=rule.action,
                            created_round=int(
                                getattr(rule, "created_round", 0)
                                or _ac_verify_round
                            ),
                        )
                        if _acid:
                            _verify_abstract_chain(
                                abstract_uid=_acid,
                                verdict="true",
                                created_round=_ac_verify_round,
                                evidence=[{
                                    "triggered_count": rule.triggered_count,
                                    "ignored_count": rule.ignored_count,
                                    "block_count": rule.block_count,
                                    "success_rate": round(rate, 4),
                                }],
                                support_score=rate,
                                evaluator="rule_staging_verification",
                            )
                    except Exception as _ac_ve:
                        print("  [W10] abstract verification error: %s" % type(_ac_ve).__name__)
                print(f"  [PROMOTE] staging->active: {rule.id} (rate={rate:.0%})")
            else:
                engine.update_interception(rule.id, lifecycle_status="archived")
                archived += 1
                if _existing_abstract_for_rule is not None:
                    try:
                        _acid = _existing_abstract_for_rule(
                            base_rule_id=rule.id,
                            generalized_condition=rule.trigger_condition,
                            generalized_action=rule.action,
                            created_round=int(
                                getattr(rule, "created_round", 0)
                                or _ac_verify_round
                            ),
                        )
                        if _acid:
                            _verify_abstract_chain(
                                abstract_uid=_acid,
                                verdict="false",
                                created_round=_ac_verify_round,
                                evidence=[{
                                    "triggered_count": rule.triggered_count,
                                    "ignored_count": rule.ignored_count,
                                    "block_count": rule.block_count,
                                    "success_rate": round(rate, 4),
                                }],
                                support_score=rate,
                                evaluator="rule_staging_verification",
                            )
                    except Exception as _ac_ve:
                        print("  [W10] abstract verification error: %s" % type(_ac_ve).__name__)
                print(f"  [ARCHIVE] staging->archived: {rule.id} (low rate={rate:.0%})")
        else:
            print(f"  [HOLD] staging: {rule.id} (only {total} eval(s), need >=3)")
    if promoted > 0:
        print(f"  [DGEN] 验证门: {promoted} 条晋升active (成功率>=2/3)")
    if archived > 0:
        print(f"  [DGEN] 验证门: {archived} 条已归档 (成功率<2/3)")
    # B1 防再生: staging TTL 淘汰（14天未验证 → 弃用 + 记边界）
    try:
        maintenance_staging_ttl(engine)
    except Exception as _e:
        print(f"  [STAGING-TTL] 跳过: {_e}")
    # P3-10: 失败模式 TTL（30天未复现降级）
    try:
        maintenance_failure_ttl(engine)
    except Exception as _e:
        print(f"  [FAILURE-TTL] 跳过: {_e}")
    # P3-10: archived 超期零触发清理策略
    try:
        maintenance_archived_purge(engine)
    except Exception as _e:
        print(f"  [ARCHIVE-PURGE] 跳过: {_e}")
    # P3-10: staging 校验队列（复审报告）
    try:
        maintenance_staging_queue(engine)
    except Exception as _e:
        print(f"  [STAGING-QUEUE] 跳过: {_e}")
    # 守三循环闭环: 检查shousan规则触发效果
    tracker.cycle_shousan_rules()
    tracker.cycle_gongqi_patterns()

    # === Phase 4.4: 去伪存真季度证伪 ===
    try:
        _cfg_path = os.path.join(os.path.dirname(__file__), '..', 'config', 'config.toml')
        _qf_enabled = True
        if os.path.isfile(_cfg_path):
            import tomllib
            with open(_cfg_path, 'r', encoding='utf-8-sig') as _f:
                _cfg = tomllib.loads(_f.read())
            _qf_enabled = _cfg.get('evidence_vault', {}).get('quarterly_falsification_enabled', True)
        if _qf_enabled:
            # [ACC-OPS-122 2026-10-14] **去时钟**：季度证伪的**触发判据**由「墙钟季度 `YYYY-Qn`」改为**轮次差**。
            #   病根（实测）：原判据读 `tracker._last_quarterly_falsification`（**进程内属性、从未持久化**）
            #   ⇒ 每开一个新进程读数都是 `None` ⇒ 「名义季度、实际**每轮**」都在跑，且每跑一次就对重复
            #   失效规则再降权一次（`conf = max(0.5, conf*0.7)`）。墙钟季度字符串**保留**，但只作**登记**字段。
            try:
                from evo.round_ttl import quarterly_due as _qf_due
            except Exception:
                from round_ttl import quarterly_due as _qf_due
            if '_cfg' not in dir():
                _cfg = {}
            try:
                _qf_win = int((_cfg.get('maintenance', {}).get('rounds', {}) or {}).get(
                    'quarterly_falsification_rounds', 500) or 500)
            except Exception:
                _qf_win = 500
            _qf_state_p = os.path.join(os.path.dirname(__file__), '..', '..', 'var', 'state',
                                       'quarterly_falsification.json')
            try:
                with open(_qf_state_p, 'r', encoding='utf-8') as _qff:
                    _qf_state = json.load(_qff) or {}
            except Exception:
                _qf_state = {}
            if not isinstance(_qf_state, dict):
                _qf_state = {}
            _rnd_qf = 0
            try:
                from evo.holder import round_now as _rnow_qf
            except Exception:
                try:
                    from holder import round_now as _rnow_qf
                except Exception:
                    _rnow_qf = None
            try:
                _rnd_qf = int(_rnow_qf()) if _rnow_qf is not None else 0
            except Exception:
                _rnd_qf = 0
            _now_q = f"{datetime.now().year}-Q{(datetime.now().month - 1) // 3 + 1}"
            if _qf_due(_rnd_qf, int(_qf_state.get('last_round', 0) or 0), _qf_win):
                _qf_state['last_round'] = _rnd_qf
                _qf_state['last_quarter'] = _now_q
                _qf_state['last_at'] = datetime.now().isoformat()
                _qf_state['window_rounds'] = _qf_win
                try:
                    os.makedirs(os.path.dirname(_qf_state_p), exist_ok=True)
                    with open(_qf_state_p, 'w', encoding='utf-8') as _qff:
                        json.dump(_qf_state, _qff, ensure_ascii=False, indent=2)
                except Exception:
                    pass
                # Run the audit before reading its result.  The round-based
                # trigger was added without retaining this producer call,
                # which made maintenance report NameError and silently skip
                # the quarter's falsification work.
                _qr = _get_vault_inst().run_quarterly_falsification()
                if _qr.get('needs_revision'):
                    print(f"  [QF] 建议: {len(_qr.get('repeated_failures', []))} 个失效模式需修订")
                    # v3.5：实际复审 —— 重复失效规则降权 + 标记 deprecating
                    for _rr in _qr.get('repeated_rules', [])[:5]:
                        _rr_id = _rr.get('rule_id', '')
                        _rr_rule = engine.get_interception_by_id(_rr_id)
                        if _rr_rule:
                            _nc = max(0.5, (_rr_rule.confidence or 5.0) * 0.7)
                            engine.update_interception(_rr_id, confidence=_nc, lifecycle_status='deprecating')
                            print(f"    [APPLY] 证伪复审: {_rr_id} → deprecating, conf={_nc:.2f}")
                print(f"  [QF] 季度证伪({_now_q}) 完成")
    except Exception as e:
        print(f"  [QF] 季度证伪跳过: {e}")

    # === P0 #6: 归因正确率回溯（v3.5：实际应用，不只是打印） ===
    try:
        from evidence_vault import get_vault
        _vault = get_vault()
        _ar = _vault.verify_attribution(max_check=20)
        if _ar.get('misattributed', 0) > 0:
            print(f"  [ATTRIB] 发现 {_ar['misattributed']} 条可能误判的归因")
            for _sug in _ar.get('suggestions', [])[:3]:
                print(f"    [SUG] {_sug}")
                # 实际应用：误判归因涉及的规则降权
                _rid = _sug.split("归因重审:")[1].strip().split()[0] if "归因重审:" in _sug else ""
                if _rid:
                    _r = engine.get_interception_by_id(_rid)
                    if _r:
                        _nc = max(0.5, (_r.confidence or 5.0) * 0.8)
                        engine.update_interception(_rid, confidence=_nc)
                        print(f"    [APPLY] {_rid} 置信度 {_r.confidence:.2f} -> {_nc:.2f}（归因误判降权）")
        if _ar.get('verified', 0) > 0:
            print(f"  [ATTRIB] {_ar['verified']} 条归因已确认正确")
    except Exception as _e:
        print(f"  [ATTRIB] 归因回溯跳过: {_e}")

    # === Phase 4.1: 守三深度复盘（轮次口径）===
    # [ACC-OPS-125 2026-10-14] **去时钟**：原判据读 `tracker._last_deep_review`（**进程内属性**）——
    #   钩子每次调用都是**新进程** ⇒ 读数恒为 `None` ⇒ 置为当下后**永不进入复盘体**
    #   ⇒ 「名义每 24h、实际从不」（与 A122 的 `tracker._last_quarterly_falsification` 同族，
    #   只是坏法相反：那边是『实际每轮』，这边是『实际从不』）。
    #   改法：轮次优先（窗 = `_deep_review_window_rounds()`），**不可判 ⇒ 退化**到日历 24h
    #   （轮次与时间戳双缺 = 首见 ⇒ 跑一次并落基线，防迁移后永久静默）；状态落盘
    #   `var/state/maintenance_marks.json`。
    try:
        import datetime as _dt
        _now = _dt.datetime.now()
        try:
            from evo.round_ttl import ttl_expired as _ttl_exp_dr
        except Exception:
            from round_ttl import ttl_expired as _ttl_exp_dr
        try:
            from evo.holder import round_now as _rnow_dr
        except Exception:
            try:
                from holder import round_now as _rnow_dr
            except Exception:
                _rnow_dr = None
        try:
            _rnd_dr = int(_rnow_dr()) if _rnow_dr is not None else 0
        except Exception:
            _rnd_dr = 0
        _dr_win = _deep_review_window_rounds()
        _mk_p = os.path.join(os.path.dirname(__file__), '..', '..', 'var', 'state', 'maintenance_marks.json')
        try:
            with open(_mk_p, 'r', encoding='utf-8') as _mkf:
                _mk = json.load(_mkf) or {}
            if not isinstance(_mk, dict):
                _mk = {}
        except Exception:
            _mk = {}
        _due_dr = _ttl_exp_dr(_rnd_dr, int(_mk.get('deep_review_round', 0) or 0), _dr_win)
        if _due_dr is None:
            _last_at_dr = str(_mk.get('deep_review_at', '') or '')
            try:
                _due_dr = (not _last_at_dr) or (
                    (_now - _dt.datetime.fromisoformat(_last_at_dr)).total_seconds() >= 86400)
            except Exception:
                _due_dr = True
        if _due_dr:
            _all = engine.get_interceptions(active_only=False)
            _alerting = [r for r in _all if getattr(r, "lifecycle_status", "") == "alerting"]
            _blocking = [r for r in _all if getattr(r, "lifecycle_status", "") == "blocking"]
            _low_conf = [r for r in engine.get_interceptions(active_only=True)
                         if (getattr(r, "confidence", 5.0) or 5.0) < 2.5]
            if _alerting:
                print(f"  [DEEP_REVIEW] 深度复盘: {len(_alerting)} 条告警规则")
            if _blocking:
                print(f"  [DEEP_REVIEW] 深度复盘: {len(_blocking)} 条阻断规则")
            if _low_conf:
                for r in _low_conf:
                    print(f"  [DEEP_REVIEW] 低置信度: {r.id} (conf={r.confidence:.1f})")
            _mk['deep_review_round'] = _rnd_dr
            _mk['deep_review_at'] = _now.isoformat()
            _mk['deep_review_window_rounds'] = _dr_win
            try:
                os.makedirs(os.path.dirname(_mk_p), exist_ok=True)
                with open(_mk_p, 'w', encoding='utf-8') as _mkf:
                    json.dump(_mk, _mkf, ensure_ascii=False, indent=2)
            except Exception:
                pass
    except Exception:
        pass
    engine.save_all()

    # v3.4.1: ①改毕验自动验证（24h 未再犯 → 修复成功 → 攻七固化）
    try:
        _tk = _get_tracker()
        _auto = _tk._auto_verify_pending_fixes(max_age_hours=24)
        for _a in _auto:
            print(f"  [FIX-VERIFY] 自动改毕验通过: {_a['error_type']} (age={_a['age_hours']}h) → 攻七经验已固化")
    except Exception as _e:
        print(f"  [FIX-VERIFY] 跳过: {_e}")

    # === P2: 八原则健康看板（写 Shalou + 三态响应） ===
    try:
        _ph = principle_health()
        _red = [k for k, v in _ph.items() if isinstance(v, dict) and v.get("health") == "🔴"]
        _yellow = [k for k, v in _ph.items() if isinstance(v, dict) and v.get("health") == "🟡"]
        if _red:
            print(f"  [HEALTH] 🔴 需要干预: {_red}")
        if _yellow:
            print(f"  [HEALTH] 🟡 建议关注: {_yellow}")
        if not _red and not _yellow:
            print(f"  [HEALTH] 八原则健康看板: 全部 🟢")
        # 写入 Shalou codex 空间（下一轮 pre_check 可检索到）
        try:
            from shalou.diegin_integration import memory_archive
            memory_archive("principle_health", json.dumps({k: v for k, v in _ph.items() if k != "generated_at"}, ensure_ascii=False)[:800])
        except Exception:
            pass
    except Exception as _e:
        print(f"  [HEALTH] 健康看板跳过: {_e}")

    # 恒常门：[P1-6 全去时间化] 保留期分层清理 —— 认知层条数窗（200 条）超窗者**先冷存再淘汰**
    # （运维层回写 status=expired），每次最多 50 条；不再用「30 天」时间窗。
    try:
        _cg = _get_constancy_inst()
        _removed = _cg.cleanup_expired()
        if _removed:
            print(f"  [CLEAN] 恒常门超时任务快照清理: {_removed} 条")
        # [2026-09-13 修复] 定稿第七章「快照全集保留 30 个、更早转冷存储」。
        # 原实现 archive_old_snapshots() **全仓无调用方**，从未自动执行 ⇒ 压缩机制形同虚设。
        _arch = _cg.archive_old_snapshots()
        if _arch:
            print(f"  [CLEAN] 快照全集超额转冷存储: {_arch} 条")
    except Exception as _ce:
        print(f"  [CLEAN] 恒常门清理跳过: {_ce}")

    # 去伪存真：暂存区 50轮/7天（先到者）超时自动淘汰（定稿第五章）
    try:
        _vault = get_vault()
        _expired = _vault.staging_ttl_check()
        if _expired:
            print(f"  [CLEAN] 去伪存真暂存区超时淘汰: {_expired} 条")
    except Exception as _ve:
        print(f"  [CLEAN] 暂存区淘汰跳过: {_ve}")

    # 第十章持行章·规则沉积消费（P0 闭环，2026-09-05）：激活率<20% → 推进候选/审计列表，
    # 不自动删除（与去伪存真边界：去留判定归人工/举一反三批处理窗口，见运维手册）
    try:
        try:
            from evo.holder import deposition_signal, hyperparam_review_needed
        except Exception:
            from holder import deposition_signal, hyperparam_review_needed
        _dep = deposition_signal()
        if _dep.get("warning"):
            _cands = _dep.get("candidates") or []
            _dep_out = {
                "ts": datetime.now().isoformat(),
                "activation_rate": _dep.get("activation_rate"),
                "active_total": _dep.get("active_total"),
                "activated": _dep.get("activated"),
                "candidates": _cands[:15],
                "policy": "推进候选：交举一反三批处理窗口/人工审阅；不自动删除（去伪存真门禁）",
            }
            _dep_path = os.path.join(os.path.dirname(__file__), "..", "..", "var", "state", "deposition_advance_list.json")
            os.makedirs(os.path.dirname(_dep_path), exist_ok=True)
            with open(_dep_path, "w", encoding="utf-8") as _df:
                json.dump(_dep_out, _df, ensure_ascii=False, indent=2)
            print(f"  [DEPOSITION] 规则沉积激活率 {_dep.get('activation_rate')}，候选 {len(_cands)} 条 → deposition_advance_list.json（推进候选，不自动删除）")
        elif _dep.get("activation_rate") is not None:
            print(f"  [DEPOSITION] 守三规则激活率 {_dep.get('activation_rate')} 健康（≥20%）")
        # 超参数审视：连续 3 次沉积警告 → 仅生成报告（不自动调整阈值）
        _hr = hyperparam_review_needed()
        if _hr.get("needed"):
            _hr_path = os.path.join(os.path.dirname(__file__), "..", "..", "var", "reports", "hyperparam_review_%s.md" % datetime.now().strftime("%Y%m%d"))
            os.makedirs(os.path.dirname(_hr_path), exist_ok=True)
            with open(_hr_path, "w", encoding="utf-8") as _hf:
                _hf.write("# 超参数审视报告（第十章持行章·仅报告不自动调参）\n\n")
                _hf.write("- 时间: %s\n" % datetime.now().isoformat())
                _hf.write("- 连续沉积警告次数: %s\n" % _hr.get("streak"))
                _hf.write("- 说明: 连续3次规则沉积/阻断频繁评估触发。权重/阈值如需调整，走人工确认门禁后生效。\n")
            print(f"  [DEPOSITION] 连续{_hr.get('streak')}次沉积警告 → 超参数审视报告已生成（不自动调参）")
    except Exception as _dep_e:
        print(f"  [DEPOSITION] 跳过: {_dep_e}")

    print("[OK] 定期维护完成")

    # 一击即中: strikes 过期清理（14 天无活动则归档）—— 自 evidence_record 死代码迁入
    try:
        _sp2 = os.path.join(os.path.dirname(__file__), '..', '..', 'var', 'state', 'strikes_db.json')
        if os.path.isfile(_sp2):
            with open(_sp2, 'r', encoding='utf-8') as _sf2:
                _st2 = json.load(_sf2)
            if '_ttl_exp' not in dir():
                try:
                    from evo.round_ttl import ttl_expired as _ttl_exp
                except Exception:
                    from round_ttl import ttl_expired as _ttl_exp
            if '_rnd_ca' not in dir():
                _rnd_ca = 0
            # strike 只按轮次 TTL；轮次不可判时保留，不退化到日历。
            try:
                _ttl2_r = int((_cfg.get('maintenance', {}).get('rounds', {}) or {}).get('strike_ttl_rounds', 0) or 0) if '_cfg' in dir() else 0
            except Exception:
                _ttl2_r = 0
            _ch2 = False
            for _et2 in list(_st2.keys()):
                _lsr2 = int(_st2[_et2].get('last_seen_round', 0) or 0)
                _hit2 = _ttl_exp(_rnd_ca, _lsr2, _ttl2_r)
                if _hit2 is True:
                    del _st2[_et2]
                    _ch2 = True
                    print(f"  [CLEAN] strike 过期清理: {_et2} (末次 r{_lsr2})")
                    continue
                if _hit2 is False:
                    continue
            if _ch2:
                with open(_sp2, 'w', encoding='utf-8') as _sf2:
                    json.dump(_st2, _sf2, ensure_ascii=False, indent=2)
                print("  [CLEAN] strikes_db 清理完成")
    except Exception as _se2:
        print(f"  [CLEAN] strikes 清理跳过: {_se2}")

    # B2 防再生: dgen_evolve 最小接入——维护统计写入健康度基线
    try:
        _evo_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if _evo_dir not in sys.path:
            sys.path.insert(0, _evo_dir)
        from dgen_evolve import maintenance_report
        _all_r = engine.get_interceptions(active_only=False)
        _stats = {
            "rules": len(_all_r),
            "staging": sum(1 for r in _all_r if r.lifecycle_status == "staging"),
            "deprecated": sum(1 for r in _all_r if r.lifecycle_status == "deprecating"),
            "strikes": len(tracker._load_strikes_db()) if hasattr(tracker, "_load_strikes_db") else 0,
        }
        if maintenance_report(_stats):
            print("  [DGEN] dgen_evolve 健康度已更新")
    except Exception as _e2:
        print(f"  [DGEN] dgen_evolve 接入跳过: {_e2}")

    # 记忆代谢：Shalou 经验类空间按轮次龄衰减 + 自动休眠（权威空间豁免）
    try:
        _evo_dir2 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if _evo_dir2 not in sys.path:
            sys.path.insert(0, _evo_dir2)
        from shalou.diegin_integration import memory_decay
        _decay_stats = memory_decay()
        print(f"  [SHALOU] 记忆代谢: {_decay_stats}")
    except Exception as _e3:
        print(f"  [SHALOU] 记忆代谢异常: {_e3}")


def auto_sandwich_trigger(task_type: str, positive: List[str] = None, negative: List[str] = None, method: str = ""):


    """


    工作完成后自动钩子：检测是否已完成重要工作，自动触发守三攻七复盘。


    由 call_diegin.py 或外部工具在关键操作完成后调用。


    """


    from datetime import datetime




    global _last_work_context


    if positive is None:


        positive = []


    if negative is None:


        negative = []


    # 如果没有提供正/负向点，输出提示但不报错（允许空复盘）


    result = auto_sandwich(positive, negative, task_type, method)


    # 归档触发记录


    _last_work_context = {


        "task_type": task_type,


        "triggered_at": datetime.now().isoformat(),


        "positive_count": len(positive),


        "negative_count": len(negative),


        "sandwich_result": result.get("report", "")[:200]


    }


    if _MEMPALACE_AVAILABLE:


        dgen_archive(f"[auto_sandwich_trigger] {task_type}", json.dumps(_last_work_context, ensure_ascii=False), "auto")


    return result


def self_check() -> bool:


    """系统自检"""


    try:


        engine = _get_engine()


        assert engine is not None


        rules = engine.get_interceptions(active_only=False)


        if len(rules) == 0:


            print("[WARN] 规则库为空，请检查种子规则是否注入")


            return False


        print(f"[OK] 系统就绪：共加载 {len(rules)} 条拦截规则，{len(engine.get_patterns(active_only=False))} 条成功模式")


        return True


    except Exception as e:


        print(f"[ERR] 自检失败: {e}")


        return False


if __name__ == "__main__":


    self_check()
def get_pacemaker():
    """获取缓急律实例"""
    return _get_pacemaker_inst()

def get_closure():
    """获取止观门实例"""
    return _get_closure_inst()

def pace_classify(ctx):
    """缓急律：任务类型分类"""
    pm = _get_pacemaker_inst()
    return pm.classify(ctx)

def should_skip_deep_review(ctx):
    """缓急律：是否跳过深度复盘"""
    pm = _get_pacemaker_inst()
    return pm.should_skip_deep_review(ctx)

def closure_open(item_id, description, context=None):
    """止观门：打开事项"""
    cg = _get_closure_inst()
    return cg.open(item_id, description, context)

def closure_close(item_id, summary='', result='completed', status='completed',
                 intent_summary='', completion_criteria='', pending_items=None,
                 parent_task_id='', snapshot=None, round_no=None):
    """止观门：封存事项（定稿四态 + 状态摘要 + 执行轨迹只读快照）"""
    cg = _get_closure_inst()
    return cg.close(item_id, summary, result, status=status,
                    intent_summary=intent_summary, completion_criteria=completion_criteria,
                    pending_items=pending_items, parent_task_id=parent_task_id,
                    snapshot=snapshot, round_no=round_no, seal=True)

def closure_readonly_snapshot(item_id):
    """止观门：封存后只读豁免权——守三应急复盘只读访问执行轨迹快照"""
    cg = _get_closure_inst()
    return cg.export_readonly_snapshot(item_id)

def closure_is_closed(item_id):
    """止观门：检查是否已封存"""
    cg = _get_closure_inst()
    return cg.is_closed(item_id)

def get_constancy():
    """获取恒常门（持存）实例"""
    return _get_constancy_inst()

def _constancy_archive(action, task_id, ok=True):
    """恒常门：写操作后归档 Shalou codex（JSON↔Shalou 互为备份，单向重建 JSON→Shalou）"""
    try:
        if not ok or not task_id:
            return
        _t = _get_constancy_inst().snapshot(task_id)
        dgen_archive("constancy", json.dumps(
            {"action": action, "task_id": task_id,
             "status": _t.get("status", ""), "intent_summary": str(_t.get("intent_summary", ""))[:200]},
            ensure_ascii=False)[:1500], {})
    except Exception:
        pass


def constancy_begin(intent_summary, completion_criteria="", pending_items=None,
                    parent_task_id=None, context=None):
    """恒常门：启而探——创建新任务（含嵌套深度≤3 溢出保护）"""
    _r = _get_constancy_inst().begin(intent_summary, completion_criteria,
                                     pending_items, parent_task_id, context)
    if _r.get("ok"):
        _constancy_archive("begin", _r.get("task_id", ""))
    return _r

def constancy_find_by_intent(text, top_k=5, shalou_fallback=True):
    """恒常门·模糊查找：按意图检索可恢复任务（自然语言恢复，无 task_id 时）。
    v3.9.2：无高置信候选时降级 Shalou 语义检索兜底（kind=memory 片段候选）。"""
    try:
        return _get_constancy_inst().find_by_intent(text, top_k=top_k,
                                                    shalou_fallback=shalou_fallback)
    except Exception:
        return []

def constancy_recoverable():
    """恒常门：续而接——检索可恢复任务（paused/blocked 且未超时）"""
    return _get_constancy_inst().find_recoverable()

def constancy_snapshot(task_id):
    """恒常门：状态摘要快照"""
    return _get_constancy_inst().snapshot(task_id)

def constancy_suspend(task_id, reason=""):
    """恒常门：断而存——任务中断/切换时挂起"""
    _ok = _get_constancy_inst().suspend(task_id, reason)
    if _ok:
        _constancy_archive("suspend", task_id)
    return _ok

def constancy_resume(task_id):
    """恒常门：续而接——用户确认后恢复（completed/abandoned 永不自动恢复）"""
    _ok = _get_constancy_inst().resume(task_id)
    if _ok:
        _constancy_archive("resume", task_id)
    return _ok

def restore_task(task_id, reason='', authorize_round=None, force=False):
    # [v1.3.1 S4b] 恒常门·显式恢复通道（沙漏 4.2 restore_task 的落地实现）。
    #   守卫: (1) 任务存在且 status in (abandoned, blocked, paused)
    #         (2) WAL 通道已落地可用（wal.jsonl 存在 + wal_state 契约可读）
    #         (3) 显式授权（authorize_round 非空 或 force=True）
    #   落盘: task_restored 审计事件（带轮次） + status -> paused + revive_* 字段。
    import os as _os2
    import sys as _sys2
    _eg = _os2.path.dirname(_os2.path.dirname(_os2.path.abspath(__file__)))
    if _eg not in _sys2.path:
        _sys2.path.insert(0, _eg)
    out = {'task_id': str(task_id or ''), 'restored': False, 'status_before': None,
           'status_after': None, 'guards': {}}
    try:
        _inst = _get_constancy_inst()
    except Exception:
        out['error'] = 'registry_unavailable'
        return out
    _t = (getattr(_inst, '_tasks', {}) or {}).get(str(task_id or ''))
    if not _t:
        out['error'] = 'task_not_found'
        return out
    out['status_before'] = _t.get('status')
    try:
        from local_wal import status as _wstatus
        _wv = _wstatus()
        out['wal_view'] = _wv
        out['guards']['channel_ready'] = bool(_wv.get('wal_exists')) and bool(_wv.get('state_schema_version'))
    except Exception as _e:
        out['guards']['channel_ready'] = False
        out['wal_probe_error'] = type(_e).__name__
    if not out['guards']['channel_ready']:
        out['error'] = 'wal_channel_not_ready'
        return out
    try:
        from evo.audit_v131 import resolve_round_id as _rri
        _rid = int(_rri(None))
    except Exception:
        _rid = 0
    out['round_id'] = _rid
    try:
        _ok = _inst.restore(str(task_id), reason=reason, round_id=_rid,
                            authorize_round=authorize_round, force=force)
    except Exception as _e:
        out['error'] = 'restore_failed:' + type(_e).__name__
        return out
    out['restored'] = bool(_ok)
    if not _ok:
        out['error'] = 'guard_rejected'
        return out
    out['status_after'] = 'paused'
    try:
        _constancy_archive('resume', str(task_id))
    except Exception:
        pass
    try:
        from evo.audit_v131 import write_audit as _wa
        _wa('task_restored', 'engine', 'constancy', round_id=_rid, actor='manual',
            severity='warn',
            extra={'task_id': str(task_id), 'reason': str(reason)[:300],
                   'old_value': str(out['status_before']), 'new_value': 'paused'})
    except Exception:
        pass
    return out


def constancy_complete(task_id):
    """恒常门：标记完成"""
    _ok = _get_constancy_inst().complete(task_id)
    if _ok:
        _constancy_archive("complete", task_id)
    return _ok

def constancy_abandon(task_id, reason=""):
    """恒常门：标记用户放弃"""
    _ok = _get_constancy_inst().abandon(task_id, reason)
    if _ok:
        _constancy_archive("abandon", task_id)
    return _ok

def constancy_block(task_id, blocker_report):
    """恒常门：子任务受阻上报（status=blocked，上报父任务）"""
    _ok = _get_constancy_inst().block(task_id, blocker_report)
    if _ok:
        _constancy_archive("block", task_id)
    return _ok

_CONSTANCY_SYSTEM_MARKERS = (
    "memory writing agent",
    "you are a memory writing",
    "## memory writing",
    "consolidate raw memories and rollout summaries",
    # [2026-09-13 闸门配套] 实测台账污染源：环境注入块/附件块被当成用户输入立项
    "<in-app-browser-context",
    "# files pasted by the user",
    "# files mentioned by the user",
    "generate 0 to 3 hyperpersonalized",
    "run this exact shell command once",
)


def _derive_completion_criteria(text):
    """轻量推导完成标准：取含完成语义的首句，否则全文截断"""
    import re as _re
    _sent = [_s.strip() for _s in _re.split(r"[。；;\n！？]", text) if _s.strip()]
    _keys = ("完成", "实现", "修复", "直到", "确保", "全部", "交付", "产出", "最终", "验收")
    for s in _sent:
        if any(k in s for k in _keys):
            return s[:2000]
    return text[:2000]


def _derive_pending_items(text):
    """轻量推导待办清单：提取编号/步骤句（最多 20 条）"""
    _items = []
    import re as _re
    for line in text.splitlines():
        _l = line.strip()
        if _re.match(r"^(\d+[.、]|[-*]\s|第一步|第二步|然后|接着|其次|最后)", _l):
            _items.append(_l[:200])
        if len(_items) >= 20:
            break
    return _items


# ── 恒常门·任务资格闸门（2026-09-13 受权实施·口径 A）────────────────
# 病根（实测）：写侧每轮无条件 constancy_begin ⇒ 一条用户消息 = 一条任务，
# 且下一轮 suspend 上一条。台账 933 条（abandoned 692 / completed 196）
# 而真正恢复过仅 2 条 = 结构性只进不出、"每轮新伪待办"。
# 口径 A：仅「多轮目标语义」的消息立项；单轮问答 / 环境注入不建任务。
# 判据经 933 条历史 intent 实测标定：保留 66 条（7.07%），
# 现存 45 条在办台账仅 8 条有资格（全部为长程目标 / 显式续接），无误伤。
_CONSTANCY_GOAL_STRONG = (
    # 显式完成标准
    "完成后", "做完后", "改完后", "修完后", "解决为止", "才算完成", "全部完成", "验收",
    # 多轮 / 跨轮指示
    "第一步", "第二步", "第三步", "接下来", "下一步", "分步", "逐步",
    "按顺序", "按这个顺序", "继续做", "继续完成", "接着做", "接着完成",
    "继续推进", "继续跟踪",
    # 显式任务声明
    "这是个任务", "记为任务", "记下这个任务", "记住这个任务", "立项", "跟踪这件事",
    "目标模式", "长期目标",
)
_CONSTANCY_GOAL_SEQUENCE = ("首先", "其次", "然后", "接着", "最后")
_CONSTANCY_GOAL_STEP_RE = r"^(\d+[.、]|\s*[-*]\s|第[一二三四五六七八九十]步)"
_CONSTANCY_GOAL_DEADLINE_RE = r"(20\d\d\s*[-/年.]\s*\d{1,2}|年底前|年底|前完成|为止)"
_CONSTANCY_GOAL_CONTINUE_RE = r"\[dgen\][^\n]{0,20}继续"
_CONSTANCY_GOAL_ID_RE = r"(goal_|task_)\w+"


def _constancy_step_count(text):
    """步骤行计数：编号 / 项目符号 / 第N步，并兼容中文习惯的「1…\\n2…」（无标点）"""
    import re as _re
    _n = 0
    for line in (text or "").splitlines():
        if _re.match(_CONSTANCY_GOAL_STEP_RE, line.strip()):
            _n += 1
    _nums = set(_re.findall(r"(?m)^(\d{1,2})(?![0-9\-/:])", text or ""))
    return max(_n, len(_nums))


def constancy_goal_gate(text):
    """恒常门·资格闸门：判定一条用户消息是否具备「多轮目标语义」（口径 A）。

    返回 {"qualified": bool, "reason": str}；reason 供审计与回归锁。
    任一成立即立项（其余一律不建任务）：
      1. steps>=2    步骤行 ≥2（编号 / 项目符号 / 第N步，兼容「1…\\n2…」）
      2. strong      强目标词（显式完成标准 / 多轮指示 / 显式任务声明）
      3. goal+date   含「目标」且有期限（长程目标）
      4. continue    显式续接（[DGEN] 继续 … / 继续 goal_* / 继续 task_*）
      5. step+seq    步骤行 ≥1 且有顺序词（首先 / 其次 / …）
    """
    _t = (text or "").strip()
    if len(_t) < 3:
        return {"qualified": False, "reason": "too_short"}
    import re as _re
    _low = _t.lower()
    if any(_m in _low for _m in _CONSTANCY_SYSTEM_MARKERS):
        return {"qualified": False, "reason": "system_input"}
    _n = _constancy_step_count(_t)
    if _n >= 2:
        return {"qualified": True, "reason": "steps>=2"}
    if any(_w in _t for _w in _CONSTANCY_GOAL_STRONG):
        return {"qualified": True, "reason": "strong"}
    if "目标" in _t and _re.search(_CONSTANCY_GOAL_DEADLINE_RE, _t):
        return {"qualified": True, "reason": "goal+date"}
    if (_re.search(_CONSTANCY_GOAL_CONTINUE_RE, _low) or
            ("继续" in _t and _re.search(_CONSTANCY_GOAL_ID_RE, _t))):
        return {"qualified": True, "reason": "continue"}
    if _n >= 1 and any(_w in _t for _w in _CONSTANCY_GOAL_SEQUENCE):
        return {"qualified": True, "reason": "step+seq"}
    return {"qualified": False, "reason": "single_turn"}


def constancy_session_sync(session_id, close_reason="会话结束自动收口"):
    """恒常门·会话级收口：会话切换 → 上一会话遗留任务自动收口。
    返回本会话绑定的存活任务 id（"" 表示本会话尚无在办任务）。
    """
    try:
        return _get_constancy_inst().session_sync(session_id, close_reason)
    except Exception:
        return ""


def constancy_bind_session(session_id, task_id):
    """恒常门·会话绑定：同会话后续轮次续接该任务，不再逐轮新建。"""
    try:
        return _get_constancy_inst().bind_session(session_id, task_id)
    except Exception:
        return False


def constancy_track_prompt(prompt, source="pre_reply", current_task_id=None,
                           turn_id=None, session_id=None):
    """恒常门·写侧接线：新用户意图 → begin；切换任务 → suspend 旧任务；同意图去重；恢复续接 → extend。

    v3.10.6（2026-09-13 受权·口径 A）补两级：
      ① 资格闸门：仅「多轮目标语义」立项（单轮问答不建任务、不动既有任务）；
      ② 会话绑定：本会话已有在办任务 → extend；会话切换 → 上一会话任务自动收口。
    返回 {"ok": True, "action": "begin"|"extend"|"none", "task_id": ..., "reason": ...}
    """
    try:
        _txt = (prompt or "").strip()
        if not _txt or len(_txt) < 3:
            return {"ok": True, "action": "none", "task_id": "", "reason": "too_short"}
        # P2: 系统输入过滤（记忆代理等非用户输入不入库）
        _low = _txt.lower()
        if any(_m in _low for _m in _CONSTANCY_SYSTEM_MARKERS):
            return {"ok": True, "action": "none", "task_id": "", "reason": "system_input"}
        _reg = _get_constancy_inst()
        # 恢复续接：当前轮已恢复任务 → 不新建、不切换
        if current_task_id and bool(_reg.snapshot(current_task_id)):
            return {"ok": True, "action": "extend", "task_id": current_task_id,
                    "reason": "resumed"}
        # 会话级：钩子在 session_id 缺失时用 turn_id 顶替（见 hooks\diegin_pre_reply.ps1）
        # —— 该回退值每轮都变，若参与会话收口会退化成"每轮新建 + 每轮收口"，故剔除。
        _sid = str(session_id or "").strip()
        if _sid and _sid == str(turn_id or "").strip():
            _sid = ""
        _sess_live = constancy_session_sync(_sid) if _sid else ""
        if _sess_live:
            return {"ok": True, "action": "extend", "task_id": _sess_live,
                    "reason": "session_bound"}
        # 资格闸门（口径 A）：不满足多轮目标语义 → 不建任务，且不动既有任务
        _gate = constancy_goal_gate(_txt)
        if not _gate.get("qualified"):
            return {"ok": True, "action": "none", "task_id": "",
                    "reason": _gate.get("reason", "single_turn")}
        _rec = constancy_recoverable()
        _latest = _rec[0] if _rec else None
        if _latest and str(_latest.get("intent_summary", ""))[:50] == _txt[:50]:
            return {"ok": True, "action": "extend", "task_id": _latest.get("task_id", ""),
                    "reason": "same_intent"}
        if _latest:
            constancy_suspend(_latest["task_id"], reason="切换到新任务")
        _criteria = _derive_completion_criteria(_txt)
        _pending = _derive_pending_items(_txt)
        _ctx = {"source": source}
        if turn_id:
            _ctx["turn_id"] = str(turn_id)[:80]
        if _sid:
            _ctx["session_id"] = _sid[:80]
        _r = constancy_begin(_txt, completion_criteria=_criteria,
                             pending_items=_pending, context=_ctx)
        if _r.get("ok") and _sid:
            constancy_bind_session(_sid, _r.get("task_id", ""))
        return {"ok": bool(_r.get("ok")), "action": "begin",
                "task_id": _r.get("task_id", ""), "reason": "goal_qualified"}
    except Exception:
        return {"ok": False, "action": "none", "task_id": ""}

def get_self_mirror():
    """获取自照镜（方向之镜）实例"""
    return _get_self_mirror_inst()

def mirror_tick(has_user_input=False):
    """推进唯一一轮，并完成一次完整入口检查点。

    轮次仍以 ``self_mirror.round`` 为唯一真源；checkpoint_count 由
    runtime_state 在同一入口检查内派生到 engine_state。
    """
    courage = _get_self_mirror_inst().tick()
    try:
        try:
            from evo.holder import round_now
            from evo.runtime_state import (
                advance_entry_checkpoint,
                advance_silent_lockout_recovery,
                p1_diagnosis,
            )
        except ImportError:
            from holder import round_now
            from runtime_state import (
                advance_entry_checkpoint,
                advance_silent_lockout_recovery,
                p1_diagnosis,
            )

        round_id = int(round_now() or 0)
        if round_id > 0:
            advance_entry_checkpoint(
                round_id=round_id,
                has_user_input=bool(has_user_input),
            )
            diagnosis = p1_diagnosis("engine_state_recovery")
            advance_silent_lockout_recovery(
                round_id=round_id,
                diagnosis_ok=bool(diagnosis.get("ok")),
            )
    except Exception as exc:
        try:
            from tracker import _diag
        except Exception:
            _diag = None
        if _diag is not None:
            _diag("[RUNTIME-STATE] entry sync skipped: %s" % str(exc)[:160])
    return courage

def mirror_add_courage(amount=0.5, reason="", pending=True):
    """自照镜：勇气信号——主动冒险获得超额收益 → P6 正面加权（对冲纠偏偏好）"""
    return _get_self_mirror_inst().add_courage(amount, reason, pending=pending)

def mirror_run_if_due(emergency=False):
    """自照镜：跟随守三深度复盘频率（每10轮且至少1检查点）触发，未到期静默跳过。
    emergency=True（守三应急复盘触发）：仅记录素材，不产出 P6 调权（定稿第九章）。
    温启动（运维手册 2.1）：连续跳过≥5次 或 距上次≥120轮 → 强制轻量校准模式（仅统计，不产 P6 调权）。"""
    m = _get_self_mirror_inst()
    if m.should_mirror():
        m.reset_skip()
        return m.mirror(emergency=emergency)
    m.note_skip()
    if m.warm_start_due():
        m.reset_skip()
        return m.mirror(emergency=True, light=True)
    return None


def mirror_confirm_courage(confirmed=True, reason=""):
    """自照镜：勇气信号下一轮用户交互确认（2026-09-05 修订）——显性正面反馈 → 生效；否则归零"""
    return _get_self_mirror_inst().confirm_courage(bool(confirmed), reason=str(reason))

def mirror_status():
    """自照镜：状态查看"""
    return _get_self_mirror_inst().get_status()

def get_vault():
    """获取证据库实例"""
    return _get_vault_inst()

def evidence_record(rule_id, verdict, reason, source="auto", context=None):
    """去伪存真：记录证据判定"""
    v = _get_vault_inst()
    return v.record(rule_id, verdict, reason, source, context)
