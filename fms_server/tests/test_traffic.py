"""교통 제어의 중복 허가·대기 node 경합·재시작·취소 회귀 검증."""
import io
import json
import time

import pytest
from PIL import Image, ImageDraw
from fastapi.testclient import TestClient

from common.schemas import BusySubState, LocalizationState, Order, Pose, RobotState
from fms_server.fleet import Fleet
from fms_server.main import app
from fms_server.sites import SiteRegistry
from fms_server.task import JobCoordinator, JobError, JobStatus, JobStore
from fms_server.tests.factories import make_state
from fms_server.tests.test_task import FakeMqtt

BASE = '/api/v1/sites/hq/maps/f1'


def pose(x,y):
    return dict(x=x,y=y,theta=0)


def zone_body(version):
    return dict(base_version=version,name='교차로',type='occupancy',x=7,y=0,width=2,height=10,
                gates=[dict(gate_id='west',wait=pose(5,3),exit=pose(11,3)),
                       dict(gate_id='east',wait=pose(11,7),exit=pose(5,7))])


@pytest.fixture
def env(tmp_path, monkeypatch):
    with TestClient(app) as client:
        app.state.allocator.stop()
        app.state.job_coordinator.stop()
        registry = SiteRegistry(tmp_path)
        registry.create_site('hq','시험')
        img = io.BytesIO()
        Image.new('L',(80,50),255).save(img,format='PNG')
        result = registry.map_store('hq').ingest_upload('f1',{
            'fms_map.json':json.dumps(dict(name='hall',image='grid.png',resolution=.2,
                                          origin_x=0,origin_y=0,width_px=80,height_px=50)).encode(),
            'grid.png':img.getvalue()},activate=True)
        fleet, jobs, mqtt = Fleet(), JobStore(tmp_path), FakeMqtt()
        coord = JobCoordinator(fleet,registry,jobs,mqtt)
        coord.start()
        app.state.sites, app.state.fleet = registry, fleet
        app.state.jobs, app.state.job_coordinator = jobs, coord
        app.state.coordinator._registry = registry
        app.state.broadcaster._registry = registry
        monkeypatch.setattr(app.state.coordinator,'notify_map_activated',lambda *args: [])
        def report(rid,x,y,order=None,node=None,**changes):
            state = make_state(rid,x=x,y=y,map_id=registry.map_store('hq').map_uid('f1'),
                               map_version=registry.map_store('hq').active_version('f1'),
                               state=RobotState.BUSY if order else RobotState.IDLE,
                               order_id=order.order_id if order else None)
            update = dict(traffic_control=True,timestamp=time.time(),**changes)
            if order:
                update.update(order_update_id=order.order_update_id,sub_state=BusySubState.WAITING)
            if node is not None:
                update.update(last_node_id=order.nodes[node].node_id,last_node_sequence_id=node)
            fleet.apply_state(state.model_copy(update=update))
        for rid,x,y in [('R1',3,3),('R2',13,7),('R3',3,1)]:
            registry.register_robot('hq',rid,'f1')
            report(rid,x,y)
        registry.location_store('hq').create('east','f1',13,3,0)
        registry.location_store('hq').create('west','f1',3,7,0)
        yield dict(client=client,registry=registry,fleet=fleet,jobs=jobs,mqtt=mqtt,
                   coord=coord,report=report,version=result.version,tmp=tmp_path)
        coord.stop()


def add_zone(e):
    r = e['client'].post(BASE+'/zones',json=zone_body(e['version']))
    assert r.status_code == 200, r.text
    for rid,x,y in [('R1',3,3),('R2',13,7),('R3',3,1)]:
        e['report'](rid,x,y)
    return r.json()


def dispatch(e,rid,target):
    job = e['jobs'].create('hq',[dict(type='move',target=target)],rid)
    e['coord'].dispatch(job.job_id)
    return job, Order.model_validate(job.order_snapshot)


def latest(job):
    return Order.model_validate(job.order_snapshot)


def automatic_body(version, **changes):
    return {**zone_body(version), "type": "occupancy_auto", "gates": [], **changes}


