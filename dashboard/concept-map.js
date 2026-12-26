const footprint = [
  [0.649,0.485],[0.667,0.461],[0.718,0.419],[0.757,0.402],
  [0.813,0.392],[0.870,0.412],[0.906,0.434],[0.903,0.542],
  [0.853,0.582],[0.798,0.611],[0.752,0.631],[0.705,0.608],
  [0.666,0.574],[0.646,0.541],
];

export function createConceptMap(viewport, plane, canvas, zone) {
  const context = canvas.getContext("2d");
  const view = {scale:1,x:0,y:0,pitch:0,yaw:0};
  let active = false;
  let pointer;
  zone.style.clipPath = "polygon(" + footprint.map(([x,y]) => `${x*100}% ${y*100}%`).join(",") + ")";

  function applyView() {
    const xLimit = viewport.clientWidth * (view.scale-1) * 0.46;
    const yLimit = viewport.clientHeight * (view.scale-1) * 0.46;
    view.x = Math.min(xLimit,Math.max(-xLimit,view.x));
    view.y = Math.min(yLimit,Math.max(-yLimit,view.y));
    plane.style.transform = `translate(${view.x}px,${view.y}px) perspective(1050px) rotateX(${view.pitch}deg) rotateY(${view.yaw}deg) scale(${view.scale})`;
    viewport.classList.toggle("is-zoomed",view.scale > 1);
  }

  function draw() {
    if (!context) return;
    const w = plane.clientWidth, h = plane.clientHeight;
    if (!w || !h) return;
    const pixelRatio = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(w * pixelRatio);
    canvas.height = Math.round(h * pixelRatio);
    context.setTransform(pixelRatio,0,0,pixelRatio,0,0);
    const outline = new Path2D();
    for (const [index,[x,y]] of footprint.entries()) {
      if (!index) outline.moveTo(x*w,y*h);
      else outline.lineTo(x*w,y*h);
    }
    outline.closePath();
    const glow = context.createLinearGradient(0,h*.39,0,h*.64);
    glow.addColorStop(0,active ? "#ffc8668c" : "#ffc8665c");
    glow.addColorStop(1,active ? "#d7842870" : "#df8c323a");
    context.fillStyle=glow;
    context.fill(outline);
    context.save();
    context.clip(outline);
    context.strokeStyle=active ? "#ffe3af5e" : "#ffe3af38";
    context.lineWidth=1;
    context.beginPath();
    for(let x=w*.61-h*.25;x<w*.93;x+=Math.max(7,w*.01)){
      context.moveTo(x,h*.37);
      context.lineTo(x+h*.27,h*.64);
    }
    context.stroke();
    context.restore();
    context.strokeStyle=active ? "#fff0ba" : "#ffcf7a";
    context.shadowColor="#ffc86b";
    context.shadowBlur=active ? 15 : 8;
    context.lineWidth=active ? 2.3 : 1.6;
    context.stroke(outline);
    context.shadowBlur=0;
    context.fillStyle="#ffe0a2";
    for(const index of [0,4,7,10,12]){
      const [x,y]=footprint[index];
      context.fillRect(x*w-2,y*h-2,4,4);
    }
  }

  function zoom(factor) {
    view.scale=Math.max(1,Math.min(2.45,view.scale*factor));
    applyView();
  }

  function rotate(dx,dy) {
    view.yaw=Math.max(-17,Math.min(17,view.yaw+dx));
    view.pitch=Math.max(-13,Math.min(13,view.pitch+dy));
    applyView();
  }

  viewport.addEventListener("wheel", event => {
    event.preventDefault();
    zoom(event.deltaY<0 ? 1.10 : 1/1.10);
  },{passive:false});
  viewport.addEventListener("contextmenu", event => {
    if (view.scale>1 && !event.target.closest(".map-marker")) event.preventDefault();
  });

  viewport.addEventListener("pointerdown", event => {
    if ((event.button!==0 && event.button!==2) || event.target.closest(".map-marker")) return;
    pointer={id:event.pointerId,x:event.clientX,y:event.clientY,dragging:false,pan:event.shiftKey||event.button===2};
    if (event.button===0 && event.target!==zone) viewport.focus({preventScroll:true});
  });
  viewport.addEventListener("pointermove", event => {
    if (pointer?.id !== event.pointerId) return;
    const dx=event.clientX-pointer.x,dy=event.clientY-pointer.y;
    if (!pointer.dragging) {
      if (Math.hypot(dx,dy)<4) return;
      pointer.dragging=true;
      viewport.setPointerCapture(event.pointerId);
      viewport.classList.add("dragging");
    }
    if (pointer.pan) {
      view.x+=dx;view.y+=dy;
      applyView();
    } else {
      rotate(dx*.11,-dy*.11);
    }
    pointer.x=event.clientX;pointer.y=event.clientY;
  });
  const finish = event => {
    if (pointer?.id !== event.pointerId) return;
    pointer=null;
    viewport.classList.remove("dragging");
  };
  viewport.addEventListener("pointerup",finish);
  viewport.addEventListener("pointercancel",finish);
  viewport.addEventListener("lostpointercapture",finish);
  viewport.addEventListener("pointerleave", event => {
    if (pointer?.id===event.pointerId && !pointer.dragging) finish(event);
  });
  viewport.addEventListener("keydown", event => {
    if (event.target!==viewport) return;
    const commands={
      ArrowLeft:()=>rotate(-3,0), ArrowRight:()=>rotate(3,0),
      ArrowUp:()=>rotate(0,3), ArrowDown:()=>rotate(0,-3),
      "+":()=>zoom(1.18), "=":()=>zoom(1.18), "-":()=>zoom(1/1.18),
    };
    if (!Object.hasOwn(commands,event.key)) return;
    event.preventDefault();
    commands[event.key]();
  });
  new ResizeObserver(() => { applyView(); draw(); }).observe(plane);
  return {
    zoom,
    reset() { view.scale=1;view.x=0;view.y=0;view.pitch=0;view.yaw=0;applyView(); },
    highlight(state) { active=state;draw(); },
  };
}
