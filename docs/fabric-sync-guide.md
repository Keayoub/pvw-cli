# Purview Unified Catalog → Fabric OneLake Catalog Sync

> Microsoft Purview's data governance capabilities are converging into Microsoft Fabric.
> This guide covers `pvw fabric sync`, a repeatable, safe path for moving portable
> Unified Catalog (UC) metadata into the Fabric OneLake catalog.
>
> For an at-a-glance status board of everything that is/isn't portable today (and what to
> watch on the Fabric roadmap), see
> [Purview to Fabric OneLake Sync Overview](purview-to-fabric-onelake-sync.md).

> **WARNING: `pvw fabric sync` is experimental. Do not use sync operations in
> production.** Test only with non-production Purview and Fabric resources. The
> operational commands display this warning in table mode; JSON mode omits
> notices so stdout remains machine-readable. `capabilities` and `roadmap` are
> read-only status/roadmap lookups, not proof of production readiness.

## What this does (and does not) do

`pvw fabric sync` is a **one-way, metadata-only** sync from Purview UC into Fabric:

| Purview UC concept | Fabric target | Portable? |
|---|---|---|
| Data asset display name / description | Fabric item `displayName` / `description` | Yes |
| Governance domain | Fabric domain (+ workspace assignment) | Yes (by name) |
| Glossary term / data product / critical data element (CDE) | Namespaced Fabric tag (`purview:<type>:<name>`) | Partial — only the name survives as a tag |
| Term/CDE/data product hierarchy, relationships, custom attributes, lineage | *(no Fabric equivalent)* | No — reported for audit only |

Nothing is ever written back to Purview. Every command defaults to a **dry run**; only
`--apply` performs writes, and only to Fabric.

## Saved reviewed plans (recommended experimental workflow)

Save the assessment's executable operations to a **new** file, review that
artifact, then apply it without regenerating operations or reading Purview:

```powershell
pvw fabric sync assess --workspace-id <workspace-id> --plan-file .\plan.json
pvw fabric sync apply --plan-file .\plan.json --checkpoint-file .\run.json
# Only after approval, on non-production resources:
pvw fabric sync apply --plan-file .\plan.json --checkpoint-file .\run.json --apply
```

For offline exports, add `--snapshot-dir` and `--decisions-file` to the
assessment, together with an explicit `--workspace-id`. Saved-plan apply needs
neither the snapshot nor the decisions file. Alternatively, assessment accepts
`--all-workspaces`, which freezes only the workspaces currently visible through
catalog search; it does not discover a broader scope during apply.

The versioned artifact binds operations, dependencies, options, target
preconditions and tenant. Its checksum detects inconsistent content, **not
authorization**: review the artifact through your normal approval process.
Apply rejects assessment options, another tenant, incompatible checkpoints
and diverged preconditions. Use distinct paths for plans, checkpoints, reports
and reviewed inputs. Existing plans are never overwritten.

Dry-run performs reads but no mutations or checkpoint writes. Actual writes
record a durable intent first, then confirm the changed fields, tag associations,
or domain state by reading Fabric up to three times. Only confirmed observations
are recorded as applied. On resume, all unresolved intents are inspected before
new Fabric writes. A matching item field or association is recorded as
`reconciled` without replay; this establishes the observed state, **not who
caused it**. The checkpoint marks its attribution as `unproven`. A tag or domain
creation is reconciled only if its response identity was saved and the same
identity and name are read back; a name match alone is insufficient.
For a reconciled record, `applied_at` is the reconciliation observation time,
not proof of the time the original write occurred.

Nonmatching, unreadable or unattributable intents stay indeterminate and block
all new Fabric writes on resume, including independent operations. Other
independent operations may already have completed in the original run before
it stopped. Dry-run previews reconciliation without changing the checkpoint.
Older saved-plan records without readback evidence are checked on resume before
they can satisfy dependencies. Protect checkpoints against unauthorized edits:
their recorded response identities and reconciliation evidence are not signed.
Older versions may reject checkpoints containing the new creation-response
evidence rather than resuming them.

The Fabric transport does not automatically retry POST/PATCH or other
non-read methods after connection errors and does not follow their redirects.
A 401 authentication response still triggers one token refresh and retry.
Read requests retain transient-error retries and honor `Retry-After`.

Exit codes for saved-plan apply are `0` for success or
simulation, `1` for failure, `2` for conflict/usage error and `3` for an
indeterminate write outcome.

