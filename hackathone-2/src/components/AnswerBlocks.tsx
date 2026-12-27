// avoid-ai-design-ignore: I3 (ArrowRight marks source → target in field mappings)
import { ArrowRight } from 'lucide-react'
import type {
  AnswerBlock,
  CellValue,
  Category,
  FieldMappingBlock,
  LicenseAvailability,
  LicensingBlock,
  PriorityBlock,
  TableBlock,
  TableColumn,
  TimelineBlock,
} from '../types/api'
import { fmtPartialDate } from '../lib/format'
import { CiteRefs } from './CiteRef'

export function AnswerBlocks({ blocks }: { blocks: AnswerBlock[] }) {
  return (
    <>
      {blocks.map((b, i) => {
        switch (b.type) {
          case 'table':
            return <ResultTable key={i} block={b} />
          case 'timeline':
            return <Timeline key={i} block={b} />
          case 'field_mapping':
            return <FieldMapping key={i} block={b} />
          case 'priority':
            return <Priority key={i} block={b} />
          case 'licensing':
            return <Licensing key={i} block={b} />
          default:
            return null
        }
      })}
    </>
  )
}

function Frame({ title, children, note }: { title?: string; children: React.ReactNode; note?: React.ReactNode }) {
  return (
    <figure className="block">
      {(title || note) && (
        <figcaption className="block__head">
          {title && <span className="block__title">{title}</span>}
          {note && <span className="block__note">{note}</span>}
        </figcaption>
      )}
      {children}
    </figure>
  )
}

export function CategoryMark({ category }: { category: Category | string }) {
  const key = category === 'Observability' ? 'obs' : category.toLowerCase()
  return (
    <span className="cat">
      <span className={`cat__dot cat__dot--${key}`} aria-hidden />
      {category}
    </span>
  )
}

function Cell({ value, col }: { value: CellValue; col: TableColumn }) {
  if (value === null || value === undefined || value === '') return <span className="muted">—</span>
  if (col.format === 'boolean' || typeof value === 'boolean') {
    return value ? <span className="yes">Yes</span> : <span className="no">No</span>
  }
  if (col.format === 'code') return <code>{String(value)}</code>
  if (col.key === 'category' || col.key === 'categories') {
    return (
      <span className="cat-list">
        {String(value)
          .split(/,\s*/)
          .map((c) => (
            <CategoryMark key={c} category={c} />
          ))}
      </span>
    )
  }
  return <>{String(value)}</>
}

