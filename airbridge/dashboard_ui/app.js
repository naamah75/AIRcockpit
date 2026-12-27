"use strict";

const field = (id) => document.getElementById(id);
const refresh = field("refresh");
const tabs = Array.from(document.querySelectorAll(".session-tabs [role=tab]"));
const deviceTabs = Array.from(document.querySelectorAll(".device-tabs [role=tab]"));
const layoutControl = field("session-layout");
const deviceShortcuts = Array.from(field("acquisition-devices").querySelectorAll("[data-device]"));
const simulatedPowerButtons = document.querySelectorAll("[data-simulated-power]");
const layoutPreference = "aircockpit.session-layout";
const number = new Intl.NumberFormat(cockpitLocale, { maximumFractionDigits: 2 });
const instant = new Intl.DateTimeFormat(cockpitLocale, { dateStyle: "medium", timeStyle: "medium" });
const captureStates = {
  complete: tr("Completata"),
  exposing: tr("Esposizione in corso"),
  idle: tr("Inattiva"),
  start: tr("Ultimo evento: inizio esposizione"),
  downloading: tr("Scaricamento del frame"),
  target_delay: tr("In attesa dell’orario previsto"),
};
const notices = {
  connecting: tr("Connessione alla sorgente degli eventi."),
  ready: tr("Premi Leggi stato per interrogare l’ASIAIR una sola volta."),
  authentication_required: tr("Lettura diretta sospesa. L’app ASIAIR può fornire misure tramite AIRbridge in modalità live."),
  unavailable: tr("Lettura non riuscita. Controlla la rete e riprova quando opportuno."),
  capture_unavailable: tr("Lo snapshot non contiene dati di sessione leggibili."),
  off: tr("L’ASIAIR simulato è spento."),
  restarting: tr("L’ASIAIR simulato si sta riavviando."),
};
let mode;
let fetching = false;
let history = {};
let visibleSeries = [];
let currentImage;
const estimatedHfd = [];
let previewScale;
let guideTrace = [];

function drawGuideTrace() {
  const plot = field("guide-plot");
  const w = plot.clientWidth, h = plot.clientHeight;
  if (!w || !h || guideTrace.length < 2) return;
  const ratio = window.devicePixelRatio || 1;
  plot.width = w * ratio; plot.height = h * ratio;
  const ctx = plot.getContext("2d");
  ctx.scale(ratio, ratio);
  const start = guideTrace[0][0], span = guideTrace.at(-1)[0] - start;
  const limit = Math.max(.01, ...guideTrace.flatMap(p => [Math.abs(p[1]), Math.abs(p[2])]));
  field("guide-span").textContent = "±" + number.format(limit) + " · " + Math.round(span) + " s";
  ctx.fillStyle = "#374856";
  ctx.fillRect(0, h/2, w, 1);
  for (const [axis, color] of [[1, "#63caff"], [2, "#ff8088"]]) {
    ctx.strokeStyle = ctx.fillStyle = color;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    guideTrace.forEach((point, i) => {
      const x = 2 + (w-4) * (point[0]-start) / Math.max(.001, span);
      const y = h/2 - (h/2-5) * point[axis] / limit;
      if (!i || point[0]-guideTrace[i-1][0] > 20 || point[3] || guideTrace[i-1][3]) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
      ctx.fillRect(x-1, y-1, 2, 2);
    });
    ctx.stroke();
  }
}

function renderGuideImage(data) {
  guideTrace = data.guide_trace ?? [];
  field("guide-trend").hidden = guideTrace.length < 2;
  drawGuideTrace();
  const state = data.guide_preview_status;
  field("guide-view").hidden = !state || state === "disabled";
  const img = field("guide-image"), age = field("guide-age");
  const stamp = data.guide_preview?.received_at;
  age.hidden = img.hidden = !Number.isFinite(stamp);
  if (!age.hidden) {
    setAgeBadge(age, stamp);
    if (img.dataset.frame !== String(stamp)) {
      img.dataset.frame = String(stamp);
      img.src = "/api/guide-image?t=" + stamp;
    }
  }
  field("guide-caption").textContent = ({
    waiting: tr("In attesa di guida attiva"), connecting: tr("Connessione alla camera guida"),
    unavailable: tr("Anteprima guida non disponibile"), ok: tr("Camera guida")
  })[state] + (state !== "ok" && !age.hidden ? tr(" · Immagine precedente") : "");
}

