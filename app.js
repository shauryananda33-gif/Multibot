
function renderPayoffSvg(pts) {
  if (!pts || pts.length < 2) return `<div class="empty-box">No payoff preview</div>`;
  const vals = pts.map((p) => Number(p.pnl) || 0);
  const min = Math.min(...vals, 0), max = Math.max(...vals, 0), span = max - min || 1;
  const w = 640, h = 150, pad = 16;
  const zeroY = h - pad - ((0 - min) / span) * (h - pad * 2);
  const coords = pts.map((p, i) => [
    pad + (i / (pts.length - 1)) * (w - pad * 2),
    h - pad - ((Number(p.pnl) - min) / span) * (h - pad * 2),
  ]);
  const line = coords.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const area = `${line} L${coords[coords.length - 1][0].toFixed(1)},${zeroY.toFixed(1)} L${coords[0][0].toFixed(1)},${zeroY.toFixed(1)} Z`;
  const maxP = Math.max(...vals), minP = Math.min(...vals);
  return `
    <div style="display:flex;justify-content:space-between;font:600 11px var(--mono);margin-bottom:4px">
      <span>Spot ${pts[0].spot} → ${pts[pts.length-1].spot}</span>
      <span>Max Profit <b class="pos">${inr(maxP)}</b> · Max Loss <b class="neg">${inr(minP)}</b></span>
    </div>
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:150px;display:block;background:#131722;border-radius:6px">
      <line x1="${pad}" y1="${zeroY.toFixed(1)}" x2="${w - pad}" y2="${zeroY.toFixed(1)}" stroke="#475569" stroke-dasharray="4 3" stroke-width="1"/>
      <path d="${area}" fill="rgba(38,166,154,0.18)"/>
      <path d="${line}" fill="none" stroke="#26a69a" stroke-width="2.2"/>
    </svg>`;
}

"use strict";

const $ = (id) => document.getElementById(id);
const $$ = (sel) => [...document.querySelectorAll(sel)];
const ACCT_LABELS = { macro: "Macro", nifty: "Nifty", nifty_5m: "Nifty 5m", ny_session: "NY session", sweep_4h: "Sweep 4H" };
const acctName = (k) => ACCT_LABELS[String(k || "").toLowerCase()] || String(k || "—");
const SYM_LABELS = { "^NSEI": "NIFTY 50", "^NSEBANK": "BANK NIFTY" };
const symName = (s) => SYM_LABELS[String(s || "").toUpperCase()] || String(s || "");
const esc = (v) => String(v ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
const inr = (v) => { const n = Number(v); return Number.isFinite(n) ? `${n < 0 ? "−" : ""}₹${Math.abs(n).toLocaleString("en-IN", { maximumFractionDigits: 2 })}` : "—"; };
const px = (v) => { const n = Number(v); if (!Number.isFinite(n)) return "—"; const d = Math.abs(n) >= 100 ? 2 : Math.abs(n) >= 10 ? 3 : 4; return n.toLocaleString("en-IN", { maximumFractionDigits: d }); };
const tsFmt = (v) => { if (!v) return "—"; const d = new Date(v); return Number.isNaN(d.getTime()) ? "—" : new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false }).format(d); };
const dayKey = (v) => { if (!v) return "unknown"; const d = new Date(v); return Number.isNaN(d.getTime()) ? "unknown" : new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(d); };
const dayLabel = (k) => k === "unknown" ? "Unknown" : new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short" }).format(new Date(`${k}T00:00:00`));
const SIGNAL_DISPLAY_RETENTION_MS = 24 * 60 * 60 * 1000;
function signalWithinDisplayRetention(signal, now = Date.now()) {
  const timestamp = Date.parse(signal?.timestamp || "");
  return Number.isFinite(timestamp) && timestamp <= now + 5 * 60 * 1000 && now - timestamp <= SIGNAL_DISPLAY_RETENTION_MS;
}

const state = {
  page: "overview",
  histTab: "open",
  data: null,
  etag: null,
  calendar: null,
  calDate: new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date()),
  calImpact: "All",
  settings: null,
  dashboardLoading: false,
};

function applyPrefs() {
  const root = document.documentElement;
  root.dataset.style = localStorage.getItem("v2-style") || "terminal";
  root.dataset.theme = localStorage.getItem("v2-theme") || "dark";
  root.dataset.accent = localStorage.getItem("v2-accent") || "emerald";
  root.dataset.bg = localStorage.getItem("v2-bg") || "grid";
  const defaultCorner = (root.dataset.style === "modern" || root.dataset.style === "purple") ? "rounded" : "square";
  root.dataset.corners = localStorage.getItem("v2-corners") || defaultCorner;
  root.dataset.compact = localStorage.getItem("v2-compact") || "false";
  root.dataset.reduceMotion = localStorage.getItem("v2-motion") || "false";
  $$("[data-style-set]").forEach((b) => b.classList.toggle("active", b.dataset.styleSet === root.dataset.style));
  $$("[data-theme-set]").forEach((b) => b.classList.toggle("active", b.dataset.themeSet === root.dataset.theme));
  $$("[data-accent-set]").forEach((b) => b.classList.toggle("active", b.dataset.accentSet === root.dataset.accent));
  $$("[data-bg-set]").forEach((b) => b.classList.toggle("active", b.dataset.bgSet === root.dataset.bg));
  $$("[data-corners]").forEach((b) => b.classList.toggle("active", b.dataset.corners === root.dataset.corners));
  $("compactBtn")?.classList.toggle("active", root.dataset.compact === "true");
  $("motionBtn")?.classList.toggle("active", root.dataset.reduceMotion === "true");
  const quickLabels = { terminal: "TERM", neo: "NEO", modern: "MOD", purple: "PURP" };
  $("styleQuickBtn").textContent = quickLabels[root.dataset.style] || "TERM";
  const cap = (s) => s ? s[0].toUpperCase() + s.slice(1) : "";
  const styleNames = { terminal: "Terminal", neo: "Neo Brutalism", modern: "Modern", purple: "Apple Purple" };
  if ($("appearSummary")) {
    $("appearSummary").textContent = `${styleNames[root.dataset.style] || "Terminal"} · ${cap(root.dataset.theme)} · ${cap(root.dataset.accent)} · ${cap(root.dataset.bg)} · ${cap(root.dataset.corners)}`;
  }
}

function setPage(p) {
  const valid = ["overview", "signals", "history", "calendar", "backtest", "builder", "openalgo", "tools"].includes(p) ? p : "overview";
  state.page = valid;
  $$(".page").forEach((el) => el.classList.toggle("active", el.id === `page-${valid}`));
  $$(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.page === valid));
  if (location.hash !== `#${valid}`) history.replaceState(null, "", `#${valid}`);
  if (valid === "calendar" && !state.calendar) loadCalendar();
  if (valid === "builder" && !state.builderInit) initBuilder();
  if (valid === "openalgo" && !state.oaInit) initOpenAlgoTab();
  if ((valid === "tools" || valid === "backtest") && !state.settings) loadTools();
}

function equitySvg(points) {
  if (!points || points.length < 2) return `<div class="empty-box">Not enough points</div>`;
  const vals = points.map((p) => Number(p.equity) || 0);
  const min = Math.min(...vals), max = Math.max(...vals), span = max - min || 1, mid = (min + max) / 2;
  const w = 600, h = 114, pad = 7;
  const coords = vals.map((v, i) => [pad + (i / (vals.length - 1)) * (w - pad * 2), h - pad - ((v - min) / span) * (h - pad * 2)]);
  const line = coords.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const area = `${line} L${coords[coords.length - 1][0].toFixed(1)},${h} L${coords[0][0].toFixed(1)},${h} Z`;
  const color = vals[vals.length - 1] >= vals[0] ? "var(--pos)" : "var(--neg)";
  const dots = coords.length <= 45 ? coords.map(([x, y], i) => `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="2.3" fill="${color}"><title>${inr(vals[i])}</title></circle>`).join("") : "";
  const startLbl = points[0]?.timestamp ? dayLabel(dayKey(points[0].timestamp)) : "Start";
  const midPt = points[Math.floor(points.length / 2)];
  const midLbl = midPt?.timestamp ? dayLabel(dayKey(midPt.timestamp)) : "";
  const endLbl = points[points.length - 1]?.timestamp ? dayLabel(dayKey(points[points.length - 1].timestamp)) : "Latest";
  return `<div class="chart-svg-wrap">
    <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
      <line x1="0" y1="${pad}" x2="${w}" y2="${pad}" stroke="var(--line)" stroke-dasharray="3 3" stroke-width="1"/>
      <line x1="0" y1="${(h / 2).toFixed(1)}" x2="${w}" y2="${(h / 2).toFixed(1)}" stroke="var(--line)" stroke-dasharray="4 4" stroke-width="1"/>
      <line x1="0" y1="${h - pad}" x2="${w}" y2="${h - pad}" stroke="var(--line)" stroke-dasharray="3 3" stroke-width="1"/>
      <path d="${area}" fill="${color}" fill-opacity="0.10"/>
      <path d="${line}" fill="none" stroke="${color}" stroke-width="2"/>
      ${dots}
    </svg>
    <div class="chart-y"><span>${inr(max)}</span><span>${inr(mid)}</span><span>${inr(min)}</span></div>
  </div>
  <div class="chart-x"><span>${esc(startLbl)}</span><span>${esc(midLbl)}</span><span>${esc(endLbl)}</span></div>`;
}

function tradeRowHtml(t, idx) {
  const plan = t.plan || t;
  const side = String(plan.side || t.type || "").toUpperCase();
  const isClosed = String(t.status || "OPEN").toUpperCase() === "CLOSED";
  const pnl = Number(t.pnl);
  const sym = t.label || t.symbol || "Trade";
  const rightVal = isClosed ? inr(pnl) : inr(t.planned_risk ?? plan.planned_risk);
  const rightCls = isClosed ? (pnl >= 0 ? "pos" : "neg") : "";
  return `<article class="ledger-row" data-trade-card="${idx}">
    <div class="row-top">
      <span class="row-title"><b>${esc(sym)}</b><small class="row-meta">${esc(plan.strategy || t.strategy || "")}</small></span>
      <span class="row-actions">
        <span class="badge ${side === "BUY" ? "buy" : "sell"}">${esc(side || "—")}</span>
        <button class="btn-mini" type="button" data-trade-idx="${idx}" aria-expanded="false">View</button>
      </span>
    </div>
    <div class="row-bot row-meta">
      <span>Entry ${px(plan.entry ?? t.entry)}${isClosed ? ` → ${px(t.exit_price)}` : ""}</span>
      <span class="pnl-prominent ${rightCls}">${isClosed ? "" : "Risk "}${rightVal}</span>
    </div>
    <div class="inline-detail" hidden></div>
  </article>`;
}

