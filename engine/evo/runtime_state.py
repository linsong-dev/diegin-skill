# -*- coding: utf-8 -*-
"""P1 runtime state helpers.

The authority document is always ``engine_state`` in Shalou. Legacy JSON files
are mirrors or compatibility readers only.
"""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import math
import os
import tempfile

try:
    from .engine_state import get_engine_state, mutate_engine_state
except ImportError:
    from engine_state import get_engine_state, mutate_engine_state

try:
    from process_lock import FileProcessLock
except ImportError:
    from ..process_lock import FileProcessLock


_HERE = os.path.dirname(os.path.abspath(__file__))
_DGEN_ROOT = os.path.dirname(os.path.dirname(_HERE))

CHECKPOINT_ID = "complete_entry_check"
SILENT_RECOVERY_CHECKPOINTS = 24
SILENT_RECOVERY_DIAGNOSES = 3
AUDIT_WINDOW_ROUNDS = 20
AUDIT_TRIGGER_COUNT = 3
AUDIT_EXIT_QUIET_ROUNDS = 10


def _now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _safe_nonnegative_int(value, default=0):
    if isinstance(value, bool):
        return int(default)
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)
    return max(0, parsed)


def _config_value(key, default, integer=False):
    try:
        try:
            from .thresholds import get_config
        except ImportError:
            from thresholds import get_config
        value = get_config(key, default)
        return int(value) if integer else float(value)
    except (TypeError, ValueError):
        return int(default) if integer else float(default)


def _round_id(value):
    if isinstance(value, bool):
        raise ValueError("round id must not be boolean")
    parsed = int(value)
    if parsed <= 0:
        raise ValueError("round id must be positive")
    return str(parsed)


def _state_dir(path=None):
    if path is not None:
        return os.path.abspath(os.path.expanduser(os.fspath(path)))
    explicit = os.environ.get("DGEN_STATE_DIR")
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    dgen_home = os.environ.get("DGEN_HOME")
    if dgen_home:
        return os.path.join(
            os.path.abspath(os.path.expanduser(dgen_home)), "var", "state"
        )
    return os.path.join(_DGEN_ROOT, "var", "state")


def _db_path(path=None, state_dir=None):
    if path is not None:
        return os.path.abspath(os.path.expanduser(os.fspath(path)))
    if state_dir is not None:
        directory = _state_dir(state_dir)
        if (
            os.path.basename(directory) == "state"
            and os.path.basename(os.path.dirname(directory)) == "var"
        ):
            diegin_root = os.path.dirname(os.path.dirname(directory))
            return os.path.join(
                os.path.dirname(diegin_root), "shalou", "memory.db"
            )
        return os.path.join(directory, "memory.db")
    codex_home = os.environ.get("CODEX_HOME")
    if codex_home:
        return os.path.join(
            os.path.abspath(os.path.expanduser(codex_home)),
            "shalou",
            "memory.db",
        )
    return os.path.join(_state_dir(), "memory.db")


def _read_json(path, default=None):
    try:
        with io.open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else default
    except Exception:
        return default


def _round_from_mirror(state_dir):
    data = _read_json(os.path.join(state_dir, "self_mirror.json"), {}) or {}
    return _round_id(data.get("round"))


def _atomic_json_write(path, data):
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=".runtime_state.", suffix=".tmp", dir=directory
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _signal_round(value):
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed > 0 else None


def _signal_active(signal, current_round):
    if not isinstance(signal, dict):
        return False
    if bool(signal.get("consumed")):
        return False
    issued = _signal_round(signal.get("issued_round"))
    if issued is None:
        return False
    ttl = _safe_nonnegative_int(signal.get("ttl_rounds"), 5)
    if ttl <= 0:
        return False
    return 0 <= current_round - issued < ttl


def publish_force_activate_signals(
    candidates,
    *,
    round_id,
    db_path=None,
    state_dir=None,
    audit_fn=None,
):
    """Publish guard-rule force activations as the W11 P4+ signal queue."""
    current_round = int(_round_id(round_id))
    updates = {}
    for item in candidates or []:
        if not isinstance(item, dict):
            continue
        target = str(item.get("rule_id") or "").strip()
        if not target:
            continue
        updates[target] = {
            "signal_id": "fa_" + target,
            "type": "force_activate",
            "target_rule": target,
            "issued_round": current_round,
            "ttl_rounds": 5,
            "consumed": False,
            "observed": {
                "hit_5rounds": _safe_nonnegative_int(
                    item.get("hit_5rounds"), 0
                ),
                "won": bool(item.get("won")),
                "won_basis": item.get("won_basis") or {},
            },
        }

    def mutate(document):
        signals = document.get("signals")
        signals = signals if isinstance(signals, dict) else {}
        existing = signals.get("governor_queue")
        existing = existing if isinstance(existing, list) else []
        kept = []
        for signal in existing:
            if not isinstance(signal, dict):
                continue
            if str(signal.get("type") or "") != "force_activate":
                kept.append(signal)
                continue
            target = str(signal.get("target_rule") or "").strip()
            if target in updates or not _signal_active(signal, current_round):
                continue
            kept.append(signal)
        kept.extend(updates.values())
        signals["governor_queue"] = kept[-20:]
        document["signals"] = signals
        return {"published": len(updates)}

    result = mutate_engine_state(
        mutate,
        db_path=_db_path(db_path, state_dir),
        codex_home=None,
    )
    audit_acks = []
    if result.get("ok") is True:
        for signal in updates.values():
            audit_acks.append(
                _emit(
                    audit_fn,
                    "signal_generated",
                    {
                        "round_id": current_round,
                        "client_request_id": "signal_generated:%d:%s"
                        % (current_round, signal["signal_id"]),
                        "signal_id": signal["signal_id"],
                        "signal_type": signal["type"],
                        "target_rule": signal["target_rule"],
                        "ttl_rounds": signal["ttl_rounds"],
                        "observed": signal["observed"],
                    },
                )
            )
    return {
        "ok": bool(result.get("changed"))
        or result.get("stage") in ("success", None),
        "published": len(updates),
        "issued_round": current_round,
        "result": result,
        "audit": audit_acks,
    }


def active_force_activate_signals(
    *,
    round_id,
    db_path=None,
    state_dir=None,
):
    current_round = int(_round_id(round_id))
    result = get_engine_state(
        "/signals/governor_queue",
        db_path=_db_path(db_path, state_dir),
    )
    values = result.get("value") if isinstance(result, dict) else []
    values = values if isinstance(values, list) else []
    return [
        signal
        for signal in values
        if isinstance(signal, dict)
        and str(signal.get("type") or "") == "force_activate"
        and _signal_active(signal, current_round)
    ]


