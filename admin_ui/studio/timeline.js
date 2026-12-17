import { $,s,grid,snap,on,emit,clamp,round,key,track,clip,select,edit,setClip,setSong,notice } from "./model.js";
import {bindValue} from "./values.js";

const ROW=64, RULER=46, KEY=15, GUTTER=53, HEAD=23;
const scale = () => Number($("stZoom").value);
const pitchName=p=>["C","C♯","D","D♯","E","F","F♯","G","G♯","A","A♯","B"][p%12]+(Math.floor(p/12)-1);
const pxNote=()=>Math.max(10,Math.min(320,($("stRoll").clientWidth-GUTTER)/Math.min(16,clip()?.length||4)));
function viewport(id, width,height) {
  const canvas=$(id), paper=canvas.parentElement, box=paper.parentElement;
  const w=box.clientWidth, h=box.clientHeight, dpr=devicePixelRatio||1;
  if (!w || !h) return;
  paper.style.width=Math.max(w,Math.round(width))+"px";
  paper.style.height=Math.max(h,Math.round(height))+"px";
  if(canvas.width!==Math.round(w*dpr)||canvas.height!==Math.round(h*dpr)){
    canvas.style.width=w+"px"; canvas.style.height=h+"px";
    canvas.width=Math.round(w*dpr); canvas.height=Math.round(h*dpr);
  }
  const ctx=canvas.getContext("2d");
  ctx.setTransform(dpr,0,0,dpr,0,0);
  ctx.font="11px system-ui";
  return {ctx,w,h,left:box.scrollLeft,top:box.scrollTop};
}
function block(ctx,x,y,w,h,color) {
  ctx.fillStyle=color;
  ctx.fillRect(Math.round(x),Math.round(y),Math.max(1,Math.round(w)),Math.max(1,Math.round(h)));
}
function text(ctx,label,x,y,color,max=1000) {
  if(max<=4) return;
  ctx.fillStyle=color;
  ctx.fillText(label,x,y,max);
}
function cursor(ctx,x,h) {
  block(ctx,x,0,1,h,"#f2faf9");
  ctx.beginPath(); ctx.moveTo(x-6,0);ctx.lineTo(x+6,0);ctx.lineTo(x,8);ctx.closePath();
  ctx.fillStyle="#f2faf9"; ctx.fill();
}
function clipArt(ctx,t,c,x,y,w,selected) {
  const color=t.color;
  ctx.save();
  ctx.beginPath();ctx.roundRect(x+1,y+4,Math.max(1,w-2),ROW-8,5);ctx.clip();
  block(ctx,x,y,w,ROW,color+(selected?"62":"36"));
  block(ctx,x,y+4,w,17,color+(selected?"ff":"be"));
  ctx.font="600 11px system-ui";
  if(w>30) text(ctx,c.name,x+7,y+16,"#101922",w-14);
  const factor=w/c.length;
  if(c.audio_id) {
    const a=s.doc.assets.find(a=>a.id===c.audio_id);
    if(a) {
      const span=a.seconds*s.doc.song.bpm/60;
      const step=Math.max(1, Math.ceil(w/1600));
      for(let i=0;i<w;i+=step) {
        const sample=a.peaks[Math.floor((c.offset+i/factor)*a.peaks.length/span)];
        if(sample===undefined) continue;
        const amp=Math.min(17,sample*24);
        block(ctx,x+i,y+40-amp,step,amp*2,color);
      }
    }
  } else if(c.notes.length) {
    let hi=0,lo=127;
    for(const n of c.notes) {hi=Math.max(hi,n.pitch);lo=Math.min(lo,n.pitch);}
    for(const n of c.notes) {
      const ny=y+25+28*(hi-n.pitch)/Math.max(6,hi-lo);
      const a=x+(n.start-c.offset)*factor;
      if(a+n.length*factor<x||a>x+w) continue;
      block(ctx,a,ny,Math.max(2,n.length*factor-1),2.5,color);
    }
  }
  if(selected) {
    ctx.strokeStyle="#ecfffa";ctx.lineWidth=2;ctx.stroke();
    block(ctx,x+w-5,y+28,2,10,"#f3fffe");
  }
  ctx.restore();
}
export function timeline() {
  if(!s.doc || $("studioView").hidden) return;
  const song=s.doc.song, step=scale(), bar=song.beats_per_bar;
  const end=Math.max(32,s.doc.end+bar,song.loop_end+bar,...song.markers.map(m=>m.beat+bar));
  const view=viewport("stGrid",end*step,RULER+song.tracks.length*ROW+12);
  if(!view) return;
  const {ctx,w,h,left,top}=view;
  $("stTrackList").scrollTop=top;
  block(ctx,0,0,w,h,"#12151a");
  const xpos=b=>Math.round(b*step-left);
  const first=Math.floor(left/step), last=Math.ceil((left+w)/step);
  if(s.loop) block(ctx,xpos(song.loop_start),0,(song.loop_end-song.loop_start)*step,h,"#1a2526");
  for (let b=first;b<=last;b++) {
    if(step>9 || b%bar===0) block(ctx,xpos(b),0,1,h,b%bar?"#20252c":"#333942");
  }
  const solo=song.tracks.some(t=>t.solo);
  let selected;
  song.tracks.forEach((t,i)=>{
    const y=RULER+ROW*i-top;
    if(y>h||y+ROW<RULER) return;
    if(t.id===s.tid) block(ctx,0,y,w,ROW,t.color+"0c");
    block(ctx,0,y+ROW-1,w,1,"#2b3037");
    ctx.globalAlpha=t.mute||(solo&&!t.solo)?.42:1;
    for (const c of t.clips) {
      const active=t.id===s.tid&&c.id===s.cid;
      const moving=active&&s.drag?.type==="clip";
      const x=xpos(moving?s.drag.start:c.start);
      const width=(moving?s.drag.length:c.length)*step;
      if(x>w||x+width<0)continue;
      if(active)selected=[t,c,x,y,width,true];
      else clipArt(ctx,t,c,x,y,width,false);
    }
    if(selected && selected[0]===t)clipArt(ctx,...selected);
    if(t.automation.length) {
      ctx.beginPath();ctx.strokeStyle="#fff9";ctx.lineWidth=1.5;
      for (const p of t.automation) {
        const x=xpos(p.beat),a=y+ROW-6-48*clamp((p.gain_db+36)/48,0,1);
        ctx.lineTo(x,a);block(ctx,x-2,a-2,5,5,"#fff");
      }
      ctx.stroke();
    }
    ctx.globalAlpha=1;
  });
  block(ctx,0,0,w,RULER,"#1d2127");
  block(ctx,0,RULER-1,w,1,"#3a4048");
  block(ctx,xpos(song.loop_start),0,(song.loop_end-song.loop_start)*step,3,s.loop?"#63e4bf":"#527f78");
  for(let b=first;b<=last;b++){
    const x=xpos(b);
    if(b%bar===0 && (step*bar>34||b%(4*bar)===0)){
      text(ctx,String(1+b/bar),x+5,37,"#d0d6de");
      block(ctx,x,24,1,21,"#444a54");
    }else if(step>12)block(ctx,x,40,1,5,"#535965");
  }
  for(const marker of song.markers){
    const x=xpos(marker.beat);
    block(ctx,x,6,2,14,"#efc076");text(ctx,marker.name,x+5,17,"#efc076",140);
  }
  cursor(ctx,xpos(s.beat),h);
}

