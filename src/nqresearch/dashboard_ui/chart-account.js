"use strict";

(() => {
  const metrics = document.querySelector("[data-chart-account-metrics]");
  const toggle = document.querySelector("[data-chart-account-toggle]");
  if (!metrics || !toggle) return;

  const value = name => metrics.querySelector(`[data-chart-account-value="${name}"]`);
  const balance = value("balance");
  const realized = value("pnl");
  const open = value("open");
  const dll = value("dll");
  const openItem = metrics.querySelector("[data-chart-account-open]");
  const dllItem = metrics.querySelector("[data-chart-account-dll]");
  const form = document.getElementById("settings-chart-dll-form");
  const amount = document.getElementById("settings-chart-dll-amount");
  const save = document.getElementById("settings-chart-dll-save");
  const clear = document.getElementById("settings-chart-dll-clear");
  const accountLabel = document.getElementById("settings-chart-dll-account");
  const feedback = document.getElementById("settings-chart-dll-feedback");
  const hiddenKey = "nq-chart-account:hidden";
  const dllPrefix = "nq-chart-account:dll:";
  const formatters = new Map();
  const memory = new Map();
  const lastImportClock = new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeStyle: "short"});
  const pnlNote = "Recorded session gains and losses net of fees. The TopstepX session starts at 5 PM CT.";
  let account = null;
  let context = "";
  let scope = "";
  let financials = null;
  let displayedThrough;
  let dllKey = null;
  let dllAmount = null;
  let hidden = stored(hiddenKey) === "1";

  function stored(key) {
    if (memory.has(key)) return memory.get(key);
    try { return window.localStorage.getItem(key); }
    catch { return null; }
  }

  function write(key, value) {
    try {
      if (value === null) window.localStorage.removeItem(key);
      else window.localStorage.setItem(key, value);
      memory.delete(key);
      return true;
    } catch {
      memory.set(key, value);
      return false;
    }
  }

  function cash(number, code, signed = false) {
    if (!Number.isFinite(number) || !/^[A-Z]{3}$/.test(code || "")) return "—";
    const key = code + (signed ? "+" : "");
    if (!formatters.has(key)) formatters.set(key, new Intl.NumberFormat(undefined, {
      style: "currency", currency: code, signDisplay: signed ? "exceptZero" : "auto",
    }));
    return formatters.get(key).format(number);
  }

  function text(element, content) {
    if (element && element.textContent !== content) element.textContent = content;
  }

  function paintPnl(element, number, code) {
    if (!element) return;
    text(element, cash(number, code, true));
    const tone = number > 0 ? "positive" : number < 0 ? "negative" : "";
    if (element.dataset.tone !== tone) element.dataset.tone = tone;
  }

  function renderVisibility() {
    metrics.hidden = hidden;
    toggle.setAttribute("aria-expanded", String(!hidden));
    toggle.title = hidden ? "Show account metrics" : "Hide account metrics";
  }

  function renderOpen() {
    if (!openItem || hidden) return;
    const summary = window.nqPositionPnl?.openUsd?.();
    const sameChart = Boolean(account && summary && summary.context === context);
    openItem.hidden = !sameChart;
    if (sameChart) paintPnl(open, summary.value, "USD");
  }

  function readDll() {
    const saved = dllKey === null ? NaN : Number(stored(dllKey));
    dllAmount = Number.isFinite(saved) && saved > 0 ? saved : null;
    dllItem.hidden = dllAmount === null;
    if (dllAmount !== null) text(dll, cash(dllAmount, "USD"));
    if (form) {
      amount.value = dllAmount === null ? "" : String(dllAmount);
      clear.disabled = dllAmount === null;
    }
  }

  function changeDllAccount(key, nextAccount) {
    if (dllKey === key) return;
    dllKey = key;
    if (form) {
      text(accountLabel, key ? "TopstepX account " + nextAccount : "Connect a TopstepX account to set a limit.");
      amount.disabled = save.disabled = key === null;
      text(feedback, "");
    }
    readDll();
  }

  function update(state, online) {
    const snapshot = online && state?.snapshot;
    const platform = snapshot ? state.platform : null;
    account = snapshot?.account ?? null;
    const revision = state?.connection_revision;
    const nextScope = account === null ? "" : JSON.stringify([platform, account, revision]);
    if (scope !== nextScope) {
      scope = nextScope;
      financials = null;
      changeDllAccount(platform === "topstepx" && account !== null ? dllPrefix + account : null, account);
    }
    context = nextScope ? JSON.stringify([platform, account, snapshot.instrument, revision]) : "";
    const incoming = state?.account_financials;
    if (account !== null && incoming?.account === account && incoming?.connection_revision === revision) financials = incoming;
    const currency = snapshot?.currency ?? financials?.currency ?? null;
    text(balance, cash(snapshot?.balance ?? financials?.balance, currency));
    paintPnl(realized, financials?.realized_pnl, currency);
    const through = financials?.realized_through ?? null;
    if (displayedThrough !== through) {
      displayedThrough = through;
      const imported = Date.parse(through);
      realized.title = !Number.isFinite(imported) ? pnlNote : pnlNote + " History verified through " + lastImportClock.format(imported) + ".";
    }
    renderOpen();
  }

  if (form) {
    form.addEventListener("submit", event => {
      event.preventDefault();
      if (!dllKey || !form.reportValidity()) return;
      const limit = amount.valueAsNumber;
      if (!Number.isFinite(limit) || limit <= 0) return;
      const saved = write(dllKey, String(limit));
      readDll();
      text(feedback, saved ? "Display limit saved for this account." : "Display limit set for this window.");
    });
    clear.addEventListener("click", () => {
      if (!dllKey) return;
      write(dllKey, null);
      readDll();
      text(feedback, "Display limit cleared.");
    });
  }

  toggle.addEventListener("click", () => {
    hidden = !hidden;
    write(hiddenKey, hidden ? "1" : null);
    renderVisibility();
    renderOpen();
  });
  window.addEventListener("storage", event => {
    if (event.key === null || event.key === hiddenKey) {
      hidden = stored(hiddenKey) === "1";
      renderVisibility();
      renderOpen();
    }
    if (event.key === null || event.key === dllKey) readDll();
  });
  document.addEventListener("nq:position-pnl-change", renderOpen);

  renderVisibility();
  window.nqChartAccount = {update};
})();