function signalRowHtml(s) {
  const dir = String(s.signal || s.direction || "NO_SIGNAL").toUpperCase();
  return `<article class="ledger-row">
    <div class="row-top">
      <span class="row-title"><b>${esc(symName(s.symbol))}</b><small class="row-meta">${esc(s.strategy || "")} · ${esc(s.timeframe || "")}</small></span>
      <span class="badge ${dir === "BUY" ? "buy" : "sell"}">${esc(dir)}</span>
    </div>
    <div class="kv-strip" style="margin-top:3px">
      <span><small>Entry</small><b>${px(s.entry)}</b></span>
      <span><small>SL</small><b class="neg">${px(s.stop_loss)}</b></span>
      <span><small>TP</small><b class="pos">${px(s.take_profit)}</b></span>
    </div>
  </article>`;
}

function renderOverview() {
  const d = state.data; if (!d) return;
  const accts = Array.isArray(d.accounts?.data) ? d.accounts.data : [];
  const trades = Array.isArray(d.trades) ? d.trades : [];
  const open = trades.map((t, i) => ({ t, i })).filter((x) => String(x.t.status).toUpperCase() === "OPEN");
  const closed = trades.filter((t) => String(t.status).toUpperCase() === "CLOSED");
  const sigs = (Array.isArray(d.signals) ? d.signals : []).filter((s) => ["BUY", "SELL"].includes(String(s.direction || s.signal).toUpperCase()));
  // Visibility lasts 24 hours; freshness still controls whether a signal is actionable.
  const recentSignals = sigs.filter((s) => signalWithinDisplayRetention(s));

  const start = accts.reduce((a, x) => a + Number(x.starting_balance || 0), 0) || 100000;
  const eq = accts.reduce((a, x) => a + Number(x.balance || 0), 0) || start;
  const pnl = closed.reduce((a, x) => a + Number(x.pnl || 0), 0);

  $("ovEquity").textContent = inr(eq);
  $("ovPnl").textContent = inr(pnl);
  $("ovPnl").className = pnl >= 0 ? "pos" : "neg";
  $("ovOpen").textContent = String(open.length);
  $("ovSignals").textContent = String(recentSignals.length);

  const scan = d.scan || {};
  $("ovScanBar").textContent = String(scan.status).toUpperCase() === "COMPLETE"
    ? `Scan ${tsFmt(scan.at)} · ${scan.checked || 0} chk · ${scan.directional || 0} dir · ${scan.sent || 0} sent`
    : "No scan yet";

  $("ovAccounts").innerHTML = accts.map((a) => {
    const mine = closed.filter((t) => String(t.account || "").toLowerCase() === a.name.toLowerCase());
    const apnl = mine.reduce((s, t) => s + Number(t.pnl || 0), 0);
    return `<button class="acct-line" type="button" data-page-link="history">
      <b>${esc(acctName(a.name))}</b>
      <span>${inr(a.balance)}</span>
      <span class="${apnl >= 0 ? "pos" : "neg"}">${inr(apnl)}</span>
      <span class="row-meta">${a.trades_today || 0}/${a.daily_trade_limit || 0} · ${mine.length}c</span>
    </button>`;
  }).join("");

  const sortedClosed = closed.slice().sort((a, b) => String(a.closed_at || "").localeCompare(String(b.closed_at || "")));
  const pts = [{ equity: start, timestamp: sortedClosed[0]?.opened_at || sortedClosed[0]?.closed_at || "" }];
  sortedClosed.forEach((t) => pts.push({ equity: pts[pts.length - 1].equity + Number(t.pnl || 0), timestamp: t.closed_at || t.opened_at || "" }));
  if (pts.length === 1) pts.push({ equity: eq, timestamp: new Date().toISOString() });
  $("ovEqVal").textContent = inr(eq);
  $("ovEqSub").textContent = `${closed.length} closed`;
  $("ovEqChart").innerHTML = equitySvg(pts);

  $("ovOpenList").innerHTML = open.length ? open.map((x) => tradeRowHtml(x.t, x.i)).join("") : `<div class="empty-box">No open positions</div>`;
  $("ovSigList").innerHTML = recentSignals.length ? recentSignals.slice(0, 5).map(signalRowHtml).join("") : `<div class="empty-box">No signals in the last 24 hours</div>`;
  $("whatsNewList").innerHTML = (d.whats_new || []).map((w) => `<li>${esc(w)}</li>`).join("");
  $("whatsNewTitle").textContent = `What's New — v${d.version || "3.5.0"}`;
}

function renderSignals() {
  const sigs = (state.data?.signals || []).filter((s) => ["BUY", "SELL"].includes(String(s.direction || s.signal).toUpperCase()));
  $("sigCount").textContent = `${sigs.length} directional`;
  if (!sigs.length) { $("sigList").innerHTML = `<div class="empty-box">No directional signals recorded yet.</div>`; return; }
  const groups = new Map();
  sigs.forEach((s) => { const k = dayKey(s.timestamp); if (!groups.has(k)) groups.set(k, []); groups.get(k).push(s); });
  $("sigList").innerHTML = [...groups.entries()].sort((a, b) => b[0].localeCompare(a[0])).map(([k, rows], i) => `
    <details class="date-acc" ${i === 0 ? "open" : ""}>
      <summary><span>${esc(dayLabel(k))}</span><small>${rows.length} signal${rows.length === 1 ? "" : "s"}</small></summary>
      <div class="date-acc-body">${rows.map(signalRowHtml).join("")}</div>
    </details>`).join("");
}

function renderHistory() {
  const trades = Array.isArray(state.data?.trades) ? state.data.trades : [];
  const open = trades.map((t, i) => ({ t, i })).filter((x) => String(x.t.status).toUpperCase() === "OPEN");
  const closed = trades.map((t, i) => ({ t, i })).filter((x) => String(x.t.status).toUpperCase() === "CLOSED");
  const scans = Array.isArray(state.data?.scan_history) ? state.data.scan_history : [];

  const wins = closed.filter((x) => Number(x.t.pnl) > 0).length;
  const dates = closed.map((x) => dayKey(x.t.closed_at || x.t.opened_at)).filter((k) => k !== "unknown").sort();
  const lastDay = dates[dates.length - 1];
  const dayPnl = lastDay ? closed.filter((x) => dayKey(x.t.closed_at || x.t.opened_at) === lastDay).reduce((s, x) => s + Number(x.t.pnl || 0), 0) : 0;

  $("histSummary").textContent = `${open.length} open · ${closed.length} closed · ${scans.length} scans`;
  $("histClosed").textContent = String(closed.length);
  $("histDailyLbl").textContent = lastDay ? `P/L (${dayLabel(lastDay)})` : "DAY P/L";
  $("histDailyPnl").textContent = lastDay ? inr(dayPnl) : "—";
  $("histDailyPnl").className = lastDay ? (dayPnl >= 0 ? "pos" : "neg") : "";
  $("histWinRate").textContent = closed.length ? `${Math.round((wins / closed.length) * 100)}%` : "—";

  $("histOpenCount").textContent = String(open.length);
  $("histClosedTabCount").textContent = String(closed.length);
  $("histScanCount").textContent = String(scans.length);

  $("histPanelOpen").innerHTML = open.length ? `<div class="pane-section">${open.map((x) => tradeRowHtml(x.t, x.i)).join("")}</div>` : `<div class="empty-box">No open positions</div>`;

  const cGroups = new Map();
  closed.forEach((x) => { const k = dayKey(x.t.closed_at || x.t.opened_at); if (!cGroups.has(k)) cGroups.set(k, []); cGroups.get(k).push(x); });
  $("histPanelClosed").innerHTML = closed.length ? [...cGroups.entries()].sort((a, b) => b[0].localeCompare(a[0])).map(([k, rows], i) => `
    <details class="date-acc" ${i === 0 ? "open" : ""}>
      <summary><span>${esc(dayLabel(k))}</span><small>${rows.length} trade${rows.length === 1 ? "" : "s"}</small></summary>
      <div class="date-acc-body">${rows.map((x) => tradeRowHtml(x.t, x.i)).join("")}</div>
    </details>`).join("") : `<div class="empty-box">No completed trades</div>`;

  const stratName = (id) => (state.data?.strategies || []).find((x) => x.id === id)?.name || id;
  $("histPanelScans").innerHTML = scans.length ? scans.slice(0, 30).map((s) => {
    const p = s.payload || {};
    const st = String(s.status || "OK").toUpperCase();
    const ok = st === "OK" || st === "COMPLETE" || st === "SUCCESS";
    const err = s.error || p.error || (Array.isArray(p.errors) && p.errors.length ? p.errors.join("; ") : "");
    return `<details class="date-acc">
      <summary><span><b>${esc(stratName(s.strategy_id))}</b> · ${tsFmt(s.finished_at || s.started_at)}</span><span class="badge ${ok ? "buy" : "sell"}">${ok ? "SUCCESS" : "FAILED"}</span></summary>
      <div class="date-acc-body row-meta">Checked: ${p.checked || 0} · Directional: ${p.directional || 0} · Sent: ${p.sent || 0}${err ? ` · Error: ${esc(err)}` : ""}</div>
    </details>`;
  }).join("") : `<div class="empty-box">No scan history</div>`;
}

