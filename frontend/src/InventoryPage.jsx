import { useCallback, useEffect, useState } from 'react'
import { request } from './api.js'
import { SitePicker, useSite } from './site.jsx'
import './UsersPage.css'
import './OpsPages.css'

// 재고 현황 (SC-U10, FR-U-20 · API-170·172·175): 자재별 수량, 자리(보관 슬롯·스테이션·버퍼)별 컨테이너와 잠금.
const ROLES = { storage: '보관', station: '스테이션', buffer: '버퍼' }
const C_STATUS = { STORED: '보관', AT_STATION: '스테이션', IN_TRANSIT: '이동 중', EMPTY: '빈 박스', HOLD: '보류' }

function InventoryPage() {
  const { sites, site, setSite, error: siteError } = useSite()
  const [items, setItems] = useState([])
  const [slots, setSlots] = useState([])
  const [carried, setCarried] = useState([])
  const [role, setRole] = useState('')
  const [query, setQuery] = useState('')
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    if (!site) return
    const s = encodeURIComponent(site)
    try {
      const [it, sl, onRobot] = await Promise.all([
        request(`/items?with_stock=true&site_id=${s}`),
        request(`/sites/${s}/inventory/slots`),
        request(`/sites/${s}/containers?robot_id=*&size=100`),
      ])
      setItems(it.items)
      setSlots(sl.items)
      setCarried(onRobot.items)
      setError('')
    } catch (err) {
      setError(err.message)
    }
  }, [site])

  useEffect(() => {
    load()
    const timer = setInterval(load, 3000)
    return () => clearInterval(timer)
  }, [load])

  const q = query.trim().toLowerCase()
  const shown = slots.filter((s) => (!role || s.role === role)
    && (!q || [s.name, s.container_id, s.item_code].some((v) => v && v.toLowerCase().includes(q))))
  const used = slots.filter((s) => s.container_id).length

  return (
    <div className="users-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">INVENTORY · SC-U10</p>
          <h1>재고</h1>
          <p>자재별 수량과 자리마다 놓인 컨테이너, 미션 잠금을 봅니다. 3초마다 갱신합니다.</p>
        </div>
        <SitePicker sites={sites} site={site} setSite={setSite} />
      </div>
      {(error || siteError) && <p className="feedback error" role="alert">{error || siteError}</p>}

      <section className="panel table-panel">
        <div className="section-heading table-heading"><div><p className="eyebrow">ITEMS</p><h2>자재별 수량 <span className="count">{items.length}</span></h2></div></div>
        <div className="table-scroll">
          <table>
            <thead><tr><th>자재</th><th>이름</th><th>보관</th><th>잠김(미션)</th><th>가용</th><th>스테이션</th></tr></thead>
            <tbody>
              {items.length === 0 && <tr><td colSpan="6" className="empty">자재가 없습니다.</td></tr>}
              {items.map((i) => (
                <tr key={i.item_code}>
                  <td>{i.item_code}</td><td>{i.name || '—'}</td><td>{i.stored}</td><td>{i.locked}</td>
                  <td className={i.stored - i.locked <= 0 ? 'danger' : ''}><strong>{i.stored - i.locked}</strong></td><td>{i.at_station}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="panel table-panel">
        <div className="section-heading table-heading">
          <div><p className="eyebrow">SLOTS</p><h2>자리 현황 <span className="count">{used}/{slots.length} 사용</span></h2></div>
          <div className="filters">
            <select aria-label="용도" value={role} onChange={(e) => setRole(e.target.value)}>
              <option value="">모든 자리</option>
              {Object.entries(ROLES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <input type="search" placeholder="자리·컨테이너·자재 검색" value={query} onChange={(e) => setQuery(e.target.value)} />
          </div>
        </div>
        <div className="table-scroll">
          <table>
            <thead><tr><th>자리</th><th>용도</th><th>컨테이너</th><th>자재</th><th>수량</th><th>상태</th><th>잠금</th></tr></thead>
            <tbody>
              {shown.length === 0 && <tr><td colSpan="7" className="empty">해당하는 자리가 없습니다.</td></tr>}
              {shown.map((s) => (
                <tr key={s.name}>
                  <td>{s.name}</td><td>{ROLES[s.role] || s.role}</td><td>{s.container_id || <span className="muted">비어 있음</span>}</td>
                  <td>{s.item_code || '—'}</td><td>{s.qty ?? '—'}</td><td>{s.status ? (C_STATUS[s.status] || s.status) : '—'}</td>
                  <td>
                    {s.reserved_mission_id && <a href={`#/missions/${s.reserved_mission_id}`}>M-{String(s.reserved_mission_id).padStart(4, '0')}</a>}
                    {s.reserved_job_id && <> <a href={`#/jobs/${encodeURIComponent(s.reserved_job_id)}`}>{s.reserved_job_id}</a></>}
                    {!s.reserved_mission_id && !s.reserved_job_id && '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {carried.length > 0 && (
        <section className="panel table-panel">
          <div className="section-heading table-heading"><div><p className="eyebrow">ON ROBOT</p><h2>로봇에 실린 컨테이너 <span className="count">{carried.length}</span></h2></div></div>
          <div className="table-scroll">
            <table>
              <thead><tr><th>컨테이너</th><th>로봇</th><th>자재</th><th>수량</th></tr></thead>
              <tbody>
                {carried.map((c) => (
                  <tr key={c.container_id}><td>{c.container_id}</td><td>{c.robot_id}</td><td>{c.item_code || '—'}</td><td>{c.qty}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  )
}

export default InventoryPage