def add_automatic_zone(e, **changes):
    result = e["client"].post(BASE + "/zones", json=automatic_body(e["version"], **changes))
    assert result.status_code == 200, result.text
    for rid in ("R1", "R2", "R3"):
        p = e["fleet"].get(rid).state.pose
        e["report"](rid, p.x, p.y)
    return result.json()


def arrive(e, job, node):
    order = latest(job)
    p = order.nodes[node].position
    e["report"](job.robot_id, p.x, p.y, order, node=node)


def leases(e,kind):
    return [v for v in e['coord'].traffic.data['leases'].values() if v['kind']==kind]


def test_zone_is_not_baked_and_gate_snapshots_survive_rebake(env):
    z = add_zone(env)
    store = env['registry'].map_store('hq')
    assert store.load_map_model('f1').is_free(8,5)
    ann = store.load_annotations('f1')
    assert ann.zones[-1].gates[0].wait.x == 5
    r = env['client'].post(BASE+'/zones',json=dict(base_version=z['version'],name='표시',type='elevator',x=1,y=8,width=1,height=1))
    assert r.status_code == 200, r.text
    assert store.load_annotations('f1').zones[0].gates == ann.zones[0].gates
    assert store.verify_integrity('f1') == []


def test_congestion_heatmap_returns_gate_coordinates_and_rule_fallback(env):
    zone = add_zone(env)
    response = env['client'].get('/api/v1/ai/sites/hq/maps/f1/congestion-heatmap')
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['site_id'] == 'hq' and body['map_id'] == 'f1'
    assert body['count'] == 2
    west = next(row for row in body['nodes'] if row['gate_id'] == 'west')
    assert west['zone_id'] == zone['zone_id']
    assert (west['x'], west['y']) == (5.0, 3.0)
    assert west['expected_wait_s'] == 0.0
    assert west['source'] == 'rule' and west['intensity'] == 0.0


def test_congestion_heatmap_with_active_job(env):
    """진행 중 작업이 있으면 최근 주문 밀도를 계산한다 (예전에는 datetime import 누락으로 500)."""
    add_zone(env)
    dispatch(env, 'R1', 'east')
    response = env['client'].get('/api/v1/ai/sites/hq/maps/f1/congestion-heatmap')
    assert response.status_code == 200, response.text


def test_floor_limit_queues_and_releases_after_confirmed_completion(env):
    assert env['client'].put(BASE+'/traffic',json={'max_moving_robots':1}).status_code == 200
    a, oa = dispatch(env,'R1','east')
    b, ob = dispatch(env,'R2','west')
    assert all(n.released for n in oa.nodes)
    assert not any(n.released for n in ob.nodes)
    env['report']('R2',13,7,ob)  # 대기 오더도 정원에 추가 집계하지 않는다.
    env['report']('R1',3,3,oa)
    assert len(leases(env,'floor')) == 1
    env['report']('R1',13,3)
    assert a.status.value == 'success'
    assert all(n.released for n in latest(b).nodes)
    assert leases(env,'floor')[0]['robot'] == 'R2'


def test_opposite_directions_only_one_enters_and_exit_releases(env):
    add_zone(env)
    a, oa = dispatch(env,'R1','east')
    b, ob = dispatch(env,'R2','west')
    assert [n.released for n in oa.nodes] == [True,False,False]
    env['report']('R1',5,3,oa,node=0)
    assert latest(a).nodes[1].released
    assert latest(a).nodes[1].allowed_zone_ids
    env['report']('R2',11,7,ob,node=0)
    assert not latest(b).nodes[1].released
    assert len(leases(env,'zone')) == 1
    env['report']('R1',11,3,latest(a),node=1)
    assert latest(a).nodes[-1].released
    assert latest(b).nodes[1].released
    assert len(leases(env,'zone')) == 1
    assert leases(env,'zone')[0]['robot']=='R2'
    # 추가한 대기·출구 node를 원래 작업 완료로 세지 않는다.
    assert a.done_commands == 0


