import { useState } from 'react'
import type { FormEvent } from 'react'
import { api } from '../../api/client'
import type { Category, OnboardingInfo, RepositoryFormat, RepositoryPreview } from '../../types/api'
import { fmtCount, fmtInt } from '../../lib/format'

interface Props {
  info: OnboardingInfo
  busy: boolean
  onStarted: (runId: string, what: string) => void
}

export function SourceForm({ info, busy, onStarted }: Props) {
  const [url, setUrl] = useState('')
  const [preview, setPreview] = useState<RepositoryPreview | null>(null)
  const [format, setFormat] = useState<RepositoryFormat | null>(null)
  const [platform, setPlatform] = useState('')
  const [category, setCategory] = useState<Category>('SIEM')
  const [all, setAll] = useState(false)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [filter, setFilter] = useState('')
  const [working, setWorking] = useState<'check' | 'add' | null>(null)
  const [error, setError] = useState<string | null>(null)

  const choose = (next: RepositoryFormat | null) => {
    setFormat(next)
    setPlatform(next?.platform ?? '')
    if (next) setCategory(next.category)
    setAll(next?.units.length === 1)
    setPicked(new Set())
    setFilter('')
  }

  const check = async (event: FormEvent) => {
    event.preventDefault()
    setWorking('check')
    setError(null)
    setPreview(null)
    try {
      const found = await api.previewSource(url.trim())
      setPreview(found)
      choose(found.formats[0] ?? null)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setWorking(null)
    }
  }

  const available = format?.units.filter((u) => !u.indexed) ?? []
  const shown = format?.units.filter((u) => u.name.toLowerCase().includes(filter.trim().toLowerCase())) ?? []
  const count = all ? available.length : picked.size

  const add = async () => {
    if (!preview || !format) return
    setWorking('add')
    setError(null)
    try {
      const { run_id } = await api.addSource({
        url: preview.url,
        parser: format.parser,
        platform: platform.trim(),
        category,
        units: all ? null : [...picked],
      })
      onStarted(run_id, preview.url.replace('https://github.com/', ''))
      setPreview(null)
      setUrl('')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setWorking(null)
    }
  }

  const toggle = (name: string) =>
    setPicked((current) => {
      const next = new Set(current)
      if (!next.delete(name)) next.add(name)
      return next
    })

  return (
    <>
      <p className="onboard__hint">
        Paste a public GitHub repository. We detect its format and show what we find before anything is saved.
      </p>
      <form className="fields fields--source" onSubmit={(e) => void check(e)}>
        <label className="field">
          <span className="field__label">Repository URL</span>
          <input
            className="field__input"
            type="url"
            disabled={working !== null}
            placeholder="https://github.com/DataDog/integrations-extras"
            value={url}
            onChange={(e) => {
              setUrl(e.target.value)
              setPreview(null)
              setError(null)
            }}
            required
          />
        </label>
        <button className="btn btn--secondary" disabled={!url.trim() || working !== null}>
          {working === 'check' ? 'Checking' : 'Check'}
        </button>
      </form>
      {working === 'check' && (
        <p className="onboard__note" role="status">
          Reading the repository. Large ones can take a minute.
        </p>
      )}

      {error && (
        <p className="onboard__note is-bad" role="alert">
          {error}
        </p>
      )}

      {preview && !format && (
        <p className="onboard__note is-bad" role="alert">
          This repository's format isn't supported yet. Supported: {preview.supported.join(', ')}.
        </p>
      )}

      {preview && format && (
        <>
          {preview.existing && (
            <p className="onboard__note">
              This repository is already the source "{preview.existing.source}".{' '}
              {available.length
                ? 'Choose what to add to it.'
                : preview.existing.indexes_everything
                  ? 'It indexes everything, so there is nothing to add.'
                  : 'Everything here is indexed already.'}
            </p>
          )}
          <div className="fields fields--details">
            <label className="field">
              <span className="field__label">Format (detected)</span>
              <select
                className="field__input"
                value={format.parser}
                disabled={preview.formats.length === 1}
                onChange={(e) => choose(preview.formats.find((f) => f.parser === e.target.value) ?? null)}
              >
                {preview.formats.map((f) => (
                  <option key={f.parser} value={f.parser}>
                    {f.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span className="field__label">Platform</span>
              <input
                className="field__input"
                value={platform}
                maxLength={100}
                disabled={!!preview.existing}
                onChange={(e) => setPlatform(e.target.value)}
              />
            </label>
            <label className="field">
              <span className="field__label">Category</span>
              <select
                className="field__input"
                value={category}
                disabled={!!preview.existing}
                onChange={(e) => setCategory(e.target.value as Category)}
              >
                {info.categories.map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </select>
            </label>
          </div>
          {format.sample && (
            <p className="onboard__note">
              Sample: {format.sample.name}, {fmtCount(format.sample.use_cases, 'use case')},{' '}
              {fmtCount(format.sample.endpoints, 'endpoint')}, {fmtCount(format.sample.field_mappings, 'field mapping')}
            </p>
          )}

          {available.length > 0 && (
            <>
              <div className="onboard__bar">
                <label className="pick">
                  <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
                  <span>
                    All {fmtInt(available.length)} integrations{preview.existing ? ' not indexed yet' : ''}
                  </span>
                </label>
                {!all && (
                  <input
                    className="field__input"
                    style={{ width: 240 }}
                    aria-label="Filter integrations"
                    placeholder="Filter integrations"
                    value={filter}
                    onChange={(e) => setFilter(e.target.value)}
                  />
                )}
              </div>
              {!all && (
                <div className="units" role="group" aria-label="Integrations">
                  {shown.map((u) => (
                    <label className="pick" key={u.name}>
                      <input
                        type="checkbox"
                        checked={u.indexed || picked.has(u.name)}
                        disabled={u.indexed}
                        onChange={() => toggle(u.name)}
                      />
                      <span>
                        {u.name} {u.indexed && <span className="muted">already added</span>}
                      </span>
                    </label>
                  ))}
                  {shown.length === 0 && <span className="muted">No integration matches</span>}
                </div>
              )}
              <div className="onboard__bar">
                <button
                  className="btn btn--primary"
                  onClick={() => void add()}
                  disabled={busy || working !== null || count === 0 || !platform.trim()}
                >
                  {working === 'add' ? 'Adding' : count ? `Add and index ${fmtInt(count)}` : 'Add and index'}
                </button>
                {busy && <span className="muted">Wait for the current indexing run to finish.</span>}
              </div>
            </>
          )}
        </>
      )}
    </>
  )
}
