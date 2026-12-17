"use strict";

(() => {
  const el = key => $("#sound" + key);
  const source = el("Source"), alias = el("Alias"), description = el("Description");
  const note = el("Note"), velocity = el("Velocity"), label = el("Label");
  const pitch = n => ["C","C♯","D","D♯","E","F","F♯","G","G♯","A","A♯","B"][n % 12] + (Math.floor(n / 12) - 1);
  let data, original, draft, timer, audio, playing, preview = 0;
  let busy = false, dirty = false, notes = new Map();

  function tell(message = "", error = false) {
    el("Message").textContent = message;
    el("Message").classList.toggle("error", error);
  }

  function drawList() {
    const query = el("Search").value.trim().toLowerCase();
    const all = Object.entries(data.sounds);
    el("Count").textContent = all.length;
    const buttons = [];
    for (const [id, sound] of all.sort(([a],[b])=>a.localeCompare(b))) {
      const plugin = data.sources[sound.source] || sound.source;
      if (![id, plugin, sound.source, sound.description, ...sound.articulations.map(a=>a.name)]
          .join(" ").toLowerCase().includes(query)) continue;
      const row = node("button"), text = node("span");
      const status = sound.enabled ? plugin : "Disabled · " + plugin;
      text.append(node("strong", id), node("small", status + " · " + sound.articulations.length + " mapped"));
      row.append(pluginTile({displayKind:"instrument", info:pluginInfo(plugin)}), text);
      row.setAttribute("aria-pressed", original === id);
      row.title = sound.description;
      row.disabled = busy || !!draft;
      row.onclick = () => { if (canLeave()) edit(id); };
      buttons.push(row);
    }
    el("List").replaceChildren(...(buttons.length ? buttons : [node("p", all.length
      ? "No matching sounds." : "Choose an enabled VST and open its editor to save your first sound.")]));
  }

  function canLeave() {
    return !dirty || confirm("Discard your unsaved instrument changes?");
  }

  function stop() {
    preview++;
    playing?.stop();
    playing = null;
  }

  function copyName(base) {
    for (let n = 2; ; n++) {
      const suffix = "-" + n;
      const name = base.slice(0, 48 - suffix.length) + suffix;
      if (!Object.hasOwn(data.sources, name) && !Object.hasOwn(data.sounds, name)) return name;
    }
  }

  function edit(id = null) {
    stop();
    original = id;
    dirty = false;
    tell();
    const target = draft?.target;
    const key = target?.alias ?? id;
    const item = key && Object.hasOwn(data.sounds, key) ? data.sounds[key] : null;
    const selected = draft?.source ?? item?.source;
    source.replaceChildren(...Object.entries(data.sources).map(([key, name]) => new Option(name + " · " + key, key)));
    if (selected && !Object.hasOwn(data.sources, selected)) source.add(new Option(selected + " · Disabled", selected));
    if (selected) source.value = selected;
    if (!source.length) source.add(new Option("Enable an instrument first", ""));
    alias.value = target ? copyName(target.alias) : id || "";
    description.value = item?.description || "";
    notes = new Map((item?.articulations || []).map(a => [a.note, a.name]));
    el("Heading").textContent = target ? "Edit track instrument" : item ? "Edit instrument" : "New instrument";
    choose(notes.keys().next().value ?? 60);
    update();
  }

  // Steps describe real host milestones. Sample-library completion is only
  // visible inside the plugin, and the stages can take very different times.
  const stages = {
    starting:[0,"Starting the editor process…"],
    checking:[0,"Checking the VST installation…"],
    plugin:[1,"Loading the VST…"],
    preset:[2,"Loading the preset…"],
    reading:[2,"Reading the saved sound…"],
    restoring:[2,"Restoring the saved sound…"],
    defaults:[2,"Applying default controls…"],
    audio:[2,"Preparing audio…"],
    controls:[2,"Applying track controls…"],
    window:[3,"Opening the native window…"],
    open:[3,"Choose a sound and wait for samples to finish loading in the plugin. Close the window to capture it."],
    capture:[3,"Capturing the edited sound…"],
  };

  function progress(current, fallback="") {
    const state=current?.status;
    const [step,message]=stages[current?.stage] || stages.starting;
    const opening=state==="opening", capturing=state==="capturing";
    const text=({
      opening:message, open:message, capturing:message,
      ready:current?.recovered ? "The editor failed. Your previous draft is intact. Reopen it or save it as is."
        : "Draft captured. Play a note or reopen the editor to keep adjusting it.",
      failed:"No usable state was captured. Discard this draft and check the plugin and its license."
    })[state] || fallback;
    const field=el("Status"), timer=el("Timer"), steps=el("Steps");
    field.dataset.state=state || "";
    if (text!==field.textContent) field.textContent=text;
    timer.hidden=!opening&&!capturing;
    if (!timer.hidden) {
      const elapsed=capturing ? current.stage_seconds : current.elapsed_seconds;
      timer.textContent=Math.floor(elapsed)+"s elapsed";
      timer.title=Math.floor(current.stage_seconds)+"s in this step";
    }
    steps.hidden=!opening;
    if (opening) [...steps.children].forEach((item,i)=>{
      item.classList.toggle("done",i<step);
      if (i===step) item.setAttribute("aria-current","step");
      else item.removeAttribute("aria-current");
    });
  }

  async function launch(endpoint, body) {
    progress({status:"opening",stage:"starting",elapsed_seconds:0,stage_seconds:0});
    return request("presets/"+endpoint, body);
  }

  function update() {
    const available = Object.hasOwn(data.sources, source.value);
    const state = draft?.status;
    const target = draft?.target;
    el("Target").hidden = !target;
    el("Target").textContent = target ? "Save a new sound for “" + target.name + "”. Other tracks will keep " + target.alias + "." : "";
    el("Save").lastElementChild.textContent = target ? "Save & use on track" : "Save instrument";
    source.disabled = busy || !!original || !!draft || !available;
    el("Route").textContent = alias.value ? "vst:" + alias.value : "";
    progress(draft, !available ? "Enable the source in Plugin library to open or audition it."
      : original ? "Open the saved sound to change its patch. You can also edit its labels here."
      : "Load a preset in the native window, then close it to capture the sound.");
    el("Open").lastElementChild.textContent = state === "ready" || original ? "Reopen VST editor" : "Open VST editor";
    el("Open").disabled = !available || (!!draft && state !== "ready") || busy;
    el("Discard").hidden = !draft;
    el("Discard").disabled = busy;
    el("Delete").hidden = !original;
    for (const key of ["Delete", "Reset", "New"]) el(key).disabled = busy || !!draft;
    el("Reload").disabled = busy;
    el("Save").disabled = busy || (draft ? state !== "ready" || !available : !original);
    el("Play").disabled = busy || !available || (draft ? state !== "ready" : !original);
    drawList();
  }

  function choose(n) {
    note.value = n;
    label.value = notes.get(n) || "";
    const start = Math.floor(n / 12) * 12;
    el("Lower").disabled = !start;
    el("Higher").disabled = start >= 120;
    el("Range").textContent = start + " – " + Math.min(start+11,127);
    el("Map").textContent = notes.has(n) ? "Update note" : "Map note";
    el("Keys").replaceChildren();
    for (let i = start; i < Math.min(start+12,128); ++i) {
      const name = pitch(i);
      const key = node("button", name, name.includes("♯") ? "sharp" : "");
      key.append(node("small", i));
      key.setAttribute("aria-pressed", n === i);
      key.title = notes.get(i) || "MIDI " + i;
      key.classList.toggle("mapped", notes.has(i));
      key.onclick = () => { choose(i); play(); };
      el("Keys").append(key);
    }
    el("Mappings").replaceChildren();
    for (const [key, title] of [...notes].sort(([a],[b])=>a-b)) {
      const row = node("div"), sound = node("button", key + " · " + title), remove = node("button", "×");
      sound.onclick = () => { choose(key); play(); };
      remove.setAttribute("aria-label", "Remove mapping for " + key);
      remove.onclick = () => { notes.delete(key); dirty = true; choose(key); };
      row.append(sound, remove);
      el("Mappings").append(row);
    }
  }

  async function play() {
    if (el("Play").disabled || !note.reportValidity() || !velocity.reportValidity()) return;
    stop();
    const id = preview, n = +note.value;
    try {
      audio ??= new AudioContext();
      await audio.resume();
      tell("Auditioning " + pitch(n) + "…");
      const bytes = await request("presets/audition", {
        alias: draft ? source.value : original, note:n, velocity:+velocity.value, draft:draft?.id
      });
      const buffer = await audio.decodeAudioData(bytes);
      if (id !== preview) return;
      playing = audio.createBufferSource();
      playing.buffer = buffer;
      playing.connect(audio.destination);
      playing.start();
      tell("Played " + pitch(n) + " · MIDI " + n);
    } catch (e) { if (id === preview) tell(e.message, true); }
  }

  function watch() {
    clearTimeout(timer);
    if (!["opening","open","capturing"].includes(draft?.status)) return;
    const id = draft.id;
    timer = setTimeout(async () => {
      try {
        const result = await request("presets/draft");
        if (draft?.id !== id) return;
        if (result?.id !== id) { tell("The draft changed. Reload the library.", true); return; }
        const previous=draft.status;
        draft=result;
        if (draft.status===previous) progress(draft);
        else update();
      } catch(e) { tell(e.message, true); }
      watch();
    }, draft.status==="open" ? 650 : 350);
  }

  async function action(fn) {
    if (busy) return;
    busy = true;
    tell();
    if (data) update();
    try { await fn(); }
    catch (e) { tell(e.message, true); }
    finally { busy = false; if (data) update(); }
  }

  function load() {
    return action(async () => {
      alias.disabled = description.disabled = true;
      try { data = await request("presets"); }
      finally { alias.disabled = description.disabled = false; }
      draft = data.draft;
      edit(draft ? draft.original : (Object.hasOwn(data.sounds, original) ? original : null));
      watch();
    });
  }

  el("New").onclick = () => { if (canLeave()) { edit(); alias.focus(); } };
  el("Reload").onclick = () => { if (canLeave()) load(); };
  el("Reset").onclick = () => edit(original);
  el("Search").oninput = drawList;
  alias.oninput = description.oninput = () => {
    dirty = true;
    el("Route").textContent = alias.value ? "vst:" + alias.value : "";
  };
  source.onchange = () => { dirty = true; update(); };
  el("Play").onclick = play;
  el("Lower").onclick = () => choose(Math.max(0, +note.value-12));
  el("Higher").onclick = () => choose(Math.min(127, +note.value+12));
  note.onchange = () => { if (note.reportValidity()) choose(+note.value); };
  el("Map").onclick = () => {
    if (!note.reportValidity()) return;
    if (!label.value.trim()) { label.focus(); tell("Name this note before mapping it.", true); return; }
    dirty = true;
    notes.set(+note.value,label.value.trim());
    choose(+note.value);
    tell();
  };
  label.onkeydown = e => { if (e.key === "Enter") el("Map").click(); };

  el("Open").onclick = () => action(async () => {
    stop();
    draft = draft ? await launch("reopen", {draft:draft.id})
      : await launch("open", {revision:data.revision, source:source.value, original});
    watch();
  });
  document.addEventListener("studio-edit-vst", event => action(async () => {
    if (draft || dirty) {
      $("#toPresets").click();
      tell("Finish the current sound or discard your edits before opening a track.", true);
      return;
    }
    $("#toPresets").click();
    data = await request("presets");
    draft = data.draft;
    if (!draft) {
      edit();
      draft = await launch("track", event.detail);
    }
    edit(draft.original);
    if (data.draft) tell("An editor draft is already open. Save or discard it first.", true);
    watch();
  }));
  el("Discard").onclick = () => action(async () => {
    if (draft.status !== "failed" && !confirm("Discard this capture and close its native editor?")) return;
    stop();
    const target = draft.target;
    data = await request("presets/discard", {draft:draft.id});
    draft = null;
    if (target) {
      edit(null);
      $("#toStudio").click();
      return;
    }
    if (source.value && !Object.hasOwn(data.sources,source.value)) edit();
    tell("Draft discarded.");
  });
  el("Save").onclick = () => action(async () => {
    if (!alias.reportValidity()) return;
    const id = alias.value;
    const target = draft?.target;
    if (original && original !== id && !confirm("Rename " + original + "? Existing tracks will still refer to the old alias.")) return;
    const articulations = [...notes].sort(([a],[b])=>a-b).map(([note,name])=>({note,name}));
    data = await request("presets/save", {alias:id, source:source.value, original, draft:draft?.id,
      revision:data.revision, description:description.value.trim(), articulations});
    draft = null;
    edit(id);
    tell("Saved vst:" + id + ". Choose it under Sound in Studio.");
    poll();
    if (target) {
      try {
        // The snapshot includes the track's previous controls. Clear those overrides
        // so the newly captured control values take effect, with one undoable edit.
        await request("studio/projects/" + target.project + "/edit", {
          revision:target.revision, operations:[{op:"set_track", track:target.track,
            values:{instrument:"vst:" + id, parameters:{}}}]
        });
        $("#toStudio").click();
      } catch(e) {
        tell("Saved vst:" + id + ". The track was not updated. " + e.message + " Choose the saved sound in Studio.", true);
      }
    }
  });
  el("Delete").onclick = () => action(async () => {
    if (!confirm("Delete " + original + "? Tracks using this alias will need another sound. The source VST will stay installed.")) return;
    data = await request("presets/delete", {alias:original, revision:data.revision});
    edit();
    tell("Instrument deleted.");
    poll();
  });
  document.addEventListener("host-view", event => {
    if (event.detail !== "toPresets") { stop(); return; }
    if (!dirty && !draft) load();
  });
})();