def test_same_wait_node_is_reserved_before_approach(env):
    add_zone(env)
    a, oa = dispatch(env,'R1','east')
    b, ob = dispatch(env,'R3','east')
    assert oa.nodes[0].released
    assert not any(n.released for n in ob.nodes)
    assert len(leases(env,'wait')) == 1


def test_cancel_inside_and_restart_keep_zone_blocked(env):
    add_zone(env)
    a, oa = dispatch(env,'R1','east')
    env['report']('R1',5,3,oa,node=0)
    env['report']('R1',8,3,latest(a),node=0)
    env['coord'].cancel(a.job_id)
    env['report']('R1',8,3)
    assert a.status.value == 'canceled'
    assert len(leases(env,'zone')) == 1
    env['coord'].stop()
    restored = JobCoordinator(env['fleet'],env['registry'],JobStore(env['tmp']),env['mqtt'])
    env['coord'] = restored
    restored.start()
    restored.tick_traffic()
    assert len(leases(env,'zone')) == 1
    env['report']('R1',11,3)
    assert not leases(env,'zone')


def test_lost_localization_and_disconnect_never_release(env):
    add_zone(env)
    a, oa = dispatch(env,'R1','east')
    env['report']('R1',5,3,oa,node=0)
    env['report']('R1',11,3,latest(a),node=1,localization=LocalizationState.UNLOCALIZED)
    assert len(leases(env,'zone')) == 1
    env['fleet'].forget('R1')
    env['coord'].tick_traffic()
    assert len(leases(env,'zone')) == 1


def test_validation_old_client_and_busy_zone_edit(env):
    body = zone_body(env['version'])
    body['gates'] = []
    assert env['client'].post(BASE+'/zones',json=body).status_code == 422
    assert env['client'].put(BASE+'/traffic',json={'max_moving_robots':0}).status_code == 422
    assert env['client'].put(BASE+'/traffic',json={'max_moving_robots':True}).status_code == 422
    z = add_zone(env)
    old = env['fleet'].get('R1').state.model_copy(update={'traffic_control':False})
    env['fleet'].apply_state(old)
    with pytest.raises(JobError,match='지원하지'):
        dispatch(env,'R1','east')
    env['report']('R1',3,3)
    dispatch(env,'R1','east')
    r = env['client'].delete(BASE+'/zones/'+z['zone_id'],params={'base_version':z['version']})
    assert r.status_code == 409


def test_chassis_clearance_and_unknown_peer_block_entry(env):
    add_zone(env)
    a, oa = dispatch(env,'R1','east')
    b, ob = dispatch(env,'R2','west')
    env['report']('R1',5,3,oa,node=0)
    env['report']('R2',11,7,ob,node=0)
    # 중심만 나왔고 차체는 걸쳐 있다. 잘못된 exit 노드 보고만으로 해제하지 않는다.
    env['report']('R1',9.2,3,latest(a),node=1)
    assert not latest(b).nodes[1].released
    assert leases(env,'zone')[0]['robot']=='R1'
    env['fleet'].forget('R3')
    env['report']('R1',11,3,latest(a),node=1)
    assert not latest(b).nodes[1].released
    state = env['client'].get(BASE+'/traffic').json()
    assert state['zones'][0]['status']=='blocked'
    env['report']('R3',3,1)
    assert latest(b).nodes[1].released


def test_other_map_edits_cannot_bypass_live_traffic_guard(env):
    z = add_zone(env)
    dispatch(env,'R1','east')
    r = env['client'].post(BASE+'/activate',json={'version':env['version']})
    assert r.status_code == 409
    r = env['client'].post(BASE+'/zones',json=dict(base_version=z['version'],name='표시',
                                                 type='elevator',x=1,y=8,width=1,height=1))
    assert r.status_code == 409
    assert env['registry'].map_store('hq').active_version('f1') == z['version']


def test_lower_limit_preserves_existing_permits(env):
    env['client'].put(BASE+'/traffic',json={'max_moving_robots':2})
    a, _ = dispatch(env,'R1','east')
    b, _ = dispatch(env,'R2','west')
    assert env['client'].put(BASE+'/traffic',json={'max_moving_robots':1}).status_code == 200
    c, oc = dispatch(env,'R3','east')
    assert all(n.released for n in latest(a).nodes+latest(b).nodes)
    assert not any(n.released for n in oc.nodes)
    assert len(leases(env,'floor'))==2


