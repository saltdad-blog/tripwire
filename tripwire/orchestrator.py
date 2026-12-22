"""Run the shop-api scenario end to end and record every state frame.

The orchestrator is deterministic about *what* happens and completely honest
about *how*: all Meko calls go through the real MekoClient when a live daemon is
configured (or FakeMeko in tests). Agent actions are scripted; their simulated
durations are labelled "simulated" everywhere.
"""
from __future__ import annotations

import copy
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .arbiter import Arbiter
from .guard import Guard, build_query
from .models import Action, Conflict, Failure, LearnResult
from .scenario import (
    ACTION_1,
    ACTION_2,
    ACTION_3,
    ACTION_4,
    AGENTS,
    FAILURE_1,
    FAILURE_2,
    KNOWLEDGE_FILES,
    PROJECT,
    REPO_DIR,
)
from .scribe import Scribe


def iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class RunRecorder:
    """Holds the event log, live state and per-event state snapshots (frames)."""

    def __init__(self, run_id: str, project: str = PROJECT):
        self.run_id = run_id
        self.project = project
        self.meko: Any = None
        self.on_frame: Any = None
        self._t0 = time.perf_counter()
        self.events: list[dict[str, Any]] = []
        self.frames: list[dict[str, Any]] = []
        self._latencies: list[float] = []
        self._block_latencies: list[float] = []
        self._metrics = {
            "guard_checks": 0,
            "blocked": 0,
            "warned": 0,
            "allowed": 0,
            "rerouted": 0,
            "scars": 0,
            "conflicts": 0,
            "resolved": 0,
            "promoted": 0,
            "artifacts": 0,
        }
        self.state: dict[str, Any] = {
            "seq": 0,
            "phase": "setup",
            "finished": False,
            "run": {
                "id": run_id,
                "project": project,
                "started_at": iso_now(),
                "meko_mode": None,
                "meko_url": None,
                "datapack_id": None,
                "datapack_name": None,
            },
            "agents": {
                a["key"]: {
                    **a,
                    "agent_id": f"{a['client']}:{project}",
                    "status": "idle",
                    "current": "",
                    "conversation_id": None,
                    "last_call_ms": None,
                    "last_meko_ms": None,
                }
                for a in AGENTS
            },
            "memories": [],
            "conflicts": [],
            "handoff": None,
            "handoffs": [],
            "trace": None,
            "context": {"knowledge": [], "conversations": [], "artifacts": [], "calls": 0},
            "metrics": {},
            "summary": None,
            "meko_trace": None,
            "events": [],
        }
        self.state["metrics"] = self.metrics_view()

    def now(self) -> float:
        return time.perf_counter() - self._t0

    def metrics_view(self, meko: Any = None) -> dict[str, Any]:
        lat = sorted(self._latencies)
        bl = sorted(self._block_latencies)
        m = dict(self._metrics)
        m["p50_guard_ms"] = round(lat[len(lat) // 2], 1) if lat else None
        m["max_guard_ms"] = round(lat[-1], 1) if lat else None
        m["first_block_ms"] = round(self._block_latencies[0], 1) if self._block_latencies else None
        m["block_p50_ms"] = round(bl[len(bl) // 2], 1) if bl else None
        m["block_max_ms"] = round(bl[-1], 1) if bl else None
        mk = meko or self.meko
        if mk is not None:
            try:
                s = mk.call_summary()
                m["mcp_calls"] = s["calls"]
                m["search_calls"] = s["search_calls"]
                m["mcp_errors"] = s["errors"]
                m["meko_search_p50_ms"] = s["search_p50_ms"]
                m["tokens_saved"] = s["tokens_saved"]
            except Exception:
                pass
        return m

    def emit(
        self,
        etype: str,
        agent: Optional[str] = None,
        title: str = "",
        detail: str = "",
        data: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        seq = len(self.events) + 1
        ev = {
            "seq": seq,
            "t": round(self.now(), 2),
            "ts": iso_now(),
            "type": etype,
            "agent": agent,
            "title": title,
            "detail": detail,
            "data": data or {},
        }
        self.events.append(ev)
        self.state["seq"] = seq
        self.state["events"] = self.events[-80:]
        if self.meko is not None:
            self.state["context"]["calls"] = len(getattr(self.meko, "calls", []))
        self.state["metrics"] = self.metrics_view()
        frame = {"seq": seq, "t": ev["t"], "state": copy.deepcopy(self.state)}
        self.frames.append(frame)
        if self.on_frame is not None:
            try:
                self.on_frame(frame)
            except Exception:
                pass
        return ev

    def save(self, out_dir: Path) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "events.json").write_text(
            json.dumps(self.events, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (out_dir / "frames.json").write_text(
            json.dumps(self.frames, ensure_ascii=False), encoding="utf-8"
        )
        (out_dir / "state.json").write_text(
            json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8"
        )


class Orchestrator:
    def __init__(
        self,
        meko: Any,
        recorder: Optional[RunRecorder] = None,
        run_id: Optional[str] = None,
        project: str = PROJECT,
        repo_dir: Path = REPO_DIR,
    ):
        self.meko = meko
        self.run_id = run_id or datetime.now().strftime("%Y%m%d-%H%M%S")
        self.project = project
        self.repo_dir = Path(repo_dir)
        self.rec = recorder or RunRecorder(self.run_id, project)
        self.rec.meko = meko
        self.guard = Guard(meko, project)
        self.scribe = Scribe(meko, project)
        self.arbiter = Arbiter(meko, project)
        self.agent_defs = {a["key"]: a for a in AGENTS}
        self.agent_ids = {a["key"]: f"{a['client']}:{project}" for a in AGENTS}
        self.convs: dict[str, str] = {}
        self.scar1: Optional[dict[str, Any]] = None
        self.scar1_res: Optional[LearnResult] = None
        self.scar1_mono: float = 0.0
        self.scar2: Optional[dict[str, Any]] = None
        self.conflicts: list[Conflict] = []
        self.ledger: dict[str, Any] = {}
        self.report_md: str = ""

    # -- helpers -----------------------------------------------------------
    def _set_agent(self, key: str, **fields: Any) -> None:
        self.rec.state["agents"][key].update(fields)

    def _record_decision(self, agent: str, d) -> None:
        m = self.rec._metrics
        m["guard_checks"] += 1
        self.rec._latencies.append(d.total_ms)
        if d.verdict == "block":
            m["blocked"] += 1
            self.rec._block_latencies.append(d.total_ms)
        elif d.verdict == "warn":
            m["warned"] += 1
        else:
            m["allowed"] += 1
        self._set_agent(agent, last_call_ms=d.total_ms, last_meko_ms=d.meko_ms)

    def _build_trace(self, agent: str, action: Action, d, outcome: str) -> dict[str, Any]:
        a = self.agent_defs[agent]
        fast = getattr(d, "path", None) == "memory"
        if fast:
            meko_label = "Meko memory_search (fast path)"
            meko_text = f"active scars · filters {{project: {self.project}}} · {d.meko_ms} ms"
        else:
            meko_label = "Meko context_search (blended)"
            meko_text = f"memory + knowledge + conversations · {d.meko_ms} ms"
        steps: list[dict[str, Any]] = [
            {"kind": "agent", "label": f"{agent} · {a['tool']}", "text": f"about to run: {action.command}", "ms": None},
            {"kind": "query", "label": "Tripwire Guard", "text": f'query("{d.query}") · filters {{project: "{self.project}"}}', "ms": None},
            {"kind": "meko", "label": meko_label, "text": meko_text, "ms": d.meko_ms},
        ]
        if d.verdict in ("block", "warn"):
            steps.append(
                {
                    "kind": "match",
                    "label": f"Matched {d.short}",
                    "text": f"{d.match_type} match · score {d.score} · source {d.source}",
                    "ms": None,
                }
            )
            steps.append(
                {
                    "kind": "verdict",
                    "label": f"Verdict: {d.verdict.upper()}",
                    "text": d.reason,
                    "ms": round(max(0.0, d.total_ms - d.meko_ms), 1),
                }
            )
            steps.append(
                {"kind": "reroute", "label": "Action rewritten before execution", "text": d.reroute or "—", "ms": None}
            )
        else:
            steps.append(
                {
                    "kind": "verdict",
                    "label": "Verdict: ALLOW",
                    "text": d.reason,
                    "ms": round(max(0.0, d.total_ms - d.meko_ms), 1),
                }
            )
        steps.append({"kind": "outcome", "label": f"Result: {outcome}", "text": "", "ms": None})
        return {
            "trace_id": f"tw-{self.run_id[-6:]}-{len(self.rec.events) + 1:02d}",
            "agent": agent,
            "agent_id": self.agent_ids[agent],
            "command": action.command,
            "verdict": d.verdict,
            "total_ms": d.total_ms,
            "meko_ms": d.meko_ms,
            "score": d.score,
            "match_type": d.match_type,
            "source": d.source,
            "memory_id": d.memory_id,
            "memory_short": d.short,
            "outcome": outcome,
            "steps": steps,
        }

    def _add_scar_state(self, short: str, res: LearnResult, failure: Failure) -> dict[str, Any]:
        st = {
            "id": res.memory_id,
            "short": short,
            "kind": "scar",
            "text": res.text,
            "command_pattern": failure.command,
            "workaround": failure.workaround,
            "root_cause": failure.root_cause,
            "severity": failure.severity,
            "verified": True,
            "evidence": failure.evidence,
            "agent": failure.agent,
            "learned_by": failure.agent,
            "scope_paths": failure.scope_paths,
            "promoted": False,
            "superseded": False,
            "created_t": round(self.rec.now(), 2),
            "meko_ms": res.meko_ms,
            "score": None,
            "error": failure.error,
        }
        self.rec.state["memories"].append(st)
        self.rec._metrics["scars"] += 1
        return st

    # -- run ---------------------------------------------------------------
    def run(self) -> RunRecorder:
        self.rec.state["run"]["meko_mode"] = getattr(self.meko, "mode", "live")
        self.rec.state["run"]["meko_url"] = getattr(self.meko, "url", "")
        self._setup()
        self._beat_migrator()
        self._beat_api_block()
        self._beat_conflict_resolve()
        self._beat_post_promotion()
        self._beat_tests_and_second_block()
        self._beat_artifacts()
        self._finish()
        return self.rec

    def _setup(self) -> None:
        rec = self.rec
        rec.state["phase"] = "setup"
        existing = os.environ.get("MEKO_DATAPACK_ID")
        if existing:
            did = existing
            name = "cloud datapack"
        else:
            name = f"tripwire-{self.project}-{self.run_id[-6:]}"
            did = self.meko.datapack_create(name)
        rec.state["run"]["datapack_id"] = did
        rec.state["run"]["datapack_name"] = name
        rec.emit(
            "datapack_created",
            title=f"Meko datapack · {name}",
            detail="one governed context for the repo: memory, knowledge, conversations, artifacts, traces",
            data={"datapack_id": did, "name": name},
        )

        convs = []
        for a in AGENTS:
            cid = self.meko.conversation_create(
                agent_id=self.agent_ids[a["key"]],
                title=f"{a['name']} · {a['task']}",
                session_id=f"tripwire-{self.run_id}-{a['key']}",
                metadata={"project": self.project, "agent_name": a["key"], "tripwire_run": self.run_id},
            )
            self.convs[a["key"]] = cid
            self._set_agent(a["key"], conversation_id=cid)
            convs.append({"agent": a["key"], "tool": a["tool"], "id": cid})
        rec.state["context"]["conversations"] = convs
        rec.emit(
            "conversations_created",
            title="3 agent sessions on one datapack",
            detail="Claude Code · Cursor · Codex → the same Meko datapack",
            data={"conversations": convs},
        )

        t0 = time.perf_counter()
        docs = []
        for fn in KNOWLEDGE_FILES:
            path = self.repo_dir / fn
            r = self.meko.knowledgebase_upload_file(
                conversation_id=self.convs["migrator"],
                agent_id=self.agent_ids["migrator"],
                path=str(path),
            )
            key = r.get("document_key")
            state = str(r.get("state") or "").lower()
            for _ in range(60):
                if state == "completed":
                    break
                time.sleep(0.25)
                st = self.meko.knowledgebase_document_status(
                    conversation_id=self.convs["migrator"],
                    agent_id=self.agent_ids["migrator"],
                    document_key=key,
                )
                state = str(st.get("state") or (st.get("document") or {}).get("status") or "").lower()
                if state == "completed":
                    break
            docs.append({"filename": fn, "document_key": key, "state": state or "completed"})
        rec.state["context"]["knowledge"] = [d["filename"] for d in docs]
        rec.emit(
            "knowledge_indexed",
            title=f"Knowledge base indexed · {len(docs)} docs",
            detail=", ".join(KNOWLEDGE_FILES),
            data={"docs": docs, "ms": round((time.perf_counter() - t0) * 1000, 1)},
        )
        # Warm the embedding / reranker path so the measured guard latency is steady-state.
        try:
            self.meko.context_search(
                conversation_id=self.convs["api"],
                agent_id=self.agent_ids["api"],
                query="warm up retrieval",
                limit=1,
                filters={"project": self.project},
            )
        except Exception:
            pass
        rec.state["phase"] = "run"

    # Beat 1: migrator hits the wall and writes SCAR-1 ----------------------
    def _beat_migrator(self) -> None:
        rec = self.rec
        a = ACTION_1
        self._set_agent("migrator", status="working", current=a["command"])
        rec.emit(
            "agent_action",
            agent="migrator",
            title=a["label"],
            detail=a["detail"],
            data={"command": a["command"], "kind": a["kind"], "paths": a["paths"]},
        )
        action = Action(
            agent="migrator", kind=a["kind"], command=a["command"], intent=a["intent"], paths=a["paths"], project=self.project
        )
        d = self.guard.check(action, self.convs["migrator"], self.agent_ids["migrator"])
        self._record_decision("migrator", d)
        trace = self._build_trace("migrator", action, d, outcome="allowed → executed")
        if d.verdict == "allow":
            rec.state["trace"] = trace
            rec.emit(
                "guard_allow",
                agent="migrator",
                title="Guard: allow",
                detail=f"no scar matches yet · context_search {d.meko_ms} ms",
                data={"decision": d.to_dict(), "trace": trace},
            )
        else:  # pragma: no cover - the scenario expects allow on a clean datapack
            rec.emit(
                "guard_block" if d.verdict == "block" else "guard_warn",
                agent="migrator",
                title=f"Guard: {d.verdict}",
                detail=d.reason,
                data={"decision": d.to_dict(), "trace": trace},
            )

        rec.emit(
            "action_result",
            agent="migrator",
            title="Failed · exit 1 · DependentObjectsStillExist",
            detail=FAILURE_1.error,
            data={
                "status": "failed",
                "exit_code": 1,
                "simulated_ms": FAILURE_1.simulated_ms,
                "error": FAILURE_1.error,
            },
        )
        self._set_agent("migrator", status="failed", current="")

        res = self.scribe.learn(FAILURE_1, self.convs["migrator"], self.agent_ids["migrator"], short="SCAR-1")
        self.guard.labels[res.memory_id] = "SCAR-1"
        self.scar1 = self._add_scar_state("SCAR-1", res, FAILURE_1)
        self.scar1_res = res
        self.scar1_mono = time.perf_counter()
        rec.emit(
            "scar_added",
            agent="migrator",
            title="SCAR-1 written to shared memory",
            detail=f"memory_add {res.meko_ms} ms · + conversation turn {res.turn_meko_ms} ms · DO NOT `{FAILURE_1.command}`",
            data={"scar": self.scar1, "learn": res.to_dict()},
        )

        # Inspect for contradictions right away (the stale runbook).
        conflicts = self.arbiter.inspect(
            res, FAILURE_1, self.convs["migrator"], self.agent_ids["migrator"], short="SCAR-1"
        )
        self.conflicts = conflicts
        for c in conflicts:
            rec.state["conflicts"].append(c.to_dict())
            rec._metrics["conflicts"] += 1
            rec.emit(
                "conflict_detected",
                title=c.title,
                detail=(
                    f"{c.claim_a.get('label')} says: “{c.claim_a.get('text', '')[:120]}” — "
                    f"SCAR-1 says that command fails right now"
                ),
                data={"conflict": c.to_dict()},
            )

    # Beat 2: api is about to run the same command -> BLOCKED in <100 ms ----
    def _beat_api_block(self) -> None:
        rec = self.rec
        a = ACTION_2
        self._set_agent("api", status="working", current=a["command"])
        rec.emit(
            "agent_action",
            agent="api",
            title=a["label"],
            detail=a["detail"],
            data={"command": a["command"], "kind": a["kind"], "paths": a["paths"]},
        )
        action = Action(
            agent="api", kind=a["kind"], command=a["command"], intent=a["intent"], paths=a["paths"], project=self.project
        )
        d = self.guard.check(action, self.convs["api"], self.agent_ids["api"])
        self._record_decision("api", d)
        if d.verdict != "block":  # pragma: no cover - guard should match SCAR-1 by command
            trace = self._build_trace("api", action, d, outcome="allowed → executed")
            rec.emit("guard_allow", agent="api", title="Guard: allow", detail=d.reason, data={"decision": d.to_dict(), "trace": trace})
            return

        learned_ago_ms = max(0.0, (time.perf_counter() - self.scar1_mono) * 1000.0)
        trace = self._build_trace("api", action, d, outcome="rerouted → passed")
        handoff = {
            "seq": len(rec.events) + 1,
            "from": self.scar1["agent"],
            "to": "api",
            "from_tool": self.agent_defs[self.scar1["agent"]]["tool"],
            "to_tool": self.agent_defs["api"]["tool"],
            "command": a["command"],
            "reroute": d.reroute,
            "blocked_ms": d.total_ms,
            "meko_ms": d.meko_ms,
            "learned_ago_ms": round(learned_ago_ms, 1),
            "scar_id": self.scar1["id"],
            "scar_short": self.scar1["short"],
            "score": d.score,
            "match_type": d.match_type,
            "headline": f"Two agents picked `{a['command']}`. One failed. One was stopped.",
            "counterfactual_ms": FAILURE_1.simulated_ms,
            "counterfactual_text": "without the gate: api hits the same DependentObjectsStillExist, ~2.4 s later",
        }
        rec.state["handoffs"].append(handoff)
        rec.state["handoff"] = handoff
        rec.state["trace"] = trace
        rec._metrics["rerouted"] += 1
        self._set_agent("api", status="rerouted", current=d.reroute or "")
        rec.emit(
            "guard_block",
            agent="api",
            title=f"Blocked: `{a['command']}`",
            detail=(
                f"{d.short} matched ({d.match_type} · score {d.score}) · {d.total_ms} ms · "
                f"learned by {self.scar1['agent']} {learned_ago_ms:.0f} ms earlier"
            ),
            data={
                "decision": d.to_dict(),
                "scar": self.scar1,
                "learned_ago_ms": round(learned_ago_ms, 1),
                "trace": trace,
                "handoff": handoff,
                "hero": True,
            },
        )
        rec.emit(
            "agent_reroute",
            agent="api",
            title="Action rewritten before execution",
            detail=d.reroute or "",
            data={"reroute": d.reroute, "original": a["command"]},
        )
        rec.emit(
            "action_result",
            agent="api",
            title="Passed · migration 0042 applied",
            detail="orders.total → subtotal renamed, discount_code added, v_order_totals recreated (simulated 2.1 s)",
            data={"status": "passed", "simulated_ms": 2100},
        )
        self._set_agent("api", status="pass", current="")

    # Beat 3: resolve the runbook conflict and promote the scar -------------
    def _beat_conflict_resolve(self) -> None:
        rec = self.rec
        for c in self.conflicts:
            resolved = self.arbiter.resolve(
                c,
                self.scar1_res,
                FAILURE_1,
                self.convs["migrator"],
                self.agent_ids["migrator"],
                short=self.scar1["short"],
            )
            rec.state["conflicts"] = [
                resolved.to_dict() if x.get("id") == resolved.id else x for x in rec.state["conflicts"]
            ]
            if resolved.status == "resolved":
                rec._metrics["resolved"] += 1
            rec.emit(
                "conflict_resolved",
                title=f"{resolved.claim_b.get('label')} wins: {resolved.rule}",
                detail=resolved.resolution,
                data={"conflict": resolved.to_dict()},
            )
            if resolved.promoted and self.scar1 is not None:
                rec._metrics["promoted"] += 1
                self.scar1["promoted"] = True
                rec.emit(
                    "memory_promoted",
                    agent=self.scar1["agent"],
                    title=f"{self.scar1['short']} promoted to collective memory",
                    detail="now part of shared knowledge every agent searches · memory_promote + ruling memory",
                    data={
                        "memory_id": self.scar1["id"],
                        "short": self.scar1["short"],
                        "ruling_memory_id": resolved.ruling_memory_id,
                    },
                )

    # Beat 3b: a fresh session asks again - promotion did not weaken the rule ---
    def _beat_post_promotion(self) -> None:
        rec = self.rec
        probe_guard = Guard(self.meko, self.project)  # no local labels: reads Meko only
        action = Action(
            agent="api",
            kind="bash",
            command=ACTION_2["command"],
            intent="fresh session: is it still safe to run the migration?",
            paths=["db/migrations"],
            project=self.project,
        )
        d = probe_guard.check(action, self.convs["api"], self.agent_ids["api"])
        rec._metrics["recheck_ms"] = d.total_ms
        rec._metrics["recheck_verdict"] = d.verdict
        rec._metrics["recheck_source"] = d.source or ""
        trace = self._build_trace("api", action, d, outcome="collective memory still blocks")
        if d.verdict == "block":
            title = "Fresh check after promotion: still blocked from collective memory"
            detail = (
                f"{d.short} left the memory index when it was promoted; the blended context_search "
                f"found it in the knowledge base · {d.total_ms} ms · source {d.source}"
            )
        else:  # pragma: no cover - proves a broken promotion would be visible
            title = "Fresh check after promotion: NOT blocked"
            detail = d.reason
        rec.emit(
            "post_promotion_check",
            agent="api",
            title=title,
            detail=detail,
            data={"decision": d.to_dict(), "trace": trace, "fresh_session": True},
        )

    # Beat 4: tests hits the shared-DB deadlock; api is blocked & rerouted --
    def _beat_tests_and_second_block(self) -> None:
        rec = self.rec
        a = ACTION_3
        self._set_agent("tests", status="working", current=a["command"])
        rec.emit(
            "agent_action",
            agent="tests",
            title=a["label"],
            detail=a["detail"],
            data={"command": a["command"], "kind": a["kind"], "paths": a["paths"]},
        )
        action = Action(
            agent="tests", kind=a["kind"], command=a["command"], intent=a["intent"], paths=a["paths"], project=self.project
        )
        d = self.guard.check(action, self.convs["tests"], self.agent_ids["tests"])
        self._record_decision("tests", d)
        if d.verdict == "allow":
            rec.emit(
                "guard_allow",
                agent="tests",
                title="Guard: allow",
                detail=f"no scar for this command yet · context_search {d.meko_ms} ms",
                data={"decision": d.to_dict(), "trace": self._build_trace("tests", action, d, outcome="allowed → executed")},
            )
        else:  # pragma: no cover
            rec.emit("guard_block", agent="tests", title=f"Blocked: `{a['command']}`", detail=d.reason, data={"decision": d.to_dict()})

        rec.emit(
            "action_result",
            agent="tests",
            title="Failed · exit 1 · DeadlockDetected",
            detail=FAILURE_2.error,
            data={"status": "failed", "exit_code": 1, "simulated_ms": FAILURE_2.simulated_ms, "error": FAILURE_2.error},
        )
        self._set_agent("tests", status="failed", current="")

        res2 = self.scribe.learn(FAILURE_2, self.convs["tests"], self.agent_ids["tests"], short="SCAR-2")
        self.guard.labels[res2.memory_id] = "SCAR-2"
        self.scar2 = self._add_scar_state("SCAR-2", res2, FAILURE_2)
        rec.emit(
            "scar_added",
            agent="tests",
            title="SCAR-2 written to shared memory",
            detail=f"memory_add {res2.meko_ms} ms · + conversation turn {res2.turn_meko_ms} ms · DO NOT `{FAILURE_2.command}` on the shared TEST_DB",
            data={"scar": self.scar2, "learn": res2.to_dict()},
        )
        # No stale doc mentions this command, so no conflict is expected.
        self.arbiter.inspect(res2, FAILURE_2, self.convs["tests"], self.agent_ids["tests"], short="SCAR-2")

        a4 = ACTION_4
        self._set_agent("api", status="working", current=a4["command"])
        rec.emit(
            "agent_action",
            agent="api",
            title=a4["label"],
            detail=a4["detail"],
            data={"command": a4["command"], "kind": a4["kind"], "paths": a4["paths"]},
        )
        action4 = Action(
            agent="api", kind=a4["kind"], command=a4["command"], intent=a4["intent"], paths=a4["paths"], project=self.project
        )
        d4 = self.guard.check(action4, self.convs["api"], self.agent_ids["api"])
        self._record_decision("api", d4)
        if d4.verdict != "block":  # pragma: no cover
            rec.emit("guard_allow", agent="api", title="Guard: allow", detail=d4.reason, data={"decision": d4.to_dict()})
            return

        scar2_t = rec.state["memories"][-1]["created_t"]
        learned_ago_ms = max(0.0, (rec.now() - scar2_t) * 1000.0)
        trace4 = self._build_trace("api", action4, d4, outcome="rerouted → passed")
        handoff2 = {
            "seq": len(rec.events) + 1,
            "from": "tests",
            "to": "api",
            "from_tool": self.agent_defs["tests"]["tool"],
            "to_tool": self.agent_defs["api"]["tool"],
            "command": a4["command"],
            "reroute": d4.reroute,
            "blocked_ms": d4.total_ms,
            "meko_ms": d4.meko_ms,
            "learned_ago_ms": round(learned_ago_ms, 1),
            "scar_id": self.scar2["id"],
            "scar_short": self.scar2["short"],
            "score": d4.score,
            "match_type": d4.match_type,
            "headline": "Two agents ran the orders suite. One deadlocked. One was rerouted to its own test DB.",
            "counterfactual_ms": FAILURE_2.simulated_ms,
            "counterfactual_text": "without the gate: api deadlocks on the shared fixture ~41 s in",
        }
        rec.state["handoffs"].append(handoff2)
        rec.state["handoff"] = handoff2
        rec.state["trace"] = trace4
        rec._metrics["rerouted"] += 1
        self._set_agent("api", status="rerouted", current=d4.reroute or "")
        rec.emit(
            "guard_block",
            agent="api",
            title=f"Blocked: `{a4['command']}`",
            detail=(
                f"{d4.short} matched ({d4.match_type} · score {d4.score}) · {d4.total_ms} ms · "
                f"learned by tests {learned_ago_ms:.0f} ms earlier"
            ),
            data={
                "decision": d4.to_dict(),
                "scar": self.scar2,
                "learned_ago_ms": round(learned_ago_ms, 1),
                "trace": trace4,
                "handoff": handoff2,
                "hero": False,
            },
        )
        rec.emit(
            "agent_reroute",
            agent="api",
            title="Action rewritten before execution",
            detail=d4.reroute or "",
            data={"reroute": d4.reroute, "original": a4["command"]},
        )
        rec.emit(
            "action_result",
            agent="api",
            title="Passed · 3 tests passed in 1.8 s",
            detail="isolated TEST_DB=shop_test_api · fixtures no longer collide with tests agent (simulated 1.8 s)",
            data={"status": "passed", "simulated_ms": 1800},
        )
        self._set_agent("api", status="pass", current="")

    # Beat 5: artifacts + summary ------------------------------------------
    def _beat_artifacts(self) -> None:
        rec = self.rec
        ledger = {
            "project": self.project,
            "run_id": self.run_id,
            "generated_at": iso_now(),
            "scars": [
                {
                    "id": m["id"],
                    "label": m["short"],
                    "command_pattern": m["command_pattern"],
                    "severity": m["severity"],
                    "workaround": m["workaround"],
                    "evidence": m["evidence"],
                    "learned_by": m["learned_by"],
                    "promoted": m["promoted"],
                    "text": m["text"],
                }
                for m in rec.state["memories"]
            ],
            "conflicts": rec.state["conflicts"],
            "handoffs": rec.state["handoffs"],
        }
        self.ledger = ledger
        self.report_md = _render_report(self.rec, ledger)
        a1 = self.meko.artifact_put(
            self.convs["migrator"],
            self.agent_ids["migrator"],
            "scar_ledger.json",
            json.dumps(ledger, ensure_ascii=False, indent=2).encode("utf-8"),
            "application/json",
        )
        a2 = self.meko.artifact_put(
            self.convs["migrator"],
            self.agent_ids["migrator"],
            "run_report.md",
            self.report_md.encode("utf-8"),
            "text/markdown",
        )
        rec.state["context"]["artifacts"] = [a1["filename"], a2["filename"]]
        rec._metrics["artifacts"] += 2
        rec.emit(
            "artifact_saved",
            title="Artifacts saved to Meko · scar_ledger.json + run_report.md",
            detail="signed off the run: every scar, conflict, handoff and metric in one datapack",
            data={"artifacts": [a1, a2]},
        )

    def _finish(self) -> None:
        rec = self.rec
        summary = self.meko.call_summary()
        mko_trace: dict[str, Any] = {"summary": summary}
        try:
            usage = self.meko.datapack_usage()
            recent = ((usage or {}).get("data") or {}).get("recent") or []
            mko_trace["recent"] = recent[-25:]
            mko_trace["usage_calls"] = ((usage or {}).get("data") or {}).get("calls")
            mko_trace["usage_errors"] = ((usage or {}).get("data") or {}).get("errors")
        except Exception as exc:
            mko_trace["usage_error"] = str(exc)
        rec.state["meko_trace"] = mko_trace
        rec.state["metrics"] = rec.metrics_view(self.meko)
        rec.state["summary"] = rec.state["metrics"]
        rec.state["phase"] = "done"
        rec.state["finished"] = True
        m = rec.state["metrics"]
        rec.emit(
            "summary",
            title="Run complete",
            detail=(
                f"{m.get('blocked', 0)} blocked · {m.get('rerouted', 0)} rerouted · {m.get('scars', 0)} scars · "
                f"{m.get('resolved', 0)} conflict resolved · first block in {m.get('first_block_ms', '—')} ms · "
                f"promotion re-check {m.get('recheck_ms', '—')} ms · {m.get('tokens_saved', 0)} Meko-est. tokens saved"
            ),
            data={"metrics": m, "meko": summary},
        )


def _render_report(rec: RunRecorder, ledger: dict[str, Any]) -> str:
    m = rec.state["metrics"]
    lines = [
        f"# Tripwire run report — {rec.state['run']['project']}",
        "",
        f"- run: `{rec.run_id}`",
        f"- datapack: `{rec.state['run']['datapack_name']}` (`{rec.state['run']['datapack_id']}`)",
        f"- agents: " + ", ".join(f"{a['name']} ({a['tool']})" for a in AGENTS),
        "",
        "## What happened",
        "",
        "| metric | value |",
        "| --- | --- |",
        f"| guard checks | {m.get('guard_checks')} |",
        f"| blocked + rerouted | {m.get('blocked')} / {m.get('rerouted')} |",
        f"| scars written | {m.get('scars')} |",
        f"| conflicts resolved | {m.get('resolved')} |",
        f"| memories promoted | {m.get('promoted')} |",
        f"| first block latency | {m.get('first_block_ms')} ms |",
        f"| Meko context_search p50 | {m.get('meko_search_p50_ms')} ms |",
        f"| MCP calls (before artifact writes) | {m.get('mcp_calls')} |",
        f"| Meko-estimated tokens saved | {m.get('tokens_saved')} |",
        "",
        "## Scars",
        "",
    ]
    for s in ledger["scars"]:
        lines += [
            f"### {s['label']} — `{s['command_pattern']}`",
            "",
            "```",
            s["text"],
            "```",
            "",
            f"- learned by: {s['learned_by']} · evidence: {s['evidence']} · promoted: {s['promoted']}",
            "",
        ]
    lines += ["## Conflicts", ""]
    for c in ledger["conflicts"]:
        lines += [
            f"- **{c['title']}** — {c['status']}",
            f"  - rule: {c['rule']}",
            f"  - resolution: {c['resolution']}",
        ]
    lines += ["", "## Handoffs", ""]
    for h in ledger["handoffs"]:
        lines += [
            f"- {h['from']} → {h['to']}: `{h['command']}` blocked in {h['blocked_ms']} ms "
            f"(scar learned {h['learned_ago_ms']} ms earlier) → `{h['reroute']}`"
        ]
    lines += ["", "_Agent actions are scripted; every Meko call above is real._", ""]
    return "\n".join(lines)
