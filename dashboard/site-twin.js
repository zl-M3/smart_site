import * as THREE from "./vendor/three/three.module.min.js";

const DEFAULT_VIEW = {angle:0,tilt:0.36,scale:1};

export async function createSiteTwin(container, pins, cameras) {
  const renderer = new THREE.WebGLRenderer({ antialias:true, alpha:false, powerPreference:"high-performance" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.6));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.2;
  renderer.domElement.tabIndex = 0;
  renderer.domElement.setAttribute("aria-label", "真实三维沙盘，方向键旋转，加号减号缩放");
  container.replaceChildren(renderer.domElement);

  const world = new THREE.Scene();
  world.background = new THREE.Color(0x061320);
  const camera = new THREE.OrthographicCamera(-836,836,470,-470,1,10000);
  const focus = new THREE.Vector3();
  const view = {...DEFAULT_VIEW};
  const sin = Math.sin(DEFAULT_VIEW.tilt), cos = Math.cos(DEFAULT_VIEW.tilt);
  // Survey points in the reference view. Height is measured in projected pixels.
  function point(x,y,h=0) {
    return new THREE.Vector3(x-836,h/cos,(y+h-470)/sin);
  }
  const markers = cameras.map(({id,anchor})=>({
    pin:pins.querySelector('[data-camera="'+id+'"]'),
    location:point(...anchor)
  }));
  const photo = await new THREE.TextureLoader().loadAsync("/dashboard/assets/showcase/site-concept.png");
  photo.colorSpace=THREE.SRGBColorSpace;
  photo.anisotropy=Math.min(8,renderer.capabilities.getMaxAnisotropy());
  const surface = map=>new THREE.MeshBasicMaterial({map,side:THREE.DoubleSide,toneMapped:false});
  const glass=surface(photo);
  const ground=document.createElement("canvas");
  ground.width=1672;
  ground.height=941;
  const ctx=ground.getContext("2d");
  ctx.drawImage(photo.image,0,0);
  const turf=document.createElement("canvas");
  turf.width=144;
  turf.height=190;
  const patch=turf.getContext("2d");
  patch.fillStyle="#304d49";
  patch.fillRect(0,0,144,190);
  let seed=87;
  const rand=()=>((seed=seed*16807%2147483647)/2147483647);
  for(let i=0;i<4300;i++){
    patch.fillStyle=rand()>.48?"#08242b44":"#74987244";
    patch.fillRect(rand()*144,rand()*190,rand()*6,rand()*3);
  }
  ctx.fillStyle=ctx.createPattern(turf,"repeat");
  const uv=([x,y])=>[x/1672,1-y/941];
  function face(vertices,source,mat,triangles=[0,1,2,0,2,3]){
    const geo=new THREE.BufferGeometry().setFromPoints(vertices);
    geo.setAttribute("uv",new THREE.Float32BufferAttribute(source.flatMap(uv),2));
    geo.setIndex(triangles);
    const mesh=new THREE.Mesh(geo,mat);
    world.add(mesh);
    return mesh;
  }
  function cap(poly,h,mat) {
    const indices=THREE.ShapeUtils.triangulateShape(poly.map(p=>new THREE.Vector2(...p)),[]).flat();
    return face(poly.map(([x,y])=>point(x,y,h)),poly,mat,indices);
  }
  function erase(poly){
    ctx.beginPath();
    for(const p of poly) ctx.lineTo(...p);
    ctx.closePath();
    ctx.fill();
  }
  // The two visible faces retain their surveyed UVs. Tile the hidden faces in
  // world units so a long facade gets more window bays, not wider windows.
  const trims=[],beams=[];
  const ledge=new THREE.MeshBasicMaterial({color:0x639fc5,toneMapped:false});
  const materials=[
    [[905,262],[1015,231],[1015,279],[905,310]],
    [[1238,500],[1398,447],[1398,495],[1238,548]],
    [[586,174],[673,150],[673,384],[586,408]]
  ];
  function wrapWall(vertices,sample){
    const [a,b,c,d]=vertices;
    const length=a.distanceTo(b);
    const height=a.distanceTo(d);
    if(length<8) return face(vertices,[[0,0],[1,0],[1,1],[0,1]],ledge);
    const tower=sample===2;
    const cols=Math.max(1,Math.round(length/(tower?100:148)));
    const rows=Math.max(1,Math.round(height/(tower?230:56)));
    const texture=materials[tower?2:sample%2];
    const positions=[],coords=[],indices=[];
    for(let row=0;row<rows;row++){
      for(let col=0;col<cols;col++){
        const start=positions.length;
        for(const [i,j] of [[0,0],[1,0],[1,1],[0,1]]){
          const v=a.clone().lerp(b,(col+i)/cols);
          v.y-=height*(row+j)/rows;
          positions.push(v);
          coords.push(texture[j?3-i:i]);
        }
        indices.push(start,start+1,start+2,start,start+2,start+3);
      }
    }
    face(positions,coords,glass,indices);
    const bays=Math.max(1,Math.round(length/14));
    for(let i=0;i<bays;i++){
      const p=a.clone().lerp(b,i/bays);
      trims.push(p,p.clone().setY(d.y));
    }
    for(let y=29;y<height;y+=29){
      const left=a.clone().setY(a.y-y),right=b.clone().setY(b.y-y);
      beams.push(left,right);
    }
  }
  const footprints=[];
  function building(poly,h,sample,base=0){
    cap(poly,h,glass);
    erase(poly);
    if(!base) footprints.push(poly.map(([x,y])=>[x,y+h]));
    poly.forEach(([x,y],i)=>{
      const [u,v]=poly[(i+1)%poly.length];
      const drop=h-base;
      const quad=[[x,y],[u,v],[u,v+drop],[x,y+drop]];
      erase(quad);
      const vertices=[point(x,y,h),point(u,v,h),point(u,v+drop,base),point(x,y+drop,base)];
      if(u<x) face(vertices,quad,glass);
      else wrapWall(vertices,sample);
      const [a,b,c,d]=vertices;
      beams.push(a,b);
      trims.push(a,d,c,d);
      if(drop>70){
        const up=new THREE.Vector3(0,4,0);
        trims.push(a.clone().add(up),b.clone().add(up),a,a.clone().add(up));
      }
    });
  }


  building([[754,201],[914,164],[1056,211],[1056,218],[901,258],[889,258],[754,209]],105,1);
  building([[1109,251],[1230,215],[1415,277],[1415,283],[1305,316],[1291,315],[1109,258]],105,0);
  building([[453,141],[484,132],[484,98],[632,45],[701,73],[704,123],[548,166],[522,156],[492,174],[453,161]],362,2);

  building([[580,454],[704,401],[777,431],[607,489],[580,476]],62,1);
  building([[183,363],[350,309],[414,330],[414,366],[487,405],[487,417],[354,456],[340,455],[183,375]],104,0);
  building([[846,320],[967,289],[1132,351],[1132,357],[1034,390],[1012,384],[846,328]],103,0);
  building([[1109,455],[1117,443],[1366,368],[1503,405],[1503,411],[1241,494],[1224,498],[1201,497],[1122,474],[1110,464]],94,3);
  // Rooftop service rooms have their own parallax.
  building([[807,186],[921,156],[975,169],[858,201]],128,1,105);
  building([[1173,225],[1230,210],[1287,217],[1224,239]],128,1,105);
  building([[1260,262],[1302,244],[1361,262],[1316,277]],126,1,105);
  building([[244,326],[308,309],[349,323],[283,344]],122,1,104);
  building([[1248,412],[1374,373],[1417,385],[1296,426]],110,1,94);
  function lines(points,color,opacity){
    const geo=new THREE.BufferGeometry().setFromPoints(points);
    const mat=new THREE.LineBasicMaterial({color,transparent:true,opacity,depthWrite:false,toneMapped:false});
    world.add(new THREE.LineSegments(geo,mat));
  }
  lines(trims,0x88ccff,0.42);
  lines(beams,0xc1efff,0.76);

  // Continue the perimeter drive behind the occluded buildings. Distances in
  // the lawn texture are foreshortened along the site's depth axis.
  const greens=new Path2D("M147 390 L370 283 L712 226 L940 182 L1152 216 L1482 332 L1542 383 L1390 413 L1123 346 L1031 317 L792 359 Q765 439 650 423 L475 434 L365 368 L190 427 Z");
  ctx.fillStyle=ctx.createPattern(turf,"repeat");
  ctx.fill(greens);
  ctx.lineJoin=ctx.lineCap="round";
  function road(path,walk=false){
    ctx.save();
    const stripe=new Path2D(path);
    ctx.shadowColor="#061621c0";ctx.shadowBlur=7;
    const layers=walk?[[8,"#203a3b"],[6,"#9b9580"],[4,"#727e7e"]]:
      [[33,"#263937"],[30,"#95a19f"],[24,"#374861"],[20,"#8c99a5"],[18,"#394a60"],[1.3,"#dbc795"]];
    for(const [size,color] of layers){
      if(size<2) ctx.setLineDash([10,7]);
      ctx.strokeStyle=color;ctx.lineWidth=size;ctx.stroke(stripe);
      ctx.shadowBlur=0;
    }
    ctx.restore();
  }
  road("M150 420 Q167 400 212 384 L366 318 Q402 301 467 295 L698 263 L906 223 Q935 217 962 222 L1128 250 L1436 350 Q1491 367 1515 402");
  road("M430 310 Q453 344 482 353 L551 375 Q608 393 657 367 L740 316 Q756 305 795 301",true);
  road("M493 390 L563 353 L611 315 Q630 303 677 298 L722 295 Q742 295 755 308 L798 354",true);
  road("M204 408 Q350 338 414 333 L451 339 M1042 247 Q1115 260 1097 298 L1075 342 M1213 285 Q1272 332 1360 342 L1506 393",true);
  // Paved aprons, planted borders and contact shadows.
  for(const poly of footprints){
    const path=new Path2D();
    for(const [x,y] of poly) path.lineTo(x,y);
    path.closePath();
    ctx.save();
    for(const [size,color] of [[21,"#2f4d39"],[16,"#a0a999"],[13,"#657685"],[9,"#95a2a6"]]){
      ctx.strokeStyle=color;ctx.lineWidth=size;ctx.stroke(path);
    }
    ctx.shadowColor="#051326";ctx.shadowBlur=20;
    ctx.shadowOffsetX=7;ctx.shadowOffsetY=-5;
    ctx.fillStyle="#152b40";ctx.fill(path);ctx.fill(path);
    ctx.restore();
  }
  const crowns=[],posts=[],lamps=[],glows=[];
  function tree(x,y,size){
    const foot=point(x,y);
    posts.push(foot,foot.clone().setY(size*1.3));
    const shade=ctx.createRadialGradient(x+3,y-2,1,x+3,y-2,size*1.5);
    shade.addColorStop(0,"#051923dd");shade.addColorStop(1,"#08202a00");
    ctx.fillStyle=shade;
    ctx.fillRect(x-size*2,y-size*2,size*4,size*4);
    const tint=[0x536f33,0x41724b,0x39614b,0x7c863b,0x335d39][Math.floor(rand()*5)];
    for(let j=0;j<9;j++){
      const r=rand()*size*.8,a=rand()*Math.PI*2;
      const p=foot.clone();
      p.x+=r*Math.cos(a);p.z+=r*Math.sin(a);p.y=size*1.75-r*.7;
      crowns.push([p,size*(.45+rand()*.38),tint]);
    }
  }
  function lamp(x,y){
    const foot=point(x,y),bulb=foot.clone().setY(16);
    lamps.push(foot,bulb);glows.push(bulb);
    const glow=ctx.createRadialGradient(x,y,0,x,y,21);
    glow.addColorStop(0,"#ffe196d8");glow.addColorStop(1,"#ffbe6500");
    ctx.fillStyle=glow;ctx.fillRect(x-21,y-21,42,42);
  }
  const lanes=[[212,384,366,318],[366,318,698,263],[698,263,925,221],[925,221,1128,250],[1128,250,1436,350]];
  for(const [x,y,u,v] of lanes){
    const num=Math.round((u-x)/32);
    for(let j=0;j<num;j++){
      const t=(j+.5)/num,px=x+(u-x)*t,py=y+(v-y)*t;
      const offset=px>390&&px<566?-7:0;
      lamp(px,py+16+offset);
      if(px<391||px>463&&px<704||px>1040&&px<1110||px>1370) tree(px+8,py+26+offset,8+rand()*5);
      if(j%2===1) tree(px,py-19,7+rand()*5);
    }
  }
  for(const [x,y] of [[490,362],[501,365],[521,371],[581,323],[606,316],[634,332],[646,336],[678,353],[698,370],[714,375],[728,351],[420,378],[444,391],[1096,328],[1082,311],[1068,306],[1271,313],[1286,320],[1429,383],[1447,390],[1460,395]]) tree(x,y,10+rand()*6);
  // One instanced mesh for the tree canopy. The brighter tips pick up the sky.
  const foliage=new THREE.IcosahedronGeometry(1,1);
  const shades=[];
  for(let i=0;i<foliage.attributes.position.count;i++){
    const brightness=.19+1.17*(foliage.attributes.position.getY(i)+1)*.5;
    shades.push(brightness,brightness,brightness*.93);
  }
  foliage.setAttribute("color",new THREE.Float32BufferAttribute(shades,3));
  const grove=new THREE.InstancedMesh(foliage,new THREE.MeshBasicMaterial({vertexColors:true,toneMapped:false}),crowns.length);
  crowns.forEach(([p,r,tint],i)=>{
    grove.setMatrixAt(i,new THREE.Matrix4().makeScale(r,r*1.12,r).setPosition(p));
    grove.setColorAt(i,new THREE.Color(tint));
  });
  world.add(grove);
  lines(posts,0x453a30,1);
  lines(lamps,0xddc399,.85);
  world.add(new THREE.Points(new THREE.BufferGeometry().setFromPoints(glows),
    new THREE.PointsMaterial({color:0xffdd98,size:2.3,sizeAttenuation:false,toneMapped:false})));

  const lawnMap=new THREE.CanvasTexture(ground);
  lawnMap.colorSpace=THREE.SRGBColorSpace;
  lawnMap.anisotropy=photo.anisotropy;
  const outline=[[22,455],[44,426],[365,288],[725,239],[940,195],[1140,230],[1475,345],[1617,447],[1655,489],[1647,516],[1551,573],[1434,611],[1318,646],[1100,743],[949,785],[784,769],[659,789],[590,778],[110,575],[124,535],[33,480]];
  cap(outline,0,surface(lawnMap));
  const edge=new THREE.LineBasicMaterial({color:0x53dbff,toneMapped:false});
  for(const depth of [0,18,42]){
    const rim=outline.map(([x,y])=>point(x,y+depth,-depth));
    world.add(new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(rim),edge));
  }
  const band=document.createElement("canvas");
  band.width=256;band.height=64;
  const ink=band.getContext("2d");
  const ramp=ink.createLinearGradient(0,0,0,64);
  for(const [t,color] of [[0,"#5396af"],[.12,"#143450"],[.45,"#091727"],[.5,"#204b6b"],[.9,"#0e273e"],[1,"#3f8fb4"]]) ramp.addColorStop(t,color);
  ink.fillStyle=ramp;
  ink.fillRect(0,0,256,64);
  for(let x=0;x<256;x+=16){
    ink.fillStyle="#568aad";ink.fillRect(x,5,1,15);
    ink.fillStyle="#3283b6";ink.fillRect(x,48,8,2);
  }
  const skin=new THREE.CanvasTexture(band);
  skin.colorSpace=THREE.SRGBColorSpace;
  skin.wrapS=THREE.RepeatWrapping;
  const chassis=surface(skin);
  outline.forEach(([x,y],i)=>{
    const [u,v]=outline[(i+1)%outline.length];
    const len=point(x,y).distanceTo(point(u,v))*1672/220;
    face([point(x,y),point(u,v),point(u,v+42,-42),point(x,y+42,-42)],
      [[0,0],[len,0],[len,941],[0,941]],chassis);
  });
  const grid=new THREE.GridHelper(9000,90,0x10314b,0x10314b);
  const positions=grid.geometry.attributes.position;
  const gridColors=grid.geometry.attributes.color;
  for(let i=0;i<gridColors.count;i++){
    // Keep the horizon quiet on low-angle views.
    const distance=Math.min(Math.abs(positions.getX(i)),Math.abs(positions.getZ(i)));
    const factor=1-THREE.MathUtils.smoothstep(distance,900,3900);
    gridColors.setXYZ(i,gridColors.getX(i)*factor,gridColors.getY(i)*factor,gridColors.getZ(i)*factor);
  }

  grid.position.y=-52;
  grid.material.transparent=true;
  grid.material.opacity=0.45;
  world.add(grid);
  let rotating=false;
  let lastTick=0;
  function stop(){
    cancelAnimationFrame(animation);
    rotating=false;
    document.getElementById("rotate").setAttribute("aria-pressed","false");
  }
  function orbit(now){
    if (!rotating) return;
    if(container.clientWidth && !document.hidden && !pins.matches(":hover")){
      view.angle+=Math.min(100,now-lastTick)*0.00011;
      render();
    }
    lastTick=now;
    if(rotating) animation=requestAnimationFrame(orbit);
  }
  let animation;
  function auto(){
    cancelAnimationFrame(animation);
    if(rotating) return stop();
    focus.set(0,0,0);
    rotating=true;
    document.getElementById("rotate").setAttribute("aria-pressed","true");
    lastTick=performance.now();
    animation=requestAnimationFrame(orbit);
  }
  function preset(tilt=DEFAULT_VIEW.tilt,scale=1){
    stop();
    focus.set(0,0,0);
    Object.assign(view,DEFAULT_VIEW,{tilt,scale});
    schedule();
  }
  function locate(id){
    const marker=markers.find(({pin})=>pin.dataset.camera===id);
    if(!marker) return;
    stop();
    const start={...view},origin=focus.clone(),time=performance.now();
    const targetAngle=Math.round(start.angle/(Math.PI*2))*Math.PI*2;
    const instant=matchMedia("(prefers-reduced-motion: reduce)").matches;
    function fly(now){
      const t=instant?1:THREE.MathUtils.clamp((now-time)/850,0,1);
      const ease=t*t*(3-2*t);
      view.angle=THREE.MathUtils.lerp(start.angle,targetAngle,ease);
      view.tilt=THREE.MathUtils.lerp(start.tilt,.46,ease);
      view.scale=THREE.MathUtils.lerp(start.scale,.59,ease);
      focus.lerpVectors(origin,marker.location,ease);
      render();
      if(t<1) animation=requestAnimationFrame(fly);
    }
    animation=requestAnimationFrame(fly);

  }
  let scheduled=false;
  function schedule(){
    if (!scheduled) {
      scheduled=true;
      requestAnimationFrame(() => { scheduled=false; render(); });
    }
  }

  function render() {
    const width=container.clientWidth,height=container.clientHeight;
    if (!width || !height) return;
    camera.aspect = width / height;
    const panels=document.getElementById("hud-left");
    const margin=width>=620 && panels.offsetWidth ? panels.offsetLeft+panels.offsetWidth+8 : 0;
    const fitW=width/Math.max(260,width-2*margin);
    const fitH=margin ? height/Math.max(240,height-128) : 1;
    const halfHeight=Math.max(471*fitH,845*fitW/camera.aspect);
    camera.left=-halfHeight*camera.aspect;
    camera.right=halfHeight*camera.aspect;
    camera.top=halfHeight;
    camera.bottom=-halfHeight;
    camera.zoom=1/view.scale;
    camera.updateProjectionMatrix();
    const radius = 4000;
    camera.position.set(focus.x+radius*Math.cos(view.tilt)*Math.sin(view.angle),
      radius*Math.sin(view.tilt)+focus.y,focus.z+radius*Math.cos(view.tilt)*Math.cos(view.angle));
    camera.lookAt(focus);
    if (renderer.domElement.clientWidth !== width || renderer.domElement.clientHeight !== height ||
        renderer.domElement.width !== Math.floor(width * renderer.getPixelRatio()) ||
        renderer.domElement.height !== Math.floor(height * renderer.getPixelRatio())) renderer.setSize(width,height,false);
    renderer.render(world,camera);
    const occupied=[];
    for(const {pin,location} of markers){
      const position=location.clone().project(camera);
      const x=(position.x*0.5+0.5)*width;
      const y=(-position.y*0.5+0.5)*height;
      pin.hidden=x<0 || x>width || y<0 || y>height;
      if(pin.hidden) continue;
      const half=pin.offsetWidth/2;
      const left=THREE.MathUtils.clamp(x,half+5,width-half-5);
      let top=Math.max(pin.offsetHeight+6,y-17);
      for(const other of occupied){
        if(Math.abs(other.left-left)<half+other.half+6 && Math.abs(other.top-top)<pin.offsetHeight+6){
          top=other.top-pin.offsetHeight-6;
        }
      }
      occupied.push({left,top,half});
      pin.style.left=left+"px";
      pin.style.top=Math.max(pin.offsetHeight+4,top)+"px";
      pin.style.setProperty("--stem",Math.max(0,y-top)+"px");
    }
  }

  const resize = new ResizeObserver(schedule);
  resize.observe(container);
  let pointer;
  container.addEventListener("pointerdown", event => {
    if (event.button !== 0 || !event.isPrimary) return;
    stop();
    renderer.domElement.focus({preventScroll:true});
    pointer={x:event.clientX,y:event.clientY,id:event.pointerId};
    container.setPointerCapture(event.pointerId);
  });
  container.addEventListener("pointermove", event => {
    if (!pointer || pointer.id!==event.pointerId) return;
    view.angle -= (event.clientX-pointer.x)*0.008;
    view.tilt = THREE.MathUtils.clamp(view.tilt+(event.clientY-pointer.y)*0.005,0.12,1.56);
    pointer.x=event.clientX;pointer.y=event.clientY;
    schedule();
  });
  const end = event => { if (pointer?.id===event.pointerId) pointer=null; };
  container.addEventListener("pointerup",end);
  container.addEventListener("pointercancel",end);
  container.addEventListener("lostpointercapture",end);
  const zoom = factor => {
    stop();
    view.scale=THREE.MathUtils.clamp(view.scale*factor,0.58,2.25);
    schedule();
  };
  container.addEventListener("wheel",event => {
    event.preventDefault();
    zoom(event.deltaY>0?1.08:0.92);
  },{passive:false});
  renderer.domElement.addEventListener("keydown",event => {
    const controls={
      ArrowLeft:()=>{view.angle+=0.15;}, ArrowRight:()=>{view.angle-=0.15;},
      ArrowUp:()=>{view.tilt=Math.min(1.56,view.tilt+0.08);},
      ArrowDown:()=>{view.tilt=Math.max(0.12,view.tilt-0.08);},
      "+":()=>zoom(0.86), "=":()=>zoom(0.86), "-":()=>zoom(1.16),
    };
    if (!Object.hasOwn(controls,event.key)) return;
    event.preventDefault();
    stop();
    controls[event.key]();
    schedule();
  });
  schedule();
  return {resize:schedule,zoom:factor=>zoom(1/factor),reset:()=>preset(),locate,stop,auto,
    aerial:()=>preset(1.46,1.87),front:()=>preset(0.16),panorama:()=>preset(0.36,1.08),
    daylight(enabled){
      world.background.set(enabled ? 0xb7d7ee : 0x061320);
      grid.material.opacity=enabled ? 0.17 : 0.45;
      schedule();
    }
  };
}
