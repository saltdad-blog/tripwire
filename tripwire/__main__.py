"""CLI entry point: python -m tripwire <run|serve|standalone|hook>."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = ROOT / "runs"

from .dashboard import (  # noqa: E402
    LiveStore,
    ReplayStore,
    build_standalone_html,
    create_app,
    latest_run_dir,
    load_frames,
)
from .fake_meko import FakeMeko  # noqa: E402
from .guard import Guard  # noqa: E402
from .meko_client import MekoClient  # noqa: E402
from .models import Action  # noqa: E402
from .orchestrator import Orchestrator, RunRecorder  # noqa: E402
from .scenario import PROJECT  # noqa: E402


def _require_models() -> None:
    try:
        import flask  # noqa: F401
    except ImportError:
        sys.exit("Flask is missing. Run: pip install -r requirements.txt")


def _save_run(orch: Orchestrator, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    orch.rec.save(out_dir)
    (out_dir / "report.md").write_text(orch.report_md, encoding="utf-8")
    (out_dir / "scar_ledger.json").write_text(
        json.dumps(orch.ledger, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "meko_trace.json").write_text(
        json.dumps(orch.rec.state.get("meko_trace"), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _meko_or_exit(fake: bool):
    if fake:
        m = FakeMeko()
        m.datapack_create("tripwire-fake")
        return m
    client = MekoClient()
    if not client.health():
        sys.exit(
            f"Meko is not reachable at {client.url}\n"
            "Start it with:  meko start\n"
            "(or run with --fake to use the in-memory stand-in)"
        )
    if not client.token:
        sys.exit("No Meko token found: set MEKO_TOKEN or install Meko locally (~/.meko/client.token).")
    return client


def cmd_run(args: argparse.Namespace) -> None:
    _require_models()
    meko = _meko_or_exit(args.fake)
    run_id = args.run_id or datetime.now().strftime("%Y%m%d-%H%M%S")
    rec = RunRecorder(run_id, PROJECT)
    orch = Orchestrator(meko, recorder=rec, run_id=run_id)
    orch.run()
    out = (Path(args.out) if args.out else RUNS_DIR) / run_id
    _save_run(orch, out)
    m = rec.state["metrics"]
    print(f"run        {run_id}  ({'fake' if args.fake else meko.mode} Meko)")
    print(f"datapack   {rec.state['run']['datapack_name']}  {rec.state['run']['datapack_id']}")
    print(f"events     {len(rec.events)}   frames {len(rec.frames)}")
    print(f"guard      checks={m['guard_checks']} blocked={m['blocked']} rerouted={m['rerouted']} allowed={m['allowed']}")
    print(f"memory     scars={m['scars']} conflicts={m['conflicts']} resolved={m['resolved']} promoted={m['promoted']}")
    print(f"first block {m['first_block_ms']} ms · Meko search p50 {m.get('meko_search_p50_ms')} ms · MCP calls {m.get('mcp_calls')}")
    print(f"output     {out}")
    if args.serve:
        _serve_replay(out, args.port, args.host)


def _serve_replay(run_dir: Path, port: int, host: str) -> None:
    frames = load_frames(run_dir)
    store = ReplayStore(frames)
    app = create_app(store)
    print(f"Tripwire dashboard (replay of {run_dir.name}) → http://{host}:{port}")
    print("Open it in a browser. The replay starts when the page first loads. Ctrl+C to stop.")
    app.run(host=host, port=port, threaded=True, use_reloader=False)


def cmd_serve(args: argparse.Namespace) -> None:
    _require_models()
    if args.live:
        def runner(publish):
            client = MekoClient()
            if not client.health():
                raise RuntimeError(f"Meko is not reachable at {client.url}. Start it with `meko start`.")
            run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
            rec = RunRecorder(run_id, PROJECT)
            rec.on_frame = publish
            orch = Orchestrator(client, recorder=rec, run_id=run_id)
            orch.run()
            _save_run(orch, RUNS_DIR / run_id)
            return orch

        store = LiveStore(runner)
        app = create_app(store)
        print(f"Tripwire dashboard (LIVE against Meko) → http://{args.host}:{args.port}")
        store.start()
        app.run(host=args.host, port=args.port, threaded=True, use_reloader=False)
        return
    run_dir = Path(args.run) if args.run else latest_run_dir()
    if not run_dir or not (run_dir / "frames.json").exists():
        sys.exit("No recorded run found. Run `python -m tripwire run` first (with Meko up).")
    _serve_replay(run_dir, args.port, args.host)


def cmd_standalone(args: argparse.Namespace) -> None:
    run_dir = Path(args.run) if args.run else latest_run_dir()
    if not run_dir or not (run_dir / "frames.json").exists():
        sys.exit("No recorded run found.")
    frames = load_frames(run_dir)
    html = build_standalone_html(frames)
    out = Path(args.out) if args.out else ROOT / "demo.html"
    out.write_text(html, encoding="utf-8")
    print(f"standalone dashboard → {out}  ({len(frames)} frames, {len(html)//1024} KB)")


def cmd_hook(args: argparse.Namespace) -> None:
    raw = sys.stdin.read()
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        sys.exit("hook expects a JSON object on stdin")
    if not data.get("command"):
        sys.exit('hook needs {"command": "..."} on stdin')
    client = MekoClient(datapack_id=data.get("datapack_id") or os.environ.get("MEKO_DATAPACK_ID"))
    if not client.health():
        sys.exit(f"Meko is not reachable at {client.url}")
    project = data.get("project", PROJECT)
    action = Action(
        agent=data.get("agent", "agent"),
        kind=data.get("kind", "bash"),
        command=data["command"],
        intent=data.get("intent", ""),
        paths=data.get("paths", []),
        project=project,
    )
    conv = data.get("conversation_id") or os.environ.get("TRIPWIRE_CONVERSATION_ID") or "tripwire-hook"
    agent_id = data.get("agent_id") or f"{action.agent}:{project}"
    d = Guard(client, project).check(action, conv, agent_id)
    print(json.dumps(d.to_dict(), ensure_ascii=False, indent=2))
    sys.exit(2 if d.verdict == "block" else 0)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tripwire", description="Shared failure memory for parallel coding agents (Meko)")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run the shop-api scenario once and save the run")
    r.add_argument("--fake", action="store_true", help="use the in-memory Meko stand-in (no daemon)")
    r.add_argument("--run-id", default=None)
    r.add_argument("--out", default=None, help="output directory (default: runs/)")
    r.add_argument("--serve", action="store_true", help="open the dashboard on the recorded run")
    r.add_argument("--port", type=int, default=8787)
    r.add_argument("--host", default="127.0.0.1")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("serve", help="serve the dashboard (replay of a recorded run, or live against Meko)")
    s.add_argument("--run", default=None, help="run directory (default: latest in runs/)")
    s.add_argument("--live", action="store_true", help="run live against Meko (needs `meko start`)")
    s.add_argument("--port", type=int, default=8787)
    s.add_argument("--host", default="127.0.0.1")
    s.set_defaults(func=cmd_serve)

    st = sub.add_parser("standalone", help="export a single self-contained HTML dashboard (demo.html)")
    st.add_argument("--run", default=None)
    st.add_argument("--out", default=None)
    st.set_defaults(func=cmd_standalone)

    h = sub.add_parser("hook", help="pre-action hook: reads {agent,command,intent,paths} JSON on stdin; exit 2 = block")
    h.set_defaults(func=cmd_hook)
    return p


def main(argv=None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
