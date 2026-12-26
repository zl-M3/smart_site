// All exercise data belongs to this document. Reloading creates a fresh exercise.
export function createExercise(){
  const channels=[
    ["main","主入口","0011",[421,630,12]],
    ["south","浇筑区","0008",[983,401,59]],
    ["east","东门","0013",[1380,548,12]],
    ["turnstile","门禁通道","0039",[608,519,12]],
    ["deck","楼面作业区","0009",[1263,273,108]],
    ["steel","钢筋区","0097",[310,385,82]]
  ];
  const cameras=channels.map(([id,name,clip,anchor],index)=>{
    const path="/dashboard/assets/training/"+clip;
    return {id,name,anchor,code:"P"+(index+1),video:path+".mp4",image:path+".jpg",tracks:path+".json",clip};
  });
  const models={
    ppe:{state:"ready",classes:["Hardhat","NO-Hardhat","Person"],threshold:0.25,version:"YOLOv5m · helmet_v4",ms:36,gpu:38,precision:93.5,recall:87.9,map:93.4},
    fire_smoke:{state:"ready",classes:["fire","smoke","distractor"],threshold:0.4,version:"YOLOv5m · Fire v2",ms:41,gpu:26,precision:91,recall:86,map:90},
    equipment:{state:"ready",classes:["bull_dozer","dump_truck","excavator","front_end_loader","grader","light_vehicle","person","truck","concrete_mixer"],threshold:0.45,version:"YOLOv5s · Equipment v1",ms:29,gpu:21,precision:87,recall:84,map:85}
  };
  const issues=["ZONE_OUT","PPE_NO_HARDHAT","PPE_NO_SAFETY_VEST","ZONE_OUT","FIRE_SMOKE"];
  const events=[];
  const now=new Date();
  const elapsed=now.getHours()*3600+now.getMinutes()*60+now.getSeconds();
  for(const [day,size] of [9,6,12,5,8,4,7].entries()){
    for(let i=0;i<size;i++){
      const camera=cameras[(day*3+i)%6];
      const when=new Date(now);
      when.setDate(when.getDate()-day);
      const seconds=day===0?Math.floor(elapsed*(1-(i+0.03)/size)):19*3600-3100*i;
      when.setHours(0,0,seconds,0);
      const state=events.length<2?"unprocessed":events.length<5?"processing":"closed";
      const timestamp=when.toISOString();
      const timeline=[{time:timestamp,text:"触发告警"}];
      if(state!=="unprocessed") timeline.push({time:new Date(Math.min(+now,+when+120000)).toISOString(),text:"值班员 · 处理中"});
      if(state==="closed") timeline.push({time:new Date(Math.min(+now,+when+600000)).toISOString(),text:"值班员 · 已闭环"});
      events.push({event_id:"sample-"+events.length,type:issues[(day+i)%issues.length],source:camera.id,
        timestamp,snapshot_url:camera.image,conf:0.81+((i*7+day*3)%18)/100,closure_status:state,timeline,
        closure_operator:state==="unprocessed"?"":"值班员"});
    }
  }
  function query(params){
    const matches=events.filter(event=>["type","source","closure_status"].every(key=>!params.get(key)||params.get(key)===event[key])
      && (!params.get("start")||event.timestamp>=params.get("start"))
      && (!params.get("end")||event.timestamp<=params.get("end")));
    const offset=Number(params.get("offset"));
    return {items:matches.slice(offset,offset+Number(params.get("limit")||200)),total:matches.length};
  }
  function save(event,values){
    if(!events.includes(event)) throw new Error("无效演示记录");
    Object.assign(event,{closure_status:values.status,closure_operator:values.operator,closure_note:values.note});
    const text=[values.operator||"演示用户",{unprocessed:"待处理",processing:"处理中",closed:"已闭环"}[values.status],values.note].filter(Boolean).join(" · ");
    event.timeline.push({time:new Date().toISOString(),text});
  }
  return {cameras,models,events,query,save};
}
