"""Tripwire Guard: pre-action check against Meko's shared memory.

Before an agent runs a command, the guard asks Meko one question:
"has any agent already hit a wall on this?" — with a single context_search that
blends memory (scars), the knowledge base (promoted scars + docs) and past
conversations. If an active blocker scar matches, the action is blocked and
rewritten to the recorded workaround.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Optional

from .models import Action, Decision

SEMANTIC_THRESHOLD = 0.55

SCAR_DO_NOT_RE = re.compile(r"DO NOT:\s*(.+?)\s*(?:\n|$)", re.I)
SCAR_DO_INSTEAD_RE = re.compile(r"DO INSTEAD:\s*(.+?)\s*(?:\n|$)", re.I)
SCAR_WHY_RE = re.compile(r"WHY:\s*(.+?)\s*(?:\n|$)", re.I)
SCAR_SEVERITY_RE = re.compile(r"SEVERITY:\s*([A-Za-z]+)")
SCAR_LEARNED_RE = re.compile(r"LEARNED BY:\s*(.+?)\s*(?:\||\n|$)", re.I)
SCAR_SCOPE_RE = re.compile(r"SCOPE:\s*(.+?)\s*\|", re.I)
SCAR_LABEL_RE = re.compile(r"\[SCAR [^\]]*?(SCAR-\d+)\]")

SEVERITY_RANK = {"blocker": 2, "warn": 1}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def build_query(action: Action) -> str:
    parts = [action.kind, action.command, action.intent, " ".join(action.paths)]
    return re.sub(r"\s+", " ", " ".join(p for p in parts if p)).strip()[:300]


def _scope_match(scope_paths: Any, action: Action) -> bool:
    if not scope_paths:
        return False
    if isinstance(scope_paths, str):
        scope_paths = [s.strip() for s in scope_paths.split(",") if s.strip()]
    hay = " ".join([action.command, action.intent, " ".join(action.paths)]).lower()
    for s in scope_paths:
        s = str(s).lower().strip().strip("/")
        if not s:
            continue
        if any(p.lower().startswith(s) or s in p.lower() for p in action.paths):
            return True
        if s in hay:
            return True
        tail = s.split("/")[-1]
        if len(tail) >= 4 and tail in hay:
            return True
    return False


@dataclass
class _Candidate:
    source: str
    match_type: str
    score: float
    severity: str
    memory_id: Optional[str]
    text: str
    workaround: Optional[str]
    learned_by: Optional[str]
    evidence: str
    why: str
    pattern: str
    created_at: str
    label_hint: Optional[str] = None


class Guard:
    def __init__(self, meko: Any, project: str = "shop-api", semantic_threshold: float = SEMANTIC_THRESHOLD):
        self.meko = meko
        self.project = project
        self.semantic_threshold = semantic_threshold
        # memory_id -> human label ("SCAR-1"); filled in by the orchestrator.
        self.labels: dict[str, str] = {}

    # -- candidate extraction ---------------------------------------------
    def _from_memory(self, hit: dict[str, Any], action: Action) -> Optional[_Candidate]:
        md = hit.get("metadata") or {}
        kind = md.get("tripwire_kind")
        if kind not in ("scar", "rule"):
            return None
        if md.get("status") == "superseded":
            return None
        if md.get("project") and md.get("project") != action.project:
            return None
        pattern = str(md.get("command_pattern") or "")
        score = float(hit.get("score") or 0.0)
        text = hit.get("memory") or ""
        cmd_match = bool(pattern) and _norm(pattern) in _norm(action.command)
        if not cmd_match:
            if score < self.semantic_threshold or not _scope_match(md.get("scope_paths"), action):
                return None
        if cmd_match and score < 0.20:
            # Meko's cosine floor is 0.2 for memory_search; a direct command match
            # is deterministic anyway. Keep the reported score honest.
            pass
        return _Candidate(
            source="memory",
            match_type="command" if cmd_match else "semantic",
            score=round(score, 4),
            severity=str(md.get("severity") or "blocker").lower(),
            memory_id=hit.get("id"),
            text=text,
            workaround=md.get("workaround"),
            learned_by=md.get("agent_name") or hit.get("agent_id"),
            evidence=str(md.get("evidence") or ""),
            why=str(md.get("root_cause") or _first_why(text)),
            pattern=pattern,
            created_at=str(hit.get("created_at") or ""),
        )

    def _from_knowledge(self, hit: dict[str, Any], action: Action) -> Optional[_Candidate]:
        text = str(hit.get("chunk_text") or "")
        if "DO NOT:" not in text.upper():
            return None
        mf = hit.get("metadata_filters") or {}
        if "SCAR" not in text.upper() and mf.get("source") != "memory":
            return None
        m = SCAR_DO_NOT_RE.search(text)
        if not m:
            return None
        pattern = m.group(1).strip().rstrip(".")
        score = _kb_score(hit)
        cmd_match = bool(pattern) and _norm(pattern) in _norm(action.command)
        scope_paths = []
        sm = SCAR_SCOPE_RE.search(text)
        if sm:
            scope_paths = [s.strip() for s in sm.group(1).split(",") if s.strip()]
        if not cmd_match:
            if score < self.semantic_threshold or not _scope_match(scope_paths, action):
                return None
        sev_m = SCAR_SEVERITY_RE.search(text)
        wi_m = SCAR_DO_INSTEAD_RE.search(text)
        why_m = SCAR_WHY_RE.search(text)
        lb_m = SCAR_LEARNED_RE.search(text)
        lbl_m = SCAR_LABEL_RE.search(text)
        is_promoted = mf.get("source") == "memory"
        return _Candidate(
            source="knowledge_base",
            match_type="command" if cmd_match else "semantic",
            score=round(score, 4),
            severity=(sev_m.group(1).lower() if sev_m else "blocker"),
            memory_id=mf.get("memory_id") if is_promoted else None,
            text=text,
            workaround=(wi_m.group(1).strip() if wi_m else None),
            learned_by=(lb_m.group(1).strip() if lb_m else mf.get("agent_id")),
            evidence=("promoted to collective memory" if is_promoted else ""),
            why=(why_m.group(1).strip() if why_m else ""),
            pattern=pattern,
            created_at="",
            label_hint=(lbl_m.group(1) if lbl_m else None),
        )

    # -- public API --------------------------------------------------------
    def check(self, action: Action, conversation_id: str, agent_id: str) -> Decision:
        """Decide allow / warn / block before the agent runs `action`.

        Two-tier lookup keeps the pre-action path inside a 100 ms budget:
          1. fast path  - memory_search (active scars) ~25 ms locally;
          2. blended    - context_search across memory + knowledge base + conversations,
                          only when memory has no answer. The knowledge base reranker
                          costs ~150 ms on local Meko, and promoted collective-memory
                          scars live there, so the blended path still catches them.
        """
        query = build_query(action)
        t0 = time.perf_counter()
        try:
            res = self.meko.memory_search(
                conversation_id=conversation_id,
                agent_id=agent_id,
                query=query,
                limit=5,
                filters={"project": self.project},
            )
        except Exception as exc:  # fail-open: never brick an agent because memory is down
            total_ms = (time.perf_counter() - t0) * 1000.0
            code = getattr(exc, "code", type(exc).__name__)
            return Decision(
                verdict="allow",
                reason=f"Meko unreachable ({code}); fail-open, action not blocked",
                query=query,
                meko_ms=round(total_ms, 1),
                total_ms=round(total_ms, 1),
                path="degraded",
                degraded=True,
            )
        meko_ms = (time.perf_counter() - t0) * 1000.0
        memory_hits = (res or {}).get("results") or []
        candidates: list[_Candidate] = []
        for h in memory_hits:
            c = self._from_memory(h, action)
            if c:
                candidates.append(c)
        path = "memory"

        if not candidates:
            # Blended lookup: promoted scars (collective memory) + knowledge + conversations.
            t1 = time.perf_counter()
            try:
                res2 = self.meko.context_search(
                    conversation_id=conversation_id,
                    agent_id=agent_id,
                    query=query,
                    limit=5,
                    filters={"project": self.project},
                )
            except Exception as exc:
                total_ms = (time.perf_counter() - t0) * 1000.0
                code = getattr(exc, "code", type(exc).__name__)
                return Decision(
                    verdict="allow",
                    reason=f"Meko unreachable ({code}); fail-open, action not blocked",
                    query=query,
                    meko_ms=round(total_ms, 1),
                    total_ms=round(total_ms, 1),
                    path="degraded",
                    degraded=True,
                )
            meko_ms += (time.perf_counter() - t1) * 1000.0
            path = "blended"
            results = (res2 or {}).get("results") or {}
            for h in results.get("memory") or []:
                c = self._from_memory(h, action)
                if c:
                    candidates.append(c)
            for h in results.get("knowledge_base") or []:
                c = self._from_knowledge(h, action)
                if c:
                    candidates.append(c)

        total_ms = (time.perf_counter() - t0) * 1000.0
        if not candidates:
            return Decision(
                verdict="allow",
                reason="No active scar matches this action.",
                query=query,
                meko_ms=round(meko_ms, 1),
                total_ms=round(total_ms, 1),
                path=path,
            )

        best = max(
            candidates,
            key=lambda c: (c.match_type == "command", SEVERITY_RANK.get(c.severity, 0), c.score),
        )
        label = self.labels.get(best.memory_id or "", None) or best.label_hint
        if not label:
            label = f"memory {best.memory_id[:8]}" if best.memory_id else ("promoted scar" if best.source == "knowledge_base" else "scar")
        reroute = None
        if best.workaround:
            reroute = (
                best.workaround.replace("{agent}", action.agent).replace("{command}", action.command)
            )

        if best.severity == "blocker":
            reason = f"{label} ({best.match_type} match): {best.why or 'blocked by a learned constraint'}"
            verdict = "block"
        else:
            reason = f"{label} (warn): {best.why or 'known rough edge'}"
            verdict = "warn"
        return Decision(
            verdict=verdict,
            reason=reason,
            query=query,
            meko_ms=round(meko_ms, 1),
            total_ms=round(total_ms, 1),
            reroute=reroute,
            memory_id=best.memory_id,
            memory_text=best.text,
            source=best.source,
            learned_by=best.learned_by,
            score=best.score,
            match_type=best.match_type,
            short=label,
            path=path,
        )


def _first_why(text: str) -> str:
    m = SCAR_WHY_RE.search(text or "")
    if m:
        return m.group(1).strip()
    return (text or "").strip().split("\n")[0][:160]


def _kb_score(hit: dict[str, Any]) -> float:
    if hit.get("distance") is not None:
        try:
            return max(0.0, min(1.0, 1.0 - float(hit["distance"])))
        except (TypeError, ValueError):
            pass
    try:
        return float(hit.get("rerank_score") or 0.0)
    except (TypeError, ValueError):
        return 0.0
