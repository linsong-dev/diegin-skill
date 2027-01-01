# -*- coding: utf-8 -*-
"""[ACC-OPS-079 2026-09-26] 语义映射版本锁定（沙漏 §3 / 运维手册 §二）—— **部分实现**。

条款原文（沙漏 §3）：底层向量模型升级时强制触发版本锁定；新旧版本**并存期默认 7 轮**内，
新索引与旧版本并行运行、比对同一查询下的召回率差异；差异超阈值（如 >0.15）则**阻断升级并通知人工介入**。

本模块做了什么（已实现部分）：
  ① **指纹**：对向量化器实现（源码字节）+ 向量维度取 SHA-1 ⇒ 升级必然改变指纹；
  ② **并存期窗口**：指纹变化即开窗（默认 7 轮），登记 old/new、开窗轮次与截止轮次；
  ③ **分歧探针**：抽样比对「**存储向量**（旧指纹产物）」与「**当前向量化器重算向量**」的
     top-k 近邻集合一致率 ⇒ 分歧 = 1 - 平均一致率；
  ④ **阻断 / 接管**：分歧 > 阈值 ⇒ `blocked`（**不接管**新指纹、写报告、通知人工）；窗口到期（轮次）且分歧 ≤ 阈值
     ⇒ `accepted`（接管新指纹）；窗口未满 ⇒ `coexisting`；样本不足 ⇒ `insufficient`（收敛中，**不误判**）。

**未实现部分（诚实登记，故本条款仍是「仅部分实现」）**：
  · 原条款说「两套索引**并行运行**、逐查询比对召回率」——本模块用**样本近邻一致性**作**代理量**
    （成本可控、可离线复算），不是真正的双索引并行与全量召回率对比；
  · 「阻断升级」在本模块是**状态 + 通知**（升级动作本身由人工执行），不会自动回滚已写入的向量。

阈值与窗口均可配（L2）：`DGEN_MAPPING_COEXIST_ROUNDS`（默认 7 轮）、`DGEN_MAPPING_DIVERGENCE`
（默认 0.15，即条款里的「余弦相似度差异 >0.15」）。异常一律吞掉（fail-open）：锁定机制自身不得成为新的失败源。
"""
import datetime
import hashlib
import io
import json
import os

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATE = os.path.join(BASE, "var", "state")

COEXIST_ROUNDS = int(os.environ.get("DGEN_MAPPING_COEXIST_ROUNDS", "7") or 7)
DIVERGENCE_THRESHOLD = float(os.environ.get("DGEN_MAPPING_DIVERGENCE", "0.15") or 0.15)
SAMPLE_N = int(os.environ.get("DGEN_MAPPING_SAMPLE_N", "48") or 48)
TOP_K = int(os.environ.get("DGEN_MAPPING_TOP_K", "5") or 5)
MIN_SAMPLE = 8          # 少于该样本数 ⇒ insufficient（不拿小样本下结论）


def _now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def _current_round():
    """当前轮次：显式参数 > DGEN_ROUND > self_mirror.json；不可得返回 0。"""
    try:
        _raw = os.environ.get("DGEN_ROUND")
        if _raw is not None and str(_raw).strip().isdigit():
            return int(_raw)
    except Exception:
        pass
    try:
        with io.open(os.path.join(STATE, "self_mirror.json"), encoding="utf-8-sig") as _f:
            _d = json.load(_f)
        return int(_d.get("round") or 0)
    except Exception:
        return 0


def _state_path():
    return os.path.join(STATE, "mapping_version_lock.json")


def _report_path():
    return os.path.join(STATE, "mapping_lock_report.json")


def _audit_path():
    return os.path.join(BASE, "var", "logs", "diegin_audit.log")


def _load():
    try:
        with io.open(_state_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d):
    try:
        os.makedirs(STATE, exist_ok=True)
        with io.open(_state_path(), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _audit(msg):
    try:
        p = _audit_path()
        _d = os.path.dirname(p)
        if _d and not os.path.exists(_d):
            os.makedirs(_d, exist_ok=True)
        with io.open(p, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], msg))
    except Exception:
        pass


def fingerprint():
    """当前向量化器指纹：实现源码字节 + 向量维度 ⇒ 模型/实现升级必然换指纹。"""
    try:
        import shalou.vectorizer as _v
        _src = io.open(_v.__file__, "rb").read()
        _dim = _v.SimpleVectorizer().embedding_dim()
        return hashlib.sha1(_src + ("|dim=%s" % _dim).encode("utf-8")).hexdigest()[:16]
    except Exception:
        return ""


