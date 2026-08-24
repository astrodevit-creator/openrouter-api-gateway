/* OpenRouter Free Gateway — Dashboard SPA (vanilla JS, no build step). */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

let state = { view: "overview", authed: false };

// ---------- API helpers ----------
async function api(path, opts = {}) {
  const res = await fetch(path, Object.assign({ credentials: "same-origin" }, opts));
  if (res.status === 401 && path.startsWith("/api/admin")) {
    // session expired
    showAuth();
    throw new Error("unauthenticated");
  }
  let data = null;
  try { data = await res.json(); } catch (e) {}
  if (!res.ok) {
    const msg = (data && (data.detail || (data.error && data.error.message))) || ("HTTP " + res.status);
    throw new Error(msg);
  }
  return data;
}
function toast(msg, ok = true) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (ok ? "" : " error-box");
  t.classList.remove("hidden");
  setTimeout(() => t.classList.add("hidden"), 3200);
}

// ---------- Auth flow ----------
async function boot() {
  try {
    const s = await api("/api/setup-status");
    window.__setup = s;
    if (s.admin_exists) {
      setupLoginMode(false);
    } else {
      setupLoginMode(true);
    }
    showAuth();
  } catch (e) {
    showAuth();
  }
}
function setupLoginMode(isOnboard) {
  window.__onboard = isOnboard;
  $("#auth-subtitle").textContent = isOnboard ? "Create your admin account & connect OpenRouter" : "Sign in to your gateway";
  $("#auth-submit").textContent = isOnboard ? "Create & Connect" : "Sign in";
  $("#onboard-fields").classList.toggle("hidden", false);
  $("#key-label").classList.toggle("hidden", !isOnboard);
  $("#auth-key").classList.toggle("hidden", !isOnboard);
  $("#key-hint").classList.toggle("hidden", !isOnboard);
}

async function submitAuth() {
  const email = $("#auth-email").value.trim();
  const password = $("#auth-password").value;
  $("#auth-error").classList.add("hidden");
  $("#auth-success").classList.add("hidden");
  try {
    if (window.__onboard) {
      const key = $("#auth-key").value.trim();
      if (!key) throw new Error("OpenRouter key is required for first setup");
      await api("/api/admin/onboard", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password, openrouter_key: key }) });
      $("#auth-success").textContent = "Setup complete! Loading dashboard…";
      $("#auth-success").classList.remove("hidden");
    } else {
      await api("/api/admin/login", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }) });
    }
    state.authed = true;
    showApp();
  } catch (e) {
    $("#auth-error").textContent = e.message;
    $("#auth-error").classList.remove("hidden");
  }
}

function showAuth() {
  $("#auth-screen").classList.remove("hidden");
  $("#main-app").classList.add("hidden");
}
function showApp() {
  $("#auth-screen").classList.add("hidden");
  $("#main-app").classList.remove("hidden");
  loadConnectionBadge();
  renderBanner();
  navigate("overview");
}

// ---------- Navigation ----------
function navigate(view) {
  state.view = view;
  $$(".nav-item").forEach(n => n.classList.toggle("active", n.dataset.view === view));
  const titles = { overview: "Overview", models: "Models", usage: "Usage", logs: "Requests", keys: "API Keys", settings: "Settings" };
  $("#view-title").textContent = titles[view] || view;
  const c = $("#view-container");
  c.innerHTML = '<div class="empty">Loading…</div>';
  ({
    overview: renderOverview, models: renderModels, chat: renderChat, usage: renderUsage,
    logs: renderLogs, keys: renderKeys, settings: renderSettings,
  }[view] || renderOverview)(c);
}

// ---------- Connection banner ----------
async function renderBanner() {
  const el = $("#conn-banner");
  if (!el) return;
  try {
    const h = await api("/api/admin/health");
    if (h.openrouter_configured && h.openrouter_connected) {
      el.textContent = "✓ OpenRouter connected — gateway is live.";
      el.className = "conn-banner ok";
    } else if (h.openrouter_configured && !h.openrouter_connected) {
      el.textContent = "⚠ OpenRouter key saved but not reachable. Check the key in Settings.";
      el.className = "conn-banner bad";
    } else {
      el.textContent = "OpenRouter not configured — add your API key in Settings to enable the gateway.";
      el.className = "conn-banner warn";
    }
  } catch (e) { el.className = "conn-banner hidden"; }
}

