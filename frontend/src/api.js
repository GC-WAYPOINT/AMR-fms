const TOKEN_KEY = 'fms.accessToken'
const USER_KEY = 'fms.user'
const API_ROOT = '/api/v1'
const RETURN_KEY = 'fms.returnTo'

// 세션 만료 뒤 다시 로그인하면 돌아갈 화면 (FR-U-02, SC-E01)
export function takeReturnRoute() {
  const route = sessionStorage.getItem(RETURN_KEY)
  sessionStorage.removeItem(RETURN_KEY)
  return route && !['/login', '/session-expired'].includes(route) ? route : null
}

// 로그아웃 (API-002): 서버에서 토큰을 폐기한 뒤 지운다. 서버가 응답하지 않아도 화면 세션은 끝낸다.
export async function logout() {
  const token = sessionStorage.getItem(TOKEN_KEY)
  if (token) {
    await fetch(`${API_ROOT}/auth/logout`, { method: 'POST', headers: { Authorization: `Bearer ${token}` } })
      .catch(() => {})
  }
  clearSession()
}

export function getStoredUser() {
  try {
    return JSON.parse(sessionStorage.getItem(USER_KEY) || 'null')
  } catch {
    clearSession()
    return null
  }
}

export function storeSession(session) {
  sessionStorage.setItem(TOKEN_KEY, session.access_token)
  sessionStorage.setItem(USER_KEY, JSON.stringify(session.user))
}

export function clearSession() {
  sessionStorage.removeItem(TOKEN_KEY)
  sessionStorage.removeItem(USER_KEY)
}

// FastAPI 검증 오류(detail 이 [{loc, msg}] 배열)도 읽을 수 있는 문장으로 바꾼다
function describeError(detail) {
  if (!detail) return ''
  if (typeof detail === 'string') return detail
  if (typeof detail.message === 'string') return detail.message   // {code, message} 형식 (Copilot 등)
  if (Array.isArray(detail)) {
    return detail.map((d) => `${(d.loc || []).filter((x) => x !== 'body').join('.')}: ${d.msg}`).join(' / ')
  }
  return JSON.stringify(detail)
}

export async function request(path, options = {}) {
  const token = sessionStorage.getItem(TOKEN_KEY)
  const headers = new Headers(options.headers)
  if (options.body) headers.set('Content-Type', 'application/json')
  if (token) headers.set('Authorization', `Bearer ${token}`)

  const response = await fetch(`${API_ROOT}${path}`, { ...options, headers })
  const result = await response.json().catch(() => ({}))
  if (!response.ok) {
    if (response.status === 401 && token) {
      // 동시에 401 을 받은 다른 요청이 이미 만료 화면으로 보냈으면 돌아갈 경로를 덮어쓰지 않는다
      const route = window.location.hash.slice(1).split('?')[0] || '/'
      if (route !== '/session-expired' && route !== '/login') sessionStorage.setItem(RETURN_KEY, route)
      clearSession()
      window.location.hash = '#/session-expired'
    }
    throw new Error(describeError(result.detail) || `요청에 실패했습니다 (${response.status})`)
  }
  return result
}
