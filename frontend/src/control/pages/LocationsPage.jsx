import { useEffect, useRef, useState } from 'react'
import { useApp, app, patch, run, notify } from '../store.js'
import { request, siteURL, enc } from '../api.js'
import { types, poseText, mapName, deletable } from '../labels.js'
import { refreshSite } from '../live.js'
import { deleteLocation } from '../locations.js'
import { PageContext, Heading, Table, Button } from '../components/common.jsx'
import SiteMaps from '../components/SiteMaps.jsx'

const NEW = { edit: null, name: '', map_id: '', x: '', y: '', theta: '0', type: 'station' }
const rounded = (v) => (Number.isFinite(Number(v)) ? String(Number(Number(v).toFixed(3))) : v)
// 맵 정보창·표에서 넘어온 위치를 입력 칸 값으로 바꾼다
const fromLocation = (l, edit) => ({
  edit: edit ? l.name : null, name: l.name, map_id: l.map_id, type: l.type,
  x: rounded(l.x ?? 0), y: rounded(l.y ?? 0), theta: rounded(l.theta ?? 0),
})

export default function LocationsPage() {
  const state = useApp()
  const [form, setForm] = useState(NEW)
  const [busy, setBusy] = useState(false)
  const nameRef = useRef(null)
  const off = !state.site || busy
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value })

  useEffect(() => { setForm(NEW) }, [state.site])
  useEffect(() => {
    if (!state.locDraft) return
    setForm(fromLocation(state.locDraft.location, state.locDraft.edit))
    patch({ locDraft: null })
    nameRef.current?.focus()
  }, [state.locDraft])

  const submit = (e) => {
    e.preventDefault()
    run(async () => {
      const { edit } = form
      const data = {
        name: form.name, map_id: form.map_id || state.detail?.maps[0]?.map_id,
        x: Number(form.x), y: Number(form.y), theta: Number(form.theta), type: form.type,
      }
      setBusy(true)
      try {
        const result = await request(`${siteURL()}/locations${edit ? '/' + enc(edit) : ''}`, edit ? 'PUT' : 'POST', data)
        if (edit && app.selection?.kind === 'location' && app.selection.data.name === edit) patch({ selection: null })
        setForm(NEW)
        await refreshSite()
        notify(`목적지를 저장했습니다.${result.warnings?.length ? ' ' + result.warnings.join(' / ') : ''}`)
      } finally {
        setBusy(false)
      }
    })
  }

  const registered = state.locations.map((l) => ({
    key: l.name,
    cells: [l.name, mapName(l.map_id), types[l.type] || l.type, poseText(l), (
      <>
        {l.type !== 'tray_return' && <Button onClick={() => { setForm(fromLocation(l, true)); nameRef.current?.focus() }}>편집</Button>}
        {deletable(l) && <Button className="danger" onClick={async () => { if (await deleteLocation(l) && form.edit === l.name) setForm(NEW) }}>삭제</Button>}
      </>
    )],
  }))
  const original = (state.annotations.locations || []).map((l) => ({
    key: l.name,
    cells: [l.name, types[l.type] || l.type, poseText(l.pose), (
      <Button onClick={() => { setForm(fromLocation({ ...l.pose, name: l.name, type: l.type, map_id: app.map }, false)); nameRef.current?.focus() }}>가져오기</Button>
    )],
  }))

  return (
    <section id="page-locations" className="page content-page">
      <Heading title="목적지·도킹">목적지의 좌표와 방향을 관리합니다. 충전·주차 지점은 맵에서 별도 기호로 표시합니다.</Heading>
      <PageContext withMap />
      <SiteMaps />
      <div className="panel">
        <h3>{form.edit ? '목적지 편집' : '목적지 등록'}</h3>
        <form id="locForm" onSubmit={submit}>
          <label>이름<input ref={nameRef} required placeholder="충전소-A" disabled={off} value={form.name} onChange={set('name')} /></label>
          <label>맵
            <select required disabled={off} value={form.map_id || state.detail?.maps[0]?.map_id || ''} onChange={set('map_id')}>
              {(state.detail?.maps || []).map((m) => <option key={m.map_id} value={m.map_id}>{m.name}</option>)}
            </select>
          </label>
          <label>X (m)<input type="number" step="any" required disabled={off} value={form.x} onChange={set('x')} /></label>
          <label>Y (m)<input type="number" step="any" required disabled={off} value={form.y} onChange={set('y')} /></label>
          <label>방향 (rad)<input type="number" step="any" required disabled={off} value={form.theta} onChange={set('theta')} /></label>
          <label>용도
            <select disabled={off} value={form.type} onChange={set('type')}>
              {['station', 'charger', 'parking', 'waypoint', 'storage', 'buffer', 'other'].map((t) => <option key={t} value={t}>{types[t]}</option>)}
              <option value="pickup" disabled>픽업 지점 (맵의 ＋ 픽업스테이션)</option>
              <option value="tray_return" disabled>반납 지점 (맵의 ＋ 픽업스테이션)</option>
            </select>
          </label>
          <button className="primary" disabled={off}>저장</button>
          {(form.edit || form.name) && <button type="button" onClick={() => setForm(NEW)}>편집 취소</button>}
        </form>
      </div>
      <h3>등록한 목적지</h3>
      <Table heads={['이름', '맵', '용도', 'X / Y / 방향', '']} rows={registered} emptyText={state.site ? '등록한 목적지가 없습니다.' : '먼저 현장을 선택하세요.'} />
      <h3>맵에 포함된 위치</h3>
      <p className="muted">선택한 맵 버전의 원본 위치입니다. 작업 목적지로 쓰려면 가져오기를 누르세요.</p>
      <Table heads={['이름', '용도', 'X / Y / 방향', '']} rows={original} emptyText="선택한 활성 맵에 포함된 위치가 없습니다." />
    </section>
  )
}
