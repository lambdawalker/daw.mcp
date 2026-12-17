"use strict";

const $ = selector => document.querySelector(selector);
const tabs = document.querySelectorAll("[data-filter]");
const kinds = {
  instrument: "Instrument", effect: "Effect", utility: "Utility", host: "Host", unknown: "Unverified",
};
const sources = {
  vst3: { name: "VST3", hint: "The installed plugin reports this type in moduleinfo.json." },
  native: { name: "VST3", hint: "The plugin reported this type when opened on the host." },
  check: { name: "Checked", hint: "This installation passed an instrument check in this session." },
  catalog: { name: "Catalog", hint: "Suggested by an offline name match. Compatibility still requires a check." },
  unknown: { name: "", hint: "No reported type, successful check or catalog match." },
};

// Keep the original scan kind for access decisions and exports. An offline
// description can help identify a plugin but cannot verify the installation.
function describePlugin(p) {
  const editor = editors.get(p.id);
  // A shell's selected member describes only that member.
  const native = (editor?.member ? null : editor?.metadata) ?? p.native;
  p.info = pluginInfo(p.name) ?? pluginInfo(native?.name);
  if (p.kind !== "unknown") {
    p.source = "vst3";
    p.displayKind = p.kind;
  } else if (p.checked_instrument) {
    p.source = "check";
    p.displayKind = "instrument";
  } else if (native?.kind === "instrument" || native?.kind === "effect") {
    p.source = "native";
    p.displayKind = native.kind;
  } else {
    p.source = p.info ? "catalog" : "unknown";
    p.displayKind = p.info?.kind ?? "unknown";
  }
  // Different products can share a name. Never describe a reported effect as a synth, or vice versa.
  if ((p.displayKind === "effect" && p.info?.kind === "instrument")
    || (p.displayKind === "instrument" && p.info?.kind === "effect")) p.info = null;
  p.effect = p.kind === "effect" || (p.source === "native" && p.displayKind === "effect");
  setPluginDetails(p, native);
  return p;
}

function typeLabel(p) {
  return [kinds[p.displayKind], sources[p.source].name].filter(Boolean).join(" · ");
}

const filters = {
  all: () => true,
  allowed: p => p.allowed,
  available: p => p.present && !p.allowed && !p.effect,
  missing: p => !p.present,
};
const secret = location.hash.slice(1) || sessionStorage.getItem("admin");
history.replaceState(null, "", location.pathname);
if (secret) sessionStorage.setItem("admin", secret);

let plugins = [];
let displayed = [];
let current;
let filter = "all";
let full = false;
let operation;
let revision = 0;
let serial = 0;
const facets = new PluginFilters(() => render());
let editors = new Map();
let editorSignature = "";
const launching = new Set();
const editing = p => launching.has(p.id) || ["opening", "open"].includes(editors.get(p.id)?.status);
let pending = new Map();
const sending = new Map();
const jobFor = p => pending.get(p.id) || sending.get(p.id);
const selectable = p => filters.available(p) && !jobFor(p) && !editing(p);
const checkLabels = {
  queued: "Queued", checking: "Checking", passed: "Passed", enabled: "Enabled",
  failed: "Failed", removing: "Removing",
};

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

function accessLabel(p) {
  if (!p.present) return "Missing";
  if (p.allowed) return "Whitelisted";
  return p.effect ? "View only" : "Available";
}

function status(p) {
  const job = jobFor(p);
  if (job) return node("span", checkLabels[job.status], "status " + job.status);
  const state = !p.present ? " missing" : p.allowed ? " allowed" : "";
  return node("span", accessLabel(p), "status" + state);
}

function csvCell(value) {
  let text = String(value ?? "");
  // Treat plugin metadata as text even when opened by a spreadsheet.
  if (/^[\t\r\n]|^\s*[=+@-]/.test(text.normalize("NFKC"))) text = "'" + text;
  return '"' + text.replaceAll('"', '""') + '"';
}

