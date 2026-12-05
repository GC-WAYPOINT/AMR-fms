import { useMemo, useState } from 'react'
import { metricRows, ROBOT_COUNTS, validateExperimentReport } from './experimentReport.js'
import './AdminPages.css'

const COLORS = ['#315f94', '#2d7b57', '#d07a2d', '#7654a6', '#ba4a55']

function ResultChart({ report, metric }) {
  const rows = metricRows(report, metric)
  const conditions = [...new Set(rows.map((row) => row.condition))]
  const values = rows.flatMap((row) => [row.baseline.mean, row.candidate.mean])
  const width = 900
  const height = 390
  const pad = { left: 65, right: 170, top: 35, bottom: 55 }
  const min = Math.min(...values)
  const max = Math.max(...values)
  const span = max - min || 1
  const x = (robots) => pad.left + ROBOT_COUNTS.indexOf(robots) * (width - pad.left - pad.right) / (ROBOT_COUNTS.length - 1)
  const y = (value) => pad.top + (max - value) / span * (height - pad.top - pad.bottom)

  function path(condition, key) {
    return rows.filter((row) => row.condition === condition)
      .map((row, index) => `${index ? 'L' : 'M'} ${x(row.robots)} ${y(row[key].mean)}`).join(' ')
  }

  return (
    <div className="chart-scroll">
      <svg className="comparison-chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`${metric} 실험 비교 그래프`}>
        {[0, 1, 2, 3, 4].map((tick) => {
          const value = min + span * tick / 4
          const py = y(value)
          return <g key={tick}><line x1={pad.left} y1={py} x2={width - pad.right} y2={py} stroke="#e3e8ee" />
            <text x={pad.left - 8} y={py + 4} textAnchor="end" fontSize="11" fill="#647286">{value.toFixed(2)}</text></g>
        })}
        {ROBOT_COUNTS.map((robots) => <text key={robots} x={x(robots)} y={height - 22} textAnchor="middle" fontSize="12" fill="#647286">{robots}대</text>)}
        {conditions.map((condition, index) => <g key={condition}>
          <path d={path(condition, 'baseline')} fill="none" stroke={COLORS[index % COLORS.length]} strokeWidth="2.5" strokeDasharray="7 5" />
          <path d={path(condition, 'candidate')} fill="none" stroke={COLORS[index % COLORS.length]} strokeWidth="2.5" />
          <line x1={width - 145} y1={55 + index * 24} x2={width - 115} y2={55 + index * 24} stroke={COLORS[index % COLORS.length]} strokeWidth="3" />
          <text x={width - 106} y={59 + index * 24} fontSize="12" fill="#445267">조건 {condition}</text>
        </g>)}
        <text x={width - 145} y={height - 55} fontSize="11" fill="#647286">점선: {report.baseline}</text>
        <text x={width - 145} y={height - 37} fontSize="11" fill="#647286">실선: {report.candidate}</text>
      </svg>
    </div>
  )
}

function ExperimentComparePage() {
  const [report, setReport] = useState(null)
  const [metric, setMetric] = useState('')
  const [fileName, setFileName] = useState('')
  const [error, setError] = useState('')

  async function loadFile(event) {
    const file = event.target.files?.[0]
    if (!file) return
    setError('')
    try {
      const parsed = validateExperimentReport(JSON.parse(await file.text()))
      setReport(parsed)
      setMetric(parsed.metrics[0])
      setFileName(file.name)
    } catch (err) {
      setReport(null)
      setMetric('')
      setFileName('')
      setError(err instanceof SyntaxError ? 'JSON 파일 형식을 확인하세요.' : err.message)
    }
  }

  const rows = useMemo(() => report && metric ? metricRows(report, metric) : [], [report, metric])

  return (
    <div className="admin-layout">
      <div className="page-heading">
        <div>
          <p className="eyebrow">EXPERIMENTS</p>
          <h1>실험 결과 비교</h1>
          <p>조건 1~5와 로봇 2·5·10·20대 결과의 평균±표준편차와 대응표본 검정 p값을 비교합니다.</p>
        </div>
      </div>
      {error && <p className="feedback error" role="alert">{error}</p>}

      <section className="admin-panel">
        <label className="file-drop">
          <span><strong>실험 보고서 불러오기</strong><br />ai.experiment_report가 만든 summary.json을 선택하세요.</span>
          <input type="file" accept="application/json,.json" onChange={loadFile} />
        </label>
      </section>

      {report && (
        <>
          <section className="admin-panel">
            <div className="admin-toolbar">
              <div><p className="eyebrow">{fileName}</p><h2>{report.baseline} → {report.candidate}</h2></div>
              <label className="compact-field">지표
                <select value={metric} onChange={(event) => setMetric(event.target.value)}>
                  {report.metrics.map((name) => <option key={name} value={name}>{name}</option>)}
                </select>
              </label>
            </div>
            <ResultChart report={report} metric={metric} />
          </section>

          <section className="admin-panel">
            <div className="section-heading"><div><p className="eyebrow">PAIRED TEST</p><h2>{metric} 상세 비교</h2></div></div>
            <div className="table-scroll">
              <table>
                <thead><tr><th>조건</th><th>로봇</th><th>{report.baseline} 평균±표준편차</th><th>{report.candidate} 평균±표준편차</th><th>평균 차이</th><th>p값</th><th>seed</th></tr></thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={`${row.condition}-${row.robots}`}>
                      <td>{row.condition}</td><td>{row.robots}대</td>
                      <td>{row.baseline.mean.toFixed(3)} ± {row.baseline.std.toFixed(3)}</td>
                      <td>{row.candidate.mean.toFixed(3)} ± {row.candidate.std.toFixed(3)}</td>
                      <td>{row.test.mean_difference.toFixed(3)}</td>
                      <td className={row.test.pvalue < 0.05 ? 'significant' : 'not-significant'}>{row.test.pvalue.toPrecision(4)}</td>
                      <td>{row.test.n}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  )
}

export default ExperimentComparePage
