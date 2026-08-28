// The rail strip — a live schematic of the physical machine. Home dock at
// the left, one dock per node along the track, and the carriage animating to
// wherever rail/status last reported it. Clicking a dock arms a "send
// carriage" confirm; clicking a docked node's label opens that node.

import { useState } from 'react'
import { useApp } from '../store'
import { railGoto, railHome, railPatrolStart, railPatrolStop } from '../api'
import ConfirmButton from './ConfirmButton'

const HOME_POS = 4          // % along the track
const FIRST_DOCK = 22
const LAST_DOCK = 92

function dockPositions(nodeIds) {
  if (nodeIds.length === 1) return { [nodeIds[0]]: (FIRST_DOCK + LAST_DOCK) / 2 }
  const out = {}
  nodeIds.forEach((id, i) => {
    out[id] = FIRST_DOCK + (i * (LAST_DOCK - FIRST_DOCK)) / (nodeIds.length - 1)
  })
  return out
}

function visitAge(iso) {
  if (!iso) return 'not yet visited'
  const sec = (Date.now() - new Date(iso).getTime()) / 1000
  if (sec < 90) return `${Math.round(sec)}s ago`
  if (sec < 5400) return `${Math.round(sec / 60)}m ago`
  return `${Math.round(sec / 3600)}h ago`
}

export default function RailStrip({ onOpenNode }) {
  const { nodes, rail, canOperate, agentOnline, wsOpen } = useApp()
  const [pendingGoto, setPendingGoto] = useState(null)
  const [err, setErr] = useState('')

  const nodeIds = nodes.map((n) => n.id).sort()
  const docks = dockPositions(nodeIds)

  const state = rail ? rail.state : 'unknown'
  const railNode = rail ? rail.node_id : null
  const lastVisit = (rail && rail.last_visit) || {}

  let carriagePos = HOME_POS
  if ((state === 'moving' || state === 'docked') && railNode && docks[railNode] !== undefined) {
    carriagePos = docks[railNode]
  }

  async function send(fn, ...args) {
    setErr('')
    try { await fn(...args) } catch (e) { setErr(e.message) }
  }

  const stateBadge =
    state === 'docked' ? 'leaf' :
    state === 'moving' || state === 'homing' ? 'water' :
    state === 'fault' ? 'signal' : 'plain'

  return (
    <div className="railstrip">
      <div className="inner">
        <div className="head">
          <h3>Rail</h3>
          <span className={`badge ${stateBadge}`}>
            {state}{railNode ? ` @ ${railNode}` : ''}
          </span>
          {rail && rail.detail ? <span className="hint">{rail.detail}</span> : null}
          <span className="spacer" style={{ flex: 1 }} />
          {canOperate && (
            <div className="row">
              <ConfirmButton label="Home" onConfirm={() => send(railHome)} />
              <ConfirmButton label="Start patrol" onConfirm={() => send(railPatrolStart)} />
              <button onClick={() => send(railPatrolStop)}>Stop patrol</button>
            </div>
          )}
        </div>

        <div className="track">
          <button className="dockpt home" style={{ left: HOME_POS + '%' }}
                  onClick={() => canOperate && send(railHome)}
                  title="Home dock — click to re-home">
            <span className="pin" />
            <span className="lbl">home</span>
          </button>

          {nodeIds.map((id) => (
            <button key={id} className="dockpt" style={{ left: docks[id] + '%' }}
                    onClick={() => {
                      if (pendingGoto === id && canOperate) {
                        setPendingGoto(null)
                        send(railGoto, id)
                      } else if (canOperate) {
                        setPendingGoto(id)
                        setTimeout(() => setPendingGoto((p) => (p === id ? null : p)), 4000)
                      } else if (onOpenNode) {
                        onOpenNode(id)
                      }
                    }}
                    title={canOperate ? 'Click twice to send the carriage here' : 'Open node'}>
              <span className="pin" style={pendingGoto === id ? { borderColor: 'var(--clay)' } : undefined} />
              <span className="lbl">{pendingGoto === id ? `send to ${id}?` : id}</span>
              <span className="visit">{visitAge(lastVisit[id])}</span>
            </button>
          ))}

          <div className={`carriage ${state}`} style={{ left: carriagePos + '%' }}
               title={`carriage: ${state}`} />
        </div>

        {state === 'fault' && (
          <div className="notice signal">
            Rail fault — the carriage stopped itself and will not retry on its own.
            Check the hardware, then press Home to recover.
          </div>
        )}
        {err && <div className="err">{err}</div>}
        {agentOnline === false && (
          <div className="notice signal">Agent offline — the rail and every node are unreachable. Irrigation on the Pi continues on its own.</div>
        )}
        {!wsOpen && agentOnline !== false && (
          <div className="hint">Reconnecting live feed…</div>
        )}
      </div>
    </div>
  )
}
