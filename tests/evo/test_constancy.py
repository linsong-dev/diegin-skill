"""Tests for evo.constancy —— 持存·恒常门（任务续接）
四态生命周期 / 嵌套≤3 溢出保护 / 30天快照 / 恢复确认≤50字 / 终态不可恢复
"""
import os, sys, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "engine"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "engine", "evo"))
from evo import constancy
from evo.constancy import TaskRegistry, MAX_NEST_DEPTH, USER_SUMMARY_MAX_CHARS


def _make_registry(tmp_path, monkeypatch):
    target = os.path.join(str(tmp_path), "constancy_tasks.json")
    monkeypatch.setattr(constancy, "_get_tasks_path", lambda: target)
    return TaskRegistry()


def test_begin_creates_task(tmp_path, monkeypatch):
    reg = _make_registry(tmp_path, monkeypatch)
    r = reg.begin("完成白皮书九章化", "九章表+预策P0-P6")
    assert r["ok"] is True
    assert r["task_id"].startswith("task_")
    assert r["task"]["intent_summary"] == "完成白皮书九章化"
    assert r["task"]["status"] in ("paused", "active")


def test_lifecycle_four_statuses(tmp_path, monkeypatch):
    reg = _make_registry(tmp_path, monkeypatch)
    r = reg.begin("任务A")
    tid = r["task_id"]
    assert reg.suspend(tid) is True
    assert reg._tasks[tid]["status"] == "paused"
    assert reg.complete(tid) is True
    assert reg._tasks[tid]["status"] == "completed"
    r2 = reg.begin("任务B")
    tid2 = r2["task_id"]
    assert reg.block(tid2, "依赖缺失") is True
    assert reg._tasks[tid2]["status"] == "blocked"
    assert reg.abandon(tid2, "无意义") is True
    assert reg._tasks[tid2]["status"] == "abandoned"


def test_nested_overflow_protection(tmp_path, monkeypatch):
    reg = _make_registry(tmp_path, monkeypatch)
    r0 = reg.begin("根任务")
    r1 = reg.begin("子1", parent_task_id=r0["task_id"])
    r2 = reg.begin("子2", parent_task_id=r1["task_id"])
    assert reg.nest_depth(r0["task_id"]) == 1
    assert reg.nest_depth(r2["task_id"]) == 3
    r3 = reg.begin("子3", parent_task_id=r2["task_id"])
    assert r3["ok"] is False
    assert r3["error"] == "nested_overflow"


def test_find_recoverable_filters(tmp_path, monkeypatch):
    reg = _make_registry(tmp_path, monkeypatch)
    a = reg.begin("可恢复A")
    reg.suspend(a["task_id"])
    b = reg.begin("已完成B")
    reg.complete(b["task_id"])
    c = reg.begin("已放弃C")
    reg.abandon(c["task_id"])
    rec = reg.find_recoverable()
    ids = {t["task_id"] for t in rec}
    assert a["task_id"] in ids
    assert b["task_id"] not in ids
    assert c["task_id"] not in ids


def test_terminal_status_cannot_resume(tmp_path, monkeypatch):
    reg = _make_registry(tmp_path, monkeypatch)
    a = reg.begin("终态A")
    reg.complete(a["task_id"])
    assert reg.resume(a["task_id"]) is False
    b = reg.begin("终态B")
    reg.abandon(b["task_id"])
    assert reg.resume(b["task_id"]) is False


def test_session_close_preserves_validated_completion(tmp_path, monkeypatch):
    reg = _make_registry(tmp_path, monkeypatch)
    validated = reg.begin("validated task")["task_id"]
    unfinished = reg.begin("unfinished task")["task_id"]
    reg.bind_session("session-a", validated)
    reg.bind_session("session-a", unfinished)
    reg._tasks[validated]["last_validation"] = {
        "validation_id": "validation-1",
        "status": "passed",
        "state_hash": "abc123",
    }
    reg.session_sync("session-b", close_reason="switch")
    assert reg._tasks[validated]["status"] == "completed"
    assert reg._tasks[validated]["completed_at"]
    assert reg._tasks[validated]["acceptance_evidence"]["kind"] == "validation"
    assert reg._tasks[unfinished]["status"] == "paused"
    assert unfinished in {item["task_id"] for item in reg.find_recoverable()}
    deferred = reg._load_sessions().get("session_close_deferred") or []
    assert any(item.get("task_id") == unfinished and
               item.get("reason") == "other_session_active" for item in deferred)


