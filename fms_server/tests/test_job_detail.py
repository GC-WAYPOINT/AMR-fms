"""FR-U-10 작업 상세: 선행 작업, 지표, 타임라인, 배정 근거 자리."""
from fms_server.tests.test_traffic import env  # noqa: F401  (fixture)

BASE = '/api/v1/sites/hq/jobs'


def test_job_detail_shows_dependencies_metrics_and_timeline(env, tmp_path):
    from fms_server.appdb import AppDb
    from fms_server.events import EventLog
    e = env
    app = e['client'].app
    saved, app.state.events = app.state.events, EventLog(tmp_path / 'ev')   # 세션 공유 events.db 의 같은 job_id 를 피한다
    saved_db, app.state.db = app.state.db, AppDb(tmp_path / 'appdb')
    try:
        _check(e)
    finally:
        # 배정 근거도 이전 시험의 같은 job_id 기록이 섞이지 않게 격리하고 복원한다.
        app.state.db.close()
        app.state.db = saved_db
        app.state.events.stop()
        app.state.events = saved


def _check(e):
    first = e['jobs'].create('hq', [dict(type='move', target='east')], 'R1')
    second = e['jobs'].create('hq', [dict(type='move', target='west')], 'R2', depends_on=[first.job_id])
    e['coord'].dispatch(first.job_id)
    app_events = e['client'].app.state.events
    app_events.record('job.assigned', site_id='hq', robot_id='R1', job_id=first.job_id)
    app_events.record('traffic.wait_end', site_id='hq', robot_id='R1', job_id=first.job_id, seconds=4.5)
    body = e['client'].get(f'{BASE}/{second.job_id}/detail').json()
    assert body['depends_on'] == [{'job_id': first.job_id, 'status': e['jobs'].get(first.job_id).status.value,
                                   'robot_id': 'R1'}]
    assert body['job']['job_id'] == second.job_id and body['mission'] is None
    d = e['client'].get(f'{BASE}/{first.job_id}/detail').json()
    kinds = [x['kind'] for x in d['timeline']]
    assert kinds.index('job.assigned') < kinds.index('traffic.wait_end')   # 시각순 (다른 기록이 섞여도)
    m = d['metrics']
    assert m['traffic_wait_s'] >= 4.5 and m['assign_wait_s'] is not None and m['run_s'] is not None
    assert m['reroutes'] == 0 and m['replans'] == 0 and d['why'] == []
    assert e['client'].get(f'{BASE}/nope/detail').status_code == 404
