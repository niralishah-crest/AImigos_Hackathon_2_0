# Add products and sources from the Sources page

Date: 2026-12-27. Branch: `source-onboarding-ui`, from `all-stages-ui`. Status: approved 2026-12-27.

## Intent

Onboarding means hand-editing `config/sources.yaml` and `config/products.yaml`, and knowing each platform's own folder or repository name for a product. Users should be able to do it from the UI. Requested by the project owner: an easier way to onboard sources, and an option to add target products.

"Target product" is read as a security product to cover across platforms (Zscaler, Okta). This reading was stated to the owner, who did not correct it.

## Goals

1. Add a target product by typing its name: the app finds it on each indexed platform, the user ticks matches, and it is indexed.
2. Add a source by pasting a GitHub repository URL, with a preview before anything is saved.
3. Adding a product re-processes only what it affects.
4. Onboarding remains configuration, with no code changes per source (requirement R9).

Non-goals: new parsers; editing or removing entries in the UI; sources outside github.com; private repositories; login and roles; running LLM gap-fill automatically.

This fails if a user has to know a folder name, if the app silently misses a platform, or if it saves something that cannot be indexed.

## Approaches considered

| Approach | Trade-off |
|---|---|
| **A. Form on the Sources page (chosen by the owner)** | Easiest for users and best to demo; most work |
| B. Guided CLI command | Quicker to build; needs a terminal |
| C. CSV upload | Good for bulk; users still need the folder names |

## User experience

The "Add a source" panel, which shows a YAML snippet and parser names that do not exist, is replaced by:

```
Add   [ Target product ] [ Source ]

Product name  [ Zscaler Private Access ]
Vendor        [ Zscaler                ]  optional
Other names   [ zpa                    ]  optional
                                       [ Find ]
  [ ] Microsoft Sentinel   Zscaler Private Access (ZPA)
                           now counted under Zscaler Internet Access; tick to move
  [x] Cortex XSOAR         ZscalerZPA
  [ ] Cortex XSOAR         Zscaler        vendor match only
  [x] Elastic              zscaler_zpa
  [ ] Elastic              zscaler_zia    vendor match only
  [x] Datadog              zscaler_private_access
  [x] Splunk               search "zscaler private access": <n> add-ons
  Netskope CE          no match
  Splunk SOAR          couldn't check: rate limit. Retry
                              [ Add and index ]
```

- Every platform appears with one of: matches, already indexed, no match, or couldn't check. A failed lookup is never shown as "no match".
- Name and alias matches start ticked. Weaker matches (vendor name only) and integrations now counted under another product are shown unticked, with the reason.
- **A tick means the integration is linked to this product**, whatever the automatic name matching would have chosen.
- Splunkbase has one tick per search term, with the add-ons it finds listed below, because that source is configured by search term.
- Already-indexed integrations that the new names would move are listed too. Those with no known product start ticked. Nothing moves without a tick: unticked ones are pinned to their current product. (Changed while planning: the approved text moved them silently.)
- If the name or an alias already belongs to a product, the form says which one and offers to extend that product instead of creating a duplicate.

```
Repository URL [ https://github.com/DataDog/integrations-extras ]  [ Check ]
  Format     Datadog integration (detected)
  Platform   [ Datadog ]   Category [ Observability ]
  Branch     master        Folder   .
  Found      <n> integrations      [ filter ]  ( ) all  (•) selected
  Sample     <name>: <n> use cases, <n> endpoints
                              [ Add and index ]
```

- An unrecognised layout shows "This repository's format isn't supported yet" with the supported formats, and cannot be saved.
- If the repository is already a configured source, the form switches to adding integrations to that source, so nothing is indexed twice. If that source already indexes everything, it says so.
- After saving, the form shows run progress, then counts of new, changed and failed integrations. Failures are listed by name.

## Backend

### Endpoints

| Endpoint | Purpose |
|---|---|
| `GET /api/onboarding` | Whether onboarding is enabled, supported formats, configured products |
| `POST /api/products/preview` | Name and aliases in; per-platform matches and conflicts out. Saves nothing |
| `POST /api/products` | Save the product and ticked matches, start indexing, return `run_id` |
| `POST /api/sources/preview` | URL in; detected format, integrations and a parsed sample out. Saves nothing |
| `POST /api/sources` | Save the source, start indexing, return `run_id` |

Existing error body and one-run-at-a-time lock are reused. Saving while a run is active is refused before anything is written. Progress comes from the existing `/api/runs`; add the new/changed/failed counts and failure messages there if missing.

### Finding a product

