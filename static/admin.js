/* Owner-only surfaces: login accounts and Telegram recipients.
 *
 * Loaded on every dashboard visit but renders nothing unless /api/auth/me says
 * the signed-in operator is an admin. Hiding is cosmetic -- every call below
 * also fails with 403 ADMIN_ONLY for a non-admin and 401 for a stranger -- but
 * a created operator should not see buttons it can never use.
 */
(() => {
  "use strict";

  const state = {
    user: null,
    users: [],
    channels: [],
    options: { events: [], strategies: [] },
    editingUser: null,    // "new" | username
    editingChannel: null, // "__new__" | channel id
    draft: null,
  };

  const $ = (id) => document.getElementById(id);
  const esc = (v) =>
    String(v == null ? "" : v).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  async function api(path, opts) {
    const res = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    let body = {};
    try { body = await res.json(); } catch (_) { body = {}; }
    if (!res.ok) {
      const err = new Error(body.error || `${res.status} ${res.statusText}`);
      err.code = body.code || "";
      err.status = res.status;
      throw err;
    }
    return body;
  }

  function note(text, bad) {
    const el = $("adminTgStatus");
    if (!el) return;
    el.textContent = text || "";
    el.style.color = bad ? "#ef5350" : "";
  }

  function slug(text, taken) {
    let base = String(text || "recipient").toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 24);
    if (!base || !/^[a-z]/.test(base)) base = `r_${base || "recipient"}`;
    let id = base;
    let n = 2;
    while (taken.includes(id)) { id = `${base}_${n++}`; }
    return id;
  }

  /* ------------------------------------------------------------- accounts */

  function renderUsers() {
    const wrap = $("adminUsers");
    if (!wrap) return;
    if ($("adminUsersTag")) {
      const admins = state.users.filter((u) => u.is_admin && u.is_active).length;
      $("adminUsersTag").textContent = `${state.users.length} account${state.users.length === 1 ? "" : "s"} · ${admins} admin`;
    }
    const rows = state.users.map((u) => {
      const self = u.username === (state.user && state.user.username);
      const last = u.last_login_at ? String(u.last_login_at).replace("T", " ").slice(0, 16) : "never";
      return `<article class="ledger-row">
        <div class="row-top">
          <span class="row-title"><b>${esc(u.username)}</b>
            <small class="row-meta">${esc(u.account_id || "")}</small>
            ${u.is_admin ? '<span class="badge buy">ADMIN</span>' : '<span class="badge closed">USER</span>'}
            ${u.is_active ? "" : '<span class="badge sell">DISABLED</span>'}
            ${self ? '<span class="badge closed">YOU</span>' : ""}
          </span>
          <span class="row-meta">last login ${esc(last)}</span>
        </div>
        <div class="row-bot" style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px">
          <button class="chip" data-user-action="password" data-user="${esc(u.username)}" type="button">Reset password</button>
          <button class="chip" data-user-action="role" data-user="${esc(u.username)}" data-value="${u.is_admin ? "false" : "true"}" type="button">${u.is_admin ? "Remove admin" : "Make admin"}</button>
          <button class="chip" data-user-action="active" data-user="${esc(u.username)}" data-value="${u.is_active ? "false" : "true"}" type="button">${u.is_active ? "Disable" : "Enable"}</button>
          ${self ? "" : `<button class="chip" data-user-action="delete" data-user="${esc(u.username)}" type="button" style="color:#ef5350">Delete</button>`}
        </div>
      </article>`;
    }).join("");

    const form = state.editingUser
      ? `<article class="ledger-row" style="border:1px solid var(--line);padding:10px">
          <div class="row-top"><span class="row-title"><b>${state.editingUser === "new" ? "New account" : `Reset password — ${esc(state.editingUser)}`}</b></span></div>
          ${state.editingUser === "new" ? `
          <div class="tool-row" style="margin-top:8px"><span>Username</span><input id="auName" class="input" autocomplete="off" style="flex:1;min-width:160px"></div>
          <div class="tool-row" style="margin-top:6px"><span>Password</span><input id="auPass" class="input" type="password" autocomplete="new-password" style="flex:1;min-width:160px" placeholder="min 8 characters"></div>
          <label class="row-meta" style="display:flex;gap:6px;align-items:center;margin-top:6px"><input type="checkbox" id="auAdmin"> Grant admin (can manage accounts and recipients)</label>`
          : `<div class="tool-row" style="margin-top:8px"><span>New password</span><input id="auPass" class="input" type="password" autocomplete="new-password" style="flex:1;min-width:160px" placeholder="min 8 characters"></div>`}
          <div class="chip-row" style="margin-top:8px">
            <button class="btn primary" id="auSave" type="button">Save</button>
            <button class="btn" id="auCancel" type="button">Cancel</button>
          </div>
        </article>`
      : "";

    wrap.innerHTML = (rows || '<div class="empty-box">No accounts</div>') + form;

    wrap.querySelectorAll("[data-user-action]").forEach((btn) => {
      btn.onclick = () => userAction(btn.dataset.userAction, btn.dataset.user, btn.dataset.value);
    });
    if ($("auSave")) $("auSave").onclick = saveUser;
    if ($("auCancel")) $("auCancel").onclick = () => { state.editingUser = null; renderUsers(); };
  }

  async function userAction(action, username, value) {
    try {
      if (action === "password") { state.editingUser = username; renderUsers(); return; }
      if (action === "role") {
        await api(`/api/admin/users/${encodeURIComponent(username)}`, {
          method: "PATCH", body: JSON.stringify({ is_admin: value === "true" }),
        });
      } else if (action === "active") {
        await api(`/api/admin/users/${encodeURIComponent(username)}`, {
          method: "PATCH", body: JSON.stringify({ is_active: value === "true" }),
        });
      } else if (action === "delete") {
        if (!window.confirm(`Delete ${username}? Their sessions are revoked immediately.`)) return;
        await api(`/api/admin/users/${encodeURIComponent(username)}`, { method: "DELETE" });
      }
      await loadUsers();
    } catch (err) { window.alert(err.message); }
  }

  async function saveUser() {
    const editing = state.editingUser;
    const password = $("auPass") ? $("auPass").value : "";
    try {
      if (editing === "new") {
        const username = $("auName") ? $("auName").value.trim() : "";
        const isAdmin = !!(document.getElementById("auAdmin") && document.getElementById("auAdmin").checked);
        await api("/api/admin/users", {
          method: "POST",
          body: JSON.stringify({ username: username, password: password, is_admin: isAdmin }),
        });
      } else {
        await api(`/api/admin/users/${encodeURIComponent(editing)}/password`, {
          method: "POST", body: JSON.stringify({ password: password }),
        });
      }
      state.editingUser = null;
      await loadUsers();
    } catch (err) { window.alert(err.message); }
  }

  async function loadUsers() {
    const data = await api("/api/admin/users");
    state.users = data.users || [];
    renderUsers();
  }

  /* ----------------------------------------------------------- recipients */

  function strategyLabel(id) {
    const found = (state.options.strategies || []).find((s) => s.id === id);
    return found ? found.label : id;
  }

  function channelSummary(c) {
    const strategies = (c.strategies || []).includes("*")
      ? "all strategies"
      : (c.strategies || []).map(strategyLabel).join(", ");
    return `${(c.events || []).join(", ") || "no events"} · ${strategies}`;
  }

  function channelRow(c) {
    if (state.editingChannel === c.id) return channelForm(c);
    return `<article class="ledger-row">
      <div class="row-top">
        <span class="row-title"><b>${esc(c.label || c.id)}</b><small class="row-meta">${esc(c.type)}</small></span>
        <span class="badge ${c.enabled ? "buy" : "closed"}">${c.enabled ? "Enabled" : "Off"}</span>
      </div>
      <div class="row-bot two-col row-meta"><span>${esc(channelSummary(c))}</span><span>${c.has_target ? "Address stored" : "No address"}</span></div>
      <div class="row-bot" style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px">
        <button class="chip" data-chan-action="edit" data-chan="${esc(c.id)}" type="button">Edit</button>
        <button class="chip" data-chan-action="test" data-chan="${esc(c.id)}" type="button">Test</button>
        <button class="chip" data-chan-action="delete" data-chan="${esc(c.id)}" type="button" style="color:#ef5350">Delete</button>
      </div>
    </article>`;
  }

  function channelForm(c) {
    const d = state.draft || {};
    const events = state.options.events || [];
    const strategies = state.options.strategies || [];
    const chosenEvents = new Set(d.events || []);
    const allStrategies = (d.strategies || []).includes("*");
    const chosenStrategies = new Set(d.strategies || []);
    const isNew = c.id === "__new__";
    return `<article class="ledger-row" style="border:1px solid var(--line);padding:10px">
      <div class="row-top"><span class="row-title"><b>${isNew ? "New recipient" : `Edit — ${esc(c.label || c.id)}`}</b></span></div>
      <div class="tool-row" style="margin-top:8px"><span>Name</span><input id="acLabel" class="input" style="flex:1;min-width:160px" value="${esc(d.label || "")}" placeholder="e.g. Ravi — Engulfing only"></div>
      <div class="tool-row" style="margin-top:6px"><span>Chat ID</span><input id="acTarget" class="input" style="flex:1;min-width:160px" value="${esc(d.target || "")}" placeholder="${c.has_target ? "stored — leave blank to keep" : "numeric chat id, e.g. 123456789"}"></div>
      <label class="row-meta" style="display:flex;gap:6px;align-items:center;margin-top:6px"><input type="checkbox" id="acEnabled" ${d.enabled === false ? "" : "checked"}> Enabled</label>
      <div class="row-bot row-meta" style="margin-top:8px">Message types</div>
      <div class="chip-row" style="flex-wrap:wrap;gap:6px">
        ${events.map((e) => `<label class="row-meta" style="display:inline-flex;gap:4px;align-items:center"><input type="checkbox" data-ev="${esc(e)}" ${chosenEvents.has(e) ? "checked" : ""}> ${esc(e)}</label>`).join("")}
      </div>
      <div class="row-bot row-meta" style="margin-top:8px">Strategies</div>
      <div class="chip-row" style="flex-wrap:wrap;gap:6px">
        <label class="row-meta" style="display:inline-flex;gap:4px;align-items:center"><input type="checkbox" id="acAll" ${allStrategies ? "checked" : ""}> All</label>
        ${strategies.map((s) => `<label class="row-meta" style="display:inline-flex;gap:4px;align-items:center"><input type="checkbox" data-str="${esc(s.id)}" ${chosenStrategies.has(s.id) ? "checked" : ""} ${allStrategies ? "disabled" : ""}> ${esc(s.label)}</label>`).join("")}
      </div>
      <div class="chip-row" style="margin-top:10px">
        <button class="btn primary" id="acSave" type="button">Save recipient</button>
        <button class="btn" id="acCancel" type="button">Cancel</button>
      </div>
    </article>`;
  }

  function collectDraft() {
    const events = [...document.querySelectorAll("[data-ev]")].filter((el) => el.checked).map((el) => el.dataset.ev);
    const allEl = document.getElementById("acAll");
    const all = !!(allEl && allEl.checked);
    const strategies = all
      ? ["*"]
      : [...document.querySelectorAll("[data-str]")].filter((el) => el.checked).map((el) => el.dataset.str);
    const labelEl = document.getElementById("acLabel");
    const targetEl = document.getElementById("acTarget");
    const enabledEl = document.getElementById("acEnabled");
    return {
      label: labelEl ? labelEl.value.trim() : "",
      target: targetEl ? targetEl.value.trim() : "",
      enabled: !!(enabledEl && enabledEl.checked),
      events: events,
      strategies: strategies.length ? strategies : ["*"],
    };
  }

  function renderChannels() {
    const wrap = $("adminRecipients");
    if (!wrap) return;
    if ($("adminTgTag")) {
      const on = state.channels.filter((c) => c.enabled).length;
      $("adminTgTag").textContent = `${on}/${state.channels.length} enabled`;
    }
    let rows = state.channels.map(channelRow).join("");
    if (state.editingChannel === "__new__") {
      rows += channelForm({ id: "__new__", label: "", enabled: true, has_target: false });
    }
    if (!rows) rows = '<div class="empty-box">No recipients yet. Add one to send alerts to a chat.</div>';
    wrap.innerHTML = rows;

    wrap.querySelectorAll("[data-chan-action]").forEach((btn) => {
      btn.onclick = () => channelAction(btn.dataset.chanAction, btn.dataset.chan);
    });
    const saveBtn = document.getElementById("acSave");
    if (saveBtn) saveBtn.onclick = saveChannel;
    const cancelBtn = document.getElementById("acCancel");
    if (cancelBtn) cancelBtn.onclick = () => { state.editingChannel = null; state.draft = null; renderChannels(); };
    const allEl = document.getElementById("acAll");
    if (allEl) {
      allEl.onchange = () => {
        wrap.querySelectorAll("[data-str]").forEach((el) => {
          el.disabled = allEl.checked;
          if (allEl.checked) el.checked = false;
        });
      };
    }
  }

  async function channelAction(action, id) {
    const channel = state.channels.find((c) => c.id === id);
    try {
      if (action === "edit") {
        state.editingChannel = id;
        state.draft = Object.assign({}, channel);
        renderChannels();
        return;
      }
      if (action === "test") {
        note(`Sending test to ${channel ? channel.label || id : id}…`);
        const res = await api("/api/telegram/test", { method: "POST", body: JSON.stringify({ recipient: id }) });
        note(res.ok ? `Test delivered to ${channel ? channel.label || id : id}.` : "Test failed.", !res.ok);
        return;
      }
      if (action === "delete") {
        if (!window.confirm(`Remove recipient ${channel ? channel.label || id : id}? It stops receiving alerts.`)) return;
        const next = state.channels.filter((c) => c.id !== id);
        await api("/api/notifications", { method: "POST", body: JSON.stringify({ channels: next }) });
        await loadChannels();
      }
    } catch (err) { note(err.message, true); }
  }

  async function saveChannel() {
    const draft = collectDraft();
    if (!draft.label) { note("Give the recipient a name.", true); return; }
    if (!draft.target && !state.channels.some((c) => c.id === state.editingChannel)) {
      note("A chat ID is required for a new recipient.", true);
      return;
    }
    if (!draft.events.length) { note("Pick at least one message type.", true); return; }
    const taken = state.channels.map((c) => c.id).filter((id) => id !== state.editingChannel);
    const id = state.editingChannel === "__new__" ? slug(draft.label, taken) : state.editingChannel;
    const entry = Object.assign({ id: id, type: "telegram" }, draft);
    const next = state.editingChannel === "__new__"
      ? state.channels.concat([entry])
      : state.channels.map((c) => (c.id === id ? Object.assign({}, c, entry) : c));
    try {
      await api("/api/notifications", { method: "POST", body: JSON.stringify({ channels: next }) });
      state.editingChannel = null;
      state.draft = null;
      note("Recipient saved.");
      await loadChannels();
    } catch (err) { note(err.message, true); }
  }

  async function loadChannels() {
    const data = await api("/api/notifications");
    state.channels = data.channels || [];
    state.options = data.options || { events: [], strategies: [] };
    renderChannels();
  }

  async function discover() {
    note("Asking Telegram for new chats…");
    try {
      const res = await api("/api/telegram/discover", { method: "POST", body: "{}" });
      const chats = res.chats || [];
      if (!chats.length) {
        note("No chats found. Ask the person to send /start to the bot, then try again.", true);
        return;
      }
      const fresh = chats.filter((c) => !c.already_added);
      if (!fresh.length) { note("Every chat Telegram returned is already a recipient."); return; }
      const lines = fresh.map((c, i) => `${i + 1}) ${c.name} — ${c.chat_id}`).join("\n");
      const pick = window.prompt(`Chats that messaged the bot:\n${lines}\n\nNumber to add:`, "1");
      const index = Number(pick) - 1;
      if (!(index >= 0 && index < fresh.length)) { note("Cancelled."); return; }
      const chat = fresh[index];
      state.editingChannel = "__new__";
      state.draft = { label: chat.name, target: chat.chat_id, enabled: true, events: ["SIGNAL", "TRADE_CLOSED"], strategies: ["*"] };
      renderChannels();
      note(`Picked ${chat.name} (${chat.chat_id}). Choose the message types, then save.`);
    } catch (err) { note(err.message, true); }
  }

  /* ---------------------------------------------------------------- boot */

  async function boot() {
    let me = null;
    try { me = await api("/api/auth/me"); } catch (_) { return; }
    state.user = (me && me.user) || null;
    if (!state.user || !state.user.is_admin) return; // created accounts see nothing

    const usersSection = $("secAdminUsers");
    const recipientsSection = $("secAdminRecipients");
    if (usersSection) usersSection.hidden = false;
    if (recipientsSection) recipientsSection.hidden = false;

    const newUserBtn = $("adminUserNewBtn");
    if (newUserBtn) newUserBtn.onclick = () => { state.editingUser = "new"; renderUsers(); };
    const newTgBtn = $("adminTgNewBtn");
    if (newTgBtn) newTgBtn.onclick = () => {
      state.editingChannel = "__new__";
      state.draft = { label: "", enabled: true, events: ["SIGNAL", "TRADE_CLOSED"], strategies: ["*"] };
      renderChannels();
    };
    const discoverBtn = $("adminTgDiscoverBtn");
    if (discoverBtn) discoverBtn.onclick = discover;

    try { await loadUsers(); } catch (err) { note(err.message, true); }
    try { await loadChannels(); } catch (err) { note(err.message, true); }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
