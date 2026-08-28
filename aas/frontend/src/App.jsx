// App shell. Auth gate -> top bar (identity + live-link status) -> the rail
// strip (always visible: it IS the machine) -> one of three views. Navigation
// is plain state — three views don't need a router dependency.

import { useState } from 'react'
import { useApp } from './store'
import { logout } from './api'
import Login from './pages/Login'
import Dashboard from './pages/Dashboard'
import NodePage from './pages/NodePage'
import PlantsPage from './pages/PlantsPage'
import AnalysisPage from './pages/AnalysisPage'
import RecommendationsPage from './pages/RecommendationsPage'
import AssistantPage from './pages/AssistantPage'
import RailStrip from './components/RailStrip'
import { useRecommendations } from './useRecommendations'

const TABS = [
  { id: 'overview', label: 'Overview' },
  // Second, not first: the Overview is the machine's state, which is what you
  // want on a wall display. This tab is the to-do list, and it carries a count
  // so you can see there is something to do without opening it.
  { id: 'recommendations', label: 'Recommendations' },
  { id: 'plants', label: 'Plants' },
  { id: 'analysis', label: 'Analysis' },
  { id: 'assistant', label: 'Assistant' },
]

export default function App() {
  const { user, authChecked, agentOnline, wsOpen } = useApp()
  const [tab, setTab] = useState('overview')
  const [openNode, setOpenNode] = useState(null) // node drill-down overrides tabs
  // Called once here, not inside the page, so the tab badge and the page share
  // one set of requests instead of each polling the same endpoints.
  const rec = useRecommendations()

  if (!authChecked) return null
  if (!user) return <Login />

  function goNode(id) {
    setOpenNode(id)
    setTab('overview')
  }

  const linkTone = agentOnline === false ? 'signal' : wsOpen ? 'leaf' : 'clay'
  const linkText = agentOnline === false ? 'agent offline'
    : wsOpen ? 'live' : 'reconnecting'

  return (
    <div>
      <header className="topbar">
        <div className="wordmark">
          <h1>AAS</h1>
          <span className="sub">orchard control</span>
        </div>
        <nav>
          {TABS.map((t) => (
            <button key={t.id}
                    className={tab === t.id && !openNode ? 'active' : ''}
                    onClick={() => { setTab(t.id); setOpenNode(null) }}>
              {t.label}
              {t.id === 'recommendations' && rec.actionCount > 0 && (
                <span className="tabcount">{rec.actionCount}</span>
              )}
            </button>
          ))}
          {openNode && <button className="active">{openNode}</button>}
        </nav>
        <span className="spacer" />
        <span className={`badge ${linkTone}`}>{linkText}</span>
        <span className="whoami">{user.username} · {user.role}</span>
        <button className="ghost" onClick={logout}>Sign out</button>
      </header>

      <RailStrip onOpenNode={goNode} />

      <main>
        {openNode ? (
          <div className="page stack" style={{ gap: 16 }}>
            <div className="row">
              <button onClick={() => setOpenNode(null)}>← All nodes</button>
              <h2>{openNode}</h2>
            </div>
            <NodePage nodeId={openNode} />
          </div>
        ) : tab === 'overview' ? (
          <Dashboard onOpenNode={goNode} />
        ) : tab === 'recommendations' ? (
          <RecommendationsPage rec={rec} onOpenAnalysis={() => setTab('analysis')} />
        ) : tab === 'assistant' ? (
          <AssistantPage />
        ) : tab === 'plants' ? (
          <PlantsPage />
        ) : (
          <AnalysisPage />
        )}
      </main>
    </div>
  )
}
