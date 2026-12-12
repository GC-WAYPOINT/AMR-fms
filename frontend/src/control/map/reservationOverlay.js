// static/reservation-overlay.js 에서 옮김.
// FR-U-05 예약 현황 오버레이 (SC-U02, API-040·075): 표시 항목 [예약 현황]을 켜면 로드맵 노드·엣지를 그리고,
// 자원마다 점유(허가된) 로봇은 실선, 앞으로 예약된 시간창은 점선으로 겹쳐 그린다. 이름 표시가 켜져 있으면
// 로봇마다 허가 끝과 다음 예약(진입까지 n초)에 이름을 붙인다. 로드맵이 없는 맵은 그릴 것이 없어 안내만 한다 (점유 존 예약은 구역 색으로 이미 보인다).
  import { app } from '../store.js'
import { request, mapURL } from '../api.js'
import { view, ctx, point, text, draw } from './view.js'

  let key = '', graph = null, graphKey = '', items = [], mode = '', busy = false, fetchedAt = 0;
  const palette = ['#5ec8f0', '#f0a35e', '#a3c46b', '#c49aee', '#e57982', '#e2bd79', '#59c8be', '#77a9e4'];
  const colorOf = robot => palette[[...robot].reduce((a, c) => a + c.charCodeAt(0), 0) % palette.length];

export async function refresh() {
    if (busy || !view.layers.reservations || !app.site || !app.map) return;
    busy = true;
    try {
      const base = mapURL();
      if (base !== key) { key = base; graph = null; graphKey = ''; items = []; }
      if (graphKey !== `${base}@${view.version}`) {
        graphKey = `${base}@${view.version}`;
        try { graph = await request(`${base}/roadmap`); } catch { graph = null; }
      }
      const r = await request(`${base}/traffic/reservations?horizon_s=60`);
      if (key !== base) return;
      items = r.items || []; mode = r.traffic_control; fetchedAt = Date.now() / 1000;
      draw();
    } finally { busy = false; }
  }

  function geometry(resource, kind) {
    if (!graph) return null;
    if (kind === 'NODE') {
      const n = graph.nodes.find(x => x.node_id === resource);
      return n ? [n] : null;
    }
    const e = graph.edges.find(x => x.edge_id === resource);
    if (!e) return null;
    const a = graph.nodes.find(x => x.node_id === e.from_node), b = graph.nodes.find(x => x.node_id === e.to_node);
    return a && b ? [a, b] : null;
  }

export function paint() {
    if (!view.layers.reservations || !graph || !view.meta) return;
    ctx.save();
    // 로드맵 바탕: 엣지(단일 점유 통로는 굵게), 노드
    ctx.strokeStyle = '#8fa3bb66'; ctx.fillStyle = '#8fa3bb';
    for (const e of graph.edges) {
      const g = geometry(e.edge_id, 'EDGE'); if (!g) continue;
      const [a, b] = g.map(point);
      ctx.lineWidth = e.single_occupancy ? 3 : 1.2;
      ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
    }
    for (const n of graph.nodes) { const p = point(n); ctx.beginPath(); ctx.arc(p.x, p.y, Math.max(2.5, 1.5 * view.scale), 0, Math.PI * 2); ctx.fill(); }
    // 예약: 허가(실선 굵게) / 앞으로의 시간창(점선)
    const now = Date.now() / 1000, marks = {};
    for (const it of items) {
      const g = geometry(it.resource, it.kind); if (!g) continue;
      const pts = g.map(point), color = colorOf(it.robot_id);
      ctx.strokeStyle = color; ctx.fillStyle = color + '55';
      ctx.setLineDash(it.released ? [] : [6, 4]); ctx.lineWidth = it.released ? 5 : 2.5;
      if (pts.length === 2) { ctx.beginPath(); ctx.moveTo(pts[0].x, pts[0].y); ctx.lineTo(pts[1].x, pts[1].y); ctx.stroke(); }
      else { ctx.beginPath(); ctx.arc(pts[0].x, pts[0].y, it.released ? 8 : 6, 0, Math.PI * 2); ctx.fill(); ctx.stroke(); }
      // 이름은 로봇마다 두 곳만: 허가 끝(가장 늦게 들어갈 허가 자원), 다음 예약(가장 먼저 들어갈 미허가 자원)
      const mid = pts.length === 2 ? {x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2} : pts[0];
      const m = marks[it.robot_id] ||= {color};
      if (it.released && (!m.held || it.enter > m.held.enter)) m.held = {...it, mid};
      if (!it.released && (!m.next || it.enter < m.next.enter)) m.next = {...it, mid};
    }
    ctx.setLineDash([]);
    if (view.layers.labels) {
      for (const [robot, m] of Object.entries(marks)) {
        if (m.held) text(`${robot} 허가 끝${m.held.overdue ? ' · 지연' : ''}`, m.held.mid.x + 6, m.held.mid.y - 6, m.color);
        if (m.next) {
          const until = Math.round(m.next.enter - now);
          text(`${robot} 다음 예약 ${until > 0 ? `${until}s 뒤` : '대기 중'}`, m.next.mid.x + 6, m.next.mid.y + 14, m.color);
        }
      }
    }
    ctx.restore();
  }

export function status() {
    if (!view.layers.reservations) return '';
    if (!graph) return '이 맵에는 저장된 로드맵이 없습니다 (예약 오버레이는 로드맵 맵에서만).';
    const held = items.filter(i => i.released).length;
    return `로드맵 노드 ${graph.nodes.length} · 엣지 ${graph.edges.length} · 교통 ${mode} · 허가 ${held} · 예약 ${items.length - held}`;
  }

