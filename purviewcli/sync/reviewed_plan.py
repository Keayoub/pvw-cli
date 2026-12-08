# SPDX-License-Identifier: Apache-2.0
"""Versioned reviewed artifacts. Loading/applying never invokes Purview planning."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from .execution import _checkpoint_record_for, _execute_operation, build_planned_operations
from .models import OperationResult, OperationStatus, OperationType, PlannedOperation, SyncRunResult
from .state import compute_fingerprint

logger = logging.getLogger(__name__)


class PlanConflict(ValueError):
    """Saved evidence no longer matches the target."""


def _keys(data, expected):
    if not isinstance(data, dict) or set(data) != set(expected):
        raise ValueError(f"Invalid plan fields; expected {sorted(expected)}")


def _name(value):
    return value.strip().lower()


def _digest(data):
    content = copy.deepcopy(data)
    content.pop("digest", None)
    content.pop("generated_at", None)
    content["assessment"].pop("generated_at", None)
    return compute_fingerprint(content)


@dataclass(frozen=True)
class ReviewedPlan:
    """Immutable canonical bytes; callers receive copies, not mutable plan state."""

    document: str

    def to_dict(self):
        return json.loads(self.document)

    @classmethod
    def from_dict(cls, data):
        validate_plan(data)
        return cls(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False))

    @classmethod
    def load(cls, path):
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError(f"Duplicate JSON key: {key}")
                result[key] = value
            return result

        with open(path, encoding="utf-8") as handle:
            data = json.load(handle, object_pairs_hook=unique_pairs)
        return cls.from_dict(data)

    def save(self, path):
        # Exclusive creation: assessment must never replace the reviewed artifact.
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(json.dumps(self.to_dict(), indent=2, sort_keys=True))
            handle.flush()


def input_fingerprints(mapping_file=None, snapshot_dir=None, decisions_file=None):
    """Record content hashes, never credentials, file content or absolute paths."""
    result = {}
    for key, path in (("mapping", mapping_file), ("decisions", decisions_file)):
        if path:
            result[key] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    if snapshot_dir:
        root = Path(snapshot_dir)
        result["snapshot"] = compute_fingerprint(
            {
                path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(root.rglob("*"))
                if path.is_file()
            }
        )
    return result


def _item(client, target):
    item = client.get_item(target["workspaceId"], target["itemId"])
    if (
        not isinstance(item, dict)
        or item.get("id") != target["itemId"]
        or item.get("workspaceId") != target["workspaceId"]
        or not isinstance(item.get("type"), str)
        or not item["type"]
    ):
        raise PlanConflict("Get Item did not confirm the saved target identity/type")
    return item


def _tag_ids(item):
    tags = item.get("tags", [])
    if not isinstance(tags, list) or any(not isinstance(t, dict) or not t.get("id") for t in tags):
        raise ValueError("Get Item returned invalid tag evidence")
    return sorted(t["id"] for t in tags)


def _domains(client):
    domains = client.list_domains()
    if not isinstance(domains, list) or any(
        not d.get("id") or not d.get("displayName") for d in domains
    ):
        raise ValueError("Domain listing returned invalid evidence")
    return domains


def _current_domain(client, workspace_id):
    found = []
    for domain in _domains(client):
        if any(w.get("id") == workspace_id for w in client.list_domain_workspaces(domain["id"])):
            found.append(domain["id"])
    if len(found) > 1:
        raise PlanConflict("Workspace has ambiguous domain membership")
    return found[0] if found else None


def create_reviewed_plan(
    client, assessment, workspace_ids, all_workspaces=False, options=None, inputs=None
):
    """Freeze operations once, with concrete scope and read-side evidence."""
    tenant_id = str(uuid.UUID(client.get_tenant_id()))
    if hasattr(client, "bind_tenant"):
        client.bind_tenant(tenant_id)
    scope = sorted(set(workspace_ids))
    if not scope:
        raise ValueError("An executable plan requires an explicit nonempty workspace scope")
    names = sorted({name for plan in assessment.tag_plans for name in plan.tags_to_apply})
    tags = client.list_tenant_tags() if names else []
    bindings = {}
    for tag in tags:
        key = _name(tag["displayName"])
        if key in bindings:
            raise ValueError("Ambiguous tenant tag name")
        bindings[key] = tag["id"]
    bindings = {key: value for key, value in bindings.items() if key in {_name(n) for n in names}}
    operations = build_planned_operations(
        assessment.item_plans, assessment.domain_plans, assessment.tag_plans, names, list(bindings)
    )
    domain_bindings = {
        p.purview_domain_id: {"id": p.fabric_domain_id, "displayName": p.fabric_domain_name}
        for p in assessment.domain_plans
        if p.fabric_domain_id
    }
    saved = []
    for operation in operations:
        entry = operation.to_dict()
        entry["depends_on"] = []
        op_type = operation.operation_type
        if op_type in (OperationType.UPDATE_ITEM, OperationType.APPLY_ITEM_TAGS):
            item = _item(client, operation.target)
            entry["preconditions"] = {"itemType": item["type"]}
            if op_type == OperationType.UPDATE_ITEM:
                if any(item.get(k) != v for k, v in operation.before_state.items()):
                    raise PlanConflict("Item changed during assessment; assess again")
            else:
                entry["preconditions"]["tagIds"] = _tag_ids(item)
                if sorted(t.get("displayName") for t in item.get("tags", [])) != sorted(
                    operation.before_state["existingTagNames"]
                ):
                    raise PlanConflict("Item tags changed during assessment; assess again")
                entry["depends_on"] = [
                    op.operation_id
                    for op in operations
                    if op.operation_type == OperationType.CREATE_TAG
                    and op.payload["displayName"] in operation.payload["tagNames"]
                ]
        elif op_type == OperationType.ASSIGN_WORKSPACE_DOMAIN:
            if (
                _current_domain(client, operation.target["workspaceId"])
                != operation.before_state["previousDomainId"]
            ):
                raise PlanConflict("Workspace domain changed during assessment")
            entry["preconditions"] = {}
            entry["depends_on"] = [
                op.operation_id
                for op in operations
                if op.operation_type == OperationType.CREATE_DOMAIN
                and op.target["purviewDomainId"] == operation.target["purviewDomainId"]
            ]
        else:
            entry["preconditions"] = {"absent": True}
        # Fingerprint covers the whole executable operation, including evidence/dependencies.
        entry["fingerprint"] = compute_fingerprint(
            {k: v for k, v in entry.items() if k != "fingerprint"}
        )
        saved.append(entry)
    data = {
        "schema_version": 1,
        "run_id": assessment.run_id,
        "generated_at": assessment.generated_at,
        "tenant_id": tenant_id,
        "scope": {"workspace_ids": scope, "all_workspaces": bool(all_workspaces)},
        "options": options
        or {
            "overwrite": False,
            "truncate_descriptions": False,
            "sync_classifications": False,
            "source_mode": "live",
            "purview_domain_ids": [],
        },
        "inputs": inputs or {},
        "operations": saved,
        "tag_bindings": bindings,
        "domain_bindings": domain_bindings,
        "assessment": assessment.to_dict(),
    }
    data["digest"] = _digest(data)
    return ReviewedPlan.from_dict(data)


def validate_plan(data):
    _keys(
        data,
        (
            "schema_version",
            "run_id",
            "generated_at",
            "tenant_id",
            "scope",
            "options",
            "inputs",
            "operations",
            "tag_bindings",
            "domain_bindings",
            "assessment",
            "digest",
        ),
    )
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValueError("Unsupported executable plan schema_version")
    if not isinstance(data["run_id"], str) or not data["run_id"]:
        raise ValueError("Plan requires run_id")
    if str(uuid.UUID(data["tenant_id"])) != data["tenant_id"]:
        raise ValueError("Plan tenant_id must be a canonical GUID")
    _keys(data["scope"], ("workspace_ids", "all_workspaces"))
    scope = data["scope"]["workspace_ids"]
    if (
        not isinstance(scope, list)
        or not scope
        or any(not isinstance(w, str) or not w for w in scope)
        or scope != sorted(set(scope))
        or type(data["scope"]["all_workspaces"]) is not bool
    ):
        raise ValueError("Plan requires explicit nonempty sorted workspace scope")
    for field in ("options", "inputs", "tag_bindings", "domain_bindings", "assessment"):
        if not isinstance(data[field], dict):
            raise ValueError(f"Invalid plan {field}")
    _keys(
        data["options"],
        (
            "overwrite",
            "truncate_descriptions",
            "sync_classifications",
            "source_mode",
            "purview_domain_ids",
        ),
    )
    if any(
        type(data["options"][k]) is not bool
        for k in ("overwrite", "truncate_descriptions", "sync_classifications")
    ):
        raise ValueError("Invalid saved boolean options")
    if data["options"]["source_mode"] not in ("live", "snapshot") or not isinstance(
        data["options"]["purview_domain_ids"], list
    ):
        raise ValueError("Invalid saved source scope")
    if not set(data["inputs"]) <= {"mapping", "decisions", "snapshot"}:
        raise ValueError("Unknown input fingerprint")
    for value in data["inputs"].values():
        if (
            not isinstance(value, str)
            or len(value) != 64
            or any(c not in "0123456789abcdef" for c in value)
        ):
            raise ValueError("Invalid input fingerprint")
    for key, value in data["tag_bindings"].items():
        if not key or key != _name(key) or not isinstance(value, str) or not value:
            raise ValueError("Invalid saved tag binding")
    for key, value in data["domain_bindings"].items():
        _keys(value, ("id", "displayName"))
        if not key or any(not isinstance(v, str) or not v for v in value.values()):
            raise ValueError("Invalid saved domain binding")
    if not isinstance(data["operations"], list):
        raise ValueError("Plan operations must be a list")
    seen = set()
    for op in data["operations"]:
        _keys(
            op,
            (
                "operation_id",
                "operation_type",
                "fingerprint",
                "purview_source_id",
                "target",
                "payload",
                "before_state",
                "preconditions",
                "depends_on",
            ),
        )
        if (
            not isinstance(op["operation_id"], str)
            or not op["operation_id"]
            or op["operation_id"] in seen
        ):
            raise ValueError("Invalid or duplicate operation_id")
        if not isinstance(op["depends_on"], list) or any(
            dep not in seen for dep in op["depends_on"]
        ):
            raise ValueError("Dependencies must reference earlier saved operations")
        for key in ("target", "payload", "before_state", "preconditions"):
            if not isinstance(op[key], dict):
                raise ValueError(f"Invalid operation {key}")
        target, payload, before, pre = (
            op["target"],
            op["payload"],
            op["before_state"],
            op["preconditions"],
        )
        kind = OperationType(op["operation_type"])
        if kind in (OperationType.UPDATE_ITEM, OperationType.APPLY_ITEM_TAGS):
            _keys(target, ("workspaceId", "itemId"))
            if not target["itemId"]:
                raise ValueError("Missing itemId")
            if kind == OperationType.UPDATE_ITEM:
                if not payload or not set(payload) <= {"displayName", "description"}:
                    raise ValueError("Unsupported item fields")
                _keys(before, payload)
                _keys(pre, ("itemType",))
                if any(not isinstance(v, str) for v in payload.values()):
                    raise ValueError("Desired item fields must be strings")
                if len(payload.get("description", "")) > 256:
                    raise ValueError("Description exceeds the verified Fabric limit")
            else:
                _keys(payload, ("tagNames",))
                _keys(before, ("existingTagNames",))
                _keys(pre, ("itemType", "tagIds"))
                if not isinstance(payload["tagNames"], list) or not payload["tagNames"]:
                    raise ValueError("Missing saved tag names")
                if not isinstance(pre["tagIds"], list):
                    raise ValueError("Missing tag preconditions")
                if any(
                    not isinstance(n, str) or not n for n in payload["tagNames"] + pre["tagIds"]
                ):
                    raise ValueError("Invalid saved tag names/IDs")
                if len(pre["tagIds"]) + len(payload["tagNames"]) > 10:
                    raise ValueError("Saved tag operation exceeds the verified item tag limit")
            if not isinstance(pre["itemType"], str) or not pre["itemType"]:
                raise ValueError("Missing item type evidence")
        elif kind in (OperationType.CREATE_DOMAIN, OperationType.CREATE_TAG):
            _keys(
                target,
                ("purviewDomainId",) if kind == OperationType.CREATE_DOMAIN else ("tagName",),
            )
            _keys(payload, ("displayName",))
            _keys(before, ())
            _keys(pre, ("absent",))
            if (
                pre["absent"] is not True
                or not isinstance(payload["displayName"], str)
                or not payload["displayName"]
            ):
                raise ValueError("Missing creation precondition")
        elif kind == OperationType.ASSIGN_WORKSPACE_DOMAIN:
            _keys(target, ("purviewDomainId", "workspaceId"))
            _keys(payload, ())
            _keys(before, ("previousDomainId",))
            _keys(pre, ())
            if before["previousDomainId"] is not None:
                raise ValueError("Saved plans never replace an existing domain assignment")
        else:
            raise ValueError("Rollback operations are not executable sync plan operations")
        if any(not isinstance(v, str) or not v for v in target.values()):
            raise ValueError("Invalid saved target identifier")
        if "workspaceId" in target and target["workspaceId"] not in scope:
            raise ValueError("Operation target is outside the saved workspace scope")
        if op["fingerprint"] != compute_fingerprint(
            {k: v for k, v in op.items() if k != "fingerprint"}
        ):
            raise ValueError("Operation integrity check failed")
        seen.add(op["operation_id"])
    if data["digest"] != _digest(data):
        raise ValueError("Plan integrity check failed (SHA-256 is not authentication)")


def _precondition(client, entry, domain_ids, tag_ids):
    op = OperationType(entry["operation_type"])
    target, payload, before = entry["target"], entry["payload"], entry["before_state"]
    if op in (OperationType.UPDATE_ITEM, OperationType.APPLY_ITEM_TAGS):
        item = _item(client, target)
        if item["type"] != entry["preconditions"]["itemType"]:
            raise PlanConflict("Item type diverged")
        if op == OperationType.UPDATE_ITEM:
            if any(item.get(k) != v for k, v in before.items()):
                raise PlanConflict("Item fields diverged from reviewed before_state")
        elif _tag_ids(item) != entry["preconditions"]["tagIds"]:
            raise PlanConflict("Item tag associations diverged")
        if op == OperationType.APPLY_ITEM_TAGS and any(
            _name(n) not in tag_ids for n in payload["tagNames"]
        ):
            raise PlanConflict("Saved tag bindings are not resolved")
    elif op == OperationType.CREATE_TAG:
        if any(
            _name(t["displayName"]) == _name(payload["displayName"])
            for t in client.list_tenant_tags()
        ):
            raise PlanConflict("Tag creation precondition diverged; assess a new plan")
    elif op == OperationType.CREATE_DOMAIN:
        if any(_name(d["displayName"]) == _name(payload["displayName"]) for d in _domains(client)):
            raise PlanConflict("Domain creation precondition diverged; assess a new plan")
    elif op == OperationType.ASSIGN_WORKSPACE_DOMAIN:
        if _current_domain(client, target["workspaceId"]) != before["previousDomainId"]:
            raise PlanConflict("Workspace domain association diverged")
        if target["purviewDomainId"] not in domain_ids:
            raise PlanConflict("Saved domain binding is not resolved")


def _observed_after(client, entry, response, domain_ids, tag_ids):
    """Return read-side evidence only when the intended effects are visible."""
    op = OperationType(entry["operation_type"])
    target, payload = entry["target"], entry["payload"]
    if op in (OperationType.UPDATE_ITEM, OperationType.APPLY_ITEM_TAGS):
        item = _item(client, target)
        if item["type"] != entry["preconditions"]["itemType"]:
            raise PlanConflict("Item type diverged during verification")
        if op == OperationType.UPDATE_ITEM:
            if any(key not in item or item[key] != value for key, value in payload.items()):
                return None
            return {key: item[key] for key in payload}
        if "tags" not in item:
            raise ValueError("Get Item did not include tag evidence")
        observed = _tag_ids(item)
        expected = [tag_ids[_name(name)] for name in payload["tagNames"]]
        if not set(entry["preconditions"]["tagIds"] + expected).issubset(observed):
            return None
        return {"appliedTags": expected, "observedTagIds": observed}
    if op == OperationType.CREATE_DOMAIN:
        domain_id = response.get("domainId")
        if not domain_id:
            return None
        matches = [domain for domain in _domains(client) if domain["id"] == domain_id]
        if len(matches) != 1 or matches[0]["displayName"] != payload["displayName"]:
            return None
        return {"domainId": matches[0]["id"], "displayName": matches[0]["displayName"]}
    if op == OperationType.CREATE_TAG:
        tag_id = response.get("tagId")
        if not tag_id:
            return None
        matches = [tag for tag in client.list_tenant_tags() if tag.get("id") == tag_id]
        if len(matches) != 1 or matches[0].get("displayName") != payload["displayName"]:
            return None
        return {"tagId": matches[0]["id"], "displayName": matches[0]["displayName"]}
    if op == OperationType.ASSIGN_WORKSPACE_DOMAIN:
        domain_id = domain_ids[target["purviewDomainId"]]
        if _current_domain(client, target["workspaceId"]) != domain_id:
            return None
        return {"domainId": domain_id}
    raise ValueError(f"Unsupported operation type for verification: {op}")


def _verify_after(client, entry, response, domain_ids, tag_ids, deadline=None):
    for delay in (0, 0.25, 0.5):
        if deadline is not None and time.monotonic() >= deadline:
            return None
        if delay:
            if deadline is not None:
                delay = min(delay, max(0, deadline - time.monotonic()))
            if delay:
                time.sleep(delay)
            if deadline is not None and time.monotonic() >= deadline:
                return None
        try:
            observed = _observed_after(client, entry, response, domain_ids, tag_ids)
        except Exception:
            logger.debug("Post-write read failed for %s", entry["operation_id"], exc_info=True)
            continue
        if observed is not None:
            return observed
    return None


def apply_reviewed_plan(client, artifact, store, dry_run=True, timeout_seconds=None):
    """Execute only saved operations. An unresolved durable intent is never replayed."""
    if timeout_seconds is not None and timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be greater than zero")
    data = artifact.to_dict()
    validate_plan(data)
    if str(uuid.UUID(client.get_tenant_id())) != data["tenant_id"]:
        raise ValueError("Authenticated Fabric tenant differs from the saved plan")
    if hasattr(client, "bind_tenant"):
        client.bind_tenant(data["tenant_id"])
    deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
    if hasattr(client, "set_request_deadline"):
        client.set_request_deadline(deadline)
    try:
        with store.exclusive_writer() if not dry_run else nullcontext():
            return _apply_bound_operations(client, data, store, dry_run, deadline=deadline)
    finally:
        if hasattr(client, "set_request_deadline"):
            client.set_request_deadline(None)


def _validate_checkpoint(data, checkpoint):
    binding = {k: data[k] for k in ("digest", "tenant_id", "inputs")}
    if (
        checkpoint.schema_version != 1
        or checkpoint.plan_binding != binding
        or checkpoint.run_id != data["run_id"]
    ):
        raise ValueError(
            "Checkpoint is legacy or bound to a different plan/tenant/inputs; "
            "use a new checkpoint"
        )
    entries = {op["operation_id"]: op for op in data["operations"]}
    records = checkpoint.record_by_operation_id()
    if len(records) != len(checkpoint.records):
        raise ValueError("Duplicate checkpoint records")
    for record in checkpoint.records:
        entry = entries.get(record.operation_id)
        if (
            not entry
            or record.run_id != checkpoint.run_id
            or record.fingerprint != entry["fingerprint"]
            or record.target != entry["target"]
            or record.operation_type.value != entry["operation_type"]
            or record.before_state != entry["before_state"]
        ):
            raise ValueError("Checkpoint record does not match saved operation")
    if not isinstance(checkpoint.intents, dict) or any(
        key not in entries for key in checkpoint.intents
    ):
        raise ValueError("Invalid checkpoint intents")
    for key, intent in checkpoint.intents.items():
        expected = {
            "fingerprint": entries[key]["fingerprint"],
            "before_state": entries[key]["before_state"],
        }
        if not isinstance(intent, dict) or any(intent.get(k) != v for k, v in expected.items()):
            raise ValueError("Checkpoint intent does not match saved operation")
        if set(intent) - set(expected) not in (set(), {"response"}):
            raise ValueError("Checkpoint intent does not match saved operation")
        if "response" in intent:
            op = OperationType(entries[key]["operation_type"])
            response_key = {
                OperationType.CREATE_DOMAIN: "domainId",
                OperationType.CREATE_TAG: "tagId",
            }.get(op)
            response = intent["response"]
            if (
                response_key is None
                or not isinstance(response, dict)
                or set(response) != {response_key}
                or not isinstance(response[response_key], str)
                or not response[response_key]
            ):
                raise ValueError("Invalid checkpoint creation response")
    return entries, records


def _checked_tags(client):
    tags = client.list_tenant_tags()
    if not isinstance(tags, list) or any(
        not isinstance(tag, dict)
        or not isinstance(tag.get("id"), str)
        or not tag["id"]
        or not isinstance(tag.get("displayName"), str)
        or not tag["displayName"]
        for tag in tags
    ):
        raise ValueError("Tenant tag listing returned invalid evidence")
    return tags


def _check_observation(client, entry, record, domains, tags, response=None):
    op = OperationType(entry["operation_type"])
    target, payload = entry["target"], entry["payload"]
    if op in (OperationType.UPDATE_ITEM, OperationType.APPLY_ITEM_TAGS):
        item = _item(client, target)
        if item["type"] != entry["preconditions"]["itemType"]:
            raise PlanConflict("Item type diverged from the reviewed plan")
        if op == OperationType.UPDATE_ITEM:
            if any(key not in item for key in payload):
                raise ValueError("Get Item did not include all requested fields")
            observed = {key: item[key] for key in payload}
            return ("matches" if observed == payload else "different"), observed
        if "tags" not in item:
            raise ValueError("Get Item did not include tag evidence")
        observed_ids = _tag_ids(item)
        observed = {"tagIds": observed_ids}
        names = [_name(name) for name in payload["tagNames"]]
        if any(name not in tags for name in names):
            return "binding_unresolved", observed
        current_tags = _checked_tags(client)
        if any(
            [tag["id"] for tag in current_tags if _name(tag["displayName"]) == name] != [tags[name]]
            for name in names
        ):
            return "binding_unresolved", observed
        desired = [tags[name] for name in names]
        observed["expectedTagIds"] = desired
        required = set(entry["preconditions"]["tagIds"] + desired)
        return ("matches" if required.issubset(observed_ids) else "different"), observed
    if op in (OperationType.CREATE_DOMAIN, OperationType.CREATE_TAG):
        entities = _domains(client) if op == OperationType.CREATE_DOMAIN else _checked_tags(client)
        name = payload["displayName"]
        if record or response:
            key = "domainId" if op == OperationType.CREATE_DOMAIN else "tagId"
            entity_id = (record.after_state if record else response).get(key)
            if not isinstance(entity_id, str) or not entity_id:
                raise ValueError("Checkpoint lacks the created object identity")
            matches = [
                entity
                for entity in entities
                if entity["id"] == entity_id and entity["displayName"] == name
            ]
            if (
                op == OperationType.CREATE_TAG
                and sum(_name(entity["displayName"]) == _name(name) for entity in entities) != 1
            ):
                return "binding_unresolved", {"expectedId": entity_id}
            return ("matches" if len(matches) == 1 else "different"), {"expectedId": entity_id}
        candidates = [
            {"id": entity["id"], "displayName": entity["displayName"]}
            for entity in entities
            if _name(entity["displayName"]) == _name(name)
        ]
        return ("candidate_found" if candidates else "not_observed"), {"candidates": candidates}
    if op == OperationType.ASSIGN_WORKSPACE_DOMAIN:
        current = _current_domain(client, target["workspaceId"])
        observed = {"domainId": current}
        expected = domains.get(target["purviewDomainId"])
        if not expected:
            return "binding_unresolved", observed
        observed["expectedDomainId"] = expected
        return ("matches" if current == expected else "different"), observed
    raise ValueError(f"Unsupported operation type for check: {op}")


def check_reviewed_plan(client, artifact, store):
    """Inspect saved operations without changing Fabric, the plan, or the checkpoint."""
    data = artifact.to_dict()
    validate_plan(data)
    checkpoint = store.load()
    if checkpoint is None:
        raise ValueError("Checkpoint does not exist")
    _entries, records = _validate_checkpoint(data, checkpoint)
    if str(uuid.UUID(client.get_tenant_id())) != data["tenant_id"]:
        raise ValueError("Authenticated Fabric tenant differs from the saved plan")
    if hasattr(client, "bind_tenant"):
        client.bind_tenant(data["tenant_id"])
    domains = {key: value["id"] for key, value in data["domain_bindings"].items()}
    tags = dict(data["tag_bindings"])
    for record in checkpoint.records:
        if record.operation_type == OperationType.CREATE_DOMAIN:
            domain_id = record.after_state.get("domainId")
            if isinstance(domain_id, str) and domain_id:
                domains[record.target["purviewDomainId"]] = domain_id
        elif record.operation_type == OperationType.CREATE_TAG:
            tag_id = record.after_state.get("tagId")
            if isinstance(tag_id, str) and tag_id:
                tags[_name(record.target["tagName"])] = tag_id
    results = []
    for entry in data["operations"]:
        op_id = entry["operation_id"]
        record = records.get(op_id)
        state = (
            "recorded"
            if record
            else "unresolved" if op_id in checkpoint.intents else "not_attempted"
        )
        result = {
            "operation_id": op_id,
            "operation_type": entry["operation_type"],
            "target": entry["target"],
            "checkpoint_state": state,
            "observation": "not_checked",
            "evidence": {},
        }
        if record:
            result["post_write_verified"] = record.extra.get("post_write_verified") is True
            if record.extra.get("reconciled_from_intent") is True:
                result["attribution"] = record.extra.get("attribution")
        if state != "not_attempted":
            try:
                result["observation"], result["evidence"] = _check_observation(
                    client,
                    entry,
                    record,
                    domains,
                    tags,
                    checkpoint.intents.get(op_id, {}).get("response"),
                )
            except Exception as exc:
                logger.warning("Check read failed for %s: %s", op_id, exc, exc_info=True)
                result["observation"] = "read_error"
                result["error"] = f"{type(exc).__name__}: {exc}"
        results.append(result)
    return {
        "schema_version": 1,
        "run_id": data["run_id"],
        "plan_digest": data["digest"],
        "notice": (
            "Read-only observations do not resolve intents, establish ownership, "
            "or prove that an uncertain write caused the observed state."
        ),
        "results": results,
    }


def _planned_operation(entry):
    operation = PlannedOperation(
        **{k: v for k, v in entry.items() if k not in ("depends_on", "preconditions")}
    )
    operation.operation_type = OperationType(operation.operation_type)
    return operation


def _reconciled_after(entry, evidence):
    op = OperationType(entry["operation_type"])
    if op == OperationType.UPDATE_ITEM:
        return evidence
    if op == OperationType.APPLY_ITEM_TAGS:
        return {"appliedTags": evidence["expectedTagIds"], "observedTagIds": evidence["tagIds"]}
    if op == OperationType.ASSIGN_WORKSPACE_DOMAIN:
        return {"domainId": evidence["domainId"]}
    key = "domainId" if op == OperationType.CREATE_DOMAIN else "tagId"
    return {key: evidence["expectedId"], "displayName": entry["payload"]["displayName"]}


def _apply_bound_operations(client, data, store, dry_run, deadline=None):
    checkpoint = store.load()
    if checkpoint is None:
        checkpoint = store.load_or_create(data["run_id"])
        checkpoint.schema_version = 1
        checkpoint.plan_binding = {k: data[k] for k in ("digest", "tenant_id", "inputs")}
    entries, records = _validate_checkpoint(data, checkpoint)
    domains = {key: value["id"] for key, value in data["domain_bindings"].items()}
    tags = dict(data["tag_bindings"])
    if tags:
        current = {_name(t["displayName"]): t["id"] for t in client.list_tenant_tags()}
        if any(current.get(key) != value for key, value in tags.items()):
            raise PlanConflict("Saved tenant tag definitions diverged")
    if domains:
        current = {d["id"]: d["displayName"] for d in _domains(client)}
        if any(current.get(v["id"]) != v["displayName"] for v in data["domain_bindings"].values()):
            raise PlanConflict("Saved domain definitions diverged")
    for record in checkpoint.records:
        if record.operation_type == OperationType.CREATE_DOMAIN:
            if not record.after_state.get("domainId"):
                raise ValueError("Checkpoint lacks created domain identity")
            domains[record.target["purviewDomainId"]] = record.after_state["domainId"]
        elif record.operation_type == OperationType.CREATE_TAG:
            if not record.after_state.get("tagId"):
                raise ValueError("Checkpoint lacks created tag identity")
            tags[_name(record.target["tagName"])] = record.after_state["tagId"]
    if any(r.operation_type == OperationType.CREATE_TAG for r in checkpoint.records):
        current = {_name(t["displayName"]): t["id"] for t in client.list_tenant_tags()}
        if any(current.get(key) != value for key, value in tags.items()):
            raise PlanConflict("Checkpoint-created tag identity diverged")
    if any(r.operation_type == OperationType.CREATE_DOMAIN for r in checkpoint.records):
        current = {d["id"]: d["displayName"] for d in _domains(client)}
        for record in checkpoint.records:
            if record.operation_type == OperationType.CREATE_DOMAIN:
                if (
                    current.get(record.after_state["domainId"])
                    != entries[record.operation_id]["payload"]["displayName"]
                ):
                    raise PlanConflict("Checkpoint-created domain identity diverged")
    unresolved = set(checkpoint.intents) - set(records)
    observations = {}
    reconciled = set()
    verified = {
        op_id
        for op_id, record in records.items()
        if record.extra.get("post_write_verified") is True
    }
    for op_id in (
        entry["operation_id"] for entry in data["operations"] if entry["operation_id"] in unresolved
    ):
        entry = entries[op_id]
        response = checkpoint.intents[op_id].get("response")
        try:
            observation, evidence = _check_observation(client, entry, None, domains, tags, response)
        except Exception as exc:
            logger.warning("Cannot inspect unresolved intent %s: %s", op_id, exc, exc_info=True)
            observation = "read_error"
        observations[op_id] = observation
        if observation != "matches" or any(dep not in verified for dep in entry["depends_on"]):
            continue
        record = _checkpoint_record_for(
            checkpoint.run_id, _planned_operation(entry), _reconciled_after(entry, evidence)
        )
        record.extra.update(
            post_write_verified=True,
            reconciled_from_intent=True,
            attribution="response_received" if response else "unproven",
        )
        if not dry_run:
            store.record_operation(checkpoint, record)
        records[op_id] = record
        reconciled.add(op_id)
        verified.add(op_id)
        if record.operation_type == OperationType.CREATE_DOMAIN:
            domains[record.target["purviewDomainId"]] = record.after_state["domainId"]
        elif record.operation_type == OperationType.CREATE_TAG:
            tags[_name(record.target["tagName"])] = record.after_state["tagId"]
    unresolved -= reconciled
    if not dry_run and not store.exists():
        store.save(checkpoint)
    results, completed = [], set()
    timed_out = False
    for entry in data["operations"]:
        op_id = entry["operation_id"]
        operation = _planned_operation(entry)
        status, message = OperationStatus.SKIPPED_DRY_RUN, None
        if not dry_run and (timed_out or (deadline is not None and time.monotonic() >= deadline)):
            timed_out = True
            results.append(
                OperationResult(
                    op_id,
                    operation.operation_type,
                    OperationStatus.INDETERMINATE,
                    "Execution time limit reached before this operation; no write attempted",
                    operation.target,
                )
            )
            continue
        if op_id in unresolved:
            status, message = (
                OperationStatus.INDETERMINATE,
                f"Unresolved write intent; observation={observations[op_id]}; "
                "manual reconciliation required, no replay",
            )
        elif any(dep not in completed for dep in entry["depends_on"]):
            status, message = OperationStatus.CONFLICT, "Saved dependency did not complete"
        elif op_id in reconciled:
            completed.add(op_id)
            status = OperationStatus.SKIPPED_DRY_RUN if dry_run else OperationStatus.RECONCILED
            message = (
                "Observed desired state without replay; attribution is not established"
                if records[op_id].extra["attribution"] == "unproven"
                else "Creation response identity and desired state confirmed without replay"
            )
            if dry_run:
                message = f"Would reconcile (no checkpoint changes): {message}"
        elif op_id in records:
            record = records[op_id]
            if record.extra.get("post_write_verified") is not True:
                observed = _verify_after(
                    client, entry, record.after_state, domains, tags, deadline=deadline
                )
                if observed is None:
                    status, message = (
                        OperationStatus.INDETERMINATE,
                        "Existing checkpoint record has no confirmed readback; no replay",
                    )
                else:
                    if not dry_run:
                        record.after_state = observed
                        record.extra["post_write_verified"] = True
                        store.record_operation(checkpoint, record)
                    completed.add(op_id)
                    status = OperationStatus.SKIPPED_NO_CHANGE
            else:
                completed.add(op_id)
                status = OperationStatus.SKIPPED_NO_CHANGE
        elif unresolved:
            status, message = OperationStatus.CONFLICT, "Run blocked by unresolved write intent"
        else:
            try:
                _precondition(client, entry, domains, tags)
            except PlanConflict as exc:
                status, message = OperationStatus.CONFLICT, str(exc)
            except Exception:
                logger.debug("Precondition read failed for %s", op_id, exc_info=True)
                status, message = (
                    OperationStatus.FAILED,
                    "Could not read Fabric preconditions; no write attempted",
                )
            else:
                if dry_run:
                    # Preview symbolic outputs only; never create/resolve new operations.
                    if operation.operation_type == OperationType.CREATE_DOMAIN:
                        domains[operation.target["purviewDomainId"]] = f"preview:{op_id}"
                    elif operation.operation_type == OperationType.CREATE_TAG:
                        tags[_name(operation.payload["displayName"])] = f"preview:{op_id}"
                    completed.add(op_id)
                else:
                    checkpoint.intents[op_id] = {
                        "fingerprint": entry["fingerprint"],
                        "before_state": entry["before_state"],
                    }
                    store.save(checkpoint)  # Must succeed before sending any mutation.
                    try:
                        after = _execute_operation(client, operation, domains, tags)
                        if (
                            operation.operation_type == OperationType.CREATE_DOMAIN
                            and not after.get("domainId")
                        ):
                            raise ValueError("Missing created domain identity")
                        if operation.operation_type == OperationType.CREATE_TAG and not after.get(
                            "tagId"
                        ):
                            raise ValueError("Missing created tag identity")
                        if operation.operation_type in (
                            OperationType.CREATE_DOMAIN,
                            OperationType.CREATE_TAG,
                        ):
                            key = (
                                "domainId"
                                if operation.operation_type == OperationType.CREATE_DOMAIN
                                else "tagId"
                            )
                            if not isinstance(after[key], str):
                                raise ValueError("Invalid created identity")
                            checkpoint.intents[op_id]["response"] = {key: after[key]}
                            store.save(checkpoint)
                        observed = _verify_after(
                            client, entry, after, domains, tags, deadline=deadline
                        )
                        if observed is None:
                            raise ValueError("Fabric did not confirm the requested mutation")
                        record = _checkpoint_record_for(checkpoint.run_id, operation, observed)
                        record.extra["post_write_verified"] = True
                        # Keep the intent even for completed records; record existence resolves it.
                        store.record_operation(checkpoint, record)
                    except Exception:
                        logger.debug("Write outcome uncertain for %s", op_id, exc_info=True)
                        status, message = (
                            OperationStatus.INDETERMINATE,
                            "Write outcome uncertain; manual reconciliation required, no replay",
                        )
                    else:
                        completed.add(op_id)
                        status = OperationStatus.APPLIED
        results.append(
            OperationResult(op_id, operation.operation_type, status, message, operation.target)
        )
    return SyncRunResult(checkpoint.run_id, dry_run, results)