def test_terminal_stats_are_independent(tmp_path, monkeypatch):
    reg = _make_registry(tmp_path, monkeypatch)
    completed = reg.begin("completed")["task_id"]
    abandoned = reg.begin("abandoned")["task_id"]
    expired = reg.begin("expired")["task_id"]
    active = reg.begin("active")["task_id"]
    reg.complete(completed, reason="accepted")
    reg.abandon(abandoned, reason="not accepted")
    reg._tasks[expired]["status"] = "expired"
    reg._tasks[expired]["expired_at"] = reg._now_iso()
    stats = reg.terminal_stats()
    assert stats == {
        "completed": 1,
        "abandoned": 1,
        "expired": 1,
        "active": 1,
        "other": 0,
    }
    assert reg._tasks[completed]["completion_reason"] == "accepted"
    assert reg._tasks[abandoned]["abandoned_at"]


def test_user_summary_within_50_chars(tmp_path, monkeypatch):
    reg = _make_registry(tmp_path, monkeypatch)
    long_intent = "这是一段非常长的任务意图描述，用于验证用户可见摘要必须被截断到五十个字以内并且加上状态前缀" * 2
    r = reg.begin(long_intent)
    s = reg.user_summary(r["task_id"])
    assert len(s) <= USER_SUMMARY_MAX_CHARS
    assert s.startswith("[")


def test_cleanup_expired_removes_stale(tmp_path, monkeypatch):
    reg = _make_registry(tmp_path, monkeypatch)
    a = reg.begin("过期暂停A")
    reg.suspend(a["task_id"])
    b = reg.begin("保留已完成B")
    reg.complete(b["task_id"])
    # Current contract is a count window, not a wall-clock age window.
    reg._tasks[a["task_id"]]["updated_at"] = "2000-01-01T00:00:00"
    removed = reg.cleanup_expired(max_count=1)
    assert removed == 1
    assert reg._tasks[a["task_id"]]["status"] == "expired"
    assert reg._tasks[a["task_id"]]["cold_stored"] is True
    assert a["task_id"] in reg._load_cold_store()
    assert b["task_id"] in reg._tasks
def test_find_by_intent_fuzzy_match(tmp_path, monkeypatch):
    """v3.9.1 模糊恢复：自然语言按意图检索可恢复任务（无 task_id）"""
    reg = _make_registry(tmp_path, monkeypatch)
    a = reg.begin("代码质量改进计划：15项到50项年度目标")
    reg.suspend(a["task_id"])
    b = reg.begin("三角洲行动游戏优化与ROG散热配置")
    reg.suspend(b["task_id"])
    c = reg.begin("已完成任务不参与匹配")
    reg.complete(c["task_id"])

    r1 = reg.find_by_intent("恢复代码质量改进那个任务")
    assert r1 and r1[0]["task_id"] == a["task_id"]
    assert r1[0]["score"] > 0
    assert len(r1[0]["summary"]) <= USER_SUMMARY_MAX_CHARS

    r2 = reg.find_by_intent("继续三角洲游戏优化")
    assert r2 and r2[0]["task_id"] == b["task_id"]

    r3 = reg.find_by_intent("已完成任务")
    assert all(t["task_id"] != c["task_id"] for t in r3)

    assert reg.find_by_intent("") == []
    assert reg.find_by_intent("   ") == []


def test_find_by_intent_score_order_and_topk(tmp_path, monkeypatch):
    """v3.9.1 模糊恢复：分数降序 + top_k 截断 + 最相似排前"""
    reg = _make_registry(tmp_path, monkeypatch)
    t1 = reg.begin("数据引擎开发与回归验证")
    reg.suspend(t1["task_id"])
    t2 = reg.begin("发布纪律与风险控制规则梳理")
    reg.suspend(t2["task_id"])
    t3 = reg.begin("开发文档整理与知识层对齐")
    reg.suspend(t3["task_id"])


    r = reg.find_by_intent("数据 引擎 开发", top_k=2)
    assert len(r) <= 2
    assert r[0]["score"] >= r[-1]["score"]
    assert r[0]["task_id"] == t1["task_id"]
    assert r[0]["task_id"] in (t1["task_id"], t2["task_id"])


def test_find_by_intent_hollow_downweight(tmp_path, monkeypatch):
    """v3.9.2 空壳降权：自动立项快照（intent==criteria 且无待办）分数 ×0.5，
    真实任务不被本对话消息快照抢占。"""
    reg = _make_registry(tmp_path, monkeypatch)
    _hollow_text = "迭进 文档 用迭进的 恢复率 0 关联 进行试试"
    hollow = reg.begin(_hollow_text, completion_criteria=_hollow_text)  # 自动立项快照：criteria==原话
    reg.suspend(hollow["task_id"])
    real = reg.begin("迭进文档改进 v2（十章版）：更新发布说明",
                     completion_criteria="发布说明十章化+校验",
                     pending_items=["更新发布说明"])
    reg.suspend(real["task_id"])
    r = reg.find_by_intent("恢复 迭进文档改进 任务", top_k=3, shalou_fallback=False)
    assert r and r[0]["task_id"] == real["task_id"]
    hollow_score = next(t["score"] for t in r if t["task_id"] == hollow["task_id"])
    real_score = next(t["score"] for t in r if t["task_id"] == real["task_id"])
    assert real_score > hollow_score



