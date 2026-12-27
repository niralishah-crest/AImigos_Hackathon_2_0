import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { PanelLeftClose, PanelLeftOpen } from 'lucide-react'
import { api } from '../api/client'
import type { Overview } from '../types/api'
import { Composer } from '../components/Composer'
import { CoverageOverview } from '../components/CoverageOverview'
import { Entry, type ThreadEntry } from '../components/Entry'
import { SampleQuestions } from '../components/SampleQuestions'
import { TracePanel } from '../components/TracePanel'

let seq = 0

export function AskPage({ overview }: { overview: Overview | null }) {
  const [entries, setEntries] = useState<ThreadEntry[]>([])
  const [conversationId, setConversationId] = useState<string | null>(null)
  const [traceId, setTraceId] = useState<string | null>(null)
  const [scope, setScope] = useState<string[]>([])
  const [sideOpen, setSideOpen] = useState(true)
  const lastKey = useRef<string | null>(null)

  const busy = entries.some((e) => e.status === 'pending')
  const asked = useMemo(() => new Set(entries.map((e) => e.question)), [entries])

  const run = useCallback(
    async (question: string, key: string, platforms: string[]) => {
      try {
        const res = await api.ask({
          question,
          conversation_id: conversationId,
          scope: platforms.length ? { platforms } : null,
        })
        setConversationId(res.conversation_id)
        setEntries((xs) => xs.map((x) => (x.key === key ? { ...x, status: 'done', response: res } : x)))
      } catch (err) {
        const message = err instanceof Error ? err.message : 'unknown error'
        setEntries((xs) => xs.map((x) => (x.key === key ? { ...x, status: 'error', error: message } : x)))
      }
    },
    [conversationId],
  )

  const ask = (question: string) => {
    if (busy) return
    const key = `e${++seq}`
    lastKey.current = key
    setEntries((xs) => [...xs, { key, question, scope, status: 'pending', startedAt: Date.now() }])
    void run(question, key, scope)
  }

  const retry = (entry: ThreadEntry) => {
    setEntries((xs) => xs.map((x) => (x.key === entry.key ? { ...x, status: 'pending', startedAt: Date.now(), error: undefined } : x)))
    void run(entry.question, entry.key, entry.scope)
  }

  const reset = () => {
    setEntries([])
    setConversationId(null)
    setTraceId(null)
  }

  // Bring the newest question to the top of the reading area
  useEffect(() => {
    const key = lastKey.current
    if (!key) return
    lastKey.current = null
    requestAnimationFrame(() => {
      document.querySelector(`[data-entry="${key}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  }, [entries.length])

  const closeTrace = useCallback(() => setTraceId(null), [])
  const SideIcon = sideOpen ? PanelLeftClose : PanelLeftOpen

  return (
    <div className={`ask${traceId ? ' has-trace' : ''}${sideOpen ? '' : ' side-closed'}`}>
      {sideOpen && (
        <SampleQuestions
          onPick={ask}
          onNew={reset}
          asked={asked}
          disabled={busy}
          overview={overview}
          scope={scope}
          onScopeChange={setScope}
        />
      )}
      <main className="ask__main">
        <div className="ask__bar">
          <button
            className="icon-btn"
            onClick={() => setSideOpen(!sideOpen)}
            aria-label={sideOpen ? 'Hide sidebar' : 'Show sidebar'}
            aria-expanded={sideOpen}
            title={sideOpen ? 'Hide sidebar' : 'Show sidebar'}
          >
            <SideIcon size={16} strokeWidth={1.5} />
          </button>
        </div>
        <div className="ask__scroll">
          <div className="ask__column">
            {entries.length === 0 ? (
              <CoverageOverview data={overview} />
            ) : (
              entries.map((e) => (
                <div key={e.key} data-entry={e.key}>
                  <Entry
                    entry={e}
                    onRetry={retry}
                    onOpenTrace={(id) => setTraceId((cur) => (cur === id ? null : id))}
                    traceOpen={Boolean(e.response && traceId === e.response.trace_id)}
                  />
                </div>
              ))
            )}
          </div>
        </div>
        <div className="ask__composer">
          <div className="ask__column">
            <Composer onSubmit={ask} busy={busy} scope={scope} onClearScope={() => setScope([])} />
          </div>
        </div>
      </main>
      {traceId && <TracePanel key={traceId} traceId={traceId} onClose={closeTrace} />}
    </div>
  )
}
