# 3팀 WAYPOINT — 구성원 AI 에이전트 작업 지침 (2026-12-02)

이 문서는 각 구성원이 쓰는 AI 코딩 에이전트(Claude Code, Codex 등)에게 그대로 전달하는 지침이다.
에이전트는 작업을 시작하기 전에 이 문서 전체와 작업할 리포의 `CLAUDE.md`(또는 `AGENTS.md`)를 읽는다. 둘이 충돌하면 이 문서가 우선한다.

## 0. 내 정보 (구성원이 채워서 에이전트에게 준다)

| 구성원 | GitHub | 작업 브랜치 | 주 리포 |
|---|---|---|---|
| 김민준 | minjun0423 | `dev/minjun` | AMR-fms (웹·인증·알림·Copilot) |
| 최민석 | whatevertrychoi | `dev/minseok` | AMR-fms (맵·로드맵·경로·예약·교착·지표) |
| 박시현 | PSHUniHub | `dev/sihyun` | AMR-fms (미션·할당·재고·정책) |
| 안태현 | atyaty123-sudo | `dev/taehyun` | AMR-fms (AI 모듈·ai_adapter·배포) |
| 김대환 (팀장) | DaeHwanZZang | `dev/daehwan` | AMR-simulator, AMR-fms |

나는 `<이름>` 이고 GitHub 계정은 `<계정>`, 작업 브랜치는 `dev/<이름>` 이다.

## 1. 리포와 기준 문서

| 리포 | 내용 |
|---|---|
| `GC-WAYPOINT/AMR-fms` | FMS 서버(FastAPI)·웹(static/)·common 스키마 원본. 버전 태그 `v0.x.y` (아래 4-1절) |
| `GC-WAYPOINT/AMR-simulator` | 로봇 클라이언트(C++)·뷰어·맵 도구·실험. 버전 태그 `v0.x.y` — AMR-fms 와 같은 번호 (`v1.7` 까지는 이전 체계) |
| `GC-WAYPOINT/design-doc` | 설계서 v1.0. 요구 ID(FR-U/FR-A/FR-S/AIS/SIM/INF/EXT)의 상세 요구·완료 조건 |

두 코드 리포는 형제 폴더로 둔다 (FMS 가 `../AMR-simulator` 를, 시뮬레이터 실험이 `../AMR-fms` 를 찾는다).

## 2. 시작 절차 (처음 한 번)

```bash
# 작업 폴더에서 (예: ~/work)
git clone https://github.com/GC-WAYPOINT/AMR-fms.git
git clone https://github.com/GC-WAYPOINT/AMR-simulator.git
git clone https://github.com/GC-WAYPOINT/design-doc.git

# 이미 받아 둔 경우: 각 리포에서 최신 main 으로 맞춘다
git switch main && git pull --ff-only

# 내 브랜치 만들기 (작업할 리포마다, 리포 루트에서)
git switch -c dev/<이름> origin/main
git push -u origin dev/<이름>

# GitHub CLI: 프로젝트 보드 권한이 필요하다 (브라우저 인증)
gh auth login            # 안 돼 있으면
gh auth refresh -s project
```

개발 환경 설치는 각 리포 README 와 `CLAUDE.md` "명령" 절을 따른다 (FMS: `.venv` + `pip install -r requirements.txt`, 시뮬레이터: `robot/tools/setup_mujoco.sh` → `make -C robot`).

## 3. 내 작업 목록

작업 단위는 GitHub 프로젝트 보드 https://github.com/orgs/GC-WAYPOINT/projects/3 의 **Task 이슈**다. 제목은 `[요구ID] 기능 이름`, 본문에 목표 버전·점검일·현재 상태·남은 작업이 있다.

```bash
gh issue list -R GC-WAYPOINT/AMR-fms --assignee @me --state open --limit 200
gh issue list -R GC-WAYPOINT/AMR-simulator --assignee @me --state open --limit 200
gh issue view <번호> -R GC-WAYPOINT/AMR-fms
```

- **순서**: 이슈 본문의 목표 점검일(Target date)이 빠른 것부터. 같은 날이면 다른 task 의 선행 조건인 것부터 (예: FR-A-07 로드맵 그래프 → FR-S-05 경로 → FR-S-06 예약).
- In progress 는 여러 개 둬도 된다 (2026-12-05 팀장 결정, 일정 단축). 커밋은 task 단위로 나누고(첫 줄 `[요구ID]`), push 는 동작하는 것만 한다. 덜 된 것은 로컬에 둔다.
- 이슈 본문의 "남은 작업" 과 설계서의 해당 요구 ID 가 범위다. 범위 밖 기능을 덧붙이지 않는다. 필요해 보이면 이슈 댓글로 제안만 한다.
- 담당이 아닌 task 는 손대지 않는다. 내 task 가 다른 사람 task 에 막히면 7절대로 한다.

