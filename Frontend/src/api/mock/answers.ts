// Canned answers used while the backend is not ready.
// Repo paths follow each platform's real layout but line numbers, versions and
// dates are illustrative. Do not quote them as facts.

import type { AskResponse, Citation } from '../../types/api'

type Draft = Omit<AskResponse, 'id' | 'conversation_id' | 'question' | 'scope' | 'trace_id' | 'created_at'>

const XSOAR = 'https://github.com/demisto/content/blob/master/'
const SENTINEL = 'https://github.com/Azure/Azure-Sentinel/blob/master/'
const ELASTIC = 'https://github.com/elastic/integrations/blob/main/'
const SOAR = 'https://github.com/splunk-soar-connectors/'
const NETSKOPE = 'https://github.com/netskopeoss/ta_cloud_exchange_plugins/blob/main/'
const DATADOG = 'https://github.com/DataDog/integrations-extras/blob/master/'
const SPLUNKBASE = 'https://splunkbase.splunk.com/app/'

function cite(
  index: number,
  title: string,
  base: string,
  path: string,
  opts: Partial<Pick<Citation, 'kind' | 'platform' | 'lines' | 'snippet' | 'url'>> = {},
): Citation {
  const lines = opts.lines ?? null
  const anchor = lines ? `#L${lines[0]}-L${lines[1]}` : ''
  return {
    index,
    title,
    url: opts.url ?? base + path.split(' ').join('%20') + anchor,
    path,
    kind: opts.kind ?? 'code',
    platform: opts.platform ?? null,
    lines,
    snippet: opts.snippet ?? null,
  }
}

const usage = (llm_calls: number, input: number, output: number, latency: number) => ({
  llm_calls,
  input_tokens: input,
  output_tokens: output,
  cost_usd: Number(((input * 3 + output * 15) / 1_000_000).toFixed(4)),
  latency_ms: latency,
})

const oktaCount: Draft = {
  answer: `There are **9 integrations** for Okta across **6 platforms**. Okta Workforce Identity, Okta SSO and Okta Identity Cloud are counted as one product.

- Cortex XSOAR has two packs: Okta v2 [1] and Okta IAM [2]
- Microsoft Sentinel has the Okta Single Sign-On solution, with both a function app connector and a CCP connector [3]
- Elastic, Splunk, Splunk SOAR and Netskope CE each have one [4][5][6][7]
- Datadog has a community integration in integrations-extras [8]

Datadog's integration only ships logs, so it adds no SOAR or Observability use cases.`,
  citations: [
    cite(1, 'Okta v2 (Cortex XSOAR)', XSOAR, 'Packs/Okta/Integrations/Okta_v2/Okta_v2.yml', { kind: 'manifest', platform: 'Cortex XSOAR' }),
    cite(2, 'Okta IAM (Cortex XSOAR)', XSOAR, 'Packs/Okta/Integrations/Okta_IAM/Okta_IAM.yml', { kind: 'manifest', platform: 'Cortex XSOAR' }),
    cite(3, 'Okta Single Sign-On (Sentinel)', SENTINEL, 'Solutions/Okta Single Sign-On/Data/Solution_Okta.json', { kind: 'manifest', platform: 'Microsoft Sentinel' }),
    cite(4, 'Okta (Elastic)', ELASTIC, 'packages/okta/manifest.yml', { kind: 'manifest', platform: 'Elastic' }),
    cite(5, 'Splunk Add-on for Okta Identity Cloud', SPLUNKBASE, 'Splunk_TA_okta_identity_cloud/default/app.conf', { kind: 'manifest', platform: 'Splunk', url: SPLUNKBASE + '6553' }),
    cite(6, 'Okta (Splunk SOAR)', SOAR, 'okta/blob/main/okta.json', { kind: 'manifest', platform: 'Splunk SOAR' }),
    cite(7, 'Okta CTE (Netskope CE)', NETSKOPE, 'okta/manifest.json', { kind: 'manifest', platform: 'Netskope CE' }),
    cite(8, 'Okta (Datadog)', DATADOG, 'okta/manifest.json', { kind: 'manifest', platform: 'Datadog' }),
  ],
  blocks: [
    {
      type: 'table',
      title: 'Okta integrations by platform',
      columns: [
        { key: 'platform', label: 'Platform' },
        { key: 'integration', label: 'Integration' },
        { key: 'categories', label: 'Categories' },
        { key: 'use_cases', label: 'Use cases', align: 'right', format: 'number' },
      ],
      rows: [
        { cells: { platform: 'Cortex XSOAR', integration: 'Okta v2', categories: 'SIEM, SOAR', use_cases: 14 }, citations: [1] },
        { cells: { platform: 'Cortex XSOAR', integration: 'Okta IAM', categories: 'SOAR', use_cases: 6 }, citations: [2] },
        { cells: { platform: 'Microsoft Sentinel', integration: 'Okta Single Sign-On', categories: 'SIEM', use_cases: 3 }, citations: [3] },
        { cells: { platform: 'Elastic', integration: 'Okta', categories: 'SIEM', use_cases: 1 }, citations: [4] },
        { cells: { platform: 'Splunk', integration: 'Add-on for Okta Identity Cloud', categories: 'SIEM', use_cases: 4 }, citations: [5] },
        { cells: { platform: 'Splunk SOAR', integration: 'Okta', categories: 'SOAR', use_cases: 11 }, citations: [6] },
        { cells: { platform: 'Netskope CE', integration: 'Okta CTE', categories: 'SOAR', use_cases: 2 }, citations: [7] },
        { cells: { platform: 'Datadog', integration: 'Okta', categories: 'SIEM', use_cases: 1 }, citations: [8] },
      ],
    },
  ],
  grounding: 'grounded',
  usage: usage(2, 3140, 412, 2310),
}

