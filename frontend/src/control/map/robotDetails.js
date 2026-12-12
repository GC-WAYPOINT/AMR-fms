// static/robot-details.js 에서 옮김. 로봇 상세와 즉시 명령(일시정지·재개·오류 해제). 수신 갱신 시 접힘 상태·스크롤·키보드 포커스를 유지한다.
  import { el } from '../dom.js'
import { notify, run } from '../store.js'
import { request, enc } from '../api.js'
import { mapName } from '../labels.js'
import { showEvents } from '../nav.js'

  const cards=new WeakMap();
  const number=(n,places=2,unit='')=>Number.isFinite(n)?`${n.toFixed(places)}${unit}`:'—';
  const set=(node,value)=>{const text=String(value);if(node.textContent!==text)node.textContent=text;};
  const statusNames={IDLE:'대기',BUSY:'작업 중',MOVING:'이동 중',WAITING:'대기 중',ACTING:'동작 수행 중',CHARGING:'충전 중',ERROR:'오류',EMERGENCY:'비상정지'};
  const connectionNames={ONLINE:'연결됨',STALE:'수신 지연',OFFLINE:'연결 끊김',LOST:'연결 유실',UNREGISTERED:'미등록',UNKNOWN:'연결 확인 중'};
  function create(container){
    const root=el('article',undefined,'robot-detail');
    const header=el('header',undefined,'rd-header'), glyph=el('span','▸','rd-glyph');
    glyph.setAttribute('aria-hidden','true');
    const identity=el('div'),name=el('h3',undefined,'rd-name'),connection=el('div',undefined,'rd-connection');
    identity.append(name,connection);header.append(glyph,identity);
    const status=el('span',undefined,'rd-status');status.setAttribute('role','status');
    const notice=el('p',undefined,'rd-notice');
    const battery=el('section',undefined,'rd-battery');
    const batteryLine=el('div',undefined,'rd-battery-line'),charge=el('strong'),chargeState=el('span');
    batteryLine.append(charge,chargeState);
    const batteryTrack=el('div',undefined,'rd-battery-track'),batteryFill=el('span');
    batteryTrack.setAttribute('role','meter');batteryTrack.setAttribute('aria-label','배터리 잔량');
    batteryTrack.setAttribute('aria-valuemin','0');batteryTrack.setAttribute('aria-valuemax','100');
    batteryTrack.append(batteryFill);battery.append(batteryLine,batteryTrack);
    const task=el('section',undefined,'rd-task');
    const taskLabel=el('div','현재 작업','rd-label'),taskTitle=el('div',undefined,'rd-task-title'),taskStep=el('p');
    const progress=el('progress');progress.setAttribute('aria-label','작업 단계 진행률');
    task.append(taskLabel,taskTitle,taskStep,progress);
    const facts=el('dl',undefined,'rd-facts');
    function fact(label){const row=el('div'),value=el('dd');row.append(el('dt',label),value);facts.append(row);return value;}
    const mode=fact('운전 모드'),localization=fact('위치 추정'),speed=fact('속도'),remainingDrive=fact('남은 주행');
    const errors=el('section',undefined,'rd-errors');errors.setAttribute('aria-label','로봇 오류');
    const diagnostics=el('details',undefined,'rd-diagnostics');diagnostics.append(el('summary','위치·연결 상세'));
    const diagnosticRows=el('dl',undefined,'rd-diagnostic-rows');diagnostics.append(diagnosticRows);
    function detail(label){const row=el('div'),value=el('dd');row.append(el('dt',label),value);diagnosticRows.append(row);return value;}
    const x=detail('X 좌표'),y=detail('Y 좌표'),heading=detail('방향'),map=detail('배정 맵'),sync=detail('맵 동기화'),version=detail('보고 맵 버전'),score=detail('위치 추정 점수'),size=detail('로봇 크기'),order=detail('오더 ID');
    const updated=el('footer',undefined,'rd-updated');
    // 즉시 명령. 상태에 맞지 않는 버튼은 render 가 비활성으로 둔다.
    const controls=el('section',undefined,'rd-controls');controls.setAttribute('aria-label','로봇 즉시 명령');
    function command(text,path,done){
      const b=el('button',text);b.type='button';
      b.onclick=()=>run(async()=>{await request(`/api/v1/robots/${enc(card.robotId)}/${path}`,'POST',{});notify(`${card.robotId}: ${done}`);});
      controls.append(b);return b;
    }
    const pauseButton=command('일시정지','pause','일시정지 명령을 보냈습니다.'),resumeButton=command('재개','resume','재개 명령을 보냈습니다.'),resetButton=command('오류 해제','reset-error','오류 해제 명령을 보냈습니다.');
    // 비상정지·해제 (FR-U-13, API-065). 비상정지는 확인 대화상자(MSG-031) 뒤에 보낸다. 작업·예약은 유지된다.
    function action(text,name,ask,done,cls){
      const b=el('button',text,cls);b.type='button';
      b.onclick=()=>run(async()=>{
        if(ask&&!confirm(ask(card.robotId)))return;
        await request(`/api/v1/robots/${enc(card.robotId)}/actions`,'POST',{action:name});notify(`${card.robotId}: ${done}`);
      });
      controls.append(b);return b;
    }
    const estopButton=action('비상정지','EMERGENCY_STOP',id=>`${id}을(를) 비상정지할까요? 작업은 유지되며, 해제하면 이어서 수행합니다.`,'비상정지 명령을 보냈습니다.','danger');
    const releaseButton=action('비상정지 해제','RELEASE_ESTOP',null,'비상정지 해제 명령을 보냈습니다. 현재 위치에서 이어서 수행합니다.');
    const historyButton=el('button','이력');historyButton.type='button';historyButton.onclick=()=>showEvents({robot:card.robotId});
    controls.append(historyButton);
    root.append(header,status,notice,battery,task,facts,errors,controls,diagnostics,updated);
    container.replaceChildren(root);
    const card={root,name,connection,status,notice,charge,chargeState,batteryTrack,batteryFill,pauseButton,resumeButton,resetButton,estopButton,releaseButton,robotId:null,
      taskTitle,taskStep,progress,taskLabel,mode,localization,speed,remainingDrive,errors,diagnostics,
      x,y,heading,map,sync,version,score,size,order,updated,errorKey:null};
    cards.set(container,card);return card;
  }
  function describe(command){
    if(!command)return '마무리 중';
    if(command.type==='wait')return `대기 ${command.duration}초`;
    const type={move:'이동',docking:'충전 도킹',parking:'주차',pickup:'적재',drop:'하차'}[command.type]||command.type;
    return `${type} · ${command.target||'현재 위치'}`;
  }
  function remainingText(estimate){
    if(!estimate)return '계산 중';
    if(estimate.charging)return '충전 중';
    const seconds=estimate.remaining_drive_s;
    if(!Number.isFinite(seconds))return '계산 중';
    const minutes=Math.floor(seconds/60),rest=Math.round(seconds%60);
    const duration=minutes?`${minutes}분 ${rest}초`:`${rest}초`;
    const source=estimate.source==='observed'?'실측':estimate.source==='insufficient_data'?'자료 부족':'AI 예측';
    return `약 ${duration} · ${source}`;
  }
