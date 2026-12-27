import type {
  AskRequest,
  AskResponse,
  DataSource,
  OnboardingInfo,
  Overview,
  ProductDraft,
  ProductPreview,
  RepositoryPreview,
  RunSummary,
  SampleQuestionGroup,
  SourceChoice,
  Trace,
} from '../types/api'
import { mockApi } from './mock'

/**
 * Set VITE_API_BASE_URL (e.g. http://localhost:8000) to talk to the real backend.
 * Without it every call is served from src/api/mock so the UI works on its own.
 */
const BASE_URL = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, '')

export const usingMock = !BASE_URL

export class ApiRequestError extends Error {
  status: number
  code: string
  constructor(status: number, code: string, message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE_URL}${path}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  })
  if (!res.ok) {
    let code = 'http_error'
    let message = `${res.status} ${res.statusText}`
    try {
      const body = await res.json()
      if (body?.error) {
        code = body.error.code ?? code
        message = body.error.message ?? message
      }
    } catch {
      // body was not JSON, keep the status line
    }
    throw new ApiRequestError(res.status, code, message)
  }
  return res.json() as Promise<T>
}

export const api = {
  ask(body: AskRequest, signal?: AbortSignal): Promise<AskResponse> {
    if (usingMock) return mockApi.ask(body)
    return request('/ask', { method: 'POST', body: JSON.stringify(body), signal })
  },
  overview(): Promise<Overview> {
    if (usingMock) return mockApi.overview()
    return request('/api/overview')
  },
  sampleQuestions(): Promise<SampleQuestionGroup[]> {
    if (usingMock) return mockApi.sampleQuestions()
    return request<{ groups: SampleQuestionGroup[] }>('/api/sample-questions').then((r) => r.groups)
  },
  sources(): Promise<DataSource[]> {
    if (usingMock) return mockApi.sources()
    return request<{ sources: DataSource[] }>('/api/sources').then((r) => r.sources)
  },
  reindex(sourceId: string | null): Promise<{ run_id: string }> {
    if (usingMock) return mockApi.reindex()
    return request('/api/index-runs', {
      method: 'POST',
      body: JSON.stringify({ source_ids: sourceId ? [sourceId] : null }),
    })
  },
  onboarding(): Promise<OnboardingInfo> {
    if (usingMock) return mockApi.onboarding()
    return request('/api/onboarding')
  },
  previewProduct(draft: ProductDraft): Promise<ProductPreview> {
    if (usingMock) return mockApi.previewProduct(draft)
    return request('/api/products/preview', { method: 'POST', body: JSON.stringify(draft) })
  },
  addProduct(draft: ProductDraft, selections: { source: string; name: string }[]): Promise<{ run_id: string }> {
    if (usingMock) return mockApi.add(selections.length)
    return request('/api/products', { method: 'POST', body: JSON.stringify({ ...draft, selections }) })
  },
  previewSource(url: string): Promise<RepositoryPreview> {
    if (usingMock) return mockApi.previewSource(url)
    return request('/api/sources/preview', { method: 'POST', body: JSON.stringify({ url }) })
  },
  addSource(choice: SourceChoice): Promise<{ run_id: string }> {
    if (usingMock) return mockApi.add(choice.units?.length ?? 3)
    return request('/api/sources', { method: 'POST', body: JSON.stringify(choice) })
  },
  runs(kind?: 'index' | 'agent'): Promise<RunSummary[]> {
    if (usingMock) return mockApi.runs(kind)
    const q = kind ? `?kind=${kind}` : ''
    return request<{ runs: RunSummary[] }>(`/api/runs${q}`).then((r) => r.runs)
  },
  trace(id: string): Promise<Trace> {
    if (usingMock) return mockApi.trace(id)
    return request(`/api/traces/${encodeURIComponent(id)}`)
  },
}
