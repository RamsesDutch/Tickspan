"use strict";

(() => {
  const tools = {
    pointer: ["Pointer", "Pan the chart and interact with order labels"],
    trend: ["Trend line", "Drag to draw, or click two points"],
    trendray: ["Trend ray", "Choose two points to project the line to the right"],
    horizontal: ["Horizontal", "Click a price to draw a horizontal level"],
    vertical: ["Vertical", "Click a time to draw a vertical marker"],
    rectangle: ["Rectangle", "Drag to draw, or click two corners"],
    fibretracement: ["Fibonacci retracement", "Choose the swing start and end"],
    fibextension: ["Fibonacci extension", "Choose the swing start, end, and pullback"],
    ruler: ["Ruler", "Drag or click two prices to measure their difference"],
    erase: ["Erase", "Click a drawing to delete it"],
  };
  const fibTools = new Set(["fibretracement", "fibextension"]);
  const shapes = new Set(["trend", "trendray", "horizontal", "vertical", "rectangle", ...fibTools]);
  const twoPoints = new Set(["trend", "trendray", "rectangle", "ruler", ...fibTools]);
  const fibRatios = {
    fibretracement: [0, .236, .382, .5, .618, .786, 1],
    fibextension: [0, .618, 1, 1.272, 1.618, 2, 2.618],
  };
  const fibColors = {
    0: "#a6b9ca", .236: "#fb7f87", .382: "#ffaa6b", .5: "#ffde78", .618: "#67dfad", .786: "#62c6f5",
    1: "#bba6fa", 1.272: "#72aafd", 1.618: "#59d8dc", 2: "#f691cf", 2.618: "#d9c6a7",
  };
  const fibLuminances = Object.fromEntries(Object.entries(fibColors).map(([ratio, color]) => [ratio, fibLuminance(color)]));
  const fibCache = new WeakMap();
  const limit = 100;
  const suffix = "nq-market-drawings:";
  const lineDashes = {solid: [], dashed: [6, 4], dotted: [2, 3]};
  const anchorFields = ["a", "b", "c"];
  const maxNoteLength = 160;
  let nextDrawing = 0;
  const validPoint = point => Number.isFinite(point?.time) && Math.abs(point.time) < 8.64e15
    && Number.isFinite(point.price) && point.price > 0;
  function validShape(shape) {
    if (!shapes.has(shape?.tool) || !validPoint(shape.a) || (twoPoints.has(shape.tool) && !validPoint(shape.b))) return false;
    if (shape.tool === "trendray") return shape.a.time !== shape.b.time;
    if (!fibTools.has(shape.tool)) return true;
    return shape.a.price !== shape.b.price && (shape.tool === "fibretracement" || validPoint(shape.c));
  }
  const validColor = value => typeof value === "string" && /^#[\da-f]{6}$/i.test(value);
  const validWidth = value => value === 1.5 || (Number.isInteger(value) && value >= 1 && value <= 5);
  const validDash = value => typeof value === "string" && Object.hasOwn(lineDashes, value);

  function legacyTarget(shape) {
    const {tool, a, b, c} = shape;
    if (tool === "horizontal") return [tool, a.price];
    if (tool === "trend" || tool === "trendray") {
      const [start, end] = a.time <= b.time ? [a, b] : [b, a];
      return [tool, start.time, start.price, end.time, end.price];
    }
    if (fibTools.has(tool)) return [tool, a.time, a.price, b.time, b.price, c?.time ?? null, c?.price ?? null];
    return null;
  }

  function drawingId() {
    return window.crypto?.randomUUID?.() || Date.now().toString(36) + "-" + (++nextDrawing).toString(36)
      + "-" + Math.random().toString(36).slice(2);
  }

  function restoredDrawing(shape, index) {
    const base = legacyTarget(shape);
    const hasId = typeof shape.id === "string" && shape.id.length > 0 && shape.id.length <= 256;
    const restored = {id: hasId ? shape.id : "legacy:" + index + ":" + JSON.stringify(base),
      tool: shape.tool, a: shape.a};
    if (twoPoints.has(shape.tool)) restored.b = shape.b;
    if (shape.tool === "fibextension") restored.c = shape.c;
    if (base && !hasId) restored.legacyAlert = base;
    else if (base && Array.isArray(shape.legacyAlert) && shape.legacyAlert.length === base.length
        && shape.legacyAlert[0] === base[0] && shape.legacyAlert.slice(1).every(value => value === null || Number.isFinite(value))) {
      restored.legacyAlert = shape.legacyAlert;
    }
    if (validColor(shape.color)) restored.color = shape.color.toLowerCase();
    if (validWidth(shape.width)) restored.width = shape.width;
    if (validDash(shape.dash)) restored.dash = shape.dash;
    if (typeof shape.note === "string" && shape.note.length) restored.note = shape.note.slice(0, maxNoteLength);
    if (shape.locked === true) restored.locked = true;
    return restored;
  }
  const tickText = new Intl.NumberFormat(undefined, {signDisplay: "exceptZero"});
  const percentText = new Intl.NumberFormat(undefined, {
    style: "percent", signDisplay: "exceptZero", minimumFractionDigits: 2, maximumFractionDigits: 6,
  });

  function measurementText({a, b}, tickSize) {
    const prices = window.nqChartPrices;
    const tick = prices.tickSize(tickSize);
    const aTicks = Math.round(a.price / tick);
    const bTicks = Math.round(b.price / tick);
    if (!Number.isSafeInteger(aTicks) || !Number.isSafeInteger(bTicks) || aTicks <= 0) return [];
    const ticks = bTicks - aTicks;
    const points = prices.snap(ticks * tick, tick);
    const sign = points < 0 ? "−" : points > 0 ? "+" : "";
    return [tickText.format(ticks) + (Math.abs(ticks) === 1 ? " tick" : " ticks"),
      percentText.format(ticks / aTicks), sign + prices.format(Math.abs(points), tick) + " pts"];
  }

  function paintMeasurement(context, layout, measurement, text, color, dismissible) {
    const {a, b} = measurement;
    const ax = layout.xAtTime(a.time);
    const bx = layout.xAtTime(b.time);
    const ay = layout.y(a.price);
    const by = layout.y(b.price);
    if (![ax, bx, ay, by].every(Number.isFinite) ||
        Math.max(ax, bx) < layout.left || Math.min(ax, bx) > layout.right ||
        Math.max(ay, by) < layout.top || Math.min(ay, by) > layout.priceBottom) return null;

    context.save();
    context.strokeStyle = color;
    context.lineWidth = 1.3;
    context.setLineDash([4, 3]);
    context.beginPath();
    context.moveTo(ax, ay);
    context.lineTo(bx, ay);
    context.lineTo(bx, by);
    context.stroke();
    context.fillStyle = color;
    for (const [x, y] of [[ax, ay], [bx, by]]) context.fillRect(x - 2, y - 2, 4, 4);

    const label = text.join("  ·  ");
    const fontSize = window.nqAppearance?.fontSize?.(11) ?? 11;
    const labelHeight = Math.max(20, Math.ceil(fontSize + 8));
    const closeSpace = dismissible ? labelHeight : 0;
    const available = layout.right - layout.left - 8 - closeSpace;
    context.font = `${fontSize}px ui-monospace, monospace`;
    const width = Math.min(context.measureText(label).width + 12, available);
    let close = null;
    if (width >= 44 && layout.priceBottom - layout.top >= labelHeight + 10) {
      const right = layout.right - width - closeSpace - 4;
      const x = Math.max(layout.left + 4, Math.min((ax + bx - width) / 2, right));
      const y = Math.max(layout.top + 4, Math.min((ay + by - labelHeight) / 2 - 2, layout.priceBottom - labelHeight - 4));
      context.fillStyle = "#152333";
      context.fillRect(x, y, width, labelHeight);
      context.fillStyle = "#edf5ff";
      context.textAlign = "center";
      context.textBaseline = "middle";
      context.fillText(label, x + width / 2, y + labelHeight / 2, width - 10);
      if (dismissible) close = {left: x + width, top: y, size: labelHeight};
    }
    context.restore();
    return close;
  }

  function distanceSquared(x, y, ax, ay, bx, by) {
    const dx = bx - ax;
    const dy = by - ay;
    const total = dx * dx + dy * dy;
    const t = total ? Math.min(1, Math.max(0, ((x - ax) * dx + (y - ay) * dy) / total)) : 0;
    return (x - (ax + dx * t)) ** 2 + (y - (ay + dy * t)) ** 2;
  }

  function fibStart(shape) {
    return shape.tool === "fibretracement" ? Math.min(shape.a.time, shape.b.time) : shape.c.time;
  }

  function fibLuminance(color) {
    const [red, green, blue] = [1, 3, 5].map(offset => {
      const channel = parseInt(color.slice(offset, offset + 2), 16) / 255;
      return channel <= .04045 ? channel / 12.92 : ((channel + .055) / 1.055) ** 2.4;
    });
    return red * .2126 + green * .7152 + blue * .0722;
  }

  function fibLevels(shape, tick) {
    const cached = fibCache.get(shape);
    if (cached && cached.tick === tick) return cached.levels;
    const {tool, a, b, c} = shape;
    if (!validShape(shape)) return [];
    const prices = window.nqChartPrices;
    const from = tool === "fibretracement" ? b.price : c.price;
    const move = tool === "fibretracement" ? a.price - b.price : b.price - a.price;
    const overrideLuminance = shape.color ? fibLuminance(shape.color) : null;
    const levels = fibRatios[tool].map(ratio => {
      const price = prices.snap(from + move * ratio, tick);
      const percent = Math.round(ratio * 1000) / 10 + "%";
      const color = shape.color || fibColors[ratio];
      return {ratio, price, color, luminance: overrideLuminance ?? fibLuminances[ratio],
        text: percent + "  " + prices.format(price, tick)};
    }).filter(({price}) => Number.isFinite(price) && price > 0);
    fibCache.set(shape, {tick, levels});
    return levels;
  }

  function fibGeometry(shape, layout, tick) {
    const anchors = [shape.a, shape.b, shape.c].filter(validPoint)
      .map(({time, price}) => [layout.xAtTime(time), layout.y(price)]);
    const levels = fibLevels(shape, tick);
    if (!levels.length) return {anchors, lines: []};
    const left = Math.max(layout.left, layout.xAtTime(fibStart(shape)));
    const lines = left >= layout.right ? [] : levels.map(level => ({y: layout.y(level.price), level}))
      .filter(({y}) => y >= layout.top && y <= layout.priceBottom);
    return {anchors, lines, left};
  }

  function segments(shape, layout) {
    const ax = layout.xAtTime(shape.a.time);
    const ay = layout.y(shape.a.price);
    if (shape.tool === "horizontal") return [[layout.left, ay, layout.right, ay]];
    if (shape.tool === "vertical") return [[ax, layout.top, ax, layout.priceBottom]];
    const bx = layout.xAtTime(shape.b.time);
    const by = layout.y(shape.b.price);
    if (shape.tool === "trend") return [[ax, ay, bx, by]];
    if (shape.tool === "trendray") {
      const left = Math.max(layout.left, Math.min(ax, bx));
      if (ax === bx || left >= layout.right) return [];
      const yAt = x => ay + (x - ax) * (by - ay) / (bx - ax);
      return [[left, yAt(left), layout.right, yAt(layout.right)]];
    }
    return [[ax, ay, bx, ay], [bx, ay, bx, by], [bx, by, ax, by], [ax, by, ax, ay]];
  }

  function paintFib(context, layout, shape, color, tick, background, draft) {
    const {anchors, lines, left} = fibGeometry(shape, layout, tick);
    context.strokeStyle = context.fillStyle = shape.color || color;
    context.lineWidth = 1;
    context.globalAlpha = .55;
    context.setLineDash([3, 4]);
    context.beginPath();
    context.moveTo(...anchors[0]);
    for (let i = 1; i < anchors.length; i++) context.lineTo(...anchors[i]);
    context.stroke();
    context.globalAlpha = 1;
    for (const [x, y] of anchors) context.fillRect(x - 2, y - 2, 4, 4);
    if (!lines.length) return;

    context.lineWidth = shape.width ?? 1;
    context.setLineDash(draft ? [4, 4] : lineDashes[shape.dash] || lineDashes.solid);
    if (shape.color) {
      context.beginPath();
      for (const {y} of lines) appendLevel(y);
      context.stroke();
    } else {
      for (const {y, level} of lines) {
        context.strokeStyle = level.color;
        context.beginPath();
        appendLevel(y);
        context.stroke();
      }
    }

    function appendLevel(y) {
      context.moveTo(left, y);
      context.lineTo(layout.right, y);
    }

    const fontSize = window.nqAppearance?.fontSize?.(11) ?? 11;
    const labelHeight = Math.ceil(fontSize + 4);
    const labelX = left + 4;
    const backgroundLuminance = fibLuminance(background);
    const neutralInk = backgroundLuminance > .179 ? "#000000" : "#ffffff";
    context.font = `${fontSize}px ui-monospace, monospace`;
    context.textAlign = "left";
    context.textBaseline = "middle";
    let bottom = layout.top;
    for (const {y, level} of lines.sort((a, b) => a.y - b.y)) {
      const top = Math.max(layout.top, y - labelHeight / 2);
      if (top < bottom || top + labelHeight > layout.priceBottom) continue;
      if (level.fontSize !== fontSize) {
        level.fontSize = fontSize;
        level.labelWidth = context.measureText(level.text).width + 11;
      }
      const width = Math.min(level.labelWidth, layout.right - labelX);
      if (width < 30) continue;
      context.fillStyle = background;
      context.fillRect(labelX, top, width, labelHeight);
      context.fillStyle = level.color;
      context.fillRect(labelX, top, 2, labelHeight);
      const contrast = (Math.max(backgroundLuminance, level.luminance) + .05)
        / (Math.min(backgroundLuminance, level.luminance) + .05);
      if (contrast < 4.5) context.fillStyle = neutralInk;
      context.fillText(level.text, labelX + 6, top + labelHeight / 2, width - 11);
      bottom = top + labelHeight + 2;
    }
  }

  function icon(name) {
    return `<span class="drawing-icon drawing-icon-${name}" aria-hidden="true"></span>`;
  }

  function toolButton(key, listed = false) {
    const [label, help] = tools[key];
    return `<button type="button" data-drawing-tool="${key}" title="${label} · ${help}"
      aria-label="${label}" aria-pressed="${key === "pointer"}">${icon(key)}${listed ? label : ""}</button>`;
  }

  function toolGroup(label, symbol, entries) {
    return `<details class="drawing-group" data-drawing-group>
      <summary title="${label}" aria-label="${label}">${icon(symbol)}<span class="drawing-chevron" aria-hidden="true"></span></summary>
      <div class="drawing-group-panel" role="group" aria-label="${label}">
        <span class="drawing-group-label" aria-hidden="true">${label}</span>
        ${entries.map(key => toolButton(key, true)).join("")}
      </div>
    </details>`;
  }

  function create(mount, {redraw, onMode, focusChart, canvas, onGeometryChange, tickSize = () => 0.25}) {
    const buttons = new Map();
    mount.innerHTML = [
      toolButton("pointer"),
      toolGroup("Lines", "trend", ["trend", "trendray", "horizontal", "vertical"]),
      toolGroup("Shapes", "rectangle", ["rectangle"]),
      toolGroup("Fibonacci", "fibretracement", ["fibretracement", "fibextension"]),
      toolButton("ruler"),
      '<span class="drawing-rail-divider" aria-hidden="true"></span>',
      toolButton("erase"),
      `<button type="button" data-drawing-undo title="Undo the last drawing edit" aria-label="Undo drawing" disabled>${icon("undo")}</button>`,
      '<span data-measurement-output class="sr-only" role="status"></span>',
    ].join("");
    const undo = mount.querySelector("[data-drawing-undo]");
    const measurementOutput = mount.querySelector("[data-measurement-output]");
    const groups = Array.from(mount.querySelectorAll("[data-drawing-group]"))
      .filter(group => group.tagName === "DETAILS");
    let closeButton = null;
    if (canvas?.parentElement) {
      closeButton = document.createElement("button");
      closeButton.type = "button";
      closeButton.className = "chart-measurement-close";
      closeButton.hidden = true;
      closeButton.textContent = "×";
      closeButton.title = "Clear ruler measurement";
      closeButton.setAttribute("aria-label", closeButton.title);
      closeButton.addEventListener("click", () => {
        dismissMeasurement();
        focusChart?.();
      });
      canvas.parentElement.append(closeButton);
      canvas.addEventListener("keydown", event => {
        if (event.key === "Delete" && !selectedId && measurement) {
          event.preventDefault();
          dismissMeasurement();
        }
      });
    }
    let contract = null;
    let items = [];
    let alertLineCache = null;
    let geometryLayout = null;
    let geometries = new WeakMap();
    let drawingColor = null;
    let history = [];
    let tool = "pointer";
    let selectedId = null;
    let selectedRatio = null;
    let movement = null;
    let first = null;
    let second = null;
    let draft = null;
    let gesture = null;
    let measurement = null;
    let closePosition = "";
    let closeSize = 20;

    function cancel() {
      const moving = movement !== null;
      movement = null;
      first = null;
      second = null;
      draft = null;
      gesture = null;
      if (moving) redraw();
    }

    function clearMeasurement() {
      measurement = null;
      if (measurementOutput) measurementOutput.textContent = "";
      positionClose(null);
      updateRulerButton();
    }

    function positionClose(position) {
      if (!closeButton) return;
      if (closeButton.hidden !== !position) closeButton.hidden = !position;
      if (!position) return;
      const transform = `translate(${Math.round(position.left)}px, ${Math.round(position.top)}px)`;
      if (transform !== closePosition) {
        closeButton.style.transform = transform;
        closePosition = transform;
      }
      if (position.size !== closeSize) {
        closeButton.style.width = closeButton.style.height = position.size + "px";
        closeSize = position.size;
      }
    }

    function updateRulerButton() {
      const button = buttons.get("ruler");
      if (!button) return;
      const [label, help] = tools.ruler;
      button.toggleAttribute?.("data-measurement-ready", Boolean(measurement));
      button.setAttribute("aria-label", measurement ? "Clear ruler measurement" : label);
      button.title = measurement ? "Clear ruler measurement · Delete or Escape" : label + " · " + help;
    }

    function dismissMeasurement() {
      if (!measurement) return;
      clearMeasurement();
      if (tool === "ruler") setTool("pointer");
      else redraw();
    }

    function completeMeasurement(a, b) {
      measurement = {tool: "ruler", a, b};
      cancel();
      updateRulerButton();
      const text = measurementText(measurement, tickSize());
      if (measurementOutput && text.length) measurementOutput.textContent = "Measured " + text.join(", ");
      redraw();
    }

    function measurePoint(anchor) {
      if (tool !== "ruler" || !validPoint(anchor)) return;
      if (first) {
        completeMeasurement(first, anchor);
      } else {
        clearMeasurement();
        first = anchor;
        draft = {tool, a: anchor, b: anchor};
        redraw();
      }
    }

    function setTool(value) {
      cancel();
      closeGroups();
      if (value !== "pointer") selectedId = selectedRatio = null;
      tool = value;
      for (const [key, button] of buttons) button.setAttribute("aria-pressed", String(key === value));
      for (const group of groups) group.toggleAttribute("data-selected", group.contains(buttons.get(value)));
      onMode(value !== "pointer");
      redraw();
    }

    function closeGroups(except = null) {
      for (const group of groups) {
        if (group !== except) group.open = false;
      }
    }

    function read(value) {
      try {
        const restored = JSON.parse(value || "[]");
        if (!Array.isArray(restored)) return [];
        const valid = [];
        const ids = new Set();
        for (let i = restored.length - 1; i >= 0 && valid.length < limit; i--) {
          if (!validShape(restored[i])) continue;
          const shape = restoredDrawing(restored[i], i);
          if (ids.has(shape.id)) continue;
          ids.add(shape.id);
          valid.push(shape);
        }
        return valid.reverse();
      } catch {
        return [];
      }
    }

    function save() {
      if (!contract) return;
      try {
        localStorage.setItem(suffix + contract, JSON.stringify(items));
      } catch {
        // Drawings continue to work for the current session.
      }
    }

    function setContract(value) {
      if (value === contract) return;
      contract = value;
      movement = null;
      selectedId = selectedRatio = null;
      clearMeasurement();
      history = [];
      undo.disabled = true;
      try {
        items = value ? read(localStorage.getItem(suffix + value)) : [];
      } catch {
        items = [];
      }
      setTool("pointer");
    }

    function edit(next, geometryChanged = true) {
      history.push({items, geometryChanged});
      if (history.length > 20) history.shift();
      items = next;
      if (selectedId && !items.some(shape => shape.id === selectedId)) selectedId = selectedRatio = null;
      undo.disabled = false;
      save();
      if (geometryChanged) onGeometryChange?.();
      redraw();
    }

    for (const button of mount.querySelectorAll("[data-drawing-tool]")) {
      const key = button.dataset.drawingTool;
      buttons.set(key, button);
      button.addEventListener("click", () => {
        const group = button.closest?.("[data-drawing-group]");
        if (key === "ruler" && measurement) dismissMeasurement();
        else setTool(key);
        if (key === "ruler" || fibTools.has(key)) focusChart?.();
        else group?.querySelector("summary").focus({preventScroll: true});
      });
    }
    for (const group of groups) {
      const summary = group.querySelector("summary");
      summary.addEventListener("click", () => closeGroups(group));
      group.addEventListener("keydown", event => {
        if (event.key !== "Escape" || !group.open) return;
        event.preventDefault();
        event.stopPropagation();
        group.open = false;
        summary.focus({preventScroll: true});
      });
    }
    if (groups.length) {
      document.addEventListener("pointerdown", event => {
        if (!mount.contains(event.target)) closeGroups();
      });
      mount.addEventListener("focusout", event => {
        if (!mount.contains(event.relatedTarget)) closeGroups();
      });
      document.addEventListener("nq:page-change", event => {
        if (event.detail?.page !== "market") closeGroups();
      });
    }
    undo.addEventListener("click", () => {
      if (!history.length) return;
      const previous = history.pop();
      items = previous.items;
      if (selectedId && !items.some(shape => shape.id === selectedId)) selectedId = selectedRatio = null;
      undo.disabled = !history.length;
      cancel();
      save();
      if (previous.geometryChanged) onGeometryChange?.();
      redraw();
    });
    window.addEventListener("storage", event => {
      if (!contract || (event.key !== null && event.key !== suffix + contract)) return;
      const next = read(event.newValue);
      const geometryChanged = items.length !== next.length || items.some((shape, index) => {
        const replacement = next[index];
        return shape.id !== replacement.id || shape.tool !== replacement.tool
          || anchorFields.some(key => (shape[key] || replacement[key]) && !samePoint(shape[key], replacement[key]));
      });
      items = next;
      if (selectedId && !items.some(shape => shape.id === selectedId)) selectedId = selectedRatio = null;
      history = [];
      undo.disabled = true;
      cancel();
      if (geometryChanged) onGeometryChange?.();
      redraw();
    });

    function start(anchor, point) {
      if (tool === "pointer" || !validPoint(anchor)) return false;
      gesture = {start: point, anchor, moved: false};
      if (tool === "ruler" && !first) clearMeasurement();
      if (acceptsPoints()) updateDraft(anchor);
      return true;
    }

    function updateDraft(anchor) {
      const a = first || gesture?.anchor || anchor;
      if (tool === "fibextension" && second) draft = {tool, a, b: second, c: anchor};
      else draft = twoPoints.has(tool) ? {tool, a, b: anchor} : {tool, a: anchor};
      redraw();
    }

    function acceptsPoints() {
      return shapes.has(tool) || tool === "ruler";
    }

    function move(anchor, point) {
      if (!validPoint(anchor) || !acceptsPoints() || (!gesture && !first)) return;
      if (gesture && Math.hypot(point.x - gesture.start.x, point.y - gesture.start.y) > 3) gesture.moved = true;
      if (!samePoint(draft?.c || draft?.b || draft?.a, anchor)) updateDraft(anchor);
    }

    function samePoint(a, b) {
      return a?.time === b?.time && a?.price === b?.price;
    }

    function placePoint(anchor) {
      if (!validPoint(anchor) || !acceptsPoints()) return;
      if (tool === "ruler") {
        measurePoint(anchor);
        return;
      }
      if (twoPoints.has(tool) && !first) {
        first = anchor;
        updateDraft(anchor);
        return;
      }
      if (tool === "fibextension" && !second) {
        if (first.price !== anchor.price) second = anchor;
        updateDraft(anchor);
        return;
      }
      const item = tool === "fibextension" ? {tool, a: first, b: second, c: anchor}
        : twoPoints.has(tool) ? {tool, a: first, b: anchor} : {tool, a: anchor};
      if (validShape(item)) {
        cancel();
        edit([...items, {...item, id: drawingId()}].slice(-limit));
      } else updateDraft(anchor);
    }

    function finish(anchor, point, layout) {
      if (!gesture || !validPoint(anchor)) {
        cancel();
        redraw();
        return;
      }
      if (tool === "erase") {
        const match = locate(layout, point);
        cancel();
        if (match) removeDrawing(match.shape.id);
        return;
      }
      const {anchor: origin, start, moved} = gesture;
      gesture = null;
      if (twoPoints.has(tool) && !first) {
        if (moved || Math.hypot(point.x - start.x, point.y - start.y) > 3) first = origin;
        else anchor = origin;
      }
      placePoint(anchor);
    }

    function geometry(shape, layout) {
      const tick = tickSize();
      if (geometryLayout?.layout !== layout || geometryLayout.tick !== tick) {
        geometryLayout = {layout, tick};
        geometries = new WeakMap();
      }
      if (geometries.has(shape)) return geometries.get(shape);
      let lines;
      if (fibTools.has(shape.tool)) {
        const fib = fibGeometry(shape, layout, tick);
        lines = fib.lines.map(({y, level}) => ({ratio: level.ratio, points: [fib.left, y, layout.right, y]}));
        for (let i = 1; i < fib.anchors.length; i++) lines.push({points: [...fib.anchors[i - 1], ...fib.anchors[i]]});
      } else lines = segments(shape, layout).map(points => ({points}));
      const result = {lines};
      geometries.set(shape, result);
      return result;
    }

    function handles(shape, layout) {
      const result = geometry(shape, layout);
      result.handles ??= anchorFields.filter(key => shape[key]).map(key => ({key,
        x: layout.xAtTime(shape[key].time), y: layout.y(shape[key].price)}));
      return result.handles;
    }

    function locate(layout, point) {
      if (!layout || point.x < layout.left || point.x > layout.right || point.y < layout.top
          || point.y > layout.priceBottom) return null;
      const selectedShape = lookupShape(selectedId);
      if (selectedShape && !selectedShape.locked && twoPoints.has(selectedShape.tool)) {
        const handle = handles(selectedShape, layout).find(({x, y}) => (point.x - x) ** 2 + (point.y - y) ** 2 <= 49);
        if (handle) return {shape: selectedShape, anchor: handle.key, ratio: selectedRatio};
      }
      let match = null;
      let nearest = 49;
      for (let index = items.length - 1; index >= 0; index--) {
        const shape = items[index];
        for (const {points, ratio} of geometry(shape, layout).lines) {
          const gap = distanceSquared(point.x, point.y, ...points);
          if (gap > nearest || (match && gap === nearest)) continue;
          nearest = gap;
          match = {shape, ratio};
        }
        if (nearest === 0) break;
      }
      return match;
    }

    function lookupShape(id) {
      return id ? items.find(shape => shape.id === id) : null;
    }

    function targetId(shape, ratio) {
      if (fibTools.has(shape.tool)) {
        const level = fibLevels(shape, tickSize()).find(level => level.ratio === ratio);
        return level ? JSON.stringify(["drawing", shape.id, level.ratio]) : null;
      }
      if (shape.tool === "horizontal" || ((shape.tool === "trend" || shape.tool === "trendray") && shape.a.time !== shape.b.time)) {
        return JSON.stringify(["drawing", shape.id]);
      }
      return null;
    }

    function descriptor(shape, ratio = null) {
      if (!shape) return null;
      const id = shape.id;
      const alertId = targetId(shape, ratio);
      return {id, kind: "drawing", label: tools[shape.tool][0], note: shape.note || "",
        color: shape.color || null, defaultColor: drawingColor, width: shape.width ?? (fibTools.has(shape.tool) ? 1 : 1.5),
        dash: shape.dash || "solid", locked: shape.locked === true, alertId, alertTarget: alertId,
        update: patch => updateDrawing(id, patch), remove: () => removeDrawing(id),
        resetColor: () => updateDrawing(id, {color: null}), get: () => descriptor(lookupShape(id), ratio)};
    }

    function hitTest(layout, point) {
      const hit = tool === "pointer" ? locate(layout, point) : null;
      return hit ? descriptor(hit.shape, hit.ratio) : null;
    }

    function select(id) {
      const shape = lookupShape(id);
      const next = shape?.id ?? null;
      if (next !== selectedId) {
        selectedId = next;
        selectedRatio = null;
        redraw();
      }
      return selected();
    }

    function selected() {
      return descriptor(lookupShape(selectedId), selectedRatio);
    }

    function updateDrawing(id, patch) {
      const shape = lookupShape(id);
      if (!shape || !patch) return false;
      const next = {...shape};
      if (typeof patch.note === "string") next.note = patch.note.trim().slice(0, maxNoteLength) || undefined;
      if (patch.color === null || validColor(patch.color)) next.color = patch.color?.toLowerCase();
      if (validWidth(patch.width)) next.width = patch.width;
      if (validDash(patch.dash)) next.dash = patch.dash === "solid" ? undefined : patch.dash;
      if (typeof patch.locked === "boolean") next.locked = patch.locked || undefined;
      const changed = ["note", "color", "width", "dash", "locked"].some(key => shape[key] !== next[key]);
      if (changed) edit(items.map(item => item === shape ? next : item), false);
      return changed;
    }

    function removeDrawing(id) {
      if (!lookupShape(id)) return false;
      cancel();
      edit(items.filter(shape => shape.id !== id));
      return true;
    }

    function startMove(layout, point, anchor) {
      if (tool !== "pointer" || !validPoint(anchor)) return null;
      const hit = locate(layout, point);
      if (!hit) return null;
      selectedId = hit.shape.id;
      selectedRatio = hit.ratio ?? null;
      movement = {original: hit.shape, handle: hit.anchor, anchor, point, layout, preview: null};
      redraw();
      return selected();
    }

    function moveExisting(anchor, point) {
      if (!movement || movement.original.locked || !validPoint(anchor)) return;
      const {original, point: start, anchor: origin, layout, handle, preview} = movement;
      const dx = Math.min(layout.right, Math.max(layout.left, point.x)) - start.x;
      const dy = Math.min(layout.priceBottom, Math.max(layout.top, point.y)) - start.y;
      if (!preview && Math.hypot(dx, dy) <= 3) return;
      const next = {...original};
      const tick = tickSize();
      const priceDifference = dy === 0 ? 0 : layout.pickPrice
        ? layout.pickPrice(start.y + dy) - layout.pickPrice(start.y) : anchor.price - origin.price;
      for (const key of handle ? [handle] : anchorFields) {
        if (!original[key]) continue;
        const {time, price} = original[key];
        const nextTime = original.tool === "horizontal" || dx === 0 ? time : layout.timeAtX
          ? layout.timeAtX(layout.xAtTime(time) + dx) : time + (anchor.time - origin.time);
        const nextPrice = original.tool === "vertical" || priceDifference === 0 ? price
          : window.nqChartPrices.snap(price + priceDifference, tick);
        next[key] = {time: nextTime, price: nextPrice};
      }
      if (!validShape(next)) return;
      if (!anchorFields.some(key => next[key] && !samePoint((preview || original)[key], next[key]))) return;
      movement.preview = next;
      redraw();
    }

    function finishMove(anchor, point) {
      if (!movement) return {selection: selected(), moved: false};
      moveExisting(anchor, point);
      const {original, preview} = movement;
      movement = null;
      const moved = Boolean(preview && anchorFields.some(key => preview[key] && !samePoint(original[key], preview[key])));
      if (moved) edit(items.map(shape => shape === original ? preview : shape));
      else if (preview) redraw();
      return {selection: selected(), moved};
    }

    function paint(context, layout, color, background = "#152333") {
      drawingColor = validColor(color) ? color : null;
      const ruler = draft?.tool === "ruler" ? draft : measurement;
      const editing = draft && draft.tool !== "ruler";
      if (items.length || editing) {
        const tick = tickSize();
        const rendered = movement?.preview ? items.map(item => item === movement.original ? movement.preview : item) : items;
        context.save();
        let strokeColor = null;
        let strokeWidth = null;
        let strokeDash = null;
        for (const shape of rendered) {
          if (fibTools.has(shape.tool)) continue;
          const ink = shape.color || color;
          const width = shape.width ?? 1.5;
          const dash = shape.dash || "solid";
          if (strokeColor !== ink || strokeWidth !== width || strokeDash !== dash) {
            if (strokeColor !== null) context.stroke();
            strokeColor = context.strokeStyle = ink;
            strokeWidth = context.lineWidth = width;
            strokeDash = dash;
            context.setLineDash(lineDashes[dash]);
            context.beginPath();
          }
          appendShape(shape);
        }
        if (strokeColor !== null) context.stroke();
        for (const shape of rendered) {
          if (fibTools.has(shape.tool)) paintFib(context, layout, shape, color, tick, background, false);
        }
        if (editing) {
          if (fibTools.has(draft.tool)) paintFib(context, layout, draft, color, tick, background, true);
          else {
            context.beginPath();
            context.strokeStyle = color;
            context.lineWidth = 1.2;
            context.setLineDash([4, 4]);
            appendShape(draft);
            context.stroke();
          }
        }
        for (const shape of rendered) {
          if (shape.note) paintNote(shape);
        }
        const selectedShape = rendered.find(shape => shape.id === selectedId);
        if (selectedShape) {
          context.fillStyle = background;
          context.strokeStyle = selectedShape.color || color;
          context.lineWidth = 1.5;
          context.setLineDash([]);
          for (const {x, y} of handles(selectedShape, layout)) {
            const px = !twoPoints.has(selectedShape.tool) && x < layout.left ? layout.left + 5 : x;
            if (px < layout.left || px > layout.right || y < layout.top || y > layout.priceBottom) continue;
            context.fillRect(px - 4, y - 4, 8, 8);
            context.strokeRect(px - 4, y - 4, 8, 8);
          }
        }
        context.restore();
      }
      function appendShape(shape) {
        for (const {points: [ax, ay, bx, by]} of geometry(shape, layout).lines) {
          context.moveTo(ax, ay);
          context.lineTo(bx, by);
        }
      }
      function paintNote(shape) {
        const visible = geometry(shape, layout).lines.find(({points: [a, b, c, d]}) =>
          Math.min(a, c) <= layout.right && Math.max(a, c) >= layout.left
          && Math.min(b, d) <= layout.priceBottom && Math.max(b, d) >= layout.top);
        if (!visible) return;
        const [ax, ay, bx, by] = visible.points;
        const font = window.nqAppearance?.fontSize?.(11) ?? 11;
        const height = Math.ceil(font + 7);
        if (layout.priceBottom - layout.top < height + 8) return;
        const note = shape.note.replace(/\s+/g, " ");
        context.font = `${font}px ui-monospace, monospace`;
        const width = Math.min(context.measureText(note).width + 12, layout.right - layout.left - 8);
        if (width <= 12) return;
        const left = Math.min(layout.right - width - 4, Math.max(layout.left + 4, Math.min(ax, bx) + 8));
        const top = Math.min(layout.priceBottom - height - 4, Math.max(layout.top + 4, (ay + by) / 2 - height - 4));
        context.fillStyle = background;
        context.fillRect(left, top, width, height);
        context.fillStyle = shape.color || color;
        context.textAlign = "left";
        context.textBaseline = "middle";
        context.fillText(note, left + 6, top + height / 2, width - 12);
      }
      let close = null;
      if (ruler) {
        const text = measurementText(ruler, tickSize());
        if (text.length) close = paintMeasurement(context, layout, ruler, text, color, Boolean(closeButton && ruler === measurement));
      }
      positionClose(close);
    }

    function alertLines() {
      const tick = tickSize();
      if (alertLineCache?.items === items && alertLineCache.tick === tick) return alertLineCache.lines;
      const lines = [];
      const byId = new Map();
      const priceText = value => window.nqChartPrices.format(value, tick);
      function append(shape, details, ratio = null) {
        const id = targetId(shape, ratio);
        const line = {...details, id};
        lines.push(line);
        byId.set(id, line);
        if (shape.legacyAlert) {
          const alias = ratio === null ? shape.legacyAlert : [...shape.legacyAlert, ratio];
          byId.set(JSON.stringify(alias), line);
        }
      }
      for (const shape of items) {
        const {tool, a, b} = shape;
        if (tool === "vertical" || tool === "rectangle") continue;
        const text = tools[tool][0];
        if (tool === "horizontal") {
          append(shape, {label: text + " · " + priceText(a.price), a, b: null});
          continue;
        }
        if (tool === "trend" || tool === "trendray") {
          const [start, end] = a.time <= b.time ? [a, b] : [b, a];
          if (start.time === end.time) continue;
          append(shape, {label: text + " · " + priceText(start.price) + " → " + priceText(end.price),
            a: start, b: end, extend: tool === "trendray"});
          continue;
        }
        const start = fibStart(shape);
        for (const {ratio, price, text: level} of fibLevels(shape, tick)) {
          append(shape, {label: text + " · " + level, a: {time: start, price}, b: null, start}, ratio);
        }
      }
      alertLineCache = {items, tick, lines, byId};
      return lines;
    }

    function alertLine(id) {
      alertLines();
      return alertLineCache.byId.get(id) || null;
    }

    return {start, move, finish, paint, cancel, setContract, measurePoint, acceptsPoints, placePoint, alertLines, alertLine,
      select, selected, hitTest, startMove, moveExisting, finishMove, update: updateDrawing,
      hideMeasurementClose: () => positionClose(null),
      measuring: () => tool === "ruler",
      active: () => tool !== "pointer",
      reset() {
        clearMeasurement();
        selectedId = selectedRatio = null;
        setTool("pointer");
      },
      objects() {
        const drawings = items.map(shape => ({shape, label: tools[shape.tool][0]}));
        if (measurement) drawings.push({shape: measurement, label: "Ruler measurement", transient: true});
        return drawings;
      },
      remove(shape) {
        if (shape === measurement) {
          dismissMeasurement();
          return;
        }
        return removeDrawing(typeof shape === "string" ? shape : shape?.id);
      },
      clear() {
        if (!items.length) return;
        cancel();
        edit([]);
      },
      note() {
        if (tool === "ruler") {
          if (measurement) return measurementText(measurement, tickSize()).join(" · ") + " · Delete or Esc to clear";
          return first ? "Choose point B · Esc to cancel" : tools.ruler[1];
        }
        if (fibTools.has(tool)) {
          const next = second ? "pullback" : first ? "swing end" : "swing start";
          return "Choose the " + next + (first ? " · Esc to cancel" : "");
        }
        return first ? "Choose the second point · Esc to cancel" : tools[tool][1];
      }};
  }

  window.nqChartDrawings = {create};
})();
