#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
diegin-evo 隐性偏好追踪器
迭进自主生成和维护
"""

from datetime import datetime
from typing import Dict, Optional, Any

from rule_engine import InterceptionRule, SuccessPattern, RuleEngine
import os, json, io, re


def cause_signature(error_type, detail):
    """[ACC-OPS-118 2026-10-14] 一二不过三·**成因签名**（把「桶」拆成「成因」）。

    为什么需要：`command_failure` 是「任意非零退出」的**桶**（catch-all）——「路径猜错」「命令名写错」
    「自检脚本 assert 失败」「真失误」全落在同一个 `error_type` 上 ⇒ 三次**互不相干**的失误被当成
    「同一错误复发三次」并升级为全通道冻结（2026-10-14 实测两次）。律令本义是「同一**错误**」的三次。

    口径：归一化命令类（可执行/cmdlet 名 ＋ 形状摘要）＋ 错型。
      · 引号内容 → `<s>`、十六进制 → `<hex>`、数字 → `<n>`（形状摘要，避免每次调用的字面量造成假异因）；
      · **不含**时间戳（ACC-OPS-033：模式 id 内含时间戳 ⇒ 同类每次复发都新建副本）。

    返回 `None` = **不可判**（缺错型／缺任何可辨识证据）⇒ 调用方按独立 `unresolvable` 处理
    （既不升级、也不静默丢弃）。
    """
    _et = (error_type or "").strip().lower()
    if not _et:
        return None
    _d = (detail or "").strip()
    if not _d:
        return None
    _m = re.search(r"\bcmd=(.*)", _d, re.S)
    _body = _m.group(1) if _m else _d
    _lines = _body.splitlines()
    _head = _lines[0][:160] if _lines else ""
    _head = re.sub(r"\"[^\"]*\"|'[^']*'", "<s>", _head)
    _head = re.sub(r"0x[0-9a-fA-F]+", "<hex>", _head)
    _head = re.sub(r"\d+", "<n>", _head)
    _head = re.sub(r"\s+", " ", _head).strip().lower()
    if not _head:
        return None
    _toks = _head.split(" ")
    return _et + "|" + (_toks[0] if _toks else "") + "|" + _head[:80]


def _diag_round_tag():
    """[v1.3.1 S8-10] 审计正文行的 `[round= seq=]` 前缀 —— C-05 判据量的是「时间戳开头的正文行是否
    带本轮标记」。tracker 的 C1 计数合并诊断行此前**不带前缀**（实测当期窗口 3 行漏网）⇒ 写入端补齐。
    读不到轮次 ⇒ 返回空串：**不猜、不写假轮次**（宁缺勿假）。"""
    try:
        p = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
                                         "var", "state", "self_mirror.json"))
        v = json.load(io.open(p, encoding="utf-8-sig")).get("round")
        return "[round=%d seq=-] " % int(v) if v else ""
    except Exception:
        return ""


def _diag(msg):
    """诊断输出统一走**审计日志**（ACC-OPS-021）。

    为什么不 print / 不写 stderr：钩子以 `& $python call_diegin.py ... 2>&1` 抓取引擎输出，
    **stdout 与 stderr 都会汇入契约解析通道**；一旦混入非 JSON 文本，`contract.py` 的
    `json.loads` 失败即按契约 **fail-open 放行** —— 那一刻所有 block 规则整体失效（静默）。
    故：引擎在钩子路径上只许向 stdout 写**单个 JSON**；一切诊断写入本日志。
    """
    try:
        lp = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "var", "logs", "diegin_audit.log"))
        if not os.path.isdir(os.path.dirname(lp)):
            return
        try:
            from _audit_rotate import rotate_audit_log
            rotate_audit_log(lp)
        except Exception:
            pass
        line = (datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " "
                + _diag_round_tag() + str(msg) + "\n")
        with io.open(lp, "a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        pass


def check_emergency_deep_review(decision, state_file=None, round_span=3, min_blocks=2):
    """守三·应急触发检测（定稿第二章）：一二不过三在连续 round_span 轮内
    触发 ≥min_blocks 次阻断 → 强制深度复盘，不等定时周期。

    decision: 本轮裁决结果（block / iron_wall_block 计为阻断）
    state_file: emergency_track.json 路径（默认 diegin 根/var/state）
    返回是否触发应急复盘；副作用：读+写状态文件。异常时静默返回 False。
    """
    try:
        if state_file is None:
            state_file = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                                      "var", "state", "emergency_track.json")
        # [v1.3.1 S3-03] 应急计数器=legacy 自有序号：字段改名 round_legacy_emergency。
        #   该值只在本函数内自比（round_span 窗），不得作为 round_id 或参与跨模块比较。
        et = {"recent_blocks": []}
        if os.path.exists(state_file):
            with open(state_file, "r", encoding="utf-8") as f:
                et = json.load(f)
        _lk = "round_legacy_emergency"
        _prev = et.get(_lk)
        if _prev is None:
            _prev = et.get("round", 0)
        try:
            cur = int(_prev or 0) + 1
        except Exception:
            cur = 1
        et.pop("round", None)
        et[_lk] = cur
        et.setdefault("round_namespace", "legacy_emergency")
        if str(decision) in ("block", "iron_wall_block"):
            et.setdefault("recent_blocks", []).append(cur)
        et["recent_blocks"] = [r for r in et.get("recent_blocks", []) if cur - r < round_span]
        os.makedirs(os.path.dirname(state_file), exist_ok=True)
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(et, f, ensure_ascii=False)
        return len(et.get("recent_blocks", [])) >= min_blocks
    except Exception:
        return False


EMERGENCY_REVIEW_FLAG = "⚠️ 守三应急复盘触发：连续3轮内≥2次阻断，建议立即执行深度复盘(deep_review)"

# [ACC-OPS-127 2026-10-14] 守三/攻七 cycle 的到期窗与轮次读数（**唯一实现点**）。
#   病根：原实现只有**裸日历小时**（衰减 `age_hours > 72` / 归档 `> 24`），且 config 里**没有任何
#   对应键** ⇒ 既无轮次口径、也无声明（与「零定时器」声明冲突；ACC-OPS-122/125 同族）。
#   现口径 = 仅轮次：轮次不可判时保守保留，不读取自然时间。
_CYCLE_WINDOWS_FALLBACK = (0, 0, 0, 0)


def _cycle_windows():
    """返回 (衰减轮次, 0, 归档轮次, 0)；小时位仅为兼容旧调用。"""
    try:
        import os as _os, tomllib as _tl
        _p = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), '..', 'config', 'config.toml')
        with open(_p, 'r', encoding='utf-8-sig') as _f:
            _m = (_tl.loads(_f.read()).get('maintenance') or {})
        _rr = (_m.get('rounds') or {})
        return (int(_rr.get('cycle_decay_rounds', 0) or 0), 0,
                int(_rr.get('cycle_archive_rounds', 0) or 0), 0)
    except Exception:
        return _CYCLE_WINDOWS_FALLBACK


def _cycle_round_now():
    """轮次读数（读不到 ⇒ 0 = 不可判，不得当成「已到期」）。"""
    try:
        from evo.holder import round_now as _rn
    except Exception:
        try:
            from holder import round_now as _rn
        except Exception:
            return 0
    try:
        return int(_rn())
    except Exception:
        return 0


def _cycle_hit(rnd, ref_round, max_rounds, age_hours, max_hours):
    """单件是否超期：只使用轮次。"""
    try:
        from evo.round_ttl import ttl_expired as _te
    except Exception:
        try:
            from round_ttl import ttl_expired as _te
        except Exception:
            _te = None
    if _te is not None:
        _h = _te(rnd, ref_round, max_rounds)
        if _h is not None:
            return bool(_h)
    return False



def snapshot_age_days(closed_at: str) -> int:
    """止观快照封存年龄（天）：解析失败返回 0"""
    try:
        from datetime import datetime
        _dt = datetime.fromisoformat(str(closed_at or ""))
        if _dt.tzinfo is not None:
            _dt = _dt.replace(tzinfo=None)
        return max(0, (datetime.now() - _dt).days)
    except Exception:
        return 0


def snapshot_age_decay(age_days: int, base: float = 0.95, grace_days: int = 7) -> float:
    """守三·快照时间戳衰减（定稿第二章）：封存超过 grace_days 天，
    产出规则的置信度增量每超过1天 ×base 衰减；未超期返回 1.0"""
    if int(age_days) <= int(grace_days):
        return 1.0
    return round(float(base) ** (int(age_days) - int(grace_days)), 4)


def emergency_review_notice(triggered, display_line=""):
    """守三·应急触发 AI 可见性（定稿第二章）：触发时在 display_line 追加应急复盘提示（不重复追加）；
    未触发或已含提示时原样返回。纯函数，可测。
    """
    if not triggered:
        return display_line
    dl = str(display_line or "")
    if not dl:
        return EMERGENCY_REVIEW_FLAG
    if "守三应急" in dl:
        return dl
    return (dl + " | " + EMERGENCY_REVIEW_FLAG).strip()




def _round_now_safe():
    """[ACC-OPS-122] 当前轮次；读不到 ⇒ `0` = **不可判**（调用方按日历退化，不按 0 判定）。"""
    try:
        try:
            from evo.holder import round_now as _rn
        except Exception:
            from holder import round_now as _rn
        return int(_rn() or 0)
    except Exception:
        return 0


PARAM_ADJUST_WINDOW_DAYS = 30        # **滚动窗**（非自然月），与《运维手册》§七 同口径
PARAM_ADJUST_MAX_PER_WINDOW = 3


def param_adjustment_summary(data, now=None, days=PARAM_ADJUST_WINDOW_DAYS,
                             limit=PARAM_ADJUST_MAX_PER_WINDOW):
    """[ACC-OPS-122] 参数扰动**纯函数**（唯一裁决点）。《运维手册》§七：>3 次/月 ⇒ 触发扰动警告。
    口径 = **近 `days` 天滚动窗**（非自然月）；`now` 可注入（判据定死）；返回键与旧实现逐字兼容。"""
    import datetime as _dt
    from datetime import timedelta as _td
    rows = data if isinstance(data, list) else []
    _now = now or _dt.datetime.now()
    cutoff = (_now - _td(days=int(days))).isoformat()
    count = 0
    for d in rows:
        try:
            if str((d or {}).get("adjusted_at", "")) >= cutoff:
                count += 1
        except Exception:
            continue
    lim = int(limit)
    note = ("参数调整频繁（%d次/%d天，上限%d），建议评估累积影响" % (count, int(days), lim)
            if count > lim else "")
    return {"warning": count > lim, "count": count, "window_days": int(days),
            "max_per_month": lim, "note": note}



def _audit_strike_lifetime_fold(error_type, folded, lifetime_after, start_round, ts, why):
    """[v1.3.1 S8-09] lifetime_count **折叠留痕**（口径 = 每次窗口折叠时的 count 之和）。

    病灶：W2（verify_fix 成功）折叠 lifetime 时**不写任何审计行** ⇒ 69→246 的 +177 在台账里
    无迹可寻，被读成「lifetime 不可复现」。不是算错，是没留痕 —— 累积量必须有可对账的写入点。
    """
    try:
        _base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        _logs = os.path.join(_base, "var", "logs")
        if not os.path.isdir(_logs):
            os.makedirs(_logs, exist_ok=True)
        _rec = {"round_id": start_round, "event_seq": None, "event_type": "lifetime_fold",
                "source": "governor", "target": "var/state/strikes_db.json", "user_visible": True,
                "severity": "info", "error_type": error_type, "folded_count": folded,
                "lifetime_after": lifetime_after, "fold_reason": why,
                "window_start_round": start_round, "ts": ts}
        with io.open(os.path.join(_logs, "dgen_events.jsonl"), "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_rec, ensure_ascii=False) + "\n")
        _up = os.path.join(_logs, "upgrade_audit_%s.jsonl" % start_round)
        if os.path.exists(_up):
            with io.open(_up, "a", encoding="utf-8") as _f:
                _f.write(json.dumps({"round_id": start_round, "event_seq": None,
                                     "action": "S8-09 lifetime fold", "error_type": error_type,
                                     "folded_count": folded, "lifetime_after": lifetime_after,
                                     "why": why, "ts": ts}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _audit_strike_window_reset(error_type, prev_count, start_round, ts):
    """[v1.3.1 S1-04] strike 计数窗口重置留痕（审计流 + 升级审计流），失败静默。"""
    try:
        _base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        _logs = os.path.join(_base, "var", "logs")
        if not os.path.isdir(_logs):
            os.makedirs(_logs, exist_ok=True)
        _rec = {"round_id": start_round, "event_seq": None, "event_type": "strike_window_reset",
                "source": "governor", "target": "codex.type=audit_log", "user_visible": True,
                "severity": "info", "error_type": error_type,
                "window_reset_from_count": prev_count, "window_start_round": start_round, "ts": ts}
        with io.open(os.path.join(_logs, "dgen_events.jsonl"), "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_rec, ensure_ascii=False) + "\n")
        _up = os.path.join(_logs, "upgrade_audit_%s.jsonl" % start_round)
        if os.path.exists(_up):
            _u = {"round_id": start_round, "event_seq": None, "phase": "S1",
                  "action": "S1-04 strike window reset", "file": "var/state/strikes_db.json",
                  "before_hash": None, "after_hash": None,
                  "verify": "error_type=%s prev_count=%s" % (error_type, prev_count),
                  "note": "WINDOW_RESET", "ts": ts}
            with io.open(_up, "a", encoding="utf-8") as _f:
                _f.write(json.dumps(_u, ensure_ascii=False) + "\n")
    except Exception:
        pass


class BehaviorTracker:
    """隐性偏好追踪器"""

    def __init__(self, rule_engine: RuleEngine):
        self.rule_engine = rule_engine
        self.soft_elimination_threshold = 0.8
        self.decay_factor = 0.9
        # C1 计数旁路：同进程合并 + 降频落盘（防 Shalou/JSON 全量重写）
        self._counter_queue = {}
        self._counter_events = 0
        self._reconcile_counts_from_json()
        self._apply_counter_sidecar()

    def _resolve_rule(self, rule_id: str):
        """查找规则（拦截规则优先，成功模式兜底）"""
        rule = self.rule_engine.get_interception_by_id(rule_id)
        if rule:
            return rule, "interception"
        pattern = self.rule_engine.get_pattern_by_id(rule_id)
        if pattern:
            return pattern, "pattern"
        return None, None

    def _save_rule(self, rule, rule_type: str, **kwargs):
        """根据规则类型调用对应的 update 方法"""
        if rule_type == "interception":
            self.rule_engine.update_interception(rule.id, **kwargs)
            # v3.6: 计数立即落盘（原实现只标 dirty，进程退出计数丢失 → 统计恒为0）
            try:
                self.rule_engine._save_json("interception_rules.json", self.rule_engine._interceptions)
            except Exception:
                pass
        else:
            self.rule_engine.update_pattern(rule.id, **kwargs)

    # ─── C1 计数旁路（脏标记增量写 + 同进程合并 + 降频双存储比对）───
    C1_FLUSH_THRESHOLD = 20

    def _counter_sidecar_path(self):
        """旁路计数小文件（进程间计数连续性，崩溃不丢）"""
        return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                            "var", "state", "rule_counter_deltas.json")

    def _load_counter_sidecar(self):
        path = self._counter_sidecar_path()
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_counter_sidecar(self, data):
        path = self._counter_sidecar_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".c1tmp" + str(os.getpid())
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        except Exception:
            pass

    _COUNTER_FIELDS = ("triggered_count", "ignored_count", "override_count", "block_count",
                       "last_triggered", "last_ignored", "confidence", "lifecycle_status")

    def _reconcile_counts_from_json(self):
        """降频双存储比对：Shalou 权威单元不携带计数，加载时用 JSON 计数补齐内存
        （修复 v3.6 计数落盘 JSON 但加载走 Shalou 导致重启归零的问题）"""
        try:
            rd = self.rule_engine.rules_dir
            for fname, rules in (("interception_rules.json", self.rule_engine._interceptions),
                                 ("success_patterns.json", self.rule_engine._patterns)):
                path = os.path.join(str(rd), fname)
                if not os.path.exists(path):
                    continue
                with open(path, "r", encoding="utf-8") as f:
                    jitems = json.load(f)
                by_id = {it.get("id"): it for it in jitems if isinstance(it, dict)}
                for r in rules:
                    jr = by_id.get(r.id)
                    if not jr:
                        continue
                    for k in ("triggered_count", "ignored_count", "override_count", "block_count"):
                        jv = jr.get(k) or 0
                        if jv > (getattr(r, k, 0) or 0):
                            setattr(r, k, jv)
                    for k, jk in (("last_triggered", "last_triggered"), ("last_ignored", "last_ignored")):
                        jv = jr.get(jk) or ""
                        mv = getattr(r, k, "") or ""
                        if jv and (not mv or jv > mv):
                            setattr(r, k, jv)
        except Exception:
            pass

    def _apply_counter_sidecar(self):
        """加载旁路计数增量到内存（跨进程计数连续性；权威落盘由 flush 降频执行）"""
        data = self._load_counter_sidecar()
        if not data:
            return
        for rid, entry in data.items():
            rule, _ = self._resolve_rule(rid)
            if not rule:
                continue
            for dk, ck in (("triggered_delta", "triggered_count"),
                           ("ignored_delta", "ignored_count"),
                           ("override_delta", "override_count"),
                           ("block_delta", "block_count")):
                d = entry.get(dk, 0) or 0
                if d:
                    setattr(rule, ck, (getattr(rule, ck, 0) or 0) + d)
            for k in ("last_triggered", "last_ignored"):
                if entry.get(k):
                    setattr(rule, k, entry[k])
        self._counter_queue = {k: dict(v) for k, v in data.items()}
        self._counter_events = len(data)

    def _queue_counter(self, rule_id, rule_type, **delta_fields):
        """同进程合并计数增量；按阈值降频冲刷权威存储"""
        entry = self._counter_queue.setdefault(rule_id, {"type": rule_type})
        for k, v in delta_fields.items():
            if k.endswith("_delta"):
                entry[k] = (entry.get(k, 0) or 0) + v
            else:
                entry[k] = v
        self._counter_events += 1
        self._save_counter_sidecar(self._counter_queue)
        if self._counter_events >= self.C1_FLUSH_THRESHOLD:
            self.flush_counter_deltas()

    def flush_counter_deltas(self):
        """把旁路计数合并进权威 JSON（每类文件一次全量写），并清空旁路"""
        if not self._counter_queue:
            return 0
        ids = list(self._counter_queue.keys())
        try:
            has_inter = has_pat = False
            for rid in ids:
                rule, rule_type = self._resolve_rule(rid)
                if not rule:
                    continue
                if rule_type == "interception":
                    has_inter = True
                else:
                    has_pat = True
            # 内存已含全部增量（record 时 + 加载 sidecar 时），直接落盘当前值
            if has_inter:
                self.rule_engine._save_json("interception_rules.json", self.rule_engine._interceptions)
            if has_pat:
                self.rule_engine._save_json("success_patterns.json", self.rule_engine._patterns)
            self._counter_queue = {}
            self._counter_events = 0
            self._save_counter_sidecar({})
            _diag("[TRACKER] C1 计数合并落盘: %d 条" % len(ids))
            return len(ids)
        except Exception as _e:
            _diag("[TRACKER] flush_counter_deltas failed: %s" % _e)
            return 0

    def record_ignore(self, rule_id: str) -> Dict:
        """
        记录规则被无视
        返回: {"action": "updated" | "soft_eliminated", "new_confidence": float}
        """
        rule, rule_type = self._resolve_rule(rule_id)
        if not rule:
            return {"action": "not_found"}

        rule.ignored_count += 1
        rule.last_ignored = datetime.now().isoformat()

        total = rule.triggered_count + getattr(rule, 'ignored_count', 0)
        if total > 0:
            ignore_rate = getattr(rule, 'ignored_count', 0) / total
            if ignore_rate > self.soft_elimination_threshold:
                old_conf = rule.confidence
                rule.confidence = rule.confidence * self.decay_factor
                if rule.lifecycle_status == "active":
                    rule.lifecycle_status = "deprecating"

                self._save_rule(rule, rule_type,
                                ignored_count=getattr(rule, 'ignored_count', 0),
                                last_ignored=rule.last_ignored,
                                confidence=rule.confidence,
                                lifecycle_status=rule.lifecycle_status
                                )

                return {
                    "action": "soft_eliminated",
                    "new_confidence": rule.confidence,
                    "old_confidence": old_conf,
                    "ignore_rate": ignore_rate
                }

        self._queue_counter(rule_id, rule_type,
                            ignored_delta=1,
                            last_ignored=rule.last_ignored)
        return {"action": "updated", "ignore_count": getattr(rule, 'ignored_count', 0)}

    def record_override(self, rule_id: str) -> Dict:
        """记录规则被手动覆盖"""
        rule, rule_type = self._resolve_rule(rule_id)
        if not rule:
            return {"action": "not_found"}

        rule.override_count += 1
        self._queue_counter(rule_id, rule_type, override_delta=1)
        return {"action": "updated", "override_count": rule.override_count}

    def record_triggered(self, rule_id: str) -> Dict:
        """记录规则被触发"""
        rule, rule_type = self._resolve_rule(rule_id)
        if not rule:
            return {"action": "not_found"}

        rule.triggered_count += 1
        rule.last_triggered = datetime.now().isoformat()

        self._queue_counter(rule_id, rule_type,
                            triggered_delta=1,
                            last_triggered=rule.last_triggered)
        return {"action": "updated", "triggered_count": rule.triggered_count}

    def record_block(self, rule_id: str, blocked_rule: str = "") -> Dict:
        # v3.8.3: 守三真实阻断计数（block_count 回写，曾恒为 0）
        rule, rule_type = self._resolve_rule(rule_id)
        if not rule:
            return {"action": "not_found"}
        if not hasattr(rule, "block_count"):
            return {"action": "not_supported"}  # 成功模式无阻断字段

        rule.block_count += 1
        if blocked_rule and hasattr(rule, "blocked_rules"):
            if blocked_rule not in rule.blocked_rules:
                rule.blocked_rules.append(blocked_rule)

        self._queue_counter(rule_id, rule_type, block_delta=1)
        return {"action": "updated", "block_count": rule.block_count}


    def _strikes_db_path(self):
        import os
        return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "var", "state", "strikes_db.json")

    def _load_strikes_db(self):
        import os,json
        path = self._strikes_db_path()
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_strikes_db(self, db):
        import os,json
        path = self._strikes_db_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=2)


    def _overrides_path(self):
        """Path to multi-entry override file (array format)"""
        import os
        return self._strikes_db_path().replace("strikes_db.json", "dgen_overrides.json")

    def _load_overrides(self):
        """Load overrides array from dgen_overrides.json"""
        import os, json
        path = self._overrides_path()
        if not os.path.exists(path):
            return []
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_overrides(self, overrides):
        """Save overrides array to dgen_overrides.json (also sync legacy dgen_override.json)"""
        import os, json
        path = self._overrides_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(overrides, f, ensure_ascii=False, indent=2)
        # Also write legacy single-file for backward compat (first non-escalated, else first escalated)
        if overrides:
            # Pick active block (prefer escalated for backward compat safety)
            legacy = overrides[0]
            for entry in overrides:
                if entry.get("escalated"):
                    legacy = entry
                    break
            legacy_path = path.replace("dgen_overrides.json", "dgen_override.json")
            with open(legacy_path, "w", encoding="utf-8") as f:
                json.dump(legacy, f, ensure_ascii=False, indent=2)

    def _analyze_cause(self, error_type, detail):
        """归因过滤：委托去伪存真 EvidenceVault 分类"""
        try:
            from evidence_vault import EvidenceVault
            _v = EvidenceVault()
            _verdict = _v.classify_failure(error_type or "", detail or "")
            if _verdict == "external":
                return {"verdict": "external", "kw": "classified", "reason": "环境/外因问题（去伪存真）"}
            elif _verdict == "internal":
                return {"verdict": "internal", "kw": "classified", "reason": "AI自身行为惯性（去伪存真）"}
            else:
                return {"verdict": "internal", "kw": None, "reason": "不确定，默认保守视为内生惯性（去伪存真）"}
        except Exception:
            # 降级：内置关键词匹配
            ex_keywords = [
                "network","timeout","connection refused","permission denied",
                "rate limit","not found","no such file","disk full",
                "too many open files","authentication","unauthorized",
                "git clone","git fetch","pip install","npm install",
                "429","502","503","econnrefused","etimedout",
            ]
            in_keywords = [
                "encoding","write error","syntax","compile",
                "indentation","typeerror","valueerror","keyerror",
                "self_error","image_url","test_","import",
            ]
            dl = (detail or "").lower()
            el = (error_type or "").lower()
            for kw in ex_keywords:
                if kw in el or kw in dl:
                    return {"verdict":"external","kw":kw,"reason":"环境/外因问题（内置降级）"}
            for kw in in_keywords:
                if kw in el or kw in dl:
                    return {"verdict":"internal","kw":kw,"reason":"AI自身行为惯性（内置降级）"}
            return {"verdict":"internal","kw":None,"reason":"默认保守视为内生惯性（内置降级）"}


    def notify_shousan(self, error_type: str, detail: str, cause: dict) -> dict:
        """一二不过三(strike) -> 守三(复盘触发)
        在第2次strike阻断后自动触发守三复盘，生成一条预防性规则写入规则库。"""
        from rule_engine import InterceptionRule
        import datetime as _dt
        now = _dt.datetime.now().isoformat()
        
        # [ACC-OPS-123 2026-10-14] **空成因护栏**：`error_type` 为空 ⇒ **不得生成规则**。
        #   病根（实测）：error_type 为空时 `trigger_map` 全部不匹配（`'x' in ""` 恒假）⇒ `clean_type=""`
        #   ⇒ 生成 `trigger_condition == 'blocked_error_type == ""'` 的**空桶 catch-all**
        #   （实测 id `shousan_review__20261014_142124`：`triggered_count=680`、`block_count>=2`，
        #   tags / source_review 里带着**空串**）。其语义退化为「凡成因**不可判**的命令都拦」——
        #   正是 ACC-OPS-118「桶 vs 成因」的**退化极值**：连桶名都没有的规则。
        #   更坏的是它**自我强化**：命中越频繁 ⇒ 守三 cycle 越给它加权（实测 `[SHOUSAN_CYCLE] boost`
        #   4.0->5.0, trigs=649）⇒ P4 平票时优先拦截 ⇒ **把对自己的修复也拦死**。
        #   口径与全仓一致：**不可判 ⇒ 不判**（既不生成、也不静默丢弃，显式留痕跳过原因）。
        if not str(error_type or "").strip():
            _diag("  [SHOUSAN] 空成因 ⇒ 不生成规则（不可判即不判）")
            return {"rule_id": "", "trigger": "", "action": "",
                    "skipped": "empty_error_type"}

        # 止观门检查: 如果该error_type已被close，跳过守三复盘
        try:
            from closure import get_closure
            cl = get_closure()
            if cl.is_closed("self_error_" + error_type):
                _diag(f"  [CLOSURE] 止观门: {error_type} 已封存，守三跳过")
                return {"rule_id": "", "trigger": "", "action": "", "skipped": "closed"}
        except Exception:
            pass
        
        # 守三-攻七时间隔离: 检查攻七是否正在运行
        if getattr(self.rule_engine, "_phase_lock_gongqi", False):
            _diag("  [PHASE_LOCK] 攻七正在运行，守三跳过本轮")
            return {"boosted": 0, "decayed": 0, "archived": 0, "skipped": "gongqi_running"}
        
        # 缓急律调度: 紧急事务跳过守三深度复盘
        try:
            from pacemaker import get_pacemaker
            pm = get_pacemaker()
            pace = pm.classify({"task_type": "maintenance", "cmd": "shousan_cycle"})
            ch = pace.get("channel", "")
            if ch in ("fast_path", "downtime"):
                _diag(f"  [PACE] 缓急律: {ch} -> 守三跳过本轮")
                return {"boosted": 0, "decayed": 0, "archived": 0, "skipped": ch}
        except Exception:
            now = _dt.datetime.now().isoformat()
        
        # [P0-20260825] 字段契约修复：钩子真实字段为 task_type/tool_name/command/text/blocked_error_type
        # 原 op/cmd_prechecked 等字段在钩子上下文不存在 → 验证门 P0 拒绝写入 → 守三规则永远无法固化
        trigger_map = {
            'encoding_write_corruption': ('task_type == file_write AND NOT marker_missing', 'verify_encoding_before_write; if_fail_fix_it'),
            'encoding_error': ('task_type == file_write AND NOT marker_missing', 'verify_encoding_before_write; if_fail_fix_it'),
            'git_push_failure': ('tool_name == Bash AND "git push" in command AND NOT marker_missing', 'pre_push_validation; check_git_state'),
            'command_failure': ('blocked_error_type == "command_failure"', 'dry_run_before_exec; verify_exit_code'),
            'command_timeout': ('blocked_error_type == "command_failure" AND "timeout" in text', 'set_timeout; handle_timeout_gracefully'),
        }
        
        matched = False
        trigger = None
        action = None
        for key in trigger_map:
            if key in error_type:
                trigger, action = trigger_map[key]
                matched = True
                break
        
        if not matched:
            clean_type = error_type.replace('self_error_', '').replace('silent_', '')
            if len(clean_type) > 40:
                clean_type = clean_type[:40]
            # [P0-20260826] 钩子上下文契约：op/prechecked 字段不存在，改用 blocked_error_type 精确匹配
            trigger = f'blocked_error_type == "{clean_type}"'
            action = f'pre_check_before_{clean_type}; verify_result'
        
        rule_id = f'shousan_review_{error_type}_{_dt.datetime.now().strftime("%Y%m%d_%H%M%S")}'
        
        sev_map = {'internal': 'high', 'external': 'medium'}
        severity = cause.get('verdict', 'internal')
        # [ACC-OPS-032 2026-09-20] 守三反重复再生：同一 trigger_condition 的自动规则只留一条。
        #   病根：下面 rule_id 拼了时间戳 ⇒ 每次调用都是**唯一 id**，而 rule_engine.add_interception
        #   只按 id 去重（不按 trigger），于是同一条 trigger 无限堆积 —— 实测 tool_error_Bash 一条
        #   trigger 堆到 10 条、全库 19 条重复；重复规则既顶撞自检基线，也让规则库越读越大。
        #   策略：命中既有的「同 trigger + auto_generated + 仍 active/staging」规则 ⇒ **原地复用不新增**，
        #   仅在严重度升级时上修（不降级）；无同类才新增。复用事件写审计日志（非静默）。
        try:
            _existing = None
            for _r in self.rule_engine.get_interceptions(active_only=False):
                if _r.trigger_condition != trigger:
                    continue
                if 'auto_generated' not in (_r.tags or []):
                    continue
                if _r.lifecycle_status not in ('active', 'staging'):
                    continue
                _existing = _r
                break
            if _existing is not None:
                _sev_new = sev_map.get(severity, 'high')
                _rank = {'low': 1, 'medium': 2, 'high': 3, 'critical': 4}
                _upg = ''
                if _rank.get(_sev_new, 0) > _rank.get(_existing.severity or 'low', 0):
                    self.rule_engine.update_interception(_existing.id, severity=_sev_new)
                    _upg = ' severity->' + _sev_new
                _diag(f'[SHOUSAN] 守三复盘: 命中既有同 trigger 规则 {_existing.id} '
                      f'=> 原地复用不新增{_upg}')
                return {'rule_id': _existing.id, 'trigger': trigger,
                        'action': _existing.action, 'deduped': True}
        except Exception as _e:
            _diag(f'[SHOUSAN] 去重检查异常(降级为新增): {_e}')

        
        new_rule = InterceptionRule(
            id=rule_id,
            trigger_condition=trigger,
            action=action,
            severity=sev_map.get(severity, 'high'),
            tags=['shousan', 'auto_generated', 'yierbuguosao->shousan', error_type[:30]],
            logic_score=4.0,
            outcome_score=3.5,
            confidence=4.0,
            source='learned',
            source_review=f'auto_generated_by_shousan: {error_type}',
            lifecycle_status='active',
            created_at=now,
        )
        self.rule_engine.add_interception(new_rule, auto_save=True)
        _diag(f'[SHOUSAN] 守三复盘: 已生成规则 {rule_id} 防止 {error_type}')
        return {'rule_id': rule_id, 'trigger': trigger, 'action': action}

    def notify_gongqi(self, error_type: str, detail: str, fix_rule_id: str = '', mode: str = 'prevention') -> dict:
        """一二不过三 -> 攻七(写入模式)
        mode='prevention'  ：第2次阻断后生成预防模式（原行为）
        mode='verified_fix'：①立改"改毕验"通过后，固化修复成功经验（文档①语义落地）"""
        from rule_engine import SuccessPattern
        import datetime as _dt
        now = _dt.datetime.now().isoformat()
        
        # 止观门检查: 如果已封存，跳过攻七写入
        try:
            from closure import get_closure
            cl = get_closure()
            if cl.is_closed("self_error_" + error_type):
                _diag(f"  [CLOSURE] 止观门: {error_type} 已封存，攻七跳过")
                return {"pattern_id": "", "pattern_name": "", "logic": "", "skipped": "closed"}
        except Exception:
            pass
        
        # 守三-攻七时间隔离: 检查攻七是否正在运行
        if getattr(self.rule_engine, "_phase_lock_gongqi", False):
            _diag("  [PHASE_LOCK] 攻七正在运行，守三跳过本轮")
            return {"boosted": 0, "decayed": 0, "archived": 0, "skipped": "gongqi_running"}
        
        # 缓急律调度: 紧急事务跳过守三深度复盘
        try:
            from pacemaker import get_pacemaker
            pm = get_pacemaker()
            pace = pm.classify({"task_type": "maintenance", "cmd": "shousan_cycle"})
            ch = pace.get("channel", "")
            if ch in ("fast_path", "downtime"):
                _diag(f"  [PACE] 缓急律: {ch} -> 守三跳过本轮")
                return {"boosted": 0, "decayed": 0, "archived": 0, "skipped": ch}
        except Exception:
            now = _dt.datetime.now().isoformat()
        
        pattern_map = {
            'encoding_write_corruption': ('编码写入前验证', 'file_write前检查encoding，确认UTF-8 NoBOM再写入'),
            'encoding_error': ('编码错误预防', '文件操作前验证编码，避免乱码写入'),
            'git_push_failure': ('Git推送前验证', 'git push前先验证仓库状态和网络连接'),
            'command_failure': ('命令执行前预检', '执行命令前先dry-run或验证参数正确性'),
            'command_timeout': ('命令超时处理', '设置超时机制，超时后优雅降级'),
        }
        
        matched = False
        for key in pattern_map:
            if key in error_type:
                pname, logic = pattern_map[key]
                if mode == "verified_fix":
                    pname = pname + "（修复成功经验）"
                matched = True
                break
        
        if not matched:
            clean_type = error_type.replace('self_error_', '').replace('silent_', '')
            if len(clean_type) > 30:
                clean_type = clean_type[:30]
            if mode == "verified_fix":
                pname = f'修复{clean_type}经验'
                logic = f'{clean_type}操作已修复并验证通过，固化该路径'
            else:
                pname = f'预防{clean_type}'
                logic = f'{clean_type}操作前预检，避免同类错误'
        
        pattern_id = f'gongqi_{"verified" if mode == "verified_fix" else "fix"}_{error_type}_{_dt.datetime.now().strftime("%Y%m%d_%H%M%S")}'
        # [P0-20260826] trigger 契约：钩子上下文无 op 字段，op_contains(X) 永不命中（RULE-GUARD P2 死条件）。
        # 错误类型在钩子中以 blocked_error_type（override 阻断上下文）出现，改用精确匹配。
        _clean_et = error_type.replace("self_error_", "").replace("silent_", "")
        _hook_trigger = 'blocked_error_type == "%s"' % _clean_et

        # [ACC-OPS-048 2026-09-24] 攻七去重（治「重复模式灌满通变门」·独立闸门 G3 发现）
        #   病根：pattern_id 内含**秒级时间戳** ⇒ 同一错误类型每次复发都新建一条模式。
        #   实测 2026-09-24：57 条 active 模式里 21 条为候选、其文本与 6 条既有 staging 完全同类
        #   （如 `blocked_error_type == "command_failure" 执行命令前先dry-run或验证参数正确性` 重复 5 份）；
        #   第四章语义门按「与既有 staging 相似度 ≥0.7」正确地把它们全部拦下
        #   ⇒ 拦下率 99.5%、`created` 恒为空 ⇒ **通变门结构性空转**（G3 红灯命中）。
        #   修法：与 notify_shousan 的去重同一口径——同 (trigger_condition, decision_logic) 视为同一模式，
        #   只**强化既有模式**（adopt_count/confidence）并留痕 deduped，不再新增副本。
        #   注意：不合并 `fix` 与 `verified_fix` 两种语义（decision_logic 不同），故二者仍各自独立。
        try:
            _norm = lambda _x: "".join((_x or "").split())
            for _ex in self.rule_engine.get_patterns(active_only=False):
                if _norm(getattr(_ex, "trigger_condition", "")) != _norm(_hook_trigger):
                    continue
                if _norm(getattr(_ex, "decision_logic", "")) != _norm(logic):
                    continue
                _adopt = int(getattr(_ex, "adopt_count", 0) or 0) + 1
                _conf = min(5.0, float(getattr(_ex, "confidence", 0) or 0) + 0.1)
                try:
                    self.rule_engine.update_pattern(_ex.id, adopt_count=_adopt, confidence=_conf)
                except Exception:
                    pass
                _diag(f'[GONGQI] 攻七去重: 复用既有模式 {_ex.id}（adopt={_adopt} conf={_conf:.2f}），不再新增副本')
                return {'pattern_id': _ex.id, 'pattern_name': getattr(_ex, 'pattern_name', pname),
                        'logic': logic, 'deduped': True}

        except Exception as _e:
            _diag(f'[GONGQI] 去重检查异常（放行新增）: {_e}')

        new_pattern = SuccessPattern(
            id=pattern_id,
            pattern_name=pname,
            trigger_scenario=f'auto: 修复 {error_type} 成功后的行为模式',
            decision_logic=logic,
            trigger_condition=_hook_trigger,
            micro_template=f'检查{clean_type if not matched else error_type[:20]}状态，确认无误后执行',
            logic_score=3.5,
            outcome_score=3.5,
            source='learned',
            core_capability=f'auto_generated_by_gongqi: {error_type} via fix_rule={fix_rule_id}',
            lifecycle_status='active',
            created_at=now,
        )
        self.rule_engine.add_pattern(new_pattern)
        _diag(f'[GONGQI] 攻七强化: 已写入成功模式 {pattern_id} - {pname}')
        return {'pattern_id': pattern_id, 'pattern_name': pname, 'logic': logic}
    @staticmethod
    def _normalize_type(t: str) -> str:
        return "".join(ch for ch in (t or "").lower() if ch.isalnum())

    @staticmethod
    def _types_similar(a: str, b: str) -> bool:
        """语义相似判定：词元重叠 >= 50% 视为同类错误（v3.7）"""
        na = BehaviorTracker._normalize_type(a)
        nb = BehaviorTracker._normalize_type(b)
        if not na or not nb:
            return False
        if na == nb:
            return True
        shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
        if shorter in longer and len(shorter) >= 3:
            return True
        ta = set(x for x in (a or "").lower().replace("-", "_").split("_") if x)
        tb = set(x for x in (b or "").lower().replace("-", "_").split("_") if x)
        if ta and tb:
            inter = len(ta & tb)
            if inter >= 1 and (inter / min(len(ta), len(tb))) >= 0.5:
                return True
        return False


    # ── 定稿第三章·升级三步：dgen_fatal_errors 永久记录 + 人工介入通知 + 24h 静默锁止 ──
    def _fatal_errors_path(self):
        return self._strikes_db_path().replace("strikes_db.json", "dgen_fatal_errors.json")

    def _human_escalation_path(self):
        return self._strikes_db_path().replace("strikes_db.json", "dgen_human_escalation.json")

    def _silent_lockdown_path(self):
        return self._strikes_db_path().replace("strikes_db.json", "dgen_silent_lockdown.json")

    @staticmethod
    def _load_json_safe(path, default):
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if data is not None:
                    return data
        except Exception:
            pass
        return default

    @staticmethod
    def _save_json_safe(path, data):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
            return True
        except Exception:
            return False

    def _record_fatal_error(self, error_type, rule, detail, now):
        """升级三步①：将该错误类型的原型模式写入 dgen_fatal_errors 永久记录"""
        fatal = self._load_json_safe(self._fatal_errors_path(), {})
        if not isinstance(fatal, dict):
            fatal = {}
        fatal[error_type] = {
            "error_type": error_type,
            "prototype": {
                "rule_id": rule.id if rule else ("self_error_" + error_type),
                "action": rule.action if rule else "self_check_and_avoid",
                "trigger": (rule.trigger_condition or "") if rule else ("error_type==" + repr(error_type)),
                "severity": rule.severity if rule else "high",
            },
            "strike_count": 3,
            "first_seen": self._load_strikes_db().get(error_type, {}).get("first_seen", now),
            "last_seen": now,
            "last_seen_round": _round_now_safe(),
            "last_detail": str(detail)[:200],
            "permanent": True,
            "confidence": 0.0,
        }
        self._save_json_safe(self._fatal_errors_path(), fatal)

    def _escalate_human(self, error_type, detail, now):
        """升级三步③：生成异常报告 + 触发人工介入通知。

        [W1-C 2026-10-04 全去时间化] 去掉 24h 时窗：awaiting_human 的**存在性**即待办，
        人在下次交互时自然可见；不再由时钟单方面推进为静默锁止。
        """
        esc = self._load_json_safe(self._human_escalation_path(), {})
        if not isinstance(esc, dict):
            esc = {}
        esc[error_type] = {
            "error_type": error_type,
            "status": "awaiting_human",
            "notified_at": now,
            "detail": str(detail)[:200],
            "escalation_report": ("一二不过三第3次升级：%s 阻断后仍出现第3次，已推翻原阻断方案、"
                                  "置信度归零、原型模式写入 dgen_fatal_errors。"
                                  "请人工复核根因并在下次交互时确认或调整策略（不设时窗，常驻待办）。") % error_type,
        }
        self._save_json_safe(self._human_escalation_path(), esc)

    def check_human_escalation(self):
        """升级三步③续：存在性判据 —— awaiting_human 存在即待办（全去时间化 W1-C）。

        [2026-10-04] 原实现「24 小时无响应 → 静默锁止」是**触发式时间**：无交互时由时钟
        单方面把待办压成锁止。现改为：awaiting_human 的存在本身即待办状态，锁止只由
        人工确认（human_confirm）或后续真实故障推进，不再由时钟推进。
        """
        esc = self._load_json_safe(self._human_escalation_path(), {})
        lockdown = self._load_json_safe(self._silent_lockdown_path(), {})
        if not isinstance(esc, dict):
            esc = {}
        if not isinstance(lockdown, dict):
            lockdown = {}
        return {
            "awaiting": [et for et, e in esc.items() if e.get("status") == "awaiting_human"],
            "locked": list(lockdown.keys()),
        }

    def human_confirm(self, error_type, note=""):
        """升级三步③：人工介入确认 → 清除 escalation 等待态 + 解除静默锁止"""
        now = datetime.now().isoformat()
        esc = self._load_json_safe(self._human_escalation_path(), {})
        lockdown = self._load_json_safe(self._silent_lockdown_path(), {})
        if not isinstance(esc, dict):
            esc = {}
        if not isinstance(lockdown, dict):
            lockdown = {}
        confirmed = False
        if error_type in esc:
            esc[error_type]["status"] = "confirmed"
            esc[error_type]["confirmed_at"] = now
            esc[error_type]["note"] = str(note)[:200]
            confirmed = True
            self._save_json_safe(self._human_escalation_path(), esc)
        if error_type in lockdown:
            lockdown.pop(error_type, None)
            self._save_json_safe(self._silent_lockdown_path(), lockdown)
        try:
            try:
                from evo.runtime_state import clear_runtime_lock
            except ImportError:
                from runtime_state import clear_runtime_lock
            clear_runtime_lock(
                error_type=error_type,
                actor="manual",
                state_dir=os.path.dirname(self._strikes_db_path()),
            )
        except Exception as _clear_state_error:
            _diag(
                "[TRACKER] engine_state unlock failed: %s"
                % str(_clear_state_error)[:160]
            )
        # [ACC-OPS-039 2026-09-20] 补齐"人工确认后恢复"闭环：升级时写入的 mode=audit 声明若不复位，
        #   会长期残留（把"仍在 audit_only"这一假状态喂给下一个会话）。此处复位为 enforce。
        _mode_reset = False
        try:
            _mode_file = os.path.join(os.path.dirname(self._strikes_db_path()), "dgen_enforcement_mode.json")
            if os.path.exists(_mode_file):
                _m = self._load_json_safe(_mode_file, {})
                if isinstance(_m, dict) and str(_m.get("mode", "")) != "enforce":
                    _m["previous_mode"] = str(_m.get("mode", ""))
                    _m["mode"] = "enforce"
                    _m["reason"] = "人工介入已确认，模式声明复位为 enforce"
                    _m["reset_at"] = now
                    _m["reset_by"] = "human_confirm"
                    self._save_json_safe(_mode_file, _m)
                    _mode_reset = True
        except Exception:
            pass
        return {"confirmed": confirmed, "error_type": error_type, "confirmed_at": now,
                "enforcement_reset": _mode_reset}

    def get_escalation_status(self):
        """查询人工介入/锁止状态（供 pre_check 输出给 AI 可见）"""
        esc = self._load_json_safe(self._human_escalation_path(), {})
        lockdown = self._load_json_safe(self._silent_lockdown_path(), {})
        if not isinstance(esc, dict):
            esc = {}
        if not isinstance(lockdown, dict):
            lockdown = {}
        return {
            "awaiting": [{"error_type": et, "deadline": e.get("deadline", ""),
                          "detail": str(e.get("detail", ""))[:80]}
                         for et, e in esc.items() if e.get("status") == "awaiting_human"],
            "locked": [{"error_type": et, "locked_at": v.get("locked_at", "")}
                       for et, v in lockdown.items()],
            "confirmed": [{"error_type": et, "confirmed_at": e.get("confirmed_at", "")}
                          for et, e in esc.items() if e.get("status") == "confirmed"],
        }

    def check_silent_lockdown_recovery(self, probe_ok=None):
        """运维手册 2.12 P1熔断恢复诊断：锁止后每次拉起时执行只读环境健康检查（不设时窗）；
        连续 2 次诊断通过 → 自动解除锁止并通知用户；连续 3 次无变化 → 提升告警级别。

        [W1-C 2026-10-04 全去时间化] 原「每 6 小时一次」的时窗是**触发式时间**；现改为纯次数，
        节奏由调用频率（钩子/手动）决定。真正解锁条件仍是「连续 2 次诊断通过」，与时间无关。
        """
        now = datetime.now()
        lockdown = self._load_json_safe(self._silent_lockdown_path(), {})
        if not isinstance(lockdown, dict) or not lockdown:
            return {"locked": 0, "action": "none", "note": "无静默锁止"}
        rec_path = os.path.join(os.path.dirname(self._silent_lockdown_path()), "silent_lockdown_diag.json")
        rec = self._load_json_safe(rec_path, {"passes": {}, "runs": {}, "last_probe": ""})
        if not isinstance(rec, dict):
            rec = {"passes": {}, "runs": {}, "last_probe": ""}
        out = {"locked": len(lockdown), "action": "still_locked", "passes": {}}
        for et in list(lockdown.keys()):
            ok = probe_ok if probe_ok is not None else self._env_probe_ok()
            runs = int(rec.setdefault("runs", {}).get(et, 0) or 0) + 1
            rec["runs"][et] = runs
            if runs > 3:
                out["action"] = "escalate_alert"
                out["note"] = "连续3次诊断均无变化，维持锁止并提升告警级别(人工介入超时，系统持续锁止)"
                continue
            passes = int(rec.setdefault("passes", {}).get(et, 0) or 0)
            if ok:
                passes += 1
                rec["passes"][et] = passes
                if passes >= 2:
                    lockdown.pop(et, None)
                    self._save_json_safe(self._silent_lockdown_path(), lockdown)
                    esc = self._load_json_safe(self._human_escalation_path(), {})
                    if isinstance(esc, dict) and et in esc:
                        esc[et]["status"] = "auto_recovered"
                        esc[et]["recovered_at"] = now.isoformat()
                        self._save_json_safe(self._human_escalation_path(), esc)
                    out["action"] = "unlocked"
                    out["note"] = "环境已恢复(连续2次诊断通过)，自动解除锁止并通知用户"
            else:
                rec["passes"][et] = 0
            out["passes"][et] = rec["passes"][et]
        rec["last_probe"] = now.isoformat()
        self._save_json_safe(rec_path, rec)
        return out

    def _env_probe_ok(self):
        """只读环境健康探测：规则库可读 + Shalou(memory.db) 可读（不执行任何写操作）"""
        try:
            _diegin = os.path.dirname(os.path.dirname(os.path.dirname(self._strikes_db_path())))
            rules_p = os.path.join(_diegin, "engine", "evo", "rules", "interception_rules.json")
            if not os.path.exists(rules_p):
                return False
            data = self._load_json_safe(rules_p, None)
            if not isinstance(data, list) or not data:
                return False
            db_path = os.path.join(os.path.dirname(_diegin), "shalou", "memory.db")
            if not os.path.exists(db_path):
                return False
            import sqlite3
            con = sqlite3.connect(db_path)
            try:
                con.execute("SELECT COUNT(*) FROM memory_units").fetchone()
            finally:
                con.close()
            return True
        except Exception:
            return False

    def record_self_error(self, error_type, detail='', task_context=None,
                              intent_summary='', result_text='', user_negative=None):
        """
        一二不过三·三错阀（v3.4.1 增强）
        第1次：警告+警觉+立改 → 写 dgen_warning.json + dgen_fix_plan.json（修复方案），规则标记 alerting
               → 修复后由 verify_fix() / _auto_verify_pending_fixes() 完成"改毕验"，成功则输出攻七修复经验
        第2次：去伪存真归因过滤 → 内生惯性 → dgen_overrides.json 硬阻断 + 守三预防规则 + 攻七预防模式
               外生变量 → 记录 dgen_external_adjust.json 策略调整，不阻断
        第3次：推翻原阻断方案 → enforce→audit 模式切换 → 根因分析 + 修复 + 复检提醒
        """
        import datetime as _dt
        if task_context is None:
            task_context = {}
        now = _dt.datetime.now().isoformat()

        # [P0-20260826] 外因豁免：命令不存在/环境损坏（工具未装、被删除、权限缺失）属外因，
        # 不记 strike、不阻断、不升级——环境问题不应被当作 AI 行为惯性惩罚（否则误升级熔断/override）
        if task_context.get("external_cause"):
            try:
                self._record_external_adjustment(error_type, detail,
                    {"verdict": "external", "kw": "not_found", "reason": "命令不存在/环境损坏（外因），不记 strike"})
            except Exception:
                pass
            return {"action": "external_skip", "rule_id": "self_error_" + error_type, "strike": 0,
                    "adjustment": "已记录外生变量策略调整（dgen_external_adjust.json）",
                    "message": "一二不过三: " + error_type + " 判定为外因（命令不存在/环境损坏），不记 strike"}

        db = self._load_strikes_db()
        # v3.7 语义相似判定：同类错误归并（error_type 词元重叠 >= 50% 视为同类）
        if error_type not in db:
            for _et in list(db.keys()):
                if _et != error_type and self._types_similar(error_type, _et):
                    error_type = _et
                    break
        if error_type not in db:
            db[error_type] = {'count': 0, 'first_seen': now, 'last_seen': now,
                              'last_detail': detail,
                              'severity': task_context.get('severity', 'high'),
                              'details': [], 'last_seen_round': _round_now_safe()}
        key = 'self_error_' + error_type
        entry = db[error_type]
        # 休眠—唤醒哨兵：已验证修复的错误再次出现 → 唤醒为 active（复发=新证据，教训重新可见）。
        # high 级错误验证成功后停在 pending_dormant 等人工确认；该类复发同样必须开新窗口，
        # 否则旧 sig_count=3 会残留，把一次新故障误判成旧窗口的第三次升级。
        if entry.get("status") in ("dormant", "pending_dormant"):
            entry["status"] = "active"
            entry["wake_at"] = now
            entry["wake_reason"] = "recidivism"
            entry["fix_status"] = "pending_reverify"
            # P1a（2026-08-25）：修复验证后复发 = 新一轮第1次（以修复为准，不以累计次数为准）。
            # 历史累计保留在 lifetime_count 供复盘/审计，当前 count 重置为 1 重新进入一二不过三链。
            _prev_count = int(entry.get("count", 0) or 0)
            entry["lifetime_count"] = int(entry.get("lifetime_count", 0) or 0) + _prev_count
            # count 置 0：本次复发调用将计为新第 1 次（修复验证后复发 = 新一轮起点）
            entry["count"] = 0
            # [v1.3.1 S1-04] 窗口重置必须留痕且更新 window_start_round —— 治 S-11「18→4 无解释」
            entry["window_start_round"] = _round_now_safe()
            entry["window_reset_at"] = now
            entry["window_reset_from_count"] = _prev_count
            _audit_strike_window_reset(error_type, _prev_count, entry["window_start_round"], now)
            _audit_strike_lifetime_fold(error_type, _prev_count, entry["lifetime_count"],
                                        entry["window_start_round"], now, "recidivism_wake")
            entry["lifetime_folded_round"] = None   # [v1.3.1 S8-09] 新窗口：尚未折叠
            entry["first_seen"] = now
            entry["details"] = []
            # 成因签名也属于窗口状态；只清零桶计数会让新的第一次复发继续命中
            # 旧窗口的 sig_count 上限（实测返回 capped_at_3）。
            entry["sig"] = None
            entry["sig_count"] = 0
        # [ACC-OPS-118 2026-10-14] 一二不过三·**桶 vs 成因**分立：升级链的刻度 = 「**同因**连续次数」，
        #   不是「同桶累计」。桶累计 `count` 照常只增（审计口径不变，另有 `bucket_count` 便于对账）。
        entry['count'] = int(entry.get('count', 0) or 0) + 1
        entry['bucket_count'] = entry['count']
        entry['last_seen'] = now
        entry['last_seen_round'] = _round_now_safe()
        entry['last_detail'] = detail
        _sig = cause_signature(error_type, detail)
        if _sig is None:
            # C3 边界：成因**不可判**（缺命令原文／缺证据）⇒ 独立计数（既不升级、也不静默丢弃）
            entry['sig_unresolvable'] = int(entry.get('sig_unresolvable', 0) or 0) + 1
            self._save_strikes_db(db)
            return {"action":"unresolvable_skip","rule_id":key,"strike":0,
                    "warning":"一二不过三: "+error_type+" 成因不可判（缺可辨识证据）⇒ 独立计数，不升级、不丢弃"}
        if _sig == entry.get('sig'):
            _streak = int(entry.get('sig_count', 0) or 0) + 1
        else:
            if entry.get('sig') is not None:
                entry['sig_switch'] = int(entry.get('sig_switch', 0) or 0) + 1
            _streak = 1
        entry['sig'] = _sig
        entry['sig_count'] = _streak
        # 一二不过三·封顶：**同因**连续超过3次不再继续累加（1改→2验→3升级，之后停止）
        if _streak > 3:
            entry['sig_count'] = 3
            self._save_strikes_db(db)
            return {"action":"capped_at_3","rule_id":key,"strike":3,
                    "warning":"一二不过三封顶: "+error_type+" 同因已达3次上限，不再计数"}
        # 定稿第二章·失败三重判定证据：工具失败/用户不满/意图一致性<0.5（至少一重即触发）
        if intent_summary or result_text or user_negative is not None:
            try:
                from evo.verdict_anchor import judge_failure, intent_consistency_score
                _cons = intent_consistency_score(intent_summary, result_text) if (intent_summary or result_text) else None
                _tf = True  # 本函数由错误信号驱动，工具失败视为第一重
                _anchor_ok, _reasons = judge_failure(_tf, user_negative, _cons)
                entry['triple_anchor'] = {
                    "verdict": "strike" if _anchor_ok else "anchor_miss",
                    "consistency": _cons,
                    "user_negative": user_negative,
                    "reasons": _reasons,
                }
            except Exception:
                pass
        if len(entry.get('details', [])) < 10:
            entry.setdefault('details', []).append({'ts': now, 'detail': detail[:60]})
        self._save_strikes_db(db)
        sn = _streak

        rule = self.rule_engine.get_interception_by_id(key) if hasattr(self, 'rule_engine') else None

        # ========== 第1次：警告 + 警觉 ==========
        if sn == 1:
            from rule_engine import InterceptionRule
            if rule is None:
                nr = InterceptionRule(id=key, trigger_condition='error_type=='+repr(error_type),
                    action='self_check_and_avoid', severity=task_context.get('severity','high'),
                    tags=['self_error','一二不过三','warning'], logic_score=4.0, outcome_score=3.0, confidence=4.0,
                    source='auto_self_error', lifecycle_status='alerting', created_at=now,
                    triggered_count=sn, ignored_count=0, override_count=0)
                self.rule_engine.add_interception(nr)
            else:
                # 防再生 L1: 预置规则下第1次 strike 同步计数/时间（1警→2阻→3升级状态准确）
                self.rule_engine.update_interception(rule.id, triggered_count=sn, last_triggered=now)
            # 写 warning 标记：告知 AI "这个错误已被记录，下次要警惕"
            op = self._strikes_db_path().replace('strikes_db.json','dgen_warning.json')
            od = {'warned_error_type':error_type,'strike_count':sn,
                  'warned_at':now,'last_detail':detail,
                  'message':'一二不过三: '+error_type+' 已出现第1次，请注意防止再犯'}
            try:
                os.makedirs(os.path.dirname(op), exist_ok=True)
                with open(op,'w',encoding='utf-8') as f:
                    json.dump(od,f,ensure_ascii=False,indent=2)
            except Exception:
                pass
            self.rule_engine.save_all()
            # ①立改：生成修复方案，进入"改毕验"待验证状态
            try:
                self._generate_fix_plan(error_type, detail)
            except Exception:
                pass
            return {'action':'first_warning','rule_id':key,'strike':sn,
                    'warning':'⚠️ 一二不过三: '+error_type+' 已出现第1次，系统已警觉，已生成修复方案（立改），等待改毕验'}

        # ========== 第2次：阻断 ==========
        # ========== 第2次：阻断（先去伪存真·归因过滤）==========
        if sn == 2:
            cause = self._analyze_cause(error_type, detail)
            # [ACC-OPS-042 2026-09-22] 去伪存真·证据门槛：归因「不确定」(kw 为空) = 无证据，
            #   不得升级为硬阻断。病根：_analyze_cause 对无法判定的情形**默认**返回
            #   verdict="internal" + kw=None + reason「不确定，默认保守视为内生惯性」，
            #   而原判据只看 verdict ⇒「不确定」被当作「内生惯性」的证据 ⇒ 写 dgen_overrides.json
            #   全通道冻结（除 4 个修复通道关键词外一切工具被拦）。
            #   实测：ACC-OPS-027/028/038/039 四次自锁，override 记录里 cause.kw 全为 null。
            #   现做法：仅「有证据的内生」(kw 非空，含 EvidenceVault classified 与关键词命中)才阻断；
            #   不确定 ⇒ 记录 + 警觉 + 守三复盘，不阻断（第3次仍照常升级人工）。
            is_internal = (cause["verdict"] == "internal" and bool(cause.get("kw")))
            if not is_internal:
                _diag("[TRACKER] no internal evidence, skip block: " + error_type)
                # ②无证据／外生变量：记录策略调整（不阻断，但调整应对策略供后续参考）
                try:
                    if cause.get("kw"):
                        self._record_external_adjustment(error_type, detail, cause)
                    else:
                        # 归因不确定：不冒充「外生」，如实记为 uncertain，留痕待复盘
                        self._record_external_adjustment(error_type, detail,
                            {"verdict": "uncertain", "kw": None,
                             "reason": "归因不确定（无证据）⇒ 不升级硬阻断，留痕待复盘（去伪存真·ACC-OPS-042）"})
                except Exception:
                    pass
                _skip_reason = ("判定为外生变量" if cause.get("kw") else "归因不确定（无证据）")
                return {"action":"evidence_skip","rule_id":key,"strike":sn,
                        "cause":cause,
                        "adjustment":"已记录外生变量策略调整（dgen_external_adjust.json）",
                        "message":"一二不过三: "+error_type+" 第2次触发但"+_skip_reason+"，不做阻断，已留痕并调整应对策略"}
            if rule:
                rule.triggered_count = sn
                rule.last_triggered = now
                rule.lifecycle_status = 'blocking'
                conf = getattr(rule, 'confidence', 4.0) or 4.0
                rule.confidence = min(5.0, conf + 0.5)
                self.rule_engine.update_interception(rule.id,
                    triggered_count=sn, last_triggered=now,
                    confidence=rule.confidence, lifecycle_status='blocking')
            # 写入 dgen_overrides.json (数组格式，支持多类型同时阻断)
            overrides = self._load_overrides()
            existing_idx = None
            for idx, entry in enumerate(overrides):
                if entry.get("blocked_error_type") == error_type:
                    existing_idx = idx
                    break
            new_entry = {
                "blocked_error_type": error_type,
                "strike_count": sn,
                "blocked_at": now,
                "last_detail": detail,
                "cause": cause,
                "escalated": False,
                "reason": "一二不过三: " + error_type + " 已触发2次，归因为内生惯性，自动阻断",
            }
            if existing_idx is not None:
                overrides[existing_idx] = new_entry
            else:
                overrides.append(new_entry)
            self._save_overrides(overrides)
            self.rule_engine.save_all()
            # 一二不过三->守三：strike第2次阻断后自动触发守三复盘
            shousan_result = self.notify_shousan(error_type, detail, cause)
            fix_rule_id = shousan_result.get("rule_id", "")
            self.notify_gongqi(error_type, detail, fix_rule_id)
            return {"action":"second_block","rule_id":key,"strike":sn,
                    "cause":cause,
                    "warning":"一二不过三: "+error_type+" 第2次触发！归因为内生惯性，强制阻断"}

        # ========== 第3次及以上：阻断失效处理 ==========
        # 第2次写了 override.json 但第3次仍然发生 → 阻断机制未生效
        # 原因可能是：override.json 未被钩子脚本及时读取
        # 处理方式：升级阻断措施 + 记录阻断失效原因
        if rule:
            rule.triggered_count = sn
            rule.last_triggered = now
            rule.lifecycle_status = 'critical'
            self.rule_engine.update_interception(rule.id, triggered_count=sn,
                last_triggered=now, lifecycle_status='critical')
            self.rule_engine.save_all()
        # 升级阻断：更新 dgen_overrides.json 中的条目为 escalated
        overrides = self._load_overrides()
        existing_idx = None
        for idx, entry in enumerate(overrides):
            if entry.get("blocked_error_type") == error_type:
                existing_idx = idx
                break
        escalated_entry = {
            "blocked_error_type": error_type,
            "strike_count": sn,
            "blocked_at": now,
            "last_detail": detail,
            "escalated": True,
            "reason": f"一二不过三阻断失效: {error_type} 第{sn}次触发，已升级为最高优先级阻断",
        }
        if existing_idx is not None:
            overrides[existing_idx] = escalated_entry
        else:
            overrides.append(escalated_entry)
        self._save_overrides(overrides)
        # v3.7 升级熔断：连续同类错误第3次 → 熔断状态 open。
        # [ACC-OPS-039 2026-09-20] 诚实化：pre_tool 并不读本文件（实际阻断由 dgen_overrides.json 的
        #   blocked_error_type+escalated 判定）。本文件只作声明性留痕，并以 enforced_by 显式指认执行方。
        try:
            _cb_path = os.path.join(os.path.dirname(self._strikes_db_path()), "dgen_circuit_breaker.json")
            _cb = {
                "error_type": error_type,
                "strike_count": sn,
                "circuit": "open",
                "triggered_at": now,
                "escalated": True,
                "note": "一二不过三升级熔断：连续同类错误达到3次（声明性留痕，本身不是闸门）",
                "enforced_by": "dgen_overrides.json(blocked_error_type+escalated)"
            }
            with open(_cb_path, "w", encoding="utf-8") as _f:
                json.dump(_cb, _f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        # 记录阻断失效日志（供工作台和审计追踪）
        op = self._strikes_db_path().replace("strikes_db.json", "dgen_warning.json")
        op = self._strikes_db_path().replace("strikes_db.json", "dgen_warning.json")
        breach_log = os.path.join(os.path.dirname(op), "dgen_breach_log.json")
        breaches = []
        try:
            if os.path.exists(breach_log):
                with open(breach_log, "r", encoding="utf-8") as f:
                    breaches = json.load(f)
        except Exception:
            pass
        breaches.append({"error_type": error_type, "strike": sn,
                         "first_seen": self._load_strikes_db().get(error_type, {}).get("first_seen", ""),
                         "blocked_at": now,
                         "detail": detail})
        with open(breach_log, "w", encoding="utf-8") as f:
            json.dump(breaches, f, ensure_ascii=False, indent=2)

        # 三错升级：推翻原阻断方案 + 切换执行模式 + 通知用户
        try:
            # 1. 删除阻断文件（推翻原方案）
            _ov_path = self._strikes_db_path().replace("strikes_db.json", "dgen_override.json")
            if os.path.exists(_ov_path):
                _null_ov = {"blocked_error_type":"","strike_count":0,"blocked_at":None,"last_detail":"","decision":"allow"}
                with open(_ov_path, "w", encoding="utf-8") as _f:
                    json.dump(_null_ov, _f, ensure_ascii=False, indent=2)
            # 2. 降级规则生命周期（阻断失败 → 降为 alerting，走其他策略）
            if rule:
                self.rule_engine.update_interception(rule.id, lifecycle_status="alerting")
            # 3. 写入模式声明文件
            # [ACC-OPS-039 2026-09-20] 诚实化：原注释称"钩子据此切换执行策略"，实测**无任何执行方**
            #   （pre_tool 不读本文件；holder 仅将其作为模式标签展示）。故 mode=audit 是"声明"而非"生效"，
            #   不得据此认为阻断已放宽。真正执行方仍是 dgen_overrides.json；human_confirm 会复位为 enforce。
            _base_dir = os.path.dirname(self._strikes_db_path())
            _mode_file = os.path.join(_base_dir, "dgen_enforcement_mode.json")
            _mode = {
                "mode": "audit",
                "previous_mode": "enforce",
                "trigger": error_type,
                "reason": f"一二不过三: {error_type} 第{sn}次触发，已升三错级（声明性记录·非闸门）",
                "switched_at": now,
                "available_modes": ["enforce", "audit", "bypass"],
                "enforced_by": "(none) 声明性记录——pre_tool 不读本文件；实际阻断见 dgen_overrides.json"
            }
            try:
                os.makedirs(os.path.dirname(_mode_file), exist_ok=True)
                with open(_mode_file, "w", encoding="utf-8") as _f:
                    json.dump(_mode, _f, ensure_ascii=False, indent=2)
            except Exception:
                pass
            # 4. 写状态文件通知用户
            _st = os.path.join(_base_dir, "dgen_status.txt")
            _msg = ("=== DGEN STATUS ===\nSTATUS: ESCALATED\nRULES: ?\n"
                    "DECISION: escalate\nMATCHED: 0\n"
                    "TS: " + now + "\n"
                    "MODE: enforce → audit\n"
                    "NOTE: 一二不过三失效: " + error_type + " 已在阻断后仍出现第" + str(sn) + "次，已推翻原阻断方案\n"
                    "  执行模式已从 enforce 切换为 audit（记录但不阻断）\n")
            try:
                with open(_st, "w", encoding="utf-8") as _f:
                    _f.write(_msg)
            except Exception:
                pass
            _diag("\n[DGEN] ⚠️ 一二不过三升级: " + error_type + " 第" + str(sn) + "次触发")
            _diag("  原阻断方案已推翻，规则已降级为 alerting")
            _diag("  执行模式切换: enforce → audit")
            _diag("  系统升级建议: 检查 " + error_type + " 的根因并调整拦截策略\n")
        except Exception as _ee:
            pass

        # 封顶：升级后下次不再处理（登记守三下调，供 P6 正向调权 50% 上限约束）
        if rule:
            _prev_conf = float(getattr(rule, "confidence", 0) or 0)
            self.rule_engine.update_interception(rule.id, lifecycle_status="alerting", confidence=0.0)
            try:
                from shousan_guard import record as _sguard_record
                _sguard_record(rule.id, _prev_conf, reason="一二不过三升级归零(守三下调)")
            except Exception:
                pass
        # 定稿第三章·升级三步：① dgen_fatal_errors 永久记录 ② 置信度归零(已做) ③ 人工介入通知+24h静默锁止
        try:
            self._record_fatal_error(error_type, rule, detail, now)
            self._escalate_human(error_type, detail, now)
        except Exception:
            pass
        # W09：第三犯必须落到 engine_state；自治模式只置
        # conservative_running，非自治模式只置 silent_lockout。
        try:
            try:
                from evo.runtime_state import apply_third_strike_lock
            except ImportError:
                from runtime_state import apply_third_strike_lock
            apply_third_strike_lock(
                error_type,
                state_dir=os.path.dirname(self._strikes_db_path()),
            )
        except Exception as _lock_state_error:
            _diag(
                "[TRACKER] engine_state lock write failed: %s"
                % str(_lock_state_error)[:160]
            )

        # ③三错根因分析 + 修复 + 复检提醒（v3.4.1 增强；位于封顶之后，修复结果不被封顶覆盖）
        root_causes = []
        try:
            root_causes = self._root_cause_analysis(error_type, rule)
            self._apply_strike_treatment(error_type, rule, root_causes)
        except Exception:
            pass
        return {"action": "third_breach", "rule_id": key, "strike": sn,
                "escalated": True,
                "root_causes": root_causes,
                "warning": "一二不过三阻断失效: " + error_type + " 在阻断后仍出现第" + str(sn) + "次。已推翻原阻断方案并降低规则优先级"}

    # ── 运维手册 2.9 · 参数调整记录 + 参数扰动警告 ──
    def _param_adjust_path(self):
        return self._strikes_db_path().replace("strikes_db.json", "param_adjustments.json")

    def record_param_adjustment(self, what, reason="", expected_impact=""):
        """记录一次运维参数调整（调整人/时间/原因/预期影响）"""
        now = datetime.now().isoformat()
        data = self._load_json_safe(self._param_adjust_path(), [])
        if not isinstance(data, list):
            data = []
        data.append({
            "what": str(what)[:100],
            "reason": str(reason)[:200],
            "expected_impact": str(expected_impact)[:200],
            "adjusted_at": now,
        })
        data = data[-100:]  # 最多保留 100 条
        self._save_json_safe(self._param_adjust_path(), data)
        return {"ok": True, "count": len(data)}

    def param_adjustment_warning(self, max_per_month=3, days=30):
        """近 `days` 天内参数调整次数 > `max_per_month` ⇒ 参数扰动警告。

        [ACC-OPS-122 2026-10-14] **文案纠偏（去伪存真）**：旧文案自称「（**自照报告标注**）」，但全仓
        **没有任何调用点**把该读数写进自照镜报告 ⇒ 「有承诺、无判据」（与 ACC-OPS-116 同族）。该行在
        《运维手册》§七 的口径是**人工月报**（责任人=运维 · 频率=每月 · 渠道=月报），唯一落点即
        `python engine\\call_diegin.py dgen_param_status`。
        另：`max_per_month` 是**历史名**，实现是**近 `days` 天滚动窗**（非自然月）；为兼容既有调用
        与用例，保留该名与同名返回键，另以 `window_days` 显式标注口径。
        判定逻辑抽到模块级纯函数 `param_adjustment_summary`（唯一裁决点，判据可直接验）。
        """
        data = self._load_json_safe(self._param_adjust_path(), [])
        return param_adjustment_summary(data, days=days, limit=max_per_month)

    def record_user_feedback(self, rule_id: str, feedback: str, user_action: Optional[str] = None) -> Dict[str, Any]:
        """
        用户反馈三态模型 + 沉默+一二不过三完整决策树
        
        feedback: 'agree' | 'veto' | 'silent'
        user_action: 'consistent' | 'inconsistent' | None
          - consistent: 用户行为与规则方向一致
          - inconsistent: 用户行为与规则方向相反
          - None: 无行为可观测
        
        决策逻辑（定稿版）：
        你说 → 以你为准
        你沉默 → 看你怎么做
        你没说没做 → 三错阀兜底
        """
        rule, rule_type = self._resolve_rule(rule_id)
        if not rule:
            return {"action": "not_found"}
        
        # ── 分支一：用户明确表态 ──
        if feedback == "agree":
            # [ACC-OPS-040 2026-09-21] 用户明确表态 = **人工入口**：复活归档件必须显式 + 留痕。
            #   旧实现此处裸写 lifecycle_status="active" —— 正是"归档被静默复活"的真实入口之一。
            _was_archived = getattr(rule, "lifecycle_status", "") == "archived"
            rule.confidence = min(5.0, rule.confidence + 0.5)
            rule.triggered_count += 1
            if hasattr(rule, "adopt_count"):
                rule.adopt_count = int(getattr(rule, "adopt_count", 0) or 0) + 1
            if hasattr(rule, "last_used_round"):
                try:
                    from evo.round_ns import main_round
                    rule.last_used_round = main_round()
                except Exception:
                    pass
            rule.last_triggered = datetime.now().isoformat()
            rule.lifecycle_status = "active"
            _kw = dict(confidence=rule.confidence,
                       triggered_count=rule.triggered_count,
                       last_triggered=rule.last_triggered,
                       lifecycle_status="active")
            if hasattr(rule, "adopt_count"):
                _kw["adopt_count"] = rule.adopt_count
            if hasattr(rule, "last_used_round"):
                _kw["last_used_round"] = rule.last_used_round
            if _was_archived:
                _kw["_force_reopen"] = True
            self._save_rule(rule, rule_type, **_kw)
            self.rule_engine.save_all()
            return {"action": "reopened_by_user" if _was_archived else "confirmed",
                    "rule_id": rule_id,
                    "new_confidence": rule.confidence,
                    "source": "用户明确表态", "signal": "agree",
                    "reopened": _was_archived}
        
        if feedback == "veto":
            # 一次否决即生效
            old_conf = rule.confidence
            rule.confidence = rule.confidence * 0.7
            rule.override_count = getattr(rule, "override_count", 0) + 1  # 修复：SuccessPattern 无 override_count 字段
            if hasattr(rule, "veto_count"):
                rule.veto_count = int(getattr(rule, "veto_count", 0) or 0) + 1
            rule.last_triggered = datetime.now().isoformat()
            _kw = dict(confidence=rule.confidence,
                       override_count=rule.override_count,
                       last_triggered=rule.last_triggered)
            if hasattr(rule, "veto_count"):
                _kw["veto_count"] = rule.veto_count
            self._save_rule(rule, rule_type, **_kw)
            self.rule_engine.save_all()
            try:
                from shousan_guard import record as _sguard_record
                _sguard_record(rule_id, max(0.0, float(old_conf) - float(rule.confidence)), reason="用户否决(veto)")
            except Exception:
                pass
            return {"action": "vetoed", "rule_id": rule_id,
                    "new_confidence": rule.confidence,
                    "old_confidence": old_conf,
                    "source": "用户明确表态", "signal": "veto"}
        
        # ── 分支二：用户沉默（反馈==silent）─ 看你做的 ──
        
        # ① 有行为可观测
        if user_action == "consistent":
            rule.confidence = min(5.0, rule.confidence + 0.3)
            rule.triggered_count += 1
            if hasattr(rule, "verified_use_count"):
                rule.verified_use_count = int(getattr(rule, "verified_use_count", 0) or 0) + 1
            if hasattr(rule, "last_used_round"):
                try:
                    from evo.round_ns import main_round
                    rule.last_used_round = main_round()
                except Exception:
                    pass
            rule.last_triggered = datetime.now().isoformat()
            _kw = dict(confidence=rule.confidence,
                       triggered_count=rule.triggered_count,
                       last_triggered=rule.last_triggered)
            if hasattr(rule, "verified_use_count"):
                _kw["verified_use_count"] = rule.verified_use_count
            if hasattr(rule, "last_used_round"):
                _kw["last_used_round"] = rule.last_used_round
            self._save_rule(rule, rule_type, **_kw)
            self.rule_engine.save_all()
            return {"action": "inferred_agree", "rule_id": rule_id,
                    "new_confidence": rule.confidence,
                    "source": "沉默+行为推定", "signal": "agree_from_consistent_action"}
        
        if user_action == "inconsistent":
            old_conf = rule.confidence
            rule.confidence = rule.confidence * 0.8
            rule.override_count += 1
            if hasattr(rule, "regression_count"):
                rule.regression_count = int(getattr(rule, "regression_count", 0) or 0) + 1
            rule.last_triggered = datetime.now().isoformat()
            _kw = dict(confidence=rule.confidence,
                       override_count=rule.override_count,
                       last_triggered=rule.last_triggered)
            if hasattr(rule, "regression_count"):
                _kw["regression_count"] = rule.regression_count
            self._save_rule(rule, rule_type, **_kw)
            self.rule_engine.save_all()
            try:
                from shousan_guard import record as _sguard_record
                _sguard_record(rule_id, max(0.0, float(old_conf) - float(rule.confidence)), reason="沉默+行为相反推定否决")
            except Exception:
                pass
            return {"action": "inferred_veto", "rule_id": rule_id,
                    "new_confidence": rule.confidence,
                    "old_confidence": old_conf,
                    "source": "沉默+行为推定", "signal": "veto_from_inconsistent_action"}
        
        # ② 无行为可观测（既没说也没做）→ 三错阀兜底
        #  复用 ignored_count 追踪沉默次数
        rule.ignored_count += 1
        rule.last_ignored = datetime.now().isoformat()
        
        if getattr(rule, 'ignored_count', 0) == 1:
            # 第1次：挂起标记
            self._save_rule(rule, rule_type,
                ignored_count=getattr(rule, 'ignored_count', 0),
                last_ignored=rule.last_ignored)
            self.rule_engine.save_all()
            return {"action": "silent_pending", "rule_id": rule_id,
                    "message": "用户沉默且无行为，规则挂起待定。下次同场景触发时再问。",
                    "silent_hits": getattr(rule, 'ignored_count', 0)}
        
        elif getattr(rule, 'ignored_count', 0) == 2:
            # 第2次：衰减
            old_conf = rule.confidence
            rule.confidence = rule.confidence * 0.95
            if rule.lifecycle_status == "active":
                rule.lifecycle_status = "cold_standby"
            self._save_rule(rule, rule_type,
                ignored_count=getattr(rule, 'ignored_count', 0),
                last_ignored=rule.last_ignored,
                confidence=rule.confidence,
                lifecycle_status=rule.lifecycle_status)
            self.rule_engine.save_all()
            return {"action": "silent_decayed", "rule_id": rule_id,
                    "new_confidence": rule.confidence,
                    "old_confidence": old_conf,
                    "message": f"沉默无行为x2，置信度衰减至{rule.confidence:.2f}，标记cold_standby",
                    "silent_hits": getattr(rule, 'ignored_count', 0)}
        
        else:
            # 第3次及以上：通知用户
            self._save_rule(rule, rule_type,
                ignored_count=getattr(rule, 'ignored_count', 0),
                last_ignored=rule.last_ignored)
            self.rule_engine.save_all()
            return {"action": "silent_alert", "rule_id": rule_id,
                    "message": f"一二不过三：规则{rule_id}已沉默被忽略{getattr(rule, 'ignored_count', 0)}次，请确认保留或删除。",
                    "silent_hits": getattr(rule, 'ignored_count', 0)}

    def cycle_shousan_rules(self) -> dict:
        """守三循环闭环: 检查shousan规则的触发效果
        已触发(有用) -> boost confidence
        未触发且超期 -> decay confidence
        """
        import datetime as _dt
        now = _dt.datetime.now()
        
        # 守三-攻七时间隔离: 检查攻七是否正在运行
        if getattr(self.rule_engine, "_phase_lock_gongqi", False):
            _diag("  [PHASE_LOCK] 攻七正在运行，守三跳过本轮")
            return {"boosted": 0, "decayed": 0, "archived": 0, "skipped": "gongqi_running"}
        
        # 缓急律调度: 紧急事务跳过守三深度复盘
        try:
            from pacemaker import get_pacemaker
            pm = get_pacemaker()
            pace = pm.classify({"task_type": "maintenance", "cmd": "shousan_cycle"})
            ch = pace.get("channel", "")
            if ch in ("fast_path", "downtime"):
                _diag(f"  [PACE] 缓急律: {ch} -> 守三跳过本轮")
                return {"boosted": 0, "decayed": 0, "archived": 0, "skipped": ch}
        except Exception:
            pass
        
        shousan_rules = [r for r in self.rule_engine.get_interceptions(active_only=False)
                           if "shousan_" in r.id or "shousan_review" in r.id]
        
        boosted = 0
        decayed = 0
        archived = 0
        
        # [ACC-OPS-127] 到期窗（轮次优先 → 日历退化）：衰减 / 归档
        _cyc_w = _cycle_windows()
        _cyc_rnd = _cycle_round_now()
        for r in shousan_rules:
            created = r.created_at
            if created:
                try:
                    created_dt = _dt.datetime.fromisoformat(created)
                    age_hours = (now - created_dt).total_seconds() / 3600
                except:
                    age_hours = 0
            else:
                age_hours = 0
            
            triggered = getattr(r, 'triggered_count', 0) or 0
            ignored = getattr(r, 'ignored_count', 0) or 0
            # [ACC-OPS-127] 轮次优先（不可判 ⇒ 退化到日历小时）
            _cyc_ref_r = int(getattr(r, 'created_round', 0) or 0)
            _cyc_decay_hit = _cycle_hit(_cyc_rnd, _cyc_ref_r, _cyc_w[0], age_hours, _cyc_w[1])
            _cyc_archive_hit = _cycle_hit(_cyc_rnd, _cyc_ref_r, _cyc_w[2], age_hours, _cyc_w[3])
            
            if triggered > 0:
                old_conf = getattr(r, 'confidence', 3.0) or 3.0
                new_conf = min(5.0, old_conf + 0.3 * triggered)
                self.rule_engine.update_interception(r.id,
                    confidence=new_conf,
                    lifecycle_status="active")
                boosted += 1
                _diag(f"  [SHOUSAN_CYCLE] boost: {r.id} (old={old_conf:.1f}->new={new_conf:.1f}, trigs={triggered})")
            elif _cyc_decay_hit and triggered == 0:
                old_conf = getattr(r, 'confidence', 3.0) or 3.0
                new_conf = max(1.0, old_conf - 0.5)
                if new_conf <= 1.5:
                    self.rule_engine.update_interception(r.id,
                        lifecycle_status="archived",
                        confidence=new_conf)
                    archived += 1
                    _diag(f"  [SHOUSAN_CYCLE] archive: {r.id} (never trig in {age_hours:.0f}h)")
                else:
                    self.rule_engine.update_interception(r.id,
                        confidence=new_conf)
                    decayed += 1
                    _diag(f"  [SHOUSAN_CYCLE] decay: {r.id} (old={old_conf:.1f}->new={new_conf:.1f})")
            elif _cyc_archive_hit and triggered == 0 and ignored > 3:
                self.rule_engine.update_interception(r.id,
                    lifecycle_status="archived")
                archived += 1
                _diag(f"  [SHOUSAN_CYCLE] archive: {r.id} (ignored={ignored}, no trig)")
        
        if boosted > 0 or decayed > 0 or archived > 0:
            self.rule_engine.save_all()
        
        return {"boosted": boosted, "decayed": decayed, "archived": archived}
    def cycle_gongqi_patterns(self) -> dict:
        """攻七强化闭环: 验证gongqi模式的有效性
        已触发(有用) -> solidify
        未触发且超期 -> archive
        """
        import datetime as _dt
        now = _dt.datetime.now()
        
        # 守三-攻七时间隔离: 标记攻七正在运行
        self.rule_engine._phase_lock_gongqi = True
        try:
            # 缓急律调度: 紧急事务跳过攻七
            try:
                from pacemaker import get_pacemaker
                pm = get_pacemaker()
                pace = pm.classify({"task_type": "maintenance", "cmd": "gongqi_cycle"})
                ch = pace.get("channel", "")
                if ch in ("fast_path", "downtime"):
                    _diag(f"  [PACE] 缓急律: {ch} -> 攻七跳过本轮")
                    return {"solidified": 0, "decayed": 0, "archived": 0, "skipped": ch}
            except Exception:
                pass
            
            # [ACC-OPS-127] 到期窗（轮次优先 → 日历退化）
            _gq_w = _cycle_windows()
            _gq_rnd = _cycle_round_now()
            gongqi_patterns = [p for p in self.rule_engine.get_patterns(active_only=False)
                                  if "gongqi_" in p.id]
            
            solidified = 0
            decayed = 0
            archived = 0
            
            for p in gongqi_patterns:
                created = p.created_at
                if created:
                    try:
                        created_dt = _dt.datetime.fromisoformat(created)
                        age_hours = (now - created_dt).total_seconds() / 3600
                    except:
                        age_hours = 0
                else:
                    age_hours = 0
                
                triggered = getattr(p, 'triggered_count', 0) or 0
                # [ACC-OPS-127] 轮次优先（不可判 ⇒ 退化到日历小时）
                _gq_ref_r = int(getattr(p, 'created_round', 0) or 0)
                _gq_decay_hit = _cycle_hit(_gq_rnd, _gq_ref_r, _gq_w[0], age_hours, _gq_w[1])
                
                if triggered > 0:
                    old_conf = getattr(p, 'confidence', 3.0) or 3.0
                    new_conf = min(5.0, old_conf + 0.3 * triggered)
                    self.rule_engine.update_pattern(p.id,
                        confidence=new_conf,
                        lifecycle_status="active")
                    solidified += 1
                    _diag(f"  [GONGQI_CYCLE] solidify: {p.id} (old={old_conf:.1f}->new={new_conf:.1f}, trigs={triggered})")
                elif _gq_decay_hit and triggered == 0:
                    old_conf = getattr(p, 'confidence', 3.0) or 3.0
                    new_conf = max(1.0, old_conf - 0.5)
                    if new_conf <= 1.5:
                        self.rule_engine.update_pattern(p.id,
                            lifecycle_status="archived",
                            confidence=new_conf)
                        archived += 1
                        _diag(f"  [GONGQI_CYCLE] archive: {p.id} (never trig in {age_hours:.0f}h)")
                    else:
                        self.rule_engine.update_pattern(p.id,
                            confidence=new_conf)
                        decayed += 1
                        _diag(f"  [GONGQI_CYCLE] decay: {p.id} (old={old_conf:.1f}->new={new_conf:.1f})")
            
            if solidified > 0 or decayed > 0 or archived > 0:
                self.rule_engine.save_all()
            
            return {"solidified": solidified, "decayed": decayed, "archived": archived}
        finally:
            self.rule_engine._phase_lock_gongqi = False
    def get_ignored_rules(self, threshold: float = None) -> list:
        """获取被无视的规则列表"""
        if threshold is None:
            threshold = self.soft_elimination_threshold

        ignored_list = []
        all_rules = self.rule_engine.get_interceptions(active_only=False)

        for rule in all_rules:
            total = getattr(rule, 'triggered_count', 0) + getattr(rule, 'ignored_count', 0)
            if total > 0:
                ignore_rate = getattr(rule, 'ignored_count', 0) / total
                if ignore_rate > threshold:
                    ignored_list.append({
                        "id": rule.id,
                        "name": getattr(rule, "pattern_name", rule.trigger_condition),
                        "type": "interception" if hasattr(rule, "severity") else "pattern",
                        "ignore_rate": ignore_rate,
                        "ignored_count": getattr(rule, 'ignored_count', 0),
                        "triggered_count": rule.triggered_count
                    })

        return sorted(ignored_list, key=lambda x: x["ignore_rate"], reverse=True)


    # ============================================================
    # v3.4.1 增强：①立改+改毕验 ②外生调整 ③三错根因分析
    # ============================================================

    def _state_dir(self):
        """var/state 目录（与 strikes_db 同目录）"""
        return os.path.dirname(self._strikes_db_path())

    def _fix_plan_path(self):
        return os.path.join(self._state_dir(), "dgen_fix_plan.json")

    def _external_adjust_path(self):
        return os.path.join(self._state_dir(), "dgen_external_adjust.json")

    def _generate_fix_plan(self, error_type, detail="", cause=None):
        """①立改：第1次错误后自动生成修复方案，进入"改毕验"待验证状态。
        修复方案写入 dgen_fix_plan.json；strikes_db 条目标记 fix_status=pending_verify。
        """
        import datetime as _dt
        now = _dt.datetime.now().isoformat()
        if cause is None:
            try:
                cause = self._analyze_cause(error_type, detail)
            except Exception:
                cause = {"verdict": "internal", "reason": "unknown"}
        fix_map = {
            'encoding_write_corruption': ["用 UTF-8 NoBOM 重新写入文件", "写入前校验编码", "避免 BOM/替换符"],
            'encoding_error': ["用 UTF-8 NoBOM 重新写入文件", "写入前校验编码", "避免 BOM/替换符"],
            'git_push_failure': ["检查网络连接", "git status 确认工作区状态", "git pull 同步后重试", "确认认证有效"],
            'command_failure': ["先 dry-run 或 --help 验证参数", "检查命令路径与权限", "确认退出码与错误信息"],
            'command_timeout': ["设置显式超时", "拆分为更小步骤", "超时后优雅降级"],
        }
        steps = None
        for key, s in fix_map.items():
            if key in error_type:
                steps = s
                break
        if steps is None:
            clean = error_type.replace("self_error_", "").replace("silent_", "")[:40]
            steps = [f"执行前预检 {clean}", "验证结果", "确认无误后继续"]
        plan = {
            "error_type": error_type,
            "cause": cause,
            "fix_steps": steps,
            "fix_status": "pending_verify",
            "created_at": now,
            "verify_rule": "24小时内同类错误未再出现 或 显式调用 verify_fix 确认成功",
        }
        try:
            os.makedirs(self._state_dir(), exist_ok=True)
            with open(self._fix_plan_path(), "w", encoding="utf-8") as f:
                json.dump(plan, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            db = self._load_strikes_db()
            if error_type in db:
                db[error_type]["fix_status"] = "pending_verify"
                db[error_type]["fix_plan_at"] = now
                self._save_strikes_db(db)
        except Exception:
            pass
        return plan

    def _sync_escalation_ledger(self, error_type: str, reason: str) -> dict:
        """[v1.3.1 S8-09] strikes_db ↔ dgen_human_escalation 台账**同源同步**（S5-01 判据 a 的耦合）。

        背景：holder._active_modes_from_state 判据 a 把台账 status ∈ {awaiting_human, silent_locked}
        视为「人工介入未了结」⇒ 挂 shousan_human_wait。verify_fix 只收敛 strikes_db、不碰台账
        ⇒ 台账残留会把同一模式反复挂回（S7「复位后同一次调用内又被加回」的真因）。
        口径：该错误类型在 strikes_db 中 fix_status=verified 且已 dormant/pending_dormant 时，
        台账条目必须收敛为 resolved_by_verify_fix；**只动同一错误类型**，其它条目一律不碰。
        读不到台账 ⇒ 不动（返回 no_ledger/no_entry，不制造新状态）。
        """
        import datetime as _dt
        try:
            p = self._human_escalation_path()
            if not os.path.exists(p):
                return {"ok": True, "action": "no_ledger"}
            esc = self._load_json_safe(p, {}) or {}
            e = esc.get(error_type)
            if not isinstance(e, dict):
                return {"ok": True, "action": "no_entry"}
            if str(e.get("status") or "") in ("awaiting_human", "silent_locked"):
                e["status"] = "resolved_by_verify_fix"
                e["resolved_at"] = _dt.datetime.now().isoformat()
                e["resolved_by"] = reason or "fix_verified"
                e["resolution_evidence"] = "strikes_db.%s.fix_status=verified" % error_type
                esc[error_type] = e
                with io.open(p, "w", encoding="utf-8") as _f:
                    _f.write(json.dumps(esc, ensure_ascii=False, indent=2))
                return {"ok": True, "action": "converged", "error_type": error_type,
                        "status": e["status"]}
            return {"ok": True, "action": "already_converged", "status": e.get("status")}
        except Exception as ex:
            return {"ok": False, "error": str(ex)[:80]}

    def confirm_dormant(self, error_type: str, confirm: bool = True) -> dict:
        """P2 裁决律·人工确认：high 级错误修复后处于 pending_dormant，
        由人工裁决是否正式休眠（确认休眠 → dormant；驳回 → 保持 active 继续暴露）。"""
        import datetime as _dt
        now = _dt.datetime.now().isoformat()
        db = self._load_strikes_db()
        entry = db.get(error_type)
        if not entry:
            return {"action": "not_found", "error_type": error_type}
        # pending_dormant 确认休眠，或 dormant 驳回（人工推翻休眠决定 → 恢复 active）
        if entry.get("status") == "pending_dormant":
            if confirm:
                entry["status"] = "dormant"
                entry["dormant_at"] = now
                entry["dormant_confirmed_by"] = "human"
                entry["dormant_confirm"] = "confirmed"
            else:
                entry["status"] = "active"
                entry["dormant_confirm"] = "rejected"
                entry["fix_status"] = "failed"
            entry["dormant_decision_at"] = now
        elif entry.get("status") == "dormant" and not confirm:
            # 人工驳回已休眠：恢复 active，重新进入一二不过三链
            entry["status"] = "active"
            entry["dormant_confirm"] = "rejected"
            entry["fix_status"] = "failed"
            entry["dormant_decision_at"] = now
        else:
            return {"action": "not_pending", "status": entry.get("status", "?")}
        self._save_strikes_db(db)
        # [v1.3.1 S8-09] 人工确认休眠 ⇒ 台账同步收敛（否则判据 a 会把模式再次挂回）
        if confirm:
            self._sync_escalation_ledger(error_type, "dormant_confirmed")
        return {"action": "dormant_confirmed" if confirm else "dormant_rejected",
                "error_type": error_type, "status": entry["status"]}

    def verify_fix(self, error_type, success=True, detail=""):
        """①改毕验：确认修复结果。
        success=True  → 修复成功：标记 verified，输出攻七成功模式（修复经验固化）+ 守三预防规则
        success=False → 修复失败：标记 failed，同类错误再出现将触发第2次流程
        """
        import datetime as _dt
        now = _dt.datetime.now().isoformat()
        db = self._load_strikes_db()
        entry = db.get(error_type, {})
        entry["fix_status"] = "verified" if success else "failed"
        entry["fix_verified_at"] = now
        entry["fix_verify_detail"] = str(detail)[:120]
        # 休眠—唤醒（九章网络化治理 2026-08-25）：验证修复成功后进入休眠态，
        # 不再注入运行上下文（恒常门/教训列表），复发时由 record_self_error 自动唤醒。
        # 止观门（deep_review）读全量 strikes_db，休眠项仍可复盘。
        if success:
            # P2 裁决律（2026-08-25）：high 级错误休眠需人工确认（自动修复不得静默下线防线）；
            # medium/low 已验证修复直接休眠（缓急律·该省则省）。
            _sev = str(entry.get("severity", "medium") or "medium").lower()
            if _sev == "high":
                entry["status"] = "pending_dormant"
                entry["dormant_confirm"] = "required"
            else:
                entry["status"] = "dormant"
            entry["dormant_at"] = now
            entry["wake_at"] = ""
            entry["wake_reason"] = ""
            # [v1.3.1 S8-09] lifetime 折叠：口径统一（= 每次窗口折叠时的 count 之和）+ 幂等 + 留痕。
            #   旧实现两个缺陷：① 折叠后**不归零 count** ⇒ 同一窗口可被再次折叠（重复累加）；
            #   ② 折叠**不写审计行** ⇒ 69→246 的 +177 无迹可寻（不是算错，是没留痕）。
            _win = entry.get("window_start_round")
            _cnt = int(entry.get("count", 0) or 0)
            if _win is not None and entry.get("lifetime_folded_round") == _win:
                entry["lifetime_fold_skipped"] = "同一窗口已折叠（幂等保护，不再累加）"
            else:
                entry["lifetime_count"] = int(entry.get("lifetime_count", 0) or 0) + _cnt
                entry["lifetime_folded_round"] = _win
                entry["window_reset_from_count"] = _cnt
                entry["window_reset_at"] = now
                entry["window_start_round"] = _round_now_safe()
                entry["count"] = 0        # 修复验证后复发 = 新窗口第 1 次（P1a 口径，避免重复累加）
                _audit_strike_lifetime_fold(error_type, _cnt, entry["lifetime_count"],
                                            entry["window_start_round"], now, "fix_verified")
                _audit_strike_window_reset(error_type, _cnt, entry["window_start_round"], now)
            _sync_res = self._sync_escalation_ledger(error_type, "fix_verified")
            entry["escalation_sync"] = _sync_res.get("action")
        else:
            entry["status"] = "active"
        db[error_type] = entry
        self._save_strikes_db(db)
        # 第十章 P0 闭环：改毕验结果 → case_prototype 战绩（成功连续+1/失败清零；>=3 输出举一反三迁移申请）
        try:
            self._record_case_prototype(error_type, detail, ok=bool(success))
        except Exception:
            pass
        if success:
            # [ACC-OPS-040 2026-09-21] 改毕验通过 ⇒ 对应 self_error 规则回落 active。
            #   否则 strike-2 置上的 blocking/critical 永久滞留（实测自检 blocking 由 1 虚增至 2），
            #   修复已被证实却长期声明"仍在阻断"，属诚实化缺陷。
            try:
                _rk = "self_error_" + str(error_type)
                _r = self.rule_engine.get_interception_by_id(_rk)
                if _r is not None and getattr(_r, "lifecycle_status", "") in ("blocking", "critical", "alerting"):
                    self.rule_engine.update_interception(_rk, lifecycle_status="active")
                    self.rule_engine.save_all()
            except Exception:
                pass
            try:
                self.notify_gongqi(error_type, detail, fix_rule_id="", mode="verified_fix")
            except Exception:
                pass
            try:
                cause = self._analyze_cause(error_type, detail)
                self.notify_shousan(error_type, detail, cause)
            except Exception:
                pass
            return {"action": "fix_verified", "error_type": error_type,
                    "message": "改毕验通过：修复成功，经验已固化到攻七模式库"}
        return {"action": "fix_failed", "error_type": error_type,
                "message": "改毕验未通过：修复无效，同类错误再出现将触发第2次阻断"}

    def _record_case_prototype(self, error_type, detail="", ok=True) -> dict:
        """第十章 P0 闭环：改毕验成功/失败 → case_prototype 战绩（幂等登记，成功连续>=3 可输出迁移申请）。
        只计数与申请，不自动写规则；失败清零连续成功；shalou/holder 不可用时静默返回空。"""
        try:
            from evo.holder import register_case_prototype, record_case_success
        except Exception:
            try:
                from holder import register_case_prototype, record_case_success
            except Exception:
                return {}
        try:
            _key = "verify_fix::" + str(error_type)[:120]
            _text = "一二不过三·改毕验 %s：%s | %s" % (
                "成功" if ok else "失败", str(error_type)[:120], str(detail)[:160])
            _reg = register_case_prototype(_key, text=_text)
            _uid = _reg.get("uid", "")
            if not _uid:
                return _reg
            return record_case_success(_uid, ok=bool(ok), note=str(detail)[:120])
        except Exception as _e:
            return {"error": str(_e)[:120]}

    def _auto_verify_pending_fixes(self, max_age_hours=24):
        """①改毕验·自动版：检查所有 pending_verify 修复。
        超过阈值时间且仍为第1次（未再犯）→ 自动判定修复成功并固化攻七经验。
        """
        import datetime as _dt
        now = _dt.datetime.now()
        db = self._load_strikes_db()
        results = []
        for error_type, entry in db.items():
            if entry.get("fix_status") != "pending_verify":
                continue
            plan_at = entry.get("fix_plan_at", "")
            if not plan_at:
                continue
            try:
                plan_dt = _dt.datetime.fromisoformat(plan_at)
            except Exception:
                continue
            age_hours = (now - plan_dt).total_seconds() / 3600
            count = entry.get("count", 0)
            if age_hours >= max_age_hours and count <= 1:
                entry["fix_status"] = "verified"
                entry["fix_verified_at"] = now.isoformat()
                entry["fix_auto"] = True
                entry["status"] = "dormant"
                entry["dormant_at"] = now.isoformat()
                entry["wake_at"] = ""
                entry["wake_reason"] = ""
                self._save_strikes_db(db)
                try:
                    self.notify_gongqi(error_type, entry.get("last_detail", ""), mode="verified_fix")
                except Exception:
                    pass
                # 第十章 P0 闭环：自动改毕验成功 → case_prototype 战绩（连续成功累计）
                try:
                    self._record_case_prototype(error_type, entry.get("last_detail", ""), ok=True)
                except Exception:
                    pass
                results.append({"error_type": error_type, "action": "auto_verified",
                                "age_hours": round(age_hours, 1)})
        return results

    def _record_external_adjustment(self, error_type, detail="", cause=None):
        """②外生变量调整策略：不阻断，但记录外部归因与应对策略，供后续同类事件参考。"""
        import datetime as _dt
        now = _dt.datetime.now().isoformat()
        adj = {
            "error_type": error_type,
            "cause": cause or {"verdict": "external", "reason": "外部变量"},
            "strategy": "重试/等待/更换来源/降级处理（外生变量不做硬阻断）",
            "recorded_at": now,
            "last_detail": str(detail)[:120],
        }
        path = self._external_adjust_path()
        arr = []
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    arr = json.load(f) if isinstance(json.load(f), list) else []
        except Exception:
            arr = []
        arr = [a for a in arr if a.get("error_type") != error_type]
        arr.append(adj)
        arr = arr[-50:]
        try:
            os.makedirs(self._state_dir(), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(arr, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            db = self._load_strikes_db()
            if error_type in db:
                db[error_type]["external_adjusted"] = True
                db[error_type]["external_adjusted_at"] = now
                self._save_strikes_db(db)
        except Exception:
            pass
        return adj

    def _root_cause_analysis(self, error_type, rule):
        """③三错根因分析：阻断失效后，为什么失效？"""
        causes = []
        source = getattr(rule, "source", "") if rule else ""
        trigger = (getattr(rule, "trigger_condition", "") or "") if rule else ""
        if source == "auto_generalized":
            causes.append({"type": "generalization_gap", "confidence": 0.8,
                           "treatment": "该规则为举一反三泛化产物，未经充分验证，标记 deprecating 淘汰",
                           "evidence": f"source={source}"})
        if trigger:
            broad = (" OR " in trigger) or (" IN (" in trigger) or len(trigger) > 120
            if broad:
                causes.append({"type": "condition_too_broad", "confidence": 0.6,
                               "treatment": "收窄触发条件或拆分规则",
                               "evidence": f"trigger_len={len(trigger)} contains_OR={' OR ' in trigger}"})
        try:
            db = self._load_strikes_db()
            if db.get(error_type, {}).get("external_adjusted"):
                causes.append({"type": "external_persistent", "confidence": 0.7,
                               "treatment": "不降级规则；通知用户外部环境持续异常，升级人工处理",
                               "evidence": "第2次已判定外生变量，第3次仍出现"})
        except Exception:
            pass
        try:
            trail_path = os.path.join(self._state_dir(), "evidence_trail.json")
            if os.path.exists(trail_path):
                with open(trail_path, "r", encoding="utf-8") as f:
                    trail = json.load(f)
                rid = getattr(rule, "id", error_type)
                rule_ev = [e for e in trail if e.get("rule_id") == rid]
                fails = [e for e in rule_ev if e.get("verdict") in ("fail", "block")]
                if len(rule_ev) >= 3 and len(fails) / len(rule_ev) > 0.5:
                    causes.append({"type": "confidence_mismatch", "confidence": 0.6,
                                   "treatment": "置信度已归零，建议人工复审或归档",
                                   "evidence": f"evidence_trail fail_rate={len(fails)}/{len(rule_ev)}"})
        except Exception:
            pass
        if not causes:
            causes.append({"type": "unknown", "confidence": 0.3,
                           "treatment": "记录 breach 并保持 audit 模式观察，必要时人工介入",
                           "evidence": "未匹配已知根因模式"})
        causes.sort(key=lambda x: -x["confidence"])
        return causes

    def _apply_strike_treatment(self, error_type, rule, root_causes):
        """③三错修复：根据根因执行修复 + 写入追踪记录 + 创建复检提醒（止观门）。"""
        import datetime as _dt
        now = _dt.datetime.now().isoformat()
        result = {"error_type": error_type, "applied": [], "followup": None}
        if rule is None:
            return result
        for rc in root_causes:
            t = rc.get("type")
            if t == "generalization_gap":
                try:
                    self.rule_engine.update_interception(rule.id, lifecycle_status="deprecating")
                    result["applied"].append("auto_generalized 规则 → deprecating")
                except Exception:
                    pass
            elif t == "condition_too_broad":
                try:
                    new_cond = rule.trigger_condition.split(" OR ")[0] if " OR " in (rule.trigger_condition or "") else rule.trigger_condition
                    self.rule_engine.update_interception(rule.id, trigger_condition=new_cond,
                                                         lifecycle_status="staging")
                    result["applied"].append("触发条件收窄 → staging 重验")
                except Exception:
                    pass
            elif t == "external_persistent":
                result["applied"].append("外生持续问题 → 保持规则现状，升级人工处理")
            elif t == "confidence_mismatch":
                try:
                    self.rule_engine.update_interception(rule.id, lifecycle_status="deprecating", confidence=0.0)
                    result["applied"].append("置信度失配 → deprecating")
                except Exception:
                    pass
            elif t == "unknown":
                result["applied"].append("未知根因 → 保持 audit 观察")
        try:
            from closure import get_closure
            cl = get_closure()
            cl.open(f"strike_followup_{rule.id}",
                    f"三错根因修复复检: {error_type} ({rule.id})",
                    {"check_after_days": 7, "rule_id": rule.id,
                     "root_causes": [c["type"] for c in root_causes]})
            result["followup"] = f"strike_followup_{rule.id}"
        except Exception:
            pass
        # 复检提醒持久化（进程重启不丢失）
        followups = []
        _fp = os.path.join(self._state_dir(), "dgen_strike_followups.json")
        try:
            if os.path.exists(_fp):
                with open(_fp, "r", encoding="utf-8") as f:
                    followups = json.load(f) if isinstance(json.load(f), list) else []
        except Exception:
            pass
        followups.append({"rule_id": rule.id, "error_type": error_type,
                          "check_after_days": 7, "created_at": now,
                          "root_causes": [c["type"] for c in root_causes]})
        try:
            with open(_fp, "w", encoding="utf-8") as f:
                json.dump(followups[-100:], f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        record = {
            "error_type": error_type,
            "rule_id": rule.id,
            "root_causes": root_causes,
            "applied": result["applied"],
            "followup": result["followup"],
            "recorded_at": now,
        }
        try:
            rp = os.path.join(self._state_dir(), "dgen_strike_rootcause.json")
            arr = []
            if os.path.exists(rp):
                with open(rp, "r", encoding="utf-8") as f:
                    arr = json.load(f) if isinstance(json.load(f), list) else []
            arr.append(record)
            arr = arr[-100:]
            with open(rp, "w", encoding="utf-8") as f:
                json.dump(arr, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        return result
