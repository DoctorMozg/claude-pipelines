from __future__ import annotations

import re
from typing import cast

from execution_redact import redact_text
from execution_state import ExecutionError, Json, Object, Store, obj, strings, text

FAMILY_REPAIR_CAP = 2
FINAL_FIX_RE = re.compile(r"^FX\d+-\d+(?:_|$)")


def _int_field(record: Object, key: str) -> int:
    val = record.get(key, 0)
    return val if isinstance(val, int) and not isinstance(val, bool) else 0


def _unique_append(items: list[str], *additions: str) -> list[str]:
    result = list(items)
    for item in additions:
        cleaned = redact_text(item.strip())
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def ensure_repair_accounting(state: Object) -> Object:
    raw = state.get("repair_accounting")
    acct = obj(raw, "repair_accounting") if isinstance(raw, dict) else {}
    acct.setdefault("lineages", {})
    acct.setdefault("unit_to_lineage", {})
    acct.setdefault("shipments", {})
    state["repair_accounting"] = acct
    return acct


def _ensure_lineage(acct: Object, root_unit: str, shipment: str = "") -> Object:
    lineages = obj(acct.setdefault("lineages", {}), "repair_accounting.lineages")
    unit_map = obj(acct.setdefault("unit_to_lineage", {}), "repair_accounting.unit_to_lineage")
    existing = lineages.get(root_unit)
    if isinstance(existing, dict):
        record = obj(existing)
        if shipment and not record.get("shipment"):
            record["shipment"] = shipment
        unit_map.setdefault(root_unit, root_unit)
        return record

    record = {
        "root_unit": root_unit,
        "shipment": shipment,
        "members": cast(list[Json], [root_unit]),
        "cumulative_repairs": 0,
        "direct_repairs": 0,
        "replan_repairs": 0,
        "replacement_repairs": 0,
        "final_repairs": 0,
        "owner_extensions": 0,
        "failed_reviews": 0,
        "failed_review_rounds": cast(list[Json], []),
        "invalid_evidence_count": 0,
        "invalid_evidence_rounds": cast(list[Json], []),
        "invariant_failures": cast(Object, {}),
        "repair_events": cast(list[Json], []),
        "escalations": cast(list[Json], []),
        "escalation_details": cast(Object, {}),
    }
    lineages[root_unit] = record
    unit_map[root_unit] = root_unit
    return record


def _ensure_shipment_bucket(acct: Object, shipment: str) -> Object:
    shipments = obj(acct.setdefault("shipments", {}), "repair_accounting.shipments")
    key = shipment or "default"
    existing = shipments.get(key)
    if isinstance(existing, dict):
        return obj(existing)
    record: Object = {
        "shipment": key,
        "cumulative_repairs": 0,
        "direct_repairs": 0,
        "replan_repairs": 0,
        "replacement_repairs": 0,
        "final_repairs": 0,
        "owner_extensions": 0,
        "failed_reviews": 0,
        "failed_review_rounds": cast(list[Json], []),
        "invalid_evidence_count": 0,
        "invalid_evidence_rounds": cast(list[Json], []),
        "invariant_failures": cast(Object, {}),
        "escalations": cast(list[Json], []),
        "escalation_details": cast(Object, {}),
    }
    shipments[key] = record
    return record


