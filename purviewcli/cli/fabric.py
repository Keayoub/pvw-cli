# SPDX-License-Identifier: Apache-2.0
"""``pvw fabric`` command group: Purview Unified Catalog -> Fabric OneLake catalog sync.

Commands:
  - ``pvw fabric sync capabilities``: prints the current feature-status board (no I/O).
  - ``pvw fabric sync roadmap``: reads governance roadmap announcements from Fabric GPS.
  - ``pvw fabric sync readiness``: inventories a portable snapshot offline.
  - ``pvw fabric sync plan-waves``: validates offline wave assignments and scopes decisions.
  - ``pvw fabric sync prepare``: proposes existing Fabric item matches for review.
  - ``pvw fabric sync assess``  : always read-only; produces a plan/report.
  - ``pvw fabric sync apply``    : dry-run by default; pass --apply to write.
  - ``pvw fabric sync check``    : read-only inspection of a saved plan and checkpoint.
  - ``pvw fabric sync run``     : config-file-driven equivalent of ``apply``, for schedulers.
  - ``pvw fabric sync rollback``: preview by default; pass --apply to restore.

All writes are metadata-only (Fabric item display name/description, tenant tags, domain
assignment) and one-way (Purview -> Fabric); nothing is ever written back to Purview.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import List, Optional, Tuple

import click

from .console_utils import get_console

console = get_console()
#: Status/progress notices (e.g. "report written to <path>") must never go to
#: stdout: with ``--output json`` that stream is meant to be a single valid
#: JSON document for scripting/piping, and any interleaved text would break it.
_stderr_console = get_console()
_stderr_console.file = sys.stderr


def _get_clients(ctx):
    from purviewcli.client._entity import Entity
    from purviewcli.client._unified_catalog import UnifiedCatalogClient
    from purviewcli.client.client_cache import get_cached_client
    from purviewcli.client.fabric_client import FabricClient

    profile = ctx.obj.get("profile", "default")
    uc_client = get_cached_client(UnifiedCatalogClient, profile=profile)
    fabric_client = get_cached_client(FabricClient, profile=profile)
    entity_client = get_cached_client(Entity, profile=profile)
    return uc_client, fabric_client, entity_client


def _get_fabric_client(ctx):
    from purviewcli.client.client_cache import get_cached_client
    from purviewcli.client.fabric_client import FabricClient

    return get_cached_client(FabricClient, profile=(ctx.obj or {}).get("profile", "default"))


def _check_artifact_paths(
    plan_file,
    checkpoint_file=None,
    report_file=None,
    csv_report_file=None,
    mapping_file=None,
    snapshot_dir=None,
    decisions_file=None,
):
    """Do not overwrite the immutable plan, checkpoint, or reviewed inputs via reports."""
    from pathlib import Path

    paths = [
        p
        for p in (
            plan_file,
            checkpoint_file,
            report_file,
            csv_report_file,
            mapping_file,
            decisions_file,
        )
        if p
    ]
    resolved = [Path(p).resolve() for p in paths]
    if len(set(resolved)) != len(resolved):
        raise click.UsageError("Plan, checkpoint, reports and input files must use distinct paths")
    for index, path in enumerate(resolved):
        if path.exists() and any(
            other.exists() and path.samefile(other) for other in resolved[:index]
        ):
            raise click.UsageError(
                "Plan, checkpoint, reports and input files cannot alias the same file"
            )
    if snapshot_dir:
        root = Path(snapshot_dir).resolve()
        for path in resolved[
            : sum(bool(p) for p in (plan_file, checkpoint_file, report_file, csv_report_file))
        ]:
            if path == root or root in path.parents:
                raise click.UsageError(
                    "Output files cannot be inside the reviewed snapshot directory"
                )


def _shared_assessment_options(func):
    """Attach the option stack shared by ``assess`` and ``sync``."""
    decorators = [
        click.option(
            "--purview-domain-id",
            "purview_domain_ids",
            multiple=True,
            help="Restrict to these Purview domain IDs (repeatable). Default: all domains.",
        ),
        click.option(
            "--workspace-id",
            "workspace_ids",
            multiple=True,
            help="Restrict to these Fabric workspace IDs (repeatable). Default: all workspaces.",
        ),
        click.option(
            "--mapping-file",
            type=click.Path(exists=True, dir_okay=False),
            default=None,
            help="JSON file of explicit Purview-asset-id -> Fabric workspace/item bindings.",
        ),
        click.option(
            "--snapshot-dir",
            type=click.Path(exists=True, file_okay=False),
            default=None,
            help="Validated Purview UC export folder "
            "(requires --decisions-file; no live Purview reads).",
        ),
        click.option(
            "--decisions-file",
            type=click.Path(exists=True, dir_okay=False),
            default=None,
            help="Reviewed selections, descriptions and explicit mappings for --snapshot-dir.",
        ),
        click.option(
            "--overwrite",
            is_flag=True,
            default=False,
            help="Allow overwriting already-populated Fabric display name/description values.",
        ),
        click.option(
            "--truncate-descriptions",
            is_flag=True,
            default=False,
            help="Truncate descriptions over Fabric's 256-character limit "
            "instead of flagging a validation error.",
        ),
        click.option(
            "--sync-classifications",
            is_flag=True,
            default=False,
            help="Also sync Purview classifications/labels onto Fabric items as tags "
            "(opt-in: requires Data Map linkage; see docs/fabric-sync-feature-parity.md).",
        ),
        click.option(
            "--report-file",
            type=click.Path(dir_okay=False),
            default=None,
            help="Write the full JSON assessment/apply report to this path.",
        ),
        click.option(
            "--csv-report-file",
            type=click.Path(dir_okay=False),
            default=None,
            help="Write a flattened CSV audit report to this path.",
        ),
        click.option(
            "--output",
            default="table",
            type=click.Choice(["table", "json"]),
            help="Console summary format.",
        ),
    ]
    for decorator in reversed(decorators):
        func = decorator(func)
    return func


def _run_assessment(
    ctx,
    purview_domain_ids: Tuple[str, ...],
    workspace_ids: Tuple[str, ...],
    mapping_file: Optional[str],
    snapshot_dir: Optional[str],
    decisions_file: Optional[str],
    overwrite: bool,
    truncate_descriptions: bool,
    sync_classifications: bool = False,
    run_id: Optional[str] = None,
    executable_plan: bool = False,
):
    """Fetch Purview + Fabric state and build a SyncPlan. Shared by assess/apply/run.

    ``run_id`` should be supplied by callers that persist a checkpoint (e.g.
    ``apply``) so repeated invocations against the same checkpoint file reuse
    its run id rather than generating a new one each time -- required for
    :meth:`~purviewcli.sync.state.CheckpointStore.load_or_create`'s
    resume/idempotency guard. ``assess`` (which never checkpoints) leaves it
    unset and always gets a fresh run id.

    Returns the plan, Fabric client, and approved target types (snapshot mode only).
    """
    from purviewcli.sync.service import (
        build_sync_plan,
        fetch_fabric_catalog,
        fetch_fabric_domains_and_workspace_assignments,
        fetch_purview_state,
        load_mapping_file,
        normalize_fabric_item_state,
    )
    from purviewcli.sync.state import new_run_id

    if bool(snapshot_dir) != bool(decisions_file):
        raise click.UsageError("--snapshot-dir and --decisions-file must be supplied together")
    if snapshot_dir and (mapping_file or purview_domain_ids):
        raise click.UsageError("Snapshot mode cannot combine --mapping-file or --purview-domain-id")
    if snapshot_dir and sync_classifications:
        raise click.UsageError("--sync-classifications is not supported for snapshot imports")
    if snapshot_dir:
        from purviewcli.export.decisions import load_reviewed_snapshot

        try:
            purview_state, mapping = load_reviewed_snapshot(
                Path(snapshot_dir), Path(decisions_file)
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise click.ClickException(str(exc)) from exc
        # Snapshot classifications/labels are already captured at export time.
        from purviewcli.client.client_cache import get_cached_client
        from purviewcli.client.fabric_client import FabricClient

        fabric_client = get_cached_client(
            FabricClient, profile=(ctx.obj or {}).get("profile", "default")
        )
    else:
        uc_client, fabric_client, entity_client = _get_clients(ctx)
        mapping = load_mapping_file(mapping_file)
        purview_state = fetch_purview_state(
            uc_client,
            domain_ids=list(purview_domain_ids),
            entity_client=entity_client,
            sync_classifications=sync_classifications,
        )
    if executable_plan:
        tenant_id = fabric_client.get_tenant_id()
        if hasattr(fabric_client, "bind_tenant"):
            fabric_client.bind_tenant(tenant_id)
    catalog_entries = fetch_fabric_catalog(fabric_client, workspace_ids=list(workspace_ids))
    verified_item_states = None
    expected_item_types = None
    if snapshot_dir:
        from purviewcli.export.decisions import FABRIC_ITEM_TYPES

        entries_by_key = {(entry.workspace_id, entry.id): entry for entry in catalog_entries}
        verified_item_states = {}
        expected_item_types = {}
        for binding in mapping.entries:
            entry = entries_by_key.get((binding.workspace_id, binding.item_id))
            if entry is None:
                raise click.ClickException(
                    f"Mapped Fabric item {binding.workspace_id}/{binding.item_id} "
                    "is not present in the current catalog scope"
                )
            if entry.type != binding.expected_fabric_type or entry.type not in FABRIC_ITEM_TYPES:
                raise click.ClickException(
                    f"Fabric type mismatch for {binding.purview_asset_id}: "
                    f"approved {binding.expected_fabric_type}, catalog reports {entry.type}"
                )
            current_item = fabric_client.get_item(binding.workspace_id, binding.item_id)
            if (
                not isinstance(current_item, dict)
                or current_item.get("id") != binding.item_id
                or current_item.get("workspaceId") != binding.workspace_id
                or current_item.get("type") != binding.expected_fabric_type
            ):
                raise click.ClickException(
                    f"Fabric identity or type mismatch for {binding.purview_asset_id}: "
                    f"Get Item did not confirm {binding.workspace_id}/{binding.item_id} "
                    f"as {binding.expected_fabric_type}"
                )
            verified_item_states[(binding.workspace_id, binding.item_id)] = (
                normalize_fabric_item_state(current_item, binding.workspace_id, binding.item_id)
            )
            expected_item_types[(binding.workspace_id, binding.item_id)] = binding.expected_fabric_type
    if snapshot_dir:
        fabric_domains, workspace_current_domain = [], {}
    else:
        fabric_domains, workspace_current_domain = fetch_fabric_domains_and_workspace_assignments(
            fabric_client
        )

    plan = build_sync_plan(
        run_id=run_id or new_run_id(),
        purview_assets=purview_state["assets"],
        purview_domains=purview_state["domains"],
        governance_objects=purview_state["governance_objects"],
        catalog_entries=catalog_entries,
        fabric_domains=fabric_domains,
        workspace_current_domain=workspace_current_domain,
        fabric_client=fabric_client,
        mapping=mapping,
        target_workspace_ids=list(workspace_ids),
        overwrite=overwrite,
        truncate_descriptions=truncate_descriptions,
        sync_classifications=sync_classifications,
        verified_item_states=verified_item_states,
    )
    if snapshot_dir:
        from purviewcli.sync.models import MatchOutcome

        unresolved = [
            match.purview_asset_id
            for match in plan.matches
            if match.outcome == MatchOutcome.TARGET_NOT_FOUND
        ]
        if unresolved:
            raise click.ClickException(
                "Selected asset mappings have no current Fabric item in the catalog scope: "
                f"{', '.join(unresolved)}"
            )
    return plan, fabric_client, expected_item_types


def _write_reports(
    plan,
    report_file: Optional[str],
    csv_report_file: Optional[str],
    sync_result=None,
    rollback_result=None,
):
    from purviewcli.sync.reporting import write_csv_report, write_json_report

    if report_file:
        write_json_report(
            plan, report_file, sync_result=sync_result, rollback_result=rollback_result
        )
        _stderr_console.print(f"[dim]JSON report written to {report_file}[/dim]")
    if csv_report_file:
        write_csv_report(plan, csv_report_file)
        _stderr_console.print(f"[dim]CSV report written to {csv_report_file}[/dim]")


def _render_plan_summary(plan, output: str) -> None:
    if output == "json":
        print(json.dumps(plan.to_dict(), indent=2, default=str))
        return

    from rich.table import Table

    match_counts: dict = {}
    for match in plan.matches:
        match_counts[match.outcome.value] = match_counts.get(match.outcome.value, 0) + 1
    item_counts: dict = {}
    for item_plan in plan.item_plans:
        item_counts[item_plan.decision.value] = item_counts.get(item_plan.decision.value, 0) + 1
    tag_counts: dict = {}
    for tag_plan in plan.tag_plans:
        tag_counts[tag_plan.decision.value] = tag_counts.get(tag_plan.decision.value, 0) + 1
    domain_counts: dict = {}
    for domain_plan in plan.domain_plans:
        domain_counts[domain_plan.action.value] = domain_counts.get(domain_plan.action.value, 0) + 1

    table = Table(title=f"Assessment summary (run {plan.run_id})")
    table.add_column("Category", style="cyan")
    table.add_column("Outcome", style="yellow")
    table.add_column("Count", style="magenta")
    for category, counts in (
        ("Asset match", match_counts),
        ("Item metadata", item_counts),
        ("Governance tags", tag_counts),
        ("Domain", domain_counts),
    ):
        for outcome, count in counts.items():
            table.add_row(category, outcome, str(count))
    console.print(table)


def _exit_nonzero_if_needed(plan, sync_result=None, fail_message=None) -> None:
    """Exit nonzero if the assessment/apply surfaced anything requiring attention."""
    from purviewcli.sync.models import DomainAction, ItemDecision, TagDecision

    has_conflicts = any(
        p.decision in (ItemDecision.CONFLICT, ItemDecision.VALIDATION_ERROR)
        for p in plan.item_plans
    )
    has_tag_overflow = any(t.decision == TagDecision.TAG_OVERFLOW for t in plan.tag_plans)
    has_workspace_conflicts = any(
        assignment.action == DomainAction.WORKSPACE_CONFLICT
        for domain_plan in plan.domain_plans
        for assignment in domain_plan.workspace_assignments
    )
    has_mapping_errors = bool(plan.mapping_errors)
    has_failures = sync_result is not None and sync_result.failed_count > 0
    if (
        has_conflicts
        or has_tag_overflow
        or has_workspace_conflicts
        or has_mapping_errors
        or has_failures
    ):
        if fail_message:
            raise click.ClickException(fail_message)
        sys.exit(1)


@click.group()
def fabric():
    """Purview Unified Catalog -> Fabric OneLake catalog sync commands."""
    pass


@fabric.group()
def sync():
    """Assess, apply, and roll back the Purview -> Fabric metadata sync.

    WARNING: Experimental. Do not use sync operations in production.
    """
    pass


@sync.command(name="report")
@click.option(
    "--input-file",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
    help="Existing assessment/report JSON or saved executable plan; no cloud reads.",
)
@click.option(
    "--output-file",
    required=True,
    type=click.Path(dir_okay=False),
    help="Self-contained HTML transition report.",
)
def sync_report(input_file, output_file):
    """Render a local governance transition report without connecting to either service."""
    from purviewcli.sync.transition_report import load_report_document, write_transition_report

    _check_artifact_paths(input_file, report_file=output_file)
    try:
        document = load_report_document(input_file)
        write_transition_report(document, output_file)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise click.ClickException(f"Cannot generate transition report: {exc}") from exc
    click.echo(f"HTML transition report written to {output_file}")


def _warn_experimental_sync(output: str) -> None:
    if output != "json":
        click.echo(
            "WARNING: Fabric sync is experimental. Do not use it in production.",
            err=True,
        )


@sync.command(name="check")
@click.option(
    "--plan-file",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
    help="Reviewed executable plan used for the run.",
)
@click.option(
    "--checkpoint-file",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
    help="Checkpoint bound to the reviewed plan.",
)
@click.option(
    "--output", default="table", type=click.Choice(["table", "json"]), help="Output format."
)
@click.pass_context
def sync_check(ctx, plan_file, checkpoint_file, output):
    """Inspect recorded and uncertain operations without modifying Fabric or checkpoint."""
    from purviewcli.client.fabric_client import FabricAuthenticationError
    from purviewcli.sync.reviewed_plan import ReviewedPlan, check_reviewed_plan
    from purviewcli.sync.state import CheckpointStore

    _warn_experimental_sync(output)
    _check_artifact_paths(plan_file, checkpoint_file)
    try:
        result = check_reviewed_plan(
            _get_fabric_client(ctx), ReviewedPlan.load(plan_file), CheckpointStore(checkpoint_file)
        )
    except (OSError, ValueError, KeyError, TypeError, FabricAuthenticationError) as exc:
        raise click.ClickException(f"Cannot check saved plan: {exc}") from exc
    if output == "json":
        click.echo(json.dumps(result, indent=2))
    else:
        click.echo("Read-only observations; unresolved writes remain unresolved.")
        for item in result["results"]:
            click.echo(
                f"- {item['operation_id']}: {item['checkpoint_state']}, {item['observation']}"
            )
            if item["checkpoint_state"] == "recorded":
                evidence = "verified" if item["post_write_verified"] else "not recorded"
                click.echo(f"  Historical post-write readback: {evidence}")
                if "attribution" in item:
                    click.echo(f"  Reconciliation attribution: {item['attribution']}")
            if item.get("error"):
                click.echo(f"  {item['error']}")
            if item["evidence"]:
                click.echo(f"  {json.dumps(item['evidence'], ensure_ascii=False)}")
        click.echo("Candidates found by name do not prove which actor created them.")
    if any(item["observation"] == "read_error" for item in result["results"]):
        ctx.exit(1)
    if any(item["checkpoint_state"] == "unresolved" for item in result["results"]):
        ctx.exit(3)
    if any(
        item["observation"] in ("different", "binding_unresolved") for item in result["results"]
    ):
        ctx.exit(2)


@sync.command(name="capabilities")
@click.option(
    "--output", default="table", type=click.Choice(["table", "json"]), help="Output format."
)
@click.option(
    "--status",
    "status_filter",
    default=None,
    type=click.Choice(["supported", "partial", "planned", "not_supported"]),
    help="Only show rows with this status.",
)
@click.pass_context
def sync_capabilities(ctx, output, status_filter):
    """Show what Purview UC -> Fabric sync supports today, and what's tracked as future work.

    This is the live, authoritative view of the feature-status table also described in
    docs/purview-to-fabric-onelake-sync.md -- it's rendered from the same data
    (purviewcli.sync.capabilities) so the CLI can never drift from what's actually
    implemented.
    """
    from purviewcli.sync.capabilities import get_capabilities

    capabilities = get_capabilities()
    if status_filter:
        capabilities = [c for c in capabilities if c.status.value == status_filter]

    if output == "json":
        print(json.dumps([c.to_dict() for c in capabilities], indent=2))
        return

    from rich.table import Table

    table = Table(title="Purview UC -> Fabric OneLake catalog sync: capability status")
    table.add_column("Status", style="bold")
    table.add_column("Purview capability", style="cyan")
    table.add_column("Fabric target", style="green")
    table.add_column("Flag", style="magenta")
    table.add_column("Notes", style="yellow", overflow="fold")
    for capability in capabilities:
        table.add_row(
            f"{capability.status.symbol} {capability.status.label}",
            capability.purview_capability,
            capability.fabric_target,
            capability.command_flag,
            capability.notes,
        )
    console.print(table)
    console.print(
        "\n[dim]See docs/purview-to-fabric-onelake-sync.md for the roadmap-aware summary "
        "and docs/fabric-sync-feature-parity.md for full implementation detail.[/dim]"
    )


@sync.command(name="roadmap")
@click.option(
    "--output", type=click.Choice(["table", "json"]), default="table", help="Output format."
)
@click.option(
    "--status",
    type=click.Choice(["planned", "shipped"], case_sensitive=False),
    help="Filter Fabric GPS release status.",
)
def sync_roadmap(output, status):
    """Read Fabric GPS governance roadmap announcements (not verified sync support)."""
    from purviewcli.sync.roadmap import RoadmapError, fetch_governance_roadmap

    try:
        result = fetch_governance_roadmap(status=status)
    except RoadmapError as exc:
        raise click.ClickException(str(exc)) from exc
    if output == "json":
        click.echo(json.dumps(result, indent=2))
        return

    from rich.table import Table

    table = Table(title="Fabric GPS: data governance roadmap")
    table.add_column("Modified")
    table.add_column("Feature", style="cyan")
    table.add_column("Product")
    table.add_column("Roadmap status", style="yellow")
    table.add_column("Target")
    for item in result["items"]:
        table.add_row(
            item["last_modified"] or "",
            item["feature_name"],
            item["product_name"],
            item["release_status"],
            item["release_date"] or "",
        )
    console.print(table)
    console.print(f"INFO Checked: {result['checked_at']}. {result['note']}")


@sync.command(name="readiness")
@click.option("--snapshot-dir", required=True, type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--decisions-file", type=click.Path(exists=True, dir_okay=False, path_type=Path), help="Optional reviewed decisions for this snapshot.")
@click.option("--output", type=click.Choice(["table", "json"]), default="table", help="Output format.")
def sync_readiness(snapshot_dir, decisions_file, output):
    """Inventory a portable UC export offline; does not verify Fabric targets."""
    from purviewcli.export.readiness import build_readiness_report

    try:
        report = build_readiness_report(snapshot_dir, decisions_file)
    except (OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    if output == "json":
        click.echo(json.dumps(report, indent=2))
        return

    from rich.table import Table

    table = Table(title="Migration readiness (snapshot only)")
    table.add_column("Inventory")
    table.add_column("Records", justify="right")
    table.add_column("Outcomes")
    for kind, summary in report["summary"].items():
        outcomes = ", ".join(
            f"{count} {outcome.replace('_', ' ')}"
            for outcome, count in sorted(summary["outcomes"].items())
        )
        table.add_row(kind.replace("_", " "), str(summary["snapshotCount"]), outcomes or "-")
    table.add_row(
        "Not captured", "unknown", ", ".join(kind.replace("_", " ") for kind in report["notCaptured"])
    )
    console.print(table)
    if decisions_file is not None:
        click.echo(f"Locally reviewed mappings: {report['reviewedMappingCount']} (not target verified).")
    for limitation in report["limitations"]:
        click.echo(limitation)


@sync.command(name="plan-waves")
@click.option("--snapshot-dir", required=True, type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--decisions-file", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path), help="Reviewed decisions for the exact snapshot.")
@click.option("--wave-file", type=click.Path(exists=True, dir_okay=False, path_type=Path), help="Reviewed wave manifest. Omit to inspect input digests and unassigned assets.")
@click.option("--wave", "wave_name", help="Name of the wave to export; requires --wave-file and --output-file.")
@click.option("--output-file", type=click.Path(dir_okay=False, path_type=Path), help="New wave decisions file outside the snapshot directory.")
def sync_plan_waves(snapshot_dir, decisions_file, wave_file, wave_name, output_file):
    """Report migration waves as JSON offline; optionally export one wave's decisions."""
    from purviewcli.export.waves import plan_waves

    try:
        report = plan_waves(snapshot_dir, decisions_file, wave_file, wave_name, output_file)
    except (OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(report, indent=2))


