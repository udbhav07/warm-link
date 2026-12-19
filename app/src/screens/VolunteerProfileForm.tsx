// FR-3.1 volunteer fields, saved with PATCH /me right after signup (CONTRACTS.md choice 1) and editable later.
import { useState } from 'react'
import { api, type Me, type StayLocation } from '../api'
import { Field, Form } from '../ui'

type StayDraft = { id: string; label: string; lat: string; lng: string }  // id: stable across removals (GPS lands on the right one)

export function VolunteerProfileForm(props: { me: Me; onSaved: (me: Me) => void }) {
  const v = props.me.volunteer
  const [stays, setStays] = useState<StayDraft[]>(
    v?.stayLocations.map((s) => ({ id: crypto.randomUUID(), label: s.label, lat: String(s.point.lat), lng: String(s.point.lng) })) ?? [
      { id: crypto.randomUUID(), label: 'Home', lat: '', lng: '' },
    ],
  )
  const [capacity, setCapacity] = useState(String(v?.carryCapacityKg ?? ''))
  const [maxTrip, setMaxTrip] = useState(String(v?.maxTripKm ?? ''))
  const [maxToWarehouse, setMaxToWarehouse] = useState(String(v?.maxStayToWarehouseKm ?? ''))
  const [trips, setTrips] = useState(String(v?.tripsPerDay ?? '1'))
  const [locError, setLocError] = useState('')

  // Functional update: the GPS callback lands later and must not overwrite edits made while it waited.
  const setStay = (id: string, patch: Partial<StayDraft>) => setStays((cur) => cur.map((s) => (s.id === id ? { ...s, ...patch } : s)))

  function fillFromGps(id: string) {
    setLocError('')
    // shortcut: browser geolocation stands in for the map picker until the map screen lands.
    navigator.geolocation.getCurrentPosition(
      (p) => setStay(id, { lat: p.coords.latitude.toFixed(5), lng: p.coords.longitude.toFixed(5) }),
      () => setLocError('Location is off or not allowed. Type the coordinates instead.'),
      { enableHighAccuracy: true, timeout: 10000 },
    )
  }

  return (
    <Form
      title={v ? 'Your volunteer profile' : 'A few more details'}
      submit="Save"
      onSubmit={async () => {
        const stayLocations: StayLocation[] = stays.map((s) => ({ label: s.label, point: { lat: Number(s.lat), lng: Number(s.lng) } }))
        props.onSaved(
          await api.patchMe({
            volunteer: {
              stayLocations,
              carryCapacityKg: Number(capacity),
              maxTripKm: Number(maxTrip),
              maxStayToWarehouseKm: Number(maxToWarehouse),
              tripsPerDay: Number(trips),
            },
          }),
        )
      }}
    >
      <h2>Where you stay</h2>
      {stays.map((s) => (
        <fieldset key={s.id}>
          <Field label="Label" value={s.label} onChange={(label) => setStay(s.id, { label })} />
          <div className="row">
            <Field label="Latitude" value={s.lat} onChange={(lat) => setStay(s.id, { lat })} inputMode="decimal" />
            <Field label="Longitude" value={s.lng} onChange={(lng) => setStay(s.id, { lng })} inputMode="decimal" />
          </div>
          <div className="row">
            <button type="button" className="secondary" onClick={() => fillFromGps(s.id)}>
              Use my location
            </button>
            {stays.length > 1 && (
              <button type="button" className="secondary" onClick={() => setStays((cur) => cur.filter((x) => x.id !== s.id))}>
                Remove
              </button>
            )}
          </div>
        </fieldset>
      ))}
      {locError && <p className="error">{locError}</p>}
      {stays.length < 3 && (
        <button type="button" className="secondary" onClick={() => setStays((cur) => [...cur, { id: crypto.randomUUID(), label: '', lat: '', lng: '' }])}>
          Add another place
        </button>
      )}
      <h2>What you can carry</h2>
      <Field label="Carry capacity per trip (kg)" value={capacity} onChange={setCapacity} inputMode="decimal" />
      <Field label="Max trip, warehouse to shelter (km)" value={maxTrip} onChange={setMaxTrip} inputMode="decimal" />
      <Field label="Max distance, where you stay to warehouse (km)" value={maxToWarehouse} onChange={setMaxToWarehouse} inputMode="decimal" />
      <Field label="Trips per day" value={trips} onChange={setTrips} inputMode="numeric" />
    </Form>
  )
}
