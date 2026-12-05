const ITEMS = [
  ['/ai/policy', '정책 튜닝'],
  ['/ai/models', '모델 성능'],
  ['/ai/training', '학습 실행'],
  ['/ai/datasets', '데이터셋'],
]

function AiSectionNav({ active }) {
  return (
    <nav className="section-tabs" aria-label="AI 관리 메뉴">
      {ITEMS.map(([route, label]) => (
        <a key={route} href={`#${route}`} aria-current={active === route ? 'page' : undefined}>
          {label}
        </a>
      ))}
    </nav>
  )
}

export default AiSectionNav
