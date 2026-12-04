import { useCallback, useEffect, useState } from 'react'
import { request } from './api.js'
import './UsersPage.css'

const ROLE_LABELS = {
  ADMIN: '관리자',
  OPERATOR: '운영자',
  TRAINER: '교육 담당',
}

function UsersPage() {
  const [users, setUsers] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [editing, setEditing] = useState(null)
  const [resettingId, setResettingId] = useState(null)
  const [password, setPassword] = useState('')

  const loadUsers = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const result = await request('/users')
      setUsers(result.users)
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    loadUsers()
  }, [loadUsers])

  async function saveUser(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const userData = {
      login_id: form.get('login_id'),
      name: form.get('name'),
      role: form.get('role'),
      is_active: form.get('is_active') === 'on',
    }
    if (!editing.user_id) userData.password = form.get('password')

    try {
      await request(editing.user_id ? `/users/${editing.user_id}` : '/users', {
        method: editing.user_id ? 'PATCH' : 'POST',
        body: JSON.stringify(userData),
      })
      setEditing(null)
      setNotice(editing.user_id ? '계정 정보를 수정했습니다.' : '계정을 생성했습니다.')
      await loadUsers()
    } catch (err) {
      setError(err.message)
    }
  }

  async function resetPassword(event) {
    event.preventDefault()
    try {
      await request(`/users/${resettingId}/password`, {
        method: 'POST',
        body: JSON.stringify({ password }),
      })
      setResettingId(null)
      setPassword('')
      setNotice('비밀번호를 초기화했습니다.')
    } catch (err) {
      setError(err.message)
    }
  }

  async function deleteUser(user) {
    if (!window.confirm(`${user.login_id} 계정을 삭제할까요?`)) return
    try {
      await request(`/users/${user.user_id}`, { method: 'DELETE' })
      setNotice('계정을 삭제했습니다.')
      await loadUsers()
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className="users-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">ADMINISTRATION</p>
          <h1>사용자 관리</h1>
          <p>계정을 생성하고 역할과 접근 상태를 관리합니다.</p>
        </div>
        <button className="button button-primary" onClick={() => setEditing({})}>
          <span aria-hidden="true">＋</span> 계정 추가
        </button>
      </div>

      {error && <p className="feedback error" role="alert">{error}</p>}
      {notice && <p className="feedback success" role="status">{notice}</p>}

      {editing && (
        <form className="panel user-form" onSubmit={saveUser}>
          <div className="section-heading">
            <div>
              <p className="eyebrow">{editing.user_id ? 'ACCOUNT' : 'NEW ACCOUNT'}</p>
              <h2>{editing.user_id ? '계정 정보 수정' : '새 계정 생성'}</h2>
            </div>
            <button type="button" className="button button-quiet" onClick={() => setEditing(null)}>
              닫기
            </button>
          </div>
          <div className="form-grid">
            <label className="field">
              <span>아이디</span>
              <input
                name="login_id"
                required
                minLength="4"
                maxLength="50"
                pattern="[A-Za-z0-9_]{4,50}"
                title="영문, 숫자, 밑줄로 이루어진 4~50자 아이디를 입력하세요."
                defaultValue={editing.login_id || ''}
              />
            </label>
            <label className="field">
              <span>이름</span>
              <input name="name" required maxLength="64" defaultValue={editing.name || ''} />
            </label>
            {!editing.user_id && (
              <label className="field">
                <span>초기 비밀번호</span>
                <input
                  name="password"
                  type="password"
                  required
                  minLength="8"
                  maxLength="72"
                  pattern="(?=.*[A-Za-z])(?=.*[0-9]).{8,72}"
                  title="영문과 숫자를 포함한 8~72자 비밀번호를 입력하세요."
                  autoComplete="new-password"
                />
              </label>
            )}
            <label className="field">
              <span>역할</span>
              <select name="role" defaultValue={editing.role || 'OPERATOR'}>
                {Object.entries(ROLE_LABELS).map(([role, label]) => (
                  <option key={role} value={role}>{label} ({role})</option>
                ))}
              </select>
            </label>
            <label className="check-field">
              <input name="is_active" type="checkbox" defaultChecked={editing.is_active ?? true} />
              <span>계정 활성화</span>
            </label>
          </div>
          <div className="form-actions">
            <button type="button" className="button button-secondary" onClick={() => setEditing(null)}>
              취소
            </button>
            <button className="button button-primary">
              {editing.user_id ? '변경 저장' : '계정 생성'}
            </button>
          </div>
        </form>
      )}

      <section className="panel table-panel">
        <div className="section-heading table-heading">
          <div>
            <p className="eyebrow">ACCOUNTS</p>
            <h2>계정 목록 <span className="count">{users.length}</span></h2>
          </div>
          <button className="button button-secondary" onClick={loadUsers} disabled={loading}>
            새로고침
          </button>
        </div>
        {loading ? (
          <p className="empty-state">계정 목록을 불러오는 중입니다…</p>
        ) : users.length === 0 ? (
          <p className="empty-state">등록된 계정이 없습니다.</p>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr><th>사용자</th><th>역할</th><th>상태</th><th>최근 로그인</th><th>관리</th></tr>
              </thead>
              <tbody>
                {users.map((user) => (
                  <tr key={user.user_id}>
                    <td>
                      <strong>{user.name}</strong>
                      <small className="subtext">{user.login_id}</small>
                    </td>
                    <td><span className={`role-pill role-${user.role.toLowerCase()}`}>{ROLE_LABELS[user.role]}</span></td>
                    <td><span className={`status-label ${user.is_active ? 'is-active' : 'is-inactive'}`}>
                      {user.is_active ? '활성' : '비활성'}
                    </span></td>
                    <td>{user.last_login_at ? new Date(user.last_login_at).toLocaleString('ko-KR') : '로그인 기록 없음'}</td>
                    <td>
                      <div className="row-actions">
                        <button className="text-button" onClick={() => setEditing(user)}>수정</button>
                        <button className="text-button" onClick={() => { setResettingId(user.user_id); setPassword('') }}>
                          비밀번호 초기화
                        </button>
                        <button className="text-button danger-text" onClick={() => deleteUser(user)}>삭제</button>
                      </div>
                      {resettingId === user.user_id && (
                        <form className="reset-form" onSubmit={resetPassword}>
                          <input
                            aria-label={`${user.login_id} 새 비밀번호`}
                            type="password"
                            minLength="8"
                            maxLength="72"
                            pattern="(?=.*[A-Za-z])(?=.*[0-9]).{8,72}"
                            title="영문과 숫자를 포함한 8~72자 비밀번호를 입력하세요."
                            required
                            autoComplete="new-password"
                            placeholder="새 비밀번호 (8자 이상)"
                            value={password}
                            onChange={(event) => setPassword(event.target.value)}
                          />
                          <button className="button button-primary button-small">초기화</button>
                          <button type="button" className="button button-quiet button-small" onClick={() => setResettingId(null)}>
                            취소
                          </button>
                        </form>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}

export default UsersPage
