// static/roadmaps.js 에서 옮김.
import { notify } from '../store.js'
import { request, enc } from '../api.js'

// 기존 맵 관리의 조작만 추가한다. 수동 그래프 편집 화면은 FR-A-08에서 다룬다.
export const roadmap = {
  async generate(base, map) {
    if(!map.active_version)throw new Error('활성 맵 버전이 없습니다.');
    const width=Number(prompt('로드맵 생성 기준 로봇 폭(m)을 입력하세요.', '0.5'));
    if(!Number.isFinite(width)||width<=0)return;
    notify('공식 맵의 로드맵 초안을 생성하고 있습니다.');
    const url=`${base}/maps/${enc(map.map_id)}/roadmap`;
    const graph=await request(`${url}/generate`, 'POST', {map_version:map.active_version, robot_width:width});
    const summary=`${map.name}: 노드 ${graph.nodes.length}개 / 연결선 ${graph.edges.length}개`;
    if(graph.warnings.length){
      notify(`${summary}. 보정 필요: ${graph.warnings.join(', ')}`,true);
      return;
    }
    if(!confirm(`${summary}\n초안을 저장할까요? 기존 그래프가 있으면 교체하며 작업 적용은 꺼집니다.`))return;
    await request(url,'PUT',graph);
    notify(`${summary}. 저장했습니다. ‘로드맵 경로 전환’에서 작업 적용을 켜세요.`);
  },
  async toggle(base,map) {
    const url=`${base}/maps/${enc(map.map_id)}/roadmap`;
    let graph;
    try { graph=await request(url); }
    catch(e) { throw new Error(`먼저 ‘로드맵 생성·저장’을 완료하세요. ${e.message}`); }
    const enabled=!graph.use_for_jobs;
    if(!confirm(`${map.name}: 현재 ${graph.use_for_jobs?'로드맵 경로':'기존 격자 경로'}입니다.\n${enabled?'로드맵 경로':'기존 격자 경로'}를 다음 작업부터 사용할까요? 점유 존 제어는 유지됩니다.`))return;
    await request(`${url}/routing`,'PUT',{map_version:map.active_version,use_for_jobs:enabled});
    notify(`${map.name}: ${enabled?'로드맵':'기존 격자'} 경로를 사용합니다.`);
  }
};
