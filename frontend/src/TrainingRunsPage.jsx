import { useCallback, useEffect, useState } from 'react'
import { request } from './api.js'
import AiSectionNav from './AiSectionNav.jsx'
import './AdminPages.css'

const STATUS_LABELS = {
  running: '실행 중',
  preempted: '중단됨',
  succeeded: '완료',
  failed: '실패',
}

const KIND_LABELS = { congestion: '혼잡', battery: '배터리', anomaly: '이상 탐지' }

function dateText(value) {
  return value ? new Date(value).toLocaleString('ko-KR') : '—'
}

function TrainingRunsPage() {
  const [runs, setRuns] = useState([])
  const [kind, setKind] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const loadRuns = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const query = kind ? `?kind=${encodeURIComponent(kind)}` : ''
      const result = await request(`/ai/training-runs${query}`)
      setRuns(result.runs)
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }, [kind])

  useEffect(() => { loadRuns() }, [loadRuns])

  async function cleanup() {
    setLoading(true)
    setError('')
    setNotice('')
    try {
      const result = await request('/ai/training-runs/cleanup', { method: 'POST' })
      setNotice(result.count ? `멈춘 실행 ${result.count}건을 실패로 정리했습니다.` : '정리할 멈춘 실행이 없습니다.')
      await loadRuns()
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  const running = runs.filter((run) => run.status === 'running').length
  const succeeded = runs.filter((run) => run.status === 'succeeded').length
  const failed = runs.filter((run) => run.status === 'failed').length

  return (
    <div className="admin-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">AI ADMINISTRATION</p>
          <h1>학습 실행 이력</h1>
          <p>학습 실행의 epoch 진행률, 결과 지표, 오류 메시지를 확인하고 멈춘 실행을 정리합니다.</p>
        </div>
      </div>
      <AiSectionNav active="/ai/training" />
      {error && <p className="feedback error" role="alert">{error}</p>}
      {notice && <p className="feedback success" role="status">{notice}</p>}

      <div className="summary-grid">
        <div className="metric-card"><small>전체 실행</small><strong>{runs.length}</strong></div>
        <div className="metric-card"><small>실행 중</small><strong>{running}</strong></div>
        <div className="metric-card"><small>완료</small><strong>{succeeded}</strong></div>
        <div className="metric-card"><small>실패</small><strong>{failed}</strong></div>
      </div>

      <section className="admin-panel">
        <div className="admin-toolbar">
          <label className="compact-field">모델 종류
            <select value={kind} onChange={(event) => setKind(event.target.value)}>
              <option value="">전체</option>
              {Object.entries(KIND_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <div className="admin-actions">
            <button className="button button-secondary" disabled={loading} onClick={cleanup}>멈춘 실행 정리</button>
            <button className="button button-secondary" disabled={loading} onClick={loadRuns}>새로고침</button>
          </div>
        </div>

        {loading && !runs.length ? <p className="empty-state">학습 실행을 불러오는 중입니다…</p>
          : !runs.length ? <p className="empty-state">학습 실행 이력이 없습니다.</p>
            : <div className="table-scroll">
              <table>
                <thead><tr><th>실행</th><th>종류</th><th>상태</th><th>진행</th><th>최근 지표</th><th>시작/종료</th></tr></thead>
                <tbody>
                  {runs.map((run) => (
                    <tr key={run.id}>
                      <td><strong>{run.model_name}</strong><small className="subtext">{run.id} · {run.dataset_sha256?.slice(0, 12)}</small></td>
                      <td>{KIND_LABELS[run.kind] || run.kind}</td>
                      <td><span className={`status-chip status-${run.status}`}>{STATUS_LABELS[run.status] || run.status}</span>
                        {run.message && <small className="subtext">{run.message}</small>}</td>
                      <td><div className="progress-track"><span style={{ width: `${Math.max(0, Math.min(100, run.progress * 100))}%` }} /></div>
                        <small className="subtext">{run.epoch} / {run.total_epochs} epoch</small></td>
                      <td>{Object.entries(run.metrics || {}).slice(0, 3).map(([name, value]) => (
                        <small className="subtext" key={name}>{name}: {typeof value === 'number' ? value.toFixed(4) : String(value)}</small>
                      ))}</td>
                      <td>{dateText(run.created_at)}<small className="subtext">{run.finished_at ? `종료 ${dateText(run.finished_at)}` : `갱신 ${dateText(run.updated_at)}`}</small></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>}
      </section>
    </div>
  )
}

export default TrainingRunsPage
