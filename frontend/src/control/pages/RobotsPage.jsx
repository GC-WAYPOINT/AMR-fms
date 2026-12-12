import { useEffect, useRef, useState } from 'react'
import { useApp, app, run, notify } from '../store.js'
import { request, enc } from '../api.js'
import { label, robotStatus } from '../labels.js'
import { loadSites, pollFleet, refreshSite, loadRobotSites } from '../live.js'
import { Button } from '../components/common.jsx'
import RobotInfo from '../components/RobotInfo.jsx'

async function reload() {
  await loadSites()
  await loadRobotSites()
  await pollFleet()
}

export default function RobotsPage() {
  const state = useApp()
  const [filter, setFilter] = useState('')
  const [assign, setAssign] = useState(null)   // { robotId, assigned }
  const [detail, setDetail] = useState(null)   // robot id
  const details = [...state.robotSites.values()]
  const registered = details.reduce((n, s) => n + s.robots.length, 0)
  const mapCount = details.reduce((n, s) => n + s.maps.length, 0)
  const unregistered = [...state.robots.values()].filter((r) => !r.registered).sort((a, b) => a.robot_id.localeCompare(b.robot_id))
  const boards = state.sites.filter((s) => !filter || filter === s.site_id).map((s) => state.robotSites.get(s.site_id)).filter(Boolean)

  const showRobot = (id) => {
    if (!app.robots.get(id)) { notify('아직 로봇 상태를 수신하지 못했습니다.'); return }
    setDetail(id)
  }

  return (
    <section id="page-robots" className="page content-page">
      <div className="page-heading robot-page-heading">
        <div><h2>로봇 등록 관리</h2><p>접속한 로봇을 현장과 맵에 배정하고, 전체 배치 현황을 확인합니다.</p></div>
        <div id="robotOverview" className="robot-overview" aria-label="로봇 등록 요약">
          <Summary name="미등록" value={unregistered.length} tone="attention" />
          <Summary name="등록" value={registered} />
          <Summary name="현장 · 맵" value={`${details.length} · ${mapCount}`} />
        </div>
      </div>
      <section className="unregistered-workbench" aria-labelledby="unregisteredTitle">
        <div className="robot-section-heading"><h3 id="unregisteredTitle">미등록 로봇</h3><span id="unregisteredCount" className="count-badge">{unregistered.length}대</span></div>
        <div id="unregisteredRobots" className="unregistered-list">
          {unregistered.map((r) => (
            <article key={r.robot_id} className="unregistered-robot">
              <div className="robot-identity">
                <span className="robot-glyph">▣</span><strong>{r.robot_id}</strong>
                <span className={r.liveness === 'ONLINE' ? 'ok' : 'warn'}>{label(r.liveness)}</span>
              </div>
              <Button className="primary" onClick={() => setAssign({ robotId: r.robot_id })}>배정 위치 선택</Button>
            </article>
          ))}
          {!unregistered.length && <Empty title="현재 미등록 로봇이 없습니다." description="새 로봇이 MQTT로 접속하면 여기에 표시됩니다." />}
        </div>
      </section>
      <section className="assignment-board" aria-labelledby="assignmentTitle">
        <div className="robot-section-heading">
          <h3 id="assignmentTitle">현장별 배치 현황</h3>
          <select id="robotSiteFilter" aria-label="배치 현황 현장 필터" value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="">전체 현장</option>
            {state.sites.map((s) => <option key={s.site_id} value={s.site_id}>{s.name || s.site_id}</option>)}
          </select>
        </div>
        <div id="robotAssignments" className="site-assignment-list">
          {boards.map((site) => <SiteAssignment key={site.site_id} site={site} onShow={showRobot} onAssign={setAssign} />)}
          {!boards.length && <Empty title="등록된 현장이 없습니다." description="현장 설정에서 현장과 맵을 먼저 등록하세요." />}
        </div>
      </section>
      {assign && <AssignDialog key={assign.robotId} {...assign} onClose={() => setAssign(null)} />}
      {detail && <RobotDialog id={detail} onClose={() => setDetail(null)} />}
    </section>
  )
}