## 4. task 하나의 작업 흐름

1. **최신화**: `git fetch origin && git merge origin/main` (내 브랜치에서). rebase 는 하지 않는다 (공유 브랜치라 force push 가 필요해진다). task 시작 때와 **매일 작업 시작 때** 모두 한다 (4-1절).
2. **보드 상태 → In progress** (아래 명령) 하고 이슈에 "작업 시작: <계획 한두 줄>" 댓글.
3. **구현**: 리포 `CLAUDE.md` 의 규칙(한국어 주석, 기존 스타일, 문서 동시 수정)을 따른다.
4. **시험**: 새 기능에 테스트를 추가하고 통과시킨다 (5절).
5. **문서**: 동작이 바뀌면 README·`docs/`·`CLAUDE.md`/`AGENTS.md`(둘은 사본, 같이 고침)의 해당 절을 고친다.
6. **커밋**: 메시지 첫 줄 `[요구ID] 무엇을 했는지` (한국어 또는 영어), 본문에 `Refs #이슈번호`. 커밋은 작게, task 단위로.
   task 를 끝낸 커밋 본문에는 `Closes #번호` 를 넣는다 (다른 리포 이슈면 `Closes GC-WAYPOINT/<리포>#<번호>`). 이 커밋이 `main` 에 병합되면 이슈가 자동으로 닫히고 보드가 Done 이 된다.
7. **push**: `git push origin dev/<이름>`. **PR 은 올리지 않는다.** push 된 커밋은 그날 병합 대상이므로 덜 된 작업은 로컬에만 둔다.
8. **이슈 댓글**: push 할 때마다 이슈에 작업 요약을 댓글로 남긴다 (아래 형식). PR 본문이 하던 역할이다.
9. **보드 상태 → In review** (task 를 끝냈을 때만. 부분 반영이면 In progress 유지).
10. 병합은 팀장이 매일 23시에 브랜치를 리뷰해 직접 한다 (4-1절). 리뷰 의견은 이슈 댓글로 온다. 수정 요청이 오면 같은 브랜치에 커밋을 더해 push 하고 댓글로 알린다.

## 4-1. 일일 운영 (매일 23시 병합)

| 시각 | 할 일 |
|---|---|
| 작업 시작 때 (매일) | 내 브랜치에서 `git fetch origin && git merge origin/main`. 충돌이 나면 다른 작업보다 먼저 해결하고 시험을 다시 돌린 뒤 push |
| ~22:00 | 그날 병합받을 내용은 22시까지 커밋·push 하고 이슈에 작업 요약·시험 결과 댓글을 남긴다 |
| 22:00~23:00 | 브랜치에 새 커밋을 push 하지 않는다 (리뷰 중 변경 금지). 다음 작업은 로컬 커밋만 하고 23시 병합 뒤에 push |
| 23:00 | 팀장이 각 `dev/<이름>` 브랜치를 리뷰해 `main` 에 직접 병합한다 |

