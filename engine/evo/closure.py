"""closure.py - 止观门（完形律）
事毕则封存 -> 投入即清零 -> 不恋战，不内耗
职责：任务完成检测、认知封存、归档管理
"""

import datetime
import hashlib
import json
import os
from typing import Dict, List, Optional

_CLOSURE_DIR = None

def _get_closure_dir():
    global _CLOSURE_DIR
    if _CLOSURE_DIR is None:
        _CLOSURE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                                    "var", "state")
    return _CLOSURE_DIR


def _current_round(round_no=None):
    try:
        parsed = int(round_no)
        if parsed > 0:
            return parsed
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        try:
            from .engine_state import get_engine_state
        except ImportError:
            from engine_state import get_engine_state
        value = get_engine_state("/runtime/current_round_id").get("value")
        parsed = int(value)
        if parsed > 0:
            return parsed
    except Exception:
        pass
    try:
        with open(os.path.join(_get_closure_dir(), "self_mirror.json"), encoding="utf-8") as f:
            parsed = int((json.load(f) or {}).get("round"))
        return parsed if parsed > 0 else 0
    except Exception:
        return 0


def _emit_task_sealed(event_type, extra):
    try:
        try:
            from . import audit_v131 as audit
        except ImportError:
            import audit_v131 as audit
        return audit.write_audit(
            str(event_type or "task_sealed"),
            source="closure",
            target=str(extra.get("package_id") or "codex_package"),
            round_id=extra.get("round_id"),
            severity="info",
            client_request_id=str(extra.get("client_request_id") or ""),
            extra=extra,
        )
    except Exception as exc:
        return {"ack": False, "error_code": type(exc).__name__}