function exportInventory(format) {
  // Use the whole scan, never the filtered table, temporary IDs or draft aliases.
  const records = plugins.map(p => ({
    name: p.name, vendor: p.vendor, version: p.version, kind: p.kind,
    alias: p.alias, access: accessLabel(p), whitelisted: p.allowed, present: p.present, path: p.path,
    display_kind: p.displayKind, kind_source: p.source,
    category: p.groups.join(" | "), description: p.description,
    category_source: p.categorySource, developer: p.developer, developer_source: p.developerSource,
  }));
  if (!records.length) return;

  let file;
  if (format === "csv") {
    const columns = Object.keys(records[0]);
    const lines = records.map(record => columns.map(key => csvCell(record[key])).join(","));
    file = new Blob(["\uFEFF", columns.join(","), "\r\n", lines.join("\r\n"), "\r\n"],
      { type: "text/csv;charset=utf-8" });
  } else {
    file = new Blob([JSON.stringify(records, null, 2), "\n"], { type: "application/json" });
  }

  const link = node("a");
  const url = URL.createObjectURL(file);
  link.href = url;
  link.download = "daw-mcp-plugins." + format;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

$("#export").onclick = () => {
  const count = plugins.length;
  const scope = count === 1 ? "the only entry" : "all " + count + " entries";
  $("#exportSummary").textContent = "Download " + scope + " from the latest scan, regardless of filters or selection.";
  $("#exportDialog").showModal();
};
for (const button of document.querySelectorAll("[data-format]")) {
  button.onclick = () => {
    exportInventory(button.dataset.format);
    $("#exportDialog").close();
  };
}

function suggest(name) {
  const slug = name.normalize("NFKD").toLowerCase().replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
  const base = (/^[a-z]/.test(slug) ? slug : "vst-" + slug).slice(0, 42);
  let alias = base;
  const pending = new Set(Array.from(chosen, p => p.draft));
  for (const plugin of plugins) {
    const job = jobFor(plugin);
    if (job) pending.add(job.alias);
  }
  for (let i = 2; pending.has(alias) || plugins.some(p => p.alias === alias); i++) alias = base + "-" + i;
  return alias;
}

function aliasError(p, alias) {
  if (!/^[a-z][a-z0-9_-]{0,47}$/.test(alias))
    return "Start with a lowercase letter. Use a–z, 0–9, underscores or hyphens.";
  if (plugins.some(other => other !== p && (other.alias === alias || jobFor(other)?.alias === alias)))
    return "This alias is already reserved. Choose another.";
  return "";
}

function validate() {
  const alias = $("#alias").value;
  const p = current;
  let error = "";
  if (editing(p)) {
    $("#edit").disabled = true;
    $("#hint").textContent = "Close the editor to change access.";
    $("#hint").className = "";
    return false;
  }
  if (jobFor(p)) {
    $("#edit").disabled = true;
    $("#hint").textContent = "See Instrument checks for progress.";
    $("#hint").className = "";
    return false;
  }
  if (!p.allowed) {
    if (!p.present) error = "Plugin files are missing. Restore the installation and rescan.";
    else if (p.effect) error = "Effects are listed for reference. Only instruments can receive MIDI.";
    else if (!slots) error = "Whitelist full. Remove an instrument before adding another.";
    else error = aliasError(p, alias);
  }
  let hint = "The agent uses this ID when requesting a render.";
  if (p.source === "catalog" && ["effect", "utility"].includes(p.displayKind))
    hint = "The catalog suggests this plugin may not accept MIDI. Check only if you expect an instrument.";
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
  const previous = $("tr[data-current]");
  if (previous) {
    previous.removeAttribute("data-current");
    previous.querySelector(".chevron")?.remove();
    previous.querySelector("button").removeAttribute("aria-current");
  }
  const row = document.getElementById(p.id);
  row.dataset.current = "";
  row.querySelector("button").setAttribute("aria-current", "true");
  const arrow = icon("arrow");
  arrow.classList.add("chevron");
  row.lastElementChild.append(arrow);
  $("#name").textContent = p.name;
  $("#vendor").textContent = [p.developer || "Unknown developer", p.release && "v" + p.release].filter(Boolean).join("  ·  ");
  $("#vendor").title = p.developerSource && "Developer from " + p.developerSource;
  $("#description").hidden = !p.description;
  $("#description").textContent = p.description;
  $("#categoryTags").hidden = !p.groups.length;
  $("#categoryTags").replaceChildren(...p.groups.map(tag => node("span", tag)), node("small", p.categorySource));
  showEditorState(p);
  $("#type").textContent = kinds[p.displayKind];
  $("#type").title = $("#typeSource").title = sources[p.source].hint;
  $("#typeSource").textContent = sources[p.source].name;
  $("#status").replaceChildren(status(p));
  $("#aliasBox").hidden = !p.alias && p.effect;
  const job = jobFor(p);
  const value = job?.alias ?? aliasFor(p);
  if ($("#alias").value !== value) $("#alias").value = value;
  $("#alias").readOnly = Boolean(p.alias || job);
  $("#path").textContent = p.path;
  $("#edit").className = p.allowed ? "danger" : "primary";
  $("#edit").replaceChildren(icon(p.allowed ? "minus" : "plus"), p.allowed ? "Remove from whitelist" : "Add to whitelist");
  if (job) $("#edit").textContent = checkLabels[job.status];
  $("#edit").hidden = !p.allowed && p.effect;
  validate();
  if (scroll && matchMedia("(max-width: 920px) and (hover: none)").matches) $(".inspector").scrollIntoView();
}

function pluginTile(p) {
  const tile = node("span", undefined, "tile " + p.displayKind + (p.info ? " catalog" : ""));
  if (p.info) {
    const ns = "http://www.w3.org/2000/svg";
    const graphic = document.createElementNS(ns, "svg");
    graphic.setAttribute("viewBox", "0 0 24 24");
    graphic.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", p.info.icon);
    graphic.append(path);
    tile.append(graphic);
  } else tile.append(icon(p.displayKind));
  return tile;
}

function pluginRow(p) {
  const row = node("tr");
  row.id = p.id;
  const identity = node("div", undefined, "identity");
  const tile = pluginTile(p);
  const name = node("button", p.name);
  name.title = p.description ? p.name + " · " + p.description : p.name;
  const labels = node("div");
  const vendor = node("small", p.developer || "Unknown developer", "developer");
  vendor.title = p.developer ? p.developer + " · " + p.developerSource : vendor.textContent;
  labels.append(name, vendor, node("small", typeLabel(p), "compact-type"));
  const summary = node("span", p.description || "—", "summary");
  summary.title = p.description;
  identity.append(tile, labels);
  const type = node("div", kinds[p.displayKind], "plugin-type");
  type.title = sources[p.source].hint;
  if (sources[p.source].name) type.append(node("small", sources[p.source].name));
  const aliasValue = jobFor(p)?.alias ?? p.alias;
  const alias = node("span", aliasValue ?? "—", "alias");
  alias.title = alias.textContent;
  if (aliasValue) labels.append(node("small", aliasValue, "alias"));
  const access = status(p);
  labels.append(access.cloneNode(true));
  for (const [value, column] of [[identity, "name"], [summary, "desc"], [type, "type"], [alias, "alias"], [access, "access"]]) {
    const cell = node("td", undefined, column + "-col");
    cell.append(value);
    row.append(cell);
  }
  row.addEventListener("click", event => {
    if (jobFor(p)) return;
    name.focus({ preventScroll: true });
    choose(p, event);
  });
  if (jobFor(p)) {
    row.dataset.pending = jobFor(p).status;
    name.disabled = true;
  }
  return row;
}

function render(preferred = current, resetScroll = true) {
  for (const tab of tabs) {
    tab.setAttribute("aria-pressed", String(tab.dataset.filter === filter));
    tab.querySelector("span").textContent = plugins.filter(filters[tab.dataset.filter]).length;
  }
  const query = $("#query").value.trim().toLowerCase();
  const kind = $("#kind").value;
  finishDrag();
  dismissMenu();
  const candidates = plugins.filter(p => filters[filter](p) && (!kind || p.displayKind === kind)
    && [p.name, p.developer, p.alias, p.path, p.info?.category, p.description, ...p.groups]
      .some(s => s?.toLowerCase().includes(query)));
  const results = facets.filter(plugins, candidates);
  displayed = results;
  $("#rows").replaceChildren(...results.map(pluginRow));
  if (resetScroll) $(".scroll").scrollTop = 0;
  $("#empty").hidden = results.length > 0;
  $("#empty h2").textContent = plugins.length ? "No matching plugins" : "No VST3 plugins found";
  $("#empty p").textContent = plugins.length ? "Try a different search or filter." : "Check your scan folders or add a custom location on the host.";
  $("#clear").hidden = !plugins.length;
  $("#count").textContent = results.length + " of " + plugins.length + " plugins";
  select(results.includes(preferred) ? preferred : results[0]);
  visible = results.filter(selectable);
  if (!visible.includes(anchor)) anchor = null;
  syncSelection();
}

function resetFilters() {
  facets.reset();
  filter = "all";
  $("#kind").value = $("#query").value = "";
  render();
}

// The detail preview and range anchor are independent. Filtering can change
// the preview without selecting anything or moving the start of a range.
const chosen = new Set();
let visible = [];
let anchor = null;
let slots = 0;
const aliasFor = p => p.alias ?? p.draft ?? suggest(p.name);
const additive = event => event.ctrlKey || event.metaKey;

function applySelection(items) {
  // Keep existing aliases stable, including when two plugins share a name.
  const requested = [...new Set(items)];
  const keep = new Set(requested.slice(0, slots));
  for (const p of chosen) {
    if (!keep.has(p)) chosen.delete(p);
  }
  for (const p of keep) {
    if (chosen.has(p)) continue;
    if (!p.alias && !p.edited) p.draft = suggest(p.name);
    chosen.add(p);
  }
  syncSelection(requested.length > slots);
}

function range(from, to) {
  const start = displayed.indexOf(from);
  const end = displayed.indexOf(to);
  const span = displayed.slice(Math.min(start, end), Math.max(start, end) + 1).filter(selectable);
  return start <= end ? span : span.reverse();
}

function choose(p, event) {
  const canSelect = selectable(p) && slots > 0;
  const add = additive(event) || (canSelect && event.pointerType === "touch");
  if (canSelect) {
    if (event.shiftKey && anchor) {
      applySelection([...(add ? chosen : []), ...range(anchor, p)]);
    } else {
      anchor = p;
      if (add) {
        const next = new Set(chosen);
        if (next.has(p)) next.delete(p);
        else next.add(p);
        applySelection(next);
      } else {
        applySelection([p]);
      }
    }
  }
  select(p, !event.shiftKey && !add);
}

function syncSelection(limited = false) {
  const count = chosen.size;
  for (const p of visible) {
    const button = document.getElementById(p.id).querySelector("button");
    button.setAttribute("aria-pressed", String(chosen.has(p)));
  }
  const all = $("#selectAll");
  const clearVisible = canClearVisible();
  all.textContent = clearVisible ? "Clear visible" : "Select all";
  all.title = clearVisible ? "Deselect these results" : "Select available plugins in these results";
  all.hidden = !visible.length;
  all.disabled = !clearVisible && count === slots;
  $("#review").disabled = !count;
  $("#clearSelection").hidden = $("#selectedCount").hidden = !count;
  $("#selectedCount").textContent = count;
  $("#slotCount").hidden = !count && slots > 0;
  $("#scanTime").hidden = !$("#slotCount").hidden;
  $("#slotCount").classList.toggle("limited", limited);
  $("#slotCount").textContent = limited ? "Selection limited to " + slots + " free slots"
    : slots ? count + " of " + slots + " free slots selected" : "Whitelist full";
  if (current && chosen.has(current)) $("#alias").value = aliasFor(current);
}

function clearSelection() {
  anchor = null;
  applySelection([]);
}

function selectVisible() {
  anchor = visible[0] ?? null;
  applySelection([...chosen, ...visible]);
}

function canClearVisible() {
  return visible.some(p => chosen.has(p))
    && (chosen.size === slots || visible.every(p => chosen.has(p)));
}

$("#selectAll").onclick = () => {
  if (!canClearVisible()) return selectVisible();
  anchor = null;
  const shown = new Set(visible);
  applySelection([...chosen].filter(p => !shown.has(p)));
};
$("#clearSelection").onclick = clearSelection;

const scrollArea = $(".scroll");
scrollArea.addEventListener("click", event => {
  if (event.target === scrollArea) clearSelection();
});
scrollArea.addEventListener("keydown", event => {
  if (additive(event) && event.key.toLowerCase() === "a") {
    event.preventDefault();
    selectVisible();
  } else if (event.key === "Escape") {
    clearSelection();
  } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    const row = event.target.closest("#rows tr");
    if (!row) return;
    event.preventDefault();
    const direction = event.key === "ArrowDown" ? "nextElementSibling" : "previousElementSibling";
    let next = row[direction];
    while (next?.hasAttribute("data-pending")) next = next[direction];
    if (!next) return;
    next.querySelector("button").focus();
    if (!additive(event) || event.shiftKey) choose(displayed[next.sectionRowIndex], event);
  }
});

