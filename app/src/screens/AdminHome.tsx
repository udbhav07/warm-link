// Admin: create Warehouse, Shelter and Admin accounts (FR-6.1, FR-6.7), list users (FR-6.2), deactivate (FR-6.6).
import { useCallback, useEffect, useState } from 'react'
import { api, ApiError, toE164, type AdminUser } from '../api'
import { Field, Form } from '../ui'
import { Flags, Orders, Runs } from './AdminViews'

type NewRole = 'warehouse' | 'shelter' | 'admin'

/** FR-6.4: an allocation run outside 05:00 and 17:00. Volunteers are pinged right after, outside quiet hours. */
function RunNow() {
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  async function run() {
    setBusy(true)
    setNote('')
    try {
      await api.runAllocation()
      setNote('Started. Orders appear for warehouses and shelters in about a minute, then volunteers are pinged.')
    } catch (e) {
      setNote((e as ApiError).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="card">
      <h1>Allocation</h1>
      <p className="hint">Runs by itself at 5 AM and 5 PM. No pings go out between 10 PM and 6 AM.</p>
      <button type="button" disabled={busy} onClick={run}>
        Run allocation now
      </button>
      {note && <p className="hint">{note}</p>}
      <ColdSnap />
    </section>
  )
}

/** FR-7.6 for the demo: a district's snap starts now, with an extra run unless it's quiet hours. */
function ColdSnap() {
  const [district, setDistrict] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  async function go(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setNote('')
    try {
      const r = await api.simulateColdSnap(district.trim())
      setNote({
        started: `Cold snap in ${r.district}: blankets and sweaters get urgency +2, and an extra run has started.`,
        quiet_hours: `Cold snap in ${r.district}: the boost applies at the next run (no extra run during quiet hours).`,
        no_shelters: `No shelters in ${r.district}. Use the district name from the shelter's account.`,
      }[r.run])
    } catch (err) {
      setNote((err as ApiError).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <form onSubmit={go}>
      <label>
        Simulate a cold snap in district <input value={district} maxLength={100} required onChange={(e) => setDistrict(e.target.value)} />
      </label>
      <button type="submit" className="secondary" disabled={busy || !district.trim()}>Simulate cold snap</button>
      {note && <p className="hint">{note}</p>}
    </form>
  )
}

export function AdminHome() {
  const [tab, setTab] = useState<'users' | 'runs' | 'orders' | 'flags'>('users')
  return (
    <>
      <nav className="row tabs">
        {(['users', 'runs', 'orders', 'flags'] as const).map((t) => (
          <button key={t} type="button" aria-pressed={tab === t} className={tab === t ? '' : 'secondary'} onClick={() => setTab(t)}>
            {{ users: 'Users', runs: 'Runs', orders: 'Orders', flags: 'Flags' }[t]}
          </button>
        ))}
      </nav>
      {tab === 'users' && <Users />}
      {tab === 'runs' && <Runs />}
      {tab === 'orders' && <Orders />}
      {tab === 'flags' && <Flags />}
    </>
  )
}

function Users() {
  const [users, setUsers] = useState<AdminUser[]>([])
  const [error, setError] = useState('')
  const load = useCallback(() => {
    api.listUsers().then((r) => setUsers(r.users), (e: ApiError) => setError(e.message))
  }, [])
  useEffect(load, [load])

  return (
    <>
      <RunNow />
      <CreateAccount onCreated={load} />
      <section className="card">
        <h1>Users</h1>
        {error && <p className="error">{error}</p>}
        <ul className="list">
          {users.map((u) => (
            <li key={u.userId}>
              <div>
                <strong>{u.place?.orgName ?? u.name}</strong> <span className="tag">{u.role}</span>
                {u.status === 'deactivated' && <span className="tag off">deactivated</span>}
                <div className="hint">
                  {u.phone} · {u.email}
                </div>
              </div>
              {u.status === 'active' && u.role !== 'admin' && (
                <button className="secondary" onClick={() => api.deactivate(u.userId).then(load, (e: ApiError) => setError(e.message))}>
                  Deactivate
                </button>
              )}
            </li>
          ))}
        </ul>
      </section>
    </>
  )
}

function CreateAccount(props: { onCreated: () => void }) {
  const blank = { name: '', phone: '', email: '', state: 'Telangana', district: '', orgName: '', address: '', lat: '', lng: '', peopleHoused: '' }
  const [role, setRole] = useState<NewRole>('shelter')
  const [f, setF] = useState(blank)
  const [done, setDone] = useState('')
  const set = (k: keyof typeof blank) => (v: string) => setF({ ...f, [k]: v })
  const isPlace = role !== 'admin'

  return (
    <Form
      title="Create an account"
      submit="Create and send invite"
      onSubmit={async () => {
        const body: Record<string, unknown> = { role, name: f.name, phone: toE164(f.phone), email: f.email.trim() }
        if (isPlace) {
          body.state = f.state
          body.district = f.district
          body.place = {
            orgName: f.orgName,
            address: f.address,
            point: { lat: Number(f.lat), lng: Number(f.lng) },
            ...(role === 'shelter' && f.peopleHoused ? { peopleHoused: Number(f.peopleHoused) } : {}),
          }
        }
        await api.createAccount(body)
        setDone(`Invite sent to ${f.email}. They set their own password at first login.`)
        setF(blank)
        props.onCreated()
      }}
    >
      <label className="field">
        <span>Role</span>
        <select value={role} onChange={(e) => setRole(e.target.value as NewRole)}>
          <option value="shelter">Shelter</option>
          <option value="warehouse">Warehouse</option>
          <option value="admin">Admin</option>
        </select>
      </label>
      {isPlace && <Field label={role === 'shelter' ? 'Shelter name' : 'Warehouse name'} value={f.orgName} onChange={set('orgName')} />}
      <Field label={isPlace ? 'Manager name' : 'Name'} value={f.name} onChange={set('name')} />
      <Field label="Phone (10 digits)" value={f.phone} onChange={set('phone')} type="tel" inputMode="tel" />
      <Field label="Email" value={f.email} onChange={set('email')} type="email" inputMode="email" />
      {isPlace && (
        <>
          <Field label="Address" value={f.address} onChange={set('address')} />
          <div className="row">
            <Field label="Latitude" value={f.lat} onChange={set('lat')} inputMode="decimal" />
            <Field label="Longitude" value={f.lng} onChange={set('lng')} inputMode="decimal" />
          </div>
          <div className="row">
            <Field label="State" value={f.state} onChange={set('state')} />
            <Field label="District" value={f.district} onChange={set('district')} />
          </div>
          {role === 'shelter' && (
            <Field label="People housed" value={f.peopleHoused} onChange={set('peopleHoused')} inputMode="numeric" required={false} />
          )}
        </>
      )}
      {done && <p className="ok">{done}</p>}
    </Form>
  )
}
