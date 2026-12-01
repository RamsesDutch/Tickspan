"use strict";

(() => {
  const formatters = new Map();
  const lastText = new WeakMap();

  function tickSize(value) {
    return Number.isFinite(value) && value >= 1e-10 && value <= 1e7 ? value : 0.25;
  }

  function precision(tick) {
    const [coefficient, exponent = "0"] = String(tickSize(tick)).split("e");
    return Math.min(12, Math.max(0, (coefficient.split(".")[1]?.length || 0) - Number(exponent)));
  }

  function digits(tick) {
    return Math.max(2, precision(tick));
  }

  function snap(value, tick) {
    const increment = tickSize(tick);
    const steps = Math.round(value / increment);
    if (!Number.isSafeInteger(steps)) return NaN;
    return Number((steps * increment).toFixed(precision(increment)));
  }

  function aligned(value, tick) {
    return Number.isFinite(value) && value > 0 && value === snap(value, tick);
  }

  function format(value, tick) {
    if (!Number.isFinite(value)) return "—";
    const length = digits(tick);
    if (!formatters.has(length)) {
      formatters.set(length, new Intl.NumberFormat(undefined, {
        minimumFractionDigits: length, maximumFractionDigits: length,
      }));
    }
    return formatters.get(length).format(value);
  }

  function showLast(target, quote, tick, status) {
    const known = Number.isFinite(quote?.last) && quote.last > 0;
    const fresh = known && quote.last_fresh !== false && status !== "unavailable";
    const fromBar = known && quote.last_source === "bar_close";
    const price = known ? quote.last : null;
    let labelPrice = lastText.get(target);
    if (!labelPrice || labelPrice.price !== price || labelPrice.tick !== tick) {
      labelPrice = {price, tick, text: known ? format(price, tick) : "—"};
      lastText.set(target, labelPrice);
    }
    const label = fromBar ? "Last available chart bar close" : fresh ? "Last trade"
      : known ? "Last known trade" : "Waiting for a verified last price";
    if (target.textContent !== labelPrice.text) target.textContent = labelPrice.text;
    if (target.title !== label) target.title = label;
    const caption = target.previousElementSibling;
    const captionText = fromBar ? "Bar close" : "Last";
    if (caption?.tagName === "DT" && caption.textContent !== captionText) caption.textContent = captionText;
    const state = fresh ? "live" : known ? "cached" : "waiting";
    if (target.dataset.lastState !== state) target.dataset.lastState = state;
  }

  window.nqChartPrices = {tickSize, digits, snap, aligned, format, showLast};
})();
