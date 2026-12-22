"""Guard behaviour: deterministic command match, semantic fallback, promoted scars."""
from __future__ import annotations

import pytest

from tripwire.fake_meko import FakeMeko
from tripwire.guard import Guard
from tripwire.models import Action
from tripwire.scenario import FAILURE_1, PROJECT
from tripwire.scribe import Scribe, scar_metadata, scar_text


def _setup():
    meko = FakeMeko()
    meko.datapack_create("test-guard")
    conv = meko.conversation_create("claude_code:shop-api", "t", "s", {"project": PROJECT})
    return meko, conv


def _add_scar(meko, conv, failure=FAILURE_1, **md_overrides):
    md = scar_metadata(failure)
    md.update(md_overrides)
    r = meko.memory_add(conv, "claude_code:shop-api", scar_text(failure), md)
    return r["results"][0]["id"]


def test_command_match_blocks_and_reroutes():
    meko, conv = _setup()
    mid = _add_scar(meko, conv)
    guard = Guard(meko)
    guard.labels[mid] = "SCAR-1"
    action = Action(
        agent="api", kind="bash", command="alembic upgrade head",
        intent="prepare schema for tests", paths=["db/migrations"], project=PROJECT,
    )
    d = guard.check(action, conv, "cursor:shop-api")
    assert d.verdict == "block"
    assert d.match_type == "command"
    assert d.source == "memory"
    assert d.memory_id == mid
    assert d.short == "SCAR-1"
    assert "drop_v_order_totals" in d.reroute
    assert d.meko_ms >= 0 and d.total_ms >= d.meko_ms
    assert d.learned_by == "migrator"


def test_superseded_scar_is_ignored():
    meko, conv = _setup()
    _add_scar(meko, conv, status="superseded")
    d = Guard(meko).check(
        Action(agent="api", kind="bash", command="alembic upgrade head", intent="", paths=[], project=PROJECT),
        conv, "cursor:shop-api",
    )
    assert d.verdict == "allow"
    assert d.memory_id is None


def test_other_project_is_ignored():
    meko, conv = _setup()
    _add_scar(meko, conv, project="other-repo")
    d = Guard(meko).check(
        Action(agent="api", kind="bash", command="alembic upgrade head", intent="", paths=[], project=PROJECT),
        conv, "cursor:shop-api",
    )
    assert d.verdict == "allow"


def test_warn_severity_warns_without_blocking():
    meko, conv = _setup()
    _add_scar(meko, conv, severity="warn")
    d = Guard(meko).check(
        Action(agent="api", kind="bash", command="alembic upgrade head", intent="", paths=[], project=PROJECT),
        conv, "cursor:shop-api",
    )
    assert d.verdict == "warn"
    assert d.memory_id


def test_semantic_match_with_scope_blocks():
    meko, conv = _setup()
    failure = FAILURE_1
    _add_scar(meko, conv, failure=failure)
    guard = Guard(meko)
    action = Action(
        agent="api", kind="bash", command="python scripts/apply_schema.py",
        intent="migration 0042 renames orders.total to subtotal, view v_order_totals depends on orders.total",
        paths=["db/migrations"], project=PROJECT,
    )
    d = guard.check(action, conv, "cursor:shop-api")
    assert d.verdict == "block"
    assert d.match_type == "semantic"


def test_semantic_match_requires_scope():
    meko, conv = _setup()
    _add_scar(meko, conv)
    guard = Guard(meko)
    action = Action(
        agent="api", kind="bash", command="python scripts/apply_schema.py",
        intent="migration 0042 renames orders.total to subtotal, view v_order_totals depends on orders.total",
        paths=["web/"], project=PROJECT,
    )
    d = guard.check(action, conv, "cursor:shop-api")
    assert d.verdict == "allow"


def test_unrelated_action_allows():
    meko, conv = _setup()
    _add_scar(meko, conv)
    d = Guard(meko).check(
        Action(agent="api", kind="bash", command="npm run lint", intent="lint the frontend", paths=["web/"], project=PROJECT),
        conv, "cursor:shop-api",
    )
    assert d.verdict == "allow"


def test_promoted_scar_still_blocks_from_knowledge_base():
    meko, conv = _setup()
    mid = _add_scar(meko, conv)
    meko.memory_promote(conv, "claude_code:shop-api", [mid])
    guard = Guard(meko)
    d = guard.check(
        Action(agent="api", kind="bash", command="alembic upgrade head", intent="", paths=["db/migrations"], project=PROJECT),
        conv, "cursor:shop-api",
    )
    assert d.verdict == "block"
    assert d.source == "knowledge_base"
    assert d.match_type == "command"
    assert "drop_v_order_totals" in d.reroute
    assert d.learned_by == "migrator"
    assert d.memory_id == mid


def test_reroute_placeholders_are_filled():
    meko, conv = _setup()
    from dataclasses import replace

    failure2 = replace(
        FAILURE_1,
        command="pytest tests/test_orders.py",
        workaround="TEST_DB=shop_test_{agent} {command}",
        signature="sig:pytest",
        scope_paths=["tests"],
    )
    _add_scar(meko, conv, failure=failure2, signature="sig:pytest")
    d = Guard(meko).check(
        Action(agent="api", kind="test", command="pytest tests/test_orders.py -k discount", intent="", paths=["tests"], project=PROJECT),
        conv, "cursor:shop-api",
    )
    assert d.verdict == "block"
    assert d.reroute == "TEST_DB=shop_test_api pytest tests/test_orders.py -k discount"


def test_scribe_writes_scar_and_dedupes():
    meko, conv = _setup()
    scribe = Scribe(meko)
    r1 = scribe.learn(FAILURE_1, conv, "claude_code:shop-api", short="SCAR-1")
    assert r1.deduplicated is False
    assert r1.memory_id
    assert "DO NOT: alembic upgrade head" in r1.text
    assert "DO INSTEAD:" in r1.text
    assert len(meko.memories) == 1
    assert len(meko.conversations[conv]["turns"]) == 1
    turn = meko.conversations[conv]["turns"][0]
    assert "FAILED exit 1" in turn["output"]
    assert turn["plan"] and turn["reasoning"]

    r2 = scribe.learn(FAILURE_1, conv, "claude_code:shop-api")
    assert r2.deduplicated is True
    assert r2.memory_id == r1.memory_id
    assert len(meko.memories) == 1


def test_scribe_dedupes_against_promoted_scar():
    meko, conv = _setup()
    scribe = Scribe(meko)
    r1 = scribe.learn(FAILURE_1, conv, "claude_code:shop-api")
    meko.memory_promote(conv, "claude_code:shop-api", [r1.memory_id])
    r2 = scribe.learn(FAILURE_1, conv, "cursor:shop-api")
    assert r2.deduplicated is True
    assert r2.memory_id == r1.memory_id


def test_guard_fails_open_when_meko_is_down():
    from tripwire.meko_client import MekoError

    class DownMeko:
        calls = []

        def memory_search(self, *a, **k):
            raise MekoError("meko_unreachable", "connection refused")

        def context_search(self, *a, **k):
            raise MekoError("meko_unreachable", "connection refused")

    d = Guard(DownMeko()).check(
        Action(agent="api", kind="bash", command="alembic upgrade head", project=PROJECT),
        "conv", "cursor:shop-api",
    )
    assert d.verdict == "allow"
    assert d.degraded is True
    assert d.path == "degraded"
    assert "fail-open" in d.reason
    assert d.to_dict()["degraded"] is True
