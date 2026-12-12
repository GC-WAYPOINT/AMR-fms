import { useApp } from '../store.js'

// 전체 현장과 맵 요약
export default function SiteMaps() {
  const app = useApp()
  return (
    <div className="site-map-overview" aria-label="전체 현장과 맵">
      {[...app.robotSites.values()].map((site) => (
        <div key={site.site_id}><strong>{site.name || site.site_id}</strong><span>{site.maps.map((m) => m.name || m.map_id).join(', ') || '등록된 맵 없음'}</span></div>
      ))}
    </div>
  )
}
