import { useState } from 'react'
import { useApp, app, patch, run, notify } from '../store.js'
import { request, siteURL, enc } from '../api.js'
import { label, describe, mapName } from '../labels.js'
import { refreshSite } from '../live.js'
import { showEvents } from '../nav.js'
import { PageContext, Heading, Table, Button } from '../components/common.jsx'

const FILTERS = [['pending', '게시판', ['pending', 'blocked', 'planned']], ['active', '배정·실행 중', ['assigned', 'working', 'canceling']],
  ['history', '작업 이력', ['success', 'failed', 'canceled']]]

function jobNote(j) {
  const parts = []
  if (j.priority) parts.push(`우선순위 ${j.priority}`)
  if (j.robot_group) parts.push(`그룹 ${j.robot_group}`)
  if (j.not_before && j.status === 'pending') parts.push(`${new Date(j.not_before).toLocaleString()} 이후`)
  if (j.deadline) parts.push(`${j.deadline_missed ? '마감 초과' : '마감'} ${new Date(j.deadline).toLocaleString()}`)
  if (j.retry_of) parts.push(`${j.retry_of} 재시도`)
  return parts.join(' · ')
}

export default function JobsPage() {
  const state = useApp()
  const statuses = FILTERS.find(([key]) => key === state.jobFilter)[2]
  const rows = state.jobs
    .filter((j) => statuses.includes(j.status) && (!j.system || state.showSystemJobs))   // 자동 충전·대기 복귀는 접어 둔다
    .map((j) => ({
      key: j.job_id,
      cells: [
        j.preset_name ? `${j.job_id} · ${j.preset_name}` : j.job_id,
        j.status === 'pending' && j.auto_assign ? '자동 배정 대기' : label(j.status),
        j.robot_id,
        j.commands.map(describe).join(' → '),
        `${j.done_commands}/${j.total_commands}`,
        [j.error || j.traffic_waiting, jobNote(j)].filter(Boolean).join(' · ') || '—',
        <JobActions job={j} />,
      ],
    }))

  return (
    <section id="page-jobs" className="page content-page">
      <Heading title="작업 게시판">작업 묶음을 게시하면 FMS가 같은 현장·맵의 가용 로봇을 찾아 배정합니다.</Heading>
      <PageContext />
      <PublishForm />
      <div className="job-filters" role="group" aria-label="작업 상태 필터">
        {FILTERS.map(([key, name]) => (
          <button key={key} type="button" className={state.jobFilter === key ? 'active' : ''} onClick={() => patch({ jobFilter: key })}>{name}</button>
        ))}
        <label className="check">
          <input type="checkbox" checked={state.showSystemJobs} onChange={(e) => patch({ showSystemJobs: e.target.checked })} /> 시스템 작업 표시
        </label>
      </div>
      <details className="panel">
        <summary>프리셋 없이 이동 작업 만들기</summary>
        <MoveJobForm />
      </details>
      <Table heads={['작업 ID / 프리셋', '상태', '로봇', '방문 순서', '진행', '대기·오류', '조작']} rows={rows}
        emptyText={state.site ? '작업이 없습니다. 목적지를 등록한 뒤 작업을 만드세요.' : '먼저 현장을 선택하세요.'} />
    </section>
  )
}

function RobotOptions() {
  return (app.detail?.robots || []).map((r) => <option key={r.robot_id} value={r.robot_id}>{r.robot_id}</option>)
}

function PublishForm() {
  const state = useApp()
  const [form, setForm] = useState({ mode: 'board', robot: '', priority: '0', group: '', notBefore: '', deadline: '' })
  const [saving, setSaving] = useState(false)
  const preset = state.presets.find((p) => p.preset_id === state.publishPreset)
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value })

  const submit = (e) => {
    e.preventDefault()
    run(async () => {
      if (saving) return
      if (!preset) throw new Error('프리셋을 선택하세요.')
      const direct = form.mode === 'direct'
      if (direct && !form.robot) throw new Error('실행할 로봇을 선택하세요.')
      setSaving(true)
      try {
        const body = direct ? { robot_id: form.robot } : {}
        const iso = (value) => (value ? new Date(value).toISOString() : null)
        body.priority = Number(form.priority) || 0
        if (form.group.trim()) body.robot_group = form.group.trim()
        if (form.notBefore) body.not_before = iso(form.notBefore)
        if (form.deadline) body.deadline = iso(form.deadline)
        await request(`${siteURL()}/presets/${enc(preset.preset_id)}/publish`, 'POST', body)
        patch({ jobFilter: direct ? 'active' : 'pending' })
        await refreshSite()
        notify(direct ? '로봇에 작업을 배정했습니다.' : '게시판에 등록했습니다. 가용 로봇을 기다립니다.')
      } finally {
        setSaving(false)
      }
    })
  }

  return (
    <div className="panel">
      <h3>프리셋에서 작업 생성</h3>
      <form id="publishForm" onSubmit={submit}>
        <label>작업 프리셋
          <select value={preset?.preset_id || ''} required onChange={(e) => patch({ publishPreset: e.target.value })}>
            <option value="">프리셋 선택</option>
            {state.presets.map((p) => <option key={p.preset_id} value={p.preset_id}>{p.name}</option>)}
          </select>
        </label>
        <label>배정 방식
          <select value={form.mode} onChange={set('mode')}><option value="board">게시판 등록 · 자동 배정</option><option value="direct">로봇 지정 · 즉시 실행</option></select>
        </label>
        {form.mode === 'direct' && (
          <label>로봇<select value={form.robot} onChange={set('robot')}><option value="">로봇 선택</option><RobotOptions /></select></label>
        )}
        <label>우선순위<input type="number" min="-100" max="100" value={form.priority} onChange={set('priority')} title="클수록 먼저 배정" /></label>
        <label>로봇 그룹<input placeholder="비우면 모든 로봇" value={form.group} onChange={set('group')} /></label>
        <label>시작 시각<input type="datetime-local" title="이 시각 전에는 배정하지 않습니다" value={form.notBefore} onChange={set('notBefore')} /></label>
        <label>마감<input type="datetime-local" title="넘기면 알림만 남깁니다" value={form.deadline} onChange={set('deadline')} /></label>
        <button className="primary" disabled={!state.site || !state.presets.length || saving}>작업 생성</button>
      </form>
      <p className="muted">{preset ? preset.commands.map(describe).join(' → ') : '프리셋을 먼저 등록하세요.'}</p>
    </div>
  )
}

