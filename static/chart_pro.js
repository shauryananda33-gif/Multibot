/* MULTIBOT2 Chart Terminal — full OpenAlgo chart engine on the stored dataset.
 *
 * The engine (openalgo-charts 2.7.5, Apache-2.0) is the same one OpenAlgo's own
 * terminal runs: chart types, 113 built-in indicators, 90 drawing tools, panes,
 * settings, layouts, symbol search, alerts, export — all vendored under
 * static/vendor/openalgo-charts/.
 *
 * Everything it draws comes from our own files. There is no broker, exchange or
 * market-data API in this file:
 *   data/fno/index/<SYMBOL>.parquet
 *   data/fno/options/<SYMBOL>/<expiry>.parquet
 *   data/candles/<SYMBOL>__<tf>.csv
 */
(function () {
  "use strict";

  var E = window.OpenAlgoCharts;
  var IST = 19800;

  var URLS = {
    assets: "/api/chart/assets",
    bars: "/api/chart/bars",
    search: "/api/chart/search",
    strikes: "/api/chart/strikes",
    pylabInit: "/api/pylab/init",
    pylabRun: "/api/pylab/run",
  };

  var state = {
    assets: [],
    options: {},
    feed: null,
    widget: null,
    replay: null,
    replaySpeed: 1,
    markers: [],
    init: { symbols: [], scripts: [], templates: [] },
    ready: false,
  };

  function el(id) { return document.getElementById(id); }

  function setNotice(message, kind) {
    var box = el("chartWhy");
    if (!box) return;
    box.textContent = message || "";
    box.dataset.kind = kind || "";
    box.style.color = kind === "error" ? "var(--neg)" : "";
  }

  function explainError(status, payload, raw) {
    var code = (payload && payload.code) || "";
    var detail = (payload && (payload.error || payload.message)) || "";
    if (status === 401) return "Session expired or not signed in. Sign in again, then reload the chart.";
    if (status === 403 && code === "SANDBOX_DISABLED") return "Python sandbox is off on this server (ENABLE_PY_SANDBOX=false). The chart works; strategy runs do not.";
    if (status === 403) return "This account is not allowed to do that.";
    if (status === 404 && code === "CHART_ASSET_NOT_FOUND") return detail || "That instrument is not in the stored dataset.";
    if (status === 400) return detail || "The request was rejected. Check the symbol and interval.";
    if (status >= 500) return (detail || "The stored dataset could not be read.") + " (server error)";
    if (raw && /<html/i.test(raw)) return "The server returned an HTML page instead of data (HTTP " + status + ").";
    return detail || raw || ("Request failed (HTTP " + status + ")");
  }

  function fetchJson(url, options) {
    var opts = options || {};
    opts.credentials = "same-origin";
    opts.headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    return fetch(url, opts).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        try { data = text ? JSON.parse(text) : null; } catch (_) { data = null; }
        if (!res.ok || !data || data.ok === false) {
          var err = new Error(explainError(res.status, data, text));
          err.status = res.status;
          err.code = (data && data.code) || "";
          throw err;
        }
        return data;
      });
    }, function () {
      throw new Error("Cannot reach the server. Check the connection and try again.");
    });
  }

  /* ----------------------------------------------------------------------- */
  /* data feed: the only place bars enter the engine                         */
  /* ----------------------------------------------------------------------- */
  function intervalToken(code) {
    var raw = String(code || "5m");
    if (raw === "D" || raw === "1D") return "1d";
    if (raw === "W" || raw === "1W") return "1w";
    return raw;
  }

  function StoredFeed() {
    this.cache = {};
    this.meta = {};
  }

  StoredFeed.prototype.key = function (req) {
    return [req.exchange || "", req.symbol || "", intervalToken(req.interval)].join("|");
  };

  StoredFeed.prototype.request = function (req) {
    var self = this;
    var interval = intervalToken(req.interval);
    var params = new URLSearchParams();
    params.set("symbol", req.symbol || "");
    params.set("exchange", req.exchange || "");
    params.set("interval", interval);
    if (req.from) params.set("from", Math.floor(req.from));
    if (req.to) params.set("to", Math.floor(req.to));
    if (req.countBack) params.set("countback", Math.floor(req.countBack));
    return fetchJson(URLS.bars + "?" + params.toString()).then(function (data) {
      self.cache[self.key(req)] = data.bars || [];
      self.meta[self.key(req)] = data;
      return data.bars || [];
    });
  };

  StoredFeed.prototype.getBars = function (req) {
    var self = this;
    return this.request(req).then(function (bars) {
      if (bars.length || (!req.from && !req.to)) return bars;
      // The window the chart asked for is outside the stored range: our dataset
      // ends months before "now", so a "last 30 days" request is empty. Answer
      // with the latest stored bars and say exactly that, rather than draw
      // nothing or pretend the data is current.
      var tail = Object.assign({}, req, { from: undefined, to: undefined });
      tail.countBack = req.countBack || 500;
      return self.request(tail).then(function (fallback) {
        if (fallback.length) {
          var last = fallback[fallback.length - 1].time;
          setNotice(
            "No stored bars in that window. Showing the latest " + fallback.length +
            " stored bars; the dataset ends " + istDayLabel(last) + " IST.", "info");
        }
        return fallback;
      });
    });
  };

  function istDayLabel(seconds) {
    var d = new Date((seconds + IST) * 1000);
    return d.getUTCFullYear() + "-" + String(d.getUTCMonth() + 1).padStart(2, "0") + "-" +
      String(d.getUTCDate()).padStart(2, "0");
  }

  StoredFeed.prototype.searchSymbols = function (req) {
    var q = (req && req.query) || "";
    return fetchJson(URLS.search + "?q=" + encodeURIComponent(q)).then(function (data) {
      return (data.matches || []).map(function (m) {
        return { symbol: m.symbol, exchange: m.exchange, name: m.name, assetClass: m.kind };
      });
    });
  };

  StoredFeed.prototype.count = function (symbol, exchange, interval) {
    var key = [exchange || "", symbol || "", intervalToken(interval)].join("|");
    var bars = this.cache[key];
    return bars ? bars.length : 0;
  };

  StoredFeed.prototype.lastTime = function (symbol, exchange, interval) {
    var key = [exchange || "", symbol || "", intervalToken(interval)].join("|");
    var bars = this.cache[key];
    if (!bars || !bars.length) return null;
    return bars[bars.length - 1].time;
  };

  /* ----------------------------------------------------------------------- */
  /* instrument picker                                                       */
  /* ----------------------------------------------------------------------- */
  var GROUP_LABELS = {
    index: "Indices (1m Parquet)",
    equity: "NSE equities (CSV)",
    forex: "Forex (CSV)",
    crypto: "Crypto (CSV)",
    commodity: "Commodities (CSV)",
  };

  function fillAssetSelect(assets) {
    var select = el("chartAsset");
    if (!select) return;
    var groups = {};
    assets.forEach(function (a) {
      var label = GROUP_LABELS[a.kind] || (a.exchange === "YF" ? "Yahoo indices (CSV)" : a.kind);
      (groups[label] = groups[label] || []).push(a);
    });
    var html = "";
    Object.keys(groups).sort().forEach(function (label) {
      html += '<optgroup label="' + label.replace(/"/g, "&quot;") + '">';
      groups[label].forEach(function (a) {
        html += '<option value="' + a.exchange + "|" + a.symbol + '">' +
          a.symbol + (a.name && a.name !== a.symbol ? " · " + a.name : "") +
          "</option>";
      });
      html += "</optgroup>";
    });
    select.innerHTML = html;
    select.value = "IDX|NIFTY";
  }

  function currentPick() {
    var select = el("chartAsset");
    if (!select || !select.value) return { symbol: "NIFTY", exchange: "IDX" };
    var parts = select.value.split("|");
    return { exchange: parts[0], symbol: parts.slice(1).join("|") };
  }

  function isIndex(exchange) {
    return exchange === "IDX";
  }

  function syncOptionControls() {
    var pick = currentPick();
    var expiry = el("chartExpiry");
    var strike = el("chartStrike");
    var type = el("chartOptType");
    var load = el("chartLoadBtn");
    var show = isIndex(pick.exchange);
    [expiry, strike, type].forEach(function (node) { if (node) node.style.display = show ? "" : "none"; });
    // Load stays reachable for every asset: an equity or a crypto pair is a
    // single click away, not only an option contract.
    if (load) load.style.display = "";
    if (!show || !expiry) return;
    var expiries = ((state.options[pick.symbol] || {}).expiries || []).slice().reverse();
    var html = '<option value="">Spot</option>';
    expiries.forEach(function (day) {
      html += '<option value="' + day + '">Option ' + day + "</option>";
    });
    expiry.innerHTML = html;
    expiry.value = "";
    if (strike) strike.value = "";
  }

  function tokenForPick() {
    var pick = currentPick();
    var expiry = el("chartExpiry");
    var strike = el("chartStrike");
    var type = el("chartOptType");
    if (isIndex(pick.exchange) && expiry && expiry.value) {
      var value = strike && strike.value ? parseInt(strike.value, 10) : NaN;
      if (!value || value <= 0) {
        throw new Error("Enter a strike before loading an option contract.");
      }
      return {
        symbol: pick.symbol + "|" + expiry.value + "|" + value + "|" + (type ? type.value : "CE"),
        exchange: "NFO",
        underlying: pick.symbol,
      };
    }
    return { symbol: pick.symbol, exchange: pick.exchange, underlying: pick.symbol };
  }

  /* ----------------------------------------------------------------------- */
  /* widget                                                                  */
  /* ----------------------------------------------------------------------- */
  function describeCurrent() {
    var widget = state.widget;
    if (!widget) return;
    var symbol = widget.symbol();
    var exchange = widget.exchange();
    var interval = widget.interval();
    var meta = el("chartMeta");
    if (meta) {
      meta.textContent = symbol + " · " + exchange + " · " + interval + " · stored data only";
    }
    syncStrategyDefaults(symbol, exchange, interval);
  }

  function buildWidget() {
    var host = el("chartPro");
    if (!host) return;
    if (!E || !E.widget || typeof E.widget.createWidget !== "function") {
      setNotice("Chart engine did not load. Check that /vendor/openalgo-charts/*.js are served, then reload.", "error");
      return;
    }
    var feed = new StoredFeed();
    state.feed = feed;
    var widget;
    try {
      widget = E.widget.createWidget(host, {
        feed: feed,
        symbol: "NIFTY",
        exchange: "IDX",
        interval: "5m",
        theme: "dark",
        mobile: "auto",
        persist: true,
        panels: true,
        timezone: "Asia/Kolkata",
        lookbackBars: 1500,
        intervals: ["1m", "5m", "15m", "30m", "1h", "D", "W"],
      });
    } catch (err) {
      setNotice("Chart engine failed to start: " + (err && err.message ? err.message : err), "error");
      return;
    }
    state.widget = widget;
    setNotice("Stored dataset only. Drag to pan, scroll to zoom, right-click for indicators and drawing tools.");
    widget.on("symbol", describeCurrent);
    widget.on("interval", describeCurrent);
    widget.on("data", function (evt) {
      if (evt && evt.error) setNotice("Data error: " + evt.error, "error");
    });
    widget.ready.then(describeCurrent, describeCurrent);
  }

  function loadSelection() {
    if (!state.widget) return;
    var pick;
    try {
      pick = tokenForPick();
    } catch (err) {
      setNotice(err.message, "error");
      return;
    }
    setNotice("Loading " + pick.symbol + " from the stored dataset…");
    try {
      state.widget.setSymbol(pick.symbol, pick.exchange);
    } catch (err) {
      setNotice("Could not switch instrument: " + err.message, "error");
    }
  }

  /* ----------------------------------------------------------------------- */
  /* replay                                                                  */
  /* ----------------------------------------------------------------------- */
  function replayContainer() { return el("chartReplayBar"); }

  function setReplayLabel(text) {
    var label = el("chartReplayLabel");
    if (label) label.textContent = text;
  }

  function replayTotal() {
    if (!state.widget) return 0;
    return state.feed.count(state.widget.symbol(), state.widget.exchange(), state.widget.interval());
  }

  function startReplay() {
    if (!state.widget) return;
    if (!E.ReplayController) {
      setNotice("This engine build has no replay controller.", "error");
      return;
    }
    stopReplay();
    var total = replayTotal();
    if (total < 20) {
      setNotice("Not enough loaded bars to replay. Load more history first.", "error");
      return;
    }
    var start = Math.max(1, Math.floor(total * 0.5));
    try {
      state.replay = new E.ReplayController(state.widget.chart, {
        series: state.widget.series,
        startIndex: start,
        speed: state.replaySpeed,
        onFrame: function (frame) {
          setReplayLabel("replay " + (frame.index + 1) + " / " + frame.total + (frame.playing ? " ▶" : " ⏸"));
        },
      });
    } catch (err) {
      setNotice("Replay could not start: " + err.message, "error");
      return;
    }
    var bar = replayContainer();
    if (bar) bar.style.display = "flex";
    setReplayLabel("replay " + (start + 1) + " / " + total + " ⏸");
    setNotice("Replay is on: everything after the starting bar is hidden until you step or play.");
  }

  function stopReplay() {
    if (state.replay) {
      try { state.replay.stop(); } catch (_) { /* already gone */ }
      state.replay = null;
    }
    var bar = replayContainer();
    if (bar) bar.style.display = "none";
    setReplayLabel("");
  }

  function replayCall(method, arg) {
    if (!state.replay) return;
    try {
      state.replay[method](arg);
      var frame = state.replay.state();
      if (frame) setReplayLabel("replay " + (frame.index + 1) + " / " + frame.total + (frame.playing ? " ▶" : " ⏸"));
    } catch (err) {
      setNotice("Replay: " + err.message, "error");
    }
  }

  /* ----------------------------------------------------------------------- */
  /* python strategy overlay                                                 */
  /* ----------------------------------------------------------------------- */
  var TF_FOR_RUNNER = { "1m": "1m", "5m": "5m", "15m": "15m", "1h": "1h" };

  function underlyingOf(symbol, exchange) {
    if (exchange === "NFO") return String(symbol).split("|")[0];
    return symbol;
  }

  function syncStrategyDefaults(symbol, exchange, interval) {
    var node = el("stratMeta");
    if (!node) return;
    var runnerTf = TF_FOR_RUNNER[intervalToken(interval)];
    node.textContent = underlyingOf(symbol, exchange) + " · " + (runnerTf || intervalToken(interval)) +
      (runnerTf ? "" : " (runner supports 1m/5m/15m/1h)");
  }

  function fillStrategyPicker(payload) {
    state.init = payload || { symbols: [], scripts: [], templates: [] };
    var select = el("stratScript");
    if (!select) return;
    var html = "";
    var templates = state.init.templates || [];
    var scripts = state.init.scripts || [];
    if (templates.length) {
      html += '<optgroup label="Templates">';
      templates.forEach(function (t) {
        html += '<option value="tpl:' + t.id + '">' + t.name + "</option>";
      });
      html += "</optgroup>";
    }
    if (scripts.length) {
      html += '<optgroup label="Saved scripts">';
      scripts.forEach(function (s) {
        var name = typeof s === "string" ? s : s.name;
        html += '<option value="script:' + name + '">' + name + "</option>";
      });
      html += "</optgroup>";
    }
    select.innerHTML = html || '<option value="">No strategy scripts found</option>';
  }

  function strategyCode() {
    var select = el("stratScript");
    if (!select || !select.value) return Promise.reject(new Error("Pick a strategy first."));
    var value = select.value;
    if (value.indexOf("tpl:") === 0) {
      var id = value.slice(4);
      var found = (state.init.templates || []).filter(function (t) { return String(t.id) === id; })[0];
      if (!found) return Promise.reject(new Error("Template not found."));
      return Promise.resolve(found.code || "");
    }
    var name = value.slice(7);
    return fetchJson("/api/pylab/script?name=" + encodeURIComponent(name)).then(function (data) {
      return data.code || "";
    });
  }

  function isoDay(seconds) {
    var d = new Date((seconds + IST) * 1000);
    return d.getUTCFullYear() + "-" + String(d.getUTCMonth() + 1).padStart(2, "0") + "-" + String(d.getUTCDate()).padStart(2, "0");
  }

  function runStrategy() {
    var status = el("stratStatus");
    function say(text, kind) {
      if (!status) return;
      status.textContent = text;
      status.dataset.kind = kind || "";
    }
    if (!state.widget) { say("Chart not ready.", "error"); return; }
    var symbol = underlyingOf(state.widget.symbol(), state.widget.exchange());
    var tf = TF_FOR_RUNNER[intervalToken(state.widget.interval())];
    if (!tf) { say("The Python runner supports 1m, 5m, 15m and 1h. Switch the chart interval.", "error"); return; }
    var last = state.feed.lastTime(state.widget.symbol(), state.widget.exchange(), state.widget.interval());
    var startInput = el("stratStart");
    var endInput = el("stratEnd");
    var end = endInput && endInput.value ? endInput.value : (last ? isoDay(last) : "");
    var start = startInput && startInput.value ? startInput.value : (last ? isoDay(last - 60 * 86400) : "");
    say("Running " + symbol + " " + tf + " " + start + " → " + end + "…");
    strategyCode().then(function (code) {
      return fetchJson(URLS.pylabRun, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          code: code,
          symbol: symbol,
          tf: tf,
          start: start,
          end: end,
          capital: Number((el("stratCapital") || {}).value || 200000),
          slippage_pct: 0.02,
          include_costs: true,
        }),
      });
    }).then(function (result) {
      if (result.ok === false) throw new Error(result.error || "Strategy run failed.");
      renderStrategyResult(result);
      say("Done: " + result.metrics.trades + " trades, net ₹" + result.metrics.net_pnl_inr + " (after costs ₹" + result.metrics.total_costs_inr + ").", "ok");
    }).catch(function (err) {
      say(err.message, "error");
    });
  }

  function markerList(trades) {
    var out = [];
    (trades || []).forEach(function (t) {
      var entry = Date.parse(t.timestamp) / 1000;
      var exit = Date.parse(t.exit_timestamp) / 1000;
      if (!isFinite(entry) || !isFinite(exit)) return;
      var isBuy = String(t.direction).toUpperCase() === "BUY";
      out.push({
        time: entry,
        position: isBuy ? "belowBar" : "aboveBar",
        shape: isBuy ? "arrowUp" : "arrowDown",
        size: "small",
        color: isBuy ? "#26a69a" : "#ef5350",
        text: (isBuy ? "BUY " : "SELL ") + t.entry,
        id: "entry-" + entry,
      });
      out.push({
        time: exit,
        position: isBuy ? "aboveBar" : "belowBar",
        shape: "circle",
        size: "tiny",
        color: Number(t.pnl) >= 0 ? "#26a69a" : "#ef5350",
        text: (Number(t.pnl) >= 0 ? "+" : "") + t.pnl,
        id: "exit-" + exit,
      });
    });
    out.sort(function (a, b) { return a.time - b.time; });
    return out;
  }

  function equitySparkline(points) {
    if (!points || points.length < 2) return "";
    var values = points.map(function (p) { return Number(p.equity) || 0; });
    var min = Math.min.apply(null, values), max = Math.max.apply(null, values);
    var span = max - min || 1, w = 640, h = 90;
    var path = values.map(function (v, i) {
      var x = (i / (values.length - 1)) * w;
      var y = h - ((v - min) / span) * (h - 8) - 4;
      return (i ? "L" : "M") + x.toFixed(1) + "," + y.toFixed(1);
    }).join(" ");
    var colour = values[values.length - 1] >= values[0] ? "#26a69a" : "#ef5350";
    return '<svg viewBox="0 0 ' + w + " " + h + '" preserveAspectRatio="none" style="width:100%;height:90px">' +
      '<path d="' + path + '" fill="none" stroke="' + colour + '" stroke-width="1.6"/></svg>';
  }

  function renderStrategyResult(result) {
    var metrics = result.metrics || {};
    var box = el("stratMetrics");
    if (box) {
      var rows = [
        ["Trades", metrics.trades],
        ["Win rate", (metrics.win_rate_pct || 0) + "%"],
        ["Net P&L", "₹" + (metrics.net_pnl_inr || 0)],
        ["Return", (metrics.return_pct || 0) + "%"],
        ["Max DD", (metrics.max_dd_pct || 0) + "%"],
        ["Profit factor", metrics.profit_factor],
        ["Costs", "₹" + (metrics.total_costs_inr || 0)],
      ];
      box.innerHTML = rows.map(function (row) {
        return '<div class="kv"><span>' + row[0] + "</span><b>" + row[1] + "</b></div>";
      }).join("") + equitySparkline(result.equity_curve);
    }

    var table = el("stratTrades");
    var trades = result.trades || [];
    if (table) {
      if (!trades.length) {
        table.innerHTML = '<div class="empty-box">The strategy produced no trades on this window.</div>';
      } else {
        var head = "<thead><tr><th>#</th><th>Side</th><th>Entry time</th><th>Entry</th><th>Exit time</th><th>Exit</th><th>P&L</th><th>Costs</th><th>Reason</th></tr></thead>";
        var body = trades.slice().reverse().slice(0, 400).map(function (t, i) {
          var cls = Number(t.pnl) >= 0 ? "pos" : "neg";
          return "<tr><td>" + (trades.length - i) + "</td><td>" + t.direction + "</td><td>" + t.timestamp +
            "</td><td>" + t.entry + "</td><td>" + t.exit_timestamp + "</td><td>" + t.exit +
            '</td><td class="' + cls + '">' + t.pnl + "</td><td>" + t.costs + "</td><td>" + (t.reason || "") + "</td></tr>";
        }).join("");
        table.innerHTML = head + "<tbody>" + body + "</tbody>";
      }
    }

    state.markers = markerList(trades);
    if (state.widget && state.markers.length) {
      try { state.widget.series.setMarkers(state.markers); } catch (err) { setNotice("Markers could not be drawn: " + err.message, "error"); }
    }
  }

  function clearMarkers() {
    state.markers = [];
    if (state.widget) {
      try { state.widget.series.setMarkers([]); } catch (_) { /* nothing drawn */ }
    }
    var table = el("stratTrades");
    if (table) table.innerHTML = "";
    var metrics = el("stratMetrics");
    if (metrics) metrics.innerHTML = "";
    var status = el("stratStatus");
    if (status) status.textContent = "Cleared.";
  }

  /* ----------------------------------------------------------------------- */
  /* boot                                                                    */
  /* ----------------------------------------------------------------------- */
  function bindControls() {
    var asset = el("chartAsset");
    if (asset) asset.addEventListener("change", function () {
      syncOptionControls();
      // Picking a non-index asset is a complete instruction; load it now so the
      // chart never sits on the previous instrument.
      if (!isIndex(currentPick().exchange)) loadSelection();
    });
    var load = el("chartLoadBtn");
    if (load) load.addEventListener("click", loadSelection);
    var reload = el("chartReloadBtn");
    if (reload) {
      reload.addEventListener("click", function () {
        if (state.widget) {
          try { state.widget.chart.fitContent(); } catch (_) { /* nothing loaded */ }
        }
      });
    }
    var replayBtn = el("chartReplayBtn");
    if (replayBtn) replayBtn.addEventListener("click", startReplay);
    var resume = el("chartReplayResume");
    if (resume) resume.addEventListener("click", function () { replayCall("play", { speed: state.replaySpeed }); });
    var pause = el("chartReplayPause");
    if (pause) pause.addEventListener("click", function () { replayCall("pause"); });
    var step = el("chartReplayStep");
    if (step) step.addEventListener("click", function () { replayCall("step"); });
    var back = el("chartReplayBack");
    if (back) back.addEventListener("click", function () { replayCall("stepBack"); });
    var exit = el("chartReplayExit");
    if (exit) exit.addEventListener("click", stopReplay);
    var speed = el("chartReplaySpeed");
    if (speed) {
      speed.addEventListener("change", function () {
        state.replaySpeed = Number(speed.value) || 1;
        if (state.replay) replayCall("play", { speed: state.replaySpeed });
      });
    }
    var run = el("stratRun");
    if (run) run.addEventListener("click", runStrategy);
    var clear = el("stratClear");
    if (clear) clear.addEventListener("click", clearMarkers);
  }

  function announceCoverage(payload) {
    var node = el("chartCoverage");
    if (!node) return;
    var assets = payload.assets || [];
    var kinds = {};
    assets.forEach(function (a) { kinds[a.kind] = (kinds[a.kind] || 0) + 1; });
    var optionCount = Object.keys(payload.options || {}).reduce(function (n, k) {
      return n + ((payload.options[k] || {}).expiries || []).length;
    }, 0);
    node.textContent = assets.length + " assets · " + optionCount + " option expiries · " +
      Object.keys(kinds).sort().map(function (k) { return kinds[k] + " " + k; }).join(", ") +
      " · stored files only · CC-BY-NC-4.0";
  }

  /* ----------------------------------------------------------------------- */
  /* custom studies (OpenAlgoCharts.registerIndicator)                        */
  /* ----------------------------------------------------------------------- */
  function istDay(seconds) {
    return Math.floor((seconds + IST) / 86400);
  }

  function registerCustomStudies() {
    if (!E || typeof E.registerIndicator !== "function") return;
    try {
      // A study we wrote ourselves, registered through the engine's own
      // registry. It appears in the same indicator picker as the 113 built-ins
      // and is a template for adding more: give it an id, inputs, plots and a
      // calc() that returns one array per plot key.
      E.registerIndicator({
        id: "mb_prev_day_close",
        name: "Prev Day Close (MultiBot)",
        category: "Levels",
        placement: "onchart",
        inputs: [],
        plots: [{ key: "pdc", type: "line", title: "Prev close", style: { color: "#f0b90b" } }],
        calc: function (bars) {
          var out = new Array(bars.length);
          var day = null;
          var previousClose = null;
          var runningClose = null;
          for (var i = 0; i < bars.length; i += 1) {
            var d = istDay(bars[i].time);
            if (day === null) day = d;
            if (d !== day) {
              previousClose = runningClose;
              day = d;
            }
            out[i] = previousClose;
            runningClose = bars[i].close;
          }
          return { pdc: out };
        },
      });
    } catch (err) {
      // A rejected descriptor must not stop the chart from starting.
      if (window.console && window.console.warn) window.console.warn("custom study skipped", err);
    }
  }

  function boot() {
    bindControls();
    registerCustomStudies();
    fetchJson(URLS.assets).then(function (payload) {
      state.assets = payload.assets || [];
      state.options = payload.options || {};
      fillAssetSelect(state.assets);
      syncOptionControls();
      announceCoverage(payload);
      buildWidget();
    }).catch(function (err) {
      setNotice(err.message, "error");
    });
    fetchJson(URLS.pylabInit).then(fillStrategyPicker).catch(function () {
      fillStrategyPicker({ symbols: [], scripts: [], templates: [] });
    });
  }

  window.renderChartProTerminal = function () {
    if (state.ready) return;
    state.ready = true;
    boot();
  };
})();