function Summary({ name, value, tone }) {
  return <div className={`robot-summary ${tone || ''}`.trim()}><span>{name}</span><strong>{value}</strong></div>
}

function Empty({ title, description }) {
  return <div className="robot-empty"><strong>{title}</strong><span>{description}</span></div>
}

function SiteAssignment({ site, onShow, onAssign }) {
  return (
    <section className="site-assignment">
      <div className="site-assignment-heading">
        <div><h4>{site.name || site.site_id}</h4><span>{site.site_id}</span></div>
        <span className="site-assignment-count">{site.robots.length}대 · 맵 {site.maps.length}개</span>
      </div>
      <div className="map-assignment-list">
        {site.maps.map((map) => {
          const assigned = site.robots.filter((r) => r.map_id === map.map_id).sort((a, b) => a.robot_id.localeCompare(b.robot_id))
          return (
            <div key={map.map_id} className="map-assignment">
              <div className="map-assignment-name">
                <strong>{map.name}</strong>
                <span className={map.active_version ? 'ok' : 'warn'}>{map.active_version ? '활성 맵' : '활성 버전 없음'}</span>
              </div>
              <div className="assigned-robots">
                {assigned.map((a) => <AssignedRobot key={a.robot_id} site={site} assigned={a} onShow={onShow} onAssign={onAssign} />)}
                {!assigned.length && <span className="map-empty-label">배정된 로봇 없음</span>}
              </div>
            </div>
          )
        })}
        {!site.maps.length && <Empty title="등록된 맵이 없습니다." description="맵 관리에서 맵을 추가하면 로봇을 배정할 수 있습니다." />}
      </div>
    </section>
  )
}

function AssignedRobot({ site, assigned, onShow, onAssign }) {
  const robot = app.robots.get(assigned.robot_id)
  const state = robot?.state
  const base = `/api/v1/sites/${enc(site.site_id)}/robots/${enc(assigned.robot_id)}`
  const afterChange = async () => { await refreshSite(); await loadRobotSites() }

  const toggleService = async () => {
    let note = assigned.note || ''
    if (assigned.in_service) {
      note = window.prompt(`${assigned.robot_id}을(를) 점검(서비스 제외)으로 바꿉니다. 사유:`, note)
      if (note === null) return
    }
    await request(base, 'PUT', { in_service: !assigned.in_service, note })
    await afterChange()
    notify(assigned.in_service ? '점검 모드로 바꿨습니다. 진행 중인 작업은 끝까지 수행합니다.' : '서비스에 복귀했습니다.')
  }
  const groups = async () => {
    const value = window.prompt('로봇 그룹 (쉼표로 구분)', (assigned.groups || []).join(', '))
    if (value === null) return
    await request(base, 'PUT', { groups: value.split(',').map((x) => x.trim()).filter(Boolean) })
    await afterChange()
  }
  const unregister = async () => {
    if (!window.confirm(`${assigned.robot_id}의 현장 등록을 해제할까요?`)) return
    await request(base, 'DELETE')
    await reload()
    notify(`${assigned.robot_id}의 등록을 해제했습니다.`)
  }

  return (
    <article className="assigned-robot">
      <button type="button" className="assigned-robot-main" aria-label={`${assigned.robot_id} 상세 보기`} onClick={() => onShow(assigned.robot_id)}>
        <span className="assigned-robot-name"><span className="robot-glyph">▣</span><strong>{assigned.robot_id}</strong></span>
        <span className="assigned-robot-meta">
          <span>{robotStatus(robot, assigned)}</span>
          <span>{state?.battery ? `${state.battery.charge.toFixed(0)}%` : '배터리 —'}</span>
          <span className={robot?.map_synced ? 'ok' : 'warn'}>{robot?.map_synced ? '맵 일치' : '맵 확인 필요'}</span>
        </span>
      </button>
      <div className="assigned-robot-controls">
        <Button onClick={() => onAssign({ robotId: assigned.robot_id, assigned })}>맵 변경</Button>
        <Button className="danger" onClick={unregister}>등록 해제</Button>
        <Button onClick={toggleService}>{assigned.in_service ? '점검 전환' : '서비스 복귀'}</Button>
        <Button onClick={groups}>그룹</Button>
      </div>
    </article>
  )
}

