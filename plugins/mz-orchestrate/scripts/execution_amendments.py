from __future__ import annotations

import time
from typing import cast

from execution_redact import redact_text
from execution_state import (
    ExecutionError,
    Json,
    Object,
    Store,
    digest,
    obj,
    strings,
    text,
    unit_depths,
)

AMENDMENT_REASONS = (
    "upstream_contract_changed",
    "missing_planned_dependency",
    "ownership_incomplete",
    "acceptance_gap",
    "review_discovery",
    "integration_regression",
    "new_product_requirement",
)

STALE_DETECTION_STAGES = (
    "pre_dispatch",
    "pre_integration",
    "implementation",
    "review",
)


def ensure_reconcile_state(state: Object) -> Object:
    raw = state.get("reconcile")
    rec = obj(raw, "reconcile") if isinstance(raw, dict) else {}
    rec.setdefault("units", {})
    rec.setdefault("cache", {})
    rec.setdefault("resolutions", {})
    rec.setdefault("spec_history", {})
    rec.setdefault("preserved_work", {})
    rec.setdefault("stale_events", [])
    rec.setdefault("refresh_events", [])
    rec.setdefault("invalidated_events", [])
    rec.setdefault("advisories", [])
    rec.setdefault("cache_hits", 0)
    rec.setdefault("cache_misses", 0)
    state["reconcile"] = rec
    return rec


def _amendment_dedup_key(record: Object) -> str:
    identity: Object = {
        "reason": record.get("reason"),
        "revision": record.get("revision"),
        "source": record.get("source"),
        "affected_unit": record.get("affected_unit"),
        "shipment": record.get("shipment"),
        "approval": record.get("approval"),
        "resulting_work": record.get("resulting_work"),
        "non_path": bool(record.get("non_path", False)),
        "decision": record.get("decision") or "",
        "paths": record.get("paths") or [],
        "old_spec_digest": record.get("old_spec_digest") or "",
        "new_spec_digest": record.get("new_spec_digest") or "",
    }
    return digest(identity)


def record_amendment(
    state: Object,
    dag: Object,
    request: Object,
) -> tuple[Object, bool]:
    reason = text(request.get("reason"), "amendment.reason").strip()
    if reason not in AMENDMENT_REASONS:
        raise ExecutionError(f"amendment reason must be one of: {', '.join(AMENDMENT_REASONS)}")
    revision = redact_text(text(request.get("revision"), "amendment.revision").strip())
    source = redact_text(text(request.get("source"), "amendment.source").strip())
    affected_unit = text(request.get("affected_unit"), "amendment.affected_unit").strip()

    raw_units = dag.get("units")
    units_by_id = (
        {
            str(u.get("id")): obj(u)
            for u in raw_units
            if isinstance(u, dict) and isinstance(u.get("id"), str)
        }
        if isinstance(raw_units, list)
        else {}
    )
    if affected_unit not in units_by_id:
        raise ExecutionError(f"unknown affected_unit in amendment: {affected_unit}")

    unit_obj = units_by_id[affected_unit]
    depths = unit_depths(dag)
    computed_depth = depths.get(affected_unit, 0)
    raw_depth = request.get("depth")
    if raw_depth is None:
        depth = computed_depth
    elif isinstance(raw_depth, int) and not isinstance(raw_depth, bool) and raw_depth >= 0:
        depth = raw_depth
    else:
        raise ExecutionError("amendment.depth must be a non-negative integer")

    unit_shipment = text(unit_obj.get("shipment"), f"{affected_unit}.shipment")
    raw_shipment = request.get("shipment")
    if raw_shipment is None:
        shipment = unit_shipment
    else:
        shipment = text(raw_shipment, "amendment.shipment").strip()
        if shipment != unit_shipment:
            raise ExecutionError(
                f"amendment.shipment {shipment} does not match unit shipment {unit_shipment}"
            )

    raw_approval = request.get("approval")
    if isinstance(raw_approval, str) and raw_approval.strip():
        approval: Json = redact_text(raw_approval.strip())
    elif isinstance(raw_approval, dict) and raw_approval:
        approval = {str(k): v for k, v in raw_approval.items()}
    else:
        raise ExecutionError("amendment.approval must be a non-empty string or object")

    raw_work = request.get("resulting_work")
    if isinstance(raw_work, str) and raw_work.strip():
        resulting_work: Json = redact_text(raw_work.strip())
    elif isinstance(raw_work, list) and raw_work:
        resulting_work = [redact_text(s) for s in strings(raw_work, "amendment.resulting_work")]
    elif isinstance(raw_work, dict) and raw_work:
        resulting_work = {str(k): v for k, v in raw_work.items()}
    else:
        raise ExecutionError("amendment.resulting_work must be a non-empty string, list or object")

    raw_paths = request.get("paths")
    paths = (
        sorted({p.strip() for p in strings(raw_paths, "amendment.paths") if p.strip()})
        if raw_paths is not None
        else []
    )
    decision_raw = request.get("decision")
    decision = redact_text(decision_raw.strip()) if isinstance(decision_raw, str) else ""
    non_path_raw = request.get("non_path")
    non_path = bool(non_path_raw) if isinstance(non_path_raw, bool) else (len(paths) == 0)
    summary_raw = request.get("summary")
    summary = redact_text(summary_raw.strip()) if isinstance(summary_raw, str) else ""
    old_dig = str(request.get("old_spec_digest") or "").strip()
    new_dig = str(request.get("new_spec_digest") or "").strip()

    raw_list = state.get("amendments")
    amendments: list[Json] = list(raw_list) if isinstance(raw_list, list) else []

    candidate: Object = {
        "reason": reason,
        "revision": revision,
        "source": source,
        "affected_unit": affected_unit,
        "depth": depth,
        "shipment": shipment,
        "approval": approval,
        "resulting_work": resulting_work,
        "non_path": non_path,
        "paths": cast(list[Json], paths),
    }
    if decision:
        candidate["decision"] = decision
    if summary:
        candidate["summary"] = summary
    if old_dig:
        candidate["old_spec_digest"] = old_dig
    if new_dig:
        candidate["new_spec_digest"] = new_dig

    dedup_key = str(request.get("event_key") or "").strip() or _amendment_dedup_key(candidate)
    for existing_val in amendments:
        if not isinstance(existing_val, dict):
            continue
        existing = obj(existing_val)
        existing_key = str(existing.get("dedup_key") or "") or _amendment_dedup_key(existing)
        if existing_key == dedup_key:
            return existing, True

    amendment_id = str(request.get("id") or "").strip() or f"AMD-{len(amendments) + 1:04d}"
    record: Object = {
        "id": amendment_id,
        **candidate,
        "dedup_key": dedup_key,
        "recorded_at": time.time(),
    }
    amendments.append(record)
    state["amendments"] = amendments
    return record, False


