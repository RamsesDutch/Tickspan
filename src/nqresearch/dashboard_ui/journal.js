function mountTickspanJournal(prefix, simulated) {
  "use strict";

  const element = name => document.getElementById(prefix + "-" + name);
  const page = element("page");
  if (!page) return;
  const pageName = simulated ? "shadow" : "journal";
  const tab = simulated ? document.getElementById("shadow-trades") : page;
  const newYork = "America/New_York";
  let timeZone = simulated ? newYork : "UTC";
  let zoneLabel = simulated ? "NY" : "UTC";
  const visible = () => !page.hidden && !tab?.hidden && !document.hidden &&
    (!simulated || !document.getElementById("shadow-page")?.hidden);

  const reasons = {
    stop_loss: "Stop loss", take_profit: "Take profit", trader_close: "Trader close",
    reversal: "Reversal", unknown: "Unknown", strategy_exit: "Strategy exit", session_end: "Session end",
  };
  const reasonSources = {
    broker: "Broker order history",
    dashboard: "Order activity in this workspace",
    journal: "Journal annotation", simulation: "Shadow simulation",
    unknown: "Insufficient fill or order evidence",
  };
  const dateFormat = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric", timeZone: "UTC"});
  const yearDateFormat = new Intl.DateTimeFormat(undefined, {month: "short", year: "2-digit", timeZone: "UTC"});
  const fullDateFormat = new Intl.DateTimeFormat(undefined, {dateStyle: "long", timeZone: "UTC"});
  const formatClock = timeZone => new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeStyle: "medium", timeZone});
  const formatDayKey = timeZone => new Intl.DateTimeFormat("en-CA", {year: "numeric", month: "2-digit", day: "2-digit", timeZone});
  let timeFormat = formatClock(timeZone);
  let dateKeyFormat = simulated ? formatDayKey(timeZone) : null;
  const monthFormat = new Intl.DateTimeFormat(undefined, {month: "long", year: "numeric", timeZone: "UTC"});
  const numberFormat = new Intl.NumberFormat(undefined, {maximumFractionDigits: 8});
  const percentFormat = new Intl.NumberFormat(undefined, {style: "percent", maximumFractionDigits: 1});
  const currencyFormats = new Map();
  const pageSize = 25;
  const pollDelay = 15000;
  const today = () => dayOf(new Date());
  const currentMonth = () => today().slice(0, 7);
  const validMonth = value => /^\d{4}-(?:0[1-9]|1[0-2])$/.test(value) && value >= "2000-01" && value <= "9998-12";
  const dateOf = value => new Date(value + "T00:00:00Z");
  const goodNumber = value => typeof value === "number" && Number.isFinite(value);
  const number = value => goodNumber(value) ? numberFormat.format(value) : "—";
  const count = (value, unit) => number(value) + " " + unit + (value === 1 ? "" : "s");
  const tone = value => value > 0 ? "positive" : value < 0 ? "negative" : "neutral";
  const dayOf = value => {
    const date = new Date(value);
    if (!value || !Number.isFinite(date.getTime())) return "";
    if (!dateKeyFormat) return date.toISOString().slice(0, 10);
    const parts = Object.fromEntries(dateKeyFormat.formatToParts(date).map(({type, value}) => [type, value]));
    return [parts.year, parts.month, parts.day].join("-");
  };
  const dateTime = value => {
    const time = Date.parse(value);
    return Number.isFinite(time) ? timeFormat.format(time) + " " + zoneLabel : "—";
  };
  const reasonOf = trade => Object.hasOwn(reasons, trade.reason) ? trade.reason : "unknown";
  const sideOf = trade => ({long: "Long", short: "Short"})[trade.direction] || "Unknown";
  const shortContract = value => value?.split(".").slice(-2).join(" ") || "—";
  const tradeInstrument = trade => simulated && trade.instrument_label || shortContract(trade.contract_id);

  let month = currentMonth();
  let allHistory = false;
  let account = "";
  let day = "";
  let tradePage = 0;
  let detail = null;
  let detailAnchor = null;
  let detailAvailable = false;
  let detailSaving = false;
  let overview = null;
  let overviewRequest = null;
  let requestId = 0;
  let pending = false;
  let poll = null;
  let changeRequest = null;
  let curvePoints = [];
  let curveFocus = "";
  let curveRange = null;
  let collapsed = simulated;
  let shadowSession = "";
  let shadowRevision = "";

  function make(tag, content, className) {
    const child = document.createElement(tag);
    if (content !== undefined) child.textContent = content;
    if (className) child.className = className;
    return child;
  }

  function button(label, callback, className = "secondary-button") {
    const child = make("button", label, className);
    child.type = "button";
    child.addEventListener("click", callback);
    return child;
  }

  function showMessage(name, message = "", error = false) {
    const label = element(name);
    label.textContent = message;
    label.hidden = !message;
    label.dataset.error = String(error);
  }

  function money(amount, currency, signed = false, compact = false) {
    if (!goodNumber(amount) || typeof currency !== "string" || !/^[A-Z]{3}$/.test(currency)) return "—";
    const key = [currency, signed, compact].join("|");
    if (!currencyFormats.has(key)) {
      currencyFormats.set(key, new Intl.NumberFormat(undefined, {
        style: "currency", currency, signDisplay: signed ? "exceptZero" : "auto",
        notation: compact ? "compact" : "standard",
        maximumFractionDigits: compact ? 1 : 2,
      }));
    }
    return currencyFormats.get(key).format(amount);
  }

  function amount(name, value, currency, signed = false) {
    const output = element(name);
    output.textContent = money(value, currency, signed);
    output.className = signed ? tone(value) : "";
  }

  function selectedAccount() {
    return overview?.accounts.find(item => item.key === account);
  }

  function buildOptions(select, defaultLabel, options) {
    const selected = select.value;
    select.replaceChildren();
    const every = make("option", defaultLabel);
    every.value = "";
    select.append(every);
    for (const {label, value} of options) {
      const choice = make("option", label);
      choice.value = value;
      select.append(choice);
    }
    select.value = options.some(option => option.value === selected) ? selected : "";
  }

  function accountLabel(item) {
    return item.label || item.account || item.key;
  }

  function accountStatus(item) {
    return item.current ? "Current" : item.active === true ? "Active" : item.active === false ? "Archived" : "Saved";
  }

  function accountGroups(accounts) {
    const groups = {active: [], saved: [], archived: []};
    for (const item of accounts) {
      if (item.current || item.active === true) groups.active.push(item);
      else if (item.active === false) groups.archived.push(item);
      else groups.saved.push(item);
    }
    return groups;
  }

  function parameters() {
    const period = shadowSession ? "all" : collapsed ? "today" : allHistory ? "all" : month;
    const query = new URLSearchParams({month: period});
    if (account && !collapsed && !shadowSession) query.set(simulated ? "source" : "account", account);
    if (shadowSession) query.set("session", shadowSession);
    if (simulated && timeZone !== newYork) query.set("timezone", timeZone);
    return query;
  }

  function renderAccounts(groups) {
    const select = element("account");
    if (simulated) {
      const sources = overview.accounts.map(item => ({label: item.label, value: item.key}));
      buildOptions(select, "All simulation sources", sources);
      select.value = account;
      return;
    }
    buildOptions(select, "All accounts", []);
    for (const [group, label] of Object.entries({active: "Active accounts", saved: "Saved accounts", archived: "Archived accounts"})) {
      if (!groups[group].length) continue;
      const options = make("optgroup");
      options.label = label;
      options.append(...groups[group].map(item => {
        const option = make("option", accountLabel(item) + " · " + accountStatus(item));
        option.value = item.key;
        return option;
      }));
      select.append(options);
    }
    select.value = account;
    const selected = selectedAccount();
    const supported = !selected || selected.platform === "topstepx";
    const sync = element("sync-open");
    sync.disabled = !overview.sync_available || !supported;
    sync.title = sync.disabled
      ? (supported ? "Connect TopstepX to sync trade history" : "History sync is available for TopstepX accounts")
      : "";
  }

  function showMix(name, wins, total, losses) {
    const mix = element(name);
    mix.hidden = !goodNumber(wins) || !goodNumber(total) || total < 1;
    if (!mix.hidden) {
      mix.style?.setProperty("--journal-win-width", wins / total * 100 + "%");
      mix.style?.setProperty("--journal-loss-end",
        (wins + (goodNumber(losses) ? losses : 0)) / total * 100 + "%");
    }
  }

  function renderMetrics() {
    const {metrics} = overview;
    const {currency} = metrics;
    const closedTrades = count(metrics.trades, "closing fill");
    const valuedOutcomes = metrics.valued_outcomes ?? metrics.valued_trades;
    element("performance-scope").textContent = [
      shadowSession ? "Selected session" : allHistory ? "All history" : monthFormat.format(dateOf(month + "-01")), closedTrades,
    ].join(" · ");
    amount("net", metrics.net_pnl, currency, true);
    amount("avg-win", metrics.avg_win, currency, true);
    amount("avg-loss", metrics.avg_loss, currency, true);
    amount("fees", metrics.fees, currency);
    amount("metric-avg-win", metrics.avg_win, currency, true);
    amount("metric-avg-loss", metrics.avg_loss, currency, true);
    amount("winning-pnl", metrics.winning_pnl, currency, true);
    amount("losing-pnl", metrics.losing_pnl, currency, true);
    element("win-rate").textContent = goodNumber(metrics.win_rate) ? percentFormat.format(metrics.win_rate) : "—";
    element("day-win-rate").textContent = goodNumber(metrics.day_win_rate) ? percentFormat.format(metrics.day_win_rate) : "—";
    element("wins-caption").textContent = goodNumber(metrics.wins) && valuedOutcomes
      ? number(metrics.wins) + " of " + number(valuedOutcomes) + " won"
        + (metrics.breakeven ? " · " + number(metrics.breakeven) + " breakeven" : "") : "No valued trades";
    element("days-caption").textContent = metrics.valued_days
      ? number(metrics.winning_days) + " of " + number(metrics.valued_days) + " fully valued days"
        + (metrics.breakeven_days ? " · " + number(metrics.breakeven_days) + " breakeven" : "")
      : "No fully valued days";
    element("pnl-caption").textContent = !currency ? "Select an account to view its currency"
      : metrics.unknown_pnl ? (goodNumber(metrics.net_pnl) ? "Partial total" : "P&L unavailable")
        + " · " + count(metrics.unknown_pnl, "closing fill") + " missing net P&L"
      : metrics.trades && metrics.net_pnl === 0 ? "Breakeven after fees · " + currency
      : metrics.trades ? "After fees · " + currency : "No closed trades";
    showMix("trade-mix", metrics.wins, valuedOutcomes, metrics.losses);
    showMix("day-mix", metrics.winning_days, metrics.valued_days, metrics.losing_days);
    element("payoff-ratio").textContent = goodNumber(metrics.payoff_ratio) ? metrics.payoff_ratio.toFixed(2) + "×" : "—";
    const noKnownLosses = goodNumber(metrics.winning_pnl) && metrics.winning_pnl > 0 && metrics.losses === 0;
    element("profit-factor").textContent = goodNumber(metrics.profit_factor) ? metrics.profit_factor.toFixed(2)
      : noKnownLosses ? "∞" : "—";
    element("profit-factor").title = noKnownLosses ? "No losing outcomes with known net P&L" : "";
    const showFactorTotals = goodNumber(metrics.winning_pnl) && goodNumber(metrics.losing_pnl);
    element("factor-totals").hidden = !showFactorTotals;
    const factorNote = element("factor-note");
    factorNote.hidden = showFactorTotals;
    factorNote.textContent = "Net gains ÷ net losses";
    const share = goodNumber(metrics.best_day_share);
    element("best-day-share").textContent = share ? percentFormat.format(metrics.best_day_share) : "—";
    element("best-share-caption").textContent = share
      ? dateFormat.format(dateOf(metrics.best_date)) + " · " + money(metrics.best_day, currency, true)
      : "Share of positive period net P&L";
    for (const kind of ["best", "worst"]) {
      amount(kind + "-day", metrics[kind + "_day"], currency, true);
      const date = metrics[kind + "_date"];
      element(kind + "-day").title = date ? fullDateFormat.format(dateOf(date)) : "";
    }
    const history = Array.isArray(metrics.equity) ? metrics.equity : [];
    curvePoints = currency ? history.flatMap(({date, net_pnl}) => {
      const time = dateOf(date).getTime();
      return goodNumber(net_pnl) && goodNumber(time) ? [{date, time, value: net_pnl}] : [];
    }) : [];
    if (!curvePoints.some(point => point.date === curveFocus)) curveFocus = "";
    const empty = element("curve-empty");
    empty.hidden = curvePoints.length > 0;
    empty.textContent = currency ? "A curve appears when trades with net P&L are available."
      : "Select an account to plot its currency.";
    const caption = element("curve-caption");
    caption.textContent = metrics.unknown_pnl ? "Known net P&L only · Incomplete trade amounts"
      : currency ? "Daily totals after fees · " + currency : "Grouped by trade close date";
    renderCurvePoint();
    renderCurve();
  }

  function focusedPoint() {
    return (curveFocus && curvePoints.find(item => item.date === curveFocus)) || curvePoints.at(-1);
  }

  function moveCurveMarker(point) {
    const marker = element("curve-marker");
    marker.hidden = !point || !curveRange;
    if (!marker.hidden) {
      marker.style.transform = `translate(${curveRange.x(point.time)}px, ${curveRange.y(point.value)}px)`;
    }
  }

  function renderCurvePoint(point = focusedPoint()) {
    const currency = overview.metrics.currency;
    const date = point ? dateFormat.format(dateOf(point.date)) : "";
    const value = point ? money(point.value, currency, true) : "—";
    element("curve-date").textContent = date;
    amount("curve-value", point?.value, currency, true);
    element("curve-point").textContent = point
      ? "Cumulative realized profit and loss on " + fullDateFormat.format(dateOf(point.date)) + " was " + value + "."
      : "No cumulative net P&L available.";
    element("curve").tabIndex = point ? 0 : -1;
  }

  function renderCurve() {
    const canvas = element("curve");
    const context = canvas.getContext("2d");
    curveRange = null;
    moveCurveMarker();
    if (!context) return;
    const {width, height} = canvas.getBoundingClientRect();
    if (!width || !height) return;
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    const pixelWidth = Math.round(width * ratio), pixelHeight = Math.round(height * ratio);
    if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
      canvas.width = pixelWidth;
      canvas.height = pixelHeight;
    }
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    if (!curvePoints.length) return;

    const {currency} = overview.metrics;
    const style = window.getComputedStyle(canvas);
    const font = window.nqAppearance?.fontSize(11) ?? 11;
    const color = name => style.getPropertyValue(name).trim();
    const dayLength = 86400000;
    const initial = allHistory ? curvePoints[0].time - dayLength : dateOf(month + "-01").getTime();
    const lastPoint = curvePoints.at(-1);
    const final = Math.max(lastPoint.time, initial + dayLength);
    let low = 0, high = 0;
    for (const point of curvePoints) {
      low = Math.min(low, point.value);
      high = Math.max(high, point.value);
    }
    const padding = (high - low) * .1 || 1;
    high += padding;
    low -= padding;
    context.font = font + "px monospace";
    context.textBaseline = "middle";
    const left = Math.min(width / 3, 14 + Math.max(...[high, low].map(value =>
      context.measureText(money(value, currency, false, true)).width)));
    const right = width - 14, top = 12, bottom = height - font - 18;
    if (right <= left || bottom <= top) return;
    const x = time => left + (right - left) * (time - initial) / (final - initial);
    const y = value => top + (bottom - top) * (high - value) / (high - low);
    curveRange = {initial, final, left, right, x, y};
    const grid = color("--plot-line");
    context.fillStyle = color("--chart-text");
    context.textAlign = "right";
    for (let step = 0; step <= 4; step++) {
      const value = high - (high - low) * step / 4;
      const py = y(value);
      context.strokeStyle = grid;
      context.beginPath();
      context.moveTo(left, py);
      context.lineTo(right, py);
      context.stroke();
      context.fillText(money(value, currency, false, true), left - 7, py, left - 9);
    }
    const ticks = width < 460 ? 2 : 4;
    const formatter = final - initial >= 365 * dayLength ? yearDateFormat : dateFormat;
    let lastLabel;
    for (let tick = 0; tick <= ticks; tick++) {
      const time = Math.round((initial + (final - initial) * tick / ticks) / dayLength) * dayLength;
      const label = formatter.format(time);
      if (label === lastLabel || time > final) continue;
      lastLabel = label;
      context.textAlign = tick === 0 ? "left" : tick === ticks ? "right" : "center";
      context.fillText(label, x(time), bottom + font + 5);
    }

    const ink = color(lastPoint.value >= 0 ? "--journal-gain" : "--journal-loss");
    const drawPath = () => {
      context.beginPath();
      context.moveTo(left, y(0));
      for (const point of curvePoints) context.lineTo(x(point.time), y(point.value));
    };
    drawPath();
    context.lineTo(x(lastPoint.time), bottom);
    context.lineTo(left, bottom);
    context.closePath();
    context.fillStyle = ink;
    context.globalAlpha = .12;
    context.fill();
    context.globalAlpha = 1;
    drawPath();
    context.strokeStyle = ink;
    context.lineWidth = 2;
    context.stroke();
    element("curve-marker").style.backgroundColor = ink;
    moveCurveMarker(focusedPoint());
  }

  function calendarPnlNote(currency, trades, valued, net) {
    if (!trades) return "";
    if (!currency) return "Mixed currencies";
    if (!valued) return "P&L unavailable";
    return valued < trades ? "Partial P&L" : net === 0 ? "Breakeven" : "";
  }

  function valuedOnDay(entry) {
    return entry.valued_trades ?? (goodNumber(entry.net_pnl) ? entry.trades : 0);
  }

  function renderCalendarFigure(container, value, currency, trades, note, weekly = false) {
    const exact = money(value, currency, true);
    const compact = money(value, currency, true, Math.abs(value) >= 1000);
    const figure = make("strong", compact, "journal-calendar-amount " + tone(value));
    figure.title = exact;
    const countLabel = make("span", count(trades, "closing fill"), "journal-day-count");
    const content = make("span", undefined, weekly ? "journal-week-figure" : "journal-day-figure");
    content.append(figure, countLabel);
    if (note) content.append(make("span", note, "journal-calendar-pnl-note"));
    container.append(content);
  }

  function renderCalendarWeek(week, first, last, entries, defaultCurrency) {
    const currencies = new Set(entries.map(entry => entry.currency));
    const currency = currencies.size === 1 ? entries[0].currency : entries.length ? null : defaultCurrency;
    const trades = entries.reduce((sum, entry) => sum + entry.trades, 0);
    const valued = entries.reduce((sum, entry) => sum + valuedOnDay(entry), 0);
    const known = entries.filter(entry => goodNumber(entry.net_pnl));
    const value = currency && (known.length || !trades)
      ? Number(known.reduce((sum, entry) => sum + entry.net_pnl, 0).toFixed(8)) : null;
    const note = calendarPnlNote(currency, trades, valued, value);
    const tile = make("div", undefined, "journal-week-summary");
    const range = dateFormat.format(first) + " – " + dateFormat.format(last);
    const label = "Week " + number(week);
    tile.dataset.tone = tone(value);
    tile.setAttribute("role", "group");
    tile.setAttribute("aria-label", [label, range, count(trades, "closing fill"), money(value, currency, true), note]
      .filter(Boolean).join(" · "));
    tile.title = range;
    tile.append(make("span", label, "journal-week-label"));
    renderCalendarFigure(tile, value, currency, trades, note, true);
    return tile;
  }

  function renderCalendar(focusDay) {
    const calendar = element("calendar");
    const entries = new Map(overview.days.map(item => [item.date, item]));
    const {metrics} = overview;
    const first = dateOf(month + "-01");
    const weekday = first.getUTCDay();
    const nextMonth = new Date(first.getTime());
    nextMonth.setUTCMonth(first.getUTCMonth() + 1);
    const length = Math.round((nextMonth - first) / 86400000);
    const cells = [];
    const now = today();
    let focus = null;
    let weekEntries = [];
    let weekStart = null;
    let weekEnd = null;
    for (let index = 0; index < Math.ceil((weekday + length) / 7) * 7; index++) {
      const date = new Date(first.getTime());
      date.setUTCDate(index - weekday + 1);
      const key = date.toISOString().slice(0, 10);
      const adjacent = date < first || date >= nextMonth;
      const entry = adjacent ? null : entries.get(key);
      const cell = entry
        ? button("", () => {
          day = day === key ? "" : key;
          tradePage = 0;
          renderCalendar(key);
          renderLedger();
        }, "journal-day")
        : make("div", "", "journal-day");
      cell.dataset.weekend = String(index % 7 === 0 || index % 7 === 6);
      cell.dataset.adjacent = String(adjacent);
      if (key === now) cell.setAttribute("aria-current", "date");
      const cellDate = make("span", date.getUTCDate(), "journal-day-date");
      cell.append(cellDate);
      if (!adjacent) {
        weekStart ??= date;
        weekEnd = date;
      }
      if (entry) {
        const {currency, net_pnl: net, trades} = entry;
        const note = calendarPnlNote(currency, trades, valuedOnDay(entry), net);
        weekEntries.push(entry);
        cell.dataset.tone = tone(net);
        cell.dataset.focus = "day-" + key;
        cell.setAttribute("aria-pressed", String(day === key));
        cell.setAttribute("aria-label", [fullDateFormat.format(date), count(trades, "closing fill"),
          goodNumber(net) ? money(net, currency, true) : "", note].filter(Boolean).join(" · "));
        cell.title = (entry.instruments || []).map(shortContract).join(" · ");
        renderCalendarFigure(cell, net, currency, trades, note);
        if (key === focusDay) focus = cell;
      }
      cells.push(cell);
      if (index % 7 === 6) {
        cells.push(renderCalendarWeek(Math.floor(index / 7) + 1, weekStart, weekEnd, weekEntries, metrics.currency));
        weekStart = weekEnd = null;
        weekEntries = [];
      }
    }
    calendar.replaceChildren(...cells);
    element("calendar-empty").hidden = entries.size > 0;
    element("calendar-period").textContent = monthFormat.format(first) + " · " + zoneLabel;
    amount("calendar-total", metrics.net_pnl, metrics.currency, true);
    element("calendar-total-note").textContent = [count(metrics.trades, "closing fill"),
      calendarPnlNote(metrics.currency, metrics.trades, metrics.valued_trades, metrics.net_pnl)].filter(Boolean).join(" · ");
    focus?.focus({preventScroll: true});
  }

  function renderAccountRows(name, accounts) {
    element(name).replaceChildren(...accounts.map(item => {
      const row = make("li");
      const control = button("", () => setScope(month, account === item.key ? "" : item.key, allHistory), "journal-account-item");
      control.dataset.focus = "account-" + item.key;
      control.setAttribute("aria-pressed", String(account === item.key));
      const label = make("span", accountLabel(item));
      label.title = accountLabel(item);
      const value = item.metrics?.net_pnl;
      const tag = simulated ? "Simulation" : accountStatus(item);
      control.append(label, make("strong", money(value, item.currency, true), tone(value)),
        make("small", tag + (item.metrics ? " · " + count(item.metrics.trades, "closing fill") : "")));
      row.append(control);
      return row;
    }));
  }

  function renderBreakdown(groups) {
    renderAccountRows("account-totals", groups.active);
    element("account-empty").hidden = groups.active.length > 0;
    renderAccountRows("saved-account-totals", groups.saved);
    element("saved-accounts").hidden = !groups.saved.length;
    const archived = element("archived-accounts");
    archived.hidden = !groups.archived.length;
    element("archived-count").textContent = number(groups.archived.length);
    if (archived.open) renderAccountRows("archived-account-totals", groups.archived);
    element("breakdown-title").textContent = allHistory ? "All-time breakdown" : "Month breakdown";
    element("breakdown-period").textContent = shadowSession ? "Selected session" : account
      ? accountLabel(selectedAccount() || {}) || (simulated ? "Selected source" : "Selected account")
      : simulated ? "All simulation sources" : "All recorded accounts";
  }

  function renderLedger() {
    const instrument = element("instrument").value;
    const reason = element("reason").value;
    const visible = overview.trades.filter(trade =>
      (!day || dayOf(trade.exit_at) === day)
      && (!instrument || trade.contract_id === instrument)
      && (!reason || reasonOf(trade) === reason));
    const endPage = Math.max(0, Math.ceil(visible.length / pageSize) - 1);
    tradePage = Math.min(tradePage, endPage);
    const start = tradePage * pageSize;
    const rows = visible.slice(start, start + pageSize).map(trade => {
      const reason = reasonOf(trade);
      const row = make("tr");
      const badge = make("span", reasons[reason], "journal-exit-label");
      badge.dataset.reason = reason;
      const exitReason = make("td");
      exitReason.append(badge);
      const actions = make("td");
      const show = button("Details", () => openTrade(trade, show));
      show.dataset.focus = "trade-" + trade.id;
      const instrumentLabel = tradeInstrument(trade);
      show.setAttribute("aria-label", "Closing fill details for " + instrumentLabel + " at " + dateTime(trade.exit_at));
      actions.append(show);
      const contract = make("td", instrumentLabel);
      contract.title = trade.contract_id || "";
      row.append(make("td", dateTime(trade.exit_at)), contract, make("td", trade.strategy_name || trade.account_label || trade.account_key),
        make("td", sideOf(trade)), make("td", number(trade.quantity)), make("td", number(trade.entry_price)),
        make("td", number(trade.exit_price)), exitReason, make("td", money(trade.net_pnl, trade.currency, true), tone(trade.net_pnl)), actions);
      return row;
    });
    element("trade-rows").replaceChildren(...rows);
    element("table-wrap").hidden = rows.length === 0;
    element("ledger-empty").hidden = rows.length > 0;
    const todayOnly = collapsed && !shadowSession;
    element("ledger-empty").textContent = day || instrument || reason ? "No trades match these filters."
      : shadowSession ? "No simulated trades closed in this session."
      : simulated ? (todayOnly ? "No simulated trades closed today." : "No simulated trades in this period.")
      : "Closed trades from the selected accounts will appear here.";
    const period = shadowSession ? "Selected session" : todayOnly ? dateFormat.format(dateOf(today())) : allHistory
      ? "All history" : day ? dateFormat.format(dateOf(day)) : monthFormat.format(dateOf(month + "-01"));
    element("ledger-caption").textContent = period
      + " · " + count(visible.length, "closing fill") + " · " + zoneLabel;
    element("clear-day").hidden = !day;
    element("ledger-pagination").hidden = endPage === 0;
    element("pages").textContent = number(start + 1) + "–" + number(Math.min(start + pageSize, visible.length)) + " of " + number(visible.length);
    element("page-prev").disabled = tradePage === 0;
    element("page-next").disabled = tradePage === endPage;
  }

  function render() {
    const focus = document.activeElement?.dataset.focus;
    const {coverage} = overview;
    const groups = accountGroups(overview.accounts);
    element("workspace").dataset.allHistory = String(allHistory);
    if (!collapsed) {
      renderAccounts(groups);
      renderMetrics();
      element("calendar-panel").hidden = allHistory;
      if (!allHistory) renderCalendar();
      renderBreakdown(groups);
    }
    const instruments = new Map();
    for (const trade of overview.trades) {
      if (trade.contract_id && !instruments.has(trade.contract_id)) {
        instruments.set(trade.contract_id, tradeInstrument(trade));
      }
    }
    buildOptions(element("instrument"), "All instruments", [...instruments.keys()].sort()
      .map(value => ({label: instruments.get(value), value})));
    renderLedger();
    refreshOpenTrade();
    if (simulated) {
      const {metrics} = overview;
      const pnl = element("shadow-pnl");
      pnl.textContent = [money(metrics.net_pnl, "USD", true), count(metrics.trades, "closed trade")].join(" · ");
      pnl.className = tone(metrics.net_pnl);
      if (focus) [...page.querySelectorAll("[data-focus]")].find(child => child.dataset.focus === focus)?.focus({preventScroll: true});
      return;
    }
    const parts = [];
    if (coverage.complete) parts.push("Full month synced");
    else if (coverage.complete_through) parts.push("Verified through " + dateTime(coverage.complete_through));
    else if (coverage.last_synced_at) parts.push("Last sync " + dateTime(coverage.last_synced_at));
    if (goodNumber(coverage.fills)) parts.push(count(coverage.fills, "recorded fill"));
    if (coverage.unmatched_closes) parts.push(count(coverage.unmatched_closes, "unmatched close"));
    element("coverage").textContent = parts.join(" · ") || (overview.sync_available ? "" : "Connect TopstepX to sync history");
    element("export").hidden = !overview.trades.length;
    if (focus) [...page.querySelectorAll("[data-focus]")].find(child => child.dataset.focus === focus)?.focus({preventScroll: true});
  }

  function duration(value) {
    if (!goodNumber(value)) return "—";
    const secs = Math.round(value);
    const hours = Math.floor(secs / 3600);
    const mins = Math.floor((secs % 3600) / 60);
    return [hours ? hours + "h" : "", mins ? mins + "m" : "", secs % 60 + "s"].filter(Boolean).join(" ");
  }

  async function exportHistory() {
    const control = element("export");
    const query = parameters();
    const period = allHistory ? "all-history" : month;
    if (control.hidden || control.disabled) return;
    control.disabled = true;
    try {
      const response = await fetch("/api/journal.csv?" + query, {
        cache: "no-store", headers: {"Accept": "text/csv", "X-NQ-CSRF": csrf},
      });
      if (!response.ok) throw new Error("Could not export the journal.");
      const blob = URL.createObjectURL(await response.blob());
      const download = make("a");
      download.href = blob;
      download.download = "trade-journal-" + period + ".csv";
      download.hidden = true;
      document.body.append(download);
      download.click();
      download.remove();
      window.setTimeout(() => URL.revokeObjectURL(blob), 1000);
    } catch (error) {
      showMessage("feedback", error.message, true);
    } finally {
      control.disabled = false;
    }
  }

  function detailItem(label, output, className) {
    const pair = make("div");
    pair.append(make("dt", label), make("dd", output, className));
    return pair;
  }

  function renderTradeReadout(trade) {
    element("trade-title").textContent = tradeInstrument(trade) + " closing fill";
    element("trade-subtitle").textContent = [trade.strategy_name, trade.account_label || trade.account_key, sideOf(trade),
      count(trade.quantity, "contract")].filter(Boolean).join(" · ");
    element("trade-outcome").replaceChildren(
      detailItem("Net P&L", money(trade.net_pnl, trade.currency, true), tone(trade.net_pnl)),
      detailItem("Gross P&L", money(trade.gross_pnl, trade.currency, true), tone(trade.gross_pnl)),
      detailItem(trade.fees_complete === false ? "Known fees" : "Fees", money(trade.fees, trade.currency)),
    );
    const entryOrders = (trade.entry_order_ids || []).join(", ");
    element("trade-detail").replaceChildren(
      detailItem("Contract ID", trade.contract_id || "—"),
      detailItem("Entry", [number(trade.entry_price), dateTime(trade.entry_at)].join(" · ")),
      detailItem("Exit", [number(trade.exit_price), dateTime(trade.exit_at)].join(" · ")),
      detailItem("Time in trade", duration(trade.duration_seconds)),
      detailItem("Price move", goodNumber(trade.points) ? number(trade.points) + " points" : "—"),
      ...(trade.position_exit_count ? [detailItem("Position net P&L",
        money(trade.position_net_pnl, trade.currency, true) + " · " + count(trade.position_exit_count, "closing fill")
        + (trade.position_net_pnl === 0 ? " · Breakeven" : ""), tone(trade.position_net_pnl))] : []),
      detailItem("Exit reason", trade.reason_label || reasons[reasonOf(trade)]),
      detailItem("Reason source", reasonSources[trade.reason_source] || reasonSources.unknown),
      ...(trade.observed_reason_source && trade.reason_source === "journal" ? [
        detailItem("Recorded reason", (reasons[trade.observed_reason] || "Unknown") + " · "
          + (reasonSources[trade.observed_reason_source] || reasonSources.unknown)),
      ] : []),
      ...(trade.observed_reason_detail ? [detailItem("Exit evidence", trade.observed_reason_detail)] : []),
      ...(trade.unmatched_quantity ? [detailItem("Entry coverage", count(trade.unmatched_quantity, "contract") + " unmatched")] : []),
      ...(!simulated ? [detailItem("Entry order IDs", entryOrders || "—"),
        detailItem("Exit order ID", trade.exit_order_id || "—")] : []),
    );
    const legs = trade.entry_legs || [];
    element("trade-entry-fills").hidden = legs.length === 0;
    element("trade-entry-list").replaceChildren(...legs.map(leg => make("li", [dateTime(leg.timestamp),
      count(leg.quantity, "contract") + " @ " + number(leg.price), "Order " + (leg.order_id || "—")].join(" · "))));
  }

  function annotatedReason(trade) {
    return trade.reason_source === "journal" ? reasonOf(trade) : "";
  }

  function openTrade(trade, anchor) {
    detail = trade;
    detailAnchor = anchor;
    detailAvailable = true;
    renderTradeReadout(trade);
    element("trade-entry-fills").open = false;
    element("trade-reason").value = annotatedReason(trade);
    element("trade-note").value = trade.note || "";
    element("trade-save").disabled = detailSaving;
    showMessage("trade-feedback");
    element("trade").showModal();
  }

  function refreshOpenTrade() {
    if (!detail || !element("trade").open) return;
    const updated = overview.trades.find(trade => trade.id === detail.id);
    if (!updated) {
      detailAvailable = false;
      element("trade-save").disabled = true;
      showMessage("trade-feedback", "This closing fill is no longer in the current ledger. You can copy any draft note before closing.", true);
      return;
    }
    const reason = element("trade-reason");
    const note = element("trade-note");
    if (reason.value === annotatedReason(detail)) reason.value = annotatedReason(updated);
    if (note.value === (detail.note || "")) note.value = updated.note || "";
    if (!detailAvailable) showMessage("trade-feedback");
    detail = updated;
    detailAvailable = true;
    element("trade-save").disabled = detailSaving;
    renderTradeReadout(updated);
  }

  async function saveTrade(event) {
    event.preventDefault();
    if (!detail || !detailAvailable || detailSaving) return;
    const save = element("trade-save");
    const tradeId = detail.id;
    const reason = element("trade-reason").value;
    const note = element("trade-note").value;
    const payload = {trade_id: tradeId};
    if (reason !== annotatedReason(detail)) payload.reason = reason;
    if (note !== (detail.note || "")) payload.note = note;
    if (payload.reason === undefined && payload.note === undefined) {
      element("trade").close();
      return;
    }
    detailSaving = true;
    save.disabled = true;
    showMessage("trade-feedback");
    try {
      await api("journal/annotate", payload);
      if (detail?.id === tradeId) element("trade").close();
      showMessage("feedback", "Trade details saved.");
      await load({quiet: true});
    } catch (error) {
      if (detail?.id === tradeId) showMessage("trade-feedback", error.message, true);
    } finally {
      detailSaving = false;
      save.disabled = !detailAvailable;
    }
  }

  function openSync() {
    if (element("sync-open").disabled) return;
    element("sync-month").max = currentMonth();
    element("sync-month").value = month <= currentMonth() ? month : currentMonth();
    const selected = selectedAccount();
    element("sync-scope").textContent = selected
      ? "Importing for " + accountLabel(selected) + "."
      : "Importing for the currently connected TopstepX account.";
    showMessage("sync-feedback");
    element("sync").showModal();
  }

  async function syncHistory(event) {
    event.preventDefault();
    const submit = element("sync-submit");
    const syncMonth = element("sync-month").value;
    if (submit.disabled || !validMonth(syncMonth)) return;
    const payload = {month: syncMonth};
    if (account) payload.account = account;
    submit.disabled = true;
    showMessage("sync-feedback", "Syncing broker fills and order history…");
    try {
      const result = await api("journal/sync", payload);
      element("sync").close();
      if (syncMonth === month || allHistory) await load({quiet: true});
      else await setScope(syncMonth, account);
      showMessage("feedback", [result.message, result.warning].filter(Boolean).join(" ") || "History synced.",
        Boolean(result.warning));
    } catch (error) {
      showMessage("sync-feedback", error.message, true);
    } finally {
      submit.disabled = false;
    }
  }

  function shiftMonth(steps) {
    const date = dateOf(month + "-01");
    date.setUTCMonth(date.getUTCMonth() + steps);
    const shifted = date.toISOString().slice(0, 7);
    if (validMonth(shifted)) setScope(shifted, account);
  }

  function setScope(nextMonth, nextAccount, nextAllHistory = false) {
    if (!validMonth(nextMonth) || (nextMonth === month && nextAccount === account && nextAllHistory === allHistory)) return;
    if (nextAccount !== account && overview) {
      const item = overview.accounts.find(profile => profile.key === nextAccount);
      if (item?.active === false && !item.current) element("archived-accounts").open = true;
    }
    month = nextMonth;
    account = nextAccount;
    allHistory = nextAllHistory;
    day = "";
    tradePage = 0;
    element("month").value = month;
    element("reason").value = "";
    element("instrument").value = "";
    element("account").value = account;
    element("all-history").setAttribute("aria-pressed", String(allHistory));
    scheduleRefresh();
    return load();
  }

  async function load({quiet = false} = {}) {
    const id = ++requestId;
    pending = true;
    if (!quiet) {
      element("export").hidden = true;
      element("sync-open").disabled = true;
      element("workspace").hidden = true;
      element("workspace").setAttribute("aria-busy", "true");
      showMessage("feedback", "Loading journal…");
    }
    try {
      const path = (simulated ? "shadow/journal?" : "journal?") + parameters();
      const etag = quiet && overviewRequest?.path === path ? overviewRequest.etag : null;
      const result = simulated ? {data: await api(path)} : await api(path, undefined, undefined, {etag});
      if (id !== requestId) return;
      if (result) {
        overview = result.data;
        overviewRequest = {path, etag: result.etag};
        element("workspace").hidden = false;
        render();
      }
      if (!quiet || element("feedback").textContent === "Loading journal…") showMessage("feedback");
      return true;
    } catch (error) {
      if (id === requestId && !quiet) showMessage("feedback", error.message, true);
    } finally {
      if (id === requestId) {
        pending = false;
        element("workspace").setAttribute("aria-busy", "false");
        scheduleRefresh();
      }
    }
  }

  async function waitForChanges(cursor, request) {
    let retryLater = false;
    try {
      const result = await api("journal/changes?" + new URLSearchParams({after: cursor}), undefined, request.signal);
      if (request.signal.aborted || page.hidden || document.hidden) return;
      if (!/^[a-f0-9]{32}$/.test(result?.cursor || "")) {
        retryLater = true;
      } else if (result.cursor !== cursor && !pending) {
        retryLater = !await load({quiet: true});
      }
    } catch {
      retryLater = true;
    } finally {
      if (changeRequest === request) {
        changeRequest = null;
        if (retryLater) scheduleFallbackRefresh();
        else scheduleRefresh();
      }
    }
  }

  function scheduleFallbackRefresh() {
    if (poll !== null) window.clearTimeout(poll);
    if (!visible()) return;
    poll = window.setTimeout(async () => {
      poll = null;
      if (!visible()) return;
      if (!pending) await load({quiet: Boolean(overview)});
      scheduleRefresh();
    }, allHistory || month !== currentMonth() ? pollDelay * 4 : pollDelay);
  }

  function scheduleRefresh() {
    if (poll !== null) {
      window.clearTimeout(poll);
      poll = null;
    }
    if (!visible()) {
      changeRequest?.abort();
      changeRequest = null;
      return;
    }
    if (pending || changeRequest) return;
    if (overview?.change_cursor && typeof AbortController === "function") {
      changeRequest = new AbortController();
      void waitForChanges(overview.change_cursor, changeRequest);
    } else {
      scheduleFallbackRefresh();
    }
  }

  element("month").value = month;
  element("sync-open").disabled = true;
  element("account").addEventListener("change", () => setScope(month, element("account").value, allHistory));
  element("archived-accounts").addEventListener("toggle", event => {
    if (overview && event.currentTarget.open) {
      renderAccountRows("archived-account-totals", accountGroups(overview.accounts).archived);
    }
  });
  element("month").addEventListener("change", () => setScope(element("month").value, account));
  element("prev").addEventListener("click", () => shiftMonth(-1));
  element("next").addEventListener("click", () => shiftMonth(1));
  element("today").addEventListener("click", () => setScope(currentMonth(), account));
  element("all-history").addEventListener("click", () => setScope(month, account, !allHistory));
  element("export").addEventListener("click", exportHistory);
  element("sync-open").addEventListener("click", openSync);
  element("sync-close").addEventListener("click", () => element("sync").close());
  element("sync-form").addEventListener("submit", syncHistory);
  element("trade-close").addEventListener("click", () => element("trade").close());
  element("trade-form").addEventListener("submit", simulated ? event => event.preventDefault() : saveTrade);
  element("trade").addEventListener("close", () => {
    if (detailAnchor && !detailAnchor.isConnected) {
      [...page.querySelectorAll("[data-focus]")].find(child => child.dataset.focus === detailAnchor.dataset.focus)?.focus();
    }
    detail = detailAnchor = null;
    detailAvailable = false;
  });
  for (const name of ["instrument", "reason"]) {
    element(name).addEventListener("change", () => {
      tradePage = 0;
      renderLedger();
    });
  }
  element("clear-day").addEventListener("click", () => {
    day = "";
    tradePage = 0;
    renderCalendar();
    renderLedger();
  });
  element("page-prev").addEventListener("click", () => {
    tradePage--;
    renderLedger();
  });
  element("page-next").addEventListener("click", () => {
    tradePage++;
    renderLedger();
  });
  document.addEventListener("nq:page-change", event => {
    if (event.detail.page === pageName && visible() && !pending) load({quiet: Boolean(overview)});
    scheduleRefresh();
  });
  document.addEventListener("visibilitychange", scheduleRefresh);
  const curve = element("curve");
  function focusCurvePoint(point) {
    const date = point?.date || "";
    if (date === curveFocus) return;
    curveFocus = date;
    const emphasized = point || curvePoints.at(-1);
    renderCurvePoint(emphasized);
    moveCurveMarker(emphasized);
  }
  curve.addEventListener("pointermove", (event) => {
    if (!curveRange) return;
    const {initial, final, left, right} = curveRange;
    const px = Math.max(left, Math.min(right, event.clientX - curve.getBoundingClientRect().left));
    const time = initial + (final - initial) * (px - left) / (right - left);
    let first = 0, last = curvePoints.length - 1;
    while (first < last) {
      const middle = (first + last) >> 1;
      if (curvePoints[middle].time < time) first = middle + 1;
      else last = middle;
    }
    if (first && time - curvePoints[first - 1].time < curvePoints[first].time - time) first--;
    focusCurvePoint(curvePoints[first]);
  });
  curve.addEventListener("pointerleave", () => { if (curveFocus) focusCurvePoint(); });
  curve.addEventListener("blur", () => { if (curveFocus) focusCurvePoint(); });
  curve.addEventListener("keydown", (event) => {
    if (!curvePoints.length) return;
    const last = curvePoints.length - 1;
    const current = curveFocus ? curvePoints.findIndex(point => point.date === curveFocus) : last;
    const index = {ArrowLeft: Math.max(0, current - 1), ArrowRight: Math.min(last, current + 1), Home: 0, End: last}[event.key];
    if (index === undefined) return;
    event.preventDefault();
    focusCurvePoint(curvePoints[index]);
  });
  document.addEventListener("nq:appearance-change", () => { if (overview && !page.hidden) renderCurve(); });
  if (typeof ResizeObserver === "function") {
    new ResizeObserver(() => { if (overview && !page.hidden) renderCurve(); }).observe(curve);
  }

  if (simulated) {
    document.addEventListener("nq:shadow-time-zone", ({detail}) => {
      const {timeZone: nextZone, zoneLabel: nextLabel} = detail;
      if (nextZone === timeZone && nextLabel === zoneLabel) return;
      zoneLabel = nextLabel;
      if (nextZone === timeZone) {
        if (overview && visible()) render();
        return;
      }
      const viewingThisMonth = month === currentMonth();
      timeZone = nextZone;
      timeFormat = formatClock(timeZone);
      dateKeyFormat = formatDayKey(timeZone);
      if (viewingThisMonth) month = currentMonth();
      element("month").value = month;
      day = "";
      tradePage = 0;
      overview = overviewRequest = null;
      if (visible()) {
        void load();
      } else {
        requestId++;
        pending = false;
        element("workspace").hidden = true;
        scheduleRefresh();
      }
    });
    function expand(value) {
      collapsed = !value;
      page.dataset.collapsed = String(collapsed);
      element("expand").setAttribute("aria-expanded", String(value));
      element("expand").textContent = !value ? "Expand journal" : shadowSession ? "Collapse journal" : "Show today only";
      element("shadow-title").textContent = shadowSession ? "Selected session" : value ? "Simulation history" : "Today’s trades";
      day = "";
      tradePage = 0;
      element("reason").value = "";
      element("instrument").value = "";
    }
    expand(false);
    element("scope-label").textContent = "Source";
    element("ledger-scope").textContent = "Strategy";
    element("active-accounts-title").textContent = "Live observations";
    element("saved-accounts-title").textContent = "Replays and samples";
    element("account-empty").textContent = "No live observations in this period.";
    element("calendar-empty-note").textContent = "Choose another month or run an observation or replay.";
    element("expand").addEventListener("click", () => {
      expand(collapsed);
      if (shadowSession && overviewRequest?.path === "shadow/journal?" + parameters()) render();
      else if (!shadowSession || !pending) void load();
    });
    document.addEventListener("nq:shadow-journal", event => {
      const {session, revision} = event.detail;
      const scopeChanged = shadowSession !== session;
      if (scopeChanged) {
        shadowSession = session;
        allHistory = Boolean(session);
        element("all-history").setAttribute("aria-pressed", String(allHistory));
        page.dataset.session = String(Boolean(session));
        expand(Boolean(session));
      }
      if (visible() && (scopeChanged || revision !== shadowRevision || (!overview && !pending))) {
        shadowRevision = revision;
        void load({quiet: Boolean(overview) && !scopeChanged});
      } else scheduleRefresh();
    });
  }
}

mountTickspanJournal("journal", false);
mountTickspanJournal("shadow-journal", true);