def test_rotated_zones_use_actual_boundary_for_overlap_mask_and_legacy_leases(env):
    from fms_server.traffic import ZonePlanner, bounds, intersects
    client = env['client']
    def rotated(version,cx,cy):
        return dict(base_version=version,name='회전 교차로',type='occupancy',
                    x=cx-.5,y=cy-3,width=1,height=6,rotation=45,
                    gates=[dict(gate_id='diagonal',wait=pose(cx-3,cy-3),exit=pose(cx+3,cy+3))])
    first = client.post(BASE+'/zones',json=rotated(env['version'],8,5))
    assert first.status_code == 200,first.text
    store = env['registry'].map_store('hq')
    z = store.load_annotations('f1').zone_by_id(first.json()['zone_id'])
    frame = bounds(z)
    assert intersects(frame,Pose(**pose(8,5)),0)
    assert not intersects(frame,Pose(**pose(6,3)),0)  # 외접 사각형의 빈 모서리
    assert intersects((7,0,9,10),Pose(**pose(8,5)),.5)  # 이전 예약 포맷
    assert not intersects((7,0,9,10),Pose(**pose(10,5)),.5)
    planner = ZonePlanner(store.load_map_model('f1'),[z],env['fleet'].get('R1').state)
    cells = planner._zone_cells(z, planner.margin)
    x,y = planner.model.world_to_pixel(6,3)
    assert not cells[y,x]
    x,y = planner.model.world_to_pixel(8,5)
    assert cells[y,x]
    second = client.post(BASE+'/zones',json=rotated(first.json()['version'],9.4,6.4))
    assert second.status_code == 200,second.text  # 외접 사각형은 겹쳐도 실제 존은 분리됨
    overlap = client.post(BASE+'/zones',json=rotated(second.json()['version'],8.1,5.1))
    assert overlap.status_code == 422


def test_automatic_zone_editor_contract(env):
    client = env["client"]
    wrong = automatic_body(env["version"], gates=zone_body(env["version"])["gates"])
    assert client.post(BASE + "/zones", json=wrong).status_code == 422
    result = add_automatic_zone(env, x=7, y=2, height=5, rotation=15)
    url = BASE + "/zones/" + result["zone_id"]
    ann = env["registry"].map_store("hq").load_annotations("f1")
    z = ann.zone_by_id(result["zone_id"])
    assert z.automatic_gate and z.type.value == "occupancy" and z.gates == []
    assert client.post(BASE + "/zones", json=automatic_body(result["version"], x=7, y=2, height=5)).status_code == 422
    edited = client.put(url, json=automatic_body(result["version"], x=7, y=3, height=4, rotation=-20))
    assert edited.status_code == 200, edited.text
    assert client.delete(url, params={"base_version": edited.json()["version"]}).status_code == 200


def test_automatic_zone_reserves_before_entry_and_waits_until_entire_body_exits(env):
    z = add_automatic_zone(env)
    a, oa = dispatch(env, "R1", "east")
    b, ob = dispatch(env, "R2", "west")
    assert [n.released for n in oa.nodes] == [True, False, False]
    assert [n.released for n in ob.nodes] == [True, False, False]
    assert 5 < oa.nodes[0].position.x < 5.5
    arrive(env, a, 0)
    arrive(env, b, 0)
    assert latest(a).nodes[1].allowed_zone_ids == [z["zone_id"]]
    assert not latest(b).nodes[1].released
    assert leases(env, "zone")[0]["robot"] == "R1"
    env["report"]("R1", 9.2, 3, latest(a), node=1)
    assert not latest(b).nodes[1].released
    arrive(env, a, 1)
    assert latest(b).nodes[1].released and latest(a).nodes[2].released
    assert a.done_commands == 0
    assert leases(env, "zone")[0]["robot"] == "R2"


