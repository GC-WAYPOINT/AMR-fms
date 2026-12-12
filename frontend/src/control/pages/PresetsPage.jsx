import { useEffect, useRef, useState } from 'react'
import { useApp, app, patch, run, notify, addLeaveGuard } from '../store.js'
import { request, siteURL, enc } from '../api.js'
import { describe, mapName } from '../labels.js'
import { refreshSite } from '../live.js'
import { PageContext, Heading, Table, Button, usePoll } from '../components/common.jsx'

const DAYS = ['월', '화', '수', '목', '금', '토', '일']
const NEW_STEP = { type: 'move', target: '', duration: '10', entry: 'FORWARD', distance: '0.6', speed: '0.2', charge: '80' }
const NEW_DRAFT = { id: null, name: '', steps: [] }

export default function PresetsPage() {
  const state = useApp()
  const [draft, setDraft] = useState(NEW_DRAFT)
  const [step, setStep] = useState(NEW_STEP)
  const [index, setIndex] = useState(null)     // 수정 중인 단계
  const [saving, setSaving] = useState(false)
  const dirty = useRef(false)
  const busy = useRef(false)

  const reset = () => { dirty.current = false; setDraft(NEW_DRAFT); setStep(NEW_STEP); setIndex(null) }
  const canDiscard = () => {
    if (busy.current) { notify('저장이 끝날 때까지 기다려 주세요.'); return false }
    if (dirty.current && !window.confirm('저장하지 않은 프리셋 변경을 취소할까요?')) return false
    if (dirty.current) reset()
    return true
  }
  useEffect(() => {
    const remove = addLeaveGuard(canDiscard)
    const onUnload = (e) => { if (dirty.current) { e.preventDefault(); e.returnValue = '' } }
    window.addEventListener('beforeunload', onUnload)
    return () => { remove(); window.removeEventListener('beforeunload', onUnload) }
  }, [])
  useEffect(() => { reset() }, [state.site])

  const change = (steps) => { dirty.current = true; setDraft((d) => ({ ...d, steps })); setIndex(null) }
  const setField = (key) => (e) => setStep({ ...step, [key]: e.target.value })
  const dock = step.type === 'docking' || step.type === 'parking'

  const addStep = (e) => {
    e.preventDefault()
    run(() => {
      const c = { type: step.type }
      if (c.type === 'wait') {
        c.duration = Number(step.duration)
        if (!(c.duration > 0)) throw new Error('대기 시간을 입력하세요.')
        if ((index ?? draft.steps.length) === 0) throw new Error('대기 전에 이동 단계를 추가하세요.')
      } else {
        c.target = step.target
        if (!c.target) throw new Error('목적지를 선택하세요.')
        if (dock) {
          c.params = { entry: step.entry, undock_distance: Number(step.distance), speed: Number(step.speed) }
          if (!(c.params.undock_distance > 0) || !(c.params.speed > 0)) throw new Error('진입 거리와 속도는 0보다 커야 합니다.')
          if (c.type === 'docking') c.params.min_charge = Number(step.charge)
        }
      }
      change(index === null ? [...draft.steps, c] : draft.steps.map((s, i) => (i === index ? c : s)))
    })
  }
  const swap = (i, j) => { const next = [...draft.steps]; [next[i], next[j]] = [next[j], next[i]]; change(next) }
  const editStep = (c, i) => {
    setIndex(i)
    setStep({
      type: c.type, target: c.target || '', duration: String(c.duration || 10), entry: c.params?.entry || 'FORWARD',
      distance: String(c.params?.undock_distance || 0.6), speed: String(c.params?.speed || 0.2), charge: String(c.params?.min_charge ?? 80),
    })
  }
  const save = async () => {
    if (!app.site || busy.current) return
    const name = draft.name.trim()
    if (!name || !draft.steps.length) throw new Error('프리셋 이름과 단계를 입력하세요.')
    const url = `${siteURL()}/presets${draft.id ? '/' + enc(draft.id) : ''}`
    busy.current = true
    setSaving(true)
    try {
      const result = await request(url, draft.id ? 'PUT' : 'POST', { name, commands: draft.steps })
      dirty.current = false
      setDraft((d) => ({ ...d, id: result.preset_id }))
      await refreshSite()
      notify('프리셋을 저장했습니다.')
    } finally {
      busy.current = false
      setSaving(false)
    }
  }

  const rows = state.presets.map((p) => ({
    key: p.preset_id,
    cells: [p.name, p.commands.map(describe).join(' → '), new Date(p.updated_at).toLocaleString(), (
      <>
        <Button onClick={() => {
          if (!canDiscard()) return
          setDraft({ id: p.preset_id, name: p.name, steps: structuredClone(p.commands) }); setStep(NEW_STEP); setIndex(null)
          dirty.current = false
        }}>편집</Button>
        <Button onClick={() => { patch({ publishPreset: p.preset_id }); window.location.hash = 'jobs' }}>게시판으로</Button>
        <Button className="danger" onClick={async () => {
          if (!window.confirm(`'${p.name}' 프리셋을 삭제할까요? 이미 생성된 작업은 유지됩니다.`)) return
          await request(`${siteURL()}/presets/${enc(p.preset_id)}`, 'DELETE')
          await refreshSite()
        }}>삭제</Button>
      </>
    )],
  }))

  return (
    <section id="page-presets" className="page content-page">
      <Heading title="작업 프리셋">이동·대기·도킹·주차 단계를 묶어 재사용합니다. 생성된 작업은 프리셋 수정의 영향을 받지 않습니다.</Heading>
      <PageContext />
      <div className="panel">
        <h3 id="presetTitle">{draft.id ? '프리셋 편집' : '프리셋 만들기'}</h3>
        <label className="preset-name">프리셋 이름
          <input id="presetName" maxLength="128" placeholder="A구역 순회 후 도킹" value={draft.name}
            onChange={(e) => { dirty.current = true; setDraft({ ...draft, name: e.target.value }) }} />
        </label>
        <form id="stepForm" onSubmit={addStep}>
          <label>단계 종류
            <select value={step.type} onChange={setField('type')}>
              <option value="move">이동</option><option value="wait">대기</option><option value="docking">충전 도킹</option><option value="parking">주차</option>
            </select>
          </label>
          {step.type !== 'wait' && (
            <label id="stepTargetLabel">목적지
              <select value={step.target} onChange={setField('target')}>
                <option value="">목적지 선택</option>
                {state.locations.map((l) => <option key={l.name} value={l.name}>{l.name} ({mapName(l.map_id)})</option>)}
              </select>
            </label>
          )}
          {step.type === 'wait' && <label>대기 시간 (초)<input type="number" min="0.1" step="any" value={step.duration} onChange={setField('duration')} /></label>}
          {dock && (
            <>
              <label className="dock-field">진입 방향<select value={step.entry} onChange={setField('entry')}><option value="FORWARD">전진</option><option value="BACKWARD">후진</option></select></label>
              <label className="dock-field">진입 거리 (m)<input type="number" min="0.01" step="any" value={step.distance} onChange={setField('distance')} /></label>
              <label className="dock-field">진입 속도 (m/s)<input type="number" min="0.01" step="any" value={step.speed} onChange={setField('speed')} /></label>
            </>
          )}
          {step.type === 'docking' && <label>다음 작업 수락 기준 (%)<input type="number" min="0" max="100" value={step.charge} onChange={setField('charge')} /></label>}
          <button id="saveStep" disabled={!state.site || saving}>{index === null ? '단계 추가' : '단계 수정'}</button>
          {index !== null && <button type="button" onClick={() => setIndex(null)}>단계 수정 취소</button>}
        </form>
        <p id="stepHelp" className="muted">
          {step.type === 'wait' ? '직전 단계의 목적지에서 기다립니다. 첫 단계로는 사용할 수 없습니다.'
            : step.type === 'docking' ? '맵에 chargers.json으로 등록된 충전기 위치를 선택하세요. 목표 배터리 기준은 다음 작업의 수락 조건입니다.'
              : '목적지는 모두 같은 맵이어야 합니다.'}
        </p>
        <ol id="presetSteps" className="preset-steps">
          {draft.steps.map((c, i) => (
            <li key={i}>
              <span>{i + 1}. {describe(c)}</span>
              <div>
                <Button disabled={i === 0} aria-label={`${i + 1}단계 위로`} onClick={() => swap(i - 1, i)}>↑</Button>
                <Button disabled={i === draft.steps.length - 1} aria-label={`${i + 1}단계 아래로`} onClick={() => swap(i, i + 1)}>↓</Button>
                <Button onClick={() => editStep(c, i)}>수정</Button>
                <Button className="danger" onClick={() => change(draft.steps.filter((_, k) => k !== i))}>삭제</Button>
              </div>
            </li>
          ))}
          {!draft.steps.length && <li className="muted">아직 단계가 없습니다. 이동 단계부터 추가하세요.</li>}
        </ol>
        <div className="preset-actions">
          <Button className="primary" disabled={!state.site || saving} onClick={save}>프리셋 저장</Button>
          <Button onClick={() => { if (canDiscard()) reset() }}>새로 만들기</Button>
        </div>
      </div>
      <Table heads={['프리셋', '단계', '수정 시각', '']} rows={rows}
        emptyText={state.site ? '등록한 프리셋이 없습니다. 단계를 추가해 첫 프리셋을 만드세요.' : '먼저 현장을 선택하세요.'} />
      <Schedules />
    </section>
  )
}

