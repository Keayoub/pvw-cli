# SPDX-License-Identifier: Apache-2.0
"""Tests for purviewcli.sync.execution (apply + rollback)."""

import os
import tempfile
import time

import pytest

from purviewcli.sync.execution import (
    apply_operations,
    apply_rollback,
    build_domain_operations,
    build_item_metadata_operations,
    build_item_tag_operations,
    build_planned_operations,
    build_rollback_operations,
    build_tag_definition_operations,
)
from purviewcli.sync.models import (
    DomainAction,
    DomainPlan,
    FieldChange,
    ItemDecision,
    ItemPlan,
    ItemTagPlan,
    OperationStatus,
    OperationType,
    TagDecision,
    WorkspaceDomainAssignmentPlan,
)
from purviewcli.sync.state import CheckpointStore, compute_fingerprint


class ReviewedFabricClient:
    """Read/write fake for the reviewed artifact contracts."""

    def __init__(self):
        self.items = {
            ("w", "i"): {
                "id": "i",
                "workspaceId": "w",
                "type": "Lakehouse",
                "description": "old",
                "displayName": "Item",
                "tags": [],
            }
        }
        self.tags, self.domains, self.assignments, self.writes = [], [], {}, []
        self.tenant = "11111111-1111-1111-1111-111111111111"
        self.fail_create = False

    def get_tenant_id(self):
        return self.tenant

    def get_item(self, workspace_id, item_id):
        return self.items[(workspace_id, item_id)]

    def list_tenant_tags(self):
        return self.tags

    def list_domains(self):
        return self.domains

    def list_domain_workspaces(self, domain_id):
        return [{"id": w} for w, d in self.assignments.items() if d == domain_id]

    def update_item(self, workspace_id, item_id, **fields):
        self.writes.append(("update", workspace_id, item_id, fields))
        for key, value in fields.items():
            self.items[(workspace_id, item_id)][
                {"display_name": "displayName"}.get(key, key)
            ] = value

    def bulk_create_tags(self, names):
        self.writes.append(("create_tag", names))
        result = [{"id": f"tag-{n}", "displayName": n} for n in names]
        self.tags.extend(result)
        if self.fail_create:
            raise TimeoutError("Response lost after create")
        return result

    def apply_tags(self, workspace_id, item_id, tag_ids):
        self.writes.append(("apply_tags", tag_ids))
        self.items[(workspace_id, item_id)]["tags"].extend(
            t for t in self.tags if t["id"] in tag_ids
        )

    def create_domain(self, name):
        self.writes.append(("create_domain", name))
        result = {"id": "fabric-domain", "displayName": name}
        self.domains.append(result)
        return result

    def assign_domain_workspaces(self, domain_id, workspace_ids):
        self.writes.append(("assign", domain_id, workspace_ids))
        self.assignments.update({w: domain_id for w in workspace_ids})


def _reviewed_plan(client, run_id="reviewed", tags=False, domain=False):
    from purviewcli.sync.models import SyncPlan
    from purviewcli.sync.reviewed_plan import create_reviewed_plan

    plan = SyncPlan(
        run_id=run_id,
        generated_at="2026-11-26",
        item_plans=[
            ItemPlan(
                "source", "w", "i", ItemDecision.READY, [FieldChange("description", "old", "new")]
            )
        ],
        tag_plans=[ItemTagPlan("w", "i", TagDecision.READY, ["purview:term:one"])] if tags else [],
        domain_plans=(
            [
                DomainPlan(
                    "purview-domain",
                    "Finance",
                    action=DomainAction.CREATE_DOMAIN,
                    workspace_assignments=[
                        WorkspaceDomainAssignmentPlan("w", None, "", DomainAction.ASSIGN_WORKSPACE)
                    ],
                )
            ]
            if domain
            else []
        ),
    )
    return create_reviewed_plan(client, plan, ["w"])


def test_reviewed_all_operation_types_and_resume(tmp_path):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client, tags=True, domain=True)
    store = CheckpointStore(str(tmp_path / "checkpoint.json"))
    preview = apply_reviewed_plan(client, artifact, store)
    assert all(r.status == OperationStatus.SKIPPED_DRY_RUN for r in preview.results)
    assert not client.writes and not store.exists()
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert result.succeeded_count == 5
    assert len(client.writes) == 5
    records = {record.operation_type: record for record in store.load().records}
    assert records[OperationType.UPDATE_ITEM].after_state == {"description": "new"}
    assert records[OperationType.CREATE_DOMAIN].after_state == {
        "domainId": "fabric-domain",
        "displayName": "Finance",
    }
    assert records[OperationType.APPLY_ITEM_TAGS].after_state["observedTagIds"] == [
        "tag-purview:term:one"
    ]
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert all(r.status == OperationStatus.SKIPPED_NO_CHANGE for r in result.results)
    assert len(client.writes) == 5


