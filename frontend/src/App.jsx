import { useCallback, useEffect, useState } from 'react'
import LoginPage from './LoginPage.jsx'
import UsersPage from './UsersPage.jsx'
import PolicyPage from './PolicyPage.jsx'
import ModelsPage from './ModelsPage.jsx'
import TrainingRunsPage from './TrainingRunsPage.jsx'
import DatasetsPage from './DatasetsPage.jsx'
import ExperimentComparePage from './ExperimentComparePage.jsx'
import FaultsPage from './FaultsPage.jsx'
import ScenariosPage from './ScenariosPage.jsx'
import ExperimentRunsPage from './ExperimentRunsPage.jsx'
import MissionsPage from './MissionsPage.jsx'
import MissionDetailPage from './MissionDetailPage.jsx'
import JobDetailPage from './JobDetailPage.jsx'
import InventoryPage from './InventoryPage.jsx'
import DispatchRulesPage from './DispatchRulesPage.jsx'
import RoadmapEditorPage from './RoadmapEditorPage.jsx'
import CopilotPanel, { CopilotButton } from './CopilotPanel.jsx'
import { getStoredUser, logout, storeSession, takeReturnRoute } from './api.js'
import './App.css'

function currentRoute() {
  return window.location.hash.slice(1).split('?')[0] || '/'
}

function navigate(route) {
  window.location.hash = route
}

function App() {
  const [route, setRoute] = useState(currentRoute)
  const [user, setUser] = useState(getStoredUser)

  useEffect(() => {
    const updateRoute = () => setRoute(currentRoute())
    window.addEventListener('hashchange', updateRoute)
    const live = currentRoute()   // 401 처리기가 방금 바꾼 경로 (state 의 route 는 한 박자 늦을 수 있다)
    if (!user && live !== '/login' && live !== '/session-expired') navigate('/login')
    return () => window.removeEventListener('hashchange', updateRoute)
  }, [route, user])

  const onLogin = useCallback((session) => {
    storeSession(session)
    setUser(session.user)
    navigate(takeReturnRoute() || (session.user.role === 'ADMIN' ? '/users' : '/'))
  }, [])

  const onLogout = useCallback(async () => {
    await logout()
    setUser(null)
    navigate('/login')
  }, [])

  if (route === '/session-expired') return <SessionExpiredPage onReset={() => setUser(null)} />
  if (route === '/login') return <LoginPage onLogin={onLogin} />

  return (
    <Shell user={user} onLogout={onLogout}>
      <Page route={route} user={user} />
    </Shell>
  )
}

// 관리자 화면 (경로 → 화면). 관리자가 아니면 홈으로 보인다.
// label 이 있으면 상단 메뉴에 나온다. section 은 메뉴 강조를 같이 받는 경로 접두어 (AI 관리 하위 화면은 AiSectionNav).
const ADMIN_PAGES = {
  '/users': { label: '사용자 관리', page: UsersPage },
  '/ai/models': { label: 'AI 관리', section: '/ai/', page: ModelsPage },
  '/ai/policy': { page: PolicyPage },
  '/ai/training': { page: TrainingRunsPage },
  '/ai/datasets': { page: DatasetsPage },
  '/admin/experiments/scenarios': { label: '실험 시나리오', page: ScenariosPage },
  '/admin/experiments/runs': { label: '실험 실행', page: ExperimentRunsPage },
  '/experiments/compare': { label: '실험 비교', page: ExperimentComparePage },
  '/admin/faults': { label: '장애 주입', page: FaultsPage },
  '/admin/policy': { label: '정책', page: DispatchRulesPage },
  '/admin/roadmap': { label: '로드맵 편집', page: RoadmapEditorPage },
}

// 운영자 이상 화면 (로그인한 누구나 조회, 요청·취소는 운영자 이상). 경로 변수는 정규식으로 받는다.
const OPS_PAGES = {
  '/missions': { label: '미션', page: MissionsPage },
  '/inventory': { label: '재고', page: InventoryPage },
}
const PARAM_PAGES = [
  { pattern: /^\/missions\/(\d+)$/, render: (m, user) => <MissionDetailPage missionId={m[1]} user={user} /> },
  { pattern: /^\/jobs\/(.+)$/, render: (m, user) => <JobDetailPage jobId={decodeURIComponent(m[1])} user={user} /> },
]

function isCurrent(path, item) {
  const route = currentRoute()
  return route === path || (item.section && route.startsWith(item.section))
}

