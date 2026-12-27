import { useCallback, useEffect, useState } from 'react'
import { api } from '../api/client'
import type { RunSummary } from '../types/api'
import { TracePanel } from '../components/TracePanel'
import { fmtCost, fmtDateTime, fmtDuration, fmtInt } from '../lib/format'

type Filter = 'all' | 'agent' | 'index'

const filters: { id: Filter; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'agent', label: 'Questions' },
  { id: 'index', label: 'Indexing' },
]

export function RunsPage() {
  const [filter, setFilter] = useState<Filter>('all')
  const [result, setResult] = useState<{ filter: Filter; runs?: RunSummary[]; error?: string } | null>(null)
  const [selected, setSelected] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    api.runs(filter === 'all' ? undefined : filter).then(
      (runs) => live && setResult({ filter, runs }),
      (e: Error) => live && setResult({ filter, error: e.message }),
    )
    return () => {
      live = false
    }
  }, [filter])

  const current = result?.filter === filter ? result : null
  const runs = current?.runs ?? null
  const error = current?.error ?? null

  const close = useCallback(() => setSelected(null), [])

  const totals = runs?.reduce(
    (a, r) => ({ tokens: a.tokens + r.tokens, cost: a.cost + r.cost_usd, calls: a.calls + r.llm_calls }),
    { tokens: 0, cost: 0, calls: 0 },
  )

  return (
    <div className={`runs${selected ? ' has-trace' : ''}`}>
      <div className="page">
        <header className="page__head">
          <div>
            <h1 className="page__title">Runs</h1>
            <p className="page__sub">
              {totals
                ? `${fmtInt(totals.calls)} LLM calls, ${fmtInt(totals.tokens)} tokens, ${fmtCost(totals.cost)} across ${runs!.length} runs`
                : 'Loading runs'}
            </p>
          </div>
          <div className="seg" role="tablist" aria-label="Run type">
            {filters.map((f) => (
              <button
                key={f.id}
                role="tab"
                aria-selected={filter === f.id}
                className={`seg__btn${filter === f.id ? ' is-on' : ''}`}
                onClick={() => setFilter(f.id)}
              >
                {f.label}
              </button>
            ))}
          </div>
        </header>

        {error && <p className="page__error">Couldn't load runs: {error}</p>}

        <div className="table-wrap panel">
          <table className="table table--page table--clickable">
            <thead>
              <tr>
                <th>Run</th>
                <th>Started</th>
                <th className="r">Duration</th>
                <th className="r">LLM calls</th>
                <th className="r">Tokens</th>
                <th className="r">Cost</th>
              </tr>
            </thead>
            <tbody>
              {runs?.map((r) => (
                <tr
                  key={r.id}
                  className={selected === r.id ? 'is-selected' : undefined}
                  onClick={() => setSelected(r.id)}
                  onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && (e.preventDefault(), setSelected(r.id))}
                  tabIndex={0}
                >
                  <td>
                    <span className="run-label">{r.label}</span>
                    <div className="cell-sub">
                      {r.kind === 'agent' ? 'Question' : 'Indexing'}, <code>{r.id}</code>
                      {r.status === 'error' && <span className="no">, failed</span>}
                      {r.status === 'running' && <span>, running</span>}
                    </div>
                  </td>
                  <td className="num">{fmtDateTime(r.started_at)}</td>
                  <td className="r num">{fmtDuration(r.duration_ms)}</td>
                  <td className="r num">{r.llm_calls}</td>
                  <td className="r num">{fmtInt(r.tokens)}</td>
                  <td className="r num">{fmtCost(r.cost_usd)}</td>
                </tr>
              ))}
              {runs?.length === 0 && (
                <tr>
                  <td colSpan={6} className="muted">
                    Nothing here yet. Questions you ask and index runs you start will show up with their cost and steps.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
      {selected && <TracePanel key={selected} traceId={selected} onClose={close} />}
    </div>
  )
}