def consume_force_activate_signals(
    signal_ids,
    *,
    round_id,
    db_path=None,
    state_dir=None,
    audit_fn=None,
):
    """Mark the selected P4+ signals consumed and emit one W13 receipt each."""
    current_round = int(_round_id(round_id))
    requested = {
        str(value).strip()
        for value in (signal_ids or [])
        if str(value or "").strip()
    }
    def mutate(document):
        signals = document.get("signals")
        signals = signals if isinstance(signals, dict) else {}
        queue = signals.get("governor_queue")
        queue = queue if isinstance(queue, list) else []
        changed = False
        selected = []
        for signal in queue:
            if not isinstance(signal, dict):
                continue
            signal_id = str(signal.get("signal_id") or "")
            if signal_id not in requested or bool(signal.get("consumed")):
                continue
            if not _signal_active(signal, current_round):
                continue
            signal["consumed"] = True
            signal["consumed_round"] = current_round
            selected.append(dict(signal))
            changed = True
        signals["governor_queue"] = queue[-20:]
        document["signals"] = signals
        return {"changed": changed, "consumed": selected}

    result = mutate_engine_state(
        mutate,
        db_path=_db_path(db_path, state_dir),
        codex_home=None,
    )
    raw_consumed = result.get("context", {}).get("consumed", [])
    consumed = raw_consumed if isinstance(raw_consumed, list) else []
    audit_acks = []
    for signal in consumed:
        audit_acks.append(
            _emit(
                audit_fn,
                "signal_consumed",
                {
                    "round_id": current_round,
                    "client_request_id": "signal_consumed:%d:%s"
                    % (current_round, signal.get("signal_id") or ""),
                    "signal_id": signal.get("signal_id") or "",
                    "signal_type": signal.get("type") or "",
                    "target_rule": signal.get("target_rule") or "",
                    "consumed_round": current_round,
                },
            )
        )
    return {
        "ok": bool(result.get("ok")),
        "consumed": [signal.get("signal_id") or "" for signal in consumed],
        "consumed_count": len(consumed),
        "audit": audit_acks,
        "result": result,
    }


def _flip_state_path(flip_state_path=None, db_path=None, state_dir=None):
    if flip_state_path:
        return os.path.abspath(os.path.expanduser(os.fspath(flip_state_path)))
    return os.path.join(
        os.path.dirname(_db_path(db_path, state_dir)),
        "flip_state.json",
    )


def _pose_lock_path(flip_state_path=None, db_path=None, state_dir=None):
    return os.path.join(
        os.path.dirname(_flip_state_path(
            flip_state_path, db_path, state_dir
        )),
        ".flip_state.lock",
    )


def _acquire_pose_lock(
    flip_state_path=None, db_path=None, state_dir=None
):
    lock = FileProcessLock(_pose_lock_path(
        flip_state_path, db_path, state_dir
    ))
    if not lock.acquire(attempts=500, retry_delay=0.01):
        return None
    return lock


def _pose_conflict_path(db_path=None, state_dir=None):
    database = _db_path(db_path, state_dir)
    if os.path.basename(os.path.dirname(database)) == "shalou":
        codex_home = os.path.dirname(os.path.dirname(database))
        return os.path.join(
            codex_home, "diegin", "var", "state", "pose_conflicts.jsonl"
        )
    return os.path.join(_state_dir(state_dir), "pose_conflicts.jsonl")


def _pose_authority(db_path=None, state_dir=None):
    result = get_engine_state(
        "/pose",
        db_path=_db_path(db_path, state_dir),
    )
    value = result.get("value") if isinstance(result, dict) else None
    return dict(value) if isinstance(value, dict) else {}


def _pose_round(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed > 0 else None


def migrate_pose_authority_from_verified_legacy(
    *,
    flip_state_path=None,
    db_path=None,
    state_dir=None,
):
    """One-time backfill only when authority is unknown and legacy is corroborated."""
    lock = _acquire_pose_lock(
        flip_state_path, db_path, state_dir
    )
    if lock is None:
        return {
            "ok": False,
            "migrated": False,
            "reason": "pose_lock_busy",
        }
    try:
        return _migrate_pose_authority_from_verified_legacy_locked(
            flip_state_path=flip_state_path,
            db_path=db_path,
            state_dir=state_dir,
        )
    finally:
        lock.release()


def _migrate_pose_authority_from_verified_legacy_locked(
    *,
    flip_state_path=None,
    db_path=None,
    state_dir=None,
):
    authority = _pose_authority(db_path=db_path, state_dir=state_dir)
    if _pose_round(authority.get("last_flip_round")) is not None:
        return {"ok": True, "migrated": False, "reason": "authority_already_known"}
    legacy = _read_json(
        _flip_state_path(flip_state_path, db_path, state_dir),
        None,
    )
    if not isinstance(legacy, dict):
        return {"ok": False, "migrated": False, "reason": "legacy_unreadable"}
    last_flip = _pose_round(legacy.get("last_flip_round"))
    cooldown_until = _safe_nonnegative_int(
        legacy.get("cooldown_until_round"), 0
    )
    if last_flip is None or cooldown_until < last_flip:
        return {"ok": False, "migrated": False, "reason": "legacy_metadata_invalid"}

    flip_history = legacy.get("flip")
    flip_history = flip_history if isinstance(flip_history, dict) else {}
    evidence_rounds = []
    for candidate in (
        flip_history.get("last"),
        *(flip_history.get("events") or []),
    ):
        if isinstance(candidate, dict):
            at_round = _pose_round(candidate.get("at_round"))
            if at_round is not None:
                evidence_rounds.append(at_round)
    if last_flip not in evidence_rounds:
        return {
            "ok": False,
            "migrated": False,
            "reason": "legacy_round_not_corroborated",
        }

    migrated_pose = dict(authority)
    try:
        migrated_angle = float(legacy.get("angle", 0.0) or 0.0)
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "migrated": False, "reason": "legacy_angle_invalid"}
    migrated_pose.update({
        "angle": migrated_angle,
        "observed": {
            "mode": str(legacy.get("mode") or ""),
            "direction": legacy.get("direction") or {},
            "schema": 1,
        },
        "last_flip_round": last_flip,
        "flip_cooldown": cooldown_until,
        "migration": {
            "source": "flip_state.json",
            "evidence": "flip.last/events at_round",
            "from_round": last_flip,
            "migrated_at": _now_iso(),
        },
    })

    def mutate(document):
        existing = document.get("pose")
        existing = existing if isinstance(existing, dict) else {}
        if _pose_round(existing.get("last_flip_round")) is not None:
            return {
                "migrated": False,
                "reason": "authority_became_known",
            }
        document["pose"] = migrated_pose
        return {"migrated": True}

    result = mutate_engine_state(
        mutate,
        db_path=_db_path(db_path, state_dir),
        codex_home=None,
    )
    context = result.get("context") if isinstance(result.get("context"), dict) else {}
    return {
        "ok": bool(result.get("ok")),
        "migrated": bool(result.get("ok") and context.get("migrated")),
        "reason": str(context.get("reason") or ""),
        "last_flip_round": last_flip,
        "flip_cooldown": cooldown_until,
        "result": result,
    }


