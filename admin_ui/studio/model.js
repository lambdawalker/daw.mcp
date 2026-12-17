// The host owns project state. Send only the fields changed by a gesture.
export const $ = id => document.getElementById(id);
export const esc = text => String(text).replace(/[&<>"']/g, c =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c]);
export const icon = name => `<svg aria-hidden="true"><use href="#${name}"/></svg>`;
export const key = () => crypto.randomUUID().slice(0, 12);
export const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));
export const round = n => Math.round(n * 1e6) / 1e6;
export const s = {
  doc: null, projects: [], instruments: {}, tid: null, cid: null, note: -1, beat: 0,
  pane: "piano", drag: null, writing: false, loop: false, recording: false, pending: false,
  playing: false, peaks: {}, focus: "timeline", velocity: 96,
};
export const track = () => s.doc?.song.tracks.find(t => t.id === s.tid);
export const clip = () => track()?.clips.find(c => c.id === s.cid);
export const snap = () => $("stSnap").value === "4" ? s.doc.song.beats_per_bar : Number($("stSnap").value);
export const grid = n => Math.max(0, round(snap() ? Math.round(n / snap()) * snap() : n));
export const emit = (name, detail) => document.dispatchEvent(new CustomEvent("studio-" + name,{detail}));
export const on = (name, fn) => document.addEventListener("studio-" + name, e => fn(e.detail));
export const projectUrl = () => "/studio/projects/" + s.doc.id;
export const versions = doc => doc && doc.id + ":" + doc.revision;
export const error = e => notice(e.message || String(e), true, e.limits);
export function notice(text="", fail=false, limits=null) {
  $("stNotice").hidden = !text;
  $("stNotice").classList.toggle("error", fail);
  $("stNotice").firstElementChild.textContent = text;
  const review = $("stReviewLimits");
  review.hidden = !limits;
  review.onclick = limits ? () => { notice(); emit("limits", limits); } : null;
}
export function status(text="Ready") { $("stOperation").textContent = text; }

export async function api(path, payload, binary=false, extra={}) {
  const headers = {Authorization:"Bearer " + sessionStorage.getItem("admin"), ...extra};
  const opts = {headers, redirect:"error",cache:"no-store"};
  if (payload !== undefined) {
    opts.method = "POST";
    if (payload instanceof Blob) opts.body = payload;
    else {
      headers["Content-Type"]="application/json";
      opts.body = JSON.stringify(payload);
    }
  }
  const res = await fetch("/api" + path, opts);
  if (!res.ok) {
    const msg = await res.json().catch(() => ({}));
    const err = new Error(msg.detail || "The host could not complete this operation.");
    err.status = res.status;
    err.limits = msg.limits;
    throw err;
  }
  return binary ? res : res.json();
}

export function dialog(title, content, accept, danger=false) {
  const d=$("stDialog"), f=$("stForm");
  f.querySelector("h2").textContent=title;
  $("stDialogBody").innerHTML=content;
  $("stAccept").textContent=accept;
  $("stAccept").className=danger ? "danger" : "primary";
  d.returnValue="";
  return new Promise(resolve=>{
    f.onsubmit=e=>{e.preventDefault(); d.close("accept");};
    $("stDismiss").onclick=$("stCancel").onclick=()=>d.close("");
    d.onclose=()=>resolve(d.returnValue==="accept" ? Object.fromEntries(new FormData(f)) : null);
    d.showModal();
    d.querySelector("input,select")?.focus();
  });
}

export function select(tid, cid=null, note=-1) {
  const prev = s.cid;
  s.tid=tid; s.cid=cid; s.note=note;
  if (s.note>=0) s.velocity=clip()?.notes[note]?.velocity || 96;
  emit("select", prev!==cid);
}

