// The "Realitas Neo — Narrative" window in a browser: map strip, story stream, typing box,
// plus Frank's private box. Server text is only ever set with textContent.
// Nothing here starts a run or a turn on its own: only a typed "start" or a typed answer does.
(() => {
  "use strict";

  const state = {
    signedIn: false,
    csrf: null,
    theme: null,
    epoch: null,
    after: 0,
    version: null,
    vessel: "",
    mapState: {},
    mapKey: "",
    waiting: false,
    requestId: null,
    run: { state: "idle" },
    runStarted: null,
    calls: 0,
    terminalAfter: 0,
    note: "",
    noteTimer: null,
    loops: 0,
  };
  const TERMINAL_LINES = 400;
  const $ = (id) => document.getElementById(id);
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  async function api(method, path, body) {
    const options = { method, credentials: "same-origin", headers: {} };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    if (method !== "GET" && state.csrf) options.headers["X-CSRF-Token"] = state.csrf;
    const response = await fetch(path, options);
    let data = null;
    try { data = await response.json(); } catch (e) { data = null; }
    if (response.status === 401 && path !== "/api/login") showLogin();
    return { status: response.status, ok: response.ok, data };
  }

  // -- signing in ------------------------------------------------------------------------

  function showLogin() {
    state.signedIn = false;
    state.csrf = null;
    $("app").hidden = true;
    $("login").hidden = false;
  }

  async function enter() {
    state.signedIn = true;
    $("login").hidden = true;
    $("app").hidden = false;
    const theme = await api("GET", "/api/theme");
    if (!theme.ok) return;
    applyTheme(theme.data);
    state.loops += 1;
    storyLoop(state.loops);
    privateLoop(state.loops);
  }

  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("login-error").textContent = "";
    const reply = await api("POST", "/api/login", {
      email: $("login-email").value,
      password: $("login-password").value,
      stay_signed_in: $("login-stay").checked,
    });
    $("login-password").value = "";
    if (reply.ok) {
      state.csrf = reply.data.csrf_token;
      enter();
    } else if (reply.status === 429) {
      $("login-error").textContent = "Too many wrong passwords. Try again in 15 minutes.";
    } else {
      $("login-error").textContent = "Wrong email or password.";
    }
  });

  $("logout").addEventListener("click", async () => {
    await api("POST", "/api/logout");
    showLogin();
  });

  // -- the window's look -------------------------------------------------------------------

  function applyTheme(theme) {
    state.theme = theme;
    const root = document.documentElement.style;
    for (const [name, value] of Object.entries(theme.chrome)) root.setProperty("--" + name, value);
    for (const [name, value] of Object.entries(theme.inline)) root.setProperty("--" + name, value);
    root.setProperty("--prompt", theme.types.prompt.color);
    root.setProperty("--user_input", theme.types.user_input.color);
    root.setProperty("--font", theme.fonts.map((f) => `"${f}"`).join(", ") + ", monospace");
    drawMap();
  }

  function vesselLabel() {
    return state.vessel || "You";
  }

  function block(message) {
    const types = state.theme.types;
    const look = types[message.type] || types.narrator;
    const el = document.createElement("div");
    if (message.type === "separator") {
      el.className = "sep";
      const line = document.createElement("div");
      line.className = "sep-line";
      line.style.background = look.color;
      el.appendChild(line);
      return el;
    }
    el.className = "msg msg-" + message.type;
    if (look.tint) el.style.background = look.tint;
    if (look.accent) {
      const accent = document.createElement("span");
      accent.className = "accent";
      accent.style.background = look.accent;
      el.appendChild(accent);
    }
    if (look.label) {
      const label = document.createElement("div");
      label.className = "label";
      label.style.color = look.accent || look.color;
      if (look.label === state.theme.vessel_marker) {
        label.dataset.vessel = "1";
        label.textContent = vesselLabel();
      } else {
        label.textContent = look.label;
      }
      el.appendChild(label);
    }
    const text = document.createElement("div");
    text.className = "text";
    text.style.color = look.color;
    text.textContent = message.text;
    el.appendChild(text);
    return el;
  }

  // -- the story stream --------------------------------------------------------------------

  async function storyLoop(loop) {
    while (state.signedIn && loop === state.loops) {
      const query = new URLSearchParams({ after: String(state.after) });
      if (state.epoch !== null) query.set("epoch", String(state.epoch));
      if (state.version !== null) {
        query.set("version", String(state.version));
        query.set("wait", "25");
      }
      try {
        const reply = await api("GET", "/api/story?" + query.toString());
        if (reply.ok) applyStory(reply.data);
        else await sleep(2000);
      } catch (e) {
        await sleep(2000);
      }
    }
  }

  function applyStory(data) {
    const feed = $("feed");
    const atBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 40;
    if (data.epoch !== state.epoch) {
      feed.textContent = "";
      state.epoch = data.epoch;
    }
    for (const message of data.messages) feed.appendChild(block(message));
    while (feed.childElementCount > state.theme.max_messages) feed.removeChild(feed.firstElementChild);
    state.after = data.last_seq;
    state.version = data.version;
    if (data.vessel_name !== state.vessel) {
      state.vessel = data.vessel_name;
      for (const label of feed.querySelectorAll("[data-vessel]")) label.textContent = vesselLabel();
    }
    const mapKey = JSON.stringify(data.map_state || {});
    if (mapKey !== state.mapKey) {
      state.mapKey = mapKey;
      state.mapState = data.map_state || {};
      drawMap();
    }
    state.waiting = Boolean(data.waiting);
    state.requestId = data.request_id;
    state.run = data.run || { state: "idle" };
    if (state.run.started_at !== state.runStarted) {
      state.runStarted = state.run.started_at;
      state.calls = 0;
      $("calls").textContent = "";
      $("terminal").textContent = "";
    }
    renderHeader();
    if (atBottom && data.messages.length) feed.scrollTop = feed.scrollHeight;
  }

  function renderHeader() {
    const status = $("status");
    const box = $("typing-box");
    $("dot").classList.toggle("waiting", state.waiting);
    box.classList.toggle("active", state.waiting);
    status.style.color = "";
    if (state.note) {
      status.textContent = state.note;
      status.style.color = "var(--STATUS_COLOR)";
    } else if (state.waiting) {
      status.textContent = state.vessel ? `Your turn, ${state.vessel}.` : "Your turn.";
      status.style.color = "var(--waiting)";
    } else if (state.run.state !== "running") {
      status.textContent = "Type start to begin.";
      status.style.color = "var(--STATUS_COLOR)";
    } else {
      status.textContent = "";
    }
    $("stop").hidden = state.run.state !== "running";
  }

  function note(text) {
    state.note = text;
    clearTimeout(state.noteTimer);
    state.noteTimer = setTimeout(() => { state.note = ""; renderHeader(); }, 4000);
    renderHeader();
  }

  // -- the typing box ----------------------------------------------------------------------

  $("typing").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("typing-input");
    const text = input.value;
    if (state.waiting && state.requestId !== null) {
      const requestId = state.requestId;
      state.waiting = false;          // one answer per request; the next poll shows the truth
      renderHeader();
      const reply = await api("POST", "/api/input", { request_id: requestId, text });
      if (reply.ok) input.value = "";
      else if (reply.status !== 401) note("Not sent: the simulation was not waiting for this.");
      return;
    }
    if (state.run.state === "running") return;   // busy: keep the text, nothing is asked yet
    if (text.trim().toLowerCase() !== "start") {
      note("Type start to begin.");
      return;
    }
    const reply = await api("POST", "/api/start", { text });
    if (reply.ok) input.value = "";
    else if (reply.status !== 401) note((reply.data && reply.data.detail) || "Could not start.");
  });

  $("stop").addEventListener("click", async () => {
    if (!window.confirm("Stop the running simulation?")) return;
    await api("POST", "/api/stop");
  });

  // -- the map strip (NarrativeDisplayServer._draw_map) -------------------------------------

  function drawMap() {
    const theme = state.theme;
    const canvas = $("map");
    if (!theme) return;
    const sizes = theme.sizes;
    const ratio = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || sizes.DEFAULT_W;
    const h = sizes.MAP_H;
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
    const g = canvas.getContext("2d");
    g.setTransform(ratio, 0, 0, ratio, 0, 0);
    const font = theme.fonts.map((f) => `"${f}"`).join(", ") + ", monospace";
    g.font = `bold ${sizes.FONT_LABEL}px ${font}`;
    const labelLine = Math.round(sizes.FONT_LABEL * 1.2);

    g.fillStyle = theme.chrome.MAP_BG;
    g.fillRect(0, 0, w, h);
    const s = state.mapState || {};
    if (Object.keys(s).length === 0) {
      g.fillStyle = theme.inline.map_placeholder;
      g.textBaseline = "middle";
      g.fillText("[ Awaiting map data... ]", sizes.PAD, h / 2);
      return;
    }
    const pad = sizes.MAP_PAD;
    const name = String(s.location_name ?? "Unknown Location");
    const mapW = Number(s.width ?? 20);
    const mapH = Number(s.height ?? 20);
    g.fillStyle = theme.inline.map_location;
    g.textBaseline = "top";
    g.fillText(name.toUpperCase(), sizes.PAD, pad);

    const areaT = pad + labelLine + 4 + 4;
    const areaL = pad;
    const areaW = w - pad * 2;
    const areaH = h - areaT - pad;
    if (!(mapW > 0 && mapH > 0 && areaW > 0 && areaH > 0)) return;
    const scale = Math.min(areaW / mapW, areaH / mapH);
    const drawnW = mapW * scale;
    const drawnH = mapH * scale;
    const offX = areaL + (areaW - drawnW) / 2;
    const offY = areaT + (areaH - drawnH) / 2;
    const toScreen = (x, y) => [Math.trunc(offX + Number(x || 0) * scale), Math.trunc(offY + Number(y || 0) * scale)];

    g.fillStyle = theme.chrome.MAP_FLOOR;
    g.fillRect(Math.trunc(offX), Math.trunc(offY), Math.trunc(drawnW), Math.trunc(drawnH));
    g.strokeStyle = theme.chrome.MAP_WALL;
    g.lineWidth = 2;
    g.strokeRect(Math.trunc(offX) + 1, Math.trunc(offY) + 1, Math.trunc(drawnW) - 2, Math.trunc(drawnH) - 2);

    g.fillStyle = theme.inline.map_obstacle;
    for (const obstacle of Object.values(s.obstacles || {})) {
      const [ox, oy] = toScreen(obstacle.x, obstacle.y);
      const ow = Math.max(4, Math.trunc(Number(obstacle.width ?? 2) * scale));
      const oh = Math.max(4, Math.trunc(Number(obstacle.height ?? 2) * scale));
      g.fillRect(ox, oy, ow, oh);
    }

    const radius = Math.max(3, Math.min(8, Math.trunc(scale * 0.8)));
    for (const actor of Object.values(s.actors || {})) {
      const [ax, ay] = toScreen(actor.x, actor.y);
      g.beginPath();
      g.arc(ax, ay, radius, 0, Math.PI * 2);
      g.fillStyle = theme.actors[actor.type ?? "nua"] || theme.actor_other;
      g.fill();
      g.lineWidth = 1;
      g.strokeStyle = theme.chrome.MAP_WALL;
      g.stroke();
      g.fillStyle = theme.inline.map_actor_name;
      g.textBaseline = "middle";
      g.fillText(String(actor.name ?? "?").slice(0, 10), ax + radius + 2, ay);
    }
  }

  window.addEventListener("resize", () => drawMap());

  // -- Frank's private box -----------------------------------------------------------------

  function seconds(value) {
    return typeof value === "number" ? `${value.toFixed(2)} s` : "? s";
  }

  function money(call) {
    return typeof call.cost_usd === "number" ? `$${call.cost_usd.toFixed(6)}` : "cost unknown";
  }

  function part(parent, title, text, className) {
    const head = document.createElement("div");
    head.className = "part-title";
    head.textContent = title;
    const body = document.createElement("pre");
    if (className) body.className = className;
    body.textContent = text == null || text === "" ? "(none)" : String(text);
    parent.appendChild(head);
    parent.appendChild(body);
  }

  function callView(call) {
    const view = document.createElement("details");
    view.className = "call";
    const head = document.createElement("summary");
    const turn = call.turn ? `turn ${call.turn}` : "start-up";
    head.textContent = `#${call.number}  ${turn}  ${call.time || "?"}  ${seconds(call.duration_s)}  ${money(call)}  ` +
      `${call.finish_reason || "-"}\n${call.caller || ""}`;
    view.appendChild(head);

    const usage = call.usage || {};
    const facts = document.createElement("div");
    facts.className = "facts";
    facts.textContent = [
      `model: ${call.model}`,
      `thinking setting: ${call.thinking_setting ?? "model default"}`,
      `answer limit: ${call.answer_limit ?? "none"}, limit sent: ${call.limit_sent ?? "none"}`,
      `tokens: prompt ${usage.prompt_tokens ?? "?"}, completion ${usage.completion_tokens ?? "?"}`,
      `cost: ${money(call)} (${call.cost_source})`,
      call.error ? `error: ${call.error}` : "",
    ].filter(Boolean).join("\n");
    view.appendChild(facts);

    const request = document.createElement("details");
    const requestHead = document.createElement("summary");
    const messages = Array.isArray(call.messages) ? call.messages : [];
    requestHead.textContent = `Request (${messages.length} message${messages.length === 1 ? "" : "s"})`;
    request.appendChild(requestHead);
    for (const message of messages) {
      const role = document.createElement("div");
      role.className = "role";
      role.textContent = (message && message.role) || "?";
      const content = document.createElement("pre");
      const value = message ? message.content : null;
      content.textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
      request.appendChild(role);
      request.appendChild(content);
    }
    view.appendChild(request);
    part(view, "Thinking", call.thinking, "thinking");
    part(view, "Answer", call.answer, "answer");
    return view;
  }

  async function privateLoop(loop) {
    while (state.signedIn && loop === state.loops) {
      if (!document.hidden && state.runStarted) {
        try {
          const calls = await api("GET", `/api/thinking?after=${state.calls}`);
          if (calls.ok) {
            for (const call of calls.data.calls) {
              $("calls").appendChild(callView(call));
              state.calls = Math.max(state.calls, call.number);
            }
          }
          const terminal = await api("GET", `/api/terminal?after=${state.terminalAfter}`);
          if (terminal.ok) {
            const pre = $("terminal");
            const stick = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
            for (const line of terminal.data.lines) pre.appendChild(document.createTextNode(line.text + "\n"));
            while (pre.childNodes.length > TERMINAL_LINES) pre.removeChild(pre.firstChild);
            state.terminalAfter = terminal.data.last_seq;
            if (stick) pre.scrollTop = pre.scrollHeight;
          }
        } catch (e) {
          // try again on the next round
        }
      }
      await sleep(3000);
    }
  }

  // -- start-up: a remembered session goes straight in ----------------------------------

  (async () => {
    const me = await api("GET", "/api/me");
    if (me.ok) {
      state.csrf = me.data.csrf_token;
      enter();
    } else {
      showLogin();
    }
  })();
})();
