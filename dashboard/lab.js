import {outline,validate} from "./zones.js?v=10";
const get=id=>document.getElementById("lab-"+id);
const risk=label=>String(label||"").startsWith("NO-")||["Fire","Smoke","fire","smoke"].includes(label);
// 与后端 3 类 PPE 权重保持一致：预分析缓存里的反光衣框同样统一忽略
const ignored=label=>label==="Safety Vest"||label==="NO-Safety Vest";
export function createLab(exercise,zones,labels){
  const video=get("video"),canvas=get("view"),ctx=canvas.getContext("2d");
  const source=get("source"),engine=get("engine"),seek=get("seek"),state=get("state");
  const input=document.createElement("canvas"),pixels=input.getContext("2d",{willReadFrequently:true});
  const results=new Map();
  let camera,key,local,busy=false,active=false,running=false,draft=null;
  let ticker,advance,failed=false,serial=0,frames,elapsed=0;
  const cached=()=>engine.value==="cached";
  const threshold=()=>Number(get("threshold").value)/100;
  const position=()=>Math.floor(video.currentTime*2.5+1e-5);
  for(const c of exercise.cameras) source.add(new Option(c.code+" · "+c.name,c.id));
  function controls(){
    const editing=draft!==null,exists=zones.get(key);
    canvas.classList.toggle("editing",editing);
    get("draw").textContent=editing?"取消绘制":exists?"重绘围栏":"绘制围栏";
    get("undo").disabled=!draft?.length;
    get("apply").disabled=!editing;
    get("clear").disabled=!exists||editing;
    get("return").hidden=!local;
    get("example").hidden=!!local||camera.id!=="south"||editing;
    get("play").disabled=editing||failed||video.readyState<2||(!frames&&cached());
    get("play").textContent=running?"Ⅱ 暂停":cached()?"▶ 播放":"▶ 连续分析";
    get("hint").textContent=editing?
      "在检测结果上依次点击至少 3 个顶点，保存后自动闭合。已标 "+draft.length+" 点":
      engine.value==="fire_smoke"?"烟火模型不识别人员，切换到安全防护可检测越界。":
      exists?"围栏已启用 · 播放时人员脚点进入禁区即生成测试告警。":"在右侧检测画面标出禁区，保存后播放视频即可检测越界。";
  }
  function pause(){
    running=false;video.pause();clearInterval(ticker);clearTimeout(advance);
    if(camera) controls();
  }
  function fail(msg,error){
    failed=true;pause();state.textContent=msg;
    if(error) console.error(error);
  }
  function stop(){
    active=false;pause();busy=false;serial++;
    draft=null;
  }
  function encodeFrame(){
    return new Promise((resolve,reject)=>{
      input.toBlob(blob=>blob?resolve(blob):reject(new Error("画面编码失败")),"image/jpeg",0.85);
    });
  }
  async function analyse(id){
    if(busy||failed||!active||video.seeking||video.readyState<2||cached()) return;
    const model=engine.value,tag=model==="helmet"?"ppe":model,size=model==="helmet"?416:320;
    const scale=Math.min(1,640/Math.max(video.videoWidth,video.videoHeight));
    const width=Math.max(1,Math.round(video.videoWidth*scale));
    const height=Math.max(1,Math.round(video.videoHeight*scale));
    input.width=width;input.height=height;
    pixels.drawImage(video,0,0,width,height);
    const token=serial;
    busy=true;
    state.textContent="正在上传服务器分析…";
    try{
      const blob=await encodeFrame();
      if(serial!==token||!active||failed) return;
      const form=new FormData();
      form.append("file",blob,"frame.jpg");
      form.append("imgsz",String(size));
      form.append("conf","0.2");
      const response=await fetch(`/api/models/${encodeURIComponent(tag)}/test`,{method:"POST",body:form});
      let data=null;
      try{data=await response.json();}catch{}
      if(serial!==token||!active||failed) return;
      if(!response.ok){
        const detail=data&&(data.error||data.detail);
        throw new Error(typeof detail==="string"?detail:`服务器推理失败（HTTP ${response.status}）`);
      }
      elapsed=data.ms;
      results.set(id,data.boxes||[]);
      if(!video.seeking) paint();
    }catch(error){
      if(serial===token) fail("服务器推理失败",error&&error.message?error.message:error);
    }finally{
      if(serial===token) busy=false;
    }
  }
  function next(){
    if(!running||cached()||video.seeking) return;
    const t=(position()+1)/2.5;
    if(t>=video.duration) return pause();
    video.currentTime=t;
  }
  function paint(){
    if(!active||failed||video.readyState<2||video.seeking) return;
    const w=canvas.width,h=canvas.height,id=position();
    ctx.drawImage(video,0,0,w,h);
    seek.value=video.currentTime;
    get("time").textContent=video.currentTime.toFixed(1)+" / "+video.duration.toFixed(1)+" 秒";
    if(cached() && frames) results.set(id,frames[id]||[]);
    const all=results.get(id);
    if(!all && !cached()) analyse(id);
    const boxes=(all||[]).filter(b=>b[1]>=threshold());
    const counts={};
    for(const [label,conf,x,y,bw,bh] of boxes){
      counts[label]=(counts[label]||0)+1;
      if(!get("boxes").checked) continue;
      const color={Person:"#3b82f6",Hardhat:"#22c55e","NO-Hardhat":"#ef4444"}[label]||(risk(label)?"#ff916c":"#5bffd0");
      ctx.strokeStyle=color;ctx.lineWidth=2.5;ctx.strokeRect(w*x,h*y,bw*w,bh*h);
      ctx.font="bold 16px sans-serif";
      const title=(labels[label]||label)+" "+Math.round(conf*100)+"%";
      const length=ctx.measureText(title).width+10;
      const top=Math.max(0,h*y-22),left=Math.min(x*w,w-length);
      ctx.fillStyle="#051525de";ctx.fillRect(left,top,length,21);
      ctx.fillStyle=color;ctx.fillText(title,left+5,top+16);
    }
    // 已取消人员越界：实验室只画检测框，不执行围栏判定
    const occupied=false;
    if(draft) outline(canvas,draft,true);
    if(all){
      state.textContent=(occupied?"禁区有人 · ":"")+(cached()?"预分析 · 2.5 帧/秒":"服务器推理 · "+elapsed+" ms");
      if(!cached()&&running){clearTimeout(advance);advance=setTimeout(next,Math.max(35,400-elapsed));}
    }
    get("save").disabled=!results.size;
    const stats=get("counts");
    stats.replaceChildren();
    if(!boxes.length) stats.textContent=all?"没有达到阈值的目标":"等待检测结果";
    for(const [label,num] of Object.entries(counts)){
      const chip=document.createElement("span"),b=document.createElement("b");
      if(risk(label)) chip.className="risk";
      chip.textContent=labels[label]||label;
      b.textContent=num;chip.append(b);stats.append(chip);
    }
  }
  function reset(){
    stop();active=true;failed=false;frames=null;results.clear();
    const token=serial;
    key=local?local.url:camera.id;
    source.value=camera.id;
    engine.options[0].disabled=!!local;
    get("name").textContent=local?local.name:camera.name+" · CMOT "+camera.clip;
    get("name").title=get("name").textContent;
    get("counts").textContent="";
    get("save").disabled=true;
    state.textContent="正在载入…";
    if(cached()){
      fetch(camera.tracks).then(r=>r.json()).then(value=>{
        if(token!==serial) return;
        frames=value.map(list=>Array.isArray(list)?list.filter(box=>!ignored(box[0])):[]);
        controls();paint();
      }).catch(e=>{if(token===serial) fail("预分析数据加载失败",e);});
    }
    video.src=local?.url||camera.video;
    video.load();
    ctx.clearRect(0,0,canvas.width,canvas.height);
    controls();
  }
  video.onloadeddata=()=>{
    if(!active) return;
    canvas.width=1056;canvas.height=Math.round(1056*video.videoHeight/video.videoWidth);
    seek.max=video.duration;
    controls();paint();
  };
  video.onerror=()=>{if(active) fail("视频无法解码，请换用 MP4 或 WebM");};
  video.onseeked=paint;
  video.onended=()=>{pause();paint();};
  get("play").onclick=async()=>{
    if(running) return pause();
    if(video.ended||(!cached() && (position()+1)/2.5>=video.duration)) video.currentTime=0;
    running=true;controls();
    if(cached()){
      ticker=setInterval(paint,65);
      try{await video.play();}catch(e){if(e.name!=="AbortError") fail("无法播放视频",e);}
    }else paint();
  };
  seek.oninput=()=>{pause();video.currentTime=cached()?+seek.value:Math.floor(+seek.value*2.5)/2.5;};
  get("boxes").onchange=paint;
  get("threshold").oninput=e=>{get("percent").textContent=e.target.value+"%";paint();};
  function edit(points){pause();draft=points;controls();paint();}
  get("draw").onclick=()=>edit(draft?null:[]);
  get("example").onclick=()=>edit([[.29,.49],[.45,.49],[.45,.72],[.29,.72]]);
  canvas.onclick=e=>{
    if(!draft) return;
    const rect=canvas.getBoundingClientRect();
    draft.push([(e.clientX-rect.left)/rect.width,(e.clientY-rect.top)/rect.height]);
    controls();paint();
  };
  get("undo").onclick=()=>{draft.pop();controls();paint();};
  get("apply").onclick=()=>{
    const error=validate(draft);
    if(error){get("hint").textContent=error;return;}
    zones.set(key,draft);edit(null);
  };
  get("clear").onclick=()=>{zones.set(key,null);edit(null);};
  function dropLocal(){
    if(!local) return;
    URL.revokeObjectURL(local.url);zones.set(local.url,null);local=null;
  }
  get("return").onclick=()=>source.onchange();
  source.onchange=()=>{
    dropLocal();engine.value="cached";
    camera=exercise.cameras.find(c=>c.id===source.value);
    history.replaceState(null,"","#lab/"+camera.id);
    reset();
  };
  engine.onchange=reset;
  get("file-btn").onclick=()=>get("file").click();
  get("file").onchange=e=>{
    const file=e.target.files[0];
    if(!file) return;
    dropLocal();local={url:URL.createObjectURL(file),name:file.name};
    e.target.value="";
    if(cached()) engine.value="helmet";
    reset();
  };
  get("save").onclick=()=>{
    const data={source:get("name").textContent,camera:camera.code,method:engine.value,threshold:threshold(),
      zone:zones.get(key),format:["class","confidence","x","y","width","height"],
      samples:[...results].sort((a,b)=>a[0]-b[0]).map(([id,list])=>({seconds:id/2.5,boxes:list.filter(b=>b[1]>=threshold())}))};
    const link=document.createElement("a");
    link.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
    link.download="检测结果-"+camera.code+".json";link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  };
  function show(channel){
    const next=exercise.cameras.find(c=>c.id===channel)||camera||exercise.cameras[1];
    if(next===camera&&!failed&&video.readyState>=2&&(!cached()||frames)){
      active=true;controls();paint();return;
    }
    if(next===camera&&local) return reset();
    dropLocal();camera=next;engine.value="cached";reset();
  }
  return {show,stop};
}
