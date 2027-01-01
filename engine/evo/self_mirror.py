# -*- coding: utf-8 -*-
"""self_mirror.py - 自照镜·方向之镜（自我审视）
回望所行 → 静照本心 → 拨云见路 → 辨繁识简 → 笃定前行
职责：收集各原则执行轨迹生成自照报告、勇气信号（半衰期×0.6）、方向校准、归档 Shalou、
     通过 P6 语义记忆静默影响下一轮裁决（不凌驾 P0-P3）
定稿依据：律令九章 第九章 自照镜·方向之镜（2026-08-12 最终定稿）
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import time
from typing import Any, Dict, List, Optional

_STATE_PATH = None


def _get_state_path() -> str:
    global _STATE_PATH
    if _STATE_PATH is None:
        _STATE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                                   "var", "state", "self_mirror.json")
    return _STATE_PATH


COURAGE_DECAY = 0.6        # 勇气信号半衰期式衰减：每轮剩余值 × 0.6
MIRROR_EVERY_ROUNDS = 10
MIRROR_MIN_INTERVAL_ROUNDS = 3
MIRROR_MIN_INTERVAL_CHECKPOINTS = 1
COURAGE_DEFAULT = 0.5      # 单次勇气信号默认强度
COURAGE_MAX = 0.8          # P6 采信上限（score≥0.8 才采信；勇气信号封顶 0.8 保证进入 P6）
WARM_START_SKIPS = 5
WARM_START_ROUNDS = 120
# [2026-09-19 ACC-OPS-024] 沙漏§6.3「轻量校准请求」消费/去重口径
#   根因：写方 shalou/flip.py::request_self_mirror_calibration(dedupe_min=30) 以**请求文件自身的 ts** 去重；
#   读方（本模块）消费时 os.remove 删掉了该文件 ⇒ 写方永远读不到旧 ts ⇒ 每轮重写请求 ⇒ 每轮触发轻量自照
#   ⇒ 2026-09-19 15:26→16:53 产出 30 份同理由报告（自照镜空转）。
#   修法：①消费改为写「已消费墓碑」（保留原 ts，写方 30 分钟去重随之恢复）；
#        ②轻量自照冷却窗口内不再产出报告（口径对齐沙漏翻转 shalou/flip.py MIN_FLIP_INTERVAL_MIN = 120 分钟）。
LIGHT_MIRROR_COOLDOWN_ROUNDS = 3


def _req_path() -> str:
    return os.path.join(os.path.dirname(_get_state_path()), "self_mirror_request.json")


def _req_fp(req: Dict[str, Any]) -> str:
    """请求指纹：source+reason 短哈希（同一理由去重/留痕用）。"""
    _s = "%s|%s" % (str(req.get("source", "") or ""), str(req.get("reason", "") or ""))
    return hashlib.sha1(_s.encode("utf-8")).hexdigest()[:12]


def _audit(event: str, **payload: Any) -> None:
    """轻量自照审计留痕（JSONL；与 holder_audit.jsonl 同风格——非静默原则）。"""
    try:
        _d = os.path.join(os.path.dirname(os.path.dirname(_get_state_path())), "logs")
        os.makedirs(_d, exist_ok=True)
        with open(os.path.join(_d, "self_mirror_audit.jsonl"), "a", encoding="utf-8") as _f:
            _f.write(json.dumps({"ts": datetime.datetime.now().isoformat(),
                                 "event": event, **payload}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _pending_dup_patterns(eng) -> int:
    """未处置的攻七重复副本数：同 (trigger_condition, decision_logic) 且**未标 auto_promoted**。

    [ACC-OPS-050] 判据对象与 `engine/diegin_pattern_dedupe.py` 完全一致 —— 该集合正是
    会被 `generalize_from_patterns` **每轮重试**、又被第四章语义门逐条拦下的那批
    （修复前实测 46 份冗余副本）。故本字段是该缺陷的**回归哨**：写入侧去重一旦失效、
    或历史残留未收口，自照镜立即产出方向信号。
    """
    try:
        _fam = {}
        for _p in eng.get_patterns(active_only=False):
            _k = ("".join(str(getattr(_p, "trigger_condition", "") or "").split()),
                  "".join(str(getattr(_p, "decision_logic", "") or "").split()))
            _fam.setdefault(_k, []).append(_p)
        _n = 0
        for _k, _mem in _fam.items():
            if len(_mem) < 2:
                continue
            _un = [p for p in _mem if not getattr(p, "auto_promoted", False)]
            if len(_un) >= 2:
                _n += len(_un) - 1
        return _n
    except Exception:
        return 0


class SelfMirror:
    """自照镜执行器"""

    def __init__(self):
        self._path = _get_state_path()
        self._state: Dict[str, Any] = {
            "courage": 0.0,
            "round": 0,
            "cold_start": None,
            "cold_start_end_round": None,
            "last_decay_round": 0,
            "last_mirror_round": 0,
            "last_mirror_checkpoint": 0,
            "last_mirror_at": "",
            "total_courage_events": 0,
            "pending_courage": 0.0,
            "pending_courage_round": 0,
            "same_dir_streak": 0,
            "consecutive_skips": 0,
            "last_dir_kind": "",
            "reports": [],
            "last_light_mirror_at": "",
            "last_light_mirror_round": 0,
            "sandglass_last_fp": "",
            "sandglass_last_report_at": "",
            "sandglass_last_report_round": 0,
            "sandglass_gated_total": 0,
            "sandglass_last_gate_fp": "",
            "sandglass_last_gate": {},
        }
        self._load()

    def _load(self) -> None:
        try:
            if os.path.exists(self._path):
                with open(self._path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    self._state.update({k: v for k, v in data.items() if k in self._state})
        except Exception:
            pass

    def _save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(self._path, "w", encoding="utf-8") as f:
                json.dump(self._state, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    # ── 轮次与衰减 ─────────────────────────────────────────
    def tick(self) -> float:
        """每轮调用：轮次+1，勇气信号 ×0.6 半衰期衰减（每轮仅一次）"""
        self._state["round"] = int(self._state.get("round", 0) or 0) + 1
        _r = self._state["round"]
        if int(self._state.get("last_decay_round", 0) or 0) < _r:
            _c = float(self._state.get("courage", 0.0) or 0.0)
            if _c > 0:
                _c = _c * COURAGE_DECAY
                self._state["courage"] = round(_c, 4)
            self._state["last_decay_round"] = _r
        self._save()
        # 主轮次是唯一权威；推进后同步命名空间登记，避免登记表在首次迁移后
        # 又停留在旧轮次，诱使后续判断使用两套读数。
        try:
            try:
                from evo.round_ns import snapshot_main as _snapshot_main
            except Exception:
                from round_ns import snapshot_main as _snapshot_main
            _snapshot_main()
        except Exception:
            pass
        return float(self._state.get("courage", 0.0) or 0.0)

    def active_courage(self) -> float:
        return float(self._state.get("courage", 0.0) or 0.0)

    def add_courage(self, amount: float = COURAGE_DEFAULT, reason: str = "", pending: bool = False) -> float:
        """勇气信号（定稿第九章）：主动冒险获得超额收益 → 记入待确认（pending），
        须在下一轮用户交互中确认方可生效；无确认自动归零。pending=False 直接生效（向后兼容）。"""
        _amt = float(amount)
        self._state["total_courage_events"] = int(self._state.get("total_courage_events", 0) or 0) + 1
        if pending:
            _pc = float(self._state.get("pending_courage", 0.0) or 0.0)
            self._state["pending_courage"] = round(min(COURAGE_MAX, _pc + _amt), 4)
            self._state["pending_courage_round"] = self._state.get("round", 0)
        else:
            _c = float(self._state.get("courage", 0.0) or 0.0)
            self._state["courage"] = round(min(COURAGE_MAX, _c + _amt), 4)
        if reason:
            self._state.setdefault("courage_log", []).append(
                {"round": self._state.get("round", 0), "amount": _amt,
                 "pending": pending, "reason": str(reason)[:200], "ts": datetime.datetime.now().isoformat()}
            )
        self._save()
        return self.active_courage()

    def confirm_courage(self, confirmed: bool, reason: str = "") -> float:
        """勇气信号外部确认（2026-09-05 定稿第九章修订）：
        必须为显性、正面的语义反馈（如"做得好/可行/采纳"）方可生效；
        单纯"未纠正/继续"视为未确认 → 自动归零，不进入 P6 调权。"""
        _pc = float(self._state.get("pending_courage", 0.0) or 0.0)
        if _pc > 0:
            if confirmed:
                _c = float(self._state.get("courage", 0.0) or 0.0)
                self._state["courage"] = round(min(COURAGE_MAX, _c + _pc), 4)
                self._state.setdefault("courage_log", []).append(
                    {"round": self._state.get("round", 0), "amount": _pc, "confirmed": True,
                     "reason": reason or "用户显性正面确认生效", "ts": datetime.datetime.now().isoformat()}
                )
            else:
                self._state.setdefault("courage_log", []).append(
                    {"round": self._state.get("round", 0), "amount": _pc, "confirmed": False,
                     "reason": reason or "未确认(无显性正面语义)，自动归零", "ts": datetime.datetime.now().isoformat()}
                )
            self._state["pending_courage"] = 0.0
            self._state["pending_courage_round"] = 0
            self._save()
        return self.active_courage()

    # ── 自照报告 ───────────────────────────────────────────
    def generate_report(self) -> Dict[str, Any]:
        """收集各原则执行轨迹（定稿第九章 互联素材）"""
        report: Dict[str, Any] = {"ts": datetime.datetime.now().isoformat(),
                                  "round": self._state.get("round", 0)}
        try:
            from evo.main import _get_engine, _get_closure_inst, _get_constancy_inst, _get_tracker
            eng = _get_engine()
            patterns = eng.get_patterns(active_only=True)
            report["攻七"] = {
                "入库模式数": len(patterns),
                "平均置信度": round(sum((getattr(p, "confidence", 0) or 0) for p in patterns) / max(1, len(patterns)), 2),
                "最高置信度": max(((getattr(p, "confidence", 0) or 0) for p in patterns), default=0),
                "待处置重复副本": _pending_dup_patterns(eng),
            }
            staging = [r for r in eng.get_interceptions(active_only=False)
                       if getattr(r, "lifecycle_status", "") == "staging"]
            _oldest_h = 0.0
            for _r in staging:
                try:
                    _ca = str(getattr(_r, "created_at", "") or "")
                    if _ca:
                        _oldest_h = max(_oldest_h, (datetime.datetime.now()
                                        - datetime.datetime.fromisoformat(_ca)).total_seconds() / 3600.0)
                except Exception:
                    pass
            # [ACC-OPS-053] 第九章互联要求看「验证通过率」；其**窗口量**是滞留时长
            report["举一反三"] = {"staging池大小": len(staging),
                                  "staging最老年龄(h)": round(_oldest_h, 1)}
            cg = _get_closure_inst()
            # [ACC-OPS-053] 窗口量：未封存开放项 + 近 24h 封存产出（完形律是否在收口）
            _open_n, _c24 = 0, 0
            try:
                _cst = cg.get_status() or {}
                _open_n = int(_cst.get("open_items", 0) or 0)
                # [W1-G 2026-10-04 全去时间化 · P2 缓办登记] 本项为**只上报量**（不作任何判据），
                #   方案 W1-G 允许「标注为只上报后缓办」；窗口化（轮次/条数）待办，不影响判定。
                _cut24 = datetime.datetime.now() - datetime.timedelta(hours=24)
                for _it in (_cst.get("recent_closed") or []):
                    try:
                        if datetime.datetime.fromisoformat(str(_it.get("closed_at"))) >= _cut24:
                            _c24 += 1
                    except Exception:
                        pass
            except Exception:
                pass
            report["止观"] = {"封存轮次数": cg.get_closed_count(),
                              "未封存项": _open_n, "近24h封存数": _c24}
            try:
                _cg = _get_constancy_inst()
                _cs = _cg.get_status()
                _tasks = getattr(_cg, "_tasks", {}) or {}
                _n = len(_tasks)
                _completed = sum(1 for t in _tasks.values() if t.get("status") == "completed")
                _abandoned = sum(1 for t in _tasks.values() if t.get("status") == "abandoned")
                _paused = sum(1 for t in _tasks.values() if t.get("status") == "paused")
                _blocked = sum(1 for t in _tasks.values() if t.get("status") == "blocked")
                _resumes = sum(int((t.get("resume_count") or 0)) for t in _tasks.values())
                _block_reports = sum(1 for t in _tasks.values() if (t.get("blocker_report") or "").strip())
                _dur_h = 0.0
                import datetime as _dtm
                for t in _tasks.values():
                    if t.get("status") == "completed" and t.get("created_at") and t.get("updated_at"):
                        try:
                            _dur_h += (_dtm.datetime.fromisoformat(t["updated_at"])
                                       - _dtm.datetime.fromisoformat(t["created_at"])).total_seconds() / 3600
                        except Exception:
                            pass
                report["持存"] = {
                    "总任务数": _n,
                    "可恢复任务数": _cs.get("recoverable", 0),
                    "完成率": round(_completed / _n, 3) if _n else 0,
                    "中断率": round((_paused + _blocked) / _n, 3) if _n else 0,
                    "恢复率": round(_resumes / _n, 3) if _n else 0,
                    "平均任务时长(h)": round(_dur_h / _completed, 2) if _completed else 0,
                    "阻塞上报次数": _block_reports,
                }
                try:
                    _tw = list(self._state.get("trend_window", []) or [])
                    _tw.append({"round": report.get("round", 0),
                                "completion": float(report["持存"].get("完成率", 0) or 0),
                                "interruption": float(report["持存"].get("中断率", 0) or 0)})
                    _tw = _tw[-10:]
                    self._state["trend_window"] = _tw
                    if len(_tw) >= 3:
                        _h = _tw[-1]
                        _f = _tw[0]
                        _span = max(1, len(_tw) - 1)
                        report["持存趋势"] = {
                            "窗口": len(_tw),
                            "完成率趋势": round((_h["completion"] - _f["completion"]) / _span, 4),
                            "中断率趋势": round((_h["interruption"] - _f["interruption"]) / _span, 4),
                            "最近完成率": _h["completion"],
                            "最近中断率": _h["interruption"],
                        }
                except Exception:
                    pass
            except Exception:
                pass
        except Exception:
            pass
        try:
            _sd = os.path.join(os.path.dirname(self._path), "strikes_db.json")
            if os.path.exists(_sd):
                with open(_sd, "r", encoding="utf-8") as f:
                    _st = json.load(f)
                if isinstance(_st, dict):
                    _entries = [v for v in _st.values() if isinstance(v, dict)]
                    _by_prefix = {}
                    for _k, _v in _st.items():
                        if isinstance(_v, dict):
                            _p = str(_k).split("_")[0]
                            _by_prefix[_p] = _by_prefix.get(_p, 0) + 1
                    # [W1-G 2026-10-04 全去时间化 · P2 缓办登记] 只上报量（不作判据）；窗口化待办。
                    # [ACC-OPS-053] 窗口量：近 7 天阻断事件（从 details[].ts 差分）。
                    #   `累计触发次数`/`lifetime_count` 只增不减 ⇒ 只上报，**不作判据**。
                    _cut = datetime.datetime.now() - datetime.timedelta(days=7)
                    _n7 = 0
                    for _e in _entries:
                        for _d in (_e.get("details") or []):
                            try:
                                if datetime.datetime.fromisoformat(str(_d.get("ts"))) >= _cut:
                                    _n7 += 1
                            except Exception:
                                pass
                    report["一二不过三"] = {
                        "阻断类型数": len(_entries),
                        "累计触发次数": sum(int(_e.get("count", 0) or 0) for _e in _entries),
                        "近7天strike数": _n7,
                        "累计复发次数": sum(int(_e.get("lifetime_count", 0) or 0) for _e in _entries),
                        "根因分布": _by_prefix,
                    }
        except Exception:
            pass
        _ov_n = 0
        try:
            _ov = os.path.join(os.path.dirname(self._path), "dgen_overrides.json")
            if os.path.exists(_ov):
                with open(_ov, "r", encoding="utf-8") as f:
                    _raw = f.read().strip()
                if _raw:
                    _od = json.loads(_raw)
                    if isinstance(_od, list):
                        _ov_n = len(_od)
                    elif isinstance(_od, dict):
                        _ov_n = sum(1 for v in _od.values() if isinstance(v, dict) and v.get("blocked_error_type"))
        except Exception:
            pass
        report["预策"] = {"升级阻断数": _ov_n,
                          "冲突裁决近似": _ov_n}  # override 条目数≈升级阻断/冲突裁决面
        try:
            _sd = os.path.join(os.path.dirname(self._path), "strikes_db.json")
            if os.path.exists(_sd):
                with open(_sd, "r", encoding="utf-8") as f:
                    _st = json.load(f)
                if isinstance(_st, dict):
                    _entries = [v for v in _st.values() if isinstance(v, dict)]
                    # [ACC-OPS-050] 两个口径修正：
                    #   ① 根因分类数原先读 `_e.get("error_type")` —— 条目里**没有**该字段
                    #      （根因在**键名**前缀上，如 `command_failure`）⇒ 恒等于 1，是坏字段；
                    #   ② `strikes_db.json` 是**只写不删的永久档案**，已结案条目
                    #      （status=dormant/pending_dormant）**不得**计入判据，否则判据恒真
                    #      （§3.23 同一陷阱：判据指向永久档案 ⇒ 标志永久置位）。
                    _act = [(_k, _v) for _k, _v in _st.items()
                            if isinstance(_v, dict)
                            and str(_v.get("status", "") or "") not in ("dormant", "pending_dormant")]
                    report["守三"] = {
                        "strike数": len(_entries),
                        "已结案数": len(_entries) - len(_act),
                        "活跃strike数": len(_act),
                        "活跃根因分类数": len({str(_k).split("_")[0] for _k, _v in _act}),
                        "根因分类数": len({str(_k).split("_")[0] for _k in _st
                                         if isinstance(_st.get(_k), dict)})}
        except Exception:
            pass
        try:
            _vt = os.path.join(os.path.dirname(self._path), "evidence_trail.json")
            if os.path.exists(_vt):
                with open(_vt, "r", encoding="utf-8") as f:
                    _tr = json.load(f)
                _dist = {}
                for _e in _tr:
                    _v = _e.get("verdict", "?")
                    _dist[_v] = _dist.get(_v, 0) + 1
                _dist50 = {}
                for _e in (_tr[-50:] if isinstance(_tr, list) else []):
                    _v = _e.get("verdict", "?")
                    _dist50[_v] = _dist50.get(_v, 0) + 1
                report["去伪存真"] = {"验证请求数": len(_tr) if isinstance(_tr, list) else 0,
                                     "近50条分布": _dist50,
                                     "验证分布": _dist,
                                     "误判/伪记录": int(_dist.get("假", 0)) + int(_dist.get("misattributed", 0))}
        except Exception:
            pass
        report["自照镜"] = {"勇气信号剩余": self.active_courage(),
                           "累计勇气事件": self._state.get("total_courage_events", 0)}
        report["资源"] = self._collect_resources()
        report["存储"] = self._collect_storage()
        report["direction_calibration"] = self._build_direction_calibration(report)
        return report

    def _collect_resources(self) -> Dict[str, Any]:
        """[ACC-OPS-055 2026-09-25] 资源读数（持行章·Token 分量）。

        第九章「互联」表未列本项，但定稿第十章（持行章）把 Token 列为主要资源；
        而此处此前**完全没有读数** ⇒ 会话涨到 8.4MB / 单轮 24 万 token 时，
        自照镜仍一无所知（实测本会话即处于该状态）。

        数据源 `var/state/token_budget_warn.json` 由 call_diegin._session_size_guard 维护，
        **每轮刷新**（`ratio` = 单轮 token / 模型实际 `model_context_window`；仅无
        token_count 时用转录 MB 兜底）。容量随模型变化，不写死 150K。
        纪律：该量是**可回落量**（新开会话即回落），故可作判据；但读不到时必须
        **如实标 unavailable**，不得回落到一个"看起来正常"的默认值 ——
        否则重演 holder._token_ratio() 返回硬编码 0.3 那类「伪造读数」（实测事故：
        ×0.25 的侧压项因此恒为常数，会话涨到 2MB 也无感）。
        """
        _out: Dict[str, Any] = {"unavailable": True}
        try:
            _p = os.path.join(os.path.dirname(self._path), "token_budget_warn.json")
            if os.path.exists(_p):
                with open(_p, "r", encoding="utf-8") as _f:
                    _d = json.load(_f)
                if isinstance(_d, dict) and _d.get("ratio") is not None:
                    _out = {"unavailable": False,
                            "ratio": float(_d.get("ratio") or 0.0),
                            "level": int(_d.get("level", 0) or 0),
                            "转录MB": float(_d.get("ratio_mb") or _d.get("mb") or 0.0),
                            "单轮token": int(_d.get("ratio_tokens") or _d.get("last_input_tokens") or 0),
                            "阈值": TOKEN_PRESSURE_RATIO,
                            "ts": str(_d.get("ratio_ts") or _d.get("ts") or "")}
        except Exception as _e:
            # 读不到时**带上原因**（诊断用）；但仍标 unavailable，不伪造读数
            _out = {"unavailable": True, "error": str(_e)[:200]}
        return _out

    def _collect_storage(self) -> Dict[str, Any]:
        """[ACC-OPS-059 2026-09-25] 存储读数（尺寸**增长**口径）。

        为什么需要：运行体实测 **32.5MB / 420 文件**，其中审计日志一族（`diegin_audit*.log`）
        占约 **22.7MB（70%）**；而此前没有任何一处把"存储"纳入判据面 ⇒
        涨与不涨、有没有可安全回落的量，全靠人偶尔 `ls` 一眼（P2-5 长期悬空）。

        **只读承诺**：被测量（`var/logs` / `var/state` / `shalou/memory.db`）一律**只读**；
        本方法唯一的写入是 `var/state/storage_size_history.json` —— 那是**测量值自身的遥测环**
        （与 `token_budget_warn.json` 同类），不是被测量的数据。

        为什么必须落历史：只报"总量"是**单调量**，不能作阈值（越过后永不回落 = 恒真）；
        「近 7 天净增」是**差分窗口量**，分级/清理后自然回落，才是可判据的量。
        历史跨度不足 ⇒ 标 `增长可得=False` 并**不出信号**（对齐 G1 密度的「收敛中」口径，
        防"没数据即报警"的恒红）。
        """
        _out: Dict[str, Any] = {"unavailable": True}
        try:
            _sd = os.path.dirname(self._path)
            # self._path = <root>/var/state/self_mirror.json ⇒ 运行体根 = dirname × 3
            #   （写成 ×2 会落到 <root>/var，把 engine/ shalou/ 等整块漏掉 —— 实测踩中过）
            _root = os.path.dirname(os.path.dirname(os.path.dirname(self._path)))
            _now = time.time()
            _total = 0
            _cold = 0
            _stale = 0
            _bucket: Dict[str, int] = {}
            for _dp, _dn, _fn in os.walk(_root):
                if any(_x in _dp for _x in (".venv", "__pycache__", ".pytest_cache")):
                    _dn[:] = []
                    continue
                for _f in _fn:
                    _p = os.path.join(_dp, _f)
                    try:
                        _stt = os.stat(_p)
                    except Exception:
                        continue
                    _sz = int(_stt.st_size)
                    _total += _sz
                    _rel = os.path.relpath(_p, _root)
                    _top = _rel.split(os.sep)[0] if os.sep in _rel else "(根文件)"
                    _bucket[_top] = _bucket.get(_top, 0) + _sz
                    _age_d = (_now - _stt.st_mtime) / 86400.0
                    if _age_d >= STORAGE_COLD_DAYS:
                        _cold += _sz
                    if _age_d >= STORAGE_STALE_DAYS and (
                            ".bak" in _f or ".pre_" in _f or _f.endswith(".tmp") or ".old" in _f):
                        _stale += _sz
            def _tree_bytes(_path):
                _bytes = 0
                if not _path or not os.path.isdir(_path):
                    return 0
                for _r, _dirs, _files in os.walk(_path):
                    _dirs[:] = [
                        _name for _name in _dirs
                        if not os.path.islink(os.path.join(_r, _name))
                    ]
                    for _name in _files:
                        _file_path = os.path.join(_r, _name)
                        try:
                            _bytes += int(os.stat(_file_path).st_size)
                        except Exception:
                            pass
                return _bytes

            _portable_root = os.path.dirname(os.path.dirname(_root))
            _shalou_dir = os.path.join(
                os.path.dirname(_root), "shalou"
            )
            _backup_dir = os.path.join(
                _portable_root, "备份", "shalou"
            )
            _shalou_bytes = _tree_bytes(_shalou_dir)
            _backup_bytes = _tree_bytes(_backup_dir)
            _logs_bytes = _tree_bytes(os.path.join(_root, "var", "logs"))
            _quarantine_bytes = (
                _tree_bytes(
                    os.path.join(_backup_dir, "archive", "_orphan_backup_tmp")
                )
                + _tree_bytes(
                    os.path.join(_root, "var", "archive", "cleanup_quarantine")
                )
            )
            _all_total = _total + _shalou_bytes + _backup_bytes
            _mb = lambda _b: round(_b / 1048576.0, 3)
            _hist: Dict[str, Any] = {}
            _hp = os.path.join(_sd, "storage_size_history.json")
            try:
                if os.path.exists(_hp):
                    with open(_hp, "r", encoding="utf-8") as _hf:
                        _raw = json.load(_hf)
                    if isinstance(_raw, dict):
                        _hist = {k: v for k, v in _raw.items() if isinstance(k, str) and len(k) == 10}
            except Exception:
                _hist = {}
            _today = datetime.date.today().isoformat()
            _rec = {"total_mb": _mb(_total), "cold_mb": _mb(_cold), "stale_mb": _mb(_stale),
                    "shalou_mb": _mb(_shalou_bytes),
                    "backup_mb": _mb(_backup_bytes),
                    "quarantine_mb": _mb(_quarantine_bytes),
                    "logs_mb": _mb(_logs_bytes),
                    "all_total_mb": _mb(_all_total)}
            if _hist.get(_today) != _rec:
                _hist[_today] = _rec
                for _k in sorted(_hist)[:-STORAGE_HISTORY_KEEP]:
                    _hist.pop(_k, None)
                try:
                    os.makedirs(_sd, exist_ok=True)
                    _tp = _hp + ".tmp"
                    with open(_tp, "w", encoding="utf-8") as _hf:
                        json.dump(_hist, _hf, ensure_ascii=False, sort_keys=True)
                    os.replace(_tp, _hp)
                except Exception:
                    pass
            _tgt = (datetime.date.today() - datetime.timedelta(days=STORAGE_USABLE_SPAN_DAYS)).isoformat()
            _older = [_k for _k in sorted(_hist) if _k <= _tgt]
            try:
                _span = (datetime.date.today() - datetime.date.fromisoformat(min(_hist))).days if _hist else 0
            except Exception:
                _span = 0
            _growth = None
            _all_growth = None
            if _older:
                try:
                    _growth = round(float(_rec["total_mb"]) - float(_hist[_older[-1]].get("total_mb") or 0.0), 3)
                    _old_all = _hist[_older[-1]].get("all_total_mb")
                    _all_growth = (
                        round(float(_rec["all_total_mb"]) - float(_old_all), 3)
                        if _old_all is not None else None
                    )
                except Exception:
                    _growth = None
            _out = {"unavailable": False,
                    "总MB": _mb(_total),
                    "沙漏MB": _mb(_shalou_bytes),
                    "备份MB": _mb(_backup_bytes),
                    "隔离区MB": _mb(_quarantine_bytes),
                    "日志MB": _mb(_logs_bytes),
                    "全量MB": _mb(_all_total),
                    "冷存MB": _mb(_cold),
                    "陈旧副本MB": _mb(_stale),
                    "近7天净增MB": _growth,
                    "全量近7天净增MB": _all_growth,
                    "全量增长可得": _all_growth is not None,
                    "增长可得": _growth is not None,
                    "历史天数": len(_hist),
                    "历史跨度天数": _span,
                    "分桶MB": {k: _mb(v) for k, v in sorted(_bucket.items())},
                    "阈值_周净增MB": STORAGE_GROWTH_MB_WEEK,
                    "阈值_陈旧副本MB": STORAGE_STALE_MB,
                    "ts": datetime.datetime.now().isoformat()}
        except Exception as _e:
            _out = {"unavailable": True, "error": str(_e)[:200]}
        return _out

    def _build_direction_calibration(self, report: Dict[str, Any], external_results=None) -> List[str]:
        """方向校准信号（定稿第九章步骤③）：冗余/偏离信号，仅建议不产生规则。
        信号写 Shalou 供预策 P6 / 攻七 / 守三 / 举一反三检索参考；不直接调规则库。

        [ACC-OPS-050 2026-09-25 独立闸门 G3 发现] 判据覆盖面对齐第九章「互联」表。
        此前只判 3 个口径（攻七膨胀 / 持存趋势 / 方向偏保守），其余 6 源**采集后即丢弃**。
        实测：近 10 份报告 0 条信号，而同期真实偏离全部被静默放过 ——
          · 去伪存真：近 50 条证据中单一结论占 95.0%（判据近乎恒真）
          · 持存：完成率 21.2% 而中断率 0.5%（不是中断，是长期未结）
          · 攻七：46 份未处置重复副本（ACC-OPS-049）
        后果不止于「报告为空」：`shalou/flip.py::virtual_gravity` 把自照镜方向信号列为
        **最高优先级且唯一有角度定义**的驱动源（另一源「持行章审计信号」未激活），
        空信号 ⇒ §6.3 第4步转轻量校准，而轻量校准按设计不产出 P6 调权 ⇒
        **沙漏角度结构性冻结**（实测 angle=0、无翻转史）。
        故本次：① 为每源补「趋势/结构」判据；② 新增**外部真值源**（G1/G2/G4 判红即合法
        方向信号 —— 那是第九章判据空间之外的偏离，正是「以己审己」照不到的地方）；
        ③ 登记 `calibration_scope`（声明源 / 已判源 / 未判源），把盲区显式化而非隐藏。
        """
        _sig: List[str] = []
        _judged: List[str] = []

        # ① 攻七（第九章互联：入库模式数、置信度分布）
        _gq = report.get("攻七")
        if isinstance(_gq, dict) and _gq:
            _judged.append("攻七")
            try:
                _n = int(_gq.get("入库模式数", 0) or 0)
                _c = float(_gq.get("平均置信度", 5.0) or 5.0)
                if _n >= 30 and _c < 4.5:
                    _sig.append("攻七: 模式库膨胀（%d 条, 均信 %.1f），建议收敛空壳/低置信模式" % (_n, _c))
                _dp = int(_gq.get("待处置重复副本", 0) or 0)
                if _dp >= 1:
                    _sig.append("攻七: 模式库存在 %d 份未处置重复副本（同 trigger+logic），"
                                "建议收口（engine/diegin_pattern_dedupe.py）" % _dp)
            except Exception:
                pass

        # ② 守三（第九章互联：strike数、根因分类）
        _sh = report.get("守三")
        if isinstance(_sh, dict) and _sh:
            _judged.append("守三")
            try:
                _sn = int(_sh.get("活跃strike数", 0) or 0)
                _sc = int(_sh.get("活跃根因分类数", 0) or 0)
                if _sn >= 3 and _sc <= 1:
                    _sig.append("守三: %d 次未结案 strike 全部落在同一根因分类（分类数=%d），"
                                "建议细分根因，或确认是同一缺陷反复复发" % (_sn, _sc))
            except Exception:
                pass
        # ③ 去伪存真（第九章互联：验证请求数、真/假/暂存分布）—— 恒真判据检测
        _qw = report.get("去伪存真")
        if isinstance(_qw, dict) and _qw:
            _judged.append("去伪存真")
            try:
                _d50 = _qw.get("近50条分布") or _qw.get("验证分布") or {}
                _tot = sum(int(_v or 0) for _v in _d50.values())
                if _tot >= 10:
                    _top_n, _top_k = max((int(_v or 0), str(_k)) for _k, _v in _d50.items())
                    if float(_top_n) / float(_tot) >= 0.90:
                        _sig.append("去伪存真: 近 %d 条验证中单一结论「%s」占 %.1f%%，判据近乎恒真，"
                                    "建议收敛判据或检查证据供给" % (_tot, _top_k, 100.0 * _top_n / _tot))
            except Exception:
                pass

        # ④ 持存（第九章互联：任务完成率/中断率/恢复率/目标进度快照）
        _cs = report.get("持存")
        if isinstance(_cs, dict) and _cs:
            _judged.append("持存")
            try:
                _done = float(_cs.get("完成率", 0) or 0)
                _intr = float(_cs.get("中断率", 0) or 0)
                if _done < 0.5 and _intr < 0.05:
                    _sig.append("持存: 完成率仅 %.1f%% 而中断率仅 %.1f%%（不是中断，是长期未结），"
                                "建议清点未结任务链" % (100.0 * _done, 100.0 * _intr))
            except Exception:
                pass
        _tr = report.get("持存趋势")
        if isinstance(_tr, dict) and _tr:
            try:
                _int_tr = float(_tr.get("中断率趋势", 0) or 0)
                _cmp_tr = float(_tr.get("完成率趋势", 0) or 0)
                if _int_tr > 0.01:
                    _sig.append("持存: 中断率呈上升趋势(%+.3f/轮, 近%d轮)，建议优先恢复未完成任务"
                                % (_int_tr, int(_tr.get("窗口", 0) or 0)))
                if _cmp_tr < -0.01:
                    _sig.append("持存: 完成率呈下降趋势(%+.3f/轮, 近%d轮)，建议检查任务执行链"
                                % (_cmp_tr, int(_tr.get("窗口", 0) or 0)))
            except Exception:
                pass
        # ⑤ 自照镜自身（第九章互联：勇气信号是否生效）
        _sm = report.get("自照镜")
        _jy = report.get("举一反三") or {}
        if isinstance(_sm, dict) and _sm:
            _judged.append("自照镜")
            try:
                if int(_sm.get("累计勇气事件", 0) or 0) == 0 and int(_jy.get("staging池大小", 0) or 0) == 0:
                    _sig.append("方向偏保守: 无冒险事件且无泛化候选在验，建议适度主动验证")
            except Exception:
                pass

        # ⑤ 一二不过三（第九章互联：阻断触发次数、升级事件详情）—— **近期窗口**口径
        #    注意：`累计触发次数`/`lifetime_count` 是**只增不减**的计数器，拿来当阈值必然恒真
        #    （一旦越过阈值永不回落），故只**上报**不判；判据只用「近 N 天」窗口，可回落、可转绿。
        _ge = report.get("一二不过三")
        if isinstance(_ge, dict) and _ge:
            _judged.append("一二不过三")
            try:
                _n7 = int(_ge.get("近7天strike数", 0) or 0)
                if _n7 >= 3:
                    _sig.append("一二不过三: 近 7 天新增 %d 次阻断（累计复发 %s 次），"
                                "建议核查是否为同一根因反复复发"
                                % (_n7, _ge.get("累计复发次数", "?")))
            except Exception:
                pass

        # ⑥ 举一反三（第九章互联：staging池大小、验证通过率）—— **停滞窗口**口径
        _jy2 = report.get("举一反三")
        if isinstance(_jy2, dict) and _jy2:
            _judged.append("举一反三")
            try:
                _age_h = float(_jy2.get("staging最老年龄(h)", 0) or 0)
                if int(_jy2.get("staging池大小", 0) or 0) > 0 and _age_h >= 24 * 7:
                    _sig.append("举一反三: staging 最老条目已滞留 %.1f 天未验证（池内 %d 条），"
                                "建议推进验证或按废弃边界处置"
                                % (_age_h / 24.0, int(_jy2.get("staging池大小", 0))))
            except Exception:
                pass

        # ⑦ 预策（第九章互联：冲突裁决次数、P4置信度胜负比）—— 未确认裁决口径
        _yc = report.get("预策")
        if isinstance(_yc, dict) and _yc:
            _judged.append("预策")
            try:
                _esc = int(_yc.get("升级阻断数", 0) or 0)
                if _esc >= 1:
                    _sig.append("预策: 存在 %d 条已升级但未人工确认的阻断，建议复核后确认或撤销" % _esc)
            except Exception:
                pass

        # ⑧ 止观（第九章互联：封存轮次数、平均轮次时长、异常封存记录）—— 收口/停滞口径
        _zg = report.get("止观")
        if isinstance(_zg, dict) and _zg:
            _judged.append("止观")
            try:
                _open_n = int(_zg.get("未封存项", 0) or 0)
                if _open_n >= 3:
                    _sig.append("止观: %d 项未封存（完形律未收口），建议清点开放项" % _open_n)
                elif int(_zg.get("近24h封存数", 0) or 0) == 0 and int(_zg.get("封存轮次数", 0) or 0) >= 100:
                    _sig.append("止观: 近 24h 无封存产出（累计 %s 轮），建议检查完形律链路"
                                % _zg.get("封存轮次数"))
            except Exception:
                pass

        # ⑨ 资源（持行章·Token）：**可回落量**（新开会话即回落），故可作判据
        _rs = report.get("资源")
        if isinstance(_rs, dict) and _rs:
            _judged.append("资源")
            try:
                if _rs.get("unavailable"):
                    _sig.append("资源: Token 读数不可得（token_budget_warn.json 缺失/无 ratio）"
                                "—— 判据不可用，建议检查会话预算哨兵链路")
                elif float(_rs.get("ratio", 0) or 0) >= 0.90:
                    _sig.append("资源: 单轮上下文 %d token / 转录 %.1fMB（占容量 %.0f%%，阈值 %.0f%%），"
                                "进入安全收口区——完成当前原子步骤后压缩；不要因计数强制新开会话"
                                % (int(_rs.get("单轮token", 0) or 0), float(_rs.get("转录MB", 0) or 0),
                                   100.0 * float(_rs.get("ratio", 0) or 0),
                                   90.0))
                elif float(_rs.get("ratio", 0) or 0) >= TOKEN_PRESSURE_RATIO:
                    _sig.append("资源: 单轮上下文 %d token / 转录 %.1fMB（占容量 %.0f%%，阈值 %.0f%%），"
                                "进入压缩准备区——当前任务继续，在自然步骤边界持久化进度后自动压缩"
                                % (int(_rs.get("单轮token", 0) or 0), float(_rs.get("转录MB", 0) or 0),
                                   100.0 * float(_rs.get("ratio", 0) or 0),
                                   100.0 * TOKEN_PRESSURE_RATIO))
            except Exception:
                pass

        # ⑩ 存储（尺寸增长口径）：**差分窗口量**可作判据；总量是单调量，只上报
        _sg = report.get("存储")
        if isinstance(_sg, dict) and _sg:
            _judged.append("存储")
            try:
                if _sg.get("unavailable"):
                    _sig.append("存储: 尺寸读数不可得 —— 判据不可用，建议检查采集链")
                else:
                    if _sg.get("增长可得") and float(_sg.get("近7天净增MB") or 0.0) >= STORAGE_GROWTH_MB_WEEK:
                        _sig.append("存储: 近 7 天净增 %.1fMB（阈值 %.0fMB/周；总量 %.1fMB，冷存 %.1fMB）"
                                    "—— 建议分级/冷存，勿让其无界增长"
                                    % (float(_sg.get("近7天净增MB") or 0.0), STORAGE_GROWTH_MB_WEEK,
                                       float(_sg.get("总MB") or 0.0), float(_sg.get("冷存MB") or 0.0)))
                    if float(_sg.get("陈旧副本MB") or 0.0) >= STORAGE_STALE_MB:
                        _sig.append("存储: 陈旧副本 %.1fMB（>%d 天未动的 .bak/.pre_/.tmp，阈值 %.0fMB）"
                                    "—— 属可安全清理量"
                                    % (float(_sg.get("陈旧副本MB") or 0.0), STORAGE_STALE_DAYS,
                                       STORAGE_STALE_MB))
                    # 历史跨度不足 ⇒ **不出信号**（收敛中，防「没数据即报警」的恒红）
            except Exception:
                pass

        # ⑪ 外部真值源（独立闸门 G1/G2/G4）—— 判据空间**之外**的偏离
        _ext = self._read_gate_results() if external_results is None else external_results
        if _ext is not None:
            _judged.append("外部闸门")
            for _rr in _ext:
                try:
                    if str(_rr.get("gate", "")).upper() == "G3":
                        continue      # 排除自指：G3 的判据对象包含自照镜本身
                    _vv = str(_rr.get("verdict", "") or "")
                    if _vv and _vv != "ok":
                        _sig.append("外部闸门: %s 判%s（%s）—— 该偏离不在自照镜判据空间内，建议优先处置"
                                    % (_rr.get("gate"), _vv,
                                       str(_rr.get("summary") or _rr.get("reason") or "")[:60]))
                except Exception:
                    pass

        # ⑦ 盲区：声明源读数缺失（不隐藏，显式报警）
        _miss = [s for s in CALIBRATION_SOURCES
                 if s != "外部闸门" and not isinstance(report.get(s), dict)]
        if _miss:
            _sig.append("自照镜盲区: 素材源读数缺失（%s）—— 判据不可得，建议检查采集链" % ",".join(_miss))

        report["calibration_scope"] = {
            "declared": list(CALIBRATION_SOURCES),
            "judged": sorted(set(_judged)),
            "uninstrumented": [s for s in CALIBRATION_SOURCES if s not in set(_judged)],
        }
        return _sig

    def _read_gate_results(self):
        """读取独立闸门最近一次 G1-G4 结论（外部真值源）。

        [ACC-OPS-050] 自照镜此前只看**迭进内部**的采集结果 ⇒ 「判据空间 ⊆ 设计空间」
        ⇒ G1（OS 计划任务 ↔ _due 缝隙）、G4（文档 ↔ 运行）这类缝隙永远照不到。
        日志不可读时返回 None（=该源未判，计入 uninstrumented），**不伪造**结论。
        """
        try:
            import datetime as _dtm
            # 默认路径**独立重述**（与 diegin_gate.GATE_LOG_DIR 同值），刻意**不 import** 该模块：
            # diegin_gate 在模块级做 `sys.stdout = io.TextIOWrapper(sys.stdout.buffer, ...)`，
            # 而被顶替的旧 wrapper 析构时会**关掉真实 stdout 缓冲区** —— 引擎（call_diegin.py）
            # 的 stdout 是「只许单个 JSON」的承载层通道，一旦被关即整体失效
            # （实测：test_engine_stdout_json_only 由绿转红，head=''）。
            _dev_root = (os.environ.get("DGEN_DEV_ROOT") or os.environ.get("DEV_ROOT")
                         or os.path.join(
                             os.path.dirname(os.path.dirname(
                                 os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"))),
                             "开发"))
            _d = os.environ.get("DGEN_GATE_LOG_DIR", "") or os.path.join(
                _dev_root, "备份", "gates")
            if not os.path.isdir(_d):
                return None
            _now = _dtm.datetime.now()
            _last = {}
            _seen_ts = {}
            # [ACC-OPS-121 2026-10-14] 跨月合并口径修正：**按时间戳取新**，
            #   不再「后读的文件覆盖先读的」。病根（实测）：原实现按 (_now, _now-31d) 顺序读两个月度日志、
            #   且 `_last[gate] = _r` 直接覆盖 ⇒ 实际读到的总是**上个月最后一条**（本月日志被旧日志压掉）。
            #   实测后果两向皆有：① **假红**：本月 G1 全绿，自照镜仍每份报告都报
            #   「外部闸门: G1 判fail（17/19 项通过）」—— 那是 2026-09-27 的陈旧结论
            #   （并沿 call_diegin._mirror_direction_lines 注入提示词）；② **掩盖真红**：本月 G1 真判红而
            #   上月最后一条为 ok ⇒ **判据空间之外的唯一真值源失明**（「有闸门、无告警」）。
            #   月份顺序（旧→新）与行首时间戳比较**双重**保证：取新、不取旧。
            for _mo in (_now - _dtm.timedelta(days=31), _now):
                _p = os.path.join(_d, "gates_%s.log" % _mo.strftime("%Y%m"))
                if not os.path.exists(_p):
                    continue
                try:
                    with open(_p, "r", encoding="utf-8", errors="replace") as _f:
                        for _ln in _f:
                            _i = _ln.find("{")
                            if _i < 0:
                                continue
                            try:
                                _r = json.loads(_ln[_i:])
                            except Exception:
                                continue
                            if isinstance(_r, dict) and _r.get("gate"):
                                _k = str(_r["gate"]).upper()
                                # 行首时间戳（`YYYY-MM-DD HH:MM:SS`）；无时间戳 ⇒ 空串（不强于任何有戳行）
                                _t = _ln[:19]
                                _t = _t if (len(_t) == 19 and _t[4] == "-" and _t[7] == "-"
                                            and _t[10] == " ") else ""
                                if _k not in _last or _t >= _seen_ts.get(_k, ""):
                                    _last[_k] = _r
                                    _seen_ts[_k] = _t
                except Exception:
                    pass
            return [_last[_k] for _k in sorted(_last)] if _last else None
        except Exception:
            return None

    def note_skip(self) -> int:
        """温启动（运维手册 2.1）：记录一次未触发的跳过"""
        self._state["consecutive_skips"] = int(self._state.get("consecutive_skips", 0) or 0) + 1
        self._save()
        return self._state["consecutive_skips"]

    def reset_skip(self) -> None:
        """触发运行后清零跳过计数"""
        if self._state.get("consecutive_skips"):
            self._state["consecutive_skips"] = 0
            self._save()

    def _light_cooldown_ok(self) -> bool:
        """轻量自照冷却：窗口内不再产出轻量校准报告（防空转刷报告）。"""
        _last = int(self._state.get("last_light_mirror_round", 0) or 0)
        _has_prior = bool(self._state.get("last_light_mirror_at", ""))
        if _last <= 0 and not _has_prior:
            return True
        _current = int(self._state.get("round", 0) or 0)
        return (_current - _last) >= LIGHT_MIRROR_COOLDOWN_ROUNDS

    def _note_gated(self, req: Dict[str, Any]) -> None:
        """冷却窗口内被闸住的请求：计数 + 留痕（同一理由每轮不重复刷日志）。"""
        _fp = _req_fp(req)
        self._state["sandglass_gated_total"] = int(self._state.get("sandglass_gated_total", 0) or 0) + 1
        self._state["sandglass_last_gate"] = {"fp": _fp, "reason": str(req.get("reason", ""))[:120],
                                              "ts": datetime.datetime.now().isoformat(),
                                              "round": self._state.get("round", 0)}
        if _fp != str(self._state.get("sandglass_last_gate_fp", "") or ""):
            self._state["sandglass_last_gate_fp"] = _fp
            _audit("sandglass_request_gated", fp=_fp, reason=str(req.get("reason", ""))[:160],
                   cooldown_rounds=LIGHT_MIRROR_COOLDOWN_ROUNDS,
                   last_light_mirror_at=self._state.get("last_light_mirror_at", ""))
        self._save()

    def warm_start_due(self) -> bool:
        """连续跳过或达到轮次窗后触发轻量校准（不以墙钟判断）。"""
        # [建议3 · 2026-09-11] 沙漏§6.3 第4步：虚拟重力无可驱动源时写入的「轻量校准请求」
        # （sandglass virtual_gravity -> self_mirror_request.json；只读判定，消费在 mirror(light=True)）
        # [2026-11-29 R5] 冷却闸：轻量自照后按轮次冷却，不接受墙钟退化路径。
        _req = self.calibration_requested()
        if _req:
            if self._light_cooldown_ok():
                return True
            self._note_gated(_req)
            return False
        if int(self._state.get("consecutive_skips", 0) or 0) >= WARM_START_SKIPS:
            return self._light_cooldown_ok()
        _last = int(self._state.get("last_mirror_round", 0) or 0)
        _current = int(self._state.get("round", 0) or 0)
        return bool(_current > 0 and (_current - _last) >= WARM_START_ROUNDS)

    def calibration_requested(self) -> dict:
        """读取「自照镜轻量校准请求」（由沙漏虚拟重力 §6.3 第4步写入）。
        [2026-09-19 ACC-OPS-024] 「已消费墓碑」（含 consumed_ts）不算待处理请求——
        否则消费后留下的墓碑会被反复当新请求，重新触发空转。"""
        _p = _req_path()
        try:
            if not os.path.exists(_p):
                return {}
            _d = json.load(open(_p, encoding="utf-8"))
            if not isinstance(_d, dict):
                return {}
            if str(_d.get("consumed_ts", "") or ""):
                return {}          # 已消费墓碑：不是待处理请求（防墓碑被反复当新请求）
            return _d
        except Exception:
            pass
        return {}

    def _mark_request_consumed(self, req: Dict[str, Any]) -> None:
        """消费请求 = 写「已消费墓碑」（保留原 ts），不再 os.remove。
        写方 shalou/flip.py::request_self_mirror_calibration(dedupe_min=30) 以请求文件的 ts 去重；
        删掉文件会让写方每轮重写请求 ⇒ 每轮触发轻量自照（2026-09-19 空转根因）。"""
        try:
            _tomb = dict(req) if isinstance(req, dict) else {}
            _tomb["consumed_ts"] = datetime.datetime.now().isoformat()
            _tomb["consumed_fp"] = _req_fp(_tomb)
            _p = _req_path()
            os.makedirs(os.path.dirname(_p), exist_ok=True)
            with open(_p, "w", encoding="utf-8") as _f:
                json.dump(_tomb, _f, ensure_ascii=False, indent=1)
        except Exception:
            pass

    def should_mirror(self) -> bool:
        """每 10 轮触发，且同时满足轮次与检查点最小间隔。"""
        _r = int(self._state.get("round", 0) or 0)
        _last = int(self._state.get("last_mirror_round", 0) or 0)
        _checkpoint = self._checkpoint_count()
        if _checkpoint is None:
            return False
        _last_checkpoint = int(self._state.get("last_mirror_checkpoint", 0) or 0)
        if (_r - _last) < MIRROR_MIN_INTERVAL_ROUNDS:
            return False
        if (_checkpoint - _last_checkpoint) < MIRROR_MIN_INTERVAL_CHECKPOINTS:
            return False
        return (_r - _last) >= MIRROR_EVERY_ROUNDS

    def _checkpoint_count(self) -> Optional[int]:
        try:
            try:
                from evo.engine_state import get_engine_state as _get_state
            except Exception:
                from engine_state import get_engine_state as _get_state
            result = _get_state("/runtime/checkpoint_count")
            if not result.get("found"):
                return None
            value = int(result.get("value"))
            return value if value >= 0 else None
        except Exception:
            return None

    def _signal_kind(self, report: Dict[str, Any]) -> str:
        """方向信号类型：down（收敛/降权）/ up（激活/促进）/ mixed / none"""
        _sig = report.get("direction_calibration") or []
        # [ACC-OPS-050] 补入新判据的下调用词：收口/积压/恒真/未结 都是「该收敛」的方向，
        # 若误判为 up，同向熔断会在不该沉默时沉默（熔断口径依赖该分类）。
        _down = sum(1 for s in _sig if any(w in str(s) for w in
                   ("收敛", "降权", "膨胀", "收口", "积压", "恒真", "未结",
                    "滞留", "复发", "未人工确认", "停滞", "清点", "上限", "不可得")))
        _up = len(_sig) - _down
        if _down and _up:
            return "mixed"
        if _down:
            return "down"
        if _up:
            return "up"
        return "none"

    def mirror(self, emergency: bool = False, light: bool = False) -> Dict[str, Any]:
        """执行自照：生成报告 → 归档 Shalou → 更新轮次（静默跳过逻辑由调用方判断）
        emergency=True（守三应急复盘触发）：仅记录照镜素材，不产出 P6 调权信号（定稿第九章约束）。
        同向熔断：连续两次对同一方向（下调/上调）干扰 → 本次静默，中断递归循环。"""
        report = self.generate_report()
        _kind = self._signal_kind(report)
        _prev = str(self._state.get("last_dir_kind", "") or "")
        if _kind == _prev and _kind in ("down", "up"):
            _streak = int(self._state.get("same_dir_streak", 0) or 0) + 1
        else:
            _streak = 1 if _kind in ("down", "up") else 0
        self._state["same_dir_streak"] = _streak
        self._state["last_dir_kind"] = _kind
        _silent = _streak >= 2
        _suppress = bool(emergency) or _silent or bool(light)
        if light:
            # 温启动·轻量校准模式：仅统计报告，不产出 P6 调权（运维手册 2.1）
            report["warm_start"] = True
            report["wakeup_report"] = "系统长期未自照，已进入轻量校准模式：仅对任务完成率/中断率做统计对比，不产出P6调权"
            # [建议3 · 2026-09-11] 消费沙漏§6.3 第4步的轻量校准请求
            _req = self.calibration_requested()
            if _req:
                report["sandglass_request"] = {"source": _req.get("source", ""),
                                               "reason": str(_req.get("reason", ""))[:160],
                                               "requested_at": _req.get("ts", "")}
                report["wakeup_report"] = ("沙漏虚拟重力无可驱动源（%s）-> 轻量校准模式：仅统计对比，"
                                           "不产出P6调权" % (_req.get("reason", "") or _req.get("source", ""))[:80])
                self._mark_request_consumed(_req)
                self._state["sandglass_last_fp"] = _req_fp(_req)
                self._state["sandglass_last_report_at"] = datetime.datetime.now().isoformat()
                self._state["sandglass_last_report_round"] = self._state.get("round", 0)
                self._state["sandglass_last_gate_fp"] = ""
                _audit("sandglass_request_consumed", fp=self._state["sandglass_last_fp"],
                       reason=str(_req.get("reason", ""))[:160], round_i=report.get("round", 0))
            self._state["last_light_mirror_at"] = datetime.datetime.now().isoformat()
            self._state["last_light_mirror_round"] = self._state.get("round", 0)
        if _suppress:
            report["direction_calibration"] = []
            report["emergency_suppressed"] = bool(emergency)
            report["same_dir_silenced"] = bool(_silent)
            if _silent:
                self._state["same_dir_streak"] = 0
        try:
            from shalou.diegin_integration import memory_archive
            _txt = "自照报告 r%d: %s" % (report.get("round", 0),
                                        json.dumps(report, ensure_ascii=False)[:800])
            memory_archive("self_mirror", _txt)
            _dir = report.get("direction_calibration") or []
            if _dir:
                memory_archive("direction_calibration", "r%d %s" % (
                    report.get("round", 0), " | ".join(str(x) for x in _dir)[:500]))
        except Exception:
            pass
        self._state["last_mirror_round"] = self._state.get("round", 0)
        _checkpoint = self._checkpoint_count()
        if _checkpoint is not None:
            self._state["last_mirror_checkpoint"] = _checkpoint
        self._state["last_mirror_at"] = datetime.datetime.now().isoformat()
        # [2026-09-13] 报告为「九章素材全量快照」：新报告覆盖旧报告。
        # 记录 watermark 供 holder._backlog_ratio 区分「未复核的新报告」与历史日志。
        _prev = self._state.get("reports") or []
        if _prev and isinstance(_prev[-1], dict):
            self._state["last_reviewed_ts"] = str(_prev[-1].get("ts") or "")
        self._state.setdefault("reports", []).append(report)
        self._state["reports"] = self._state["reports"][-10:]
        self._save()
        self._write_report_files(report)
        return report

    def _write_report_files(self, report):
        try:
            _rep_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                                    "var", "reports")
            os.makedirs(_rep_dir, exist_ok=True)
            _r = int(report.get("round", 0) or 0)
            _base = os.path.join(_rep_dir, "self_mirror_r%d" % _r)
            with open(_base + ".json", "w", encoding="utf-8") as _f:
                json.dump(report, _f, ensure_ascii=False, indent=2)
            _lines = []
            _lines.append("# 自照镜报告 r%d · %s" % (_r, report.get("ts", "")))
            _lines.append("")
            _lines.append("## 九章素材")
            _lines.append("| 原则 | 关键指标 |")
            _lines.append("|:--|:--|")
            for _k, _v in report.items():
                if isinstance(_v, dict):
                    _s = "; ".join("%s=%s" % (kk, vv) for kk, vv in _v.items())
                    _lines.append("| %s | %s |" % (_k, _s[:200]))
            _sig = report.get("direction_calibration") or []
            _lines.append("")
            _lines.append("## 方向校准信号")
            _lines.append("- " + (" | ".join(str(x) for x in _sig) if _sig else "无"))
            _lines.append("")
            _lines.append("## 状态")
            _lines.append("- 同向熔断静默: %s" % report.get("same_dir_silenced", False))
            _lines.append("- 应急抑制: %s" % report.get("emergency_suppressed", False))
            _lines.append("- 温启动: %s" % report.get("warm_start", False))
            _lines.append("")
            _lines.append("## L1 挂载点（待人工确认）")
            _lines.append("- 2.11 真理跌落听证: （空）")
            _lines.append("- 2.12 影子基线池漂移: （空）")
            _lines.append("- 2.14 新鲜度指数: （空）")
            _lines.append("- 2.16 宪法解释请求: （空）")
            with open(_base + ".md", "w", encoding="utf-8") as _f:
                _f.write("\n".join(_lines) + "\n")
            _mds = sorted([f for f in os.listdir(_rep_dir) if f.startswith("self_mirror_r") and f.endswith(".md")])
            while len(_mds) > 30:
                _old = _mds.pop(0)
                _r_old = _old.replace("self_mirror_r", "").replace(".md", "")
                for _suf in (".md", ".json"):
                    _fp = os.path.join(_rep_dir, "self_mirror_r" + _r_old + _suf)
                    if os.path.exists(_fp):
                        os.remove(_fp)
        except Exception:
            pass

    def get_status(self) -> Dict[str, Any]:
        return {
            "principle": "自照镜·方向之镜",
            "round": self._state.get("round", 0),
            "courage": self.active_courage(),
            "total_courage_events": self._state.get("total_courage_events", 0),
            "last_mirror_round": self._state.get("last_mirror_round", 0),
            "last_mirror_checkpoint": self._state.get("last_mirror_checkpoint", 0),
            "last_mirror_at": self._state.get("last_mirror_at", ""),
            "should_mirror": self.should_mirror(),
            "last_light_mirror_at": self._state.get("last_light_mirror_at", ""),
            "last_light_mirror_round": self._state.get("last_light_mirror_round", 0),
            "light_cooldown_ok": self._light_cooldown_ok(),
            "sandglass_gated_total": int(self._state.get("sandglass_gated_total", 0) or 0),
            "sandglass_last_report_round": self._state.get("sandglass_last_report_round", 0),
        }


_inst: Optional[SelfMirror] = None


def get_self_mirror() -> SelfMirror:
    global _inst
    if _inst is None:
        _inst = SelfMirror()
    return _inst

# ─────────────────────────────────────────────────────────────────────────────
# [ACC-OPS-050 2026-09-25 独立闸门 G3 发现] 自照镜判据覆盖面（对齐定稿第九章「互联」表）
#   CALIBRATION_SOURCES = 第九章声明的**全部**照镜素材源（自照镜必须给出可核验读数）
#   CALIBRATION_JUDGED  = **已配判据**的源；其余源在 calibration_scope.uninstrumented 中
#                          显式登记为「未判」——不隐藏（防「采集了却不看」再次发生）
# ─────────────────────────────────────────────────────────────────────────────
# [ACC-OPS-055] TOKEN_PRESSURE_RATIO = 上下文压缩准备阈值。
#   0.8 指模型实际有效窗口的 80%（当前 DS 约 797K），不再是 150K 的 80%。
#   进入该区只做自然边界准备；Codex 在约 85% 自动压缩，90% 才提示安全收口。
TOKEN_PRESSURE_RATIO = 0.8

# [ACC-OPS-059] 存储判据阈值（L2 可调）。
#   为什么必须用**增长**而不是**总量**：总量是**单调量**（只增不减，除非有人分级），
#   拿它作阈值 ⇒ 越过后永不回落 ⇒ 恒真信号 —— 与 `累计复发次数` 同一类病。
#   而「近 7 天净增」是**差分窗口量**：分级/清理后自然回落，故可作判据。
STORAGE_GROWTH_MB_WEEK = 16.0    # 近 7 天净增 ≥ 该值(MB) ⇒ 信号
STORAGE_STALE_MB = 8.0           # 陈旧副本（.bak/.pre_/.tmp 且 >30 天未动）≥ 该值(MB) ⇒ 信号
STORAGE_COLD_DAYS = 7            # 超过该天数未被写过 ⇒ 冷存（可降级候选）
STORAGE_STALE_DAYS = 30          # 超过该天数未被写过的副本类文件 ⇒ 可清理候选
STORAGE_HISTORY_KEEP = 90        # 尺寸历史保留天数（仅遥测环，非被测数据）
STORAGE_USABLE_SPAN_DAYS = 6     # 历史跨度 < 该天数 ⇒ 增长判据「收敛中」，不出信号

CALIBRATION_SOURCES = ("攻七", "守三", "一二不过三", "举一反三", "去伪存真",
                       "预策", "持存", "止观", "自照镜", "资源", "存储", "外部闸门")
# [ACC-OPS-053] 第九章 9 个声明源已**全部**配判据（此前缺「一二不过三/举一反三/预策/止观」）。
#   纪律：判据只用**窗口量**（近 7 天阻断 / 滞留时长 / 未封存项 / 待确认升级），
#   绝不拿只增不减的累计计数器当阈值 —— 那会越过后永不回落 ⇒ 恒真信号。
CALIBRATION_JUDGED = ("攻七", "守三", "一二不过三", "举一反三", "去伪存真",
                      "预策", "持存", "止观", "自照镜", "资源", "存储", "外部闸门")

# 健康对照样本：每个声明源都在正常带内 ⇒ 判据必须产出 **0** 条信号
# （否则判据是恒真噪声：既报不出真偏离，也不会静默）
CALIBRATION_CONTROL = {
    "攻七": {"入库模式数": 12, "平均置信度": 4.8, "最高置信度": 5.0, "待处置重复副本": 0},
    "守三": {"strike数": 1, "已结案数": 1, "活跃strike数": 0, "活跃根因分类数": 0, "根因分类数": 2},
    "一二不过三": {"阻断类型数": 1, "累计触发次数": 1, "近7天strike数": 0,
                 "累计复发次数": 0, "根因分布": {"tool": 1}},
    "举一反三": {"staging池大小": 2, "staging最老年龄(h)": 12.0},
    "去伪存真": {"验证请求数": 100, "近50条分布": {"pass": 30, "fail": 10, "block": 5, "review": 5},
                 "验证分布": {"pass": 60, "fail": 20, "block": 10, "review": 10}, "误判/伪记录": 0},
    "预策": {"升级阻断数": 0, "冲突裁决近似": 0},
    "持存": {"总任务数": 100, "完成率": 0.8, "中断率": 0.02, "恢复率": 0.05, "阻塞上报次数": 0},
    "持存趋势": {"窗口": 5, "完成率趋势": 0.0, "中断率趋势": 0.0},
    "止观": {"封存轮次数": 10, "未封存项": 0, "近24h封存数": 3},
    "资源": {"unavailable": False, "ratio": 0.3, "level": 0, "转录MB": 0.4, "单轮token": 30000},
    "存储": {"unavailable": False, "总MB": 40.0, "冷存MB": 18.0, "陈旧副本MB": 0.5,
           "近7天净增MB": 2.0, "增长可得": True, "历史天数": 30, "历史跨度天数": 30},
    "自照镜": {"勇气信号剩余": 0.3, "累计勇气事件": 2},
}

# 可证伪探针：(名称, 向对照样本注入的已知偏离, 期望在信号中出现的字样)
CALIBRATION_PROBES = (
    ("攻七膨胀", {"攻七": {"入库模式数": 40, "平均置信度": 4.0}}, "模式库膨胀"),
    ("攻七重复副本", {"攻七": {"待处置重复副本": 3}}, "未处置重复副本"),
    ("守三根因单一", {"守三": {"活跃strike数": 5, "活跃根因分类数": 1}}, "同一根因分类"),
    ("守三结案不计", {"守三": {"strike数": 9, "已结案数": 9, "活跃strike数": 0}}, None),
    ("去伪存真恒真", {"去伪存真": {"近50条分布": {"skip": 95, "fail": 5}}}, "近乎恒真"),
    ("持存长期未结", {"持存": {"完成率": 0.2, "中断率": 0.0}}, "长期未结"),
    ("持存趋势恶化", {"持存趋势": {"窗口": 5, "完成率趋势": 0.0, "中断率趋势": 0.05}}, "中断率呈上升趋势"),
    ("自照镜偏保守", {"自照镜": {"累计勇气事件": 0}, "举一反三": {"staging池大小": 0}}, "方向偏保守"),
    ("一二不过三频发", {"一二不过三": {"近7天strike数": 4}}, "近 7 天"),
    ("举一反三滞留", {"举一反三": {"staging池大小": 3, "staging最老年龄(h)": 200.0}}, "滞留"),
    ("预策升级待确认", {"预策": {"升级阻断数": 2}}, "未人工确认"),
    ("止观未收口", {"止观": {"未封存项": 3, "近24h封存数": 5}}, "未收口"),
    ("止观停滞", {"止观": {"封存轮次数": 900, "未封存项": 0, "近24h封存数": 0}}, "无封存产出"),
    ("资源超限", {"资源": {"unavailable": False, "ratio": 0.95, "level": 3,
                          "转录MB": 8.4, "单轮token": 243088}}, "安全收口区"),
    ("资源读数不可得", {"资源": {"unavailable": True}}, "读数不可得"),
    ("存储增长超限", {"存储": {"unavailable": False, "增长可得": True, "近7天净增MB": 40.0,
                            "总MB": 80.0, "冷存MB": 20.0, "陈旧副本MB": 0.0}}, "建议分级"),
    ("存储陈旧副本", {"存储": {"unavailable": False, "增长可得": True, "近7天净增MB": 1.0,
                            "陈旧副本MB": 12.0}}, "陈旧副本"),
    ("存储读数不可得", {"存储": {"unavailable": True}}, "尺寸读数不可得"),
    ("外部闸门判红", {}, "外部闸门"),
    # ── 负例（marker=None ⇒ 必须产出 0 条）─────────────────────────────
    ("负·一二不过三沉寂", {"一二不过三": {"近7天strike数": 2}}, None),
    ("负·举一反三未超期", {"举一反三": {"staging池大小": 3, "staging最老年龄(h)": 100.0}}, None),
    ("负·止观已收口", {"止观": {"封存轮次数": 900, "未封存项": 0, "近24h封存数": 4}}, None),
    ("负·资源在带内", {"资源": {"unavailable": False, "ratio": 0.5}}, None),
    ("负·存储在带内", {"存储": {"unavailable": False, "增长可得": True, "近7天净增MB": 4.0,
                             "陈旧副本MB": 0.5}}, None),
    ("负·存储历史样本不足", {"存储": {"unavailable": False, "增长可得": False,
                                "近7天净增MB": 0.0, "陈旧副本MB": 0.0}}, None),
)

def run_calibration_probes(mirror=None):
    """自照镜判据的**可证伪探针**（供独立闸门 G3 与 test_all.py 复用；返回 (ok, detail)）。

    为什么不用「生产报告必须非空」作判据：第九章的方向信号按设计**只在存在偏离时出现**
    （"冗余/偏离信号"），系统健康时为空是**正确行为**；把「空」判红会让判据永远无法转绿
    ⇒ 重演 ACC-OPS-029「有闸门、无修复路径」。故改判「器官是否活着」：
      ① 每条已知偏离注入 ⇒ 必须产出对应信号（否则判据是死壳/空壳闸门）
      ② 健康对照样本   ⇒ 必须产出 0 条信号（否则判据是恒真噪声）
    """
    try:
        _m = mirror if mirror is not None else get_self_mirror()
    except Exception as _e:
        return False, "自照镜不可用: %s" % str(_e)[:120]
    _bad = []
    for _name, _inj, _marker in CALIBRATION_PROBES:
        _rep = dict(CALIBRATION_CONTROL)
        _rep.update(_inj)
        _ext = [{"gate": "G1", "verdict": "fail", "summary": "probe"}] if _marker == "外部闸门" else []
        try:
            _sig = _m._build_direction_calibration(_rep, external_results=_ext)
        except Exception as _e:
            _bad.append("%s 抛异常 %s" % (_name, str(_e)[:60]))
            continue
        if _marker is None:
            # 负例探针：该「看似偏离」的情形**必须**产出 0 条信号（如已结案 strike 不算活跃）
            if _sig:
                _bad.append("%s 误报 %d 条：%r" % (_name, len(_sig), [str(s)[:40] for s in _sig]))
        elif not any(_marker in str(s) for s in _sig):
            _bad.append("%s 未产出（期望含「%s」，实得 %r）"
                        % (_name, _marker, [str(s)[:40] for s in _sig]))
    try:
        _ctrl = _m._build_direction_calibration(dict(CALIBRATION_CONTROL), external_results=[])
    except Exception as _e:
        _bad.append("对照组抛异常 %s" % str(_e)[:60])
    else:
        if _ctrl:
            _bad.append("健康对照样本产出 %d 条信号（判据恒真噪声）：%r"
                        % (len(_ctrl), [str(s)[:40] for s in _ctrl]))
    _n = len(CALIBRATION_PROBES)
    if _bad:
        return False, "%d/%d 探针通过；%s" % (_n - len(_bad), _n, " | ".join(_bad)[:300])
    return True, "%d/%d 条已知偏离均产出信号；健康对照样本产出 0 条" % (_n, _n)
