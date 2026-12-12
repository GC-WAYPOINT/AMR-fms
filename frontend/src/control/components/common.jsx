import { useEffect, useRef } from 'react'
import { useApp, run } from '../store.js'
import { selectSite, selectMap } from '../live.js'

export function PageContext({ withMap }) {
  const app = useApp()
  return (
    <div id="pageContext" className="page-context">
      <label>현장{' '}
        <select value={app.site || ''} onChange={(e) => run(() => selectSite(e.target.value))}>
          <option value="">현장 선택</option>
          {app.sites.map((s) => <option key={s.site_id} value={s.site_id}>{s.name || s.site_id}</option>)}
        </select>
      </label>
      {withMap && (
        <label id="mapContext">맵{' '}
          <select value={app.map || ''} onChange={(e) => run(() => selectMap(e.target.value))}>
            <option value="">맵 선택</option>
            {(app.detail?.maps || []).map((m) => <option key={m.map_id} value={m.map_id}>{m.name}</option>)}
          </select>
        </label>
      )}
    </div>
  )
}

export function Heading({ title, children, extra }) {
  return (
    <div className="page-heading">
      <div><h2>{title}</h2><p>{children}</p></div>
      {extra}
    </div>
  )
}

// rows: [{ key, cells: [], tone }]. 행이 없으면 emptyText 를 보인다.
export function Table({ heads, rows, emptyText }) {
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>{heads.map((h, i) => <th key={i}>{h}</th>)}</tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.key} className={r.tone || undefined}>
              {r.cells.map((cell, i) => <td key={i}>{cell ?? '—'}</td>)}
            </tr>
          ))}
          {!rows.length && <tr><td className="empty-row" colSpan={heads.length}>{emptyText}</td></tr>}
        </tbody>
      </table>
    </div>
  )
}

export function Button({ onClick, className, children, ...rest }) {
  return <button type="button" className={className} onClick={() => run(onClick)} {...rest}>{children}</button>
}

// 바로 한 번 부르고 주기마다 다시 부른다. 앞 호출이 끝나지 않았으면 건너뛴다.
export function usePoll(fn, ms, deps) {
  const latest = useRef(fn)
  useEffect(() => { latest.current = fn })
  useEffect(() => {
    let busy = false
    const tick = async () => {
      if (busy) return
      busy = true
      try { await run(() => latest.current()) } finally { busy = false }
    }
    tick()
    const timer = ms ? setInterval(tick, ms) : null
    return () => clearInterval(timer)
  }, deps)   // eslint-disable-line react-hooks/exhaustive-deps
}
