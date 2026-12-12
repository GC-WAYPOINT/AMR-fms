// static/map-points.js 에서 옮김. 목적지·도킹 스테이션 추가·이동.
import { app, patch, notify, run } from '../store.js'
import { request, mapURL, siteURL, enc } from '../api.js'
import { types } from '../labels.js'
import { refreshSite } from '../live.js'
import { view, canvas, ctx, draw, point, text, iconScale, drawChargerIcon, drawApproachMarker, showLayer } from '../map/view.js'

const $ = (s) => document.querySelector(s)
// 목적지와 물리 충전기는 별도 데이터다. 도킹 스테이션은 서버에서 둘을 함께 등록한다.
export function createPointEditor({ on, peers }) {
  const form=$('#mapPointForm'), panel=$('#mapPointEditor');
  const input=name=>form.elements.namedItem(name);
  let active=false,busy=false,kind='location',pose=null,gesture=null,baseVersion=null;
  // 편집 모드: 기존 목적지·충전소를 같은 패널에서 옮긴다. 충전소는 이름(=충전기 ID)을 못 바꾼다.
  let mode='create',editName=null,lockName=false,lockType=false;
  // 충전기의 진입 노드(자체 노드). null 이면 기본 위치(충전기에서 0.6 m)라 충전기를 따라다니고, 값이 있으면 직접 정한 자리다.
  let approach=null,approachWasCustom=false;
  function screen(e){const r=canvas.getBoundingClientRect();return {x:e.clientX-r.left,y:e.clientY-r.top};}
  function world(p){return {x:(p.x-view.tx)/view.scale*view.meta.resolution+view.meta.origin_x,
    y:(p.y-view.ty)/view.scale*view.meta.resolution+view.meta.origin_y};}
  function inBounds(p){const m=view.meta;return p.x>=m.origin_x&&p.y>=m.origin_y&&p.x<m.origin_x+m.width_px*m.resolution&&p.y<m.origin_y+m.height_px*m.resolution;}
  // 서버 charger_pool.DOCK_UNDOCK_DISTANCE 와 같은 거리: FORWARD 는 충전기 뒤쪽, BACKWARD 는 앞쪽
  const DOCK_APPROACH_DISTANCE=0.6;
  function chargerApproachPose(p,entry){
    const sign=entry==='BACKWARD'?1:-1;
    return {x:p.x+sign*DOCK_APPROACH_DISTANCE*Math.cos(p.theta),y:p.y+sign*DOCK_APPROACH_DISTANCE*Math.sin(p.theta),theta:p.theta};
  }
  const curApproach=()=>approach||chargerApproachPose(pose,input('entry').value);
  function sync(){
    for(const key of ['x','y','heading','approach_x','approach_y'])input(key).disabled=!pose||busy;
    $('#resetApproach').disabled=!pose||busy||!approach;
    $('#mapPointApproachRow').hidden=kind!=='dock';
    if(pose){input('x').value=Number(pose.x.toFixed(3));input('y').value=Number(pose.y.toFixed(3));input('heading').value=Number((pose.theta*180/Math.PI).toFixed(3));
      if(kind==='dock'){const a=curApproach();input('approach_x').value=Number(a.x.toFixed(3));input('approach_y').value=Number(a.y.toFixed(3));}}
    $('#saveMapPoint').disabled=!pose||busy;$('#cancelMapPoint').disabled=busy;
    input('name').disabled=busy||lockName;input('type').disabled=busy||kind==='dock'||lockType;input('entry').disabled=busy||kind!=='dock';
    $('#mapPointHint').textContent=busy?'위치를 저장하고 있습니다…':pose?'클릭해 위치를 옮기거나, 드래그·숫자 입력으로 방향을 조절하세요.':'맵에서 위치를 클릭하거나 드래그해 방향을 정하세요.';
  }
  function cancel(){active=false;approach=null;approachWasCustom=false;mode='create';editName=null;lockName=false;lockType=false;pose=null;gesture=null;panel.hidden=true;canvas.classList.remove('point-placing');draw();}
  function canLeave(){
    if(!active)return true;
    if(busy){notify('위치 저장이 끝날 때까지 기다려 주세요.');return false;}
    if(!confirm('저장하지 않은 위치 추가를 취소할까요?'))return false;
    cancel();return true;
  }
  function start(nextKind){
    $('#addObjectMenu').open=false;
    if(!view.image){notify('먼저 활성 맵을 선택하세요.');return;}
    if(!canLeave() || (peers.zone && !peers.zone.canLeave()))return;
    kind=nextKind;active=true;baseVersion=view.version;form.reset();pose=null;approach=null;approachWasCustom=false;
    mode='create';editName=null;lockName=false;lockType=false;
    for(const o of input('type').querySelectorAll('option[data-temp]'))o.remove();
    input('name').placeholder=kind==='dock'?'충전소-A':'작업 지점-A';
    $('#mapPointTitle').textContent=kind==='dock'?'도킹 스테이션 추가':'목적지 추가';
    $('#mapPointTypeLabel').hidden=kind==='dock';$('#mapPointEntryLabel').hidden=kind!=='dock';
    $('#mapPointDescription').textContent=kind==='dock'?'충전 도킹 위치와 작업 목적지를 함께 등록합니다. 저장하면 로봇에 새 맵을 전달합니다.':'저장하면 현재 맵의 작업 목적지로 사용할 수 있습니다.';
    patch({selection:null});$('#layers').open=false;panel.hidden=false;
    canvas.classList.add('point-placing');sync();input('name').focus();
  }
  // 목적지 복사: 원본 옆에 같은 용도·방향의 새 위치를 올려 두고, 옮긴 뒤 저장하면 새 목적지로 등록한다 (구역 복사와 같은 흐름).
  const COPYABLE=['station','waypoint','parking','other'];   // 위치 추가 폼이 만들 수 있는 용도
  const copyable=l=>COPYABLE.includes(l.type);
  function copyName(name){
    const taken=new Set((app.locations||[]).map(l=>l.name));let n=`${name} 복사`,i=2;
    while(taken.has(n))n=`${name} 복사 ${i++}`;
    return n;
  }
  function copy(l){
    if(!view.image){notify('먼저 활성 맵을 선택하세요.');return;}
    if(!copyable(l)){notify('이 용도의 목적지는 복사할 수 없습니다.');return;}
    if(!canLeave() || (peers.zone && !peers.zone.canLeave()))return;
    start('location');
    // 원본과 겹치지 않게 1 m 옆으로 놓는다. 맵 밖이면 반대쪽·아래·위 순서로 시도한다.
    const at=[[1,0],[-1,0],[0,1],[0,-1]].map(([dx,dy])=>({x:l.x+dx,y:l.y+dy})).find(inBounds)||{x:l.x,y:l.y};
    pose={x:at.x,y:at.y,theta:l.theta||0};
    input('name').value=copyName(l.name);input('type').value=l.type;
    $('#mapPointTitle').textContent='목적지 복사';
    $('#mapPointDescription').textContent='복사본을 원하는 위치로 옮긴 뒤 저장하세요. 이름·용도·방향은 원본과 같습니다.';
    sync();draw();notify('복사본을 원하는 위치로 옮긴 뒤 저장하세요.');
  }
  // 등록된 목적지·충전소 편집 (맵 정보창에서). 맵을 클릭하거나 끌어 옮기고, 숫자로도 고친다. 저장하면 같은 항목을 갱신한다.
  async function edit(l){
    if(!view.image){notify('먼저 활성 맵을 선택하세요.');return;}
    if(!canLeave() || (peers.zone && !peers.zone.canLeave()))return;
    const dock=l.type==='charger';
    let entry='FORWARD',saved=null;
    if(dock){
      try{const d=await request(`${mapURL()}/docking-stations/${enc(l.name)}`);entry=d.entry||'FORWARD';saved=d.approach;}
      catch(error){notify(`충전소 정보를 읽지 못했습니다: ${error.message}`);return;}
    }
    start(dock?'dock':'location');
    mode='edit';editName=l.name;lockName=dock;
    pose={x:l.x,y:l.y,theta:l.theta||0};
    input('name').value=l.name;
    if(dock){input('entry').value=entry;approach=saved?.custom?{x:saved.x,y:saved.y}:null;approachWasCustom=!!saved?.custom;}
    else{
      const select=input('type');
      if(![...select.options].some(o=>o.value===l.type)){   // 위치 추가 폼에 없는 용도는 그대로 두고 못 바꾸게 한다
        const option=document.createElement('option');option.value=l.type;option.textContent=types[l.type]||l.type;option.dataset.temp='1';select.append(option);lockType=true;
      }
      select.value=l.type;
    }
    $('#mapPointTitle').textContent=dock?'충전소 편집':'목적지 편집';
    $('#mapPointDescription').textContent=dock?'충전기 위치·방향과 진입 노드를 옮깁니다. 저장하면 새 맵 버전을 만들어 로봇에 전달합니다. 이름은 바꿀 수 없습니다.':'위치·방향·용도·이름을 고칩니다. 맵을 클릭하거나 끌어 옮길 수 있습니다.';
    sync();draw();
  }
  function pointerDown(e){
    if(!active)return false;if(busy)return true;
    const p=screen(e);
    if(kind==='dock'&&pose){   // 진입 노드 마름모를 잡으면 그것만 옮긴다
      const a=point(curApproach());
      if(Math.hypot(p.x-a.x,p.y-a.y)<=14*iconScale(14)){
        gesture={approach:true,old:approach?{...approach}:null};
        canvas.setPointerCapture(e.pointerId);sync();draw();return true;
      }
    }
    const w=world(p);if(!inBounds(w)){notify('맵 범위 안의 위치를 선택하세요.');return true;}
    gesture={screen:p,old:pose?{...pose}:null};pose={...w,theta:pose?.theta||0};
    canvas.setPointerCapture(e.pointerId);sync();draw();return true;
  }
  function pointerMove(e){
    if(!active)return false;if(!gesture||busy)return true;
    const p=screen(e);
    if(gesture.approach){const w=world(p);if(inBounds(w))approach={x:w.x,y:w.y};sync();draw();return true;}
    const dx=p.x-gesture.screen.x,dy=p.y-gesture.screen.y;
    if(Math.hypot(dx,dy)>6)pose.theta=Math.atan2(dy,dx);
    sync();draw();return true;
  }
  function pointerUp(e){
    if(!active)return false;
    if(gesture){pointerMove(e);gesture=null;if(canvas.hasPointerCapture(e.pointerId))canvas.releasePointerCapture(e.pointerId);}
    return true;
  }
  function pointerCancel(){if(gesture){if(gesture.approach)approach=gesture.old;else pose=gesture.old;gesture=null;sync();draw();}}
  function drawEditor(){
    if(!active||!pose||!view.image)return;
    const p=point(pose),color=kind==='dock'?'#77d8c3':'#e2bd79';
    ctx.save();ctx.translate(p.x,p.y);ctx.rotate(pose.theta);ctx.fillStyle='#152334';ctx.strokeStyle=color;ctx.lineWidth=2;
    if(kind==='dock'){
      // 충전기: 납작한 직사각형, 단자 면이 진입 쪽. FORWARD 는 뒤쪽에서, BACKWARD 는 앞쪽에서 들어온다.
      ctx.rotate(-pose.theta);
      drawChargerIcon(color,pose.theta,input('entry').value==='BACKWARD'?1:-1);
      ctx.rotate(pose.theta);
      // 진입 노드(충전기 자체 노드): 마름모를 끌어 옮긴다. 기본 위치면 점선이고 충전기를 따라다닌다.
      ctx.restore();
      drawApproachMarker(p,point(curApproach()),color,!!approach,'진입 노드');
      text(input('name').value.trim()||'새 위치',p.x+18,p.y-17,color);return;
    }
    const k=iconScale(18);ctx.scale(k,k);ctx.lineWidth=2/k;
    ctx.beginPath();ctx.arc(0,0,9,0,Math.PI*2);ctx.fill();ctx.stroke();
    ctx.setLineDash([5,4]);ctx.beginPath();ctx.moveTo(12,0);ctx.lineTo(65,0);ctx.stroke();ctx.setLineDash([]);
    ctx.beginPath();ctx.moveTo(65,0);ctx.lineTo(55,-6);ctx.lineTo(55,6);ctx.closePath();ctx.fillStyle=color;ctx.fill();
    ctx.restore();text(input('name').value.trim()||'새 위치',p.x+15*k,p.y-17*k,color);
  }
  for(const key of ['x','y','heading'])input(key).addEventListener('input',()=>{
    if(!pose||busy)return;
    const x=Number(input('x').value),y=Number(input('y').value),degrees=Number(input('heading').value);
    if(['x','y','heading'].some(k=>input(k).value==='')||![x,y,degrees].every(Number.isFinite)||!inBounds({x,y}))return;
    const theta=(degrees%360)*Math.PI/180;
    pose={x,y,theta:Math.atan2(Math.sin(theta),Math.cos(theta))};draw();
  });
  for(const key of ['approach_x','approach_y'])input(key).addEventListener('input',()=>{
    if(!pose||busy||kind!=='dock')return;
    const x=Number(input('approach_x').value),y=Number(input('approach_y').value);
    if(['approach_x','approach_y'].some(k=>input(k).value==='')||![x,y].every(Number.isFinite)||!inBounds({x,y}))return;
    approach={x,y};$('#resetApproach').disabled=false;draw();
  });
  $('#resetApproach').onclick=()=>{approach=null;sync();draw();};
  input('name').addEventListener('input',()=>draw());
  input('entry').addEventListener('change',()=>draw());
  form.addEventListener('submit',e=>{
    e.preventDefault();run(async()=>{
      if(!pose||busy)return;
      const name=input('name').value.trim(),x=Number(input('x').value),y=Number(input('y').value),heading=Number(input('heading').value);
      if(!name)throw new Error('이름을 입력하세요.');
      if(![x,y,heading].every(Number.isFinite)||!inBounds({x,y}))throw new Error('맵 범위 안의 좌표와 유효한 방향을 입력하세요.');
      const radians=(heading%360)*Math.PI/180;
      const data={base_version:baseVersion,name,x,y,theta:Math.atan2(Math.sin(radians),Math.cos(radians))};
      if(kind==='dock'){
        data.entry=input('entry').value;
        const a=curApproach();
        if(!inBounds(a))throw new Error('진입 노드가 맵 범위 밖입니다. 위치를 옮기거나 기본 위치로 되돌리세요.');
        if(approach){data.approach_x=approach.x;data.approach_y=approach.y;}
      }else data.type=input('type').value;
      if(mode==='edit'){
        const camera={tx:view.tx,ty:view.ty,scale:view.scale},isDock=kind==='dock';
        busy=true;sync();try{
          const result=isDock
            ?await request(`${mapURL()}/docking-stations/${enc(editName)}`,'PUT',{base_version:data.base_version,x:data.x,y:data.y,theta:data.theta,entry:data.entry,
              ...(approach?{approach_x:approach.x,approach_y:approach.y}:approachWasCustom?{reset_approach:true}:{})})
            :await request(`${siteURL()}/locations/${enc(editName)}`,'PUT',{name:data.name,x:data.x,y:data.y,theta:data.theta,...(lockType?{}:{type:data.type})});
          cancel();await refreshSite();Object.assign(view,camera);draw();
          notify(`${isDock?'충전소를':'목적지를'} 수정했습니다.${result.warnings?.length?' '+result.warnings.join(' / '):''}`);
        }finally{busy=false;if(active)sync();}
        return;
      }
      const url=`${mapURL()}/${kind==='dock'?'docking-stations':'locations'}`,camera={tx:view.tx,ty:view.ty,scale:view.scale};
      busy=true;sync();try{
        const result=await request(url,'POST',data);
        const layer=kind==='dock'||data.type==='parking'?'docks':'locations';
        showLayer(layer);
        cancel();await refreshSite();Object.assign(view,camera);draw();
        notify(`${kind==='dock'?'도킹 스테이션을':'목적지를'} 추가했습니다.${result.warnings?.length?' '+result.warnings.join(' / '):''}`);
      }finally{busy=false;if(active)sync();}
    });
  });
  $('#addLocation').onclick=()=>start('location');$('#addDockingStation').onclick=()=>start('dock');
  $('#addObjectMenu').addEventListener('toggle',()=>{if($('#addObjectMenu').open)$('#layers').open=false;});
  $('#cancelMapPoint').onclick=()=>{if(canLeave())run(()=>refreshSite());};
  $('#addObjectMenu').addEventListener('keydown',e=>{if(e.key==='Escape'){$('#addObjectMenu').open=false;$('#mapAddButton').focus();}});
  on(document, 'pointerdown',e=>{if(!$('#addObjectMenu').contains(e.target))$('#addObjectMenu').open=false;});
  on(window, 'beforeunload',e=>{if(active){e.preventDefault();e.returnValue='';}});
  return {get active(){return active;},get editingName(){return active&&mode==='edit'?editName:null;},canLeave,cancel,copy,copyable,edit,draw:drawEditor,pointerDown,pointerMove,pointerUp,pointerCancel};
}