def record_pose_authority_from_flip_state(
    *,
    flip_state_path=None,
    db_path=None,
    state_dir=None,
):
    """Promote a completed flip monotonically into authoritative engine_state."""
    lock = _acquire_pose_lock(
        flip_state_path, db_path, state_dir
    )
    if lock is None:
        return {"ok": False, "error": "pose_lock_busy"}
    try:
        legacy = _read_json(
            _flip_state_path(flip_state_path, db_path, state_dir),
            None,
        )
        return _record_pose_authority_from_legacy(
            legacy, db_path=db_path, state_dir=state_dir
        )
    finally:
        lock.release()


def _record_pose_authority_from_legacy(
    legacy, *, db_path=None, state_dir=None
):
    if not isinstance(legacy, dict):
        return {"ok": False, "error": "flip_state_unreadable"}
    last_flip = _pose_round(legacy.get("last_flip_round"))
    if last_flip is None:
        return {"ok": False, "error": "flip_round_missing"}
    cooldown_until = _safe_nonnegative_int(
        legacy.get("cooldown_until_round"), 0
    )
    if cooldown_until < last_flip:
        return {"ok": False, "error": "flip_cooldown_invalid"}
    try:
        angle = float(legacy.get("angle", 0.0) or 0.0)
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "error": "flip_angle_invalid"}
    observed = {
        "mode": str(legacy.get("mode") or ""),
        "direction": legacy.get("direction") or {},
        "schema": 1,
    }

    def mutate(document):
        existing = document.get("pose")
        existing = existing if isinstance(existing, dict) else {}
        existing_round = _pose_round(existing.get("last_flip_round"))
        existing_cooldown = _safe_nonnegative_int(
            existing.get("flip_cooldown"), 0
        )
        if existing_round is not None:
            current_key = (existing_round, existing_cooldown)
            candidate_key = (last_flip, cooldown_until)
            if candidate_key <= current_key:
                return {
                    "recorded": False,
                    "ignored": "not_newer",
                    "authority_last_flip_round": existing_round,
                    "authority_flip_cooldown": existing_cooldown,
                }
        updated = dict(existing)
        updated.update({
            "angle": angle,
            "frozen": bool(existing.get("frozen", False)),
            "last_flip_round": last_flip,
            "flip_cooldown": cooldown_until,
            "observed": observed,
        })
        document["pose"] = updated
        return {
            "recorded": True,
            "authority_last_flip_round": last_flip,
            "authority_flip_cooldown": cooldown_until,
        }

    result = mutate_engine_state(
        mutate,
        db_path=_db_path(db_path, state_dir),
        codex_home=None,
    )
    context = result.get("context") if isinstance(result.get("context"), dict) else {}
    return {
        "ok": bool(result.get("ok")),
        "recorded": bool(context.get("recorded")),
        "ignored": str(context.get("ignored") or ""),
        "last_flip_round": int(
            context.get("authority_last_flip_round") or last_flip
        ),
        "flip_cooldown": int(
            context.get("authority_flip_cooldown") or cooldown_until
        ),
        "result": result,
    }


def _legacy_round_corroborated(legacy, target_round):
    if not isinstance(legacy, dict) or target_round is None:
        return False
    history = legacy.get("flip")
    if not isinstance(history, dict):
        return False
    candidates = [history.get("last")]
    events = history.get("events")
    if isinstance(events, list):
        candidates.extend(events)
    return any(
        isinstance(item, dict)
        and _pose_round(item.get("at_round")) == target_round
        for item in candidates
    )