@pytest.mark.parametrize("operation", ["update", "tag", "apply_tags", "domain", "assignment"])
def test_reviewed_unobserved_write_is_not_checkpointed_or_replayed(
    tmp_path, monkeypatch, operation
):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan

    monkeypatch.setattr("purviewcli.sync.reviewed_plan.time.sleep", lambda _: None)
    client = ReviewedFabricClient()
    artifact = _reviewed_plan(
        client,
        tags=operation in ("tag", "apply_tags"),
        domain=operation in ("domain", "assignment"),
    )
    if operation == "update":
        monkeypatch.setattr(client, "update_item", lambda *a, **k: client.writes.append("update"))
    elif operation == "tag":
        monkeypatch.setattr(client, "bulk_create_tags", lambda names: [{"id": "missing"}])
    elif operation == "apply_tags":
        monkeypatch.setattr(client, "apply_tags", lambda *a: None)
    elif operation == "domain":
        monkeypatch.setattr(client, "create_domain", lambda name: {"id": "missing"})
    else:
        monkeypatch.setattr(client, "assign_domain_workspaces", lambda *a: None)

    store = CheckpointStore(str(tmp_path / "checkpoint"))
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    target_type = {
        "update": OperationType.UPDATE_ITEM,
        "tag": OperationType.CREATE_TAG,
        "apply_tags": OperationType.APPLY_ITEM_TAGS,
        "domain": OperationType.CREATE_DOMAIN,
        "assignment": OperationType.ASSIGN_WORKSPACE_DOMAIN,
    }[operation]
    target_result = next(r for r in result.results if r.operation_type == target_type)
    assert target_result.status == OperationStatus.INDETERMINATE
    assert target_result.operation_id in store.load().intents
    assert target_result.operation_id not in store.load().record_by_operation_id()
    if operation == "tag":
        assert (
            next(
                r for r in result.results if r.operation_type == OperationType.APPLY_ITEM_TAGS
            ).status
            == OperationStatus.CONFLICT
        )
    if operation == "domain":
        assert (
            next(
                r
                for r in result.results
                if r.operation_type == OperationType.ASSIGN_WORKSPACE_DOMAIN
            ).status
            == OperationStatus.CONFLICT
        )
    writes = list(client.writes)
    resumed = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert (
        next(r for r in resumed.results if r.operation_type == target_type).status
        == OperationStatus.INDETERMINATE
    )
    assert client.writes == writes


def test_reviewed_waits_for_readback_without_replaying_write(tmp_path, monkeypatch):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan

    monkeypatch.setattr("purviewcli.sync.reviewed_plan.time.sleep", lambda _: None)
    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client)
    get_item = client.get_item
    stale = {"remaining": 2}

    def eventually_consistent(*args):
        item = dict(get_item(*args))
        if client.writes and stale["remaining"]:
            stale["remaining"] -= 1
            item["description"] = "old"
        return item

    monkeypatch.setattr(client, "get_item", eventually_consistent)
    store = CheckpointStore(str(tmp_path / "checkpoint"))
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert result.results[0].status == OperationStatus.APPLIED
    assert len(client.writes) == 1
    assert stale["remaining"] == 0
    assert store.load().records[0].after_state == {"description": "new"}


def test_reviewed_unavailable_readback_keeps_intent(tmp_path, monkeypatch):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan

    monkeypatch.setattr("purviewcli.sync.reviewed_plan.time.sleep", lambda _: None)
    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client)
    get_item = client.get_item

    def failed_read(*args):
        if client.writes:
            raise TimeoutError("readback unavailable")
        return get_item(*args)

    monkeypatch.setattr(client, "get_item", failed_read)
    store = CheckpointStore(str(tmp_path / "checkpoint"))
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert result.results[0].status == OperationStatus.INDETERMINATE
    assert len(client.writes) == 1
    assert store.load().intents and not store.load().records
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert result.results[0].status == OperationStatus.INDETERMINATE
    assert len(client.writes) == 1


def test_reviewed_reconciles_matching_uncertain_update_without_replaying(tmp_path, monkeypatch):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan, check_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client)
    update = client.update_item

    def timeout_after_update(*args, **kwargs):
        update(*args, **kwargs)
        raise TimeoutError("response lost")

    monkeypatch.setattr(client, "update_item", timeout_after_update)
    path = tmp_path / "checkpoint"
    store = CheckpointStore(str(path))
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert result.results[0].status == OperationStatus.INDETERMINATE
    before = path.read_bytes()
    preview = apply_reviewed_plan(client, artifact, store, dry_run=True)
    assert preview.results[0].status == OperationStatus.SKIPPED_DRY_RUN
    assert path.read_bytes() == before and len(client.writes) == 1
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert result.results[0].status == OperationStatus.RECONCILED
    assert "attribution is not established" in result.results[0].message
    record = store.load().records[0]
    assert record.after_state == {"description": "new"}
    assert record.extra["reconciled_from_intent"] is True
    assert record.extra["attribution"] == "unproven"
    assert check_reviewed_plan(client, artifact, store)["results"][0]["attribution"] == "unproven"
    assert len(client.writes) == 1
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert result.results[0].status == OperationStatus.SKIPPED_NO_CHANGE
    assert len(client.writes) == 1


@pytest.mark.parametrize("kind", ["tags", "assignment"])
def test_reviewed_reconciles_matching_uncertain_association_without_attribution(
    tmp_path, monkeypatch, kind
):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client, tags=kind == "tags", domain=kind == "assignment")
    method = "apply_tags" if kind == "tags" else "assign_domain_workspaces"
    original = getattr(client, method)

    def timeout_after_write(*args):
        original(*args)
        raise TimeoutError("response lost")

    monkeypatch.setattr(client, method, timeout_after_write)
    store = CheckpointStore(str(tmp_path / "checkpoint"))
    first = apply_reviewed_plan(client, artifact, store, dry_run=False)
    operation = (
        OperationType.APPLY_ITEM_TAGS if kind == "tags" else OperationType.ASSIGN_WORKSPACE_DOMAIN
    )
    initial = next(r for r in first.results if r.operation_type == operation)
    assert initial.status == OperationStatus.INDETERMINATE
    writes = list(client.writes)
    resumed = apply_reviewed_plan(client, artifact, store, dry_run=False)
    result = next(r for r in resumed.results if r.operation_type == operation)
    assert result.status == OperationStatus.RECONCILED
    record = store.load().record_by_operation_id()[result.operation_id]
    assert record.extra["attribution"] == "unproven"
    assert client.writes == writes


