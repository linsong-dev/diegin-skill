#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shalou 桥接器 - PowerShell hooks 通过此脚本写入 Shalou"""
import sys, os, json
import hashlib
import uuid
sys.stdout.reconfigure(encoding="utf-8")

# 路径
CODEX_HOME = os.environ.get("CODEX_HOME", "")
if not CODEX_HOME:
    base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    CODEX_HOME = base if base.endswith(".codex") else os.path.join(base, ".codex")

SHALOU_STORAGE = os.path.join(CODEX_HOME, "shalou")


def _get_shalou(spaces=None, skip_dormant=False):
    """获取 Shalou 实例（[ACC-OPS-081 2026-09-26] 载入口径由调用方**显式**给定）。

    本脚本在工具调用钩子链路上被拉起（pre_tool 每 5 次 / stop 每次）：全量载入时每进程峰值 ~203MB，
    其中 55% 是检索永不采用的 dormant 单元。故：
      · record（只写）  → spaces=[]           不载任何单元（写入不依赖载入）
      · search（要检索）→ skip_dormant=True   休眠本就不参与检索/关系扩展
      · close（只关）   → spaces=[]           不载
    统计不走本函数（cmd_stats 直读 SQL），避免为一条计数把 4 万单元载进内存。
    """
    shalou_engine = os.path.join(SHALOU_STORAGE, "engine")
    if shalou_engine not in sys.path:
        sys.path.insert(0, shalou_engine)
    from shalou import core
    m = core.Shalou(storage_path=SHALOU_STORAGE, persist=True,
                    spaces=spaces, skip_dormant=skip_dormant)
    return m




def _wal_mod():
    # [v1.3.1 S4b] 懒加载 local_wal（写入失败转存通道），避免引擎冷启动硬依赖。
    import importlib.util as _iu
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'local_wal.py')
    _spec = _iu.spec_from_file_location('dgen_local_wal', _p)
    _m = _iu.module_from_spec(_spec)
    _spec.loader.exec_module(_m)
    return _m


def _wal_error(code, detail, op):
    # 错误码落地（S4-08）：失败不阻塞调用方。
    try:
        _wal_mod().emit_error(code, detail, op=op)
    except Exception:
        pass


def _wal_degrade(source, text, space, err, client_request_id=""):
    # S4-02 失败转存：写入意图进 wal.jsonl（不丢弃）+ 审计 [SHALOU-WRITE-FAIL]。
    try:
        _m = _wal_mod()
        _m.append('shalou_write',
                  {'source': source, 'text': str(text)[:2000], 'space': space,
                   'err': str(err)[:300],
                   'client_request_id': str(client_request_id or '')},
                  error_code='SHALOU-WRITE-FAIL')
        _m.emit_error('SHALOU-WRITE-FAIL',
                      'record 写入失败，已转存 wal：%s' % str(err)[:200], op='shalou_write')
    except Exception:
        pass


def _stable_uid(source, client_request_id):
    digest = hashlib.sha256(str(client_request_id).encode("utf-8")).hexdigest()[:20]
    return "hook_%s_%s" % (source, digest)


def record_once(source, text, space="codex", uid=None, client_request_id=""):
    """Perform one Shalou write without retry, CLI exit, or WAL fallback.

    WAL replay uses this API so a failed attempt is reported as a retryable
    result instead of being degraded into a second WAL record.
    """
    request_id = str(client_request_id or "")
    stable_uid = str(uid or "") or (
        _stable_uid(source, request_id)
        if request_id
        else "hook_%s_%s" % (
            source,
            uuid.uuid4().hex,
        )
    )
    m = None
    try:
        m = _get_shalou(spaces=[])
        m.add_unit(
            text=text,
            source="hook_%s" % source,
            uid=stable_uid,
            space=space,
        )
        m.save()
        return True, stable_uid
    except Exception as exc:
        return False, "%s: %s" % (type(exc).__name__, str(exc)[:300])
    finally:
        if m is not None:
            try:
                m.close()
            except Exception:
                pass


