"use strict";

document.addEventListener("DOMContentLoaded", () => {
  const studio = element("research-studio");
  if (!studio) return;

  const form = element("research-experiment");
  const fields = element("research-experiment-fields");
  const datasetPicker = element("research-dataset");
  const strategyPicker = element("research-strategy");
  const start = element("research-start");
  const end = element("research-end");
  const fileInput = element("research-file");
  const sampleButton = element("research-sample");
  const importButton = element("research-import-button");
  const importDialog = element("research-import-dialog");
  const importForm = element("research-import-form");
  const presetPicker = element("research-instrument-preset");
  const currencyField = element("research-currency");
  const tickSizeField = element("research-tick-size");
  const pointValueField = element("research-point-value");
  const symbolField = element("research-instrument");
  const timestampFormat = element("research-timestamp-format");
  const customDate = element("research-custom-date");
  const mappings = {
    timestamp: "Timestamp",
    date: "Date",
    time: "Time",
    open: "Open",
    close: "Close",
    high: "High",
    low: "Low",
    volume: "Volume",
    contract: "Contract",
    roll_exit_open: "Outgoing contract open",
  };
  const rangeButtons = [...studio.querySelectorAll("[data-research-window]")];
  const measureButtons = [...studio.querySelectorAll("[data-research-measure]")];
  const plotElement = element("research-experiment-chart");
  const chartReading = element("research-chart-reading");
  const colors = ["#80e7c3", "#8eacd0", "#e7bd79", "#a69bea", "#e9a997"];
  const windows = {holdout: "Holdout", development: "Development", full: "Full sample"};
  const sourceNames = {synthetic: "Synthetic demo", uploaded: "Imported data", configured: "Configured data"};
  const pageSize = 25;
  const settingFields = {
    initial_equity: element("research-capital"),
    commission: element("research-commission"),
    slippage_ticks: element("research-slippage"),
    holdout_percent: element("research-holdout-percent"),
    max_contracts: element("research-max-contracts"),
    max_leverage: element("research-max-leverage"),
    periods_per_year: element("research-periods"),
    target_vol: element("research-target-vol"),
    vol_window: element("research-vol-window"),
  };
  const settingScale = {target_vol: 100};
  const benchmarkPicker = element("research-benchmarks");
  const benchmarkChoices = {both: ["long-one", "vol-long"], long: ["long-one"], none: []};
  const moneyFormats = new Map();
  const precise = new Intl.NumberFormat(undefined, {maximumFractionDigits: 12});
  const returnFormat = new Intl.NumberFormat(undefined, {
    style: "percent", minimumFractionDigits: 2, maximumFractionDigits: 3,
  });
  const utcTime = new Intl.DateTimeFormat(undefined, {
    month: "short", day: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit",
    hourCycle: "h23", timeZone: "UTC",
  });
  const scenarioName = (ticks) => integer(ticks) + (ticks === report.settings.slippage_ticks ? " · selected" : "");

  let catalog = null;
  let report = null;
  let appliedInputs = "";
  let busy = false;
  let running = false;
  let activeWindow = "holdout";
  let measure = "equity";
  let fillPage = 0;
  let chartCursor = null;
  let chartBounds = null;
  let chartFramePending = false;
  const chartBase = document.createElement("canvas");
  let importFile = null;
  let importRequest = null;
  let preview = null;
  let exportingFills = false;

  const selectedDataset = () => catalog?.datasets.find((dataset) => dataset.id === datasetPicker.value);
  const selectedStrategy = () => catalog?.strategies.find((strategy) => strategy.id === strategyPicker.value);
  const sampleDataset = () => catalog?.datasets.find((dataset) => dataset.synthetic);
  const sampleStrategyId = "tsmom";
  const sampleAvailable = () => sampleDataset() && catalog.strategies.some(({id}) => id === sampleStrategyId);
  const resultWindow = () => report?.windows[activeWindow];
  const dateLabel = (value) => {
    if (!value) return "—";
    return value.length > 10 ? utcTime.format(new Date(value)) : displayDate(value);
  };
  const rangeLabel = (sample) => dateLabel(sample.first_session) + " – " + dateLabel(sample.last_session);
  const sourceName = (dataset) => sourceNames[dataset.source] || (dataset.synthetic ? "Synthetic demo" : "Historical data");
  const returnLabel = (value) => format(returnFormat, value);
  const drawdownLabel = (value) => finite(value) ? percent(-Math.abs(value)) : "—";
  const symbol = (dataset) => dataset?.symbol || dataset?.instrument || "NQ";
  const currency = (dataset) => dataset?.currency || "USD";
  function asMoney(value, code = currency(report?.dataset), compact = false) {
    const key = code + "/" + compact;
    if (!moneyFormats.has(key)) moneyFormats.set(key, new Intl.NumberFormat(undefined, {
      style: "currency", currency: code, notation: compact ? "compact" : "standard",
      ...(compact ? {maximumFractionDigits: 1} : {}),
    }));
    return format(moneyFormats.get(key), value);
  }

  function setFeedback(message = "", error = false) {
    const feedback = element("research-feedback");
    feedback.textContent = message;
    feedback.dataset.error = String(error);
    feedback.hidden = !message;
  }

  function setBusy(value) {
    busy = value;
    fields.disabled = busy || !catalog?.datasets.length || !catalog?.strategies.length;
    sampleButton.disabled = busy || !sampleAvailable();
    importButton.disabled = busy || !catalog;
    form.setAttribute("aria-busy", String(busy));
  }

  function setEmpty(heading, description) {
    element("research-empty-title").textContent = heading;
    element("research-empty-description").textContent = description;
  }

  function populatePicker(picker, items) {
    const previous = picker.value;
    picker.replaceChildren(...items.map((item) => {
      const option = node("option", item.label);
      option.value = item.id;
      return option;
    }));
    if (items.some((item) => item.id === previous)) picker.value = previous;
    return picker.value !== previous;
  }

  function populateDatasets() {
    return populatePicker(datasetPicker, catalog.datasets.map((dataset) => dataset.source === "uploaded"
      ? {...dataset, label: symbol(dataset) + " · " + dataset.label} : dataset));
  }

  function updateDataset(resetDates) {
    const dataset = selectedDataset();
    if (!dataset) return;
    for (const field of [start, end]) {
      field.min = dataset.first_session.slice(0, 10);
      field.max = dataset.last_session.slice(0, 10);
    }
    if (resetDates) {
      start.value = start.min;
      end.value = end.max;
      settingFields.periods_per_year.value = dataset.periods_per_year ?? catalog.defaults.periods_per_year;
    }
    const interval = dataset.interval_seconds;
    const spacing = !interval ? "" : interval >= 86400
      ? (interval === 86400 ? "Daily" : format(precise, interval / 86400) + "-day bars")
      : interval >= 60 ? format(precise, interval / 60) + "-min bars" : format(precise, interval) + "-sec bars";
    const contractValue = finite(dataset.point_value) ? asMoney(dataset.point_value, currency(dataset)) + " / point" : "";
    element("research-dataset-detail").textContent =
      [symbol(dataset), integer(dataset.bar_count ?? dataset.sessions) + " bars", spacing,
        contractValue, sourceName(dataset)].filter(Boolean).join(" · ");
    element("research-capital-label").textContent = "Starting equity (" + currency(dataset) + ")";
    element("research-commission-label").textContent = "Commission / side (" + currency(dataset) + ")";
  }

  function updateStrategy() {
    const strategy = selectedStrategy();
    element("research-strategy-detail").textContent = strategy
      ? [strategy.format?.toUpperCase(), strategy.sizing, integer(strategy.warmup) + " warmup bars"].filter(Boolean).join(" · ")
      : "";
    const previous = benchmarkPicker.value;
    const alternatives = catalog?.strategies.filter((item) => item.id !== strategy?.id) ?? [];
    element("research-benchmark-strategies").replaceChildren(...alternatives.map(({id, label}) => {
      const option = node("option", label);
      option.value = "strategy:" + id;
      return option;
    }));
    benchmarkPicker.value = Object.hasOwn(benchmarkChoices, previous) || alternatives.some(({id}) => "strategy:" + id === previous)
      ? previous : "both";
  }

  function applyDefaultSettings() {
    for (const [key, field] of Object.entries(settingFields)) {
      field.value = catalog.defaults[key] * (settingScale[key] || 1);
    }
  }

  async function loadCatalog() {
    if (busy) return;
    const firstLoad = !catalog;
    const emptyDescription = "The report shows equity, drawdown, transaction costs and simulated fills by evaluation window.";
    element("research-retry").hidden = true;
    if (firstLoad) setFeedback("Loading research setup…");
    setBusy(true);
    try {
      catalog = await api("research/workspace");
      const datasetChanged = populateDatasets();
      if (firstLoad && catalog.default_dataset_id) datasetPicker.value = catalog.default_dataset_id;
      populatePicker(strategyPicker, catalog.strategies);
      if (firstLoad) applyDefaultSettings();
      for (const [key, field] of Object.entries(settingFields)) {
        const multiplier = settingScale[key] || 1;
        if (catalog.limits?.[key]) {
          field.min = catalog.limits[key].min * multiplier;
          field.max = catalog.limits[key].max * multiplier;
        }
      }
      const presets = catalog.instrument_presets.map(({id, label, symbol: code}) => ({id, label: code + " · " + label}));
      populatePicker(presetPicker, [...presets, {id: "custom", label: "Custom instrument"}]);
      fileInput.accept = catalog.supported_extensions.join(",");
      element("research-data-limits").textContent = "Up to " + integer(catalog.max_bars) + " bars per dataset and "
        + integer(catalog.max_run_bars) + " per run. Aggregate longer intraday files or select a shorter test period.";
      updateDataset(firstLoad || datasetChanged);
      updateStrategy();
      renderRunStatus();
      const example = element("research-example");
      if (example.href) URL.revokeObjectURL(example.href);
      if (catalog.csv_example) {
        example.href = URL.createObjectURL(new Blob([catalog.csv_example], {type: "text/csv;charset=utf-8"}));
      }
      example.hidden = !catalog.csv_example;
      if (firstLoad) {
        setFeedback();
        setEmpty("Choose a strategy and dataset", emptyDescription);
      }
    } catch (error) {
      setFeedback(error.server ? error.message : "Could not load the research workspace.", true);
      element("research-retry").hidden = false;
      if (firstLoad) setEmpty("Research setup is unavailable", "Retry loading datasets and saved strategies.");
    } finally {
      setBusy(false);
    }
    if (firstLoad && selectedDataset()?.synthetic && form.checkValidity()) await runExperiment();
  }

  function runSample() {
    if (busy || !sampleAvailable()) return;
    datasetPicker.value = sampleDataset().id;
    strategyPicker.value = sampleStrategyId;
    benchmarkPicker.value = "both";
    applyDefaultSettings();
    updateDataset(true);
    updateStrategy();
    runExperiment(true);
  }

  function importFeedback(message = "", error = false) {
    const feedback = element("research-import-feedback");
    feedback.hidden = !message;
    feedback.dataset.error = String(error);
    feedback.textContent = message;
  }

  function updateTickValue() {
    const tickValue = tickSizeField.valueAsNumber * pointValueField.valueAsNumber;
    const code = currencyField.value.trim().toUpperCase();
    element("research-tick-value").textContent = finite(tickValue) && tickValue > 0 && /^[A-Z]{3}$/.test(code)
      ? format(precise, tickValue) + " " + code + " per tick per unit" : "";
  }

  function setPreset() {
    const preset = catalog.instrument_presets.find(({id}) => id === presetPicker.value);
    if (preset) {
      symbolField.value = preset.symbol;
      currencyField.value = preset.currency;
      tickSizeField.value = preset.tick_size;
      pointValueField.value = preset.point_value;
    }
    updateTickValue();
  }

  function setTimestampFormat() {
    const custom = timestampFormat.value === "custom";
    element("research-custom-date-wrap").hidden = !custom;
    customDate.required = custom;
  }

  function fileOptions() {
    return {
      delimiter: element("research-delimiter").value,
      decimal: element("research-decimal").value,
      timezone: element("research-timezone").value.trim() || "UTC",
      timestamp_format: timestampFormat.value === "custom" ? customDate.value.trim() : timestampFormat.value,
      aggregate_minutes: Number(element("research-aggregate").value),
    };
  }

  async function transferFile(path, body, options, signal) {
    const response = await fetch("/api/research/" + path, {
      method: "POST",
      cache: "no-store",
      signal,
      body,
      headers: {
        "Content-Type": "application/octet-stream",
        "X-NQ-CSRF": csrf,
        "X-NQ-Research": encodeURIComponent(JSON.stringify({name: importFile.name, ...options})),
      },
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not read the dataset.");
    return data;
  }

  function renderPreview(data) {
    preview = data;
    const mapping = element("research-column-mapping");
    mapping.replaceChildren();
    const table = element("research-preview-table");
    table.hidden = !data?.headers.length;
    if (!data?.headers.length) return;
    for (const [key, label] of Object.entries(mappings)) {
      const field = node("label", label, "research-field");
      const select = node("select");
      select.dataset.column = key;
      const blank = node("option", "—");
      blank.value = "";
      select.append(blank, ...data.headers.map((name) => {
        const option = node("option", name);
        option.value = name;
        return option;
      }));
      select.value = data.columns[key] || "";
      field.append(select);
      mapping.append(field);
    }
    const headers = node("tr");
    headers.append(...data.headers.map((name) => {
      const cell = node("th", name);
      cell.scope = "col";
      return cell;
    }));
    element("research-preview-head").replaceChildren(headers);
    element("research-preview-body").replaceChildren(...data.sample.map((row) => tableRow(
      data.headers.map((name, index) => String((Array.isArray(row) ? row[index] : row[name]) ?? ""))
    )));
  }

  function setImportPending(pending) {
    importForm.setAttribute("aria-busy", String(pending));
    element("research-import-fields").disabled = pending;
    element("research-import-submit").disabled = pending;
  }

  async function inspectFile() {
    if (importRequest || !importFile) return;
    const request = new AbortController();
    importRequest = request;
    setImportPending(true);
    importFeedback("Reading columns…");
    try {
      const textFile = /\.(?:csv|tsv|txt)$/i.test(importFile.name);
      const partial = textFile && importFile.size > 128 * 1024;
      const body = partial ? importFile.slice(0, 128 * 1024) : importFile;
      const data = await transferFile("inspect", body, {...fileOptions(), partial}, request.signal);
      if (request.signal.aborted) return;
      if (!symbolField.value.trim() && data.instrument?.trim()) {
        const match = catalog.instrument_presets.find(({symbol: code}) => code === data.instrument.toUpperCase());
        if (match) {
          presetPicker.value = match.id;
          setPreset();
        } else {
          symbolField.value = data.instrument.slice(0, symbolField.maxLength);
        }
      }
      renderPreview(data);
      importFeedback();
    } catch (error) {
      if (!request.signal.aborted) importFeedback(error.message || "Could not preview this file.", true);
    } finally {
      if (importRequest === request) {
        importRequest = null;
        setImportPending(false);
      }
    }
  }

  function chooseFile(file) {
    if (!file || busy || !catalog) return;
    fileInput.value = "";
    if (file.size > catalog.max_upload_bytes) {
      setFeedback("Choose a file up to " + integer(catalog.max_upload_bytes / (1024 * 1024)) + " MiB.", true);
      return;
    }
    importFile = file;
    importForm.reset();
    renderPreview(null);
    setTimestampFormat();
    setImportPending(false);
    const presets = catalog.instrument_presets;
    const tokens = new Set(file.name.toUpperCase().split(/[^A-Z0-9]+/));
    const hint = [...presets].sort((left, right) => right.symbol.length - left.symbol.length)
      .find(({symbol: code}) => tokens.has(code) || [...tokens].some((token) => token.startsWith(code)
        && /^(?:[FGHJKMNQUVXZ]\d{1,4}|1)$/.test(token.slice(code.length))));
    presetPicker.value = hint?.id ?? "custom";
    if (!hint) {
      symbolField.value = "";
      tickSizeField.value = "";
      pointValueField.value = "";
    }
    setPreset();
    element("research-import-name").textContent = file.name + " · "
      + (file.size < 1_048_576 ? integer(Math.max(1, file.size / 1024)) + " KiB" : decimal(file.size / 1_048_576) + " MiB");
    setFeedback();
    importDialog.showModal();
    if (/\.(?:gz|zip|json)$/i.test(file.name) && file.size > 2 * 1024 * 1024) {
      importFeedback("Choose Preview columns for manual mapping, or save with automatic column detection.");
    } else {
      inspectFile();
    }
  }

  async function importDataset(event) {
    event.preventDefault();
    if (importRequest || !importFile || !catalog) return;
    if (!symbolField.value.trim()) {
      importFeedback("Enter the instrument symbol.", true);
      symbolField.focus();
      return;
    }
    const options = {
      ...fileOptions(),
      instrument: symbolField.value.trim().toUpperCase(),
      currency: currencyField.value.trim().toUpperCase(),
      tick_size: tickSizeField.valueAsNumber,
      point_value: pointValueField.valueAsNumber,
    };
    if (preview) options.columns = Object.fromEntries(
      [...importForm.querySelectorAll("[data-column]")].map((select) => [select.dataset.column, select.value])
    );
    const request = new AbortController();
    importRequest = request;
    setImportPending(true);
    importFeedback("Importing and validating " + importFile.name + "…");
    try {
      const {dataset} = await transferFile("upload", importFile, options, request.signal);
      if (request.signal.aborted) return;
      catalog.datasets = [dataset, ...catalog.datasets.filter((item) => item.id !== dataset.id)];
      populateDatasets();
      datasetPicker.value = dataset.id;
      updateDataset(true);
      renderRunStatus();
      importDialog.close();
      setFeedback(symbol(dataset) + " dataset saved with " + integer(dataset.bar_count ?? dataset.sessions) + " bars.");
    } catch (error) {
      if (!request.signal.aborted) importFeedback(error.message || "Could not import the file.", true);
    } finally {
      if (importRequest === request) {
        importRequest = null;
        setImportPending(false);
      }
    }
  }

  function experimentInputs() {
    const settings = Object.fromEntries(Object.entries(settingFields).map(
      ([key, field]) => [key, field.valueAsNumber / (settingScale[key] || 1)]
    ));
    const benchmarks = benchmarkChoices[benchmarkPicker.value]
      ?? [benchmarkPicker.value.slice("strategy:".length)];
    return {
      dataset_id: datasetPicker.value,
      strategy_id: strategyPicker.value,
      start_session: start.value || undefined,
      end_session: end.value || undefined,
      benchmarks,
      ...settings,
    };
  }

  function renderRunStatus() {
    if (!report) return;
    const status = element("research-result-status");
    const message = running ? "Showing the previous run while the new backtest runs."
      : appliedInputs !== JSON.stringify(experimentInputs()) ? "Setup changed. Run the backtest to update these results." : "";
    status.textContent = message;
    status.hidden = !message;
    element("research-export-fills").disabled = running || exportingFills || !resultWindow()?.fill_count;
  }

  async function runExperiment(sample = false) {
    if (busy || !selectedDataset() || !selectedStrategy()) return;
    if (start.value && end.value && start.value > end.value) {
      setFeedback("Choose an end date on or after the start date.", true);
      return;
    }
    const request = experimentInputs();
    running = true;
    setBusy(true);
    renderRunStatus();
    setFeedback("Running backtest…");
    if (!report) setEmpty("Running backtest", "Calculating the selected strategy and benchmarks.");
    try {
      report = await api("research/run", request);
      appliedInputs = JSON.stringify(request);
      if (sample) activeWindow = "holdout";
      chartCursor = null;
      chartBounds = null;
      fillPage = 0;
      renderReport();
      setFeedback("Backtest complete.");
    } catch (error) {
      setFeedback(error.server ? error.message : "Could not complete the backtest.", true);
      if (!report) setEmpty("Ready for a backtest", "Review the setup and run the experiment.");
    } finally {
      running = false;
      setBusy(false);
      renderRunStatus();
    }
  }

  function renderReport() {
    const {dataset, strategy, assumptions, sensitivity} = report;
    element("research-empty").hidden = true;
    element("research-result-content").hidden = false;
    element("research-report").hidden = false;
    const provenance = element("research-result-source");
    provenance.textContent = sourceName(dataset);
    provenance.className = "status-pill " + (dataset.synthetic ? "caution" : "ready");
    provenance.hidden = false;
    element("research-result-description").textContent = strategy.label + " · " + symbol(dataset) + " · " + dataset.label;
    element("research-assumptions").replaceChildren(...assumptions.map((text) => node("li", text)));
    element("research-sensitivity-body").replaceChildren(...sensitivity.map(({ticks, rows}) => {
      const metrics = rows.find((row) => row.id === strategy.id);
      return tableRow([scenarioName(ticks), returnLabel(metrics?.total_return), decimal(metrics?.sharpe),
        drawdownLabel(metrics?.max_drawdown), asMoney(metrics?.total_costs)]);
    }));
    renderWindow();
  }

  function tableRow(values, className) {
    const row = node("tr", undefined, className);
    row.append(...values.map((value) => node("td", value)));
    return row;
  }

  function seriesColors(series) {
    let benchmarkIndex = 1;
    return series.map(({id}) => id === report.strategy.id ? colors[0] : colors[benchmarkIndex++]);
  }

  function renderWindow() {
    const sample = resultWindow();
    if (!sample) return;
    const series = sample.series;
    const primary = series.find(({id}) => id === report.strategy.id);
    const metrics = primary.metrics;
    const intraday = sample.first_session.length > 10;
    const detail = rangeLabel(sample) + (intraday ? " UTC" : "") + " · " + integer(sample.bar_count ?? metrics.observations) + " bars";
    const settings = report.settings;
    element("research-window-detail").textContent = detail;
    const ticks = integer(settings.slippage_ticks) + (settings.slippage_ticks === 1 ? " tick" : " ticks");
    element("research-applied-costs").textContent = "Applied per unit per side · " + asMoney(settings.commission)
      + " commission + " + ticks + " slippage · " + asMoney(metrics.total_costs) + " total costs";
    element("research-comparison-detail").textContent = windows[activeWindow] + " · " + detail;
    for (const button of rangeButtons) button.setAttribute("aria-pressed", String(button.dataset.researchWindow === activeWindow));

    const netReturn = element("research-kpi-return");
    netReturn.textContent = returnLabel(metrics.total_return);
    netReturn.className = metrics.total_return < 0 ? "negative" : metrics.total_return > 0 ? "positive" : "";
    element("research-kpi-sharpe").textContent = decimal(metrics.sharpe);
    element("research-kpi-drawdown").textContent = drawdownLabel(metrics.max_drawdown);
    element("research-kpi-equity").textContent = asMoney(metrics.ending_equity);

    element("research-comparison-body").replaceChildren(...series.map(({id, label, metrics: values}) => {
      return tableRow([label, returnLabel(values.total_return), decimal(values.sharpe), drawdownLabel(values.max_drawdown),
        integer(values.executions), asMoney(values.total_costs)], id === primary.id ? "active" : "");
    }));

    const priceButton = measureButtons.find((button) => button.dataset.researchMeasure === "price");
    priceButton.disabled = !sample.price?.length;
    if (priceButton.disabled && measure === "price") measure = "equity";
    renderChartLegend(sample);
    chartReading.value = "";
    chartBounds = null;
    requestChart();
    renderClosedTrades(sample.trade_stats);
    renderFills();
  }

  function renderChartLegend(sample) {
    for (const item of measureButtons) item.setAttribute("aria-pressed", String(item.dataset.researchMeasure === measure));
    const labels = measure === "price"
      ? [symbol(report.dataset) + " close", "Buy fill", "Sell fill"]
      : sample.series.map(({label}) => label);
    const palette = measure === "price" ? [colors[1], colors[0], "#f69f98"] : seriesColors(sample.series);
    element("research-chart-legend").replaceChildren(...labels.map((label, index) => {
      const legend = node("li", label);
      legend.style.setProperty("--series-color", palette[index]);
      if (measure === "price" && index) legend.dataset.marker = index === 1 ? "buy" : "sell";
      return legend;
    }));
  }

  function renderClosedTrades(trades) {
    element("research-closed").hidden = !trades;
    if (!trades) return;
    const sample = trades.sample || [];
    const latest = trades.closed_trades > sample.length ? " · Latest " + integer(sample.length) + " shown" : "";
    element("research-closed-detail").textContent = integer(trades.closed_trades) + " closed lot matches" + latest;
    element("research-trade-win-rate").textContent = percent(trades.win_rate);
    element("research-trade-profit-factor").textContent = decimal(trades.profit_factor);
    element("research-trade-expectancy").textContent = asMoney(trades.expectancy);
    element("research-trade-realized").textContent = asMoney(trades.realized_pnl);
    const body = element("research-closed-body");
    const rows = sample.map((row) => tableRow([
      row.contract + " · " + row.side, integer(row.quantity), dateLabel(row.entry_at), dateLabel(row.exit_at),
      format(precise, row.entry_price), format(precise, row.exit_price), asMoney(row.net_pnl),
    ]));
    if (!rows.length) {
      const empty = tableRow(["The strategy did not close a position in this window."]);
      empty.firstElementChild.colSpan = 7;
      rows.push(empty);
    }
    body.replaceChildren(...rows);
  }

  function renderFills() {
    const sample = resultWindow();
    const {fills, fill_count: fillCount, ending_position: endingPosition, insolvent} = sample;
    const pages = Math.ceil(fills.length / pageSize);
    const first = fillPage * pageSize;
    const last = Math.min(first + pageSize, fills.length);
    const fillLabel = integer(fillCount) + (fillCount === 1 ? " fill" : " fills");
    const positionLabel = endingPosition === 0 ? "Ended flat"
      : "Ended " + (endingPosition < 0 ? "short " : "long ") + integer(Math.abs(endingPosition));
    const details = [windows[activeWindow], fillLabel, positionLabel];
    if (insolvent) details.push("Equity depleted");
    if (fillCount > fills.length) details.push("First " + integer(fills.length) + " shown · Export for all fills");
    element("research-fills-detail").textContent = details.join(" · ");
    element("research-export-fills").disabled = running || exportingFills || !fillCount;
    const tbody = element("research-fills-body");
    if (fills.length) {
      tbody.replaceChildren(...fills.slice(first, last).map((fill) => tableRow([
        dateLabel(fill.session), fill.contract, fill.quantity > 0 ? "Buy" : "Sell", integer(Math.abs(fill.quantity)),
        format(precise, fill.fill_price), fill.reason.replace(/[_-]/g, " "), asMoney(fill.commission + fill.slippage),
      ])));
    } else {
      const row = tableRow(["The strategy did not execute any fills during this window."]);
      row.firstElementChild.colSpan = 7;
      tbody.replaceChildren(row);
    }
    element("research-fill-pages").hidden = pages < 2;
    element("research-fill-page").textContent = integer(first + 1) + "–" + integer(last) + " of " + integer(fills.length);
    element("research-prev-fills").disabled = fillPage === 0;
    element("research-next-fills").disabled = fillPage >= pages - 1;
  }

  async function exportFills() {
    const sample = resultWindow();
    if (running || exportingFills || !sample?.fill_count) return;
    exportingFills = true;
    const windowName = activeWindow;
    const query = new URLSearchParams({run: report.run_id, window: windowName});
    const name = symbol(report.dataset).toLowerCase().replace(/[^a-z0-9._-]/g, "-");
    element("research-export-fills").disabled = true;
    try {
      const response = await fetch("/api/research/fills?" + query, {
        cache: "no-store",
        headers: {"Accept": "text/csv", "X-NQ-CSRF": csrf},
      });
      if (!response.ok) {
        const data = await response.json();
        throw new Error(data.error || "Could not export simulated fills.");
      }
      const url = URL.createObjectURL(await response.blob());
      const link = node("a");
      link.href = url;
      link.download = name + "-" + windowName + "-fills.csv";
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      setFeedback(error.message || "Could not export simulated fills.", true);
    } finally {
      exportingFills = false;
      element("research-export-fills").disabled = running || !resultWindow()?.fill_count;
    }
  }

  function requestChart() {
    if (chartFramePending) return;
    chartFramePending = true;
    window.requestAnimationFrame(() => {
      chartFramePending = false;
      drawChart();
    });
  }

  function drawChart() {
    const sample = resultWindow();
    const width = plotElement.clientWidth;
    const height = plotElement.clientHeight;
    if (!sample?.dates.length || width < 100 || height < 65) return;
    const context = plotElement.getContext("2d");
    const scale = Math.min(window.devicePixelRatio || 1, 2.5);
    const pixelWidth = Math.round(width * scale);
    const pixelHeight = Math.round(height * scale);
    if (!chartBounds || chartBounds.width !== width || chartBounds.height !== height || chartBounds.scale !== scale) {
      plotElement.width = pixelWidth;
      plotElement.height = pixelHeight;
      chartBase.width = pixelWidth;
      chartBase.height = pixelHeight;
      chartBounds = paintChartBase(sample, width, height, scale);
    }
    context.setTransform(1, 0, 0, 1, 0, 0);
    context.clearRect(0, 0, pixelWidth, pixelHeight);
    context.drawImage(chartBase, 0, 0);
    if (chartCursor === null) return;
    const {x, y, top, bottom, values, color, cursorColor} = chartBounds;
    const cursor = x(chartCursor);
    context.setTransform(scale, 0, 0, scale, 0, 0);
    context.beginPath();
    context.strokeStyle = cursorColor;
    context.lineWidth = 1;
    context.moveTo(cursor, top);
    context.lineTo(cursor, bottom);
    context.stroke();
    context.beginPath();
    context.fillStyle = color;
    context.arc(cursor, y(values[chartCursor]), 3, 0, Math.PI * 2);
    context.fill();
  }

  function paintChartBase(sample, width, height, scale) {
    const context = chartBase.getContext("2d");
    context.setTransform(scale, 0, 0, scale, 0, 0);
    const left = width < 460 ? 57 : 68;
    const right = width - 12;
    const top = 17;
    const bottom = height - 26;
    const last = sample.dates.length - 1;
    const drawdown = measure === "drawdown";
    const price = measure === "price";
    const palette = price ? [colors[1]] : seriesColors(sample.series);
    const points = price ? [sample.price] : sample.series.map((series) => drawdown
      ? series.drawdown.map((value) => -Math.abs(value)) : series.equity);
    const primaryIndex = price ? 0 : sample.series.findIndex(({id}) => id === report.strategy.id);
    const visibleFills = price ? sample.fills : [];
    let min = Infinity;
    let max = -Infinity;
    for (const line of points) {
      for (const value of line) {
        min = Math.min(min, value);
        max = Math.max(max, value);
      }
    }
    for (const fill of visibleFills) {
      min = Math.min(min, fill.fill_price);
      max = Math.max(max, fill.fill_price);
    }
    const pricePadding = Math.max(report.dataset.tick_size ?? 0, Math.abs(max) * .0001, 1e-9);
    const padding = Math.max((max - min) * .06, drawdown ? .001 : price ? pricePadding : 1);
    const lower = min - padding;
    const upper = drawdown ? 0 : max + padding;
    const x = (index) => left + index / Math.max(last, 1) * (right - left);
    const y = (value) => top + (upper - value) / (upper - lower) * (bottom - top);

    const style = window.getComputedStyle(studio);
    context.strokeStyle = style.getPropertyValue("--plot-line").trim();
    context.fillStyle = style.getPropertyValue("--chart-text").trim();
    context.font = `${window.nqAppearance?.fontSize(11) ?? 11}px ${mono}`;
    context.textBaseline = "middle";
    context.textAlign = "right";
    context.lineWidth = 1;
    for (let index = 0; index <= 4; index++) {
      const value = upper - (upper - lower) * index / 4;
      const horizontal = y(value);
      context.beginPath();
      context.moveTo(left, horizontal);
      context.lineTo(right, horizontal);
      context.stroke();
      const label = drawdown ? percent(value) : price ? format(precise, value) : asMoney(value, undefined, true);
      context.fillText(label, left - 7, horizontal, left - 9);
    }
    const dateTicks = Math.min(width < 500 ? 2 : 4, last);
    const sameDate = sample.dates[0].slice(0, 10) === sample.dates[last].slice(0, 10);
    for (let index = 0; index <= dateTicks; index++) {
      const offset = dateTicks ? Math.round(last * index / dateTicks) : 0;
      context.textAlign = index === 0 ? "left" : index === dateTicks ? "right" : "center";
      const date = sample.dates[offset];
      const label = sameDate && date.length > 10 ? date.slice(11, 16) : date.slice(0, 10);
      context.fillText(label, x(offset), bottom + 14);
    }

    const stride = Math.max(1, Math.floor(last / (right - left) / 2));
    for (const index of [...points.keys()].filter((index) => index !== primaryIndex).concat(primaryIndex)) {
      const line = points[index];
      const isPrimary = index === primaryIndex;
      context.strokeStyle = palette[index];
      context.lineWidth = isPrimary ? 2.2 : 1.1;
      context.setLineDash(isPrimary ? [] : [5, 4]);
      context.beginPath();
      context.moveTo(x(0), y(line[0]));
      for (let offset = stride; offset < last; offset += stride) context.lineTo(x(offset), y(line[offset]));
      context.lineTo(x(last), y(line[last]));
      context.stroke();
    }
    context.setLineDash([]);
    for (const fill of visibleFills) {
      const markerX = x(fill.chart_index);
      const markerY = y(fill.fill_price);
      const buy = fill.quantity > 0;
      const direction = buy ? 1 : -1;
      context.fillStyle = buy ? colors[0] : "#f69f98";
      context.beginPath();
      context.moveTo(markerX, markerY - 4 * direction);
      context.lineTo(markerX - 4, markerY + 4 * direction);
      context.lineTo(markerX + 4, markerY + 4 * direction);
      context.closePath();
      context.fill();
    }
    return {left, right, last, top, bottom, x, y, width, height, scale, values: points[primaryIndex],
      color: palette[primaryIndex], cursorColor: style.getPropertyValue("--muted").trim()};
  }

  function inspect(index, refresh = false) {
    const sample = resultWindow();
    if (!sample?.dates.length || (!refresh && index === chartCursor)) return;
    chartCursor = index;
    const primary = sample.series.find(({id}) => id === report.strategy.id);
    chartReading.value = index === null ? "" : dateLabel(sample.dates[index]) + " · "
      + (measure === "drawdown" ? drawdownLabel(primary.drawdown[index])
        : measure === "price" ? format(precise, sample.price[index]) : asMoney(primary.equity[index]));
    requestChart();
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    runExperiment();
  });
  form.addEventListener("invalid", (event) => {
    const settings = event.target.closest("details");
    if (settings) settings.open = true;
  }, true);
  form.addEventListener("input", renderRunStatus);
  form.addEventListener("change", renderRunStatus);
  datasetPicker.addEventListener("change", () => updateDataset(true));
  strategyPicker.addEventListener("change", updateStrategy);
  sampleButton.addEventListener("click", runSample);
  importButton.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => chooseFile(fileInput.files[0]));
  presetPicker.addEventListener("change", setPreset);
  for (const input of [symbolField, currencyField, tickSizeField, pointValueField]) {
    input.addEventListener("input", () => {
      presetPicker.value = "custom";
      updateTickValue();
    });
  }
  timestampFormat.addEventListener("change", setTimestampFormat);
  element("research-delimiter").addEventListener("change", () => renderPreview(null));
  element("research-inspect").addEventListener("click", inspectFile);
  element("research-import-close").addEventListener("click", () => importDialog.close());
  importDialog.addEventListener("close", () => {
    importRequest?.abort();
    importRequest = null;
    importFile = null;
    setImportPending(false);
  });
  importForm.addEventListener("submit", importDataset);
  element("research-retry").addEventListener("click", loadCatalog);
  element("research-export-fills").addEventListener("click", exportFills);
  element("research-prev-fills").addEventListener("click", () => { fillPage--; renderFills(); });
  element("research-next-fills").addEventListener("click", () => { fillPage++; renderFills(); });
  for (const button of rangeButtons) {
    button.addEventListener("click", () => {
      activeWindow = button.dataset.researchWindow;
      chartCursor = null;
      fillPage = 0;
      renderWindow();
    });
  }
  for (const button of measureButtons) {
    button.addEventListener("click", () => {
      measure = button.dataset.researchMeasure;
      renderChartLegend(resultWindow());
      chartBounds = null;
      inspect(chartCursor, true);
    });
  }
  plotElement.addEventListener("pointermove", (event) => {
    if (!chartBounds || event.pointerType === "touch") return;
    const {left, right, last} = chartBounds;
    const x = event.clientX - plotElement.getBoundingClientRect().left;
    if (x < left || x > right) inspect(null);
    else inspect(Math.round((x - left) / (right - left) * last));
  });
  plotElement.addEventListener("pointerleave", () => inspect(null));
  plotElement.addEventListener("focus", () => {
    chartReading.setAttribute("aria-live", "polite");
    if (chartCursor === null) inspect((resultWindow()?.dates.length || 1) - 1);
  });
  plotElement.addEventListener("blur", () => {
    chartReading.setAttribute("aria-live", "off");
    inspect(null);
  });
  plotElement.addEventListener("keydown", (event) => {
    const last = (resultWindow()?.dates.length || 1) - 1;
    const current = chartCursor ?? last;
    const nextIndex = {ArrowLeft: current - 1, ArrowRight: current + 1, Home: 0, End: last}[event.key];
    if (nextIndex === undefined) return;
    event.preventDefault();
    inspect(Math.max(0, Math.min(last, nextIndex)));
  });
  const observer = new ResizeObserver(requestChart);
  observer.observe(element("research-chart-frame"));
  document.addEventListener("nq:appearance-change", () => {
    chartBounds = null;
    if (report && !studio.closest("[data-page]").hidden) requestChart();
  });
  document.addEventListener("nq:page-change", (event) => {
    if (event.detail.page === "research") {
      loadCatalog();
      requestChart();
    }
  });
  if (!studio.closest("[data-page]").hidden) loadCatalog();
});