// Drag a contiguous range. Recompute from the initial selection on each move
// so reversing direction removes the rows the pointer has just left.
let drag = null;
const rows = $("#rows");
rows.addEventListener("pointerdown", event => {
  if (event.button !== 0 || event.pointerType !== "mouse" || !slots) return;
  const row = event.target.closest("tr");
  const start = row && displayed[row.sectionRowIndex];
  if (!start || !selectable(start)) return;
  drag = {
    id: event.pointerId, origin: event.clientY,
    from: event.shiftKey && anchor ? anchor : start,
    base: additive(event) ? [...chosen] : [],
  };
});

function dragFrame() {
  drag.frame = null;
  const rect = scrollArea.getBoundingClientRect();
  const top = Math.max(0, rect.top + scrollArea.querySelector("thead").offsetHeight);
  const bottom = Math.min(innerHeight, rect.bottom);
  if (bottom <= top) return;
  const y = Math.max(top + 1, Math.min(bottom - 1, rows.getBoundingClientRect().bottom - 1, drag.y));
  const row = document.elementFromPoint(rect.left + rect.width / 2, y)?.closest("#rows tr");
  const end = row && displayed[row.sectionRowIndex];
  if (end && end !== drag.last) {
    drag.last = end;
    const span = range(drag.from, end);
    applySelection([...drag.base, ...span]);
    select(span.at(-1));
  }
  // Keep extending the range with the mouse held near a scrolling edge.
  const before = scrollArea.scrollTop;
  if (drag.y < top + 18) scrollArea.scrollTop -= 8;
  if (drag.y > bottom - 18) scrollArea.scrollTop += 8;
  if (scrollArea.scrollTop !== before) drag.frame = requestAnimationFrame(dragFrame);
}

