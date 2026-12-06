"""FR-S-12 겹침 판정: 같은 맵 로봇 쌍의 점유 원이 겹치면 새 겹침만 OVERLAP 이벤트로, 풀리면 지속 시간을 남긴다."""
from common.schemas import LocalizationState
from fms_server.fleet import Fleet
from fms_server.overlap import OverlapMonitor, occupancy_radius
from fms_server.tests.factories import make_state


def put(fleet, rid, x, y, map_id="m1", **kw):
    fleet.apply_state(make_state(rid, x=x, y=y, map_id=map_id, map_version="v1").model_copy(update=kw))


def test_overlap_is_recorded_once_per_episode():
    fleet, log = Fleet(), []
    mon = OverlapMonitor(fleet, lambda kind, **d: log.append((kind, d)))
    put(fleet, "A", 0, 0)
    put(fleet, "B", 3, 0)
    r = occupancy_radius(fleet.get("A").state)
    assert mon.tick(0.0) == [] and log == []
    put(fleet, "B", 2 * r - 0.05, 0)                       # 점유 원이 겹쳤다
    new = mon.tick(0.2)
    assert [n["robots"] for n in new] == [["A", "B"]] and log[0][0] == "traffic.overlap"
    assert log[0][1]["severity"] == "warning" and log[0][1]["distance"] < log[0][1]["limit"]
    put(fleet, "B", 2 * r - 0.2, 0)
    assert mon.tick(0.4) == [] and len(log) == 1            # 이어지는 겹침은 다시 남기지 않는다
    put(fleet, "B", 2 * r + 0.1, 0)                         # 풀렸다
    mon.tick(1.0)
    kind, data = log[-1]
    assert kind == "traffic.overlap_end" and data["seconds"] == 0.8 and data["min_distance"] == round(2 * r - 0.2, 3)
    assert mon.snapshot() == {"total": 1, "active": []}


def test_only_same_map_and_localized_robots_are_compared():
    fleet, log = Fleet(), []
    mon = OverlapMonitor(fleet, lambda kind, **d: log.append(kind))
    put(fleet, "A", 0, 0, map_id="m1")
    put(fleet, "B", 0.1, 0, map_id="m2")                    # 다른 층
    put(fleet, "C", 0.1, 0.1, map_id="m1", localization=LocalizationState.UNLOCALIZED)
    assert mon.tick(0.0) == [] and log == []


def test_different_map_versions_are_not_one_overlap_pair():
    fleet, log = Fleet(), []
    mon = OverlapMonitor(fleet, lambda kind, **d: log.append(kind))
    put(fleet, 'A', 0, 0)
    put(fleet, 'B', .1, 0, map_version='old')
    assert mon.tick(0) == [] and log == []


def test_runtime_requires_registered_active_map_reports():
    """서버에 연결된 판정기는 등록·활성 버전을 확인한 보고만 지표에 포함한다."""
    from types import SimpleNamespace
    fleet, log = Fleet(), []
    assignments = {'A': SimpleNamespace(site_id='hq', map_id='floor'),
                   'B': SimpleNamespace(site_id='hq', map_id='floor')}
    store = SimpleNamespace(map_uid=lambda mid: 'm1', active_version=lambda mid: 'v1')
    registry = SimpleNamespace(assignment_for=assignments.get, map_store=lambda site: store)
    mon = OverlapMonitor(fleet, lambda kind, **d: log.append((kind, d)), registry=registry)
    put(fleet, 'A', 0, 0)
    put(fleet, 'B', .1, 0, map_version='old')
    put(fleet, 'unregistered', .2, 0)
    assert mon.tick(0) == []
    put(fleet, 'B', .1, 0)
    assert len(mon.tick(.2)) == 1
    assert log[0][1]['site_id'] == 'hq' and log[0][1]['map_version'] == 'v1'


def test_state_reports_drive_judgement_at_most_every_period():
    fleet, log, clock = Fleet(), [], [0.0]
    mon = OverlapMonitor(fleet, lambda kind, **d: log.append(kind), clock=lambda: clock[0])
    mon.start()
    put(fleet, "A", 0, 0)
    put(fleet, "B", 0.2, 0)                     # 겹침, 그러나 직전 판정(A 보고)에서 200ms 안 지났다
    assert log == []
    clock[0] = 0.25
    put(fleet, "B", 0.2, 0)
    assert log == ["traffic.overlap"]
    mon.stop()
    clock[0] = 1.0
    put(fleet, "B", 5, 0)
    assert log == ["traffic.overlap"]           # 멈춘 뒤에는 판정하지 않는다
