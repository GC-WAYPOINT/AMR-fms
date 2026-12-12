import { useEffect, useRef, useState } from 'react'
import { useApp, patch, run, canLeave } from './store.js'
import { opsText } from './ops.js'
import { startLive, refreshAll, loadRobotSites } from './live.js'
import { NAV_GROUPS, PAGES, pageFromRoute } from './pages.js'
import { ADMIN_PAGES, OPS_PAGES, resolveRoute } from '../routes.jsx'
import CopilotPanel, { CopilotButton } from '../CopilotPanel.jsx'
import MapPage from './pages/MapPage.jsx'
import RobotsPage from './pages/RobotsPage.jsx'
import AlertsPage from './pages/AlertsPage.jsx'
import JobsPage from './pages/JobsPage.jsx'
import PresetsPage from './pages/PresetsPage.jsx'
import OpsPage from './pages/OpsPage.jsx'
import StatsPage from './pages/StatsPage.jsx'
import EventsPage from './pages/EventsPage.jsx'
import SettingsPage from './pages/SettingsPage.jsx'
import MapsPage from './pages/MapsPage.jsx'
import PixelsPage from './pages/PixelsPage.jsx'
import LocationsPage from './pages/LocationsPage.jsx'
import ElevatorsPage from './pages/ElevatorsPage.jsx'
import { PageContext } from './components/common.jsx'

const VIEWS = { robots: RobotsPage, alerts: AlertsPage, jobs: JobsPage, presets: PresetsPage, ops: OpsPage, stats: StatsPage, events: EventsPage, settings: SettingsPage,
  maps: MapsPage, pixels: PixelsPage, locations: LocationsPage, elevators: ElevatorsPage }

// 로봇·맵 목록이 필요한 화면
const INVENTORY_PAGES = ['maps', 'robots', 'locations', 'elevators', 'settings']

// 업무·관리자 메뉴를 관제 메뉴 그룹에 붙인다. 업무 화면은 누구에게나(누르면 로그인), 관리자 화면은 관리자에게만.
function menu(user) {
  const extra = [...Object.entries(OPS_PAGES), ...(user?.role === 'ADMIN' ? Object.entries(ADMIN_PAGES) : [])]
    .filter(([, item]) => item.label)
  const groups = NAV_GROUPS.map((g) => ({
    group: g.group, items: g.items.map((key) => ({ hash: key, icon: PAGES[key].icon, label: PAGES[key].title })),
  }))
  for (const [hash, item] of extra) {
    let group = groups.find((g) => g.group === item.group)
    if (!group) groups.push(group = { group: item.group, items: [] })
    group.items.push({ hash, icon: item.icon, label: item.label, section: item.section })
  }
  return groups
}

export default function ControlApp({ route, user, onLogout }) {
  const app = useApp()
  const [navOpen, setNavOpen] = useState(false)
  const [copilotOpen, setCopilotOpen] = useState(false)
  const toggle = useRef(null)
  const shown = useRef(route)
  // 저장 안 한 편집이 있으면 화면을 옮기지 않는다 (해시를 되돌린다).
  const [current, setCurrent] = useState(route)

  useEffect(() => startLive(), [])

  useEffect(() => {
    if (route === shown.current) return
    if (!canLeave()) { window.history.replaceState(null, '', `#${shown.current}`); window.dispatchEvent(new HashChangeEvent('hashchange')); return }
    shown.current = route
    setCurrent(route)
    setNavOpen(false)
  }, [route])

  const admin = current.startsWith('/') && current !== '/' ? resolveRoute(current, user) : null
  const page = admin ? 'admin' : pageFromRoute(current)
  const title = admin ? admin.title : PAGES[page].title

  const hasSites = app.sites.length > 0
  useEffect(() => {
    patch({ page })
    document.title = `FMS · ${title}`
    if (INVENTORY_PAGES.includes(page) && hasSites) run(loadRobotSites)
  }, [page, title, hasSites])

  useEffect(() => {
    document.body.classList.toggle('nav-open', navOpen)
    if (!navOpen) return undefined
    const onKey = (e) => {
      if (e.key === 'Escape') { setNavOpen(false); toggle.current?.focus() }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [navOpen])

  const View = VIEWS[page]
  const banner = opsText(app.ops)
  const unacked = app.alerts.some((a) => !a.acked_by)
  const canAsk = user?.role === 'ADMIN' || user?.role === 'OPERATOR'   // Copilot: 운영자 이상 (API-190)
  const isCurrent = (item) => (admin
    ? current === item.hash || current.startsWith(`${item.hash}/`) || (item.section && current.startsWith(item.section))
    : item.hash === page)

  return (
    <>
      {navOpen && <div id="sidebarBackdrop" className="sidebar-backdrop" onClick={() => { setNavOpen(false); toggle.current?.focus() }} />}
      <aside id="sidebar" className="sidebar" aria-label="주 메뉴" aria-hidden={!navOpen}>
        <a className="brand" href="#map">
          <span className="brand-mark">F</span><span>Fleet <b>control</b><small>AMR 운영 시스템</small></span>
        </a>
        <nav>
          {menu(user).map((g) => (
            <div key={g.group} style={{ display: 'contents' }}>
              <p className="nav-label">{g.group}</p>
              {g.items.map((item) => (
                <button key={item.hash} type="button" className={isCurrent(item) ? 'active' : ''}
                  aria-current={isCurrent(item) ? 'page' : undefined}
                  onClick={() => { setNavOpen(false); window.location.hash = item.hash }}>
                  <span>{item.icon}</span>{item.label}
                  {item.hash === 'alerts' && !!app.alerts.length && <b className={`nav-badge${unacked ? '' : ' quiet'}`}>{app.alerts.length}</b>}
                </button>
              ))}
            </div>
          ))}
          {!admin && <a className="nav-link" href={`/#${page}`} title="전환 전까지 남겨 둔 static 화면"><span>↗</span>기존 관제 화면</a>}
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
          <div className="topbar-actions">
            {canAsk && <CopilotButton onOpen={() => setCopilotOpen((v) => !v)} />}
            {user ? (
              <>
                <span className="account-name">{user.name || user.login_id}</span>
                <span className="role-pill">{user.role}</span>
                <button type="button" className="quiet" onClick={onLogout}>로그아웃</button>
              </>
            ) : <a className="account-login" href="#/login">로그인</a>}
            <button id="refresh" className="quiet" title="현재 데이터 새로고침" aria-label="새로고침" onClick={() => run(refreshAll)}>↻</button>
          </div>
        </header>
        {banner && <div id="opsBanner" className={app.ops?.evacuation?.active ? 'ops-banner danger' : 'ops-banner'} role="alert">{banner}</div>}
        {page === 'map' && <PageContext withMap />}
        <MapPage hidden={page !== 'map'} />
        {View && <View />}
        {admin && <section key={current} className="page content-page admin-screen">{admin.element}</section>}
        {app.notice && (
          <div id="notice" role="status" className={app.notice.bad ? 'bad' : ''}>
            <span>{app.notice.message}</span>
            <button aria-label="알림 닫기" onClick={() => patch({ notice: null })}>×</button>
          </div>
        )}
      </main>
      {canAsk && copilotOpen && <CopilotPanel route={admin ? current : `/${page}`} siteId={admin ? undefined : app.site} onClose={() => setCopilotOpen(false)} />}
    </>
  )
}
