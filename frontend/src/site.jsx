import { useEffect, useState } from 'react'
import { request } from './api.js'

const SITE_KEY = 'fms.site'

// 관제 대상 현장 선택 (FR-U-03 의 전역 상태). 마지막 선택을 기억하고, 없으면 첫 현장.
export function useSite() {
  const [sites, setSites] = useState([])
  const [site, setSiteState] = useState(() => localStorage.getItem(SITE_KEY) || '')
  const [error, setError] = useState('')

  useEffect(() => {
    request('/sites')
      .then((list) => {
        setSites(list)
        setSiteState((current) => {
          if (list.some((s) => s.site_id === current)) return current
          const first = list[0]?.site_id || ''
          if (first) localStorage.setItem(SITE_KEY, first)
          return first
        })
      })
      .catch((err) => setError(err.message))
  }, [])

  function setSite(next) {
    localStorage.setItem(SITE_KEY, next)
    setSiteState(next)
  }

  return { sites, site, setSite, error }
}

export function SitePicker({ sites, site, setSite }) {
  if (sites.length <= 1) return null
  return (
    <label className="field site-picker">
      <span>현장</span>
      <select value={site} onChange={(e) => setSite(e.target.value)}>
        {sites.map((s) => <option key={s.site_id} value={s.site_id}>{s.name || s.site_id}</option>)}
      </select>
    </label>
  )
}

export function fmtTime(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString('ko-KR', { hour12: false })
}

export function fmtSec(value) {
  if (value === null || value === undefined) return '—'
  const s = Math.round(Number(value))
  if (Math.abs(s) < 60) return `${s}초`
  const m = Math.floor(Math.abs(s) / 60)
  return `${s < 0 ? '-' : ''}${m}분 ${Math.abs(s) % 60}초`
}

export const MISSION_TYPES = { SUPPLY: '공급', RETRIEVE: '회수', RETURN: '반환', EXCHANGE: '교체' }
export const MISSION_STATUS = {
  PENDING: '대기', IN_PROGRESS: '진행', ON_HOLD: '보류', COMPLETED: '완료', FAILED: '실패', CANCELED: '취소',
}
export const PENDING_REASON = { NO_STOCK: '재고 없음', NO_FREE_SLOT: '빈 슬롯 없음' }
export const JOB_STATUS = {
  pending: '대기', blocked: '선행 대기', assigned: '배정', working: '진행', canceling: '취소 중',
  success: '완료', failed: '실패', canceled: '취소',
}
