// 맵 화면의 ＋ 메뉴와 편집 패널을 원본 마크업 그대로 넣고 구역·목적지 편집기를 붙인다.
import addMenu from '../markup/addMenu.html?raw'
import mapPanels from '../markup/mapPanels.html?raw'
import { addLeaveGuard, addEditing } from '../store.js'
import { view, draw } from '../map/view.js'
import { createScope } from './scope.js'
import { createZoneEditor } from './zoneEditor.js'
import { createPointEditor } from './pointEditor.js'

export const editors = { zone: null, point: null }

export function mountMapEditors(menuHost, panelHost) {
  menuHost.innerHTML = addMenu
  panelHost.innerHTML = mapPanels
  const scope = createScope()
  editors.zone = createZoneEditor({ on: scope.on, peers: editors })
  editors.point = createPointEditor({ on: scope.on, peers: editors })
  view.tools = [editors.point, editors.zone]   // 목적지 편집이 포인터를 먼저 받는다
  const removers = view.tools.flatMap((tool) => [addLeaveGuard(tool.canLeave), addEditing(() => tool.active)])
  draw()
  return () => {
    removers.forEach((remove) => remove())
    view.tools = []
    scope.destroy()
    menuHost.innerHTML = ''
    panelHost.innerHTML = ''
    editors.zone = null
    editors.point = null
  }
}
