import { app, patch, notify } from './store.js'
import { request, siteURL, mapURL, enc } from './api.js'
import { view } from './map/view.js'
import { refreshSite } from './live.js'

// 목적지 삭제 (목적지 표와 맵 정보창이 같이 쓴다). 지웠으면 true.
export async function deleteLocation(l) {
  // 현재 맵의 충전소는 충전기(진입 노드 포함)와 목적지를 함께 지우고 새 맵 버전을 로봇에 전달한다.
  const dock = l.type === 'charger' && l.map_id === app.map && !!view.version
  if (!window.confirm(dock ? `충전소 '${l.name}'과 진입 노드를 삭제할까요? 새 맵 버전이 만들어져 로봇에 전달됩니다.` : `목적지 '${l.name}'을 삭제할까요?`)) return false
  if (dock) await request(`${mapURL()}/docking-stations/${enc(l.name)}?base_version=${enc(view.version)}`, 'DELETE')
  else await request(`${siteURL()}/locations/${enc(l.name)}`, 'DELETE')
  patch({ selection: null })
  await refreshSite()
  notify('목적지를 삭제했습니다.')
  return true
}
