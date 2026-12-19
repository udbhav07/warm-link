// Volunteer home (FR-3.2 to FR-3.4): open pings with Accept / Dismiss, then "Waiting for confirmation" until the
// accept is won or lost. Areas only; addresses appear after confirmation (FR-3.6, build step 5).
import { useCallback, useEffect, useState } from 'react'
import { api, ApiError, type AcceptStatus, type Me, type Ping } from '../api'
import { History, MyOrders } from './MyOrders'
import { VolunteerProfileForm } from './VolunteerProfileForm'

const REFRESH_MS = 10_000 // shortcut: polling until push arrives with the Capacitor build (step 7)
const STATUS_MS = 2_000 // plan §2.4: the waiting screen polls every 2 s
const RESEND_EVERY = 8 // every 8th poll (16 s) re-taps Accept: it re-queues a lost send, harmlessly
const SLOW_AFTER = 60 // polls (2 min) before saying it is taking long

export function VolunteerHome(props: { me: Me; onChange: (me: Me) => void }) {
  const [editing, setEditing] = useState(false)
  const [waiting, setWaiting] = useState<Ping | null>(null)
  const [tab, setTab] = useState<'pings' | 'orders' | 'history'>('pings')

  if (editing) {
    return (
      <VolunteerProfileForm
        me={props.me}
        onSaved={(me) => {
          setEditing(false)
          props.onChange(me)
        }}
      />
    )
  }
  if (waiting) return <Waiting ping={waiting} onDone={(won) => { setWaiting(null); if (won) setTab('orders') }} />
  return (
    <>
      <AvailableToggle me={props.me} onChange={props.onChange} />
      <nav className="row tabs">
        {(['pings', 'orders', 'history'] as const).map((t) => (
          <button key={t} type="button" className={tab === t ? '' : 'secondary'} onClick={() => setTab(t)}>
            {{ pings: 'Deliveries near you', orders: 'My orders', history: 'History' }[t]}
          </button>
        ))}
      </nav>
      {tab === 'pings' && <Pings onAccepted={setWaiting} />}
      {tab === 'orders' && <MyOrders />}
      {tab === 'history' && <History />}
      <button type="button" className="secondary" onClick={() => setEditing(true)}>
        Edit my profile
      </button>
    </>
  )
}

