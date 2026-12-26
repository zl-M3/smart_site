import {renderCharts,workbook} from "./reports.js?v=9";
const sharedModelPage = location.pathname === "/model-check";
const THRESHOLD_KEYS={ppe:["ppe"],fire_smoke:["fire","smoke"],equipment:["equipment"]};
let thresholdState=await loadThresholds();
async function loadThresholds(){
  try{
    const response=await fetch("/api/config/thresholds",{cache:"no-store"});
    return response.ok?await response.json():null;
  }catch{return null;}
}
async function putThresholds(key,value){
  const names=THRESHOLD_KEYS[key];
  if(!names) return null;
  const body={};
  for(const name of names) body[name]=Number(Number(value).toFixed(2));
  try{
    const response=await fetch("/api/config/thresholds",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    if(!response.ok) return null;
    thresholdState=await response.json();
    return thresholdState;
  }catch{return null;}
}
function thresholdFor(key,fallback){
  if(!thresholdState) return fallback;
  if(key==="ppe") return thresholdState.ppe===undefined?fallback:Number(thresholdState.ppe);
  if(key==="fire_smoke") return thresholdState.fire===undefined?fallback:Math.max(Number(thresholdState.fire),Number(thresholdState.smoke));
  if(key==="equipment") return thresholdState.equipment===undefined?fallback:Number(thresholdState.equipment);
  return fallback;
}
const select = (selector) => document.querySelector(selector);
const byId = (id) => document.getElementById(id);
const routes = {
  overview: ["总览", "工地安全总览"],
  monitor: ["AI 监控", "现场 AI 监控"],
  connect: ["接入", "摄像头接入"],
  events: ["告警中心", "告警中心"],
  models: ["模型管理", "检测模型"],
};
const models = [
  ["ppe", "安全帽检测", "安全帽、未戴帽与人员识别", "PPE"],
  ["fire_smoke", "烟火检测", "火焰和烟雾目标识别", "FIRE"],
  ["equipment", "设备检测", "施工机械与设备目标识别", "EQUIP"],
];
const modelStates = {ready:"已就绪", disabled:"未启用", error:"加载异常", waiting:"等待启动"};
const closureStates = {unprocessed:"待处理",processing:"处理中",closed:"已闭环"};
const alertTypes = {ZONE_OUT:"人员越界",PPE_NO_HARDHAT:"未佩戴安全帽",PPE_NO_SAFETY_VEST:"未穿反光衣",EQUIPMENT_NEAR:"人机接近（画面估算）",FIRE_SMOKE:"烟火告警"};
// 3 类 PPE 权重不再产生反光衣告警；仅保留历史告警与类别名称的翻译，不提供筛选入口
const hiddenAlertTypes = new Set(["PPE_NO_SAFETY_VEST"]);
const classNames = {
  Hardhat:"已佩戴安全帽","NO-Hardhat":"未佩戴安全帽",Person:"人员",
  "Safety Vest":"已穿反光衣","NO-Safety Vest":"未穿反光衣",
  Fire:"火焰",Smoke:"烟雾",fire:"火焰",smoke:"烟雾",distractor:"干扰项",
  bull_dozer:"推土机",dump_truck:"自卸卡车",excavator:"挖掘机",
  front_end_loader:"轮式装载机",grader:"平地机",light_vehicle:"小型车辆",
  person:"人员",truck:"货车",concrete_mixer:"混凝土搅拌车",
};
const count = new Intl.NumberFormat("zh-CN");
const clock = new Intl.DateTimeFormat("zh-CN", { hour12:false, hour:"2-digit", minute:"2-digit", second:"2-digit" });
const date = new Intl.DateTimeFormat("zh-CN", { month:"2-digit", day:"2-digit", hour12:false, hour:"2-digit",minute:"2-digit",second:"2-digit" });
const dialog = byId("evidence-dialog");
const form = byId("closure-form");
const pageSize = 12;
let page = "overview";
let eventOffset = 0;
let eventSequence = 0;
let selectedEvent = null;
let currentFrame = "";
let polling = false;
let lastModels;
let selectedCamera;
let latest = {};
const CAMERA_ANCHORS=[[421,630,12],[993,416,60],[1380,548,12]];
function cameraFromInfo(info,index){
  return {
    id:info.id,
    code:info.code||`P${index+1}`,
    name:info.name||info.id,
    anchor:info.anchor||CAMERA_ANCHORS[index%CAMERA_ANCHORS.length],
    source:info.source||"",
    paused:info.paused,
    live:info.live||{},
    latest_image_url:info.latest_image_url||info.live?.latest_image_url||"",
  };
}
let cameras;
let cameraLimit=3;
{
  let entries=[];
  try{
    const response=await fetch("/api/cameras",{cache:"no-store"});
    if(response.ok){
      const data=await response.json();
      entries=data.cameras||[];
      cameraLimit=data.max_cameras||3;
    }
  }catch{}
  cameras=entries.length?entries.map(cameraFromInfo):[cameraFromInfo({id:"main",name:"主监控",code:"P1",live:{}},0)];
}
const menu = byId("presentation-menu");
const drawer = byId("menu-drawer");
const menuToggle = byId("menu-toggle");
const shade = byId("menu-shade");
let scene;
const cameraById=id=>cameras.find(camera=>camera.id===id);
const cameraLabel=event=>{const camera=relatedCamera(event); return camera?.name||sourceOf(event.source,event.mode);};
let runtime={},lastReport=0,reportRows=[],reportBusy=false;
let pendingLocation="";
const hud=byId("site-scene");
const layout=matchMedia("(max-width: 1040px), (max-height: 540px)");
function panels(open){
  hud.classList.toggle("expanded",open);
  byId("panel-toggle").textContent=open?"隐藏面板":"显示面板";
  byId("panel-toggle").setAttribute("aria-pressed",String(open));
  requestAnimationFrame(()=>{scene?.resize();updateReport();});
}
function setupControls(){
    select(".video-tools").hidden=true;
    byId("video-stats").hidden=true;
  for(const [key,label] of Object.entries(alertTypes)) if(!hiddenAlertTypes.has(key)) byId("event-type").add(new Option(label,key));
  if(cameras.length>1) for(const camera of cameras) byId("event-camera").add(new Option(camera.name,camera.id));
  for(const id of ["event-date","event-type","event-camera"]) byId(id).onchange=()=>{eventOffset=0;loadEvents();};
  byId("export").onclick=exportAlerts;
  for(const close of document.querySelectorAll("[data-dismiss]")) close.onclick=()=>close.closest("dialog").close();
  panels(!layout.matches);
  layout.onchange=()=>panels(!layout.matches);
  byId("panel-toggle").onclick=()=>panels(!hud.classList.contains("expanded"));
  byId("rotate").onclick=()=>scene?.auto();
  for(const preset of ["front","aerial","panorama"]) byId(preset).onclick=()=>scene?.[preset]();
  byId("light").onclick=()=>{
    const day=hud.classList.toggle("day");
    byId("light").textContent=day?"夜间":"日间";
    scene?.daylight(day);
  };
  const preview=byId("pin-preview");
  let clickTimer;
  for(const pin of document.querySelectorAll(".camera-pin")){
    const camera=cameraById(pin.dataset.camera);
    pin.title="单击查看监控，双击定位";
    pin.addEventListener("click",e=>{
      if(!scene || e.ctrlKey || e.metaKey || !e.detail) return;
      e.preventDefault();
      clearTimeout(clickTimer);
      preview.hidden=true;
      if(e.detail>1) locate(camera.id);
      else clickTimer=setTimeout(()=>location.hash="monitor/"+camera.id,300);
    });
    pin.onmouseenter=()=>{
      const url=camera.image||localMedia(latest.latest_image_url);
      if(!url) return;
      preview.querySelector("img").src=url;
      preview.querySelector("span").textContent=camera.name+" · "+(camera.image?"演示预览":isOnline(latest)?"监控快照":"离线画面");
      const rect=pin.getBoundingClientRect();
      preview.hidden=false;
      preview.style.left=Math.max(4,Math.min(innerWidth-224,rect.left+rect.width/2-110))+"px";
      preview.style.top=(rect.top>170?rect.top-163:rect.bottom+16)+"px";
    };
    pin.onmouseleave=()=>preview.hidden=true;
  }
}
const popup=byId("alert-focus"),follow=byId("follow"),previewVideo=byId("alert-video");
let pendingAlert,knownEvents;
function hideAlert(){
  popup.hidden=true;
  document.body.classList.remove("alert-open");
  delete byId("alert-photo").dataset.liveUrl;
  previewVideo.pause();
  previewVideo.removeAttribute("src");
  previewVideo.load();
}
function setFollow(enabled){
  follow.setAttribute("aria-pressed",String(enabled));
  follow.textContent="告警联动 · "+(enabled?"开":"关");
}
follow.onclick=()=>setFollow(follow.getAttribute("aria-pressed")!=="true");
byId("alert-close").onclick=hideAlert;
function reveal(event){
  const camera=relatedCamera(event);
  if(!camera) return openEvidence(event);
  hideAlert();
  const image=byId("alert-photo");
  // 小监控优先显示对应机位的实时画面（监控缩小版）；“查看证据”仍打开告警时刻的证据图
  const liveUrl=localMedia(camera.latest_image_url||camera.live?.latest_image_url)||localMedia(latest.latest_image_url);
  const snapshot=liveUrl||localMedia(event.snapshot_url);
  image.hidden=!snapshot;
  if(liveUrl) image.dataset.liveUrl=liveUrl;
  else delete image.dataset.liveUrl;
  if(snapshot) image.src=snapshot;
  else image.removeAttribute("src");
  byId("alert-title").textContent=nameOf(event)+" · "+camera.name;
  byId("alert-meta").textContent=(event.localVideo?"本地测试":"现场告警")+" · "+timeText(event.timestamp)+" · "+confidenceText(event.conf);
  byId("alert-detail").onclick=()=>{previewVideo.pause();openEvidence(event);};
  const back=byId("alert-back");
  back.textContent="查看监控";
  back.href="#monitor/"+camera.id;
  back.onclick=()=>{pendingAlert=event;};
  popup.hidden=false;
  document.body.classList.add("alert-open");
}
function focusAlert(event){
  const camera=relatedCamera(event);
  if(!camera) return openEvidence(event);
  if(page==="monitor"){
    // 已在监控页时只更新告警弹窗，不能调用 locate 跳回总览
    pendingAlert=null;
    reveal(event);
    return;
  }
  if(page!=="overview") pendingAlert=event;
  else reveal(event);
  locate(camera.id);
}
function newAlarm(event){
  if(!event||follow.getAttribute("aria-pressed")!=="true"||dialog.open||document.querySelector("dialog[open]")) return;
  if(!["overview","monitor"].includes(page)) return;
  if(document.fullscreenElement?.classList.contains("video-tile")) document.exitFullscreen().catch(()=>{});
  focusAlert(event);
}
function checkLiveAlerts(items){
  const current=new Set(items.map(e=>e.event_id).filter(Boolean));
  if(knownEvents){
    const fresh=items.find(e=>e.event_id&&!knownEvents.has(e.event_id)&&e.closure_status!=="closed"&&relatedCamera(e));
    newAlarm(fresh);
    for(const id of current) knownEvents.add(id);
    while(knownEvents.size>512) knownEvents.delete(knownEvents.values().next().value);
  }else knownEvents=current;
}

function locate(id){
  if(layout.matches) panels(false);
  pendingLocation=id;
  if(page!=="overview") location.hash="overview";
  else applyLocation();
}
function applyLocation(){
  if(!scene || !pendingLocation) return;
  scene.locate(pendingLocation);
  for(const pin of document.querySelectorAll(".camera-pin")) pin.classList.toggle("located",pin.dataset.camera===pendingLocation);
  pendingLocation="";
}
function relatedCamera(event){
  const source=String(event.source||"");
  const matched=cameras.find(camera=>camera.id===source || camera.live?.source===source || (camera.source && String(camera.source)===source));
  if(matched) return matched;
  if(cameras.length===1 && (source==="camera:0" || source===cameras[0].id)) return cameras[0];
  return undefined;
}
function metrics(today){
  const online=cameras.filter(camera=>isOnline(camera.live||{})).length;
  const total=(cameras.length||1);
  const livePerson=cameras.reduce((sum,camera)=>sum+Number(camera.live?.current_counts?.Person||0),0);
  const people=(cameras.length?livePerson:latest.current_counts?.Person);
  const data=[["在线机位",online+" / "+total],["检测人数",numberText(people)],["今日告警",numberText(today)],["模型就绪",models.filter(([key])=>runtime[key]?.state==="ready").length+" / 3"]];
  byId("metrics").replaceChildren(...data.map(([label,value])=>{
    const item=el("div");
    item.append(el("small",label),el("strong",value));
    return item;
  }));
}
function updateDashboard(items,data){
  runtime=data;
  const modelRows=models.map(([key,name])=>{
    const row=el("div",name);
    const state=data[key]?.state||"waiting";
    row.dataset.state=state;
    row.append(el("span",modelStates[state]||"等待启动"));
    return row;
  });
  byId("hud-models").replaceChildren(...modelRows);
  const list=byId("hud-events");
  list.replaceChildren();
  for(const event of items.slice(0,3)){
    const camera=relatedCamera(event);
    const button=el("button");
    button.dataset.state=event.closure_status;
    button.append(el("strong",nameOf(event)),el("time",timeText(event.timestamp)),el("small",(camera?.name||cameraLabel(event))+" · "+(camera?"定位机位 ↗":"查看证据 ↗")));
    button.onclick=()=>camera?focusAlert(event):openEvidence(event);
    list.append(button);
  }
  if(!items.length) list.append(el("p","暂无告警","empty"));
  for(const pin of document.querySelectorAll(".camera-pin")){
    const id=pin.dataset.camera;
    const warning=items.some(event=>event.closure_status==="unprocessed"&&relatedCamera(event)?.id===id);
    const camera=cameras.find(item=>item.id===id);
    pin.dataset.state=warning?"alarm":isOnline(camera?.live||{})?"normal":"offline";
  }
  updateReport();
}
function eventParams(){
  const params=new URLSearchParams();
  for(const key of ["type","camera","filter"]){
    const value=byId("event-"+key).value;
    if(value) params.set(({type:"type",camera:"source",filter:"closure_status"})[key],value);
  }
  const date=byId("event-date").value;
  if(date){
    params.set("start",new Date(date+"T00:00:00").toISOString());
    params.set("end",new Date(date+"T23:59:59.999").toISOString());
  }
  return params;
}
async function readAlerts(params){
  return fetchJSON("/api/alerts?"+params);
}
async function allAlerts(filters){
  const params=new URLSearchParams(filters);
  params.set("limit","200");
  const rows=[];
  while(true){
    params.set("offset",rows.length);
    const result=await readAlerts(params);
    rows.push(...result.items);
    if(!result.items.length || rows.length>=result.total) break;
  }
  return rows;
}
async function summary(params){
  const filters=new URLSearchParams(params);
  filters.delete("closure_status");
  return fetchJSON("/api/alerts/summary?"+filters);
}
async function updateReport(){
  if(reportBusy||!["overview","events"].includes(page)) return;
  const days=Array.from({length:7},(_,i)=>{
    const date=new Date();
    date.setHours(0,0,0,0);
    date.setDate(date.getDate()+i-6);
    return date;
  });
  reportBusy=true;
  try{
    if(Date.now()-lastReport>30000){
      reportRows=await allAlerts({start:days[0].toISOString()});
      lastReport=Date.now();
      for(const {source} of reportRows){
        const select=byId("event-camera");
        if(source&& !Array.from(select.options).some(opt=>opt.value===source)){
          const camera=cameras.find(item=>item.id===source||item.live?.source===source);
          select.add(new Option(camera?.name||sourceOf(source),source));
        }
      }
    }
    metrics(renderCharts(reportRows,days,nameOf));
  }catch{
    metrics(null);
    byId("compare").textContent="统计暂不可用";
  }finally{reportBusy=false;}
}
async function exportAlerts(){
  const button=byId("export");
  button.disabled=true;
  try{
    const rows=await allAlerts(eventParams());
    const data=[["数据来源","告警类型","机位","发生时间","置信度","状态","处置人","备注"]];
    for(const item of rows) data.push(["业务记录",nameOf(item),cameraLabel(item),new Date(item.timestamp).toLocaleString(),confidenceText(item.conf),closureStates[item.closure_status],item.closure_operator,item.closure_note]);
    const link=el("a");
    link.href=URL.createObjectURL(workbook(data));
    link.download="告警记录.xlsx";
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),20000);
  }catch{byId("events-message").hidden=false;byId("events-message").textContent="导出失败，请重试";}
  finally{button.disabled=false;}
}
function showHistory(event){
  const timeline=byId("timeline");
  timeline.replaceChildren();
  const camera=relatedCamera(event);
  if(camera){
    const locateButton=el("button","沙盘定位","control compact");
    locateButton.onclick=()=>{dialog.close();focusAlert(event);};
    timeline.append(locateButton);
  }
  const items=event.timeline||[{time:event.timestamp,text:"触发告警"}];
  if(!event.timeline&&event.closure_updated_at) items.push({time:event.closure_updated_at,text:closureStates[event.closure_status]+" · "+event.closure_operator});
  for(const item of items) timeline.append(el("p",timeText(item.time,date)+"　"+item.text));
}
const IMAGE_TEST_KEYS=new Set(["ppe","fire_smoke","equipment"]);
const IMAGE_TEST_SIZES={ppe:416,fire_smoke:320,equipment:320};
const EQUIPMENT_TEST_COLORS={bull_dozer:"#f59e0b",dump_truck:"#22d3ee",excavator:"#facc15",front_end_loader:"#e879f9",grader:"#a3e635",light_vehicle:"#2dd4bf",truck:"#fb923c",concrete_mixer:"#f472b6"};
function makeImageTestButton(title,key,getThreshold){
  if(!IMAGE_TEST_KEYS.has(key)) return null;
  const test=el("button","图片测试","control");
  test.onclick=()=>{
    const picker=byId("test-file"),canvas=byId("test-picture"),result=byId("test-result");
    const dialog=byId("model-test");
    byId("helmet-hires-option").hidden=key!=="ppe";
    picker.value="";
    canvas.hidden=true;
    result.textContent=title+" · 请选择图片上传本机服务端推理（真实 PyTorch 权重与 runtime.yaml 阈值）";
    let token=0;
    picker.onchange=async()=>{
      const file=picker.files[0];
      if(!file) return;
      const current=++token;
      let bitmap=null;
      try{
        bitmap=await createImageBitmap(file);
        if(!dialog.open||current!==token){bitmap.close();return;}
        const previewWidth=Math.min(960,bitmap.width);
        const previewHeight=Math.max(1,Math.round(previewWidth*bitmap.height/bitmap.width));
        canvas.width=previewWidth;canvas.height=previewHeight;
        canvas.hidden=false;
        const ctx=canvas.getContext("2d");
        ctx.drawImage(bitmap,0,0,previewWidth,previewHeight);
        const threshold=getThreshold();
        result.textContent=title+" · 正在上传本机服务端并推理…";
        const form=new FormData();
        form.append("file",file,file.name||"image.jpg");
        form.append("imgsz",String(key==="ppe" && byId("helmet-hires").checked ? 640 : (IMAGE_TEST_SIZES[key]||320)));
        form.append("conf",String(threshold));
        const response=await fetch(`/api/models/${encodeURIComponent(key)}/test`,{method:"POST",body:form});
        let data=null;
        try{data=await response.json();}catch{}
        if(!response.ok){
          const detail=data&&(data.error||data.detail);
          throw new Error(typeof detail==="string"?detail:detail?JSON.stringify(detail):`服务端推理失败（HTTP ${response.status}）`);
        }
        if(current!==token||!dialog.open) return;
        const boxes=(data.boxes||[]).filter(box=>box[1]>=threshold);
        for(const [label,conf,x,y,bw,bh] of boxes){
          const normalized=String(label||"").toLowerCase();
          const risk=String(label||"").startsWith("NO-")||normalized==="fire"||normalized==="smoke";
          const color={Person:"#3b82f6",Hardhat:"#22c55e","NO-Hardhat":"#ef4444"}[label]||EQUIPMENT_TEST_COLORS[label]||(risk?"#ff916c":"#5bffd0");
          ctx.strokeStyle=color;ctx.lineWidth=2.5;
          ctx.strokeRect(previewWidth*x,previewHeight*y,previewWidth*bw,previewHeight*bh);
          const caption=(classNames[label]||label)+" "+Math.round(conf*100)+"%";
          ctx.font="bold 16px sans-serif";
          const length=ctx.measureText(caption).width+12;
          const top=Math.max(0,previewHeight*y-24),left=Math.min(previewWidth*x,previewWidth-length);
          ctx.fillStyle="#051525de";ctx.fillRect(left,top,length,22);
          ctx.fillStyle=color;ctx.fillText(caption,left+6,top+16);
        }
        result.textContent=`${title} · 服务器推理 · 阈值 ${confidenceText(threshold)} · ${boxes.length?`检测到 ${boxes.length} 个目标`:"未检测到达到阈值的目标"} · ${data.ms} ms`;
      }catch(error){
        if(current===token) result.textContent="图片测试失败："+(error&&error.message?error.message:"请更换图片重试");
      }finally{
        bitmap?.close();
      }
    };
    dialog.showModal();
  };
  return test;
}

