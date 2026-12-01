"use strict";

(() => {
  const byId = (id) => document.getElementById(id);
  const fields = byId("market-order-fields");
  if (!fields) return;

  const kind = byId("order-kind");
  const side = byId("order-side");
  const price = byId("order-price");
  const quantity = byId("order-quantity");
  const stop = byId("order-stop-loss");
  const target = byId("order-take-profit");
  const bracket = byId("order-bracket");
  const placeButton = byId("place-order-button");
  const orderForm = byId("order-form");
  const sideButtons = {sell: byId("ticket-sell"), buy: byId("ticket-buy")};
  const typeButtons = {market: byId("ticket-market"), limit: byId("ticket-limit"), stop: byId("ticket-stop")};
  const quoteValues = {bid: byId("ticket-bid"), ask: byId("ticket-ask")};
  const quoteNote = byId("ticket-quote-state");
  const limitSettings = byId("order-limit-settings");
  const limitSummary = byId("order-limit-summary");
  const limitValue = byId("order-limit-value");
  const limitSave = byId("order-limit-save");
  const limitNote = byId("order-limit-note");
  const gateSwitch = byId("gate-switch");
  const gateDialog = byId("gate-dialog");
  const gateDismissWarning = byId("gate-dismiss-warning");
  const reload = byId("market-account-refresh");
  const dialog = byId("market-management-dialog");
  const form = byId("market-management-form");
  const protectionDialog = byId("market-protection-dialog");
  const protectionForm = byId("market-protection-form");
  const protectionSubmit = byId("market-protection-submit");
  const changeInput = byId("market-management-input");
  const confirm = byId("market-management-submit");
  const tabs = Array.from(document.querySelectorAll("[data-account-tab]"));
  const accountScope = byId("market-scope-account");
  const contractScope = byId("market-scope-contract");
  const scopeControls = byId("market-account-scope");
  const names = {
    market: "Market", limit: "Limit", stop: "Stop", trailing_stop: "Trailing stop",
    stop_limit: "Stop limit", join_bid: "Join bid", join_ask: "Join ask",
    buy: "Buy", sell: "Sell", long: "Long", short: "Short",
    open: "Open", pending: "Pending", pending_cancellation: "Cancel pending",
    suspended: "Suspended", unknown: "Unknown",
  };
  const pollDelay = 8000;
  const quoteLifetime = 15000;
  const warningPrefix = "nq-order-warning-accepted:";
  const prices = window.nqChartPrices;
  const usd = new Intl.NumberFormat(undefined, {style: "currency", currency: "USD"});
  const contractPrice = new Intl.NumberFormat(undefined, {maximumFractionDigits: 10});
  const dates = new Intl.DateTimeFormat(undefined, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
  const numeric = (value) => typeof value === "number" && Number.isFinite(value);
  const positive = value => numeric(value) && value > 0;
  const tickSize = () => prices.tickSize(connection?.tickSize);
  const tickPrice = (value) => prices.aligned(value, tickSize());
  const numberText = (value) => numeric(value) ? prices.format(value, tickSize()) : "—";
  const money = (value) => numeric(value) ? usd.format(value) : "—";
  const dateText = (value) => value && Number.isFinite(Date.parse(value)) ? dates.format(Date.parse(value)) : "—";
  const label = (value) => Object.hasOwn(names, value) ? names[value] : "—";

  let config = null;
  let connection = null;
  let quoteSource = null;
  let quoteExpiry = null;
  let displayedQuotes = {};
  let selected = null;
  let details = null;
  let detailsKey = "null";
  let connectionVersion = 0;
  let active = ["/", "/market", "/market/", "/chart"].includes(location.pathname) && (!location.hash || location.hash === "#market");
  let timer = null;
  let reading = false;
  let managing = false;
  let chartModification = null;
  let submitting = false;
  let savingLimit = false;
  let authorizationIntent = 0;
  let gateWarning = null;
  let accountNotice = "";
  let activityScope = "account";
  let activeTab = "working";
  let viewingContract = false;
  let renderKey = "";
  let renderedDetails = "";
  let rowControls = [];
  let chartTicketKey = "";
  let requestedRefresh = false;
  let protection = null;
  let protectionKey = "";
  let protectionNotice = "";
  let protectionTimer = null;
  let protectionRead = 0;
  let protectionReading = false;
  let protectionWriting = false;
  let protectionSelection = null;
  const protectionNames = {stop: "stop loss", target: "take profit"};

  function textElement(tag, text, css) {
    const el = document.createElement(tag);
    el.textContent = text ?? "—";
    if (css) el.className = css;
    return el;
  }

  function reportAction(message = "", problem = false) {
    const output = byId("market-management-feedback");
    output.hidden = !message;
    output.textContent = message;
    output.classList.toggle("problem", problem);
  }

  function topstepConnected() {
    return Boolean(active && config?.online && connection?.platform === "topstepx" &&
      connection.account != null && connection.instrument);
  }

  function draftAvailable() {
    return topstepConnected() && !config.locked && !submitting && !managing && !protectionWriting
      && !dialog.open && !protectionDialog.open;
  }

  function placementAvailable() {
    return Boolean(active && connection?.armed && config?.online && config.canPlace && typeof config.place === "function" && !submitting
      && !managing && !protectionWriting && !dialog.open && !gateDialog.open && !protectionDialog.open);
  }

  function limitAvailable() {
    return Boolean(active && config?.online && !config.locked && !connection?.armed && !savingLimit
      && Number.isSafeInteger(connection?.revision) && Number.isSafeInteger(connection?.generation));
  }

  function renderOrderLimit() {
    const cap = config?.maxContracts ?? 1;
    const ceiling = config?.maxAllowedContracts ?? cap;
    limitSummary.textContent = "Routing & limits · " + cap + " max";
    const editable = limitAvailable();
    limitValue.max = String(ceiling);
    limitValue.disabled = !editable;
    const count = limitValue.valueAsNumber;
    limitSave.disabled = !editable || !Number.isSafeInteger(count) || count < 1 || count > ceiling || count === cap;
    limitNote.textContent = connection?.armed ? "Turn order placement off to change the limit."
      : "Applies to new orders and net positions in this session. Broker account limits still apply.";
  }

  function openOrderLimit(suggestedLimit) {
    document.dispatchEvent(new CustomEvent("nq:order-ticket-open"));
    limitSettings.open = true;
    if (Number.isSafeInteger(suggestedLimit) && suggestedLimit > config?.maxContracts
        && suggestedLimit <= config.maxAllowedContracts) {
      limitValue.value = String(suggestedLimit);
      renderOrderLimit();
    }
    (limitValue.disabled ? limitSummary : limitValue).focus();
  }

  limitValue.addEventListener("input", renderOrderLimit);
  limitSave.addEventListener("click", async () => {
    const count = limitValue.valueAsNumber;
    renderOrderLimit();
    if (limitSave.disabled) return;
    const {api, feedback} = config;
    savingLimit = true;
    renderOrderLimit();
    try {
      await api("order-limit", {max_contracts: count, ...revisions(connection)});
      feedback("Contract limit set to " + count + ". Order placement is OFF.");
    } catch (error) {
      feedback(error.server ? error.message : "Could not verify the contract limit. Check the current value.", true);
    } finally {
      savingLimit = false;
      renderOrderLimit();
    }
  });

  function setTicketText(id, value) {
    const node = byId(id);
    if (node.textContent !== value) node.textContent = value;
  }

  function renderTicketQuotes() {
    const topstep = connection?.platform === "topstepx";
    const expectedContext = JSON.stringify([connection?.platform, connection?.account, connection?.instrument,
      connection?.revision]);
    const current = topstep && config?.online && active && document.visibilityState !== "hidden" && quoteSource
      && quoteSource.contract === connection.instrument && quoteSource.revision === connection.revision
      && quoteSource.context === expectedContext;
    const quote = current && quoteSource.quote;
    const at = Date.parse(quote?.at);
    const received = Date.parse(quote?.received_at);
    const observedAt = Number.isFinite(at)
      ? Math.min(at, Number.isFinite(received) ? received : at) : received;
    const now = Date.now();
    const age = now - observedAt;
    const fresh = current && quoteSource.status === "live" && age >= -2000 && age < quoteLifetime;
    const deadline = observedAt + quoteLifetime;
    if (quoteExpiry && (!fresh || quoteExpiry.deadline > deadline)) {
      window.clearTimeout(quoteExpiry.timer);
      quoteExpiry = null;
    }
    if (fresh && !quoteExpiry) {
      quoteExpiry = {deadline, timer: window.setTimeout(() => {
        quoteExpiry = null;
        renderTicketQuotes();
      }, deadline - now)};
    }
    const bid = fresh && positive(quote?.bid) ? quote.bid : null;
    const ask = fresh && positive(quote?.ask) ? quote.ask : null;
    const tick = tickSize();
    if (bid !== displayedQuotes.bid || ask !== displayedQuotes.ask || tick !== displayedQuotes.tick) {
      for (const [field, value] of [["bid", bid], ["ask", ask]]) {
        if (value === displayedQuotes[field] && tick === displayedQuotes.tick) continue;
        const formatted = prices.format(value, tick);
        if (quoteValues[field].textContent !== formatted) quoteValues[field].textContent = formatted;
      }
      displayedQuotes = {bid, ask, tick};
    }
    const spread = bid !== null && ask !== null && ask >= bid && positive(connection?.tickSize)
      ? (ask - bid) / connection.tickSize : NaN;
    const ticks = Math.round(spread);
    let note = topstep ? "Waiting for market quotes" : "Quotes unavailable on this route";
    if (current && quoteSource.status === "paused") note = "Market feed paused";
    else if (current && quoteSource.status === "unavailable") note = "Market feed unavailable";
    else if (current && quoteSource.status === "reconnecting") note = "Market feed reconnecting";
    else if (current && (quoteSource.status === "stale" || (quoteSource.status === "live" && !fresh))) note = "Quotes expired";
    else if (bid !== null || ask !== null) {
      note = Number.isSafeInteger(ticks) && Math.abs(ticks - spread) < 1e-6
        ? "Live · " + ticks + (ticks === 1 ? " tick spread" : " ticks spread") : "Live quotes";
    }
    if (quoteNote.textContent !== note) quoteNote.textContent = note;
    const live = String(bid !== null || ask !== null);
    if (quoteNote.dataset.live !== live) quoteNote.dataset.live = live;
  }

  function renderTicketSummary(supported, askPrice) {
    const count = quantity.valueAsNumber;
    const validQuantity = Number.isSafeInteger(count) && count >= 1 && count <= (config?.maxContracts ?? 0);
    const hasTick = supported && positive(connection?.tickSize);
    const tickValue = supported && positive(connection?.tickValue) ? connection.tickValue : null;
    const orderTick = validQuantity && tickValue !== null ? count * tickValue : null;
    const symbol = connection?.symbol;
    setTicketText("ticket-instrument", [symbol, connection?.label].filter(Boolean).join(" · ") || "Select a route");
    setTicketText("ticket-size-limit", config ? "Max " + config.maxContracts : "");
    byId("ticket-economics").hidden = !hasTick;
    setTicketText("ticket-min-tick", hasTick ? numberText(connection.tickSize) + " pts" : "—");
    setTicketText("ticket-tick-value", money(tickValue));
    setTicketText("ticket-order-tick-value", money(orderTick));

    const distances = [stop.valueAsNumber, target.valueAsNumber];
    const validDistance = value => Number.isSafeInteger(value) && value > 0;
    setTicketText("ticket-exit-summary", distances.every(validDistance) ? "Auto OCO"
      : stop.value || target.value ? "Enter both" : "Optional");
    const estimatedDollars = distance => orderTick !== null && validDistance(distance) && numeric(distance * orderTick)
      ? "Est. " + money(distance * orderTick) : "";
    setTicketText("ticket-stop-value", estimatedDollars(distances[0]));
    setTicketText("ticket-target-value", estimatedDollars(distances[1]));

    placeButton.dataset.side = side.value;
    setTicketText("ticket-submit-title", submitting ? "Submitting…" : side.value === "sell" ? "Place sell order" : "Place buy order");
    const size = validQuantity ? count + (count === 1 ? " contract" : " contracts") : "Enter contract size";
    const level = askPrice && tickPrice(price.valueAsNumber) ? " @ " + numberText(price.valueAsNumber) : "";
    setTicketText("ticket-submit-detail", [size, symbol, label(supported ? kind.value : "market") + level]
      .filter(Boolean).join(" · "));
  }

  function renderTicket() {
    const supported = connection?.platform === "topstepx";
    const drafting = draftAvailable();
    fields.hidden = !supported;
    const askPrice = supported && kind.value !== "market";
    byId("order-price-field").hidden = !askPrice;
    byId("order-price-label").textContent = kind.value === "stop" ? "Stop trigger price" : "Limit price";
    price.min = price.step = String(tickSize());
    byId("order-price-help").textContent = "Price increment " + prices.format(tickSize(), tickSize());
    price.required = askPrice;
    price.disabled = !drafting || !askPrice;
    kind.disabled = stop.disabled = target.disabled = !drafting;
    if (supported) side.disabled = quantity.disabled = !drafting;
    for (const [name, button] of Object.entries(sideButtons)) {
      button.disabled = side.disabled;
      button.setAttribute("aria-pressed", String(name === side.value));
    }
    for (const [name, button] of Object.entries(typeButtons)) {
      button.disabled = !drafting;
      button.setAttribute("aria-pressed", String(name === kind.value));
    }
    bracket.dataset.configured = String(supported && Boolean(stop.value && target.value));
    stop.setCustomValidity(drafting && target.value && !stop.value ? "Enter stop loss ticks for this bracket." : "");
    target.setCustomValidity(drafting && stop.value && !target.value ? "Enter take profit ticks for this bracket." : "");
    const canPlace = placementAvailable();
    if (config) placeButton.disabled = !canPlace;
    const busy = String(submitting);
    if (placeButton.getAttribute("aria-busy") !== busy) placeButton.setAttribute("aria-busy", busy);
    renderTicketSummary(supported, askPrice);
    renderTicketQuotes();
    renderOrderLimit();
    const signature = JSON.stringify([connection, drafting, canPlace, side.value, kind.value,
      price.value, stop.value, target.value, quantity.value, config?.maxContracts, dialog.open,
      chartModification, protectionKey, protectionNotice, protectionWriting]);
    if (signature !== chartTicketKey) {
      chartTicketKey = signature;
      document.dispatchEvent(new CustomEvent("nq:chart-orders-change"));
    }
  }

  function ticket() {
    if (connection?.platform !== "topstepx") {
      return {kind: "market", price: null, stop_loss_ticks: null, take_profit_ticks: null};
    }
    return {
      kind: kind.value,
      price: kind.value === "market" ? null : price.valueAsNumber,
      stop_loss_ticks: stop.value ? stop.valueAsNumber : null,
      take_profit_ticks: target.value ? target.valueAsNumber : null,
    };
  }

  function publishLayers() {
    document.dispatchEvent(new CustomEvent("nq:working-orders", {detail: {
      contract_id: details?.contract_id ?? null,
      orders: details?.orders ?? [],
      positions: (details?.positions ?? []).map((position) => ({...position, price: position.average_price})),
      fills: details?.fills ?? [],
    }}));
  }

  function setDetails(next) {
    const nextKey = JSON.stringify(next);
    const changed = detailsKey !== nextKey;
    const previous = details?.positions?.[0];
    details = next;
    detailsKey = nextKey;
    if (next?.positions?.length && (!previous || !isCurrentPosition(previous))) scheduleProtection(0);
    if (!needsProtectionRead()) window.clearTimeout(protectionTimer);
    if (changed) publishLayers();
    renderProtectionDialog();
    if (!selected || !dialog.open) return;
    const {action, item, revision, view} = selected;
    const current = action === "close" ? details?.positions[0] : details?.orders.find(order => order.id === item.id);
    const sameItem = action === "close" ? isCurrentPosition(item) : current && sameWorkingOrder(current, item);
    if (revision !== details?.revision || !actionAvailable(action) || !sameItem ||
        (action === "modify" && !sameAuthorization(view)) ||
        (action === "modify" && !current.can_modify) || (action === "cancel" && !current.can_cancel)) {
      dialog.close();
    }
  }

  function detailsAvailable() {
    return active && config?.online && connection?.platform === "topstepx" && connection.account != null &&
      connection.instrument && document.visibilityState !== "hidden";
  }

  function workingOrderCount() {
    return details?.contract_working_order_count ?? details?.working_order_count ?? details?.orders.length ?? 0;
  }

  function actionAvailable(action) {
    return Boolean(details?.can_manage && config?.online && !config?.locked && !submitting && !managing
      && !protectionWriting && !protectionDialog.open &&
      (!Number.isSafeInteger(config.tradeRevision) || config.tradeRevision === details.revision) &&
      (action !== "modify" || connection?.armed) && (action !== "close" || workingOrderCount() === 0));
  }

  function chartState() {
    if (!topstepConnected()) return null;
    const restoreProblem = hasSavedProtection() ? protectionRestoreProblem(details?.positions?.[0]) : null;
    return {
      contract: connection.instrument,
      context: JSON.stringify([connection.account, connection.instrument, connection.revision]),
      connectionRevision: connection.revision, authorizationGeneration: connection.generation,
      tradeRevision: details?.revision,
      tickSize: tickSize(), quantity: quantity.valueAsNumber, maxContracts: config.maxContracts,
      verifiedTickSize: connection.tickSize, tickValue: connection.tickValue,
      canDraft: draftAvailable(), canPlace: placementAvailable(),
      canModify: actionAvailable("modify") && !dialog.open,
      canCancel: actionAvailable("cancel"),
      canClosePosition: actionAvailable("close") && !dialog.open && !gateDialog.open,
      positionCloseBlocked: actionAvailable("cancel") && workingOrderCount() > 0,
      draft: {...ticket(), side: side.value},
      modification: chartModification ?? (dialog.open && selected?.action === "modify" ?
        {order: selected.item, price: changeInput.valueAsNumber} : null),
      orders: details?.orders ?? [],
      positions: details?.positions ?? [],
      fills: details?.fills ?? [],
      hasPositionDetails: details !== null,
      protection, protectionNotice,
      canRestoreProtection: restoreProblem === "",
      protectionRestoreProblem: restoreProblem,
      canCancelProtection: (protection?.status === "armed"
        || (protection?.can_cancel_saved === true && Boolean(savedProtection(details?.positions?.[0]))))
        && !config.locked && !submitting && !managing && !protectionWriting
        && !protectionDialog.open && !dialog.open && !gateDialog.open,
    };
  }

  function stageChartDraft(nextSide, nextKind, nextPrice, contractCount) {
    const market = nextKind === "market";
    if (!draftAvailable() || !["buy", "sell"].includes(nextSide) || !["market", "stop", "limit"].includes(nextKind)
        || (nextPrice !== undefined && (market || !tickPrice(nextPrice)))
        || (contractCount !== undefined && (!Number.isSafeInteger(contractCount)
          || contractCount < 1 || contractCount > config.maxContracts))) return false;
    side.value = nextSide;
    kind.value = nextKind;
    if (market) price.value = "";
    else if (nextPrice !== undefined) price.value = nextPrice;
    if (contractCount !== undefined) quantity.value = contractCount;
    return true;
  }

  function setChartDraft(nextSide, nextKind, nextPrice, focus = false, contractCount) {
    if (!stageChartDraft(nextSide, nextKind, nextPrice, contractCount)) return false;
    renderTicket();
    if (focus) {
      document.dispatchEvent(new CustomEvent("nq:order-ticket-open"));
      (nextKind === "market" ? quantity : price).focus({preventScroll: true});
    }
    return true;
  }

  function clearChartDraft(reference) {
    const current = chartState();
    if (!current?.canDraft || current.context !== reference?.context || !["stop", "limit"].includes(kind.value)
        || current.draft.side !== reference.side || current.draft.kind !== reference.kind
        || current.draft.price !== reference.price) return false;
    kind.value = "market";
    price.value = stop.value = target.value = "";
    bracket.open = false;
    renderTicket();
    typeButtons.market.focus({preventScroll: true});
    return true;
  }

  function setChartBracket(field, ticks) {
    if (!draftAvailable() || !["stop", "target"].includes(field) || !Number.isSafeInteger(ticks) || ticks <= 0) return false;
    (field === "stop" ? stop : target).value = ticks;
    bracket.open = true;
    renderTicket();
    return true;
  }

  function finishDraft(submittedSide, submittedKind, submittedPrice) {
    if (side.value !== submittedSide || kind.value !== submittedKind || price.valueAsNumber !== submittedPrice) return;
    price.value = "";
  }

  function revisions(view) {
    return {expected_connection_revision: view.revision, expected_authorization_generation: view.generation};
  }

  function sameAuthorization(view) {
    return Boolean(active && config?.online && view && connection && view.intent === authorizationIntent
      && ["platform", "account", "instrument", "revision", "generation"].every(key => connection[key] === view[key]));
  }

  function matchingProtection(value) {
    return value && connection && value.connection_revision === connection.revision
      && value.authorization_generation === connection.generation
      && String(value.account) === String(connection.account) && value.contract_id === connection.instrument;
  }

  function applyProtection(value) {
    if (!matchingProtection(value) || !Number.isSafeInteger(value.revision)) return false;
    const previous = protection;
    const previousKey = protectionKey;
    const oldNotice = protectionNotice;
    protection = value;
    // The latest trade price guides a drag but doesn't change the visibility
    // or controls of a saved or armed exit.
    protectionKey = JSON.stringify([
      value.revision, value.status, value.stop, value.target, value.position_id, value.position_timestamp,
      value.side, value.quantity, value.average_price, value.saved_levels, value.position_verified,
      value.can_configure, value.can_cancel_saved, value.message,
    ]);
    if (protectionNotice === "Dashboard exit status is unavailable. Check the broker.") protectionNotice = "";
    if (protectionKey !== previousKey || protectionNotice !== oldNotice) {
      renderProtectionDialog();
      renderTicket();
    }
    if (previous && previous.status !== value.status && ["closed", "failed"].includes(value.status)) refresh();
    return true;
  }

  function needsProtectionRead() {
    if (!detailsAvailable()) return false;
    if (hasSavedProtection() || ["armed", "triggered", "suspended"].includes(protection?.status)) return true;
    return !details || details.positions?.length !== 0
      || (Number.isSafeInteger(config.tradeRevision) && config.tradeRevision !== details.revision);
  }

  function scheduleProtection(delay = 1250) {
    window.clearTimeout(protectionTimer);
    protectionTimer = needsProtectionRead() ? window.setTimeout(refreshProtection, delay) : null;
  }

  async function refreshProtection() {
    if (!needsProtectionRead()) return;
    if (protectionReading || protectionWriting) {
      scheduleProtection();
      return;
    }
    protectionReading = true;
    const stamp = ++protectionRead;
    try {
      const value = await config.api("protection");
      if (stamp === protectionRead) applyProtection(value);
    } catch {
      if (stamp === protectionRead && protection?.status === "armed") {
        protection = null;
        protectionKey = "";
        protectionNotice = "Dashboard exit status is unavailable. Check the broker.";
        renderProtectionDialog();
        renderTicket();
      }
    } finally {
      protectionReading = false;
      scheduleProtection();
    }
  }

  function isCurrentPosition(position) {
    const current = details?.positions?.length === 1 && details.positions[0];
    return position && current && ["id", "timestamp", "side", "quantity", "average_price"].every(key => current[key] === position[key]);
  }

  function hasSavedProtection() {
    return protection?.status === "saved" || protection?.saved_levels === true;
  }

  function savedProtection(position) {
    if (!hasSavedProtection() || !isCurrentPosition(position) || protection.position_id !== position.id
        || protection.position_timestamp !== position.timestamp || protection.side !== position.side
        || protection.quantity !== position.quantity || protection.average_price !== position.average_price) return null;
    return tickPrice(protection.stop) || tickPrice(protection.target) ? protection : null;
  }

  function protectionRestoreProblem(position) {
    if (protection?.position_verified === false || !details) return "Waiting for verified TopstepX position details.";
    if (!savedProtection(position)) return "Saved exits require the original open position.";
    if (!config.allowBrokerOrders) return "Broker order access is required to restore exits.";
    if (!connection.armed) return "Turn on order placement to restore exits.";
    if (workingOrderCount() > 0) return "Clear working orders for this contract to restore dashboard exits.";
    if (!protection.can_configure) return "Start the live trade feed and wait for a fresh trade.";
    if (!draftAvailable() || gateDialog.open
        || (Number.isSafeInteger(config.tradeRevision) && config.tradeRevision !== details.revision)) {
      return "Wait for the current account action to finish.";
    }
    return "";
  }

  function selectedProtectionProblem(selection) {
    if (!sameAuthorization(selection.view) || !isCurrentPosition(selection.position)
        || (!selection.cancel && details.revision !== selection.tradeRevision)) {
      return "The position or order authorization changed. Review it before dragging again.";
    }
    if (!selection.cancel && workingOrderCount() > 0) {
      return "Working broker orders must be cleared before setting a dashboard exit.";
    }
    if (!selection.cancel && !connection.armed) return "Turn on order placement before arming a dashboard exit.";
    if (!protection || selection.revision !== protection.revision) {
      return "Dashboard exit status changed or is still loading. Drag the current position or exit again.";
    }
    if (selection.cancel) {
      if (selection.saved) {
        return protection.can_cancel_saved && savedProtection(selection.position)?.[selection.field] === selection.price
          ? "" : "That saved exit changed.";
      }
      return protection.status === "armed" && protection[selection.field] === selection.price
        ? "" : "That dashboard exit is no longer armed.";
    }
    if (selection.rearm && (!savedProtection(selection.position) || protection.stop !== selection.stop
        || protection.target !== selection.target)) return "The saved exits changed. Review their current levels.";
    if (!selection.rearm && savedProtection(selection.position) && protection[selection.field === "stop" ? "target" : "stop"] != null) {
      return "Restore or remove the other saved exit before changing this level.";
    }
    if (!protection.can_configure) {
      return protection.message || "Dashboard exits need a fresh live trade feed and a verified position.";
    }
    return "";
  }

  function renderProtectionDialog() {
    if (!protectionDialog.open || !protectionSelection) return;
    const problem = selectedProtectionProblem(protectionSelection);
    const note = byId("market-protection-note");
    note.textContent = problem || protectionNotice;
    note.hidden = !note.textContent;
    protectionSubmit.disabled = Boolean(problem) || Boolean(config.locked) || protectionWriting;
    byId("market-protection-working").hidden = protectionSelection.cancel
      || (!details?.orders?.length && !/working (broker )?orders/i.test(note.textContent));
  }

  function openProtectionFromChart(field, value, position, cancel = false) {
    const selection = prepareProtection(field, value, position, cancel);
    if (!selection) return false;
    selection.saved = cancel && Boolean(savedProtection(position));
    return openProtectionConfirmation(selection);
  }

  function openSavedProtection(position) {
    if (protectionRestoreProblem(position)) return false;
    const field = tickPrice(protection.stop) ? "stop" : "target";
    const selection = prepareProtection(field, protection[field], position, false);
    if (!selection) return false;
    return openProtectionConfirmation({...selection, rearm: true, stop: protection.stop, target: protection.target});
  }

  function openProtectionConfirmation(selection) {
    const {cancel, field, position, price: value, view, rearm, saved} = selection;
    protectionNotice = "";
    protectionSelection = selection;
    const moves = protection?.status === "armed" && protection[field] != null;
    byId("market-protection-title").textContent =
      rearm ? "Restore saved dashboard exits?" : (cancel ? "Remove" : moves ? "Move" : "Set")
        + (saved ? " saved " : " dashboard ") + protectionNames[field] + "?";
    protectionSubmit.textContent = rearm ? "Restore exits" : cancel ? (saved ? "Remove saved level" : "Remove trigger")
      : moves ? "Update trigger" : "Arm trigger";
    byId("market-protection-risk").textContent = cancel ? (saved
      ? "This removes the inactive saved level." : "Removing this trigger stops dashboard protection at this price.")
      : "Keep the dashboard running and the trade feed live. A triggered exit sends a market close. The fill can differ from the trigger price.";
    const rows = [
      ["Account", view.account], ["Contract", view.instrument],
      ["Position", label(position.side) + " · " + position.quantity],
    ];
    if (rearm) {
      if (tickPrice(selection.stop)) rows.push(["Stop loss", numberText(selection.stop)]);
      if (tickPrice(selection.target)) rows.push(["Take profit", numberText(selection.target)]);
    } else rows.push(["Trigger price", numberText(value)]);
    byId("market-protection-values").replaceChildren(...rows.flatMap(([name, line]) =>
      [textElement("dt", name), textElement("dd", line)]));
    protectionDialog.showModal();
    renderProtectionDialog();
    renderTicket();
    byId("market-protection-dismiss").focus();
    if (!protection) refreshProtection();
    return true;
  }

  function prepareProtection(field, value, position, cancel) {
    if (!topstepConnected() || !detailsAvailable() || dialog.open || gateDialog.open || protectionDialog.open || config.locked
        || submitting || managing || protectionWriting || !Object.hasOwn(protectionNames, field)
        || !tickPrice(value) || !position?.id || !isCurrentPosition(position)) return null;
    return {field, price: value, position: {...position}, view: {...connection, intent: authorizationIntent},
      revision: protection?.revision, tradeRevision: details.revision, cancel};
  }

  function moveProtectionFromChart(field, value, position) {
    const selection = prepareProtection(field, value, position, false);
    if (!selection) return false;
    const problem = selectedProtectionProblem(selection);
    if (problem) {
      protectionNotice = problem;
      config.feedback(problem, true);
      renderTicket();
    } else if (protection.status !== "armed" || protection[field] !== value) {
      void submitProtection(selection, true);
    }
    return true;
  }

  async function submitProtection(selection, fromDrag = false) {
    if (!selection || protectionWriting || config.locked || selectedProtectionProblem(selection)) return;
    const {cancel, field, price: level, position, revision, tradeRevision, view, saved, rearm} = selection;
    const payload = {field, revision, connection_revision: view.revision,
      authorization_generation: view.generation, position_id: position.id};
    if (!cancel || saved) Object.assign(payload, {account: view.account, contract_id: view.instrument,
      position_timestamp: position.timestamp, side: position.side, quantity: position.quantity,
      average_price: position.average_price, trade_revision: tradeRevision});
    if (rearm) {
      delete payload.field;
      payload.confirmed = true;
    } else if (!cancel) Object.assign(payload, {price: level, confirmed: true});
    protectionWriting = true;
    ++protectionRead;
    protectionNotice = "";
    try {
      const pending = config.api(rearm ? "protection/rearm" : cancel ? "protection/cancel" : "protection", payload);
      if (fromDrag) config.feedback("Setting the dashboard " + protectionNames[field] + "…");
      renderTicket();
      renderProtectionDialog();
      const result = await pending;
      if (!sameAuthorization(view)) return;
      if (applyProtection(result)) {
        if (fromDrag) config.feedback("Dashboard " + protectionNames[field] + " armed at " + numberText(level) + ".");
        else protectionDialog.close();
      }
      else protectionNotice = "The dashboard could not confirm this exit. Check its current status.";
    } catch (error) {
      if (!sameAuthorization(view)) return;
      protectionNotice = error.server ? error.message : "The dashboard could not confirm this exit. Check its current status.";
      renderProtectionDialog();
    } finally {
      protectionWriting = false;
      if (fromDrag && sameAuthorization(view) && protectionNotice) config.feedback(protectionNotice, true);
      renderTicket();
      renderProtectionDialog();
      refreshProtection();
    }
  }
  protectionForm.addEventListener("submit", event => {
    event.preventDefault();
    void submitProtection(protectionSelection);
  });
  byId("market-protection-dismiss").addEventListener("click", () => protectionDialog.close());
  byId("market-protection-working").addEventListener("click", () => {
    protectionDialog.close();
    if (byId("chart-window-account")?.hidden) byId("chart-window-account-toggle")?.click();
    const tab = tabs.find(item => item.getAttribute("aria-controls") === "account-working");
    if (tab) changeTab(tab, true);
    byId("market-account-panel")?.scrollIntoView?.({block: "nearest"});
  });
  protectionDialog.addEventListener("close", () => {
    if (protectionDialog.open) return;
    protectionSelection = null;
    renderTicket();
  });

  async function submitPlacement(payload) {
    if (!placementAvailable()) return false;
    if (!Number.isSafeInteger(payload.quantity) || payload.quantity < 1 || payload.quantity > config.maxContracts
        || (payload.kind !== "market" && !tickPrice(payload.price))) {
      config.feedback("Check the order quantity and price.", true);
      renderTicket();
      return false;
    }
    const bracketTicks = [payload.stop_loss_ticks, payload.take_profit_ticks];
    if (bracketTicks.some(ticks => ticks !== null) && bracketTicks.some(ticks => !Number.isSafeInteger(ticks) || ticks < 1)) {
      config.feedback("Enter both bracket distances as positive whole ticks.", true);
      renderTicket();
      return false;
    }
    const view = {...connection, intent: authorizationIntent};
    const {place, feedback} = config;
    let dispatching = false;
    submitting = true;
    try {
      const pending = place((send) => {
        if (!sameAuthorization(view) || !connection.armed) {
          throw new Error("Order authorization changed. Review the ticket before placing another order.");
        }
        const requestId = window.crypto.randomUUID();
        dispatching = true;
        return send("order/place", {...payload, ...revisions(view),
          expected_account: view.account, expected_instrument: view.instrument, request_id: requestId});
      });
      feedback("Submitting order…");
      renderTicket();
      const {receipt} = await pending;
      if (view.revision === connection?.revision && ["accepted", "pending", "filled", "partial"].includes(receipt.status)) {
        finishDraft(payload.side, payload.kind, payload.price);
      }
      const message = [receipt.status, receipt.order_id, receipt.message].filter(Boolean).join(" · ");
      feedback(message || "Order request completed.", /unknown|error|reject/i.test(receipt.status));
      return !/unknown|error|reject/i.test(receipt.status);
    } catch (error) {
      feedback(error.server || !dispatching ? error.message : "Order outcome unknown. Check the broker before trying again.", true);
      return false;
    } finally {
      submitting = false;
      renderTicket();
      refresh();
    }
  }

  function placeChartOrder(nextSide, nextKind, nextPrice, contractCount) {
    if (nextKind !== "market" && !tickPrice(nextPrice)) return false;
    if (!placementAvailable() || !stageChartDraft(nextSide, nextKind, nextPrice ?? undefined, contractCount)) return false;
    return submitPlacement({side: nextSide, quantity: quantity.valueAsNumber, ...ticket()});
  }

  function warningSkipped(platform) {
    try {
      return window.localStorage.getItem(warningPrefix + platform) === "1";
    } catch {
      return false;
    }
  }

  function renderGateWarning(view) {
    const live = view.mode === "live";
    const simulated = ["simulated", "simulation", "demo", "paper"].includes(view.mode);
    byId("gate-route-broker").textContent = view.label || "Broker";
    byId("gate-route-account").textContent = view.account ?? "Unavailable";
    byId("gate-route-contract").textContent = [view.symbol, view.instrument].filter(Boolean).join(" · ") || "Unavailable";
    byId("gate-route-warning").dataset.mode = live ? "live" : "broker";
    byId("gate-route-mode").textContent = live ? "Live broker account"
      : simulated ? "Simulated broker account" : "Broker execution";
    byId("gate-dialog-risk").textContent = live ? "Submitted orders can fill immediately and affect real funds."
      : "Submitted orders go to this broker account and can fill as soon as they are accepted.";
  }

  async function enableOrders(view, skipFuture = false) {
    if (!sameAuthorization(view) || connection.armed || !config.canEnable || typeof config.setGate !== "function") return;
    if (await config.setGate(true, revisions(view)) && skipFuture) {
      try {
        window.localStorage.setItem(warningPrefix + view.platform, "1");
      } catch {
        // The warning stays available when browser storage is blocked.
      }
    }
  }

  gateSwitch.addEventListener("change", (event) => {
    const next = event.target.checked;
    event.target.checked = Boolean(connection?.armed);
    if (!config?.online || !connection || typeof config.setGate !== "function") return;
    if (!next) {
      authorizationIntent++;
      config.setGate(false);
      return;
    }
    if (!config.canEnable || connection.armed || gateDialog.open) return;
    const view = {...connection, intent: authorizationIntent};
    if (view.platform === "paper" || warningSkipped(view.platform)) {
      enableOrders(view);
      return;
    }
    gateWarning = view;
    gateDismissWarning.checked = false;
    renderGateWarning(view);
    gateDialog.showModal();
    byId("cancel-enable").focus();
    renderTicket();
  });
  byId("cancel-enable").addEventListener("click", () => gateDialog.close());
  byId("confirm-enable").addEventListener("click", () => {
    const view = gateWarning;
    const skipFuture = gateDismissWarning.checked;
    gateDialog.close();
    enableOrders(view, skipFuture);
  });
  gateDialog.addEventListener("close", () => {
    gateWarning = null;
    renderTicket();
  });
  orderForm.addEventListener("submit", (event) => event.preventDefault());
  placeButton.addEventListener("click", () => {
    if (!placementAvailable() || !orderForm.reportValidity()) return;
    submitPlacement({side: side.value, quantity: quantity.valueAsNumber, ...ticket()});
  });

  function sameWorkingOrder(left, right) {
    return ["id", "quantity", "price", "kind", "side", "filled_quantity"].every((key) => left[key] === right[key]);
  }

  function modifyFromChart(reference, proposedPrice) {
    if (!detailsAvailable() || !actionAvailable("modify") || dialog.open || gateDialog.open
        || !tickPrice(proposedPrice) || proposedPrice === reference.price) return false;
    const current = details.orders.find((item) => item.id === reference.id);
    if (!current?.can_modify || !sameWorkingOrder(current, reference)) {
      reportAction("The order changed while dragging. Review the updated working order.", true);
      return false;
    }
    const view = {...connection, intent: authorizationIntent};
    void submitManagement({action: "modify", item: {...current}, revision: details.revision, view, fromChart: true},
      proposedPrice);
    return true;
  }

  function cancelFromChart(reference) {
    if (!topstepConnected() || !actionAvailable("cancel") || dialog.open) return false;
    const current = details.orders.find((item) => item.id === reference.id);
    if (!current?.can_cancel || !sameWorkingOrder(current, reference)) {
      reportAction("The working order changed. Review the latest orders before cancelling.", true);
      return false;
    }
    openAction("cancel", current);
    return true;
  }

  function closeFromChart(reference) {
    if (!topstepConnected() || !actionAvailable("close") || dialog.open || gateDialog.open || !isCurrentPosition(reference)) return false;
    openAction("close", {...details.positions[0]}, true);
    return true;
  }

  function actionButton(name, action, item, enabled) {
    const button = textElement("button", name, "secondary-button");
    button.type = "button";
    button.disabled = !enabled;
    button.dataset.orderAction = action;
    button.dataset.orderTarget = String(item.id ?? item.side);
    if (action !== "close") button.setAttribute("aria-label", name + " order " + item.id);
    button.addEventListener("click", () => openAction(action, item));
    rowControls.push(button);
    return button;
  }

  function noRows(body, cells, message) {
    const row = document.createElement("tr");
    const cell = textElement("td", message, "account-order-empty");
    cell.colSpan = cells;
    row.append(cell);
    body.replaceChildren(row);
  }

  function replaceRows(id, count, rows, emptyText) {
    const body = byId(id);
    if (rows.length) body.replaceChildren(...rows);
    else noRows(body, count, emptyText);
  }

  function rowContract(item) {
    return item.contract_id || details?.contract_id;
  }

  function accountRows(field) {
    const local = details?.[field] ?? [];
    const all = details?.["account_" + field];
    return activityScope === "account" && Array.isArray(all) ? all : local;
  }

  function contractCell(item) {
    const contract = rowContract(item);
    const selected = contract === connection?.instrument;
    const cell = textElement("td", item.contract_name || contract, "account-contract");
    if (selected) {
      cell.append(textElement("span", "Chart", "account-contract-marker"));
      cell.dataset.selected = "true";
    }
    return cell;
  }

  function rowPrice(item, key) {
    const value = item[key];
    if (!numeric(value)) return "—";
    if (rowContract(item) === connection?.instrument) return numberText(value);
    return positive(item.tick_size) ? prices.format(value, item.tick_size) : contractPrice.format(value);
  }

  async function viewContract(contract, version) {
    if (!contract || !topstepConnected() || config.locked || viewingContract || connectionVersion !== version
        || dialog.open || gateDialog.open || protectionDialog.open || typeof config.selectInstrument !== "function") return;
    viewingContract = true;
    renderDetails();
    try {
      await config.selectInstrument(contract, connection.revision);
    } catch (error) {
      reportAction(error?.message || "Could not switch the chart contract.", true);
    } finally {
      viewingContract = false;
      renderDetails();
    }
  }

  function contractViewAvailable() {
    return !viewingContract && !config?.locked && topstepConnected() && typeof config.selectInstrument === "function";
  }

  function contractButton(contract) {
    const button = textElement("button", "View chart", "secondary-button");
    button.type = "button";
    button.disabled = !contractViewAvailable();
    button.setAttribute("aria-label", "View " + contract + " chart");
    button.dataset.orderAction = "view";
    button.dataset.orderTarget = contract;
    const version = connectionVersion;
    button.addEventListener("click", () => void viewContract(contract, version));
    rowControls.push(button);
    return button;
  }

  function updateRowControls() {
    const enabled = {
      modify: actionAvailable("modify"), cancel: actionAvailable("cancel"),
      close: actionAvailable("close"), view: contractViewAvailable(),
    };
    for (const button of rowControls) {
      const disabled = !enabled[button.dataset.orderAction];
      if (button.disabled !== disabled) button.disabled = disabled;
    }
  }

  function renderDetails() {
    reload.disabled = !detailsAvailable() || reading || managing;
    reload.textContent = reading ? "Refreshing…" : "Refresh";
    const working = accountRows("orders");
    const positions = accountRows("positions");
    const fills = details?.fills ?? [];
    accountScope.setAttribute("aria-pressed", String(activityScope === "account"));
    contractScope.setAttribute("aria-pressed", String(activityScope === "contract"));
    scopeControls.hidden = activeTab === "fills";
    byId("account-working-count").textContent = details ? String(working.length) : "";
    byId("account-position-count").textContent = details ? String(positions.length) : "";
    const route = byId("market-account-route");
    route.textContent = connection?.platform === "topstepx" && connection.account != null ?
      ["TopstepX", `Account ${connection.account}`, `Chart ${connection.instrument}`].join(" · ") :
      "Connect TopstepX to view account activity.";
    const note = byId("market-account-note");
    const needsRouting = details && !details.can_manage && !config?.allowBrokerOrders;
    let noteText = accountNotice;
    if (!noteText && needsRouting) noteText = "Enable broker order routing at dashboard startup to manage TopstepX orders.";
    if (!noteText && workingOrderCount() && details?.positions.length) {
      noteText = "Cancel working orders for the chart contract before closing its position.";
    }
    note.hidden = !noteText;
    note.textContent = noteText;
    const nextKey = JSON.stringify([activityScope, tickSize(), reading && !details, accountNotice]);
    if (nextKey === renderKey && detailsKey === renderedDetails) {
      updateRowControls();
      return;
    }
    renderKey = nextKey;
    renderedDetails = detailsKey;
    rowControls = [];
    const canManage = actionAvailable("cancel");
    const canModify = actionAvailable("modify");
    const focus = document.activeElement?.dataset;
    const focusedAction = focus?.orderAction;
    const focusedTarget = focus?.orderTarget;
    const emptyText = details ? null : accountNotice ? "No current account data." :
      reading ? "Loading TopstepX account data…" : "Waiting for a TopstepX account.";
    const scope = activityScope === "account" ? "this account" : "this contract";
    replaceRows("market-working-body", 8, working.map((order) => {
      const row = document.createElement("tr");
      const contract = rowContract(order);
      const sideCell = textElement("td", label(order.side), order.side === "buy" ? "positive" : order.side === "sell" ? "negative" : "");
      const orderActions = textElement("span", "", "account-row-actions");
      if (contract !== connection?.instrument) {
        orderActions.append(contractButton(contract));
      } else {
        if (order.can_modify && numeric(order.price)) orderActions.append(actionButton("Edit price", "modify", order, canModify));
        if (order.can_cancel) orderActions.append(actionButton("Cancel", "cancel", order, canManage));
      }
      const actionCell = textElement("td", "—");
      if (orderActions.childElementCount) actionCell.replaceChildren(orderActions);
      const quantity = order.filled_quantity ? `${order.filled_quantity} / ${order.quantity}` : order.quantity;
      row.append(contractCell(order), sideCell, textElement("td", label(order.kind)), textElement("td", quantity),
        textElement("td", rowPrice(order, "price")), textElement("td", label(order.status)), textElement("td", order.id), actionCell);
      return row;
    }), emptyText || "No working orders for " + scope + ".");
    replaceRows("market-position-body", 5, positions.map((position) => {
      const row = document.createElement("tr");
      const contract = rowContract(position);
      const actionCell = document.createElement("td");
      actionCell.append(contract === connection?.instrument
        ? actionButton("Close position", "close", position, actionAvailable("close")) : contractButton(contract));
      row.append(contractCell(position), textElement("td", label(position.side), position.side === "long" ? "positive" : "negative"),
        textElement("td", position.quantity), textElement("td", rowPrice(position, "average_price")), actionCell);
      return row;
    }), emptyText || "No open positions for " + scope + ".");
    replaceRows("market-fills-body", 8, fills.map((fill) => {
      const row = document.createElement("tr");
      const pnlStyle = fill.pnl > 0 ? "positive" : fill.pnl < 0 ? "negative" : "";
      row.append(textElement("td", dateText(fill.timestamp)),
        textElement("td", label(fill.side), fill.side === "buy" ? "positive" : fill.side === "sell" ? "negative" : ""),
        textElement("td", fill.quantity), textElement("td", numberText(fill.price)),
        textElement("td", money(fill.pnl), pnlStyle), textElement("td", money(fill.fees)),
        textElement("td", money(fill.commissions)), textElement("td", fill.order_id));
      return row;
    }), emptyText || details?.fills_error || "No recent fills for this contract.");
    if (focusedAction && focusedTarget) {
      const button = Array.from(byId("market-account-panel").querySelectorAll("[data-order-action]"))
        .find((item) => item.dataset.orderAction === focusedAction && item.dataset.orderTarget === focusedTarget);
      if (button && !button.disabled) button.focus({preventScroll: true});
    }
  }

  function schedule(delay = pollDelay) {
    window.clearTimeout(timer);
    timer = detailsAvailable() ? window.setTimeout(refresh, delay) : null;
  }

  async function refresh() {
    window.clearTimeout(timer);
    timer = null;
    if (!detailsAvailable()) return;
    if (reading || submitting || managing) {
      requestedRefresh = true;
      return;
    }
    requestedRefresh = false;
    reading = true;
    renderDetails();
    const version = connectionVersion;
    const statusRead = protectionRead;
    let nextRefresh = pollDelay;
    try {
      const {protection: exitStatus, refresh_after_ms: refreshAfter, ...value} = await config.api("trade/details");
      if (version !== connectionVersion || !config.online) return;
      if (String(value.account) !== String(connection.account) || value.contract_id !== connection.instrument
          || (value.connection_revision !== undefined && value.connection_revision !== connection.revision)) {
        setDetails(null);
        accountNotice = "The account changed. Waiting for updated account activity.";
      } else {
        setDetails(value);
        if (!protectionWriting && statusRead === protectionRead && exitStatus && applyProtection(exitStatus)) {
          ++protectionRead;
        }
        accountNotice = "";
        if (Number.isFinite(refreshAfter)) {
          nextRefresh = Math.min(pollDelay, Math.max(500, refreshAfter));
        }
      }
    } catch (error) {
      if (version !== connectionVersion) return;
      setDetails(null);
      accountNotice = error.server ? error.message : "TopstepX account activity is temporarily unavailable.";
    } finally {
      reading = false;
      renderDetails();
      const delay = requestedRefresh ? 0 : nextRefresh;
      requestedRefresh = false;
      schedule(delay);
    }
  }

  function changeTab(tab, focus = false) {
    activeTab = tab.dataset.accountTab;
    for (const item of tabs) {
      const selectedTab = tab === item;
      item.setAttribute("aria-selected", String(selectedTab));
      item.tabIndex = selectedTab ? 0 : -1;
      byId(item.getAttribute("aria-controls")).hidden = !selectedTab;
    }
    scopeControls.hidden = activeTab === "fills";
    if (focus) tab.focus();
  }

  for (const [control, targetScope] of [[accountScope, "account"], [contractScope, "contract"]]) {
    control.addEventListener("click", () => {
      activityScope = targetScope;
      renderDetails();
    });
  }

  for (const [index, tab] of tabs.entries()) {
    tab.addEventListener("click", () => changeTab(tab));
    tab.addEventListener("keydown", (event) => {
      let to = index;
      if (event.key === "ArrowLeft") to = (index + tabs.length - 1) % tabs.length;
      else if (event.key === "ArrowRight") to = (index + 1) % tabs.length;
      else if (event.key === "Home") to = 0;
      else if (event.key === "End") to = tabs.length - 1;
      else return;
      event.preventDefault();
      changeTab(tabs[to], true);
    });
  }

  function openAction(action, item, fromChart = false) {
    if (!actionAvailable(action) || dialog.open || (action === "close" && !isCurrentPosition(item))) return;
    const view = action === "modify" ? {...connection, intent: authorizationIntent} : null;
    selected = {action, item, revision: details.revision, view, fromChart};
    const close = action === "close";
    const modify = action === "modify";
    byId("market-management-title").textContent = close ? "Close position?" : modify ? "Edit order price" : "Cancel working order?";
    confirm.textContent = close ? "Close position" : modify ? "Send modification" : "Cancel order";
    const rows = [
      ["Account", details.account], ["Contract", details.contract_id],
      ["Side", label(item.side)], ["Contracts", String(item.quantity)],
    ];
    if (!close) rows.push(["Order ID", item.id], ["Current price", numberText(item.price)]);
    byId("market-management-values").replaceChildren(...rows.flatMap(([name, value]) =>
      [textElement("dt", name), textElement("dd", value)]));
    byId("market-management-input-wrap").hidden = !close && !modify;
    byId("market-management-input-label").textContent = close ? "Contracts to close" : "New order price";
    changeInput.min = changeInput.step = close ? "1" : String(tickSize());
    changeInput.inputMode = close ? "numeric" : "decimal";
    changeInput.max = close ? String(item.quantity) : "";
    changeInput.value = close ? item.quantity : modify ? item.price : "";
    changeInput.disabled = !close && !modify;
    changeInput.required = close || modify;
    changeInput.setCustomValidity("");
    byId("market-management-note").textContent = close ?
      "TopstepX sends a market order to close the selected quantity. Cancel working orders for this contract before closing." :
      modify ? "The change takes effect when TopstepX accepts it." : "A working order can fill before TopstepX processes a cancellation.";
    dialog.showModal();
    renderTicket();
    byId("market-management-dismiss").focus();
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    void submitManagement(selected, changeInput.valueAsNumber);
  });

  async function submitManagement(selection, value) {
    if (!selection || !actionAvailable(selection.action) || selection.revision !== details.revision) return;
    const {action, item, revision, view, fromChart} = selection;
    if ((action === "modify" && !sameAuthorization(view)) || (action === "close" && !isCurrentPosition(item))) {
      dialog.close();
      return;
    }
    const payload = {action, revision};
    if (action === "close") Object.assign(payload, {
      expected_side: item.side, expected_quantity: item.quantity,
      expected_position_id: item.id, expected_position_timestamp: item.timestamp,
      expected_average_price: item.average_price,
      quantity: value === item.quantity ? null : value,
    });
    else Object.assign(payload, {
      order_id: item.id, expected_price: item.price, expected_side: item.side, expected_quantity: item.quantity,
    });
    if (action === "modify") {
      if (!tickPrice(value) || value === item.price) return;
      Object.assign(payload, revisions(view));
      payload.price = value;
      payload.expected_kind = item.kind;
      if (Number.isSafeInteger(item.filled_quantity)) payload.expected_filled_quantity = item.filled_quantity;
    }
    managing = true;
    if (fromChart && action === "modify") chartModification = {order: item, price: value, pending: true};
    const report = (message, problem) => {
      reportAction(message, problem);
      if (fromChart) config.feedback(message, problem);
    };
    const version = connectionVersion;
    try {
      const pending = config.api("trade/manage", payload);
      dialog.close();
      report("Sending the request to TopstepX…");
      renderTicket();
      renderDetails();
      const result = await pending;
      if (version !== connectionVersion) return;
      const receipt = result.receipt;
      const message = [receipt.status, receipt.order_id, receipt.message].filter(Boolean).join(" · ");
      report(message || "TopstepX processed the request.", /unknown|error|reject/i.test(receipt.status));
    } catch (error) {
      if (version === connectionVersion) {
        report(error.server ? error.message : "The result is unknown. Check order status before trying again.", true);
      }
    } finally {
      managing = false;
      chartModification = null;
      renderTicket();
      renderDetails();
      refresh();
    }
  }

  byId("market-management-dismiss").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    selected = null;
    renderTicket();
  });
  changeInput.addEventListener("input", () => {
    const unchanged = selected?.action === "modify" && changeInput.valueAsNumber === selected.item.price;
    changeInput.setCustomValidity(unchanged ? "Enter a different order price." : "");
    if (selected?.action === "modify") document.dispatchEvent(new CustomEvent("nq:chart-orders-change"));
  });
  reload.addEventListener("click", refresh);
  for (const [name, button] of Object.entries(sideButtons)) {
    button.addEventListener("click", () => {
      if (button.disabled || side.disabled) return;
      side.value = name;
      renderTicket();
    });
  }
  for (const [name, button] of Object.entries(typeButtons)) {
    button.addEventListener("click", () => {
      if (button.disabled || !draftAvailable()) return;
      kind.value = name;
      renderTicket();
    });
  }
  document.addEventListener("nq:market-source", event => {
    const {contract, revision, status, quote, context_key: context} = event.detail || {};
    quoteSource = {contract, revision, status, quote, context};
    renderTicketQuotes();
  });
  for (const field of [kind, side, price, stop, target, quantity]) field.addEventListener("input", renderTicket);
  for (const field of [stop, target]) field.addEventListener("invalid", () => { bracket.open = true; });
  document.addEventListener("nq:pick-order-price", (event) => {
    const {price: selectedPrice, contract, tickSize: selectedTick} = event.detail || {};
    if (contract && (contract !== connection?.instrument || selectedTick !== tickSize())) return;
    if (!tickPrice(selectedPrice)) return;
    setChartDraft(side.value, kind.value === "market" ? "limit" : kind.value, selectedPrice, true);
  });

  document.addEventListener("nq:page-change", (event) => {
    active = event.detail?.page === "market";
    if (active) {
      schedule(0);
      scheduleProtection(0);
    }
    else {
      window.clearTimeout(timer);
      window.clearTimeout(protectionTimer);
      if (dialog.open) dialog.close();
      if (gateDialog.open) gateDialog.close();
      if (protectionDialog.open) protectionDialog.close();
    }
    renderTicket();
    renderDetails();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      window.clearTimeout(timer);
      window.clearTimeout(protectionTimer);
    } else {
      schedule(0);
      scheduleProtection(0);
    }
    renderTicketQuotes();
    renderDetails();
  });

  function renderControl(state, options) {
    const symbol = typeof state?.snapshot?.symbol === "string" ? state.snapshot.symbol : "";
    const next = {
      platform: state?.platform, account: state?.snapshot?.account, instrument: state?.snapshot?.instrument,
      armed: Boolean(state?.armed), revision: state?.connection_revision, tickSize: state?.snapshot?.tick_size,
      tickValue: state?.snapshot?.tick_value,
      symbol: symbol ? (symbol.startsWith("/") ? symbol : "/" + symbol) : undefined,
      generation: state?.authorization_generation, mode: state?.snapshot?.mode,
      label: state?.platforms?.find(platform => platform.id === state.platform)?.label || state?.platform,
    };
    const resetTicket = !connection || ["platform", "account", "instrument", "revision"]
      .some((key) => connection[key] !== next[key]);
    const sourceChanged = resetTicket || options.online !== config?.online;
    const tradeRevision = state?.trade_revision;
    const tradeChanged = Number.isSafeInteger(tradeRevision) && config?.tradeRevision !== tradeRevision;
    const accountUpdate = state?.account_update;
    const accountChanged = Number.isSafeInteger(accountUpdate) && config?.accountUpdate !== accountUpdate;
    const protectionChanged = sourceChanged || connection?.generation !== next.generation;
    const maxContracts = Number.isSafeInteger(state?.max_contracts) && state.max_contracts > 0 ? state.max_contracts : 1;
    const maxAllowedContracts = Number.isSafeInteger(state?.max_allowed_contracts) && state.max_allowed_contracts >= maxContracts
      ? state.max_allowed_contracts : maxContracts;
    if (maxContracts !== config?.maxContracts || resetTicket) limitValue.value = String(maxContracts);
    const canEnable = options.online && !options.locked && state?.ready && (state.platform === "paper" || state.allow_broker_orders);
    config = {...options, maxContracts, maxAllowedContracts, canEnable, tradeRevision, accountUpdate,
      allowBrokerOrders: state?.allow_broker_orders};
    connection = next;
    const warning = state?.review_required || state?.connection_error || "";
    byId("ticket-route-warning").hidden = !warning;
    setTicketText("ticket-route-warning", warning);
    if (protectionChanged) {
      protection = !sourceChanged && hasSavedProtection() ? {...protection, authorization_generation: next.generation,
        position_verified: false, can_configure: false, can_cancel_saved: false} : null;
      protectionKey = "";
      protectionNotice = "";
      ++protectionRead;
      if (protectionDialog.open) protectionDialog.close();
      scheduleProtection(0);
    }
    if (gateDialog.open && (!canEnable || !sameAuthorization(gateWarning))) gateDialog.close();
    if (resetTicket) {
      kind.value = "market";
      price.value = stop.value = target.value = "";
      bracket.open = false;
      reportAction();
    }
    if (sourceChanged) {
      connectionVersion++;
      chartModification = null;
      setDetails(null);
      accountNotice = "";
      if (dialog.open) dialog.close();
      schedule(0);
      scheduleProtection(0);
    } else if (tradeChanged || accountChanged) schedule(0);
    if (selected && (!actionAvailable(selected.action)
        || (selected.action === "modify" && !sameAuthorization(selected.view)))) dialog.close();
    renderTicket();
    renderDetails();
  }

  window.marketOrders = {renderControl, ticket, refresh, chartState, setChartDraft, clearChartDraft, setChartBracket,
    modifyFromChart, cancelFromChart, closeFromChart, placeChartOrder, openOrderLimit, moveProtectionFromChart,
    openProtectionFromChart, openSavedProtection, refreshProtection};
  renderDetails();
})();
