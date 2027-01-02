"""Tests for shalou core modules"""
import os, sys, numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "engine"))

from shalou.vectorizer import SimpleVectorizer
from shalou.models import MemoryUnit, MemorySpace, SemanticRelation
from shalou.core import Shalou
from shalou.codex_adapter import CodexMemoryAdapter
from shalou.diegin_integration import memory_search, memory_archive, get_memory_stats, close_memory

DB = os.path.join(os.path.dirname(__file__), "_test_db")

def clean():
    for f in ["memory.db", "memory.db-wal", "memory.db-shm"]:
        p = os.path.join(DB, f)
        if os.path.exists(p): os.remove(p)

def test_vectorizer():
    v = SimpleVectorizer()
    v1 = v.embed("hello world")
    v2 = v.embed("hello world again")
    v3 = v.embed("")
    assert v1.shape == (256,)
    assert v.embedding_dim() == 256
    assert abs(np.linalg.norm(v1) - 1.0) < 0.001
    assert np.linalg.norm(v3) == 0
    assert float(v1 @ v2) > 0.5
    print("  [PASS] vectorizer")

def test_models():
    mu = MemoryUnit(uid="t1", text="test", source="chat")
    assert mu.to_dict()["uid"] == "t1"
    ms = MemorySpace(name="test")
    assert ms.size == 0
    sr = SemanticRelation("a", "b", "similar", 0.8)
    assert sr.weight == 0.8
    print("  [PASS] models")

def test_core():
    clean()
    core = Shalou(storage_path=DB, persist=False)
    # 文档 11 核心空间 + 内部 raw_file 兜底 = 12（2026-09-07 终稿对齐：goal/anomaly_vault/verification 已注册）
    assert len(core.space_stats()) == 13  # [v1.3.1 S2-01] +engine_state
    assert "codex" in core.space_stats()
    assert "state" in core.space_stats()
    assert "case_prototype" in core.space_stats()
    assert "goal" in core.space_stats()
    assert "anomaly_vault" in core.space_stats()
    assert "verification" in core.space_stats()
    u1 = core.add_unit(text="test data 123", source="chat", uid="t1", space="codex")
    assert core.get_unit("t1") is not None
    r = core.retrieve("test", top_k=3)
    assert len(r) >= 1
    core.close()
    print("  [PASS] core lifecycle")

def test_persistence():
    clean()
    core = Shalou(storage_path=DB, persist=True)
    core.add_unit(text="persist test", source="chat", uid="p1", space="codex")
    core.save(); core.close()
    core2 = Shalou(storage_path=DB, persist=True)
    assert core2.get_unit("p1") is not None
    core2.close(); clean()
    print("  [PASS] persistence")

def test_adapter():
    clean()
    mem = CodexMemoryAdapter(storage_path=DB)
    uid = mem.save_context("adapter test content", source="chat", space="codex")
    assert uid is not None
    r = mem.search("test", top_k=5)
    assert len(r) >= 1
    ok = mem.archive("test_key", "archive content")
    assert ok == True
    mem.close(); clean()
    print("  [PASS] codex adapter")

def test_integration():
    clean()
    # 隔离 CODEX_HOME，避免触碰真实运行库（含清理误删风险）
    import tempfile, shutil
    _iso = tempfile.mkdtemp(prefix="shalou_iso_")
    _old_home = os.environ.get("CODEX_HOME")
    os.environ["CODEX_HOME"] = _iso
    close_memory()  # 重置单例，使新 HOME 生效
    try:
        ok = memory_archive("rule_001", "integration test", {"source": "test"})
        assert ok == True
        r = memory_search(
            "integration",
            max_results=3,
            purpose="verification",
        )
        assert len(r) >= 1
        stats = get_memory_stats()
        assert isinstance(stats, dict)
        close_memory()
    finally:
        if _old_home is None:
            os.environ.pop("CODEX_HOME", None)
        else:
            os.environ["CODEX_HOME"] = _old_home
        shutil.rmtree(_iso, ignore_errors=True)
    print("  [PASS] shalou integration")



