import { useEffect, useRef } from 'react'
import { useApp } from '../store.js'
import { createScope } from '../editors/scope.js'
import { createElevatorLinks } from '../editors/elevators.js'
import { createElevatorStatus } from '../editors/elevatorStatus.js'
import markup from '../markup/elevators.html?raw'
import { PageContext } from '../components/common.jsx'
import SiteMaps from '../components/SiteMaps.jsx'

// 원본 마크업은 머리말·현장 요약·본문 순서다. 머리말과 요약은 React 로, 나머지는 원본 그대로 넣는다.
const body = markup.slice(markup.indexOf('<section class="elevator-live"'))

export default function ElevatorsPage() {
  const host = useRef(null)
  useApp()
  useEffect(() => {
    const node = host.current
    node.innerHTML = body
    const scope = createScope()
    createElevatorStatus(scope)
    createElevatorLinks(scope)
    return () => { scope.destroy(); node.innerHTML = '' }
  }, [])
  return (
    <section id="page-elevators" className="page content-page">
      <div className="page-heading"><div><h2>엘리베이터</h2><p>승강기의 현재 층과 동작 상태를 확인하고, 층별 구역을 연결합니다.</p></div></div>
      <PageContext />
      <SiteMaps />
      <div ref={host} style={{ display: 'contents' }} />
    </section>
  )
}