const EVAL_KEYS=new Set(["ppe","fire_smoke","equipment"]);
const evalState={modelKey:"",title:"",files:[],zip:null,busy:false,token:0};
function evalPct(value){
  if(value===null||value===undefined||!Number.isFinite(Number(value))) return "—";
  return (Number(value)*100).toFixed(1)+"%";
}
function evalNumber(value,digits=2){
  if(value===null||value===undefined||!Number.isFinite(Number(value))) return "—";
  return Number(value).toFixed(digits);
}
function updateEvalSelection(){
  const state=evalState, info=byId("eval-file-info");
  const images=state.files.filter(file=>/\.(jpe?g|png|bmp|webp)$/i.test(file.name));
  const labels=state.files.filter(file=>/\.txt$/i.test(file.name));
  const yamls=state.files.filter(file=>/\.ya?ml$/i.test(file.name));
  const totalBytes=state.zip?state.zip.size:state.files.reduce((sum,file)=>sum+file.size,0);
  const maxBytes=300*1024*1024;
  let ok=false, text="尚未选择验证集";
  if(state.zip){
    const mb=(state.zip.size/1048576).toFixed(1);
    text=`已选择 ZIP：${state.zip.name}（${mb} MB）`;
    ok=state.zip.size>0 && state.zip.size<=maxBytes;
    if(!ok) text+=" · 超过 300 MB 限制或文件为空";
  }else if(state.files.length){
    const mb=(totalBytes/1048576).toFixed(1);
    if(!images.length){
      text=`已选择 ${state.files.length} 个文件，但未发现图片（jpg / png / bmp / webp）`;
    }else{
      text=`已选择 ${images.length} 张图片 · ${labels.length} 个标签`+(yamls.length?` · ${yamls.length} 个 YAML`:"")+` · 合计 ${mb} MB`;
      ok=images.length<=300 && totalBytes<=maxBytes;
      if(images.length>300) text+=" · 超过单次 300 张上限";
      else if(totalBytes>maxBytes) text+=" · 超过 300 MB 限制";
      else if(!labels.length) text+=" · 未发现 .txt 标签，将仅返回处理速度";
    }
  }
  info.textContent=text;
  byId("eval-run").disabled=!ok||state.busy;
}
function setEvalBusy(busy){
  evalState.busy=busy;
  for(const id of ["eval-folder","eval-zip","eval-size"]) byId(id).disabled=busy;
  updateEvalSelection();
  if(busy) byId("eval-run").disabled=true;
}
function openEvalDialog(title,key){
  if(!EVAL_KEYS.has(key)) return;
  const state=evalState;
  state.modelKey=key; state.title=title; state.files=[]; state.zip=null; state.busy=false; state.token++;
  byId("eval-title").textContent="验证集评估 · "+title;
  for(const id of ["eval-folder","eval-zip"]) byId(id).value="";
  byId("eval-size").disabled=false; byId("eval-size").value="320";
  byId("eval-status").textContent="";
  const results=byId("eval-results");
  results.replaceChildren(); results.hidden=true;
  updateEvalSelection();
  const dialog=byId("model-eval");
  if(!dialog.open) dialog.showModal();
}
function makeEvalButton(title,key){
  if(!EVAL_KEYS.has(key)) return null;
  const button=el("button","验证集评估","control");
  button.type="button";
  button.title="上传 YOLO 验证集，评估 mAP 与单张处理速度";
  button.onclick=()=>openEvalDialog(title,key);
  return button;
}
function renderEvalResults(data){
  const root=document.createElement("div");
  root.style.display="grid";
  root.style.gap="12px";
  const warnings=data.warnings||[];
  for(const warning of warnings){
    const note=document.createElement("p");
    note.className="eval-warning";
    note.textContent=warning;
    root.append(note);
  }
  const metrics=document.createElement("div");
  metrics.className="eval-grid";
  const items=[
    ["mAP@0.5",evalPct(data.map50)],
    ["mAP@0.5:0.95",evalPct(data.map50_95)],
    ["Precision",evalPct(data.precision)],
    ["Recall",evalPct(data.recall)],
    ["单张处理耗时",data.speed?evalNumber(data.speed.total_ms)+" ms":"—"],
    ["处理速度",data.speed?evalNumber(data.speed.fps,1)+" FPS":"—"],
  ];
  for(const [name,value] of items){
    const box=document.createElement("div");
    box.className="eval-metric"+(name.includes("耗时")||name.includes("速度")?" speed":"");
    const label=document.createElement("span"); label.textContent=name;
    const strong=document.createElement("strong"); strong.textContent=value;
    box.append(label,strong);
    metrics.append(box);
  }
  root.append(metrics);
  const speed=data.speed||{};
  const settings=data.settings||{};
  const meta=document.createElement("p");
  meta.className="eval-sub";
  meta.textContent=`验证集 ${data.images??0} 张（有标签 ${data.labeled_images??0} 张） · 标注框 ${data.instances??0} 个 · 预测框 ${data.predictions??0} 个 · 模型 ${data.model||""} · ${String(settings.device||"cpu").toUpperCase()} · imgsz ${settings.imgsz??"—"}`;
  const speedNote=document.createElement("p");
  speedNote.className="eval-sub";
  speedNote.textContent=`速度拆分：预处理 ${evalNumber(speed.preprocess_ms)} ms · 推理 ${evalNumber(speed.inference_ms)} ms · 后处理 ${evalNumber(speed.postprocess_ms)} ms（已排除模型加载与首帧预热；标准评估阈值 conf=${settings.conf??"—"} / iou=${settings.iou??"—"}）`;
  root.append(meta,speedNote);
  const table=document.createElement("table");
  table.className="eval-table";
  const thead=document.createElement("thead");
  const headRow=document.createElement("tr");
  for(const text of ["类别","标注数","预测数","AP@0.5","AP@0.5:0.95","Precision","Recall"]){
    const th=document.createElement("th"); th.textContent=text; headRow.append(th);
  }
  thead.append(headRow);
  const tbody=document.createElement("tbody");
  for(const row of data.per_class||[]){
    const tr=document.createElement("tr");
    const display=classNames[row.name]?`${classNames[row.name]} (${row.name})`:(row.name??String(row.class_id));
    for(const text of [display,row.instances??0,row.predictions??0,evalPct(row.ap50),evalPct(row.ap50_95),evalPct(row.precision),evalPct(row.recall)]){
      const td=document.createElement("td"); td.textContent=text; tr.append(td);
    }
    tbody.append(tr);
  }
  table.append(thead,tbody);
  root.append(table);
  return root;
}
async function runModelEvaluation(){
  const state=evalState;
  if(state.busy) return;
  if(!state.zip && !state.files.length) return;
  const token=++state.token;
  setEvalBusy(true);
  const status=byId("eval-status"), results=byId("eval-results");
  results.hidden=true; results.replaceChildren();
  status.textContent="正在上传验证集到本机服务端并使用当前 PyTorch 权重评估，请稍候…";
  try{
    const form=new FormData();
    if(state.zip){
      form.append("files",state.zip,state.zip.name);
    }else{
      for(const file of state.files){
        if(/\.(jpe?g|png|bmp|webp|txt|ya?ml|zip)$/i.test(file.name)) form.append("files",file,file.name);
      }
    }
    form.append("imgsz",byId("eval-size").value);
    const response=await fetch(`/api/models/${encodeURIComponent(state.modelKey)}/evaluate`,{method:"POST",body:form});
    let data=null;
    try{data=await response.json();}catch{}
    if(!response.ok){
      const detail=data&&(data.error||data.detail);
      throw new Error(typeof detail==="string"?detail:detail?JSON.stringify(detail):`评估失败（HTTP ${response.status}）`);
    }
    if(token!==state.token||!byId("model-eval").open) return;
    status.textContent=`服务端评估完成 · 总用时 ${data.elapsed_s??"—"} s`;
    results.replaceChildren(renderEvalResults(data));
    results.hidden=false;
  }catch(error){
    if(token===state.token) status.textContent="评估失败："+(error&&error.message?error.message:"请检查验证集格式与权重文件");
  }finally{
    if(token===state.token) setEvalBusy(false);
  }
}
function setupModelEval(){
  const dialog=byId("model-eval");
  if(!dialog) return;
  byId("eval-folder").addEventListener("change",event=>{
    evalState.files=[...event.target.files];
    evalState.zip=null;
    byId("eval-zip").value="";
    updateEvalSelection();
  });
  byId("eval-zip").addEventListener("change",event=>{
    evalState.zip=event.target.files[0]||null;
    evalState.files=[];
    byId("eval-folder").value="";
    updateEvalSelection();
  });
  byId("eval-run").addEventListener("click",()=>void runModelEvaluation());
  dialog.addEventListener("close",()=>{
    evalState.token++;
    evalState.busy=false;
    for(const id of ["eval-folder","eval-zip","eval-size"]) byId(id).disabled=false;
  });
}



