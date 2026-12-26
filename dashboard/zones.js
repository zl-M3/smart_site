// All coordinates refer to the video image, independent of its display size.
const orient=([x,y],[u,v],[s,t])=>(u-x)*(t-y)-(v-y)*(s-x);
function onLine(a,b,p){
  return Math.abs(orient(a,b,p))<1e-9 && p.every((v,i)=>v>=Math.min(a[i],b[i]) && v<=Math.max(a[i],b[i]));
}
function intersects(a,b,c,d){
  return (orient(a,b,c)*orient(a,b,d)<0 && orient(c,d,a)*orient(c,d,b)<0)
    || onLine(a,b,c)||onLine(a,b,d)||onLine(c,d,a)||onLine(c,d,b);
}
export function validate(poly){
  const n=poly.length;
  if(n<3) return "请至少标出 3 个顶点";
  let area=0;
  for(let i=0;i<n;i++){
    const a=poly[i],b=poly[(i+1)%n],c=poly[(i+2)%n];
    if(onLine(a,b,c)||onLine(b,c,a)) return "顶点重叠，请撤销重画";
    area+=a[0]*b[1]-b[0]*a[1];
    for(let j=i+2;j<n;j++){
      if(i===0 && j===n-1) continue;
      if(intersects(a,b,poly[j],poly[(j+1)%n])) return "围栏边界交叉，请撤销重画";
    }
  }
  return Math.abs(area)<.001?"围栏面积太小，请扩大范围":"";
}
export function contains(poly,x,y){
  let inside=false;
  for(let i=0,j=poly.length-1;i<poly.length;j=i++){
    const a=poly[i],b=poly[j];
    if(onLine(a,b,[x,y])) return true;
    if((a[1]>y)!==(b[1]>y) && x<(b[0]-a[0])*(y-a[1])/(b[1]-a[1])+a[0]) inside=!inside;
  }
  return inside;
}
export function outline(canvas,points,editing=false,occupied=false){
  if(!points?.length) return;
  const {width:w,height:h}=canvas,ctx=canvas.getContext("2d");
  const color=editing?"#61edff":occupied?"#ff5945":"#ffb842";
  ctx.save();
  ctx.beginPath();
  for(const [x,y] of points) ctx.lineTo(x*w,y*h);
  ctx.closePath();
  ctx.strokeStyle=color;
  ctx.fillStyle=color+"38";
  ctx.lineWidth=3;
  if(editing) ctx.setLineDash([10,5]);
  ctx.fill();
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.fillStyle="#082539";
  for(const [x,y] of points){
    ctx.beginPath();ctx.arc(x*w,y*h,editing?6:4,0,2*Math.PI);ctx.fill();ctx.stroke();
  }
  ctx.restore();
}
export function createZones(emit){
  const zones=new Map();
  function set(key,points){
    if(points) zones.set(key,{points,active:false,lastHit:-Infinity});
    else zones.delete(key);
  }
  function observe(key,camera,video,canvas,detections,playing){
    const zone=zones.get(key);
    if(!zone) return false;
    const person=detections.find(([label,,x,y,w,h])=>label==="Person" && contains(zone.points,x+w/2,y+h));
    outline(canvas,zone.points,false,!!person);
    if(!playing || video.seeking || video.readyState<2) return !!person;
    const time=video.currentTime;
    if(!person){
      if(Math.abs(time-zone.lastHit)>1.2) zone.active=false;
      return false;
    }
    zone.lastHit=time;
    if(zone.active) return true;
    zone.active=true;
    const frame=document.createElement("canvas");
    frame.width=960;
    frame.height=Math.round(960*video.videoHeight/video.videoWidth);
    const ctx=frame.getContext("2d");
    ctx.drawImage(video,0,0,frame.width,frame.height);
    ctx.drawImage(canvas,0,0,frame.width,frame.height);
    const snapshot=frame.toDataURL("image/jpeg",.86);
    queueMicrotask(()=>emit(camera,person[1],time,snapshot,key));
    return true;
  }
  return {set,get:key=>zones.get(key)?.points,observe};
}
