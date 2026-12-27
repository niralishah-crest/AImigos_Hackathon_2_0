import type {
  AnswerBlock,
  AskRequest,
  AskResponse,
  DataSource,
  Overview,
  RunSummary,
  SampleQuestionGroup,
  Trace,
  TraceStep,
} from '../../types/api'
import { matchAnswer } from './answers'
import { onboardingMock } from './onboarding'

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms))
const uid = () => Math.random().toString(36).slice(2, 10)

const sampleGroups: SampleQuestionGroup[] = [
  {
    id: 'lookup',
    label: 'Lookups and counts',
    questions: [
      'How many integrations exist for Okta?',
      'Which use cases are implemented by Splunk integration of Okta?',
    ],
  },
  {
    id: 'compare',
    label: 'Across platforms',
    questions: [
      'Which platforms implement CrowdStrike alert ingestion, and with which APIs?',
      'Which SOAR platforms support "isolate host" for SentinelOne?',
      "How does Splunk's integration map Okta's actor.id compared with Sentinel's?",
    ],
  },
  {
    id: 'gaps',
    label: 'Gaps and negatives',
    questions: [
      'Which integrations call /api/v1/logs but have no retry logic?',
      'What are the coverage gaps, products with SIEM integrations but no SOAR actions?',
    ],
  },
  {
    id: 'chronology',
    label: 'Chronology',
    questions: [
      'When did Sentinel first support Okta log ingestion, compared with Splunk and Elastic?',
      'In what order were CrowdStrike use cases added to XSOAR?',
    ],
  },
  {
    id: 'priority',
    label: 'Priority and licensing',
    questions: [
      'Which Okta use cases should we build first for a new integration?',
      'Which CrowdStrike use cases can we build with an NFR licence?',
    ],
  },
]

const overview: Overview = {
  totals: {
    platforms: 7,
    integrations: 214,
    products: 63,
    use_cases: 1182,
    api_endpoints: 947,
    field_mappings: 5306,
  },
  platforms: [
    { name: 'Cortex XSOAR', integrations: 46, categories: { SIEM: 41, SOAR: 388, Observability: 0 } },
    { name: 'Microsoft Sentinel', integrations: 38, categories: { SIEM: 112, SOAR: 27, Observability: 0 } },
    { name: 'Elastic', integrations: 41, categories: { SIEM: 98, SOAR: 0, Observability: 36 } },
    { name: 'Splunk', integrations: 24, categories: { SIEM: 71, SOAR: 0, Observability: 12 } },
    { name: 'Splunk SOAR', integrations: 29, categories: { SIEM: 8, SOAR: 241, Observability: 0 } },
    { name: 'Datadog', integrations: 22, categories: { SIEM: 14, SOAR: 0, Observability: 61 } },
    { name: 'Netskope CE', integrations: 14, categories: { SIEM: 19, SOAR: 31, Observability: 0 } },
  ],
  last_indexed_at: '2026-12-22T05:40:00Z',
}

const sources: DataSource[] = [
  { id: 'xsoar', name: 'demisto/content', platform: 'Cortex XSOAR', category_default: 'SOAR', type: 'git', location: 'https://github.com/demisto/content', parser: 'yaml_integration', integrations: 46, commit_sha: '9f3c2ab', last_run: { run_id: 'ir_0412', finished_at: '2026-12-22T05:40:00Z', status: 'ok', new: 0, changed: 2, skipped: 44, llm_calls: 6, tokens: 18240 } },
  { id: 'sentinel', name: 'Azure/Azure-Sentinel', platform: 'Microsoft Sentinel', category_default: 'SIEM', type: 'git', location: 'https://github.com/Azure/Azure-Sentinel', parser: 'json_solution', integrations: 38, commit_sha: '41be07d', last_run: { run_id: 'ir_0412', finished_at: '2026-12-22T05:38:00Z', status: 'ok', new: 0, changed: 0, skipped: 38, llm_calls: 0, tokens: 0 } },
  { id: 'elastic', name: 'elastic/integrations', platform: 'Elastic', category_default: 'SIEM', type: 'git', location: 'https://github.com/elastic/integrations', parser: 'yaml_manifest', integrations: 41, commit_sha: 'c08e5f1', last_run: { run_id: 'ir_0412', finished_at: '2026-12-22T05:36:00Z', status: 'ok', new: 1, changed: 3, skipped: 37, llm_calls: 9, tokens: 26110 } },
  { id: 'splunk', name: 'Splunkbase add-ons', platform: 'Splunk', category_default: 'SIEM', type: 'web', location: 'https://splunkbase.splunk.com', parser: 'conf_files', integrations: 24, commit_sha: null, last_run: { run_id: 'ir_0412', finished_at: '2026-12-22T05:33:00Z', status: 'ok', new: 0, changed: 0, skipped: 24, llm_calls: 0, tokens: 0 } },
  { id: 'splunk_soar', name: 'splunk-soar-connectors', platform: 'Splunk SOAR', category_default: 'SOAR', type: 'git', location: 'https://github.com/splunk-soar-connectors', parser: 'json_connector', integrations: 29, commit_sha: '7d21e9a', last_run: { run_id: 'ir_0412', finished_at: '2026-12-22T05:31:00Z', status: 'ok', new: 0, changed: 1, skipped: 28, llm_calls: 2, tokens: 5980 } },
  { id: 'datadog', name: 'DataDog/integrations-core', platform: 'Datadog', category_default: 'Observability', type: 'git', location: 'https://github.com/DataDog/integrations-core', parser: 'json_manifest', integrations: 22, commit_sha: 'e5a90cc', last_run: { run_id: 'ir_0411', finished_at: '2026-12-21T18:02:00Z', status: 'error', new: 0, changed: 0, skipped: 0, llm_calls: 0, tokens: 0 } },
  { id: 'netskope', name: 'netskopeoss/ta_cloud_exchange_plugins', platform: 'Netskope CE', category_default: 'SOAR', type: 'git', location: 'https://github.com/netskopeoss/ta_cloud_exchange_plugins', parser: 'json_manifest', integrations: 14, commit_sha: '2b6f4d0', last_run: { run_id: 'ir_0412', finished_at: '2026-12-22T05:29:00Z', status: 'ok', new: 0, changed: 0, skipped: 14, llm_calls: 0, tokens: 0 } },
]

