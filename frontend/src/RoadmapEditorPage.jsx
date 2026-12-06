import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { request } from './api.js'
import { SitePicker, useSite } from './site.jsx'
import './UsersPage.css'
import './AdminTools.css'
import './OpsPages.css'

// 로드맵 그래프 보정 (SC-A06, FR-A-08 · API-040·042): 자동 생성 초안을 손으로 고친다.
// 노드 추가·삭제·이동, 엣지 추가·삭제, 방향(양방향·단방향·뒤집기)·단일 점유·폭·제한 속도 편집,
// 저장 전 연결성·기하·목적지 매핑 검사(/validate). 저장은 PUT (서버가 같은 규칙으로 다시 검사).
const TOOLS = {
  select: { label: '선택·이동', hint: '노드를 끌어 옮깁니다. 빈 곳을 끌면 화면 이동, 휠로 확대.' },
  node: { label: '노드 추가', hint: '빈 곳을 누르면 노드를 놓습니다.' },
  edge: { label: '엣지 추가', hint: '노드 두 개를 차례로 누르면 잇습니다.' },
}
const NODE_TYPES = ['PASS', 'JUNCTION', 'ENTRY', 'WORK', 'CHARGER', 'PARKING']

const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y)
const round = (v, n = 3) => Math.round(v * 10 ** n) / 10 ** n
// 엣지 길이는 직선 거리 이상이어야 한다 (서버 검사). 반올림으로 짧아지지 않게 올림한다.
const lengthOf = (a, b) => Math.max(Math.ceil(dist(a, b) * 1000 + 1e-6) / 1000, 0.001)

function nextId(prefix, taken) {
  let i = 1
  while (taken.has(`${prefix}${i}`)) i += 1
  return `${prefix}${i}`
}