def _recompute_escalations(bucket: Object) -> list[str]:
    escalations: list[str] = []
    details: Object = {}

    inv_map = obj(bucket.setdefault("invariant_failures", {}), "invariant_failures")
    repeated_invs = sorted(
        inv_id
        for inv_id, val in inv_map.items()
        if isinstance(val, dict) and _int_field(obj(val), "failed_repairs") >= 2
    )
    if repeated_invs:
        escalations.append("reassess_approach")
        details["reassess_approach"] = (
            f"second failed repair of invariant(s) {', '.join(repeated_invs)}: "
            "reassess root cause and approach before retrying"
        )

    failed_reviews = _int_field(bucket, "failed_reviews")
    cumulative_repairs = _int_field(bucket, "cumulative_repairs")
    if failed_reviews >= 3:
        escalations.append("coverage_analysis")
        details["coverage_analysis"] = (
            f"{failed_reviews} failed reviews recorded: run test and acceptance coverage analysis"
        )

    if failed_reviews >= 5 or cumulative_repairs >= 5:
        escalations.append("recommend_decomposition")
        details["recommend_decomposition"] = (
            f"cumulative repairs={cumulative_repairs}, failed reviews={failed_reviews}: "
            "recommend decomposing into smaller bounded units"
        )

    bucket["escalations"] = cast(list[Json], escalations)
    bucket["escalation_details"] = details
    return escalations


def _extract_parent_units(unit: Object) -> list[str]:
    parents: list[str] = []
    for field_name in ("replaces", "repair_of", "target_units"):
        raw = unit.get(field_name)
        if isinstance(raw, str) and raw.strip():
            parents = _unique_append(parents, raw.strip())
        elif isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, str) and entry.strip():
                    parents = _unique_append(parents, entry.strip())
    return parents


def _infer_open_finding_units(state: Object, shipment: str) -> list[str]:
    raw_findings = state.get("findings")
    if not isinstance(raw_findings, dict):
        return []
    found: list[str] = []
    for val in raw_findings.values():
        if not isinstance(val, dict):
            continue
        rec = obj(val)
        if rec.get("lifecycle") not in {"open", "reopened"}:
            continue
        rec_ships = strings(rec.get("shipments", []))
        if shipment and rec_ships and shipment not in rec_ships:
            continue
        for u in strings(rec.get("units", [])):
            found = _unique_append(found, u)
    return found


def resolve_lineage_root(acct: Object, unit_name: str) -> str:
    unit_map = obj(acct.setdefault("unit_to_lineage", {}), "unit_to_lineage")
    visited: set[str] = set()
    curr = unit_name
    while curr not in visited:
        visited.add(curr)
        mapped = unit_map.get(curr)
        if isinstance(mapped, str) and mapped and mapped != curr:
            curr = mapped
        else:
            break
    return curr


