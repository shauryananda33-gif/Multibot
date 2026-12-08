/* MULTIBOT2 NSE Chart Workstation (lightweight-charts v4.2.0 single engine)
 * Supports: Spot & Option Contracts, 09:15 IST session alignment,
 * before_ts cursor pagination (5000+ bars) with visible range preservation,
 * Bar Replay, localStorage H-Line drawings, EMA/SMA/BB, and Trade Markers.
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
    } = opts;
    const wrap = document.getElementById(wrapId);
    const tools = document.getElementById(toolsId);
    const meta = document.getElementById(metaId);
    const why = document.getElementById(whyId);
    if (!wrap || !window.LightweightCharts) return;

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
    };
    state.symbol = symbol;
    wrap._nseState = state;

    let bars = Array.isArray(initialCandles) && initialCandles.length ? initialCandles.slice() : [];
    let nextCursor = bars.length ? bars[0].time : null;
    let hasMore = true;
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
    if (tools) {
      tools.innerHTML = `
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
        <button class="chip${state.ema20 ? " active" : ""}" data-ind="ema20" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">EMA20</button>
        <button class="chip${state.sma50 ? " active" : ""}" data-ind="sma50" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">SMA50</button>
        <button class="chip${state.bb ? " active" : ""}" data-ind="bb" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">BB</button>
        <button class="chip${state.drawMode ? " active" : ""}" id="${wrapId}_hlineBtn" type="button" style="min-height:24px;padding:2px 7px;font-size:11px" title="Click chart to add horizontal line">H-Line</button>
        <button class="chip" id="${wrapId}_clrDraw" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">Clear</button>
        <button class="chip" id="${wrapId}_repPlay" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">Replay</button>
        <button class="chip" id="${wrapId}_repStep" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">Step</button>
        <button class="chip" id="${wrapId}_fitBtn" type="button" style="min-height:24px;padding:2px 7px;font-size:11px">Fit</button>
      `;
    }

    const chartH = window.innerWidth <= 760 ? 300 : 420;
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
        meta.textContent = `${lbl} · ${state.tf} · ${sliceBars.length} bars · IST 09:15 · CC-BY-NC-4.0`;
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

    async function fetchCandles(beforeTs = null) {
      const qs = new URLSearchParams({
        symbol: state.symbol,
        instrument_type: state.instrumentType,
        tf: state.tf,
        limit: "500",
      });
      if (beforeTs !== null) qs.set("before_ts", String(beforeTs));
      if (state.instrumentType === "option") {
        qs.set("expiry", state.expiry);
        qs.set("strike", String(state.strike));
        qs.set("option_type", state.optionType);
      }
      const r = await fetch(`/api/chart/candles?${qs.toString()}`, { headers: await authHeaders() });
      const d = await r.json();
      if (!d.ok) throw new Error(d.error || "Chart load failed");
      return d;
    }

    async function loadInitial(preserveAnchorTs = null) {
      try {
        const d = await fetchCandles(null);
        bars = d.candles || [];
        hasMore = !!d.has_more;
        nextCursor = d.next_cursor;
        renderBuffer(bars, false);
        if (preserveAnchorTs && bars.length) {
          const idx = bars.findIndex((b) => b.time >= preserveAnchorTs);
          if (idx >= 0) {
            chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, idx - 60), to: Math.min(bars.length + 4, idx + 80) });
          }
        }
      } catch (e) {
        if (why) why.textContent = `Chart notice: ${e.message}`;
      }
    }

    async function loadOlder() {
      if (loadingMore || !hasMore || !nextCursor) return;
      loadingMore = true;
      const lrBefore = chart.timeScale().getVisibleLogicalRange();
      try {
        const d = await fetchCandles(nextCursor);
        const older = d.candles || [];
        if (older.length) {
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
        } else {
          hasMore = false;
        }
      } catch {
        hasMore = false;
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
          if (why) {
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
      } catch {}
    }

    if (tools) {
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
          loadInitial(anchorTs);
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
          populateExpiries().then(() => loadInitial(null));
        } else {
          loadInitial(null);
        }
      });

      document.getElementById(`${wrapId}_loadOpt`)?.addEventListener("click", () => {
        state.expiry = document.getElementById(`${wrapId}_exp`)?.value || state.expiry;
        state.strike = Number(document.getElementById(`${wrapId}_stk`)?.value || state.strike);
        state.optionType = document.getElementById(`${wrapId}_cp`)?.value || state.optionType;
        loadInitial(null);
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

      document.getElementById(`${wrapId}_repPlay`)?.addEventListener("click", (ev) => {
        if (!bars.length) return;
        if (!state.replayActive) {
          state.replayActive = true;
          state.replayIdx = Math.max(20, Math.floor(bars.length * 0.5));
        }
        state.replayPlaying = !state.replayPlaying;
        ev.currentTarget.textContent = state.replayPlaying ? "Pause" : "Replay";
        if (wrap._replayTimer) clearInterval(wrap._replayTimer);
        if (state.replayPlaying) {
          wrap._replayTimer = setInterval(() => {
            if (state.replayIdx >= bars.length) {
              clearInterval(wrap._replayTimer);
              state.replayPlaying = false;
              state.replayActive = false;
              ev.target.textContent = "Replay";
              return;
            }
            state.replayIdx += 1;
            renderBuffer(bars.slice(0, state.replayIdx), true);
          }, state.replaySpeed);
        }
      });

      document.getElementById(`${wrapId}_repStep`)?.addEventListener("click", () => {
        if (!bars.length) return;
        if (!state.replayActive) {
          state.replayActive = true;
          state.replayIdx = Math.max(20, Math.floor(bars.length * 0.5));
        }
        state.replayPlaying = false;
        if (wrap._replayTimer) clearInterval(wrap._replayTimer);
        if (state.replayIdx < bars.length) {
          state.replayIdx += 1;
          renderBuffer(bars.slice(0, state.replayIdx), true);
        }
      });
    }

    if (bars.length) {
      renderBuffer(bars, false);
    } else {
      loadInitial(null);
    }
  };
})();
