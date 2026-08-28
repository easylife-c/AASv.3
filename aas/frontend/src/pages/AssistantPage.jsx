// Ask questions about the farm. The assistant reads a server-assembled
// snapshot and answers in text — it cannot dose, approve, or change anything,
// so nothing on this page is a control.
import { useEffect, useRef, useState } from 'react'
import { useApp } from '../store'
import { assistantChat, assistantStatus } from '../api'

// Starters that show what it is actually good for, rather than leaving a
// blank box. Each maps to data the backend already puts in the context.
const SUGGESTIONS = [
  'Explain the most recent analysis result in plain language.',
  'Is anything wrong with the farm right now?',
  'What has soil moisture done over the last 24 hours?',
  'Should I fertilize this week, and with what?',
  'Why has irrigation been skipping?',
]

const WINDOWS = [
  { h: 6, label: '6h' },
  { h: 24, label: '24h' },
  { h: 168, label: '7d' },
]

function Bubble({ m }) {
  const mine = m.role === 'user'
  return (
    <div className={'chat-turn ' + (mine ? 'mine' : 'theirs')}>
      <div className="who">{mine ? 'you' : 'assistant'}</div>
      <div className="bubble">{m.content}</div>
      {m.context && (
        // Showing what the answer was based on. An assistant you cannot audit
        // is one you should not trust while standing in an orchard.
        <details className="ctx">
          <summary>what this answer used</summary>
          <div className="hint">
            as of {m.context.as_of} · {m.context.history_window_hours}h window ·{' '}
            nodes {(m.context.nodes || []).join(', ') || '—'} ·{' '}
            soil from {(m.context.soil_from || []).join(', ') || 'no node'} ·{' '}
            {m.context.active_alarms} alarm(s) ·{' '}
            {m.context.analyses_considered} analyses ·{' '}
            {m.context.plants} plant(s)
            {m.context.weather_included ? ' · weather included' : ''}
          </div>
        </details>
      )}
    </div>
  )
}

export default function AssistantPage() {
  const { agentOnline } = useApp()
  const [status, setStatus] = useState(null)
  const [messages, setMessages] = useState([])
  const [draft, setDraft] = useState('')
  const [hours, setHours] = useState(24)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const endRef = useRef(null)

  useEffect(() => { assistantStatus().then(setStatus).catch(() => setStatus({ available: false })) }, [])
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages, busy])

  async function send(text) {
    const content = (text ?? draft).trim()
    if (!content || busy) return
    setErr('')
    // Only role+content go to the server; the context blob is display-only.
    const outgoing = [...messages, { role: 'user', content }]
    setMessages(outgoing)
    setDraft('')
    setBusy(true)
    try {
      const res = await assistantChat(
        outgoing.map(({ role, content }) => ({ role, content })), hours)
      setMessages((prev) => [...prev,
        { role: 'assistant', content: res.reply, context: res.context_summary }])
    } catch (e) {
      setErr(e.message)
      // Put the question back so a failed send is not lost typing.
      setMessages((prev) => prev.slice(0, -1))
      setDraft(content)
    } finally {
      setBusy(false)
    }
  }

  const unavailable = status && !status.available

  return (
    <div className="page stack" style={{ gap: 16 }}>
      <div className="card stack">
        <div className="card-head">
          <h2>Assistant</h2>
          <div className="row">
            <label htmlFor="win">History</label>
            <select id="win" value={hours} onChange={(e) => setHours(Number(e.target.value))}>
              {WINDOWS.map((w) => <option key={w.h} value={w.h}>{w.label}</option>)}
            </select>
            {messages.length > 0 && (
              <button onClick={() => { setMessages([]); setErr('') }}>Clear</button>
            )}
          </div>
        </div>

        <div className="hint">
          Answers are grounded in this farm's live data — sensors, tanks, alarms,
          analyses and plant profiles. It explains and suggests; it cannot dose,
          approve an analysis, or change a setting. Actions stay in your hands.
        </div>

        {unavailable && (
          <div className="notice signal">
            The assistant is not configured: {status.detail || 'GEMINI_API_KEY is unset'}.
            Set <span className="mono">GEMINI_API_KEY</span> in{' '}
            <span className="mono">backend/.env</span> and restart the backend.
          </div>
        )}
        {agentOnline === false && (
          <div className="notice clay">
            The agent is offline, so live readings may be stale. The assistant will
            answer from stored history and should say how old the data is.
          </div>
        )}
        {err && <div className="err">{err}</div>}
      </div>

      <div className="card stack">
        <div className="chat">
          {messages.length === 0 && !busy && (
            <div className="empty">
              Ask about a reading, an analysis, or what to do next.
            </div>
          )}
          {messages.map((m, i) => <Bubble key={i} m={m} />)}
          {busy && <div className="chat-turn theirs"><div className="who">assistant</div>
            <div className="bubble hint">thinking…</div></div>}
          <div ref={endRef} />
        </div>

        {messages.length === 0 && (
          <div className="row wrap">
            {SUGGESTIONS.map((s) => (
              <button key={s} className="chip" disabled={unavailable || busy}
                      onClick={() => send(s)}>{s}</button>
            ))}
          </div>
        )}

        <form className="row" onSubmit={(e) => { e.preventDefault(); send() }}>
          <input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder={unavailable ? 'Assistant unavailable' : 'Ask about your farm…'}
            disabled={unavailable || busy}
            maxLength={2000}
            style={{ flex: 1 }}
          />
          <button className="primary" type="submit" disabled={unavailable || busy || !draft.trim()}>
            {busy ? 'Asking…' : 'Ask'}
          </button>
        </form>
        {status && status.available && (
          <div className="hint mono">
            {status.model} · up to {status.messages_per_hour} messages/hour
          </div>
        )}
      </div>
    </div>
  )
}
