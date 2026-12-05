"""FR-S-24: 목적지 접근 상한과 대기 위치의 통행권 경계를 기존 교통 제어에 결합한다."""
import math
from common.schemas import OrderNode


def configured(registry, job):
    store = registry.location_store(job.site_id)
    result = {}
    for i,command in enumerate(job.commands):
        if i < job.resume_from or not command.target:
            continue
        loc = store.get(command.target)
        if loc.waiting_location:
            result[i]=(loc,store.get(loc.waiting_location))
    return result


def check_dispatch(coordinator,job):
    from fms_server.task import JobError
    for loc,_ in configured(coordinator._registry,job).values():
        count = sum(any(c.target==loc.name for c in other.commands[other.resume_from:])
                    for other in coordinator._store.list(job.site_id)
                    if other.job_id!=job.job_id and other.status.value in ('assigned','working','canceling'))
        if count >= loc.max_approaching:
            raise JobError(f'목적지 {loc.name} 동시 접근 상한 {loc.max_approaching}대 대기')


def insert_waits(registry,job,order):
    configs=configured(registry,job)
    nodes,sources,access=[],{},[]
    for n in order.nodes:
        original=n.sequence_id
        config=configs.get(original+job.resume_from)
        if config:
            loc,wait=config
            wait_id=f'{n.node_id}-location-wait'
            nodes.append(OrderNode(node_id=wait_id,sequence_id=len(nodes),released=True,position=wait.pose))
            access.append({'name':loc.name,'wait':wait_id,'target':n.node_id,
                           'pose':loc.pose.model_dump()})
        sources[len(nodes)]=original
        nodes.append(n.model_copy(update={'sequence_id':len(nodes)},deep=True))
    return order.model_copy(update={'nodes':nodes}),sources,access


def limit(traffic,job,order,state,through):
    from fms_server.traffic import radius
    by_id={n.node_id:n for n in order.nodes}
    issued=traffic.reservations.prefix(order)
    for access in job.traffic.get('location_access',[]):
        target=by_id[access['target']]
        if target.sequence_id <= issued:
            continue  # 이미 발행한 허가는 축소하지 않는다.
        blocker=None
        p=access['pose']
        for r in traffic._peers(job):
            if r is None:
                blocker='위치 불명';break
            if math.hypot(r.state.pose.x-p['x'],r.state.pose.y-p['y']) < radius(state)+radius(r.state)+.12:
                blocker=r.robot_id;break
        for other in traffic.jobs.list(job.site_id):
            if other.job_id==job.job_id or other.status.terminal or not other.order_snapshot:
                continue
            if other.traffic.get('map') != job.traffic['map']:
                continue
            for a in other.traffic.get('location_access',[]):
                if a['name']==access['name'] and any(n['node_id']==a['target'] and n['released'] for n in other.order_snapshot['nodes']):
                    blocker=other.robot_id
        if blocker:
            through=min(through,by_id[access['wait']].sequence_id)
            job.traffic['blocked_by']=blocker
            traffic.set_waiting(job,f"목적지 {access['name']} 대기 지점에서 대기",phase='at_wait')
    return max(issued,through)
