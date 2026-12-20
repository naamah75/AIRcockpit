const draft = document.querySelector("#draft");
const targets = document.querySelector("#targets");
const message = document.querySelector("#planner-message");
const choice = document.querySelector("#target-choice");
const draftName = document.querySelector("#draft-name");
const MAX_TARGETS = 250;
const MAX_BYTES = 256 * 1024;
let matches = [];
let currentSearch = 0;
const handoffTemplate = document.querySelector("#handoff-template");
handoffTemplate.value = `${location.origin}/planner?name={name}&ra_hours={ra_hours}&dec_deg={dec_deg}`;

function notify(text) {
  message.textContent = text;
  message.hidden = !text;
}

function field(container, name) {
  return container.querySelector(`[name="${name}"]`);
}

function updateIntegration() {
  let seconds = 0;
  for (const sequence of targets.querySelectorAll(".planner-sequence")) {
    seconds += (field(sequence, "exposure_seconds").valueAsNumber || 0)
      * (field(sequence, "count").valueAsNumber || 0);
  }
  document.querySelector("#integration").textContent =
    `${tr("Integrazione totale")} ${seconds.toLocaleString(cockpitLocale, {maximumFractionDigits: 3})} s`;
}

function addSequence(container, sequence = {}) {
  const row = document.querySelector("#sequence-row").content.firstElementChild.cloneNode(true);
  for (const name of ["frame", "exposure_seconds", "count", "gain", "binning", "filter"]) {
    if (sequence[name] != null) field(row, name).value = sequence[name];
  }
  row.querySelector(".remove-sequence").onclick = () => {
    row.remove();
    updateIntegration();
  };
  container.append(row);
  updateIntegration();
}

function addTargets(items) {
  if (items.length + targets.children.length > MAX_TARGETS) {
    throw new Error(`${tr("La bozza può contenere al massimo")} ${MAX_TARGETS} ${tr("target.")}`);
  }
  for (const target of items) {
    const row = document.querySelector("#target-row").content.firstElementChild.cloneNode(true);
    for (const name of ["name", "ra_hours", "dec_deg", "position_angle_east_deg"]) {
      field(row, name).value = target[name] ?? "";
    }
    field(row, "coordinate_epoch").value = target.coordinate_epoch ?? "J2000";
    if (Object.hasOwn(target, "asiair_angle_deg")) {
      row.querySelector(".asiair-angle").hidden = false;
      field(row, "position_angle_east_deg").closest("label").hidden = true;
      field(row, "asiair_angle_deg").value = target.asiair_angle_deg ?? "";
    }
    const sequences = row.querySelector(".sequences");
    for (const sequence of target.sequences ?? []) addSequence(sequences, sequence);
    row.querySelector(".add-sequence").onclick = () => addSequence(sequences);
    row.querySelector(".remove-target").onclick = () => {
      row.remove();
      updateIntegration();
    };
    targets.append(row);
  }
  updateIntegration();
}

function readSequence(row) {
  const gain = field(row, "gain");
  return {
    frame: field(row, "frame").value,
    exposure_seconds: field(row, "exposure_seconds").valueAsNumber,
    count: field(row, "count").valueAsNumber,
    gain: gain.value === "" ? null : gain.valueAsNumber,
    binning: field(row, "binning").valueAsNumber || null,
    filter: field(row, "filter").value.trim() || null,
  };
}

function validateDraft(data) {
  const text = (value, limit) => typeof value === "string" && value.trim() && value.length <= limit;
  const num = (value, min, max) => Number.isFinite(value) && value >= min && value <= max;
  const sequenceOk = (sequence) => sequence
    && ["light", "dark", "flat", "bias"].includes(sequence.frame)
    && num(sequence.exposure_seconds, 0, Number.MAX_SAFE_INTEGER)
    && (sequence.frame === "bias" || sequence.exposure_seconds > 0)
    && Number.isSafeInteger(sequence.count) && num(sequence.count, 1, 99999)
    && (sequence.gain == null || Number.isSafeInteger(sequence.gain) && sequence.gain >= 0)
    && (sequence.binning == null || Number.isSafeInteger(sequence.binning) && sequence.binning >= 1)
    && (sequence.filter == null || text(sequence.filter, 80));
  const targetOk = (target) => target && text(target.name, 160)
    && num(target.ra_hours, 0, 24) && target.ra_hours < 24 && num(target.dec_deg, -90, 90)
    && (target.coordinate_epoch === "J2000"
      || (data.epoch === "J2000" ? target.coordinate_epoch === undefined : target.coordinate_epoch === "unspecified"))
    && (target.position_angle_east_deg == null || Number.isFinite(target.position_angle_east_deg))
    && (target.asiair_angle_deg == null || Number.isFinite(target.asiair_angle_deg))
    && Array.isArray(target.sequences) && target.sequences.every(sequenceOk);
  if (!data || data.format !== "AIRcockpit.draft.v1" || !["J2000", "per-target"].includes(data.epoch)
    || !text(data.name, 160) || !Array.isArray(data.targets)
    || !data.targets.length || data.targets.length > MAX_TARGETS || !data.targets.every(targetOk)) {
    throw new Error(tr("Controlla nome, coordinate e sequenze. La RA deve essere minore di 24 ore e l’esposizione maggiore di zero per i frame diversi dal bias."));
  }
}