async function loadCalendar() {
  $("calStatusText").textContent = "Loading…";
  try {
    const r = await fetch(`/api/calendar?date=${encodeURIComponent(state.calDate)}&impact=${encodeURIComponent(state.calImpact)}`, { cache: "no-store" });
    state.calendar = await r.json();
    const c = state.calendar || {}, cnt = c.counts || {}, items = c.items || [];
    $("calStatusText").textContent = `${c.status || "OK"}${c.fetched_at ? ` · ${tsFmt(c.fetched_at)}` : ""}`;
    $("calAll").textContent = String((cnt.high || 0) + (cnt.medium || 0) + (cnt.low || 0) + (cnt.holiday || 0) || items.length);
    $("calHigh").textContent = String(cnt.high || 0);
    $("calMed").textContent = String(cnt.medium || 0);
    $("calLow").textContent = String((cnt.low || 0) + (cnt.holiday || 0));
    $("calList").innerHTML = items.length ? items.map((ev) => {
      const imp = String(ev.impact || "low").toLowerCase();
      const impCls = imp.includes("high") ? "high" : imp.includes("med") ? "medium" : "low";
      const hasVals = [ev.actual, ev.forecast, ev.previous].some((v) => v && String(v).trim() && String(v).trim() !== "—");
      return `<details class="date-acc cal-card impact-${impCls}">
        <summary><span><b class="mono">${esc(ev.time || "All day")}</b> · <b class="cal-cur">${esc(ev.currency || "")}</b> · ${esc(ev.title)}</span><span class="badge ${impCls}">${esc(ev.impact || "Low")}</span></summary>
        <div class="date-acc-body row-meta">${hasVals ? `Actual: ${esc(ev.actual || "—")} · Forecast: ${esc(ev.forecast || "—")} · Prev: ${esc(ev.previous || "—")}` : "No actual/forecast details available from feed."}</div>
      </details>`;
    }).join("") : `<div class="empty-box">${esc(c.message || "No events for selected date/filter.")}</div>`;
  } catch (e) { $("calStatusText").textContent = e.message; }
}

