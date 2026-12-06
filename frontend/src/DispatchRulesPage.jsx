import { useCallback, useEffect, useState } from 'react'
import { request } from './api.js'
import { SitePicker, fmtTime, useSite } from './site.jsx'
import './UsersPage.css'
import './AdminTools.css'
import './OpsPages.css'

// 정책 설정 (SC-A09): 할당·트래픽 정책 (FR-A-12 · API-080·081)과 운영 규칙 (FR-A-23 · API-084·085). 관리자.
const STRATEGY_FIELDS = [
  { key: 'allocator', label: '할당 전략', options: ['GREEDY', 'COST', 'OPT'] },
  { key: 'integrated_cost', label: '통합 비용 (예약 대기 시험 계산)', bool: true },
  { key: 'topk', label: '후보 로봇 수', min: 1, max: 10, step: 1 },
  { key: 'dry_run_budget_ms', label: '시험 계산 예산 (ms)', min: 50, max: 5000, step: 10 },
  { key: 'use_ai_congestion', label: 'AI 혼잡 예측 반영', bool: true },
  { key: 'congestion_lambda', label: '혼잡 가중 λ', min: 0, max: 10, step: 0.1 },
  { key: 'exclude_anomaly_robots', label: '이상 로봇 배정 제외', bool: true },
  { key: 'traffic_control', label: '교통 제어', options: ['ZONE', 'RESERVATION', 'NONE'] },
  { key: 'lookahead_nodes', label: '연속 통행권 노드 수', min: 1, max: 5, step: 1 },
  { key: 'safety_margin_sec', label: '예약 안전 여유 (초)', min: 0, max: 3, step: 0.1 },
  { key: 'deadlock_check_sec', label: '교착 확인 주기 (초)', min: 1, max: 10, step: 1 },
  { key: 'deadlock_alert_sec', label: '교착 경보 지연 (초)', min: 5, max: 600, step: 1 },
]
const WEIGHT_LABELS = { travel: '이동', wait: '대기', battery: '배터리', congestion: '혼잡', due: '납기' }
const DISPATCH_FIELDS = [
  { key: 'on_predecessor_failed', label: '선행 작업 최종 실패 시', options: ['HOLD', 'CASCADE_CANCEL'],
    names: { HOLD: '운영자 확인 (보류)', CASCADE_CANCEL: '후속 작업 연쇄 취소' } },
  { key: 'opt_period_sec', label: 'OPT 재계산 주기 (초)', min: 2, max: 30, step: 1 },
  { key: 'opt_limit_sec', label: 'OPT 계산 한도 (초)', min: 0.2, max: 3, step: 0.1 },
  { key: 'preassign', label: '다음 작업 사전 배정', bool: true },
  { key: 'reassign_threshold_pct', label: '재배치 기준 비용 개선 (%)', min: 5, max: 50, step: 1 },
  { key: 'reassign_max', label: '작업당 재배치 최대', min: 0, max: 5, step: 1 },
  { key: 'reassign_lock_sec', label: '출발 직전 재배치 금지 (초)', min: 0, max: 10, step: 0.5 },
  { key: 'default_max_inbound', label: '스테이션 동시 접근 상한 기본', min: 1, max: 5, step: 1 },
  { key: 'pending_retry_sec', label: '대기 미션 재분해 주기 (초)', min: 5, max: 60, step: 1 },
]

function Field({ spec, value, onChange }) {
  if (spec.bool) {
    return (
      <label className="field check-field">
        <input type="checkbox" checked={!!value} onChange={(e) => onChange(e.target.checked)} />
        <span>{spec.label}</span>
      </label>
    )
  }
  if (spec.options) {
    return (
      <label className="field">
        <span>{spec.label}</span>
        <select value={value ?? ''} onChange={(e) => onChange(e.target.value)}>
          {spec.options.map((o) => <option key={o} value={o}>{spec.names?.[o] || o}</option>)}
        </select>
      </label>
    )
  }
  return (
    <label className="field">
      <span>{spec.label} <small className="muted">{spec.min}~{spec.max}</small></span>
      <input type="number" min={spec.min} max={spec.max} step={spec.step} value={value ?? ''}
        onChange={(e) => onChange(e.target.value === '' ? '' : Number(e.target.value))} required />
    </label>
  )
}

function changed(fields, current, saved) {
  const out = {}
  for (const f of fields) if (current[f.key] !== saved[f.key]) out[f.key] = current[f.key]
  return out
}

