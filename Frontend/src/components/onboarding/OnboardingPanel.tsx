import { useCallback, useEffect, useState } from 'react'
import { api } from '../../api/client'
import type { OnboardingInfo } from '../../types/api'
import { ProductForm } from './ProductForm'
import { RunProgress } from './RunProgress'
import { SourceForm } from './SourceForm'

type Mode = 'product' | 'source'

const modes: { id: Mode; label: string }[] = [
  { id: 'product', label: 'Target product' },
  { id: 'source', label: 'Source' },
]

export function OnboardingPanel({ onIndexed }: { onIndexed: () => void }) {
  const [info, setInfo] = useState<OnboardingInfo | null>(null)
  const [mode, setMode] = useState<Mode>('product')
  const [run, setRun] = useState<{ id: string; what: string } | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    // An older backend has no onboarding routes: leave the panel out.
    api.onboarding().then(setInfo, () => setInfo(null))
  }, [])

  useEffect(load, [load])

  const finished = useCallback(() => {
    setBusy(false)
    load()
    onIndexed()
  }, [load, onIndexed])

  const started = (id: string, what: string) => {
    setBusy(true)
    setRun({ id, what })
  }

  if (!info) return null

  return (
    <section className="panel onboard" aria-labelledby="onboard-title">
      <div className="onboard__head">
        <h2 className="onboard__title" id="onboard-title">
          Add
        </h2>
        {info.enabled && (
          <div className="seg" role="group" aria-label="What to add">
            {modes.map((m) => (
              <button
                key={m.id}
                aria-pressed={mode === m.id}
                className={`seg__btn${mode === m.id ? ' is-on' : ''}`}
                onClick={() => setMode(m.id)}
              >
                {m.label}
              </button>
            ))}
          </div>
        )}
      </div>

      {!info.enabled ? (
        <p className="onboard__note">
          Adding products and sources is turned off on this deployment. Run IntegrationAtlas locally to add them.
        </p>
      ) : (
        <>
          <div hidden={mode !== 'product'}>
            <ProductForm products={info.products} busy={busy} onStarted={started} />
          </div>
          <div hidden={mode !== 'source'}>
            <SourceForm info={info} busy={busy} onStarted={started} />
          </div>
        </>
      )}

      {run && <RunProgress key={run.id} runId={run.id} what={run.what} onFinished={finished} />}
    </section>
  )
}
