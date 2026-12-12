// static/zone-editor.js 에서 옮김. 구역·픽업스테이션 편집 (맵 화면의 패널 마크업은 markup/mapPanels.html).
import geometry from '../map/geometry.js'
import { app, patch, notify, run } from '../store.js'
import { request, mapURL, siteURL, enc } from '../api.js'
import { el, button } from '../dom.js'
import { refreshSite } from '../live.js'
import { view, canvas, ctx, draw, point, text, iconScale, drawDoorMarker, doorQueueAngles, showLayer, DOOR_COLORS, DOOR_MARKER_HEIGHT, GATE_COLORS } from '../map/view.js'

const $ = (s) => document.querySelector(s)
// 편집 좌표는 world 단위로 보관하고, 그릴 때만 화면 좌표로 변환한다.
// 다른 사용자가 저장한 버전 위에 덮어쓰지 않도록 시작 시 버전을 고정한다.
// 픽업스테이션 모드는 같은 사각형 편집에 픽업 node·반납 node(점+방향)를 더해 한 요청으로 저장한다.
export function createZoneEditor({ on, peers }) {
  const panel = $('#zoneEditor');
  const form = $('#zoneForm');
  const PICKUP_COLOR = '#f0a35e', RETURN_COLOR = '#5ec8f0';
  let active = false, busy = false, zoneId = null, baseVersion = null;
  let rect = null, gesture = null;
  // step: zone | node(픽업) | return(반납). 두 node 는 같은 방식(클릭=위치, 드래그=방향)으로 편집한다.
  let pickup = false, node = null, ret = null, step = 'zone', nodeGesture = null;
  let gates = [];
  // 자동문·양방향 통로: 진입점 A·B. 사용자가 고치기 전에는 구역 모양에서 기본 위치를 계산한다.
  let gateGesture = null;   // 노드 있는 점유구역에서 끌고 있는 표식 {gate, key: 'wait'|'exit'|'queue', index, off, old}
  let doorNodes = null, doorTouched = false, doorGesture = null;   // doorGesture: 끌고 있는 표식 {side, index(null=진입점, 숫자=대기열 자리), off}
  // 구역 복사: 원본 구역 기준 node 의 상대 위치. 복사본을 옮기거나 돌리면 node 가 따라간다 (null 이면 고정).
  let anchors = null;
  // 맵 클릭으로 node 찍기: {gate: 번호, key: 'wait'|'exit'|'queue'} 또는 {door: 'a'|'b'} (자동문 대기열). null 이면 꺼짐.
  let placing = null;
  let doorQueues = {a: [], b: []};   // A·B 쪽 대기열 (진입점 바로 뒤부터 줄 끝까지)
  const DOOR_OFFSET = 0.8;   // 서버 api/zones.py DOOR_NODE_OFFSET 과 같다
  const doorKeys = ['doorAx', 'doorAy', 'doorBx', 'doorBy'];
  const field = name => form.elements.namedItem(name);
  // 자동문 대기열 자리: theta 가 있으면 직접 돌린 방향(없으면 앞 자리를 바라본다)
  const queueCopy = p => ({x: p.x, y: p.y, ...(typeof p.theta === 'number' ? {theta: p.theta} : {})});
  const samePoint = (a, b) => a && b && Math.hypot(a.x - b.x, a.y - b.y) < 1e-6;
  // 저장 형식은 일반 점유 존이다. 서로 반대인 a2b/b2a gate 쌍으로 편집 모드를 복원한다.
  const isPassage = zone => zone?.type === 'occupancy' && !zone.door && zone.gates?.length === 2
    && zone.gates[0].gate_id === 'a2b' && zone.gates[1].gate_id === 'b2a'
    && samePoint(zone.gates[0].wait, zone.gates[1].exit)
    && samePoint(zone.gates[0].exit, zone.gates[1].wait);
  const dimensionKeys = ['x', 'y', 'width', 'height', 'rotation'];
  const nodeKeys = ['nodeX', 'nodeY', 'nodeHeading'];
  const returnKeys = ['returnX', 'returnY', 'returnHeading'];
  const editing = () => step === 'node' ? node : ret;
  const setEditing = value => { if (step === 'node') node = value; else ret = value; };
  const nodeStep = () => pickup && (step === 'node' || step === 'return');
  const minSize = () => view.meta.resolution;
  const bounds = () => ({
    left: view.meta.origin_x, top: view.meta.origin_y,
    right: view.meta.origin_x + view.meta.width_px * view.meta.resolution,
    bottom: view.meta.origin_y + view.meta.height_px * view.meta.resolution,
  });
  const clamp = (n, min, max) => Math.min(max, Math.max(min, n));
  const wrap = theta => Math.atan2(Math.sin(theta), Math.cos(theta));
  function mouse(e) {
    const r = canvas.getBoundingClientRect();
    return {x: e.clientX - r.left, y: e.clientY - r.top};
  }
  function world(p) {
    return {
      x: (p.x - view.tx) / view.scale * view.meta.resolution + view.meta.origin_x,
      y: (p.y - view.ty) / view.scale * view.meta.resolution + view.meta.origin_y,
    };
  }
  function bounded(p) {
    const b = bounds();
    return {x: clamp(p.x, b.left, b.right), y: clamp(p.y, b.top, b.bottom)};
  }
  function inBounds(p) {
    const b = bounds();
    return p.x >= b.left && p.x < b.right && p.y >= b.top && p.y < b.bottom;
  }
  function handles() {
    if (!rect) return [];
    const entries=[['nw',-1,-1],['n',0,-1],['ne',1,-1],['e',1,0],
      ['se',1,1],['s',0,1],['sw',-1,1],['w',-1,0]];
    const result=entries.map(([id,x,y])=>{
      const p=point(geometry.world({x:x*rect.width/2,y:y*rect.height/2},rect));
      return [id,p.x,p.y];
    });
    const p=point(geometry.world({x:0,y:-rect.height/2-30*view.meta.resolution/view.scale},rect));
    result.push(['rotate',p.x,p.y]);
    return result;
  }
  function hint() {
    if (busy) return '맵을 저장하고 있습니다…';
    if (placing) return placing.key === 'queue' || placing.door
      ? '맵을 클릭할 때마다 대기열 자리가 줄 끝에 붙습니다. 대기 node 에서 진입 반대쪽으로 한 줄로 찍고, 끝나면 [찍기 끝]을 누르세요.'
      : `맵에서 ${placing.key === 'wait' ? '대기' : '출구'} node 위치를 클릭하세요. Esc 로 취소합니다.`;
    if (pickup && step === 'node') return node
      ? '클릭해 픽업 지점을 옮기거나, 드래그·숫자 입력으로 로봇 방향을 조절하세요. 구역 밖도 됩니다.'
      : '로봇이 정지해 적재할 위치를 클릭하고, 드래그해 방향을 정하세요.';
    if (pickup && step === 'return') return ret
      ? '클릭해 반납 지점을 옮기거나, 드래그·숫자 입력으로 방향을 조절하세요. 픽업 지점과 1 m 이상 떨어뜨리세요.'
      : '로봇이 빈 트레이를 내려놓을 위치를 클릭하고, 드래그해 방향을 정하세요.';
    return rect ? '안쪽 드래그: 이동 · 사각 핸들: 크기 · 위쪽 원형 핸들: 회전. 각도도 입력할 수 있습니다.'
      : pickup ? '적재 장치·컨베이어가 있는 영역을 드래그해 사각형으로 그리세요.'
      : '맵에서 드래그해 사각형을 만드세요.';
  }
  // 일방통행 통로 = 진입 방향(gate)이 하나뿐인 점유 존. 저장 형식은 점유 존과 같다 (새 로직 없음).
  const oneway = () => field('type').value === 'oneway';
  const occupancy = () => ['occupancy', 'oneway'].includes(field('type').value);
  const automatic = () => field('type').value === 'occupancy_auto';
  const autodoor = () => !pickup && field('type').value === 'autodoor';
  const passage = () => !pickup && field('type').value === 'passage';
  const twoPoint = () => autodoor() || passage();
  function defaultDoorNodes() {
    if (!rect) return null;
    const alongWidth = passage() ? rect.width >= rect.height : rect.width <= rect.height;
    const d = (alongWidth ? rect.width : rect.height) / 2 + DOOR_OFFSET;
    const a = geometry.world(alongWidth ? {x: -d, y: 0} : {x: 0, y: -d}, rect);
    const b = geometry.world(alongWidth ? {x: d, y: 0} : {x: 0, y: d}, rect);
    return {a: {x: a.x, y: a.y}, b: {x: b.x, y: b.y}};
  }
  const currentDoorNodes = () => doorTouched ? doorNodes : defaultDoorNodes();
  function sync() {
    $('#addTrafficGate').hidden = oneway();
    $('#zoneSpeedLabel').hidden = pickup || field('type').value !== 'slow';
    field('speedLimit').disabled = busy;
    $('#trafficGateFields').hidden = pickup || !occupancy();   // 점유 존·일방통행 통로 모두 입구·출구 node 를 편집한다
    $('#doorFields').hidden = !twoPoint();
    $('#doorIdLabel').hidden = !autodoor();
    $('#twoPointLegend').textContent = passage() ? '통로 양쪽 진입점' : '자동문 진입점';
    $('#twoPointDescription').textContent = passage()
      ? '통로 양쪽 진입점 A·B 입니다. 한쪽 로봇이 통과해 차체가 구역을 벗어날 때까지 반대쪽 로봇은 기다립니다. 기본값은 긴 축 양쪽 경계 밖 0.8 m 지점입니다. 두 점은 구역 밖의 빈 공간에 두세요.'
      : '문 양쪽 진입점 A·B 입니다. 로봇은 진입점에서 문 열림을 신호하고, 열리면 통과해 반대쪽 진입점까지 갑니다. 기본값은 짧은 축 양쪽 경계 밖 0.8 m 지점입니다. 두 점은 구역 밖의 빈 공간에 두세요.';
    if (twoPoint()) {
      const n = currentDoorNodes();
      field('doorId').disabled = busy;
      doorKeys.forEach((k, i) => {
        field(k).disabled = !rect || busy;
        if (!doorTouched) field(k).value = n ? Number([n.a.x, n.a.y, n.b.x, n.b.y][i].toFixed(3)) : '';
      });
    }
    if (!pickup) $('#zoneDescription').textContent = passage()
      ? '좁은 통로를 양방향으로 한 대씩 통과시킵니다. 진입점에서 순서를 기다리고, 반대쪽 진입점을 지나 차체가 구역을 벗어나면 다음 로봇을 보냅니다. 자동문 신호는 보내지 않습니다.'
      : autodoor()
      ? '문 구역을 지나는 경로에 자동문 통과 단계가 들어갑니다. 한 대씩 통과하고, 진입점에서 문 열림 신호를 보냅니다. 저장하면 새 맵 버전을 로봇에 전달합니다.'
      : automatic()
      ? '구역에 로봇이 있으면 다음 로봇은 경계 밖에서 기다립니다. 대기 위치는 작업마다 자동으로 정합니다.'
      : occupancy()
      ? (oneway() ? '대기 node 에서 출구 node 방향으로만, 한 대씩 통과합니다. 반대 방향 진입로는 만들지 않습니다. 저장하면 새 맵 버전을 로봇에 전달합니다.'
        : '한 대씩 통과합니다. 구역 안 목적지로 갈 때는 입구 node 에서 차례를 기다린 뒤 들어가고, 나올 때는 출구 node 를 거칩니다. 입구·출구는 방향과 상관없이 어디든 찍을 수 있고, 맵의 삼각형을 끌거나 좌표 칸으로 옮깁니다. 차체 여유를 두고 구역 밖에 배치하세요. 저장하면 새 맵 버전을 로봇에 전달합니다.')
      : field('type').value === 'slow' ? '구역 안에서 로봇이 이 속도 이하로 달립니다. 주행을 막지는 않습니다. 감속을 지원하는 로봇 클라이언트가 필요합니다.'
      : field('type').value === 'work' ? '지나가는 경로는 이 구역을 피합니다. 목적지나 출발 위치가 구역 안일 때만 들어갑니다. 작업 전용 구역을 지원하는 로봇 클라이언트가 필요합니다.'
      : '저장하면 새 맵 버전을 활성화하고 로봇에 전달합니다. 엘리베이터 구역은 위치 표시용입니다.';
    $('#addTrafficGate').disabled = busy;
    $('#trafficGateRows').querySelectorAll('input,select,button').forEach(control => { control.disabled = busy; });
    for (const k of dimensionKeys) {
      field(k).disabled = !rect || busy;
      field(k).value = rect ? Number(rect[k].toFixed(3)) : '';
    }
    for (const [keys, value] of [[nodeKeys, node], [returnKeys, ret]]) {
      for (const k of keys) field(k).disabled = !value || busy;
      if (value) {
        field(keys[0]).value = Number(value.x.toFixed(3));
        field(keys[1]).value = Number(value.y.toFixed(3));
        field(keys[2]).value = Number((value.theta * 180 / Math.PI).toFixed(3));
      }
    }
    $('#saveZone').disabled = !rect || busy || (pickup && (!node || !ret));
    $('#cancelZone').disabled = busy;
    // 픽업스테이션 이름은 목적지 이름 변경으로 바꾼다 (작업·프리셋 참조를 함께 갱신).
    field('name').disabled = busy || (pickup && !!zoneId);
    // 기존 구역을 편집할 때는 종류를 바꿀 수 없다 (바꾸려면 삭제하고 새로 만든다). 새 구역·복사본은 고를 수 있다.
    const fixedType = !pickup && !!zoneId;
    field('type').disabled = busy || fixedType;
    field('type').title = fixedType ? '구역 종류는 편집할 때 바꿀 수 없습니다. 삭제하고 새로 만드세요.' : '';
    $('#pickupStepZone').disabled = busy;
    $('#pickupStepNode').disabled = busy || !rect;
    $('#pickupStepReturn').disabled = busy || !rect || !node;
    $('#pickupStepZone').classList.toggle('active', pickup && step === 'zone');
    $('#pickupStepNode').classList.toggle('active', pickup && step === 'node');
    $('#pickupStepReturn').classList.toggle('active', pickup && step === 'return');
    $('#zoneHint').textContent = hint();
  }
  function cancel() {
    active = false; rect = null; gesture = null; doorGesture = null; node = null; ret = null; nodeGesture = null; pickup = false; anchors = null;
    placing = null;
    panel.hidden = true;
    canvas.classList.remove('zone-drawing');
    $('#addZone').classList.remove('active');
    $('#addPickupStation').classList.remove('active');
    draw();
  }
  function canLeave() {
    if (!active) return true;
    if (busy) { notify('구역 저장이 끝날 때까지 기다려 주세요.'); return false; }
    if (!confirm('저장하지 않은 구역 편집을 취소할까요?')) return false;
    cancel();
    return true;
  }
  function start(zone = null, station = null, asPickup = false) {
    if (!view.image) { notify('먼저 활성 맵을 선택하세요.'); return false; }
    if (!canLeave()) return false;
    if (peers.point && !peers.point.canLeave()) return false;
    pickup = asPickup || !!station || zone?.type === 'pickup';
    active = true; zoneId = zone?.zone_id || null; baseVersion = view.version; anchors = null; placing = null;
    rect = zone ? rectangle(zone.polygon) : null;
    node = station?.node ? {...station.node} : null;
    ret = station?.return_node ? {...station.return_node} : null;
    // 반납 node 도입 전 스테이션은 반납 지점 지정부터 시작한다.
    step = station && node && !ret ? 'return' : 'zone';
    form.reset();
    const savedPassage = isPassage(zone);
    gates = structuredClone(zone?.door || savedPassage ? [] : zone?.gates || []);
    doorNodes = zone?.door ? {a: {...zone.door.node_a}, b: {...zone.door.node_b}}
      : savedPassage ? {a: {...zone.gates[0].wait}, b: {...zone.gates[1].wait}} : null;
    doorTouched = !!zone?.door || savedPassage;
    gates.forEach(g => {
      g.queue = g.queue || [];
      if (!g.wait) return;
      let ahead = g.wait;   // 저장된 방향이 앞 자리를 보는 자동 방향과 다르면 직접 정한 방향이다
      g.queue.forEach(q => {
        q.manual = Math.abs(wrap((q.theta || 0) - Math.atan2(ahead.y - q.y, ahead.x - q.x))) > 0.01;
        ahead = q;
      });
    });
    doorQueues = {a: (zone?.door?.queue_a || (savedPassage ? zone.gates[0].queue : []) || []).map(queueCopy),
                  b: (zone?.door?.queue_b || (savedPassage ? zone.gates[1].queue : []) || []).map(queueCopy)};
    renderGates();
    renderDoorQueues();
    field('name').value = station?.name || zone?.name || '';
    if (zone?.speed_limit) field('speedLimit').value = zone.speed_limit;
    field('type').value = pickup ? 'prohibit' : zone?.door ? 'autodoor' : savedPassage ? 'passage'
      : zone?.type === 'occupancy' && !gates.length ? 'occupancy_auto'
      : (zone?.type || 'prohibit');   // 일방통행(oneway)은 저장 형식이 방향 하나짜리 점유 존과 같아 불러올 때 구별하지 않는다
    field('doorId').value = zone?.door?.door_id || '';
    if (doorNodes) {
      field('doorAx').value = Number(doorNodes.a.x.toFixed(3)); field('doorAy').value = Number(doorNodes.a.y.toFixed(3));
      field('doorBx').value = Number(doorNodes.b.x.toFixed(3)); field('doorBy').value = Number(doorNodes.b.y.toFixed(3));
    }
    $('#zoneTypeLabel').hidden = pickup;
    $('#pickupNodeFields').hidden = !pickup;
    $('#zoneDescription').textContent = pickup
      ? (station && !station.return_node
        ? '이 스테이션에는 반납 지점이 없습니다. 반납 지점을 지정해 저장하세요.'
        : '구역은 적재 장치 위치를 알리는 표시용이며 주행을 막지 않습니다. 구역을 바꾸면 새 맵 버전을 로봇에 전달합니다.')
      : '저장하면 새 맵 버전을 활성화하고 로봇에 전달합니다. 엘리베이터 구역은 위치 표시용입니다.';
    $('#saveZone').textContent = pickup ? '픽업스테이션 저장' : '구역 저장';
    $('#zoneEditorTitle').textContent = pickup
      ? (zone ? '픽업스테이션 편집' : '픽업스테이션 추가')
      : (zone ? '구역 편집' : '구역 그리기');
    panel.hidden = false;
    patch({selection:null});
    $('#layers').open = false;
    view.layers.zones = true;
    showLayer('zones');
    canvas.classList.add('zone-drawing');
    $(pickup ? '#addPickupStation' : '#addZone').classList.add('active');
    sync(); draw();
    if (!field('name').disabled) field('name').focus();
    return true;
  }
  // 선택한 구역과 같은 종류·크기·회전·node 배치로 새 구역을 연다. 원본과 겹치지 않게 옆에 놓고, 사용자가 옮겨서 저장한다.
  function copy(zone) {
    const source = rectangle(zone.polygon);
    if (!source) { notify('사각형 구역만 복사할 수 있습니다.'); return; }
    if (!start(zone)) return;
    zoneId = null;
    field('name').value = `${zone.name || zone.zone_id} 복사`;
    field('doorId').value = '';   // 비우면 서버가 새 zone_id 를 문 id 로 쓴다
    gates = gates.map(g => ({...g, gate_id: `gate-${Date.now()}-${Math.random().toString(16).slice(2)}`}));
    const rot = source.rotation * Math.PI / 180;
    const pin = pose => pose && {...geometry.local(pose, source), theta: (pose.theta || 0) - rot};
    anchors = {gates: gates.map(g => ({wait: pin(g.wait), exit: pin(g.exit), queue: g.queue.map(pin)})),
               door: doorNodes && {a: pin(doorNodes.a), b: pin(doorNodes.b)},
               doorQueues: {a: doorQueues.a.map(pin), b: doorQueues.b.map(pin)}};
    // node 까지 포함한 외곽 크기만큼 옆으로 옮긴다. 맵 밖이면 반대쪽·아래·위 순서로 시도한다.
    const pts = [...geometry.corners(source), ...gates.flatMap(g => [g.wait, g.exit, ...g.queue]),
                 ...(doorNodes ? [doorNodes.a, doorNodes.b] : []), ...doorQueues.a, ...doorQueues.b].filter(Boolean);
    const w = Math.max(...pts.map(p => p.x)) - Math.min(...pts.map(p => p.x)) + 0.5;
    const h = Math.max(...pts.map(p => p.y)) - Math.min(...pts.map(p => p.y)) + 0.5;
    const placed = [[w, 0], [-w, 0], [0, h], [0, -h]].map(([dx, dy]) => ({...source, x: source.x + dx, y: source.y + dy}))
      .find(r => geometry.fits(r, bounds()));
    if (placed) rect = placed;
    follow();
    renderGates();
    renderDoorQueues();
    $('#zoneEditorTitle').textContent = '구역 복사';
    sync(); draw();
    notify(placed ? '복사본을 원하는 위치로 옮긴 뒤 저장하세요. 대기·출구·문 node 도 함께 움직입니다.'
                  : '복사본이 원본과 겹칩니다. 원하는 위치로 옮긴 뒤 저장하세요.');
  }
  // 복사 중이면 node 를 구역의 이동·회전에 맞춰 다시 놓는다.
  function follow() {
    if (!anchors || !rect) return;
    const rot = rect.rotation * Math.PI / 180;
    const place = a => a && {...geometry.world(a, rect), theta: wrap(a.theta + rot)};
    gates.forEach((g, i) => {
      const a = anchors.gates[i];
      if (!a) return;
      if (a.wait) g.wait = place(a.wait);
      if (a.exit) g.exit = place(a.exit);
      a.queue.forEach((q, k) => { if (q) g.queue[k] = place(q); });
    });
    for (const side of ['a', 'b'])
      anchors.doorQueues[side].forEach((q, k) => {
        if (!q) return;
        const w = place(q), custom = typeof doorQueues[side][k]?.theta === 'number';
        doorQueues[side][k] = {x: w.x, y: w.y, ...(custom ? {theta: w.theta} : {})};
      });
    if (anchors.door && doorNodes) {
      const a = place(anchors.door.a), b = place(anchors.door.b);
      doorNodes = {a: {x: a.x, y: a.y}, b: {x: b.x, y: b.y}};
      doorKeys.forEach((k, i) => { field(k).value = Number([a.x, a.y, b.x, b.y][i].toFixed(3)); });
    }
  }
  // 찍은 대기·출구 node 의 방향은 대기 -> 출구 진행 방향으로 맞춘다 (목적지에서 고른 node 는 그 방향을 쓴다).
  function aim(g) {
    // 입구·출구 node 는 어디에 찍어도 된다 (통과 방향은 따지지 않는다). 표식은 입구가 구역 쪽, 출구가 구역 바깥쪽을 향한다.
    if (!rect) return;
    const c = geometry.center(rect);
    if (g.wait?.clicked && !g.wait.manual) g.wait.theta = Math.atan2(c.y - g.wait.y, c.x - g.wait.x);
    if (g.exit?.clicked && !g.exit.manual) g.exit.theta = Math.atan2(g.exit.y - c.y, g.exit.x - c.x);
  }
  function place(w) {
    if (!inBounds(w)) { notify('맵 범위 안의 위치를 선택하세요.'); return; }
    const pt = {x: Number(w.x.toFixed(3)), y: Number(w.y.toFixed(3))};
    if (placing.door) {
      doorQueues[placing.door].push(pt);
      anchors?.doorQueues[placing.door].push(null);
      renderDoorQueues();
    } else {
      const g = gates[placing.gate];
      if (!g) { placing = null; return; }
      if (placing.key === 'queue') {
        g.queue.push({...pt, theta: 0});
        anchors?.gates[placing.gate]?.queue.push(null);
      } else {
        g[placing.key] = {...pt, theta: 0, clicked: true};
        if (anchors?.gates[placing.gate]) anchors.gates[placing.gate][placing.key] = null;
        aim(g);
        placing = null;
      }
      renderGates();
    }
    sync(); draw();
  }
  function togglePlacing(target) {
    const same = placing && placing.gate === target.gate && placing.key === target.key && placing.door === target.door;
    placing = same ? null : target;
    renderGates(); renderDoorQueues(); sync();
  }
  // 대기열 자리의 방향: 각 자리는 앞 자리(맨 앞은 대기 node)를 본다. 서버 queue_poses 와 같다.
  function queuePoses(points, head) {
    let ahead = head;
    return points.map(q => {
      const auto = Math.atan2(ahead.y - q.y, ahead.x - q.x);
      const pose = {x: q.x, y: q.y, theta: q.manual ? wrap(q.theta) : auto}; ahead = q; return pose;
    });
  }
  const plain = pose => pose && {x: pose.x, y: pose.y, theta: wrap(pose.theta || 0)};
  function rectangle(polygon) {
    // 벤더의 임의 다각형을 사각형으로 바꾸지 않는다.
    return geometry.fromPolygon(polygon);
  }
  function setStep(next) {
    if (busy || (next !== 'zone' && !rect) || (next === 'return' && !node)) return;
    step = next; sync(); draw();
  }
  // 자동문 표식(진입점·대기열 자리 삼각형) 위인지 판정한다. 꼭짓점과 몸통 중심 중 가까운 쪽 기준.
  function doorAt(p) {
    const n = currentDoorNodes();
    if (!n) return null;
    const pa = point(n.a), pb = point(n.b), toB = Math.atan2(pb.y - pa.y, pb.x - pa.x);
    const items = [{side: 'a', index: null, pose: n.a, ang: toB}, {side: 'b', index: null, pose: n.b, ang: toB + Math.PI}];
    for (const side of ['a', 'b']) {
      const angs = doorQueueAngles(doorQueues[side], n[side]);
      doorQueues[side].forEach((q, index) => items.push({side, index, pose: q, ang: angs[index]}));
    }
    let best = null;
    for (const it of items) {
      const q = point(it.pose);
      const body = {x: q.x - Math.cos(it.ang) * DOOR_MARKER_HEIGHT * 0.65, y: q.y - Math.sin(it.ang) * DOOR_MARKER_HEIGHT * 0.65};
      const d = Math.min(Math.hypot(p.x - q.x, p.y - q.y), Math.hypot(p.x - body.x, p.y - body.y));
      if (d <= 16 * iconScale(DOOR_MARKER_HEIGHT) && (!best || d < best.d)) best = {...it, d};
    }
    return best;
  }
  function moveDoor(e) {
    const w = bounded(world(mouse(e))), g = doorGesture;
    if (g.aim) {   // 방향만 바꾼다 (커서가 자리에 거의 겹치면 무시)
      const q = doorQueues[g.side][g.index], c = world(mouse(e));
      if (Math.hypot(c.x - q.x, c.y - q.y) > view.meta.resolution) q.theta = Math.atan2(c.y - q.y, c.x - q.x);
      return;
    }
    const to = {x: w.x + g.off.x, y: w.y + g.off.y};
    if (g.index !== null) {   // 대기열 자리
      doorQueues[g.side][g.index] = {...doorQueues[g.side][g.index], ...to};   // theta 는 유지
      if (anchors?.doorQueues) anchors.doorQueues[g.side][g.index] = null;   // 직접 옮긴 자리는 구역을 따라가지 않는다
      return;
    }
    if (!doorTouched) {   // 처음 끄는 순간 현재 기본값을 붙잡아 두고 한 점만 바꾼다
      const n = defaultDoorNodes();
      doorNodes = n && {a: {...n.a}, b: {...n.b}};
      doorTouched = true;
    }
    if (anchors) anchors.door = null;
    doorNodes[g.side] = to;
    const k = g.side === 'a' ? ['doorAx', 'doorAy'] : ['doorBx', 'doorBy'];
    field(k[0]).value = Number(to.x.toFixed(3));
    field(k[1]).value = Number(to.y.toFixed(3));
  }
  // 새 입구·출구: 구역 긴 변 한쪽 경계 밖(0.8 m)에 입구 node 를 놓고, 출구 node 는 그 옆 1.2 m 에 놓는다 (겹치지 않게).
  // 위치는 자유라서 마우스로 끌거나 좌표 칸으로 옮긴다. 구역을 아직 안 그렸으면 비워 둔다.
  function newGate() {
    const g = {gate_id: `gate-${Date.now()}-${Math.random().toString(16).slice(2)}`, wait: null, exit: null, queue: []};
    if (!rect) return g;
    const long = rect.width >= rect.height, r3 = n => Number(n.toFixed(3));
    const d = (long ? rect.width : rect.height) / 2 + DOOR_OFFSET;
    const wait = geometry.world(long ? {x: -d, y: 0} : {x: 0, y: -d}, rect);
    const exit = geometry.world(long ? {x: -d, y: 1.2} : {x: 1.2, y: -d}, rect);
    g.wait = {x: r3(wait.x), y: r3(wait.y), theta: 0, clicked: true};
    g.exit = {x: r3(exit.x), y: r3(exit.y), theta: 0, clicked: true};
    aim(g);
    return g;
  }
  // 대기·출구 node 와 대기열 자리 삼각형 위인지 판정한다 (자동문 표식과 같은 기준)
  function gateAt(p) {
    const items = [];
    gates.forEach((g, gate) => {
      for (const key of ['wait', 'exit']) if (g[key]) items.push({gate, key, index: null, pose: g[key], ang: g[key].theta || 0});
      if (g.wait) queuePoses(g.queue, g.wait).forEach((q, index) => items.push({gate, key: 'queue', index, pose: g.queue[index], ang: q.theta}));
    });
    let best = null;
    for (const it of items) {
      const q = point(it.pose);
      const body = {x: q.x - Math.cos(it.ang) * DOOR_MARKER_HEIGHT * 0.65, y: q.y - Math.sin(it.ang) * DOOR_MARKER_HEIGHT * 0.65};
      const d = Math.min(Math.hypot(p.x - q.x, p.y - q.y), Math.hypot(p.x - body.x, p.y - body.y));
      if (d <= 16 * iconScale(DOOR_MARKER_HEIGHT) && (!best || d < best.d)) best = {...it, d};
    }
    return best;
  }
  function moveGate(e) {
    const g = gateGesture, w = bounded(world(mouse(e))), gate = gates[g.gate];
    if (g.aim) {
      const target = g.key === 'queue' ? gate.queue[g.index] : gate[g.key], c = world(mouse(e));
      if (Math.hypot(c.x - target.x, c.y - target.y) > view.meta.resolution) { target.theta = Math.atan2(c.y - target.y, c.x - target.x); target.manual = true; }
      return;
    }
    const to = {x: Number((w.x + g.off.x).toFixed(3)), y: Number((w.y + g.off.y).toFixed(3))};
    if (g.key === 'queue') {
      gate.queue[g.index] = {...gate.queue[g.index], ...to};
      if (anchors?.gates[g.gate]) anchors.gates[g.gate].queue[g.index] = null;   // 직접 옮긴 자리는 구역을 따라가지 않는다
    } else {
      gate[g.key] = {...gate[g.key], ...to, clicked: true};   // clicked: 방향을 대기 -> 출구로 맞춘다
      if (anchors?.gates[g.gate]) anchors.gates[g.gate][g.key] = null;
      aim(gate);
    }
  }
  function pointerDown(e) {
    if (!active) return false;
    if (busy) return true;
    const p = mouse(e);
    if (placing) { place(world(p)); return true; }
    if (twoPoint()) {
      const hit = doorAt(p);
      if (hit) {
        const w = world(p);
        // 대기열 자리는 Shift 를 누르고 끌면 위치는 그대로 두고 방향만 커서 쪽으로 돌린다.
        const aimOnly = e.shiftKey && hit.index !== null;
        doorGesture = {side: hit.side, index: hit.index, aim: aimOnly, off: {x: hit.pose.x - w.x, y: hit.pose.y - w.y},
                       old: {nodes: doorTouched ? structuredClone(doorNodes) : null, queues: structuredClone(doorQueues)}};
        canvas.setPointerCapture(e.pointerId);
        draw(); return true;
      }
    }
    if (occupancy() && !pickup) {
      const hit = gateAt(p);
      if (hit) {
        const w = world(p);
        // Shift 를 누르고 끌면 위치는 그대로 두고 방향만 커서 쪽으로 돌린다 (입구·출구·대기열 자리 모두)
        gateGesture = {gate: hit.gate, key: hit.key, index: hit.index, aim: e.shiftKey, off: {x: hit.pose.x - w.x, y: hit.pose.y - w.y},
                       old: structuredClone(gates)};
        canvas.setPointerCapture(e.pointerId);
        draw(); return true;
      }
    }
    if (nodeStep()) {
      const w = world(p);
      if (!inBounds(w)) { notify('맵 범위 안의 위치를 선택하세요.'); return true; }
      const current = editing();
      nodeGesture = {screen: p, old: current ? {...current} : null};
      setEditing({x: w.x, y: w.y, theta: current?.theta || 0});
      canvas.setPointerCapture(e.pointerId);
      sync(); draw(); return true;
    }
    const w = world(p);
    const handle = handles().find(([,x,y])=>Math.abs(x-p.x)<=8 && Math.abs(y-p.y)<=8);
    if (rect && handle) gesture = {mode: handle[0], start: w, rect: {...rect}};
    else if (rect && Math.abs(geometry.local(w,rect).x)<=rect.width/2 && Math.abs(geometry.local(w,rect).y)<=rect.height/2)
      gesture = {mode:'move', start:w, rect:{...rect}};
    else if (!rect) {
      if (!inBounds(world(p))) return true;
      gesture = {mode:'create', start:bounded(w), rect:null};
    } else return true;
    canvas.setPointerCapture(e.pointerId);
    return true;
  }
  function pointerMove(e) {
    if (!active) return false;
    if (busy) return true;
    if (doorGesture) { moveDoor(e); draw(); return true; }
    if (gateGesture) { moveGate(e); draw(); return true; }
    if (nodeGesture) {
      const p = mouse(e), dx = p.x - nodeGesture.screen.x, dy = p.y - nodeGesture.screen.y;
      if (Math.hypot(dx, dy) > 6) editing().theta = Math.atan2(dy, dx);
      sync(); draw(); return true;
    }
    if (!gesture) return true;
    const raw = world(mouse(e)), p = bounded(raw), g = gesture, b = bounds(), min = minSize();
    if (g.mode === 'create') {
      rect = {x: Math.min(p.x,g.start.x), y: Math.min(p.y,g.start.y),
        width: Math.abs(p.x-g.start.x), height: Math.abs(p.y-g.start.y), rotation:0};
    } else if (g.mode === 'move') {
      rect = geometry.move(g.rect,raw.x-g.start.x,raw.y-g.start.y,b);
    } else if (g.mode === 'rotate') {
      const c=geometry.center(g.rect);
      const delta=Math.atan2(raw.y-c.y,raw.x-c.x)-Math.atan2(g.start.y-c.y,g.start.x-c.x);
      const candidate={...g.rect,rotation:wrap(g.rect.rotation*Math.PI/180+delta)*180/Math.PI};
      if(geometry.fits(candidate,b))rect=candidate;
    } else {
      const candidate=geometry.resize(g.rect,g.mode,raw,min);
      if(geometry.fits(candidate,b))rect=candidate;
    }
    follow();
    sync(); draw(); return true;
  }
  function pointerUp(e) {
    if (!active) return false;
    if (doorGesture) {
      moveDoor(e); doorGesture = null;
      if (canvas.hasPointerCapture(e.pointerId)) canvas.releasePointerCapture(e.pointerId);
      renderDoorQueues();   // 대기열 좌표 표시 갱신
      draw(); return true;
    }
    if (gateGesture) {
      moveGate(e); gateGesture = null;
      if (canvas.hasPointerCapture(e.pointerId)) canvas.releasePointerCapture(e.pointerId);
      renderGates();   // 좌표 칸 갱신
      draw(); return true;
    }
    if (nodeGesture) {
      pointerMove(e);
      nodeGesture = null;
      // 픽업 지점을 처음 찍었으면 반납 지점 지정으로 넘어간다.
      if (step === 'node' && !ret) step = 'return';
      if (canvas.hasPointerCapture(e.pointerId)) canvas.releasePointerCapture(e.pointerId);
      sync(); draw();
      return true;
    }
    if (gesture) {
      pointerMove(e);
      if (rect && (rect.width < minSize() || rect.height < minSize())) rect=gesture.rect;
      const created = gesture.mode === 'create' && rect;
      gesture=null;
      if(canvas.hasPointerCapture(e.pointerId))canvas.releasePointerCapture(e.pointerId);
      // 새 구역을 그린 직후에는 픽업 지점 지정으로 넘어간다.
      if (pickup && created && !node) step = 'node';
      if (created && occupancy()) {   // 구역보다 종류를 먼저 고른 경우: 비어 있는 입구·출구를 새 구역에 맞춰 기본 배치한다
        gates.forEach((g, i) => { if (!g.wait && !g.exit) { const d = newGate(); g.wait = d.wait; g.exit = d.exit; } });
        renderGates();
      }
      if (anchors) renderGates();   // 따라 움직인 node 의 저장 좌표 표시를 갱신한다
      sync(); draw();
    }
    return true;
  }
  function pointerCancel() {
    if (doorGesture) {
      doorNodes = doorGesture.old.nodes; doorTouched = !!doorGesture.old.nodes; doorQueues = doorGesture.old.queues; doorGesture = null;
      const n = currentDoorNodes();
      doorKeys.forEach((k, i) => { field(k).value = n ? Number([n.a.x, n.a.y, n.b.x, n.b.y][i].toFixed(3)) : ''; });
      draw(); return;
    }
    if (gateGesture) { gates = gateGesture.old; gateGesture = null; renderGates(); draw(); return; }
    if (nodeGesture) { setEditing(nodeGesture.old); nodeGesture = null; sync(); draw(); return; }
    if (!gesture) return;
    rect=gesture.rect; gesture=null; follow(); sync(); draw();
  }
  function drawNode(node, color, label, current) {
    if (!node) return;
    const p = point(node);
    if (rect) {
      // 구역과 node 의 연결을 보여준다 (node 는 구역 밖일 수 있다).
      const c = point({x: rect.x + rect.width / 2, y: rect.y + rect.height / 2});
      ctx.save(); ctx.strokeStyle = color; ctx.lineWidth = 1.5; ctx.setLineDash([4, 4]);
      ctx.beginPath(); ctx.moveTo(c.x, c.y); ctx.lineTo(p.x, p.y); ctx.stroke(); ctx.restore();
    }
    ctx.save(); ctx.translate(p.x, p.y); ctx.rotate(node.theta);
    ctx.fillStyle = '#152334'; ctx.strokeStyle = color; ctx.lineWidth = current ? 3 : 2;
    ctx.beginPath(); ctx.arc(0, 0, 9, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    ctx.setLineDash([5, 4]); ctx.beginPath(); ctx.moveTo(12, 0); ctx.lineTo(55, 0); ctx.stroke(); ctx.setLineDash([]);
    ctx.beginPath(); ctx.moveTo(55, 0); ctx.lineTo(45, -6); ctx.lineTo(45, 6); ctx.closePath();
    ctx.fillStyle = color; ctx.fill();
    ctx.restore();
    // 두 node 가 가까워도 읽히도록 반납 표식은 아래쪽에 쓴다.
    text(label, p.x + 13, label.startsWith('⇱') ? p.y + 24 : p.y - 13, color);
  }
  function drawEditor() {
    if (!active || !view.image) return;
    const color = pickup ? PICKUP_COLOR : occupancy() || automatic() || twoPoint() ? '#59c8be' : field('type').value==='elevator' ? '#ab9aee' : field('type').value==='work' ? '#c9d65a' : '#f2848c';
    if (rect) {
      const pts=geometry.corners(rect).map(point), a=pts[0];
      ctx.save(); ctx.fillStyle=color+'45'; ctx.strokeStyle=color; ctx.lineWidth=2;
      ctx.beginPath();pts.forEach((p,i)=>i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y));ctx.closePath();ctx.fill();
      ctx.setLineDash([6,4]);ctx.stroke();ctx.setLineDash([]);
      if (!pickup || step === 'zone') for (const [id,x,y] of handles()) {
        ctx.fillStyle='#f2f5fb';
        if(id==='rotate'){
          const [,nx,ny]=handles().find(h=>h[0]==='n');
          ctx.beginPath();ctx.moveTo(nx,ny);ctx.lineTo(x,y);ctx.stroke();
          ctx.beginPath();ctx.arc(x,y,6,0,Math.PI*2);ctx.fill();ctx.stroke();
        }else{ctx.fillRect(x-4,y-4,8,8);ctx.strokeRect(x-4,y-4,8,8);}
      }
      text(`${rect.width.toFixed(3)} × ${rect.height.toFixed(3)} m · ${rect.rotation.toFixed(3)}°`, a.x, a.y-12, color);
      ctx.restore();
    }
    if (pickup) {
      drawNode(node, color, '⇲ 픽업', step === 'node');
      drawNode(ret, RETURN_COLOR, '⇱ 반납', step === 'return');
    } else if (twoPoint()) {
      const n = currentDoorNodes();
      if (n) {
        // 진입점·대기열 자리는 삼각형 표식(뾰족한 끝 = 좌표)이고 마우스로 끌어 옮긴다. A 쪽 청록, B 쪽 주황.
        const pa = point(n.a), pb = point(n.b), toB = Math.atan2(pb.y - pa.y, pb.x - pa.x);
        for (const [side, label, ang] of [['a', passage() ? '통로 A' : '문 A', toB], ['b', passage() ? '통로 B' : '문 B', toB + Math.PI]]) {
          const q = point(n[side]), c = DOOR_COLORS[side];
          drawDoorMarker(q, ang, c, doorGesture?.side === side && doorGesture.index === null);
          text(label, q.x + 13, q.y - 13, c);
          const angs = doorQueueAngles(doorQueues[side], n[side]);
          doorQueues[side].forEach((pose, k) => {
            const p = point(pose);
            drawDoorMarker(p, angs[k], c, doorGesture?.side === side && doorGesture.index === k);
            text(`${side.toUpperCase()} 줄 ${k + 2}`, p.x + 11, p.y - 11, c);
          });
        }
      }
    } else if (occupancy()) {
      // 대기·출구 node 와 대기열 자리는 삼각형 표식(뾰족한 끝 = 좌표, 향하는 방향)이고 마우스로 끌어 옮긴다.
      const label = (pose, title, c) => { const p = point(pose); text(title, p.x + 9 * iconScale(DOOR_MARKER_HEIGHT), p.y - 9 * iconScale(DOOR_MARKER_HEIGHT), c); };
      gates.forEach((g, i) => {
        const on = key => gateGesture?.gate === i && gateGesture.key === key;
        if (g.wait) { drawDoorMarker(point(g.wait), g.wait.theta || 0, GATE_COLORS.wait, on('wait')); label(g.wait, `입구 ${i + 1}`, GATE_COLORS.wait); }
        if (g.exit) { drawDoorMarker(point(g.exit), g.exit.theta || 0, GATE_COLORS.exit, on('exit')); label(g.exit, `출구 ${i + 1}`, GATE_COLORS.exit); }
        if (g.wait) queuePoses(g.queue, g.wait).forEach((q, k) => {
          drawDoorMarker(point(q), q.theta, GATE_COLORS.wait, on('queue') && gateGesture.index === k);
          label(q, `입구 ${i + 1}-줄 ${k + 2}`, GATE_COLORS.wait);
        });
      });
    }
  }
  async function deleteStation(station) {
    const name = station.name || station.station_id;
    if (!confirm(`픽업스테이션 '${name}'의 구역과 픽업·반납 지점을 함께 삭제할까요?`)) return;
    const url = `${siteURL()}/maps/${enc(station.map_id)}/pickup-stations/${enc(station.station_id)}?base_version=${enc(view.version)}`;
    const result = await request(url, 'DELETE');
    patch({selection:null}); await refreshSite();
    notify(result.map_changed ? '픽업스테이션을 삭제하고 새 맵을 적용했습니다.' : '픽업스테이션을 삭제했습니다.');
  }
  function actions(box, zone) {
    if (zone.type === 'pickup') {
      const station = (app.pickupStations || []).find(s => s.station_id === zone.zone_id);
      // 반납 지점만 없는 스테이션(도입 전)은 편집으로 반납 지점을 추가한다.
      const onlyReturn = station && station.problems?.length === 1 && !station.return_node && station.node;
      if ((station?.status === 'ok' || onlyReturn) && rectangle(zone.polygon))
        box.append(button(onlyReturn ? '반납 지점 추가' : '픽업스테이션 편집', () => start(zone, station)));
      if (station) box.append(button('픽업스테이션 삭제', () => deleteStation(station), 'danger'));
      return;
    }
    if (['prohibit','elevator','occupancy','slow','work'].includes(zone.type) && rectangle(zone.polygon))
      box.append(button('구역 편집',()=>start(zone)), button('구역 복사',()=>copy(zone)));
    box.append(button('구역 삭제',async()=>{
      if (!confirm(`'${zone.name||zone.zone_id}' 구역을 삭제하고 새 맵 버전을 적용할까요?`)) return;
      const version=view.version, url=`${mapURL()}/zones/${enc(zone.zone_id)}?base_version=${enc(version)}`;
      await request(url,'DELETE');
      patch({selection:null}); await refreshSite(); notify('구역을 삭제하고 새 맵을 적용했습니다.');
    },'danger'));
  }
  for(const k of dimensionKeys) field(k).addEventListener('input',()=>{
    if (!rect || busy) return;
    const values=Object.fromEntries(dimensionKeys.map(n=>[n,Number(field(n).value)]));
    if (dimensionKeys.some(n=>field(n).value==='' || !Number.isFinite(values[n]))) return;
    if (values.width < minSize() || values.height < minSize()) return;
    if(!geometry.fits(values,bounds()))return;
    rect=values; follow(); if (anchors) renderGates(); draw();
  });
  for (const [keys, kind] of [[nodeKeys, 'node'], [returnKeys, 'return']]) for (const k of keys)
    field(k).addEventListener('input', () => {
      if (!(kind === 'node' ? node : ret) || busy) return;
      const [x, y, deg] = keys.map(n => Number(field(n).value));
      if (keys.some(n => field(n).value === '') || ![x, y, deg].every(Number.isFinite) || !inBounds({x, y})) return;
      const value = {x, y, theta: wrap((deg % 360) * Math.PI / 180)};
      if (kind === 'node') node = value; else ret = value;
      draw();
    });
  function renderGates() {
    const box = $('#trafficGateRows'); box.replaceChildren();
    const choices = [...app.locations.filter(l => l.map_id === app.map).map(l => ({name:l.name, pose:{x:l.x,y:l.y,theta:l.theta}})),
      ...(view.annotations.locations || []).map(l => ({name:`맵: ${l.name}`,pose:l.pose}))];
    gates.forEach((gate, index) => {
      const row = el('div');
      row.append(el('strong', `입구·출구 ${index+1}`));
      for (const [key, title] of [['wait','입구 node'], ['exit','출구 node']]) {
        const labelNode = el('label', title), select = el('select');
        select.append(new Option('선택하세요', ''));
        if (gate[key]) {
          select.append(new Option(`저장 좌표 (${gate[key].x.toFixed(3)}, ${gate[key].y.toFixed(3)})`, 'saved'));
          select.value = 'saved';
        }
        choices.forEach((c,i) => select.append(new Option(c.name, String(i))));
        select.onchange = () => { if (select.value !== 'saved' && anchors?.gates[index]) anchors.gates[index][key] = null;
          gate[key] = select.value === 'saved' ? gate[key]
          : select.value === '' ? null : {...choices[Number(select.value)].pose}; aim(gate); renderGates(); draw(); };
        const picking = placing?.gate === index && placing.key === key;
        labelNode.append(select); row.append(labelNode);
        // 좌표 칸: 맵에서 삼각형을 끌어도 같은 값이 바뀐다. 둘 다 숫자일 때만 반영한다.
        const xy = ['x', 'y'].map(axis => {
          const input = el('input');
          input.type = 'number'; input.step = 'any'; input.style.width = '6.5em'; input.title = `${title} ${axis.toUpperCase()} 좌표 (m)`;
          if (gate[key]) input.value = Number(gate[key][axis].toFixed(3));
          return input;
        });
        const applyXY = () => {
          const x = Number(xy[0].value), y = Number(xy[1].value);
          if (xy.some(i => i.value === '') || !Number.isFinite(x) || !Number.isFinite(y) || !inBounds({x, y})) return;
          if (anchors?.gates[index]) anchors.gates[index][key] = null;
          gate[key] = {...(gate[key] || {theta: 0}), x, y, clicked: true};
          aim(gate); draw();
        };
        xy.forEach(i => i.addEventListener('input', applyXY));
        const deg = el('input');   // 방향(°): 입구는 구역 쪽, 출구는 바깥쪽이 기본. 직접 고치면 그 값을 유지한다
        deg.type = 'number'; deg.step = 'any'; deg.style.width = '5em'; deg.placeholder = '자동';
        deg.title = `${title} 방향(°). 비우면 자동입니다. 맵에서는 Shift+드래그로도 돌릴 수 있습니다.`;
        if (gate[key]) deg.value = Number((wrap(gate[key].theta || 0) * 180 / Math.PI).toFixed(1));
        deg.addEventListener('input', () => {
          if (!gate[key]) return;
          const v = deg.value.trim();
          if (v === '' || !Number.isFinite(Number(v))) { gate[key].manual = false; aim(gate); }
          else { gate[key].theta = wrap(Number(v) * Math.PI / 180); gate[key].manual = true; }
          draw();
        });
        row.append(' X ', xy[0], ' Y ', xy[1], ' 방향 ', deg, '° ',
          button(picking ? '찍기 취소' : `${title} 맵에서 찍기`, () => togglePlacing({gate: index, key})));
      }
      const queueBox = el('div');
      queueBox.className = 'queue-list';
      queueBox.append(el('span', `대기열 ${gate.queue.length ? gate.queue.length + '자리 (입구 node 뒤)' : '없음'}`));
      gate.queue.forEach((q, k) => {
        const item = el('div', `줄 ${k + 2}: X `);
        const qxy = ['x', 'y'].map(axis => {
          const input = el('input');
          input.type = 'number'; input.step = 'any'; input.style.width = '6.5em'; input.value = Number(q[axis].toFixed(3));
          return input;
        });
        const applyQ = () => {
          const x = Number(qxy[0].value), y = Number(qxy[1].value);
          if (qxy.some(i => i.value === '') || !Number.isFinite(x) || !Number.isFinite(y) || !inBounds({x, y})) return;
          if (anchors?.gates[index]) anchors.gates[index].queue[k] = null;
          gate.queue[k] = {...gate.queue[k], x, y}; draw();
        };
        qxy.forEach(i => i.addEventListener('input', applyQ));
        const qdeg = el('input');
        qdeg.type = 'number'; qdeg.step = 'any'; qdeg.style.width = '5em'; qdeg.placeholder = '자동';
        qdeg.title = '방향(°). 비우면 앞 자리를 바라봅니다. 맵에서는 Shift+드래그로도 돌릴 수 있습니다.';
        if (q.manual) qdeg.value = Number((wrap(q.theta || 0) * 180 / Math.PI).toFixed(1));
        qdeg.addEventListener('input', () => {
          const v = qdeg.value.trim();
          if (v === '' || !Number.isFinite(Number(v))) q.manual = false;
          else { q.theta = wrap(Number(v) * Math.PI / 180); q.manual = true; }
          draw();
        });
        item.append(qxy[0], ' Y ', qxy[1], ' 방향 ', qdeg, '° ');
        item.append(button('삭제', () => { gate.queue.splice(k, 1); anchors?.gates[index]?.queue.splice(k, 1); renderGates(); draw(); }));
        queueBox.append(item);
      });
      const queuing = placing?.gate === index && placing.key === 'queue';
      queueBox.append(button(queuing ? '찍기 끝' : '대기열 자리 찍기', () => {
        if (!gate.wait) { notify('입구 node 를 먼저 지정하세요.'); return; }
        togglePlacing({gate: index, key: 'queue'});
      }));
      row.append(queueBox);
      row.append(button('입구·출구 삭제', () => { gates.splice(index,1); anchors?.gates.splice(index,1); placing = null; renderGates(); draw(); }));
      box.append(row);
    });
  }
  function renderDoorQueues() {
    const box = $('#doorQueueRows'); box.replaceChildren();
    for (const side of ['a', 'b']) {
      const row = el('div');
      row.className = 'queue-list';
      const label = side.toUpperCase();
      row.append(el('span', `${label} 쪽 대기열 ${doorQueues[side].length ? doorQueues[side].length + '자리' : '없음'}`));
      doorQueues[side].forEach((q, k) => {
        const item = el('div', `${label} 줄 ${k + 2}: (${q.x.toFixed(2)}, ${q.y.toFixed(2)}) `);
        const angle = el('input');
        angle.type = 'number'; angle.step = '1'; angle.placeholder = '자동'; angle.title = '방향(°). 비우면 앞 자리를 바라봅니다. 맵에서는 Shift+드래그로도 돌릴 수 있습니다.';
        angle.style.width = '5em';
        if (typeof q.theta === 'number') angle.value = Number((q.theta * 180 / Math.PI).toFixed(1));
        angle.addEventListener('input', () => {
          const v = angle.value.trim();
          if (v === '' || !Number.isFinite(Number(v))) delete doorQueues[side][k].theta;
          else doorQueues[side][k].theta = wrap(Number(v) * Math.PI / 180);
          draw();
        });
        item.append(' 방향 ', angle, '° ');
        item.append(button('삭제', () => { doorQueues[side].splice(k, 1); anchors?.doorQueues[side].splice(k, 1); renderDoorQueues(); draw(); }));
        row.append(item);
      });
      row.append(button(placing?.door === side ? '찍기 끝' : `${label} 쪽 대기열 자리 찍기`, () => togglePlacing({door: side})));
      box.append(row);
    }
  }
  on(window, 'keydown', e => {
    if (e.key === 'Escape' && active && placing) { placing = null; renderGates(); renderDoorQueues(); sync(); }
  });
  doorKeys.forEach(k => field(k).addEventListener('input', () => {
    if (anchors) anchors.door = null;   // 직접 고친 문 node 는 더 이상 따라 움직이지 않는다
    if (!doorTouched) {   // 처음 고치는 순간 현재 기본값을 그대로 붙잡아 두고 이 칸만 바꾼다
      const n = defaultDoorNodes();
      doorNodes = n && {a: {...n.a}, b: {...n.b}};
      doorTouched = true;
    }
    draw();
  }));
  $('#addTrafficGate').onclick = () => {
    gates.push(newGate());
    anchors?.gates.push(null); renderGates(); draw();
  };
  field('type').addEventListener('change',()=>{
    if (oneway()) {   // 진입 방향을 하나로 맞춘다
      if (!gates.length) gates.push(newGate());
      gates.length = 1; renderGates();
    } else if (field('type').value === 'occupancy' && !gates.length && rect) {   // 노드 있는 점유구역으로 바꾸면 기본 진입 방향을 하나 놓는다
      gates.push(newGate()); anchors?.gates.push(null); renderGates();
    }
    sync(); draw();
  });
  $('#pickupStepZone').onclick = () => setStep('zone');
  $('#pickupStepNode').onclick = () => setStep('node');
  $('#pickupStepReturn').onclick = () => setStep('return');
  form.addEventListener('submit',e=>{
    e.preventDefault();
    run(async()=>{
      if (!rect || busy) return;
      const dimensions=Object.fromEntries(dimensionKeys.map(k=>[k,Number(field(k).value)]));
      if(dimensionKeys.some(k=>field(k).value===''||!Number.isFinite(dimensions[k])) || !geometry.fits(dimensions,bounds()))
        throw new Error('회전한 구역의 모든 꼭짓점이 맵 안에 있어야 합니다.');
      const name = field('name').value.trim();
      if (!name) throw new Error(pickup ? '픽업스테이션 이름을 입력하세요.' : '구역 이름을 입력하세요.');
      let url, method, data, done;
      if (pickup) {
        if (!node) throw new Error('픽업 지점을 지정하세요.');
        if (!ret) throw new Error('반납 지점을 지정하세요.');
        data = {base_version: baseVersion, zone: dimensions,
                node: {x: node.x, y: node.y, theta: wrap(node.theta)},
                return_node: {x: ret.x, y: ret.y, theta: wrap(ret.theta)}};
        if (!zoneId) data.name = name;
        url = `${mapURL()}/pickup-stations${zoneId ? '/' + enc(zoneId) : ''}`;
        done = '픽업스테이션을 저장했습니다.';
      } else {
        data={base_version:baseVersion,name,type:occupancy()?'occupancy':field('type').value,...dimensions};
        if (oneway() && gates.length !== 1) throw new Error('일방통행 통로는 진입 방향이 하나여야 합니다.');
        if (data.type === 'slow') {
            data.speed_limit = Number(field('speedLimit').value);
            if (!(data.speed_limit > 0)) throw new Error('감속 구역의 최고 속도를 입력하세요.');
        }
        if (twoPoint()) {
          const v = doorKeys.map(k => Number(field(k).value));
          if (doorKeys.some(k => field(k).value === '') || v.some(n => !Number.isFinite(n)))
            throw new Error('진입점 A·B 의 좌표를 모두 입력하세요.');
          const [a, b] = [{x: v[0], y: v[1]}, {x: v[2], y: v[3]}];
          if (samePoint(a, b)) throw new Error('진입점 A·B 는 서로 다른 위치여야 합니다.');
          if (autodoor()) {
            data.type = 'autodoor';
            const id = field('doorId').value.trim();
            if (id) data.door_id = id;
            if (doorTouched) data.door_nodes = [a, b];
            if (doorQueues.a.length || doorQueues.b.length)
              data.door_queues = [doorQueues.a.map(queueCopy), doorQueues.b.map(queueCopy)];
          } else {
            // 자동문과 같은 양방향 gate 를 저장하되 door 필드는 넣지 않는다.
            data.type = 'occupancy';
            const queue = (side, head) => {
              let ahead = head;
              return doorQueues[side].map(q => {
                const theta = typeof q.theta === 'number' ? q.theta : Math.atan2(ahead.y - q.y, ahead.x - q.x);
                ahead = q;
                return {x: q.x, y: q.y, theta: wrap(theta)};
              });
            };
            const ab = Math.atan2(b.y - a.y, b.x - a.x), ba = Math.atan2(a.y - b.y, a.x - b.x);
            data.gates = [
              {gate_id: 'a2b', wait: {...a, theta: ab}, exit: {...b, theta: ab}, queue: queue('a', a)},
              {gate_id: 'b2a', wait: {...b, theta: ba}, exit: {...a, theta: ba}, queue: queue('b', b)},
            ];
          }
        } else if (occupancy()) {
          if (!gates.length || gates.some(g => !g.wait || !g.exit)) throw new Error('입구 node와 출구 node를 지정하세요.');
          data.gates = gates.map(g => ({gate_id: g.gate_id, wait: plain(g.wait), exit: plain(g.exit),
                                        queue: queuePoses(g.queue, g.wait)}));
        }
        url=`${mapURL()}/zones${zoneId?'/'+enc(zoneId):''}`;
        done = '구역을 저장하고 새 맵을 적용했습니다.';
      }
      method = zoneId ? 'PUT' : 'POST';
      const camera={tx:view.tx,ty:view.ty,scale:view.scale};
      busy=true; sync();
      try {
        const result = await request(url,method,data);
        cancel(); await refreshSite(); Object.assign(view,camera); draw();
        notify(done);
        if (result.warnings?.length) {
          console.info('맵 편집 경고', result.warnings);
          const gap = result.warnings.find(w => w.includes('간격') || w.includes('떨어뜨'));
          if (gap) notify(`${done} 주의: ${gap}`);
        }
      } finally {busy=false; if(active)sync();}
    });
  });
  $('#addZone').onclick=()=>{ $('#addObjectMenu').open=false; start(); };
  $('#addPickupStation').onclick=()=>{ $('#addObjectMenu').open=false; start(null, null, true); };
  $('#cancelZone').onclick=()=>{if(canLeave())run(()=>refreshSite());};
  on(window, 'beforeunload',e=>{if(active){e.preventDefault();e.returnValue='';}});
  return {get active(){return active;},get editingId(){return active?zoneId:null;},cancel,canLeave,copy,draw:drawEditor,actions,deleteStation,pointerDown,pointerMove,pointerUp,pointerCancel};
}
