import * as rt from "./realtime.js";
import * as live from "./live.js";
let graph;
import { $,s,on,emit,track,poll,round,key,versions,projectUrl,api,write,edit,notice,error,status,dialog,icon,esc,clamp } from "./model.js";

let ctx, source, analyser, startTime, startBeat, cutoff, cache, recording, clickBeat=-1;
let preparation=0, busy=false, playingLoop=false;
const beatSeconds=()=>60/s.doc.song.bpm;
function audio(){
  if(!ctx)ctx=new AudioContext();
  if(ctx.state==="suspended")ctx.resume();
  return ctx;
}
function tone(pitch, length=.15, velocity=.12){
  const a=audio(),osc=a.createOscillator(),gain=a.createGain();
  osc.frequency.value=440*2**((pitch-69)/12);
  gain.gain.setValueAtTime(velocity,a.currentTime);
  gain.gain.exponentialRampToValueAtTime(.0001,a.currentTime+length);
  osc.connect(gain).connect(a.destination);osc.start();osc.stop(a.currentTime+length+.01);
}
function updateClock(){
  if(!s.doc)return;
  const ms=Math.round(s.beat*beatSeconds()*1000);
  const bar=s.doc.song.beats_per_bar;
  const pad=(n,count=2)=>String(n).padStart(count,"0");
  $("stClock").textContent=Math.floor(ms/60000)+":"+pad(Math.floor(ms/1000)%60)+"."+pad(ms%1000,3);
  $("stTime").textContent=pad(1+Math.floor(s.beat/bar),3)+"."+(1+Math.floor(s.beat%bar))+"."+pad(Math.floor(s.beat%1*100));
  emit("time");
}
function meter(level){
  const g=$("stMeterBars").getContext("2d");
  const samples=new Float32Array(256);
  if(s.playing&&analyser)analyser.getFloatTimeDomainData(samples);
  let peak=0;for(const n of samples)peak=Math.max(peak,Math.abs(n));
  const db=level??(peak?20*Math.log10(peak):-Infinity);
  $("stPeak").textContent=db<-80?"– dB":db.toFixed(1)+" dB";
  for(let i=0;i<37;i++){
    g.fillStyle=i*1.25-46>db?"#313942":i<28?"#63e4bf":i<34?"#edbc69":"#ff777e";
    g.fillRect(i*4,0,3,14);
  }
}
function tick(){
  if(!s.playing&&!s.recording)return;
  const {loop_start:a,loop_end:b}=s.doc.song;
  s.beat=startBeat+Math.max(0,ctx.currentTime-startTime)/beatSeconds();
  if(playingLoop&&s.beat>=b)s.beat=a+(s.beat-b)%(b-a);
  if(!(rt.ready()&&s.playing)&&$("stClick").getAttribute("aria-pressed")==="true"&&Math.floor(s.beat)!==clickBeat){
    clickBeat=Math.floor(s.beat);tone(clickBeat%s.doc.song.beats_per_bar===0?92:85,.05,.1);
  }
  if(!rt.active())meter();
  updateClock();
  if(s.recording&&(ctx.currentTime-startTime>600||s.beat>=16383)) {finishRecording();return;}
  if(!s.recording&&!playingLoop&&s.beat>=cutoff){pause();return;}
  raf=requestAnimationFrame(tick);
}
let raf;
function pause(){
  preparation++;
  rt.send("pause");
  s.playing=false;s.pending=false;
  if(graph){graph.stop();graph=null;}
  if(source){source.onended=null;source.stop();source.disconnect();source=null;}
  if(analyser){analyser.disconnect();analyser=null;}
  if(!s.recording)cancelAnimationFrame(raf);
  $("stPlay").innerHTML=icon("s-play");$("stPlay").setAttribute("aria-label","Play");
  if(!s.recording)status();
  meter();
}
function stop(){
  if(s.recording){finishRecording();return;}
  if(rt.ready())rt.send("stop");else pause();
  s.beat=s.loop?s.doc.song.loop_start:0;updateClock();
}
function seek(beat){
  if(!s.doc||s.recording)return;
  const resume=s.playing;
  if(!rt.active())pause();
  s.beat=clamp(beat,0,16384);updateClock();
  if(rt.active())rt.send("seek",{beat:s.beat});
  else if(resume)play();
  const box=$("stTimeline"),x=s.beat*+$("stZoom").value;
  if(x<box.scrollLeft||x>box.scrollLeft+box.clientWidth)box.scrollLeft=Math.max(0,x-32);
}
async function bounce(opts={},fresh=false){
  const doc=s.doc;
  const tag=versions(doc)+":"+s.configRevision+JSON.stringify(opts);
  if(!fresh&&cache?.tag===tag)return cache;
  if(busy)throw new Error("The previous mix is still rendering.");
  busy=true;
  try{
    const res=await api(projectUrl()+"/render",{revision:doc.revision,...opts},true);
    const metrics=JSON.parse(res.headers.get("X-Audio-Metrics"));
    const blob=await res.blob();
    if(versions(s.doc)!==versions(doc))throw new Error("Project changed while rendering. Play the new version.");
    s.peaks=metrics.track_peak_dbfs;
    emit("peaks");
    if(metrics.warnings.length)notice(metrics.warnings.join(" "),true);
    cache={tag,blob,metrics};return cache;
  } finally{busy=false;}
}
async function play(){
  if(!s.doc||s.recording||s.arming)return;
  if(s.playing||s.pending){pause();return;}
  if(rt.active()){
    if(!rt.ready()){
      rt.resumeAudio();
      s.pending=true;
      $("stPlay").innerHTML=icon("s-pause");
      $("stPlay").setAttribute("aria-label","Cancel playback");
      status("Play when ready…");
      return;
    }
    rt.send("play",{beat:s.beat,loop:s.loop});
    s.pending=true;return;
  }
  const serial=++preparation;
  const a=audio(),song=s.doc.song;
  s.pending=true;status("Preparing mix…");notice();
  try{
    playingLoop=s.loop;
    const start=s.loop?song.loop_start:0;
    const range=s.loop?{start,end:song.loop_end,tail_seconds:0}:{};
    const bank=s.live?await live.prepare(a,range,()=>serial!==preparation):null;
    if(serial!==preparation)return;
    const mix=bank?null:await bounce(range);
    if(serial!==preparation)return;
    if(mix&&!mix.buffer)mix.buffer=await a.decodeAudioData(await mix.blob.arrayBuffer());
    if(serial!==preparation)return;
    analyser=a.createAnalyser();analyser.fftSize=256;analyser.connect(a.destination);
    cutoff=start+(bank||mix.buffer).duration/beatSeconds();
    if(s.beat<start||s.beat>=cutoff-.001)s.beat=start;
    startBeat=s.beat;startTime=a.currentTime+.015;clickBeat=-1;
    const offset=(s.beat-start)*beatSeconds();
    if(bank)graph=live.connect(a,analyser,bank,startTime,offset,s.loop);
    else {
      source=a.createBufferSource();source.buffer=mix.buffer;
      source.connect(analyser);source.loop=s.loop;
      source.onended=()=>{if(serial===preparation)pause();};
      source.start(startTime,offset);
    }
    s.playing=true;s.pending=false;
    $("stPlay").innerHTML=icon("s-pause");$("stPlay").setAttribute("aria-label","Pause");
    status(bank?"Live mix · "+bank.buffers.size+" channels":"Playing · "+mix.metrics.duration_seconds.toFixed(2)+" s");tick();
  }catch(e){if(serial===preparation){pause();error(e);}}
}
function download(blob, name){
  const link=document.createElement("a");
  link.href=URL.createObjectURL(blob);link.download=name;link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),30000);
}
async function exportProject(){
  const result=await dialog("Export arrangement",`<label>Format<select name="format">
    <option value="mix">Full mix · WAV</option><option value="range">Loop range · WAV</option>
    ${track()?`<option value="stem">Stem · ${esc(track().name)}</option>`:""}
    <option value="midi">All MIDI tracks · MID</option></select></label>
    <p>The stem uses the selected track even when muted. Loop exports end at the loop boundary. Other WAV exports include the host’s audio tail.</p>`,"Export");
  if(!result)return;
  const doc=s.doc,song=doc.song;
  const safe=n=>n.replace(/[^a-zA-Z0-9_-]+/g,"_");
  const name=safe(song.name);
  status("Exporting…");notice();
  try{
    if(result.format==="midi"){
      download(await (await api(projectUrl()+"/midi",undefined,true)).blob(),name+".mid");status("MIDI exported");return;
    }
    const options=result.format==="range"?{start:song.loop_start,end:song.loop_end,tail_seconds:0}:result.format==="stem"?{track:s.tid}:{};
    const {blob,metrics}=await bounce(options,true);
    download(blob,name+"-"+(options.track?safe(track().name):result.format)+".wav");
    status(`Exported · ${metrics.duration_seconds.toFixed(2)} s · Peak ${metrics.peak_dbfs??"−∞"} dBFS`);
  }catch(e){status();error(e);}
}