export function render(container,robot,job,remaining){
    const old=cards.get(container),c=old&&container.children[0]===old.root?old:create(container);
    const s=robot.state,b=s?.battery;
    const connected=robot.liveness==='ONLINE';
    const fatal=s?.errors?.some(e=>e.level==='FATAL');
    const tone=s?.state==='EMERGENCY'||fatal||s?.state==='ERROR'?'danger':!s||!connected||s?.paused||s?.mode==='MANUAL'?'warning':s?.state==='BUSY'?'moving':'normal';
    c.root.dataset.tone=tone;
    set(c.name,robot.robot_id);c.robotId=robot.robot_id;
    // LOCAL 일시정지는 FMS 가 풀 수 없다 (프로토콜 규칙).
    c.pauseButton.disabled=!connected||!s||s.paused;
    c.resumeButton.disabled=!connected||!s||!s.paused||s.pause_source!=='FMS';
    c.resumeButton.title=s?.paused&&s.pause_source==='LOCAL'?'로봇에서 건 일시정지는 로봇에서 해제해야 합니다.':'';
    c.resetButton.disabled=!connected||!s||!(s.state==='ERROR'||s.errors?.length);
    c.estopButton.disabled=!connected||!s||s.state==='EMERGENCY';
    c.releaseButton.disabled=!connected||!s||s.state!=='EMERGENCY';
    c.estopButton.title=!connected?'연결된 로봇에만 보낼 수 있습니다.':'';
    if(robot.display_status)c.root.dataset.status=robot.display_status;
    set(c.connection,connectionNames[robot.liveness]||robot.liveness||'상태 미수신');
    c.connection.dataset.online=connected?'true':'false';
    set(c.status,!s?'상태 수신 대기':s.state==='EMERGENCY'?'비상정지':s.state==='ERROR'?'오류':s.paused?'일시정지':statusNames[s.sub_state||s.state]||s.state);
    let notice='';
    if(!s)notice='로봇 상태 정보가 없습니다.';
    else if(!robot.registered)notice='현장에 등록되지 않은 로봇입니다.';
    else if(!connected)notice='마지막 수신 상태입니다. 연결을 확인하세요.';
    else if(s.state==='EMERGENCY')notice='비상정지 중입니다. 현장을 확인한 뒤 [비상정지 해제]를 누르면 현재 위치에서 이어서 수행합니다.';
    else if(fatal)notice='오류를 해소해야 작업을 받을 수 있습니다.';
    else if(s.state==='ERROR')notice='로봇의 오류 상태를 확인하세요.';
    else if(s.paused)notice=s.pause_source==='LOCAL'?'로봇에서 일시정지를 해제해야 합니다.':'FMS가 작업을 일시정지했습니다.';
    else if(s.mode==='MANUAL')notice='수동 운전 중입니다.';
    else if(s.localization!=='LOCALIZED')notice='로봇의 위치 확인이 필요합니다.';
    else if(!robot.map_synced)notice='배정 맵 동기화를 기다리고 있습니다.';
    c.notice.hidden=!notice;set(c.notice,notice);
    const charge=Number.isFinite(b?.charge)?Math.min(100,Math.max(0,b.charge)):null;
    set(c.charge,`배터리 ${charge===null?'—':number(charge,0,'%')}`);
    set(c.chargeState,b?.charging?'충전 중':charge!==null&&charge<=20?'잔량 낮음':'');
    c.batteryTrack.dataset.low=charge!==null&&charge<=20?'true':'false';
    c.batteryFill.style.width=`${charge??0}%`;
    if(charge===null)c.batteryTrack.removeAttribute('aria-valuenow');else c.batteryTrack.setAttribute('aria-valuenow',charge);
    const total=job?.commands?.length||0,done=Math.max(0,Math.min(total,job?.done_commands||0));
    set(c.taskLabel,'현재 작업');
    set(c.taskTitle,job?.preset_name||job?.job_id||(s?.order_id?'외부 작업':'실행 중인 작업 없음'));
    set(c.taskStep,job?job.status==='assigned'?'로봇 수신 확인 대기':job.status==='canceling'?'작업 취소 확인 중':`${done} / ${total}단계 완료 · ${describe(job.commands?.[done])}`:s?.order_id||'');
    c.taskStep.hidden=!job&&!s?.order_id;
    c.progress.hidden=!total;c.progress.max=total||1;c.progress.value=done;
    set(c.mode,s?.mode==='AUTO'?'자동':s?.mode==='MANUAL'?'수동':'—');
    set(c.localization,({LOCALIZED:'정상',LOCALIZING:'확인 중',UNLOCALIZED:'미확정'})[s?.localization]||'—');
    set(c.speed,number(s?.velocity,2,' m/s'));
    set(c.remainingDrive,remainingText(remaining));
    set(c.x,number(s?.pose?.x,3,' m'));set(c.y,number(s?.pose?.y,3,' m'));
    set(c.heading,Number.isFinite(s?.pose?.theta)?number(s.pose.theta*180/Math.PI,3,'°'):'—');
    set(c.map,robot.assigned_map_id?mapName(robot.assigned_map_id):'미배정');set(c.sync,s?robot.map_synced?'일치':'불일치':'확인 전');
    set(c.version,s?.map_version||'—');set(c.score,Number.isFinite(s?.localization_score)?number(s.localization_score*100,0,'%'):'—');
    set(c.size,Number.isFinite(s?.width)&&Number.isFinite(s?.length)?`${number(s.width)} × ${number(s.length)} m`:'—');
    set(c.order,s?.order_id||job?.order_id||'—');
    const errorKey=JSON.stringify(s?.errors||[]);
    if(errorKey!==c.errorKey){
      c.errorKey=errorKey;c.errors.replaceChildren();c.errors.hidden=!s?.errors?.length;
      if(s?.errors?.length){
        c.errors.dataset.severity=fatal?'danger':'warning';
        c.errors.append(el('div',`오류·주의 ${s.errors.length}건`,'rd-label'));
        for(const error of s.errors){
          const item=el('div',undefined,'rd-error');item.dataset.level=error.level;
          item.append(el('strong',`${error.level==='FATAL'?'오류':'주의'} · ${error.error_type}`));
          if(error.description)item.append(el('p',error.description));
          c.errors.append(item);
        }
      }
    }
    if(robot.last_state_at){
      const age=Math.max(0,Math.floor(Date.now()/1000-robot.last_state_at));
      const ago=age<1?'방금':age<60?`${age}초 전`:age<3600?`${Math.floor(age/60)}분 전`:`${Math.floor(age/3600)}시간 전`;
      set(c.updated,`마지막 수신 ${ago} · ${new Date(robot.last_state_at*1000).toLocaleTimeString('ko-KR')}`);
    }else set(c.updated,'상태 수신 이력 없음');
  }
