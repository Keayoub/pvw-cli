# SPDX-License-Identifier: Apache-2.0
"""Offline transition reports from CLI assessments, not new governance scans."""

from __future__ import annotations

import json
from collections import Counter
from html import escape
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

from .models import (
    DomainAction,
    ItemDecision,
    OperationStatus,
    OperationType,
    SyncPlan,
    TagDecision,
)
from .state import atomic_write

_THEME_SCRIPT = """
<script>
  (() => {
    const param = new URLSearchParams(window.location.search).get("scoutTheme");
    const theme =
      param || (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
    document.documentElement.setAttribute("data-theme", theme);
  })();
</script>
"""

_STYLE = """
:root {
  color-scheme: light;
  --cp-bg: #f7f4ef;
  --cp-bg-elevated: #fcfbf8;
  --cp-surface: #ffffff;
  --cp-surface-soft: #f5f5f5;
  --cp-border: #dedede;
  --cp-border-strong: #919191;
  --cp-text: #242424;
  --cp-text-muted: #5c5c5c;
  --cp-text-soft: #6f6f6f;
  --cp-accent: #b11f4b;
  --cp-accent-hover: #9a1a41;
  --cp-accent-soft: rgba(177, 31, 75, 0.08);
  --cp-accent-fg: #ffffff;
  --cp-success: #16a34a;
  --cp-danger: #dc2626;
  --cp-warning: #f59e0b;
  --cp-link: #0078d4;
  --cp-shadow: 0 18px 48px rgba(0, 0, 0, 0.12);
  --cp-overlay: rgba(255, 255, 255, 0.8);
  --cp-panel: rgba(255, 255, 255, 0.86);
  --cp-panel-strong: rgba(255, 255, 255, 0.96);
  --cp-sheen: rgba(255, 255, 255, 0.55);
  --cp-highlight: rgba(177, 31, 75, 0.12);
}
html[data-theme="dark"] {
  color-scheme: dark;
  --cp-bg: #3d3b3a;
  --cp-bg-elevated: #343231;
  --cp-surface: #292929;
  --cp-surface-soft: #2e2e2e;
  --cp-border: #474747;
  --cp-border-strong: #5f5f5f;
  --cp-text: #dedede;
  --cp-text-muted: #919191;
  --cp-text-soft: #b0b0b0;
  --cp-accent: #fd8ea1;
  --cp-accent-hover: #fb7b91;
  --cp-accent-soft: rgba(253, 142, 161, 0.14);
  --cp-accent-fg: #1a1a1a;
  --cp-success: #4ade80;
  --cp-danger: #f87171;
  --cp-warning: #fbbf24;
  --cp-link: #4da6ff;
  --cp-shadow: 0 18px 48px rgba(0, 0, 0, 0.32);
  --cp-overlay: rgba(41, 41, 41, 0.88);
  --cp-panel: rgba(41, 41, 41, 0.72);
  --cp-panel-strong: rgba(41, 41, 41, 0.96);
  --cp-sheen: rgba(255, 255, 255, 0.04);
  --cp-highlight: rgba(253, 142, 161, 0.12);
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--cp-bg); color: var(--cp-text);
  font: 16px/1.5 "Segoe UI", Aptos, Calibri, -apple-system, BlinkMacSystemFont, sans-serif;
}
main { max-width: 1280px; margin: auto; padding: 32px 24px; }
h1 { font-size: 32px; margin: 0 0 8px; }
h2 { font-size: 22px; margin-top: 0; }
a { color: var(--cp-link); }
nav { display: flex; flex-wrap: wrap; gap: 16px; margin: 24px 0; }
section, .card {
  background: var(--cp-surface); border: 1px solid var(--cp-border);
  border-radius: 16px; padding: 24px; margin-bottom: 24px;
}
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 16px; }
.card { padding: 16px; }
.card strong { display: block; font-size: 28px; margin-top: 8px; }
.muted, .empty { color: var(--cp-text-muted); }
.notice {
  border-left: 4px solid var(--cp-accent); padding: 16px;
  background: var(--cp-accent-soft); border-radius: 0.625rem;
}
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th, td {
  text-align: left; padding: 12px; vertical-align: top;
  border-bottom: 1px solid var(--cp-border); overflow-wrap: anywhere;
}
th { background: var(--cp-surface-soft); }
td { white-space: pre-wrap; }
label { display: block; margin: 24px 0; }
input {
  padding: 12px; width: min(100%, 480px); border-radius: 0.625rem;
  border: 1px solid var(--cp-border-strong);
  background: var(--cp-surface); color: var(--cp-text);
}
code { font-family: Consolas, "Courier New", Courier, monospace; }
footer { color: var(--cp-text-muted); }
@media print {
  body { background: var(--cp-surface); }
  nav, label { display: none; }
  main { padding: 0; max-width: none; }
  .table-wrap { overflow: visible; }
  tr { break-inside: avoid; }
}
"""

