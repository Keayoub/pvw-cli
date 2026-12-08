# SPDX-License-Identifier: Apache-2.0
"""CLI-level tests for `pvw fabric sync` (assess/apply/run/rollback).

These tests exercise Click option parsing, dry-run gating, exit codes, and
report writing by monkeypatching the client-construction seam
(``purviewcli.cli.fabric._get_clients``) with lightweight fakes -- no real
network calls are made.
"""

import json
import os
import tempfile
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from purviewcli.cli.fabric import fabric


def test_sync_help_warns_against_production_use():
    result = CliRunner().invoke(fabric, ["sync", "--help"])
    assert result.exit_code == 0
    assert "Experimental. Do not use sync operations in production." in result.output


def test_operational_command_warns_before_assessment(monkeypatch):
    import purviewcli.cli.fabric as fabric_module

    def fail(*args, **kwargs):
        raise RuntimeError("assessment reached")

    monkeypatch.setattr(fabric_module, "_run_assessment", fail)
    result = CliRunner().invoke(fabric, ["sync", "assess"])
    assert "WARNING: Fabric sync is experimental. Do not use it in production." in result.output
    assert isinstance(result.exception, RuntimeError)


def test_json_assessment_does_not_emit_warning(monkeypatch):
    import purviewcli.cli.fabric as fabric_module

    def fail(*args, **kwargs):
        raise RuntimeError("assessment reached")

    monkeypatch.setattr(fabric_module, "_run_assessment", fail)
    result = CliRunner().invoke(fabric, ["sync", "assess", "--output", "json"])
    assert "WARNING" not in result.output
    assert isinstance(result.exception, RuntimeError)


def test_offline_html_report_uses_saved_plan_without_clients(reviewed_cli, monkeypatch):
    import purviewcli.cli.fabric as module

    runner, client, plan, _checkpoint = reviewed_cli
    output = plan.parent / "transition.html"

    def no_client(*args, **kwargs):
        pytest.fail("Offline reporting must not construct cloud clients")

    monkeypatch.setattr(module, "_get_clients", no_client)
    monkeypatch.setattr(module, "_get_fabric_client", no_client)
    original = plan.read_bytes()
    result = runner.invoke(
        fabric,
        ["sync", "report", "--input-file", str(plan), "--output-file", str(output)],
    )
    assert result.exit_code == 0, result.output
    text = output.read_text(encoding="utf-8")
    assert "Saved executable plan" in text
    assert "11111111-1111-1111-1111-111111111111" in text
    assert "Post-write verification: NOT EVALUATED" in text
    assert plan.read_bytes() == original
    assert not client.updated_items


def test_offline_report_rejects_alias_and_invalid_json_without_overwriting(tmp_path):
    source = tmp_path / "assessment.json"
    source.write_text("invalid JSON", encoding="utf-8")
    runner = CliRunner()
    alias = runner.invoke(
        fabric,
        ["sync", "report", "--input-file", str(source), "--output-file", str(source)],
    )
    assert alias.exit_code == 2
    assert source.read_text(encoding="utf-8") == "invalid JSON"
    output = tmp_path / "report.html"
    output.write_text("previous report", encoding="utf-8")
    invalid = runner.invoke(
        fabric,
        ["sync", "report", "--input-file", str(source), "--output-file", str(output)],
    )
    assert invalid.exit_code == 1
    assert "Cannot generate transition report" in invalid.output
    assert output.read_text(encoding="utf-8") == "previous report"


@pytest.fixture
def reviewed_cli(monkeypatch, tmp_path):
    import purviewcli.cli.fabric as module

    uc, client = _one_matched_asset_scenario()
    client._items[("ws1", "it1")].update(id="it1", workspaceId="ws1", type="Lakehouse")
    client.get_tenant_id = lambda: "11111111-1111-1111-1111-111111111111"
    monkeypatch.setattr(module, "_get_clients", lambda ctx: (uc, client, None))
    monkeypatch.setattr(module, "_get_fabric_client", lambda ctx: client)
    mapping = _mapping_file(str(tmp_path))
    plan = tmp_path / "plan.json"
    checkpoint = tmp_path / "checkpoint.json"
    runner = CliRunner()
    result = runner.invoke(
        fabric,
        [
            "sync",
            "assess",
            "--workspace-id",
            "ws1",
            "--mapping-file",
            mapping,
            "--plan-file",
            str(plan),
            "--output",
            "json",
        ],
        obj={},
    )
    assert result.exit_code == 0, result.output
    monkeypatch.setattr(
        module, "_run_assessment", lambda *a, **kw: pytest.fail("Saved plan regenerated")
    )
    return runner, client, plan, checkpoint


