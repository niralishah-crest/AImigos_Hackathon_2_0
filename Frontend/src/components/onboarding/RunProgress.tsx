import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import type { RunSummary } from '../../types/api'
import { fmtInt } from '../../lib/format'

const POLL_MS = 2000

export function RunProgress({ runId, what, onFinished }: { runId: string; what: string; onFinished: () => void }) {
  const [run, setRun] = useState<RunSummary | null>(null)

  useEffect(() => {
    let timer: number | undefined
    let live = true
    const poll = async () => {
      // A failed poll is retried: the run itself carries on in the backend.
      const current = await api.runs('index').then(
        (runs) => runs.find((r) => r.id === runId),
        () => undefined,
      )
      if (!live) return
      if (current && current.status !== 'running') {
        setRun({ ...current })
        onFinished()
        return
      }
      timer = window.setTimeout(poll, POLL_MS)
    }
    void poll()
    return () => {
      live = false
      window.clearTimeout(timer)
    }
  }, [runId, onFinished])

  if (!run) {
    return (
      <p className="onboard__note" role="status">
        {what} is saved. Indexing is running and can take a few minutes. You can leave this page.
      </p>
    )
  }

  const { counts, failures = [] } = run
  const summary = counts
    ? `${fmtInt(counts.new)} new, ${fmtInt(counts.changed)} updated, ${fmtInt(counts.failed)} failed.`
    : ''
  return (
    <div role="status">
      <p className={`onboard__note${failures.length ? ' is-bad' : ''}`}>
        {what}: indexing finished{failures.length ? ' with problems' : ''}. {summary}
      </p>
      {failures.length > 0 && (
        <ul>
          {failures.slice(0, 10).map((failure) => (
            <li key={failure}>{failure}</li>
          ))}
          {failures.length > 10 && <li>and {failures.length - 10} more</li>}
        </ul>
      )}
    </div>
  )
}
