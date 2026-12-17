// Transport and control data stay on the private listener. Audio synthesis is on the host.
import { $, s, api, dialog, emit, esc, error, notice, on, poll, status, track } from "./model.js";

let session;
export const active = () => !!session;
export const ready = () => !!session?.ready;
export const performanceReport = () => session?.counters;
export function send(action, values = {}) {
  if (!ready()) return;
  if (session.ws.readyState === WebSocket.OPEN) session.ws.send(JSON.stringify({action,...values}));
}

export function midi(t, kind, key, value = 0) {
  if (t && t.instrument !== "audio") send("midi", {track:t.id, kind, key, value});
}

function setButton(text, pressed) {
  $("stRealtime").setAttribute("aria-pressed", String(pressed));
  $("stRealtimeText").textContent = text;
  $("stLive").disabled = pressed;
  $("stPanic").hidden = !pressed;
}

export function disconnect(message="") {
  const rt = session;
  if (!rt) return;
  session = null;
  rt.events.abort();
  if (rt.worklet) rt.worklet.disconnect();
  rt.ctx?.close().catch(()=>{});
  if (rt.ws) {
    rt.ws.onclose = rt.ws.onerror = rt.ws.onmessage = null;
    rt.ws.close();
  }
  setButton("Real time", false);
  $("stPerformance").hidden = true;
  s.liveInstruments = {};
  rt.end();
  if(s.doc)emit("select",false);
  if (message) notice(message, true);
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
      if (s.recording || s.arming || e.repeat || e.ctrlKey || e.metaKey || e.altKey ||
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
      if (s.recording || s.arming || $("stDialog").open) return;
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
  if (rt.ctx) {
    rt.worklet = new AudioWorkletNode(rt.ctx, "studio-output", {
      numberOfInputs:0, numberOfOutputs:1, outputChannelCount:[2], processorOptions:data
    });
    rt.worklet.port.onmessage = ({data}) => {
      if (session !== rt) return;
      rt.underruns = data.underruns;
      send("consumed",{blocks:data.blocks});
    };
    rt.worklet.connect(rt.ctx.destination);
  }
  rt.ready = true;
  setButton("Real time",true);
  status("Real time · Ready");
  send("loop", {enabled:s.loop});
  send("seek", {beat:s.beat});
  send("click", {enabled:$("stClick").getAttribute("aria-pressed")==="true"});
}

function report(rt, data) {
  if (s.doc?.revision < data.revision) poll();
  const drops = data.underruns + rt.underruns;
  rt.counters = {frames:rt.frames,revision:data.revision,late:data.late,dropouts:drops};
  const field = $("stPerformance");
  field.hidden = false;
  field.classList.toggle("warning", drops>0 || data.load>85);
  field.textContent = [rt.ctx?"Browser":"Device", rt.frames+" frames",
    data.load.toFixed(0)+"% DSP", data.late+" late", drops+" dropouts"].join(" · ");
  field.title = rt.rate+" Hz · "+(1000*rt.frames/rt.rate).toFixed(2)+" ms per block. "+
    (rt.ctx?"Browser output adds a short playback queue.":"Reported device latency "+rt.latency+" ms. ")+
    " Late counts processing deadlines missed. Increase the buffer if you hear dropouts.";
  rt.update(data);
}

async function connect(options, callbacks) {
  const rt = session = {...callbacks, events:new AbortController(), underruns:0};
  setButton("Connecting…",true);
  status("Opening real-time audio…");
  try {
    const browser = options.output==="browser";
    if (browser) {
      rt.ctx = new AudioContext({sampleRate:s.limits.sample_rate,latencyHint:"interactive"});
      await rt.ctx.resume();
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
    const ws = rt.ws = new WebSocket("ws://"+location.host+"/api/studio/realtime");
    ws.binaryType="arraybuffer";
    ws.onopen=()=>{
      if (session !== rt) return;
      ws.send(sessionStorage.getItem("admin"));
      ws.send(JSON.stringify({project:s.doc.id,revision:s.doc.revision,frames:+options.frames,
        output:browser?"browser":"host",device:browser?null:+options.output}));
      status("Preparing live instruments…");
    };
    ws.onmessage=({data})=>{
      if (session !== rt) return;
      try {
        if (data instanceof ArrayBuffer) {
          rt.worklet.port.postMessage(data,[data]);
          return;
        }
        const event=JSON.parse(data);
        if (event.type==="ready") connected(rt,event);
        else if (event.type==="status") report(rt,event);
        else if (event.type==="controls") {
          s.liveInstruments ??= Object.create(null);
          s.liveInstruments[event.alias] = {loaded:true,parameters:event.parameters};
          if(track()?.instrument==="vst:"+event.alias) emit("select",false);
        }
        else if (event.type==="error") disconnect(event.detail);
      } catch(e) { disconnect(e.message); }
    };
    ws.onclose=()=>{ if(session===rt) disconnect("Real-time session ended. Reconnect to resume."); };
  } catch(e) { if(session===rt) disconnect(e.message); }
}

export function bindRealtime(callbacks) {
  $("stRealtime").onclick=async()=>{
    if (active()) {disconnect();return;}
    if (s.recording || s.arming || s.writing) return;
    const id=s.doc.id;
    try {
      const {devices,default:preferred} = await api("/studio/outputs");
      s.limits ??= await api("/studio/instruments");
      if (s.doc?.id!==id || $("studioView").hidden || $("stDialog").open) return;
      const rows=devices.map(d=>`<option value="${d.id}" ${d.id===preferred?"selected":""}>${esc(d.name)} · ${esc(d.api)}</option>`);
      const options=await dialog("Real-time audio",`
        <label>Output<select name="output"><option value="browser">Browser · Web Audio</option>${rows.join("")}</select></label>
        <label>Buffer<select name="frames">${[64,128,256,512,1024].map(n=>
          `<option value="${n}" ${n===Number(localStorage.getItem("studio-frames")||256)?"selected":""}>${n} frames · ${(n*1000/s.limits.sample_rate).toFixed(2)} ms</option>`).join("")}</select></label>
        <label class="st-monitor"><input type="checkbox" name="keyboard" checked>Play with computer keys A through P</label>
        <label class="st-monitor"><input type="checkbox" name="midi">Listen to connected MIDI keyboards</label>
        <p>Play the selected track or press Play for the whole song. Your host loads a separate instrument per track. ${devices.length?"Direct device output skips the browser queue.":"No stereo host devices found. Browser output adds a short queue."} Increase the buffer if you hear dropouts.</p>`,"Connect");
      if (!options || $("studioView").hidden || s.doc?.id!==id) return;
      callbacks.pause();
      notice();
      if (s.live) $("stLive").click();
      localStorage.setItem("studio-frames",options.frames);
      await connect(options,callbacks);
    } catch(e) {error(e);}
  };
  $("stPanic").onclick=()=>{session?.release?.();send("panic");};
  on("fader",({id,...values})=>send("mix",{track:id,...values}));
  on("hide",()=>disconnect());
  window.addEventListener("pagehide",()=>disconnect());
}