const crowdstrikeIngest: Draft = {
  answer: `**4 platforms** ingest CrowdStrike Falcon alerts. They use two different APIs:

- The Event Streams API (\`/sensors/entities/datafeed/v2\`) on Splunk and Elastic [1][2]
- The Alerts API (\`/alerts/queries/alerts/v2\` then \`/alerts/entities/alerts/v2\`) on Cortex XSOAR and Sentinel [3][4]

All four authenticate with OAuth2 client credentials against \`/oauth2/token\`. Only XSOAR pages with an offset; the streaming integrations resume from the last stored offset instead.`,
  citations: [
    cite(1, 'CrowdStrike Falcon Event Streams (Splunk)', SPLUNKBASE, 'TA-crowdstrike-falcon-event-streams/default/inputs.conf', { kind: 'config', platform: 'Splunk', url: SPLUNKBASE + '5082' }),
    cite(2, 'falcon stream input (Elastic)', ELASTIC, 'packages/crowdstrike/data_stream/falcon/agent/stream/streaming.yml.hbs', { kind: 'config', platform: 'Elastic', lines: [1, 34] }),
    cite(3, 'CrowdStrikeFalcon.py fetch_incidents', XSOAR, 'Packs/CrowdStrikeFalcon/Integrations/CrowdStrikeFalcon/CrowdStrikeFalcon.py', { platform: 'Cortex XSOAR', lines: [2841, 2918], snippet: 'def fetch_incidents():\n    ...\n    response = http_request("GET", "/alerts/queries/alerts/v2", params=params)' }),
    cite(4, 'CrowdStrike Falcon Alerts connector (Sentinel)', SENTINEL, 'Solutions/CrowdStrike Falcon Endpoint Protection/Data Connectors/CrowdStrikeFalconAlerts_ccp/DataConnectorPoller.json', { kind: 'config', platform: 'Microsoft Sentinel', lines: [12, 58] }),
  ],
  blocks: [
    {
      type: 'table',
      title: 'Alert ingestion endpoints',
      columns: [
        { key: 'platform', label: 'Platform' },
        { key: 'endpoint', label: 'Endpoint', format: 'code' },
        { key: 'method', label: 'Method' },
        { key: 'auth', label: 'Auth' },
        { key: 'pagination', label: 'Pagination' },
      ],
      rows: [
        { cells: { platform: 'Splunk', endpoint: '/sensors/entities/datafeed/v2', method: 'GET', auth: 'OAuth2 client credentials', pagination: 'Stream offset' }, citations: [1] },
        { cells: { platform: 'Elastic', endpoint: '/sensors/entities/datafeed/v2', method: 'GET', auth: 'OAuth2 client credentials', pagination: 'Stream offset' }, citations: [2] },
        { cells: { platform: 'Cortex XSOAR', endpoint: '/alerts/queries/alerts/v2', method: 'GET', auth: 'OAuth2 client credentials', pagination: 'Offset / limit' }, citations: [3] },
        { cells: { platform: 'Microsoft Sentinel', endpoint: '/alerts/entities/alerts/v2', method: 'POST', auth: 'OAuth2 client credentials', pagination: 'None' }, citations: [4] },
      ],
    },
  ],
  grounding: 'grounded',
  usage: usage(2, 4021, 388, 2780),
}

