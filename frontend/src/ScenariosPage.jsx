import { useCallback, useEffect, useMemo, useState } from 'react'
import { dump, load } from 'js-yaml'
import { request } from './api.js'
import './UsersPage.css'
import './AdminTools.css'

// 실험 시나리오 관리 (SC-A12, FR-A-18, API-130~133·139). 시나리오 원본은 YAML 이고 폼은 그 일부를 편하게 고치는 도구다.
// 폼을 고치면 YAML 을 다시 쓴다 (js-yaml dump — 주석과 키 순서 일부는 사라진다). YAML 을 고치면 폼이 따라온다.
const TEMPLATE = `name: cond4-r10
site_id: exp
map_id: floor-1
robots: 10
duration_sec: 900
warmup_sec: 60
seeds: [901, 902, 903]
allocator: COST
traffic_control: RESERVATION
ai: {congestion: true, battery: true}
missions:
  arrival: poisson
  rate_per_hour: 60
  mix: {SUPPLY: 0.5, RETRIEVE: 0.25, RETURN: 0.15, EXCHANGE: 0.1}
  due_sec: [300, 900]
robot: {speed_noise: 0.05}
`
const ALLOCATORS = ['GREEDY', 'COST', 'OPT']
const TRAFFIC = ['NONE', 'ZONE', 'RESERVATION']
const ARRIVALS = ['poisson', 'uniform', 'fixed']
const MIX = ['SUPPLY', 'RETRIEVE', 'RETURN', 'EXCHANGE']

function parse(text) {
  try {
    const data = load(text)
    return data && typeof data === 'object' && !Array.isArray(data) ? { data } : { error: '최상위는 키: 값 묶음이어야 합니다' }
  } catch (err) {
    return { error: `${err.mark ? `${err.mark.line + 1}번째 줄: ` : ''}${err.reason || err.message}` }
  }
}

function setPath(data, path, value) {
  const next = structuredClone(data)
  let node = next
  for (const key of path.slice(0, -1)) {
    if (!node[key] || typeof node[key] !== 'object') node[key] = {}
    node = node[key]
  }
  const last = path[path.length - 1]
  if (value === undefined || value === '') delete node[last]
  else node[last] = value
  return next
}

function getPath(data, path) {
  return path.reduce((node, key) => (node && typeof node === 'object' ? node[key] : undefined), data)
}