const runs: RunSummary[] = [
  { id: 'tr_okta_count', kind: 'agent', label: 'How many integrations exist for Okta?', started_at: '2026-12-22T06:12:41Z', duration_ms: 2310, status: 'ok', llm_calls: 2, tokens: 3552, cost_usd: 0.0156 },
  { id: 'tr_no_retry', kind: 'agent', label: 'Which integrations call /api/v1/logs but have no retry logic?', started_at: '2026-12-22T06:10:03Z', duration_ms: 2470, status: 'ok', llm_calls: 2, tokens: 4762, cost_usd: 0.0185 },
  { id: 'tr_cs_licence', kind: 'agent', label: 'Which CrowdStrike use cases can we build with an NFR licence?', started_at: '2026-12-22T06:04:17Z', duration_ms: 3610, status: 'ok', llm_calls: 3, tokens: 5968, cost_usd: 0.0237 },
  { id: 'ir_0412', kind: 'index', label: 'All 7 sources, incremental', started_at: '2026-12-22T05:24:10Z', duration_ms: 958000, status: 'ok', llm_calls: 17, tokens: 50330, cost_usd: 0.2104 },
  { id: 'ir_0411', kind: 'index', label: 'DataDog/integrations-core', started_at: '2026-12-21T18:01:22Z', duration_ms: 41000, status: 'error', llm_calls: 0, tokens: 0, cost_usd: 0 },
  { id: 'ir_0410', kind: 'index', label: 'All 6 sources, full', started_at: '2026-12-20T09:12:00Z', duration_ms: 5210000, status: 'ok', llm_calls: 402, tokens: 1284100, cost_usd: 5.1922 },
]

function agentTrace(id: string, question: string, res: Pick<AskResponse, 'usage' | 'citations' | 'blocks'>): Trace {
  const u = res.usage
  const rows = res.blocks.reduce((n, b) => n + (b.type === 'table' ? b.rows.length : 'items' in b ? b.items.length : 'events' in b ? b.events.length : 'mappings' in b ? b.mappings.length : 0), 0)
  const planIn = Math.round(u.input_tokens * 0.35)
  const ansIn = u.input_tokens - planIn
  const steps: TraceStep[] = [
    { id: 's1', type: 'llm', name: 'Plan tool calls', offset_ms: 0, duration_ms: Math.round(u.latency_ms * 0.28), input: question, output: 'resolve_product → query_structured', rows: null, tokens: { input: planIn, output: 96 }, cost_usd: Number(((planIn * 3 + 96 * 15) / 1e6).toFixed(4)) },
    { id: 's2', type: 'tool', name: 'resolve_product', offset_ms: Math.round(u.latency_ms * 0.29), duration_ms: 14, input: 'aliases → canonical product', output: 'matched 1 canonical product from 3 aliases', rows: 1, tokens: null, cost_usd: null },
    { id: 's3', type: 'tool', name: 'query_structured', offset_ms: Math.round(u.latency_ms * 0.3), duration_ms: 38, input: 'SELECT i.name, p.name AS platform, uc.name, uc.category\nFROM integration i\nJOIN platform p ON p.id = i.platform_id\nJOIN use_case uc ON uc.integration_id = i.id\nWHERE i.product_id = :product', output: 'joined integration, platform and use_case; each row carries its source file id', rows, tokens: null, cost_usd: null, citations: res.citations.map((c) => c.index) },
    { id: 's4', type: 'llm', name: 'Write answer from tool output', offset_ms: Math.round(u.latency_ms * 0.33), duration_ms: Math.round(u.latency_ms * 0.67), input: 'system: answer only from tool rows, cite every claim', output: `${u.output_tokens} tokens, ${res.citations.length} citations`, rows: null, tokens: { input: ansIn, output: u.output_tokens - 96 }, cost_usd: Number(((ansIn * 3 + (u.output_tokens - 96) * 15) / 1e6).toFixed(4)) },
  ]
  return {
    id,
    kind: 'agent',
    label: question,
    started_at: new Date().toISOString(),
    duration_ms: u.latency_ms,
    status: 'ok',
    model: 'claude-sonnet-5-5',
    totals: u,
    steps: steps.slice(0, u.llm_calls === 1 ? 3 : 4),
  }
}

