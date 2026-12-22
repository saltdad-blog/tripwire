"""Flask dashboard: live state API + recorded-run replay + standalone export.

Three modes share one page (templates/dashboard.html + static/dashboard.{css,js}):

  replay    - a recorded run (runs/<id>/frames.json) is replayed on a timer.
  live      - the orchestrator runs against Meko and frames are published as they land.
  embedded  - one self-contained HTML file with all frames inlined (demo.html).

The page only ever reads /api/state (or window.__TRIPWIRE_BOOT__.frames in
embedded mode), so replay and live render through the exact same code path.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from flask import Flask, jsonify, render_template

ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = ROOT / "runs"

REPLAY_DELAYS = {
    "datapack_created": 0.25,
    "conversations_created": 0.25,
    "knowledge_indexed": 0.45,
    "agent_action": 0.45,
    "guard_allow": 0.40,
    "action_result": 0.55,
    "scar_added": 0.70,
    "conflict_detected": 0.55,
    "guard_block": 1.70,
    "agent_reroute": 0.50,
    "conflict_resolved": 1.30,
    "memory_promoted": 0.80,
    "artifact_saved": 0.60,
    "summary": 1.40,
}


def empty_state() -> dict[str, Any]:
    return {
        "seq": 0,
        "phase": "waiting",
        "finished": False,
        "run": {
            "id": "",
            "project": "shop-api",
            "datapack_name": "",
            "datapack_id": "",
            "meko_mode": "",
            "meko_url": "",
        },
        "agents": {},
        "memories": [],
        "conflicts": [],
        "handoff": None,
        "handoffs": [],
        "trace": None,
        "context": {"knowledge": [], "conversations": [], "artifacts": [], "calls": 0},
        "metrics": {},
        "events": [],
        "summary": None,
        "meko_trace": None,
    }


def _delay_for(frame: dict[str, Any]) -> float:
    st = frame.get("state") or {}
    events = st.get("events") or []
    if not events:
        return 0.45
    ev = events[-1]
    etype = ev.get("type", "")
    data = ev.get("data") or {}
    if etype == "guard_block":
        return 2.2 if data.get("hero") else 1.4
    if etype == "action_result":
        return 0.95 if data.get("status") == "failed" else 0.55
    return REPLAY_DELAYS.get(etype, 0.45)


class ReplayStore:
    """Serves frames one at a time on a timer; restarts on /api/replay."""

    mode = "replay"

    def __init__(self, frames: list[dict[str, Any]]):
        self.frames = frames
        self.lock = threading.RLock()
        self.idx = 0
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = True
        self._started = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def restart(self) -> None:
        with self.lock:
            self.idx = 0
            self._started = True
        if not (self._thread and self._thread.is_alive()):
            self.start()
        self._wake.set()

    def _loop(self) -> None:
        while self._running:
            with self.lock:
                idx = self.idx
                total = len(self.frames)
            if idx >= total - 1:
                self._wake.wait(timeout=0.5)
                self._wake.clear()
                continue
            # Hold *after* showing the current frame, so a block lands promptly
            # and then stays on screen for its hold time.
            delay = _delay_for(self.frames[idx])
            if self._wake.wait(timeout=delay):
                self._wake.clear()
                continue
            with self.lock:
                if self.idx == idx:
                    self.idx += 1

    def current_state(self) -> dict[str, Any]:
        with self.lock:
            if not self.frames:
                return empty_state()
            if not self._started:
                # Lazy start: replay begins when the first page asks for state.
                self._started = True
                self.idx = 0
                self.start()
            return self.frames[min(self.idx, len(self.frames) - 1)]["state"]

    def current_frame(self) -> Optional[dict[str, Any]]:
        with self.lock:
            if not self.frames:
                return None
            return self.frames[min(self.idx, len(self.frames) - 1)]


class LiveStore:
    """Runs the orchestrator against Meko in a background thread and serves frames live."""

    mode = "live"

    def __init__(self, runner: Callable[[Callable[[dict[str, Any]], None]], dict[str, Any]]):
        self.runner = runner
        self.lock = threading.RLock()
        self.frames: list[dict[str, Any]] = []
        self.state: dict[str, Any] = empty_state()
        self.running = False
        self.error: Optional[str] = None
        self._thread: Optional[threading.Thread] = None
        self._run_obj: Any = None

    def publish(self, frame: dict[str, Any]) -> None:
        with self.lock:
            self.frames.append(frame)
            self.state = frame["state"]

    def _run(self) -> None:
        with self.lock:
            self.frames = []
            self.state = empty_state()
            self.error = None
            self.running = True
        try:
            self._run_obj = self.runner(self.publish)
            final = getattr(self._run_obj, "rec", None)
            if final is not None:
                with self.lock:
                    self.state = final.state
        except Exception as exc:  # surfaced in the UI header
            with self.lock:
                self.error = f"{type(exc).__name__}: {exc}"
        finally:
            with self.lock:
                self.running = False

    def start(self) -> None:
        if self.running:
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def restart(self) -> None:
        if self.running:
            return
        self.start()

    def current_state(self) -> dict[str, Any]:
        with self.lock:
            st = dict(self.state)
            st["error"] = self.error
            st["running"] = self.running
            return st


def create_app(store: Any) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")

    @app.get("/")
    def index():
        boot = {"mode": store.mode}
        return render_template("dashboard.html", boot_json=json.dumps(boot))

    @app.get("/api/state")
    def api_state():
        return jsonify(store.current_state())

    @app.post("/api/replay")
    def api_replay():
        store.restart()
        return jsonify({"ok": True, "mode": store.mode})

    return app


# -- standalone export -----------------------------------------------------
def build_standalone_html(frames: list[dict[str, Any]]) -> str:
    """Inline the template, CSS, JS and every frame into one portable HTML file."""
    template = (ROOT / "tripwire" / "templates" / "dashboard.html").read_text(encoding="utf-8")
    css = (ROOT / "tripwire" / "static" / "dashboard.css").read_text(encoding="utf-8")
    js = (ROOT / "tripwire" / "static" / "dashboard.js").read_text(encoding="utf-8")
    html = template.replace(
        '<link rel="stylesheet" href="{{ url_for(\'static\', filename=\'dashboard.css\') }}">',
        "<style>\n" + css + "\n</style>",
    )
    html = html.replace(
        '<script src="{{ url_for(\'static\', filename=\'dashboard.js\') }}"></script>',
        "<script>\n" + js + "\n</script>",
    )
    boot = {"mode": "embedded", "frames": frames}
    html = html.replace(
        "window.__TRIPWIRE_BOOT__ = {{ boot_json | safe }};",
        "window.__TRIPWIRE_BOOT__ = " + json.dumps(boot, ensure_ascii=False) + ";",
    )
    return html


def latest_run_dir(runs_dir: Path = RUNS_DIR) -> Optional[Path]:
    if not runs_dir.exists():
        return None
    cands = [p for p in runs_dir.iterdir() if p.is_dir() and (p / "frames.json").exists()]
    if not cands:
        return None
    return max(cands, key=lambda p: (p / "frames.json").stat().st_mtime)


def load_frames(run_dir: Path) -> list[dict[str, Any]]:
    return json.loads((run_dir / "frames.json").read_text(encoding="utf-8"))
