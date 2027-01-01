# -*- coding: utf-8 -*-
"""W03 → W10 verification → promotion/expiry chain for abstract memory."""
from __future__ import annotations

import copy
import hashlib
import json
import pathlib
import tomllib

from shalou.diegin_integration import (
    memory_get_unit_document,
    memory_list_documents,
    memory_write_abstract,
    memory_write_verification,
)


_CONFIG_PATH = (
    pathlib.Path(__file__).resolve().parents[1] / "config" / "config.toml"
)


def staging_ttl_rounds():
    """Return effective TTL from the single configuration reader."""
    import thresholds
    source = thresholds.config_source("abstract.staging_ttl_rounds")
    value = int(
        thresholds.get_config_int("abstract.staging_ttl_rounds", 30)
    )
    if value <= 0:
        raise ValueError("no positive abstract staging TTL configuration")
    return value, source


def _digest(prefix, round_id, *parts):
    raw = "|".join([str(round_id)] + [str(part or "") for part in parts])
    return "%s_%d_%s" % (
        prefix,
        int(round_id),
        hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12],
    )


def abstract_id(created_round, base_rule_id, condition, action):
    return _digest(
        "abstract",
        created_round,
        base_rule_id,
        condition,
        action,
    )


def existing_abstract_for_rule(
    *,
    base_rule_id,
    generalized_condition,
    generalized_action,
    created_round,
):
    ident = abstract_id(
        created_round,
        base_rule_id,
        generalized_condition,
        generalized_action,
    )
    return ident if memory_get_unit_document(ident) is not None else None


