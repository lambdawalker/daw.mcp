// Panel preferences are local to this browser. Only user gestures update them.
import { $, s, on, clamp } from "./model.js";

const storageKey = "daw.studio.layout.v1";
const panes = {piano:["stPiano","Piano roll"], mix:["stMix","Mixer"], history:["stHistory","History"]};

export function bindLayout() {
  const workspace=$("stWorkspace"), side=$("stInspector");
  const body=workspace.querySelector(".st-body"), tools=workspace.querySelector(".st-tools");
  const tabs=workspace.querySelector(".st-dock-tabs");
  const tracks=$("stResizeTracks"), inspector=$("stResizeInspector"), dock=$("stResizeDock");
  const compact=matchMedia("(max-width: 920px)"), narrow=matchMedia("(max-width: 700px)");
  const sizes={}, limits=new Map();
  try {
    const saved=JSON.parse(localStorage.getItem(storageKey));
    for (const name of ["tracks","inspector",...Object.keys(panes)]) {
      if (Number.isFinite(saved?.[name])) sizes[name]=saved[name];
    }
  } catch { /* Invalid or unavailable local storage. */ }

  function save() {
    try { localStorage.setItem(storageKey,JSON.stringify(sizes)); }
    catch { /* Still resize in the current session. */ }
  }

  function size(handle, key, min, max, fallback, variable) {
    min=Math.min(min,max);
    const value=clamp(sizes[key] ?? Math.round(fallback),min,max);
    const last=limits.get(handle);
    if (last && last.key===key && last.min===min && last.max===max && last.value===value) return value;
    limits.set(handle,{key,min,max,value});
    body.style.setProperty(variable,value+"px");
    handle.setAttribute("aria-valuemin",min);
    handle.setAttribute("aria-valuemax",max);
    handle.setAttribute("aria-valuenow",value);
    handle.setAttribute("aria-valuetext",value+" pixels");
    return value;
  }

  function layout() {
    if (!body.clientWidth) return;
    const width=body.clientWidth, gap=tracks.offsetWidth;
    // Leave a reachable timeline, even when a wide saved layout opens on a laptop.
    const minHeaders=narrow.matches?112:148;
    const minTimeline=Math.min(narrow.matches?142:240, Math.floor(width/2));
    const maxSide=compact.matches ? width-gap-28 : width-gap*2-minHeaders-minTimeline;
    const sideWidth=size(inspector,"inspector",230,Math.max(1,maxSide),clamp(width*.21,248,330),"--inspector");
    const main=width-(side.hidden||compact.matches?0:sideWidth+gap);
    size(tracks,"tracks",minHeaders,Math.max(1,main-gap-minTimeline),
      narrow.matches?130:width<=1120?175:210,"--heads");

    const [panel,label]=panes[s.pane];
    if (dock.getAttribute("aria-controls")!==panel || !limits.has(dock)) {
      dock.setAttribute("aria-controls",panel);
      dock.setAttribute("aria-label",label+" height");
    }
    const toolsHeight=tools.offsetHeight;
    body.style.setProperty("--tools-height",toolsHeight+"px");
    const maxHeight=body.clientHeight-toolsHeight-tabs.offsetHeight-dock.offsetHeight-120;
    size(dock,s.pane,120,Math.max(1,maxHeight),narrow.matches?247:clamp(innerHeight*.31,226,390),"--dock");
  }

  function toggle(visible) {
    inspector.hidden=side.hidden=!visible;
    $("stInspectorButton").setAttribute("aria-pressed",visible);
    layout();
  }

  function bind(handle, axis, direction) {
    const horizontal=axis==="clientX";
    const cursor=horizontal?"col-resize":"row-resize";
    handle.title="Drag to resize · Arrow keys to adjust · Double-click to reset";
    let drag=null;
    function change(delta) {
      const {key,value,min,max}=limits.get(handle);
      sizes[key]=clamp(Math.round(value+direction*delta),min,max);
      layout();
    }
    function reset() {
      delete sizes[limits.get(handle).key];
      layout();
      save();
    }
    handle.ondblclick=reset;
    handle.onkeydown=e=>{
      const range=limits.get(handle);
      if (e.key==="Enter") reset();
      else if (e.key==="Home" || e.key==="End") {
        sizes[range.key]=e.key==="Home"?range.min:range.max;
        layout();
      } else {
        const keys=horizontal?["ArrowLeft","ArrowRight"]:["ArrowUp","ArrowDown"];
        if (!keys.includes(e.key)) return;
        change((e.key===keys[0]?-1:1)*(e.shiftKey?40:10));
      }
      e.preventDefault();
      save();
    };
    handle.onpointerdown=e=>{
      if (e.button!==0 || !e.isPrimary || drag) return;
      const {key,value}=limits.get(handle);
      drag={id:e.pointerId, start:e[axis], key, value, previous:sizes[key]};
      handle.setPointerCapture(e.pointerId);
      handle.classList.add("dragging");
      workspace.style.cursor=cursor;
    };
    handle.onpointermove=e=>{
      if (drag?.id!==e.pointerId || drag.key!==limits.get(handle).key) return;
      const {min,max}=limits.get(handle);
      sizes[drag.key]=clamp(Math.round(drag.value+direction*(e[axis]-drag.start)),min,max);
      layout();
    };
    function finish(e) {
      if (drag?.id!==e.pointerId) return;
      if (e.type==="pointercancel") {
        sizes[drag.key]=drag.previous;
        layout();
      } else save();
      handle.classList.remove("dragging");
      workspace.style.cursor="";
      drag=null;
    }
    handle.onpointerup=handle.onpointercancel=handle.onlostpointercapture=finish;
  }

  bind(tracks,"clientX",1);
  bind(inspector,"clientX",-1);
  bind(dock,"clientY",-1);
  toggle(!compact.matches);
  $("stInspectorButton").onclick=()=>toggle(side.hidden);
  compact.addEventListener("change",()=>toggle(!compact.matches));
  on("document",layout);
  on("layout",layout);
  const observer=new ResizeObserver(layout);
  for (const element of [body, tools, tabs]) observer.observe(element);
}