function ResultTable({ block }: { block: TableBlock }) {
  const hasCites = block.rows.some((r) => r.citations?.length)
  return (
    <Frame title={block.title} note={`${block.rows.length} ${block.rows.length === 1 ? 'row' : 'rows'}`}>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              {block.columns.map((c) => (
                <th key={c.key} className={c.align === 'right' ? 'r' : undefined}>
                  {c.label}
                </th>
              ))}
              {hasCites && <th className="r">Source</th>}
            </tr>
          </thead>
          <tbody>
            {block.rows.map((row, i) => (
              <tr key={i}>
                {block.columns.map((c) => (
                  <td key={c.key} className={c.align === 'right' ? 'r num' : undefined}>
                    <Cell value={row.cells[c.key]} col={c} />
                  </td>
                ))}
                {hasCites && (
                  <td className="r">
                    <CiteRefs nums={row.citations ?? []} />
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Frame>
  )
}

const dateSourceLabel = {
  changelog: 'changelog',
  release_notes: 'release notes',
  git_history: 'git history',
  metadata: 'metadata',
} as const

function Timeline({ block }: { block: TimelineBlock }) {
  const events = [...block.events].sort((a, b) => a.date.localeCompare(b.date))
  return (
    <Frame title={block.title}>
      <ol className="timeline">
        {events.map((e, i) => (
          <li key={i} className="timeline__item">
            <div className="timeline__when">
              <span className="num">{fmtPartialDate(e.date)}</span>
              {e.version && <code className="timeline__ver">v{e.version}</code>}
            </div>
            <div className="timeline__rail" aria-hidden>
              <span className="timeline__dot" />
            </div>
            <div className="timeline__what">
              <div className="timeline__label">
                {e.label} <CiteRefs nums={e.citations ?? []} />
              </div>
              <div className="timeline__meta">
                {e.platform}, dated from {dateSourceLabel[e.date_source]}
              </div>
            </div>
          </li>
        ))}
      </ol>
    </Frame>
  )
}

function FieldMapping({ block }: { block: FieldMappingBlock }) {
  return (
    <Frame title={block.title ?? `${block.source_product} field mapping`}>
      <div className="fmap">
        <div className="fmap__source">
          <span className="fmap__product">{block.source_product}</span>
          <code className="fmap__field">{block.source_field}</code>
        </div>
        <ul className="fmap__targets">
          {block.mappings.map((m, i) => (
            <li key={i} className="fmap__row">
              <ArrowRight size={16} strokeWidth={1.5} className="fmap__arrow" aria-hidden />
              <div className="fmap__target">
                <div className="fmap__line">
                  {m.target_field ? <code className="fmap__field">{m.target_field}</code> : <span className="muted">not mapped</span>}
                  <span className="fmap__schema">{m.schema === 'none' ? 'no schema' : m.schema}</span>
                </div>
                <div className="fmap__meta">
                  {m.platform}, {m.integration}
                  {m.transform && (
                    <>
                      {' '}
                      using <code>{m.transform}</code>
                    </>
                  )}
                </div>
              </div>
              <CiteRefs nums={m.citations ?? []} />
            </li>
          ))}
        </ul>
      </div>
    </Frame>
  )
}

function Priority({ block }: { block: PriorityBlock }) {
  return (
    <Frame title={block.title ?? 'Suggested build order'} note={<>Score = {block.formula}</>}>
      <ol className="prio">
        {block.items.map((it) => (
          <li key={it.use_case} className="prio__row">
            <span className={`tier tier--${it.tier.toLowerCase()}`}>{it.tier}</span>
            <div className="prio__main">
              <div className="prio__name">
                {it.use_case} <CiteRefs nums={it.citations ?? []} />
              </div>
              <div className="prio__signals">
                {it.signals.map((s) => (
                  <span key={s.name} className="signal" title={`weight ${s.weight}`}>
                    <span className="signal__name">{s.name}</span>
                    <span className="signal__bar" aria-hidden>
                      <span style={{ width: `${Math.round(s.value * 100)}%` }} />
                    </span>
                    <span className="signal__val num">{s.value.toFixed(1)}</span>
                  </span>
                ))}
              </div>
            </div>
            <CategoryMark category={it.category} />
            <span className="prio__score num">{it.score.toFixed(2)}</span>
          </li>
        ))}
      </ol>
    </Frame>
  )
}

function Avail({ v }: { v: LicenseAvailability }) {
  if (v === 'yes') return <span className="yes">Yes</span>
  if (v === 'no') return <span className="no">No</span>
  return <span className="undoc">Not documented</span>
}

function Licensing({ block }: { block: LicensingBlock }) {
  return (
    <Frame title={block.title ?? `${block.product} licensing by use case`}>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th>Use case</th>
              <th>Free trial</th>
              <th>NFR</th>
              <th>Licensed</th>
              <th>Needs</th>
              <th className="r">Source</th>
            </tr>
          </thead>
          <tbody>
            {block.items.map((it) => (
              <tr key={it.use_case}>
                <td>{it.use_case}</td>
                <td><Avail v={it.free_trial} /></td>
                <td><Avail v={it.nfr} /></td>
                <td><Avail v={it.licensed} /></td>
                <td>{it.requirement ?? <span className="muted">—</span>}</td>
                <td className="r"><CiteRefs nums={it.citations ?? []} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Frame>
  )
}