**Current limitations:** readback retries are bounded by attempt count, not by
an end-to-end deadline. Some ambiguous writes require manual investigation.
Existing records that
were confirmed on a previous run are not a current drift check. Saved-plan
checkpoints cannot be applied through the historical rollback command; rollback
preview remains available. Precondition reads and
writes are not atomic: use a single executor and an external pipeline lock.
Historical apply/run workflows remain available, but actual writes warn that
they recalculate the plan. A scheduler can use `run` with `plan_file` and
`checkpoint_file` instead. See the
[evolution plan](fabric-sync-evolution-plan.md) for the remaining verification
and reviewed-rollback work. This workflow remains **non-production only**.

### Inspect an uncertain run

```powershell
pvw fabric sync check --plan-file .\plan.json --checkpoint-file .\run.json
pvw fabric sync check --plan-file .\plan.json --checkpoint-file .\run.json --output json
```

`check` reads the saved plan, checkpoint and current Fabric state without
writing to any of them or querying Purview. The plan is required because the
checkpoint alone does not contain every reviewed target value. It reports
recorded operations, unresolved intents and unattempted operations. Current
observations may be `matches`, `different`, `candidate_found`, `not_observed`,
`binding_unresolved`, `not_checked` or `read_error`. An unresolved creation
found by name is only a candidate, even if it is the only one. A matching
value cannot prove which actor changed it. `check` never resolves an intent,
resumes a run or authorizes a replay. Observations can become stale as soon as
they are read; stop the executor and use the pipeline lock before investigation.
An actual `apply --plan-file ... --checkpoint-file ... --apply` can reconcile
eligible intents on resume; `check` remains read-only. Reconciliation evidence
alone does not authorize rollback of a change whose attribution is unproven.

Exit codes are `0` when checked records match and no intent is unresolved,
`1` on an error, `2` for recorded drift or an unresolved binding, and `3`
when any write intent remains unresolved. Read errors take precedence over
unresolved intents, which take precedence over drift.

## Offline HTML transition report

Generate a self-contained report from the existing JSON assessment. This step
does not connect to Purview or Fabric and does not require authentication:

```powershell
pvw fabric sync assess --workspace-id <workspace-id> --report-file .\assessment.json
pvw fabric sync report --input-file .\assessment.json --output-file .\transition.html
```

The report also accepts raw assessment JSON emitted by `assess --output json`,
JSON apply/rollback reports, and saved executable plans from `assess --plan-file`.
Saved-plan integrity is validated before rendering. Input and output paths must
be distinct. Existing HTML reports are replaced atomically after validation.

The HTML includes a summary, transition matrix, proposed before/after changes,
matches, recorded non-portable metadata, manual actions and any supplied execution
outcomes. It is searchable, printable and works offline, with light/dark themes.
No PV2FAB code or proprietary report template is included.

**Evidence limits:** counts describe only the supplied records, not a complete
tenant inventory. Missing collections, permission preflight, native Purview
transition eligibility and the provenance of post-write readback are not
established by the HTML report. An `applied` result is not a verified migration. An empty action list does not
certify production readiness. Review names, IDs and descriptions before sharing.

A synthetic demonstration is available without any tenant access:

```powershell
pvw fabric sync report --input-file .\samples\json\fabric_sync\assessment_report_demo.json --output-file .\transition-demo.html
```

The example is marked **DEMONSTRATION - SYNTHETIC DATA**. It is not a real scan
or migration result.

## Matching policy: how an asset is linked to a Fabric item

### Reviewed offline export to Fabric