/** FR-3.0: while off, no agent sees this volunteer and Accept is refused. Deliveries already confirmed stay. */
function AvailableToggle(props: { me: Me; onChange: (me: Me) => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const on = props.me.volunteer?.available ?? true
  async function flip() {
    setBusy(true)
    setError('')
    try {
      props.onChange(await api.setAvailable(!on))
    } catch (e) {
      setError((e as ApiError).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="row">
      <label>
        <input type="checkbox" role="switch" checked={on} disabled={busy} onChange={flip} /> Available for deliveries
      </label>
      {!on && <p className="hint">You won’t get new deliveries until you turn this on.</p>}
      {error && <p className="error">{error}</p>}
    </section>
  )
}

function Pings(props: { onAccepted: (ping: Ping) => void }) {
  const [pings, setPings] = useState<Ping[]>([])
  const [error, setError] = useState('')
  const [now, setNow] = useState(() => Date.now())
  const load = useCallback(() => {
    api.listPings().then(
      (r) => {
        setPings(r.pings)
        setError('')
      },
      (e: ApiError) => setError(e.message),
    )
  }, [])
  useEffect(() => {
    load()
    const refresh = setInterval(load, REFRESH_MS)
    const tick = setInterval(() => setNow(Date.now()), 1_000)
    return () => {
      clearInterval(refresh)
      clearInterval(tick)
    }
  }, [load])

  const live = pings.filter((p) => Date.parse(p.expiresAt) > now) // FR-3.3: gone after 15 minutes

  return (
    <section className="card">
      <h1>Deliveries near you</h1>
      {error && <p className="error">{error}</p>}
      {live.length === 0 && <p className="hint">No deliveries for you right now. This page checks for new ones.</p>}
      {live.map((p) => (
        <PingCard key={p.pingId} ping={p} now={now} onAccepted={props.onAccepted} onDismissed={load} onError={setError} />
      ))}
    </section>
  )
}

function PingCard(props: {
  ping: Ping
  now: number
  onAccepted: (ping: Ping) => void
  onDismissed: () => void
  onError: (m: string) => void
}) {
  const { ping: p } = props
  const [busy, setBusy] = useState(false)
  const left = Math.max(0, Math.round((Date.parse(p.expiresAt) - props.now) / 1000))

  async function act(kind: 'accept' | 'dismiss') {
    setBusy(true)
    try {
      if (kind === 'accept') {
        await api.acceptPing(p.orderId, p.pingId)
        props.onAccepted(p)
      } else {
        await api.dismissPing(p.orderId)
        props.onDismissed()
      }
    } catch (e) {
      const err = e as ApiError
      // Offline or a server error: the accept may already be recorded, so wait; Waiting re-taps Accept to recover.
      if (kind === 'accept' && (err.status === 0 || err.status >= 500)) return props.onAccepted(p)
      props.onError(err.message)
      setBusy(false)
    }
  }

  return (
    <article className="ping">
      <p>
        <strong>{p.warehouseArea}</strong> → <strong>{p.shelterArea}</strong>
      </p>
      <p className="hint">
        {p.stayToWarehouseKm} km to the warehouse, then {p.tripKm} km · {p.weightKg} kg, {p.pieceCount} pieces
      </p>
      <p className="hint">
        Answer within {Math.floor(left / 60)}:{String(left % 60).padStart(2, '0')}
      </p>
      <div className="row">
        <button type="button" disabled={busy} onClick={() => act('accept')}>
          Accept
        </button>
        <button type="button" className="secondary" disabled={busy} onClick={() => act('dismiss')}>
          Dismiss
        </button>
      </div>
    </article>
  )
}

function Waiting(props: { ping: Ping; onDone: (won: boolean) => void }) {
  const { orderId, pingId } = props.ping
  const [status, setStatus] = useState<AcceptStatus>('pending')
  const [polls, setPolls] = useState(0)
  const [reason, setReason] = useState('')
  useEffect(() => {
    if (status !== 'pending') return
    const timer = setInterval(() => {
      setPolls((n) => n + 1)
      api.pingStatus(orderId).then((r) => setStatus(r.status), () => undefined) // keep polling through blips
    }, STATUS_MS)
    return () => clearInterval(timer)
  }, [orderId, status])
  useEffect(() => {
    if (status === 'pending' && polls > 0 && polls % RESEND_EVERY === 0) api.acceptPing(orderId, pingId).then(
        (r) => setStatus(r.status),
        (e: ApiError) => {
          // Only the server's own refusals are final (they come only for a ping never accepted); the rest are blips.
          if (e.code === 'expired' || e.code === 'dismissed' || e.code === 'unavailable') {
            setReason(e.message)
            setStatus('lost')
          }
        },
      )
  }, [polls, status, orderId, pingId])
  const slow = status === 'pending' && polls >= SLOW_AFTER

  return (
    <section className="card">
      {status === 'pending' && (
        <>
          <h1>Waiting for confirmation</h1>
          <p className="hint">Checking that nobody else took this delivery first.</p>
          {slow && (
            <>
              <p className="hint">This is taking longer than usual. It will show under My orders if it is confirmed.</p>
              <button type="button" className="secondary" onClick={() => props.onDone(false)}>
                Back to deliveries
              </button>
            </>
          )}
        </>
      )}
      {status === 'won' && (
        <>
          <h1>Confirmed</h1>
          <p>This delivery is yours. The warehouse and shelter details come next, under My orders.</p>
        </>
      )}
      {status === 'lost' && (
        <>
          <h1>{reason ? "Not accepted" : "Already taken"}</h1>
          <p>{reason || 'Another volunteer has taken this order.'}</p>
        </>
      )}
      {status !== 'pending' && (
        <button type="button" onClick={() => props.onDone(status === 'won')}>
          Back to deliveries
        </button>
      )}
    </section>
  )
}
