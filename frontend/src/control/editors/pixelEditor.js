// static/pixel-editor.js 에서 옮김. 맵 픽셀 편집 (마크업은 markup/pixels.html).
import { app, notify, run } from '../store.js'
import { request, mapURL, enc, fmsAuth } from '../api.js'
import { mapName } from '../labels.js'
import { refreshSite } from '../live.js'

const $ = (s) => document.querySelector(s)
// 맵 픽셀 편집. 원본 항법 이미지에 흰색/검은색 사각형을 픽셀 칸 단위로 칠한다.
// 저장하기 전의 사각형은 브라우저에만 있고, 저장하면 서버가 새 맵 버전을 굽고 로봇에 전달한다.
export function createPixelEditor({ on, observe }) {
  const canvas = $('#pixelCanvas'), ctx = canvas.getContext('2d');
  const inputs = ['pixelX', 'pixelY', 'pixelW', 'pixelH'].map(id => $('#' + id));
  const colors = {black: '#000', white: '#fff'};
  const s = {key: null, image: null, meta: null, zones: [], base: null, version: null, rects: [], tool: 'black',
             scale: 1, tx: 0, ty: 0, w: 0, h: 0, gesture: null, busy: false, token: 0, url: null};
  const dirty = () => s.rects.length > 0;

  function canLeave() {
    if (s.busy) { notify('맵 저장이 끝날 때까지 기다려 주세요.'); return false; }
    if (!dirty()) return true;
    if (!confirm('저장하지 않은 픽셀 편집을 버릴까요?')) return false;
    s.rects = []; repaintBase(); refresh();
    return true;
  }
  function clear(message) {
    ++s.token;
    Object.assign(s, {key: null, image: null, meta: null, base: null, version: null, rects: [], gesture: null, zones: []});
    $('#pixelInfo').textContent = message;
    refresh();
  }
  // 화면이 보일 때 선택한 맵의 활성 버전을 따라간다. 편집 중이면 바꾸지 않는다 (저장 때 서버가 버전 충돌을 알린다).
  function sync() {
    if (s.busy || !$('#pixelStage')) return;
    const map = app.detail?.maps.find(m => m.map_id === app.map);
    if (!map?.active_version) { if (!dirty()) clear('활성 맵이 있는 현장과 맵을 선택하세요.'); return; }
    const key = `${app.site}/${app.map}/${map.active_version}`;
    if (key !== s.key && !dirty()) run(() => load(key, map.active_version));
  }
  async function load(key, version) {
    const sameMap = s.key?.startsWith(`${app.site}/${app.map}/`);
    clear('맵을 불러오는 중…');
    s.key = key;
    const token = s.token, base = mapURL(), query = `version=${enc(version)}`;
    const headers = fmsAuth.get() ? {Authorization: `Bearer ${fmsAuth.get()}`} : {};
    try {
      const [meta, annotations, response] = await Promise.all([
        request(`${base}/files/fms_map.json?${query}`), request(`${base}/files/annotations.json?${query}`),
        fetch(`${base}/pixels/image?${query}`, {headers})]);
      if (!response.ok) throw new Error((await response.json()).detail || '원본 맵 이미지를 불러오지 못했습니다.');
      const name = response.headers.get('X-Image-Name') || '';
      const url = URL.createObjectURL(await response.blob()), image = new Image();
      await new Promise((resolve, reject) => {
        image.onload = resolve; image.onerror = () => reject(new Error('맵 이미지를 열지 못했습니다.')); image.src = url;
      });
      URL.revokeObjectURL(url);
      if (token !== s.token) return;
      s.image = image; s.meta = meta; s.version = version;
      s.zones = annotations.zones.filter(z => z.type === 'prohibit');
      s.base = document.createElement('canvas');
      s.base.width = image.width; s.base.height = image.height;
      repaintBase();
      $('#pixelInfo').textContent = `${mapName(app.map)} · ${name} · ${image.width}×${image.height} px · ${meta.resolution} m/px · 버전 ${version}`;
      if (!sameMap) fit(); else draw();
      refresh();
    } catch (e) {
      if (token !== s.token) return;
      $('#pixelInfo').textContent = e.message;
      throw e;
    }
  }
  const paint = (target, r) => { target.fillStyle = colors[r.color]; target.fillRect(r.x, r.y, r.width, r.height); };
  function repaintBase() {
    if (!s.base) return;
    const g = s.base.getContext('2d');
    g.drawImage(s.image, 0, 0);
    s.rects.forEach(r => paint(g, r));
  }
  function refresh() {
    const ready = !!s.image && !s.busy, last = s.rects.at(-1);
    $('#pixelUndo').disabled = $('#pixelReset').disabled = $('#pixelApply').disabled = !ready || !last;
    $('#pixelSave').disabled = !ready || !last;
    $('#pixelAdd').disabled = !ready;
    $('#pixelSave').textContent = last ? `맵 업데이트 (${s.rects.length})` : '맵 업데이트';
    draw();
  }
  function showRect(r) { [r.x, r.y, r.width, r.height].forEach((v, i) => { inputs[i].value = v; }); }
  function typedRect(color) {
    const [x, y, width, height] = inputs.map(i => i.value === '' ? NaN : Number(i.value));
    if (![x, y, width, height].every(Number.isInteger) || x < 0 || y < 0 || width < 1 || height < 1
        || x + width > s.image.width || y + height > s.image.height)
      throw new Error('맵 안의 정수 픽셀 좌표와 크기를 입력하세요.');
    return {x, y, width, height, color};
  }
  function resize() {
    const stage = $('#pixelStage');
    if (!stage) return;   // 화면을 떠난 직후(정리 전) 크기 감시가 한 번 더 불릴 수 있다
    const box = stage.getBoundingClientRect();
    if (!box.width || !box.height) return;
    s.w = box.width; s.h = box.height;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(s.w * dpr); canvas.height = Math.round(s.h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draw();
  }
  function fit() {
    if (!s.image || !s.w) return;
    s.scale = Math.min((s.w - 20) / s.image.width, (s.h - 20) / s.image.height);
    s.tx = (s.w - s.image.width * s.scale) / 2; s.ty = (s.h - s.image.height * s.scale) / 2;
    draw();
  }
  function zoom(factor, x = s.w / 2, y = s.h / 2) {
    if (!s.image) return;
    const next = Math.max(.05, Math.min(80, s.scale * factor)), ratio = next / s.scale;
    s.tx = x - (x - s.tx) * ratio; s.ty = y - (y - s.ty) * ratio; s.scale = next;
    draw();
  }
  function draw() {
    ctx.clearRect(0, 0, s.w, s.h);
    if (!s.image) return;
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(s.base, s.tx, s.ty, s.image.width * s.scale, s.image.height * s.scale);
    const screen = (x, y) => [s.tx + x * s.scale, s.ty + y * s.scale];
    // 주행금지구역은 원본 위에 덧씌워 굽는다. 그 아래를 칠해도 로봇용 맵에서는 막힌 채다.
    const m = s.meta;
    ctx.fillStyle = '#e5798240'; ctx.strokeStyle = '#e57982'; ctx.lineWidth = 1;
    for (const z of s.zones) {
      ctx.beginPath();
      z.polygon.forEach((p, i) => ctx[i ? 'lineTo' : 'moveTo'](
        ...screen((p.x - m.origin_x) / m.resolution, (p.y - m.origin_y) / m.resolution)));
      ctx.closePath(); ctx.fill(); ctx.stroke();
    }
    if (s.scale >= 8) {   // 확대하면 픽셀 격자를 그린다
      const x0 = Math.max(0, Math.floor(-s.tx / s.scale)), x1 = Math.min(s.image.width, Math.ceil((s.w - s.tx) / s.scale));
      const y0 = Math.max(0, Math.floor(-s.ty / s.scale)), y1 = Math.min(s.image.height, Math.ceil((s.h - s.ty) / s.scale));
      ctx.beginPath(); ctx.strokeStyle = '#5f8fb066';
      for (let x = x0; x <= x1; x++) { ctx.moveTo(...screen(x, y0)); ctx.lineTo(...screen(x, y1)); }
      for (let y = y0; y <= y1; y++) { ctx.moveTo(...screen(x0, y)); ctx.lineTo(...screen(x1, y)); }
      ctx.stroke();
    }
    ctx.lineWidth = 1.5;
    s.rects.forEach((r, i) => {
      ctx.strokeStyle = i === s.rects.length - 1 ? '#ff9f0a' : '#0a84ff';
      ctx.strokeRect(...screen(r.x, r.y), r.width * s.scale, r.height * s.scale);
    });
    const g = s.gesture;
    if (g?.rect) {
      ctx.globalAlpha = .7; ctx.fillStyle = colors[g.rect.color];
      ctx.fillRect(...screen(g.rect.x, g.rect.y), g.rect.width * s.scale, g.rect.height * s.scale);
      ctx.globalAlpha = 1; ctx.strokeStyle = '#ff9f0a';
      ctx.strokeRect(...screen(g.rect.x, g.rect.y), g.rect.width * s.scale, g.rect.height * s.scale);
    }
  }
  const local = e => { const r = canvas.getBoundingClientRect(); return {x: e.clientX - r.left, y: e.clientY - r.top}; };
  // 화면 좌표가 놓인 픽셀 칸 (맵 안으로 자른다)
  const cell = p => ({
    x: Math.max(0, Math.min(s.image.width - 1, Math.floor((p.x - s.tx) / s.scale))),
    y: Math.max(0, Math.min(s.image.height - 1, Math.floor((p.y - s.ty) / s.scale))),
  });
  function span(a, b, color) {
    return {x: Math.min(a.x, b.x), y: Math.min(a.y, b.y),
            width: Math.abs(a.x - b.x) + 1, height: Math.abs(a.y - b.y) + 1, color};
  }
  canvas.onpointerdown = e => {
    if (!s.image || s.busy || s.gesture) return;
    const p = local(e);
    if (e.button !== 0 || s.tool === 'pan') s.gesture = {pan: true, x: p.x, y: p.y, tx: s.tx, ty: s.ty};
    else {
      const inside = p.x >= s.tx && p.y >= s.ty && p.x < s.tx + s.image.width * s.scale && p.y < s.ty + s.image.height * s.scale;
      if (!inside) return;
      const from = cell(p);
      s.gesture = {from, rect: span(from, from, s.tool)};
      showRect(s.gesture.rect);
    }
    canvas.setPointerCapture(e.pointerId);
    draw();
  };
  canvas.onpointermove = e => {
    if (!s.image) return;
    const p = local(e), c = cell(p), m = s.meta;
    $('#pixelCursor').textContent = `픽셀 (${c.x}, ${c.y}) · X ${(m.origin_x + (c.x + .5) * m.resolution).toFixed(3)} m, Y ${(m.origin_y + (c.y + .5) * m.resolution).toFixed(3)} m`;
    const g = s.gesture;
    if (!g) return;
    if (g.pan) { s.tx = g.tx + p.x - g.x; s.ty = g.ty + p.y - g.y; }
    else {
      g.rect = span(g.from, c, g.rect.color);
      showRect(g.rect);
      $('#pixelCursor').textContent += ` · ${g.rect.width}×${g.rect.height} px (${(g.rect.width * m.resolution).toFixed(3)}×${(g.rect.height * m.resolution).toFixed(3)} m)`;
    }
    draw();
  };
  canvas.onpointerup = () => {
    const g = s.gesture; s.gesture = null;
    if (g?.rect) { s.rects.push(g.rect); paint(s.base.getContext('2d'), g.rect); }
    refresh();
  };
  canvas.onpointercancel = () => { s.gesture = null; draw(); };
  canvas.oncontextmenu = e => e.preventDefault();
  canvas.addEventListener('wheel', e => { e.preventDefault(); const p = local(e); zoom(Math.exp(-e.deltaY * .0015), p.x, p.y); }, {passive: false});
  function setTool(tool) {
    s.tool = tool;
    for (const b of document.querySelectorAll('[data-pixel-tool]')) b.classList.toggle('active', b.dataset.pixelTool === tool);
    canvas.style.cursor = tool === 'pan' ? 'grab' : 'crosshair';
  }
  function undo() { if (s.busy || !dirty()) return; s.rects.pop(); repaintBase(); if (dirty()) showRect(s.rects.at(-1)); refresh(); sync(); }
  for (const b of document.querySelectorAll('[data-pixel-tool]')) b.onclick = () => setTool(b.dataset.pixelTool);
  canvas.onkeydown = e => {
    const key = e.key.toLowerCase();
    if ((e.metaKey || e.ctrlKey) && key === 'z') { e.preventDefault(); undo(); }
    else if (e.metaKey || e.ctrlKey) return;
    else if (key === 'b') setTool('black');
    else if (key === 'w') setTool('white');
    else if (key === 'v') setTool('pan');
    else if (key === '+' || key === '=') zoom(1.5);
    else if (key === '-') zoom(1 / 1.5);
    else if (key === '0') fit();
  };
  $('#pixelZoomIn').onclick = () => zoom(1.5);
  $('#pixelZoomOut').onclick = () => zoom(1 / 1.5);
  $('#pixelFit').onclick = fit;
  $('#pixelUndo').onclick = undo;
  $('#pixelReset').onclick = () => { if (canLeave()) sync(); };
  const color = () => s.tool === 'pan' ? s.rects.at(-1)?.color || 'black' : s.tool;
  $('#pixelAdd').onclick = () => run(async () => {
    const r = typedRect(color()); s.rects.push(r); repaintBase(); refresh();
  });
  $('#pixelApply').onclick = () => run(async () => {
    s.rects[s.rects.length - 1] = typedRect(s.rects.at(-1).color); repaintBase(); refresh();
  });
  $('#pixelSave').onclick = () => run(async () => {
    if (s.busy || !dirty()) return;
    if (!confirm(`사각형 ${s.rects.length}개를 칠한 새 맵 버전을 활성화하고 로봇에 전달할까요?`)) return;
    s.busy = true; refresh();
    try {
      const result = await request(`${mapURL()}/pixels`, 'POST', {base_version: s.version, rects: s.rects});
      s.rects = [];
      notify(result.blocked_points.length
        ? `맵을 업데이트했습니다. 주의: 주행 불가 칸에 놓인 지점 — ${result.blocked_points.join(', ')}`
        : '맵을 업데이트했습니다.', result.blocked_points.length > 0);
    } finally { s.busy = false; refresh(); }
    await refreshSite();
  });
  observe($('#pixelStage'), () => { const first = !s.w; resize(); if (first) fit(); });
  on(window, 'beforeunload', e => { if (dirty()) { e.preventDefault(); e.returnValue = ''; } });
  setTool('black');
  resize(); sync();
  return {canLeave, sync};
}