function DispatchRulesPage() {
  const { sites, site, setSite, error: siteError } = useSite()
  const [dispatch, setDispatch] = useState(null)
  const [dispatchSaved, setDispatchSaved] = useState(null)
  const [strategy, setStrategy] = useState(null)
  const [strategySaved, setStrategySaved] = useState(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const load = useCallback(async () => {
    if (!site) return
    try {
      const [d, s] = await Promise.all([
        request(`/sites/${encodeURIComponent(site)}/config/dispatch`),
        request(`/sites/${encodeURIComponent(site)}/config/strategy`),
      ])
      setDispatch(d); setDispatchSaved(d); setStrategy(s); setStrategySaved(s)
    } catch (err) {
      setError(err.message)
    }
  }, [site])

  useEffect(() => { load() }, [load])

  async function save(kind, event) {
    event.preventDefault()
    setError(''); setNotice('')
    let body
    if (kind === 'dispatch') body = changed(DISPATCH_FIELDS, dispatch, dispatchSaved)
    else {
      body = changed(STRATEGY_FIELDS, strategy, strategySaved)
      const w = {}
      for (const k of Object.keys(WEIGHT_LABELS)) if (strategy.weights?.[k] !== strategySaved.weights?.[k]) w[k] = strategy.weights[k]
      if (Object.keys(w).length) body.weights = w
    }
    if (!Object.keys(body).length) { setNotice('바뀐 항목이 없습니다.'); return }
    try {
      await request(`/sites/${encodeURIComponent(site)}/config/${kind}`, { method: 'PUT', body: JSON.stringify(body) })
      setNotice(`${kind === 'dispatch' ? '운영 규칙' : '할당·트래픽 정책'}을 저장했습니다 (${Object.keys(body).join(', ')}).`)
      await load()
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className="users-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">POLICY · SC-A09</p>
          <h1>정책 · 운영 규칙</h1>
          <p>할당 전략·가중치·교통 제어와 실패 처리·재계산 주기를 현장별로 바꿉니다. 바꿀 때마다 이력이 남습니다.</p>
        </div>
        <SitePicker sites={sites} site={site} setSite={setSite} />
      </div>
      {(error || siteError) && <p className="feedback error" role="alert">{error || siteError}</p>}
      {notice && <p className="feedback success" role="status">{notice}</p>}

      {strategy && (
        <form className="panel user-form" onSubmit={(e) => save('strategy', e)}>
          <div className="section-heading">
            <div><p className="eyebrow">API-080·081</p><h2>할당 · 트래픽 정책</h2></div>
            <small className="muted">마지막 변경 {fmtTime(strategy.updated_at)}</small>
          </div>
          <div className="form-grid">
            {STRATEGY_FIELDS.map((f) => (
              <Field key={f.key} spec={f} value={strategy[f.key]} onChange={(v) => setStrategy({ ...strategy, [f.key]: v })} />
            ))}
          </div>
          <p className="eyebrow">가중치 (0~10)</p>
          <div className="form-grid">
            {Object.entries(WEIGHT_LABELS).map(([k, label]) => (
              <Field key={k} spec={{ key: k, label, min: 0, max: 10, step: 0.1 }} value={strategy.weights?.[k]}
                onChange={(v) => setStrategy({ ...strategy, weights: { ...strategy.weights, [k]: v } })} />
            ))}
          </div>
          <div className="form-actions"><button className="button button-primary">정책 저장</button></div>
        </form>
      )}

      {dispatch && (
        <form className="panel user-form" onSubmit={(e) => save('dispatch', e)}>
          <div className="section-heading">
            <div><p className="eyebrow">API-084·085</p><h2>운영 규칙</h2></div>
            <small className="muted">마지막 변경 {fmtTime(dispatch.updated_at)}</small>
          </div>
          <div className="form-grid">
            {DISPATCH_FIELDS.map((f) => (
              <Field key={f.key} spec={f} value={dispatch[f.key]} onChange={(v) => setDispatch({ ...dispatch, [f.key]: v })} />
            ))}
          </div>
          <p className="hint">사전 배정·재배치·OPT 값은 저장만 되고 해당 기능이 들어오면 적용됩니다.</p>
          <div className="form-actions"><button className="button button-primary">운영 규칙 저장</button></div>
        </form>
      )}
    </div>
  )
}

export default DispatchRulesPage