@pytest.mark.parametrize("kind", ["tag", "domain"])
def test_reviewed_reconciles_creation_only_with_saved_response_identity(
    tmp_path, monkeypatch, kind
):
    import purviewcli.sync.reviewed_plan as module

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client, tags=kind == "tag", domain=kind == "domain")
    operation = OperationType.CREATE_TAG if kind == "tag" else OperationType.CREATE_DOMAIN
    original_verify = module._verify_after

    def unavailable_creation_read(client, entry, *args):
        if entry["operation_type"] == operation.value:
            return None
        return original_verify(client, entry, *args)

    monkeypatch.setattr(module, "_verify_after", unavailable_creation_read)
    store = CheckpointStore(str(tmp_path / "checkpoint"))
    first = module.apply_reviewed_plan(client, artifact, store, dry_run=False)
    created = next(r for r in first.results if r.operation_type == operation)
    assert created.status == OperationStatus.INDETERMINATE
    intent = store.load().intents[created.operation_id]
    identity_key = "tagId" if kind == "tag" else "domainId"
    assert intent["response"][identity_key]
    writes = list(client.writes)
    monkeypatch.setattr(module, "_verify_after", original_verify)
    second = module.apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert next(r for r in second.results if r.operation_type == operation).status == (
        OperationStatus.RECONCILED
    )
    record = store.load().record_by_operation_id()[created.operation_id]
    assert record.extra["attribution"] == "response_received"
    assert record.after_state[identity_key] == intent["response"][identity_key]
    assert (
        sum(w[0] == ("create_tag" if kind == "tag" else "create_domain") for w in client.writes)
        == 1
    )
    assert len(client.writes) > len(writes)


def test_reviewed_reconciliation_persistence_failure_prevents_further_writes(tmp_path, monkeypatch):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client)
    update = client.update_item

    def timeout_after_update(*args, **kwargs):
        update(*args, **kwargs)
        raise TimeoutError("response lost")

    monkeypatch.setattr(client, "update_item", timeout_after_update)
    path = tmp_path / "checkpoint"
    store = CheckpointStore(str(path))
    apply_reviewed_plan(client, artifact, store, dry_run=False)
    before, writes = path.read_bytes(), list(client.writes)
    monkeypatch.setattr(
        store, "record_operation", lambda *_: (_ for _ in ()).throw(OSError("disk full"))
    )
    with pytest.raises(OSError, match="disk full"):
        apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert path.read_bytes() == before and client.writes == writes


@pytest.mark.parametrize("response", [{"tagId": ""}, {"tagId": "id", "other": "value"}, {}])
def test_reviewed_rejects_malformed_creation_receipt(tmp_path, response):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan, check_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client, tags=True)
    store = CheckpointStore(str(tmp_path / "checkpoint"))
    apply_reviewed_plan(client, artifact, store, dry_run=False)
    checkpoint = store.load()
    intent = next(v for k, v in checkpoint.intents.items() if k.startswith("tag:create:"))
    intent["response"] = response
    store.save(checkpoint)
    writes = list(client.writes)
    with pytest.raises(ValueError, match="Invalid checkpoint creation response"):
        apply_reviewed_plan(client, artifact, store, dry_run=False)
    with pytest.raises(ValueError, match="Invalid checkpoint creation response"):
        check_reviewed_plan(client, artifact, store)
    assert client.writes == writes


def test_reviewed_old_checkpoint_requires_readback_before_resume(tmp_path, monkeypatch):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan

    monkeypatch.setattr("purviewcli.sync.reviewed_plan.time.sleep", lambda _: None)
    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client)
    store = CheckpointStore(str(tmp_path / "checkpoint"))
    apply_reviewed_plan(client, artifact, store, dry_run=False)
    old = store.load()
    old.records[0].extra.pop("post_write_verified")
    store.save(old)
    client.items[("w", "i")]["description"] = "old"
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert result.results[0].status == OperationStatus.INDETERMINATE
    assert len(client.writes) == 1
    assert "post_write_verified" not in store.load().records[0].extra

    client.items[("w", "i")]["description"] = "new"
    before = (tmp_path / "checkpoint").read_bytes()
    result = apply_reviewed_plan(client, artifact, store, dry_run=True)
    assert result.results[0].status == OperationStatus.SKIPPED_NO_CHANGE
    assert (tmp_path / "checkpoint").read_bytes() == before
    apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert store.load().records[0].extra["post_write_verified"] is True
    assert len(client.writes) == 1


def test_check_reviewed_reads_all_recorded_operations_and_detects_drift(tmp_path):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan, check_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client, tags=True, domain=True)
    path = tmp_path / "checkpoint"
    store = CheckpointStore(str(path))
    apply_reviewed_plan(client, artifact, store, dry_run=False)
    original, writes = path.read_bytes(), list(client.writes)
    result = check_reviewed_plan(client, artifact, store)
    assert len(result["results"]) == 5
    assert all(r["checkpoint_state"] == "recorded" for r in result["results"])
    assert all(r["observation"] == "matches" for r in result["results"])
    assert all(r["post_write_verified"] is True for r in result["results"])
    client.items[("w", "i")]["description"] = "changed by another actor"
    result = check_reviewed_plan(client, artifact, store)
    item = next(r for r in result["results"] if r["operation_type"] == "update_item")
    assert item["observation"] == "different"
    assert item["evidence"] == {"description": "changed by another actor"}
    assert path.read_bytes() == original and client.writes == writes


def test_check_reviewed_does_not_guess_ambiguous_tag_binding(tmp_path):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan, check_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client, tags=True)
    store = CheckpointStore(str(tmp_path / "checkpoint"))
    apply_reviewed_plan(client, artifact, store, dry_run=False)
    client.tags.append({"id": "other", "displayName": "purview:term:one"})
    result = check_reviewed_plan(client, artifact, store)
    association = next(r for r in result["results"] if r["operation_type"] == "apply_item_tags")
    assert association["observation"] == "binding_unresolved"


def test_check_reviewed_uncertain_creation_reports_candidates_without_attribution(tmp_path):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan, check_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client, tags=True)
    client.fail_create = True
    path = tmp_path / "checkpoint"
    store = CheckpointStore(str(path))
    apply_reviewed_plan(client, artifact, store, dry_run=False)
    client.tags.append({"id": "other", "displayName": "purview:term:one"})
    before, writes = path.read_bytes(), list(client.writes)
    result = check_reviewed_plan(client, artifact, store)
    created, applied, _item = result["results"]
    assert created["checkpoint_state"] == "unresolved"
    assert created["observation"] == "candidate_found"
    assert len(created["evidence"]["candidates"]) == 2
    assert applied["checkpoint_state"] == "not_attempted"
    assert applied["observation"] == "not_checked"
    assert path.read_bytes() == before and client.writes == writes
    resumed = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert resumed.results[0].status == OperationStatus.INDETERMINATE
    assert client.writes == writes