// ---------- Connection badge ----------
async function loadConnectionBadge() {
  try {
    const h = await api("/api/admin/health");
    const b = $("#conn-badge");
    b.textContent = h.openrouter_connected ? "OpenRouter: connected" : "OpenRouter: not connected";
    b.className = "badge " + (h.openrouter_connected ? "ok" : "bad");
  } catch (e) {}
}

// ---------- Views ----------
async function renderOverview(c) {
  let u, h, ors;
  try {
    [u, h, ors] = await Promise.all([
      api("/api/admin/usage"), api("/api/admin/health"), api("/api/admin/openrouter/status"),
    ]);
  } catch (e) { c.innerHTML = `<div class="empty">${e.message}</div>`; return; }

  const credits = ors.credits || {};
  const creditTxt = credits.total_credits != null ? ("$" + Number(credits.total_credits).toFixed(2)) : "not exposed by API";
  const usedTxt = credits.used_credits != null ? ("$" + Number(credits.used_credits).toFixed(4)) : "n/a";

  c.innerHTML = `
    <div class="grid">
      <div class="card"><div class="k">Total requests</div><div class="v">${u.total_requests.toLocaleString()}</div></div>
      <div class="card"><div class="k">Total tokens</div><div class="v">${u.total_tokens.toLocaleString()}</div></div>
      <div class="card"><div class="k">Discovered models</div><div class="v">${h.model_count}</div></div>
      <div class="card"><div class="k">Active API keys</div><div class="v">${h.active_keys}</div></div>
      <div class="card"><div class="k">Errors</div><div class="v" style="color:${u.total_errors? 'var(--red)':'var(--green)'}">${u.total_errors}</div></div>
      <div class="card"><div class="k">OpenRouter credits</div><div class="v sm">${creditTxt}</div><div class="k">used: ${usedTxt}</div></div>
    </div>
    <div class="panel"><div class="panel-head"><h3>Requests by model</h3></div>
      <div class="panel-body">${barList(u.by_model.map(x => ({ label: x.model, value: x.tokens, sub: x.requests + " reqs" })))}</div></div>
    <div class="panel"><div class="panel-head"><h3>Requests by API key</h3></div>
      <div class="panel-body">${barList(u.by_key.map(x => ({ label: x.key, value: x.tokens, sub: x.requests + " reqs" })))}</div></div>
    <div class="panel"><div class="panel-head"><h3>OpenRouter data availability</h3></div>
      <div class="panel-body"><p class="hint">${JSON.stringify(ors.notes, null, 2)}</p></div></div>
  `;
}

async function renderModels(c) {
  let models = [], ors;
  try { [models, ors] = await Promise.all([api("/api/admin/models?sort=context_length"), api("/api/admin/openrouter/status")]); }
  catch (e) { c.innerHTML = `<div class="empty">${e.message}</div>`; return; }

  c.innerHTML = `
    <div class="panel">
      <div class="toolbar">
        <input id="m-search" placeholder="Search id / name / provider…" />
        <select id="m-cap">
          <option value="">All capabilities</option>
          <option value="text">Text</option>
          <option value="image">Image</option>
          <option value="audio">Audio</option>
          <option value="video">Video</option>
        </select>
        <select id="m-free"><option value="">All</option><option value="1">Free only</option></select>
        <button class="btn-sm primary" id="m-sync">Resync from OpenRouter</button>
      </div>
      <div id="m-table"></div>
    </div>`;

  const draw = (list) => {
    const q = $("#m-search").value.toLowerCase();
    const cap = $("#m-cap").value;
    const free = $("#m-free").value;
    let rows = list.filter(m =>
      (!q || (m.id + m.name + m.provider).toLowerCase().includes(q)) &&
      (!cap || (m.output_modalities || []).includes(cap)) &&
      (free !== "1" || m.is_free));
    $("#m-table").innerHTML = table(
      ["Model", "Provider", "Ctx", "Price (in/out)", "Capabilities", "Vision", "Tools", "Status"],
      rows,
      m => `<tr>
        <td><b>${esc(m.name)}</b><br><span class="muted">${esc(m.id)}</span></td>
        <td>${esc(m.provider)}</td>
        <td>${m.context_length ? m.context_length.toLocaleString() : "?"}</td>
        <td class="muted">$${m.prompt_price} / $${m.completion_price}</td>
        <td>${capTags(m)}</td>
        <td>${m.supports_vision ? "✓" : "—"}</td>
        <td>${m.supports_tools ? "✓" : "—"}</td>
        <td><span class="status-dot ${m.enabled ? "on" : "off"}"></span>${m.enabled ? "enabled" : "disabled"}</td>
      </tr>`
    );
  };
  draw(models);
  $("#m-search").oninput = () => draw(models);
  $("#m-cap").onchange = () => draw(models);
  $("#m-free").onchange = () => draw(models);
  $("#m-sync").onclick = async () => {
    try { await api("/api/admin/openrouter/sync", { method: "POST" }); toast("Models synced"); navigate("models"); loadConnectionBadge(); }
    catch (e) { toast(e.message, false); }
  };
}

