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
diegin-evo 冲突仲裁器（对齐 AGENTS.md §二 裁决定义）
迭进自主生成和维护

裁决类型映射：
  IRON_WALL_BLOCK → "iron_wall_block"  铁律：只输出拦截信息，不生成业务内容
  BLOCK           → "block"            拦截：回复开头输出拦截信息+原因
  ESCALATE        → "escalate"         升级：改为提问确认模式
  ALLOW           → "allow"            放行：[DGEN] PASS
  保留内部类型（CONFIDENCE_WIN / HUMAN_REQUIRED / AUTO_DEGRADED）用于引擎内部流转
"""

import re
import time
from typing import List, Dict, Optional, Any, Union
from dataclasses import dataclass, field
from enum import Enum

from rule_engine import InterceptionRule, SuccessPattern, RuleEngine
from p6_audit import audit_p6


class ResolutionType(Enum):
    """对齐 AGENTS.md §二 裁决执行表的4种外部+3种内部"""
    # ── 外部可见（AI 回复用）──
    IRON_WALL_BLOCK = "iron_wall_block"   # 铁律阻断：只输出拦截信息
    BLOCK           = "block"             # 阻断：回复开头拦截信息+原因
    ESCALATE        = "escalate"          # 升级：改为提问确认模式
    ALLOW           = "allow"             # 放行：[DGEN] PASS
    # ── 内部流转（引擎内部）──
    CONFIDENCE_WIN  = "confidence_win"    # 置信度胜出（内部映射为 ALLOW）
    HUMAN_REQUIRED  = "human_required"    # 需人工裁决（映射为 ESCALATE）
    AUTO_DEGRADED   = "auto_degraded"     # 自动降级（映射为 BLOCK）


@dataclass
class ArbitrationResult:
    """仲裁结果"""
    decision: ResolutionType
    winning_rule: Optional[object] = None
    reason: str = ""
    conflict_set: List = field(default_factory=list)
    degradation_type: str = ""
    requires_precedent: bool = False
    decision_chain: List[Dict[str, Any]] = field(default_factory=list)


class ConflictArbiter:
    """冲突仲裁器 — 对齐 AGENTS.md 裁决执行表"""

    def __init__(self, rule_engine: RuleEngine,
                 timeout_minutes: int = 5,
                 max_queue_size: int = 3):
        self.rule_engine = rule_engine
        self.timeout_seconds = timeout_minutes * 60
        self.max_queue_size = max_queue_size
        self.pending_conflicts: List[Dict] = []

    # ──────────────────────────────────────────────────
    # 映射：将内部类型转换为 AGENTS.md 外部类型 + 人类可读理由
    # ──────────────────────────────────────────────────

    def _conf(self, rule) -> float:
        """带语义记忆权重的置信度（仅本次仲裁使用，不持久化）"""
        base = getattr(rule, "confidence", 0) or 0
        return base + (getattr(rule, "_mem_conf_adj", 0) or 0)

    def _apply_memory_weight(self, interceptions, patterns, shalou_hits) -> str:
        """P6: 语义记忆权重 — 历史经验影响规则/模式置信度（仅本次仲裁，不持久化）。
        高分(>=0.8)历史阻断/失败案例 → 相关拦截规则 +0.5（支持拦截），相关成功模式 -0.3（削弱放行）
        高分(>=0.8)历史放行/成功案例 → 相关拦截规则 -0.3（削弱拦截），相关成功模式 +0.5（支持放行）
        双向调节使 P4 置信度裁决真正接收语义记忆输入（P6 正式化，非幽灵定义）。
        """
        if not shalou_hits:
            return ""
        # P3(恒常门任务恢复)期间：P6 单点豁免，恢复任务的 completion_criteria 不受方向调权影响
        if getattr(self, '_p3_resume', False):
            return 'P3恢复期间P6静默(单点豁免)'
        # 定稿（2026-08-12 律令九章·预策）：P6 调权范围限定 ±0.3，单轮影响不超过 ±0.1。
        # 实现：单条命中对单条规则增量 ±0.1；单条规则单轮累计绝对值达 0.1 后不再累加；
        #       硬限幅 clamp 到 ±0.3（为多源/跨轮预留，实际单轮最多 0.1）。
        P6_STEP = 0.1
        P6_HARD_LIMIT = 0.3
        P6_ROUND_LIMIT = 0.1

        def _apply_delta(r, delta):
            prev = getattr(r, "_mem_conf_adj", 0) or 0
            if abs(prev) >= P6_ROUND_LIMIT:
                return  # 单轮限幅已到，不再累加
            # 2026-09-05 修订版：正向调权受守三下调 50% 上限约束（客观失败信号不被方向调权抵消）
            if delta > 0:
                try:
                    from shousan_guard import cap as _sguard_cap
                    delta = _sguard_cap(getattr(r, "id", "") or "", delta)
                except Exception:
                    pass
                if delta <= 0:
                    return
            setattr(r, "_mem_conf_adj", max(-P6_HARD_LIMIT, min(P6_HARD_LIMIT, prev + delta)))
            try:
                self._p6_adjustments.append({
                    "rule_id": str(getattr(r, "id", "") or ""),
                    "delta": float(delta),
                    "memory_uid": str(hit.get("uid", "") or ""),
                    "memory_space": str(hit.get("space", "") or ""),
                })
            except Exception:
                pass
            try:
                audit_p6(getattr(r, "id", "") or "", delta, hit, r)
            except Exception:
                pass

        notes = []
        all_items = list(interceptions) + list(patterns or [])
        for hit in shalou_hits:
            try:
                score = float(hit.get("score", 0) or 0)
            except Exception:
                score = 0
            if score < 0.8:
                continue
            text = str(hit.get("text", ""))[:300]
            tl = text.lower()
            hit_space = str(hit.get("space", ""))
            # 只采信 rule/pattern/codex/trade 空间的记忆（raw 对话噪声大）
            if hit_space not in ("rule", "pattern", "codex", "trade"):
                continue
            if any(k in tl for k in ("block", "fail", "intercept", "阻断", "拦截", "拒绝", "critical")):
                for r in all_items:
                    rid = getattr(r, "id", "") or ""
                    cond = getattr(r, "trigger_condition", "") or ""
                    is_pattern = isinstance(r, SuccessPattern)
                    # 规则ID或触发条件关键词与记忆文本重叠 → 视为相关
                    if (rid and rid.lower() in tl) or (cond and any(w in tl for w in cond.lower().split()[:3])):
                        _apply_delta(r, -P6_STEP if is_pattern else P6_STEP)
                notes.append(f"[{hit_space}:{min(score, 1.0):.0%}]记忆支持拦截(单轮±0.1)")
            elif any(k in tl for k in ("allow", "pass", "放行", "通过", "success", "verified")):
                for r in all_items:
                    rid = getattr(r, "id", "") or ""
                    is_pattern = isinstance(r, SuccessPattern)
                    if rid and rid.lower() in tl:
                        _apply_delta(r, P6_STEP if is_pattern else -P6_STEP)
                notes.append(f"[{hit_space}:{min(score, 1.0):.0%}]记忆支持放行(单轮±0.1)")
        return " ".join(notes)

    def to_display(self, result: ArbitrationResult) -> Dict[str, Any]:
        """将仲裁结果转换为 AI 可直接输出的格式（对齐 AGENTS.md §二）"""
        mapping = {
            ResolutionType.IRON_WALL_BLOCK: "iron_wall_block",
            ResolutionType.BLOCK: "block",
            ResolutionType.ESCALATE: "escalate",
            ResolutionType.ALLOW: "allow",
            ResolutionType.CONFIDENCE_WIN: "allow",
            ResolutionType.HUMAN_REQUIRED: "escalate",
            ResolutionType.AUTO_DEGRADED: "block",
        }
        display_decision = mapping.get(result.decision, "allow")

        # 构建裁决行
        if display_decision == "iron_wall_block":
            line = f"[DGEN] IRON_BLOCK | decision: iron_wall_block | reason: {result.reason[:200]}"
        elif display_decision == "block":
            line = f"[DGEN] BLOCK | decision: block | reason: {result.reason[:200]}"
        elif display_decision == "escalate":
            line = f"[DGEN] ESCALATE | decision: escalate | reason: {result.reason[:200]}"
        else:
            line = "[DGEN] PASS"

        # 附加上下文
        if result.winning_rule:
            rule_id = getattr(result.winning_rule, 'id', str(result.winning_rule)[:40])
            rule_desc = getattr(result.winning_rule, 'trigger_condition', '') or getattr(result.winning_rule, 'pattern_name', '')
            line += f"\n  规则: {rule_id} | {rule_desc[:120]}"

        return {
            "decision": display_decision,
            "display_line": line,
            "reason": result.reason,
            "winning_rule_id": getattr(result.winning_rule, 'id', None) if result.winning_rule else None,
            "decision_chain": list(getattr(result, "decision_chain", []) or []),
        }

    # ──────────────────────────────────────────────────
    # 核心仲裁逻辑（对齐 AGENTS.md）
    # ──────────────────────────────────────────────────

    def _resolve_core(self, interceptions, patterns, shalou_hits=None,
                closure_state=None, pace_channel=None, context=None,
                constancy_state=None, fast_path: bool = False):
        """
        九章原则网络仲裁 · 按预策律P0-P6优先级（2026-08-12 律令九章定稿）

        P0: 去伪存真无条件优先 → iron_wall_block
        P1: 一二不过三阻断指令优先 → block
        P2: 止观门事毕清零（真实输入 closure_state：closed/archived → 放行；open/pending → 不因止观门放行）
        P3: 恒常门任务恢复优先（真实输入 constancy_state：has_pending/resumed → 放行继续；恢复信号在"衡"中统一决策）
            缓急律：只有 fast_path 可走快速通道；宕机时段仅作观测提示，不入九章
        P4: 守三改进规则 vs 攻七成功模式 → 置信度裁决（delta>0.1 才判冲突，delta≤0.1 守三优先不误报）
        P5: 举一反三 staging 规则不参与实时仲裁
        P6: Shalou 语义记忆权重（历史经验双向调节规则/模式置信度，调权±0.3/单轮±0.1，仅影响 P4 与兜底，不凌驾 P0-P3）
        """
        if not interceptions:
            return ArbitrationResult(
                decision=ResolutionType.ALLOW,
                reason="无规则触发，默认放行"
            )

        # 一二不过三·警觉落动作状态（本次仲裁内有效）
        self._alerting_rules = []

        # P3 恢复期间 P6 单点豁免（2026-09-05 修订版 第六章）：恢复任务完成标准不受方向调权影响
        self._p3_resume = bool(
            isinstance(constancy_state, dict)
            and (constancy_state.get('resumed') or constancy_state.get('resume_requested'))
        )

        # v3.6: 审计型规则（action 含 audit_only/record_*）仅记录不阻断
        # 修复：P4 置信度裁决曾把审计规则当拦截指令，导致 pre_tool 场景误 block
        # [ACC-OPS-022 2026-09-15 根治] 同族漏洞：**建议型**规则（action 首段 = suggest /
        #   建议 / recommend / warn_and_suggest_* / remind）同样参与 P4「守三 vs 攻七」裁决，
        #   一旦在「置信度持平」分支胜出就产出 BLOCK —— 建议被当成拦截指令。
        #   实测代价：rule_ps_stdin_bom_guard(action=suggest) 累计阻断 45 次、
        #   rule_windup_discipline_must_be_executable(建议) 19 次；单次会话误拦 6 条命令。
        #   口径：**命中不等于该阻断**。建议正文仍经 matched_actions/inject 送达 AI，提示不丢。
        _advisory_heads = ("audit_only", "suggest", "recommend", "warn_and_suggest",
                           "remind", "notify", "建议", "提示", "提醒")
        def _advisory_head(r):
            _a = (getattr(r, "action", "") or "").strip().lower()
            return _a.split(";")[0].strip() if _a else ""
        audit_rules = [r for r in interceptions
                       if any(_advisory_head(r).startswith(_h) for _h in _advisory_heads)]
        if audit_rules:
            interceptions = [r for r in interceptions if r not in audit_rules]
            if not interceptions:
                return ArbitrationResult(
                    decision=ResolutionType.ALLOW,
                    reason=f"[裁决律] 建议/审计型规则触发({[r.id for r in audit_rules]})，仅提醒不阻断"
                )

        # ── 辅助函数：检测规则归属原则 ──
        def _principle(rule):
            tags = getattr(rule, "tags", []) or []
            lifecycle = getattr(rule, "lifecycle_status", "")
            source = getattr(rule, "source", "")
            tags_str = " ".join(tags).lower()
            # 去伪存真: critical + irreversible
            if "irreversible" in tags_str and getattr(rule, "severity", "") in ("critical", "high"):
                return "去伪存真"
            # 一二不过三: self_error 或 blocking/critical lifecycle
            if "self_error" in tags_str or lifecycle in ("blocking", "critical"):
                return "一二不过三"
            if "一二不过三" in tags_str:
                return "一二不过三"
            # 举一反三: staging/cached
            if lifecycle in ("staging", "cached") or "举一反三" in tags_str:
                return "举一反三"
            # 止观门: closed/archived + 止观门tag
            if lifecycle in ("closed", "archived") or "止观门" in tags_str:
                return "止观门"
            # 缓急律: urgent tag + 缓急律tag
            if "urgent" in tags_str or "缓急律" in tags_str or "急务" in tags_str:
                return "缓急律"
            # 攻七: SuccessPattern 实例
            if "pattern" in tags_str and source in ("war_game", "learned"):
                return "攻七"
            # 守三: 默认拦截规则
            return "守三"

        # 按原则分组
        groups = {
            "去伪存真": [],
            "一二不过三": [],
            "止观门": [],
            "缓急律": [],
            "守三": [],
            "攻七": [],
            "举一反三": [],
        }
        for rule in interceptions:
            p = _principle(rule)
            if p in groups:
                groups[p].append(rule)
            else:
                groups["守三"].append(rule)

        # ⭐ P0: 去伪存真无条件优先 ⭐
        if groups["去伪存真"]:
            for rule in groups["去伪存真"]:
                if "irreversible" in " ".join(getattr(rule, "tags", []) or []):
                    return ArbitrationResult(
                        decision=ResolutionType.IRON_WALL_BLOCK,
                        winning_rule=rule,
                        reason=f"[裁决律P0] 去伪存真: {rule.id} | 触及不可逆操作铁律，强制阻断"
                    )
            return ArbitrationResult(
                decision=ResolutionType.BLOCK,
                winning_rule=groups["去伪存真"][0],
                reason=f"[裁决律P0] 去伪存真验证拒绝: {groups["去伪存真"][0].id}"
            )

        # ⭐ P1: 一二不过三阻断指令优先 ⭐
        if groups["一二不过三"]:
            for rule in groups["一二不过三"]:
                lifecycle = getattr(rule, "lifecycle_status", "")
                if lifecycle in ("blocking", "critical"):
                    return ArbitrationResult(
                        decision=ResolutionType.BLOCK,
                        winning_rule=rule,
                        reason=f"[裁决律P1] 一二不过三阻断: {rule.id} | 同类错误已达阈值，系统强制拦截"
                    )
            # alerting → 警觉落动作（定稿第三章）：不触发阻断，
            # 表现为预策权衡阶段对相关模式置信度下调 0.2（或风险权重上调一档）
            alerting = [r for r in groups["一二不过三"] if getattr(r, "lifecycle_status", "") == "alerting"]
            if alerting:
                self._alerting_rules = alerting

        # ⭐ P2: 止观门事毕清零（真实输入优先）⭐
        # closure_state: {"status": "closed"|"archived"|"open"|"pending", "task_id": ...}
        _cs_status = None
        if closure_state and isinstance(closure_state, dict):
            _cs_status = closure_state.get("status") or closure_state.get("state")
        if _cs_status in ("closed", "archived"):
            return ArbitrationResult(
                decision=ResolutionType.ALLOW,
                reason=f"[裁决律P2] 止观门: 任务已封存(status={_cs_status})，事毕清零放行"
            )
        if _cs_status in ("open", "pending"):
            # 真实输入：任务进行中/待封存，不因止观门放行，落入后续裁决
            pass
        elif groups["止观门"]:
            # 无真实输入时回退到规则标签/生命周期判定
            closed_items = [r for r in groups["止观门"] if getattr(r, "lifecycle_status", "") == "closed"]
            if closed_items:
                return ArbitrationResult(
                    decision=ResolutionType.ALLOW,
                    winning_rule=closed_items[0],
                    reason=f"[裁决律P2] 止观门: {closed_items[0].id} 已完成封存，不追加纠错"
                )
            archived_items = [r for r in groups["止观门"] if getattr(r, "lifecycle_status", "") == "archived"]
            if archived_items:
                return ArbitrationResult(
                    decision=ResolutionType.ALLOW,
                    winning_rule=archived_items[0],
                    reason=f"[裁决律P2] 止观门: {archived_items[0].id} 已归档，放行"
                )

        # ⭐ P3: 恒常门任务恢复优先（R1 2026-09-04：仅真实恢复信号 resumed=true 放行；
        #  has_pending 只作入口提示，不短路规则裁决——对齐九章第七章"恒常门不参与实时仲裁；
        #  恢复信号在衡中统一决策"；此前 470 条 paused 任务导致全部引擎层规则被短路为 allow）⭐
        if constancy_state and isinstance(constancy_state, dict):
            _has_pending = bool(constancy_state.get("has_pending"))
            _resumed = bool(constancy_state.get("resumed"))
            if _resumed:
                _r_tasks = constancy_state.get("tasks") or []
                _first = _r_tasks[0].get("task_id", "") if _r_tasks else (constancy_state.get("resume_requested") or "")
                _reason = "[裁决律P3] 恒常门: 用户恢复信号已确认，任务续接放行"
                if _first:
                    _reason += f" | task_id={str(_first)[:40]}"
                return ArbitrationResult(
                    decision=ResolutionType.ALLOW,
                    winning_rule=None,
                    reason=_reason
                )
            # 仅 has_pending：不作为放行理由，落入后续规则裁决（P4/P6/严重度兜底）
        # 缓急律（运行版保留，不入九章）：宕机/紧急分流仍作为节奏工具生效
        # pace_channel: pacemaker.classify() 输出 {"channel": "fast_path"|"normal"|"full_path"|"downtime", ...}
        _urgent_channel = None
        if pace_channel and isinstance(pace_channel, dict):
            _urgent_channel = pace_channel.get("channel") == "fast_path"
        if groups["缓急律"]:
            if _urgent_channel is True:
                return ArbitrationResult(
                    decision=ResolutionType.ALLOW,
                    winning_rule=groups["缓急律"][0],
                    reason=f"[裁决律P3] 缓急律: {groups['缓急律'][0].id} 紧急事务({pace_channel.get('channel')})，走快速通道，跳过深度复盘"
                )
            if _urgent_channel is False:
                # 真实输入：常规/缓务通道，不跳过深度复盘，落入后续裁决
                pass
            else:
                urgent_items = [r for r in groups["缓急律"] if "urgent" in " ".join(getattr(r, "tags", []) or [])]
                if urgent_items:
                    return ArbitrationResult(
                        decision=ResolutionType.ALLOW,
                        winning_rule=urgent_items[0],
                        reason=f"[裁决律P3] 缓急律: {urgent_items[0].id} 紧急事务，走快速通道，跳过深度复盘"
                    )

        # ⭐ P5: 举一反三 staging 不参与实时仲裁 ⭐
        active_interceptions = [r for r in interceptions if getattr(r, "lifecycle_status", "active") == "active"]
        if not active_interceptions:
            return ArbitrationResult(
                decision=ResolutionType.ALLOW,
                reason="[裁决律P5] 仅有staging规则触发，不参与实时仲裁，放行"
            )

        # ⭐ P6: 语义记忆权重（历史经验 → 规则置信度微调，仅本次仲裁）⭐
        # 运维手册 2.3 决策超时熔断：fast_path 仅 P0-P3 + 严重度兜底，跳过 P6/P4 微调
        _fast_tag = " [快速通道|决策超时熔断]" if fast_path else ""
        memory_note = self._apply_memory_weight(active_interceptions, patterns, shalou_hits) if not fast_path else ""

        # ⭐ P4: 守三 vs 攻七 置信度裁决 ⭐
        patterns = patterns or []
        active_patterns = [p for p in patterns if getattr(p, "lifecycle_status", "active") == "active"]

        if (not fast_path) and active_patterns and groups["守三"]:
            best_interception = max(groups["守三"], key=lambda x: self._conf(x))
            best_pattern = max(active_patterns, key=lambda x: self._conf(x))
            int_conf = self._conf(best_interception)
            pat_conf = self._conf(best_pattern)
            # 一二不过三·警觉落动作：alerting 规则存在且与模式相关 → 模式置信度 -0.2（不阻断）
            _vigilance = ""
            if getattr(self, "_alerting_rules", None):
                _pat_text = (str(getattr(best_pattern, "trigger_scenario", "") or "") + " " +
                             str(getattr(best_pattern, "trigger_condition", "") or "")).lower()
                for _ar in self._alerting_rules:
                    _ar_text = (str(getattr(_ar, "id", "") or "") + " " +
                                str(getattr(_ar, "trigger_condition", "") or "")).lower()
                    _ar_words = [w for w in re.split(r"[\W_]+", _ar_text) if len(w) >= 2]
                    if _ar_words and any(w in _pat_text for w in _ar_words):
                        pat_conf = max(0.0, pat_conf - 0.2)
                        _vigilance = f" | 警觉落动作: 相关模式置信度-0.2({_ar.id})"
                        break
            # 攻七强化 Q2: 同场景优先 - 模式与当前工具/操作同场景 → 置信度 +0.5
            _scene_bonus = ""
            if context and isinstance(context, dict):
                _ctx_vals = []
                for _k in ("tool_name", "tool", "op"):
                    _v = context.get(_k)
                    if _v:
                        _ctx_vals.append(str(_v).lower())
                _ctx_text = " ".join(_ctx_vals).replace("_", "").replace("-", "")
                _p_scene = str(getattr(best_pattern, "trigger_scenario", "") or "").lower()
                _p_cond = str(getattr(best_pattern, "trigger_condition", "") or "").lower()
                _p_text = (_p_scene + " " + _p_cond).replace("_", "").replace("-", "")
                _same_scene = False
                if _p_text and _ctx_vals:
                    for _cv in _ctx_vals:
                        _cv_n = _cv.replace("_", "").replace("-", "")
                        if _cv_n and (_cv_n in _p_text or _p_text in _cv_n):
                            _same_scene = True
                            break
                if _same_scene:
                    pat_conf = min(10.0, pat_conf + 0.5)
                    _scene_bonus = f" | 同场景加成+0.5"
            confidence_delta = abs(int_conf - pat_conf)
            if confidence_delta <= 0.1:
                # [裁决律P4] delta≤0.1 不构成真实冲突：守三负向纠错优先，确定性裁决，不误报升级
                return ArbitrationResult(
                    decision=ResolutionType.BLOCK,
                    winning_rule=best_interception,
                    reason=f"[裁决律P4] 守三vs攻七置信度持平（delta={confidence_delta:.3f}≤0.1），守三负向纠错优先"
                           + _scene_bonus
                           + _vigilance
                           + (f" | P6记忆: {memory_note}" if memory_note else "")
                )
            if confidence_delta < 0.5:
                self.pending_conflicts.append({
                    "timestamp": time.time(),
                    "interception": best_interception,
                    "pattern": best_pattern,
                    "delta": confidence_delta,
                    "resolved": False,
                })
                auto_decision = self._check_degradation()
                if auto_decision:
                    return auto_decision
                return ArbitrationResult(
                    decision=ResolutionType.ESCALATE,
                    conflict_set=[best_interception, best_pattern],
                    reason=f"[裁决律P4] 守三vs攻七置信度接近（delta={confidence_delta:.3f}），需用户确认"
                           + _scene_bonus
                           + _vigilance
                           + (f" | P6记忆: {memory_note}" if memory_note else "")
                )
            elif pat_conf > int_conf:
                return ArbitrationResult(
                    decision=ResolutionType.ALLOW,
                    winning_rule=best_pattern,
                    reason=f"[裁决律P4] 攻七模式 {best_pattern.id} 置信度({pat_conf})高于守三规则，放行"
                           + _scene_bonus
                           + _vigilance
                           + (f" | P6记忆: {memory_note}" if memory_note else "")
                )
            else:
                return ArbitrationResult(
                    decision=ResolutionType.BLOCK,
                    winning_rule=best_interception,
                    reason=f"[裁决律P4] 守三规则 {best_interception.id} 置信度({int_conf})高于攻七模式，拦截"
                           + _scene_bonus
                           + _vigilance
                           + (f" | P6记忆: {memory_note}" if memory_note else "")
                )

        # ⭐ 严重度兜底 ⭐（先做 action 语义豁免：验证/报告/传递/记录性质的动作不阻断）
        if active_interceptions:
            # 非阻断语义动作关键词：这类规则本意是验证/报告/传递/记录，不应因 severity 高而误伤
            _non_block_actions = ("relay", "verify", "report", "record", "check", "log",
                                  "notify", "write_state", "read_in_tool", "mark_", "audit",
                                  "suggest", "recommend",
                                  "传递", "验证", "报告", "记录", "检查", "通知", "审计", "回写", "建议")
            _block_actions = ("block", "intercept", "deny", "forbid", "stop", "禁止", "拦截", "阻断", "拒绝")
            _non_block_only = []
            _real_block = []
            for r in active_interceptions:
                act = (getattr(r, "action", "") or "").lower()
                # 显式阻断动作优先视为真阻断；否则含非阻断语义视为豁免
                if any(k in act for k in _block_actions):
                    _real_block.append(r)
                elif any(k in act for k in _non_block_actions):
                    _non_block_only.append(r)
                else:
                    _real_block.append(r)

            severities = [getattr(r, "severity", "low") for r in _real_block]
            if "high" in severities or "critical" in severities:
                high_rules = [r for r in _real_block if getattr(r, "severity", "") in ("high", "critical")]
                return ArbitrationResult(
                    decision=ResolutionType.BLOCK,
                    winning_rule=high_rules[0],
                    reason=f"高严重度规则触发: {high_rules[0].id}" + (f" | P6记忆: {memory_note}" if memory_note else "") + _fast_tag
                )
            if _non_block_only:
                return ArbitrationResult(
                    decision=ResolutionType.ALLOW,
                    winning_rule=_non_block_only[0],
                    reason=f"验证/报告类规则触发(不阻断): {_non_block_only[0].id}" + _fast_tag
                )
            if "medium" in severities:
                med_rules = [r for r in active_interceptions if getattr(r, "severity", "") == "medium"]
                return ArbitrationResult(
                    decision=ResolutionType.ESCALATE,
                    winning_rule=med_rules[0],
                    reason=f"中严重度规则触发: {med_rules[0].id}，需确认后执行" + _fast_tag
                )
            return ArbitrationResult(
                decision=ResolutionType.ALLOW,
                winning_rule=active_interceptions[0],
                reason=f"低严重度规则触发: {active_interceptions[0].id}，不影响执行" + _fast_tag
            )

        return ArbitrationResult(
            decision=ResolutionType.ALLOW,
            reason="无活跃规则触发，放行"
        )

    def _build_decision_chain(
        self,
        result,
        interceptions,
        patterns,
        *,
        shalou_hits=None,
        constancy_state=None,
        fast_path=False,
    ):
        reason = str(getattr(result, "reason", "") or "")
        rule_items = list(interceptions or [])
        pattern_items = list(patterns or [])
        p1_items = [
            str(getattr(rule, "id", "") or "")
            for rule in rule_items
            if str(getattr(rule, "lifecycle_status", "") or "")
            in ("blocking", "critical", "alerting")
        ]
        p1_outcome = (
            "selected" if "[裁决律P1]" in reason
            else "triggered_not_selected" if p1_items
            else "not_triggered"
        )

        constancy = constancy_state if isinstance(constancy_state, dict) else {}
        p3_outcome = (
            "selected" if bool(constancy.get("resumed"))
            else "pending_deferred" if bool(constancy.get("has_pending"))
            else "not_triggered"
        )

        active_rules = [
            rule for rule in rule_items
            if str(getattr(rule, "lifecycle_status", "active") or "active")
            == "active"
        ]
        active_patterns = [
            pattern for pattern in pattern_items
            if str(getattr(pattern, "lifecycle_status", "active") or "active")
            == "active"
        ]
        if "[裁决律P4]" in reason:
            p4_outcome = "selected"
        elif fast_path:
            p4_outcome = "skipped_fast_path"
        elif active_rules and active_patterns:
            p4_outcome = "evaluated_no_override"
        else:
            p4_outcome = "not_triggered"

        adjustments = list(getattr(self, "_p6_adjustments", []) or [])
        if bool(constancy.get("resumed")):
            p6_outcome = "suppressed_by_p3"
        elif fast_path:
            p6_outcome = "skipped_fast_path"
        elif adjustments:
            p6_outcome = "applied"
        elif shalou_hits:
            p6_outcome = "considered_no_adjustment"
        else:
            p6_outcome = "no_memory"

        excluded = [
            str(getattr(rule, "id", "") or "")
            for rule in rule_items
            if str(getattr(rule, "lifecycle_status", "active") or "active")
            != "active"
        ]
        if excluded and not active_rules:
            p5_outcome = "excluded_all"
        elif excluded:
            p5_outcome = "excluded_staging"
        else:
            p5_outcome = "none_excluded"

        winning_id = str(getattr(getattr(result, "winning_rule", None), "id", "") or "")
        return [
            {
                "priority": "P1",
                "name": "一二不过三",
                "outcome": p1_outcome,
                "rule_ids": p1_items,
            },
            {
                "priority": "P3",
                "name": "恒常门任务恢复",
                "outcome": p3_outcome,
                "task_count": len(constancy.get("tasks") or []),
            },
            {
                "priority": "P4",
                "name": "守三/攻七置信度",
                "outcome": p4_outcome,
                "winning_rule_id": winning_id,
            },
            {
                "priority": "P4+",
                "name": "W11强制激活",
                "outcome": "not_evaluated",
                "signal_ids": [],
            },
            {
                "priority": "P6",
                "name": "语义记忆调权",
                "outcome": p6_outcome,
                "adjustments": adjustments,
            },
            {
                "priority": "P5",
                "name": "staging实时隔离",
                "outcome": p5_outcome,
                "excluded_rule_ids": excluded,
            },
        ]

    def resolve(self, interceptions, patterns, shalou_hits=None,
                closure_state=None, pace_channel=None, context=None,
                constancy_state=None, fast_path: bool = False):
        """Run arbitration and attach a machine-readable P1–P6 ledger."""
        self._p6_adjustments = []
        result = self._resolve_core(
            interceptions,
            patterns,
            shalou_hits=shalou_hits,
            closure_state=closure_state,
            pace_channel=pace_channel,
            context=context,
            constancy_state=constancy_state,
            fast_path=fast_path,
        )
        result.decision_chain = self._build_decision_chain(
            result,
            interceptions,
            patterns,
            shalou_hits=shalou_hits,
            constancy_state=constancy_state,
            fast_path=fast_path,
        )
        return result

    def _check_degradation(self) -> Optional[ArbitrationResult]:
        """自动降级熔断检查"""
        now = time.time()

        unresolved_timeout = [
            c for c in self.pending_conflicts
            if not c.get("resolved") and (now - c["timestamp"]) > self.timeout_seconds
        ]

        should_degrade = (
            len(unresolved_timeout) > 0
            or len(self.pending_conflicts) >= self.max_queue_size
        )

        if should_degrade:
            latest = self.pending_conflicts[-1]
            latest["resolved"] = True

            # 安全优先：选择拦截方
            safety_first = sorted(
                [latest["interception"], latest["pattern"]],
                key=lambda r: (
                    (getattr(r, 'severity', 'low') in ("high", "critical")),
                    getattr(r, 'logic_score', 0) or 0
                ),
                reverse=True
            )[0]

            return ArbitrationResult(
                decision=ResolutionType.AUTO_DEGRADED,
                winning_rule=safety_first,
                reason=f"人工兜底超时/排队超限，自动降级为block",
                degradation_type="timeout" if unresolved_timeout else "queue_full",
                requires_precedent=True
            )

        return None

    # ──────────────────────────────────────────────────
    # 人工裁决接口
    # ──────────────────────────────────────────────────

    def human_resolve(self, conflict_index: int, chosen_rule) -> ArbitrationResult:
        """人工裁决接口"""
        if conflict_index < len(self.pending_conflicts):
            self.pending_conflicts[conflict_index]["resolved"] = True
            return ArbitrationResult(
                decision=ResolutionType.ALLOW,
                winning_rule=chosen_rule,
                reason="人工裁决已通过"
            )
        return ArbitrationResult(
            decision=ResolutionType.ESCALATE,
            winning_rule=None,
            reason="未找到对应冲突，请联系用户确认"
        )