def test_check_reviewed_uncertain_update_and_read_error_are_explicit(tmp_path, monkeypatch):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan, check_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client)
    update = client.update_item

    def timeout_after_update(*args, **kwargs):
        update(*args, **kwargs)
        raise TimeoutError("response lost")

    monkeypatch.setattr(client, "update_item", timeout_after_update)
    store = CheckpointStore(str(tmp_path / "checkpoint"))
    apply_reviewed_plan(client, artifact, store, dry_run=False)
    result = check_reviewed_plan(client, artifact, store)["results"][0]
    assert result["checkpoint_state"] == "unresolved" and result["observation"] == "matches"
    monkeypatch.setattr(
        client, "get_item", lambda *args: (_ for _ in ()).throw(TimeoutError("read failed"))
    )
    result = check_reviewed_plan(client, artifact, store)["results"][0]
    assert result["observation"] == "read_error"
    assert "read failed" in result["error"]


def test_check_reviewed_rejects_wrong_plan_or_tenant_without_writes(tmp_path):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan, check_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client)
    store = CheckpointStore(str(tmp_path / "checkpoint"))
    apply_reviewed_plan(client, artifact, store, dry_run=False)
    before = (tmp_path / "checkpoint").read_bytes()
    with pytest.raises(ValueError, match="different plan"):
        check_reviewed_plan(client, _reviewed_plan(ReviewedFabricClient(), run_id="other"), store)
    client.tenant = "22222222-2222-2222-2222-222222222222"
    with pytest.raises(ValueError, match="tenant differs"):
        check_reviewed_plan(client, artifact, store)
    assert (tmp_path / "checkpoint").read_bytes() == before
    assert len(client.writes) == 1


def test_reviewed_uncertain_creation_blocks_dependency_and_replay(tmp_path):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client, tags=True)
    client.fail_create = True
    store = CheckpointStore(str(tmp_path / "checkpoint.json"))
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert [r.status for r in result.results] == [
        OperationStatus.INDETERMINATE,
        OperationStatus.CONFLICT,
        OperationStatus.APPLIED,
    ]
    assert store.load().intents
    writes = list(client.writes)
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert result.results[0].status == OperationStatus.INDETERMINATE
    assert client.writes == writes


@pytest.mark.parametrize("read_fails", [False, True])
def test_reviewed_resume_inspects_uncertain_intents_before_any_new_write(
    tmp_path, monkeypatch, read_fails
):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client, tags=True)
    create = client.bulk_create_tags

    def interrupt_after_create(names):
        create(names)
        raise KeyboardInterrupt()

    monkeypatch.setattr(client, "bulk_create_tags", interrupt_after_create)
    path = tmp_path / "checkpoint"
    store = CheckpointStore(str(path))
    with pytest.raises(KeyboardInterrupt):
        apply_reviewed_plan(client, artifact, store, dry_run=False)
    before, writes = path.read_bytes(), list(client.writes)
    assert len(writes) == 1
    reads = []
    list_tags = client.list_tenant_tags

    def inspect_tags():
        reads.append("tags")
        if read_fails:
            raise TimeoutError("read unavailable")
        return list_tags()

    monkeypatch.setattr(client, "list_tenant_tags", inspect_tags)
    result = apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert reads == ["tags"]
    assert [r.status for r in result.results] == [
        OperationStatus.INDETERMINATE,
        OperationStatus.CONFLICT,
        OperationStatus.CONFLICT,
    ]
    assert ("read_error" if read_fails else "candidate_found") in result.results[0].message
    assert "Run blocked" in result.results[2].message
    assert path.read_bytes() == before and client.writes == writes


@pytest.mark.parametrize("change", ["description", "type", "tags", "domain"])
def test_reviewed_preconditions_block_divergent_targets(tmp_path, change):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client, tags=change == "tags", domain=change == "domain")
    if change == "description":
        client.items[("w", "i")]["description"] = "third party"
    elif change == "type":
        client.items[("w", "i")]["type"] = "Warehouse"
    elif change == "tags":
        client.items[("w", "i")]["tags"] = [{"id": "external", "displayName": "other"}]
    else:
        client.domains = [{"id": "external", "displayName": "Other"}]
        client.assignments["w"] = "external"
    result = apply_reviewed_plan(
        client, artifact, CheckpointStore(str(tmp_path / "cp")), dry_run=False
    )
    assert any(r.status == OperationStatus.CONFLICT for r in result.results)
    assert not any(
        w[0] == {"tags": "apply_tags", "domain": "assign"}.get(change, "update")
        for w in client.writes
    )


@pytest.mark.parametrize(
    "change", ["scope", "schema", "payload", "digest", "dependencies", "unsupported"]
)
def test_reviewed_invalid_artifacts_refused(change):
    from purviewcli.sync.reviewed_plan import ReviewedPlan

    data = _reviewed_plan(ReviewedFabricClient()).to_dict()
    if change == "scope":
        data["scope"]["workspace_ids"] = []
    elif change == "schema":
        data["schema_version"] = 2
    elif change == "payload":
        data["operations"][0]["payload"]["description"] = "altered"
    elif change == "digest":
        data["digest"] = "altered"
    elif change == "dependencies":
        data["operations"][0]["depends_on"] = ["not-saved"]
    else:
        data["operations"][0]["operation_type"] = "unapply_item_tags"
    with pytest.raises(ValueError):
        ReviewedPlan.from_dict(data)