async function loadTools() {
  const d = state.data || {};
  const strats = d.strategies || [];
  $("btStrategy").innerHTML = strats.map((s) => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join("");
  const fillBtSymbols = () => {
    const sid = $("btStrategy").value;
    const st = strats.find((x) => x.id === sid);
    const allowed = new Set(st?.assets || []);
    const all = d.backtest_assets || [];
    const nonIdx = all.filter((a) => !["^NSEI", "^NSEBANK", "^BSESN"].includes(a.key || a.ticker));
    const baseList = nonIdx.length ? nonIdx : all;
    const list = allowed.size ? baseList.filter((a) => allowed.has(a.key) || allowed.has(a.ticker)) : baseList;
    const finalList = list.length ? list : baseList;
    $("btSymbol").innerHTML = finalList.map((a) => `<option value="${esc(a.key || a.ticker)}">${esc(a.label)}</option>`).join("");
  };
  const setBacktestPeriods = () => {
    const fiveMin = [["5d", "5 days"], ["30d", "30 days"], ["60d", "60 days"]];
    const standard = [["30d", "30 days"], ["3mo", "3 months"], ["6mo", "6 months"], ["1y", "1 year"], ["2y", "2 years"]];
    const options = $("btStrategy").value === "engulfing_66_sma_5m" ? fiveMin : standard;
    const previous = $("btPeriod").value;
    $("btPeriod").innerHTML = options.map(([value, label]) => `<option value="${value}">${label}</option>`).join("");
    $("btPeriod").value = options.some(([value]) => value === previous) ? previous : options[0][0];
  };
  fillBtSymbols();
  setBacktestPeriods();
  $("btStrategy").onchange = () => { fillBtSymbols(); setBacktestPeriods(); };

  const accts = d.accounts?.data || [];
  $("toolsAcctCount").textContent = `${accts.length} books`;
  $("toolsAccounts").innerHTML = accts.map((a) => `
    <div class="acct-line" style="cursor:default">
      <b>${esc(acctName(a.name))}</b>
      <span>${inr(a.balance)}</span>
      <span class="row-meta">Risk ${inr(a.risk_per_trade || 2000)}</span>
      <span class="row-meta">${a.trades_today || 0}/${a.daily_trade_limit || 0} today</span>
    </div>`).join("");

  $("toolsStratCount").textContent = `${strats.length} strategies · ${(d.universe?.count || 25)} assets`;
  $("toolsContract").innerHTML = strats.map((s) => {
    const assets = s.assets || [];
    const assetSummary = assets.length >= 20 ? `All ${assets.length} universe assets (NSE + Global)` : assets.map(symName).join(", ");
    return `<div class="ledger-row"><div class="row-top"><span class="row-title"><b>${esc(s.name)}</b><small class="row-meta">v${esc(s.version)}</small></span><span class="badge closed strat-tf">${esc((s.timeframes || []).join(","))}</span></div>
    <div class="row-bot two-col row-meta"><span>${esc(assetSummary)}</span><span>Books: ${esc([...new Set(Object.values(s.routes || {}).flat().map(acctName))].join(", ") || acctName(s.account))}</span></div></div>`;
  }).join("");

  try {
    const [sr, nr] = await Promise.all([fetch("/api/settings"), fetch("/api/notifications")]);
    const sj = await sr.json(), nj = await nr.json();
    const sess = sj.settings?.session || {};
    $("toolsSessionTag").textContent = `NY ${sess.start_hour ?? 8}:00–${sess.end_hour ?? 17}:00 (${sess.active_now ? "OPEN" : "CLOSED"})`;
    $("toolsRouting").innerHTML = (sj.settings?.rules || []).map((r) => `
      <div class="ledger-row"><div class="row-top"><span class="row-title">${esc(acctName(r.account))}</span><span class="row-meta">${r.in_ny_session === true ? "NY Session" : r.in_ny_session === false ? "Outside NY" : "Anytime"}</span></div>
      <div class="row-bot two-col row-meta"><span>${r.strategies ? r.strategies.join(", ") : "All strategies"}</span><span>${r.asset_groups ? r.asset_groups.join(", ") : "All groups"}</span></div></div>`).join("");

    const chs = nj.channels || [];
    $("toolsNotifyTag").textContent = `${chs.filter((c) => c.enabled).length}/${chs.length} enabled`;
    const termHtml = `<div class="ledger-row">
      <div class="row-top"><span class="row-title">Quick Actions &amp; Terminals</span><span class="row-meta">Oracle VM</span></div>
      <div class="row-bot" style="display:flex;flex-wrap:wrap;gap:8px;margin-top:8px">
        <button class="btn primary" id="tgTestBtn" type="button" style="flex:1;min-width:110px">Test Telegram</button>
        <a class="btn" id="openalgoBtn" href="https://openalgo.multibotgo.duckdns.org" target="_blank" rel="noopener" style="flex:1;min-width:100px;text-align:center;text-decoration:none">OpenAlgo</a>
        <a class="btn" id="octobotBtn" href="https://octobot.multibotgo.duckdns.org" target="_blank" rel="noopener" style="flex:1;min-width:100px;text-align:center;text-decoration:none">OctoBot</a>
      </div>
    </div>`;
    $("toolsNotify").innerHTML = termHtml + chs.map((c) => `
      <div class="ledger-row"><div class="row-top"><span class="row-title">${esc(c.label || c.id)} (${esc(c.type)})</span><span class="badge ${c.enabled ? "buy" : "closed"}">${c.enabled ? "Enabled" : "Off"}</span></div>
      <div class="row-bot row-meta"><span>Events: ${(c.events || []).join(", ")}</span><span>${c.has_target ? "Configured" : "Not set"}</span></div></div>`).join("");
    const tgBtn = $("tgTestBtn");
    if (tgBtn) tgBtn.onclick = async () => {
      tgBtn.disabled = true; tgBtn.textContent = "Sending…";
      try {
        const r = await fetch("/api/telegram/test", { method: "POST" });
        const d = await r.json();
        tgBtn.textContent = d.ok ? "Sent!" : ("Err: " + (d.error || "failed"));
      } catch (e) { tgBtn.textContent = "Failed"; }
      setTimeout(() => { tgBtn.disabled = false; tgBtn.textContent = "Test Telegram"; }, 3000);
    };
  } catch (e) { console.warn("Tools extra load failed", e); }
}


let _btChart = null;
function resampleCandles(candles, tfSec) {
  if (!tfSec || tfSec <= 0) return candles;
  const out = [];
  let cur = null;
  const istOffset = 19800; // +05:30 IST in seconds for daily bucket alignment
  for (const c of candles) {
    const b = tfSec >= 86400
      ? Math.floor((c.time + istOffset) / 86400) * 86400 - istOffset
      : Math.floor(c.time / tfSec) * tfSec;
    if (!cur || cur.time !== b) {
      if (cur) out.push(cur);
      cur = { time: b, open: c.open, high: c.high, low: c.low, close: c.close };
    } else {
      if (c.high > cur.high) cur.high = c.high;
      if (c.low < cur.low) cur.low = c.low;
      cur.close = c.close;
    }
  }
  if (cur) out.push(cur);
  return out;
}

function calcEMA(candles, n) {
  const k = 2 / (n + 1), out = [];
  let prev = null;
  for (const c of candles) {
    prev = prev === null ? c.close : c.close * k + prev * (1 - k);
    out.push({ time: c.time, value: Number(prev.toFixed(2)) });
  }
  return out;
}

function calcSMA(candles, n) {
  const out = [];
  for (let i = n - 1; i < candles.length; i++) {
    let s = 0;
    for (let j = i - n + 1; j <= i; j++) s += candles[j].close;
    out.push({ time: candles[i].time, value: Number((s / n).toFixed(2)) });
  }
  return out;
}

function calcBB(candles, n = 20, mult = 2) {
  const up = [], lo = [];
  for (let i = n - 1; i < candles.length; i++) {
    let s = 0;
    for (let j = i - n + 1; j <= i; j++) s += candles[j].close;
    const mean = s / n;
    let v = 0;
    for (let j = i - n + 1; j <= i; j++) v += Math.pow(candles[j].close - mean, 2);
    const sd = Math.sqrt(v / n);
    up.push({ time: candles[i].time, value: Number((mean + mult * sd).toFixed(2)) });
    lo.push({ time: candles[i].time, value: Number((mean - mult * sd).toFixed(2)) });
  }
  return { up, lo };
}

function renderTvProChart(opts) {
  const { wrapId, metaId, toolsId, whyId, rawCandles, trades, titleMeta } = opts;
  const wrap = $(wrapId), tools = $(toolsId), whyEl = $(whyId);
  if (!wrap || !window.LightweightCharts || !rawCandles || !rawCandles.length) return;

  wrap._tvOpts = opts;
  const st = wrap._tvState || { tf: 0, ema20: true, sma50: false, bb: false, fitAll: false };
  wrap._tvState = st;

  if (tools && !tools.dataset.bound) {
    tools.dataset.bound = "1";
    const tfs = [[0, "Raw"], [300, "5m"], [900, "15m"], [3600, "1h"], [86400, "1D"]];
    tools.innerHTML =
      tfs.map(([sec, lbl]) => `<button class="chip ${st.tf===sec?"active":""}" data-tf="${sec}" type="button" style="min-height:24px;padding:2px 8px;font-size:11px">${lbl}</button>`).join("") +
      `<button class="chip" data-fit="1" type="button" style="min-height:24px;padding:2px 8px;font-size:11px" title="Fit all candles">Fit All</button>` +
      `<label style="font-size:11px;display:inline-flex;align-items:center;gap:3px;margin-left:4px"><input type="checkbox" data-ind="ema20" ${st.ema20?"checked":""}> EMA20</label>` +
      `<label style="font-size:11px;display:inline-flex;align-items:center;gap:3px"><input type="checkbox" data-ind="sma50" ${st.sma50?"checked":""}> SMA50</label>` +
      `<label style="font-size:11px;display:inline-flex;align-items:center;gap:3px"><input type="checkbox" data-ind="bb" ${st.bb?"checked":""}> BB(20)</label>`;
    tools.querySelectorAll("[data-tf]").forEach((b) => {
      b.onclick = () => {
        st.tf = Number(b.dataset.tf);
        st.fitAll = false;
        tools.querySelectorAll("[data-tf]").forEach((x) => x.classList.toggle("active", Number(x.dataset.tf) === st.tf));
        if (wrap._tvOpts) renderTvProChart(wrap._tvOpts);
      };
    });
    const fitBtn = tools.querySelector("[data-fit]");
    if (fitBtn) {
      fitBtn.onclick = () => {
        st.fitAll = !st.fitAll;
        if (wrap._tvChart) {
          if (st.fitAll) wrap._tvChart.timeScale().fitContent();
          else {
            const n = wrap._tvCount || 0;
            if (n > 180) wrap._tvChart.timeScale().setVisibleLogicalRange({ from: n - 160, to: n + 5 });
            else wrap._tvChart.timeScale().fitContent();
          }
        }
      };
    }
    tools.querySelectorAll("[data-ind]").forEach((cb) => {
      cb.onchange = () => {
        st[cb.dataset.ind] = cb.checked;
        if (wrap._tvOpts) renderTvProChart(wrap._tvOpts);
      };
    });
  }

  const seenT = new Set();
  const baseCandles = [...rawCandles].sort((a, b) => a.time - b.time).filter((c) => !seenT.has(c.time) && seenT.add(c.time));
  const candles = resampleCandles(baseCandles, st.tf);
  wrap._tvCount = candles.length;
  const tfNames = { 0: "Raw", 300: "5m", 900: "15m", 3600: "1h", 86400: "1D" };
  const tfLbl = st.tf ? tfNames[st.tf] : titleMeta;
  if ($(metaId)) $(metaId).textContent = `${titleMeta.split(" · ")[0]} · ${tfLbl} · ${candles.length} bars · ${(trades||[]).length} trades`;

  if (wrap._tvChart) {
    try { wrap._tvChart.remove(); } catch (_) {}
    wrap._tvChart = null;
  }
  wrap.innerHTML = "";
  wrap.style.position = "relative";
  const bg = "#131722", text = "#d1d4dc", gridColor = "rgba(42, 46, 57, 0.5)", border = "#2b2b43", up = "#26a69a", down = "#ef5350";
  wrap.style.background = bg;
  wrap.style.borderRadius = "6px";

  const istTooltipFmt = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
  const istDayFmt = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short" });
  const istTimeFmt = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false });
  const chartH = window.innerWidth <= 760 ? 300 : 400;
  wrap.style.height = `${chartH}px`;

  const chart = LightweightCharts.createChart(wrap, {
    autoSize: true, height: chartH,
    layout: { background: { type: "solid", color: bg }, textColor: text },
    grid: { vertLines: { color: gridColor }, horzLines: { color: gridColor } },
    crosshair: { mode: LightweightCharts.CrosshairMode ? LightweightCharts.CrosshairMode.Normal : 0 },
    handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true },
    handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
    localization: { timeFormatter: (t) => istTooltipFmt.format(new Date(t * 1000)) },
    timeScale: {
      timeVisible: st.tf < 86400,
      secondsVisible: false,
      borderColor: border,
      rightOffset: 6,
      barSpacing: 7,
      tickMarkFormatter: (t, tickType) => {
        const d = new Date(t * 1000);
        return tickType >= 3 ? istTimeFmt.format(d) : istDayFmt.format(d);
      },
    },
    rightPriceScale: { autoScale: true, borderColor: border, scaleMargins: { top: 0.16, bottom: 0.12 } },
  });
  wrap._tvChart = chart;

  const series = chart.addCandlestickSeries({ upColor: up, downColor: down, borderUpColor: up, borderDownColor: down, wickUpColor: up, wickDownColor: down });
  series.setData(candles);

  // Top-left TradingView-style live OHLC legend
  const legend = document.createElement("div");
  legend.style.cssText = "position:absolute;top:8px;left:10px;z-index:10;pointer-events:none;font:600 11px var(--mono);color:#d1d4dc;background:rgba(19,23,34,0.75);padding:3px 8px;border-radius:4px";
  const lastC = candles[candles.length - 1];
  const fmtBar = (c) => `O <span style="color:#fff">${c.open}</span> H <span style="color:#26a69a">${c.high}</span> L <span style="color:#ef5350">${c.low}</span> C <span style="color:${c.close>=c.open?"#26a69a":"#ef5350"}">${c.close}</span>`;
  legend.innerHTML = fmtBar(lastC);
  wrap.appendChild(legend);

  if (st.ema20 && candles.length >= 2) {
    chart.addLineSeries({ color: "#38bdf8", lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false }).setData(calcEMA(candles, 20));
  }
  if (st.sma50 && candles.length >= 50) {
    chart.addLineSeries({ color: "#f59e0b", lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false }).setData(calcSMA(candles, 50));
  }
  if (st.bb && candles.length >= 20) {
    const bb = calcBB(candles, 20, 2);
    chart.addLineSeries({ color: "#a78bfa", lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false }).setData(bb.up);
    chart.addLineSeries({ color: "#a78bfa", lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false }).setData(bb.lo);
  }

  const cTimes = candles.map((c) => c.time);
  const snapTime = (epochSec) => {
    let lo = 0, hi = cTimes.length - 1;
    if (hi < 0) return epochSec;
    if (epochSec <= cTimes[0]) return cTimes[0];
    if (epochSec >= cTimes[hi]) return cTimes[hi];
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (cTimes[mid] === epochSec) return cTimes[mid];
      if (cTimes[mid] < epochSec) lo = mid + 1;
      else hi = mid - 1;
    }
    return (cTimes[lo] - epochSec) < (epochSec - cTimes[hi]) ? cTimes[lo] : cTimes[hi];
  };

  const markers = [];
  const reasonMap = new Map();
  (trades || []).forEach((t) => {
    const rawTs = t.timestamp ? Math.floor(new Date(t.timestamp).getTime() / 1000) : (t.date && t.entry_time ? Math.floor(new Date(`${t.date}T${t.entry_time}:00+05:30`).getTime() / 1000) : null);
    if (!rawTs || isNaN(rawTs)) return;
    const enT = snapTime(rawTs);
    const dir = (t.direction || t.side || "").toUpperCase();
    const isBuy = dir === "BUY";
    const lbl = t.leg ? `${dir} ${t.leg}` : dir;
    const pnlVal = t.net_pnl !== undefined ? t.net_pnl : t.pnl;
    const whyText = `${lbl} @ ${t.entry ?? t.entry_px} → Exit @ ${t.exit ?? t.exit_px} | ${t.reason || t.exit_reason || "SIGNAL"} | PnL: ${inr(pnlVal || 0)}`;
    reasonMap.set(enT, (reasonMap.get(enT) ? reasonMap.get(enT) + " · " : "") + whyText);
    markers.push({ time: enT, position: isBuy ? "belowBar" : "aboveBar", color: isBuy ? up : down, shape: isBuy ? "arrowUp" : "arrowDown", text: isBuy ? "B" : "S" });

    const rawEx = t.exit_timestamp ? Math.floor(new Date(t.exit_timestamp).getTime() / 1000) : (t.date && t.exit_time ? Math.floor(new Date(`${t.date}T${t.exit_time}:00+05:30`).getTime() / 1000) : null);
    if (rawEx && !isNaN(rawEx)) {
      const exT = snapTime(rawEx);
      if (exT !== enT) {
        reasonMap.set(exT, (reasonMap.get(exT) ? reasonMap.get(exT) + " · " : "") + whyText);
        markers.push({ time: exT, position: isBuy ? "aboveBar" : "belowBar", color: (pnlVal || 0) >= 0 ? "#facc15" : "#fb7185", shape: "circle", text: (pnlVal || 0) >= 0 ? "✓" : "✕" });
      }
    }
  });
  markers.sort((a, b) => a.time - b.time);
  series.setMarkers(markers);

  // Readable default zoom (last ~160 candles) so candlesticks aren't squished on 4000+ bars
  if (!st.fitAll && candles.length > 200) {
    chart.timeScale().setVisibleLogicalRange({ from: candles.length - 160, to: candles.length + 6 });
  } else {
    chart.timeScale().fitContent();
  }

  if (whyEl) {
    const latestWhy = markers.length ? reasonMap.get(markers[markers.length - 1].time) : "No executed trades in visible bar range.";
    whyEl.innerHTML = `<b>Latest Trade:</b> ${esc(latestWhy)} <span style="opacity:.7">(${markers.length} markers plotted · scroll/drag to pan · hover any bar)</span>`;
  }
  chart.subscribeCrosshairMove((param) => {
    if (!param || !param.time) { legend.innerHTML = fmtBar(lastC); return; }
    const bar = param.seriesData ? param.seriesData.get(series) : null;
    if (bar && bar.open !== undefined) legend.innerHTML = fmtBar(bar);
    if (whyEl) {
      const msg = reasonMap.get(param.time);
      if (msg) whyEl.innerHTML = `<b>Selected Bar Trade:</b> ${esc(msg)}`;
    }
  });
}

