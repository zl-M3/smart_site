export function setupRemoteConnect(){
  const byId=id=>document.getElementById(id);
  const video=byId("connect-video"),statusEl=byId("connect-status"),hint=byId("connect-hint");
  const startBtn=byId("connect-start"),stopBtn=byId("connect-stop");
  const nameInput=byId("connect-name"),codeWrap=byId("connect-code-wrap"),codeInput=byId("connect-code");
  if(!video||!startBtn||!statusEl) return;
  const state={ws:null,stream:null,cameraId:null,cameraName:"",timer:null,sending:false,frames:0,requiresCode:false,contextOk:false};
  const secureOk=()=>Boolean(window.isSecureContext&&navigator.mediaDevices?.getUserMedia);
  function setStatus(text,isError=false){
    statusEl.textContent=text;
    statusEl.dataset.state=isError?"error":"";
    statusEl.classList.toggle("error",isError);
  }
  async function fetchJSON(url){
    const response=await fetch(url,{cache:"no-store"});
    if(!response.ok) throw new Error("HTTP "+response.status);
    return response.json();
  }
  function updateHint(){
    if(!secureOk()){
      state.contextOk=false;
      hint.textContent="当前页面无法调用摄像头：浏览器只允许在 HTTPS 或 localhost 下开启摄像头。请让管理员配置 HTTPS 证书（ssl_certfile / ssl_keyfile）并用 HTTPS 地址访问本页面。";
    }else{
      state.contextOk=true;
      hint.textContent=state.requiresCode?"请输入管理员设置的接入码，再点击开启摄像头；画面会推送到本机大屏用于 AI 检测。":"点击开启后，本机摄像头会按机位帧率推送到本机大屏用于 AI 检测；点击停止或关闭页面会释放机位。";
    }
  }
  function streamingStatus(){
    if(!state.ws) return;
    setStatus(`已接入 ${state.cameraName} · 已推送 ${state.frames} 帧 · 保持页面打开即可持续检测`);
  }
  function cleanup(refresh=true){
    if(state.timer){ clearInterval(state.timer); state.timer=null; }
    if(state.ws){
      const ws=state.ws; state.ws=null;
      ws.onclose=null;
      try{ ws.close(1000,"client stop"); }catch{}
    }
    if(state.stream){ for(const track of state.stream.getTracks()) track.stop(); state.stream=null; }
    video.srcObject=null; video.hidden=true;
    state.cameraId=null; state.cameraName=""; state.frames=0; state.sending=false;
    startBtn.hidden=false; startBtn.disabled=false; stopBtn.hidden=true;
    if(refresh) void refreshSlots(true);
  }
  async function refreshSlots(quiet=false){
    try{
      const data=await fetchJSON("/api/cameras");
      const browserCams=(data.cameras||[]).filter(cam=>cam.type==="browser");
      if(state.ws){
        const active=browserCams.find(cam=>cam.id===state.cameraId);
        if(active?.paused){
          const label=active.name||state.cameraName;
          cleanup(false);
          setStatus(`机位 ${label} 已被管理员暂时关闭`,true);
          void refreshSlots(true);
          return;
        }
        if(active?.remote?.connected) streamingStatus();
        return;
      }
      const free=browserCams.filter(cam=>!cam.remote?.connected&&!cam.paused);
      const busy=browserCams.filter(cam=>cam.remote?.connected||cam.paused);
      if(!browserCams.length){
        if(!quiet) setStatus("当前没有配置浏览器接入机位",true);
        startBtn.disabled=true;
      }else if(!free.length){
        if(!quiet) setStatus("远程机位已满："+busy.map(cam=>cam.paused?cam.name+" · 已暂时关闭":cam.name+" · "+(cam.remote?.client||"已接入")).join("，"),true);
        startBtn.disabled=true;
      }else{
        if(!quiet) setStatus(`可用机位 ${free.length} 个：${free.map(cam=>cam.name).join("、")}`);
        startBtn.disabled=!secureOk();
      }
      updateHint();
    }catch(error){
      if(!quiet) setStatus("无法读取机位配置，请确认大屏服务已启动",true);
    }
  }
  async function loadInfo(){
    try{
      const info=await fetchJSON("/api/remote/info");
      state.requiresCode=Boolean(info.requires_code);
      if(codeWrap) codeWrap.hidden=!state.requiresCode;
    }catch{}
    updateHint();
    await refreshSlots();
  }
  function connectSlot(camera,token,client){
    return new Promise((resolve,reject)=>{
      const scheme=location.protocol==="https:"?"wss":"ws";
      const params=new URLSearchParams({token,client});
      const ws=new WebSocket(`${scheme}://${location.host}/ws/camera/${encodeURIComponent(camera.id)}?${params.toString()}`);
      ws.binaryType="arraybuffer";
      let settled=false;
      const timeout=setTimeout(()=>{
        if(settled) return;
        settled=true;
        try{ ws.close(); }catch{}
        reject(Object.assign(new Error("连接超时"),{code:0}));
      },8000);
      ws.onmessage=event=>{
        if(typeof event.data!=="string") return;
        let message=null;
        try{ message=JSON.parse(event.data); }catch{}
        if(message?.type==="ready"&&!settled){
          settled=true;
          clearTimeout(timeout);
          resolve({ws,info:message});
        }
      };
      ws.onerror=()=>{};
      ws.onclose=event=>{
        clearTimeout(timeout);
        if(!settled){
          settled=true;
          reject(Object.assign(new Error(event.reason||"连接失败"),{code:event.code}));
        }else if(state.ws===ws){
          cleanup(false);
          setStatus(`连接已断开：${event.reason||"与服务器的连接中断"}`,true);
          void refreshSlots(true);
        }
      };
    });
  }
  function startStreaming(camera,ws,info){
    state.ws=ws;
    state.cameraId=camera.id;
    state.cameraName=camera.name||camera.id;
    state.frames=0;
    startBtn.hidden=true;
    stopBtn.hidden=false;
    const fps=Math.max(1,Number(info.fps||camera.fps||2));
    const canvas=document.createElement("canvas");
    const sourceWidth=video.videoWidth||960;
    const sourceHeight=video.videoHeight||540;
    const scale=Math.min(1,960/sourceWidth);
    canvas.width=Math.max(1,Math.round(sourceWidth*scale));
    canvas.height=Math.max(1,Math.round(sourceHeight*scale));
    const ctx=canvas.getContext("2d");
    streamingStatus();
    state.timer=setInterval(()=>{
      if(!state.ws||state.ws.readyState!==WebSocket.OPEN||video.readyState<2||state.sending) return;
      state.sending=true;
      try{ ctx.drawImage(video,0,0,canvas.width,canvas.height); }
      catch{ state.sending=false; return; }
      canvas.toBlob(async blob=>{
        state.sending=false;
        if(!blob||!state.ws||state.ws.readyState!==WebSocket.OPEN) return;
        if(state.ws.bufferedAmount>512*1024) return;
        try{
          const buffer=await blob.arrayBuffer();
          if(state.ws&&state.ws.readyState===WebSocket.OPEN){
            state.ws.send(buffer);
            state.frames++;
            if(state.frames%Math.max(1,Math.ceil(fps))===0) streamingStatus();
          }
        }catch{}
      },"image/jpeg",0.72);
    },Math.round(1000/fps));
  }
  async function start(){
    if(state.ws) return;
    if(!secureOk()){
      updateHint();
      setStatus("当前页面无法调用摄像头：请使用 HTTPS 或 localhost 访问",true);
      return;
    }
    const code=codeInput?.value.trim()||"";
    if(state.requiresCode&&!code){
      setStatus("请输入接入码后再开启摄像头",true);
      return;
    }
    if(codeInput&&state.requiresCode) try{ localStorage.setItem("remoteCameraCode",code); }catch{}
    const client=nameInput?.value.trim()||`${navigator.platform||"电脑"}用户`;
    if(nameInput&&nameInput.value.trim()) try{ localStorage.setItem("remoteCameraName",client); }catch{}
    startBtn.disabled=true;
    setStatus("正在请求摄像头权限…");
    let stream;
    try{
      stream=await navigator.mediaDevices.getUserMedia({
        video:{width:{ideal:1280},height:{ideal:720},frameRate:{ideal:15}},audio:false,
      });
    }catch(error){
      startBtn.disabled=false;
      setStatus("无法开启摄像头："+(error?.name==="NotAllowedError"?"浏览器拒绝了摄像头权限，请允许后重试":error?.message||error),true);
      return;
    }
    video.srcObject=stream;
    video.hidden=false;
    await video.play().catch(()=>{});
    let data;
    try{
      data=await fetchJSON("/api/cameras");
    }catch{
      for(const track of stream.getTracks()) track.stop();
      video.srcObject=null; video.hidden=true; startBtn.disabled=false;
      setStatus("无法读取机位列表，请检查与大屏的网络连接",true);
      return;
    }
    const free=(data.cameras||[]).filter(cam=>cam.type==="browser"&&!cam.remote?.connected&&!cam.paused);
    if(!free.length){
      for(const track of stream.getTracks()) track.stop();
      video.srcObject=null; video.hidden=true; startBtn.disabled=false;
      setStatus("当前没有空闲的远程机位（已被其他设备占用）",true);
      void refreshSlots(true);
      return;
    }
    let lastError=null,connected=null;
    for(const camera of free){
      try{
        const {ws,info}=await connectSlot(camera,code,client);
        connected={camera,ws,info};
        break;
      }catch(error){
        lastError=error;
        if(error.code===4401||error.code===4404) break;
      }
    }
    if(!connected){
      for(const track of stream.getTracks()) track.stop();
      video.srcObject=null; video.hidden=true; startBtn.disabled=false;
      const message=lastError?.code===4401?"接入码错误，请重新输入":
        lastError?.code===4404?"该机位不支持浏览器接入":
        lastError?.code===4403?"该机位已被管理员暂时关闭":lastError?.message||"机位接入失败，请稍后重试";
      setStatus(message,true);
      void refreshSlots(true);
      return;
    }
    state.stream=stream;
    startStreaming(connected.camera,connected.ws,connected.info);
    void refreshSlots(true);
  }
  startBtn.addEventListener("click",()=>void start());
  stopBtn?.addEventListener("click",()=>{
    cleanup(false);
    setStatus("已停止接入并释放机位");
    void refreshSlots(true);
  });
  window.addEventListener("beforeunload",()=>{
    if(state.ws){ try{ state.ws.close(); }catch{} }
    if(state.stream){ for(const track of state.stream.getTracks()) track.stop(); }
  });
  window.addEventListener("hashchange",()=>{
    if(location.hash.startsWith("#connect")) void loadInfo();
  });
  document.addEventListener("visibilitychange",()=>{
    if(!document.hidden&&!state.ws) void refreshSlots(true);
  });
  try{
    if(nameInput&&!nameInput.value) nameInput.value=localStorage.getItem("remoteCameraName")||"";
    if(codeInput&&!codeInput.value) codeInput.value=localStorage.getItem("remoteCameraCode")||"";
  }catch{}
  void loadInfo();
  setInterval(()=>{ if(!state.ws) void refreshSlots(true); },3000);
  window.__remoteConnect={state,refreshSlots,cleanup};
}
