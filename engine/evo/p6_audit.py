# -*- coding: utf-8 -*-
"""p6_audit.py - P6 影响审计日志（运维手册 2.4）
追加写 var/logs/p6_audit.jsonl，环形 1000 条；纯记录不参与裁决；失败静默。"""
import json, os, time

def audit_p6(rule_id, delta, hit, rule_obj):
    try:
        _log = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "..", "var", "logs", "p6_audit.jsonl")
        _log = os.path.normpath(_log)
        _d = os.path.dirname(_log)
        if _d and not os.path.exists(_d):
            os.makedirs(_d, exist_ok=True)
        _kind = "pattern" if "SuccessPattern" in str(type(rule_obj)) else "rule"
        _dir = "up" if delta > 0 else "down"
        _rec = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "rule_id": rule_id,
            "kind": _kind,
            "delta": round(float(delta), 3),
            "direction": _dir,
            "source": str((hit or {}).get("space", "")) + ":" + str((hit or {}).get("uid", ""))[:40],
            "score": round(float((hit or {}).get("score", 0) or 0), 3),
            # [S7-05] 分支标注（**派生量**，非独立读数）：arbiter 对「记忆支持拦截」分支执行
            #   规则 +0.1 / 模式 -0.1；对「记忆支持放行」分支执行 规则 -0.1 / 模式 +0.1。
            #   故由 kind×direction 可唯一反推分支，写进记录以免后续读者误读方向。
            "branch": ("block" if (_kind == "rule" and _dir == "up") or (
                _kind == "pattern" and _dir == "down") else "allow"),
            "branch_derived": True,
        }
        _line = json.dumps(_rec, ensure_ascii=False)
        _lines = []
        if os.path.exists(_log):
            try:
                with open(_log, "r", encoding="utf-8") as _f:
                    _lines = [l for l in _f.read().splitlines() if l.strip()]
            except Exception:
                _lines = []
        _lines.append(_line)
        if len(_lines) > 1000:
            _lines = _lines[-1000:]
        with open(_log, "w", encoding="utf-8") as _f:
            _f.write("\n".join(_lines) + "\n")
    except Exception:
        pass

# ────────────────────────────────────────────────────────────
# [S7-05] 方向复核汇总器
#   规格：复核 semantic_similarity 判据方向；若命名歧义 ⇒ 修正为 symmetric；
#         若抑制策略 ⇒ 保留但记录原因。
#   本器只做**读数**：给出 kind×direction×branch 分布与前后的时间跨度，
#   让「上调:下调」比与「哪条分支真的到得了」都可证，而不是靠猜。
# ────────────────────────────────────────────────────────────
def _log_path():
    return os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "..", "..", "var", "logs", "p6_audit.jsonl"))


def _rows():
    out = []
    for l in _read_lines(_log_path()):
        try:
            out.append(json.loads(l))
        except Exception:
            pass
    return out


def _read_lines(p):
    try:
        with open(p, "r", encoding="utf-8") as f:
            return [x for x in f.read().splitlines() if x.strip()]
    except Exception:
        return []


def direction_summary():
    """返回 kind×direction×branch 计数 + 时间跨度 + 分支可达性判定。"""
    rs = _rows()
    c = {}
    for r in rs:
        k = (str(r.get("kind")), str(r.get("direction")),
             str(r.get("branch") or ("block" if (r.get("kind") == "rule" and r.get("direction") == "up")
                                     or (r.get("kind") == "pattern" and r.get("direction") == "down")
                                     else "allow")))
        c[k] = c.get(k, 0) + 1
    down = sum(v for k, v in c.items() if k[1] == "down")
    up = sum(v for k, v in c.items() if k[1] == "up")
    blk = sum(v for k, v in c.items() if k[2] == "block")
    alw = sum(v for k, v in c.items() if k[2] == "allow")
    pat_down = c.get(("pattern", "down", "block"), 0)
    pat_up = c.get(("pattern", "up", "allow"), 0)
    return {"schema": "p6_direction/1", "n": len(rs),
            "first_ts": (rs[0].get("ts") if rs else None),
            "last_ts": (rs[-1].get("ts") if rs else None),
            "by_combo": {"%s/%s/%s" % k: v for k, v in sorted(c.items())},
            "down": down, "up": up,
            "ratio_down_to_up": (round(down / float(up), 3) if up else None),
            "branch_block": blk, "branch_allow": alw,
            "pattern_down": pat_down, "pattern_up": pat_up,
            "allow_branch_reachable": bool(alw),
            "note": ("down/up 与 branch 均由 kind×direction 派生；allow 分支计数为 0 即"
                     "「记忆支持放行」路径在观测窗口内一次都没到过。")}