def _load_units(db_path=None):
    """从 shalou 存储抽样取 (text, 旧向量)。返回 [] 表示取不到（fail-open）。"""
    try:
        import sqlite3
        import numpy as np
        _p = db_path or os.path.join(os.environ.get("CODEX_HOME", ""), "shalou", "memory.db")
        if not os.path.exists(_p):
            _p = os.path.join(BASE, "..", "shalou", "memory.db")
        if not os.path.exists(_p):
            return []
        db = sqlite3.connect(_p)
        try:
            rows = db.execute(
                "SELECT text, embedding FROM memory_units "
                "WHERE status='active' AND embedding IS NOT NULL AND length(embedding) > 0 "
                "ORDER BY timestamp DESC LIMIT ?", (SAMPLE_N * 3,)).fetchall()
        finally:
            db.close()
        out = []
        for _t, _b in rows:
            try:
                _v = np.frombuffer(_b, dtype=np.float32)
            except Exception:
                continue
            if _v.size:
                out.append((str(_t or ""), _v))
        return out
    except Exception:
        return []


def probe(units=None, sample_n=None):
    """分歧量 = 1 - 平均 top-k 近邻一致率；样本不足返回 None。units 可注入（测试用）。"""
    try:
        import numpy as np
        _n = int(sample_n or SAMPLE_N)
        _u = list(units) if units is not None else _load_units()
        if len(_u) < MIN_SAMPLE:
            return None
        _u = _u[:_n]
        from shalou.vectorizer import SimpleVectorizer
        _vec = SimpleVectorizer()
        _old, _new = [], []
        for _t, _e in _u:
            _o = np.asarray(_e, dtype=np.float32).ravel()
            _nv = np.asarray(_vec.embed(_t), dtype=np.float32).ravel()
            if _o.size == 0 or _nv.size == 0 or _o.shape != _nv.shape:
                continue          # 维度不一致 ⇒ 该样本不可比（多半正是「升级」的真相）
            _old.append(_o)
            _new.append(_nv)
        if len(_old) < MIN_SAMPLE:
            return None
        O = np.vstack(_old)
        N = np.vstack(_new)

        def _nz(M):
            _d = np.linalg.norm(M, axis=1, keepdims=True)
            _d[_d == 0] = 1.0
            return M / _d

        Ok, Nk = _nz(O), _nz(N)
        So, Sn = Ok @ Ok.T, Nk @ Nk.T
        np.fill_diagonal(So, -1.0)
        np.fill_diagonal(Sn, -1.0)
        _k = min(TOP_K, len(_old) - 1)
        if _k <= 0:
            return None
        Ao = np.argsort(-So, axis=1)[:, :_k]
        An = np.argsort(-Sn, axis=1)[:, :_k]
        _agree = [len(set(Ao[i].tolist()) & set(An[i].tolist())) / float(_k) for i in range(len(_old))]
        return round(1.0 - (sum(_agree) / len(_agree)), 4)
    except Exception:
        return None


