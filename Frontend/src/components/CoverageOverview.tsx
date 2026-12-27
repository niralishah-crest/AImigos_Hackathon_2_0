import type { Category, Overview } from '../types/api'
import { fmtInt, relativeTime } from '../lib/format'

const cats: { key: Category; cls: string }[] = [
  { key: 'SIEM', cls: 'siem' },
  { key: 'SOAR', cls: 'soar' },
  { key: 'Observability', cls: 'obs' },
]

/** Empty state for the Ask page: what the index holds, per platform and category */
export function CoverageOverview({ data }: { data: Overview | null }) {
  if (!data) {
    return (
      <div className="cover cover--loading" aria-busy>
        <div className="cover__skeleton" />
      </div>
    )
  }
  const t = data.totals
  const max = Math.max(...data.platforms.map((p) => p.categories.SIEM + p.categories.SOAR + p.categories.Observability))

  return (
    <div className="cover">
      <h1 className="cover__title">
        Ask about {fmtInt(t.integrations)} integrations across {t.platforms} platforms
      </h1>
      <p className="cover__lede">
        Answers come from the extracted use cases, API calls, field mappings and licence notes, and each one links back to the
        file it came from.
      </p>

      <dl className="cover__totals">
        <div>
          <dt>Products</dt>
          <dd className="num">{fmtInt(t.products)}</dd>
        </div>
        <div>
          <dt>Use cases</dt>
          <dd className="num">{fmtInt(t.use_cases)}</dd>
        </div>
        <div>
          <dt>API endpoints</dt>
          <dd className="num">{fmtInt(t.api_endpoints)}</dd>
        </div>
        <div>
          <dt>Field mappings</dt>
          <dd className="num">{fmtInt(t.field_mappings)}</dd>
        </div>
      </dl>

      <figure className="matrix">
        <figcaption className="matrix__head">
          <span className="block__title">Use cases by platform</span>
          <span className="matrix__legend">
            {cats.map((c) => (
              <span key={c.key} className="cat">
                <span className={`cat__dot cat__dot--${c.cls}`} aria-hidden />
                {c.key}
              </span>
            ))}
          </span>
        </figcaption>
        <table className="matrix__table">
          <thead>
            <tr>
              <th>Platform</th>
              <th className="r">Integrations</th>
              <th className="matrix__barcol">Use cases</th>
            </tr>
          </thead>
          <tbody>
            {data.platforms.map((p) => {
              const total = p.categories.SIEM + p.categories.SOAR + p.categories.Observability
              return (
                <tr key={p.name}>
                  <td>{p.name}</td>
                  <td className="r num">{p.integrations}</td>
                  <td className="matrix__barcol">
                    <div className="matrix__cell">
                    <div className="matrix__bar" style={{ width: `${(total / max) * 100}%` }}>
                      {cats.map((c) =>
                        p.categories[c.key] ? (
                          <span
                            key={c.key}
                            className={`matrix__seg matrix__seg--${c.cls}`}
                            style={{ flexGrow: p.categories[c.key] }}
                            title={`${c.key}: ${p.categories[c.key]}`}
                          />
                        ) : null,
                      )}
                    </div>
                    <span className="matrix__total num">{fmtInt(total)}</span>
                    </div>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
        <p className="matrix__foot">Last indexed {relativeTime(data.last_indexed_at)}</p>
      </figure>
    </div>
  )
}
