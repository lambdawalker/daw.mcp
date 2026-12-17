import { $, s, on, emit, api, esc, icon, track, clip, setTrack, setClip, setSong, select, edit, key, grid, round, error, dialog, notice } from "./model.js";
import {timeline,piano} from "./timeline.js";
import {active, ready, instrumentState} from "./realtime.js";
import {bindValue} from "./values.js";

const voices={keys:"Electric keys",bass:"Round bass",pad:"Warm pad",pluck:"Glass pluck",drums:"Drum kit",audio:"Audio"};
const voiceName=id=>voices[id]||id.slice(4);
const vstStates={
  queued:["clock","Queued for live preview"],
  loading:["","Loading VST"],
  ready:["check","VST ready for live preview"],
  missing:["warning","VST unavailable. Enable it in Plugin library."],
  failed:["warning","VST failed to load. Reconnect Live preview to retry."],
  idle:["","Live preview off"],
};
function badge(t) {
  if (!t.instrument.startsWith("vst:")) return "";
  return `<span class="st-vst" role="img" data-track="${esc(t.id)}"></span>`;
}
function editorButton(t, label="") {
  const alias=t.instrument.slice(4);
  if(!t.instrument.startsWith("vst:") || !Object.hasOwn(s.instruments,alias)) return "";
  const title=esc("Edit VST · "+t.name+" · "+alias);
  return `<button class="st-edit-vst" title="${title}" aria-label="${title}">${icon("s-pen")}${label?"<span>"+esc(label)+"</span>":""}</button>`;
}
function editVst(t) {
  if (s.writing || s.recording || s.arming) return;
  if (t!==track()) select(t.id,t.clips[0]?.id);
  emit("edit-vst",{project:s.doc.id,revision:s.doc.revision,track:t.id});
}
function updateBadges(box=$("studioView")) {
  if (!s.doc) return;
  const tracks=new Map(s.doc.song.tracks.map(t=>[t.id,t]));
  for (const el of box.querySelectorAll(".st-vst")) {
    const t=tracks.get(el.dataset.track);
    if (!t || !t.instrument.startsWith("vst:")) continue;
    const state=instrumentState(t);
    if (el.dataset.state===state) continue;
    const [symbol,label]=vstStates[state];
    el.dataset.state=state;
    el.title=voiceName(t.instrument)+" · "+label;
    el.setAttribute("aria-label",el.title);
    el.innerHTML=symbol ? icon(symbol) : "";
  }
}
const options=(current, audio=false)=>{
  const items=Object.entries(voices).filter(([id])=>id!=="audio"||audio);
  for (const [alias,info] of Object.entries(s.instruments))items.push(["vst:"+alias,(info.configured?"Saved · ":"VST · ")+alias]);
  if(current&&!items.some(([id])=>current===id))items.push([current,"Missing · "+voiceName(current)]);
  return items.map(([id,name])=>`<option value="${esc(id)}" ${current===id?"selected":""}>${esc(name)}</option>`).join("");
};
const ms=t=>["mute","solo"].map(k=>`<button class="st-ms ${k}" data-ms="${k}" aria-label="${k} ${esc(t.name)}" aria-pressed="${t[k]}">${k[0].toUpperCase()}</button>`).join("");
const fader='<input type="range" min="-60" max="12" step=".5" aria-label="Volume">';
const level=`<label class="st-gain"><input>dB</label>${fader}`;
function volume(row,t) {
  const slider=row.querySelector("[aria-label=Volume]");
  const field=row.querySelector(".st-gain input");
  const value=t?t.gain_db:s.doc.song.master_db;
  if(field) {
    slider.className="fader";
    slider.id=t?"st-level-"+t.id:"st-master-level";
  }
  slider.title=value+" dB";
  bindValue(slider,field,{
    value,label:(t?t.name:"Master")+" volume in dB",
    preview:n=>{
      slider.title=n+" dB";
      emit("fader",t?{id:t.id,gain_db:n}:{master_db:n});
    },
    commit:n=>t?setTrack({gain_db:n},t.id):setSong({master_db:n}),
  });
}
function channel(row,t){
  row.style.setProperty("--color",t.color);
  const editor=row.querySelector(".st-edit-vst");
  if(editor)editor.onclick=()=>editVst(t);
  row.querySelectorAll("[data-ms]").forEach(b=>b.onclick=()=>setTrack({[b.dataset.ms]:!t[b.dataset.ms]},t.id));
  row.onclick=e=>{
    if(e.target.closest("button,input,label"))return;
    s.focus="timeline";select(t.id,t.clips[0]?.id);
  };
  volume(row,t);
}

