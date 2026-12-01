"use strict";

(() => {
  const panel = document.querySelector("[data-market-recommendations-panel]");
  const chart = document.querySelector("[data-market-recommendations-view]");
  const toggle = document.querySelector("[data-market-recommendations-toggle]");
  if (!panel || !chart || !toggle) return;
  const content = panel.querySelector("[data-market-recommendations-content]");
  const switchState = toggle.querySelector("[data-market-recommendations-state]");
  const token = document.querySelector('meta[name="nq-csrf"]').content;
  const key = "nq-ai-recommendations";
  const endpoint = "/api/shadow/highlight";
  const date = new Intl.DateTimeFormat(undefined, {dateStyle: "medium"});
  const time = new Intl.DateTimeFormat(undefined, {timeStyle: "medium"});
  const rangeLabels = {range: "Range", trend_up: "Trending up", trend_down: "Trending down", mixed: "Mixed",
    warming_up: "Warming up", stale: "Waiting for recent bars"};
  const shadowMessages = {live: "No fresh Shadow setup.", reconnecting: "Reconnecting to market data.",
    switching: "Waiting for the selected chart instrument.", waiting: "Waiting for a verified market feed.",
    stopped: "Start observation in Shadow."};
  let enabled = preference(key);
  let route = null;
  let interval = document.getElementById("market-workstation-chart")?.dataset.interval || "5m";
  let timer = null;
  let read = null;
  let reviewRequest = null;
  let reviewError = "";
  let data = null;
  const rendered = new Map();

  function preference(name) {
    try {
      const value = window.localStorage.getItem(name);
      return /^[a-f0-9]{32}$/.test(value || "") ? value : null;
    } catch {
      return null;
    }
  }

  function remember(name, value) {
    try {
      if (value === null) window.localStorage.removeItem(name);
      else window.localStorage.setItem(name, value);
    } catch {
      // The button still works during this page visit without storage.
    }
  }

  function randomId() {
    return [...crypto.getRandomValues(new Uint8Array(16))].map(value => value.toString(16).padStart(2, "0")).join("");
  }

  function el(tag, text, className) {
    const item = document.createElement(tag);
    if (text) item.textContent = text;
    if (className) item.className = className;
    return item;
  }

  function formattedAt(value, formatter) {
    const instant = Date.parse(value);
    return Number.isFinite(instant) ? formatter.format(instant) : "";
  }

  const meta = parts => el("p", parts.filter(Boolean).join(" · "), "market-rec-meta");
  const signalSection = el("section", "", "market-rec-signal");
  const rangeSection = el("section", "", "market-rec-range");
  const reviewSection = el("section", "", "market-rec-ai-review");
  const messageSection = el("section");
  const reviewAction = el("button", "Review Shadow session", "secondary-button market-rec-review-action");
  reviewAction.type = "button";
  reviewAction.addEventListener("click", requestReview);
  content.replaceChildren(signalSection, rangeSection, reviewSection, messageSection);

  function update(section, display, input, build) {
    section.hidden = !display;
    if (!display) return;
    const signature = JSON.stringify(input);
    if (rendered.get(section) === signature) return;
    rendered.set(section, signature);
    section.replaceChildren(...build());
  }

  function message() {
    if (!route || data?.panel_status === "disconnected") return "Connect a chart contract to show recommendations.";
    if (reviewRequest) return "Preparing an AI review of the latest Shadow session…";
    if (reviewError) return reviewError;
    if (data?.panel_status === "sign_in") return "Connect ChatGPT or OpenAI in Shadow for AI reviews.";
    if (data?.panel_status === "unavailable") return "Could not load recommendations. Retrying…";
    if (!data) return "Checking this contract for Shadow activity…";
    if (data.can_review) return "Shares a Shadow session summary with OpenAI.";
    if (data.review) return "";
    if (data.panel_status === "waiting") return "Waiting for a Shadow decision on this contract.";
    return "";
  }

  function render() {
    const on = Boolean(enabled);
    const label = on ? "On" : "Off";
    if (switchState.textContent !== label) {
      toggle.setAttribute("aria-pressed", String(on));
      switchState.textContent = label;
    }
    panel.hidden = !on;
    const {setup, review, range, tick_size: tickSize} = data || {};
    const info = on ? message() : "";
    const shadowStatus = data?.shadow_status || (data?.observing ? "live" : "stopped");
    const shadowNote = shadowStatus === "live" ? shadowMessages.live : data?.shadow_message || shadowMessages[shadowStatus];
    const statusAvailable = data && !["unavailable", "disconnected"].includes(data.panel_status);
    const linkToShadow = on && statusAvailable && (data.panel_status === "sign_in" || shadowStatus === "stopped");
    const showReviewAction = on && Boolean(data?.can_review || reviewRequest);
    update(signalSection, on && Boolean(route), [setup, tickSize, shadowStatus, shadowNote, statusAvailable], () => {
      const side = setup?.side === "long" || setup?.side === "short" ? setup.side : null;
      signalSection.dataset.side = side || "wait";
      const stateText = {reconnecting: "Reconnecting", switching: "Switching instruments",
        paused: "Paused", stopped: "Stopped"}[shadowStatus];
      const heading = el("h3", side ? "Take " + side : (statusAvailable && stateText) || "Wait");
      const rationale = side ? (setup.detail ? setup.detail[0].toUpperCase() + setup.detail.slice(1) + "."
        : "Approved entry matched on " + (setup.trigger === "close" ? "candle close." : "a trade tick."))
        : statusAvailable ? shadowNote : "Checking Shadow status.";
      const body = [meta(["Shadow simulation", formattedAt(setup?.at, time)]), heading, el("p", rationale)];
      if (!side) return body;
      const levels = el("dl", "", "market-rec-levels");
      for (const [key, label] of [["entry", "Entry"], ["stop", "Stop"], ["target", "Target"]]) {
        if (!Number.isFinite(setup[key])) continue;
        const level = el("div");
        level.append(el("dt", label), el("dd", window.nqChartPrices.format(setup[key], tickSize)));
        levels.append(level);
      }
      if (levels.childElementCount) body.push(levels);
      return body;
    });
    update(rangeSection, on && Boolean(route), [range, interval, tickSize], () => {
      const status = range?.status || "warming_up";
      const label = rangeLabels[status] || rangeLabels.warming_up;
      const header = el("div", "", "market-rec-range-heading");
      const badge = el("strong", label, "market-rec-range-badge");
      badge.dataset.range = status;
      if (range?.reason) badge.title = range.reason;
      header.append(meta(["Range detector", range?.interval || interval]), badge);
      if (!Number.isFinite(range?.low) || !Number.isFinite(range?.high)) return [header];
      const prices = [range.low, range.high].map(price => window.nqChartPrices.format(price, tickSize));
      return [header, meta([prices.join(" – "), range.bars + " closed bars"])];
    });
    update(reviewSection, on && Boolean(review), review, () => {
      const details = el("details");
      details.append(el("summary", "Review details"), meta([review.strategy]));
      if (review.observation && review.observation !== review.brief) details.append(el("p", review.observation));
      if (review.next_test) details.append(meta([review.next_test]));
      const body = [meta(["AI session review", formattedAt(review.at, date)])];
      if (review.brief) body.push(el("p", review.brief, "market-rec-brief"));
      return [...body, details];
    });
    const actionLabel = reviewError ? "Retry AI review" : "Review Shadow session";
    if (reviewAction.disabled !== Boolean(reviewRequest)) reviewAction.disabled = Boolean(reviewRequest);
    if (reviewAction.textContent !== actionLabel) reviewAction.textContent = actionLabel;
    update(messageSection, Boolean(info || linkToShadow || showReviewAction), [info, linkToShadow, showReviewAction], () => {
      const body = info ? [meta([info])] : [];
      if (showReviewAction) body.push(reviewAction);
      if (linkToShadow) {
        const link = el("a", "Open Shadow");
        link.href = "/shadow";
        link.dataset.route = "shadow";
        body.push(link);
      }
      return body;
    });
  }

  const visible = () => Boolean(enabled && route) && !chart.hidden && !document.hidden;
  const matchesRoute = result => result.contract === route?.contract && result.revision === route?.revision;

  function schedule(delay) {
    if (visible() && !read && timer === null) timer = window.setTimeout(refresh, delay);
  }

  async function request(controller, body) {
    const init = {cache: "no-store", signal: controller.signal, headers: {"X-NQ-CSRF": token, Accept: "application/json"}};
    if (body) {
      init.method = "POST";
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    const deadline = window.setTimeout(() => controller.abort(), body ? 45000 : 6000);
    try {
      const query = body ? "" : "?panel=1&interval=" + encodeURIComponent(interval);
      const response = await fetch(endpoint + query, init);
      const result = await response.json();
      if (!response.ok) {
        const error = new Error(result.error || "Could not load recommendations.");
        error.server = true;
        throw error;
      }
      return result;
    } finally {
      window.clearTimeout(deadline);
    }
  }

  async function requestReview() {
    if (!visible() || !data?.can_review || reviewRequest) return;
    const controller = new AbortController();
    reviewRequest = controller;
    reviewError = "";
    render();
    try {
      const result = await request(controller, {consent: true, ...route, activation_id: randomId()});
      if (reviewRequest === controller && visible() && matchesRoute(result)) {
        if (result.review) data = {...data, review: result.review, can_review: result.can_review};
      }
    } catch (error) {
      if (reviewRequest === controller && visible()) {
        reviewError = controller.signal.aborted ? "The AI review timed out."
          : error.server ? error.message : "Could not prepare the AI review.";
      }
    } finally {
      if (reviewRequest === controller) {
        reviewRequest = null;
        render();
      }
    }
  }

  async function refresh() {
    timer = null;
    if (!visible()) return;
    const controller = new AbortController();
    read = controller;
    let delay = 4000;
    try {
      const result = await request(controller);
      if (read === controller && visible()) {
        const previousReview = data?.review;
        data = matchesRoute(result) || result.panel_status === "disconnected" ? result : null;
        if (data?.shadow_status === "live" || data?.observing) delay = 500;
        if (reviewError && data?.review && JSON.stringify(data.review) !== JSON.stringify(previousReview)) reviewError = "";
        render();
      }
    } catch {
      if (read === controller) {
        data = {panel_status: "unavailable"};
        render();
      }
    } finally {
      if (read === controller) {
        read = null;
        schedule(delay);
      }
    }
  }

  function restartRead() {
    window.clearTimeout(timer);
    timer = null;
    read?.abort();
    read = null;
    schedule(0);
  }

  function sync(clear = true) {
    if (clear) {
      reviewRequest?.abort();
      reviewRequest = null;
      data = null;
      reviewError = "";
    } else if (data?.setup) {
      data = {...data, setup: null};
    }
    render();
    restartRead();
  }

  toggle.addEventListener("click", () => {
    enabled = enabled ? null : randomId();
    remember(key, enabled);
    sync();
  });
  window.addEventListener("storage", event => {
    if (event.key !== key && event.key !== null) return;
    const next = preference(key);
    if (next === enabled) return;
    enabled = next;
    sync();
  });

  document.addEventListener("nq:market-source", ({detail}) => {
    const {contract, revision, status} = detail;
    const next = status !== "disconnected" && contract && Number.isSafeInteger(revision) ? {contract, revision} : null;
    if (route?.contract === next?.contract && route?.revision === next?.revision) return;
    route = next;
    sync();
  });
  document.addEventListener("nq:page-change", () => sync(false));
  document.addEventListener("visibilitychange", () => sync(false));
  document.addEventListener("nq:chart-interval", ({detail}) => {
    if (!detail?.interval || detail.interval === interval) return;
    interval = detail.interval;
    if (data) data = {...data, range: null};
    render();
    restartRead();
  });
  render();
})();