const NEW_SCHEDULE = { name: '', preset: '', kind: 'time', time: '09:00', interval: '60', days: [], priority: '0', group: '' }

function Schedules() {
  const state = useApp()
  const [list, setList] = useState([])
  const [form, setForm] = useState(NEW_SCHEDULE)
  const load = async () => {
    if (!app.site) { setList([]); return }
    const { site } = app
    const result = await request(`${siteURL()}/schedules`)
    if (site === app.site) setList(result)
  }
  usePoll(load, 3000, [state.site])
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value })
  const names = new Map(state.presets.map((p) => [p.preset_id, p.name]))

  const submit = (e) => {
    e.preventDefault()
    run(async () => {
      const interval = form.kind === 'interval'
      await request(`${siteURL()}/schedules`, 'POST', {
        name: form.name.trim(), preset_id: form.preset,
        days: form.days.length ? [...form.days].sort() : null, time: interval ? null : form.time,
        interval_s: interval ? Number(form.interval) * 60 : null,
        robot_group: form.group.trim() || null, priority: Number(form.priority) || 0,
      })
      setForm(NEW_SCHEDULE)
      await load()
      notify('예약을 등록했습니다.')
    })
  }

  const rows = list.map((s) => ({
    key: s.id,
    cells: [s.name || '—', names.get(s.preset_id) || '(삭제된 프리셋)',
      s.time ? `${s.days.length === 7 ? '매일' : s.days.map((d) => DAYS[d]).join('·')} ${s.time}` : `${Math.round(s.interval_s)}초마다`,
      s.priority, s.robot_group, s.enabled ? '사용' : '중지',
      s.last_error ? `실패: ${s.last_error}` : s.last_run ? new Date(s.last_run * 1000).toLocaleString() : '—',
      <>
        <Button onClick={async () => {
          await request(`${siteURL()}/schedules/${enc(s.id)}`, 'PUT', {
            name: s.name, preset_id: s.preset_id, days: s.days, time: s.time, interval_s: s.interval_s,
            robot_group: s.robot_group, priority: s.priority, enabled: !s.enabled,
          })
          await load()
        }}>{s.enabled ? '중지' : '사용'}</Button>
        <Button className="danger" onClick={async () => {
          if (!window.confirm('이 예약을 삭제할까요?')) return
          await request(`${siteURL()}/schedules/${enc(s.id)}`, 'DELETE')
          await load()
        }}>삭제</Button>
      </>],
  }))

  return (
    <>
      <div className="panel">
        <h3>예약 실행</h3>
        <form id="scheduleForm" onSubmit={submit}>
          <label>예약 이름<input maxLength="128" placeholder="아침 순회" value={form.name} onChange={set('name')} /></label>
          <label>프리셋
            <select required value={form.preset} onChange={set('preset')}>
              <option value="">프리셋 선택</option>
              {state.presets.map((p) => <option key={p.preset_id} value={p.preset_id}>{p.name}</option>)}
            </select>
          </label>
          <label>방식<select value={form.kind} onChange={set('kind')}><option value="time">요일·시각</option><option value="interval">간격 반복</option></select></label>
          {form.kind === 'interval'
            ? <label>간격 (분)<input type="number" min="1" step="any" value={form.interval} onChange={set('interval')} /></label>
            : <label>시각 (서버 시간)<input type="time" value={form.time} onChange={set('time')} /></label>}
          <fieldset className="schedule-days">
            <legend>요일 (선택 없으면 매일)</legend>
            <div id="scheduleDays">
              {DAYS.map((d, i) => (
                <label key={d} className="check">
                  <input type="checkbox" checked={form.days.includes(i)}
                    onChange={(e) => setForm({ ...form, days: e.target.checked ? [...form.days, i] : form.days.filter((x) => x !== i) })} />{d}
                </label>
              ))}
            </div>
          </fieldset>
          <label>우선순위<input type="number" min="-100" max="100" value={form.priority} onChange={set('priority')} /></label>
          <label>로봇 그룹<input placeholder="비우면 모든 로봇" value={form.group} onChange={set('group')} /></label>
          <button className="primary">예약 등록</button>
        </form>
        <p className="muted">때가 되면 프리셋을 게시판에 올립니다. 서버가 꺼져 있던 동안 놓친 실행은 건너뜁니다.</p>
      </div>
      <Table heads={['예약', '프리셋', '실행 시점', '우선순위', '그룹', '상태', '마지막 실행', '']} rows={rows} emptyText="등록된 예약이 없습니다." />
    </>
  )
}
