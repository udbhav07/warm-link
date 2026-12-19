// Volunteer: My orders and trip grouping (FR-3.4a, FR-3.4b), the delivery flow (DF-1 to DF-11), cancel (FR-3.7)
// and history (FR-3.9). A grouped trip runs each warehouse stop, then each shelter stop, as one step for all its orders.
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, type Point, type VolunteerOrder, type VolunteerStep } from '../api'
import { mapsLink, metres } from '../geo'

const REACHED_M = 100 // FR-9.3, the server checks again
const SEND_EVERY_MS = 15_000
const REFRESH_MS = 5_000 // shortcut: polling for the place's taps until push (step 7)
const ON_TRIP = new Set(['trip_started', 'at_warehouse', 'wh_volunteer_reached', 'goods_given', 'goods_received', 'at_shelter',
  'shelter_volunteer_reached', 'awaiting_otp'])
const BEFORE_GIVEN = new Set(['confirmed', 'trip_started', 'at_warehouse', 'wh_volunteer_reached'])

export function MyOrders() {
  const [orders, setOrders] = useState<VolunteerOrder[] | null>(null)
  const [error, setError] = useState('')
  const load = useCallback(() => {
    api.myOrders().then(
      (r) => {
        setOrders(r.orders)
        setError('')
      },
      (e: ApiError) => setError(e.message),
    )
  }, [])
  useEffect(() => {
    load()
    const t = setInterval(load, REFRESH_MS)
    return () => clearInterval(t)
  }, [load])

  if (!orders) return <section className="card">{error ? <p className="error">{error}</p> : <p className="hint">Loading…</p>}</section>
  const trip = orders.filter((o) => ON_TRIP.has(o.status))
  if (trip.length) return <Trip orders={trip} onChange={load} />
  return <Confirmed orders={orders.filter((o) => o.status === 'confirmed')} error={error} onChange={load} />
}