def record_repair_merge(
    state: Object,
    dag: Object,
    *,
    unit: Object,
    existing_merge: Object | None,
    new_merge: Object,
    approved: bool,
) -> list[str]:
    _ = dag
    acct = ensure_repair_accounting(state)
    unit_map = obj(acct["unit_to_lineage"], "unit_to_lineage")
    name = text(unit.get("id"))
    shipment = str(unit.get("shipment") or new_merge.get("shipment") or "")
    commit = text(new_merge.get("merge_commit"))
    is_final_fix = bool(FINAL_FIX_RE.match(name)) or unit.get("final_repair") is True

    ship_bucket = _ensure_shipment_bucket(acct, shipment)
    escalations: list[str] = []

    if existing_merge is not None:
        prev_commit = str(existing_merge.get("merge_commit") or "")
        root = resolve_lineage_root(acct, name)
        lineage = _ensure_lineage(acct, root, shipment)
        if prev_commit == commit:
            return _recompute_escalations(lineage)

        spec_changed = existing_merge.get("spec_digest") != new_merge.get("spec_digest")
        repair_kind = "replan" if spec_changed else "direct"
        field_key = "replan_repairs" if spec_changed else "direct_repairs"
        for bucket in (lineage, ship_bucket):
            bucket[field_key] = _int_field(bucket, field_key) + 1
            bucket["cumulative_repairs"] = _int_field(bucket, "cumulative_repairs") + 1
            if approved:
                bucket["owner_extensions"] = _int_field(bucket, "owner_extensions") + 1
        events = list(cast(list[Json], lineage.get("repair_events", [])))
        events.append(
            {
                "unit": name,
                "kind": repair_kind,
                "commit": commit,
                "approved_extension": approved,
            }
        )
        lineage["repair_events"] = events
        # An approved or re-planned repair is the user's call; the next failure re-evaluates.
        if approved or spec_changed:
            lineage["blocked_families"] = cast(list[Json], [])
        _recompute_escalations(ship_bucket)
        return _recompute_escalations(lineage)

    # First merge of `name`: check if it is a replacement or final repair unit
    explicit_parents = _extract_parent_units(unit)
    inferred_parents = (
        _infer_open_finding_units(state, shipment) if is_final_fix and not explicit_parents else []
    )
    parents = explicit_parents or inferred_parents

    if parents:
        roots: list[str] = []
        for parent in parents:
            root = resolve_lineage_root(acct, parent)
            if root not in roots:
                roots.append(root)
        unit_map[name] = roots[0]
        repair_kind = "final" if is_final_fix else "replacement"
        field_key = "final_repairs" if is_final_fix else "replacement_repairs"
        for root in roots:
            lineage = _ensure_lineage(acct, root, shipment)
            lineage["members"] = cast(
                list[Json], _unique_append(strings(lineage.get("members", [])), name)
            )
            lineage[field_key] = _int_field(lineage, field_key) + 1
            lineage["cumulative_repairs"] = _int_field(lineage, "cumulative_repairs") + 1
            if approved:
                lineage["owner_extensions"] = _int_field(lineage, "owner_extensions") + 1
            events = list(cast(list[Json], lineage.get("repair_events", [])))
            events.append(
                {
                    "unit": name,
                    "kind": repair_kind,
                    "commit": commit,
                    "approved_extension": approved,
                }
            )
            lineage["repair_events"] = events
            for esc in _recompute_escalations(lineage):
                if esc not in escalations:
                    escalations.append(esc)
        ship_bucket[field_key] = _int_field(ship_bucket, field_key) + 1
        ship_bucket["cumulative_repairs"] = _int_field(ship_bucket, "cumulative_repairs") + 1
        if approved:
            ship_bucket["owner_extensions"] = _int_field(ship_bucket, "owner_extensions") + 1
        for esc in _recompute_escalations(ship_bucket):
            if esc not in escalations:
                escalations.append(esc)
        return escalations

    lineage = _ensure_lineage(acct, name, shipment)
    if is_final_fix:
        for bucket in (lineage, ship_bucket):
            bucket["final_repairs"] = _int_field(bucket, "final_repairs") + 1
            bucket["cumulative_repairs"] = _int_field(bucket, "cumulative_repairs") + 1
        events = list(cast(list[Json], lineage.get("repair_events", [])))
        events.append(
            {
                "unit": name,
                "kind": "final",
                "commit": commit,
                "approved_extension": approved,
            }
        )
        lineage["repair_events"] = events
        _recompute_escalations(ship_bucket)
    return _recompute_escalations(lineage)


def _extract_failed_invariants(
    state: Object,
    *,
    round_id: str,
    units: list[str],
    evidence: Object | None,
) -> list[str]:
    invariants: list[str] = []
    if evidence is not None:
        for list_key in ("invariant_ids", "failed_invariants"):
            raw_list = evidence.get(list_key)
            if isinstance(raw_list, list):
                for item in raw_list:
                    if isinstance(item, str) and item.strip() and item.strip() != "none":
                        invariants = _unique_append(invariants, item.strip())
        for findings_key in ("blocking", "findings"):
            raw_findings = evidence.get(findings_key)
            if isinstance(raw_findings, list):
                for item in raw_findings:
                    if not isinstance(item, dict):
                        continue
                    f_obj = obj(item)
                    if findings_key == "findings" and f_obj.get("action") == "auto_defer":
                        continue
                    inv = str(f_obj.get("invariant_id") or "").strip()
                    if inv and inv != "none":
                        invariants = _unique_append(invariants, inv)
                    else:
                        fallback = str(
                            f_obj.get("id") or f_obj.get("key") or f_obj.get("class_id") or ""
                        ).strip()
                        if fallback:
                            invariants = _unique_append(invariants, fallback)

    findings_store = state.get("findings")
    if isinstance(findings_store, dict):
        unit_set = set(units)
        for val in findings_store.values():
            if not isinstance(val, dict):
                continue
            rec = obj(val)
            if rec.get("lifecycle") not in {"open", "reopened"}:
                continue
            rec_rounds = strings(rec.get("rounds", []))
            rec_units = set(strings(rec.get("units", [])))
            if round_id in rec_rounds or (not invariants and unit_set and (rec_units & unit_set)):
                inv = str(rec.get("invariant_id") or "").strip()
                if inv and inv != "none":
                    invariants = _unique_append(invariants, inv)
                else:
                    fid = str(rec.get("id") or "").strip()
                    if fid:
                        invariants = _unique_append(invariants, fid)
    return invariants