def test_find_by_intent_candidate_three_tuple(tmp_path, monkeypatch):
    """v3.9.3 候选附带三件套：summary + completion_criteria + pending_items，
    供多候选待确认时直接展示任务全貌，避免助手翻文件重建上下文。"""
    reg = _make_registry(tmp_path, monkeypatch)
    real = reg.begin("迭进文档改进 v2（十章版）：更新发布说明并执行校验",
                     completion_criteria="发布说明十章化+校验+README示例章节",
                     pending_items=["更新发布说明十章版", "整理回归样本", "运行发布校验"])
    reg.suspend(real["task_id"])
    other = reg.begin("性能优化任务")
    reg.suspend(other["task_id"])
    r = reg.find_by_intent("恢复 迭进文档改进 任务", top_k=3, shalou_fallback=False)
    assert r and r[0]["task_id"] == real["task_id"]
    assert "completion_criteria" in r[0]
    assert "pending_items" in r[0]
    assert "发布说明十章化" in r[0]["completion_criteria"]
    assert "更新发布说明十章版" in r[0]["pending_items"][0]
    # 裁剪控制：completion_criteria ≤120 字、pending 单条 ≤60 字、最多 3 条
    assert len(r[0]["completion_criteria"]) <= 120
    assert all(len(x) <= 60 for x in r[0]["pending_items"])
    assert len(r[0]["pending_items"]) <= 3
    # 记忆候选（kind=memory）不要求三件套
    for cand in r:
        if cand.get("kind") == "memory":
            assert "completion_criteria" not in cand
def test_find_by_intent_shalou_fallback_no_high_conf(tmp_path, monkeypatch):
    """v3.9.2 Shalou 兜底：无高置信任务候选时降级返回记忆片段
    （kind=memory、无 task_id，调用方只能提示不可自动恢复）"""
    reg = _make_registry(tmp_path, monkeypatch)
    a = reg.begin("完全无关的任务XYZ")
    reg.suspend(a["task_id"])
    monkeypatch.setattr(constancy.TaskRegistry, "_shalou_fallback",
                        staticmethod(lambda text, top_k=3: [{
                            "kind": "memory", "task_id": "", "summary": "迭进文档改进相关内容片段",
                            "text": "迭进文档改进相关内容片段", "space": "raw_chat", "score": 0.55}]))
    r = reg.find_by_intent("恢复 迭进文档改进 任务", top_k=3)
    assert r and r[0]["kind"] == "memory"
    assert r[0]["task_id"] == ""


def test_find_by_intent_skips_fallback_when_high_conf(tmp_path, monkeypatch):
    """v3.9.2 Shalou 兜底：唯一高置信任务候选存在时不触发降级检索"""
    reg = _make_registry(tmp_path, monkeypatch)
    a = reg.begin("迭进文档改进 v2（十章版）：更新发布说明并执行",
                  completion_criteria="发布说明十章化+校验",
                  pending_items=["更新"])
    reg.suspend(a["task_id"])
    called = {"n": 0}
    def _fb(*args, **kwargs):
        called["n"] += 1
        return []
    monkeypatch.setattr(constancy.TaskRegistry, "_shalou_fallback", staticmethod(_fb))
    r = reg.find_by_intent("恢复 迭进文档改进 v2 任务", top_k=3)
    assert r and r[0]["task_id"] == a["task_id"]
    assert called["n"] == 0


def test_shalou_fallback_parses_hits(tmp_path, monkeypatch):
    """v3.9.2 _shalou_fallback：解析 memory_search 命中（过滤空片段/非 dict）"""
    import types
    pkg = types.ModuleType("shalou")
    pkg.__path__ = []
    mi = types.ModuleType("shalou.diegin_integration")
    def _fake_search(query, max_results=5, **kwargs):
        return [
            {"text": "数据引擎任务记录", "score": 0.8, "space": "raw_chat"},
            {"text": "数据引擎任务记录", "score": 0.9, "space": "codex"},  # 双空间重复 → 去重
            {"text": "  ", "score": 0.9, "space": "codex"},
            {"text": "决策记录片段", "score": 0.6},
            "not-a-dict",
        ]
    mi.memory_search = _fake_search
    monkeypatch.setitem(sys.modules, "shalou", pkg)
    monkeypatch.setitem(sys.modules, "shalou.diegin_integration", mi)
    out = constancy.TaskRegistry._shalou_fallback("数据引擎", top_k=3)
    assert len(out) == 2
    assert out[0]["kind"] == "memory" and out[0]["space"] == "raw_chat"
    assert out[1]["space"] == "codex"
    assert all(t["task_id"] == "" for t in out)

