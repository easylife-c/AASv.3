// Human-in-the-loop plant analysis. Upload a photo -> Gemini's findings
// appear as a pending card -> a person approves (choosing which plant's
// stored dimensions size the dose) or rejects. The model never doses anything.
import { useCallback, useEffect, useState } from 'react'
import { useApp } from '../store'
import { API, listAnalyses, analyzePhoto, capturePhoto, approveAnalysis, rejectAnalysis, listPlants } from '../api'
import ConfirmButton from '../components/ConfirmButton'

function AnalysisCard({ a, plants, canOperate, onChanged }) {
  const [plantId, setPlantId] = useState('')
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')

  // Analyses and plants load in parallel, so the card usually mounts before
  // the plant list arrives. Pick a default whenever the list changes, or the
  // select stays on '' and Approve is stuck disabled.
  useEffect(() => {
    setPlantId((cur) => {
      if (cur && plants.some((p) => String(p.id) === String(cur))) return cur
      return a.plant_id || (plants[0] && plants[0].id) || ''
    })
  }, [plants, a.plant_id])

  async function approve() {
    setErr(''); setMsg('')
    try {
      const res = await approveAnalysis(a.id, Number(plantId))
      const results = (res.ack && res.ack.result && res.ack.result.results) || []
      setMsg(results.length
        ? results.map((r) => r.ok ? `${r.pump}: ${r.delivered_ml} mL` : `${r.pump}: refused (${r.refused_by})`).join(' · ')
        : 'Approved and sent.')
      onChanged()
    } catch (e) { setErr(e.message) }
  }

  async function reject() {
    setErr('')
    try { await rejectAnalysis(a.id); onChanged() } catch (e) { setErr(e.message) }
  }

  const statusTone = a.status === 'pending' ? 'clay' : a.status === 'approved' ? 'leaf' : 'plain'

  return (
    <div className="card">
      <div className="analysis-card">
        <img src={`${API}/uploads/${a.image_path}`} alt={`Analysis ${a.id} photo`} />
        <div className="stack" style={{ flex: 1 }}>
          <div className="row">
            <strong>{a.species}</strong>
            <span className={`badge ${statusTone}`}>{a.status}</span>
            <span className="hint mono">{new Date(a.ts).toLocaleString()}</span>
          </div>
          <div className="row">
            {a.deficiencies.length
              ? a.deficiencies.map((d) => (
                  <span key={d} className="badge clay">
                    {d} deficient{a.probabilities[d] != null ? ` · ${a.probabilities[d]}%` : ''}
                  </span>))
              : <span className="badge leaf">no deficiencies detected</span>}
            {a.diseases.map((d) => <span key={d} className="badge signal">{d}</span>)}
          </div>
          {a.observations && <div className="hint">{a.observations}</div>}

          {a.status === 'pending' && canOperate && a.deficiencies.length > 0 && (
            plants.length ? (
              <div className="row">
                <label>Dose using plant</label>
                <select value={plantId} onChange={(e) => setPlantId(e.target.value)}>
                  {plants.map((p) => (
                    <option key={p.id} value={p.id}>{p.name} ({p.height_cm}×{p.width_cm} cm)</option>
                  ))}
                </select>
                <ConfirmButton className="primary" label="Approve & fertilize"
                  confirmLabel="Pump the computed doses now?"
                  onConfirm={approve} disabled={!plantId} />
                <button onClick={reject}>Reject</button>
              </div>
            ) : (
              // Doses are sized from a plant's stored dimensions, so there is
              // nothing to approve until this node has at least one plant.
              <div className="row">
                <span className="hint">
                  No plants registered on this node — add one on the Plants tab
                  first; its measured size is what sizes the dose.
                </span>
                <button onClick={reject}>Reject</button>
              </div>
            )
          )}
          {a.status === 'pending' && canOperate && a.deficiencies.length === 0 && (
            <div className="row">
              <span className="hint">Nothing to dose.</span>
              <button onClick={reject}>Dismiss</button>
            </div>
          )}
          {msg && <div className="notice leaf">{msg}</div>}
          {err && <div className="err">{err}</div>}
        </div>
      </div>
    </div>
  )
}

