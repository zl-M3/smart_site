const byId=id=>document.getElementById(id);
const videoWall=byId("wall");
const historyDialog=byId("playback");
const player=historyDialog.querySelector("video");

function download(blob,name){
  const link=document.createElement("a");
  link.href=URL.createObjectURL(blob);
  link.download=name;
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),30000);
}

export function createWall(exercise,labels,zones){
  const {cameras,models}=exercise;
  const entries=new Map();
  const recordings=[];
  let active, size=1, visibleBoxes=true, timer, recorder;
  function newEntry(camera){
    const tile=document.createElement("div");
    tile.className="video-tile";
    const video=document.createElement("video");
    video.muted=true;
    video.playsInline=true;
    video.loop=true;
    video.preload="none";
    video.poster=camera.image;
    video.src=camera.video;
    const overlay=document.createElement("canvas");
    const label=document.createElement("button");
    label.textContent=camera.code+" "+camera.name;
    label.onclick=()=>location.hash="monitor/"+camera.id;
    const notice=document.createElement("span");
    notice.className="video-notice";
    video.onerror=()=>{notice.textContent="视频加载失败";};
    tile.append(video,overlay,label,notice);
    tile.ondblclick=()=>expand(tile);
    tile.onclick=e=>{
      if(e.target===label) return;
      if(video.paused) play(video,notice);
      else {video.pause();notice.textContent="已暂停 · 点击播放";}
    };
    const entry={tile,video,overlay,notice,frames:[],camera};
    fetch(camera.tracks).then(response=>response.json()).then(frames=>entry.frames=frames)
      .catch(()=>{entry.unavailable=true;});
    entries.set(camera.id,entry);
    return entry;
  }
  function play(video,notice){
    notice.textContent="";
    video.play().catch(error=>{
      if(error.name!=="AbortError") notice.textContent="点击播放";
    });
  }
  async function expand(tile){
    if(document.fullscreenElement===tile) await document.exitFullscreen();
    else try {await tile.requestFullscreen();} catch {tile.classList.toggle("wide-video");}
  }
  function draw(entry){
    const {video,overlay,frames,camera}=entry;
    if(!video.videoWidth) return;
    const frame=frames[Math.floor(video.currentTime*2.5)]||[];
    const detections=models.ppe.state==="ready"?frame.filter(b=>b[1]>=models.ppe.threshold):[];
    const w=1000,h=Math.round(w*video.videoHeight/video.videoWidth);
    if(overlay.width!==w||overlay.height!==h){
      overlay.width=w;
      overlay.height=h;
    }
    const ctx=overlay.getContext("2d");
    ctx.clearRect(0,0,w,h);
    const counts={};
    for(const [label,conf,x,y,bw,bh] of detections){
      counts[label]=(counts[label]||0)+1;
      if(!visibleBoxes) continue;
      ctx.strokeStyle={Person:"#3b82f6",Hardhat:"#22c55e","NO-Hardhat":"#ef4444"}[label]||(label.startsWith("NO-")?"#ff845f":"#61ffc2");
      ctx.lineWidth=2;
      ctx.strokeRect(x*w,y*h,bw*w,bh*h);
      const text=(labels[label]||label)+" "+Math.round(conf*100)+"%";
      ctx.font="bold 13px sans-serif";
      ctx.fillStyle="#041422dc";
      const top=Math.max(0,y*h-19);
      ctx.fillRect(x*w,top,ctx.measureText(text).width+8,18);
      ctx.fillStyle=ctx.strokeStyle;
      ctx.fillText(text,x*w+4,top+14);
    }
    // 已取消人员越界：不再绘制围栏与触发越界告警
    if(camera!==active) return;
    byId("monitor-time").textContent=video.currentTime.toFixed(1)+" / "+video.duration.toFixed(0)+" 秒";
    byId("frame-count").textContent=detections.length+" 目标";
    byId("current-counts").replaceChildren(...Object.entries(counts).map(([label,value])=>{
      const row=document.createElement("div");
      row.className="count";
      row.textContent=labels[label]||label;
      const b=document.createElement("b");
      b.textContent=value;
      row.append(b);
      return row;
    }));
    if(!detections.length) byId("current-counts").textContent=entry.unavailable?"标注未加载":models.ppe.state==="ready"?"此帧无达标目标":"安全帽检测已暂停";
    const score=detections.length?Math.round(Math.max(...detections.map(d=>d[1]))*100)+"%":"—";
    byId("video-stats").textContent="25 FPS · 离线抽帧 2.5 次/秒 · 最高置信度 "+score+" · 模拟延迟 "+(models.ppe.state==="ready"?models.ppe.ms+" ms":"—");
  }
  function stop(){
    clearInterval(timer);
    if(recorder?.state==="recording") recorder.stop();
    for(const {video} of entries.values()) video.pause();
    videoWall.replaceChildren();
    if(historyDialog.open) historyDialog.close();
  }
  function show(camera){
    stop();
    active=camera;
    const group=[camera,...cameras.filter(c=>c!==camera)];
    videoWall.hidden=false;
    videoWall.dataset.size=size;
    document.querySelector("[data-feed]").hidden=true;
    byId("camera-name").textContent=camera.code+" · "+camera.name;
    byId("monitor-source").textContent="测试视频 · CMOT "+camera.clip;
    byId("monitor-time").textContent="";
    byId("video-stats").textContent="加载测试视频中";
    byId("open-frame").disabled=false;
    const visible=[];
    for(let i=0;i<size;i++){
      const item=group[i];
      if(!item){
        const empty=document.createElement("div");
        empty.className="no-channel";
        empty.textContent="未接入";
        videoWall.append(empty);
        continue;
      }
      const entry=entries.get(item.id)||newEntry(item);
      visible.push(entry);
      videoWall.append(entry.tile);
      play(entry.video,entry.notice);
    }
    timer=setInterval(()=>visible.forEach(draw),140);
  }
  function composite(entry){
    const {video,overlay}=entry;
    if(video.readyState<2) return null;
    const canvas=document.createElement("canvas");
    canvas.width=video.videoWidth;
    canvas.height=video.videoHeight;
    const ctx=canvas.getContext("2d");
    ctx.drawImage(video,0,0);
    ctx.drawImage(overlay,0,0,canvas.width,canvas.height);
    return canvas;
  }
  byId("layouts").onclick=e=>{
    if(!e.target.dataset.size) return;
    size=Number(e.target.dataset.size);
    for(const button of byId("layouts").children) button.setAttribute("aria-pressed",String(button===e.target));
    show(active);
  };
  byId("boxes").onclick=e=>{
    visibleBoxes=!visibleBoxes;
    e.target.setAttribute("aria-pressed",String(visibleBoxes));
  };
  byId("capture").onclick=()=>{
    const canvas=composite(entries.get(active.id));
    if(canvas) canvas.toBlob(blob=>download(blob,"演示-"+active.name+"-"+Date.now()+".png"));
    else byId("video-stats").textContent="请等待视频加载后再截图";
  };
  byId("record").onclick=()=>{
    if(recorder?.state==="recording"){recorder.stop();return;}
    const entry=entries.get(active.id);
    const camera=active;
    try{
      const canvas=composite(entry);
      if(!canvas) throw new Error();
      const stream=canvas.captureStream(15);
      const chunks=[];
      const ctx=canvas.getContext("2d");
      const session=new MediaRecorder(stream);
      recorder=session;
      session.ondataavailable=e=>{if(e.data.size) chunks.push(e.data);};
      session.start(1000);
      const redraw=setInterval(()=>{
        ctx.drawImage(entry.video,0,0);
        ctx.drawImage(entry.overlay,0,0,canvas.width,canvas.height);
      },66);
      byId("record").textContent="停止录像";
      session.onstop=()=>{
        clearInterval(redraw);
        stream.getTracks().forEach(track=>track.stop());
        byId("record").textContent="录像";
        if(!chunks.length) return;
        const blob=new Blob(chunks,{type:session.mimeType});
        recordings.unshift({camera,url:URL.createObjectURL(blob),blob,time:new Date().toLocaleTimeString()});
      };
    }catch{byId("video-stats").textContent="录像不可用，请确认视频已加载且浏览器支持录制";}
  };
  function replay(camera){
    const list=byId("replay-list");
    list.replaceChildren();
    byId("replay-name").textContent=camera.name+" · 演示回放";
    function add(label,url,blob){
      const button=document.createElement("button");
      button.className="control";
      button.textContent=label;
      button.onclick=()=>{player.src=url;player.play().catch(()=>{});};
      list.append(button);
      if(blob){
        const save=document.createElement("button");
        save.className="control";
        save.textContent="下载";
        save.onclick=()=>download(blob,"测试录像-"+Date.now()+(blob.type.includes("mp4")?".mp4":".webm"));
        list.append(save);
      }
    }
    add("原始测试片段",camera.video);
    for(const record of recordings.filter(r=>r.camera===camera)) add(record.time,record.url,record.blob);
    historyDialog.showModal();
    list.firstChild.click();
  }
  historyDialog.addEventListener("close",()=>{player.pause();player.removeAttribute("src");player.load();});
  byId("history").onclick=()=>replay(active);
  return {show,stop,replay,expand:()=>expand(entries.get(active.id).tile)};
}
