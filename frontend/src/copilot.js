// Copilot 패널 도우미 (SC-U11, FR-U-21). 화면 문맥 만들기와 링크 검사. node --test 로 시험한다.

export const MAX_QUESTION = 500

const SCREENS = [
  { pattern: /^\/missions\/(\d+)$/, screen: 'SC-U12', key: 'mission_id' },
  { pattern: /^\/jobs\/(.+)$/, screen: 'SC-U06', key: 'job_id' },
  { pattern: /^\/missions$/, screen: 'SC-U04' },
  { pattern: /^\/inventory$/, screen: 'SC-U10' },
]

// 현재 경로와 선택한 현장으로 서버에 보낼 화면 문맥을 만든다
export function buildContext(route, siteId) {
  const context = {}
  for (const s of SCREENS) {
    const m = route.match(s.pattern)
    if (m) {
      context.screen = s.screen
      if (s.key) context[s.key] = decodeURIComponent(m[1])
      break
    }
  }
  if (!context.screen) context.screen = route
  if (siteId) context.site_id = siteId
  return context
}

// 서버가 만든 링크만 쓴다. 같은 출처의 /react/# 경로가 아니면 버린다 (주입된 URL 차단).
export function safeLink(link) {
  return typeof link === 'string' && /^\/react\/#\/[\w\-/.%]*$/.test(link) ? link : null
}

export function evidenceLabel(item) {
  const names = { robot: '로봇', job: '작업', mission: '미션', container: '컨테이너', location: '위치',
    item: '자재', event: '이벤트', alert: '알림' }
  return `${names[item.kind] || item.kind} ${item.kind === 'mission' ? `M-${item.id}` : item.id}`
}
