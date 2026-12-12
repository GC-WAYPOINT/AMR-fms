import { useEffect, useRef, useState } from 'react'
import { useApp, app, patch, run } from '../store.js'
import { deleteLocation } from '../locations.js'
import { editors, mountMapEditors } from '../editors/mapEditors.js'
import { types, poseText, deletable } from '../labels.js'
import { view, attach, loadMap, fit, zoom, draw } from '../map/view.js'
import RobotInfo from '../components/RobotInfo.jsx'
import * as reservation from '../map/reservationOverlay.js'

const LAYERS = [['robots', '로봇'], ['heatmap', '혼잡 예측'], ['zones', '구역'], ['obstacles', '장애물'], ['locations', '목적지'],
  ['docks', '충전·주차 지점'], ['labels', '이름'], ['reservations', '예약 현황', '로드맵 노드·엣지와 자원별 점유(실선)·예약 시간창(점선)']]

// 화면을 옮겨도 확대·이동 위치가 남도록 항상 마운트해 두고 hidden 으로 감춘다.
export default function MapPage({ hidden }) {
  const state = useApp()
  const stage = useRef(null)
  const canvas = useRef(null)
  const live = useRef(null)
  const ruler = useRef(null)
  const [status, setStatus] = useState({ kind: 'empty' })
  const menuHost = useRef(null)
  const panelHost = useRef(null)
  const activeVersion = state.detail?.maps.find((m) => m.map_id === state.map)?.active_version

  useEffect(() => {
    const detach = attach({ canvas: canvas.current, stage: stage.current, live: live.current, ruler: ruler.current })
    view.reservationPaint = reservation.paint
    const unmountEditors = mountMapEditors(menuHost.current, panelHost.current)
    const timer = setInterval(() => run(reservation.refresh), 1500)
    return () => { clearInterval(timer); unmountEditors(); detach() }
  }, [])

  useEffect(() => {
    run(() => loadMap((kind, message) => setStatus({ kind, message })))
  }, [state.site, state.map, activeVersion])

  const toggle = (key, checked) => {
    view.layers[key] = checked
    patch({ selection: null })
    if (key === 'reservations') { draw(); run(reservation.refresh) }
  }

  const onKeyDown = (e) => {
    if (e.target !== stage.current) return
    if (e.key === '+' || e.key === '=') zoom(1.3)
    else if (e.key === '-') zoom(1 / 1.3)
    else if (e.key === '0') fit()
    else if (e.key === 'Escape') {
      if (editors.point?.active) editors.point.canLeave()
      else if (editors.zone?.active) editors.zone.canLeave()
      else patch({ selection: null })
    }
  }

  return (
    <section id="page-map" className="page map-page" hidden={hidden}>
      <div id="mapStage" ref={stage} tabIndex={0} onKeyDown={onKeyDown}
        aria-label="실시간 맵. 드래그로 이동, 휠로 확대. 더하기·빼기 키로 확대·축소, 0 키로 전체 맞춤.">
        <canvas id="mapCanvas" ref={canvas} aria-label="로봇, 구역, 목적지가 표시되는 현장 맵" />
        {status.kind !== 'ready' && <EmptyMap status={status} hasSite={!!state.site} />}
        <div className="map-caption">
          <span>{status.kind === 'ready' ? status.message : '선택한 맵 없음'}</span>
          <span ref={live} id="mapLive" className="muted" />
        </div>
        <div className="map-tools">
          <div className="map-actions">
            <div ref={menuHost} style={{ display: 'contents' }} />
            <details id="layers">
              <summary>▱ 표시 항목</summary>
              <div className="layer-options">
                {LAYERS.map(([key, name, title]) => (
                  <label key={key} title={title}>
                    <input type="checkbox" checked={view.layers[key]} onChange={(e) => toggle(key, e.target.checked)} /> {name}
                  </label>
                ))}
              </div>
            </details>
          </div>
          <div className="zoom-tools">
            <button aria-label="축소" onClick={() => zoom(1 / 1.3)}>−</button>
            <button aria-label="확대" onClick={() => zoom(1.3)}>+</button>
            <button onClick={fit}>전체 맞춤</button>
          </div>
        </div>
        <ObjectInfo />
        <div ref={panelHost} style={{ display: 'contents' }} />
        <span className="map-scale" id="mapScale" ref={ruler} />
      </div>
    </section>
  )
}

function EmptyMap({ status, hasSite }) {
  let title = hasSite ? '현장 맵을 불러오세요' : '현장을 선택하세요'
  let text = hasSite ? '맵을 업로드하고 사용할 버전을 활성화하세요.' : '상단에서 현장을 선택하거나 현장 설정에서 첫 현장을 등록하세요.'
  if (status.kind === 'inactive') { title = '활성 맵 버전이 없습니다'; text = '맵 관리에서 사용할 버전을 활성화하세요.' }
  if (status.kind === 'loading') { title = '맵을 불러오는 중'; text = status.message }
  if (status.kind === 'error') { title = '맵을 불러오지 못했습니다'; text = status.message }
  return (
    <div id="mapEmpty" className="map-empty">
      <span>⌖</span><h2>{title}</h2><p>{text}</p>
      <button onClick={() => { window.location.hash = hasSite ? 'maps' : 'settings' }}>{hasSite ? '맵 관리 열기' : '현장 설정 열기'}</button>
    </div>
  )
}