def test_state_dynamics_v37():
    """v3.7 最小步：四字段 + 强度权重 + 休眠过滤 + 老库迁移"""
    import sqlite3, shutil
    clean()
    core = Shalou(storage_path=DB, persist=True)
    # 强度初始（importance 驱动）
    u1 = core.add_unit(text="high importance rec", source="chat", uid="s1", space="codex", metadata={"importance": 0.9})
    u2 = core.add_unit(text="normal rec", source="chat", uid="s2", space="codex")
    assert abs(u1.strength - 0.95) < 1e-6
    assert u2.strength == 1.0 and u2.status == "active"
    assert u1.access_count == 0 and u1.last_accessed > 0
    core.save(); core.close()
    # 重载保持
    core = Shalou(storage_path=DB, persist=True)
    assert abs(core.get_unit("s1").strength - 0.95) < 1e-6
    # 强度权重排序 + 使用痕迹
    core.add_unit(text="term zzzqqq high", source="chat", uid="s3", space="codex", metadata={"importance": 1.0})
    core.add_unit(text="term zzzqqq low", source="chat", uid="s4", space="codex", metadata={"importance": 0.1})
    r = core.retrieve("zzzqqq", top_k=3)
    assert len(r) >= 2
    assert r[0][0].uid == "s3"
    assert core.get_unit("s3").access_count == 1
    # 休眠过滤
    d = core.get_unit("s4"); d.status = "dormant"
    core._persist_unit(d, "codex"); core.save()
    r2 = core.retrieve("zzzqqq", top_k=5)
    assert all(u.uid != "s4" for u, _ in r2)
    # 提取即刷新（v3.7.1）：命中即 strength+0.05，上限对齐 1.0
    core.add_unit(text="term boost_kw_rf 低强度", source="chat", uid="s5", space="codex", metadata={"importance": 0.2})
    assert abs(core.get_unit("s5").strength - 0.6) < 1e-6
    core.retrieve("boost_kw_rf", top_k=3)
    assert abs(core.get_unit("s5").strength - 0.65) < 1e-6
    cap = core.get_unit("s5"); cap.strength = 0.98
    core._persist_unit(cap, "codex"); core.save()
    core.retrieve("boost_kw_rf", top_k=3)
    assert abs(core.get_unit("s5").strength - 1.0) < 1e-6
    core.close(); clean()
    # 老库迁移
    legacy_dir = os.path.join(os.path.dirname(__file__), "_legacy_db")
    if os.path.exists(legacy_dir): shutil.rmtree(legacy_dir, ignore_errors=True)
    os.makedirs(legacy_dir, exist_ok=True)
    c = sqlite3.connect(os.path.join(legacy_dir, "memory.db"))
    c.execute("CREATE TABLE memory_units (uid TEXT PRIMARY KEY, space TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL, path TEXT DEFAULT '', metadata TEXT DEFAULT '{}', timestamp REAL DEFAULT 0, embedding BLOB)")
    c.execute("INSERT INTO memory_units (uid, space, text, source, timestamp) VALUES ('old1','codex','legacy rec','chat',1000.0)")
    c.execute("CREATE TABLE relations (source_uid TEXT NOT NULL, target_uid TEXT NOT NULL, relation_type TEXT NOT NULL, weight REAL DEFAULT 1.0, PRIMARY KEY (source_uid, target_uid, relation_type))")
    c.commit(); c.close()
    core = Shalou(storage_path=legacy_dir, persist=True)
    old = core.get_unit("old1")
    assert old is not None and old.strength == 1.0 and old.status == "active" and old.last_accessed == 1000.0
    core.close()
    shutil.rmtree(legacy_dir, ignore_errors=True)
    print("  [PASS] state dynamics v3.7")