function renderBtChart(res) {
  const card = $("btChartCard");
  if (!card || !res.candles || !res.candles.length) {
    if (card) card.hidden = true;
    return;
  }
  card.hidden = false;
  renderTvProChart({
    wrapId: "btChartWrap", metaId: "btChartMeta", toolsId: "btChartTools", whyId: "btTradeWhy",
    rawCandles: res.candles, trades: res.trades || [],
    titleMeta: `${res.symbol} · ${res.data_interval || "1h"}`,
  });
}

async function updateBtRange() {
  const s = $("btStrategy")?.value, sym = $("btSymbol")?.value;
  if (!s || !sym) return;
  try {
    const r = await fetch(`/api/backtest/range?strategy=${encodeURIComponent(s)}&symbol=${encodeURIComponent(sym)}`);
    const d = await r.json();
    if (d.ok && d.min && d.max) {
      const clampDate = (el) => {
        if (!el) return;
        el.min = d.min; el.max = d.max;
        if (el.value && el.value > d.max) el.value = d.max;
        if (el.value && el.value < d.min) el.value = d.min;
        el.onchange = () => {
          if (el.value && el.value > d.max) el.value = d.max;
          if (el.value && el.value < d.min) el.value = d.min;
        };
      };
      clampDate($("btStart"));
      clampDate($("btEnd"));
      $("btStatus").textContent = `Data available (${d.interval}): ${d.min} → ${d.max}`;
    }
  } catch (e) {}
}

async function runBacktest() {
  const btn = $("btRunBtn"); btn.disabled = true;
  $("btStatus").textContent = "Running backtest on Yahoo candles…";
  $("btResults").hidden = true; if ($("btChartCard")) $("btChartCard").hidden = true;
  try {
    const qsObj = { strategy: $("btStrategy").value, symbol: $("btSymbol").value, period: $("btPeriod").value };
    const sVal = $("btStart")?.value || "", eVal = $("btEnd")?.value || "";
    if (sVal && eVal && sVal > eVal) { $("btStatus").textContent = "Error: Start date must be before End date."; btn.disabled = false; return; }
    if (sVal) qsObj.start = sVal;
    if ($("btEnd") && $("btEnd").value) qsObj.end = $("btEnd").value;
    if ($("btPeriod").value === "6mo" && $("btSubPeriod")) qsObj.sub = $("btSubPeriod").value;
    const qs = new URLSearchParams(qsObj);
    const r = await fetch(`/api/backtest?${qs}`, { cache: "no-store" });
    const res = await r.json();
    if (!res.ok) throw new Error(res.error || "Backtest failed");
    renderBtChart(res);

    const dataRange = res.data_start && res.data_end ? `${dayLabel(dayKey(res.data_start))} → ${dayLabel(dayKey(res.data_end))}` : "";
    const shownPer = res.requested_period || res.period;
    $("btStatus").textContent = `${res.strategy} · ${res.symbol} · ${shownPer} (${res.candle_count} bars)${dataRange ? ` · ${dataRange}` : ""}`;
    const m = res.metrics || {};
    const sigs = Array.isArray(res.signals) ? res.signals : [];
    const trades = Array.isArray(res.trades) ? res.trades : [];
    const eqCurve = Array.isArray(res.equity_curve) ? res.equity_curve : [];
    const startFund = eqCurve.length ? Number(eqCurve[0].equity || 0) : 0;
    const endFund = eqCurve.length ? Number(eqCurve[eqCurve.length - 1].equity || 0) : startFund;
    const netFund = endFund - startFund;
    const totalDir = (res.buy_signals ?? 0) + (res.sell_signals ?? 0) || sigs.length;
    const sigRows = sigs.length ? sigs.slice().reverse().map((s) => {
      const dir = String(s.direction || s.signal || "").toUpperCase();
      return `<article class="ledger-row bt-item">
        <div class="row-top">
          <span class="row-title"><span class="badge ${dir === "BUY" ? "buy" : "sell"}">${esc(dir)}</span><span class="mono">${tsFmt(s.timestamp)}</span></span>
          <span class="mono"><b style="color:var(--accent)">E ${px(s.entry)}</b></span>
        </div>
        <div class="bt-inline-meta">
          <span>SL <b class="neg">${px(s.stop_loss)}</b></span>
          <span>TP <b class="pos">${px(s.take_profit)}</b></span>
        </div>
      </article>`;
    }).join("") : `<div class="empty-box">No signals generated in this period</div>`;
    const tradeRows = trades.length ? trades.slice().reverse().map((tr) => {
      const dir = String(tr.direction || "").toUpperCase();
      const pnl = Number(tr.pnl || 0);
      return `<article class="ledger-row bt-item">
        <div class="row-top">
          <span class="row-title"><span class="badge ${dir === "BUY" ? "buy" : "sell"}">${esc(dir)}</span><span class="mono">${tsFmt(tr.timestamp)}</span></span>
          <span class="pnl-prominent ${pnl >= 0 ? "pos" : "neg"}">${inr(pnl)}</span>
        </div>
        <div class="bt-inline-meta">
          <span>${px(tr.entry)} → ${px(tr.exit)}</span>
          <span>${tr.bars_held || 0} bars${tr.exit_reason ? ` · ${esc(tr.exit_reason)}` : ""}</span>
        </div>
      </article>`;
    }).join("") : `<div class="empty-box">No trades taken in this period</div>`;
    $("btResults").innerHTML = `
      <div class="kpi-bar six inline" style="margin:8px 0 6px">
        <div class="kpi-item"><small>START</small><strong>${inr(startFund)}</strong></div>
        <div class="kpi-item"><small>END</small><strong class="${netFund >= 0 ? "pos" : "neg"}">${inr(endFund)}</strong></div>
        <div class="kpi-item"><small>RETURN</small><strong class="${m.return_pct >= 0 ? "pos" : "neg"}">${Number(m.return_pct || 0).toFixed(2)}%</strong></div>
        <div class="kpi-item"><small>TRADES</small><strong>${res.trades_taken || trades.length}</strong></div>
        <div class="kpi-item"><small>WIN RATE</small><strong>${Number(m.win_rate_pct || 0).toFixed(1)}%</strong></div>
        <div class="kpi-item"><small>RATING</small><strong>${esc(m.rating_label || "—")}</strong></div>
      </div>
      <div class="bt-fund-strip">
        <span>${esc(res.data_interval || "")} · ${totalDir} signals (${res.buy_signals || 0}B / ${res.sell_signals || 0}S)</span>
        <span>Max DD <b class="neg">${Number(m.max_drawdown_pct || 0).toFixed(2)}%</b> · Sharpe <b>${Number(m.sharpe || 0).toFixed(2)}</b></span>
      </div>
      <div class="chart-box">${equitySvg(eqCurve)}</div>
      <div class="bt-split">
        <div class="bt-box">
          <div class="sec-head"><b>Signals Generated</b><small>${sigs.length} shown / ${totalDir}</small></div>
          <div class="bt-scroll">${sigRows}</div>
        </div>
        <div class="bt-box">
          <div class="sec-head"><b>Trades Taken</b><small>${trades.length} completed</small></div>
          <div class="bt-scroll">${tradeRows}</div>
        </div>
      </div>`;
    $("btResults").hidden = false;

    if (res.resolved_range_label) {
      $("btStatus").textContent = `${res.resolved_range_label} · ${res.symbol} (${res.candle_count} bars)`;
    }
    if (res.period_breakdown && res.period_breakdown.length) {
      const rows = res.period_breakdown.map((b) => {
        const wr = b.trades ? Math.round((b.wins / b.trades) * 100) + "%" : "—";
        const cls = b.pnl >= 0 ? "buy" : "sell";
        return `<div class="ledger-row"><div class="row-top"><span class="row-title">${esc(b.label)}</span><span class="badge ${cls}">₹${b.pnl.toLocaleString("en-IN")}</span></div><div class="row-bot row-meta"><span>Signals: ${b.signals}</span><span>Trades: ${b.trades} (Win ${wr})</span></div></div>`;
      }).join("");
      $("btResults").insertAdjacentHTML("afterbegin", `<div class="bt-box" style="margin-bottom:12px"><div class="sec-head"><b>Period Breakdown</b><button class="btn" id="btToggleBd" type="button" style="padding:2px 8px;font-size:11px">Hide</button></div><div id="btBdList" class="ledger-list" style="margin-top:8px">${rows}</div></div>`);
      const tbtn = $("btToggleBd");
      if (tbtn) tbtn.onclick = () => { const l = $("btBdList"); l.hidden = !l.hidden; tbtn.textContent = l.hidden ? "Show" : "Hide"; };
    }

    if ($("btClearBtn")) $("btClearBtn").hidden = false;
  } catch (e) { $("btStatus").textContent = `Error: ${e.message}`; }
  finally { btn.disabled = false; }
}

function clearBacktest() {
  $("btResults").hidden = true;
  $("btResults").innerHTML = "";
  $("btStatus").textContent = "Select strategy, asset and period to test.";
  if ($("btClearBtn")) $("btClearBtn").hidden = true;
}

function openTradeDrawer(idx, btn) {
  const t = (state.data?.trades || [])[idx]; if (!t) return;
  const card = btn?.closest(".ledger-row");
  const box = card?.querySelector(".inline-detail");
  if (!box) return;
  const isOpen = !box.hidden;
  if (isOpen) {
    box.hidden = true;
    btn.textContent = "View";
    btn.setAttribute("aria-expanded", "false");
    return;
  }
  const plan = t.plan || t;
  const isClosed = String(t.status || "").toUpperCase() === "CLOSED";
  box.innerHTML = `<div class="kv-strip">
    <span><small>Acct</small><b>${esc(acctName(t.account))}</b></span>
    <span><small>Qty</small><b>${Number(t.qty || 0).toFixed(2)}</b></span>
    <span><small>SL</small><b class="neg">${px(plan.stop_loss ?? t.sl)}</b></span>
    <span><small>TP</small><b class="pos">${px(plan.take_profit ?? t.tp)}</b></span>
    <span><small>${isClosed ? "Exit" : "Risk"}</small><b>${isClosed ? px(t.exit_price) : inr(t.planned_risk)}</b></span>
    <span><small>${isClosed ? "Closed" : "Open"}</small><b>${tsFmt(isClosed ? t.closed_at : t.opened_at)}</b></span>
  </div>`;
  box.hidden = false;
  btn.textContent = "Hide";
  btn.setAttribute("aria-expanded", "true");
}