new ResizeObserver(drawGuideTrace).observe(field("guide-plot"));
let currentExposure;
let powerControl;
let powerRequestPending = false;
const clockTime = new Intl.DateTimeFormat(cockpitLocale, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const eventDate = new Intl.DateTimeFormat(cockpitLocale, { dateStyle: "medium" });
const times = new Intl.DateTimeFormat(cockpitLocale, { hour: "2-digit", minute: "2-digit" });
const eventNames = {
  Exposure: tr("Esposizione"), SaveImage: tr("Salvataggio frame"), Sequence: tr("Sequenza"),
  Target: tr("Oggetto"), MeridianFlip: "Meridian flip", AutoFocus: "Autofocus",
  Alert: tr("Allarme"), Warning: tr("Avviso"), PiStatus: tr("Controller ASIAIR"),
  PowerSupply: tr("Alimentazione"), Mount: tr("Montatura"), Temperature: tr("Temperatura camera"),
  CoolerPower: tr("Potenza cooler"), EAFStatusChange: "EAF",
  GuideGain: tr("Gain camera guida"), GuideBinning: tr("Binning camera guida"),
  GuideExposure: tr("Esposizione guida"), GuideEquipment: tr("Camera guida"), GuideSensor: tr("Sensore guida"),
  GuideState: tr("Stato guida"), GuideSettings: tr("Impostazioni guida"),
  CameraGain: tr("Gain impostato"), CameraBinning: tr("Binning camera"), CameraExposure: tr("Posa impostata"),
  CameraTarget: tr("Temperatura obiettivo"), FocalLength: tr("Focale"), CameraName: "Camera",
  Storage: tr("Archivio"), Dither: "Dither",
};
const eventStates = {
  start: tr("avvio"), complete: tr("completato"), downloading: tr("scaricamento"),
  frame_start: tr("inizio frame"), frame_complete: tr("frame completato"),
  is_overtemp: tr("temperatura elevata"), is_undervolt: tr("sottotensione"), is_over_current: tr("corrente eccessiva"),
};

const eventSources = {
  app_capture: tr("PCAP Android"), relay_capture: tr("PCAP Raspberry"), relay_live: "Raspberry",
  direct_4700: "ASIAIR · TCP 4700",
  direct: tr("Lettura AIRcockpit"),
};
const captureSources = new Set(["app_capture", "relay_capture"]);
const metricLabels = {
  guide_state: {
    stopped: tr("Ferma"), idle: tr("Inattiva"), looping: tr("Loop in corso"), guiding: tr("In guida"),
    calibrating: tr("In calibrazione"), paused: tr("In pausa"), lostlock: tr("Stella persa"), selected: tr("Stella selezionata"),
  },
  mount_home: { true: tr("Raggiunta"), false: tr("Non confermata") },
  mount_motion: { none: tr("Ferma"), slew: tr("In movimento"), slewing: tr("In movimento"), move: tr("In movimento"), moving: tr("In movimento"), goto: tr("In movimento") },
  mount_run_mode: { eq: tr("Equatoriale"), altaz: tr("Altazimutale"), az: tr("Altazimutale") },
  mount_slew_rate: { max: tr("Massima") },
  mount_beep_volume: { close: tr("Disattivato"), low: tr("Basso"), high: tr("Alto") },
  pier_side: { east: tr("Est"), west: tr("Ovest"), unknown: tr("Sconosciuto") },
};
const readingUnits = {
  controller_c: "°C", camera_c: "°C", eaf_c: "°C", eaf_position: tr("passi"), cooler_pct: "%",
  input_voltage_v: "V", input_current_a: "A", power_w: "W",
  mount_alt_deg: "°", az_deg: "°", eaf_limit: tr("passi"),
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
  if (typeof value === "boolean") return value ? tr("Abilitato") : tr("Disabilitato");
  if (typeof value === "string") return value;
  return Number.isFinite(value) ? number.format(value) + (unit ? " " + unit : "") : "—";
}

function updateMetricAge(badge, now) {
  const age = Math.max(0, Math.floor(now - Number(badge.dataset.observedAt)));
  const [seconds, unit] = age < 60 ? [1, "s"] : age < 3600 ? [60, "min"] :
    age < 86400 ? [3600, "h"] : [86400, cockpitEnglish ? "d" : "g"];
  badge.textContent = Math.floor(age / seconds) + " " + unit + tr(" fa");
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
  node.textContent = tile && unavailable && text === "—" ? tr("Non disponibile") : text;
  if (!hasTime) {
    if (tile && unavailable) node.title = tr("Misura assente. Vedi Info per le letture tramite app ASIAIR.");
    else node.removeAttribute("title");
    return;
  }
  const stamp = new Date(metric.at * 1000);
  node.title = (tile && unavailable ? tr("Ultima lettura · ") : "") +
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
      label = tr("In attesa del frame");
    }
  } else if (exposure?.state === "downloading") {
    label = tr("Lettura camera");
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
  if (key === "dither_enabled" && typeof value === "boolean") return value ? tr("abilitato") : tr("disabilitato");
  if (!Number.isFinite(value)) return "";
  if (key === "ra_hours") return "RA " + coordinate(value, true);
  if (key === "dec_deg") return "Dec " + coordinate(value, false);
  if (key === "guide_gain" || key === "guide_bin") return number.format(value);
  const unit = readingUnits[key];
  if (unit === undefined) return "";
  const prefix = {
    mount_alt_deg: "Alt ", az_deg: "Az ", storage_free_mb: tr("Liberi "), storage_total_mb: tr("Totali "),
    eaf_limit: tr("Limite "), dither_interval: tr("Intervallo "), dither_settle: tr("Soglia "),
    guide_sensor_width: tr("Larghezza "), guide_sensor_height: tr("Altezza "), guide_pixel_um: "Pixel ",
    guide_focal_length_mm: tr("Focale "),
  }[key] ?? "";
  const suffix = key === "power_w" && ["relay_capture", "relay_live", "direct_4700"].includes(source) ? tr(" stimati") : "";
  return prefix + number.format(value) + (unit ? " " + unit : "") + suffix;
}