def test_decay_dormancy_v372():
    """记忆代谢：轮次衰减 + 阈值休眠 + 权威空间豁免 + 幂等"""
    import math, time
    clean()
    core = Shalou(storage_path=DB, persist=True)
    current_round = 300000
    # 经验空间：30 轮未访问 -> 按 DECAY_RATE_ROUND 衰减
    core.add_unit(text="old chat memory", source="chat", uid="d1", space="codex")
    u1 = core.get_unit("d1")
    u1.metadata["last_access_round"] = current_round - 30
    u1.strength = 1.0
    # 经验空间：远旧轮次 -> 低于阈值休眠
    core.add_unit(text="very old chat memory", source="chat", uid="d2", space="codex")
    u2 = core.get_unit("d2")
    u2.metadata["last_access_round"] = 0
    u2.strength = 1.0
    # 权威空间：rule 放超旧数据，应豁免不衰减
    core.add_unit(text="authoritative rule", source="rule", uid="d3", space="rule")
    u3 = core.get_unit("d3")
    u3.metadata["last_access_round"] = 0
    u3.strength = 1.0
    stats = core.decay_and_dormancy(round_no=current_round)
    u1 = core.get_unit("d1"); u2 = core.get_unit("d2"); u3 = core.get_unit("d3")
    expect1 = math.exp(-core.DECAY_RATE_ROUND * 30.0)
    assert abs(u1.strength - expect1) < 1e-6, (u1.strength, expect1)
    assert u1.status == "active"
    assert u2.status == "dormant" and u2.strength < 0.1
    assert u3.status == "active" and u3.strength == 1.0  # 权威豁免
    assert stats["dormant"] == 1
    # 幂等：dormant 不再衰减（skipped>=1）；active 按同间隔再次衰减符合幂进公式
    stats2 = core.decay_and_dormancy(round_no=current_round)
    assert stats2["skipped"] >= 1
    assert core.get_unit("d2").status == "dormant"
    expect2 = expect1 * math.exp(-core.DECAY_RATE_ROUND * 30.0)
    assert abs(core.get_unit("d1").strength - expect2) < 1e-6
    # 落库保持
    core.save(); core.close()
    core = Shalou(storage_path=DB, persist=True)
    assert core.get_unit("d2").status == "dormant"
    assert abs(core.get_unit("d1").strength - expect2) < 1e-6
    core.close(); clean()
    print("  [PASS] decay & dormancy (rounds)")


def test_mood_modulation():
    """[PERF-D] 情绪调制：set_mood 生效、_mood_weights 方向正确、retrieve 不崩溃"""
    clean()
    core = Shalou(storage_path=DB, persist=False)
    core.add_unit(text="trading aggressive strategy", source="trade", uid="m1", space="trade")
    core.add_unit(text="conservative risk rule", source="rule", uid="m2", space="rule")
    core.set_mood(1.0)
    assert core.get_mood()["mood"] == 1.0
    w_hi = core._mood_weights()
    assert w_hi["trade"] > 1.0 and w_hi["rule"] < 1.0
    core.set_mood(-1.0)
    w_lo = core._mood_weights()
    assert w_lo["trade"] < 1.0 and w_lo["rule"] > 1.0
    # 检索不崩溃（mood 调制接入 retrieve）
    core.set_mood(0.5)
    res = core.retrieve("trading", top_k=5)
    assert isinstance(res, list)
    core.close(); clean()
    print("  [PASS] mood modulation v3.8")


def test_associate():
    """[PERF-D] 跨空间联想：产出组合候选，无 query 时返回空"""
    clean()
    core = Shalou(storage_path=DB, persist=False)
    core.add_unit(text="首板低吸策略 alpha", source="trade", uid="a1", space="trade")
    core.add_unit(
        text="涨停回封模式 beta",
        source="攻七",
        uid="a2",
        space="pattern",
        status="active",
        metadata={
            "schema": "shalou.pattern.v1",
            "canonical_id": "pattern_1_test",
            "source": "攻七",
            "success_context": "associate test",
            "confidence": 4.0,
            "status": "active",
            "layer": "active",
        },
    )
    core.add_unit(
        text="抽象方法论 gamma",
        source="举一反三",
        uid="abstract_1_test",
        space="abstract",
        metadata={
            "schema": "shalou.abstract.v1",
            "id": "abstract_1_test",
            "source": "举一反三",
            "base_rule_id": "rule_1",
            "generalized_condition": "associate",
            "generalized_action": "combine",
            "confidence": 4.0,
            "status": "active",
        },
    )
    out = core.associate("交易 策略", top_k=3)
    assert len(out) >= 1 and all(a["space"] == "associate" for a in out)
    assert core.associate("", top_k=3) == []
    core.close(); clean()
    print("  [PASS] associate v3.8")

