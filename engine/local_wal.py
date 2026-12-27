# -*- coding: utf-8 -*-
'''S4b 本地 WAL + 丢弃/孤儿重放（对应 Shalou §1.3 / §4.1 / §4.2 / §8；补充 I-05 / I-08）。

职责（S4b 八项逐条对应）
----------------------------------------------------------
  S4-01  var/local/wal.jsonl 建立：每行 {op, payload, round_id, tries, ts}，上限 wal.max_size=200
  S4-02  写入失败降级：Shalou 写失败 -> 追加 wal -> 不阻塞当前轮；恢复后 FIFO 重放；
         幂等键 (id, round_id, event_seq)；重放不预分配 event_seq（I-05），落盘时才取号
  S4-03  detect_dropped 迁移：旧 200 条迁入 wal，字段补全 {op, payload, round_id, tries}；
         旧文件另存 detect_dropped.legacy.jsonl；此后新丢弃由 ingest_dropped() 增量并入（幂等）
  S4-04  重放游标 wal.replay_cursor：每轮入口检查，按 FIFO 重试 3 次；3 次失败 -> dead_letter.jsonl 并移除
  S4-05  detect_health 分母补齐：total_unknown 初始化 0；校验
         total_unknown + total_ok + total_defer + total_unresolvable == total_processed
  S4-06  确认时序以轮次为准：自然时间只作审计时间戳，判定字段记轮次
  S4-07  evidence_trail 孤儿清理：每 50 轮扫描；rule_id 不存在 -> 移入 evidence_trail_orphan.jsonl
  S4-08  错误码落地：SHALOU-WRITE-FAIL / SHALOU-READ-FAIL / WAL_OVERFLOW / PENDING_QUEUE_OVERFLOW

设计纪律
--------
  · 只加不改：本模块是新增通道，不改动钩子（受保护面）行为；审计只写带前缀的新行。
  · 失败不阻塞：本模块任何异常都不得冒到调用方（每轮入口 try/except 兜底）。
  · 不引入新依赖：仅标准库。
'''
from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
import sys


def base_dir() -> str:
    env = (os.environ.get('DGEN_ROOT') or '').strip()
    cands = []
    for c in (env, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))):
        if c and c not in cands:
            cands.append(c)
    for c in cands:
        try:
            if os.path.isfile(os.path.join(c, 'var', 'state', 'self_mirror.json')):
                return c
        except Exception:
            continue
    for c in cands:
        try:
            if os.path.isdir(os.path.join(c, 'var', 'state')):
                return c
        except Exception:
            continue
    return cands[-1]


def paths(b=None):
    b = b or base_dir()
    local = os.path.join(b, 'var', 'local')
    state = os.path.join(b, 'var', 'state')
    logs = os.path.join(b, 'var', 'logs')
    return {
        'base': b,
        'local': local,
        'state': state,
        'logs': logs,
        'wal': os.path.join(local, 'wal.jsonl'),
        'wal_state': os.path.join(local, 'wal_state.json'),
        'dead_letter': os.path.join(local, 'dead_letter.jsonl'),
        'wal_errors': os.path.join(local, 'wal_errors.jsonl'),
        'wal_replay': os.path.join(local, 'wal_replay.jsonl'),
        'rules': os.path.join(b, 'engine', 'evo', 'rules'),
        'dropped': os.path.join(state, 'detect_dropped.jsonl'),
        'dropped_legacy': os.path.join(state, 'detect_dropped.legacy.jsonl'),
        'pending': os.path.join(state, 'detect_pending.json'),
        'health': os.path.join(state, 'detect_health.json'),
        'trail': os.path.join(state, 'evidence_trail.json'),
        'trail_orphan': os.path.join(state, 'evidence_trail_orphan.jsonl'),
        'self_mirror': os.path.join(state, 'self_mirror.json'),
        'audit': os.path.join(logs, 'diegin_audit.log'),
        'events': os.path.join(logs, 'dgen_events.jsonl'),
    }


DEFAULT_MAX_SIZE = 200
MAX_TRIES = 3
REPLAY_BATCH = 50
ORPHAN_SWEEP_EVERY = 50
# [S6-01 · I-01 唯一化] 此处**不再声明** pending 上限：唯一真源 =
#   var/state/thresholds.json 的 pending.max_size（声明处 engine/evo/thresholds.py）。
#   保留同名函数只为兼容旧调用点，返回值来自 get_config，不再有第二处字面量。
def pending_limit(b=None, default=100):
    """S6-01：待确认队列上限（唯一真源 thresholds.json: pending.max_size，默认 100）。"""
    try:
        sys.path.insert(0, os.path.join(paths(b)["base"], "engine", "evo"))
        from thresholds import get_config_int
        return int(get_config_int("pending.max_size", default))
    except Exception:
        return int(default)

