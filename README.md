# Tripwire

**Shared failure memory for parallel coding agents.** One agent hits a wall. Every other agent turns before it.

In the recorded run against local Meko (`runs/20261220-233046/`, 32 MCP calls, 0 errors), `api` picked the same failing command 289 ms after `migrator` had already crashed on it. Tripwire asked Meko first, **blocked it in 22.7 ms**, and rewrote the command before it ran. The rewritten command passed.

Built for **[ContextCon: Remember Everything](https://www.hackerearth.com/challenges/hackathon/contextcon-remember-everything/)** (YugabyteDB · Meko), Challenge 01 — *One Memory, Every Coding Agent*.

[![Meko context](https://raw.githubusercontent.com/yugabyte/meko/main/assets/badges/meko-context-dark.svg)](https://mekodata.ai)

---

## What actually happens: one command, two agents, 22.7 ms

A recorded run against local Meko 1.20261215.0 (`runs/20261220-233046/`):

| time | event |
| --- | --- |
| 0.0 s | `migrator` (Claude Code) runs `alembic upgrade head` → exit 1, `DependentObjectsStillExist` |
| +0.3 s | **SCAR-1** is written to Meko: `memory_add` + a failure turn with reasoning and plan |
| +0.29 s | `api` (Cursor) is about to run the **same command**. Tripwire Guard asks Meko → **blocked in 22.7 ms** |
| +0.02 s | the command is rewritten before it fires: `psql … drop_v_order_totals.sql && alembic upgrade head && psql … v_order_totals.sql` → passes |
| later | `tests` (Codex) hits the shared-DB deadlock → SCAR-2 → `api` is blocked in **32.0 ms** and rerouted to `TEST_DB=shop_test_api pytest …` |

The dashboard shows the three parts of that moment on one screen: the failing agent, the scar in Meko, and the next agent's command line **struck through and rewritten** — with the counterfactual next to it: *without the gate: api hits the same `DependentObjectsStillExist`, ~2.4 s later.*

Open **`demo.html`** in a browser. It is a self-contained replay of the recorded run (no server, no Meko): 25 frames, ~20 seconds. Screenshots: `docs/screenshots/01_handoff_block.png`, `02_conflict_resolved.png`, `04_collective_memory_recheck.png`, `03_run_complete.png`.

![handoff](docs/screenshots/01_handoff_block.png)

### Before and after, in the recorded run

| Same scenario, same minute | Without the gate (counterfactual) | With Tripwire |
| --- | --- | --- |
| `api` runs `alembic upgrade head` | exit 1, `DependentObjectsStillExist` again (simulated 2.4 s) | blocked in 22.7 ms, command rewritten before it ran → passed |
| `api` runs `pytest tests/test_orders.py` | deadlock on the shared `shop_test` DB again (simulated 41.2 s) | blocked in 32.0 ms, rerouted to `TEST_DB=shop_test_api` → passed |
| repeated failures in the run | 2 | 0 |
| MCP calls / errors | — | 32 / 0 |

The failure durations come from the deterministic scenario script and are labelled *simulated* on screen; the latencies and call counts are wall-clock from the recorded Meko calls.

---

## The problem, from running agents in parallel

Three coding agents work on one repo at the same time: Claude Code in the terminal, Cursor in the IDE, Codex on the background queue. None of them knows what the others already tried.

The scenario in this repo (`shop-api`, three tickets):

- `migrator` runs `alembic upgrade head` and gets `DependentObjectsStillExist`. Migration 0042 renames `orders.total`, but the view `v_order_totals` still selects it.
- `api` chose the **same command** on its own and is about to run it. Same minutes, same error.
- Later, `tests` runs `pytest tests/test_orders.py` against the shared `shop_test` database and deadlocks after 41 seconds (`tests/conftest.py` truncates `orders`). `api` is about to run the same suite.

None of this is a model problem. The fact needed to stop both failures already exists — it was just learned by the wrong agent, one turn too late.

A memory that sits in a wiki is read after the mistake. Tripwire reads it before the next tool call fires.

---

## What Tripwire is

Three pieces between the agents and Meko, plus a dashboard that reads the same event stream:

```
Claude Code · Cursor · Codex
   │  pre-action: python -m tripwire hook        post-failure: Scribe.learn()
   ▼
 Guard    two-tier lookup before an action runs
          ├─ memory_search   (active scars)                 ~23–50 ms
          └─ context_search  (memory + knowledge + convo)   ~150–250 ms, only if memory has no answer
          → allow | warn | block + rewritten command

 Scribe   failure → one durable scar (text + metadata), deduped by signature / canonical text
          + conversation turn (input / output / reasoning / plan)

 Arbiter  detects contradictions (stale RUNBOOK vs verified scar; two scars on one command)
          resolves by stated rules, promotes the winner into collective memory (memory_promote),
          writes a ruling memory, flags the stale doc
   │  one MCP endpoint: http://127.0.0.1:7777/mcp
   ▼
 Meko datapack tripwire-shop-api-233046
   memory · collective memory · knowledge base · conversations · artifacts · decision traces
```

### Guard

Before an agent runs a command, the guard asks Meko whether anyone already hit a wall on it.

- **Fast path** — `memory_search` over active scars. p50 in the recorded run: **50.1 ms** (5 calls). A scar whose `command_pattern` is a normalized substring of the command is a deterministic match; otherwise a semantic hit needs score ≥ 0.55 **and** a scope match.
- **Blended path** — when memory has no answer, one `context_search` covers memory, the knowledge base and past conversations. p50 **196.7 ms** (8 calls); the cross-encoder reranker dominates. Promoted scars (collective memory) live in the knowledge base, so this path still catches them: the fresh-session re-check after promotion was blocked in **250.5 ms** with `source=knowledge_base`.
- **Fail-open** — if Meko is unreachable, the guard returns `allow` with `degraded: true` and the error code. An agent should not be bricked because its memory is down; the degraded decision is still returned to the caller and printed by the hook.
- A `blocker` scar → `block` with the recorded workaround as the new command (`{agent}` → calling agent, `{command}` → original command). A `warn` scar → `warn`.

### Scribe

A scar is written verbatim to Meko with structured metadata:

```
[SCAR shop-api · SCAR-1] DO NOT: alembic upgrade head
WHY: Migration 0042 renames orders.total to subtotal, but view v_order_totals selects orders.total. The view has to be dropped before the upgrade and recreated after it.
DO INSTEAD: psql $DATABASE_URL -f db/views/drop_v_order_totals.sql && alembic upgrade head && psql $DATABASE_URL -f db/views/v_order_totals.sql
SCOPE: db/migrations, db/views | SEVERITY: blocker | VERIFIED: run #a1f3 exit 1 (simulated 2.4 s) | LEARNED BY: migrator
```

Metadata: `tripwire_kind=scar, project, signature, command_pattern, scope_paths, severity, verified, evidence, workaround, agent_name, status`. Before writing, the scribe checks shared memory (including promoted scars) so the same failure class is never stored twice. The failure is recorded as a Meko conversation turn **after** the `memory_add`, so Meko attributes the memory to that turn.

### Arbiter

Meko stores memories word-for-word and does not pick a winner. The arbiter does, with rules a person can read aloud:

1. **Verified runtime evidence beats static documentation.** `RUNBOOK.md` says "Before running tests, apply migrations: `alembic upgrade head`". SCAR-1 says that command fails right now (exit 1, 0A000). SCAR-1 wins: it is promoted to collective memory, a ruling memory records why, and the runbook is flagged for update.
2. **Two verified memories, same command → the newer one wins.**
3. **Two unverified claims → nothing is overwritten.** The conflict stays `unresolved` for a human.

The ruling memory is an ordinary Meko memory (`[RULING shop-api] …`), so a later agent sees why the doc lost, not just that it lost.

### Dashboard

`tripwire/dashboard.py` + `templates/dashboard.html` + `static/dashboard.{css,js}`. One page, three modes: `live` (frames published as Meko calls land), `replay` (a recorded run on a timer), `embedded` (`demo.html`).

- **Handoff panel**: headline, learned-by → Meko shared memory → next agent, block latency in ms, how long ago the scar was learned, and the before/after command rewrite.
- **Timeline**: setup, guard decisions, failures, scars, conflicts, rulings, promotions, post-promotion re-check, artifacts. Every guard decision has a `trace` button.
- **Decision trace**: 6 steps from action to outcome, with `trace tw-233046-10`, Meko path (`memory_search` fast path vs `context_search` blended), latency, score, source.
- **Scar ledger** and **conflicts** (both claims, rule, resolution, promotion).
- **Meko context**: datapack, knowledge docs, agent sessions, memory/promoted count, artifacts, MCP calls and errors.

---

## How Meko is used, item by item

| Meko part | Tripwire | Code / evidence |
| --- | --- | --- |
| **Datapack** | One governed datapack per repo, shared by all three agents | `orchestrator._setup` → `datapack_create` |
| **Memory** | Scars + rulings via `memory_add`; searched via `memory_search` / `context_search` | `scribe.py`, `guard.py`, `arbiter.py` |
| **Learning → collective memory** | Verified scar resolved against a stale doc is promoted with `memory_promote`; the post-promotion re-check still blocks from the knowledge base | `arbiter.resolve`, `orchestrator._beat_post_promotion` |
| **Knowledge base** | `RUNBOOK.md`, `ADR-0007-orders-schema.md`, `API_CONVENTIONS.md` uploaded with `knowledgebase_upload_file` and polled to `completed`; blended search + doc-vs-evidence conflict | `orchestrator._setup`, `arbiter.inspect` |
| **Conversations** | One conversation per agent (`conversation_create`); failure turns with `reasoning` and `plan` (`conversation_add_message`) | `scribe.learn` |
| **Artifacts** | `scar_ledger.json` + `run_report.md` via `artifact_put` | `orchestrator._beat_artifacts` |
| **Decision tracing** | Every guard decision is a Meko call logged under the agent's conversation; the run exports Meko's own `/usage` call log | `orchestrator._build_trace`, `runs/…/meko_trace.json` |
| **Data infrastructure — Postgres inside the context** | Meko's datapack (YugabyteDB: SQL, vector, graph, full-text) is the only store for memory, knowledge, conversations, artifacts and traces. `shop-api` is a Postgres app and every context item lives in that one datapack — no separate vector DB, local index or RAG pipeline (runtime dependency: Flask only) | `requirements.txt`, `tripwire/meko_client.py`, `docs/ARCHITECTURE.md` |
| **One MCP endpoint** | All tools go through `POST /mcp` (JSON-RPC, stateless Streamable HTTP); local Meko or Meko Cloud via `MEKO_URL` / `MEKO_TOKEN` / `MEKO_DATAPACK_ID` | `meko_client.py` |

### Numbers from the recorded run (`runs/20261220-233046/`)

| | |
| --- | --- |
| MCP calls / errors (from Meko's own call log) | **32 / 0** across 10 tools: `context_search` 8, `memory_search` 5, `memory_add` 3, `conversation_create` 3, `conversation_add_message` 2, `knowledgebase_upload_file` 3, `knowledgebase_document_status` 4, `memory_promote` 1, `artifact_put` 2, `datapack_create` 1 |
| Guard checks | 4 → 2 block (fast path), 2 allow (blended) + 1 post-promotion probe |
| First block (SCAR-1 → api) | **22.7 ms** — scar learned 288.6 ms earlier |
| Second block (SCAR-2 → api) | **32.0 ms** — scar learned 231.8 ms earlier |
| Block p50 | 32.0 ms |
| Post-promotion re-check (knowledge base) | 250.5 ms → block, `SCAR-1`, `source=knowledge_base` |
| `memory_search` p50 / `context_search` p50 | 50.1 ms (5) / 196.7 ms (8) |
| `memory_add` p50 | 58.4 ms (3: two scars + one ruling) |
| Meko-estimated tokens saved | **38,800** (sum of `token_savings.tokens_saved` from the 8 `context_search` replies — Meko's estimate, not a tokenizer count) |
| CLI hook against the promoted scar (fresh process) | 967 ms first call (reranker cold), 138 ms warm (186–228 ms on earlier runs) |
| Unit tests / live-Meko integration test | 22 passed / 1 passed |

---

## What is real and what is scripted

**Real, in `runs/20261220-233046/`**
- Every Meko call: datapack, 3 knowledge uploads + status polls, 3 conversations, 2 scars + 2 failure turns, 1 ruling memory, 1 promotion, 5 `memory_search`, 8 `context_search`, 2 artifacts — 32 calls, 0 errors.
- Every latency in this README: wall-clock around the client call (`perf_counter`) on the build machine, local Meko 1.20261215.0, MiniLM-L6-v2 embeddings and the bundled reranker.
- Relevance scores (0.25, 0.34) are Meko's own `memory_search` scores. They are low because the queries are long; the deterministic `command_pattern` match is what triggers the block, and the dashboard labels it `command match`.
- Knowledge base, conflict detection, promotion, ruling, artifacts, Meko call log and traces.

**Scripted**
- The three agents' actions, commands, failure output and their durations (`simulated 2.4 s`, `simulated 41.2 s`) — a deterministic script, so the run is reproducible. No LLM is called during the scenario; Guard, Scribe and Arbiter are deterministic code.
- `shop-api`, its tickets and docs (`demo_repo/shop-api/`) are synthetic.

**Limits**
- The two blocks in the recorded run use the fast path (active scars in memory). Promoted scars go through the blended path and take 130–250 ms warm; the first call in a fresh process takes ~0.7 s while the reranker loads. The dashboard shows which path ran.
- Paraphrases of a failure that neither contain the command nor score ≥ 0.55 are allowed through. The deterministic command match covers known commands; threshold tuning per repo is expected work.
- Conflict resolution covers two cases on purpose: doc-vs-evidence and memory-vs-memory on the same command. Anything else stays contested for a human.
- Meko Cloud is supported by the same client (`MEKO_URL`, `MEKO_TOKEN`, `MEKO_DATAPACK_ID`) but was not exercised live; all numbers here are local Meko.
- `filters={"project": …}` narrows results; it is not access control (Meko's docs say the same). Isolation is one datapack per repo/team.

---

## Run it

Python 3.10+ (Flask only) and a local Meko or a Meko Cloud key.

```bash
# 1. Meko (one-time, free, no account for local use)
curl -fsSL https://mekodata.ai/install.sh | sh
meko start                       # http://127.0.0.1:7777 · MCP at /mcp

# 2. Tripwire
pip install -r requirements.txt

# 3. Run the scenario against Meko, then open the dashboard
python -m tripwire run           # prints metrics, saves runs/<id>/
python -m tripwire serve         # replay of the latest run → http://127.0.0.1:8787
python -m tripwire serve --live  # live run against Meko

# 4. No Meko at hand: replay the committed recording
#    open demo.html in a browser (25 frames, no server)

# 5. Export a standalone dashboard from any run
python -m tripwire standalone --run runs/20261220-233046 --out demo.html

# 6. Tests
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest tests/ -q -m "not integration"    # 22 unit tests
meko start && PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest tests/test_meko_integration.py -q   # 1 live test
```

`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` works around a broken third-party pytest plugin on the build machine; a clean environment does not need it. `make test`, `make run`, `make replay`, `make standalone` wrap the same commands. In the dashboard, `R` replays.

### Pre-action hook

```bash
echo '{"agent":"api","kind":"bash","command":"alembic upgrade head",
       "intent":"prepare schema for discount tests","paths":["db/migrations"],
       "project":"shop-api"}' \
  | MEKO_DATAPACK_ID=<datapack-id> python -m tripwire hook
# JSON decision on stdout; exit 0 = allow/warn, 2 = block
```

The JSON contract maps onto any agent hook (for example Claude Code `PreToolUse`: `tool_input.command` → `command`, exit 2 to deny). After a failure, `Scribe.learn(failure)` writes the scar. Client adapters are a thin layer on top of this CLI — not included.

### Meko Cloud

```bash
export MEKO_URL=https://mcp.mekodata.ai/mcp
export MEKO_TOKEN=<Meko Cloud API key>
export MEKO_DATAPACK_ID=<datapack uuid>
python -m tripwire serve --live
```

---

## Repository layout

```
tripwire/
├─ README.md                  this file
├─ demo.html                  self-contained replay of the recorded run
├─ runs/20261220-233046/      the recorded run: events, frames, state, report, ledger, Meko trace
├─ docs/
│  ├─ ARCHITECTURE.md         diagram, guard algorithm, scar format, conflict rules, measurements
│  ├─ AWARD_CRITIQUE.md       5-round self-questioning loop and what changed because of it
│  └─ screenshots/            01_handoff_block · 02_conflict_resolved · 04_collective_memory_recheck · 03_run_complete
├─ demo_repo/shop-api/        synthetic repo: RUNBOOK, ADR-0007, API conventions, migration 0042, conftest
├─ tripwire/
│  ├─ meko_client.py          MCP JSON-RPC client (local or Cloud), timed calls
│  ├─ fake_meko.py            in-memory stand-in for unit tests
│  ├─ guard.py                two-tier pre-action check → allow / warn / block + reroute, fail-open
│  ├─ scribe.py               failure → scar memory + conversation turn, dedupe
│  ├─ arbiter.py              conflict detection, resolution rules, promotion, ruling
│  ├─ orchestrator.py         scenario runner, event log, state frames, report
│  ├─ dashboard.py            Flask API, replay/live stores, standalone export
│  ├─ templates/ · static/    dashboard (no CDN, no external assets)
│  └─ __main__.py             CLI: run · serve · standalone · hook
├─ tests/                     22 unit tests + 1 live-Meko integration test
├─ scripts/screenshot.py      optional headless-Chromium screenshots (Playwright)
└─ requirements.txt · Makefile · pytest.ini
```

License: MIT for Tripwire's code. Meko is Apache-2.0 (Yugabyte); the badge belongs to its repository. `demo_repo/shop-api` is synthetic and contains no real data.
