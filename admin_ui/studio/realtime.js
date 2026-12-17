// Transport and control data stay on the private listener. Audio synthesis is on the host.
import { $, s, api, dialog, emit, esc, error, notice, on, poll, status, track } from "./model.js";

let session, enabled=true;
const buffers=[64,128,256,512,1024];
const bufferSize=()=>buffers.find(n=>String(n)===localStorage.getItem("studio-frames"))??256;
export const active = () => !!session;
export const ready = () => !!session?.ready;
export const performanceReport = () => session?.counters;
export function instrumentState(t) {
  const alias=t.instrument.slice(4);
  if (!Object.hasOwn(s.instruments,alias)) return "missing";
  if (!session) return "idle";
  const info=session.tracks.get(t.id);
  return info?.alias===alias ? info.state : "queued";
}

export function resumeAudio() {
  const rt=session;
  if (rt?.ctx?.state==="suspended") rt.ctx.resume().catch(e=>{
    if (session===rt) disconnect(e.message);
  });
}

export function send(action, values = {}) {
  if (!ready()) return;
  if (action==="play" || action==="preview" || action==="midi") resumeAudio();
  session.stream.postMessage({action,...values});
}

export function midi(t, kind, key, value = 0) {
  if (t && t.instrument !== "audio") send("midi", {track:t.id, kind, key, value});
}

function showState() {
  const busy=active()&&!ready();
  $("stRealtime").setAttribute("aria-pressed", String(active()));
  $("stRealtime").setAttribute("aria-busy", String(busy));
  $("stLive").disabled = active();
  $("stPanic").hidden = !ready();
  $("stRec").disabled = busy;
  emit("instruments");
}

export function playbackStatus() {
  if (!session || s.recording) return;
  const tracks=[...session.tracks.values()];
  const loading=tracks.filter(t=>t.state==="loading");
  const unavailable=tracks.filter(t=>t.state==="failed"||t.state==="missing").length;
  const label=loading.length>1 ? "Loading "+loading.length+" instruments"
    : loading.length ? "Loading · "+loading[0].alias : "";
  const text=s.playing ? "Live preview · Playing" : label||unavailable ? "" : "Live preview · Ready";
  status([text,label,unavailable?unavailable+" unavailable":""].filter(Boolean).join(" · "));
}

export function disconnect(message="", limits=null) {
  const rt = session;
  if (!rt) return;
  session = null;
  rt.events.abort();
  if (rt.worklet) rt.worklet.disconnect();
  rt.ctx?.close().catch(()=>{});
  rt.stream?.terminate();
  showState();
  $("stPerformance").hidden = true;
  s.liveInstruments = Object.create(null);
  rt.end();
  emit("controls");
  if (message) notice(message, true, limits);
}

function listen(rt, keyboard, devices) {
  const held = new Map();
  const signal = rt.events.signal;
  const keys = "awsedftgyhujkolp";
  function note(id, pitch, velocity) {
    if (velocity) {
      if (held.has(id) || !track() || track().instrument==="audio") return;
      held.set(id,{t:track(),pitch});
      midi(track(), 9, pitch, velocity);
    } else if (held.has(id)) {
      const n = held.get(id);
      midi(n.t, 8, n.pitch);
      held.delete(id);
    }
  }
  rt.release = () => {
    for (const id of held.keys()) note(id,0,0);
  };
  if (keyboard) {
    document.addEventListener("keydown", e => {
      if ($("studioView").hidden || s.recording || s.arming || e.repeat || e.ctrlKey || e.metaKey || e.altKey ||
          $("stDialog").open || e.target.closest("input,select,textarea")) return;
      const i = keys.indexOf(e.key.toLowerCase());
      if (i < 0) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      note(e.code,60+i,s.velocity);
    }, {signal,capture:true});
    document.addEventListener("keyup", e => note(e.code,0,0),{signal});
  }
  for (const input of devices) {
    input.addEventListener("midimessage", ({data:[statusByte,key,value]}) => {
      if ($("studioView").hidden || s.recording || s.arming || $("stDialog").open) return;
      const kind = statusByte >> 4;
      if (kind===8 || kind===9) note(input.id+"/"+(statusByte&15)+"/"+key,key,kind===9?value:0);
      else if ([11,13,14].includes(kind)) midi(track(),kind,key,value);
    }, {signal});
    input.addEventListener("statechange", () => {
      if (input.state==="disconnected") { rt.release(); send("panic"); }
    }, {signal});
  }
  window.addEventListener("blur",rt.release,{signal});
}

