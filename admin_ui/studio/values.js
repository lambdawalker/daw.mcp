import {clamp, round} from "./model.js";

// A drag previews continuously. A typed value takes effect once, on commit.
export function bindValue(slider, field, {value, label, preview, commit}) {
  const {min,max}=slider, step=slider.step||"1";
  function position(n) {
    // Preserve entries between the slider's normal ticks, e.g. -3.25 dB.
    slider.value=n;
    if (slider.valueAsNumber!==n) {
      slider.step="any";
      slider.value=n;
    }
    if (field) field.value=n;
  }
  position(value);
  slider.oninput=()=>{
    slider.step=step;
    if (field) field.value=slider.value;
    preview?.(slider.valueAsNumber);
  };
  slider.onchange=()=>commit(slider.valueAsNumber);
  if (!field) return;

  const integer=step==="1";
  Object.assign(field,{type:"number",required:true,min,max,step:integer?"1":"any",
    inputMode:integer?"numeric":"decimal",title:label+" · "+min+" to "+max});
  field.classList.add("st-value");
  if (!field.id) field.id="value-"+slider.id;
  field.setAttribute("aria-label",label);
  let original;
  field.onfocus=()=>{
    original=field.value;
    field.select();
  };
  field.onkeydown=e=>{
    if (e.key==="Escape") {
      e.preventDefault();
      field.value=original;
      field.blur();
    } else if (e.key==="Enter") {
      e.preventDefault();
      if (field.reportValidity()) field.blur();
    } else if (e.key==="ArrowUp" || e.key==="ArrowDown") {
      e.preventDefault();
      const current=Number.isFinite(field.valueAsNumber)?field.valueAsNumber:+original;
      field.value=clamp(round(current+(e.key==="ArrowUp"?1:-1)*step),+min,+max);
      field.select();
    }
  };
  field.onblur=()=>{
    if (!field.validity.valid || field.valueAsNumber===+original) {
      field.value=original;
      return;
    }
    const n=field.valueAsNumber;
    position(n);
    preview?.(n);
    commit(n);
  };
}
