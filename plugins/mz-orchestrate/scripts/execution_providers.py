from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import cast

from execution_redact import redact_text
from execution_state import ExecutionError, Json, Object, Store, obj, strings, text

FALLBACK_SCOPES: dict[str, int] = {
    "run": 1,
    "until_available": 2,
    "shipment": 3,
    "unit": 4,
    "review": 5,
}
FALLBACK_ROLES = frozenset({"workers", "reviews", "merge", "any"})
SEPARATE_CONFIRMATION_APPROVALS = frozenset({"protected_retry", "dag_replan", "shipment_delivery"})


def parse_timestamp(raw: Json, field_name: str) -> float:
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        return float(raw)
    if isinstance(raw, str) and raw.strip():
        cleaned = raw.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(cleaned)
        except ValueError as exc:
            raise ExecutionError(f"invalid ISO-8601 timestamp for {field_name}: {raw}") from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
    raise ExecutionError(f"{field_name} must be an epoch number or ISO-8601 timestamp")


def _resolve_now(request: Object) -> float:
    raw_now = request.get("now")
    if raw_now is None:
        return time.time()
    return parse_timestamp(raw_now, "now")


def provider_fallback_authorize(store: Store, request: Object) -> Object:
    from_provider = redact_text(text(request.get("from_provider"), "from_provider").strip())
    to_target = redact_text(text(request.get("to_target"), "to_target").strip())
    if "/" not in to_target:
        raise ExecutionError("to_target must have shape <providerInstanceId>/<model>")

    scope = text(request.get("scope"), "scope").strip().lower()
    if scope not in FALLBACK_SCOPES:
        raise ExecutionError(f"unsupported fallback scope: {scope}")

    role = str(request.get("role") or "any").strip().lower()
    if role not in FALLBACK_ROLES:
        raise ExecutionError(f"unsupported fallback role: {role}")

    review_id = redact_text(str(request.get("review_id") or "").strip())
    unit_id = redact_text(str(request.get("unit_id") or "").strip())
    shipment_id = redact_text(str(request.get("shipment_id") or "").strip())

    if scope == "review" and not review_id:
        raise ExecutionError("review-scoped fallback requires review_id")
    if scope == "unit" and not unit_id:
        raise ExecutionError("unit-scoped fallback requires unit_id")
    if scope == "shipment" and not shipment_id:
        raise ExecutionError("shipment-scoped fallback requires shipment_id")

    now_epoch = _resolve_now(request)
    raw_expires = request.get("expires_at")
    expires_epoch: float | None = None
    if raw_expires is not None:
        expires_epoch = parse_timestamp(raw_expires, "expires_at")
        if expires_epoch <= now_epoch:
            raise ExecutionError("expires_at must be in the future relative to now")

    authorized_by = redact_text(str(request.get("authorized_by") or "user").strip())
    reason = redact_text(str(request.get("reason") or "quota fallback").strip())

    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        raw_list = state.get("provider_fallbacks")
        fallbacks: list[Json] = list(raw_list) if isinstance(raw_list, list) else []

        auth_id = redact_text(
            str(request.get("id") or f"fallback-{len(fallbacks) + 1:04d}").strip()
        )
        record: Object = {
            "id": auth_id,
            "from_provider": from_provider,
            "to_target": to_target,
            "scope": scope,
            "role": role,
            "review_id": review_id or None,
            "unit_id": unit_id or None,
            "shipment_id": shipment_id or None,
            "authorized_at_epoch": now_epoch,
            "expires_at": raw_expires,
            "expires_at_epoch": expires_epoch,
            "authorized_by": authorized_by,
            "reason": reason,
            "status": "active",
        }
        # Replace existing entry with same ID or append
        replaced = False
        for idx, item in enumerate(fallbacks):
            if isinstance(item, dict) and item.get("id") == auth_id:
                fallbacks[idx] = record
                replaced = True
                break
        if not replaced:
            fallbacks.append(record)
        state["provider_fallbacks"] = fallbacks
        store.save_locked(state)
        return record


