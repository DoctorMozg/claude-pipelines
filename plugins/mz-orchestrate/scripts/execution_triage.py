from __future__ import annotations

from typing import cast

from execution_findings import maybe_sync_finding_artifacts, reconcile_and_persist_triage
from execution_redact import redact_text
from execution_repairs import (
    current_escalations,
    record_invalid_evidence,
    record_review_failure,
)
from execution_reviews import RAW_VERDICTS, group_review_isolation
from execution_state import ExecutionError, Json, Object, Store, obj, strings, text

TRIAGE_MODES = ("manual", "auto", "resume")
TRIAGE_STAGES = ("grouped", "repair", "shipment")

IMPACT_ALIASES: dict[str, str] = {
    "cosmetic": "cosmetic",
    "nit": "cosmetic",
    "low": "low",
    "minor": "low",
    "p3": "low",
    "moderate": "moderate",
    "medium": "moderate",
    "major": "moderate",
    "p2": "moderate",
    "high": "high",
    "p1": "high",
    "critical": "critical",
    "blocker": "critical",
    "p0": "critical",
}
IMPACT_RANK: dict[str, int] = {
    "cosmetic": 0,
    "low": 1,
    "moderate": 2,
    "high": 3,
    "critical": 4,
}

FREQUENCY_ALIASES: dict[str, str] = {
    "exceptional": "exceptional",
    "rare": "rare",
    "occasional": "occasional",
    "uncommon": "occasional",
    "routine": "routine",
    "common": "routine",
    "ordinary": "routine",
    "always": "routine",
}
FREQUENCY_RANK: dict[str, int] = {
    "exceptional": 0,
    "rare": 1,
    "occasional": 2,
    "routine": 3,
}

MANDATORY_OVERRIDES = frozenset(
    {
        "supported_regression",
        "acceptance_violation",
        "invariant_violation",
        "data_loss",
        "privacy_security_risk",
        "broken_core_workflow",
    }
)

BOUNDED_EXPOSURES = frozenset({"low", "bounded"})
RECOVERABLE_COSTS = frozenset({"easy", "recoverable"})
VALID_EXPOSURES = frozenset({"low", "bounded", "wide", "high", "unknown"})
VALID_RECOVERIES = frozenset({"easy", "recoverable", "costly", "irreversible", "unknown"})

KNOWN_ROLES = frozenset({"code", "design", "size", "final", "test_coverage", "test_craftsmanship"})
SIZE_MANDATE_CATEGORIES = frozenset(
    {
        "explicit_size_limit",
        "responsibility_bloat",
        "architectural_boundary",
        "growth_regression",
    }
)
DESIGN_OUT_OF_ROLE_CATEGORIES = frozenset(
    {
        "style",
        "naming",
        "naming_style",
        "formatting",
        "helper_duplication",
        "optional_simplification",
        "micro_optimization",
    }
)
TEST_CRAFTSMANSHIP_OUT_OF_ROLE_CATEGORIES = frozenset(
    {"production_architecture", "product_scope", "optional_simplification"}
)
ADVISORY_ONLY_CATEGORIES = frozenset(
    {
        "helper_duplication",
        "optional_simplification",
        "style",
        "naming",
        "naming_style",
        "formatting",
    }
)


def normalize_impact(raw: Json) -> str:
    label = text(raw, "finding.impact").strip().lower()
    if label not in IMPACT_ALIASES:
        raise ExecutionError(f"unsupported finding impact: {raw}")
    return IMPACT_ALIASES[label]


def normalize_frequency(raw: Json) -> str:
    label = text(raw, "finding.frequency").strip().lower()
    if label not in FREQUENCY_ALIASES:
        raise ExecutionError(f"unsupported finding frequency: {raw}")
    return FREQUENCY_ALIASES[label]


def normalize_overrides(raw: Json) -> list[str]:
    if raw is None:
        return []
    values = [item.strip().lower() for item in strings(raw, "finding.overrides") if item.strip()]
    unknown = sorted(set(values) - MANDATORY_OVERRIDES)
    if unknown:
        raise ExecutionError(f"unsupported mandatory override: {', '.join(unknown)}")
    return sorted(dict.fromkeys(values))


