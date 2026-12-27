import { Fragment, type ReactNode } from 'react'
import { CiteRefs } from './CiteRef'

/**
 * Renders the small markdown subset the /ask endpoint returns:
 * paragraphs, "- " lists, **bold**, `code` and [n] citation markers.
 */
export function RichText({ text }: { text: string }) {
  const blocks = text.trim().split(/\n{2,}/)
  return (
    <div className="rich">
      {blocks.map((block, i) => {
        const lines = block.split('\n')
        if (lines.every((l) => l.trimStart().startsWith('- '))) {
          return (
            <ul key={i}>
              {lines.map((l, j) => (
                <li key={j}>{inline(l.trimStart().slice(2))}</li>
              ))}
            </ul>
          )
        }
        return <p key={i}>{inline(lines.join(' '))}</p>
      })}
    </div>
  )
}

const token = /(\*\*[^*]+\*\*|`[^`]+`|(?:\[\d+\])+)/g

function inline(s: string): ReactNode[] {
  return s.split(token).map((part, i) => {
    if (!part) return null
    if (part.startsWith('**')) return <strong key={i}>{part.slice(2, -2)}</strong>
    if (part.startsWith('`')) return <code key={i}>{part.slice(1, -1)}</code>
    if (/^(\[\d+\])+$/.test(part)) {
      const nums = [...part.matchAll(/\d+/g)].map((m) => Number(m[0]))
      return <CiteRefs key={i} nums={nums} />
    }
    return <Fragment key={i}>{part}</Fragment>
  })
}
