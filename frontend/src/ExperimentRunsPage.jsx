import { useCallback, useEffect, useState } from 'react'
import { request } from './api.js'
import './UsersPage.css'
import './AdminTools.css'
import './OpsPages.css'

// 실험 실행 모니터 (SC-A13, FR-A-19, API-135·137). 러너(AMR-simulator experiments/runner.py --monitor)가
// 등록·보고한 실행의 진행률·CPU·실시간 지표를 5초마다 갱신하고, 실행 중이면 중지를 요청한다.
const STATUS = {
  RUNNING: '실행 중',
  STOP_REQUESTED: '중지 요청됨',
  DONE: '완료',
  FAILED: '실패',
  INVALID: '무효 (CPU 90% 초과)',
}
const LIVE = { completed: '완료', failed: '실패', throughput_per_h: '시간당', deadlocks: '교착', stalls: '정체',
  collisions: '충돌', overlaps: '겹침', completion_rate: '완료율' }

function duration(seconds) {
  if (seconds == null) return '—'
  const s = Math.round(seconds)
  const m = Math.floor(s / 60)
  return m ? `${m}분 ${s % 60}초` : `${s}초`
}

// 끝난 실행은 러너 summary 의 숫자 전부가 오므로 비교에 쓰는 핵심 지표만 보인다 (전체는 API·실행 폴더)
const KEY_METRICS = ['completion_rate', 'throughput_per_h', 'deadlocks', 'stalls', 'collisions', 'overlaps']

function values(obj, keys) {
  const entries = Object.entries(obj || {}).filter(([k]) => !keys || keys.includes(k))
  if (!entries.length) return '—'
  return entries.map(([k, v]) => `${LIVE[k] || k} ${Number.isInteger(v) ? v : Number(v).toFixed(2)}`).join(' · ')
}

function ExperimentRunsPage() {
  const [runs, setRuns] = useState([])
  const [filter, setFilter] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      const query = filter ? `?status=${filter}` : ''
      const result = await request(`/experiments/runs${query}`)
      setRuns(result.items)
      setError('')
    } catch (err) {
      setError(err.message)
    }
  }, [filter])

  useEffect(() => {
    load()
    const timer = setInterval(load, 5000)
    return () => clearInterval(timer)
  }, [load])

  async function stop(run) {
    if (!window.confirm(`${run.run_id} 실행을 중지할까요?\n러너가 다음 보고 때 정리하고 끝냅니다.`)) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await request(`/experiments/runs/${encodeURIComponent(run.run_id)}/stop`, { method: 'POST' })
      setNotice(`${run.run_id} 중지를 요청했습니다. 러너가 다음 보고 때 끝냅니다.`)
      await load()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const active = runs.filter((r) => r.status === 'RUNNING' || r.status === 'STOP_REQUESTED').length

  return (
    <div className="users-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">EXPERIMENTS</p>
          <h1>실험 실행 모니터</h1>
          <p>러너가 등록한 실행의 진행률·CPU·실시간 지표입니다. 5초마다 갱신합니다. 실행 중에는 할당·트래픽 정책을 바꿀 수 없습니다.</p>
        </div>
      </div>

      {error && <p className="feedback error" role="alert">{error}</p>}
      {notice && <p className="feedback success" role="status">{notice}</p>}

      <section className="panel table-panel">
        <div className="section-heading table-heading">
          <div>
            <p className="eyebrow">RUNS</p>
            <h2>실행 <span className="count">{runs.length}</span> <small className="subtext">진행 중 {active}</small></h2>
          </div>
          <label className="field">
            <span>상태</span>
            <select value={filter} onChange={(e) => setFilter(e.target.value)}>
              <option value="">전체</option>
              <option value="RUNNING,STOP_REQUESTED">진행 중</option>
              <option value="DONE">완료</option>
              <option value="FAILED,INVALID">실패·무효</option>
            </select>
          </label>
        </div>
        {runs.length === 0 ? (
          <p className="empty-state">
            등록된 실행이 없습니다. AMR-simulator 에서 <code>experiments/runner.py run --scenario 이름 --monitor http://이FMS주소</code> 로 실행하면 여기에 나옵니다.
          </p>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>실행</th><th>시나리오·seed</th><th>상태</th><th>진행률</th><th>CPU</th>
                  <th>경과</th><th>지표</th><th>호스트</th><th></th>
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => {
                  const live = run.status === 'RUNNING' || run.status === 'STOP_REQUESTED'
                  return (
                    <tr key={run.run_id}>
                      <td><code>{run.run_id}</code></td>
                      <td>{run.scenario || run.scenario_id} <small className="subtext">seed {run.seed}</small></td>
                      <td><span className={`status-pill status-${run.status.toLowerCase()}`}>{STATUS[run.status] || run.status}</span></td>
                      <td style={{ whiteSpace: 'nowrap' }}>
                        <progress max="1" value={run.progress} aria-label="진행률" /> {Math.round(run.progress * 100)}%
                      </td>
                      <td style={{ whiteSpace: 'nowrap' }}>
                        {run.cpu != null ? `${run.cpu.toFixed(0)}%` : '—'}
                        <small className="subtext"> 최대 {run.cpu_max != null ? `${run.cpu_max.toFixed(0)}%` : '—'}</small>
                      </td>
                      <td>{duration(run.elapsed_s)}</td>
                      <td>{live ? values(run.live) : values(run.metrics, KEY_METRICS)}</td>
                      <td>{run.host}</td>
                      <td>
                        {run.status === 'RUNNING' && (
                          <button className="text-button danger-text" disabled={busy} onClick={() => stop(run)}>중지</button>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}

export default ExperimentRunsPage