def test_saved_cli_dry_run_and_exact_resume(reviewed_cli):
    runner, client, plan, checkpoint = reviewed_cli
    args = [
        "sync",
        "apply",
        "--plan-file",
        str(plan),
        "--checkpoint-file",
        str(checkpoint),
        "--output",
        "json",
    ]
    dry = runner.invoke(fabric, args, obj={})
    assert dry.exit_code == 0, dry.output
    assert json.loads(dry.stdout)["syncResult"]["dry_run"] is True
    assert not checkpoint.exists()
    assert client.updated_items == []
    original = plan.read_bytes()
    applied = runner.invoke(fabric, args + ["--apply"], obj={})
    assert applied.exit_code == 0, applied.output
    assert len(client.updated_items) == 1
    assert json.loads(applied.stdout)["schema_version"] == 1
    resumed = runner.invoke(fabric, args + ["--apply"], obj={})
    assert resumed.exit_code == 0, resumed.output
    assert len(client.updated_items) == 1
    assert plan.read_bytes() == original
    saved = json.loads(checkpoint.read_text())
    assert saved["plan_binding"]["digest"] == json.loads(plan.read_text())["digest"]


def test_sync_check_reports_current_drift_without_mutation(reviewed_cli):
    runner, client, plan, checkpoint = reviewed_cli
    common = ["--plan-file", str(plan), "--checkpoint-file", str(checkpoint)]
    applied = runner.invoke(fabric, ["sync", "apply", *common, "--apply"], obj={})
    assert applied.exit_code == 0, applied.output
    before, writes = checkpoint.read_bytes(), list(client.updated_items)
    checked = runner.invoke(fabric, ["sync", "check", *common, "--output", "json"], obj={})
    assert checked.exit_code == 0, checked.output
    assert json.loads(checked.stdout)["results"][0]["observation"] == "matches"
    client._items[("ws1", "it1")]["description"] = "changed"
    checked = runner.invoke(fabric, ["sync", "check", *common, "--output", "json"], obj={})
    assert checked.exit_code == 2, checked.output
    assert json.loads(checked.stdout)["results"][0]["observation"] == "different"
    assert checkpoint.read_bytes() == before and client.updated_items == writes


def test_sync_check_keeps_uncertain_write_unresolved(reviewed_cli, monkeypatch):
    runner, client, plan, checkpoint = reviewed_cli
    update = client.update_item

    def timeout_after_update(*args, **kwargs):
        update(*args, **kwargs)
        raise TimeoutError("response lost")

    monkeypatch.setattr(client, "update_item", timeout_after_update)
    common = ["--plan-file", str(plan), "--checkpoint-file", str(checkpoint)]
    applied = runner.invoke(fabric, ["sync", "apply", *common, "--apply"], obj={})
    assert applied.exit_code == 3, applied.output
    before = checkpoint.read_bytes()
    checked = runner.invoke(fabric, ["sync", "check", *common, "--output", "json"], obj={})
    assert checked.exit_code == 3, checked.output
    item = json.loads(checked.stdout)["results"][0]
    assert item["checkpoint_state"] == "unresolved" and item["observation"] == "matches"
    assert checkpoint.read_bytes() == before and len(client.updated_items) == 1
    resumed = runner.invoke(
        fabric, ["sync", "apply", *common, "--apply", "--output", "json"], obj={}
    )
    assert resumed.exit_code == 0, resumed.output
    result = json.loads(resumed.stdout)["syncResult"]["results"][0]
    assert result["status"] == "reconciled"
    assert "attribution is not established" in result["message"]
    assert len(client.updated_items) == 1
    assert json.loads(checkpoint.read_text())["records"][0]["attribution"] == "unproven"


def test_sync_check_reports_read_error_with_nonzero_exit(reviewed_cli, monkeypatch):
    runner, client, plan, checkpoint = reviewed_cli
    common = ["--plan-file", str(plan), "--checkpoint-file", str(checkpoint)]
    applied = runner.invoke(fabric, ["sync", "apply", *common, "--apply"], obj={})
    assert applied.exit_code == 0, applied.output
    monkeypatch.setattr(
        client, "get_item", lambda *args: (_ for _ in ()).throw(TimeoutError("unavailable"))
    )
    checked = runner.invoke(fabric, ["sync", "check", *common, "--output", "json"], obj={})
    assert checked.exit_code == 1, checked.output
    item = json.loads(checked.stdout)["results"][0]
    assert item["observation"] == "read_error"
    assert "unavailable" in item["error"]


