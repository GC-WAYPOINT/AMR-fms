import { useEffect, useState } from 'react'
import { useApp, app, run, notify } from '../store.js'
import { request, mapURL, enc, fmsAuth } from '../api.js'
import { mapName } from '../labels.js'
import { loadSites, selectSite, loadRobotSites, refreshTraffic } from '../live.js'
import * as reservation from '../map/reservationOverlay.js'
import { PageContext, Heading, Table, Button, usePoll } from '../components/common.jsx'

export default function SettingsPage() {
  const state = useApp()
  const sites = [...state.robotSites.values()]
  const rows = state.sites.map((s) => ({
    key: s.site_id,
    cells: [s.name, s.site_id, s.map_count, s.robot_count, (
      <>
        <Button onClick={() => selectSite(s.site_id)}>선택</Button>
        <Button className="danger" onClick={async () => {
          if (!window.confirm(`현장 '${s.name || s.site_id}'과 등록 데이터를 삭제할까요?`)) return
          await request(`/api/v1/sites/${enc(s.site_id)}?force=true`, 'DELETE')
          if (app.site === s.site_id) await selectSite(null)
          await loadSites()
          notify('현장을 삭제했습니다.')
        }}>삭제</Button>
      </>
    )],
  }))

  return (
    <section id="page-settings" className="page content-page">
      <Heading title="현장 설정">현장을 등록하고 서버 연결 상태를 확인합니다.</Heading>
      <PageContext withMap />
      <div className="site-map-overview" aria-label="전체 현장과 맵">
        {sites.map((site) => (
          <div key={site.site_id}><strong>{site.name || site.site_id}</strong><span>{site.maps.map((m) => m.name || m.map_id).join(', ') || '등록된 맵 없음'}</span></div>
        ))}
      </div>
      <Traffic />
      <SiteForm />
      <Table heads={['현장', 'ID', '맵', '로봇', '']} rows={rows} emptyText="등록된 현장이 없습니다. 위에서 첫 현장을 등록하세요." />
      <Integrations />
      <div className="panel">
        <h3>서버 상태</h3>
        <p id="healthDetail">{state.server.detail}</p>
        <details>
          <summary>최근 알림</summary>
          <div id="log">{state.log.map((l) => <div key={l.id} className={l.bad ? 'bad' : ''}>{l.entry}</div>)}</div>
        </details>
      </div>
    </section>
  )
}

function SiteForm() {
  const [id, setId] = useState('')
  const [name, setName] = useState('')
  const submit = (e) => {
    e.preventDefault()
    run(async () => {
      const site = await request('/api/v1/sites', 'POST', { site_id: id, name })
      setId(''); setName('')
      await loadSites()
      await selectSite(site.site_id)
      await loadRobotSites()
      notify('현장을 등록했습니다.')
    })
  }
  return (
    <div className="panel">
      <h3>현장 등록</h3>
      <form id="siteForm" onSubmit={submit}>
        <label>현장 ID<input placeholder="hq" required value={id} onChange={(e) => setId(e.target.value)} /></label>
        <label>현장 이름<input placeholder="본사" required value={name} onChange={(e) => setName(e.target.value)} /></label>
        <button className="primary">현장 등록</button>
      </form>
    </div>
  )
}

const ZONE_STATUS = { free: '비어 있음', reserved: '진입 예약', occupied: '점유 중', blocked: '확인 필요 · 신규 진입 차단' }
const toForm = (t) => ({ limit: t?.max_moving_robots ?? '', policy: t?.route_policy || 'distance', assignWait: !!t?.assign_wait, pause: !!t?.conflict_pause })

