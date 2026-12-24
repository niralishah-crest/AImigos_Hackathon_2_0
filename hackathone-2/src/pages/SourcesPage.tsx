import { useCallback, useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { api } from '../api/client'
import type { DataSource } from '../types/api'
import { CategoryMark } from '../components/AnswerBlocks'
import { fmtInt, relativeTime } from '../lib/format'

const exampleConfig = `- name: datadog-extras
  platform: Datadog
  category_default: Observability
  type: git
  repo: https://github.com/DataDog/integrations-extras
  integration_glob: "*/manifest.json"
  parser: json_manifest
  field_paths:
    name: display_on_public_website_name
    version: version`

export function SourcesPage() {
  const [sources, setSources] = useState<DataSource[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [queued, setQueued] = useState<Record<string, string>>({})

  const load = useCallback(() => {
    api.sources().then(
      (s) => {
        setSources(s)
        setError(null)
      },
      (e: Error) => setError(e.message),
    )
  }, [])

  useEffect(load, [load])

  const reindex = async (id: string | null) => {
    const k = id ?? '*'
    setQueued((q) => ({ ...q, [k]: 'queued' }))
    try {
      const { run_id } = await api.reindex(id)
      setQueued((q) => ({ ...q, [k]: run_id }))
    } catch {
      setQueued((q) => ({ ...q, [k]: 'failed' }))
    }
  }

  const total = sources?.reduce((n, s) => n + s.integrations, 0) ?? 0

  return (
    <div className="page">
      <header className="page__head">
        <div>
          <h1 className="page__title">Sources</h1>
          <p className="page__sub">
            {sources ? `${sources.length} sources, ${fmtInt(total)} integrations. Re-runs only process integrations whose files changed.` : 'Loading sources'}
          </p>
        </div>
        <button className="btn btn--secondary" onClick={() => reindex(null)} disabled={queued['*'] === 'queued'}>
          <RefreshCw size={14} strokeWidth={1.5} aria-hidden />
          {queued['*'] && queued['*'] !== 'queued' && queued['*'] !== 'failed' ? `Started ${queued['*']}` : 'Re-index all'}
        </button>
      </header>

      {error && (
        <p className="page__error">
          Couldn't load sources: {error}.{' '}
          <button className="link" onClick={load}>
            Retry
          </button>
        </p>
      )}

      <div className="page__grid">
        <div className="table-wrap panel">
          <table className="table table--page">
            <thead>
              <tr>
                <th>Source</th>
                <th>Platform</th>
                <th>Parser</th>
                <th className="r">Integrations</th>
                <th>Last run</th>
                <th className="r">New</th>
                <th className="r">Changed</th>
                <th className="r">Skipped</th>
                <th className="r">LLM tokens</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {sources?.map((s) => {
                const r = s.last_run
                const q = queued[s.id]
                return (
                  <tr key={s.id}>
                    <td>
                      <a href={s.location} target="_blank" rel="noreferrer">
                        {s.name}
                      </a>
                      <div className="cell-sub">
                        {s.type === 'git' ? 'git' : 'web'}
                        {s.commit_sha && (
                          <>
                            {' '}
                            at <code>{s.commit_sha}</code>
                          </>
                        )}
                      </div>
                    </td>
                    <td>
                      {s.platform}
                      <div className="cell-sub">
                        <CategoryMark category={s.category_default} />
                      </div>
                    </td>
                    <td>
                      <code>{s.parser}</code>
                    </td>
                    <td className="r num">{s.integrations}</td>
                    <td>
                      {r ? (
                        <>
                          <span className={r.status === 'error' ? 'no' : undefined}>
                            {r.status === 'error' ? 'Failed' : relativeTime(r.finished_at)}
                          </span>
                          <div className="cell-sub">
                            <code>{r.run_id}</code>
                          </div>
                        </>
                      ) : (
                        <span className="muted">Never</span>
                      )}
                    </td>
                    <td className="r num">{r ? r.new : '—'}</td>
                    <td className="r num">{r ? r.changed : '—'}</td>
                    <td className="r num muted">{r ? r.skipped : '—'}</td>
                    <td className="r num">{r ? (r.tokens ? fmtInt(r.tokens) : <span className="muted">0</span>) : '—'}</td>
                    <td className="r">
                      <button className="btn btn--quiet" onClick={() => reindex(s.id)} disabled={q === 'queued'}>
                        {q === 'queued' ? 'Starting' : q && q !== 'failed' ? 'Started' : q === 'failed' ? 'Failed, retry' : 'Re-run'}
                      </button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>

        <aside className="panel onboard">
          <h2 className="onboard__title">Add a source</h2>
          <p>
            Append an entry to <code>sources.yaml</code> and re-index. Pick one of the existing parsers, no code changes needed.
          </p>
          <pre className="onboard__code">{exampleConfig}</pre>
          <p className="muted">
            Parsers: <code>json_manifest</code>, <code>yaml_manifest</code>, <code>yaml_integration</code>, <code>json_connector</code>,{' '}
            <code>json_solution</code>, <code>conf_files</code>, <code>readme_llm</code>
          </p>
        </aside>
      </div>
    </div>
  )
}