async function loadDashboard() {
  // The minute poll, manual refresh and retry button share one in-flight request.
  if (state.dashboardLoading) return;
  state.dashboardLoading = true;
  try {
    const hdr = state.etag ? { "If-None-Match": state.etag } : {};
    const r = await fetch("/api/dashboard", { cache: "no-store", headers: hdr });
    if (r.status === 304) {
      $("statusText").textContent = "ONLINE";
      $("statusPill").classList.remove("offline");
      $("connBanner").hidden = true;
      return;
    }
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const etag = r.headers.get("ETag");
    if (etag) state.etag = etag;
    const payload = await r.json();
    if (!payload || payload.ok === false) throw new Error(payload?.error || "Dashboard data unavailable");
    state.data = payload;
    $("statusText").textContent = "ONLINE";
    $("statusPill").classList.remove("offline");
    $("connBanner").hidden = true;
    renderOverview();
    renderSignals();
    renderHistory();
    if (state.page === "tools") loadTools();
  } catch (e) {
    $("statusText").textContent = "OFFLINE";
    $("statusPill").classList.add("offline");
    const banner = $("connBanner");
    banner.replaceChildren(document.createTextNode(`Connection issue: ${e.message} `));
    const retry = document.createElement("button");
    retry.type = "button";
    retry.id = "dashboardRetryBtn";
    retry.className = "btn-mini";
    retry.textContent = "Retry";
    banner.append(retry);
    banner.hidden = false;
  } finally {
    state.dashboardLoading = false;
  }
}

document.addEventListener("DOMContentLoaded", () => {
  applyPrefs();
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  $("calDate").value = state.calDate;
  const tick = () => { $("clockChip").textContent = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }).format(new Date()); };
  tick(); setInterval(tick, 1000);

  document.addEventListener("click", (e) => {
    const retry = e.target.closest("#dashboardRetryBtn");
    if (retry) { loadDashboard(); return; }
    const nav = e.target.closest("[data-page],[data-page-link]");
    if (nav) { e.preventDefault(); setPage(nav.dataset.page || nav.dataset.pageLink); return; }
    const ht = e.target.closest("[data-hist-tab]");
    if (ht) {
      state.histTab = ht.dataset.histTab;
      $$("#histTabs .seg-btn").forEach((b) => b.classList.toggle("active", b === ht));
      $("histPanelOpen").hidden = state.histTab !== "open";
      $("histPanelClosed").hidden = state.histTab !== "closed";
      $("histPanelScans").hidden = state.histTab !== "scans";
      return;
    }
    const tr = e.target.closest("[data-trade-idx]");
    if (tr) { openTradeDrawer(Number(tr.dataset.tradeIdx), tr); return; }
    const ci = e.target.closest("[data-impact]");
    if (ci) {
      state.calImpact = ci.dataset.impact;
      $$("#calImpactChips .chip").forEach((b) => b.classList.toggle("active", b === ci));
      loadCalendar(); return;
    }
    const st = e.target.closest("[data-style-set]");
    if (st) { localStorage.setItem("v2-style", st.dataset.styleSet); applyPrefs(); return; }
    const th = e.target.closest("[data-theme-set]");
    if (th) { localStorage.setItem("v2-theme", th.dataset.themeSet); applyPrefs(); return; }
    const ac = e.target.closest("[data-accent-set]");
    if (ac) { localStorage.setItem("v2-accent", ac.dataset.accentSet); applyPrefs(); return; }
    const bg = e.target.closest("[data-bg-set]");
    if (bg) { localStorage.setItem("v2-bg", bg.dataset.bgSet); applyPrefs(); return; }
    const nc = e.target.closest("[data-corners]");
    if (nc) { localStorage.setItem("v2-corners", nc.dataset.corners); applyPrefs(); return; }
  });

  $("styleQuickBtn").onclick = () => {
    const order = ["terminal", "neo", "modern", "purple"];
    const next = order[(order.indexOf(document.documentElement.dataset.style) + 1) % order.length];
    localStorage.setItem("v2-style", next);
    applyPrefs();
  };
  $("themeBtn").onclick = () => { localStorage.setItem("v2-theme", document.documentElement.dataset.theme === "dark" ? "light" : "dark"); applyPrefs(); };
  $("compactBtn").onclick = () => { localStorage.setItem("v2-compact", document.documentElement.dataset.compact === "true" ? "false" : "true"); applyPrefs(); };
  $("motionBtn").onclick = () => { localStorage.setItem("v2-motion", document.documentElement.dataset.reduceMotion === "true" ? "false" : "true"); applyPrefs(); };
  $("refreshBtn").onclick = loadDashboard;
  $("sigRefreshBtn").onclick = loadDashboard;
  $("histRefreshBtn").onclick = loadDashboard;
  $("calRefreshBtn").onclick = loadCalendar;
  $("calDate").onchange = () => { state.calDate = $("calDate").value || state.calDate; loadCalendar(); };
  $("btRunBtn").onclick = runBacktest; if ($("btPeriod")) $("btPeriod").onchange = () => { if ($("btSubWrap")) $("btSubWrap").hidden = $("btPeriod").value !== "6mo"; }; if ($("btStrategy")) $("btStrategy").onchange = updateBtRange; if ($("btSymbol")) $("btSymbol").onchange = updateBtRange; updateBtRange();
  if ($("btClearBtn")) $("btClearBtn").onclick = clearBacktest;
  $("drawerClose").onclick = () => { $("drawerBackdrop").hidden = true; };
  $("drawerBackdrop").onclick = (e) => { if (e.target.id === "drawerBackdrop") $("drawerBackdrop").hidden = true; };
  $("whatsNewBtn").onclick = () => { $("whatsNewBackdrop").hidden = false; };
  $("whatsNewClose").onclick = () => { $("whatsNewBackdrop").hidden = true; };
  $("whatsNewBackdrop").onclick = (e) => { if (e.target.id === "whatsNewBackdrop") $("whatsNewBackdrop").hidden = true; };

  const initial = location.hash.replace("#", "");
  if (["overview", "signals", "history", "calendar", "tools"].includes(initial)) setPage(initial);
  window.addEventListener("hashchange", () => setPage(location.hash.replace("#", "")));

  loadDashboard();
  setInterval(loadDashboard, 60000);
});


// ===== INDICES STRATEGY BUILDER & TESTER =====
const _bldState = { meta: null, legs: [], kind: "options", activeId: "short_straddle_920" };

async function initBuilder() {
  state.builderInit = true;
  try {
    const r = await fetch("/api/builder/templates");
    const d = await r.json();
    if (!d.ok) return;
    _bldState.meta = d;
    const allTpl = [...(d.prebuilt || []), ...(d.saved || [])];
    renderBldTemplates(allTpl);
    if (allTpl.length) selectBldTemplate(allTpl[0]);
    const syncDates = () => {
      const info = d.indices?.[$("bldSymbol")?.value];
      if (!info) return;
      if ($("bldStart")) { $("bldStart").min = info.min_date; $("bldStart").max = info.max_date; }
      if ($("bldEnd")) { $("bldEnd").min = info.min_date; $("bldEnd").max = info.max_date; $("bldEnd").value = info.max_date; }
      if ($("bldDataBadge")) $("bldDataBadge").textContent = `${info.min_date} → ${info.max_date} (${info.option_expiries} expiries)`;
    };
    if ($("bldSymbol")) $("bldSymbol").onchange = syncDates;
    syncDates();
    if ($("bldAddLegBtn")) $("bldAddLegBtn").onclick = () => {
      _bldState.kind = "options";
      _bldState.legs.push({ side: "SELL", option_type: "CE", offset: 0, lots: 1, sl_pct: 25, tp_pct: 0 });
      renderBldLegs();
    };
    if ($("bldSaveBtn")) $("bldSaveBtn").onclick = saveBldStrategy;
    if ($("bldRunBtn")) $("bldRunBtn").onclick = runBuilderTest;
  } catch (e) {
    if ($("bldStatus")) $("bldStatus").textContent = `Builder load error: ${e.message}`;
  }
}

function renderBldTemplates(list) {
  const wrap = $("bldTemplates");
  if (!wrap) return;
  wrap.innerHTML = list.map((t) => `<button class="chip ${t.id === _bldState.activeId ? "active" : ""}" data-tpl="${esc(t.id)}" type="button">${esc(t.name)}</button>`).join("");
  wrap.querySelectorAll("[data-tpl]").forEach((btn) => {
    btn.onclick = () => {
      const tpl = list.find((x) => x.id === btn.dataset.tpl);
      if (tpl) selectBldTemplate(tpl);
      renderBldTemplates(list);
    };
  });
}

function selectBldTemplate(t) {
  _bldState.activeId = t.id;
  _bldState.kind = t.kind || "options";
  _bldState.legs = (t.legs || []).map((l) => ({ ...l }));
  if ($("bldEntry")) $("bldEntry").value = t.entry_time || "09:20";
  if ($("bldExit")) $("bldExit").value = t.exit_time || "15:15";
  if ($("bldExpiry")) $("bldExpiry").value = t.expiry_filter || "all";
  if ($("bldSlip")) $("bldSlip").value = t.slippage_pct ?? 0.5;
  if ($("bldTsl")) $("bldTsl").value = t.tsl_pct ?? 0;
  if ($("bldMtmSl")) $("bldMtmSl").value = t.mtm_sl ?? 0;
  if ($("bldMtmTp")) $("bldMtmTp").value = t.mtm_tp ?? 0;
  if ($("bldMoveCost")) $("bldMoveCost").checked = !!t.move_sl_cost;
  if ($("bldTemplateDesc")) $("bldTemplateDesc").textContent = t.description || "";
  renderBldLegs();
}

