# SPDX-License-Identifier: Apache-2.0
"""Offline report evidence, input validation and HTML escaping."""

import json
from html.parser import HTMLParser
from pathlib import Path

import pytest

from purviewcli.sync.transition_report import (
    load_report_document,
    render_transition_report,
    write_transition_report,
)


@pytest.fixture
def assessment():
    path = (
        Path(__file__).resolve().parents[1]
        / "samples"
        / "json"
        / "fabric_sync"
        / "assessment_report_demo.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))


class ReportText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def visible_text(html):
    parser = ReportText()
    parser.feed(html)
    return " ".join(parser.parts)


def test_assessment_report_is_honest_about_projection_and_missing_evidence(assessment):
    report = render_transition_report(assessment)
    text = visible_text(report)
    assert "DEMONSTRATION - SYNTHETIC DATA." in text
    assert "Assets represented 2" in text
    assert "Confirmed matches in assessment 1" in text
    assert "Manual action entries 1" in text
    assert "1 ready item plans; 1 ready tag plans; 1 domain creations;" in text
    assert "No confirmed Fabric destination." not in text  # Preserve the supplied reason.
    assert "No approved Fabric destination." in text
    assert "Classic-to-Unified-Catalog migration eligibility" in text
    assert "NOT EVALUATED" in text
    assert "no execution evidence was provided" in text
    assert "No drift check or safe rollback is certified" in text
    assert "Owner identities are not displayed" in text
    assert "demo-responsibility" not in report
    assert "<script src=" not in report


def test_raw_assessment_and_omitted_collections_do_not_claim_complete_inventory(assessment):
    raw = assessment["plan"]
    raw.pop("non_portable")
    html = render_transition_report(raw)
    text = visible_text(html)
    assert "DEMONSTRATION" not in text
    assert "Not recorded" in text
    assert "Collection completeness unknown" in text
    assert "not the entire Purview or Fabric estate" in text


def test_all_input_text_is_escaped_and_no_script_payload_is_embedded(assessment):
    payload = '</td><script>alert("injected")</script><img src=x onerror=alert(1)>'
    assessment["plan"]["item_plans"][0]["changes"][0]["desired"] = payload
    assessment["plan"]["matches"][1]["suggestions"][0]["display_name"] = payload
    assessment["plan"]["non_portable"]["terms"][0]["name"] = payload
    html = render_transition_report(assessment)
    assert payload not in html
    assert "&lt;script&gt;alert(&quot;injected&quot;)&lt;/script&gt;" in html
    assert "<img src=x" not in html


def test_execution_counts_are_outcomes_not_readback_certification(assessment):
    assessment["syncResult"] = {
        "run_id": assessment["plan"]["run_id"],
        "dry_run": False,
        "results": [
            {
                "operation_id": "op-demo",
                "operation_type": "update_item",
                "status": "applied",
                "target": {"workspaceId": "demo-workspace", "itemId": "demo-item"},
            },
            {
                "operation_id": "op-uncertain",
                "operation_type": "create_tag",
                "status": "indeterminate",
                "message": "Manual reconciliation required.",
            },
        ],
    }
    text = visible_text(render_transition_report(assessment))
    assert "applied: 1, indeterminate: 1" in text
    assert "Recorded execution" in text
    assert "not confirmed readback" in text
    assert "Manual reconciliation required." in text


def test_reconciled_result_remains_distinct_in_transition_report(assessment):
    assessment["syncResult"] = {
        "run_id": assessment["plan"]["run_id"],
        "dry_run": False,
        "results": [
            {
                "operation_id": "op-reconciled",
                "operation_type": "update_item",
                "status": "reconciled",
                "message": "Observed desired state without replay; attribution is not established",
            }
        ],
    }
    text = visible_text(render_transition_report(assessment))
    assert "reconciled: 1" in text
    assert "attribution is not established" in text


def test_manual_actions_include_invalid_changes_overflow_and_mapping_errors(assessment):
    item = assessment["plan"]["item_plans"][0]
    item["decision"] = "validation_error"
    item["validation_errors"] = ["Description too long."]
    item["truncated_description"] = True
    tags = assessment["plan"]["tag_plans"][0]
    tags["decision"] = "tag_overflow"
    tags["overflow_tags"] = ["purview:term:Overflow"]
    assignment = assessment["plan"]["domain_plans"][0]["workspace_assignments"][0]
    assignment["action"] = "workspace_conflict"
    assignment["conflict_reason"] = "Different domain."
    assessment["plan"]["mapping_errors"] = ["Unknown asset."]
    text = visible_text(render_transition_report(assessment))
    assert "Manual action entries 6" in text
    assert "0 ready item plans; 0 ready tag plans;" in text
    for reason in ("Description too long.", "truncated_description", "Different domain."):
        assert reason in text


@pytest.mark.parametrize(
    "change",
    [
        lambda doc: doc.update(schema_version=True),
        lambda doc: doc.update(schema_version=2),
        lambda doc: doc["plan"].update(matches={}),
        lambda doc: doc["plan"].update(non_portable={"owners": "unknown"}),
        lambda doc: doc.update(
            syncResult={"run_id": doc["plan"]["run_id"], "dry_run": "false", "results": []}
        ),
        lambda doc: doc.update(
            syncResult={"run_id": "different-run", "dry_run": True, "results": []}
        ),
    ],
)
def test_invalid_evidence_never_replaces_existing_report(assessment, tmp_path, change):
    output = tmp_path / "report.html"
    output.write_text("previous report", encoding="utf-8")
    change(assessment)
    with pytest.raises((ValueError, TypeError)):
        write_transition_report(assessment, str(output))
    assert output.read_text(encoding="utf-8") == "previous report"


def test_load_rejects_non_assessment_json_and_supports_utf8_bom(assessment, tmp_path):
    source = tmp_path / "input.json"
    source.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        load_report_document(str(source))
    source.write_text(json.dumps(assessment), encoding="utf-8-sig")
    loaded = load_report_document(str(source))
    assert loaded == assessment
