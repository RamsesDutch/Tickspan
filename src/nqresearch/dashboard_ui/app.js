"use strict";

const element = (id) => document.getElementById(id);
const csrf = document.querySelector('meta[name="nq-csrf"]').content;
const byMeasure = [...document.querySelectorAll("[data-measure]")];
const byRange = [...document.querySelectorAll("[data-range]")];
const canvas = element("performance-chart");
const context = canvas.getContext("2d");
const tooltip = element("chart-tooltip");
const brokerDialog = element("broker-dialog");
const accountDialog = element("connection-account-dialog");
const palette = {
  tsmom: {color: "#80e7c3", className: "momentum", dash: [], short: "Momentum"},
  donchian: {color: "#e7bd79", className: "breakout", dash: [5, 3], short: "Donchian"},
  "vol-long": {color: "#a69bea", className: "volatility", dash: [2, 3], short: "Volatility long"},
  "long-one": {color: "#93adca", className: "benchmark", dash: [9, 3, 2, 3], short: "One-contract long"},
};
const mono = '"Cascadia Code", "SFMono-Regular", Consolas, monospace';
const localDate = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric", year: "numeric", timeZone: "UTC"});
const timeOfDay = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit"});
const marketClock = new Intl.DateTimeFormat("en-GB", {hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: "UTC", hourCycle: "h23"});
const percentFormat = new Intl.NumberFormat(undefined, {style: "percent", minimumFractionDigits: 2, maximumFractionDigits: 3});
const decimalFormat = new Intl.NumberFormat(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
const integerFormat = new Intl.NumberFormat(undefined, {maximumFractionDigits: 0});
const moneyFormat = new Intl.NumberFormat(undefined, {style: "currency", currency: "USD", maximumFractionDigits: 2, minimumFractionDigits: 2});
const compactMoney = new Intl.NumberFormat(undefined, {style: "currency", currency: "USD", notation: "compact", maximumFractionDigits: 1});
const finite = (value) => typeof value === "number" && Number.isFinite(value);
const format = (formatter, value) => finite(value) ? formatter.format(value || 0) : "—";
const percent = (value) => format(percentFormat, value);
const decimal = (value) => format(decimalFormat, value);
const integer = (value) => format(integerFormat, value);
const money = (value) => format(moneyFormat, value);
const isoDate = (value) => new Date(value + "T00:00:00Z");
const displayDate = (value) => value ? localDate.format(isoDate(value)) : "—";
const seriesStyle = (id) => palette[id] || {color: "#d4e2f0", className: "", dash: [], short: id};
const selectedStyle = (id) => seriesStyle(id).short;

const research = {
  initialEquity: null,
  dates: [],
  times: [],
  series: [],
  periods: [],
  sensitivity: [],
  active: "",
  measure: "equity",
  range: "all",
  show: new Set(),
  focus: null,
  plot: null,
};

let state = null;
let online = false;
let connecting = false;
let changingGate = false;
let placing = false;
let requestIndex = 0;
let statePoll = false;
let stateETag = null;
let activePage = null;
let brokerSetup = null;
let brokerOAuthTimer = null;
let accountSwitch = null;

function node(name, value, className) {
  const child = document.createElement(name);
  if (value !== undefined) child.textContent = value;
  if (className) child.className = className;
  return child;
}

async function api(path, body, signal, conditional) {
  const init = {
    method: body === undefined ? "GET" : "POST",
    cache: "no-store",
    headers: {"Accept": "application/json", "X-NQ-CSRF": csrf},
  };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  if (signal) init.signal = signal;
  else if (body === undefined && typeof AbortSignal.timeout === "function") init.signal = AbortSignal.timeout(6000);
  if (conditional?.etag) init.headers["If-None-Match"] = conditional.etag;
  const response = await fetch("/api/" + path, init);
  if (conditional && response.status === 304) return null;
  const data = await response.json();
  if (response.ok) return conditional ? {data, etag: response.headers.get("ETag")} : data;
  const error = new Error(data.error || "The request could not be completed.");
  error.state = data.state;
  error.server = true;
  throw error;
}

function feedback(message = "", error = false) {
  showMessage("execution-feedback", message, error);
}

function showMessage(id, message = "", error = false) {
  const label = element(id);
  label.hidden = !message;
  label.textContent = message;
  label.classList.toggle("problem", error);
}

function copyState(data, ticket, render = true) {
  if (ticket !== requestIndex) return false;
  state = data;
  stateETag = null;
  online = true;
  if (render) {
    renderControl();
    syncMarketConnection();
  }
  return true;
}

function connectionLabel(id) {
  return state?.platforms.find((item) => item.id === id)?.label || id;
}

const market = {
  key: null, data: null, pending: null, timer: null,
  action: null, revision: 0, rendered: null, quoteTime: NaN, resume: false,
};
const marketNodes = Object.fromEntries([
  "status", "controls", "start", "pause", "source", "price", "bid", "ask", "spread",
  "time", "age", "note", "action-feedback",
].map(name => [name, element("market-" + name)]));
const marketStatuses = {
  disconnected: ["Disconnected", "neutral"], connecting: ["Connecting", "caution"],
  waiting: ["Waiting for quotes", "caution"], live: ["Live", "ready"], stale: ["Stale", "caution"],
  reconnecting: ["Reconnecting", "caution"], unavailable: ["Unavailable", "stopped"], paused: ["Paused", "neutral"],
};

function timeValue(value) {
  return typeof value === "string" ? Date.parse(value) : NaN;
}

function marketText(name, value) {
  const target = marketNodes[name];
  if (target.textContent !== value) target.textContent = value;
}

function renderMarket() {
  const data = market.data;
  if (!data || activePage !== "market") return;
  const previous = market.rendered;
  const action = market.action;
  const [label, style] = marketStatuses[data.status] || marketStatuses.unavailable;
  if (!previous || data.status !== previous.data.status) {
    marketText("status", label);
    marketNodes.status.className = "status-pill " + style;
  }
  if (!previous || action !== previous.action) {
    marketNodes.controls.setAttribute("aria-busy", String(Boolean(action)));
    marketText("start", action === "start" ? "Starting…" : "Start feed");
    marketText("pause", action === "pause" ? "Pausing…" : "Pause feed");
  }
  if (!previous || action !== previous.action || data.can_start !== previous.data.can_start) {
    marketNodes.start.disabled = Boolean(action) || data.can_start !== true;
  }
  if (!previous || action !== previous.action || data.can_pause !== previous.data.can_pause) {
    marketNodes.pause.disabled = Boolean(action) || data.can_pause !== true;
  }
  if (!previous || data.source !== previous.data.source || data.contract !== previous.data.contract) {
    marketText("source", [data.source, data.contract].filter(Boolean).join(" · "));
  }
  const quote = data.quote;
  const priorQuote = previous?.data.quote;
  const quotePrice = value => finite(value) ? window.nqChartPrices.format(value, data.tick_size) : "—";
  const tickChanged = !previous || data.tick_size !== previous.data.tick_size;
  if (tickChanged || data.status !== previous.data.status || quote?.last !== priorQuote?.last
      || quote?.last_fresh !== priorQuote?.last_fresh || quote?.last_source !== priorQuote?.last_source) {
    window.nqChartPrices.showLast(marketNodes.price, quote, data.tick_size, data.status);
  }
  if (tickChanged || quote?.bid !== priorQuote?.bid) marketText("bid", quotePrice(quote?.bid));
  if (tickChanged || quote?.ask !== priorQuote?.ask) marketText("ask", quotePrice(quote?.ask));
  const spread = data.status === "live" && finite(quote?.bid) && finite(quote?.ask) && quote.ask >= quote.bid
    ? quote.ask - quote.bid : null;
  if (tickChanged || spread !== previous.spread) marketText("spread", quotePrice(spread));
  if (!previous || quote?.at !== priorQuote?.at || quote?.received_at !== priorQuote?.received_at) {
    const providerTime = timeValue(quote?.at);
    market.quoteTime = finite(providerTime) ? providerTime : timeValue(quote?.received_at);
    marketText("time", finite(market.quoteTime)
      ? (finite(providerTime) ? "Quote " : "Received ") + marketClock.format(market.quoteTime) + " UTC" : "");
    if (finite(market.quoteTime)) marketNodes.time.dateTime = finite(providerTime) ? quote.at : quote.received_at;
    else marketNodes.time.removeAttribute("datetime");
  }
  const quoteTime = market.quoteTime;
  const ageSeconds = finite(quoteTime) ? Math.max(0, Math.floor((Date.now() - quoteTime) / 1000)) : null;
  marketText("age", ageSeconds === null ? "" : "· " + (ageSeconds < 60 ? ageSeconds + "s ago" : Math.floor(ageSeconds / 60) + "m ago"));
  if (!previous || data.message !== previous.data.message) {
    marketText("note", data.message || "Connect TopstepX to view futures quotes.");
  }
  market.rendered = {data, action, spread};
}

function setMarketData(data) {
  const snapshot = state?.snapshot;
  if (data.contract && (data.contract !== snapshot?.instrument
      || (data.revision != null && data.revision !== state.connection_revision))) {
    refreshState();
    return;
  }
  market.data = data;
  renderMarket();
  document.dispatchEvent(new CustomEvent("nq:market-source", {
    detail: {...data, context_key: market.key},
  }));
  if (Number.isSafeInteger(data.account_update) && data.account_update > (state?.account_update ?? -1)) refreshState();
}

function syncMarketConnection() {
  const snapshot = state?.snapshot;
  const platform = state?.platform;
  const key = JSON.stringify([platform, snapshot?.account, snapshot?.instrument, state?.connection_revision]);
  if (market.key === key) return;
  market.key = key;
  market.revision++;
  market.pending?.abort();
  marketActionFeedback();
  const connected = platform === "topstepx" && Boolean(snapshot);
  setMarketData({status: connected ? "paused" : "disconnected",
    source: connected ? connectionLabel(platform) : null, contract: connected ? snapshot.instrument : null,
    revision: state?.connection_revision, symbol: snapshot?.symbol, instrument_name: snapshot?.instrument_name,
    tick_size: snapshot?.tick_size, tick_value: snapshot?.tick_value,
    message: connected ? "The quote feed starts when you select Start feed." : "Connect TopstepX to view broker quotes.", points: []});
  scheduleMarket(0);
}

function scheduleMarket(delay) {
  window.clearTimeout(market.timer);
  if (!document.hidden && !market.action) market.timer = window.setTimeout(refreshMarket, delay);
}

async function refreshMarket() {
  if (market.pending || document.hidden || market.action) return;
  const startedAt = window.performance?.now();
  const request = new AbortController();
  market.pending = request;
  const deadline = window.setTimeout(() => request.abort(), 6000);
  const revision = market.revision;
  const current = () => market.pending === request && market.revision === revision && !document.hidden;
  try {
    const cursor = market.resume ? null : market.data?.cursor;
    market.resume = false;
    const after = Number.isSafeInteger(cursor) ? cursor : 0;
    const query = "market?after=" + after + (window.nqMarketChart?.deltaQuery() || "");
    const data = await api(query, undefined, request.signal);
    if (current()) setMarketData(data);
  } catch {
    if (current() && market.data?.status !== "disconnected") {
      setMarketData({...market.data, status: "unavailable", can_start: false, can_pause: false,
        message: "Could not update market data from the local server."});
    }
  } finally {
    window.clearTimeout(deadline);
    if (market.pending === request) {
      market.pending = null;
      const quoting = state?.platform === "topstepx" && state.snapshot && market.data?.can_pause;
      const delay = quoting ? (window.nqMarketChart?.pollDelay(startedAt) ?? 40)
        : state?.platform === "topstepx" ? 600 : 2500;
      scheduleMarket(market.revision !== revision ? 0 : delay);
    }
  }
}

function marketActionFeedback(message = "") {
  const feedback = marketNodes["action-feedback"];
  feedback.hidden = !message;
  marketText("action-feedback", message);
}

async function changeMarketFeed(action) {
  const capability = action === "start" ? "can_start" : "can_pause";
  if (market.action || market.data?.[capability] !== true) return;
  const revision = ++market.revision;
  market.pending?.abort();
  market.action = action;
  marketActionFeedback(action === "start" ? "Starting the market feed…" : "Pausing the market feed…");
  renderMarket();
  scheduleMarket(0);
  try {
    const data = await api("market/" + action, {});
    if (market.revision === revision) {
      marketActionFeedback();
      setMarketData(data);
    }
  } catch (error) {
    if (market.revision === revision) {
      marketActionFeedback(error.server ? error.message : "Could not confirm the feed action. Check the current feed status.");
      setMarketData({...market.data, can_start: false, can_pause: false});
    }
  } finally {
    market.action = null;
    renderMarket();
    scheduleMarket(0);
  }
}

const feedMenu = element("market-feed-menu");
const feedTrigger = feedMenu.querySelector("summary");
for (const action of ["start", "pause"]) element("market-" + action).addEventListener("click", () => {
  feedMenu.open = false;
  feedTrigger.focus();
  changeMarketFeed(action);
});
document.addEventListener("pointerdown", (event) => {
  if (feedMenu.open && !feedMenu.contains(event.target)) feedMenu.open = false;
});
feedMenu.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !feedMenu.open) return;
  event.preventDefault();
  feedMenu.open = false;
  feedTrigger.focus();
});

