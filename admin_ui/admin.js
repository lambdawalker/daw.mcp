"use strict";

const $ = selector => document.querySelector(selector);
const tabs = document.querySelectorAll("[data-filter]");
const kinds = { instrument: "Instrument", effect: "Effect", unknown: "Unverified" };
const filters = {
  all: () => true,
  allowed: p => p.allowed,
  available: p => p.present && !p.allowed && p.kind !== "effect",
  missing: p => !p.present,
};
const secret = location.hash.slice(1) || sessionStorage.getItem("admin");
history.replaceState(null, "", location.pathname);
if (secret) sessionStorage.setItem("admin", secret);

let plugins = [];
let current;
let filter = "all";
let full = false;
let operation;

function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const graphic = document.createElementNS(ns, "svg");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", "#" + name);
  graphic.setAttribute("aria-hidden", "true");
  graphic.append(use);
  return graphic;
}

// A decorative synth waveform. No native instrument is loaded for a preview.
function drawWave() {
  const trace = $("#trace");
  for (let layer = 0; layer < 14; layer++) {
    const line = document.createElementNS(trace.namespaceURI, "path");
    const points = [];
    for (let x = 0; x <= 360; x += 2) {
      const envelope = 4 + 26 * Math.sin(Math.PI * x / 210) ** 4;
      const y = 39 + envelope * Math.sin(x / 15 + layer / 6) + 5 * Math.sin(x / 27 - layer / 4);
      points.push(x + "," + y.toFixed(1));
    }
    line.setAttribute("d", "M" + points.join(" L"));
    line.setAttribute("stroke", "hsl(" + (165 + 2 * layer) + " 72% 66%)");
    line.setAttribute("opacity", String(0.75 - layer * 0.04));
    trace.append(line);
  }
}

function message(text, error = false) {
  $("#message").className = error ? "error" : "";
  $("#message").textContent = text;
  $("#message").hidden = !text;
  if (text && matchMedia("(max-width: 920px)").matches) $("#message").scrollIntoView();
}

function status(p) {
  if (!p.present) return node("span", "Missing", "status missing");
  if (p.allowed) return node("span", "Whitelisted", "status allowed");
  return node("span", p.kind === "effect" ? "View only" : "Available", "status");
}

function suggest(name) {
  const slug = name.normalize("NFKD").toLowerCase().replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
  const base = (/^[a-z]/.test(slug) ? slug : "vst-" + slug).slice(0, 42);
  let alias = base;
  for (let i = 2; plugins.some(p => p.alias === alias); i++) alias = base + "-" + i;
  return alias;
}

function validate() {
  const alias = $("#alias").value;
  const p = current;
  let error = "";
  if (!p.allowed) {
    if (!p.present) error = "Plugin files are missing. Restore the installation and rescan.";
    else if (p.kind === "effect") error = "Effects are listed for reference. Only instruments can receive MIDI.";
    else if (!/^[a-z][a-z0-9_-]{0,47}$/.test(alias))
      error = "Start with a lowercase letter. Use a–z, 0–9, underscores or hyphens.";
    else if (plugins.some(other => other !== p && other.alias === alias))
      error = "This alias is already reserved. Choose another.";
  }
  let hint = "The agent uses this ID when requesting a render.";
  if (p.alias && !p.allowed) hint = "Adding this alias restores its saved patch and settings.";
  if (p.allowed && !p.present) hint = "Still whitelisted. Remove the alias to revoke access.";
  $("#hint").textContent = error || hint;
  $("#hint").className = error ? "invalid" : "";
  $("#edit").disabled = Boolean(error);
  return !error;
}

function select(p, scroll = false) {
  current = p;
  $("#details").hidden = !p;
  $("#unselected").hidden = Boolean(p);
  if (!p) return;
  const previous = $("tr[data-selected]");
  if (previous) {
    previous.removeAttribute("data-selected");
    previous.querySelector(".chevron").remove();
    previous.querySelector("button").removeAttribute("aria-current");
  }
  const row = document.getElementById(p.id);
  row.dataset.selected = "";
  row.querySelector("button").setAttribute("aria-current", "true");
  const arrow = icon("arrow");
  arrow.classList.add("chevron");
  row.lastElementChild.append(arrow);
  $("#name").textContent = p.name;
  $("#vendor").textContent = [p.vendor || "Unknown vendor", p.version && "v" + p.version].filter(Boolean).join("  ·  ");
  $("#type").textContent = kinds[p.kind];
  $("#status").replaceChildren(status(p));
  $("#aliasBox").hidden = !p.alias && p.kind === "effect";
  $("#alias").value = p.alias || suggest(p.name);
  $("#alias").readOnly = Boolean(p.alias);
  $("#path").textContent = p.path;
  $("#edit").className = p.allowed ? "danger" : "primary";
  $("#edit").replaceChildren(icon(p.allowed ? "minus" : "plus"), p.allowed ? "Remove from whitelist" : "Add to whitelist");
  $("#edit").hidden = !p.allowed && p.kind === "effect";
  validate();
  if (scroll && matchMedia("(max-width: 920px)").matches) $("aside").scrollIntoView();
}

function pluginRow(p) {
  const row = node("tr");
  row.id = p.id;
  const identity = node("div", undefined, "identity");
  const tile = node("span", undefined, "tile " + p.kind);
  tile.append(icon(p.kind));
  const name = node("button", p.name);
  name.title = p.name;
  const labels = node("div");
  labels.append(name, node("small", p.vendor || "Unknown vendor"));
  identity.append(tile, labels);
  const alias = node("span", p.alias || "—", "alias");
  alias.title = p.alias || "";
  for (const value of [identity, kinds[p.kind], alias, status(p)]) {
    const cell = node("td");
    cell.append(value);
    row.append(cell);
  }
  row.addEventListener("click", () => select(p, true));
  return row;
}

