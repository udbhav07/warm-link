// Admin views: agent runs with each order's reason (FR-6.3), every order (FR-6.2), flagged cases (FR-6.5).
import { useEffect, useRef, useState } from 'react'
import { api, ApiError, type AdminFlag, type AdminOrder, type AdminRun } from '../api'

function when(iso?: string) {
  return iso ? new Date(iso).toLocaleString() : ''
}

const ENDED = ['completed', 'unassigned', 'expired', 'cancelled', 'returned', 'lost', 'unresolved']

/** FR-6.5: cancel needs a reason; Unresolved goods can only be marked lost. */
function OrderActions({ o, onChange }: { o: AdminOrder; onChange: (o: AdminOrder) => void }) {
  const [reason, setReason] = useState('')
  const [asking, setAsking] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function act(fn: () => Promise<AdminOrder>) {
    setBusy(true)
    setError('')
    try {
      onChange(await fn())
      setAsking(false)
    } catch (e) {
      setError((e as ApiError).message)
    } finally {
      setBusy(false)
    }
  }
  if (o.status === 'unresolved')
    return (
      <div>
        <button type="button" className="secondary" disabled={busy} onClick={() => confirm('Mark these goods lost? This cannot be undone.') && act(() => api.adminMarkLost(o.orderId))}>
          Mark goods lost
        </button>
        {error && <p className="error">{error}</p>}
      </div>
    )
  if (ENDED.includes(o.status)) return null
  if (!asking)
    return (
      <button type="button" className="secondary" onClick={() => setAsking(true)}>
        Cancel delivery
      </button>
    )
  return (
    <form onSubmit={(e) => { e.preventDefault(); act(() => api.adminCancel(o.orderId, reason.trim())) }}>
      <label>
        Reason <input value={reason} maxLength={300} required onChange={(e) => setReason(e.target.value)} />
      </label>
      <button type="submit" disabled={busy || !reason.trim()}>Confirm cancel</button>{' '}
      <button type="button" className="secondary" onClick={() => setAsking(false)}>Keep</button>
      {error && <p className="error">{error}</p>}
    </form>
  )
}

function OrderRow({ o: listed }: { o: AdminOrder }) {
  // The answer to this row's own cancel or lost, until a refresh brings a newer listed row.
  const [changed, setO] = useState<{ from: AdminOrder; to: AdminOrder } | null>(null)
  const o = changed?.from === listed ? changed.to : listed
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
        {o.problem && <p className="error">Shelter reported: {o.problem}</p>}
      </div>
      <OrderActions o={o} onChange={(to) => setO({ from: listed, to })} />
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
  weather_down: 'Weather forecast down',
  cold_snap: 'Cold snap active',
  problem_report: 'Problem reported',
  otp_lockout: 'Delivery code locked', no_show: 'No-show', unassigned: 'No volunteer', unresolved: 'Unresolved goods',
  gps_unverified: 'GPS unverified', weight_estimate: 'Weight guessed', urgency_read: 'Urgency guessed',
}

export function Flags() {
  const [flags, setFlags] = useState<AdminFlag[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  useEffect(() => {
    let live = true
    api.adminFlags().then((r) => live && setFlags(r.flags), (e: ApiError) => live && setError(e.message))
    return () => { live = false }
  }, [])
  async function handled(f: AdminFlag) {
    setBusy(f.kind + f.entityId)
    setError('')
    try {
      setFlags((await api.handleFlag(f.kind, f.entityId)).flags)
    } catch (e) {
      setError((e as ApiError).message)
    } finally {
      setBusy('')
    }
  }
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
            {f.canHandle && (
              <button type="button" className="secondary" disabled={busy !== ''} onClick={() => handled(f)}>
                Mark handled
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}
