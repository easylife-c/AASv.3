// Global store: auth + everything live. One WebSocket feeds the whole app;
// components read from context and re-render as the farm reports in.

import { createContext, useContext, useEffect, useRef, useState, useCallback } from 'react'
import { hasToken, me, listNodes, wsUrl } from './api'

const AppContext = createContext(null)
export const useApp = () => useContext(AppContext)

const MAX_FEED = 80

export function AppProvider({ children }) {
  const [user, setUser] = useState(null)
  const [authChecked, setAuthChecked] = useState(false)
  const [nodes, setNodes] = useState([])            // [{id, name, online, last_seen}]
  const [live, setLive] = useState({})              // nodeId -> {telemetry, tanks}
  const [rail, setRail] = useState(null)            // last rail/status payload
  const [agentOnline, setAgentOnline] = useState(null) // null = unknown yet
  const [wsOpen, setWsOpen] = useState(false)
  const [feed, setFeed] = useState([])              // rolling event feed
  const wsRef = useRef(null)

  const pushFeed = useCallback((entry) => {
    setFeed((prev) => [{ at: new Date(), ...entry }, ...prev].slice(0, MAX_FEED))
  }, [])

  // ---- auth bootstrap ------------------------------------------------------
  useEffect(() => {
    if (!hasToken()) { setAuthChecked(true); return }
    me().then((u) => setUser(u))
      .catch(() => {})
      .finally(() => setAuthChecked(true))
  }, [])

  const refreshNodes = useCallback(() => {
    listNodes().then(setNodes).catch(() => {})
  }, [])

  useEffect(() => { if (user) refreshNodes() }, [user, refreshNodes])

  // ---- websocket -------------------------------------------------------------
  useEffect(() => {
    if (!user) return
    let closed = false
    let retry = 1000

    function connect() {
      const ws = new WebSocket(wsUrl())
      wsRef.current = ws

      ws.onopen = () => { setWsOpen(true); retry = 1000 }

      ws.onmessage = (msg) => {
        let m
        try { m = JSON.parse(msg.data) } catch { return }

        if (m.type === 'init') {
          if (m.rail) setRail(m.rail)
          const next = {}
          for (const [nid, snap] of Object.entries(m.nodes || {})) {
            next[nid] = { telemetry: snap.telemetry, tanks: snap.tanks }
          }
          setLive((prev) => ({ ...next, ...prev }))
        } else if (m.type === 'telemetry') {
          setLive((prev) => ({
            ...prev,
            [m.node]: { ...(prev[m.node] || {}), telemetry: m.data },
          }))
        } else if (m.type === 'tanks') {
          setLive((prev) => ({
            ...prev,
            [m.node]: { ...(prev[m.node] || {}), tanks: m.data },
          }))
        } else if (m.type === 'event') {
          pushFeed({ scope: m.node, data: m.data })
        } else if (m.type === 'rail_status') {
          setRail(m.data)
        } else if (m.type === 'rail_event') {
          pushFeed({ scope: 'rail', data: m.data })
        } else if (m.type === 'agent_status') {
          setAgentOnline(m.online)
          pushFeed({ scope: 'agent', data: { type: m.online ? 'agent_online' : 'agent_offline' } })
          refreshNodes()
        }
      }

      ws.onclose = () => {
        setWsOpen(false)
        if (!closed) {
          setTimeout(connect, retry)
          retry = Math.min(retry * 2, 15000)
        }
      }
      ws.onerror = () => ws.close()
    }

    connect()
    return () => { closed = true; wsRef.current && wsRef.current.close() }
  }, [user, pushFeed, refreshNodes])

  const value = {
    user, setUser, authChecked,
    nodes, refreshNodes,
    live, rail, agentOnline, wsOpen,
    feed, pushFeed,
    canOperate: user && (user.role === 'operator' || user.role === 'admin'),
  }
  return <AppContext.Provider value={value}>{children}</AppContext.Provider>
}