def test_load_narrowing():
    """[ACC-OPS-081 2026-09-26] 载入口径收窄（spaces= / skip_dormant=）：默认不变 + 收窄后语义不变。

    病根：迭进钩子每轮构造 2 个 Shalou 全量实例，单实例常驻 ~202MB；库内 55% 是 dormant 单元，
    而 dormant 既不被检索、也不再衰减 ⇒ 载入纯属白占内存（钩子单轮峰值 ~383MB）。
    判据：① 默认（不传参）仍载入全部 —— 向后兼容；② spaces=[...] 只载白名单；③ spaces=[] 不载任何单元且仍可写；
    ④ skip_dormant=True 不载休眠；⑤ 收窄下重写「库中存在但未驻内存」的 uid，不得丢「人/时间累积」字段，
       也不得把 dormant 复活成 active。
    """
    clean()
    core = Shalou(storage_path=DB, persist=True)
    core.add_unit(text="rule alpha", source="rule", uid="n1", space="rule")
    core.add_unit(text="chat beta", source="chat", uid="n2", space="codex")
    core.add_unit(text="chat gamma", source="chat", uid="n3", space="codex")
    core.add_unit(text="chat delta", source="chat", uid="n4", space="codex")
    _u3 = core.get_unit("n3"); _u3.access_count = 7; _u3.strength = 0.42
    core._persist_unit(_u3, "codex")
    _u4 = core.get_unit("n4"); _u4.status = "dormant"; _u4.strength = 0.05
    core._persist_unit(_u4, "codex")
    core.save(); core.close()

    # 1) default: everything (including dormant) -- backward-compatible baseline
    c0 = Shalou(storage_path=DB, persist=True)
    assert c0.space_stats()["rule"] == 1 and c0.space_stats()["codex"] == 3
    assert c0.get_unit("n4") is not None
    c0.close()

    # 2) whitelist: only rule
    c1 = Shalou(storage_path=DB, persist=True, spaces=["rule"])
    assert c1.space_stats()["rule"] == 1 and c1.space_stats()["codex"] == 3
    assert sum(sp.size for sp in c1._spaces.values()) == 1
    assert c1.get_unit("n1") is not None and c1.get_unit("n2") is not None
    assert "n2" not in c1.get_space("codex").uid_to_idx
    c1.close()

    # 3) empty whitelist: load nothing, still writable (write-only / close-only scenario)
    c2 = Shalou(storage_path=DB, persist=True, spaces=[])
    assert sum(c2.space_stats().values()) == 4
    assert sum(sp.size for sp in c2._spaces.values()) == 0
    c2.add_unit(text="rule epsilon", source="rule", uid="n5", space="rule")
    c2.save(); c2.close()
    c3 = Shalou(storage_path=DB, persist=True)
    assert c3.get_unit("n5") is not None
    c3.close()

    # 4) skip dormant: dormant not loaded, active unaffected
    c4 = Shalou(storage_path=DB, persist=True, skip_dormant=True)
    assert c4.space_stats()["codex"] == 3
    assert c4.get_space("codex").size == 2
    assert c4.get_unit("n4") is not None
    assert c4.get_unit("n3") is not None
    c4.close()

    # 5) narrowed load: rewriting a uid that exists in DB but is not resident
    c5 = Shalou(storage_path=DB, persist=True, spaces=["rule"])
    assert c5.get_unit("n3") is not None
    assert "n3" not in c5.get_space("codex").uid_to_idx
    c5.add_unit(text="chat gamma v2", source="chat", uid="n3", space="codex")
    _w3 = c5.get_unit("n3")
    assert _w3.access_count == 7 and abs(_w3.strength - 0.42) < 1e-9, (_w3.access_count, _w3.strength)
    c5.add_unit(text="chat delta v2", source="chat", uid="n4", space="codex")
    assert c5.get_unit("n4").status == "dormant"
    c5.save(); c5.close()
    c6 = Shalou(storage_path=DB, persist=True)
    assert c6.get_unit("n3").access_count == 7
    assert c6.get_unit("n4").status == "dormant"
    c6.close(); clean()
    print("  [PASS] load narrowing (ACC-OPS-081)")


