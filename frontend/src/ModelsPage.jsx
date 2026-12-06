import { useCallback, useEffect, useMemo, useState } from 'react'
import { request } from './api.js'
import AiSectionNav from './AiSectionNav.jsx'
import './AdminPages.css'

const KIND_LABELS = { congestion: '혼잡 예측', battery: '배터리 예측', anomaly: '이상 탐지' }

function metricText(value) {
  if (typeof value === 'number') return Number.isInteger(value) ? String(value) : value.toFixed(4)
  if (value == null) return '—'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}

function curvePoints(history) {
  if (!Array.isArray(history)) return []
  return history.map((entry, index) => {
    if (typeof entry === 'number') return [index + 1, entry]
    const value = entry?.val_loss ?? entry?.loss ?? entry?.value
    return typeof value === 'number' ? [entry.epoch ?? index + 1, value] : null
  }).filter(Boolean)
}

function CurveChart({ history }) {
  const points = curvePoints(history)
  if (points.length < 2) return <p className="empty-state">표시할 학습 곡선이 없습니다.</p>
  const width = 760
  const height = 260
  const pad = 38
  const xs = points.map(([x]) => x)
  const ys = points.map(([, y]) => y)
  const minX = Math.min(...xs)
  const maxX = Math.max(...xs)
  const minY = Math.min(...ys)
  const maxY = Math.max(...ys)
  const px = (value) => pad + ((value - minX) / (maxX - minX || 1)) * (width - pad * 2)
  const py = (value) => height - pad - ((value - minY) / (maxY - minY || 1)) * (height - pad * 2)
  const path = points.map(([x, y], index) => `${index ? 'L' : 'M'} ${px(x)} ${py(y)}`).join(' ')

  return (
    <div className="chart-scroll">
      <svg className="curve-chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="학습 손실 곡선">
        <line x1={pad} y1={height - pad} x2={width - pad} y2={height - pad} stroke="#ccd5df" />
        <line x1={pad} y1={pad} x2={pad} y2={height - pad} stroke="#ccd5df" />
        <path d={path} fill="none" stroke="#315f94" strokeWidth="3" />
        <text x={pad} y={height - 12} fontSize="12" fill="#647286">epoch {minX}</text>
        <text x={width - pad} y={height - 12} textAnchor="end" fontSize="12" fill="#647286">epoch {maxX}</text>
        <text x={pad + 4} y={pad - 8} fontSize="12" fill="#647286">{maxY.toFixed(4)}</text>
        <text x={pad + 4} y={height - pad - 7} fontSize="12" fill="#647286">{minY.toFixed(4)}</text>
      </svg>
    </div>
  )
}

