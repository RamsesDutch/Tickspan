"use strict";

(() => {
  const mount = document.getElementById("market-instrument-picker");
  if (!mount) return;

  mount.innerHTML = `
    <div class="instrument-search-field">
      <label for="instrument-search" class="sr-only">Instrument</label>
      <input id="instrument-search" type="text" role="combobox" aria-autocomplete="list" aria-expanded="false"
        aria-controls="instrument-results" aria-describedby="instrument-current" autocomplete="off"
        spellcheck="false" placeholder="Find contract" disabled>
      <div class="instrument-suggestions" hidden>
        <ul id="instrument-results" role="listbox" aria-label="Available contracts"></ul>
        <p class="instrument-results-note" role="status"></p>
        <button type="button" class="secondary-button instrument-retry" hidden>Retry</button>
      </div>
    </div>
    <p id="instrument-current" class="instrument-current" role="status">Connect TopstepX to change instruments.</p>`;

  const input = mount.querySelector("#instrument-search");
  const popup = mount.querySelector(".instrument-suggestions");
  const list = mount.querySelector("#instrument-results");
  const resultNote = mount.querySelector(".instrument-results-note");
  const retry = mount.querySelector(".instrument-retry");
  const current = mount.querySelector("#instrument-current");
  const maxResults = 40;
  const price = new Intl.NumberFormat(undefined, {maximumFractionDigits: 10});
  const validTick = (value) => Number.isFinite(value) && value > 0;
  const slash = (symbol) => symbol ? `/${symbol.replace(/^\//, "")}` : "";
  const searchKey = (value) => value.trim().replace(/^\//, "").trim().toUpperCase();
  const text = (node, value) => {
    if (node.textContent !== value) node.textContent = value;
  };

  let instrument = null;
  let context = null;
  let configuration = {};
  let catalog = null;
  let loading = false;
  let loadError = false;
  let selection = null;
  let request = 0;
  let opened = false;
  let edited = false;
  let activeIndex = -1;
  let matches = [];
  let optionNodes = [];
  let selectionError = "";

  function element(tag, value, className) {
    const node = document.createElement(tag);
    if (value) node.textContent = value;
    if (className) node.className = className;
    return node;
  }

  function symbolText(item) {
    return slash(item?.symbol) || item?.name || item?.id || "";
  }

  function chartDetails(item) {
    const details = [item.name || item.id];
    if (validTick(item.tick_size)) details.push(`${price.format(item.tick_size)} tick`);
    if (validTick(item.tick_value)) details.push(`$${price.format(item.tick_value)} / tick`);
    return details.join(" · ");
  }

  function showCurrent() {
    const description = selection ? `Switching to ${symbolText(selection)}…` : selectionError || (instrument
      ? chartDetails(instrument) : "Connect TopstepX to change instruments.");
    text(current, description);
    input.title = description;
    mount.setAttribute("data-expiry", instrument?.name || "");
    current.classList.toggle("is-problem", Boolean(selectionError));
  }

  function clearActive() {
    activeIndex = -1;
    input.removeAttribute("aria-activedescendant");
  }

  function close() {
    opened = false;
    edited = false;
    popup.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.value = symbolText(instrument);
    clearActive();
  }

  function normalizeCatalog(items) {
    return items.filter((item) => item && typeof item.id === "string" && item.id &&
      typeof item.symbol === "string" && item.symbol && typeof item.name === "string" &&
      typeof item.description === "string" && validTick(item.tick_size) && validTick(item.tick_value))
      .slice().sort((a, b) => a.symbol.localeCompare(b.symbol) || a.name.localeCompare(b.name));
  }

  function rank(item, query, tickerOnly) {
    const root = searchKey(item.symbol);
    const dated = searchKey(item.name);
    if (!query) return Number(item.id !== instrument?.id);
    if (query === root || query === dated) return 0;
    if (root.startsWith(query)) return 1;
    if (dated.startsWith(query)) return 2;
    if (!tickerOnly && (item.id.toUpperCase().includes(query) || item.description.toUpperCase().includes(query))) return 3;
    return Infinity;
  }

  function highlight(index, scroll = false) {
    if (!optionNodes.length) return;
    if (optionNodes[activeIndex]) optionNodes[activeIndex].setAttribute("aria-selected", "false");
    activeIndex = index;
    const active = optionNodes[activeIndex];
    active.setAttribute("aria-selected", "true");
    input.setAttribute("aria-activedescendant", active.id);
    if (scroll) active.scrollIntoView({block: "nearest"});
  }

  function renderMatches() {
    if (!opened) return;
    clearActive();
    const query = edited ? searchKey(input.value) : "";
    const tickerOnly = edited && input.value.trim().startsWith("/");
    const ranked = (catalog || []).map((item) => ({item, relevance: rank(item, query, tickerOnly)}))
      .filter(({relevance}) => Number.isFinite(relevance)).sort((a, b) => a.relevance - b.relevance);
    matches = ranked.slice(0, maxResults).map(({item}) => item);
    optionNodes = matches.map((item, index) => {
      const option = element("li", "", "instrument-option");
      option.id = `instrument-option-${index}`;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      option.title = item.id;
      const heading = element("div", "", "instrument-option-heading");
      heading.append(element("strong", slash(item.symbol)), element("span", chartDetails(item)));
      option.append(heading);
      if (item.description) option.append(element("p", item.description, "instrument-option-description"));
      option.addEventListener("mousedown", (event) => event.preventDefault());
      option.addEventListener("click", () => void choose(item));
      return option;
    });
    list.replaceChildren(...optionNodes);
    list.hidden = !matches.length;
    retry.hidden = !loadError;
    const message = loading ? "Loading instruments…" : loadError ? "Could not load available contracts." :
      !matches.length ? (query ? "No matching instruments." : "No active contracts available.") :
        ranked.length > maxResults ? `Showing ${maxResults} of ${ranked.length}. Type to narrow the results.` : "";
    text(resultNote, message);
    resultNote.hidden = !message;
  }

  async function loadCatalog() {
    if (!context || loading || catalog || loadError || !configuration.online || !configuration.api) return;
    const captured = ++request;
    const revision = context.revision;
    loading = true;
    renderMatches();
    try {
      const result = await configuration.api("instruments");
      if (captured !== request) return;
      if (result?.revision !== revision || !Array.isArray(result?.instruments)) throw new Error("Catalog changed.");
      catalog = normalizeCatalog(result.instruments);
    } catch {
      if (captured === request) loadError = true;
    } finally {
      if (captured === request) {
        loading = false;
        renderMatches();
      }
    }
  }

  function open() {
    if (input.disabled || opened) return;
    opened = true;
    popup.hidden = false;
    input.setAttribute("aria-expanded", "true");
    void loadCatalog();
    renderMatches();
  }

  function applyAvailability() {
    input.disabled = !context || !configuration.online || Boolean(configuration.locked || selection);
    if (input.disabled) close();
    showCurrent();
  }

  async function choose(item) {
    if (input.disabled || !context || !opened || !matches.includes(item)) return;
    if (item.id === instrument?.id) {
      close();
      return;
    }
    const origin = context.key;
    const revision = context.revision;
    selection = item;
    selectionError = "";
    applyAvailability();
    try {
      await configuration.select(item.id, revision);
    } catch (error) {
      if (context?.key === origin) {
        catalog = null;
        selectionError = error?.message || "Could not switch instruments.";
      }
    } finally {
      if (context?.key === origin) {
        selection = null;
        applyAvailability();
      }
    }
  }

  function update(state, options) {
    configuration = options;
    const snapshot = state?.platform === "topstepx" ? state.snapshot : null;
    const revision = state?.connection_revision;
    const verified = snapshot?.instrument && Number.isSafeInteger(revision);
    const key = verified ? JSON.stringify([snapshot.account, snapshot.instrument, revision]) : null;
    instrument = verified ? {id: snapshot.instrument, symbol: snapshot.symbol, name: snapshot.instrument_name,
      tick_size: snapshot.tick_size, tick_value: snapshot.tick_value} : null;

    if (key !== (context?.key ?? null)) {
      context = verified ? {key, revision} : null;
      request++;
      loading = false;
      loadError = false;
      catalog = null;
      selection = null;
      selectionError = "";
      close();
    } else if (!opened) input.value = symbolText(instrument);
    applyAvailability();
  }

  input.addEventListener("focus", () => {
    input.select();
    open();
  });
  input.addEventListener("click", open);
  input.addEventListener("input", () => {
    edited = true;
    open();
    renderMatches();
  });
  input.addEventListener("keydown", (event) => {
    const key = event.key;
    if (key === "Escape" && opened) {
      event.preventDefault();
      close();
    } else if (key === "ArrowDown" || key === "ArrowUp") {
      event.preventDefault();
      open();
      if (!matches.length) return;
      const direction = key === "ArrowDown" ? 1 : -1;
      const previous = activeIndex < 0 && direction < 0 ? 0 : activeIndex;
      highlight((previous + direction + matches.length) % matches.length, true);
    } else if (key === "Enter" && opened) {
      event.preventDefault();
      const item = matches[activeIndex] || (matches.length === 1 ? matches[0] : null);
      if (item) void choose(item);
    }
  });
  retry.addEventListener("click", () => {
    loadError = false;
    input.focus();
    void loadCatalog();
  });
  mount.addEventListener("focusout", (event) => {
    if (!mount.contains(event.relatedTarget)) close();
  });
  document.addEventListener("pointerdown", (event) => {
    if (opened && !mount.contains(event.target)) close();
  });
  document.addEventListener("nq:page-change", (event) => {
    if (opened && event.detail?.page !== "market") close();
  });

  window.nqMarketInstruments = {update};
})();
