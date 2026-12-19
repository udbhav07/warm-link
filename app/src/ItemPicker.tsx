// Category + size (+ description for Others), shared by bundles and request lines (FR-4.1, FR-4.2, FR-5.1).
import { CATEGORIES, sizesFor, type Category, type SizeChoice } from './api'
import { Field } from './ui'

export function ItemPicker(props: { value: SizeChoice; onChange: (v: SizeChoice) => void }) {
  const { value } = props
  const sizes = sizesFor(value.category)

  function setCategory(category: Category) {
    const nextSizes = sizesFor(category)
    props.onChange({ category, size: nextSizes ? nextSizes[0][0] : '', ...(category === 'others' ? { otherDescription: '' } : {}) })
  }

  return (
    <>
      <div className="row">
        <label className="field">
          <span>Category</span>
          <select value={value.category} onChange={(e) => setCategory(e.target.value as Category)}>
            {CATEGORIES.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
        </label>
        {sizes ? (
          <label className="field">
            <span>Size</span>
            <select value={value.size} onChange={(e) => props.onChange({ ...value, size: e.target.value })}>
              {sizes.map(([v, label]) => (
                <option key={v} value={v}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <Field label="Size" value={value.size} onChange={(size) => props.onChange({ ...value, size: size.slice(0, 20) })} />
        )}
      </div>
      {value.category === 'others' && (
        <Field
          label="What is it? (up to 50 characters)"
          value={value.otherDescription ?? ''}
          onChange={(d) => props.onChange({ ...value, otherDescription: d.slice(0, 50) })}
        />
      )}
    </>
  )
}
