import { mapName } from './labels.js'

// 상단 배너·운영 제어 화면의 현장 상태 문구. 정상이면 빈 문자열.
export function opsText(ops) {
  const e = ops?.evacuation
  if (e?.active) return `대피 중 (${e.mode === 'pullover' ? '대기 위치로 이동' : '제자리 정지'})${e.reason ? ' · ' + e.reason : ''}`
  if (ops?.paused) return `현장 정지 중${ops.map_ids ? ' (' + ops.map_ids.map(mapName).join(', ') + ')' : ''}${ops.reason ? ' · ' + ops.reason : ''}`
  return ''
}
