// Admin views: agent runs with each order's reason (FR-6.3), every order (FR-6.2), flagged cases (FR-6.5).
import { useEffect, useRef, useState } from 'react'
import { api, ApiError, type AdminFlag, type AdminOrder, type AdminRun } from '../api'

function when(iso?: string) {
  return iso ? new Date(iso).toLocaleString() : ''
}

function OrderRow({ o }: { o: AdminOrder }) {
  return (
    <li>
      <div>
        <strong>{o.warehouse} → {o.shelter}</strong> <span className="tag">{o.status.replaceAll('_', ' ')}</span>
        {o.gpsUnverified && <span className="tag off">GPS unverified</span>}
        <div className="hint">
          {o.weightKg.toFixed(1)} kg · {o.bundles.map((b) => `${b.qty} × ${b.bundleId}`).join(', ')}
          {o.volunteer && ` · ${o.volunteer}`}
          {o.round && o.status === 'awaiting_volunteer' && ` · round ${o.round}`}
        </div>
        <div className="hint">{o.reason}</div>
      </div>
    </li>
  )
}

export function Runs() {
  const [runs, setRuns] = useState<AdminRun[]>([])
  const [open, setOpen] = useState<string | null>(null)
  const [orders, setOrders] = useState<AdminOrder[]>([])
  const [error, setError] = useState('')
  const openRef = useRef<string | null>(null) // a late answer for a run no longer open is dropped
  useEffect(() => {
    let live = true
    api.adminRuns().then((r) => live && setRuns(r.runs), (e: ApiError) => live && setError(e.message))
    return () => { live = false; openRef.current = null }
  }, [])
  function toggle(runId: string) {
    const next = open === runId ? null : runId
    setOpen(next)
    openRef.current = next
    setOrders([])
    if (!next) return
    api.adminRun(runId).then(
      (r) => { if (openRef.current === runId) { setOrders(r.orders); setError('') } },
      (e: ApiError) => { if (openRef.current === runId) setError(e.message) },
    )
  }
  return (
    <section className="card">
      <h1>Agent runs</h1>
      {error && <p className="error">{error}</p>}
      {runs.length === 0 && !error && <p className="hint">No runs yet.</p>}
      <ul className="list">
        {runs.map((r) => (
          <li key={r.runId} style={{ display: 'block' }}>
            <button type="button" className="secondary" aria-expanded={open === r.runId} onClick={() => toggle(r.runId)}>
              {when(r.startedAt)} · {r.trigger} · {r.status} · {r.orderCount} orders
            </button>
            {r.error && <p className="error">{r.error}</p>}
            {r.leftOut.length > 0 && <p className="hint">No volunteer can serve: {r.leftOut.join(', ')}</p>}
            {open === r.runId && (
              <ul className="list">
                {orders.map((o) => <OrderRow key={o.orderId} o={o} />)}
              </ul>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}

const STATUSES = ['', 'awaiting_volunteer', 'confirmed', 'trip_started', 'goods_given', 'completed', 'unassigned', 'expired', 'otp_flagged', 'unresolved', 'cancelled']

export function Orders() {
  const [status, setStatus] = useState('')
  const [orders, setOrders] = useState<AdminOrder[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    let live = true // a slower answer for the previous filter must not overwrite this one
    api.adminOrders(status || undefined).then(
      (r) => { if (live) { setOrders(r.orders); setError('') } },
      (e: ApiError) => live && setError(e.message),
    )
    return () => { live = false }
  }, [status])
  return (
    <section className="card">
      <h1>Orders</h1>
      <label>
        Status{' '}
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          {STATUSES.map((s) => <option key={s} value={s}>{s ? s.replaceAll('_', ' ') : 'all'}</option>)}
        </select>
      </label>
      {error && <p className="error">{error}</p>}
      {orders.length === 0 && !error && <p className="hint">No orders.</p>}
      <ul className="list">{orders.map((o) => <OrderRow key={o.orderId} o={o} />)}</ul>
    </section>
  )
}

const KIND: Record<string, string> = {
  otp_lockout: 'Delivery code locked', no_show: 'No-show', unassigned: 'No volunteer', unresolved: 'Unresolved goods',
  gps_unverified: 'GPS unverified', weight_estimate: 'Weight guessed', urgency_read: 'Urgency guessed',
}

export function Flags() {
  const [flags, setFlags] = useState<AdminFlag[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    let live = true
    api.adminFlags().then((r) => live && setFlags(r.flags), (e: ApiError) => live && setError(e.message))
    return () => { live = false }
  }, [])
  return (
    <section className="card">
      <h1>Flags</h1>
      {error && <p className="error">{error}</p>}
      {flags.length === 0 && !error && <p className="hint">Nothing needs attention.</p>}
      <ul className="list">
        {flags.map((f) => (
          <li key={f.kind + f.entityId}>
            <div>
              <strong>{KIND[f.kind] ?? f.kind}</strong> · {f.place}
              <div className="hint">{f.note} · {f.entityId}</div>
            </div>
          </li>
        ))}
      </ul>
    </section>
  )
}