def test_automatic_zone_stays_occupied_across_internal_actions_and_jobs(env):
    z = add_automatic_zone(env)
    registry = env["registry"]
    registry.location_store("hq").create("inside", "f1", 8, 3, 0)
    job = env["jobs"].create("hq", [
        dict(type="move", target="inside"), dict(type="wait", target="inside", duration=2)], "R1")
    env["coord"].dispatch(job.job_id)
    assert [n.released for n in latest(job).nodes] == [True, False, False]
    arrive(env, job, 0)
    assert all(n.released for n in latest(job).nodes)
    assert all(n.allowed_zone_ids == [z["zone_id"]] for n in latest(job).nodes[1:])
    assert len(job.traffic["crossings"]) == 1 and job.traffic["crossings"][0]["exit"] is None
    arrive(env, job, 1)
    env["report"]("R1", 8, 3)
    assert job.status.value == "success"
    assert leases(env, "zone")[0]["job"] == job.job_id
    assert env["client"].get(BASE + "/traffic").json()["zones"][0]["status"] == "occupied"
    b, ob = dispatch(env, "R2", "west")
    assert ob.nodes[0].released
    arrive(env, b, 0)
    assert not latest(b).nodes[1].released
    leaving, order = dispatch(env, "R1", "east")
    assert order.nodes[0].released and order.nodes[0].allowed_zone_ids == [z["zone_id"]]
    assert leases(env, "zone")[0]["job"] == leaving.job_id
    arrive(env, leaving, 0)
    assert latest(b).nodes[1].released


def test_automatic_zone_unknown_peer_and_restart_before_entry(env):
    add_automatic_zone(env)
    a, _ = dispatch(env, "R1", "east")
    b, _ = dispatch(env, "R2", "west")
    arrive(env, a, 0)
    arrive(env, b, 0)
    env["coord"].stop()
    jobs = JobStore(env["tmp"])
    restored = JobCoordinator(env["fleet"], env["registry"], jobs, env["mqtt"])
    env["coord"] = restored
    restored.start()
    env["fleet"].forget("R1")
    restored.tick_traffic()
    b = jobs.get(b.job_id)
    assert not latest(b).nodes[1].released
    assert leases(env, "zone")[0]["robot"] == "R1"
    a = jobs.get(a.job_id)
    p = latest(a).nodes[1].position
    env["report"]("R1", p.x, p.y, latest(a), node=1, localization=LocalizationState.UNLOCALIZED)
    assert not latest(b).nodes[1].released
    arrive(env, a, 1)
    assert latest(b).nodes[1].released


def test_automatic_zone_detects_robot_parked_inside_before_any_order(env):
    add_automatic_zone(env)
    env["report"]("R1", 6.8, 3)
    assert env["client"].get(BASE + "/traffic").json()["zones"][0]["status"] == "free"
    env["report"]("R1", 8, 3)
    state = env["client"].get(BASE + "/traffic").json()["zones"][0]
    assert state["status"] == "occupied" and state["owner"] == "R1"
    b, _ = dispatch(env, "R2", "west")
    arrive(env, b, 0)
    assert not latest(b).nodes[1].released
    env["report"]("R1", 11, 3)
    assert latest(b).nodes[1].released


def test_automatic_zone_accepts_exact_start_outside_when_cell_center_is_inside(env):
    from fms_server.traffic import STOP_CLEARANCE, radius

    left = 6.45 + radius(env["fleet"].get("R1").state) + STOP_CLEARANCE
    add_automatic_zone(env, x=left)
    env["report"]("R1", 6.42, 3)
    job, order = dispatch(env, "R1", "east")
    assert job.traffic["crossings"][0]["wait"] is None
    assert order.nodes[0].released and order.nodes[0].allowed_zone_ids