export default function AnalysisPage() {
  const { nodes, canOperate } = useApp()
  const [nodeId, setNodeId] = useState('')
  const [analyses, setAnalyses] = useState([])
  const [plants, setPlants] = useState([])
  const [file, setFile] = useState(null)
  const [busy, setBusy] = useState(false)
  const [capturing, setCapturing] = useState(false)
  const [note, setNote] = useState('')
  const [err, setErr] = useState('')

  useEffect(() => { if (!nodeId && nodes.length) setNodeId(nodes[0].id) }, [nodes, nodeId])

  const refresh = useCallback(() => {
    if (!nodeId) return
    listAnalyses(nodeId).then(setAnalyses).catch((e) => setErr(e.message))
    listPlants(nodeId).then(setPlants).catch((e) => setErr(e.message))
  }, [nodeId])
  useEffect(() => { refresh() }, [refresh])

  async function upload() {
    if (!file) return
    setBusy(true); setErr(''); setNote('')
    try {
      await analyzePhoto(nodeId, file)
      setFile(null)
      refresh()
    } catch (e) { setErr(e.message) }
    finally { setBusy(false) }
  }

  // Trigger the agent's own camera. The request travels backend -> MQTT ->
  // agent and back, so a failure can surface three ways: HTTP error, no ack
  // before the timeout, or an ack that says the agent refused. Report each
  // distinctly — "nothing happened" is the least useful thing to show an
  // operator standing in front of the rail.
  async function captureNow() {
    setCapturing(true); setErr(''); setNote('')
    try {
      const res = await capturePhoto(nodeId)
      if (res.status === 'timeout') {
        setErr('The agent did not answer in time. It may still be capturing — '
             + 'refresh in a moment; check the camera and the agent log if not.')
      } else if (res.ack && res.ack.ok === false) {
        setErr(`Agent refused the capture: ${res.ack.error}`)
      } else {
        const r = (res.ack && res.ack.result) || {}
        setNote(r.uploaded === false
          ? `Captured and archived on the Pi (${r.path}) — camera.upload is off, so there is no analysis.`
          : `Captured and analysed: ${r.species || 'unknown'}.`)
      }
      refresh()
    } catch (e) { setErr(e.message) }
    finally { setCapturing(false) }
  }

  return (
    <div className="page stack" style={{ gap: 16 }}>
      <div className="card stack">
        <div className="card-head">
          <h2>Plant analysis</h2>
          <div className="row">
            <label htmlFor="an">Node</label>
            <select id="an" value={nodeId} onChange={(e) => setNodeId(e.target.value)}>
              {nodes.map((n) => <option key={n.id} value={n.id}>{n.id}</option>)}
            </select>
          </div>
        </div>
        {canOperate ? (
          <>
            <div className="row">
              <button className="primary" onClick={captureNow} disabled={capturing || busy}>
                {capturing ? 'Capturing…' : '📷 Capture now'}
              </button>
              <span className="hint">
                Shoots the rig's camera for <strong>{nodeId}</strong> and analyses
                it — no rail visit needed. Takes a few seconds while Gemini answers.
              </span>
            </div>
            <div className="row">
              <input type="file" accept="image/jpeg,image/png,image/webp"
                     onChange={(e) => setFile(e.target.files[0] || null)} />
              <button onClick={upload} disabled={!file || busy || capturing}>
                {busy ? 'Analyzing…' : 'Analyze uploaded photo'}
              </button>
              <span className="hint">
                Findings are advisory — a person approves before anything pumps.
              </span>
            </div>
          </>
        ) : (
          <div className="hint">Viewer role — analyses are read-only.</div>
        )}
        {note && <div className="notice leaf">{note}</div>}
        {err && <div className="err">{err}</div>}
      </div>

      {analyses.map((a) => (
        <AnalysisCard key={a.id} a={a} plants={plants}
                      canOperate={canOperate} onChanged={refresh} />
      ))}
      {!analyses.length && (
        <div className="card"><div className="hint">
          No analyses yet for this node. Press <strong>Capture now</strong>,
          upload a leaf photo, or wait for the rail's next visit — with
          camera.enabled in the agent config, each visit posts a photo here
          automatically.
        </div></div>
      )}
    </div>
  )
}
