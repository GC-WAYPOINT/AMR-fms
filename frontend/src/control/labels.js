import { app } from './store.js'

export const types = {
  station: '작업 지점', charger: '충전소', parking: '주차 지점', waypoint: '경유점', pickup: '픽업 지점', tray_return: '반납 지점', storage: '보관 슬롯', buffer: '버퍼', other: '기타',
}
const states = {
  IDLE: '대기', BUSY: '작업 중', MOVING: '이동 중', ERROR: '오류', EMERGENCY: '비상 정지', CHARGING: '충전 중', PAUSED: '일시 정지', ONLINE: '연결됨', OFFLINE: '연결 끊김', STALE: '수신 지연', LOST: '연결 유실', UNREGISTERED: '미등록', blocked: '선행 대기', planned: '사전 배정', pending: '배정 대기', assigned: '배정됨 · 응답 대기', canceling: '취소 확인 중', working: '진행 중', success: '완료', failed: '실패', canceled: '취소', LOCALIZED: '위치 확인됨', UNLOCALIZED: '위치 미확정', LOCALIZING: '위치 확인 중',
}
export const label = (x) => states[x] || x || '—'
// 맵 식별자는 UUID 다. 화면에는 이름을 보인다.
export const mapName = (id) => app.detail?.maps.find((m) => m.map_id === id)?.name || id
export const poseText = (p) => `${Number(p.x).toFixed(3)} / ${Number(p.y).toFixed(3)} / ${Number(p.theta || 0).toFixed(3)}`
// 픽업·반납 지점은 픽업스테이션 메뉴에서 지운다.
export const deletable = (l) => !['pickup', 'tray_return'].includes(l.type)
