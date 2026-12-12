import { useRef, useState } from 'react'
import { useApp, app, patch, run, notify } from '../store.js'
import { request, siteURL, enc } from '../api.js'
import { mapName } from '../labels.js'
import { opsText } from '../ops.js'
import { PageContext, Heading, Table, Button, usePoll } from '../components/common.jsx'

async function post(path, body, done) {
  const result = await request(`${siteURL()}/${path}`, 'POST', body)
  patch({ ops: result.ops })
  notify(done)
  return result
}

export default function OpsPage() {
  const state = useApp()
  const [reason, setReason] = useState('')
  const [scope, setScope] = useState('site')
  const [mode, setMode] = useState('pause')
  const evac = state.ops?.evacuation
  const off = !state.site

  const pause = async () => {
    if (!window.confirm(scope === 'map' ? `맵 ${mapName(app.map)}의 로봇을 모두 일시정지할까요?` : '현장의 로봇을 모두 일시정지할까요?')) return
    const r = await post('pause', scope === 'map' ? { map_id: app.map, reason: reason.trim() } : { reason: reason.trim() }, '현장을 정지했습니다.')
    notify(`일시정지 명령 ${r.paused_robots.length}대`)
  }
  const resume = async () => {
    const r = await post('resume', undefined, '현장을 재개했습니다.')
    notify(`재개 명령 ${r.resumed_robots.length}대. 로봇에서 건 일시정지는 로봇에서 해제하세요.`)
  }
  const evacuate = async () => {
    if (!window.confirm(mode === 'pullover' ? '대피를 시작할까요? 진행 중인 작업을 취소하고 로봇을 대기 위치로 보냅니다.' : '대피를 시작할까요? 모든 로봇을 제자리에 세웁니다.')) return
    await post('evacuation', { active: true, mode, reason: reason.trim() }, '대피를 시작했습니다.')
  }
  const endEvacuation = async () => {
    if (!window.confirm('대피를 해제할까요? 취소된 작업은 자동으로 다시 게시하지 않습니다.')) return
    await post('evacuation', { active: false }, '대피를 해제했습니다.')
  }

  return (
    <section id="page-ops" className="page content-page">
      <Heading title="운영 제어">현장 정지·대피와 자동 충전·대기 위치 정책을 관리합니다. 정지·대피는 교통 예약과 승강기 임대를 풀지 않습니다.</Heading>
      <PageContext withMap />
      <div className="panel">
        <h3>현장 정지·대피</h3>
        <p id="opsState" role="status">{off ? '먼저 현장을 선택하세요.' : opsText(state.ops) || '정상 운영 중'}</p>
        <div className="ops-controls">
          <label>사유<input maxLength="500" placeholder="청소, 화재 경보 등" value={reason} onChange={(e) => setReason(e.target.value)} /></label>
          <label>정지 범위<select value={scope} onChange={(e) => setScope(e.target.value)}><option value="site">현장 전체</option><option value="map">선택한 맵만</option></select></label>
          <Button disabled={off || !!evac?.active} onClick={pause}>현장 정지</Button>
          <Button disabled={off || !state.ops?.paused || !!evac?.active} onClick={resume}>현장 재개</Button>
          <label>대피 방식<select value={mode} onChange={(e) => setMode(e.target.value)}><option value="pause">제자리 정지</option><option value="pullover">작업 취소 후 대기 위치로 이동</option></select></label>
          <Button className="danger" disabled={off || !!evac?.active} onClick={evacuate}>대피 시작</Button>
          <Button disabled={off || !evac?.active} onClick={endEvacuation}>대피 해제</Button>
        </div>
        {!!evac?.canceled_jobs?.length && (
          <div id="evacCanceled">
            <p className="muted">대피로 취소된 작업 {evac.canceled_jobs.length}건 (자동으로 다시 게시하지 않습니다. 작업 이력에서 재시도하세요.)</p>
            <p>{evac.canceled_jobs.join(', ')}</p>
          </div>
        )}
      </div>
      <Charging key={state.site || ''} />
    </section>
  )
}