function stopMarketPolling() {
  window.clearTimeout(market.timer);
  market.pending?.abort();
  market.pending = null;
}

function resumeMarketPolling() {
  if (document.hidden) return;
  market.resume = true;
  refreshState();
  scheduleMarket(0);
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) stopMarketPolling();
  else resumeMarketPolling();
});
window.addEventListener("pagehide", stopMarketPolling);
window.addEventListener("pageshow", resumeMarketPolling);

function badge(label, kind = "neutral") {
  return node("span", label, "status-pill " + kind);
}

function setGateAppearance(on, known) {
  const label = element("gate-label");
  label.textContent = !known ? "UNAVAILABLE" : on ? "ON" : "OFF";
  label.className = "status-pill " + (!known ? "caution" : on ? "ready" : "stopped");
  element("gate-switch").checked = known && on;
  const workspaceStatus = element("workspace-order");
  workspaceStatus.hidden = !on && known;
  workspaceStatus.textContent = known ? "Orders ON" : "Check order status";
  workspaceStatus.className = "status-pill workspace-order " + (known ? "ready" : "caution");
}

function renderControl() {
  window.nqChartAccount?.update(state, online);
  const route = element("order-platform");
  const gateSwitch = element("gate-switch");
  const side = element("order-side");
  const quantity = element("order-quantity");
  const placeButton = element("place-order-button");
  const description = element("gate-description");
  const refresh = element("refresh-connections");
  const routeDetail = element("routing-detail");
  const active = Boolean(state?.armed);
  const inFlight = Boolean(state?.in_flight) || placing;
  const locked = !online || connecting || changingGate || inFlight;
  const canEnable = Boolean(state?.ready && (state.platform === "paper" || state.allow_broker_orders));

  if (!state) {
    if (!online) setGateAppearance(false, false);
    gateSwitch.disabled = true;
    description.textContent = "Waiting for the local server.";
    return;
  }

  setGateAppearance(active, online);
  if (!online) description.textContent = "The server state is unknown. Reconnect to check order placement.";
  else if (changingGate) description.textContent = "Updating order authorization…";
  else if (active && inFlight) description.textContent = "An order request is in progress. You can switch OFF now.";
  else if (active) description.textContent = "Order placement is enabled for this connection.";
  else if (inFlight) description.textContent = "Wait for the current order request to finish.";
  else if (connecting) description.textContent = "Checking the broker connection…";
  else if (state.review_required) description.textContent = state.review_required;
  else if (state.platform !== "paper" && !state.allow_broker_orders) {
    description.textContent = "Start Tickspan in Trading mode to enable this switch.";
  } else if (!canEnable) {
    description.textContent = state.connection_error || state.snapshot?.note ||
      "Check your trading account and contract in Connections & Activity.";
  } else description.textContent = "OFF blocks new orders. An order already dispatched can still fill.";

  gateSwitch.disabled = !online || changingGate || (!active && (!canEnable || connecting || inFlight));
  route.disabled = locked;
  refresh.disabled = locked || (state.platform !== "paper" && !state.snapshot);
  refresh.textContent = active ? "Refresh and switch OFF" : "Refresh connection";
  side.disabled = quantity.disabled = placeButton.disabled = locked || !active || !state.ready;
  quantity.max = String(state.max_contracts);
  synchronizeRoutes(route);
  routeDetail.textContent = state.review_required || state.connection_error || routingSummary();
  routeDetail.hidden = !routeDetail.textContent;
  window.marketOrders.renderControl(state, {
    online, locked, canPlace: !placeButton.disabled, api: marketAccountApi,
    place: placeMarketOrder, setGate, feedback, selectInstrument,
  });
  window.nqMarketInstruments.update(state, {online, locked: locked || Boolean(market.action),
    api, select: selectInstrument});
  if (activePage === "connections") {
    renderConnections(locked);
    renderActivity();
  }
  renderAccountSwitch();
}

async function selectInstrument(instrument, revision) {
  if (!online || state?.platform !== "topstepx" || connecting || changingGate || placing
      || state.in_flight || market.action) throw new Error("Wait for the current market or order action to finish.");
  const ticket = ++requestIndex;
  connecting = true;
  feedback();
  renderControl();
  try {
    const result = await api("instrument/select", {instrument, revision});
    copyState(result.state, ticket);
    if (ticket === requestIndex) setMarketData(result.market);
  } catch (error) {
    if (error.state) copyState(error.state, ticket);
    if (!error.server) throw new Error("Could not confirm the contract switch. Check the selected instrument.");
    throw error;
  } finally {
    connecting = false;
    renderControl();
    refreshState();
  }
}

async function marketAccountApi(path, body) {
  if (body === undefined) return api(path);
  return placeMarketOrder((send) => send(path, body));
}

async function placeMarketOrder(work) {
  if (placing || connecting || changingGate) throw new Error("Another order action is in progress.");
  const ticket = ++requestIndex;
  placing = true;
  let confirmed = false;
  try {
    const pending = work(api);
    renderControl();
    const data = await pending;
    if (data.state) confirmed = copyState(data.state, ticket, false);
    return data;
  } catch (error) {
    if (error.state) confirmed = copyState(error.state, ticket, false);
    throw error;
  } finally {
    placing = false;
    renderControl();
    if (confirmed) syncMarketConnection();
    else refreshState();
  }
}

function routingSummary() {
  if (!state.snapshot) return "";
  const parts = [state.snapshot.mode, state.snapshot.instrument, state.snapshot.account]
    .filter((value) => value !== null && value !== undefined && value !== "");
  if (state.platform !== "paper" && !state.allow_broker_orders) parts.push("Broker order routing disabled");
  else if (state.platform === "topstepx" && !state.snapshot.can_manage && state.snapshot.note) {
    parts.push(state.snapshot.note);
  }
  return parts.join(" · ");
}

function synchronizeRoutes(route) {
  const stored = [...route.options].map((option) => option.value).join("|");
  const ids = state.platforms.map((item) => item.id).join("|");
  if (stored !== ids) {
    route.replaceChildren(...state.platforms.map((item) => {
      const option = node("option", item.label);
      option.value = item.id;
      return option;
    }));
  }
  route.value = state.platform;
}

