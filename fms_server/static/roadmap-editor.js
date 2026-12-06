'use strict';
// 기존 관제 화면 안의 그래프 초안 편집기. 저장 전까지 서버 그래프는 바꾸지 않는다.
(function(root){
 const edit={
  move(g,id,x,y){
   if(Object.values(g.locations).includes(id))throw Error('목적지 노드는 목적지 관리에서 먼저 이동하세요.');
   if(!Number.isFinite(x)||!Number.isFinite(y))throw Error('좌표를 숫자로 입력하세요.');
   const n=g.nodes.find(n=>n.node_id===id);Object.assign(n,{x,y,source:'MANUAL'});
   for(const e of g.edges.filter(e=>e.from_node===id||e.to_node===id)){
    const a=g.nodes.find(n=>n.node_id===e.from_node),b=g.nodes.find(n=>n.node_id===e.to_node);
    e.length=Math.hypot(a.x-b.x,a.y-b.y);e.source='MANUAL';
   }
  },
  remove(g,id){
   if(Object.values(g.locations).includes(id))throw Error('목적지에 연결된 노드는 삭제할 수 없습니다.');
   g.nodes=g.nodes.filter(n=>n.node_id!==id);g.edges=g.edges.filter(e=>e.from_node!==id&&e.to_node!==id);
  },
  components(g){
   const adj=new Map(g.nodes.map(n=>[n.node_id,[]]));
   for(const e of g.edges){adj.get(e.from_node)?.push(e.to_node);adj.get(e.to_node)?.push(e.from_node);}
   const seen=new Set(),groups=[];
   for(const id of adj.keys())if(!seen.has(id)){
    const todo=[id],group=[];while(todo.length){const n=todo.pop();if(seen.has(n))continue;seen.add(n);group.push(n);todo.push(...adj.get(n));}groups.push(group);
   }return groups;
  }
 };
 if(typeof module!=='undefined')module.exports=edit;
 if(!root.document)return;
 root.fmsRoadmapEditor={async open(base,map){
  const url=`${base}/maps/${encodeURIComponent(map.map_id)}/roadmap`;
  let graph,dirty=false,selection=null,counter=Date.now();
  try{graph=await request(url);}catch(e){graph=await request(url+'/generate','POST',{map_version:map.active_version,robot_width:.5});dirty=true;}
  const locations=(await request(base+'/locations')).filter(l=>l.map_id===map.map_id);
  const files=`${base}/maps/${encodeURIComponent(map.map_id)}/files/`;
  const meta=await request(files+'fms_map.json?version='+encodeURIComponent(map.active_version));
  const arrowId='roadmap-arrow-'+counter;
  const dialog=document.createElement('dialog');dialog.style.cssText='width:95vw;max-width:1400px;height:90vh;overflow:auto';
  const title=document.createElement('h2');title.textContent=`${map.name} · 로드맵 편집`;dialog.append(title);
  const status=document.createElement('p'),tools=document.createElement('div'),canvas=document.createElementNS('http://www.w3.org/2000/svg','svg'),form=document.createElement('div');
  canvas.style.cssText='width:100%;height:380px;background:#eee';canvas.setAttribute('role','img');canvas.setAttribute('aria-label','로드맵 노드와 연결선');
  dialog.append(tools,status,canvas,form);
  function action(label,fn){const b=document.createElement('button');b.textContent=label;b.type='button';b.onclick=async()=>{try{await fn();}catch(e){status.textContent=e.message;}};tools.append(b);}
  function change(){dirty=true;render();}
  function field(parent,label,value,fn,type='text'){
   const box=document.createElement('label');box.textContent=label+' ';const input=document.createElement('input');input.type=type;
   if(type==='checkbox')input.checked=value;else input.value=value??'';
   input.onchange=()=>{try{fn(type==='checkbox'?input.checked:type==='number'?Number(input.value):input.value);change();}catch(e){status.textContent=e.message;}};
   box.append(input);parent.append(box);return input;
  }
  function draw(tag,attrs){const n=document.createElementNS(canvas.namespaceURI,tag);for(const[k,v]of Object.entries(attrs))n.setAttribute(k,v);canvas.append(n);return n;}
  function render(){
   canvas.replaceChildren();form.replaceChildren();
   const defs=document.createElementNS(canvas.namespaceURI,'defs'),marker=document.createElementNS(canvas.namespaceURI,'marker');
   for(const[k,v]of Object.entries({id:arrowId,viewBox:'0 0 10 10',refX:9,refY:5,markerWidth:8,markerHeight:8,orient:'auto'}))marker.setAttribute(k,v);
   const arrow=document.createElementNS(canvas.namespaceURI,'path');arrow.setAttribute('d','M0 0 L10 5 L0 10 Z');arrow.setAttribute('fill','#567');marker.append(arrow);defs.append(marker);canvas.append(defs);
   const ns=graph.nodes,by=new Map(ns.map(n=>[n.node_id,n]));
   const xs=ns.map(n=>n.x),ys=ns.map(n=>n.y),x=Math.min(0,...xs)-1,y=Math.min(0,...ys)-1,w=Math.max(1,...xs)-x+1,h=Math.max(1,...ys)-y+1;
   canvas.setAttribute('viewBox',`${x} ${y} ${w} ${h}`);
   const image=draw('image',{x:meta.origin_x,y:meta.origin_y,width:meta.width_px*meta.resolution,height:meta.height_px*meta.resolution,opacity:.5});
   image.setAttribute('href',files+encodeURIComponent(meta.image)+'?version='+encodeURIComponent(map.active_version)+(window.fmsAuth?.get()?'&api_key='+encodeURIComponent(window.fmsAuth.get()):''));
   for(const e of graph.edges){const a=by.get(e.from_node),b=by.get(e.to_node);if(!a||!b)continue;
    const line=draw('line',{x1:a.x,y1:a.y,x2:b.x,y2:b.y,stroke:selection===e?'#d40':'#567','stroke-width':.08});
    if(e.direction==='ONEWAY')line.setAttribute('marker-end',`url(#${arrowId})`);
    const t=draw('text',{x:(a.x+b.x)/2,y:(a.y+b.y)/2,'font-size':.3});t.textContent=e.direction==='ONEWAY'?'→ '+e.edge_id:e.edge_id;
    line.onclick=t.onclick=()=>{selection=e;render();};
   }
   for(const n of ns){const c=draw('circle',{cx:n.x,cy:n.y,r:.16,fill:selection===n?'#d40':'#057'});c.onclick=()=>{selection=n;render();};
    const t=draw('text',{x:n.x+.2,y:n.y,'font-size':.28});t.textContent=n.node_id;}
   status.textContent=`${dirty?'미저장 변경 있음 · ':''}노드 ${ns.length}, 연결선 ${graph.edges.length}, 연결 영역 ${edit.components(graph).length}`;
   if(!selection)return;
   const p=document.createElement('p');p.textContent=selection.node_id||selection.edge_id;form.append(p);
   if(selection.node_id){const n=selection;field(form,'X',n.x,v=>edit.move(graph,n.node_id,v,n.y),'number');field(form,'Y',n.y,v=>edit.move(graph,n.node_id,n.x,v),'number');field(form,'용량',n.capacity,v=>{if(!Number.isInteger(v)||v<1)throw Error('용량은 양의 정수입니다.');n.capacity=v;n.source='MANUAL';},'number');}
   else{const e=selection;field(form,'폭(m)',e.width,v=>{if(!(v>0))throw Error('폭은 양수입니다.');e.width=v;e.source='MANUAL';},'number');field(form,'단방향',e.direction==='ONEWAY',v=>{e.direction=v?'ONEWAY':'BIDIRECTIONAL';e.source='MANUAL';},'checkbox');field(form,'단일 점유',e.single_occupancy,v=>{e.single_occupancy=v;e.source='MANUAL';},'checkbox');
    const b=document.createElement('button');b.textContent='방향 반전';b.onclick=()=>{[e.from_node,e.to_node]=[e.to_node,e.from_node];e.source='MANUAL';change();};form.append(b);}
  }
  action('노드 추가',()=>{const sx=prompt('X 좌표(m)'),sy=sx===null?null:prompt('Y 좌표(m)');if(sx===null||sy===null)return;const x=Number(sx),y=Number(sy);if(!sx.trim()||!sy.trim()||!Number.isFinite(x)||!Number.isFinite(y))throw Error('좌표를 확인하세요.');selection={node_id:'manual-n'+counter++,x,y,node_type:'PASS',capacity:1,is_dead_end:false,source:'MANUAL'};graph.nodes.push(selection);change();});
  action('연결선 추가',()=>{const a=prompt('출발 노드 ID'),b=prompt('도착 노드 ID');if(a===null||b===null)return;const na=graph.nodes.find(n=>n.node_id===a),nb=graph.nodes.find(n=>n.node_id===b);if(!na||!nb||a===b)throw Error('서로 다른 노드 ID를 지정하세요.');selection={edge_id:'manual-e'+counter++,from_node:a,to_node:b,length:Math.hypot(na.x-nb.x,na.y-nb.y),width:graph.robot_width,direction:'BIDIRECTIONAL',single_occupancy:false,speed_limit:null,source:'MANUAL'};graph.edges.push(selection);change();});
  action('선택 삭제',()=>{if(!selection)return;if(selection.node_id)edit.remove(graph,selection.node_id);else graph.edges=graph.edges.filter(e=>e!==selection);selection=null;change();});
  action('목적지 연결',()=>{const name=prompt('연결할 목적지 이름');if(name===null)return;const loc=locations.find(l=>l.name===name);if(!loc)throw Error('이 맵의 목적지 이름을 입력하세요.');if(!selection?.node_id)throw Error('연결할 노드를 먼저 선택하세요.');if(Math.hypot(selection.x-loc.x,selection.y-loc.y)>meta.resolution)throw Error('목적지 좌표에 노드를 만들거나 이동한 뒤 연결하세요.');graph.locations[name]=selection.node_id;change();});
  async function validate(){graph.warnings=graph.warnings.filter(w=>!w.startsWith('UNREACHABLE_LOCATION:')&&!w.startsWith('DISCONNECTED_COMPONENTS:'));const result=await request(url+'/validate?legacy=1','POST',graph);status.textContent=result.valid?'검사 통과':result.errors.join('\n');return result.valid;}
  action('연결성·주행 영역 검사',validate);
  action('저장',async()=>{if(!await validate())return;await request(url,'PUT',graph);dirty=false;render();status.textContent='저장했습니다. 다음 작업부터 적용됩니다.';});
  function close(){if(dirty&&!confirm('저장하지 않은 변경을 버릴까요?'))return;dialog.close();dialog.remove();}
  action('닫기',close);dialog.addEventListener('cancel',e=>{e.preventDefault();close();});
  document.body.append(dialog);dialog.showModal();render();
 }};
})(typeof window==='undefined'?globalThis:window);
