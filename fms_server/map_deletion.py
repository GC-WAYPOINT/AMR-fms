"""#3: 삭제 영향 확인·격리 보관·연관 데이터 정리. 호출자는 coordinator 락을 보유한다."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import shutil
import time
from pathlib import Path
from uuid import uuid4

from fms_server.elevators import ElevatorStore
from fms_server.locations import _LOCATIONS_LOCK
from fms_server.mapkit.store import _EDIT_LOCK
from fms_server.task import JobStatus

log=logging.getLogger('fms.map-deletion')
RETENTION_SECONDS=7*86400


class MapDeleteConflict(Exception):
    def __init__(self,detail):
        self.detail=detail


def _map_refs(value):
    if isinstance(value,dict):
        for k,v in value.items():
            if k in ('map_id','from_map','to_map') and isinstance(v,str):yield v
            else:yield from _map_refs(v)
    elif isinstance(value,list):
        for v in value:yield from _map_refs(v)


def preset_state(preset,registry,site_id):
    names={loc.name for loc in registry.location_store(site_id).list()}
    missing=sorted({c['target'] for c in preset.get('commands',[]) if isinstance(c.get('target'),str)
                    and c['target'] not in names})
    return {**preset,'status':'broken' if missing else 'ok','missing_locations':missing}


def _job_uses(job,map_id,names,registry):
    refs=set(_map_refs(job.resolved_steps))|set(_map_refs(job.plan))|set(_map_refs(job.traffic))
    if map_id in refs or any(getattr(c,'target',None) in names for c in job.commands):return True
    # 좌표만 지정한 작업은 배정 로봇의 맵을 사용한다.
    assignment=registry.assignment_for(job.robot_id) if job.robot_id else None
    return bool(not refs and assignment and assignment.map_id==map_id)


def preview(state,site_id,map_id):
    registry=state.sites;maps=registry.map_store(site_id);summary=maps.get_map(map_id)
    locations=[loc for loc in registry.location_store(site_id).list() if loc.map_id==map_id]
    names={loc.name for loc in locations};blockers=[]
    robots=sorted(r.robot_id for r in registry.get_site(site_id).robots.values() if r.map_id==map_id)
    if robots:blockers.append({'kind':'robots','message':'맵에 등록된 로봇을 먼저 해제하거나 옮기세요.','items':robots})
    affected=[j for j in state.jobs.list(site_id) if not j.status.terminal and _job_uses(j,map_id,names,registry)]
    active=[j.job_id for j in affected if j.status.value in ('assigned','working','canceling')]
    if active:blockers.append({'kind':'jobs','message':'진행 중 작업이 이 맵을 참조합니다.','items':sorted(active)})
    root=registry._sites_root.parent
    elevators=[e.elevator_id for e in ElevatorStore(root,registry).list(site_id) if any(s.map_id==map_id for s in e.stops)]
    if elevators:blockers.append({'kind':'elevators','message':'승강기 층 연결을 먼저 해제하세요.','items':sorted(elevators)})
    zones=maps.load_annotations(map_id,summary.active_version).zones if summary.active_version else []
    doors=[z.zone_id for z in zones if getattr(z,'door',None)]
    if doors:blockers.append({'kind':'doors','message':'자동문 설정을 먼저 해제하세요.','items':sorted(doors)})
    traffic=state.job_coordinator.traffic;key=traffic.key(site_id,map_id)
    if (any(v.get('map')==key for v in traffic.data['leases'].values())
            or any(p.site_id==site_id and p.map_id==map_id for p in traffic.reservations.table.plans())
            or any(v.get('site_id')==site_id and v.get('location') in names for v in traffic.station_leases.values())):
        blockers.append({'kind':'traffic','message':'해제되지 않은 교통 사용권이 있습니다.','items':[]})
    # 재고·미션 담당 데이터는 삭제하지 않는다. 살아 있는 참조가 있으면 작업자가 먼저 정리한다.
    db=state.db
    missions=db.query("SELECT mission_id FROM mission WHERE site_id=? AND map_id=? AND status IN ('PENDING','IN_PROGRESS','ON_HOLD')",(site_id,map_id))
    if missions:blockers.append({'kind':'missions','message':'미완료 미션이 맵을 사용 중입니다.','items':[r[0] for r in missions]})
    for table,column in [('container','location_id'),('slot_lock','location_id')]:
        rows=db.query(f'SELECT {column} FROM {table} WHERE site_id=?',(site_id,))
        refs=sorted({r[0] for r in rows if r[0] in names})
        if refs:blockers.append({'kind':table,'message':'재고 또는 슬롯 잠금을 먼저 정리하세요.','items':refs})
    presets=[p for p in state.presets.list(site_id) if any(c.get('target') in names for c in p.get('commands',[]))]
    result={'site_id':site_id,'map_id':map_id,'name':summary.name,'active_version':summary.active_version,
        'versions':sorted(v.version for v in summary.versions),'locations':sorted(names),
        'pickup_stations':sorted(z.zone_id for z in zones if z.type.value=='pickup'),
        'zones':sorted(z.zone_id for z in zones),
        'presets':[{'preset_id':p['preset_id'],'name':p['name']} for p in presets],
        'cancel_jobs':sorted(j.job_id for j in affected if j.status.value in ('pending','blocked','planned')),
        'blockers':blockers,'can_delete':not blockers}
    result['counts']={k:len(result[k]) for k in ('versions','locations','pickup_stations','zones','presets','cancel_jobs')}
    result['preview_token']=hashlib.sha256(json.dumps(result,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return result


def _write(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    temporary.replace(path)


def delete(state,site_id,map_id,name,preview_token,actor):
    registry=state.sites;locations=registry.location_store(site_id);coord=state.job_coordinator
    jobs=state.jobs;traffic=coord.traffic;db=state.db
    with _EDIT_LOCK, _LOCATIONS_LOCK, state.presets._lock, jobs._lock:
        info=preview(state,site_id,map_id)
        if info['blockers']:raise MapDeleteConflict(info)
        if name!=info['name'] or preview_token!=info['preview_token']:
            raise MapDeleteConflict({'message':'삭제 대상 이름 또는 미리보기 내용이 바뀌었습니다. 다시 확인하세요.','preview':info})
        source=registry.map_store(site_id)._map_dir(map_id)
        if source.is_symlink() or source.resolve().parent!=registry.map_store(site_id).root.resolve():
            raise MapDeleteConflict({'message':'맵 저장 경로가 올바르지 않습니다.'})
        root=registry._sites_root.parent;trash=root/'trash';trash.mkdir(exist_ok=True)
        entry=trash/f'{int(time.time()*1e6)}-{uuid4().hex}'
        entry.mkdir()
        paths=[locations._path,jobs._jobs_path(site_id),traffic.path]
        backups={p:p.read_bytes() if p.is_file() else None for p in paths}
        old_jobs={j.job_id:copy.deepcopy(j) for j in jobs.list(site_id)}
        old_traffic=copy.deepcopy(traffic.data)
        graphs={t:[dict(r) for r in db.query(f'SELECT * FROM {t} WHERE map_id=?',(map_id,))]
                for t in ('roadmap_node','roadmap_edge','roadmap_metadata')}
        shared_graph=any(s.site_id!=site_id and (registry.map_store(s.site_id).root/map_id).is_dir()
                         for s in registry.list_sites())
        _write(entry/'related.json',{'preview':info,'locations':{k:v.to_dict() for k,v in locations._load().items() if k in info['locations']},
            'jobs':{k:v.to_dict() for k,v in old_jobs.items() if k in info['cancel_jobs']},'graphs':graphs,
            'traffic':{k:old_traffic.get(k,{}).get(traffic.key(site_id,map_id)) for k in ('limits','options')}})
        moved=False;cancelled=[]
        try:
            shutil.move(str(source),str(entry/'map'));moved=True
            locations._save({k:v for k,v in locations._load().items() if v.map_id!=map_id})
            for job_id in info['cancel_jobs']:
                job=jobs.get(job_id);job.status=JobStatus.CANCELED;job.planned_robot=None;job.error='맵 삭제';job.touch()
                cancelled.append(job)
            if cancelled:jobs._persist_site(site_id)
            key=traffic.key(site_id,map_id)
            for k in ('limits','options'):traffic.data.get(k,{}).pop(key,None)
            traffic.save()
            # 모든 파일 쓰기를 먼저 끝내고 DB를 마지막에 commit한다. 트랜잭션 안에서 코디네이터는 부르지 않는다.
            with db.transaction() as connection:
                if not shared_graph:
                    for table in ('roadmap_edge','roadmap_node','roadmap_metadata'):
                        connection.execute(f'DELETE FROM {table} WHERE map_id=?',(map_id,))
                _write(entry/'deletion.json',{'site_id':site_id,'map_id':map_id,'deleted_at':time.time(),'complete':True})
        except Exception:
            with db.lock:db._db.rollback()
            jobs._jobs.update(old_jobs);traffic.data=old_traffic
            for path,contents in backups.items():
                if contents is None:path.unlink(missing_ok=True)
                else:
                    temp=path.with_suffix('.rollback.tmp');temp.write_bytes(contents);temp.replace(path)
            if moved:shutil.move(str(entry/'map'),str(source))
            (entry/'deletion.json').unlink(missing_ok=True)
            raise
        # commit 후에 기존 cancel과 같은 의존 작업·미션 종료 알림을 처리한다.
        for job in cancelled:
            coord._event('job.cancel_requested',job,actor=actor,reason='맵 삭제')
            coord._event('job.canceled',job,actor=actor,reason='맵 삭제')
            coord._resolve_dependents(job);coord._notify_finished(job)
        traffic._roadmap_ready_cache.pop((site_id,map_id),None)
        return {**info,'deleted':map_id,'trash_entry':entry.name}


class MapTrash:
    def __init__(self,data_root,*,clock=time.time):
        self.root=Path(data_root)/'trash';self.clock=clock;self.last_cleanup=None

    def tick(self):
        now=self.clock()
        if self.last_cleanup is not None and now-self.last_cleanup<3600:return
        self.last_cleanup=now
        if not self.root.is_dir():return
        for entry in self.root.iterdir():
            # 계산한 절대 경로가 지정된 trash 바로 아래인지 확인하고 symlink는 따라가지 않는다.
            if entry.is_symlink() or not entry.is_dir() or entry.resolve().parent!=self.root.resolve():continue
            marker=entry/'deletion.json'
            try:
                meta=json.loads(marker.read_text(encoding='utf-8'))
                if meta.get('complete') is True and 0<=meta['deleted_at']<=now-RETENTION_SECONDS:
                    shutil.rmtree(entry)
            except (OSError,ValueError,KeyError,TypeError):log.warning('trash 정리 생략: %s',entry,exc_info=True)
