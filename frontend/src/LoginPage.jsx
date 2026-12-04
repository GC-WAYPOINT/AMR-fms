import { useState } from 'react'
import { request } from './api.js'
import './LoginPage.css'

function LoginPage({ onLogin }) {
  const [loginId, setLoginId] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(
    window.location.hash.includes('expired=1') ? '로그인 세션이 만료되었습니다. 다시 로그인해 주세요.' : '',
  )

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const session = await request('/auth/login', {
        method: 'POST',
        body: JSON.stringify({ login_id: loginId, password }),
      })
      onLogin(session)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="login-layout">
      <section className="login-aside">
        <a className="brand brand-light" href="/">
          <span className="brand-mark">F</span>
          <span>WAYPOINT <strong>FMS</strong></span>
        </a>
        <div className="login-message">
          <p className="eyebrow">FLEET MANAGEMENT SYSTEM</p>
          <h1>현장의 흐름을<br />한눈에 관리하세요.</h1>
          <p>계정으로 로그인해 플릿 운영 화면에 접속합니다.</p>
        </div>
        <span className="aside-foot">WAYPOINT · AMR OPERATIONS</span>
      </section>
      <section className="login-main">
        <form className="login-card" onSubmit={submit}>
          <div className="mobile-brand brand">
            <span className="brand-mark">F</span>
            <span>WAYPOINT <strong>FMS</strong></span>
          </div>
          <p className="eyebrow">계정 로그인</p>
          <h2>다시 오신 것을 환영합니다</h2>
          <p className="form-intro">아이디와 비밀번호를 입력해 주세요.</p>
          <label className="field">
            <span>아이디</span>
            <input
              autoComplete="username"
              autoFocus
              minLength="4"
              maxLength="50"
              pattern="[A-Za-z0-9_]{4,50}"
              title="영문, 숫자, 밑줄로 이루어진 4~50자 아이디를 입력하세요."
              required
              value={loginId}
              onChange={(event) => setLoginId(event.target.value)}
              placeholder="로그인 아이디"
            />
          </label>
          <label className="field">
            <span>비밀번호</span>
            <input
              autoComplete="current-password"
              required
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder="비밀번호"
            />
          </label>
          {error && <p className="feedback error" role="alert">{error}</p>}
          <button className="button button-primary button-wide" disabled={busy}>
            {busy ? '로그인 중…' : '로그인'}
          </button>
          <p className="login-foot">계정 접근에 문제가 있으면 시스템 관리자에게 문의하세요.</p>
        </form>
      </section>
    </main>
  )
}

export default LoginPage