const s1Isolate: Draft = {
  answer: `**2 SOAR platforms** can isolate a host for SentinelOne:

- **Cortex XSOAR**, command \`sentinelone-disconnect-agent\` [1]
- **Splunk SOAR**, action \`quarantine device\` [2]

Both call \`POST /web/api/v2.1/agents/actions/disconnect\`. Netskope CE has a SentinelOne plugin, but it only shares threat intel and has no response actions [3].`,
  citations: [
    cite(1, 'SentinelOne V2 (Cortex XSOAR)', XSOAR, 'Packs/SentinelOne/Integrations/SentinelOne-V2/SentinelOne-V2.yml', { kind: 'manifest', platform: 'Cortex XSOAR', lines: [1402, 1431] }),
    cite(2, 'SentinelOne (Splunk SOAR)', SOAR, 'sentinelone/blob/main/sentinelone.json', { kind: 'manifest', platform: 'Splunk SOAR', lines: [210, 248] }),
    cite(3, 'SentinelOne plugin (Netskope CE)', NETSKOPE, 'sentinelone/manifest.json', { kind: 'manifest', platform: 'Netskope CE' }),
  ],
  blocks: [
    {
      type: 'table',
      columns: [
        { key: 'platform', label: 'Platform' },
        { key: 'command', label: 'Command or action', format: 'code' },
        { key: 'reverse', label: 'Undo', format: 'code' },
      ],
      rows: [
        { cells: { platform: 'Cortex XSOAR', command: 'sentinelone-disconnect-agent', reverse: 'sentinelone-connect-agent' }, citations: [1] },
        { cells: { platform: 'Splunk SOAR', command: 'quarantine device', reverse: 'unquarantine device' }, citations: [2] },
      ],
    },
  ],
  grounding: 'grounded',
  usage: usage(2, 2650, 301, 1940),
}

const actorMapping: Draft = {
  answer: `Splunk and Sentinel both map Okta's \`actor.id\` to a user identifier, but into different schemas:

- **Splunk** aliases it to CIM \`user_id\` in props.conf [1]. The display name goes to \`user\` separately.
- **Sentinel** maps it to ASIM \`ActorUserId\` in the authentication parser and sets \`ActorUserIdType\` to "OktaId" [2]

Elastic, for comparison, renames it to ECS \`okta.actor.id\` and copies it into \`user.id\` [3].`,
  citations: [
    cite(1, 'props.conf (Splunk Add-on for Okta)', SPLUNKBASE, 'Splunk_TA_okta_identity_cloud/default/props.conf', { kind: 'config', platform: 'Splunk', url: SPLUNKBASE + '6553', snippet: 'FIELDALIAS-user_id = actor.id AS user_id' }),
    cite(2, 'ASimAuthenticationOktaSSO.yaml', SENTINEL, 'Parsers/ASimAuthentication/Parsers/ASimAuthenticationOktaSSO.yaml', { kind: 'code', platform: 'Microsoft Sentinel', lines: [74, 96] }),
    cite(3, 'system ingest pipeline (Elastic)', ELASTIC, 'packages/okta/data_stream/system/elasticsearch/ingest_pipeline/default.yml', { kind: 'config', platform: 'Elastic', lines: [118, 131] }),
  ],
  blocks: [
    {
      type: 'field_mapping',
      source_product: 'Okta',
      source_field: 'actor.id',
      mappings: [
        { platform: 'Splunk', integration: 'Add-on for Okta Identity Cloud', schema: 'CIM', target_field: 'user_id', transform: 'FIELDALIAS', citations: [1] },
        { platform: 'Microsoft Sentinel', integration: 'Okta Single Sign-On', schema: 'ASIM', target_field: 'ActorUserId', transform: 'project-rename', citations: [2] },
        { platform: 'Elastic', integration: 'Okta', schema: 'ECS', target_field: 'user.id', transform: 'rename, then set', citations: [3] },
      ],
    },
  ],
  grounding: 'grounded',
  usage: usage(3, 5210, 466, 3320),
}

