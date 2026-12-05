# 점유 원 겹침 판정 (FR-S-12, #64)

`overlaps.py`는 같은 현장·맵·활성 버전을 보고하는 온라인 로봇 쌍을 검사한다.
점유 반지름은 `hypot(length, width)/2`다. 중심 거리가 반지름 합보다 작을 때
기존 sqlite 이벤트 로그에 `OVERLAP`을 기록하며 robots·positions·radii·distance를 포함한다.
같은 쌍의 지속 겹침은 한 사건이며 분리 후 재접근은 새 사건이다.
STALE·다른 맵/버전·미등록 로봇은 제외한다. 보고 위치 판정이며 물리 COLLISION과 구분한다.

새 스레드 없이 기존 allocator의 200ms 빠른 tick에 연결하고 기존 배정·안전·운영 tick은
1초 간격을 유지한다. 긴 배정 호출 중에는 점검도 지연될 수 있어 경성 실시간 보장은 아니다.
이 제한은 다중 로봇 부하 시험에서 별도 측정한다.

관련 시험 `test_overlaps.py`·`test_presets_allocator.py`: 초기 17 passed.
최종 전체 시험과 공식 실행 결과는 통합 검증 뒤 추가한다.