function headers(){
  const box=$("stTrackList");
  box.replaceChildren();
  s.doc.song.tracks.forEach((t,i)=>{
    const row=document.createElement("div");
    row.className="st-track"+(t===track()?" current":"");
    row.dataset.id=t.id;
    const name=voiceName(t.instrument);
    const sound=editorButton(t,name)||`<small title="${esc(name)}">${esc(name)}</small>`;
    row.innerHTML=`<div class="st-row"><small class="st-index">${String(i+1).padStart(2,"0")}</small><strong>${esc(t.name)}</strong><span class="st-flex"></span>${ms(t)}</div>
      <div class="st-row">${badge(t)}${sound}${fader}</div>`;
    channel(row,t);
    box.append(row);
  });
  updateBadges(box);
  box.scrollTop=$("stTimeline").scrollTop;
}

function mixer(){
  const box=$("stMix");
  const left=box.scrollLeft;
  box.replaceChildren();
  for(const t of s.doc.song.tracks){
    const strip=document.createElement("div");
    strip.className="st-strip"+(t===track()?" current":"");
    strip.innerHTML=`<strong>${esc(t.name)}</strong>
      <div class="st-row">${badge(t)}${editorButton(t)}${ms(t)}</div>
      <div class="st-row st-pan"><input type="range" min="-1" max="1" step=".01" title="Pan" aria-label="Pan"><input></div>
      ${level}
      <small>${typeof s.peaks[t.id]==="number" ? s.peaks[t.id].toFixed(1)+" dBFS peak":"No peak yet"}</small>`;
    const pan=strip.querySelector("[aria-label=Pan]");
    pan.id="st-pan-"+t.id;
    bindValue(pan,pan.nextElementSibling,{
      value:t.pan,label:t.name+" pan",
      preview:pan=>emit("fader",{id:t.id,pan}),
      commit:pan=>setTrack({pan},t.id),
    });
    channel(strip,t);
    box.append(strip);
  }
  const master=document.createElement("div");
  master.className="st-strip master";
  master.style.setProperty("--color","#63e4bf");
  master.innerHTML=`<strong>Master</strong><small>Stereo out</small>${level}`;
  volume(master);
  box.append(master);
  updateBadges(box);
  box.scrollLeft=left;
}