function MoveJobForm() {
  const state = useApp()
  const [robot, setRobot] = useState('')
  const [target, setTarget] = useState('')
  const [steps, setSteps] = useState([])
  const submit = (e) => {
    e.preventDefault()
    run(async () => {
      const list = steps.length ? steps : [target].filter(Boolean)
      if (!list.length) throw new Error('목적지를 선택하세요.')
      const data = { commands: list.map((t) => ({ type: 'move', target: t })) }
      if (robot) data.robot_id = robot
      await request(`${siteURL()}/jobs`, 'POST', data)
      setSteps([])
      await refreshSite()
      notify('작업을 생성했습니다. 목록에서 실행할 수 있습니다.')
    })
  }
  return (
    <div className="panel">
      <h3>작업 만들기</h3>
      <form id="jobForm" onSubmit={submit}>
        <label>로봇<select value={robot} disabled={!state.site} onChange={(e) => setRobot(e.target.value)}><option value="">로봇 선택</option><RobotOptions /></select></label>
        <label>목적지
          <select value={target} disabled={!state.site} onChange={(e) => setTarget(e.target.value)}>
            <option value="">목적지 선택</option>
            {state.locations.map((l) => <option key={l.name} value={l.name}>{l.name} ({mapName(l.map_id)})</option>)}
          </select>
        </label>
        <button type="button" disabled={!state.site} onClick={() => target && setSteps([...steps, target])}>경유지 추가</button>
        <button className="primary" disabled={!state.site}>작업 생성</button>
      </form>
      <div id="jobSteps" className="muted">
        <span>{steps.length ? steps.join(' → ') : '선택한 목적지로 이동합니다.'}</span>
        {!!steps.length && <Button onClick={() => setSteps([])}>비우기</Button>}
      </div>
    </div>
  )
}

function JobActions({ job: j }) {
  const [choice, setChoice] = useState(j.robot_id || '')
  const url = () => `${siteURL()}/jobs/${enc(j.job_id)}`

  const dispatch = async () => {
    if (!choice) throw new Error('배정할 로봇을 선택하세요.')
    await request(`${url()}/dispatch`, 'POST', { robot_id: choice })
    await refreshSite()
    notify('작업을 실행했습니다.')
  }
  const cancel = async (ask) => {
    if (ask && !window.confirm(`${j.job_id} 작업을 취소할까요?`)) return
    await request(`${url()}/cancel`, 'POST', {})
    await refreshSite()
  }
  const remove = async () => {
    if (!window.confirm(`${j.job_id} 작업을 삭제할까요?`)) return
    await request(url(), 'DELETE')
    await refreshSite()
  }
  const priority = async () => {
    const value = window.prompt('우선순위 (-100 ~ 100, 클수록 먼저 배정)', j.priority)
    if (value === null || value.trim() === '') return
    await request(url(), 'PATCH', { priority: Number(value) })
    await refreshSite()
  }
  const retry = async () => {
    const r = await request(`${url()}/retry`, 'POST', {})
    await refreshSite()
    notify(`${r.job_id} 작업을 새로 만들었습니다.`)
  }

  return (
    <>
      {j.status === 'pending' && (
        <>
          <select aria-label={`${j.job_id}에 배정할 로봇`} value={choice} onChange={(e) => setChoice(e.target.value)}>
            <option value="">로봇 지정</option><RobotOptions />
          </select>
          <Button onClick={dispatch}>배정</Button>
        </>
      )}
      {['assigned', 'working'].includes(j.status)
        ? <Button onClick={() => cancel(true)}>취소</Button>
        : j.status !== 'canceling' && <Button className="danger" onClick={remove}>삭제</Button>}
      {['pending', 'blocked', 'planned'].includes(j.status) && <Button onClick={() => cancel(false)}>취소</Button>}
      {j.status === 'pending' && !j.system && <Button onClick={priority}>우선순위 {j.priority}</Button>}
      {['failed', 'canceled', 'success'].includes(j.status) && !j.system && <Button onClick={retry}>재시도</Button>}
      <Button onClick={() => showEvents({ job: j.job_id })}>이력</Button>
    </>
  )
}