window.addEventListener("pointermove", event => {
  if (!drag || event.pointerId !== drag.id) return;
  if (!(event.buttons & 1)) return finishDrag();
  drag.y = event.clientY;
  if (!drag.active) {
    if (Math.abs(drag.origin - drag.y) < 6) return;
    // Capture on the table body so releasing the drag cannot click a row.
    rows.setPointerCapture(drag.id);
    drag.active = true;
    anchor = drag.from;
    document.getElementById(anchor.id).querySelector("button").focus({ preventScroll: true });
  }
  if (!drag.frame) drag.frame = requestAnimationFrame(dragFrame);
});

function finishDrag(event) {
  if (!drag) return;
  cancelAnimationFrame(drag.frame);
  if (drag.active && event?.type === "pointerup") {
    drag.y = event.clientY;
    dragFrame();
    cancelAnimationFrame(drag.frame);
  }
  drag = null;
}
window.addEventListener("pointerup", finishDrag);
window.addEventListener("pointercancel", finishDrag);
window.addEventListener("blur", finishDrag);
rows.addEventListener("lostpointercapture", finishDrag);

const rowMenu = $("#rowMenu");
rows.addEventListener("contextmenu", event => {
  const row = event.target.closest("tr");
  if (!row || !rowMenu.showPopover || event.shiftKey) return;
  event.preventDefault();
  const p = displayed[row.sectionRowIndex];
  if (jobFor(p)) return;
  if (!chosen.has(p) && selectable(p) && slots) {
    anchor = p;
    applySelection([p]);
  }
  select(p);
  row.querySelector("button").focus({ preventScroll: true });
  $("#menuOpen").disabled = $("#openEditor").disabled;
  $("#menuReview").hidden = !chosen.has(p);
  $("#menuReview span").textContent = "Review selected (" + chosen.size + ")…";
  $("#menuRemove").hidden = !p.allowed;
  $("#menuSelectAll").disabled = !visible.length || chosen.size >= slots;
  $("#menuClear").disabled = !chosen.size;
  rowMenu.showPopover();
  rowMenu.style.left = Math.max(6, Math.min(event.clientX, innerWidth - rowMenu.offsetWidth - 6)) + "px";
  rowMenu.style.top = Math.max(6, Math.min(event.clientY, innerHeight - rowMenu.offsetHeight - 6)) + "px";
  rowMenu.querySelector("button:enabled:not([hidden])").focus({ preventScroll: true });
});
rowMenu.addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button) return;
  rowMenu.hidePopover();
  if (button.id === "menuSelectAll") selectVisible();
  else $(button.dataset.action).click();
});
rowMenu.addEventListener("keydown", event => {
  if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
  event.preventDefault();
  const actions = [...rowMenu.querySelectorAll("button:enabled:not([hidden])")];
  const next = actions.indexOf(document.activeElement) + (event.key === "ArrowDown" ? 1 : -1);
  actions[(next + actions.length) % actions.length].focus();
});
function dismissMenu() {
  if (rowMenu.hidePopover && rowMenu.matches(":popover-open")) rowMenu.hidePopover();
}
scrollArea.addEventListener("scroll", dismissMenu);
window.addEventListener("resize", dismissMenu);
window.addEventListener("scroll", dismissMenu);