def verification_id(created_round, target, verdict, evidence):
    evidence_digest = hashlib.sha256(
        json.dumps(
            evidence or [],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:12]
    return _digest(
        "verification",
        created_round,
        target,
        verdict,
        evidence_digest,
    )


def stage_abstract(
    *,
    base_rule_id,
    generalized_condition,
    generalized_action,
    confidence,
    created_round,
    support_score=1.0,
    semantic_similarity=0.0,
    source_pattern_id="",
):
    """Create an idempotent W03 staging record."""
    round_no = int(created_round)
    if round_no <= 0:
        return {"ok": False, "error": "created_round_invalid"}
    ttl, ttl_key = staging_ttl_rounds()
    ident = abstract_id(
        round_no,
        base_rule_id,
        generalized_condition,
        generalized_action,
    )
    existing = memory_get_unit_document(ident)
    if existing is not None:
        return {
            "ok": True,
            "id": ident,
            "status": existing["status"],
            "existing": True,
            "ttl_rounds": ttl,
            "ttl_source": ttl_key,
        }
    document = {
        "id": ident,
        "source": "举一反三",
        "base_rule_id": str(base_rule_id),
        "derivation_chain_length": 1,
        "support_score": float(support_score),
        "semantic_similarity": float(semantic_similarity),
        "pseudo_generalization": False,
        "generalized_condition": str(generalized_condition),
        "generalized_action": str(generalized_action),
        "confidence": float(confidence),
        "status": "staging",
        "created_round": str(round_no),
        "validated_round": None,
        "expire_round": str(round_no + ttl),
        "ttl_rounds": ttl,
        "metadata": {
            "schema_version": "1.0",
            "writer": "W03",
            "ttl_source": ttl_key,
            "source_pattern_id": str(source_pattern_id or ""),
        },
    }
    ack = memory_write_abstract(document)
    if not ack.get("ok"):
        return ack
    return {
        "ok": True,
        "id": ident,
        "status": "staging",
        "expire_round": document["expire_round"],
        "ttl_rounds": ttl,
        "ttl_source": ttl_key,
        "ack": ack,
    }


def verify_abstract(
    *,
    abstract_uid,
    verdict,
    created_round,
    evidence,
    support_score=None,
    evaluator="去伪存真",
    audit_writer=None,
):
    """Write W10, then promote or abandon the W03 staging record."""
    verdict = str(verdict)
    if verdict not in ("true", "false", "pending"):
        return {"ok": False, "error": "verification_verdict_invalid"}
    current = memory_get_unit_document(str(abstract_uid))
    if current is None or current.get("space") != "abstract":
        return {"ok": False, "error": "abstract_not_found"}
    document = copy.deepcopy(current["document"])
    status = document.get("status")
    if status == "active" and verdict == "true":
        return {
            "ok": True,
            "id": abstract_uid,
            "status": "active",
            "already_promoted": True,
        }
    if status == "abandoned" and verdict == "false":
        return {
            "ok": True,
            "id": abstract_uid,
            "status": "abandoned",
            "already_abandoned": True,
        }
    if status != "staging":
        return {
            "ok": False,
            "error": "abstract_not_staging",
            "status": status,
        }
    evidence_rows = [
        dict(item) for item in (evidence or []) if isinstance(item, dict)
    ]
    verification_doc = {
        "id": verification_id(
            int(created_round),
            abstract_uid,
            verdict,
            evidence_rows,
        ),
        "source": "去伪存真",
        "target": str(abstract_uid),
        "verdict": verdict,
        "evidence": evidence_rows,
        "derivation_chain_length": int(
            document.get("derivation_chain_length") or 1
        ),
        "support_score": (
            float(support_score) if support_score is not None else None
        ),
        "created_round": str(int(created_round)),
        "expire_round": None,
        "reset_count": 0,
        "status": "pending" if verdict == "pending" else "resolved",
        "metadata": {
            "schema_version": "1.0",
            "writer": "W10",
            "evaluator": str(evaluator),
        },
    }
    verification_ack = memory_write_verification(verification_doc)
    if not verification_ack.get("ok"):
        return verification_ack
    if verdict == "pending":
        return {
            "ok": True,
            "id": abstract_uid,
            "status": "staging",
            "verification_id": verification_doc["id"],
            "pending": True,
        }

    document["status"] = "active" if verdict == "true" else "abandoned"
    document["validated_round"] = str(int(created_round))
    metadata = dict(document.get("metadata") or {})
    metadata["verification_id"] = verification_doc["id"]
    if verdict == "true":
        document["expire_round"] = None
        metadata["abandon_reason"] = None
    else:
        metadata["abandon_reason"] = "verification_false"
    document["metadata"] = metadata
    abstract_ack = memory_write_abstract(document)
    if not abstract_ack.get("ok"):
        return abstract_ack

    audit_ack = None
    if verdict == "true":
        if audit_writer is None:
            try:
                from audit_v131 import write_audit
                audit_writer = write_audit
            except Exception:
                audit_writer = None
        if audit_writer is not None:
            audit_ack = audit_writer(
                "abstract_promoted",
                "举一反三",
                "abstract",
                round_id=int(created_round),
                client_request_id="abstract_promoted:" + str(abstract_uid),
                extra={
                    "reason": "W10 verification verdict=true",
                    "old_value": "staging",
                    "new_value": "active",
                    "evidence": evidence_rows,
                },
            )
    return {
        "ok": True,
        "id": abstract_uid,
        "status": document["status"],
        "verification_id": verification_doc["id"],
        "audit": audit_ack,
    }


def expire_stale_abstract(round_now, dry_run=True):
    """Apply TTL only in staging and only when expire_round <= round_now."""
    now = int(round_now)
    expired = []
    for item in memory_list_documents("abstract"):
        document = copy.deepcopy(item.get("document") or {})
        if document.get("status") != "staging":
            continue
        try:
            expire = int(document.get("expire_round"))
        except (TypeError, ValueError):
            continue
        if now < expire:
            continue
        expired.append(item["uid"])
        if dry_run:
            continue
        document["status"] = "abandoned"
        metadata = dict(document.get("metadata") or {})
        metadata["abandon_reason"] = "staging_ttl_expired"
        metadata["expired_at_round"] = str(now)
        document["metadata"] = metadata
        memory_write_abstract(document)
    return {
        "dry_run": bool(dry_run),
        "round": now,
        "expired": expired,
        "count": len(expired),
    }
