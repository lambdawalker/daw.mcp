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
  // Share one entry across equivalent module names and supported versions.
  function family(kind, developer, ...prefixes) {
    return (names, category, glyph, description) => {
      const entry = Object.freeze({ kind, developer, category, icon: icons[glyph], description });
      for (const prefix of prefixes) {
        for (const name of [names].flat()) entries.set(key(prefix + name), entry);
      }
    };
  }

  const product = kind => (developer, ...args) => family(kind, developer, "")(...args);
  const instrument = product("instrument");
  const effect = product("effect");
  const utility = product("utility");
  const host = product("host");
  const swam = family("instrument", "Audio Modeling", "SWAM ");
  swam(["Flute", "Flute 3"], "Woodwinds", "flute", "Modeled concert flute for airy melodies, quick runs and sustained high notes.");
  swam(["Alto Flute", "Alto Flute 3"], "Woodwinds", "flute", "Alto flute in G with a darker, breathier tone than the concert flute.");
  swam(["Bass Flute", "Bass Flute 3"], "Woodwinds", "flute", "Low flute pitched an octave below the concert flute, with a soft, airy attack.");
  swam(["Piccolo", "Piccolo 3"], "Woodwinds", "flute", "Small flute that sounds an octave above the concert flute and cuts through an ensemble.");
  swam(["Clarinet", "Clarinet 3"], "Woodwinds", "clarinet", "Single-reed woodwind with mellow low notes and a clear, ringing upper register.");
  swam(["Bass Clarinet", "Bass Clarinet 3"], "Woodwinds", "clarinet", "Low clarinet with a dark, rounded tone for bass lines and woodwind harmonies.");
  swam(["Oboe", "Oboe 3"], "Woodwinds", "oboe", "Double-reed woodwind with a focused, penetrating tone for exposed melodies.");
  swam(["English Horn", "English Horn 3"], "Woodwinds", "oboe", "The alto member of the oboe family, with a lower, plaintive voice.");
  swam(["Bassoon", "Bassoon 3"], "Woodwinds", "bassoon", "Low double reed for agile bass figures, short accents and lyrical tenor solos.");
  swam(["Contrabassoon", "Contrabassoon 3"], "Woodwinds", "bassoon", "Sounds an octave below the bassoon, adding weight to the lowest orchestral lines.");
  swam(["Soprano Sax", "Soprano Sax 3"], "Saxophone", "sax", "High saxophone with a bright, focused voice that carries a melody.");
  swam(["Alto Sax", "Alto Sax 3"], "Saxophone", "sax", "Mid-high saxophone with a clear attack and a singing tone for leads and section parts.");
  swam(["Tenor Sax", "Tenor Sax 3"], "Saxophone", "sax", "Warm, full-bodied saxophone for expressive solos and lower harmonies.");
  swam(["Baritone Sax", "Baritone Sax 3"], "Saxophone", "sax", "Deep saxophone with a strong, reedy attack for bass riffs and section accents.");
  swam("Trumpet", "Brass", "trumpet", "Modeled trumpet for bright leads, sustained fanfares and sharp brass accents.");
  swam("Trumpet C", "Brass", "trumpet", "Trumpet in C with a clear, direct tone for orchestral melodies and fanfares.");
  swam("Piccolo Trumpet", "Brass", "trumpet", "High trumpet for bright, agile passages above a brass section.");
  swam("Flugelhorn", "Brass", "trumpet", "Mellow brass voice with a rounder attack than a trumpet, suited to lyrical solos.");
  swam("Flugelhorn Eb", "Brass", "trumpet", "Flugelhorn in E-flat with a lighter sound for upper brass melodies.");
  swam("French Horn Bb", "Brass", "horn", "Horn in B-flat for clear upper-register lines and blended brass harmonies.");
  swam("French Horn F", "Brass", "horn", "Horn in F for warm sustained chords, broad melodies and orchestral calls.");
  swam("Alto Trombone", "Brass", "trombone", "High trombone with a lighter sound for upper harmonies and agile solos.");
  swam("Tenor Trombone", "Brass", "trombone", "Slide brass instrument with a resonant middle register for melodies and chords.");
  swam("Tenor Bass Trombone", "Brass", "trombone", "Tenor trombone with an extended low range for parts spanning the brass section.");
  swam("Bass Trombone", "Brass", "trombone", "Low trombone with a powerful attack for bass lines and emphatic accents.");
  swam("Double Bass Trombone", "Brass", "trombone", "Contrabass trombone for the deepest slide-brass lines in an orchestral score.");
  swam("Euphonium", "Brass", "tuba", "Tenor brass instrument with a smooth, rounded sound for moving inner parts and solos.");
  swam("Bass Tuba", "Brass", "tuba", "Low brass voice that anchors chords and doubles orchestral bass lines.");
  swam("Tuba Eb", "Brass", "tuba", "Tuba in E-flat for rounded bass parts and nimble low brass melodies.");
  swam(["Violin", "Violin 3"], "Strings", "violin", "Modeled solo violin for high melodies, expressive bow changes and vibrato.");
  swam(["Viola", "Viola 3"], "Strings", "violin", "Bowed alto string instrument with a darker tone for inner harmonies and solos.");
  swam(["Cello", "Cello 3"], "Strings", "cello", "Modeled solo cello with a warm low register and a singing upper range.");
  swam(["Double Bass", "Double Bass 3"], "Strings", "cello", "Deepest orchestral string voice for bowed bass lines and plucked accompaniment.");

  instrument("Modartt", ["Pianoteq 7", "Pianoteq 8"], "Piano", "piano", "Models string vibration and soundboard resonance in acoustic pianos and other instruments.");
  instrument("Modartt", "Organteq 1", "Organ", "organ", "Models a pipe organ with individual stops for combining different pipe sounds.");
  instrument("Applied Acoustics Systems", "Lounge Lizard EP-4", "Electric piano", "piano", "Models tine and reed electric pianos, from soft chords to a percussive bark.");
  instrument("Applied Acoustics Systems", "AAS Player", "Sound library", "layers", "Plays presets from installed Applied Acoustics Systems sound packs.");
  instrument("Applied Acoustics Systems", "Chromaphone 3", "Synthesizer", "synth", "Combines modeled resonators to create mallets, drums, bells and tuned textures.");
  instrument("Arturia", "CS-80 V4", "Synthesizer", "synth", "Recreates the Yamaha CS-80 for expressive analog-style brass, strings and leads.");
  instrument("Toontrack", "EZdrummer 3", "Drums", "drums", "Plays sampled acoustic drum kits and includes grooves for arranging drum parts.");
  instrument("Steinberg", "Groove Agent SE", "Drums", "drums", "Triggers drum samples and patterns from pads to build kits and rhythm tracks.");
  instrument("Steinberg", "Halion Sonic SE", "Sound library", "layers", "Steinberg workstation for playing layered instrument sounds from installed libraries.");
  instrument("Jamstik", "Jamstik Creator", "Sound library", "guitar", "Plays and edits instrument sounds designed for the Jamstik MIDI guitar.");
  host("Native Instruments", "Komplete Kontrol", "Plugin host", "rack", "Browses presets and hosts compatible instruments and effects in one player.");
  instrument("Native Instruments", ["Kontakt", "Kontakt 7"], "Sampler", "sampler", "Loads Kontakt instruments and sample libraries with their own performance controls.");
  instrument("Native Instruments", "Massive", "Synthesizer", "synth", "Wavetable synthesizer with extensive modulation for moving bass sounds and leads.");
  instrument("IK Multimedia", ["MODO BASS", "MODO BASS 2"], "Bass", "bass", "Models bass instruments, string behavior and playing techniques for expressive bass lines.");
  instrument("IK Multimedia", "MODO DRUM", "Drums", "drums", "Combines modeled drums and sampled kit elements with adjustable tuning and damping.");
  instrument("Applied Acoustics Systems", "Multiphonics CV-1", "Modular synth", "modular", "Patches together oscillators, filters and control signals in a virtual modular synth.");
  instrument("Steinberg", "Padshop", "Synthesizer", "synth", "Builds evolving pads and textures from tiny grains of sampled sound.");
  instrument("IK Multimedia", "Philharmonik 2", "Orchestra", "orchestra", "Plays sampled orchestral strings, woodwinds, brass and percussion.");
  instrument("Native Instruments", "Reaktor 6", "Modular synth", "modular", "Builds and plays modular synthesizers, sequencers and custom effects.");
  host("Reason Studios", "Reason Rack Plugin", "Plugin host", "rack", "Combines Reason instruments, effects and sequencers in a virtual rack.");
  instrument("IK Multimedia", "SampleTank 4", "Sound library", "layers", "Layers sampled instruments and combines them with effects in a multitimbral workstation.");
  instrument("SFZTools", "sfizz", "Sampler", "sampler", "Plays sample instruments defined by SFZ files, including key and velocity mappings.");
  instrument("Plogue", "sforzando", "Sampler", "sampler", "Loads an SFZ instrument and maps its samples across the keyboard.");
  instrument("Applied Acoustics Systems", "String Studio VS-3", "Synthesizer", "guitar", "Models plucked, bowed and struck strings to create acoustic and synthetic tones.");
  instrument("Applied Acoustics Systems", "Strum GS-2", "Guitar", "guitar", "Models acoustic and electric guitars with chord voicings, picking and strumming.");
  instrument("Surge Synth Team", ["Surge", "Surge XT"], "Synthesizer", "synth", "Hybrid synth with multiple oscillator types, flexible modulation and layered sounds.");
  instrument("IK Multimedia", ["Syntronik", "Syntronik 2"], "Synthesizer", "synth", "Combines samples of vintage synthesizers with modeled filters and layered patches.");
  instrument("Applied Acoustics Systems", "Ultra Analog VA-3", "Synthesizer", "synth", "Virtual analog synthesizer for layered basses, leads, arpeggios and pads.");
  instrument("UVI", "UVIWorkstation", "Sound library", "layers", "Plays installed UVI soundbanks and layers instruments across MIDI channels.");
  instrument("Vital Audio", "Vital", "Synthesizer", "synth", "Wavetable synthesizer that reshapes harmonics and animates sounds with modulation.");
  utility("Vochlea", "dubler-midi-capture", "MIDI capture", "midi", "Records and cleans up MIDI notes from the Dubler voice-to-MIDI app.");

  const fab = family("effect", "FabFilter", "FabFilter ");
  fab("Micro", "Filter", "filter", "Sweeps a resonant filter in response to the incoming audio level.");
  instrument("FabFilter", "FabFilter One", "Synthesizer", "synth", "Single-oscillator synthesizer with a resonant filter for basses and leads.");
  fab("Pro-C 2", "Compressor", "comp", "Controls track or mix dynamics with selectable compression styles and sidechain filtering.");
  fab("Pro-DS", "De-esser", "mic", "Detects and softens sharp S sounds in vocals or a complete mix.");
  fab("Pro-G", "Gate", "gate", "Reduces bleed and background noise between notes using gating or expansion.");
  fab("Pro-L 2", "Limiter", "limit", "Controls output peaks and measures loudness for mastering.");
  fab("Pro-MB", "Dynamics", "dynamics", "Compresses or expands selected frequency ranges independently.");
  fab("Pro-Q 3", "Equalizer", "eq", "Shapes individual frequencies with static or dynamic bands and a spectrum display.");
  fab("Pro-R", "Reverb", "reverb", "Creates room and hall ambience with frequency-specific control over decay.");
  fab("Saturn 2", "Saturation", "drive", "Applies different distortion and saturation styles to separate frequency bands.");
  fab("Simplon", "Filter", "filter", "Combines two resonant filters in series or parallel for tone shaping.");
  fab("Timeless 3", "Delay", "delay", "Creates stereo echoes with tape-style feedback, filtering and modulation.");
  instrument("FabFilter", "FabFilter Twin 2", "Synthesizer", "synth", "Virtual analog synth with three oscillators and flexible filter modulation.");
  fab("Volcano 3", "Filter", "filter", "Routes audio through multiple modulated filters for rhythmic sweeps and movement.");

  const neutron = family("effect", "iZotope", "Neutron 4");
  neutron("", "Mixing", "faders", "Combines track analysis, equalization, compression and other tools in a mixing chain.");
  neutron(" Compressor", "Compressor", "comp", "Controls dynamics separately across frequency bands, with sidechain options.");
  neutron(" Equalizer", "Equalizer", "eq", "Adjusts track tone and helps identify frequencies that compete with another track.");
  neutron(" Exciter", "Saturation", "drive", "Blends harmonic distortion styles to add presence or grit in selected bands.");
  neutron(" Gate", "Gate", "gate", "Closes down quiet passages independently across frequency bands to reduce bleed.");
  neutron(" Sculptor", "Tone shaping", "spectrum", "Adapts the spectral balance of a track toward a chosen instrument profile.");
  neutron(" Transient Shaper", "Transients", "transient", "Adjusts attack and sustain by frequency band to soften or emphasize note onsets.");
  neutron(" Unmask", "Mixing", "spectrum", "Reduces competing frequencies in one track to make another easier to hear.");
  neutron(" Visual Mixer", "Mixing", "faders", "Controls level, pan and width across tracks using linked iZotope plugins.");

  const ozone = family("effect", "iZotope", "Ozone 9", "Ozone 10");
  ozone("", "Mastering", "rack", "Chains EQ, dynamics, stereo imaging and limiting to master a finished mix.");
  ozone(" Dynamic EQ", "Equalizer", "eq", "Boosts or cuts a frequency range when its level crosses a threshold.");
  ozone(" Dynamics", "Dynamics", "dynamics", "Combines compression and limiting across independently adjustable frequency bands.");
  ozone(" Equalizer", "Equalizer", "eq", "Balances the overall tone of a mix with adjustable mastering EQ bands.");
  ozone(" Exciter", "Saturation", "drive", "Adds harmonics to selected frequency bands to bring out warmth or brightness.");
  ozone(" Imager", "Stereo imaging", "width", "Narrows or widens different frequency bands of a stereo mix.");
  ozone(" Low End Focus", "Bass processing", "transient", "Changes the contrast between low-frequency sounds to clarify kick and bass.");
  ozone(" Master Rebalance", "Mastering", "faders", "Adjusts the relative level of vocals, bass or drums inside a stereo mix.");
  ozone(" Match EQ", "Equalizer", "eq", "Compares a mix with a reference and creates an EQ curve to match its tone.");
  ozone(" Maximizer", "Limiter", "limit", "Raises perceived loudness while keeping peaks below a set output ceiling.");
  ozone(" Spectral Shaper", "Tone shaping", "spectrum", "Dynamically softens harsh peaks within a selected frequency range.");
  ozone(" Vintage Compressor", "Compressor", "comp", "Levels a mix with analog-style compression and a frequency-sensitive detector.");
  ozone(" Vintage EQ", "Equalizer", "eq", "Makes broad tonal changes with a vintage tube-style equalizer.");
  ozone(" Vintage Limiter", "Limiter", "limit", "Controls peaks with analog-style color and adjustable limiting behavior.");
  ozone(" Vintage Tape", "Tape", "tape", "Simulates tape saturation and the tonal changes of analog recording.");
  effect("iZotope", "Ozone 10 Impact", "Dynamics", "dynamics", "Expands or compresses short-term dynamics across bands to change the punch of a mix.");
  effect("iZotope", "Ozone 10 Stabilizer", "Equalizer", "eq", "Continuously adjusts the tonal balance of a mix to reduce resonances and unevenness.");

  const rx = family("effect", "iZotope", "RX 9 ", "RX 10 ");
  family("effect", "iZotope", "RX 8 ", "RX 9 ", "RX 10 ")("Breath Control", "Vocal repair", "mic", "Lowers breath sounds between sung or spoken phrases.");
  utility("iZotope", ["RX 9 Connect", "RX 10 Connect"], "Audio transfer", "link", "Sends selected audio to the RX editor for repair and brings the edited audio back.");
  rx("De-click", "Audio repair", "repair", "Detects and repairs short clicks and pops in a recording.");
  rx("De-clip", "Audio repair", "clip", "Estimates missing waveform peaks where an overloaded recording clipped.");
  rx("De-crackle", "Audio repair", "repair", "Reduces persistent fine crackle in noisy or damaged recordings.");
  rx("De-ess", "De-esser", "mic", "Attenuates harsh sibilants in dialogue and singing.");
  rx("De-hum", "Audio repair", "spectrum", "Removes steady electrical hum and related harmonic tones.");
  rx("De-plosive", "Vocal repair", "mic", "Reduces low-frequency thumps caused by bursts of air hitting a microphone.");
  rx("De-reverb", "Audio repair", "reverb", "Reduces the sound of room reflections captured in a recording.");
  rx("Guitar De-noise", "Audio repair", "guitar", "Reduces guitar amp noise, fret squeaks and unwanted pick sounds.");
  utility("iZotope", ["RX 9 Monitor", "RX 10 Monitor"], "Monitoring", "link", "Routes playback from the RX editor through the audio device used by the DAW.");
  rx("Mouth De-click", "Vocal repair", "mic", "Targets lip smacks and mouth clicks in vocal and spoken recordings.");
  rx("Spectral De-noise", "Noise reduction", "spectrum", "Uses a noise profile to reduce broadband noise such as hiss or fan noise.");
  rx("Voice De-noise", "Noise reduction", "mic", "Reduces changing background noise around dialogue and sung vocals.");
  effect("iZotope", "RX 10 Repair Assistant", "Audio repair", "repair", "Analyzes a recording and suggests a chain of repairs for common audio problems.");

  const tr = family("effect", "IK Multimedia", "TR5 ");
  tr("Black 76", "Compressor", "comp", "Fast FET-style compression for catching peaks and emphasizing drum or vocal attack.");
  tr("Brickwall Limiter", "Limiter", "limit", "Places a firm ceiling on peaks at the end of a processing chain.");
  tr("British Channel", "Channel strip", "faders", "Combines EQ, filters and dynamics modeled on a classic British mixing console.");
  tr("Bus Compressor", "Compressor", "comp", "Compresses a group of instruments together to smooth out changes in their combined level.");
  tr("Classic Clipper", "Clipper", "clip", "Trims transient peaks with a variable clipping curve that also adds harmonics.");
  tr("Classic Comp", "Compressor", "comp", "Analog-style mastering compressor with a filter to reduce pumping from bass hits.");
  tr("Classic EQ", "Equalizer", "eq", "Shapes the tone of a track or mix with parametric bands and shelving filters.");
  tr("Classic Multi Band Limiter", "Limiter", "limit", "Restrains peaks in separate frequency ranges to balance the level of a mix.");
  tr("Comprexxor", "Compressor", "comp", "Combines compression ratios, sidechain filtering and optional harmonic distortion.");
  tr("CSR Hall", "Reverb", "reverb", "Simulates the long, diffuse reflections of a concert hall.");
  tr("CSR Inverse", "Reverb", "reverb", "Creates a swelling reverse-style reverb for transitions, drums and vocal effects.");
  tr("CSR Plate", "Reverb", "reverb", "Adds the dense, bright tail of a plate reverb to vocals or instruments.");
  tr("CSR Room", "Reverb", "reverb", "Creates early reflections and short tails to place tracks in a virtual room.");
  tr("De Esser", "De-esser", "mic", "Reduces sharp consonants in a vocal without turning down the entire phrase.");
  tr("Dyna-Mu", "Compressor", "comp", "Models a variable-mu tube compressor for smooth level control on groups and mixes.");
  tr("EQ-73", "Equalizer", "eq", "Combines a modeled British preamp with three bands of EQ for broad tonal changes.");
  tr("EQ-81", "Equalizer", "eq", "Four-band console EQ with two midrange filters and high- and low-pass filtering.");
  tr("EQ-PA", "Equalizer", "eq", "Three-band American console EQ with a narrower focus at stronger boosts or cuts.");
  tr("EQ-PB", "Equalizer", "eq", "Four-band console EQ with two overlapping midrange bands for shaping voices and guitars.");
  tr("EQ-PG", "Equalizer", "faders", "Ten-band graphic EQ for adjusting fixed frequency ranges with individual sliders.");
  tr("EQP-1A", "Equalizer", "eq", "Tube-style program EQ with separate boost and attenuation controls for broad curves.");
  tr("EQual", "Equalizer", "eq", "Combines precise digital EQ adjustments with curves modeled on analog hardware.");
  tr("Fame Studio Reverb", "Reverb", "reverb", "Recreates the sound of the rooms and spaces at FAME Studios in Muscle Shoals.");
  tr("Joe Chiccarelli Vocal Strip", "Vocal processing", "mic", "Combines parallel compression, tone shaping and effects for mixing a lead vocal.");
  tr("Leslie", "Rotary speaker", "amp", "Models a rotating speaker cabinet for the sweeping sound often heard on organs.");
  tr("Linear Phase EQ", "Equalizer", "eq", "Adjusts frequency balance while preserving the relative timing of frequency components.");
  tr("Master EQ-432", "Equalizer", "eq", "Models a mastering equalizer for fine adjustments across the full mix.");
  tr("Master Match", "Mastering", "spectrum", "Uses reference recordings to guide changes to the tone and level of a mix.");
  utility("IK Multimedia", "TR5 Metering", "Metering", "meter", "Displays levels, loudness, spectral balance and stereo information for a mix.");
  tr("Mic Room", "Microphone", "mic", "Changes a recording’s tone to approximate a different microphone.");
  tr("One", "Mastering", "faders", "Combines tonal balance, dynamics, stereo width and loudness controls in one processor.");
  tr("Opto Comp", "Compressor", "comp", "Models an optical compressor for smooth, gradual control of uneven levels.");
  tr("Precision Comp-Limiter", "Dynamics", "dynamics", "Models British diode-bridge hardware with separate compression and limiting controls.");
  tr("Quad Compressor", "Compressor", "comp", "Adjusts compression independently across up to four frequency bands.");
  tr("Quad Image", "Stereo imaging", "width", "Sets stereo width by frequency band to keep bass centered and spread higher sounds.");
  tr("Quad Limiter", "Limiter", "limit", "Limits peaks separately in up to four frequency bands.");
  tr("Saturator X", "Saturation", "drive", "Adds harmonic color using a choice of tape, tube and other saturation models.");
  tr("Space Delay", "Delay", "delay", "Recreates the multi-head tape echoes and spring reverb of the Roland RE-201.");
  tr("Stealth Limiter", "Limiter", "limit", "Controls peaks to increase loudness with minimal change in tone.");
  tr("Suite", "Mastering", "rack", "Hosts a configurable chain of T-RackS mixing and mastering modules.");
  tr("Sunset Sound Studio Reverb", "Reverb", "reverb", "Recreates the rooms, chambers and other reverbs at Sunset Sound in Los Angeles.");
  tr("Tape Echo", "Delay", "delay", "Models the Echoplex EP-3 tape delay, including its progressively colored repeats.");
  tr("Tape Machine 24", "Tape", "tape", "Simulates the saturation and frequency response of the MCI JH-24 multitrack recorder.");
  tr("Tape Machine 440", "Tape", "tape", "Adds the tape compression and tonal character of the Ampex 440B recorder.");
  tr("Tape Machine 80", "Tape", "tape", "Models the Studer A80 tape machine for analog-style recording and mixdown.");
  tr("Tape Machine 99", "Tape", "tape", "Emulates the sound of the Revox PR99 stereo reel-to-reel deck.");
  tr("TASCAM 388", "Tape", "tape", "Models the compact eight-track reel-to-reel recorder and mixer from TASCAM.");
  tr("TASCAM PORTA ONE", "Tape", "tape", "Recreates the coloration of a four-track cassette home studio.");
  tr("TEAC A-3340S", "Tape", "tape", "Simulates the analog character of TEAC’s four-track reel-to-reel recorder.");
  tr("TEAC A-6100 MKII", "Tape", "tape", "Models TEAC’s stereo mastering tape deck for processing a finished mix.");
  tr("The Farm Stone Room", "Reverb", "reverb", "Recreates the strong drum reflections of the stone room at The Farm studio.");
  tr("VC-670", "Compressor", "comp", "Vintage variable-mu tube compression for smoothing a stereo mix or instrument group.");
  tr("White 2A", "Compressor", "comp", "Models a tube optical leveling amplifier for smooth control of vocals and bass.");
  tr("White Channel", "Channel strip", "faders", "Combines EQ, compression and gating from a modern British-style console channel.");

  effect("IK Multimedia", ["AmpliTube 4", "AmpliTube 5"], "Guitar amp", "amp", "Combines virtual guitar and bass amps, cabinets, pedals and microphones.");
  effect("Auburn Sounds", ["Auburn Sounds Panagement 2", "Auburn Sounds Panagement 2-64"], "Spatial audio", "width", "Positions a sound in a virtual space using binaural panning, distance and reflections.");
  effect("Blue Cat Audio", "BC Gain 3 VST3(Dual)", "Gain", "gain", "Adjusts left and right or mid and side levels independently.");
  effect("Blue Cat Audio", "BC Gain 3 VST3(Mono)", "Gain", "gain", "Adjusts the level of a mono track and can link gain changes across tracks.");
  effect("Blue Cat Audio", "BC Gain 3 VST3(Stereo)", "Gain", "gain", "Adjusts both sides of a stereo track together while preserving their balance.");
  effect("Native Instruments", "Bite", "Distortion", "drive", "Reduces bit depth and sample rate to create grainy digital distortion.");
  effect("Native Instruments", "Dirt", "Distortion", "drive", "Blends two distortion stages for sounds ranging from gentle drive to heavy fuzz.");
  effect("Native Instruments", "Driver", "Distortion", "drive", "Combines a resonant filter and distortion for moving, gritty textures.");
  effect("Acustica Audio", "FIRETHECLIP", "Clipper", "clip", "Shaves off transient peaks using a choice of digital clipping curves.");
  effect("Acustica Audio", "FIRETHECLIPZL", "Clipper", "clip", "Zero-latency version of Fire The Clip for controlling peaks while tracking.");
  effect("Native Instruments", "Flair", "Flanger", "mod", "Uses tuned delay lines to create moving resonances and chord-like flanging effects.");
  effect("Native Instruments", "Freak", "Modulation", "mod", "Uses ring modulation and frequency shifting to create metallic or inharmonic textures.");
  utility("iZotope", "Insight 2", "Metering", "meter", "Displays loudness, peaks, spectrum and stereo information for music and post-production.");
  effect("Celemony", "Melodyne", "Pitch editing", "pitch", "Separates recorded audio into editable notes to adjust pitch, timing and phrasing.");
  effect("IK Multimedia", "MixBox", "Multi-effects", "rack", "Chains rack modules for dynamics, tone shaping, modulation and ambience.");
  effect("iZotope", "Nectar 3", "Vocal processing", "mic", "Combines pitch correction, EQ, compression and effects for mixing vocals.");
  effect("iZotope", "Neoverb", "Reverb", "reverb", "Blends three reverb engines and shapes the result to fit alongside a dry sound.");
  effect("Applied Acoustics Systems", "Objeq Delay", "Delay", "delay", "Passes echoes through modeled resonators for pitched and percussive delay effects.");
  effect("Native Instruments", "Passive EQ", "Equalizer", "eq", "Models a passive tube equalizer for broad, smooth changes in tone.");
  effect("Native Instruments", "Raum", "Reverb", "reverb", "Creates spaces ranging from short room reflections to long, modulated reverb tails.");
  effect("Native Instruments", "RC 24", "Reverb", "reverb", "Recreates three vintage digital hall algorithms for spacious reverb tails.");
  effect("Native Instruments", "RC 48", "Reverb", "reverb", "Models a digital studio reverb with two hall algorithms for vocals and instruments.");
  utility("iZotope", "Relay", "Mixing", "faders", "Controls gain, pan and stereo width and shares track information with iZotope tools.");
  effect("Native Instruments", "Replika XT", "Delay", "delay", "Creates rhythmic stereo echoes using different delay models and modulation effects.");
  effect("Audio Damage", "RoughRider3", "Compressor", "comp", "Character compressor for pronounced pumping and punch on drums and rhythmic tracks.");
  effect("sonible", "smartcomp2", "Compressor", "comp", "Analyzes incoming audio to suggest compression settings and control dynamics by frequency.");
  effect("sonible", "smartEQ3", "Equalizer", "eq", "Learns a track’s spectral balance and helps reduce frequency clashes between tracks.");
  effect("sonible", "smartlimit", "Limiter", "limit", "Suggests limiting settings and displays loudness and dynamics against delivery targets.");
  effect("Native Instruments", "Solid Bus Comp", "Compressor", "comp", "Console-style bus compressor for balancing the combined dynamics of several tracks.");
  effect("Native Instruments", "Solid Dynamics", "Dynamics", "dynamics", "Combines compression and expansion or gating in a console-style dynamics section.");
  effect("Native Instruments", "Solid EQ", "Equalizer", "eq", "Four-band console-style equalizer with additional high- and low-pass filters.");
  utility("Steinberg", "SpectraLayers", "Spectral editing", "layers", "Separates and edits sounds as layers in a time-frequency display.");
  effect("Native Instruments", "Supercharger", "Compressor", "comp", "Adds tube-style compression and saturation with a central compression control.");
  effect("Native Instruments", "Supercharger GT", "Compressor", "comp", "Combines tube-style compression, saturation and tone controls with adjustable timing.");
  effect("Surge Synth Team", ["Surge XT Effects", "SurgeEffectsBank"], "Multi-effects", "rack", "Applies effects from the Surge synthesizer to audio from other instruments or tracks.");
  utility("iZotope", "Tonal Balance Control 2", "Analysis", "spectrum", "Compares a mix’s frequency balance with genre targets or a reference track.");
  effect("IK Multimedia", "TONEX", "Guitar amp", "amp", "Plays captured tone models of guitar or bass amplifiers, cabinets and pedals.");
  effect("Native Instruments", "Transient Master", "Transients", "transient", "Shapes the attack and sustain of notes to bring percussion forward or soften a track.");
  utility("sonible", "truebalance", "Analysis", "spectrum", "Compares spectral balance and stereo width with reference material.");
  utility("sonible", "truelevel", "Metering", "meter", "Compares loudness and dynamics with release targets and reference recordings.");
  effect("Native Instruments", "VC 160", "Compressor", "comp", "VCA-style compression with a pronounced attack for drums and bass.");
  effect("Native Instruments", "VC 2A", "Compressor", "comp", "Optical tube-style compressor for gently leveling vocals or sustained instruments.");
  effect("Native Instruments", "VC 76", "Compressor", "comp", "Fast FET compressor for controlling peaks and adding punch to drums or vocals.");
  effect("iZotope", "Vinyl", "Lo-fi", "record", "Simulates record wear, pitch wobble, surface noise and the tone of vinyl playback.");
  effect("iZotope", "Vocal Doubler", "Vocal effects", "mic", "Adds subtle pitch and timing differences to simulate a second vocal take.");
  effect("iZotope", "VocalSynth 2", "Vocal effects", "mic", "Processes vocals through vocoder, talkbox and other synthesized voice effects.");
  host("Waves", ["WaveShell1-VST3 13.5_x64", "WaveShell1-VST3 14.0_x64", "WaveShell1-VST3 14.5_x64", "WaveShell1-VST3 14.8_x64"], "Plugin shell", "rack", "Provides the host with access to the individual Waves plugins installed on this computer.");
  utility("Youlean", "Youlean Loudness Meter 2", "Metering", "meter", "Measures integrated and short-term loudness in LUFS along with true peak levels.");

  return name => typeof name === "string" ? entries.get(key(name)) ?? null : null;
})();
