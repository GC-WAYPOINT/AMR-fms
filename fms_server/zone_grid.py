"""점유 존 판정용 거친 격자 최단 경로 (`traffic.ZonePlanner`).

FMS 는 흰 픽셀(주행 가능) 위 최단 경로를 빠르게 구해 그 경로가 지나는 존만 본다. 실제 주행 경로는
로봇이 계획하므로 경로 모양은 대략이면 되지만 연결성(좁은 문이 열려 있는지, 벽 너머로 새지 않는지)은
정밀 격자와 같아야 한다.

- 축소: 로봇 반폭으로 팽창한 정밀 FREE 격자를 factor x factor 블록으로 묶고, 블록 안에 FREE 가 하나라도
  있으면 통과 가능으로 본다. 정밀 격자에서 갈 수 있는 점은 거친 격자에서도 갈 수 있다 (좁은 문 보존).
  벽 두께 + 양쪽 팽창(0.15 + 2 x 0.235 = 0.62 m)이 칸 크기의 2배보다 두꺼우면 블록이 통째로 막힌 줄이
  남아 벽 너머로 새지 않는다. 그래서 칸은 0.25 m 로 둔다.
- 탐색: A* 한 번. 8방향, 대각선은 양 옆 칸이 모두 열려 있어야 한다 (모서리 끼어들기 금지).
"""
from __future__ import annotations

import heapq
import math

import numpy as np

COARSE_CELL = 0.25  # m. 벽 두께 + 팽창의 절반보다 작아야 한다 (모듈 설명)
_SQRT2 = math.sqrt(2.0)


def coarse_factor(resolution: float) -> int:
    return max(1, int(round(COARSE_CELL / resolution)))


