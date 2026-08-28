// One nutrient tank as a horizontal bar. Below 15% turns red — that's the
// "refill before the next fertigation cycle" signal.
export default function TankBar({ name, ml, capacity = 1000 }) {
  const pct = Math.max(0, Math.min(100, (ml / capacity) * 100))
  return (
    <div className="tank">
      <span className="name">{name}</span>
      <div className="bar">
        <div className={'fill' + (pct < 15 ? ' low' : '')} style={{ width: pct + '%' }} />
      </div>
      <span className="ml">{Math.round(ml)} mL</span>
    </div>
  )
}
