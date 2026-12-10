"use strict";
const $ = id => document.getElementById(id);
const [layout, scene, progress, value, view, play, state, conditions, rows, error] =
  ["layout", "scene", "progress", "value", "view", "play", "state", "conditions", "rows", "error"].map($);
const [zone, colour, pattern, speed, brightness, brightnessValue, fields, effectStatus, notice] =
  ["zone", "colour", "pattern", "speed", "brightness", "brightness-value", "effect-fields",
    "effect-status", "edit-notice"].map($);
let draft = null, setup = "", saving = false;
let layoutSelected = false;
const requestedLayout = new URLSearchParams(location.search).get("layout");
const baseNotice = "Saved effects stay on this computer. The web interface never sends LED commands.";
let started = null, elapsed = 0, pending = false, dirty = true, latest, structure = "";
const title = name => name.replaceAll("-", " ").replace(/^./, letter => letter.toUpperCase());

async function get(path) {
  const response = await fetch(path, {signal: AbortSignal.timeout(3500)});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Preview unavailable.");
  return data;
}
function showError(message) {
  error.textContent = message;
  error.hidden = !message;
}
function currentEffect() {
  return {colour: colour.value, pattern: pattern.value, speed: speed.valueAsNumber,
    brightness: brightness.valueAsNumber / 100};
}
function updateEditor(data) {
  const key = layout.value + "/" + scene.value;
  if (setup !== key) {
    setup = key;
    const prev = zone.value;
    zone.replaceChildren(...data.zones.map(z => new Option(title(z.name), z.name)));
    if (data.zones.some(z => z.name === prev)) zone.value = prev;
  }
  const current = data.zones.find(z => z.name === zone.value);
  fields.disabled = !current || saving;
  if (!current) return;
  if (!draft) {
    const settings = current.settings;
    colour.value = settings.colour;
    pattern.value = settings.pattern;
    speed.value = settings.speed;
    brightness.value = Math.round(settings.brightness * 100);
  }
  brightnessValue.value = brightness.value + "%";
  effectStatus.textContent = draft ? "UNSAVED" : data.saved.includes(zone.value) ? "CUSTOM" : "DEFAULT";
  $("reset").disabled = !data.saved.includes(zone.value) && !draft;
}
function draw(data) {
  updateEditor(data);
  state.textContent = title(data.state);
  conditions.textContent = data.conditions.map(title).join(" · ");
  const groups = data[view.value];
  const signature = JSON.stringify([view.value, groups.map(g => [g.name, g.pixels.length])]);
  if (structure !== signature) {
    structure = signature;
    rows.replaceChildren(...groups.map(group => {
      const row = document.createElement("div");
      row.className = "row";
      const label = document.createElement("div");
      const name = document.createElement("strong");
      name.textContent = group.name;
      label.append(name, document.createElement("small"));
      const pixels = document.createElement("div");
      pixels.className = "pixels";
      pixels.setAttribute("aria-hidden", "true");
      pixels.append(...group.pixels.map(() => document.createElement("span")));
      row.append(label, pixels);
      return row;
    }));
  }
  groups.forEach((group, index) => {
    const row = rows.children[index];
    row.querySelector("small").textContent =
      `${group.pixels.length} px · ${group.pattern || group.kind}`;
    row.querySelector(".pixels").ariaLabel = group.name;
    group.pixels.forEach((colour, i) => {
      const pixel = row.children[1].children[i];
      pixel.className = colour === null ? "pixel off" : "pixel";
      pixel.style.setProperty("--pixel", colour || "#14131b");
      pixel.title = `Pixel ${i + 1}: ${colour || "unassigned"}`;
    });
  });
}
let refreshTimer;
async function refresh() {
  clearTimeout(refreshTimer);
  if (document.hidden || !layout.value || pending || (!dirty && started === null)) return;
  pending = true;
  dirty = false;
  const query = new URLSearchParams({layout: layout.value, scene: scene.value,
    elapsed: String((elapsed + (started === null ? 0 : (performance.now() - started) / 1000)) % 3600),
    progress: progress.value});
  if (draft) query.set("draft", JSON.stringify({zone: zone.value, effect: draft}));
  try {
    const data = await get("/api/preview?" + query);
    if (!dirty) { latest = data; draw(data); showError(""); }
  } catch {
    showError("Can’t reach Prism’s local preview. Check that the server is running.");
  } finally {
    pending = false;
    if (dirty) void refresh();
    else if (started !== null && !document.hidden) refreshTimer = setTimeout(refresh, 200);
  }
}
function change() {
  progress.disabled = scene.value !== "printing";
  value.textContent = progress.value + "%";
  dirty = true;
  void refresh();
}
for (const control of [scene, layout]) control.addEventListener("change", () => {
  if (control === layout) layoutSelected = true;
  draft = null;
  latest = null;
  fields.disabled = true;
  notice.textContent = baseNotice;
  elapsed = 0;
  if (started !== null) started = performance.now();
  change();
});
progress.addEventListener("input", change);
zone.addEventListener("change", () => {
  draft = null;
  notice.textContent = baseNotice;
  fields.disabled = true;
  change();
});
for (const control of [colour, pattern, brightness, speed]) control.addEventListener("input", () => {
  if (!speed.validity.valid || !Number.isFinite(speed.valueAsNumber)) return;
  draft = currentEffect();
  effectStatus.textContent = "UNSAVED";
  change();
});
async function saveEffect(reset) {
  if (saving || !zone.value || (!reset && !speed.reportValidity())) return;
  if (reset && !latest?.saved.includes(zone.value)) {
    draft = null;
    notice.textContent = "Unsaved preview cleared.";
    change();
    return;
  }
  saving = true;
  layout.disabled = scene.disabled = fields.disabled = true;
  try {
    const response = await fetch("/api/effect", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({layout: layout.value, scene: scene.value, zone: zone.value,
        effect: reset ? null : currentEffect()}),
      signal: AbortSignal.timeout(3500),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    draft = null;
    notice.textContent = reset ? "Default effect restored." : "Effect saved for this state and zone.";
    change();
  } catch (error) {
    notice.textContent = error.message || "Could not save. Try again.";
  } finally {
    saving = false;
    layout.disabled = scene.disabled = fields.disabled = false;
  }
}
$("save").addEventListener("click", () => void saveEffect(false));
$("reset").addEventListener("click", () => void saveEffect(true));
view.addEventListener("change", () => { if (latest) draw(latest); });
play.addEventListener("click", () => {
  if (started === null) {
    started = performance.now();
  } else {
    elapsed += (performance.now() - started) / 1000;
    started = null;
  }
  play.textContent = started === null ? "Play animation" : "Pause animation";
  dirty = true;
  void refresh();
});
document.addEventListener("visibilitychange", refresh);

function updateLayouts(options, initial = false) {
  const previous = layout.value;
  const defaultLayout = options.default_layout ?? options.active_layout ??
    (options.layouts.includes("voron-v2.4") ? "voron-v2.4" : options.layouts[0]);
  const followDashboard = initial || (!layoutSelected && !draft && !saving);
  layout.replaceChildren(...options.layouts.map(name => new Option(
    name === options.active_layout ? `${title(name)} · This printer` : title(name), name
  )));
  if (followDashboard && options.layouts.includes(requestedLayout)) {
    layout.value = requestedLayout;
  } else if (followDashboard) {
    layout.value = defaultLayout;
  } else {
    layout.value = options.layouts.includes(previous) ? previous : defaultLayout;
  }
  if (layout.value !== previous) change();
}

async function waitForLayout() {
  try {
    const options = await get("/api/options");
    if (!options.discovering_layout) {
      updateLayouts(options);
      return;
    }
  } catch {
    // Keep the editor usable with the supplied demo layouts while discovery retries.
  }
  setTimeout(waitForLayout, 2000);
}

async function init() {
  try {
    const options = await get("/api/options");
    speed.min = options.animation_speed.min;
    speed.max = options.animation_speed.max;
    for (const name of options.patterns) pattern.add(new Option(title(name), name));
    for (const name of options.scenes) scene.add(new Option(title(name), name));
    scene.value = "printing";
    updateLayouts(options, true);
    layout.disabled = scene.disabled = play.disabled = false;
    if (options.discovering_layout) setTimeout(waitForLayout, 2000);
  } catch { showError("Unable to load the local simulator. Reload once Prism is running."); }
}
void init();
