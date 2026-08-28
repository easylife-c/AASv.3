// One node in depth: history charts, manual dose (operator+), tank refill,
// per-node emergency stop/resume. The dose response shows the agent's REAL
// ack — delivered volume or the exact refusal reason.
import { useCallback, useEffect, useState } from 'react'
import { useApp } from '../store'
import { telemetryHistory, eventHistory, dose, setTank, stopNode, resumeNode } from '../api'
import MetricChart from '../components/MetricChart'
import TankBar from '../components/TankBar'
import ConfirmButton from '../components/ConfirmButton'
import Reading from '../components/Reading'
import { FLUIDS, NUTRIENTS, orderTanks } from '../fluids'

function ageLabel(sec) {
  if (sec === null || sec === undefined) return null
  if (sec < 90) return `${Math.round(sec)}s ago`
  if (sec < 5400) return `${Math.round(sec / 60)}m ago`
  return `${(sec / 3600).toFixed(1)}h ago`
}

// Where the soil numbers came from. "probe_poll" means the Pi is reading the
// RS485 probe on a timer wherever it physically sits — no dock cycle happened,
// so the reading belongs to this node only if the probe is in THIS pot.
function sourceBadge(source) {
  if (source === 'probe_poll') return { cls: 'water', text: 'probe (no rail visit)' }
  if (source === 'rail') return { cls: 'leaf', text: 'rail visit' }
  return null
}

function ackSummary(res) {
  if (!res) return ''
  if (res.status === 'timeout') return 'Sent, but no hardware confirmation within the wait window — check events.'
  if (res.status === 'sent') return 'Sent.'
  const r = res.ack && res.ack.result
  if (res.ack && res.ack.ok === false) return `Failed: ${res.ack.error}`
  if (r && r.ok === false) return `Refused: ${r.refused_by}`
  if (r && r.ok) return `Delivered ${r.delivered_ml} mL via ${r.pump}.`
  return 'Acknowledged.'
}

