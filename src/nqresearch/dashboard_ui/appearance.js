"use strict";

(() => {
  const preferenceKey = "nq-dashboard-appearance";
  const backgroundKey = "nq-chart-background";
  const backgroundStore = "background";
  const maxImageBytes = 12 * 1024 * 1024;
  const rasterTypes = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);
  const colorDefaults = Object.freeze({
    primary: "#80e7c3", secondary: "#344358", background: "#0b1017", panel: "#121a24",
    surface: "#171f2c", text: "#ecf1f7", muted: "#98a9bb", positive: "#80e7c3",
    negative: "#ffa7a1", warning: "#e7bd79",
  });
  const defaults = Object.freeze({
    fontScale: 100, imageOpacity: 35, imageFit: "cover", imageClipToPlot: true,
    imageX: 50, imageY: 50, colors: colorDefaults,
  });
  const cssColors = {
    primary: "--teal", secondary: "--secondary", background: "--background", panel: "--panel",
    surface: "--raised", text: "--text", muted: "--muted", positive: "--gain", negative: "--danger",
    warning: "--gold",
  };
  const root = document.documentElement;
  const hexColor = /^#[0-9a-f]{6}$/i;

  function percentage(value, floor, ceiling, fallback) {
    return Number.isInteger(value) && value >= floor && value <= ceiling ? value : fallback;
  }

  function sanitize(value, fallback = defaults) {
    return {
      fontScale: percentage(value?.fontScale, 80, 140, fallback.fontScale),
      imageOpacity: percentage(value?.imageOpacity, 0, 100, fallback.imageOpacity),
      imageFit: value?.imageFit === "contain" || value?.imageFit === "cover" ? value.imageFit : fallback.imageFit,
      imageClipToPlot: typeof value?.imageClipToPlot === "boolean" ? value.imageClipToPlot : fallback.imageClipToPlot,
      imageX: percentage(value?.imageX, 0, 100, fallback.imageX),
      imageY: percentage(value?.imageY, 0, 100, fallback.imageY),
      colors: Object.fromEntries(Object.keys(colorDefaults).map((key) => {
        const color = value?.colors?.[key];
        return [key, typeof color === "string" && hexColor.test(color) ? color.toLowerCase() : fallback.colors[key]];
      })),
    };
  }

  function readStorage(key) {
    try {
      return JSON.parse(window.localStorage.getItem(key) || "null");
    } catch {
      return null;
    }
  }

  function legacyBackground(value) {
    if (typeof value?.url !== "string" || value.url.length > 1_500_000
        || !/^data:image\/(?:png|jpeg|webp);base64,[a-z0-9+/]+={0,2}$/i.test(value.url)
        || typeof value.name !== "string" || !value.name.length) return null;
    return {url: value.url, name: value.name.slice(0, 160)};
  }

  let preferences = sanitize(readStorage(preferenceKey));
  let picture = legacyBackground(readStorage(backgroundKey));
  let backgroundRevision = 0;
  let backgroundRead = 0;
  let openingDatabase;
  let appliedPreferences;
  let appliedPicture;

  function setStyle(name, value) {
    if (value === null) root.style.removeProperty(name);
    else root.style.setProperty(name, value);
  }

  function accentInk(color) {
    const channels = [1, 3, 5].map((offset) => {
      const channel = parseInt(color.slice(offset, offset + 2), 16) / 255;
      return channel <= .04045 ? channel / 12.92 : ((channel + .055) / 1.055) ** 2.4;
    });
    const luminance = channels[0] * .2126 + channels[1] * .7152 + channels[2] * .0722;
    return luminance > .179 ? "#000000" : "#ffffff";
  }

  function applyTheme(fontScale, colors) {
    setStyle("--nq-type-scale", fontScale === 100 ? null : String(fontScale / 100));
    for (const [key, variable] of Object.entries(cssColors)) {
      setStyle(variable, colors[key] === colorDefaults[key] ? null : colors[key]);
    }
    setStyle("--accent-ink", colors.primary === colorDefaults.primary ? null : accentInk(colors.primary));
    setStyle("--accent-hover", colors.primary === colorDefaults.primary ? null :
      "color-mix(in srgb, var(--teal) 92%, var(--accent-ink))");
    setStyle("--page-glow", colors.background === colorDefaults.background ? null :
      "color-mix(in srgb, var(--background) 85%, var(--primary-glow, var(--teal)))");
    setStyle("--topbar-background", colors.background === colorDefaults.background ? null :
      "color-mix(in srgb, var(--background) 86%, var(--panel))");
    setStyle("--subtle", colors.text === colorDefaults.text && colors.muted === colorDefaults.muted ? null :
      "color-mix(in srgb, var(--text) 58%, var(--muted))");
    setStyle("--field", colors.surface === colorDefaults.surface && colors.background === colorDefaults.background ? null :
      "color-mix(in srgb, var(--background) 64%, var(--raised))");
    setStyle("--border", colors.secondary === colorDefaults.secondary ? null :
      "color-mix(in srgb, var(--secondary) 67%, var(--panel))");
    setStyle("--selected-border", colors.secondary === colorDefaults.secondary ? null : "var(--secondary)");
    setStyle("--selected-surface", colors.secondary === colorDefaults.secondary ? null :
      "color-mix(in srgb, var(--secondary) 62%, var(--raised))");
    setStyle("--secondary-hover", colors.secondary === colorDefaults.secondary && colors.surface === colorDefaults.surface
      ? null : "color-mix(in srgb, var(--raised) 64%, var(--secondary))");
    setStyle("--rule", colors.secondary === colorDefaults.secondary ? null :
      "color-mix(in srgb, var(--secondary) 50%, var(--panel))");
    setStyle("--plot-line", colors.secondary === colorDefaults.secondary ? null :
      "color-mix(in srgb, var(--secondary) 64%, var(--panel))");
    setStyle("--chart-text", colors.muted === colorDefaults.muted ? null : "var(--muted)");
  }

  function apply(announce = true) {
    const {fontScale, colors, imageOpacity, imageFit, imageClipToPlot, imageX, imageY} = preferences;
    const previous = appliedPreferences;
    const chartStyleChanged = !previous || previous.fontScale !== fontScale
      || Object.keys(colorDefaults).some(key => previous.colors[key] !== colors[key]);
    const pictureChanged = appliedPicture !== picture;
    if (!chartStyleChanged && !pictureChanged && previous.imageOpacity === imageOpacity
        && previous.imageFit === imageFit && previous.imageX === imageX && previous.imageY === imageY
        && previous.imageClipToPlot === imageClipToPlot) return;
    if (chartStyleChanged) applyTheme(fontScale, colors);
    if (pictureChanged) {
      setStyle("--chart-image", picture ? 'url("' + picture.url + '")' : null);
      root.toggleAttribute("data-nq-chart-picture", Boolean(picture));
    }
    if (pictureChanged || previous?.imageOpacity !== imageOpacity) {
      setStyle("--chart-image-opacity", picture ? String(imageOpacity / 100) : null);
    }
    if (pictureChanged || previous?.imageFit !== imageFit) setStyle("--chart-image-fit", picture ? imageFit : null);
    if (pictureChanged || previous?.imageX !== imageX || previous?.imageY !== imageY) {
      setStyle("--chart-image-position", picture ? imageX + "% " + imageY + "%" : null);
    }
    if (pictureChanged || previous?.imageClipToPlot !== imageClipToPlot) {
      root.toggleAttribute("data-nq-chart-picture-clipped", Boolean(picture) && imageClipToPlot);
    }
    appliedPreferences = preferences;
    appliedPicture = picture;
    if (announce) document.dispatchEvent(new CustomEvent("nq:appearance-change", {detail: {chartStyleChanged}}));
  }

  function get() {
    return {...preferences, colors: {...preferences.colors}};
  }

  function set(patch) {
    preferences = sanitize(patch, preferences);
    let saved = true;
    try {
      window.localStorage.setItem(preferenceKey, JSON.stringify(preferences));
    } catch {
      saved = false;
    }
    apply();
    return saved;
  }

  function displayBackground(next, revision = backgroundRevision) {
    const previous = picture;
    picture = next;
    backgroundRevision = revision;
    if (previous?.url === next?.url && previous?.name === next?.name) return;
    apply();
    if (previous?.url.startsWith("blob:")) URL.revokeObjectURL(previous.url);
  }

  function openBackgroundStore() {
    if (openingDatabase) return openingDatabase;
    openingDatabase = new Promise((resolve, reject) => {
      if (!window.indexedDB) {
        reject(new Error("Browser image storage is unavailable."));
        return;
      }
      const request = window.indexedDB.open("nq-dashboard-images", 1);
      request.onupgradeneeded = () => request.result.createObjectStore(backgroundStore);
      request.onerror = () => reject(request.error);
      request.onblocked = () => reject(new Error("Browser image storage is busy."));
      request.onsuccess = () => {
        const database = request.result;
        database.onversionchange = () => {
          database.close();
          openingDatabase = null;
        };
        resolve(database);
      };
    }).catch((error) => {
      openingDatabase = null;
      throw error;
    });
    return openingDatabase;
  }

  async function transactBackground(mode, operation) {
    const database = await openBackgroundStore();
    return new Promise((resolve, reject) => {
      const transaction = database.transaction(backgroundStore, mode);
      let result;
      transaction.oncomplete = () => resolve(result);
      transaction.onabort = () => reject(transaction.error);
      operation(transaction.objectStore(backgroundStore), (value) => { result = value; });
    });
  }

  function saveBackground(blob, name) {
    return transactBackground("readwrite", (store, complete) => {
      const current = store.get("selected");
      current.onsuccess = () => {
        const revision = current.result?.revision;
        const record = {blob, name, revision: (Number.isSafeInteger(revision) ? revision : 0) + 1};
        store.put(record, "selected");
        complete(record);
      };
    });
  }

  async function restoreBackground() {
    const read = ++backgroundRead;
    const saved = readStorage(backgroundKey);
    const legacy = legacyBackground(saved);
    let record;
    try {
      record = await transactBackground("readonly", (store, complete) => {
        const request = store.get("selected");
        request.onsuccess = () => complete(request.result);
      });
    } catch {
      // A legacy background can still be displayed if IndexedDB is unavailable.
      if (read === backgroundRead && saved === null) displayBackground(null);
      return;
    }
    if (read !== backgroundRead || (record && record.revision < backgroundRevision)) return;
    if (!record) {
      displayBackground(legacy);
    } else if (record.blob instanceof Blob && rasterTypes.has(record.blob.type) && record.blob.size <= maxImageBytes) {
      if (record.revision !== backgroundRevision || !picture) {
        displayBackground({url: URL.createObjectURL(record.blob), name: record.name}, record.revision);
      }
    } else {
      displayBackground(null, record.revision);
    }
  }

  function publishBackground(revision) {
    try {
      if ((readStorage(backgroundKey)?.revision || 0) < revision) {
        window.localStorage.setItem(backgroundKey, JSON.stringify({revision}));
      }
    } catch {
      // The original remains in IndexedDB and can be restored on reload.
    }
  }

  async function clearBackground() {
    let record;
    try {
      record = await saveBackground(null, "");
    } catch {
      if (picture?.url.startsWith("blob:") || readStorage(backgroundKey)?.revision) {
        throw new Error("The chart background could not be removed from browser storage.");
      }
      try {
        window.localStorage.removeItem(backgroundKey);
      } catch {
        throw new Error("Browser storage is unavailable.");
      }
    }
    if (!record || record.revision >= backgroundRevision) {
      ++backgroundRead;
      displayBackground(null, record?.revision);
    }
    if (record) publishBackground(record.revision);
  }

  async function reset() {
    await clearBackground();
    return set(defaults);
  }

  function imageType(buffer) {
    const bytes = new Uint8Array(buffer);
    const prefix = String.fromCharCode(...bytes.slice(0, 12));
    if ([137, 80, 78, 71, 13, 10, 26, 10].every((value, index) => bytes[index] === value)) return "image/png";
    if (bytes[0] === 255 && bytes[1] === 216 && bytes[2] === 255) return "image/jpeg";
    if (prefix.startsWith("RIFF") && prefix.slice(8, 12) === "WEBP") return "image/webp";
    if (prefix.startsWith("GIF87a") || prefix.startsWith("GIF89a")) return "image/gif";
    return null;
  }

  async function setBackground(file) {
    if (!(file instanceof Blob) || file.size < 12 || file.size > maxImageBytes) {
      throw new Error("Choose an image up to 12 MiB.");
    }
    const type = imageType(await file.slice(0, 12).arrayBuffer());
    if (!type) throw new Error("Choose a PNG, JPEG, WebP, or GIF image.");
    const original = new Blob([file], {type});
    const name = (file.name || "Chart background").slice(0, 160);
    const url = URL.createObjectURL(original);
    try {
      const image = new Image();
      image.src = url;
      try {
        await image.decode();
      } catch {
        throw new Error("This image could not be opened.");
      }
      const {naturalWidth: width, naturalHeight: height} = image;
      if (!width || !height || width * height > 40_000_000) {
        throw new Error("Choose an image under 40 megapixels.");
      }
      let record;
      try {
        record = await saveBackground(original, name);
      } catch {
        throw new Error("The chart background could not be saved. Check browser image storage.");
      }
      if (record.revision >= backgroundRevision) {
        ++backgroundRead;
        displayBackground({url, name}, record.revision);
      }
      publishBackground(record.revision);
      return window.nqAppearance.background();
    } finally {
      if (picture?.url !== url) URL.revokeObjectURL(url);
    }
  }

  window.addEventListener("storage", (event) => {
    if (event.key !== null && event.key !== preferenceKey && event.key !== backgroundKey) return;
    if (event.key === null || event.key === preferenceKey) {
      preferences = sanitize(readStorage(preferenceKey));
      apply();
    }
    if (event.key === null || event.key === backgroundKey) void restoreBackground();
  });

  window.nqAppearance = {
    defaults, get, set, reset, setBackground, clearBackground,
    background: () => picture ? {...picture} : null,
    fontSize: (size) => size * preferences.fontScale / 100,
  };
  apply(false);
  void restoreBackground();
})();
