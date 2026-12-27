import { createContext, useContext } from 'react'
import type { Citation } from '../types/api'

interface CiteCtx {
  answerId: string
  citations: Citation[]
  active: number | null
  setActive: (n: number | null) => void
}

export const CitationContext = createContext<CiteCtx | null>(null)

export function useCitations() {
  return useContext(CitationContext)
}

export function citeAnchor(answerId: string, n: number) {
  return `${answerId}-src-${n}`
}