class ClosureGate:
    """止观门 - 完形律执行器（2026-08-12 律令九章定稿：状态摘要四态 + 只读快照 + 封存后只读豁免权）"""

    # 定稿第八章：状态摘要四态
    VALID_STATUSES = ("completed", "abandoned", "paused", "blocked")

    def __init__(self):
        self._archive_path = os.path.join(_get_closure_dir(), "dgen_archive.json")
        self._session_path = os.path.join(_get_closure_dir(), "dgen_session.json")
        self._open_items = []
        self._closed_items = []
        self._load_state()

    def _load_state(self):
        if os.path.exists(self._archive_path):
            try:
                with open(self._archive_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self._closed_items = data if isinstance(data, list) else []
            except Exception:
                self._closed_items = []

    def _save_archive(self):
        os.makedirs(os.path.dirname(self._archive_path), exist_ok=True)
        with open(self._archive_path, "w", encoding="utf-8") as f:
            json.dump(self._closed_items, f, ensure_ascii=False, indent=2)

    def open(self, item_id, description, context=None, round_no=None):
        now = datetime.datetime.now().isoformat()
        entry = {
            "id": item_id,
            "description": description[:100],
            "opened_at": now,
            "status": "open",
            "context": context or {}
        }
        # [ACC-OPS-127 2026-10-14] 物化**轮次戳**，供 `cleanup_old` 走轮次口径（原只有日历）
        if round_no:
            try:
                entry["opened_round"] = int(round_no)
            except Exception:
                pass
        self._open_items = [i for i in self._open_items if i["id"] != item_id]
        self._open_items.append(entry)
        return entry

    def close(self, item_id, summary="", result="completed", learnings=None,
              status="completed", intent_summary="", completion_criteria="",
              pending_items=None, parent_task_id="", snapshot=None, round_no=None,
              seal=False, seal_writer=None, audit_fn=None):
        now = datetime.datetime.now().isoformat()
        item = None
        self._open_items = [i for i in self._open_items if i["id"] != item_id]
        for i in self._closed_items:
            if i["id"] == item_id:
                item = i
                break
        if item is None:
            item = {"id": item_id, "description": summary[:100], "opened_at": now}
        item["closed_at"] = now
        # [ACC-OPS-127] 物化轮次戳（轮次口径清理的基准）
        if round_no:
            try:
                item["closed_round"] = int(round_no)
            except Exception:
                pass
        # 定稿四态：completed/abandoned/paused/blocked；旧数据兼容保留原值
        item["status"] = status if status in self.VALID_STATUSES else item.get("status", "completed")
        item["result"] = result
        item["summary"] = summary[:200] if summary else ""
        # 定稿第八章：状态摘要（task_id/intent_summary/completion_criteria/status/pending_items/parent_task_id）
        item["task_id"] = str(item_id)[:120]
        if intent_summary:
            item["intent_summary"] = str(intent_summary)[:500]
        if completion_criteria:
            item["completion_criteria"] = str(completion_criteria)[:2000]
        _pi = [str(x)[:200] for x in (pending_items or [])][:20] if pending_items else []
        if _pi:
            item["pending_items"] = _pi
        if parent_task_id:
            item["parent_task_id"] = str(parent_task_id)[:120]
        # 定稿第八章：执行轨迹只读快照（阻断记录/工具调用序列/裁决日志摘要）
        if snapshot:
            item["readonly_snapshot"] = {
                "block_records": [str(x)[:500] for x in (snapshot.get("block_records") or [])][:20],
                "tool_call_sequence": [str(x)[:500] for x in (snapshot.get("tool_call_sequence") or [])][:50],
                "arbitration_log": str(snapshot.get("arbitration_log") or "")[:2000],
            }
        # v3.7 封存打包 key learnings（止观门完形：事毕提炼可复用经验）
        _lk = learnings or []
        if isinstance(_lk, str):
            _lk = [_lk]
        item["learnings"] = [str(x)[:200] for x in _lk][:5] if _lk else []
        self._closed_items = [i for i in self._closed_items if i["id"] != item_id]
        self._closed_items.append(item)
        if seal:
            resolved_round = _current_round(
                round_no if round_no else item.get("closed_round")
            )
            seal_seed = {
                "task_id": str(item_id),
                "status": item.get("status") or "",
                "result": item.get("result") or "",
                "summary": item.get("summary") or "",
                "intent_summary": item.get("intent_summary") or "",
                "completion_criteria": item.get("completion_criteria") or "",
                "pending_items": item.get("pending_items") or [],
                "parent_task_id": item.get("parent_task_id") or "",
                "readonly_snapshot": item.get("readonly_snapshot") or {},
                "learnings": item.get("learnings") or [],
                "round_id": resolved_round,
            }
            digest = hashlib.sha256(
                json.dumps(
                    seal_seed,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()[:12]
            package_id = "codex_%d_%s" % (resolved_round, digest)
            previous = dict(item.get("seal") or {})
            seal_state = {
                "schema": "diegin.task_seal.v1",
                "package_id": package_id,
                "round_id": resolved_round,
            }
            if previous.get("package_id") == package_id and previous.get("written") is True:
                seal_state.update({
                    "written": True,
                    "uid": previous.get("uid") or package_id,
                    "reused": True,
                })
                writer_ack = {"ok": True, "uid": previous.get("uid") or package_id}
            else:
                package = {
                    "id": package_id,
                    "type": "封存包",
                    "content": {
                        "summary": item.get("summary") or "",
                        "task_id": str(item_id),
                        "status": item.get("status") or "",
                        "result": item.get("result") or "",
                        "intent_summary": item.get("intent_summary") or "",
                        "completion_criteria": item.get("completion_criteria") or "",
                        "pending_items": item.get("pending_items") or [],
                        "parent_task_id": item.get("parent_task_id") or "",
                        "readonly_snapshot": item.get("readonly_snapshot") or {},
                        "learnings": item.get("learnings") or [],
                        "closed_round": resolved_round,
                    },
                    "storage_tier": "hot",
                    "created_round": str(resolved_round),
                    "metadata": {
                        "schema": "shalou.codex.v1",
                        "writer": "W08",
                        "source": "closure",
                    },
                }
                try:
                    if seal_writer is None:
                        try:
                            from shalou.diegin_integration import (
                                memory_write_codex_package as seal_writer,
                            )
                        except ImportError:
                            from shalou.diegin_integration import (
                                memory_write_codex_package as _seal_writer,
                            )
                            seal_writer = _seal_writer
                    writer_ack = seal_writer(package) or {
                        "ok": False,
                        "error": "W08_empty_ack",
                    }
                except Exception as exc:
                    writer_ack = {
                        "ok": False,
                        "error": "W08_" + type(exc).__name__,
                    }
                seal_state["written"] = bool(writer_ack.get("ok"))
                seal_state["uid"] = writer_ack.get("uid") or package_id
                if writer_ack.get("ok"):
                    seal_state["written"] = True
                else:
                    seal_state["error"] = str(
                        writer_ack.get("error") or "W08_write_failed"
                    )[:160]

            previous_audit = dict(previous.get("audit") or {})
            if seal_state.get("written") is True:
                if previous.get("package_id") == package_id and previous_audit.get("ack") is True:
                    audit_ack = dict(previous_audit)
                    audit_ack["deduped"] = True
                elif resolved_round <= 0:
                    audit_ack = {
                        "ack": False,
                        "error_code": "ROUND_UNAVAILABLE",
                    }
                else:
                    extra = {
                        "round_id": resolved_round,
                        "client_request_id": "task_sealed:%s:%s"
                        % (package_id, resolved_round),
                        "package_id": package_id,
                        "task_id": str(item_id)[:160],
                        "task_status": item.get("status") or "",
                        "result": item.get("result") or "",
                    }
                    try:
                        audit_ack = (
                            audit_fn or _emit_task_sealed
                        )("task_sealed", extra) or {}
                    except Exception as exc:
                        audit_ack = {
                            "ack": False,
                            "error_code": type(exc).__name__,
                        }
                seal_state["audit"] = audit_ack
            else:
                seal_state["audit"] = {
                    "ack": False,
                    "error_code": "W08_NOT_WRITTEN",
                }
            item["seal_package_id"] = seal_state.get("package_id") or ""
            item["seal"] = seal_state
        self._save_archive()
        return item

    def export_readonly_snapshot(self, item_id):
        """封存后只读豁免权：供守三应急复盘只读访问执行轨迹快照。
        根因分析产出为独立新规则入库，不回溯修改已封存任务状态/完成标准。"""
        import copy
        for i in self._closed_items:
            if i["id"] == item_id:
                snap = i.get("readonly_snapshot")
                return copy.deepcopy(snap) if snap else None
        return None

    def is_closed(self, item_id):
        for i in self._closed_items:
            if i["id"] == item_id:
                return True
        return False

    def get_open_items(self):
        return list(self._open_items)

    def get_closed_count(self):
        return len(self._closed_items)

    def cleanup_old(self, max_age_days=30, max_rounds=0, round_no=0,
                    rounds_only=False):
        """止观门·封存件保留期清理（返回清理条数）。

        [ACC-OPS-127 2026-10-14] 去时钟（其三）：原实现**只有裸日历**（形参默认 30 天，调用点裸传 30），
        config 无对应键、也无轮次口径（与「零定时器」声明冲突；A122/A125 同族）。
        现口径 = **轮次优先 → 日历退化**：件带 `closed_round` 且本轮次可判 ⇒ 按轮次；
        不可判（无戳 / 轮次读不到）⇒ 退化日历 `max_age_days`。**绝不**把「不可判」当作「已超期」。
        """
        now = datetime.datetime.now()
        before = len(self._closed_items)
        cutoff = (now - datetime.timedelta(days=max_age_days)).isoformat()
        try:
            from round_ttl import ttl_expired as _ttl_exp_cl
        except Exception:
            try:
                from evo.round_ttl import ttl_expired as _ttl_exp_cl
            except Exception:
                _ttl_exp_cl = None
        _keep = []
        for i in self._closed_items:
            if max_rounds > 0 and round_no > 0 and _ttl_exp_cl is not None:
                _hit = _ttl_exp_cl(round_no, int(i.get("closed_round", 0) or 0), max_rounds)
                if _hit is True:
                    continue          # 轮次已超期 ⇒ 清理
                if _hit is False:
                    _keep.append(i)   # 轮次可判且未超期 ⇒ 保留（不看日历）
                    continue
                if rounds_only:
                    _keep.append(i)   # 严格轮次模式：无轮次戳 ⇒ 不可判，保留
                    continue
            if rounds_only:
                _keep.append(i)       # 严格轮次模式：不得退化到日历
                continue
            if i.get("closed_at", "") >= cutoff:
                _keep.append(i)
        self._closed_items = _keep
        after = len(self._closed_items)
        if before != after:
            self._save_archive()
        return before - after

    def get_status(self):
        return {
            "principle": "止观门·完形律",
            "open_items": len(self._open_items),
            "closed_items": len(self._closed_items),
            "recent_closed": self._closed_items[-5:] if self._closed_items else []
        }

_inst = None

def get_closure():
    global _inst
    if _inst is None:
        _inst = ClosureGate()
    return _inst