async function renderUsage(c) {
  let u;
  try { u = await api("/api/admin/usage"); } catch (e) { c.innerHTML = `<div class="empty">${e.message}</div>`; return; }
  c.innerHTML = `
    <div class="grid">
      <div class="card"><div class="k">Total tokens</div><div class="v">${u.total_tokens.toLocaleString()}</div></div>
      <div class="card"><div class="k">Prompt tokens</div><div class="v">${u.total_prompt_tokens.toLocaleString()}</div></div>
      <div class="card"><div class="k">Completion tokens</div><div class="v">${u.total_completion_tokens.toLocaleString()}</div></div>
      <div class="card"><div class="k">Errors</div><div class="v" style="color:${u.total_errors?'var(--red)':'var(--green)'}">${u.total_errors}</div></div>
    </div>
    <div class="panel"><div class="panel-head"><h3>Usage by model</h3></div><div class="panel-body">${barList(u.by_model.map(x=>({label:x.model,value:x.tokens,sub:x.requests+" reqs"})))}</div></div>
    <div class="panel"><div class="panel-head"><h3>Usage by API key</h3></div><div class="panel-body">${barList(u.by_key.map(x=>({label:x.key,value:x.tokens,sub:x.requests+" reqs"})))}</div></div>
  `;
}

async function renderLogs(c) {
  let logs;
  try { logs = await api("/api/admin/logs?limit=200"); } catch (e) { c.innerHTML = `<div class="empty">${e.message}</div>`; return; }
  if (!logs.length) { c.innerHTML = '<div class="empty">No requests logged yet.</div>'; return; }
  c.innerHTML = `<div class="panel"><div class="panel-body" style="padding:0">${table(
    ["Time", "Model", "Key", "Auto", "Status", "Tokens", "Latency", "Error"],
    logs,
    l => `<tr class="${l.is_error ? "" : ""}">
      <td class="muted">${new Date(l.created_at).toLocaleString()}</td>
      <td>${esc(l.model)}</td>
      <td class="muted">${esc(l.api_key_prefix || "—")}</td>
      <td>${l.routed_auto ? "auto" : "—"}</td>
      <td style="color:${l.is_error?'var(--red)':'var(--green)'}">${l.status_code}</td>
      <td>${l.total_tokens.toLocaleString()}</td>
      <td>${l.latency_ms}ms</td>
      <td class="muted" title="${esc(l.error_message||'')}">${esc((l.error_message||"").slice(0,40))}</td>
    </tr>`
  )}</div></div>`;
}

