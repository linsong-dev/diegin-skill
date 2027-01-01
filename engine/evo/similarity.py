# -*- coding: utf-8 -*-
"""[S7-06] 语义相似度命名统一。

现状（改造前）：
  · 余弦相似度唯一实现在 `shalou.vectorizer.SimpleVectorizer.calc_similarity`；
  · 调用点 `evo/main.py::_is_pseudo_generalization` 直接调 `vz.calc_similarity`，
    阈值 0.7 写死在函数签名默认值里；
  · 仓库内另有若干「相似度」同名不同算法（如 `evo/constancy.py` 的意图相似度：
    连续词块覆盖度 75% + 序列相似度 25%）——**它们不是余弦**，不应与本节同名同义。

本模块做的事（只做命名与真源统一，**不改判据方向**）：
  1. 提供唯一正式名 `semantic_similarity(a, b)`：余弦，量纲 clamp 到 [0,1]，
     取不到读数返回 None（不猜 0）。
  2. 阈值统一从阈值真源读：`generalize.similarity_threshold`（默认 0.7）。
  3. 提供 `pseudo_generalization_hit()`：伪泛化判定入口（**沿用仓库既有语义**：
     相似度 >= 阈值 ⇒ 判为伪泛化/复制而非泛化）。

方向（S10-05 已裁决并落盘）：
  伪泛化判定 = semantic_similarity >= generalize.similarity_threshold。
  v1.3.1 阶段 7 曾写 `<`，经 S9-05 分布证据裁定为规格笔误：`>=` 拦 9/17，
  其中 6 条相似度 1.00 为真复制；`<` 会拦 8 条真新泛化。本模块沿用 `>=`。
"""
import io
import json
import os

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATE = os.path.join(BASE, "var", "state")
DEFAULT_SIMILARITY_THRESHOLD = 0.7
_VECTORIZER = None
_VZ_TRIED = False


def _thresholds_path():
    return os.path.join(STATE, "thresholds.json")


def similarity_threshold(default: float = DEFAULT_SIMILARITY_THRESHOLD) -> float:
    """从阈值真源读 `generalize.similarity_threshold`；取不到用默认值并如实返回来源。"""
    try:
        with io.open(_thresholds_path(), encoding="utf-8") as f:
            th = json.load(f) or {}
        v = (th.get("generalize") or {}).get("similarity_threshold")
        if v is not None:
            return float(v)
    except Exception:
        pass
    return float(default)


def threshold_source() -> str:
    try:
        with io.open(_thresholds_path(), encoding="utf-8") as f:
            th = json.load(f) or {}
        if (th.get("generalize") or {}).get("similarity_threshold") is not None:
            return "var/state/thresholds.json: generalize.similarity_threshold"
    except Exception:
        pass
    return "内置默认值（阈值真源未声明该键）"


def _get_vectorizer():
    global _VECTORIZER, _VZ_TRIED
    if _VECTORIZER is None and not _VZ_TRIED:
        _VZ_TRIED = True
        try:
            from shalou.vectorizer import SimpleVectorizer
            _VECTORIZER = SimpleVectorizer()
        except Exception:
            _VECTORIZER = None
    return _VECTORIZER


def semantic_similarity(a, b, vectorizer=None):
    """余弦语义相似度，量纲 [0,1]；任一侧为空或向量器不可用 ⇒ None（不猜）。

    vectorizer 可注入（测试/宿主替换用）：这是**保留的注入缝** ——
    `evo/main.py::_get_vectorizer` 与 `tests/evo/test_generalize_guard.py` 依赖它，
    移除缝隙会打断既有回归（本轮实测该测试确实在 monkeypatch 它）。
    """
    if not a or not b or not str(a).strip() or not str(b).strip():
        return None
    vz = vectorizer if vectorizer is not None else _get_vectorizer()
    if vz is None:
        return None
    try:
        v = float(vz.calc_similarity(str(a), str(b)))
    except Exception:
        return None
    return max(0.0, min(1.0, v))


def pseudo_generalization_hit(candidate_text, existing_texts, threshold=None, vectorizer=None):
    """伪泛化判定入口。

    返回 (hit_text, similarity) —— hit_text 为触发判定的既有文本，未触发为 (None, None)。
    **方向沿用仓库既有语义**：similarity >= threshold ⇒ 判为伪泛化。
    threshold=None ⇒ 取阈值真源。vectorizer 可注入（见 semantic_similarity）。
    """
    th = float(threshold) if threshold is not None else similarity_threshold()
    best = None
    for et in (existing_texts or []):
        sim = semantic_similarity(candidate_text, et, vectorizer=vectorizer)
        if sim is None:
            continue
        if best is None or sim > best[1]:
            best = (et, sim)
        if sim >= th:
            return et, sim
    return (None, (best[1] if best else None))


def is_pseudo_generalization(candidate_text, existing_texts, threshold=None, vectorizer=None):
    """兼容旧调用：返回命中的既有文本或 None。"""
    return pseudo_generalization_hit(candidate_text, existing_texts, threshold, vectorizer)[0]


def status():
    return {"schema": "similarity/1", "canonical_name": "semantic_similarity",
            "metric": "cosine", "range": [0.0, 1.0],
            "vectorizer_available": _get_vectorizer() is not None,
            "threshold": similarity_threshold(),
            "threshold_source": threshold_source(),
            "direction": "similarity >= threshold ⇒ 伪泛化（S10-05 已裁决并落盘）",
            "not_cosine_peers": {
                "evo/constancy.py::_intent_similarity":
                    "意图相似度=连续词块覆盖度 75% + 序列相似度 25%，非余弦，不得与本入口混用"}}
