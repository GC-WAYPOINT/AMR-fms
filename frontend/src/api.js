const TOKEN_KEY = 'fms.accessToken'
const USER_KEY = 'fms.user'
const API_ROOT = '/api/v1'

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

export async function request(path, options = {}) {
  const token = sessionStorage.getItem(TOKEN_KEY)
  const headers = new Headers(options.headers)
  if (options.body) headers.set('Content-Type', 'application/json')
  if (token) headers.set('Authorization', `Bearer ${token}`)

  const response = await fetch(`${API_ROOT}${path}`, { ...options, headers })
  const result = await response.json().catch(() => ({}))
  if (!response.ok) {
    if (response.status === 401 && token) {
      clearSession()
      window.location.hash = '#/login?expired=1'
    }
    throw new Error(result.detail || `요청에 실패했습니다 (${response.status})`)
  }
  return result
}
