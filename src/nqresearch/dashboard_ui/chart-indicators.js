"use strict";

const ChartIndicatorEngine = (() => {
  const finite = Number.isFinite;
  const number = value => finite(value) ? value : NaN;
  const truthy = value => value === true || (finite(value) && value !== 0);
  const missing = value => value === null || value === undefined || Number.isNaN(value);
  const hasAlpha = /^#[0-9a-f]{6}(?:[0-9a-f]{2})?$/i;
  const maxTextLength = 4096;
  // The importer also limits each compiled program to 512 expression nodes.
  const maxCachedExpressions = 512;
  const combinedSource = {
    hl2: ["high", "low"],
    hlc3: ["high", "low", "close"],
    ohlc4: ["open", "high", "low", "close"],
    hlcc4: ["high", "low", "close", "close"],
  };
  const operators = {
    sub: (left, right) => number(left) - number(right),
    mul: (left, right) => number(left) * number(right),
    div: (left, right) => right === 0 ? NaN : number(left) / number(right),
    mod: (left, right) => number(left) - number(right) * Math.floor(number(left) / number(right)),
    max: (left, right) => Math.max(number(left), number(right)),
    min: (left, right) => Math.min(number(left), number(right)),
  };
  const comparisons = {
    ">": (left, right) => left > right,
    "<": (left, right) => left < right,
    ">=": (left, right) => left >= right,
    "<=": (left, right) => left <= right,
    "==": (left, right) => left === right,
    "!=": (left, right) => left !== right,
  };
  const expressionFields = ["left", "right", "input", "test", "yes", "no", "transparency"];

  function smooth(series, alpha, seedSize) {
    const output = new Float64Array(series.length);
    let value = NaN;
    let seed = 0;
    let count = 0;
    for (let index = 0; index < series.length; index++) {
      const current = series[index];
      if (finite(current)) {
        if (finite(value)) value += alpha * (current - value);
        else {
          seed += current;
          count++;
          if (count === seedSize) value = seed / seedSize;
        }
      }
      output[index] = number(value);
    }
    return output;
  }

  function rolling(series, length, kind) {
    const output = new Float64Array(series.length);
    const window = new Float64Array(length);
    const weight = (length * (length + 1)) / 2;
    let center = NaN;
    let count = 0;
    let cursor = 0;
    let total = 0;
    let weighted = 0;
    let mean = 0;
    let deviation = 0;

    for (let index = 0; index < series.length; index++) {
      const sample = series[index];
      if (finite(sample)) {
        if (!finite(center)) center = sample;
        const value = sample - center;
        if (count === length) {
          const oldest = window[cursor];
          weighted -= total;
          total -= oldest;
          if (length > 1) {
            const reducedMean = mean + (mean - oldest) / (length - 1);
            deviation -= (oldest - mean) * (oldest - reducedMean);
            mean = reducedMean;
          } else {
            mean = deviation = 0;
          }
        } else count++;
        window[cursor] = value;
        cursor = (cursor + 1) % length;
        total += value;
        weighted += count * value;
        const delta = value - mean;
        mean += delta / count;
        deviation += delta * (value - mean);
      }
      let result = NaN;
      if (count === length) {
        if (kind === "sma") result = center + total / length;
        else if (kind === "wma") result = center + weighted / weight;
        else result = Math.sqrt(Math.max(0, deviation / length));
      }
      output[index] = number(result);
    }
    return output;
  }

  function extremum(series, length, highest) {
    const output = new Float64Array(series.length);
    const queue = new Int32Array(series.length);
    let head = 0;
    let tail = 0;
    for (let index = 0; index < series.length; index++) {
      while (head < tail && queue[head] <= index - length) head++;
      const value = series[index];
      if (finite(value)) {
        while (head < tail) {
          const previous = series[queue[tail - 1]];
          if (highest ? previous > value : previous < value) break;
          tail--;
        }
        queue[tail++] = index;
      }
      output[index] = head < tail ? series[queue[head]] : NaN;
    }
    return output;
  }

  function trueRange(bars) {
    return Float64Array.from(bars, (bar, index) => {
      const previousClose = bars[index - 1]?.close;
      const range = bar.high - bar.low;
      return finite(previousClose)
        ? Math.max(range, Math.abs(bar.high - previousClose), Math.abs(bar.low - previousClose))
        : range;
    });
  }

  function relativeStrength(series, length) {
    const gains = new Float64Array(series.length);
    const losses = new Float64Array(series.length);
    let previous = NaN;
    for (let index = 0; index < series.length; index++) {
      const value = series[index];
      const change = finite(value) ? value - previous : NaN;
      gains[index] = Math.max(0, change);
      losses[index] = Math.max(0, -change);
      if (finite(value)) previous = value;
    }
    const up = smooth(gains, 1 / length, length);
    const down = smooth(losses, 1 / length, length);
    return Float64Array.from(up, (gain, index) => {
      const loss = down[index];
      return !finite(gain) || !finite(loss) ? NaN : loss === 0 ? 100 : 100 - 100 / (1 + gain / loss);
    });
  }

  function evaluator(bars, options = {}) {
    const cache = new Map();
    const dynamicCache = new Map();
    const clockUsage = new WeakMap();
    const keys = new WeakMap();
    const {variables = {}, interval, version = 5} = options;
    let now = Number.isFinite(options.now) ? options.now : Date.now();
    let ranges = null;
    const blank = () => new Float64Array(bars.length).fill(NaN);

    function definition(name) {
      return Object.hasOwn(variables, name) ? variables[name] : null;
    }

    function clockDependent(expression) {
      if (!expression || typeof expression !== "object") return false;
      if (clockUsage.has(expression)) return clockUsage.get(expression);
      clockUsage.set(expression, false);
      const depends = (expression.op === "source" && expression.name === "timenow")
        || (expression.op === "ref" && clockDependent(definition(expression.name)))
        || expressionFields.some(field => clockDependent(expression[field]));
      clockUsage.set(expression, depends);
      return depends;
    }

    function binary(expression, operator, numeric) {
      const left = evaluate(expression.left);
      const right = evaluate(expression.right);
      const result = (value, index) => operator(value, right[index]);
      return numeric ? Float64Array.from(left, (value, index) => number(result(value, index)))
        : Array.from(left, result);
    }

    function colorAlpha(base, alpha) {
      if (typeof base !== "string" || !hasAlpha.test(base) || !finite(alpha) || alpha < 0 || alpha > 100) return NaN;
      const rgb = base.slice(0, 7);
      return alpha === 0 ? rgb : rgb + Math.round(255 * (1 - alpha / 100)).toString(16).padStart(2, "0");
    }

    function add(left, right) {
      if (typeof left === "string" && typeof right === "string") {
        return left.length + right.length <= maxTextLength ? left + right : NaN;
      }
      return number(number(left) + number(right));
    }

    function calculate(expression) {
      const {op, length} = expression;
      if (op === "source") {
        const name = expression.name;
        if (Object.hasOwn(combinedSource, name)) {
          const names = combinedSource[name];
          return Float64Array.from(bars, bar => names.reduce((sum, key) => sum + number(bar[key]), 0) / names.length);
        }
        if (["open", "high", "low", "close", "volume"].includes(name)) {
          return Float64Array.from(bars, bar => number(bar[name]));
        }
        if (name === "time_close") return Float64Array.from(bars, bar => barClose(bar, interval));
        if (name === "timenow") return new Float64Array(bars.length).fill(now);
        return blank();
      }
      if (op === "ref") return evaluate(definition(expression.name));
      if (op === "constant") {
        if (typeof expression.value === "boolean" || typeof expression.value === "string") {
          if (typeof expression.value === "string" && expression.value.length > maxTextLength) return blank();
          return Array(bars.length).fill(expression.value);
        }
        return new Float64Array(bars.length).fill(number(expression.value));
      }
      if (Object.hasOwn(operators, op)) {
        return binary(expression, operators[op], true);
      }
      if (op === "add") return binary(expression, add);
      if (Object.hasOwn(comparisons, op)) return binary(expression, (left, right) =>
        missing(left) || missing(right) ? (version < 6 && op !== "==" && op !== "!=" ? NaN : false)
          : comparisons[op](left, right));
      if (op === "and" || op === "or") return binary(expression, (left, right) =>
        op === "and" ? truthy(left) && truthy(right) : truthy(left) || truthy(right));
      if (op === "if") {
        const test = evaluate(expression.test);
        const yes = evaluate(expression.yes);
        const no = evaluate(expression.no);
        return Array.from(test, (value, index) => truthy(value) ? yes[index] : no[index]);
      }
      if (op === "color_alpha") {
        const transparency = evaluate(expression.transparency);
        return Array.from(evaluate(expression.input), (value, index) => colorAlpha(value, transparency[index]));
      }
      if (op === "history") {
        const {offset} = expression;
        if (!Number.isSafeInteger(offset) || offset < 0 || offset > 6000) return blank();
        const values = evaluate(expression.input);
        return Array.from(values, (_, index) => index < offset ? NaN : values[index - offset]);
      }
      if (op === "not") return Array.from(evaluate(expression.input), value => !truthy(value));
      if (op === "floor") return Float64Array.from(evaluate(expression.input), value => Math.floor(number(value)));
      if (op === "tostring") return Array.from(evaluate(expression.input), value => missing(value) ? "NaN" : String(value));
      if (!Number.isInteger(length) || length < 1 || length > 6000) return blank();
      if (op === "atr") return smooth(ranges ??= trueRange(bars), 1 / length, length);
      const input = evaluate(expression.input);
      if (op === "ema") return smooth(input, 2 / (length + 1), 1);
      if (op === "rma") return smooth(input, 1 / length, length);
      if (op === "rsi") return relativeStrength(input, length);
      if (op === "highest" || op === "lowest") return extremum(input, length, op === "highest");
      if (op === "sma" || op === "wma" || op === "stdev") return rolling(input, length, op);
      return blank();
    }

    function evaluate(expression) {
      if (!expression || typeof expression !== "object") return blank();
      if (!keys.has(expression)) keys.set(expression, JSON.stringify(expression));
      const key = keys.get(expression);
      const expressions = clockDependent(expression) ? dynamicCache : cache;
      if (expressions.has(key)) return expressions.get(key);
      const values = calculate(expression);
      if (expressions.size < maxCachedExpressions) expressions.set(key, values);
      return values;
    }

    evaluate.clockDependent = clockDependent;
    evaluate.setNow = timestamp => {
      if (now === timestamp || !finite(timestamp)) return;
      now = timestamp;
      dynamicCache.clear();
    };
    return evaluate;
  }

  function barClose(bar, interval) {
    const start = number(bar.time ?? Date.parse(bar.at));
    const match = /^([1-9][0-9]{0,3})(s|m|h|d|w|mo)$/.exec(interval);
    if (!finite(start) || !match) return NaN;
    const size = Number(match[1]);
    const unit = match[2];
    if (unit !== "mo") return start + size * {s: 1000, m: 60_000, h: 3_600_000, d: 86_400_000, w: 604_800_000}[unit];
    const close = new Date(start);
    const day = close.getUTCDate();
    close.setUTCDate(1);
    close.setUTCMonth(close.getUTCMonth() + size);
    const endOfMonth = new Date(close);
    endOfMonth.setUTCMonth(endOfMonth.getUTCMonth() + 1, 0);
    close.setUTCDate(Math.min(day, endOfMonth.getUTCDate()));
    return close.getTime();
  }

  const markerRadii = {tiny: 3, small: 4, normal: 5, large: 6, huge: 7};

  function paintMarkers(context, layout, plot) {
    const {values, color, location, shape, size, opacity = 1} = plot;
    const {x, y, rows, first, top, priceBottom} = layout;
    const radius = markerRadii[size] ?? markerRadii.small;
    const above = location === "abovebar";
    const direction = above ? -1 : 1;
    context.fillStyle = color;
    context.globalAlpha = opacity;
    for (const [index, bar] of rows.entries()) {
      if (!truthy(values[index + first])) continue;
      const px = x(index);
      const py = y(above ? bar.high : bar.low) + direction * (radius + 3);
      if (py - radius < top || py + radius > priceBottom) continue;
      context.beginPath();
      if (shape === "diamond") {
        context.moveTo(px, py - radius);
        context.lineTo(px + radius, py);
        context.lineTo(px, py + radius);
        context.lineTo(px - radius, py);
        context.closePath();
      } else if (shape === "triangleup" || shape === "triangledown") {
        const sign = shape === "triangleup" ? 1 : -1;
        context.moveTo(px, py - radius * sign);
        context.lineTo(px + radius, py + radius * sign);
        context.lineTo(px - radius, py + radius * sign);
        context.closePath();
      } else if (shape === "square") context.rect(px - radius, py - radius, radius * 2, radius * 2);
      else context.arc(px, py, radius, 0, Math.PI * 2);
      context.fill();
    }
  }

  return {barClose, evaluator, paintMarkers, truthy};
})();