async function renderKeys(c) {
  let keys;
  try { keys = await api("/api/admin/keys"); } catch (e) { c.innerHTML = `<div class="empty">${e.message}</div>`; return; }
  c.innerHTML = `
    <div class="panel">
      <div class="panel-head"><h3>Gateway API keys</h3><button class="btn-sm primary" id="k-new">+ New key</button></div>
      <div class="panel-body" style="padding:0">${table(
        ["Name", "Prefix", "Status", "Requests", "Tokens", "Errors", "Last used", "Actions"],
        keys,
        k => `<tr>
          <td><b>${esc(k.name)}</b></td>
          <td class="muted">${esc(k.key_prefix)}…</td>
          <td>${k.revoked ? '<span style="color:var(--red)">revoked</span>' : (k.disabled ? '<span style="color:var(--amber)">disabled</span>' : '<span style="color:var(--green)">active</span>')}</td>
          <td>${k.total_requests.toLocaleString()}</td>
          <td>${k.total_tokens.toLocaleString()}</td>
          <td>${k.total_errors}</td>
          <td class="muted">${k.last_used_at ? new Date(k.last_used_at).toLocaleString() : "never"}</td>
          <td>
            <button class="btn-sm" data-act="rot" data-id="${k.id}">Rotate</button>
            <button class="btn-sm" data-act="dis" data-id="${k.id}">${k.disabled ? "Enable" : "Disable"}</button>
            <button class="btn-sm danger" data-act="rev" data-id="${k.id}">Revoke</button>
          </td>
        </tr>`
      )}</div>
    </div>`;
  $("#k-new").onclick = () => openKeyModal();
  $$("[data-act]").forEach(b => b.onclick = async () => {
    const id = b.dataset.id, act = b.dataset.act;
    try {
      if (act === "rot") {
        const r = await api("/api/admin/keys/" + id + "/rotate", { method: "POST" });
        showKeyReveal(r.plaintext_key, r.key_prefix);
      } else if (act === "rev") { await api("/api/admin/keys/" + id + "/revoke", { method: "POST" }); toast("Key revoked"); }
      else if (act === "dis") { await api("/api/admin/keys/" + id + "/disable", { method: "POST" }); }
      navigate("keys");
    } catch (e) { toast(e.message, false); }
  });
}

