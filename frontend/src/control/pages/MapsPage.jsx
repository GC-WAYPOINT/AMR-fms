import { useRef, useState } from 'react'
import { useApp, app, run, notify, canLeave } from '../store.js'
import { request, siteURL, enc, fmsAuth } from '../api.js'
import { mapName } from '../labels.js'
import { loadSites, loadRobotSites, refreshSite, selectSite } from '../live.js'
import { roadmap } from '../editors/roadmap.js'
import { PageContext, Heading, Table, Button } from '../components/common.jsx'

async function download(m, base) {
  // 활성 버전이 없으면 가장 최근 버전을 받는다.
  const version = m.active_version || m.versions.at(-1)?.version
  if (!version) throw new Error('받을 버전이 없습니다.')
  const key = fmsAuth.get()
  const a = document.createElement('a')
  a.href = `${base}/maps/${enc(m.map_id)}/export?version=${enc(version)}${key ? '&api_key=' + enc(key) : ''}`
  a.download = `${m.name}-${version}.zip`
  document.body.append(a)
  a.click()
  a.remove()
}

async function viewMap(site, map) {
  if (!canLeave()) return
  window.location.hash = 'map'
  await selectSite(site, map)
}

export default function MapsPage() {
  const state = useApp()
  const rows = []
  for (const site of state.robotSites.values()) {
    const base = `/api/v1/sites/${enc(site.site_id)}`
    const name = site.name || site.site_id
    if (!site.maps.length) rows.push({ key: site.site_id, cells: [name, '등록된 맵 없음', '—', '—', '—'] })
    for (const m of site.maps) {
      const activate = async (version) => {
        if (!window.confirm(`${site.name} / ${m.name}의 ${version} 버전을 활성화할까요? 배정 로봇에 맵이 전송됩니다.`)) return
        await request(`${base}/maps/${enc(m.map_id)}/activate`, 'POST', { version })
        await loadRobotSites()
        if (site.site_id === app.site) await refreshSite()
        notify('맵 버전을 활성화했습니다.')
      }
      rows.push({
        key: `${site.site_id}/${m.map_id}`,
        cells: [name,
          <div><div>{m.name}</div><small className="muted">{m.map_id}</small></div>,
          m.active_version || '활성 버전 없음',
          <div>
            {m.versions.map((v) => (v.is_active
              ? <span key={v.version} className="ok">{v.version} · 사용 중</span>
              : <Button key={v.version} onClick={() => activate(v.version)}>{v.version}</Button>))}
          </div>,
          <>
            <Button onClick={() => viewMap(site.site_id, m.map_id)}>맵 보기</Button>
            <Button onClick={() => download(m, base)}>다운로드</Button>
            <Button onClick={() => roadmap.generate(base, m)}>로드맵 생성·저장</Button>
            <Button onClick={() => roadmap.toggle(base, m)}>로드맵 경로 전환</Button>
          </>],
      })
    }
  }

  return (
    <section id="page-maps" className="page content-page">
      <Heading title="맵 관리">맵을 업로드하고 현장에서 사용할 버전을 활성화합니다.</Heading>
      <PageContext />
      <Upload />
      <Table heads={['현장', '맵', '활성 버전', '버전 선택·활성화', '']} rows={rows}
        emptyText={state.sites.length ? '현장별 맵을 불러오는 중입니다.' : '현장 설정에서 현장을 등록하세요.'} />
    </section>
  )
}

function Upload() {
  const state = useApp()
  const [target, setTarget] = useState('')
  const [busy, setBusy] = useState(false)
  const form = useRef(null)
  const off = !state.site || busy

  const submit = (e) => {
    e.preventDefault()
    run(async () => {
      const data = new FormData(form.current)
      data.set('activate', form.current.elements.activate.checked ? 'true' : 'false')
      for (const k of ['map_id', 'name', 'despeckle_iterations']) if (!data.get(k)) data.delete(k)
      setBusy(true)
      try {
        const result = await request(`${siteURL()}/maps`, 'POST', data)
        form.current.reset()
        setTarget('')
        await refreshSite()
        await loadSites()
        await loadRobotSites()
        notify(`맵을 업로드했습니다.${result.warnings?.length ? ' ' + result.warnings.join(' / ') : ''}`)
      } finally {
        setBusy(false)
      }
    })
  }

  return (
    <div className="panel">
      <h3>맵 업로드</h3>
      <form id="mapForm" ref={form} onSubmit={submit}>
        <label>대상 맵
          <select name="map_id" value={target} disabled={off} onChange={(e) => setTarget(e.target.value)}>
            <option value="">새 맵</option>
            {(state.detail?.maps || []).map((m) => <option key={m.map_id} value={m.map_id}>{m.name}</option>)}
          </select>
        </label>
        <label>이름<input name="name" maxLength="128" disabled={off} placeholder={target ? `${mapName(target)} (유지)` : 'floor-1 (비우면 파일의 이름)'} /></label>
        <label>맵 파일<input name="files" type="file" multiple required disabled={off} /></label>
        <label>노이즈 정리 횟수<input name="despeckle_iterations" type="number" min="0" max="20" placeholder="0" disabled={off} /></label>
        <label className="check"><input name="activate" type="checkbox" defaultChecked disabled={off} />업로드 후 활성화</label>
        <button className="primary" disabled={off}>맵 업로드</button>
      </form>
      <p className="muted">생성 맵: fms_map.json과 참조 PNG. 벤더 맵: grid_cfg.grid와 항법 PNG. 위치·구역 파일은 선택입니다. 다운로드한 zip 은 그대로 올리면 됩니다. 맵 ID(UUID)는 서버가 발급합니다.</p>
    </div>
  )
}