function renderConnections(locked) {
  const grid = element("connection-grid");
  if (!state) return;
  const summary = state.snapshot;
  const signature = JSON.stringify([state.platforms, state.platform, state.allow_broker_orders,
    summary && [summary.can_trade, summary.mode, summary.account, summary.instrument, summary.position,
      summary.gross_position, summary.contract_pending_orders, summary.pending_orders, summary.balance, summary.currency, summary.note],
    state.connection_error, state.can_switch_accounts, locked]);
  if (grid.dataset.signature === signature) return;
  const cards = state.platforms.map(({id, label, configured}) => {
    const selected = state.platform === id;
    const snapshot = selected ? summary : null;
    const canSend = snapshot?.can_trade && (id === "paper" || state.allow_broker_orders === true);
    const card = node("article", undefined, "panel connection-card");
    const header = node("div", undefined, "connection-heading");
    header.append(node("h3", label), selected
      ? snapshot
        ? badge(canSend ? "Connected" : "Read only", canSend ? "ready" : "caution")
        : badge(state.connection_error ? "Unavailable" : "Selected", state.connection_error ? "stopped" : "neutral")
      : badge("Available"));
    card.append(header);
    if (snapshot) {
      const mode = [snapshot.mode, snapshot.account, snapshot.instrument].filter((value) => value !== null && value !== undefined && value !== "");
      if (mode.length) card.append(node("p", mode.join(" · "), "connection-id"));
      const details = [];
      if (finite(snapshot.position)) details.push("Net position " + integer(snapshot.position));
      if (finite(snapshot.gross_position)) details.push("Gross position " + integer(snapshot.gross_position));
      const byContract = finite(snapshot.contract_pending_orders);
      if (byContract) details.push("Working orders (contract) " + integer(snapshot.contract_pending_orders));
      if (finite(snapshot.pending_orders)) {
        details.push((byContract ? "Working orders (account) " : "Working orders ") + integer(snapshot.pending_orders));
      }
      if (finite(snapshot.balance)) {
        details.push("Balance " + decimal(snapshot.balance) + (snapshot.currency ? " " + snapshot.currency : ""));
      }
      if (details.length) card.append(node("p", details.join(" · "), "connection-note"));
      if (snapshot.note) card.append(node("p", snapshot.note, "connection-note"));
      if (id !== "paper" && snapshot.can_trade && !state.allow_broker_orders) {
        card.append(node("p", "Broker order access is disabled for this dashboard launch.", "connection-note"));
      }
    } else if (selected && state.connection_error) {
      card.append(node("p", state.connection_error, "connection-note"));
    }

    const actions = node("div", undefined, "connection-actions");
    if (snapshot && state.can_switch_accounts) {
      const button = node("button", "Switch account", "secondary-button");
      button.type = "button";
      button.disabled = locked;
      button.dataset.accountSwitch = "";
      button.dataset.connection = id + "-account";
      button.setAttribute("aria-label", "Switch " + label + " account");
      button.addEventListener("click", openAccountSwitch);
      actions.append(button);
    }
    if (id !== "paper" || !selected) {
      const button = node("button", snapshot || configured ? "Edit connection" : "Connect", "secondary-button");
      button.type = "button";
      button.disabled = locked;
      button.setAttribute("aria-label", label + ": " + button.textContent);
      button.dataset.connection = id;
      button.addEventListener("click", () => selectPlatform(id));
      actions.append(button);
    }
    if (id !== "paper" && (selected && snapshot || configured)) {
      const disconnect = node("button", selected ? "Disconnect" : "Forget", "secondary-button");
      disconnect.type = "button";
      disconnect.disabled = locked;
      disconnect.setAttribute("aria-label", disconnect.textContent + " " + label + " and clear its session credentials");
      disconnect.addEventListener("click", () => forgetBroker(id));
      actions.append(disconnect);
    }
    if (actions.childElementCount) card.append(actions);
    return card;
  });
  const focused = document.activeElement?.dataset.connection;
  grid.dataset.signature = signature;
  grid.replaceChildren(...cards);
  if (focused) {
    [...grid.querySelectorAll("button")].find((button) => button.dataset.connection === focused)?.focus();
  }
}

function canSwitchAccount() {
  return online && state?.can_switch_accounts && state.snapshot && !connecting && !changingGate && !placing && !state.in_flight;
}

function renderAccountSwitch() {
  if (!accountSwitch || !accountDialog.open) return;
  const picker = element("connection-account-picker");
  const stale = accountSwitch.revision !== state?.connection_revision;
  const ready = !stale && !accountSwitch.busy && canSwitchAccount() &&
    accountSwitch.accounts.some(account => account.id !== accountSwitch.selected);
  picker.disabled = !ready;
  element("connection-account-submit").disabled = !ready || picker.value === accountSwitch.selected || !picker.value;
  element("connection-account-cancel").disabled = accountSwitch.busy === "switching";
  element("connection-account-form").setAttribute("aria-busy", String(Boolean(accountSwitch.busy)));
  if (stale && !accountSwitch.busy) {
    showMessage("connection-account-feedback", "The connection changed. Close this dialog and reopen it to see the current accounts.", true);
  }
}

async function openAccountSwitch() {
  if (!canSwitchAccount() || accountDialog.open || brokerDialog.open) return;
  const current = {revision: state.connection_revision, accounts: [], selected: "", busy: "loading"};
  accountSwitch = current;
  const picker = element("connection-account-picker");
  picker.replaceChildren();
  element("connection-account-dialog-title").textContent = "Switch " + connectionLabel(state.platform) + " account";
  showMessage("connection-account-feedback", "Loading accounts…");
  accountDialog.showModal();
  renderAccountSwitch();
  try {
    const result = await api("connections/accounts");
    if (accountSwitch !== current || !accountDialog.open) return;
    if (result.revision !== current.revision) {
      showMessage("connection-account-feedback", "The connection changed. Close this dialog and reopen it to see the current accounts.", true);
      refreshState();
      return;
    }
    current.accounts = result.accounts;
    current.selected = String(result.selected_account);
    const choices = current.accounts.map(({id, label}) => ({value: id,
      label: id === current.selected ? label + " · Current" : label}));
    const selected = choices.some(choice => choice.value === current.selected) ? current.selected : "";
    optionList(picker, choices, selected, selected ? "" : "Select an account");
    const another = choices.some(choice => choice.value !== current.selected);
    showMessage("connection-account-feedback", another ? "" : "No other accounts are available on this connection.");
  } catch (error) {
    if (accountSwitch === current && accountDialog.open) {
      showMessage("connection-account-feedback", error.server ? error.message : "Could not load the broker accounts. Close this dialog and try again.", true);
    }
  } finally {
    if (accountSwitch === current && accountDialog.open) {
      current.busy = null;
      renderAccountSwitch();
      if (!picker.disabled) picker.focus();
    }
  }
}

async function switchBrokerAccount() {
  const current = accountSwitch;
  if (!current || !accountDialog.open || current.busy || current.revision !== state?.connection_revision || !canSwitchAccount()) return;
  const choice = current.accounts.find(account => account.id === element("connection-account-picker").value);
  if (!choice || choice.id === current.selected) return;
  const ticket = ++requestIndex;
  current.busy = "switching";
  connecting = true;
  showMessage("connection-account-feedback", "Verifying the selected account…");
  renderControl();
  try {
    const result = await api("connections/account", {account_id: choice.id, revision: current.revision});
    if (copyState(result.state, ticket)) {
      accountDialog.close();
      showMessage("connection-feedback", "Switched to " + choice.label + ". Order placement is OFF.");
      feedback();
    }
  } catch (error) {
    if (error.state) copyState(error.state, ticket);
    showMessage("connection-account-feedback", error.server ? error.message : "Could not confirm the account switch. Check the selected account.", true);
  } finally {
    current.busy = null;
    connecting = false;
    renderControl();
    refreshState();
  }
}

element("connection-account-picker").addEventListener("change", renderAccountSwitch);
element("connection-account-form").addEventListener("submit", (event) => {
  event.preventDefault();
  switchBrokerAccount();
});
element("connection-account-cancel").addEventListener("click", () => accountDialog.close());
accountDialog.addEventListener("cancel", (event) => {
  if (accountSwitch?.busy === "switching") event.preventDefault();
});
accountDialog.addEventListener("close", () => {
  if (accountDialog.open) return;
  accountSwitch = null;
  element("connection-account-picker").replaceChildren();
  if (activePage === "connections") element("connection-grid").querySelector("[data-account-switch]")?.focus();
});

function activityTime(value) {
  const time = typeof value === "string" ? Date.parse(value) : NaN;
  if (!finite(time)) return node("span", "—");
  const timestamp = node("time", timeOfDay.format(time));
  timestamp.dateTime = value;
  timestamp.title = value;
  return timestamp;
}

function renderActivity() {
  const tbody = element("activity-body");
  const rows = state?.audit || [];
  const signature = JSON.stringify(rows);
  if (tbody.dataset.signature === signature) return;
  tbody.dataset.signature = signature;
  if (!rows.length) {
    fillEmpty(tbody, 4, "No activity recorded.");
    return;
  }
  const grouped = rows.map(({time, event, status, detail}) => {
    const row = node("tr");
    const date = node("th");
    date.scope = "row";
    date.append(activityTime(time));
    const readable = (value) => String(value || "—").replaceAll("_", " ");
    const label = readable(status);
    const kind = /unknown|blocked|reject|error|fail/i.test(label) ? "caution" :
      /^(accepted|filled|enabled|connected|completed|on)$/i.test(label) ? "ready" : "neutral";
    const cell = node("td");
    cell.append(badge(label, kind));
    row.append(date, node("td", readable(event)), cell, node("td", detail || "—"));
    return row;
  });
  tbody.replaceChildren(...grouped);
}

async function refreshState() {
  if (document.hidden || statePoll || changingGate || connecting || placing) return;
  const ticket = ++requestIndex;
  statePoll = true;
  try {
    const result = await api("state", undefined, undefined, {etag: stateETag});
    if (result) {
      if (copyState(result.data, ticket)) stateETag = result.etag;
    } else if (ticket === requestIndex && !online) {
      online = true;
      renderControl();
      syncMarketConnection();
    }
  } catch (error) {
    if (ticket === requestIndex) {
      online = false;
      renderControl();
      if (!state) feedback(error.server ? error.message : "Unable to reach the local server.", true);
    }
  } finally {
    statePoll = false;
  }
}

async function connect(platform, refresh = false) {
  if (!online || connecting || changingGate || placing || state?.in_flight) return;
  const report = activePage === "connections" ?
    (message, error) => showMessage("connection-feedback", message, error) : feedback;
  const ticket = ++requestIndex;
  connecting = true;
  report(refresh ? "Refreshing the connection…" : "Connecting…");
  renderControl();
  try {
    const data = await api("connect", {platform, refresh});
    copyState(data, ticket);
    if (data.connection_error) report(data.connection_error, true);
    else report((refresh ? "Connection refreshed" : "Connected to " + connectionLabel(platform)) + ". Order placement is OFF.");
  } catch (error) {
    if (error.state) copyState(error.state, ticket);
    report(error.server ? error.message : "Connection status could not be confirmed.", true);
  } finally {
    connecting = false;
    renderControl();
    refreshState();
  }
}

function brokerMessage(message = "", error = false) {
  showMessage("broker-feedback", message, error);
}