const parallelChecks = $("#parallelChecks");
const checksKey = "daw.mcp.parallelChecks";

function configureChecks({ cores, auto, max_manual }) {
  let saved = parallelChecks.value;
  if (!saved) {
    try { saved = localStorage.getItem(checksKey); } catch { /* Storage may be disabled. */ }
  }
  parallelChecks.disabled = false;
  parallelChecks.replaceChildren(new Option("Auto (" + auto + ")", "auto"));
  for (let n = 1; n <= max_manual; n++) {
    const option = new Option(n === 1 ? "1 (serial)" : String(n), String(n));
    option.selected = option.value === saved;
    parallelChecks.add(option);
  }
  $("#parallelHint").textContent = "Auto uses 60% of " + cores + (cores === 1 ? " available core." : " available cores.");
}

parallelChecks.onchange = async () => {
  if (pending.size) {
    try {
      applyView(await request("whitelist/parallel", { parallel_checks: limitChoice() }));
    } catch (e) {
      message(e.message, true);
      return;
    }
  }
  try { localStorage.setItem(checksKey, parallelChecks.value); } catch { /* Keep this session's choice. */ }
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
    const label = (p.alias ? "Restore · " : "") + typeLabel(p);
    details.append(node("strong", p.name), node("small", label, p.displayKind), node("code", p.path));
    const input = node("input");
    input.setAttribute("aria-label", "Alias for " + p.name);
    input.maxLength = 48;
    input.spellcheck = false;
    input.autocomplete = "off";
    input.value = aliasFor(p);
    input.readOnly = Boolean(p.alias);
    input.oninput = () => {
      p.edited = true;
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
  submit(items);
};

const limitChoice = () => parallelChecks.value === "auto" ? null : Number(parallelChecks.value);
let timer;
let lastReport;

function drawReport(work) {
  const signature = JSON.stringify(work);
  if (signature === lastReport) return;
  lastReport = signature;
  const busy = pending.size > 0;
  const { total, completed, active, failed } = work;
  $("#checks").classList.toggle("working", busy);
  $("#workState").textContent = busy ? "Working" : "Idle";
  $("#progress").textContent = total ? completed + " of " + total + " checked" : "No checks yet";
  $("#percent").textContent = (total ? Math.floor(completed * 100 / total) : 0) + "%";
  $("#checkBar").max = total || 1;
  $("#checkBar").value = completed;
  $("#checkCounts").textContent = busy
    ? active.length + " running · " + (total - completed - active.length) + " queued · " + failed + " failed"
    : total ? (total - failed) + " enabled · " + failed + " failed" : "Select instruments to start checking.";

  const rank = { checking: 0, queued: 1, failed: 2, passed: 3, enabled: 4 };
  const entries = work.items.slice().sort((a, b) => rank[a.status] - rank[b.status]);
  $("#activeChecks").replaceChildren(...entries.map(item => {
    const li = node("li");
    li.dataset.state = item.status;
    const mark = node("span", undefined, "work-icon");
    if (item.status !== "checking") {
      mark.append(icon(item.status === "queued" ? "clock" : item.error ? "warning" : "check"));
    }
    li.append(mark, node("strong", item.name), node("small", checkLabels[item.status]), node("code", item.alias));
    if (item.error) li.append(node("p", item.error));
    return li;
  }));
}

async function request(endpoint, options) {
  if (!secret) throw new Error("Open the private dashboard link from the host console.");
  const headers = { Authorization: "Bearer " + secret };
  if (options) headers["Content-Type"] = "application/json";
  else headers["X-Catalog-Revision"] = String(revision);
  const response = await fetch("/api/" + endpoint, {
    method: options ? "POST" : "GET", headers, body: JSON.stringify(options), redirect: "error",
  });
  if (response.status === 401) sessionStorage.removeItem("admin");
  if (response.ok && response.headers.get("Content-Type") === "audio/wav") return response.arrayBuffer();
  if (!response.headers.get("Content-Type")?.includes("application/json"))
    throw new Error("Dashboard unavailable. Check the local admin process.");
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail);
  return data;
}

