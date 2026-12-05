import time
from types import SimpleNamespace

from fms_server.overlaps import OverlapMonitor
from fms_server.events import EventLog
from fms_server.fleet import Fleet
from fms_server.tests.factories import make_state


def test_overlap_episode_map_and_stale_filter(tmp_path):
    fleet=Fleet()
    assignments={r:SimpleNamespace(site_id='s',map_id='m') for r in ('A','B','C')}
    store=SimpleNamespace(map_uid=lambda m:'uid',active_version=lambda m:'v')
    registry=SimpleNamespace(assignment_for=assignments.get,map_store=lambda s:store)
    events=EventLog(tmp_path)
    monitor=OverlapMonitor(fleet,registry,events)
    def report(r,x,**values):
        fleet.apply_state(make_state(r,x=x,y=0,map_id='uid',map_version='v').model_copy(update=values))
    try:
        report('A',0);report('B',.1);report('C',0,map_id='other')
        monitor.tick();monitor.tick()
        rows=events.query(kind='OVERLAP')
        assert len(rows)==1 and rows[0]['data']['robots']==['A','B']
        report('B',5);monitor.tick();report('B',.1);monitor.tick()
        assert len(events.query(kind='OVERLAP'))==2
        fleet._robots['B'].last_state_at=time.time()-10
        monitor.tick()
        assert not monitor._active
        report('B',.1,map_version='old');monitor.tick()
        assert not monitor._active
    finally:events.stop()


def test_allocator_fast_tick_keeps_slow_cadence():
    from fms_server.allocator import JobAllocator
    calls=[]
    coord=SimpleNamespace(allocate_pending=lambda:calls.append(('allocate',time.monotonic())),
                          tick_safety=lambda:None)
    worker=JobAllocator(coord,fast_ticks=[('test',lambda:calls.append(('fast',time.monotonic())))])
    worker.start()
    try:time.sleep(1.3)
    finally:worker.stop()
    assert len([c for c in calls if c[0]=='allocate'])==1
    fast=[c[1] for c in calls if c[0]=='fast']
    assert len(fast)>=4 and all(b-a>=.19 for a,b in zip(fast,fast[1:]))