ERROR_CODES = {
    'SHALOU-WRITE-FAIL': 'Shalou 写入失败：重试 3 次仍失败 ⇒ 降级写入 wal.jsonl，不阻塞当前轮',
    'SHALOU-READ-FAIL': 'Shalou 读取失败 ⇒ 调用方按 §4.2 降级（预策律保守默认 / 自照镜跳过）',
    'WAL_OVERFLOW': 'wal.jsonl 超上限 ⇒ 最旧记录出列（丢弃留痕，可审计）',
    'PENDING_QUEUE_OVERFLOW': '待确认队列超上限 ⇒ 溢出留痕（dropped_priority / queue_length）',
}


def _now_iso():
    return datetime.datetime.now().isoformat()


def current_round(explicit=None, b=None):
    if explicit:
        try:
            return int(explicit)
        except Exception:
            pass
    try:
        with io.open(paths(b)['self_mirror'], encoding='utf-8-sig') as f:
            return int((json.load(f) or {}).get('round') or 0)
    except Exception:
        return 0


def log_audit(msg, round_id=None, b=None):
    try:
        p = paths(b)
        d = os.path.dirname(p['audit'])
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        rid = current_round(round_id, b)
        ts = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
        line = ts + ' ' + ('[round=%d seq=-] ' % rid) + str(msg) + '\n'
        with io.open(p['audit'], 'a', encoding='utf-8') as f:
            f.write(line)
    except Exception:
        pass


def _read_json(path, default=None):
    try:
        with io.open(path, encoding='utf-8-sig') as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    tmp = path + '.tmp_wal'
    with io.open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _read_jsonl(path):
    out = []
    try:
        with io.open(path, encoding='utf-8-sig') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        pass
    return out


def _write_jsonl(path, recs):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    tmp = path + '.tmp_wal'
    with io.open(tmp, 'w', encoding='utf-8') as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    os.replace(tmp, path)


def _append_jsonl(path, rec):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with io.open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def sync_shalou_local_wal_size(count=None, b=None):
    """Mirror the physical WAL queue length into S09 persistence.

    The file remains the recovery source. A failed mirror is deliberately
    silent and retried by the next append/replay, because the WAL must keep
    working even while Shalou is unavailable.
    """
    p = paths(b)
    if count is None:
        count = len([r for r in _read_jsonl(p['wal']) if isinstance(r, dict)])
    try:
        engine_root = os.path.join(p['base'], 'engine')
        if engine_root not in sys.path:
            sys.path.insert(0, engine_root)
        from evo.engine_state import set_engine_state
        result = set_engine_state(
            '/persistence/local_wal_size',
            int(count),
            codex_home=os.path.dirname(os.path.abspath(p['base'])),
        )
        return bool(result.get('ok'))
    except Exception:
        return False


def default_state():
    return {
        'schema_version': '1.0',
        'max_size': DEFAULT_MAX_SIZE,
        'max_tries': MAX_TRIES,
        'replay_cursor': 0,
        'next_wal_seq': 1,
        'dead_letter_total': 0,
        'overflow_total': 0,
        'replay_total': 0,
        'ingested_keys': [],
        'error_counts': {},
        'last_orphan_sweep_round': 0,
        'updated_round': 0,
        'updated_at': '',
    }


def load_state(b=None):
    p = paths(b)
    st = _read_json(p['wal_state'])
    if not isinstance(st, dict):
        st = default_state()
    base = default_state()
    for k, v in base.items():
        if k not in st or st.get(k) is None:
            st[k] = v
    for k in ('replay_cursor', 'next_wal_seq', 'dead_letter_total', 'overflow_total',
              'replay_total', 'max_size', 'max_tries', 'last_orphan_sweep_round',
              'updated_round'):
        try:
            st[k] = int(st.get(k) or 0)
        except Exception:
            st[k] = base[k]
    if not isinstance(st.get('error_counts'), dict):
        st['error_counts'] = {}
    if not isinstance(st.get('ingested_keys'), list):
        st['ingested_keys'] = []
    return st


def save_state(st, b=None):
    st['updated_at'] = _now_iso()
    _write_json(paths(b)['wal_state'], st)
    return st