_FILTER_SCRIPT = """
<script>
  document.getElementById("filter").addEventListener("input", (event) => {
    const query = event.target.value.toLocaleLowerCase();
    document.querySelectorAll("tbody tr").forEach((row) => {
      row.hidden = !row.textContent.toLocaleLowerCase().includes(query);
    });
  });
</script>
"""

_RETAINED = {
    "domains": ("Domain structure", "Only supported Fabric domain mappings can be projected."),
    "terms": ("Glossary terms", "Definitions, hierarchy and relationships are not item tags."),
    "data_products": ("Data products", "A name-as-tag does not transfer the full data product."),
    "cdes": ("Critical data elements", "A name-as-tag does not transfer the full CDE."),
    "owners": ("Owners / responsibilities", "No ownership or permissions are transferred."),
    "relationships": ("Relationships", "No structured relationship or lineage migration."),
}


def _records(value: Any, name: str) -> List[Dict[str, Any]]:
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError(f"{name} must be an array of objects")
    return value


def _strings(value: Any, name: str) -> None:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"{name} must be an array of strings")


def _validate_assessment(data: Dict[str, Any]) -> None:
    for key in ("run_id", "generated_at"):
        if not isinstance(data.get(key), str):
            raise ValueError(f"Assessment requires a string {key}")
    for key in ("matches", "item_plans", "tag_plans", "domain_plans"):
        rows = _records(data.get(key, []), key)
        for row in rows:
            for field in ("purview_asset_id", "workspace_id", "item_id"):
                if field in row and row[field] is not None and not isinstance(row[field], str):
                    raise ValueError(f"{key}.{field} must be a string")
            if key == "matches":
                _records(row.get("suggestions", []), "suggestions")
            elif key == "item_plans":
                _records(row.get("changes", []), "changes")
                _strings(row.get("validation_errors", []), "validation_errors")
            elif key == "tag_plans":
                for field in ("tags_to_apply", "tags_already_present", "overflow_tags"):
                    _strings(row.get(field, []), field)
            elif key == "domain_plans":
                _records(row.get("workspace_assignments", []), "workspace_assignments")
    retained = data.get("non_portable", {})
    if not isinstance(retained, dict):
        raise ValueError("non_portable must be an object")
    for key in _RETAINED:
        _records(retained.get(key, []), f"non_portable.{key}")
    _strings(data.get("mapping_errors", []), "mapping_errors")


def _validate_execution(value: Any, name: str, run_id: str) -> Dict[str, Any]:
    if not isinstance(value, dict) or type(value.get("dry_run")) is not bool:
        raise ValueError(f"{name} requires an object with a boolean dry_run")
    if not isinstance(value.get("run_id"), str):
        raise ValueError(f"{name} requires a string run_id")
    if name == "syncResult" and value["run_id"] != run_id:
        raise ValueError("syncResult run_id differs from its assessment")
    for row in _records(value.get("results", []), f"{name}.results"):
        if not isinstance(row.get("operation_id"), str):
            raise ValueError("Execution result requires operation_id")
        OperationStatus(row.get("status"))
        OperationType(row.get("operation_type"))
        if not isinstance(row.get("target", {}), dict):
            raise ValueError("Execution target must be an object")
    return value