function brokerLink(value) {
  try {
    const url = new URL(value);
    if (url.protocol === "https:" && !url.username && !url.password) return url;
  } catch {
    return null;
  }
  return null;
}

function brokerBusy(busy) {
  const form = element("broker-form");
  brokerSetup.busy = busy;
  form.setAttribute("aria-busy", String(busy));
  const authorizing = brokerSetup.oauthPending;
  form.querySelectorAll("input, select, button").forEach((input) => {
    input.disabled = busy || (authorizing && input.id !== "broker-cancel") ||
      (input.id === "broker-submit" && !brokerSetup.schema);
  });
}

function optionList(select, options, value, emptyLabel) {
  if (emptyLabel) {
    const empty = node("option", emptyLabel);
    empty.value = "";
    select.append(empty);
  }
  options.forEach((choice, index) => {
    const option = node("option", choice.label || choice.value);
    option.value = String(choice.value);
    option.dataset.choice = String(index);
    select.append(option);
  });
  if (value !== "" || emptyLabel) select.value = value;
}

function normalBrokerField(field, value) {
  if (field.type === "select") {
    const select = node("select");
    optionList(select, field.options || [], value, field.placeholder || "Choose an option");
    return select;
  }
  const input = node("input");
  input.type = field.type === "password" || field.type === "checkbox" ? field.type : "text";
  input.autocomplete = field.type === "password" ? "new-password" : "off";
  input.spellcheck = false;
  input.setAttribute("autocapitalize", "none");
  if (field.type === "checkbox") input.checked = value === "1" || value === "true";
  else if (field.type === "password" || field.private) {
    input.placeholder = field.configured ? "Already provided for this session" : field.placeholder || "";
  } else {
    input.value = value;
    input.placeholder = field.placeholder || "";
  }
  return input;
}

function fillRelatedFields(choice) {
  if (!choice?.values) return;
  for (const [id, value] of Object.entries(choice.values)) {
    const entry = brokerSetup.inputs.get(id);
    if (entry && !entry.field.private && entry.field.type !== "password" && entry.field.type !== "checkbox") {
      entry.input.value = String(value);
    }
  }
}

function brokerField(field) {
  const container = node("div", undefined, "broker-field");
  const id = "broker-field-" + field.id;
  const label = node("label", field.label);
  const value = String(brokerSetup.values[field.id] ?? field.value ?? "");
  const choices = field.type === "text" ? brokerSetup.options[field.id] || [] : [];
  let input;
  let control;
  let manual;
  if (choices.length) {
    input = node("select");
    optionList(input, choices, value, "Select " + field.label.toLowerCase());
    const useManual = node("option", "Enter a different value");
    useManual.value = "__manual__";
    input.append(useManual);
    manual = normalBrokerField(field, value);
    manual.className = "manual-choice";
    manual.setAttribute("aria-label", field.label + " (manual)");
    if (value && !choices.some((choice) => String(choice.value) === value)) input.value = useManual.value;
    const sync = () => {
      const isManual = input.value === useManual.value;
      manual.hidden = !isManual;
      manual.required = isManual && input.required;
      if (!isManual) {
        const index = input.selectedOptions[0]?.dataset.choice;
        if (index !== undefined) fillRelatedFields(choices[Number(index)]);
      }
    };
    input.addEventListener("change", () => {
      sync();
      if (!manual.hidden) manual.focus();
    });
    manual.hidden = input.value !== useManual.value;
    control = [input, manual];
  } else {
    input = normalBrokerField(field, value);
    control = [input];
  }
  input.id = id;
  label.htmlFor = id;
  input.required = choices.length > 1 || Boolean(field.required && !field.configured && field.type !== "checkbox");
  if (manual) manual.required = !manual.hidden && input.required;
  if (field.type === "checkbox") {
    container.classList.add("check-field");
    label.prepend(input);
    container.append(label);
  } else {
    if (field.type === "password" || choices.length > 0 || field.wide) container.classList.add("wide");
    container.append(label, ...control);
  }
  if (field.help) {
    const help = node("small", field.help);
    help.id = id + "-help";
    input.setAttribute("aria-describedby", help.id);
    manual?.setAttribute("aria-describedby", help.id);
    container.append(help);
  }
  brokerSetup.inputs.set(field.id, {field, input, manual});
  return container;
}

function renderBrokerSchema() {
  const schema = brokerSetup.schema;
  const fields = element("broker-fields");
  brokerSetup.inputs.clear();
  fields.replaceChildren(...schema.fields.map(brokerField));
  element("broker-intro").textContent = schema.note || "Enter your account details to check and connect.";
  const links = (schema.links || []).flatMap((item) => {
    const url = brokerLink(item.url);
    if (!url) return [];
    const link = node("a", item.label);
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    const row = node("li");
    row.append(link);
    return [row];
  });
  element("broker-links").replaceChildren(...links);
  element("broker-links").hidden = !links.length;
  element("broker-oauth-panel").hidden = !schema.oauth;
  element("broker-oauth").textContent = schema.oauth_status === "authorized" ? "Reauthorize in cTrader" : "Authorize in cTrader";
  const redirect = element("broker-redirect");
  redirect.hidden = !schema.redirect_uri;
  redirect.textContent = schema.redirect_uri ? "Register this redirect URL in your cTrader application: " + schema.redirect_uri : "";
}

function brokerSettings() {
  const result = {};
  for (const [id, {field, input, manual}] of brokerSetup.inputs) {
    const value = field.type === "checkbox" ? (input.checked ? "1" : "0") :
      manual && !manual.hidden ? manual.value : input.value;
    if (value !== "" || field.type === "text" && !field.private) result[id] = value;
  }
  return result;
}

async function openBrokerSetup(platform) {
  if (!online || connecting || changingGate || placing || state?.in_flight || brokerDialog.open) return;
  brokerSetup = {platform, schema: null, options: {}, values: {}, inputs: new Map(), busy: true, oauthPending: false};
  element("broker-dialog-title").textContent = "Connect " + connectionLabel(platform);
  element("broker-intro").textContent = "Loading connection details…";
  element("broker-fields").replaceChildren();
  element("broker-links").hidden = true;
  element("broker-oauth-panel").hidden = true;
  element("broker-oauth-scope").checked = false;
  element("broker-oauth-link").hidden = true;
  brokerMessage();
  brokerBusy(true);
  brokerDialog.showModal();
  try {
    brokerSetup.schema = await api("broker/schema?platform=" + encodeURIComponent(platform));
    renderBrokerSchema();
  } catch (error) {
    brokerMessage(error.server ? error.message : "Connection settings could not be loaded.", true);
  } finally {
    brokerBusy(false);
    (element("broker-fields").querySelector("input, select") || element("broker-cancel")).focus();
  }
}

function selectPlatform(platform) {
  if (state) synchronizeRoutes(element("order-platform"));
  if (platform === "paper") connect(platform);
  else openBrokerSetup(platform);
}

async function forgetBroker(platform) {
  if (!online || connecting || changingGate || placing || state?.in_flight) return;
  const ticket = ++requestIndex;
  connecting = true;
  renderControl();
  try {
    copyState(await api("broker/forget", {platform}), ticket);
    showMessage("connection-feedback", "Session credentials cleared for " + connectionLabel(platform) + ".");
  } catch (error) {
    if (error.state) copyState(error.state, ticket);
    showMessage("connection-feedback", error.server ? error.message : "Credential removal could not be confirmed.", true);
  } finally {
    connecting = false;
    renderControl();
    refreshState();
  }
}

async function checkBrokerConnection() {
  if (!brokerSetup?.schema || brokerSetup.busy || brokerSetup.oauthPending || connecting) return;
  const platform = brokerSetup.platform;
  const settings = brokerSettings();
  const ticket = ++requestIndex;
  connecting = true;
  brokerBusy(true);
  brokerMessage("Checking account access and available instruments…");
  renderControl();
  try {
    const result = await api("broker/setup", {platform, settings});
    if (result.state) copyState(result.state, ticket);
    if (result.connected) {
      brokerDialog.close();
      showMessage("connection-feedback", "Connected to " + connectionLabel(platform) + ". Order placement is OFF.");
      feedback("Connected to " + connectionLabel(platform) + ". Order placement is OFF.");
      return;
    }
    if (!result.staged) {
      brokerMessage(result.state?.connection_error || result.note || "Could not verify the broker connection.", true);
      return;
    }
    for (const field of brokerSetup.schema.fields) {
      if (field.type === "password" || field.private) {
        if (settings[field.id]) field.configured = true;
      } else if (settings[field.id] !== undefined) brokerSetup.values[field.id] = settings[field.id];
    }
    brokerSetup.options = result.fields || {};
    Object.assign(brokerSetup.values, result.values || {});
    renderBrokerSchema();
    brokerMessage(result.note || "Choose the account and contract, then check again.");
  } catch (error) {
    if (error.state) copyState(error.state, ticket);
    brokerMessage(error.server ? error.message : "Could not verify the broker connection.", true);
  } finally {
    connecting = false;
    if (brokerSetup && brokerDialog.open) {
      brokerBusy(false);
      element("broker-fields").querySelector("select:invalid")?.focus();
    }
    renderControl();
    refreshState();
  }
}

element("broker-form").addEventListener("submit", (event) => {
  event.preventDefault();
  checkBrokerConnection();
});

async function monitorBrokerOAuth(setup, deadline) {
  if (brokerSetup !== setup || !brokerDialog.open) return;
  try {
    const data = await api("broker/schema?platform=ctrader");
    if (brokerSetup !== setup || !brokerDialog.open) return;
    if (data.oauth_status === "authorized") {
      setup.oauthPending = false;
      setup.schema.oauth_status = "authorized";
      const token = setup.inputs.get("CTRADER_ACCESS_TOKEN");
      if (token) {
        token.field.configured = true;
        token.input.value = "";
        token.input.placeholder = "Authorized for this session";
      }
      const link = element("broker-oauth-link");
      link.removeAttribute("href");
      link.hidden = true;
      element("broker-oauth").textContent = "Reauthorize in cTrader";
      brokerBusy(false);
      await checkBrokerConnection();
      return;
    }
    if (data.oauth_status === "failed" || data.oauth_status === "expired" || Date.now() >= deadline) {
      setup.oauthPending = false;
      brokerBusy(false);
      brokerMessage("Authorization did not finish. Try again or enter an existing access token.", true);
      return;
    }
  } catch {
    if (brokerSetup !== setup || !brokerDialog.open) return;
    if (Date.now() >= deadline) {
      setup.oauthPending = false;
      brokerBusy(false);
      brokerMessage("Could not verify cTrader authorization. Try again or enter an existing access token.", true);
      return;
    }
  }
  brokerOAuthTimer = window.setTimeout(() => monitorBrokerOAuth(setup, deadline), 1500);
}

