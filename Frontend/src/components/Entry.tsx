// avoid-ai-design-ignore: I3 (Check confirms a copy action)
import { useEffect, useState } from 'react'
import { Check, Copy, RotateCcw, Waypoints } from 'lucide-react'
import type { AskResponse, Grounding } from '../types/api'
import { fmtCost, fmtDuration, fmtInt, plural } from '../lib/format'
import { CitationContext } from '../lib/citations'
import { RichText } from './RichText'
import { AnswerBlocks } from './AnswerBlocks'
import { SourceLedger } from './SourceLedger'

export interface ThreadEntry {
  key: string
  question: string
  /** Platforms the question was limited to when it was asked */
  scope: string[]
  status: 'pending' | 'done' | 'error'
  startedAt: number
  response?: AskResponse
  error?: string
}

interface Props {
  entry: ThreadEntry
  onOpenTrace: (traceId: string) => void
  onRetry: (entry: ThreadEntry) => void
  traceOpen: boolean
}

const groundingText: Record<Grounding, string> = {
  grounded: 'Every claim cited',
  partial: 'Partly documented',
  computed: 'Computed from the index',
  not_found: 'Not in the index',
}

export function Entry({ entry, onOpenTrace, onRetry, traceOpen }: Props) {
  return (
    <article className="entry">
      <h2 className="entry__q">{entry.question}</h2>
      {entry.scope.length > 0 && (
        <p className="entry__scope">
          Only {entry.scope.join(', ')}
        </p>
      )}
      {entry.status === 'pending' && <Pending startedAt={entry.startedAt} />}
      {entry.status === 'error' && (
        <div className="entry__error" role="alert">
          <p>The backend didn't answer: {entry.error}</p>
          <button className="btn btn--quiet" onClick={() => onRetry(entry)}>
            <RotateCcw size={14} strokeWidth={1.5} aria-hidden />
            Try again
          </button>
        </div>
      )}
      {entry.status === 'done' && entry.response && (
        <Answer res={entry.response} onOpenTrace={onOpenTrace} traceOpen={traceOpen} />
      )}
    </article>
  )
}

function Pending({ startedAt }: { startedAt: number }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 100)
    return () => clearInterval(t)
  }, [])
  const elapsed = now - startedAt
  const step = elapsed < 500 ? 'Resolving product names' : elapsed < 1100 ? 'Querying the knowledge store' : 'Writing the answer from results'
  return (
    <div className="pending" aria-live="polite">
      <span className="pending__bar" aria-hidden />
      <span>{step}</span>
      <span className="pending__time num">{(elapsed / 1000).toFixed(1)} s</span>
    </div>
  )
}

function Answer({ res, onOpenTrace, traceOpen }: { res: AskResponse; onOpenTrace: (id: string) => void; traceOpen: boolean }) {
  const [active, setActive] = useState<number | null>(null)
  const [copied, setCopied] = useState(false)
  const u = res.usage

  const copy = async () => {
    const refs = res.citations.map((c) => `[${c.index}] ${c.title}: ${c.url}`).join('\n')
    await navigator.clipboard.writeText(refs ? `${res.answer}\n\n${refs}` : res.answer)
    setCopied(true)
    setTimeout(() => setCopied(false), 1400)
  }

  return (
    <CitationContext.Provider value={{ answerId: res.id, citations: res.citations, active, setActive }}>
      <div className={`answer answer--${res.grounding}`}>
        <RichText text={res.answer} />
        <AnswerBlocks blocks={res.blocks} />
        <SourceLedger citations={res.citations} />
        <footer className="answer__foot">
          <span className={`grounding grounding--${res.grounding}`}>{groundingText[res.grounding]}</span>
          <span className="answer__usage num">
            {plural(u.llm_calls, 'LLM call')}, {fmtInt(u.input_tokens + u.output_tokens)} tokens, {fmtCost(u.cost_usd)},{' '}
            {fmtDuration(u.latency_ms)}
          </span>
          <span className="answer__actions">
            <button className="btn btn--quiet" onClick={copy}>
              {copied ? <Check size={14} strokeWidth={1.5} aria-hidden /> : <Copy size={14} strokeWidth={1.5} aria-hidden />}
              {copied ? 'Copied' : 'Copy'}
            </button>
            <button
              className={`btn btn--quiet${traceOpen ? ' is-on' : ''}`}
              onClick={() => onOpenTrace(res.trace_id)}
              aria-pressed={traceOpen}
            >
              <Waypoints size={14} strokeWidth={1.5} aria-hidden />
              Trace
            </button>
          </span>
        </footer>
      </div>
    </CitationContext.Provider>
  )
}
