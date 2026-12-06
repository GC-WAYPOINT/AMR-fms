import { useCallback, useEffect, useState } from 'react'
import { request } from './api.js'
import AiSectionNav from './AiSectionNav.jsx'
import './AdminPages.css'

function DatasetsPage() {
  const [datasets, setDatasets] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const loadDatasets = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const result = await request('/ai/datasets')
      setDatasets(result.datasets)
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { loadDatasets() }, [loadDatasets])

  return (
    <div className="admin-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">AI ADMINISTRATION</p>
          <h1>데이터셋 조회</h1>
          <p>원천 실행, seed 분할, 테이블별 샘플 수와 특징 목록을 manifest 기준으로 확인합니다.</p>
        </div>
        <button className="button button-secondary" disabled={loading} onClick={loadDatasets}>새로고침</button>
      </div>
      <AiSectionNav active="/ai/datasets" />
      {error && <p className="feedback error" role="alert">{error}</p>}

      {loading && !datasets.length ? <p className="empty-state">데이터셋을 불러오는 중입니다…</p>
        : !datasets.length ? <section className="admin-panel"><p className="empty-state">등록된 데이터셋 manifest가 없습니다.</p></section>
          : <div className="dataset-grid">
            {datasets.map((dataset) => (
              <article className="dataset-card" key={dataset.version}>
                <header>
                  <div><p className="eyebrow">DATASET</p><h3>{dataset.version}</h3></div>
                  <span className={`status-chip status-${dataset.valid ? 'valid' : 'invalid'}`}>{dataset.valid ? '검증됨' : '오류'}</span>
                </header>
                <dl className="key-values">
                  <dt>SHA-256</dt><dd title={dataset.sha256}>{dataset.sha256?.slice(0, 16) || '—'}</dd>
                  <dt>특징 버전</dt><dd>{dataset.feature_version || '—'}</dd>
                  <dt>원천 실행</dt><dd>{dataset.runs?.length || 0}건</dd>
                  <dt>제외 실행</dt><dd>{dataset.excluded?.length || 0}건</dd>
                  <dt>분할</dt><dd>{Object.entries(dataset.split_counts || {}).map(([name, count]) => `${name} ${count}`).join(' · ') || '—'}</dd>
                  <dt>seed</dt><dd>{Object.entries(dataset.seeds || {}).map(([name, values]) => `${name} [${values.join(', ')}]`).join(' · ') || '—'}</dd>
                </dl>
                {dataset.error && <p className="feedback error">{dataset.error}</p>}
                {Object.entries(dataset.tables || {}).map(([name, meta]) => (
                  <div className="result-box" key={name}>
                    <h3>{name} <span className="count">{meta.rows ?? meta.samples ?? 0}</span></h3>
                    <small className="muted">train {meta.train ?? 0} · val {meta.val ?? 0}</small>
                    <ul>
                      {(meta.features || []).map((feature) => <li key={feature}>{feature}</li>)}
                      {!meta.features?.length && <li>이전 manifest에는 특징 목록이 없습니다.</li>}
                    </ul>
                  </div>
                ))}
              </article>
            ))}
          </div>}
    </div>
  )
}

export default DatasetsPage
