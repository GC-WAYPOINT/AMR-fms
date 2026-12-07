"""배정 루프(JobAllocator) 시험: 한 단계의 예외가 같은 주기의 나머지 단계를 막지 않는다."""
import threading

from fms_server.allocator import JobAllocator


class _Coord:
    def __init__(self, fail_allocate=False, fail_safety=False):
        self.calls = []
        self.fail_allocate = fail_allocate
        self.fail_safety = fail_safety

    def allocate_pending(self):
        self.calls.append('allocate')
        if self.fail_allocate:
            raise RuntimeError('배정 실패')

    def tick_safety(self):
        self.calls.append('safety')
        if self.fail_safety:
            raise RuntimeError('안전 검사 실패')


class _OneShot:
    """wait() 가 처음엔 False(주기 한 번 실행), 다음부터 True(종료)를 돌려준다."""

    def __init__(self):
        self.n = 0

    def wait(self, timeout):
        self.n += 1
        return self.n > 1

    def set(self):
        pass


def _run_once(coord, ticks):
    a = JobAllocator(coord, ticks)
    a._stop = _OneShot()
    a._run()
    return coord.calls


def test_예외가_나도_같은_주기의_다음_단계를_계속_부른다(caplog):
    coord = _Coord(fail_allocate=True, fail_safety=True)

    def bad_tick():
        coord.calls.append('bad')
        raise ValueError('주기 작업 실패')

    calls = _run_once(coord, [('bad', bad_tick), ('good', lambda: coord.calls.append('good'))])
    assert calls == ['allocate', 'safety', 'bad', 'good']
    text = caplog.text
    assert '게시판 배정 중 오류' in text
    assert '교착·정체 감지 중 오류' in text
    assert '주기 작업 bad 오류' in text


def test_정상이면_순서대로_한_번씩_부른다():
    coord = _Coord()
    calls = _run_once(coord, [('t1', lambda: coord.calls.append('t1'))])
    assert calls == ['allocate', 'safety', 't1']


def test_start_stop_은_스레드를_띄우고_멈춘다():
    ran = threading.Event()
    coord = _Coord()
    a = JobAllocator(coord)
    a._stop.wait = lambda timeout, _w=a._stop.wait: (ran.set(), _w(0.01))[1]
    a.start()
    assert ran.wait(2)
    a.stop()
    assert not a._thread.is_alive()