element("broker-oauth").addEventListener("click", async () => {
  if (!brokerSetup?.schema?.oauth || brokerSetup.busy || connecting) return;
  const tab = window.open("", "_blank");
  if (tab) tab.opener = null;
  const setup = brokerSetup;
  const settings = {...brokerSettings(), trade_scope: element("broker-oauth-scope").checked ? "1" : "0"};
  brokerBusy(true);
  brokerMessage("Preparing cTrader authorization…");
  try {
    const data = await api("broker/oauth", {platform: setup.platform, settings});
    const url = brokerLink(data.url);
    if (!url || !["id.ctrader.com", "openapi.ctrader.com"].includes(url.hostname)) throw new Error("Invalid authorization URL.");
    if (tab) tab.location.replace(url.href);
    else {
      const link = element("broker-oauth-link");
      link.href = url.href;
      link.hidden = false;
    }
    setup.oauthPending = true;
    brokerMessage("Authorize your account in cTrader. The dashboard will check the connection when you finish.");
    brokerOAuthTimer = window.setTimeout(() => monitorBrokerOAuth(setup, Date.now() + 300000), 1500);
  } catch (error) {
    tab?.close();
    brokerMessage(error.server ? error.message : "Could not start cTrader authorization.", true);
  } finally {
    brokerBusy(false);
  }
});

element("broker-cancel").addEventListener("click", () => brokerDialog.close());
brokerDialog.addEventListener("cancel", (event) => {
  if (brokerSetup?.busy) event.preventDefault();
});
brokerDialog.addEventListener("close", () => {
  window.clearTimeout(brokerOAuthTimer);
  element("broker-fields").replaceChildren();
  const oauthLink = element("broker-oauth-link");
  oauthLink.removeAttribute("href");
  oauthLink.hidden = true;
  brokerSetup = null;
});

async function setGate(on, revisions) {
  if (!online || changingGate) return false;
  const ticket = ++requestIndex;
  changingGate = true;
  feedback();
  renderControl();
  try {
    const data = await api(on ? "arm" : "disarm", on ? {confirm: true, ...revisions} : {});
    copyState(data, ticket);
    return requestIndex === ticket && data.armed === on;
  } catch (error) {
    if (error.state) copyState(error.state, ticket);
    else online = false;
    feedback(error.server ? error.message : "Order authorization could not be confirmed.", true);
    return false;
  } finally {
    changingGate = false;
    renderControl();
    refreshState();
  }
}

element("order-platform").addEventListener("change", (event) => selectPlatform(event.target.value));
element("refresh-connections").addEventListener("click", () => connect(state?.platform, true));

function metricClass(value) {
  return value > 0 ? "positive" : value < 0 ? "negative" : "";
}

function renderMetrics() {
  const tracked = research.series.find((series) => series.id === research.active);
  if (!tracked) return;
  const metrics = tracked.metrics;
  const summaries = [
    ["Net return", percent(metrics.total_return), "After transaction costs", metricClass(metrics.total_return)],
    ["Sharpe", decimal(metrics.sharpe), "Annualized daily returns", metricClass(metrics.sharpe)],
    ["Max drawdown", percent(finite(metrics.max_drawdown) ? -Math.abs(metrics.max_drawdown) : null),
      "Peak to trough", metrics.max_drawdown ? "negative" : ""],
    ["Ending equity", money(metrics.ending_equity), "Started at " + money(research.initialEquity), ""],
  ];
  element("metrics").replaceChildren(...summaries.map(([label, value, caption, color]) => {
    const metric = node("div", undefined, "metric-card");
    metric.append(node("span", label), node("strong", value, color), node("small", caption));
    return metric;
  }));
}

function fillEmpty(tbody, columns, message) {
  const row = node("tr");
  const cell = node("td", message);
  cell.colSpan = columns;
  row.append(cell);
  tbody.replaceChildren(row);
}

function windowOptions() {
  const picker = element("window-picker");
  const configurations = [
    {value: "full", label: "Full sample"},
    ...research.periods.map((period, index) => ({value: "period-" + index, label: period.label})),
    ...research.sensitivity.map((scenario, index) => ({
      value: "cost-" + index,
      label: "Slippage " + scenario.ticks + (scenario.ticks === 1 ? " tick" : " ticks"),
    })),
  ];
  picker.replaceChildren(...configurations.map(({value, label}) => {
    const option = node("option", label);
    option.value = value;
    return option;
  }));
  element("window-picker-wrap").hidden = configurations.length <= 1;
}

function renderComparison() {
  const tbody = element("comparison-body");
  const choice = element("window-picker").value;
  const [section, index] = choice.split("-");
  const outcome = section === "period" ? research.periods[index] :
    section === "cost" ? research.sensitivity[index] : null;
  const rows = research.series.map((series) => {
    const row = node("tr");
    if (series.id === research.active) row.className = "active";
    const name = node("th", series.label);
    name.scope = "row";
    const metrics = outcome ? outcome.rows.find((item) => item.id === series.id) || {} : series.metrics;
    row.append(name, node("td", percent(metrics.total_return), metricClass(metrics.total_return)),
      node("td", decimal(metrics.sharpe)), node("td", percent(finite(metrics.max_drawdown) ? -Math.abs(metrics.max_drawdown) : null)),
      node("td", integer(metrics.executions)), node("td", money(metrics.total_costs)));
    return row;
  });
  tbody.replaceChildren(...rows);
}

function renderLegend() {
  const legend = element("chart-legend");
  legend.replaceChildren(...research.series.map((series) => {
    const button = node("button");
    button.type = "button";
    button.setAttribute("aria-label", series.label + " series");
    button.setAttribute("aria-pressed", String(research.show.has(series.id)));
    button.dataset.series = series.id;
    const mark = node("span", undefined, "legend-mark " + seriesStyle(series.id).className);
    mark.setAttribute("aria-hidden", "true");
    button.append(mark, node("span", selectedStyle(series.id)));
    button.addEventListener("click", () => {
      if (research.show.has(series.id)) {
        if (research.show.size === 1) return;
        research.show.delete(series.id);
      } else {
        research.show.add(series.id);
      }
      button.setAttribute("aria-pressed", String(research.show.has(series.id)));
      drawChart();
    });
    return button;
  }));
}

function chartValue(value, compact = false) {
  return research.measure === "drawdown" ? percent(value) : format(compact ? compactMoney : moneyFormat, value);
}

function chartScale(minimum, maximum, lines) {
  if (minimum === maximum) {
    const extra = research.measure === "drawdown" ? 0.01 : Math.max(1, Math.abs(minimum) * 0.04);
    minimum -= extra;
    if (research.measure !== "drawdown") maximum += extra;
  }
  const rough = (maximum - minimum) / lines;
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const multiple = [1, 2, 5, 10].find((factor) => factor * magnitude >= rough) || 10;
  const step = multiple * magnitude;
  const low = Math.floor(minimum / step);
  const high = Math.ceil(maximum / step);
  return {low, high, step};
}

function selectedSeries() {
  return research.series.filter(({id}) => research.show.has(id));
}

function drawChart() {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!context || !width || !height) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  const nativeWidth = Math.round(width * ratio);
  const nativeHeight = Math.round(height * ratio);
  if (canvas.width !== nativeWidth || canvas.height !== nativeHeight) {
    canvas.width = nativeWidth;
    canvas.height = nativeHeight;
  }
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  if (!research.dates.length || !research.series.length) return;
  const last = research.dates.length - 1;
  const first = research.range === "all" ? 0 : Math.max(0, last - Number(research.range));
  const shown = selectedSeries();
  let minimum = Infinity;
  let maximum = -Infinity;
  for (const series of shown) {
    const values = series[research.measure];
    for (let index = first; index <= last; index++) {
      const value = values[index];
      if (!finite(value)) continue;
      minimum = Math.min(minimum, value);
      maximum = Math.max(maximum, value);
    }
  }
  if (!finite(minimum) || !finite(maximum)) return;
  const {low, high, step} = chartScale(minimum, maximum, 4);
  const left = width < 550 ? 56 : 69;
  const right = width - 21;
  const top = 13;
  const bottom = height - 30;
  const span = Math.max(1, research.times[last] - research.times[first]);
  const x = (index) => left + (research.times[index] - research.times[first]) * (right - left) / span;
  const y = (value) => bottom - (value / step - low) * (bottom - top) / (high - low);
  research.plot = {first, last, x, y, left, right, top, bottom, width};

  context.font = `${window.nqAppearance?.fontSize(11) ?? 11}px ${mono}`;
  context.lineWidth = 1;
  for (let tick = low; tick <= high; tick++) {
    const line = Math.round(y(tick * step)) + 0.5;
    context.beginPath();
    context.strokeStyle = "#283647";
    context.moveTo(left, line);
    context.lineTo(right, line);
    context.stroke();
    context.textAlign = "right";
    context.textBaseline = "middle";
    context.fillStyle = "#9aafc3";
    context.fillText(chartValue(tick * step, true), left - 9, line);
  }
  const labels = width < 540 ? 3 : 5;
  const axisDate = new Intl.DateTimeFormat(undefined, {
    month: "short", [span > 1000 * 60 * 60 * 24 * 370 ? "year" : "day"]: "numeric", timeZone: "UTC",
  });
  for (let tick = 0; tick < labels; tick++) {
    const index = Math.round(first + (last - first) * tick / (labels - 1));
    const line = Math.round(x(index)) + 0.5;
    context.textAlign = tick === 0 ? "left" : tick === labels - 1 ? "right" : "center";
    context.textBaseline = "alphabetic";
    context.fillText(axisDate.format(research.times[index]), line, height - 9);
  }

  const drawLine = (series) => {
    const values = series[research.measure];
    let started = false;
    context.beginPath();
    for (let index = first; index <= last; index++) {
      if (!finite(values[index])) {
        started = false;
        continue;
      }
      if (started) context.lineTo(x(index), y(values[index]));
      else context.moveTo(x(index), y(values[index]));
      started = true;
    }
  };

  const primary = shown.find(({id}) => id === research.active);
  if (primary && primary[research.measure].slice(first, last + 1).every(finite)) {
    const hue = seriesStyle(primary.id).color;
    drawLine(primary);
    context.lineTo(x(last), bottom);
    context.lineTo(x(first), bottom);
    context.closePath();
    const gradient = context.createLinearGradient(0, top, 0, bottom);
    gradient.addColorStop(0, hue + "39");
    gradient.addColorStop(1, hue + "05");
    context.fillStyle = gradient;
    context.fill();
  }

  const lines = shown.filter((series) => series !== primary);
  if (primary) lines.push(primary);
  for (const series of lines) {
    const style = seriesStyle(series.id);
    drawLine(series);
    context.strokeStyle = style.color;
    context.lineWidth = series === primary ? 2.4 : 1.3;
    context.lineJoin = "round";
    context.lineCap = "round";
    context.globalAlpha = series === primary ? 1 : 0.74;
    context.setLineDash(series === primary ? [] : style.dash);
    context.stroke();
  }
  context.globalAlpha = 1;
  context.setLineDash([]);
  showChartPoint();
}

