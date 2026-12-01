"use strict";

(() => {
  const prices = window.nqChartPrices;
  const dotted = [2, 4];
  const dashed = [5, 4];
  const orderTypes = [
    ["buy", "stop"], ["sell", "stop"], ["buy", "limit"], ["sell", "limit"],
  ];
  const title = (word) => word[0].toUpperCase() + word.slice(1);
  const positivePrice = (value) => Number.isFinite(value) && value > 0 && value < 2 ** 51;
  const tickFor = state => prices.tickSize(state?.tickSize ?? state?.tick_size);
  const hasSide = (item) => item?.side === "buy" || item?.side === "sell";
  const isPriced = (item) => item?.kind === "stop" || item?.kind === "limit";
  const levelsFor = {stop: {label: "SL", color: "sell"}, target: {label: "TP", color: "buy"}};
  const route = () => window.marketOrders?.chartState();
  let toolbarNode = null;
  let toolbarContext = null;
  let buttons = [];
  let note = null;
  let statusBar = null;
  let statusPanel = null;
  let restoreButton = null;
  let exitNotice = null;
  let dragging = null;
  let menu = null;
  let menuState = null;
  const cancelButtons = new Map();

  function update() {
    refreshToolbar();
    document.dispatchEvent(new CustomEvent("nq:chart-orders-change"));
  }

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function toolbar(chart) {
    const controls = chart.querySelector("[data-chart-trade-slot]");
    if (!controls || toolbarNode) return;
    toolbarNode = element("details", "", "workstation-menu workstation-menu--end chart-trade-menu");
    toolbarNode.setAttribute("name", "workstation-menu");
    const trigger = element("summary", "Trade", "workstation-menu-trigger");
    const panel = element("div", "", "workstation-menu-panel chart-trade-panel");
    const group = element("div", "", "chart-trading-drafts");
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", "Draft a chart order");
    buttons = orderTypes.map(([side, kind]) => {
      const button = element("button", title(side) + " " + kind, "chart-order-menu-item");
      button.type = "button";
      button.dataset.draftSide = side;
      button.dataset.draftKind = kind;
      button.dataset.side = side;
      button.addEventListener("click", () => {
        const state = route();
        if (!state?.canDraft || state.context !== toolbarContext) return;
        if (window.marketOrders.setChartDraft(side, kind, undefined, true)) toolbarNode.open = false;
      });
      return button;
    });
    group.append(...buttons);
    note = element("p", "", "chart-trading-note");
    statusPanel = element("div", "", "chart-protection-status");
    statusBar = element("p");
    statusBar.setAttribute("role", "status");
    restoreButton = element("button", "Restore saved exits", "secondary-button");
    restoreButton.type = "button";
    restoreButton.addEventListener("click", () => {
      const state = route();
      const position = openPosition(state);
      if (state?.canRestoreProtection && hasSavedExits(dashboardExits(state, position))) {
        window.marketOrders.openSavedProtection(position);
      }
    });
    statusPanel.hidden = true;
    statusPanel.append(statusBar, restoreButton);
    chart.querySelector(".workstation-footer")?.before(statusPanel);
    panel.append(group, note);
    toolbarNode.append(trigger, panel);
    controls.append(toolbarNode);
    refreshToolbar();
  }

  function openPosition(state) {
    if (state?.positions?.length !== 1) return null;
    const [position] = state.positions;
    return positivePrice(position.average_price) && ["long", "short"].includes(position.side) ? position : null;
  }

  function positionKey(position) {
    return JSON.stringify([position.id ?? null, position.timestamp ?? null, position.side, position.quantity, position.average_price]);
  }

  function hasSavedExits(protection) {
    return protection?.status === "saved" || protection?.saved_levels === true;
  }

  function exitPosition(state, position) {
    const protection = state?.protection;
    if (position || state?.hasPositionDetails !== false || !hasSavedExits(protection)) return position;
    // A broker snapshot can identify the saved levels before orders and fills
    // load. Keep this separate from the positions used by order controls.
    return {id: protection.position_id, timestamp: protection.position_timestamp, side: protection.side,
      quantity: protection.quantity, average_price: protection.average_price};
  }

  function dashboardExits(state, position) {
    const protection = state?.protection;
    if (!position?.id || protection?.position_id !== position.id) return null;
    if ((hasSavedExits(protection) || ["armed", "triggered"].includes(protection.status))
        && protection.position_timestamp === position.timestamp
        && protection.side === position.side && protection.quantity === position.quantity
        && protection.average_price === position.average_price) return protection;
    return null;
  }

  function positionExits(state, position) {
    if (!position || !position.timestamp) return {};
    const entrySide = position.side === "long" ? "buy" : "sell";
    const candidates = state.orders.filter(order => order.side !== entrySide && hasSide(order)
      && order.quantity === position.quantity && order.filled_quantity === 0 && order.status === "open"
      && isPriced(order) && positivePrice(order.price));
    const legs = [["stop", "stop"], ["target", "limit"]];
    if (Object.hasOwn(position, "bracket_order_ids")) {
      const verified = position.bracket_order_ids;
      return Object.fromEntries(legs.flatMap(([field, kind]) => {
        const order = candidates.find(item => item.id === verified?.[field] && item.kind === kind);
        return order ? [[field, order]] : [];
      }));
    }
    const opened = Date.parse(position.timestamp);
    // The position ID is not an order ID. Match the parent to the reported
    // opening fill and leave more complex fill histories on explicit order tags.
    const fills = state.fills?.filter(fill => Date.parse(fill.timestamp) >= opened);
    if (fills?.length !== 1) return {};
    const [entry] = fills;
    if (!entry.order_id || Date.parse(entry.timestamp) !== opened || entry.side !== entrySide
        || entry.quantity !== position.quantity || entry.price !== position.average_price) return {};
    const children = candidates.filter(order => order.parent_order_id === entry.order_id);
    const exits = {};
    for (const [field, kind] of legs) {
      const matching = children.filter(order => order.kind === kind);
      if (matching.length === 1) exits[field] = matching[0];
    }
    return exits;
  }

  function planStatus(contract) {
    const state = route();
    const position = openPosition(state);
    if (!state || state.contract !== contract || !position) return "";
    if (hasSavedExits(dashboardExits(state, position))) return "";
    if (state.positionCloseBlocked) return "Cancel working orders for this contract before closing the position";
    return state.canDraft ? "Drag the position line or a working exit to adjust SL or TP" : "";
  }

  function updateStatusBar(state) {
    const protection = state?.protection;
    const position = openPosition(state);
    const notice = position && exitNotice?.context === state.context && exitNotice.position === positionKey(position)
      ? exitNotice.message : state?.protectionNotice;
    const status = protection?.status;
    const exits = dashboardExits(state, exitPosition(state, position));
    const saved = hasSavedExits(exits);
    let message = notice;
    if (!message && status !== "off") message = protection?.message;
    if (!message && saved) message = "Saved dashboard exits are inactive.";
    if (saved && !notice && state.protectionRestoreProblem) message += " " + state.protectionRestoreProblem;
    if (!message && exits) message = "Dashboard exit armed · Keep the live trade feed on";
    statusPanel.hidden = !message;
    if (statusBar.textContent !== (message || "")) statusBar.textContent = message || "";
    statusPanel.dataset.tone = notice || ["failed", "saved", "suspended"].includes(status) ? "warning" : "ready";
    restoreButton.hidden = !saved;
    restoreButton.disabled = !saved || !state.canRestoreProtection;
    if (saved) restoreButton.title = state.protectionRestoreProblem || "Review and restore the saved levels";
  }

  function refreshToolbar() {
    if (!toolbarNode) return;
    const state = route();
    toolbarNode.hidden = !state;
    if (toolbarContext !== (state?.context ?? null)) {
      toolbarContext = state?.context ?? null;
      toolbarNode.open = false;
    }
    updateStatusBar(state);
    if (!state) {
      exitNotice = null;
      dragging = null;
      return;
    }
    if (exitNotice && (exitNotice.context !== state.context || !openPosition(state)
        || exitNotice.position !== positionKey(openPosition(state)))) exitNotice = null;
    for (const button of buttons) {
      const {draftSide, draftKind} = button.dataset;
      button.disabled = !state.canDraft;
      button.setAttribute("aria-pressed", String(state.draft.side === draftSide && state.draft.kind === draftKind));
    }
    let message = state.canPlace ? "Right-click a chart price to place an order." : "Right-click a chart price to draft an order.";
    if (openPosition(state)) message = planStatus(state.contract);
    else if (isPriced(state.draft) && prices.aligned(state.draft.price, tickFor(state))) {
      message = "Draft " + prices.format(state.draft.price, tickFor(state)) + " · Drag the line label to move it.";
    }
    if (note.textContent !== message) note.textContent = message;
    note.title = state.orders.some((item) => item.can_modify) ?
      "With order placement on, releasing a working order at a new price sends the change to the broker." : "";
  }

  function menuButton(label, icon, action) {
    const button = element("button", "", "chart-order-menu-item");
    button.type = "button";
    button.tabIndex = -1;
    button.setAttribute("role", "menuitem");
    const glyph = element("span", icon, "chart-context-icon");
    glyph.setAttribute("aria-hidden", "true");
    button.append(glyph, element("span", label, "chart-context-label"));
    button.addEventListener("click", action);
    return button;
  }

  function createMenu() {
    const panel = element("div", "", "chart-order-menu");
    panel.hidden = true;
    const body = element("div", "", "chart-context-body");
    body.setAttribute("role", "menu");
    const heading = element("p", "", "chart-order-menu-heading");
    const summary = element("p", "", "chart-order-menu-summary");
    const items = element("div", "", "chart-context-items");
    const copyField = element("input", "", "chart-context-copy");
    copyField.readOnly = true;
    copyField.hidden = true;
    copyField.setAttribute("aria-label", "Price to copy");
    const submenu = element("div", "", "chart-order-submenu");
    submenu.hidden = true;
    submenu.setAttribute("role", "menu");
    body.append(heading, summary, items, copyField);
    panel.append(body, submenu);
    panel.addEventListener("keydown", menuKey);
    panel.addEventListener("focusout", event => {
      if (!panel.contains(event.relatedTarget)) closeMenu();
    });
    document.body.append(panel);
    return {panel, body, heading, summary, items, copyField, submenu,
      rows: [], children: [], orderRows: new Map(), owner: null};
  }

  function menuKey(event) {
    if (!menuState) return;
    const focus = document.activeElement;
    const inSubmenu = menu.submenu.contains(focus);
    const rows = (inSubmenu ? menu.children : menu.rows).filter(row => !row.disabled);
    const index = rows.indexOf(focus);
    const key = event.key;
    if (key === "Escape") {
      if (menu.owner) hideSubmenu(true);
      else closeMenu(true);
    } else if (key === "ArrowLeft" && inSubmenu) hideSubmenu(true);
    else if (key === "ArrowRight" && menu.orderRows.has(focus)) openSubmenu(focus, true);
    else if (key === "ArrowDown") rows[(index + 1) % rows.length]?.focus();
    else if (key === "ArrowUp") rows[(Math.max(index, 0) - 1 + rows.length) % rows.length]?.focus();
    else if (key === "Home") rows[0]?.focus();
    else if (key === "End") rows.at(-1)?.focus();
    else if (key === "Tab") {
      closeMenu(true);
      return;
    } else return;
    event.preventDefault();
  }

  const quantityPresets = [1, 2, 3, 4, 5, 10, 15];

  function contractLimit(state) {
    const limit = state?.maxContracts;
    return Number.isSafeInteger(limit) && limit > 0 ? limit : 1;
  }

  function priceOrderChoices(price, quote) {
    const last = quote?.last_fresh === false ? null : quote?.last;
    const bid = positivePrice(quote?.bid) ? quote.bid : last;
    const ask = positivePrice(quote?.ask) ? quote.ask : last;
    return [
      ["buy", "market"], ["sell", "market"],
      ...orderTypes.filter(([side, kind]) => {
        const reference = side === "buy" ? ask : bid;
        if (!positivePrice(reference)) return true;
        if (kind === "stop") return side === "buy" ? price > reference : price < reference;
        return side === "buy" ? price <= reference : price >= reference;
      }),
    ];
  }

  const menuInset = 8;

  function clampMenu(value, size, limit) {
    return Math.max(menuInset, Math.min(value, limit - size - menuInset));
  }

  function hideSubmenu(restoreFocus = false) {
    if (!menu?.owner) return;
    const owner = menu.owner;
    menu.owner = null;
    owner.setAttribute("aria-expanded", "false");
    if (menuState && (restoreFocus || menu.submenu.contains(document.activeElement))) {
      owner.focus({preventScroll: true});
    }
    menu.submenu.hidden = true;
    menu.children = [];
  }

  function openSubmenu(owner, focusFirst) {
    const order = menu.orderRows.get(owner);
    if (!menuState || !order) return;
    if (menu.owner === owner) {
      if (focusFirst) menu.children[1]?.focus({preventScroll: true});
      return;
    }
    hideSubmenu();
    menu.owner = owner;
    owner.setAttribute("aria-expanded", "true");
    const back = menuButton("Back to chart menu", "‹", () => hideSubmenu(true));
    const settings = window.marketOrders?.openOrderLimit;
    const choices = quantityPresets.map(quantity => {
      const aboveLimit = quantity > menuState.maxContracts;
      const size = quantity + (quantity === 1 ? " contract" : " contracts");
      const label = aboveLimit ? size : (menuState.place ? "Place " : "") + order.label + " · " + size;
      const button = menuButton(label, aboveLimit ? "↗" : String(quantity), () => {
        if (!aboveLimit) chooseOrder(order, quantity);
        else if (typeof settings === "function" && menuState && sameOrderMenu(route())) {
          closeMenu(true);
          settings(quantity);
        }
      });
      if (aboveLimit) {
        button.className += " chart-context-over-limit";
        button.append(element("span", "Raise limit", "chart-context-limit-hint"));
        button.setAttribute("aria-label", "Set contract limit to " + size);
        button.disabled = typeof settings !== "function";
      } else if (quantity === menuState.quantity) button.className += " chart-context-current";
      return button;
    });
    const editLimit = typeof settings === "function" ? [menuButton("Contract limit…", "⚙", () => {
      closeMenu(true);
      settings();
    })] : [];
    menu.children = [back, ...choices, ...editLimit];
    menu.submenu.replaceChildren(...menu.children);
    menu.submenu.setAttribute("aria-label", order.label + " quantity");
    menu.submenu.hidden = false;
    menu.submenu.style.width = "";
    const bounds = menu.panel.getBoundingClientRect();
    const row = owner.getBoundingClientRect();
    const width = menu.submenu.offsetWidth;
    const roomRight = bounds.right + width <= window.innerWidth - menuInset;
    const roomLeft = bounds.left - width >= menuInset;
    const left = roomRight ? bounds.right - 1 : roomLeft ? bounds.left - width + 1 : bounds.left;
    if (!roomRight && !roomLeft) menu.submenu.style.width = bounds.width + "px";
    menu.submenu.style.left = clampMenu(left, menu.submenu.offsetWidth, window.innerWidth) + "px";
    menu.submenu.style.top = clampMenu(roomRight || roomLeft ? row.top : bounds.top,
      menu.submenu.offsetHeight, window.innerHeight) + "px";
    if (focusFirst || (!roomRight && !roomLeft)) choices[0]?.focus({preventScroll: true});
  }

  function addOrderGroup(price, tickSize, quote) {
    const items = priceOrderChoices(price, quote).map(([side, kind]) => {
      const label = title(kind) + " " + title(side);
      const button = menuButton(label, side === "buy" ? "↑" : "↓", () => openSubmenu(button, true));
      if (kind !== "market") button.children[1].textContent += "  ·  " + prices.format(price, tickSize);
      button.dataset.side = side;
      button.setAttribute("aria-haspopup", "menu");
      button.setAttribute("aria-expanded", "false");
      const arrow = element("span", "›", "chart-context-arrow");
      arrow.setAttribute("aria-hidden", "true");
      button.append(arrow);
      button.addEventListener("pointerenter", event => {
        if (event.pointerType !== "touch") openSubmenu(button, false);
      });
      menu.orderRows.set(button, {side, kind, label});
      return button;
    });
    addMenuGroup("Draft orders", items);
  }

  function addMenuGroup(label, items) {
    if (!items.length) return;
    const group = element("div", "", "chart-context-group");
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", label);
    group.append(...items);
    menu.items.append(group);
    menu.rows.push(...items);
  }

  function addAction(label, icon, action) {
    if (typeof action !== "function") return null;
    const button = menuButton(label, icon, () => {
      closeMenu(true);
      action();
    });
    button.addEventListener("pointerenter", () => hideSubmenu());
    return button;
  }

  async function copyPrice() {
    const current = menuState;
    if (!current) return;
    const value = String(current.price);
    hideSubmenu();
    try {
      await window.navigator.clipboard.writeText(value);
      if (menuState === current) closeMenu(true);
    } catch {
      if (menuState !== current) return;
      menu.copyField.value = value;
      menu.copyField.hidden = false;
      menu.copyField.focus({preventScroll: true});
      menu.copyField.select();
      menu.panel.style.top = clampMenu(menuState.y, menu.panel.offsetHeight, window.innerHeight) + "px";
    }
  }

  function openMenu({price, x, y, contract, tickSize, returnFocus, quote, connectionRevision, actions = {}, chartOnly = false}) {
    if (!contract || !prices.aligned(price, tickSize)) return false;
    const state = route();
    const canDraft = !chartOnly && state?.canDraft && state.contract === contract && tickFor(state) === tickSize
      && (connectionRevision == null || connectionRevision === state.connectionRevision);
    if (!canDraft && !chartOnly && !Object.values(actions).some(action => typeof action === "function")) return false;
    closeMenu();
    menu ??= createMenu();
    const place = Boolean(canDraft && state.canPlace && Number.isSafeInteger(connectionRevision)
      && Number.isSafeInteger(state.authorizationGeneration));
    const stopLoss = state?.draft?.stop_loss_ticks;
    const takeProfit = state?.draft?.take_profit_ticks;
    menuState = {context: state?.context, canDraft, place, price, tickSize, returnFocus, y, stopLoss, takeProfit,
      maxContracts: contractLimit(state),
      authorizationGeneration: state?.authorizationGeneration,
      quantity: state?.quantity ?? state?.draft?.quantity};
    const displayPrice = prices.format(price, tickSize);
    menu.heading.textContent = displayPrice;
    menu.body.setAttribute("aria-label", "Chart actions at " + displayPrice);
    const bracket = [
      ["SL", stopLoss], ["TP", takeProfit],
    ].filter(([, ticks]) => Number.isSafeInteger(ticks) && ticks > 0)
      .map(([label, ticks]) => label + " " + ticks + "t");
    menu.summary.textContent = canDraft ? [place ? "Order placement ON" : "Draft order", ...bracket].join(" · ") : "Chart";
    menu.copyField.hidden = true;
    menu.items.replaceChildren();
    menu.orderRows.clear();
    menu.rows = [];
    addMenuGroup("Alerts", [addAction("Create price alert", "◉",
      typeof actions.alert === "function" ? () => actions.alert(price) : null)].filter(Boolean));
    if (canDraft) addOrderGroup(price, tickSize, quote);
    const copy = menuButton("Copy price", "⧉", copyPrice);
    copy.addEventListener("pointerenter", () => hideSubmenu());
    addMenuGroup("View", [addAction("Reset chart view", "↺", actions.reset), copy,
      addAction(actions.cursorLocked ? "Unlock time cursor" : "Lock time cursor", "⋮", actions.toggleCursorLock)].filter(Boolean));
    addMenuGroup("Chart objects", [addAction("Manage drawings and indicators", "▤", actions.manageObjects),
      addAction(actions.marksHidden ? "Show fill marks" : "Hide fill marks", "◌", actions.toggleMarks),
      addAction("Chart settings", "⚙", actions.settings)].filter(Boolean));
    menu.panel.hidden = false;
    menu.panel.style.left = clampMenu(x, menu.panel.offsetWidth, window.innerWidth) + "px";
    menu.panel.style.top = clampMenu(y, menu.panel.offsetHeight, window.innerHeight) + "px";
    menu.rows[0]?.focus({preventScroll: true});
    return true;
  }

  function closeMenu(restoreFocus = false) {
    if (!menuState) return;
    const {returnFocus} = menuState;
    menuState = null;
    hideSubmenu();
    menu.panel.hidden = true;
    if (restoreFocus) returnFocus?.focus({preventScroll: true});
  }

  function chooseOrder({side, kind}, quantity) {
    if (!menuState) return;
    const {price, place, returnFocus} = menuState;
    const state = route();
    const available = menuState.canDraft && sameOrderMenu(state) && quantityPresets.includes(quantity)
      && quantity <= contractLimit(state);
    closeMenu(!available);
    if (!available) return;
    const orderPrice = kind === "market" ? undefined : price;
    if (place) {
      window.marketOrders.placeChartOrder(side, kind, orderPrice, quantity);
      returnFocus?.focus({preventScroll: true});
    } else window.marketOrders.setChartDraft(side, kind, orderPrice, true, quantity);
  }

  function sameOrderMenu(state) {
    if (!state?.canDraft || state.context !== menuState.context || tickFor(state) !== menuState.tickSize
        || contractLimit(state) !== menuState.maxContracts) return false;
    return !menuState.place || (state.canPlace && state.authorizationGeneration === menuState.authorizationGeneration
      && state.draft.stop_loss_ticks === menuState.stopLoss && state.draft.take_profit_ticks === menuState.takeProfit);
  }

  function bracketType(position, value, tick, reference = position.average_price) {
    if (!prices.aligned(value, tick) || value === reference) return null;
    return (value > reference) === (position.side === "long") ? "target" : "stop";
  }

  function dragExitField(state, position, value, tick, drag) {
    if (drag.target.field) return drag.target.field;
    const native = bracketType(position, value, tick);
    if (drag.exits[native]) return native;
    const market = state.protection?.last_price;
    return bracketType(position, value, tick, positivePrice(market) ? market : position.average_price);
  }

  function dragValue(type, value, tick) {
    return dragging?.target.type === type && prices.aligned(dragging.value, tick) ? dragging.value : value;
  }

  function exitAmount(state, position, price) {
    return window.nqPositionPnl?.exitEstimate?.(position, price, state.verifiedTickSize, state.tickValue);
  }

  function orderLevels({orders, contract}) {
    const state = route();
    const tick = tickFor(state);
    const available = state && state.contract === contract;
    const context = available ? state.context : null;
    if (dragging && (dragging.target.context !== context || !canDrag(state, dragging.target))) dragging = null;

    const lines = [];
    const working = available ? state.orders : orders?.contract_id === contract ? orders.orders : [];
    const positions = available ? state.positions : orders?.contract_id === contract ? orders.positions : [];
    const position = available ? openPosition(state) : null;
    const exits = positionExits(state, position);
    const draft = available ? state.draft : null;
    if (hasSide(draft) && isPriced(draft) && prices.aligned(draft.price, tick)) {
      const draftValue = dragValue("draft", draft.price, tick);
      const moving = dragging?.target.type === "draft" || dragging?.target.type === "bracket-draft";
      lines.push({value: draftValue, label: title(draft.side) + " " + draft.kind + " draft", color: draft.side, dash: dotted, edge: true,
        target: state.canDraft ? {type: "draft", context, value: draft.price, side: draft.side, kind: draft.kind} : null,
        cancel: state.canDraft && !moving ? {type: "draft", context, order: {side: draft.side, kind: draft.kind, price: draft.price}} : null});
      const direction = draft.side === "buy" ? 1 : -1;
      const draftPosition = {side: direction === 1 ? "long" : "short", quantity: state.quantity, average_price: draftValue};
      for (const [field, ticks, scale] of [["stop", draft.stop_loss_ticks, -1], ["target", draft.take_profit_ticks, 1]]) {
        if (!Number.isSafeInteger(ticks) || ticks <= 0) continue;
        const estimate = prices.snap(draftValue + direction * scale * ticks * tick, tick);
        const moving = dragging?.target.type === "bracket-draft" && dragging.target.field === field;
        const value = moving && prices.aligned(dragging.value, tick) ? dragging.value : estimate;
        if (!prices.aligned(value, tick)) continue;
        const {label, color} = levelsFor[field];
        lines.push({value, label: label + " estimate", color, dash: dotted, edge: true,
          amount: state.quantity <= state.maxContracts ? exitAmount(state, draftPosition, value) : null,
          target: state.canDraft ? {type: "bracket-draft", context, value: estimate, field, direction: direction * scale,
            entry: draft.price, side: draft.side, kind: draft.kind} : null});
      }
    }

    for (const item of working || []) {
      if (!positivePrice(item.price)) continue;
      const side = hasSide(item) ? item.side : "buy";
      const kind = String(item.kind || "order").replaceAll("_", " ");
      const moving = dragging?.target.type === "working" && dragging.target.order.id === item.id;
      const value = moving && prices.aligned(dragging.value, tick) ? dragging.value : item.price;
      const exit = Object.keys(exits).find(field => exits[field].id === item.id);
      const label = exit ? "Broker " + levelsFor[exit].label :
        (item.parent_order_id ? "Bracket " : "") + title(side) + " " + kind;
      lines.push({value, label: (moving ? "Move " : "") + label,
        amount: exit ? exitAmount(state, position, value) : null,
        color: side, dash: moving ? dotted : dashed, edge: isPriced(item) || item.can_cancel === true,
        target: state?.canModify && available && item.can_modify && isPriced(item) ?
          {type: "working", context, value: item.price, order: {...item}, brokerExit: exit} : null,
        cancel: state?.canCancel && available && item.can_cancel && !moving ? {type: "working", context, order: item} : null});
    }
    const proposed = available ? state.modification : null;
    if (proposed && hasSide(proposed.order) && prices.aligned(proposed.price, tick) && proposed.price !== proposed.order.price) {
      const confirmedExit = Object.values(exits).some(order => order.id === proposed.order.id);
      lines.push({value: proposed.price, label: (proposed.pending ? "Sending " : "Proposed ") + proposed.order.kind + " price",
        amount: confirmedExit ? exitAmount(state, position, proposed.price) : null,
        color: proposed.order.side, dash: dotted, edge: true});
    }

    for (const row of positions || []) {
      const value = row.average_price ?? row.price;
      if (!positivePrice(value)) continue;
      const close = row === position && row.id && row.timestamp
        && (state.canClosePosition || state.positionCloseBlocked);
      lines.push({value, label: window.nqPositionPnl?.label(row) || "Position avg", color: "position", dash: [3, 3],
        edge: true,
        target: row === position && state.canDraft ? {type: "position", context, value, position: positionKey(row)} : null,
        cancel: close ? {type: "close-position", context, position: positionKey(row), blocked: !state.canClosePosition} : null});
    }
    const protectedPosition = available ? exitPosition(state, position) : null;
    const dashboard = dashboardExits(state, protectedPosition);
    const saved = hasSavedExits(dashboard);
    for (const field of ["stop", "target"]) {
      const value = dashboard?.[field];
      if (!prices.aligned(value, tick)) continue;
      const {label, color} = levelsFor[field];
      const handle = {type: "dashboard-exit", context, value, field, position: positionKey(protectedPosition)};
      lines.push({value, label: saved ? "Saved " + label + " · Inactive" : "Dashboard " + label, color,
        dash: saved || dashboard.status === "triggered" ? dotted : dashed, edge: true,
        amount: exitAmount(state, protectedPosition, value),
        target: dashboard.status === "armed" && state.canDraft ? handle : null,
        cancel: position && state.canCancelProtection ? handle : null});
    }
    if (!position) return lines;
    const target = dragging?.target;
    if (target?.type === "position" || target?.type === "dashboard-exit") {
      const field = dragExitField(state, position, dragging.value, tick, dragging);
      if (field && prices.aligned(dragging.value, tick)) {
        const leg = target.type === "position" && dragging.exits[field];
        const {label, color} = levelsFor[field];
        lines.push({value: dragging.value, label: leg ? "Move broker " + label : "Proposed dashboard " + label,
          amount: exitAmount(state, position, dragging.value),
          color, dash: dotted, edge: true});
      }
    }
    return lines;
  }

  function cancelOrder(target) {
    const state = route();
    if (!state || state.context !== target.context) return;
    if (target.type === "draft") {
      const {side, kind, price} = target.order;
      if (!state.canDraft || state.draft.side !== side || state.draft.kind !== kind || state.draft.price !== price) return;
      window.marketOrders.clearChartDraft({...target.order, context: target.context});
    } else if (target.type === "working" && state.canCancel) window.marketOrders.cancelFromChart(target.order);
    else if (target.type === "close-position" && state.canClosePosition && !target.blocked) {
      const position = openPosition(state);
      if (position && positionKey(position) === target.position) window.marketOrders.closeFromChart(position);
    }
    else if (target.type === "dashboard-exit" && state.canCancelProtection) {
      const position = openPosition(state);
      if (position && positionKey(position) === target.position && dashboardExits(state, position)?.[target.field] === target.value) {
        window.marketOrders.openProtectionFromChart(target.field, target.value, position, true);
      }
    }
  }

  function renderCancels(layer, marks) {
    if (!layer) return;
    const visible = new Set();
    for (const {target, label, x, y} of marks) {
      const key = JSON.stringify(target.type === "working" ? [target.context, target.order.id]
        : target.type === "close-position" ? [target.type, target.context, target.position] : target);
      visible.add(key);
      let control = cancelButtons.get(key);
      if (!control) {
        const button = element("button", "×", "chart-order-cancel");
        button.type = "button";
        control = {button, target};
        button.addEventListener("click", () => cancelOrder(control.target));
        cancelButtons.set(key, control);
        layer.append(button);
      }
      control.target = target;
      let description = target.type === "draft" ? `Clear ${label}`
        : target.type === "working" ? `Cancel ${label} order ${target.order.id}` : `Remove ${label}`;
      if (target.type === "close-position") description = target.blocked
        ? "Close position unavailable. Cancel working orders for this contract first." : "Close position";
      const {button} = control;
      button.disabled = target.type === "close-position" && target.blocked;
      button.title = description;
      button.setAttribute("aria-label", description);
      button.style.left = `${x}px`;
      button.style.top = `${y}px`;
    }
    for (const [key, {button}] of cancelButtons) {
      if (visible.has(key)) continue;
      button.remove();
      cancelButtons.delete(key);
    }
  }

  function hitLevel(hits, point) {
    let closest = null;
    let nearestRank = Infinity;
    let nearestDistance = Infinity;
    for (const hit of hits) {
      const center = (hit.top + hit.bottom) / 2;
      const fromLine = Math.abs(point.y - hit.lineY);
      const atLevelLine = ["position", "dashboard-exit", "working"].includes(hit.target.type)
        && fromLine <= 4
        && point.x >= hit.plotLeft && point.x <= hit.plotRight;
      const inTag = point.x >= hit.left && point.x <= hit.right && point.y >= hit.top && point.y <= hit.bottom;
      const nearTag = point.x >= hit.left - 3 && point.x <= hit.right + 3
        && point.y >= hit.top - 2 && point.y <= hit.bottom + 2;
      const rank = inTag ? 0 : atLevelLine ? 1 : nearTag ? 2 : Infinity;
      const distance = rank === 1 ? fromLine : Math.abs(point.y - center);
      if (rank < nearestRank || (rank === nearestRank && distance < nearestDistance && Number.isFinite(rank))) {
        closest = hit;
        nearestRank = rank;
        nearestDistance = distance;
      }
    }
    return closest;
  }

  function canDrag(state, target) {
    if (!target || !state || target.context !== state.context) return false;
    if (target.type === "working") {
      const working = state.orders.find(order => order.id === target.order.id);
      return Boolean(state.canModify && working?.can_modify && isPriced(working)
        && ["price", "kind", "side", "quantity", "filled_quantity"].every(key => working[key] === target.order[key]));
    }
    if (!state.canDraft) return false;
    if (target.type === "draft" || target.type === "bracket-draft") {
      const draft = state.draft;
      return draft.side === target.side && draft.kind === target.kind
        && draft.price === (target.entry ?? target.value);
    }
    const position = openPosition(state);
    if (!position || positionKey(position) !== target.position) return false;
    const protection = dashboardExits(state, position);
    return target.type !== "dashboard-exit" || (protection?.status === "armed" && protection[target.field] === target.value);
  }

  function dragStart(target) {
    const state = route();
    if (!canDrag(state, target)) return false;
    if (target.type === "position" || target.type === "dashboard-exit") exitNotice = null;
    const exits = target.type === "position" ? positionExits(state, openPosition(state)) : {};
    dragging = {target, value: null, tick: tickFor(state),
      canModify: state.canModify, generation: state.authorizationGeneration, tradeRevision: state.tradeRevision,
      protectionRevision: state.protection?.revision,
      exits: Object.fromEntries(Object.entries(exits).map(([field, item]) => [field, {...item}]))};
    return true;
  }

  function dragMove(value) {
    if (!dragging) return;
    const {target, tick} = dragging;
    const next = prices.aligned(value, tick) && (target.type !== "bracket-draft" || (value - target.entry) * target.direction > 0)
      ? value : null;
    if (dragging.value === next) return;
    dragging.value = next;
    update();
  }

  function dragEnd(value) {
    if (!dragging) return;
    const drag = dragging;
    const {target, tick, exits, canModify, generation, tradeRevision, protectionRevision} = drag;
    dragging = null;
    const state = route();
    if (canDrag(state, target) && tickFor(state) === tick && prices.aligned(value, tick) && value !== prices.snap(target.value, tick)) {
      if (target.type === "working") {
        if (generation === state.authorizationGeneration && tradeRevision === state.tradeRevision) {
          window.marketOrders.modifyFromChart(target.order, value);
        }
      }
      else if (target.type === "draft") {
        window.marketOrders.setChartDraft(target.side, target.kind, value);
      } else if (target.type === "bracket-draft") {
        const ticks = Math.round((value - target.entry) * target.direction / tick);
        if (ticks > 0) window.marketOrders.setChartBracket(target.field, ticks);
      } else if (target.type === "position" || target.type === "dashboard-exit") {
        const position = openPosition(state);
        const field = dragExitField(state, position, value, tick, drag);
        if (field) {
          const selected = target.type === "position" ? exits[field] : null;
          const current = positionExits(state, position)[field];
          const label = levelsFor[field].label;
          let message;
          if (selected) {
            if (!current || current.id !== selected.id || current.price !== selected.price) {
              message = "The broker " + label + " changed. Review the working orders.";
            } else if (!state.canModify || !current.can_modify) {
              message = "Turn order placement on to edit the broker " + label + ".";
            } else if (!canModify || generation !== state.authorizationGeneration || tradeRevision !== state.tradeRevision) {
              message = "Order placement or account activity changed. Drag the broker " + label + " again.";
            } else if (value !== prices.snap(selected.price, tick)) {
              window.marketOrders.modifyFromChart(selected, value);
            }
          } else if (current) {
            message = "Drag the broker " + label + " label to change its working price.";
          } else if (generation !== state.authorizationGeneration || tradeRevision !== state.tradeRevision
              || protectionRevision !== state.protection?.revision) {
            message = "Protection or order authorization changed. Drag the " + label + " again.";
          } else if (!window.marketOrders.moveProtectionFromChart(field, value, position)) {
            message = "A dashboard exit needs a verified open position.";
          }
          if (message) exitNotice = {context: state.context, position: target.position, message};
        }
      }
    }
    update();
  }

  function dragCancel() {
    if (!dragging) return;
    dragging = null;
    update();
  }

  document.addEventListener("nq:chart-orders-change", () => {
    if (menuState) {
      const state = route();
      if (menuState.canDraft && !sameOrderMenu(state)) closeMenu();
    }
    refreshToolbar();
  });
  document.addEventListener("nq:working-orders", refreshToolbar);
  document.addEventListener("pointerdown", event => {
    if (menuState && !menu.panel.contains(event.target)) closeMenu();
  });
  window.addEventListener("resize", () => closeMenu());
  window.addEventListener("scroll", event => {
    if (menuState && (!event.target?.nodeType || !menu.panel.contains(event.target))) closeMenu();
  }, true);
  window.nqChartOrders = {toolbar, levels: orderLevels, hitLevel, planStatus, dragStart, dragMove, dragEnd, dragCancel,
    openMenu, closeMenu, renderCancels};
})();