def provider_fallback_resolve(store: Store, request: Object) -> Object:
    from_provider = redact_text(text(request.get("from_provider"), "from_provider").strip())
    role = str(request.get("role") or "any").strip().lower()
    if role not in FALLBACK_ROLES:
        raise ExecutionError(f"unsupported fallback role: {role}")

    review_id = str(request.get("review_id") or "").strip()
    unit_id = str(request.get("unit_id") or "").strip()
    shipment_id = str(request.get("shipment_id") or "").strip()
    primary_available = request.get("primary_available")
    if primary_available is not None and not isinstance(primary_available, bool):
        raise ExecutionError("primary_available must be a boolean")
    now_epoch = _resolve_now(request)

    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        raw_list = state.get("provider_fallbacks")
        fallbacks = (
            [obj(item) for item in raw_list if isinstance(item, dict)]
            if isinstance(raw_list, list)
            else []
        )

        expired_ids: list[str] = []
        mutated = False
        for rec in fallbacks:
            exp = rec.get("expires_at_epoch")
            if (
                isinstance(exp, int | float)
                and not isinstance(exp, bool)
                and now_epoch >= float(exp)
            ):
                expired_ids.append(str(rec.get("id") or ""))
                if rec.get("status") == "active":
                    rec["status"] = "expired"
                    mutated = True
            elif (
                primary_available is True
                and rec.get("from_provider") == from_provider
                and rec.get("scope") == "until_available"
                and rec.get("status") == "active"
                and (rec.get("role") in {"any", role} or role == "any")
            ):
                rec["status"] = "completed_primary_available"
                mutated = True

        if mutated:
            state["provider_fallbacks"] = cast(list[Json], fallbacks)
            store.save_locked(state)

        if primary_available is True:
            return {
                "matched": False,
                "target": None,
                "authorization": None,
                "expired_ids": cast(list[Json], expired_ids),
                "action": "use_primary",
                "reason": "primary provider is available",
            }

        candidates: list[tuple[int, int, Object]] = []
        for index, rec in enumerate(fallbacks):
            if rec.get("status") != "active":
                continue
            if rec.get("from_provider") != from_provider:
                continue
            rec_role = str(rec.get("role") or "any")
            if rec_role != "any" and role != "any" and rec_role != role:
                continue
            scope = str(rec.get("scope") or "")
            if scope == "review" and (not review_id or rec.get("review_id") != review_id):
                continue
            if scope == "unit" and (not unit_id or rec.get("unit_id") != unit_id):
                continue
            if scope == "shipment" and (not shipment_id or rec.get("shipment_id") != shipment_id):
                continue
            candidates.append((FALLBACK_SCOPES.get(scope, 0), index, rec))

        if not candidates:
            return {
                "matched": False,
                "target": None,
                "authorization": None,
                "expired_ids": cast(list[Json], expired_ids),
                "action": "wait_or_ask",
                "reason": "no matching active fallback authorization",
            }

        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        winner = candidates[0][2]
        return {
            "matched": True,
            "target": winner["to_target"],
            "authorization": winner,
            "expired_ids": cast(list[Json], expired_ids),
            "action": "use_fallback",
            "reason": f"matched {winner['scope']} fallback authorization {winner['id']}",
        }


def consolidate_gates_command(store: Store, request: Object) -> Object:
    raw_gates = request.get("gates")
    if not isinstance(raw_gates, list):
        raise ExecutionError("gate-consolidate requires a gates array")
    raw_revs = request.get("current_revisions", {})
    current_revs = obj(raw_revs, "current_revisions") if raw_revs is not None else {}
    persist = request.get("persist", True)
    if not isinstance(persist, bool):
        raise ExecutionError("persist must be a boolean")

    stale_gates: list[Object] = []
    grouped: dict[tuple[str, str], list[Object]] = {}
    group_order: list[tuple[str, str]] = []

    for raw_item in raw_gates:
        gate = obj(raw_item, "gate")
        gate_id = redact_text(text(gate.get("id"), "gate.id").strip())
        kind = redact_text(text(gate.get("kind"), "gate.kind").strip())
        revision = redact_text(text(gate.get("revision"), "gate.revision").strip())
        scope_val = str(gate.get("shipment") or gate.get("repo") or "global").strip()
        scope = redact_text(scope_val)
        summary = redact_text(str(gate.get("summary") or gate_id).strip())
        approval_kind = redact_text(str(gate.get("approval_kind") or kind).strip())

        normalized_gate: Object = {
            "id": gate_id,
            "kind": kind,
            "scope": scope,
            "revision": revision,
            "approval_kind": approval_kind,
            "summary": summary,
        }
        for extra_key in ("binding_digest", "candidate_sha256", "approved_sha", "unit"):
            if isinstance(gate.get(extra_key), str) and str(gate[extra_key]).strip():
                normalized_gate[extra_key] = redact_text(str(gate[extra_key]).strip())
        if isinstance(gate.get("options"), list):
            normalized_gate["options"] = cast(
                list[Json], [redact_text(s) for s in strings(gate["options"], "gate.options")]
            )

        expected_rev = current_revs.get(scope)
        if (
            isinstance(expected_rev, str)
            and expected_rev.strip()
            and expected_rev.strip() != revision
        ):
            stale_gates.append(normalized_gate | {"status": "stale_revision"})
            continue

        key = (scope, revision)
        if key not in grouped:
            grouped[key] = []
            group_order.append(key)
        grouped[key].append(normalized_gate)

    batches: list[Object] = []
    for scope, revision in group_order:
        items = grouped[(scope, revision)]
        consolidated_prompts: list[Object] = []
        required_approvals: list[Object] = []
        for item in items:
            app_kind = str(item["approval_kind"])
            separate = app_kind in SEPARATE_CONFIRMATION_APPROVALS
            approval_entry: Object = {
                "gate_id": item["id"],
                "kind": item["kind"],
                "approval_kind": app_kind,
                "revision": revision,
                "summary": item["summary"],
                "separate_confirmation_required": separate,
                "cannot_blanket_approve": separate,
            }
            for bind_key in ("binding_digest", "candidate_sha256", "approved_sha"):
                if bind_key in item:
                    approval_entry[bind_key] = item[bind_key]
            required_approvals.append(approval_entry)
            if not separate:
                consolidated_prompts.append(item)

        batches.append(
            {
                "batch_id": f"{scope}@{revision}",
                "scope": scope,
                "revision": revision,
                "gate_ids": cast(list[Json], [item["id"] for item in items]),
                "gates": cast(list[Json], items),
                "consolidated_prompts": cast(list[Json], consolidated_prompts),
                "required_approvals": cast(list[Json], required_approvals),
            }
        )

    result: Object = {
        "batches": cast(list[Json], batches),
        "stale_gates": cast(list[Json], stale_gates),
        "active_batch_count": len(batches),
    }
    if persist:
        with store.locked():
            dag = store.dag()
            state = store.read(dag)
            state["consolidated_gates"] = result
            store.save_locked(state)
    return result
