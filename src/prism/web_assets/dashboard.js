"use strict";

const $ = id => document.getElementById(id);
const title = text => text.replaceAll(/[-_]/g, " ").replace(/^./, letter => letter.toUpperCase());
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const scenePicker = $("demo-scene");
const playButton = $("demo-play");
const editorLinks = document.querySelectorAll('a[href="/edit"]');
let playing = !reducedMotion.matches;
let elapsed = 0;
let started = performance.now();
let demo;
let timer;
let request;
let failures = 0;
let structure = "";
let deviceViews = [];
const demoFPS = 30;
let batches = [];
let animation;
let lastFrame = -1;

function setText(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

function announce(state, conditions, source, notice = "") {
  setText($("state"), state);
  $("state").hidden = state === source;
  setText($("conditions"), conditions.join(" · "));
  setText($("source"), source);
  setText($("notice"), notice);
  $("notice").hidden = !notice;
  setText($("announcement"), [...new Set([source, state, ...conditions, notice])].filter(Boolean).join(". "));
}

function element(tag, className, content = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = content;
  return node;
}

function deviceView(device, zones) {
  const section = element("section", "light-chain");
  const heading = element("div", "chain-heading");
  const count = element("small", "chain-count");
  heading.append(element("h3", "", device.name), count);

  const map = element("div", "chain-map");
  map.setAttribute("aria-hidden", "true");
  const swatches = [];
  let group;
  let currentZone;
  zones.forEach((zone, i) => {
    if (i === 0 || zone !== currentZone) {
      currentZone = zone;
      group = element("div", "chain-group");
      let end = i + 1;
      while (end < zones.length && zones[end] === zone) end++;
      const range = end === i + 1 ? String(end) : `${i + 1}–${end}`;
      group.append(element("p", "chain-label", `${title(zone ?? "Unassigned")} · ${range}`));
      group.append(element("div", "pixels"));
      map.append(group);
    }
    const pixel = element("span", "pixel");
    group.lastElementChild.append(pixel);
    swatches.push(pixel);
  });

  const details = element("details", "pixel-details");
  details.append(element("summary", "", "Pixel details"));
  details.firstElementChild.setAttribute("aria-label", `Pixel details for ${device.name}`);
  const table = element("table", "table");
  table.setAttribute("aria-label", `${device.name} pixel readings`);
  const header = table.createTHead().insertRow();
  for (const label of ["Pixel", "Zone", "Colour", "White"]) {
    const cell = element("th", "", label);
    cell.scope = "col";
    header.append(cell);
  }
  const body = table.createTBody();
  const readings = zones.map((zone, i) => {
    const row = body.insertRow();
    const index = element("th", "", String(i + 1));
    index.scope = "row";
    row.append(index);
    row.insertCell().textContent = title(zone ?? "Unassigned");
    return {colour: row.insertCell(), white: row.insertCell()};
  });
  details.append(table);
  section.append(heading, map, details);
  return {section, count, swatches, readings};
}

function draw(data) {
  const simulated = data.mode === "demo";
  const conditions = [...new Set(data.conditions)].filter(state => state !== data.state).map(title);
  const source = simulated ? "Simulated" : data.ready ? "Live" : data.profile_error
    ? "Profile setup" : "Disconnected";
  $("demo-controls").hidden = !simulated;
  setText($("description"), simulated
    ? "Simulated colours for the selected printer layout."
    : "Read-only LED readings from Moonraker.");
  setText($("layout"), title(data.layout));
  const editorPath = data.layout ? "/edit?" + new URLSearchParams({layout: data.layout}) : "/edit";
  for (const link of editorLinks) {
    if (link.getAttribute("href") !== editorPath) link.setAttribute("href", editorPath);
  }
  let freshness = "";
  if (data.ready && !simulated) {
    freshness = data.age_seconds > 0 ? `Updated ${data.age_seconds}s ago` : "Updated just now";
  }
  setText($("freshness"), freshness);
  const status = data.profile_error ? "Layout unavailable" : title(data.state);
  announce(status, conditions, source,
    data.ready ? "" : data.profile_error || "Waiting for fresh Moonraker readings.");

  const key = JSON.stringify(data.devices.map(device => [
    device.name, device.pixels.length, data.light_map?.[device.name]
  ]));
  if (key !== structure) {
    structure = key;
    deviceViews = data.devices.map(device => deviceView(
      device, data.light_map?.[device.name] ?? device.pixels.map(() => null)
    ));
    $("rows").replaceChildren(...deviceViews.map(view => view.section));
  }
  data.devices.forEach((device, i) => {
    const view = deviceViews[i];
    const count = device.pixels.filter(colour => colour !== null).length;
    setText(view.count, `${count} / ${device.pixels.length} pixels with readings`);
    device.pixels.forEach((colour, index) => {
      const pixel = view.swatches[index];
      const white = device.white?.[index];
      pixel.style.setProperty("--pixel", colour ?? "#14131b");
      pixel.classList.toggle("off", colour === null);
      setText(view.readings[index].colour, colour ?? "No reading");
      setText(view.readings[index].white, white == null ? "—" : `${white}%`);
    });
  });
}

function animationTime() {
  return elapsed + (playing ? (performance.now() - started) / 1000 : 0);
}

function drawDemo(data, devices = data.devices) {
  draw({...data, devices, mode: "demo", ready: true, layout: demo.layout, light_map: demo.light_map});
}

function animateDemo() {
  const frame = Math.floor(animationTime() * demoFPS);
  const batch = batches.find(({start}) => frame >= start && frame < start + demoFPS);
  if (batch && frame !== lastFrame) {
    drawDemo(batch.data, batch.data.frames[frame - batch.start]);
    lastFrame = frame;
  }
  animation = requestAnimationFrame(animateDemo);
}

function resetDemo() {
  cancelAnimationFrame(animation);
  animation = undefined;
  batches = [];
  lastFrame = -1;
}

function setPlaying(next) {
  elapsed = !next && lastFrame >= 0 ? lastFrame / demoFPS : animationTime();
  playing = next;
  started = performance.now();
  setText(playButton, playing ? "Pause animation" : "Play animation");
  resetDemo();
  if (demo) void update();
}

async function update() {
  clearTimeout(timer);
  request?.abort();
  const controller = new AbortController();
  request = controller;
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(2500)]);
  let interval = 1000;
  try {
    let path = "/api/live";
    let batchSecond;
    if (demo) {
      const now = animationTime();
      const latest = batches.at(-1);
      batchSecond = Math.max(Math.floor(now), latest ? latest.start / demoFPS + 1 : 0);
      let time = (playing ? batchSecond : now) % 86400;
      let scene = scenePicker.value;
      if (scene === "") {
        scene = demo.cycle[Math.floor(time / 8) % demo.cycle.length];
        time %= 8;
      }
      path = "/api/preview?" + new URLSearchParams({
        layout: demo.layout, scene, elapsed: time, frames: playing ? demoFPS : 1
      });
    }
    const response = await fetch(path, {signal});
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (controller.signal.aborted) return;
    if (demo) {
      if (playing) {
        batches = [...batches.slice(-1), {start: batchSecond * demoFPS, data}];
        if (animation === undefined) animation = requestAnimationFrame(animateDemo);
        interval = Math.max(1, (batchSecond + 0.75 - animationTime()) * 1000);
      } else {
        drawDemo(data);
        interval = 0;
      }
    } else if (data.mode === "demo") {
      demo = data;
      scenePicker.add(new Option("Automatic cycle", ""));
      for (const scene of data.scenes) scenePicker.add(new Option(title(scene), scene));
      started = performance.now();
      return void update();
    } else {
      draw(data);
    }
    failures = 0;
  } catch {
    if (controller.signal.aborted) return;
    resetDemo();
    failures++;
    setText($("freshness"), "");
    announce("Status unavailable", [], "No feed", "Can’t reach the local Prism server. Retrying…");
    // Clear stale readings while keeping any open inspection and its focus intact.
    for (const view of deviceViews) {
      setText(view.count, "Readings unavailable");
      view.swatches.forEach(pixel => pixel.classList.add("off"));
      view.readings.forEach(reading => {
        setText(reading.colour, "No reading");
        setText(reading.white, "—");
      });
    }
    interval = Math.min(5000, failures * 1000);
  }
  if (interval) timer = setTimeout(update, interval);
}

scenePicker.addEventListener("change", () => {
  elapsed = 0;
  started = performance.now();
  resetDemo();
  void update();
});
playButton.addEventListener("click", () => setPlaying(!playing));
reducedMotion.addEventListener("change", event => {
  if (event.matches && playing) setPlaying(false);
});
setPlaying(playing);
void update();
