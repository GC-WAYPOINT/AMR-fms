// 맵 캔버스: 그리기·확대·이동·선택 (static/fms.js 에서 옮김). React 밖에서 store 의 app 을 읽어 그린다.
// 편집기는 view.tools 에 {pointerDown, pointerMove, pointerUp, pointerCancel, draw, editingId, editingName} 을 등록한다.
import { app, patch, subscribe } from '../store.js'
import { request, mapURL, fmsAuth, enc } from '../api.js'
import { label, mapName } from '../labels.js'

export let canvas, ctx
const ui = {}   // stage, live(로봇 수), ruler(축척)
let loadToken = 0

export const view={
  tools:[],reservationPaint:null,mapId:null,
  image:null,meta:null,annotations:{
  },version:null,scale:1,tx:0,ty:0,w:0,h:0,hits:[],layers:{
    robots:true,heatmap:true,zones:true,obstacles:true,locations:true,docks:true,labels:true,reservations:false
  }
};
const editing=key=>view.tools.map(t=>t[key]).find(Boolean);
const delegate=(name,e)=>view.tools.some(t=>t[name]?.(e));
// 편집기가 방금 추가한 것이 보이도록 표시 항목을 켠다.
export function showLayer(key) {
  view.layers[key]=true;
  patch({});
}
export function select(hit) {
  if(!hit){patch({selection:null});return;}
  const d=hit.data;
  patch({selection:{...hit,key:hit.kind==='robot'?`robot:${d.robot_id}`:hit.kind==='location'?`location:${d.source}:${d.name}`:`zone:${d.zone_id}`}});
}
export function clearMap() {
  ++loadToken;
  for(const t of view.tools)t.cancel?.();
  Object.assign(view,{image:null,meta:null,version:null,mapId:null,hits:[],annotations:{}});
  if(app.annotations.locations)patch({annotations:{}});
  if(ui.live){ui.live.textContent='';ui.ruler.textContent='';}
  if(ctx)ctx.clearRect(0,0,view.w,view.h);
  if(app.selection)patch({selection:null});
}
// status: 'empty' | 'inactive' | 'loading' | 'ready' | 'error' 를 화면에 알려 준다.
export async function loadMap(status) {
  clearMap();
  if(!app.map){status('empty');return;}
  const map=app.detail?.maps.find(m=>m.map_id===app.map);
  if(!map?.active_version){status('inactive');return;}
  const token=loadToken,base=mapURL(),mapId=app.map,version=map.active_version;
  const file=name=>`${base}/files/${enc(name)}?version=${enc(version)}`;
  status('loading',mapName(app.map));
  try{
    const [meta,annotations]=await Promise.all([request(file('fms_map.json')),request(file('annotations.json'))]);
    const image=new Image();
    await new Promise((resolve,reject)=>{
      image.onload=resolve;image.onerror=()=>reject(new Error('맵 이미지를 불러오지 못했습니다.'));image.src=file(meta.image)+(fmsAuth.get()?'&api_key='+enc(fmsAuth.get()):'');
    });
    if(token!==loadToken)return;
    if(!Number.isFinite(meta.resolution)||meta.resolution<=0||!Number.isFinite(meta.origin_x)||!Number.isFinite(meta.origin_y))throw new Error('맵 좌표 정보가 올바르지 않습니다.');
    Object.assign(view,{image,meta,annotations,version,mapId});
    status('ready',mapName(mapId));
    patch({annotations});
    fit();
  }
  catch(e){
    if(token!==loadToken)return;
    status('error',e.message);
    throw e;
  }
}
export function resize() {
  const rect=ui.stage.getBoundingClientRect();
  if(!rect.width||!rect.height)return;
  const wasEmpty=!view.w;
  const cx=view.w/2,cy=view.h/2;
  view.tx+=(rect.width/2-cx);
  view.ty+=(rect.height/2-cy);
  view.w=rect.width;
  view.h=rect.height;
  const dpr=window.devicePixelRatio||1;
  canvas.width=Math.round(rect.width*dpr);
  canvas.height=Math.round(rect.height*dpr);
  ctx.setTransform(dpr,0,0,dpr,0,0);
  if(wasEmpty&&view.image)fit();
  else draw();
}
export function fit() {
  if(!view.image||!view.w)return;
  view.scale=Math.min((view.w-80)/view.image.width,(view.h-120)/view.image.height);
  view.tx=(view.w-view.image.width*view.scale)/2;
  view.ty=(view.h-view.image.height*view.scale)/2;
  draw();
}
// 충전 도킹 스테이션 아이콘: 벽에 붙는 납작한 직사각형. 로봇이 들어오는 쪽 면이 충전 단자(접점 두 개와 번개 표시)다.
// theta 는 도킹 완료 자세의 방향, side 는 단자 쪽 (+1 이면 진행 방향 앞, -1 이면 뒤). 중심(0,0) 기준이라 호출자가 translate 해 둔다.
const CHARGER_ICON={length:28,thickness:9,contact:3};
// 확대해도 아이콘이 맵 픽셀 MIN_ICON_MAP_PX 칸보다 작아 보이지 않게 하는 배율. extent 는 아이콘의 기본 크기(화면 px).
// view.scale 은 맵 픽셀 하나의 화면 크기라서, 줌인하면 아이콘이 최소 3칸 크기로 같이 커진다.
const MIN_ICON_MAP_PX=3;
export const iconScale=(extent,mapPx=MIN_ICON_MAP_PX)=>Math.max(1,mapPx*view.scale/extent);
// 충전기는 긴 변(가로)이 맵 픽셀 10칸보다 작아 보이지 않게 한다.
const CHARGER_MIN_MAP_PX=10;
const chargerScale=()=>iconScale(CHARGER_ICON.length,CHARGER_MIN_MAP_PX);
// 단자 면은 로봇이 들어오는 쪽: BACKWARD 진입이면 진행 방향 앞(+1), 아니면(없을 때 포함) 뒤(-1).
function chargerTerminalSide(l){
  const d=(app.dockStations||[]).find(x=>x.name===l.name);
  return d?.entry==='BACKWARD'?1:-1;
}
// 충전기 자체 노드인 진입 노드: 충전기와 점선으로 잇고 속이 빈 마름모로 그린다. 직접 정한 자리는 실선.
export function drawApproachMarker(p,q,color,custom,label){
  ctx.save();ctx.strokeStyle=color;ctx.lineWidth=1.2;ctx.setLineDash([3,3]);
  ctx.beginPath();ctx.moveTo(p.x,p.y);ctx.lineTo(q.x,q.y);ctx.stroke();ctx.setLineDash(custom?[]:[3,3]);
  const k=iconScale(14);
  ctx.translate(q.x,q.y);ctx.rotate(Math.PI/4);ctx.scale(k,k);ctx.fillStyle='#152334';ctx.lineWidth=1.8/k;
  ctx.fillRect(-5,-5,10,10);ctx.strokeRect(-5,-5,10,10);ctx.restore();
  if(label)text(label,q.x+9*k,q.y-9*k,color);
}
export function drawChargerIcon(color,theta,side,selected=false){
  const {length:L,thickness:T,contact:C}=CHARGER_ICON,h=T/2,k=chargerScale();
  ctx.save();ctx.rotate(theta||0);ctx.scale(k,k);
  ctx.lineWidth=(selected?3:2)/k;ctx.strokeStyle=color;ctx.fillStyle='#152334';
  ctx.beginPath();ctx.rect(-h,-L/2,T,L);ctx.fill();ctx.stroke();       // 본체
  ctx.fillStyle=color;
  ctx.fillRect(side>0?h-2.5:-h,-L/2+1,2.5,L-2);                          // 단자 면의 띠
  for(const y of [-L/4,L/4])ctx.fillRect(side>0?h:-h-C,y-1.5,C,3);       // 튀어나온 접점
  ctx.beginPath();                                                        // 번개 (본체 가운데)
  ctx.moveTo(-side*1.5,-4);ctx.lineTo(side*-0.5,0);ctx.lineTo(side*1.5,0);ctx.lineTo(-side*1.5,4);
  ctx.lineWidth=1.4/k;ctx.stroke();
  ctx.restore();
}
// 자동문 표식(진입점·대기열 자리): 꼭지각 36° 이등변 삼각형(너무 뾰족하면 클릭하기 어렵다). 뾰족한 꼭짓점이 좌표(p)에 놓이고,
// 몸통은 ang(향하는 방향)의 반대쪽으로 뻗는다. 편집기·보기 화면이 같이 쓴다.
export const DOOR_MARKER_HEIGHT=22;   // 화면 px, 꼭짓점에서 밑변까지
const DOOR_MARKER_HALF_ANGLE=18*Math.PI/180;   // 꼭지각의 절반 (밑변 반폭 = 높이·tan)
export const GATE_COLORS={wait:'#4fd1c5',exit:'#e2bd79'};   // 노드 있는 점유구역의 대기(청록)·출구(황색) node
export const DOOR_COLORS={a:'#4fd1c5',b:'#f6ad55'};   // 문 A 쪽(청록)·B 쪽(주황). 진입점과 그 쪽 대기열이 같은 색
// 대기열 자리 q 가 향하는 화면 각도: 줄의 앞 자리(없으면 진입점 head)쪽.
export function doorQueueAngles(points,head){
  let ahead=point(head);
  // theta 가 저장돼 있으면(직접 돌린 자리) 그 방향, 없으면 앞 자리 쪽
  return points.map(q=>{const p=point(q),a=typeof q.theta==='number'?q.theta:Math.atan2(ahead.y-p.y,ahead.x-p.x);ahead=p;return a;});
}
export function drawDoorMarker(p,ang,color,selected=false){
  const h=DOOR_MARKER_HEIGHT,half=h*Math.tan(DOOR_MARKER_HALF_ANGLE);
  const k=iconScale(h);
  ctx.save();ctx.translate(p.x,p.y);ctx.rotate(ang);ctx.scale(k,k);
  ctx.beginPath();ctx.moveTo(0,0);ctx.lineTo(-h,-half);ctx.lineTo(-h,half);ctx.closePath();
  ctx.fillStyle=color+(selected?'ff':'aa');ctx.strokeStyle=color;ctx.lineWidth=(selected?2.5:1.5)/k;
  ctx.fill();ctx.stroke();ctx.restore();
}

