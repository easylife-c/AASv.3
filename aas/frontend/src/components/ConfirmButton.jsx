// Two-step confirm for anything that moves water, chemicals, or the carriage.
// First click arms it ("Confirm <label>?"), second click within 4s fires.
import { useEffect, useRef, useState } from 'react'

export default function ConfirmButton({ label, confirmLabel, onConfirm, className = '', disabled }) {
  const [arming, setArming] = useState(false)
  const [busy, setBusy] = useState(false)
  const timer = useRef(null)

  useEffect(() => () => clearTimeout(timer.current), [])

  async function click() {
    if (busy) return
    if (!arming) {
      setArming(true)
      timer.current = setTimeout(() => setArming(false), 4000)
      return
    }
    clearTimeout(timer.current)
    setArming(false)
    setBusy(true)
    try { await onConfirm() } finally { setBusy(false) }
  }

  return (
    <button
      className={arming ? 'confirming' : className}
      disabled={disabled || busy}
      onClick={click}
    >
      {busy ? 'Working…' : arming ? (confirmLabel || `Confirm ${label}?`) : label}
    </button>
  )
}