function showChartPoint() {
  const plot = research.plot;
  const index = research.focus;
  if (!plot || index === null || index < plot.first || index > plot.last) {
    tooltip.hidden = true;
    return;
  }
  const point = plot.x(index);
  const shown = selectedSeries();
  context.beginPath();
  context.strokeStyle = "#697f95";
  context.lineWidth = 1;
  context.setLineDash([3, 3]);
  context.moveTo(point, plot.top);
  context.lineTo(point, plot.bottom);
  context.stroke();
  context.setLineDash([]);

  const date = node("time", displayDate(research.dates[index]));
  date.dateTime = research.dates[index];
  const fragments = [];
  const descriptions = [];
  for (const series of shown) {
    const value = series[research.measure][index];
    if (!finite(value)) continue;
    const style = seriesStyle(series.id);
    const label = node("p");
    const reading = chartValue(value);
    label.append(node("span", style.short), node("strong", reading));
    fragments.push(label);
    descriptions.push(style.short + " " + reading);
    context.beginPath();
    context.fillStyle = style.color;
    context.arc(point, plot.y(value), series.id === research.active ? 4 : 3, 0, 2 * Math.PI);
    context.fill();
  }
  tooltip.replaceChildren(date, ...fragments);
  tooltip.hidden = false;
  const width = tooltip.offsetWidth;
  tooltip.style.left = Math.max(6, Math.min(plot.width - width - 6, point + (point + width + 8 < plot.width ? 8 : -width - 8))) + "px";
  tooltip.style.top = "12px";
  if (document.activeElement === canvas) {
    element("chart-reading").textContent = [date.textContent, ...descriptions].join(", ");
  }
}

canvas.addEventListener("pointermove", (event) => {
  const plot = research.plot;
  if (!plot) return;
  const x = event.clientX - canvas.getBoundingClientRect().left;
  if (x < plot.left - 6 || x > plot.right + 6) {
    if (research.focus !== null) {
      research.focus = null;
      drawChart();
    }
    return;
  }
  let low = plot.first;
  let high = plot.last;
  while (high - low > 1) {
    const mid = (low + high) >> 1;
    if (plot.x(mid) < x) low = mid;
    else high = mid;
  }
  const point = Math.abs(plot.x(low) - x) <= Math.abs(plot.x(high) - x) ? low : high;
  if (point === research.focus) return;
  research.focus = point;
  drawChart();
});
canvas.addEventListener("pointerleave", () => {
  research.focus = null;
  drawChart();
});
canvas.addEventListener("keydown", (event) => {
  const plot = research.plot;
  if (!plot) return;
  let index = research.focus ?? plot.last;
  if (event.key === "ArrowLeft") index--;
  else if (event.key === "ArrowRight") index++;
  else if (event.key === "Home") index = plot.first;
  else if (event.key === "End") index = plot.last;
  else return;
  event.preventDefault();
  research.focus = Math.max(plot.first, Math.min(plot.last, index));
  drawChart();
});
canvas.addEventListener("blur", () => {
  research.focus = null;
  drawChart();
});
new ResizeObserver(() => drawChart()).observe(element("plot-frame"));

for (const button of byMeasure) {
  button.addEventListener("click", () => {
    research.measure = button.dataset.measure;
    for (const choice of byMeasure) choice.setAttribute("aria-pressed", String(choice === button));
    drawChart();
  });
}
for (const button of byRange) {
  button.addEventListener("click", () => {
    research.range = button.dataset.range;
    research.focus = null;
    for (const choice of byRange) choice.setAttribute("aria-pressed", String(choice === button));
    drawChart();
  });
}
element("strategy-select").addEventListener("change", (event) => {
  research.active = event.target.value;
  research.show.add(research.active);
  renderMetrics();
  renderLegend();
  renderComparison();
  drawChart();
});
element("window-picker").addEventListener("change", renderComparison);

const routeSections = new Map([...document.querySelectorAll("main > [data-page]")]
  .map((section) => [section.dataset.page, section]));
const legacyRoutes = new Map([
  ["#market", "market"], ["#overview", "research"], ["#strategy-library", "strategies"],
  ["#connections", "connections"], ["#activity", "connections"], ["#historical-nq-price", "strategies"],
  ["#journal", "journal"],
]);
const navLinks = [...document.querySelectorAll(".topbar nav [data-route]")];

