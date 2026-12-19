import { useState, type FormEvent, type ReactNode } from 'react'
import { ApiError } from './api'

export function Field(props: {
  label: string
  value: string
  onChange: (v: string) => void
  type?: string
  autoComplete?: string
  inputMode?: 'text' | 'tel' | 'email' | 'numeric' | 'decimal'
  required?: boolean
}) {
  return (
    <label className="field">
      <span>{props.label}</span>
      <input
        value={props.value}
        type={props.type ?? 'text'}
        autoComplete={props.autoComplete}
        inputMode={props.inputMode}
        required={props.required ?? true}
        onChange={(e) => props.onChange(e.target.value)}
      />
    </label>
  )
}

/** A form whose submit shows a busy state and the server's error message (api.py ErrorResponse). */
export function Form(props: { title: string; submit: string; onSubmit: () => Promise<void>; children: ReactNode; footer?: ReactNode }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function handle(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      await props.onSubmit()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Something went wrong.')
    } finally {
      setBusy(false)
    }
  }
  return (
    <form className="card" onSubmit={handle}>
      <h1>{props.title}</h1>
      {props.children}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <button type="submit" disabled={busy}>
        {busy ? 'Please wait…' : props.submit}
      </button>
      {props.footer}
    </form>
  )
}

export function LinkButton(props: { onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" className="link" onClick={props.onClick}>
      {props.children}
    </button>
  )
}
