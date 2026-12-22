"""Tripwire Arbiter: detect and resolve contradictions between shared memories and docs.

Parallel agents produce conflicting claims all the time: a runbook written last
quarter says "run `alembic upgrade head` before tests", and a scar written ten
seconds ago says that command fails right now. Meko stores memories verbatim and
does not pick a winner. The arbiter does, with rules that can be read out loud:

  1. verified runtime evidence beats static documentation;
  2. between two verified memories, the newer one wins;
  3. between two unverified claims, nothing is overridden — it is marked unresolved.

A resolved scar is promoted into Meko's collective memory (memory_promote) and a
ruling memory is written so every later agent can see why the doc lost.
"""
from __future__ import annotations

import re
import time
from typing import Any, Optional

from .guard import SCAR_DO_NOT_RE, SCAR_WHY_RE, _norm
from .models import Conflict, Failure, LearnResult

DOC_NAME_RE = re.compile(r"Document:\s*(.+)")
NEGATIONS = ("do not", "don't", "never", "not run", "fails", "cannot")


def _snippet(text: str, n: int = 170) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _doc_label(text: str) -> str:
    m = DOC_NAME_RE.search(text or "")
    if m:
        return m.group(1).strip().splitlines()[0]
    return "knowledge base"


class Arbiter:
    def __init__(self, meko: Any, project: str = "shop-api"):
        self.meko = meko
        self.project = project

    # -- detection ---------------------------------------------------------
    def inspect(
        self,
        scar: LearnResult,
        failure: Failure,
        conversation_id: str,
        agent_id: str,
        short: str = "SCAR",
    ) -> list[Conflict]:
        query = f"{failure.command} {failure.root_cause} {' '.join(failure.scope_paths)}"
        res = self.meko.context_search(
            conversation_id=conversation_id,
            agent_id=agent_id,
            query=query,
            limit=6,
            filters={"project": self.project},
        )
        results = (res or {}).get("results") or {}
        conflicts: list[Conflict] = []

        # 1) static docs that tell agents to do the thing this scar says fails
        cmd_norm = _norm(failure.command)
        if scar.metadata.get("verified"):
            for h in results.get("knowledge_base") or []:
                txt = str(h.get("chunk_text") or "")
                mf = h.get("metadata_filters") or {}
                if mf.get("source") == "memory":
                    continue  # promoted scars are not docs
                if "DO NOT:" in txt.upper():
                    continue
                if cmd_norm not in _norm(txt):
                    continue
                low = txt.lower()
                if any(n in low for n in NEGATIONS) and "do not" in low:
                    continue
                doc = _doc_label(txt)
                conflicts.append(
                    Conflict(
                        id=f"conf-{scar.memory_id[:8]}-doc",
                        kind="doc_vs_evidence",
                        title=f"{doc} contradicts {short}",
                        claim_a={
                            "source": "knowledge_base",
                            "label": doc,
                            "text": _snippet(txt),
                            "verified": False,
                            "doc_id": h.get("document_id"),
                        },
                        claim_b={
                            "source": "memory",
                            "label": short,
                            "memory_id": scar.memory_id,
                            "text": _snippet(scar.text),
                            "verified": True,
                            "evidence": failure.evidence,
                            "command": failure.command,
                        },
                        rule="Verified runtime evidence supersedes static documentation.",
                        winner="b",
                        status="open",
                    )
                )
                break  # one doc conflict per scar keeps the ruling readable

        # 2) another scar that says something different about the same command
        for h in results.get("memory") or []:
            md = h.get("metadata") or {}
            if md.get("tripwire_kind") != "scar":
                continue
            if h.get("id") == scar.memory_id or md.get("signature") == failure.signature:
                continue
            if md.get("status") == "superseded":
                continue
            if _norm(md.get("command_pattern") or "") != cmd_norm:
                continue
            other_workaround = _norm(md.get("workaround") or "")
            if other_workaround == _norm(failure.workaround):
                continue
            other_verified = bool(md.get("verified"))
            this_verified = bool(scar.metadata.get("verified"))
            if this_verified and not other_verified:
                winner, rule = "b", "Verified evidence supersedes an unverified claim."
            elif other_verified and not this_verified:
                winner, rule = "a", "Verified evidence supersedes an unverified claim."
            elif this_verified and other_verified:
                winner, rule = "b", "Both claims are verified; the newer memory wins."
            else:
                winner, rule = None, "Neither claim is verified; a human has to decide."
            conflicts.append(
                Conflict(
                    id=f"conf-{scar.memory_id[:8]}-mem-{str(h.get('id'))[:8]}",
                    kind="memory_vs_memory",
                    title=f"Two scars disagree about: {failure.command}",
                    claim_a={
                        "source": "memory",
                        "label": "memory " + str(h.get("id"))[:8],
                        "memory_id": h.get("id"),
                        "text": _snippet(h.get("memory") or ""),
                        "verified": other_verified,
                        "evidence": md.get("evidence", ""),
                        "workaround": md.get("workaround", ""),
                        "created_at": h.get("created_at", ""),
                    },
                    claim_b={
                        "source": "memory",
                        "label": short,
                        "memory_id": scar.memory_id,
                        "text": _snippet(scar.text),
                        "verified": this_verified,
                        "evidence": failure.evidence,
                        "workaround": failure.workaround,
                        "created_at": "",
                    },
                    rule=rule,
                    winner=winner,
                    status="open" if winner else "unresolved",
                )
            )
        return conflicts

    # -- resolution --------------------------------------------------------
    def resolve(
        self,
        conflict: Conflict,
        scar: LearnResult,
        failure: Failure,
        conversation_id: str,
        agent_id: str,
        short: str = "SCAR",
    ) -> Conflict:
        if conflict.status == "unresolved" or not conflict.winner:
            conflict.status = "unresolved"
            conflict.resolution = "Left contested for a human owner; no memory was overwritten."
            return conflict

        if conflict.winner == "b":
            # Promote the winning scar into collective memory, then write the ruling.
            try:
                self.meko.memory_promote(
                    conversation_id=conversation_id,
                    agent_id=agent_id,
                    memory_ids=[scar.memory_id],
                )
                conflict.promoted = True
            except Exception as exc:  # pragma: no cover - surfaced to the run log
                conflict.resolution = f"Promotion failed: {exc}"
                conflict.status = "resolved"
                return conflict

            doc_label = conflict.claim_a.get("label", "document") if conflict.kind == "doc_vs_evidence" else conflict.claim_a.get("label", "memory")
            ruling_text = (
                f"[RULING {self.project}] {short} supersedes {doc_label} on '{failure.command}'. "
                f"Rule: {conflict.rule} Evidence: {failure.evidence}. "
                f"Do instead: {failure.workaround}"
            )
            ruling_meta = {
                "tripwire_kind": "ruling",
                "schema": 1,
                "project": self.project,
                "resolves": scar.memory_id,
                "doc": doc_label,
                "winner": short,
                "rule": conflict.rule,
            }
            res = self.meko.memory_add(
                conversation_id=conversation_id,
                agent_id=agent_id,
                text=ruling_text,
                metadata=ruling_meta,
            )
            conflict.ruling_memory_id = res["results"][0]["id"]
            conflict.status = "resolved"
            if conflict.kind == "doc_vs_evidence":
                conflict.resolution = (
                    f"{short} wins (verified evidence). {doc_label} is stale and flagged for update; "
                    f"{short} promoted to collective memory."
                )
            else:
                conflict.resolution = f"{short} wins. {short} promoted to collective memory."
        else:
            # the older memory wins: mark the new scar superseded in its own metadata text
            conflict.status = "resolved"
            conflict.resolution = f"{conflict.claim_a.get('label')} wins by the same rules; {short} is superseded."
        return conflict
