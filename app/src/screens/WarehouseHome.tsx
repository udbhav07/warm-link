// Warehouse inventory (FR-4.1 to FR-4.6): add bundles, show the new Bundle ID large for chalking, list stock with
// per-state counts and filters, edit or delete untouched bundles, print the ID list.
import { useCallback, useEffect, useState } from 'react'
import { api, ApiError, emptyItem, CATEGORIES, itemLabel, type Bundle, type BundleInput, type Category, type SizeChoice } from '../api'
import { ItemPicker } from '../ItemPicker'
import { PlaceDeliveries } from './PlaceDeliveries'
import { Field, Form } from '../ui'

export function WarehouseHome() {
  const [bundles, setBundles] = useState<Bundle[]>([])
  const [error, setError] = useState('')
  const [justAdded, setJustAdded] = useState<Bundle | null>(null)
  const [editing, setEditing] = useState<Bundle | null>(null)
  const [filter, setFilter] = useState<{ category: Category | ''; type: string }>({ category: '', type: '' })

  const load = useCallback(() => {
    api.listBundles().then((r) => setBundles(r.bundles), (e: ApiError) => setError(e.message))
  }, [])
  useEffect(load, [load])

  const shown = bundles.filter(
    (b) => (!filter.category || b.category === filter.category) && (!filter.type || (b.type ?? '').toLowerCase().includes(filter.type.toLowerCase())),
  )

  return (
    <>
      <PlaceDeliveries role="warehouse" />
      {justAdded ? (
        <section className="card center-card">
          <p>Write this on the goods</p>
          <p className="bundle-id" aria-label={`Bundle ID ${justAdded.bundleId.split('').join(' ')}`}>
            {justAdded.bundleId}
          </p>
          <p className="hint">
            {itemLabel(justAdded)} · {justAdded.count} pieces
          </p>
          <button onClick={() => setJustAdded(null)}>Done</button>
        </section>
      ) : editing ? (
        <BundleForm
          key={editing.bundleId}
          title={`Edit ${editing.bundleId}`}
          initial={editing}
          onSubmit={async (b) => {
            await api.editBundle(editing.bundleId, b)
            setEditing(null)
            load()
          }}
          onCancel={() => setEditing(null)}
        />
      ) : (
        <BundleForm
          key="new"
          title="Add a bundle"
          onSubmit={async (b) => {
            setJustAdded(await api.addBundle(b))
            load()
          }}
        />
      )}

      <section className="card printable">
        <div className="row spread">
          <h1>Inventory</h1>
          <button className="secondary no-print" onClick={() => window.print()}>
            Print IDs
          </button>
        </div>
        <div className="row no-print">
          <label className="field">
            <span>Category</span>
            <select value={filter.category} onChange={(e) => setFilter({ ...filter, category: e.target.value as Category | '' })}>
              <option value="">All</option>
              {CATEGORIES.map((c) => (
                <option key={c.value} value={c.value}>
                  {c.label}
                </option>
              ))}
            </select>
          </label>
          <Field label="Type" value={filter.type} onChange={(type) => setFilter({ ...filter, type })} required={false} />
        </div>
        {error && <p className="error">{error}</p>}
        {shown.length === 0 && <p className="hint">No bundles yet.</p>}
        <ul className="list">
          {shown.map((b) => (
            <li key={b.bundleId}>
              <div>
                <strong className="mono">{b.bundleId}</strong> {itemLabel(b)}
                <div className="hint">
                  {b.availableCount} available
                  {b.reservedCount > 0 && ` · ${b.reservedCount} reserved`}
                  {b.handedOverCount > 0 && ` · ${b.handedOverCount} handed over`}
                  {b.unresolvedCount > 0 && ` · ${b.unresolvedCount} unresolved`}
                  {b.deliveredCount > 0 && ` · ${b.deliveredCount} delivered`}
                  {b.lostCount > 0 && ` · ${b.lostCount} lost`}
                </div>
              </div>
              {b.availableCount === b.count && (
                <div className="row no-print">
                  <button className="secondary" onClick={() => setEditing(b)}>
                    Edit
                  </button>
                  <button
                    className="secondary"
                    onClick={() => {
                      if (confirm(`Delete bundle ${b.bundleId}?`)) api.deleteBundle(b.bundleId).then(load, (e: ApiError) => setError(e.message))
                    }}
                  >
                    Delete
                  </button>
                </div>
              )}
            </li>
          ))}
        </ul>
      </section>
    </>
  )
}

function BundleForm(props: { title: string; initial?: Bundle; onSubmit: (b: BundleInput) => Promise<void>; onCancel?: () => void }) {
  const init = props.initial
  const [item, setItem] = useState<SizeChoice>(
    init ? { category: init.category, size: init.size, ...(init.otherDescription ? { otherDescription: init.otherDescription } : {}) } : emptyItem(),
  )
  const [type, setType] = useState(init?.type ?? '')
  const [count, setCount] = useState(init ? String(init.count) : '')
  return (
    <Form
      title={props.title}
      submit={init ? 'Save' : 'Add bundle'}
      onSubmit={async () => {
        await props.onSubmit({ ...item, ...(type.trim() ? { type: type.trim() } : {}), count: Number(count) })
        if (!init) {
          setType('')
          setCount('')
        }
      }}
      footer={
        props.onCancel && (
          <button type="button" className="secondary" onClick={props.onCancel}>
            Cancel
          </button>
        )
      }
    >
      <ItemPicker value={item} onChange={setItem} />
      <Field label='Type (optional, e.g. "T-shirt", "Woollen")' value={type} onChange={(t) => setType(t.slice(0, 30))} required={false} />
      <Field label="Number of pieces" value={count} onChange={setCount} inputMode="numeric" />
    </Form>
  )
}
