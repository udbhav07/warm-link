// Warehouse Deliveries (FR-4.8 to FR-4.11) and shelter Incoming deliveries (FR-5.5 to FR-5.7): a list, and a
// detail screen with the place's own steps, the volunteer's live location and, for the shelter, the code.
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, type OrderStatus, type PlaceOrder, type Position } from '../api'
import { mapsLink } from '../geo'

const REFRESH_MS = 5_000 // shortcut: polling until push (step 7)
const ON_TRIP: OrderStatus[] = ['trip_started', 'at_warehouse', 'wh_volunteer_reached', 'goods_given', 'goods_received',
  'at_shelter', 'shelter_volunteer_reached', 'awaiting_otp']

const LABEL: Partial<Record<OrderStatus, string>> = {
  awaiting_volunteer: 'Waiting for a volunteer',
  confirmed: 'Volunteer confirmed',
  trip_started: 'On the way',
  at_warehouse: 'Volunteer says they’re here',
  wh_volunteer_reached: 'At the warehouse',
  goods_given: 'Goods handed over',
  goods_received: 'On the way',
  at_shelter: 'Volunteer says they’re here',
  shelter_volunteer_reached: 'At the shelter',
  awaiting_otp: 'Show the code',
  completed: 'Delivered',
  otp_flagged: 'With Admin',
  expired: 'Missed pickup',
  cancelled: 'Cancelled',
  unassigned: 'No volunteer found',
  unresolved: 'Cancelled after handover: goods with the volunteer',
  returned: 'Goods returned',
  lost: 'Goods lost',
}

