import assert from 'node:assert/strict'
import test from 'node:test'

import { buildContext, evidenceLabel, safeLink } from '../src/copilot.js'

test('경로에서 화면 문맥과 선택 ID 를 만든다', () => {
  assert.deepEqual(buildContext('/missions/12', 'site-a'), { screen: 'SC-U12', mission_id: '12', site_id: 'site-a' })
  assert.deepEqual(buildContext('/jobs/J%2D1', ''), { screen: 'SC-U06', job_id: 'J-1' })
  assert.deepEqual(buildContext('/inventory', 's'), { screen: 'SC-U10', site_id: 's' })
})

test('서버가 만든 /react/# 링크만 통과시킨다', () => {
  assert.equal(safeLink('/react/#/missions/3'), '/react/#/missions/3')
  assert.equal(safeLink('https://evil.example/x'), null)
  assert.equal(safeLink('javascript:alert(1)'), null)
  assert.equal(safeLink('/react/#/jobs/"><img>'), null)
  assert.equal(safeLink(null), null)
})

test('근거 표시 이름', () => {
  assert.equal(evidenceLabel({ kind: 'mission', id: '12' }), '미션 M-12')
  assert.equal(evidenceLabel({ kind: 'robot', id: 'AMR-003' }), '로봇 AMR-003')
})
