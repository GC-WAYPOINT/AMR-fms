import { useCallback, useEffect, useState } from 'react'
import LoginPage from './LoginPage.jsx'
import UsersPage from './UsersPage.jsx'
import PolicyPage from './PolicyPage.jsx'
import ModelsPage from './ModelsPage.jsx'
import TrainingRunsPage from './TrainingRunsPage.jsx'
import DatasetsPage from './DatasetsPage.jsx'
import ExperimentComparePage from './ExperimentComparePage.jsx'
import { clearSession, getStoredUser, storeSession } from './api.js'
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
    if (!user && route !== '/login') navigate('/login')
    return () => window.removeEventListener('hashchange', updateRoute)
  }, [route, user])

  const onLogin = useCallback((session) => {
    storeSession(session)
    setUser(session.user)
    navigate(session.user.role === 'ADMIN' ? '/users' : '/')
  }, [])

  const onLogout = useCallback(() => {
    clearSession()
    setUser(null)
    navigate('/login')
  }, [])

  if (route === '/login') return <LoginPage onLogin={onLogin} />

  const adminPages = {
    '/ai/policy': <PolicyPage />,
    '/ai/models': <ModelsPage />,
    '/ai/training': <TrainingRunsPage />,
    '/ai/datasets': <DatasetsPage />,
    '/experiments/compare': <ExperimentComparePage />,
  }

  return (
    <Shell user={user} onLogout={onLogout}>
      {user?.role === 'ADMIN' && route === '/users'
        ? <UsersPage />
        : user?.role === 'ADMIN' && adminPages[route]
          ? adminPages[route]
          : <HomePage user={user} />}
    </Shell>
  )
}

function Shell({ user, onLogout, children }) {
  const isAdmin = user?.role === 'ADMIN'

  return (
    <div className="app-shell">
      <header className="topbar">
        <a className="brand" href="#/">
          <span className="brand-mark">F</span>
          <span>WAYPOINT <strong>FMS</strong></span>
        </a>
        <nav className="main-nav" aria-label="주 메뉴">
          <a href="#/" aria-current={currentRoute() === '/' ? 'page' : undefined}>홈</a>
          {isAdmin && (
            <>
              <a href="#/users" aria-current={currentRoute() === '/users' ? 'page' : undefined}>
                사용자 관리
              </a>
              <a href="#/ai/models" aria-current={currentRoute().startsWith('/ai/') ? 'page' : undefined}>
                AI 관리
              </a>
              <a href="#/experiments/compare" aria-current={currentRoute() === '/experiments/compare' ? 'page' : undefined}>
                실험 비교
              </a>
            </>
          )}
        </nav>
        <div className="account-menu">
          <span className="account-name">{user?.name || user?.login_id}</span>
          <span className="role-pill">{user?.role}</span>
          <button className="button button-quiet" onClick={onLogout}>로그아웃</button>
        </div>
      </header>
      <main className="page-content">{children}</main>
    </div>
  )
}

function HomePage({ user }) {
  return (
    <section className="welcome-panel">
      <div>
        <p className="eyebrow">WORKSPACE</p>
        <h1>안녕하세요, {user?.name || user?.login_id}님</h1>
        <p>로그인되었습니다. 관제와 맵 편집은 기존 화면에서 계속 이용할 수 있습니다.</p>
        <a className="button button-primary" href="/">기존 관제 화면 열기</a>
      </div>
    </section>
  )
}

export default App