async function renderSettings(c) {
  let s, ors;
  try { [s, ors] = await Promise.all([api("/api/admin/settings"), api("/api/admin/openrouter/status")]); }
  catch (e) { c.innerHTML = `<div class="empty">${e.message}</div>`; return; }
  c.innerHTML = `
    <div class="panel"><div class="panel-head"><h3>OpenRouter connection</h3></div>
      <div class="panel-body">
        <p>Status: <b style="color:${ors.key_valid?'var(--green)':'var(--red)'}">${ors.key_status || "unknown"}</b></p>
        <div class="toolbar">
          <input id="s-key" type="password" placeholder="Paste a new OpenRouter key to test & save" style="min-width:320px" />
          <button class="btn-sm" id="s-test">Test</button>
          <button class="btn-sm primary" id="s-save">Save & Validate</button>
          <button class="btn-sm" id="s-sync">Resync models</button>
        </div>
        <div id="s-result" class="key-result hidden"></div>
        <p class="hint">The key is encrypted at rest and never sent to the browser. Credits shown are from OpenRouter; rate limits are not exposed by the API.</p>
        <p class="hint">Need a key? Create a free one at <a href="https://openrouter.ai/keys" target="_blank" rel="noopener">openrouter.ai/keys</a> — it must start with <code>sk-or-v1-</code> and be ~40+ characters.</p>
      </div>
    </div>
    <div class="panel"><div class="panel-head"><h3>Gateway behavior</h3></div>
      <div class="panel-body">
        <label><input type="checkbox" id="s-auto" ${s.enable_auto_routing ? "checked" : ""}/> Enable smart auto-routing (model="auto")</label><br><br>
        <label><input type="checkbox" id="s-rl" ${s.enable_rate_limit ? "checked" : ""}/> Enable rate limiting</label><br><br>
        <label>Rate limit per minute (per key): <input id="s-rpm" type="number" value="${s.rate_limit_per_minute}" style="width:90px"/></label><br><br>
        <button class="btn-sm primary" id="s-apply">Apply settings</button>
      </div>
    </div>`;
  const showResult = (msg, ok) => {
    const el = $("#s-result");
    el.textContent = msg;
    el.className = "key-result " + (ok ? "ok" : "bad");
  };
  $("#s-test").onclick = async () => {
    const key = $("#s-key").value.trim(); if (!key) return showResult("Enter a key first.", false);
    showResult("Testing…", true);
    try { const r = await api("/api/admin/openrouter/test", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ openrouter_key: key }) });
      showResult(r.ok ? "✓ Key valid — you can Save & Validate." : ("✗ Invalid: " + r.detail), r.ok); } catch (e) { showResult("✗ " + e.message, false); }
  };
  $("#s-save").onclick = async () => {
    const key = $("#s-key").value.trim(); if (!key) return showResult("Enter a key first.", false);
    showResult("Validating & saving…", true);
    try { await api("/api/admin/openrouter/save", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ openrouter_key: key }) });
      showResult("✓ Saved. OpenRouter connected.", true); loadConnectionBadge(); renderBanner(); } catch (e) { showResult("✗ " + e.message, false); }
  };
  $("#s-sync").onclick = async () => { try { await api("/api/admin/openrouter/sync", { method: "POST" }); showResult("✓ Models synced.", true); } catch (e) { showResult("✗ " + e.message, false); } };
  $("#s-apply").onclick = async () => {
    const payload = { "auto_routing": String($("#s-auto").checked), "rate_limit": String($("#s-rl").checked), "rate per minute": String($("#s-rpm").value) };
    try { await api("/api/admin/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }); showResult("✓ Settings applied.", true); } catch (e) { showResult("✗ " + e.message, false); }
  };
}

// ---------- Smart Chat ----------
async function renderChat(c) {
  c.innerHTML = `
    <div class="panel" style="margin:0 24px 24px">
      <div class="panel-head"><h3>Smart Chat</h3>
        <div style="display:flex;gap:8px;align-items:center">
          <select id="chat-model">
            <option value="auto">Auto (smart route)</option>
          </select>
          <label class="muted" style="font-size:12px"><input type="checkbox" id="chat-stream" checked/> Stream</label>
        </div>
      </div>
      <div class="panel-body">
        <div id="chat-box" class="chat-box"></div>
        <div class="chat-input">
          <textarea id="chat-text" rows="2" placeholder="Message a model… (Enter to send, Shift+Enter for newline)"></textarea>
          <button class="btn-primary" id="chat-send">Send</button>
        </div>
        <p class="hint" id="chat-routed"></p>
      </div>
    </div>`;

  // populate model dropdown from discovered models
  try {
    const models = await api("/api/admin/models");
    const sel = $("#chat-model");
    models.forEach(m => {
      const o = document.createElement("option");
      o.value = m.id; o.textContent = (m.is_free ? "🆓 " : "") + m.name;
      sel.appendChild(o);
    });
  } catch (e) {}

  const box = $("#chat-box");
  const appendMsg = (role, text) => {
    const d = document.createElement("div");
    d.className = "chat-msg " + (role === "user" ? "user" : "assistant");
    d.textContent = text;
    box.appendChild(d);
    box.scrollTop = box.scrollHeight;
    return d;
  };

  const send = async () => {
    const text = $("#chat-text").value.trim();
    if (!text) return;
    $("#chat-text").value = "";
    appendMsg("user", text);

    const model = $("#chat-model").value || "auto";
    const stream = $("#chat-stream").checked;
    const body = { model, stream, messages: [{ role: "user", content: text }] };

    try {
      const resp = await fetch("/api/admin/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify(body),
      });
      if (!resp.ok) {
        const er = await resp.json().catch(() => ({}));
        appendMsg("assistant", "⚠ Error: " + (er.error?.message || ("HTTP " + resp.status)));
        return;
      }
      const routed = resp.headers.get("X-Routed-Model");
      $("#chat-routed").textContent = routed ? ("Model: " + routed) : "";

      if (stream) {
        const reader = resp.body.getReader();
        const dec = new TextDecoder();
        let buf = "";
        const msgEl = appendMsg("assistant", "");
        let started = false;
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          const lines = buf.split("\n");
          buf = lines.pop();
          for (const line of lines) {
            const s = line.trim();
            if (!s.startsWith("data:")) continue;
            const data = s.slice(5).trim();
            if (!data || data === "[DONE]") continue;
            try {
              const j = JSON.parse(data);
              if (j.error) {
                msgEl.textContent += "\n⚠ " + (j.error.message || "error");
                return;
              }
              const delta = j.choices?.[0]?.delta || {};
              const piece = delta.content || delta.reasoning || "";
              if (piece) {
                if (!started && delta.reasoning && !delta.content) {
                  msgEl.classList.add("reasoning");
                }
                msgEl.textContent += piece;
                started = true;
                box.scrollTop = box.scrollHeight;
              }
            } catch (e) {}
          }
        }
      } else {
        const j = await resp.json();
        appendMsg("assistant", j.choices?.[0]?.message?.content || JSON.stringify(j));
      }
    } catch (e) {
      appendMsg("assistant", "⚠ Network error: " + e.message);
    }
  };

  $("#chat-send").onclick = send;
  $("#chat-text").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
  });
}

