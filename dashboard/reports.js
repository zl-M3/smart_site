const byId=id=>document.getElementById(id);
const plots=new Map();
const palette=["#4dd6ff","#ffb260","#7e96ff","#58e1b3","#fb768d"];
function plot(id,options){
  const node=byId(id);
  if(!node.clientWidth || !node.clientHeight || !window.echarts) return;
  if(!plots.has(id)){
    const instance=window.echarts.init(node);
    plots.set(id,instance);
    new ResizeObserver(()=>{if(node.clientWidth) instance.resize();}).observe(node);
  }
  plots.get(id).setOption(options,true);
}
export function renderCharts(events,days,nameOf){
  const totals=days.map(()=>0);
  const types=new Map();
  for(const item of events){
    const time=+new Date(item.timestamp);
    const index=days.findLastIndex(day=>time>=day.getTime());
    if(index<0 || time>Date.now()) continue;
    totals[index]++;
    const label=nameOf(item);
    types.set(label,(types.get(label)||0)+1);
  }
  const tooltip={trigger:"axis",renderMode:"richText",backgroundColor:"#0d263b",textStyle:{color:"#ebf8ff"}};
  const line={
    tooltip,grid:{top:15,left:30,right:22,bottom:25},
    xAxis:{type:"category",boundaryGap:false,data:days.map(d=>(d.getMonth()+1)+"/"+d.getDate()),axisLabel:{color:"#8daac3",fontSize:10},axisTick:{show:false},axisLine:{show:false}},
    yAxis:{type:"value",minInterval:1,splitNumber:3,axisLabel:{color:"#8daac3",fontSize:10},splitLine:{lineStyle:{color:"#244059",type:"dashed"}}},
    series:[{name:"告警",type:"line",smooth:0.3,data:totals,symbol:"circle",symbolSize:6,itemStyle:{color:"#60e6ff"},areaStyle:{color:{type:"linear",x:0,y:0,x2:0,y2:1,colorStops:[{offset:0,color:"#0eabec90"},{offset:1,color:"#0c356000"}]}}}]
  };
  plot("trend",line);
  plot("trend-small",line);
  const diff=totals[6]-totals[5];
  byId("compare").textContent="今日 "+totals[6]+" 条 · 较昨日"+(diff===0?"持平":(diff>0?"增加 ":"减少 ")+Math.abs(diff)+" 条");
  plot("types",{
    color:palette, tooltip:{...tooltip,trigger:"item"},
    legend:{orient:"vertical",right:"3%",top:"center",textStyle:{color:"#bfd7ef",fontSize:11},icon:"circle",itemWidth:9,itemHeight:9,formatter:name=>name+"   "+types.get(name)},
    title:{text:String(totals.reduce((a,b)=>a+b,0)),subtext:"总计",left:"23%",top:"35%",textAlign:"center",textStyle:{color:"#dcf4ff",fontSize:22},subtextStyle:{color:"#89aac4"}},
    series:[{type:"pie",radius:["59%","80%"],center:["24%","50%"],label:{show:false},padAngle:2,data:Array.from(types,([name,value])=>({name,value}))}]
  });
  return totals[6];
}

// XLSX uses an Open XML package. Store text cells literally, including user-entered notes.
export function workbook(rows){
  const encoder=new TextEncoder();
  const ns="http://schemas.openxmlformats.org/";
  const sheetNS=ns+"spreadsheetml/2006/main";
  const relationshipNS=ns+"officeDocument/2006/relationships";
  function rel(type,target){
    return '<Relationships xmlns="'+ns+'package/2006/relationships"><Relationship Id="rId1" Type="'+relationshipNS+'/'+type+'" Target="'+target+'"/></Relationships>';
  }
  function cell(text){
    const escaped=String(text??"").replace(/[\x00-\x08\x0b\x0c\x0e-\x1f]/g,"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");
    return '<c t="inlineStr"><is><t xml:space="preserve">'+escaped+'</t></is></c>';
  }
  const files={
    "[Content_Types].xml":'<Types xmlns="'+ns+'package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
    "_rels/.rels":rel("officeDocument","xl/workbook.xml"),
    "xl/workbook.xml":'<workbook xmlns="'+sheetNS+'" xmlns:r="'+relationshipNS+'"><sheets><sheet name="告警记录" sheetId="1" r:id="rId1"/></sheets></workbook>',
    "xl/_rels/workbook.xml.rels":rel("worksheet","worksheets/sheet1.xml"),
    "xl/worksheets/sheet1.xml":'<worksheet xmlns="'+sheetNS+'"><cols><col min="1" max="8" width="25" customWidth="1"/></cols><sheetData>'+rows.map(row=>"<row>"+row.map(cell).join("")+"</row>").join("")+"</sheetData></worksheet>"
  };
  const local=[],directory=[];
  const u16=n=>[n&255,(n>>>8)&255];
  const u32=n=>[...u16(n),...u16(n>>>16)];
  let offset=0;
  for(const [path,xml] of Object.entries(files)){
    const data=encoder.encode(xml),name=encoder.encode(path);
    let crc=-1;
    for(const byte of data){
      crc^=byte;
      for(let i=0;i<8;i++) crc=(crc>>>1)^((crc&1)?0xedb88320:0);
    }
    const fields=[...u16(20),...u16(0),...u16(0),...u16(0),...u16(33),...u32(~crc),...u32(data.length),...u32(data.length),...u16(name.length),...u16(0)];
    const header=new Uint8Array([...u32(0x04034b50),...fields,...name]);
    directory.push(...u32(0x02014b50),...u16(20),...fields,...new Array(10).fill(0),...u32(offset),...name);
    local.push(header,data);
    offset+=header.length+data.length;
  }
  const count=Object.keys(files).length;
  const end=new Uint8Array([...u32(0x06054b50),...u32(0),...u16(count),...u16(count),...u32(directory.length),...u32(offset),...u16(0)]);
  return new Blob([...local,new Uint8Array(directory),end],{type:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"});
}