export function piano(center=false) {
  const c=clip(), t=track();
  if(!s.doc||s.pane!=="piano"||!c||c.audio_id||$("studioView").hidden)return;
  const per=pxNote(),box=$("stRoll");
  const view=viewport("stKeys",GUTTER+c.length*per+10,HEAD+KEY*128);
  if(!view)return;
  if(center){
    const middle=c.notes.length?Math.round(c.notes.reduce((sum,n)=>sum+n.pitch,0)/c.notes.length):64;
    box.scrollTop=(127-middle)*KEY-(box.clientHeight-HEAD)/2;
    box.scrollLeft=0;
  }
  const {ctx,w,h}=view, left=box.scrollLeft,top=box.scrollTop;
  const x=b=>Math.round(GUTTER+b*per-left);
  const y=p=>Math.round(HEAD+(127-p)*KEY-top);
  block(ctx,0,0,w,h,"#13161b");
  for(let p=0;p<=127;p++){
    if(y(p)>h || y(p)+KEY<HEAD)continue;
    const black=[1,3,6,8,10].includes(p%12);
    block(ctx,0,y(p),w,KEY-1,black?"#15191f":"#1e232a");
  }
  const interval=snap()||.25;
  for(let k=Math.floor(left/per/interval)*interval;k<c.length && x(k)<w;k+=interval){
    const bar=k%s.doc.song.beats_per_bar===0;
    if(Number.isInteger(k)||interval*per>8)block(ctx,x(k),0,1,h,bar?"#434b56":Number.isInteger(k)?"#303742":"#252b34");
  }
  if(x(c.length)<w)block(ctx,x(c.length),0,w,h,"#0d0f1388");
  ctx.save();ctx.beginPath();ctx.rect(GUTTER,HEAD,c.length*per-left,h);ctx.clip();
  c.notes.forEach((note,i)=>{
    const n=s.drag?.type==="note" && i===s.note?s.drag.note:note;
    const width=Math.max(3,n.length*per-1),start=x(n.start-c.offset);
    if(start+width<GUTTER||start>w||y(n.pitch)+KEY<HEAD||y(n.pitch)>h)return;
    block(ctx,start,y(n.pitch)+1,width,KEY-2,i===s.note?"#edfffb":t.color);
    block(ctx,start,y(n.pitch)+KEY-3,width*n.velocity/127,2,"#0006");
    if(width>32)text(ctx,pitchName(n.pitch),start+4,y(n.pitch)+11,"#17222b");
  });
  ctx.restore();
  block(ctx,0,0,w,HEAD,"#22272f");
  for(let b=Math.floor(left/per);b<=c.length&&x(b)<w;b++){
    if(per>=30||b%s.doc.song.beats_per_bar===0)text(ctx,String(round(b+c.start)),x(b)+4,15,"#bbc3cf");
  }
  for(let p=0;p<=127;p++){
    if(y(p)>h||y(p)+KEY<HEAD)continue;
    const black=[1,3,6,8,10].includes(p%12);
    block(ctx,0,y(p),GUTTER-2,KEY-1,black?"#343c49":"#bdc6d1");
    if(p%12===0)text(ctx,pitchName(p),20,y(p)+11,"#14232e");
  }
  block(ctx,0,0,GUTTER,HEAD,"#22272f"); text(ctx,"Beat",8,15,"#a8b0bb");
  if(s.beat>=c.start&&s.beat<c.start+c.length)cursor(ctx,x(s.beat-c.start),h);
}
function pointer(e,id) {
  const r=$(id).getBoundingClientRect();
  return [e.clientX-r.left,e.clientY-r.top];
}
function hit(e) {
  const box=$("stTimeline"),[x,y]=pointer(e,"stGrid");
  const at=(box.scrollLeft+x)/scale();
  const t=y<RULER?null:s.doc.song.tracks[Math.floor((box.scrollTop+y-RULER)/ROW)];
  const c=t?.clips.findLast(c=>at>=c.start&&at<c.start+c.length);
  return {at,t,c,y};
}
export function addClip(t=track(), at=s.beat) {
  if(!t)return;
  if(t.instrument==="audio"){ $("stFiles").click();return; }
  const id=key();
  edit({op:"add_clip",track:t.id,values:{id,start:grid(at),length:s.doc.song.beats_per_bar,name:t.name}},{tid:t.id,cid:id});
  s.pane="piano";
}
export function duplicate() {
  const c=clip(); if(!c)return;
  const id=key();
  edit({op:"add_clip",track:s.tid,values:{...c,id,start:round(c.start+c.length)}},{cid:id});
}
function split() {
  const c=clip(), cut=grid(s.beat)-c.start;
  if(cut<=0 || cut>=c.length)return notice("Set the playhead inside the selected clip.");
  const id=key();
  edit([{op:"set_clip",track:s.tid,clip:s.cid,values:{length:cut,fade_out:0}},
    {op:"add_clip",track:s.tid,values:{...c,id,start:c.start+cut,length:c.length-cut,offset:c.offset+cut,fade_in:0}}],{cid:id});
}
export function erase() {
  const c=clip();
  if(!c)return;
  if(s.focus==="note"&&s.note>=0) setClip({notes:c.notes.filter((_,i)=>i!==s.note)});
  else edit({op:"remove_clip",track:s.tid,clip:c.id});
}
function noteHit(e) {
  const [x,y]=pointer(e,"stKeys"), box=$("stRoll"), c=clip();
  const at=(x+box.scrollLeft-GUTTER)/pxNote()+c.offset;
  const pitch=clamp(127-Math.floor((y+box.scrollTop-HEAD)/KEY),0,127);
  const index=c.notes.findLastIndex(n=>n.pitch===pitch&&n.start<=at&&at<n.start+n.length);
  return {x,y,at,pitch,index};
}
export function bindTimeline(){
  const gridView=$("stGrid"),keys=$("stKeys");
  $("stTimeline").onscroll=timeline;
  $("stRoll").onscroll=()=>piano();
  $("stZoom").oninput=timeline;
  $("stSnap").onchange=()=>piano();
  $("stFit").onclick=()=>{ $("stZoom").value=Math.floor(($("stTimeline").clientWidth-10)/Math.max(s.doc.end,4)); $("stTimeline").scrollLeft=0; timeline(); };
  const observer=new ResizeObserver(()=>{ timeline();piano(); });
  observer.observe($("stTimeline"));observer.observe($("stRoll"));
  gridView.onpointerdown=e=>{
    if(e.button!==0||s.writing||s.recording)return;
    const {at,t,c,y}=hit(e);
    s.focus="timeline";
    if(y<RULER){emit("seek",grid(at));return;}
    if(!t)return;
    select(t.id,c?.id);
    if(!c){emit("seek",grid(at));return;}
    gridView.setPointerCapture(e.pointerId);
    s.drag={type:"clip",origin:at,start:c.start,length:c.length,resize:(c.start+c.length-at)*scale()<8};
  };
  gridView.onpointermove=e=>{
    if(!s.doc)return;
    const {at,c,y}=hit(e);
    if(s.drag?.type!=="clip"){
      gridView.style.cursor=y<RULER?"pointer":!c?"crosshair":(c.start+c.length-at)*scale()<8?"ew-resize":"grab";
      return;
    }
    const d=s.drag;
    if(Math.abs(at-d.origin)*scale()<3&&!d.moved)return;
    d.moved=true;
    if(d.resize)d.length=Math.max(snap()||.01,grid(clip().length+at-d.origin));
    else d.start=grid(clip().start+at-d.origin);
    timeline();
  };
  gridView.onpointerup=()=>{
    const d=s.drag; s.drag=null;
    if(d?.type==="clip" && d.moved)setClip({start:d.start,length:d.length});
  };
  gridView.ondblclick=e=>{
    const {at,t,c}=hit(e);
    if(t&&!c)addClip(t,at);
    else if(c){s.pane="piano";emit("select",true);}
  };
  keys.oncontextmenu=e=>e.preventDefault();
  keys.onpointerdown=e=>{
    if(!clip()||s.writing||s.recording)return;
    const c=clip(),{at,pitch,index,x,y}=noteHit(e);
    if(y<HEAD){emit("seek",grid(c.start+at-c.offset));return;}
    if(x<GUTTER){emit("tone",pitch);return;}
    if(at>=c.offset+c.length)return;
    s.focus="note";
    if(e.button===2){ if(index>=0)setClip({notes:c.notes.filter((_,i)=>i!==index)}); return; }
    if(index<0){
      const start=Math.max(c.offset,grid(at-c.offset)+c.offset);
      const length=Math.min(Math.max(snap(),.25),c.length+c.offset-start);
      if(length<=0)return;
      emit("tone",pitch);
      setClip({notes:[...c.notes,{start,length,pitch,velocity:s.velocity}]},c.notes.length);
    } else {
      select(s.tid,s.cid,index);
      const note=c.notes[index];
      keys.setPointerCapture(e.pointerId);
      s.drag={type:"note",at,pitch,note:{...note},resize:(note.start+note.length-at)*pxNote()<7};
      emit("tone",pitch);
    }
  };
  keys.onpointermove=e=>{
    if(!clip())return;
    const {at,pitch,index}=noteHit(e), d=s.drag;
    if(d?.type!=="note"){
      const n=clip().notes[index];
      keys.style.cursor=!n?"crosshair":(n.start+n.length-at)*pxNote()<7?"ew-resize":"grab"; return;
    }
    const n=clip().notes[s.note];
    if(Math.abs(at-d.at)*pxNote()<3&&pitch===d.pitch&&!d.moved)return;
    d.moved=true;
    const c=clip();
    if(d.resize)d.note.length=Math.min(c.offset+c.length-n.start,Math.max(.01,grid(n.length+at-d.at)));
    else {
      d.note.start=clamp(grid(n.start-c.offset+at-d.at)+c.offset,c.offset,c.offset+c.length-.001);
      d.note.pitch=pitch;
    }
    piano();
  };
  keys.onpointerup=()=>{
    const d=s.drag;s.drag=null;
    if(d?.type==="note"&&d.moved)setClip({notes:clip().notes.map((n,i)=>i===s.note?d.note:n)},s.note);
  };
  keys.onpointercancel=gridView.onpointercancel=()=>{s.drag=null;timeline();piano();};
  $("stAddClip").onclick=()=>addClip();
  $("stDuplicate").onclick=duplicate;
  $("stSplit").onclick=split;
  $("stRemove").onclick=()=>{s.focus="timeline";erase();};
  $("stErase").onclick=()=>{s.focus="note";erase();};
  $("stQuantize").onclick=()=>{
    const c=clip();
    if(!snap())return notice("Choose a snap interval first.");
    setClip({notes:c.notes.map(n=>({...n,start:Math.round(n.start/snap())*snap()}))});
  };
  for(const [id,amount] of [["stUp",1],["stDown",-1]])$(id).onclick=()=>setClip({
    notes:clip().notes.map((n,i)=>s.note<0||s.note===i?{...n,pitch:clamp(n.pitch+amount,0,127)}:n)},s.note);
  bindValue($("stVelocity"),$("stVelocityText"),{
    value:s.velocity,label:"Velocity value",preview:n=>{s.velocity=n;},
    commit:velocity=>{
      if(s.note>=0)setClip({notes:clip().notes.map((n,i)=>s.note===i?{...n,velocity}:n)},s.note);
    },
  });
  $("stBpm").onchange=e=>setSong({bpm:+e.target.value});
  $("stMeter").onchange=e=>setSong({beats_per_bar:+e.target.value});
  $("stFrom").onchange=$("stTo").onchange=()=>setSong({loop_start:+$("stFrom").value,loop_end:+$("stTo").value});
  on("time",()=>{
    const box=$("stTimeline"), x=scale()*s.beat;
    if((s.playing||s.recording)&&(x>box.scrollLeft+box.clientWidth||x<box.scrollLeft))box.scrollLeft=Math.max(0,x-20);
    timeline();piano();
  });
}
