import { useEffect, useRef, useState } from 'react'
import { request } from './api.js'
import { MAX_QUESTION, buildContext, evidenceLabel, safeLink } from './copilot.js'
import './CopilotPanel.css'

// SC-U11 AI Copilot 패널 (FR-U-21 · FR-S-26 · NFR-15). 조회 전용: 답과 근거를 보이고, 조치는 링크로 제안만 한다.
// 모든 문자열은 JSX 기본 이스케이프로 그린다 (도구 결과에 주입된 HTML 이 실행되지 않게).
export function CopilotButton({ onOpen }) {
  const [enabled, setEnabled] = useState(false)

  useEffect(() => {
    let alive = true
    request('/copilot/status')
      .then((r) => { if (alive) setEnabled(Boolean(r.enabled)) })
      .catch(() => { if (alive) setEnabled(false) })
    return () => { alive = false }
  }, [])

  if (!enabled) return null   // MSG-151: 꺼져 있으면 버튼을 숨긴다
  return <button className="button button-quiet copilot-open" onClick={onOpen}>✨ Copilot</button>
}

export default function CopilotPanel({ route, siteId, onClose }) {
  const [question, setQuestion] = useState('')
  const [turns, setTurns] = useState([])
  const [busy, setBusy] = useState(false)
  const listRef = useRef(null)

  useEffect(() => {
    listRef.current?.scrollTo({ top: listRef.current.scrollHeight })
  }, [turns])

  async function ask(e) {
    e.preventDefault()
    const text = question.trim()
    if (!text || busy) return
    setBusy(true)
    setQuestion('')
    const context = buildContext(route, siteId || localStorage.getItem('fms.site') || '')
    try {
      const answer = await request('/copilot/ask', { method: 'POST', body: JSON.stringify({ question: text, context }) })
      setTurns((t) => [...t, { question: text, answer }])
    } catch (err) {
      setTurns((t) => [...t, { question: text, error: err.message }])
    } finally {
      setBusy(false)
    }
  }

  return (
    <aside className="copilot-panel" aria-label="AI Copilot">
      <header className="copilot-head">
        <strong>✨ Copilot</strong>
        <span className="copilot-badge">조회 전용</span>
        <button className="button button-quiet copilot-close" onClick={onClose} aria-label="Copilot 닫기">✕</button>
      </header>
      <div className="copilot-turns" ref={listRef}>
        {turns.length === 0 && (
          <p className="copilot-hint">현황·지연 원인·배정 이유를 물어보세요. 예) 「AMR-003 이 왜 늦어?」<br />
            Copilot 은 조회만 하며 로봇에 명령하지 않습니다.</p>
        )}
        {turns.map((turn, i) => (
          <div className="copilot-turn" key={i}>
            <p className="copilot-q">{turn.question}</p>
            {turn.error ? <p className="copilot-error" role="alert">{turn.error}</p> : <Answer answer={turn.answer} />}
          </div>
        ))}
        {busy && <p className="copilot-busy">답을 만드는 중…</p>}
      </div>
      <form className="copilot-form" onSubmit={ask}>
        <textarea value={question} maxLength={MAX_QUESTION} rows={3} placeholder="질문 (최대 500자)"
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) ask(e) }} />
        <div className="copilot-form-row">
          <span className="copilot-count">{question.length}/{MAX_QUESTION}</span>
          <button className="button button-primary" disabled={busy || !question.trim()}>보내기</button>
        </div>
      </form>
    </aside>
  )
}

function Answer({ answer }) {
  return (
    <div className="copilot-a">
      <p>{answer.answer}</p>
      {answer.evidence?.length > 0 && (
        <div className="copilot-evidence" aria-label="근거">
          {answer.evidence.map((e) => {
            const link = safeLink(e.link)
            const label = evidenceLabel(e)
            return link
              ? <a key={`${e.kind}:${e.id}`} className="copilot-chip" href={link}>{label}</a>
              : <span key={`${e.kind}:${e.id}`} className="copilot-chip">{label}</span>
          })}
        </div>
      )}
      {answer.suggestions?.length > 0 && (
        <ul className="copilot-suggestions" aria-label="제안 (실행하지 않음)">
          {answer.suggestions.map((s, i) => {
            const link = safeLink(s.link)
            return <li key={i}>{s.text}{link && <> — <a href={link}>화면 열기</a></>}</li>
          })}
        </ul>
      )}
      <p className="copilot-meta">도구 {answer.tool_calls}회 · {(answer.latency_ms / 1000).toFixed(1)}초</p>
    </div>
  )
}