const indexTrace: Trace = {
  id: 'ir_0412',
  kind: 'index',
  label: 'All 7 sources, incremental',
  started_at: '2026-12-22T05:24:10Z',
  duration_ms: 958000,
  status: 'ok',
  model: 'claude-haiku-5-5',
  totals: { llm_calls: 17, input_tokens: 44120, output_tokens: 6210, cost_usd: 0.2104, latency_ms: 958000 },
  steps: [
    { id: 'i1', type: 'parse', name: 'git fetch, 7 sources', offset_ms: 0, duration_ms: 61000, input: null, output: '4 sources have new commits', rows: null, tokens: null, cost_usd: null },
    { id: 'i2', type: 'cache', name: 'Hash integration folders', offset_ms: 61000, duration_ms: 22000, input: null, output: '208 unchanged, 6 changed or new', rows: 214, tokens: null, cost_usd: null },
    { id: 'i3', type: 'parse', name: 'Deterministic parsers', offset_ms: 83000, duration_ms: 140000, input: 'yaml_integration, json_manifest, yaml_manifest, json_connector', output: '412 use cases, 1,904 field mappings', rows: 2316, tokens: null, cost_usd: null },
    { id: 'i4', type: 'llm', name: 'README use-case extraction', offset_ms: 223000, duration_ms: 512000, input: 'schema: use_case[] with category, endpoint, citation', output: '6 integrations, 31 use cases', rows: 31, tokens: { input: 30110, output: 4220 }, cost_usd: 0.1537 },
    { id: 'i5', type: 'llm', name: 'Licence statements', offset_ms: 735000, duration_ms: 198000, input: 'schema: licence[] with requirement and evidence span', output: '9 statements, 4 marked not documented', rows: 9, tokens: { input: 14010, output: 1990 }, cost_usd: 0.0567 },
    { id: 'i6', type: 'parse', name: 'Write to knowledge store', offset_ms: 933000, duration_ms: 25000, input: null, output: 'committed', rows: null, tokens: null, cost_usd: null },
  ],
}

// The real backend applies scope in its queries. The mock only filters the
// structured blocks so the UI can be checked with a scope set.
function scopeBlocks(blocks: AnswerBlock[], platforms: string[]): AnswerBlock[] {
  const keep = (p: unknown) => typeof p !== 'string' || platforms.includes(p)
  return blocks.map((b) => {
    switch (b.type) {
      case 'table':
        return b.columns.some((c) => c.key === 'platform') ? { ...b, rows: b.rows.filter((r) => keep(r.cells.platform)) } : b
      case 'timeline':
        return { ...b, events: b.events.filter((e) => keep(e.platform)) }
      case 'field_mapping':
        return { ...b, mappings: b.mappings.filter((m) => keep(m.platform)) }
      default:
        return b
    }
  })
}

const traces = new Map<string, Trace>([['ir_0412', indexTrace]])

export const mockApi = {
  async ask({ question, conversation_id, scope }: AskRequest): Promise<AskResponse> {
    const { draft, trace } = matchAnswer(question)
    await wait(Math.min(draft.usage.latency_ms, 1600))
    const traceId = `${trace}_${uid()}`
    traces.set(traceId, agentTrace(traceId, question, draft))
    const platforms = scope?.platforms?.length ? scope.platforms : null
    return {
      ...draft,
      blocks: platforms ? scopeBlocks(draft.blocks, platforms) : draft.blocks,
      scope: platforms ? { platforms } : null,
      id: `ans_${uid()}`,
      conversation_id: conversation_id ?? `conv_${uid()}`,
      question,
      trace_id: traceId,
      created_at: new Date().toISOString(),
    }
  },
  async overview() {
    await wait(200)
    return overview
  },
  async sampleQuestions() {
    await wait(120)
    return sampleGroups
  },
  async sources() {
    await wait(250)
    return sources
  },
  async reindex() {
    await wait(400)
    return { run_id: `ir_${uid()}` }
  },
  ...onboardingMock((run) => runs.unshift(run)),
  async runs(kind?: 'index' | 'agent') {
    await wait(200)
    return kind ? runs.filter((r) => r.kind === kind) : runs
  },
  async trace(id: string): Promise<Trace> {
    await wait(220)
    const t = traces.get(id)
    if (t) return t
    const run = runs.find((r) => r.id === id)
    if (run?.kind === 'agent') {
      const { draft } = matchAnswer(run.label)
      const built = agentTrace(id, run.label, draft)
      built.started_at = run.started_at
      return built
    }
    return { ...indexTrace, id, label: run?.label ?? id, started_at: run?.started_at ?? indexTrace.started_at, status: run?.status ?? 'ok' }
  },
}
