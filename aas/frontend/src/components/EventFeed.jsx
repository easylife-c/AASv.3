// Rolling live feed from the WebSocket. Newest first; fills as the farm acts.
import { useApp } from '../store'

function describe(data) {
  const t = data.type
  if (t === 'dose_result') {
    return data.ok
      ? `dosed ${data.delivered_ml} mL via ${data.pump} (${data.reason})`
      : `dose refused: ${data.pump} — ${data.refused_by}`
  }
  if (t === 'alarm') return `ALARM ${data.code}: ${data.detail}`
  if (t === 'emergency_stop') return 'emergency stop — pumps off'
  if (t === 'cmd_ack') return `${data.action} ${data.ok ? 'acknowledged' : 'failed: ' + (data.error || '')}`
  if (t === 'cmd_error') return `${data.action} failed: ${data.error}`
  if (t === 'photo_captured') return `photo captured at ${data.node_id}`
  if (t === 'agent_online') return 'agent online'
  if (t === 'agent_offline') return 'agent OFFLINE — nodes and rail unreachable'
  return t || 'event'
}

function tone(data) {
  const t = data.type
  if (t === 'alarm' || t === 'emergency_stop' || t === 'agent_offline') return 'signal'
  if (t === 'dose_result' && !data.ok) return 'clay'
  return null
}

export default function EventFeed() {
  const { feed } = useApp()
  if (!feed.length) {
    return <div className="feed"><div className="empty">Quiet so far. Events appear here as the farm acts — doses, alarms, rail moves.</div></div>
  }
  return (
    <div className="feed">
      {feed.map((e, i) => (
        <div key={i} className="item">
          <span className="t">{e.at.toLocaleTimeString()}</span>
          <span className="scope">{e.scope}</span>
          <span className={tone(e.data) ? `badge ${tone(e.data)}` : ''}>{describe(e.data)}</span>
        </div>
      ))}
    </div>
  )
}
