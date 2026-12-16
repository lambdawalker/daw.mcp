"use strict";

// Normalize catalog terms to familiar VST group names. Retain every specific
// subcategory supplied by a plugin, even when it belongs to several groups.
const catalogGroups = new Map([
  ["Equalizer", "EQ"], ["Synthesizer", "Synth"], ["Modular synth", "Synth"],
  ["Drums", "Drum"], ["Electric piano", "Piano"], ["Spatial audio", "Spatial"],
  ["Compressor", "Dynamics"], ["Limiter", "Dynamics"], ["De-esser", "Dynamics"],
  ["Transients", "Dynamics"], ["Metering", "Analyzer"], ["Stereo imaging", "Stereo"],
  ["Flanger", "Modulation"], ["Rotary speaker", "Modulation"], ["Gain", "Tools"],
  ["MIDI capture", "MIDI"], ["Audio repair", "Restoration"], ["Vocal repair", "Restoration"],
  ["Noise reduction", "Restoration"], ["Pitch editing", "Pitch Correction"],
  ["Vocal effects", "Vocals"], ["Vocal processing", "Vocals"],
  ["Plugin shell", "Tools"], ["Plugin host", "Tools"], ["Audio transfer", "Tools"],
]);

function setPluginDetails(p, native) {
  const vendor = p.vendor || native?.vendor;
  p.developer = vendor || p.info?.developer || "";
  p.developerSource = vendor ? "VST3" : p.developer ? "Catalog" : "";
  p.release = p.version || native?.version || "";
  p.description = p.info?.description || native?.description || "";
  const tags = new Map();
  for (const tag of [...(p.categories ?? []), ...(native?.categories ?? [])]) {
    if (!tags.has(tag.toLowerCase())) tags.set(tag.toLowerCase(), tag);
  }
  p.categorySource = tags.size ? "VST3" : p.info ? "Catalog" : "";
  p.groups = [...tags.values()];
  if (!p.groups.length && p.info) p.groups.push(catalogGroups.get(p.info.category) ?? p.info.category);
  p.facets = {
    categories: p.groups.length ? p.groups : ["Uncategorized"],
    developers: [p.developer || "Unknown developer"],
  };
}

class PluginFilters {
  constructor(refresh) {
    this.refresh = refresh;
    this.active = "categories";
    this.selected = { categories: new Set(), developers: new Set() };
    this.grid = document.querySelector("#facetGrid");
    this.query = document.querySelector("#facetQuery");
    this.clear = document.querySelector("#clearFacets");
    this.buttons = document.querySelectorAll("[data-facet]");
    this.entries = {};
    this.clear.onclick = () => {
      this.reset();
      refresh();
    };
    this.query.oninput = () => {
      this.grid.scrollTop = 0;
      this.draw();
    };
    for (const button of this.buttons) {
      button.onclick = () => {
        this.active = button.dataset.facet;
        this.query.value = "";
        this.grid.scrollTop = 0;
        this.draw();
      };
    }
  }

  reset() {
    this.selected.categories.clear();
    this.selected.developers.clear();
    this.query.value = "";
    this.grid.scrollTop = 0;
  }

  // OR inside a group, AND across groups. Counts reflect the other group's
  // selections so another tile can always broaden the current selection.
  filter(all, candidates) {
    const counts = { categories: new Map(), developers: new Map() };
    for (const p of all) {
      for (const name of Object.keys(counts)) {
        for (const label of p.facets[name]) {
          const key = label.toLowerCase();
          if (!counts[name].has(key)) counts[name].set(key, { label, count: 0 });
        }
      }
    }
    for (const name of Object.keys(counts)) {
      for (const key of this.selected[name]) {
        if (!counts[name].has(key)) this.selected[name].delete(key);
      }
    }
    const matches = (p, name) => !this.selected[name].size
      || p.facets[name].some(label => this.selected[name].has(label.toLowerCase()));
    const results = candidates.filter(p => {
      const category = matches(p, "categories");
      const developer = matches(p, "developers");
      if (developer) for (const tag of p.facets.categories) counts.categories.get(tag.toLowerCase()).count++;
      if (category) counts.developers.get(p.facets.developers[0].toLowerCase()).count++;
      return developer && category;
    });
    this.entries = counts;
    this.draw();
    return results;
  }

  draw() {
    const group = this.active;
    const query = this.query.value.trim().toLowerCase();
    for (const button of this.buttons) {
      button.setAttribute("aria-pressed", String(button.dataset.facet === group));
      button.querySelector("span").textContent = this.selected[button.dataset.facet].size || "";
    }
    this.clear.disabled = !this.selected.categories.size && !this.selected.developers.size && !query;
    this.query.placeholder = group === "categories" ? "Find a category" : "Find a developer";
    this.grid.setAttribute("aria-label", group === "categories" ? "Categories" : "Developers");
    const scroll = this.grid.scrollTop;
    const focus = document.activeElement?.dataset.facetKey;
    const entries = [...(this.entries[group] ?? [])]
      .filter(([key, entry]) => (entry.count || this.selected[group].has(key)) && key.includes(query))
      .sort((a, b) => a[0].localeCompare(b[0], undefined, { numeric: true }));
    const selected = this.selected[group];
    const buttons = entries.map(([key, { label, count }]) => {
      const item = document.createElement("button");
      item.dataset.facetKey = key;
      item.title = label;
      item.setAttribute("aria-pressed", String(selected.has(key)));
      const text = document.createElement("span");
      const total = document.createElement("small");
      text.textContent = label;
      total.textContent = count;
      item.append(text, total);
      item.onclick = () => {
        if (selected.has(key)) selected.delete(key);
        else selected.add(key);
        this.refresh();
      };
      return item;
    });
    this.grid.replaceChildren(...buttons);
    if (!buttons.length) this.grid.textContent = "No matching filters";
    this.grid.scrollTop = scroll;
    if (focus) buttons.find(button => button.dataset.facetKey === focus)?.focus({ preventScroll: true });
  }
}
