"""Tripwire Scribe: turn a failed action into one durable, retrievable scar in Meko.

A scar is a memory written word-for-word with structured metadata, so the guard can
match it deterministically (command_pattern) or semantically (scope + embedding score).
The same failure class is never written twice: the scribe checks shared memory first.
The failure turn is also recorded as a Meko conversation turn (input / output /
reasoning / plan) so the decision trace stays attached to the agent that learned it.
"""
from __future__ import annotations

import re
import time
from typing import Any, Optional

from .guard import SCAR_DO_NOT_RE, SCAR_WHY_RE, _norm
from .models import Failure, LearnResult


def scar_text(failure: Failure, short: Optional[str] = None) -> str:
    command = " ".join(failure.command.split())
    scope = ", ".join(failure.scope_paths) if failure.scope_paths else failure.project
    head = f"[SCAR {failure.project} · {short}]" if short else f"[SCAR {failure.project}]"
    return (
        f"{head} DO NOT: {command}\n"
        f"WHY: {' '.join(failure.root_cause.split())}\n"
        f"DO INSTEAD: {' '.join(failure.workaround.split())}\n"
        f"SCOPE: {scope} | SEVERITY: {failure.severity} | VERIFIED: {failure.evidence} | LEARNED BY: {failure.agent}"
    )


def scar_metadata(failure: Failure) -> dict[str, Any]:
    return {
        "tripwire_kind": "scar",
        "schema": 1,
        "project": failure.project,
        "signature": failure.signature,
        "command_pattern": " ".join(failure.command.split()),
        "scope_paths": failure.scope_paths,
        "severity": failure.severity,
        "verified": bool(failure.evidence),
        "evidence": failure.evidence,
        "workaround": failure.workaround,
        "agent_name": failure.agent,
        "status": "active",
        "error": failure.error,
        "exit_code": failure.exit_code,
    }


class Scribe:
    def __init__(self, meko: Any, project: str = "shop-api"):
        self.meko = meko
        self.project = project

    def _find_duplicate(self, failure: Failure, conversation_id: str, agent_id: str) -> Optional[tuple[str, str]]:
        """Return (memory_id, created_at) if this failure class is already active in Meko."""
        query = f"{failure.command} {failure.root_cause} {failure.signature}"
        res = self.meko.context_search(
            conversation_id=conversation_id,
            agent_id=agent_id,
            query=query,
            limit=5,
            filters={"project": self.project},
        )
        results = (res or {}).get("results") or {}
        for h in results.get("memory") or []:
            md = h.get("metadata") or {}
            if md.get("tripwire_kind") != "scar":
                continue
            if md.get("status") == "superseded":
                continue
            if md.get("signature") == failure.signature:
                return str(h.get("id")), str(h.get("created_at") or "")
        # Promoted scars live in the knowledge base only; compare the canonical text.
        for h in results.get("knowledge_base") or []:
            txt = str(h.get("chunk_text") or "")
            mf = h.get("metadata_filters") or {}
            if mf.get("source") != "memory":
                continue
            m1, m2 = SCAR_DO_NOT_RE.search(txt), SCAR_WHY_RE.search(txt)
            if (
                m1
                and m2
                and _norm(m1.group(1)) == _norm(failure.command)
                and _norm(m2.group(1)) == _norm(failure.root_cause)
            ):
                return str(mf.get("memory_id") or ""), ""
        return None

    def learn(
        self,
        failure: Failure,
        conversation_id: str,
        agent_id: str,
        short: Optional[str] = None,
    ) -> LearnResult:
        t0 = time.perf_counter()
        dup = self._find_duplicate(failure, conversation_id, agent_id)
        if dup:
            memory_id, created_at = dup
            return LearnResult(
                memory_id=memory_id,
                deduplicated=True,
                text=f"Already recorded for signature {failure.signature}",
                signature=failure.signature,
                short=short or "",
                created_at=created_at,
                meko_ms=round((time.perf_counter() - t0) * 1000, 1),
                metadata={},
            )

        text = scar_text(failure, short)
        metadata = scar_metadata(failure)
        t_add = time.perf_counter()
        res = self.meko.memory_add(
            conversation_id=conversation_id,
            agent_id=agent_id,
            text=text,
            metadata=metadata,
        )
        add_ms = (time.perf_counter() - t_add) * 1000
        memory_id = res["results"][0]["id"]

        # Record the failure turn after the memory_add, so Meko attributes the memory
        # to this turn (docs/api.md "Which memories a turn produced").
        t_turn = time.perf_counter()
        turn = self.meko.conversation_add_message(
            conversation_id=conversation_id,
            agent_id=agent_id,
            input=f"{failure.intent or failure.command} (run: {failure.command})",
            output=(
                f"FAILED exit {failure.exit_code}: {failure.error}. "
                f"Recorded a shared scar: do not run '{failure.command}'; use: {failure.workaround}"
            ),
            reasoning=f"{failure.root_cause} Workaround: {failure.workaround}",
            plan=[
                f"Run: {failure.command}",
                f"Capture exit {failure.exit_code} and the error line",
                "Write the constraint and workaround to shared memory (Meko memory_add)",
            ],
            seed=f"scar:{failure.signature}",
            metadata={"tripwire_kind": "failure_turn", "signature": failure.signature},
        )
        turn_ms = (time.perf_counter() - t_turn) * 1000

        return LearnResult(
            memory_id=memory_id,
            deduplicated=False,
            text=text,
            signature=failure.signature,
            short=short or "",
            created_at="",
            meko_ms=round(add_ms, 1),
            metadata=metadata,
            turn_id=turn.get("message_id"),
            turn_meko_ms=round(turn_ms, 1),
        )
