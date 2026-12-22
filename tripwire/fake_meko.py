"""In-memory stand-in for Meko used by unit tests and offline runs.

It mirrors the reply shapes of Meko 1.20261215.0 that Tripwire depends on:
context_search returns {knowledge_base, memory, conversation}, memory_search only
sees unpromoted memories, and promoted memories show up as knowledge-base chunks
whose metadata_filters carry {source: "memory", memory_id, agent_id}.
Scores are a deterministic token-overlap heuristic, not embeddings — tests that
need real relevance scores run against a real Meko daemon (see tests/test_meko_integration.py).
"""
from __future__ import annotations

import hashlib
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .meko_client import MekoCall, _by_tool, _p50


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _tokens(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]+", (s or "").lower()) if len(w) >= 3}


def _score(query: str, text: str) -> float:
    q, t = _tokens(query), _tokens(text)
    if not q or not t:
        return 0.0
    overlap = len(q & t) / len(q)
    if overlap == 0:
        return 0.0
    phrase_bonus = 0.08 if (query or "").strip().lower() in (text or "").lower() else 0.0
    return round(min(0.97, 0.22 + 0.68 * overlap + phrase_bonus), 4)


class FakeMeko:
    mode = "fake"

    def __init__(self) -> None:
        self.url = "fake://meko"
        self.token = ""
        self.datapack_id: Optional[str] = None
        self.datapack_name: str = "fake"
        self.calls: list[MekoCall] = []
        self.memories: list[dict[str, Any]] = []
        self.knowledge: list[dict[str, Any]] = []
        self.conversations: dict[str, dict[str, Any]] = {}
        self.artifacts: list[dict[str, Any]] = []
        self.deleted_datapacks: list[str] = []
        self._id = 0

    # -- helpers -----------------------------------------------------------
    def _timed(self, tool: str, fn, counts=None):
        t0 = time.perf_counter()
        try:
            out = fn()
        except Exception:
            ms = (time.perf_counter() - t0) * 1000
            self.calls.append(MekoCall(tool, round(ms, 2), False, "error"))
            raise
        ms = (time.perf_counter() - t0) * 1000
        n_mem, n_kb, n_conv, saved = counts(out) if counts else (0, 0, 0, 0)
        self.calls.append(MekoCall(tool, round(ms, 2), True, "", n_mem, n_kb, n_conv, saved))
        return out

    @staticmethod
    def _matches(metadata: dict[str, Any], filters: Optional[dict[str, Any]]) -> bool:
        if not filters:
            return True
        if isinstance(filters, str):
            import json

            try:
                filters = json.loads(filters)
            except ValueError:
                return True
        for k, v in filters.items():
            if isinstance(v, dict):
                continue
            if metadata.get(k) != v:
                return False
        return True

    # -- REST-ish ----------------------------------------------------------
    def health(self) -> bool:
        return True

    # -- datapacks ---------------------------------------------------------
    def datapack_create(self, name: str) -> str:
        did = str(uuid.uuid4())
        self.datapack_id = did
        self.datapack_name = name
        self.calls.append(MekoCall("datapack_create", 0.5, True))
        return did

    def datapack_delete(self, datapack_id: Optional[str] = None) -> dict[str, Any]:
        self.deleted_datapacks.append(datapack_id or self.datapack_id or "")
        return {"message": "datapack deleted"}

    def datapack_describe(self, datapack_id: Optional[str] = None) -> dict[str, Any]:
        return {
            "datapack_id": datapack_id or self.datapack_id,
            "datapack_name": self.datapack_name,
            "memory_count": len([m for m in self.memories if not m["promoted"]]),
            "collective_memory_count": len([m for m in self.memories if m["promoted"]]),
            "knowledge_chunk_count": len(self.knowledge),
            "conversation_count": len(self.conversations),
        }

    # -- conversations -----------------------------------------------------
    def conversation_create(
        self, agent_id: str, title: str, session_id: str, metadata: Optional[dict] = None
    ) -> str:
        cid = uuid.uuid4().hex
        self.conversations[cid] = {
            "id": cid,
            "agent_id": agent_id,
            "title": title,
            "session_id": session_id,
            "metadata": metadata or {},
            "turns": [],
        }
        self.calls.append(MekoCall("conversation_create", 0.4, True))
        return cid

    def conversation_add_message(
        self,
        conversation_id: str,
        agent_id: str,
        input: str,
        output: str,
        reasoning: str = "",
        plan: Optional[list[str]] = None,
        seed: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> dict[str, Any]:
        conv = self.conversations.setdefault(
            conversation_id, {"id": conversation_id, "turns": [], "metadata": {}, "agent_id": agent_id}
        )
        mid = uuid.uuid4().hex
        conv["turns"].append(
            {
                "message_id": mid,
                "agent_id": agent_id,
                "input": input,
                "output": output,
                "reasoning": reasoning,
                "plan": plan or [],
                "seed": seed,
                "metadata": metadata or {},
                "created_at": _now_iso(),
            }
        )
        self.calls.append(MekoCall("conversation_add_message", 0.4, True))
        return {"status": "accepted", "message_id": mid, "conversation_id": conversation_id}

    # -- search ------------------------------------------------------------
    def _memory_hit(self, m: dict[str, Any], score: float) -> dict[str, Any]:
        md = dict(m["metadata"])
        md.setdefault("meko_agent_id", m["agent_id"])
        md.setdefault("meko_conversation_id", m["conversation_id"])
        md.setdefault("meko_datapack_id", self.datapack_id or "")
        return {
            "id": m["id"],
            "memory": m["text"],
            "hash": m["hash"],
            "metadata": md,
            "score": score,
            "raw_similarity_score": score,
            "created_at": m["created_at"],
            "updated_at": m["updated_at"],
            "user_id": "fake-user",
            "agent_id": m["agent_id"],
            "run_id": m["conversation_id"],
            "role": "user",
        }

    def _kb_hits(self, query: str, limit: int) -> list[dict[str, Any]]:
        hits = []
        for m in self.memories:
            if not m["promoted"]:
                continue
            sc = _score(query, m["text"])
            if sc < 0.20:
                continue
            hits.append(
                {
                    "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "chunk:" + m["id"])),
                    "chunk_text": m["text"],
                    "document_id": m["conversation_id"],
                    "metadata_filters": {
                        "source": "memory",
                        "agent_id": m["agent_id"],
                        "memory_id": m["id"],
                    },
                    "distance": round(max(0.0, 1 - sc), 4),
                    "match_type": "hybrid",
                    "rerank_score": sc,
                }
            )
        for k in self.knowledge:
            sc = _score(query, k["chunk_text"])
            if sc < 0.20:
                continue
            hits.append(
                {
                    "id": k["id"],
                    "chunk_text": k["chunk_text"],
                    "document_id": k["document_id"],
                    "metadata_filters": k.get("metadata_filters", {}),
                    "distance": round(max(0.0, 1 - sc), 4),
                    "match_type": "hybrid",
                    "rerank_score": sc,
                }
            )
        hits.sort(key=lambda h: h["rerank_score"], reverse=True)
        return hits[:limit]

    def context_search(
        self,
        conversation_id: str,
        agent_id: str,
        query: str,
        limit: int = 4,
        filters: Optional[dict] = None,
        force_source: str = "auto",
    ) -> dict[str, Any]:
        def run():
            mem_hits = []
            if force_source in ("auto", "memory"):
                for m in self.memories:
                    if m["promoted"]:
                        continue
                    if not self._matches(m["metadata"], filters):
                        continue
                    sc = _score(query, m["text"])
                    if sc < 0.20:
                        continue
                    mem_hits.append(self._memory_hit(m, sc))
                mem_hits.sort(key=lambda h: h["score"], reverse=True)
                mem_hits = mem_hits[:limit]
            kb_hits = self._kb_hits(query, limit) if force_source in ("auto", "knowledge_base") else []
            conv_hits = []
            if force_source in ("auto", "conversation"):
                for cid, conv in self.conversations.items():
                    if cid == conversation_id:
                        continue
                    if not self._matches(conv.get("metadata", {}), filters):
                        continue
                    for t in conv.get("turns", []):
                        sc = _score(query, t["input"] + " " + t["output"])
                        if sc >= 0.35:
                            conv_hits.append(
                                {
                                    "conversation_id": cid,
                                    "message_id": t["message_id"],
                                    "agent_id": t.get("agent_id"),
                                    "text": t["output"],
                                    "score": sc,
                                }
                            )
                conv_hits.sort(key=lambda h: h["score"], reverse=True)
                conv_hits = conv_hits[:limit]
            sent = 200 * len(mem_hits) + 1000 * len(kb_hits) + 1000 * len(conv_hits)
            ts = {"total_tokens": 10000, "tokens_sent": sent, "tokens_saved": max(0, 10000 - sent)}
            return {
                "results": {
                    "knowledge_base": kb_hits,
                    "memory": mem_hits,
                    "conversation": {"hits": conv_hits, "thread": []},
                },
                "token_savings": ts,
            }

        return self._timed(
            "context_search",
            run,
            lambda r: (
                len(r["results"]["memory"]),
                len(r["results"]["knowledge_base"]),
                len(r["results"]["conversation"]["hits"]),
                int(r["token_savings"]["tokens_saved"]),
            ),
        )

    def memory_search(
        self,
        conversation_id: str,
        agent_id: str,
        query: str,
        limit: int = 6,
        filters: Optional[dict] = None,
    ) -> dict[str, Any]:
        def run():
            hits = []
            for m in self.memories:
                if m["promoted"]:
                    continue
                if not self._matches(m["metadata"], filters):
                    continue
                sc = _score(query, m["text"])
                if sc < 0.20:
                    continue
                hits.append(self._memory_hit(m, sc))
            hits.sort(key=lambda h: h["score"], reverse=True)
            return {"results": hits[:limit]}

        return self._timed("memory_search", run)

    # -- memories ----------------------------------------------------------
    def memory_add(
        self,
        conversation_id: str,
        agent_id: str,
        text: str,
        metadata: Optional[dict] = None,
    ) -> dict[str, Any]:
        def run():
            mid = str(uuid.uuid4())
            md = dict(metadata or {})
            md.setdefault("meko_agent_id", agent_id)
            md.setdefault("meko_conversation_id", conversation_id)
            md.setdefault("meko_datapack_id", self.datapack_id or "")
            now = _now_iso()
            self.memories.append(
                {
                    "id": mid,
                    "text": text,
                    "hash": hashlib.md5(text.encode()).hexdigest(),
                    "metadata": md,
                    "agent_id": agent_id,
                    "conversation_id": conversation_id,
                    "created_at": now,
                    "updated_at": now,
                    "promoted": False,
                }
            )
            return {"results": [{"id": mid, "memory": text, "event": "ADD", "actor_id": None, "role": "user"}]}

        return self._timed("memory_add", run)

    def memory_update(self, conversation_id: str, agent_id: str, memory_id: str, text: str) -> dict[str, Any]:
        for m in self.memories:
            if m["id"] == memory_id and m["agent_id"] == agent_id:
                m["text"] = text
                m["updated_at"] = _now_iso()
                self.calls.append(MekoCall("memory_update", 0.4, True))
                return {"message": "Memory updated successfully!"}
        self.calls.append(MekoCall("memory_update", 0.4, False, "not_found"))
        from .meko_client import MekoError

        raise MekoError("not_found", memory_id)

    def memory_promote(self, conversation_id: str, agent_id: str, memory_ids: list[str]) -> dict[str, Any]:
        inserted, updated, not_found = [], [], []
        for mid in memory_ids:
            m = next((x for x in self.memories if x["id"] == mid), None)
            if not m:
                not_found.append(mid)
            elif m["promoted"]:
                updated.append(mid)
            else:
                m["promoted"] = True
                inserted.append(mid)
        self.calls.append(MekoCall("memory_promote", 0.5, True))
        return {"inserted_ids": inserted, "updated_ids": updated, "not_found_ids": not_found}

    # -- knowledge ---------------------------------------------------------
    def knowledgebase_upload_file(self, conversation_id: str, agent_id: str, path: str) -> dict[str, Any]:
        p = Path(path)
        text = p.read_text(encoding="utf-8")
        doc_id = str(uuid.uuid4())
        chunks = [c.strip() for c in re.split(r"\n\s*\n", text) if c.strip()] or [text]
        for c in chunks:
            self.knowledge.append(
                {
                    "id": str(uuid.uuid4()),
                    "document_id": doc_id,
                    "chunk_text": f"Document: {p.stem}\n\n{c}",
                    "metadata_filters": {},
                    "filename": p.name,
                }
            )
        self.calls.append(MekoCall("knowledgebase_upload_file", 0.6, True))
        return {
            "datapack_id": self.datapack_id,
            "document_key": f"fake-doc-{doc_id}",
            "document_id": doc_id,
            "filename": p.name,
            "state": "completed",
        }

    def knowledgebase_document_status(self, conversation_id: str, agent_id: str, document_key: str) -> dict[str, Any]:
        self.calls.append(MekoCall("knowledgebase_document_status", 0.3, True))
        return {"document_key": document_key, "state": "completed", "document": {"status": "COMPLETED"}}

    # -- artifacts ---------------------------------------------------------
    def artifact_put(
        self,
        conversation_id: str,
        agent_id: str,
        filename: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> dict[str, Any]:
        h = hashlib.sha256(content).hexdigest()
        rec = {
            "artifact_id": str(uuid.uuid4()),
            "content_hash": h,
            "filename": filename,
            "content_type": content_type,
            "size_bytes": len(content),
            "created_at": _now_iso(),
            "content": content,
        }
        self.artifacts.append(rec)
        self.calls.append(MekoCall("artifact_put", 0.5, True))
        return {k: v for k, v in rec.items() if k != "content"}

    # -- summaries ---------------------------------------------------------
    def datapack_usage(self, datapack_id: Optional[str] = None) -> dict[str, Any]:
        return {
            "data": {
                "calls": len(self.calls),
                "errors": sum(1 for c in self.calls if not c.ok),
                "recent": [
                    {
                        "tool": c.tool,
                        "ms": c.ms,
                        "ok": c.ok,
                        "memory_n": c.n_memory,
                        "kb_n": c.n_knowledge,
                        "conversation_n": c.n_conversation,
                        "steps": [],
                    }
                    for c in self.calls[-25:]
                ],
            }
        }

    def datapack_metrics(self, datapack_id: Optional[str] = None) -> dict[str, Any]:
        return {"data": {"total_requests": len(self.calls), "savings_pct": 0}}

    def call_summary(self) -> dict[str, Any]:
        ms = sorted(c.ms for c in self.calls if c.ok)
        return {
            "calls": len(self.calls),
            "errors": sum(1 for c in self.calls if not c.ok),
            "search_calls": sum(1 for c in self.calls if c.tool == "context_search"),
            "search_p50_ms": _p50([c.ms for c in self.calls if c.tool == "context_search" and c.ok]),
            "search_p95_ms": _p50([c.ms for c in self.calls if c.tool == "context_search" and c.ok]),
            "p50_ms": _p50([c.ms for c in self.calls if c.ok]),
            "p95_ms": max(ms) if ms else 0.0,
            "max_ms": max(ms) if ms else 0.0,
            "tokens_saved": sum(c.tokens_saved for c in self.calls),
            "by_tool": _by_tool(self.calls),
        }
