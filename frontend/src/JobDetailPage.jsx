import { useCallback, useEffect, useState } from 'react'
import { request } from './api.js'
import { JOB_STATUS, MISSION_TYPES, fmtSec, fmtTime, useSite } from './site.jsx'
import './UsersPage.css'
import './OpsPages.css'

// 작업 상세 (SC-U06, FR-U-10): 요약·소속 미션·선행, 지표, 상태 타임라인, 배정 근거 (FR-S-25).
const TERM_LABELS = { travel: '이동', wait: '예약 대기', battery: '배터리', congestion: '혼잡', due: '납기', floor: '층 이동' }

function describeCommand(c) {
  const kind = { move: '이동', pickup: 'PICK', drop: 'DROP', wait: '대기', docking: '도킹', parking: '주차' }[c.kind || c.type] || c.kind || c.type
  return `${kind}${c.target ? ` ${c.target}` : ''}`
}

function eventText(e) {
  const d = e.data || {}
  const bits = [d.reason, d.detour && `회피 노드 ${d.detour}`, d.seconds !== undefined && `${d.seconds}초`,
    d.shift_s !== undefined && `+${d.shift_s}초`, d.status, d.error].filter(Boolean)
  return bits.join(' · ')
}

function JobDetailPage({ jobId }) {
  const { site } = useSite()
  const [d, setD] = useState(null)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    if (!site) return
    try {
      setD(await request(`/sites/${encodeURIComponent(site)}/jobs/${encodeURIComponent(jobId)}/detail`))
      setError('')
    } catch (err) {
      setError(err.message)
    }
  }, [site, jobId])

  useEffect(() => {
    load()
    const timer = setInterval(load, 3000)
    return () => clearInterval(timer)
  }, [load])

  if (!d) {
    return (
      <div className="users-layout">
        <a href="#/missions" className="back-link">← 미션 목록</a>
        {error ? <p className="feedback error" role="alert">{error}</p> : <p className="hint">불러오는 중…</p>}
      </div>
    )
  }
  const { job, metrics: mt } = d
  const terms = d.why.length ? Object.keys(d.why[0].terms || {}).filter((k) => k !== 'total') : []

  return (
    <div className="users-layout">
      <a href={d.mission ? `#/missions/${d.mission.mission_id}` : '#/missions'} className="back-link">
        ← {d.mission ? `미션 ${d.mission.code}` : '미션 목록'}
      </a>
      <div className="page-heading">
        <div>
          <p className="eyebrow">JOB · SC-U06</p>
          <h1>{job.job_id} <span className={`status-pill job-${job.status}`}>{JOB_STATUS[job.status] || job.status}</span></h1>
          <p>
            {job.commands.map(describeCommand).join(' → ')} · 우선 {job.priority} · 로봇 {job.robot_id || '미배정'}
            {d.mission && <> · 미션 <a href={`#/missions/${d.mission.mission_id}`}>{d.mission.code}</a> ({MISSION_TYPES[d.mission.mission_type] || d.mission.mission_type})</>}
          </p>
        </div>
      </div>
      {error && <p className="feedback error" role="alert">{error}</p>}
      {job.status === 'blocked' && <p className="feedback warning">선행 작업이 끝나기를 기다립니다.</p>}
      {job.status === 'failed' && (
        <p className="feedback error">
          실패: {job.error || '사유 없음'}
          {d.retried_as.length > 0 && <> · 재배정된 작업 {d.retried_as.map((id) => <a key={id} href={`#/jobs/${encodeURIComponent(id)}`}> {id}</a>)}</>}
        </p>
      )}
      {d.waiting && !['success', 'failed', 'canceled'].includes(job.status) && (
        <p className="feedback warning">교통 대기: {d.waiting}{d.blocked_by ? ` (${d.blocked_by})` : ''}</p>
      )}

      <section className="metric-row">
        <div className="metric"><span>할당 대기</span><strong>{fmtSec(mt.assign_wait_s)}</strong></div>
        <div className="metric"><span>수행</span><strong>{fmtSec(mt.run_s)}</strong></div>
        <div className="metric"><span>통행권 대기</span><strong>{fmtSec(mt.traffic_wait_s)}</strong></div>
        <div className="metric"><span>재경로 · 교착 회피 · 지연 재계산</span><strong>{mt.reroutes} · {mt.detours} · {mt.replans}</strong></div>
      </section>

      {d.depends_on.length > 0 && (
        <section className="panel table-panel">
          <div className="section-heading"><div><p className="eyebrow">DEPENDS</p><h2>선행 작업</h2></div></div>
          <ul className="plain-list">
            {d.depends_on.map((dep) => (
              <li key={dep.job_id}><a href={`#/jobs/${encodeURIComponent(dep.job_id)}`}>{dep.job_id}</a> — {JOB_STATUS[dep.status] || dep.status || '없음'}{dep.robot_id ? ` · ${dep.robot_id}` : ''}</li>
            ))}
          </ul>
        </section>
      )}

      <section className="panel table-panel">
        <div className="section-heading table-heading"><div><p className="eyebrow">WHY</p><h2>배정 근거 (초 환산 비용)</h2></div></div>
        {d.why.length === 0 ? <p className="hint">배정 근거 기록이 없습니다 (직접 지정한 작업이거나 아직 배정 전).</p> : (
          <div className="table-scroll">
            <table>
              <thead><tr><th>후보</th>{terms.map((t) => <th key={t}>{TERM_LABELS[t] || t}</th>)}<th>합계</th></tr></thead>
              <tbody>
                {d.why.map((w) => (
                  <tr key={w.robot_id} className={w.chosen ? 'chosen-row' : ''}>
                    <td>{w.robot_id}{w.chosen ? ' ✔' : ''}</td>
                    {terms.map((t) => <td key={t}>{typeof w.terms[t] === 'number' ? w.terms[t].toFixed(1) : (w.terms[t] ?? '—')}</td>)}
                    <td><strong>{Number(w.total).toFixed(1)}</strong></td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="hint">전략 {d.why[0].strategy} · {d.why[0].trigger_kind} · {fmtTime(new Date(d.why[0].created_at * 1000).toISOString())}</p>
          </div>
        )}
      </section>

      <section className="panel table-panel">
        <div className="section-heading table-heading"><div><p className="eyebrow">TIMELINE</p><h2>상태 타임라인 <span className="count">{d.timeline.length}</span></h2></div></div>
        <div className="table-scroll">
          <table>
            <thead><tr><th>시각</th><th>이벤트</th><th>로봇</th><th>내용</th></tr></thead>
            <tbody>
              {d.timeline.length === 0 && <tr><td colSpan="4" className="empty">기록이 없습니다.</td></tr>}
              {d.timeline.map((e) => (
                <tr key={e.id} className={e.severity === 'error' ? 'danger' : e.severity === 'warning' ? 'warn-row' : ''}>
                  <td>{fmtTime(new Date(e.ts * 1000).toISOString())}</td><td><code>{e.kind}</code></td><td>{e.robot_id || '—'}</td><td>{eventText(e)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}

export default JobDetailPage
