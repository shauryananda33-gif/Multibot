/* MULTIBOT2 NSE Chart Workstation (lightweight-charts v4.2.0 single engine)
 * Supports: Spot & Option Contracts, 09:15 IST session alignment,
 * before_ts cursor pagination (5000+ bars) with visible range preservation,
 * Bar Replay, localStorage H-Line drawings, EMA/SMA/BB, and Trade Markers.
 * Data source: stored Parquet only -- no broker or market-data API is called.
 */
(function () {
  "use strict";

  const IST_OFFSET_MS = 19800 * 1000;
  function fmtIst(sec, includeDate = true) {
    const d = new Date(sec * 1000 + IST_OFFSET_MS);
    const yyyy = d.getUTCFullYear();
    const mm = String(d.getUTCMonth() + 1).padStart(2, "0");
    const dd = String(d.getUTCDate()).padStart(2, "0");
    const hh = String(d.getUTCHours()).padStart(2, "0");
    const mi = String(d.getUTCMinutes()).padStart(2, "0");
    return includeDate ? `${yyyy}-${mm}-${dd} ${hh}:${mi}` : `${hh}:${mi}`;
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

  window.renderNseChartTerminal = function renderNseChartTerminal(opts) {
    const {
      wrapId, metaId, toolsId, whyId,
      symbol = "NIFTY",
      trades = [],
      initialCandles = null,
      height = null,
      showSymbol = false,
    } = opts;
    const wrap = document.getElementById(wrapId);
    const tools = document.getElementById(toolsId);
    const meta = document.getElementById(metaId);
    const why = document.getElementById(whyId);
    if (!wrap) return;
    if (!window.LightweightCharts) {
      wrap.innerHTML = '<div style="padding:16px;color:#ef5350;font:13px system-ui">'
        + 'Chart engine did not load (lightweight-charts.js). Reload the page; '
        + 'if it persists the asset is missing from the server.</div>';
      return;
    }

    if (wrap._nseChart) {
      try { wrap._nseChart.remove(); } catch {}
      wrap._nseChart = null;
    }
    if (wrap._replayTimer) {
      clearInterval(wrap._replayTimer);
      wrap._replayTimer = null;
    }

    const state = wrap._nseState || {
      symbol,
      instrumentType: "spot",
      expiry: "",
      strike: symbol === "NIFTY" ? 24000 : symbol === "BANKNIFTY" ? 52000 : 80000,
      optionType: "CE",
      tf: "5m",
      ema20: true,
      sma50: false,
      bb: false,
      drawMode: false,
      replayActive: false,
      replayPlaying: false,
      replayIdx: 0,
      replaySpeed: 250,
      date: "",
    };
    state.symbol = symbol;
    wrap._nseState = state;

    let bars = Array.isArray(initialCandles) && initialCandles.length ? initialCandles.slice() : [];
    let nextCursor = bars.length ? bars[0].time : null;
    let hasMore = true;
    let hasMoreAfter = false;
    let nextCursorAfter = bars.length ? bars[bars.length - 1].time : null;
    let loadingMore = false;
    let lastHoverPrice = null;
    let priceLines = [];

    function drawKey() {
      return state.instrumentType === "option"
        ? `nse_draw:${state.symbol}:${state.expiry}:${state.strike}:${state.optionType}`
        : `nse_draw:${state.symbol}:SPOT`;
    }
    function loadDrawings() {
      try { return JSON.parse(localStorage.getItem(drawKey()) || "[]"); } catch { return []; }
    }
    function saveDrawings(arr) {
      try { localStorage.setItem(drawKey(), JSON.stringify(arr.slice(-30))); } catch {}
    }

    const tfs = ["1m", "3m", "5m", "15m", "30m", "1h", "1d", "1w"];
    const SYMBOLS = ["NIFTY", "BANKNIFTY", "SENSEX"];
    const STRIKE_STEP_BY_SYMBOL = { NIFTY: 50, BANKNIFTY: 100, SENSEX: 100 };
    const DEFAULT_STRIKE = { NIFTY: 24000, BANKNIFTY: 52000, SENSEX: 80000 };
    const symbolSelect = showSymbol
      ? `<span class="sel-wrap" style="min-width:104px"><select id="${wrapId}_sym" aria-label="Chart Symbol">`
        + SYMBOLS.map((s) => `<option value="${s}"${state.symbol === s ? " selected" : ""}>${s}</option>`).join("")
        + `</select></span>`
      : "";
    if (tools) {
      tools.innerHTML = `
        ${symbolSelect}
        <span class="sel-wrap" style="min-width:86px"><select id="${wrapId}_itype" aria-label="Chart Instrument">
          <option value="spot"${state.instrumentType === "spot" ? " selected" : ""}>Spot</option>
          <option value="option"${state.instrumentType === "option" ? " selected" : ""}>Option</option>
        </select></span>
        <span id="${wrapId}_optCtrls" style="display:${state.instrumentType === "option" ? "inline-flex" : "none"};gap:4px;align-items:center;flex-wrap:wrap">
          <span class="sel-wrap"><select id="${wrapId}_exp" aria-label="Option Expiry"></select></span>
          <input id="${wrapId}_stk" class="date-input" type="number" step="50" value="${state.strike}" style="width:82px;min-height:26px;height:26px;padding:2px 6px" aria-label="Strike">
          <span class="sel-wrap"><select id="${wrapId}_cp" aria-label="Option Type">
            <option value="CE"${state.optionType === "CE" ? " selected" : ""}>CE</option>
            <option value="PE"${state.optionType === "PE" ? " selected" : ""}>PE</option>
          </select></span>
          <button id="${wrapId}_loadOpt" class="chip" type="button" style="min-height:24px;padding:2px 8px;font-size:11px">Load</button>
        </span>
        ${tfs.map((t) => `<button class="chip${state.tf === t ? " active" : ""}" data-tf="${t}" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">${t}</button>`).join("")}
        <input id="${wrapId}_date" class="date-input" type="date" aria-label="Jump to date" style="width:138px;min-height:24px;height:24px;padding:1px 4px;font-size:11px">
        <button class="chip" id="${wrapId}_go" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">Go</button>
        <button class="chip${state.ema20 ? " active" : ""}" data-ind="ema20" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">EMA20</button>
        <button class="chip${state.sma50 ? " active" : ""}" data-ind="sma50" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">SMA50</button>
        <button class="chip${state.bb ? " active" : ""}" data-ind="bb" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">BB</button>
        <button class="chip${state.drawMode ? " active" : ""}" id="${wrapId}_hlineBtn" type="button" style="min-height:24px;padding:2px 7px;font-size:11px" title="Click chart to add horizontal line">H-Line</button>
        <button class="chip" id="${wrapId}_clrDraw" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">Clear</button>
        <button class="chip" id="${wrapId}_repPlay" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">Replay</button>
        <button class="chip" id="${wrapId}_repStep" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">Step</button>
        <span class="sel-wrap"><select id="${wrapId}_repSpeed" aria-label="Replay speed" style="min-height:24px;height:24px;padding:1px 4px;font-size:11px">
          <option value="100">0.1s</option><option value="250" selected>0.25s</option>
          <option value="500">0.5s</option><option value="1000">1s</option>
        </select></span>
        <button class="chip" id="${wrapId}_repReset" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">Reset</button>
        <button class="chip" id="${wrapId}_fitBtn" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">Fit</button>
      `;
    }

    const chartH = height ? Math.max(240, Number(height) || 420) : (window.innerWidth <= 760 ? 300 : 420);
    wrap.style.height = `${chartH}px`;
    wrap.innerHTML = "";
    const chart = LightweightCharts.createChart(wrap, {
      autoSize: true,
      height: chartH,
      layout: { background: { type: "solid", color: "#131722" }, textColor: "#d1d4dc" },
      grid: { vertLines: { color: "rgba(42,46,57,0.45)" }, horzLines: { color: "rgba(42,46,57,0.45)" } },
      crosshair: { mode: LightweightCharts.CrosshairMode ? LightweightCharts.CrosshairMode.Normal : 0 },
      localization: { timeFormatter: (t) => fmtIst(Number(t), true) },
      timeScale: {
        borderColor: "#2b2b43",
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: (t) => fmtIst(Number(t), state.tf === "1d" || state.tf === "1w"),
      },
      rightPriceScale: { borderColor: "#2b2b43" },
    });
    wrap._nseChart = chart;

    const candleSeries = chart.addCandlestickSeries({
      upColor: "#26a69a", downColor: "#ef5350",
      borderUpColor: "#26a69a", borderDownColor: "#ef5350",
      wickUpColor: "#26a69a", wickDownColor: "#ef5350",
    });
    const emaSeries = chart.addLineSeries({ color: "#38bdf8", lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false });
    const smaSeries = chart.addLineSeries({ color: "#f59e0b", lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false });
    const bbUpSeries = chart.addLineSeries({ color: "#a78bfa", lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false });
    const bbLoSeries = chart.addLineSeries({ color: "#a78bfa", lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false });

    function redrawDrawings() {
      priceLines.forEach((pl) => { try { candleSeries.removePriceLine(pl); } catch {} });
      priceLines = [];
      for (const lvl of loadDrawings()) {
        priceLines.push(candleSeries.createPriceLine({
          price: Number(lvl), color: "#facc15", lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: "H",
        }));
      }
    }

    function applyMarkers(activeBars) {
      if (state.instrumentType !== "spot" || !trades.length || !activeBars.length) {
        candleSeries.setMarkers([]);
        return;
      }
      const firstT = activeBars[0].time;
      const lastT = activeBars[activeBars.length - 1].time;
      const markers = [];
      for (const tr of trades) {
        const dt = new Date(`${tr.date}T${tr.entry_time}:00+05:30`).getTime() / 1000;
        if (dt >= firstT && dt <= lastT) {
          markers.push({
            time: Math.floor(dt),
            position: tr.side === "BUY" ? "belowBar" : "aboveBar",
            color: tr.side === "BUY" ? "#26a69a" : "#ef5350",
            shape: tr.side === "BUY" ? "arrowUp" : "arrowDown",
            text: `${tr.side} ${tr.leg}`,
          });
        }
      }
      markers.sort((a, b) => a.time - b.time);
      candleSeries.setMarkers(markers.slice(0, 120));
    }

    function renderBuffer(sliceBars, preserveRange = false) {
      let prevAnchorTime = null;
      let prevBarsFromRight = 0;
      if (preserveRange && bars.length) {
        const lr = chart.timeScale().getVisibleLogicalRange();
        if (lr) prevBarsFromRight = bars.length - lr.to;
      }
      candleSeries.setData(sliceBars);
      emaSeries.setData(state.ema20 && sliceBars.length >= 2 ? calcEMA(sliceBars, 20) : []);
      smaSeries.setData(state.sma50 && sliceBars.length >= 50 ? calcSMA(sliceBars, 50) : []);
      if (state.bb && sliceBars.length >= 20) {
        const bb = calcBB(sliceBars, 20, 2);
        bbUpSeries.setData(bb.up);
        bbLoSeries.setData(bb.lo);
      } else {
        bbUpSeries.setData([]);
        bbLoSeries.setData([]);
      }
      applyMarkers(sliceBars);
      redrawDrawings();

      if (meta) {
        const lbl = state.instrumentType === "option"
          ? `${state.symbol} ${state.expiry} ${state.strike}${state.optionType}`
          : `${state.symbol} Spot`;
        const replayTag = state.replayActive ? ` · replay ${state.replayIdx}/${bars.length}` : "";
        meta.textContent = `${lbl} · ${state.tf} · ${sliceBars.length} bars${replayTag} · IST 09:15 · CC-BY-NC-4.0`;
      }
      if (!preserveRange) {
        if (sliceBars.length > 180) {
          chart.timeScale().setVisibleLogicalRange({ from: sliceBars.length - 140, to: sliceBars.length + 5 });
        } else {
          chart.timeScale().fitContent();
        }
      }
      void prevAnchorTime;
      void prevBarsFromRight;
    }

    async function authHeaders() {
      let tok = "";
      try { tok = sessionStorage.getItem("multibot_api_token") || ""; } catch {}
      return tok ? { Authorization: `Bearer ${tok}` } : {};
    }

    // --- notices and error translation --------------------------------
    function setNotice(msg, kind) {
      if (!why) return;
      why.textContent = msg || "";
      if (kind) why.dataset.kind = kind; else delete why.dataset.kind;
    }
    function contractLabel() {
      return state.instrumentType === "option"
        ? `${state.symbol} ${state.expiry || "(pick expiry)"} ${state.strike}${state.optionType}`
        : `${state.symbol} spot`;
    }
    function explainError(status, payload, raw) {
      const code = (payload && payload.code) || "";
      if (status === 401) return { kind: "auth", msg: "Session expired — sign in again, then reload the chart." };
      if (status === 403) return { kind: "auth", msg: (payload && payload.error) || "This browser may not read chart data." };
      if (status === 422) {
        const hint = payload && payload.remediation_hint ? ` — ${payload.remediation_hint}` : "";
        return { kind: "data", msg: `${(payload && payload.error) || `Rejected (${code || "unprocessable"})`}${hint}` };
      }
      if (status === 404) return { kind: "nodata", msg: (payload && payload.error) || "No stored file for this symbol or contract." };
      if (status === 502 || status === 503 || status === 504) {
        return { kind: "offline", msg: (payload && payload.error) || "Data service unavailable — retry in a moment." };
      }
      if (payload && payload.error) return { kind: "data", msg: payload.error };
      const snippet = String(raw || "").replace(/\s+/g, " ").slice(0, 120);
      return { kind: "data", msg: `Chart request failed (HTTP ${status})${snippet ? ": " + snippet : ""}` };
    }

    async function fetchCandles(opts2) {
      const o = opts2 || {};
      const qs = new URLSearchParams({
        symbol: state.symbol,
        instrument_type: state.instrumentType,
        tf: state.tf,
        limit: "500",
      });
      if (o.beforeTs !== undefined && o.beforeTs !== null) qs.set("before_ts", String(o.beforeTs));
      if (o.afterTs !== undefined && o.afterTs !== null) qs.set("after_ts", String(o.afterTs));
      if (o.date) qs.set("date", o.date);
      if (state.instrumentType === "option") {
        if (!state.expiry) throw Object.assign(new Error("Pick an expiry before loading an option chart."), { kind: "input" });
        if (!(Number(state.strike) > 0)) throw Object.assign(new Error("Strike must be a positive number."), { kind: "input" });
        qs.set("expiry", state.expiry);
        qs.set("strike", String(state.strike));
        qs.set("option_type", state.optionType);
      }
      let res;
      try {
        res = await fetch(`/api/chart/candles?${qs.toString()}`, { headers: await authHeaders() });
      } catch {
        throw Object.assign(new Error("Cannot reach the server — check the connection and retry."), { kind: "offline" });
      }
      const raw = await res.text();
      let payload = null;
      try { payload = raw ? JSON.parse(raw) : null; } catch { payload = null; }
      if (!res.ok) {
        const info = explainError(res.status, payload, raw);
        throw Object.assign(new Error(info.msg), { kind: info.kind, status: res.status });
      }
      if (!payload || payload.ok !== true) {
        throw Object.assign(new Error((payload && payload.error) || "Chart response was not valid JSON."), { kind: "data" });
      }
      return payload;
    }

    function emptyMessage(date) {
      const when = date ? ` up to ${date}` : "";
      return state.instrumentType === "option"
        ? `No ${state.tf} bars for ${contractLabel()}${when}. That strike or expiry may not exist in the stored dataset — try another expiry or strike.`
        : `No ${state.tf} bars for ${state.symbol}${when}. Stored spot covers 2021-05-24 to 2026-07-02.`;
    }

    function stopReplayTimer() {
      if (wrap._replayTimer) { clearInterval(wrap._replayTimer); wrap._replayTimer = null; }
    }
    function resetReplay() {
      state.replayActive = false;
      state.replayPlaying = false;
      state.replayIdx = 0;
      stopReplayTimer();
      const btn = document.getElementById(`${wrapId}_repPlay`);
      if (btn) btn.textContent = "Replay";
    }

    async function loadInitial(preserveAnchorTs = null, date = null) {
      try {
        resetReplay();
        setNotice("", null);
        const d = await fetchCandles({ date });
        bars = d.candles || [];
        hasMore = !!d.has_more;
        nextCursor = d.next_cursor;
        hasMoreAfter = d.has_more_after !== undefined ? !!d.has_more_after : false;
        nextCursorAfter = d.next_cursor_after !== undefined
          ? d.next_cursor_after
          : (bars.length ? bars[bars.length - 1].time : null);
        if (!bars.length) {
          renderBuffer([], false);
          setNotice(emptyMessage(date), "nodata");
          return;
        }
        renderBuffer(bars, false);
        if (d.dedup_audit && d.dedup_audit.duplicate_rows_removed) {
          setNotice(`Loaded ${bars.length} bars · ${d.dedup_audit.duplicate_rows_removed} duplicate 1m rows removed`, null);
        }
        if (preserveAnchorTs) {
          const idx = bars.findIndex((b) => b.time >= preserveAnchorTs);
          if (idx >= 0) {
            chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, idx - 60), to: Math.min(bars.length + 4, idx + 80) });
          }
        }
      } catch (e) {
        bars = [];
        hasMore = false;
        hasMoreAfter = false;
        renderBuffer([], false);
        setNotice(e.message, e.kind || "data");
      }
    }

    async function loadOlder() {
      if (loadingMore || !hasMore || !nextCursor || state.replayActive) return;
      loadingMore = true;
      const lrBefore = chart.timeScale().getVisibleLogicalRange();
      try {
        const d = await fetchCandles({ beforeTs: nextCursor });
        const older = d.candles || [];
        const existingFirst = bars.length ? bars[0].time : Infinity;
        const uniqueOlder = older.filter((b) => b.time < existingFirst);
        if (uniqueOlder.length) {
          bars = uniqueOlder.concat(bars);
          hasMore = !!d.has_more;
          nextCursor = d.next_cursor;
          renderBuffer(bars, true);
          if (lrBefore) {
            chart.timeScale().setVisibleLogicalRange({
              from: lrBefore.from + uniqueOlder.length,
              to: lrBefore.to + uniqueOlder.length,
            });
          }
        } else {
          hasMore = false;
        }
      } catch (e) {
        hasMore = false;
        setNotice(`Older bars unavailable: ${e.message}`, e.kind || "data");
      } finally {
        loadingMore = false;
      }
    }

    async function loadForward() {
      if (loadingMore || !hasMoreAfter || nextCursorAfter === null) return false;
      loadingMore = true;
      try {
        const d = await fetchCandles({ afterTs: nextCursorAfter });
        const newest = bars.length ? bars[bars.length - 1].time : -Infinity;
        const newer = (d.candles || []).filter((b) => b.time > newest);
        hasMoreAfter = !!d.has_more;
        if (!newer.length) {
          hasMoreAfter = false;
          return false;
        }
        bars = bars.concat(newer);
        nextCursorAfter = newer[newer.length - 1].time;
        return true;
      } catch (e) {
        hasMoreAfter = false;
        setNotice(`Forward bars unavailable: ${e.message}`, e.kind || "data");
        return false;
      } finally {
        loadingMore = false;
      }
    }

    chart.timeScale().subscribeVisibleLogicalRangeChange((lr) => {
      if (lr && lr.from < 20 && hasMore && !loadingMore && !state.replayActive) {
        loadOlder();
      }
    });

    chart.subscribeCrosshairMove((param) => {
      if (param && param.seriesData) {
        const pt = param.seriesData.get(candleSeries);
        if (pt && typeof pt.close === "number") {
          lastHoverPrice = pt.close;
          if (why && !why.dataset.kind) {
            why.textContent = `${fmtIst(Number(pt.time))} IST · O ${pt.open} · H ${pt.high} · L ${pt.low} · C ${pt.close}`;
          }
        }
      }
    });

    chart.subscribeClick(() => {
      if (state.drawMode && lastHoverPrice !== null) {
        const arr = loadDrawings();
        arr.push(Number(lastHoverPrice.toFixed(2)));
        saveDrawings(arr);
        redrawDrawings();
      }
    });

    async function populateExpiries() {
      const expSel = document.getElementById(`${wrapId}_exp`);
      if (!expSel) return;
      try {
        const r = await fetch(`/api/fno/contracts?symbol=${encodeURIComponent(state.symbol)}`, { headers: await authHeaders() });
        const d = await r.json();
        const exps = (d.expiries || []).slice(0, 60);
        expSel.innerHTML = exps.map((e) => `<option value="${e.expiry}">${e.expiry}</option>`).join("");
        if (!state.expiry && exps.length) state.expiry = exps[0].expiry;
        expSel.value = state.expiry;
      } catch (e) {
        setNotice(`Could not list expiries: ${e.message}`, "data");
      }
    }

    if (tools) {
      document.getElementById(`${wrapId}_sym`)?.addEventListener("change", (ev) => {
        state.symbol = ev.target.value;
        state.expiry = "";
        state.strike = DEFAULT_STRIKE[state.symbol] || state.strike;
        const stk = document.getElementById(`${wrapId}_stk`);
        if (stk) {
          stk.value = String(state.strike);
          stk.step = String(STRIKE_STEP_BY_SYMBOL[state.symbol] || 50);
        }
        if (state.instrumentType === "option") populateExpiries().then(() => loadInitial(null, state.date || null));
        else loadInitial(null, state.date || null);
      });

      document.getElementById(`${wrapId}_go`)?.addEventListener("click", () => {
        const raw = (document.getElementById(`${wrapId}_date`)?.value || "").trim();
        if (raw && !/^\d{4}-\d{2}-\d{2}$/.test(raw)) {
          setNotice("Jump date must be YYYY-MM-DD.", "input");
          return;
        }
        state.date = raw;
        loadInitial(null, raw || null);
      });

      tools.querySelectorAll("[data-tf]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const lr = chart.timeScale().getVisibleLogicalRange();
          let anchorTs = null;
          if (lr && bars.length) {
            const mid = Math.max(0, Math.min(bars.length - 1, Math.floor((lr.from + lr.to) / 2)));
            anchorTs = bars[mid].time;
          }
          state.tf = btn.dataset.tf;
          tools.querySelectorAll("[data-tf]").forEach((b) => b.classList.toggle("active", b.dataset.tf === state.tf));
          loadInitial(anchorTs, state.date || null);
        });
      });

      tools.querySelectorAll("[data-ind]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const k = btn.dataset.ind;
          state[k] = !state[k];
          btn.classList.toggle("active", state[k]);
          renderBuffer(state.replayActive ? bars.slice(0, state.replayIdx) : bars, true);
        });
      });

      document.getElementById(`${wrapId}_itype`)?.addEventListener("change", (ev) => {
        state.instrumentType = ev.target.value;
        const box = document.getElementById(`${wrapId}_optCtrls`);
        if (box) box.style.display = state.instrumentType === "option" ? "inline-flex" : "none";
        if (state.instrumentType === "option") {
          populateExpiries().then(() => loadInitial(null, state.date || null));
        } else {
          loadInitial(null, state.date || null);
        }
      });

      document.getElementById(`${wrapId}_loadOpt`)?.addEventListener("click", () => {
        state.expiry = document.getElementById(`${wrapId}_exp`)?.value || state.expiry;
        state.strike = Number(document.getElementById(`${wrapId}_stk`)?.value || state.strike);
        state.optionType = document.getElementById(`${wrapId}_cp`)?.value || state.optionType;
        loadInitial(null, state.date || null);
      });

      document.getElementById(`${wrapId}_hlineBtn`)?.addEventListener("click", (ev) => {
        state.drawMode = !state.drawMode;
        ev.currentTarget.classList.toggle("active", state.drawMode);
      });

      document.getElementById(`${wrapId}_clrDraw`)?.addEventListener("click", () => {
        saveDrawings([]);
        redrawDrawings();
      });

      document.getElementById(`${wrapId}_fitBtn`)?.addEventListener("click", () => chart.timeScale().fitContent());

      const repPlayBtn = document.getElementById(`${wrapId}_repPlay`);
      const repStepBtn = document.getElementById(`${wrapId}_repStep`);
      const repResetBtn = document.getElementById(`${wrapId}_repReset`);
      const repSpeedSel = document.getElementById(`${wrapId}_repSpeed`);

      function paintReplay() {
        state.replayIdx = Math.max(1, Math.min(state.replayIdx, bars.length));
        renderBuffer(bars.slice(0, state.replayIdx), true);
        chart.timeScale().setVisibleLogicalRange({
          from: Math.max(0, state.replayIdx - 90),
          to: state.replayIdx + 4,
        });
      }
      function beginReplay() {
        state.replayActive = true;
        if (!state.replayIdx) state.replayIdx = Math.max(20, Math.floor(bars.length * 0.5));
      }
      async function advanceOne() {
        if (!bars.length) return false;
        beginReplay();
        if (state.replayIdx >= bars.length) {
          const grew = await loadForward();
          if (!grew) {
            state.replayPlaying = false;
            stopReplayTimer();
            if (repPlayBtn) repPlayBtn.textContent = "Replay";
            setNotice(`Replay reached the end of the stored data (${bars.length} bars).`, "nodata");
            return false;
          }
        }
        state.replayIdx += 1;
        paintReplay();
        return true;
      }

      if (repSpeedSel) {
        state.replaySpeed = Number(repSpeedSel.value) || state.replaySpeed;
        repSpeedSel.addEventListener("change", () => {
          state.replaySpeed = Number(repSpeedSel.value) || 250;
          if (state.replayPlaying) {
            stopReplayTimer();
            wrap._replayTimer = setInterval(() => { void advanceOne(); }, state.replaySpeed);
          }
        });
      }

      repPlayBtn?.addEventListener("click", () => {
        if (!bars.length) {
          setNotice("Load bars before starting replay.", "input");
          return;
        }
        beginReplay();
        state.replayPlaying = !state.replayPlaying;
        repPlayBtn.textContent = state.replayPlaying ? "Pause" : "Replay";
        stopReplayTimer();
        if (state.replayPlaying) {
          paintReplay();
          wrap._replayTimer = setInterval(() => { void advanceOne(); }, state.replaySpeed);
        }
      });

      repStepBtn?.addEventListener("click", () => {
        if (!bars.length) {
          setNotice("Load bars before stepping replay.", "input");
          return;
        }
        state.replayPlaying = false;
        stopReplayTimer();
        if (repPlayBtn) repPlayBtn.textContent = "Replay";
        void advanceOne();
      });

      repResetBtn?.addEventListener("click", () => {
        resetReplay();
        renderBuffer(bars, false);
        setNotice("", null);
      });
    }

    if (bars.length) {
      renderBuffer(bars, false);
    } else {
      loadInitial(null);
    }
  };
})();
