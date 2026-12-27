import { ExternalLink } from 'lucide-react'
import type { Citation, CitationKind } from '../types/api'
import { citeAnchor, useCitations } from '../lib/citations'

const kindLabel: Record<CitationKind, string> = {
  code: 'Code',
  manifest: 'Manifest',
  config: 'Config',
  readme: 'README',
  changelog: 'Changelog',
  vendor_doc: 'Vendor docs',
}

export function SourceLedger({ citations }: { citations: Citation[] }) {
  const ctx = useCitations()
  if (!citations.length) return null
  return (
    <section className="ledger" aria-label="Sources">
      <h4 className="ledger__title">Sources</h4>
      <ol className="ledger__list">
        {citations.map((c) => (
          <li
            key={c.index}
            id={ctx ? citeAnchor(ctx.answerId, c.index) : undefined}
            className={`ledger__row${ctx?.active === c.index ? ' is-active' : ''}`}
            onMouseEnter={() => ctx?.setActive(c.index)}
            onMouseLeave={() => ctx?.setActive(null)}
          >
            <span className="ledger__num num">{c.index}</span>
            <div className="ledger__body">
              <a href={c.url} target="_blank" rel="noreferrer" className="ledger__link">
                {c.title}
                <ExternalLink size={12} strokeWidth={1.5} aria-hidden />
              </a>
              <div className="ledger__meta">
                <code className="ledger__path">{c.path}</code>
                {c.lines && (
                  <span className="ledger__lines num">
                    L{c.lines[0]}–{c.lines[1]}
                  </span>
                )}
              </div>
              {c.snippet && <pre className="ledger__snippet">{c.snippet}</pre>}
            </div>
            <span className="ledger__kind">
              {kindLabel[c.kind]}
              {c.platform && <span className="ledger__platform">{c.platform}</span>}
            </span>
          </li>
        ))}
      </ol>
    </section>
  )
}