function renderNavigation(focus = false) {
  const path = location.pathname.split("/").filter(Boolean)[0] || "market";
  const route = path === "activity" ? "connections" : path;
  const page = (location.pathname === "/" && legacyRoutes.get(location.hash))
    || (routeSections.has(route) ? route : "market");
  const jumpToActivity = page === "connections" && (path === "activity" || location.hash === "#activity");
  if (page === activePage && !focus && !jumpToActivity) return;
  const heading = routeSections.get(page).querySelector("h1");
  if (page !== activePage) {
    activePage = page;
    for (const [route, section] of routeSections) section.hidden = route !== page;
    for (const link of navLinks) {
      if (link.dataset.route === page) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    document.title = heading.textContent + " | Tickspan";
    if (page === "market") renderMarket();
    else feedMenu.open = false;
    if (page === "connections") renderControl();
    document.dispatchEvent(new CustomEvent("nq:page-change", {detail: {page}}));
  }
  if (jumpToActivity) {
    element("activity").scrollIntoView();
  } else if (focus) {
    heading.tabIndex = -1;
    heading.focus({preventScroll: true});
    window.scrollTo(0, 0);
  }
}

document.addEventListener("click", (event) => {
  const link = event.target.closest("[data-route]");
  if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (location.pathname !== link.pathname || location.hash) history.pushState(null, "", link.pathname);
  renderNavigation(true);
});
window.addEventListener("popstate", () => renderNavigation());
window.addEventListener("hashchange", () => renderNavigation());
const referenceStudy = element("research-reference");
let referencePending = false;
document.querySelector(".research-reference-link").addEventListener("click", () => { referenceStudy.open = true; });
referenceStudy.addEventListener("toggle", () => {
  if (!referenceStudy.open) return;
  if (research.dates.length) drawChart();
  else if (!referencePending) loadResearch();
});

async function loadResearch() {
  referencePending = true;
  try {
    const signal = typeof AbortSignal.timeout === "function" ? AbortSignal.timeout(30000) : undefined;
    const data = await api("research", undefined, signal);
    research.initialEquity = data.initial_equity;
    research.dates = data.dates;
    research.times = data.dates.map((date) => isoDate(date).valueOf());
    research.series = data.series;
    research.periods = data.periods;
    research.sensitivity = data.sensitivity;
    research.show = new Set(data.series.map(({id}) => id));
    research.active = data.series[0]?.id || "";
    const source = element("source-label");
    source.textContent = data.synthetic ? "Synthetic demonstration" : "User-supplied historical data";
    source.className = "status-pill " + (data.synthetic ? "caution" : "neutral");
    element("period-label").textContent = displayDate(data.first_session) + " – " + displayDate(data.last_session);
    element("chart-empty").hidden = Boolean(data.dates.length);
    const picker = element("strategy-select");
    picker.replaceChildren(...data.series.map(({id, label}) => {
      const option = node("option", label);
      option.value = id;
      return option;
    }));
    picker.disabled = !data.series.length;
    windowOptions();
    renderMetrics();
    renderLegend();
    renderComparison();
    drawChart();
  } catch (error) {
    element("source-label").textContent = "Study unavailable";
    element("chart-empty").textContent = error.server ? error.message : "Unable to load the study from the local server.";
    fillEmpty(element("comparison-body"), 6, "No strategy data available.");
  } finally {
    referencePending = false;
  }
}

const libraryCanvas = element("strategy-library-chart");
const libraryContext = libraryCanvas.getContext("2d");
const libraryTooltip = element("strategy-result-tooltip");
const importFormat = element("strategy-import-format");
const importFile = element("strategy-import-file");
const pineEditor = element("strategy-pine-source");
const libraryWindowButtons = [...document.querySelectorAll("[data-library-window]")];
const libraryStyle = (id, index) => index === 0 ? palette.tsmom : seriesStyle(id);
const libraryFileLimit = 16384;
const axisMoney = new Intl.NumberFormat(undefined, {style: "currency", currency: "USD", maximumFractionDigits: 0});
const monthlyDate = new Intl.DateTimeFormat(undefined, {month: "short", year: "2-digit", timeZone: "UTC"});
const dailyDate = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric", timeZone: "UTC"});
const library = {
  items: [], selected: "", dataset: null, definitionUrl: null, pineUrl: null, pending: null,
  result: null, window: "full", focus: null, plot: null,
};

function libraryFeedback(message = "", error = false) {
  showMessage("strategy-library-feedback", message, error);
}

function renderLibraryDataset(dataset) {
  const badge = element("strategy-library-source");
  const detail = element("strategy-library-dataset");
  if (!dataset) {
    badge.textContent = "Unavailable";
    badge.className = "status-pill caution";
    detail.textContent = "No research dataset is available for comparison.";
    return;
  }
  badge.textContent = dataset.synthetic ? "Synthetic data" : "Historical data";
  badge.className = "status-pill " + (dataset.synthetic ? "caution" : "neutral");
  const span = displayDate(dataset.first_session) + " – " + displayDate(dataset.last_session);
  detail.textContent = [dataset.label, span, integer(dataset.sessions) + " sessions"].filter(Boolean).join(" · ");
  if (dataset.fingerprint) detail.title = "Dataset fingerprint: " + dataset.fingerprint;
}

function renderLibraryControls() {
  const select = element("strategy-library-select");
  const idle = library.pending === null;
  const item = library.items.find((entry) => entry.id === library.selected);
  const definition = element("strategy-library-definition");
  const add = element("strategy-import-button");
  const run = element("strategy-backtest-button");
  const hasSource = Boolean(importFile.files?.length || (importFormat.value === "pine" && pineEditor.value.trim()));
  element("strategy-pine-help").textContent = importFile.files?.length && importFormat.value === "pine" ?
    "The selected .pine file will be imported. Editing the pasted source selects it instead." :
    "Supports a subset of Pine strategy rules. Paste source or choose a .pine file up to 16 KiB.";
  add.disabled = !idle || !hasSource;
  run.disabled = !idle || !item || !library.dataset;
  importFormat.disabled = importFile.disabled = pineEditor.disabled = !idle;
  select.disabled = !idle || !library.items.length;
  add.textContent = library.pending === "import" ? "Importing…" : "Import strategy";
  run.textContent = library.pending === "run" ? "Running…" : "Run backtest";
  definition.hidden = !item;
  const origin = item?.origin === "imported" ? (item.format === "pine" ? "Imported Pine Script" : "Imported JSON") : "Built-in";
  definition.textContent = item ? [origin,
    integer(item.warmup) + " warmup sessions", item.sizing ? item.sizing.replaceAll("_", " ").replaceAll("-", " ") : null,
  ].filter(Boolean).join(" · ") : "";
}

function renderLibraryList() {
  const picker = element("strategy-library-select");
  if (!library.items.length) {
    const empty = node("option", "No strategies available");
    empty.value = "";
    picker.replaceChildren(empty);
  } else {
    picker.replaceChildren(...library.items.map((item) => {
      const option = node("option", item.label);
      option.value = item.id;
      return option;
    }));
    picker.value = library.selected;
  }
  renderLibraryControls();
}

function selectLibraryStrategy(id) {
  library.selected = id;
  if (library.result && library.result.strategy.id !== id) {
    library.result = null;
    library.focus = null;
    renderLibraryResult();
  }
  renderLibraryControls();
  loadLibraryDefinition(id);
}

function linkTextDownload(download, body, type = "text/plain;charset=utf-8") {
  const url = URL.createObjectURL(new Blob([body], {type}));
  download.href = url;
  download.hidden = false;
  return url;
}

function linkJsonDownload(download, payload) {
  return linkTextDownload(download, JSON.stringify(payload, null, 2) + "\n", "application/json;charset=utf-8");
}

async function loadLibraryDefinition(id) {
  const download = element("strategy-definition-download");
  const pine = element("strategy-pine-download");
  if (library.definitionUrl) URL.revokeObjectURL(library.definitionUrl);
  if (library.pineUrl) URL.revokeObjectURL(library.pineUrl);
  for (const link of [download, pine]) {
    link.removeAttribute("href");
    link.hidden = true;
  }
  library.definitionUrl = library.pineUrl = null;
  const item = library.items.find((entry) => entry.id === id && entry.origin === "imported");
  if (typeof URL.createObjectURL !== "function" || !item) return;
  const query = "?id=" + encodeURIComponent(id);
  const [normalized, original] = await Promise.allSettled([
    api("strategies/definition" + query), item.format === "pine" ? api("strategies/pine" + query) : null,
  ]);
  if (library.selected !== id) return;
  if (normalized.status === "fulfilled") {
    if (library.definitionUrl) URL.revokeObjectURL(library.definitionUrl);
    library.definitionUrl = linkJsonDownload(download, normalized.value);
  }
  if (original.status === "fulfilled" && typeof original.value?.source === "string") {
    if (library.pineUrl) URL.revokeObjectURL(library.pineUrl);
    library.pineUrl = linkTextDownload(pine, original.value.source);
  }
  if (!library.pending && (normalized.status === "rejected" || original.status === "rejected")) {
    libraryFeedback("One or more strategy downloads could not be prepared.", true);
  }
}

function libraryMetrics(metrics) {
  return [node("td", percent(metrics.total_return), metricClass(metrics.total_return)),
    node("td", decimal(metrics.sharpe)), node("td", percent(finite(metrics.max_drawdown) ? -Math.abs(metrics.max_drawdown) : null))];
}

function renderLibrarySensitivity(result) {
  const details = element("strategy-result-sensitivity");
  const rows = (result?.sensitivity || []).flatMap(({ticks, rows}) => rows.map((metrics) => {
    const label = result.series.find((item) => item.id === metrics.id)?.label || metrics.id;
    const row = node("tr");
    const title = node("th", label);
    title.scope = "row";
    row.append(title, node("td", integer(ticks)), ...libraryMetrics(metrics), node("td", money(metrics.total_costs)));
    return row;
  }));
  details.hidden = !rows.length;
  element("strategy-sensitivity-body").replaceChildren(...rows);
}

function renderLibraryMetrics(result) {
  const windowDetail = element("strategy-result-window-detail");
  const {holdout, development, series} = result;
  const slice = library.window === "holdout" ? holdout : library.window === "development" ? development : null;
  windowDetail.textContent = slice ? (library.window === "holdout" ? "Holdout" : "Development") +
    " metrics use separately initialized positions and equity · " + displayDate(slice.first_session) + " – " + displayDate(slice.last_session) :
    "Full-sample metrics · Ending equity reflects marked-to-market positions.";
  libraryWindowButtons.forEach((button) => {
    button.hidden = button.dataset.libraryWindow === "development" && !development;
    button.setAttribute("aria-pressed", String(button.dataset.libraryWindow === library.window));
  });
  element("strategy-result-body").replaceChildren(...series.map((item) => {
    const metrics = item[library.window];
    const row = node("tr");
    const label = node("th", item.label);
    label.scope = "row";
    row.append(label, ...libraryMetrics(metrics), node("td", integer(metrics.executions)), node("td", money(metrics.total_costs)));
    return row;
  }));
}

function renderLibraryResult() {
  const result = library.result;
  window.dispatchEvent(new CustomEvent("nq:historical-prices", {detail: result}));
  const empty = element("strategy-result-empty");
  const assumptions = element("strategy-result-assumptions");
  const windows = element("strategy-result-windows");
  const windowDetail = element("strategy-result-window-detail");
  const table = element("strategy-result-table");
  const legend = element("strategy-result-legend");
  empty.hidden = Boolean(result);
  empty.textContent = library.pending === "run" ? "Running the backtest on the shown daily dataset…" :
    "Run a daily NQ backtest to compare the strategy with the available benchmarks.";
  assumptions.hidden = windows.hidden = windowDetail.hidden = table.hidden = !result;
  element("strategy-result-title").textContent = result ? result.strategy.label + " backtest" : "Backtest comparison";
  if (!result) {
    legend.replaceChildren();
    renderLibrarySensitivity(null);
    drawLibraryChart();
    return;
  }
  const {settings, series} = result;
  assumptions.textContent = [money(settings.initial_equity) + " initial equity", money(settings.commission) + " commission per contract per side",
    integer(settings.slippage_ticks) + (settings.slippage_ticks === 1 ? " tick" : " ticks") + " of slippage per side"].join(" · ");
  renderLibraryMetrics(result);
  const tags = series.map((item, index) => {
    const key = node("span");
    const mark = node("span", undefined, "legend-mark " + libraryStyle(item.id, index).className);
    mark.setAttribute("aria-hidden", "true");
    key.append(mark, node("span", item.label));
    return key;
  });
  const boundary = node("span");
  const mark = node("span", undefined, "holdout-mark");
  mark.setAttribute("aria-hidden", "true");
  boundary.append(mark, node("span", "Holdout begins"));
  legend.replaceChildren(node("span", "Full-sample equity · USD"), ...tags, boundary);
  renderLibrarySensitivity(result);
  drawLibraryChart();
}

function drawLibraryChart() {
  const ctx = libraryContext;
  const width = libraryCanvas.clientWidth;
  const height = libraryCanvas.clientHeight;
  if (!ctx || !width || !height) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  const nativeWidth = Math.round(width * ratio);
  const nativeHeight = Math.round(height * ratio);
  if (libraryCanvas.width !== nativeWidth || libraryCanvas.height !== nativeHeight) {
    libraryCanvas.width = nativeWidth;
    libraryCanvas.height = nativeHeight;
  }
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  library.plot = null;
  libraryTooltip.hidden = true;
  if (!library.result?.dates.length) return;
  const {dates, series, holdout, times} = library.result;
  let minimum = Infinity;
  let maximum = -Infinity;
  series.forEach(({equity}) => equity.forEach((value) => {
    if (!finite(value)) return;
    minimum = Math.min(minimum, value);
    maximum = Math.max(maximum, value);
  }));
  if (!finite(minimum) || !finite(maximum)) return;
  const {low, high, step} = chartScale(minimum, maximum, 4);
  const left = 86, right = width - 17, top = 13, bottom = height - 27;
  const elapsed = Math.max(1, times.at(-1) - times[0]);
  const x = (index) => left + (times[index] - times[0]) * (right - left) / elapsed;
  const y = (value) => bottom - (value / step - low) * (bottom - top) / (high - low);
  library.plot = {x, y, left, right, top, bottom};

  ctx.font = `${window.nqAppearance?.fontSize(11) ?? 11}px ${mono}`;
  ctx.strokeStyle = "#283647";
  ctx.fillStyle = "#9aafc3";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  ctx.lineWidth = 1;
  for (let i = low; i <= high; i++) {
    const line = y(i * step);
    ctx.beginPath();
    ctx.moveTo(left, line);
    ctx.lineTo(right, line);
    ctx.stroke();
    ctx.fillText(axisMoney.format(i * step), left - 7, line);
  }
  const labels = Math.min(width < 470 ? 3 : 5, dates.length);
  const formatAxis = elapsed < 86400000 * 100 ? dailyDate : monthlyDate;
  for (let i = 0; i < labels; i++) {
    const index = Math.round((dates.length - 1) * i / Math.max(1, labels - 1));
    ctx.textAlign = i === 0 ? "left" : i === labels - 1 ? "right" : "center";
    ctx.fillText(formatAxis.format(times[index]), x(index), height - 11);
  }
  const boundary = dates.indexOf(holdout.first_session);
  if (boundary >= 0) {
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "#687f93";
    ctx.beginPath();
    ctx.moveTo(x(boundary), top);
    ctx.lineTo(x(boundary), bottom);
    ctx.stroke();
  }
  series.forEach(({id, equity}, index) => {
    const style = libraryStyle(id, index);
    ctx.strokeStyle = style.color;
    ctx.lineWidth = index === 0 ? 2.4 : 1.4;
    ctx.setLineDash(style.dash);
    ctx.lineJoin = "round";
    ctx.beginPath();
    let drawing = false;
    equity.forEach((item, day) => {
      if (!finite(item)) {
        drawing = false;
        return;
      }
      if (drawing) ctx.lineTo(x(day), y(item));
      else ctx.moveTo(x(day), y(item));
      drawing = true;
    });
    ctx.stroke();
  });
  ctx.setLineDash([]);
  if (library.focus !== null) renderLibraryPoint();
}

function renderLibraryPoint() {
  const {x, y, top, bottom, right} = library.plot;
  const {dates, series} = library.result;
  const index = library.focus;
  const line = x(index);
  const ctx = libraryContext;
  ctx.beginPath();
  ctx.lineWidth = 1;
  ctx.strokeStyle = "#687f93";
  ctx.setLineDash([3, 3]);
  ctx.moveTo(line, top);
  ctx.lineTo(line, bottom);
  ctx.stroke();
  ctx.setLineDash([]);
  const date = displayDate(dates[index]);
  const values = [];
  const text = [date];
  series.forEach(({id, label, equity}, i) => {
    const value = equity[index];
    if (!finite(value)) return;
    const row = node("p");
    row.append(node("span", label), node("strong", money(value)));
    values.push(row);
    text.push(label + " " + money(value));
    ctx.beginPath();
    ctx.fillStyle = libraryStyle(id, i).color;
    ctx.arc(line, y(value), 3.5, 0, Math.PI * 2);
    ctx.fill();
  });
  libraryTooltip.replaceChildren(node("time", date), ...values);
  libraryTooltip.hidden = false;
  libraryTooltip.style.left = Math.max(6, Math.min(right - libraryTooltip.offsetWidth, line + 8)) + "px";
  libraryTooltip.style.top = "12px";
  if (document.activeElement === libraryCanvas) element("strategy-result-reading").textContent = text.join(", ");
}

libraryCanvas.addEventListener("pointermove", (event) => {
  if (!library.plot) return;
  const {x, left, right} = library.plot;
  const cursor = event.clientX - libraryCanvas.getBoundingClientRect().left;
  if (cursor < left - 6 || cursor > right + 6) {
    if (library.focus !== null) {
      library.focus = null;
      drawLibraryChart();
    }
    return;
  }
  let low = 0, high = library.result.dates.length - 1;
  while (high - low > 1) {
    const middle = (high + low) >> 1;
    if (x(middle) < cursor) low = middle;
    else high = middle;
  }
  const closest = Math.abs(x(low) - cursor) <= Math.abs(x(high) - cursor) ? low : high;
  if (library.focus === closest) return;
  library.focus = closest;
  drawLibraryChart();
});

libraryCanvas.addEventListener("keydown", (event) => {
  if (!library.plot) return;
  const last = library.result.dates.length - 1;
  let index = library.focus ?? last;
  if (event.key === "Home") index = 0;
  else if (event.key === "End") index = last;
  else if (event.key === "ArrowLeft") index--;
  else if (event.key === "ArrowRight") index++;
  else return;
  event.preventDefault();
  library.focus = Math.max(0, Math.min(last, index));
  drawLibraryChart();
});

for (const event of ["pointerleave", "blur"]) libraryCanvas.addEventListener(event, () => {
  library.focus = null;
  drawLibraryChart();
});
new ResizeObserver(drawLibraryChart).observe(libraryCanvas.parentElement || libraryCanvas);

element("strategy-library-select").addEventListener("change", (event) => {
  libraryFeedback();
  selectLibraryStrategy(event.target.value);
});

function renderImportFormat() {
  const usePine = importFormat.value === "pine";
  element("strategy-pine-entry").hidden = !usePine;
  importFile.accept = usePine ? ".pine,text/plain" : ".json,application/json";
  importFile.required = !usePine;
  element("strategy-import-file-label").textContent = usePine ? "Or choose a .pine file" : "Strategy definition (.json)";
  const jsonExample = element("strategy-example-download");
  const pineExample = element("strategy-pine-example-download");
  jsonExample.hidden = usePine || !jsonExample.hasAttribute("href");
  pineExample.hidden = !usePine || !pineExample.hasAttribute("href");
  renderLibraryControls();
}

function highlightPineError(message) {
  const match = /\bline\s+(\d+)\b/i.exec(message);
  if (!match) return;
  const line = Number(match[1]) - 1;
  const lines = pineEditor.value.split("\n");
  if (line < 0 || line >= lines.length) return;
  const offset = lines.slice(0, line).reduce((index, text) => index + text.length + 1, 0);
  pineEditor.focus();
  pineEditor.setSelectionRange(offset, offset + lines[line].length);
}

importFormat.addEventListener("change", () => {
  importFile.value = "";
  libraryFeedback();
  renderImportFormat();
});
importFile.addEventListener("change", () => {
  pineEditor.removeAttribute("aria-invalid");
  renderLibraryControls();
});
pineEditor.addEventListener("input", () => {
  // Editing pasted text selects it as the source instead of an earlier file.
  importFile.value = "";
  pineEditor.removeAttribute("aria-invalid");
  renderLibraryControls();
});
libraryWindowButtons.forEach((button) => button.addEventListener("click", () => {
  if (!library.result || library.window === button.dataset.libraryWindow) return;
  library.window = button.dataset.libraryWindow;
  renderLibraryMetrics(library.result);
}));

element("strategy-import-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const format = importFormat.value === "pine" ? "pine" : "json";
  const file = importFile.files?.[0];
  const pasted = format === "pine" && !file ? pineEditor.value : "";
  if (library.pending || (!file && !pasted.trim())) return;
  if (file && (!file.name.toLowerCase().endsWith("." + format) || file.size === 0 || file.size > libraryFileLimit)) {
    libraryFeedback("Choose a nonempty ." + format + " strategy file up to 16 KiB.", true);
    return;
  }
  if (pasted && new TextEncoder().encode(pasted).byteLength > libraryFileLimit) {
    libraryFeedback("Paste up to 16 KiB of UTF-8 Pine Script.", true);
    return;
  }
  let pineError = "";
  library.pending = "import";
  libraryFeedback("Validating the strategy…");
  renderLibraryControls();
  try {
    let source = pasted;
    if (file) {
      try {
        source = new TextDecoder("utf-8", {fatal: true, ignoreBOM: true}).decode(await file.arrayBuffer());
      } catch {
        libraryFeedback("Save the strategy file as UTF-8 and choose it again.", true);
        return;
      }
    }
    const {strategy} = await api("strategies/import", {source, format});
    const old = library.items.findIndex((item) => item.id === strategy.id);
    if (old >= 0) library.items[old] = strategy;
    else library.items.push(strategy);
    selectLibraryStrategy(strategy.id);
    importFile.value = "";
    if (format === "pine") pineEditor.value = "";
    pineEditor.removeAttribute("aria-invalid");
    libraryFeedback(strategy.label + " is ready to backtest.");
  } catch (error) {
    libraryFeedback(error.server ? error.message : "Could not import the strategy definition.", true);
    if (pasted && error.server) pineError = error.message;
  } finally {
    library.pending = null;
    renderLibraryList();
    if (pineError) {
      pineEditor.setAttribute("aria-invalid", "true");
      highlightPineError(pineError);
    }
  }
});

