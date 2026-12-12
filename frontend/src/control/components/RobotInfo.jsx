import { useEffect, useRef, useState } from 'react'
import { useApp, app } from '../store.js'
import * as robotDetails from '../map/robotDetails.js'

// 진행 중인 작업 (로봇의 오더와 같은 것을 먼저)
function robotJob(robot) {
  const active = ['assigned', 'working', 'canceling']
  return app.jobs.find((j) => j.robot_id === robot.robot_id && active.includes(j.status) && j.order_id === robot.state?.order_id)
    || app.jobs.find((j) => j.robot_id === robot.robot_id && active.includes(j.status))
}

export default function RobotInfo({ id }) {
  const state = useApp()
  const box = useRef(null)
  const [, setTick] = useState(0)
  useEffect(() => {
    const timer = setInterval(() => setTick((n) => n + 1), 1000)   // 마지막 수신 경과 시간
    return () => clearInterval(timer)
  }, [])
  useEffect(() => {
    const robot = state.robots.get(id) || { robot_id: id, liveness: 'LOST', state: null }
    robotDetails.render(box.current, robot, robotJob(robot), state.batteryRemaining.get(id))
  })
  return <div ref={box} />
}
