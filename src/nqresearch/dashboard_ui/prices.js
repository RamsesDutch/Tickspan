"use strict";

(() => {
  const element = (id) => document.getElementById(id);
  const panel = element("historical-nq-price");
  const canvas = element("historical-price-canvas");
  const ctx = canvas.getContext("2d");
  const tooltip = element("historical-price-tooltip");
  const stylePicker = element("historical-price-mode");
  const fillToggle = element("historical-price-fills");
  const rangeButtons = [...document.querySelectorAll("[data-price-range]")];
  const controls = {
    earlier: element("historical-price-earlier"),
    later: element("historical-price-later"),
    zoomIn: element("historical-price-zoom-in"),
    zoomOut: element("historical-price-zoom-out"),
    reset: element("historical-price-reset"),
  };
  const color = {
    rising: "#80e7c3", falling: "#ffa7a1", close: "#8dd9e9", roll: "#8497ac", outgoing: "#e7bd79",
    scored: "#7babe4", holdout: "#b29eea",
  };
  const prices = new Intl.NumberFormat(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const date = new Intl.DateTimeFormat(undefined, {year: "numeric", month: "short", day: "numeric", timeZone: "UTC"});
  const axisMonth = new Intl.DateTimeFormat(undefined, {year: "2-digit", month: "short", timeZone: "UTC"});
  const axisDay = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric", timeZone: "UTC"});
  const chart = {
    result: null, bars: [], fills: new Map(), firstScored: -1, holdout: -1,
    first: 0, count: 0, range: "all", focus: null, layout: null, drag: null,
  };

  function display(tag, text, className) {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function setText(id, value) {
    const target = element(id);
    if (target.textContent !== value) target.textContent = value;
  }

  function connectedPrices(event) {
    const result = event.detail;
    if (chart.result === result) return;
    chart.result = result;
    const payload = result?.price_chart;
    panel.hidden = element("strategy-price-link").hidden = !payload?.bars.length;
    if (!payload?.bars.length) {
      chart.bars = [];
      chart.fills.clear();
      chart.layout = null;
      chart.focus = null;
      chart.drag = null;
      canvas.classList.remove("is-panning");
      tooltip.hidden = true;
      return;
    }

    chart.bars = payload.bars.map((bar, index) => ({
      ...bar, time: Date.parse(bar.session + "T00:00:00Z"),
      previousContract: payload.bars[index - 1]?.contract,
    }));
    const index = new Map(chart.bars.map((bar, position) => [bar.session, position]));
    chart.firstScored = index.get(payload.first_scored_session) ?? -1;
    chart.holdout = index.get(result.holdout?.first_session) ?? -1;
    chart.fills = new Map();
    for (const fill of payload.fills) {
      const position = index.get(fill.session);
      if (position === undefined) continue;
      if (!chart.fills.has(position)) chart.fills.set(position, []);
      chart.fills.get(position).push(fill);
    }
    for (const option of stylePicker.options) option.disabled = !payload.formats.includes(option.value);
    stylePicker.value = payload.formats.includes("candles") ? "candles" : "line";
    fillToggle.disabled = !chart.fills.size;
    const source = element("historical-price-data");
    source.textContent = result.dataset.synthetic ? "Synthetic data" : "Historical data";
    source.className = "status-pill " + (result.dataset.synthetic ? "caution" : "neutral");
    setText("historical-price-source", [result.dataset.label, "Daily prices as supplied", "NQ index points"].filter(Boolean).join(" · "));
    selectRange("all");
  }

  function setView(first, count, range = "") {
    const available = chart.bars.length;
    if (!available) return;
    const bounded = Math.min(available, Math.max(Math.min(5, available), count));
    chart.first = Math.min(Math.max(0, first), available - bounded);
    chart.count = bounded;
    chart.range = range;
    chart.focus = null;
    redraw();
  }

  function selectRange(range) {
    if (range === "all") {
      setView(0, chart.bars.length, range);
      return;
    }
    const last = chart.bars.at(-1);
    if (!last) return;
    const end = new Date(last.time);
    const year = end.getUTCFullYear();
    const month = end.getUTCMonth() - Number(range);
    const day = Math.min(end.getUTCDate(), new Date(Date.UTC(year, month + 1, 0)).getUTCDate());
    const first = chart.bars.findIndex((bar) => bar.time >= Date.UTC(year, month, day));
    if (first >= 0) setView(first, chart.bars.length - first, range);
  }

  function zoom(factor, anchor = 0.5) {
    const count = Math.min(chart.bars.length, Math.max(5, Math.round(chart.count * factor)));
    if (count === chart.count) return;
    setView(Math.round(chart.first + (chart.count - count) * anchor), count);
  }

  function pan(direction) {
    const first = chart.first + direction * Math.max(1, Math.round(chart.count / 4));
    setView(first, chart.count);
  }

  function syncControls() {
    if (!chart.bars.length) return;
    const last = chart.first + chart.count - 1;
    const all = chart.count === chart.bars.length;
    controls.earlier.disabled = !chart.first;
    controls.later.disabled = last === chart.bars.length - 1;
    controls.zoomIn.disabled = chart.count <= 5;
    controls.zoomOut.disabled = all;
    controls.reset.disabled = all;
    rangeButtons.forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.priceRange === chart.range)));
    element("historical-fill-key").hidden = !fillToggle.checked || fillToggle.disabled;
    setText("historical-price-window", date.format(chart.bars[chart.first].time) + " – " +
      date.format(chart.bars[last].time) + " · " + chart.count.toLocaleString() + " sessions");
    const notes = [];
    const hasRanges = [...stylePicker.options].some((option) => option.value === "candles" && !option.disabled);
    if (!hasRanges) notes.push("High and low are unavailable. OHLC bars and candlesticks require both.");
    else if ((stylePicker.value === "candles" || stylePicker.value === "ohlc") &&
        chart.bars.slice(chart.first, last + 1).some((bar) => !hasHighLow(bar))) {
      notes.push("Sessions missing high or low show only their open and close.");
    }
    if (fillToggle.checked && !fillToggle.disabled) {
      notes.push("Markers show full-sample simulated fills. Outgoing-expiry prices appear in session details.");
    }
    if (stylePicker.value !== "line" && chart.count > 450) notes.push("Zoom in to separate individual sessions.");
    setText("historical-price-note", notes.join(" "));
    element("historical-price-note").hidden = !notes.length;
  }

  function hasHighLow(bar) {
    return Number.isFinite(bar.high) && Number.isFinite(bar.low);
  }

  function priceRange(first, limit) {
    let lowest = Infinity, highest = -Infinity;
    const add = (value) => {
      if (!Number.isFinite(value)) return;
      lowest = Math.min(lowest, value);
      highest = Math.max(highest, value);
    };
    for (let index = first; index < limit; index++) {
      const bar = chart.bars[index];
      add(bar.close);
      if (stylePicker.value !== "line") add(bar.open);
      if ((stylePicker.value === "ohlc" || stylePicker.value === "candles") && hasHighLow(bar)) {
        add(bar.high);
        add(bar.low);
      }
      if (fillToggle.checked) for (const fill of chart.fills.get(index) || []) {
        if (fill.contract === bar.contract) add(fill.fill_price);
      }
    }
    const rough = Math.max(1, highest - lowest) / 5;
    const magnitude = 10 ** Math.floor(Math.log10(rough));
    const step = Math.max(0.25, ([1, 2, 5, 10].find((candidate) => candidate * magnitude >= rough) || 10) * magnitude);
    return {
      low: Math.floor((lowest - step * 0.25) / step),
      high: Math.ceil((highest + step * 0.25) / step), step,
    };
  }

  function drawAxes(layout, scale, height, width) {
    const {left, right, y, x, first, limit} = layout;
    ctx.font = "10px ui-monospace, Consolas, monospace";
    ctx.lineWidth = 1;
    ctx.strokeStyle = "#283647";
    ctx.fillStyle = "#a9bdd1";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (let tick = scale.low; tick <= scale.high; tick++) {
      const line = y(tick * scale.step);
      ctx.beginPath();
      ctx.moveTo(left, line);
      ctx.lineTo(right, line);
      ctx.stroke();
      ctx.fillText(prices.format(tick * scale.step), left - 7, line);
    }
    const count = Math.min(width < 560 ? 3 : 7, chart.count);
    const last = limit - 1;
    const formatter = chart.bars[last].time - chart.bars[first].time < 100 * 86400000 ? axisDay : axisMonth;
    for (let index = 0; index < count; index++) {
      const position = Math.round(first + (last - first) * index / Math.max(1, count - 1));
      const point = Math.max(left + 5, Math.min(right - 5, x(position)));
      ctx.textAlign = index === 0 ? "left" : index === count - 1 ? "right" : "center";
      ctx.fillText(formatter.format(chart.bars[position].time), point, height - 11);
    }
  }

  function drawMilestones(layout) {
    const {first, limit, x, top, bottom, left, right, spacing} = layout;
    if (chart.firstScored > first) {
      const edge = Math.min(right, x(chart.firstScored) - spacing * 0.5);
      ctx.fillStyle = "rgba(119, 152, 197, .10)";
      ctx.fillRect(left, top, edge - left, bottom - top);
    }
    let lastLabel = -Infinity;
    ctx.font = "10px ui-monospace, Consolas, monospace";
    ctx.textBaseline = "middle";
    ctx.textAlign = "left";
    ctx.lineWidth = 1;
    for (let index = first; index < limit; index++) {
      const bar = chart.bars[index];
      if (!bar.previousContract || bar.previousContract === bar.contract) continue;
      const tick = x(index) - spacing * 0.5;
      ctx.strokeStyle = "rgba(143, 166, 195, .56)";
      ctx.setLineDash([3, 5]);
      ctx.beginPath();
      ctx.moveTo(tick, top);
      ctx.lineTo(tick, bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      if (tick - lastLabel < 120 || tick + 103 > right) continue;
      ctx.fillStyle = color.roll;
      ctx.fillText(bar.contract, tick + 4, top + 9);
      lastLabel = tick;
    }
    const boundaries = [
      {index: chart.firstScored, title: "Backtest begins", hue: color.scored, dash: [], row: 22},
      {index: chart.holdout, title: "Holdout begins", hue: color.holdout, dash: [2, 3], row: 35},
    ];
    for (const {index, title, hue, dash, row} of boundaries) {
      if (index < first || index >= limit) continue;
      const tick = x(index) - spacing * 0.5;
      ctx.strokeStyle = hue;
      ctx.setLineDash(dash);
      ctx.beginPath();
      ctx.moveTo(tick, top);
      ctx.lineTo(tick, bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      const start = Math.min(right - 91, tick + 4);
      ctx.fillStyle = "#121a24";
      ctx.fillRect(start - 2, top + row - 6, 91, 12);
      ctx.fillStyle = hue;
      ctx.fillText(title, start, top + row);
    }
  }

  function drawPrice(layout) {
    const {first, limit, spacing, x, y} = layout;
    if (stylePicker.value === "line") {
      ctx.strokeStyle = color.close;
      ctx.lineWidth = 1.7;
      ctx.beginPath();
      for (let index = first; index < limit; index++) {
        const bar = chart.bars[index];
        if (index === first || bar.previousContract !== bar.contract) ctx.moveTo(x(index), y(bar.close));
        else ctx.lineTo(x(index), y(bar.close));
      }
      ctx.stroke();
      ctx.fillStyle = color.close;
      for (let index = first; index < limit; index++) {
        const bar = chart.bars[index];
        const joinsPrevious = index > first && bar.previousContract === bar.contract;
        const joinsNext = index + 1 < limit && chart.bars[index + 1]?.contract === bar.contract;
        if (joinsPrevious || joinsNext) continue;
        ctx.beginPath();
        ctx.arc(x(index), y(bar.close), 2.4, 0, Math.PI * 2);
        ctx.fill();
      }
      return;
    }
    const width = Math.max(1, Math.min(11, spacing * 0.68));
    ctx.lineWidth = Math.min(1.4, Math.max(0.7, spacing * 0.3));
    for (let index = first; index < limit; index++) {
      const bar = chart.bars[index];
      const point = x(index), open = y(bar.open), close = y(bar.close);
      const candles = stylePicker.value === "candles";
      const showRange = stylePicker.value !== "open-close" && hasHighLow(bar);
      ctx.fillStyle = ctx.strokeStyle = bar.close >= bar.open ? color.rising : color.falling;
      ctx.beginPath();
      ctx.moveTo(point, showRange ? y(bar.high) : open);
      ctx.lineTo(point, showRange ? y(bar.low) : close);
      if (!candles) {
        ctx.moveTo(point - width / 2, open);
        ctx.lineTo(point, open);
        ctx.moveTo(point, close);
        ctx.lineTo(point + width / 2, close);
      }
      ctx.stroke();
      if (candles) ctx.fillRect(point - width / 2, Math.min(open, close), width, Math.max(1, Math.abs(close - open)));
    }
  }

  function drawFills(layout) {
    if (!fillToggle.checked || !chart.fills.size) return;
    const {first, limit, x, y, top, spacing} = layout;
    const size = Math.max(2.5, Math.min(5.8, spacing * 0.75));
    for (let index = first; index < limit; index++) {
      const fills = chart.fills.get(index);
      if (!fills) continue;
      let outgoing = false;
      for (const fill of fills) {
        if (fill.contract !== chart.bars[index].contract) {
          outgoing = true;
          continue;
        }
        const price = y(fill.fill_price);
        const direction = fill.quantity > 0 ? 1 : -1;
        const mid = x(index);
        ctx.fillStyle = direction > 0 ? color.rising : color.falling;
        ctx.strokeStyle = "#0b1017";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(mid, price);
        ctx.lineTo(mid - size * 0.85, price + direction * size * 1.35);
        ctx.lineTo(mid + size * 0.85, price + direction * size * 1.35);
        ctx.closePath();
        ctx.fill();
        ctx.stroke();
      }
      if (outgoing) {
        const mid = x(index), point = top + 24;
        ctx.fillStyle = color.outgoing;
        ctx.beginPath();
        ctx.moveTo(mid, point - 4);
        ctx.lineTo(mid + 4, point);
        ctx.lineTo(mid, point + 4);
        ctx.lineTo(mid - 4, point);
        ctx.closePath();
        ctx.fill();
      }
    }
  }

  function pointFocus(layout, index, announce) {
    const {x, y, top, bottom, left, right} = layout;
    const bar = chart.bars[index];
    const vertical = x(index), horizontal = y(bar.close);
    ctx.lineWidth = 1;
    ctx.strokeStyle = "#a3b9ce";
    ctx.setLineDash([3, 4]);
    ctx.beginPath();
    ctx.moveTo(vertical, top);
    ctx.lineTo(vertical, bottom);
    ctx.moveTo(left, horizontal);
    ctx.lineTo(right, horizontal);
    ctx.stroke();
    ctx.setLineDash([]);
    const title = date.format(bar.time);
    const detail = Object.entries({Open: bar.open, High: bar.high, Low: bar.low, Close: bar.close});
    const description = [title, bar.contract];
    const pieces = [display("time", title), display("p", bar.contract, "historical-inspection")];
    for (const [key, value] of detail) {
      const rendered = Number.isFinite(value) ? prices.format(value) : "—";
      const row = display("p", "");
      row.append(display("span", key), display("strong", rendered));
      pieces.push(row);
      description.push(key + " " + rendered);
    }
    if (bar.previousContract && bar.previousContract !== bar.contract) {
      const rolled = "Rolled from " + bar.previousContract;
      pieces.push(display("p", rolled, "historical-inspection"));
      description.push(rolled);
    }
    const stage = chart.firstScored >= 0 && index < chart.firstScored ? "Warm-up session" :
      chart.holdout >= 0 && index >= chart.holdout ? "Holdout window" : "Development window";
    pieces.push(display("p", stage, "historical-inspection"));
    description.push(stage);
    if (fillToggle.checked) for (const fill of chart.fills.get(index) || []) {
      const buy = fill.quantity > 0;
      const action = (buy ? "Buy " : "Sell ") + Math.abs(fill.quantity) + " @ " + prices.format(fill.fill_price);
      const expiry = fill.contract !== bar.contract ? "Outgoing " + fill.contract : fill.contract;
      const reason = fill.reason ? " · " + fill.reason.replaceAll("_", " ") : "";
      const row = display("p", "", "historical-inspection historical-fill-line");
      row.append(display("strong", action, buy ? "historical-fill-up" : "historical-fill-down"), display("span", " · " + expiry + reason));
      pieces.push(row);
      description.push(action, expiry + reason);
    }
    tooltip.replaceChildren(...pieces);
    tooltip.hidden = false;
    const width = tooltip.offsetWidth;
    tooltip.style.left = Math.max(6, Math.min(canvas.clientWidth - width - 6,
      vertical + (vertical + width + 14 > right ? -width - 9 : 9))) + "px";
    tooltip.style.top = "10px";
    if (announce) setText("historical-price-reading", description.join(", "));
  }

  function redraw(announce = false, sync = true) {
    if (sync) syncControls();
    const width = canvas.clientWidth, height = canvas.clientHeight;
    if (!ctx || !chart.count || !width || !height || panel.hidden) return;
    const ratio = Math.min(2, window.devicePixelRatio || 1);
    const nativeWidth = Math.round(width * ratio), nativeHeight = Math.round(height * ratio);
    if (canvas.width !== nativeWidth || canvas.height !== nativeHeight) {
      canvas.width = nativeWidth;
      canvas.height = nativeHeight;
    }
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    tooltip.hidden = true;
    const first = chart.first, limit = first + chart.count;
    const scale = priceRange(first, limit);
    const left = 73, right = width - 14, top = 15, bottom = height - 24;
    const spacing = (right - left) / chart.count;
    const x = (index) => left + (index - first + 0.5) * spacing;
    const y = (value) => bottom - (value / scale.step - scale.low) * (bottom - top) / (scale.high - scale.low);
    const layout = {left, right, top, bottom, first, limit, spacing, x, y};
    chart.layout = layout;
    drawMilestones(layout);
    drawAxes(layout, scale, height, width);
    drawPrice(layout);
    drawFills(layout);
    if (chart.focus !== null) pointFocus(layout, chart.focus, announce);
  }

  function inspect(index, announce) {
    if (index === chart.focus && !announce) return;
    chart.focus = index;
    redraw(announce, false);
  }

  function pointerX(event) {
    return event.clientX - canvas.getBoundingClientRect().left;
  }

  canvas.addEventListener("pointerdown", (event) => {
    const layout = chart.layout;
    if (!layout || event.button !== 0) return;
    const position = pointerX(event);
    if (position < layout.left || position > layout.right) return;
    chart.drag = {id: event.pointerId, position, start: chart.first, spacing: layout.spacing};
  });
  canvas.addEventListener("pointermove", (event) => {
    const layout = chart.layout;
    if (!layout) return;
    const position = pointerX(event);
    const drag = chart.drag;
    if (drag && drag.id === event.pointerId && chart.count < chart.bars.length) {
      const distance = drag.position - position;
      if (Math.abs(distance) > 4 || drag.active) {
        if (!drag.active) {
          canvas.setPointerCapture(event.pointerId);
          canvas.classList.add("is-panning");
          drag.active = true;
        }
        setView(drag.start + Math.round(distance / drag.spacing), chart.count);
        return;
      }
    }
    if (position < layout.left || position > layout.right) inspect(null);
    else inspect(Math.min(layout.limit - 1, layout.first + Math.floor((position - layout.left) / layout.spacing)));
  });
  function endDrag(event) {
    if (chart.drag?.id !== event.pointerId) return;
    chart.drag = null;
    canvas.classList.remove("is-panning");
  }
  canvas.addEventListener("pointerup", endDrag);
  canvas.addEventListener("pointercancel", endDrag);
  canvas.addEventListener("lostpointercapture", endDrag);
  canvas.addEventListener("pointerleave", (event) => {
    if (!chart.drag?.active) {
      endDrag(event);
      inspect(null);
    }
  });
  canvas.addEventListener("blur", () => inspect(null));
  canvas.addEventListener("wheel", (event) => {
    if (!chart.layout || !event.shiftKey || !event.deltaY) return;
    const {left, right} = chart.layout;
    const position = pointerX(event);
    if (position < left || position > right) return;
    event.preventDefault();
    zoom(event.deltaY > 0 ? 1.32 : 0.76, (position - left) / (right - left));
  }, {passive: false});
  canvas.addEventListener("keydown", (event) => {
    if (!chart.layout) return;
    const last = chart.first + chart.count - 1;
    let index = chart.focus ?? last;
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      const direction = event.key === "ArrowLeft" ? -1 : 1;
      if (event.shiftKey) pan(direction);
      else inspect(Math.max(chart.first, Math.min(last, index + direction)), true);
    } else if (event.key === "Home" || event.key === "End") {
      index = event.key === "Home" ? chart.first : last;
      inspect(index, true);
    } else if (event.key === "+" || event.key === "=") zoom(0.67);
    else if (event.key === "-" || event.key === "−") zoom(1.5);
    else if (event.key === "Escape") inspect(null);
    else return;
    event.preventDefault();
  });

  controls.earlier.addEventListener("click", () => pan(-1));
  controls.later.addEventListener("click", () => pan(1));
  controls.zoomIn.addEventListener("click", () => zoom(0.67));
  controls.zoomOut.addEventListener("click", () => zoom(1.5));
  controls.reset.addEventListener("click", () => selectRange("all"));
  rangeButtons.forEach((button) => button.addEventListener("click", () => selectRange(button.dataset.priceRange)));
  stylePicker.addEventListener("change", () => redraw());
  fillToggle.addEventListener("change", () => redraw());
  new ResizeObserver(() => redraw(false, false)).observe(canvas.parentElement);
  window.addEventListener("nq:historical-prices", connectedPrices);
})();