def test_automatic_wait_stays_back_if_it_would_block_a_narrow_exit(env):
    image = Image.new("L", (80, 50), 0)
    ImageDraw.Draw(image).rectangle((0, 22, 79, 27), fill=255)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    store = env["registry"].map_store("hq")
    result = store.ingest_upload("f1", {
        "fms_map.json": json.dumps(dict(name="corridor", image="grid.png", resolution=.2,
                                        origin_x=0, origin_y=0, width_px=80, height_px=50)).encode(),
        "grid.png": buf.getvalue(),
    }, activate=True)
    env["version"] = result.version
    env["report"]("R1", 8, 5)
    env["report"]("R2", 13, 5)
    env["report"]("R3", 3, 5)
    add_automatic_zone(env)
    locations = env["registry"].location_store("hq")
    locations.create("corridor-east", "f1", 12.4, 5, 0)
    locations.create("corridor-west", "f1", 4.5, 5, 0)
    waiting, ob = dispatch(env, "R2", "corridor-west")
    assert not any(n.released for n in ob.nodes)
    assert waiting.traffic["waiting"] == "대기 node 주변 확인 대기"
    leaving, oa = dispatch(env, "R1", "corridor-east")
    assert oa.nodes[0].released
    arrive(env, leaving, 0)
    env["report"]("R1", 12.4, 5, latest(leaving), node=1)
    assert latest(waiting).nodes[0].released


def test_automatic_zone_canceled_inside_can_exit_on_a_new_order(env):
    add_automatic_zone(env)
    a, _ = dispatch(env, "R1", "east")
    b, _ = dispatch(env, "R2", "west")
    arrive(env, a, 0)
    arrive(env, b, 0)
    env["report"]("R1", 8, 3, latest(a), node=0)
    env["coord"].cancel(a.job_id)
    env["report"]("R1", 8, 3)
    assert a.status.value == "canceled" and not latest(b).nodes[1].released
    leaving, order = dispatch(env, "R1", "east")
    assert order.nodes[0].released
    arrive(env, leaving, 0)
    assert latest(b).nodes[1].released


def test_automatic_zone_waiter_yields_floor_capacity_for_the_resident_exit(env):
    add_automatic_zone(env)
    assert env["client"].put(BASE + "/traffic", json={"max_moving_robots": 1}).status_code == 200
    env["registry"].location_store("hq").create("inside", "f1", 8, 3, 0)
    entering, _ = dispatch(env, "R1", "inside")
    arrive(env, entering, 0)
    arrive(env, entering, 1)
    waiting, ob = dispatch(env, "R2", "west")
    assert not any(n.released for n in ob.nodes)
    env["report"]("R2", 13, 7, ob)
    env["report"]("R1", 8, 3)
    assert latest(waiting).nodes[0].released and leases(env, "floor")[0]["robot"] == "R2"
    arrive(env, waiting, 0)
    assert not latest(waiting).nodes[1].released
    assert not leases(env, "floor")
    leaving, oa = dispatch(env, "R1", "east")
    assert oa.nodes[0].released
    arrive(env, leaving, 0)
    assert not latest(waiting).nodes[1].released  # R1은 출구 뒤 목적지까지 이동 중이다.
    env["report"]("R1", 13, 3)
    assert latest(waiting).nodes[1].released


def test_automatic_and_explicit_gates_in_same_route(env):
    auto = add_automatic_zone(env, x=5, width=1)
    body = zone_body(auto["version"])
    body.update(x=9, width=1, gates=[dict(gate_id="east", wait=pose(8, 3), exit=pose(11, 3))])
    gated = env["client"].post(BASE + "/zones", json=body)
    assert gated.status_code == 200, gated.text
    for rid in ("R1", "R2", "R3"):
        p = env["fleet"].get(rid).state.pose
        env["report"](rid, p.x, p.y)
    job, _ = dispatch(env, "R1", "east")
    assert [(c["zone"], c.get("automatic")) for c in job.traffic["crossings"]] == [
        (auto["zone_id"], True), (gated.json()["zone_id"], None)]
    for node in (0, 1, 2, 3):
        assert latest(job).nodes[node].released
        arrive(env, job, node)
    assert latest(job).nodes[-1].released