export function point(p) {
  const m=view.meta;
  return {
    x:view.tx+(p.x-m.origin_x)/m.resolution*view.scale,y:view.ty+(p.y-m.origin_y)/m.resolution*view.scale
  };
}
export function zoom(factor,x=view.w/2,y=view.h/2) {
  if(!view.image)return;
  const next=Math.max(.01,Math.min(30,view.scale*factor));
  const ratio=next/view.scale;
  view.tx=x-(x-view.tx)*ratio;
  view.ty=y-(y-view.ty)*ratio;
  view.scale=next;
  draw();
}
function mapRobots() {
  const m=app.detail?.maps.find(m=>m.map_id===app.map);
  if(!m||!view.image)return [];
  return [...app.robots.values()].filter(r=>r.state?.pose&&r.state.map_id===m.map_uid&&r.state.map_version===view.version);
}
function isFresh(r) {
  return ['ONLINE','UNREGISTERED'].includes(r.liveness)&&r.last_state_at&&Date.now()/1000-r.last_state_at<=3;
}
export function text(t,x,y,color='#dbe7f5') {
  ctx.font='12px "Apple SD Gothic Neo", sans-serif';
  ctx.lineWidth=4;
  ctx.strokeStyle='#0d131ce8';
  ctx.strokeText(t,x,y);
  ctx.fillStyle=color;
  ctx.fillText(t,x,y);
}
// 맵 전역 장애물: 로봇이 보고한 정지 장애물을 FMS 가 일정 시간 기억한다 (traffic.obstacles). 가까운 칸끼리 묶어 남은 시간을 보인다.
function obstacleRemaining(o) {
  return Math.max(0,o.expires_in-(Date.now()-(app.trafficFetchedAt||Date.now()))/1000);
}
function obstacleClusters(list) {
  const groups=[];
  for(const o of list){
    const near=groups.filter(g=>g.items.some(q=>Math.hypot(q.x-o.x,q.y-o.y)<=.25));
    const merged={items:[o]};
    for(const g of near){merged.items.push(...g.items);groups.splice(groups.indexOf(g),1);}
    groups.push(merged);
  }
  return groups;
}
function drawObstacles() {
  if(!view.layers.obstacles)return;
  const list=app.traffic?.obstacles||[];
  if(!list.length)return;
  const res=view.meta.resolution;
  ctx.save();
  for(const o of list){
    const a=point({x:o.x-o.width/2,y:o.y-o.height/2}),w=Math.max(4,o.width/res*view.scale),h=Math.max(4,o.height/res*view.scale);
    ctx.fillStyle='#ff9f4338';ctx.fillRect(a.x,a.y,w,h);
    ctx.strokeStyle='#ff9f43';ctx.lineWidth=1.5;ctx.setLineDash([3,2]);ctx.strokeRect(a.x,a.y,w,h);
  }
  ctx.setLineDash([]);
  for(const g of obstacleClusters(list)){
    const left=Math.min(...g.items.map(o=>point({x:o.x-o.width/2,y:0}).x)),top=Math.min(...g.items.map(o=>point({x:0,y:o.y-o.height/2}).y));
    const sec=Math.min(...g.items.map(obstacleRemaining)),m=Math.floor(sec/60),s=String(Math.floor(sec%60)).padStart(2,'0');
    text(`장애물 ${g.items.length>1?g.items.length+'칸 · ':''}${m}:${s}`,left,top-6,sec<30?'#ff6b6b':'#ffb870');
  }
  ctx.restore();
}
function drawCongestionHeatmap() {
  if(!view.layers.heatmap)return;
  const nodes=app.congestionHeatmap?.nodes||[];
  if(!nodes.length)return;
  ctx.save();
  for(const node of nodes){
    if(!Number.isFinite(node.x)||!Number.isFinite(node.y))continue;
    const p=point(node),intensity=Math.max(0,Math.min(1,Number(node.intensity)||0));
    const radius=14+intensity*30;
    const gradient=ctx.createRadialGradient(p.x,p.y,2,p.x,p.y,radius);
    gradient.addColorStop(0,`rgba(224, 73, 86, ${.28+intensity*.45})`);
    gradient.addColorStop(1,'rgba(224, 73, 86, 0)');
    ctx.fillStyle=gradient;ctx.beginPath();ctx.arc(p.x,p.y,radius,0,Math.PI*2);ctx.fill();
    ctx.strokeStyle=intensity>.66?'#e04956':intensity>.33?'#e18a3b':'#d5b646';
    ctx.lineWidth=1.5;ctx.beginPath();ctx.arc(p.x,p.y,5,0,Math.PI*2);ctx.stroke();
    if(view.layers.labels)text(`${Number(node.expected_wait_s||0).toFixed(1)}초`,p.x+8,p.y-8,ctx.strokeStyle);
  }
  ctx.restore();
}
export function draw() {
  ctx.clearRect(0,0,view.w,view.h);
  if(!view.image||!view.meta||view.mapId!==app.map)return;
  ctx.imageSmoothingEnabled=false;
  ctx.drawImage(view.image,view.tx,view.ty,view.image.width*view.scale,view.image.height*view.scale);
  view.hits=[];
  drawCongestionHeatmap();
  if(view.layers.zones)for(const z of view.annotations.zones||[]){
    if(editing('editingId')===z.zone_id)continue;
    const pts=z.polygon.map(point);
    if(pts.length<3)continue;
    ctx.beginPath();
    pts.forEach((p,i)=>i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y));
    ctx.closePath();
    const traffic=z.type==='occupancy'?app.traffic?.zones.find(t=>t.zone_id===z.zone_id):null;
    const color=z.type==='occupancy'?(traffic?.status==='blocked'?'#e57982':traffic?.status==='occupied'?'#e2bd79':'#59c8be'):z.type==='pickup'?'#f0a35e':z.type==='elevator'?'#ab9aee':z.type==='slow'?'#d6ad59':z.type==='oneway'?'#77a9e4':z.type==='work'?'#c9d65a':'#e57982';
    ctx.fillStyle=color+'32';
    ctx.fill();
    ctx.strokeStyle=color;
    ctx.lineWidth=1.5;
    ctx.stroke();
    view.hits.push({
      kind:'zone',data:z,pts
    });
    if(z.type==='occupancy'){
      if(z.door){
        // 자동문: 양쪽 진입점만 그린다 (방향별 대기·출구는 이 둘에서 파생)
        const pa=point(z.door.node_a),pb=point(z.door.node_b),toB=Math.atan2(pb.y-pa.y,pb.x-pa.x);
        for(const [p,ang,title,c] of [[pa,toB,'문 A',DOOR_COLORS.a],[pb,toB+Math.PI,'문 B',DOOR_COLORS.b]]){
          drawDoorMarker(p,ang,c);
          if(view.layers.labels)text(title,p.x+9*iconScale(DOOR_MARKER_HEIGHT),p.y-9*iconScale(DOOR_MARKER_HEIGHT),c);
        }
        // 대기열 자리 (진입점 바로 뒤부터 줄 끝까지). 앞 로봇 쪽을 향한다.
        for(const [side,head] of [['a',z.door.node_a],['b',z.door.node_b]]){
          const q=z.door['queue_'+side]||[],angs=doorQueueAngles(q,head),c=DOOR_COLORS[side];
          q.forEach((pose,k)=>{
            const p=point(pose);drawDoorMarker(p,angs[k],c);
            if(view.layers.labels)text(`${side.toUpperCase()} 줄 ${k+2}`,p.x+9*iconScale(DOOR_MARKER_HEIGHT),p.y-9*iconScale(DOOR_MARKER_HEIGHT),c);
          });
        }
        if(view.layers.labels&&traffic?.door?.door)text(`문 ${traffic.door.door}`,pts[0].x+6,pts[0].y+46,color);
      }else for(const g of z.gates||[]){
        // 노드 있는 점유구역: 대기·출구 node 와 대기열 자리를 자동문처럼 삼각형으로 그린다 (뾰족한 끝 = 좌표, 향하는 방향).
        const gk=9*iconScale(DOOR_MARKER_HEIGHT);
        for(const [pose,title,c] of [[g.wait,'입구',GATE_COLORS.wait],[g.exit,'출구',GATE_COLORS.exit]]){
          const p=point(pose);drawDoorMarker(p,pose.theta||0,c);
          if(view.layers.labels)text(title,p.x+gk,p.y-gk,c);
        }
        const q=g.queue||[],angs=doorQueueAngles(q,g.wait);
        q.forEach((pose,k)=>{
          const p=point(pose);drawDoorMarker(p,angs[k],GATE_COLORS.wait);
          if(view.layers.labels)text(`입구 줄 ${k+2}`,p.x+gk,p.y-gk,GATE_COLORS.wait);
        });
      }
      if(traffic&&traffic.status!=='free')text(traffic.status==='blocked'?'확인 필요':`${traffic.status==='occupied'?'점유':'예약'} ${traffic.owner||''}`,pts[0].x+6,pts[0].y+32,color);
    }
    const station=z.type==='pickup'?app.pickupStations.find(s=>s.station_id===z.zone_id):null;
    if(station){
      // 표시용 구역과 픽업·반납 node 의 연결선. node 는 구역 밖일 수 있다.
      const c=pts.reduce((a,p)=>({x:a.x+p.x/pts.length,y:a.y+p.y/pts.length}),{x:0,y:0});
      for(const [pose,stroke] of [[station.node,color],[station.return_node,'#5ec8f0']]){
        if(!pose)continue;
        const n=point(pose);
        ctx.save();ctx.strokeStyle=stroke;ctx.setLineDash([4,4]);ctx.beginPath();ctx.moveTo(c.x,c.y);ctx.lineTo(n.x,n.y);ctx.stroke();ctx.restore();
      }
    }
    if(view.layers.labels&&view.scale/view.meta.resolution>12)text(station?.name||z.name||label(z.type),pts[0].x+6,pts[0].y+16,color);
  }
  drawObstacles();
  view.reservationPaint?.();
  const locs=[...(view.annotations.locations||[]).map(l=>({
    ...l,source:'맵',pose:l.pose
  })),...app.locations.filter(l=>l.map_id===app.map).map(l=>({
    ...l,source:'등록',pose:l
  }))];
  for(const l of locs){
    if(l.zone_id&&editing('editingId')===l.zone_id)continue;
    if(editing('editingName')===l.name)continue;   // 편집 중인 목적지는 편집기가 그린다
    const dock=['charger','parking'].includes(l.type);
    if(!(dock?view.layers.docks:view.layers.locations))continue;
    const p=point(l.pose),selected=app.selection?.key===`location:${l.source}:${l.name}`;
    const color=l.type==='charger'?'#77d8c3':l.type==='parking'?'#b3a1ed':l.type==='pickup'?'#f0a35e':l.type==='tray_return'?'#5ec8f0':l.type==='storage'?'#a3c46b':l.type==='buffer'?'#c49a6b':'#e2bd79';
    const ik=l.type==='charger'?chargerScale():iconScale(dock?16:14),k=l.type==='charger'?1:ik;   // 충전기 아이콘은 스스로 배율을 적용한다
    ctx.save();
    ctx.translate(p.x,p.y);ctx.scale(k,k);
    ctx.strokeStyle=color;
    ctx.fillStyle='#152334';
    ctx.lineWidth=(selected?3:2)/k;
    if(l.type==='charger'){
      // 단자는 진입 노드 쪽 면. 진입 노드가 없으면 FORWARD 진입(뒤쪽에서 들어옴)으로 본다.
      drawChargerIcon(color,l.pose.theta||0,chargerTerminalSide(l),selected);
    }
    else if(dock){
      ctx.beginPath();
      ctx.rect(-8,-8,16,16);
      ctx.fill();
      ctx.stroke();
      text('P',-4,4,color);
    }
    else{
      ctx.rotate(Math.PI/4);
      ctx.fillRect(-5,-5,10,10);
      ctx.strokeRect(-5,-5,10,10);
      ctx.rotate(-Math.PI/4);
    }
    if(l.type!=='charger'){
      ctx.rotate(l.pose.theta||0);
      ctx.beginPath();
      ctx.moveTo(10,0);
      ctx.lineTo(23,0);
      ctx.lineTo(18,-4);
      ctx.moveTo(23,0);
      ctx.lineTo(18,4);
      ctx.stroke();
    }
    ctx.restore();
    const mark=l.type==='pickup'?'⇲ ':l.type==='tray_return'?'⇱ ':'';
    if(view.layers.labels&&(dock||mark||view.scale/view.meta.resolution>16||selected))text(mark+l.name,p.x+13*ik,l.type==='tray_return'?p.y+24*ik:p.y-12*ik,color);
    view.hits.push({
      kind:'location',data:l,x:p.x,y:p.y,r:15*ik
    });
  }
  if(view.layers.docks){   // 충전기 자체 노드: 진입 노드
    for(const d of app.dockStations||[]){
      if(editing('editingName')===d.name||!d.approach)continue;
      drawApproachMarker(point(d),point(d.approach),'#77d8c3',d.approach.custom,view.layers.labels&&view.scale/view.meta.resolution>10?`${d.name} 진입`:'');
    }
  }
  const robots=mapRobots();
  for(const r of robots){
    if(!view.layers.robots)break;
    const p=point(r.state.pose),fresh=isFresh(r),bad=['ERROR','EMERGENCY'].includes(r.state.state);
    const color=bad?'#f2848c':r.state.state==='BUSY'?'#6aabff':'#77d8c3';
    const size=Math.max(12,Math.min(34,(r.state.width||.5)/view.meta.resolution*view.scale/2));
    ctx.save();
    ctx.globalAlpha=fresh?1:.45;
    ctx.translate(p.x,p.y);
    if(app.selection?.key===`robot:${r.robot_id}`){
      ctx.beginPath();
      ctx.arc(0,0,size+7,0,Math.PI*2);
      ctx.strokeStyle='#fff';
      ctx.lineWidth=1;
      ctx.stroke();
    }
    ctx.rotate(r.state.pose.theta||0);
    ctx.fillStyle='#17324b';
    ctx.strokeStyle=color;
    ctx.lineWidth=2;
    ctx.beginPath();
    ctx.roundRect(-size,-size*.7,size*2,size*1.4,4);
    ctx.fill();
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(size-3,0);
    ctx.lineTo(size-10,-5);
    ctx.lineTo(size-10,5);
    ctx.closePath();
    ctx.fillStyle=color;
    ctx.fill();
    ctx.restore();
    text(`${r.robot_id}${fresh?'':' · 수신 지연'}`,p.x+size+8,p.y+4,fresh?color:'#c5ceda');
    view.hits.push({
      kind:'robot',data:r,x:p.x,y:p.y,r:size+8
    });
  }
  const predicted=app.congestionHeatmap?.count||0;
  const heatmapText=view.layers.heatmap?`혼잡 예측 ${predicted}곳`:'혼잡 표시 꺼짐';
  ui.live.textContent=`로봇 ${robots.length}대 · ${heatmapText}${view.layers.robots?'':' · 로봇 표시 꺼짐'}`;
  const ppm=view.scale/view.meta.resolution;
  const meters=Math.pow(10,Math.floor(Math.log10(90/ppm)));
  const width=meters*ppm;
  ui.ruler.style.width=`${width}px`;
  ui.ruler.textContent=`${meters} m`;
  for(const t of view.tools)t.draw?.();
}
function inside(p,pts) {
  let result=false;
  for(let i=0,j=pts.length-1;i<pts.length;j=i++){
    const a=pts[i],b=pts[j];
    if((a.y>p.y)!==(b.y>p.y)&&p.x<(b.x-a.x)*(p.y-a.y)/(b.y-a.y)+a.x)result=!result;
  }
  return result;
}

