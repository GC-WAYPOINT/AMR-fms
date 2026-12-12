// static/fms.js 의 DOM 도우미. 캔버스 주변처럼 React 밖에서 DOM 을 직접 만드는 모듈만 쓴다.
import { run } from './store.js'

export function el(tag, text, cls) {
  const n = document.createElement(tag)
  if (text !== undefined) n.textContent = text
  if (cls) n.className = cls
  return n
}

export function button(text, action, cls = '') {
  const b = el('button', text, cls)
  b.type = 'button'
  b.addEventListener('click', () => run(action))
  return b
}

export function empty(target, columns, message) {
  if (target.children.length) return
  const tr = el('tr')
  const td = el('td', message, 'empty-row')
  td.colSpan = columns
  tr.append(td)
  target.append(tr)
}