function mountStatusText(status, metrics) {
  if (status === "not_reported") return tr("Stato non riportato");
  if (status === "unavailable") return tr("Non raggiungibile");
  if (status === "authentication_required") return tr("Autenticazione richiesta");
  if (status !== "ok") return "—";
  const movement = metrics.mount_motion?.value?.toLowerCase();
  if (["slew", "slewing", "move", "moving", "goto"].includes(movement)) return tr("In movimento");
  if (metrics.mount_tracking?.value === true) return tr("In inseguimento");
  if (metrics.mount_home?.value === true && movement === "none") return "Home";
  return movement === "none" ? tr("Ferma") : tr("Collegata");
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
  const directions = { North: tr("Nord"), South: tr("Sud"), East: tr("Est"), West: tr("Ovest") };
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
    note.textContent = tr("In attesa di campioni di guida.");
    return;
  }
  setAgeBadge(badge, guide.at);
  const details = [];
  if (guide.dither) details.push("Dithering");
  if (guide.settle) details.push(tr("Assestamento"));
  if (guide.rms_samples === 1) details.push(tr("RMS su 1 campione"));
  if (guide.rms_samples > 1) details.push(tr("RMS su ") + number.format(guide.rms_samples) + tr(" campioni"));
  details.push(tr("Unità di errore e RMS da confermare"));
  note.textContent = details.join(" · ");
}

