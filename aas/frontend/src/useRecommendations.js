// Gathers everything the Recommendations view shows, from endpoints that
// already existed. Called ONCE in App so the tab badge and the page share a
// single fetch rather than double-polling.
//
// Sources (only /api/season is new — see its comment in api.js):
//   pending analyses -> GET /api/nodes/{id}/analyses   (fanned out per node)
//   alarms           -> GET /api/nodes/{id}/events     (fanned out per node)
//   season           -> GET /api/season
//
// The WebSocket feed is used as a SIGNAL, not a second data source: when a
// live alarm arrives we re-fetch. Merging the two streams directly would mean
// de-duplicating the same event in two different shapes, which is a bug
// waiting to happen for no gain at this scale.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useApp } from './store'
import { listAnalyses, eventHistory, season as fetchSeason } from './api'

const ALARM_WINDOW_HOURS = 24
const POLL_MS = 60_000
// The rail is not a node, but it owns a topic and stores events under this id.
const EXTRA_EVENT_SCOPES = ['rail']

export function useRecommendations() {
  const { nodes, feed, user } = useApp()
  const [analyses, setAnalyses] = useState([])
  const [events, setEvents] = useState([])
  const [seasonInfo, setSeasonInfo] = useState(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  const timer = useRef(null)

  const nodeIds = useMemo(() => nodes.map((n) => n.id), [nodes])
  const nodeKey = nodeIds.join(',')

  const refresh = useCallback(async () => {
    if (!user || !nodeIds.length) { setLoading(false); return }
    setErr('')
    const scopes = [...nodeIds, ...EXTRA_EVENT_SCOPES]
    try {
      // allSettled, not all: one node erroring must not blank the whole view.
      const [aRes, eRes, sRes] = await Promise.all([
        Promise.allSettled(nodeIds.map((id) => listAnalyses(id))),
        Promise.allSettled(scopes.map((id) => eventHistory(id, ALARM_WINDOW_HOURS, 300))),
        fetchSeason().catch(() => null),
      ])

      const a = []
      aRes.forEach((r, i) => {
        if (r.status === 'fulfilled') {
          for (const row of r.value || []) a.push({ ...row, node_id: row.node_id || nodeIds[i] })
        }
      })
      const e = []
      eRes.forEach((r, i) => {
        if (r.status === 'fulfilled') {
          for (const row of r.value || []) e.push({ ...row, scope: scopes[i] })
        }
      })
      const failed = [...aRes, ...eRes].filter((r) => r.status === 'rejected')
      if (failed.length) setErr(`${failed.length} request(s) failed — list may be incomplete.`)

      setAnalyses(a)
      setEvents(e)
      setSeasonInfo(sRes)
    } catch (ex) {
      setErr(ex.message)
    } finally {
      setLoading(false)
    }
  }, [user, nodeKey])  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { refresh() }, [refresh])

  useEffect(() => {
    const id = setInterval(refresh, POLL_MS)
    return () => clearInterval(id)
  }, [refresh])

  // A live alarm should not wait up to a minute to appear. Re-fetch shortly
  // after one lands, giving the backend time to have written it.
  const newest = feed[0]
  useEffect(() => {
    if (!newest) return
    const t = newest.data && newest.data.type
    if (t !== 'alarm' && t !== 'emergency_stop' && t !== 'cmd_error') return
    clearTimeout(timer.current)
    timer.current = setTimeout(refresh, 1500)
    return () => clearTimeout(timer.current)
  }, [newest, refresh])

  // ---- derived ---------------------------------------------------------------
  // A pending analysis with no deficiencies has nothing to approve — the
  // Analysis page hides the dose controls for exactly that case. Counting it
  // as work would make the badge cry wolf, so it is reported separately.
  const pendingActionable = useMemo(
    () => analyses
      .filter((a) => a.status === 'pending' && (a.deficiencies || []).length > 0)
      .sort((x, y) => new Date(y.ts) - new Date(x.ts)),
    [analyses])

  const pendingClear = useMemo(
    () => analyses.filter((a) => a.status === 'pending' && !(a.deficiencies || []).length),
    [analyses])

  // Alarms proper: type "alarm" carries a code and a human-written detail.
  // Grouped by scope+code because a flapping sensor otherwise floods the view
  // with the same line; the count carries the repetition instead.
  const alarms = useMemo(() => {
    const groups = new Map()
    for (const ev of events) {
      if (ev.type !== 'alarm') continue
      const code = (ev.payload && ev.payload.code) || 'unknown'
      const key = `${ev.scope}|${code}`
      const at = new Date(ev.ts)
      const g = groups.get(key)
      if (!g) {
        groups.set(key, { scope: ev.scope, code, count: 1, latest: at,
                          detail: (ev.payload && ev.payload.detail) || '' })
      } else {
        g.count += 1
        if (at > g.latest) { g.latest = at; g.detail = (ev.payload && ev.payload.detail) || g.detail }
      }
    }
    return [...groups.values()].sort((a, b) => b.latest - a.latest)
  }, [events])

  // Emergency stops are emitted by the agent's NORMAL shutdown path, so a
  // routine restart produces one per node. Surfacing them beside real alarms
  // would train people to ignore the panel. Counted, not alarmed.
  const stops = useMemo(
    () => events.filter((e) => e.type === 'emergency_stop')
                .sort((a, b) => new Date(b.ts) - new Date(a.ts)),
    [events])

  const cmdErrors = useMemo(
    () => events.filter((e) => e.type === 'cmd_error')
                .sort((a, b) => new Date(b.ts) - new Date(a.ts)),
    [events])

  return {
    loading, err, refresh,
    pendingActionable, pendingClear,
    alarms, stops, cmdErrors,
    season: seasonInfo,
    windowHours: ALARM_WINDOW_HOURS,
    // What the tab badge counts: things a human is actually being asked to do.
    actionCount: pendingActionable.length + alarms.length,
  }
}
