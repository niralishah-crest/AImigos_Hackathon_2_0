import type {
  OnboardingInfo,
  ProductDraft,
  ProductMatch,
  ProductPreview,
  RepositoryPreview,
  RunSummary,
} from '../../types/api'

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms))

const products = [
  { name: 'Okta', vendor: 'Okta', aliases: ['okta'] },
  { name: 'Zscaler Internet Access', vendor: 'Zscaler', aliases: ['zscaler', 'zia'] },
]

const formats = [
  { parser: 'sentinel_solution', label: 'Microsoft Sentinel solutions' },
  { parser: 'xsoar_pack', label: 'Cortex XSOAR packs' },
  { parser: 'elastic_package', label: 'Elastic packages' },
  { parser: 'datadog_integration', label: 'Datadog integrations' },
]

const match = (source: string, platform: string, name: string, extra: Partial<ProductMatch> = {}): ProductMatch => ({
  source,
  platform,
  name,
  title: name,
  status: 'new',
  selected: true,
  reason: '',
  current_product: null,
  apps: [],
  ...extra,
})

export const onboardingMock = (addRun: (run: RunSummary) => void) => ({
  async onboarding(): Promise<OnboardingInfo> {
    await wait(100)
    return { enabled: true, formats, categories: ['SIEM', 'SOAR', 'Observability'], products }
  },
  async previewProduct(draft: ProductDraft): Promise<ProductPreview> {
    await wait(600)
    const slug = draft.name.toLowerCase().replace(/[^a-z0-9]+/g, '_')
    const names = [draft.name, ...draft.aliases]
    const conflicts = names.flatMap((name) => {
      const owner = products.find((p) => p.name !== draft.name && [p.name.toLowerCase(), ...p.aliases].includes(name.toLowerCase()))
      return owner ? [{ name, product: owner.name }] : []
    })
    return {
      product: draft,
      exists: products.some((p) => p.name === draft.name),
      conflicts,
      platforms: [
        {
          source: 'sentinel',
          platform: 'Microsoft Sentinel',
          error: null,
          matches: [
            match('sentinel', 'Microsoft Sentinel', draft.name, {
              status: 'other_product',
              selected: false,
              reason: 'now counted under Zscaler Internet Access',
              current_product: 'Zscaler Internet Access',
            }),
          ],
        },
        {
          source: 'xsoar',
          platform: 'Cortex XSOAR',
          error: null,
          matches: [
            match('xsoar', 'Cortex XSOAR', draft.name.replaceAll(' ', '')),
            match('xsoar', 'Cortex XSOAR', 'Zscaler', { selected: false, reason: 'vendor match only' }),
          ],
        },
        { source: 'elastic', platform: 'Elastic Security', error: null, matches: [match('elastic', 'Elastic Security', slug)] },
        { source: 'netskope_ce', platform: 'Netskope Cloud Exchange', error: null, matches: [] },
        {
          source: 'splunk_soar',
          platform: 'Splunk SOAR',
          error: "GitHub's hourly request limit is used up. Try again later.",
          matches: [],
        },
        {
          source: 'splunkbase',
          platform: 'Splunk',
          error: null,
          matches: [
            match('splunkbase', 'Splunk', draft.name, {
              title: `Search "${draft.name}"`,
              reason: '1 add-on',
              apps: [{ uid: '1', title: `${draft.name} Add-on for Splunk`, product: null }],
            }),
          ],
        },
      ],
    }
  },
  async previewSource(url: string): Promise<RepositoryPreview> {
    await wait(900)
    if (!/^https:\/\/github\.com\/[^/]+\/[^/]+\/?$/.test(url.trim())) {
      throw new Error('Enter a repository address like https://github.com/owner/repository.')
    }
    const known = !url.includes('unsupported')
    return {
      url: url.trim(),
      branch: 'main',
      existing: null,
      supported: formats.map((f) => f.label),
      formats: known
        ? [
            {
              parser: 'datadog_integration',
              label: 'Datadog integrations',
              platform: 'Datadog',
              category: 'Observability',
              units_root: '.',
              units: ['auth0', 'cloudflare', 'zscaler'].map((name) => ({ name, indexed: false })),
              sample: { name: 'Auth0', use_cases: 4, endpoints: 2, field_mappings: 11 },
            },
          ]
        : [],
    }
  },
  async add(count: number) {
    await wait(400)
    const run: RunSummary = {
      id: `ir_${Math.random().toString(36).slice(2, 8)}`,
      kind: 'index',
      label: 'Onboarding',
      started_at: new Date().toISOString(),
      duration_ms: 0,
      status: 'running',
      llm_calls: 0,
      tokens: 0,
      cost_usd: 0,
      counts: { new: 0, changed: 0, skipped: 0, failed: 0 },
      failures: [],
    }
    addRun(run)
    setTimeout(() => Object.assign(run, { status: 'ok', duration_ms: 4000, counts: { new: count, changed: 0, skipped: 12, failed: 0 } }), 4000)
    return { run_id: run.id }
  },
})
