import { useEffect, useState } from 'react'
import { ChevronRight, X } from 'lucide-react'
import { api } from '../api/client'
import type { Trace, TraceStep, TraceStepType } from '../types/api'
import { fmtCost, fmtDateTime, fmtDuration, fmtInt } from '../lib/format'

const typeLabel: Record<TraceStepType, string> = {
  plan: 'Plan',
  tool: 'Tool',
  llm: 'LLM',
  parse: 'Parse',
  cache: 'Cache',
}

export function TracePanel({ traceId, onClose }: { traceId: string; onClose: () => void }) {
  const [trace, setTrace] = useState<Trace | null>(null)
  const [error, setError] = useState<string | null>(null)

  // The parent keys this component by traceId, so state starts fresh per trace
  useEffect(() => {
    let live = true
    api.trace(traceId).then(
      (t) => live && setTrace(t),
      (e: Error) => live && setError(e.message),
    )
    return () => {
      live = false
    }
  }, [traceId])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <aside className="trace" aria-label="Trace">
      <header className="trace__head">
        <div>
          <h3 className="trace__title">{trace?.kind === 'index' ? 'Indexing run' : 'Agent run'}</h3>
          <code className="trace__id">{traceId}</code>
        </div>
        <button className="icon-btn" onClick={onClose} aria-label="Close trace">
          <X size={16} strokeWidth={1.5} />
        </button>
      </header>
      {error && <p className="trace__error">Couldn't load this trace: {error}</p>}
      {!trace && !error && <div className="trace__loading">Loading trace</div>}
      {trace && <TraceBody trace={trace} />}
    </aside>
  )
}

function TraceBody({ trace }: { trace: Trace }) {
  const t = trace.totals
  return (
    <div className="trace__body">
      <p className="trace__label">{trace.label}</p>
      <dl className="trace__stats">
        <div>
          <dt>Duration</dt>
          <dd className="num">{fmtDuration(trace.duration_ms)}</dd>
        </div>
        <div>
          <dt>LLM calls</dt>
          <dd className="num">{t.llm_calls}</dd>
        </div>
        <div>
          <dt>Tokens in / out</dt>
          <dd className="num">
            {fmtInt(t.input_tokens)} / {fmtInt(t.output_tokens)}
          </dd>
        </div>
        <div>
          <dt>Cost</dt>
          <dd className="num">{fmtCost(t.cost_usd)}</dd>
        </div>
      </dl>
      <p className="trace__sub">
        {fmtDateTime(trace.started_at)}
        {trace.model && (
          <>
            , <code>{trace.model}</code>
          </>
        )}
        {trace.status === 'error' && <span className="no">, failed</span>}
      </p>

      <h4 className="trace__section">Steps</h4>
      <ol className="steps">
        {trace.steps.map((s) => (
          <Step key={s.id} step={s} total={trace.duration_ms} />
        ))}
      </ol>
    </div>
  )
}

function Step({ step, total }: { step: TraceStep; total: number }) {
  const [open, setOpen] = useState(false)
  const left = (step.offset_ms / total) * 100
  const width = Math.max((step.duration_ms / total) * 100, 0.8)
  const hasDetail = Boolean(step.input || step.output)

  return (
    <li className={`step step--${step.type}${open ? ' is-open' : ''}`}>
      <button className="step__row" onClick={() => setOpen(!open)} disabled={!hasDetail} aria-expanded={open}>
        <ChevronRight size={14} strokeWidth={1.5} className="step__chev" aria-hidden />
        <span className="step__type">{typeLabel[step.type]}</span>
        <span className="step__name">{step.name}</span>
        <span className="step__dur num">{fmtDuration(step.duration_ms)}</span>
      </button>
      <div className="step__track" aria-hidden>
        <span style={{ left: `${left}%`, width: `${Math.min(width, 100 - left)}%` }} />
      </div>
      {open && (
        <div className="step__detail">
          {step.input && <pre>{step.input}</pre>}
          {step.output && <p>{step.output}</p>}
          <p className="step__meta num">
            {step.rows !== null && <span>{fmtInt(step.rows)} rows</span>}
            {step.tokens && (
              <span>
                {fmtInt(step.tokens.input)} in, {fmtInt(step.tokens.output)} out
              </span>
            )}
            {step.cost_usd !== null && <span>{fmtCost(step.cost_usd)}</span>}
            {step.citations && step.citations.length > 0 && <span>citations {step.citations.join(', ')}</span>}
          </p>
        </div>
      )}
    </li>
  )
}
