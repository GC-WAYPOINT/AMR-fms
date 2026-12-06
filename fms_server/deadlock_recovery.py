"""FR-S-09: 취소·정지 확인 뒤 회피하고 같은 작업의 남은 명령을 다시 보낸다.

회피 중 맵의 신규 배정·허가를 보류한다. 다른 로봇의 정지를 확인하고 기존 사용권과
차체를 피하는 경로만 발행한다. 불확실한 통신·재시작은 사용권을 유지한 채 대기한다.
"""
import math
import time

from common.schemas import ActionStatus, InstantActionType, Order, OrderNode, Pose, RobotState
from fms_server.mqtt_client import send_instant
from fms_server.reservation_strategy import geometry_distance


class DeadlockRecovery:
    def __init__(self, coordinator):
        self.c=coordinator
        self._reported=set()

    def contexts(self):
        return [(j,j.traffic['deadlock_recovery']) for j in self.c._store.list()
                if j.traffic.get('deadlock_recovery')]

    def blocks(self, site_id, map_id):
        return any(j.site_id==site_id and ctx['map_id']==map_id for j,ctx in self.contexts())

    def blocked_job(self,job):
        return self.blocks(job.site_id,job.traffic.get('map_id'))

    def command_hold(self,robot_id,action):
        pending=[(j,j.traffic['deadlock_resume']) for j in self.c._store.list() if j.traffic.get('deadlock_resume')]
        for job,ctx in self.contexts()+pending:
            if action=='PAUSE' and robot_id in ctx['peers']:
                ctx['manual_holds']=list(set(ctx.get('manual_holds',[]))|{robot_id})
                self.c._store.save(job)
            if action=='RESUME' and robot_id in ctx['peers']:
                return '교착 회피 중 다른 로봇의 정지를 유지합니다. 회피 종료 후 재개하세요.'
        return None

    def _record(self,job):
        r=self.c._fleet.get(job.robot_id)
        if not self.c.traffic.fresh(r):return None
        a=self.c._registry.assignment_for(job.robot_id)
        if a is None or a.site_id!=job.site_id:return None
        m=self.c._registry.map_store(job.site_id)
        if r.state.map_id!=m.map_uid(a.map_id) or r.state.map_version!=m.active_version(a.map_id):return None
        return r

    def _clear_old(self,job,state):
        from fms_server.traffic import intersects,radius,STATION_CLEAR_M
        t=self.c.traffic
        leases=[(k,v) for k,v in t.data['leases'].items() if v['job']==job.job_id]
        if any(v['kind']=='zone' and intersects(v['bounds'],state.pose,radius(state)) for _,v in leases):
            return False
        plans=[p for p in t.reservations.table.plans() if p.job_id==job.job_id]
        if any(geometry_distance(p.slots[i].geometry,((state.pose.x,state.pose.y),))<=p.robot_radius+.1
               for p in plans for i in p.held_indices):return False
        station_keys=[key for key,lease in t.station_leases.items() if lease['job']==job.job_id]
        for key in station_keys:
            loc=self.c._registry.location_store(job.site_id).get(t.station_leases[key]['location'])
            if math.hypot(state.pose.x-loc.x,state.pose.y-loc.y)<=STATION_CLEAR_M+radius(state):return False
        for p in plans:t.reservations.table.release_all(p.order_id)
        remaining=t.reservations.table.rebase_waiting(job.site_id,job.traffic['map_id'],state.map_version,now=time.time())
        t.reservations._save_retimed(remaining)
        for k,v in leases:
            t._event('traffic.release',v,k,reason='교착 회피 후 실제 이탈·정지 확인')
            del t.data['leases'][k]
        for key in station_keys:t._release_station(key,'deadlock_escape')
        t.save()
        return True

    def route(self,job,state):
        from fms_server.traffic import ZonePlanner, radius, intersects, bounds
        from fms_server.roadmaps import RoadmapStore,RoadmapNotFound
        from fms_server.roadmap_jobs import _waypoint_indices
        traffic=self.c.traffic; mid=job.traffic['map_id']
        store=self.c._registry.map_store(job.site_id);model=store.load_map_model(mid,state.map_version)
        zones=store.load_annotations(mid,state.map_version).zones
        planner=ZonePlanner(model,[],state)
        ownzones={v.get('zone') for v in traffic.data['leases'].values() if v['job']==job.job_id and v['kind']=='zone'}
        for z in zones:
            if z.type.value=='occupancy' and z.zone_id not in ownzones:
                planner.free &= ~planner._zone_cells(z,planner.margin+.12)
        peers=[]
        for r in traffic._peers(job):
            if r is None or not traffic.fresh(r) or r.state.map_version!=state.map_version:return None
            peers.append(r.state)
        planner.set_obstacles([(s.pose.x,s.pose.y,2*(radius(s)+radius(state)),2*(radius(s)+radius(state))) for s in peers]
                              +traffic.obstacles.rects(job.site_id,mid))
        candidates=[]
        for loc in self.c._registry.location_store(job.site_id).list():
            if loc.map_id==mid and loc.type=='parking':candidates.append(loc.pose)
        try:
            graph=RoadmapStore(self.c._registry._sites_root.parent,app_db=traffic.app_db).load(mid,state.map_version)
            candidates.extend(Pose(x=n.x,y=n.y,theta=state.pose.theta) for n in graph.nodes
                              if n.node_type in ('JUNCTION','PARKING','ENTRY'))
        except RoadmapNotFound:pass
        # 막다른 통로에서는 이미 지나온 오더 노드 쪽으로 되돌아간다.
        candidates.extend(Pose(**n['position']) for n in reversed(job.order_snapshot['nodes'])
                          if n['sequence_id']<state.last_node_sequence_id)
        ownplans=[p for p in traffic.reservations.table.plans() if p.job_id==job.job_id]
        otherplans=[p for p in traffic.reservations.table.plans() if p.job_id!=job.job_id
                    and p.site_id==job.site_id and p.map_id==mid]
        for goal in sorted(candidates,key=lambda p:math.hypot(p.x-state.pose.x,p.y-state.pose.y)):
            if math.hypot(goal.x-state.pose.x,goal.y-state.pose.y)<1:continue
            if any(z.type.value=='occupancy' and intersects(bounds(z),goal,radius(state)) for z in zones):continue
            if any(geometry_distance(p.slots[i].geometry,((goal.x,goal.y),))<=p.robot_radius+.1 for p in ownplans for i in p.held_indices):continue
            # 회피 후 머무를 위치가 상대의 다음 경로 위면 같은 교착이 되풀이된다.
            if any(geometry_distance(s.geometry,((goal.x,goal.y),))<=radius(state)+p.robot_radius+.12
                   for p in otherplans for i,s in enumerate(p.slots) if i not in p.cleared_slots):continue
            try:points=planner.path(state.pose,goal)
            except ValueError:continue
            segments=list(zip(points,points[1:]))
            if any(geometry_distance(segment,p.slots[i].geometry)<=radius(state)+p.robot_radius
                   for segment in segments for p in otherplans for i in p.held_indices):continue
            poses=[Pose(x=x,y=y,theta=state.pose.theta) for x,y in points]
            keep=_waypoint_indices(poses,model,planner.walkable())
            return {'points':[poses[i].model_dump() for i in keep[1:]],'zones':sorted(ownzones)}
        return None

    def tick(self,analysis,now,*,zone_recovery=True):
        from fms_server.task import JobStatus,JobError
        c=self.c
        if not getattr(c._mqtt,'connected',True):return
        for job in c._store.list():
            if job.traffic.get('deadlock_resume'):
                self._resume_peers(job,job.traffic['deadlock_resume'])
        for job in c._store.list():
            monitor=job.traffic.get('deadlock_monitor')
            if not monitor or monitor.get('done'):continue
            in_cycle=any(set(d['robots']) & set(monitor['robots']) for d in analysis['deadlocks'])
            moved=False
            for rid,pose in monitor.get('peer_positions',{}).items():
                r=c._fleet.get(rid)
                if c.traffic.fresh(r) and r.state.map_id==monitor['uid']:
                    moved |= math.hypot(r.state.pose.x-pose[0],r.state.pose.y-pose[1])>.3
            if not in_cycle and moved:
                monitor['done']=True;c._store.save(job)
                c._event('DEADLOCK_RESOLVED',job,robots=monitor['robots'],seconds=time.time()-monitor['at'])
            elif now-monitor['at']>=30 and not monitor.get('timeout'):
                monitor['timeout']=True;c._store.save(job)
                c._event('DEADLOCK_TIMEOUT',job,'error',robots=monitor['robots'],seconds=time.time()-monitor['at'])
        for cycle in analysis['deadlocks']:
            key=tuple(sorted(cycle['robots']))
            if key not in self._reported:
                self._reported.add(key)
                c._event('DEADLOCK_DETECTED',severity='error',site_id=cycle.get('site_id'),robots=list(key))
            if now-cycle.get('since',now)>=30 and ('timeout',key) not in self._reported:
                self._reported.add(('timeout',key))
                c._event('DEADLOCK_TIMEOUT',severity='error',site_id=cycle.get('site_id'),robots=list(key))
                alerts=getattr(c,'safety_alerts',None)
                if alerts is not None:
                    alerts.open('deadlock_timeout','deadlock-timeout:'+'+'.join(key),
                                '교착을 30초 안에 해소하지 못했습니다. 현장을 확인하세요.',
                                site_id=cycle.get('site_id'),severity='error',robots=list(key))
        live={tuple(sorted(d['robots'])) for d in analysis['deadlocks']}
        live.update(tuple(sorted(ctx['robots'])) for _,ctx in self.contexts())
        self._reported={key for key in self._reported if (key[1] if key and key[0]=='timeout' else key) in live}
        for job,ctx in self.contexts():
            if now-ctx['at']>=30 and not ctx.get('timeout'):
                ctx['timeout']=True;c._store.save(job)
                c._event('DEADLOCK_TIMEOUT',job,'error',robots=ctx['robots'],seconds=now-ctx['at'])
            if job.status.terminal:
                self._resume_peers(job,ctx);job.traffic.pop('deadlock_recovery',None);c._store.save(job)
            elif ctx['phase']=='resume':
                job.traffic={};job.status=JobStatus.PENDING
                try:c.dispatch(job.job_id,job.robot_id)
                except JobError:
                    job.traffic['deadlock_recovery']=ctx;c._store.save(job);continue
                self._resume_peers(job,ctx)
                job.traffic['deadlock_monitor']=ctx;c._store.save(job)
        for cycle in analysis['deadlocks']:
            jobs=[j for j in c._store.list() if j.robot_id in cycle['robots'] and not j.status.terminal]
            if not jobs or any(j.plan or not j.order_snapshot or j.traffic.get('deadlock_recovery') for j in jobs):continue
            # 일반 ZONE은 main의 회피 노드를 사용한다. 예약·로드맵 회피와 동시에 오더를 발행하지 않는다.
            if not zone_recovery and not any(j.traffic.get('reservation') or j.traffic.get('roadmap') for j in jobs):continue
            records={j.job_id:self._record(j) for j in jobs}
            if any(r is None for r in records.values()):continue
            def rank(j):
                s=records[j.job_id].state
                remaining=sum(math.dist((s.pose.x,s.pose.y),(n['position']['x'],n['position']['y']))
                              for n in j.order_snapshot['nodes'] if n['sequence_id']>s.last_node_sequence_id)
                return j.priority,-remaining,j.robot_id
            job=min(jobs,key=rank);s=records[job.job_id].state
            if self.blocks(job.site_id,job.traffic['map_id']) or s.paused or abs(s.velocity)>.01:continue
            if (s.order_id!=job.order_id or s.state!=RobotState.BUSY
                    or any(a.status==ActionStatus.RUNNING for a in s.action_states)):continue
            route=self.route(job,s)
            if route is None:continue
            peers=[]
            for r in c.traffic._peers(job):
                if r is None or not c.traffic.fresh(r):break
                if r.state.state==RobotState.BUSY and not r.state.paused:peers.append(r.robot_id)
            else:
                ctx={'phase':'cancel','at':now,'map_id':job.traffic['map_id'],'version':s.map_version,
                     'uid':s.map_id,'robots':cycle['robots'],'peers':peers,'route':route,
                     'resume_from':job.done_commands,'old_order':job.order_id}
                ctx['peer_positions']={r.robot_id:[r.state.pose.x,r.state.pose.y] for r in c.traffic._peers(job)
                                       if r is not None and r.robot_id in cycle['robots']}
                job.traffic['deadlock_recovery']=ctx;c._store.save(job)
                for rid in peers:send_instant(c._mqtt,rid,InstantActionType.PAUSE)
                send_instant(c._mqtt,job.robot_id,InstantActionType.CANCEL_ORDER)
                c._event('DETOUR_ISSUED',job,'warning',robots=cycle['robots'],target=route['points'][-1])

    def _resume_peers(self,job,ctx):
        c=self.c
        site=c._registry.get_site(job.site_id)
        if site.paused_for(ctx['map_id']):
            job.traffic['deadlock_resume']=ctx;c._store.save(job);return
        pending=[]
        for rid in ctx['peers']:
            if rid in ctx.get('manual_holds',[]):continue
            r=c._fleet.get(rid)
            if not c.traffic.fresh(r):pending.append(rid);continue
            if (c.traffic.fresh(r) and r.state.paused and r.state.pause_source
                    and r.state.pause_source.value=='FMS'):
                pending.append(rid)
                if time.time()-ctx.get('resume_sent',{}).get(rid,0)>=2:
                    send_instant(c._mqtt,rid,InstantActionType.RESUME)
                    ctx.setdefault('resume_sent',{})[rid]=time.time()
        if pending:
            job.traffic['deadlock_resume']={**ctx,'peers':pending}
        else:
            job.traffic.pop('deadlock_resume',None)
        c._store.save(job)

    def on_state(self,job,state):
        from fms_server.task import JobStatus
        ctx=job.traffic.get('deadlock_recovery')
        if not ctx or job.status==JobStatus.CANCELING:return False
        if state.state in (RobotState.ERROR,RobotState.EMERGENCY):
            if not ctx.get('error_hold'):
                ctx['error_hold']=True;self.c._store.save(job)
                self.c._event('traffic.deadlock_recovery_hold',job,'error',reason='회피 중 로봇 오류·비상정지')
            return True
        if (self._record(job) is None or state.timestamp<=ctx['at'] or state.map_id!=ctx['uid']
                or state.map_version!=ctx['version'] or state.paused):return True
        c=self.c
        if ctx['phase']=='cancel' and state.order_id is None and state.state==RobotState.IDLE and abs(state.velocity)<.01:
            for rid in ctx['peers']:
                r=c._fleet.get(rid)
                if (not c.traffic.fresh(r) or not r.state.paused or abs(r.state.velocity)>=.01
                        or r.state.timestamp<=ctx['at'] or r.state.map_id!=ctx['uid']
                        or r.state.map_version!=ctx['version']):return True
            route=self.route(job,state)
            if not route:return True
            oid=ctx['old_order']+'-escape'
            order=Order(header_id=0,timestamp=time.time(),robot_id=job.robot_id,order_id=oid,
                order_update_id=1,task_id=job.job_id,nodes=[OrderNode(node_id=f'{oid}-{i}',sequence_id=i,
                    released=True,position=Pose(**p),allowed_zone_ids=route['zones']) for i,p in enumerate(route['points'])])
            ctx.update(phase='escape',escape_order=oid,sent_at=time.time(),target=route['points'][-1],ack=False)
            c._store.save(job);c._mqtt.publish_order(order)
        elif ctx['phase']=='escape':
            if state.order_id==ctx['escape_order']:
                if not ctx['ack']:ctx['ack']=True;c._store.save(job)
            elif (ctx['ack'] and state.order_id is None and state.state==RobotState.IDLE and abs(state.velocity)<.01
                  and state.timestamp>ctx['sent_at'] and math.hypot(state.pose.x-ctx['target']['x'],state.pose.y-ctx['target']['y'])<.3
                  and self._clear_old(job,state)):
                ctx['phase']='resume';job.resume_from=ctx['resume_from'];job.reroutes+=1;c._store.save(job)
        return True
