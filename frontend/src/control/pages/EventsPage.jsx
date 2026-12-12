import { useEffect, useState } from 'react'
import { useApp, app, patch, run } from '../store.js'
import { request, fmsAuth } from '../api.js'
import { Heading, Table, Button, usePoll } from '../components/common.jsx'

const KINDS = {
  'job.assigned': '작업 배정', 'job.working': '작업 시작', 'job.success': '작업 완료', 'job.failed': '작업 실패',
  'job.canceled': '작업 취소', 'job.cancel_requested': '취소 요청', 'job.retry': '작업 재시도', 'job.deadline_missed': '마감 초과',
  'job.priority': '우선순위 변경', 'job.preempted': '시스템 작업 선점',
  'robot.state': '로봇 상태 변화', 'robot.liveness': '연결 상태', 'robot.paused': '일시정지', 'robot.resumed': '재개',
  'robot.mode': '운전 모드', 'robot.localization': '위치 추정', 'robot.error': '오류 발생', 'robot.error_cleared': '오류 해제',
  'robot.battery': '배터리', 'robot.charging_started': '충전 시작', 'robot.charging_stopped': '충전 종료', 'robot.usage': '사용량',
  'robot.command': '로봇 명령', 'robot.service': '점검 모드',
  'traffic.wait': '교통 대기', 'traffic.wait_end': '교통 대기 해제', 'traffic.reserve': '교통 예약', 'traffic.release': '교통 예약 해제',
  'traffic.deadlock': '교착', 'traffic.stall': '정체', 'traffic.conflict': '경로 교차 예고', 'traffic.revoke': '예약 회수',
  'elevator.lease': '승강기 임대', 'elevator.release': '승강기 반납', 'elevator.fault': '승강기 장애', 'elevator.reroute': '승강기 예비 전환',
  'elevator.recover': '승강기 칸 내 복구', 'site.paused': '현장 정지', 'site.resumed': '현장 재개',
  'site.evacuation': '대피', 'map.activated': '맵 활성화', 'zone.created': '구역 생성', 'zone.updated': '구역 수정', 'zone.deleted': '구역 삭제',
  'charge.requested': '자동 충전', 'charge.no_charger': '빈 충전소 없음', 'staging.requested': '대기 위치 복귀',
  'schedule.run': '예약 실행', 'alert.opened': '알림 발생', 'alert.resolved': '알림 해소', 'alert.acked': '알림 확인',
  'server.start': '서버 시작', 'server.stop': '서버 종료',
}
const GROUPS = [['', '전체'], ['job.', '작업'], ['robot.state,robot.liveness,robot.paused,robot.resumed,robot.mode,robot.localization,robot.error,robot.error_cleared,robot.battery,robot.charging_started,robot.charging_stopped,robot.command,robot.service', '로봇'],
  ['traffic.', '교통'], ['elevator.', '승강기'], ['site.,map.,zone.,schedule.,server.', '운영 조작'], ['charge.,staging.', '충전·대기'], ['alert.', '알림'], ['robot.usage', '사용량(원본)']]
const SEVERITIES = { info: '정보', warning: '주의', error: '오류' }
const EMPTY = { kind: '', severity: '', robot: '', job: '', limit: '200', allSites: false }

const detail = (data) => Object.entries(data || {}).filter(([, v]) => v !== null && v !== '' && v !== undefined)
  .map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : v}`).join(' · ')

function query(filter, extra = {}) {
  const q = new URLSearchParams(extra)
  if (app.site && !filter.allSites) q.set('site', app.site)
  for (const name of ['robot', 'job', 'kind', 'severity']) if (filter[name].trim()) q.set(name, filter[name].trim())
  return q
}

export default function EventsPage() {
  const state = useApp()
  const [filter, setFilter] = useState(() => ({ ...EMPTY, ...state.eventFilter }))
  const [events, setEvents] = useState([])

  // 로봇 팝업·작업 행에서 넘어온 필터
  useEffect(() => {
    if (!state.eventFilter) return
    setFilter({ ...EMPTY, ...state.eventFilter })
    patch({ eventFilter: null })
  }, [state.eventFilter])

  const load = async () => {
    const result = await request(`/api/v1/events?${query(filter, { limit: filter.limit })}`)
    // 사용량 원본은 따로 고를 때만 보인다 (1분마다 쌓여 목록을 가린다).
    setEvents(result.events.filter((e) => filter.kind || e.kind !== 'robot.usage'))
  }
  usePoll(load, 3000, [state.site, filter])

  const set = (key) => (e) => setFilter({ ...filter, [key]: e.target.type === 'checkbox' ? e.target.checked : e.target.value })

  // FR-A-21 CSV 내보내기 (API-121): 지금 필터 그대로(표시 건수 제한 없이). 인증 헤더가 필요해 fetch 후 저장한다.
  const exportCsv = async () => {
    const headers = fmsAuth.get() ? { Authorization: `Bearer ${fmsAuth.get()}` } : {}
    const r = await fetch(`/api/v1/events/export?${query(filter)}`, { headers })
    if (!r.ok) {
      const body = await r.json().catch(() => ({}))
      throw new Error(body.detail || `내보내기 실패 (${r.status})`)
    }
    const name = (r.headers.get('content-disposition') || '').match(/filename="([^"]+)"/)?.[1] || 'events.csv'
    const url = URL.createObjectURL(await r.blob())
    const a = Object.assign(document.createElement('a'), { href: url, download: name })
    document.body.append(a); a.click(); a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const rows = events.map((e, i) => ({
    key: e.id ?? i,
    tone: e.severity === 'info' ? '' : e.severity === 'error' ? 'bad' : 'warn',
    cells: [new Date(e.ts * 1000).toLocaleString(), KINDS[e.kind] || e.kind, SEVERITIES[e.severity] || e.severity,
      e.robot_id, e.job_id, e.actor, detail(e.data)],
  }))

  return (
    <section id="page-events" className="page content-page">
      <Heading title="이력">작업·로봇·교통·승강기·운영 조작의 이벤트 로그입니다. 보존 기간이 지나면 지워집니다.</Heading>
      <div className="panel">
        <form id="eventFilter" onSubmit={(e) => { e.preventDefault(); run(load) }}>
          <label>분류<select value={filter.kind} onChange={set('kind')}>{GROUPS.map(([v, t]) => <option key={v} value={v}>{t}</option>)}</select></label>
          <label>심각도<select value={filter.severity} onChange={set('severity')}><option value="">전체</option><option value="warning">주의</option><option value="error">오류</option></select></label>
          <label>로봇 ID<input placeholder="AMR-001" value={filter.robot} onChange={set('robot')} /></label>
          <label>작업 ID<input placeholder="hq-J0001" value={filter.job} onChange={set('job')} /></label>
          <label>표시 건수<select value={filter.limit} onChange={set('limit')}><option>200</option><option>500</option><option>2000</option></select></label>
          <label className="check"><input type="checkbox" checked={filter.allSites} onChange={set('allSites')} /> 모든 현장</label>
          <button className="primary">조회</button>
          <button type="button" onClick={() => setFilter(EMPTY)}>필터 초기화</button>
          <Button title="지금 필터로 전체 기간을 CSV 로 받습니다 (최대 10만 행, 관리자)" onClick={exportCsv}>CSV 내보내기</Button>
        </form>
        <p id="eventCount" className="muted">{events.length}건</p>
      </div>
      <Table heads={['시각', '이벤트', '심각도', '로봇', '작업', '조작자', '내용']} rows={rows} emptyText="조건에 맞는 이력이 없습니다." />
    </section>
  )
}
