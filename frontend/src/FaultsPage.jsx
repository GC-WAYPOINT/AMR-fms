import { useCallback, useEffect, useMemo, useState } from 'react'
import { request } from './api.js'
import './UsersPage.css'
import './AdminTools.css'

// 장애 주입 화면 (SC-A16, FR-A-22, API-067). 시험용이며 관리자만 쓴다.
const FAULTS = {
  SPEED_DEGRADE: {
    label: '속도 저하',
    params: [{ key: 'factor', label: '목표 속도 배율', min: 0.05, max: 1, step: 0.05, value: 0.6 }],
  },
  BATTERY_DRAIN: {
    label: '배터리 급소모',
    params: [{ key: 'factor', label: '소모 배율', min: 1, max: 20, step: 0.5, value: 3 }],
  },
  POSE_NOISE: {
    label: '위치 튐',
    params: [{ key: 'sigma', label: '위치 잡음 σ (m)', min: 0, max: 5, step: 0.05, value: 0.3 }],
  },
  STALL: {
    label: '정체',
    params: [
      { key: 'prob', label: '초당 멈춤 확률', min: 0, max: 1, step: 0.05, value: 0.1 },
      { key: 'stall_sec', label: '한 번 멈추는 시간 (초)', min: 0.5, max: 60, step: 0.5, value: 2 },
    ],
  },
  FATAL: { label: 'FATAL', params: [] },
}
const GRADUAL_COMMON = [
  { key: 'ramp_sec', label: '램프 (초)', min: 0, max: 3600, step: 1, value: 60 },
  { key: 'duration_sec', label: '지속 (초, 0 = 해제할 때까지)', min: 0, max: 86400, step: 1, value: 120 },
]

function defaultsFor(fault) {
  const out = {}
  for (const p of [...FAULTS[fault].params, ...(fault === 'FATAL' ? [] : GRADUAL_COMMON)]) out[p.key] = p.value
  if (fault === 'FATAL') out.error_type = 'INJECTED_FATAL'
  return out
}

function describe(fault) {
  const p = fault.params || {}
  const parts = []
  if (p.factor !== undefined) parts.push(`배율 ${p.factor}`)
  if (p.sigma !== undefined) parts.push(`σ ${p.sigma} m`)
  if (p.prob !== undefined) parts.push(`확률 ${p.prob} · ${p.stall_sec}초`)
  if (p.ramp_sec) parts.push(`램프 ${p.ramp_sec}초`)
  return parts.join(' · ')
}

