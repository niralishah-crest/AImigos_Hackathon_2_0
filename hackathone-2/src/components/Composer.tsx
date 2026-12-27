import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { CornerDownLeft, X } from 'lucide-react'

interface Props {
  onSubmit: (q: string) => void
  busy: boolean
  /** Platforms the next question is limited to. Empty means all */
  scope: string[]
  onClearScope: () => void
}

export function Composer({ onSubmit, busy, scope, onClearScope }: Props) {
  const [value, setValue] = useState('')
  const ref = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`
  }, [value])

  const send = (e?: FormEvent) => {
    e?.preventDefault()
    const q = value.trim()
    if (!q || busy) return
    onSubmit(q)
    setValue('')
  }

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) send(e)
  }

  return (
    <form className="composer" onSubmit={send}>
      <label htmlFor="ask" className="visually-hidden">
        Question
      </label>
      <textarea
        id="ask"
        ref={ref}
        rows={1}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={onKey}
        placeholder="Ask about a product, platform, API or field"
        autoComplete="off"
      />
      <div className="composer__bar">
        {scope.length > 0 ? (
          <span className="composer__scope">
            <span className="composer__scope-label">Only</span>
            <span className="composer__scope-list">{scope.join(', ')}</span>
            <button type="button" className="composer__scope-clear" onClick={onClearScope} aria-label="Clear scope">
              <X size={12} strokeWidth={1.5} />
            </button>
          </span>
        ) : (
          <span className="composer__hint">
            <kbd>Enter</kbd> to send, <kbd>Shift</kbd> <kbd>Enter</kbd> for a new line
          </span>
        )}
        <button type="submit" className="btn btn--primary" disabled={!value.trim() || busy}>
          Ask
          <CornerDownLeft size={14} strokeWidth={1.5} aria-hidden />
        </button>
      </div>
    </form>
  )
}
