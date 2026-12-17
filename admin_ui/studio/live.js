// Preview only. Transport individual post-effect tracks, then mix their stereo
// channels on the Web Audio clock. File exports always go through the host master.
import {s, api, emit, status, projectUrl, versions} from "./model.js";

let stored;
const signature=(doc,range)=>JSON.stringify([doc.id,range,doc.song.bpm,doc.song.tracks.map(
  ({gain_db,pan,mute,solo,name,color,...sound})=>sound
)]);
const db=value=>10**(value/20);

export function reset(doc) {
  if(!doc || !stored || signature(doc,stored.range)!==stored.signature)stored=null;
  return !!stored;
}

export async function prepare(ctx,range,cancelled) {
  const doc=s.doc, song=doc.song, sig=signature(doc,range);
  if(stored?.signature===sig)return stored;
  const start=range.start||0,end=range.end??doc.end;
  const tracks=song.tracks.filter(t=>t.clips.some(c=>c.start<end&&c.start+c.length>start&&
    (c.audio_id||c.events.length||c.notes.some(n=>c.start+n.start-c.offset<end&&c.start+n.start-c.offset+n.length>start))));
  if(!tracks.length)throw new Error("Add notes or audio before enabling live mix.");
  const seconds=(end-start)*60/song.bpm+(range.tail_seconds??s.limits.tail_seconds);
  if(tracks.length*seconds*ctx.sampleRate*8 > 256*1024**2)
    throw new Error("Live mix needs a shorter loop. Set a loop range or turn off Live mix.");
  const buffers=new Map(),peaks={};
  for(const t of tracks){
    status(`Preparing channels · ${buffers.size+1}/${tracks.length}`);
    const res=await api(projectUrl()+"/monitor",{revision:doc.revision,track:t.id,...range},true);
    if(cancelled()||versions(doc)!==versions(s.doc))return;
    peaks[t.id]=JSON.parse(res.headers.get("X-Audio-Metrics")).track_peak_dbfs[t.id];
    buffers.set(t.id,await ctx.decodeAudioData(await res.arrayBuffer()));
    if(cancelled())return;
  }
  s.peaks=peaks;emit("peaks");
  stored={range,signature:sig,buffers,duration:buffers.values().next().value.duration};
  return stored;
}

export function connect(ctx,output,bank,start,offset,loop) {
  const master=ctx.createGain(), limiter=ctx.createDynamicsCompressor(), channels=new Map();
  limiter.threshold.value=-3;limiter.ratio.value=18;limiter.knee.value=1;
  limiter.attack.value=.002;limiter.release.value=.08;
  master.connect(limiter).connect(output);
  for(const [id,buffer] of bank.buffers){
    const src=ctx.createBufferSource(),split=ctx.createChannelSplitter(2),merge=ctx.createChannelMerger(2);
    src.buffer=buffer;src.loop=loop;src.connect(split);
    const gains=[0,1].map(ch=>{
      const gain=ctx.createGain();split.connect(gain,ch);gain.connect(merge,0,ch);return gain.gain;
    });
    merge.connect(master);channels.set(id,{src,gains});
  }
  function update(song,change={},init=false) {
    const adjust=(param,v)=>init?param.setValueAtTime(v,ctx.currentTime):param.setTargetAtTime(v,ctx.currentTime,.012);
    const solo=song.tracks.some(t=>t.solo);
    for(const track of song.tracks){
      const pair=channels.get(track.id);
      if(!pair)continue;
      const t=change.id===track.id?{...track,...change}:track;
      const gain=t.mute||(solo&&!t.solo)?0:db(t.gain_db+18);
      adjust(pair.gains[0],gain*(1-Math.max(0,t.pan)));
      adjust(pair.gains[1],gain*(1+Math.min(0,t.pan)));
    }
    adjust(master.gain,db(change.master_db??song.master_db));
  }
  update(s.doc.song,{},true);
  for(const {src} of channels.values())src.start(start,offset);
  return {update,stop(){
    for(const {src} of channels.values()){src.stop();src.disconnect();}
    master.disconnect();limiter.disconnect();
  }};
}
