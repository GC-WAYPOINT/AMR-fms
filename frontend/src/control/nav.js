import { patch } from './store.js'

// 이력 화면을 필터와 함께 연다 (로봇 팝업·작업 행).
export function showEvents(filter) {
  patch({ eventFilter: filter })
  window.location.hash = 'events'
}
