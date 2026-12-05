"""배정 근거 기록 (FR-S-25, 설계서 TB-29 assignment_log)."""
from __future__ import annotations

from fms_server.appdb import AppDb
from fms_server.assignment_log import TOP_K, AssignmentLog
from fms_server.main import app
from fms_server.task import JobStatus
from fms_server.tests.test_presets_allocator import BASE, env  # noqa: F401  (fixture)


def test_assignment_records_candidates_and_choice(env):
    client, _, jobs, coord, _, online = env
    online('AMR-001', x=1.2, y=1.2, battery=90)
    online('AMR-002', x=8.0, y=8.0, battery=90)
    r = client.post(BASE + '/jobs', json={'commands': [{'type': 'move', 'target': 'a1'}], 'auto_assign': True})
    job_id = r.json()['job_id']
    coord.allocate_pending()
    assert jobs.get(job_id).status == JobStatus.ASSIGNED and jobs.get(job_id).robot_id == 'AMR-001'
    rows = AssignmentLog(app.state.db).latest(job_id)
    assert [(row['robot_id'], row['rank_no'], row['chosen']) for row in rows] == [('AMR-001', 1, True), ('AMR-002', 2, False)]
    first = rows[0]
    assert first['strategy'] == 'GREEDY' and first['trigger_kind'] == 'ASSIGN'
    assert set(first['terms']) == {'travel', 'floor', 'battery', 'wait', 'total'}
    assert first['total'] == first['terms']['total'] < rows[1]['total']
    assert first['terms']['battery'] == rows[1]['terms']['battery'] > 0


def test_top_k_and_chosen_outside_kept(tmp_path):
    store = AssignmentLog(AppDb(tmp_path))

    class Job:
        job_id = 'hq-J0001'

    ranked = [f'AMR-{i:03d}' for i in range(1, 9)]
    terms = {rid: {'total': float(i)} for i, rid in enumerate(ranked)}
    store.record(Job, 'AMR-008', ranked, terms)   # 앞 순위 로봇이 dispatch 에서 거절된 경우
    rows = store.history('hq-J0001')
    assert len(rows) == TOP_K + 1 and rows[-1]['robot_id'] == 'AMR-008' and rows[-1]['chosen'] and rows[-1]['rank_no'] == 8
    assert store.latest('hq-J0001', limit=3)[0]['robot_id'] == 'AMR-001'
    assert store.latest('none') == []


def test_recorder_failure_does_not_block_dispatch(env):
    client, _, jobs, coord, _, online = env
    online('AMR-001', x=1.2, y=1.2)

    def broken(*args):
        raise RuntimeError('DB 오류')

    coord.assignment_recorders.insert(0, broken)
    try:
        r = client.post(BASE + '/jobs', json={'commands': [{'type': 'move', 'target': 'a1'}], 'auto_assign': True})
        coord.allocate_pending()
        assert jobs.get(r.json()['job_id']).status == JobStatus.ASSIGNED
    finally:
        coord.assignment_recorders.remove(broken)
