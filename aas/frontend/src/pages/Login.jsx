// Sign in, or create the very first admin account (backend allows exactly one
// unauthenticated register when the user table is empty).
import { useState } from 'react'
import { login, registerFirstAdmin, me } from '../api'
import { useApp } from '../store'

export default function Login() {
  const { setUser } = useApp()
  const [mode, setMode] = useState('login')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit() {
    setErr(''); setBusy(true)
    try {
      if (mode === 'register') await registerFirstAdmin(username, password)
      await login(username, password)
      setUser(await me())
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="login-wrap">
      <div className="card login-card stack">
        <div>
          <h1>AAS</h1>
          <div className="hint">orchard control</div>
        </div>
        <label htmlFor="u">Username</label>
        <input id="u" value={username} onChange={(e) => setUsername(e.target.value)}
               autoComplete="username" />
        <label htmlFor="p">Password</label>
        <input id="p" type="password" value={password}
               onChange={(e) => setPassword(e.target.value)}
               onKeyDown={(e) => e.key === 'Enter' && submit()}
               autoComplete="current-password" />
        {err && <div className="err">{err}</div>}
        <button className="primary" onClick={submit} disabled={busy || !username || !password}>
          {mode === 'login' ? 'Sign in' : 'Create first admin'}
        </button>
        <button className="ghost" onClick={() => { setMode(mode === 'login' ? 'register' : 'login'); setErr('') }}>
          {mode === 'login' ? 'First time? Create the admin account' : 'Back to sign in'}
        </button>
      </div>
    </div>
  )
}
