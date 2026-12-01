(() => {
  "use strict";

  const element = name => document.getElementById("shadow-" + name);
  const page = element("page");
  if (!page) return;

  const ruleNumbers = ["contracts", "stop_ticks", "target_ticks", "max_losses",
    "break_even_ticks", "lock_trigger_ticks", "lock_ticks", "slippage_ticks", "commission"];
  const ruleTimes = ["session_start", "session_end"];
  const field = name => element(name.replaceAll("_", "-"));
  const tableNames = ["trades", "decisions", "history"];
  const labels = {
    status: {idle: "Idle", live: "Observing", paused: "Paused", stopped: "Stopped", demo: "Sample complete", replay: "Replay complete"},
    mode: {live: "Live data", demo: "Synthetic sample", replay: "Recorded replay"},
    actions: {enter: "Simulated entry", skip: "Skipped setup", exit: "Simulated exit", pause: "Paused"},
    ruleSkip: {strategy_filter: "Entry filter failed", strategy_data_unavailable: "Required rule data unavailable"},
    findings: {adherence: "Rule adherence", missed_setup: "Missed setup", execution: "Execution", coverage: "Data coverage", risk: "Risk"},
  };
  const numberFormat = new Intl.NumberFormat(undefined, {maximumFractionDigits: 8});
  const dollarFormat = new Intl.NumberFormat(undefined, {style: "currency", currency: "USD", signDisplay: "exceptZero"});
  const newYork = "America/New_York";
  const localZone = new Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const clockPreference = "nq-shadow-time-zone";
  const formatClock = timeZone => new Intl.DateTimeFormat(undefined, {dateStyle: "short", timeStyle: "medium", timeZone});
  const maxReplayBytes = 8 * 1024 * 1024;
  const strategyDraftStorage = "nq-shadow-pending-description";
  const maxRows = 120;
  const rendered = new Map();
  const welcomed = new Set();
  const busy = {session: null, ai: null, strategy: null};
  let payload = null;
  let read = null;
  let timer = null;
  let selectedSession = "";
  let strategyId = "";
  let restoredStrategySession = "";
  let draft = null;
  let selecting = false;
  let appliedSession;
  let activeTable = "trades";
  let journalSignal;
  let signInError = "";
  let displayClock = "ny";
  let zoneLabel = "NY";
  let timeFormat = formatClock(newYork);

  function make(tag, value = "") {
    const item = document.createElement(tag);
    item.textContent = value;
    return item;
  }

  function text(name, value) {
    const output = element(name);
    if (output.textContent !== value) output.textContent = value;
  }

  const show = (name, value) => { element(name).hidden = !value; };
  const number = value => Number.isFinite(value) ? numberFormat.format(value) : "—";
  const money = value => Number.isFinite(value) ? dollarFormat.format(value) : "—";
  const tone = value => value > 0 ? "positive" : value < 0 ? "negative" : "";
  const side = value => ({long: "Long", short: "Short"})[value] || "—";
  const status = value => labels.status[value] || "Idle";
  const mode = value => labels.mode[value] || "—";
  const reason = value => typeof value === "string" && value ? labels.ruleSkip[value] || value.replaceAll("_", " ") : "—";
  const live = session => session?.mode === "live" && ["live", "paused"].includes(session.status);
  const observing = () => !selectedSession && Boolean(payload?.observation?.id || live(payload?.session));
  const visible = () => !page.hidden && !document.hidden;
  const sessionId = session => session?.session_id || "";
  const records = value => Array.isArray(value) ? value : [];
  const savedStrategy = () => records(payload?.strategies).find(item => item.id === strategyId);

  function instant(value) {
    if (typeof value !== "string" || !value) return "—";
    const time = Date.parse(value);
    return Number.isFinite(time) ? timeFormat.format(time) : "—";
  }

  function setDisplayClock(value) {
    const mode = value === "local" ? "local" : "ny";
    element("time-zone").value = mode;
    if (mode === displayClock) return;
    displayClock = mode;
    const timeZone = mode === "local" ? localZone : newYork;
    zoneLabel = mode === "local" ? "Local" : "NY";
    timeFormat = formatClock(timeZone);
    text("decision-time", `Time (${zoneLabel})`);
    text("history-time", `Started (${zoneLabel})`);
    if (payload?.session) {
      renderSession(payload.session);
      renderReview(payload.review);
    }
    document.dispatchEvent(new CustomEvent("nq:shadow-time-zone", {detail: {timeZone, zoneLabel}}));
  }

  function feedback(message = "", error = false) {
    text("feedback", message);
    element("feedback").dataset.error = String(error);
    element("manage-usage").className = error && /usage limit/i.test(message) ? "primary-button" : "secondary-button";
    show("feedback", Boolean(message));
  }

  function changed(key, state) {
    const signature = JSON.stringify(state);
    if (rendered.get(key) === signature) return false;
    rendered.set(key, signature);
    return true;
  }

  function options(id, items, placeholder, preferred = "") {
    if (!changed(id, [items, placeholder, preferred])) return;
    const picker = element(id);
    const selected = picker.value;
    const choices = placeholder === null ? [] : [["", placeholder]];
    choices.push(...items);
    picker.replaceChildren(...choices.map(([value, label]) => {
      const option = make("option", label);
      option.value = value;
      return option;
    }));
    picker.value = items.some(([value]) => value === selected) ? selected : preferred;
  }

  function applyConfig(session) {
    const id = sessionId(session);
    if (selectedSession || !session.config || !session.strategy || appliedSession === id) return;
    appliedSession = id;
    for (const key of [...ruleNumbers, ...ruleTimes]) {
      if (session.config[key] !== undefined) field(key).value = String(session.config[key]);
    }
  }

  function config() {
    if (!element("rules").reportValidity()) return null;
    const settings = {};
    for (const key of ruleNumbers) settings[key] = field(key).valueAsNumber;
    for (const key of ruleTimes) settings[key] = field(key).value;
    return settings;
  }

  function operand(value, when) {
    if (typeof value === "number") return number(value);
    if (value?.kind === "price") return when === "close" ? "candle close price" : "last trade price";
    if (value?.kind === "bar") {
      const bar = value.offset > 0 ? "completed bar " + value.offset + " back" : "latest completed bar";
      return bar + " " + value.field + (value.timeframe_minutes ? " (" + value.timeframe_minutes + " min)" : "");
    }
    if (!value?.kind) return "—";
    const indicator = value.kind.toUpperCase() + "(" + number(value.period) + ", " + value.field + ")";
    return indicator + (value.timeframe_minutes ? " on " + value.timeframe_minutes + " min bars" : "")
      + (value.offset > 0 ? ", " + value.offset + " bars back" : "");
  }

  function describeRule(rule, title) {
    const operators = {gt: ">", gte: "≥", lt: "<", lte: "≤", eq: "=", cross_above: "crosses above", cross_below: "crosses below"};
    const group = make("div");
    const list = make("ul");
    for (const alternatives of records(rule.condition?.groups)) {
      const written = records(alternatives).map(check =>
        [operand(check.left, rule.when), operators[check.op] || check.op, operand(check.right, rule.when)].join(" "));
      list.append(make("li", written.join(" AND ")));
    }
    const cadence = rule.when === "close" ? "candle close" : "trade tick";
    const heading = title + " " + side(rule.side).toLowerCase() + " · " + cadence;
    group.append(make("h4", heading), list);
    if (list.children.length > 1) list.setAttribute("aria-label", "Any group can match");
    return group;
  }

  function renderRule(name, rule) {
    const conditions = records(rule?.entries).map(entry => describeRule(entry, "Enter"));
    conditions.push(...records(rule?.exits).map(exit => describeRule(exit, "Exit")));
    if (rule?.timeframe_minutes) conditions.unshift(make("p", "Bar timeframe · " + rule.timeframe_minutes + " min"));
    element(name).replaceChildren(...conditions);
  }

  function renderDraft(result, description, origin) {
    if (!result || !["ready", "clarification"].includes(result.status)) throw new Error("No strategy draft was returned.");
    const questions = records(result.questions);
    const rule = result.status === "ready" ? result.strategy : null;
    draft = rule ? {rule, description, origin} : null;
    show("draft-result", true);
    show("clarifications", questions.length > 0);
    element("questions").replaceChildren(...questions.map(item => make("li", item)));
    element("answers").value = "";
    text("draft-explanation", result.explanation || "");
    text("preview-title", rule ? "Review the draft" : "Draft needs clarification");
    show("draft-rules", Boolean(rule));
    show("draft-code", Boolean(rule));
    show("save-strategy", Boolean(rule));
    text("draft-json", rule ? JSON.stringify(rule, null, 2) : "");
    element("draft-name").value = rule?.name || "";
    if (rule) renderRule("draft-rules", rule);
    if (visible()) element(rule ? "preview-title" : "answers").focus?.();
  }

  function renderStrategies() {
    const items = records(payload?.strategies).filter(item => item.id && item.name);
    const session = payload?.session;
    const id = sessionId(session);
    if (payload?.selected_strategy && items.some(item => item.id === payload.selected_strategy)) {
      strategyId = payload.selected_strategy;
    } else if (!selectedSession && session?.strategy_id && (id !== restoredStrategySession || live(session))) {
      if (live(session) || !savedStrategy()) strategyId = session.strategy_id;
      restoredStrategySession = id;
    }
    if (!savedStrategy()) strategyId = "";
    options("strategy", items.map(item => [item.id, item.name]), "Choose an approved strategy");
    element("strategy").value = strategyId;
    const strategy = savedStrategy();
    text("strategy-summary", strategy?.summary || "");
    show("strategy-summary", Boolean(strategy?.summary));
    show("approved-preview", Boolean(strategy?.rule));
    if (strategy?.rule && changed("approved-rules", strategy.rule)) renderRule("approved-rules", strategy.rule);
    show("json-example", Boolean(payload?.strategy_example));
  }

  function renderChecks(checks) {
    const pairs = checks && typeof checks === "object" ? Object.entries(checks).slice(0, 12) : [];
    if (!changed("checks", pairs)) return;
    const output = element("signal-checks");
    output.replaceChildren(...pairs.flatMap(([key, value]) => {
      const detail = value === true ? "Pass" : value === false ? "Fail" : typeof value === "number" ? number(value) : value;
      if (typeof detail !== "string") return [];
      const row = make("div");
      row.append(make("dt", reason(key)), make("dd", detail));
      return [row];
    }));
    show("signal-checks", output.children.length > 0);
  }

  function decisionReason(decision) {
    const label = reason(decision.reason);
    if (!labels.ruleSkip[decision.reason]) return label;
    const details = Object.entries(decision.checks || {}).flatMap(([name, value]) => {
      if (value === false) return [name];
      if (value === "Unavailable") return [name + " (unavailable)"];
      return [];
    });
    return [label, ...details].join(" · ");
  }

  function renderSession(session) {
    applyConfig(session);
    const observation = !selectedSession ? payload?.observation : null;
    const active = Boolean(observation?.id) || live(session);
    const switching = observation?.status === "switching";
    const recovering = observation?.id && ["reconnecting", "waiting", "switching"].includes(observation.status);
    const paused = session.status === "paused";
    const waiting = !switching && session.status === "live" && session.book_waiting === true;
    const reopening = !switching && session.status === "live" && Boolean(session.market_reopens_at);
    const interrupted = recovering || paused || waiting || reopening;
    const title = switching ? "Switching instruments" : waiting ? "Waiting for quotes" : reopening ? "Market break"
      : recovering ? observation.status === "waiting" ? "Waiting to resume" : "Reconnecting"
      : paused ? "Observation paused" : status(session.status);
    text("state", title);
    element("state").className = "status-pill " + (interrupted ? "caution" : session.status === "live" ? "ready" : "neutral");
    text("session-caption", session.started_at ? [mode(session.mode), "Started " + instant(session.started_at) + " " + zoneLabel].join(" · ")
      : "Start observation or run a replay.");
    text("session-contract", session.instrument_name || session.contract || "—");
    element("session-contract").title = session.contract || "";
    text("session-strategy", session.strategy_name || session.strategy?.name ||
      (session.mode === "demo" ? "Breakout sample" : session.session_id ? "Archived breakout preset" : "—"));
    text("bars-ready", number(session.bars_ready));
    text("last-event", session.last_at ? instant(session.last_at) + " " + zoneLabel : "—");
    const decision = session.recommendation;
    const setup = !interrupted && decision?.action === "enter";
    const isFreshSetup = setup && active && session.recommendation_fresh === true;
    const setupLabel = isFreshSetup ? side(decision.side) + " setup" : setup ? "Previous " + side(decision.side).toLowerCase() + " setup" : "";
    const signal = interrupted ? title : setupLabel || labels.actions[decision?.action];
    text("signal-label", signal || (active ? "Waiting for the next setup" : "Waiting for a session"));
    const details = reopening ? [`Scheduled reopen ${instant(session.market_reopens_at)} ${zoneLabel}. Observation resumes with the next verified trade.`]
      : recovering && !waiting ? [observation.message, ...(paused ? [session.status_message] : [])]
      : interrupted ? [session.status_message] : decision
      ? [decision.at ? instant(decision.at) + " " + zoneLabel : "", reason(decision.reason),
        Number.isFinite(decision.price) ? number(decision.price) : ""] : [session.status_message];
    text("signal-reason", details.filter(Boolean).join(" · "));
    element("signal").dataset.tone = interrupted || decision?.action === "skip" ? "warning" : isFreshSetup ? "positive" : "neutral";
    renderChecks(interrupted ? null : decision?.checks);
    text("feed-note", session.status_message || "");
    show("feed-note", Boolean(decision && session.status_message && !interrupted));

    const position = session.open_position;
    show("position", Boolean(position));
    if (position) {
      text("position-title", session.status === "live" ? "Open simulated position" : "Unresolved simulated position");
      text("position-label", [side(position.side), number(position.contracts) + " contracts", instant(position.entry_at) + " " + zoneLabel].join(" · "));
      for (const name of ["entry", "stop", "target"]) text("position-" + name, number(position[name + "_price"]));
    }
    const metrics = session.metrics || {};
    text("net-pnl", money(metrics.net_pnl));
    element("net-pnl").className = tone(metrics.net_pnl);
    text("closed-trades", number(metrics.closed_trades));
    text("win-loss", number(metrics.wins) + " / " + number(metrics.losses));
    text("skipped", number(metrics.skipped));
    renderTable();
  }

  function row(values) {
    const result = make("tr");
    for (const value of values) {
      const cell = make("td", typeof value === "string" ? value : value.text);
      if (value.reason) cell.dataset.shadowReason = "";
      if (value.tone) cell.className = value.tone;
      if (value.button) cell.append(value.button);
      result.append(cell);
    }
    return result;
  }

  function archiveButton(summary) {
    const id = sessionId(summary);
    const button = make("button", id === selectedSession ? "Viewing" : "View");
    button.type = "button";
    button.className = "secondary-button";
    button.disabled = !id || id === selectedSession;
    button.setAttribute("aria-label", "View " + mode(summary.mode) + " session from " + instant(summary.started_at));
    button.addEventListener("click", () => selectSession(id));
    return button;
  }

  function renderTable() {
    if (activeTable === "trades") {
      show("row-count", false);
      return;
    }
    const session = payload?.session || {};
    const data = records(session[activeTable]);
    const displayed = activeTable === "history" ? data.slice(0, maxRows) : data.slice(-maxRows).reverse();
    if (changed("table-" + activeTable, [displayed, selectedSession, displayClock])) {
      const rows = displayed.map(item => {
        if (activeTable === "decisions") return row([instant(item.at), labels.actions[item.action] || reason(item.action),
          side(item.side), number(item.price), {text: decisionReason(item), reason: true}]);
        return row([instant(item.started_at), item.contract || "—", mode(item.mode), status(item.status),
          number(item.metrics?.closed_trades), {text: money(item.metrics?.net_pnl), tone: tone(item.metrics?.net_pnl)},
          {text: "", button: archiveButton(item)}]);
      });
      const container = element({decisions: "decision-rows", history: "history-rows"}[activeTable]);
      if (rows.length) container.replaceChildren(...rows);
      else {
        const empty = make("tr");
        const cell = make("td", {decisions: "No decisions yet.", history: "No archived sessions yet."}[activeTable]);
        cell.colSpan = {decisions: 5, history: 7}[activeTable];
        empty.append(cell);
        container.replaceChildren(empty);
      }
    }
    show("row-count", data.length > maxRows);
    text("row-count", data.length > maxRows ? `Showing the latest ${number(maxRows)} of ${number(data.length)}.` : "");
  }

  function selectTable(name) {
    activeTable = name;
    for (const tab of tableNames) {
      const on = tab === name;
      show(tab, on);
      element("show-" + tab).setAttribute("aria-pressed", String(on));
    }
    renderTable();
    notifyJournal();
  }

  function notifyJournal() {
    const session = payload?.session;
    const revision = [sessionId(session), session?.metrics?.closed_trades].join(":");
    const signal = [activeTable, selectedSession, revision].join(":");
    if (journalSignal === signal) return;
    journalSignal = signal;
    document.dispatchEvent(new CustomEvent("nq:shadow-journal", {detail: {session: selectedSession, revision}}));
  }

  function showWelcome(identity) {
    const key = identity?.registration;
    const dialog = element("welcome");
    if (!key || !visible() || dialog.open || welcomed.has(key) || typeof dialog.showModal !== "function") return;
    const storageKey = "nq-shadow-plan-welcome:" + key;
    try { if (window.localStorage.getItem(storageKey)) return; }
    catch { /* In-memory tracking also works with private browsing. */ }
    dialog.showModal();
    welcomed.add(key);
    try { window.localStorage.setItem(storageKey, "seen"); }
    catch { /* Avoid showing the modal again during this page session. */ }
  }

  function renderAuthNote() {
    const auth = payload?.auth || {};
    const connected = auth.status === "connected";
    const opening = busy.ai === "ai/connect";
    const unavailable = !connected && auth.available === false;
    let message = auth.message || "Sign in to draft strategies or request AI reviews.";
    if (opening) message = "Opening ChatGPT sign-in…";
    else if (!connected && signInError) message = signInError;
    else if (unavailable) message = "Restart Tickspan from the updated project folder, then reload this page to enable ChatGPT sign-in.";
    else if (connected && !auth.message) message = auth.provider === "api"
      ? "Strategy drafts and reviews use separate OpenAI API billing."
      : "Eligible drafts and reviews use your ChatGPT plan or available credits.";
    text("auth-note", message);
    element("auth-note").dataset.error = String(!connected && !opening && Boolean(signInError || unavailable));
  }

  function renderAuth() {
    const auth = payload?.auth || {};
    const signedIn = auth.status === "connected";
    const apiKey = signedIn && auth.provider === "api";
    const entries = records(auth.registrations).filter(item => item.registration);
    options("registration", entries.map(item => [item.registration, item.label || item.email || item.name || "ChatGPT account"]),
      "New ChatGPT sign-in", auth.status === "consent_required" ? auth.identity?.registration || "" : "");
    show("registration-wrap", !signedIn && entries.length > 0);
    show("connect", !signedIn);
    show("use-api-key", !signedIn && auth.api_key_available === true);
    show("identity", signedIn);
    show("disconnect", signedIn);
    show("review-form", signedIn);
    show("manage-usage", !apiKey);
    text("identity", apiKey ? "OpenAI API" : auth.identity?.email || auth.identity?.name || "ChatGPT account");
    text("connect", auth.status === "consent_required" ? "Allow ChatGPT plan usage" : "Continue with ChatGPT");
    text("auth-status", apiKey ? "Using OpenAI API" : signedIn ? "Using ChatGPT plan" : "Optional");
    element("auth-status").className = "status-pill " + (signedIn ? "ready" : "neutral");
    if (signedIn) signInError = "";
    renderAuthNote();

    const models = records(payload?.models).filter(item => item.id && item.name);
    options("model", models.map(item => [item.id, item.name]), "Use an available model",
      models.some(item => item.id === "gpt-6.2-sol") ? "gpt-6.2-sol" : "");
    const account = records(payload?.journal_accounts).filter(item => item.key && item.label);
    const canCompare = signedIn && payload.session.contract?.startsWith("CON.") && account.length > 0;
    if (!canCompare) element("include-journal").checked = false;
    const accountDefault = account.find(item => item.current)?.key || (account.length === 1 ? account[0].key : "");
    options("review-account", account.map(item => [item.key, item.label]), "Choose a journal account", accountDefault);
    show("include-wrap", canCompare);
    show("review-account-wrap", canCompare && element("include-journal").checked);
    if (signedIn && !apiKey) showWelcome(auth.identity);
  }

  function evidenceLabel(id, item) {
    if (!item || typeof item !== "object") return id;
    const time = item.at || item.entry_at || item.exit_at;
    const details = [time ? instant(time) + " " + zoneLabel : "", item.side || item.direction,
      item.reason ? reason(item.reason) : "", Number.isFinite(item.net_pnl) ? money(item.net_pnl) : ""].filter(Boolean);
    return details.length ? id + " · " + details.join(" · ") : id;
  }

  function renderReview(review) {
    show("review-result", Boolean(review?.summary));
    if (!review?.summary || !changed("review", [review, displayClock])) return;
    text("review-summary", review.summary);
    text("review-model", review.model || "");
    const evidence = Array.isArray(review.evidence)
      ? Object.fromEntries(review.evidence.filter(item => item.id).map(item => [item.id, item])) : (review.evidence || {});
    const ids = Object.keys(evidence);
    const sample = review.sample_counts || {};
    const sampled = (prefix, total, label) => Number.isFinite(total) ? number(ids.filter(id => id.startsWith(prefix)).length)
      + " of " + number(total) + " " + label + " supplied" : "";
    const scope = [review.journal_included ? number(review.journal_trade_count) + " matching broker journal fills" : "Shadow evidence only",
      sampled("S", sample.shadow_trades_available, "shadow trades"), sampled("D", sample.decisions_available, "decisions")];
    if (review.journal_included) scope.push(sampled("J", sample.journal_fills_available, "broker fills"));
    text("review-scope", scope.filter(Boolean).join(" · "));
    show("review-scope", true);
    element("review-findings").replaceChildren(...records(review.findings).slice(0, 15).map(finding => {
      const item = make("li");
      item.className = "shadow-finding";
      item.append(make("h4", labels.findings[finding.kind] || "Finding"), make("p", finding.observation || ""));
      if (finding.next_test) item.append(make("p", "Suggested test · " + finding.next_test));
      if (finding.evidence_ids?.length) {
        const sources = make("details");
        const list = make("ul");
        list.append(...records(finding.evidence_ids).map(id => make("li", evidenceLabel(id, evidence[id]))));
        sources.append(make("summary", "Evidence · " + finding.evidence_ids.join(", ")), list);
        item.append(sources);
      }
      return item;
    }));
  }

  function controls() {
    const connected = payload?.auth?.status === "connected";
    const active = observing();
    const configuring = Boolean(payload) && !selecting && !selectedSession && !active && !busy.session && !busy.strategy;
    const approved = configuring && Boolean(savedStrategy());
    element("strategy").disabled = !configuring;
    element("rule-fields").disabled = !approved;
    element("replay-fields").disabled = !approved;
    element("start").disabled = !approved || !payload?.connection?.available;
    element("demo").disabled = !configuring;
    element("draft").disabled = !connected || Boolean(busy.ai || busy.strategy) || !element("description").value.trim();
    text("draft", payload?.auth?.provider === "api" ? "Draft with OpenAI" : "Draft with ChatGPT");
    show("draft-sign-in", !connected);
    element("approve").disabled = !draft || !element("draft-name").value.trim() || Boolean(busy.strategy || busy.ai);
    element("json-preview").disabled = !payload || Boolean(busy.strategy || busy.ai) || !element("json").value.trim();
    element("description").disabled = busy.ai === "strategy/draft";
    element("answers").disabled = busy.ai === "strategy/draft";
    element("draft-name").disabled = busy.strategy === "strategy/save";
    show("stop", active && !selectedSession);
    element("stop").disabled = selecting || Boolean(busy.session);
    const connection = payload?.connection;
    text("source", !savedStrategy() ? "Approve a strategy to start observation or replay."
      : connection?.available ? (connection.symbol || connection.contract || "TopstepX") + " · Follows the chart instrument"
      : "Connect TopstepX for live data or replay a local recording.");
    element("connect").disabled = Boolean(busy.ai);
    for (const field of ["use-api-key", "disconnect", "models", "model", "include-journal", "review-account", "registration"]) {
      element(field).disabled = Boolean(busy.ai);
    }
    const session = payload?.session;
    const comparable = records(session?.trades).length || records(session?.decisions).length;
    const accountNeeded = element("include-journal").checked && !element("review-account").value;
    element("review").disabled = selecting || !connected || !sessionId(session) || !comparable || accountNeeded || Boolean(busy.ai);
  }

  function render(next) {
    if (!next?.session || !next.auth) return;
    const before = sessionId(payload?.session);
    payload = next;
    if (before !== sessionId(payload.session)) element("include-journal").checked = false;
    show("archive-bar", Boolean(selectedSession));
    show("journal-archive", Boolean(selectedSession));
    renderSession(payload.session);
    renderStrategies();
    renderAuth();
    renderReview(payload.review);
    controls();
    notifyJournal();
  }

  function cancelRead() {
    read?.abort();
    read = null;
  }

  function schedule() {
    if (timer !== null) window.clearTimeout(timer);
    timer = visible() && !busy.session ? window.setTimeout(refresh,
      observing() ? 750 : 4000) : null;
  }

  async function refresh() {
    if (!visible() || read || busy.session) return;
    const controller = new AbortController();
    read = controller;
    const deadline = window.setTimeout(() => controller.abort(), 6000);
    const query = selectedSession ? "?" + new URLSearchParams({session: selectedSession}) : "";
    try {
      const next = await api("shadow" + query, undefined, controller.signal);
      if (read === controller) {
        if (selecting) feedback();
        selecting = false;
        render(next);
      }
    } catch (error) {
      if (read === controller && (!payload || selecting)) {
        feedback(controller.signal.aborted ? "Shadow status did not load in time." : error.message || "Cannot load Shadow.", true);
      } else if (read === controller && live(payload?.session)) {
        renderSession({...payload.session, recommendation_fresh: false});
        text("state", "Updates unavailable");
        element("state").className = "status-pill neutral";
        text("feed-note", "Waiting for the Shadow status to refresh.");
        show("feed-note", true);
      }
    } finally {
      window.clearTimeout(deadline);
      if (read === controller) {
        read = null;
        schedule();
      }
    }
  }

  function selectSession(id) {
    if (busy.session || busy.ai) return;
    selectedSession = id;
    selecting = true;
    feedback("Loading the selected session…");
    cancelRead();
    if (id) selectTable("trades");
    show("archive-bar", Boolean(id));
    show("journal-archive", Boolean(id));
    controls();
    void refresh();
  }

  async function connectChatGPT() {
    if (busy.ai) return;
    signInError = "";
    if (payload?.auth?.available === false) {
      renderAuthNote();
      return;
    }
    busy.ai = "ai/connect";
    controls();
    renderAuthNote();
    const controller = new AbortController();
    const deadline = window.setTimeout(() => controller.abort(), 6000);
    try {
      const registration = element("registration").value;
      const next = await api("shadow/ai/connect", registration ? {registration} : {}, controller.signal);
      let url;
      try { url = new URL(next?.url); }
      catch { /* Display the same safe error for malformed and untrusted URLs. */ }
      if (url?.origin !== "https://auth.openai.com" || url.username || url.password) {
        signInError = "The ChatGPT sign-in address could not be verified. Reload Tickspan and try again.";
        return;
      }
      try { window.sessionStorage?.setItem(strategyDraftStorage, element("description").value); }
      catch { /* Browser storage may be unavailable. */ }
      window.location.assign(url.href);
    } catch (error) {
      signInError = error?.server ? error.message
        : "Tickspan could not start ChatGPT sign-in. Check that the dashboard is running, then try again.";
    } finally {
      window.clearTimeout(deadline);
      busy.ai = null;
      controls();
      renderAuthNote();
      schedule();
    }
  }

  async function perform(lane, path, data, message) {
    if (busy[lane]) return;
    busy[lane] = path;
    controls();
    feedback(message);
    if (lane === "session") {
      cancelRead();
      schedule();
    }
    const stop = path === "stop" ? new AbortController() : null;
    const deadline = stop ? window.setTimeout(() => stop.abort(), 8000) : null;
    let checkStop = false;
    try {
      const input = typeof data === "function" ? await data() : data;
      const next = await api("shadow/" + path, input, stop?.signal);
      if (path === "strategy/draft" || path === "strategy/preview") {
        renderDraft(next.draft, input.description || "", path === "strategy/draft" ? "description" : "json");
        feedback();
        return;
      }
      if (path === "strategy/save") {
        strategyId = next.selected_strategy || strategyId;
        draft = null;
        show("draft-result", false);
      }
      cancelRead();
      if (!selectedSession || sessionId(next?.session) === selectedSession) render(next);
      else void refresh();
      feedback(path === "strategy/save" ? "Strategy approved and saved." : stop ? "Observation stopped." : "");
    } catch (error) {
      checkStop = Boolean(stop);
      feedback(stop?.signal.aborted ? "Could not confirm the stop. Refreshing Shadow status."
        : error.message || "The Shadow request could not be completed.", true);
    } finally {
      if (deadline !== null) window.clearTimeout(deadline);
      busy[lane] = null;
      controls();
      schedule();
      if (checkStop) void refresh();
    }
  }

  try {
    const description = window.sessionStorage?.getItem(strategyDraftStorage);
    if (description) element("description").value = description;
    window.sessionStorage?.removeItem(strategyDraftStorage);
  } catch { /* Drafting still works without browser storage. */ }
  function changeSource(field) {
    if (draft?.origin === field) {
      draft = null;
      show("draft-result", false);
    }
    controls();
  }
  for (const field of ["description", "json"]) element(field).addEventListener("input", () => changeSource(field));
  element("draft-name").addEventListener("input", controls);
  element("strategy").addEventListener("change", () => {
    strategyId = element("strategy").value;
    renderStrategies();
    controls();
  });
  element("author").addEventListener("submit", event => {
    event.preventDefault();
    if (element("draft").disabled) return;
    const input = element("description").value.trim();
    const answers = element("answers").value.trim();
    const questions = element("questions").children;
    const clarification = [...questions].map(item => item.textContent).join("\n");
    const description = !answers || element("clarifications").hidden ? input
      : input + "\n\nClarification questions\n" + clarification + "\n\nMy answers\n" + answers;
    if (description.length > 8000) return feedback("Keep the strategy description and answers under 8,000 characters.", true);
    const model = element("model").value;
    void perform("ai", "strategy/draft", {description, consent: true, ...(model ? {model} : {})}, "Drafting strategy rules…");
  });
  element("json-example").addEventListener("click", () => {
    const sample = payload?.strategy_example;
    if (sample) element("json").value = JSON.stringify(sample, null, 2);
    changeSource("json");
  });
  element("json-form").addEventListener("submit", event => {
    event.preventDefault();
    if (element("json-preview").disabled) return;
    let rule;
    try { rule = JSON.parse(element("json").value); }
    catch { return feedback("Enter valid strategy JSON.", true); }
    void perform("strategy", "strategy/preview", {rule}, "Validating strategy rules…");
  });
  element("save-strategy").addEventListener("submit", event => {
    event.preventDefault();
    if (element("approve").disabled || !draft) return;
    const {rule, description} = draft;
    void perform("strategy", "strategy/save", {name: element("draft-name").value.trim(), rule, description}, "Saving approved rules…");
  });

  element("rules").addEventListener("submit", event => {
    event.preventDefault();
    const settings = config();
    if (settings && !element("start").disabled) {
      void perform("session", "start", {strategy_id: strategyId, config: settings, expected_contract: payload.connection.contract}, "Starting observation…");
    }
  });
  element("demo").addEventListener("click", () => void perform("session", "demo", {}, "Running the breakout sample…"));
  element("stop").addEventListener("click", () => {
    const id = sessionId(payload?.session);
    if (observing()) {
      const observation = payload?.observation?.id;
      void perform("session", "stop", observation ? {observation_id: observation} : {session_id: id},
        "Stopping observation…");
    }
  });
  element("replay-form").addEventListener("submit", event => {
    event.preventDefault();
    const settings = config();
    const file = element("file").files?.[0];
    const contract = element("contract").value.trim();
    const tickSize = element("tick-size").valueAsNumber;
    const tickValue = element("tick-value").valueAsNumber;
    if (!settings || !file || element("replay-fields").disabled) return;
    if (file.size > maxReplayBytes) { feedback("Choose a replay file up to 8 MiB.", true); return; }
    if (!contract) { feedback("Enter the contract represented by the recorded trades.", true); return; }
    const selected = strategyId;
    void perform("session", "replay", async () => ({text: await file.text(), strategy_id: selected, config: settings, contract,
      tick_size: tickSize, tick_value: tickValue}), "Replaying recorded trades…");
  });

  for (const tab of tableNames) element("show-" + tab).addEventListener("click", () => selectTable(tab));
  try { setDisplayClock(window.localStorage.getItem(clockPreference)); }
  catch { setDisplayClock("ny"); }
  element("time-zone").addEventListener("change", () => {
    setDisplayClock(element("time-zone").value);
    try { window.localStorage.setItem(clockPreference, displayClock); }
    catch { /* Keep the current display if storage is unavailable. */ }
  });
  element("current").addEventListener("click", () => selectSession(""));
  element("journal-current").addEventListener("click", () => {
    selectSession("");
    element("show-trades").focus?.();
  });
  element("connect").addEventListener("click", connectChatGPT);
  element("disconnect").addEventListener("click", () => void perform("ai", "ai/disconnect", {}, "Disconnecting ChatGPT…"));
  element("use-api-key").addEventListener("click", () => void perform("ai", "ai/api-key", {}, "Connecting OpenAI API…"));
  element("models").addEventListener("click", () => void perform("ai", "ai/models", {}, "Finding eligible models…"));
  element("include-journal").addEventListener("change", () => { renderAuth(); controls(); });
  element("review-account").addEventListener("change", controls);
  element("review-form").addEventListener("submit", event => {
    event.preventDefault();
    if (element("review").disabled) return;
    const input = {consent: true, session_id: sessionId(payload.session)};
    if (element("model").value) input.model = element("model").value;
    if (element("include-journal").checked) {
      input.include_journal = true;
      input.journal_account = element("review-account").value;
    }
    void perform("ai", "review", input, "Generating the AI review…");
  });
  element("welcome-close").addEventListener("click", () => element("welcome").close());

  function visibility() {
    if (!visible()) {
      cancelRead();
      schedule();
    } else void refresh();
  }
  document.addEventListener("nq:page-change", visibility);
  document.addEventListener("visibilitychange", visibility);
  document.addEventListener("DOMContentLoaded", visibility, {once: true});
  element("connect").disabled = false;
})();
