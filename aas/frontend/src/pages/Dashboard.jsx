// Overview: one card per node (fixed moisture + last rail reading + tanks),
// weather advisory, live event feed. The rail strip lives above in App.
import { useEffect, useState } from 'react'
import { useApp } from '../store'
import { weather } from '../api'
import Reading from '../components/Reading'
import TankBar from '../components/TankBar'
import EventFeed from '../components/EventFeed'
import { orderTanks } from '../fluids'

function NodeCard({ node, live, onOpen }) {
  const t = live && live.telemetry
  const rail = t && t.rail
  const soil = rail && rail.soil
  const air = rail && rail.air
  const tanks = (live && live.tanks) || {}

  return (
    <div className="card stack">
      <div className="card-head">
        <div className="row">
          <span className={'dot ' + (node.online ? 'on' : node.online === false ? 'off' : 'unknown')} />
          <h2>{node.id}</h2>
        </div>
        <button onClick={() => onOpen(node.id)}>Open</button>
      </div>

      <div className="row">
        <span className={'badge ' + (t?.rail?.soil
            ? (t.rail.soil.moist < 35 ? 'clay' : 'water') : 'plain')}>
          {t?.rail?.soil ? `soil ${t.rail.soil.moist}%` : 'no soil data yet'}
        </span>
        {t && t.rail_age_sec !== null && t.rail_age_sec !== undefined && (
          // Don't call it "rail data" when the rail is parked and the Pi is
          // polling the probe on a timer — same field, different provenance.
          <span className="badge plain">
            {t?.rail?.source === 'probe_poll' ? 'probe' : 'rail'} data{' '}
            {t.rail_age_sec < 90 ? `${Math.round(t.rail_age_sec)}s`
                                 : `${Math.round(t.rail_age_sec / 60)}m`} old
          </span>
        )}
      </div>

      <div className="readings">
        <Reading k="Moist" v={soil ? soil.moist : null} unit="%" />
        <Reading k="pH" v={soil ? soil.ph : null} digits={2} />
        <Reading k="EC" v={soil ? soil.ec : null} unit="µS" digits={0} />
        <Reading k="N" v={soil ? soil.n : null} unit="mg/kg" digits={0} />
        <Reading k="P" v={soil ? soil.p : null} unit="mg/kg" digits={0} />
        <Reading k="K" v={soil ? soil.k : null} unit="mg/kg" digits={0} />
      </div>

      <div className="readings">
        <Reading k="Air °C" v={air ? air.temp : null} unit="°C" digits={1} />
        <Reading k="Humidity" v={air ? air.rh : null} unit="%" digits={0} />
        <Reading k="Light" v={t?.rail?.lux ?? null} unit="lx" digits={0} />
        <Reading k="VPD" v={t?.vpd_kpa ?? null} unit="kPa" digits={2}
                 tone={vpdTone(t?.vpd_kpa)} />
      </div>

      <div className="stack">
        {orderTanks(tanks).map((n) => (
          <TankBar key={n} name={n} ml={tanks[n]} />
        ))}
      </div>
    </div>
  )
}

// Colour the VPD tile by the durian comfort band: green in-band, amber outside.
function vpdTone(vpd) {
  if (vpd === null || vpd === undefined) return undefined
  if (vpd >= 0.4 && vpd <= 0.8) return 'leaf'   // ideal
  if (vpd < 0.4) return 'water'                  // too humid
  return 'clay'                                  // too dry / high demand
}


function WeatherCard() {
  const [w, setW] = useState(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    weather().then(setW).catch((e) => setErr(e.message))
    const id = setInterval(() => weather().then(setW).catch(() => {}), 15 * 60 * 1000)
    return () => clearInterval(id)
  }, [])

  return (
    <div className="card stack">
      <h3>Weather</h3>
      {err && <div className="err">{err}</div>}
      {!w && !err && <div className="hint">Loading forecast…</div>}
      {w && (
        <>
          <div className={'notice ' + (w.advisory.skip_irrigation ? 'clay' : 'leaf')}>
            {w.advisory.reason}
          </div>
          <div className="readings">
            {(w.daily || []).slice(0, 4).map((d) => (
              <div className="reading" key={d.date}>
                <div className="k">{d.date ? d.date.slice(5) : ''}</div>
                <div className="v">{d.temp_max != null ? Math.round(d.temp_max) : '—'}°
                  <span className="u">rain {d.rain_prob_max != null ? d.rain_prob_max : '—'}%</span>
                </div>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  )
}

export default function Dashboard({ onOpenNode }) {
  const { nodes, live } = useApp()
  return (
    <div className="page stack" style={{ gap: 16 }}>
      <div className="grid cols-2">
        {nodes.map((n) => (
          <NodeCard key={n.id} node={n} live={live[n.id]} onOpen={onOpenNode} />
        ))}
        {!nodes.length && (
          <div className="card">
            <div className="hint">
              No nodes yet. Start the agent — nodes register themselves the
              moment telemetry arrives.
            </div>
          </div>
        )}
      </div>
      <div className="grid cols-2">
        <WeatherCard />
        <div className="card">
          <h3 style={{ marginBottom: 10 }}>Live events</h3>
          <EventFeed />
        </div>
      </div>
    </div>
  )
}