function Page({ route, user }) {
  const ops = OPS_PAGES[route]
  if (ops) {
    const Component = ops.page
    return <Component user={user} />
  }
  for (const p of PARAM_PAGES) {
    const m = route.match(p.pattern)
    if (m) return p.render(m, user)
  }
  const admin = ADMIN_PAGES[route]
  if (admin && user?.role === 'ADMIN') {
    const Component = admin.page
    return <Component />
  }
  return <HomePage user={user} />
}

function Shell({ user, onLogout, children }) {
  const isAdmin = user?.role === 'ADMIN'
  const canAsk = user?.role === 'ADMIN' || user?.role === 'OPERATOR'   // Copilot: 운영자 이상 (API-190)
  const [copilotOpen, setCopilotOpen] = useState(false)

  return (
    <div className="app-shell">
      <header className="topbar">
        <a className="brand" href="#/">
          <span className="brand-mark">F</span>
          <span>WAYPOINT <strong>FMS</strong></span>
        </a>
        <nav className="main-nav" aria-label="주 메뉴">
          <a href="#/" aria-current={currentRoute() === '/' ? 'page' : undefined}>홈</a>
          <a href="/#map" title="기존 관제 화면 (같은 로그인으로 사용)">관제</a>
          {Object.entries(OPS_PAGES).map(([path, item]) => (
            <a key={path} href={`#${path}`}
              aria-current={currentRoute() === path || currentRoute().startsWith(`${path}/`) ? 'page' : undefined}>
              {item.label}
            </a>
          ))}
          {isAdmin && Object.entries(ADMIN_PAGES).filter(([, item]) => item.label).map(([path, item]) => (
            <a key={path} href={`#${path}`} aria-current={isCurrent(path, item) ? 'page' : undefined}>
              {item.label}
            </a>
          ))}
        </nav>
        <div className="account-menu">
          {canAsk && <CopilotButton onOpen={() => setCopilotOpen((v) => !v)} />}
          <span className="account-name">{user?.name || user?.login_id}</span>
          <span className="role-pill">{user?.role}</span>
          <button className="button button-quiet" onClick={onLogout}>로그아웃</button>
        </div>
      </header>
      <main className="page-content">{children}</main>
      {canAsk && copilotOpen && <CopilotPanel route={currentRoute()} onClose={() => setCopilotOpen(false)} />}
    </div>
  )
}

// 기존 관제 화면(static, `/`)의 페이지. React 로그인 토큰을 그대로 써서 같은 탭에서 연다 (fms.js fmsAuth).
export const CONTROL_PAGES = [
  { group: '상황 관제', items: [['map', '◎', '실시간 맵'], ['robots', '▣', '로봇'], ['alerts', '⚑', '알림']] },
  { group: '작업 운영', items: [['jobs', '≡', '작업 게시판'], ['presets', '▤', '작업 프리셋']] },
  { group: '인프라', items: [['maps', '▱', '맵 관리'], ['pixels', '▦', '맵 픽셀 수정'], ['locations', '⌖', '목적지·도킹'],
    ['elevators', '⇅', '엘리베이터']] },
  { group: '운영 분석', items: [['ops', '⏻', '운영 제어'], ['stats', '▥', '통계'], ['events', '☰', '이력']] },
  { group: '설정', items: [['settings', '⚙', '현장 설정']] },
]

function HomePage({ user }) {
  return (
    <section className="welcome-panel">
      <div>
        <p className="eyebrow">WORKSPACE</p>
        <h1>안녕하세요, {user?.name || user?.login_id}님</h1>
        <p>관제 화면은 지금 로그인한 계정으로 바로 쓸 수 있습니다. 관제 화면 왼쪽 메뉴 맨 아래 「React 화면」으로 돌아옵니다.</p>
        <div className="control-links">
          {CONTROL_PAGES.map((g) => (
            <div key={g.group} className="control-group">
              <p className="eyebrow">{g.group}</p>
              {g.items.map(([page, icon, label]) => (
                <a key={page} className="button button-quiet" href={`/#${page}`}><span aria-hidden="true">{icon}</span>{label}</a>
              ))}
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}

// SC-E01 세션 만료: API 가 401 을 돌려주면 공통 요청 함수가 이 화면으로 보낸다. 다시 로그인하면 원래 화면으로.
function SessionExpiredPage({ onReset }) {
  useEffect(() => { onReset() }, [onReset])
  return (
    <main className="page-content">
    <section className="welcome-panel session-expired" role="alert">
      <div>
        <p className="eyebrow">SESSION</p>
        <h1>로그인 세션이 만료되었습니다</h1>
        <p>보안을 위해 다시 로그인해 주세요. 로그인하면 보던 화면으로 돌아갑니다.</p>
        <a className="button button-primary" href="#/login">로그인</a>
      </div>
    </section>
    </main>
  )
}

export default App
