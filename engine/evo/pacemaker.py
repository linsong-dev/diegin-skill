"""pacemaker.py - 缓急律（节奏门）
急务求效 -> 缓务求真 -> 张弛有度
职责：任务类型分类、紧急分流、宕机时段管理
"""

import datetime
import os
from typing import Dict, Optional

class PaceMaker:
    """缓急律调度器"""

    URGENT_KEYWORDS = [
        "紧急", "urgent", "立即", "immediately", "asap", "fix now",
    ]

    DEEP_KEYWORDS = [
        "设计", "方案", "分析", "review", "audit", "复盘",
        "优化", "重构", "策略", "规划", "plan", "strategy"
    ]

    def __init__(self, downtime_start=None, downtime_end=None, ds_peak_windows=None):
        self.downtime_start = downtime_start or "23:00"
        self.downtime_end = downtime_end or "06:00"
        self.ds_peak_windows = ds_peak_windows or []
        self._last_classify = None
        self._classify_log = []
        self._config_path = None
        # 尝试从配置文件加载
        self._load_config()

    def _load_config(self):
        """从 config/config.toml 加载配置（若存在）"""
        # 自动探测 config 路径
        candidates = [
            os.path.join(os.path.dirname(__file__), "..", "config", "config.toml"),
            os.path.join(os.path.dirname(__file__), "..", "..", "config", "config.toml"),
        ]
        for path in candidates:
            resolved = os.path.abspath(path)
            if os.path.isfile(resolved):
                self._config_path = resolved
                break

        if self._config_path is None:
            return  # 无配置文件，使用默认值

        try:
            import tomllib
            with open(self._config_path, "rb") as f:
                cfg = tomllib.load(f)

            pm_cfg = cfg.get("pacemaker", {})
            if pm_cfg:
                ds = pm_cfg.get("downtime_start")
                de = pm_cfg.get("downtime_end")
                if ds and self._validate_time(ds):
                    self.downtime_start = ds
                if de and self._validate_time(de):
                    self.downtime_end = de
                pw = pm_cfg.get("ds_peak_windows")
                if isinstance(pw, list):
                    parsed = []
                    for w in pw:
                        parts = str(w).split("-")
                        if len(parts) == 2 and self._validate_time(parts[0]) and self._validate_time(parts[1]):
                            parsed.append((parts[0], parts[1]))
                    if parsed:
                        self.ds_peak_windows = parsed
        except Exception:
            pass  # 静默失败，使用默认值

    def _validate_time(self, t: str) -> bool:
        """验证时间格式 HH:MM"""
        try:
            parts = t.split(":")
            if len(parts) != 2:
                return False
            h, m = int(parts[0]), int(parts[1])
            return 0 <= h <= 23 and 0 <= m <= 59
        except (ValueError, IndexError):
            return False

    def classify(self, ctx):
        """判断任务类型：urgent | normal | deep | new_info"""
        task = ctx.get("task", ctx.get("cmd", ctx.get("message", "")))
        task_lower = task.lower() if task else ""
        task_type = ctx.get("task_type", "")

        is_urgent = False
        for kw in self.URGENT_KEYWORDS:
            if kw in task_lower or kw in task_type:
                is_urgent = True
                break

        is_deep = False
        for kw in self.DEEP_KEYWORDS:
            if kw in task_lower or kw in task_type:
                is_deep = True
                break

        is_downtime = self._check_downtime()

        # [DGEN 2026-11-28 全去时间化] 宕机时段只保留为观测/运维节奏提示，
        # 不再参与任务分类或深度复盘跳过。此前仍以本地时钟把普通任务判为
        # downtime/defer_or_minimal，并让下游跳过 P4/P6 与守三深度复盘，
        # 与「自然时间不作为运行判据」冲突。
        #   病根（取证：diegin_audit.log 全局 23 次 / 本会话 10 次 [PACE] channel=downtime
        #   action=defer_or_minimal）：宕机判据排在 urgent/deep 之前 ⇒ 23:00-06:00 的**一切**
        #   用户任务（含「整改 / 分析 / 设计」这类主体工作）一律被判 defer_or_minimal，
        #   下游 should_skip_deep_review=True 且裁决律被缓急律短路为放行（跳过 P4/P6）
        #   ⇒ 用户体感「迭进没起作用」。而该降级只写审计日志、对话内不可见。
        #   现口径：紧急 → fast_path；深度/主体工作 → full_path；其余 → normal。
        #   `downtime` 只作为结果中的时间提示字段，不改变 channel/action。
        if is_urgent:
            result = {
                "channel": "fast_path",
                "action": "skip_deep_review",
                "reason": "紧急任务，走快速通道，跳过深度复盘"
            }
        elif is_deep:
            result = {
                "channel": "full_path",
                "action": "trigger_deep_review",
                "reason": "缓务，触发完整原则网络"
            }
        else:
            result = {
                "channel": "normal",
                "action": "standard",
                "reason": "常规任务，走标准流程"
            }

        # 夜间提示状态显式随结果带出（仅观测）：不改变 channel/action。
        result["downtime"] = bool(is_downtime)
        result["downtime_window"] = "%s-%s" % (self.downtime_start, self.downtime_end)
        result["time_hint_only"] = bool(is_downtime)
        result["downgraded"] = (
            [
                "紧急任务走快速通道，跳过 P6 记忆权重与 P4 置信度裁决",
                "紧急任务跳过守三深度复盘触发",
            ] if result["channel"] == "fast_path" else []
        )

        self._classify_log.append({
            "t": datetime.datetime.now().isoformat(),
            "task": task[:50] if task else "",
            "result": result
        })
        self._last_classify = result
        return result

    def should_skip_deep_review(self, ctx):
        c = self.classify(ctx)
        return c["channel"] == "fast_path"

    def _check_downtime(self):
        now = datetime.datetime.now()
        current = now.hour * 60 + now.minute
        sp = self.downtime_start.split(":")
        ep = self.downtime_end.split(":")
        start_m = int(sp[0]) * 60 + int(sp[1])
        end_m = int(ep[0]) * 60 + int(ep[1])

        in_downtime = False
        if start_m <= end_m:
            in_downtime = start_m <= current <= end_m
        else:
            in_downtime = current >= start_m or current <= end_m
        return in_downtime

    def run_closure_maintenance(self):
        """轮次维护：清理止观门过期归档并关闭超期开放项。

        该动作属于 `downtime_maintenance` JOB，不是 `classify()` 的副作用。
        触发由 `due_tasks.rounds_for("downtime_maintenance")` 决定；这里仅按
        已存在的轮次戳判定，不读取本地时钟，也不因 23:00-06:00 自动运行。
        """
        try:
            try:
                from evo.closure import get_closure
            except Exception:
                from closure import get_closure
            try:
                from evo.holder import round_now as _rnow
            except Exception:
                from holder import round_now as _rnow
            try:
                from evo.round_ttl import ttl_expired as _ttl
            except Exception:
                from round_ttl import ttl_expired as _ttl

            round_no = int(_rnow() or 0)
            cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "..", "config", "config.toml")
            import tomllib
            with open(cfg_path, "r", encoding="utf-8-sig") as fh:
                cfg = tomllib.loads(fh.read()).get("maintenance", {}) or {}
            rr = cfg.get("rounds", {}) or {}
            retention_rounds = int(rr.get("closure_retention_rounds", 0) or 0)
            open_rounds = int(rr.get("closure_open_rounds", 0) or 0)
            if round_no <= 0 or retention_rounds <= 0 or open_rounds <= 0:
                return {"ok": False, "reason": "round_or_declaration_unavailable",
                        "round": round_no}

            cl = get_closure()
            cleaned = cl.cleanup_old(
                max_age_days=0,
                max_rounds=retention_rounds,
                round_no=round_no,
                rounds_only=True,
            )
            auto_closed = 0
            for item in cl.get_open_items():
                opened_round = int(item.get("opened_round", 0) or 0)
                if opened_round <= 0:
                    continue
                if _ttl(round_no, opened_round, open_rounds) is True:
                    cl.close(
                        item["id"],
                        "auto_closure: round maintenance",
                        "auto_closed",
                        round_no=round_no,
                        seal=True,
                    )
                    auto_closed += 1
            if cleaned:
                print(f"  [CLOSURE] 轮次维护清理了 {cleaned} 条过期归档")
            if auto_closed:
                print(f"  [CLOSURE] 轮次维护自动封存 {auto_closed} 项")
            return {"ok": True, "round": round_no, "cleaned": cleaned,
                    "auto_closed": auto_closed}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:200]}

    def _check_ds_peak(self):
        """判断当前是否处于 DS(DeepSeek) 高峰时段（北京时间窗口）。"""
        if not self.ds_peak_windows:
            return False
        now = datetime.datetime.now()
        current = now.hour * 60 + now.minute
        for start, end in self.ds_peak_windows:
            sp, ep = start.split(":"), end.split(":")
            start_m = int(sp[0]) * 60 + int(sp[1])
            end_m = int(ep[0]) * 60 + int(ep[1])
            if start_m <= end_m:
                if start_m <= current < end_m:
                    return True
            else:  # 跨午夜窗口
                if current >= start_m or current < end_m:
                    return True
        return False

    def is_ds_peak_now(self):
        return self._check_ds_peak()

    def get_status(self):
        now = datetime.datetime.now()
        in_downtime = self._check_downtime()
        last = self._last_classify
        last_short = None
        if last:
            last_short = {
                "channel": last.get("channel"),
                "action": last.get("action"),
                "reason": last.get("reason", "")[:40]
            }
        ds_peak_now = self._check_ds_peak()
        return {
            "principle": "缓急律·节奏门",
            "downtime": {
                "start": self.downtime_start,
                "end": self.downtime_end,
                "active_now": in_downtime,
                "config_source": "config.toml" if self._config_path else "default(hardcoded)"
            },
            "ds_peak": {
                "windows": [f"{s}-{e}" for s, e in self.ds_peak_windows],
                "active_now": ds_peak_now,
                "note": "高峰=贵/易超时→该省则省；空闲=便宜/快→该用则用",
                "config_source": "config.toml" if self._config_path else "default(hardcoded)"
            },
            "last_classify": last_short,
            "total_classifications": len(self._classify_log)
        }

_inst = None

def get_pacemaker():
    global _inst
    if _inst is None:
        _inst = PaceMaker()
    return _inst