// 캔버스를 연결하고 정리 함수를 돌려준다.
export function attach(elements) {
  canvas=elements.canvas;ctx=canvas.getContext('2d');
  Object.assign(ui,{stage:elements.stage,live:elements.live,ruler:elements.ruler});
  view.w=0;view.h=0;
  let drag=null;
canvas.onpointerdown=e=>{
  if(e.button!==0)return;
  if(delegate('pointerDown',e))return;
  drag={
    x:e.clientX,y:e.clientY,tx:view.tx,ty:view.ty,moved:false
  };
  canvas.setPointerCapture(e.pointerId);
};
canvas.onpointermove=e=>{
  if(delegate('pointerMove',e))return;
  if(!drag)return;
  const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
  if(Math.hypot(dx,dy)>4)drag.moved=true;
  view.tx=drag.tx+dx;
  view.ty=drag.ty+dy;
  draw();
};
canvas.onpointerup=e=>{
  if(delegate('pointerUp',e))return;
  if(!drag)return;
  const click=!drag.moved;
  drag=null;
  canvas.releasePointerCapture(e.pointerId);
  if(!click)return;
  const rect=canvas.getBoundingClientRect(),p={
    x:e.clientX-rect.left,y:e.clientY-rect.top
  };
  const hit=[...view.hits].reverse().find(h=>h.pts?inside(p,h.pts):Math.hypot(p.x-h.x,p.y-h.y)<h.r);
  select(hit||null);
};
canvas.onpointercancel=()=>{
  drag=null;
  delegate('pointerCancel');
};
  const wheel=e=>{
    e.preventDefault();const r=canvas.getBoundingClientRect();zoom(Math.exp(-e.deltaY*.0015),e.clientX-r.left,e.clientY-r.top);
  };
  canvas.addEventListener('wheel',wheel,{passive:false});
  const observer=new ResizeObserver(resize);
  observer.observe(ui.stage);
  const unsubscribe=subscribe(draw);
  // 남은 시간이 1초마다 줄어 보이도록 장애물이 있을 때만 다시 그린다.
  const timer=setInterval(()=>{if(app.traffic?.obstacles?.length)draw();},1000);
  return ()=>{
    observer.disconnect();unsubscribe();clearInterval(timer);
    canvas.removeEventListener('wheel',wheel);
    canvas.onpointerdown=canvas.onpointermove=canvas.onpointerup=canvas.onpointercancel=null;
    clearMap();
  };
}
