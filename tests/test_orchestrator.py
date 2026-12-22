"""Full scenario on FakeMeko: event order, metrics, state frames and saved files."""
from __future__ import annotations

import json
import uuid

from tripwire.fake_meko import FakeMeko
from tripwire.orchestrator import Orchestrator


def _run():
    meko = FakeMeko()
    run_id = "test-" + uuid.uuid4().hex[:6]
    orch = Orchestrator(meko, run_id=run_id)
    rec = orch.run()
    return meko, orch, rec


def test_scenario_event_sequence_and_metrics():
    meko, orch, rec = _run()
    types = [e["type"] for e in rec.events]
    for required in [
        "datapack_created",
        "conversations_created",
        "knowledge_indexed",
        "guard_allow",
        "action_result",
        "scar_added",
        "conflict_detected",
        "guard_block",
        "agent_reroute",
        "conflict_resolved",
        "memory_promoted",
        "post_promotion_check",
        "artifact_saved",
        "summary",
    ]:
        assert required in types, f"missing event type {required}"

    assert types.count("guard_block") == 2
    assert types.count("scar_added") == 2
    assert types.count("guard_allow") == 2
    assert types.count("agent_reroute") == 2
    assert types.count("post_promotion_check") == 1

    # the first block comes after the first scar and before the conflict resolution;
    # the post-promotion re-check comes after promotion and still blocks
    i_scar1 = types.index("scar_added")
    i_block1 = types.index("guard_block")
    i_resolve = types.index("conflict_resolved")
    i_recheck = types.index("post_promotion_check")
    assert i_scar1 < i_block1 < i_resolve < i_recheck
    recheck = rec.events[i_recheck]["data"]["decision"]
    assert recheck["verdict"] == "block"
    assert recheck["source"] == "knowledge_base"
    assert recheck["short"] == "SCAR-1"

    m = rec.state["metrics"]
    assert m["guard_checks"] == 4
    assert m["blocked"] == 2
    assert m["rerouted"] == 2
    assert m["allowed"] == 2
    assert m["scars"] == 2
    assert m["conflicts"] == 1
    assert m["resolved"] == 1
    assert m["promoted"] == 1
    assert m["artifacts"] == 2
    assert m["first_block_ms"] is not None and m["first_block_ms"] >= 0
    assert m["recheck_verdict"] == "block"
    assert m["recheck_source"] == "knowledge_base"
    assert m["recheck_ms"] >= 0
    assert m["mcp_calls"] > 10

    # handoffs recorded
    assert len(rec.state["handoffs"]) == 2
    h1 = rec.state["handoffs"][0]
    assert h1["from"] == "migrator" and h1["to"] == "api"
    assert "drop_v_order_totals" in h1["reroute"]
    h2 = rec.state["handoffs"][1]
    assert h2["from"] == "tests" and h2["to"] == "api"
    assert h2["reroute"].startswith("TEST_DB=shop_test_api pytest tests/test_orders.py")

    # scars ledger in state
    assert [s["short"] for s in rec.state["memories"]] == ["SCAR-1", "SCAR-2"]
    assert rec.state["memories"][0]["promoted"] is True
    assert rec.state["conflicts"][0]["status"] == "resolved"

    # frames: one per event and the last frame matches the final state
    assert len(rec.frames) == len(rec.events)
    assert rec.frames[-1]["state"]["finished"] is True
    assert rec.frames[-1]["state"]["seq"] == len(rec.events)

    # artifacts exist in Meko
    names = [a["filename"] for a in meko.artifacts]
    assert names == ["scar_ledger.json", "run_report.md"]
    ledger = json.loads(meko.artifacts[0]["content"].decode())
    assert len(ledger["scars"]) == 2 and len(ledger["conflicts"]) == 1

    # every Meko part exercised
    tools = {c.tool for c in meko.calls}
    for t in [
        "context_search",
        "memory_add",
        "conversation_create",
        "conversation_add_message",
        "knowledgebase_upload_file",
        "memory_promote",
        "artifact_put",
    ]:
        assert t in tools, f"meko tool not used: {t}"


def test_trace_is_attached_to_block_event():
    meko, orch, rec = _run()
    block = next(e for e in rec.events if e["type"] == "guard_block" and e["data"].get("hero"))
    trace = block["data"]["trace"]
    assert trace["verdict"] == "block"
    labels = [s["label"] for s in trace["steps"]]
    assert any("context_search" in l or "Meko" in l for l in labels)
    assert any("BLOCK" in l or "Verdict" in l for l in labels)
    assert trace["meko_ms"] >= 0
    assert trace["total_ms"] >= trace["meko_ms"]


def test_recorder_save_writes_json(tmp_path):
    meko, orch, rec = _run()
    out = tmp_path / "run"
    rec.save(out)
    assert (out / "events.json").exists()
    assert (out / "frames.json").exists()
    assert (out / "state.json").exists()
    state = json.loads((out / "state.json").read_text())
    assert state["finished"] is True
    frames = json.loads((out / "frames.json").read_text())
    assert len(frames) == len(rec.events)
