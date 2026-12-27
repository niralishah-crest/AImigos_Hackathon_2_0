// Shapes returned by the IntegrationAtlas backend.
// Keep in sync with API_CONTRACT.md at the project root.

export type Category = 'SIEM' | 'SOAR' | 'Observability'

export type CitationKind =
  | 'code'
  | 'manifest'
  | 'config'
  | 'readme'
  | 'changelog'
  | 'vendor_doc'

export interface Citation {
  /** 1-based number. The answer text refers to it as [1], [2] ... */
  index: number
  title: string
  /** Deep link to the exact file, with a #L anchor when lines are known */
  url: string
  /** Repo-relative path, or the page path for vendor docs */
  path: string
  kind: CitationKind
  platform: string | null
  /** [start, end], inclusive. null when the claim is file-level */
  lines: [number, number] | null
  /** Short excerpt that supports the claim. Optional */
  snippet?: string | null
}

export type CellValue = string | number | boolean | null

export interface TableColumn {
  key: string
  label: string
  align?: 'left' | 'right'
  /** 'code' renders the value in mono (paths, fields, endpoints) */
  format?: 'text' | 'code' | 'boolean' | 'number'
}

export interface TableBlock {
  type: 'table'
  title?: string
  columns: TableColumn[]
  rows: { cells: Record<string, CellValue>; citations?: number[] }[]
}

export interface TimelineBlock {
  type: 'timeline'
  title?: string
  events: {
    /** ISO date, yyyy-mm-dd. Use yyyy-mm when the day is unknown */
    date: string
    version: string | null
    platform: string
    label: string
    /** Where the date came from */
    date_source: 'changelog' | 'release_notes' | 'git_history' | 'metadata'
    citations?: number[]
  }[]
}

export interface FieldMappingBlock {
  type: 'field_mapping'
  title?: string
  source_product: string
  source_field: string
  mappings: {
    platform: string
    integration: string
    schema: 'ECS' | 'CIM' | 'ASIM' | 'OCSF' | 'none'
    target_field: string | null
    /** e.g. "rename", "coalesce(actor.id, actor.alternateId)" */
    transform: string | null
    citations?: number[]
  }[]
}

export type Tier = 'P1' | 'P2' | 'P3'

export interface PriorityBlock {
  type: 'priority'
  title?: string
  /** Human-readable formula, e.g. "0.4·prevalence + 0.2·momentum + ..." */
  formula: string
  items: {
    use_case: string
    category: Category
    tier: Tier
    /** 0..1 */
    score: number
    signals: { name: string; value: number; weight: number }[]
    citations?: number[]
  }[]
}

export type LicenseAvailability = 'yes' | 'no' | 'not_documented'

export interface LicensingBlock {
  type: 'licensing'
  title?: string
  product: string
  items: {
    use_case: string
    free_trial: LicenseAvailability
    nfr: LicenseAvailability
    licensed: LicenseAvailability
    /** e.g. "Falcon Insight XDR", "okta.logs.read scope" */
    requirement: string | null
    citations?: number[]
  }[]
}

export type AnswerBlock =
  | TableBlock
  | TimelineBlock
  | FieldMappingBlock
  | PriorityBlock
  | LicensingBlock

export type Grounding = 'grounded' | 'partial' | 'computed' | 'not_found'

export interface Usage {
  llm_calls: number
  input_tokens: number
  output_tokens: number
  cost_usd: number
  latency_ms: number
}

/** Limits a question to part of the index. null or empty lists mean "everything" */
export interface AskScope {
  /** Platform names exactly as returned by /api/overview */
  platforms: string[]
}

export interface AskRequest {
  question: string
  conversation_id?: string | null
  scope?: AskScope | null
}

export interface AskResponse {
  id: string
  conversation_id: string
  question: string
  /** Echo of the scope the backend actually applied, null when unscoped */
  scope: AskScope | null
  /** Markdown subset: paragraphs, **bold**, `code`, "- " lists, [n] citation markers */
  answer: string
  citations: Citation[]
  blocks: AnswerBlock[]
  grounding: Grounding
  trace_id: string
  usage: Usage
  created_at: string
}

export interface SampleQuestionGroup {
  id: string
  label: string
  questions: string[]
}

export interface PlatformCoverage {
  name: string
  integrations: number
  /** Number of use cases per category on this platform */
  categories: Record<Category, number>
}

export interface Overview {
  totals: {
    platforms: number
    integrations: number
    products: number
    use_cases: number
    api_endpoints: number
    field_mappings: number
  }
  platforms: PlatformCoverage[]
  last_indexed_at: string
}

export type RunStatus = 'ok' | 'error' | 'running'

export interface DataSource {
  id: string
  name: string
  platform: string
  category_default: Category
  type: 'git' | 'web'
  location: string
  parser: string
  integrations: number
  commit_sha: string | null
  last_run: {
    run_id: string
    finished_at: string
    status: RunStatus
    new: number
    changed: number
    skipped: number
    llm_calls: number
    tokens: number
  } | null
}

export interface RunSummary {
  id: string
  kind: 'index' | 'agent'
  /** Question text for agent runs, source list for index runs */
  label: string
  started_at: string
  duration_ms: number
  status: RunStatus
  llm_calls: number
  tokens: number
  cost_usd: number
  /** Index runs only */
  counts?: { new: number; changed: number; skipped: number; failed: number }
  failures?: string[]
}

export type TraceStepType = 'plan' | 'tool' | 'llm' | 'parse' | 'cache'

export interface TraceStep {
  id: string
  type: TraceStepType
  name: string
  /** ms from trace start */
  offset_ms: number
  duration_ms: number
  /** SQL, prompt excerpt, tool args. Shown in mono */
  input: string | null
  /** One line describing what came back */
  output: string | null
  rows: number | null
  tokens: { input: number; output: number } | null
  cost_usd: number | null
  citations?: number[]
}

export interface Trace {
  id: string
  kind: 'index' | 'agent'
  label: string
  started_at: string
  duration_ms: number
  status: RunStatus
  model: string | null
  totals: Usage
  steps: TraceStep[]
}

export interface ApiError {
  error: { code: string; message: string }
}

/* Onboarding: adding target products and sources */

export interface OnboardingInfo {
  enabled: boolean
  formats: { parser: string; label: string }[]
  categories: Category[]
  products: { name: string; vendor: string | null; aliases: string[] }[]
}

export interface ProductDraft {
  name: string
  vendor: string | null
  aliases: string[]
}

export interface ProductMatch {
  source: string
  platform: string
  /** Folder, repository or, for Splunkbase, search term */
  name: string
  title: string
  status: 'new' | 'indexed' | 'unassigned' | 'other_product'
  selected: boolean
  reason: string
  current_product: string | null
  apps: { uid: string; title: string; product: string | null }[]
}

export interface ProductPreview {
  product: ProductDraft
  exists: boolean
  conflicts: { name: string; product: string }[]
  platforms: { source: string; platform: string; matches: ProductMatch[]; error: string | null }[]
}

export interface RepositoryFormat {
  parser: string
  label: string
  platform: string
  category: Category
  units_root: string
  units: { name: string; indexed: boolean }[]
  sample: { name: string; use_cases: number; endpoints: number; field_mappings: number } | null
}

export interface RepositoryPreview {
  url: string
  branch: string | null
  existing: { source: string; indexes_everything: boolean } | null
  supported: string[]
  formats: RepositoryFormat[]
}

export interface SourceChoice {
  url: string
  parser: string
  platform: string
  category: Category
  /** null means every integration */
  units: string[] | null
}
