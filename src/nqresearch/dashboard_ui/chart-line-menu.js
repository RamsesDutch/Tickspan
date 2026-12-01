"use strict";

(() => {
  const panelMargin = 8;
  const pointerGap = 10;
  const maxNote = 160;
  const defaultColor = "#80e7c3";
  const hexColor = /^#[0-9a-f]{6}$/i;

  function element(tag, text = "", className = "") {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function button(label, action, className = "") {
    const node = element("button", label, className);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  }

  function options(select, choices) {
    select.replaceChildren(...choices.map(([value, label]) => {
      const option = element("option", label);
      option.value = value;
      return option;
    }));
  }

  function field(label, control) {
    const node = element("label", label);
    node.append(control);
    return node;
  }

  function build({chart, canvas, alert}) {
    let ui = null;
    let target = null;
    let anchor = null;
    let editor = null;
    let lastState = null;
    let lastWidths = "";

    function isOpen() {
      return Boolean(target);
    }

    function focus() {
      if (isOpen()) ui.panel.focus({preventScroll: true});
    }

    function close({restoreFocus = false} = {}) {
      if (!target) return;
      target = editor = anchor = lastState = null;
      ui.panel.hidden = true;
      if (restoreFocus) canvas.focus({preventScroll: true});
    }

    function active() {
      if (!target) return null;
      const item = typeof target.get === "function" ? target.get() : target;
      if (item?.id === target.id) return item;
      close();
      return null;
    }

    function position() {
      if (!target) return;
      const {width, height} = ui.panel.getBoundingClientRect();
      const viewportWidth = document.documentElement.clientWidth;
      const viewportHeight = document.documentElement.clientHeight;
      const x = Math.max(panelMargin, Math.min(anchor.x - width / 2, viewportWidth - width - panelMargin));
      const above = anchor.y - height - pointerGap;
      const y = above >= panelMargin ? above
        : Math.max(panelMargin, Math.min(anchor.y + pointerGap, viewportHeight - height - panelMargin));
      ui.panel.style.left = `${Math.round(x)}px`;
      ui.panel.style.top = `${Math.round(y)}px`;
    }

    function showEditor(name) {
      const item = active();
      if (!item) return;
      editor = editor === name ? null : name;
      if (editor === "note") ui.note.value = item.note ?? "";
      render();
      if (editor === "note") ui.note.focus();
      if (editor === "style") {
        const fields = [ui.width, ui.dash, ui.resetColor];
        fields.find(field => !field.hidden && !field.parentElement.hidden)?.focus();
      }
    }

    function update(patch) {
      const item = active();
      if (item?.update) {
        const updated = item.update(patch);
        if (updated && typeof updated === "object" && updated.id === item.id) target = updated;
      }
      render();
    }

    function remove() {
      const item = active();
      if (item?.remove && item.remove() !== false) {
        close();
        canvas.focus({preventScroll: true});
      }
    }

    function openAlert() {
      const item = active();
      if (item?.alertId && alert?.(item) !== false) close();
    }

    function keydown(event) {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        if (editor) {
          const trigger = editor === "note" ? ui.noteButton : ui.styleButton;
          editor = null;
          render();
          trigger.focus();
        } else close({restoreFocus: true});
      } else if (event.key === "Delete" && !event.target?.matches?.("input, textarea, select")) {
        event.preventDefault();
        event.stopPropagation();
        remove();
      }
    }

    function create() {
      const panel = element("div", "", "chart-line-menu");
      panel.hidden = true;
      panel.tabIndex = -1;
      panel.setAttribute("role", "dialog");
      panel.setAttribute("aria-label", "Chart line options");
      panel.addEventListener("keydown", keydown);
      const bar = element("div", "", "chart-line-toolbar");
      const heading = element("span", "", "chart-line-heading");
      const color = element("input");
      color.type = "color";
      color.setAttribute("aria-label", "Line color");
      color.addEventListener("change", () => update({color: color.value}));
      const colorField = field("Color", color);
      colorField.className = "chart-line-color";
      const styleButton = button("Style", () => showEditor("style"));
      const noteButton = button("Note", () => showEditor("note"));
      const sound = button("Sound alert", openAlert);
      const lock = button("Lock", () => {
        const item = active();
        if (item && typeof item.locked === "boolean") update({locked: !item.locked});
      });
      const deleteButton = button("Delete", remove, "chart-line-remove");
      const dismiss = button("×", () => close({restoreFocus: true}), "chart-line-dismiss");
      dismiss.setAttribute("aria-label", "Close line options");
      bar.append(heading, colorField, styleButton, noteButton, sound, lock, deleteButton, dismiss);

      const notePanel = element("form", "", "chart-line-editor");
      const note = element("textarea");
      note.maxLength = maxNote;
      note.rows = 2;
      const saveNote = element("button", "Save note");
      saveNote.type = "submit";
      notePanel.append(field("Line note", note), saveNote);
      notePanel.addEventListener("submit", event => {
        event.preventDefault();
        editor = null;
        update({note: note.value.trim().slice(0, maxNote)});
        if (isOpen()) noteButton.focus();
      });

      const stylePanel = element("div", "", "chart-line-editor chart-line-style");
      const width = element("select");
      width.addEventListener("change", () => update({width: Number(width.value)}));
      const dash = element("select");
      options(dash, [["solid", "Solid"], ["dashed", "Dashed"], ["dotted", "Dotted"]]);
      dash.addEventListener("change", () => update({dash: dash.value}));
      const widthField = field("Width", width);
      const dashField = field("Pattern", dash);
      const resetColor = button("Default color", () => {
        active()?.resetColor?.();
        render();
      });
      stylePanel.append(widthField, dashField, resetColor);
      panel.append(bar, notePanel, stylePanel);
      return {panel, heading, color, colorField, styleButton, noteButton, sound, lock, deleteButton,
        notePanel, note, stylePanel, widthField, dashField, width, dash, resetColor};
    }

    function render() {
      const item = active();
      if (!item) return;
      target = item;
      const {label, kind, note, color, width, dash, locked, alertId} = item;
      const editable = typeof item.update === "function";
      const hasColor = editable && color !== undefined;
      const hasNote = editable && note !== undefined;
      const hasWidth = editable && Number.isFinite(width);
      const hasDash = editable && typeof dash === "string";
      const hasLock = editable && typeof locked === "boolean";
      const hasReset = hasColor && typeof item.resetColor === "function";
      const canAlert = Boolean(alertId && alert);
      const canRemove = typeof item.remove === "function";
      const displayColor = hexColor.test(color) ? color : hexColor.test(item.defaultColor) ? item.defaultColor : defaultColor;
      const state = JSON.stringify([label, kind, note, color, displayColor, width, dash, locked, editor, editable,
        hasReset, canAlert, canRemove]);
      if (state === lastState) return;
      lastState = state;

      ui.heading.textContent = label;
      ui.heading.title = label;
      ui.colorField.hidden = !hasColor;
      ui.color.value = displayColor;
      ui.noteButton.hidden = !hasNote;
      ui.noteButton.title = note || "Edit line note";
      ui.noteButton.setAttribute("aria-expanded", String(editor === "note"));
      ui.noteButton.classList.toggle("has-note", Boolean(note));
      ui.styleButton.hidden = !hasWidth && !hasDash && !hasReset;
      ui.styleButton.setAttribute("aria-expanded", String(editor === "style"));
      ui.widthField.hidden = !hasWidth;
      if (hasWidth) {
        const widths = kind === "drawing" ? [1, 1.5, 2, 3, 4, 5] : [1, 1.3, 1.5, 2, 3, 4, 5, 6, 7, 8];
        if (!widths.includes(width)) widths.push(width);
        widths.sort((left, right) => left - right);
        const signature = widths.join(",");
        if (signature !== lastWidths) {
          lastWidths = signature;
          options(ui.width, widths.map(value => [String(value), value + " px"]));
        }
        ui.width.value = String(width);
      }
      ui.dashField.hidden = !hasDash;
      ui.dash.value = dash ?? "solid";
      ui.resetColor.hidden = !hasReset;
      ui.notePanel.hidden = !hasNote || editor !== "note";
      ui.stylePanel.hidden = ui.styleButton.hidden || editor !== "style";
      ui.sound.hidden = !canAlert;
      ui.lock.hidden = !hasLock;
      ui.lock.textContent = locked ? "Unlock" : "Lock";
      ui.lock.setAttribute("aria-pressed", String(Boolean(locked)));
      ui.deleteButton.hidden = !canRemove;
      ui.deleteButton.textContent = kind === "drawing" ? "Delete" : "Hide";
      position();
    }

    function open(item, x, y) {
      if (typeof item?.id !== "string" || !item.label) return false;
      if (!ui) ui = create();
      const host = document.fullscreenElement || document.body;
      if (ui.panel.parentElement !== host) host.append(ui.panel);
      const bounds = canvas.getBoundingClientRect();
      anchor = {x: Number.isFinite(x) ? x : bounds.left + bounds.width / 2,
        y: Number.isFinite(y) ? y : bounds.top + bounds.height / 2};
      target = item;
      lastState = editor = null;
      ui.panel.hidden = false;
      render();
      focus();
      return isOpen();
    }

    document.addEventListener("pointerdown", event => {
      if (isOpen() && !ui.panel.contains(event.target)) close();
    });
    window.addEventListener("resize", () => {
      if (!chart.hidden) position();
    });
    document.addEventListener("fullscreenchange", () => close());

    return {open, close, refresh: render, isOpen, focus};
  }

  window.nqChartLineMenu = {build};
})();