let refreshVst;
function inspector(){
  refreshVst=null;
  const box=$("stInspector"),t=track(),c=clip(),song=s.doc.song;
  const scroll=box.dataset.track===s.tid?box.scrollTop:0;
  box.dataset.track=s.tid;
  box.replaceChildren();
  function section(name){
    const node=document.createElement("section");
    const h=document.createElement("h3"); h.textContent=name; node.append(h);box.append(node);
    return node;
  }
  function field(parent,label,initial,commit,attrs={}){
    const range=attrs.type==="range";
    const row=document.createElement(range?"div":"label"), el=document.createElement(attrs.options?"select":"input");
    row.textContent=label;
    if(attrs.options)el.innerHTML=attrs.options;
    else Object.assign(el,{type:typeof initial==="number"?"number":"text",...attrs});
    el.value=initial;
    el.setAttribute("aria-label",label);
    row.append(el);
    if(range){
      row.className="st-row st-param";
      el.id="st-param-"+label.replaceAll(" ","-");
      const number=document.createElement("input");
      bindValue(el,number,{value:initial,label:label+" value",commit,preview:n=>{
        if(label==="Level dB")emit("fader",{id:t.id,gain_db:n});
        if(label==="Pan")emit("fader",{id:t.id,pan:n});
        if(label==="Master dB")emit("fader",{master_db:n});
      }});
      row.append(number);
    } else el.onchange=()=>{
      if(!el.value||!el.checkValidity()){el.reportValidity();el.value=initial;return;}
      commit(typeof initial==="number"?+el.value:el.value);
    };
    parent.append(row);
  }
  function button(parent,label,click,css=""){
    const b=document.createElement("button");b.textContent=label;b.className=css;b.onclick=click;parent.append(b);return b;
  }
  function line(parent){
    const div=document.createElement("div");div.className="st-row st-point";parent.append(div);return div;
  }
  if(t){
    const ch=section("Track");
    ch.style.setProperty("--color",t.color);
    ch.firstChild.insertAdjacentHTML("afterbegin","<i></i>");
    field(ch,"Name",t.name,name=>setTrack({name}),{maxLength:96});
    if(t.instrument!=="audio"){
      field(ch,"Sound",t.instrument,instrument=>setTrack({instrument,parameters:{}}),{options:options(t.instrument)});
      const editor=editorButton(t,"Edit VST");
      if(editor){
        ch.insertAdjacentHTML("beforeend",editor);
        ch.lastElementChild.onclick=()=>editVst(t);
      }
      field(ch,"Channel",t.channel+1,n=>setTrack({channel:n-1}),{min:1,max:16});
    }
    field(ch,"Color",t.color,color=>setTrack({color}),{type:"color"});
    field(ch,"Level dB",t.gain_db,gain_db=>setTrack({gain_db}),{type:"range",min:-60,max:12,step:.5});
    field(ch,"Pan",t.pan,pan=>setTrack({pan}),{type:"range",min:-1,max:1,step:.01});
    const row=line(ch);
    for(const [text,shift] of [["↑ Up",-1],["↓ Down",1]]){
      const index=song.tracks.indexOf(t)+shift;
      button(row,text,()=>edit({op:"move_track",track:s.tid,values:{index}})).disabled=index<0||index>=song.tracks.length;
    }
    button(row,"Remove",async()=>{
      if(await dialog("Remove track?",`<p>${esc(t.name)} and its clips will be removed. You can undo this edit.</p>`,"Remove",true))edit({op:"remove_track",track:t.id});
    });
    if(c){
      const region=section(c.audio_id?"Audio clip":"MIDI clip");
      field(region,"Clip name",c.name,name=>setClip({name}),{maxLength:96});
      for(const [id,label] of [["start","Start"],["length","Length"],["offset","Offset"],...(c.audio_id?[["fade_in","Fade in"],["fade_out","Fade out"]]:[])]){
        field(region,label,round(c[id]),v=>setClip({[id]:v}),{min:0,step:"any"});
      }
      if(c.audio_id)field(region,"Clip dB",c.gain_db,gain_db=>setClip({gain_db}),{type:"range",min:-60,max:12,step:.5});
      const hint=document.createElement("p");
      hint.textContent=c.audio_id?"Times and fades are in beats.":count(c.notes.length, "note")+" · "+count(c.events.length, "controller event");region.append(hint);
    }
    if(t.instrument.startsWith("vst:")){
      const alias=t.instrument.slice(4),sound=s.instruments[alias];
      if(sound?.configured){
        const saved=section("Saved instrument");
        const text=document.createElement("p");
        text.textContent=[sound.source,sound.description].filter(Boolean).join(" · ");
        saved.append(text);
        for(const item of sound.articulations){
          const play=button(saved,"▷ "+item.note+" · "+item.name,()=>emit("tone",item.note),"st-articulation");
          play.disabled=!ready() || instrumentState(t)!=="ready";
          play.title="Play this note in Live preview";
        }
      }
      const panel=section("VST parameters");
      // Loading controls must leave edits in other inspector fields intact.
      refreshVst=()=>{
        const entry=s.liveInstruments?.[alias]??s.instruments[alias];
        panel.replaceChildren(panel.firstChild);
        if(!entry)panel.append("Enable this instrument in Plugin library.");
        else if(instrumentState(t)==="failed")panel.append("This track is silent. Reconnect Live preview to retry.");
        else if(!entry.loaded && active())panel.append("Preparing live controls…");
        else if(!entry.loaded)button(panel,"Load controls",async()=>{
          try{
            await api("/server/load",{aliases:[alias]});
            s.instruments=(await api("/studio/instruments")).instruments;refreshVst?.();
          }catch(e){error(e);}
        });
        else{
          const params=Object.entries(entry.parameters);
          if(!params.length)panel.append("No exposed controls");
          if(Object.keys(t.parameters).length)button(panel,"Reset overrides",()=>setTrack({parameters:{}}));
          for(const [k,p] of params){
            const set=v=>setTrack({parameters:{...t.parameters,[k]:v}});
            const value=t.parameters[k]??p.value;
            if(typeof value==="number")field(panel,k,value,set,{min:p.minimum,max:p.maximum,step:p.step||"any"});
            else{
              const items=typeof value==="boolean"?["true","false"]:p.choices;
              field(panel,k,String(value),v=>set(typeof value==="boolean"?v==="true":v),
                {options:items.map(v=>`<option>${esc(v)}</option>`).join("")});
            }
          }
        }
      };
      refreshVst();
    }
    const fx=section("Effects");
    for(const [k,title] of [["low_db","Low"],["mid_db","Mid"],["high_db","High"],["compression","Comp"],["delay","Delay"],["reverb","Reverb"]]){
      const db=k.endsWith("_db");
      field(fx,title,t.fx[k],v=>setTrack({fx:{[k]:v}}),{type:"range",min:db?-18:0,max:db?18:1,step:db?.5:.01});
    }
    const panel=section("Volume automation");
    button(panel,"Add point at playhead",()=>{
      const beat=grid(s.beat);
      setTrack({automation:[...t.automation.filter(p=>p.beat!==beat),{beat,gain_db:0}].sort((a,b)=>a.beat-b.beat)});
    });
    t.automation.forEach((point,i)=>{
      const row=line(panel);
      button(row,"Beat "+round(point.beat),()=>emit("seek",point.beat),"jump");
      const val=document.createElement("input");val.type="number";val.min=-96;val.max=24;val.step=.5;val.value=point.gain_db;
      val.setAttribute("aria-label","Automation dB at beat "+point.beat);
      val.onchange=()=>setTrack({automation:t.automation.map((p,j)=>j===i?{...p,gain_db:+val.value}:p)});
      row.append(val,"dB");button(row,"×",()=>setTrack({automation:t.automation.filter((_,j)=>j!==i)}));
    });
  }
  const project=section("Project");
  field(project,"Master dB",song.master_db,master_db=>setSong({master_db}),{type:"range",min:-60,max:12,step:.5});
  song.markers.forEach((m,i)=>{
    const r=line(project);
    button(r,round(m.beat)+" · "+m.name,()=>emit("seek",m.beat),"jump");
    button(r,"×",()=>setSong({markers:song.markers.filter((_,j)=>j!==i)}));
  });
  box.scrollTop=scroll;
}

