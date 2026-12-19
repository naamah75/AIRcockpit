"use strict";

const field = (id) => document.getElementById(id);
const refresh = field("refresh");
const tabs = Array.from(document.querySelectorAll(".session-tabs [role=tab]"));
const deviceTabs = Array.from(document.querySelectorAll(".device-tabs [role=tab]"));
const layoutControl = field("session-layout");
const deviceShortcuts = Array.from(field("acquisition-devices").querySelectorAll("[data-device]"));
const simulatedPowerButtons = document.querySelectorAll("[data-simulated-power]");
const layoutPreference = "aircockpit.session-layout";
const number = new Intl.NumberFormat("it-IT", { maximumFractionDigits: 2 });
const instant = new Intl.DateTimeFormat("it-IT", { dateStyle: "medium", timeStyle: "medium" });
const captureStates = {
  complete: "Completata",
  exposing: "Esposizione in corso",
  idle: "Inattiva",
  start: "Ultimo evento: inizio esposizione",
  downloading: "Scaricamento del frame",
  target_delay: "In attesa dell’orario previsto",
};
const notices = {
  connecting: "Connessione alla sorgente degli eventi.",
  ready: "Premi Leggi stato per interrogare l’ASIAIR una sola volta.",
  authentication_required: "Lettura diretta sospesa. L’app ASIAIR può fornire misure tramite AIRbridge in modalità live.",
  unavailable: "Lettura non riuscita. Controlla la rete e riprova quando opportuno.",
  capture_unavailable: "Lo snapshot non contiene dati di sessione leggibili.",
  off: "L’ASIAIR simulato è spento.",
  restarting: "L’ASIAIR simulato si sta riavviando.",
};
let mode;
let fetching = false;
let history = {};
let visibleSeries = [];
let currentImage;
let currentExposure;
let powerControl;
let powerRequestPending = false;
const clockTime = new Intl.DateTimeFormat("it-IT", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const eventDate = new Intl.DateTimeFormat("it-IT", { dateStyle: "medium" });
const times = new Intl.DateTimeFormat("it-IT", { hour: "2-digit", minute: "2-digit" });
const eventNames = {
  Exposure: "Esposizione", SaveImage: "Salvataggio frame", Sequence: "Sequenza",
  Target: "Oggetto", MeridianFlip: "Meridian flip", AutoFocus: "Autofocus",
  Alert: "Allarme", Warning: "Avviso", PiStatus: "Controller ASIAIR",
  PowerSupply: "Alimentazione", Mount: "Montatura", Temperature: "Temperatura camera",
  CoolerPower: "Potenza cooler", EAFStatusChange: "EAF",
  GuideGain: "Gain camera guida", GuideBinning: "Binning camera guida",
  GuideExposure: "Esposizione guida", GuideEquipment: "Camera guida", GuideSensor: "Sensore guida",
  GuideState: "Stato guida", GuideSettings: "Impostazioni guida",
  CameraGain: "Gain impostato", CameraBinning: "Binning camera", CameraExposure: "Posa impostata",
  CameraTarget: "Temperatura obiettivo", FocalLength: "Focale", CameraName: "Camera",
  Storage: "Archivio", Dither: "Dither",
};
const eventStates = {
  start: "avvio", complete: "completato", downloading: "scaricamento",
  frame_start: "inizio frame", frame_complete: "frame completato",
  is_overtemp: "temperatura elevata", is_undervolt: "sottotensione", is_over_current: "corrente eccessiva",
};

const eventSources = {
  app_capture: "PCAP Android", relay_capture: "PCAP Raspberry", relay_live: "Raspberry",
  direct: "Lettura AIRcockpit",
};
const captureSources = new Set(["app_capture", "relay_capture"]);
const metricLabels = {
  guide_state: {
    stopped: "Ferma", idle: "Inattiva", looping: "Loop in corso", guiding: "In guida",
    calibrating: "In calibrazione", paused: "In pausa", lostlock: "Stella persa", selected: "Stella selezionata",
  },
  mount_home: { true: "Raggiunta", false: "Non confermata" },
  mount_motion: { none: "Ferma", slew: "In movimento", slewing: "In movimento", move: "In movimento", moving: "In movimento", goto: "In movimento" },
  mount_run_mode: { eq: "Equatoriale", altaz: "Altazimutale", az: "Altazimutale" },
  mount_slew_rate: { max: "Massima" },
  mount_beep_volume: { close: "Disattivato", low: "Basso", high: "Alto" },
  pier_side: { east: "Est", west: "Ovest", unknown: "Sconosciuto" },
};
const readingUnits = {
  controller_c: "°C", camera_c: "°C", eaf_c: "°C", eaf_position: "passi", cooler_pct: "%",
  input_voltage_v: "V", input_current_a: "A", power_w: "W",
  mount_alt_deg: "°", az_deg: "°", eaf_limit: "passi",
  camera_gain: "", camera_bin: "", camera_exposure_s: "s", camera_target_c: "°C", focal_length_mm: "mm",
  storage_free_mb: "MB", storage_total_mb: "MB", dither_interval: "", dither_settle: "″",
  guide_exposure_ms: "ms", guide_sensor_width: "px", guide_sensor_height: "px",
  guide_pixel_um: "µm", guide_focal_length_mm: "mm",
};

function metricText(metrics, key, unit) {
  const value = metrics[key]?.value;
  if (key === "sidereal_time_hours") return coordinate(value, true);
  const label = metricLabels[key]?.[String(value).toLowerCase()];
  if (typeof label === "string") return label;
  if (typeof value === "boolean") return value ? "Abilitato" : "Disabilitato";
  if (typeof value === "string") return value;
  return Number.isFinite(value) ? number.format(value) + (unit ? " " + unit : "") : "—";
}

function updateMetricAge(badge, now) {
  const age = Math.max(0, Math.floor(now - Number(badge.dataset.observedAt)));
  const [seconds, unit] = age < 60 ? [1, "s"] : age < 3600 ? [60, "min"] :
    age < 86400 ? [3600, "h"] : [86400, "g"];
  badge.textContent = Math.floor(age / seconds) + " " + unit + " fa";
  badge.classList.toggle("metric-age-old", age >= 60);
}

function setAgeBadge(badge, stamp) {
  badge.dateTime = new Date(stamp * 1000).toISOString();
  badge.dataset.observedAt = String(stamp);
  updateMetricAge(badge, Date.now() / 1000);
}

function showMetric(id, metrics, key, unit) {
  const node = field(id);
  const metric = metrics[key];
  const hasTime = Number.isFinite(metric?.at);
  const text = metricText(metrics, key, unit);
  const tile = node.closest("[data-protected-read]");
  const local = mode === "live" || mode === "device";
  const unavailable = local && (!hasTime || text === "—" ||
    captureSources.has(metric.source) || Date.now() / 1000 - metric.at >= 60);
  if (tile) tile.dataset.availability = unavailable ? "unavailable" : "";
  node.textContent = tile && unavailable && text === "—" ? "Non disponibile" : text;
  if (!hasTime) {
    if (tile && unavailable) node.title = "Misura assente. Vedi Info per le letture tramite app ASIAIR.";
    else node.removeAttribute("title");
    return;
  }
  const stamp = new Date(metric.at * 1000);
  node.title = (tile && unavailable ? "Ultima lettura · " : "") +
    instant.format(stamp) + " · " + (eventSources[metric.source] ?? "AIRcockpit");
  const badge = document.createElement("time");
  badge.className = "metric-age";
  setAgeBadge(badge, metric.at);
  node.append(badge);
}

function renderExposureCountdown(now) {
  const exposure = currentExposure;
  const remaining = exposure?.ends_at - now;
  let label = "—";
  if (exposure?.state === "start" && Number.isFinite(remaining)) {
    if (remaining > 0) {
      const seconds = Math.ceil(remaining);
      label = Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
    } else {
      label = "In attesa del frame";
    }
  } else if (exposure?.state === "downloading") {
    label = "Lettura camera";
  }
  field("overview-countdown").textContent = label;
  field("preview-countdown").textContent = label;
}

function duration(seconds) {
  const minutes = Math.ceil(Math.abs(seconds) / 60);
  return minutes >= 60 ? Math.floor(minutes / 60) + " h " + (minutes % 60) + " min" : minutes + " min";
}

function coordinate(value, isRA) {
  if (!Number.isFinite(value)) return "—";
  const seconds = Math.round(Math.abs(value) * 3600);
  const pad = (part) => String(part).padStart(2, "0");
  const parts = [pad(Math.floor(seconds / 3600)), pad(Math.floor(seconds / 60) % 60), pad(seconds % 60)];
  return isRA ? parts[0] + "h " + parts[1] + "m " + parts[2] + "s" :
    (value < 0 ? "−" : "+") + parts[0] + "° " + parts[1] + "′ " + parts[2] + "″";
}

function readingText(key, value, source) {
  if (["camera_name", "guide_name"].includes(key) && typeof value === "string") return value;
  if (key === "guide_state" && typeof value === "string") return metricLabels.guide_state[value.toLowerCase()] ?? value;
  if (key === "dither_enabled" && typeof value === "boolean") return value ? "abilitato" : "disabilitato";
  if (!Number.isFinite(value)) return "";
  if (key === "ra_hours") return "RA " + coordinate(value, true);
  if (key === "dec_deg") return "Dec " + coordinate(value, false);
  if (key === "guide_gain" || key === "guide_bin") return number.format(value);
  const unit = readingUnits[key];
  if (unit === undefined) return "";
  const prefix = {
    mount_alt_deg: "Alt ", az_deg: "Az ", storage_free_mb: "Liberi ", storage_total_mb: "Totali ",
    eaf_limit: "Limite ", dither_interval: "Intervallo ", dither_settle: "Soglia ",
    guide_sensor_width: "Larghezza ", guide_sensor_height: "Altezza ", guide_pixel_um: "Pixel ",
    guide_focal_length_mm: "Focale ",
  }[key] ?? "";
  const suffix = key === "power_w" && (source === "relay_capture" || source === "relay_live") ? " stimati" : "";
  return prefix + number.format(value) + (unit ? " " + unit : "") + suffix;
}

function mountStatusText(status, metrics) {
  if (status === "not_reported") return "Stato non riportato";
  if (status === "unavailable") return "Non raggiungibile";
  if (status === "authentication_required") return "Autenticazione richiesta";
  if (status !== "ok") return "—";
  const movement = metrics.mount_motion?.value?.toLowerCase();
  if (["slew", "slewing", "move", "moving", "goto"].includes(movement)) return "In movimento";
  if (metrics.mount_tracking?.value === true) return "In inseguimento";
  if (metrics.mount_home?.value === true && movement === "none") return "Home";
  return movement === "none" ? "Ferma" : "Collegata";
}

function renderGuide(guide) {
  for (const [id, key] of [
    ["guide-rms-total", "rms_total"], ["guide-rms-ra", "rms_ra"], ["guide-rms-dec", "rms_dec"],
    ["guide-error-ra", "ra_error"], ["guide-error-dec", "dec_error"],
    ["guide-frame", "frame"], ["guide-snr", "snr"],
    ["guide-star-mass", "star_mass"], ["guide-error-code", "error_code"],
  ]) {
    const value = guide?.[key];
    field(id).textContent = Number.isFinite(value) ? number.format(value) : "—";
  }
  const directions = { North: "Nord", South: "Sud", East: "Est", West: "Ovest" };
  for (const axis of ["ra", "dec"]) {
    const duration = guide?.[axis + "_duration_ms"];
    const direction = directions[guide?.[axis + "_direction"]];
    field("guide-impulse-" + axis).textContent = Number.isFinite(duration) ?
      number.format(duration) + " ms" + (duration > 0 && direction ? " · " + direction : "") : "—";
  }
  const note = field("guide-note");
  const badge = field("guide-time");
  badge.hidden = !Number.isFinite(guide?.at);
  if (badge.hidden) {
    note.textContent = "In attesa di campioni di guida.";
    return;
  }
  setAgeBadge(badge, guide.at);
  const details = [];
  if (guide.dither) details.push("Dithering");
  if (guide.settle) details.push("Assestamento");
  if (guide.rms_samples === 1) details.push("RMS su 1 campione");
  if (guide.rms_samples > 1) details.push("RMS su " + number.format(guide.rms_samples) + " campioni");
  details.push("Unità di errore e RMS da confermare");
  note.textContent = details.join(" · ");
}

function renderPowerControl(control) {
  powerControl = control;
  const available = control?.available === true;
  for (const button of simulatedPowerButtons) {
    button.disabled = !available || control.state !== "online" || powerRequestPending;
  }
  const stateText = {
    online: "Simulazione · ASIAIR acceso",
    restarting: "Simulazione · Riavvio in corso",
    off: "Simulazione · ASIAIR spento",
  };
  field("power-control-state").textContent = available ? stateText[control.state] ?? "Simulazione" :
    "Comandi solo in simulazione. Per spegnere o riavviare l’ASIAIR usa l’app ufficiale.";
}

async function requestSimulatedPower(action) {
  const prompts = {
    shutdown: "Spegnere l’ASIAIR simulato?",
    restart: "Riavviare l’ASIAIR simulato?",
  };
  if (!Object.hasOwn(prompts, action) || powerRequestPending || !powerControl?.available || powerControl.state !== "online" ||
      !window.confirm(prompts[action])) return;
  const error = field("power-control-error");
  error.hidden = true;
  powerRequestPending = true;
  renderPowerControl(powerControl);
  try {
    const response = await fetch("/api/simulation/power/" + action, { method: "POST" });
    const data = await response.json();
    if (data.power_control) renderPowerControl(data.power_control);
    if (!response.ok) throw new Error(data.error ?? "Comando non riuscito.");
  } catch (failure) {
    error.textContent = failure.message;
    error.hidden = false;
  } finally {
    powerRequestPending = false;
    renderPowerControl(powerControl);
    update();
  }
}

function renderTelemetry(data) {
  const metrics = data.metrics ?? {};
  renderGuide(data.guide);
  if (!powerRequestPending) renderPowerControl(data.power_control);
  const mountNotReported = data.mount_status === "not_reported";
  for (const [id, key, unit] of [
    ["camera-c", "camera_c", "°C"], ["cooler", "cooler_pct", "%"],
    ["volts", "input_voltage_v", "V"], ["amps", "input_current_a", "A"], ["watts", "power_w", "W"],
    ["controller-c", "controller_c", "°C"], ["eaf-c", "eaf_c", "°C"], ["eaf-position", "eaf_position", "passi"],
    ["guide-gain", "guide_gain", ""], ["guide-bin", "guide_bin", ""],
    ["guide-name", "guide_name", ""], ["guide-state", "guide_state", ""],
    ["guide-exposure", "guide_exposure_ms", "ms"], ["guide-pixel-size", "guide_pixel_um", "µm"],
    ["guide-focal-length", "guide_focal_length_mm", "mm"], ["guide-multi-star", "guide_multi_star", ""],
    ["guide-dark", "guide_dark", ""], ["guide-subframe", "guide_subframe", ""],
    ["guide-gain-min", "guide_gain_min", ""], ["guide-gain-max", "guide_gain_max", ""],
    ["guide-bin-max", "guide_bin_max", ""], ["guide-calibration-duration", "guide_calibration_duration", ""],
    ["guide-max-ra-duration", "guide_max_ra_duration", ""], ["guide-max-dec-duration", "guide_max_dec_duration", ""],
    ["guide-max-calibration-distance", "guide_max_calibration_distance", ""], ["guide-min-star-hfd", "guide_min_star_hfd", ""],
    ["guide-sticky-lock", "guide_sticky_lock", ""], ["guide-auto-load-calibration", "guide_auto_load_calibration", ""],
    ["guide-auto-rotate-calibration", "guide_auto_rotate_calibration", ""], ["guide-rotator-reversed", "guide_rotator_reversed", ""],
    ["guide-requires-ra-flip", "guide_requires_ra_flip", ""], ["guide-requires-dec-flip", "guide_requires_dec_flip", ""],
    ["guide-snap-mode", "guide_snap_mode", ""],
    ["camera-name", "camera_name", ""], ["camera-gain-setting", "camera_gain", ""],
    ["camera-exposure-setting", "camera_exposure_s", "s"], ["camera-bin", "camera_bin", ""],
    ["camera-target", "camera_target_c", "°C"], ["camera-focal-length", "focal_length_mm", "mm"],
    ["eaf-limit", "eaf_limit", "passi"], ["dither-enabled", "dither_enabled", ""],
    ["dither-interval", "dither_interval", ""], ["dither-settle", "dither_settle", "″"],
    ["storage-free", "storage_free_mb", "MB"], ["storage-total", "storage_total_mb", "MB"],
    ["main-temperature", "camera_c", "°C"], ["main-cooler", "cooler_pct", "%"],
  ]) {
    showMetric(id, metrics, key, unit);
  }
  const width = metrics.guide_sensor_width;
  const height = metrics.guide_sensor_height;
  const guideSensorSize = width && height ? {
    ...width, at: Math.min(width.at, height.at),
    value: number.format(width.value) + " × " + number.format(height.value) + " px",
  } : null;
  showMetric("guide-sensor-size", { size: guideSensorSize }, "size", "");
  const ra = metrics.ra_hours;
  const dec = metrics.dec_deg;
  const missingLive = (...ids) => mode === "live" && ids.some(id =>
    field(id).closest("[data-protected-read]")?.dataset.availability === "unavailable");
  const eafNote = field("eaf-note");
  eafNote.textContent = data.eaf_status === "closed" && !metrics.eaf_c && !metrics.eaf_position ?
    "Il canale di lettura segnala EAF chiuso." : missingLive("eaf-c", "eaf-position") ?
    "EAF senza dati recenti. Controlla il pannello EAF nell’app ASIAIR." : "";
  eafNote.hidden = !eafNote.textContent;
  const powerFlags = ["is_undervolt", "is_over_current", "is_overtemp"];
  const activeFlags = powerFlags.filter((key) => metrics[key]?.value === true && Date.now() / 1000 - metrics[key].at < 180);
  const powerNote = field("power-note");
  powerNote.dataset.alert = String(activeFlags.length > 0);
  const powerCapture = ["relay_live", "relay_capture"].includes(metrics.power_w?.source);
  field("watts-label").textContent = powerCapture ? "Potenza stimata" : "Potenza totale";
  const noElectricalData = !["input_voltage_v", "input_current_a", "power_w"].some((key) => metrics[key]);
  powerNote.textContent = [
    missingLive("volts", "amps") ? "Per volt e ampere lascia aperto Alimentazione nell’app ASIAIR via AIRbridge." :
      noElectricalData ? "Tensione, corrente e potenza non ricevute su questa connessione." : "",
    ...activeFlags.map((key) => eventStates[key]),
  ].filter(Boolean).join(" · ");
  powerNote.hidden = !powerNote.textContent;
  const trackMode = metrics.mount_tracking_mode?.value;
  const trackNames = { Sidereal: "Siderale", Solar: "Solare", Lunar: "Lunare" };
  field("main-mount-status").textContent = mountStatusText(data.mount_status, metrics);
  field("mount-tracking").textContent = data.mount_status !== "ok" ? "—" :
    metrics.mount_tracking?.value === true ? (trackNames[trackMode] ?? trackMode ?? "Attivo") :
    metrics.mount_tracking?.value === false ? "Disattivato" : "—";
  showMetric("mount-volts", data.mount_status === "ok" ? metrics : {}, "mount_voltage_v", "V");
  showMetric("mount-model", metrics, "mount_model", "");
  const mountMetrics = data.mount_status === "ok" ? metrics : {};
  showMetric("mount-motion", mountMetrics, "mount_motion", "");
  showMetric("mount-home", mountMetrics, "mount_home", "");
  showMetric("mount-pier-side", mountMetrics, "pier_side", "");
  showMetric("mount-firmware", mountMetrics, "mount_firmware", "");
  showMetric("mount-run-mode", mountMetrics, "mount_run_mode", "");
  showMetric("mount-guide-rate", mountMetrics, "mount_guide_rate", "×");
  showMetric("mount-slew-rate", mountMetrics, "mount_slew_rate", "");
  showMetric("mount-half-speed", mountMetrics, "mount_half_speed", "");
  showMetric("mount-beep-volume", mountMetrics, "mount_beep_volume", "");
  showMetric("mount-sidereal-time", mountMetrics, "sidereal_time_hours", "");
  showMetric("main-altitude", mountNotReported ? {} : metrics, "mount_alt_deg", "°");
  field("coordinates").textContent = !mountNotReported && (ra || dec) ?
    "RA " + coordinate(ra?.value, true) + " · Dec " + coordinate(dec?.value, false) : "Coordinate non disponibili";
  field("horizontal").textContent = !mountNotReported && (metrics.mount_alt_deg || metrics.az_deg) ?
    "Alt " + metricText(metrics, "mount_alt_deg", "°") + " · Az " + metricText(metrics, "az_deg", "°") : "";
  const now = Date.now() / 1000;
  currentExposure = data.exposure;
  renderExposureCountdown(now);
  const flip = metrics.flip_seconds;
  const flipLeft = Number.isFinite(flip?.value) ? flip.value - (now - flip.at) : null;
  field("flip").textContent = flipLeft > 0 ? "Tra " + duration(flipLeft) :
    metrics.flip_state ? (eventStates[metrics.flip_state.value] ?? metrics.flip_state.value) : "Conto alla rovescia non disponibile";
  const transit = metrics.transit_seconds;
  const untilTransit = Number.isFinite(transit?.value) ? transit.value - (now - transit.at) : null;
  field("transit").textContent = !mountNotReported && untilTransit !== null && now - transit.at < 180 ?
    "Transito stimato " + (untilTransit > 0 ? "tra " + duration(untilTransit) : duration(untilTransit) + " fa") : "";

  const preview = data.preview;
  const image = field("last-image");
  const imageMessage = field("image-message");
  if (preview && currentImage !== preview.at) {
    currentImage = preview.at;
    image.src = "/api/last-image?t=" + encodeURIComponent(preview.at);
    image.hidden = false;
  }
  imageMessage.hidden = Boolean(preview);
  imageMessage.textContent = data.preview_status === "unavailable" ? "Il canale immagini non ha restituito un’anteprima JPEG." :
    data.last_image ? "Frame salvato. Anteprima in attesa." : "In attesa della prossima anteprima.";
  const imageTime = field("image-time");
  imageTime.hidden = !Number.isFinite(preview?.received_at);
  if (!imageTime.hidden) {
    setAgeBadge(imageTime, preview.received_at);
    imageTime.title = "Ricevuta " + instant.format(new Date(preview.received_at * 1000));
  }
  field("image-name").textContent = preview ? preview.filename +
    (data.preview_status === "unavailable" ? " · Anteprima precedente" : "") : data.last_image?.filename ?? "";

  const events = data.log ?? [];
  field("empty-events").hidden = events.length !== 0;
  const list = field("event-log");
  const revision = JSON.stringify(events);
  if (list.dataset.revision !== revision) {
    list.dataset.revision = revision;
    list.replaceChildren(...events.map((event) => {
      const row = document.createElement("li");
      const when = document.createElement("time");
      const observed = new Date(event.at * 1000);
      when.dateTime = observed.toISOString();
      when.textContent = clockTime.format(observed);
      const origin = eventSources[event.source];
      if (event.source?.endsWith("_capture") || eventDate.format(observed) !== eventDate.format(Date.now())) {
        const date = document.createElement("small");
        date.textContent = eventDate.format(observed);
        when.append(date);
      }
      const message = document.createElement("span");
      const readings = Object.entries(event.readings ?? {}).map(([key, value]) => readingText(key, value, event.source));
      message.textContent = [
        eventNames[event.event] ?? event.event,
        event.state && (eventStates[event.state] ?? event.state),
        ...readings,
        origin,
      ].filter(Boolean).join(" · ");
      row.append(when, message);
      return row;
    }));
  }
  history = data.history ?? {};
  renderChart();
}

function renderChart() {
  const canvas = field("history-chart");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (width <= 0 || height <= 0) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  const end = Date.now() / 1000;
  const start = end - Number(field("chart-range").value) * 3600;
  const innerWidth = width - 58;
  const innerHeight = height - 38;
  const x = (stamp) => 29 + innerWidth * (stamp - start) / (end - start);
  const specs = [
    ["star_hfd_px", "Dimensione stellare", "px HFD", "#f7ba70"],
    ["eaf_c", "Temperatura EAF", "°C", "#65dfc5"],
    ["alt_deg", "Altezza puntata", "°", "#dfa3f9", [-10, 90]],
  ];
  visibleSeries = specs.map(([key, name, unit, color, range]) => {
    const samples = (history[key] ?? []).filter(([stamp, value]) => stamp >= start && stamp <= end && Number.isFinite(value));
    return { name, unit, color, samples, range };
  });
  ctx.font = "12px system-ui";
  ctx.textAlign = "center";
  for (let i = 0; i <= 4; i++) {
    const y = 10 + i * innerHeight / 4;
    ctx.strokeStyle = "#334449";
    ctx.beginPath();
    ctx.moveTo(29, y);
    ctx.lineTo(width - 29, y);
    ctx.stroke();
    ctx.fillStyle = "#a4b9b8";
    ctx.fillText(times.format(new Date((start + i * (end - start) / 4) * 1000)), 29 + i * innerWidth / 4, height - 8);
  }
  for (const { samples, range, color } of visibleSeries) {
    if (!samples.length) continue;
    const values = samples.map((p) => p[1]);
    let [min, max] = range ?? [Math.min(...values), Math.max(...values)];
    if (min === max) { min -= 1; max += 1; }
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    for (const [i, [stamp, value]] of samples.entries()) {
      const y = 10 + innerHeight * (1 - (value - min) / (max - min));
      if (!i || stamp - samples[i - 1][0] > 600) ctx.moveTo(x(stamp), y);
      else ctx.lineTo(x(stamp), y);
    }
    ctx.stroke();
    const [stamp, value] = samples.at(-1);
    ctx.beginPath();
    ctx.arc(x(stamp), 10 + innerHeight * (1 - (value - min) / (max - min)), 3, 0, Math.PI * 2);
    ctx.fill();
  }
  canvas.dataset.range = start + "," + end;
  field("chart-legend").replaceChildren(...visibleSeries.map(({ name, color, samples, unit }) => {
    const item = document.createElement("div");
    item.className = "legend-item";
    const dot = document.createElement("i");
    dot.className = "legend-dot";
    dot.style.backgroundColor = color;
    const text = document.createElement("span");
    text.textContent = name + " · " + (samples.length ? number.format(samples.at(-1)[1]) + " " + unit : "nessun dato");
    item.append(dot, text);
    return item;
  }));
}

function setConnectionLabel(label, tone) {
  const badge = field("link-state");
  if (badge.textContent !== label) badge.textContent = label;
  badge.dataset.tone = tone;
}

function renderConnection(data) {
  const link = data.connection ?? {};
  const labels = {
    online: ["ASIAIR collegato", "online"],
    checking: ["In attesa di risposta", "checking"],
    connecting: ["Connessione in corso", "checking"],
    reconnecting: ["In riconnessione", "offline"],
    ready: ["Lettura manuale", "neutral"],
    ok: ["Lettura riuscita", "online"],
    authentication_required: ["ASIAIR raggiungibile", "checking"],
    unavailable: ["ASIAIR non raggiungibile", "offline"],
  };
  const recorded = {simulation: ["Simulazione", "neutral"], capture: ["Cattura salvata", "neutral"]};
  setConnectionLabel(...(recorded[data.mode] ?? labels[link.state] ?? ["Verifica collegamento", "checking"]));
  for (const [id, label, value] of [
    ["device-address", "IP ASIAIR", link.asiair_ip],
    ["relay-address", "AIRbridge", link.relay_ip],
    ["last-reply", "Ultima risposta", Number.isFinite(link.last_reply_at) ? clockTime.format(new Date(link.last_reply_at * 1000)) : ""],
  ]) {
    const node = field(id);
    node.textContent = value ? label + " " + value : "";
    node.hidden = !value;
  }
}

function render(data) {
  mode = data.mode;
  field("reading-help").hidden = mode !== "live" && mode !== "device";
  const session = data.session ?? {};
  const completed = session.completed;
  const total = session.total;
  const hasProgress = Number.isFinite(completed) && Number.isFinite(total) && total > 0;
  const progress = hasProgress ? Math.min(100, Math.round(100 * completed / total)) : null;
  const notice = field("notice");
  renderConnection(data);
  field("refresh-label").textContent = mode === "device" ? "Leggi stato" : "Aggiorna";
  notice.textContent = notices[data.status] ?? "";
  notice.hidden = !notice.textContent;
  const awaitingSequence = mode === "live" && data.status === "waiting_for_events";
  field("target").textContent = session.target ?? (awaitingSequence ? "In attesa della sequenza" : "Non disponibile");
  field("plan").textContent = session.plan ?? "";
  const stateLabel = mode === "live" && session.state === "complete" ?
    "Ultimo evento: esposizione completata" : captureStates[session.state];
  const captureState = field("capture-state");
  captureState.textContent = stateLabel ?? session.state ??
    (session.working === true ? "Acquisizione in corso" : session.working === false ? "Inattiva" : "");
  captureState.hidden = !captureState.textContent;
  field("progress").value = progress ?? 0;
  field("progress").hidden = !hasProgress;
  field("percentage").parentElement.hidden = !hasProgress;
  field("percentage").textContent = hasProgress ? number.format(progress) + "%" : "";
  field("frames").textContent = hasProgress ?
    number.format(completed) + " di " + number.format(total) + " frame" :
    (awaitingSequence ? "Target e avanzamento compaiono al prossimo evento di sequenza." : "");
  field("remaining").textContent = hasProgress ? number.format(Math.max(0, total - completed)) : "—";
  field("exposure").textContent = Number.isFinite(session.exposure_seconds) ?
    number.format(session.exposure_seconds) + " s" : "—";
  field("gain").textContent = Number.isFinite(session.gain) ? number.format(session.gain) : "—";
  const observed = data.observed_at ? new Date(data.observed_at) : null;
  field("updated").textContent = observed && Number.isFinite(observed.getTime()) ?
    (mode === "capture" ? "Cattura del " : mode === "live" ? "Ultimo evento " : "Ultima lettura ") + instant.format(observed) :
    "";
  renderTelemetry(data);
}

async function update(manual = false) {
  if (fetching) return;
  fetching = true;
  refresh.disabled = true;
  try {
    const request = manual && mode === "device" ? ["/api/read", { method: "POST" }] : ["/api/status"];
    const response = await fetch(...request);
    if (!response.ok) throw new Error("Dashboard non raggiungibile");
    render(await response.json());
  } catch {
    setConnectionLabel("Monitor non raggiungibile", "offline");
    const notice = field("notice");
    notice.textContent = "Impossibile aggiornare la dashboard.";
    notice.hidden = false;
  } finally {
    fetching = false;
    refresh.disabled = false;
  }
}

function activateTab(group, tab) {
  for (const candidate of group) {
    const active = candidate === tab;
    candidate.setAttribute("aria-selected", String(active));
    candidate.tabIndex = active ? 0 : -1;
    field(candidate.getAttribute("aria-controls")).hidden = !active;
  }
}

function updateWorkspace() {
  const view = tabs.find((tab) => tab.getAttribute("aria-selected") === "true").getAttribute("aria-controls");
  const acquisition = layoutControl.value === "acquisition";
  const alongside = acquisition && view !== "immagine";
  const preview = field("immagine");
  preview.hidden = view !== "immagine" && !alongside;
  preview.setAttribute("role", alongside ? "region" : "tabpanel");
  preview.setAttribute("aria-labelledby", alongside ? "preview-title" : "tab-immagine");
  if (document.body.dataset.layout !== layoutControl.value) {
    const calibration = field("device-guida").querySelector(".device-details");
    if (acquisition) {
      calibration.dataset.classicOpen = String(calibration.open);
      calibration.open = true;
    } else {
      calibration.open = calibration.dataset.classicOpen === "true";
    }
  }
  document.body.dataset.layout = layoutControl.value;
  document.body.dataset.sessionView = view;
  field("acquisition-devices").hidden = !acquisition;
  const allDevices = acquisition && view === "principale";
  field("parametri").hidden = !allDevices && view !== "parametri";
  for (const tab of deviceTabs) {
    const panel = field(tab.getAttribute("aria-controls"));
    panel.hidden = !allDevices && tab.getAttribute("aria-selected") !== "true";
    panel.setAttribute("role", acquisition ? "region" : "tabpanel");
  }
  const rail = document.querySelector(".session-rail");
  if (rail.dataset.view !== view) rail.scrollTop = 0;
  rail.dataset.view = view;
  for (const button of deviceShortcuts) {
    const active = view === "parametri" && field(button.dataset.device).getAttribute("aria-selected") === "true";
    button.setAttribute("aria-pressed", String(active));
  }
}

function selectView(tab, updateUrl = false) {
  activateTab(tabs, tab);
  const view = tab.getAttribute("aria-controls");
  if (updateUrl) window.history.replaceState(null, "", view === "principale" ? "/" : "#" + view);
  updateWorkspace();
  if (view === "grafico") renderChart();
}

function selectViewFromUrl() {
  const view = location.hash.slice(1);
  selectView(tabs.find((tab) => tab.getAttribute("aria-controls") === view) ?? tabs[0]);
}

function bindTabs(group, select) {
  for (const [index, tab] of group.entries()) {
    tab.addEventListener("click", () => select(tab));
    tab.addEventListener("keydown", (event) => {
      const next = {
        ArrowLeft: (index + group.length - 1) % group.length,
        ArrowRight: (index + 1) % group.length,
        Home: 0,
        End: group.length - 1,
      }[event.key];
      if (next === undefined) return;
      event.preventDefault();
      select(group[next]);
      group[next].focus();
    });
  }
}

bindTabs(tabs, (tab) => selectView(tab, true));
bindTabs(deviceTabs, (tab) => {
  activateTab(deviceTabs, tab);
  updateWorkspace();
});
for (const button of deviceShortcuts) {
  button.addEventListener("click", () => {
    if (button.getAttribute("aria-pressed") === "true") {
      selectView(field("tab-principale"), true);
      return;
    }
    activateTab(deviceTabs, field(button.dataset.device));
    selectView(field("tab-parametri"), true);
    document.querySelector(".session-rail").scrollTop = 0;
  });
}
try {
  if (localStorage.getItem(layoutPreference) === "acquisition") layoutControl.value = "acquisition";
} catch {
  // The layout can still be switched with storage disabled.
}
layoutControl.addEventListener("change", () => {
  try {
    localStorage.setItem(layoutPreference, layoutControl.value);
  } catch {
    // Keep the new layout for this visit.
  }
  const view = document.body.dataset.sessionView;
  if (layoutControl.value === "acquisition" && view !== "principale" && view !== "parametri") {
    selectView(field("tab-principale"), true);
  } else {
    updateWorkspace();
    renderChart();
  }
});
window.addEventListener("hashchange", selectViewFromUrl);
selectViewFromUrl();
refresh.addEventListener("click", () => update(true));
for (const button of simulatedPowerButtons) {
  button.addEventListener("click", () => requestSimulatedPower(button.dataset.simulatedPower));
}
field("chart-range").addEventListener("change", renderChart);
const canvas = field("history-chart");
new ResizeObserver(renderChart).observe(canvas);
canvas.addEventListener("pointermove", (event) => {
  if (!canvas.dataset.range) return;
  const bounds = canvas.getBoundingClientRect();
  const [start, end] = canvas.dataset.range.split(",").map(Number);
  const fraction = Math.max(0, Math.min(1, (event.clientX - bounds.left - 29) / (bounds.width - 58)));
  const at = start + fraction * (end - start);
  const values = visibleSeries.flatMap(({ name, unit, samples }) => {
    const latest = samples.findLast(([stamp]) => stamp <= at);
    return latest && at - latest[0] <= 180 ? [name + " " + number.format(latest[1]) + " " + unit] : [];
  });
  field("chart-cursor").textContent = times.format(new Date(at * 1000)) + " · " + (values.join("  ·  ") || "Nessun campione vicino");
});
canvas.addEventListener("pointerleave", () => { field("chart-cursor").textContent = ""; });
field("last-image").addEventListener("error", () => {
  field("last-image").hidden = true;
  field("image-message").hidden = false;
  field("image-message").textContent = "Impossibile visualizzare l’anteprima.";
});
update();
window.setInterval(() => {
  if (document.hidden) return;
  const now = Date.now() / 1000;
  for (const badge of document.querySelectorAll(".metric-age[data-observed-at]:not([hidden])")) updateMetricAge(badge, now);
  renderExposureCountdown(now);
}, 1000);
window.setInterval(() => {
  if (document.hidden) return;
  if (!mode || mode === "simulation" || mode === "live") update();
}, 2000);