function renderBldLegs() {
  const wrap = $("bldLegs");
  if (!wrap) return;
  wrap.innerHTML = _bldState.legs.map((l, i) => `
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(115px,1fr));gap:8px;align-items:end;padding:8px;border:1px solid var(--line);border-radius:var(--radius)">
      <div style="display:flex;flex-direction:column;gap:2px"><small class="muted-note" style="font-size:10.5px">Side (Action)</small><select class="date-input" data-idx="${i}" data-k="side"><option value="SELL" ${l.side==="SELL"?"selected":""}>SELL</option><option value="BUY" ${l.side==="BUY"?"selected":""}>BUY</option></select></div>
      <div style="display:flex;flex-direction:column;gap:2px"><small class="muted-note" style="font-size:10.5px">Type (CE / PE / FUT)</small><select class="date-input" data-idx="${i}" data-k="option_type"><option value="CE" ${l.option_type==="CE"?"selected":""}>CE</option><option value="PE" ${l.option_type==="PE"?"selected":""}>PE</option><option value="FUT" ${l.option_type==="FUT"?"selected":""}>FUT</option></select></div>
      <div style="display:flex;flex-direction:column;gap:2px"><small class="muted-note" style="font-size:10.5px">Strike Offset (0=ATM)</small><input class="date-input" type="number" step="50" data-idx="${i}" data-k="offset" value="${l.offset ?? 0}"></div>
      <div style="display:flex;flex-direction:column;gap:2px"><small class="muted-note" style="font-size:10.5px">Lots (1 lot=75/30/20)</small><input class="date-input" type="number" min="1" max="50" data-idx="${i}" data-k="lots" value="${l.lots ?? 1}"></div>
      <div style="display:flex;flex-direction:column;gap:2px"><small class="muted-note" style="font-size:10.5px">Stop Loss % (0=Off)</small><input class="date-input" type="number" step="0.5" min="0" data-idx="${i}" data-k="sl_pct" value="${l.sl_pct ?? 25}"></div>
      <div style="display:flex;flex-direction:column;gap:2px"><small class="muted-note" style="font-size:10.5px">Target Profit % (0=Off)</small><input class="date-input" type="number" step="0.5" min="0" data-idx="${i}" data-k="tp_pct" value="${l.tp_pct ?? 0}"></div>
      <button class="btn bld-del-btn" type="button" data-del="${i}" title="Remove leg">✕ Remove</button>
    </div>`).join("");
  wrap.querySelectorAll("[data-k]").forEach((el) => {
    el.onchange = () => {
      const idx = Number(el.dataset.idx), k = el.dataset.k;
      _bldState.legs[idx][k] = ["offset", "lots", "sl_pct", "tp_pct"].includes(k) ? Number(el.value) : el.value;
      _bldState.kind = _bldState.legs.some((x) => x.option_type !== "FUT") ? "options" : "futures";
    };
  });
  wrap.querySelectorAll("[data-del]").forEach((btn) => {
    btn.onclick = () => { _bldState.legs.splice(Number(btn.dataset.del), 1); renderBldLegs(); };
  });
}

async function saveBldStrategy() {
  const name = prompt("Name this strategy:", "My Custom F&O Strategy");
  if (!name) return;
  try {
    const r = await fetch("/api/builder/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name, kind: _bldState.kind,
        entry_time: $("bldEntry").value, exit_time: $("bldExit").value,
        expiry_filter: $("bldExpiry").value, slippage_pct: Number($("bldSlip").value || 0.5),
        move_sl_cost: !!$("bldMoveCost")?.checked,
        tsl_pct: Number($("bldTsl")?.value || 0),
        mtm_sl: Number($("bldMtmSl")?.value || 0),
        mtm_tp: Number($("bldMtmTp")?.value || 0),
        legs: _bldState.legs,
      }),
    });
    const d = await r.json();
    if (d.ok) {
      $("bldStatus").textContent = `Saved "${name}".`;
      initBuilder();
    }
  } catch (e) {
    $("bldStatus").textContent = `Save error: ${e.message}`;
  }
}

async function runBuilderTest() {
  $("bldStatus").textContent = "Running local Parquet F&O backtest...";
  $("bldResults").hidden = true;
  try {
    const r = await fetch("/api/builder/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        symbol: $("bldSymbol").value,
        kind: _bldState.kind,
        expiry_filter: $("bldExpiry").value,
        entry_time: $("bldEntry").value,
        exit_time: $("bldExit").value,
        start: $("bldStart").value,
        end: $("bldEnd").value,
        slippage_pct: Number($("bldSlip").value || 0.5),
        move_sl_cost: !!$("bldMoveCost")?.checked,
        tsl_pct: Number($("bldTsl")?.value || 0),
        mtm_sl: Number($("bldMtmSl")?.value || 0),
        mtm_tp: Number($("bldMtmTp")?.value || 0),
        include_costs: $("bldCosts").checked,
        legs: _bldState.legs,
      }),
    });
    const res = await r.json();
    if (!res.ok) throw new Error(res.error || "Builder test failed");
    const m = res.metrics || {};
    $("bldStatus").textContent = `${res.symbol} · ${res.kind.toUpperCase()} · ${res.period} · ${m.days_traded || 0} days (${m.trades || 0} legs)`;

    const wdRows = (res.weekday_breakdown || []).map((w) => `<div class="ledger-row"><div class="row-top"><b>${esc(w.label)} (${w.days}d · ${w.win_rate_pct}% WR)</b><span class="pnl-prominent ${w.net_pnl>=0?"pos":"neg"}">${inr(w.net_pnl)}</span></div></div>`).join("") || `<div class="empty-box">No weekday data</div>`;
    const moRows = (res.monthly_breakdown || []).map((mo) => `<div class="ledger-row"><div class="row-top"><b>${esc(mo.label)} (${mo.days}d · ${mo.win_rate_pct}% WR)</b><span class="pnl-prominent ${mo.net_pnl>=0?"pos":"neg"}">${inr(mo.net_pnl)}</span></div></div>`).join("") || `<div class="empty-box">No monthly data</div>`;
    const trRows = (res.trades || []).slice().reverse().map((tr) => `
      <article class="ledger-row bt-item">
        <div class="row-top">
          <span class="row-title"><span class="badge ${tr.side==="BUY"?"buy":"sell"}">${esc(tr.side)}</span><span class="mono">${esc(tr.date)} · ${esc(tr.leg)}</span></span>
          <span class="pnl-prominent ${tr.net_pnl>=0?"pos":"neg"}">${inr(tr.net_pnl)}</span>
        </div>
        <div class="bt-inline-meta">
          <span>${tr.entry_time}→${tr.exit_time} · ${tr.entry_px}→${tr.exit_px}</span>
          <span>Tax ${inr(tr.costs)} · ${esc(tr.reason)}</span>
        </div>
      </article>`).join("") || `<div class="empty-box">No trades executed in this filter</div>`;

    $("bldResults").innerHTML = `
      <div class="kpi-bar six inline" style="margin:8px 0">
        <div class="kpi-item"><small>NET P&amp;L</small><strong class="${m.net_pnl_inr>=0?"pos":"neg"}">${inr(m.net_pnl_inr||0)}</strong></div>
        <div class="kpi-item"><small>RETURN</small><strong class="${m.return_pct>=0?"pos":"neg"}">${Number(m.return_pct||0).toFixed(2)}%</strong></div>
        <div class="kpi-item"><small>WIN RATE</small><strong>${Number(m.win_rate_pct||0).toFixed(1)}%</strong></div>
        <div class="kpi-item"><small>PROFIT FACTOR</small><strong>${Number(m.profit_factor||0).toFixed(2)}</strong></div>
        <div class="kpi-item"><small>MAX DD</small><strong class="neg">${Number(m.max_dd_pct||0).toFixed(2)}%</strong></div>
        <div class="kpi-item"><small>NSE COSTS</small><strong>${inr(m.total_costs_inr||0)}</strong></div>
      </div>
      <div class="pane-section boxed" style="margin-bottom:12px">
        <div class="sec-head" style="flex-wrap:wrap;gap:8px">
          <div><b>Underlying Spot, Indicators &amp; Trade Markers</b> <small id="bldTvMeta" style="margin-left:6px"></small></div>
          <div id="bldTvTools" style="display:flex;flex-wrap:wrap;align-items:center;gap:6px"></div>
        </div>
        <div id="bldTvWrap" style="width:100%;height:400px;margin-top:8px;background:#131722;border-radius:6px"></div>
        <div id="bldTradeWhy" class="muted-note" style="margin-top:8px;font-size:12px">Hover chart to inspect bars &amp; why trades were taken.</div>
      </div>
      <div class="pane-section boxed" style="margin-bottom:12px">
        <div class="sec-head"><b>Expiry Payoff Diagram (Estimated at Current Spot)</b><small>Zero-line = Breakeven</small></div>
        <div style="margin-top:8px">${renderPayoffSvg(res.payoff_preview)}</div>
      </div>
      <div class="pane-section boxed" style="margin-bottom:12px">
        <div class="sec-head"><b>Equity Curve (Permanent Dark TV)</b><small>Expectancy ${inr(m.expectancy_inr||0)}/day · Avg Win ${inr(m.avg_win_inr||0)} · Avg Loss ${inr(m.avg_loss_inr||0)}</small></div>
        <div id="bldChartWrap" style="width:100%;height:260px;margin-top:8px;background:#131722;border-radius:6px"></div>
      </div>
      <div class="bt-split" style="margin-bottom:12px">
        <div class="bt-box"><div class="sec-head"><b>Day-of-Week Breakdown</b></div><div class="bt-scroll">${wdRows}</div></div>
        <div class="bt-box"><div class="sec-head"><b>Month-by-Month Breakdown</b></div><div class="bt-scroll">${moRows}</div></div>
      </div>
      <div class="bt-box"><div class="sec-head"><b>Executed F&amp;O Legs</b><small>${(res.trades||[]).length} shown</small></div><div class="bt-scroll">${trRows}</div></div>`;
    $("bldResults").hidden = false;

    if ((res.candles || []).length) {
      renderTvProChart({
        wrapId: "bldTvWrap", metaId: "bldTvMeta", toolsId: "bldTvTools", whyId: "bldTradeWhy",
        rawCandles: res.candles, trades: res.trades || [],
        titleMeta: `${res.symbol} · ${res.raw_tf || "1m"} Spot`,
      });
    }
    const wrap = $("bldChartWrap");
    if (wrap && window.LightweightCharts && (res.equity_curve || []).length) {
      const ch = LightweightCharts.createChart(wrap, {
        autoSize: true, height: 300,
        layout: { background: { type: "solid", color: "#131722" }, textColor: "#d1d4dc" },
        grid: { vertLines: { color: "rgba(42,46,57,0.5)" }, horzLines: { color: "rgba(42,46,57,0.5)" } },
        timeScale: { borderColor: "#2b2b43" }, rightPriceScale: { borderColor: "#2b2b43" },
      });
      const area = ch.addAreaSeries({ lineColor: "#26a69a", topColor: "rgba(38,166,154,0.35)", bottomColor: "rgba(38,166,154,0.02)" });
      area.setData(res.equity_curve.map((pt) => ({ time: pt.time, value: pt.equity })));
      ch.timeScale().fitContent();
    }
  } catch (e) {
    $("bldStatus").textContent = `Error: ${e.message}`;
  }
}