const noRetry: Draft = {
  answer: `**3 of 7** integrations that call \`/api/v1/logs\` have no retry logic. Each of them logs the error and waits for the next poll.

The other four retry on HTTP 429. Sentinel and Elastic also read the \`X-Rate-Limit-Reset\` header before backing off [1][2].`,
  citations: [
    cite(1, 'Okta CCP poller (Sentinel)', SENTINEL, 'Solutions/Okta Single Sign-On/Data Connectors/OktaNativePollerConnectorV2/azuredeploy_Okta_native_poller_connector_v2.json', { kind: 'config', platform: 'Microsoft Sentinel', lines: [140, 162] }),
    cite(2, 'httpjson config (Elastic)', ELASTIC, 'packages/okta/data_stream/system/agent/stream/httpjson.yml.hbs', { kind: 'config', platform: 'Elastic', lines: [20, 44] }),
    cite(3, 'Okta_v2.py http_request', XSOAR, 'Packs/Okta/Integrations/Okta_v2/Okta_v2.py', { platform: 'Cortex XSOAR', lines: [88, 121] }),
    cite(4, 'okta_connector.py _make_rest_call', SOAR, 'okta/blob/main/okta_connector.py', { platform: 'Splunk SOAR', lines: [140, 196] }),
    cite(5, 'okta/main.py (Netskope CE)', NETSKOPE, 'okta/main.py', { platform: 'Netskope CE', lines: [62, 101] }),
    cite(6, 'okta/datadog_checks (Datadog)', DATADOG, 'okta/datadog_checks/okta/okta.py', { platform: 'Datadog', lines: [31, 70] }),
    cite(7, 'TA input okta_logs.py (Splunk)', SPLUNKBASE, 'Splunk_TA_okta_identity_cloud/bin/okta_logs.py', { kind: 'code', platform: 'Splunk', url: SPLUNKBASE + '6553' }),
  ],
  blocks: [
    {
      type: 'table',
      title: 'Callers of /api/v1/logs',
      columns: [
        { key: 'integration', label: 'Integration' },
        { key: 'platform', label: 'Platform' },
        { key: 'retry', label: 'Retry', format: 'boolean' },
        { key: 'backoff', label: 'Backoff' },
        { key: 'rate_limit', label: 'Reads rate-limit headers', format: 'boolean' },
      ],
      rows: [
        { cells: { integration: 'Okta v2', platform: 'Cortex XSOAR', retry: false, backoff: 'none', rate_limit: false }, citations: [3] },
        { cells: { integration: 'Okta', platform: 'Splunk SOAR', retry: false, backoff: 'none', rate_limit: false }, citations: [4] },
        { cells: { integration: 'Okta CTE', platform: 'Netskope CE', retry: false, backoff: 'none', rate_limit: true }, citations: [5] },
        { cells: { integration: 'Okta Single Sign-On', platform: 'Microsoft Sentinel', retry: true, backoff: 'exponential', rate_limit: true }, citations: [1] },
        { cells: { integration: 'Okta', platform: 'Elastic', retry: true, backoff: 'fixed 60s', rate_limit: true }, citations: [2] },
        { cells: { integration: 'Okta', platform: 'Datadog', retry: true, backoff: 'exponential', rate_limit: false }, citations: [6] },
        { cells: { integration: 'Add-on for Okta Identity Cloud', platform: 'Splunk', retry: true, backoff: 'fixed 30s', rate_limit: false }, citations: [7] },
      ],
    },
  ],
  grounding: 'grounded',
  usage: usage(2, 4410, 352, 2470),
}

