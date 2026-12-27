import { useState } from 'react'
import type { FormEvent } from 'react'
import { api } from '../../api/client'
import type { OnboardingInfo, ProductDraft, ProductMatch, ProductPreview } from '../../types/api'

const keyOf = (m: ProductMatch) => `${m.source}/${m.name}`

interface Props {
  products: OnboardingInfo['products']
  busy: boolean
  onStarted: (runId: string, what: string) => void
}

export function ProductForm({ products, busy, onStarted }: Props) {
  const [name, setName] = useState('')
  const [vendor, setVendor] = useState('')
  const [aliases, setAliases] = useState('')
  const [preview, setPreview] = useState<ProductPreview | null>(null)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [working, setWorking] = useState<'find' | 'add' | null>(null)
  const [error, setError] = useState<string | null>(null)

  const edit = (set: (value: string) => void) => (value: string) => {
    set(value)
    setPreview(null)
    setError(null)
  }

  const find = async (draft: ProductDraft) => {
    setWorking('find')
    setError(null)
    try {
      const found = await api.previewProduct(draft)
      setPreview(found)
      setPicked(new Set(found.platforms.flatMap((p) => p.matches.filter((m) => m.selected).map(keyOf))))
    } catch (e) {
      setPreview(null)
      setError((e as Error).message)
    } finally {
      setWorking(null)
    }
  }

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const typed = name.trim()
    // "okta" means the existing "Okta", not a second product.
    const existing = products.find((p) => p.name.toLowerCase() === typed.toLowerCase())
    if (existing) setName(existing.name)
    void find({
      name: existing?.name ?? typed,
      vendor: vendor.trim() || null,
      aliases: aliases
        .split(',')
        .map((a) => a.trim())
        .filter(Boolean),
    })
  }

  const extend = (product: string) => {
    const taken = new Set(preview!.conflicts.map((c) => c.name.toLowerCase()))
    const rest = preview!.product.aliases.filter((a) => !taken.has(a.toLowerCase()))
    setName(product)
    setAliases(rest.join(', '))
    setVendor('')
    void find({ name: product, vendor: null, aliases: rest })
  }

  const add = async () => {
    if (!preview) return
    setWorking('add')
    setError(null)
    const selections = preview.platforms
      .flatMap((p) => p.matches)
      .filter((m) => picked.has(keyOf(m)))
      .map(({ source, name }) => ({ source, name }))
    try {
      const { run_id } = await api.addProduct(preview.product, selections)
      onStarted(run_id, preview.product.name)
      setPreview(null)
      setName('')
      setVendor('')
      setAliases('')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setWorking(null)
    }
  }

  const toggle = (m: ProductMatch) =>
    setPicked((current) => {
      const next = new Set(current)
      if (!next.delete(keyOf(m))) next.add(keyOf(m))
      return next
    })

  const conflict = preview?.conflicts[0]

  return (
    <>
      <p className="onboard__hint">
        Type a product, such as Zscaler Private Access. We look for it on every indexed platform, and you choose what to add.
      </p>
      <form className="fields" onSubmit={submit}>
        <label className="field">
          <span className="field__label">Product name</span>
          <input className="field__input" disabled={working !== null} value={name} onChange={(e) => edit(setName)(e.target.value)} maxLength={100} required />
        </label>
        <label className="field">
          <span className="field__label">Vendor (optional)</span>
          <input className="field__input" disabled={working !== null} value={vendor} onChange={(e) => edit(setVendor)(e.target.value)} maxLength={100} />
        </label>
        <label className="field">
          <span className="field__label">Other names, separated by commas (optional)</span>
          <input className="field__input" disabled={working !== null} value={aliases} onChange={(e) => edit(setAliases)(e.target.value)} />
        </label>
        <button className="btn btn--secondary" disabled={!name.trim() || working !== null}>
          {working === 'find' ? 'Searching' : 'Find'}
        </button>
      </form>

      {error && (
        <p className="onboard__note is-bad" role="alert">
          {error}
        </p>
      )}

      {preview && (
        <>
          {conflict && (
            <p className="onboard__note is-bad" role="alert">
              "{conflict.name}" already belongs to {conflict.product}. Remove it, or{' '}
              <button className="link" onClick={() => extend(conflict.product)} disabled={working !== null}>
                add to {conflict.product} instead
              </button>
              .
            </p>
          )}
          {preview.exists && (
            <p className="onboard__note">{preview.product.name} already exists. Your choices are added to it.</p>
          )}
          <ul className="found" aria-label="Matches by platform">
            {preview.platforms.map((p) => (
              <li className="found__platform" key={p.source}>
                <span className="found__name">{p.platform}</span>
                <div>
                  {p.error ? (
                    <span className="undoc">
                      Couldn't check: {p.error}{' '}
                      <button className="link" onClick={() => void find(preview.product)} disabled={working !== null}>
                        Retry
                      </button>
                    </span>
                  ) : p.matches.length === 0 ? (
                    <span className="muted">No match</span>
                  ) : (
                    p.matches.map((m) => (
                      <div key={keyOf(m)}>
                        <label className="pick">
                          <input
                            type="checkbox"
                            checked={m.status === 'indexed' || picked.has(keyOf(m))}
                            disabled={m.status === 'indexed'}
                            onChange={() => toggle(m)}
                          />
                          <span>
                            {m.title} {m.reason && <span className="muted">{m.reason}</span>}
                            {m.status === 'other_product' && <span className="muted">; tick to move it here</span>}
                          </span>
                        </label>
                        {m.apps.length > 0 && <p className="pick__apps">{m.apps.map((a) => a.title).join(', ')}</p>}
                      </div>
                    ))
                  )}
                </div>
              </li>
            ))}
          </ul>
          <div className="onboard__bar">
            <button className="btn btn--primary" onClick={() => void add()} disabled={busy || working !== null || !!conflict}>
              {working === 'add' ? 'Adding' : picked.size ? `Add and index ${picked.size}` : 'Save product only'}
            </button>
            {busy && <span className="muted">Wait for the current indexing run to finish.</span>}
          </div>
        </>
      )}
    </>
  )
}