export function PlaceDeliveries(props: { role: 'warehouse' | 'shelter' }) {
  const [orders, setOrders] = useState<PlaceOrder[]>([])
  const [error, setError] = useState('')
  const [open, setOpen] = useState<string | null>(null)
  const load = useCallback(() => {
    api.placeOrders(props.role).then(
      (r) => {
        setOrders(r.orders)
        setError('')
      },
      (e: ApiError) => setError(e.message),
    )
  }, [props.role])
  useEffect(() => {
    load()
    const t = setInterval(load, REFRESH_MS)
    return () => clearInterval(t)
  }, [load])

  const current = orders.find((o) => o.orderId === open)
  if (current) return <Detail role={props.role} order={current} onBack={() => setOpen(null)} onChange={load} />

  // FR-4.11: once the volunteer has the goods, the warehouse's active list lets go of it.
  const done: OrderStatus[] = props.role === 'warehouse'
    ? ['goods_received', 'at_shelter', 'shelter_volunteer_reached', 'awaiting_otp', 'completed', 'otp_flagged', 'expired', 'cancelled', 'unassigned', 'returned', 'lost']
    : ['completed', 'otp_flagged', 'expired', 'cancelled', 'unassigned', 'returned', 'lost']
  const active = orders.filter((o) => !done.includes(o.status))
  const past = orders.filter((o) => done.includes(o.status))
  const other = (o: PlaceOrder) => (props.role === 'warehouse' ? o.shelter?.name : o.warehouse?.name)

  return (
    <section className="card">
      <h1>{props.role === 'warehouse' ? 'Deliveries' : 'Incoming deliveries'}</h1>
      {error && <p className="error">{error}</p>}
      {active.length === 0 && <p className="hint">Nothing in progress.</p>}
      <ul className="list">
        {active.map((o) => (
          <li key={o.orderId}>
            <button type="button" className="link" onClick={() => setOpen(o.orderId)}>
              {other(o)} · {o.weightKg} kg
            </button>
            <span className="tag">{LABEL[o.status] ?? o.status}</span>
          </li>
        ))}
      </ul>
      {past.length > 0 && (
        <details>
          <summary>History ({past.length})</summary>
          <ul className="list">
            {past.map((o) => (
              <li key={o.orderId}>
                <button type="button" className="link" onClick={() => setOpen(o.orderId)}>
                  {other(o)} · {new Date(o.createdAt).toLocaleDateString()}
                </button>
                <span className="tag">{LABEL[o.status] ?? o.status}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  )
}

function Detail(props: { role: 'warehouse' | 'shelter'; order: PlaceOrder; onBack: () => void; onChange: () => void }) {
  const { order: o, role } = props
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const other = role === 'warehouse' ? o.shelter : o.warehouse

  async function act(fn: () => Promise<unknown>) {
    setBusy(true)
    setError('')
    try {
      await fn()
    } catch (e) {
      setError((e as ApiError).message)
    } finally {
      setBusy(false)
      props.onChange()
    }
  }

  const arrived = role === 'warehouse' ? o.status === 'at_warehouse' : o.status === 'at_shelter'
  return (
    <section className="card">
      <button type="button" className="link" onClick={props.onBack}>
        ← All deliveries
      </button>
      <h1>{other?.name}</h1>
      <p className="tag">{LABEL[o.status] ?? o.status}</p>
      {o.volunteer && (
        <p>
          Volunteer: <strong>{o.volunteer.name}</strong>{' '}
          <a className="button secondary" href={`tel:${o.volunteer.phone}`}>
            Call volunteer
          </a>
        </p>
      )}
      {o.deadline && role === 'warehouse' && <p className="hint">Pickup by {new Date(o.deadline).toLocaleString()}</p>}
      <ul className="list">
        {o.bundles.map((b) => (
          <li key={b.bundleId}>
            <span className="mono">{b.bundleId}</span> <span>× {b.qty}</span>
          </li>
        ))}
      </ul>
      {role === 'warehouse' && o.typePreferences.length > 0 && (
        <p className="hint">Shelter asked for: {o.typePreferences.map((t) => `${t.qty} ${t.type}`).join(', ')}, if you have them.</p>
      )}
      {ON_TRIP.includes(o.status) && <Whereabouts orderId={o.orderId} />}
      {error && <p className="error">{error}</p>}
      {arrived && (
        <>
          {o.gpsUnverified && <p className="hint">GPS couldn’t place them: check in person before confirming.</p>}
          <button type="button" disabled={busy} onClick={() => act(() => api.volunteerReached(o.orderId))}>
            Volunteer reached
          </button>
        </>
      )}
      {role === 'warehouse' && o.status === 'wh_volunteer_reached' && (
        <button type="button" disabled={busy} onClick={() => act(() => api.goodsGiven(o.orderId))}>
          Goods given
        </button>
      )}
      {role === 'warehouse' && o.status === 'unresolved' && (
        <>
          <p className="hint">Admin cancelled this after handover. Tap when the goods are back on your shelf.</p>
          <button type="button" disabled={busy} onClick={() => act(() => api.goodsReturned(o.orderId))}>
            Goods returned
          </button>
        </>
      )}
      {role === 'shelter' && o.status === 'awaiting_otp' && <ShowCode orderId={o.orderId} />}
      {role === 'shelter' && o.status === 'completed' && (o.problem ? (
        <p className="hint">You reported: {o.problem}. Admin will follow up.</p>
      ) : (
        <ReportProblem onSend={(text) => act(() => api.reportProblem(o.orderId, text))} busy={busy} />
      ))}
    </section>
  )
}

/** FR-5.8: missing or wrong items on a completed delivery go to Admin. */
function ReportProblem(props: { onSend: (text: string) => void; busy: boolean }) {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  if (!open)
    return (
      <button type="button" className="secondary" onClick={() => setOpen(true)}>
        Report a problem
      </button>
    )
  return (
    <form onSubmit={(e) => { e.preventDefault(); props.onSend(text.trim()) }}>
      <label>
        What was missing or wrong?
        <textarea value={text} maxLength={500} required onChange={(e) => setText(e.target.value)} />
      </label>
      <button type="submit" disabled={props.busy || !text.trim()}>Send to Admin</button>
    </form>
  )
}

function Whereabouts(props: { orderId: string }) {
  const [pos, setPos] = useState<(Position & { mins: number }) | null>(null)
  useEffect(() => {
    const load = () =>
      api.orderLocation(props.orderId).then(
        (p) => setPos({ ...p, mins: Math.max(0, Math.round((Date.now() - Date.parse(p.ts)) / 60_000)) }),
        () => setPos(null),
      )
    load()
    const t = setInterval(load, REFRESH_MS * 3)
    return () => clearInterval(t)
  }, [props.orderId])
  if (!pos) return <p className="hint">No location from the volunteer yet.</p>
  const { mins } = pos
  return (
    <p className="hint">
      Volunteer’s last location, {mins === 0 ? 'just now' : `${mins} min ago`}:{' '}
      <a href={mapsLink(pos.point)} target="_blank" rel="noreferrer">
        see on map
      </a>
    </p>
  )
}

/** FR-5.7: the code is shown once; New code replaces it (the wrong-attempt count is kept). */
function ShowCode(props: { orderId: string }) {
  const [code, setCode] = useState<{ code: string; expiresAt: string } | null>(null)
  const [note, setNote] = useState('')
  const got = useRef(false) // a second load (e.g. StrictMode) gets "already shown": not news if we have the code
  useEffect(() => {
    api.showCode(props.orderId).then(
      (c) => {
        got.current = true
        setCode(c)
        setNote('')
      },
      (e: ApiError) => !got.current && setNote(e.message),
    )
  }, [props.orderId])
  async function fresh() {
    setNote('')
    try {
      setCode(await api.newCode(props.orderId))
    } catch (e) {
      setNote((e as ApiError).message)
    }
  }
  return (
    <div className="center-card">
      <p>Read this code to the volunteer</p>
      {code && (
        <>
          <p className="bundle-id" aria-label={`Code ${code.code.split('').join(' ')}`}>
            {code.code}
          </p>
          <p className="hint">Valid until {new Date(code.expiresAt).toLocaleTimeString()}</p>
        </>
      )}
      {note && <p className="hint">{note}</p>}
      <button type="button" className="secondary" onClick={fresh}>
        New code
      </button>
    </div>
  )
}