function FaultsPage() {
  const [robots, setRobots] = useState([])
  const [active, setActive] = useState([])
  const [robotId, setRobotId] = useState('')
  const [fault, setFault] = useState('SPEED_DEGRADE')
  const [values, setValues] = useState(() => defaultsFor('SPEED_DEGRADE'))
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      const [fleet, faults] = await Promise.all([request('/robots'), request('/robots/faults')])
      setRobots(fleet.robots)
      setActive(faults.faults)
    } catch (err) {
      setError(err.message)
    }
  }, [])

  useEffect(() => {
    load()
    const timer = setInterval(load, 2000)
    return () => clearInterval(timer)
  }, [load])

  const online = useMemo(() => robots.filter((r) => r.liveness === 'ONLINE'), [robots])
  const selected = robots.find((r) => r.robot_id === robotId)

  function chooseFault(next) {
    setFault(next)
    setValues(defaultsFor(next))
  }

  async function send(robot, body, message) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const result = await request(`/robots/${encodeURIComponent(robot)}/faults`, {
        method: 'POST',
        body: JSON.stringify(body),
      })
      setNotice(message(result))
      await load()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function inject(event) {
    event.preventDefault()
    if (!selected || selected.liveness !== 'ONLINE') {
      setError('연결되지 않은 로봇입니다. ONLINE 로봇을 선택하세요.')   // MSG-132
      return
    }
    // MSG-131: 주입 확인
    if (!window.confirm(`${robotId} 에 ${FAULTS[fault].label}(${fault}) 장애를 주입할까요?\n시험용 기능이며, 주입·해제 시각은 AI 평가 라벨로 기록됩니다.`)) return
    const body = { fault }
    for (const [key, value] of Object.entries(values)) {
      if (key === 'error_type') body.error_type = value.trim() || undefined
      else if (key === 'duration_sec' && Number(value) === 0) continue
      else body[key] = Number(value)
    }
    await send(robotId, body, (r) => `${robotId} 에 ${fault} 를 주입했습니다 (${r.fault_id}).`)
  }

  async function clear(item) {
    await send(item.robot_id, { fault: 'CLEAR', target: item.fault },
      (r) => `${item.robot_id} 의 ${item.fault} 를 해제했습니다 (${r.cleared.join(', ') || '진행 중 없음'}).`)
  }

  const fields = [...FAULTS[fault].params, ...(fault === 'FATAL' ? [] : GRADUAL_COMMON)]

  return (
    <div className="users-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">TEST TOOLS</p>
          <h1>장애 주입</h1>
          <p>시험용으로 로봇 시뮬레이터에 장애를 주입하고 해제합니다. 점진 이상은 로봇 상태에 표시되지 않습니다.</p>
        </div>
      </div>

      {error && <p className="feedback error" role="alert">{error}</p>}
      {notice && <p className="feedback success" role="status">{notice}</p>}

      <form className="panel user-form" onSubmit={inject}>
        <div className="section-heading">
          <div>
            <p className="eyebrow">INJECT</p>
            <h2>새 주입</h2>
          </div>
        </div>
        <div className="form-grid">
          <label className="field">
            <span>대상 로봇</span>
            <select value={robotId} onChange={(e) => setRobotId(e.target.value)} required>
              <option value="">로봇 선택 (ONLINE {online.length}대)</option>
              {robots.map((r) => (
                <option key={r.robot_id} value={r.robot_id} disabled={r.liveness !== 'ONLINE'}>
                  {r.robot_id}{r.liveness !== 'ONLINE' ? ` (${r.liveness})` : ''}
                </option>
              ))}
            </select>
          </label>
        </div>
        <fieldset className="choice-row">
          <legend>유형</legend>
          {Object.entries(FAULTS).map(([key, spec]) => (
            <label key={key} className={`choice ${fault === key ? 'is-selected' : ''}`}>
              <input type="radio" name="fault" value={key} checked={fault === key} onChange={() => chooseFault(key)} />
              <span>{spec.label}</span>
              <small>{key}</small>
            </label>
          ))}
        </fieldset>
        <div className="form-grid">
          {fields.map((p) => (
            <label key={p.key} className="field">
              <span>{p.label}</span>
              <input type="number" min={p.min} max={p.max} step={p.step} required value={values[p.key]}
                onChange={(e) => setValues({ ...values, [p.key]: e.target.value })} />
            </label>
          ))}
          {fault === 'FATAL' && (
            <label className="field">
              <span>오류 유형 문자열</span>
              <input maxLength="64" value={values.error_type}
                onChange={(e) => setValues({ ...values, error_type: e.target.value })} />
            </label>
          )}
        </div>
        {fault === 'FATAL' && (
          <p className="hint">FATAL 은 진행 중 오더를 폐기하고 로봇을 오류 상태로 만듭니다. 해제는 로봇 상세의 오류 해제(RESET_ERROR)로 합니다.</p>
        )}
        <div className="form-actions">
          <button className="button button-primary" disabled={busy || !robotId}>주입</button>
        </div>
      </form>

      <section className="panel table-panel">
        <div className="section-heading table-heading">
          <div>
            <p className="eyebrow">ACTIVE</p>
            <h2>진행 중 주입 <span className="count">{active.length}</span></h2>
          </div>
        </div>
        {active.length === 0 ? (
          <p className="empty-state">진행 중인 점진 이상 주입이 없습니다.</p>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr><th>주입 ID</th><th>로봇</th><th>유형</th><th>파라미터</th><th>남은 시간</th><th></th></tr>
              </thead>
              <tbody>
                {active.map((item) => (
                  <tr key={item.fault_id}>
                    <td><code>{item.fault_id}</code></td>
                    <td><strong>{item.robot_id}</strong></td>
                    <td>{FAULTS[item.fault]?.label} <small className="subtext">{item.fault}</small></td>
                    <td>{describe(item)}</td>
                    <td>{item.remaining_sec == null ? '해제할 때까지' : `${Math.ceil(item.remaining_sec)}초`}</td>
                    <td>
                      <button className="text-button danger-text" disabled={busy} onClick={() => clear(item)}>해제</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}

export default FaultsPage