// Change only affected rows during a check. Leave unrelated input, focus and scrolling alone.
function syncBusyRows() {
  for (const p of displayed) {
    const row = document.getElementById(p.id);
    if (row.dataset.pending === jobFor(p)?.status) continue;
    row.replaceWith(pluginRow(p));
    if (current === p) select(p);
  }
  visible = displayed.filter(selectable);
  if (!visible.includes(anchor)) anchor = null;
  for (const p of chosen) {
    if (!selectable(p) || !plugins.includes(p)) chosen.delete(p);
  }
  syncSelection();
  if (current) validate();
}

function loadCatalog(data, reset) {
  const old = new Map(plugins.map(p => [p.id, p]));
  if (reset) chosen.clear();
  const rank = p => p.allowed ? 0 : p.displayKind === "instrument" ? 1 : p.displayKind === "unknown" ? 2 : 3;
  plugins = data.plugins.map(p => {
    if (!reset && old.has(p.id)) return describePlugin(Object.assign(old.get(p.id), p));
    return describePlugin(p);
  }).sort((a, b) => rank(a) - rank(b));
  configureChecks(data.check_limits);
  $("#export").disabled = !plugins.length;
  $("#roots").replaceChildren(...data.folders.map(folder => {
    const li = node("li");
    li.append(node("code", folder));
    return li;
  }));
  $("#skipped").textContent = data.skipped ? "Inaccessible entries skipped: " + data.skipped : "";
  $("#driveHelp").hidden = $("#full").hidden = !data.can_scan_drives;
  const preferred = plugins.includes(current) ? current
    : plugins.find(p => p.path === current?.path && p.name === current?.name);
  const focusId = document.activeElement.closest("#rows tr")?.id;
  render(preferred, reset);
  if (focusId) document.getElementById(focusId)?.querySelector("button").focus({ preventScroll: true });
}