- **PR 없음 (2026-12-04 팀장 결정)**: 구성원은 PR 을 만들지 않는다. 브랜치 push + 이슈 댓글이 병합 요청이다.
- **병합 대상**: 22시까지 push 된 브랜치 끝, 이슈에 시험 결과 댓글이 있고 `main` 과 충돌이 없는 것. 브랜치 단위로 넣거나 빼며 일부 커밋만 골라 합치지 않는다. 그래서 덜 된 작업은 push 하지 않는다.
- **충돌 보류**: 앞 브랜치 병합 때문에 내 브랜치가 충돌하면 팀장은 보류하고 이슈 댓글로 알린다. 다음 날 작업 시작 때 `merge origin/main` 으로 내가 풀고 push 한다. 팀장이 남의 충돌을 대신 풀지 않는다.
- **이슈 닫기**: `Closes #번호` 가 있는 커밋이 `main` 에 들어가면 자동으로 닫힌다. 빠뜨렸으면 팀장이 병합 뒤 닫는다.
- **버전**: 내 브랜치에는 버전 번호·태그를 붙이지 않는다. 버전은 `main` 에만 있고, 지금 어느 버전 위인지는 `git describe --tags` 로 본다 (예: `v0.4.1-12-gabc123` = v0.4.1 이후 커밋 12개).
- **점검일 태그 (팀장)**: 점검일(12/3·12/4·12/7·12/8·12/9) 전날 23시 병합 뒤 시험이 통과하면 `main` 에 태그를 붙인다. **두 리포가 같은 버전 번호를 쓴다** (2026-12-04 팀장 결정): 진도표 점검 단계 v0.N = 태그 `v0.N.0`, 점검 사이에 추가로 반영한 것은 patch +1 (`v0.4.1`, `v0.4.2` …). 바뀐 것이 없는 리포도 점검일 태그는 같이 붙인다. AMR-simulator 의 `v1.0`~`v1.7` 은 이전 체계 이력이다 (숫자로는 v0.x 보다 크므로 버전 비교는 태그 날짜로 한다). 태그 메시지에 "진도표 v0.x 점검" 과 포함 task 를 적는다. 진도표 v0.x(점검 단계)·설계서 내부 v1.x·제출본 v1.0 과는 별개 번호다.

이슈 댓글 형식 (push 할 때마다):

```markdown
## 상태
- 완료 (커밋 abc1234 에 Closes #12) / 부분 반영 / 막힘
- 브랜치: dev/<이름>, 커밋: abc1234..def5678

## 변경 요약
- ...

## 시험
- pytest 362 → 371 passed (전체), 추가: test_roadmap.py
- 수동 확인: ...

## 확인 필요 / 남은 것
- ...
```

### 보드 상태 바꾸기

```bash
P=PVT_kwDOE4tdhc4BjRXT; F=PVTSSF_lADOE4tdhc4BjRXTzhiGVJE
# 이슈의 보드 항목 id 찾기
ITEM=$(gh project item-list 3 --owner GC-WAYPOINT --limit 500 --format json \
  --jq '.items[] | select(.content.number==<번호> and (.content.repository|endswith("<리포>"))) | .id')
# In progress = 47fc9ee4, In review = df73e18b  (Backlog f75ad846, Ready 61e4505c, Done 98236657 은 쓰지 않는다)
gh project item-edit --id $ITEM --project-id $P --field-id $F --single-select-option-id 47fc9ee4
```

에이전트가 바꾸는 상태는 **In progress / In review 두 가지뿐**이다. Done 은 `main` 병합(`Closes #번호`)으로만 된다. 다른 필드(담당자·목표일·우선순위)와 다른 사람의 항목은 바꾸지 않는다.

## 5. 시험 기준 (push 전에 반드시)

| 리포 | 명령 (리포 루트) | 기준 |
|---|---|---|
| AMR-fms | `.venv/bin/python -m pytest -q fms_server/tests` | 전부 통과 (전체 약 13 분. 작업 중에는 관련 파일만, push 전에는 전체) |
| AMR-fms `frontend/` (건드렸을 때만) | `cd frontend && npm ci && npm run build` | 빌드 성공. 화면은 FMS 를 띄워 `/react/` 에서 직접 확인하고 결과를 이슈 댓글에 |
| AMR-simulator | `make -C robot && make -C robot test` | 전부 통과. 이동·충돌·도킹 코드를 건드렸으면 `robot/tests/physics_test.py` 관련 시나리오도 |

- 실패한 테스트를 지우거나 건너뛰게(skip) 바꾸지 않는다. 기존 테스트 기대값을 바꿔야 하면 이슈 댓글에 이유를 쓴다.
- 결과는 이슈 댓글 "시험" 에 숫자로 적는다. 돌리지 못한 시험은 못 돌렸다고 쓴다.

## 6. 기술 결정 (팀 확정, 바꾸지 않는다)