function ObjectInfo() {
  const state = useApp()
  const selection = state.selection
  if (!selection) return null
  return (
    <div id="objectInfo" className={`object-info${selection.kind === 'robot' ? ' robot-popup' : ''}`}>
      <button className="close" aria-label="선택 해제" onClick={() => patch({ selection: null })}>×</button>
      <div id="objectContent">
        {selection.kind === 'robot' && <RobotInfo id={selection.data.robot_id} />}
        {selection.kind === 'location' && <LocationInfo data={selection.data} />}
        {selection.kind === 'zone' && <ZoneInfo data={selection.data} />}
      </div>
    </div>
  )
}

function LocationInfo({ data }) {
  const state = useApp()
  const registered = data.source === '등록'
  const station = ['pickup', 'tray_return'].includes(data.type) && registered
    ? state.pickupStations.find((s) => s.station_id === data.zone_id) : null
  const close = () => patch({ selection: null })
  const toList = () => {
    patch({ locDraft: { location: { ...data.pose, name: data.name, type: data.type, map_id: app.map }, edit: registered }, selection: null })
    window.location.hash = 'locations'
  }

  return (
    <>
      <h3>{data.name}</h3>
      <p>{types[data.type] || data.type}</p>
      <p>좌표: {poseText(data.pose)}</p>
      <p>{registered ? '관리자가 등록한 목적지' : '맵에 포함된 원본 위치'}</p>
      {/* 위치를 바꿀 수 있는 목적지·충전소는 페이지를 옮기지 않고 오른쪽 패널에서 편집한다 */}
      {registered && deletable(data)
        ? <button type="button" onClick={() => { close(); editors.point.edit(data) }}>{data.type === 'charger' ? '충전소 편집' : '목적지 편집'}</button>
        : <button type="button" onClick={toList}>{registered ? '목적지 편집' : '목적지로 가져오기'}</button>}
      {registered && editors.point?.copyable(data) && <button type="button" onClick={() => { close(); editors.point.copy(data) }}>목적지 복사</button>}
      {registered && deletable(data) && <button type="button" className="danger" onClick={() => run(() => deleteLocation(data))}>목적지 삭제</button>}
      {station && <StationInfo station={station} fromZone={false} />}
    </>
  )
}

const ZONE_TEXT = {
  prohibit: '주행금지구역 (Forbidden zone)', elevator: '엘리베이터 구역 · 위치 표시용', slow: '감속 구역 · 구역 안 속도 제한',
  work: '작업 전용 구역 · 목적지가 안일 때만 진입', oneway: '일방통행 구역 · 표시 전용', pickup: '픽업스테이션 구역 · 적재 장치 위치 표시용 (주행을 막지 않음)',
}
function zoneText(zone) {
  if (zone.type !== 'occupancy') return ZONE_TEXT[zone.type] || zone.type
  if (zone.door) return `자동문 · 문 ID ${zone.door.door_id} · 한 대씩 통과`
  if (zone.gates?.length === 2 && zone.gates[0].gate_id === 'a2b' && zone.gates[1].gate_id === 'b2a') return '양방향 점유 통로 · 한 대씩 통과'
  return zone.gates?.length ? '점유 존 · 한 대씩 통과' : '노드 없는 점유구역 · 한 대씩 진입'
}

function ZoneInfo({ data }) {
  const state = useApp()
  const station = data.type === 'pickup' ? state.pickupStations.find((s) => s.station_id === data.zone_id) : null
  return (
    <>
      <h3>{station?.name || data.name || '이름 없는 구역'}</h3>
      <p>{zoneText(data)}</p>
      {station && <StationInfo station={station} fromZone />}
      <ZoneActions zone={data} />
    </>
  )
}

// 구역 편집·복사·삭제 버튼은 편집기가 만든다
function ZoneActions({ zone }) {
  const box = useRef(null)
  useEffect(() => {
    const node = box.current
    node.replaceChildren()
    editors.zone?.actions(node, zone)
    return () => node.replaceChildren()
  }, [zone])
  return <div ref={box} style={{ display: 'contents' }} />
}

function StationInfo({ station, fromZone }) {
  return (
    <>
      <p>스테이션 ID: {station.station_id}</p>
      {station.node && <p>⇲ 픽업 지점: {poseText(station.node)}</p>}
      <p className={station.return_node ? undefined : 'warn'}>
        {station.return_node ? `⇱ 반납 지점: ${station.return_name} · ${poseText(station.return_node)}` : '⇱ 반납 지점: 없음'}
      </p>
      {station.status !== 'ok' && (
        <>
          <p className="warn">연결 확인 필요: {station.problems.join(', ')}</p>
          {/* 구역이 사라진 손상 스테이션은 구역을 클릭할 수 없으므로 node 쪽에서 정리한다 */}
          {!fromZone && <button type="button" className="danger" onClick={() => run(() => editors.zone.deleteStation(station))}>픽업스테이션 삭제</button>}
        </>
      )}
    </>
  )
}