@pytest.mark.parametrize(
    "option",
    [
        ["--workspace-id", "ws1"],
        ["--overwrite"],
        ["--truncate-descriptions"],
        ["--sync-classifications"],
        ["--purview-domain-id", "d1"],
    ],
)
def test_saved_cli_rejects_planning_flags(reviewed_cli, option):
    runner, client, plan, checkpoint = reviewed_cli
    result = runner.invoke(
        fabric,
        [
            "sync",
            "apply",
            "--plan-file",
            str(plan),
            "--checkpoint-file",
            str(checkpoint),
            "--apply",
        ]
        + option,
        obj={},
    )
    assert result.exit_code == 2
    assert "frozen" in result.output
    assert not client.updated_items


@pytest.mark.parametrize(
    "change,code", [("tenant", 1), ("target", 2), ("integrity", 1), ("legacy", 1)]
)
def test_saved_cli_fail_closed(reviewed_cli, change, code):
    runner, client, plan, checkpoint = reviewed_cli
    if change == "tenant":
        client.get_tenant_id = lambda: "22222222-2222-2222-2222-222222222222"
    elif change == "target":
        client._items[("ws1", "it1")]["description"] = "external change"
    elif change == "integrity":
        data = json.loads(plan.read_text())
        data["operations"][0]["payload"]["description"] = "tampered"
        plan.write_text(json.dumps(data))
    else:
        checkpoint.write_text(
            json.dumps({"run_id": "old", "created_at": "", "updated_at": "", "records": []})
        )
    result = runner.invoke(
        fabric,
        [
            "sync",
            "apply",
            "--plan-file",
            str(plan),
            "--checkpoint-file",
            str(checkpoint),
            "--apply",
        ],
        obj={},
    )
    assert result.exit_code == code, result.output
    assert not client.updated_items


def test_saved_cli_report_cannot_overwrite_plan(reviewed_cli):
    runner, client, plan, checkpoint = reviewed_cli
    original = plan.read_bytes()
    result = runner.invoke(
        fabric,
        [
            "sync",
            "apply",
            "--plan-file",
            str(plan),
            "--checkpoint-file",
            str(checkpoint),
            "--report-file",
            str(plan),
            "--apply",
        ],
        obj={},
    )
    assert result.exit_code == 2
    assert plan.read_bytes() == original
    assert not client.updated_items


def test_saved_cli_config_and_csv_compatibility(reviewed_cli, tmp_path):
    runner, client, plan, checkpoint = reviewed_cli
    config = tmp_path / "config.json"
    csv_path = tmp_path / "report.csv"
    config.write_text(
        json.dumps(
            {
                "plan_file": str(plan),
                "checkpoint_file": str(checkpoint),
                "output": "json",
                "csv_report_file": str(csv_path),
            }
        )
    )
    result = runner.invoke(fabric, ["sync", "run", "--config", str(config)], obj={})
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["syncResult"]["dry_run"] is True
    assert csv_path.read_text().startswith("category,purviewId,workspaceId,itemId,decision,details")
    assert not checkpoint.exists()


def test_plan_assessment_requires_explicit_scope_before_reads(monkeypatch, tmp_path):
    import purviewcli.cli.fabric as module

    monkeypatch.setattr(
        module, "_run_assessment", lambda *a, **kw: pytest.fail("Unscoped assessment")
    )
    result = CliRunner().invoke(
        fabric, ["sync", "assess", "--plan-file", str(tmp_path / "plan.json")]
    )
    assert result.exit_code == 2
    assert "requires --workspace-id" in result.output