// ===== ISOLATED PYTHON STRATEGY LAB =====
const _pyState = { templates: [], activeTpl: "ema_crossover" };

async function initPyLab() {
  state.pylabInit = true;
  try {
    const r = await fetch("/api/pylab/init");
    const d = await r.json();
    if (!d.ok) return;
    _pyState.templates = d.templates || [];
    if ($("pySymbol")) {
      $("pySymbol").innerHTML = (d.symbols || []).map((s) => `<option value="${esc(s.id)}">${esc(s.label)}</option>`).join("");
    }
    const refreshSaved = (scripts) => {
      if (!$("pySaved")) return;
      $("pySaved").innerHTML = `<option value="">-- Unsaved / Template --</option>` +
        (scripts || []).map((s) => `<option value="${esc(s.name)}">${esc(s.name)}.py</option>`).join("");
    };
    refreshSaved(d.scripts || []);

    const renderTpls = () => {
      if (!$("pyTemplates")) return;
      $("pyTemplates").innerHTML = _pyState.templates.map((t) => `<button class="chip ${t.id===_pyState.activeTpl?"active":""}" data-pytpl="${esc(t.id)}" type="button">${esc(t.name)}</button>`).join("");
      $("pyTemplates").querySelectorAll("[data-pytpl]").forEach((b) => {
        b.onclick = () => {
          const tpl = _pyState.templates.find((x) => x.id === b.dataset.pytpl);
          if (tpl) {
            _pyState.activeTpl = tpl.id;
            if ($("pyCode")) $("pyCode").value = tpl.code;
            if ($("pyTplDesc")) $("pyTplDesc").textContent = tpl.description || "";
            if ($("pySaved")) $("pySaved").value = "";
            renderTpls();
          }
        };
      });
    };
    renderTpls();
    if (_pyState.templates.length && $("pyCode") && !$("pyCode").value) {
      $("pyCode").value = _pyState.templates[0].code;
      if ($("pyTplDesc")) $("pyTplDesc").textContent = _pyState.templates[0].description;
    }

    if ($("pyCode")) {
      $("pyCode").onkeydown = (e) => {
        if (e.key === "Tab") {
          e.preventDefault();
          const el = e.target, s = el.selectionStart, end = el.selectionEnd;
          el.value = el.value.substring(0, s) + "    " + el.value.substring(end);
          el.selectionStart = el.selectionEnd = s + 4;
        }
      };
    }

    if ($("pySaved")) $("pySaved").onchange = async () => {
      const nm = $("pySaved").value;
      if (!nm) return;
      const sr = await fetch(`/api/pylab/script?name=${encodeURIComponent(nm)}`);
      const sd = await sr.json();
      if (sd.ok && $("pyCode")) $("pyCode").value = sd.code;
    };

    if ($("pySaveBtn")) $("pySaveBtn").onclick = async () => {
      const nm = prompt("Script name (letters/numbers/_):", $("pySaved")?.value || "my_strategy");
      if (!nm) return;
      const sr = await fetch("/api/pylab/save", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: nm, code: $("pyCode").value }),
      });
      const sd = await sr.json();
      if (!sd.ok) { $("pyStatus").textContent = `Save error: ${sd.error}`; return; }
      $("pyStatus").textContent = `Saved ${sd.name}.py`;
      const ir = await (await fetch("/api/pylab/init")).json();
      if (ir.ok) { refreshSaved(ir.scripts); $("pySaved").value = sd.name; }
    };

    if ($("pyDelBtn")) $("pyDelBtn").onclick = async () => {
      const nm = $("pySaved")?.value;
      if (!nm) return;
      await fetch("/api/pylab/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: nm }) });
      $("pyStatus").textContent = `Deleted ${nm}.py`;
      const ir = await (await fetch("/api/pylab/init")).json();
      if (ir.ok) refreshSaved(ir.scripts);
    };

    if ($("pyRunBtn")) $("pyRunBtn").onclick = runPyLab;
  } catch (e) {
    if ($("pyStatus")) $("pyStatus").textContent = `Py Lab init error: ${e.message}`;
  }
}

async function runPyLab() {
  $("pyStatus").textContent = "Running in isolated child-process sandbox...";
  $("pyResults").hidden = true;
  try {
    const r = await fetch("/api/pylab/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        symbol: $("pySymbol").value,
        tf: $("pyTf").value,
        start: $("pyStart").value,
        end: $("pyEnd").value,
        slippage_pct: Number($("pySlip").value || 0.02),
        include_costs: !!$("pyCosts")?.checked,
        code: $("pyCode").value,
      }),
    });
    const res = await r.json();
    if (!res.ok) {
      $("pyStatus").textContent = `Sandbox Error: ${res.error || "Execution failed"}`;
      return;
    }
    const m = res.metrics || {};
    $("pyStatus").textContent = `Sandbox completed in ${res.runtime_ms}ms · ${res.symbol} (${res.tf}) · ${m.trades || 0} trades`;

    const consoleOut = [
      ...(res.logs || []).map((x) => `[ctx.log] ${x}`),
      ...(res.stdout ? [res.stdout.trim()] : []),
    ].join("\n") || "(no console output)";

    const trRows = (res.trades || []).slice().reverse().map((tr) => `
      <article class="ledger-row bt-item">
        <div class="row-top">
          <span class="row-title"><span class="badge ${tr.direction==="BUY"?"buy":"sell"}">${esc(tr.direction)}</span><span class="mono">${tsFmt(tr.timestamp)}</span></span>
          <span class="pnl-prominent ${tr.pnl>=0?"pos":"neg"}">${inr(tr.pnl)}</span>
        </div>
        <div class="bt-inline-meta">
          <span>${tr.entry} → ${tr.exit} · Tax ${inr(tr.costs||0)}</span>
          <span>${esc(tr.reason || "")}</span>
        </div>
      </article>`).join("") || `<div class="empty-box">No trades triggered by script</div>`;

    $("pyResults").innerHTML = `
      <div class="kpi-bar six inline" style="margin:8px 0">
        <div class="kpi-item"><small>NET P&amp;L</small><strong class="${m.net_pnl_inr>=0?"pos":"neg"}">${inr(m.net_pnl_inr||0)}</strong></div>
        <div class="kpi-item"><small>RETURN</small><strong class="${m.return_pct>=0?"pos":"neg"}">${Number(m.return_pct||0).toFixed(2)}%</strong></div>
        <div class="kpi-item"><small>WIN RATE</small><strong>${Number(m.win_rate_pct||0).toFixed(1)}%</strong></div>
        <div class="kpi-item"><small>PROFIT FACTOR</small><strong>${Number(m.profit_factor||0).toFixed(2)}</strong></div>
        <div class="kpi-item"><small>MAX DD</small><strong class="neg">${Number(m.max_dd_pct||0).toFixed(2)}%</strong></div>
        <div class="kpi-item"><small>NSE COSTS</small><strong>${inr(m.total_costs_inr||0)}</strong></div>
      </div>
      <div class="pane-section boxed" style="margin-bottom:12px">
        <div class="sec-head" style="flex-wrap:wrap;gap:8px">
          <div><b>Chart, Indicators &amp; Sandbox Trades</b> <small id="pyTvMeta" style="margin-left:6px"></small></div>
          <div id="pyTvTools" style="display:flex;flex-wrap:wrap;align-items:center;gap:6px"></div>
        </div>
        <div id="pyTvWrap" style="width:100%;height:400px;margin-top:8px;background:#131722;border-radius:6px"></div>
        <div id="pyTradeWhy" class="muted-note" style="margin-top:8px;font-size:12px">Hover chart to inspect bars &amp; trade reasons.</div>
      </div>
      <div class="bt-split">
        <div class="bt-box"><div class="sec-head"><b>Sandbox Console (stdout / ctx.log)</b><small>${res.runtime_ms}ms</small></div><pre style="padding:10px;margin:0;font:500 11.5px/1.4 var(--mono);max-height:320px;overflow:auto;white-space:pre-wrap">${esc(consoleOut)}</pre></div>
        <div class="bt-box"><div class="sec-head"><b>Executed Trades</b><small>${(res.trades||[]).length} shown</small></div><div class="bt-scroll">${trRows}</div></div>
      </div>`;
    $("pyResults").hidden = false;

    if ((res.candles || []).length) {
      renderTvProChart({
        wrapId: "pyTvWrap", metaId: "pyTvMeta", toolsId: "pyTvTools", whyId: "pyTradeWhy",
        rawCandles: res.candles, trades: res.trades || [],
        titleMeta: `${res.symbol} · ${res.tf}`,
      });
    }
  } catch (e) {
    $("pyStatus").textContent = `Error: ${e.message}`;
  }
}


function initOpenAlgoTab() {
  state.oaInit = true;
  const base = "https://openalgo.multibotgo.duckdns.org";
  const frame = $("oaFrame");
  const ext = $("oaExtLink");
  const tabs = $("oaTabs");
  if (tabs && frame) {
    tabs.querySelectorAll("[data-oa]").forEach((btn) => {
      btn.onclick = () => {
        const path = btn.dataset.oa;
        const url = base + path;
        frame.src = url;
        if (ext) ext.href = url;
        tabs.querySelectorAll("[data-oa]").forEach((b) => b.classList.toggle("active", b === btn));
      };
    });
  }
  if ($("oaReloadBtn") && frame) {
    $("oaReloadBtn").onclick = () => { frame.src = frame.src; };
  }
}