// Other browser-supported sources, including microphone captures, become bounded PCM16 WAV.
async function pcm(file){
  const buffer=await audio().decodeAudioData(await file.arrayBuffer());
  const channels=Math.min(2,buffer.numberOfChannels);
  const len=buffer.length*channels*2;
  if(len+44>128*1024**2)throw new Error("Decoded audio is larger than 128 MiB.");
  const bytes=new ArrayBuffer(44+len), v=new DataView(bytes);
  function tag(at,str){for(let i=0;i<str.length;i++)v.setUint8(at+i,str.charCodeAt(i));}
  const u32=(at,n)=>v.setUint32(at,n,true),u16=(at,n)=>v.setUint16(at,n,true);
  tag(0,"RIFF");u32(4,36+len);tag(8,"WAVEfmt ");u32(16,16);u16(20,1);u16(22,channels);
  u32(24,buffer.sampleRate);u32(28,buffer.sampleRate*channels*2);u16(32,channels*2);u16(34,16);tag(36,"data");u32(40,len);
  for(let ch=0;ch<channels;ch++){
    const data=buffer.getChannelData(ch);
    for(let i=0;i<data.length;i++)v.setInt16(44+(i*channels+ch)*2,clamp(Math.round(data[i]*32768),-32768,32767),true);
  }
  return new Blob([bytes],{type:"audio/wav"});
}
async function upload(file,at=s.beat,target=track(),expected=versions(s.doc)){
  if(!file||!s.doc)return;
  const midi=/\.midi?$/i.test(file.name);
  const title=file.name.replace(/\.[^.]+$/,"").slice(0,90)||"Audio";
  const headers={"X-Revision":String(s.doc.revision),"X-Start-Beat":String(round(at)),
    "Content-Type":midi?"audio/midi":"audio/wav","X-Clip-Name":encodeURIComponent(title)};
  const original=s.doc.song.tracks.length;
  if(!midi&&target?.instrument==="audio")headers["X-Track-Id"]=target.id;
  status("Importing…");
  try{
    if(file.size>128*1024**2)throw new Error("Select a file smaller than 128 MiB.");
    const wav=/\.wav$/i.test(file.name)&&new DataView(await file.slice(0,24).arrayBuffer()).getUint16(20,true)===1;
    const blob=midi||wav?file:await pcm(file);
    if(expected!==versions(s.doc))throw new Error("Project changed. Import the file again.");
    const result=await write(projectUrl()+(midi?"/midi":"/audio"),blob,doc=>{
      const t=doc.song.tracks.find(t=>t.id===headers["X-Track-Id"])||doc.song.tracks[original];
      return {tid:t.id,cid:t.clips.at(-1).id};
    },headers,expected);
    if(!result&&file.name==="Take.webm")download(blob,"unsaved-take.wav");
    $("stFit").click();
  }catch(e){if(file.name==="Take.webm")download(file,"unsaved-take.webm");error(e);}
  finally{status();}
}
const keyboard="awsedftgyhujkolp";
function inputNote(pitch,down,velocity=98){
  if(!recording?.held)return;
  const r=recording,at=(ctx.currentTime-startTime)/beatSeconds();
  if(down){
    if(!r.held.has(pitch)){
      r.held.set(pitch,{start:at,pitch,velocity});
      if(rt.ready()&&r.track&&r.track.instrument!=="audio")rt.midi(r.track,9,pitch,velocity);
      else tone(pitch);
    }
  } else if(r.held.has(pitch)){
    rt.midi(r.track,8,pitch);
    const note=r.held.get(pitch);
    r.notes.push({...note,length:Math.max(.03,at-note.start)});
    r.held.delete(pitch);
  }
}
async function record(){
  if(s.arming||s.writing||(rt.active()&&!rt.ready()))return;
  if(s.recording){finishRecording();return;}
  pause();
  const f=await dialog("Record a take",`<label>Input<select name="input"><option value="mic">Microphone</option>
    <option value="keyboard">Computer keyboard</option><option value="midi">MIDI input</option></select></label>
    <label class="st-monitor"><input type="checkbox" name="backing" value="yes" ${s.doc.end>s.beat?"checked":""}>Play existing tracks during recording</label>
    <p>Use headphones for overdubs. Recording starts at the playhead on a compatible selected track or a new track. Play C4 to E5 with A W S E D F T G Y H U J K O L P. Press Stop to save.</p>
    <p>${s.doc.shared?"Invited agents can access takes in this shared project.":"This project is private."}</p>`,"Record");
  if(!f)return;
  const r={at:s.beat,track:track(),expected:versions(s.doc)};
  const serial=++preparation;
  s.arming=true;
  $("stProjectBar").inert=true;
  try{
    audio();notice();
    let backing;
    if(!rt.active()&&f.backing&&s.doc.end>r.at) {
      status("Preparing backing track…");
      const mix=await bounce({});
      backing=mix.buffer??=await ctx.decodeAudioData(await mix.blob.arrayBuffer());
    }
    if(serial!==preparation)return;
    if(f.input==="mic"){
      r.stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:false,noiseSuppression:false,autoGainControl:false}});
      r.mic=new MediaRecorder(r.stream);r.parts=[];
      r.mic.ondataavailable=e=>{if(e.data.size)r.parts.push(e.data);};
      r.mic.onstop=async()=>{
        const take=new File(r.parts,"Take.webm",{type:r.mic.mimeType});
        await upload(take,r.at,r.track,r.expected);
      };

    }else{
      r.notes=[];r.events=[];r.held=new Map();
      if(f.input==="midi"){
        if(!navigator.requestMIDIAccess)throw new Error("Web MIDI is unavailable in this browser.");
        const midi=await navigator.requestMIDIAccess();
        r.inputs=[...midi.inputs.values()];
        if(!r.inputs.length)throw new Error("Connect a MIDI input first.");
        for(const input of r.inputs)input.onmidimessage=({data:[cmd,pitch,vel]})=>{
          if(recording!==r)return;
          const kind=cmd>>4;
          if(kind===8 || kind===9)inputNote(pitch,kind===9&&vel>0,vel);
          else if([11,13,14].includes(kind)){
            rt.midi(r.track,kind,pitch,vel);
            const start=(ctx.currentTime-startTime)/beatSeconds();
            if(kind===11)r.events.push({start,type:"cc",control:pitch,value:vel});
            if(kind===13)r.events.push({start,type:"pressure",value:pitch});
            if(kind===14)r.events.push({start,type:"bend",value:pitch+128*vel-8192});
          }
        };
      }
    }
    if(serial!==preparation||r.expected!==versions(s.doc)||$("studioView").hidden)throw new Error("Recording cancelled. Start the take again.");
    recording=r;s.recording=true;startBeat=r.at;startTime=ctx.currentTime;playingLoop=false;clickBeat=-1;
    if(rt.ready()&&f.backing&&s.doc.end>r.at) {
      rt.send("play",{beat:r.at,loop:false});s.playing=true;
    } else if(backing) {
      source=ctx.createBufferSource();source.buffer=backing;
      analyser=ctx.createAnalyser();analyser.fftSize=256;
      source.connect(analyser).connect(ctx.destination);
      source.start(startTime,r.at*beatSeconds());s.playing=true;
    }
    if(r.mic)r.mic.start(500);
    $("stRec").classList.add("recording");status("Recording · Stop to save");tick();
  }catch(e){
    r.stream?.getTracks().forEach(t=>t.stop());
    if(r.inputs)for(const input of r.inputs)input.onmidimessage=null;
    recording=null;s.recording=false;pause();error(e);
  }finally{
    s.arming=false;
    $("stProjectBar").inert=s.recording;
  }
}
async function finishRecording(){
  const r=recording;
  if(!r)return;
  if(r.held)for(const pitch of r.held.keys())inputNote(pitch,false);
  if(r.inputs)for(const input of r.inputs)input.onmidimessage=null;
  s.recording=false; recording=null; pause();$("stRec").classList.remove("recording");
  $("stProjectBar").inert=false;
  s.beat=r.at;rt.send("loop",{enabled:s.loop});rt.send("seek",{beat:r.at});updateClock();
  if(r.mic){r.mic.stop();r.stream.getTracks().forEach(t=>t.stop());return;}
  if(!r.notes.length){notice("No notes recorded.");return;}
  const end=r.notes.reduce((last,n)=>Math.max(last,n.start+n.length),.25);
  const length=Math.max(end,(r.events.at(-1)?.start??0)+.001);
  const c={id:key(),name:"Take",start:r.at,length,notes:r.notes,events:r.events};
  let result;
  if(r.track&&r.track.instrument!=="audio")result=await edit({op:"add_clip",track:r.track.id,values:c},{tid:r.track.id,cid:c.id});
  else {
    const id=key();
    result=await edit({op:"add_track",values:{id,name:"Keyboard",clips:[c]}},{tid:id,cid:c.id});
  }
  if(!result)download(new Blob([JSON.stringify(c)],{type:"application/json"}),"unsaved-take.json");
}
export function bindTransport(){
  bindFollow();
  rt.bindRealtime({
    pause,
    end(){
      if(s.recording)finishRecording();
      pause();s.peaks={};emit("peaks");
    },
    update(data){
      meter(data.peak);
      s.peaks=data.peaks;
      if(s.pane==="mix") {
        const strips=$("stMix").querySelectorAll(".st-strip small");
        s.doc.song.tracks.forEach((t,i)=>{
          const db=data.peaks[t.id];
          if(strips[i])strips[i].textContent=db==null?"– dBFS":db.toFixed(1)+" dBFS";
        });
      }
      if(s.recording)return;
      if(data.playing!==s.playing || s.pending) {
        const playing=data.playing;
        s.playing=playing;s.pending=false;
        $("stPlay").innerHTML=icon(playing?"s-pause":"s-play");
        $("stPlay").setAttribute("aria-label",playing?"Pause":"Play");
        status(playing?"Live preview · Playing":"Live preview · Ready");
      }
      if(s.beat!==data.beat){s.beat=data.beat;updateClock();}
    }
  });
  on("tone",pitch=>{
    if(rt.active())rt.send("preview",{track:s.tid,key:pitch,value:s.velocity});
    else tone(pitch);
  });
  on("seek",seek);
  on("configuration",()=>{
    // A render may have already picked up saved limits before the next poll.
    // Discard stale caches without canceling a single in-flight WAV. The host
    // checks the live device's own configuration revision independently.
    cache=null;
    live.reset();
    if(s.live)pause();
  });
  on("invalidate",doc=>{
    cache=null;
    if(rt.active()){
      live.reset();
      if(!doc || doc.id!==s.doc?.id)rt.disconnect();
      return;
    }
    if(live.reset(doc)&&graph)graph.update(doc.song);
    else pause();
  });
  on("fader",change=>graph?.update(s.doc.song,change));
  $("stLive").onclick=()=>{
    pause();s.live=!s.live;$("stLive").setAttribute("aria-pressed",s.live);
    notice(s.live?"Press Play to prepare channels. Adjust volume, pan, mute and solo while listening. Exports use the host master.":"");
  };
  on("document",()=>{
    if(!s.doc)return;
    $("stLoop").setAttribute("aria-pressed",s.loop);
    updateClock();
  });
  $("stLoop").onclick=()=>{
    if(!rt.active())pause();
    s.loop=!s.loop;rt.send("loop",{enabled:s.loop});$("stLoop").setAttribute("aria-pressed",s.loop);seek(s.loop?s.doc.song.loop_start:0);};
  $("stClick").onclick=e=>{
    const enabled=e.currentTarget.getAttribute("aria-pressed")!=="true";
    e.currentTarget.setAttribute("aria-pressed",enabled);rt.send("click",{enabled});
  };
  $("stPlay").onclick=play;$("stRewind").onclick=()=>seek(0);
  $("stStop").onclick=stop;$("stRec").onclick=record;
  $("stExport").onclick=exportProject;
  $("stImport").onclick=()=>$("stFiles").click();
  $("stFiles").onchange=e=>{upload(e.target.files[0]);e.target.value="";};
  $("stWorkspace").ondragover=e=>e.preventDefault();
  $("stWorkspace").ondrop=e=>{e.preventDefault();upload(e.dataTransfer.files[0]);};
  on("hide",()=>s.recording?finishRecording():pause());
  for (const type of ["keydown","keyup"])document.addEventListener(type,e=>{
    if(!s.recording||!recording?.held||e.repeat)return;
    const i=keyboard.indexOf(e.key.toLowerCase());
    if(i>=0&&!e.ctrlKey&&!e.metaKey){ e.preventDefault();inputNote(60+i,type==="keydown");}
  });
  meter();
}


