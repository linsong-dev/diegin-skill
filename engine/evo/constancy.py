# -*- coding: utf-8 -*-
"""constancy.py - 持存·恒常门（任务续接）
启而探之 → 行而记之 → 断而存之 → 续而接之
职责：task_id 生命周期、状态摘要、暂停/恢复、阻塞上报、嵌套保护、溢出保护、30天快照
定稿依据：律令九章 第七章 持存·恒常门（2026-08-12 最终定稿）
"""
from __future__ import annotations

import datetime
import re
import difflib
import json
import os
import uuid
from typing import Any, Dict, List, Optional

_TASKS_PATH = None


def _get_tasks_path() -> str:
    global _TASKS_PATH
    if _TASKS_PATH is None:
        _TASKS_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                                   "var", "state", "constancy_tasks.json")
    return _TASKS_PATH


MAX_NEST_DEPTH = 3          # 嵌套深度不超过3层


def declared_max_nest_depth() -> int:
    """[v1.3.1 S8-01] 嵌套深度**真源** = var/state/thresholds.json::nested.max_depth
    （声明处 engine/evo/thresholds.py::CFG_DEFAULTS）；本常量保留为**声明默认/退化**（同值 3）。
    读不到真源 ⇒ 回落常量：回落值 == 声明值，不允许因读不到而放宽。"""
    try:
        import importlib as _il
        import os as _os
        import sys as _sys
        _d = _os.path.dirname(_os.path.abspath(__file__))
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        return int(_il.import_module("thresholds").get_config("nested.max_depth", MAX_NEST_DEPTH))
    except Exception:
        return MAX_NEST_DEPTH
REVIVE_COOLDOWN_ROUNDS = 5    # [F3甲] 复活缓冲期（轮）：期内不被工具失败回退
SNAPSHOT_RETENTION_DAYS = 30  # [deprecated · P1-6 全去时间化] 旧时间窗，保留兼容；运行时改用 SNAPSHOT_RETENTION_COUNT
SNAPSHOT_RETENTION_COUNT = 200  # [P1-6 2026-10-04 全去时间化] 认知层保留期**条数窗**（原 30 天）
USER_SUMMARY_MAX_CHARS = 50   # 用户可见摘要≤50字
SNAPSHOT_TOKEN_LIMIT = 16000      # 活跃恢复快照 Token 上限（可配置）
SNAPSHOT_FULL_KEEP = 30         # 快照全集保留 30 个任务，更早归档冷存储

_RECOVERABLE_STATUSES = ("paused", "blocked")
_TERMINAL_STATUSES = ("completed", "abandoned")