function thresholdSetting(card,key){
  const start=thresholdFor(key,key==="ppe"?0.25:key==="equipment"?0.45:0.4);
  const wrap=el("label",null,"threshold");
  const slider=el("input");
  Object.assign(slider,{type:"range",min:0.22,max:0.95,step:0.01,value:start});
  const label=el("span","置信度阈值 "+confidenceText(start));
  const note=el("small","实时生效 · 写入 runtime.yaml");
  slider.oninput=()=>{label.textContent="置信度阈值 "+confidenceText(slider.valueAsNumber);};
  slider.onchange=async()=>{
    const saved=await putThresholds(key,slider.valueAsNumber);
    if(saved){
      const value=thresholdFor(key,slider.valueAsNumber);
      slider.value=value;
      label.textContent="置信度阈值 "+confidenceText(value);
      note.textContent="已写入 runtime.yaml · 推理即时生效";
    }else{
      note.textContent="保存失败：本地服务未启动";
    }
  };
  wrap.append(label,slider,note);
  card.append(wrap);
}


function setupCameras(){
  for(const camera of cameras){
    const link=el("a",null,"camera-pin");
    link.href="#monitor/"+camera.id;
    link.dataset.camera=camera.id;
    link.setAttribute("aria-label","查看"+camera.name+"摄像头");
    link.append(el("i"),el("span",camera.code),el("strong",camera.name));
    byId("orbit-pins").append(link);
    const fallback=link.cloneNode(true);
    fallback.style.left=camera.anchor[0]/1672*100+"%";
    fallback.style.top=camera.anchor[1]/941*100+"%";
    byId("concept-plane").append(fallback);
    const channel=el("a",null,"channel");
    channel.href=link.href;
    channel.dataset.camera=camera.id;
    const thumb=el("img");
    thumb.alt="";
    if(camera.image) thumb.src=camera.image;
    else thumb.hidden=true;
    const label=el("div");
    label.append(el("small",camera.code),el("strong",camera.name));
    channel.append(thumb,label,el("span",camera.image?"演示":liveStateLabel(camera.live),"channel-state"));
    byId("camera-list").append(channel);
  }
}