def amendment_record_command(store: Store, request: Object) -> Object:
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        record, deduplicated = record_amendment(state, dag, request)
        if not deduplicated:
            store.save_locked(state)
        return {
            "amendment": record,
            "deduplicated": deduplicated,
            "total_amendments": len(cast(list[Json], state.get("amendments", []))),
        }


def record_stale_detection(
    state: Object,
    *,
    unit: str,
    stage: str,
    reason: str,
    revision: str = "",
    assumption_id: str = "",
    dependency: str = "",
    subject: str = "",
) -> Object:
    if stage not in STALE_DETECTION_STAGES:
        raise ExecutionError(
            f"stale detection stage must be one of {', '.join(STALE_DETECTION_STAGES)}"
        )
    rec = ensure_reconcile_state(state)
    events = list(cast(list[Json], rec.get("stale_events", [])))
    entry: Object = {
        "unit": unit,
        "stage": stage,
        "reason": redact_text(reason),
        "revision": revision,
        "assumption_id": assumption_id,
    }
    dedup = digest(entry)
    if dependency:
        entry["dependency"] = dependency
    if subject:
        entry["subject"] = subject
    for item in events:
        if isinstance(item, dict) and item.get("dedup_key") == dedup:
            return obj(item)
    saved = {**entry, "dedup_key": dedup, "recorded_at": time.time()}
    events.append(saved)
    rec["stale_events"] = events
    return saved


def record_refresh_telemetry(
    state: Object,
    *,
    unit: str,
    duration_seconds: float | None,
    agent_calls: int,
    tokens: int | None,
    old_digest: str = "",
    new_digest: str = "",
    trigger: str = "",
) -> Object:
    rec = ensure_reconcile_state(state)
    events = list(cast(list[Json], rec.get("refresh_events", [])))
    entry: Object = {
        "unit": unit,
        "duration_seconds": round(duration_seconds, 6) if duration_seconds is not None else None,
        "agent_calls": agent_calls,
        "tokens": tokens,
        "old_digest": old_digest,
        "new_digest": new_digest,
        "trigger": redact_text(trigger),
    }
    if old_digest and new_digest:
        dedup = digest({"unit": unit, "old_digest": old_digest, "new_digest": new_digest})
        for item in events:
            if isinstance(item, dict) and item.get("dedup_key") == dedup:
                return obj(item)
        entry["dedup_key"] = dedup
    entry["recorded_at"] = time.time()
    events.append(entry)
    rec["refresh_events"] = events
    return entry


def record_invalidated_effort(
    state: Object,
    *,
    unit: str,
    attempts: int = 1,
    duration_seconds: float | None = None,
    preserved: bool = False,
    revision: str = "",
    reason: str = "",
) -> Object:
    rec = ensure_reconcile_state(state)
    events = list(cast(list[Json], rec.get("invalidated_events", [])))
    core: Object = {
        "unit": unit,
        "attempts": max(attempts, 1),
        "preserved": preserved,
        "revision": revision,
        "reason": redact_text(reason),
    }
    dedup = digest(core)
    for item in events:
        if isinstance(item, dict) and item.get("dedup_key") == dedup:
            return obj(item)
    entry: Object = {
        **core,
        "duration_seconds": duration_seconds,
        "dedup_key": dedup,
        "recorded_at": time.time(),
    }
    events.append(entry)
    rec["invalidated_events"] = events
    return entry
