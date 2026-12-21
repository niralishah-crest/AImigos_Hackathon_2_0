# IntegrationAtlas: Problem Statement Explained

Crest Data Hackathon 2.0, Problem Statement 1: *"Map every connector. Ask anything."*

This guide explains the problem statement section by section. Each section gives what the official PDF (`IntegrationAtlas.pdf`) says, then what it means for our build.

- **"The PDF says"** marks the requirements. Treat these as fixed.
- **"Team notes"** marks our interpretation and suggestions. These are open for discussion.

---

## Contents

1. [TL;DR](#1-tldr)
2. [The problem](#2-the-problem)
3. [The five capabilities and qualification gate](#3-the-five-capabilities-and-qualification-gate)
4. [Pillar 1: Data ingestion and extraction](#4-pillar-1-data-ingestion-and-extraction)
5. [Pillar 2: Knowledge store](#5-pillar-2-knowledge-store)
6. [Pillar 3: Q&A agent](#6-pillar-3-qa-agent)
7. [Pillar 4: Chronology and prioritisation](#7-pillar-4-chronology-and-prioritisation)
8. [Pillar 5: Licensing](#8-pillar-5-licensing)
9. [Good to have: Traceability and observability](#9-good-to-have-traceability-and-observability)
10. [Sample inputs (data sources)](#10-sample-inputs-data-sources)
11. [Deliverables](#11-deliverables)
12. [Evaluation criteria](#12-evaluation-criteria)
13. [Glossary](#13-glossary)

---

## 1. TL;DR

- **What we build:** a system that reads integrations (connectors, add-ons, content packs) from SIEM, SOAR and observability platforms. It extracts structured facts from them, stores those facts, and answers natural-language questions with citations.
- **Qualification gate:** all 5 pillars, **at least 4 platforms**, **at least 50 integrations**.
- **Deliverables:**
  - a platform with a chat UI
  - a `POST /ask` API
  - an eval report
  - a short demo
  - a one-page architecture note
- **Scoring:** 60% of the score is correctness: answer quality (30%) plus extraction accuracy (30%). Plan for a careful data pipeline with a grounded agent on top, not a big RAG over raw files.

---

## 2. The problem

**The PDF says:** security and observability vendors such as Splunk, Microsoft Sentinel, Elastic, Cortex XSOAR, Netskope Cloud Exchange and Datadog publish hundreds of integrations. An integration is a connector that links a **source product** (Okta, CrowdStrike, AWS and so on) to a **target platform** (the SIEM, SOAR or observability tool).

Each integration holds practical knowledge:

| Knowledge | Example |
|---|---|
| Which use cases it covers | Only ingests logs? Or can it also block a user or isolate a host? |
| Which APIs it calls | Okta `/api/v1/logs` |
| How it transforms fields | Okta `actor.id` becomes ECS `user.id` or Splunk CIM `user_id` |
| How it handles failures | Retries, backoff, logging |

**Why that's hard:** the knowledge is scattered and inconsistent.

- **Different languages:** Python (XSOAR, Splunk SOAR), KQL and JSON (Sentinel), YAML and ingest pipelines (Elastic), `.conf` files (Splunk).
- **Different formats:** each platform packages integrations differently, with its own manifest schema and folder layout.
- **Different sources:** code repos, README files, vendor doc sites, marketplace pages.

Today, a question like *"Who integrates with Okta, and what do they actually pull?"* means manually opening dozens of repos across several platforms. **Our job is to build the "atlas" that answers it instantly.**

---

## 3. The five capabilities and qualification gate

**The PDF says:** the system must:

1. **Read** data sources across SIEM, SOAR and observability platforms.
2. **Extract** structured knowledge from each one.
3. **Store** that knowledge so it can be queried.
4. **Answer** natural-language questions through an agent grounded in that knowledge.
5. **Onboard** a new data source through config, with no code changes, processing only what's new.

> **Minimum to qualify:** all 5 pillars, at least 4 platforms, at least 50 integrations.

**Team notes:** this is a pass/fail gate. Missing any of the three (5 pillars, 4 platforms, 50 integrations) likely disqualifies us, however good the rest is. Hit the gate early, then improve quality.

---

## 4. Pillar 1: Data ingestion and extraction

### 4.1 LLM-assisted pipeline, deterministic parsing where possible

**The PDF says:** "An LLM-assisted pipeline, with deterministic parsing where possible."

**Team notes:** mix the two modes deliberately.

| Approach | Use it for | Why |
|---|---|---|
| **Deterministic parsing** (JSON/YAML parsers, regex, AST) | Manifests, metadata, config files, code with predictable structure | Free, fast, repeatable, no hallucination |
| **LLM extraction** | Unstructured READMEs, free-text docs, inferring use cases from code logic, licensing text | Handles variety that rules can't |

Why this matters for scoring: **low token usage** is scored (Engineering, 10%) and **extraction accuracy** is 30%. Deterministic parsing helps both.

The pattern to follow:

1. Parse the structure first.
2. Send only the parts that need interpretation to the LLM, as small focused chunks.
3. Enforce a strict output schema (JSON) on the LLM.

Candidate files to parse deterministically (verify per repo):

| Platform | Useful files |
|---|---|
| Cortex XSOAR | `pack_metadata.json` (name, version, dates), integration YAML `script.commands` (every action, e.g. `cs-falcon-contain-host`), `ReleaseNotes/` |
| Microsoft Sentinel | Solution metadata JSON, data connector JSON (API polling config), analytic rule YAML, parsers (KQL) |
| Elastic | `manifest.yml` (version, categories), ingest pipeline YAML (field mappings to ECS), `fields.yml`, `changelog.yml` (useful for chronology) |
| Splunk | `app.conf` (version), `props.conf` / `transforms.conf` (extractions, CIM aliases), `inputs.conf`, Python modular inputs |
| Splunk SOAR | Connector JSON (every action with parameters), Python connector code |
| Netskope CE | Plugin `manifest.json`, Python code |
| Datadog | `manifest.json`, `metadata.csv` (metrics), `conf.yaml.example`, `CHANGELOG.md` |

### 4.2 Data sources

**The PDF says:** "public data sources, such as code, documentation or any other details. Public vendor documentation counts as a data source too, e.g. for licensing."

**Team notes:** we are not limited to repos. Allowed sources include:

- integration code and READMEs
- integration documentation pages
- **vendor docs for the source product:** pricing and feature-tier pages, API docs listing the required scopes or plans. This is where licensing answers come from.

### 4.3 Onboarding

**The PDF says:** "adding a new data source should be easy: add it through config, re-run, and only the new integrations are processed. No code changes needed."

That sentence contains three separate requirements:

1. **Config-driven.** A new source is a config entry, not a new code module. For example:

   ```yaml
   - name: datadog
     platform: Datadog
     category_default: Observability
     type: git
     repo: https://github.com/DataDog/integrations-core
     integration_glob: "*/manifest.json"
     parser: json_manifest          # reuse an existing generic parser
     field_paths:
       name: display_on_public_website_name
       version: version
   ```

   **Team notes:** write parsers as **reusable generic strategies**: a JSON manifest parser, a YAML parser, a conf-file parser, and a "code + README to LLM" fallback. Config selects and parameterises them. No platform-specific `if` branches in the code.

2. **Re-run.** The same command processes the new source.

3. **Only new integrations are processed (incremental).** Track what is already indexed:
   - Hash each integration's files and skip it if the hash hasn't changed.
   - Store the git commit SHA per source and process only changed folders.
   - Cache LLM outputs keyed by input hash.

**Demo idea:** add a new platform live with nothing but a config edit. Then show that the re-run makes **0 LLM calls** for existing integrations and spends tokens only on the new ones.

### 4.4 What to extract per integration (our schema)

**The PDF says:** extract the following for each integration. Each field is explained below.

#### (a) Source product and target platform

- **Source product:** the external product, e.g. Okta, CrowdStrike, SentinelOne, AWS CloudTrail.
- **Target platform:** where the integration runs, e.g. Splunk, Sentinel, XSOAR.
- **Team notes:** one integration can cover several products. Examples: a "Microsoft 365 Defender" pack, or an "AWS" add-on covering many services. Decide how to model this (one-to-many) and document the decision.

#### (b) Implemented use cases

- Examples from the PDF: log ingestion, alert enrichment, incident response actions, metrics collection.
- **Team notes:** be granular. "Isolate host", "block IP", "disable user", "get file reputation", "ingest audit logs" and "ingest alerts" are separate use cases, because the questions ask about specific ones.
- **Define a controlled taxonomy** (a fixed list of canonical use cases) and map each integration's commands and inputs onto it. Otherwise "isolate host", "contain host", "quarantine endpoint" and "network-contain" won't match across platforms.

#### (c) API endpoints used

For each API call:

| Attribute | Example |
|---|---|
| Path | `/api/v1/logs` |
| HTTP method | GET |
| Auth type | API key, OAuth2 client credentials, basic, bearer |
| Pagination | Cursor, `Link: next` header, offset/limit, none |
| Rate-limit handling | Reads `X-Rate-Limit-*` headers or handles HTTP 429, or not |

**Team notes:** link each endpoint to the **use case** that calls it. "Which use case calls which API" is an explicit Pillar 2 requirement. Normalise paths (strip hosts, path params, query strings) so `/api/v1/logs` matches across integrations.

#### (d) Field transformations and mappings

- Source field to target field, e.g. Okta `actor.id` maps to:
  - ECS `user.id`
  - CIM `user_id`
  - OCSF `actor.user.uid`
- Note which normalisation schema the integration uses:
  - **OCSF**: Open Cybersecurity Schema Framework.
  - **ECS**: Elastic Common Schema.
  - **CIM**: Splunk Common Information Model.
  - **ASIM** (Sentinel's Advanced Security Information Model) is not named in the PDF, but it is Sentinel's equivalent.
- This feeds questions like *"How does Splunk map Okta's `actor.id` compared with Sentinel's?"*
- **Team notes:** this is the hardest and largest extraction. Mappings live in ingest pipelines, `props.conf`/`transforms.conf`, KQL parsers and Python code. Parse deterministically wherever possible.

#### (e) Error handling patterns

- Retries (yes or no, how many), backoff (exponential, fixed, none), logging.
- **Team notes:** store **explicit negatives**. Record `retry: false`; don't leave the field empty. Otherwise we can't tell "has no retry" from "we didn't extract it". The question *"Which integrations call `/api/v1/logs` but have no retry logic?"* depends on this.

#### (f) Category per use case: SIEM, SOAR or Observability

- **The PDF says:** the category is per **use case**, not per integration.
- A single XSOAR pack can include log fetching (SIEM-like) and response actions (SOAR).
- Typical mapping:

  | Use case type | Category |
  |---|---|
  | Data ingestion and detection | SIEM |
  | Actions and response | SOAR |
  | Metrics, traces, APM | Observability |

#### (g) Version and date for each use case when added

- When was each use case introduced? For example, "isolate host added in v2.3.0, March 2023".
- Sources: changelogs, release notes, git history (the first commit containing the command or input), version fields in metadata.
- **Team notes:** this directly feeds Pillar 4 (chronology). Document which source wins when they conflict.

#### (h) Source product licence or permissions needed

- What the integration says it needs. Examples:
  - "Okta API token with `okta.logs.read` scope"
  - "CrowdStrike Falcon Insight licence"
  - "admin role"
- Combined with vendor docs in Pillar 5.

### 4.5 Product name normalisation (entity resolution)

**The PDF says:** "The same product can appear under different names (e.g. 'CrowdStrike', 'Falcon', 'CrowdStrike Falcon'). Count it as one product."

**Team notes:** this is **explicitly scored** ("products counted correctly" sits in the 30% extraction bucket). If CrowdStrike counts as 3 products, every "how many" answer is wrong.

Approaches:

- a curated **alias dictionary** (canonical name and its aliases)
- fuzzy matching plus LLM confirmation for ambiguous cases
- **vendor** and **product** as separate entities (vendor CrowdStrike, product Falcon), with a documented rule for what counts as "one product"

Edge cases to decide together:

| Aliases | Decision needed |
|---|---|
| Defender for Endpoint / MDE / Microsoft Defender ATP (old name) | Same product |
| PAN-OS / Palo Alto Firewall / NGFW | Same product |
| Okta / Okta Workforce Identity | Probably the same |
| Cisco Umbrella vs Cisco ASA | Different products |

---

## 5. Pillar 2: Knowledge store

**The PDF says:** store the extracted knowledge so the agent can query it across products, platforms and use cases, **including how they relate**:

- which integration connects which product to which platform
- which use case calls which API
- which field maps to which

"How you store and retrieve it is up to you. Explain your choice in the architecture note."

**Team notes:** this is our main system-design decision. The data is naturally a graph:

```
(Product) <-[:SOURCE]- (Integration) -[:RUNS_ON]-> (Platform)
(Integration) -[:IMPLEMENTS]-> (UseCase) -[:CALLS]-> (APIEndpoint)
(Integration) -[:MAPS {schema}]-> (FieldMapping: src_field -> dst_field)
(UseCase) -[:REQUIRES]-> (License)
(any node / fact) -[:CITED_FROM]-> (SourceFile URL)
```

Options:

| Option | Strengths | Weaknesses |
|---|---|---|
| **Relational DB** (SQLite / Postgres) | Exact counts, joins, "X but not Y", cheap, simple | Multi-hop needs several joins (usually fine) |
| **Graph DB** (e.g. Neo4j) | Natural fit for relationships and traversal | More infrastructure; LLM-to-Cypher can be fragile |
| **Vector store only** | Easy semantic search over docs | Bad at counts, aggregates and negation; fails "how many" and "coverage gap" questions |
| **Hybrid** (structured + vector) | Structured store for facts, vectors for fuzzy text lookup | Two systems to keep in sync |

**Key points:**

- Most required questions are aggregates or negations, so a **structured store is essential**. A vector store is optional, for unstructured lookups.
- **Every stored fact needs a citation pointer** (file path or URL, ideally with line numbers). The agent must cite sources.

---

## 6. Pillar 3: Q&A agent

**The PDF says:**

- The agent answers questions over the indexed data, **including multi-hop ones**.
- It **cites the source files** behind each answer.
- Users talk to it through a **chat interface** that shows citations as **links to the source files**.

### What each sample question tests

| Question (from the PDF) | What it tests | What we need |
|---|---|---|
| How many integrations exist for Okta? | Count / aggregation | Correct product normalisation; an exact count from structured data, not an LLM guess |
| Which platforms implement CrowdStrike alert ingestion, and with which APIs? | Filter + join (product, use case, platform, API) | Use case linked to API endpoints |
| Which SOAR platforms support "isolate host" for SentinelOne? | Category filter + use case taxonomy | Normalised use case names; category = SOAR |
| How does Splunk's integration map Okta's `actor.id` compared with Sentinel's? | Field-level comparison across platforms | Extracted field mappings per integration |
| Which integrations call `/api/v1/logs` but have no retry logic? | Join + **negation** | Explicit `retry=false`; normalised endpoint paths |
| What are the coverage gaps, meaning products with SIEM integrations but no SOAR actions? | Set difference across the whole dataset | Category per use case; set logic (retrieval alone cannot do this) |
| Which use cases are implemented by Splunk integration of Okta? | Simple lookup | Integration-to-use-case links |

### Key concepts

- **Multi-hop:** the answer needs several linked lookups, e.g. product, then integrations, then use cases, then APIs, then retry flags.
- **Citations:** link to the **actual file** that supports the claim, e.g. a GitHub link to the specific integration YAML. A generic repo homepage won't do. The hidden evaluation checks "correct citations".

### Suggested agent design (team notes)

- A **tool-using agent** with tools such as:
  - `query_structured(sql)`: counts, joins, negations, gaps
  - `get_integration(id)`: full detail for one integration
  - `compare_field_mappings(product, field, platforms)`
  - `search_docs(text)`: semantic fallback over unstructured docs
- Each tool returns results **with citation IDs attached**.
- The LLM writes the final answer **only from tool outputs**. This keeps it grounded and stops hallucination.

---

## 7. Pillar 4: Chronology and prioritisation

### 7.1 Chronological order

**The PDF says:** cover the "chronological order in which use cases get added to platforms."

Example questions we should handle:

- "When did Sentinel first support Okta log ingestion, compared with Splunk and Elastic?"
- "In what order were CrowdStrike use cases added to XSOAR?" For example: alert fetch, then isolate host, then IOC management.

**Team notes:** this requires the **dated use-case records** from Pillar 1(g). Date sources include changelogs, release notes, metadata created dates and git history. Document the source precedence.

### 7.2 Prioritisation (P1, P2, P3)

**The PDF says:** customers want to know which use case to consider first for GTM (go-to-market). "Base the ranking on the indexed data, and document how you calculate it."

There is **no prescribed formula**. We define one, and it must be:

1. derived from the indexed data, and
2. documented.

**Team notes:** candidate signals:

| Signal | Idea | Effect |
|---|---|---|
| Prevalence | How many platforms or integrations already implement the use case | Widely implemented means proven demand, so a higher priority |
| Momentum | How many platforms added it recently | Trending, so a higher priority |
| Category importance | Ingestion is a prerequisite for detection and response | Foundation use cases rank higher |
| Licence accessibility | Works on a free or base licence vs. needs a premium add-on | Accessible ranks higher (ties to Pillar 5) |
| Gap opportunity | Demand on other platforms but missing on the target platform | Opportunity, so a higher priority |

Example formula (to be agreed):

```
score = 0.4 * prevalence + 0.2 * momentum + 0.2 * licence_accessibility + 0.2 * gap
P1 = top third, P2 = middle third, P3 = bottom third
```

The agent should be able to **explain why** a use case is P1 by showing its signal values.

---

## 8. Pillar 5: Licensing

**The PDF says:**

- Features supported in the **Free Trial**, **NFR** or **Licensed** version of the source product.
- Which source product licence is needed for each use case. "Customers like to prioritise, but if the licence isn't available they deprioritise the use case."
- "Use the integration's docs and the vendor's public docs. **Cite every claim.**"

### Licence types

| Term | Meaning |
|---|---|
| **Free Trial** | Time-limited evaluation of the product |
| **NFR (Not For Resale)** | Licence vendors give partners for development, testing and demos; not for production resale. Very relevant to an integration-building company: "can we build this use case with our NFR licence?" |
| **Licensed** | Full paid production licence, possibly with tiers or add-ons |

Example: "Isolate host via CrowdStrike requires a Falcon Insight (EDR) licence; Falcon Prevent alone is not enough." This is an illustration; verify it before using it.

**Team notes:**

- Licensing statements are **easy to hallucinate**. Every licensing fact needs a source link, e.g. the integration README "Prerequisites" section, or a vendor pricing or feature page.
- If there is no evidence, the agent should say **"not documented"** rather than guess.
- Expect partial coverage. Many integrations don't document licensing, so this is likely our weakest data area. Being honest and cited beats wide but unsupported coverage.
- Licensing feeds the prioritisation score (licence accessibility).

---

## 9. Good to have: Traceability and observability

**The PDF says:** log every **indexing run** and **agent run**:

- data sources read
- LLM calls, prompts, tokens, latency and cost
- the **retrieval steps** behind each answer

Show it in a **simple view**, so anyone can see why the agent answered the way it did and what each run cost.

**Team notes:**

- This is "good to have" and not a pillar, but it directly supports scored items:
  - the eval report needs token counts
  - Engineering scores low token usage
  - it makes the demo convincing
- Implementation options: a simple runs table with a detail page, or tools like Langfuse, LangSmith, Arize Phoenix or OpenTelemetry.
- A trace per question like this is very effective in a demo: *"tool call 1: SQL query, 4 rows from these files; LLM call: 1,200 tokens, $0.002"*.

---

## 10. Sample inputs (data sources)

**The PDF says:** cover at least 4 platforms (e.g. Elastic, Microsoft Sentinel, Netskope Cloud Exchange plugins, Splunk).

| Platform | Data source | Main category (team notes) | Likely public location (verify) |
|---|---|---|---|
| Microsoft Sentinel | Sentinel Solutions | SIEM (some SOAR via playbooks) | GitHub `Azure/Azure-Sentinel`, `Solutions/` |
| Elastic | Elastic integrations | SIEM + Observability | GitHub `elastic/integrations`, `packages/` |
| Splunk | Splunk add-ons and apps (Splunkbase) | SIEM + Observability | Splunkbase (login needed to download); many add-ons are on GitHub |
| Splunk SOAR | Splunk SOAR connectors | SOAR | GitHub org `splunk-soar-connectors` |
| Cortex XSOAR | XSOAR content packs | SOAR (some ingestion via fetch-incidents) | GitHub `demisto/content`, `Packs/` |
| Netskope Cloud Exchange | CE plugins | Threat intel sharing, log shipping, ticketing | GitHub `netskopeoss/ta_cloud_exchange_plugins` |
| Datadog | Datadog integrations | Observability | GitHub `DataDog/integrations-core`, `integrations-extras` |

**Team notes: platform selection strategy**

- **Coverage (15%) checks the SIEM / SOAR / Observability mix.** Choose platforms that span all three. For example:
  - SIEM: Sentinel or Elastic
  - SOAR: XSOAR or Splunk SOAR
  - Observability: Datadog
  - plus one more platform

  Four SIEMs would lose coverage points.
- **Choose overlapping products.** Pick integrations for the **same products** across platforms (Okta, CrowdStrike, SentinelOne, Microsoft Defender, AWS and so on). The required questions are comparative ("Splunk vs Sentinel for Okta", "which SOAR platforms for SentinelOne"). 50 random, non-overlapping integrations can't answer them.
- Treat 50 integrations and 4 platforms as the floor. Going beyond them improves the Coverage score.

---

## 11. Deliverables

**The PDF says:**

### 11.1 Platform

- Ingests and extracts integrations from the data sources (**at least 4 platforms, at least 50 integrations**).
- Onboards new data sources **through config**.
- A **chat-based Q&A agent** that answers questions, including **chronology, prioritisation and licensing**, with **citations to source files**.

### 11.2 API: `POST /ask`

- Takes a query and returns the answer from the indexed data, with its citations.
- **Team notes:** graders will likely hit this endpoint with the hidden questions. Make it reliable and fast, with a stable response shape. Our proposed shape (the PDF doesn't specify one):

  ```json
  {
    "answer": "Three platforms implement CrowdStrike alert ingestion: ...",
    "citations": [
      { "title": "CrowdStrike Falcon (XSOAR)", "url": "https://github.com/...", "path": "Packs/.../CrowdStrikeFalcon.yml" }
    ]
  }
  ```

### 11.3 Eval report

**The PDF says:** extraction and answer accuracy, tokens used for indexing, and **how we measured them**.

**Team notes:**

| Metric | How to measure |
|---|---|
| Extraction accuracy | Hand-label a ground-truth set (e.g. 10 to 20 integrations with manually verified fields). Compare against pipeline output. Report precision and recall per field type (products, use cases, APIs, mappings, error handling, dates, licences). |
| Answer accuracy | A question set with expected answers, covering all question types above. Score answer correctness and citation correctness (manual, or LLM judge plus manual spot checks). |
| Indexing tokens | Total, per integration, per platform; how many tokens deterministic parsing saved; the cost of an incremental re-run. |
| Methodology | State the method, not only the numbers. |

### 11.4 Short demo plus a one-page architecture note

**Team notes:**

- **Demo flow:**
  1. Run ingestion.
  2. Ask the hard questions: counts, comparisons, negation, gaps, chronology, licensing.
  3. Add a new source via config.
  4. Show the incremental re-run.
  5. Show the traces.
- **Architecture note (one page):**
  - the ingestion / storage / agent separation
  - the storage choice and why
  - the extraction strategy (deterministic vs LLM)
  - entity resolution
  - the prioritisation formula
  - trade-offs

---

## 12. Evaluation criteria

| Weight | Area | What they check (from the PDF) | How we win it (team notes) |
|---|---|---|---|
| **30%** | Answer quality | Accuracy on **hidden** questions, correct citations | Don't overfit to the 7 sample questions. Hidden ones will have a similar shape (counts, comparisons, negations, gaps, chronology, licensing). Generalise through structured query tools. |
| **30%** | Extraction and indexing | Accuracy of extracted facts, **products counted correctly** | Deterministic parsing, strict LLM schemas, entity resolution, explicit negatives |
| **15%** | Coverage | Platforms, integrations, SIEM / SOAR / Observability coverage | More than the minimum; spread across all three categories |
| **15%** | Architecture | Clear separation of ingestion, storage and agent; sensible design choices; one-page note | Separate modules or services with clean interfaces; a justified storage choice |
| **10%** | Engineering and demo | Easy onboarding, low token usage, eval report, demo | Live config-only onboarding, token stats, caching |

**Bottom line:** 60% of the score is correctness. The questions that need counts, negation and cross-platform comparison are exactly where pure vector RAG fails and a structured knowledge store succeeds.

---

## 13. Glossary

| Term | Meaning |
|---|---|
| **SIEM** | Security Information and Event Management: collects and analyses logs to detect threats (Splunk, Sentinel, Elastic Security) |
| **SOAR** | Security Orchestration, Automation and Response: runs automated actions and playbooks (XSOAR, Splunk SOAR) |
| **Observability** | Monitoring metrics, logs and traces for system health (Datadog, Elastic Observability) |
| **Integration / connector / add-on / content pack / plugin** | Platform-specific names for a package that connects a source product to a platform |
| **Source product** | The external product being integrated (e.g. Okta) |
| **Target platform** | The platform the integration runs on (e.g. Splunk) |
| **Use case** | A capability the integration provides (e.g. ingest audit logs, isolate host) |
| **OCSF / ECS / CIM / ASIM** | Normalisation schemas: Open Cybersecurity Schema Framework / Elastic Common Schema / Splunk Common Information Model / Sentinel Advanced Security Information Model |
| **Multi-hop question** | A question that needs several linked lookups to answer |
| **Entity resolution** | Recognising that different names refer to the same product |
| **GTM** | Go-to-market: which use cases to build or sell first |
| **NFR** | Not For Resale: a partner licence for development, testing and demos |
| **Incremental processing** | Re-running ingestion processes only new or changed integrations |