function liveStateLabel(live){
  if(live?.status==="paused"||live?.signal==="paused") return "已关闭";
  if(isOnline(live)) return "实时";
  if(live?.mode==="images") return "离线样图";
  if(live?.latest_image_url) return "最近画面";
  return live?.status==="error"?"加载异常":"等待接入";
}

function updateCameraChannels(){
  for(const camera of cameras){
    const entry=Array.from(byId("camera-list").children).find(item=>item.dataset.camera===camera.id);
    if(!entry) continue;
    const live=camera.live||{};
    const src=localMedia(live.latest_image_url);
    const thumb=entry.querySelector("img");
    if(thumb){
      thumb.hidden=!src&&!camera.image;
      if(src&&thumb.src!==src) thumb.src=src;
    }
    const state=entry.querySelector(".channel-state");
    if(state) state.textContent=(camera.paused?"已关闭":liveStateLabel(live));
  }
}

function setMenu(open, restoreFocus = false) {
  menu.dataset.open = String(open);
  drawer.inert = !open && page === "overview";
  shade.hidden = !open;
  menuToggle.setAttribute("aria-expanded",String(open));
  if (restoreFocus) menuToggle.focus();
}

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function timeText(value, format = clock) {
  const timestamp = new Date(value || "");
  return Number.isNaN(timestamp.valueOf()) ? "—" : format.format(timestamp);
}

