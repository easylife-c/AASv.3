// History chart for one node. Rail metrics are sparse (one point per visit),
// so lines connect across the nulls between visits; the fixed moisture sensor
// charts as a 0/1 step so dry spells read as plateaus.

import { useMemo, useState } from 'react'
import {
  LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid,
} from 'recharts'

const METRICS = [
  { key: 'soil_moist', label: 'Soil moisture', unit: '%' },
  { key: 'soil_temp', label: 'Soil temperature', unit: '°C' },
  { key: 'moisture_num', label: 'Fixed sensor (1 = dry)', unit: '', step: true },
  { key: 'soil_ec', label: 'Soil EC', unit: 'µS/cm' },
  { key: 'soil_ph', label: 'Soil pH', unit: '' },
  { key: 'soil_n', label: 'Nitrogen', unit: 'mg/kg' },
  { key: 'soil_p', label: 'Phosphorus', unit: 'mg/kg' },
  { key: 'soil_k', label: 'Potassium', unit: 'mg/kg' },
  { key: 'air_temp', label: 'Air temperature', unit: '°C' },
  { key: 'air_rh', label: 'Air humidity', unit: '%' },
  { key: 'lux', label: 'Light', unit: 'lx' },
  { key: 'power_v', label: 'Supply voltage', unit: 'V' },
]

export default function MetricChart({ rows }) {
  const [metric, setMetric] = useState('soil_moist')
  const m = METRICS.find((x) => x.key === metric)

  const data = useMemo(() =>
    (rows || []).map((r) => ({
      ...r,
      moisture_num: r.moisture_dry === null || r.moisture_dry === undefined
        ? null : (r.moisture_dry ? 1 : 0),
      t: new Date(r.ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
    })), [rows])

  return (
    <div className="stack">
      <div className="row">
        <label htmlFor="metric">Metric</label>
        <select id="metric" value={metric} onChange={(e) => setMetric(e.target.value)}>
          {METRICS.map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}
        </select>
        {m.unit && <span className="hint">{m.unit}</span>}
      </div>
      <div style={{ width: '100%', height: 260 }}>
        <ResponsiveContainer>
          <LineChart data={data} margin={{ top: 6, right: 12, bottom: 0, left: -12 }}>
            <CartesianGrid stroke="var(--panel-2)" vertical={false} />
            <XAxis dataKey="t" tick={{ fontSize: 11, fontFamily: 'IBM Plex Mono' }}
                   stroke="var(--ink-faint)" minTickGap={40} />
            <YAxis tick={{ fontSize: 11, fontFamily: 'IBM Plex Mono' }}
                   stroke="var(--ink-faint)" width={54}
                   domain={m.step ? [0, 1] : ['auto', 'auto']} />
            <Tooltip contentStyle={{ fontFamily: 'IBM Plex Mono', fontSize: 12,
                     background: 'var(--panel)', border: '1px solid var(--line)',
                     borderRadius: 8 }} />
            <Line type={m.step ? 'stepAfter' : 'monotone'} dataKey={metric}
                  stroke="var(--leaf)" strokeWidth={2} dot={false}
                  connectNulls isAnimationActive={false} />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}