def test_consolidate_compact_v3104():
    """[ACC-OPS-104 2026-10-11] 整理/沉淀/压缩 三步（零模型·确定性·无时间化口径）"""
    clean()
    s = Shalou(storage_path=DB, persist=True)
    _base = "same command output alpha beta gamma"
    for i in range(3):
        s.add_unit(text=_base, source="post_tool", uid="dup%d" % i, space="raw_chat")
    _pref = "P" * 130
    s.add_unit(text=_pref + " tail-AAA", source="post_tool", uid="nearA", space="raw_chat")
    s.add_unit(text=_pref + " tail-BBB", source="post_tool", uid="nearB", space="raw_chat")
    for i in range(6):
        s.add_unit(text="codex note %d about cache policy" % i, source="chat", space="codex",
                   metadata={"importance": 0.1, "topic": "cache-policy"}, uid="cx%d" % i)
    s.add_unit(text="abstract orphan", source="abstract", uid="ab1", space="abstract",
               metadata={"importance": 0.1})
    s.add_unit(text="codex old with round", source="chat", uid="old1", space="codex",
               metadata={"round": 1, "importance": 0.1})
    s.save()
    _d0 = s.dedupe_units(dry_run=True)
    assert _d0["exact"]["redundant"] == 2 and _d0["archived"] == 0, _d0["exact"]
    assert s.dedupe_units(dry_run=False)["archived"] == 2
    assert s.dedupe_units(dry_run=False)["archived"] == 0                     # 幂等
    assert s.dedupe_units(near=True, dry_run=False)["near"]["redundant"] >= 1
    assert all(u.status != "archived" for u, _ in s.retrieve(_base, top_k=5, spaces=["raw_chat"]))
    _c1 = s.consolidate(space="codex", dry_run=False)
    assert _c1["promoted"] == 1, _c1
    _pu = s.get_unit(_c1["detail"][0]["uid"])
    assert _pu is not None and len(_pu.metadata.get("derived_from") or []) == 6, _pu and _pu.metadata
    _c2 = s.consolidate(space="codex", dry_run=False)
    assert _c2["detail"][0]["uid"] == _c1["detail"][0]["uid"]      # 幂等：桶键相同 ⇒ uid 相同
    assert _c2["promoted"] == 0 and _c2["updated"] == 1, _c2
    assert s.compact_space("abstract", dry_run=False)["new_status"] == "abandoned"
    assert s.compact_space("abstract", dry_run=False)["affected"] == 0        # 幂等
    assert s.compact_space("codex", {"max_age_rounds": 10, "action": "archive"},
                           round_no=100, dry_run=True)["affected"] == 1
    assert s.compact_space("codex", {"max_age_rounds": 10, "action": "archive"},
                           round_no=None, dry_run=True)["affected"] == 0      # 无轮次 ⇒ 不判不误删
    assert s.compact_space("codex", {"keep_units": 2, "action": "archive"},
                           dry_run=True)["affected"] >= 1
    s.close(); clean()
    print("  [PASS] consolidate/compact (ACC-OPS-104)")


def test_round_stamp_v3108():
    """[ACC-OPS-108 2026-10-13] 写入侧轮次戳（去时钟）—— 双向可判：有戳受判 / 无戳不误删"""
    clean()
    if not os.path.isdir(DB): os.makedirs(DB)
    _src = os.path.join(DB, "_round_src.json")
    with open(_src, "w", encoding="utf-8") as _f: _f.write('{"round": 7777}')
    _old = os.environ.get("SHALOU_ROUND_FILE")
    os.environ["SHALOU_ROUND_FILE"] = _src
    s = None
    try:
        s = Shalou(storage_path=DB, persist=True)
        # ① 显式传入 ⇒ 落库等于传入值
        s.add_unit(text="stamped explicit alpha", source="chat", uid="rs1", space="codex", round=1234)
        assert s.get_unit("rs1").metadata.get("round") == 1234, s.get_unit("rs1").metadata
        # ② 未传 + 外部锚可得 ⇒ 落**外部轮次**（不是墙钟）
        s.add_unit(text="stamped auto alpha", source="chat", uid="rs2", space="codex")
        assert s.get_unit("rs2").metadata.get("round") == 7777, s.get_unit("rs2").metadata
        # ③ 外部锚不可得 ⇒ 不写该键（宁缺勿造）
        os.environ["SHALOU_ROUND_FILE"] = os.path.join(DB, "_absent.json")
        s.add_unit(text="unstamped alpha", source="chat", uid="rs3", space="codex")
        assert "round" not in (s.get_unit("rs3").metadata or {}), s.get_unit("rs3").metadata
        # ④ 去时钟判据双向可判：有戳件按轮次判龄 ⇒ 处置；无戳件不判 ⇒ 不误删
        _c = s.compact_space("codex", {"max_age_rounds": 100, "action": "archive"},
                             round_no=9000, dry_run=False)
        _aff = {d["uid"] for d in _c["detail"]}
        assert "rs1" in _aff and "rs2" in _aff, _c
        assert "rs3" not in _aff, _c
        assert s.get_unit("rs3").status == "active", s.get_unit("rs3").status
    finally:
        if s is not None:
            try: s.close()
            except Exception: pass
        if _old is None: os.environ.pop("SHALOU_ROUND_FILE", None)
        else: os.environ["SHALOU_ROUND_FILE"] = _old
        clean()
    print("  [PASS] round stamp (ACC-OPS-108)")