function ScenariosPage() {
  const [items, setItems] = useState([])
  const [maps, setMaps] = useState([])
  const [selected, setSelected] = useState(null)           // 저장된 시나리오 (새 시나리오면 null)
  const [text, setText] = useState(TEMPLATE)
  const [errors, setErrors] = useState([])
  const [result, setResult] = useState(null)               // 검증 결과 {summary, warnings, run_command}
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)

  const parsed = useMemo(() => parse(text), [text])
  const data = parsed.data || {}

  const loadList = useCallback(async () => {
    try {
      setItems((await request('/experiments/scenarios')).items)
    } catch (err) {
      setError(err.message)
    }
  }, [])

  useEffect(() => {
    loadList()
    ;(async () => {
      try {
        const sites = await request('/sites')
        const details = await Promise.all(sites.map((s) => request(`/sites/${encodeURIComponent(s.site_id)}`)))
        setMaps(details.flatMap((s) => s.maps.map((m) => ({ site_id: s.site_id, name: m.name, map_id: m.map_id }))))
      } catch {
        setMaps([])
      }
    })()
  }, [loadList])

  function edit(next) {
    setText(next)
    setErrors([])
    setResult(null)
  }

  function setField(path, value) {
    if (!parsed.data) return
    edit(dump(setPath(parsed.data, path, value), { lineWidth: 120, flowLevel: 2 }))
  }

  function open(item) {
    setSelected(item)
    edit(item ? item.yaml : TEMPLATE)
    setNotice('')
    setError('')
  }

  async function call(path, options) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      return await request(path, options)
    } catch (err) {
      setError(err.message)
      return null
    } finally {
      setBusy(false)
    }
  }

  // ERR-2008 은 errors[{line, field, reason}] 를 같이 준다. request() 는 detail 만 남기므로 여기서 직접 읽는다.
  async function validate() {
    setBusy(true)
    setError('')
    setNotice('')
    setResult(null)
    try {
      const token = sessionStorage.getItem('fms.accessToken')
      const response = await fetch('/api/v1/experiments/scenarios/validate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
        body: JSON.stringify({ yaml: text }),
      })
      const body = await response.json().catch(() => ({}))
      if (response.status === 422 && body.errors) {
        setErrors(body.errors)                                    // MSG-111
        return false
      }
      if (!response.ok) throw new Error(body.detail || `검증에 실패했습니다 (${response.status})`)
      setErrors([])
      setResult(body)
      setNotice('검증을 통과했습니다.')
      return true
    } catch (err) {
      setError(err.message)
      return false
    } finally {
      setBusy(false)
    }
  }

  async function save() {
    if (!(await validate())) return
    const saved = await call(selected ? `/experiments/scenarios/${selected.scenario_id}` : '/experiments/scenarios', {
      method: selected ? 'PUT' : 'POST',
      body: JSON.stringify({ yaml: text }),
    })
    if (saved) {
      setSelected(saved)
      setNotice(selected ? '시나리오를 수정했습니다.' : '시나리오를 저장했습니다.')
      await loadList()
    }
  }

  async function remove() {
    if (!selected || !window.confirm(`${selected.name} 시나리오를 삭제할까요?`)) return
    const ok = await call(`/experiments/scenarios/${selected.scenario_id}`, { method: 'DELETE' })
    if (ok !== null) {
      open(null)
      setNotice('시나리오를 삭제했습니다.')
      await loadList()
    }
  }

  async function copyCommand() {
    const command = result?.run_command || selected?.run_command
    if (!command) return
    try {
      await navigator.clipboard.writeText(command)
      setNotice('실행 명령을 복사했습니다. 러너가 있는 PC 에서 실행하세요.')
    } catch {
      setError('클립보드에 쓰지 못했습니다. 아래 명령을 직접 복사하세요.')
    }
  }

  const mixValue = (key) => getPath(data, ['missions', 'mix', key]) ?? ''
  const due = getPath(data, ['missions', 'due_sec']) || []
  const faults = Array.isArray(data.faults) ? data.faults.length : 0
  const command = result?.run_command || selected?.run_command
  const formOff = !parsed.data

  const num = (path, props = {}) => (
    <input type="number" disabled={formOff} value={getPath(data, path) ?? ''} {...props}
      onChange={(e) => setField(path, e.target.value === '' ? undefined : Number(e.target.value))} />
  )

  return (
    <div className="users-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">EXPERIMENTS</p>
          <h1>실험 시나리오</h1>
          <p>실험 조건을 YAML 로 작성·검증·저장합니다. 실행은 러너 PC 에서 복사한 명령으로 합니다.</p>
        </div>
        <button className="button button-primary" onClick={() => open(null)}>
          <span aria-hidden="true">＋</span> 새 시나리오
        </button>
      </div>

      {error && <p className="feedback error" role="alert">{error}</p>}
      {notice && <p className="feedback success" role="status">{notice}</p>}

      <div className="scenario-layout">
        <section className="panel">
          <p className="eyebrow">SCENARIOS</p>
          <h2>목록 <span className="count">{items.length}</span></h2>
          {items.length === 0 ? <p className="empty-state">저장된 시나리오가 없습니다.</p> : (
            <ul className="scenario-list">
              {items.map((item) => (
                <li key={item.scenario_id}>
                  <button aria-current={selected?.scenario_id === item.scenario_id} onClick={() => open(item)}>
                    <span>{item.name}</span>
                    <small>{item.robot_count}대 · {item.seeds.length} seed</small>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="panel">
          <div className="section-heading">
            <div>
              <p className="eyebrow">{selected ? `#${selected.scenario_id}` : 'NEW'}</p>
              <h2>{selected ? selected.name : '새 시나리오'}</h2>
            </div>
          </div>
          <div className="scenario-editor">
            <div>
              {formOff && <p className="hint">YAML 오류를 고치면 폼을 쓸 수 있습니다: {parsed.error}</p>}
              <div className="form-grid">
                <label className="field"><span>이름</span>
                  <input disabled={formOff} value={data.name ?? ''} onChange={(e) => setField(['name'], e.target.value)} />
                </label>
                <label className="field"><span>맵</span>
                  <select disabled={formOff} value={data.map_id ?? ''}
                    onChange={(e) => {
                      const m = maps.find((x) => `${x.site_id}/${x.name}` === e.target.value)
                      if (m && parsed.data) edit(dump({ ...parsed.data, site_id: m.site_id, map_id: m.name }, { lineWidth: 120, flowLevel: 2 }))
                    }}>
                    <option value="">{data.map_id ? `${data.site_id ?? ''}/${data.map_id}` : '맵 선택'}</option>
                    {maps.map((m) => <option key={m.map_id} value={`${m.site_id}/${m.name}`}>{m.site_id}/{m.name}</option>)}
                  </select>
                </label>
                <label className="field"><span>로봇 수</span>{num(['robots'], { min: 1, max: 50 })}</label>
                <label className="field"><span>실행 시간 (초)</span>{num(['duration_sec'], { min: 60 })}</label>
                <label className="field"><span>할당 전략</span>
                  <select disabled={formOff} value={data.allocator ?? ''} onChange={(e) => setField(['allocator'], e.target.value)}>
                    <option value="">기본</option>{ALLOCATORS.map((x) => <option key={x}>{x}</option>)}
                  </select>
                </label>
                <label className="field"><span>트래픽 제어</span>
                  <select disabled={formOff} value={data.traffic_control ?? ''} onChange={(e) => setField(['traffic_control'], e.target.value)}>
                    <option value="">기본</option>{TRAFFIC.map((x) => <option key={x}>{x}</option>)}
                  </select>
                </label>
                <label className="field"><span>seed (쉼표로 구분)</span>
                  <input disabled={formOff} value={Array.isArray(data.seeds) ? data.seeds.join(', ') : (data.seeds ?? '')}
                    onChange={(e) => setField(['seeds'], e.target.value.split(',').map((s) => s.trim()).filter(Boolean).map(Number))} />
                </label>
                <label className="field"><span>초기 재고 CSV</span>
                  <input disabled={formOff} value={data.inventory ?? ''} placeholder="inv-floor1-a.csv"
                    onChange={(e) => setField(['inventory'], e.target.value)} />
                </label>
                <label className="check-field">
                  <input type="checkbox" disabled={formOff} checked={!!getPath(data, ['ai', 'congestion'])}
                    onChange={(e) => setField(['ai', 'congestion'], e.target.checked)} />
                  <span>AI 혼잡 예측</span>
                </label>
                <label className="check-field">
                  <input type="checkbox" disabled={formOff} checked={!!getPath(data, ['ai', 'battery'])}
                    onChange={(e) => setField(['ai', 'battery'], e.target.checked)} />
                  <span>AI 배터리 예측</span>
                </label>
                <label className="field"><span>미션 발생</span>
                  <select disabled={formOff} value={getPath(data, ['missions', 'arrival']) ?? ''}
                    onChange={(e) => setField(['missions', 'arrival'], e.target.value)}>
                    <option value="">없음</option>{ARRIVALS.map((x) => <option key={x}>{x}</option>)}
                  </select>
                </label>
                <label className="field"><span>시간당 미션 수</span>{num(['missions', 'rate_per_hour'], { min: 0.1, step: 'any' })}</label>
                {MIX.map((k) => (
                  <label key={k} className="field"><span>비율 {k}</span>
                    <input type="number" min="0" max="1" step="0.05" disabled={formOff} value={mixValue(k)}
                      onChange={(e) => setField(['missions', 'mix', k], e.target.value === '' ? undefined : Number(e.target.value))} />
                  </label>
                ))}
                <label className="field"><span>납기 최소 (초)</span>
                  <input type="number" min="1" disabled={formOff} value={due[0] ?? ''}
                    onChange={(e) => setField(['missions', 'due_sec'], [Number(e.target.value), due[1] ?? Number(e.target.value)])} />
                </label>
                <label className="field"><span>납기 최대 (초)</span>
                  <input type="number" min="1" disabled={formOff} value={due[1] ?? ''}
                    onChange={(e) => setField(['missions', 'due_sec'], [due[0] ?? Number(e.target.value), Number(e.target.value)])} />
                </label>
                <label className="field"><span>속도 노이즈 (비율)</span>{num(['robot', 'speed_noise'], { min: 0, max: 0.5, step: 0.01 })}</label>
              </div>
              <p className="hint">장애 주입 계획 {faults}건 — faults 목록은 YAML 에서 고칩니다 (at_sec, robot, fault, params, duration_sec).</p>
            </div>
            <div>
              <textarea className="yaml-editor" spellCheck="false" aria-label="시나리오 YAML" value={text}
                onChange={(e) => edit(e.target.value)} />
              {errors.length > 0 && (
                <ul className="yaml-errors" role="alert">
                  {errors.map((x, i) => <li key={i}>{x.line ? `${x.line}번째 줄: ` : ''}{x.reason}</li>)}
                </ul>
              )}
              {result?.warnings?.length > 0 && <p className="hint">경고: {result.warnings.join(', ')}</p>}
              {command && (
                <div className="command-box"><code>{command}</code></div>
              )}
            </div>
          </div>
          <div className="form-actions">
            {selected && <button className="button button-quiet danger-text" disabled={busy} onClick={remove}>삭제</button>}
            <button className="button button-secondary" disabled={busy} onClick={validate}>검증</button>
            <button className="button button-secondary" disabled={busy || !command} onClick={copyCommand}>실행 명령 복사</button>
            <button className="button button-primary" disabled={busy} onClick={save}>저장</button>
          </div>
        </section>
      </div>
    </div>
  )
}

export default ScenariosPage
