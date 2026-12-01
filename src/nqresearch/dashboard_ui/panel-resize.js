"use strict";

(() => {
  const prefix = "nq-panel-size:";
  const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
  const preferences = {
    read(key) {
      try {
        const value = Number(window.localStorage.getItem(prefix + key));
        return Number.isSafeInteger(value) && value > 0 ? value : null;
      }
      catch { return null; }
    },
    write(key, value) {
      try {
        if (value === null) window.localStorage.removeItem(prefix + key);
        else window.localStorage.setItem(prefix + key, String(value));
      } catch {
        // This window can still resize when browser storage is unavailable.
      }
    },
  };

  function splitter({axis, key, target, container, property, limits, sign, label}) {
    const horizontal = axis === "x";
    const position = horizontal ? "clientX" : "clientY";
    const dimension = horizontal ? "width" : "height";
    const direction = horizontal ? {ArrowLeft: -1, ArrowRight: 1} : {ArrowUp: -1, ArrowDown: 1};
    const root = document.documentElement;
    const handle = document.createElement("div");
    handle.className = `panel-resize-handle panel-resize-${axis}`;
    handle.tabIndex = 0;
    handle.title = label + " · Drag edge or use arrow keys · Double-click to reset";
    handle.setAttribute("role", "separator");
    handle.setAttribute("aria-orientation", horizontal ? "vertical" : "horizontal");
    handle.setAttribute("aria-label", label);
    handle.setAttribute("aria-controls", target.id);
    let preferred = null;
    let gesture = null;

    function syncAccessibility() {
      const [min, max] = limits();
      const measured = Math.round(target.getBoundingClientRect()[dimension]);
      const size = clamp(measured || preferred || min, min, max);
      handle.setAttribute("aria-valuemin", min);
      handle.setAttribute("aria-valuemax", max);
      handle.setAttribute("aria-valuenow", size);
      handle.setAttribute("aria-valuetext", `${size} pixels`);
    }

    function display(value) {
      preferred = value;
      if (preferred === null) container.style.removeProperty(property);
      else container.style.setProperty(property, `${preferred}px`);
      if (!horizontal) container.toggleAttribute("data-resize-height-set", preferred !== null);
      syncAccessibility();
    }

    function size(value, save = false) {
      display(value === null ? null : clamp(Math.round(value), ...limits()));
      if (save) preferences.write(key, preferred);
    }

    function stop(restore) {
      if (!gesture) return;
      const {original, moved, id} = gesture;
      gesture = null;
      delete root.dataset.panelResizing;
      if (restore) display(original);
      else if (moved) preferences.write(key, preferred);
      if (handle.hasPointerCapture(id)) handle.releasePointerCapture(id);
    }

    handle.addEventListener("pointerdown", event => {
      if (event.button !== 0 || root.dataset.panelResizing) return;
      const size = target.getBoundingClientRect()[dimension];
      gesture = {id: event.pointerId, start: event[position], size, original: preferred, moved: false};
      event.preventDefault();
      handle.focus({preventScroll: true});
      handle.setPointerCapture(event.pointerId);
      root.dataset.panelResizing = axis;
    });

    handle.addEventListener("pointermove", event => {
      if (gesture?.id !== event.pointerId) return;
      const displacement = event[position] - gesture.start;
      if (!gesture.moved && Math.abs(displacement) < 2) return;
      gesture.moved = true;
      size(gesture.size + sign * displacement);
    });
    handle.addEventListener("pointerup", event => {
      if (gesture?.id === event.pointerId) stop(false);
    });
    for (const type of ["pointercancel", "lostpointercapture"]) {
      handle.addEventListener(type, event => {
        if (gesture?.id === event.pointerId) stop(true);
      });
    }
    handle.addEventListener("dblclick", () => size(null, true));

    handle.addEventListener("keydown", event => {
      if (gesture) {
        if (event.key === "Escape") {
          event.preventDefault();
          stop(true);
        }
        return;
      }
      const measure = target.getBoundingClientRect()[dimension];
      const [min, max] = limits();
      const step = event.shiftKey ? 48 : 12;
      if (Object.hasOwn(direction, event.key)) size(measure + direction[event.key] * step * sign, true);
      else if (event.key === "Home") size(min, true);
      else if (event.key === "End") size(max, true);
      else if (event.key === "Enter") size(null, true);
      else return;
      event.preventDefault();
    });

    window.addEventListener("storage", event => {
      if (!gesture && event.key === prefix + key) display(preferences.read(key));
    });
    display(preferences.read(key));
    if (typeof ResizeObserver === "function") new ResizeObserver(syncAccessibility).observe(target);
    else window.addEventListener("resize", syncAccessibility);
    return handle;
  }

  const workspace = document.querySelector(".market-workstation");
  const ticket = workspace?.querySelector(".market-ticket-column");
  if (ticket) {
    ticket.id ||= "market-execution-panel";
    workspace.dataset.resizeColumns = "";
    ticket.before(splitter({
      axis: "x", key: "order-ticket-width", target: ticket, container: workspace,
      property: "--workstation-ticket-width", label: "Resize order ticket", sign: -1,
      limits: () => {
        const compact = window.innerWidth <= 950;
        const min = compact ? 245 : 270;
        const width = workspace.clientWidth || window.innerWidth;
        return [min, Math.max(min, Math.min(540, width - (compact ? 360 : 364)))];
      },
    }));
  }

  const chart = document.getElementById("market-workstation-chart");
  const plot = chart?.querySelector(".workstation-plot");
  if (plot) {
    const chartOnly = chart.hasAttribute("data-chart-only");
    plot.id ||= "market-price-plot";
    plot.after(splitter({
      axis: "y", key: chartOnly ? "popup-chart-height" : "market-chart-height", target: plot, container: plot,
      property: "--workstation-plot-height", label: "Resize chart height", sign: 1,
      limits: () => [220, Math.max(650, Math.round(window.innerHeight * 1.5))],
    }));
  }
})();