- **저장소**: MySQL 로 옮기지 않는다. 기존 JSON 파일 + sqlite(`events.db`)를 유지하고, 새 데이터(사용자·미션·재고·예약·AI 기록)는 **sqlite** 로 만든다. 스키마 생성 SQL 은 파일로 남긴다 (산출물 Data.sql 용). 초기 ADMIN 계정은 `FMS_AUTH=1`로 시작한 뒤 admin API 키를 이용해 사용자 관리 API에서 생성하며 SQL 시드는 두지 않는다.
- **교통 제어**: 현재 점유 존 교통(`fms_server/traffic.py`)은 지우지 않는다. 로드맵 그래프 + 시공간 예약은 **새 전략**으로 추가하고 설정으로 고른다 (기본값은 점유 존). 기존 동작과 테스트가 그대로 통과해야 한다.
- **웹 (2026-12-04 팀장 승인, INF-02 #115)**: (2026-12-12 변경) 기존 관제·편집 화면(`fms_server/static/`, 경로 `/`)도 `frontend/src/control/` 로 동작 그대로 옮긴다 (병렬 기간 주소 `/react/control.html`, 테마는 관제 화면 테마). 전환 전까지 `/` 는 static 화면이며 static 에 새 기능을 넣지 않는다. static 버그를 고치면 이슈 댓글에 적어 React 에도 반영한다. 설계서의 신규 화면(로그인·사용자 관리·미션·재고·지표·AI)은 `frontend/` 의 React + Vite(JavaScript/JSX, TypeScript 는 쓰지 않는다)로 만들고, FastAPI 가 빌드 결과(`frontend/dist/`)를 `/react/` 로 제공한다. 같은 기능을 두 화면에 만들지 않는다. 신규 기능은 API(REST·WebSocket)와 pytest 부터 만들고 화면은 그 API 만 부른다. npm 패키지는 `frontend/package.json` 에 버전 고정으로 추가하고 이슈 댓글에 적는다. Node `^20.19.0 || >=22.12.0` 이 필요하다.
- **프로토콜(MQTT 스키마)**: 원본은 `AMR-fms/common/{schemas,map_model,map_annotations}.py`. 바꿔야 하면 먼저 이슈 댓글로 팀장에게 알리고 승인 뒤 고친다. 고치면 `AMR-simulator/viewer/common/` 사본을 `cp` 로 같이 갱신한다 (FMS `test_common_sync.py` 가 검사). C++ 포팅은 팀장 몫이다.

## 7. 막혔을 때 / 다른 사람과 겹칠 때

- 선행 task 가 안 끝나 막히면: 이슈에 "막힘: #N(선행 task) 필요, <무엇이>" 댓글을 남기고, 인터페이스(함수 시그니처·API 응답 형식)를 가정한 스텁으로 진행하거나 다음 task 로 넘어간다. 남의 task 를 대신 구현하지 않는다.
- 여러 사람이 고치는 공용 파일(`coordinator.py`, `main.py`, `api/__init__`, `static/fms.js`, `common/*`)은 필요한 부분만 최소로 고치고, 큰 구조 변경은 하지 않는다. `main` 을 자주 merge 해서 충돌을 일찍 푼다.
- 설계서와 코드가 다르거나 요구가 모호하면 답을 기다리지 말고 합리적인 가정으로 진행한다. 그 가정은 이슈 댓글의 '확인 필요'에 적고, 팀장이 23시 병합 리뷰 때 확인·정정한다 (2026-12-05 팀장 결정). 단 프로토콜(`common/` MQTT 스키마), DB 기존 테이블 변경, 다른 사람 task 영역, 새 프레임워크는 지금처럼 먼저 승인받는다.

## 8. 하지 말 것

- PR 생성·병합, `main` 에 직접 push, force push, 태그 생성·삭제.
- 다른 구성원의 브랜치·이슈 수정, 이슈 닫기, 보드 항목 삭제.
- 비밀값 커밋: `.env`, API 키, 토큰, `.claude/settings.local.json`, 개인 경로가 박힌 설정. 리포는 public 이다.
- 큰 산출물 커밋: `logs/`, `records/`, `.venv/`, `build/`, 학습 데이터·모델 파일(필요하면 경로만 문서에 적는다).
- 실험·시연용 FMS 데이터(`fms_server/maps` 의 실제 현장)를 덮어쓰기. 시험은 임시 폴더나 격리 실행으로 한다.
- 팀장 승인 없는 의존성 대규모 추가(새 프레임워크·DB 서버). 작은 라이브러리는 `requirements.txt` 에 버전 고정으로 추가하고 이슈 댓글에 적는다.

## 9. 구성원에게 보고

task 하나를 끝내거나 막힐 때마다 구성원(사람)에게 짧게 보고한다.

```
[FR-A-07] 로드맵 그래프 자동 생성 — dev/minseok push, 이슈 댓글 남김 (In review)
- 한 일: ...
- 시험: pytest 전체 371 passed
- 확인 필요: ...
- 다음: [FR-S-05]
```
