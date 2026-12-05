import assert from 'node:assert/strict'
import test from 'node:test'

import { metricRows, validateExperimentReport } from '../src/experimentReport.js'

function sampleReport() {
  const summary = []
  const paired_tests = []
  for (let condition = 1; condition <= 5; condition += 1) {
    for (const robots of [2, 5, 10, 20]) {
      summary.push({ condition, robots, policy: 'rule', metrics: { duration_s: { mean: 100, std: 4, n: 3 } } })
      summary.push({ condition, robots, policy: 'ai', metrics: { duration_s: { mean: 90, std: 3, n: 3 } } })
      paired_tests.push({ condition, robots, metrics: { duration_s: { mean_difference: -10, pvalue: 0.01, n: 3 } } })
    }
  }
  return { baseline: 'rule', candidate: 'ai', metrics: ['duration_s'], summary, paired_tests }
}

test('유효한 보고서를 조건과 로봇 수 순서의 20개 행으로 만든다', () => {
  const report = validateExperimentReport(sampleReport())
  const rows = metricRows(report, 'duration_s')
  assert.equal(rows.length, 20)
  assert.deepEqual([rows[0].condition, rows[0].robots], [1, 2])
  assert.deepEqual([rows.at(-1).condition, rows.at(-1).robots], [5, 20])
  assert.equal(rows[0].test.pvalue, 0.01)
})

test('필수 비교 데이터가 없는 보고서는 거부한다', () => {
  assert.throws(() => validateExperimentReport({ metrics: [] }), /baseline과 candidate/)
})
