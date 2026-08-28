// Plant profiles — THE source of dimensions for every dose calculation.
// Fertilize flow: pick deficiencies -> preview the exact mL the agent will
// compute -> confirm -> real hardware ack per pump.
import { useCallback, useEffect, useState } from 'react'
import { useApp } from '../store'
import {
  listPlants, createPlant, updatePlant, deletePlant,
  fertilizePreview, fertilize,
} from '../api'
import ConfirmButton from '../components/ConfirmButton'
import { MACROS, MICROS } from '../fluids'

const EMPTY = { name: '', species: 'durian', height_cm: 100, width_cm: 100, growth_stage: 'vegetative', notes: '' }
const STAGES = ['seedling', 'vegetative', 'flowering', 'fruiting']

function FertilizeRow({ plant, onResult }) {
  const [defs, setDefs] = useState([])
  const [preview, setPreview] = useState(null)
  const [err, setErr] = useState('')

  function toggle(n) {
    setPreview(null)
    setDefs((d) => (d.includes(n) ? d.filter((x) => x !== n) : [...d, n]))
  }

  async function doPreview() {
    setErr('')
    try { setPreview(await fertilizePreview(plant.id, defs)) }
    catch (e) { setErr(e.message) }
  }

  async function execute() {
    setErr('')
    try {
      const res = await fertilize(plant.id, defs)
      onResult(res)
      setPreview(null); setDefs([])
    } catch (e) { setErr(e.message) }
  }

  return (
    <div className="stack">
      <div className="row">
        {/* Macros are canopy-scaled; micros are fixed small doses (see
            dosing.py). Water isn't listed — it's irrigation, not a deficiency. */}
        {MACROS.map((n) => (
          <label key={n} className="row" style={{ gap: 4 }}>
            <input type="checkbox" checked={defs.includes(n)} onChange={() => toggle(n)} /> {n}
          </label>
        ))}
        <span className="hint">·</span>
        {MICROS.map((n) => (
          <label key={n} className="row" style={{ gap: 4 }}>
            <input type="checkbox" checked={defs.includes(n)} onChange={() => toggle(n)} /> {n}
          </label>
        ))}
        <button disabled={!defs.length} onClick={doPreview}>Preview doses</button>
        {preview && (
          <ConfirmButton className="water"
            label={'Run: ' + preview.doses.map((d) => `${d.nutrient} ${d.amount_ml} mL`).join(', ')}
            confirmLabel="Pump these amounts now?"
            onConfirm={execute} />
        )}
      </div>
      {err && <div className="err">{err}</div>}
    </div>
  )
}

export default function PlantsPage() {
  const { nodes, canOperate } = useApp()
  const [nodeId, setNodeId] = useState('')
  const [plants, setPlants] = useState([])
  const [form, setForm] = useState(EMPTY)
  const [editing, setEditing] = useState(null)   // plant id being edited
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')

  useEffect(() => {
    if (!nodeId && nodes.length) setNodeId(nodes[0].id)
  }, [nodes, nodeId])

  const refresh = useCallback(() => {
    if (nodeId) listPlants(nodeId).then(setPlants).catch((e) => setErr(e.message))
  }, [nodeId])
  useEffect(() => { refresh() }, [refresh])

  function set(k, v) { setForm((f) => ({ ...f, [k]: v })) }

  async function save() {
    setErr(''); setMsg('')
    try {
      if (editing) await updatePlant(editing, form)
      else await createPlant(nodeId, form)
      setForm(EMPTY); setEditing(null); refresh()
      setMsg(editing ? 'Plant updated.' : 'Plant added.')
    } catch (e) { setErr(e.message) }
  }

  function fertResult(res) {
    const results = (res.ack && res.ack.result && res.ack.result.results) || []
    if (!results.length) { setMsg(res.status === 'timeout' ? 'Sent — waiting on hardware; check events.' : 'Sent.'); return }
    setMsg(results.map((r) =>
      r.ok ? `${r.pump}: delivered ${r.delivered_ml} mL` : `${r.pump}: refused (${r.refused_by})`
    ).join(' · '))
  }

  return (
    <div className="page stack" style={{ gap: 16 }}>
      <div className="card stack">
        <div className="card-head">
          <h2>Plants</h2>
          <div className="row">
            <label htmlFor="pn">Node</label>
            <select id="pn" value={nodeId} onChange={(e) => setNodeId(e.target.value)}>
              {nodes.map((n) => <option key={n.id} value={n.id}>{n.id}</option>)}
            </select>
          </div>
        </div>

        {msg && <div className="notice leaf">{msg}</div>}
        {err && <div className="err">{err}</div>}

        <table className="plain">
          <thead>
            <tr><th>Name</th><th>Species</th><th>H × W (cm)</th><th>Stage</th>
                {canOperate && <th>Fertilize</th>}{canOperate && <th></th>}</tr>
          </thead>
          <tbody>
            {plants.map((p) => (
              <tr key={p.id}>
                <td>{p.name}</td>
                <td>{p.species}</td>
                <td className="mono">{p.height_cm} × {p.width_cm}</td>
                <td>{p.growth_stage}</td>
                {canOperate && <td><FertilizeRow plant={p} onResult={fertResult} /></td>}
                {canOperate && (
                  <td className="row">
                    <button onClick={() => { setEditing(p.id); setForm({
                      name: p.name, species: p.species, height_cm: p.height_cm,
                      width_cm: p.width_cm, growth_stage: p.growth_stage, notes: p.notes || '' }) }}>
                      Edit
                    </button>
                    <ConfirmButton label="Delete" className="ghost"
                      confirmLabel={`Delete ${p.name}?`}
                      onConfirm={async () => { await deletePlant(p.id); refresh() }} />
                  </td>
                )}
              </tr>
            ))}
            {!plants.length && (
              <tr><td colSpan={6} className="hint">
                No plants on this node yet. Add one below — its measured size
                is what every dose calculation uses.
              </td></tr>
            )}
          </tbody>
        </table>
      </div>

      {canOperate && (
        <div className="card stack">
          <h3>{editing ? 'Edit plant' : 'Add plant'}</h3>
          <div className="row">
            <input placeholder="Name (e.g. D-01)" value={form.name}
                   onChange={(e) => set('name', e.target.value)} />
            <input placeholder="Species" value={form.species}
                   onChange={(e) => set('species', e.target.value)} />
            <label>H cm</label>
            <input type="number" min="5" max="2000" value={form.height_cm}
                   onChange={(e) => set('height_cm', Number(e.target.value))} style={{ width: 84 }} />
            <label>W cm</label>
            <input type="number" min="5" max="2000" value={form.width_cm}
                   onChange={(e) => set('width_cm', Number(e.target.value))} style={{ width: 84 }} />
            <select value={form.growth_stage} onChange={(e) => set('growth_stage', e.target.value)}>
              {STAGES.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            <button className="primary" onClick={save} disabled={!form.name}>
              {editing ? 'Save changes' : 'Add plant'}
            </button>
            {editing && <button className="ghost" onClick={() => { setEditing(null); setForm(EMPTY) }}>Cancel</button>}
          </div>
        </div>
      )}
    </div>
  )
}