if (typeof module !== "undefined" && module.exports) module.exports = ChartIndicatorEngine;

(() => {
  if (typeof document === "undefined") return;
  const chart = document.getElementById("market-workstation-chart");
  const csrf = document.querySelector('meta[name="nq-csrf"]')?.content;
  if (!chart || !csrf) return;

  const prefKey = "nq-market-indicator-preferences";
  const revisionKey = "nq-market-indicator-library";
  const colorPattern = /^#[0-9a-f]{6}$/i;
  const defaultColors = ["#5bbce5", "#f5b964", "#cf9cfa", "#60dfb5", "#fb9fb3", "#e7da83"];
  const names = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2});
  const maxSourceBytes = 16_384;
  const pineTokens = /(?<directive>\/\/@version\s*=[^\n]*)|(?<comment>\/\/[^\n]*)|(?<string>"(?:[^"\\\n]|\\[^\n])*"?|'(?:[^'\\\n]|\\[^\n])*'?)|(?<number>#[0-9a-fA-F]{6,8}\b|\b[0-9]+(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?\b|\.[0-9]+(?:[eE][+-]?[0-9]+)?)|(?<word>\b[A-Za-z_][\w.]*)/g;
  const pineKeywords = new Set(["and", "bool", "color", "const", "else", "false", "float", "for", "if", "in",
    "int", "na", "not", "or", "string", "switch", "to", "true", "var", "varip", "while"]);
  const pineSeries = new Set(["bar_index", "close", "high", "hl2", "hlc3", "hlcc4", "low", "ohlc4", "open", "time", "volume"]);
  const savedPref = new Map();
  const surfaces = new Map();
  const tableColor = /^#[0-9a-f]{6}(?:[0-9a-f]{2})?$/i;
  const tablePositions = new Set([
    "top_left", "top_center", "top_right", "middle_left", "middle_center", "middle_right",
    "bottom_left", "bottom_center", "bottom_right",
  ]);
  const tableSizes = new Set(["tiny", "small", "normal", "large", "huge"]);
  const tableNodes = new Map();
  let catalog = [];
  let example = "";
  let operation = false;
  let request = 0;
  let fileRead = 0;
  let activeOverlays = [];
  let activeTables = [];
  let activePanes = [];
  let overlayReadouts;
  let overlayKey;
  let evaluatedBars;
  let evaluatedInterval;
  let evaluators = new WeakMap();
  let evaluatedPlots = new WeakMap();
  let tableLayer;
  let tableTimer;
  let lastTableLayout;
  let tableBounds;
  let tableFrame;

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  const dialog = make("dialog", "indicator-dialog");
  dialog.setAttribute("aria-labelledby", "chart-indicators-title");
  dialog.innerHTML = `
    <div class="dialog-content">
      <header class="indicator-dialog-heading">
        <div>
          <h2 id="chart-indicators-title">Indicators</h2>
          <p>Import a supported Pine v5 or v6 indicator to calculate on the active chart’s bars.</p>
        </div>
        <button type="button" data-indicators="close" class="secondary-button">Close</button>
      </header>
      <section class="indicator-library" aria-labelledby="indicator-library-title">
        <h3 id="indicator-library-title">Your indicators</h3>
        <div data-indicators="library" class="indicator-library-list"></div>
      </section>
      <form data-indicators="import" class="indicator-import">
        <div class="indicator-import-heading">
          <label for="chart-indicator-source">Pine Script source</label>
          <button type="button" data-indicators="example" class="secondary-button" disabled>Load example</button>
        </div>
        <label class="indicator-file">
          Upload a Pine file
          <input type="file" data-indicators="file" accept=".pine,.txt,text/plain,application/octet-stream">
        </label>
        <div class="indicator-editor">
          <div class="indicator-editor-gutter" aria-hidden="true">
            <pre data-indicators="line-numbers"></pre>
          </div>
          <div class="indicator-editor-surface">
            <div class="indicator-editor-preview" data-indicators="preview" aria-hidden="true">
              <pre data-indicators="highlighted-source"></pre>
            </div>
            <textarea id="chart-indicator-source" data-indicators="source" rows="8" maxlength="16384" wrap="off"
              autocomplete="off" autocapitalize="off" spellcheck="false" required
              aria-describedby="chart-indicator-message" placeholder="Paste the source from TradingView’s Pine Editor"></textarea>
          </div>
        </div>
        <p id="chart-indicator-message" data-indicators="message" class="feedback" role="status" hidden></p>
        <button type="submit" data-indicators="submit" class="primary-button">Import and show</button>
      </form>
    </div>`;
  document.body.append(dialog);
  const field = name => dialog.querySelector('[data-indicators="' + name + '"]');
  const source = field("source");
  const library = field("library");
  const highlightedSource = field("highlighted-source");
  const lineNumbers = field("line-numbers");
  const preview = field("preview");

  function syncSourceScroll() {
    highlightedSource.style.transform = `translate(${-source.scrollLeft}px, ${-source.scrollTop}px)`;
    lineNumbers.style.transform = `translateY(${-source.scrollTop}px)`;
    preview.style.right = `${source.offsetWidth - source.clientWidth}px`;
    preview.style.bottom = `${source.offsetHeight - source.clientHeight}px`;
  }

  function renderSource() {
    const code = source.value;
    const output = document.createDocumentFragment();
    let offset = 0;
    for (const token of code.matchAll(pineTokens)) {
      const [value] = token;
      const end = token.index + value.length;
      if (offset < token.index) output.append(code.slice(offset, token.index));
      const {directive, comment, string, number, word} = token.groups;
      let kind = directive ? "directive" : comment ? "comment" : string ? "string" : number ? "number" : "";
      if (word) {
        if (pineKeywords.has(word)) kind = "keyword";
        else if (pineSeries.has(word)) kind = "series";
        else if (/^\s*\(/.test(code.slice(end)) || word.includes(".")) kind = "call";
      }
      output.append(kind ? make("span", "pine-token-" + kind, value) : value);
      offset = end;
    }
    output.append(code.slice(offset) + "\n");
    highlightedSource.replaceChildren(output);
    const lines = code.split("\n").length;
    lineNumbers.textContent = Array.from({length: lines}, (_, index) => index + 1).join("\n");
    syncSourceScroll();
  }

  function setSource(code) {
    source.value = code;
    source.scrollTop = source.scrollLeft = 0;
    renderSource();
  }

  source.addEventListener("scroll", syncSourceScroll);
  if (typeof ResizeObserver === "function") new ResizeObserver(syncSourceScroll).observe(source);
  setSource("");

  function preference(id) {
    if (savedPref.has(id)) return savedPref.get(id);
    let value = {};
    try {
      value = JSON.parse(window.localStorage.getItem(prefKey + "." + id) || "{}") || {};
    } catch {
      // The dialog and chart work with temporary preferences if storage is unavailable.
    }
    savedPref.set(id, value);
    return value;
  }

  function storePreference(id, value) {
    savedPref.set(id, value);
    try {
      window.localStorage.setItem(prefKey + "." + id, JSON.stringify(value));
    } catch {
      // Keep the preference for this window.
    }
  }

  function defaultColor(plot, index) {
    return colorPattern.test(plot.color) ? plot.color : defaultColors[index % defaultColors.length];
  }

  function plotColor(id, plot, index) {
    const custom = preference(id).colors?.[index];
    return colorPattern.test(custom) ? custom : defaultColor(plot, index);
  }

  function plotStyle(id, index) {
    const style = preference(id).lines?.[index];
    return {note: typeof style?.note === "string" ? style.note.slice(0, 160) : "",
      width: Number.isFinite(style?.width) && style.width >= 1 && style.width <= 8 ? style.width : null,
      dash: ["solid", "dashed", "dotted"].includes(style?.dash) ? style.dash : null,
      hidden: style?.hidden === true};
  }

  function storePlotStyle(id, index, style, color) {
    const current = preference(id);
    const colors = {...current.colors};
    if (color === null) delete colors[index];
    else if (colorPattern.test(color)) colors[index] = color;
    const next = {...current, colors, lines: {...current.lines, [index]: style}};
    if (JSON.stringify(current) === JSON.stringify(next)) return;
    storePreference(id, next);
    if (dialog.open) renderLibrary();
    changed();
  }

  function findPricePlot(alertId) {
    if (typeof alertId !== "string" || !alertId.startsWith("pine:")) return null;
    const end = alertId.lastIndexOf(":");
    const suffix = alertId.slice(end + 1);
    if (end <= 4 || !/^[0-9]+$/.test(suffix)) return null;
    const indicator = activeOverlays.find(item => item.id === alertId.slice(5, end));
    const index = Number(suffix);
    const plot = indicator?.plots[index];
    if (!plot || plot.kind === "shape") return null;
    const style = plotStyle(indicator.id, index);
    return style.hidden ? null : {indicator, plot, index, style};
  }

  function lineTarget(alertId) {
    const found = findPricePlot(alertId);
    if (!found) return null;
    const {indicator, plot, index, style} = found;
    const {id} = indicator;
    const update = (patch, color) => {
      const current = findPricePlot(alertId);
      if (current) storePlotStyle(id, index, {...current.style, ...patch}, color);
    };
    const customColor = preference(id).colors?.[index];
    return {id: alertId, alertId, label: indicator.title + " · " + plot.title, kind: "indicator",
      note: style.note, width: style.width ?? plot.width, dash: style.dash ?? plot.dash ?? "solid",
      color: colorPattern.test(customColor) ? customColor : null, defaultColor: defaultColor(plot, index),
      get: () => lineTarget(alertId),
      update(patch) {
        const options = {};
        if (typeof patch.note === "string") options.note = patch.note.slice(0, 160);
        if (Number.isFinite(patch.width) && patch.width >= 1 && patch.width <= 8) options.width = patch.width;
        if (["solid", "dashed", "dotted"].includes(patch.dash)) options.dash = patch.dash;
        update(options, patch.color);
      },
      resetColor: () => update({}, null),
      remove: () => update({hidden: true}),
    };
  }

  function changed() {
    const active = catalog.filter(indicator => preference(indicator.id).hidden !== true);
    activeOverlays = active.filter(indicator => indicator.overlay);
    activeTables = active.filter(indicator => indicator.tables?.length);
    activePanes = active.filter(indicator => !indicator.overlay);
    evaluatedPlots = new WeakMap();
    const button = chart.querySelector("[data-chart-indicators-open]");
    if (button) button.textContent = active.length ? "Indicators (" + active.length + ")" : "Indicators";
    document.dispatchEvent(new CustomEvent("nq:indicators-change"));
  }

  function reply(message, error = false) {
    const status = field("message");
    status.textContent = message;
    status.hidden = !message;
    status.classList.toggle("problem", error);
    if (!error) source.removeAttribute("aria-invalid");
  }

  async function api(path, body) {
    const headers = {"Accept": "application/json", "X-NQ-CSRF": csrf};
    const options = {cache: "no-store", headers};
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      options.method = "POST";
      options.body = JSON.stringify(body);
    }
    if (typeof AbortSignal.timeout === "function") options.signal = AbortSignal.timeout(6000);
    try {
      const response = await fetch("/api/indicators" + path, options);
      const result = await response.json();
      if (!response.ok) return {error: result.error || "The indicator request was rejected."};
      return result;
    } catch {
      return {error: "The indicator library is unavailable. Check the local dashboard connection."};
    }
  }

  function setOperation(active) {
    operation = active;
    field("submit").disabled = active;
    field("example").disabled = active || !example;
    field("file").disabled = active;
    source.readOnly = active;
    library.setAttribute("aria-busy", String(active));
    for (const button of library.querySelectorAll("[data-indicator-remove]")) button.disabled = active;
  }

  function renderLibrary() {
    if (!catalog.length) {
      library.replaceChildren(make("p", "indicator-location", "No indicators imported."));
      return;
    }
    library.replaceChildren(...catalog.map(indicator => {
      const {id, title, overlay, plots} = indicator;
      const row = make("article", "indicator-definition");
      const header = make("header", "indicator-definition-heading");
      const info = make("div");
      info.append(make("h4", "", title), make("p", "indicator-location", overlay ? "Price overlay" : "Separate pane"));
      const show = make("label", "indicator-toggle");
      const toggle = make("input");
      toggle.type = "checkbox";
      toggle.checked = preference(id).hidden !== true;
      toggle.setAttribute("aria-label", "Show " + title);
      toggle.addEventListener("change", () => {
        storePreference(id, {...preference(id), hidden: !toggle.checked});
        changed();
      });
      show.append(toggle, make("span", "", "Show"));
      const remove = make("button", "secondary-button", "Remove");
      remove.type = "button";
      remove.disabled = operation;
      remove.setAttribute("data-indicator-remove", "");
      remove.setAttribute("aria-label", "Remove " + title);
      remove.addEventListener("click", () => removeIndicator(indicator));
      header.append(info, show, remove);
      const swatches = make("div", "indicator-swatches");
      plots.forEach((plot, index) => {
        if (overlay && plot.kind !== "shape" && plotStyle(id, index).hidden) {
          const restore = make("button", "secondary-button", "Show " + plot.title);
          restore.type = "button";
          restore.addEventListener("click", () => storePlotStyle(id, index, {...plotStyle(id, index), hidden: false}));
          swatches.append(restore);
          return;
        }
        const label = make("label", "indicator-swatch");
        const control = make("input");
        control.type = "color";
        control.value = plotColor(id, plot, index);
        control.setAttribute("aria-label", title + ", " + plot.title + " color");
        control.addEventListener("change", () => {
          const author = preference(id);
          storePreference(id, {...author, colors: {...author.colors, [index]: control.value}});
          reset.hidden = false;
          changed();
        });
        label.append(control, make("span", "", plot.title));
        swatches.append(label);
      });
      const reset = make("button", "indicator-reset", "Reset colors");
      reset.type = "button";
      reset.hidden = !Object.keys(preference(id).colors || {}).length;
      reset.addEventListener("click", () => {
        storePreference(id, {...preference(id), colors: {}});
        renderLibrary();
        changed();
      });
      row.append(header, swatches, reset);
      return row;
    }));
  }

  async function refresh() {
    const index = ++request;
    const result = await api("");
    if (index !== request) return;
    if (result.error) {
      if (dialog.open) reply(result.error, true);
      return;
    }
    catalog = result.indicators;
    example = result.example;
    field("example").disabled = operation || !example;
    if (dialog.open) renderLibrary();
    changed();
  }

  function notifyLibrary() {
    try {
      window.localStorage.setItem(revisionKey, Date.now() + "-" + Math.random());
    } catch {
      // Other windows still refresh on opening the dialog.
    }
  }

  async function removeIndicator(indicator) {
    if (operation || !window.confirm('Remove "' + indicator.title + '" from the indicator library?')) return;
    setOperation(true);
    reply("");
    const result = await api("/remove", {id: indicator.id});
    setOperation(false);
    if (result.error) {
      reply(result.error, true);
      return;
    }
    request++;
    catalog = catalog.filter(item => item.id !== result.id);
    renderLibrary();
    changed();
    notifyLibrary();
    reply("Indicator removed.");
  }

  field("import").addEventListener("submit", async event => {
    event.preventDefault();
    if (operation) return;
    const code = source.value;
    if (!code.trim()) {
      reply("Choose a file or paste the Pine Script first.", true);
      return;
    }
    if (new TextEncoder().encode(code).length > maxSourceBytes) {
      reply("Use a Pine source file no larger than 16 KB.", true);
      return;
    }
    setOperation(true);
    reply("");
    const result = await api("/import", {source: code});
    setOperation(false);
    if (result.error) {
      reply(result.error, true);
      source.setAttribute("aria-invalid", "true");
      source.focus();
      return;
    }
    request++;
    const {indicator} = result;
    const previous = preference(indicator.id);
    if (previous.hidden) storePreference(indicator.id, {...previous, hidden: false});
    catalog = [...catalog.filter(item => item.id !== indicator.id), indicator];
    setSource("");
    field("file").value = "";
    renderLibrary();
    changed();
    notifyLibrary();
    reply('"' + indicator.title + '" is on the chart.');
  });

  field("file").addEventListener("change", async event => {
    const selected = ++fileRead;
    const picked = event.target.files?.[0];
    if (!picked || operation) return;
    if (picked.size > maxSourceBytes) {
      reply("Use a Pine source file no larger than 16 KB.", true);
      event.target.value = "";
      return;
    }
    try {
      const code = await picked.text();
      if (selected !== fileRead || operation) return;
      setSource(code);
      reply("");
    } catch {
      if (selected !== fileRead) return;
      reply("The selected file could not be opened.", true);
      event.target.value = "";
    }
  });

  source.addEventListener("input", () => {
    fileRead++;
    renderSource();
    reply("");
  });
  field("example").addEventListener("click", () => {
    fileRead++;
    setSource(example);
    field("file").value = "";
    reply("");
    source.focus();
  });
  field("close").addEventListener("click", () => dialog.close());
  chart.addEventListener("click", event => {
    if (!event.target.closest("[data-chart-indicators-open]")) return;
    renderLibrary();
    reply("");
    dialog.showModal();
    syncSourceScroll();
    refresh();
  });
  window.addEventListener("storage", event => {
    if (!event.key || event.key === revisionKey) refresh();
    if (!event.key || event.key.startsWith(prefKey + ".")) {
      if (event.key) savedPref.delete(event.key.slice(prefKey.length + 1));
      else savedPref.clear();
      if (dialog.open) renderLibrary();
      changed();
    }
  });

  function evaluation(indicator, bars, interval) {
    if (evaluatedBars !== bars || evaluatedInterval !== interval) {
      evaluatedBars = bars;
      evaluatedInterval = interval;
      evaluators = new WeakMap();
      evaluatedPlots = new WeakMap();
    }
    let evaluate = evaluators.get(indicator);
    if (!evaluate) {
      evaluate = ChartIndicatorEngine.evaluator(bars, {variables: indicator.variables, version: indicator.version, interval});
      evaluators.set(indicator, evaluate);
    }
    return evaluate;
  }

  function valuesFor(indicator, bars, interval) {
    const evaluate = evaluation(indicator, bars, interval);
    const cached = evaluatedPlots.get(indicator);
    if (cached) return cached;
    const plots = indicator.plots.map((plot, index) => {
      const id = indicator.id + ":" + index;
      const style = plotStyle(indicator.id, index);
      if (indicator.overlay && style.hidden) return null;
      return {id, uuid: id, title: plot.title, color: plotColor(indicator.id, plot, index), kind: plot.kind,
        shape: plot.shape, location: plot.location, size: plot.size,
        width: style.width ?? plot.width, opacity: plot.opacity ?? 1, dash: style.dash ?? plot.dash,
        values: evaluate(plot.expression)};
    });
    if (indicator.plots.every((plot, index) => !plots[index] || !evaluate.clockDependent(plot.expression))) {
      evaluatedPlots.set(indicator, plots);
    }
    return plots;
  }

  function overlays(bars, interval) {
    return activeOverlays.flatMap(indicator => valuesFor(indicator, bars, interval).filter(Boolean));
  }

  function alertLines() {
    return activeOverlays.flatMap(indicator => indicator.plots.flatMap((plot, index) =>
      plot.kind === "shape" || plotStyle(indicator.id, index).hidden ? [] : [{
        id: "pine:" + indicator.id + ":" + index, label: indicator.title + " · " + plot.title, timeframe: true,
      }]));
  }

  function alertLevel(id, bars, interval, index) {
    const found = findPricePlot(id);
    return found ? valuesFor(found.indicator, bars, interval)[found.index]?.values[index] ?? null : null;
  }

  function tableSurface(table, title) {
    const tableNode = make("table", "indicator-chart-table");
    tableNode.dataset.position = table.position;
    tableNode.setAttribute("aria-label", title);
    const body = make("tbody");
    const cells = Array.from({length: table.rows}, () => {
      const row = make("tr");
      const columns = Array.from({length: table.columns}, () => make("td"));
      row.append(...columns);
      body.append(row);
      return columns;
    });
    tableNode.append(body);
    if (tableColor.test(table.frame_color) && Number.isSafeInteger(table.frame_width)) {
      tableNode.style.border = Math.min(5, Math.max(0, table.frame_width)) + "px solid " + table.frame_color;
    }
    if (tableColor.test(table.border_color) && Number.isSafeInteger(table.border_width)) {
      tableNode.style.setProperty("--indicator-cell-border",
        Math.min(5, Math.max(0, table.border_width)) + "px solid " + table.border_color);
    }
    tableLayer.append(tableNode);
    return {table, node: tableNode, cells};
  }

  function setCell(node, text, foreground, background, size) {
    if (node.textContent !== text) node.textContent = text;
    node.style.color = typeof foreground === "string" && tableColor.test(foreground) ? foreground : "";
    node.style.backgroundColor = typeof background === "string" && tableColor.test(background) ? background : "";
    if (tableSizes.has(size)) node.dataset.textSize = size;
  }

  function stopTableTimer() {
    if (tableTimer !== undefined) {
      window.clearTimeout(tableTimer);
      tableTimer = undefined;
    }
  }

  function scheduleTableTimer(now, close) {
    if (document.hidden || !(now < close)) {
      stopTableTimer();
    } else if (tableTimer === undefined) {
      tableTimer = window.setTimeout(() => {
        stopTableTimer();
        renderTables(...lastTableLayout);
      }, 1001 - now % 1000);
    }
  }

  function renderTables(bars, layout, interval) {
    if (!layout || !bars.length || !activeTables.length) {
      stopTableTimer();
      tableFrame = null;
      if (tableLayer) tableLayer.hidden = true;
      return;
    }
    if (!tableLayer) {
      const mount = chart.querySelector(".workstation-plot");
      if (!mount) return;
      tableLayer = make("div", "indicator-chart-tables");
      mount.append(tableLayer);
    }
    if (tableLayer.hidden !== false) tableLayer.hidden = false;
    const {left, right, top, priceBottom} = layout;
    if (!tableBounds || left !== tableBounds.left || right !== tableBounds.right
        || top !== tableBounds.top || priceBottom !== tableBounds.priceBottom) {
      tableLayer.style.insetInlineStart = left + "px";
      tableLayer.style.insetBlockStart = top + "px";
      tableLayer.style.width = (right - left) + "px";
      tableLayer.style.height = (priceBottom - top) + "px";
      tableBounds = {left, right, top, priceBottom};
    }
    const sameData = tableFrame?.bars === bars && tableFrame.interval === interval && tableFrame.active === activeTables;
    if (sameData && tableFrame.clock === null) return;
    const now = Date.now();
    // Bar boundaries fall on whole seconds. Rounding up preserves Pine's
    // floor((time_close - timenow) / 1000) while sharing each second's cache.
    const clock = Math.ceil(now / 1000) * 1000;
    if (sameData && tableFrame.clock === clock) {
      scheduleTableTimer(now, tableFrame.close);
      return;
    }
    const visible = new Set();
    let timing = false;
    const index = bars.length - 1;
    for (const indicator of activeTables) {
      const evaluate = evaluation(indicator, bars, interval);
      evaluate.setNow(clock);
      const value = expression => expression ? evaluate(expression)[index] : undefined;
      for (const [tableIndex, table] of indicator.tables.entries()) {
        if (!tablePositions.has(table.position) || !Number.isSafeInteger(table.rows) || !Number.isSafeInteger(table.columns)
            || table.rows < 1 || table.columns < 1 || table.rows * table.columns > 100) continue;
        const id = indicator.id + ":" + tableIndex;
        visible.add(id);
        let surface = tableNodes.get(id);
        if (!surface || surface.table !== table) {
          surface?.node.remove();
          surface = tableSurface(table, indicator.title);
          tableNodes.set(id, surface);
        }
        let populated = false;
        const painted = new Set();
        for (const cell of table.cells) {
          const node = surface.cells[cell.row]?.[cell.column];
          if (!node) continue;
          const expressions = [cell.condition, cell.text, cell.text_color, cell.bgcolor];
          if (expressions.some(evaluate.clockDependent)) timing = true;
          if (cell.condition && !ChartIndicatorEngine.truthy(value(cell.condition))) continue;
          const text = value(cell.text);
          setCell(node, typeof text === "string" ? text : "", value(cell.text_color), value(cell.bgcolor), cell.text_size);
          painted.add(node);
          populated = true;
        }
        for (const row of surface.cells) for (const node of row) if (!painted.has(node)) setCell(node, "");
        surface.node.hidden = !populated;
      }
    }
    for (const [id, surface] of tableNodes) {
      if (visible.has(id)) continue;
      surface.node.remove();
      tableNodes.delete(id);
    }
    const close = timing ? ChartIndicatorEngine.barClose(bars[index], interval) : NaN;
    tableFrame = {bars, interval, active: activeTables, clock: timing ? clock : null, close};
    scheduleTableTimer(now, close);
  }

  function readouts(element, plots, index, current) {
    const key = plots.map(plot => [plot.id, plot.title, plot.color].join(":")).join("\n");
    if (key !== current) {
      element.replaceChildren(...plots.map(plot => {
        const item = make("div", "indicator-readout");
        const label = make("dt", "", plot.title);
        const marker = make("span", "indicator-readout-marker");
        marker.style.backgroundColor = plot.color;
        marker.setAttribute("aria-hidden", "true");
        label.prepend(marker);
        item.append(label, make("dd", "", "—"));
        return item;
      }));
    }
    for (const [plotIndex, node] of [...element.children].entries()) {
      const value = plots[plotIndex].values[index];
      const text = Number.isFinite(value) ? names.format(value) : "—";
      if (node.lastElementChild.textContent !== text) node.lastElementChild.textContent = text;
    }
    return key;
  }

  function surface(indicator, mount) {
    const section = make("section", "indicator-plot-pane");
    const labelId = "indicator-pane-" + indicator.id.replace(/[^a-z0-9-]/gi, "-");
    section.setAttribute("aria-labelledby", labelId);
    const header = make("header", "indicator-pane-header");
    const heading = make("h3", "", indicator.title);
    heading.id = labelId;
    const values = make("dl", "indicator-readouts");
    header.append(heading, values);
    const pane = make("div", "indicator-pane-chart");
    const canvas = make("canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", indicator.title + " indicator plot");
    const message = make("p", "indicator-pane-message");
    const cursor = make("div", "indicator-pane-cursor");
    cursor.hidden = true;
    cursor.setAttribute("aria-hidden", "true");
    pane.append(canvas, cursor, message);
    section.append(header, pane);
    mount.append(section);
    return {section, canvas, cursor, message, values, key: "", context: canvas.getContext("2d")};
  }

  const dashPatterns = {dashed: [6, 4], dotted: [2, 3]};
  function drawPane(pane, layout, plots, index, focused, colors) {
    if (pane.plots !== plots || pane.index !== index) {
      pane.key = readouts(pane.values, plots, index, pane.key);
      pane.plots = plots;
      pane.index = index;
    }
    const width = pane.canvas.clientWidth;
    const height = pane.canvas.clientHeight;
    if (!pane.context || !width || !height) return;
    const ratio = Math.min(2, window.devicePixelRatio || 1);
    const font = window.nqAppearance?.fontSize(11) ?? 11;
    const {background, grid, axis} = colors;
    const previous = pane.frame;
    if (!previous || previous.layout !== layout || previous.plots !== plots
        || previous.width !== width || previous.height !== height || previous.ratio !== ratio
        || previous.background !== background || previous.grid !== grid || previous.axis !== axis || previous.font !== font) {
      pane.frame = {layout, plots, width, height, ratio, background, grid, axis, font};
      paintPane(pane, pane.frame);
    }
    const {cursor} = pane;
    const px = focused && layout && pane.message.hidden ? layout.x(index) : null;
    if (px === null) {
      if (!cursor.hidden) cursor.hidden = true;
      return;
    }
    const crosshair = colors.crosshair || "#7f95a9";
    if (pane.cursorX !== px) cursor.style.transform = "translateX(" + px + "px)";
    if (pane.cursorColor !== crosshair) cursor.style.borderColor = crosshair;
    pane.cursorX = px;
    pane.cursorColor = crosshair;
    if (cursor.hidden) cursor.hidden = false;
  }

  function paintPane(pane, frame) {
    const {layout, plots, width, height, ratio, background, grid, axis, font} = frame;
    const {canvas, context, message} = pane;
    if (!layout) pane.range = null;
    if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
    }
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    if (colorPattern.test(background)) {
      context.fillStyle = background;
      context.fillRect(0, 0, width, height);
    }
    let low = Infinity;
    let high = -Infinity;
    if (layout) {
      for (const plot of plots) for (let i = layout.first; i < layout.end; i++) {
        const value = plot.values[i];
        if (!Number.isFinite(value)) continue;
        low = Math.min(low, value);
        high = Math.max(high, value);
      }
    }
    message.hidden = Number.isFinite(low) && Number.isFinite(high - low);
    if (!message.hidden) {
      message.textContent = layout ? "Waiting for more bars to calculate this indicator." : "Waiting for chart bars.";
      return;
    }
    const {left, right, first, end, x} = layout;
    const padding = Math.max((high - low) * 0.07, low === high ? Math.abs(low) * 0.02 : 0.000001, 0.000001);
    if (layout.holdScale && pane.range) ({low, high} = pane.range);
    else {
      low -= padding;
      high += padding;
      pane.range = {low, high};
    }
    const top = 9;
    const bottom = height - 10;
    const y = value => top + (high - value) / (high - low) * (bottom - top);
    context.font = `${font}px monospace`;
    context.textBaseline = "middle";
    context.lineWidth = 1;
    for (let tick = 0; tick <= 3; tick++) {
      const value = low + (high - low) * tick / 3;
      const py = y(value);
      context.strokeStyle = grid || "#253344";
      context.beginPath();
      context.moveTo(left, py);
      context.lineTo(right, py);
      context.stroke();
      context.fillStyle = axis || "#859bb1";
      context.fillText(names.format(value), right + 8, py);
    }
    context.save();
    context.beginPath();
    context.rect(left, top, right - left, bottom - top);
    context.clip();
    for (const plot of plots) {
      context.beginPath();
      context.strokeStyle = plot.color;
      context.lineWidth = plot.width;
      context.globalAlpha = plot.opacity;
      context.setLineDash(dashPatterns[plot.dash] || []);
      let prior = false;
      for (let i = first; i < end; i++) {
        const value = plot.values[i];
        if (!Number.isFinite(value)) {
          prior = false;
          continue;
        }
        if (prior) context.lineTo(x(i), y(value));
        else context.moveTo(x(i), y(value));
        prior = true;
      }
      context.stroke();
    }
    context.restore();
  }

  function showPanes(bars, layout, focus, colors = {}, interval) {
    if (!lastTableLayout || lastTableLayout[0] !== bars || lastTableLayout[1] !== layout || lastTableLayout[2] !== interval) {
      lastTableLayout = [bars, layout, interval];
    }
    renderTables(...lastTableLayout);
    const mount = document.getElementById("chart-indicator-panes");
    if (!mount) return;
    const hidden = !activeOverlays.length && !activePanes.length;
    if (mount.hidden !== hidden) mount.hidden = hidden;
    const index = focus?.index ?? (layout ? layout.end - 1 : -1);
    const upper = overlays(bars, interval).filter(plot => plot.kind !== "shape");
    if (upper.length) {
      if (!overlayReadouts) {
        overlayReadouts = make("dl", "indicator-readouts indicator-overlay-readouts");
        overlayReadouts.setAttribute("aria-label", "Chart indicator values");
        mount.prepend(overlayReadouts);
      }
      overlayKey = readouts(overlayReadouts, upper, index, overlayKey);
    } else if (overlayReadouts) {
      overlayReadouts.remove();
      overlayReadouts = null;
      overlayKey = null;
    }
    for (const [id, pane] of surfaces) {
      if (activePanes.some(indicator => indicator.id === id)) continue;
      pane.section.remove();
      surfaces.delete(id);
    }
    for (const indicator of activePanes) {
      if (!surfaces.has(indicator.id)) surfaces.set(indicator.id, surface(indicator, mount));
      drawPane(surfaces.get(indicator.id), layout, valuesFor(indicator, bars, interval), index, focus?.index != null, colors);
    }
  }

  document.addEventListener("nq:page-change", event => {
    if (event.detail?.page && event.detail.page !== "market") stopTableTimer();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopTableTimer();
  });
  window.nqChartIndicators = {overlays, showPanes, alertLines, alertLevel, lineTarget, paintMarkers: ChartIndicatorEngine.paintMarkers};
  refresh();
})();
