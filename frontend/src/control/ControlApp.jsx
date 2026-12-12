import { useEffect, useRef, useState } from 'react'
import { useApp, patch, run, canLeave } from './store.js'
import { opsText } from './ops.js'
import { startLive, refreshAll, loadRobotSites } from './live.js'
import { NAV_GROUPS, PAGES, pageFromHash } from './pages.js'
import MapPage from './pages/MapPage.jsx'
import RobotsPage from './pages/RobotsPage.jsx'
import AlertsPage from './pages/AlertsPage.jsx'
import JobsPage from './pages/JobsPage.jsx'
import PresetsPage from './pages/PresetsPage.jsx'
import OpsPage from './pages/OpsPage.jsx'
import StatsPage from './pages/StatsPage.jsx'
import EventsPage from './pages/EventsPage.jsx'
import SettingsPage from './pages/SettingsPage.jsx'
import { PageContext } from './components/common.jsx'

const VIEWS = { robots: RobotsPage, alerts: AlertsPage, jobs: JobsPage, presets: PresetsPage, ops: OpsPage, stats: StatsPage, events: EventsPage, settings: SettingsPage }

// 로봇·맵 목록이 필요한 화면
const INVENTORY_PAGES = ['maps', 'robots', 'locations', 'elevators', 'settings']

export default function ControlApp() {
  const app = useApp()
  const [page, setPage] = useState(() => pageFromHash(window.location.hash))
  const [navOpen, setNavOpen] = useState(false)
  const toggle = useRef(null)
  const pageRef = useRef(page)

  useEffect(() => startLive(), [])

  useEffect(() => {
    const onHash = () => {
      const next = pageFromHash(window.location.hash)
      if (next === pageRef.current) return
      if (!canLeave()) { window.history.replaceState(null, '', `#${pageRef.current}`); return }
      pageRef.current = next
      setPage(next)
      setNavOpen(false)
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const hasSites = app.sites.length > 0
  useEffect(() => {
    patch({ page })
    document.title = `FMS · ${PAGES[page].title}`
    if (INVENTORY_PAGES.includes(page) && hasSites) run(loadRobotSites)
  }, [page, hasSites])

  useEffect(() => {
    document.body.classList.toggle('nav-open', navOpen)
    if (!navOpen) return undefined
    const onKey = (e) => {
      if (e.key === 'Escape') { setNavOpen(false); toggle.current?.focus() }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [navOpen])

  const { title } = PAGES[page]
  const View = VIEWS[page]
  const banner = opsText(app.ops)
  const unacked = app.alerts.some((a) => !a.acked_by)

  return (
    <>
      {navOpen && <div id="sidebarBackdrop" className="sidebar-backdrop" onClick={() => { setNavOpen(false); toggle.current?.focus() }} />}
      <aside id="sidebar" className="sidebar" aria-label="주 메뉴" aria-hidden={!navOpen}>
        <a className="brand" href="#map">
          <span className="brand-mark">F</span><span>Fleet <b>control</b><small>AMR 운영 시스템</small></span>
        </a>
        <nav>
          {NAV_GROUPS.map((g) => (
            <div key={g.group} style={{ display: 'contents' }}>
              <p className="nav-label">{g.group}</p>
              {g.items.map((key) => (
                <button key={key} type="button" className={key === page ? 'active' : ''}
                  aria-current={key === page ? 'page' : undefined}
                  onClick={() => { setNavOpen(false); window.location.hash = key }}>
                  <span>{PAGES[key].icon}</span>{PAGES[key].title}
                  {key === 'alerts' && !!app.alerts.length && <b className={`nav-badge${unacked ? '' : ' quiet'}`}>{app.alerts.length}</b>}
                </button>
              ))}
            </div>
          ))}
          <p className="nav-label">새 화면</p>
          <a className="nav-link" href="/react/#/"><span>↗</span>React 화면 (미션·재고·AI·Copilot)</a>
        </nav>
        <div className="sidebar-bottom">
          <span id="serverDot" className={`status-dot${app.server.online ? ' online' : ''}`} /><span id="serverStatus">{app.server.text}</span>
        </div>
      </aside>
      <main>
        <header className="topbar">
          <button id="menuToggle" ref={toggle} className="menu-toggle quiet" type="button" aria-controls="sidebar"
            aria-expanded={navOpen} aria-label={navOpen ? '메뉴 닫기' : '메뉴 열기'} onClick={() => setNavOpen(!navOpen)}>
            <span aria-hidden="true">☰</span>
          </button>
          <h1 id="pageTitle">{title}</h1>
          <button id="refresh" className="quiet" title="현재 데이터 새로고침" aria-label="새로고침" onClick={() => run(refreshAll)}>↻</button>
        </header>
        {banner && <div id="opsBanner" className={app.ops?.evacuation?.active ? 'ops-banner danger' : 'ops-banner'} role="alert">{banner}</div>}
        {page === 'map' && <PageContext withMap />}
        <MapPage hidden={page !== 'map'} />
        {View && <View />}
        {page !== 'map' && !View && (
          <>
            <PageContext withMap={!!PAGES[page].map} />
            <section className="page content-page">
              <div className="panel">
                <h3>{title}</h3>
                <p className="muted">아직 React 로 옮기지 않은 화면입니다.</p>
                <p><a href={`/#${page}`}>기존 화면에서 열기</a></p>
              </div>
            </section>
          </>
        )}
        {app.notice && (
          <div id="notice" role="status" className={app.notice.bad ? 'bad' : ''}>
            <span>{app.notice.message}</span>
            <button aria-label="알림 닫기" onClick={() => patch({ notice: null })}>×</button>
          </div>
        )}
      </main>
    </>
  )
}