const coverageGaps: Draft = {
  answer: `**11 products** have SIEM integrations but no SOAR actions on any platform we index. The five with the most SIEM coverage are below.

These are counted from use-case categories, not from integration labels. A Sentinel solution that only ships analytics rules still counts as SIEM [1].`,
  citations: [
    cite(1, 'Zscaler Internet Access (Sentinel)', SENTINEL, 'Solutions/Zscaler Internet Access/Data/Solution_ZscalerZIA.json', { kind: 'manifest', platform: 'Microsoft Sentinel' }),
    cite(2, 'zscaler_zia (Elastic)', ELASTIC, 'packages/zscaler_zia/manifest.yml', { kind: 'manifest', platform: 'Elastic' }),
    cite(3, 'aws cloudtrail (Elastic)', ELASTIC, 'packages/aws/data_stream/cloudtrail/manifest.yml', { kind: 'manifest', platform: 'Elastic' }),
    cite(4, 'GitHub (Sentinel)', SENTINEL, 'Solutions/GitHub/Data/Solution_GitHub.json', { kind: 'manifest', platform: 'Microsoft Sentinel' }),
    cite(5, 'cisco_umbrella (Elastic)', ELASTIC, 'packages/cisco_umbrella/manifest.yml', { kind: 'manifest', platform: 'Elastic' }),
  ],
  blocks: [
    {
      type: 'table',
      title: 'Products with SIEM coverage and no SOAR actions',
      columns: [
        { key: 'product', label: 'Product' },
        { key: 'siem', label: 'SIEM integrations', align: 'right', format: 'number' },
        { key: 'soar', label: 'SOAR actions', align: 'right', format: 'number' },
        { key: 'platforms', label: 'Platforms' },
      ],
      rows: [
        { cells: { product: 'Zscaler Internet Access', siem: 4, soar: 0, platforms: 'Sentinel, Elastic, Splunk, Datadog' }, citations: [1, 2] },
        { cells: { product: 'AWS CloudTrail', siem: 4, soar: 0, platforms: 'Sentinel, Elastic, Splunk, Datadog' }, citations: [3] },
        { cells: { product: 'GitHub Enterprise', siem: 3, soar: 0, platforms: 'Sentinel, Elastic, Splunk' }, citations: [4] },
        { cells: { product: 'Cisco Umbrella', siem: 3, soar: 0, platforms: 'Sentinel, Elastic, Splunk' }, citations: [5] },
        { cells: { product: 'Cloudflare', siem: 2, soar: 0, platforms: 'Elastic, Datadog' } },
      ],
    },
  ],
  grounding: 'grounded',
  usage: usage(2, 2980, 341, 2110),
}

const splunkOktaUseCases: Draft = {
  answer: `The Splunk Add-on for Okta Identity Cloud implements **4 use cases**, all SIEM ingestion [1]. It has no response actions. For those on Splunk you would use the Splunk SOAR Okta connector, which has 11 [2].`,
  citations: [
    cite(1, 'inputs.conf.spec (Splunk Add-on for Okta)', SPLUNKBASE, 'Splunk_TA_okta_identity_cloud/README/inputs.conf.spec', { kind: 'config', platform: 'Splunk', url: SPLUNKBASE + '6553' }),
    cite(2, 'Okta (Splunk SOAR)', SOAR, 'okta/blob/main/okta.json', { kind: 'manifest', platform: 'Splunk SOAR' }),
  ],
  blocks: [
    {
      type: 'table',
      columns: [
        { key: 'use_case', label: 'Use case' },
        { key: 'category', label: 'Category' },
        { key: 'input', label: 'Input', format: 'code' },
        { key: 'endpoint', label: 'Endpoint', format: 'code' },
      ],
      rows: [
        { cells: { use_case: 'Ingest system log', category: 'SIEM', input: 'okta_identity_cloud://logs', endpoint: '/api/v1/logs' }, citations: [1] },
        { cells: { use_case: 'Ingest users', category: 'SIEM', input: 'okta_identity_cloud://users', endpoint: '/api/v1/users' }, citations: [1] },
        { cells: { use_case: 'Ingest groups', category: 'SIEM', input: 'okta_identity_cloud://groups', endpoint: '/api/v1/groups' }, citations: [1] },
        { cells: { use_case: 'Ingest applications', category: 'SIEM', input: 'okta_identity_cloud://apps', endpoint: '/api/v1/apps' }, citations: [1] },
      ],
    },
  ],
  grounding: 'grounded',
  usage: usage(1, 1820, 210, 1260),
}