function RoadmapEditorPage() {
  const { sites, site, setSite, error: siteError } = useSite()
  const [maps, setMaps] = useState([])
  const [mapId, setMapId] = useState('')
  const [meta, setMeta] = useState(null)
  const [graph, setGraph] = useState(null)
  const [saved, setSaved] = useState('')
  const [tool, setTool] = useState('select')
  const [sel, setSel] = useState(null)          // {kind:'node'|'edge', id}
  const [edgeStart, setEdgeStart] = useState(null)
  const [check, setCheck] = useState(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [view, setView] = useState({ x: 0, y: 0, w: 100, h: 100 })
  const [robotWidth, setRobotWidth] = useState(0.5)
  const svgRef = useRef(null)
  const drag = useRef(null)
  const map = maps.find((m) => m.map_id === mapId)
  const token = sessionStorage.getItem('fms.accessToken') || ''
  const dirty = graph && JSON.stringify(graph) !== saved

  useEffect(() => {
    if (!site) return
    request(`/sites/${encodeURIComponent(site)}`).then((d) => {
      const list = d.maps.filter((m) => m.active_version)
      setMaps(list)
      setMapId((cur) => (list.some((m) => m.map_id === cur) ? cur : list[0]?.map_id || ''))
    }).catch((err) => setError(err.message))
  }, [site])

  const base = site && mapId ? `/sites/${encodeURIComponent(site)}/maps/${encodeURIComponent(mapId)}` : ''

  const load = useCallback(async () => {
    if (!base || !map) return
    setError(''); setNotice(''); setCheck(null); setSel(null); setEdgeStart(null)
    try {
      const m = await request(`${base}/files/fms_map.json?version=${encodeURIComponent(map.active_version)}`)
      setMeta(m)
      setView({ x: 0, y: 0, w: m.width_px, h: m.height_px })
      try {
        const g = await request(`${base}/roadmap`)
        setGraph(g); setSaved(JSON.stringify(g))
      } catch {
        setGraph(null); setSaved('')
      }
    } catch (err) {
      setError(err.message)
    }
  }, [base, map])

  useEffect(() => { load() }, [load])

  const px = useCallback((p) => ({ x: (p.x - meta.origin_x) / meta.resolution, y: (p.y - meta.origin_y) / meta.resolution }), [meta])
  const world = useCallback((p) => ({ x: round(p.x * meta.resolution + meta.origin_x), y: round(p.y * meta.resolution + meta.origin_y) }), [meta])
  const nodes = useMemo(() => Object.fromEntries((graph?.nodes || []).map((n) => [n.node_id, n])), [graph])
  const locNodes = useMemo(() => new Set(Object.values(graph?.locations || {})), [graph])
  const badNodes = useMemo(() => new Set((check?.issues || []).flatMap((i) => [i.node_id, ...(i.nodes || [])]).filter(Boolean)), [check])
  const badEdges = useMemo(() => new Set((check?.issues || []).map((i) => i.edge_id).filter(Boolean)), [check])

  function svgPoint(event) {
    const svg = svgRef.current
    const pt = svg.createSVGPoint()
    pt.x = event.clientX; pt.y = event.clientY
    return pt.matrixTransform(svg.getScreenCTM().inverse())
  }

  function update(fn) {
    setGraph((g) => {
      const next = structuredClone(g)
      fn(next)
      return next
    })
    setCheck(null)
  }

  // 노드를 옮기면 이어진 엣지 길이를 새 직선 거리 이상으로 맞춘다 (서버 규칙: 길이 ≥ 직선 거리)
  function fixLengths(g, nodeId) {
    const at = Object.fromEntries(g.nodes.map((n) => [n.node_id, n]))
    for (const e of g.edges) {
      if (e.from_node === nodeId || e.to_node === nodeId) {
        e.length = lengthOf(at[e.from_node], at[e.to_node])
      }
    }
  }

  function onBackgroundDown(event) {
    if (event.button !== 0) return
    const p = svgPoint(event)
    if (tool === 'node') {
      const w = world(p)
      update((g) => {
        const id = nextId('m-n', new Set(g.nodes.map((n) => n.node_id)))
        g.nodes.push({ node_id: id, x: w.x, y: w.y, node_type: 'PASS', is_dead_end: false, capacity: 1, source: 'MANUAL' })
        setSel({ kind: 'node', id })
      })
      return
    }
    setSel(null)
    setEdgeStart(null)
    drag.current = { kind: 'pan', cx: event.clientX, cy: event.clientY, view }
  }

  function onNodeDown(event, node) {
    event.stopPropagation()
    if (event.button !== 0) return
    if (tool === 'edge') {
      if (!edgeStart) { setEdgeStart(node.node_id); setSel({ kind: 'node', id: node.node_id }); return }
      if (edgeStart === node.node_id) { setEdgeStart(null); return }
      const a = nodes[edgeStart]
      if (graph.edges.some((e) => (e.from_node === a.node_id && e.to_node === node.node_id) || (e.to_node === a.node_id && e.from_node === node.node_id))) {
        setError('이미 이어진 두 노드입니다.'); setEdgeStart(null); return
      }
      update((g) => {
        const id = nextId('m-e', new Set(g.edges.map((e) => e.edge_id)))
        g.edges.push({ edge_id: id, from_node: a.node_id, to_node: node.node_id, length: lengthOf(a, node),
          width: g.robot_width * 2, direction: 'BIDIRECTIONAL', single_occupancy: false, speed_limit: null, source: 'MANUAL' })
        setSel({ kind: 'edge', id })
      })
      setEdgeStart(null)
      return
    }
    setSel({ kind: 'node', id: node.node_id })
    if (tool === 'select') {
      if (locNodes.has(node.node_id)) return   // 목적지 노드는 목적지 좌표에 묶여 옮기지 않는다
      drag.current = { kind: 'node', id: node.node_id }
    }
  }

  function onMove(event) {
    const d = drag.current
    if (!d) return
    if (d.kind === 'pan') {
      const rect = svgRef.current.getBoundingClientRect()
      const k = Math.max(d.view.w / rect.width, d.view.h / rect.height)   // preserveAspectRatio meet
      setView({ ...d.view, x: d.view.x - (event.clientX - d.cx) * k, y: d.view.y - (event.clientY - d.cy) * k })
    } else {
      const w = world(svgPoint(event))
      setGraph((g) => {
        const next = structuredClone(g)
        const n = next.nodes.find((x) => x.node_id === d.id)
        n.x = w.x; n.y = w.y; n.source = 'MANUAL'
        fixLengths(next, d.id)
        return next
      })
      setCheck(null)
    }
  }

  function onWheel(event) {
    event.preventDefault()
    const p = svgPoint(event)
    const k = event.deltaY > 0 ? 1.15 : 1 / 1.15
    setView((v) => ({ x: p.x - (p.x - v.x) * k, y: p.y - (p.y - v.y) * k, w: v.w * k, h: v.h * k }))
  }

  useEffect(() => {
    const svg = svgRef.current
    if (!svg) return undefined
    svg.addEventListener('wheel', onWheel, { passive: false })
    return () => svg.removeEventListener('wheel', onWheel)
  })

  function removeSelected() {
    if (!sel) return
    if (sel.kind === 'node') {
      if (locNodes.has(sel.id)) { setError('목적지에 연결된 노드는 지울 수 없습니다. 목적지를 먼저 옮기거나 지우세요.'); return }
      update((g) => {
        g.nodes = g.nodes.filter((n) => n.node_id !== sel.id)
        g.edges = g.edges.filter((e) => e.from_node !== sel.id && e.to_node !== sel.id)
      })
    } else {
      update((g) => { g.edges = g.edges.filter((e) => e.edge_id !== sel.id) })
    }
    setSel(null)
  }

  useEffect(() => {
    const key = (e) => {
      if (['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName)) return
      if (e.key === 'Delete' || e.key === 'Backspace') removeSelected()
      if (e.key === 'Escape') { setSel(null); setEdgeStart(null) }
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  })

  function setEdge(field, value) {
    update((g) => {
      const e = g.edges.find((x) => x.edge_id === sel.id)
      e[field] = value
      e.source = 'MANUAL'
    })
  }

  function setNode(field, value) {
    update((g) => {
      const n = g.nodes.find((x) => x.node_id === sel.id)
      n[field] = value
      n.source = 'MANUAL'
    })
  }

  async function generate() {
    const width = Number(robotWidth)
    if (!Number.isFinite(width) || width <= 0) { setError('로봇 폭은 0보다 커야 합니다.'); return }
    if (graph && !window.confirm('지금 편집 중인 그래프를 새 초안으로 바꿀까요? (저장 전까지 서버에는 반영되지 않습니다)')) return
    try {
      const g = await request(`${base}/roadmap/generate`, { method: 'POST', body: JSON.stringify({ map_version: map.active_version, robot_width: width }) })
      setGraph(g); setCheck(null)
      setNotice(`초안을 만들었습니다: 노드 ${g.nodes.length} · 엣지 ${g.edges.length}. 저장 전까지 반영되지 않습니다.`)
    } catch (err) { setError(err.message) }
  }

  async function validate() {
    setError(''); setNotice('')
    try {
      const r = await request(`${base}/roadmap/validate`, { method: 'POST', body: JSON.stringify({ ...graph, map_version: map.active_version }) })
      setCheck(r)
      return r
    } catch (err) { setError(err.message); return null }
  }

  async function save() {
    const r = await validate()
    if (!r) return
    if (!r.ok) { setError(`검사에서 문제 ${r.issues.length}건이 나왔습니다. 고친 뒤 저장하세요.`); return }
    try {
      const out = await request(`${base}/roadmap`, { method: 'PUT', body: JSON.stringify({ ...graph, map_version: map.active_version }) })
      setSaved(JSON.stringify(graph))
      setNotice(`저장했습니다: 노드 ${out.nodes} · 엣지 ${out.edges} · 연결 요소 ${out.components}.`)
    } catch (err) { setError(err.message) }
  }

  const selNode = sel?.kind === 'node' ? nodes[sel.id] : null
  const selEdge = sel?.kind === 'edge' ? graph?.edges.find((e) => e.edge_id === sel.id) : null
  const nodeR = Math.max(view.w / 260, 1.5)

  return (
    <div className="users-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">ROADMAP · SC-A06</p>
          <h1>로드맵 편집</h1>
          <p>자동 생성 초안을 손으로 고칩니다. 진행 중 작업이 있는 맵은 저장이 막힙니다.</p>
        </div>
        <div className="heading-actions">
          <SitePicker sites={sites} site={site} setSite={setSite} />
          <label className="field site-picker">
            <span>맵</span>
            <select value={mapId} onChange={(e) => setMapId(e.target.value)}>
              {maps.map((m) => <option key={m.map_id} value={m.map_id}>{m.name || m.map_id}</option>)}
            </select>
          </label>
        </div>
      </div>
      {(error || siteError) && <p className="feedback error" role="alert">{error || siteError}</p>}
      {notice && <p className="feedback success" role="status">{notice}</p>}

      <section className="panel table-panel">
        <div className="section-heading table-heading">
          <div className="choice-row compact" role="toolbar" aria-label="편집 도구">
            {Object.entries(TOOLS).map(([k, t]) => (
              <button key={k} type="button" className={`button ${tool === k ? 'button-primary' : 'button-quiet'}`}
                onClick={() => { setTool(k); setEdgeStart(null) }}>{t.label}</button>
            ))}
            <button type="button" className="button button-quiet" onClick={removeSelected} disabled={!sel}>삭제</button>
          </div>
          <div className="heading-actions">
            <label className="inline-field" title="초안 생성 기준 로봇 폭 (m)">폭
              <input type="number" min="0.1" step="0.05" value={robotWidth} onChange={(e) => setRobotWidth(e.target.value)} />
            </label>
            <button type="button" className="button button-quiet" onClick={generate} disabled={!map}>초안 생성</button>
            <button type="button" className="button button-quiet" onClick={load} disabled={!dirty}>되돌리기</button>
            <button type="button" className="button button-secondary" onClick={validate} disabled={!graph}>연결성 검사</button>
            <button type="button" className="button button-primary" onClick={save} disabled={!graph || !dirty}>저장</button>
          </div>
        </div>
        <p className="hint">
          {TOOLS[tool].hint}{edgeStart ? ` 시작 노드 ${edgeStart} — 이을 노드를 누르세요.` : ''}
          {graph && ` · 노드 ${graph.nodes.length} · 엣지 ${graph.edges.length}${dirty ? ' · 저장 안 됨' : ''}`}
        </p>
        <div className="roadmap-layout">
          <div className="roadmap-stage">
            {!meta && <p className="hint">맵을 불러오는 중…</p>}
            {meta && !graph && <p className="hint">저장된 로드맵이 없습니다. [초안 생성]으로 시작하세요.</p>}
            {meta && (
              <svg ref={svgRef} className={`roadmap-svg tool-${tool}`} viewBox={`${view.x} ${view.y} ${view.w} ${view.h}`}
                onMouseDown={onBackgroundDown} onMouseMove={onMove} onMouseUp={() => { drag.current = null }}
                onMouseLeave={() => { drag.current = null }} role="application" aria-label="로드맵 편집 캔버스">
                <image href={`/api/v1${base}/files/${encodeURIComponent(meta.image)}?version=${encodeURIComponent(map.active_version)}&api_key=${encodeURIComponent(token)}`}
                  x="0" y="0" width={meta.width_px} height={meta.height_px} style={{ imageRendering: 'pixelated' }} />
                {graph && graph.edges.map((e) => {
                  const a = nodes[e.from_node], b = nodes[e.to_node]
                  if (!a || !b) return null
                  const pa = px(a), pb = px(b)
                  const cls = ['rm-edge', e.single_occupancy && 'single', e.direction === 'ONEWAY' && 'oneway',
                    sel?.id === e.edge_id && 'selected', badEdges.has(e.edge_id) && 'bad'].filter(Boolean).join(' ')
                  return (
                    <g key={e.edge_id}>
                      <line className="rm-edge-hit" x1={pa.x} y1={pa.y} x2={pb.x} y2={pb.y} strokeWidth={nodeR * 3}
                        onMouseDown={(ev) => { ev.stopPropagation(); setSel({ kind: 'edge', id: e.edge_id }) }} />
                      <line className={cls} x1={pa.x} y1={pa.y} x2={pb.x} y2={pb.y} strokeWidth={nodeR * (e.single_occupancy ? 1.1 : 0.6)}
                        markerEnd={e.direction === 'ONEWAY' ? 'url(#rm-arrow)' : undefined} pointerEvents="none" />
                    </g>
                  )
                })}
                <defs>
                  <marker id="rm-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
                    <path d="M0,0 L10,5 L0,10 z" fill="#d9822b" />
                  </marker>
                </defs>
                {graph && graph.nodes.map((n) => {
                  const p = px(n)
                  const cls = ['rm-node', n.source === 'MANUAL' && 'manual', locNodes.has(n.node_id) && 'location',
                    sel?.id === n.node_id && 'selected', edgeStart === n.node_id && 'start', badNodes.has(n.node_id) && 'bad'].filter(Boolean).join(' ')
                  return <circle key={n.node_id} className={cls} cx={p.x} cy={p.y} r={nodeR} onMouseDown={(ev) => onNodeDown(ev, n)} />
                })}
              </svg>
            )}
          </div>
          <aside className="roadmap-side">
            {selNode && (
              <div className="form-grid single">
                <p className="eyebrow">노드 {selNode.node_id}{locNodes.has(selNode.node_id) ? ' · 목적지' : ''}</p>
                <p className="hint">({selNode.x}, {selNode.y}) · {selNode.source}</p>
                <label className="field"><span>종류</span>
                  <select value={selNode.node_type} onChange={(e) => setNode('node_type', e.target.value)}>
                    {NODE_TYPES.map((t) => <option key={t}>{t}</option>)}
                  </select>
                </label>
                <label className="field"><span>동시 수용 (capacity)</span>
                  <input type="number" min="1" step="1" value={selNode.capacity} onChange={(e) => setNode('capacity', Math.max(1, Number(e.target.value) || 1))} />
                </label>
              </div>
            )}
            {selEdge && (
              <div className="form-grid single">
                <p className="eyebrow">엣지 {selEdge.edge_id}</p>
                <p className="hint">{selEdge.from_node} → {selEdge.to_node} · 길이 {selEdge.length} m · {selEdge.source}</p>
                <label className="field"><span>방향</span>
                  <select value={selEdge.direction} onChange={(e) => setEdge('direction', e.target.value)}>
                    <option value="BIDIRECTIONAL">양방향</option><option value="ONEWAY">단방향 (from → to)</option>
                  </select>
                </label>
                {selEdge.direction === 'ONEWAY' && (
                  <button type="button" className="button button-quiet" onClick={() => update((g) => {
                    const e = g.edges.find((x) => x.edge_id === sel.id); [e.from_node, e.to_node] = [e.to_node, e.from_node]; e.source = 'MANUAL'
                  })}>방향 뒤집기</button>
                )}
                <label className="field check-field">
                  <input type="checkbox" checked={selEdge.single_occupancy} onChange={(e) => setEdge('single_occupancy', e.target.checked)} />
                  <span>단일 점유 (한 대씩)</span>
                </label>
                <label className="field"><span>폭 (m)</span>
                  <input type="number" min="0.05" step="0.05" value={selEdge.width} onChange={(e) => setEdge('width', Number(e.target.value) || selEdge.width)} />
                </label>
                <label className="field"><span>제한 속도 (m/s, 비우면 없음)</span>
                  <input type="number" min="0.05" step="0.05" value={selEdge.speed_limit ?? ''} onChange={(e) => setEdge('speed_limit', e.target.value === '' ? null : Number(e.target.value))} />
                </label>
              </div>
            )}
            {!sel && <p className="hint">노드나 엣지를 누르면 속성을 고칩니다. Delete 로 지웁니다. 주황 테두리는 수동, 보라는 목적지 노드(옮기거나 지울 수 없음).</p>}
            {check && (
              <div className="check-result">
                <p className={check.ok ? 'feedback success' : 'feedback warning'}>
                  {check.ok ? `문제 없음 · 연결 요소 ${check.components}` : `문제 ${check.issues.length}건 · 연결 요소 ${check.components}`}
                </p>
                <ul className="plain-list">
                  {check.issues.map((i, k) => (
                    <li key={k}><button type="button" className="link-button" onClick={() => {
                      if (i.edge_id) setSel({ kind: 'edge', id: i.edge_id })
                      else if (i.node_id || i.nodes) setSel({ kind: 'node', id: i.node_id || i.nodes[0] })
                    }}>{i.message}</button></li>
                  ))}
                </ul>
              </div>
            )}
          </aside>
        </div>
      </section>
    </div>
  )
}

export default RoadmapEditorPage