def cmd_record(args):
    """记录一条上下文到 Shalou CODEX 空间
    用法: shalou_bridge.py record <source> <text> [space]
    """
    if len(args) < 2:
        print("ERROR: need source and text")
        return 1
    source = args[0]
    allowed_spaces = (
        "codex", "rule", "pattern", "trade", "abstract",
        "state", "chat", "raw_chat", "raw_file",
    )
    space = "codex"
    if len(args) >= 3 and args[-1] in allowed_spaces:
        text = " ".join(args[1:-1])
        space = args[-1]
    else:
        text = " ".join(args[1:])
    # P1 写入脱敏：token/凭证不落库（优先复用 diegin_integration 单一事实源，失败则内联兜底）
    try:
        from shalou.diegin_integration import sanitize_text
        text = sanitize_text(text)
    except Exception:
        import re as _re
        for _p in (r"gh[pousr]_[A-Za-z0-9]{20,}", r"sk-[A-Za-z0-9]{20,}",
                   r"x-access" + r"-token:[^\s@]+@", r"AIza[0-9A-Za-z_-]{20,}"):
            text = _re.sub(_p, "[REDACTED]", text)
    # 检查末尾是否指定空间
    if text.endswith(")") and "(" in text:
        parts = text.rsplit("(", 1)
        sp = parts[1].rstrip(")").strip()
        if sp in allowed_spaces:
            space = sp
            text = parts[0].strip()
    
    client_request_id = "shalou_write_%s" % uuid.uuid4().hex
    uid = _stable_uid(source, client_request_id)
    _last = "unknown"
    for _k in range(4):
        if _k:
            import time as _t
            _t.sleep(1.0)
        try:
            _ok, _detail = record_once(
                source,
                text,
                space=space,
                uid=uid,
                client_request_id=client_request_id,
            )
        except Exception as _exc:
            _ok, _detail = False, _exc
        if _ok:
            print(
                ("OK: %s -> %s" % (_detail, space))
                if not _k
                else "OK(retry%d): %s" % (_k, _detail)
            )
            return 0
        _last = _detail
    _wal_degrade(
        source,
        text,
        space,
        _last,
        client_request_id=client_request_id,
    )
    print('STORED_TO_WAL: %s' % _last)
    return 0


def cmd_search(args):
    """语义搜索
    用法: shalou_bridge.py search <query> [space] [top_k]
    """
    if len(args) < 1:
        print("ERROR: need query")
        return 1
    query = args[0]
    space = args[1] if len(args) > 1 else None
    top_k = int(args[2]) if len(args) > 2 else 5
    
    try:
        m = _get_shalou(skip_dormant=True)
        spaces = [space] if space else None
        results = m.retrieve(query, top_k=top_k, spaces=spaces)
        out = []
        for u, s in results:
            out.append({"score": round(s, 3), "space": u.space, "text": u.text[:200]})
        print(json.dumps(out, ensure_ascii=False))
        m.close()
        return 0
    except Exception as e:
        print('ERROR: %s' % e)
        _wal_error('SHALOU-READ-FAIL', 'search 读取失败: %s' % str(e)[:200], 'search')
        return 1


def cmd_stats(args):
    """查看 Shalou 状态（[ACC-OPS-081 2026-09-26] 直读 SQL 计数）

    统计只需要条数，为此把 4 万单元载进内存毫无意义（旧实现峰值 ~203MB）。
    输出口径与旧 space_stats() 一致：12 个已注册空间全列（无数据记 0）；
    库内未注册空间不计（旧 _load 也把它们丢弃在 _spaces.get(space) is None 处）。
    """
    try:
        import pathlib, sqlite3
        from shalou import core as _core
        names = [getattr(_core.Shalou, _n) for _n in dir(_core.Shalou)
                 if _n.startswith("SPACE_")]
        stats = {n: 0 for n in names}
        db = os.path.join(SHALOU_STORAGE, "memory.db")
        if os.path.exists(db):
            con = sqlite3.connect(pathlib.Path(db).absolute().as_uri() + "?mode=ro",
                                  uri=True, timeout=3.0)
            for sp, c in con.execute("SELECT space, COUNT(*) FROM memory_units GROUP BY space"):
                if sp in stats:
                    stats[sp] = c
            con.close()
        print(json.dumps(stats, ensure_ascii=False))
        return 0
    except Exception as e:
        print(f"ERROR: {e}")
        return 1


def cmd_close(args):
    """安全关闭 Shalou"""
    try:
        from shalou import core
        m = core.Shalou(storage_path=SHALOU_STORAGE, persist=True, spaces=[])
        m.close()
        return 0
    except:
        return 0


def run(argv=None):
    """Run the CLI contract and return an exit code without terminating."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("Usage: shalou_bridge.py <record|search|stats|close> [args...]")
        return 1
    
    command = args[0]
    args = args[1:]
    
    commands = {
        "record": cmd_record,
        "search": cmd_search,
        "stats": cmd_stats,
        "close": cmd_close,
    }
    
    handler = commands.get(command)
    if not handler:
        print(f"Unknown command: {command}")
        return 1
    
    result = handler(args)
    return int(result if result is not None else 0)


def main(argv=None):
    raise SystemExit(run(argv))


if __name__ == "__main__":
    main()
