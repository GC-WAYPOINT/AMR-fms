import { useEffect, useState } from 'react'
import { request } from './api.js'
import AiSectionNav from './AiSectionNav.jsx'
import './AdminPages.css'

const SAMPLE_EXAMPLE = JSON.stringify([
  {
    candidates: [
      { robot_id: 'AMR-001', distance_m: 12, floors: 1, battery: 72, expected_wait_s: 4, actual_duration_s: 38 },
      { robot_id: 'AMR-002', distance_m: 8, floors: 2, battery: 90, expected_wait_s: 2, actual_duration_s: 61 },
    ],
  },
], null, 2)

function PolicyPage() {
  const [sites, setSites] = useState([])
  const [site, setSite] = useState('')
  const [weights, setWeights] = useState(null)
  const [samples, setSamples] = useState(SAMPLE_EXAMPLE)
  const [recommendation, setRecommendation] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    request('/sites')
      .then((items) => {
        setSites(items)
        if (items.length) setSite(items[0].site_id)
      })
      .catch((err) => setError(err.message))
  }, [])

  useEffect(() => {
    if (!site) return
    setError('')
    request(`/ai/sites/${encodeURIComponent(site)}/assignment-policy`)
      .then(setWeights)
      .catch((err) => setError(err.message))
  }, [site])

  function updateWeight(name, value) {
    setWeights((current) => ({ ...current, [name]: Number(value) }))
  }

  async function tune() {
    setLoading(true)
    setError('')
    setNotice('')
    try {
      const parsed = JSON.parse(samples)
      const result = await request(`/ai/sites/${encodeURIComponent(site)}/assignment-policy/tune`, {
        method: 'POST',
        body: JSON.stringify({ samples: parsed }),
      })
      setRecommendation(result)
      setNotice(`${result.searched}개 조합을 비교해 추천값을 계산했습니다.`)
    } catch (err) {
      setError(err instanceof SyntaxError ? '샘플 JSON 형식을 확인하세요.' : err.message)
    } finally {
      setLoading(false)
    }
  }

  async function apply(nextWeights = weights) {
    setLoading(true)
    setError('')
    setNotice('')
    try {
      const result = await request(`/ai/sites/${encodeURIComponent(site)}/assignment-policy`, {
        method: 'PUT',
        body: JSON.stringify(nextWeights),
      })
      setWeights(result)
      setNotice('현장 배정 정책에 가중치를 적용했습니다.')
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
          <h1>정책 가중치 튜닝</h1>
          <p>튜닝 seed의 후보별 실제 수행 시간을 비교해 배정 가중치를 추천하고 현장에 적용합니다.</p>
        </div>
      </div>
      <AiSectionNav active="/ai/policy" />

      {error && <p className="feedback error" role="alert">{error}</p>}
      {notice && <p className="feedback success" role="status">{notice}</p>}

      <section className="admin-panel">
        <div className="admin-toolbar">
          <div>
            <p className="eyebrow">CURRENT POLICY</p>
            <h2>현장 배정 가중치</h2>
          </div>
          <label className="compact-field">
            현장
            <select value={site} onChange={(event) => setSite(event.target.value)}>
              {sites.map((item) => <option key={item.site_id} value={item.site_id}>{item.name || item.site_id}</option>)}
            </select>
          </label>
        </div>

        {sites.length === 0 ? (
          <p className="empty-state">등록된 현장이 없습니다.</p>
        ) : weights && (
          <>
            <div className="weight-grid">
              <label className="compact-field">층 이동 페널티
                <input type="number" min="0" step="0.1" value={weights.floor_penalty}
                  onChange={(event) => updateWeight('floor_penalty', event.target.value)} />
              </label>
              <label className="compact-field">배터리 가중치
                <input type="number" min="0" step="0.01" value={weights.battery_weight}
                  onChange={(event) => updateWeight('battery_weight', event.target.value)} />
              </label>
              <label className="compact-field">예상 대기 가중치
                <input type="number" min="0" step="0.01" value={weights.wait_weight}
                  onChange={(event) => updateWeight('wait_weight', event.target.value)} />
              </label>
            </div>
            <div className="admin-actions">
              <button className="button button-primary" disabled={loading} onClick={() => apply()}>현재 값 적용</button>
            </div>
          </>
        )}
      </section>

      <section className="admin-panel">
        <div className="section-heading">
          <div>
            <p className="eyebrow">GRID SEARCH</p>
            <h2>튜닝 샘플</h2>
          </div>
        </div>
        <p className="muted">각 샘플에는 같은 작업의 후보 로봇 2대 이상과 실제 수행 시간이 필요합니다.</p>
        <textarea className="json-field" aria-label="튜닝 샘플 JSON" value={samples}
          onChange={(event) => setSamples(event.target.value)} spellCheck="false" />
        <div className="admin-actions">
          <button className="button button-secondary" disabled={!site || loading} onClick={tune}>추천값 계산</button>
        </div>

        {recommendation && (
          <div className="result-box">
            <h3>추천 결과</h3>
            <div className="summary-grid">
              <div className="metric-card"><small>층 이동 페널티</small><strong>{recommendation.recommendation.floor_penalty}</strong></div>
              <div className="metric-card"><small>배터리 가중치</small><strong>{recommendation.recommendation.battery_weight}</strong></div>
              <div className="metric-card"><small>대기 가중치</small><strong>{recommendation.recommendation.wait_weight}</strong></div>
              <div className="metric-card"><small>평균 regret 개선</small><strong>{recommendation.improvement_s.toFixed(3)}초</strong></div>
            </div>
            <div className="admin-actions">
              <button className="button button-primary" disabled={loading}
                onClick={() => apply(recommendation.recommendation)}>추천값 적용</button>
            </div>
          </div>
        )}
      </section>
    </div>
  )
}

export default PolicyPage