function useModal(onClose) {
  const ref = useRef(null)
  useEffect(() => {
    const dialog = ref.current
    if (!dialog.open) dialog.showModal()
    dialog.addEventListener('close', onClose)
    return () => dialog.removeEventListener('close', onClose)
  }, [onClose])
  return ref
}

function AssignDialog({ robotId, assigned, onClose }) {
  const state = useApp()
  const sites = [...state.robotSites.values()].filter((s) => s.maps.length)
  const [siteId, setSiteId] = useState(() => assigned?.site_id || (sites.length === 1 ? sites[0].site_id : ''))
  const [mapId, setMapId] = useState(() => assigned?.map_id || '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const ref = useModal(onClose)
  const maps = state.robotSites.get(siteId)?.maps || []
  const same = siteId === assigned?.site_id && mapId === assigned?.map_id

  const changeSite = (id) => {
    setSiteId(id)
    const next = state.robotSites.get(id)?.maps || []
    setMapId(next.length === 1 ? next[0].map_id : '')
  }
  const submit = (e) => {
    e.preventDefault()
    if (!mapId || same || saving) return
    run(async () => {
      setSaving(true)
      setError('')
      const base = `/api/v1/sites/${enc(siteId)}/robots`
      try {
        if (assigned && siteId === assigned.site_id) await request(`${base}/${enc(robotId)}`, 'PUT', { map_id: mapId })
        else await request(base, 'POST', { robot_id: robotId, map_id: mapId, from_site_id: assigned?.site_id })
      } catch (err) {
        setError(err.message)
        setSaving(false)
        return
      }
      ref.current?.close()
      notify(`${robotId}의 배정을 저장했습니다.`)
      await reload()
    })
  }

  return (
    <dialog ref={ref} id="robotAssignmentDialog" className="panel robot-dialog" aria-labelledby="robotAssignmentTitle"
      onCancel={(e) => { if (saving) e.preventDefault() }}>
      <h3 id="robotAssignmentTitle">{robotId} {assigned ? '맵 재배정' : '배정'}</h3>
      <form className="robot-dialog-form" onSubmit={submit}>
        <label>현장
          <select value={siteId} disabled={saving || !sites.length} onChange={(e) => changeSite(e.target.value)}>
            <option value="">{sites.length ? '현장 선택' : '배정할 수 있는 현장 없음'}</option>
            {sites.map((s) => <option key={s.site_id} value={s.site_id}>{s.name || s.site_id}</option>)}
          </select>
        </label>
        <label>맵
          <select value={mapId} disabled={saving || !maps.length} onChange={(e) => setMapId(e.target.value)}>
            <option value="">{siteId ? '맵 선택' : '현장을 먼저 선택'}</option>
            {maps.map((m) => <option key={m.map_id} value={m.map_id}>{m.name || m.map_id}</option>)}
          </select>
        </label>
        {error && <p className="bad" role="alert">{error}</p>}
        <div className="robot-dialog-actions">
          <button type="button" disabled={saving} onClick={() => ref.current.close()}>취소</button>
          <button type="submit" className="primary" disabled={saving || !mapId || same}>{assigned ? '변경 저장' : '배정'}</button>
        </div>
      </form>
    </dialog>
  )
}

function RobotDialog({ id, onClose }) {
  const ref = useModal(onClose)
  return (
    <dialog ref={ref} className="panel robot-dialog">
      <button type="button" onClick={() => ref.current.close()}>닫기</button>
      <RobotInfo id={id} />
    </dialog>
  )
}