const oktaChronology: Draft = {
  answer: `Splunk supported Okta log ingestion first, about **three years before Sentinel**:

- Splunk, through the original Okta add-on, in 2017 [1]
- Elastic, in the Okta module that later became an integration package, in 2020 [2]
- Sentinel, with the function app connector, in 2021 [3]

Sentinel moved to the codeless (CCP) connector in 2024 [4]. Dates come from changelogs where they exist and fall back to git history.`,
  citations: [
    cite(1, 'Splunkbase release history', SPLUNKBASE, 'app/3682#release-notes', { kind: 'changelog', platform: 'Splunk', url: SPLUNKBASE + '3682' }),
    cite(2, 'changelog.yml (Elastic Okta)', ELASTIC, 'packages/okta/changelog.yml', { kind: 'changelog', platform: 'Elastic', lines: [610, 618] }),
    cite(3, 'ReleaseNotes.md (Sentinel Okta)', SENTINEL, 'Solutions/Okta Single Sign-On/ReleaseNotes.md', { kind: 'changelog', platform: 'Microsoft Sentinel' }),
    cite(4, 'ReleaseNotes.md (Sentinel Okta)', SENTINEL, 'Solutions/Okta Single Sign-On/ReleaseNotes.md', { kind: 'changelog', platform: 'Microsoft Sentinel', lines: [3, 5] }),
  ],
  blocks: [
    {
      type: 'timeline',
      title: 'Okta log ingestion, first supported',
      events: [
        { date: '2017-03', version: '1.0.0', platform: 'Splunk', label: 'Okta add-on ingests the system log', date_source: 'release_notes', citations: [1] },
        { date: '2020-04-14', version: '0.1.0', platform: 'Elastic', label: 'Okta system log data stream', date_source: 'changelog', citations: [2] },
        { date: '2021-08-02', version: '1.0.0', platform: 'Microsoft Sentinel', label: 'Function app connector for Okta SSO', date_source: 'git_history', citations: [3] },
        { date: '2024-02-19', version: '3.0.0', platform: 'Microsoft Sentinel', label: 'Codeless (CCP) connector replaces the function app', date_source: 'changelog', citations: [4] },
      ],
    },
  ],
  grounding: 'grounded',
  usage: usage(2, 3570, 398, 2650),
}

const crowdstrikeOrder: Draft = {
  answer: `CrowdStrike use cases were added to Cortex XSOAR in this order: detections first, then host containment, then IOC management, then alert-based fetching. Each step comes from the pack's ReleaseNotes [1].`,
  citations: [
    cite(1, 'CrowdStrikeFalcon ReleaseNotes', XSOAR, 'Packs/CrowdStrikeFalcon/ReleaseNotes', { kind: 'changelog', platform: 'Cortex XSOAR' }),
    cite(2, 'CrowdStrikeFalcon.yml commands', XSOAR, 'Packs/CrowdStrikeFalcon/Integrations/CrowdStrikeFalcon/CrowdStrikeFalcon.yml', { kind: 'manifest', platform: 'Cortex XSOAR' }),
  ],
  blocks: [
    {
      type: 'timeline',
      events: [
        { date: '2019-02', version: '1.0.0', platform: 'Cortex XSOAR', label: 'Fetch detections as incidents', date_source: 'git_history', citations: [2] },
        { date: '2019-09', version: '1.2.0', platform: 'Cortex XSOAR', label: 'Contain and lift containment on hosts', date_source: 'git_history', citations: [2] },
        { date: '2020-11-03', version: '1.4.0', platform: 'Cortex XSOAR', label: 'Create, update and delete custom IOCs', date_source: 'release_notes', citations: [1] },
        { date: '2022-06-21', version: '1.9.0', platform: 'Cortex XSOAR', label: 'Run RTR scripts on hosts', date_source: 'release_notes', citations: [1] },
        { date: '2023-08-15', version: '1.12.0', platform: 'Cortex XSOAR', label: 'Fetch from the Alerts API', date_source: 'release_notes', citations: [1] },
      ],
    },
  ],
  grounding: 'grounded',
  usage: usage(2, 2890, 276, 2020),
}

