import { useCallback, useEffect, useState } from 'react'
import { request } from './api.js'
import PicksTable from './PicksTable.jsx'
import { JOB_STATUS, MISSION_STATUS, MISSION_TYPES, PENDING_REASON, fmtSec, fmtTime, useSite } from './site.jsx'
import './UsersPage.css'
import './OpsPages.css'

// 미션 상세 (SC-U12, FR-U-19 · API-162)와 미션 취소 (FR-U-11 · API-163).
function MissionDetailPage({ missionId, user }) {
  const { site } = useSite()
  const [m, setM] = useState(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const canCancel = user?.role === 'ADMIN' || user?.role === 'OPERATOR'

  const load = useCallback(async () => {
    if (!site) return
    try {
      setM(await request(`/sites/${encodeURIComponent(site)}/missions/${missionId}`))
      setError('')
    } catch (err) {
      setError(err.message)
    }
  }, [site, missionId])

  useEffect(() => {
    load()
    const timer = setInterval(load, 3000)
    return () => clearInterval(timer)
  }, [load])

  async function cancel() {
    if (!window.confirm(`${m.code} 를 취소할까요? 진행 중 작업은 취소하고, 실린 컨테이너는 정리 작업으로 내려놓습니다.`)) return
    try {
      const r = await request(`/sites/${encodeURIComponent(site)}/missions/${missionId}/cancel`, { method: 'POST', body: '{}' })
      setNotice(`취소했습니다. 작업 ${r.canceled_jobs?.length || 0}건 취소, 정리 작업 ${r.cleanup_jobs?.length || 0}건.`)
      load()
    } catch (err) {
      setError(err.message)
    }
  }

  if (!m) {
    return (
      <div className="users-layout">
        <a href="#/missions" className="back-link">← 미션 목록</a>
        {error ? <p className="feedback error" role="alert">{error}</p> : <p className="hint">불러오는 중…</p>}
      </div>
    )
  }
  const open = ['PENDING', 'IN_PROGRESS', 'ON_HOLD'].includes(m.status)

  return (
    <div className="users-layout">
      <a href="#/missions" className="back-link">← 미션 목록</a>
      <div className="page-heading">
        <div>
          <p className="eyebrow">MISSION · SC-U12</p>
          <h1>{m.code} <span className={`status-pill status-${m.status.toLowerCase()}`}>{MISSION_STATUS[m.status] || m.status}</span></h1>
          <p>
            {MISSION_TYPES[m.mission_type] || m.mission_type}{m.item_code ? ` · 자재 ${m.item_code}` : ''} · 스테이션 {m.station}
            {' '}· 우선 {m.priority}{m.run_id ? ` · 실험 ${m.run_id}` : ''}
          </p>
        </div>
        {canCancel && open && <button className="button button-danger" onClick={cancel}>미션 취소</button>}
      </div>
      {error && <p className="feedback error" role="alert">{error}</p>}
      {notice && <p className="feedback success" role="status">{notice}</p>}
      {m.pending_reason && <p className="feedback warning">대기 사유: {PENDING_REASON[m.pending_reason] || m.pending_reason} — 재고나 빈 슬롯이 생기면 다시 나눕니다.</p>}

      <section className="metric-row">
        <div className="metric"><span>진행</span><strong>{m.jobs_done}/{m.jobs_total}</strong><progress max={m.jobs_total || 1} value={m.jobs_done} /></div>
        <div className="metric"><span>요청</span><strong>{fmtTime(m.created_at)}</strong></div>
        <div className="metric"><span>{open ? '예상 완료' : '종료'}</span><strong>{fmtTime(open ? m.eta : m.finished_at)}</strong></div>
        <div className={`metric ${m.due_slack_s !== null && m.due_slack_s < 0 ? 'danger' : ''}`}>
          <span>납기</span><strong>{m.due_at ? fmtTime(m.due_at) : '—'}</strong>
          {m.due_slack_s !== null && m.due_slack_s !== undefined && <small>여유 {fmtSec(m.due_slack_s)}</small>}
        </div>
      </section>

      <section className="panel table-panel">
        <div className="section-heading table-heading">
          <div><p className="eyebrow">JOBS</p><h2>하위 작업 · 재고 이동 <span className="count">{m.jobs.length}</span></h2></div>
        </div>
        <div className="table-scroll">
          <table>
            <thead><tr><th>#</th><th>작업</th><th>컨테이너</th><th>이동</th><th>선행</th><th>상태</th></tr></thead>
            <tbody>
              {m.jobs.length === 0 && <tr><td colSpan="6" className="empty">아직 나눈 작업이 없습니다.</td></tr>}
              {m.jobs.map((j) => (
                <tr key={j.job_id}>
                  <td>{j.seq}</td>
                  <td><a href={`#/jobs/${encodeURIComponent(j.retried_as || j.job_id)}`}>{j.job_id}</a>{j.retried_as && <small className="sub">재시도 {j.retried_as}</small>}</td>
                  <td>{j.container_id || '—'}</td>
                  <td>{j.from || '—'} → {j.to || '—'}</td>
                  <td>{j.depends_on.length ? j.depends_on.join(', ') : '—'}</td>
                  <td><span className={`status-pill job-${j.status}`}>{JOB_STATUS[j.status] || j.status || '—'}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {m.picks && (
        <section className="panel table-panel">
          <div className="section-heading"><div><p className="eyebrow">WHY</p><h2>선택 근거</h2></div></div>
          <PicksTable picks={m.picks} />
        </section>
      )}
    </div>
  )
}

export default MissionDetailPage