def evaluate_finding_policy(candidate: Object) -> Object:
    key = redact_text(text(candidate.get("key") or candidate.get("id"), "finding.key").strip())
    location = redact_text(str(candidate.get("location") or key).strip())
    summary = redact_text(str(candidate.get("summary") or candidate.get("finding") or key).strip())
    trigger = redact_text(str(candidate.get("trigger") or "unspecified").strip())
    impact = normalize_impact(candidate.get("impact"))
    frequency = normalize_frequency(candidate.get("frequency"))
    overrides = normalize_overrides(candidate.get("overrides"))
    evidence = redact_text(str(candidate.get("evidence") or "").strip())
    reason = redact_text(str(candidate.get("reason") or "").strip())

    raw_exposure = candidate.get("exposure")
    exposure = str(raw_exposure).strip().lower() if isinstance(raw_exposure, str) else "unknown"
    if exposure not in VALID_EXPOSURES:
        raise ExecutionError(f"unsupported finding exposure: {raw_exposure}")

    raw_recovery = candidate.get("recovery")
    recovery = str(raw_recovery).strip().lower() if isinstance(raw_recovery, str) else "unknown"
    if recovery not in VALID_RECOVERIES:
        raise ExecutionError(f"unsupported finding recovery: {raw_recovery}")

    raw_role = candidate.get("role")
    role = (
        str(raw_role).strip().lower() if isinstance(raw_role, str) and raw_role.strip() else "code"
    )
    if role not in KNOWN_ROLES:
        raise ExecutionError(f"unsupported finding role: {raw_role}")

    raw_cat = candidate.get("category")
    category = str(raw_cat).strip().lower() if isinstance(raw_cat, str) else ""

    if candidate.get("out_of_role") is True:
        out_of_role = True
    elif role == "size":
        out_of_role = category not in SIZE_MANDATE_CATEGORIES
    elif role == "design":
        out_of_role = bool(category) and category in DESIGN_OUT_OF_ROLE_CATEGORIES
    elif role == "test_craftsmanship":
        out_of_role = bool(category) and category in TEST_CRAFTSMANSHIP_OUT_OF_ROLE_CATEGORIES
    else:
        out_of_role = False

    routed_to = "controller_triage" if out_of_role else "role_gate"
    role_mandate_block_allowed = not out_of_role

    assessed = False
    if overrides:
        action = "block"
        effective_severity = "Critical"
        decision_reason = f"mandatory override: {', '.join(overrides)}"
    elif category in ADVISORY_ONLY_CATEGORIES:
        action = "auto_defer"
        effective_severity = "Minor"
        decision_reason = (
            f"routed {role} advisory ({category}) auto-deferred under controller triage"
            + (f": {reason}" if reason else "")
        )
    elif impact in {"cosmetic", "low"}:
        action = "auto_defer"
        effective_severity = "Minor"
        decision_reason = (
            reason or f"{impact} impact/{frequency} frequency auto-deferred under shipment focus"
        )
    elif impact == "moderate" and frequency in {"rare", "exceptional"}:
        action = "auto_defer"
        effective_severity = "Minor"
        decision_reason = (
            reason or f"moderate impact/{frequency} frequency auto-deferred under shipment focus"
        )
    elif (impact == "moderate" and frequency == "occasional") or (
        impact == "high" and frequency == "exceptional"
    ):
        assessed = True
        if (
            exposure in BOUNDED_EXPOSURES
            and recovery in RECOVERABLE_COSTS
            and bool(evidence)
            and bool(reason)
        ):
            action = "auto_defer"
            effective_severity = "Minor"
            decision_reason = (
                f"assessed {impact}/{frequency} ({exposure} exposure, {recovery} recovery): "
                f"{reason}"
            )
        else:
            action = "block"
            effective_severity = "Critical"
            decision_reason = (
                f"assessed {impact}/{frequency} requires repair (exposure={exposure}, "
                f"recovery={recovery})"
            )
    else:
        action = "block"
        effective_severity = "Critical"
        decision_reason = reason or f"{impact} impact/{frequency} frequency blocks delivery"

    evaluated: Object = {
        "key": key,
        "location": location,
        "summary": summary,
        "trigger": trigger,
        "impact": impact,
        "frequency": frequency,
        "overrides": cast(list[Json], overrides),
        "assessed": assessed,
        "exposure": exposure,
        "recovery": recovery,
        "evidence": evidence,
        "reason": decision_reason,
        "action": action,
        "effective_severity": effective_severity,
        "role": role,
        "origin_role": role,
        "out_of_role": out_of_role,
        "routed_to": routed_to,
        "role_mandate_block_allowed": role_mandate_block_allowed,
    }
    if category:
        evaluated["category"] = redact_text(category)
    for optional_key in ("unit", "class_id", "invariant_id", "source"):
        if isinstance(candidate.get(optional_key), str) and str(candidate[optional_key]).strip():
            evaluated[optional_key] = redact_text(str(candidate[optional_key]).strip())
    return evaluated