def emit_error(code, detail, round_id=None, op=None, severity='error', b=None):
    '''错误码落地（S4-08）：落 wal_errors.jsonl + 计数 + 带前缀审计行。'''
    try:
        p = paths(b)
        rid = current_round(round_id, b)
        rec = {
            'ts': _now_iso(),
            'round_id': rid,
            'error_code': str(code),
            'op': op,
            'severity': severity,
            'detail': str(detail)[:500],
        }
        _append_jsonl(p['wal_errors'], rec)
        st = load_state(b)
        ec = dict(st.get('error_counts') or {})
        ec[str(code)] = int(ec.get(str(code), 0) or 0) + 1
        st['error_counts'] = ec
        st['updated_round'] = rid
        save_state(st, b)
        log_audit('[' + str(code) + '] ' + str(detail)[:400], rid, b)
        return rec
    except Exception:
        return None


def append(op, payload, round_id=None, error_code=None, b=None):
    '''WAL 追加（S4-01/S4-02）：降级写入入口，不阻塞当前轮。'''
    p = paths(b)
    st = load_state(b)
    recs = _read_jsonl(p['wal'])
    seq = int(st.get('next_wal_seq') or 1)
    if not isinstance(payload, (dict, list)):
        payload = {'value': payload}
    rec = {
        'wal_seq': seq,
        'id': 'wal_%d' % seq,
        'op': str(op),
        'payload': payload,
        'round_id': current_round(round_id, b),
        'tries': 0,
        'ts': _now_iso(),
        'event_seq': None,
    }
    replay_key = replay_key_for_record(rec, b)
    if replay_key:
        rec['idempotency_key'] = replay_key
    if error_code:
        rec['error_code'] = str(error_code)
    recs.append(rec)
    max_size = int(st.get('max_size') or DEFAULT_MAX_SIZE)
    overflow = 0
    if len(recs) > max_size:
        overflow = len(recs) - max_size
        recs = recs[overflow:]
        st['overflow_total'] = int(st.get('overflow_total') or 0) + overflow
    _write_jsonl(p['wal'], recs)
    st['next_wal_seq'] = seq + 1
    st['updated_round'] = rec['round_id']
    save_state(st, b)
    sync_shalou_local_wal_size(len(recs), b)
    if overflow:
        emit_error('WAL_OVERFLOW', 'wal 超上限 %d 条，最旧 %d 条出列' % (max_size, overflow),
                   rec['round_id'], op=str(op), b=b)
    return rec


def _scan_transcript(tpath, call_id):
    '''在来源转录里按记录配对找回退出码（口径同 ACC-OPS-120：只认 function_call_output 记录）。'''
    try:
        if not tpath or not os.path.isfile(tpath):
            return (False, 'tpath_unreadable')
        size = os.path.getsize(tpath)
        with io.open(tpath, 'rb') as f:
            if size > 4 * 1024 * 1024:
                f.seek(size - 4 * 1024 * 1024)
            text = f.read().decode('utf-8', 'replace')
        if call_id and call_id not in text:
            return (False, 'call_absent')
        import re as _re
        pat = _re.compile(r'Process exited with code (-?[0-9]+)')
        for line in text.splitlines():
            if call_id and call_id not in line:
                continue
            if 'function_call_output' not in line:
                continue
            m = pat.search(line)
            if m:
                return (True, 'exit=' + m.group(1))
        return (False, 'output_no_exit')
    except Exception as e:
        return (False, 'scan_error:' + type(e).__name__)


