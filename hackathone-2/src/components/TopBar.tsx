import type { Route } from '../lib/useHashRoute'
import type { Overview } from '../types/api'
import { fmtInt } from '../lib/format'
import { usingMock } from '../api/client'

const links: { route: Route; label: string }[] = [
  { route: 'ask', label: 'Ask' },
  { route: 'sources', label: 'Sources' },
  { route: 'runs', label: 'Runs' },
]

export function TopBar({ route, overview }: { route: Route; overview: Overview | null }) {
  return (
    <header className="top">
      <a href="#/ask" className="brand" aria-label="IntegrationAtlas home">
        <svg width="20" height="20" viewBox="0 0 32 32" aria-hidden>
          <rect x="2" y="2" width="28" height="28" rx="6" fill="currentColor" />
          <path d="M12 7v18M20 7v18M7 12h18M7 20h18" stroke="#fff" strokeOpacity=".35" strokeWidth="1.5" />
          <circle cx="20" cy="12" r="3" fill="#fff" />
        </svg>
        IntegrationAtlas
      </a>
      <nav className="nav">
        {links.map((l) => (
          <a key={l.route} href={`#/${l.route}`} className={`nav__link${route === l.route ? ' is-current' : ''}`} aria-current={route === l.route ? 'page' : undefined}>
            {l.label}
          </a>
        ))}
      </nav>
      <div className="top__meta">
        {overview && (
          <span className="num">
            {fmtInt(overview.totals.integrations)} integrations, {overview.totals.platforms} platforms
          </span>
        )}
        {usingMock && (
          <span className="mock-flag" title="Set VITE_API_BASE_URL to use the real backend">
            Mock data
          </span>
        )}
      </div>
    </header>
  )
}