def test_reviewed_checkpoint_is_bound_to_plan_not_just_run(tmp_path):
    from purviewcli.sync.reviewed_plan import ReviewedPlan, _digest, apply_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client)
    store = CheckpointStore(str(tmp_path / "checkpoint.json"))
    apply_reviewed_plan(client, artifact, store, dry_run=False)
    data = artifact.to_dict()
    data["inputs"] = {"mapping": "a" * 64}
    data["digest"] = _digest(data)  # Deliberate authorized rehash is still a different plan.
    changed = ReviewedPlan.from_dict(data)
    with pytest.raises(ValueError, match="different plan"):
        apply_reviewed_plan(client, changed, store, dry_run=False)
    assert len(client.writes) == 1


def test_reviewed_immutable_copies_and_duplicate_keys(tmp_path):
    import json

    from purviewcli.sync.reviewed_plan import ReviewedPlan

    artifact = _reviewed_plan(ReviewedFabricClient())
    data = artifact.to_dict()
    data["operations"].clear()
    assert len(artifact.to_dict()["operations"]) == 1
    path = tmp_path / "plan"
    artifact.save(path)
    with pytest.raises(FileExistsError):
        artifact.save(path)
    path.write_text('{"schema_version":1,"schema_version":1}')
    with pytest.raises(ValueError, match="Duplicate JSON key"):
        ReviewedPlan.load(path)
    assert json.loads(artifact.document)["schema_version"] == 1


