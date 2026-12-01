"use strict";

(() => {
  const chart = document.getElementById("market-workstation-chart");
  if (!chart) return;
  const themeGroups = [
    {name: "Candlesticks", colors: {
      candleUp: ["Up body", "#6bdab1"], candleDown: ["Down body", "#f28a8d"],
      borderUp: ["Up border", "#6bdab1"], borderDown: ["Down border", "#f28a8d"],
      wickUp: ["Up wick", "#6bdab1"], wickDown: ["Down wick", "#f28a8d"],
    }},
    {name: "Bars and lines", colors: {
      barUp: ["Up OHLC bar", "#6bdab1"], barDown: ["Down OHLC bar", "#f28a8d"],
      priceLine: ["Close-price line", "#6bdab1"], volumeUp: ["Up volume bar", "#417b6f"],
      volumeDown: ["Down volume bar", "#835662"], recent: ["Last price level", "#9bb9d3"],
    }},
    {name: "Plot and axes", colors: {
      background: ["Plot background", "#0e1621"], grid: ["Grid lines", "#222f3f"],
      axis: ["Axis labels", "#859bb1"], crosshair: ["Crosshair", "#7f95a9"],
      label: ["Price tag background", "#101925"],
    }},
    {name: "Studies and orders", colors: {
      smaShort: ["SMA 1", "#83b9f0"], smaLong: ["SMA 2", "#ebc17b"],
      buy: ["Buy level", "#6bdab1"], sell: ["Sell level", "#f28a8d"],
      position: ["Position level", "#b5a3ec"], drawing: ["Drawings", "#8cabf1"],
    }},
  ];
  const defaultPalette = Object.fromEntries(themeGroups.flatMap(group =>
    Object.entries(group.colors).map(([key, [, color]]) => [key, color])));
  const palette = {...defaultPalette};
  const directionPalette = {
    candleUp: "positive", borderUp: "positive", wickUp: "positive", barUp: "positive",
    priceLine: "positive", volumeUp: "positive", buy: "positive",
    candleDown: "negative", borderDown: "negative", wickDown: "negative", barDown: "negative",
    volumeDown: "negative", sell: "negative",
  };
  const validColor = (value) => typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value);
  const overlayDashes = {dashed: [6, 4], dotted: [2, 3]};
  const colorSettings = "nq-market-chart-colors";
  const studyLineSettings = "nq-market-chart-line-styles";
  const chartOnly = chart.hasAttribute("data-chart-only")
    || (document.body.classList.contains("chart-window") && !chart.hasAttribute("data-chart-trading"));
  const intervalGroups = [
    ["Seconds", [["1s", "1 sec"], ["5s", "5 sec"], ["15s", "15 sec"], ["30s", "30 sec"]]],
    ["Minutes", [["1m", "1 min"], ["2m", "2 min"], ["3m", "3 min"], ["5m", "5 min"],
      ["10m", "10 min"], ["15m", "15 min"], ["30m", "30 min"]]],
    ["Hours", [["1h", "1 hour"], ["2h", "2 hours"], ["4h", "4 hours"]]],
    ["Calendar", [["1d", "1 day"], ["1w", "1 week"], ["1mo", "1 month"]]],
  ];
  const presetIntervals = new Set(intervalGroups.flatMap(([, entries]) => entries.map(([value]) => value)));
  const quickIntervals = ["2m", "5m", "10m", "15m", "30m", "1h", "4h", "1d"];

  function intervalLabel(value) {
    return value === "1d" ? "D" : value;
  }

  function intervalButton(value, label, className = "") {
    return `<button type="button" class="${className}" data-choice-interval="${value}" aria-pressed="${value === "5m"}">${label}</button>`;
  }

  function colorFields() {
    return themeGroups.map(group => `
      <fieldset class="chart-color-group">
        <legend>${group.name}</legend>
        ${Object.entries(group.colors).map(([key, [label, color]]) => `
          <label>${label}<input type="color" data-chart-color="${key}" value="${color}"></label>`).join("")}
      </fieldset>`).join("");
  }

  chart.innerHTML = `
    <div class="workstation-toolbar">
      <div class="workstation-timeframes" role="group" aria-label="Chart timeframes">
        <div class="workstation-interval-quick">
          ${quickIntervals.map(value => intervalButton(value, intervalLabel(value), "workstation-quick-interval")).join("")}
        </div>
        <details class="workstation-menu workstation-interval-menu" name="workstation-menu" data-chart="interval-menu">
          <summary class="workstation-menu-trigger" data-chart="interval-toggle" aria-label="Timeframe, 5m" title="More intervals">
            <span data-chart="interval-text">5m</span>
          </summary>
          <div class="workstation-menu-panel">
            ${intervalGroups.map(([group, entries]) => `
              <section class="workstation-interval-group" aria-label="${group}">
                <p>${group}</p>
                <div class="workstation-interval-grid">${entries.map(([value, label]) => intervalButton(value, label)).join("")}</div>
              </section>`).join("")}
            <section class="workstation-interval-group" aria-label="Custom interval">
              <button class="workstation-menu-option" type="button" aria-expanded="false" data-chart="custom-open">Custom interval…</button>
              <form class="workstation-custom" data-chart="custom" hidden>
                <label>Size<input data-chart="size" type="number" min="1" step="1" value="10" required inputmode="numeric"></label>
                <label>Unit
                  <select data-chart="unit">
                    <option value="s">Seconds</option>
                    <option value="m" selected>Minutes</option>
                    <option value="h">Hours</option>
                    <option value="d">Days</option>
                    <option value="w">Weeks</option>
                    <option value="mo">Months</option>
                  </select>
                </label>
                <button type="submit" class="secondary-button">Apply</button>
              </form>
            </section>
          </div>
        </details>
      </div>
      <div class="workstation-toolbar-group" role="group" aria-label="Chart appearance">
        <select class="workstation-style-select" data-chart="style" aria-label="Chart type" title="Chart type">
          <option value="candles">Candlesticks</option>
          <option value="ohlc">OHLC bars</option>
          <option value="line">Line</option>
        </select>
        <button type="button" class="workstation-toolbar-button" data-chart-indicators-open>Indicators</button>
        <button type="button" class="workstation-toolbar-button" data-chart="alerts-open" disabled>Alerts</button>
      </div>
      <div class="workstation-toolbar-group workstation-toolbar-actions" role="group" aria-label="Chart controls">
        <details class="workstation-menu workstation-menu--end" name="workstation-menu" data-chart="view-menu">
          <summary class="workstation-menu-trigger">View</summary>
          <div class="workstation-menu-panel workstation-view-panel">
            <section class="workstation-view-group" aria-label="Display settings">
              <label>Time zone
                <select data-chart="zone">
                  <option value="local" selected>Local</option>
                  <option value="America/New_York">New York</option>
                  <option value="UTC">UTC</option>
                </select>
              </label>
              <label class="workstation-check"><input type="checkbox" data-chart="volume" checked> Volume</label>
            </section>
            <section class="workstation-view-group" aria-label="Moving averages">
              <p>Moving averages</p>
              <div class="workstation-average-row">
                <label class="workstation-check"><input type="checkbox" data-chart="sma-short-enable"> SMA 1</label>
                <label>Length<input type="number" data-chart="sma-short-size" min="2" max="500" step="1" value="8"></label>
              </div>
              <div class="workstation-average-row">
                <label class="workstation-check"><input type="checkbox" data-chart="sma-long-enable"> SMA 2</label>
                <label>Length<input type="number" data-chart="sma-long-size" min="2" max="500" step="1" value="200"></label>
              </div>
            </section>
            <section class="workstation-view-group workstation-view-actions" aria-label="Chart view">
              <div class="segments" role="group" aria-label="Chart zoom">
                <button type="button" data-chart="zoom-out" aria-label="Zoom out" title="Zoom out">−</button>
                <button type="button" data-chart="zoom-in" aria-label="Zoom in" title="Zoom in">+</button>
              </div>
              <button type="button" class="secondary-button" data-chart="scale" aria-pressed="true">Auto scale</button>
              <button type="button" class="secondary-button" data-chart="latest">Latest</button>
              <button type="button" class="secondary-button" data-chart="colors" aria-haspopup="dialog">Colors</button>
              <button type="button" class="secondary-button" data-chart="pick" aria-pressed="false"${chartOnly ? " hidden" : ""}>Pick order price</button>
            </section>
          </div>
        </details>
        ${chartOnly ? "" : '<div data-chart-trade-slot></div>'}
      </div>
    </div>
    <select data-chart="interval" aria-label="Active chart timeframe" hidden>
      ${intervalGroups.map(([group, entries]) => `<optgroup label="${group}">${entries.map(([value, label]) =>
        `<option value="${value}"${value === "5m" ? " selected" : ""}>${label}</option>`).join("")}</optgroup>`).join("")}
      <option value="custom">Custom…</option>
    </select>
    <div class="workstation-readout" aria-label="Bar details">
      <span class="workstation-readout-time" data-chart="time">Waiting for market data</span>
      <dl>
        <div><dt title="Open" aria-label="Open">O</dt><dd data-chart="open">—</dd></div>
        <div><dt title="High" aria-label="High">H</dt><dd data-chart="high">—</dd></div>
        <div><dt title="Low" aria-label="Low">L</dt><dd data-chart="low">—</dd></div>
        <div><dt title="Close" aria-label="Close">C</dt><dd data-chart="close">—</dd></div>
        <div><dt title="Volume" aria-label="Volume">V</dt><dd data-chart="read-volume">—</dd></div>
        <div class="workstation-sma-short" data-chart="sma-short-value" hidden><dt data-chart="sma-short-label">SMA 8</dt><dd data-chart="sma-short-reading">—</dd></div>
        <div class="workstation-sma-long" data-chart="sma-long-value" hidden><dt data-chart="sma-long-label">SMA 200</dt><dd data-chart="sma-long-reading">—</dd></div>
      </dl>
      <span class="workstation-bar-state" data-chart="bar-state"></span>
    </div>
    <div class="workstation-chart-stage">
      <div class="workstation-drawings" data-chart="drawing-tools" role="group" aria-label="Chart drawing tools"></div>
      <div class="workstation-plot">
        <canvas data-chart="canvas" role="img" tabindex="0" aria-label="Futures market price chart. Scroll or drag either axis to zoom. Use the arrow keys to inspect bars, Shift with arrow keys to pan, and End for the latest prices. Right-click or press Shift+F10 for chart actions."></canvas>
        <canvas data-chart="base-canvas" aria-hidden="true"></canvas>
        <span class="sr-only" data-chart="candle-countdown"></span>
        <div class="workstation-empty" data-chart="empty" role="status">
          <strong data-chart="empty-title">Market price chart</strong>
          <span data-chart="empty-message">Connect TopstepX to load market bars.</span>
        </div>
        ${chartOnly ? "" : '<div class="chart-order-cancels" data-chart="cancel-controls"></div>'}
      </div>
    </div>
    <div id="chart-indicator-panes"></div>
    <div class="workstation-footer">
      <p data-chart="note"></p>
      <button type="button" class="secondary-button" data-chart="earlier" hidden>Load earlier bars</button>
      <span class="sr-only" data-chart="announce" role="status"></span>
    </div>
    <dialog data-chart="colors-dialog" class="chart-colors-dialog" aria-labelledby="chart-colors-title">
      <div class="dialog-content">
        <h2 id="chart-colors-title">Chart colors</h2>
        <div class="chart-color-groups">${colorFields()}</div>
        <div class="dialog-actions">
          <button type="button" class="secondary-button" data-chart="colors-reset">Reset colors</button>
          <button type="button" class="primary-button" data-chart="colors-done">Done</button>
        </div>
      </div>
    </dialog>
    <dialog data-chart="objects-dialog" class="chart-objects-dialog" aria-labelledby="chart-objects-title">
      <div class="dialog-content">
        <h2 id="chart-objects-title">Chart objects</h2>
        <p data-chart="objects-empty">No drawings on this chart.</p>
        <ul data-chart="objects-list" class="chart-objects-list" hidden></ul>
        <div class="dialog-actions">
          <button type="button" class="secondary-button" data-chart="objects-clear" hidden>Remove all drawings</button>
          <button type="button" class="secondary-button" data-chart="objects-indicators">Indicators</button>
          <button type="button" class="primary-button" data-chart="objects-done">Done</button>
        </div>
      </div>
    </dialog>
    `;

  const elements = new Map();
  function el(name) {
    if (!elements.has(name)) elements.set(name, chart.querySelector(`[data-chart="${name}"]`));
    return elements.get(name);
  }
  const canvas = el("canvas");
  const context = canvas.getContext("2d");
  const baseCanvas = el("base-canvas");
  const baseContext = baseCanvas.getContext("2d");
  const csrf = document.querySelector('meta[name="nq-csrf"]').content;
  const maxSize = {s: 3600, m: 1440, h: 168, d: 31, w: 52, mo: 12};
  const averageSettings = [
    {name: "sma-short", fallback: 8, color: "smaShort"},
    {name: "sma-long", fallback: 200, color: "smaLong"},
  ];
  const prices = window.nqChartPrices;
  const baseView = 95;
  const historyRefresh = 25_000;
  const maxSavedBars = 6000;
  const timeframeCache = new Map();
  const timeframeCacheSize = 5;
  const timeframeCacheAge = 120_000;
  const mono = '"Cascadia Code", "SFMono-Regular", Consolas, monospace';
  const integer = new Intl.NumberFormat(undefined, {maximumFractionDigits: 0});
  const emptyMessages = {
    disconnected: "Connect TopstepX to load market bars.",
    loading: "Loading market bars from TopstepX…",
    empty: "No bars are available for this timeframe.",
    unavailable: "TopstepX bars are currently unavailable.",
  };
  const state = {
    page: "market", source: null, bars: [], orders: null, interval: "5m",
    status: "disconnected", streamStatus: "", message: "", revision: null,
    more: null, count: baseView, anchor: null, priceRange: null, earlier: null,
    focus: null, lockedTime: null, marksHidden: false, layout: null, drag: null, picking: false, pickMessage: "",
    request: null, timer: null, forming: null, countdownTimer: null, countdownAt: 0,
    lastHistory: 0, frame: null, levelHits: [],
    tradeCursor: null, backdrop: null,
  };
  let baseFrame = null;
  let chromeDirty = true;
  let barReadout = null;
  let averageReadout = null;
  let paneLayout = null;
  let plotRightInset;
  let plotBottomInset;
  let lineMenu = null;
  let selectedLine = null;
  let averageStyles = {};
  const chartMenu = window.nqChartOrders;
  const chartOrders = chartOnly ? null : chartMenu;
  const cancelControls = chartOnly ? null : el("cancel-controls");
  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
  const priceUnit = () => prices.tickSize(state.source?.tickSize);
  const price = value => prices.format(value, priceUnit());
  const drawings = window.nqChartDrawings?.create(el("drawing-tools"), {
    canvas,
    redraw,
    tickSize: priceUnit,
    focusChart: () => canvas.focus({preventScroll: true}),
    onGeometryChange() {
      window.nqChartAlerts?.resetObservations?.();
      lineMenu?.refresh?.();
    },
    onMode(active) {
      if (active && state.picking) setPicking(false);
      if (active && lineMenu) clearLineSelection();
      canvas.classList.toggle("is-drawing", active);
    },
  });
  lineMenu = window.nqChartLineMenu?.build?.({chart, canvas, alert: openLineAlert});
  chartOrders?.toolbar?.(chart);
  window.nqChartAlerts?.setup?.({interval: () => visible() ? state.interval : null, lines: alertLines, level: alertLevel,
    line: id => drawings?.alertLine?.(id),
    changed() {
      const closeAt = nextAlertClose();
      if (closeAt !== null && !state.request) schedule(Math.max(0, closeAt - Date.now()));
    }});

  function setText(name, value) {
    const node = el(name);
    if (node.textContent !== value) node.textContent = value;
  }

  const colorInputs = [...chart.querySelectorAll("[data-chart-color]")];
  let colorOverrides = {};
  let colorsInitialized = false;

  function applyColors() {
    const appearance = window.nqAppearance;
    const colors = appearance?.get?.()?.colors;
    const defaults = appearance?.defaults?.colors;
    let changed = !colorsInitialized;
    for (const input of colorInputs) {
      const key = input.dataset.chartColor;
      const direction = directionPalette[key];
      const boardColor = colors?.[direction];
      const inherited = validColor(boardColor) && boardColor !== defaults?.[direction] ? boardColor : defaultPalette[key];
      const value = colorOverrides[key] || inherited;
      changed ||= value !== palette[key];
      palette[key] = value;
      if (input.value !== value) input.value = value;
    }
    if (!changed) return;
    colorsInitialized = true;
    chart.style.setProperty("--chart-background", palette.background);
    chart.style.setProperty("--chart-sma-short", palette.smaShort);
    chart.style.setProperty("--chart-sma-long", palette.smaLong);
    invalidateBase();
  }

  function restoreColors(saved) {
    let decoded;
    try {
      decoded = JSON.parse(saved || "{}");
    } catch {
      decoded = {};
    }
    const settings = decoded?.overrides ?? decoded;
    colorOverrides = Object.fromEntries(Object.keys(defaultPalette).flatMap(key => {
      const value = settings?.[key];
      if (!validColor(value) || (!decoded?.overrides && value.toLowerCase() === defaultPalette[key])) return [];
      return [[key, value.toLowerCase()]];
    }));
    applyColors();
  }

  function storeColors() {
    try {
      localStorage.setItem(colorSettings, JSON.stringify({overrides: colorOverrides}));
    } catch {
      // Color changes continue to apply in the current window.
    }
  }

  function visible() {
    return state.page === "market" && !document.hidden && !chart.closest("[hidden]");
  }

  function intervalParts(value) {
    const match = /^([1-9][0-9]{0,3})(s|m|h|d|w|mo)$/.exec(value);
    if (!match || Number(match[1]) < 1 || Number(match[1]) > maxSize[match[2]]) return null;
    return {size: Number(match[1]), unit: match[2]};
  }

  function showCustomInterval(show) {
    el("custom").hidden = !show;
    el("custom-open").setAttribute("aria-expanded", String(show));
  }

  function renderTimeframe() {
    const interval = state.interval;
    chart.dataset.interval = interval;
    el("interval").value = presetIntervals.has(interval) ? interval : "custom";
    setText("interval-text", intervalLabel(interval));
    el("interval-toggle").setAttribute("aria-label", "Timeframe, " + intervalLabel(interval));
    for (const button of intervalButtons) {
      button.setAttribute("aria-pressed", String(button.dataset.choiceInterval === interval));
    }
  }

  function restoreSettings() {
    try {
      const saved = JSON.parse(localStorage.getItem("nq-market-chart") || "{}");
      if (["candles", "ohlc", "line"].includes(saved.style)) el("style").value = saved.style;
      if (["America/New_York", "UTC", "local"].includes(saved.zone)) el("zone").value = saved.zone;
      if (typeof saved.volume === "boolean") el("volume").checked = saved.volume;
      restoreAverages(saved);
      const parts = intervalParts(saved.interval);
      if (parts) {
        state.interval = saved.interval;
        showCustomInterval(!presetIntervals.has(state.interval));
        el("unit").value = parts.unit;
        el("size").value = parts.size;
      }
    } catch {
      // Chart preferences are optional.
    }
  }

  function restoreAverages(saved) {
    let changed = false;
    for (const {name, fallback} of averageSettings) {
      const {size, enabled} = saved?.averages?.[name] || {};
      const sizeField = el(name + "-size");
      const enabledField = el(name + "-enable");
      const length = validAverageSize(size) ? size : fallback;
      if (Number(sizeField.value) !== length) {
        sizeField.value = length;
        changed = true;
      }
      if (enabledField.checked !== (enabled === true)) {
        enabledField.checked = enabled === true;
        changed = true;
      }
    }
    return changed;
  }

  function cleanLineStyle(style) {
    const result = {};
    if (typeof style?.note === "string" && style.note.length) result.note = style.note.slice(0, 160);
    if (Number.isFinite(style?.width) && style.width >= 1 && style.width <= 8) result.width = style.width;
    if (["solid", "dashed", "dotted"].includes(style?.dash)) result.dash = style.dash;
    return result;
  }

  function restoreAverageStyles(serialized) {
    let stored;
    try { stored = JSON.parse(serialized || "{}"); } catch { stored = {}; }
    const styles = Object.fromEntries(averageSettings.map(({name}) => [name, cleanLineStyle(stored?.[name])]));
    if (JSON.stringify(styles) === JSON.stringify(averageStyles)) return;
    averageStyles = styles;
    invalidateBase();
    lineMenu?.refresh?.();
  }

  function storeSettings() {
    try {
      localStorage.setItem("nq-market-chart", JSON.stringify({
        interval: state.interval, style: el("style").value, zone: el("zone").value,
        volume: el("volume").checked,
        averages: Object.fromEntries(averageSettings.map(average => [average.name, {
          size: averageSize(average.name, average.fallback), enabled: el(average.name + "-enable").checked,
        }])),
      }));
    } catch {
      // Chart preferences are optional.
    }
  }

  let fullDate;
  let shortDate;
  let shortTime;

  function setupTimeFormatters() {
    const zone = el("zone").value;
    const options = zone === "local" ? {} : {timeZone: zone};
    const intraday = ["s", "m", "h"].includes(intervalParts(state.interval).unit);
    const seconds = state.interval.endsWith("s") ? {second: "2-digit"} : {};
    const clock = intraday ? {hour: "2-digit", minute: "2-digit", hourCycle: "h23", ...seconds} : {};
    fullDate = new Intl.DateTimeFormat(undefined, {
      ...options, month: "short", day: "numeric", year: "numeric", ...clock,
      ...(intraday ? {timeZoneName: "short"} : {}),
    });
    shortDate = new Intl.DateTimeFormat(undefined, {...options, month: "short", day: "numeric"});
    shortTime = intraday ? new Intl.DateTimeFormat(undefined, {...options, ...clock}) : shortDate;
  }

  function schedule(delay = 0) {
    window.clearTimeout(state.timer);
    if (state.source && visible()) state.timer = window.setTimeout(refresh, delay);
  }

  window.nqMarketChart = {
    pollDelay(startedAt) {
      const elapsed = window.performance?.now() - startedAt;
      return Number.isFinite(elapsed) ? Math.ceil(Math.max(0, 40 - Math.max(0, elapsed))) : 40;
    },
    deltaQuery() {
      if (!visible() || !state.source?.active || !state.lastHistory || !state.bars.length
          || !Number.isSafeInteger(state.tradeCursor)) return "";
      return "&" + new URLSearchParams({
        interval: state.interval, trade_after: String(state.tradeCursor), tail: state.bars.at(-1).at,
      });
    },
  };

  function cancelRequest() {
    window.clearTimeout(state.timer);
    clearCountdown();
    state.request?.controller.abort();
    state.request = null;
    state.earlier = null;
  }

  function resetData() {
    cancelRequest();
    window.nqChartAlerts?.resetObservations?.();
    chartMenu?.closeMenu?.();
    clearLineSelection();
    state.bars = [];
    baseFrame = null;
    state.layout = null;
    state.backdrop = null;
    state.forming = null;
    state.tradeCursor = null;
    state.focus = null;
    state.lockedTime = null;
    state.anchor = null;
    state.priceRange = null;
    state.count = baseView;
    cancelGesture();
    state.levelHits = [];
    chartOrders?.renderCancels?.(cancelControls, []);
    drawings?.hideMeasurementClose?.();
    state.lastHistory = 0;
    state.more = null;
    state.message = "";
    state.streamStatus = "";
    state.status = state.source ? "loading" : "disconnected";
    canvas.classList.remove("over-price-control", "over-time-axis");
  }

  function rememberTimeframe() {
    if (!state.source || !state.bars.length || !state.lastHistory) return;
    timeframeCache.delete(state.interval);
    timeframeCache.set(state.interval, {
      bars: state.bars, tradeCursor: state.tradeCursor, lastHistory: state.lastHistory,
      more: state.more, anchor: state.anchor, priceRange: state.priceRange,
      count: state.count, lockedTime: state.lockedTime, forming: state.forming,
      streamStatus: state.streamStatus,
    });
    if (timeframeCache.size > timeframeCacheSize) timeframeCache.delete(timeframeCache.keys().next().value);
  }

  function selectInterval(interval) {
    if (interval === state.interval) return;
    const backdrop = state.layout ? state.interval : state.backdrop;
    const saved = timeframeCache.get(interval);
    timeframeCache.delete(interval);
    rememberTimeframe();
    state.interval = interval;
    resetData();
    if (saved && Date.now() - saved.lastHistory < timeframeCacheAge) {
      Object.assign(state, saved, {status: "ready", streamStatus: state.source?.streamStatus || saved.streamStatus});
    }
    if (state.source) state.backdrop = backdrop;
    state.picking = false;
    state.pickMessage = "";
    renderTimeframe();
    document.dispatchEvent(new CustomEvent("nq:chart-interval", {detail: {interval}}));
    setupTimeFormatters();
    storeSettings();
    schedule();
    redraw();
  }

  function setSource(event) {
    const detail = event.detail || {};
    const contract = detail.contract_id || detail.contract;
    const previous = state.source;
    const identity = detail.context_key || contract;
    const sameSource = previous && previous.identity === identity && previous.contract === contract;
    state.source = contract && detail.status !== "disconnected" ? {
      ...(sameSource ? previous : {}),
      contract, identity, connectionRevision: detail.revision ?? (sameSource ? previous.connectionRevision : null),
      status: detail.status,
      active: detail.can_pause === true || detail.requested === true,
      streamStatus: detail.stream_status,
      segment: detail.stream_segment ?? (sameSource ? previous.segment : null),
      quote: detail.status === "live" ? detail.quote ?? null : null,
      quoteSeenAt: Date.now(),
      tradeCursor: Number.isSafeInteger(detail.trade_cursor) ? detail.trade_cursor : null,
    } : null;
    const metadataChanged = updateInstrument(detail);
    if (previous?.identity !== state.source?.identity || previous?.contract !== state.source?.contract
        || previous?.connectionRevision !== state.source?.connectionRevision) {
      chartMenu?.closeMenu?.();
      timeframeCache.clear();
      state.orders = null;
      state.revision = null;
      state.pickMessage = "";
      state.picking = false;
      resetData();
      drawings?.setContract(state.source?.contract ?? null);
      schedule();
      redraw();
    } else if (previous?.active !== state.source?.active || previous?.segment !== state.source?.segment) {
      if (previous?.segment !== state.source?.segment) {
        cancelRequest();
        state.forming = null;
      }
      state.lastHistory = 0;
      schedule();
      redraw();
    } else {
      if (!applyChartDelta(detail.chart) && state.source?.active && Number.isSafeInteger(state.source.tradeCursor) &&
          state.source.tradeCursor !== previous?.tradeCursor && state.source.tradeCursor !== state.tradeCursor) schedule();
      if (previous?.status !== state.source?.status || metadataChanged) redraw();
    }
    if (state.source && detail.stream_status && detail.stream_status !== state.streamStatus) {
      state.streamStatus = detail.stream_status;
      redraw();
    }
  }

  function updateInstrument(data) {
    if (!state.source) return false;
    const {tickSize, symbol, name} = state.source;
    const nextTickSize = data.tick_size ?? data.tickSize ?? tickSize;
    const nextSymbol = data.symbol ?? symbol;
    const nextName = data.instrument_name ?? name;
    if (nextTickSize === tickSize && nextSymbol === symbol && nextName === name) return false;
    Object.assign(state.source, {tickSize: nextTickSize, symbol: nextSymbol, name: nextName});
    return true;
  }

  function parsedBar(bar) {
    const time = Date.parse(bar.at);
    if (!Number.isFinite(time) || ![bar.open, bar.high, bar.low, bar.close].every(Number.isFinite)) return null;
    if (bar.low <= 0 || bar.high < Math.max(bar.open, bar.close) || bar.low > Math.min(bar.open, bar.close)) return null;
    return {...bar, time};
  }

  function sameBar(previous, next) {
    return previous && ["open", "high", "low", "close", "volume", "partial", "source"]
      .every(field => previous[field] === next[field]);
  }

  function barAtOrAfter(bars, time) {
    let start = 0;
    let end = bars.length;
    while (start < end) {
      const midpoint = (start + end) >>> 1;
      if (bars[midpoint].time < time) start = midpoint + 1;
      else end = midpoint;
    }
    return start;
  }

  function mergeLiveBars(rows) {
    let updated = state.bars;
    for (const row of rows) {
      const bar = parsedBar(row);
      if (!bar) continue;
      const start = barAtOrAfter(updated, bar.time);
      const previous = updated[start]?.time === bar.time ? updated[start] : null;
      if ((previous && !previous.partial && bar.partial) || sameBar(previous, bar)) continue;
      if (updated === state.bars) updated = updated.slice();
      updated.splice(start, previous ? 1 : 0, bar);
    }
    if (updated !== state.bars) state.bars = updated.length <= maxSavedBars ? updated : updated.slice(-maxSavedBars);
  }

  function mergeBars(rows, earlier) {
    const merged = new Map(state.bars.map(bar => [bar.time, bar]));
    let changed = false;
    for (const row of rows) {
      const bar = parsedBar(row);
      if (!bar) continue;
      const previous = merged.get(bar.time);
      if (previous && earlier) continue;
      if (previous && !previous.partial && bar.partial) continue;
      if (sameBar(previous, bar)) continue;
      merged.set(bar.time, bar);
      changed = true;
    }
    if (changed) state.bars = [...merged.values()].sort((first, second) => first.time - second.time).slice(-maxSavedBars);
  }

  async function refresh() {
    if (!state.source || !visible() || state.request) return;
    if (state.earlier) {
      await loadBars("earlier");
      return;
    }
    const due = historyRefresh - (Date.now() - state.lastHistory);
    const history = state.lastHistory === 0 || due <= 0;
    if (!history && !state.source.active) return;
    const closeAt = nextAlertClose();
    if (!history && Number.isSafeInteger(state.source.tradeCursor) && Number.isSafeInteger(state.tradeCursor)
        && state.tradeCursor >= state.source.tradeCursor && (closeAt === null || Date.now() < closeAt)) {
      schedule(closeAt === null ? due : Math.min(due, closeAt - Date.now()));
      return;
    }
    await loadBars(history ? "history" : "live");
  }

  function nextAlertClose() {
    return state.forming && state.source?.active && window.nqChartAlerts?.watchesClose?.(state.interval)
      ? state.forming.close_at + 125 : null;
  }

  function sameForming(first, second) {
    return first?.at === second?.at && first?.close_at === second?.close_at
      && first?.fresh_until === second?.fresh_until;
  }

  function parsedForming(forming) {
    if (!forming) return null;
    const at = Date.parse(forming.at);
    const closeAt = Date.parse(forming.close_at);
    const freshUntil = Date.parse(forming.fresh_until);
    return [at, closeAt, freshUntil].every(Number.isFinite)
      ? {at, close_at: closeAt, fresh_until: freshUntil} : null;
  }

  function applyChartDelta(payload) {
    const source = state.source;
    if (!payload || !source?.active || !state.lastHistory || !visible() || payload.contract !== source.contract
        || (source.connectionRevision != null && payload.revision !== source.connectionRevision)
        || payload.stream_segment !== source.segment || payload.interval !== state.interval
        || !Number.isSafeInteger(payload.trade_cursor) || payload.trade_cursor <= state.tradeCursor
        || !Array.isArray(payload.bars)) return false;
    const previousBars = state.bars;
    const previousForming = state.forming;
    mergeLiveBars(payload.bars);
    state.forming = parsedForming(payload.forming);
    state.tradeCursor = payload.trade_cursor;
    const recovered = state.status === "unavailable" && payload.status === "ready" && state.bars.length > 0;
    if (recovered) {
      state.status = "ready";
      state.message = "";
    }
    window.nqChartAlerts?.barsUpdated?.({contract: source.contract, interval: state.interval,
      streamStatus: payload.stream_status || state.streamStatus, bars: state.bars, liveBar: state.forming,
      findBar: time => barAtOrAfter(state.bars, time)});
    if (recovered || state.bars !== previousBars || !sameForming(previousForming, state.forming)) redraw();
    return true;
  }

  async function loadBars(kind) {
    if (!state.source || !visible() || state.request) return;
    const {contract, identity} = state.source;
    const query = new URLSearchParams({interval: state.interval});
    const earlier = kind === "earlier";
    if (earlier) query.set("before", state.earlier);
    if (kind === "live") {
      query.set("live", "1");
      if (Number.isSafeInteger(state.tradeCursor) && state.bars.length) {
        query.set("after", String(state.tradeCursor));
        query.set("tail", state.bars.at(-1).at);
      }
    }
    const controller = new AbortController();
    const job = {controller};
    state.request = job;
    const timeout = window.setTimeout(() => controller.abort(), 9000);
    let waitForPage = false;
    let delay = state.source.active ? 1000 : historyRefresh;
    let instrumentChanged = false;
    const before = {...state};
    try {
      const response = await fetch("/api/market/bars?" + query, {
        cache: "no-store", headers: {"Accept": "application/json", "X-NQ-CSRF": csrf},
        signal: controller.signal,
      });
      if (state.request !== job || state.source?.identity !== identity) return;
      const payload = await response.json();
      if (state.request !== job || state.source?.identity !== identity) return;
      if (!response.ok) throw new Error(payload.error || emptyMessages.unavailable);
      if (payload.contract && payload.contract !== contract) return;
      if (payload.interval && payload.interval !== state.interval) return;
      if (payload.revision != null && state.source.connectionRevision != null
          && payload.revision !== state.source.connectionRevision) return;
      if (payload.stream_segment != null && state.source.segment != null
          && payload.stream_segment !== state.source.segment) return;
      instrumentChanged = updateInstrument(payload);
      if (payload.revision !== null && payload.revision !== undefined) {
        const revision = state.revision;
        state.revision = payload.revision;
        if (revision !== null && revision !== state.revision) {
          state.orders = null;
          timeframeCache.clear();
          resetData();
          schedule();
          redraw();
          return;
        }
      }
      const older = !earlier && Number.isSafeInteger(payload.trade_cursor) && payload.trade_cursor < state.tradeCursor;
      if (older && kind === "live") return;
      if (!older && payload.stream_status) state.streamStatus = payload.stream_status;
      if (!older && !earlier) state.forming = parsedForming(payload.forming);
      const status = payload.status || "unavailable";
      if (status === "loading") {
        if (!state.bars.length) state.status = "loading";
        delay = 200;
        waitForPage = earlier;
        return;
      }
      if (status !== "ready" && status !== "empty") {
        state.message = payload.message || emptyMessages[status] || emptyMessages.unavailable;
        state.status = status;
        delay = status === "disconnected" ? 3000 : 5000;
        return;
      }
      state.backdrop = null;
      if (earlier && status === "empty") {
        state.message = "No earlier bars returned.";
      } else if (kind !== "live" || payload.bars?.length || !state.bars.length) {
        state.status = status;
        state.message = payload.message || "";
      }
      if (Array.isArray(payload.bars)) {
        if (kind === "live") mergeLiveBars(payload.bars);
        else mergeBars(older ? payload.bars.filter(bar => !bar.partial && bar.source === "history")
          : payload.bars, earlier);
      }
      if (!older && !earlier) window.nqChartAlerts?.barsUpdated?.({contract, interval: state.interval,
        streamStatus: state.streamStatus, bars: state.bars, liveBar: state.forming,
        findBar: time => barAtOrAfter(state.bars, time)});
      if (!older && !earlier && Number.isSafeInteger(payload.trade_cursor)) state.tradeCursor = payload.trade_cursor;
      if (kind === "history") {
        if (state.more === null) state.more = payload.has_more === true;
        state.lastHistory = Date.now();
      }
      if (earlier) {
        state.more = payload.has_more === true && state.bars.length < maxSavedBars;
      }
    } catch (error) {
      if (state.request !== job) return;
      state.status = "unavailable";
      state.message = error.name === "AbortError" ? "The chart request timed out." : (error.message || emptyMessages.unavailable);
      delay = 5000;
    } finally {
      window.clearTimeout(timeout);
      if (state.request === job) {
        state.request = null;
        if (!waitForPage) state.earlier = null;
        if (delay === 1000 && Number.isSafeInteger(state.source?.tradeCursor) && Number.isSafeInteger(state.tradeCursor)) {
          delay = state.source.tradeCursor > state.tradeCursor ? 0
            : Math.max(0, historyRefresh - (Date.now() - state.lastHistory));
        }
        const closeAt = nextAlertClose();
        if (closeAt !== null) delay = Math.min(delay, Math.max(100, closeAt - Date.now()));
        if (state.source?.active || state.lastHistory === 0 || state.earlier) schedule(delay);
        if (instrumentChanged || state.bars !== before.bars || state.status !== before.status
            || state.streamStatus !== before.streamStatus || state.message !== before.message
            || state.more !== before.more || state.earlier !== before.earlier
            || !sameForming(before.forming, state.forming)) redraw();
      }
    }
  }

  function anchorAt(index) {
    const bar = clamp(Math.floor(index), 0, state.bars.length - 1);
    return {time: state.bars[bar].time, offset: index - bar};
  }

  function anchoredStart(anchor) {
    return Math.min(state.bars.length - 1, barAtOrAfter(state.bars, anchor.time)) + anchor.offset;
  }

  function boundStart(start, count) {
    const padding = count * 0.45;
    return clamp(start, -padding, state.bars.length - count + padding);
  }

  function view() {
    const count = Math.min(state.bars.length, state.count);
    const latest = state.bars.length - count;
    const start = state.anchor ? boundStart(anchoredStart(state.anchor), count) : latest;
    const first = Math.max(0, Math.floor(start));
    const end = Math.min(state.bars.length, Math.ceil(start + count));
    return {start, first, end, count};
  }

  function setView(start, count, followLatest = false) {
    state.count = clamp(count, 1, state.bars.length);
    state.anchor = followLatest ? null : anchorAt(boundStart(start, state.count));
    state.focus = null;
    redraw();
  }

  function zoom(factor, anchor) {
    const {start, count} = view();
    zoomTime(start, count, factor, anchor, !state.anchor && anchor === 1);
  }

  function zoomTime(start, count, factor, anchor, followLatest = false) {
    const amount = clamp(Math.round(count * factor), Math.min(6, state.bars.length), state.bars.length);
    setView(start + (count - amount) * anchor, amount, followLatest);
  }

  function shiftPrices(range, shift) {
    state.priceRange = {...range, low: range.low + shift, high: range.high + shift};
  }

  function zoomPrice(range, factor, fraction) {
    const span = range.high - range.low;
    const anchor = range.high - fraction * span;
    const next = clamp(span * factor, priceUnit() * 4, 100_000_000);
    state.priceRange = {...range, high: anchor + next * fraction, low: anchor - next * (1 - fraction)};
    state.focus = null;
    redraw();
  }

  function setLatest() {
    state.anchor = null;
    state.priceRange = null;
    state.focus = null;
    redraw();
  }

  function resetChartView() {
    state.count = baseView;
    state.lockedTime = null;
    setLatest();
    canvas.focus({preventScroll: true});
  }

  function setPicking(value) {
    if (chartOnly) return;
    if (value && drawings?.active()) drawings.reset();
    if (value) clearLineSelection();
    state.picking = value;
    state.pickMessage = "";
    el("pick").setAttribute("aria-pressed", String(value));
    canvas.classList.toggle("picking-price", value);
    if (value) canvas.focus();
    redraw();
  }

  function redraw(updateChrome = true) {
    if (updateChrome !== false) chromeDirty = true;
    if (state.frame !== null || !visible()) return;
    state.frame = window.requestAnimationFrame(() => {
      state.frame = null;
      const update = chromeDirty;
      chromeDirty = false;
      render(update);
    });
  }

  function invalidateBase() {
    baseFrame = null;
    redraw();
  }

  function scaleText() {
    return (window.nqAppearance?.fontSize(100) ?? 100) / 100;
  }

  function validAverageSize(size) {
    return Number.isInteger(size) && size >= 2 && size <= 500;
  }

  function averageSize(name, fallback) {
    const size = Number(el(name + "-size").value);
    return validAverageSize(size) ? size : fallback;
  }

  function movingAverages({first, end}) {
    return averageSettings.map(({name, color, fallback}) => {
      const size = averageSize(name, fallback);
      const enabled = el(name + "-enable").checked;
      const {width = 1.3, dash = "solid"} = averageStyles[name] || {};
      const values = [];
      if (enabled) {
        let sum = 0;
        const start = Math.max(0, first + 1 - size);
        for (let index = start; index < end; index++) {
          sum += state.bars[index].close;
          if (index - size >= start) sum -= state.bars[index - size].close;
          if (index >= first) values.push(index - start + 1 >= size ? sum / size : null);
        }
      }
      return {name, color: palette[color], size, enabled, values, width, dash};
    });
  }

  function averageTarget(setting) {
    const {name, fallback, color} = setting;
    const enable = el(name + "-enable");
    if (!enable.checked) return null;
    const length = averageSize(name, fallback);
    const id = "sma:" + name + ":" + length;
    const {note = "", width = 1.3, dash = "solid"} = averageStyles[name] || {};
    const current = () => enable.checked && averageSize(name, fallback) === length;
    return {id, alertId: id, label: "SMA " + length, kind: "sma", note, width, dash,
      color: colorOverrides[color] || null, defaultColor: defaultPalette[color],
      get: () => current() ? averageTarget(setting) : null,
      update(patch) {
        if (!current()) return;
        const style = cleanLineStyle({...averageStyles[name], ...patch});
        if (JSON.stringify(style) !== JSON.stringify(averageStyles[name] || {})) {
          averageStyles = {...averageStyles, [name]: style};
          try { localStorage.setItem(studyLineSettings, JSON.stringify(averageStyles)); } catch { /* This window still has the style. */ }
          invalidateBase();
        }
        if (validColor(patch.color) && colorOverrides[color] !== patch.color) {
          colorOverrides[color] = patch.color;
          applyColors();
          storeColors();
        }
      },
      resetColor() {
        if (!current() || !colorOverrides[color]) return;
        delete colorOverrides[color];
        applyColors();
        storeColors();
      },
      remove() {
        if (!current()) return;
        enable.checked = false;
        storeSettings();
        invalidateBase();
      },
    };
  }

  function alertLines() {
    const averages = averageSettings.flatMap(({name, fallback}) => {
      const size = averageSize(name, fallback);
      return el(name + "-enable").checked ? [{id: "sma:" + name + ":" + size, label: "SMA " + size, timeframe: true}] : [];
    });
    return [...(drawings?.alertLines?.() || []).map(line => ({...line, timeframe: Boolean(line.b)})), ...averages,
      ...(window.nqChartIndicators?.alertLines?.() || [])];
  }

  function alertLevel(id, time, candleIndex) {
    if (id.startsWith("[")) {
      const line = drawings?.alertLine?.(id);
      if (!line || (line.start != null && time < line.start)) return null;
      if (!line.b) return line.a.price;
      if (!state.bars.length || time < line.a.time || (time > line.b.time && !line.extend)) return null;
      const {xAtTime} = timeCoordinates(index => index, 1);
      const start = xAtTime(line.a.time);
      const end = xAtTime(line.b.time);
      return end === start ? null : line.a.price + (line.b.price - line.a.price) * (xAtTime(time) - start) / (end - start);
    }
    if (!state.bars.length) return null;
    const insertion = candleIndex ?? barAtOrAfter(state.bars, time);
    const index = state.bars[insertion]?.time === time ? insertion : insertion - 1;
    if (index < 0) return null;
    if (id.startsWith("pine:")) {
      return window.nqChartIndicators?.alertLevel?.(id, state.bars, state.interval, index);
    }
    const [, name, requested] = id.split(":");
    const average = averageSettings.find(item => item.name === name);
    if (!average || !el(name + "-enable").checked) return null;
    const size = averageSize(name, average.fallback);
    if (String(size) !== requested || index < size - 1) return null;
    let total = 0;
    for (let at = index - size + 1; at <= index; at++) total += state.bars[at].close;
    return total / size;
  }

  function scale(rows, style, averages, overlays, {first, end}) {
    let low = Infinity;
    let high = -Infinity;
    let volume = 0;
    for (const bar of rows) {
      low = Math.min(low, style === "line" ? bar.close : bar.low);
      high = Math.max(high, style === "line" ? bar.close : bar.high);
      volume = Math.max(volume, bar.volume || 0);
    }
    for (const average of averages) for (const value of average.values) {
      if (value === null) continue;
      low = Math.min(low, value);
      high = Math.max(high, value);
    }
    for (const overlay of overlays) {
      if (overlay.kind === "shape") continue;
      for (let index = first; index < end; index++) {
        const value = overlay.values[index];
        if (!Number.isFinite(value)) continue;
        low = Math.min(low, value);
        high = Math.max(high, value);
      }
    }
    const pad = Math.max((high - low) * 0.12, priceUnit() * 4);
    return {low: low - pad, high: high + pad, volume};
  }

  function timeCoordinates(x, spacing) {
    const bars = state.bars;
    const last = bars.length - 1;
    const {unit, size} = intervalParts(state.interval);
    const step = size * {s: 1000, m: 60_000, h: 3_600_000, d: 86_400_000, w: 604_800_000, mo: 2_592_000_000}[unit];

    function timeAtX(px) {
      const index = (px - x(0)) / spacing;
      if (index <= 0) return bars[0].time + step * index;
      if (index >= last) return bars[last].time + step * (index - last);
      const before = bars[Math.floor(index)].time;
      const after = bars[Math.floor(index) + 1].time;
      return before + (after - before) * (index % 1);
    }

    function xAtTime(time) {
      if (time <= bars[0].time) return x((time - bars[0].time) / step);
      if (time >= bars[last].time) return x(last + (time - bars[last].time) / step);
      let low = 0;
      let high = last;
      while (high - low > 1) {
        const mid = (low + high) >> 1;
        if (bars[mid].time <= time) low = mid;
        else high = mid;
      }
      return x(low + (time - bars[low].time) / (bars[high].time - bars[low].time));
    }

    return {timeAtX, xAtTime};
  }

  function axisInsets(width, textScale) {
    return {
      right: Math.min(width * .45, ((width < 400 ? 73 : 85) + (prices.digits(priceUnit()) - 2) * 7) * textScale),
      bottom: 28 * textScale,
    };
  }

  function setPlotInsets(right, bottom) {
    if (right !== plotRightInset) {
      plotRightInset = right;
      chart.style.setProperty("--chart-plot-right-inset", right + "px");
    }
    if (bottom !== plotBottomInset) {
      plotBottomInset = bottom;
      chart.style.setProperty("--chart-plot-bottom-inset", bottom + "px");
    }
  }

  function buildLayout(width, height, currentView, rangeLock, textScale) {
    const rows = state.bars.slice(currentView.first, currentView.end);
    const style = el("style").value;
    const averages = movingAverages(currentView);
    const overlays = window.nqChartIndicators?.overlays(state.bars, state.interval) || [];
    const range = rangeLock || scale(rows, style, averages, overlays, currentView);
    const left = 12;
    const insets = axisInsets(width, textScale);
    setPlotInsets(insets.right, insets.bottom);
    const right = width - insets.right;
    const top = 12;
    const bottom = height - insets.bottom;
    const plotsVolume = el("volume").checked;
    const volumeHeight = plotsVolume ? Math.min(74, Math.round(height * 0.19)) : 0;
    const priceBottom = bottom - (plotsVolume ? volumeHeight + 8 : 0);
    const spacing = (right - left) / currentView.count;
    const x = index => left + (currentView.first + index - currentView.start + 0.5) * spacing;
    const indexAt = px => Math.floor((px - left) / spacing + currentView.start) - currentView.first;
    const y = value => top + (range.high - value) / (range.high - range.low) * (priceBottom - top);
    const pickPrice = py => range.high - (py - top) / (priceBottom - top) * (range.high - range.low);
    const drawingCoordinates = timeCoordinates(index => x(index - currentView.first), spacing);
    return {...currentView, ...drawingCoordinates, rows, style, range, averages, overlays, textScale,
      left, right, top, bottom, priceBottom, volumeHeight, spacing, x, y, indexAt, pickPrice};
  }

  function line(x1, y1, x2, y2, color, dash = [], layer = context) {
    layer.beginPath();
    layer.strokeStyle = color;
    if (dash.length) layer.setLineDash(dash);
    layer.moveTo(x1, y1);
    layer.lineTo(x2, y2);
    layer.stroke();
    if (dash.length) layer.setLineDash([]);
  }

  function tickStep(span) {
    const average = span / 7;
    const base = 10 ** Math.floor(Math.log10(average));
    const step = [1, 2, 2.5, 5, 10].find(unit => unit * base >= average) * base;
    const tick = priceUnit();
    return Math.max(tick, Math.round(step / tick) * tick);
  }

  function drawAxes(layout, context) {
    const {left, right, top, bottom, priceBottom, x, y, rows, range} = layout;
    const step = tickStep(range.high - range.low);
    context.font = `${11 * layout.textScale}px ${mono}`;
    context.textAlign = "left";
    context.textBaseline = "middle";
    context.fillStyle = palette.axis;
    for (let level = Math.ceil(range.low / step) * step; level < range.high; level += step) {
      const py = y(level);
      line(left, py, right, py, palette.grid, [], context);
      context.fillText(price(level), right + 8, py);
    }
    const xCount = Math.max(2, Math.floor((right - left) / 96));
    const stride = Math.max(1, Math.ceil(rows.length / xCount));
    context.textAlign = "center";
    for (let index = 0; index < rows.length; index += stride) {
      const px = x(index);
      if (px < left + 20 || px > right - 20) continue;
      line(px, top, px, bottom, palette.grid, [], context);
      const bar = rows[index];
      const beginsDay = index === 0 || shortDate.format(rows[index - stride].time) !== shortDate.format(bar.time);
      context.fillText((beginsDay ? shortDate : shortTime).format(bar.time), px, bottom + 14 * layout.textScale);
    }
    line(right, top, right, bottom, palette.grid, [], context);
    line(left, bottom, right, bottom, palette.grid, [], context);
    if (layout.volumeHeight) {
      line(left, priceBottom + 5, right, priceBottom + 5, palette.grid, [], context);
      context.textAlign = "left";
      context.fillText("VOL", right + 8, priceBottom + 20);
    }
  }

  function withPlotClip(layout, draw, top = layout.top, bottom = layout.priceBottom, layer = context) {
    const {left, right} = layout;
    layer.save();
    layer.beginPath();
    layer.rect(left, top, right - left, bottom - top);
    layer.clip();
    draw();
    layer.restore();
  }

  function drawSeparatedWicks({rows, x, y}, context) {
    for (const rising of [true, false]) {
      context.beginPath();
      context.strokeStyle = rising ? palette.wickUp : palette.wickDown;
      rows.forEach((bar, index) => {
        if ((bar.close >= bar.open) !== rising) return;
        const px = x(index);
        context.moveTo(px, y(bar.high));
        context.lineTo(px, y(bar.low));
      });
      context.stroke();
    }
  }

  function drawSeries(layout, context) {
    const {rows, style, x, y, spacing, bottom, volumeHeight, range} = layout;
    const halfWidth = Math.max(.5, Math.min(7, spacing * 0.31));
    if (volumeHeight && range.volume > 0) withPlotClip(layout, () => {
      rows.forEach((bar, index) => {
        if (!Number.isFinite(bar.volume) || bar.volume <= 0) return;
        const volume = clamp(bar.volume / range.volume * volumeHeight, 1, volumeHeight);
        context.fillStyle = bar.close >= bar.open ? palette.volumeUp : palette.volumeDown;
        context.fillRect(x(index) - halfWidth, bottom - volume, halfWidth * 2, volume);
      });
    }, bottom - volumeHeight, bottom, context);
    withPlotClip(layout, () => {
      context.lineWidth = 1;
      // At wide spacing no candle body overlaps a neighboring wick.
      const separatedWicks = style === "candles" && spacing >= 2;
      if (separatedWicks) drawSeparatedWicks(layout, context);
      rows.forEach((bar, index) => {
        const px = x(index);
        if (style === "line") return;
        const up = bar.close >= bar.open;
        const open = y(bar.open);
        const close = y(bar.close);
        if (style === "ohlc") {
          const color = up ? palette.barUp : palette.barDown;
          line(px, y(bar.high), px, y(bar.low), color, [], context);
          line(px - halfWidth, open, px, open, color, [], context);
          line(px, close, px + halfWidth, close, color, [], context);
        } else {
          if (!separatedWicks) line(px, y(bar.high), px, y(bar.low), up ? palette.wickUp : palette.wickDown, [], context);
          const bodyTop = Math.min(open, close);
          const bodyHeight = Math.max(1, Math.abs(open - close));
          context.fillStyle = up ? palette.candleUp : palette.candleDown;
          context.fillRect(px - halfWidth, bodyTop, halfWidth * 2, bodyHeight);
          context.strokeStyle = up ? palette.borderUp : palette.borderDown;
          context.strokeRect(px - halfWidth, bodyTop, halfWidth * 2, bodyHeight);
        }
      });
      if (style !== "line") return;
      context.strokeStyle = palette.priceLine;
      context.lineWidth = 1.65;
      context.beginPath();
      rows.forEach((bar, index) => {
        if (index === 0) context.moveTo(x(index), y(bar.close));
        else context.lineTo(x(index), y(bar.close));
      });
      context.stroke();
      const last = rows.at(-1);
      context.fillStyle = palette.priceLine;
      context.beginPath();
      context.arc(x(rows.length - 1), y(last.close), 2.2, 0, Math.PI * 2);
      context.fill();
    }, layout.top, layout.priceBottom, context);
  }

  function drawTag(label, px, py, hue, align = "left", maxWidth = Infinity, countdown = "", textScale = 1) {
    context.font = `${11 * textScale}px ${mono}`;
    const textWidth = context.measureText(label).width;
    const timerWidth = countdown ? context.measureText(countdown).width : 0;
    const width = Math.min(maxWidth, Math.max(textWidth, timerWidth) + 10);
    const left = align === "right" ? px - width : px;
    const top = py - 8 * textScale;
    const height = (countdown ? 31 : 16) * textScale;
    context.fillStyle = palette.label;
    context.fillRect(left, top, width, height);
    context.strokeStyle = hue;
    context.strokeRect(left + 0.5, top + 0.5, width - 1, height - 1);
    context.fillStyle = hue;
    context.textAlign = "left";
    context.textBaseline = "middle";
    context.fillText(label, left + 5, py, width - 10);
    if (countdown) {
      context.font = `${10 * textScale}px ${mono}`;
      context.fillText(countdown, left + 5, py + 14 * textScale, width - 10);
    }
    return {left, right: left + width, top, bottom: top + height};
  }

  function formatCountdown(seconds) {
    const pad = value => String(value).padStart(2, "0");
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor(seconds / 3600) % 24;
    const minutes = pad(Math.floor(seconds / 60) % 60);
    if (days) return `${days}d ${pad(hours)}:${minutes}`;
    const clock = `${minutes}:${pad(seconds % 60)}`;
    return hours ? `${pad(hours)}:${clock}` : clock;
  }

  function clearCountdown() {
    if (state.countdownTimer === null) return;
    window.clearTimeout(state.countdownTimer);
    state.countdownTimer = null;
    state.countdownAt = 0;
  }

  function candleCountdown(last) {
    const {forming, source, streamStatus, status} = state;
    if (!last?.partial || !forming || !source?.active || streamStatus !== "live" || status !== "ready" ||
        ["stale", "paused", "unavailable", "reconnecting"].includes(source.status) ||
        forming.at !== last.time) return "";
    const now = Date.now();
    const remaining = forming.close_at - now;
    const freshFor = forming.fresh_until - now;
    if (!(remaining > 0 && freshFor > 0)) return "";
    const delay = Math.min(remaining % 1000 || 1000, freshFor);
    const nextUpdate = now + delay;
    if (state.countdownAt !== nextUpdate) {
      clearCountdown();
      state.countdownAt = nextUpdate;
      state.countdownTimer = window.setTimeout(function countdownTick() {
        state.countdownTimer = null;
        state.countdownAt = 0;
        redraw(false);
      }, delay);
    }
    return formatCountdown(Math.ceil(remaining / 1000));
  }

  function drawAverages(layout, context) {
    withPlotClip(layout, () => {
      for (const average of layout.averages) {
        if (!average.enabled) continue;
        context.beginPath();
        context.strokeStyle = average.color;
        context.lineWidth = average.width;
        context.setLineDash(overlayDashes[average.dash] || []);
        let begun = false;
        average.values.forEach((value, index) => {
          if (value === null) return;
          const {x, y} = layout;
          if (begun) context.lineTo(x(index), y(value));
          else {
            context.moveTo(x(index), y(value));
            begun = true;
          }
        });
        if (begun) context.stroke();
      }
    }, layout.top, layout.priceBottom, context);
  }

  function setAverageReadouts(averages, index) {
    for (const average of averages) {
      el(average.name + "-value").hidden = !average.enabled;
      setText(average.name + "-label", "SMA " + average.size);
      setText(average.name + "-reading", price(average.values[index]));
    }
  }

  function drawOverlays(layout, context) {
    withPlotClip(layout, () => {
      for (const plot of layout.overlays) {
        if (plot.kind === "shape") {
          window.nqChartIndicators?.paintMarkers?.(context, layout, plot);
          continue;
        }
        const {values, color, width, opacity, dash} = plot;
        context.beginPath();
        context.strokeStyle = color;
        context.lineWidth = width;
        context.globalAlpha = opacity ?? 1;
        context.setLineDash(overlayDashes[dash] || []);
        let begun = false;
        for (let index = layout.first; index < layout.end; index++) {
          const value = values[index];
          if (!Number.isFinite(value)) {
            begun = false;
            continue;
          }
          const px = layout.x(index - layout.first);
          const py = layout.y(value);
          if (begun) context.lineTo(px, py);
          else context.moveTo(px, py);
          begun = true;
        }
        context.stroke();
      }
    }, layout.top, layout.priceBottom, context);
  }

  function drawIndicatorPanes(layout = null, inspection = null) {
    const holdScale = state.priceRange !== null;
    if (!layout) {
      paneLayout = null;
    } else if (paneLayout?.source !== layout || paneLayout.layout.holdScale !== holdScale) {
      paneLayout = {source: layout, layout: {...layout, x: index => layout.x(index - layout.first), holdScale}};
    }
    const focus = inspection?.index !== null && inspection?.index !== undefined
      ? {...inspection, index: inspection.index + layout.first}
      : null;
    window.nqChartIndicators?.showPanes(state.bars, paneLayout?.layout ?? null, focus, palette, state.interval);
  }

  function drawFills(layout) {
    const account = state.orders;
    if (state.marksHidden || !account?.fills?.length || account.contract_id !== state.source?.contract) return;
    withPlotClip(layout, () => {
      for (const fill of account.fills) {
        const time = Date.parse(fill.timestamp);
        if (!Number.isFinite(time) || !Number.isFinite(fill.price) || !["buy", "sell"].includes(fill.side)) continue;
        const x = layout.xAtTime(time);
        const y = layout.y(fill.price);
        if (x < layout.left || x > layout.right || y < layout.top || y > layout.priceBottom) continue;
        const sign = fill.side === "buy" ? 1 : -1;
        context.fillStyle = palette[fill.side];
        context.beginPath();
        context.moveTo(x, y - sign * 5);
        context.lineTo(x + 4, y + sign * 3);
        context.lineTo(x - 4, y + sign * 3);
        context.fill();
      }
    });
  }

  function drawLevels(layout) {
    const {left, right, top, priceBottom, y, range, textScale} = layout;
    const chartRows = chartOrders?.levels({orders: state.orders, contract: state.source?.contract});
    const labels = chartRows ? [...chartRows] : [];
    state.levelHits = [];
    if (!chartRows && state.orders?.contract_id === state.source?.contract) {
      for (const working of state.orders.orders || []) {
        if (!Number.isFinite(working.price)) continue;
        const kind = (working.kind || "order").replaceAll("_", " ");
        const side = working.side === "sell" ? "Sell" : "Buy";
        labels.push({value: working.price, label: side + " " + kind, color: palette[side.toLowerCase()], dash: [5, 4], edge: true});
      }
      for (const position of state.orders.positions || []) {
        if (!Number.isFinite(position.price)) continue;
        labels.push({value: position.price, label: window.nqPositionPnl?.label(position) || "Position avg",
          color: palette.position, dash: [3, 3]});
      }
    }
    const last = state.bars.at(-1);
    let countdown = "";
    let countdownTag;
    if (layout.end === state.bars.length) {
      labels.push({value: last.close, label: null, color: palette.recent, dash: [2, 4]});
      if (last.close >= range.low && last.close <= range.high) countdown = candleCountdown(last);
    }
    if (!countdown) clearCountdown();
    const occupied = [];
    const cancelMarks = [];
    const labelSpacing = 19 * textScale;
    const labelOffsets = [0];
    for (let offset = labelSpacing; offset < priceBottom - top; offset += labelSpacing) labelOffsets.push(offset, -offset);
    labels.sort((a, b) => Number(Boolean(b.cancel)) - Number(Boolean(a.cancel)));
    for (const level of labels) {
      if (!Number.isFinite(level.value)) continue;
      const outside = level.value > range.high || level.value < range.low;
      if (outside && !level.edge && !level.cancel) continue;
      const py = clamp(y(level.value), top + (outside ? 1 : 0), priceBottom - (outside ? 1 : 0));
      const color = palette[level.color] || level.color || palette.recent;
      line(left, py, outside ? Math.min(right, left + 32) : right, py, color, level.dash);
      const tagMin = top + 9 * textScale;
      const tagMax = priceBottom - 9 * textScale;
      let tagHeight = clamp(py, tagMin, tagMax);
      if (level.label) {
        const offset = labelOffsets.find(offset => {
          const candidate = clamp(py + offset, tagMin, tagMax);
          return occupied.every(other => Math.abs(other - candidate) >= 18 * textScale);
        });
        if (offset === undefined) continue;
        tagHeight = clamp(py + offset, tagMin, tagMax);
      }
      if (level.label && Math.abs(tagHeight - py) > 3) line(left + 4, py, left + 4, tagHeight, color);
      const prefix = level.target && !outside ? "↕ " : "";
      const edge = outside ? (level.value > range.high ? " · above view" : " · below view") : "";
      const amount = level.amount ? " · " + level.amount : "";
      const labelWidth = level.cancel ? Math.max(30, right - left - 25) : Infinity;
      const showCountdown = level.label ? "" : countdown;
      const labelY = showCountdown ? clamp(tagHeight, top + 9 * textScale, priceBottom - 23 * textScale) : tagHeight;
      const width = level.label ? labelWidth : canvas.clientWidth - right - 3;
      const hit = drawTag(level.label ? prefix + level.label + " " + price(level.value) + amount + edge : price(level.value),
        level.label ? left + 4 : right + 2, labelY, color, "left", width, showCountdown, textScale);
      if (showCountdown) countdownTag = hit;
      if (level.label) occupied.push(tagHeight);
      if (level.target && !outside) state.levelHits.push({
        ...hit, target: level.target, value: level.value, lineY: py, plotLeft: left, plotRight: right,
      });
      if (level.cancel && hit.right + 21 <= right) {
        cancelMarks.push({target: level.cancel, label: level.label, x: hit.right + 3, y: tagHeight});
      }
    }
    chartOrders?.renderCancels?.(cancelControls, cancelMarks);
    setText("candle-countdown", countdown ? "Current candle closes in " + countdown : "");
    return countdownTag;
  }

  function inspected(layout) {
    const {focus} = state;
    if (state.lockedTime !== null) {
      const px = layout.xAtTime(state.lockedTime);
      if (px < layout.left || px > layout.right) return {bar: layout.rows.at(-1), index: null, px: null, py: null};
      const index = layout.indexAt(px);
      const bar = layout.rows[index];
      return {bar: bar || layout.rows.at(-1), index: bar ? index : null, px,
        py: focus?.y >= layout.top && focus.y <= layout.priceBottom ? focus.y : null};
    }
    if (!focus) return {bar: layout.rows.at(-1), index: null, px: null, py: null};
    if (focus.time !== undefined) {
      const index = layout.rows.findIndex(bar => bar.time === focus.time);
      if (index === -1) return {bar: layout.rows.at(-1), index: null, px: null, py: null};
      const px = layout.x(index);
      const py = layout.y(layout.rows[index].close);
      return {bar: layout.rows[index], index, px,
        py: py >= layout.top && py <= layout.priceBottom ? py : null};
    }
    const index = layout.indexAt(focus.x);
    const bar = layout.rows[index];
    return {
      bar: bar || layout.rows.at(-1), index: bar ? index : null,
      px: bar ? clamp(layout.x(index), layout.left, layout.right) : focus.x,
      py: focus.y >= layout.top && focus.y <= layout.priceBottom ? focus.y : null,
    };
  }

  function drawCrosshair(layout, inspection, countdownTag) {
    const {index, px, py, bar} = inspection;
    if (px === null) return;
    line(px, layout.top, px, layout.bottom, palette.crosshair, [4, 4]);
    if (index !== null) {
      const stamp = shortTime.format(bar.time);
      drawTag(stamp, clamp(px, layout.left + 60 * layout.textScale, layout.right), layout.bottom + 14 * layout.textScale,
        palette.crosshair, "right", Infinity, "", layout.textScale);
    }
    if (py === null) return;
    line(layout.left, py, layout.right, py, palette.crosshair, [4, 4]);
    if (countdownTag && py + 8 * layout.textScale >= countdownTag.top
        && py - 8 * layout.textScale <= countdownTag.bottom) return;
    drawTag(price(snapPrice(layout.pickPrice(py))), layout.right + 2, py, palette.crosshair, "left", Infinity, "", layout.textScale);
  }

  function renderBase(width, height, ratio, currentView) {
    const rangeLock = state.priceRange || state.drag?.range || null;
    const textScale = scaleText();
    const key = [state.bars, currentView.start, currentView.count, rangeLock, width, height,
      ratio, state.interval, priceUnit(), textScale];
    if (baseFrame && key.every((value, index) => value === baseFrame.key[index])) return baseFrame.layout;
    const layout = buildLayout(width, height, currentView, rangeLock, textScale);
    const pixelsWide = Math.round(width * ratio);
    const pixelsHigh = Math.round(height * ratio);
    if (baseCanvas.width !== pixelsWide || baseCanvas.height !== pixelsHigh) {
      baseCanvas.width = pixelsWide;
      baseCanvas.height = pixelsHigh;
    }
    baseContext.setTransform(ratio, 0, 0, ratio, 0, 0);
    baseContext.clearRect(0, 0, width, height);
    drawAxes(layout, baseContext);
    drawSeries(layout, baseContext);
    drawAverages(layout, baseContext);
    drawOverlays(layout, baseContext);
    baseFrame = {key, layout};
    return layout;
  }

  function renderControls(hasBars, currentView) {
    const waiting = !hasBars && state.status === "loading";
    const backdrop = waiting && Boolean(state.backdrop);
    el("zoom-in").disabled = !hasBars || currentView.count <= 6;
    el("zoom-out").disabled = !hasBars || currentView.count >= state.bars.length;
    el("latest").disabled = !hasBars;
    el("scale").disabled = !hasBars;
    el("scale").setAttribute("aria-pressed", String(state.priceRange === null));
    el("pick").disabled = chartOnly || !hasBars;
    el("pick").setAttribute("aria-pressed", String(state.picking));
    el("alerts-open").disabled = !state.source || !window.nqChartAlerts;
    canvas.classList.toggle("picking-price", state.picking);
    el("earlier").hidden = !hasBars || !state.more;
    el("earlier").disabled = Boolean(state.earlier);
    setText("earlier", state.earlier ? "Loading…" : "Load earlier bars");
    el("empty").hidden = hasBars;
    el("empty").classList.toggle("is-switching-timeframe", backdrop);
    canvas.setAttribute("aria-busy", String(waiting));
    baseCanvas.hidden = !hasBars && !backdrop;
  }

  function renderReadout(layout, inspection) {
    const {bar} = inspection;
    const tick = priceUnit();
    if (barReadout?.bar !== bar || barReadout.tick !== tick || barReadout.formatter !== fullDate) {
      setText("time", fullDate.format(bar.time));
      for (const field of ["open", "high", "low", "close"]) setText(field, price(bar[field]));
      setText("read-volume", Number.isFinite(bar.volume) ? integer.format(bar.volume) : "—");
      setText("bar-state", bar.partial ? "Forming bar" : "");
      barReadout = {bar, tick, formatter: fullDate};
    }
    const index = inspection.index ?? layout.rows.length - 1;
    if (averageReadout?.averages !== layout.averages || averageReadout.index !== index || averageReadout.tick !== tick) {
      setAverageReadouts(layout.averages, index);
      averageReadout = {averages: layout.averages, index, tick};
    }
  }

  function render(updateChrome) {
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!width || !height) return;
    const ratio = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
    }
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    const hasBars = state.bars.length > 0;
    const currentView = hasBars ? view() : null;
    if (updateChrome) renderControls(hasBars, currentView);
    if (!hasBars) {
      const insets = axisInsets(width, scaleText());
      setPlotInsets(insets.right, insets.bottom);
      clearCountdown();
      state.layout = null;
      barReadout = null;
      averageReadout = null;
      drawings?.hideMeasurementClose?.();
      chartOrders?.renderCancels?.(cancelControls, []);
      drawIndicatorPanes();
      const switching = state.backdrop && state.status === "loading";
      setText("empty-title", switching ? "Loading " + state.interval + " bars"
        : state.source?.symbol ? state.source.symbol + " price chart" : "Market price chart");
      setText("empty-message", switching ? "Previous view · " + state.backdrop
        : state.message || emptyMessages[state.status] || emptyMessages.loading);
      setText("time", "Waiting for market data");
      for (const field of ["open", "high", "low", "close", "read-volume"]) setText(field, "—");
      setAverageReadouts(movingAverages({first: 0, end: 0}), 0);
      setText("bar-state", "");
      setText("candle-countdown", "");
      setText("note", "");
      return;
    }
    const layout = renderBase(width, height, ratio, currentView);
    state.layout = layout;
    state.backdrop = null;
    if (drawings) withPlotClip(layout, () => drawings.paint(context, layout, palette.drawing, palette.label));
    drawFills(layout);
    const countdownTag = drawLevels(layout);
    const inspection = inspected(layout);
    drawCrosshair(layout, inspection, countdownTag);
    drawIndicatorPanes(layout, inspection);
    renderReadout(layout, inspection);
    if (updateChrome) renderNotes(layout);
  }

  function renderNotes(layout) {
    let notes = [state.source?.active ? "TopstepX bars" : "TopstepX history · feed paused"];
    if (state.streamStatus === "unavailable") notes.push("Live trade feed unavailable · chart updates from history");
    else if (state.source?.status === "stale" || state.source?.status === "reconnecting") notes.push("Waiting for a fresh stream");
    if (state.status === "unavailable") notes = [state.message || emptyMessages.unavailable, "Showing previously loaded bars"];
    else if (state.status === "empty" && state.message && !state.earlier) notes.push(state.message);
    for (const average of layout.averages) {
      if (average.enabled && state.bars.length < average.size) notes.push("SMA " + average.size + " needs more bars");
    }
    if (state.picking) notes.push("Click the price plot or press Enter to fill the ticket price");
    else if (drawings?.active()) notes.push(drawings.note());
    else if (state.pickMessage) notes.push(state.pickMessage);
    else {
      if (state.anchor && layout.end < state.bars.length) notes.push("Viewing earlier bars");
      if (state.priceRange) notes.push("Scale locked");
      if (state.lockedTime !== null) notes.push("Time cursor pinned");
      notes.push("Drag to pan · scroll or drag an axis to zoom");
      const planStatus = chartOrders?.planStatus?.(state.source?.contract);
      if (planStatus) notes.push(planStatus);
    }
    setText("note", notes.join(" · "));
    if (chartOnly) el("note").title = el("note").textContent;
  }

  function snapPrice(level) {
    return prices.snap(level, priceUnit());
  }

  function pickPrice(value) {
    if (chartOnly) return;
    const orderPrice = snapPrice(value);
    if (!Number.isFinite(orderPrice) || orderPrice <= 0) return;
    setPicking(false);
    state.pickMessage = "Ticket price " + price(orderPrice);
    setText("announce", state.pickMessage);
    document.dispatchEvent(new CustomEvent("nq:pick-order-price", {detail: {
      price: orderPrice, contract: state.source?.contract, tickSize: priceUnit(),
    }}));
    redraw();
  }

  function pointer(event) {
    const rectangle = canvas.getBoundingClientRect();
    return {x: event.clientX - rectangle.left, y: event.clientY - rectangle.top};
  }

  function pointOnPlot(layout, point) {
    return point.x >= layout.left && point.x <= layout.right && point.y >= layout.top && point.y <= layout.bottom;
  }

  function pointOnPricePlot(layout, point) {
    return pointOnPlot(layout, point) && point.y <= layout.priceBottom;
  }

  function pointOnPriceAxis(layout, point) {
    return point.x > layout.right && point.y >= layout.top && point.y <= layout.priceBottom;
  }

  function pointOnTimeAxis(layout, point) {
    return point.x >= layout.left && point.x <= layout.right && point.y >= layout.bottom;
  }

  function levelHandleAt(point) {
    return chartOrders?.hitLevel?.(state.levelHits, point) ?? null;
  }

  function clearLineSelection() {
    lineMenu?.close?.();
    selectedLine = null;
    drawings?.select?.(null);
    canvas.classList.remove("over-chart-line");
  }

  function openLineAlert(target) {
    const {source} = state;
    if (!source || !target?.alertId) return false;
    const value = source.quote?.last ?? state.bars.at(-1)?.close ?? priceUnit();
    return window.nqChartAlerts?.open?.({contract: source.contract, price: snapPrice(value),
      targetId: target.alertId, returnFocus: canvas});
  }

  function openLineMenu(target, x, y) {
    if (!target || !lineMenu) return false;
    chartMenu?.closeMenu?.();
    drawings?.select?.(target.kind === "drawing" ? target.id : null);
    selectedLine = target;
    lineMenu.open(target, x, y);
    redraw(false);
    return true;
  }

  function studyLineAt(layout, point) {
    if (!lineMenu || !pointOnPricePlot(layout, point)) return null;
    const index = layout.indexAt(point.x);
    const first = Math.max(0, index - 1);
    const end = Math.min(layout.rows.length - 1, index + 2);
    let bestDistance = Infinity;
    let selected = null;
    function test(values, offset, width, target) {
      const threshold = (5 + width / 2) ** 2;
      for (let i = first; i < end; i++) {
        const left = values[offset + i];
        const right = values[offset + i + 1];
        if (!Number.isFinite(left) || !Number.isFinite(right)) continue;
        const x = layout.x(i);
        const y = layout.y(left);
        const dx = layout.spacing;
        const dy = layout.y(right) - y;
        const fraction = clamp(((point.x - x) * dx + (point.y - y) * dy) / (dx * dx + dy * dy), 0, 1);
        const distance = (point.x - x - dx * fraction) ** 2 + (point.y - y - dy * fraction) ** 2;
        if (distance <= threshold && distance < bestDistance) {
          bestDistance = distance;
          selected = target;
        }
      }
    }
    for (const average of layout.averages) if (average.enabled) {
      test(average.values, 0, average.width, averageSettings.find(({name}) => name === average.name));
    }
    for (const plot of layout.overlays) if (plot.kind !== "shape") {
      test(plot.values, layout.first, plot.width, plot);
    }
    return selected?.name ? averageTarget(selected)
      : selected ? window.nqChartIndicators?.lineTarget?.("pine:" + selected.id) : null;
  }

  function chartLineAt(layout, point) {
    if (!lineMenu || state.picking || drawings?.active() || !pointOnPricePlot(layout, point)) return null;
    return drawings?.hitTest?.(layout, point) || studyLineAt(layout, point);
  }

  function drawingAnchor(layout, point) {
    return {time: layout.timeAtX(clamp(point.x, layout.left, layout.right)),
      price: snapPrice(layout.pickPrice(clamp(point.y, layout.top, layout.priceBottom)))};
  }

  function draggedOrderPrice(gesture, point) {
    return snapPrice(gesture.value - (point.y - gesture.point.y) * gesture.pricePerPixel);
  }

  function cancelGesture() {
    if (state.drag?.mode === "order") chartOrders?.dragCancel();
    state.drag = null;
    drawings?.cancel();
    canvas.classList.remove("is-panning", "is-level-dragging", "is-price-scaling", "is-time-scaling", "is-drawing-dragging");
  }

  function priceFraction(layout, py) {
    return (py - layout.top) / (layout.priceBottom - layout.top);
  }

  function timeFraction(layout, px) {
    return (px - layout.left) / (layout.right - layout.left);
  }

  canvas.addEventListener("wheel", event => {
    const {layout} = state;
    if (!layout || !event.deltaY || state.drag) return;
    const point = pointer(event);
    const priceAxis = pointOnPriceAxis(layout, point);
    const timeAxis = pointOnTimeAxis(layout, point);
    if (!priceAxis && !timeAxis && !pointOnPlot(layout, point)) return;
    event.preventDefault();
    clearLineSelection();
    const factor = event.deltaY > 0 ? 1.22 : 0.82;
    if (priceAxis) zoomPrice(state.priceRange || layout.range, factor, priceFraction(layout, point.y));
    else {
      if (timeAxis && !state.priceRange) shiftPrices(layout.range, 0);
      zoom(factor, timeFraction(layout, point.x));
    }
  }, {passive: false});

  canvas.addEventListener("pointerdown", event => {
    const {layout} = state;
    const point = pointer(event);
    if (event.button !== 0 || state.drag || !layout) return;
    const priceAxis = pointOnPriceAxis(layout, point);
    const timeAxis = pointOnTimeAxis(layout, point);
    if (!priceAxis && !timeAxis && !pointOnPlot(layout, point)) return;
    lineMenu?.close?.();
    const gesture = {id: event.pointerId, point, range: layout.range, moved: false};
    if (priceAxis) {
      clearLineSelection();
      state.drag = {...gesture, mode: "scale", fraction: priceFraction(layout, point.y)};
      canvas.classList.add("is-price-scaling");
    } else if (timeAxis) {
      clearLineSelection();
      state.drag = {...gesture, mode: "scale-time", fraction: timeFraction(layout, point.x),
        start: anchorAt(layout.start), count: layout.count};
      canvas.classList.add("is-time-scaling");
    } else if (drawings?.active() && pointOnPricePlot(layout, point)) {
      if (!drawings.start(drawingAnchor(layout, point), point)) return;
      state.drag = {...gesture, mode: "draw"};
    } else {
      const level = !state.picking && !drawings?.active() ? levelHandleAt(point) : null;
      const pricePerPixel = (layout.range.high - layout.range.low) / (layout.priceBottom - layout.top);
      if (level && chartOrders?.dragStart(level.target, {price: level.value})) {
        clearLineSelection();
        state.drag = {...gesture, mode: "order", value: level.value, pricePerPixel};
      } else {
        const edit = !level && !state.picking && !drawings?.active() && pointOnPricePlot(layout, point)
          ? drawings?.startMove?.(layout, point, drawingAnchor(layout, point)) : null;
        if (edit) {
          selectedLine = edit;
          state.drag = {...gesture, mode: "drawing-edit", layout, selection: edit};
        } else {
          clearLineSelection();
          const selection = !level && !state.picking && !drawings?.active() ? studyLineAt(layout, point) : null;
          state.drag = {...gesture, mode: "pan", start: anchorAt(layout.start), count: layout.count,
            spacing: layout.spacing, pricePerPixel, selection};
        }
      }
    }
    canvas.setPointerCapture(event.pointerId);
  });

  canvas.addEventListener("pointermove", event => {
    const {layout, drag} = state;
    if (!layout) return;
    const point = pointer(event);
    if (drag && drag.id === event.pointerId) {
      const dx = point.x - drag.point.x;
      const dy = point.y - drag.point.y;
      if (drag.mode === "scale") {
        if (Math.abs(dy) > 3 || drag.moved) {
          drag.moved = true;
          zoomPrice(drag.range, Math.exp(clamp(dy / 120, -15, 15)), drag.fraction);
        }
        return;
      }
      if (drag.mode === "scale-time") {
        if (Math.abs(dx) > 3 || drag.moved) {
          drag.moved = true;
          if (!state.priceRange) shiftPrices(drag.range, 0);
          zoomTime(anchoredStart(drag.start), drag.count, Math.exp(clamp(dx / 120, -15, 15)), drag.fraction);
        }
        return;
      }
      if (drag.mode === "draw") {
        drawings.move(drawingAnchor(layout, point), point);
        return;
      }
      if (drag.mode === "drawing-edit") {
        if (!drag.selection.locked && (Math.hypot(dx, dy) > 3 || drag.moved)) {
          drag.moved = true;
          canvas.classList.add("is-drawing-dragging");
          drawings.moveExisting(drawingAnchor(drag.layout, point), point);
        }
        return;
      }
      if (Math.hypot(dx, dy) > 3 || drag.moved) {
        drag.moved = true;
        if (drag.mode === "order") {
          canvas.classList.add("is-level-dragging");
          const target = draggedOrderPrice(drag, point);
          if (target > 0) chartOrders.dragMove(target);
          redraw();
          return;
        }
        canvas.classList.add("is-panning");
        shiftPrices(drag.range, dy * drag.pricePerPixel);
        setView(anchoredStart(drag.start) - dx / drag.spacing, drag.count);
        return;
      }
    }
    if (!drag && drawings?.active() && pointOnPricePlot(layout, point)) drawings.move(drawingAnchor(layout, point), point);
    const onLevel = !state.picking && !drawings?.active() && Boolean(levelHandleAt(point));
    canvas.classList.toggle("over-price-control", onLevel || pointOnPriceAxis(layout, point));
    canvas.classList.toggle("over-time-axis", pointOnTimeAxis(layout, point));
    canvas.classList.toggle("over-chart-line", !onLevel && Boolean(chartLineAt(layout, point)));
    state.focus = pointOnPlot(layout, point) ? point : null;
    redraw(false);
  });

  canvas.addEventListener("pointerup", event => {
    const {drag, layout} = state;
    if (drag?.id !== event.pointerId) return;
    const point = pointer(event);
    state.drag = null;
    if (drag.mode === "draw" && layout) drawings.finish(drawingAnchor(layout, point), point, layout);
    else if (drag.mode === "drawing-edit") {
      if (drag.moved) {
        selectedLine = drawings.finishMove(drawingAnchor(drag.layout, point), point)?.selection || null;
      } else {
        drawings.cancel();
        openLineMenu(drag.selection, event.clientX, event.clientY);
      }
    }
    else if (drag.mode === "order") {
      const target = draggedOrderPrice(drag, point);
      if (drag.moved && layout && pointOnPricePlot(layout, point) && target > 0) chartOrders.dragEnd(target);
      else chartOrders.dragCancel();
    } else if (drag.mode === "pan" && !drag.moved) {
      if (state.picking && layout && pointOnPricePlot(layout, point)) pickPrice(layout.pickPrice(point.y));
      else openLineMenu(drag.selection, event.clientX, event.clientY);
    }
    canvas.classList.remove("is-panning", "is-level-dragging", "is-price-scaling", "is-time-scaling", "is-drawing-dragging");
    redraw();
  });

  function openChartMenu(level, x, y) {
    if (state.drag || state.picking || drawings?.active() || !chartMenu?.openMenu) return false;
    clearLineSelection();
    const {layout, source} = state;
    const chartX = x - canvas.getBoundingClientRect().left;
    const selectedTime = layout.timeAtX(clamp(chartX, layout.left, layout.right));
    const quote = source?.status === "live" && Date.now() - source.quoteSeenAt < 15000 ? source.quote : null;
    return chartMenu.openMenu({
      price: snapPrice(level), x, y, contract: source?.contract, tickSize: priceUnit(), returnFocus: canvas,
      quote, chartOnly, connectionRevision: source?.connectionRevision,
      actions: {
        reset: resetChartView,
        settings() {
          const view = el("view-menu");
          view.open = true;
          view.querySelector("summary")?.focus({preventScroll: true});
        },
        cursorLocked: state.lockedTime !== null,
        toggleCursorLock() {
          state.lockedTime = state.lockedTime === null ? selectedTime : null;
          redraw();
        },
        marksHidden: state.marksHidden,
        toggleMarks() {
          state.marksHidden = !state.marksHidden;
          redraw();
        },
        manageObjects,
        alert: source && window.nqChartAlerts ? (price) => {
          if (source.identity !== state.source?.identity) return;
          window.nqChartAlerts.open({contract: source.contract, price, returnFocus: canvas});
        } : null,
      },
    });
  }

  el("alerts-open").addEventListener("click", () => {
    if (!state.source) return;
    const value = state.source.quote?.last ?? state.bars.at(-1)?.close ?? priceUnit();
    window.nqChartAlerts?.open?.({contract: state.source.contract, price: snapPrice(value), returnFocus: el("alerts-open")});
  });

  canvas.addEventListener("contextmenu", event => {
    const {layout} = state;
    const point = pointer(event);
    if (state.drag || !layout || !pointOnPricePlot(layout, point)) return;
    const line = levelHandleAt(point) ? null : chartLineAt(layout, point);
    if (openLineMenu(line, event.clientX, event.clientY) || openChartMenu(layout.pickPrice(point.y), event.clientX, event.clientY)) {
      event.preventDefault();
    }
  });

  canvas.addEventListener("pointercancel", () => {
    cancelGesture();
    state.focus = null;
    redraw();
  });

  canvas.addEventListener("lostpointercapture", () => {
    if (!state.drag) return;
    cancelGesture();
    redraw();
  });

  canvas.addEventListener("pointerleave", () => {
    if (!state.drag) state.focus = null;
    canvas.classList.remove("over-price-control", "over-time-axis", "over-chart-line");
    redraw(false);
  });

  canvas.addEventListener("keydown", event => {
    if (event.defaultPrevented) return;
    const {layout} = state;
    if (!layout) return;
    if (event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
      const cursor = inspected(layout);
      const price = cursor.py === null ? cursor.bar.close : layout.pickPrice(cursor.py);
      const rect = canvas.getBoundingClientRect();
      const point = {x: cursor.px ?? layout.right / 2, y: cursor.py ?? layout.priceBottom / 2};
      const target = selectedLine?.get?.() || chartLineAt(layout, point);
      if (!openLineMenu(target, rect.left + point.x, rect.top + point.y)
          && !openChartMenu(price, rect.left + point.x, rect.top + point.y)) return;
    } else if (event.key === "Delete" && !state.drag && !state.picking && !drawings?.active()) {
      const target = selectedLine?.get?.();
      if (!target?.remove) return;
      target.remove();
      clearLineSelection();
    } else if (event.key === "Escape") {
      if (selectedLine && !state.drag) {
        clearLineSelection();
        event.preventDefault();
        return;
      }
      state.focus = null;
      state.lockedTime = null;
      cancelGesture();
      clearLineSelection();
      drawings?.reset();
      setPicking(false);
      redraw();
    } else if (event.altKey && event.key?.toLowerCase() === "r") resetChartView();
    else if (event.key === "End") setLatest();
    else if (event.key === "+" || event.key === "=") zoom(0.8, state.anchor ? 0.5 : 1);
    else if (event.key === "-") zoom(1.25, state.anchor ? 0.5 : 1);
    else if (event.key === "Enter" && state.picking) pickPrice(inspected(layout).bar.close);
    else if (event.key === "Enter" && drawings?.acceptsPoints?.()) {
      const {bar} = inspected(layout);
      state.focus = {time: bar.time};
      drawings.placePoint({time: bar.time, price: snapPrice(bar.close)});
    }
    else if (event.shiftKey && ["ArrowUp", "ArrowDown"].includes(event.key)) {
      const direction = event.key === "ArrowUp" ? 1 : -1;
      shiftPrices(layout.range, direction * (layout.range.high - layout.range.low) / 4);
      state.focus = null;
      redraw();
    }
    else if (["ArrowLeft", "ArrowRight"].includes(event.key)) {
      const direction = event.key === "ArrowLeft" ? -1 : 1;
      if (event.shiftKey) {
        shiftPrices(layout.range, 0);
        setView(layout.start + direction * Math.max(1, Math.round(layout.count / 4)), layout.count);
      }
      else {
        const position = inspected(layout).index;
        const index = clamp(position === null ? layout.rows.length - 1 : position + direction, 0, layout.rows.length - 1);
        const bar = layout.rows[index];
        state.focus = {time: bar.time};
        if (state.lockedTime !== null) state.lockedTime = bar.time;
        setText("announce", fullDate.format(bar.time) + ", open " + price(bar.open) +
          ", high " + price(bar.high) + ", low " + price(bar.low) + ", close " + price(bar.close));
        redraw();
      }
    } else return;
    event.preventDefault();
  });

  const intervalButtons = [...chart.querySelectorAll("[data-choice-interval]")]
    .filter(button => button.dataset?.choiceInterval);
  for (const button of intervalButtons) button.addEventListener("click", () => {
    const menu = el("interval-menu");
    const focusMenu = menu.open && menu.contains(button);
    showCustomInterval(false);
    selectInterval(button.dataset.choiceInterval);
    menu.open = false;
    if (focusMenu) el("interval-toggle").focus();
  });
  el("custom-open").addEventListener("click", () => {
    const show = el("custom").hidden;
    showCustomInterval(show);
    if (show) el("size").focus();
  });
  el("interval").addEventListener("change", () => {
    const chosen = el("interval").value;
    showCustomInterval(chosen === "custom");
    if (chosen !== "custom") selectInterval(chosen);
    else el("size").focus();
  });
  el("unit").addEventListener("change", () => {
    el("size").max = maxSize[el("unit").value];
    el("size").setCustomValidity("");
  });
  el("size").addEventListener("input", () => el("size").setCustomValidity(""));
  el("custom").addEventListener("submit", event => {
    event.preventDefault();
    const value = el("size").valueAsNumber + el("unit").value;
    if (!intervalParts(value)) {
      el("size").setCustomValidity("Enter a size between 1 and " + maxSize[el("unit").value] + ".");
      el("size").reportValidity();
      return;
    }
    selectInterval(value);
    if (el("interval-menu").open) {
      el("interval-menu").open = false;
      el("interval-toggle").focus();
    }
  });
  for (const field of ["style", "zone", "volume"]) el(field).addEventListener("change", () => {
    if (field === "zone") setupTimeFormatters();
    storeSettings();
    invalidateBase();
  });
  for (const average of averageSettings) {
    const size = el(average.name + "-size");
    size.addEventListener("change", () => {
      size.value = averageSize(average.name, average.fallback);
      storeSettings();
      invalidateBase();
    });
    el(average.name + "-enable").addEventListener("change", () => {
      storeSettings();
      invalidateBase();
    });
  }
  el("zoom-in").addEventListener("click", () => zoom(0.8, state.anchor ? 0.5 : 1));
  el("zoom-out").addEventListener("click", () => zoom(1.25, state.anchor ? 0.5 : 1));
  el("scale").addEventListener("click", () => {
    if (!state.layout) return;
    state.priceRange = state.priceRange ? null : {...state.layout.range};
    redraw();
  });
  el("latest").addEventListener("click", () => {
    el("view-menu").open = false;
    setLatest();
    canvas.focus();
  });
  el("pick").addEventListener("click", () => {
    el("view-menu").open = false;
    setPicking(!state.picking);
    canvas.focus();
  });
  el("earlier").addEventListener("click", async () => {
    if (!state.more || state.earlier || !state.bars.length) return;
    state.earlier = state.bars[0].at;
    if (state.request) {
      state.request.controller.abort();
      state.request = null;
    }
    redraw();
    await loadBars("earlier");
  });

  document.addEventListener("nq:market-source", setSource);
  document.addEventListener("nq:indicators-change", () => {
    invalidateBase();
    lineMenu?.refresh?.();
  });
  document.addEventListener("nq:appearance-change", event => {
    if (event.detail?.chartStyleChanged === false) return;
    applyColors();
    redraw();
  });
  document.addEventListener("nq:chart-orders-change", redraw);
  document.addEventListener("nq:position-pnl-change", redraw);
  document.addEventListener("nq:working-orders", event => {
    state.orders = event.detail || null;
    redraw();
  });
  document.addEventListener("pointerdown", event => {
    for (const menu of chart.querySelectorAll("details.workstation-menu[open]")) {
      if (menu.open && !menu.contains(event.target)) menu.open = false;
    }
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    const menu = event.target?.closest?.("details.workstation-menu[open]");
    if (!menu) return;
    event.preventDefault();
    menu.open = false;
    menu.querySelector("summary")?.focus();
  });
  document.addEventListener("nq:page-change", event => {
    state.page = event.detail?.page || "market";
    if (!visible()) {
      if (colorDialog.open) colorDialog.close();
      if (objectsDialog.open) objectsDialog.close();
      for (const menu of chart.querySelectorAll("details.workstation-menu[open]")) menu.open = false;
      chartMenu?.closeMenu?.();
      clearLineSelection();
      cancelGesture();
      cancelRequest();
    }
    else {
      schedule();
      redraw();
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (!visible()) {
      chartMenu?.closeMenu?.();
      clearLineSelection();
      cancelGesture();
      cancelRequest();
    }
    else {
      schedule();
      redraw();
    }
  });

  const objectsDialog = el("objects-dialog");

  function renderObjects() {
    const objects = drawings?.objects?.() || [];
    const list = el("objects-list");
    list.hidden = !objects.length;
    el("objects-empty").hidden = Boolean(objects.length);
    el("objects-clear").hidden = !objects.some(({transient}) => !transient);
    list.replaceChildren(...objects.map(({shape, label}) => {
      const row = document.createElement("li");
      const caption = document.createElement("span");
      const coordinate = shape.tool === "vertical" ? fullDate.format(shape.a.time) : price(shape.a.price);
      caption.textContent = label + " · " + coordinate;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary-button";
      button.textContent = "Remove";
      button.setAttribute("aria-label", "Remove " + caption.textContent);
      button.addEventListener("click", () => {
        drawings.remove(shape);
        renderObjects();
      });
      row.append(caption, button);
      return row;
    }));
  }

  function manageObjects() {
    renderObjects();
    objectsDialog.showModal();
  }

  el("objects-clear").addEventListener("click", () => {
    drawings?.clear();
    renderObjects();
  });
  el("objects-indicators").addEventListener("click", () => {
    objectsDialog.close();
    chart.querySelector("[data-chart-indicators-open]")?.click();
  });
  el("objects-done").addEventListener("click", () => objectsDialog.close());
  objectsDialog.addEventListener("close", () => {
    if (visible() && !document.querySelector("dialog[open]")) canvas.focus({preventScroll: true});
  });

  const colorDialog = el("colors-dialog");
  el("colors").addEventListener("click", () => {
    el("view-menu").open = false;
    colorDialog.showModal();
  });
  colorDialog.addEventListener("close", () => {
    if (visible()) el("view-menu").querySelector("summary")?.focus();
  });
  el("colors-done").addEventListener("click", () => colorDialog.close());
  el("colors-reset").addEventListener("click", () => {
    colorOverrides = {};
    applyColors();
    storeColors();
  });
  for (const input of colorInputs) input.addEventListener("input", () => {
    if (!validColor(input.value)) return;
    colorOverrides[input.dataset.chartColor] = input.value;
    applyColors();
    storeColors();
  });
  window.addEventListener("storage", event => {
    if (event.key === colorSettings) {
      restoreColors(event.newValue);
      lineMenu?.refresh?.();
    } else if (event.key === studyLineSettings) restoreAverageStyles(event.newValue);
    else if (event.key === "nq-market-chart") {
      try {
        if (restoreAverages(JSON.parse(event.newValue || "{}"))) {
          invalidateBase();
          lineMenu?.refresh?.();
        }
      } catch { /* An invalid preference doesn't change the active chart. */ }
    }
  });

  restoreSettings();
  renderTimeframe();
  try {
    restoreColors(localStorage.getItem(colorSettings));
    restoreAverageStyles(localStorage.getItem(studyLineSettings));
  } catch {
    applyColors();
  }
  el("size").max = maxSize[el("unit").value];
  setupTimeFormatters();
  new ResizeObserver(redraw).observe(canvas);
  redraw();
})();
