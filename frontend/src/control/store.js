// static/fms.js 의 app 객체를 옮긴 저장소. 값은 patch() 로 바꾸고, 화면은 useApp() 으로 다시 그린다.
// 캔버스·편집기 같은 React 밖 모듈은 app 을 직접 읽고 subscribe() 로 변경을 받는다.
import { useSyncExternalStore } from 'react'

export const app = {
  page: 'map',
  sites: [], site: null, detail: null, robotSites: new Map(), map: null,
  locations: [], pickupStations: [], presets: [], jobs: [], robots: new Map(),
  siteToken: 0, congestionHeatmap: null, batteryRemaining: new Map(),
  server: { online: false, text: '서버 연결 중', detail: '확인 중' },
  notice: null, log: [],
  selection: null, dockStations: [], traffic: null, trafficFetchedAt: 0, eventFilter: null, annotations: {}, locDraft: null,
  alerts: [], ops: null, jobFilter: 'pending', showSystemJobs: false, publishPreset: '',
}

const listeners = new Set()
let version = 0

export function subscribe(listener) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function patch(changes) {
  Object.assign(app, changes)
  version += 1
  listeners.forEach((listener) => listener())
}

export function useApp() {
  useSyncExternalStore(subscribe, () => version)
  return app
}

let noticeTimer
export function notify(message, bad = false) {
  const entry = `${new Date().toLocaleTimeString()} ${message}`
  clearTimeout(noticeTimer)
  noticeTimer = setTimeout(() => patch({ notice: null }), bad ? 12000 : 6000)
  patch({ notice: { message, bad }, log: [{ entry, bad, id: version }, ...app.log].slice(0, 60) })
}

export async function run(fn) {
  try {
    await fn()
  } catch (e) {
    notify(e.message, true)
  }
}

// 저장하지 않은 편집이 있는 화면은 여기에 확인 함수를 등록한다. 화면·현장·맵 전환 전에 모두 통과해야 한다.
const leaveGuards = new Set()
export function addLeaveGuard(canLeave) {
  leaveGuards.add(canLeave)
  return () => leaveGuards.delete(canLeave)
}
// 맵에서 편집 중이면 주기 갱신이 작성 중인 내용을 지우지 않게 현장 갱신을 건너뛴다.
const editingChecks = new Set()
export function addEditing(isActive) {
  editingChecks.add(isActive)
  return () => editingChecks.delete(isActive)
}
export const isEditing = () => [...editingChecks].some((check) => check())

export function canLeave() {
  return [...leaveGuards].every((guard) => guard())
}
