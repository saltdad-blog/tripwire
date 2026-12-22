/* Tripwire dashboard: one render path for live, replay and embedded modes. */
(function () {
  "use strict";

  var boot = window.__TRIPWIRE_BOOT__ || { mode: "replay" };
  var AGENT_ORDER = ["migrator", "api", "tests"];

  var lastSeq = -1;
  var lastState = null;
  var lastHandoffSeq = -1;
  var seenScars = {};
  var traceBySeq = {};
  var renderedTraceKey = "";
  var pinnedTrace = null;
  var embeddedIndex = 0;
  var embeddedTimer = null;

  var EMBED_DELAYS = {
    datapack_created: 0.25, conversations_created: 0.25, knowledge_indexed: 0.45,
    agent_action: 0.45, guard_allow: 0.40, action_result: 0.55, scar_added: 0.70,
    conflict_detected: 0.55, guard_block: 1.70, agent_reroute: 0.50,
    conflict_resolved: 1.30, memory_promoted: 0.80, artifact_saved: 0.60, summary: 1.40,
    post_promotion_check: 0.80
  };

  var TYPE_META = {
    datapack_created: ["SETUP", ""],
    conversations_created: ["SETUP", ""],
    knowledge_indexed: ["KNOWLEDGE", ""],
    agent_action: ["AGENT", ""],
    guard_allow: ["GUARD", ""],
    guard_block: ["BLOCK", ""],
    guard_warn: ["WARN", ""],
    agent_reroute: ["REROUTE", ""],
    action_result: ["RESULT", ""],
    scar_added: ["SCAR", ""],
    conflict_detected: ["CONFLICT", ""],
    conflict_resolved: ["RULING", ""],
    memory_promoted: ["PROMOTE", ""],
    artifact_saved: ["ARTIFACT", ""],
    post_promotion_check: ["RECHECK", ""],
    summary: ["SUMMARY", ""]
  };

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function fmtInline(s) {
    return esc(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  }
  function fmtMs(v) {
    if (v == null || isNaN(v)) return "—";
    var n = Number(v);
    return n >= 100 ? Math.round(n).toString() : (Math.round(n * 10) / 10).toString();
  }
  function toolOf(state, key) {
    var a = state.agents && state.agents[key];
    return a ? a.tool : "";
  }

  /* ---------------- left column ---------------- */
  function renderAgents(state) {
    var keys = AGENT_ORDER.filter(function (k) { return state.agents && state.agents[k]; });
    Object.keys(state.agents || {}).forEach(function (k) { if (keys.indexOf(k) < 0) keys.push(k); });
    var html = keys.map(function (k) {
      var a = state.agents[k];
      var cmd = a.current ? "$ " + a.current : (a.status === "idle" ? "waiting for its turn" : "—");
      var meta = a.last_call_ms != null
        ? "guard " + fmtMs(a.last_call_ms) + " ms · meko " + fmtMs(a.last_meko_ms) + " ms"
        : "no guard call yet";
      return (
        '<div class="agent-card is-' + esc(a.status) + '">' +
          '<div class="agent-top">' +
            '<span class="agent-dot"></span>' +
            '<span class="agent-name">' + esc(a.name) + '</span>' +
            '<span class="agent-tool">' + esc(a.tool) + '</span>' +
            '<span class="agent-status">' + esc(a.status) + '</span>' +
          '</div>' +
          '<div class="agent-role">' + esc(a.role) + '</div>' +
          '<div class="agent-cmd' + (a.current ? "" : " placeholder") + '">' + fmtInline(cmd) + '</div>' +
          '<div class="agent-meta">' + esc(meta) + '</div>' +
        '</div>'
      );
    }).join("");
    $("agentList").innerHTML = html || '<div class="empty">No agents yet.</div>';
    $("agentCount").textContent = keys.length ? keys.length + " on one datapack" : "—";
  }

  function renderMetrics(state) {
    var m = state.metrics || {};
    var cards = [
      ["blocked", "Blocked", fmtMs(m.blocked), "accent-amber"],
      ["rerouted", "Rerouted", fmtMs(m.rerouted), ""],
      ["guard_checks", "Guard checks", fmtMs(m.guard_checks), ""],
      ["scars", "Scars written", fmtMs(m.scars), ""],
      ["first_block_ms", "First block", m.first_block_ms != null ? fmtMs(m.first_block_ms) + "<small>ms</small>" : "—", "accent-amber"],
      ["block_p50_ms", "Block p50", m.block_p50_ms != null ? fmtMs(m.block_p50_ms) + "<small>ms</small>" : "—", "accent-amber"],
      ["meko_search_p50_ms", "Meko search p50", m.meko_search_p50_ms != null ? fmtMs(m.meko_search_p50_ms) + "<small>ms</small>" : "—", "accent-teal"],
      ["mcp_calls", "MCP calls", fmtMs(m.mcp_calls), ""]
    ];
    var html = cards.map(function (c) {
      return '<div class="metric ' + c[3] + '"><div class="metric-val">' + c[2] + '</div><div class="metric-label">' + c[1] + '</div></div>';
    }).join("");
    html += '<div class="metric wide accent-teal"><div class="metric-label">Meko-est. tokens saved</div><div class="metric-val">' +
      (m.tokens_saved != null ? Number(m.tokens_saved).toLocaleString() : "—") + "</div></div>";
    $("metricsGrid").innerHTML = html;
    $("metricsMeta").textContent = state.summary ? "final" : (state.finished ? "final" : "live");
  }

  function renderContext(state) {
    var run = state.run || {};
    var ctx = state.context || {};
    var docs = (ctx.knowledge || []).map(function (d) { return '<span class="chip chip-teal">' + esc(d) + '</span>'; }).join("") || '<span class="ctx-val">—</span>';
    var convs = (ctx.conversations || []).map(function (c) { return '<span class="chip chip-blue">' + esc(c.tool || c.agent) + '</span>'; }).join("") || '<span class="ctx-val">—</span>';
    var arts = (ctx.artifacts || []).map(function (a) { return '<span class="chip chip-violet">' + esc(a) + '</span>'; }).join("") || '<span class="ctx-val">—</span>';
    var mems = (state.memories || []);
    var promoted = mems.filter(function (m) { return m.promoted; }).length;
    var errs = (state.metrics || {}).mcp_errors;
    var rows = [
      ["Datapack", '<span class="ctx-val">' + esc(run.datapack_name || "—") + (run.datapack_id ? '<br>' + esc(String(run.datapack_id).slice(0, 8)) + "…" : "") + '</span>'],
      ["Knowledge", '<span class="ctx-chips">' + docs + "</span>"],
      ["Sessions", '<span class="ctx-chips">' + convs + "</span>"],
      ["Memory", '<span class="ctx-val">' + mems.length + " scars · " + promoted + " promoted</span>"],
      ["Artifacts", '<span class="ctx-chips">' + arts + "</span>"],
      ["Calls", '<span class="ctx-val">' + (ctx.calls || 0) + " MCP calls" + (errs != null ? " · " + errs + " errors" : "") + "</span>"],
      ["Mode", '<span class="ctx-val">' + esc(run.meko_mode || "—") + "</span>"]
    ];
    $("contextList").innerHTML = rows.map(function (r) {
      return '<div class="ctx-row"><span class="ctx-key">' + r[0] + "</span>" + r[1] + "</div>";
    }).join("");
  }

  /* ---------------- handoff rail ---------------- */
  function renderHandoff(state) {
    var rail = $("rail");
    var h = state.handoff;
    var rw = $("rewrite");
    if (!h) {
      $("railFromName").textContent = "—";
      $("railFromTool").textContent = "";
      $("railFromAction").textContent = "not yet";
      $("railScar").textContent = "—";
      $("railScarSub").textContent = "no scar yet";
      $("railScarAction").textContent = "";
      $("railToName").textContent = "—";
      $("railToTool").textContent = "";
      $("railToAction").textContent = "idle";
      $("blockMs").textContent = "—";
      $("verdictLabel").textContent = "PRE-ACTION BLOCK";
      $("verdictSub").textContent = "the command never ran";
      $("handoffNote").textContent = "waiting for the first scar…";
      $("headline").textContent = "Two agents. One command. One of them never runs it.";
      $("headline").className = "headline";
      $("rwOld").textContent = "—";
      $("rwNew").textContent = "—";
      $("rwCounter").textContent = "the action is rewritten before the tool call fires";
      rw.classList.remove("fire");
      $("heroLine").innerHTML = "Memory is written after the fact. Tripwire checks <strong>before</strong> the next command runs.";
      return;
    }
    $("railFromName").textContent = h.from;
    $("railFromTool").textContent = h.from_tool;
    $("railFromAction").textContent = "hit a wall on: " + h.command;
    $("railScar").textContent = h.scar_short;
    $("railScarSub").textContent = "shared scar · memory_add";
    $("railScarAction").textContent = "id " + String(h.scar_id || "").slice(0, 8) + "…";
    $("railToName").textContent = h.to;
    $("railToTool").textContent = h.to_tool;
    $("railToAction").textContent = "$ " + (h.reroute || "—");
    $("wireLabel1").textContent = "memory_add";
    $("wireLabel2").textContent = "context_search " + fmtMs(h.meko_ms) + " ms";
    $("blockMs").textContent = fmtMs(h.blocked_ms);
    $("verdictLabel").textContent = "BLOCKED → REROUTED";
    $("verdictSub").textContent = "learned " + fmtMs(h.learned_ago_ms) + " ms earlier";
    $("handoffNote").textContent = "handoff #" + (state.handoffs || []).length + " · " + (h.match_type || "") + " match · score " + (h.score != null ? h.score : "—");
    $("headline").innerHTML = fmtInline(h.headline || "");
    $("headline").className = "headline hot";
    $("rwOld").textContent = h.command || "—";
    $("rwNew").textContent = h.reroute || "—";
    $("rwCounter").textContent = h.counterfactual_text || "the action is rewritten before the tool call fires";
    $("heroLine").innerHTML =
      "<strong>" + esc(h.from) + "</strong> (" + esc(h.from_tool) + ") hit a wall and wrote <strong>" + esc(h.scar_short) + "</strong> to Meko. " +
      "<strong>" + fmtMs(h.learned_ago_ms) + " ms</strong> later <strong>" + esc(h.to) + "</strong> (" + esc(h.to_tool) + ") was about to run the same command. " +
      "Blocked in <strong>" + fmtMs(h.blocked_ms) + " ms</strong> and rewritten before it executed.";

    if (h.seq !== lastHandoffSeq) {
      lastHandoffSeq = h.seq;
      rail.classList.remove("fire");
      rw.classList.remove("fire");
      void rail.offsetWidth; /* restart CSS animations */
      rail.classList.add("fire");
      rw.classList.add("fire");
    }
  }

  /* ---------------- timeline ---------------- */
  function renderTimeline(state, prevSeq) {
    var evs = (state.events || []).slice().reverse();
    var html = evs.map(function (ev) {
      var meta = TYPE_META[ev.type] || [String(ev.type).toUpperCase(), ""];
      var cls = "tl-item t-" + ev.type;
      if (ev.type === "action_result") {
        cls += ev.data && ev.data.status === "failed" ? " is-failed" : " is-passed";
      }
      if (ev.data && ev.data.trace) {
        traceBySeq[ev.seq] = ev.data.trace;
        cls += " is-clickable";
      }
      if (prevSeq != null && prevSeq >= 0 && ev.seq > prevSeq) cls += " fresh";
      var agent = "";
      if (ev.agent && state.agents && state.agents[ev.agent]) {
        agent = '<span class="tl-agent">' + esc(ev.agent) + " · " + esc(toolOf(state, ev.agent)) + "</span>";
      }
      var traceBtn = (ev.data && ev.data.trace)
        ? '<button class="tl-trace-btn" type="button" data-seq="' + ev.seq + '">trace</button>' : "";
      var detailHtml;
      if (ev.type === "agent_reroute" && ev.data && ev.data.original && ev.data.reroute) {
        detailHtml =
          '<div class="cmd-diff">' +
            '<div class="diff-line diff-del"><span class="diff-sign">−</span><code>' + esc(ev.data.original) + '</code></div>' +
            '<div class="diff-line diff-add"><span class="diff-sign">+</span><code>' + esc(ev.data.reroute) + '</code></div>' +
          '</div>';
      } else {
        detailHtml = '<div class="tl-detail">' + fmtInline(ev.detail) + '</div>';
      }
      return (
        '<li class="' + cls + '" data-seq="' + ev.seq + '">' +
          '<div class="tl-time">t+' + Number(ev.t || 0).toFixed(2) + 's</div>' +
          '<div>' +
            '<div class="tl-head"><span class="tl-type">' + esc(meta[0]) + '</span>' + agent +
              '<span class="tl-title">' + fmtInline(ev.title) + '</span>' + traceBtn + '</div>' +
            detailHtml +
          '</div>' +
        '</li>'
      );
    }).join("");
    var tl = $("timeline");
    var wasNearTop = tl.scrollTop < 30;
    tl.innerHTML = html || '<li class="empty">Waiting for the run to start…</li>';
    if (wasNearTop) tl.scrollTop = 0;
  }

  /* ---------------- right column ---------------- */
  function renderTrace(trace, state) {
    var body = $("traceBody");
    if (!trace) {
      body.innerHTML = '<div class="empty">The trace of the latest guard decision appears here.</div>';
      $("traceMeta").textContent = "";
      return;
    }
    var tool = state && state.agents && state.agents[trace.agent] ? state.agents[trace.agent].tool : "";
    var steps = (trace.steps || []).map(function (s, i) {
      return (
        '<div class="trace-step k-' + esc(s.kind) + '">' +
          '<div class="trace-idx">' + (i + 1) + '</div>' +
          '<div><div class="trace-label">' + fmtInline(s.label) + '</div>' +
          '<div class="trace-text">' + esc(s.text || "") + '</div></div>' +
          '<div class="trace-step-ms">' + (s.ms != null ? fmtMs(s.ms) + " ms" : "") + '</div>' +
        '</div>'
      );
    }).join("");
    body.innerHTML =
      '<div class="trace-head">' +
        '<span class="trace-verdict v-' + esc(trace.verdict) + '">' + esc(String(trace.verdict).toUpperCase()) + '</span>' +
        '<span class="chip chip-blue">' + esc(trace.agent) + (tool ? " · " + esc(tool) : "") + '</span>' +
        (trace.memory_short ? '<span class="chip chip-amber">' + esc(trace.memory_short) + '</span>' : "") +
        '<span class="trace-ms-total">' + fmtMs(trace.total_ms) + '<small>ms total</small></span>' +
      '</div>' +
      '<div class="trace-cmd">$ ' + esc(trace.command) + '</div>' +
      steps;
    $("traceMeta").textContent = (trace.trace_id ? "trace " + trace.trace_id + " · " : "") + "Meko " + fmtMs(trace.meko_ms) + " ms · score " + (trace.score != null ? trace.score : "—");
  }

  function renderScars(state) {
    var mems = state.memories || [];
    var scars = mems.filter(function (m) { return m.kind === "scar"; });
    $("scarCount").textContent = scars.length ? scars.length + " scar" + (scars.length > 1 ? "s" : "") : "";
    if (!scars.length) {
      $("scarList").innerHTML = '<div class="empty">No scars yet.</div>';
      return;
    }
    var html = scars.map(function (m) {
      var fresh = !seenScars[m.id];
      seenScars[m.id] = true;
      return (
        '<div class="scar-card' + (fresh ? " fresh" : "") + '">' +
          '<div class="scar-top">' +
            '<span class="scar-label">' + esc(m.short) + '</span>' +
            '<span class="chip chip-amber">' + esc(m.severity) + '</span>' +
            (m.promoted ? '<span class="chip chip-teal">PROMOTED</span>' : "") +
            (m.superseded ? '<span class="chip chip-rose">SUPERSEDED</span>' : "") +
            '<span class="chip">' + esc(m.learned_by) + '</span>' +
          '</div>' +
          '<div class="scar-cmd">DO NOT: ' + esc(m.command_pattern) + '</div>' +
          '<div class="scar-work"><b>DO INSTEAD:</b> ' + esc(m.workaround) + '</div>' +
          '<div class="scar-ev">' + esc(m.evidence) + ' · memory_add ' + fmtMs(m.meko_ms) + ' ms · ' + esc(String(m.id).slice(0, 8)) + '…</div>' +
        '</div>'
      );
    }).join("");
    $("scarList").innerHTML = html;
  }

  function renderConflicts(state) {
    var conflicts = state.conflicts || [];
    $("conflictCount").textContent = conflicts.length ? conflicts.length + " tracked" : "";
    if (!conflicts.length) {
      $("conflictList").innerHTML = '<div class="empty">No conflicts yet.</div>';
      return;
    }
    var html = conflicts.map(function (c) {
      var a = c.claim_a || {}, b = c.claim_b || {};
      var aHead = (a.source === "knowledge_base" ? "KNOWLEDGE · unverified" : "MEMORY") + " · " + (a.label || "");
      var bHead = (b.source === "knowledge_base" ? "KNOWLEDGE" : "MEMORY · verified") + " · " + (b.label || "") + (b.evidence ? " · " + b.evidence : "");
      return (
        '<div class="conflict-card' + (c.status === "resolved" ? " resolved" : "") + '">' +
          '<div class="conflict-title">' + esc(c.title) + '</div>' +
          '<div class="claim claim-a"><div class="claim-head">' + esc(aHead) + '</div><div class="claim-text">' + esc(a.text_short || a.text || "") + '</div></div>' +
          '<div class="claim claim-b"><div class="claim-head">' + esc(bHead) + '</div><div class="claim-text">' + esc(b.text || "") + '</div></div>' +
          '<div class="conflict-rule"><b>Rule:</b> ' + esc(c.rule || "") + '</div>' +
          '<div class="conflict-res">' + esc(c.resolution || "Awaiting resolution…") + '</div>' +
          '<div class="conflict-foot">' +
            '<span class="chip ' + (c.status === "resolved" ? "chip-green" : "chip-amber") + '">' + esc(String(c.status).toUpperCase()) + '</span>' +
            (c.promoted ? '<span class="chip chip-teal">PROMOTED</span>' : "") +
            (c.ruling_memory_id ? '<span class="chip chip-violet">RULING</span>' : "") +
          '</div>' +
        '</div>'
      );
    }).join("");
    $("conflictList").innerHTML = html;
  }

  function renderHeader(state) {
    var run = state.run || {};
    $("pillMekoText").textContent = "Meko · " + (run.meko_mode || "local") + " · " + (run.datapack_name || "—");
    var phase = $("pillPhase");
    phase.textContent = state.error ? "error" : (state.phase || "waiting");
    phase.className = "pill" + (state.phase === "run" ? " pill-phase-live" : (state.phase === "done" ? " pill-phase-done" : ""));
    $("footRun").textContent = "run " + (run.id || "—") + " · " + (run.project || "—");
    $("footMeko").textContent = state.error ? ("error: " + state.error) : ("Meko " + (run.meko_url || "—"));
  }

  function render(state, prevSeq) {
    var prev = prevSeq;
    renderHeader(state);
    renderAgents(state);
    renderMetrics(state);
    renderContext(state);
    renderHandoff(state);
    renderTimeline(state, prev);
    renderScars(state);
    renderConflicts(state);

    var trace = pinnedTrace || state.trace;
    var key = trace ? [trace.agent, trace.command, trace.verdict, trace.total_ms, trace.outcome].join("|") : "";
    if (key !== renderedTraceKey) {
      renderedTraceKey = key;
      renderTrace(trace, state);
    }
  }

  function applyState(state) {
    if (!state) return;
    lastState = state;
    if (state.seq < lastSeq) resetLocalView();
    var prev = lastSeq;
    render(state, prev);
    lastSeq = state.seq;
  }

  function resetLocalView() {
    lastSeq = -1;
    lastHandoffSeq = -1;
    seenScars = {};
    traceBySeq = {};
    renderedTraceKey = "";
    pinnedTrace = null;
    $("rail").classList.remove("fire");
    $("timeline").innerHTML = "";
  }

  /* ---------------- actions ---------------- */
  function onTimelineClick(ev) {
    var btn = ev.target.closest(".tl-trace-btn");
    var item = ev.target.closest(".tl-item.is-clickable");
    var seq = btn ? Number(btn.getAttribute("data-seq")) : (item ? Number(item.getAttribute("data-seq")) : null);
    if (seq != null && traceBySeq[seq]) {
      pinnedTrace = traceBySeq[seq];
      renderedTraceKey = "";
      var st = lastState;
      if (st) render(st, lastSeq);
      Array.prototype.forEach.call(document.querySelectorAll(".tl-item.is-selected"), function (el) {
        el.classList.remove("is-selected");
      });
      if (item) item.classList.add("is-selected");
    }
  }

  async function pollLoop() {
    if (boot.mode === "embedded") return;
    try {
      var res = await fetch("/api/state", { cache: "no-store" });
      if (res.ok) applyState(await res.json());
    } catch (e) { /* keep polling */ }
    setTimeout(pollLoop, 140);
  }

  function embedDelay(frame) {
    var st = frame.state || {};
    var evs = st.events || [];
    var ev = evs[evs.length - 1] || {};
    var d = EMBED_DELAYS[ev.type] || 0.45;
    if (ev.type === "guard_block") d = (ev.data && ev.data.hero) ? 2.2 : 1.4;
    if (ev.type === "action_result") d = (ev.data && ev.data.status === "failed") ? 0.95 : 0.55;
    return d * 1000;
  }

  function startEmbedded() {
    clearTimeout(embeddedTimer);
    resetLocalView();
    var frames = boot.frames || [];
    embeddedIndex = 0;
    function step() {
      if (embeddedIndex >= frames.length) return;
      applyState(frames[embeddedIndex].state);
      var d = embedDelay(frames[embeddedIndex]);
      embeddedIndex++;
      embeddedTimer = setTimeout(step, d);
    }
    step();
  }

  function wireEvents() {
    $("timeline").addEventListener("click", onTimelineClick);
    $("btnReplay").addEventListener("click", function () { triggerReplay(); });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "r" || ev.key === "R") {
        var tag = (ev.target && ev.target.tagName) || "";
        if (tag !== "INPUT" && tag !== "TEXTAREA") triggerReplay();
      }
    });
  }

  async function triggerReplay() {
    if (boot.mode === "embedded") { startEmbedded(); return; }
    try { await fetch("/api/replay", { method: "POST" }); } catch (e) {}
  }

  wireEvents();
  if (boot.mode === "embedded") startEmbedded(); else pollLoop();
})();
