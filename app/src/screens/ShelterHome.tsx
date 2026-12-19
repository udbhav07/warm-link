// Shelter requests (FR-5.1 to FR-5.4, FR-5.2a): raise a request with lines and instructions, see "We read this as",
// correct it, cancel what is not yet in an order.
import { useCallback, useEffect, useState } from 'react'
import { api, ApiError, emptyItem, itemLabel, type Correction, type RequestLineInput, type ShelterRequest } from '../api'
import { ItemPicker } from '../ItemPicker'
import { PlaceDeliveries } from './PlaceDeliveries'
import { Field, Form } from '../ui'

const STATUS: Record<ShelterRequest['status'], string> = {
  open: 'Open',
  partly_fulfilled: 'Partly fulfilled',
  fulfilled: 'Fulfilled',
  cancelled: 'Cancelled',
}

export function ShelterHome() {
  const [requests, setRequests] = useState<ShelterRequest[]>([])
  const [error, setError] = useState('')
  const load = useCallback(() => {
    api.listRequests().then((r) => setRequests(r.requests), (e: ApiError) => setError(e.message))
  }, [])
  useEffect(load, [load])

  return (
    <>
      <PlaceDeliveries role="shelter" />
      <NewRequest onCreated={load} />
      <section className="card">
        <h1>Your requests</h1>
        {error && <p className="error">{error}</p>}
        {requests.length === 0 && <p className="hint">No requests yet.</p>}
        {requests.map((r) => (
          <RequestCard key={r.requestId} request={r} onChange={load} onError={setError} />
        ))}
      </section>
    </>
  )
}

function NewRequest(props: { onCreated: () => void }) {
  const [lines, setLines] = useState<(RequestLineInput & { qtyText: string })[]>([{ ...emptyItem(), qty: 0, qtyText: '' }])
  const [instructions, setInstructions] = useState('')
  return (
    <Form
      title="Raise a request"
      submit="Send request"
      onSubmit={async () => {
        await api.addRequest(
          instructions,
          lines.map(({ qtyText, ...l }) => ({ ...l, qty: Number(qtyText) })),
        )
        setLines([{ ...emptyItem(), qty: 0, qtyText: '' }])
        setInstructions('')
        props.onCreated()
      }}
    >
      {lines.map((l, i) => (
        <fieldset key={i}>
          <ItemPicker value={l} onChange={(v) => setLines(lines.map((x, j) => (j === i ? { ...v, qty: x.qty, qtyText: x.qtyText } : x)))} />
          <div className="row">
            <Field
              label="Quantity"
              value={l.qtyText}
              onChange={(qtyText) => setLines(lines.map((x, j) => (j === i ? { ...x, qtyText } : x)))}
              inputMode="numeric"
            />
            {lines.length > 1 && (
              <button type="button" className="secondary end" onClick={() => setLines(lines.filter((_, j) => j !== i))}>
                Remove
              </button>
            )}
          </div>
        </fieldset>
      ))}
      <button type="button" className="secondary" onClick={() => setLines([...lines, { ...emptyItem(), qty: 0, qtyText: '' }])}>
        Add another item
      </button>
      <label className="field">
        <span>Instructions: what is urgent and why, any type you'd prefer</span>
        <textarea
          value={instructions}
          maxLength={500}
          required
          rows={4}
          placeholder="2 sweaters are urgent, 2 people are sick from the cold. If possible, 5 of the 10 shirts as T-shirts."
          onChange={(e) => setInstructions(e.target.value)}
        />
        <span className="hint">{instructions.length}/500</span>
      </label>
    </Form>
  )
}

function RequestCard(props: { request: ShelterRequest; onChange: () => void; onError: (m: string) => void }) {
  const r = props.request
  const [fixing, setFixing] = useState(false)
  const open = r.status === 'open' || r.status === 'partly_fulfilled'
  return (
    <div className="request">
      <div className="row spread">
        <span className="tag">{STATUS[r.status]}</span>
        <span className="hint">{new Date(r.createdAt).toLocaleString()}</span>
      </div>
      <p className="quote">{r.instructions}</p>
      {fixing ? (
        <Corrections request={r} onDone={() => (setFixing(false), props.onChange())} onCancel={() => setFixing(false)} />
      ) : (
        <>
          <p className="hint">We read this as:</p>
          <ul className="list">
            {r.lines.map((l) => (
              <li key={l.lineNo}>
                <div>
                  {l.qty} × {itemLabel(l)}
                  <div className="hint">
                    Urgency {l.urgency}/5
                    {l.typePreference && ` · prefers ${l.typePreference.qty} as ${l.typePreference.type}`}
                    {l.openQty < l.qty && ` · ${l.qty - l.openQty} on the way`}
                  </div>
                </div>
              </li>
            ))}
          </ul>
          {open && (
            <div className="row">
              <button className="secondary" onClick={() => setFixing(true)}>
                Correct this
              </button>
              <button
                className="secondary"
                onClick={() => {
                  if (confirm('Cancel everything in this request that is not on its way yet?'))
                    api.cancelRequest(r.requestId).then(props.onChange, (e: ApiError) => props.onError(e.message))
                }}
              >
                Cancel request
              </button>
            </div>
          )}
        </>
      )}
    </div>
  )
}

function Corrections(props: { request: ShelterRequest; onDone: () => void; onCancel: () => void }) {
  const [rows, setRows] = useState(
    props.request.lines.map((l) => ({
      lineNo: l.lineNo,
      label: `${l.qty} × ${itemLabel(l)}`,
      qty: l.qty,
      urgency: String(l.urgency),
      prefType: l.typePreference?.type ?? '',
      prefQty: l.typePreference ? String(l.typePreference.qty) : '',
    })),
  )
  const set = (i: number, patch: Partial<(typeof rows)[number]>) => setRows(rows.map((x, j) => (j === i ? { ...x, ...patch } : x)))
  return (
    <Form
      title="Correct what we read"
      submit="Save"
      onSubmit={async () => {
        const corrections: Correction[] = rows.map((r) => ({
          lineNo: r.lineNo,
          urgency: Number(r.urgency),
          ...(r.prefType.trim() && r.prefQty ? { typePreference: { type: r.prefType.trim(), qty: Number(r.prefQty) } } : {}),
        }))
        await api.correctRequest(props.request.requestId, corrections)
        props.onDone()
      }}
      footer={
        <button type="button" className="secondary" onClick={props.onCancel}>
          Cancel
        </button>
      }
    >
      {rows.map((r, i) => (
        <fieldset key={r.lineNo}>
          <strong>{r.label}</strong>
          <label className="field">
            <span>Urgency (5 = most urgent)</span>
            <select value={r.urgency} onChange={(e) => set(i, { urgency: e.target.value })}>
              {[1, 2, 3, 4, 5].map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>
          <div className="row">
            <Field label="Preferred type (optional)" value={r.prefType} onChange={(prefType) => set(i, { prefType: prefType.slice(0, 30) })} required={false} />
            <Field label="How many" value={r.prefQty} onChange={(prefQty) => set(i, { prefQty })} inputMode="numeric" required={false} />
          </div>
        </fieldset>
      ))}
    </Form>
  )
}
