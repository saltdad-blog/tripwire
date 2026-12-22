"""Data structures shared by the guard, the scribe, the arbiter and the dashboard.

Kept as plain dataclasses so they serialize to the event log / state frames
without a custom encoder.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Optional


@dataclass
class Action:
    """One thing an agent is about to do (a shell command, a test run, an edit)."""

    agent: str                    # short agent key, e.g. "migrator"
    kind: str                     # "bash" | "test" | "edit"
    command: str                  # the command or edit summary the guard evaluates
    intent: str = ""              # plain-language goal of the action
    paths: list[str] = field(default_factory=list)
    project: str = "shop-api"


@dataclass
class Failure:
    """A failed action reported by an agent; the scribe turns it into a scar."""

    agent: str
    kind: str
    command: str
    intent: str
    exit_code: int
    error: str                    # one-line error the agent saw
    root_cause: str               # why it failed
    workaround: str               # what to do instead (may contain {agent})
    scope_paths: list[str]
    severity: str                 # "blocker" | "warn"
    signature: str                # stable id of the failure class (dedupe key)
    evidence: str                 # e.g. "run #a1f3 exit 1"
    simulated_ms: int = 0         # how long the agent action took (not wall-clock)
    project: str = "shop-api"


@dataclass
class Decision:
    """What the guard decided about an Action before the agent runs it."""

    verdict: str                  # "allow" | "warn" | "block"
    reason: str
    query: str
    meko_ms: float
    total_ms: float
    reroute: Optional[str] = None
    memory_id: Optional[str] = None
    memory_text: Optional[str] = None
    source: Optional[str] = None  # "memory" | "knowledge_base"
    learned_by: Optional[str] = None
    score: Optional[float] = None
    match_type: Optional[str] = None   # "command" | "semantic"
    short: Optional[str] = None        # human label, e.g. "SCAR-1"
    path: Optional[str] = None         # "memory" (fast path) | "blended" (context_search) | "degraded"
    degraded: bool = False             # True when Meko could not be reached (fail-open)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LearnResult:
    """What the scribe wrote (or deduplicated) in Meko."""

    memory_id: str
    deduplicated: bool
    text: str
    signature: str
    short: str = ""
    created_at: str = ""
    meko_ms: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
    turn_id: Optional[str] = None
    turn_meko_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Conflict:
    """A disagreement between two things agents may believe."""

    id: str
    kind: str                     # "doc_vs_evidence" | "memory_vs_memory"
    title: str
    claim_a: dict[str, Any]       # usually the older / static claim
    claim_b: dict[str, Any]       # usually the newer / verified claim
    rule: str = ""
    winner: Optional[str] = None  # "a" | "b" | None (unresolved)
    status: str = "open"          # "open" | "resolved" | "unresolved"
    resolution: str = ""
    promoted: bool = False
    ruling_memory_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