// ---------- Modals ----------
function openKeyModal() {
  const back = document.createElement("div"); back.className = "modal-back";
  back.innerHTML = `<div class="modal"><h3>Create API key</h3>
    <label>Name</label><input id="mk-name" placeholder="e.g. Production app" />
    <label>Monthly request limit (optional)</label><input id="mk-limit" type="number" placeholder="unlimited" />
    <label>Notes</label><input id="mk-notes" placeholder="optional" />
    <div class="modal-actions"><button class="btn-ghost" id="mk-cancel">Cancel</button><button class="btn-primary" id="mk-create" style="width:auto;margin:0;padding:8px 16px">Create</button></div>
  </div>`;
  document.body.appendChild(back);
  $("#mk-cancel").onclick = () => back.remove();
  $("#mk-create").onclick = async () => {
    const name = $("#mk-name").value.trim(); if (!name) return toast("Name required", false);
    const limit = $("#mk-limit").value || null;
    try {
      const r = await api("/api/admin/keys", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, monthly_request_limit: limit ? parseInt(limit) : null, notes: $("#mk-notes").value }) });
      back.remove();
      showKeyReveal(r.plaintext_key, r.key_prefix);
      navigate("keys");
    } catch (e) { toast(e.message, false); }
  };
}
function showKeyReveal(plaintext, prefix) {
  const back = document.createElement("div"); back.className = "modal-back";
  back.innerHTML = `<div class="modal"><h3>API key created</h3>
    <p class="hint">Copy it now. For security, the full key is shown only once and never stored.</p>
    <div class="key-reveal">${esc(plaintext)}</div>
    <div class="modal-actions"><button class="btn-primary" id="kr-done" style="width:auto;margin:0;padding:8px 16px">Done</button></div>
  </div>`;
  document.body.appendChild(back);
  $("#kr-done").onclick = () => back.remove();
}

// ---------- Rendering utils ----------
function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function table(headers, rows, rowFn) {
  if (!rows.length) return '<div class="empty">No data.</div>';
  return `<table><thead><tr>${headers.map(h => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.map(rowFn).join("")}</tbody></table>`;
}
function capTags(m) {
  const out = (m.output_modalities || []).map(x => `<span class="tag ${x === "text" ? "free" : ""}">${x}</span>`).join("");
  return out || '<span class="muted">—</span>';
}
function barList(items) {
  if (!items.length) return '<div class="empty">No usage recorded yet.</div>';
  const max = Math.max(...items.map(i => i.value || 0), 1);
  return items.slice(0, 12).map(i => `
    <div style="margin:8px 0">
      <div style="display:flex;justify-content:space-between;font-size:12px"><span>${esc(i.label)}</span><span class="muted">${i.sub || ""} · ${(i.value||0).toLocaleString()} tok</span></div>
      <div style="height:7px;background:var(--bg-2);border-radius:6px;overflow:hidden;margin-top:3px">
        <div style="height:100%;width:${Math.max(2, (i.value / max) * 100)}%;background:linear-gradient(90deg,var(--accent),#8a5bff)"></div>
      </div>
    </div>`).join("");
}

// ---------- Wire up ----------
$("#auth-submit").onclick = submitAuth;
$("#logout-btn").onclick = async () => { try { await api("/api/admin/logout", { method: "POST" }); } catch (e) {} showAuth(); };
$$(".nav-item").forEach(n => n.onclick = () => navigate(n.dataset.view));

boot();