def _apply_review_failure_to_bucket(
    bucket: Object,
    *,
    round_id: str,
    invariants: list[str],
) -> list[str]:
    rounds = strings(bucket.get("failed_review_rounds", []))
    if round_id not in rounds:
        rounds.append(round_id)
        bucket["failed_review_rounds"] = cast(list[Json], rounds)
        bucket["failed_reviews"] = len(rounds)

    cumulative_repairs = _int_field(bucket, "cumulative_repairs")
    inv_map = obj(bucket.setdefault("invariant_failures", {}), "invariant_failures")
    for inv in invariants:
        existing_val = inv_map.get(inv)
        if isinstance(existing_val, dict):
            entry = obj(existing_val)
            inv_rounds = strings(entry.get("rounds", []))
            if round_id not in inv_rounds:
                last_repairs = _int_field(entry, "last_repairs_at_failure")
                failed_repairs = _int_field(entry, "failed_repairs")
                if cumulative_repairs > last_repairs:
                    failed_repairs += 1
                inv_rounds.append(round_id)
                entry["occurrences"] = len(inv_rounds)
                entry["failed_repairs"] = failed_repairs
                entry["rounds"] = cast(list[Json], inv_rounds)
                entry["last_repairs_at_failure"] = cumulative_repairs
        else:
            inv_map[inv] = {
                "occurrences": 1,
                "failed_repairs": 0,
                "rounds": cast(list[Json], [round_id]),
                "last_repairs_at_failure": cumulative_repairs,
            }

    # Only the families failing in this review count; a clean round lifts the cap.
    bucket["blocked_families"] = cast(
        list[Json],
        sorted(
            inv
            for inv in invariants
            if _int_field(obj(inv_map.get(inv)), "failed_repairs") >= FAMILY_REPAIR_CAP
        ),
    )
    return _recompute_escalations(bucket)


def blocked_families(state: Object, units: list[str]) -> list[str]:
    """Finding families that already failed FAMILY_REPAIR_CAP repairs in the units' lineages."""
    raw_acct = state.get("repair_accounting")
    if not isinstance(raw_acct, dict):
        return []
    acct = obj(raw_acct)
    lineages = obj(acct.get("lineages", {}))
    found: list[str] = []
    for unit_name in units:
        rec = lineages.get(resolve_lineage_root(acct, unit_name))
        if isinstance(rec, dict):
            found = _unique_append(found, *strings(obj(rec).get("blocked_families", [])))
    return found


