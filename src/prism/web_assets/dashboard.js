"use strict";
const $ = id => document.getElementById(id);
const title = text => text.replaceAll("-", " ").replace(/^./, letter => letter.toUpperCase());
let lastStructure = "";
let failures = 0;
const rowRoot = $("rows");
function draw(data) {
  const demo = data.mode === "demo";
  $("source").textContent = demo ? "SIMULATED" : data.ready ? "MOONRAKER · READ ONLY" : "NOT READY";
  $("description").textContent = demo
    ? "Demo feed. No printer is connected; these are simulated colours."
    : "Colours are based on the printer’s reported LED values, not an effect prediction.";
  $("layout").textContent = data.layout;
  $("state").textContent = title(data.state);
  $("conditions").textContent = data.conditions.map(title).join(" · ");
  const notice = $("notice");
  notice.textContent = data.ready ? "" : "No fresh LED readings. Stale colours are not shown.";
  notice.hidden = Boolean(data.ready);
  const structure = JSON.stringify(data.devices.map(d => [d.name, d.pixels.length]));
  if (structure !== lastStructure) {
    lastStructure = structure;
    rowRoot.replaceChildren(...data.devices.map(device => {
      const row = document.createElement("div");
      row.className = "row";
      const label = document.createElement("div");
      const strong = document.createElement("strong");
      strong.textContent = device.name;
      const small = document.createElement("small");
      label.append(strong, small);
      const pixels = document.createElement("div");
      pixels.className = "pixels";
      pixels.setAttribute("aria-hidden", "true");
      device.pixels.forEach(() => pixels.append(document.createElement("span")));
      row.append(label, pixels);
      return row;
    }));
  }
  data.devices.forEach((device, index) => {
    const row = rowRoot.children[index];
    const count = device.pixels.filter(colour => colour !== null).length;
    row.querySelector("small").textContent = `${count}/${device.pixels.length} pixels with readings`;
    device.pixels.forEach((colour, i) => {
      const swatch = row.children[1].children[i];
      const white = device.white?.[i];
      swatch.style.setProperty("--pixel", colour || "#14131b");
      swatch.className = colour === null ? "pixel off" : "pixel";
      swatch.title = `Pixel ${i + 1}: ${colour || "not available"}` +
        (white != null ? ` · white ${white}%` : "");
    });
  });
}
async function update() {
  let interval = 1000;
  try {
    const response = await fetch("/api/live", {signal: AbortSignal.timeout(2500)});
    if (!response.ok) throw new Error();
    const data = await response.json();
    draw(data);
    failures = 0;
    if (data.mode === "demo") interval = 250;
  } catch {
    failures++;
    $("state").textContent = "Status unavailable";
    $("source").textContent = "NO FEED";
    $("conditions").textContent = "";
    rowRoot.replaceChildren();
    lastStructure = "";
    $("notice").textContent = "Can’t reach the local Prism server.";
    $("notice").hidden = false;
    interval = Math.min(5000, failures * 1000);
  }
  setTimeout(update, interval);
}
void update();