def test_decay_round_v3109():
    """[ACC-OPS-109 2026-10-13] 衰减轮次化 —— 双向可判：Δ轮次达标⇒休眠 / 不足⇒不动 / 无戳⇒不误删"""
    clean()
    if not os.path.isdir(DB): os.makedirs(DB)
    _src = os.path.join(DB, "_round_src2.json")
    with open(_src, "w", encoding="utf-8") as _f: _f.write('{"round": 1000}')
    _old = os.environ.get("SHALOU_ROUND_FILE")
    os.environ["SHALOU_ROUND_FILE"] = _src
    s = None
    try:
        s = Shalou(storage_path=DB, persist=True)
        s.add_unit(text="aging unit alpha", source="chat", uid="d1", space="codex")
        s.add_unit(text="fresh unit alpha", source="chat", uid="d2", space="codex")
        assert s.get_unit("d1").metadata.get("last_access_round") == 1000
        # ① 旧数据（无任何轮次戳）
        s.add_unit(text="legacy unit alpha", source="chat", uid="d3", space="codex")
        s._db.execute("UPDATE memory_units SET metadata='{}' WHERE uid='d3'"); s._db.commit()
        s.get_unit("d3").metadata = {}
        _s0 = s.get_unit("d3").strength
        # ② Δ轮次不足（10 轮）⇒ 不动；无戳件计入 unstamped 且不受判
        _r10 = s.decay_and_dormancy(round_no=1010)
        assert _r10["mode"] == "round" and _r10["dormant"] == 0 and _r10["decayed"] == 2, _r10
        assert _r10["unstamped"] == 1, _r10
        # ③ Δ轮次达标 ⇒ 强度骤降并休眠
        _rb = s.decay_and_dormancy(round_no=500000)
        assert _rb["mode"] == "round" and _rb["dormant"] == 2, _rb
        assert s.get_unit("d1").status == "dormant" and s.get_unit("d2").status == "dormant"
        # ④ 负例（无戳件）：状态仍 active、强度分毫未动
        assert s.get_unit("d3").status == "active", s.get_unit("d3").status
        assert abs(s.get_unit("d3").strength - _s0) < 1e-12, (s.get_unit("d3").strength, _s0)
        # ⑤ 不给 round_no ⇒ 从 SHALOU_ROUND_FILE 解析，不回退墙钟
        assert s.decay_and_dormancy()["mode"] == "round"
        # ⑥ 轮次锚也不可得 ⇒ fail-safe 不衰减，不回退墙钟
        os.environ.pop("SHALOU_ROUND_FILE", None)
        _none = s.decay_and_dormancy()
        assert _none["mode"] == "round_unavailable"
        assert _none["decayed"] == 0 and _none["dormant"] == 0
    finally:
        if s is not None:
            try: s.close()
            except Exception: pass
        if _old is None: os.environ.pop("SHALOU_ROUND_FILE", None)
        else: os.environ["SHALOU_ROUND_FILE"] = _old
        clean()
    print("  [PASS] decay round-mode (ACC-OPS-109)")

if __name__ == "__main__":
    print("=== Shalou Test Suite ===\n")
    for fn in [test_vectorizer, test_models, test_core, test_persistence, test_adapter, test_integration, test_state_dynamics_v37, test_decay_dormancy_v372, test_mood_modulation, test_associate, test_load_narrowing, test_consolidate_compact_v3104, test_round_stamp_v3108, test_decay_round_v3109]:
        fn()
    print("\n=== ALL TESTS PASSED ===")
