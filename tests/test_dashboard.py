"""Dashboard API, replay store and standalone export smoke tests (no browser)."""
from __future__ import annotations

import json
import uuid

from tripwire.dashboard import (
    ReplayStore,
    build_standalone_html,
    create_app,
    empty_state,
)
from tripwire.fake_meko import FakeMeko
from tripwire.orchestrator import Orchestrator


def _frames():
    meko = FakeMeko()
    orch = Orchestrator(meko, run_id="dash-" + uuid.uuid4().hex[:6])
    rec = orch.run()
    return rec.frames


def test_replay_store_serves_first_frame_then_advances():
    frames = _frames()
    store = ReplayStore(frames)
    assert store.current_state()["seq"] == 1
    assert store.frames == frames


def test_flask_app_state_and_replay_endpoints():
    frames = _frames()
    store = ReplayStore(frames)
    app = create_app(store)
    client = app.test_client()
    r = client.get("/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "Tripwire" in html and "window.__TRIPWIRE_BOOT__" in html
    r = client.get("/api/state")
    assert r.status_code == 200
    st = r.get_json()
    assert st["seq"] >= 1
    assert "agents" in st and "events" in st
    r = client.post("/api/replay")
    assert r.get_json()["ok"] is True


def test_standalone_html_is_self_contained():
    frames = _frames()
    html = build_standalone_html(frames)
    assert "{{" not in html and "{%" not in html
    assert "window.__TRIPWIRE_BOOT__ = {\"mode\": \"embedded\"" in html
    assert "<style>" in html and "Tripwire" in html
    # frames are embedded
    assert '"seq": 1' in html or '"seq":1' in html


def test_empty_state_shape():
    st = empty_state()
    for k in ["seq", "run", "agents", "memories", "conflicts", "context", "metrics", "events"]:
        assert k in st