function Confirmed(props: { orders: VolunteerOrder[]; error: string; onChange: () => void }) {
  const [picked, setPicked] = useState<string[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const ids = picked.filter((id) => props.orders.some((o) => o.orderId === id))

  async function start() {
    setBusy(true)
    setError('')
    try {
      await api.startTrip(ids)
      setPicked([])
      props.onChange()
    } catch (e) {
      setError((e as ApiError).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="card">
      <h1>My orders</h1>
      {(props.error || error) && <p className="error">{props.error || error}</p>}
      {props.orders.length === 0 && <p className="hint">No confirmed orders. Accept a delivery to see it here.</p>}
      {props.orders.length > 1 && <p className="hint">Tick nearby orders to carry them in one trip.</p>}
      {props.orders.map((o) => (
        <article className="ping" key={o.orderId}>
          <label className="row">
            <input
              type="checkbox"
              checked={ids.includes(o.orderId)}
              onChange={(e) => setPicked((p) => (e.target.checked ? [...p, o.orderId] : p.filter((x) => x !== o.orderId)))}
            />
            <span>
              <strong>{o.warehouse.name}</strong> → <strong>{o.shelter.name}</strong>
            </span>
          </label>
          <p className="hint">
            {o.weightKg} kg, {o.pieceCount} pieces{o.deadline && ` · pick up by ${new Date(o.deadline).toLocaleString()}`}
          </p>
          <CancelButton order={o} onDone={props.onChange} />
        </article>
      ))}
      {props.orders.length > 0 && (
        <button type="button" disabled={busy || ids.length === 0} onClick={start}>
          {ids.length > 1 ? `Start trip with ${ids.length} orders` : 'Start trip'}
        </button>
      )}
    </section>
  )
}

/** DF-2: positions go to the server every 15 s while a trip is on. shortcut: foreground only until step 7. */
type Fix = { point: Point; accuracy: number }

function useTracking(): { here: Fix | null; problem: string } {
  const [here, setHere] = useState<Fix | null>(null)
  const supported = 'geolocation' in navigator
  const [problem, setProblem] = useState(supported ? '' : 'This device has no location. Use I’m here at each stop.')
  const lastSent = useRef(0)
  useEffect(() => {
    if (!supported) return
    const id = navigator.geolocation.watchPosition(
      (pos) => {
        const point = { lat: pos.coords.latitude, lng: pos.coords.longitude }
        setHere({ point, accuracy: pos.coords.accuracy })
        setProblem('')
        if (Date.now() - lastSent.current >= SEND_EVERY_MS) {
          lastSent.current = Date.now()
          api.postLocation(point, pos.coords.accuracy).catch(() => undefined) // next fix retries
        }
      },
      () => setProblem('We can’t see your location. Use I’m here at each stop.'),
      { enableHighAccuracy: true, maximumAge: 10_000 },
    )
    return () => navigator.geolocation.clearWatch(id)
  }, [supported])
  return { here, problem }
}

type Stop = { kind: 'warehouse' | 'shelter'; place: VolunteerOrder['warehouse']; orders: VolunteerOrder[] }

/** The first stop with work left: warehouses before shelters, orders grouped by place. */
function nextStop(orders: VolunteerOrder[]): Stop | null {
  const atWarehouse = orders.filter((o) => BEFORE_GIVEN.has(o.status) || o.status === 'goods_given')
  const pool = atWarehouse.length ? atWarehouse : orders
  if (!pool.length) return null
  const kind = atWarehouse.length ? 'warehouse' : 'shelter'
  const place = pool[0][kind]
  return { kind, place, orders: pool.filter((o) => o[kind].name === place.name && o[kind].address === place.address) }
}

function Trip(props: { orders: VolunteerOrder[]; onChange: () => void }) {
  const { here, problem } = useTracking()
  const stop = nextStop(props.orders)
  if (!stop) return null
  return (
    <section className="card">
      <h1>{stop.kind === 'warehouse' ? 'Go to warehouse' : 'Go to shelter'}</h1>
      <p>
        <strong>{stop.place.name}</strong>
        <br />
        {stop.place.address}
      </p>
      <div className="row">
        <a className="button secondary" href={`tel:${stop.place.phone}`}>
          Call {stop.kind}
        </a>
        <a className="button secondary" href={mapsLink(stop.place.point)} target="_blank" rel="noreferrer">
          Open in Maps
        </a>
      </div>
      {problem && <p className="hint">{problem}</p>}
      <ul className="list">
        {stop.orders.flatMap((o) =>
          o.bundles.map((b) => (
            <li key={`${o.orderId}-${b.bundleId}`}>
              <span className="mono">{b.bundleId}</span> <span>× {b.qty}</span>
            </li>
          )),
        )}
      </ul>
      <StopActions stop={stop} here={here} onChange={props.onChange} />
    </section>
  )
}

function StopActions(props: { stop: Stop; here: Fix | null; onChange: () => void }) {
  const { stop } = props
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  // Each step is offered while any order here is ready for it, and runs for exactly those orders.
  const has = (s: string) => stop.orders.some((o) => o.status === s)
  const near = props.here !== null && metres(props.here.point, stop.place.point) <= REACHED_M

  async function run(step: VolunteerStep, from: string, imHere = false) {
    setBusy(true)
    setError('')
    try {
      // The server checks the last position it stored: send the arrival fix now, not up to 15 s later.
      if (step.startsWith('reached') && !imHere && props.here) await api.postLocation(props.here.point, props.here.accuracy)
      for (const o of stop.orders) if (o.status === from) await api.step(o.orderId, step, imHere)
      props.onChange()
    } catch (e) {
      setError((e as ApiError).message)
      props.onChange()
    } finally {
      setBusy(false)
    }
  }

  const reachedStep: VolunteerStep = stop.kind === 'warehouse' ? 'reached-warehouse' : 'reached-shelter'
  const from = stop.kind === 'warehouse' ? 'trip_started' : 'goods_received'
  return (
    <>
      {error && <p className="error">{error}</p>}
      {has(from) && (
        <>
          {near ? (
            <button type="button" disabled={busy} onClick={() => run(reachedStep, from)}>
              Reached {stop.kind}
            </button>
          ) : (
            <p className="hint">The Reached button appears within {REACHED_M} m.</p>
          )}
          <p className="hint">If GPS can’t place you, tap I’m here and the staff will confirm you.</p>
          <button type="button" className="secondary" disabled={busy} onClick={() => run(reachedStep, from, true)}>
            I’m here
          </button>
        </>
      )}
      {(has('at_warehouse') || has('at_shelter')) && <p className="hint">Waiting for the {stop.kind} to confirm you’re there…</p>}
      {has('wh_volunteer_reached') && <p className="hint">Waiting for the warehouse to hand over the goods…</p>}
      {has('goods_given') && (
        <>
          <p>Check the goods against the list above.</p>
          <button type="button" disabled={busy} onClick={() => run('goods-received', 'goods_given')}>
            Goods received
          </button>
        </>
      )}
      {has('shelter_volunteer_reached') && (
        <button type="button" disabled={busy} onClick={() => run('goods-delivered', 'shelter_volunteer_reached')}>
          Goods delivered
        </button>
      )}
      {stop.kind === 'shelter' && stop.orders.filter((o) => o.status === 'awaiting_otp').map((o) => <CodeEntry key={o.orderId} order={o} onChange={props.onChange} />)}
      {stop.kind === 'warehouse' && stop.orders.filter((o) => BEFORE_GIVEN.has(o.status)).map((o) => <CancelButton key={o.orderId} order={o} onDone={props.onChange} />)}
    </>
  )
}

function CodeEntry(props: { order: VolunteerOrder; onChange: () => void }) {
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit() {
    setBusy(true)
    setError('')
    try {
      await api.submitCode(props.order.orderId, code)
      alert('Delivered. Thank you for keeping someone warm tonight.') // DF-11 thank-you
      props.onChange()
    } catch (e) {
      setError((e as ApiError).message)
      if ((e as ApiError).status === 423) props.onChange()
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="ping">
      <p>Ask the shelter for the 6-digit code for these {props.order.pieceCount} pieces.</p>
      <label className="field">
        <span>Code</span>
        <input value={code} inputMode="numeric" maxLength={6} autoComplete="one-time-code" onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} />
      </label>
      {error && <p className="error">{error}</p>}
      <button type="button" disabled={busy || code.length !== 6} onClick={submit}>
        Confirm delivery
      </button>
    </div>
  )
}

function CancelButton(props: { order: VolunteerOrder; onDone: () => void }) {
  const [busy, setBusy] = useState(false)
  async function cancel() {
    const reason = prompt('Why can’t you do this delivery? The warehouse will see this.')
    if (!reason?.trim()) return
    setBusy(true)
    try {
      await api.cancelOrder(props.order.orderId, reason.trim())
    } catch (e) {
      alert((e as ApiError).message)
    } finally {
      setBusy(false)
      props.onDone()
    }
  }
  return (
    <button type="button" className="secondary" disabled={busy} onClick={cancel}>
      Cancel this delivery
    </button>
  )
}

export function History() {
  const [orders, setOrders] = useState<VolunteerOrder[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    api.myHistory().then((r) => setOrders(r.orders), (e: ApiError) => setError(e.message))
  }, [])
  const label: Record<string, string> = { completed: 'Delivered', otp_flagged: 'With Admin', expired: 'Missed pickup', cancelled: 'Cancelled' }
  return (
    <section className="card">
      <h1>Past deliveries</h1>
      {error && <p className="error">{error}</p>}
      {orders.length === 0 && <p className="hint">Nothing yet.</p>}
      <ul className="list">
        {orders.map((o) => (
          <li key={o.orderId}>
            <span>
              {o.warehouse.name} → {o.shelter.name}
            </span>
            <span className="tag">{label[o.status] ?? o.status}</span>
          </li>
        ))}
      </ul>
    </section>
  )
}
