// 업무·관리자 화면 (해시 경로 '#/...'). 관제 화면('#map' 등)은 control/pages.js.
import UsersPage from './UsersPage.jsx'
import PolicyPage from './PolicyPage.jsx'
import ModelsPage from './ModelsPage.jsx'
import TrainingRunsPage from './TrainingRunsPage.jsx'
import DatasetsPage from './DatasetsPage.jsx'
import ExperimentComparePage from './ExperimentComparePage.jsx'
import FaultsPage from './FaultsPage.jsx'
import ScenariosPage from './ScenariosPage.jsx'
import ExperimentRunsPage from './ExperimentRunsPage.jsx'
import MissionsPage from './MissionsPage.jsx'
import MissionDetailPage from './MissionDetailPage.jsx'
import JobDetailPage from './JobDetailPage.jsx'
import InventoryPage from './InventoryPage.jsx'
import DispatchRulesPage from './DispatchRulesPage.jsx'
import RoadmapEditorPage from './RoadmapEditorPage.jsx'

// 관리자 화면 (경로 → 화면). label 이 있으면 왼쪽 메뉴에 나온다.
// section 은 메뉴 강조를 같이 받는 경로 접두어 (AI 관리 하위 화면은 AiSectionNav).
export const ADMIN_PAGES = {
  '/ai/models': { label: 'AI 관리', icon: '✦', group: 'AI·실험', section: '/ai/', page: ModelsPage },
  '/ai/policy': { page: PolicyPage },
  '/ai/training': { page: TrainingRunsPage },
  '/ai/datasets': { page: DatasetsPage },
  '/admin/experiments/scenarios': { label: '실험 시나리오', icon: '✎', group: 'AI·실험', page: ScenariosPage },
  '/admin/experiments/runs': { label: '실험 실행', icon: '▶', group: 'AI·실험', page: ExperimentRunsPage },
  '/experiments/compare': { label: '실험 비교', icon: '⇄', group: 'AI·실험', page: ExperimentComparePage },
  '/users': { label: '사용자 관리', icon: '☺', group: '관리', page: UsersPage },
  '/admin/faults': { label: '장애 주입', icon: '⚡', group: '관리', page: FaultsPage },
  '/admin/policy': { label: '정책', icon: '§', group: '관리', page: DispatchRulesPage },
  '/admin/roadmap': { label: '로드맵 편집', icon: '⤳', group: '관리', page: RoadmapEditorPage },
}

// 로그인한 누구나 조회, 요청·취소는 운영자 이상
export const OPS_PAGES = {
  '/missions': { label: '미션', icon: '➤', group: '작업 운영', page: MissionsPage },
  '/inventory': { label: '재고', icon: '▥', group: '작업 운영', page: InventoryPage },
}

const PARAM_PAGES = [
  { pattern: /^\/missions\/(\d+)$/, title: '미션 상세', render: (m, user) => <MissionDetailPage missionId={m[1]} user={user} /> },
  { pattern: /^\/jobs\/(.+)$/, title: '작업 상세', render: (m, user) => <JobDetailPage jobId={decodeURIComponent(m[1])} user={user} /> },
]

// 경로에 맞는 화면. 없거나 권한이 없으면 null.
export function resolveRoute(route, user) {
  const ops = OPS_PAGES[route]
  if (ops) return { title: ops.label, element: <ops.page user={user} /> }
  for (const p of PARAM_PAGES) {
    const m = route.match(p.pattern)
    if (m) return { title: p.title, element: p.render(m, user) }
  }
  const admin = ADMIN_PAGES[route]
  if (admin && user?.role === 'ADMIN') {
    const title = admin.label || 'AI 관리'
    return { title, element: <admin.page /> }
  }
  return null
}
