// One place to answer "what needs me?". Three things that were previously
// spread across tabs, per-node pages, and a scrolling event feed:
//   1. AI findings waiting on a human
//   2. Alarms
//   3. What the calendar is doing to fertigation
//
// This view decides nothing and doses nothing — every action links back to the
// page that owns it. It is a reading surface.

import { useApp } from '../store'

function ago(d) {
  const sec = (Date.now() - new Date(d).getTime()) / 1000
  if (sec < 90) return `${Math.round(sec)}s ago`
  if (sec < 5400) return `${Math.round(sec / 60)}m ago`
  if (sec < 172800) return `${Math.round(sec / 3600)}h ago`
  return `${Math.round(sec / 86400)}d ago`
}

function Section({ title, count, tone, children, hint }) {
  return (
    <div className="card stack">
      <div className="card-head">
        <div className="row">
          <h3>{title}</h3>
          {count > 0 && <span className={`badge ${tone}`}>{count}</span>}
        </div>
      </div>
      {hint && <div className="hint">{hint}</div>}
      {children}
    </div>
  )
}

function PendingApprovals({ rec, onOpenAnalysis }) {
  const { pendingActionable, pendingClear } = rec
  return (
    <Section title="Awaiting your approval" count={pendingActionable.length} tone="clay"
             hint="Gemini's findings never dose anything on their own. Each of these is a suggestion a person has to accept or reject.">
      {pendingActionable.length === 0 && (
        <div className="empty">Nothing waiting. Findings that suggest a deficiency appear here.</div>
      )}
      {pendingActionable.map((a) => (
        <div key={a.id} className="rec-item">
          <div className="stack" style={{ gap: 4, flex: 1 }}>
            <div className="row">
              <strong>{a.species || 'unknown'}</strong>
              <span className="badge plain">{a.node_id}</span>
              <span className="hint mono">{ago(a.ts)}</span>
            </div>
            <div className="row">
              {a.deficiencies.map((d) => (
                <span key={d} className="badge clay">
                  {d}{a.probabilities && a.probabilities[d] != null ? ` · ${a.probabilities[d]}%` : ''}
                </span>
              ))}
              {(a.diseases || []).map((d) => <span key={d} className="badge signal">{d}</span>)}
            </div>
            {a.observations && <div className="hint">{a.observations}</div>}
          </div>
          <button onClick={onOpenAnalysis}>Review</button>
        </div>
      ))}

      {pendingClear.length > 0 && (
        // Deliberately not counted above: the Analysis page hides the dose
        // controls when there are no deficiencies, so there is nothing to
        // approve. Shown so they are not invisible, but they are not "work".
        <div className="notice leaf">
          {pendingClear.length} more pending {pendingClear.length === 1 ? 'photo' : 'photos'} found
          no deficiencies — nothing to dose, no action needed.
        </div>
      )}
    </Section>
  )
}

function Alarms({ rec }) {
  const { alarms, stops, cmdErrors, windowHours } = rec
  return (
    <Section title={`Alarms · last ${windowHours}h`} count={alarms.length} tone="signal"
             hint="The agent raises an alarm and stops; it never retries its way out of a hardware fault. Nothing here clears itself — an entry stays until it ages out of the window.">
      {alarms.length === 0 && (
        <div className="empty">No alarms in the last {windowHours} hours.</div>
      )}
      {alarms.map((a) => (
        <div key={`${a.scope}|${a.code}`} className="rec-item">
          <div className="stack" style={{ gap: 4, flex: 1 }}>
            <div className="row">
              <span className="badge signal">{a.code}</span>
              <span className="badge plain">{a.scope}</span>
              <span className="hint mono">{ago(a.latest)}</span>
              {a.count > 1 && <span className="hint">×{a.count} in {windowHours}h</span>}
            </div>
            {a.detail && <div className="hint">{a.detail}</div>}
          </div>
        </div>
      ))}

      {(stops.length > 0 || cmdErrors.length > 0) && (
        <div className="hint rec-quiet">
          {stops.length > 0 && (
            // Every clean agent shutdown emits one of these per node, so a
            // restart looks like an incident if you don't say otherwise.
            <div>
              {stops.length} emergency-stop {stops.length === 1 ? 'event' : 'events'} in {windowHours}h
              (latest {ago(stops[0].ts)}) — the agent emits one per node on every
              normal shutdown, so restarts show up here. Only worth reading if you
              did not restart it.
            </div>
          )}
          {cmdErrors.length > 0 && (
            <div>
              {cmdErrors.length} rejected {cmdErrors.length === 1 ? 'command' : 'commands'}
              {' '}(latest {ago(cmdErrors[0].ts)}) — rail buttons return
              <span className="mono"> unknown_action</span> now that rail motion is retired.
            </div>
          )}
        </div>
      )}
    </Section>
  )
}