def reconcile_pose_authority(
    *,
    flip_state_path=None,
    db_path=None,
    state_dir=None,
    audit_fn=None,
):
    """Reconcile monotonically: never roll a newer mirror back to old authority."""
    lock = _acquire_pose_lock(
        flip_state_path, db_path, state_dir
    )
    if lock is None:
        return {"ok": False, "conflict": False, "reason": "pose_lock_busy"}
    try:
        authority = _pose_authority(db_path=db_path, state_dir=state_dir)
        authority_round = _pose_round(authority.get("last_flip_round"))
        if authority_round is None:
            return {
                "ok": False,
                "conflict": False,
                "reason": "authority_evidence_missing",
            }
        authority_cooldown = _safe_nonnegative_int(
            authority.get("flip_cooldown"), 0
        )
        path = _flip_state_path(flip_state_path, db_path, state_dir)
        legacy = _read_json(path, None)
        if not isinstance(legacy, dict):
            return {"ok": False, "conflict": False, "reason": "mirror_unreadable"}

        before = {
            "last_flip_round": legacy.get("last_flip_round"),
            "cooldown_until_round": legacy.get("cooldown_until_round"),
        }
        mirror_round = _pose_round(legacy.get("last_flip_round"))
        mirror_cooldown = _safe_nonnegative_int(
            legacy.get("cooldown_until_round"), 0
        )
        conflict = (
            mirror_round != authority_round
            or mirror_cooldown != authority_cooldown
        )
        if not conflict:
            return {
                "ok": True,
                "conflict": False,
                "authority": {
                    "last_flip_round": authority_round,
                    "flip_cooldown": authority_cooldown,
                },
                "mirror_before": before,
                "mirror_after": before,
                "conflict_receipt": None,
            }

        mirror_key = (
            mirror_round if mirror_round is not None else -1,
            mirror_cooldown,
        )
        authority_key = (authority_round, authority_cooldown)
        mirror_is_newer = mirror_key > authority_key
        conflict_receipt = None
        resolution = "engine_state_authority_wins"
        mirror_after = {
            "last_flip_round": authority_round,
            "cooldown_until_round": authority_cooldown,
        }

        if mirror_is_newer:
            corroborated = (
                mirror_round is not None
                and mirror_cooldown >= mirror_round
                and (
                    mirror_round == authority_round
                    or _legacy_round_corroborated(legacy, mirror_round)
                )
            )
            if not corroborated:
                return {
                    "ok": False,
                    "conflict": True,
                    "reason": "newer_mirror_uncorroborated",
                    "authority": {
                        "last_flip_round": authority_round,
                        "flip_cooldown": authority_cooldown,
                    },
                    "mirror_before": before,
                    "mirror_after": before,
                }
            promoted = _record_pose_authority_from_legacy(
                legacy, db_path=db_path, state_dir=state_dir
            )
            if not promoted.get("ok") or not promoted.get("recorded"):
                return {
                    "ok": False,
                    "conflict": True,
                    "reason": "newer_mirror_promotion_failed",
                    "promotion": promoted,
                    "authority": {
                        "last_flip_round": authority_round,
                        "flip_cooldown": authority_cooldown,
                    },
                    "mirror_before": before,
                    "mirror_after": before,
                }
            resolution = "newer_corroborated_mirror_promoted"
            authority_before = {
                "last_flip_round": authority_round,
                "flip_cooldown": authority_cooldown,
            }
            authority_round = int(promoted["last_flip_round"])
            authority_cooldown = int(promoted["flip_cooldown"])
            mirror_after = before
            conflict_receipt = {
                "schema": "diegin.pose_conflict.v1",
                "ts": _now_iso(),
                "round_id": authority_round,
                "resolution": resolution,
                "authority_before": authority_before,
                "authority": {
                    "last_flip_round": authority_round,
                    "flip_cooldown": authority_cooldown,
                },
                "mirror_before": before,
            }
        else:
            legacy["last_flip_round"] = authority_round
            legacy["cooldown_until_round"] = authority_cooldown
            _atomic_json_write(path, legacy)
            conflict_receipt = {
                "schema": "diegin.pose_conflict.v1",
                "ts": _now_iso(),
                "round_id": _safe_nonnegative_int(
                    authority.get("round"), 0
                ),
                "resolution": resolution,
                "authority": {
                    "last_flip_round": authority_round,
                    "flip_cooldown": authority_cooldown,
                },
                "mirror_before": before,
            }

        try:
            conflict_log = _pose_conflict_path(db_path, state_dir)
            os.makedirs(os.path.dirname(conflict_log), exist_ok=True)
            with io.open(conflict_log, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(
                    json.dumps(
                        conflict_receipt,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                )
        except OSError as exc:
            conflict_receipt["log_error"] = type(exc).__name__
        if resolution == "newer_corroborated_mirror_promoted":
            request_id = "pose_promote:%d:%d:%d" % (
                authority_round, authority_cooldown,
                _safe_nonnegative_int(
                    conflict_receipt.get("authority_before", {}).get(
                        "flip_cooldown"
                    ),
                    0,
                ),
            )
            audit_reason = (
                "newer corroborated mirror promoted to pose authority; "
                "stale authority did not roll back cooldown"
            )
        else:
            request_id = "pose_conflict:%d:%d:%d" % (
                authority_round, authority_cooldown, mirror_cooldown
            )
            audit_reason = "engine_state pose authority repaired legacy mirror"
        conflict_receipt["audit"] = _emit(
            audit_fn,
            "restore_drift",
            {
                "round_id": authority_round,
                "client_request_id": request_id,
                "reason": audit_reason,
                "authority": conflict_receipt["authority"],
                "mirror_before": before,
            },
        )
        return {
            "ok": True,
            "conflict": True,
            "resolution": resolution,
            "authority": {
                "last_flip_round": authority_round,
                "flip_cooldown": authority_cooldown,
            },
            "mirror_before": before,
            "mirror_after": mirror_after,
            "conflict_receipt": conflict_receipt,
        }
    finally:
        lock.release()


def _sync_cold_start_mirror(state_dir, cold_start, end_round):
    path = os.path.join(state_dir, "self_mirror.json")
    if os.path.exists(path):
        mirror = _read_json(path, None)
        if not isinstance(mirror, dict):
            raise ValueError("self_mirror.json is unreadable; refusing to overwrite")
    else:
        mirror = {}
    old = mirror.get("cold_start")
    mirror["cold_start"] = bool(cold_start)
    mirror["cold_start_end_round"] = end_round
    _atomic_json_write(path, mirror)
    return {
        "ok": True,
        "old_value": old,
        "new_value": bool(cold_start),
        "conflict": isinstance(old, bool) and old != bool(cold_start),
    }


def _default_audit(event_type, extra):
    try:
        try:
            from . import audit_v131 as audit
        except ImportError:
            import audit_v131 as audit
        return audit.write_audit(
            event_type,
            source="governor",
            target="engine_state",
            round_id=(extra or {}).get("round_id"),
            severity="warn",
            client_request_id=str(
                (extra or {}).get("client_request_id") or ""
            ),
            extra=extra or {},
        )
    except Exception as exc:
        return {"ack": False, "error_code": type(exc).__name__}


def _emit(audit_fn, event_type, extra):
    fn = audit_fn or _default_audit
    try:
        return fn(event_type, extra) or {}
    except Exception as exc:
        return {"ack": False, "error_code": type(exc).__name__}


def cold_start_report_id(end_round):
    end_round = int(end_round)
    digest = hashlib.sha1(
        ("cold_start_ended|%d" % end_round).encode("utf-8")
    ).hexdigest()[:12]
    return "codex_%d_%s" % (end_round, digest)


def ensure_cold_start_closure(
    cold_start_end_round,
    *,
    observed_round=None,
    audit_fn=None,
    report_writer=None,
    report_reader=None,
):
    """Idempotently write the W08 report and W13 cold_start_ended event."""
    try:
        end_round = int(cold_start_end_round)
    except (TypeError, ValueError):
        return {"ok": False, "error": "cold_start_end_round_invalid"}
    observed = _safe_nonnegative_int(observed_round, end_round + 1)
    report_id = cold_start_report_id(end_round)
    try:
        if report_reader is None:
            from shalou.diegin_integration import (
                memory_get_unit_document as _reader,
            )
            report_reader = _reader
        existing = report_reader(report_id)
    except Exception:
        existing = None
    report_ack = {"ok": True, "uid": report_id, "existing": True}
    if existing is None:
        report = {
            "id": report_id,
            "type": "冷启动结束报告",
            "content": {
                "summary": (
                    "冷启动在第 %d 轮结束，系统进入常态观察；"
                    "结束事件、报告与 self_mirror 已收口。" % end_round
                ),
                "report_body": {
                    "cold_start_end_round": end_round,
                    "observed_round": observed,
                    "closure": "cold_start_ended",
                },
            },
            "storage_tier": "hot",
            "created_round": str(observed),
            "metadata": {
                "schema_version": "1.0",
                "cold_start_end_round": str(end_round),
                "writer": "W08",
            },
        }
        try:
            if report_writer is None:
                from shalou.diegin_integration import (
                    memory_write_codex_package as _writer,
                )
                report_writer = _writer
            report_ack = report_writer(report) or {
                "ok": False,
                "error": "W08_empty_ack",
            }
        except Exception as exc:
            report_ack = {
                "ok": False,
                "error": "W08_" + type(exc).__name__,
            }
    audit_ack = _emit(
        audit_fn,
        "cold_start_ended",
        {
            "round_id": observed,
            "client_request_id": "cold_start_ended:%d" % end_round,
            "reason": (
                "runtime.cold_start transitioned to false at end round %d"
                % end_round
            ),
            "old_value": "cold_start",
            "new_value": "warm_start",
            "cold_start_end_round": str(end_round),
        },
    )
    return {
        "ok": bool(report_ack.get("ok"))
        and bool(isinstance(audit_ack, dict) and audit_ack.get("ack")),
        "cold_start_end_round": end_round,
        "report_id": report_id,
        "report": report_ack,
        "audit": audit_ack,
        "mirror_synced": True,
    }


def persist_side_pressure(
    reading,
    *,
    round_id=None,
    db_path=None,
    state_dir=None,
):
    """W09: atomically publish the current ch10 reading to engine_state.

    A suspended reading preserves the last valid numeric pressure and its
    component breakdown while setting the explicit P3 suspension flag.
    """
    if not isinstance(reading, dict):
        return {
            "ok": False,
            "stage": "input",
            "error": "side pressure reading must be an object",
        }
    state_dir = _state_dir(state_dir)
    try:
        rid = _round_id(
            round_id if round_id is not None else _round_from_mirror(state_dir)
        )
    except (TypeError, ValueError) as exc:
        return {"ok": False, "stage": "round", "error": str(exc)}
    now = _now_iso()

    def mutate(document):
        resource = document.get("resource")
        if not isinstance(resource, dict):
            resource = {}
            document["resource"] = resource
        resource["source"] = "W09:holder.ch10_entry"
        resource["source_round"] = rid
        resource["updated_at"] = now
        if reading.get("suspended") is True:
            resource["p3_suspended"] = True
            resource["status"] = "suspended"
            resource["suspended_note"] = str(reading.get("note") or "")[:300]
            return {
                "round_id": int(rid),
                "suspended": True,
                "preserved_side_pressure": resource.get("side_pressure"),
            }

        try:
            pressure = float(reading["side_pressure"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("side_pressure must be numeric") from exc
        if not math.isfinite(pressure) or not 0.0 <= pressure <= 1.0:
            raise ValueError("side_pressure must be finite and within [0, 1]")
        raw_value = reading.get("raw", pressure)
        try:
            raw = float(raw_value)
        except (TypeError, ValueError) as exc:
            raise ValueError("raw side pressure must be numeric") from exc
        if not math.isfinite(raw) or raw < 0.0:
            raise ValueError("raw side pressure must be finite and >= 0")
        components = reading.get("components")
        if not isinstance(components, dict):
            raise ValueError("components must be an object")
        normalized = {}
        for key in ("latency", "snapshot", "token", "backlog"):
            try:
                value = float(components[key])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(
                    "component %s must be numeric" % key
                ) from exc
            if not math.isfinite(value) or not 0.0 <= value <= 1.0:
                raise ValueError(
                    "component %s must be finite and within [0, 1]" % key
                )
            normalized[key] = value

        resource.update(
            {
                "side_pressure": pressure,
                "raw": raw,
                "pressure_components": normalized,
                "malignant_idle": bool(reading.get("malignant_idle")),
                "idle_rounds": _safe_nonnegative_int(
                    reading.get("idle_rounds"), 0
                ),
                "deep_side": bool(reading.get("deep_side")),
                "p3_suspended": False,
                "status": "measured",
                "note": str(reading.get("note") or "")[:300],
            }
        )
        return {
            "round_id": int(rid),
            "suspended": False,
            "side_pressure": pressure,
        }

    resolved_db = db_path or os.environ.get("SHALOU_DB")
    result = mutate_engine_state(
        mutate, db_path=_db_path(resolved_db, state_dir), codex_home=None
    )
    out = dict(result)
    out.update(result.get("context") or {})
    return out


def advance_entry_checkpoint(
    round_id=None,
    has_user_input=False,
    *,
    db_path=None,
    state_dir=None,
    cold_start_length=None,
    offline_autonomous_threshold=None,
    audit_fn=None,
    report_writer=None,
    report_reader=None,
):
    """Advance one complete entry checkpoint.

    A skipped round produces at most one increment. Repeated calls for the
    same round are idempotent.
    """
    state_dir = _state_dir(state_dir)
    try:
        rid = _round_id(
            round_id if round_id is not None else _round_from_mirror(state_dir)
        )
    except (TypeError, ValueError) as exc:
        return {"ok": False, "stage": "round", "error": str(exc)}

    cold_len = max(1, _safe_nonnegative_int(cold_start_length, 50))
    autonomous_after = max(
        1, _safe_nonnegative_int(offline_autonomous_threshold, 10)
    )
    now = _now_iso()

    def mutate(document):
        runtime = document.get("runtime")
        if not isinstance(runtime, dict):
            runtime = {}
            document["runtime"] = runtime

        old_round = runtime.get("current_round_id")
        old_count = _safe_nonnegative_int(runtime.get("checkpoint_count"), 0)
        last_round = str(runtime.get("checkpoint_last_round_id") or "")
        incremented = last_round != rid
        if incremented:
            runtime["checkpoint_count"] = old_count + 1
            runtime["checkpoint_last_round_id"] = rid
            runtime["last_checkpoint_id"] = CHECKPOINT_ID
            runtime["last_checkpoint_at"] = _now_iso()
        else:
            runtime["checkpoint_count"] = old_count
        runtime["current_round_id"] = rid
        old_cold = runtime.get("cold_start")
        old_cold_end = runtime.get("cold_start_end_round")
        cold = int(rid) <= cold_len
        runtime["cold_start"] = cold
        if cold:
            runtime["cold_start_end_round"] = None
        elif runtime.get("cold_start_end_round") is None or old_cold is True:
            runtime["cold_start_end_round"] = cold_len
        cold_transition = bool(
            not cold and (old_cold is True or old_cold_end is None)
        )
        old_offline = _safe_nonnegative_int(runtime.get("offline_rounds"), 0)
        offline = 0 if has_user_input else old_offline + 1
        runtime["offline_rounds"] = offline
        old_autonomous = runtime.get("autonomous_mode")
        autonomous = bool(offline >= autonomous_after)
        runtime["autonomous_mode"] = autonomous
        cleared_conservative = False
        if has_user_input:
            mode = document.get("mode")
            conservative = (
                mode.get("conservative_running")
                if isinstance(mode, dict)
                else None
            )
            if (
                isinstance(conservative, dict)
                and conservative.get("active") is True
            ):
                conservative["active"] = False
                conservative["clear_reason"] = "user_returned"
                conservative["cleared_at"] = now
                cleared_conservative = True
        return {
            "round_id": int(rid),
            "checkpoint_incremented": incremented,
            "old_round_id": old_round,
            "new_round_id": rid,
            "old_cold_start": old_cold,
            "old_cold_start_end_round": old_cold_end,
            "cold_start": cold,
            "cold_start_end_round": runtime.get("cold_start_end_round"),
            "cold_start_transition": cold_transition,
            "old_autonomous_mode": old_autonomous,
            "autonomous_mode": autonomous,
            "offline_rounds": offline,
            "cleared_conservative": cleared_conservative,
        }

    result = mutate_engine_state(
        mutate, db_path=_db_path(db_path, state_dir), codex_home=None
    )
    if not result.get("ok"):
        return result
    context = result.get("context") or {}
    runtime = result["document"].get("runtime") or {}
    mirror = _sync_cold_start_mirror(
        state_dir,
        runtime.get("cold_start"),
        runtime.get("cold_start_end_round"),
    )
    if context.get("old_round_id") not in (None, "") and str(
        context.get("old_round_id")
    ) != context.get("new_round_id"):
        _emit(
            audit_fn,
            "schema_migration",
            {
                "round_id": context.get("round_id"),
                "field": "runtime.current_round_id",
                "old_value": context.get("old_round_id"),
                "new_value": context.get("new_round_id"),
                "derived_from": "var/state/self_mirror.json::round",
            },
        )
    if mirror.get("conflict"):
        _emit(
            audit_fn,
            "config_dependency_conflict",
            {
                "round_id": context.get("round_id"),
                "field": "runtime.cold_start",
                "authoritative_value": runtime.get("cold_start"),
                "mirror_value": mirror.get("old_value"),
                "resolution": "self_mirror repaired from engine_state",
            },
        )
    if (
        isinstance(context.get("old_autonomous_mode"), bool)
        and context.get("old_autonomous_mode") != runtime.get("autonomous_mode")
    ):
        _emit(
            audit_fn,
            "config_changed",
            {
                "round_id": context.get("round_id"),
                "field": "runtime.autonomous_mode",
                "old_value": context.get("old_autonomous_mode"),
                "new_value": runtime.get("autonomous_mode"),
                "offline_rounds": runtime.get("offline_rounds"),
            },
        )
    cold_closure = None
    if runtime.get("cold_start") is False and runtime.get(
        "cold_start_end_round"
    ) is not None:
        cold_closure = ensure_cold_start_closure(
            runtime.get("cold_start_end_round"),
            observed_round=context.get("round_id"),
            audit_fn=audit_fn,
            report_writer=report_writer,
            report_reader=report_reader,
        )
    out = dict(result)
    out.update(context)
    out["mirror"] = mirror
    out["cold_start_closure"] = cold_closure
    return out


def apply_third_strike_lock(
    error_type,
    *,
    autonomous=None,
    db_path=None,
    state_dir=None,
    audit_fn=None,
):
    """Create one mutually exclusive P1 lock on the third strike."""
    state_dir = _state_dir(state_dir)
    try:
        rid = _round_from_mirror(state_dir)
    except (TypeError, ValueError):
        rid = None
    now = _now_iso()

    def mutate(document):
        runtime = document.setdefault("runtime", {})
        if not isinstance(runtime, dict):
            runtime = {}
            document["runtime"] = runtime
        is_autonomous = (
            bool(runtime.get("autonomous_mode"))
            if autonomous is None
            else bool(autonomous)
        )
        mode = document.setdefault("mode", {})
        if not isinstance(mode, dict):
            mode = {}
            document["mode"] = mode
        silent = mode.get("silent_lockout")
        if not isinstance(silent, dict):
            silent = {}
            mode["silent_lockout"] = silent
        conservative = mode.get("conservative_running")
        if not isinstance(conservative, dict):
            conservative = {}
            mode["conservative_running"] = conservative

        selected = conservative if is_autonomous else silent
        other = silent if is_autonomous else conservative
        selected.update(
            {
                "active": True,
                "error_type": str(error_type),
                "since_round": rid or runtime.get("current_round_id"),
                "checkpoints_elapsed": 0,
                "diagnosis_passed_count": 0,
                "locked_at": now,
            }
        )
        other["active"] = False

        zombie = document.get("zombie_recovery")
        if not isinstance(zombie, dict):
            zombie = {}
        zombie.update(
            {
                "error_type": str(error_type),
                "strike_count": 3,
                "circuit": "open",
                "locked_at": now,
                "checkpoints_elapsed": 0,
                "snapshot_only": True,
                "authority_path": (
                    "mode.conservative_running.checkpoints_elapsed"
                    if is_autonomous
                    else "mode.silent_lockout.checkpoints_elapsed"
                ),
                "lock_mode": (
                    "conservative_running"
                    if is_autonomous
                    else "silent_lockout"
                ),
            }
        )
        document["zombie_recovery"] = zombie
        return {
            "round_id": rid,
            "lock_mode": zombie["lock_mode"],
            "error_type": str(error_type),
        }

    return mutate_engine_state(
        mutate, db_path=_db_path(db_path, state_dir), codex_home=None
    )


def clear_runtime_lock(
    *,
    error_type="",
    actor="manual",
    db_path=None,
    state_dir=None,
    audit_fn=None,
):
    """Clear matching engine_state locks after explicit human confirmation."""
    error_type = str(error_type or "")

    def mutate(document):
        mode = document.get("mode")
        if not isinstance(mode, dict):
            return {"cleared": []}
        cleared = []
        for lock_name in ("silent_lockout", "conservative_running"):
            lock = mode.get(lock_name)
            if not isinstance(lock, dict) or lock.get("active") is not True:
                continue
            if error_type and str(lock.get("error_type") or "") not in (
                "",
                error_type,
            ):
                continue
            lock["active"] = False
            lock["clear_reason"] = str(actor or "manual")
            lock["cleared_at"] = _now_iso()
            cleared.append(lock_name)
        if cleared:
            zombie = document.get("zombie_recovery")
            if isinstance(zombie, dict) and (
                not error_type
                or str(zombie.get("error_type") or "") in ("", error_type)
            ):
                zombie["circuit"] = "closed"
                zombie["closed_at"] = _now_iso()
                zombie["closed_reason"] = "manual_confirmation"
        return {
            "cleared": cleared,
            "error_type": error_type,
            "actor": actor,
        }

    result = mutate_engine_state(
        mutate, db_path=_db_path(db_path, state_dir), codex_home=None
    )
    if not result.get("ok"):
        return result
    context = result.get("context") or {}
    if context.get("cleared"):
        round_value = 0
        try:
            round_value = _safe_nonnegative_int(
                _round_from_mirror(_state_dir(state_dir)), 0
            )
        except (TypeError, ValueError):
            pass
        _emit(
            audit_fn,
            "config_changed",
            {
                "round_id": round_value,
                "field": "mode.lock",
                "old_value": context.get("cleared"),
                "new_value": [],
                "actor": "manual",
                "error_type": error_type,
            },
        )
    out = dict(result)
    out.update(context)
    return out


def rid_round(document):
    runtime = document.get("runtime") if isinstance(document, dict) else {}
    return runtime.get("current_round_id") if isinstance(runtime, dict) else 0


def p1_diagnosis(
    error_type,
    *,
    db_path=None,
    state_dir=None,
    max_side_pressure=None,
    max_pending=None,
    no_p1_rounds=None,
):
    """Run the five-condition P1 recovery diagnosis fail-closed."""
    state_dir = _state_dir(state_dir)
    read = get_engine_state("/", db_path=_db_path(db_path, state_dir))
    if read.get("read_status") != "ok" or not isinstance(
        read.get("value"), dict
    ):
        return {
            "ok": False,
            "error_type": str(error_type),
            "checks": {"state_readable": False},
            "error": read.get("error") or "engine_state unavailable",
        }
    document = read["value"]
    if max_side_pressure is None:
        max_side_pressure = _config_value(
            "zombie.diagnosis_side_pressure_max", 0.75
        )
    if max_pending is None:
        max_pending = _config_value(
            "zombie.diagnosis_pending_max", 50, integer=True
        )
    if no_p1_rounds is None:
        no_p1_rounds = _config_value(
            "zombie.diagnosis_no_p1_rounds", 10, integer=True
        )
    checks = {}

    governance = document.get("governance")
    locks = (
        governance.get("oscillation_locks")
        if isinstance(governance, dict)
        else None
    )
    rules_path = os.path.join(
        _DGEN_ROOT, "engine", "evo", "rules", "interception_rules.json"
    )
    rules = None
    try:
        with io.open(rules_path, "r", encoding="utf-8-sig") as handle:
            rules = json.load(handle)
    except Exception:
        rules = None
    locked_rules = []
    if isinstance(rules, list):
        locked_rules = [
            item.get("id")
            for item in rules
            if isinstance(item, dict)
            and (
                item.get("lifecycle_status") == "oscillation_locked"
                or item.get("status") == "oscillation_locked"
            )
        ]
    checks["no_oscillation_lock"] = (
        isinstance(locks, list)
        and not locks
        and isinstance(rules, list)
        and not locked_rules
    )

    resource = document.get("resource")
    try:
        side_pressure = float(
            resource.get("side_pressure")
            if isinstance(resource, dict)
            else None
        )
    except (TypeError, ValueError):
        side_pressure = None
    checks["side_pressure_below_max"] = (
        side_pressure is not None
        and side_pressure < float(max_side_pressure)
    )

    pending = document.get("pending")
    queue = (
        pending.get("pending_queue") if isinstance(pending, dict) else None
    )
    checks["pending_below_max"] = (
        isinstance(queue, list) and len(queue) < int(max_pending)
    )

    mode = document.get("mode")
    checks["audit_not_readonly"] = (
        isinstance(mode, dict) and mode.get("audit_readonly") is False
    )

    events_path = os.path.join(state_dir, "..", "logs", "dgen_events.jsonl")
    recent_blocks = []
    try:
        with io.open(
            events_path, "r", encoding="utf-8-sig", errors="replace"
        ) as handle:
            for line in handle.readlines()[-1000:]:
                try:
                    event = json.loads(line)
                except Exception:
                    continue
                try:
                    event_round = int(event.get("round_id") or 0)
                except (TypeError, ValueError):
                    event_round = 0
                detail = (
                    event.get("detail")
                    if isinstance(event.get("detail"), dict)
                    else {}
                )
                is_p1 = (
                    str(detail.get("level") or "").upper() == "P1"
                    or str(event.get("error_code") or "").startswith("P1")
                )
                if (
                    is_p1
                    and event_round > 0
                    and event_round
                    > _safe_nonnegative_int(rid_round(document), 0)
                    - int(no_p1_rounds)
                ):
                    recent_blocks.append(event)
    except FileNotFoundError:
        recent_blocks = []
    except OSError:
        return {
            "ok": False,
            "error_type": str(error_type),
            "checks": checks,
            "error": "event ledger unreadable",
        }
    checks["no_recent_p1_block"] = not recent_blocks
    return {
        "ok": all(checks.values()),
        "error_type": str(error_type),
        "checks": checks,
        "recent_p1_blocks": len(recent_blocks),
    }


def advance_silent_lockout_recovery(
    round_id=None,
    diagnosis_ok=None,
    *,
    db_path=None,
    state_dir=None,
    checkpoints_required=None,
    diagnoses_required=None,
    audit_fn=None,
):
    """Advance recovery 24 from ``mode.silent_lockout``; snapshot is read-only."""
    state_dir = _state_dir(state_dir)
    try:
        rid = _round_id(
            round_id if round_id is not None else _round_from_mirror(state_dir)
        )
    except (TypeError, ValueError) as exc:
        return {"ok": False, "stage": "round", "error": str(exc)}
    if checkpoints_required is None:
        checkpoints_required = _config_value(
            "zombie.checkpoints", SILENT_RECOVERY_CHECKPOINTS, integer=True
        )
    if diagnoses_required is None:
        diagnoses_required = _config_value(
            "zombie.diagnosis_count", SILENT_RECOVERY_DIAGNOSES, integer=True
        )
    checkpoints_required = max(
        1, _safe_nonnegative_int(checkpoints_required, 24)
    )
    diagnoses_required = max(
        1, _safe_nonnegative_int(diagnoses_required, 3)
    )

    def mutate(document):
        mode = document.get("mode")
        lock = mode.get("silent_lockout") if isinstance(mode, dict) else None
        if not isinstance(lock, dict) or lock.get("active") is not True:
            return {"active": False, "recovered": False}
        last_round = str(lock.get("last_checkpoint_round_id") or "")
        if last_round == rid:
            return {
                "active": True,
                "recovered": False,
                "already_counted": True,
                "checkpoints_elapsed": _safe_nonnegative_int(
                    lock.get("checkpoints_elapsed"), 0
                ),
            }

        elapsed = (
            _safe_nonnegative_int(lock.get("checkpoints_elapsed"), 0) + 1
        )
        lock["checkpoints_elapsed"] = elapsed
        lock["last_checkpoint_round_id"] = rid
        passes = _safe_nonnegative_int(
            lock.get("diagnosis_passed_count"), 0
        )
        if diagnosis_ok is True:
            passes += 1
        elif diagnosis_ok is False:
            passes = 0
        lock["diagnosis_passed_count"] = passes

        recovered = (
            elapsed >= checkpoints_required and passes >= diagnoses_required
        )
        if recovered:
            lock["active"] = False
            lock["recovered_at"] = _now_iso()
            lock["recovery_mode"] = "ZOMBIE_RECOVERY"

        zombie = document.get("zombie_recovery")
        if not isinstance(zombie, dict):
            zombie = {}
        zombie["checkpoints_elapsed"] = elapsed
        zombie["snapshot_only"] = True
        if recovered:
            zombie["recovered_at"] = lock["recovered_at"]
            zombie["circuit"] = "closed"
            zombie["recovery_mode"] = "ZOMBIE_RECOVERY"
        document["zombie_recovery"] = zombie
        return {
            "round_id": rid,
            "active": not recovered,
            "recovered": recovered,
            "checkpoints_elapsed": elapsed,
            "diagnosis_passed_count": passes,
        }

    result = mutate_engine_state(
        mutate, db_path=_db_path(db_path, state_dir), codex_home=None
    )
    if not result.get("ok"):
        return result
    context = result.get("context") or {}
    if context.get("recovered"):
        _emit(
            audit_fn,
            "zombie_recovery",
            {
                "round_id": int(rid),
                "checkpoints_elapsed": context.get("checkpoints_elapsed"),
                "diagnosis_passed_count": context.get(
                    "diagnosis_passed_count"
                ),
                "source": "mode.silent_lockout.checkpoints_elapsed",
            },
        )
    out = dict(result)
    out.update(context)
    return out


def observe_audit_signals(
    round_id,
    *,
    deposition_warning=False,
    oscillation_locked_count=None,
    db_path=None,
    state_dir=None,
    window_rounds=None,
    trigger_count=None,
    exit_quiet_rounds=None,
    audit_fn=None,
):
    """Update audit_readonly from real warning/lock signals, never audit text."""
    try:
        rid = _round_id(round_id)
    except (TypeError, ValueError) as exc:
        return {"ok": False, "stage": "round", "error": str(exc)}
    if window_rounds is None:
        window_rounds = _config_value(
            "governor.audit_lock_window", AUDIT_WINDOW_ROUNDS, integer=True
        )
    if trigger_count is None:
        trigger_count = _config_value(
            "audit.lock_trigger_count", AUDIT_TRIGGER_COUNT, integer=True
        )
    if exit_quiet_rounds is None:
        exit_quiet_rounds = _config_value(
            "governor.audit_readonly_exit_rounds",
            AUDIT_EXIT_QUIET_ROUNDS,
            integer=True,
        )
    window_rounds = max(1, _safe_nonnegative_int(window_rounds, 20))
    trigger_count = max(1, _safe_nonnegative_int(trigger_count, 3))
    exit_quiet_rounds = max(
        1, _safe_nonnegative_int(exit_quiet_rounds, 10)
    )

    def mutate(document):
        mode = document.setdefault("mode", {})
        if not isinstance(mode, dict):
            mode = {}
            document["mode"] = mode
        state = mode.get("audit_readonly_state")
        if not isinstance(state, dict):
            state = {}
            mode["audit_readonly_state"] = state
        trigger_rounds = [
            value
            for value in (state.get("trigger_rounds") or [])
            if isinstance(value, int) and not isinstance(value, bool)
        ]
        trigger_rounds = [
            value
            for value in trigger_rounds
            if int(rid) - value < window_rounds
        ]

        oscillation_count = oscillation_locked_count
        if oscillation_count is None:
            governance = document.get("governance")
            locks = (
                governance.get("oscillation_locks")
                if isinstance(governance, dict)
                else []
            )
            oscillation_count = len(locks) if isinstance(locks, list) else 0
        signal = bool(deposition_warning) or int(oscillation_count or 0) > 0
        active_before = mode.get("audit_readonly") is True
        last_round = state.get("last_observed_round_id")
        quiet = _safe_nonnegative_int(state.get("quiet_rounds"), 0)
        transition = None

        if str(last_round or "") == rid:
            if signal and int(rid) not in trigger_rounds:
                trigger_rounds.append(int(rid))
                quiet = 0
        elif signal:
            trigger_rounds.append(int(rid))
            quiet = 0
        else:
            quiet = quiet + 1 if active_before else 0

        trigger_rounds = sorted(set(trigger_rounds))[-trigger_count:]
        active = active_before
        if not active and len(trigger_rounds) >= trigger_count:
            active = True
            transition = "entered"
            mode["audit_readonly_since_round"] = rid
        elif active and quiet >= exit_quiet_rounds:
            active = False
            transition = "exited"
            mode["audit_readonly_exit_round"] = rid
            trigger_rounds = []
            quiet = 0

        mode["audit_readonly"] = bool(active)
        state.update(
            {
                "window_rounds": window_rounds,
                "trigger_count": trigger_count,
                "exit_quiet_rounds": exit_quiet_rounds,
                "trigger_rounds": trigger_rounds,
                "quiet_rounds": quiet,
                "last_observed_round_id": rid,
                "last_signal_present": signal,
                "last_observation_at": _now_iso(),
            }
        )
        return {
            "round_id": int(rid),
            "audit_readonly": bool(active),
            "transition": transition,
            "trigger_rounds": trigger_rounds,
            "quiet_rounds": quiet,
            "signal": signal,
        }

    result = mutate_engine_state(
        mutate, db_path=_db_path(db_path, state_dir), codex_home=None
    )
    if not result.get("ok"):
        return result
    context = result.get("context") or {}
    if context.get("transition") in ("entered", "exited"):
        event_type = (
            "audit_readonly"
            if context.get("transition") == "entered"
            else "audit_readonly_exit"
        )
        _emit(
            audit_fn,
            event_type,
            {
                "round_id": context.get("round_id"),
                "source": "governance_warning_or_lock",
                "window_rounds": window_rounds,
                "trigger_count": trigger_count,
                "trigger_rounds": context.get("trigger_rounds"),
                "quiet_rounds": context.get("quiet_rounds"),
            },
        )
    out = dict(result)
    out.update(context)
    return out
