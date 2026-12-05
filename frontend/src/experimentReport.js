const ROBOT_COUNTS = [2, 5, 10, 20]

export function validateExperimentReport(value) {
  if (!value || typeof value !== 'object') throw new Error('보고서 JSON의 최상위 값은 객체여야 합니다.')
  if (!value.baseline || !value.candidate) throw new Error('baseline과 candidate가 필요합니다.')
  if (!Array.isArray(value.metrics) || !value.metrics.length) throw new Error('비교 지표가 없습니다.')
  if (!Array.isArray(value.summary) || !Array.isArray(value.paired_tests)) {
    throw new Error('summary와 paired_tests 배열이 필요합니다.')
  }
  for (const metric of value.metrics) {
    if (!value.summary.some((row) => row.metrics?.[metric])) throw new Error(`${metric} 요약값이 없습니다.`)
    if (!value.paired_tests.some((row) => row.metrics?.[metric])) throw new Error(`${metric} 검정값이 없습니다.`)
  }
  return value
}

export function metricRows(report, metric) {
  const summary = new Map(report.summary.map((row) => [`${row.condition}:${row.robots}:${row.policy}`, row.metrics?.[metric]]))
  const paired = new Map(report.paired_tests.map((row) => [`${row.condition}:${row.robots}`, row.metrics?.[metric]]))
  const conditions = [...new Set(report.paired_tests.map((row) => Number(row.condition)))].sort((a, b) => a - b)
  const rows = []
  for (const condition of conditions) {
    for (const robots of ROBOT_COUNTS) {
      const baseline = summary.get(`${condition}:${robots}:${report.baseline}`)
      const candidate = summary.get(`${condition}:${robots}:${report.candidate}`)
      const test = paired.get(`${condition}:${robots}`)
      if (baseline && candidate && test) rows.push({ condition, robots, baseline, candidate, test })
    }
  }
  if (!rows.length) throw new Error(`${metric}에 표시할 조건별 결과가 없습니다.`)
  return rows
}

export { ROBOT_COUNTS }