def test_plan_bound_checkpoint_blocks_legacy_apply_and_rollback(reviewed_cli):
    runner, client, plan, checkpoint = reviewed_cli
    args = [
        "sync",
        "apply",
        "--plan-file",
        str(plan),
        "--checkpoint-file",
        str(checkpoint),
        "--apply",
    ]
    result = runner.invoke(fabric, args, obj={})
    assert result.exit_code == 0, result.output
    writes = list(client.updated_items)
    legacy = runner.invoke(
        fabric,
        [
            "sync",
            "apply",
            "--checkpoint-file",
            str(checkpoint),
            "--apply",
        ],
        obj={},
    )
    assert legacy.exit_code == 1 and "requires --plan-file" in legacy.output
    rollback = runner.invoke(
        fabric,
        [
            "sync",
            "rollback",
            "--checkpoint-file",
            str(checkpoint),
            "--apply",
        ],
        obj={},
    )
    assert rollback.exit_code == 1 and "automatic legacy rollback is refused" in rollback.output
    assert client.updated_items == writes


# ---------------------------------------------------------------------------
# Fakes (mirrors tests/test_sync_service.py's fakes)
# ---------------------------------------------------------------------------


class FakeUcClient:
    def __init__(self, domains=(), assets=(), terms=(), data_products=(), cdes=()):
        self._domains = list(domains)
        self._assets = list(assets)
        self._terms = list(terms)
        self._data_products = list(data_products)
        self._cdes = list(cdes)

    def get_governance_domains(self, args):
        return {"value": self._domains}

    def list_data_assets(self, args):
        domain_id = args.get("--domain-id")
        if domain_id:
            return {"value": [a for a in self._assets if a.get("domainId") == domain_id]}
        return {"value": self._assets}

    def get_terms(self, args):
        return {"value": self._terms}

    def get_data_products(self, args):
        return {"value": self._data_products}

    def get_critical_data_elements(self, args):
        return {"value": self._cdes}


class FakeFabricClient:
    def __init__(
        self, catalog_entries=(), items=None, domains=(), domain_workspaces=None, tenant_tags=()
    ):
        self._catalog_entries = list(catalog_entries)
        self._items = items or {}
        self._domains = list(domains)
        self._domain_workspaces = domain_workspaces or {}
        self._tenant_tags = list(tenant_tags)
        self.updated_items = []
        self.created_tags = []
        self.applied_tags = []
        self.unapplied_tags = []
        self.created_domains = []
        self.assigned = []
        self.unassigned = []

    def iter_catalog_entries(self):
        return iter(self._catalog_entries)

    def get_item(self, workspace_id, item_id):
        item = self._items.get((workspace_id, item_id))
        return {"id": item_id, "workspaceId": workspace_id, **item} if item is not None else {}

    def list_domains(self):
        return self._domains

    def list_domain_workspaces(self, domain_id):
        return self._domain_workspaces.get(domain_id, [])

    def list_tenant_tags(self):
        return self._tenant_tags

    def update_item(self, workspace_id, item_id, display_name=None, description=None):
        self.updated_items.append((workspace_id, item_id, display_name, description))
        item = self._items[(workspace_id, item_id)]
        if display_name is not None:
            item["displayName"] = display_name
        if description is not None:
            item["description"] = description
        return {}

    def bulk_create_tags(self, display_names):
        result = [{"id": f"tagid-{n}", "displayName": n} for n in display_names]
        self.created_tags.extend(display_names)
        return result

    def apply_tags(self, workspace_id, item_id, tag_ids):
        self.applied_tags.append((workspace_id, item_id, tag_ids))

    def unapply_tags(self, workspace_id, item_id, tag_ids):
        self.unapplied_tags.append((workspace_id, item_id, tag_ids))

    def create_domain(self, display_name, description=None):
        return {"id": "fd-1", "displayName": display_name}

    def assign_domain_workspaces(self, domain_id, workspace_ids):
        self.assigned.append((domain_id, workspace_ids))

    def unassign_domain_workspaces(self, domain_id, workspace_ids):
        self.unassigned.append((domain_id, workspace_ids))


def _one_matched_asset_scenario(display_name="", description=None):
    """A single Purview asset explicitly mapped to one Fabric item."""
    uc_client = FakeUcClient(
        assets=[{"id": "a1", "name": "Customer Table", "description": "A table."}]
    )
    fabric_client = FakeFabricClient(
        catalog_entries=[
            {
                "id": "it1",
                "type": "Lakehouse",
                "displayName": display_name,
                "description": description,
                "workspaceId": "ws1",
                "workspaceDisplayName": "WS1",
            }
        ],
        items={
            ("ws1", "it1"): {"displayName": display_name, "description": description, "tags": []}
        },
    )
    return uc_client, fabric_client