function Traffic() {
  const state = useApp()
  const key = state.site && state.map ? mapURL() : ''
  const [draft, setDraft] = useState(null)   // 입력 중인 값. 주기 갱신이 덮어쓰지 않는다
  const [busy, setBusy] = useState(false)
  useEffect(() => { setDraft(null); run(refreshTraffic) }, [key])
  const form = draft || toForm(key ? state.traffic : null)
  const set = (field) => (e) => setDraft({ ...form, [field]: e.target.type === 'checkbox' ? e.target.checked : e.target.value })

  const submit = (e) => {
    e.preventDefault()
    run(async () => {
      if (!key || busy) return
      const value = form.limit === '' ? null : Number(form.limit)
      if (value !== null && (!Number.isInteger(value) || value < 1)) throw new Error('1 이상의 정수 또는 빈칸을 입력하세요.')
      setBusy(true)
      try {
        await request(`${key}/traffic`, 'PUT', { max_moving_robots: value, conflict_pause: form.pause, route_policy: form.policy, assign_wait: form.assignWait })
        await refreshTraffic()
        setDraft(null)
        notify('층별 동시 이동 대수 제한을 저장했습니다.')
      } finally {
        setBusy(false)
      }
    })
  }

  return (
    <div className="panel">
      <h3>선택 맵 교통 제어</h3>
      <p id="trafficMapName" className="muted">{key ? `${state.site} / ${mapName(state.map)}` : '상단에서 현장과 맵을 선택하세요.'}</p>
      <form id="trafficForm" onSubmit={submit}>
        <label>동시 이동 허가 대수<input type="number" min="1" step="1" placeholder="빈칸: 무제한" disabled={!key || busy} value={form.limit} onChange={set('limit')} /></label>
        <label>통로 선택 정책
          <select disabled={!key || busy} value={form.policy} onChange={set('policy')}><option value="distance">거리</option><option value="rule">예약 수 규칙</option><option value="ai">AI 예상 대기</option></select>
        </label>
        <label className="check"><input type="checkbox" disabled={!key || busy} checked={form.assignWait} onChange={set('assignWait')} /> 로봇 배정 비용에도 예상 대기 반영</label>
        <label className="check"><input type="checkbox" disabled={!key || busy} checked={form.pause} onChange={set('pause')} /> 경로 교차 예고 시 우선순위 낮은 로봇 일시정지 (실험)</label>
        <button className="primary" disabled={!key || busy}>적용</button>
      </form>
      <p className="muted">작업 없는 주차·충전 로봇은 제외합니다. 실행 중 일시정지·점유 존 대기·액션은 허가를 유지합니다.</p>
      <div id="trafficStatus" role="status">{key && state.traffic && <TrafficStatus result={state.traffic} />}</div>
    </div>
  )
}

function TrafficStatus({ result }) {
  const lines = []
  const add = (text, tone) => lines.push(<p key={lines.length} className={tone}>{text}</p>)
  const overlay = reservation.status()
  if (overlay) add(overlay, 'muted')
  // 교착(진짜 순환)과 정체(안 움직임)를 구분해 보인다.
  for (const d of result.deadlocks || []) add(`교착: ${d.robots.join(' ↔ ')} · ${d.resources.map((r) => r.split(':').at(-1)).join(', ')} · 운영자 확인 필요`, 'bad')
  for (const s of result.stalls || []) if (!s.in_deadlock) add(`정체: ${s.robot_id} · ${s.kind === 'moving' ? '이동 중인데 제자리' : '통행 대기 장기화'} ${Math.round(s.seconds)}초${s.reason ? ' · ' + s.reason : ''}`, 'warn')
  for (const c of result.conflicts || []) add(`경로 교차 예고: ${c.robots.join(' · ')} (${c.distance} m)${c.paused ? ' · ' + c.paused + ' 일시정지' : ''}`, 'warn')
  for (const zone of result.zones) add(`${zone.name || zone.zone_id} · ${ZONE_STATUS[zone.status]}${zone.owner ? ' · ' + zone.owner : ''}`)
  for (const lease of result.leases) {
    const kind = lease.kind === 'floor' ? '이동 허가' : lease.kind === 'wait' ? '대기 node 예약' : '점유 존 예약'
    add(`${lease.robot} · ${kind}${lease.future ? ' (도착 층)' : ''} · ${lease.resource.split(':').at(-1)}`)
  }
  if ((result.obstacles || []).length) {
    const sec = Math.max(0, Math.round(Math.min(...result.obstacles.map((o) => o.expires_in))))
    add(`전역 장애물 ${result.obstacles.length}칸 · 가장 빠른 해제 ${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')} 후 (다른 로봇이 지나가며 안 보이면 즉시 해제)`, 'warn')
  }
  for (const waiting of result.waiting) add(`${waiting.robot_id} · ${waiting.reason}`)
  if (!result.leases.length && !result.waiting.length) add('예약·대기 중인 로봇이 없습니다.', 'muted')
  return lines
}

function Integrations() {
  const [me, setMe] = useState(null)
  const [hooks, setHooks] = useState({ webhooks: [], pending: 0 })
  const [keys, setKeys] = useState([])
  const admin = !!me && (!me.enabled || me.role === 'admin')
  const load = async () => {
    const who = await request('/api/v1/auth/me')
    setMe(who)
    if (who.enabled && who.role !== 'admin') return
    setHooks(await request('/api/v1/webhooks'))
    setKeys((await request('/api/v1/auth/keys')).keys)
  }
  usePoll(load, 4000, [])

  const changeKey = () => {
    const key = window.prompt('이 브라우저에서 쓸 API 키 (빈칸 = 지우기)')
    if (key === null) return
    fmsAuth.set(key.trim())
    window.location.reload()
  }

  return (
    <>
      <div className="panel">
        <h3>인증</h3>
        <p id="authState" className="muted">
          {!me ? '확인 중' : me.enabled ? `인증 사용 중 · ${me.name || '키 없음'} (${me.role || '권한 없음'})` : '인증 꺼짐 (FMS_AUTH=1 로 켭니다). 지금은 누구나 모든 조작을 할 수 있습니다.'}
        </p>
        <button type="button" onClick={changeKey}>이 브라우저의 API 키 바꾸기</button>
      </div>
      {admin && (
        <div id="integrationPanels">
          <Webhooks hooks={hooks} reload={load} />
          <ApiKeys keys={keys} reload={load} />
        </div>
      )}
    </>
  )
}