function pane(center){
  const c=clip(), t=track();
  for(const b of document.querySelectorAll("[data-pane]"))b.setAttribute("aria-pressed",s.pane===b.dataset.pane);
  $("stSelection").textContent=c?t.name+" / "+c.name:t?.name||"";
  $("stPiano").hidden=s.pane!=="piano";
  $("stMix").hidden=s.pane!=="mix";
  $("stHistory").hidden=s.pane!=="history";
  emit("layout");
  if(s.pane==="mix")mixer();
  if(s.pane==="history"){
    $("stHistory").innerHTML=s.doc.history.map(h=>`<div class="st-row ${h.seq===s.doc.position?"current":""}"><strong>${h.actor}</strong>${esc(h.action)} <span class="st-flex"></span>${h.seq===s.doc.position?"Current":""}<small>${new Date(h.modified).toLocaleString()}</small></div>`).join("");
  }
  $("stNotes").hidden=$("stRoll").hidden=!c||!!c.audio_id;
  $("stRollHint").hidden=!!c&&!c.audio_id;
  $("stRollHint").textContent=c?.audio_id?"Edit audio offset, fades and level in the inspector.":"Select a MIDI clip or double-click a lane to draw notes.";
  $("stVelocity").value=s.velocity;$("stVelocityText").value=s.velocity;
  $("stErase").disabled=s.note<0;
  $("stAddClip").disabled=!t;
  for(const id of ["stDuplicate","stRemove","stSplit"])$(id).disabled=!c;
  piano(center);
}

