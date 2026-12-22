"""Arbiter: conflict detection, resolution rules, promotion and ruling memory."""
from __future__ import annotations

from dataclasses import replace

from tripwire.arbiter import Arbiter
from tripwire.fake_meko import FakeMeko
from tripwire.guard import Guard
from tripwire.models import Action, Failure
from tripwire.scenario import FAILURE_1, PROJECT, REPO_DIR
from tripwire.scribe import Scribe


def _setup_with_runbook():
    meko = FakeMeko()
    meko.datapack_create("test-arbiter")
    conv = meko.conversation_create("claude_code:shop-api", "t", "s", {"project": PROJECT})
    meko.knowledgebase_upload_file(conv, "claude_code:shop-api", str(REPO_DIR / "RUNBOOK.md"))
    return meko, conv


def test_doc_conflict_detected_and_resolved_by_verified_evidence():
    meko, conv = _setup_with_runbook()
    scribe, arbiter = Scribe(meko), Arbiter(meko)
    res = scribe.learn(FAILURE_1, conv, "claude_code:shop-api", short="SCAR-1")
    conflicts = arbiter.inspect(res, FAILURE_1, conv, "claude_code:shop-api", short="SCAR-1")
    assert len(conflicts) == 1
    c = conflicts[0]
    assert c.kind == "doc_vs_evidence"
    assert c.claim_a["label"] == "RUNBOOK"
    assert c.claim_b["verified"] is True
    assert c.winner == "b"
    assert "evidence" in c.rule.lower()

    resolved = arbiter.resolve(c, res, FAILURE_1, conv, "claude_code:shop-api", short="SCAR-1")
    assert resolved.status == "resolved"
    assert resolved.promoted is True
    assert resolved.ruling_memory_id
    ruling = next(m for m in meko.memories if m["id"] == resolved.ruling_memory_id)
    assert ruling["metadata"]["tripwire_kind"] == "ruling"
    assert ruling["metadata"]["resolves"] == res.memory_id
    assert "SCAR-1" in ruling["text"] and "RUNBOOK" in ruling["text"]
    # the winning scar is now collective memory
    scar = next(m for m in meko.memories if m["id"] == res.memory_id)
    assert scar["promoted"] is True

    # and the guard still enforces it through the promoted knowledge-base chunk
    d = Guard(meko).check(
        Action(agent="api", kind="bash", command="alembic upgrade head", paths=["db/migrations"], project=PROJECT),
        conv, "cursor:shop-api",
    )
    assert d.verdict == "block"
    assert d.source == "knowledge_base"


def test_memory_vs_memory_newer_verified_wins():
    meko = FakeMeko()
    meko.datapack_create("test-arbiter-2")
    conv = meko.conversation_create("claude_code:shop-api", "t", "s", {"project": PROJECT})
    scribe, arbiter = Scribe(meko), Arbiter(meko)
    first = replace(FAILURE_1, workaround="psql -f old_fix.sql && alembic upgrade head")
    r1 = scribe.learn(first, conv, "claude_code:shop-api", short="SCAR-OLD")
    second = replace(
        FAILURE_1,
        signature="shop-api:alembic-upgrade-head:view-dependent-v2",
        workaround="psql -f new_fix.sql && alembic upgrade head",
    )
    r2 = scribe.learn(second, conv, "cursor:shop-api", short="SCAR-NEW")
    conflicts = arbiter.inspect(r2, second, conv, "cursor:shop-api", short="SCAR-NEW")
    mem_conf = [c for c in conflicts if c.kind == "memory_vs_memory"]
    assert len(mem_conf) == 1
    assert mem_conf[0].winner == "b"
    assert "newer" in mem_conf[0].rule.lower()
    resolved = arbiter.resolve(mem_conf[0], r2, second, conv, "cursor:shop-api", short="SCAR-NEW")
    assert resolved.promoted is True
    assert r1.memory_id != r2.memory_id


def test_unverified_claims_stay_unresolved():
    meko = FakeMeko()
    meko.datapack_create("test-arbiter-3")
    conv = meko.conversation_create("claude_code:shop-api", "t", "s", {"project": PROJECT})
    arbiter = Arbiter(meko)
    # two unverified memories on the same command, different advice
    m1 = meko.memory_add(
        conv, "claude_code:shop-api",
        "[SCAR shop-api] DO NOT: alembic upgrade head\nWHY: fails\nDO INSTEAD: fix A\nSCOPE: db | SEVERITY: blocker | VERIFIED: guess | LEARNED BY: a",
        {"tripwire_kind": "scar", "project": PROJECT, "command_pattern": "alembic upgrade head",
         "severity": "blocker", "verified": False, "workaround": "fix A", "signature": "s1"},
    )["results"][0]["id"]
    m2 = meko.memory_add(
        conv, "cursor:shop-api",
        "[SCAR shop-api] DO NOT: alembic upgrade head\nWHY: fails\nDO INSTEAD: fix B\nSCOPE: db | SEVERITY: blocker | VERIFIED: guess | LEARNED BY: b",
        {"tripwire_kind": "scar", "project": PROJECT, "command_pattern": "alembic upgrade head",
         "severity": "blocker", "verified": False, "workaround": "fix B", "signature": "s2"},
    )["results"][0]["id"]
    from tripwire.models import LearnResult

    lr = LearnResult(memory_id=m2, deduplicated=False, text="…", signature="s2", metadata={"verified": False})
    conflicts = arbiter.inspect(lr, FAILURE_1, conv, "cursor:shop-api", short="SCAR-NEW")
    assert conflicts and all(c.winner is None for c in conflicts)
    resolved = arbiter.resolve(conflicts[0], lr, FAILURE_1, conv, "cursor:shop-api", short="SCAR-NEW")
    assert resolved.status == "unresolved"
    assert resolved.promoted is False
    none_promoted = all(not m["promoted"] for m in meko.memories if m["id"] in (m1, m2))
    assert none_promoted
