import { citeAnchor, useCitations } from '../lib/citations'

export function CiteRefs({ nums }: { nums: number[] }) {
  const ctx = useCitations()
  if (!nums.length) return null
  return (
    <span className="cite-group">
      {nums.map((n) => {
        const c = ctx?.citations.find((x) => x.index === n)
        if (!ctx || !c) {
          return (
            <span key={n} className="cite cite--missing" title="Citation not returned">
              {n}
            </span>
          )
        }
        return (
          <a
            key={n}
            href={`#${citeAnchor(ctx.answerId, n)}`}
            className={`cite${ctx.active === n ? ' is-active' : ''}`}
            title={`${c.title}\n${c.path}`}
            onMouseEnter={() => ctx.setActive(n)}
            onMouseLeave={() => ctx.setActive(null)}
            onFocus={() => ctx.setActive(n)}
            onBlur={() => ctx.setActive(null)}
            onClick={(e) => {
              e.preventDefault()
              document
                .getElementById(citeAnchor(ctx.answerId, n))
                ?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
            }}
          >
            {n}
          </a>
        )
      })}
    </span>
  )
}
