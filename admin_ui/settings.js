"use strict";

const renderSettings = (() => {
  const form = $("#settingsForm");
  const fields = [...form.querySelectorAll("input, select")];
  const master = new Set(["ceiling_db", "limiter_release_ms"]);
  const positive = new Set(["max_duration_seconds", "render_timeout_seconds", "limiter_release_ms"]);
  let saved, busy = false, dirty = false;
  let needed = [];

  function reviewLimits() {
    const panel = $("#limitReview");
    panel.hidden = !needed.length;
    if (panel.hidden) return;
    $("#requiredLimits").textContent = "This request needs " + needed.map(({field, count}) =>
      count.toLocaleString() + (field.id === "max_parts" ? " parts" : " MIDI events")).join(" and ") + ".";
    const missing = needed.some(({field, count}) => !(field.valueAsNumber >= count));
    const ready = saved && needed.every(({field, count}) => saved.settings[field.id] >= count);
    $("#useRequiredLimits").hidden = !missing;
    $("#limitHelp").textContent = missing ? "Raise only the limits below the required values. Changes apply to all projects."
      : ready ? "Your saved limits already cover this request. Retry it in Studio or with the agent."
      : "Review your changes, then save and retry the request.";
  }

  function message(text, error = false) {
    const output = $("#settingsMessage");
    output.textContent = text;
    output.classList.toggle("error", error);
  }

  function controls() {
    $("#settingsFields").disabled = !saved || busy;
    $("#resetSettings").disabled = !saved || busy;
    $("#saveSettings").disabled = busy || !dirty || !form.checkValidity();
    $("#reloadSettings").disabled = busy;
    $("#reloadSettings").textContent = dirty ? "Discard changes" : "Reload";
    $("#toSettings").classList.toggle("unsaved", dirty);
  }

  function value(settings, field) {
    return (master.has(field.id) ? settings.master : settings)[field.id];
  }

  function changes() {
    const patch = {};
    for (const field of fields) {
      const next = field.value === "" ? null : Number(field.value);
      if (next !== value(saved.settings, field)) {
        const group = master.has(field.id) ? (patch.master ??= {}) : patch;
        group[field.id] = next;
      }
    }
    return patch;
  }

  function bytes(n) {
    const units = ["bytes", "KiB", "MiB", "GiB", "TiB"];
    let unit = 0;
    while (n >= 1024 && unit < units.length - 1) { n /= 1024; unit++; }
    return n.toLocaleString(undefined, { maximumFractionDigits: 2 }) + " " + units[unit];
  }

  function duration(seconds) {
    const minutes = Math.floor(seconds / 60);
    const remainder = Number((seconds % 60).toFixed(3));
    if (minutes && !remainder) return minutes + " min";
    return (minutes ? minutes + " min " : "") + remainder + " sec";
  }

  function preview() {
    const total = $("#max_duration_seconds"), limit = $("#max_tail_seconds");
    const tail = Math.min(limit.valueAsNumber, 1);
    const valid = total.validity.valid && limit.validity.valid;
    const timeline = total.valueAsNumber - tail;
    $("#durationPreview").textContent = valid ? duration(total.valueAsNumber) : "Check timing";
    $("#timelinePreview").textContent = !valid ? "Enter a duration and tail within range."
      : timeline <= 0 ? "Shorten the tail to leave room for MIDI."
      : duration(timeline) + " of MIDI with the default " + tail + " sec tail.";
    const size = $("#max_midi_bytes"), space = $("#max_saved_bytes");
    $("#sizePreview").textContent = size.validity.valid ? bytes(size.valueAsNumber) + " per upload. Up to 1 MiB." : "Up to 1 MiB per upload.";
    $("#spacePreview").textContent = !space.validity.valid ? "Enter a number of bytes."
      : space.valueAsNumber && $("#max_saved_files").valueAsNumber ? bytes(space.valueAsNumber) + " across all saved renders."
      : "Saving is disabled.";
  }

  function update() {
    for (const field of fields) {
      field.setCustomValidity("");
      if (positive.has(field.id) && field.valueAsNumber === 0) field.setCustomValidity("Enter a value greater than zero.");
      if (field.step !== "any" && field.value && !Number.isSafeInteger(Number(field.value))) {
        field.setCustomValidity("Enter a whole number within the supported range.");
      }
      field.setAttribute("aria-invalid", String(!field.validity.valid));
    }
    dirty = Object.keys(changes()).length > 0;
    const invalid = fields.find(field => !field.validity.valid);
    if (invalid) message(invalid.labels[0].firstChild.textContent.trim() + " — " + invalid.validationMessage, true);
    else message(dirty ? "Unsaved changes" : "All changes saved");
    preview();
    reviewLimits();
    controls();
  }

  function fill(settings) {
    for (const field of fields) field.value = value(settings, field) ?? "";
    update();
  }

  async function transfer(patch) {
    if (busy) return;
    busy = true;
    controls();
    message(patch ? "Saving…" : "Loading settings…");
    try {
      saved = await request("settings", patch && { revision: saved.revision, settings: patch });
      fill(saved.settings);
      if (patch) {
        document.dispatchEvent(new CustomEvent("studio-configuration"));
        message("Settings saved for the next request.");
      }
    } catch (e) {
      message(e.message, true);
    } finally {
      busy = false;
      controls();
    }
  }

  form.oninput = update;
  form.onsubmit = event => {
    event.preventDefault();
    if (dirty && form.reportValidity()) transfer(changes());
  };
  $("#resetSettings").onclick = () => fill(saved.defaults);
  $("#reloadSettings").onclick = () => transfer();
  $("#useRequiredLimits").onclick = () => {
    for (const {field, count} of needed) {
      if (!(field.valueAsNumber >= count)) field.value = count;
    }
    update();
  };
  return { async open(limits) {
    needed = [$("#max_parts"), $("#max_events")].map(field => ({
      field, count: limits?.[field.id]?.required
    })).filter(({field, count}) => Number.isInteger(count) && count > 0 && count <= Number(field.max));
    reviewLimits();
    if (!dirty) await transfer();
    if (needed.length && !$("#settingsView").hidden) {
      $("#limitReview").scrollIntoView({block:"center"});
    }
  } };
})();