def _retry_shalou_write(payload):
    '''S4-02 重放：按记录重试 Shalou 写入（懒加载，失败即降级）。'''
    try:
        import importlib.util
        mod_path = os.path.join(paths(payload.get('_base'))['base'] if isinstance(payload, dict) else base_dir(),
                                'engine', 'shalou_bridge.py')
        spec = importlib.util.spec_from_file_location('dgen_shalou_bridge_replay', mod_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        source = str(payload.get('source') or 'wal_replay')
        text = str(payload.get('text') or '')
        space = str(payload.get('space') or 'codex')
        request_id = str(payload.get('client_request_id') or '')
        uid = (
            'hook_%s_%s' % (
                source,
                hashlib.sha256(request_id.encode('utf-8')).hexdigest()[:20],
            )
            if request_id
            else None
        )
        ok, detail = mod.record_once(
            source,
            text,
            space=space,
            uid=uid,
            client_request_id=request_id,
        )
        if ok:
            return (True, 'rewritten')
        return (False, 'shalou_record_failed:%s' % str(detail)[:160])
    except Exception as e:
        return (False, 'handler_error:' + type(e).__name__)


def _retry_w13_audit(payload):
    """Replay a durable W13 audit request through the non-exiting API."""
    try:
        import importlib.util
        base = (
            payload.get('_base')
            if isinstance(payload, dict)
            else None
        ) or base_dir()
        mod_path = os.path.join(
            paths(base)['base'],
            'engine',
            'evo',
            'audit_v131.py',
        )
        spec = importlib.util.spec_from_file_location(
            'dgen_audit_v131_replay',
            mod_path,
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.retry_audit(payload)
    except Exception as exc:
        return (False, 'handler_error:' + type(exc).__name__)


def resolve_record(rec, handler=None):
    '''判定单条 wal 记录是否已可了结。返回 (bool, why)。'''
    op = str(rec.get('op') or '')
    payload = rec.get('payload') if isinstance(rec.get('payload'), dict) else {}
    if handler is not None:
        try:
            r = handler(rec)
            if isinstance(r, tuple) and len(r) == 2:
                return (bool(r[0]), str(r[1]))
        except Exception:
            return (False, 'handler_error')
    if op == 'detect_drop':
        terminal_reason = str(payload.get('reason') or '').strip()
        if terminal_reason:
            # detect_dropped.jsonl is already the retention archive. Once the
            # dropped call has a terminal reason there is no write side effect
            # to reconcile, so close the WAL copy without manufacturing a
            # dead letter. This is what lets historical observation rows drain.
            return (True, 'archived_detect_drop:' + terminal_reason)
        return _scan_transcript(payload.get('tpath'), payload.get('id'))
    if op == 'shalou_write':
        return _retry_shalou_write(payload)
    if op == 'w13_audit':
        return _retry_w13_audit(payload)
    return (False, 'op_unhandled:' + op)


def _replay_storage(b=None):
    """Resolve the sibling Shalou storage for a Diegin WAL root."""
    base = os.path.abspath(paths(b)['base'])
    candidates = [
        os.path.join(os.path.dirname(base), 'shalou'),
        os.path.join(base, 'shalou'),
    ]
    codex_home = os.environ.get('CODEX_HOME')
    if codex_home:
        candidates.append(
            os.path.join(os.path.abspath(codex_home), 'shalou')
        )
    for candidate in candidates:
        if os.path.isfile(os.path.join(candidate, 'memory.db')):
            return candidate
    return candidates[0]


def replay_key_for_record(rec, b=None):
    """Return the stable W01-W13 replay key for a WAL record, if provable."""
    if not isinstance(rec, dict):
        return ""
    payload = rec.get('payload') if isinstance(rec.get('payload'), dict) else {}
    client_request_id = str(
        payload.get('client_request_id') or rec.get('client_request_id') or ''
    ).strip()
    object_id = (
        payload.get('object_id')
        or payload.get('business_id')
        or payload.get('id')
        or ''
    )
    round_id = rec.get('round_id') or payload.get('round_id') or ''
    payload_hash = str(payload.get('payload_hash') or '').strip()
    if not client_request_id and (
        not object_id or not round_id or not payload_hash
    ):
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(',', ':'),
        )
        payload_hash = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
    try:
        import shalou.core as shalou_core

        return shalou_core.replay_dedup_key(
            client_request_id=client_request_id,
            object_id=object_id,
            round_id=round_id,
            payload_hash=payload_hash,
        )
    except Exception:
        return ""


def _replay_lookup(rec, b=None):
    key = str(
        rec.get('idempotency_key') or replay_key_for_record(rec, b) or ''
    )
    if not key:
        return None
    try:
        import shalou.core as shalou_core

        return shalou_core.replay_dedup_get(_replay_storage(b), key)
    except Exception:
        return None


def _replay_commit(rec, why, b=None):
    key = str(
        rec.get('idempotency_key') or replay_key_for_record(rec, b) or ''
    )
    if not key:
        return None
    payload = rec.get('payload') if isinstance(rec.get('payload'), dict) else {}
    try:
        import shalou.core as shalou_core

        return shalou_core.replay_dedup_put(
            _replay_storage(b),
            key,
            workflow_id=str(
                payload.get('workflow_id') or rec.get('op') or ''
            ),
            client_request_id=str(
                payload.get('client_request_id') or ''
            ),
            object_id=(
                payload.get('object_id')
                or payload.get('business_id')
                or payload.get('id')
                or ''
            ),
            round_id=str(
                rec.get('round_id') or payload.get('round_id') or ''
            ),
            payload_hash=str(payload.get('payload_hash') or ''),
            audit_id=str(
                payload.get('audit_id') or rec.get('audit_id') or ''
            ),
            event_seq=payload.get('event_seq') or rec.get('event_seq'),
            ack={
                'ok': True,
                'reason': str(why),
                'wal_id': rec.get('id'),
            },
        )
    except Exception:
        return None


def replay(round_id=None, batch=REPLAY_BATCH, dry_run=False, handler=None, b=None):
    '''S4-04 重放：每轮入口检查游标，FIFO 重试 3 次，3 次失败 -> dead_letter.jsonl 并移除。'''
    p = paths(b)
    rid = current_round(round_id, b)
    st = load_state(b)
    recs = [r for r in _read_jsonl(p['wal']) if isinstance(r, dict)]
    recs.sort(key=lambda r: int(r.get('wal_seq') or 0))
    head = recs[:max(0, int(batch))]
    tail = recs[len(head):]
    resolved = []
    retried = []
    dead = []
    keep = []
    for r in head:
        duplicate = _replay_lookup(r, b)
        if duplicate:
            resolved.append((
                int(r.get('wal_seq') or 0),
                'replay_dedup_hit:%s'
                % (duplicate.get('audit_id') or duplicate.get('key') or ''),
            ))
            continue
        ok, why = resolve_record(r, handler)
        if ok:
            resolved.append((int(r.get('wal_seq') or 0), str(why)))
            if not dry_run:
                _replay_commit(r, why, b)
            continue
        r['tries'] = int(r.get('tries') or 0) + 1
        if r['tries'] >= int(st.get('max_tries') or MAX_TRIES):
            dead.append((r, str(why)))
        else:
            retried.append((int(r.get('wal_seq') or 0), r['tries'], str(why)))
            keep.append(r)
    keep = keep + tail
    cursor = max([int(r.get('wal_seq') or 0) for r in head] or [int(st.get('replay_cursor') or 0)])
    out = {
        'round_id': rid,
        'attempted': len(head),
        'resolved': len(resolved),
        'retried': len(retried),
        'dead_lettered': len(dead),
        'remaining': len(keep),
        'dry_run': bool(dry_run),
        'samples': (retried[:5], [int(r.get('wal_seq') or 0) for r, _w in dead][:5]),
    }
    if dry_run:
        return out
    if dead:
        for r, why in dead:
            _append_jsonl(p['dead_letter'], {
                'ts': _now_iso(),
                'round_id': rid,
                'wal_seq': r.get('wal_seq'),
                'id': r.get('id'),
                'op': r.get('op'),
                'tries': r.get('tries'),
                'reason': why,
                'payload': r.get('payload'),
            })
        st['dead_letter_total'] = int(st.get('dead_letter_total') or 0) + len(dead)
    if resolved or dead:
        _append_jsonl(p['wal_replay'], {
            'ts': _now_iso(),
            'round_id': rid,
            'resolved': resolved[:20],
            'dead': [int(r.get('wal_seq') or 0) for r, _w in dead][:20],
        })
    st['replay_total'] = int(st.get('replay_total') or 0) + len(resolved)
    st['replay_cursor'] = cursor
    save_state(st, b)
    _write_jsonl(p['wal'], keep)
    sync_shalou_local_wal_size(len(keep), b)
    return out


def ingest_dropped(round_id=None, b=None):
    '''S4-03 增量并入：detect_dropped.jsonl 里未并入过的条目 -> wal（幂等键 id|ts）。'''
    p = paths(b)
    recs = _read_jsonl(p['dropped'])
    st = load_state(b)
    seen = set(str(x) for x in (st.get('ingested_keys') or []))
    n = 0
    for r in recs:
        if not isinstance(r, dict):
            continue
        key = '%s|%s' % (r.get('id'), r.get('ts'))
        if key in seen:
            continue
        append('detect_drop', {
            'id': r.get('id'),
            'reason': r.get('reason'),
            'tries': r.get('tries'),
            'tpath': r.get('tpath'),
            'cmd': str(r.get('cmd') or '')[:200],
            'note': r.get('note'),
            'src_ts': r.get('ts'),
        }, round_id, error_code=None, b=b)
        seen.add(key)
        n += 1
    if n:
        st = load_state(b)
        st['ingested_keys'] = sorted(seen)[-2000:]
        save_state(st, b)
    return n


def migrate_dropped(round_id=None, b=None, keep_legacy=True):
    '''S4-03 一次性迁移：detect_dropped.jsonl 全量 -> wal；旧文件另存 detect_dropped.legacy.jsonl。'''
    p = paths(b)
    recs = _read_jsonl(p['dropped'])
    st = load_state(b)
    seen = set(str(x) for x in (st.get('ingested_keys') or []))
    n = 0
    for r in recs:
        if not isinstance(r, dict):
            continue
        key = '%s|%s' % (r.get('id'), r.get('ts'))
        if key in seen:
            continue
        append('detect_drop', {
            'id': r.get('id'),
            'reason': r.get('reason'),
            'tries': int(r.get('tries') or 0),
            'tpath': r.get('tpath'),
            'cmd': str(r.get('cmd') or '')[:200],
            'note': r.get('note'),
            'src_ts': r.get('ts'),
        }, round_id, error_code=None, b=b)
        seen.add(key)
        n += 1
    if keep_legacy and os.path.isfile(p['dropped']):
        with io.open(p['dropped'], encoding='utf-8-sig') as f:
            body = f.read()
        if body.strip():
            with io.open(p['dropped_legacy'], 'a', encoding='utf-8') as f:
                f.write(body if body.endswith('\n') else body + '\n')
        os.remove(p['dropped'])
    st = load_state(b)
    st['ingested_keys'] = sorted(seen)[-2000:]
    save_state(st, b)
    return {'migrated': n, 'legacy_written': bool(keep_legacy), 'legacy_path': p['dropped_legacy']}


def reconcile_detect_health(round_id=None, b=None, repair=False):
    '''S4-05 分母校验；只有显式 repair 才从四项计数重建总处理数。'''
    p = paths(b)
    h = _read_json(p['health'])
    if not isinstance(h, dict):
        h = {}
    changed = False
    count_keys = ('total_unknown', 'total_ok', 'total_defer', 'total_unresolvable')
    for k in count_keys + ('consecutive_unknown',):
        if h.get(k) is None:
            h[k] = 0
            changed = True
    counts = {}
    for k in count_keys:
        try:
            counts[k] = max(0, int(h.get(k) or 0))
        except (TypeError, ValueError, OverflowError):
            counts[k] = 0
        if h.get(k) != counts[k]:
            h[k] = counts[k]
            changed = True
    expected = sum(counts.values())
    old_processed = h.get('total_processed')
    missing_processed = old_processed is None
    if missing_processed:
        processed = expected
        ok = True
        h['total_processed'] = expected
        h['denominator_basis'] = 'reconstructed_from_components'
        changed = True
    else:
        try:
            processed = max(0, int(old_processed))
        except (TypeError, ValueError, OverflowError):
            processed = 0
        ok = processed == expected

    rule = 'total_unknown + total_ok + total_defer + total_unresolvable == total_processed'
    if h.get('denominator_rule') != rule:
        h['denominator_rule'] = rule
        changed = True
    if h.get('denominator_expected') != expected:
        h['denominator_expected'] = expected
        changed = True

    if not missing_processed and not ok and repair:
        h['denominator_repaired_from'] = processed
        h['denominator_repaired_at'] = _now_iso()
        h['denominator_repair_reason'] = (
            'explicit repair reconstructed total_processed from four counters'
        )
        processed = expected
        ok = True
        h['total_processed'] = expected
        h['denominator_basis'] = 'explicit_repair_from_components'
        changed = True

    delta = processed - expected
    if h.get('denominator_delta') != delta:
        h['denominator_delta'] = delta
        changed = True
    if h.get('denominator_ok') is not ok:
        h['denominator_ok'] = ok
        changed = True
    if changed:
        h['denominator_checked_round'] = current_round(round_id, b)
        _write_json(p['health'], h)
    return {'total_processed': processed,
            'total_ok': counts['total_ok'],
            'total_defer': counts['total_defer'],
            'total_unknown': counts['total_unknown'],
            'total_unresolvable': counts['total_unresolvable'],
            'denominator_expected': expected,
            'denominator_delta': delta,
            'denominator_ok': ok,
            'changed': changed}


def _known_rule_ids(p):
    known = set()
    for fn in ('interception_rules.json', 'interception_rules_archive.json',
               'success_patterns.json', 'success_patterns_archive.json',
               'meta_experiences.json'):
        for it in (_read_json(os.path.join(p['rules'], fn)) or []):
            if isinstance(it, dict) and it.get('id'):
                known.add(str(it['id']))
    dr = os.path.join(p['rules'], 'domain_rules')
    if os.path.isdir(dr):
        for fn in os.listdir(dr):
            if not fn.endswith('.json'):
                continue
            for it in (_read_json(os.path.join(dr, fn)) or []):
                if isinstance(it, dict) and it.get('id'):
                    known.add(str(it['id']))
    return known


def sweep_evidence_orphans(round_id=None, force=False, b=None):
    '''S4-07 孤儿清理：每 50 轮扫描；rule_id 不存在 -> 移入 evidence_trail_orphan.jsonl。'''
    p = paths(b)
    rid = current_round(round_id, b)
    st = load_state(b)
    last = int(st.get('last_orphan_sweep_round') or 0)
    if (not force) and last and (rid - last) < ORPHAN_SWEEP_EVERY:
        return {'skipped': True, 'last_sweep_round': last, 'next_due_round': last + ORPHAN_SWEEP_EVERY}
    known = _known_rule_ids(p)
    trail = _read_json(p['trail'])
    if not isinstance(trail, list):
        trail = []
    keep = []
    orphan = []
    for e in trail:
        rid_ = str(e.get('rule_id') or '') if isinstance(e, dict) else ''
        if rid_ and rid_ in known:
            keep.append(e)
        else:
            orphan.append(e)
    if orphan:
        for e in orphan:
            rec = dict(e) if isinstance(e, dict) else {'raw': e}
            rec['marked_orphan_round'] = rid
            rec['orphan_reason'] = 'rule_id_not_found'
            _append_jsonl(p['trail_orphan'], rec)
        _write_json(p['trail'], keep)
    st = load_state(b)
    st['last_orphan_sweep_round'] = rid
    save_state(st, b)
    return {'skipped': False, 'trail_before': len(trail), 'kept': len(keep),
            'orphans_moved': len(orphan), 'round_id': rid}


def check_pending_overflow(round_id=None, b=None, limit=None):
    '''S6-03 · I-08 溢出仲裁（原 S4-08 只留痕不丢弃，口径已升级）。

    规则：超上限即**真实丢弃** —— 按优先级从低到高丢最旧项；同优先级丢最旧。
    审计：pending_overflow 事件（pending_id / dropped_priority / queue_length）。
    上限真源：thresholds.json 的 pending.max_size（S6-01 唯一化，此处不再有字面量）。
    队列真源：var/state/pending_queue.json（S6-02 新增件）；detect_pending.json 是
      工具退出码解析队列，语义不同，仅作 legacy 读数回报，不参与仲裁。
    '''
    lim = int(limit or pending_limit(b))
    try:
        sys.path.insert(0, os.path.join(paths(b)['base'], 'engine', 'evo'))
        import pending_queue as pq
        d = pq.load()
        arb = pq.arbitrate(d, round_id=current_round(round_id, b) if 'current_round' in globals() else round_id, limit=lim)
        if arb.get('dropped_n'):
            pq.save(d)
            emit_error('PENDING_QUEUE_OVERFLOW',
                       'pending 队列超上限 %d 条 ⇒ 丢弃 %d 条（最旧低优先级优先）'
                       % (lim, arb['dropped_n']),
                       round_id, op='pending', severity='warn', b=b)
        leg = _read_json(paths(b)['pending'])
        leg_n = len((leg or {}).get('pending') or []) if isinstance(leg, dict) else (len(leg) if isinstance(leg, list) else 0)
        return {'pending': arb.get('queue_length'), 'limit': lim,
                'overflow': bool(arb.get('dropped_n')), 'dropped_n': arb.get('dropped_n'),
                'pending_overflow_count': d.get('pending_overflow_count'),
                'legacy_detect_pending_n': leg_n,
                'error_code': 'PENDING_QUEUE_OVERFLOW' if arb.get('dropped_n') else None}
    except Exception as e:
        return {'pending': None, 'limit': lim, 'overflow': False, 'error': type(e).__name__}


def round_maintenance(round_id=None, b=None, replay_batch=REPLAY_BATCH):
    '''每轮入口检查（S4-02 / S4-04 / S4-05 / S4-07 / S4-08）。任何失败都不得冒到调用方。'''
    out = {'round_id': current_round(round_id, b)}
    for key, fn in (('replay', replay),
                    ('ingested', ingest_dropped),
                    ('health', reconcile_detect_health),
                    ('pending', check_pending_overflow),
                    ('orphans', sweep_evidence_orphans)):
        try:
            if key == 'replay':
                out[key] = fn(round_id, batch=replay_batch, b=b)
            elif key == 'ingested':
                out[key] = fn(round_id, b)
            else:
                out[key] = fn(round_id, b=b)
        except Exception as e:
            out[key] = {'error': type(e).__name__}
    return out


def status(b=None):
    p = paths(b)
    st = load_state(b)
    recs = [r for r in _read_jsonl(p['wal']) if isinstance(r, dict)]
    tries0 = sum(1 for r in recs if int(r.get('tries') or 0) == 0)
    return {
        'base': p['base'],
        'wal_path': p['wal'],
        'wal_exists': os.path.isfile(p['wal']),
        'wal_count': len(recs),
        'max_size': int(st.get('max_size') or DEFAULT_MAX_SIZE),
        'tries0': tries0,
        'replay_cursor': int(st.get('replay_cursor') or 0),
        'next_wal_seq': int(st.get('next_wal_seq') or 0),
        'dead_letter_total': int(st.get('dead_letter_total') or 0),
        'overflow_total': int(st.get('overflow_total') or 0),
        'replay_total': int(st.get('replay_total') or 0),
        'error_counts': dict(st.get('error_counts') or {}),
        'orphan_sweep_round': int(st.get('last_orphan_sweep_round') or 0),
        'state_schema_version': st.get('schema_version'),
    }


def selftest():
    '''S4b 冒烟：临时 base 上跑通落盘 / 上限 / 重放 / 死信 / 分母 / 孤儿 / 幂等并入。'''
    import shutil
    import tempfile
    base = tempfile.mkdtemp(prefix='wal_selftest_')
    for sub in (('var', 'state'), ('var', 'logs'), ('var', 'local'), ('engine', 'evo', 'rules')):
        os.makedirs(os.path.join(base, *sub), exist_ok=True)
    _write_json(os.path.join(base, 'var', 'state', 'self_mirror.json'), {'round': 900001})
    _write_json(os.path.join(base, 'engine', 'evo', 'rules', 'interception_rules.json'),
                [{'id': 'rule_keep'}])
    res = {}
    for i in range(205):
        append('detect_drop', {'id': 'c%d' % i, 'tpath': ''}, 900001, b=base)
    st = load_state(base)
    res['cap_ok'] = len(_read_jsonl(paths(base)['wal'])) == 200
    res['overflow_total'] = int(st.get('overflow_total') or 0)
    res['wal_overflow_code'] = int((st.get('error_counts') or {}).get('WAL_OVERFLOW', 0))
    for _ in range(3):
        replay(900001, batch=10, b=base)
    res['dead_letter_total'] = int(load_state(base).get('dead_letter_total') or 0)
    res['replay_cursor'] = int(load_state(base).get('replay_cursor') or 0)
    _write_json(paths(base)['health'],
                {'total_ok': 3, 'total_defer': 2, 'total_unknown': None, 'total_unresolvable': 1})
    res['health'] = reconcile_detect_health(900001, base)
    _write_json(paths(base)['trail'], [{'rule_id': 'rule_keep'}, {'rule_id': 'gone'}, {'rule_id': ''}])
    res['orphans'] = sweep_evidence_orphans(900001, force=True, b=base)
    res['trail_left'] = len(_read_json(paths(base)['trail']) or [])
    _append_jsonl(paths(base)['dropped'],
                  {'id': 'x1', 'ts': 't1', 'reason': 'output_no_exit', 'tries': 0, 'tpath': ''})
    res['ingested_first'] = ingest_dropped(900001, base)
    res['ingested_second'] = ingest_dropped(900001, base)
    res['migrate_onempty'] = migrate_dropped(900001, base)
    res['round_maintenance_ok'] = isinstance(round_maintenance(900001, b=base), dict)
    res['self_error_read_fail_code'] = (emit_error('SHALOU-READ-FAIL', 'selftest', 900001, b=base) or {}).get('error_code')
    res['rail_ok'] = bool(
        res['cap_ok'] and res['overflow_total'] == 5 and res['wal_overflow_code'] >= 1
        and res['dead_letter_total'] == 10 and res['health']['total_processed'] == 6
        and res['orphans']['orphans_moved'] == 2 and res['trail_left'] == 1
        and res['ingested_first'] == 1 and res['ingested_second'] == 0
        and res['self_error_read_fail_code'] == 'SHALOU-READ-FAIL')
    res['base'] = base
    shutil.rmtree(base, ignore_errors=True)
    return res


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])
    cmd = argv[0] if argv else 'status'
    b = None
    rid = None
    if '--base' in argv:
        i = argv.index('--base')
        b = argv[i + 1] if len(argv) > i + 1 else None
        del argv[i:i + 2]
    if '--round' in argv:
        i = argv.index('--round')
        rid = argv[i + 1] if len(argv) > i + 1 else None
        del argv[i:i + 2]
    if cmd == 'status':
        out = status(b)
    elif cmd == 'migrate':
        out = migrate_dropped(rid, b)
    elif cmd == 'ingest':
        out = {'ingested': ingest_dropped(rid, b)}
    elif cmd == 'replay':
        n = int(argv[1]) if len(argv) > 1 and str(argv[1]).isdigit() else REPLAY_BATCH
        out = replay(rid, batch=n, b=b)
    elif cmd == 'health':
        out = reconcile_detect_health(rid, b)
    elif cmd == 'orphans':
        out = sweep_evidence_orphans(rid, force=('--force' in argv), b=b)
    elif cmd == 'maintenance':
        out = round_maintenance(rid, b=b)
    elif cmd == 'selftest':
        out = selftest()
    elif cmd == 'codes':
        out = {'error_codes': ERROR_CODES}
    else:
        out = {'error': 'unknown cmd',
               'usage': 'status|migrate|ingest|replay [n]|health|orphans [--force]|maintenance|selftest|codes [--base DIR] [--round N]'}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 1 if 'error' in out else 0


if __name__ == '__main__':
    sys.exit(main())
