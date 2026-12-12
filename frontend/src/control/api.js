// static/fms.js 의 요청·인증·선택 기억을 그대로 옮긴 것. 저장 키가 같아 두 화면이 로그인과 선택을 공유한다.
import { app } from './store.js'

export const enc = encodeURIComponent
export const siteURL = () => `/api/v1/sites/${enc(app.site)}`
export const mapURL = () => `${siteURL()}/maps/${enc(app.map)}`

let asked = false   // API 키는 한 번만 묻는다 (주기 갱신마다 창이 뜨지 않게)

// 인증(FMS_AUTH=1)을 켠 서버: 저장한 API 키를 쓰고, 없으면 React 화면에서 로그인한 토큰(같은 탭)을 쓴다.
export const fmsAuth = {
  get() { try { return localStorage.getItem('fmsApiKey') || sessionStorage.getItem('fms.accessToken') || '' } catch { return '' } },
  fromReact() { try { return !localStorage.getItem('fmsApiKey') && !!sessionStorage.getItem('fms.accessToken') } catch { return false } },
  set(key) { try { key ? localStorage.setItem('fmsApiKey', key) : localStorage.removeItem('fmsApiKey') } catch { /* 저장소 없음 */ } },
}

// 마지막으로 고른 현장·맵 (새로고침해도 유지, FMS-MP-20)
export const lastSelection = {
  get() { try { return JSON.parse(localStorage.getItem('fmsLastSelection') || 'null') } catch { return null } },
  save() {
    try {
      if (app.site) localStorage.setItem('fmsLastSelection', JSON.stringify({ site: app.site, map: app.map }))
      else localStorage.removeItem('fmsLastSelection')
    } catch { /* 저장소 없음 */ }
  },
}

function handleUnauthorized() {
  if (asked) return
  asked = true
  if (fmsAuth.fromReact()) {
    try { sessionStorage.removeItem('fms.accessToken'); sessionStorage.removeItem('fms.user') } catch { /* 저장소 없음 */ }
    window.location.href = '/react/#/session-expired'
    return
  }
  const key = window.prompt('이 서버는 API 키가 필요합니다. 키를 입력하세요.')
  if (key) {
    fmsAuth.set(key.trim())
    window.location.reload()
  }
}

export async function request(url, method = 'GET', body) {
  const options = { method, headers: {} }
  if (fmsAuth.get()) options.headers.Authorization = `Bearer ${fmsAuth.get()}`
  if (body instanceof FormData) options.body = body
  else if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json'
    options.body = JSON.stringify(body)
  }
  const r = await fetch(url, options)
  if (r.status === 401) handleUnauthorized()
  const text = await r.text()
  let data
  try { data = JSON.parse(text) } catch { data = text }
  if (!r.ok) {
    const d = data.detail
    throw new Error(typeof d === 'string' ? d : JSON.stringify(d || data))
  }
  return data
}
