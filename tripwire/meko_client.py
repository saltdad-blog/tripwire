"""Thin Meko client: JSON-RPC over Meko's single MCP endpoint (/mcp) + a few REST reads.

Works against a local Meko daemon (http://127.0.0.1:7777/mcp, token in ~/.meko/client.token)
and against Meko Cloud (MEKO_URL=https://mcp.mekodata.ai/mcp, MEKO_TOKEN=<api key>,
MEKO_DATAPACK_ID=<uuid>). No third-party dependencies: only the standard library.

Meko 1.20261215.0 speaks stateless Streamable HTTP with JSON responses, so a plain
POST of a JSON-RPC envelope is enough. Every call is timed and appended to `self.calls`
so the run report and dashboard can show real Meko latency.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Optional


class MekoError(RuntimeError):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass
class MekoCall:
    tool: str
    ms: float
    ok: bool
    error: str = ""
    n_memory: int = 0
    n_knowledge: int = 0
    n_conversation: int = 0
    tokens_saved: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _read_local_token() -> str:
    p = Path.home() / ".meko" / "client.token"
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


class MekoClient:
    """One MCP endpoint, one token, one datapack (unless a call overrides it)."""

    def __init__(
        self,
        url: Optional[str] = None,
        token: Optional[str] = None,
        datapack_id: Optional[str] = None,
        timeout: float = 45.0,
    ):
        self.url = (url or os.environ.get("MEKO_URL") or "http://127.0.0.1:7777/mcp").rstrip("/")
        self.token = token or os.environ.get("MEKO_TOKEN") or _read_local_token()
        self.datapack_id = datapack_id or os.environ.get("MEKO_DATAPACK_ID") or None
        self.timeout = timeout
        self.calls: list[MekoCall] = []
        self._id = 0
        self.mode = "cloud" if "mekodata.ai" in self.url else "local"

    # -- transport ---------------------------------------------------------
    @property
    def rest_base(self) -> str:
        if self.url.endswith("/mcp"):
            return self.url[: -len("/mcp")]
        return self.url

    def _rpc(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        body = {
            "jsonrpc": "2.0",
            "id": self._id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            method="POST",
        )
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:  # e.g. 401, 403
            ms = (time.perf_counter() - t0) * 1000
            self.calls.append(MekoCall(tool, round(ms, 1), False, f"http_{e.code}"))
            raise MekoError(f"http_{e.code}", e.read().decode("utf-8", "replace")[:300]) from e
        except urllib.error.URLError as e:
            ms = (time.perf_counter() - t0) * 1000
            self.calls.append(MekoCall(tool, round(ms, 1), False, "unreachable"))
            raise MekoError("meko_unreachable", str(e)) from e
        ms = (time.perf_counter() - t0) * 1000
        envelope = json.loads(raw)
        if "error" in envelope and envelope["error"]:
            err = envelope["error"]
            self.calls.append(MekoCall(tool, round(ms, 1), False, str(err.get("code", "rpc_error"))))
            raise MekoError(str(err.get("message", "rpc_error")), str(err.get("code", "")))
        result = envelope.get("result") or {}
        payload = self._unwrap(result)
        if result.get("isError"):
            code = payload.get("error", "meko_error") if isinstance(payload, dict) else "meko_error"
            detail = payload.get("detail", "") if isinstance(payload, dict) else str(payload)
            self.calls.append(MekoCall(tool, round(ms, 1), False, str(code)))
            raise MekoError(str(code), str(detail))
        if isinstance(payload, dict) and isinstance(payload.get("error"), str) and tool not in ("artifact_get",):
            code = payload.get("error", "meko_error")
            detail = str(payload.get("detail", ""))
            self.calls.append(MekoCall(tool, round(ms, 1), False, code))
            raise MekoError(code, detail)
        n_mem, n_kb, n_conv, saved = self._counts(tool, payload)
        self.calls.append(MekoCall(tool, round(ms, 1), True, "", n_mem, n_kb, n_conv, saved))
        return payload

    @staticmethod
    def _unwrap(result: dict[str, Any]) -> Any:
        sc = result.get("structuredContent")
        text: Optional[str] = None
        if isinstance(sc, dict) and "result" in sc:
            r = sc["result"]
            if isinstance(r, str):
                text = r
            else:
                return r
        if text is None:
            content = result.get("content") or []
            if content and isinstance(content[0], dict):
                text = content[0].get("text")
        if text is None:
            return None
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            return text

    @staticmethod
    def _counts(tool: str, payload: Any) -> tuple[int, int, int, int]:
        if not isinstance(payload, dict):
            return 0, 0, 0, 0
        if tool == "context_search":
            res = payload.get("results") or {}
            mem = res.get("memory") or []
            kb = res.get("knowledge_base") or []
            conv = res.get("conversation") or {}
            hits = conv.get("hits") or [] if isinstance(conv, dict) else []
            ts = payload.get("token_savings") or {}
            return len(mem), len(kb), len(hits), int(ts.get("tokens_saved") or 0)
        return 0, 0, 0, 0

    def _args(self, conversation_id: str, agent_id: Optional[str] = None, **extra: Any) -> dict[str, Any]:
        args: dict[str, Any] = {"conversation_id": conversation_id}
        if agent_id:
            args["agent_id"] = agent_id
        if self.datapack_id:
            args["datapack_id"] = self.datapack_id
        for k, v in extra.items():
            if v is not None:
                if k in ("metadata", "filters") and not isinstance(v, str):
                    v = json.dumps(v)
                args[k] = v
        return args

    # -- REST helpers ------------------------------------------------------
    def health(self) -> bool:
        try:
            req = urllib.request.Request(self.rest_base + "/healthz", method="GET")
            with urllib.request.urlopen(req, timeout=3) as resp:
                return 200 <= resp.status < 300
        except Exception:
            return False

    def rest_get(self, path: str) -> Any:
        req = urllib.request.Request(
            self.rest_base + path,
            headers={"Authorization": f"Bearer {self.token}"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    # -- Meko tools --------------------------------------------------------
    def datapack_create(self, name: str) -> str:
        r = self._rpc("datapack_create", {"name": name, "conversation_id": "tripwire-setup"})
        self.datapack_id = r["datapack_id"]
        return self.datapack_id

    def datapack_delete(self, datapack_id: Optional[str] = None) -> dict[str, Any]:
        did = datapack_id or self.datapack_id
        return self._rpc("datapack_delete", {"datapack_id": did, "conversation_id": "tripwire-setup"})

    def datapack_describe(self, datapack_id: Optional[str] = None) -> dict[str, Any]:
        did = datapack_id or self.datapack_id
        return self._rpc("datapack_describe", {"datapack_id": did, "conversation_id": "tripwire-setup"})

    def conversation_create(
        self, agent_id: str, title: str, session_id: str, metadata: Optional[dict] = None
    ) -> str:
        r = self._rpc(
            "conversation_create",
            self._args("", agent_id=agent_id, title=title, session_id=session_id, metadata=metadata),
        )
        return r["id"]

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
        return self._rpc(
            "conversation_add_message",
            self._args(
                conversation_id,
                agent_id=agent_id,
                input=input,
                output=output,
                reasoning=reasoning,
                plan=plan or [],
                seed=seed,
                metadata=metadata,
            ),
        )

    def context_search(
        self,
        conversation_id: str,
        agent_id: str,
        query: str,
        limit: int = 4,
        filters: Optional[dict] = None,
        force_source: str = "auto",
    ) -> dict[str, Any]:
        return self._rpc(
            "context_search",
            self._args(
                conversation_id,
                agent_id=agent_id,
                query=query,
                limit=limit,
                filters=filters,
                force_source=force_source,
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
        return self._rpc(
            "memory_search",
            self._args(conversation_id, agent_id=agent_id, query=query, limit=limit, filters=filters),
        )

    def memory_add(
        self,
        conversation_id: str,
        agent_id: str,
        text: str,
        metadata: Optional[dict] = None,
    ) -> dict[str, Any]:
        return self._rpc(
            "memory_add", self._args(conversation_id, agent_id=agent_id, text=text, metadata=metadata)
        )

    def memory_update(self, conversation_id: str, agent_id: str, memory_id: str, text: str) -> dict[str, Any]:
        return self._rpc(
            "memory_update",
            self._args(conversation_id, agent_id=agent_id, memory_id=memory_id, text=text),
        )

    def memory_promote(self, conversation_id: str, agent_id: str, memory_ids: list[str]) -> dict[str, Any]:
        return self._rpc(
            "memory_promote",
            self._args(conversation_id, agent_id=agent_id, memory_ids=memory_ids),
        )

    def knowledgebase_upload_file(self, conversation_id: str, agent_id: str, path: str) -> dict[str, Any]:
        return self._rpc(
            "knowledgebase_upload_file",
            self._args(conversation_id, agent_id=agent_id, path=str(Path(path).resolve())),
        )

    def knowledgebase_document_status(self, conversation_id: str, agent_id: str, document_key: str) -> dict[str, Any]:
        return self._rpc(
            "knowledgebase_document_status",
            self._args(conversation_id, agent_id=agent_id, document_key=document_key),
        )

    def artifact_put(
        self,
        conversation_id: str,
        agent_id: str,
        filename: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> dict[str, Any]:
        import base64

        return self._rpc(
            "artifact_put",
            self._args(
                conversation_id,
                agent_id=agent_id,
                filename=filename,
                content_base64=base64.b64encode(content).decode("ascii"),
                content_type=content_type,
            ),
        )

    def datapack_usage(self, datapack_id: Optional[str] = None) -> Any:
        did = datapack_id or self.datapack_id
        return self.rest_get(f"/api/v1/datapacks/{did}/usage")

    def datapack_metrics(self, datapack_id: Optional[str] = None) -> Any:
        did = datapack_id or self.datapack_id
        return self.rest_get(f"/api/v1/datapacks/{did}/metrics")

    # -- summaries ---------------------------------------------------------
    def call_summary(self) -> dict[str, Any]:
        ms = sorted(c.ms for c in self.calls if c.ok)
        n = len(ms)

        def pct(p: float) -> float:
            if not n:
                return 0.0
            k = min(n - 1, max(0, int(round((n - 1) * p))))
            return round(ms[k], 1)

        return {
            "calls": len(self.calls),
            "errors": sum(1 for c in self.calls if not c.ok),
            "search_calls": sum(1 for c in self.calls if c.tool in ("context_search", "memory_search")),
            "search_p50_ms": _p50([c.ms for c in self.calls if c.tool in ("context_search", "memory_search") and c.ok]),
            "context_search_p50_ms": _p50([c.ms for c in self.calls if c.tool == "context_search" and c.ok]),
            "memory_search_p50_ms": _p50([c.ms for c in self.calls if c.tool == "memory_search" and c.ok]),
            "search_p95_ms": pct(0.95),
            "p50_ms": pct(0.5),
            "p95_ms": pct(0.95),
            "max_ms": round(ms[-1], 1) if n else 0.0,
            "tokens_saved": sum(c.tokens_saved for c in self.calls),
            "by_tool": _by_tool(self.calls),
        }


def _p50(values: list[float]) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    return round(v[len(v) // 2], 1)


def _by_tool(calls: list[MekoCall]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for c in calls:
        row = out.setdefault(c.tool, {"calls": 0, "errors": 0, "ms": []})
        row["calls"] += 1
        if not c.ok:
            row["errors"] += 1
        row["ms"].append(c.ms)
    for tool, row in out.items():
        row["p50_ms"] = _p50(row.pop("ms"))
    return out
