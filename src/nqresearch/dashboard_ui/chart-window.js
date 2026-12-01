"use strict";

(() => {
  let popup = null;
  document.addEventListener("click", (event) => {
    const link = event.target.closest?.("a[data-chart-popout]");
    if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey
        || event.shiftKey || event.altKey) return;
    try {
      if (!popup || popup.closed || popup.location.pathname !== "/chart") {
        popup = window.open(link.href, link.target, "popup,width=1360,height=900");
      }
      if (!popup) return;
      event.preventDefault();
      popup.focus();
    } catch {
      // Let the link open with the browser's normal window or tab settings.
    }
  });

  const shell = document.getElementById("chart-window-shell");
  if (!shell) return;

  const csrf = document.querySelector('meta[name="nq-csrf"]').content;
  const badge = document.getElementById("chart-window-status");
  const contractBadge = document.getElementById("chart-window-contract");
  const symbolBadge = document.getElementById("chart-window-symbol");
  const lastPrice = document.getElementById("chart-window-last");
  const note = document.getElementById("chart-window-note");
  const fullscreen = document.getElementById("chart-window-fullscreen");
  const fullscreenNote = document.getElementById("chart-window-fullscreen-note");
  const ticketToggle = document.getElementById("chart-window-trade");
  const accountToggle = document.getElementById("chart-window-account-toggle");
  const ticketPanel = document.getElementById("chart-window-ticket");
  const accountPanel = document.getElementById("chart-window-account");
  const gateBadge = document.getElementById("chart-window-gate");
  const gateLabel = document.getElementById("gate-label");
  const gateSwitch = document.getElementById("gate-switch");
  const gateDescription = document.getElementById("gate-description");
  const routeDetail = document.getElementById("routing-detail");
  const quantity = document.getElementById("order-quantity");
  const side = document.getElementById("order-side");
  const orderFeedback = document.getElementById("chart-window-order-feedback");
  const statuses = {
    disconnected: ["Disconnected", "neutral"], connecting: ["Connecting", "caution"],
    waiting: ["Waiting for quotes", "caution"], live: ["Live", "ready"], stale: ["Stale", "caution"],
    reconnecting: ["Reconnecting", "caution"], unavailable: ["Unavailable", "stopped"], paused: ["Paused", "neutral"],
  };
  const noConnection = {status: "disconnected", message: "Connect TopstepX in the trading workspace to load futures bars."};
  let timer = null;
  let pending = null;
  let state = null;
  let source = null;
  let resume = false;
  let lastStateRead = 0;
  let online = false;
  let sequence = 0;
  let placing = false;
  let changingGate = false;

  function fullscreenState() {
    const active = Boolean(document.fullscreenElement);
    fullscreen.textContent = active ? "Exit fullscreen" : "Fullscreen";
    fullscreen.setAttribute("aria-pressed", String(active));
    fullscreenNote.hidden = true;
  }

  async function toggleFullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else if (document.fullscreenEnabled) await document.documentElement.requestFullscreen();
      else throw new Error("Fullscreen is unavailable.");
      fullscreenState();
    } catch {
      fullscreenNote.textContent = "The chart fills this window. Use your browser’s fullscreen command for a larger view.";
      fullscreenNote.hidden = false;
    }
  }

  fullscreen.addEventListener("click", toggleFullscreen);
  document.addEventListener("fullscreenchange", fullscreenState);

  function showPanel(button, panel, show) {
    panel.hidden = !show;
    button.setAttribute("aria-expanded", String(show));
  }

  ticketToggle.addEventListener("click", () => showPanel(ticketToggle, ticketPanel, ticketPanel.hidden));
  accountToggle.addEventListener("click", () => {
    const show = accountPanel.hidden;
    showPanel(accountToggle, accountPanel, show);
    if (show) accountPanel.scrollIntoView({block: "nearest"});
  });
  document.addEventListener("nq:order-ticket-open", () => showPanel(ticketToggle, ticketPanel, true));
  new ResizeObserver(() => {
    const header = shell.querySelector(".chart-window-header");
    shell.style.setProperty("--chart-window-header-bottom", header.offsetHeight + 5 + "px");
  }).observe(shell.querySelector(".chart-window-header"));

  async function api(path, body, signal) {
    const init = {
      cache: "no-store", headers: {"Accept": "application/json", "X-NQ-CSRF": csrf}, signal,
    };
    if (body !== undefined) {
      init.method = "POST";
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    } else if (!signal && typeof AbortSignal.timeout === "function") init.signal = AbortSignal.timeout(6000);
    const response = await fetch("/api/" + path, init);
    const data = await response.json();
    if (response.ok) return data;
    const error = new Error(data.error || "The dashboard could not complete the request.");
    error.server = true;
    error.state = data.state;
    throw error;
  }

  function feedback(message = "", problem = false) {
    orderFeedback.hidden = !message;
    orderFeedback.textContent = message;
    orderFeedback.classList.toggle("problem", problem);
  }

  function compatibleMarket(data, status) {
    return status?.platform === "topstepx" && Boolean(data?.contract) && data.contract === status.snapshot?.instrument
      && data.revision === status.connection_revision;
  }

  function connected() {
    return online && compatibleMarket(source, state);
  }

  function tradingStatus() {
    window.nqChartAccount?.update(state, online);
    const active = Boolean(state?.armed);
    const available = connected();
    const inFlight = Boolean(state?.in_flight) || placing;
    const locked = !available || changingGate || inFlight;
    const canEnable = Boolean(available && state.ready && state.allow_broker_orders);
    const label = !online ? ["Unavailable", "caution"] : active ? ["ON", "ready"] : ["OFF", "stopped"];
    for (const element of [gateBadge, gateLabel]) {
      element.textContent = label[0];
      element.className = "status-pill " + label[1];
    }
    gateSwitch.checked = online && active;
    gateSwitch.disabled = !online || changingGate || (!active && (!canEnable || inFlight));
    gateDescription.textContent = !online ? "Waiting for the local order authorization state."
      : changingGate ? "Updating order authorization…"
      : active && inFlight ? "An order request is in progress. You can switch off now."
      : active ? "Order placement is enabled in both windows."
      : inFlight ? "Wait for the current order request to finish."
      : state.review_required ? state.review_required
      : !available ? "Connect TopstepX in the trading workspace to enable this switch."
      : !state.allow_broker_orders ? "Start Tickspan in Trading mode to enable this switch."
      : !state.ready ? state.connection_error || state.snapshot?.note || "Check your TopstepX account and contract."
      : "Off blocks new orders. Orders already at the broker can still fill.";
    routeDetail.hidden = false;
    const snapshot = state?.snapshot;
    routeDetail.textContent = state?.review_required || (available ? ["TopstepX", snapshot.mode,
      "Account " + snapshot.account, snapshot.instrument, !state.allow_broker_orders && "Broker routing disabled"]
      .filter(Boolean).join(" · ") : "Select a TopstepX account and contract in the trading workspace.");
    quantity.max = String(state?.max_contracts || 1);
    side.disabled = quantity.disabled = locked;
    window.marketOrders.renderControl(available ? state : null, {
      online, locked, canEnable: canEnable && !locked, canPlace: !locked && active && state.ready,
      api: accountApi, place, setGate, feedback, selectInstrument,
    });
  }

  function acceptState(next, ticket, render = true) {
    if (ticket !== sequence || !next) return false;
    state = next;
    online = true;
    if (render) tradingStatus();
    return true;
  }

  function localError(message) {
    const error = new Error(message);
    error.server = true;
    return error;
  }

  async function withOrder(work, readMarket = false) {
    if (!connected() || placing || changingGate || state?.in_flight) {
      throw localError("Wait for the current order action to finish and verify the TopstepX connection.");
    }
    const ticket = ++sequence;
    placing = true;
    let confirmed = false;
    try {
      const pending = work();
      tradingStatus();
      const data = await pending;
      if (readMarket && ticket === sequence) {
        source = compatibleMarket(data.market, data.state) ? data.market : null;
        publishSource(source || noConnection, data.state);
      }
      confirmed = acceptState(data.state, ticket, false);
      return data;
    } catch (error) {
      if (error.state) confirmed = acceptState(error.state, ticket, false);
      else if (!error.server && ticket === sequence) online = false;
      throw error;
    } finally {
      if (confirmed) lastStateRead = Date.now();
      placing = false;
      tradingStatus();
      schedule();
    }
  }

  function accountApi(path, body) {
    return body === undefined ? api(path) : withOrder(() => api(path, body));
  }

  function place(work) {
    if (!state?.armed || !state.ready) throw localError("Order placement is off or unavailable.");
    return withOrder(() => work(api));
  }

  async function selectInstrument(instrument, revision) {
    if (!connected() || revision !== state.connection_revision) {
      throw localError("The chart contract changed. Review the account and try again.");
    }
    feedback("Switching chart contract…");
    try {
      return await withOrder(() => api("instrument/select", {instrument, revision}), true);
    } finally {
      feedback();
    }
  }

  async function setGate(on, revisions) {
    if (!online || changingGate || (on && (!connected() || !state.ready || placing))) return false;
    const ticket = ++sequence;
    changingGate = true;
    feedback();
    tradingStatus();
    try {
      const next = await api(on ? "arm" : "disarm", on ? {confirm: true, ...revisions} : {});
      acceptState(next, ticket);
      return on === Boolean(next.armed);
    } catch (error) {
      if (error.state) acceptState(error.state, ticket);
      else if (ticket === sequence) online = false;
      feedback(error.server ? error.message : "Order authorization could not be confirmed.", true);
      return false;
    } finally {
      changingGate = false;
      tradingStatus();
      schedule();
    }
  }

  function renderStatus(data) {
    const [label, tone] = statuses[data.status] || statuses.unavailable;
    if (badge.textContent !== label) {
      badge.textContent = label;
      badge.className = "status-pill " + tone;
    }
    const contract = data.instrument_name || data.contract || "";
    if (contractBadge.textContent !== contract) contractBadge.textContent = contract;
    if (symbolBadge) {
      const symbol = data.symbol ? "/" + data.symbol.replace(/^\//, "") : "Futures";
      if (symbolBadge.textContent !== symbol) symbolBadge.textContent = symbol;
    }
    window.nqChartPrices.showLast(lastPrice, data.quote, data.tick_size, data.status);
    const message = data.status === "paused"
      ? "In Market, open the feed status menu and select Start feed."
      : data.message || "";
    if (note.textContent !== message) note.textContent = message;
    note.hidden = data.status === "live" || !message;
  }

  function publishSource(data, verified = state) {
    const key = compatibleMarket(data, verified)
      ? JSON.stringify([verified.platform, verified.snapshot.account, data.contract, data.revision]) : null;
    renderStatus(data);
    document.dispatchEvent(new CustomEvent("nq:market-source", {detail: {...data, context_key: key}}));
  }

  function schedule(delay = 0) {
    window.clearTimeout(timer);
    if (!document.hidden) timer = window.setTimeout(refresh, delay);
  }

  async function refresh() {
    if (pending || document.hidden) return;
    const startedAt = window.performance?.now();
    const request = new AbortController();
    pending = request;
    const ticket = sequence;
    const deadline = window.setTimeout(() => request.abort(), 7500);
    const current = () => pending === request && !document.hidden && sequence === ticket;
    let delay = 600;
    try {
      const cursor = resume ? null : source?.cursor;
      resume = false;
      const after = Number.isSafeInteger(cursor) ? cursor : 0;
      const path = "market?after=" + after + (window.nqMarketChart?.deltaQuery() || "");
      const readState = !state || Date.now() - lastStateRead >= 1000;
      const wasConnected = Boolean(source);
      let published = null;
      const readMarket = api(path, undefined, request.signal).then(data => {
        // Quotes for the previously verified route can paint immediately.
        // An unknown or changed route still waits for session validation.
        if (current() && compatibleMarket(source, state) && compatibleMarket(data, state)) {
          source = published = data;
          publishSource(source);
        }
        return data;
      });
      let [data, next] = await Promise.all([
        readMarket, readState ? api("state", undefined, request.signal) : null,
      ]);
      const accountChanged = Number.isSafeInteger(data.account_update) && data.account_update > (state?.account_update ?? -1);
      if (!next && (accountChanged || (data.contract && !compatibleMarket(data, state)))) {
        next = await api("state", undefined, request.signal);
      }
      if (!current()) return;
      if (!placing && !changingGate && next) lastStateRead = Date.now();
      next = !placing && !changingGate && next ? next : state;
      source = compatibleMarket(data, next) ? data : null;
      if (!published || source !== published) publishSource(source || noConnection, next);
      if (!placing && !changingGate && (next !== state || wasConnected !== Boolean(source) || !online)) acceptState(next, ticket);
      if (data.can_pause) delay = window.nqMarketChart?.pollDelay(startedAt) ?? 40;
      else if (!data.contract) delay = 2500;
    } catch {
      if (pending === request && !document.hidden && sequence === ticket && !placing && !changingGate) {
        online = false;
        tradingStatus();
        publishSource({...source, status: "unavailable", stream_status: "unavailable", can_pause: false,
          message: "Could not reach the local market feed. Retrying…"});
      }
    } finally {
      window.clearTimeout(deadline);
      if (pending === request) {
        pending = null;
        schedule(delay);
      }
    }
  }

  function stopPolling() {
    window.clearTimeout(timer);
    if (pending) pending.abort();
    pending = null;
    lastStateRead = 0;
  }

  function resumePolling() {
    if (document.hidden) return;
    resume = true;
    schedule();
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopPolling();
    else resumePolling();
  });
  window.addEventListener("pagehide", stopPolling);
  window.addEventListener("pageshow", resumePolling);
  document.dispatchEvent(new CustomEvent("nq:page-change", {detail: {page: "market"}}));
  tradingStatus();
  schedule();
})();