def coarsen(fine: np.ndarray, factor: int) -> np.ndarray:
    """블록 안에 True 가 하나라도 있으면 True. 가장자리는 False 로 채워 블록 크기를 맞춘다."""
    if factor == 1:
        return fine.copy()
    h, w = fine.shape
    H, W = -(-h // factor), -(-w // factor)
    padded = np.zeros((H * factor, W * factor), dtype=bool)
    padded[:h, :w] = fine
    return padded.reshape(H, factor, W, factor).any(axis=(1, 3))


def path(
    free: np.ndarray,
    start: tuple[int, int],
    goal: tuple[int, int],
    *,
    penalty_masks: list[tuple[np.ndarray, float]] | None = None,
) -> list[tuple[int, int]]:
    """free 격자의 최저 비용 경로.

    ``penalty_masks`` 는 ``(영역, 추가 비용)`` 목록이다. 영역 밖 칸에서 영역 안 칸으로 들어가는 한 걸음에 비용을
    한 번 더한다 (영역 안에서 움직이는 동안은 더하지 않는다). 같은 영역에 나갔다 다시 들어가면 다시 더한다 — 존을
    두 번 지나면 대기도 두 번이다. 예전에는 "들어간 적 있는 영역" 조합을 상태로 펼친 탐색이라 벌점 존이 많으면
    (몰림 오더 때 대기·예약이 있는 문·하차칸 10~20곳) 경로 하나에 수 초가 걸려 배정 락을 잡았다.
    """
    h, w = free.shape
    def inside(p):
        return 0 <= p[0] < w and 0 <= p[1] < h and free[p[1], p[0]]
    if not (inside(start) and inside(goal)):
        return []
    # 테두리를 막힌 칸으로 둘러 인덱스 경계 검사를 없앤다.
    W = w + 2
    flat = _flat(free)
    s, g = (start[1] + 1) * W + start[0] + 1, (goal[1] + 1) * W + goal[0] + 1
    gx, gy = g % W, g // W

    def heuristic(i):   # 8방향 격자의 정확한 하한 (octile)
        dx, dy = abs(i % W - gx), abs(i // W - gy)
        return max(dx, dy) + (_SQRT2 - 1) * min(dx, dy)

    penalties = [(mask, float(value)) for mask, value in (penalty_masks or []) if value > 0]
    if not penalties:
        return _plain_path(flat, W, s, g, heuristic)
    # 칸마다 덮는 영역 비트. 들어가는 걸음의 추가 비용 = 새로 켜지는 비트들의 비용 합 (조합별로 한 번 계산)
    bits = _bits([mask for mask, _ in penalties], h, W)
    values = [value for _, value in penalties]
    extra_of: dict = {0: 0.0}

    def extra(newly):
        cost = extra_of.get(newly)
        if cost is None:
            cost = extra_of[newly] = sum(v for b, v in enumerate(values) if newly >> b & 1)
        return cost

    cost, prev = {s: 0.0}, {}
    heap = [(heuristic(s), 0.0, s, 0)]
    straight = (1, -1, W, -W)
    diagonal = ((1 + W, 1, W), (1 - W, 1, -W), (-1 + W, -1, W), (-1 - W, -1, -W))
    pop, push, inf = heapq.heappop, heapq.heappush, math.inf
    while heap:
        _, d, i, _ = pop(heap)
        if d > cost[i]:
            continue
        if i == g:
            cells = [i]
            while i != s:
                i = prev[i]
                cells.append(i)
            return [(c % W - 1, c // W - 1) for c in reversed(cells)]
        here = bits[i]
        for o in straight:
            n = i + o
            if flat[n]:
                newly = bits[n] & ~here
                nd = d + 1.0 + (extra(newly) if newly else 0.0)
                if nd < cost.get(n, inf):
                    cost[n], prev[n] = nd, i
                    push(heap, (nd + heuristic(n), nd, n, 0))
        for o, a, b in diagonal:
            n = i + o
            if flat[n] and flat[i + a] and flat[i + b]:
                newly = bits[n] & ~here
                nd = d + _SQRT2 + (extra(newly) if newly else 0.0)
                if nd < cost.get(n, inf):
                    cost[n], prev[n] = nd, i
                    push(heap, (nd + heuristic(n), nd, n, 0))
    return []
    # 테두리를 막힌 칸으로 둘러 인덱스 경계 검사를 없앤다.
    W = w + 2
    flat = _flat(free)
    s, g = (start[1] + 1) * W + start[0] + 1, (goal[1] + 1) * W + goal[0] + 1
    gx, gy = g % W, g // W

    def heuristic(i):   # 8방향 격자의 정확한 하한 (octile)
        dx, dy = abs(i % W - gx), abs(i // W - gy)
        return max(dx, dy) + (_SQRT2 - 1) * min(dx, dy)

    penalties = [(_flat(mask.astype(bool)), float(value))
                 for mask, value in (penalty_masks or []) if value > 0]
    if not penalties:
        return _plain_path(flat, W, s, g, heuristic)

    def bits_at(index):
        bits = 0
        for bit, (mask, _) in enumerate(penalties):
            if mask[index]:
                bits |= 1 << bit
        return bits

    initial = bits_at(s)
    start_state = (s, initial)
    cost, prev = {start_state: 0.0}, {}
    heap = [(heuristic(s), 0.0, s, initial)]
    straight = (1, -1, W, -W)
    diagonal = ((1 + W, 1, W), (1 - W, 1, -W), (-1 + W, -1, W), (-1 - W, -1, -W))
    while heap:
        _, d, i, entered = heapq.heappop(heap)
        state = (i, entered)
        if d > cost[state]:
            continue
        if i == g:
            cells = [state[0]]
            while state != start_state:
                state = prev[state]
                cells.append(state[0])
            return [(c % W - 1, c // W - 1) for c in reversed(cells)]
        steps = [(i + o, 1.0) for o in straight if flat[i + o]]
        steps += [(i + o, _SQRT2) for o, a, b in diagonal if flat[i + o] and flat[i + a] and flat[i + b]]
        for n, step in steps:
            present = bits_at(n)
            newly_entered = present & ~entered
            extra = sum(value for bit, (_, value) in enumerate(penalties)
                        if newly_entered & (1 << bit))
            next_state = (n, entered | present)
            nd = d + step + extra
            if nd < cost.get(next_state, math.inf):
                cost[next_state], prev[next_state] = nd, state
                heapq.heappush(heap, (nd + heuristic(n), nd, n, next_state[1]))
    return []


_FLAT_CACHE: dict = {}


def _flat(grid: np.ndarray) -> list:
    """테두리 한 칸을 막고 1차원 list 로 편 격자. 같은 배열 객체면 다시 만들지 않는다.

    planner 는 거친 격자·벌점 영역을 캐시해 같은 배열을 계속 넘기고, 넘긴 배열을 고치지 않는다 (고칠 때는 copy).
    캐시가 배열을 붙잡고 있어 id 가 다른 배열에 재사용되지 않는다."""
    hit = _FLAT_CACHE.get(id(grid))
    if hit is not None and hit[0] is grid:
        return hit[1]
    padded = np.zeros((grid.shape[0] + 2, grid.shape[1] + 2), dtype=bool)
    padded[1:-1, 1:-1] = grid
    flat = padded.ravel().tolist()
    if len(_FLAT_CACHE) >= 16:
        _FLAT_CACHE.clear()
    _FLAT_CACHE[id(grid)] = (grid, flat)
    return flat


_BITS_CACHE: dict = {}


def _bits(masks, h, W) -> list:
    """칸마다 덮는 영역 비트 (1차원, 테두리 포함). 같은 영역 배열 묶음이면 다시 만들지 않는다 (planner 가 존별로 캐시)."""
    key = tuple(id(m) for m in masks)
    hit = _BITS_CACHE.get(key)
    if hit is not None and all(a is b for a, b in zip(hit[0], masks)):
        return hit[1]
    bits = np.zeros((h + 2, W), dtype=np.int64) if len(masks) <= 62 else np.zeros((h + 2, W), dtype=object)
    for bit, mask in enumerate(masks):
        padded = np.zeros((h + 2, W), dtype=bool)
        padded[1:-1, 1:-1] = mask
        bits[padded] |= 1 << bit
    flat = bits.ravel().tolist()
    if len(_BITS_CACHE) >= 32:
        _BITS_CACHE.clear()
    _BITS_CACHE[key] = (list(masks), flat)
    return flat


def _plain_path(flat, W, s, g, heuristic):
    """벌점 영역이 없을 때의 A* (path 와 같은 힙 순서·비용이라 결과가 같다. 존 진입 비트 계산만 뺐다)."""
    cost, prev = {s: 0.0}, {}
    heap = [(heuristic(s), 0.0, s, 0)]
    straight = (1, -1, W, -W)
    diagonal = ((1 + W, 1, W), (1 - W, 1, -W), (-1 + W, -1, W), (-1 - W, -1, -W))
    pop, push, inf = heapq.heappop, heapq.heappush, math.inf
    while heap:
        _, d, i, _ = pop(heap)
        if d > cost[i]:
            continue
        if i == g:
            cells = [i]
            while i != s:
                i = prev[i]
                cells.append(i)
            return [(c % W - 1, c // W - 1) for c in reversed(cells)]
        for o in straight:
            n = i + o
            if flat[n]:
                nd = d + 1.0
                if nd < cost.get(n, inf):
                    cost[n], prev[n] = nd, i
                    push(heap, (nd + heuristic(n), nd, n, 0))
        for o, a, b in diagonal:
            n = i + o
            if flat[n] and flat[i + a] and flat[i + b]:
                nd = d + _SQRT2
                if nd < cost.get(n, inf):
                    cost[n], prev[n] = nd, i
                    push(heap, (nd + heuristic(n), nd, n, 0))
    return []