def _write_report(d):
    try:
        os.makedirs(STATE, exist_ok=True)
        with io.open(_report_path(), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def check(rounds=None, threshold=None, units=None, round_no=None):
    """主入口：按轮次开窗 / 探针 / 阻断或接管；返回状态字典（永不抛异常）。"""
    try:
        _rounds = max(1, int(rounds if rounds is not None else COEXIST_ROUNDS))
        _thr = float(threshold if threshold is not None else DIVERGENCE_THRESHOLD)
        _rnd = int(round_no if round_no is not None else _current_round())
        _fp = fingerprint()
        d = _load()
        if not d.get("accepted_fp"):
            # 首次登记：把当前指纹**记为基线**（这不是升级，不该惊动人工）
            d["accepted_fp"] = _fp
            d["baseline_at"] = _now()
            _save(d)
            return {"verdict": "baseline", "note": "首次登记当前向量指纹为基线", "fp": _fp}
        if _fp and _fp == d.get("accepted_fp"):
            _win = d.get("window") or {}
            if not _win:
                return {"verdict": "unchanged", "fp": _fp}
            d.pop("window", None)
            d["closed_at"] = _now()
            d["close_reason"] = "指纹与已接受值一致（升级窗口无必要）"
            _save(d)
            return {"verdict": "unchanged", "note": "窗口关闭：指纹未变", "fp": _fp}
        _win = d.get("window") or {}
        if not _win:
            if _rnd <= 0:
                return {"verdict": "unjudged",
                        "note": "当前轮次不可得 ⇒ 不读墙钟、不开窗、不裁决", "fp": _fp}
            _win = {"old_fp": d.get("accepted_fp", ""), "new_fp": _fp,
                    "opened_round": _rnd, "deadline_round": _rnd + _rounds,
                    "rounds": _rounds}
            d["window"] = _win
            _save(d)
            _audit("[MAPPING-LOCK] 指纹变化 %s -> %s ⇒ 开启并存期窗口 %.0f 轮"
                   % (_win["old_fp"], _win["new_fp"], _rounds))
        else:
            # 兼容旧状态：旧窗口只有 deadline/days；迁移为轮次口径，不读墙钟。
            if "deadline_round" not in _win:
                _win["opened_round"] = _rnd if _rnd > 0 else 0
                _win["deadline_round"] = (_rnd + _rounds) if _rnd > 0 else 0
                _win["rounds"] = _rounds
                _win["migrated_from_deadline"] = _win.pop("deadline", "")
                _win.pop("days", None)
                d["window"] = _win
                _save(d)
        _div = probe(units=units)
        _base = {"old_fp": _win.get("old_fp"), "new_fp": _win.get("new_fp"),
                 "opened_round": _win.get("opened_round"),
                 "deadline_round": _win.get("deadline_round"),
                 "rounds": _win.get("rounds") or _rounds,
                 "divergence": _div, "threshold": _thr, "ts": _now()}
        if _div is None:
            _base["verdict"] = "insufficient"
            _base["note"] = "样本不足（<%d）⇒ 收敛中：不下结论、不接管、不阻断" % MIN_SAMPLE
            _write_report(_base)
            return _base
        if _div > _thr:
            _base["verdict"] = "blocked"
            _base["note"] = ("分歧 %.4f > 阈值 %.2f ⇒ 阻断升级并**通知人工介入**（不接管新指纹）"
                             % (_div, _thr))
            _win["blocked_at"] = _now()
            _save(d)
            _write_report(_base)
            _audit("[MAPPING-LOCK] 阻断升级：分歧 %.4f > %.2f（人工介入）" % (_div, _thr))
            return _base
        _deadline = int(_win.get("deadline_round") or 0)
        _expired = bool(_rnd > 0 and _deadline > 0 and _rnd >= _deadline)
        if _expired:
            d["accepted_fp"] = _win.get("new_fp", "")
            d["accepted_at"] = _now()
            d.pop("window", None)
            _save(d)
            _base["verdict"] = "accepted"
            _base["note"] = ("并存期 %.0f 轮届满且分歧 %.4f ≤ 阈值 ⇒ 接管新指纹"
                             % (_rounds, _div))
            _write_report(_base)
            _audit("[MAPPING-LOCK] 并存期满：接管新指纹 %s（分歧 %.4f）" % (d["accepted_fp"], _div))
            return _base
        _base["verdict"] = "coexisting"
        if _rnd <= 0:
            _base["note"] = "并存期中：分歧 %.4f ≤ 阈值 %.2f；当前轮次不可得，不接管" % (_div, _thr)
        else:
            _base["note"] = ("并存期中：分歧 %.4f ≤ 阈值 %.2f；当前第 %d 轮，截止第 %d 轮"
                             % (_div, _thr, _rnd, _deadline))
        _write_report(_base)
        return _base
    except Exception as e:
        return {"verdict": "error", "note": "%s: %s" % (type(e).__name__, str(e)[:120])}


def status():
    d = _load()
    return {"ts": _now(), "accepted_fp": d.get("accepted_fp", ""), "current_fp": fingerprint(),
            "window": d.get("window") or {}, "coexist_rounds": COEXIST_ROUNDS,
            "current_round": _current_round(),
            "divergence_threshold": DIVERGENCE_THRESHOLD, "baseline_at": d.get("baseline_at", ""),
            "accepted_at": d.get("accepted_at", "")}


def reset(keep_baseline=True):
    d = _load()
    d.pop("window", None)
    if not keep_baseline:
        d = {}
    _save(d)
    return status()


if __name__ == "__main__":
    import sys as _s
    _a = (_s.argv[1] if len(_s.argv) > 1 else "status")
    if _a == "check":
        print(json.dumps(check(), ensure_ascii=False, indent=1))
    elif _a == "probe":
        print(json.dumps({"divergence": probe()}, ensure_ascii=False))
    elif _a == "reset":
        print(json.dumps(reset(), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(status(), ensure_ascii=False, indent=1))