| Source type | Where names come from |
|---|---|
| `git` | `git ls-tree` on the existing clone in `data/raw`. The first lookup clones without file contents if there is no clone |
| `git_multi` | GitHub organisation repository list, all pages, cached for a day |
| `splunkbase` | The existing Splunkbase search and match rule |

Do not use GitHub's folder-contents API: it stops at 1,000 names. XSOAR has 1,389 packs, and a test lookup missed `Zscaler`. The local clone listed it.

The search is looser than `ProductResolver`, which would miss `ZscalerZPA` for the alias `zpa`. It splits names at capitals, underscores and punctuation, then matches the product name and aliases as whole words, plus the long-compact-name rule. Vendor-only hits are returned as weak matches. A source with an empty `include` list indexes everything, so its matches show as already indexed.

### Recognising a source

Detection looks for each parser's marker files (for example `pack_metadata.json` for XSOAR). `manifest.json` is shared by Datadog and Netskope, so a format is accepted only after its real parser succeeds on a sample integration. If several formats succeed, the user chooses.

A Splunk SOAR app is a whole repository. One from `splunk-soar-connectors` is added to the existing `splunk_soar` source's `repos`; one from another owner is saved as a `git_multi` source holding that repository.

### Saving

The UI writes to a new file, `config/onboarded.yaml`; `load_config` merges it over the hand-written files. The existing files and their comments are untouched, no YAML-editing dependency is needed, and UI changes are easy to review or undo in git.

```yaml
products:          # new products, or extra aliases for an existing name
  - {name: Zscaler Private Access, vendor: Zscaler, aliases: [zpa]}
extend_sources:    # appended to include / repos / queries, by source type
  xsoar: [ZscalerZPA]
links:             # ticked integrations: source -> unit -> product
  xsoar: {ZscalerZPA: Zscaler Private Access}
sources: []        # full entries, same shape as sources.yaml
```

`links` takes priority over name matching, both when indexing and when relinking. It is needed because the longest alias wins: `zscaler` belongs to Zscaler Internet Access, so `ZscalerZPA` would otherwise count there. For Splunkbase, links are stored per add-on found under the ticked term.

The merged configuration is validated before an atomic file replace. The running API picks it up without a restart, including for the Q&A agent. An `include` extension never applies to a source whose list is empty, because that would narrow it from everything to one folder.

### Re-processing only what changed

Today every unit's fingerprint contains the whole product list, so one new alias re-parses everything in the sources being indexed. Instead:

- Remove products from the fingerprint; the use-case taxonomy stays in it.
- Store each unit's raw product names and vendor hint when it is parsed.
- After a product change, apply `links` and resolve those stored names again for all sources and update only the product links that differ. No fetching, parsing or LLM calls.
- Units indexed before this change have no stored names. For them, use the single raw name already kept in `integration_products`. This works on day one without a full re-index; an alias matching only one of a unit's other names takes effect after that unit is next processed.
- Index only the sources the user added to, then refresh priorities as today. Indexing a source also picks up integrations changed upstream since its last run, as it does now; the result separates new from changed.

**One-time cost:** the fingerprint change makes each source re-process fully the first time it is next indexed. This uses no LLM calls. In a database with LLM-filled facts, they are removed and `atlas fill-gaps` must be run again, possibly at some LLM cost. The database in the main checkout has none (checked 2026-12-27).

### Safety

- Disabled when `ATLAS_DISABLE_INDEXING` is set, as on the hosted demo. The API has no login, so onboarding is for local or trusted internal use. The UI explains this instead of showing a form that fails.
- Only `https://github.com/<owner>/<repo>` URLs are accepted. Owner, repository, branch and folder values are validated before reaching `git`, and none may start with `-` or contain `..`.
- Fetched repository content is parsed, never executed.
- Previews have time limits and clean up temporary clones.

## Frontend

Change `Frontend/` only. `hackathone-2/` is an older copy and is left alone. Mock mode supports both forms. The committed `Frontend/dist` is rebuilt.

## Testing

Offline tests with temporary git repositories and fake HTTP responses:

- matching, aliases, conflicts, and a listing of more than 1,000 folders
- a failed lookup reported as "couldn't check"
- format detection for every git parser, and rejection of an unknown layout
- config merge, empty `include` protection, and nothing written on failure
- a product change relinks the right units and re-parses none, including units with no stored names
- a ticked integration stays linked to its product after indexing, using the Zscaler case above
- a repository already configured is extended, not duplicated
- disabled mode, active-run conflict, and hostile URLs

Then a manual run on a copy of the database: add a product and `DataDog/integrations-extras`, and check that the agent can answer about both.

## Left to the builder

Module layout, component structure, exact response fields, cache location, wording and styling within the existing design. Update the README's "Adding data" section and the API contract documents.