@sync.command(name="prepare")
@click.option("--snapshot-dir", required=True, type=click.Path(exists=True, file_okay=False))
@click.option("--output-file", required=True, type=click.Path(dir_okay=False))
@click.option(
    "--workspace-id",
    "workspace_ids",
    multiple=True,
    help="Restrict suggestions to these workspaces.",
)
@click.pass_context
def sync_prepare(ctx, snapshot_dir, output_file, workspace_ids):
    """Suggest existing Fabric items for customer review; never approve mappings."""
    from purviewcli.client.client_cache import get_cached_client
    from purviewcli.client.fabric_client import FabricClient
    from purviewcli.export.prepare import prepare_decisions
    from purviewcli.sync.service import fetch_fabric_catalog

    if Path(output_file).exists():
        raise click.ClickException(f"Draft destination already exists: {output_file}")
    try:
        client = get_cached_client(FabricClient, profile=(ctx.obj or {}).get("profile", "default"))
        entries = fetch_fabric_catalog(client, workspace_ids=list(workspace_ids))
        draft = prepare_decisions(Path(snapshot_dir), entries, Path(output_file))
    except (OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    console.print(
        f"INFO Draft saved to {output_file}: {len(draft['candidates'])} assets reviewed. "
        "No assets selected or mappings approved."
    )


@sync.command(name="assess")
@_shared_assessment_options
@click.option(
    "--plan-file",
    type=click.Path(dir_okay=False),
    default=None,
    help="Save a versioned executable plan to a NEW file for review.",
)
@click.option(
    "--all-workspaces",
    is_flag=True,
    help="Explicitly snapshot all currently catalog-visible workspaces into the executable plan.",
)
@click.pass_context
def sync_assess(
    ctx,
    purview_domain_ids,
    workspace_ids,
    mapping_file,
    snapshot_dir,
    decisions_file,
    overwrite,
    truncate_descriptions,
    sync_classifications,
    report_file,
    csv_report_file,
    output,
    plan_file,
    all_workspaces,
):
    """Read-only assessment: build and report a sync plan without writing anything."""
    _warn_experimental_sync(output)
    if all_workspaces and (not plan_file or workspace_ids):
        raise click.UsageError(
            "--all-workspaces requires --plan-file and cannot combine --workspace-id"
        )
    if plan_file:
        from purviewcli.sync.reviewed_plan import input_fingerprints
        from purviewcli.sync.service import fetch_fabric_catalog

        _check_artifact_paths(
            plan_file,
            report_file=report_file,
            csv_report_file=csv_report_file,
            mapping_file=mapping_file,
            snapshot_dir=snapshot_dir,
            decisions_file=decisions_file,
        )
        if Path(plan_file).exists():
            raise click.ClickException("Plan destination already exists; use a new path")
        if all_workspaces:
            workspace_ids = tuple(
                sorted({e.workspace_id for e in fetch_fabric_catalog(_get_fabric_client(ctx))})
            )
        if not workspace_ids:
            raise click.UsageError(
                "--plan-file requires --workspace-id or a nonempty --all-workspaces scope"
            )
        inputs = input_fingerprints(mapping_file, snapshot_dir, decisions_file)
    plan, _fabric_client, _expected_item_types = _run_assessment(
        ctx,
        purview_domain_ids,
        workspace_ids,
        mapping_file,
        snapshot_dir,
        decisions_file,
        overwrite,
        truncate_descriptions,
        sync_classifications=sync_classifications,
        executable_plan=bool(plan_file),
    )
    if plan_file:
        from purviewcli.sync.reviewed_plan import create_reviewed_plan

        _exit_nonzero_if_needed(
            plan,
            fail_message="Resolve assessment conflicts/errors before saving an executable plan",
        )
        try:
            if inputs != input_fingerprints(mapping_file, snapshot_dir, decisions_file):
                raise ValueError("Reviewed inputs changed during assessment")
            artifact = create_reviewed_plan(
                _fabric_client,
                plan,
                workspace_ids,
                all_workspaces,
                options={
                    "overwrite": overwrite,
                    "truncate_descriptions": truncate_descriptions,
                    "sync_classifications": sync_classifications,
                    "source_mode": "snapshot" if snapshot_dir else "live",
                    "purview_domain_ids": list(purview_domain_ids),
                },
                inputs=inputs,
            )
            artifact.save(plan_file)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(
            "INFO Executable plan saved. Review the artifact; "
            "SHA-256 integrity is not approval/authentication.",
            err=True,
        )
    _write_reports(plan, report_file, csv_report_file)
    _render_plan_summary(plan, output)
    _exit_nonzero_if_needed(plan)


@sync.command(name="apply")
@_shared_assessment_options
@click.option(
    "--plan-file",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Apply ONLY saved reviewed operations; never read Purview or regenerate.",
)
@click.option(
    "--checkpoint-file",
    type=click.Path(dir_okay=False),
    required=True,
    help="Path to this run's checkpoint file "
    "(created on first apply; required for resume/rollback).",
)
@click.option(
    "--apply",
    "apply_",
    is_flag=True,
    default=False,
    help="Actually write changes to Fabric. Without this flag, apply always dry-runs.",
)
@click.option(
    "--timeout-seconds",
    type=click.FloatRange(min=0.001),
    default=None,
    help="Global execution limit for Fabric writes and verification (no limit by default).",
)
@click.pass_context
def sync_apply(
    ctx,
    purview_domain_ids,
    workspace_ids,
    mapping_file,
    snapshot_dir,
    decisions_file,
    overwrite,
    truncate_descriptions,
    sync_classifications,
    report_file,
    csv_report_file,
    output,
    checkpoint_file,
    apply_,
    timeout_seconds,
    plan_file,
):
    """Assess, then apply (or dry-run) the resulting plan against Fabric."""
    from purviewcli.sync.service import sync_plan
    from purviewcli.sync.state import CheckpointStore

    _warn_experimental_sync(output)
    if plan_file:
        return _apply_saved_plan(
            ctx,
            plan_file,
            checkpoint_file,
            apply_,
            output,
            report_file,
            csv_report_file,
            timeout_seconds=timeout_seconds,
            purview_domain_ids=purview_domain_ids,
            workspace_ids=workspace_ids,
            mapping_file=mapping_file,
            snapshot_dir=snapshot_dir,
            decisions_file=decisions_file,
            overwrite=overwrite,
            truncate_descriptions=truncate_descriptions,
            sync_classifications=sync_classifications,
        )
    if apply_:
        click.echo(
            "WARNING: Legacy apply recalculates operations. Prefer assess/apply --plan-file; "
            "legacy run behavior is unchanged.",
            err=True,
        )
    store = CheckpointStore(checkpoint_file)
    # Reuse an existing checkpoint's run id so repeated syncs against the same
    # checkpoint file are idempotent (see CheckpointStore.load_or_create).
    existing_checkpoint = store.load()
    if existing_checkpoint is not None and existing_checkpoint.plan_binding is not None:
        raise click.ClickException(
            "Plan-bound checkpoint requires --plan-file; legacy replanning refused"
        )
    run_id = existing_checkpoint.run_id if existing_checkpoint is not None else None

    plan, fabric_client, expected_item_types = _run_assessment(
        ctx,
        purview_domain_ids,
        workspace_ids,
        mapping_file,
        snapshot_dir,
        decisions_file,
        overwrite,
        truncate_descriptions,
        sync_classifications=sync_classifications,
        run_id=run_id,
    )
    if snapshot_dir and apply_:
        _exit_nonzero_if_needed(
            plan,
            fail_message="Reviewed snapshot has conflicts or validation errors; "
            "run assess and resolve them before --apply",
        )
    sync_result = sync_plan(
        fabric_client,
        plan,
        store,
        plan.run_id,
        dry_run=not apply_,
        timeout_seconds=timeout_seconds,
        expected_item_types=expected_item_types,
    )

    _write_reports(plan, report_file, csv_report_file, sync_result=sync_result)
    if output == "json":
        # Emit exactly one JSON document combining the plan and the sync
        # result, so stdout stays parseable as a single value (matching
        # assess/capabilities) instead of two concatenated documents.
        print(
            json.dumps(
                {"plan": plan.to_dict(), "syncResult": sync_result.to_dict()}, indent=2, default=str
            )
        )
    else:
        _render_plan_summary(plan, output)
        mode = "DRY RUN (no changes written)" if not apply_ else "APPLIED"
        console.print(
            f"[bold]{mode}[/bold]: {sync_result.succeeded_count} succeeded, "
            f"{sync_result.failed_count} failed, run_id={sync_result.run_id}"
        )
        if sync_result.failed_count:
            for failure in sync_result.failures:
                console.print(f"[red]  - {failure.operation_id}: {failure.message}[/red]")
    _exit_nonzero_if_needed(plan, sync_result)


def _apply_saved_plan(
    ctx,
    plan_file,
    checkpoint_file,
    apply_,
    output,
    report_file,
    csv_report_file,
    timeout_seconds=None,
    **planning_options,
):
    from click.core import ParameterSource

    from purviewcli.client.fabric_client import FabricAuthenticationError
    from purviewcli.sync.models import OperationStatus, SyncPlan
    from purviewcli.sync.reviewed_plan import PlanConflict, ReviewedPlan, apply_reviewed_plan
    from purviewcli.sync.state import CheckpointStore, atomic_write

    for name, value in planning_options.items():
        if value or ctx.get_parameter_source(name) == ParameterSource.COMMANDLINE:
            raise click.UsageError(
                f"--plan-file cannot combine assessment option {name}; "
                "options are frozen in the plan"
            )
    _check_artifact_paths(plan_file, checkpoint_file, report_file, csv_report_file)
    if not apply_:
        click.echo("WARNING: Dry run; no Fabric changes or checkpoint writes.", err=True)
    try:
        artifact = ReviewedPlan.load(plan_file)
        # Deserialize only for legacy-compatible reporting, never to build operations.
        plan = SyncPlan.from_dict(artifact.to_dict()["assessment"])
        result = apply_reviewed_plan(
            _get_fabric_client(ctx),
            artifact,
            CheckpointStore(checkpoint_file),
            dry_run=not apply_,
            timeout_seconds=timeout_seconds,
        )
    except PlanConflict as exc:
        click.echo(f"FAILED: {exc}", err=True)
        ctx.exit(2)
    except (OSError, ValueError, KeyError, TypeError, FabricAuthenticationError) as exc:
        raise click.ClickException(str(exc)) from exc
    document = {
        "schema_version": 1,
        "plan_digest": artifact.to_dict()["digest"],
        "plan": plan.to_dict(),
        "syncResult": result.to_dict(),
    }
    if report_file:
        atomic_write(report_file, json.dumps(document, indent=2, sort_keys=True))
    if csv_report_file:
        _write_reports(plan, None, csv_report_file)
    if output == "json":
        click.echo(json.dumps(document, indent=2))
    else:
        console.print(
            f"INFO {'Applied' if apply_ else 'Dry run'} saved plan: "
            f"{len(result.results)} operations"
        )
        for operation in result.results:
            detail = f" — {operation.message}" if operation.message else ""
            console.print(f"- {operation.operation_id}: {operation.status.value}{detail}")
    statuses = {r.status for r in result.results}
    if OperationStatus.INDETERMINATE in statuses:
        ctx.exit(3)
    if OperationStatus.FAILED in statuses:
        ctx.exit(1)
    if OperationStatus.CONFLICT in statuses:
        ctx.exit(2)


@sync.command(name="run")
@click.option(
    "--config",
    "config_path",
    type=click.Path(exists=True, dir_okay=False),
    required=True,
    help="JSON config file with the same keys as the apply command's options "
    "(for scheduled/unattended runs).",
)
@click.pass_context
def sync_run(ctx, config_path):
    """Config-file-driven equivalent of ``apply``, intended for schedulers/automation."""
    with open(config_path, "r", encoding="utf-8") as handle:
        config = json.load(handle)

    ctx.invoke(
        sync_apply,
        purview_domain_ids=tuple(config.get("purview_domain_ids", [])),
        workspace_ids=tuple(config.get("workspace_ids", [])),
        mapping_file=config.get("mapping_file"),
        snapshot_dir=config.get("snapshot_dir"),
        decisions_file=config.get("decisions_file"),
        overwrite=bool(config.get("overwrite", False)),
        truncate_descriptions=bool(config.get("truncate_descriptions", False)),
        sync_classifications=bool(config.get("sync_classifications", False)),
        report_file=config.get("report_file"),
        csv_report_file=config.get("csv_report_file"),
        output=config.get("output", "table"),
        checkpoint_file=config["checkpoint_file"],
        apply_=bool(config.get("apply", False)),
        plan_file=config.get("plan_file"),
        timeout_seconds=config.get("timeout_seconds"),
    )


@sync.command(name="rollback")
@click.option(
    "--checkpoint-file",
    type=click.Path(exists=True, dir_okay=False),
    required=True,
    help="Checkpoint file of the run to roll back.",
)
@click.option(
    "--apply",
    "apply_",
    is_flag=True,
    default=False,
    help="Actually restore prior state in Fabric. Without this flag, rollback always previews.",
)
@click.option(
    "--report-file",
    type=click.Path(dir_okay=False),
    default=None,
    help="Write the full JSON rollback report to this path.",
)
@click.option(
    "--output",
    default="table",
    type=click.Choice(["table", "json"]),
    help="Console summary format.",
)
@click.pass_context
def sync_rollback(ctx, checkpoint_file, apply_, report_file, output):
    """Reverse a completed run's item metadata, tag, and domain-assignment changes.

    Rollback is derived from the checkpoint, not a fresh plan. Item metadata
    restores only proceed if the fields still match the recorded applied state.
    Domains and tag definitions created by a run are never deleted.
    """
    from purviewcli.sync.models import SyncPlan
    from purviewcli.sync.service import rollback_run
    from purviewcli.sync.state import CheckpointStore, new_run_id

    _warn_experimental_sync(output)
    _uc_client, fabric_client, _entity_client = _get_clients(ctx)
    store = CheckpointStore(checkpoint_file)
    try:
        result = rollback_run(fabric_client, store, dry_run=not apply_)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise click.ClickException(str(exc)) from exc

    if report_file:
        empty_plan = SyncPlan(run_id=result.run_id or new_run_id(), generated_at="")
        from purviewcli.sync.reporting import write_json_report

        write_json_report(empty_plan, report_file, rollback_result=result)
        _stderr_console.print(f"[dim]JSON report written to {report_file}[/dim]")

    if output == "json":
        print(json.dumps(result.to_dict(), indent=2, default=str))
    else:
        mode = "PREVIEW (no changes written)" if not apply_ else "ROLLED BACK"
        console.print(
            f"[bold]{mode}[/bold]: run_id={result.run_id}, {len(result.results)} operation(s), "
            f"{len(result.failures)} failed"
        )
        for failure in result.failures:
            console.print(f"[red]  - {failure.operation_id}: {failure.message}[/red]")

    if result.failures:
        sys.exit(1)