function connected(rt, data) {
  rt.rate = data.rate;
  rt.frames = data.frames;
  rt.latency = data.latency;
  rt.queueMs = Math.ceil(1000*data.window*data.frames/data.rate);
  if (rt.ctx) {
    rt.worklet = new AudioWorkletNode(rt.ctx, "studio-output", {
      numberOfInputs:0, numberOfOutputs:1, outputChannelCount:[2], processorOptions:data
    });
    rt.stream.postMessage({port:rt.worklet.port}, [rt.worklet.port]);
    rt.worklet.onprocessorerror=()=>{if(session===rt)disconnect("Browser audio failed. Reconnect to resume.");};
    rt.worklet.connect(rt.ctx.destination);
  }
  rt.ready = true;
  showState();
  playbackStatus();
  send("loop", {enabled:s.loop});
  send("seek", {beat:s.beat});
  send("click", {enabled:$("stClick").getAttribute("aria-pressed")==="true"});
  if (s.pending) send("play",{beat:s.beat,loop:s.loop});
}

function report(rt, data) {
  // The worker continues loading and sending instrument events offscreen.
  if ($("studioView").hidden) return;
  if (s.doc?.revision < data.revision) poll();
  if (rt.reconciled!==data.revision && data.revision===s.doc.revision) {
    rt.reconciled=data.revision;
    // Retire instances removed by an edit only once the worker applied it.
    for (const [id,info] of rt.tracks) {
      if (!s.doc.song.tracks.some(t=>t.id===id && t.instrument==="vst:"+info.alias)) {
        rt.tracks.delete(id);
        playbackStatus();
      }
    }
  }
  const drops = data.underruns;
  rt.counters = {frames:rt.frames,revision:data.revision,late:data.late,dropouts:drops};
  const field = $("stPerformance");
  field.hidden = false;
  field.classList.toggle("warning", drops>0 || data.load>85);
  field.textContent = [rt.ctx?"Browser":"Device", rt.frames+" frames",
    data.load.toFixed(0)+"% DSP", data.late+" late", drops+" dropouts"].join(" · ");
  field.title = rt.rate+" Hz · "+(1000*rt.frames/rt.rate).toFixed(2)+" ms per block. "+
    (rt.ctx?"Browser playback queues up to "+rt.queueMs+" ms of audio.":"Reported device latency "+rt.latency+" ms. ")+
    " Late counts processing deadlines missed. Increase the buffer if you hear dropouts.";
  rt.update(data);
}

function streamProject(rt) {
  const {options}=rt, browser=options.output==="browser";
  const stream=rt.stream=new Worker("/studio-ui/stream.js");
  rt.revision=s.doc.revision;
  stream.onerror=()=>{if(session===rt)disconnect("Could not open the live audio connection.");};
  stream.onmessage=({data:event})=>{
    if (session!==rt || rt.stream!==stream) return;
    try {
      if (event.type==="ready") connected(rt,event);
      else if (event.type==="status") report(rt,event);
      else if (event.type==="instrument") {
        rt.tracks.set(event.track,event);
        if (event.state==="failed") {
          notice("Could not load "+event.alias+". This track is silent. Check the plugin and its license, then reconnect Live preview.",true);
        }
        playbackStatus();
        emit("instruments");
        if (track()?.id===event.track && event.state==="failed") emit("controls");
      } else if (event.type==="controls") {
        s.liveInstruments[event.alias]={loaded:true,parameters:event.parameters};
        if(track()?.instrument==="vst:"+event.alias) emit("controls");
      } else if (event.type==="error") {
        if (event.status===409 && !rt.ready) {
          // An edit landed between opening the project and the socket handshake.
          // Only retry against a newer document in this same session.
          stream.terminate();
          rt.stream=null;
          if (s.doc.revision!==rt.revision) streamProject(rt);
          else poll();
        } else disconnect(event.detail,event.limits);
      }
    } catch(e) { disconnect(e.message); }
  };
  stream.postMessage({
    token:sessionStorage.getItem("admin"),
    setup:{project:s.doc.id,revision:rt.revision,frames:+options.frames,
      output:browser?"browser":"host",device:browser?null:+options.output}
  });
  status("Preparing live instruments…");
}

