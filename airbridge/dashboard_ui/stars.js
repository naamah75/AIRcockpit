"use strict";

// Approximate half-flux diameter on the displayed preview, never on a saved FITS.
function previewStars(gray, w, h) {
  const median = values => {
    values.sort((a, b) => a - b);
    const mid = Math.floor(values.length / 2);
    return (values[mid] + values[values.length - 1 - mid]) / 2;
  };
  const sample = [];
  for (let i = 0; i < gray.length; i += Math.max(1, Math.floor(gray.length / 4096))) sample.push(gray[i]);
  if (!sample.length) return null;
  const sky = median(sample);
  const threshold = sky + Math.max(16, 8 * median(sample.map(v => Math.abs(v - sky))));
  const diameters = [];
  // One peak per tile bounds the work even on noisy or crowded frames.
  for (let y0 = 8; y0 < h - 8; y0 += 40) {
    for (let x0 = 8; x0 < w - 8; x0 += 40) {
      let peak = threshold, k = -1;
      for (let y = y0; y < Math.min(y0 + 40, h - 8); y++) {
        for (let x = x0; x < Math.min(x0 + 40, w - 8); x++) {
          const i = y * w + x;
          if (gray[i] > peak) { peak = gray[i]; k = i; }
        }
      }
      if (k < 0 || peak >= 250) continue;
      const ring = [], pixels = [];
      let isolated = true;
      for (let y = -8; y <= 8; y++) for (let x = -8; x <= 8; x++) {
        const value = gray[k + y * w + x], r2 = x*x + y*y;
        if (value > peak || (value === peak && (y < 0 || (y === 0 && x < 0)))) isolated = false;
        if (r2 >= 49) ring.push(value);
        if (r2 <= 36) pixels.push([x, y, value]);
      }
      if (!isolated) continue;
      const bg = median(ring);
      const noise = median(ring.map(v => Math.abs(v - bg)));
      if (peak - bg < Math.max(16, 9 * noise)) continue;
      let total = 0, cx = 0, cy = 0;
      const flux = [];
      for (const [x, y, value] of pixels) {
        const f = value - bg - noise;
        if (f <= 0) continue;
        total += f; cx += x*f; cy += y*f;
        flux.push([x, y, f]);
      }
      if (total < 3 * (peak - bg)) continue;
      cx /= total; cy /= total;
      if (Math.hypot(cx, cy) > 1.2) continue;
      const radial = flux.map(([x, y, f]) => [Math.hypot(x - cx, y - cy), f]).sort((a,b) => a[0]-b[0]);
      let sum = 0;
      for (const [radius, f] of radial) {
        sum += f;
        if (sum >= total / 2) {
          if (radius >= 0.6 && radius < 4.5) diameters.push(2 * radius);
          break;
        }
      }
    }
  }
  return diameters.length >= 3 ? {count: diameters.length, hfd: median(diameters)} : null;
}

function measurePreview(image) {
  const w = image.naturalWidth, h = image.naturalHeight;
  if (!w || !h || w*h > 16000000) return null;
  const canvas = document.createElement("canvas");
  // Sample a central crop at native scale to avoid changing the pixel units.
  canvas.width = Math.min(1200, w);
  canvas.height = Math.min(900, h);
  const ctx = canvas.getContext("2d");
  ctx.drawImage(image, -Math.floor((w - canvas.width)/2), -Math.floor((h - canvas.height)/2));
  const rgba = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
  const gray = new Uint8Array(rgba.length / 4);
  for (let i = 0; i < gray.length; i++) gray[i] = (rgba[i*4] + 2 * rgba[i*4+1] + rgba[i*4+2]) >> 2;
  return previewStars(gray, canvas.width, canvas.height);
}

// Import measured positions only. Never infer focus from unrelated telemetry.
function focusLog(text) {
  const runs = [];
  let run;
  for (const line of text.split(/\r?\n/)) {
    if (/\[AutoFocus\|Begin\]/i.test(line)) {
      if (runs.length >= 500) throw Error("Troppi cicli in un file.");
      const at = line.match(/\d{4}[/-]\d\d[/-]\d\d[ T]\d\d:\d\d:\d\d/);
      run = {label: at?.[0] ?? "Ciclo " + (runs.length + 1), status: "Incompleto",
        metric: "HFD", unit: "px", higher: false, points: [], skipped: 0};
      runs.push(run);
    }
    if (!run) continue;
    if (/\[AutoFocus\|End\]/i.test(line)) {
      run.status = /failed/i.test(line) ? "Fallito" : /succeeded/i.test(line) ? "Riuscito" : "Terminato";
      run = null;
      continue;
    }
    const match = line.match(/(Calculate V-Curve|Find Focus Point|Find Focus Star).*?\bHFD\s*[:=]?\s*(\d+(?:[.,]\d+)?)\s*,?\s*EAF position\s*[:=]?\s*(\d+)\b/i);
    if (!match) continue;
    const value = Number(match[2].replace(",", "."));
    const pos = Number(match[3]);
    if (value <= 0 || value > 200 || pos > 10000000) { run.skipped++; continue; }
    if (run.points.length >= 500) throw Error("Troppi campioni in un ciclo.");
    const phase = /V-Curve/i.test(match[1]) ? "Curva" : /Point/i.test(match[1]) ? "Verifica" : "Ricerca";
    run.points.push({pos, value, phase});
  }
  if (!runs.length) throw Error("Nessun ciclo AutoFocus riconosciuto nel registro.");
  return runs.reverse();
}

function focusSteps(rows) {
  const run = {label: "air-control", status: "Importato", points: [], skipped: 0};
  const seen = new Set();
  for (const row of rows) {
    if (!row || !Number.isInteger(row.step) || row.step < 0 || seen.has(row.step)) {
      throw Error("Seleziona i file step di un solo ciclo, senza duplicati.");
    }
    seen.add(row.step);
    const width = row.higher_is_better == null && "star_width_px" in row;
    if (row.rejected || (width ? row.star_width_px : row.score) === null) { run.skipped++; continue; }
    const metric = width ? "Larghezza stellare" : typeof row.metric === "string" ?
      row.metric.replace(/\s*\(\d+ stars?\)$/i, "").trim().slice(0, 60) : "";
    const unit = width ? "px" : String(row.unit ?? "").slice(0, 12);
    const higher = width ? false : row.higher_is_better;
    const value = width ? row.star_width_px : row.score;
    if (!metric || typeof higher !== "boolean" || !Number.isFinite(value) || Math.abs(value) > 1e9 ||
        !Number.isInteger(row.focuser) || row.focuser < 0 || row.focuser > 10000000) {
      throw Error("Misura o posizione EAF non valida.");
    }
    if (run.points.length && (metric !== run.metric || higher !== run.higher || unit !== run.unit)) {
      throw Error("I file contengono metriche o unità diverse.");
    }
    Object.assign(run, {metric, higher, unit});
    run.points.push({pos: row.focuser, value, phase: "Curva"});
  }
  return [run];
}

function focusBest(run) {
  const samples = run.points.filter(point => point.phase !== "Ricerca");
  return samples.reduce((best, point) => !best || (run.higher ? point.value > best.value :
    point.value < best.value) ? point : best, null);
}
