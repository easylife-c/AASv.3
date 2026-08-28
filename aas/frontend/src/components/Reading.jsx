// A single labeled telemetry value. Dashes when the rail hasn't visited yet.
export default function Reading({ k, v, unit, digits = 1, tone }) {
  const text = v === null || v === undefined ? '—'
    : typeof v === 'number' ? v.toFixed(digits) : String(v)
  return (
    <div className={tone ? `reading ${tone}` : "reading"}>
      <div className="k">{k}</div>
      <div className="v">{text}{v !== null && v !== undefined && unit ? <span className="u">{unit}</span> : null}</div>
    </div>
  )
}