export function bindPanels(){
  $("stMeter").innerHTML=Array.from({length:12},(_,i)=>`<option value="${i+1}">${i+1}/4</option>`).join("");
  $("stAddTrack").onclick=$("stFirstTrack").onclick=async()=>{
    const f=await dialog("Add track",`<label>Sound<select name="voice">${options("keys",true)}</select></label>
      <label>Track name<input name="name" maxlength="96" placeholder="Use sound name"></label>
      <p>Choose Audio for a recording or sample. MIDI tracks start with one empty bar at the playhead.</p>`,"Add track");
    if(!f)return;
    const id=key(),cid=key(),name=f.name.trim()||voiceName(f.voice);
    const clips=f.voice==="audio"?[]:[{id:cid,name,start:grid(s.beat),length:s.doc.song.beats_per_bar}];
    s.pane=f.voice==="audio"?"mix":"piano";
    await edit({op:"add_track",values:{id,name,instrument:f.voice,channel:f.voice==="drums"?9:0,clips}},{tid:id,cid});
    $("stTimeline").scrollTop=$("stTimeline").scrollHeight;
  };
  $("stMarker").onclick=async()=>{
    const f=await dialog("Add marker",`<label>Label<input name="name" required maxlength="96" placeholder="Chorus"></label><p>At beat ${grid(s.beat)}</p>`,"Add marker");
    if(f)setSong({markers:[...s.doc.song.markers,{beat:grid(s.beat),name:f.name}].sort((a,b)=>a.beat-b.beat)});
  };
  for(const b of document.querySelectorAll("[data-pane]")) b.onclick=()=>{
    s.pane=b.dataset.pane;pane(true);
  };
  // Add track can open while the first catalog request is still in flight.
  on("catalog",()=>{
    const voice=$("stDialog").querySelector("select[name=voice]");
    if ($("stDialog").open && voice) voice.innerHTML=options(voice.value,true);
  });
  on("instruments",()=>{
    updateBadges();
    for (const b of document.querySelectorAll(".st-articulation")) b.disabled=!ready() || !track() || instrumentState(track())!=="ready";
  });
  on("controls",()=>refreshVst?.());
  on("select",center=>{
    if(!s.doc)return;
    // Saving rebuilds the panels after Tab has already focused the next control.
    const focus=document.activeElement;
    headers();inspector();timeline();pane(center);
    if(focus.id&&!focus.isConnected)$(focus.id)?.focus({preventScroll:true});
  });
  on("peaks",()=>{if(s.pane==="mix")mixer();});
  on("document",({changed,center})=>{
    if(!s.doc){refreshVst=null;return;}
    const song=s.doc.song;
    $("stBpm").value=song.bpm;$("stMeter").value=song.beats_per_bar;
    $("stFrom").value=song.loop_start;$("stTo").value=song.loop_end;
    $("stCount").textContent=song.tracks.length;
    $("stEmpty").hidden=song.tracks.length>0;
    $("stStats").textContent=`${count(song.tracks.length, "track")} · ${count(round(s.doc.end), "beat")} · ${(s.doc.end*60/song.bpm).toFixed(2)} s`;
    if(changed){
      $("stTimeline").scrollLeft=$("stTimeline").scrollTop=0;
      s.pane="piano";
      if(s.doc.end>0)$("stZoom").value=Math.floor(($("stTimeline").clientWidth-14)/Math.max(8,Math.min(s.doc.end,64)));
    }
    emit("select",center);
  });
}

function count(n, unit) { return n+" "+unit+(n===1 ? "" : "s"); }
