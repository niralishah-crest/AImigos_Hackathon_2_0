import { useEffect, useState } from 'react'
import { Check, SquarePen } from 'lucide-react'
import { api } from '../api/client'
import type { Overview, SampleQuestionGroup } from '../types/api'
import { fmtInt } from '../lib/format'

interface Props {
  onPick: (q: string) => void
  onNew: () => void
  asked: Set<string>
  disabled: boolean
  overview: Overview | null
  scope: string[]
  onScopeChange: (platforms: string[]) => void
}

export function SampleQuestions({ onPick, onNew, asked, disabled, overview, scope, onScopeChange }: Props) {
  const [groups, setGroups] = useState<SampleQuestionGroup[] | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    api.sampleQuestions().then(setGroups, () => setFailed(true))
  }, [])

  const toggle = (name: string) =>
    onScopeChange(scope.includes(name) ? scope.filter((p) => p !== name) : [...scope, name])

  return (
    <aside className="side" aria-label="Sample questions and scope">
      <div className="side__top">
        <button className="side__new" onClick={onNew}>
          <SquarePen size={16} strokeWidth={1.5} aria-hidden />
          New conversation
        </button>
      </div>

      <div className="side__scroll">
        <h3 className="side__heading">Sample questions</h3>
        {failed && <p className="side__empty">Couldn't load sample questions</p>}
        {!groups && !failed && (
          <div className="side__skeleton" aria-hidden>
            {Array.from({ length: 7 }, (_, i) => (
              <span key={i} style={{ width: `${60 + ((i * 37) % 35)}%` }} />
            ))}
          </div>
        )}
        {groups?.map((g) => (
          <section key={g.id} className="side__group">
            <h4 className="side__label">{g.label}</h4>
            <ul>
              {g.questions.map((q) => (
                <li key={q}>
                  <button
                    className={`side__q${asked.has(q) ? ' is-asked' : ''}`}
                    onClick={() => onPick(q)}
                    disabled={disabled}
                  >
                    {q}
                  </button>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>

      <section className="scope" aria-labelledby="scope-heading">
        <header className="scope__head">
          <h3 id="scope-heading" className="scope__title">
            Indexed scope
          </h3>
          {scope.length > 0 ? (
            <button className="scope__clear" onClick={() => onScopeChange([])}>
              Clear {scope.length}
            </button>
          ) : (
            overview && <span className="scope__total num">{fmtInt(overview.totals.integrations)} total</span>
          )}
        </header>
        <p className="scope__hint">
          {scope.length ? 'Questions only look at the selected platforms' : 'Pick platforms to narrow your questions'}
        </p>
        <ul className="scope__list">
          {overview?.platforms.map((p) => {
            const on = scope.includes(p.name)
            return (
              <li key={p.name}>
                <button className={`scope__row${on ? ' is-on' : ''}`} aria-pressed={on} onClick={() => toggle(p.name)}>
                  <span className="scope__check" aria-hidden>
                    {on && <Check size={12} strokeWidth={2} />}
                  </span>
                  <span className="scope__name">{p.name}</span>
                  <span className="scope__count num">{p.integrations}</span>
                </button>
              </li>
            )
          })}
        </ul>
      </section>
    </aside>
  )
}
