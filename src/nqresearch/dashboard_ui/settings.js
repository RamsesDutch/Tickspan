(() => {
  const appearance = window.nqAppearance;
  const page = document.getElementById("settings-page");
  if (!appearance || !page) return;

  const byId = (name) => document.getElementById("settings-" + name);
  const font = byId("font-scale");
  const opacity = byId("image-opacity");
  const fit = byId("image-fit");
  const imageAxes = byId("image-axes");
  const imageX = byId("image-x");
  const imageY = byId("image-y");
  const centerImage = byId("image-center");
  const feedback = byId("feedback");
  const file = byId("image-file");
  const choose = byId("image-choose");
  const remove = byId("image-remove");
  const resetAll = byId("reset-all");
  const preview = byId("preview-image");
  const alertSound = window.nqAlertAudio;
  const soundFile = byId("sound-file");
  const soundChoose = byId("sound-choose");
  const soundPreview = byId("sound-preview");
  const soundRemove = byId("sound-remove");
  const soundFeedback = byId("sound-feedback");
  const defaults = appearance.defaults;
  const colorLabels = {
    primary: "Primary",
    secondary: "Secondary",
    background: "Page background",
    panel: "Panels",
    surface: "Raised surfaces",
    text: "Text",
    muted: "Muted text",
    positive: "Positive",
    negative: "Negative",
    warning: "Warning",
  };
  const fields = new Map();
  let pending = false;
  let soundPending = false;
  let drag = null;

  function report(message, error = false) {
    feedback.textContent = message;
    feedback.dataset.error = String(error);
  }

  function apply(patch, message = "") {
    const saved = appearance.set(patch);
    if (saved === false) report("Changes apply in this window. Browser storage is unavailable.", true);
    else report(message);
  }

  for (const [key, label] of Object.entries(colorLabels)) {
    const row = byId("color-template").content.firstElementChild.cloneNode(true);
    const swatch = row.querySelector(".settings-color-swatch");
    const name = row.querySelector(".settings-color-name");
    const code = row.querySelector(".settings-color-code");
    swatch.id = "settings-swatch-" + key;
    name.htmlFor = swatch.id;
    name.textContent = label;
    code.setAttribute("aria-label", label + " hex color");
    swatch.addEventListener("input", () => {
      code.value = swatch.value;
      code.removeAttribute("aria-invalid");
      apply({colors: {[key]: swatch.value}});
    });
    code.addEventListener("change", () => {
      const hex = code.value.trim().replace(/^#?/, "#");
      if (!/^#[0-9a-f]{6}$/i.test(hex)) {
        code.setAttribute("aria-invalid", "true");
        report("Enter a six-digit hex color such as #80E7C3.", true);
        return;
      }
      code.value = hex.toLowerCase();
      code.removeAttribute("aria-invalid");
      apply({colors: {[key]: code.value}});
    });
    code.addEventListener("keydown", (event) => {
      if (event.key === "Enter") code.blur();
      else if (event.key === "Escape") {
        code.value = appearance.get().colors[key];
        code.removeAttribute("aria-invalid");
        report("");
      }
    });
    fields.set(key, {swatch, code});
    byId("color-controls").append(row);
  }

  function renderPosition(input, axis, value, start, end, disabled) {
    const label = value === 0 ? start : value === 100 ? end : value === 50 ? "Center" : value + "%";
    input.value = value;
    input.disabled = disabled;
    input.setAttribute("aria-valuetext", label.endsWith("%") ? label + " from " + start.toLowerCase() : label);
    byId("image-" + axis + "-value").value = label;
  }

  function render() {
    if (drag) finishDrag(false);
    const settings = appearance.get();
    const image = appearance.background();
    font.value = settings.fontScale;
    byId("font-value").value = settings.fontScale + "%";
    font.setAttribute("aria-valuetext", settings.fontScale + "%");
    for (const [key, {swatch, code}] of fields) {
      swatch.value = settings.colors[key];
      if (document.activeElement !== code) {
        code.value = settings.colors[key];
        code.removeAttribute("aria-invalid");
      }
    }
    opacity.value = settings.imageOpacity;
    byId("opacity-value").value = settings.imageOpacity + "%";
    opacity.setAttribute("aria-valuetext", settings.imageOpacity + "%");
    opacity.disabled = pending || !image;
    fit.value = settings.imageFit;
    fit.disabled = pending || !image;
    imageAxes.checked = settings.imageClipToPlot;
    imageAxes.disabled = pending || !image;
    renderPosition(imageX, "x", settings.imageX, "Left", "Right", pending || !image);
    renderPosition(imageY, "y", settings.imageY, "Top", "Bottom", pending || !image);
    centerImage.disabled = pending || !image || (settings.imageX === 50 && settings.imageY === 50);
    byId("preview-image-hint").hidden = !image;
    choose.disabled = pending;
    remove.disabled = pending;
    remove.hidden = !image;
    resetAll.disabled = pending || soundPending;
    byId("image-name").textContent = image ? image.name || "Chart background image" : "No image selected";
    if (image) {
      if (preview.getAttribute("src") !== image.url) preview.src = image.url;
      preview.style.opacity = String(settings.imageOpacity / 100);
      if (!pending) preview.setAttribute("data-draggable", "");
    } else {
      preview.removeAttribute("src");
    }
    if (pending || !image) preview.removeAttribute("data-draggable");
    preview.hidden = !image;
  }

  function renderSound() {
    const current = alertSound?.sound();
    byId("sound-name").textContent = current?.name || "Default chime";
    soundChoose.disabled = soundPending || pending || !alertSound;
    soundPreview.disabled = soundChoose.disabled;
    soundRemove.disabled = soundChoose.disabled;
    soundRemove.hidden = !current;
    resetAll.disabled = pending || soundPending;
  }

  function reportSound(message, error = false) {
    soundFeedback.textContent = message;
    soundFeedback.dataset.error = String(error);
  }

  async function changeSound(operation, working, done, failed) {
    if (pending || soundPending) return;
    soundPending = true;
    renderSound();
    reportSound(working);
    try {
      await operation();
      reportSound(done);
    } catch (error) {
      reportSound(error instanceof Error && error.message ? error.message : failed, true);
    } finally {
      soundPending = false;
      renderSound();
    }
  }

  function beginDrag(event) {
    if (drag || pending || preview.hidden || event.button !== 0 || !event.isPrimary
        || !preview.naturalWidth || !preview.naturalHeight) return;
    const {width, height} = preview.getBoundingClientRect();
    if (!width || !height) return;
    const {imageFit, imageX, imageY} = appearance.get();
    const widthRatio = width / preview.naturalWidth;
    const heightRatio = height / preview.naturalHeight;
    const scale = imageFit === "cover" ? Math.max(widthRatio, heightRatio) : Math.min(widthRatio, heightRatio);
    const spanX = width - preview.naturalWidth * scale;
    const spanY = height - preview.naturalHeight * scale;
    if (Math.abs(spanX) < 1 && Math.abs(spanY) < 1) return;
    drag = {pointer: event.pointerId, x: event.clientX, y: event.clientY, imageX, imageY,
      spanX, spanY, nextX: imageX, nextY: imageY};
    preview.setPointerCapture(event.pointerId);
    preview.setAttribute("data-dragging", "");
    event.preventDefault();
  }

  function dragPosition(value, span, delta) {
    return Math.abs(span) < 1 ? value : Math.max(0, Math.min(100, Math.round(value + 100 * delta / span)));
  }

  function moveDrag(event) {
    if (!drag || drag.pointer !== event.pointerId) return;
    const nextX = dragPosition(drag.imageX, drag.spanX, event.clientX - drag.x);
    const nextY = dragPosition(drag.imageY, drag.spanY, event.clientY - drag.y);
    if (nextX === drag.nextX && nextY === drag.nextY) return;
    drag.nextX = nextX;
    drag.nextY = nextY;
    preview.style.objectPosition = nextX + "% " + nextY + "%";
  }

  function finishDrag(commit) {
    const {pointer, imageX, imageY, nextX, nextY} = drag;
    drag = null;
    if (preview.hasPointerCapture(pointer)) preview.releasePointerCapture(pointer);
    preview.style.objectPosition = "";
    preview.removeAttribute("data-dragging");
    if (commit && (imageX !== nextX || imageY !== nextY)) apply({imageX: nextX, imageY: nextY});
  }

  async function changeImage(action, progress, success, failure) {
    if (pending) return;
    pending = true;
    render();
    report(progress);
    try {
      const result = await action();
      if (result === false) report("Browser storage is unavailable. This change could not be saved.", true);
      else report(success);
    } catch (error) {
      report(error instanceof Error && error.message ? error.message : failure, true);
    } finally {
      pending = false;
      render();
    }
  }

  font.addEventListener("input", () => apply({fontScale: font.valueAsNumber}));
  opacity.addEventListener("input", () => apply({imageOpacity: opacity.valueAsNumber}));
  fit.addEventListener("change", () => apply({imageFit: fit.value}));
  imageAxes.addEventListener("change", () => apply({imageClipToPlot: imageAxes.checked}));
  imageX.addEventListener("input", () => apply({imageX: imageX.valueAsNumber}));
  imageY.addEventListener("input", () => apply({imageY: imageY.valueAsNumber}));
  centerImage.addEventListener("click", () => apply({imageX: defaults.imageX, imageY: defaults.imageY}));
  preview.addEventListener("pointerdown", beginDrag);
  preview.addEventListener("pointermove", moveDrag);
  preview.addEventListener("pointerup", (event) => {
    if (!drag || drag.pointer !== event.pointerId) return;
    moveDrag(event);
    finishDrag(true);
  });
  for (const name of ["pointercancel", "lostpointercapture"]) preview.addEventListener(name, (event) => {
    if (drag && drag.pointer === event.pointerId) finishDrag(false);
  });
  byId("reset-size").addEventListener("click", () => apply({fontScale: defaults.fontScale}, "Default text size restored."));
  byId("reset-colors").addEventListener("click", () => apply({colors: defaults.colors}, "Default colors restored."));
  choose.addEventListener("click", () => file.click());
  file.addEventListener("change", () => {
    const image = file.files[0];
    file.value = "";
    if (image) changeImage(() => appearance.setBackground(image), "Preparing image…",
      "Chart background updated.", "Could not save the chart background.");
  });
  remove.addEventListener("click", async () => {
    await changeImage(() => appearance.clearBackground(), "Removing image…",
      "Chart background removed.", "Could not remove the chart background.");
    if (remove.hidden) choose.focus();
  });
  resetAll.addEventListener("click", async () => {
    await changeImage(async () => {
      renderSound();
      await appearance.reset();
      await alertSound?.clear();
      reportSound("");
    }, "Restoring defaults…", "Settings restored to defaults.", "Could not restore the default settings.");
    renderSound();
  });
  soundChoose.addEventListener("click", () => soundFile.click());
  soundFile.addEventListener("change", () => {
    const file = soundFile.files[0];
    soundFile.value = "";
    if (file) void changeSound(() => alertSound.setFile(file), "Checking MP3…",
      "MP3 saved for chart alerts.", "Could not save this MP3.");
  });
  soundPreview.addEventListener("click", () => changeSound(async () => {
    const kind = alertSound.sound() ? "uploaded" : "default";
    if (!await alertSound.enable() || !await alertSound.play(kind, false)) {
      throw new Error("Could not play this sound in your browser.");
    }
  }, "Preparing sound…", "", "Could not preview the alert sound."));
  soundRemove.addEventListener("click", async () => {
    await changeSound(() => alertSound.clear(), "Removing MP3…", "Default chime restored.", "Could not remove the MP3.");
    if (soundRemove.hidden) soundChoose.focus();
  });
  document.addEventListener("nq:appearance-change", render);
  document.addEventListener("nq:alert-audio-change", renderSound);
  render();
  renderSound();
})();
