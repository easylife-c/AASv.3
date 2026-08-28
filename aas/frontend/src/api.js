// API client. One named function per backend endpoint — components never
// build URLs. Every request carries the JWT from localStorage; a 401 clears
// it and reloads to the login screen.

// Relative by default: Caddy serves this dashboard AND proxies /api, /ws and
// /uploads to the backend, so an empty base means "same origin as this page".
// The build then works at ANY public hostname with no rebuild, and the
// dashboard never makes a cross-origin request at all.
//
// In `npm run dev` the Vite dev server proxies those same paths (see
// vite.config.js), so relative works there too. Set VITE_API_URL only if the
// API genuinely lives on a different origin — and note Vite bakes it in at
// BUILD time from frontend/.env, which is how it silently overrode this line
// before.
export const API = import.meta.env.VITE_API_URL || ''

export function wsUrl() {
  if (API) return API.replace(/^http/, 'ws') + '/ws'
  // Relative: follow the page's own scheme and host, so https -> wss.
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}/ws`
}

function token() {
  return localStorage.getItem('aas_token')
}

async function request(path, { method = 'GET', body, formData } = {}) {
  const headers = {}
  const t = token()
  if (t) headers['Authorization'] = `Bearer ${t}`
  if (body !== undefined && !formData) headers['Content-Type'] = 'application/json'

  const res = await fetch(API + path, {
    method,
    headers,
    body: formData ? formData : body !== undefined ? JSON.stringify(body) : undefined,
  })

  if (res.status === 401 && t) {
    localStorage.removeItem('aas_token')
    window.location.reload()
    return
  }
  if (!res.ok) {
    let detail = `${res.status}`
    try {
      const err = await res.json()
      detail = typeof err.detail === 'string' ? err.detail : JSON.stringify(err.detail)
    } catch { /* keep status code */ }
    throw new Error(detail)
  }
  if (res.status === 204) return null
  return res.json()
}

// ---- auth -------------------------------------------------------------
export async function login(username, password) {
  const res = await fetch(API + '/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ username, password }),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Sign-in failed')
  }
  const data = await res.json()
  localStorage.setItem('aas_token', data.access_token)
  return data
}

export const registerFirstAdmin = (username, password) =>
  request('/api/auth/register', { method: 'POST', body: { username, password } })

export const me = () => request('/api/auth/me')

export function logout() {
  localStorage.removeItem('aas_token')
  window.location.reload()
}

export const hasToken = () => Boolean(token())

// ---- nodes / telemetry ------------------------------------------------
export const listNodes = () => request('/api/nodes')
export const nodeLive = (id) => request(`/api/nodes/${id}/live`)
export const telemetryHistory = (id, hours = 6, maxPoints = 500) =>
  request(`/api/nodes/${id}/telemetry?hours=${hours}&max_points=${maxPoints}`)
export const eventHistory = (id, hours = 24, limit = 100) =>
  request(`/api/nodes/${id}/events?hours=${hours}&limit=${limit}`)

// ---- control ------------------------------------------------------------
export const dose = (nodeId, pump, ml) =>
  request(`/api/nodes/${nodeId}/dose`, { method: 'POST', body: { pump, ml, reason: 'manual' } })
export const setTank = (nodeId, nutrient, level_ml) =>
  request(`/api/nodes/${nodeId}/tank`, { method: 'POST', body: { nutrient, level_ml } })
export const stopNode = (nodeId) => request(`/api/nodes/${nodeId}/stop`, { method: 'POST' })
export const resumeNode = (nodeId) => request(`/api/nodes/${nodeId}/resume`, { method: 'POST' })

// ---- plants --------------------------------------------------------------
export const listPlants = (nodeId) => request(`/api/nodes/${nodeId}/plants`)
export const createPlant = (nodeId, plant) =>
  request(`/api/nodes/${nodeId}/plants`, { method: 'POST', body: plant })
export const updatePlant = (plantId, plant) =>
  request(`/api/plants/${plantId}`, { method: 'PUT', body: plant })
export const deletePlant = (plantId) =>
  request(`/api/plants/${plantId}`, { method: 'DELETE' })
export const fertilizePreview = (plantId, deficiencies) =>
  request(`/api/plants/${plantId}/fertilize/preview`,
    { method: 'POST', body: { plant_id: plantId, deficiencies } })
export const fertilize = (plantId, deficiencies) =>
  request(`/api/plants/${plantId}/fertilize`,
    { method: 'POST', body: { plant_id: plantId, deficiencies } })

// ---- analysis ---------------------------------------------------------------
export const analyzePhoto = (nodeId, file, plantId) => {
  const fd = new FormData()
  fd.append('file', file)
  if (plantId) fd.append('plant_id', plantId)
  return request(`/api/nodes/${nodeId}/analyze`, { method: 'POST', formData: fd })
}
// Shoot the node's camera now instead of uploading a file. Resolves only
// once the agent has captured, uploaded and Gemini has answered, so the
// caller can refresh straight into the new pending card.
export const capturePhoto = (nodeId) =>
  request(`/api/nodes/${nodeId}/capture`, { method: 'POST' })
export const listAnalyses = (nodeId) => request(`/api/nodes/${nodeId}/analyses`)
export const approveAnalysis = (analysisId, plantId) =>
  request(`/api/analyses/${analysisId}/approve`,
    { method: 'POST', body: { plant_id: plantId } })
export const rejectAnalysis = (analysisId) =>
  request(`/api/analyses/${analysisId}/reject`, { method: 'POST' })

// ---- assistant --------------------------------------------------------------
// Read-only Q&A grounded in this farm's own data. The backend assembles the
// context; nothing here can cause an action.
export const assistantStatus = () => request('/api/assistant/status')
export const assistantChat = (messages, historyHours = 24) =>
  request('/api/assistant/chat',
    { method: 'POST', body: { messages, history_hours: historyHours } })

// ---- dosing calendar --------------------------------------------------------
// The seasonal fertigation layer as it stands today. The season table lives in
// the dosing engine (mirrored agent/backend); this is the only way to read it
// from the browser, deliberately — a third copy in JS would drift.
export const season = () => request('/api/season')

// ---- rail -------------------------------------------------------------------
export const railStatus = () => request('/api/rail/status')
export const railGoto = (nodeId) =>
  request('/api/rail/goto', { method: 'POST', body: { node_id: nodeId } })
export const railPatrolStart = (dwell_sec, interval_sec) =>
  request('/api/rail/patrol/start', { method: 'POST', body: { dwell_sec, interval_sec } })
export const railPatrolStop = () => request('/api/rail/patrol/stop', { method: 'POST' })
export const railHome = () => request('/api/rail/home', { method: 'POST' })

// ---- weather / misc -----------------------------------------------------------
export const weather = () => request('/api/weather')
export const health = () => request('/api/health')