class TaskRegistry:
    """恒常门任务登记处：task_id 生命周期 + 状态摘要 + 恢复检查"""

    def __init__(self):
        self._path = _get_tasks_path()
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._load()

    # ── 持久化 ──────────────────────────────────────────────
    def _load(self) -> None:
        try:
            if os.path.exists(self._path):
                with open(self._path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    self._tasks = data
        except Exception:
            self._tasks = {}

    def _save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._tasks, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._path)  # 原子替换：并发读写一致性（定稿第七章·并发隔离）
        except Exception:
            pass

    # ── 工具 ────────────────────────────────────────────────
    @staticmethod
    def _now_iso() -> str:
        return datetime.datetime.now().isoformat()

    @staticmethod
    def _round_now() -> int:
        """本模块轮次读取（与 holder 同源：self_mirror.json 的 round；读不到返回 0）。"""
        try:
            p = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                             "var", "state", "self_mirror.json")
            with open(p, "r", encoding="utf-8") as f:
                return int((json.load(f) or {}).get("round") or 0)
        except Exception:
            return 0

    def _gen_task_id(self) -> str:
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        return f"task_{ts}_{uuid.uuid4().hex[:6]}"

    def nest_depth(self, task_id: str) -> int:
        """沿 parent_task_id 链计算嵌套深度（自身=1）"""
        depth = 0
        cur = task_id
        seen = set()
        while cur and cur in self._tasks and cur not in seen:
            depth += 1
            seen.add(cur)
            cur = self._tasks[cur].get("parent_task_id") or None
            if depth > 20:  # 防御环
                break
        return depth

    # ── [S5-07 · S29] nested_depth_by_tree ──────────────────────
    def _nested_tree_path(self) -> str:
        # [S5-07 补丁 2026-10-16] 不假设任务文件名：仅当任务文件确为 constancy_tasks.json
        #   时沿用原命名，否则以自身路径为基（同 _sessions_path 的兼容写法）。
        #   原实现 replace 不命中时树文件与任务文件同路径，树被任务覆盖、读树恒为空。
        base = "constancy_tasks.json"
        if base in self._path:
            return self._path.replace(base, "nested_depth_by_tree.json")
        return os.path.splitext(self._path)[0] + ".nested_depth_by_tree.json"

    def _load_nested_tree(self) -> dict:
        try:
            with open(self._nested_tree_path(), "r", encoding="utf-8") as f:
                d = json.load(f)
            t = d.get("tree") if isinstance(d, dict) else None
            return t if isinstance(t, dict) else {}
        except Exception:
            return {}

    def _save_nested_tree(self, tree: dict, prune: bool = True) -> bool:
        """落盘 {root_task_id: depth}；prune=True 时先删「任务树无活跃任务」的根键。"""
        try:
            if prune:
                tree = {k: v for k, v in tree.items() if self._tree_has_open_task(k)}
            payload = {"schema_version": "1.0", "kind": "nested_depth_by_tree",
                       "tree": tree, "updated_at": self._now_iso(),
                       "note": "S29: 根任务 depth=0；子任务 +1；超 max_depth 返回 NESTED_OVERFLOW；无活跃任务删根键"}
            tmp = self._nested_tree_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self._nested_tree_path())
            return True
        except Exception:
            return False

    def root_of(self, task_id: str) -> str:
        """沿 parent_task_id 链上溯到根任务 id（自身即根时返回自身）。"""
        cur = task_id
        seen = set()
        while cur and cur not in seen:
            seen.add(cur)
            t = self._tasks.get(cur)
            if not t:
                return cur
            p = t.get("parent_task_id") or ""
            if not p:
                return cur
            cur = p
        return cur or task_id

    def _tree_has_open_task(self, root_id: str) -> bool:
        """该任务树下是否仍有非终态任务。"""
        for tid, t in self._tasks.items():
            if not isinstance(t, dict):
                continue
            if str(t.get("status", "") or "") in ("completed", "abandoned", "expired", "archived"):
                continue
            if t.get("cold_stored"):
                continue
            rid = t.get("root_task_id") or self.root_of(tid)
            if rid == root_id:
                return True
        return False

    def _open_tree_depth(self, root_id: str) -> int:
        """[S5-07 补丁2] 该任务树中活跃任务的最大深度；无活跃任务返回 -1。

        口径：任务树 = 活跃任务树。已关闭（终态）的深分支不占用深度预算，
        否则一棵根任务一旦长到 max_depth，子分支关闭后也无法再建子任务。
        """
        best = -1
        for tid, x in self._tasks.items():
            if not isinstance(x, dict):
                continue
            if str(x.get("status", "") or "") in ("completed", "abandoned", "expired", "archived"):
                continue
            if x.get("cold_stored"):
                continue
            rid = x.get("root_task_id") or self.root_of(tid)
            if rid == root_id:
                try:
                    best = max(best, int(x.get("nested_depth_tree", 0) or 0))
                except Exception:
                    pass
        return best

    def nested_depth_by_tree(self, task_id: str) -> int:
        """[S5-07] 切换任务时读取：nested_depth = nested_depth_by_tree[current_root]。"""
        tree = self._load_nested_tree()
        t = self._tasks.get(task_id) or {}
        root = t.get("root_task_id") or self.root_of(task_id)
        # [S5-07 补丁2] 优先取该树活跃任务深度；无活跃任务时回落树文件记录值
        try:
            _open = self._open_tree_depth(root)
            if _open >= 0:
                return _open
            return int(tree.get(root, t.get("nested_depth_tree", 0)) or 0)
        except Exception:
            return 0

    def prune_nested_tree(self) -> int:
        """任务树无活跃任务 ⇒ 删除根键。返回删除条数。"""
        tree = self._load_nested_tree()
        if not tree:
            return 0
        kept = {k: v for k, v in tree.items() if self._tree_has_open_task(k)}
        removed = len(tree) - len(kept)
        if removed:
            self._save_nested_tree(kept, prune=False)
        return removed

    def _prune_tree_quiet(self) -> None:
        """[S5-07] 任务转入终态后清空根键（失败不影响状态迁移）。"""
        try:
            self.prune_nested_tree()
        except Exception:
            pass

    def user_summary(self, task_id: str) -> str:
        """用户可见摘要（≤50字），用于恢复前确认"""
        t = self._tasks.get(task_id)
        if not t:
            return ""
        intent = (t.get("intent_summary") or "").strip()
        status = t.get("status", "paused")
        prefix = f"[{status}] "
        max_intent = USER_SUMMARY_MAX_CHARS - len(prefix)
        if len(intent) > max_intent:
            intent = intent[:max_intent]
        return prefix + intent

    # ── 生命周期 ────────────────────────────────────────────
    def begin(self, intent_summary: str, completion_criteria: str = "",
              pending_items: Optional[List[str]] = None,
              parent_task_id: Optional[str] = None,
              context: Optional[Dict] = None) -> Dict[str, Any]:
        """启而探：创建新任务（含嵌套深度保护）"""
        intent_summary = (intent_summary or "").strip()
        if not intent_summary:
            intent_summary = "未命名任务"
        if parent_task_id:
            parent = self._tasks.get(parent_task_id)
            if not parent:
                return {"ok": False, "error": "parent_not_found",
                        "reason": f"父任务不存在: {parent_task_id}"}
            # 溢出保护：父任务深度达到第3层时，子任务将是第4层 → 拒绝
            # [S5-07 · S29] 以任务树为准计算深度：nested_depth_by_tree[root] + 1
            _root = self.root_of(parent_task_id)
            _tree = self._load_nested_tree()
            # [S5-07 补丁2] 深度以该树活跃任务为准：已关闭的深分支不占预算
            _base = self._open_tree_depth(_root)
            if _base < 0:
                _base = int(_tree.get(_root, self.nest_depth(parent_task_id) - 1) or 0)
            _th = 3
            try:
                _thp = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                                    "var", "state", "thresholds.json")
                if os.path.isfile(_thp):
                    with open(_thp, "r", encoding="utf-8") as _f:
                        _t = json.load(_f)
                    _th = int((_t.get("nested") or {}).get("max_depth", 3) or 3)
            except Exception:
                _th = 3
            # 层数口径：max_depth 是**层数上限（含根层）**，根=第1层(depth 0)
            #   ⇒ 允许的最大 depth = max_depth - 1；与旧实现「父任务到第3层即拒绝第4层」等价。
            if (_base + 1) >= _th:
                try:
                    from evo.audit_v131 import write_audit as _wa
                    _wa("nested_overflow", "governor", "codex.type=constancy",
                        round_id=0, severity="warn",
                        extra={"task_id": parent_task_id, "parent_depth": _base,
                               "max_depth": _th, "error_code": "NESTED_OVERFLOW"})
                except Exception:
                    pass
                return {"ok": False, "error": "nested_overflow",
                        "error_code": "NESTED_OVERFLOW",
                        "reason": "任务树深度将超过 max_depth=%d，恒常门拒绝创建新子任务，由父任务自行消化或放弃该子目标" % _th,
                        "task_id": parent_task_id, "root_task_id": _root, "depth": _base + 1}
        task_id = self._gen_task_id()
        task = {
            "task_id": task_id,
            "intent_summary": intent_summary[:500],
            "completion_criteria": (completion_criteria or "")[:2000],
            "status": "paused",          # 新建即挂起，等待入口恢复确认
            "pending_items": [str(x)[:200] for x in (pending_items or [])][:20],
            "parent_task_id": parent_task_id or "",
            "blocker_report": "",
            "created_at": self._now_iso(),
            "updated_at": self._now_iso(),
            "context": {k: str(v)[:200] for k, v in (context or {}).items()},
            "resume_count": 0,
        }
        # [S5-07 · S29] 建树：根任务 depth=0；子任务 = 父所在树 depth + 1
        try:
            if parent_task_id:
                _root = self.root_of(parent_task_id)
                _tree0 = self._load_nested_tree()
                # [S5-07 补丁3] 与溢出检查同口径：活跃任务深度为基
                _base0 = self._open_tree_depth(_root)
                if _base0 < 0:
                    _base0 = int(_tree0.get(_root, self.nest_depth(parent_task_id) - 1) or 0)
                _depth = _base0 + 1
            else:
                _root = task_id
                _depth = 0
            task["root_task_id"] = _root
            task["nested_depth_tree"] = _depth
            _tree1 = self._load_nested_tree()
            if parent_task_id:
                _tree1[_root] = max(int(_tree1.get(_root, 0) or 0), _depth)
            else:
                _tree1[_root] = 0
            self._save_nested_tree(_tree1, prune=False)
        except Exception:
            pass
        self._tasks[task_id] = task
        self._save()
        return {"ok": True, "task_id": task_id, "task": task,
                "root_task_id": task.get("root_task_id"),
                "nested_depth_by_tree": task.get("nested_depth_tree")}

    # ── 冷存储与快照分级（定稿第七章：Token 上限 16k + 快照全集 30 个 + 冷存储指针）──
    def _cold_store_path(self) -> str:
        return self._path.replace("constancy_tasks.json", "constancy_cold_store.json")

    def _load_cold_store(self) -> Dict[str, Dict[str, Any]]:
        try:
            if os.path.exists(self._cold_store_path()):
                with open(self._cold_store_path(), "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return {}

    def _save_cold_store(self, store: Dict[str, Dict[str, Any]]) -> None:
        try:
            os.makedirs(os.path.dirname(self._cold_store_path()), exist_ok=True)
            tmp = self._cold_store_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(store, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._cold_store_path())
        except Exception:
            pass

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        """中文 1 字 ≈ 1 token，英文按 4 字符 ≈ 1 token（16k 上限的可配置近似）"""
        if not text:
            return 0
        cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
        other = len(text) - cjk
        return cjk + other // 4

    def snapshot_token_count(self, task_id: str) -> int:
        """活跃恢复快照 token 估算（intent + criteria + pending + blocker + context）"""
        t = self._tasks.get(task_id)
        if not t:
            return 0
        parts = [
            t.get("intent_summary", "") or "",
            t.get("completion_criteria", "") or "",
            " ".join(t.get("pending_items") or []),
            t.get("blocker_report", "") or "",
            json.dumps(t.get("context") or {}, ensure_ascii=False),
        ]
        return sum(self._estimate_tokens(x) for x in parts)

    def _recent_tids(self, count: int = SNAPSHOT_RETENTION_COUNT) -> set:
        """[P1-6 2026-10-04 全去时间化] 认知层**条数窗**：按 updated_at → created_at 倒序，
        返回最新 count 个 task_id。用于替代原「30 天」时间窗（不再读时钟）。"""
        ordered = sorted(self._tasks.items(),
                         key=lambda kv: kv[1].get("updated_at", kv[1].get("created_at", "")),
                         reverse=True)
        return {tid for tid, _ in ordered[:count]}

    def archive_old_snapshots(self, full_keep: int = SNAPSHOT_FULL_KEEP) -> int:
        """快照全集保留最近 full_keep 个任务；更早快照压缩为核心字段并归档冷存储。
        压缩保留 task_id / intent_summary(50字) / status / completion_criteria，完整快照存入冷存储。"""
        store = self._load_cold_store()
        ordered = sorted(self._tasks.items(),
                         key=lambda kv: kv[1].get("updated_at", kv[1].get("created_at", "")),
                         reverse=True)
        archived = 0
        for tid, t in ordered[full_keep:]:
            if t.get("cold_stored"):
                continue
            store[tid] = dict(t)
            self._tasks[tid] = {
                "task_id": tid,
                "intent_summary": (t.get("intent_summary") or "")[:50],
                "status": t.get("status", "paused"),
                "completion_criteria": (t.get("completion_criteria") or "")[:2000],
                "cold_stored": True,
                "archived_at": self._now_iso(),
            }
            archived += 1
        if archived:
            self._save_cold_store(store)
            self._save()
        return archived

    # ── 会话绑定与收口（2026-09-13 受权实施·恒常门任务资格闸门配套）────
    # 旧行为：写侧每轮无条件 begin ⇒ 一条用户消息 = 一条任务，下一轮 suspend 上一条，
    # 实测台账 933 条而真正恢复过仅 2 条（结构性只进不出）。现补两级：
    #   ① 资格闸门（仅多轮目标语义立项，见 main.constancy_goal_gate）
    #   ② 会话绑定 + 会话结束自动收口（未续接任务不跨会话占待办）
    SESSION_KEEP_DAYS = 30
    SESSION_KEEP_COUNT = 100   # [P1-6 2026-10-04 全去时间化] 会话记录条数窗（原 30 天）

    def _sessions_path(self) -> str:
        base = "constancy_tasks.json"
        if base in self._path:
            return self._path.replace(base, "constancy_sessions.json")
        return self._path + ".sessions.json"

    def _load_sessions(self) -> Dict[str, Any]:
        try:
            p = self._sessions_path()
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("sessions"), dict):
                    return data
        except Exception:
            pass
        return {"current": "", "sessions": {}}

    def _save_sessions(self, data: Dict[str, Any]) -> None:
        try:
            p = self._sessions_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, p)
        except Exception:
            pass

    def bind_session(self, session_id: str, task_id: str) -> bool:
        """会话绑定：同会话后续轮次续接该任务，不再逐轮新建（每会话每目标一条任务）"""
        sid, tid = str(session_id or "").strip(), str(task_id or "").strip()
        if not sid or not tid:
            return False
        try:
            data = self._load_sessions()
            sess = data.setdefault("sessions", {})
            rec = sess.setdefault(sid, {"task_ids": [], "last_seen": ""})
            ids = rec.setdefault("task_ids", [])
            if tid not in ids:
                ids.append(tid)
                rec["task_ids"] = ids[-50:]
            rec["last_seen"] = self._now_iso()
            data["current"] = sid
            self._save_sessions(data)
            return True
        except Exception:
            return False

    @staticmethod
    def acceptance_evidence(task: Dict[str, Any]) -> Dict[str, Any]:
        """Return durable completion evidence, or an empty dict."""
        context = task.get("context") if isinstance(task.get("context"), dict) else {}
        validation = task.get("last_validation")
        if isinstance(validation, dict) and validation.get("status") == "passed":
            return {
                "kind": "validation",
                "validation_id": validation.get("validation_id", ""),
                "state_hash": validation.get("state_hash", ""),
            }
        if context.get("acceptance_confirmed") is True:
            return {
                "kind": "user-confirmation",
                "confirmed_at": context.get("acceptance_confirmed_at", ""),
            }
        return {}

    def session_sync(self, session_id: str, close_reason: str = "") -> str:
        """会话级收口：会话切换 → 上一会话遗留的未续接任务自动收口。
        返回本会话绑定的存活（paused/blocked）任务 id；无则 ""。
        """
        sid = str(session_id or "").strip()
        if not sid:
            return ""
        data = self._load_sessions()
        sess = data.setdefault("sessions", {})
        now_iso = self._now_iso()
        changed = False
        _deferred = []        # [S5 收尾补丁] 本函数改挂起而非收口的任务（可审计）
        # 1) 收口其它会话遗留的存活任务（会话已结束）
        for other, rec in list(sess.items()):
            if other == sid:
                continue
            for tid in list((rec or {}).get("task_ids") or []):
                t = self._tasks.get(tid)
                if t and t.get("status") in _RECOVERABLE_STATUSES:
                    _acceptance = self.acceptance_evidence(t)
                    if _acceptance:
                        t["status"] = "completed"
                        t["completed_at"] = now_iso
                        t["completion_reason"] = str(
                            close_reason or "validated task closed with session")[:500]
                        t["acceptance_evidence"] = _acceptance
                        t["updated_at"] = now_iso
                        changed = True
                        continue
                    # A different session becoming active is not proof that this
                    # recoverable task was abandoned. Concurrent Codex threads
                    # share this registry, so leave unfinished work resumable and
                    # let an explicit task close decide its terminal state.
                    _deferred.append({"task_id": tid, "at": now_iso,
                                      "status": t.get("status"),
                                      "reason": "other_session_active"})
        # 2) [P1-6 2026-10-04 全去时间化] 会话记录清理改为**条数窗**：保留最近 SESSION_KEEP_COUNT 个
        #    会话（按 last_seen 倒序），替代原「30 天」时间窗，不再读时钟。
        _others = [o for o in sess.keys() if o != sid]
        if len(_others) > self.SESSION_KEEP_COUNT:
            _others.sort(key=lambda o: str((sess.get(o) or {}).get("last_seen") or ""), reverse=True)
            for other in _others[self.SESSION_KEEP_COUNT:]:
                sess.pop(other, None)
        # 3) 本会话在办任务
        rec = sess.setdefault(sid, {"task_ids": [], "last_seen": ""})
        rec["last_seen"] = now_iso
        live = ""
        for tid in list(rec.get("task_ids") or []):
            t = self._tasks.get(tid)
            if t and t.get("status") in _RECOVERABLE_STATUSES:
                live = tid
                break
        data["current"] = sid
        if changed:
            self._save()
        if _deferred:
            _log = data.setdefault("session_close_deferred", [])
            if isinstance(_log, list):
                _log.extend(_deferred)
                data["session_close_deferred"] = _log[-50:]
        self._save_sessions(data)
        return live

    def _cold_pointer(self, task: Dict[str, Any]) -> Dict[str, Any]:
        """冷存储指针：仅加载核心字段（详细日志按需 RAG 检索）"""
        return {
            "task_id": task.get("task_id", ""),
            "intent_summary": (task.get("intent_summary") or "")[:50],
            "status": task.get("status", "paused"),
            "completion_criteria": (task.get("completion_criteria") or "")[:2000],
            "cold_stored": True,
            "token_count": self.snapshot_token_count(task.get("task_id", "")),
            "bulk_hint": "任务信息量较大，恢复后可能需要分批加载",
        }

    def find_recoverable(self) -> List[Dict[str, Any]]:
        """续而接：检索未完成且未超时的 task_id（v3.9.4 按 goal 聚合：
        goal 条目展示为「目标 + N 条子任务」，交易主线/子任务不再散落多条）"""
        now = datetime.datetime.now()
        _recent_ids = self._recent_tids()   # [P1-6] 认知层条数窗（替代原 30 天时间窗）
        raw = []
        for tid, t in self._tasks.items():
            if t.get("status") not in _RECOVERABLE_STATUSES:
                continue
            # [2026-09-13] 冷存储=已归档，不再作为「未完成待办」返回。
            # 病根：archive_old_snapshots 把超出 30 条活跃窗口的任务压缩入冷库后，status 仍为
            # paused/blocked ⇒ find_recoverable 仍把它当待办返回，而入口只显示前 3 条
            # ⇒ 清完 3 条又冒 3 条（实测池 44 条 / 窗口 3 条），观感为「越用越多」。
            # 注：只跳**原始** cold_stored（归档）；超长快照经 _cold_pointer 转指针者不受影响
            #     （_cold_pointer 作用于副本 t_copy，不写回 self._tasks）。
            if t.get("cold_stored"):
                continue
            # [F3甲] 复活缓冲期内不返回为「最近可恢复任务」（冷却期结束自动恢复参与排序）
            try:
                _cd = int(t.get("revive_cooldown_until_round", 0) or 0)
                if _cd and self._round_now() < _cd:
                    continue
            except Exception:
                pass
            # [P1-6] 不在最新 SNAPSHOT_RETENTION_COUNT 条内 ⇒ 不返回为待办（原 age > 30 天）
            if tid not in _recent_ids:
                continue
            t_copy = dict(t)
            # goal 条目键本身即 task_id（历史 goal 快照未冗余该字段），补全防展示空 id
            if not t_copy.get("task_id"):
                t_copy["task_id"] = tid
            # 定稿第七章：活跃恢复快照 Token 上限 → 超限自动转为冷存储指针（仅加载摘要）
            if self.snapshot_token_count(tid) > SNAPSHOT_TOKEN_LIMIT:
                t_copy = self._cold_pointer(t_copy)
                if not t_copy.get("task_id"):
                    t_copy["task_id"] = tid
            raw.append(t_copy)
        raw.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
        return self._aggregate_by_goal(raw)

    def _aggregate_by_goal(self, tasks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """v3.9.4：按 goal_id 聚合可恢复任务。goal 条目携带 goal_children /
        goal_child_count，入口展示为「目标 + 子任务数」，其余任务保持原样。"""
        goals, children, standalone = {}, [], []
        for t in tasks:
            gid = t.get("goal_id") or ""
            if gid and t.get("task_id") == gid:
                goals[gid] = t
            elif gid:
                children.append(t)
            else:
                standalone.append(t)
        out = []
        for gid, g in goals.items():
            g2 = dict(g)
            g_c = [c for c in children if c.get("goal_id") == gid]
            g2["goal_children"] = g_c
            g2["goal_child_count"] = len(g_c)
            out.append(g2)
        out.extend(standalone)
        out.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
        return out

    _FUZZY_STOP_WORDS = ("恢复", "继续", "那个", "这个", "请", "帮我", "把", "去",
                       "一下", "任务", "然后", "再", "接着", "我们", "我", "要")

    @classmethod
    def _intent_score(cls, query: str, text: str) -> float:
        """轻量意图相似度（零依赖）：连续词块覆盖度 75% + 序列相似度 25%。

        覆盖度 = 查询中被目标文本以 ≥2 字符连续片段命中的字符占比；
        先剔除引导停用词（恢复/继续/那个/任务等），减少噪音稀释。
        """
        if not query or not text:
            return 0.0
        q = query.lower()
        t = text.lower()[:300]  # 截断防超长文本拖慢 O(n*m)
        for w in cls._FUZZY_STOP_WORDS:
            q = q.replace(w, " ")
        q = "".join(q.split())
        if not q:
            return 0.0
        n, m = len(q), len(t)
        covered = [False] * n
        for i in range(n):
            if covered[i]:
                continue
            best = 0
            for j in range(m):
                k = 0
                while i + k < n and j + k < m and q[i + k] == t[j + k]:
                    k += 1
                if k > best:
                    best = k
            if best >= 2:
                for x in range(best):
                    if i + x < n:
                        covered[i + x] = True
        cov = sum(covered) / n if n else 0.0
        seq = difflib.SequenceMatcher(None, q, t).ratio()
        return round(0.75 * cov + 0.25 * seq, 3)

    def find_by_intent(self, text: str, top_k: int = 5,
                       shalou_fallback: bool = True) -> List[Dict[str, Any]]:
        """续而接·模糊查找：按意图关键词/相似度检索可恢复任务（paused/blocked 未超时）。

        用于自然语言恢复（无 task_id 时）：用户说「恢复模拟任务」，
        依 intent_summary 打分返回 top 候选；是否真正恢复由调用方按置信度+用户确认裁决。
        v3.9.2：空壳任务（自动立项目快照）降权 ×0.5；无高置信候选时降级 Shalou
        语义检索（kind=memory 片段候选，仅供定位意图，不自动恢复）。
        """
        if not text or not text.strip():
            return []
        now = datetime.datetime.now()
        _recent_ids = self._recent_tids()   # [P1-6] 认知层条数窗（替代原 30 天时间窗）
        scored = []
        for tid, t in self._tasks.items():
            if t.get("status") not in _RECOVERABLE_STATUSES:
                continue
            updated = t.get("updated_at", "")
            try:
                age = (now - datetime.datetime.fromisoformat(updated)).days
            except Exception:
                age = 0
            # [P1-6] 不在最新 SNAPSHOT_RETENTION_COUNT 条内 ⇒ 不参与模糊查找（原 age > 30 天）
            if tid not in _recent_ids:
                continue
            summary = t.get("intent_summary", "") or ""
            criteria = t.get("completion_criteria", "") or ""
            match_text = (summary + " " + criteria).strip()
            score = self._intent_score(text, match_text)
            if score <= 0:
                continue
            # v3.9.2 空壳降权：自动立项快照（intent==criteria 且无待办）≠ 真实可恢复任务
            if summary.strip() == criteria.strip() and not (t.get("pending_items") or []):
                score = round(score * 0.5, 3)
            # v3.9.3 候选附带核心三件套（summary + completion_criteria + pending_items），
            # 供调用方在「多候选待确认」时直接展示任务全貌，避免助手翻文件重建上下文
            scored.append({"task_id": tid,
                           "summary": summary[:USER_SUMMARY_MAX_CHARS],
                           "score": score,
                           "completion_criteria": criteria[:120],
                           "pending_items": [str(x)[:60] for x in (t.get("pending_items") or [])][:3]})
        scored.sort(key=lambda x: (-x["score"], x["task_id"]))
        # v3.9.2 Shalou 兜底：无高置信候选时降级语义检索（raw_chat/codex 空间）
        if shalou_fallback:
            _high_conf = False
            if scored:
                _best = scored[0]
                _high_conf = (_best["score"] >= 0.30 and
                              (len(scored) < 2 or _best["score"] - scored[1]["score"] >= 0.15))
            if not _high_conf:
                scored.extend(self._shalou_fallback(text, top_k))
                scored.sort(key=lambda x: (-x["score"], x.get("task_id", "")))
        return scored[:top_k]

    @staticmethod
    def _shalou_fallback(text: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """Shalou 语义检索兜底（v3.9.2）：模糊匹配无高置信任务候选时，检索
        raw_chat/codex 空间命中片段作为候选上下文提示（kind=memory、无 task_id，
        调用方只可提示、不可自动恢复）。失败/超时返回空，不阻塞主流程。
        """
        try:
            from shalou.diegin_integration import memory_search
            hits = memory_search(
                text,
                max_results=top_k,
                purpose="constancy",
            ) or []
        except Exception:
            return []
        out = []
        seen = set()
        for h in hits:
            if not isinstance(h, dict):
                continue
            snippet = str(h.get("text", "")).strip()
            if not snippet:
                continue
            # raw_chat/codex 双空间会命中同一聊天快照 → 按文本去重（保留首个更高分）
            if snippet in seen:
                continue
            seen.add(snippet)
            out.append({"kind": "memory",
                        "task_id": "",
                        "summary": snippet[:USER_SUMMARY_MAX_CHARS],
                        "text": snippet[:120],
                        "space": str(h.get("space", "codex"))[:16],
                        "score": round(float(h.get("score", 0) or 0), 3)})
        out.sort(key=lambda x: (-x["score"], x.get("task_id", "")))
        return out[:top_k]

    def snapshot(self, task_id: str) -> Dict[str, Any]:
        """状态摘要（含完成标准、阻塞报告、待办清单）"""
        return dict(self._tasks.get(task_id) or {})

    def suspend(self, task_id: str, reason: str = "") -> bool:
        """断而存：任务中断/切换时挂起并生成状态摘要"""
        t = self._tasks.get(task_id)
        if not t:
            return False
        t["status"] = "paused"
        t["updated_at"] = self._now_iso()
        if reason:
            t["last_pause_reason"] = str(reason)[:500]
        self._save()
        return True

    def complete(self, task_id: str, reason: str = "",
                 acceptance_evidence: Optional[Dict[str, Any]] = None) -> bool:
        t = self._tasks.get(task_id)
        if not t:
            return False
        if acceptance_evidence is None:
            acceptance_evidence = self.acceptance_evidence(t)
        t["status"] = "completed"
        _ts = self._now_iso()
        t["completed_at"] = _ts
        t["updated_at"] = _ts
        if reason:
            t["completion_reason"] = str(reason)[:500]
        if acceptance_evidence:
            t["acceptance_evidence"] = dict(acceptance_evidence)
        self._save()
        self._prune_tree_quiet()   # [S5-07] 任务树无活跃任务则删根键
        return True

    def abandon(self, task_id: str, reason: str = "") -> bool:
        t = self._tasks.get(task_id)
        if not t:
            return False
        t["status"] = "abandoned"
        _ts = self._now_iso()
        t["abandoned_at"] = _ts
        t["updated_at"] = _ts
        if reason:
            t["abandon_reason"] = str(reason)[:500]
        self._save()
        self._prune_tree_quiet()   # [S5-07] 任务树无活跃任务则删根键
        return True

    def block(self, task_id: str, blocker_report: str) -> bool:
        """子任务受阻：status=blocked + blocker_report，上报父任务"""
        t = self._tasks.get(task_id)
        if not t:
            return False
        t["status"] = "blocked"
        t["blocker_report"] = str(blocker_report)[:2000]
        t["updated_at"] = self._now_iso()
        self._save()
        # 阻塞证据上报父任务
        parent = t.get("parent_task_id")
        if parent and parent in self._tasks:
            self._tasks[parent]["blocker_report"] = str(blocker_report)[:2000]
            self._tasks[parent]["updated_at"] = self._now_iso()
            self._save()
        return True

    def resume(self, task_id: str) -> bool:
        """续而接：用户确认后恢复任务（completed/abandoned 永不自动恢复）"""
        t = self._tasks.get(task_id)
        if not t:
            return False
        if t.get("status") in _TERMINAL_STATUSES:
            return False
        t["status"] = "paused"  # 恢复后进入执行态，仍以 paused 标记待执行
        t["resume_count"] = int(t.get("resume_count", 0) or 0) + 1
        # [S5-07] 切换任务：nested_depth = nested_depth_by_tree[current_root]
        t["nested_depth"] = self.nested_depth_by_tree(task_id)
        t["updated_at"] = self._now_iso()
        self._save()
        return True
    def restore(self, task_id, reason='', round_id=0, authorize_round=None, force=False):
        # [v1.3.1 S4b] 显式恢复通道（沙漏 4.2 restore_task 落地）。
        #   与 resume 的差别: resume 只认 paused/blocked（abandoned 永不自动恢复）;
        #   本通道是**已裁决**的显式恢复, 仅用于「阻塞根因已由 WAL 通道接管」的历史任务。
        t = self._tasks.get(task_id)
        if not t:
            return False
        if t.get('status') not in ('abandoned', 'blocked', 'paused'):
            return False
        if (not authorize_round) and (not force):
            return False
        t['status'] = 'paused'
        t['revive_count'] = int(t.get('revive_count', 0) or 0) + 1
        t['revive_round'] = int(round_id or 0)
        t['revive_reason'] = str(reason)[:500]
        t['revive_authorized_by'] = 'force' if force else 'user_ruling'
        t['revive_authorize_round'] = authorize_round
        # [F3甲 · S5 前置补丁] 复活缓冲期：刚复活的任务在冷却期内不参与「最近可恢复任务」排序。
        #   否则它必然成为 updated_at 最新者，下一次工具失败（record_error 的恒常门联动）就会把它
        #   打回 blocked —— 实测 2026-10-16 22:05 复活、22:09 即被打回。
        t['revive_cooldown_until_round'] = int(round_id or 0) + int(REVIVE_COOLDOWN_ROUNDS)
        t['revive_cooldown_rounds'] = int(REVIVE_COOLDOWN_ROUNDS)
        # [S5-07] 切换任务（显式恢复通道）：读任务树深度
        t['nested_depth'] = self.nested_depth_by_tree(task_id)
        t['updated_at'] = self._now_iso()
        self._save()
        return True


    @staticmethod
    def task_age_days(tid: str, t: Dict[str, Any],
                      now: "datetime.datetime | None" = None) -> int:
        """任务年龄（天）—— 清理与归档共用口径。

        [2026-09-13 修复] 原实现只读 updated_at 且解析失败即 age=0
        ⇒ 实测 205 条无 updated_at、900 条无 created_at，这批任务被**永久豁免**清理，
        清理机制接了线却从不生效。现三级回退：updated_at → created_at → task_id 内嵌日期。
        """
        if now is None:
            now = datetime.datetime.now()
        for key in ("updated_at", "created_at"):
            v = t.get(key) or ""
            if not v:
                continue
            try:
                return (now - datetime.datetime.fromisoformat(v)).days
            except Exception:
                continue
        m = re.match(r"task_(\d{8})_", str(tid or ""))
        if m:
            try:
                return (now - datetime.datetime.strptime(m.group(1), "%Y%m%d")).days
            except Exception:
                pass
        return 0

    def find_in_cooldown(self) -> List[Dict[str, Any]]:
        """[F3甲] 复活缓冲期内的任务（不在 find_recoverable 返回里，但可观测，不隐形）。"""
        out = []
        for tid, t in self._tasks.items():
            if not isinstance(t, dict):
                continue
            if str(t.get("status", "") or "") not in ("paused", "blocked"):
                continue
            try:
                _cd = int(t.get("revive_cooldown_until_round", 0) or 0)
            except Exception:
                _cd = 0
            if _cd and self._round_now() < _cd:
                out.append({"task_id": tid, "status": t.get("status"),
                            "revive_cooldown_until_round": _cd,
                            "revive_count": t.get("revive_count")})
        return out

    def cleanup_expired(self, max_count: int = SNAPSHOT_RETENTION_COUNT,
                        batch: int = 50) -> int:
        """[P1-6 2026-10-04 全去时间化] 保留期**分层**清理（替代原「30 天超时」）：

        * 认知层：按**条数窗**保留最近 max_count 条（`_recent_tids`）；
        * 运维层：超窗条目**先冷存再淘汰** —— 先写冷存储（不丢数据），再回写 `status="expired"` 指针；
        * 分优先级、每次最多 batch 条（防一次清空）；已是冷指针者直接从活跃表淘汰。
        返回本轮淘汰条数。
        """
        _recent = self._recent_tids(max_count)
        over = [(tid, t) for tid, t in self._tasks.items() if tid not in _recent]
        if not over:
            return 0
        # 最旧优先（按 updated_at → created_at 升序）
        over.sort(key=lambda kv: kv[1].get("updated_at", kv[1].get("created_at", "")))
        store = self._load_cold_store()
        evicted = 0
        for tid, t in over[:max(1, batch)]:
            if not t.get("cold_stored"):
                store[tid] = dict(t)          # ① 先冷存（保数据）
            self._tasks[tid] = {              # ② 再淘汰为 expired 指针（认知层保留逻辑状态）
                "task_id": tid,
                "intent_summary": (t.get("intent_summary") or "")[:50],
                "status": "expired",
                "completion_criteria": (t.get("completion_criteria") or "")[:2000],
                "cold_stored": True,
                "expired_at": self._now_iso(),
            }
            evicted += 1
        if evicted:
            self._save_cold_store(store)
            self._save()
        return evicted

    def terminal_stats(self) -> Dict[str, int]:
        """Return independent terminal-state counts without rewriting history."""
        counts = {
            "completed": 0,
            "abandoned": 0,
            "expired": 0,
            "active": 0,
            "other": 0,
        }
        for task in self._tasks.values():
            if not isinstance(task, dict):
                counts["other"] += 1
                continue
            status = str(task.get("status", "") or "")
            if status in ("completed", "abandoned", "expired"):
                counts[status] += 1
            elif status in ("paused", "blocked", "active"):
                counts["active"] += 1
            else:
                counts["other"] += 1
        return counts

    def get_status(self) -> Dict[str, Any]:
        recoverable = self.find_recoverable()
        return {
            "principle": "持存·恒常门",
            "total_tasks": len(self._tasks),
            "recoverable": len(recoverable),
            "recoverable_tasks": [
                {"task_id": t["task_id"], "status": t.get("status"),
                 "summary": self.user_summary(t["task_id"]),
                 "updated_at": t.get("updated_at", "")}
                for t in recoverable
            ],
            "terminal_stats": self.terminal_stats(),
            "snapshot_retention_days": SNAPSHOT_RETENTION_DAYS,
            "snapshot_retention_count": SNAPSHOT_RETENTION_COUNT,
            "max_nest_depth": declared_max_nest_depth(),
        }


_inst: Optional[TaskRegistry] = None


def get_constancy() -> TaskRegistry:
    global _inst
    if _inst is None:
        _inst = TaskRegistry()
    return _inst
