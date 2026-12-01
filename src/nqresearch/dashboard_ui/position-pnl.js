"use strict";

(() => {
  const chart = document.getElementById("market-workstation-chart");
  const chartReadout = chart?.querySelector(".workstation-readout");
  if (!chartReadout) return;

  const key = "nq-position-pnl-unit";
  const units = ["usd", "points", "ticks"];
  const freshFor = 15_000;
  const dollars = new Intl.NumberFormat(undefined, {style: "currency", currency: "USD", signDisplay: "exceptZero"});
  const exitDollars = new Intl.NumberFormat(undefined, {
    style: "currency", currency: "USD", currencyDisplay: "code", signDisplay: "exceptZero",
  });
  const pointFormatters = new Map();
  const ticks = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2, signDisplay: "exceptZero"});
  const whole = new Intl.NumberFormat(undefined, {maximumFractionDigits: 0});
  const priceIsValid = value => Number.isFinite(value) && value > 0;
  let source = null;
  let positions = [];
  let expires = null;
  let expiryAt = Infinity;
  let visibleRows = [];
  let openResult = null;

  function readUnit() {
    try {
      const saved = window.localStorage.getItem(key);
      if (units.includes(saved)) return saved;
    } catch {
      // The default still works in browsers that disable local storage.
    }
    return "usd";
  }

  const strip = document.createElement("section");
  strip.className = "position-pnl";
  strip.setAttribute("aria-label", "Open position profit and loss");
  strip.title = "Gross estimate before fees. Points and ticks show price movement per contract.";
  strip.hidden = true;
  strip.innerHTML = `<strong class="position-pnl-title">Open P&amp;L</strong>
    <div class="position-pnl-rows" data-pnl-rows></div>
    <label class="position-pnl-units">
      <select aria-label="Open position P&amp;L units">
        <option value="usd">USD</option>
        <option value="points">Points</option>
        <option value="ticks">Ticks</option>
      </select>
    </label>`;
  chartReadout.after(strip);
  const select = strip.querySelector("select");
  const rows = strip.querySelector("[data-pnl-rows]");
  select.value = readUnit();

  function marketSource(data) {
    if (!data?.contract || data.status === "disconnected") return null;
    const supplied = Date.parse(data.updated_at);
    const now = Date.now();
    const brokerNow = Number.isFinite(supplied) ? supplied : now;
    const providerTime = Date.parse(data.quote?.at);
    const received = Date.parse(data.quote?.received_at);
    const at = Math.min(Number.isFinite(providerTime) ? providerTime : Infinity,
      Number.isFinite(received) ? received : Infinity);
    const age = Number.isFinite(at) ? Math.max(0, brokerNow - at) : Infinity;
    const lastTime = Date.parse(data.quote?.last_at);
    const lastAge = Number.isFinite(lastTime) ? Math.max(0, brokerNow - lastTime) : age;
    const lastLive = data.quote?.last_fresh !== false && (data.status === "live" ||
      (["waiting", "stale"].includes(data.status) && data.stream_status === "live" && data.quote?.last_fresh === true));
    return {contract: data.contract, quote: data.quote, tick_size: data.tick_size, tick_value: data.tick_value,
      context: data.context_key ?? JSON.stringify([data.contract, data.revision]),
      useUntil: data.status === "live" ? now + Math.max(0, freshFor - age) : now,
      lastUseUntil: lastLive ? now + Math.max(0, freshFor - lastAge) : now};
  }

  function formatPoints(value, increment) {
    const digits = Math.min(12, window.nqChartPrices.digits(increment) + 2);
    if (!pointFormatters.has(digits)) {
      pointFormatters.set(digits, new Intl.NumberFormat(undefined, {
        maximumFractionDigits: digits, signDisplay: "exceptZero",
      }));
    }
    return pointFormatters.get(digits).format(value) + " pts";
  }

  function priceDifference(position, price) {
    return position.side === "long" ? price - position.average_price : position.average_price - price;
  }

  function grossUsd(difference, increment, tickValue, quantity) {
    if (!priceIsValid(increment) || !priceIsValid(tickValue)) return NaN;
    return difference / increment * tickValue * quantity;
  }

  function exitEstimate(position, price, increment, tickValue) {
    if (!validPosition(position) || !priceIsValid(position.average_price) || !priceIsValid(price)) return null;
    const value = grossUsd(priceDifference(position, price), increment, tickValue, position.quantity);
    return Number.isFinite(value) ? "est. " + exitDollars.format(value) : null;
  }

  function measure(position, now = Date.now()) {
    if (!source) return null;
    const {quote, tick_size: increment, tick_value: tickValue} = source;
    if (!quote || !priceIsValid(position.average_price)) return null;
    const long = position.side === "long";
    const crossed = priceIsValid(quote.bid) && priceIsValid(quote.ask) && quote.bid > quote.ask;
    const sidePrice = crossed || now >= source.useUntil ? null : long ? quote.bid : quote.ask;
    const mark = priceIsValid(sidePrice) ? sidePrice : now < source.lastUseUntil ? quote.last : null;
    if (!priceIsValid(mark)) return null;
    const difference = priceDifference(position, mark);
    const tickCount = priceIsValid(increment) ? difference / increment : NaN;
    const usd = grossUsd(difference, increment, tickValue, position.quantity);
    const value = select.value === "points" ? difference : select.value === "ticks" ? tickCount : usd;
    const formatted = !Number.isFinite(value) ? "—" : select.value === "points" ? formatPoints(value, increment)
      : select.value === "ticks" ? ticks.format(value) + " ticks" : dollars.format(value);
    return {formatted, usd, direction: value > 0 ? "profit" : value < 0 ? "loss" : "flat",
      mark, markName: priceIsValid(sidePrice) ? (long ? "Bid" : "Ask") : "Last trade"};
  }

  function validPosition(row) {
    return (row?.side === "long" || row?.side === "short") && Number.isSafeInteger(row.quantity) && row.quantity > 0;
  }

  function label(position) {
    if (!position || !positions.some(row => row.id === position.id && row.side === position.side
      && row.quantity === position.quantity && row.average_price === position.average_price)) return null;
    const formatted = measure(position)?.formatted;
    return formatted && formatted !== "—" ? "Position avg · " + formatted : null;
  }

  function positionRow() {
    const detail = document.createElement("span");
    detail.className = "position-pnl-row";
    const heading = document.createElement("span");
    const amount = document.createElement("strong");
    const mark = document.createElement("span");
    detail.append(heading, amount, mark);
    return {detail, heading, amount, mark, position: null};
  }

  function scheduleExpiry(next, now) {
    if (next === expiryAt) return;
    if (expires !== null) window.clearTimeout(expires);
    expires = null;
    expiryAt = next;
    if (Number.isFinite(next)) expires = window.setTimeout(() => {
      expires = null;
      expiryAt = Infinity;
      render();
    }, next - now);
  }

  function render() {
    if (!positions.length && !visibleRows.length) return;
    let labelsChanged = visibleRows.length !== positions.length;
    if (labelsChanged) {
      visibleRows = positions.map((_, index) => visibleRows[index] ?? positionRow());
      rows.replaceChildren(...visibleRows.map(row => row.detail));
      strip.hidden = !visibleRows.length;
    }
    const now = Date.now();
    let totalUsd = 0;
    positions.forEach((position, index) => {
      const row = visibleRows[index];
      const previous = row.position;
      if (previous?.side !== position.side || previous?.quantity !== position.quantity) {
        row.heading.textContent = (position.side === "long" ? "Long" : "Short") + " × " + whole.format(position.quantity);
        labelsChanged = true;
      }
      if (previous?.id !== position.id || previous?.average_price !== position.average_price) labelsChanged = true;
      row.position = position;
      const pnl = measure(position, now);
      totalUsd += pnl?.usd ?? NaN;
      const amount = pnl?.formatted ?? "—";
      const direction = pnl?.direction ?? "flat";
      if (row.amount.textContent !== amount) {
        row.amount.textContent = amount;
        labelsChanged = true;
      }
      if (row.amount.dataset.direction !== direction) row.amount.dataset.direction = direction;
      const mark = pnl ? pnl.markName + " " + window.nqChartPrices.format(pnl.mark, source.tick_size) : "Live mark unavailable";
      if (row.mark.textContent !== mark) row.mark.textContent = mark;
    });
    const nextOpen = visibleRows.length && source ? {
      context: source.context, value: Number.isFinite(totalUsd) ? totalUsd : null,
    } : null;
    const openChanged = nextOpen?.context !== openResult?.context || nextOpen?.value !== openResult?.value;
    if (openChanged) openResult = nextOpen;
    if (labelsChanged || openChanged) document.dispatchEvent(new CustomEvent("nq:position-pnl-change"));
    scheduleExpiry(visibleRows.length && source ? Math.min(
      source.useUntil > now ? source.useUntil : Infinity,
      source.lastUseUntil > now ? source.lastUseUntil : Infinity,
    ) : Infinity, now);
  }

  document.addEventListener("nq:market-source", event => {
    const next = marketSource(event.detail);
    if (next?.context !== source?.context || next?.contract !== source?.contract) positions = [];
    source = next;
    render();
  });
  document.addEventListener("nq:working-orders", event => {
    const data = event.detail;
    if (data?.contract_id && data.contract_id !== source?.contract) return;
    positions = data?.contract_id && Array.isArray(data.positions) ? data.positions.filter(validPosition) : [];
    render();
  });
  select.addEventListener("change", () => {
    try {
      window.localStorage.setItem(key, select.value);
    } catch {
      // The selection applies to this window even if storage is unavailable.
    }
    render();
  });
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) {
      select.value = readUnit();
      render();
    }
  });
  document.addEventListener("visibilitychange", render);
  window.nqPositionPnl = {label, exitEstimate, openUsd: () => openResult};
})();