function ModelsPage() {
  const [models, setModels] = useState([])
  const [kind, setKind] = useState('')
  const [mapId, setMapId] = useState('')
  const [comparison, setComparison] = useState(null)
  const [selectedId, setSelectedId] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const loadModels = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const result = await request('/ai/models')
      setModels(result.models)
      setKind((current) => current || result.models[0]?.kind || '')
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { loadModels() }, [loadModels])

  const loadComparison = useCallback(async () => {
    if (!kind) return
    const query = new URLSearchParams({ kind })
    if (mapId) query.set('map_id', mapId)
    setLoading(true)
    setError('')
    try {
      const result = await request(`/ai/models/compare?${query}`)
      setComparison(result)
      setSelectedId((current) => result.models.some((model) => model.id === current)
        ? current : result.models[0]?.id || '')
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }, [kind, mapId])

  useEffect(() => { loadComparison() }, [loadComparison])

  const kinds = useMemo(() => [...new Set(models.map((model) => model.kind))], [models])
  const maps = useMemo(() => [...new Set(models.filter((model) => model.kind === kind)
    .map((model) => model.map_id).filter(Boolean))], [models, kind])
  const selected = comparison?.models.find((model) => model.id === selectedId)

  async function updateRegistry(path, body, message) {
    setLoading(true)
    setError('')
    setNotice('')
    try {
      await request(path, {
        method: 'POST',
        body: body === undefined ? undefined : JSON.stringify(body),
      })
      setNotice(message)
      await loadModels()
      await loadComparison()
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="admin-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">AI ADMINISTRATION</p>
          <h1>모델 성능 이력</h1>
          <p>모델 버전별 데이터셋, 하이퍼파라미터, 평가 지표와 학습 곡선을 비교합니다.</p>
        </div>
      </div>
      <AiSectionNav active="/ai/models" />
      {error && <p className="feedback error" role="alert">{error}</p>}
      {notice && <p className="feedback success" role="status">{notice}</p>}

      <section className="admin-panel">
        <div className="admin-toolbar">
          <div className="inline-fields">
            <label className="compact-field">모델 종류
              <select value={kind} onChange={(event) => { setKind(event.target.value); setMapId('') }}>
                {kinds.map((value) => <option key={value} value={value}>{KIND_LABELS[value] || value}</option>)}
              </select>
            </label>
            <label className="compact-field">맵
              <select value={mapId} onChange={(event) => setMapId(event.target.value)}>
                <option value="">전체 맵</option>
                {maps.map((value) => <option key={value} value={value}>{value}</option>)}
              </select>
            </label>
          </div>
          <div className="admin-actions">
            <button className="button button-secondary" disabled={loading}
              onClick={() => updateRegistry('/ai/models/reload', undefined, '모델 폴더를 다시 검색했습니다.')}>모델 다시 검색</button>
            <button className="button button-secondary" onClick={loadModels} disabled={loading}>새로고침</button>
          </div>
        </div>

        {loading && !comparison ? <p className="empty-state">모델 이력을 불러오는 중입니다…</p>
          : !comparison?.models.length ? <p className="empty-state">조건에 맞는 모델 이력이 없습니다.</p>
            : <div className="table-scroll">
              <table>
                <thead><tr><th>버전</th><th>맵</th><th>데이터셋</th>{comparison.metrics.map((metric) => <th key={metric}>{metric}</th>)}<th>상태</th></tr></thead>
                <tbody>
                  {comparison.models.map((model) => (
                    <tr key={model.id} onClick={() => setSelectedId(model.id)} style={{ cursor: 'pointer' }}>
                      <td><strong>{model.version || model.id}</strong><small className="subtext">{model.id}</small></td>
                      <td>{model.map_id || '공통'}</td>
                      <td>{model.dataset?.version || model.dataset?.sha256?.slice(0, 12) || '—'}</td>
                      {comparison.metrics.map((metric) => <td key={metric}>{metricText(model.metrics?.[metric])}</td>)}
                      <td><span className={`status-chip ${model.active ? 'status-valid' : ''}`}>{model.active ? '활성' : model.accepted ? '채택' : '비채택'}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>}
      </section>

      {selected && (
        <section className="admin-panel">
          <div className="section-heading">
            <div><p className="eyebrow">MODEL DETAIL</p><h2>{selected.version || selected.id} 학습 정보</h2></div>
            <div className="inline-fields">
              <label className="compact-field">비교 모델
                <select value={selectedId} onChange={(event) => setSelectedId(event.target.value)}>
                  {comparison.models.map((model) => <option key={model.id} value={model.id}>{model.version || model.id}</option>)}
                </select>
              </label>
              <div className="admin-actions model-actions">
                <button className="button button-primary" disabled={loading || selected.active || !selected.accepted || selected.artifact !== 'joblib'}
                  title={selected.artifact !== 'joblib' ? '현재 FMS 추론에는 joblib 모델만 활성화할 수 있습니다.' : ''}
                  onClick={() => updateRegistry('/ai/models/activate', { model_id: selected.id }, `${selected.version || selected.id} 모델을 활성화했습니다.`)}>활성화</button>
                <button className="button button-secondary" disabled={loading}
                  onClick={() => updateRegistry('/ai/models/rollback', { kind, map_id: selected.map_id || null }, `${KIND_LABELS[kind] || kind} 모델을 이전 버전으로 롤백했습니다.`)}>이전 버전 롤백</button>
              </div>
            </div>
          </div>
          <div className="summary-grid">
            {Object.entries(selected.params || {}).slice(0, 8).map(([name, value]) => (
              <div className="metric-card" key={name}><small>{name}</small><strong>{metricText(value)}</strong></div>
            ))}
          </div>
          <h3>학습 곡선</h3>
          <CurveChart history={selected.training_curve} />
        </section>
      )}
    </div>
  )
}

export default ModelsPage
