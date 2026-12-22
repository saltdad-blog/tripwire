# Tripwire architecture

Tripwire sits between coding agents and Meko. It has three moving parts — Guard, Scribe, Arbiter — plus a dashboard that reads the same event stream. Everything goes through Meko's single MCP endpoint (`/mcp`).

## Sequence (the demo run)

```mermaid
sequenceDiagram
    participant M as migrator (Claude Code)
    participant G as Tripwire Guard
    participant MK as Meko datapack
    participant S as Tripwire Scribe
    participant A as Tripwire Arbiter
    participant API as api (Cursor)

    M->>G: check("alembic upgrade head")
    G->>MK: memory_search(q) → no scar, context_search(q) → no match
    G-->>M: allow (228.4 ms, blended)
    M->>MK: (command fails: DependentObjectsStillExist)
    M->>S: learn(failure)
    S->>MK: context_search (dedupe) → none
    S->>MK: memory_add(SCAR-1, metadata{command_pattern, scope, severity, workaround, evidence})
    S->>MK: conversation_add_message(turn, reasoning, plan)
    A->>MK: context_search("alembic upgrade head …")
    MK-->>A: knowledge chunk: RUNBOOK.md says run it before tests → conflict
    A-->>A: rule 1: verified evidence > static doc
    API->>G: check("alembic upgrade head")
    G->>MK: memory_search(q) → SCAR-1 hit (command match)   ← 22.7 ms
    G-->>API: BLOCK, reroute = drop view → upgrade → recreate view
    API->>API: runs the rewritten command (passes)
    A->>MK: memory_promote(SCAR-1) + memory_add(ruling)
    Note over API,MK: Fresh session (no local labels): SCAR-1 left the memory index on promotion →
    G->>MK: memory_search → none, context_search (blended) → knowledge chunk with SCAR-1 → BLOCK (250.5 ms)
    Note over API,MK: Later: tests (Codex) hits the shared-DB deadlock → SCAR-2 → api blocked in 32.0 ms → TEST_DB isolated
```

## Components

| Module | Responsibility | Key functions |
| --- | --- | --- |
| `meko_client.py` | MCP JSON-RPC over HTTP (stateless, JSON response), REST reads for the call log; times and counts every call | `MekoClient._rpc`, `context_search`, `memory_add`, `memory_search`, `memory_promote`, `artifact_put`, `datapack_usage` |
| `guard.py` | Pre-action decision. Two-tier lookup, deterministic `command_pattern` match + semantic fallback, reroute templating | `Guard.check` → `Decision` |
| `scribe.py` | Failure → canonical scar text + metadata, dedupe by signature/canonical text, failure turn | `Scribe.learn` → `LearnResult` |
| `arbiter.py` | Contradiction detection (doc-vs-evidence, memory-vs-memory) and resolution; promotion + ruling memory | `Arbiter.inspect`, `Arbiter.resolve` → `Conflict` |
| `orchestrator.py` | Runs the scripted shop-api scenario; emits events; snapshots state after every event (frames); builds ledger + report | `Orchestrator.run`, `RunRecorder.emit` |
| `dashboard.py` | Flask: `/`, `/api/state`, `/api/replay`; `ReplayStore`, `LiveStore`; `build_standalone_html` | `create_app` |
| `fake_meko.py` | In-memory Meko stand-in for unit tests (same reply shapes; token-overlap scores) | `FakeMeko` |
| `__main__.py` | CLI: `run`, `serve`, `standalone`, `hook` | |

## Guard: two-tier lookup and why

```
Action {agent, kind, command, intent, paths, project}
        │
        ├─ query = "kind command intent paths"  (≤300 chars)
        │
        ▼
 1. memory_search(query, filters={project})            ~22–37 ms  (active scars)
        │  candidate if metadata.tripwire_kind=scar AND status≠superseded
        │  AND project matches:
        │     command match: normalized(command_pattern) ⊂ normalized(command)   → always eligible
        │     semantic:      score ≥ 0.55 AND scope matches a path / command / intent
        ▼
 2. no candidate → context_search(query, filters)      ~120–215 ms (memory + knowledge + conversations)
        │  same rules for memory hits;
        │  knowledge hits: promoted scars (chunk contains "DO NOT: …",
        │  metadata_filters.source = "memory") are parsed back into
        │  {do_not, do_instead, severity, learned_by, label}
        ▼
 best candidate = (command match first, then severity blocker>warn, then score)
        │
        ├─ none            → allow
        ├─ warn            → warn
        └─ blocker         → block + reroute = workaround.replace("{agent}", agent).replace("{command}", command)

Any Meko error during either search → fail-open: verdict=allow, degraded=True,
reason="Meko unreachable (<code>); fail-open, action not blocked". The hook prints
the degraded decision and exits 0; an agent is never bricked by a memory outage.
```

Rationale: on local Meko 1.20261215.0 the knowledge-base cross-encoder reranker costs 130–300 ms per `context_search`; `memory_search` is ~23–50 ms. The common case (a scar written during the same session, still in the memory index) must stay inside a pre-action budget. Promoted collective-memory scars are intentionally moved out of the memory table, so they take the blended path — slower, still enforced, and shown honestly in the dashboard. The recorded run includes an explicit fresh-session probe after promotion (`post_promotion_check`, 250.5 ms, `source=knowledge_base`).

## Scar format

```
[SCAR shop-api · SCAR-1] DO NOT: alembic upgrade head
WHY: Migration 0042 renames orders.total to subtotal, but view v_order_totals selects orders.total. The view has to be dropped before the upgrade and recreated after it.
DO INSTEAD: psql $DATABASE_URL -f db/views/drop_v_order_totals.sql && alembic upgrade head && psql $DATABASE_URL -f db/views/v_order_totals.sql
SCOPE: db/migrations, db/views | SEVERITY: blocker | VERIFIED: run #a1f3 exit 1 (simulated 2.4 s) | LEARNED BY: migrator
```