def _mapping_file(tmp_path):
    path = os.path.join(tmp_path, "mapping.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(
            {"mappings": [{"purviewAssetId": "a1", "workspaceId": "ws1", "itemId": "it1"}]}, handle
        )
    return path


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def tmp_dir():
    with tempfile.TemporaryDirectory() as d:
        yield d


def _patch_clients(monkeypatch, uc_client, fabric_client, entity_client=None):
    if entity_client is None:
        entity_client = MagicMock()
    monkeypatch.setattr(
        "purviewcli.cli.fabric._get_clients", lambda ctx: (uc_client, fabric_client, entity_client)
    )


# ---------------------------------------------------------------------------
# assess
# ---------------------------------------------------------------------------


class TestAssess:
    def test_assess_ready_item_exits_zero_and_renders_table(self, runner, monkeypatch, tmp_dir):
        uc_client, fabric_client = _one_matched_asset_scenario()
        _patch_clients(monkeypatch, uc_client, fabric_client)
        mapping_path = _mapping_file(tmp_dir)

        result = runner.invoke(
            fabric, ["sync", "assess", "--mapping-file", mapping_path], obj={"profile": "default"}
        )
        assert result.exit_code == 0, result.output
        assert "Assessment summary" in result.output
        assert fabric_client.updated_items == []  # assess never writes

    def test_assess_writes_json_and_csv_reports(self, runner, monkeypatch, tmp_dir):
        uc_client, fabric_client = _one_matched_asset_scenario()
        _patch_clients(monkeypatch, uc_client, fabric_client)
        mapping_path = _mapping_file(tmp_dir)
        report_path = os.path.join(tmp_dir, "report.json")
        csv_path = os.path.join(tmp_dir, "report.csv")

        result = runner.invoke(
            fabric,
            [
                "sync",
                "assess",
                "--mapping-file",
                mapping_path,
                "--report-file",
                report_path,
                "--csv-report-file",
                csv_path,
            ],
            obj={"profile": "default"},
        )
        assert result.exit_code == 0, result.output
        assert os.path.isfile(report_path)
        assert os.path.isfile(csv_path)
        with open(report_path, "r", encoding="utf-8") as handle:
            document = json.load(handle)
        assert "plan" in document
        assert document["plan"]["item_plans"][0]["decision"] == "ready"

    def test_assess_output_json_prints_plan(self, runner, monkeypatch, tmp_dir):
        uc_client, fabric_client = _one_matched_asset_scenario()
        _patch_clients(monkeypatch, uc_client, fabric_client)
        mapping_path = _mapping_file(tmp_dir)

        result = runner.invoke(
            fabric,
            ["sync", "assess", "--mapping-file", mapping_path, "--output", "json"],
            obj={"profile": "default"},
        )
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload["item_plans"][0]["decision"] == "ready"

    def test_assess_conflict_exits_nonzero(self, runner, monkeypatch, tmp_dir):
        # Fabric item already has a *different* display name -> conflict without --overwrite.
        uc_client, fabric_client = _one_matched_asset_scenario(display_name="Existing Name")
        _patch_clients(monkeypatch, uc_client, fabric_client)
        mapping_path = _mapping_file(tmp_dir)

        result = runner.invoke(
            fabric, ["sync", "assess", "--mapping-file", mapping_path], obj={"profile": "default"}
        )
        assert result.exit_code == 1, result.output


# ---------------------------------------------------------------------------
# sync
# ---------------------------------------------------------------------------