async function connect(options, callbacks, refresh) {
  s.liveInstruments=Object.create(null);
  const rt=session={...callbacks,options,events:new AbortController(),tracks:new Map()};
  showState();
  emit("controls");
  status("Opening live preview…");
  try {
    // Claim Play immediately on returning to Studio, then use the fresh project
    // revision and sample rate before creating the browser audio context.
    if (refresh) await refresh;
    if (session!==rt) return;
    if (options.output==="browser") {
      s.limits ??= await api("/studio/instruments");
      if (session!==rt) return;
      rt.ctx = new AudioContext({sampleRate:s.limits.sample_rate,latencyHint:"interactive"});
      // Browsers may suspend audio until a gesture. Load the project regardless.
      resumeAudio();
      await rt.ctx.audioWorklet.addModule("/studio-ui/output.js");
    }
    let devices = [];
    if (options.midi) {
      if (!navigator.requestMIDIAccess) throw new Error("Web MIDI is unavailable.");
      const access = await navigator.requestMIDIAccess();
      devices = [...access.inputs.values()];
      if (!devices.length) throw new Error("No MIDI keyboard found. Connect one or uncheck MIDI input.");
    }
    if (session !== rt) return;
    listen(rt,options.keyboard,devices);
    streamProject(rt);
  } catch(e) { if(session===rt) disconnect(e.message); }
}

export function bindRealtime(callbacks) {
  function start(refresh) {
    if (!enabled || active() || !s.doc || $("studioView").hidden) return;
    if (s.live) $("stLive").click();
    connect({output:"browser",frames:bufferSize()},callbacks,refresh);
  }
  on("document",({changed})=>{
    if (changed) {
      enabled=true;
      start();
    } else if (session && session.stream===null && s.doc.revision!==session.revision) {
      streamProject(session);
    }
  });
  on("show",refresh=>{
    if (ready()) playbackStatus();
    else start(refresh);
  });
  $("stRealtime").onclick=()=>{
    if (s.recording || s.arming) return;
    enabled=!active();
    if (!enabled) {disconnect();return;}
    callbacks.pause();
    notice();
    start();
  };
  $("stAudioSettings").onclick=async()=>{
    if (s.recording || s.arming) return;
    const id=s.doc.id;
    try {
      const {devices} = await api("/studio/outputs");
      s.limits ??= await api("/studio/instruments");
      if (s.doc?.id!==id || $("studioView").hidden || $("stDialog").open) return;
      const current=session?.options;
      const rows=devices.map(d=>`<option value="${d.id}" ${String(d.id)===current?.output?"selected":""}>${esc(d.name)} · ${esc(d.api)}</option>`);
      const options=await dialog("Live preview settings",`
        <label>Output<select name="output"><option value="browser">Browser · Web Audio</option>${rows.join("")}</select></label>
        <label>Buffer<select name="frames">${buffers.map(n=>
          `<option value="${n}" ${n===bufferSize()?"selected":""}>${n} frames · ${(n*1000/s.limits.sample_rate).toFixed(2)} ms</option>`).join("")}</select></label>
        <label class="st-monitor"><input type="checkbox" name="keyboard" ${current?.keyboard?"checked":""}>Play with computer keys A through P</label>
        <label class="st-monitor"><input type="checkbox" name="midi" ${current?.midi?"checked":""}>Listen to connected MIDI keyboards</label>
        <p>Play the selected track or press Play for the whole song. Your host loads a separate instrument per track. ${devices.length?"Direct device output skips the browser queue.":"No stereo host devices found. Browser output adds a short queue."} Increase the buffer if you hear dropouts.</p>`,"Connect");
      if (!options || $("studioView").hidden || s.doc?.id!==id) return;
      if(active()) disconnect();
      else callbacks.pause();
      enabled=true;
      notice();
      if (s.live) $("stLive").click();
      localStorage.setItem("studio-frames",options.frames);
      await connect(options,callbacks);
    } catch(e) {error(e);}
  };
  $("stPanic").onclick=()=>{session?.release?.();send("panic");};
  // The live protocol addresses the master with gain_db and no track ID.
  on("fader",({id,gain_db,master_db,pan})=>send("mix",{track:id,gain_db:gain_db??master_db,pan}));
  // Navigation pauses the transport. Keep the project, device and VSTs open.
  on("hide",()=>session?.release?.());
  window.addEventListener("pagehide",()=>disconnect());
}