function numberText(value) {
  return value == null || !Number.isFinite(Number(value)) ? "—" : count.format(Number(value));
}

function confidenceText(value) {
  return value == null || !Number.isFinite(Number(value)) ? "—" : `${Math.round(Number(value) * 100)}%`;
}

function nameOf(event) {
  return alertTypes[event.type || event.alert_type] || event.class || "现场告警";
}

function sourceOf(source, mode) {
  if (!source) return "等待数据源";
  if (source.startsWith("camera:")) return `摄像头 ${source.split(":")[1]}`;
  if (mode === "images" || /\.(png|jpe?g|webp|bmp)$/i.test(source)) return "离线样图";
  return source.split(/[\\/]/).pop() || source;
}

function localMedia(value) {
  if (!value) return "";
  const url = new URL(value, location.origin);
  return url.origin === location.origin && ["/infer/","/demo/","/evidence/","/latest.jpg"].some(prefix => url.pathname.startsWith(prefix)) ? url.href : "";
}

async function fetchJSON(url, options) {
  const response = await fetch(url, {...options, cache:"no-store"});
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

function navigate() {
  const [requested,channel] = location.hash.slice(1).split("/");
  page = sharedModelPage ? "models" : Object.hasOwn(routes, requested) ? requested : "overview";
  document.body.dataset.page = page;
  if(!["overview","monitor"].includes(page)){hideAlert();pendingAlert=null;}
  setMenu(false);
  byId("pin-preview").hidden=true;
  byId("timeline").hidden=true;
  if(page!=="overview") scene?.stop();
  if(byId("model-test").open) byId("model-test").close();
  if(byId("model-eval")?.open) byId("model-eval").close();
  if(dialog.open) dialog.close();
  if(page==="monitor"){
    selectedCamera=cameras.find(camera=>camera.id===channel) || cameras[0];
    for(const entry of byId("camera-list").children){
      if(entry.dataset.camera===selectedCamera.id) entry.setAttribute("aria-current","page");
      else entry.removeAttribute("aria-current");
    }
    showCamera();
  }
  for (const name of Object.keys(routes)) {
    byId(`page-${name}`).hidden = name !== page;
    const link = select(`.tabs a[href="#${name}"]`);
    if (name === page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  byId("breadcrumb").textContent = routes[page][0];
  byId("page-title").textContent = routes[page][1];
  if (page === "events") loadEvents();
  if(page==="overview"){
    applyLocation();
  }
  if((page==="overview"||page==="monitor")&&pendingAlert){
    reveal(pendingAlert);
    pendingAlert=null;
  }
  updateReport();

  window.scrollTo({top:0});
}

function isOnline(live){
  return live.is_live && live.mode!=="images" && live.signal!=="offline_running";
}

async function toggleCameraPower(paused){
  const camera=selectedCamera;
  if(!camera||camera.switching) return;
  camera.switching=true;
  const button=byId("camera-power");
  if(button) button.disabled=true;
  try{
    const response=await fetch(`/api/cameras/${encodeURIComponent(camera.id)}/power`,{
      method:"PUT",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({paused}),
    });
    let data=null;
    try{data=await response.json();}catch{}
    if(!response.ok) throw new Error((data&&data.detail)||`HTTP ${response.status}`);
    camera.paused=Boolean(data.paused);
    updateCameraChannels();
    if(camera===selectedCamera) showCamera();
    await new Promise(resolve=>setTimeout(resolve,paused?250:400));
    await refresh();
    if(!paused) setTimeout(()=>void refresh(),700);
  }catch(error){
    if(camera===selectedCamera) byId("monitor-source").textContent="摄像头开关失败："+(error&&error.message?error.message:"请检查服务");
  }finally{
    camera.switching=false;
    if(camera===selectedCamera && button) button.disabled=false;
  }
}

function showCamera(){
  const {name,code,image}=selectedCamera;
  const live=image ? {} : (selectedCamera.live||latest);
  const paused=!image&&(selectedCamera.paused ?? (live.status==="paused"));
  const url=image || (paused ? "" : localMedia(live.latest_image_url));
  byId("camera-name").textContent=code+" · "+name;
  byId("current-counts").closest("article").hidden=Boolean(image);
  if(!image) renderCounts(live);
  currentFrame = url;
  const power=byId("camera-power");
  if(power){
    power.hidden=Boolean(image);
    power.disabled=Boolean(selectedCamera.switching)||selectedCamera.paused===undefined;
    power.textContent=paused?"开启摄像头":"关闭摄像头";
    power.dataset.paused=String(paused);
    power.onclick=()=>void toggleCameraPower(!paused);
  }
  const mode = image ? "演示画面" : paused ? "已暂时关闭" : isOnline(live) ? "实时监控" : live.mode === "images" ? "离线样图" : url ? "最近画面" : "等待接入";
  for (const root of document.querySelectorAll("[data-feed]")) {
    const img = root.querySelector("img");
    if (img.dataset.frame !== url) {
      img.dataset.frame = url;
      img.onload = img.onerror = null;
      root.classList.remove("ready");
      root.style.removeProperty("--frame");
      root.querySelector(".feed-empty").textContent=url?"正在加载画面":"等待接入检测源";
      if (url) {
        img.onload = () => {
          root.classList.add("ready");
          if(url!=="/latest.jpg") root.style.setProperty("--frame", `url("${url}")`);
        };
        img.onerror = () => {
          root.classList.remove("ready");
          root.querySelector(".feed-empty").textContent="画面暂不可用";
          img.dataset.frame="";
          byId("open-frame").disabled=true;
        };
        img.src = url;
      } else {
        img.removeAttribute("src");
        root.style.removeProperty("--frame");
      }
    }
    if(paused){
      root.classList.remove("ready");
      root.querySelector(".feed-empty").textContent="摄像头已暂时关闭";
    }
    const badge = root.querySelector(".feed-badge");
    badge.dataset.mode = isOnline(live) ? "live" : "offline";
    badge.querySelector("b").textContent = mode;
  }
  byId("monitor-source").textContent = image ? name+" · 演示图片" : paused ? name+" · "+(live.reason||"已关闭，可手动开启") : name+" · "+(isOnline(live)?"实时检测":live.signal_label||sourceOf(live.source, live.mode));
  byId("monitor-time").textContent = image||paused ? "" : timeText(live.latest_image_ts);
  byId("open-frame").disabled = !url||paused;
}

function modelArt(key){
  const art=el("div",null,"model-art");
  art.setAttribute("aria-hidden","true");
  const canvas=el("canvas");
  canvas.width=720;
  canvas.height=420;
  const ctx=canvas.getContext("2d");
  ctx.scale(3,3);
  const ink={ppe:"#67ddff",fire_smoke:"#ffb676",equipment:"#80acff"}[key];
  const fill=ctx.createLinearGradient(0,26,0,115);
  fill.addColorStop(0,ink+"88");
  fill.addColorStop(1,ink+"12");
  ctx.strokeStyle=ink;
  ctx.lineCap="round";
  ctx.lineJoin="round";
  ctx.lineWidth=1.5;
  ctx.shadowColor=ink;
  ctx.shadowBlur=10;
  function line(path,solid=false){
    const outline=new Path2D(path);
    if(solid){
      ctx.fillStyle=fill;
      ctx.fill(outline);
    }
    ctx.stroke(outline);
  }
  ctx.globalAlpha=.4;
  line("M54 39V25H68 M172 25H186V39 M54 101V115H68 M172 115H186V101");
  ctx.globalAlpha=1;
  if(key==="ppe"){
    line("M73 86Q75 38 120 37Q165 38 167 86L174 91V99Q120 108 66 99V91Z",true);
    line("M73 86Q120 92 167 86 M111 76L106 35Q120 30 134 35L129 76Z M89 74Q90 59 98 53 M151 74Q150 59 142 53");
    line("M84 90V97 M156 90V97 M66 92Q120 101 174 92");
  } else if(key==="fire_smoke"){
    line("M115 109C79 105 74 72 97 50Q96 67 108 68C102 50 128 41 118 23Q144 38 137 66Q148 63 148 50C170 85 145 109 126 109Z",true);
    line("M120 109C100 106 102 90 115 78Q114 88 121 88Q129 81 127 70C146 92 136 108 120 109Z",true);
  } else {
    line("M97 108V49H110V108 M88 108H120 M97 50L110 64L97 78L110 92L97 106 M110 50L97 64L110 78L97 92L110 106");
    line("M64 49V41H166L178 49Z M77 41L103 22L165 41 M97 41L103 22L110 41 M66 49V62H83V49 M110 49H125V65H110Z",true);
    line("M151 49V78H157V49 M154 78V84C165 90 150 98 147 89");
    for(let x=83;x<160;x+=14) line("M"+x+" 49l7 -8 7 8");
  }
  art.append(canvas);
  return art;
}


function renderModels(data) {
  const cards = models.map(([key,title,description,code]) => {
    const spec = data[key] || {};
    const state = spec.state || "waiting";
    const card = el("article", null, "model-card");
    card.dataset.state = state;
    const top = el("div",null,"model-card-top");
    const heading = el("div");
    heading.append(el("span",code,"eyebrow"),el("h3",title));
    const badge = el("span",null,"model-state");
    badge.dataset.state = state;
    badge.append(el("i"),document.createTextNode(modelStates[state] || modelStates.waiting));
    top.append(heading,badge);
    card.dataset.model=key;
    card.append(modelArt(key),top,el("p",description));
    if (spec.classes?.length) {
      const list = el("ul");
      for (const label of spec.classes) list.append(el("li",classNames[label] || label));
      card.append(list);
    }
    if(THRESHOLD_KEYS[key]){
      if(!sharedModelPage && state==="ready") thresholdSetting(card,key);
      const actions=el("div",null,"model-actions");
      const test=makeImageTestButton(title,key,()=>thresholdFor(key,key==="ppe"?0.25:key==="equipment"?0.45:0.4));
      if(test){
        test.disabled=state!=="ready";
        actions.append(test);
      }
      const review=makeEvalButton(title,key);
      if(review) actions.append(review);
      if(actions.children.length) card.append(actions);
    }
    if (spec.detail) card.append(el("p",spec.detail,"model-detail"));
    return card;
  });
  byId("all-models").replaceChildren(...cards);
  const ready=cards.filter(card=>card.dataset.state==="ready").length;
  byId("model-summary").textContent=("本地推理引擎　·　")+ready+" / "+cards.length+" 个模型已就绪";
}

function renderCounts(live) {
  const current = live.current_counts || {};
  const target = byId("current-counts");
  const rows = Object.entries(current).map(([label,value]) => {
    const row = el("div",null,"count");
    row.append(el("span",classNames[label] || label),el("b",numberText(value)));
    return row;
  });
  target.replaceChildren(...(rows.length ? rows : [el("p", "当前画面暂无检测记录", "empty")]));
  byId("frame-count").textContent = `${numberText(live.frame_count)} 帧`;
}

function renderRecent(items) {
  const rows = items.slice(0,3).map(event => {
      const button = el("button",null,"alert-row");
      button.type = "button";
      button.addEventListener("click", () => openEvidence(event));
      const src = localMedia(event.snapshot_url);
      const thumb = el(src ? "img" : "span",src ? null : "△","alert-thumb" + (src ? "" : " placeholder"));
      if (src) {
        thumb.src = src;
        thumb.alt = "";
        thumb.addEventListener("error", () => thumb.style.visibility = "hidden", {once:true});
      }
      const body = el("div");
      body.append(el("strong",nameOf(event)),el("small",closureStates[event.closure_status] || "待处理"));
      button.append(thumb,body,el("time",timeText(event.timestamp)));
      return button;
    });
  byId("monitor-alerts").replaceChildren(...(rows.length ? rows : [el("p", "暂无告警记录", "empty")]));
}

const filters=[["","全部告警"],...Object.entries(closureStates)];
function setupSummary(){
  for(const [status,label] of filters){
    const button=el("button");
    button.type="button";
    button.dataset.status=status;
    button.append(el("span",label),el("b","—"));
    button.addEventListener("click",()=>{
      byId("event-filter").value=status;
      eventOffset=0;
      loadEvents();
    });
    byId("event-summary").append(button);
  }
}

async function loadEvents() {
  const sequence = ++eventSequence;
  const params=eventParams();
  params.set("limit",pageSize);
  params.set("offset",eventOffset);
  const message = byId("events-message");
  const buttons=Array.from(byId("event-summary").children);
  for(const button of buttons) button.setAttribute("aria-pressed",String(button.dataset.status===byId("event-filter").value));
  summary(params).catch(()=>({})).then(summary=>{
    if(sequence!==eventSequence) return;
    for(const button of buttons) button.querySelector("b").textContent=numberText(summary[button.dataset.status || "total"]);
  });
  try {
    const result = await readAlerts(params);
    if (sequence !== eventSequence) return;
    if(eventOffset && !result.items.length && result.total<=eventOffset){
      eventOffset=Math.max(0,eventOffset-pageSize);
      return loadEvents();
    }
    const rows = result.items.map(event => {
      const row = el("tr");
      for (const value of [nameOf(event),cameraLabel(event),timeText(event.timestamp,date),confidenceText(event.conf),closureStates[event.closure_status] || "待处理"]) {
        row.append(el("td",value));
      }
      const status=el("span",row.lastChild.textContent,"event-status");
      status.dataset.state=event.closure_status || "unprocessed";
      row.lastChild.replaceChildren(status);
      const actions = el("td");
      const button = el("button","查看证据","control compact");
      button.type = "button";
      button.addEventListener("click", () => openEvidence(event));
      actions.append(button);
      row.append(actions);
      return row;
    });
    byId("event-rows").replaceChildren(...rows);
    byId("event-prev").disabled = eventOffset === 0;
    byId("event-next").disabled = eventOffset + pageSize >= result.total;
    byId("event-total").textContent = result.total ? `第 ${eventOffset + 1}–${Math.min(eventOffset + pageSize,result.total)} 条 · 共 ${result.total} 条` : "共 0 条";
    message.hidden = rows.length > 0;
    message.textContent = "当前筛选条件下暂无告警";
  } catch {
    if (sequence !== eventSequence) return;
    message.hidden = false;
    message.textContent = "告警记录暂时无法读取";
  }
}

function displayEvidence({title, kicker, image, meta}) {
  byId("detail-title").textContent = title;
  byId("detail-kicker").textContent = kicker;
  byId("detail-meta").textContent = meta;
  const frame = byId("detail-image");
  frame.hidden = !image;
  byId("detail-empty").hidden = Boolean(image);
  if (image) {
    frame.onerror = () => { frame.hidden = true; byId("detail-empty").hidden = false; };
    frame.src = image;
  } else frame.removeAttribute("src");
  if (!dialog.open) dialog.showModal();
}

function openEvidence(event) {
  selectedEvent = event;
  byId("timeline").hidden=false;
  showHistory(event);
  form.hidden = false;
  form.elements.status.value = event.closure_status || "unprocessed";
  form.elements.operator.value = event.closure_operator || "";
  form.elements.note.value = event.closure_note || "";
  byId("closure-message").textContent = "";
  displayEvidence({title:nameOf(event),kicker:"INCIDENT EVIDENCE",image:localMedia(event.snapshot_url),meta:`${timeText(event.timestamp,date)}  ·  ${cameraLabel(event)}  ·  置信度 ${confidenceText(event.conf)}`});
}

async function refresh() {
  if(document.hidden) return;
  if (polling) return;
  polling = true;
  if (sharedModelPage) {
    try {
      const status = await fetchJSON("/api/models/runtime");
      const fingerprint = JSON.stringify(status);
      if (fingerprint !== lastModels) renderModels(status);
      lastModels = fingerprint;
    } catch {
      renderModels({});
      lastModels = undefined;
      byId("model-summary").textContent = "无法连接模型服务，请稍后重试";
    } finally {
      polling = false;
    }
    return;
  }
  const results = await Promise.allSettled([
    fetchJSON("/api/status"),fetchJSON("/api/models/runtime"),
    fetchJSON("/api/alerts?limit=5"),
  ]);
  try {
    const [status, detectorStatus, events] = results;
    if(!thresholdState){
      const loaded=await loadThresholds();
      if(loaded){thresholdState=loaded;lastModels=undefined;}
    }
    const signal = byId("connection");
    if (status.status === "fulfilled") {
      const live = status.value.live || {};
      signal.dataset.state = isOnline(live) ? "live" : "connected";
      signal.replaceChildren(el("i"),document.createTextNode(isOnline(live) ? "实时检测" : "本地服务在线"));
      latest=live;
      for(const entry of (Array.isArray(status.value.cameras)?status.value.cameras:[])){
        const camera=cameras.find(item=>item.id===entry.id);
        if(!camera) continue;
        camera.name=entry.name||camera.name;
        camera.code=entry.code||camera.code;
        camera.paused=Boolean(entry.paused);
        camera.live=entry.live||{};
        camera.latest_image_url=entry.latest_image_url||entry.live?.latest_image_url||"";
      }
      updateCameraChannels();
    } else {
      latest={};
      signal.dataset.state = "error";
      signal.replaceChildren(el("i"),document.createTextNode("服务连接异常"));
    }
    if(page==="monitor") showCamera();
    if (detectorStatus.status === "fulfilled") {
      const fingerprint=JSON.stringify(detectorStatus.value);
      if(fingerprint!==lastModels) renderModels(detectorStatus.value);
      lastModels=fingerprint;
    }
    const items=events.status==="fulfilled"?events.value.items || []:[];
    renderRecent(items);
    if(events.status==="fulfilled") checkLiveAlerts(items);
    updateDashboard(items,detectorStatus.status==="fulfilled"?detectorStatus.value:{});
  } finally { polling = false; }
}

byId("clock").textContent = clock.format(Date.now());
byId("hud-clock").textContent=byId("clock").textContent;
setInterval(()=>{ byId("hud-clock").textContent=byId("clock").textContent=clock.format(Date.now()); },1000);
byId("fullscreen").addEventListener("click", async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch { byId("fullscreen").textContent = "浏览器未允许全屏"; }
});
document.addEventListener("fullscreenchange", () => {
  byId("fullscreen").textContent = document.fullscreenElement ? "⛶ 退出全屏" : "⛶ 全屏";
});
byId("event-filter").addEventListener("change", () => { eventOffset = 0; loadEvents(); });
byId("event-prev").addEventListener("click", () => { eventOffset = Math.max(0,eventOffset - pageSize); loadEvents(); });
byId("event-next").addEventListener("click", () => { eventOffset += pageSize; loadEvents(); });
byId("open-frame").addEventListener("click", () => {
  byId("timeline").hidden=true;
  if (!currentFrame) return;
  selectedEvent = null;
  form.hidden = true;
  displayEvidence({title:byId("camera-name").textContent,kicker:"FIELD MONITOR",image:currentFrame,meta:byId("monitor-source").textContent});
});
byId("dialog-close").addEventListener("click", () => dialog.close());
form.addEventListener("submit", async event => {
  event.preventDefault();
  if (!selectedEvent) return;
  const alert = selectedEvent;
  const submitted = Object.fromEntries(new FormData(form));
  const message = byId("closure-message");
  const button = form.querySelector('[type="submit"]');
  button.disabled = true;
  message.textContent = "正在保存";
  try {
    await fetchJSON(`/api/alerts/${encodeURIComponent(alert.event_id)}/closure`, {
      method:"PUT", headers:{"Content-Type":"application/json"}, body:JSON.stringify(submitted),
    });
    if (selectedEvent === alert) message.textContent = "已保存";
    await refresh();
    if (page === "events") await loadEvents();
  } catch {
    if (selectedEvent === alert) message.textContent = "保存失败，请重试";
  } finally { button.disabled = false; }
});
document.querySelectorAll("[data-scene]").forEach(button => button.addEventListener("click", () => {
  if (button.dataset.scene === "reset") {
    hideAlert();scene?.reset();
    for(const pin of document.querySelectorAll(".camera-pin.located")) pin.classList.remove("located");
  }
  else scene?.zoom(button.dataset.scene === "plus" ? 1.19 : 1/1.19);
}));
menuToggle.addEventListener("click", () => setMenu(menu.dataset.open !== "true"));
shade.addEventListener("click", () => setMenu(false,true));
drawer.querySelectorAll('a[href^="#"]').forEach(link => link.addEventListener("click", () => setMenu(false,true)));
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && menu.dataset.open === "true") setMenu(false,true);
});
setupCameras();
setupSummary();
setupControls();
setupModelEval();
if (sharedModelPage) {
  byId("menu-toggle").hidden = true;
  byId("model-share").textContent = "选择模型后上传图片或 YOLO 格式验证集，由这台服务器运行检测。";
  document.title = "局域网模型检测 · 智慧工地";
} else {
  const {setupRemoteConnect}=await import("./remote-camera.js?v=2");
  setupRemoteConnect();
}
window.addEventListener("hashchange", navigate);
navigate();
renderModels({});
void refresh();
setInterval(() => void refresh(),4000);