function applyView(data, scan = false) {
  // A progress poll can arrive after a more recent edit response.
  if (data.serial < serial) return;
  serial = data.serial;
  const reset = scan && !pending.size && !sending.size;
  pending = new Map(data.work.items.filter(i => i.pending).map(i => [i.id, i]));
  slots = data.slots_remaining;
  const nextEditors = JSON.stringify(data.editors ?? {});
  const editorChanged = editorSignature !== nextEditors;
  if (editorChanged) {
    editorSignature = nextEditors;
    editors = new Map(Object.entries(data.editors ?? {}));
  }
  if (data.plugins && (scan || data.revision !== revision)) {
    revision = data.revision;
    loadCatalog(data, reset);
  } else if (editorChanged) {
    plugins.forEach(describePlugin);
    render(current, false);
  }
  syncBusyRows();
  drawReport(data.work);
  clearTimeout(timer);
  if (pending.size || plugins.some(editing)) timer = setTimeout(poll, pending.size ? 450 : 800);
}

async function poll() {
  try {
    applyView(await request("whitelist/progress"));
  } catch {
    // The host continues processing if a poll or a browser session is interrupted.
    lastReport = null;
    $("#checkCounts").textContent = "Waiting for the host. Retrying…";
    clearTimeout(timer);
    timer = setTimeout(poll, 1500);
  }
}

async function submit(items, remove = false) {
  if (items.some(item => pending.has(item.id) || sending.has(item.id))) return;
  message("");
  for (const item of items) sending.set(item.id, { ...item, status: remove ? "removing" : "queued" });
  syncBusyRows();
  try {
    const data = remove
      ? await request("whitelist", { ...items[0], allow: false })
      : await request("whitelist/enable", { items, parallel_checks: limitChoice(), background: true });
    applyView(data);
    if (remove) message("Removed " + items[0].alias + ". Changes apply on the next render API request.");
  } catch (e) {
    message(e.message, true);
    // A lost reply can leave checks running. Reconcile with the host before retrying.
    poll();
  } finally {
    for (const item of items) sending.delete(item.id);
    syncBusyRows();
  }
}