function receive(doc, selection={}) {
  const changed = s.doc?.id !== doc?.id;
  const oldClip = s.cid;
  if (versions(doc)!==versions(s.doc)) {
    emit("invalidate",doc);
    if(!s.playing)s.peaks={};
  }
  s.doc=doc;
  if (changed) { s.beat=0; s.loop=false; s.tid=null; s.cid=null; s.note=-1; }
  if (doc) {
    localStorage.setItem("studio-project",doc.id);
    s.tid=selection.tid ?? s.tid;
    if (!track()) s.tid=doc.song.tracks[0]?.id;
    s.cid="cid" in selection ? selection.cid : s.cid;
    if (!clip()) s.cid=track()?.clips[0]?.id;
    s.note=selection.note ?? -1;
    const i=s.projects.findIndex(p=>p.id===doc.id);
    const entry={id:doc.id,name:doc.name,revision:doc.revision,shared:doc.shared};
    if (i<0) s.projects.unshift(entry);
    else s.projects[i]=entry;
  }
  emit("document",{changed,center:changed||oldClip!==s.cid});
}

export async function open(id) {
  if (s.writing || s.recording) return;
  s.writing=true;
  try {
    notice();
    receive(id ? await api("/studio/projects/" + id) : null);
  } catch(e) { error(e); }
  finally { s.writing=false; }
}

export async function write(path, payload, selection={}, headers={}, expected=versions(s.doc)) {
  if (s.writing || s.recording) { notice("Wait for the current edit or recording to finish."); return; }
  if (expected !== versions(s.doc)) { notice("Project changed. Review the latest version and try again.",true); return; }
  s.writing=true;
  notice();
  try {
    const result=await api(path,payload,false,headers);
    if (result.deleted) {
      s.projects=s.projects.filter(p=>p.id!==result.deleted);
      receive(null);
    } else receive(result, typeof selection==="function" ? selection(result) : selection);
    return result;
  } catch(e) {
    if (e.status===409 && s.doc) {
      try { receive(await api(projectUrl())); } catch { /* the project may have been removed */ }
    }
    error(e);
    emit("select",false);
  } finally { s.writing=false; }
}

export const mutate=(suffix,data={},selection={})=>write(projectUrl()+suffix,{revision:s.doc.revision,...data},selection);
export const edit=(ops,selection={})=>mutate("/edit",{operations:[ops].flat()},selection);
export const setSong=values=>edit({op:"set_song",values});
export const setTrack=(values,id=s.tid)=>edit({op:"set_track",track:id,values});
export const setClip=(values,note=-1)=>edit({op:"set_clip",track:s.tid,clip:s.cid,values},{note});

export async function poll() {
  if ($("studioView").hidden || document.hidden || s.writing || s.polling || s.recording || s.arming) return;
  const before=versions(s.doc);
  s.polling=true;
  try {
    const {projects,config_revision,instruments}=await api("/studio/projects");
    const catalog=JSON.stringify([config_revision,instruments]);
    const data=catalog!==s.catalog ? await api("/studio/instruments") : null;
    if (s.writing || s.recording || s.arming || before!==versions(s.doc)) return;
    if (data) {
      if(s.configRevision!==undefined && s.configRevision!==config_revision)emit("configuration");
      s.configRevision=config_revision;
      s.catalog=catalog;
      s.instruments=data.instruments;
      s.limits=data;
      s.refreshInspector=true;
      emit("catalog");
    }
    s.projects=projects;
    if (s.recording || s.drag || $("stDialog").open || $("studioView").querySelector("input:focus:not([type=range])")) return;
    if(document.activeElement!==$("stProjects")) emit("list");
    const current=projects.find(p=>p.id===s.doc?.id);
    if (!current) {
      const recent=projects.find(p=>p.id===localStorage.getItem("studio-project"));
      if (projects.length || s.doc) await open(recent?.id || projects[0]?.id);
      else emit("document", {changed:false});
    } else if (current.revision!==s.doc.revision) {
      const next=await api(projectUrl());
      if (!s.writing && !s.drag && !s.recording && !$("stDialog").open && before===versions(s.doc)) {
        receive(next);
        notice(next.actor+" · "+next.action+" · Revision "+next.revision);
      }
    } else if(s.refreshInspector) emit("select",false);
    s.refreshInspector=false;
  } catch (e) { error(e); }
  finally { s.polling=false; }
}
