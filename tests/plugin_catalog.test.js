"use strict";

// node --test tests/plugin_catalog.test.js
const assert = require("node:assert/strict");
const test = require("node:test");
require("../admin_ui/plugin_catalog.js");

test("distinct instruments have stroked icons and display-only descriptions", () => {
  const names = ["Pianoteq 7", "SWAM Alto Flute 3", "SWAM Alto Sax 3", "SWAM Violin 3",
    "SWAM French Horn F", "SWAM Trumpet", "MODO BASS 2", "EZdrummer 3", "Kontakt 7", "Vital"];
  const icons = new Set();
  for (const name of names) {
    const info = pluginInfo(name);
    assert.deepEqual(Object.keys(info).sort(), ["category", "description", "developer", "icon", "kind"]);
    assert.equal(info.kind, "instrument");
    assert.ok(info.category && info.description);
    assert.match(info.icon, /^[Mm][MmLlHhVvCcSsQqTtAaZz0-9., +\-]+$/);
    icons.add(info.icon);
  }
  assert.equal(icons.size, names.length);
});

test("mixed families keep the type of each product", () => {
  for (const [kind, names] of Object.entries({
    instrument: ["FabFilter One", "FabFilter Twin 2", "Surge XT", "MODO DRUM", "SWAM Bass Tuba"],
    effect: ["FabFilter Micro", "FabFilter Pro-C 2", "Surge XT Effects", "TR5 Dyna-Mu", "RX 9 De-click"],
    utility: ["RX 10 Connect", "dubler-midi-capture", "TR5 Metering", "Youlean Loudness Meter 2"],
    host: ["Komplete Kontrol", "Reason Rack Plugin", "WaveShell1-VST3 14.0_x64"],
  })) {
    for (const name of names) assert.equal(pluginInfo(name).kind, kind, name);
  }
});

test("supported versions share entries without collapsing distinct modules", () => {
  assert.equal(pluginInfo("  pianoteq   8 "), pluginInfo("Pianoteq 7"));
  assert.equal(pluginInfo("RX 9 De-click"), pluginInfo("RX 10 De-click"));
  assert.equal(pluginInfo("Ozone 10 Imager").category, "Stereo imaging");
  assert.notEqual(pluginInfo("Surge XT").icon, pluginInfo("Surge XT Effects").icon);
  assert.notEqual(pluginInfo("TR5 EQ-PA").description, pluginInfo("TR5 EQ-PB").description);
  assert.equal(pluginInfo("WaveShell1-VST3 14.8_x64").category, "Plugin shell");
});

test("unrecognized and partial names fall back to scan metadata", () => {
  for (const name of ["", null, {}, "constructor", "__proto__", "Pianoteq 7 clone",
    "SWAM", "TR5", "RX 9", "RX 9 Repair Assistant", "Ozone 9 Impact", "Unknown.vst3"]) {
    assert.equal(pluginInfo(name), null);
  }
});

test("developer hints follow product families and exact catalog matches", () => {
  for (const [name, developer] of [
    ["Pianoteq 8", "Modartt"], ["SWAM Cello 3", "Audio Modeling"],
    ["FabFilter One", "FabFilter"], ["FabFilter Pro-Q 3", "FabFilter"],
    ["TR5 CSR Hall", "IK Multimedia"], ["RX 10 De-click", "iZotope"],
    ["Youlean Loudness Meter 2", "Youlean"], ["Komplete Kontrol", "Native Instruments"],
  ]) assert.equal(pluginInfo(name).developer, developer);
  assert.equal(pluginInfo("FabFilter Unrelated"), null);
});
