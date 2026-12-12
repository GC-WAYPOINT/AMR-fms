// 서버 데이터 수신: 현장·맵 선택, 로봇 WebSocket, 주기 갱신 (static/fms.js 와 같은 주기).
import { app, patch, run, canLeave } from './store.js'
import { request, enc, siteURL, mapURL, fmsAuth, lastSelection } from './api.js'

export async function loadRobotSites() {
  const details = await Promise.all(app.sites.map((s) => request(`/api/v1/sites/${enc(s.site_id)}`)))
  patch({ robotSites: new Map(details.map((s) => [s.site_id, s])) })
}

export async function loadSites() {
  patch({ sites: await request('/api/v1/sites') })
}

export async function refreshAIPredictions(token = app.siteToken) {
  if (!app.site) return
  const { site, map } = app
  const [battery, heatmap] = await Promise.allSettled([
    request(`/api/v1/ai/sites/${enc(site)}/battery-remaining`),
    map ? request(`/api/v1/ai/sites/${enc(site)}/maps/${enc(map)}/congestion-heatmap`) : Promise.resolve(null),
  ])
  if (token !== app.siteToken || site !== app.site || map !== app.map) return
  patch({
    batteryRemaining: battery.status === 'fulfilled'
      ? new Map(battery.value.robots.map((r) => [r.robot_id, r])) : new Map(),
    congestionHeatmap: heatmap.status === 'fulfilled' ? heatmap.value : null,
  })
}

export async function refreshDockStations() {
  patch({ dockStations: app.map ? await request(`${mapURL()}/docking-stations`).catch(() => []) : [] })
}

// 점유·장애물·교착 현황 (static/traffic.js 와 같은 주기). 맵이 바뀌면 지난 응답은 버린다.
export async function refreshTraffic() {
  const key = app.site && app.map ? mapURL() : ''
  if (!key) { if (app.traffic) patch({ traffic: null }); return }
  const result = await request(`${key}/traffic`)
  if (app.site && app.map && key === mapURL()) patch({ traffic: result, trafficFetchedAt: Date.now() })
}

export async function refreshSite(token = app.siteToken) {
  if (!app.site) return
  const base = siteURL()
  const [detail, locations, jobs, presets, pickupStations] = await Promise.all(
    ['', '/locations', '/jobs', '/presets', '/pickup-stations'].map((path) => request(`${base}${path}`)))
  if (token !== app.siteToken) return
  const found = detail.maps.find((m) => m.map_id === app.map)
  const map = found ? app.map : (detail.maps.find((m) => m.active_version)?.map_id || detail.maps[0]?.map_id || null)
  app.robotSites.set(detail.site_id, detail)
  patch({ detail, locations, jobs, presets, pickupStations, map })
  lastSelection.save()
  await refreshDockStations()
  await refreshAIPredictions(token)
}

export async function selectSite(id, map = null) {
  if (!canLeave()) return
  const token = app.siteToken + 1
  patch({
    siteToken: token, site: id || null, map: null, detail: null, locations: [], jobs: [], presets: [], pickupStations: [],
    congestionHeatmap: null, batteryRemaining: new Map(), selection: null, dockStations: [], traffic: null,
  })
  if (!id) { lastSelection.save(); return }
  patch({ map })
  await refreshSite(token)
}

export async function selectMap(map) {
  if (!canLeave()) return
  patch({ map: map || null, selection: null, dockStations: [], traffic: null, congestionHeatmap: null })
  lastSelection.save()
  await refreshDockStations()
  await refreshAIPredictions()
}

export async function pollFleet() {
  const body = await request('/api/v1/robots')
  patch({ robots: new Map(body.robots.map((r) => [r.robot_id, r])) })
}

export async function refreshAll() {
  if (!canLeave()) return
  await loadSites()
  if (app.site && !app.sites.some((s) => s.site_id === app.site)) await selectSite(null)
  else await refreshSite()
  await pollFleet()
}

async function health() {
  try {
    const h = await request('/health')
    patch({ server: {
      online: true,
      text: h.mqtt_connected ? '서버 · MQTT 연결됨' : '서버 연결 · MQTT 대기',
      detail: `서버 정상 / MQTT ${h.mqtt_connected ? '연결됨' : '연결 대기'} / 수신 로봇 ${h.robots_known}대`,
    } })
  } catch {
    patch({ server: { online: false, text: '서버 연결 끊김', detail: '서버에 연결할 수 없습니다.' } })
  }
}

// 시작하고, 정리 함수를 돌려준다 (StrictMode 가 effect 를 두 번 실행해도 연결·타이머가 겹치지 않게).
export function startLive() {
  let stopped = false
  let socket = null
  let reconnect = null
  let fleetBusy = false
  let siteBusy = false
  let trafficBusy = false

  const connect = () => {
    const key = fmsAuth.get()
    const scheme = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    socket = new WebSocket(`${scheme}//${window.location.host}/api/v1/robots/stream${key ? `?api_key=${enc(key)}` : ''}`)
    socket.onmessage = (e) => {
      try {
        const data = JSON.parse(e.data)
        if (data.type === 'snapshot') patch({ robots: new Map(data.robots.map((r) => [r.robot_id, r])) })
        else if (data.type === 'event') {
          const robots = new Map(app.robots)
          if (data.robot) robots.set(data.robot_id, data.robot)
          else robots.delete(data.robot_id)
          patch({ robots })
        }
      } catch (err) {
        console.error('로봇 상태 수신 실패', err)
      }
    }
    socket.onclose = () => { if (!stopped) reconnect = setTimeout(connect, 3000) }
    socket.onerror = () => socket.close()
  }

  const fleet = async () => {
    if (fleetBusy) return
    fleetBusy = true
    try { await pollFleet() } finally { fleetBusy = false }
  }
  const siteTick = async () => {
    if (!app.site || siteBusy) return
    siteBusy = true
    try {
      if (app.page === 'robots') { await loadSites(); await loadRobotSites() }
      await refreshSite()
    } finally {
      siteBusy = false
    }
  }

  const traffic = async () => {
    if (trafficBusy) return
    trafficBusy = true
    try { await refreshTraffic() } finally { trafficBusy = false }
  }

  run(async () => {
    await loadSites()
    if (stopped) return
    const last = lastSelection.get()
    if (last && app.sites.some((s) => s.site_id === last.site)) await selectSite(last.site, last.map || null)
    else if (app.sites.length) await selectSite(app.sites[0].site_id)
    await fleet()
  })
  health()
  connect()
  const timers = [
    setInterval(() => { health(); run(fleet) }, 3000),
    setInterval(() => run(siteTick), 6000),
    setInterval(() => run(traffic), 1500),
  ]

  return () => {
    stopped = true
    timers.forEach(clearInterval)
    clearTimeout(reconnect)
    socket?.close()
  }
}