def test_reviewed_intent_persistence_failure_sends_no_write(tmp_path, monkeypatch):
    from purviewcli.sync.reviewed_plan import apply_reviewed_plan

    client = ReviewedFabricClient()
    artifact = _reviewed_plan(client)
    store = CheckpointStore(str(tmp_path / "cp"))
    monkeypatch.setattr(store, "save", lambda cp: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        apply_reviewed_plan(client, artifact, store, dry_run=False)
    assert not client.writes


# ---------------------------------------------------------------------------
# Fake client
# ---------------------------------------------------------------------------


class FakeFabricClient:
    """A minimal in-memory stand-in for FabricClient's mutation surface."""

    def __init__(self, fail_operations=None):
        self.fail_operations = fail_operations or set()
        self.updated_items = []
        self.created_domains = []
        self.assigned = []
        self.unassigned = []
        self.created_tags = []
        self.applied_tags = []
        self.unapplied_tags = []
        self._next_domain_id = 1

    def update_item(self, workspace_id, item_id, display_name=None, description=None):
        if "update_item" in self.fail_operations:
            raise RuntimeError("simulated failure")
        fields = {}
        if display_name is not None:
            fields["display_name"] = display_name
        if description is not None:
            fields["description"] = description
        self.updated_items.append((workspace_id, item_id, fields))
        return {}

    def create_domain(self, display_name, description=None):
        if "create_domain" in self.fail_operations:
            raise RuntimeError("simulated failure")
        domain_id = f"fd-{self._next_domain_id}"
        self._next_domain_id += 1
        self.created_domains.append(display_name)
        return {"id": domain_id, "displayName": display_name}

    def assign_domain_workspaces(self, domain_id, workspace_ids):
        if "assign_domain_workspaces" in self.fail_operations:
            raise RuntimeError("simulated failure")
        self.assigned.append((domain_id, workspace_ids))

    def unassign_domain_workspaces(self, domain_id, workspace_ids):
        self.unassigned.append((domain_id, workspace_ids))

    def bulk_create_tags(self, display_names):
        if "bulk_create_tags" in self.fail_operations:
            raise RuntimeError("simulated failure")
        result = [{"id": f"tag-{name}", "displayName": name} for name in display_names]
        self.created_tags.extend(display_names)
        return result

    def apply_tags(self, workspace_id, item_id, tag_ids):
        if "apply_tags" in self.fail_operations:
            raise RuntimeError("simulated failure")
        self.applied_tags.append((workspace_id, item_id, tag_ids))

    def unapply_tags(self, workspace_id, item_id, tag_ids):
        self.unapplied_tags.append((workspace_id, item_id, tag_ids))


@pytest.fixture
def checkpoint_path():
    with tempfile.TemporaryDirectory() as tmp_dir:
        yield os.path.join(tmp_dir, "checkpoint.json")


@pytest.fixture
def store_and_checkpoint(checkpoint_path):
    store = CheckpointStore(checkpoint_path)
    checkpoint = store.load_or_create("run-1")
    return store, checkpoint


# ---------------------------------------------------------------------------
# Building operations
# ---------------------------------------------------------------------------


class TestBuildOperations:
    def test_item_metadata_operations_only_for_ready_plans(self):
        ready = ItemPlan(
            purview_asset_id="a1",
            workspace_id="ws1",
            item_id="it1",
            decision=ItemDecision.READY,
            changes=[FieldChange(field="description", current=None, desired="new")],
        )
        no_change = ItemPlan(
            purview_asset_id="a2",
            workspace_id="ws1",
            item_id="it2",
            decision=ItemDecision.NO_CHANGE,
        )
        conflict = ItemPlan(
            purview_asset_id="a3", workspace_id="ws1", item_id="it3", decision=ItemDecision.CONFLICT
        )
        ops = build_item_metadata_operations([ready, no_change, conflict])
        assert len(ops) == 1
        assert ops[0].operation_type == OperationType.UPDATE_ITEM
        assert ops[0].payload == {"description": "new"}

    def test_domain_operations_create_and_assign(self):
        domain_plan = DomainPlan(
            purview_domain_id="d1",
            fabric_domain_name="Finance",
            action=DomainAction.CREATE_DOMAIN,
            workspace_assignments=[
                WorkspaceDomainAssignmentPlan(
                    workspace_id="ws1",
                    current_domain_id=None,
                    desired_domain_id="",
                    action=DomainAction.ASSIGN_WORKSPACE,
                )
            ],
        )
        ops = build_domain_operations([domain_plan])
        types = [op.operation_type for op in ops]
        assert OperationType.CREATE_DOMAIN in types
        assert OperationType.ASSIGN_WORKSPACE_DOMAIN in types

    def test_domain_operations_skip_conflicts_and_no_change(self):
        domain_plan = DomainPlan(
            purview_domain_id="d1",
            fabric_domain_name="Finance",
            fabric_domain_id="fd1",
            action=DomainAction.NO_CHANGE,
            workspace_assignments=[
                WorkspaceDomainAssignmentPlan(
                    workspace_id="ws1",
                    current_domain_id="fd-other",
                    desired_domain_id="fd1",
                    action=DomainAction.WORKSPACE_CONFLICT,
                ),
                WorkspaceDomainAssignmentPlan(
                    workspace_id="ws2",
                    current_domain_id="fd1",
                    desired_domain_id="fd1",
                    action=DomainAction.NO_CHANGE,
                ),
            ],
        )
        ops = build_domain_operations([domain_plan])
        assert ops == []

    def test_tag_definition_operations_skip_existing(self):
        ops = build_tag_definition_operations(
            ["purview:term:A", "purview:term:B"], existing_tenant_tag_names=["purview:term:A"]
        )
        assert len(ops) == 1
        assert ops[0].payload == {"displayName": "purview:term:B"}

    def test_item_tag_operations_only_for_ready(self):
        ready = ItemTagPlan(
            workspace_id="ws1",
            item_id="it1",
            decision=TagDecision.READY,
            tags_to_apply=["purview:term:A"],
        )
        overflow = ItemTagPlan(
            workspace_id="ws1",
            item_id="it2",
            decision=TagDecision.TAG_OVERFLOW,
            overflow_tags=["purview:term:B"],
        )
        ops = build_item_tag_operations([ready, overflow])
        assert len(ops) == 1
        assert ops[0].payload == {"tagNames": ["purview:term:A"]}

    def test_build_planned_operations_orders_by_dependency(self):
        domain_plan = DomainPlan(
            purview_domain_id="d1",
            fabric_domain_name="Finance",
            action=DomainAction.CREATE_DOMAIN,
            workspace_assignments=[],
        )
        item_plan = ItemPlan(
            purview_asset_id="a1",
            workspace_id="ws1",
            item_id="it1",
            decision=ItemDecision.READY,
            changes=[FieldChange(field="description", current=None, desired="new")],
        )
        tag_plan = ItemTagPlan(
            workspace_id="ws1",
            item_id="it1",
            decision=TagDecision.READY,
            tags_to_apply=["purview:term:A"],
        )
        ops = build_planned_operations(
            item_plans=[item_plan],
            domain_plans=[domain_plan],
            tag_plans=[tag_plan],
            desired_governance_tag_names=["purview:term:A"],
            existing_tenant_tag_names=[],
        )
        types_in_order = [op.operation_type for op in ops]
        assert types_in_order.index(OperationType.CREATE_DOMAIN) < types_in_order.index(
            OperationType.CREATE_TAG
        )
        assert types_in_order.index(OperationType.CREATE_TAG) < types_in_order.index(
            OperationType.APPLY_ITEM_TAGS
        )
        assert types_in_order.index(OperationType.APPLY_ITEM_TAGS) < types_in_order.index(
            OperationType.UPDATE_ITEM
        )


# ---------------------------------------------------------------------------
# Applying operations
# ---------------------------------------------------------------------------


class TestApplyOperations:
    def _update_item_op(self, workspace_id="ws1", item_id="it1", desired="new desc"):
        from purviewcli.sync.models import PlannedOperation

        payload = {"description": desired}
        return PlannedOperation(
            operation_id=f"item:update:{workspace_id}:{item_id}",
            operation_type=OperationType.UPDATE_ITEM,
            fingerprint=compute_fingerprint(payload),
            target={"workspaceId": workspace_id, "itemId": item_id},
            payload=payload,
            before_state={"description": None},
        )

    def test_dry_run_never_calls_client(self, store_and_checkpoint):
        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient()
        result = apply_operations(client, [self._update_item_op()], store, checkpoint, dry_run=True)
        assert result.dry_run is True
        assert result.results[0].status == OperationStatus.SKIPPED_DRY_RUN
        assert client.updated_items == []
        assert not store.exists()

    def test_apply_updates_item_and_checkpoints(self, store_and_checkpoint):
        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient()
        result = apply_operations(
            client, [self._update_item_op()], store, checkpoint, dry_run=False
        )
        assert result.succeeded_count == 1
        assert client.updated_items == [("ws1", "it1", {"description": "new desc"})]
        reloaded = store.load()
        assert len(reloaded.records) == 1

    def test_resume_skips_matching_fingerprint(self, store_and_checkpoint):
        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient()
        op = self._update_item_op()
        apply_operations(client, [op], store, checkpoint, dry_run=False)

        # Simulate a fresh run against the same checkpoint: same op, same fingerprint.
        client2 = FakeFabricClient()
        result2 = apply_operations(client2, [op], store, checkpoint, dry_run=False)
        assert result2.results[0].status == OperationStatus.SKIPPED_NO_CHANGE
        assert client2.updated_items == []

    def test_timeout_blocks_later_writes(self, store_and_checkpoint, monkeypatch):
        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient()
        first = self._update_item_op(item_id="it1")
        second = self._update_item_op(item_id="it2")
        original_update = client.update_item

        def slow_update(*args, **kwargs):
            original_update(*args, **kwargs)
            time.sleep(0.01)

        monkeypatch.setattr(client, "update_item", slow_update)
        result = apply_operations(
            client,
            [first, second],
            store,
            checkpoint,
            dry_run=False,
            timeout_seconds=0.001,
        )

        assert result.results[0].status == OperationStatus.APPLIED
        assert result.results[1].status == OperationStatus.INDETERMINATE
        assert "no write attempted" in result.results[1].message
        assert len(client.updated_items) == 1

    def test_reapplies_when_fingerprint_changed(self, store_and_checkpoint):
        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient()
        op_v1 = self._update_item_op(desired="version 1")
        apply_operations(client, [op_v1], store, checkpoint, dry_run=False)

        op_v2 = self._update_item_op(desired="version 2")  # same operation_id, new fingerprint
        result = apply_operations(client, [op_v2], store, checkpoint, dry_run=False)
        assert result.results[0].status == OperationStatus.APPLIED
        assert client.updated_items[-1] == ("ws1", "it1", {"description": "version 2"})

    def test_failure_is_isolated_and_run_continues(self, store_and_checkpoint):
        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient(fail_operations={"update_item"})
        ops = [self._update_item_op(item_id="it1"), self._update_item_op(item_id="it2")]
        result = apply_operations(client, ops, store, checkpoint, dry_run=False)
        assert result.failed_count == 2
        assert all(r.status == OperationStatus.FAILED for r in result.results)
        # Checkpoint file should not exist since nothing succeeded.
        assert store.load() is None

    def test_domain_creation_resolves_id_for_dependent_assignment(self, store_and_checkpoint):
        from purviewcli.sync.models import PlannedOperation

        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient()
        create_op = PlannedOperation(
            operation_id="domain:create:d1",
            operation_type=OperationType.CREATE_DOMAIN,
            fingerprint=compute_fingerprint({"displayName": "Finance"}),
            target={"purviewDomainId": "d1"},
            payload={"displayName": "Finance"},
        )
        assign_op = PlannedOperation(
            operation_id="domain:assign:d1:ws1",
            operation_type=OperationType.ASSIGN_WORKSPACE_DOMAIN,
            fingerprint=compute_fingerprint({"purviewDomainId": "d1", "workspaceId": "ws1"}),
            target={"purviewDomainId": "d1", "workspaceId": "ws1"},
            payload={},
        )
        result = apply_operations(client, [create_op, assign_op], store, checkpoint, dry_run=False)
        assert result.succeeded_count == 2
        assert client.assigned == [("fd-1", ["ws1"])]

    def test_assignment_without_prior_domain_creation_fails_cleanly(self, store_and_checkpoint):
        from purviewcli.sync.models import PlannedOperation

        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient()
        assign_op = PlannedOperation(
            operation_id="domain:assign:d1:ws1",
            operation_type=OperationType.ASSIGN_WORKSPACE_DOMAIN,
            fingerprint=compute_fingerprint({"purviewDomainId": "d1", "workspaceId": "ws1"}),
            target={"purviewDomainId": "d1", "workspaceId": "ws1"},
            payload={},
        )
        result = apply_operations(client, [assign_op], store, checkpoint, dry_run=False)
        assert result.failed_count == 1

    def test_reused_domain_id_is_seeded_for_dependent_assignment(self, store_and_checkpoint):
        """REUSE_DOMAIN never emits a CREATE_DOMAIN op, so the assignment's
        domain id must come from the domain_plans seed, not from a same-run
        resolution."""
        from purviewcli.sync.models import PlannedOperation

        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient()
        assign_op = PlannedOperation(
            operation_id="domain:assign:d1:ws1",
            operation_type=OperationType.ASSIGN_WORKSPACE_DOMAIN,
            fingerprint=compute_fingerprint({"purviewDomainId": "d1", "workspaceId": "ws1"}),
            target={"purviewDomainId": "d1", "workspaceId": "ws1"},
            payload={},
        )
        domain_plans = [
            DomainPlan(
                purview_domain_id="d1",
                fabric_domain_name="Finance",
                fabric_domain_id="fd-existing",
                action=DomainAction.REUSE_DOMAIN,
            )
        ]
        result = apply_operations(
            client, [assign_op], store, checkpoint, dry_run=False, domain_plans=domain_plans
        )
        assert result.succeeded_count == 1
        assert client.assigned == [("fd-existing", ["ws1"])]

    def test_tag_creation_resolves_id_for_dependent_apply(self, store_and_checkpoint):
        """CREATE_TAG's id must be resolved for a same-run APPLY_ITEM_TAGS by name."""
        from purviewcli.sync.models import PlannedOperation

        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient()
        create_op = PlannedOperation(
            operation_id="tag:create:purview:term:A",
            operation_type=OperationType.CREATE_TAG,
            fingerprint=compute_fingerprint({"displayName": "purview:term:A"}),
            target={"tagName": "purview:term:A"},
            payload={"displayName": "purview:term:A"},
        )
        apply_op = PlannedOperation(
            operation_id="tags:apply:ws1:it1",
            operation_type=OperationType.APPLY_ITEM_TAGS,
            fingerprint=compute_fingerprint({"tagNames": ["purview:term:A"]}),
            target={"workspaceId": "ws1", "itemId": "it1"},
            payload={"tagNames": ["purview:term:A"]},
        )
        result = apply_operations(client, [create_op, apply_op], store, checkpoint, dry_run=False)
        assert result.succeeded_count == 2
        assert client.applied_tags == [("ws1", "it1", ["tag-purview:term:A"])]

    def test_apply_tags_resolves_via_preexisting_tag_ids(self, store_and_checkpoint):
        """A tag that already existed on the tenant (no CREATE_TAG in this run) still resolves."""
        from purviewcli.sync.models import PlannedOperation

        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient()
        apply_op = PlannedOperation(
            operation_id="tags:apply:ws1:it1",
            operation_type=OperationType.APPLY_ITEM_TAGS,
            fingerprint=compute_fingerprint({"tagNames": ["purview:term:A"]}),
            target={"workspaceId": "ws1", "itemId": "it1"},
            payload={"tagNames": ["purview:term:A"]},
        )
        result = apply_operations(
            client,
            [apply_op],
            store,
            checkpoint,
            dry_run=False,
            existing_tag_ids_by_name={"purview:term:A": "existing-tag-1"},
        )
        assert result.succeeded_count == 1
        assert client.applied_tags == [("ws1", "it1", ["existing-tag-1"])]

    def test_apply_tags_without_resolvable_name_fails_cleanly(self, store_and_checkpoint):
        from purviewcli.sync.models import PlannedOperation

        store, checkpoint = store_and_checkpoint
        client = FakeFabricClient()
        apply_op = PlannedOperation(
            operation_id="tags:apply:ws1:it1",
            operation_type=OperationType.APPLY_ITEM_TAGS,
            fingerprint=compute_fingerprint({"tagNames": ["purview:term:A"]}),
            target={"workspaceId": "ws1", "itemId": "it1"},
            payload={"tagNames": ["purview:term:A"]},
        )
        result = apply_operations(client, [apply_op], store, checkpoint, dry_run=False)
        assert result.failed_count == 1
        assert client.applied_tags == []


# ---------------------------------------------------------------------------
# Rollback
# ---------------------------------------------------------------------------


class TestRollback:
    def _checkpoint_with(self, records):
        from purviewcli.sync.models import RunCheckpoint

        return RunCheckpoint(run_id="run-1", created_at="t", updated_at="t", records=records)

    def test_rollback_reverses_item_update(self):
        from purviewcli.sync.models import CheckpointRecord

        checkpoint = self._checkpoint_with(
            [
                CheckpointRecord(
                    operation_id="item:update:ws1:it1",
                    operation_type=OperationType.UPDATE_ITEM,
                    run_id="run-1",
                    applied_at="t",
                    fingerprint="fp",
                    target={"workspaceId": "ws1", "itemId": "it1"},
                    before_state={"description": "old"},
                    after_state={"description": "new"},
                )
            ]
        )
        reverse_ops = build_rollback_operations(checkpoint)
        assert len(reverse_ops) == 1
        assert reverse_ops[0].operation_type == OperationType.UPDATE_ITEM
        assert reverse_ops[0].payload == {"description": "old"}

    def test_rollback_unassigns_domain(self):
        from purviewcli.sync.models import CheckpointRecord

        checkpoint = self._checkpoint_with(
            [
                CheckpointRecord(
                    operation_id="domain:assign:d1:ws1",
                    operation_type=OperationType.ASSIGN_WORKSPACE_DOMAIN,
                    run_id="run-1",
                    applied_at="t",
                    fingerprint="fp",
                    target={"purviewDomainId": "d1", "workspaceId": "ws1"},
                    after_state={"domainId": "fd-1"},
                )
            ]
        )
        reverse_ops = build_rollback_operations(checkpoint)
        assert reverse_ops[0].operation_type == OperationType.UNASSIGN_WORKSPACE_DOMAIN
        assert reverse_ops[0].payload == {"domainId": "fd-1"}

    def test_rollback_unapplies_only_run_owned_tags(self):
        from purviewcli.sync.models import CheckpointRecord

        checkpoint = self._checkpoint_with(
            [
                CheckpointRecord(
                    operation_id="tags:apply:ws1:it1",
                    operation_type=OperationType.APPLY_ITEM_TAGS,
                    run_id="run-1",
                    applied_at="t",
                    fingerprint="fp",
                    target={"workspaceId": "ws1", "itemId": "it1"},
                    before_state={"existingTagNames": ["custom-tag"]},
                    after_state={"appliedTags": ["tag-1", "tag-2"]},
                )
            ]
        )
        reverse_ops = build_rollback_operations(checkpoint)
        assert reverse_ops[0].operation_type == OperationType.UNAPPLY_ITEM_TAGS
        assert reverse_ops[0].payload == {"tagIds": ["tag-1", "tag-2"]}

    def test_rollback_never_touches_domain_or_tag_creation(self):
        from purviewcli.sync.models import CheckpointRecord

        checkpoint = self._checkpoint_with(
            [
                CheckpointRecord(
                    operation_id="domain:create:d1",
                    operation_type=OperationType.CREATE_DOMAIN,
                    run_id="run-1",
                    applied_at="t",
                    fingerprint="fp",
                ),
                CheckpointRecord(
                    operation_id="tag:create:purview:term:A",
                    operation_type=OperationType.CREATE_TAG,
                    run_id="run-1",
                    applied_at="t",
                    fingerprint="fp",
                ),
            ]
        )
        assert build_rollback_operations(checkpoint) == []

    def test_apply_rollback_dry_run(self):
        from purviewcli.sync.models import PlannedOperation

        client = FakeFabricClient()
        op = PlannedOperation(
            operation_id="rollback:item:update:ws1:it1",
            operation_type=OperationType.UPDATE_ITEM,
            fingerprint="fp",
            target={"workspaceId": "ws1", "itemId": "it1"},
            payload={"description": "old"},
        )
        result = apply_rollback(client, [op], dry_run=True)
        assert result.dry_run is True
        assert result.results[0].status == OperationStatus.SKIPPED_DRY_RUN
        assert client.updated_items == []

    def test_apply_rollback_executes_and_reports_failures(self):
        from purviewcli.sync.models import PlannedOperation

        client = FakeFabricClient(fail_operations={"update_item"})
        ops = [
            PlannedOperation(
                operation_id="rollback:item:update:ws1:it1",
                operation_type=OperationType.UPDATE_ITEM,
                fingerprint="fp",
                target={"workspaceId": "ws1", "itemId": "it1"},
                payload={"description": "old"},
            ),
            PlannedOperation(
                operation_id="rollback:tags:apply:ws1:it1",
                operation_type=OperationType.UNAPPLY_ITEM_TAGS,
                fingerprint="fp2",
                target={"workspaceId": "ws1", "itemId": "it1"},
                payload={"tagIds": ["tag-1"]},
            ),
        ]
        result = apply_rollback(client, ops, dry_run=False)
        statuses = {r.operation_id: r.status for r in result.results}
        assert statuses["rollback:item:update:ws1:it1"] == OperationStatus.FAILED
        assert statuses["rollback:tags:apply:ws1:it1"] == OperationStatus.ROLLED_BACK
        assert client.unapplied_tags == [("ws1", "it1", ["tag-1"])]