Metadata stored with `memory_add`:

```json
{
  "tripwire_kind": "scar", "schema": 1, "project": "shop-api",
  "signature": "shop-api:alembic-upgrade-head:view-dependent",
  "command_pattern": "alembic upgrade head",
  "scope_paths": ["db/migrations", "db/views"],
  "severity": "blocker", "verified": true,
  "evidence": "run #a1f3 exit 1 (simulated 2.4 s)",
  "workaround": "psql $DATABASE_URL -f db/views/drop_v_order_totals.sql && alembic upgrade head && psql $DATABASE_URL -f db/views/v_order_totals.sql",
  "agent_name": "migrator", "status": "active", "error": "…", "exit_code": 1
}
```

Why both text and metadata: text is what Meko embeds and what survives promotion (collective-memory chunks drop custom metadata), metadata is what makes the guard deterministic while the scar is an active memory.

## Conflict rules (Arbiter)

| Situation | Rule | Effect |
| --- | --- | --- |
| Knowledge doc tells agents to run the command, verified scar says it fails | Verified runtime evidence supersedes static documentation | scar promoted (`memory_promote`); ruling memory written (`tripwire_kind=ruling`); doc flagged for update |
| Two verified scars, same command, different workaround | Newer wins | winner promoted; loser kept for history (`status`/ruling) |
| One verified, one unverified | Verified wins | as above |
| Both unverified | No override | `status=unresolved`, left for a human |

The ruling memory is a plain Meko memory (`[RULING shop-api] …`) so a later agent can see *why* the doc lost, not just that it lost.

## Events and frames

`RunRecorder.emit(type, agent, title, detail, data)` appends to `events[]`, updates the dashboard `state`, recomputes metrics, and deep-copies the state into `frames[]`. That gives:

- one event = one dashboard frame = one `seq`;
- replay is just stepping through `frames.json`; live mode publishes frames as they are emitted;
- `events.json`, `state.json`, `frames.json` are the run record (`runs/<id>/`).

Event types: `datapack_created`, `conversations_created`, `knowledge_indexed`, `agent_action`, `guard_allow`, `guard_block`, `agent_reroute`, `action_result`, `scar_added`, `conflict_detected`, `conflict_resolved`, `memory_promoted`, `post_promotion_check`, `artifact_saved`, `summary`.

Handoff objects carry `headline`, `counterfactual_text`, `counterfactual_ms` for the dashboard's rewrite panel; trace objects carry `trace_id` (`tw-<run>-<seq>`).

State sections rendered by the dashboard: `agents`, `memories`, `conflicts`, `handoff`, `handoffs`, `trace`, `context`, `metrics`, `events`, `summary`, `meko_trace`.

## Dashboard modes

| Mode | Source of state | Notes |
| --- | --- | --- |
| `replay` | `runs/<id>/frames.json` via `ReplayStore` | lazily starts on the first `/api/state` request; `POST /api/replay` restarts from frame 1 |
| `live` | `LiveStore` → `Orchestrator` against Meko | runs in a background thread; `POST /api/replay` starts a new run |
| `embedded` | `window.__TRIPWIRE_BOOT__.frames` in `demo.html` | same JS renderer; no server, no fetch |

The page polls `/api/state` every 140 ms. A frame is rendered only when its `seq` changes; new timeline rows and scar cards animate once via a `fresh` class.

## Measurements (run `20261220-233046`, local Meko 1.20261215.0)

| What | Measured |
| --- | --- |
| Guard checks | 4 → 2 block (fast path), 2 allow (blended); plus 1 post-promotion probe |
| First block (SCAR-1 → api) | **22.7 ms** (scar learned 288.6 ms earlier) |
| Second block (SCAR-2 → api) | **32.0 ms** (scar learned 231.8 ms earlier) |
| Block p50 | 32.0 ms |
| Post-promotion re-check (fresh session) | **250.5 ms** → block, `SCAR-1`, `source=knowledge_base` |
| Blended `context_search` (allow checks) | 228.4 ms, 214.1 ms |
| `memory_search` p50 | 50.1 ms (5 calls) |
| `context_search` p50 | 196.7 ms (8 calls) |
| `memory_add` p50 | 58.4 ms (3 calls: 2 scars + 1 ruling) |
| MCP calls / errors | 32 / 0 |
| Promoted-scar block via CLI hook (fresh process) | 967 ms first call (reranker cold), 138 ms warm (186–228 ms on earlier runs) |
| Meko-estimated tokens saved | 38,800 (sum of `token_savings.tokens_saved`) |
| Events / frames | 25 / 25 |

## Failure modes and limitations

- **Fail-open on a Meko outage.** The guard allows with `degraded=true` and names the error; it does not fail closed. For a developer-productivity gate that is the right trade-off, but a sustained outage silently removes enforcement (the hook prints the warning on stderr).
- **Semantic-only match can miss.** A paraphrase that does not include the command and scores under 0.55 is allowed. The deterministic `command_pattern` match is the safety net for known commands.
- **Two-tier split.** Promoted scars are slower to find (blended path) because Meko moves promoted memories into the knowledge base. Documented rather than hidden.
- **Scripted agents.** The scenario is deterministic; the guard does not call an LLM. A real hook integration (Claude Code `PreToolUse`, Cursor hooks, Codex wrapper) is a thin adapter over `tripwire hook` + `Scribe.learn`, not included here.
- **Single project filter.** `filters={"project": …}` is a narrowing convenience, not access control (Meko's docs say the same). For multi-tenant isolation, one datapack per repo/team.
- **Meko Cloud path untested live.** Same client code; verified against local Meko only.