Start with an offline migration readiness report from the
[portable UC export](commands/unified-catalog.md#portable-catalog-export-no-fabric-dependency):

```powershell
pvw fabric sync readiness --snapshot-dir .\purview-snapshot
pvw fabric sync readiness --snapshot-dir .\purview-snapshot --output json > .\readiness.json
```

The report validates snapshot checksums and counts and inventories all exported
assets, domains, glossary terms, data products and critical data elements
(CDEs). Run it again with `--decisions-file .\decisions.json` after review to
annotate the inventory with locally validated mappings. The command does not
authenticate, contact either tenant, change the snapshot, or produce a sync
plan. JSON includes a report schema version and the snapshot manifest hash.

| Outcome | What it means for migration planning |
|---|---|
| `native_candidate` | Item display name and description are candidates on an existing Fabric item. Evidence is either a source type hint or a locally reviewed mapping, not a verified target. Use `assess` to verify the target and check conflicts. |
| `lossy_tag` | An observed asset link and a usable name give a glossary term, data product or CDE a potential name-only tag. Definitions, hierarchy and governance behavior do not transfer. The suggested name is not a tag plan. |
| `retain_manual_redesign` | Keep or redesign domains and workspace assignment outside the reviewed path. Governance records without a usable tag or an observed asset link also need separate review. |
| `unknown` / `not_captured` | Insufficient evidence to classify a record, or the feature is not inventoried (for example lineage, data quality, policies, classifications and sensitivity labels). An unavailable count is `null`, not zero. |

Counts describe the export, not the tenant. Asset relationship entries show
observed IDs and flag unresolved references. An empty CDE link list in schema v1
does not establish that no links exist: the export does not independently
enumerate them. Use the outcome groups to prioritize review; this report does
not assign migration waves or discover native Fabric equivalents.

To let a customer select assets and approve description changes before sync,
run the read-only preparation command to discover existing Fabric items by
exact name. It writes a **new draft outside the export folder** with item IDs,
workspace names, Fabric types and reasons for each suggestion. Each asset has
a `reviewStatus` (`no_candidate`, `single_candidate`, or `multiple_candidates`);
each suggestion includes a `proposedMapping` object ready to copy. Suggestions
never pre-select an asset or approve a mapping:

```powershell
pvw fabric sync prepare --snapshot-dir .\purview-snapshot --output-file .\decisions.json
```

Review the draft with the customer. Copy **only verified** `proposedMapping`
objects into the top-level `mappings` array, add their Purview IDs to
`selectedAssetIds`, and supply optional `descriptions`. Exactly one explicit
mapping is required per selected asset, including
`expectedFabricType` (`Lakehouse`, `SemanticModel` or `Warehouse`). A UC asset
of type `General` does **not** prove which Fabric item type it represents:
confirm its identity and type manually. The prepared file is a convenience,
not an authorization. Then run:

```powershell
pvw uc validate-export --snapshot-dir .\purview-snapshot --decisions-file .\decisions.json
pvw fabric sync assess --snapshot-dir .\purview-snapshot --decisions-file .\decisions.json --report-file .\assessment.json
pvw fabric sync apply --snapshot-dir .\purview-snapshot --decisions-file .\decisions.json --checkpoint-file .\checkpoint.json
# Only after reviewing the assessment and dry-run, on non-production resources:
pvw fabric sync apply --snapshot-dir .\purview-snapshot --decisions-file .\decisions.json --checkpoint-file .\checkpoint.json --apply
```

This mode **does not call Purview** during assess/apply. It verifies export
checksums, integer schema versions and file counts, selected IDs,
relationships and mappings before reading Fabric, then
uses the existing planner with fresh Fabric state. It compares the approved
workspace/item IDs and the approved item type against the current catalog and
Get Item response and plans from that same verified response (not a second
unverified read);
unknown, missing or mismatched types block the entire reviewed apply before
any write. Missing mapping targets and conflicts must be resolved before
application. It does not infer mappings from
embedded IDs, update Fabric domains, or support `--sync-classifications`;
`--mapping-file` and `--purview-domain-id` cannot be combined with this mode.
It remains experimental and **must not be used in production**. An export can
be stale: re-export if Purview changes and review a new decisions file.

#### Plan migration waves offline

After reviewing `decisions.json`, run `plan-waves` without a manifest to see
the exact `snapshotSha256` and `decisionsSha256` to copy, and which assets have
reviewed mappings:

```powershell
pvw fabric sync plan-waves --snapshot-dir .\purview-snapshot --decisions-file .\decisions.json
```

In a new `waves.json`, list only reviewed Purview asset IDs. Array order is the
intended execution order; wave names are unique and case-sensitive, and an asset
can appear only once across the manifest. Assets can be left unassigned.

```json
{
  "schemaVersion": 1,
  "snapshotSha256": "<copy from plan-waves>",
  "decisionsSha256": "<copy from plan-waves>",
  "waves": [
    {"name": "pilot", "assetIds": ["<reviewed asset ID>"]},
    {"name": "rollout", "assetIds": ["<another reviewed asset ID>"]}
  ]
}
```

Validate the entire manifest with `--wave-file .\waves.json` before exporting a
wave. The JSON report lists the assignments and distinguishes unassigned assets
that are `reviewed_not_scheduled` from those that are `not_reviewed`. A new
snapshot manifest or any change to the decisions file (including formatting)
requires rechecking the wave assignments against the new digests.

```powershell
pvw fabric sync plan-waves --snapshot-dir .\purview-snapshot --decisions-file .\decisions.json --wave-file .\waves.json --wave pilot --output-file .\pilot.decisions.json
pvw uc validate-export --snapshot-dir .\purview-snapshot --decisions-file .\pilot.decisions.json
pvw fabric sync assess --snapshot-dir .\purview-snapshot --decisions-file .\pilot.decisions.json --report-file .\pilot.assessment.json
```

The export uses the existing decisions schema, keeping only the chosen wave's
selections, description edits, and explicit mappings. It must go outside the
snapshot directory and cannot replace an existing file. `plan-waves` makes no
tenant calls, verifies no live Fabric targets, and does not approve, run, or
enforce the order of waves. Use the existing assess/apply process with a
separate checkpoint for each wave.

**Future enhancement, not yet implemented:** a local mapping UI under `tools/`
could simplify reviewing candidates and editing the same decisions file. Build
it after tenant validation of this CLI workflow; it must reuse the CLI validation
and safety gates rather than approve matches or apply changes on its own.

A Purview asset is only ever written to if it resolves to **exactly one** Fabric item, via
(in priority order):

1. **Embedded Fabric reference** — a `fabricRef`-shaped hint already present in the asset's
   `source`/`typeProperties` (e.g. populated by a prior integration).
2. **Explicit mapping file** (`--mapping-file`) — see
   [`samples/json/fabric_sync/mapping_file.json`](../samples/json/fabric_sync/mapping_file.json).

Anything else is reported `unmatched` with **non-authoritative name suggestions only** —
name similarity alone never authorizes a write. Resolve genuine matches by adding an entry
to the mapping file, or leave the asset unmatched and migrate it manually.

## Conflict and overflow policies

- **Item metadata**: filling a *blank* Fabric field from Purview data is never a conflict.
  Overwriting an *already-populated*, differing value requires `--overwrite`.
- **Descriptions** over Fabric's 256-character limit are a validation error unless you pass
  `--truncate-descriptions` (which truncates to exactly 256 characters).
- **Governance tags**: Fabric allows at most 10 tags per item. If applying every new
  governance tag would exceed that limit, **none** of the new tags are applied (all-or-nothing)
  and the item is reported `tag_overflow` for manual pruning. Pre-existing tags are always
  preserved.
- **Domain workspace assignment**: a workspace already assigned to a *different* Fabric
  domain is always reported as a conflict and never reassigned automatically — this is
  independent of `--overwrite`, which only governs item metadata.

## Syncing classifications & labels onto existing Fabric items

For assets that already exist as Fabric items (created directly in Fabric, or by an earlier
run of this tool), you can optionally sync a Purview asset's **classifications** and
**labels** onto the matched Fabric item as tags, in addition to the glossary-term/data-
product/CDE tags described above. This is opt-in via `--sync-classifications` on
`assess`/`apply`/`run`.

- Classification names (e.g. `MICROSOFT.PERSONAL.EMAIL`) and free-text labels are each
  namespaced as Fabric tags: `purview:classification:<name>` and `purview:label:<name>`
  (same 40-character-truncated, additive-only pipeline as governance-object tags — see
  above).
- **Source**: classifications/labels are read from the classic Atlas **Entity API**
  (`entityReadUniqueAttribute`), not the Unified Catalog Data Asset API — the UC wrapper does
  not expose this data at all, even with `includeExtendedProperties=true` (live-verified).
  This means the sync only works for assets that have a resolvable Data Map entity: the
  asset's `source.qualifiedName` must be present, and its UC `type` must have a known
  Atlas-`typeName` mapping (currently: `ADLSGen2Path`, `AzureSqlTable`). Assets that don't
  meet both conditions are silently skipped (reported as having no classifications/labels)
  rather than failing the run.
- **Sensitivity labels (MIP) are not synced.** Purview exposes no confirmed per-asset read
  API for a data asset's actual sensitivity label — only tenant-wide aggregate reporting
  endpoints exist. See [`fabric-sync-feature-parity.md`](fabric-sync-feature-parity.md)
  for what's implemented today versus tracked as a future item once a Fabric/Purview API
  makes this possible.

```powershell
pvw fabric sync assess --sync-classifications --mapping-file .\mapping_file.json
```

## Commands

### `pvw fabric sync assess`

Always read-only. Fetches Purview UC state and the current Fabric catalog, computes the
full plan, and reports it — nothing is written.

```powershell
pvw fabric sync assess `
  --purview-domain-id b1c9e6b0-0000-0000-0000-000000000001 `
  --workspace-id 9d6a6f2f-2e2b-4f8b-9b3b-000000000010 `
  --mapping-file .\mapping_file.json `
  --report-file .\reports\assessment.json `
  --csv-report-file .\reports\assessment.csv
```

Exits non-zero if the plan contains any conflicts, validation errors, tag overflow, a
workspace-domain assignment conflict, or an unresolvable mapping-file entry, so it can gate
a pipeline before anyone runs `apply --apply`.

### `pvw fabric sync apply`

Same assessment, then applies (or dry-runs) the resulting operations against Fabric in
dependency order: domains → workspace assignment → tag definitions → tag application →
item metadata.

```powershell
# Dry run (default) — shows exactly what would change, writes nothing.
pvw fabric sync apply --mapping-file .\mapping_file.json --checkpoint-file .\checkpoints\run1.json

# Apply for real.
pvw fabric sync apply --mapping-file .\mapping_file.json --checkpoint-file .\checkpoints\run1.json --apply
```

Every successful write is checkpointed immediately to `--checkpoint-file`. Re-running
`apply --apply` against the same checkpoint file is **idempotent**: operations whose desired
state hasn't changed are skipped, and only genuinely new/changed operations are (re)applied.
Independent operation failures don't stop the run — the command reports every failure and
exits non-zero if any occurred.

For reviewed snapshots, immediately before each item metadata PATCH, apply reads the
item again and confirms its identity, approved type, and the previous values of only
the fields being changed (`displayName` and/or `description`). Drift, a failed read,
or a missing or invalid field blocks that PATCH even with `--overwrite`. This
compares against the plan built by the current apply invocation, not a report from
an earlier `assess`. Reassess and review any drift before retrying.

### `pvw fabric sync run --config <file>`

A config-file-driven equivalent of `apply`, intended for schedulers/pipelines where passing a
long option list isn't convenient. See
[`samples/json/fabric_sync/run_config.json`](../samples/json/fabric_sync/run_config.json)
for the full set of keys (they mirror `apply`'s option names).

```powershell
pvw fabric sync run --config .\run_config.json
```

### `pvw fabric sync rollback`

Derives item metadata restores, tag removals, and workspace-domain unassignments
from the checkpoint file without re-running matching or planning. With `--apply`,
an item metadata restore replaces only fields that still match the checkpoint's
recorded applied values. A later edit or an unverifiable field blocks the whole
PATCH for that item, not unrelated rollback operations. Legacy checkpoints can
still verify item/workspace identity and field values, but do not record the approved
type. Preview performs no drift checks.

```powershell
# Preview (default) — shows what would be reverted, writes nothing.
pvw fabric sync rollback --checkpoint-file .\checkpoints\run1.json

# Actually restore.
pvw fabric sync rollback --checkpoint-file .\checkpoints\run1.json --apply
```

**Fabric domains and tag definitions created by a run are never deleted by rollback** —
only item metadata, tag *application*, and workspace-domain *assignment* are reversed.

These checks are not atomic: Fabric can still change between Get Item and PATCH,
and an intervening edit that ends at the expected value cannot be detected. They
do not guard tag creation, assignment or removal, domain operations, or live-source
apply. Those operations and other items can succeed even when a metadata PATCH is
blocked; inspect the report and checkpoint after partial failures.

## Required Fabric permissions

The identity running these commands needs, at minimum:

- **Fabric administrator** (tenant-level) — to list/read tenant tags, create tags, and
  list/create/update domains.
- **Contributor or higher** on every target workspace — to read and update items and to
  accept domain assignment.

Authentication uses the same Azure identity chain as the rest of `pvw` (`DefaultAzureCredential`,
falling back to the Azure CLI's cached login), scoped to the Fabric API audience.

## Scheduling and unattended runs

`pvw fabric sync run --config <file>` is the intended entry point for scheduled jobs
(cron, Azure DevOps/GitHub Actions pipelines, Fabric/ADF pipelines invoking a shell step,
etc.). Keep `--checkpoint-file` on durable storage shared across runs so repeated
invocations remain idempotent, and treat a non-zero exit code as a signal to alert/stop the
pipeline rather than silently retry (conflicts and validation errors require a human to
resolve the mapping file or adjust `--overwrite`/`--truncate-descriptions`).

## Command reference

| Command | Writes to Fabric? | Default | Key options |
|---|---|---|---|
| `pvw fabric sync capabilities` | Never (no client I/O at all) | — | `--status`, `--output` |
| `pvw fabric sync roadmap` | Never (reads public Fabric GPS API) | — | `--status planned\|shipped`, `--output table\|json` |
| `pvw fabric sync readiness` | Never (offline) | — | `--snapshot-dir`, `--decisions-file`, `--output` |
| `pvw fabric sync plan-waves` | Never (offline) | — | `--snapshot-dir`, `--decisions-file`, `--wave-file`, `--wave`, `--output-file` |
| `pvw fabric sync prepare` | Never (reads Fabric catalog) | — | `--snapshot-dir`, `--output-file`, `--workspace-id` |
| `pvw fabric sync report` | Never (local files only) | HTML report | `--input-file`, `--output-file` |
| `pvw fabric sync assess` | Never | — | `--purview-domain-id`, `--workspace-id`, `--mapping-file` or `--snapshot-dir` + `--decisions-file`, `--overwrite`, `--truncate-descriptions`, `--sync-classifications` (live source only), `--report-file`, `--csv-report-file`, `--output` |
| `pvw fabric sync apply` | Only with `--apply` | Dry run | All of the above, plus `--checkpoint-file` (required), `--apply` |
| `pvw fabric sync run --config <file>` | Only if `"apply": true` in the config | Dry run | `--config` (JSON file with the same keys as `apply`) |
| `pvw fabric sync rollback` | Only with `--apply` | Preview | `--checkpoint-file` (required), `--apply`, `--report-file`, `--output` |

`pvw fabric sync capabilities` prints the same feature-status board as
[Purview to Fabric OneLake Sync Overview](purview-to-fabric-onelake-sync.md), live from the
CLI's own capability data — useful for scripting a quick "what's supported today" check
without reading docs.

`pvw fabric sync roadmap` retrieves the current Fabric GPS governance roadmap in
read-only mode; see the [dated snapshot and caveats](purview-to-fabric-onelake-sync.md#fabric-gps-snapshot-2026-09-25).
Roadmap `Shipped` does not mean the sync capability is implemented or tenant-verified.

## Verification status

The Fabric-side API shapes this tool relies on (catalog search, domains, item read/update, tag
list/apply/unapply, item create with `source.type`) were confirmed against a live Fabric
tenant, which surfaced and fixed two real discrepancies from the initial implementation:

- `GET /v1/admin/domains` returns `{"domains": [...]}`, not a `value`-keyed envelope.
- `POST /v1/catalog/search` entries nest their workspace under `hierarchy.workspace.{id,displayName}`,
  not flat `workspaceId`/`workspaceDisplayName` fields.

The Purview side has been partially verified against a live tenant. A read-only
validation on 2026-09-30 exported a valid schema-v1 snapshot containing one domain,
one term, and zero assets/data products/CDEs. Direct `data-asset list` returned
`{"value": [], "count": 0}`, confirming that zero assets came from the selected
profile rather than export filtering:

- `pvw uc domain list` matches the field names already assumed (`id`/`name`/`description`/
  `type`/`status`/`managedAttributes`).
- The classic Atlas Entity API's `classifications` (`[{"typeName", ...}]`) and `labels`
  (`["..."]`) fields were confirmed live and are the source for `--sync-classifications`.
- The Unified Catalog Data Asset API (`list_data_assets`/`get_data_asset`) was confirmed to
  **not** expose classifications, labels, tags, or a sensitivity label, even with
  `includeExtendedProperties=true`.
- Purview's Unified Catalog data asset/domain/term/data-product/CDE field names beyond
  the observed empty/list responses are still unverified against a populated live tenant.
  If your responses differ from what's assumed in `purviewcli/sync/service.py`, the
  normalization functions there are the place to adjust.
- The same 2026-09-30 run normalized 312 live Fabric catalog items, including 25
  Lakehouses, 37 Semantic Models, and 11 Warehouses. `sync prepare` completed without
  writes; its empty decisions draft was correctly rejected because no Purview asset was
  selected or mapped. This validates connectivity and safeguards, not an end-to-end asset
  sync.

See [`fabric-sync-feature-parity.md`](fabric-sync-feature-parity.md) for the full
feature-by-feature implementation status, including what's tracked as future work pending
Fabric/Purview API availability (e.g. sensitivity-label sync).