class TestSync:
    def test_sync_defaults_to_dry_run(self, runner, monkeypatch, tmp_dir):
        uc_client, fabric_client = _one_matched_asset_scenario()
        _patch_clients(monkeypatch, uc_client, fabric_client)
        mapping_path = _mapping_file(tmp_dir)
        checkpoint_path = os.path.join(tmp_dir, "checkpoint.json")

        result = runner.invoke(
            fabric,
            ["sync", "apply", "--mapping-file", mapping_path, "--checkpoint-file", checkpoint_path],
            obj={"profile": "default"},
        )
        assert result.exit_code == 0, result.output
        assert "DRY RUN" in result.output
        assert fabric_client.updated_items == []
        assert not os.path.isfile(checkpoint_path)

    def test_sync_apply_writes_and_checkpoints(self, runner, monkeypatch, tmp_dir):
        uc_client, fabric_client = _one_matched_asset_scenario()
        _patch_clients(monkeypatch, uc_client, fabric_client)
        mapping_path = _mapping_file(tmp_dir)
        checkpoint_path = os.path.join(tmp_dir, "checkpoint.json")

        result = runner.invoke(
            fabric,
            [
                "sync",
                "apply",
                "--mapping-file",
                mapping_path,
                "--checkpoint-file",
                checkpoint_path,
                "--apply",
            ],
            obj={"profile": "default"},
        )
        assert result.exit_code == 0, result.output
        assert "APPLIED" in result.output
        assert fabric_client.updated_items == [("ws1", "it1", "Customer Table", "A table.")]
        assert os.path.isfile(checkpoint_path)

    def test_sync_second_apply_is_idempotent_via_checkpoint(self, runner, monkeypatch, tmp_dir):
        uc_client, fabric_client = _one_matched_asset_scenario()
        _patch_clients(monkeypatch, uc_client, fabric_client)
        mapping_path = _mapping_file(tmp_dir)
        checkpoint_path = os.path.join(tmp_dir, "checkpoint.json")
        args = [
            "sync",
            "apply",
            "--mapping-file",
            mapping_path,
            "--checkpoint-file",
            checkpoint_path,
            "--apply",
        ]

        runner.invoke(fabric, args, obj={"profile": "default"})
        assert len(fabric_client.updated_items) == 1

        result = runner.invoke(fabric, args, obj={"profile": "default"})
        assert result.exit_code == 0, result.output
        assert len(fabric_client.updated_items) == 1  # not reapplied


# ---------------------------------------------------------------------------
# run --config
# ---------------------------------------------------------------------------


class TestRunConfig:
    def test_run_config_delegates_to_sync(self, runner, monkeypatch, tmp_dir):
        uc_client, fabric_client = _one_matched_asset_scenario()
        _patch_clients(monkeypatch, uc_client, fabric_client)
        mapping_path = _mapping_file(tmp_dir)
        checkpoint_path = os.path.join(tmp_dir, "checkpoint.json")
        config_path = os.path.join(tmp_dir, "config.json")
        with open(config_path, "w", encoding="utf-8") as handle:
            json.dump(
                {"mapping_file": mapping_path, "checkpoint_file": checkpoint_path, "apply": True},
                handle,
            )

        result = runner.invoke(
            fabric, ["sync", "run", "--config", config_path], obj={"profile": "default"}
        )
        assert result.exit_code == 0, result.output
        assert fabric_client.updated_items == [("ws1", "it1", "Customer Table", "A table.")]


# ---------------------------------------------------------------------------
# rollback
# ---------------------------------------------------------------------------


class TestRollback:
    def _apply_then_get_checkpoint(self, runner, monkeypatch, tmp_dir):
        uc_client, fabric_client = _one_matched_asset_scenario()
        _patch_clients(monkeypatch, uc_client, fabric_client)
        mapping_path = _mapping_file(tmp_dir)
        checkpoint_path = os.path.join(tmp_dir, "checkpoint.json")
        runner.invoke(
            fabric,
            [
                "sync",
                "apply",
                "--mapping-file",
                mapping_path,
                "--checkpoint-file",
                checkpoint_path,
                "--apply",
            ],
            obj={"profile": "default"},
        )
        return fabric_client, checkpoint_path

    def test_rollback_previews_by_default(self, runner, monkeypatch, tmp_dir):
        fabric_client, checkpoint_path = self._apply_then_get_checkpoint(
            runner, monkeypatch, tmp_dir
        )
        applied_count = len(fabric_client.updated_items)

        result = runner.invoke(
            fabric,
            ["sync", "rollback", "--checkpoint-file", checkpoint_path],
            obj={"profile": "default"},
        )
        assert result.exit_code == 0, result.output
        assert "PREVIEW" in result.output
        assert len(fabric_client.updated_items) == applied_count  # no new writes

    def test_rollback_apply_restores_prior_state(self, runner, monkeypatch, tmp_dir):
        fabric_client, checkpoint_path = self._apply_then_get_checkpoint(
            runner, monkeypatch, tmp_dir
        )

        result = runner.invoke(
            fabric,
            ["sync", "rollback", "--checkpoint-file", checkpoint_path, "--apply"],
            obj={"profile": "default"},
        )
        assert result.exit_code == 0, result.output
        assert "ROLLED BACK" in result.output
        assert fabric_client.updated_items[-1] == ("ws1", "it1", "", None)
