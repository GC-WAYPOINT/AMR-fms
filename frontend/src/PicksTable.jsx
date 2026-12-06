// 미션 선택 근거 (mission.picks): 컨테이너·슬롯마다 1위·2위 후보와 비용 항목 (초 환산). 교체는 회수 근거가 retrieve 아래.
const KINDS = { container: '컨테이너', slot: '슬롯' }

function rows(picks, prefix = '') {
  const out = []
  for (const [key, value] of Object.entries(picks || {})) {
    if (key === 'retrieve') out.push(...rows(value, '회수 · '))
    else if (KINDS[key] && value) out.push({ kind: prefix + KINDS[key], ...value })
  }
  return out
}

function Cand({ c }) {
  if (!c) return <td colSpan="5">—</td>
  return (
    <>
      <td>{c.name}{c.location && c.location !== c.name ? <small className="sub">{c.location}</small> : null}</td>
      <td>{c.travel ?? '—'}</td><td>{c.congestion ?? '—'}</td><td>{c.queue ?? '—'}</td><td><strong>{c.cost ?? '—'}</strong></td>
    </>
  )
}

function PicksTable({ picks }) {
  const list = rows(picks)
  if (!list.length) return null
  return (
    <div className="table-scroll">
      <table className="picks-table">
        <thead>
          <tr><th>대상</th><th>순위</th><th>후보</th><th>이동</th><th>혼잡</th><th>대기열</th><th>합계</th></tr>
        </thead>
        <tbody>
          {list.map((r) => [
            <tr key={`${r.kind}-1`}><td rowSpan="2">{r.kind}<small className="sub">후보 {r.candidates ?? '?'}개</small></td><td>✔ 1위</td><Cand c={r.chosen} /></tr>,
            <tr key={`${r.kind}-2`} className="muted-row"><td>2위</td><Cand c={r.runner_up} /></tr>,
          ])}
        </tbody>
      </table>
      {picks.travel_weight && picks.travel_weight !== 1 && <p className="hint">납기 촉박: 이동 시간 가중 ×{picks.travel_weight}</p>}
    </div>
  )
}

export default PicksTable
