import { $, s, on, emit, esc, poll, open, write, setSong, mutate, notice, dialog } from "./model.js";
import { bindPanels } from "./panels.js";
import { bindLayout } from "./layout.js";
import { bindTimeline, duplicate, erase } from "./timeline.js";
import { bindTransport } from "./transport.js";

function list(){
  const options=s.projects.map(p=>new Option((p.shared?"AI · ":"")+p.name,p.id));
  if(!options.length)options.push(new Option("Studio",""));
  $("stProjects").replaceChildren(...options);
  if(s.doc)$("stProjects").value=s.doc.id;
}

function redraw(){
  list();
  const doc=s.doc;
  $("stWelcome").hidden=!!doc;
  $("stWorkspace").hidden=!doc;
  for(const id of ["stRename","stShare","stImport","stExport"])$(id).disabled=!doc;
  $("stUndo").disabled=!doc?.can_undo;
  $("stRedo").disabled=!doc?.can_redo;
  $("stSaved").textContent=doc?`Saved · Rev ${doc.revision} · ${doc.actor}`:"";
  $("stShare").lastElementChild.textContent=doc?.shared?"Shared with AI":"Share with AI";
  $("stShare").setAttribute("aria-pressed",!!doc?.shared);
}

async function newProject(){
  const f=await dialog("New project",`<label>Name<input name="name" required maxlength="96" value="Untitled"></label>
    <label>Template<select name="template"><option value="">Empty arrangement</option><option value="groove">Afterglow · 8 bars</option></select></label>
    <label>Tempo<input name="bpm" type="number" min="20" max="400" value="120" step="any" required></label>
    <p>New projects are private. You can share them with the AI at any time.</p>`,"Create");
  if(f){
    const result=await write("/studio/projects",f.template?{template:"groove"}:{song:{name:f.name,bpm:+f.bpm}});
    if(result&&f.template)await setSong({name:f.name,bpm:+f.bpm});
  }
}

async function rename(){
  const doc=s.doc;
  const pending=dialog("Project details",`<label>Name<input name="name" maxlength="96" required value="${esc(doc.name)}"></label>
    <p>Saved on this host · Revision ${doc.revision}</p><p><button type="button" id="stDelete" class="danger">Delete project</button></p>`,"Rename");
  $("stDelete").onclick=()=>$("stDialog").close("delete");
  const f=await pending;
  if(f)await setSong({name:f.name});
  else if($("stDialog").returnValue==="delete" && await dialog("Delete project?",`<p>Delete “${esc(doc.name)}” including all recordings and edit history? This cannot be undone.</p>`,"Delete project",true))await mutate("/delete");
}

function bind(){
  on("list",list);
  on("document",redraw);
  bindLayout();bindPanels();bindTimeline();bindTransport();
  $("stProjects").onchange=e=>open(e.target.value);
  $("stNew").onclick=$("stBlank").onclick=newProject;
  $("stDemo").onclick=()=>write("/studio/projects",{template:"groove"});
  $("stRename").onclick=rename;
  $("stShare").onclick=async()=>{
    const share=!s.doc.shared;
    if(await dialog(share?"Share with AI?":"Make private?",share?
      "<p>Every invited AI session on this host will be able to read, edit and render this project, including its recordings and history. Use the AI link from Server to connect your agent.</p>":
      "<p>This hides the project from future AI requests. Existing downloads and in-flight renders cannot be recalled.</p>",share?"Share project":"Make private")){
      await mutate("/share",{shared:share});
    }
  };
  $("stUndo").onclick=()=>mutate("/undo");
  $("stRedo").onclick=()=>mutate("/redo");
  $("stDismissNotice").onclick=()=>notice();
  document.addEventListener("keydown",e=>{
    if($("studioView").hidden||!s.doc||$("stDialog").open||e.target.closest("input,select,textarea,.st-divider")||e.repeat)return;
    if(e.code==="Space"){e.preventDefault();$(s.recording?"stStop":"stPlay").click();return;}
    if(s.recording)return;
    if(e.ctrlKey||e.metaKey){
      if(e.code==="KeyZ"||e.code==="KeyY"){
        e.preventDefault();$(e.shiftKey||e.code==="KeyY"?"stRedo":"stUndo").click();
      }else if(e.code==="KeyD"){e.preventDefault();duplicate();}
    }else if(e.code==="Delete"||e.code==="Backspace"){e.preventDefault();erase();}
    else if(e.code==="KeyS")$("stSplit").click();
  });
  $("stWorkspace").addEventListener("click",e=>{
    if(s.recording&&!e.target.closest("#stStop,#stRec,#stClick")){
      e.preventDefault();e.stopPropagation();
    }
  },true);
  setInterval(poll,1600);
}

let init, visible=false;
async function show(){
  if($("studioView").hidden){
    if(visible)emit("hide");
    visible=false;
    return;
  }
  if(!init)init=fetch("/studio-ui/view.html").then(async response=>{
    if(!response.ok)throw new Error("Studio could not load.");
    $("studioView").innerHTML=await response.text();
    bind();redraw();
  });
  try{
    await init;
    if($("studioView").hidden)return;
    visible=true;
    const refresh=poll();
    if(s.doc && !$("studioView").hidden)emit("show",refresh);
    await refresh;
    if(s.doc && !$("studioView").hidden)emit("select",false);
  }catch(e){init=null;$("studioView").textContent=e.message;}
}
document.addEventListener("host-view",show);
show();
