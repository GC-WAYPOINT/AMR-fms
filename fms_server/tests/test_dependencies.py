"""작업 선후관계 (FR-S-20, 설계서 6.2-26 · API-071 depends_on).

blocked: 선행 대기, 배정 제외, 취소 허용. 선행이 모두 success 면 pending 으로 풀린다.
선행이 failed·canceled 면 정책(operator: blocked 유지 + 경고, cascade: 연쇄 취소). 재시도하면 선행 참조가 새 작업으로 옮겨진다.
"""
import pytest

from fms_server import task
from fms_server.task import JobError, JobStatus, JobStore
from fms_server.tests.test_presets_allocator import BASE, env  # noqa: F401  (fixture)

MOVE = [{'type': 'move', 'target': 'a1'}]


def post(client, depends_on=(), **extra):
    return client.post(BASE + '/jobs', json={'commands': MOVE, 'auto_assign': True, 'depends_on': list(depends_on), **extra})


def make(client, depends_on=()):
    r = post(client, depends_on)
    assert r.status_code == 200, r.text
    return r.json()['job_id']


def finish(coord, jobs, job_id, status):
    with coord.lock:
        coord._finish(jobs.get(job_id), status, None if status == JobStatus.SUCCESS else '시험')


@pytest.fixture
def events(env, monkeypatch):
    _, _, _, coord, _, _ = env
    seen = []
    real = coord._event

    def capture(kind, job=None, severity='info', **data):
        seen.append((kind, job.job_id if job else None, data))
        real(kind, job, severity, **data)

    monkeypatch.setattr(coord, '_event', capture)
    return seen


def test_blocked_until_predecessor_success_then_assigned(env, events):
    client, _, jobs, coord, _, online = env
    pre = make(client)
    r = post(client, [pre])
    body = r.json()
    assert r.status_code == 200 and body['status'] == 'blocked' and body['depends_on'] == [pre]

    online()
    coord.allocate_pending()   # 로봇 1대: 선행만 배정되고 blocked 는 배정 대상이 아니다
    assert jobs.get(pre).status == JobStatus.ASSIGNED and jobs.get(body['job_id']).status == JobStatus.BLOCKED
    r = client.post(f"{BASE}/jobs/{body['job_id']}/dispatch", json={'robot_id': 'AMR-001'})
    assert r.status_code in (409, 422)   # 수동 배정도 pending 만

    finish(coord, jobs, pre, JobStatus.SUCCESS)
    assert jobs.get(body['job_id']).status == JobStatus.PENDING
    assert ('job.unblocked', body['job_id'], {'pre_job_id': pre}) in events
    coord.allocate_pending()
    assert jobs.get(body['job_id']).status == JobStatus.ASSIGNED


def test_all_predecessors_must_succeed(env):
    client, _, jobs, coord, _, _ = env
    a, b = make(client), make(client)
    after = make(client, [a, b, a])   # 중복은 한 번만
    assert jobs.get(after).depends_on == [a, b]
    finish(coord, jobs, a, JobStatus.SUCCESS)
    assert jobs.get(after).status == JobStatus.BLOCKED
    finish(coord, jobs, b, JobStatus.SUCCESS)
    assert jobs.get(after).status == JobStatus.PENDING


def test_already_succeeded_predecessor_gives_pending(env):
    client, _, jobs, coord, _, _ = env
    pre = make(client)
    finish(coord, jobs, pre, JobStatus.SUCCESS)
    assert post(client, [pre]).json()['status'] == 'pending'


@pytest.mark.parametrize('case', ['missing', 'failed', 'canceled', 'not_list'])
def test_invalid_dependency_rejected(env, case):
    client, _, jobs, coord, _, _ = env
    pre = make(client)
    if case == 'failed':
        finish(coord, jobs, pre, JobStatus.FAILED)
    elif case == 'canceled':
        coord.cancel(pre)
    before = len(jobs.list('hq'))
    if case == 'not_list':
        r = client.post(BASE + '/jobs', json={'commands': MOVE, 'depends_on': pre})
        assert r.status_code == 422
    else:
        r = post(client, ['hq-J9999' if case == 'missing' else pre])
        assert r.status_code == 409, r.text   # 설계서 ERR-4012
    assert len(jobs.list('hq')) == before


def test_failed_predecessor_keeps_blocked_and_retry_moves_reference(env, events):
    client, _, jobs, coord, _, _ = env
    pre = make(client)
    after = make(client, [pre])
    finish(coord, jobs, pre, JobStatus.FAILED)
    # 기본 정책(운영자 확인): 후속은 blocked 로 남고 경고 이벤트
    assert jobs.get(after).status == JobStatus.BLOCKED
    assert ('job.dependency_failed', after, {'pre_job_id': pre, 'pre_status': 'failed'}) in events

    r = client.post(f'{BASE}/jobs/{pre}/retry')
    assert r.status_code == 200, r.text
    retry = r.json()['job_id']
    assert jobs.get(after).depends_on == [retry]   # 선행 참조 이전
    finish(coord, jobs, retry, JobStatus.SUCCESS)
    assert jobs.get(after).status == JobStatus.PENDING


def test_retry_of_succeeded_job_does_not_move(env):
    client, _, jobs, coord, _, _ = env
    pre = make(client)
    after = make(client, [pre])
    finish(coord, jobs, pre, JobStatus.SUCCESS)
    client.post(f'{BASE}/jobs/{pre}/retry')
    assert jobs.get(after).depends_on == [pre] and jobs.get(after).status == JobStatus.PENDING


def test_cascade_policy_cancels_chain(env, events, monkeypatch):
    client, _, jobs, coord, _, _ = env
    monkeypatch.setattr(task, 'DEPENDENCY_FAILURE_POLICY', task.DEPENDENCY_CASCADE)
    a = make(client)
    b = make(client, [a])
    c = make(client, [b])
    finish(coord, jobs, a, JobStatus.FAILED)
    assert jobs.get(b).status == jobs.get(c).status == JobStatus.CANCELED
    canceled = [job for kind, job, _ in events if kind == 'job.canceled']   # KPI 는 job.canceled 이벤트로 센다
    assert canceled == [b, c]


def test_cancel_blocked_job(env, events):
    client, _, jobs, _, _, _ = env
    pre = make(client)
    after = make(client, [pre])
    r = client.post(f'{BASE}/jobs/{after}/cancel', json={})
    assert r.status_code == 200 and r.json()['status'] == 'canceled'
    assert ('job.canceled', after) in [(k, j) for k, j, _ in events]


def test_cannot_delete_predecessor_with_waiting_job(env):
    client, _, jobs, _, _, _ = env
    pre = make(client)
    after = make(client, [pre])
    with pytest.raises(JobError, match='기다리는 작업'):
        jobs.delete(pre)
    jobs.delete(after)
    jobs.delete(pre)


def test_blocked_and_depends_on_survive_reload(env, tmp_path):
    client, _, jobs, _, _, _ = env
    pre = make(client)
    after = make(client, [pre])
    reloaded = JobStore(tmp_path).get(after)
    assert reloaded.status == JobStatus.BLOCKED and reloaded.depends_on == [pre]
    assert not JobStatus.BLOCKED.terminal
