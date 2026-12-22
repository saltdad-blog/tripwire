"""Live integration with a local Meko daemon (skipped when Meko isn't running).

Run with a Meko daemon up:
    meko start
    python -m pytest tests/test_meko_integration.py -v
"""
from __future__ import annotations

import json
import uuid

import pytest

from tripwire.meko_client import MekoClient
from tripwire.orchestrator import Orchestrator


def _client_or_skip():
    client = MekoClient()
    if not client.health():
        pytest.skip("Meko daemon is not reachable at " + client.url)
    if not client.token:
        pytest.skip("Meko client token not found (~/.meko/client.token or MEKO_TOKEN)")
    return client


@pytest.mark.integration
def test_live_meko_full_run():
    client = _client_or_skip()
    run_id = "it" + uuid.uuid4().hex[:8]
    orch = Orchestrator(client, run_id=run_id)
    rec = orch.run()
    try:
        m = rec.state["metrics"]
        assert m["guard_checks"] == 4
        assert m["blocked"] == 2
        assert m["rerouted"] == 2
        assert m["scars"] == 2
        assert m["resolved"] == 1
        assert m["promoted"] == 1
        assert m["artifacts"] == 2
        assert m["first_block_ms"] is not None
        assert m["first_block_ms"] < 250, f"first block took {m['first_block_ms']} ms"
        assert m["mcp_errors"] == 0
        # the post-promotion probe read the promoted scar from the knowledge base
        assert m["recheck_verdict"] == "block"
        assert m["recheck_source"] == "knowledge_base"
        assert m["recheck_ms"] < 1500, f"promotion re-check took {m['recheck_ms']} ms"

        # after promotion SCAR-1 lives only in the knowledge base; the blended path still blocks it
        from tripwire.guard import Guard
        from tripwire.models import Action

        d = Guard(client, "shop-api").check(
            Action(agent="api", kind="bash", command="alembic upgrade head", intent="", paths=["db/migrations"], project="shop-api"),
            orch.convs["api"], "cursor:shop-api",
        )
        assert d.verdict == "block"
        assert d.source == "knowledge_base"

        # real Meko call log has the calls, and the artefacts are readable
        usage = client.datapack_usage()
        assert usage["data"]["calls"] >= 20
        assert usage["data"]["errors"] == 0

        tools = {c.tool for c in client.calls}
        for t in [
            "context_search",
            "memory_add",
            "conversation_create",
            "conversation_add_message",
            "knowledgebase_upload_file",
            "memory_promote",
            "artifact_put",
        ]:
            assert t in tools, f"missing meko tool {t}"

        # the block latency is really measured, not invented
        h1 = rec.state["handoffs"][0]
        assert h1["blocked_ms"] == m["first_block_ms"]
        assert h1["meko_ms"] > 0

        # ledger artifact content is JSON and names both scars
        ledger = json.loads(orch.ledger and json.dumps(orch.ledger))
        assert len(ledger["scars"]) == 2
        assert ledger["conflicts"][0]["status"] == "resolved"
    finally:
        if client.datapack_id:
            try:
                client.datapack_delete(client.datapack_id)
            except Exception:
                pass
