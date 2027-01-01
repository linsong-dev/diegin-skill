# -*- coding: utf-8 -*-
"""W03 staging -> W10 verification -> promotion and TTL boundary."""
from __future__ import annotations

import json
import importlib
import pathlib
import sys

import pytest


@pytest.fixture
def chain_env(tmp_path, monkeypatch):
    shalou_engine = pathlib.Path(
        pathlib.Path(__file__).resolve().parents[2].parent / "shalou" / "engine"
    )
    monkeypatch.delitem(sys.modules, "shalou.core", raising=False)
    monkeypatch.delitem(sys.modules, "shalou", raising=False)
    monkeypatch.syspath_prepend(str(shalou_engine))
    from shalou import diegin_integration as integration
    from shalou.core import Shalou
    abstract_chain = importlib.import_module("evo.abstract_chain")

    core = Shalou(storage_path=str(tmp_path / "shalou"), spaces=[])
    adapter = type(
        "Adapter",
        (),
        {"_ensure_core": lambda self: core},
    )()
    monkeypatch.setattr(integration, "_get_adapter", lambda: adapter)
    for name in (
        "memory_get_unit_document",
        "memory_list_documents",
        "memory_write_abstract",
        "memory_write_verification",
    ):
        monkeypatch.setattr(
            abstract_chain,
            name,
            getattr(integration, name),
        )
    yield core, integration, abstract_chain
    core.close()


def test_w03_to_w10_to_promotion_is_reproducible(chain_env):
    core, integration, abstract_chain = chain_env
    staged = abstract_chain.stage_abstract(
        base_rule_id="rule_candidate_1",
        generalized_condition="domain == 'coding'",
        generalized_action="pre_check_encoding",
        confidence=4.2,
        created_round=100,
        support_score=0.9,
        semantic_similarity=0.2,
        source_pattern_id="pattern_source_1",
    )
    assert staged["ok"] is True
    assert staged["ttl_rounds"] == 30
    assert staged["ttl_source"] == "defaults"
    assert staged["expire_round"] == "130"

    unit = core.get_unit(staged["id"])
    body = json.loads(unit.text)
    assert unit.space == "abstract"
    assert unit.source == "举一反三"
    assert unit.status == "staging"
    assert unit.metadata["schema"] == "shalou.abstract.v1"
    assert unit.metadata["writer"] == "W03"
    assert body["created_round"] == "100"
    assert body["validated_round"] is None

    invalid = dict(body)
    invalid["status"] = "dormant"
    assert integration.memory_write_abstract(invalid)["ok"] is False

    audits = []
    evidence = [{"case_id": "case-1", "success": True}]
    verified = abstract_chain.verify_abstract(
        abstract_uid=staged["id"],
        verdict="true",
        created_round=101,
        evidence=evidence,
        support_score=0.95,
        evaluator="test_reproducible_path",
        audit_writer=lambda *args, **kwargs: audits.append((args, kwargs)) or {
            "ack": True
        },
    )
    assert verified["ok"] is True
    assert verified["status"] == "active"
    active = json.loads(core.get_unit(staged["id"]).text)
    assert active["status"] == "active"
    assert active["validated_round"] == "101"
    assert active["expire_round"] is None
    verification = core.get_unit(verified["verification_id"])
    verification_body = json.loads(verification.text)
    assert verification.space == "verification"
    assert verification.source == "去伪存真"
    assert verification.metadata["schema"] == "shalou.verification.v1"
    assert verification_body["verdict"] == "true"
    assert verification_body["target"] == staged["id"]
    assert verification_body["evidence"] == evidence
    assert audits and audits[0][0][0] == "abstract_promoted"

    repeated = abstract_chain.verify_abstract(
        abstract_uid=staged["id"],
        verdict="true",
        created_round=101,
        evidence=evidence,
        audit_writer=lambda *args, **kwargs: {"ack": True},
    )
    assert repeated["already_promoted"] is True


def test_abstract_ttl_boundary_expires_staging_only(chain_env):
    core, _integration, abstract_chain = chain_env
    staged = abstract_chain.stage_abstract(
        base_rule_id="rule_candidate_ttl",
        generalized_condition="domain == 'writing'",
        generalized_action="verify_encoding",
        confidence=4.0,
        created_round=100,
    )
    assert staged["expire_round"] == "130"

    before = abstract_chain.expire_stale_abstract(129, dry_run=True)
    at_boundary = abstract_chain.expire_stale_abstract(130, dry_run=True)
    assert before["count"] == 0
    assert at_boundary["expired"] == [staged["id"]]
    assert json.loads(core.get_unit(staged["id"]).text)["status"] == "staging"

    applied = abstract_chain.expire_stale_abstract(130, dry_run=False)
    body = json.loads(core.get_unit(staged["id"]).text)
    assert applied["count"] == 1
    assert body["status"] == "abandoned"
    assert body["metadata"]["abandon_reason"] == "staging_ttl_expired"
    assert abstract_chain.expire_stale_abstract(131, dry_run=False)["count"] == 0


def test_runtime_ttl_override_is_read_from_thresholds(chain_env, tmp_path, monkeypatch):
    _core, _integration, abstract_chain = chain_env
    state_dir = tmp_path / "ttl_state"
    state_dir.mkdir()
    (state_dir / "thresholds.json").write_text(
        json.dumps({"abstract": {"staging_ttl_rounds": 40}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("DGEN_STATE_DIR", str(state_dir))

    staged = abstract_chain.stage_abstract(
        base_rule_id="rule_candidate_ttl_override",
        generalized_condition="domain == 'coding'",
        generalized_action="pre_check_encoding",
        confidence=4.0,
        created_round=100,
    )

    assert staged["ttl_rounds"] == 40
    assert staged["ttl_source"] == "thresholds.json"
    assert staged["expire_round"] == "140"