// The renderer can request an audition only while the host is actively listening.
// Never accept remote commands to start a take, change a project or select a device.
function bindFollow() {
  let following="", checking=false;
  const toggle=$("stFollow");
  function off() {
    if(following)api(following+"/listen",{enabled:false}).catch(()=>{});
    following="";
    toggle.setAttribute("aria-pressed","false");
  }
  async function check() {
    const path=following;
    if(!path||checking||(rt.active()&&!rt.ready())||document.hidden||s.recording||s.arming||s.writing||s.drag||$("stDialog").open)return;
    checking=true;
    try {
      const {command}=await api(path+"/listen",{enabled:true,playing:s.playing,beat:Math.min(16384,s.beat),realtime:rt.performanceReport()});
      if(!command||following!==path||s.recording||s.arming||s.writing||document.hidden||$("studioView").hidden)return;
      if(command.revision!==s.doc.revision)await poll();
      if(command.revision!==s.doc?.revision||following!==path)return;
      if(command.action==="stop")stop();
      else if(command.action==="pause")pause();
      else if(command.action==="seek")seek(command.beat);
      else if(command.action==="play"){
        pause();
        if(command.beat!==null)seek(command.beat);
        play();
      }
    }catch(e){off();error(e);}
    finally{checking=false;}
  }
  toggle.onclick=()=>{
    if(following){off();notice();return;}
    if(!s.doc?.shared||s.recording)return;
    audio();
    rt.resumeAudio();
    following=projectUrl();toggle.setAttribute("aria-pressed","true");
    notice("Invited agents can control playback while this shared project is open. Click AI playback again to disconnect.");
    check();
  };
  on("document",({changed})=>{
    if(changed||!s.doc?.shared)off();
    toggle.hidden=!s.doc?.shared;
  });
  on("hide",off);
  document.addEventListener("visibilitychange",()=>{if(document.hidden)off();});
  setInterval(check,500);
}
