// 옮겨 온 편집기가 만든 window·document 리스너, 타이머, 관찰자를 화면을 떠날 때 한 번에 해제한다.
export function createScope() {
  const abort = new AbortController()
  const cleanups = []
  return {
    on: (target, type, fn, options) => target?.addEventListener(type, fn, { ...options, signal: abort.signal }),
    every: (fn, ms) => { const timer = setInterval(fn, ms); cleanups.push(() => clearInterval(timer)) },
    observe: (element, fn) => { const o = new ResizeObserver(fn); o.observe(element); cleanups.push(() => o.disconnect()) },
    destroy() { abort.abort(); cleanups.forEach((fn) => fn()) },
  }
}
