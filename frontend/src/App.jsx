import { useCallback, useEffect, useState } from 'react'
import LoginPage from './LoginPage.jsx'
import ControlApp from './control/ControlApp.jsx'
import { fmsAuth } from './control/api.js'
import { getStoredUser, logout, storeSession, takeReturnRoute } from './api.js'

// 해시: '#map' 처럼 '/' 없이 시작하면 관제 화면, '#/...' 는 업무·관리자 화면과 로그인.
const currentRoute = () => window.location.hash.slice(1).split('?')[0]
const RETURN_KEY = 'fms.returnTo'

function navigate(route) {
  window.location.hash = route
}

export default function App() {
  const [route, setRoute] = useState(currentRoute)
  const [user, setUser] = useState(getStoredUser)
  const [authEnabled, setAuthEnabled] = useState(null)   // null: 확인 중

  useEffect(() => {
    const updateRoute = () => setRoute(currentRoute())
    window.addEventListener('hashchange', updateRoute)
    return () => window.removeEventListener('hashchange', updateRoute)
  }, [])

  useEffect(() => {
    fetch('/api/v1/auth/me').then((r) => r.json())
      .then((r) => setAuthEnabled(!!r.enabled))
      .catch(() => setAuthEnabled(false))
  }, [])

  // 인증을 켠 서버: 토큰도 API 키도 없으면 로그인부터. 업무·관리자 화면은 항상 로그인이 필요하다.
  const needsLogin = !user && authEnabled !== null && route !== '/login' && route !== '/session-expired'
    && ((authEnabled && !fmsAuth.get()) || (route.startsWith('/') && route !== '/'))

  useEffect(() => {
    if (!needsLogin) return
    if (route) sessionStorage.setItem(RETURN_KEY, route)
    navigate('/login')
  }, [needsLogin, route])

  const onLogin = useCallback((session) => {
    storeSession(session)
    setUser(session.user)
    navigate(takeReturnRoute() || (session.user.role === 'ADMIN' ? '/users' : 'map'))
  }, [])

  const onLogout = useCallback(async () => {
    await logout()
    setUser(null)
    navigate(authEnabled ? '/login' : 'map')
  }, [authEnabled])

  if (route === '/session-expired') return <SessionExpiredPage onReset={() => setUser(null)} />
  if (route === '/login') return <LoginPage onLogin={onLogin} />
  if (authEnabled === null || needsLogin) return null

  return <ControlApp route={route} user={user} onLogout={onLogout} />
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