function render(preferred = current, resetScroll = true) {
  for (const tab of tabs) {
    tab.setAttribute("aria-pressed", String(tab.dataset.filter === filter));
    tab.querySelector("span").textContent = plugins.filter(filters[tab.dataset.filter]).length;
  }
  const query = $("#query").value.trim().toLowerCase();
  const kind = $("#kind").value;
  const results = plugins.filter(p => filters[filter](p) && (!kind || p.kind === kind)
    && [p.name, p.vendor, p.alias, p.path].some(s => s?.toLowerCase().includes(query)));
  $("#rows").replaceChildren(...results.map(pluginRow));
  if (resetScroll) $(".scroll").scrollTop = 0;
  $("#empty").hidden = results.length > 0;
  $("#empty h2").textContent = plugins.length ? "No matching plugins" : "No VST3 plugins found";
  $("#empty p").textContent = plugins.length ? "Try a different search or filter." : "Check your scan folders or add a custom location on the host.";
  $("#clear").hidden = !plugins.length;
  $("#count").textContent = results.length + " of " + plugins.length + " plugins";
  select(results.includes(preferred) ? preferred : results[0]);
}

function resetFilters() {
  filter = "all";
  $("#kind").value = $("#query").value = "";
  render();
}

async function update(endpoint, options, progress) {
  message("");
  $("#progress").textContent = progress;
  $("#busy").showModal();
  try {
    if (!secret) throw new Error("Open the private link from the admin launcher.");
    const response = await fetch("/api/" + endpoint, {
      method: "POST", headers: { Authorization: "Bearer " + secret, "Content-Type": "application/json" },
      body: JSON.stringify(options), redirect: "error",
    });
    if (response.status === 401) sessionStorage.removeItem("admin");
    if (!response.headers.get("Content-Type")?.includes("application/json"))
      throw new Error("Dashboard unavailable. Check the local admin process.");
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail);
    const rank = p => p.allowed ? 0 : p.kind === "instrument" ? 1 : p.kind === "unknown" ? 2 : 3;
    plugins = data.plugins.sort((a, b) => rank(a) - rank(b));
    $("#audio").textContent = (data.sample_rate / 1000) + " kHz  ·  " + data.bit_depth + " bit";
    $("#roots").replaceChildren(...data.folders.map(folder => {
      const li = node("li");
      li.append(node("code", folder));
      return li;
    }));
    $("#skipped").textContent = data.skipped ? "Inaccessible entries skipped: " + data.skipped : "";
    $("#driveHelp").hidden = $("#full").hidden = !data.can_scan_drives;
    if (endpoint === "scan") {
      full = options.full;
      $("#scanTime").textContent = "Scanned " + new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      render(plugins.find(p => p.path === current?.path && p.name === current?.name && p.alias === current?.alias));
    } else {
      render(plugins.find(p => p.alias === options.alias), false);
      const selected = $("tr[data-selected]");
      if (selected) selected.scrollIntoView({ block: "nearest" });
      message((options.allow ? "Whitelisted " : "Removed ") + options.alias + ". Changes apply on the next render API request.");
    }
  } catch (e) {
    message(e instanceof TypeError ? "Dashboard disconnected. Check the host launcher and reopen the private link." : e.message, true);
  } finally {
    $("#busy").close();
  }
}

function scan(allDrives) {
  $("#locations").close();
  return update("scan", { full: allDrives }, allDrives ? "Scanning local drives…" : "Scanning plugin folders…");
}

for (const tab of tabs) tab.onclick = () => {
  filter = tab.dataset.filter;
  render();
};
for (const close of document.querySelectorAll("[data-close]")) close.onclick = () => close.closest("dialog").close();
$("#busy").oncancel = event => event.preventDefault();
$("#folders").onclick = () => $("#locations").showModal();
$("#rescan").onclick = () => scan(full);
$("#full").onclick = () => scan(true);
$("#standard").onclick = () => scan(false);
$("#clear").onclick = resetFilters;
$("#query").oninput = $("#kind").onchange = () => render();
$("#alias").oninput = validate;
$("#edit").onclick = () => {
  if (!validate()) return;
  const alias = $("#alias").value;
  operation = { id: current.id, allow: !current.allowed, alias };
  $("#confirmTitle").textContent = current.allowed ? "Remove from whitelist?" : "Add to whitelist?";
  $("#question").textContent = current.name + "  ·  " + alias;
  $("#confirmPath").textContent = current.path;
  $("#consequence").textContent = current.allowed
    ? "New renders will lose access. The plugin stays installed and its patch and settings are kept."
    : "This runs native plugin code on this PC to check compatibility. Only continue if you trust this installation.";
  $("#apply").textContent = current.allowed ? "Remove" : "Check and add";
  $("#apply").className = current.allowed ? "danger" : "primary";
  $("#confirm").showModal();
};
$("#apply").onclick = () => {
  $("#confirm").close();
  update("whitelist", operation, operation.allow ? "Checking instrument…" : "Removing access…");
};
$("#copyPath").onclick = async () => {
  try {
    await navigator.clipboard.writeText(current.path);
    message("Installation path copied.");
  } catch {
    message("Clipboard unavailable. Select the path to copy it manually.", true);
  }
};
drawWave();
scan(false);