function SeasonNotice({ rec }) {
  const s = rec.season
  if (!s) {
    return (
      <Section title="Fertigation season" count={0} tone="plain">
        <div className="empty">Could not read the dosing calendar.</div>
      </Section>
    )
  }
  const active = Boolean(s.active)
  const mult = active ? s.multipliers : (s.next && s.next.multipliers) || {}
  const entries = Object.entries(mult)

  return (
    <Section title="Fertigation season" count={active ? 1 : 0} tone="water">
      <div className={'notice ' + (active ? 'clay' : 'leaf')}>
        {active ? (
          <><strong>{s.active}</strong> season is active. Every fertigation dose is
            being scaled before the safety clamp.</>
        ) : s.next ? (
          <>No seasonal adjustment today. <strong>{s.next.name}</strong> starts{' '}
            {s.next.starts} — in {s.next.days_away} days.</>
        ) : (
          <>No seasonal adjustment configured.</>
        )}
      </div>

      {entries.length > 0 && (
        <div className="readings">
          {entries.map(([nutrient, m]) => (
            <div className="reading" key={nutrient}>
              <div className="k">{nutrient}</div>
              <div className={'v ' + (m > 1 ? 'up' : m < 1 ? 'down' : '')}>
                ×{m}<span className="u">{m > 1 ? 'more' : m < 1 ? 'less' : 'same'}</span>
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="hint">
        Applies on top of canopy-scaled and fixed doses, the same way VPD layers
        on the irrigation schedule. The safety clamp is applied afterwards, so a
        multiplier can never push a dose past the maximum — and the agent still
        enforces daily caps, cooldowns, tank levels and stops independently.
      </div>

      {s.placeholder_numbers && (
        // The whole point of surfacing this: a person approving a fertigation
        // plan in November should know these figures were never signed off.
        <div className="notice signal">
          <strong>These multipliers are placeholders, not advisor figures.</strong>{' '}
          They came from a feature request so the mechanism could be built and
          tested. Replace the <span className="mono">SEASONS</span> table in
          <span className="mono"> agent/aas_agent/dosing.py</span> with real
          numbers{s.next && !active ? ` before ${s.next.starts}` : ''}, then run
          <span className="mono"> scripts/check_dosing_sync.py</span>.
        </div>
      )}
    </Section>
  )
}

export default function RecommendationsPage({ rec, onOpenAnalysis }) {
  const { agentOnline } = useApp()

  if (rec.loading) {
    return <div className="page stack"><div className="card"><div className="hint">Gathering…</div></div></div>
  }

  const quiet = rec.actionCount === 0

  return (
    <div className="page stack" style={{ gap: 16 }}>
      <div className="card stack">
        <div className="card-head">
          <h2>Recommendations</h2>
          <div className="row">
            <span className={`badge ${quiet ? 'leaf' : 'clay'}`}>
              {quiet ? 'nothing needs you' : `${rec.actionCount} need${rec.actionCount === 1 ? 's' : ''} attention`}
            </span>
            <button onClick={rec.refresh}>Refresh</button>
          </div>
        </div>
        {rec.err && <div className="err">{rec.err}</div>}
        {agentOnline === false && (
          <div className="notice signal">
            Agent is offline — this page shows the last stored state, not what the
            farm is doing now. Irrigation continues on the Pi regardless.
          </div>
        )}
      </div>

      <PendingApprovals rec={rec} onOpenAnalysis={onOpenAnalysis} />
      <div className="grid cols-2">
        <Alarms rec={rec} />
        <SeasonNotice rec={rec} />
      </div>
    </div>
  )
}