function renderPowerControl(control) {
  powerControl = control;
  const available = control?.available === true;
  for (const button of simulatedPowerButtons) {
    button.disabled = !available || control.state !== "online" || powerRequestPending;
  }
  const stateText = {
    online: tr("Simulazione · ASIAIR acceso"),
    restarting: tr("Simulazione · Riavvio in corso"),
    off: tr("Simulazione · ASIAIR spento"),
  };
  field("power-control-state").textContent = available ? stateText[control.state] ?? tr("Simulazione") :
    tr("Comandi solo in simulazione. Per spegnere o riavviare l’ASIAIR usa l’app ufficiale.");
}

async function requestSimulatedPower(action) {
  const prompts = {
    shutdown: tr("Spegnere l’ASIAIR simulato?"),
    restart: tr("Riavviare l’ASIAIR simulato?"),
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
    if (!response.ok) throw new Error(translatedError(data.error) ?? tr("Comando non riuscito."));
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
  renderGuideImage(data);
  if (!powerRequestPending) renderPowerControl(data.power_control);
  const mountNotReported = data.mount_status === "not_reported";
  for (const [id, key, unit] of [
    ["camera-c", "camera_c", "°C"], ["cooler", "cooler_pct", "%"],
    ["volts", "input_voltage_v", "V"], ["amps", "input_current_a", "A"], ["watts", "power_w", "W"],
    ["controller-c", "controller_c", "°C"], ["eaf-c", "eaf_c", "°C"], ["eaf-position", "eaf_position", tr("passi")],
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
    ["eaf-limit", "eaf_limit", tr("passi")], ["dither-enabled", "dither_enabled", ""],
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
    tr("Il canale di lettura segnala EAF chiuso.") : missingLive("eaf-c", "eaf-position") ?
    (data.passive_enabled ? tr("EAF senza dati recenti. Controlla il pannello EAF nell’app ASIAIR.") :
      tr("Senza dati EAF recenti.")) : "";
  eafNote.hidden = !eafNote.textContent;
  const powerFlags = ["is_undervolt", "is_over_current", "is_overtemp"];
  const activeFlags = powerFlags.filter((key) => metrics[key]?.value === true && Date.now() / 1000 - metrics[key].at < 180);
  const powerNote = field("power-note");
  powerNote.dataset.alert = String(activeFlags.length > 0);
  const powerCapture = ["relay_live", "relay_capture", "direct_4700"].includes(metrics.power_w?.source);
  field("watts-label").textContent = powerCapture ? tr("Potenza stimata") : tr("Potenza totale");
  const noElectricalData = !["input_voltage_v", "input_current_a", "power_w"].some((key) => metrics[key]);
  powerNote.textContent = [
    missingLive("volts", "amps") && data.passive_enabled ? tr("Per volt e ampere lascia aperto Alimentazione nell’app ASIAIR via AIRbridge.") :
      noElectricalData ? tr("Tensione, corrente e potenza non ricevute su questa connessione.") : "",
    ...activeFlags.map((key) => eventStates[key]),
  ].filter(Boolean).join(" · ");
  powerNote.hidden = !powerNote.textContent;
  const trackMode = metrics.mount_tracking_mode?.value;
  const trackNames = { Sidereal: tr("Siderale"), Solar: tr("Solare"), Lunar: tr("Lunare") };
  field("main-mount-status").textContent = mountStatusText(data.mount_status, metrics);
  field("mount-tracking").textContent = data.mount_status !== "ok" ? "—" :
    metrics.mount_tracking?.value === true ? (trackNames[trackMode] ?? trackMode ?? tr("Attivo")) :
    metrics.mount_tracking?.value === false ? tr("Disattivato") : "—";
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
    "RA " + coordinate(ra?.value, true) + " · Dec " + coordinate(dec?.value, false) : tr("Coordinate non disponibili");
  field("horizontal").textContent = !mountNotReported && (metrics.mount_alt_deg || metrics.az_deg) ?
    "Alt " + metricText(metrics, "mount_alt_deg", "°") + " · Az " + metricText(metrics, "az_deg", "°") : "";
  const now = Date.now() / 1000;
  currentExposure = data.exposure;
  renderExposureCountdown(now);
  const flip = metrics.flip_seconds;
  const flipLeft = Number.isFinite(flip?.value) ? flip.value - (now - flip.at) : null;
  field("flip").textContent = flipLeft > 0 ? tr("Tra ") + duration(flipLeft) :
    metrics.flip_state ? (eventStates[metrics.flip_state.value] ?? metrics.flip_state.value) : tr("Conto alla rovescia non disponibile");
  const transit = metrics.transit_seconds;
  const untilTransit = Number.isFinite(transit?.value) ? transit.value - (now - transit.at) : null;
  field("transit").textContent = !mountNotReported && untilTransit !== null && now - transit.at < 180 ?
    tr("Transito stimato ") + (untilTransit > 0 ? tr("tra ") + duration(untilTransit) : duration(untilTransit) + tr(" fa")) : "";

  const preview = data.preview;
  const image = field("last-image");
  const imageMessage = field("image-message");
  if (preview && currentImage !== preview.received_at) {
    currentImage = preview.received_at;
    const estimate = field("star-estimate");
    estimate.hidden = true;
    image.onload = () => {
      const scale = [image.naturalWidth, image.naturalHeight, preview.mime ?? "4801"].join("/");
      if (previewScale !== scale) estimatedHfd.length = 0;
      previewScale = scale;
      const stars = measurePreview(image);
      estimate.hidden = false;
      estimate.textContent = stars ? tr("HFD stimato ") + number.format(stars.hfd) + tr(" px anteprima · ") +
        stars.count + tr(" stelle nel campione") : tr("HFD non stimabile su questa anteprima");
      if (stars) {
        estimatedHfd.push([preview.at, stars.hfd]);
        if (estimatedHfd.length > 1440) estimatedHfd.shift();
      }
      renderChart();
    };
    image.onerror = () => {
      image.hidden = true;
      estimate.hidden = false;
      estimate.textContent = tr("Impossibile visualizzare l’anteprima");
    };
    image.src = "/api/last-image?t=" + encodeURIComponent(currentImage);
    image.hidden = false;
  } else if (!preview) {
    currentImage = undefined;
    image.hidden = field("star-estimate").hidden = true;
  }
  imageMessage.hidden = Boolean(preview);
  imageMessage.textContent = data.preview_status === "unavailable" ? tr("Nessuna anteprima leggibile ricevuta.") :
    data.last_image ? tr("Frame salvato. Anteprima in attesa.") : tr("In attesa della prossima anteprima.");
  const imageTime = field("image-time");
  imageTime.hidden = !Number.isFinite(preview?.received_at);
  if (!imageTime.hidden) {
    setAgeBadge(imageTime, preview.received_at);
    imageTime.title = tr("Ricevuta ") + instant.format(new Date(preview.received_at * 1000));
  }
  field("image-name").textContent = preview ? tr(preview.filename) +
    (data.preview_status === "unavailable" ? tr(" · Anteprima precedente") : "") : data.last_image?.filename ?? "";

  const events = data.log ?? [];
  const lastFocus = events.find(row => row.event === "AutoFocus" && Number.isFinite(row.at));
  field("af-event").hidden = !lastFocus;
  if (lastFocus) field("af-event").textContent = [tr("Ultimo evento autofocus"),
    instant.format(new Date(lastFocus.at * 1000)), eventStates[lastFocus.state] ?? lastFocus.state].filter(Boolean).join(" · ");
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
    ["star_hfd_px", tr("HFD ASIAIR"), "px", "#f7ba70"],
    ["estimated", tr("HFD stimato"), tr("px anteprima"), "#78baff"],
    ["eaf_c", tr("Temperatura EAF"), "°C", "#65dfc5"],
    ["alt_deg", tr("Altezza puntata"), "°", "#dfa3f9", [-10, 90]],
  ];
  visibleSeries = specs.map(([key, name, unit, color, range]) => {
    const samples = (key === "estimated" ? estimatedHfd : history[key] ?? []).filter(([stamp, value]) => stamp >= start && stamp <= end && Number.isFinite(value));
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
    text.textContent = name + " · " + (samples.length ? number.format(samples.at(-1)[1]) + " " + unit : tr("nessun dato"));
    item.append(dot, text);
    return item;
  }));
}

function setConnectionLabel(label, tone) {
  const badge = field("link-state");
  if (badge.textContent !== label) badge.textContent = label;
  badge.dataset.tone = tone;
}

let clientChecked = 0;
function renderAndroid(state) {
  const led = field("android-client");
  led.hidden = !state || state === "disabled";
  if (led.hidden) return;
  const labels = {
    connected: [tr("Android connesso"), "online"],
    disconnected: [tr("Android disconnesso"), "offline"],
    unidentified: [tr("Client esterno connesso"), "online"],
    none: [tr("Nessun client esterno"), "offline"],
    unknown: [tr("Client · stato ignoto"), "neutral"]
  };
  const [label, tone] = labels[state] ?? labels.unknown;
  if (led.textContent !== label) led.textContent = label;
  led.dataset.tone = tone;
  led.title = tr("Connessioni TCP viste da AIRbridge. Apri per i dettagli.");
}

function renderConnection(data) {
  clientChecked = performance.now();
  renderAndroid(data.android_client);
  const direct = field("direct-4700");
  direct.hidden = !["authentication_required", "rejected"].includes(data.direct_4700);
  if (!direct.hidden) direct.textContent = data.direct_4700 === "authentication_required"
    ? tr("4700 · autenticazione richiesta") : tr("4700 · lettura rifiutata");
  const link = data.connection ?? {};
  const labels = {
    online: [tr("ASIAIR collegato"), "online"],
    checking: [tr("In attesa di risposta"), "checking"],
    connecting: [tr("Connessione in corso"), "checking"],
    reconnecting: [tr("In riconnessione"), "offline"],
    ready: [tr("Lettura manuale"), "neutral"],
    ok: [tr("Lettura riuscita"), "online"],
    authentication_required: [tr("ASIAIR raggiungibile"), "checking"],
    unavailable: [tr("ASIAIR non raggiungibile"), "offline"],
  };
  const recorded = {simulation: [tr("Simulazione"), "neutral"], capture: [tr("Cattura salvata"), "neutral"]};
  setConnectionLabel(...(recorded[data.mode] ?? labels[link.state] ?? [tr("Verifica collegamento"), "checking"]));
  for (const [id, label, value] of [
    ["device-address", tr("IP ASIAIR"), link.asiair_ip],
    ["relay-address", "AIRbridge", link.relay_ip],
    ["last-reply", tr("Ultima risposta"), Number.isFinite(link.last_reply_at) ? clockTime.format(new Date(link.last_reply_at * 1000)) : ""],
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
  field("refresh-label").textContent = mode === "device" ? tr("Leggi stato") : tr("Aggiorna");
  notice.textContent = notices[data.status] ?? "";
  notice.hidden = !notice.textContent;
  const awaitingSequence = mode === "live" && data.status === "waiting_for_events";
  field("target").textContent = session.target ?? (awaitingSequence ? tr("In attesa della sequenza") : tr("Non disponibile"));
  field("plan").textContent = session.plan ?? "";
  const stateLabel = mode === "live" && session.state === "complete" ?
    tr("Ultimo evento: esposizione completata") : captureStates[session.state];
  const captureState = field("capture-state");
  captureState.textContent = stateLabel ?? session.state ??
    (session.working === true ? tr("Acquisizione in corso") : session.working === false ? tr("Inattiva") : "");
  captureState.hidden = !captureState.textContent;
  field("progress").value = progress ?? 0;
  field("progress").hidden = !hasProgress;
  field("percentage").parentElement.hidden = !hasProgress;
  field("percentage").textContent = hasProgress ? number.format(progress) + "%" : "";
  field("frames").textContent = hasProgress ?
    number.format(completed) + tr(" di ") + number.format(total) + tr(" frame") :
    (awaitingSequence ? tr("Target e avanzamento compaiono al prossimo evento di sequenza.") : "");
  field("remaining").textContent = hasProgress ? number.format(Math.max(0, total - completed)) : "—";
  field("exposure").textContent = Number.isFinite(session.exposure_seconds) ?
    number.format(session.exposure_seconds) + " s" : "—";
  field("gain").textContent = Number.isFinite(session.gain) ? number.format(session.gain) : "—";
  const observed = data.observed_at ? new Date(data.observed_at) : null;
  field("updated").textContent = observed && Number.isFinite(observed.getTime()) ?
    (mode === "capture" ? tr("Cattura del ") : mode === "live" ? tr("Ultimo evento ") : tr("Ultima lettura ")) + instant.format(observed) :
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
    if (!response.ok) throw new Error(tr("Dashboard non raggiungibile"));
    render(await response.json());
  } catch {
    setConnectionLabel(tr("Monitor non raggiungibile"), "offline");
    if (!field("android-client").hidden) renderAndroid("unknown");
    const notice = field("notice");
    notice.textContent = tr("Impossibile aggiornare la dashboard.");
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
  field("chart-cursor").textContent = times.format(new Date(at * 1000)) + " · " + (values.join("  ·  ") || tr("Nessun campione vicino"));
});
canvas.addEventListener("pointerleave", () => { field("chart-cursor").textContent = ""; });
field("last-image").addEventListener("error", () => {
  field("last-image").hidden = true;
  field("image-message").hidden = false;
  field("image-message").textContent = tr("Impossibile visualizzare l’anteprima.");
});
update();
window.setInterval(() => {
  if (document.hidden) return;
  if (!field("android-client").hidden && performance.now() - clientChecked >= 8000) renderAndroid("unknown");
  const now = Date.now() / 1000;
  for (const badge of document.querySelectorAll(".metric-age[data-observed-at]:not([hidden])")) updateMetricAge(badge, now);
  renderExposureCountdown(now);
}, 1000);
window.setInterval(() => {
  if (document.hidden) return;
  if (!mode || mode === "simulation" || mode === "live") update();
}, 2000);

let focusCycles = [];
let focusRevision = 0;
const focusSelector = field("af-cycle");
const focusPlot = field("af-plot");

function drawFocus() {
  const run = focusCycles[focusSelector.selectedIndex];
  const w = focusPlot.clientWidth, h = focusPlot.clientHeight;
  if (!run?.points.length || !w || !h) return;
  const ratio = window.devicePixelRatio || 1;
  focusPlot.width = w * ratio;
  focusPlot.height = h * ratio;
  const ctx = focusPlot.getContext("2d");
  ctx.scale(ratio, ratio);
  const pts = run.points;
  const xs = pts.map(p => p.pos), ys = pts.map(p => p.value);
  const left = Math.min(...xs), right = Math.max(...xs);
  const lo = Math.min(...ys), hi = Math.max(...ys);
  const x = p => left === right ? w/2 : 48 + (p.pos-left)/(right-left)*(w-76);
  const y = p => lo === hi ? h/2 : 16 + (hi-p.value)/(hi-lo)*(h-50);
  ctx.font = "11px system-ui";
  ctx.fillStyle = "#b4c5d4";
  ctx.textAlign = "right";
  for (const fraction of hi === lo ? [.5] : [0, .5, 1]) {
    const row = 16 + fraction*(h-50);
    ctx.strokeStyle = "#273a48";
    ctx.beginPath(); ctx.moveTo(44,row); ctx.lineTo(w-15,row); ctx.stroke();
    ctx.fillText(number.format(hi - fraction*(hi-lo)), 39, row+4, 36);
  }
  ctx.textAlign = "center";
  ctx.fillText(String(left), x({pos:left}), h-12);
  if (right !== left) ctx.fillText(String(right), x({pos:right}), h-12);
  if (right !== left && w > 210) ctx.fillText(tr("Passi EAF"), (w+20)/2, h-12);
  for (const [phase,color] of [["Ricerca","#8997aa"],["Curva","#63caff"],["Verifica","#f5b761"]]) {
    const series = pts.filter(p => p.phase === phase);
    ctx.fillStyle = ctx.strokeStyle = color;
    ctx.lineWidth = 1.6;
    if (phase !== "Ricerca") {
      ctx.beginPath();
      for (const p of series) ctx.lineTo(x(p),y(p));
      ctx.stroke();
    }
    for (const p of series) {
      ctx.beginPath(); ctx.arc(x(p),y(p),3,0,Math.PI*2); ctx.fill();
    }
  }
  const best = focusBest(run);
  if (best) {
    ctx.strokeStyle = "#83dcc7";
    ctx.beginPath(); ctx.arc(x(best),y(best),6,0,Math.PI*2); ctx.stroke();
  }
}

function showFocus() {
  const run = focusCycles[focusSelector.selectedIndex];
  run.points.sort((a,b) => a.pos-b.pos);
  const best = focusBest(run);
  const label = point => number.format(point.value) + (run.unit ? " " + run.unit : "");
  field("af-best").textContent = best ? tr("Miglior campione · EAF ") + best.pos + " · " +
    tr(run.metric) + " " + label(best) : tr("Campioni insufficienti per il confronto");
  focusPlot.hidden = field("af-values").hidden = !run.points.length;
  const info = [run.points.length + tr(" misure"), run.skipped + tr(" escluse")];
  if (run.points.some(p=>p.phase==="Ricerca")) info.push(tr("Ricerca in grigio"));
  if (run.points.some(p=>p.phase==="Curva")) info.push(tr("Curva in azzurro"));
  if (run.points.some(p=>p.phase==="Verifica")) info.push(tr("Verifica in arancio"));
  field("af-caption").textContent = info.join(" · ");
  field("af-rows").replaceChildren(...run.points.map(point => {
    const row = document.createElement("tr");
    if (point === best) row.className = "best";
    for (const text of [point.pos, label(point), tr(point.phase)]) row.insertCell().textContent = text;
    return row;
  }));
  drawFocus();
}

function clearFocus() {
  focusRevision++;
  focusCycles = [];
  field("af-result").hidden = field("af-clear").hidden = true;
  field("af-message").textContent = "";
  field("af-rows").replaceChildren();
  focusSelector.replaceChildren();
  field("af-best").textContent = field("af-caption").textContent = "";
  focusPlot.width = 0;
}

field("af-open").addEventListener("click", () => field("af-files").click());
field("af-clear").addEventListener("click", clearFocus);
focusSelector.addEventListener("change", showFocus);
new ResizeObserver(drawFocus).observe(focusPlot);
field("af-files").addEventListener("change", async event => {
  const files = Array.from(event.target.files);
  event.target.value = "";
  if (!files.length) return;
  clearFocus();
  const revision = focusRevision;
  try {
    if (files.length > 500 || files.reduce((total,file)=>total+file.size,0) > 8*1024*1024)
      throw Error(tr("Limite di 500 file e 8 MB complessivi."));
    const json = files.every(file => /^step\d+\.json$/i.test(file.name));
    if (!json && (files.length !== 1 || !/\.(txt|log)$/i.test(files[0].name)))
      throw Error(tr("Apri un registro oppure i soli file stepNN.json di un ciclo."));
    const texts = await Promise.all(files.map(file => file.text()));
    if (revision !== focusRevision) return;
    focusCycles = json ? focusSteps(texts.map(text => JSON.parse(text))) : focusLog(texts[0]);
    focusSelector.replaceChildren(...focusCycles.map((run,i) =>
      new Option(run.label.replace(/^Ciclo /, tr("Ciclo ")) + " · " + tr(run.status), String(i))));
    field("af-result").hidden = field("af-clear").hidden = false;
    field("af-message").textContent = tr("Archivio locale · ") + (json ? "air-control" : "ASIAIR");
    showFocus();
  } catch (e) {
    if (revision !== focusRevision) return;
    clearFocus();
    field("af-message").textContent = e instanceof SyntaxError ? tr("JSON non valido.") : tr(e.message);
  }
});
