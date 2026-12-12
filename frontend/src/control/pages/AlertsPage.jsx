import { useState } from 'react'
import { useApp, app } from '../store.js'
import { request } from '../api.js'
import { refreshAlerts } from '../live.js'
import { showEvents } from '../nav.js'
import { PageContext, Heading, Table, Button, usePoll } from '../components/common.jsx'

export default function AlertsPage() {
  const state = useApp()
  const [history, setHistory] = useState(false)
  const [alerts, setAlerts] = useState([])
  const load = async () => {
    const q = new URLSearchParams({ open: history ? 'false' : 'true' })
    if (app.site) q.set('site', app.site)
    setAlerts((await request(`/api/v1/alerts?${q}`)).alerts)
  }
  usePoll(load, 4000, [state.site, history])

  const rows = alerts.map((a) => ({
    key: a.id,
    tone: a.open ? (a.severity === 'error' ? 'bad' : 'warn') : '',
    cells: [
      new Date(a.opened_at * 1000).toLocaleString(), a.message,
      a.open ? '진행 중' : `해소 ${new Date(a.resolved_at * 1000).toLocaleTimeString()}`,
      a.acked_by ? `${a.acked_by} · ${new Date(a.acked_at * 1000).toLocaleTimeString()}` : '미확인',
      <>
        {!a.acked_by && <Button onClick={async () => { await request(`/api/v1/alerts/${a.id}/ack`, 'POST', {}); await load(); await refreshAlerts() }}>확인</Button>}
        {a.data.robot_id && <Button onClick={() => showEvents({ robot: a.data.robot_id })}>로봇 이력</Button>}
        {a.data.job_id && <Button onClick={() => showEvents({ job: a.data.job_id })}>작업 이력</Button>}
      </>,
    ],
  }))

  return (
    <section id="page-alerts" className="page content-page">
      <Heading title="알림">운영자가 확인해야 하는 상황입니다. 상태 알림은 조건이 사라지면 스스로 닫히고, 작업 실패·마감 초과는 확인하면 닫힙니다.</Heading>
      <PageContext />
      <div className="panel"><label className="check"><input type="checkbox" checked={history} onChange={(e) => setHistory(e.target.checked)} /> 해소된 알림도 표시</label></div>
      <Table heads={['발생', '내용', '상태', '확인', '']} rows={rows} emptyText={history ? '알림 이력이 없습니다.' : '열린 알림이 없습니다.'} />
    </section>
  )
}