function Webhooks({ hooks, reload }) {
  const empty = { name: '', url: '', kinds: '', secret: '' }
  const [form, setForm] = useState(empty)
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value })
  const submit = (e) => {
    e.preventDefault()
    run(async () => {
      await request('/api/v1/webhooks', 'POST', {
        name: form.name.trim(), url: form.url.trim(), secret: form.secret, kinds: form.kinds.split(',').map((x) => x.trim()).filter(Boolean),
      })
      setForm(empty)
      await reload()
      notify('webhook 을 등록했습니다.')
    })
  }
  const rows = hooks.webhooks.map((h) => ({
    key: h.id,
    cells: [h.name || '—', h.url, (h.kinds.length ? h.kinds : ['job.', 'alert.']).join(', '), h.has_secret ? '서명 사용' : '서명 없음', h.enabled ? '사용' : '중지', (
      <>
        <Button onClick={async () => { await request(`/api/v1/webhooks/${enc(h.id)}`, 'PUT', { name: h.name, url: h.url, kinds: h.kinds, enabled: !h.enabled }); await reload() }}>{h.enabled ? '중지' : '사용'}</Button>
        <Button className="danger" onClick={async () => { if (!window.confirm('이 webhook 을 삭제할까요?')) return; await request(`/api/v1/webhooks/${enc(h.id)}`, 'DELETE'); await reload() }}>삭제</Button>
      </>
    )],
  }))
  return (
    <>
      <div className="panel">
        <h3>Webhook</h3>
        <form id="webhookForm" onSubmit={submit}>
          <label>이름<input maxLength="128" placeholder="WMS" value={form.name} onChange={set('name')} /></label>
          <label>URL<input type="url" required placeholder="https://wms.example/hook" value={form.url} onChange={set('url')} /></label>
          <label>이벤트 종류<input placeholder="job., alert. (빈칸이면 이 둘)" value={form.kinds} onChange={set('kinds')} /></label>
          <label>서명 비밀값<input type="password" autoComplete="off" placeholder="X-FMS-Signature 용" value={form.secret} onChange={set('secret')} /></label>
          <button className="primary">webhook 등록</button>
        </form>
        <p className="muted">이벤트를 JSON 으로 POST 합니다. 실패하면 간격을 늘려 다시 보냅니다. <span>{hooks.pending ? `전송 대기 ${hooks.pending}건` : ''}</span></p>
      </div>
      <Table heads={['이름', 'URL', '이벤트', '서명', '상태', '']} rows={rows} emptyText="등록된 webhook 이 없습니다." />
    </>
  )
}

function ApiKeys({ keys, reload }) {
  const [name, setName] = useState('')
  const [role, setRole] = useState('viewer')
  const submit = (e) => {
    e.preventDefault()
    run(async () => {
      const r = await request('/api/v1/auth/keys', 'POST', { name: name.trim(), role })
      setName(''); setRole('viewer')
      await reload()
      window.prompt(`API 키 '${r.name}' (${r.role}). 지금만 볼 수 있습니다. 복사해 두세요.`, r.key)
    })
  }
  const rows = keys.map((k) => ({
    key: k.name,
    cells: [k.name, k.role, k.created_at ? new Date(k.created_at * 1000).toLocaleString() : '—', (
      <Button className="danger" onClick={async () => { if (!window.confirm(`API 키 '${k.name}'을(를) 삭제할까요?`)) return; await request(`/api/v1/auth/keys/${enc(k.name)}`, 'DELETE'); await reload() }}>삭제</Button>
    )],
  }))
  return (
    <>
      <div className="panel">
        <h3>API 키</h3>
        <form id="apiKeyForm" onSubmit={submit}>
          <label>이름<input maxLength="64" required placeholder="wms" value={name} onChange={(e) => setName(e.target.value)} /></label>
          <label>역할
            <select value={role} onChange={(e) => setRole(e.target.value)}>
              <option value="viewer">viewer · 조회</option><option value="operator">operator · 운영 조작</option><option value="admin">admin · 키·webhook·현장 삭제</option>
            </select>
          </label>
          <button className="primary">키 발급</button>
        </form>
        <p className="muted">키 원문은 발급 직후에만 볼 수 있습니다. 외부 시스템은 Authorization: Bearer 헤더로 보냅니다.</p>
      </div>
      <Table heads={['이름', '역할', '발급', '']} rows={rows} emptyText="등록된 API 키가 없습니다." />
    </>
  )
}
