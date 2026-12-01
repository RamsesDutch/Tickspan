"use strict";

(() => {
  const storeName = "alerts";
  const selectionKey = "selected";
  const syncKey = "nq-alert-audio-update";
  const limits = Object.freeze({bytes: 4 * 1024 * 1024, seconds: 60, playback: 10});
  const bitrates = {
    mpeg1: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    mpeg2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
  };
  let databaseRequest = null;
  let selection = null;
  let revision = 0;
  let context = null;
  let decoded = null;
  let decoding = null;
  const preview = Symbol();
  const playing = new Map();
  let loading;

  function openStore() {
    if (!databaseRequest) databaseRequest = new Promise((resolve, reject) => {
      if (!window.indexedDB) throw new Error("Browser sound storage is unavailable.");
      const request = window.indexedDB.open("nq-dashboard-audio", 1);
      request.onupgradeneeded = () => request.result.createObjectStore(storeName);
      request.onerror = () => reject(request.error);
      request.onblocked = () => reject(new Error("Browser sound storage is busy."));
      request.onsuccess = () => {
        const database = request.result;
        database.onversionchange = () => {
          database.close();
          databaseRequest = null;
        };
        resolve(database);
      };
    }).catch(error => {
      databaseRequest = null;
      throw error;
    });
    return databaseRequest;
  }

  async function transaction(mode, operation) {
    const database = await openStore();
    return new Promise((resolve, reject) => {
      const change = database.transaction(storeName, mode);
      const request = operation(change.objectStore(storeName));
      change.oncomplete = () => resolve(request.result);
      change.onabort = () => reject(change.error);
    });
  }

  function id() {
    return window.crypto?.randomUUID?.() || Date.now() + ":" + Math.random();
  }

  function announce() {
    document.dispatchEvent(new CustomEvent("nq:alert-audio-change"));
  }

  function publish() {
    try { window.localStorage.setItem(syncKey, id()); }
    catch { /* The saved sound still loads in newly opened windows. */ }
  }

  function sound() {
    return selection ? {name: selection.name} : null;
  }

  function stop(key) {
    const player = playing.get(key)?.player;
    playing.delete(key);
    if (player) {
      try { player.stop(); }
      catch { /* The sound already ended. */ }
    }
  }

  function use(next, buffer = null) {
    if ((next?.id ?? null) === (selection?.id ?? null)) return;
    if (selection) {
      for (const [key, request] of playing) if (request.kind === "uploaded") stop(key);
    }
    selection = next;
    decoded = buffer;
    decoding = null;
    if (next && readyToPlay() && !buffer) void prepare();
    announce();
  }

  function restore() {
    const requestRevision = ++revision;
    loading = transaction("readonly", store => store.get(selectionKey)).then(record => {
      if (revision !== requestRevision) return;
      const valid = typeof record?.id === "string" && typeof record.name === "string"
        && typeof record.file?.arrayBuffer === "function" && record.file.size <= limits.bytes;
      use(valid ? record : null);
    }).catch(() => {});
    return loading;
  }

  // Validate MPEG Layer III frames and bound decoding work before handing the
  // bytes to the browser. A leading ID3v2 tag is allowed, as is a trailing tag.
  function mp3Duration(bytes) {
    let offset = 0;
    if (bytes[0] === 73 && bytes[1] === 68 && bytes[2] === 51 && bytes.length >= 10) {
      const size = bytes.subarray(6, 10);
      if (size.some(value => value > 127)) return null;
      offset = 10 + size.reduce((total, value) => 128 * total + value, 0);
      if (bytes[3] === 4 && (bytes[5] & 16)) offset += 10;
    }
    let frames = 0;
    let duration = 0;
    while (offset + 4 <= bytes.length) {
      const header = bytes[offset + 1];
      const version = (header >> 3) & 3;
      const rateByte = bytes[offset + 2];
      const rateIndex = (rateByte >> 2) & 3;
      const mpeg1 = version === 3;
      const bitrate = bitrates[mpeg1 ? "mpeg1" : "mpeg2"][rateByte >> 4];
      if (bytes[offset] !== 255 || (header & 0xe6) !== 0xe2 || version === 1 || rateIndex === 3 || !bitrate) break;
      const sampleRate = [44100, 48000, 32000][rateIndex] / (mpeg1 ? 1 : version === 2 ? 2 : 4);
      const length = Math.floor((mpeg1 ? 144000 : 72000) * bitrate / sampleRate) + ((rateByte >> 1) & 1);
      if (offset + length > bytes.length) break;
      frames++;
      duration += (mpeg1 ? 1152 : 576) / sampleRate;
      if (duration > limits.seconds + .1) return duration;
      offset += length;
    }
    return frames ? duration : null;
  }

  function audioContext() {
    const Audio = window.AudioContext || window.webkitAudioContext;
    if (!Audio) throw new Error("Audio playback is unavailable in this browser.");
    return context ??= new Audio();
  }

  async function setFile(file) {
    if (typeof file?.name !== "string" || !/\.mp3$/i.test(file.name) || !file.size) {
      throw new Error("Choose a nonempty MP3 file.");
    }
    if (file.size > limits.bytes) throw new Error("Choose an MP3 of 4 MiB or less.");
    const audio = audioContext();
    const bytes = await file.arrayBuffer();
    const duration = mp3Duration(new Uint8Array(bytes));
    if (duration === null) throw new Error("This file does not contain readable MP3 audio.");
    if (duration > limits.seconds + .1) throw new Error("Choose an MP3 that is 60 seconds or shorter.");
    let buffer;
    try { buffer = await audio.decodeAudioData(bytes); }
    catch { throw new Error("This MP3 could not be decoded."); }
    if (!(buffer?.duration > 0 && buffer.duration <= limits.seconds + .1)) {
      throw new Error("Choose an MP3 that is 60 seconds or shorter.");
    }
    const next = {id: id(), name: file.name.slice(0, 160), file};
    await transaction("readwrite", store => store.put(next, selectionKey));
    ++revision;
    use(next, buffer);
    publish();
    return sound();
  }

  async function clear() {
    await loading;
    if (!selection) return;
    await transaction("readwrite", store => store.delete(selectionKey));
    ++revision;
    use(null);
    publish();
  }

  function prepare() {
    if (!selection || decoded) return Promise.resolve(decoded);
    if (!decoding) {
      const record = selection;
      decoding = record.file.arrayBuffer().then(bytes => audioContext().decodeAudioData(bytes)).then(buffer => {
        if (record !== selection) return null;
        decoded = buffer;
        return buffer;
      }).catch(() => null);
    }
    return decoding;
  }

  function readyToPlay() { return context?.state === "running"; }

  async function enable() {
    try {
      const audio = audioContext();
      if (!readyToPlay()) await audio.resume();
      if (readyToPlay()) void prepare();
      return readyToPlay();
    } catch { return false; }
  }

  function track(key, request, player) {
    request.player = player;
    player.onended = () => { if (playing.get(key) === request) playing.delete(key); };
  }

  function playChime(audio, key, request) {
    const now = audio.currentTime;
    const tone = audio.createOscillator();
    const volume = audio.createGain();
    tone.type = "sine";
    tone.frequency.setValueAtTime(880, now);
    tone.frequency.setValueAtTime(660, now + .13);
    volume.gain.setValueAtTime(.0001, now);
    volume.gain.exponentialRampToValueAtTime(.18, now + .03);
    volume.gain.exponentialRampToValueAtTime(.0001, now + .28);
    tone.connect(volume);
    volume.connect(audio.destination);
    request.kind = "default";
    track(key, request, tone);
    tone.start(now);
    tone.stop(now + .28);
  }

  async function play(kind = "default", fallback = true, {id = preview, cancelled} = {}) {
    if (!readyToPlay() || cancelled?.()) return false;
    if (id !== preview) {
      for (const key of playing.keys()) if (key !== preview && key !== id) stop(key);
    }
    stop(id);
    const request = {kind, player: null};
    playing.set(id, request);
    try {
      if (kind === "uploaded") {
        const buffer = decoded || await loading?.then(prepare) || await prepare();
        if (playing.get(id) !== request) return false;
        if (cancelled?.()) {
          stop(id);
          return false;
        }
        if (buffer && buffer === decoded && readyToPlay()) {
          const player = context.createBufferSource();
          player.buffer = buffer;
          player.connect(context.destination);
          track(id, request, player);
          player.start(0, 0, Math.min(buffer.duration, limits.playback));
          return true;
        }
        if (!fallback || !readyToPlay()) {
          stop(id);
          return false;
        }
      }
      playChime(context, id, request);
      return true;
    } catch {
      if (playing.get(id) === request) stop(id);
      return false;
    }
  }

  window.addEventListener("storage", event => {
    if (event.key === syncKey || event.key === null) restore();
  });
  window.nqAlertAudio = {sound, setFile, clear, enable, readyToPlay, play, stop};
  if (window.indexedDB) restore();
})();
