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
  const pending = new Set(Array.from(chosen, p => p.draft));
  for (let i = 2; pending.has(alias) || plugins.some(p => p.alias === alias); i++) alias = base + "-" + i;
  return alias;
}

function aliasError(p, alias) {
  if (!/^[a-z][a-z0-9_-]{0,47}$/.test(alias))
    return "Start with a lowercase letter. Use a–z, 0–9, underscores or hyphens.";
  if (plugins.some(other => other !== p && other.alias === alias))
    return "This alias is already reserved. Choose another.";
  return "";
}

function validate() {
  const alias = $("#alias").value;
  const p = current;
  let error = "";
  if (!p.allowed) {
    if (!p.present) error = "Plugin files are missing. Restore the installation and rescan.";
    else if (p.kind === "effect") error = "Effects are listed for reference. Only instruments can receive MIDI.";
    else if (!slots) error = "Whitelist full. Remove an instrument before adding another.";
    else error = aliasError(p, alias);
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
  $("#alias").value = aliasFor(p);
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
  const pickBox = node("label", undefined, "pick");
  if (filters.available(p)) {
    const box = node("input");
    box.type = "checkbox";
    box.setAttribute("aria-label", "Select " + p.name);
    pickBox.onclick = event => event.stopPropagation();
    box.onchange = () => {
      pick(p, box.checked);
      syncSelection();
    };
    pickBox.append(box);
  }
  identity.append(pickBox, tile, labels);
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
  visible = results.filter(filters.available);
  syncSelection();
}

function resetFilters() {
  filter = "all";
  $("#kind").value = $("#query").value = "";
  render();
}

// Keep the selection across searches, but never reuse IDs from an older scan.
const chosen = new Set();
let visible = [];
let slots = 0;
const aliasFor = p => p.alias ?? p.draft ?? suggest(p.name);

function pick(p, checked) {
  if (!checked) chosen.delete(p);
  else if (chosen.size < slots) {
    if (!p.alias) p.draft ??= suggest(p.name);
    chosen.add(p);
  }
}

function syncSelection() {
  const count = chosen.size;
  let checked = 0;
  for (const p of visible) {
    const box = document.getElementById(p.id).querySelector("input");
    box.checked = chosen.has(p);
    box.disabled = !box.checked && count === slots;
    if (box.checked) checked++;
  }
  const all = $("#checkAll");
  all.checked = checked > 0 && checked === visible.length;
  all.indeterminate = checked > 0 && checked < visible.length;
  all.disabled = !visible.length || (!checked && count === slots);
  all.parentElement.title = !slots ? "Whitelist full" : "Select available plugins in these results";
  $("#review").disabled = !count;
  $("#clearSelection").hidden = $("#selectedCount").hidden = !count;
  $("#selectedCount").textContent = count;
  $("#slotCount").hidden = !count && slots > 0;
  $("#scanTime").hidden = !$("#slotCount").hidden;
  $("#slotCount").textContent = slots ? count + " of " + slots + " free slots selected" : "Whitelist full";
  if (current && chosen.has(current)) $("#alias").value = aliasFor(current);
}

$("#checkAll").onchange = () => {
  const add = $("#checkAll").checked && chosen.size < slots;
  if (add && visible.filter(p => !chosen.has(p)).length > slots - chosen.size)
    message("Selected up to the whitelist limit. Review the selection before enabling.");
  for (const p of visible) pick(p, add);
  syncSelection();
};
$("#clearSelection").onclick = () => {
  chosen.clear();
  syncSelection();
};

function checkAliases() {
  const counts = new Map();
  for (const p of chosen) {
    const alias = aliasFor(p);
    counts.set(alias, (counts.get(alias) || 0) + 1);
  }
  let error = "";
  const inputs = $("#reviewList").querySelectorAll("input");
  let index = 0;
  for (const p of chosen) {
    const alias = aliasFor(p);
    const problem = aliasError(p, alias) || (counts.get(alias) > 1 && !p.alias ? "Use a unique alias for each plugin." : "");
    inputs[index++].setAttribute("aria-invalid", String(Boolean(problem)));
    error ||= problem;
  }
  $("#enable").disabled = Boolean(error);
  $("#batchHint").className = error ? "invalid" : "";
  $("#batchHint").textContent = error || "Only instruments that pass will be enabled. Saved aliases restore their previous settings.";
  return !error;
}

$("#review").onclick = () => {
  $("#reviewList").replaceChildren(...Array.from(chosen, p => {
    const row = node("li");
    const details = node("div");
    details.append(node("strong", p.name), node("small", p.alias ? "Restore" : kinds[p.kind], p.kind), node("code", p.path));
    const input = node("input");
    input.setAttribute("aria-label", "Alias for " + p.name);
    input.maxLength = 48;
    input.spellcheck = false;
    input.autocomplete = "off";
    input.value = aliasFor(p);
    input.readOnly = Boolean(p.alias);
    input.oninput = () => {
      p.draft = input.value;
      if (current === p) {
        $("#alias").value = p.draft;
        validate();
      }
      checkAliases();
    };
    row.append(details, input);
    return row;
  }));
  $("#enable").textContent = "Check and enable (" + chosen.size + ")";
  checkAliases();
  $("#batch").showModal();
  $("#reviewList").scrollTop = 0;
};

$("#enable").onclick = () => {
  if (!checkAliases()) return;
  const items = Array.from(chosen, p => ({ id: p.id, alias: aliasFor(p) }));
  $("#batch").close();
  update("whitelist/enable", { items }, "Checking selected plugins…");
};

async function showProgress(signal) {
  try {
    const response = await fetch("/api/whitelist/progress", {
      headers: { Authorization: "Bearer " + secret }, signal, redirect: "error",
    });
    if (response.ok) {
      const step = await response.json();
      if (step && !signal.aborted)
        $("#progress").textContent = "Checking " + step.index + " of " + step.total + " · " + step.alias;
    }
  } catch {
    // The original request reports errors. Progress is optional.
  }
  if (!signal.aborted) setTimeout(() => showProgress(signal), 800);
}

function batchResult(data, reviewed) {
  const failed = Object.entries(data.failed);
  const summary = "Enabled " + data.enabled.length + " of " + reviewed.length + (reviewed.length === 1 ? " selected plugin." : " selected plugins.");
  if (failed.length) {
    $("#issuesTitle").textContent = failed.length === 1 ? "One plugin could not be enabled" : "Some plugins could not be enabled";
    $("#summary").textContent = summary;
    $("#failed").replaceChildren(...failed.map(([alias, reason]) => {
      const row = node("li");
      const plugin = reviewed.find(p => aliasFor(p) === alias);
      row.append(node("strong", plugin.name + " · " + alias), node("code", plugin.path), node("p", reason));
      return row;
    }));
    $("#issues").showModal();
  }
  message(summary + (data.enabled.length ? " Changes apply on the next render API request." : ""), !data.enabled.length);
}

async function update(endpoint, options, progress) {
  message("");
  $("#progress").textContent = progress;
  $("#busy").showModal();
  const progressRequest = new AbortController();
  if (options.items) showProgress(progressRequest.signal);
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
    const reviewed = Array.from(chosen);
    slots = data.slots_remaining;
    chosen.clear();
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
      const alias = options.items ? data.enabled[0] : options.alias;
      render(plugins.find(p => p.alias === alias), false);
      const selected = $("tr[data-selected]");
      if (selected) selected.scrollIntoView({ block: "nearest" });
      if (options.items) batchResult(data, reviewed);
      else message((options.allow ? "Whitelisted " : "Removed ") + options.alias + ". Changes apply on the next render API request.");
    }
  } catch (e) {
    message(e instanceof TypeError ? "Dashboard disconnected. Check the host launcher and reopen the private link." : e.message, true);
  } finally {
    progressRequest.abort();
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
$("#alias").oninput = () => {
  current.draft = $("#alias").value;
  validate();
};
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