const NUMBERS = [['low', '충전 시작 (%)', true], ['critical', '위험 알림 (%)', true], ['release', '충전 완료 기준 (%)', true], ['min_job_charge', '작업 수락 최소 (%)', true]]
const EMPTY = { enabled: false, low: '', critical: '', release: '', min_job_charge: '', opportunity: false, idle_after: '', staging: false, staging_idle: '' }
const toForm = (p) => ({
  enabled: p.enabled, low: p.low, critical: p.critical, release: p.release, min_job_charge: p.min_job_charge,
  opportunity: p.opportunity, idle_after: p.idle_after, staging: p.staging.enabled, staging_idle: p.staging.idle_after,
})

function Charging() {
  const state = useApp()
  const [form, setForm] = useState(EMPTY)
  const [spots, setSpots] = useState({ chargers: [], parkings: [] })
  const dirty = useRef(false)   // 입력 중인 값을 주기 갱신이 덮어쓰지 않는다
  const load = async () => {
    if (!app.site) return
    const { site } = app
    const [policy, result] = await Promise.all([request(`${siteURL()}/charging`), request(`${siteURL()}/charging/spots`)])
    if (site !== app.site) return
    if (!dirty.current) setForm(toForm(policy))
    setSpots(result)
  }
  usePoll(load, 3000, [state.site])
  const set = (key) => (e) => {
    dirty.current = true
    setForm({ ...form, [key]: e.target.type === 'checkbox' ? e.target.checked : e.target.value })
  }
  const number = (key, name) => <label key={key}>{name}<input type="number" min="0" max={key.includes('idle') ? undefined : 100} required value={form[key]} onChange={set(key)} /></label>
  const check = (key, name) => <label className="check"><input type="checkbox" checked={form[key]} onChange={set(key)} /> {name}</label>

  const submit = (e) => {
    e.preventDefault()
    run(async () => {
      const n = (k) => Number(form[k])
      const p = await request(`${siteURL()}/charging`, 'PUT', {
        enabled: form.enabled, opportunity: form.opportunity, low: n('low'), critical: n('critical'),
        release: n('release'), min_job_charge: n('min_job_charge'), idle_after: n('idle_after'),
        staging: { enabled: form.staging, idle_after: n('staging_idle') },
      })
      dirty.current = false
      setForm(toForm(p))
      notify('충전·대기 정책을 저장했습니다.')
    })
  }
  const groups = async (s) => {
    const value = window.prompt(`${s.name}을(를) 쓸 로봇 그룹 (쉼표로 구분, 빈칸 = 모든 로봇)`, (s.groups || []).join(', '))
    if (value === null) return
    await request(`${siteURL()}/locations/${enc(s.name)}`, 'PUT', { groups: value.split(',').map((x) => x.trim()).filter(Boolean) })
    await load()
  }
  const spotRow = (kind) => (s) => ({
    key: `${kind}:${s.name}`,
    cells: [s.name, kind, mapName(s.map_id), s.occupied ? '로봇 있음' : s.targeted ? '이동 중인 로봇 있음' : '비어 있음',
      kind === '충전소' && !s.approach_free ? '진입 지점 막힘' : kind === '대기 위치' && !s.entry ? '단순 이동(진입 공간 없음)' : s.entry || '—',
      <><span>{(s.groups || []).join(', ') || '모든 로봇'}</span><Button onClick={() => groups(s)}>그룹</Button></>],
  })

  return (
    <>
      <div className="panel">
        <h3>자동 충전·대기 위치</h3>
        <form id="chargingForm" onSubmit={submit}>
          {check('enabled', '자동 충전 사용')}
          {NUMBERS.map(([key, name]) => number(key, name))}
          {check('opportunity', '유휴 시간에 미리 충전')}
          {number('idle_after', '미리 충전 유휴 시간 (초)')}
          {check('staging', '유휴 로봇을 주차 지점으로 복귀')}
          {number('staging_idle', '복귀 유휴 시간 (초)')}
          <button className="primary" disabled={!state.site}>정책 저장</button>
        </form>
        <p className="muted">충전소는 목적지 용도 '충전소'(맵 충전기와 일치), 대기 위치는 '주차 지점'입니다. 대기 위치로 가는 중인 로봇은 새 작업이 오면 되돌립니다.</p>
      </div>
      <Table heads={['이름', '종류', '맵', '상태', '진입', '사용 그룹']}
        rows={[...spots.chargers.map(spotRow('충전소')), ...spots.parkings.map(spotRow('대기 위치'))]}
        emptyText="충전소·주차 지점 목적지가 없습니다. 목적지·도킹에서 등록하세요." />
    </>
  )
}