// Pull only the latest frame between metadata updates, without queuing slow requests.
const feedImage=select(".feed-image");
setInterval(()=>{
  if(document.hidden) return;
  if(page==="monitor" && currentFrame && feedImage.complete && /\/latest\.jpg(\?|$)/.test(currentFrame)){
    const nextFrame=new URL(currentFrame,location.origin);
    nextFrame.searchParams.set("v",Date.now());
    feedImage.src=nextFrame.href;
    if(dialog.open && form.hidden) byId("detail-image").src=nextFrame.href;
  }
  const popupPhoto=byId("alert-photo");
  if(popup&&!popup.hidden&&popupPhoto.dataset.liveUrl&&popupPhoto.complete){
    const nextMini=new URL(popupPhoto.dataset.liveUrl,location.origin);
    nextMini.searchParams.set("v",Date.now());
    popupPhoto.src=nextMini.href;
  }
},200);

const orbitStage = byId("orbit-stage");
const sceneTools = select(".scene-tools");
if (!sharedModelPage) import("./site-twin.js?v=10").then(async ({createSiteTwin}) => {
  const liveScene = await createSiteTwin(orbitStage, byId("orbit-pins"), cameras);
  scene = liveScene;
  byId("site-scene").classList.add("orbit-ready");
  sceneTools.hidden = false;
  byId("scene-instructions").textContent = "点击机位查看监控";
  select(".scene-gesture").textContent = "拖动环绕 · 滚轮缩放";
  liveScene.resize();
  applyLocation();
}).catch(error => {
  console.error("三维沙盘加载失败", error);
  for(const id of ["front","aerial","panorama","rotate","light"]) byId(id).hidden=true;
  byId("scene-instructions").textContent = "三维不可用 · 完工效果图";
  select(".scene-gesture").textContent = "静态预览";
});
