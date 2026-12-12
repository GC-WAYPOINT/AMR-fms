import { useEffect, useRef, useState } from 'react'
import { useApp, app, run } from '../store.js'
import { request, siteURL } from '../api.js'
import { chart } from '../chart.js'
import { PageContext, Heading, Table, usePoll } from '../components/common.jsx'

const fmt = (v, unit = '', digits = 1) => (v === null || v === undefined ? '—' : `${Number(v).toFixed(digits)}${unit}`)
const duration = (s) => (s === null || s === undefined ? '—' : s < 90 ? `${Math.round(s)}초` : s < 5400 ? `${(s / 60).toFixed(1)}분` : `${(s / 3600).toFixed(1)}시간`)
const percent = (v) => (v === null || v === undefined ? '—' : `${(v * 100).toFixed(1)}%`)
const STATUS_COLORS = { working: '#4aa8ff', idle: '#7d8da3', charging: '#59c8be', manual: '#f0b45a', service: '#ab9aee', error: '#f2848c' }
const STATUS_NAMES = { working: '수행', idle: '대기', charging: '충전', manual: '수동', service: '점검', error: '오류' }
const SPAN = { '24h': 86400, '7d': 7 * 86400, '30d': 30 * 86400 }

export default function StatsPage() {
  const state = useApp()
  const [range, setRange] = useState('24h')
  const [data, setData] = useState(null)   // { k, day, site }
  usePoll(async () => {
    if (!app.site) return
    const { site } = app
    const day = range !== '24h'
    const now = Date.now() / 1000
    const k = await request(`${siteURL()}/kpi?bucket=${day ? 'day' : 'hour'}&from=${now - SPAN[range]}&to=${now}`)
    if (site === app.site) setData({ k, day, site })
  }, 30000, [state.site, range])
  const view = data && data.site === state.site ? data : null

  return (
    <section id="page-stats" className="page content-page">
      <Heading title="통계" extra={(
        <label>기간
          <select value={range} onChange={(e) => setRange(e.target.value)}>
            <option value="24h">최근 24시간 (시간별)</option><option value="7d">최근 7일 (일별)</option><option value="30d">최근 30일 (일별)</option>
          </select>
        </label>
      )}>이벤트 로그를 집계한 운영 지표입니다. 자동 충전·대기 복귀 같은 시스템 작업은 작업 수에서 뺍니다.</Heading>
      <PageContext />
      {!state.site && <div id="kpiTiles" className="kpi-tiles"><p className="muted">먼저 현장을 선택하세요.</p></div>}
      {view && <Kpi {...view} />}
    </section>
  )
}

function Kpi({ k, day }) {
  const t = k.totals
  const tiles = [
    ['완료 작업', String(t.completed), `실패 ${t.failed} · 취소 ${t.canceled}`],
    ['성공률', percent(t.success_rate), `시스템 작업 ${t.system_jobs}건 제외`],
    ['배정 대기', duration(t.assign_wait_avg), '게시 → 배정 평균'],
    ['수행 시간', duration(t.duration_avg), '배정 → 완료 평균'],
    ['가동률', percent(t.utilization), '접속 시간 중 수행 비율'],
    ['주행 거리', fmt(t.distance / 1000, ' km', 2), `충전 ${t.charges}회 · ${duration(t.charge_seconds)}`],
    ['교통 대기', duration(t.traffic_wait_avg), `${t.traffic_waits}회 · 합계 ${duration(t.traffic_wait_total)}`],
    ['통행권 대기 비율', percent(t.wait_ratio), '교통 대기 합 ÷ 작업 수행 시간'],
    ['처리량', t.throughput_per_h === null || t.throughput_per_h === undefined ? '—' : `${t.throughput_per_h}/h`, `겹침 ${t.overlaps ?? 0}회`],
    ['승강기 대기', duration(t.elevator_wait_avg), `교착 ${t.deadlocks} · 정체 ${t.stalls}`],
    ['마감 초과', `${t.deadline_missed}건`, '마감 시각을 넘긴 작업'],
  ]
  const labels = k.buckets.map((b) => { const d = new Date(b.start * 1000); return day ? `${d.getMonth() + 1}/${d.getDate()}` : `${d.getHours()}시` })
  const jobs = [{ name: '완료', color: '#59c8be', values: k.buckets.map((b) => b.completed) }, { name: '실패', color: '#f2848c', values: k.buckets.map((b) => b.failed) },
    { name: '취소', color: '#7d8da3', values: k.buckets.map((b) => b.canceled) }]
  const times = Object.keys(STATUS_NAMES).map((s) => ({ name: STATUS_NAMES[s], color: STATUS_COLORS[s], values: k.buckets.map((b) => b.seconds[s] / 3600) }))
  const waits = [{ name: '배정 대기', color: '#f0b45a', values: k.buckets.map((b) => (b.assign_wait_avg || 0) / 60) },
    { name: '교통 대기', color: '#4aa8ff', values: k.buckets.map((b) => (b.traffic_wait_avg || 0) / 60) },
    { name: '승강기 대기', color: '#ab9aee', values: k.buckets.map((b) => (b.elevator_wait_avg || 0) / 60) }]
  const rows = k.robots.map((r) => ({
    key: r.robot_id,
    cells: [r.robot_id, percent(r.utilization), duration(r.seconds.working), duration(r.seconds.idle), duration(r.seconds.charging),
      duration(r.seconds.error), fmt(r.distance, ' m', 0), `${r.charges}회`, `${r.completed} / ${r.failed}`],
  }))

  return (
    <>
      <div id="kpiTiles" className="kpi-tiles">
        {tiles.map(([title, value, note]) => (
          <div key={title} className="kpi-tile"><small>{title}</small><strong>{value}</strong><span className="muted">{note}</span></div>
        ))}
      </div>
      <Chart title="작업 처리" labels={labels} series={jobs} stacked yLabel="작업 수" />
      <Chart title="로봇 상태 시간" labels={labels} series={times} stacked yLabel="로봇·시간" />
      <Chart title="대기 시간" labels={labels} series={waits} yLabel="평균 대기 (분)" />
      <Table heads={['로봇', '가동률', '수행', '대기', '충전', '오류', '주행 거리', '충전 횟수', '완료 / 실패']} rows={rows}
        emptyText="이 기간에 기록된 로봇 사용량이 없습니다." />
    </>
  )
}

function Chart({ title, labels, series, stacked = false, yLabel }) {
  const ref = useRef(null)
  const [width, setWidth] = useState(0)
  useEffect(() => {
    const canvas = ref.current
    const observer = new ResizeObserver(() => setWidth(canvas.clientWidth))
    observer.observe(canvas)
    return () => observer.disconnect()
  }, [])
  useEffect(() => { run(() => chart(ref.current, labels, series, { stacked, yLabel })) }, [labels, series, stacked, yLabel, width])
  return (
    <div className="panel">
      <h3>{title}</h3>
      <canvas ref={ref} className="kpi-chart" />
      <div className="chart-keys">{series.map((s) => <span key={s.name} className="chart-key" style={{ '--key': s.color }}>{s.name}</span>)}</div>
    </div>
  )
}
