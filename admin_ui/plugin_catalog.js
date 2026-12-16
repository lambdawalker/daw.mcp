"use strict";

// Display hints only. A name match says nothing about a file's identity, safety,
// or ability to receive MIDI. The host owns discovery and compatibility checks.
globalThis.pluginInfo = (() => {
  // Original 24 × 24 line drawings, rendered with the dashboard's stroke.
  const icons = {
    piano: "M2 5h20v14H2zM7 5v14m5-14v14m5-14v14M6 5v7h2V5m8 0v7h2V5",
    organ: "M3 18V8l4-2v12m3 0V4l4-2v16m3 0v-7l4-2v9M2 21h20M4 11h2m5-4h2m5 7h2",
    flute: "M2 19 19 2l3 3L5 22zM5 16l3 3m8-14 3 3M6 14l1 1m2-4 1 1m2-4 1 1M18 6h.1",
    clarinet: "M6 22q4-3 4-8l1-8h2l1 8q0 5 4 8zM12 6V2h1M9 11h5m-5 4h6m-3 4h.1",
    oboe: "M12 2v4m-1.5 0h3l.5 9 2 6H8l2-6zM9 10h5m-4 4h5m-5 4h4",
    bassoon: "M5 2h5L9 6v12h3V9h3v10a3 3 0 0 1-3 3H9a3 3 0 0 1-3-3V6zM6 6h3m4.5 3c0-6 5-6 6-3l1 2",
    sax: "M3 4h3q5-4 7 1l2 11q.5 2 2 0l-1-4-2-2 8-2-1 4v4a5 5 0 0 1-10 1L9 6 6 4M9 9l3-.5m-2 4 3-.5",
    violin: "M10 6q-5-1-4 4 3 2-1 4c-3 5 2 7 5 7s8-2 5-7q-4-2-1-4 1-5-4-4zM10 3v13M8.5 3h3M8 16h4M21 3l-3 18",
    cello: "M12 2v14M10 3h4M9 15h6M12 19v3M12 6c-2 0-5 1-4 4q2 2-1 3c-3 4 1 6 5 6s8-2 5-6q-3-1-1-3c1-3-2-4-4-4z",
    trumpet: "M2 10h10q6 0 10-5v14q-4-5-10-5H6a2 2 0 0 1 0-4M2 8v4m5-5v10m3-10v10m3-10v10",
    trombone: "M8 8h4q3 0 6-5v9q-3-4-6-4M8 8a3 3 0 0 0 0 6h11a2.5 2.5 0 0 1 0 5H2M2 17v4m9-7v5",
    tuba: "M3 3h10l-3 6v7a2 2 0 0 0 4 0V9h7m-2-2v4m-1-2v7a6 6 0 0 1-12 0V9L3 3M6 9h4m3 3h6",
    horn: "M3 7h5a7 7 0 1 0 7 7V9q0-4 7-6v11q-4-4-7-2M11 14a3 3 0 1 1-3-3h7M4 4v3",
    guitar: "M14 11c2 4-2 4-3 7a4.7 4.7 0 1 1-6-6c3-1 3-5 7-3l6-6 3-1 1 3-3 1zM8 14a1.6 1.6 0 1 0 3.2 0A1.6 1.6 0 1 0 8 14M5 17l2 2",
    bass: "M13 12q4 0 1 3l-4 5c-4 4-10-1-7-6l3-4q4-5 3 1l8-8 5-1-3 4zM7 14l3 3m-5 0 2 2m8-11 2 2",
    drums: "M3 12q9 4 18 0v7q-9 4-18 0zM3 12q9-5 18 0M7 14v6m10-6v6M2 3l8 5m12-6-7 5",
    synth: "M2 13q2-12 5-5l3 8q2 6 4-2l2-6q2-7 4 1l2 5M2 20h20",
    modular: "M3 3h18v18H3zM7 7h.1M12 7h.1M17 7h.1M7 12c0 9 10 1 10 5M6 12h2m8 5h2M7 17h.1M17 12h.1",
    sampler: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
    orchestra: "M9 17V5l12-2v12M9 9l12-2M9 17a3.5 2.5 0 1 1-7 0 3.5 2.5 0 1 1 7 0m12-2a3.5 2.5 0 1 1-7 0 3.5 2.5 0 1 1 7 0",
    layers: "m2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",
    amp: "M3 3h18v18H3zM3 8h18M6 5.5h.1m3 0h.1M16 14.5a4 4 0 1 1-8 0 4 4 0 1 1 8 0M12 14.5h.1",
    mic: "M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 10v1a7 7 0 0 0 14 0v-1M12 18v4m-4 0h8",
    midi: "M3 5h6v3H3zM9 16h6v3H9zM15 9h6v3h-6zM4 12h2m12 6h2",
    rack: "M2 4h20v6H2zM2 14h20v6H2zM6 7h4m-4 10h4m6-10h.1m2.9 0h.1M16 17h.1m2.9 0h.1",
    eq: "M2 16h2c4 0 4-8 6-10m4 0c2 2 2 10 6 10h2M3 20h18M10 5a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
    filter: "M2 10h5q2 0 4-4c3-5 4 1 5 7q1 6 6 6M2 20h4m3 0h1",
    dynamics: "M3 3v18h18M6 17l7-8 8-3M13 14v.1m0 3v.1",
    comp: "M12 2v6M9 5l3 3 3-3M12 22v-6m-3 3 3-3 3 3M2 12h4l2-2 2 4 2-2h4l2 2 2-2h2",
    limit: "M2 4h20M2 16h3l3-8h3l3 12 3-8h2l1 4h2",
    clip: "M2 6h4m12 0h4M2 16h2L8 6h5l4 12h5",
    gate: "M2 12h3l2-6 3 12 2-6h2m1-8v16m3-8h4",
    transient: "M2 13h3L8 3l3 18 3-14 3 10 2-4h3",
    drive: "M2 15l4-9 3 7 3-10 1 18 3-11 2 7 4-9",
    mod: "M2 7q5-8 10 0t10 0M2 17q5-8 10 0t10 0",
    delay: "M3 3v18M8 6v12m5-10v8m5-6v4m4-3v2",
    reverb: "M2 9v6m4-9q5 6 0 12M11 4q7 8 0 16m5-18q10 10 0 20",
    width: "M2 12h7m-3-4-4 4 4 4m16-4h-7m3-4 4 4-4 4M12 4v16",
    faders: "M5 3v10m0 5v3M2 13h6v5H2zM12 3v4m0 5v9M9 7h6v5H9zM19 3v10m0 5v3m-3-8h6v5h-6z",
    gain: "M12 3v7m0 5v6M6 10h12v5H6zM3 4h4m10 0h4m-2-2v4",
    meter: "M3 18a10 10 0 1 1 18 0zM12 15l5-6M6 13h.1M8 9h.1M12 7h.1",
    spectrum: "M3 20V9m4 11V4m5 16V7m5 13V5m4 15v-7",
    pitch: "M2 15h5q2 0 3-4t3-4h9M2 20h7m6-8h7M4 4v6M1 7h6",
    repair: "M3 12h2l2-6 3 12 3-8 2 4 2-2h4M18 2v6m-3-3h6M6 17v4m-2-2h4",
    tape: "M2 10a5 5 0 1 0 10 0 5 5 0 1 0-10 0m10 0a5 5 0 1 0 10 0 5 5 0 1 0-10 0M7 10h.1m9.9 0h.1M3 13l4 6h10l4-6",
    record: "M2 12a10 10 0 1 0 20 0 10 10 0 1 0-20 0M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0M6 11q1-4 5-5m7 7q-1 4-5 5",
    link: "M10 13a5 5 0 0 1 0-7l2-2a5 5 0 0 1 7 7l-2 2M14 11a5 5 0 0 1 0 7l-2 2a5 5 0 0 1-7-7l2-2",
  };

  const entries = new Map();
  const key = name => name.trim().replace(/\s+/g, " ").toLowerCase();
  const groups = new Map();
  function register({ products, groups: categories }) {
    for (const [name, label] of Object.entries(categories)) groups.set(name, label);
    for (const {names, kind, developer, category, glyph, description} of products) {
      const entry = Object.freeze({ kind, developer, category, icon: icons[glyph], description });
      for (const name of names) entries.set(key(name), entry);
    }
  }

  const lookup = name => typeof name === "string" ? entries.get(key(name)) ?? null : null;
  lookup.group = category => groups.get(category) ?? category;
  if (typeof module !== "undefined" && module.exports) {
    register(require("./plugin_catalog.json"));
  } else {
    lookup.ready = fetch("/plugin_catalog.json").then(response => response.json()).then(register)
      .catch(() => console.warn("Offline descriptions unavailable. Using VST3 metadata."));
  }
  return lookup;
})();
