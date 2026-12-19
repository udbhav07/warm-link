// App shell: login or signup, then a home screen chosen by the account's role (FR-2.2).
import { useCallback, useEffect, useState } from 'react'
import { api, ApiError, hasSession, signOut, type Me } from './api'
import { startPush } from './native'
import { AdminHome } from './screens/AdminHome'
import { Login, Signup } from './screens/Auth'
import { ShelterHome } from './screens/ShelterHome'
import { VolunteerHome } from './screens/VolunteerHome'
import { VolunteerProfileForm } from './screens/VolunteerProfileForm'
import { WarehouseHome } from './screens/WarehouseHome'

type View = { kind: 'loading' } | { kind: 'login' } | { kind: 'signup' } | { kind: 'home'; me: Me } | { kind: 'error'; message: string }

export default function App() {
  const [view, setView] = useState<View>(hasSession() ? { kind: 'loading' } : { kind: 'login' })

  const fetchMe = useCallback(() => {
    api.me().then(
      (me) => {
        setView({ kind: 'home', me })
        startPush().catch(() => undefined) // push is a bonus: screens poll anyway
      },
      (e: ApiError) => (e.status === 401 ? (signOut(), setView({ kind: 'login' })) : setView({ kind: 'error', message: e.message })),
    )
  }, [])
  const loadMe = () => {
    setView({ kind: 'loading' })
    fetchMe()
  }
  useEffect(() => {
    if (hasSession()) fetchMe()
  }, [fetchMe])

  const logout = () => {
    signOut()
    setView({ kind: 'login' })
  }

  return (
    <main>
      {view.kind === 'loading' && <p className="center">Loading…</p>}
      {view.kind === 'login' && <Login onDone={loadMe} onSignup={() => setView({ kind: 'signup' })} />}
      {view.kind === 'signup' && <Signup onDone={loadMe} onLogin={() => setView({ kind: 'login' })} />}
      {view.kind === 'error' && (
        <div className="card">
          <p className="error">{view.message}</p>
          <button onClick={loadMe}>Try again</button>
          <button className="secondary" onClick={logout}>
            Log out
          </button>
        </div>
      )}
      {view.kind === 'home' && (
        <>
          <header className="top">
            <span>
              {view.me.place?.orgName ?? view.me.name} <span className="tag">{view.me.role}</span>
            </span>
            <button className="link" onClick={logout}>
              Log out
            </button>
          </header>
          <Home me={view.me} onChange={(me) => setView({ kind: 'home', me })} />
        </>
      )}
    </main>
  )
}

function Home(props: { me: Me; onChange: (me: Me) => void }) {
  const { me } = props
  switch (me.role) {
    case 'admin':
      return <AdminHome />
    case 'volunteer':
      // New volunteers finish their §3.1 fields before anything else.
      return me.volunteer ? <VolunteerHome me={me} onChange={props.onChange} /> : <VolunteerProfileForm me={me} onSaved={props.onChange} />
    case 'warehouse':
      return <WarehouseHome />
    case 'shelter':
      return <ShelterHome />
  }
}