def record_review_failure(
    state: Object,
    dag: Object,
    *,
    round_id: str,
    shipment: str,
    units: list[str],
    evidence: Object | None = None,
) -> list[str]:
    _ = dag
    acct = ensure_repair_accounting(state)
    invariants = _extract_failed_invariants(
        state, round_id=round_id, units=units, evidence=evidence
    )
    roots: list[str] = []
    for unit_name in units:
        root = resolve_lineage_root(acct, unit_name)
        if root not in roots:
            roots.append(root)

    escalations: list[str] = []
    for root in roots:
        lineage = _ensure_lineage(acct, root, shipment)
        for esc in _apply_review_failure_to_bucket(
            lineage, round_id=round_id, invariants=invariants
        ):
            if esc not in escalations:
                escalations.append(esc)

    if shipment:
        ship_bucket = _ensure_shipment_bucket(acct, shipment)
        for esc in _apply_review_failure_to_bucket(
            ship_bucket, round_id=round_id, invariants=invariants
        ):
            if esc not in escalations:
                escalations.append(esc)
    return escalations


def record_invalid_evidence(
    state: Object,
    dag: Object,
    *,
    round_id: str,
    shipment: str,
    units: list[str],
    reason: str,
) -> list[str]:
    _ = (dag, reason)
    acct = ensure_repair_accounting(state)
    roots: list[str] = []
    for unit_name in units:
        root = resolve_lineage_root(acct, unit_name)
        if root not in roots:
            roots.append(root)

    escalations: list[str] = []
    for root in roots:
        lineage = _ensure_lineage(acct, root, shipment)
        lineage["invalid_evidence_count"] = _int_field(lineage, "invalid_evidence_count") + 1
        lineage["invalid_evidence_rounds"] = cast(
            list[Json],
            _unique_append(strings(lineage.get("invalid_evidence_rounds", [])), round_id),
        )
        for esc in strings(lineage.get("escalations", [])):
            if esc not in escalations:
                escalations.append(esc)

    if shipment:
        ship_bucket = _ensure_shipment_bucket(acct, shipment)
        ship_bucket["invalid_evidence_count"] = (
            _int_field(ship_bucket, "invalid_evidence_count") + 1
        )
        ship_bucket["invalid_evidence_rounds"] = cast(
            list[Json],
            _unique_append(strings(ship_bucket.get("invalid_evidence_rounds", [])), round_id),
        )
        for esc in strings(ship_bucket.get("escalations", [])):
            if esc not in escalations:
                escalations.append(esc)
    return escalations


def current_escalations(state: Object, *, shipment: str, units: list[str]) -> list[str]:
    raw_acct = state.get("repair_accounting")
    if not isinstance(raw_acct, dict):
        return []
    acct = obj(raw_acct)
    lineages = obj(acct.get("lineages", {}))
    shipments = obj(acct.get("shipments", {}))
    escalations: list[str] = []
    for unit_name in units:
        root = resolve_lineage_root(acct, unit_name)
        rec = lineages.get(root)
        if isinstance(rec, dict):
            for esc in strings(obj(rec).get("escalations", [])):
                if esc not in escalations:
                    escalations.append(esc)
    if shipment and isinstance(shipments.get(shipment), dict):
        for esc in strings(obj(shipments[shipment]).get("escalations", [])):
            if esc not in escalations:
                escalations.append(esc)
    return escalations


def repair_status_command(
    store: Store,
    *,
    unit: str | None = None,
    shipment: str | None = None,
) -> Object:
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        acct = ensure_repair_accounting(state)
        if unit is not None:
            root = resolve_lineage_root(acct, unit)
            lineages = obj(acct.get("lineages", {}))
            if root in lineages and isinstance(lineages[root], dict):
                return obj(lineages[root]) | {"queried_unit": unit}
            # Fallback if queried before any repair event was persisted
            merges = obj(state.get("merges", {}))
            existing = merges.get(unit)
            ship = str(obj(existing).get("shipment") or "") if isinstance(existing, dict) else ""
            if not ship:
                try:
                    ship = str(store.unit(unit).get("shipment") or "")
                except ExecutionError:
                    ship = ""
            temp = _ensure_lineage(acct, root, ship)
            return temp | {"queried_unit": unit}
        if shipment is not None:
            return _ensure_shipment_bucket(acct, shipment)
        return acct
