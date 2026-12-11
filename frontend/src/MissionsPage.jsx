import { useCallback, useEffect, useRef, useState } from 'react'
import { request } from './api.js'
import PicksTable from './PicksTable.jsx'
import {
  MISSION_STATUS, MISSION_TYPES, PENDING_REASON, SitePicker, fmtSec, fmtTime, useSite,
} from './site.jsx'
import './UsersPage.css'
import './AdminTools.css'
import './OpsPages.css'

// 미션 목록 (SC-U04, FR-U-09 · API-160)과 미션 요청 모달 (SC-U05, FR-U-08 · API-161·164).
const STATUS_FILTERS = [
  { value: '', label: '전체' },
  { value: 'PENDING,IN_PROGRESS,ON_HOLD', label: '진행 중' },
  ...Object.entries(MISSION_STATUS).map(([value, label]) => ({ value, label })),
]
const PAGE_SIZE = 20

function MissionsPage({ user }) {
  const { sites, site, setSite, error: siteError } = useSite()
  const [status, setStatus] = useState('PENDING,IN_PROGRESS,ON_HOLD')
  const [type, setType] = useState('')
  const [page, setPage] = useState(1)
  const [data, setData] = useState({ items: [], total: 0 })
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [requesting, setRequesting] = useState(false)
  const canRequest = user?.role === 'ADMIN' || user?.role === 'OPERATOR'

  const load = useCallback(async () => {
    if (!site) return
    const params = new URLSearchParams({ page, size: PAGE_SIZE })
    if (status) params.set('status', status)
    if (type) params.set('mission_type', type)
    try {
      setData(await request(`/sites/${encodeURIComponent(site)}/missions?${params}`))
      setError('')
    } catch (err) {
      setError(err.message)
    }
  }, [site, status, type, page])

  useEffect(() => {
    load()
    const timer = setInterval(load, 3000)
    return () => clearInterval(timer)
  }, [load])

  const pages = Math.max(1, Math.ceil(data.total / PAGE_SIZE))

  return (
    <div className="users-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">MISSIONS</p>
          <h1>미션</h1>
          <p>무엇을 어디에 옮길지 요청하면 FMS 가 컨테이너·로봇·순서를 정해 작업으로 나눕니다.</p>
        </div>
        <div className="heading-actions">
          <SitePicker sites={sites} site={site} setSite={setSite} />
          {canRequest && <button className="button button-primary" onClick={() => setRequesting(true)} disabled={!site}>+ 미션 요청</button>}
        </div>
      </div>

      {(error || siteError) && <p className="feedback error" role="alert">{error || siteError}</p>}
      {notice && <p className="feedback success" role="status">{notice}</p>}

      <section className="panel table-panel">
        <div className="section-heading table-heading">
          <div>
            <p className="eyebrow">LIST</p>
            <h2>미션 목록 <span className="count">{data.total}</span></h2>
          </div>
          <div className="filters">
            <select aria-label="상태" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1) }}>
              {STATUS_FILTERS.map((f) => <option key={f.label} value={f.value}>{f.label}</option>)}
            </select>
            <select aria-label="유형" value={type} onChange={(e) => { setType(e.target.value); setPage(1) }}>
              <option value="">모든 유형</option>
              {Object.entries(MISSION_TYPES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </div>
        </div>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>미션</th><th>유형</th><th>자재</th><th>스테이션</th><th>우선</th>
                <th>상태</th><th>진행</th><th>예상 완료</th><th>납기</th>
              </tr>
            </thead>
            <tbody>
              {data.items.length === 0 && (
                <tr><td colSpan="9" className="empty">미션이 없습니다.</td></tr>
              )}
              {data.items.map((m) => (
                <tr key={m.mission_id}>
                  <td><a href={`#/missions/${m.mission_id}`}>{m.code}</a></td>
                  <td>{MISSION_TYPES[m.mission_type] || m.mission_type}</td>
                  <td>{m.item_code || '—'}</td>
                  <td>{m.station}</td>
                  <td>{m.priority}</td>
                  <td>
                    <span className={`status-pill status-${m.status.toLowerCase()}`}>{MISSION_STATUS[m.status] || m.status}</span>
                    {m.pending_reason && <small className="sub">{PENDING_REASON[m.pending_reason] || m.pending_reason}</small>}
                  </td>
                  <td>
                    <progress max={m.jobs_total || 1} value={m.jobs_done} /> {m.jobs_done}/{m.jobs_total}
                  </td>
                  <td>{fmtTime(m.eta)}</td>
                  <td className={m.due_risk ? 'danger' : ''}>{m.due_at ? fmtTime(m.due_at) : '—'}{m.due_risk ? ' · 위험' : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {pages > 1 && (
          <div className="pager">
            <button className="button button-quiet" disabled={page <= 1} onClick={() => setPage(page - 1)}>이전</button>
            <span>{page} / {pages}</span>
            <button className="button button-quiet" disabled={page >= pages} onClick={() => setPage(page + 1)}>다음</button>
          </div>
        )}
      </section>

      {requesting && (
        <MissionRequestModal
          site={site}
          onClose={() => setRequesting(false)}
          onDone={(m) => {
            setRequesting(false)
            setNotice(`미션 ${m.code} 를 요청했습니다. 작업 ${m.jobs_total}건으로 나누었습니다.`)   // MSG-026
            load()
          }}
        />
      )}
    </div>
  )
}

function MissionRequestModal({ site, onClose, onDone }) {
  const [form, setForm] = useState({ mission_type: 'SUPPLY', item_code: '', station: '', priority: 3, due: '' })
  const [stations, setStations] = useState([])
  const [items, setItems] = useState([])
  const [preview, setPreview] = useState(null)
  const [previewError, setPreviewError] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submitting = useRef(false)                    // 같은 렌더에서 두 번 눌러도 한 번만 보낸다
  const idempotencyKey = useRef(crypto.randomUUID())  // 이 폼의 요청 키: 재시도·중복 제출은 같은 미션 (QA D-22)
  const needsItem = form.mission_type === 'SUPPLY' || form.mission_type === 'EXCHANGE'
  const backdropDown = useRef(false)

  useEffect(() => {
    request(`/sites/${encodeURIComponent(site)}/locations`)
      .then((list) => setStations(list.filter((l) => l.type === 'station')))
      .catch((err) => setError(err.message))
    request(`/items?with_stock=true&site_id=${encodeURIComponent(site)}`)
      .then((list) => setItems(list.items))
      .catch(() => setItems([]))
  }, [site])

  const body = useCallback(() => {
    const out = { mission_type: form.mission_type, station: form.station, priority: Number(form.priority) }
    if (needsItem) out.item_code = form.item_code
    if (form.due) {
      const [h, m] = form.due.split(':').map(Number)
      const due = new Date()
      due.setHours(h, m, 0, 0)
      if (due < new Date()) due.setDate(due.getDate() + 1)
      out.due_at = due.toISOString()
    }
    return out
  }, [form, needsItem])

  // 입력이 바뀔 때마다 시험 분해 (API-164, 잠그지 않음)
  useEffect(() => {
    if (!form.station || (needsItem && !form.item_code)) {
      setPreview(null)
      setPreviewError('')
      return undefined
    }
    const timer = setTimeout(() => {
      request(`/sites/${encodeURIComponent(site)}/missions/preview`, { method: 'POST', body: JSON.stringify(body()) })
        .then((p) => { setPreview(p); setPreviewError('') })
        .catch((err) => { setPreview(null); setPreviewError(err.message) })
    }, 250)
    return () => clearTimeout(timer)
  }, [site, form, needsItem, body])

  async function submit(event) {
    event.preventDefault()
    if (!form.station) return setError('대상 스테이션을 고르세요.')                     // MSG-020
    if (needsItem && !form.item_code) return setError('공급·교체는 자재를 골라야 합니다.')   // MSG-020
    if (submitting.current) return
    submitting.current = true
    setBusy(true)
    setError('')
    try {
      const created = await request(`/sites/${encodeURIComponent(site)}/missions`, {
        method: 'POST', body: JSON.stringify(body()), headers: { 'Idempotency-Key': idempotencyKey.current },
      })
      onDone(created)
    } catch (err) {
      setError(err.message)
    } finally {
      submitting.current = false
      setBusy(false)
    }
  }

  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value })

  return (
    // 바깥을 눌렀다 뗀 경우에만 닫는다 (모달을 연 클릭·안에서 시작한 드래그로 닫히지 않게)
    <div className="modal-backdrop" role="presentation"
      onMouseDown={(e) => { backdropDown.current = e.target === e.currentTarget }}
      onClick={(e) => { if (backdropDown.current && e.target === e.currentTarget) onClose() }}>
      <form className="modal panel" role="dialog" aria-modal="true" aria-label="미션 요청" onSubmit={submit}>
        <div className="section-heading">
          <div>
            <p className="eyebrow">SC-U05</p>
            <h2>미션 요청</h2>
          </div>
          <button type="button" className="button button-quiet" onClick={onClose} aria-label="닫기">✕</button>
        </div>
        {error && <p className="feedback error" role="alert">{error}</p>}
        <fieldset className="choice-row">
          <legend>유형</legend>
          {Object.entries(MISSION_TYPES).map(([key, label]) => (
            <label key={key} className={`choice ${form.mission_type === key ? 'is-selected' : ''}`}>
              <input type="radio" name="mission_type" value={key} checked={form.mission_type === key} onChange={set('mission_type')} />
              <span>{label}</span>
              <small>{key}</small>
            </label>
          ))}
        </fieldset>
        <div className="form-grid">
          {needsItem && (
            <label className="field">
              <span>자재</span>
              <select value={form.item_code} onChange={set('item_code')} required>
                <option value="">자재 선택</option>
                {items.map((it) => (
                  <option key={it.item_code} value={it.item_code}>
                    {it.item_code}{it.name && it.name !== it.item_code ? ` ${it.name}` : ''} (재고 {(it.stored || 0) - (it.locked || 0)})
                  </option>
                ))}
              </select>
            </label>
          )}
          <label className="field">
            <span>대상 스테이션</span>
            <select value={form.station} onChange={set('station')} required>
              <option value="">스테이션 선택</option>
              {stations.map((s) => <option key={s.name} value={s.name}>{s.name}</option>)}
            </select>
          </label>
          <label className="field">
            <span>우선순위 (1 낮음 ~ 5 긴급)</span>
            <select value={form.priority} onChange={set('priority')}>
              {[1, 2, 3, 4, 5].map((p) => <option key={p} value={p}>{p}</option>)}
            </select>
          </label>
          <label className="field">
            <span>납기 (선택)</span>
            <input type="time" value={form.due} onChange={set('due')} />
          </label>
        </div>
        <div className="preview-box" aria-live="polite">
          <p className="eyebrow">미리보기 — FMS 가 정한 내용</p>
          {!preview && !previewError && <p className="hint">유형·스테이션{needsItem ? '·자재' : ''}를 고르면 고를 컨테이너와 작업 순서를 보여 줍니다.</p>}
          {previewError && <p className="feedback error">{previewError}</p>}
          {preview && <PreviewBody preview={preview} />}
        </div>
        <div className="form-actions">
          <button type="button" className="button button-quiet" onClick={onClose}>취소</button>
          <button className="button button-primary" disabled={busy}>요청</button>
        </div>
      </form>
    </div>
  )
}

function PreviewBody({ preview }) {
  const steps = preview.steps || preview.jobs || []
  return (
    <>
      <PicksTable picks={preview.picks} />
      {preview.feasible === false && (
        <p className="feedback warning">
          {PENDING_REASON[preview.pending_reason || preview.reason] || preview.reason || '지금은 나눌 수 없습니다'} — 요청하면 대기로 접수됩니다.
        </p>
      )}
      {steps.length > 0 && (
        <ol className="step-list">
          {steps.map((s, i) => (
            <li key={i}>
              {s.container_id && <strong>{s.container_id}</strong>} {s.pick ?? s.from} → {s.drop ?? s.to}
              {(s.after || s.depends_on || []).length ? <small className="sub"> (앞 작업 뒤)</small> : null}
            </li>
          ))}
        </ol>
      )}
      {preview.eta && <p className="hint">예상 완료 {fmtTime(preview.eta)}{preview.due_slack_s !== undefined && preview.due_slack_s !== null ? ` · 납기 여유 ${fmtSec(preview.due_slack_s)}` : ''}</p>}
    </>
  )
}

export default MissionsPage
