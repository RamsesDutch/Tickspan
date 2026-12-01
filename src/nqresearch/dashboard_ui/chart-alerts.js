"use strict";

(() => {
  const storageKey = "nq-local-chart-alerts";
  const dismissedSoundKey = "nq-local-chart-alert-sound-dismissed";
  const maxAlerts = 64;
  const freshFor = 15000;
  const prices = window.nqChartPrices;
  const audio = window.nqAlertAudio;
  const chart = document.getElementById("market-workstation-chart");
  if (!chart || !prices) return;
  let storageAvailable = true;

  const element = (tag, label, className) => {
    const node = document.createElement(tag);
    if (label) node.textContent = label;
    if (className) node.className = className;
    return node;
  };
  const validPrice = value => Number.isFinite(value) && value > 0;
  const modeOf = alert => alert.mode || "cross";
  const soundOf = alert => alert.sound === false || alert.sound === "silent" ? null
    : alert.sound === "uploaded" ? "uploaded" : "default";
  const safeAlert = alert => alert && typeof alert.id === "string" && typeof alert.contract === "string"
    && (typeof alert.target === "string" && typeof alert.targetLabel === "string" || validPrice(alert.price))
    && ["above", "below"].includes(alert.direction) && ["cross", "close"].includes(modeOf(alert))
    && (!alert.interval || /^[1-9][0-9]{0,3}(s|m|h|d|w|mo)$/.test(alert.interval))
    && (alert.fired === null || Number.isFinite(alert.fired));

  function loadAlerts(fallback) {
    if (!storageAvailable) return fallback;
    try {
      const stored = JSON.parse(window.localStorage.getItem(storageKey) || "[]");
      return Array.isArray(stored) ? stored.filter(safeAlert).slice(-maxAlerts) : [];
    } catch {
      return fallback;
    }
  }

  let alerts = loadAlerts([]);
  let source = null;
  let previous = null;
  let forming = null;
  const pendingCloses = new Map();
  let context = null;
  let active = null;
  let notice = null;
  let banner = null;
  let dialog = null;
  let components = null;
  let observationRevision = 0;

  function saveAlerts(next) {
    alerts = next;
    try {
      if (storageAvailable) window.localStorage.setItem(storageKey, JSON.stringify(alerts));
    } catch {
      storageAvailable = false;
    }
    context?.changed();
  }

  function currentTargets() {
    return new Map((context?.lines() ?? []).map(line => [line.id, line]));
  }

  function findTarget(id, targets) {
    return id ? targets.get(id) || context?.line?.(id) : null;
  }

  function describe(alert, tickSize, line) {
    const verb = modeOf(alert) === "close" ? "Close " : "Cross ";
    const level = alert.target ? line?.label || alert.targetLabel : prices.format(alert.price, tickSize);
    return verb + alert.direction + " " + level + (alert.interval ? " · " + alert.interval : "");
  }

  function renderList() {
    if (!dialog?.open || !active) return;
    const own = alerts.filter(alert => alert.contract === active.contract);
    const targets = currentTargets();
    components.list.replaceChildren(...own.reverse().map(alert => {
      const item = element("li");
      const line = findTarget(alert.target, targets);
      const kind = soundOf(alert);
      const soundLabel = kind === "uploaded" ? audio?.sound()?.name || "Default chime" : kind === null ? "Silent" : "";
      const label = element("span", describe(alert, active.tickSize, line) + (soundLabel ? " · " + soundLabel : ""));
      const waiting = alert.interval && alert.interval !== active.interval ? "Open " + alert.interval
        : alert.target && !line ? "Line unavailable" : "Watching";
      const status = element("span", alert.fired === null ? waiting : "Triggered", "chart-alert-state");
      const remove = element("button", "Remove", "secondary-button");
      remove.type = "button";
      remove.setAttribute("aria-label", "Remove alert: " + label.textContent);
      remove.addEventListener("click", () => {
        if (notice?.id === alert.id) dismissNotice();
        else if (alert.fired !== null) dismissSound(alert.id);
        saveAlerts(loadAlerts(alerts).filter(other => other.id !== alert.id));
        renderList();
        components.add.focus();
      });
      item.append(label, status, remove);
      return item;
    }));
    components.empty.hidden = own.length > 0;
    components.add.disabled = alerts.length >= maxAlerts;
    components.limit.hidden = !components.add.disabled;
  }

  function renderBanner() {
    if (!notice || notice.contract !== source?.contract) {
      if (banner) banner.hidden = true;
      return;
    }
    if (!banner) {
      banner = element("div", "", "chart-alert-notice");
      banner.setAttribute("role", "status");
      chart.prepend(banner);
    }
    const label = element("strong", "Price alert", "chart-alert-title");
    const mark = prices.format(notice.mark, source.tickSize);
    const target = prices.format(notice.level, source.tickSize);
    const subject = modeOf(notice) === "close" ? notice.interval + " candle closed" : "Last " + mark + " crossed";
    const line = notice.target ? findTarget(notice.target, currentTargets()) : null;
    const level = notice.target ? (line?.label || notice.targetLabel) + " at " + target : target;
    const text = element("span", subject + " " + notice.direction + " " + level
      + (modeOf(notice) === "close" ? " at " + mark : "") + ".");
    const close = element("button", "Dismiss", "secondary-button");
    close.type = "button";
    close.addEventListener("click", dismissNotice);
    banner.hidden = false;
    banner.replaceChildren(label, text, close);
  }

  function syncPriceInput() {
    const fixed = !components.target.value;
    components.priceLabel.hidden = !fixed;
    components.price.disabled = !fixed;
    components.price.setCustomValidity("");
  }

  function updateSoundChoices(chooseDefault = false) {
    if (!components) return;
    const uploaded = audio?.sound();
    const options = [["default", "Default chime"], ["silent", "Silent"]];
    if (uploaded) options.splice(1, 0, ["uploaded", uploaded.name]);
    const selected = chooseDefault ? uploaded ? "uploaded" : "default" : components.sound.value;
    components.sound.replaceChildren(...options.map(([value, label]) => {
      const option = element("option", label);
      option.value = value;
      return option;
    }));
    components.sound.value = options.some(([value]) => value === selected) ? selected : "default";
  }

  function submit(event) {
    event.preventDefault();
    if (!active || active.contract !== source?.contract || active.interval !== (context?.interval() ?? null)) return;
    alerts = loadAlerts(alerts);
    if (alerts.length >= maxAlerts) return;
    const targets = currentTargets();
    const target = targets.get(components.target.value);
    if (components.target.value && !target) return;
    const price = target ? null : components.price.valueAsNumber;
    const condition = components.direction.value;
    const direction = condition.replace(/^close-/, "");
    const mode = condition.startsWith("close-") ? "close" : "cross";
    const interval = (target?.timeframe || mode === "close") ? active.interval : null;
    if (!["above", "below"].includes(direction) || (mode === "close" && !interval)) return;
    if (!target && !prices.aligned(price, active.tickSize)) {
      components.price.setCustomValidity("Enter a positive price aligned to the contract's tick size.");
      components.price.reportValidity();
      return;
    }
    const sound = components.sound.value;
    if (!["default", "uploaded", "silent"].includes(sound)) return;
    const existing = alerts.find(alert => alert.contract === active.contract && alert.direction === direction
        && (target ? findTarget(alert.target, targets)?.id === target.id : !alert.target) && alert.price === price
        && modeOf(alert) === mode && (alert.interval || null) === interval && alert.fired === null);
    if (sound !== "silent") void audio?.enable();
    if (existing) {
      if (soundOf(existing) !== (sound === "silent" ? null : sound)) {
        saveAlerts(alerts.map(alert => alert.id === existing.id ? {...alert, sound} : alert));
        renderList();
      }
      return;
    }
    const id = window.crypto?.randomUUID?.() || Date.now() + "-" + Math.random();
    const next = {id, contract: active.contract, direction, price, mode, interval, sound, fired: null};
    if (target) {
      Object.assign(next, {target: target.id, targetLabel: target.label});
      if (previous) previous.levels.set(target.id, context?.level(target.id, previous.timestamp));
    }
    saveAlerts([...alerts, next]);
    renderList();
  }

  function buildDialog() {
    dialog = element("dialog", "", "chart-alert-dialog");
    dialog.setAttribute("aria-labelledby", "chart-alert-title");
    dialog.innerHTML = `<div class="dialog-content">
      <h2 id="chart-alert-title">Price alerts</h2>
      <form class="chart-alert-form">
        <label>Line<select name="target"></select></label>
        <label>Condition<select name="direction">
          <option value="above">Cross above</option><option value="below">Cross below</option>
          <option value="close-above">Candle closes above</option><option value="close-below">Candle closes below</option>
        </select></label>
        <label data-alert-price>Price<input name="price" type="number" inputmode="decimal" required></label>
        <label>Sound<select name="sound"></select></label>
        <button class="secondary-button" type="submit">Add alert</button>
      </form>
      <p class="chart-alert-help">Alerts fire once while this chart receives live trades. Candle alerts and moving lines use the selected timeframe.</p>
      <p class="chart-alert-limit chart-alert-help" hidden>Remove an alert to add another.</p>
      <ul class="chart-alert-list" aria-label="Alerts for this contract"></ul>
      <p class="chart-alert-empty chart-alert-help">No alerts for this contract.</p>
      <p class="chart-alert-help" data-alert-sound-status aria-live="polite" hidden></p>
      <div class="dialog-actions">
        <button class="secondary-button" type="button" data-alert-test>Test sound</button>
        <button class="secondary-button" type="button" data-alert-done>Done</button>
      </div>
    </div>`;
    document.body.append(dialog);
    const form = dialog.querySelector("form");
    components = {
      price: form.elements.price, direction: form.elements.direction, target: form.elements.target,
      sound: form.elements.sound, priceLabel: form.querySelector("[data-alert-price]"),
      add: form.querySelector('button[type="submit"]'), list: dialog.querySelector("ul"),
      empty: dialog.querySelector(".chart-alert-empty"), limit: dialog.querySelector(".chart-alert-limit"),
      soundStatus: dialog.querySelector("[data-alert-sound-status]"),
    };
    components.price.addEventListener("input", () => components.price.setCustomValidity(""));
    components.target.addEventListener("change", syncPriceInput);
    form.addEventListener("submit", submit);
    components.sound.addEventListener("change", () => {
      dialog.querySelector("[data-alert-test]").disabled = components.sound.value === "silent";
      components.soundStatus.hidden = true;
    });
    dialog.querySelector("[data-alert-test]").addEventListener("click", async () => {
      const kind = components.sound.value;
      const played = kind !== "silent" && await audio?.enable() && await audio.play(kind, false);
      components.soundStatus.textContent = played ? "Sound enabled in this window." : "Sound is unavailable in this window.";
      components.soundStatus.hidden = false;
    });
    dialog.querySelector("[data-alert-done]").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => {
      active?.returnFocus?.focus?.();
      active = null;
    });
  }

  function open({contract, price, returnFocus, targetId} = {}) {
    if (!source || source.contract !== contract || !prices.aligned(price, source.tickSize) || dialog?.open) return false;
    const lines = context?.lines() ?? [];
    if (targetId && !lines.some(({id}) => id === targetId)) return false;
    if (!dialog) buildDialog();
    active = {contract, tickSize: source.tickSize, returnFocus, interval: context?.interval() ?? null, lines};
    const choices = [{id: "", label: "Fixed price"}, ...active.lines];
    components.target.replaceChildren(...choices.map(({id, label}) => {
      const option = element("option", label);
      option.value = id;
      return option;
    }));
    components.target.value = targetId || "";
    updateSoundChoices(true);
    dialog.querySelector("[data-alert-test]").disabled = false;
    components.soundStatus.hidden = true;
    components.price.min = components.price.step = String(active.tickSize);
    components.price.value = String(price);
    syncPriceInput();
    const level = targetId && previous ? context?.level(targetId, previous.timestamp) : null;
    components.direction.value = previous?.price > (level ?? price) ? "below" : "above";
    dialog.querySelector("h2").textContent = "Price alerts · " + (source.instrument || contract);
    dialog.showModal();
    renderList();
    components.target.focus();
    return true;
  }

  function matching(mode, interval = context?.interval()) {
    return alerts.filter(alert => alert.contract === source?.contract && alert.fired === null
      && modeOf(alert) === mode && (!alert.interval || alert.interval === interval));
  }

  function withAlertLock(commit) {
    const locks = window.navigator?.locks;
    if (locks?.request && storageAvailable) locks.request(storageKey, commit).catch(commit);
    else commit();
  }

  function dismissNotice() {
    dismissSound(notice?.soundId);
    notice = null;
    renderBanner();
  }

  function dismissSound(id) {
    if (!id) return;
    audio?.stop?.(id);
    // Make cancellation visible before a queued relay can claim the alert.
    try { window.localStorage.setItem(dismissedSoundKey, id); }
    catch { /* The local player has already been stopped. */ }
    withAlertLock(() => {
      alerts = loadAlerts(alerts);
      if (alerts.some(alert => alert.id === id && !alert.soundDismissed)) {
        saveAlerts(alerts.map(alert => alert.id === id
          ? {...alert, soundPending: false, soundDismissed: true} : alert));
      }
    });
  }

  function playSound(alert) {
    void audio?.play(soundOf(alert), true, {id: alert.id, cancelled() {
      try { if (window.localStorage.getItem(dismissedSoundKey) === alert.id) return true; }
      catch { /* Use the local alert list if storage is unavailable. */ }
      return !loadAlerts(alerts).some(item => item.id === alert.id && !item.soundDismissed);
    }});
  }

  function relaySound() {
    if (!audio?.readyToPlay() || document.hidden || (context && !context.interval())) return;
    const eligible = alert => alert.soundPending && !alert.soundDismissed && alert.contract === source?.contract
      && Date.now() - alert.fired < 2000 && (!alert.interval || alert.interval === context?.interval());
    if (!alerts.some(eligible)) return;
    withAlertLock(() => {
      alerts = loadAlerts(alerts);
      const offer = alerts.find(eligible);
      if (!offer) return;
      saveAlerts(alerts.map(alert => alert.id === offer.id ? {...alert, soundPending: false} : alert));
      playSound(offer);
    });
  }

  function notify(matches, mark, now) {
    if (!matches.size) return;
    const identity = source.identity;
    const revision = observationRevision;
    // Serialize a simultaneous alert in the dashboard and chart pop-out.
    withAlertLock(() => {
      if (source?.identity !== identity || observationRevision !== revision || document.hidden) return;
      alerts = loadAlerts(alerts);
      const triggered = alerts.filter(alert => alert.fired === null && matches.has(alert.id));
      if (!triggered.length) return;
      dismissSound(notice?.soundId);
      const ids = new Set(triggered.map(alert => alert.id));
      const audible = triggered.find(alert => soundOf(alert));
      const relayId = !audio?.readyToPlay() ? audible?.id : null;
      saveAlerts(alerts.map(alert => ids.has(alert.id) ? {...alert, fired: now, soundPending: alert.id === relayId} : alert));
      const latest = triggered.at(-1);
      notice = {...latest, mark, level: matches.get(latest.id), soundId: audible?.id};
      if (audible && !relayId) playSound(audible);
      renderBanner();
      renderList();
    });
  }

  function quoteEvent(event) {
    const data = event.detail;
    const contract = data?.contract_id || data?.contract;
    const identity = contract ? JSON.stringify([contract, data.revision, data.context_key, data.stream_segment]) : null;
    if (identity !== (source?.identity ?? null)) {
      resetObservations();
      dismissNotice();
    }
    source = identity ? {
      identity, contract, instrument: data.instrument_name || data.symbol,
      tickSize: prices.tickSize(data.tick_size),
    } : null;
    const quote = data?.quote;
    const timestamp = Date.parse(quote?.last_at || quote?.at || quote?.received_at);
    const updated = Date.parse(data?.updated_at);
    const now = Date.now();
    const brokerNow = Number.isFinite(updated) ? updated : now;
    if (document.hidden || (context && context.interval() === null) || !source) {
      resetObservations();
      return;
    }
    const hasFreshTrades = (data.status === "waiting" || data.status === "stale")
      && data.stream_status === "live" && quote?.last_fresh === true;
    if (data.status !== "live" && !hasFreshTrades) {
      previous = forming = null;
      pendingCloses.clear();
      return;
    }
    if (quote?.last_fresh === false || !validPrice(quote?.last) || !Number.isFinite(timestamp)
        || Math.abs(brokerNow - timestamp) >= freshFor) {
      previous = null;
      return;
    }
    if (previous && now - previous.received < freshFor && (timestamp < previous.timestamp
        || (timestamp === previous.timestamp && quote.last === previous.price))) return;
    const before = previous && now - previous.received < freshFor
      && timestamp - previous.timestamp < freshFor ? previous : null;
    const levels = new Map();
    const matches = new Map();
    for (const alert of matching("cross")) {
      let level = alert.price;
      if (alert.target) {
        if (!levels.has(alert.target)) levels.set(alert.target, context?.level(alert.target, timestamp));
        level = levels.get(alert.target);
      }
      const priorLevel = alert.target ? before?.levels.get(alert.target) : level;
      if (!before || !validPrice(level) || !validPrice(priorLevel)) continue;
      const priorGap = before.price - priorLevel;
      const gap = quote.last - level;
      const oldAlert = alert.mode === undefined;
      const crossed = alert.direction === "above"
        ? (oldAlert ? priorGap < 0 && gap >= 0 : priorGap <= 0 && gap > 0)
        : (oldAlert ? priorGap > 0 && gap <= 0 : priorGap >= 0 && gap < 0);
      if (crossed) {
        matches.set(alert.id, level);
      }
    }
    previous = {price: quote.last, timestamp, received: now, levels};
    notify(matches, quote.last, now);
  }

  function barsUpdated({contract, interval, streamStatus, bars, liveBar, findBar}) {
    if (source?.contract !== contract || document.hidden || streamStatus !== "live") {
      forming = null;
      pendingCloses.clear();
      return;
    }
    const next = liveBar ? {interval, time: liveBar.at, closeAt: liveBar.close_at} : null;
    const prior = forming;
    forming = next;
    if (next) pendingCloses.delete(next.time);
    if (prior?.interval === interval && prior.time !== next?.time) pendingCloses.set(prior.time, prior);
    if (!pendingCloses.size) return;
    const now = Date.now();
    for (const [time, closing] of pendingCloses) {
      if (closing.interval !== interval || now - closing.closeAt > freshFor) {
        pendingCloses.delete(time);
        continue;
      }
      if (now + 500 < closing.closeAt) continue;
      const index = findBar(time);
      const bar = bars[index];
      if (bar?.time !== time || bar.partial !== false) continue;
      pendingCloses.delete(time);
      const matches = new Map();
      for (const alert of matching("close", interval)) {
        const level = alert.target ? context?.level(alert.target, bar.time, index) : alert.price;
        if (!validPrice(level)) continue;
        if (alert.direction === "above" ? bar.close > level : bar.close < level) matches.set(alert.id, level);
      }
      notify(matches, bar.close, now);
    }
  }

  function resetObservations() {
    observationRevision++;
    previous = forming = null;
    pendingCloses.clear();
    if (dialog?.open) dialog.close();
  }

  function initializeSound() {
    if (audio && !audio.readyToPlay() && alerts.some(alert => alert.fired === null && soundOf(alert))) void audio.enable();
  }

  document.addEventListener("nq:market-source", quoteEvent);
  document.addEventListener("nq:page-change", event => {
    if (event.detail?.page !== "market") resetObservations();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) resetObservations();
  });
  document.addEventListener("pointerdown", initializeSound);
  document.addEventListener("keydown", initializeSound);
  document.addEventListener("nq:alert-audio-change", () => {
    if (!dialog?.open) return;
    updateSoundChoices();
    renderList();
  });
  window.addEventListener("storage", event => {
    if (event.key === dismissedSoundKey) {
      if (event.newValue) audio?.stop?.(event.newValue);
      return;
    }
    if (event.key !== storageKey && event.key !== null) return;
    const playing = alerts.filter(alert => alert.fired !== null && !alert.soundDismissed);
    alerts = loadAlerts(alerts);
    for (const alert of playing) {
      if (!alerts.some(item => item.id === alert.id && !item.soundDismissed)) audio?.stop?.(alert.id);
    }
    context?.changed();
    renderList();
    relaySound();
  });
  window.nqChartAlerts = {
    open, barsUpdated, resetObservations, setup(options) { context = options; },
    watchesClose(interval) {
      return alerts.some(alert => alert.contract === source?.contract && alert.fired === null
        && modeOf(alert) === "close" && alert.interval === interval);
    },
  };
})();