export default function NodePage({ nodeId }) {
  const { live, canOperate, feed } = useApp()
  const [hours, setHours] = useState(6)
  const [rows, setRows] = useState([])
  const [events, setEvents] = useState([])
  const [pump, setPump] = useState('water')
  const [ml, setMl] = useState(100)
  const [tankN, setTankN] = useState('N')
  const [tankMl, setTankMl] = useState(1000)
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')

  const refresh = useCallback(() => {
    telemetryHistory(nodeId, hours).then(setRows).catch((e) => setErr(e.message))
    eventHistory(nodeId).then(setEvents).catch(() => {})
  }, [nodeId, hours])

  useEffect(() => { refresh() }, [refresh])
  // refresh history when a new event for this node arrives on the live feed
  useEffect(() => {
    if (feed.length && feed[0].scope === nodeId) refresh()
  }, [feed, nodeId, refresh])

  const tanks = (live[nodeId] && live[nodeId].tanks) || {}
  const telem = (live[nodeId] && live[nodeId].telemetry) || null
  const soil = telem && telem.rail && telem.rail.soil
  const air = telem && telem.rail && telem.rail.air
  const src = sourceBadge(telem && telem.rail && telem.rail.source)
  const age = ageLabel(telem && telem.rail_age_sec)

  async function run(fn, okMsg) {
    setMsg(''); setErr('')
    try {
      const res = await fn()
      setMsg(okMsg ? okMsg : ackSummary(res))
    } catch (e) { setErr(e.message) }
  }

  return (
    <div className="page stack" style={{ gap: 16 }}>
      <div className="card stack">
        <div className="card-head">
          <h2>{nodeId} — live sensors</h2>
          <div className="row">
            {src && <span className={'badge ' + src.cls}>{src.text}</span>}
            {age && <span className="badge plain">{age}</span>}
          </div>
        </div>
        {!soil && !air && (
          <div className="hint">
            No sensor data yet. The agent publishes telemetry every 15 s — if this
            stays empty, check that the agent is running and that either the rail
            has visited this node or probe_poll is pointed at it in config.yaml.
          </div>
        )}
        {(soil || air) && (
          <>
            <div className="readings">
              <Reading k="Moist" v={soil ? soil.moist : null} unit="%" />
              <Reading k="Soil °C" v={soil ? soil.temp : null} unit="°C" />
              <Reading k="pH" v={soil ? soil.ph : null} digits={2} />
              <Reading k="EC" v={soil ? soil.ec : null} unit="µS" digits={0} />
            </div>
            <div className="readings">
              <Reading k="N" v={soil ? soil.n : null} unit="mg/kg" digits={0} />
              <Reading k="P" v={soil ? soil.p : null} unit="mg/kg" digits={0} />
              <Reading k="K" v={soil ? soil.k : null} unit="mg/kg" digits={0} />
              <Reading k="VPD" v={telem ? telem.vpd_kpa : null} unit="kPa" digits={2} />
            </div>
            <div className="readings">
              <Reading k="Air °C" v={air ? air.temp : null} unit="°C" />
              <Reading k="Humidity" v={air ? air.rh : null} unit="%" digits={0} />
              <Reading k="Light" v={telem && telem.rail ? telem.rail.lux : null}
                       unit="lx" digits={0} />
            </div>
            {src && src.cls === 'water' && !air && (
              <div className="hint">
                Soil is read straight off the RS485 probe. Air, light, and VPD
                come from the carriage's SHT31/BH1750 — blank means the Arduino
                isn't answering the read-only #SENSE poll (not connected, or
                running firmware older than the one in this repo).
              </div>
            )}
          </>
        )}
      </div>

      <div className="card stack">
        <div className="card-head">
          <h2>{nodeId} — history</h2>
          <div className="row">
            <label htmlFor="hours">Window</label>
            <select id="hours" value={hours} onChange={(e) => setHours(Number(e.target.value))}>
              <option value={1}>1 h</option>
              <option value={6}>6 h</option>
              <option value={24}>24 h</option>
              <option value={168}>7 d</option>
            </select>
          </div>
        </div>
        <MetricChart rows={rows} />
      </div>

      <div className="grid cols-2">
        <div className="card stack">
          <h3>Tanks</h3>
          {orderTanks(tanks).map((n) => (
            <TankBar key={n} name={n} ml={tanks[n]} />
          ))}
          {canOperate && (
            <div className="row">
              <select value={tankN} onChange={(e) => setTankN(e.target.value)}
                      aria-label="Tank">
                {NUTRIENTS.map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
              <input type="number" min="0" max="100000" value={tankMl}
                     onChange={(e) => setTankMl(Number(e.target.value))}
                     aria-label="New level (mL)" style={{ width: 110 }} />
              <ConfirmButton label="Set level"
                onConfirm={() => run(() => setTank(nodeId, tankN, tankMl), `${tankN} tank set to ${tankMl} mL.`)} />
              <span className="hint">after a physical refill</span>
            </div>
          )}
        </div>

        <div className="card stack">
          <h3>Manual control</h3>
          {!canOperate && <div className="hint">Viewer role — controls are read-only. Ask an admin for operator access.</div>}
          {canOperate && (
            <>
              <div className="row">
                <select value={pump} onChange={(e) => setPump(e.target.value)} aria-label="Pump">
                  {FLUIDS.map((p) => <option key={p} value={p}>{p}</option>)}
                </select>
                <input type="number" min="1" max="500" value={ml}
                       onChange={(e) => setMl(Number(e.target.value))}
                       aria-label="Volume (mL)" style={{ width: 90 }} />
                <ConfirmButton label={`Dose ${ml} mL`} className="water"
                  confirmLabel={`Pump ${ml} mL of ${pump}?`}
                  onConfirm={() => run(() => dose(nodeId, pump, ml))} />
              </div>
              <div className="row">
                <ConfirmButton label="Stop pumps" className="danger"
                  confirmLabel="Stop this node's pumps?"
                  onConfirm={() => run(() => stopNode(nodeId), 'Emergency stop — this node refuses all doses until resumed.')} />
                <button onClick={() => run(() => resumeNode(nodeId), 'Resumed. Alarms cleared.')}>Resume</button>
              </div>
            </>
          )}
          {msg && <div className="notice leaf">{msg}</div>}
          {err && <div className="err">{err}</div>}
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginBottom: 10 }}>Recent events (24 h)</h3>
        {!events.length && <div className="hint">Nothing in the last 24 hours.</div>}
        {events.length > 0 && (
          <table className="plain">
            <thead><tr><th>Time</th><th>Type</th><th>Detail</th></tr></thead>
            <tbody>
              {events.map((e) => (
                <tr key={e.id}>
                  <td className="mono">{new Date(e.ts).toLocaleString()}</td>
                  <td className="mono">{e.type}</td>
                  <td className="mono" style={{ fontSize: 12 }}>
                    {JSON.stringify(e.payload).slice(0, 140)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  )
}