async function scan(allDrives) {
  $("#locations").close();
  message("");
  const button = $("#rescan");
  if (button.disabled) return;
  button.disabled = $("#standard").disabled = $("#full").disabled = true;
  button.replaceChildren(icon("refresh"), "Scanning…");
  try {
    applyView(await request("scan", { full: allDrives }), true);
    full = allDrives;
    $("#scanTime").textContent = "Scanned " + new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch (e) {
    message(e.message, true);
  } finally {
    button.disabled = $("#standard").disabled = $("#full").disabled = false;
    button.replaceChildren(icon("refresh"), "Rescan");
  }
}

for (const tab of tabs) tab.onclick = () => {
  filter = tab.dataset.filter;
  render();
};
for (const close of document.querySelectorAll("[data-close]")) close.onclick = () => close.closest("dialog").close();
$("#folders").onclick = () => $("#locations").showModal();
$("#rescan").onclick = () => scan(full);
$("#full").onclick = () => scan(true);
$("#standard").onclick = () => scan(false);
$("#clear").onclick = resetFilters;
$("#query").oninput = $("#kind").onchange = () => render();
$("#alias").oninput = () => {
  current.edited = true;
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
function showEditorState(p) {
  const editor = editors.get(p.id);
  const busy = editing(p);
  const button = $("#openEditor");
  button.disabled = busy || !p.present || Boolean(jobFor(p));
  button.querySelector("span").textContent = busy
    ? editor?.status === "open" ? "Editor open" : "Opening…" : "Open VST";
  const choices = editor?.choices ?? [];
  const member = $("#member");
  $("#memberBox").hidden = !choices.length;
  member.disabled = busy;
  if (member.dataset.plugin !== p.id || member.options.length !== choices.length) {
    member.dataset.plugin = p.id;
    member.replaceChildren(...choices.map((name, i) => new Option(name, String(i))));
    if (editor?.member) member.selectedIndex = choices.indexOf(editor.member);
  }
  const hint = $("#editorStatus");
  const parameters = editor?.parameters ?? [];
  const controls = $("#controls");
  controls.hidden = !parameters.length;
  if (controls.dataset.plugin !== p.id) controls.open = true;
  controls.dataset.plugin = p.id;
  controls.querySelector("dl").replaceChildren(...parameters.flatMap(([name, value]) =>
    [node("dt", name), node("dd", value)]));
  const hints = {
    parameters: parameters.length
      ? "This plugin has no editor window. Its initial parameter values are shown below."
      : "This plugin has no editor window or readable parameters.",
    choose: "Choose a plugin from this bundle, then open it.",
    open: "The editor runs on the host desktop. Close its window when finished.",
    opening: "Loading the plugin on the host desktop…",
    closed: "Editor closed. Your saved patch is unchanged.",
  };
  hint.textContent = editor?.error || hints[editor?.status] || "";
  hint.hidden = !hint.textContent;
  hint.classList.toggle("invalid", Boolean(editor?.error));
}

$("#openEditor").onclick = () => {
  if (!current || $("#openEditor").disabled) return;
  const member = $("#member");
  const choice = member.options[member.selectedIndex];
  operation = { editor: true, id: current.id, member: choice ? Number(choice.value) : null };
  $("#confirmTitle").textContent = "Open VST editor?";
  $("#question").textContent = choice ? current.name + " · " + choice.text : current.name;
  $("#confirmPath").textContent = current.path;
  $("#consequence").textContent = "This runs native plugin code on the host desktop. Only open plugins you trust. The dashboard leaves your saved patch and whitelist unchanged.";
  $("#apply").textContent = "Open editor";
  $("#apply").className = "primary";
  $("#confirm").showModal();
};

async function openEditor({ id, member }) {
  if (launching.has(id)) return;
  launching.add(id);
  message("");
  if (current?.id === id) showEditorState(current);
  try {
    applyView(await request("editor", { id, member }));
  } catch (e) {
    message(e.message, true);
    poll();
  } finally {
    launching.delete(id);
    if (current?.id === id) showEditorState(current);
    syncBusyRows();
  }
}

$("#apply").onclick = () => {
  $("#confirm").close();
  if (operation.editor) return openEditor(operation);
  submit([{ id: operation.id, alias: operation.alias }], !operation.allow);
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
pluginInfo.ready.then(() => scan(false));
