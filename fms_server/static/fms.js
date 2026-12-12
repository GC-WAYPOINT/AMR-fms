'use strict';
// 화면 상태는 현장/맵 선택을 기준으로 묶는다. 서버 데이터는 textContent 로 표시한다.
const $ = s => document.querySelector(s);
const enc = encodeURIComponent;
const app = {
  page:'map', sites:[], site:null, detail:null, robotSites:new Map(), map:null, locations:[], pickupStations:[], robots:new Map(), jobs:[], steps:[], edit:null, selection:null, mapToken:0, siteToken:0,
  congestionHeatmap:null, batteryRemaining:new Map()
};
const titles = {
  map:'실시간 맵', robots:'로봇', jobs:'작업 게시판', presets:'작업 프리셋', maps:'맵 관리', locations:'목적지·도킹', elevators:'엘리베이터', settings:'현장 설정', events:'이력', ops:'운영 제어', alerts:'알림', stats:'통계', pixels:'맵 픽셀 수정'
};
const types = {
  station:'작업 지점', charger:'충전소', parking:'주차 지점', waypoint:'경유점', pickup:'픽업 지점', tray_return:'반납 지점', storage:'보관 슬롯', buffer:'버퍼', other:'기타'
};
const states = {
  IDLE:'대기', BUSY:'작업 중', MOVING:'이동 중', ERROR:'오류', EMERGENCY:'비상 정지', CHARGING:'충전 중', PAUSED:'일시 정지', ONLINE:'연결됨', OFFLINE:'연결 끊김', STALE:'수신 지연', LOST:'연결 유실', UNREGISTERED:'미등록', blocked:'선행 대기', planned:'사전 배정', pending:'배정 대기', assigned:'배정됨 · 응답 대기', canceling:'취소 확인 중', working:'진행 중', success:'완료', failed:'실패', canceled:'취소', LOCALIZED:'위치 확인됨', UNLOCALIZED:'위치 미확정', LOCALIZING:'위치 확인 중'
};
const label = x => states[x] || x || '—';
const siteURL = () => `/api/v1/sites/${enc(app.site)}`;
const mapURL = () => `${siteURL()}/maps/${enc(app.map)}`;
// 맵 식별자는 UUID 다. 화면에는 이름을 보이고 값은 UUID 를 쓴다.
const mapName = id => app.detail?.maps.find(m=>m.map_id===id)?.name || id;
const mapChoices = () => (app.detail?.maps||[]).map(m=>[m.map_id,m.name]);
function el(tag, text, cls) {
  const n=document.createElement(tag);
  if(text!==undefined)n.textContent=text;
  if(cls)n.className=cls;
  return n;
}
function button(text, action, cls='') {
  const b=el('button',text,cls);
  b.type='button';
  b.addEventListener('click',()=>run(action));
  return b;
}
function notify(message, bad=false) {
  const box=$('#notice');
  box.hidden=false;
  box.className=bad?'bad':'';
  box.querySelector('span').textContent=message;
  $('#log').prepend(el('div',`${new Date().toLocaleTimeString()} ${message}`,bad?'bad':''));
  while($('#log').children.length>60)$('#log').lastChild.remove();
  clearTimeout(notify.timer);
  notify.timer=setTimeout(()=>box.hidden=true,bad?12000:6000);
}
async function run(fn) {
  try{
    await fn();
  }
  catch(e){
    notify(e.message,true);
  }
}
// 인증(FMS_AUTH=1)을 켠 서버에서는 API 키를 브라우저에 저장해 두고 모든 요청에 붙인다.
// API 키가 없으면 React 화면(/react/)에서 로그인한 토큰(같은 탭 sessionStorage)을 쓴다. 그래서 React 에서 로그인한
// 사용자가 이 관제 화면을 그대로 쓸 수 있다 (권한은 계정 역할대로 서버가 검사).
window.fmsAuth={
  get(){try{return localStorage.getItem('fmsApiKey')||sessionStorage.getItem('fms.accessToken')||'';}catch{return '';}},
  fromReact(){try{return !localStorage.getItem('fmsApiKey')&&!!sessionStorage.getItem('fms.accessToken');}catch{return false;}},
  set(key){try{key?localStorage.setItem('fmsApiKey',key):localStorage.removeItem('fmsApiKey');}catch{}},
  asked:false
};
// 마지막으로 고른 현장·맵 (새로고침해도 유지, FMS-MP-20). 없어진 맵이면 refreshSite 가 활성 맵으로 바꾼다.
const lastSelection={
  get(){try{return JSON.parse(localStorage.getItem('fmsLastSelection')||'null');}catch{return null;}},
  save(){try{app.site?localStorage.setItem('fmsLastSelection',JSON.stringify({site:app.site,map:app.map})):localStorage.removeItem('fmsLastSelection');}catch{}}
};
async function request(url, method='GET', body) {
  const options={
    method,headers:{}
  };
  if(window.fmsAuth.get())options.headers.Authorization=`Bearer ${window.fmsAuth.get()}`;
  if(body instanceof FormData)options.body=body;
  else if(body!==undefined){
    options.headers['Content-Type']='application/json';
    options.body=JSON.stringify(body);
  }
  const r=await fetch(url,options);
  if(r.status===401&&!window.fmsAuth.asked&&window.fmsAuth.fromReact()){
    // React 로그인 세션이 만료됐다: React 세션 만료 화면으로 보낸다 (다시 로그인하면 React 홈으로).
    window.fmsAuth.asked=true;
    try{sessionStorage.removeItem('fms.accessToken');sessionStorage.removeItem('fms.user');}catch{}
    location.href='/react/#/session-expired';
  }
  else if(r.status===401&&!window.fmsAuth.asked){
    // 한 번만 묻는다 (주기 갱신마다 창이 뜨지 않게).
    window.fmsAuth.asked=true;
    const key=prompt('이 서버는 API 키가 필요합니다. 키를 입력하세요.');
    if(key){window.fmsAuth.set(key.trim());location.reload();}
  }
  const text=await r.text();
  let data;
  try{
    data=JSON.parse(text);
  }
  catch{
    data=text;
  }
  if(!r.ok){
    const d=data.detail;
    throw new Error(typeof d==='string'?d:JSON.stringify(d||data));
  }
  return data;
}
function row(target, cells) {
  const tr=el('tr');
  for(const cell of cells){
    const td=el('td');
    if(cell instanceof Node)td.append(cell);
    else if(Array.isArray(cell))td.append(...cell);
    else td.textContent=cell??'—';
    tr.append(td);
  }
  target.append(tr);
  return tr;
}
function empty(target, columns, message) {
  if(target.children.length)return;
  const tr=el('tr');
  const td=el('td',message,'empty-row');
  td.colSpan=columns;
  tr.append(td);
  target.append(tr);
}
function options(select, values, placeholder) {
  const prev=select.value;
  select.replaceChildren();
  if(placeholder)select.add(new Option(placeholder,''));
  for(const [value,text] of values)select.add(new Option(text,value));
  if([...select.options].some(o=>o.value===prev))select.value=prev;
}
const pageSelections=new Map();
const inventoryPages=['maps','robots','locations','elevators','settings'];
function showPage(page, target) {
  if(!titles[page])page='map';
  if(page!==app.page && window.jobUI && !window.jobUI.canLeave())return;
  if(page!==app.page && window.pointEditor && !window.pointEditor.canLeave())return;
  if(page!==app.page && window.zoneEditor?.canLeave && !window.zoneEditor.canLeave())return;
  if(page!==app.page && window.pixelEditor && !window.pixelEditor.canLeave())return;
  const changed=page!==app.page;
  if(changed)pageSelections.set(app.page,{site:app.site,map:app.map});
  app.page=page;
  const context=$('#pageContext');
  context.hidden=['robots','events'].includes(page);
  $('#mapContext').hidden=!['map','locations','ops','settings','pixels'].includes(page);
  if(page==='map')$('#page-map').before(context);
  else $('#page-'+page).querySelector('.page-heading')?.after(context);
  for(const n of document.querySelectorAll('.page'))n.hidden=n.id!==`page-${page}`;
  for(const n of document.querySelectorAll('nav button')){
    const active=n.dataset.page===page;
    n.classList.toggle('active',active);
    if(active)n.setAttribute('aria-current','page');
    else n.removeAttribute('aria-current');
    n.title=titles[n.dataset.page];
    n.setAttribute('aria-label',titles[n.dataset.page]);
  }
  $('#pageTitle').textContent=titles[page];
  document.title=`FMS · ${titles[page]}`;
  if(location.hash!==`#${page}`)history.replaceState(null,'',`#${page}`);
  closeSidebar(true);
  if(page==='map')resize();
  if(inventoryPages.includes(page)&&app.sites.length)run(loadRobotSites);
  if((changed||target)&&!context.hidden&&app.sites.length) {
    const selection=target||pageSelections.get(page);
    const site=selection?.site||app.sites[0].site_id;
    if(site!==app.site||!app.detail||(selection?.map&&selection.map!==app.map))run(()=>selectSite(site,selection?.map));
  }
  window.observeUI?.pageShown(page);
  window.pixelEditor?.pageShown(page);
}
const sidebar=$('#sidebar');
const sidebarBackdrop=$('#sidebarBackdrop');
const menuToggle=$('#menuToggle');
function setSidebar(open) {
  document.body.classList.toggle('nav-open',open);
  sidebar.setAttribute('aria-hidden',String(!open));
  menuToggle.setAttribute('aria-expanded',String(open));
  menuToggle.setAttribute('aria-label',open?'메뉴 닫기':'메뉴 열기');
  sidebarBackdrop.hidden=!open;
  if(open)sidebar.querySelector('[aria-current="page"]')?.focus();
}
function closeSidebar(returnFocus=false) {
  const wasOpen=document.body.classList.contains('nav-open');
  setSidebar(false);
  if(wasOpen&&returnFocus)menuToggle.focus();
}
menuToggle.onclick=()=>setSidebar(!document.body.classList.contains('nav-open'));
sidebarBackdrop.onclick=()=>closeSidebar(true);
document.addEventListener('keydown',e=>{
  if(e.key==='Escape'&&document.body.classList.contains('nav-open')){
    closeSidebar();
    menuToggle.focus();
  }
});
for(const b of document.querySelectorAll('[data-page],[data-goto]'))b.onclick=()=>showPage(b.dataset.page||b.dataset.goto);
window.addEventListener('hashchange',()=>showPage(location.hash.slice(1)));
$('#notice button').onclick=()=>$('#notice').hidden=true;
async function loadSites() {
  app.sites=await request('/api/v1/sites');
  options($('#siteSelect'),app.sites.map(s=>[s.site_id,s.name||s.site_id]),'현장 선택');
  renderSites();
  if(inventoryPages.includes(app.page))await loadRobotSites();
}
async function loadRobotSites() {
  const details=await Promise.all(app.sites.map(s=>request(`/api/v1/sites/${enc(s.site_id)}`)));
  app.robotSites=new Map(details.map(s=>[s.site_id,s]));
  renderRobots();
  renderMaps();
  for(const board of document.querySelectorAll('.site-map-overview')){
    board.replaceChildren();
    for(const site of details){
      const item=el('div');
      item.append(el('strong',site.name||site.site_id),el('span',site.maps.map(m=>m.name||m.map_id).join(', ')||'등록된 맵 없음'));
      board.append(item);
    }
  }
}
async function selectSite(id, map=null) {
  if(window.pointEditor && !window.pointEditor.canLeave()){ $("#siteSelect").value=app.site||""; return; }
  if(window.jobUI && !window.jobUI.canLeave()){ $("#siteSelect").value=app.site||""; return; }
  if(window.pixelEditor && !window.pixelEditor.canLeave()){ $('#siteSelect').value=app.site||''; return; }
  window.jobUI?.resetSite();
  window.opsUI?.resetSite();window.opsUI?.refresh(true).catch(()=>{});
  if(window.zoneEditor && !window.zoneEditor.canLeave()){
    $('#siteSelect').value=app.site||'';
    return;
  }
  const token=++app.siteToken;
  app.site=id||null;
  app.detail=null;
  app.locations=[];
  app.jobs=[];
  app.presets=[];
  app.steps=[];
  app.congestionHeatmap=null;
  app.batteryRemaining=new Map();
  resetEdit();
  app.map=null;
  clearMap();
  renderAll();
  $('#siteSelect').value=id||'';
  if(!id){lastSelection.save();return;}
  app.map=map;
  await refreshSite(token);
}
async function refreshSite(token=app.siteToken) {
  if(!app.site)return;
  const base=siteURL();
  const [detail,locs,jobs,presets,stations]=await Promise.all([request(base),request(`${base}/locations`),request(`${base}/jobs`),request(`${base}/presets`),request(`${base}/pickup-stations`)]);
  if(token!==app.siteToken)return;
  // 다른 사용자의 버전 변경이나 주기 갱신이 작성 중인 구역을 지우지 않게 한다.
  if(window.zoneEditor?.active || window.pointEditor?.active)return;
  app.detail=detail;
  app.robotSites.set(detail.site_id,detail);
  app.locations=locs;
  await refreshDockStations();
  app.pickupStations=stations;
  app.jobs=jobs;
  refreshRobotInfo();
  app.presets=presets;
  window.jobUI?.setPresets(presets);
  const oldMap=app.map;
  const oldVersion=view.version;
  const found=detail.maps.find(m=>m.map_id===oldMap);
  app.map=found?oldMap:(detail.maps.find(m=>m.active_version)?.map_id||detail.maps[0]?.map_id||null);
  lastSelection.save();
  options($('#mapSelect'),mapChoices(),'맵 선택');
  $('#mapSelect').value=app.map||'';
  for(const s of document.querySelectorAll('.map-options'))options(s,mapChoices());
  options($('#mapTarget'),mapChoices(),'새 맵');
  syncMapForm();
  renderAll();
  const current=detail.maps.find(m=>m.map_id===app.map);
  if(oldMap!==app.map||oldVersion!==current?.active_version)await loadMap();
  else draw();
  await refreshAIPredictions(token);
  window.pixelEditor?.sync();
}
async function refreshAIPredictions(token=app.siteToken) {
  if(!app.site)return;
  const site=app.site,map=app.map;
  const [battery,heatmap]=await Promise.allSettled([
    request(`/api/v1/ai/sites/${enc(site)}/battery-remaining`),
    map?request(`/api/v1/ai/sites/${enc(site)}/maps/${enc(map)}/congestion-heatmap`):Promise.resolve(null)
  ]);
  if(token!==app.siteToken||site!==app.site||map!==app.map)return;
  app.batteryRemaining=battery.status==='fulfilled'
    ?new Map(battery.value.robots.map(robot=>[robot.robot_id,robot])):new Map();
  app.congestionHeatmap=heatmap.status==='fulfilled'?heatmap.value:null;
  refreshRobotInfo();
  draw();
}
$('#siteSelect').onchange=()=>run(()=>selectSite($('#siteSelect').value));
$('#mapSelect').onchange=()=>run(async()=>{
  if(window.pixelEditor && !window.pixelEditor.canLeave()){ $('#mapSelect').value=app.map||''; return; }
  if(window.pointEditor && !window.pointEditor.canLeave()){ $("#mapSelect").value=app.map||""; return; }
  if(window.zoneEditor && !window.zoneEditor.canLeave()){
    $('#mapSelect').value=app.map||'';
    return;
  }
  app.map=$('#mapSelect').value||null;lastSelection.save();await refreshDockStations();await loadMap();await refreshAIPredictions();renderAnnotations();window.pixelEditor?.sync();
});
$('#refresh').onclick=()=>run(async()=>{
  if(window.pointEditor && !window.pointEditor.canLeave())return;
  if(window.zoneEditor && !window.zoneEditor.canLeave())return;
  await loadSites();if(app.site&&!app.sites.some(s=>s.site_id===app.site))await selectSite(null);else await refreshSite();await pollFleet();
});
function renderAll() {
  renderSites();
  renderMaps();
  renderRobots();
  renderLocations();
  renderJobs();
  renderSteps();
  window.jobUI?.render();
  for(const f of document.querySelectorAll('#jobForm,#mapForm,#locForm'))for(const control of f.elements)control.disabled=!app.site;
}
function renderSites() {
  const tb=$('#siteRows');
  tb.replaceChildren();
  for(const s of app.sites)row(tb,[s.name,s.site_id,s.map_count,s.robot_count,[button('선택',()=>selectSite(s.site_id)),button('삭제',async()=>{
    if(!confirm(`현장 '${s.name||s.site_id}'과 등록 데이터를 삭제할까요?`))return;await request(`/api/v1/sites/${enc(s.site_id)}?force=true`,'DELETE');if(app.site===s.site_id)await selectSite(null);await loadSites();notify('현장을 삭제했습니다.');
  },'danger')]]);
  empty(tb,5,'등록된 현장이 없습니다. 위에서 첫 현장을 등록하세요.');
}
function renderMaps() {
  const tb=$('#mapRows');
  tb.replaceChildren();
  for(const site of app.robotSites.values()){
    const base=`/api/v1/sites/${enc(site.site_id)}`;
    if(!site.maps.length)row(tb,[site.name||site.site_id,'등록된 맵 없음','—','—','—']);
    for(const m of site.maps){
    const versions=el('div');
    for(const v of m.versions){
      if(v.is_active)versions.append(el('span',`${v.version} · 사용 중`,'ok'));
      else versions.append(button(v.version,async()=>{
        if(!confirm(`${site.name} / ${m.name}의 ${v.version} 버전을 활성화할까요? 배정 로봇에 맵이 전송됩니다.`))return;await request(`${base}/maps/${enc(m.map_id)}/activate`,'POST',{
          version:v.version
        });await loadRobotSites();if(site.site_id===app.site)await refreshSite();notify('맵 버전을 활성화했습니다.');
      }));
    }
    const title=el('div');
    title.append(el('div',m.name),el('small',m.map_id,'muted'));
    row(tb,[site.name||site.site_id,title,m.active_version||'활성 버전 없음',versions,[button('맵 보기',()=>{
      showPage('map',{site:site.site_id,map:m.map_id});
    }),button('다운로드',()=>downloadMap(m,base)),
       button('로드맵 생성·저장',()=>window.fmsRoadmap.generate(base,m)),
       button('로드맵 경로 전환',()=>window.fmsRoadmap.toggle(base,m))]]);
    }
  }
  empty(tb,5,app.sites.length?'현장별 맵을 불러오는 중입니다.':'현장 설정에서 현장을 등록하세요.');
}
async function downloadMap(m,base=siteURL()) {
  // 활성 버전이 없으면 가장 최근 버전을 받는다.
  const version=m.active_version||m.versions.at(-1)?.version;
  if(!version)throw new Error('받을 버전이 없습니다.');
  const key=window.fmsAuth.get();
  const a=el('a');
  a.href=`${base}/maps/${enc(m.map_id)}/export?version=${enc(version)}${key?'&api_key='+enc(key):''}`;
  a.download=`${m.name}-${version}.zip`;
  document.body.append(a);
  a.click();
  a.remove();
}
function syncMapForm() {
  // 새 맵은 이름을 정할 수 있고, 기존 맵은 비우면 이름이 유지된다.
  const target=$('#mapTarget').value;
  $('#mapForm').elements.name.placeholder=target?`${mapName(target)} (유지)`:'floor-1 (비우면 파일의 이름)';
}
$('#mapTarget').onchange=syncMapForm;
let robotBoardSnapshot;
function renderRobots() {
  options($('#jobRobot'),(app.detail?.robots||[]).map(r=>[r.robot_id,r.robot_id]),'로봇 선택');
  if(app.page!=='robots')return;
  const details=[...app.robotSites.values()];
  const registered=details.reduce((n,s)=>n+s.robots.length,0);
  const mapCount=details.reduce((n,s)=>n+s.maps.length,0);
  const unregistered=[...app.robots.values()].filter(r=>!r.registered).sort((a,b)=>a.robot_id.localeCompare(b.robot_id));
  const filter=$('#robotSiteFilter');
  const snapshot=JSON.stringify([app.sites,details,filter.value,[...app.robots.values()].map(r=>[
    r.robot_id,r.registered,r.liveness,r.display_status,r.map_synced,r.state?.battery?.charge.toFixed(0)
  ])]);
  if(snapshot===robotBoardSnapshot)return;
  robotBoardSnapshot=snapshot;
  const overview=$('#robotOverview');
  overview.replaceChildren(summaryItem('미등록',unregistered.length,'attention'),summaryItem('등록',registered),summaryItem('현장 · 맵',`${details.length} · ${mapCount}`));
  $('#unregisteredCount').textContent=`${unregistered.length}대`;
  const un=$('#unregisteredRobots');
  un.replaceChildren();
  for(const r of unregistered)un.append(unregisteredRow(r));
  if(!un.children.length)un.append(emptyState('현재 미등록 로봇이 없습니다.','새 로봇이 MQTT로 접속하면 여기에 표시됩니다.'));
  const board=$('#robotAssignments');
  const choices=app.sites.map(s=>[s.site_id,s.name||s.site_id]);
  if(JSON.stringify(choices)!==filter.dataset.choices){
    options(filter,choices,'전체 현장');
    filter.dataset.choices=JSON.stringify(choices);
  }
  board.replaceChildren();
  for(const brief of app.sites){
    if(filter.value&&filter.value!==brief.site_id)continue;
    const site=app.robotSites.get(brief.site_id);
    if(site)board.append(siteAssignment(site));
  }
  if(!board.children.length)board.append(emptyState('등록된 현장이 없습니다.','현장 설정에서 현장과 맵을 먼저 등록하세요.'));
}
$('#robotSiteFilter').onchange=renderRobots;
function summaryItem(name,value,tone='') {
  const item=el('div',undefined,`robot-summary ${tone}`.trim());
  item.append(el('span',name),el('strong',String(value)));
  return item;
}
function emptyState(title,description) {
  const box=el('div',undefined,'robot-empty');
  box.append(el('strong',title),el('span',description));
  return box;
}
function unregisteredRow(robot) {
  const line=el('article',undefined,'unregistered-robot');
  const identity=el('div',undefined,'robot-identity');
  identity.append(el('span','▣','robot-glyph'),el('strong',robot.robot_id),el('span',label(robot.liveness),robot.liveness==='ONLINE'?'ok':'warn'));
  line.append(identity,button('배정 위치 선택',()=>openRobotAssignment(robot.robot_id),'primary'));
  return line;
}
function openRobotAssignment(robotId, assigned=null) {
  const dialog=$('#robotAssignmentDialog');
  const title=el('h3',`${robotId} ${assigned?'맵 재배정':'배정'}`);
  title.id='robotAssignmentTitle';
  const form=el('form',undefined,'robot-dialog-form');
  const siteSelect=el('select'),mapSelect=el('select'),assign=el('button','배정','primary');
  const siteField=el('label','현장'),mapField=el('label','맵');
  siteField.append(siteSelect);
  mapField.append(mapSelect);
  assign.textContent=assigned?'변경 저장':'배정';
  assign.type='submit';
  const sites=[...app.robotSites.values()].filter(s=>s.maps.length);
  options(siteSelect,sites.map(s=>[s.site_id,s.name||s.site_id]),sites.length?'현장 선택':'배정할 수 있는 현장 없음');
  if(assigned)siteSelect.value=assigned.site_id;
  else if(sites.length===1)siteSelect.value=sites[0].site_id;
  siteSelect.disabled=!sites.length;
  const syncButton=()=>{
    assign.disabled=!mapSelect.value||(siteSelect.value===assigned?.site_id&&mapSelect.value===assigned.map_id);
  };
  const syncMaps=()=>{
    const site=app.robotSites.get(siteSelect.value);
    const maps=site?.maps||[];
    mapSelect.value='';
    options(mapSelect,maps.map(m=>[m.map_id,m.name||m.map_id]),siteSelect.value?'맵 선택':'현장을 먼저 선택');
    if(maps.length===1)mapSelect.value=maps[0].map_id;
    mapSelect.disabled=!site?.maps.length;
    syncButton();
  };
  siteSelect.onchange=syncMaps;
  mapSelect.onchange=syncButton;
  const cancel=button('취소',()=>dialog.close());
  const error=el('p',undefined,'bad');
  error.setAttribute('role','alert');
  error.hidden=true;
  form.addEventListener('submit',e=>{
    e.preventDefault();
    if(assign.disabled)return;
    run(async()=>{
      assign.disabled=true;
      cancel.disabled=true;
      siteSelect.disabled=true;
      mapSelect.disabled=true;
      error.hidden=true;
      const base=`/api/v1/sites/${enc(siteSelect.value)}/robots`;
      const map_id=mapSelect.value;
      try{
        if(assigned&&siteSelect.value===assigned.site_id)await request(`${base}/${enc(robotId)}`,'PUT',{map_id});
        else await request(base,'POST',{robot_id:robotId,map_id,from_site_id:assigned?.site_id});
      }catch(e){
        error.textContent=e.message;
        error.hidden=false;
        cancel.disabled=false;
        siteSelect.disabled=false;
        mapSelect.disabled=false;
        syncButton();
        return;
      }
      dialog.close();
      notify(`${robotId}의 배정을 저장했습니다.`);
      await loadSites();
      await pollFleet();
    });
  });
  syncMaps();
  if(assigned){mapSelect.value=assigned.map_id;syncButton();}
  const actions=el('div',undefined,'robot-dialog-actions');
  actions.append(cancel,assign);
  form.append(siteField,mapField,error,actions);
  dialog.replaceChildren(title,form);
  dialog.oncancel=e=>{if(cancel.disabled)e.preventDefault();};
  dialog.showModal();
}
function siteAssignment(site) {
  const section=el('section',undefined,'site-assignment');
  const heading=el('div',undefined,'site-assignment-heading');
  const title=el('div');
  title.append(el('h4',site.name||site.site_id),el('span',site.site_id));
  heading.append(title,el('span',`${site.robots.length}대 · 맵 ${site.maps.length}개`,'site-assignment-count'));
  section.append(heading);
  const maps=el('div',undefined,'map-assignment-list');
  for(const map of site.maps){
    const assigned=site.robots.filter(r=>r.map_id===map.map_id).sort((a,b)=>a.robot_id.localeCompare(b.robot_id));
    const mapRow=el('div',undefined,'map-assignment');
    const mapInfo=el('div',undefined,'map-assignment-name');
    mapInfo.append(el('strong',map.name),el('span',map.active_version?'활성 맵':'활성 버전 없음',map.active_version?'ok':'warn'));
    const robots=el('div',undefined,'assigned-robots');
    for(const assignment of assigned)robots.append(assignedRobot(site,assignment));
    if(!assigned.length)robots.append(el('span','배정된 로봇 없음','map-empty-label'));
    mapRow.append(mapInfo,robots);
    maps.append(mapRow);
  }
  if(!site.maps.length)maps.append(emptyState('등록된 맵이 없습니다.','맵 관리에서 맵을 추가하면 로봇을 배정할 수 있습니다.'));
  section.append(maps);
  return section;
}
function assignedRobot(site,assigned) {
  const robot=app.robots.get(assigned.robot_id),state=robot?.state;
  const card=el('article',undefined,'assigned-robot');
  const main=el('button',undefined,'assigned-robot-main');
  main.type='button';
  main.setAttribute('aria-label',`${assigned.robot_id} 상세 보기`);
  main.onclick=()=>showRobot(assigned.robot_id);
  const identity=el('span',undefined,'assigned-robot-name');
  identity.append(el('span','▣','robot-glyph'),el('strong',assigned.robot_id));
  const meta=el('span',undefined,'assigned-robot-meta');
  meta.append(el('span',window.opsUI?window.opsUI.robotStatus(robot,assigned):state?label(state.sub_state||state.state):'상태 수신 전'),el('span',state?.battery?`${state.battery.charge.toFixed(0)}%`:'배터리 —'),el('span',robot?.map_synced?'맵 일치':'맵 확인 필요',robot?.map_synced?'ok':'warn'));
  main.append(identity,meta);
  const controls=el('div',undefined,'assigned-robot-controls');
  controls.append(button('맵 변경',()=>openRobotAssignment(assigned.robot_id,assigned)));
  controls.append(button('등록 해제',async()=>{
    if(!confirm(`${assigned.robot_id}의 현장 등록을 해제할까요?`))return;
    await request(`/api/v1/sites/${enc(site.site_id)}/robots/${enc(assigned.robot_id)}`,'DELETE');
    await loadSites();
    await pollFleet();
    notify(`${assigned.robot_id}의 등록을 해제했습니다.`);
  },'danger'));
  card.append(main,controls);
  return card;
}
function poseText(p) {
  return `${Number(p.x).toFixed(3)} / ${Number(p.y).toFixed(3)} / ${Number(p.theta||0).toFixed(3)}`;
}
// 목적지 삭제 (목적지 표와 맵 정보창이 같이 쓴다). 픽업·반납 지점은 픽업스테이션 메뉴에서 지운다.
const deletable=l=>!['pickup','tray_return'].includes(l.type);
async function deleteLocation(l){
  // 현재 맵의 충전소는 충전기(진입 노드 포함)와 목적지를 함께 지우고 새 맵 버전을 로봇에 전달한다.
  const dock=l.type==='charger'&&l.map_id===app.map&&!!view.version;
  if(!confirm(dock?`충전소 '${l.name}'과 진입 노드를 삭제할까요? 새 맵 버전이 만들어져 로봇에 전달됩니다.`:`목적지 '${l.name}'을 삭제할까요?`))return false;
  if(dock)await request(`${mapURL()}/docking-stations/${enc(l.name)}?base_version=${enc(view.version)}`,'DELETE');
  else await request(`${siteURL()}/locations/${enc(l.name)}`,'DELETE');
  if(app.edit===l.name)resetEdit();
  await refreshSite();notify('목적지를 삭제했습니다.');return true;
}
function renderLocations() {
  const tb=$('#locationRows');
  tb.replaceChildren();
  // 픽업·반납 지점은 구역과 함께 맵의 픽업스테이션 메뉴에서 삭제한다. 여기서는 이름만 바꾼다 (반납 지점은 스테이션 이름을 따른다).
  for(const l of app.locations)row(tb,[l.name,mapName(l.map_id),types[l.type]||l.type,poseText(l),[...(l.type==='tray_return'?[]:[button('편집',()=>fillLocation(l,true))]),...(deletable(l)?[button('삭제',()=>deleteLocation(l),'danger')]:[])]]);
  empty(tb,5,app.site?'등록한 목적지가 없습니다.':'먼저 현장을 선택하세요.');
  options($('#jobTarget'),app.locations.map(l=>[l.name,`${l.name} (${mapName(l.map_id)})`]),'목적지 선택');
  renderAnnotations();
}
function renderAnnotations() {
  const tb=$('#annotationRows');
  tb.replaceChildren();
  for(const l of view.annotations.locations||[])row(tb,[l.name,types[l.type]||l.type,poseText(l.pose),button('가져오기',()=>fillLocation({
    ...l.pose,name:l.name,type:l.type,map_id:app.map
  },false))]);
  empty(tb,4,'선택한 활성 맵에 포함된 위치가 없습니다.');
}
function fillLocation(l,edit) {
  resetEdit();
  const f=$('#locForm');
  for(const k of ['name','map_id','x','y','theta','type']){
    const value=l[k]??0;
    f.elements.namedItem(k).value=['x','y','theta'].includes(k)&&Number.isFinite(Number(value))?Number(Number(value).toFixed(3)):value;
  }
  app.edit=edit?l.name:null;
  f.elements.name.readOnly=false;
  $('#locFormTitle').textContent=edit?'목적지 편집':'맵 위치 가져오기';
  $('#cancelLocEdit').hidden=false;
  showPage('locations',{site:app.site,map:app.map});
  f.elements.name.focus();
}
function resetEdit() {
  app.edit=null;
  $('#locForm').reset();
  $('#locForm').elements.name.readOnly=false;
  $('#locFormTitle').textContent='목적지 등록';
  $('#cancelLocEdit').hidden=true;
}
$('#cancelLocEdit').onclick=resetEdit;
function renderJobs() {
  const tb=$('#jobRows');
  tb.replaceChildren();
  for(const j of app.jobs){
    if(window.jobUI && !window.jobUI.visible(j))continue;
    if(j.system&&!$('#showSystemJobs').checked)continue;   // 자동 충전·대기 복귀는 접어 둔다
    const actions=[];
    if(j.status==='pending'){
      const choice=el('select');
      choice.setAttribute('aria-label',`${j.job_id}에 배정할 로봇`);
      options(choice,(app.detail?.robots||[]).map(r=>[r.robot_id,r.robot_id]),'로봇 지정');
      if(j.robot_id)choice.value=j.robot_id;
      actions.push(choice,button('배정',async()=>{
      const robot=choice.value;if(!robot)throw new Error('배정할 로봇을 선택하세요.');await request(`${siteURL()}/jobs/${enc(j.job_id)}/dispatch`,'POST',{
        robot_id:robot
      });await refreshSite();notify('작업을 실행했습니다.');
    }));
    }
    if(['assigned','working'].includes(j.status))actions.push(button('취소',async()=>{
      if(!confirm(`${j.job_id} 작업을 취소할까요?`))return;await request(`${siteURL()}/jobs/${enc(j.job_id)}/cancel`,'POST',{
      });await refreshSite();
    }));
    else if(j.status!=='canceling')actions.push(button('삭제',async()=>{
      if(!confirm(`${j.job_id} 작업을 삭제할까요?`))return;await request(`${siteURL()}/jobs/${enc(j.job_id)}`,'DELETE');await refreshSite();
    },'danger'));
    if(['pending','blocked','planned'].includes(j.status))actions.push(button('취소',async()=>{await request(`${siteURL()}/jobs/${enc(j.job_id)}/cancel`,'POST',{});await refreshSite();}));
    window.opsUI?.jobActions?.(j,actions);
    actions.push(button('이력',()=>window.eventsView?.show({job:j.job_id})));
    row(tb,[j.preset_name?`${j.job_id} · ${j.preset_name}`:j.job_id,j.status==='pending'&&j.auto_assign?'자동 배정 대기':label(j.status),j.robot_id,j.commands.map(c=>window.jobUI?window.jobUI.describe(c):c.target).join(' → '),`${j.done_commands}/${j.total_commands}`,[j.error||j.traffic_waiting,window.opsUI?.jobNote(j)].filter(Boolean).join(' · ')||'—',actions]);
  }
  empty(tb,7,app.site?'작업이 없습니다. 목적지를 등록한 뒤 작업을 만드세요.':'먼저 현장을 선택하세요.');
}
function renderSteps() {
  const n=$('#jobSteps');
  n.replaceChildren(el('span',app.steps.length?app.steps.join(' → '):'선택한 목적지로 이동합니다.'));
  if(app.steps.length)n.append(button('비우기',()=>{
    app.steps=[];renderSteps();
  }));
}
$('#addStep').onclick=()=>{
  const target=$('#jobTarget').value;
  if(target){
    app.steps.push(target);
    renderSteps();
  }
};
function form(id, handler) {
  $(id).addEventListener('submit',e=>{
    e.preventDefault();run(async()=>{
      const submit=e.submitter;submit.disabled=true;try{
        await handler(new FormData(e.target));
      }
      finally{
        submit.disabled=false;
      }
    });
  });
}
form('#siteForm',async f=>{
  const site=await request('/api/v1/sites','POST',Object.fromEntries(f));$('#siteForm').reset();await loadSites();await selectSite(site.site_id);notify('현장을 등록했습니다.');
});
form('#mapForm',async f=>{
  f.set('activate',$('#mapForm').elements.activate.checked?'true':'false');
  for(const k of ['map_id','name','despeckle_iterations'])if(!f.get(k))f.delete(k);
  const result=await request(`${siteURL()}/maps`,'POST',f);$('#mapForm').reset();await refreshSite();await loadSites();notify(`맵을 업로드했습니다.${result.warnings?.length?' '+result.warnings.join(' / '):''}`);
});
form('#locForm',async f=>{
  const data=Object.fromEntries(f);
  for(const k of ['x','y','theta'])data[k]=Number(data[k]);
  const edit=app.edit;
  const result=await request(`${siteURL()}/locations${edit?'/'+enc(edit):''}`,edit?'PUT':'POST',data);
  if(edit){
    app.steps=app.steps.map(target=>target===edit?result.name:target);
    if(app.selection?.kind==='location' && app.selection.data.name===edit){
      app.selection=null;
      $('#objectInfo').hidden=true;
    }
  }
  resetEdit();
  await refreshSite();
  notify(`목적지를 저장했습니다.${result.warnings?.length?' '+result.warnings.join(' / '):''}`);
});
form('#jobForm',async f=>{
  const steps=app.steps.length?[...app.steps]:[f.get('target')].filter(Boolean);if(!steps.length)throw new Error('목적지를 선택하세요.');const data={
    commands:steps.map(target=>({
      type:'move',target
    }))
  };if(f.get('robot_id'))data.robot_id=f.get('robot_id');await request(`${siteURL()}/jobs`,'POST',data);app.steps=[];await refreshSite();notify('작업을 생성했습니다. 목록에서 실행할 수 있습니다.');
});
// 맵 픽셀은 원점이 왼쪽 위이며 world Y 와 같은 방향이다.
const canvas=$('#mapCanvas'),ctx=canvas.getContext('2d');
const view={
  image:null,meta:null,annotations:{
  },version:null,scale:1,tx:0,ty:0,w:0,h:0,hits:[],layers:{
    robots:true,heatmap:true,zones:true,obstacles:true,locations:true,docks:true,labels:true,reservations:false
  }
};
function clearMap() {
  window.pointEditor?.cancel();
  window.zoneEditor?.cancel();
  ++app.mapToken;
  view.image=null;
  view.meta=null;
  view.version=null;
  view.hits=[];
  view.annotations={
  };
  app.selection=null;
  $('#objectInfo').hidden=true;
  $('#mapCaption').textContent='선택한 맵 없음';
  $('#mapLive').textContent='';
  $('#mapScale').textContent='';
  $('#mapEmpty').hidden=false;
  $('#mapEmpty h2').textContent=app.site?'현장 맵을 불러오세요':'현장을 선택하세요';
  $('#mapEmpty p').textContent=app.site?'맵을 업로드하고 사용할 버전을 활성화하세요.':'상단에서 현장을 선택하거나 현장 설정에서 첫 현장을 등록하세요.';
  $('#mapEmpty button').dataset.goto=app.site?'maps':'settings';
  $('#mapEmpty button').textContent=app.site?'맵 관리 열기':'현장 설정 열기';
  renderAnnotations();
  draw();
}
async function loadMap() {
  clearMap();
  if(!app.map)return;
  const map=app.detail?.maps.find(m=>m.map_id===app.map);
  if(!map?.active_version){
    $('#mapEmpty h2').textContent='활성 맵 버전이 없습니다';
    $('#mapEmpty p').textContent='맵 관리에서 사용할 버전을 활성화하세요.';
    return;
  }
  const token=app.mapToken,base=mapURL(),version=map.active_version;
  const file=name=>`${base}/files/${enc(name)}?version=${enc(version)}`;
  $('#mapEmpty h2').textContent='맵을 불러오는 중';
  $('#mapEmpty p').textContent=mapName(app.map);
  try{
    const [meta,annotations]=await Promise.all([request(file('fms_map.json')),request(file('annotations.json'))]);
    const image=new Image();
    await new Promise((resolve,reject)=>{
      image.onload=resolve;image.onerror=()=>reject(new Error('맵 이미지를 불러오지 못했습니다.'));image.src=file(meta.image)+(window.fmsAuth.get()?'&api_key='+enc(window.fmsAuth.get()):'');
    });
    if(token!==app.mapToken)return;
    if(!Number.isFinite(meta.resolution)||meta.resolution<=0||!Number.isFinite(meta.origin_x)||!Number.isFinite(meta.origin_y))throw new Error('맵 좌표 정보가 올바르지 않습니다.');
    Object.assign(view,{
      image,meta,annotations,version
    });
    $('#mapEmpty').hidden=true;
    $('#mapCaption').textContent=mapName(app.map);
    fit();
    renderAnnotations();
  }
  catch(e){
    if(token!==app.mapToken)return;
    $('#mapEmpty h2').textContent='맵을 불러오지 못했습니다';
    $('#mapEmpty p').textContent=e.message;
    throw e;
  }
}
function resize() {
  const rect=$('#mapStage').getBoundingClientRect();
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
function fit() {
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
const iconScale=(extent,mapPx=MIN_ICON_MAP_PX)=>Math.max(1,mapPx*view.scale/extent);
// 충전기는 긴 변(가로)이 맵 픽셀 10칸보다 작아 보이지 않게 한다.
const CHARGER_MIN_MAP_PX=10;
const chargerScale=()=>iconScale(CHARGER_ICON.length,CHARGER_MIN_MAP_PX);
// 단자 면은 로봇이 들어오는 쪽: BACKWARD 진입이면 진행 방향 앞(+1), 아니면(없을 때 포함) 뒤(-1).
function chargerTerminalSide(l){
  const d=(app.dockStations||[]).find(x=>x.name===l.name);
  return d?.entry==='BACKWARD'?1:-1;
}
// 충전기 자체 노드인 진입 노드: 충전기와 점선으로 잇고 속이 빈 마름모로 그린다. 직접 정한 자리는 실선.
function drawApproachMarker(p,q,color,custom,label){
  ctx.save();ctx.strokeStyle=color;ctx.lineWidth=1.2;ctx.setLineDash([3,3]);
  ctx.beginPath();ctx.moveTo(p.x,p.y);ctx.lineTo(q.x,q.y);ctx.stroke();ctx.setLineDash(custom?[]:[3,3]);
  const k=iconScale(14);
  ctx.translate(q.x,q.y);ctx.rotate(Math.PI/4);ctx.scale(k,k);ctx.fillStyle='#152334';ctx.lineWidth=1.8/k;
  ctx.fillRect(-5,-5,10,10);ctx.strokeRect(-5,-5,10,10);ctx.restore();
  if(label)text(label,q.x+9*k,q.y-9*k,color);
}
async function refreshDockStations(){
  app.dockStations=app.map?await request(`${mapURL()}/docking-stations`).catch(()=>[]):[];
}
function drawChargerIcon(color,theta,side,selected=false){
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
const DOOR_MARKER_HEIGHT=22;   // 화면 px, 꼭짓점에서 밑변까지
const DOOR_MARKER_HALF_ANGLE=18*Math.PI/180;   // 꼭지각의 절반 (밑변 반폭 = 높이·tan)
const GATE_COLORS={wait:'#4fd1c5',exit:'#e2bd79'};   // 노드 있는 점유구역의 대기(청록)·출구(황색) node
const DOOR_COLORS={a:'#4fd1c5',b:'#f6ad55'};   // 문 A 쪽(청록)·B 쪽(주황). 진입점과 그 쪽 대기열이 같은 색
// 대기열 자리 q 가 향하는 화면 각도: 줄의 앞 자리(없으면 진입점 head)쪽.
function doorQueueAngles(points,head){
  let ahead=point(head);
  // theta 가 저장돼 있으면(직접 돌린 자리) 그 방향, 없으면 앞 자리 쪽
  return points.map(q=>{const p=point(q),a=typeof q.theta==='number'?q.theta:Math.atan2(ahead.y-p.y,ahead.x-p.x);ahead=p;return a;});
}
function drawDoorMarker(p,ang,color,selected=false){
  const h=DOOR_MARKER_HEIGHT,half=h*Math.tan(DOOR_MARKER_HALF_ANGLE);
  const k=iconScale(h);
  ctx.save();ctx.translate(p.x,p.y);ctx.rotate(ang);ctx.scale(k,k);
  ctx.beginPath();ctx.moveTo(0,0);ctx.lineTo(-h,-half);ctx.lineTo(-h,half);ctx.closePath();
  ctx.fillStyle=color+(selected?'ff':'aa');ctx.strokeStyle=color;ctx.lineWidth=(selected?2.5:1.5)/k;
  ctx.fill();ctx.stroke();ctx.restore();
}

function point(p) {
  const m=view.meta;
  return {
    x:view.tx+(p.x-m.origin_x)/m.resolution*view.scale,y:view.ty+(p.y-m.origin_y)/m.resolution*view.scale
  };
}
function zoom(factor,x=view.w/2,y=view.h/2) {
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
function text(t,x,y,color='#dbe7f5') {
  ctx.font='12px "Apple SD Gothic Neo", sans-serif';
  ctx.lineWidth=4;
  ctx.strokeStyle='#0d131ce8';
  ctx.strokeText(t,x,y);
  ctx.fillStyle=color;
  ctx.fillText(t,x,y);
}
// 맵 전역 장애물: 로봇이 보고한 정지 장애물을 FMS 가 일정 시간 기억한다 (traffic.obstacles). 가까운 칸끼리 묶어 남은 시간을 보인다.
function obstacleRemaining(o) {
  const tv=window.trafficView;
  return Math.max(0,o.expires_in-(Date.now()-(tv?.fetchedAt||Date.now()))/1000);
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
  const list=window.trafficView?.snapshot?.obstacles||[];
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
function draw() {
  ctx.clearRect(0,0,view.w,view.h);
  if(!view.image||!view.meta)return;
  ctx.imageSmoothingEnabled=false;
  ctx.drawImage(view.image,view.tx,view.ty,view.image.width*view.scale,view.image.height*view.scale);
  view.hits=[];
  drawCongestionHeatmap();
  if(view.layers.zones)for(const z of view.annotations.zones||[]){
    if(window.zoneEditor?.editingId===z.zone_id)continue;
    const pts=z.polygon.map(point);
    if(pts.length<3)continue;
    ctx.beginPath();
    pts.forEach((p,i)=>i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y));
    ctx.closePath();
    const traffic=z.type==='occupancy'?window.trafficView?.snapshot?.zones.find(t=>t.zone_id===z.zone_id):null;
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
  window.reservationOverlay?.paint();
  const locs=[...(view.annotations.locations||[]).map(l=>({
    ...l,source:'맵',pose:l.pose
  })),...app.locations.filter(l=>l.map_id===app.map).map(l=>({
    ...l,source:'등록',pose:l
  }))];
  for(const l of locs){
    if(l.zone_id&&window.zoneEditor?.editingId===l.zone_id)continue;
    if(window.pointEditor?.editingName===l.name)continue;   // 편집 중인 목적지는 편집기가 그린다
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
      if(window.pointEditor?.editingName===d.name||!d.approach)continue;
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
  $('#mapLive').textContent=`로봇 ${robots.length}대 · ${heatmapText}${view.layers.robots?'':' · 로봇 표시 꺼짐'}`;
  const ppm=view.scale/view.meta.resolution;
  const meters=Math.pow(10,Math.floor(Math.log10(90/ppm)));
  const width=meters*ppm;
  $('#mapScale').style.width=`${width}px`;
  $('#mapScale').textContent=`${meters} m`;
  window.zoneEditor?.draw();
  window.pointEditor?.draw();
}
function selectedRobotJob(robot) {
  const active=['assigned','working','canceling'];
  return app.jobs.find(j=>j.robot_id===robot.robot_id&&active.includes(j.status)&&j.order_id===robot.state?.order_id)
    || app.jobs.find(j=>j.robot_id===robot.robot_id&&active.includes(j.status));
}
function refreshRobotInfo() {
  if(app.selection?.kind!=='robot'||$('#objectInfo').hidden)return;
  const id=app.selection.data.robot_id;
  const robot=app.robots.get(id)||{robot_id:id,liveness:'LOST',state:null};
  window.robotDetails.render($('#objectContent'),robot,selectedRobotJob(robot),app.batteryRemaining.get(id));
}
function showRobot(id) {
  const r=app.robots.get(id);
  if(!r){
    notify('아직 로봇 상태를 수신하지 못했습니다.');
    return;
  }
  showObject({
    kind:'robot',data:r
  });
}
function showObject(hit) {
  const box=$('#objectContent');
  box.replaceChildren();
  const d=hit.data;
  app.selection={
    ...hit,key:hit.kind==='robot'?`robot:${d.robot_id}`:hit.kind==='location'?`location:${d.source}:${d.name}`:`zone:${d.zone_id}`
  };
  $('#objectInfo').hidden=false;
  $('#objectInfo').classList.toggle('robot-popup',hit.kind==='robot');
  if(hit.kind==='robot'){
    window.robotDetails.render(box,d,selectedRobotJob(d),app.batteryRemaining.get(d.robot_id));
    if(app.page!=='map'){
      const dialog=document.createElement('dialog');
      dialog.className='panel robot-dialog';
      dialog.append(button('닫기',()=>dialog.close()),...box.childNodes);
      document.body.append(dialog);
      dialog.addEventListener('close',()=>dialog.remove());
      dialog.showModal();
      $('#objectInfo').hidden=true;
    }
  }
  else if(hit.kind==='location'){
    box.append(el('h3',d.name),el('p',types[d.type]||d.type),el('p',`좌표: ${poseText(d.pose)}`),el('p',d.source==='등록'?'관리자가 등록한 목적지':'맵에 포함된 원본 위치'),(d.source==='등록'&&deletable(d)
      // 위치를 바꿀 수 있는 목적지·충전소는 페이지를 옮기지 않고 오른쪽 패널에서 편집한다 (맵을 끌어 옮김).
      ?button(d.type==='charger'?'충전소 편집':'목적지 편집',()=>{$('#closeInfo').click();window.pointEditor.edit(d);})
      :button(d.source==='등록'?'목적지 편집':'목적지로 가져오기',()=>fillLocation({
        ...d.pose,name:d.name,type:d.type,map_id:app.map
      },d.source==='등록'))));
    if(d.source==='등록'){
      if(window.pointEditor?.copyable(d))box.append(button('목적지 복사',()=>{$('#closeInfo').click();window.pointEditor.copy(d);}));
      if(deletable(d))box.append(button('목적지 삭제',async()=>{if(await deleteLocation(d))$('#closeInfo').click();},'danger'));
    }
    const station=['pickup','tray_return'].includes(d.type)&&d.source==='등록'?app.pickupStations.find(s=>s.station_id===d.zone_id):null;
    if(station)pickupStationInfo(box,station,false);
  }
  else {
    const station=d.type==='pickup'?app.pickupStations.find(s=>s.station_id===d.zone_id):null;
    box.append(el('h3',station?.name||d.name||'이름 없는 구역'),el('p',({
      prohibit:'주행금지구역 (Forbidden zone)',elevator:'엘리베이터 구역 · 위치 표시용',slow:'감속 구역 · 구역 안 속도 제한',work:'작업 전용 구역 · 목적지가 안일 때만 진입',oneway:'일방통행 구역 · 표시 전용',
      occupancy:d.door?`자동문 · 문 ID ${d.door.door_id} · 한 대씩 통과`
        :d.gates?.length===2 && d.gates[0].gate_id==='a2b' && d.gates[1].gate_id==='b2a'
          ? '양방향 점유 통로 · 한 대씩 통과'
          :d.gates?.length?'점유 존 · 한 대씩 통과':'노드 없는 점유구역 · 한 대씩 진입',
      pickup:'픽업스테이션 구역 · 적재 장치 위치 표시용 (주행을 막지 않음)'
    })[d.type]||d.type));
    if(station)pickupStationInfo(box,station,true);
    window.zoneEditor?.actions(box,d);
  }
  draw();
}
function pickupStationInfo(box,station,fromZone) {
  box.append(el('p',`스테이션 ID: ${station.station_id}`));
  if(station.node)box.append(el('p',`⇲ 픽업 지점: ${poseText(station.node)}`));
  box.append(el('p',station.return_node?`⇱ 반납 지점: ${station.return_name} · ${poseText(station.return_node)}`:'⇱ 반납 지점: 없음',station.return_node?undefined:'warn'));
  if(station.status!=='ok'){
    box.append(el('p',`연결 확인 필요: ${station.problems.join(', ')}`,'warn'));
    // 구역이 사라진 손상 스테이션은 구역을 클릭할 수 없으므로 node 쪽에서 정리한다.
    if(!fromZone&&window.zoneEditor)box.append(button('픽업스테이션 삭제',()=>window.zoneEditor.deleteStation(station),'danger'));
  }
}
$('#closeInfo').onclick=()=>{
  app.selection=null;
  $('#objectInfo').hidden=true;
  draw();
};
let drag=null;
canvas.onpointerdown=e=>{
  if(e.button!==0)return;
  if(window.pointEditor?.pointerDown(e))return;
  if(window.zoneEditor?.pointerDown(e))return;
  drag={
    x:e.clientX,y:e.clientY,tx:view.tx,ty:view.ty,moved:false
  };
  canvas.setPointerCapture(e.pointerId);
};
canvas.onpointermove=e=>{
  if(window.pointEditor?.pointerMove(e))return;
  if(window.zoneEditor?.pointerMove(e))return;
  if(!drag)return;
  const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
  if(Math.hypot(dx,dy)>4)drag.moved=true;
  view.tx=drag.tx+dx;
  view.ty=drag.ty+dy;
  draw();
};
canvas.onpointerup=e=>{
  if(window.pointEditor?.pointerUp(e))return;
  if(window.zoneEditor?.pointerUp(e))return;
  if(!drag)return;
  const click=!drag.moved;
  drag=null;
  canvas.releasePointerCapture(e.pointerId);
  if(!click)return;
  const rect=canvas.getBoundingClientRect(),p={
    x:e.clientX-rect.left,y:e.clientY-rect.top
  };
  const hit=[...view.hits].reverse().find(h=>h.pts?inside(p,h.pts):Math.hypot(p.x-h.x,p.y-h.y)<h.r);
  if(hit)showObject(hit);
  else $('#closeInfo').click();
};
canvas.onpointercancel=()=>{
  drag=null;
  window.zoneEditor?.pointerCancel();
  window.pointEditor?.pointerCancel();
};
function inside(p,pts) {
  let result=false;
  for(let i=0,j=pts.length-1;i<pts.length;j=i++){
    const a=pts[i],b=pts[j];
    if((a.y>p.y)!==(b.y>p.y)&&p.x<(b.x-a.x)*(p.y-a.y)/(b.y-a.y)+a.x)result=!result;
  }
  return result;
}
canvas.addEventListener('wheel',e=>{
  e.preventDefault();const r=canvas.getBoundingClientRect();zoom(Math.exp(-e.deltaY*.0015),e.clientX-r.left,e.clientY-r.top);
},{
  passive:false
});
$('#mapStage').onkeydown=e=>{
  if(e.target!==$('#mapStage'))return;
  if(e.key==='+'||e.key==='=')zoom(1.3);
  else if(e.key==='-')zoom(1/1.3);
  else if(e.key==='0')fit();
  else if(e.key==='Escape'){
    if(window.pointEditor?.active)window.pointEditor.canLeave();
    else if(window.zoneEditor?.active)window.zoneEditor.canLeave();
    else $('#closeInfo').click();
  }
};
$('#zoomIn').onclick=()=>zoom(1.3);
$('#zoomOut').onclick=()=>zoom(1/1.3);
$('#fitMap').onclick=fit;
for(const input of document.querySelectorAll('[data-layer]'))input.onchange=()=>{
  view.layers[input.dataset.layer]=input.checked;
  $('#closeInfo').click();
  if(input.dataset.layer==='reservations'){draw();run(window.reservationOverlay.refresh);}
};
new ResizeObserver(resize).observe($('#mapStage'));
// WebSocket 으로 즉시 갱신하고 REST 스냅샷으로 liveness 및 등록 변경을 보완한다.
let fleetBusy=false,siteBusy=false;
async function pollFleet() {
  if(fleetBusy)return;
  fleetBusy=true;
  try{
    const body=await request('/api/v1/robots');
    app.robots=new Map(body.robots.map(r=>[r.robot_id,r]));
    renderRobots();
    refreshRobotInfo();
    draw();
  }
  finally{
    fleetBusy=false;
  }
}
function connectStream() {
  const ws=new WebSocket(`${location.protocol==='https:'?'wss:':'ws:'}//${location.host}/api/v1/robots/stream${window.fmsAuth.get()?'?api_key='+enc(window.fmsAuth.get()):''}`);
  ws.onmessage=e=>{
    try{
      const data=JSON.parse(e.data);
      if(data.type==='snapshot')app.robots=new Map(data.robots.map(r=>[r.robot_id,r]));
      else if(data.type==='event'){
        if(data.robot)app.robots.set(data.robot_id,data.robot);
        else app.robots.delete(data.robot_id);
      }
      if(app.page==='robots')renderRobots();
      refreshRobotInfo();
      draw();
    }
    catch(err){
      console.error('로봇 상태 수신 실패',err);
    }
  };
  ws.onclose=()=>setTimeout(connectStream,3000);
  ws.onerror=()=>ws.close();
}
async function health() {
  try{
    const h=await request('/health');
    $('#serverDot').classList.add('online');
    $('#serverStatus').textContent=h.mqtt_connected?'서버 · MQTT 연결됨':'서버 연결 · MQTT 대기';
    $('#healthDetail').textContent=`서버 정상 / MQTT ${h.mqtt_connected?'연결됨':'연결 대기'} / 수신 로봇 ${h.robots_known}대`;
  }
  catch{
    $('#serverDot').classList.remove('online');
    $('#serverStatus').textContent='서버 연결 끊김';
    $('#healthDetail').textContent='서버에 연결할 수 없습니다.';
  }
}
showPage(location.hash.slice(1)||'map');
renderAll();
run(async()=>{
  await loadSites();
  const last=lastSelection.get();
  if(last&&app.sites.some(s=>s.site_id===last.site))await selectSite(last.site,last.map||null);
  else if(app.sites.length)await selectSite(app.sites[0].site_id);
  else clearMap();
  await pollFleet();
});
health();
connectStream();
setInterval(()=>{
  health();run(pollFleet);
},3000);
setInterval(()=>{
  if(!app.site||siteBusy)return;siteBusy=true;run(async()=>{
    try{
      if(app.page==='robots')await loadSites();
      await refreshSite();
    }
    finally{
      siteBusy=false;
    }
  });
},6000);

// 수신이 끊겨도 열린 팝업의 마지막 수신 경과 시간은 갱신한다.
setInterval(refreshRobotInfo,1000);