def _normalize(document: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(document, dict):
        raise ValueError("Report input must be a JSON object")
    if "schema_version" in document and (
        type(document["schema_version"]) is not int or document["schema_version"] != 1
    ):
        raise ValueError("Unsupported report schema_version")
    artifact = None
    if "assessment" in document:
        from .reviewed_plan import ReviewedPlan

        artifact = ReviewedPlan.from_dict(document).to_dict()
        assessment = artifact["assessment"]
    else:
        assessment = document.get("plan", document)
    if not isinstance(assessment, dict):
        raise ValueError("Report input requires an assessment object")
    _validate_assessment(assessment)
    plan = SyncPlan.from_dict(assessment)
    execution = {
        key: _validate_execution(document[key], key, plan.run_id)
        for key in ("syncResult", "rollbackResult")
        if key in document
    }
    return {
        "plan": plan,
        "assessment": assessment,
        "artifact": artifact,
        "execution": execution,
        "demo": document.get("demo") is True,
    }


def load_report_document(path: str) -> Dict[str, Any]:
    """Load and validate existing JSON; never instantiate cloud clients."""
    document = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    _normalize(document)
    return document


def _text(value: Any) -> str:
    if value is None:
        return "(not set)"
    if value == "":
        return "(empty)"
    return str(value)


def _table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    rows = list(rows)
    if not rows:
        return '<p class="empty">No records in the provided assessment.</p>'
    head = "".join(f'<th scope="col">{escape(header)}</th>' for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(_text(cell))}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return (
        '<div class="table-wrap"><table><thead><tr>'
        + head
        + "</tr></thead><tbody>"
        + body
        + "</tbody></table></div>"
    )


def _target(workspace: str, item: str) -> str:
    return f"{workspace} / {item}"


def _manual_actions(plan: SyncPlan) -> List[Sequence[Any]]:
    rows = []
    for match in plan.matches:
        if not match.is_writable():
            rows.append(
                (
                    match.purview_asset_id,
                    match.outcome.value,
                    match.reason or "No confirmed Fabric destination.",
                    "Confirm an explicit mapping or retain the asset in Purview.",
                )
            )
    for item in plan.item_plans:
        if item.decision in (ItemDecision.CONFLICT, ItemDecision.VALIDATION_ERROR):
            rows.append(
                (
                    _target(item.workspace_id, item.item_id),
                    item.decision.value,
                    "; ".join(item.validation_errors) or "Existing metadata conflicts.",
                    "Review the field changes and assess again; no automatic override.",
                )
            )
        if item.truncated_description:
            rows.append(
                (
                    _target(item.workspace_id, item.item_id),
                    "truncated_description",
                    "The planned description is truncated to the Fabric limit.",
                    "Review the lost text before approving the plan.",
                )
            )
    for tags in plan.tag_plans:
        if tags.decision == TagDecision.TAG_OVERFLOW:
            rows.append(
                (
                    _target(tags.workspace_id, tags.item_id),
                    tags.decision.value,
                    ", ".join(tags.overflow_tags),
                    "Review tag capacity; the overflowing tag plan must not be applied.",
                )
            )
    for domain in plan.domain_plans:
        for assignment in domain.workspace_assignments:
            if assignment.action == DomainAction.WORKSPACE_CONFLICT:
                rows.append(
                    (
                        assignment.workspace_id,
                        assignment.action.value,
                        assignment.conflict_reason
                        or "Workspace already belongs to another domain.",
                        "Review the domain association manually.",
                    )
                )
    rows.extend(
        ("Mapping file", "mapping_error", error, "Correct the mapping and assess again.")
        for error in plan.mapping_errors
    )
    return rows


def _projection_rows(plan: SyncPlan) -> List[Sequence[Any]]:
    rows = []
    for item in plan.item_plans:
        for change in item.changes:
            rows.append(
                (
                    "Item metadata",
                    _target(item.workspace_id, item.item_id),
                    change.field,
                    change.current,
                    change.desired,
                    item.decision.value,
                )
            )
    for tags in plan.tag_plans:
        rows.append(
            (
                "Item tags",
                _target(tags.workspace_id, tags.item_id),
                "Names only",
                ", ".join(tags.tags_already_present),
                ", ".join(tags.tags_to_apply),
                tags.decision.value,
            )
        )
    for domain in plan.domain_plans:
        rows.append(
            (
                "Domain",
                domain.purview_domain_id,
                "Fabric domain",
                domain.fabric_domain_id,
                domain.fabric_domain_name,
                domain.action.value,
            )
        )
        rows.extend(
            (
                "Workspace association",
                assignment.workspace_id,
                "Domain ID",
                assignment.current_domain_id,
                assignment.desired_domain_id,
                assignment.action.value,
            )
            for assignment in domain.workspace_assignments
        )
    return rows


def _execution_section(execution: Dict[str, Any]) -> str:
    sections = []
    for key, result in execution.items():
        label = "Apply" if key == "syncResult" else "Rollback"
        mode = "Dry run" if result["dry_run"] else "Recorded execution"
        counts = Counter(row["status"] for row in result.get("results", []))
        summary = ", ".join(f"{status}: {count}" for status, count in sorted(counts.items()))
        rows = [
            (
                row["operation_id"],
                row["operation_type"],
                row["status"],
                row.get("message") or "",
            )
            for row in result.get("results", [])
        ]
        sections.append(
            f"<h3>{label}: {mode}</h3><p>{escape(summary or 'No operation results.')}</p>"
            + _table(("Operation", "Type", "Recorded status", "Details"), rows)
        )
    if not sections:
        sections.append("<p>Assessment only: no execution evidence was provided.</p>")
    return (
        '<section id="execution"><h2>Execution evidence</h2>'
        '<p class="notice">Post-write verification: NOT EVALUATED. '
        "An applied status records an API outcome, not confirmed readback. "
        "A skipped status does not prove the current Fabric state. "
        "No drift check or safe rollback is certified by this report.</p>"
        + "".join(sections)
        + "</section>"
    )


def render_transition_report(document: Dict[str, Any]) -> str:
    """Render independent, escaped, self-contained HTML with explicit evidence limits."""
    context = _normalize(document)
    plan = context["plan"]
    assessment = context["assessment"]
    artifact = context["artifact"]
    actions = _manual_actions(plan)
    matched = {match.purview_asset_id for match in plan.matches if match.is_writable()}
    assets = {match.purview_asset_id for match in plan.matches}
    ready_items = sum(item.decision == ItemDecision.READY for item in plan.item_plans)
    ready_tags = sum(tags.decision == TagDecision.READY for tags in plan.tag_plans)
    ready_domains = sum(domain.action == DomainAction.CREATE_DOMAIN for domain in plan.domain_plans)
    ready_assignments = sum(
        assignment.action == DomainAction.ASSIGN_WORKSPACE
        for domain in plan.domain_plans
        for assignment in domain.workspace_assignments
    )
    cards = "".join(
        f'<div class="card">{escape(label)}<strong>{value}</strong></div>'
        for label, value in (
            ("Assets represented", len(assets)),
            ("Confirmed matches in assessment", len(matched)),
            ("Ready item metadata plans", ready_items),
            ("Manual action entries", len(actions)),
        )
    )
    scope = (
        ", ".join(artifact["scope"]["workspace_ids"])
        if artifact
        else "Not recorded; targets below are not a complete workspace inventory."
    )
    source = artifact["options"]["source_mode"] if artifact else "Not recorded"
    provenance = [
        ("Run", plan.run_id),
        ("Assessment generated", plan.generated_at),
        ("Source mode", source),
        ("Workspace scope", scope),
        ("Input type", "Saved executable plan" if artifact else "CLI assessment / report"),
        (
            "Approval",
            "Not established by this HTML report or by a checksum; review is still required.",
        ),
    ]
    if artifact:
        provenance.extend(
            (("Tenant binding", artifact["tenant_id"]), ("Plan SHA-256", artifact["digest"]))
        )
    dispositions = [
        (
            "Projection to Fabric",
            "Proposed, not proof of migration",
            f"{ready_items} ready item plans; {ready_tags} ready tag plans; "
            f"{ready_domains} domain creations; {ready_assignments} workspace associations.",
            "Review the proposed values and mappings before applying.",
        ),
        (
            "Retained in Purview",
            "Recorded metadata only",
            "Full glossary/product/CDE semantics, responsibilities and relationships "
            "are not transferred by name-as-tag projections.",
            "Keep Purview as the governance source; see the retained inventory below.",
        ),
        (
            "Native Purview transition",
            "NOT EVALUATED",
            "Classic-to-Unified-Catalog migration eligibility and completion are not "
            "established by this assessment.",
            "Use the supported Microsoft transition process after a separate assessment.",
        ),
        (
            "Manual action",
            f"{len(actions)} action entries",
            "Unresolved matches, conflicts, invalid mappings, overflow and truncation review.",
            "Resolve the actions below and regenerate an assessment.",
        ),
    ]
    retained = assessment.get("non_portable", {})
    inventory = []
    details = []
    for key, (label, explanation) in _RETAINED.items():
        records = retained.get(key, [])
        inventory.append(
            (
                label,
                len(records) if key in retained else "Not recorded",
                "Collection completeness unknown",
                explanation,
            )
        )
        if key != "owners":
            details.extend(
                (
                    label,
                    record.get("id", ""),
                    record.get("name", record.get("displayName", "")),
                )
                for record in records
            )
    matches = [
        (
            match.purview_asset_id,
            match.outcome.value,
            _target(match.workspace_id or "", match.item_id or ""),
            match.reason or "",
            "; ".join(
                f"{candidate.display_name} ({candidate.workspace_id}/{candidate.item_id})"
                for candidate in match.suggestions
            ),
        )
        for match in plan.matches
    ]
    demo = (
        '<p class="notice"><strong>DEMONSTRATION - SYNTHETIC DATA.</strong> '
        "This is not a tenant assessment and no migration was performed.</p>"
        if context["demo"]
        else ""
    )
    review_status = "Review required" if actions else "Assessment recorded; approval still required"
    sections = [
        '<section id="summary"><h2>Executive summary</h2>'
        f"<p><strong>{review_status}</strong></p>"
        '<p class="muted">Counts describe only records in the supplied input, '
        "not the entire Purview or Fabric estate.</p>"
        f'<div class="cards">{cards}</div>'
        + _table(("Evidence", "Value"), provenance)
        + "</section>",
        '<section id="transition"><h2>Governance transition matrix</h2>'
        + _table(("Disposition", "Evidence", "Meaning", "Next action"), dispositions)
        + "</section>",
        '<section id="changes"><h2>Proposed Fabric changes</h2>'
        "<p>Existing Fabric items only. No business data, tables or Lakehouses are copied "
        "or created. Tags and domains may be created where the plan allows it. "
        "Conflict and validation-error rows are not authorized writes.</p>"
        + _table(
            ("Category", "Target", "Field", "Before", "Proposed", "Decision"),
            _projection_rows(plan),
        )
        + "</section>",
        '<section id="matches"><h2>Asset matching</h2>'
        "<p>Name suggestions alone never authorize a write.</p>"
        + _table(
            ("Purview asset", "Outcome", "Fabric target", "Reason", "Unapproved suggestions"),
            matches,
        )
        + "</section>",
        '<section id="retained"><h2>Metadata retained in Purview</h2>'
        "<p>Recorded entries can overlap with name-as-tag projections. Counts are not "
        "a complete inventory. Owner identities are not displayed in this report.</p>"
        + _table(("Category", "Recorded entries", "Coverage", "Semantic limitation"), inventory)
        + "<details><summary>Recorded object names and identifiers</summary>"
        + _table(("Category", "Identifier", "Name"), details)
        + "</details></section>",
        '<section id="actions"><h2>Manual actions</h2>'
        + _table(("Object", "Reason", "Details", "Next action"), actions)
        + "</section>",
        _execution_section(context["execution"]),
        '<section id="limits"><h2>Coverage and limitations</h2>'
        "<ul><li>No live collection or permission preflight is performed by this report.</li>"
        "<li>Missing or empty collections do not prove absence of assets or capabilities.</li>"
        "<li>Classic workflows, access policies, data quality, column metadata and full "
        "cross-source lineage coverage: NOT EVALUATED.</li>"
        "<li>Lakehouse comments and sensitivity-label migration are not implemented "
        "by this sync report.</li>"
        "<li>This is not a production-readiness or classic-governance-retirement verdict.</li>"
        "<li>Names, IDs and descriptions may be sensitive. Review before sharing.</li></ul>"
        "</section>",
    ]
    links = "".join(
        f'<a href="#{anchor}">{label}</a>'
        for anchor, label in (
            ("summary", "Summary"),
            ("transition", "Transition"),
            ("changes", "Changes"),
            ("matches", "Matches"),
            ("retained", "Retained"),
            ("actions", "Actions"),
            ("execution", "Execution"),
            ("limits", "Limits"),
        )
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="referrer" content="no-referrer">'
        "<title>Purview to Fabric - Governance transition assessment</title>"
        + _THEME_SCRIPT
        + f"<style>{_STYLE}</style></head><body><main>"
        "<header><h1>Purview to Fabric</h1>"
        '<p class="muted">Governance transition assessment - pvw-cli</p>'
        '<p class="notice">EXPERIMENTAL - non-production use only. '
        "Independent CLI report, not a PV2FAB report or certification.</p></header>"
        + demo
        + f'<nav aria-label="Report sections">{links}</nav>'
        '<label for="filter">Filter table rows '
        '<input id="filter" type="search" placeholder="Search names, IDs or decisions"></label>'
        + "".join(sections)
        + "<footer>Generated locally from supplied JSON. No external assets, "
        "network calls or cloud changes are required.</footer></main>"
        + _FILTER_SCRIPT
        + "</body></html>"
    )


def write_transition_report(document: Dict[str, Any], path: str) -> None:
    """Validate before atomically replacing a report file."""
    atomic_write(path, render_transition_report(document))
