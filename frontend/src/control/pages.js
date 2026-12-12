// 관제 화면 13개. component 가 없는 화면은 아직 옮기지 않아 기존 화면(`/#<page>`)으로 안내한다.
export const NAV_GROUPS = [
  { group: '상황 관제', items: ['map', 'robots', 'alerts'] },
  { group: '작업 운영', items: ['jobs', 'presets'] },
  { group: '인프라', items: ['maps', 'pixels', 'locations', 'elevators'] },
  { group: '운영 분석', items: ['ops', 'stats', 'events'] },
  { group: '설정', items: ['settings'] },
]

export const PAGES = {
  map: { title: '실시간 맵', icon: '◎', map: true, component: true },   // MapPage 는 항상 마운트
  robots: { title: '로봇', icon: '▣', noContext: true },
  alerts: { title: '알림', icon: '⚑' },
  jobs: { title: '작업 게시판', icon: '≡' },
  presets: { title: '작업 프리셋', icon: '▤' },
  maps: { title: '맵 관리', icon: '▱' },
  pixels: { title: '맵 픽셀 수정', icon: '▦', map: true },
  locations: { title: '목적지·도킹', icon: '⌖', map: true },
  elevators: { title: '엘리베이터', icon: '⇅' },
  ops: { title: '운영 제어', icon: '⏻', map: true },
  stats: { title: '통계', icon: '▥' },
  events: { title: '이력', icon: '☰', noContext: true },
  settings: { title: '현장 설정', icon: '⚙', map: true },
}

export const pageFromHash = (hash) => {
  const page = hash.replace(/^#/, '')
  return Object.hasOwn(PAGES, page) ? page : 'map'
}