const oktaPriority: Draft = {
  answer: `For a new Okta integration, start with **system log ingestion** and **suspend user**. Both are on 6 or more platforms and need no paid add-on.

Group and app inventory rank P3: few platforms implement them and none added them recently. The score uses only indexed data. The weights are in the formula below.`,
  citations: [
    cite(1, 'Okta v2 commands (Cortex XSOAR)', XSOAR, 'Packs/Okta/Integrations/Okta_v2/Okta_v2.yml', { kind: 'manifest', platform: 'Cortex XSOAR' }),
    cite(2, 'Okta actions (Splunk SOAR)', SOAR, 'okta/blob/main/okta.json', { kind: 'manifest', platform: 'Splunk SOAR' }),
    cite(3, 'Okta API rate limits and scopes', 'https://developer.okta.com/', 'docs/reference/rl-global-mgmt/', { kind: 'vendor_doc' }),
  ],
  blocks: [
    {
      type: 'priority',
      formula: '0.4 × prevalence + 0.2 × momentum + 0.2 × licence access + 0.2 × gap',
      items: [
        { use_case: 'Ingest system log', category: 'SIEM', tier: 'P1', score: 0.86, signals: [{ name: 'Prevalence', value: 1, weight: 0.4 }, { name: 'Momentum', value: 0.6, weight: 0.2 }, { name: 'Licence', value: 1, weight: 0.2 }, { name: 'Gap', value: 0.7, weight: 0.2 }], citations: [1, 3] },
        { use_case: 'Suspend user', category: 'SOAR', tier: 'P1', score: 0.79, signals: [{ name: 'Prevalence', value: 0.8, weight: 0.4 }, { name: 'Momentum', value: 0.7, weight: 0.2 }, { name: 'Licence', value: 1, weight: 0.2 }, { name: 'Gap', value: 0.6, weight: 0.2 }], citations: [1, 2] },
        { use_case: 'Clear user sessions', category: 'SOAR', tier: 'P2', score: 0.61, signals: [{ name: 'Prevalence', value: 0.5, weight: 0.4 }, { name: 'Momentum', value: 0.9, weight: 0.2 }, { name: 'Licence', value: 1, weight: 0.2 }, { name: 'Gap', value: 0.2, weight: 0.2 }], citations: [2] },
        { use_case: 'Reset password', category: 'SOAR', tier: 'P2', score: 0.55, signals: [{ name: 'Prevalence', value: 0.5, weight: 0.4 }, { name: 'Momentum', value: 0.3, weight: 0.2 }, { name: 'Licence', value: 1, weight: 0.2 }, { name: 'Gap', value: 0.4, weight: 0.2 }], citations: [1, 2] },
        { use_case: 'Ingest group membership', category: 'SIEM', tier: 'P3', score: 0.38, signals: [{ name: 'Prevalence', value: 0.3, weight: 0.4 }, { name: 'Momentum', value: 0.1, weight: 0.2 }, { name: 'Licence', value: 1, weight: 0.2 }, { name: 'Gap', value: 0.1, weight: 0.2 }], citations: [1] },
      ],
    },
  ],
  grounding: 'grounded',
  usage: usage(3, 6120, 520, 3880),
}