element("strategy-backtest-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!library.selected || !library.dataset || library.pending) return;
  library.pending = "run";
  library.result = null;
  library.focus = null;
  libraryFeedback();
  renderLibraryControls();
  renderLibraryResult();
  try {
    const result = await api("strategies/run", {id: library.selected});
    library.result = {...result, times: result.dates.map((day) => isoDate(day).valueOf())};
    library.window = "full";
    renderLibraryDataset(result.dataset);
    libraryFeedback("Backtest complete. Review the full sample and holdout results.");
  } catch (error) {
    libraryFeedback(error.server ? error.message : "Could not complete the backtest.", true);
  } finally {
    library.pending = null;
    renderLibraryControls();
    renderLibraryResult();
  }
});

async function loadStrategyLibrary() {
  if (library.pending) return;
  const previousSelection = library.selected;
  library.pending = "load";
  renderLibraryControls();
  try {
    const data = await api("strategies");
    library.items = data.strategies;
    library.selected = library.items.some(({id}) => id === previousSelection) ? previousSelection : library.items[0]?.id || "";
    if (library.result && (library.result.strategy.id !== library.selected
        || library.result.dataset.fingerprint !== data.dataset.fingerprint)) {
      library.result = null;
      library.focus = null;
      renderLibraryResult();
    }
    library.dataset = data.dataset;
    if (typeof URL.createObjectURL === "function") {
      const example = element("strategy-example-download");
      const pine = element("strategy-pine-example-download");
      if (data.example && !example.hasAttribute("href")) linkJsonDownload(example, data.example);
      if (data.pine_example && !pine.hasAttribute("href")) linkTextDownload(pine, data.pine_example);
    }
    if (library.selected !== previousSelection) loadLibraryDefinition(library.selected);
  } catch (error) {
    libraryFeedback(error.server ? error.message : "Could not load the strategy library.", true);
  } finally {
    library.pending = null;
    renderLibraryDataset(library.dataset);
    renderLibraryList();
    renderImportFormat();
  }
}

document.addEventListener("nq:page-change", (event) => {
  if (event.detail.page === "strategies") loadStrategyLibrary();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && activePage === "strategies") loadStrategyLibrary();
});
renderNavigation();
refreshState();
window.setInterval(refreshState, 2500);