function readDraft() {
  const items = Array.from(targets.children, (row) => {
    const east = field(row, "position_angle_east_deg");
    const asiair = field(row, "asiair_angle_deg");
    return {
      name: field(row, "name").value.trim(),
      ra_hours: field(row, "ra_hours").valueAsNumber,
      dec_deg: field(row, "dec_deg").valueAsNumber,
      coordinate_epoch: field(row, "coordinate_epoch").value,
      position_angle_east_deg: east.value === "" ? null : east.valueAsNumber,
      ...(!asiair.closest("label").hidden ? {asiair_angle_deg: asiair.value === "" ? null : asiair.valueAsNumber} : {}),
      sequences: Array.from(row.querySelectorAll(".planner-sequence"), readSequence),
    };
  });
  return {
    format: "AIRcockpit.draft.v1",
    epoch: items.every((target) => target.coordinate_epoch === "J2000") ? "J2000" : "per-target",
    name: draftName.value.trim(),
    targets: items,
  };
}

async function post(path, body, headers = {}) {
  const response = await fetch(path, {method: "POST", body, headers});
  const data = await response.json();
  if (!response.ok) throw new Error(translatedError(data.error) || tr("Richiesta non riuscita."));
  return data;
}

function handleForm(id, run) {
  const form = document.getElementById(id);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      notify("");
      await run(form.elements);
    } catch (error) {
      notify(error.message);
    } finally {
      button.disabled = false;
    }
  });
}

async function findTargets(mode, value) {
  const search = ++currentSearch;
  document.querySelector("#matches").hidden = true;
  const result = await post("/api/planner/telescopius", JSON.stringify({mode, value}));
  if (search !== currentSearch) return;
  matches = result.targets;
  choice.replaceChildren(...matches.map((target, index) => new Option(
    `${target.name} · ${target.ra_hours.toFixed(5)} h · ${target.dec_deg.toFixed(4)}°`, index,
  )));
  document.querySelector("#matches").hidden = matches.length === 0;
  document.querySelector("#add-matches").hidden = mode !== "list" || matches.length <= 1;
  if (!matches.length) notify(tr("Nessun target trovato."));
}

handleForm("catalogue", (inputs) => findTargets("search", inputs.value.value));
handleForm("observing-list", (inputs) => findTargets("list", inputs.value.value));
handleForm("csv-import", async (inputs) => {
  const file = inputs.file.files[0];
  if (!file.size || file.size > MAX_BYTES) throw new Error(tr("Scegli un CSV non vuoto di massimo 256 KB."));
  const {targets: items} = await post("/api/planner/import", file, {
    "X-Coordinate-Epoch": inputs.j2000.checked ? "J2000" : "",
    "X-Decimal-RA": inputs.decimalRa.value,
  });
  addTargets(items);
  notify(`${tr("Target importati")} · ${items.length}`);
});
handleForm("asiair-share", async (inputs) => {
  const body = inputs.share_text.value.trim();
  if (new TextEncoder().encode(body).length > MAX_BYTES) throw new Error(tr("Il testo condiviso supera 256 KB."));
  const result = await post("/api/planner/asiair-share", body);
  const wasEmpty = targets.children.length === 0;
  addTargets(result.targets);
  if (wasEmpty && draftName.value === draftName.defaultValue) draftName.value = result.name;
  notify(`${tr("Target ASIAIR importati")} · ${result.targets.length}. ${tr("Epoca delle coordinate non dichiarata.")}`);
});

for (const [id, items] of [
  ["add-choice", () => [matches[Number(choice.value)]]],
  ["add-matches", () => matches],
  ["new-target", () => [{}]],
]) {
  document.getElementById(id).onclick = () => {
    try {
      addTargets(items());
      notify("");
    } catch (error) {
      notify(error.message);
    }
  };
}

draft.addEventListener("input", updateIntegration);
draft.addEventListener("submit", (event) => {
  event.preventDefault();
  try {
    const copy = readDraft();
    validateDraft(copy);
    const file = new Blob([JSON.stringify(copy, null, 2) + "\n"], {type: "application/json"});
    if (file.size > MAX_BYTES) throw new Error(tr("La bozza supera 256 KB."));
    const link = document.createElement("a");
    link.href = URL.createObjectURL(file);
    link.download = cockpitEnglish ? "aircockpit-plan.json" : "aircockpit-piano.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    notify("");
  } catch (error) {
    notify(error.message);
  }
});

document.querySelector("#open-draft").addEventListener("change", async (event) => {
  const input = event.currentTarget;
  try {
    const file = input.files[0];
    if (!file) return;
    if (file.size > MAX_BYTES) throw new Error(tr("La bozza supera 256 KB."));
    const copy = JSON.parse(await file.text());
    validateDraft(copy);
    if (targets.children.length && !window.confirm(tr("Sostituire la bozza aperta?"))) return;
    targets.replaceChildren();
    draftName.value = copy.name;
    addTargets(copy.targets);
    notify("");
  } catch (error) {
    notify(error.message);
  } finally {
    input.value = "";
  }
});

const source = new URLSearchParams(location.search);
if (["name", "ra_hours", "dec_deg"].some((key) => source.has(key))) {
  const name = source.get("name")?.trim();
  const raText = source.get("ra_hours")?.trim();
  const decText = source.get("dec_deg")?.trim();
  const ra = Number(raText);
  const dec = Number(decText);
  if (!name || name.length > 160 || !raText || !decText
    || !Number.isFinite(ra) || ra < 0 || ra >= 24
    || !Number.isFinite(dec) || dec < -90 || dec > 90) {
    notify(tr("L’URL Telescopius non contiene un nome e coordinate validi."));
  } else {
    const handoff = document.querySelector("#handoff");
    handoff.hidden = false;
    document.querySelector("#handoff-coordinates").textContent = `${name} · RA ${ra} h · DEC ${dec}°`;
    handleForm("handoff-form", () => {
      addTargets([{name, ra_hours: ra, dec_deg: dec}]);
      if (targets.children.length === 1 && draftName.value === draftName.defaultValue) draftName.value = name;
      handoff.hidden = true;
      history.replaceState(null, "", "/planner");
      draft.scrollIntoView();
    });
  }
}