def evaluate_triage(request: Object, *, default_isolation_required: bool = False) -> Object:
    mode = text(request.get("mode", "manual"), "mode").strip().lower()
    if mode not in TRIAGE_MODES:
        raise ExecutionError(f"unsupported triage mode: {mode}")
    stage = text(request.get("stage", "grouped"), "stage").strip().lower()
    if stage not in TRIAGE_STAGES:
        raise ExecutionError(f"unsupported triage stage: {stage}")

    round_id = redact_text(text(request.get("round", "round-1"), "round").strip())
    shipment = redact_text(str(request.get("shipment") or "").strip())
    units = strings(request.get("units", []), "units")

    raw_verdict_val = request.get("raw_verdict", "PASS")
    if not isinstance(raw_verdict_val, str) or raw_verdict_val not in RAW_VERDICTS:
        raise ExecutionError(f"invalid raw_verdict: {raw_verdict_val}")

    checks_ok = request.get("checks_ok", True)
    if not isinstance(checks_ok, bool):
        raise ExecutionError("checks_ok must be a boolean")
    coverage_complete = request.get("coverage_complete", True)
    if not isinstance(coverage_complete, bool):
        raise ExecutionError("coverage_complete must be a boolean")

    isolation = text(request.get("isolation", "qualified"), "isolation").strip().lower()
    if isolation not in {"qualified", "unqualified", "unavailable"}:
        raise ExecutionError(f"invalid isolation status: {isolation}")

    explicit_iso_req = request.get("isolation_required")
    if explicit_iso_req is not None and not isinstance(explicit_iso_req, bool):
        raise ExecutionError("isolation_required must be a boolean")
    isolation_required = (
        explicit_iso_req if isinstance(explicit_iso_req, bool) else default_isolation_required
    )

    raw_findings = request.get("findings", [])
    if not isinstance(raw_findings, list):
        raise ExecutionError("findings must be an array")

    evaluated_findings: list[Object] = [
        evaluate_finding_policy(obj(item, "finding")) for item in raw_findings
    ]
    blocking = [item for item in evaluated_findings if item["action"] == "block"]
    auto_deferred = [item for item in evaluated_findings if item["action"] == "auto_defer"]

    blocked_reasons: list[str] = []
    if not checks_ok:
        blocked_reasons.append("failed_required_checks")
    if not coverage_complete:
        blocked_reasons.append("incomplete_review_coverage")
    if isolation == "unavailable" or (isolation == "unqualified" and isolation_required):
        blocked_reasons.append("review_isolation_unavailable")
    if raw_verdict_val == "INCOMPLETE":
        blocked_reasons.append("incomplete_review")

    if blocked_reasons:
        verdict = "FAIL"
        disposition = "blocked"
        consumes_gate = True
        consumes_retry = False
        consumes_repair = False
    elif blocking:
        verdict = "FAIL"
        disposition = "repair_required"
        consumes_gate = False
        consumes_retry = False
        consumes_repair = True
    elif auto_deferred:
        verdict = "PASS"
        disposition = "accepted_with_deferrals"
        consumes_gate = False
        consumes_retry = False
        consumes_repair = False
    else:
        verdict = "PASS"
        disposition = "accepted"
        consumes_gate = False
        consumes_retry = False
        consumes_repair = False

    deferred_entries: list[Json] = [
        {
            "key": item["key"],
            "location": item["location"],
            "trigger": item["trigger"],
            "impact": item["impact"],
            "frequency": item["frequency"],
            "reason": item["reason"],
            "by": "triage",
            "round": round_id,
        }
        for item in auto_deferred
    ]

    return {
        "mode": mode,
        "stage": stage,
        "round": round_id,
        "shipment": shipment,
        "units": cast(list[Json], units),
        "raw_verdict": raw_verdict_val,
        "verdict": verdict,
        "disposition": disposition,
        "blocked_reasons": cast(list[Json], blocked_reasons),
        "findings": cast(list[Json], evaluated_findings),
        "blocking": cast(list[Json], blocking),
        "deferred": deferred_entries,
        "consumes_gate": consumes_gate,
        "consumes_retry": consumes_retry,
        "consumes_repair": consumes_repair,
    }


def triage_command(store: Store, request: Object) -> Object:
    stage = str(request.get("stage", "grouped")).strip().lower()
    default_iso = stage in {"grouped", "repair"} and group_review_isolation() == "required"
    persist = request.get("persist", True)
    if not isinstance(persist, bool):
        raise ExecutionError("persist must be a boolean")
    raw_findings = request.get("findings", [])
    raw_candidates = (
        [obj(item, "finding") for item in raw_findings] if isinstance(raw_findings, list) else []
    )
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        evaluated = evaluate_triage(request, default_isolation_required=default_iso)
        if persist and raw_candidates:
            evaluated = reconcile_and_persist_triage(
                state, evaluated, raw_candidates=raw_candidates
            )

        round_id = str(evaluated["round"])
        shipment = str(evaluated.get("shipment") or "")
        units = strings(evaluated.get("units", []))
        if persist:
            if evaluated["disposition"] == "repair_required":
                escalations = record_review_failure(
                    state,
                    dag,
                    round_id=round_id,
                    shipment=shipment,
                    units=units,
                    evidence=evaluated,
                )
            elif evaluated["disposition"] == "blocked":
                escalations = record_invalid_evidence(
                    state,
                    dag,
                    round_id=round_id,
                    shipment=shipment,
                    units=units,
                    reason=",".join(strings(evaluated.get("blocked_reasons", []))),
                )
            else:
                escalations = current_escalations(state, shipment=shipment, units=units)
            store.save_locked(state)
            if raw_candidates or should_sync_empty(store, request):
                synced = maybe_sync_finding_artifacts(store, dag, state, request)
                if synced is not None:
                    evaluated["synced_artifacts"] = synced
        else:
            escalations = current_escalations(state, shipment=shipment, units=units)

        evaluated["escalations"] = cast(list[Json], escalations)
        return evaluated


def should_sync_empty(store: Store, request: Object) -> bool:
    from execution_findings import should_auto_sync

    return should_auto_sync(store, request)