const crowdstrikeLicensing: Draft = {
  answer: `With an **NFR licence** you can build detection ingestion and host containment. Both need Falcon Insight XDR, which CrowdStrike includes in partner NFR bundles [1].

Custom IOC management needs Falcon Prevent only. Falcon Intelligence lookups are **not documented** for NFR, so treat them as unknown until a partner manager confirms [2].`,
  citations: [
    cite(1, 'CrowdStrikeFalcon README, prerequisites', XSOAR, 'Packs/CrowdStrikeFalcon/Integrations/CrowdStrikeFalcon/README.md', { kind: 'readme', platform: 'Cortex XSOAR', lines: [3, 18] }),
    cite(2, 'Falcon bundles and modules', 'https://www.crowdstrike.com/', 'products/bundles/', { kind: 'vendor_doc' }),
    cite(3, 'Falcon free trial', 'https://www.crowdstrike.com/', 'products/trials/try-falcon/', { kind: 'vendor_doc' }),
  ],
  blocks: [
    {
      type: 'licensing',
      product: 'CrowdStrike Falcon',
      items: [
        { use_case: 'Ingest detections', free_trial: 'yes', nfr: 'yes', licensed: 'yes', requirement: 'Falcon Insight XDR', citations: [1, 3] },
        { use_case: 'Contain host', free_trial: 'yes', nfr: 'yes', licensed: 'yes', requirement: 'Falcon Insight XDR', citations: [1] },
        { use_case: 'Manage custom IOCs', free_trial: 'yes', nfr: 'yes', licensed: 'yes', requirement: 'Falcon Prevent', citations: [1] },
        { use_case: 'Run RTR scripts', free_trial: 'no', nfr: 'not_documented', licensed: 'yes', requirement: 'Falcon Insight XDR + RTR admin role', citations: [1] },
        { use_case: 'Intel indicator lookup', free_trial: 'no', nfr: 'not_documented', licensed: 'yes', requirement: 'Falcon Intelligence', citations: [2] },
      ],
    },
  ],
  grounding: 'partial',
  usage: usage(3, 5480, 488, 3610),
}

const notFound: Draft = {
  answer: `I couldn't find anything in the index that answers this. The atlas covers integrations, their use cases, APIs, field mappings, error handling, dates and licensing. Try naming a product or platform, for example "Which platforms ingest Okta logs?"`,
  citations: [],
  blocks: [],
  grounding: 'not_found',
  usage: usage(1, 980, 74, 860),
}

const rules: { test: RegExp; draft: Draft; trace: string }[] = [
  { test: /priorit|build first|p1/i, draft: oktaPriority, trace: 'tr_okta_priority' },
  { test: /how many.*okta|okta.*how many/i, draft: oktaCount, trace: 'tr_okta_count' },
  { test: /crowdstrike.*(alert|ingest)/i, draft: crowdstrikeIngest, trace: 'tr_cs_ingest' },
  { test: /isolate.*sentinelone|sentinelone.*isolate/i, draft: s1Isolate, trace: 'tr_s1_isolate' },
  { test: /actor\.id|map.*okta/i, draft: actorMapping, trace: 'tr_actor_map' },
  { test: /api\/v1\/logs|retry/i, draft: noRetry, trace: 'tr_no_retry' },
  { test: /gap/i, draft: coverageGaps, trace: 'tr_gaps' },
  { test: /use cases.*splunk.*okta|splunk.*okta.*use case/i, draft: splunkOktaUseCases, trace: 'tr_splunk_okta' },
  { test: /when.*(sentinel|first).*okta|okta.*first/i, draft: oktaChronology, trace: 'tr_okta_chrono' },
  { test: /order.*crowdstrike|crowdstrike.*order/i, draft: crowdstrikeOrder, trace: 'tr_cs_order' },
  { test: /licen[cs]e|nfr|trial/i, draft: crowdstrikeLicensing, trace: 'tr_cs_licence' },
]

export function matchAnswer(question: string): { draft: Draft; trace: string } {
  const hit = rules.find((r) => r.test.test(question))
  return hit ?? { draft: notFound, trace: 'tr_not_found' }
}