def test_gate_zone_allows_destination_and_start_inside(env):
    """gate 존 안의 목적지(예: 통로 안 상차지점)는 방향과 상관없이 gate 의 입구 node 에서 줄을 서서 들어가고 출구 node 로 나온다."""
    z = add_zone(env)
    env["registry"].location_store("hq").create("inside", "f1", 8, 3, 0)
    job = env["jobs"].create("hq", [
        dict(type="pickup", target="inside", duration=2), dict(type="move", target="east")], "R1")
    env["coord"].dispatch(job.job_id)
    crossings = job.traffic["crossings"]
    assert len(crossings) == 1 and not crossings[0].get("automatic") and crossings[0]["zone"] == z["zone_id"]
    order = latest(job)
    wait = crossings[0]["wait"]
    assert wait is not None and (order.nodes[wait].position.x, order.nodes[wait].position.y) == (5, 3)   # gate 입구 node
    assert crossings[0]["exit"] is not None and (order.nodes[crossings[0]["exit"]].position.x,
                                                 order.nodes[crossings[0]["exit"]].position.y) == (11, 3)   # gate 출구 node
    arrive(env, job, wait)
    assert leases(env, "zone")[0]["robot"] == "R1"
    # 다른 로봇은 같은 존을 지나지 못한다.
    b, ob = dispatch(env, "R2", "west")
    arrive(env, b, 0)
    assert not latest(b).nodes[1].released
    # 존 안에서 출발하는 경로도 거절하지 않는다.
    planner = env["coord"].traffic._planner(env["registry"].map_store("hq"), "hq", "f1", env["version"],
                                            env["registry"].map_store("hq").load_annotations("f1").zones,
                                            env["fleet"].get("R1").state)
    route = planner.route(Pose(x=8, y=3, theta=0), Pose(x=13, y=3, theta=0))
    assert len(route) == 1 and route[0][1].wait is None and route[0][1].exit is not None


def test_straight_route_through_two_automatic_zones_waits_between_them(env):
    """두 노드 없는 존을 직선으로 연달아 지나면 사이 구간 가운데에서 퇴장·대기한다 (꼭짓점이 없어도)."""
    from common.map_annotations import Zone, ZoneType, rectangle_polygon
    from fms_server.traffic import ZonePlanner
    zones = [Zone(zone_id=f"z{i}", name=f"z{i}", type=ZoneType.OCCUPANCY, polygon=rectangle_polygon(x, 0, 1, 10))
             for i, x in enumerate((5, 10))]
    store = env["registry"].map_store("hq")
    planner = ZonePlanner(store.load_map_model("f1"), zones, env["fleet"].get("R1").state)
    route = planner.route(Pose(x=3, y=3, theta=0), Pose(x=13, y=3, theta=0))
    assert [z.zone_id for z, _ in route] == ["z0", "z1"]
    first, second = route[0][1], route[1][1]
    assert 6 < first.exit.x < 10 and 6 < second.wait.x < 10   # 두 존 사이에서 서고 다시 허가를 받는다
    assert first.wait.x < 5 and second.exit.x > 11


def test_expected_wait_penalty_can_route_around_busy_zone(env):
    """예상 대기 비용은 허가 규칙을 바꾸지 않고 A* 통로 선택만 우회시킨다."""
    from common.map_annotations import Zone, ZoneType, rectangle_polygon
    from fms_server.traffic import ZonePlanner

    zone = Zone(zone_id="busy", name="붐비는 주 통로", type=ZoneType.OCCUPANCY,
                polygon=rectangle_polygon(7, 3, 2, 4))
    store = env["registry"].map_store("hq")
    planner = ZonePlanner(store.load_map_model("f1"), [zone], env["fleet"].get("R1").state)
    start, goal = Pose(x=2, y=5, theta=0), Pose(x=14, y=5, theta=0)

    assert [item[0].zone_id for item in planner.route(start, goal)] == ["busy"]
    assert planner.route(start, goal, {"busy": 30.0}) == []


def test_wrong_way_oneway_zone_is_routed_around(env):
    """일방통행(gate 하나) 존을 반대 방향으로 지나는 최단 경로면 오류 대신 돌아간다 (cleanroom2 일방통행 문)."""
    from common.map_annotations import TrafficGate, Zone, ZoneType, rectangle_polygon
    from fms_server.traffic import TrafficError, ZonePlanner
    westbound = TrafficGate(gate_id="W", wait=Pose(x=10, y=5, theta=3.14159), exit=Pose(x=6, y=5, theta=3.14159))
    zone = Zone(zone_id="oneway", name="서행 전용", type=ZoneType.OCCUPANCY,
                polygon=rectangle_polygon(7, 3, 2, 4), gates=[westbound])
    store = env["registry"].map_store("hq")
    planner = ZonePlanner(store.load_map_model("f1"), [zone], env["fleet"].get("R1").state)
    west = planner.route(Pose(x=14, y=5, theta=3.14159), Pose(x=2, y=5, theta=3.14159))
    assert [z.zone_id for z, _ in west] == ["oneway"]                 # 허용 방향은 그대로 지난다
    assert planner.route(Pose(x=2, y=5, theta=0), Pose(x=14, y=5, theta=0)) == []   # 반대 방향은 존을 피해 돈다
    walled = Zone(zone_id="wall", name="막힌", type=ZoneType.OCCUPANCY,
                  polygon=rectangle_polygon(7, 0, 2, 10), gates=[westbound])  # 맵 높이 전체: 돌아갈 길이 없다
    planner2 = ZonePlanner(store.load_map_model("f1"), [walled], env["fleet"].get("R1").state)
    with pytest.raises(TrafficError):
        planner2.route(Pose(x=2, y=5, theta=0), Pose(x=14, y=5, theta=0))


def test_finished_job_zone_lease_released_when_robot_gets_new_order(env):
    # 작업이 끝나자마자 다음 오더를 받은 로봇은 멈춘 상태가 관측되지 않는다. 끝난 작업의 존 허가가 남으면 안 된다.
    add_zone(env)
    a, oa = dispatch(env, 'R1', 'east')
    env['report']('R1', 5, 3, oa, node=0)
    env['report']('R1', 8, 3, latest(a), node=0)
    assert len(leases(env, 'zone')) == 1
    a.status = JobStatus.SUCCESS
    env['jobs'].save(a)
    ob = latest(a).model_copy(update={'order_id': 'next-order'})   # 다음 작업의 오더
    env['report']('R1', 8, 3, ob, node=0)
    assert len(leases(env, 'zone')) == 1          # 아직 존 안이다
    env['report']('R1', 11, 3, ob, node=0)
    env['coord'].tick_traffic()
    assert [l['job'] for l in leases(env, 'zone')] != [a.job_id]


def test_gate_zone_enters_and_leaves_through_fixed_nodes_regardless_of_direction(env):
    """gate 존 안 목적지는 방향과 상관없이 입구(wait) node 에서 차례를 기다린 뒤 들어가고, 나올 때는 출구(exit) node 를 거친다."""
    from common.map_annotations import TrafficGate, Zone, ZoneType, rectangle_polygon
    from fms_server.traffic import ZonePlanner
    # 입구 node(6, 7)·출구 node(6, 8.5) 는 같은 쪽(존 서남쪽 밖)에 있다: 막다른 칸처럼 들어간 쪽으로 나온다.
    gate = TrafficGate(gate_id="g1", wait=Pose(x=6, y=7, theta=0), exit=Pose(x=6, y=8.5, theta=0))
    zone = Zone(zone_id="bay", name="하차칸", type=ZoneType.OCCUPANCY, polygon=rectangle_polygon(8, 3, 3, 2), gates=[gate])
    planner = ZonePlanner(env["registry"].map_store("hq").load_map_model("f1"), [zone], env["fleet"].get("R1").state)
    entering = planner.route(Pose(x=2, y=8, theta=0), Pose(x=9.5, y=4, theta=0))
    assert [z.zone_id for z, _ in entering] == ["bay"]
    assert (entering[0][1].wait.x, entering[0][1].wait.y) == (6, 7) and entering[0][1].exit is None
    leaving = planner.route(Pose(x=9.5, y=4, theta=0), Pose(x=14, y=8, theta=0))
    assert [z.zone_id for z, _ in leaving] == ["bay"]
    assert leaving[0][1].wait is None and (leaving[0][1].exit.x, leaving[0][1].exit.y) == (6, 8.5)
