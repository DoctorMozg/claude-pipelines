from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import cast

from execution_redact import redact_text
from execution_state import ExecutionError, Json, Object, Store, obj, strings, text

LIFECYCLES = frozenset({"open", "auto_deferred", "owner_deferred", "fixed", "reopened", "settled"})
ACTORS = frozenset({"triage", "user", "controller", "system"})
IMPACT_ORDER: dict[str, int] = {
    "cosmetic": 0,
    "low": 1,
    "moderate": 2,
    "high": 3,
    "critical": 4,
}
FREQUENCY_ORDER: dict[str, int] = {
    "exceptional": 0,
    "rare": 1,
    "occasional": 2,
    "routine": 3,
}
EXPOSURE_ORDER: dict[str, int] = {
    "low": 0,
    "bounded": 0,
    "unknown": 1,
    "wide": 2,
    "high": 2,
}
RECOVERY_ORDER: dict[str, int] = {
    "easy": 0,
    "recoverable": 0,
    "unknown": 1,
    "costly": 2,
    "irreversible": 2,
}
LINE_SUFFIX_RE = re.compile(r"(?::\d+)+$")
SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")


def slugify(raw: str) -> str:
    cleaned = SLUG_CLEAN_RE.sub("-", raw.strip().lower()).strip("-")
    return cleaned[:64] or "finding"


def normalize_area(raw_path: str) -> str:
    stripped = LINE_SUFFIX_RE.sub("", raw_path.strip())
    return stripped or "global"


def derive_finding_ids(candidate: Object) -> tuple[str, str, str]:
    raw_key = redact_text(str(candidate.get("key") or candidate.get("id") or "").strip())
    raw_class = redact_text(str(candidate.get("class_id") or "").strip())
    raw_location = redact_text(str(candidate.get("location") or "").strip())
    raw_inv = redact_text(str(candidate.get("invariant_id") or "").strip())
    invariant_id = raw_inv if raw_inv else "none"

    if raw_class:
        class_id = slugify(raw_class)
    elif ":" in raw_key:
        class_id = slugify(raw_key.rsplit(":", 1)[1])
    else:
        class_id = slugify(str(candidate.get("summary") or raw_key or "finding"))

    if ":" in raw_key:
        area = normalize_area(raw_key.rsplit(":", 1)[0])
    elif raw_location:
        area = normalize_area(raw_location)
    else:
        area = "global"

    stable_id = f"{area}:{class_id}"
    return stable_id, class_id, invariant_id


def _find_matching_id(findings: Object, stable_id: str, class_id: str, invariant_id: str) -> str:
    if stable_id in findings:
        return stable_id
    if invariant_id != "none":
        for existing_id, value in findings.items():
            if isinstance(value, dict) and (
                value.get("class_id") == class_id and value.get("invariant_id") == invariant_id
            ):
                return existing_id
    return stable_id


def _unique_append(items: list[str], *additions: str) -> list[str]:
    result = list(items)
    for item in additions:
        cleaned = redact_text(item.strip())
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def reconcile_and_persist_triage(
    state: Object,
    evaluated: Object,
    *,
    raw_candidates: list[Object],
) -> Object:
    findings_store = obj(state.setdefault("findings", {}), "findings")
    round_id = str(evaluated.get("round") or "round-1")
    stage = str(evaluated.get("stage") or "grouped")
    shipment = str(evaluated.get("shipment") or "")
    stage_units = strings(evaluated.get("units", []))
    evaluated_items = [obj(item) for item in cast(list[Json], evaluated.get("findings", []))]

    updated_items: list[Object] = []
    for index, ev in enumerate(evaluated_items):
        raw_cand = raw_candidates[index] if index < len(raw_candidates) else ev
        merged_cand = raw_cand | ev
        stable_id, class_id, invariant_id = derive_finding_ids(merged_cand)
        matched_id = _find_matching_id(findings_store, stable_id, class_id, invariant_id)
        existing_val = findings_store.get(matched_id)
        existing = obj(existing_val) if isinstance(existing_val, dict) else None

        if existing is not None and invariant_id == "none":
            prev_inv = str(existing.get("invariant_id") or "none")
            if prev_inv != "none":
                invariant_id = prev_inv

        new_impact = str(ev["impact"])
        new_freq = str(ev["frequency"])
        new_exposure = str(ev.get("exposure") or "unknown")
        new_recovery = str(ev.get("recovery") or "unknown")
        new_overrides = strings(ev.get("overrides", []))
        action = str(ev["action"])
        reason = redact_text(str(ev.get("reason") or ""))
        source_val = redact_text(
            str(raw_cand.get("source") or ev.get("source") or f"{stage}:{round_id}")
        )
        location_val = redact_text(str(ev.get("location") or matched_id))
        evidence_val = redact_text(str(ev.get("evidence") or "unspecified"))
        trigger_val = redact_text(str(ev.get("trigger") or "unspecified"))
        summary_val = redact_text(str(ev.get("summary") or matched_id))

        reopened_reason: str | None = None
        previous_lifecycle: str | None = None
        if existing is not None:
            old_lifecycle = str(existing.get("lifecycle") or "open")
            old_actor = str(existing.get("actor") or "triage")
            old_impact = str(existing.get("impact") or "low")
            old_freq = str(existing.get("frequency") or "rare")
            old_exposure = str(existing.get("exposure") or "unknown")
            old_recovery = str(existing.get("recovery") or "unknown")
            old_overrides = set(strings(existing.get("overrides", [])))
            added_overrides = sorted(set(new_overrides) - old_overrides)
            higher_impact = IMPACT_ORDER.get(new_impact, 0) > IMPACT_ORDER.get(old_impact, 0)
            higher_freq = FREQUENCY_ORDER.get(new_freq, 0) > FREQUENCY_ORDER.get(old_freq, 0)
            higher_exposure = EXPOSURE_ORDER.get(new_exposure, 1) > EXPOSURE_ORDER.get(
                old_exposure, 1
            )
            higher_recovery = RECOVERY_ORDER.get(new_recovery, 1) > RECOVERY_ORDER.get(
                old_recovery, 1
            )
            explicit_increase = raw_cand.get("increased_risk") is True

            if old_lifecycle == "fixed":
                previous_lifecycle = old_lifecycle
                lifecycle = "reopened"
                actor = "triage"
                action = "block"
                ev["effective_severity"] = "Critical"
                reopened_reason = "regression: finding recurred after fix"
                reason = reopened_reason
            elif old_lifecycle in {"auto_deferred", "owner_deferred", "settled"}:
                risk_increased = (
                    bool(added_overrides)
                    or explicit_increase
                    or (
                        (higher_impact or higher_freq or higher_exposure or higher_recovery)
                        and action == "block"
                    )
                )
                if risk_increased:
                    previous_lifecycle = old_lifecycle
                    lifecycle = "reopened"
                    actor = "triage"
                    action = "block"
                    ev["effective_severity"] = "Critical"
                    if added_overrides:
                        reopened_reason = f"new mandatory override: {', '.join(added_overrides)}"
                    elif higher_exposure or higher_recovery:
                        reopened_reason = (
                            f"worsened assessment ({old_exposure}/{old_recovery} -> "
                            f"{new_exposure}/{new_recovery})"
                        )
                    else:
                        reopened_reason = (
                            f"increased risk ({old_impact}/{old_freq} -> {new_impact}/{new_freq})"
                        )
                    reason = reopened_reason
                elif old_actor == "user" and old_lifecycle in {"owner_deferred", "settled"}:
                    lifecycle = old_lifecycle
                    actor = "user"
                    action = "auto_defer"
                    ev["effective_severity"] = "Minor"
                    reason = str(existing.get("reason") or reason)
                    ev["preserved_user_decision"] = True
                else:
                    lifecycle = old_lifecycle
                    actor = old_actor
                    action = "auto_defer"
                    ev["effective_severity"] = "Minor"
            else:
                # open or reopened
                if action == "auto_defer" and old_lifecycle != "reopened":
                    lifecycle = "auto_deferred"
                    actor = "triage"
                else:
                    lifecycle = old_lifecycle
                    actor = "triage"
                    action = "block"
                    ev["effective_severity"] = "Critical"
        else:
            lifecycle = "open" if action == "block" else "auto_deferred"
            actor = "triage"

        rounds = _unique_append(strings(existing.get("rounds", [])) if existing else [], round_id)
        shipments = _unique_append(
            strings(existing.get("shipments", [])) if existing else [], shipment
        )
        sources = _unique_append(
            strings(existing.get("sources", [])) if existing else [], source_val
        )
        locations = _unique_append(
            strings(existing.get("locations", [])) if existing else [], location_val
        )
        item_unit = str(raw_cand.get("unit") or (stage_units[0] if len(stage_units) == 1 else ""))
        units = _unique_append(
            strings(existing.get("units", [])) if existing else [],
            *([item_unit] if item_unit else stage_units),
        )
        prev_reopened = existing.get("reopened_count") if existing is not None else None
        reopened_count = (
            prev_reopened
            if isinstance(prev_reopened, int) and not isinstance(prev_reopened, bool)
            else 0
        )
        if reopened_reason is not None:
            reopened_count += 1

        stored: Object = {
            "id": matched_id,
            "class_id": class_id,
            "invariant_id": invariant_id,
            "summary": summary_val,
            "location": location_val,
            "locations": cast(list[Json], locations),
            "trigger": trigger_val,
            "impact": new_impact,
            "frequency": new_freq,
            "exposure": new_exposure,
            "recovery": new_recovery,
            "overrides": cast(list[Json], new_overrides),
            "evidence": evidence_val,
            "source": source_val,
            "sources": cast(list[Json], sources),
            "reason": reason,
            "actor": actor,
            "recurrence": len(rounds),
            "rounds": cast(list[Json], rounds),
            "shipments": cast(list[Json], shipments),
            "units": cast(list[Json], units),
            "lifecycle": lifecycle,
            "effective_severity": ev["effective_severity"],
            "reopened_count": reopened_count,
        }
        if existing is not None and "settled_outcome" in existing:
            stored["settled_outcome"] = existing["settled_outcome"]
        if previous_lifecycle is not None:
            stored["previous_lifecycle"] = previous_lifecycle
        elif existing is not None and "previous_lifecycle" in existing:
            stored["previous_lifecycle"] = existing["previous_lifecycle"]
        if reopened_reason is not None:
            stored["reopened_reason"] = reopened_reason
        elif existing is not None and "reopened_reason" in existing:
            stored["reopened_reason"] = existing["reopened_reason"]
        is_out_of_role = raw_cand.get("out_of_role") is True or ev.get("out_of_role") is True
        origin_role = redact_text(
            str(
                ev.get("origin_role")
                or raw_cand.get("origin_role")
                or ev.get("role")
                or raw_cand.get("role")
                or "code"
            )
        )
        stored["origin_role"] = origin_role
        stored["out_of_role"] = is_out_of_role
        stored["routed_to"] = "controller_triage" if is_out_of_role else "role_gate"
        stored["role_mandate_block_allowed"] = not is_out_of_role
        if isinstance(ev.get("category"), str) and str(ev["category"]):
            stored["category"] = redact_text(str(ev["category"]))

        findings_store[matched_id] = stored
        ev_out = ev | {
            "id": matched_id,
            "key": matched_id,
            "class_id": class_id,
            "invariant_id": invariant_id,
            "action": action,
            "reason": reason,
            "actor": actor,
            "lifecycle": lifecycle,
            "recurrence": len(rounds),
            "rounds": cast(list[Json], rounds),
        }
        updated_items.append(ev_out)

    blocking = [item for item in updated_items if item["action"] == "block"]
    non_blocking = [item for item in updated_items if item["action"] == "auto_defer"]
    blocked_reasons = strings(evaluated.get("blocked_reasons", []))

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
    elif non_blocking:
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
            "key": item["id"],
            "class_id": item["class_id"],
            "invariant_id": item["invariant_id"],
            "location": item["location"],
            "trigger": item["trigger"],
            "impact": item["impact"],
            "frequency": item["frequency"],
            "reason": item["reason"],
            "by": item["actor"],
            "round": round_id,
        }
        for item in non_blocking
    ]

    return evaluated | {
        "verdict": verdict,
        "disposition": disposition,
        "findings": cast(list[Json], updated_items),
        "blocking": cast(list[Json], blocking),
        "deferred": deferred_entries,
        "consumes_gate": consumes_gate,
        "consumes_retry": consumes_retry,
        "consumes_repair": consumes_repair,
    }


def record_user_deferrals(
    state: Object,
    *,
    group_id: str,
    shipment: str,
    units: list[str],
    deferred: list[Json],
) -> None:
    findings_store = obj(state.setdefault("findings", {}), "findings")
    for raw_val in deferred:
        item = obj(raw_val, "deferred finding")
        stable_id, class_id, invariant_id = derive_finding_ids(item)
        matched_id = _find_matching_id(findings_store, stable_id, class_id, invariant_id)
        existing_val = findings_store.get(matched_id)
        existing = obj(existing_val) if isinstance(existing_val, dict) else None

        reason = redact_text(text(item.get("reason"), "deferred.reason").strip())
        location = redact_text(
            str(
                item.get("location")
                or (existing.get("location") if existing else None)
                or matched_id.rsplit(":", 1)[0]
            )
        )
        trigger = redact_text(
            str(
                item.get("trigger")
                or (existing.get("trigger") if existing else None)
                or "user-deferred review finding"
            )
        )
        impact = str(
            item.get("impact") or (existing.get("impact") if existing else None) or "moderate"
        )
        frequency = str(
            item.get("frequency")
            or (existing.get("frequency") if existing else None)
            or "occasional"
        )
        evidence = redact_text(
            str(
                item.get("evidence")
                or (existing.get("evidence") if existing else None)
                or f"deferred at {group_id}"
            )
        )
        summary = redact_text(
            str(
                item.get("summary")
                or item.get("finding")
                or (existing.get("summary") if existing else None)
                or matched_id
            )
        )
        source = f"review-defer:{group_id}"
        rounds = _unique_append(strings(existing.get("rounds", [])) if existing else [], group_id)
        shipments = _unique_append(
            strings(existing.get("shipments", [])) if existing else [], shipment
        )
        sources = _unique_append(strings(existing.get("sources", [])) if existing else [], source)
        locations = _unique_append(
            strings(existing.get("locations", [])) if existing else [], location
        )
        merged_units = _unique_append(
            strings(existing.get("units", [])) if existing else [], *units
        )
        if existing is not None and invariant_id == "none":
            invariant_id = str(existing.get("invariant_id") or "none")

        record: Object = {
            "id": matched_id,
            "class_id": class_id,
            "invariant_id": invariant_id,
            "summary": summary,
            "location": location,
            "locations": cast(list[Json], locations),
            "trigger": trigger,
            "impact": impact,
            "frequency": frequency,
            "exposure": str(
                item.get("exposure")
                or (existing.get("exposure") if existing else None)
                or "unknown"
            ),
            "recovery": str(
                item.get("recovery")
                or (existing.get("recovery") if existing else None)
                or "unknown"
            ),
            "overrides": existing.get("overrides", []) if existing else [],
            "evidence": evidence,
            "source": source,
            "sources": cast(list[Json], sources),
            "reason": reason,
            "actor": "user",
            "recurrence": len(rounds),
            "rounds": cast(list[Json], rounds),
            "shipments": cast(list[Json], shipments),
            "units": cast(list[Json], merged_units),
            "lifecycle": "owner_deferred",
            "effective_severity": "Minor",
            "reopened_count": existing.get("reopened_count", 0) if existing else 0,
        }
        findings_store[matched_id] = record


def upsert_findings_command(store: Store, request: Object) -> Object:
    raw_items = request.get("findings")
    if not isinstance(raw_items, list) or not raw_items:
        raise ExecutionError("findings-upsert requires a nonempty findings array")
    round_id = redact_text(str(request.get("round") or "manual"))
    shipment = redact_text(str(request.get("shipment") or ""))
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        findings_store = obj(state.setdefault("findings", {}), "findings")
        updated_ids: list[Json] = []
        for raw_val in raw_items:
            cand = obj(raw_val, "finding")
            stable_id, class_id, invariant_id = derive_finding_ids(cand)
            matched_id = _find_matching_id(findings_store, stable_id, class_id, invariant_id)
            existing_val = findings_store.get(matched_id)
            existing = obj(existing_val) if isinstance(existing_val, dict) else None

            lifecycle = str(
                cand.get("lifecycle") or (existing.get("lifecycle") if existing else None) or "open"
            )
            if lifecycle not in LIFECYCLES:
                raise ExecutionError(f"unsupported finding lifecycle: {lifecycle}")
            actor = str(
                cand.get("actor") or (existing.get("actor") if existing else None) or "controller"
            )
            if actor not in ACTORS:
                raise ExecutionError(f"unsupported finding actor: {actor}")

            location = redact_text(
                str(
                    cand.get("location")
                    or (existing.get("location") if existing else None)
                    or matched_id
                )
            )
            trigger = redact_text(
                str(
                    cand.get("trigger")
                    or (existing.get("trigger") if existing else None)
                    or "unspecified"
                )
            )
            impact = str(
                cand.get("impact") or (existing.get("impact") if existing else None) or "low"
            )
            frequency = str(
                cand.get("frequency") or (existing.get("frequency") if existing else None) or "rare"
            )
            evidence = redact_text(
                str(
                    cand.get("evidence")
                    or (existing.get("evidence") if existing else None)
                    or "unspecified"
                )
            )
            source = redact_text(
                str(
                    cand.get("source") or (existing.get("source") if existing else None) or round_id
                )
            )
            reason = redact_text(
                str(
                    cand.get("reason")
                    or (existing.get("reason") if existing else None)
                    or lifecycle
                )
            )
            summary = redact_text(
                str(
                    cand.get("summary")
                    or cand.get("finding")
                    or (existing.get("summary") if existing else None)
                    or matched_id
                )
            )
            rounds = _unique_append(
                strings(existing.get("rounds", [])) if existing else [], round_id
            )
            shipments = _unique_append(
                strings(existing.get("shipments", [])) if existing else [],
                str(cand.get("shipment") or shipment),
            )
            sources = _unique_append(
                strings(existing.get("sources", [])) if existing else [], source
            )
            locations = _unique_append(
                strings(existing.get("locations", [])) if existing else [], location
            )
            units = _unique_append(
                strings(existing.get("units", [])) if existing else [],
                *strings(cand.get("units", [])),
            )
            if existing is not None and invariant_id == "none":
                invariant_id = str(existing.get("invariant_id") or "none")

            record: Object = {
                "id": matched_id,
                "class_id": class_id,
                "invariant_id": invariant_id,
                "summary": summary,
                "location": location,
                "locations": cast(list[Json], locations),
                "trigger": trigger,
                "impact": impact,
                "frequency": frequency,
                "exposure": str(
                    cand.get("exposure")
                    or (existing.get("exposure") if existing else None)
                    or "unknown"
                ),
                "recovery": str(
                    cand.get("recovery")
                    or (existing.get("recovery") if existing else None)
                    or "unknown"
                ),
                "overrides": cand.get(
                    "overrides", existing.get("overrides", []) if existing else []
                ),
                "evidence": evidence,
                "source": source,
                "sources": cast(list[Json], sources),
                "reason": reason,
                "actor": actor,
                "recurrence": len(rounds),
                "rounds": cast(list[Json], rounds),
                "shipments": cast(list[Json], shipments),
                "units": cast(list[Json], units),
                "lifecycle": lifecycle,
                "effective_severity": (
                    "Critical" if lifecycle in {"open", "reopened"} else "Minor"
                ),
                "reopened_count": existing.get("reopened_count", 0) if existing else 0,
            }
            if isinstance(cand.get("settled_outcome"), str):
                record["settled_outcome"] = redact_text(str(cand["settled_outcome"]))
            findings_store[matched_id] = record
            updated_ids.append(matched_id)
        store.save_locked(state)
        maybe_sync_finding_artifacts(store, dag, state, request)
    return {"updated": updated_ids, "total_findings": len(findings_store)}


def should_auto_sync(store: Store, request: Object) -> bool:
    if request.get("sync_reports") is True:
        return True
    if request.get("sync_reports") is False:
        return False
    if "task_dir" in request or "project_root" in request:
        return True
    resolved = store.state_path.resolve()
    return (
        len(resolved.parents) >= 3
        and resolved.parent.parent.name == "task"
        and resolved.parent.parent.parent.name == ".mz"
    )


def _format_deferred_bullet(record: Object) -> str:
    by = "user" if record.get("actor") == "user" else "triage"
    rounds = ",".join(strings(record.get("rounds", []))) or "unknown"
    ships = ",".join(strings(record.get("shipments", []))) or "none"
    return redact_text(
        f"- id: {record['id']} | class: {record['class_id']} | "
        f"invariant: {record.get('invariant_id', 'none')} | location: {record['location']} | "
        f"trigger: {record['trigger']} | impact: {record['impact']} | "
        f"frequency: {record['frequency']} | by: {by} | reason: {record['reason']} | "
        f"evidence: {record['evidence']} | source: {record['source']} | "
        f"recurrence: {record['recurrence']} | round: {rounds} | "
        f"shipments: {ships} | lifecycle: {record['lifecycle']}"
    )


def _render_deferred_sections(deferred_records: list[Object]) -> str:
    if not deferred_records:
        return "None.\n"
    by_class: dict[str, list[Object]] = {}
    for rec in sorted(deferred_records, key=lambda r: (str(r.get("class_id")), str(r.get("id")))):
        by_class.setdefault(str(rec["class_id"]), []).append(rec)
    lines: list[str] = []
    for class_id, items in by_class.items():
        lines.append(f"### `{class_id}`")
        lines.append("")
        for item in items:
            lines.append(_format_deferred_bullet(item))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _update_repo_deferred(
    repo_deferred_path: Path, task_name: str, deferred_records: list[Object]
) -> None:
    existing_text = (
        repo_deferred_path.read_text(encoding="utf-8") if repo_deferred_path.is_file() else ""
    )
    block_re = re.compile(
        r"<!-- BEGIN TASK ([^\s>]+) -->\n(.*?)<!-- END TASK \1 -->\n?",
        re.DOTALL,
    )
    blocks: dict[str, str] = {
        match.group(1): match.group(2).rstrip() + "\n" for match in block_re.finditer(existing_text)
    }
    if deferred_records:
        bullets = "\n".join(_format_deferred_bullet(r) for r in deferred_records)
        blocks[task_name] = f"## Task `{task_name}`\n\n{bullets}\n"
    else:
        blocks.pop(task_name, None)

    out_lines = ["# Repository Deferred Findings", ""]
    if not blocks:
        out_lines.append("None.")
    else:
        for name in sorted(blocks):
            out_lines.append(f"<!-- BEGIN TASK {name} -->")
            out_lines.append(blocks[name].rstrip())
            out_lines.append(f"<!-- END TASK {name} -->")
            out_lines.append("")
    _atomic_write_text(repo_deferred_path, "\n".join(out_lines).rstrip() + "\n")


def _align_settled_ledger(settled_path: Path, findings_store: Object) -> None:
    existing_text = settled_path.read_text(encoding="utf-8") if settled_path.is_file() else ""
    entry_re = re.compile(
        r"^- key:\s*(?P<key>\S+)\s*$"
        r"(?:\n  [^\n]*)*?"
        r"\n  outcome:\s*(?P<outcome>\S+)\s*$"
        r"(?:\n  [^\n]*)*?"
        r"\n  round:\s*(?P<round>.+?)\s*$",
        re.MULTILINE,
    )
    recorded_states: dict[str, tuple[str, str]] = {}
    for match in entry_re.finditer(existing_text):
        recorded_states[match.group("key")] = (
            match.group("outcome").strip(),
            match.group("round").strip(),
        )

    appended: list[str] = []
    for fid in sorted(findings_store):
        rec = obj(findings_store[fid])
        lifecycle = str(rec.get("lifecycle") or "open")
        rounds = strings(rec.get("rounds", []))
        latest_round = rounds[-1] if rounds else "round-1"
        first_round = rounds[0] if rounds else "round-1"
        summary = redact_text(str(rec.get("summary") or fid)).replace("\n", " ")
        reason = redact_text(str(rec.get("reason") or lifecycle)).replace("\n", " ")
        prev = recorded_states.get(fid)

        if lifecycle in {"auto_deferred", "owner_deferred"}:
            if prev is None or prev[0] == "reopened":
                appended.append(
                    f"- key: {fid}\n"
                    f"  finding: {summary}\n"
                    "  outcome: downgraded\n"
                    "  severity: Minor\n"
                    f"  reason: {reason}\n"
                    f"  round: {latest_round if prev else first_round}\n"
                )
        elif lifecycle == "settled":
            settled_outcome = str(rec.get("settled_outcome") or "defended")
            if settled_outcome not in {"defended", "intended", "out-of-scope", "downgraded"}:
                settled_outcome = "defended"
            if prev is None or prev[0] == "reopened":
                severity_line = "  severity: Minor\n" if settled_outcome == "downgraded" else ""
                appended.append(
                    f"- key: {fid}\n"
                    f"  finding: {summary}\n"
                    f"  outcome: {settled_outcome}\n"
                    f"{severity_line}"
                    f"  reason: {reason}\n"
                    f"  round: {latest_round if prev else first_round}\n"
                )
        elif lifecycle == "reopened" and prev is not None and prev[0] != "reopened":
            appended.append(
                f"- key: {fid}\n"
                f"  finding: {summary}\n"
                "  outcome: reopened\n"
                "  severity: Critical\n"
                f"  reason: {reason}\n"
                f"  round: {latest_round}\n"
            )

    if not appended:
        if not settled_path.exists() and any(
            obj(v).get("lifecycle") in {"auto_deferred", "owner_deferred", "settled"}
            for v in findings_store.values()
            if isinstance(v, dict)
        ):
            settled_path.parent.mkdir(parents=True, exist_ok=True)
            settled_path.write_text("", encoding="utf-8")
        return

    prefix = existing_text
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if prefix and not prefix.endswith("\n\n"):
        prefix += "\n"
    _atomic_write_text(settled_path, prefix + "\n".join(appended))


def sync_finding_artifacts(
    store: Store,
    dag: Object,
    state: Object,
    *,
    task_dir: Path | None = None,
    project_root: Path | None = None,
) -> Object:
    resolved_task_dir = (task_dir or store.state_path.resolve().parent).resolve()
    raw_project = dag.get("project")
    if project_root is not None:
        resolved_project = project_root.resolve()
    elif (
        len(resolved_task_dir.parents) >= 2
        and resolved_task_dir.parent.name == "task"
        and resolved_task_dir.parent.parent.name == ".mz"
    ):
        resolved_project = resolved_task_dir.parent.parent.parent.resolve()
    elif isinstance(raw_project, str) and raw_project:
        resolved_project = Path(raw_project).resolve()
    else:
        resolved_project = resolved_task_dir

    task_name = redact_text(str(dag.get("task") or resolved_task_dir.name))
    findings_store = obj(state.get("findings", {}), "findings")
    deferred_records = [
        obj(val)
        for val in findings_store.values()
        if isinstance(val, dict) and val.get("lifecycle") in {"auto_deferred", "owner_deferred"}
    ]
    deferred_records.sort(key=lambda r: (str(r.get("class_id")), str(r.get("id"))))
    body = _render_deferred_sections(deferred_records)

    task_deferred_path = resolved_task_dir / "deferred.md"
    _atomic_write_text(task_deferred_path, f"# Deferred findings\n\n{body}")

    settled_path = resolved_task_dir / "settled.md"
    _align_settled_ledger(settled_path, findings_store)

    reports_dir = resolved_project / ".mz" / "reports"
    task_report_deferred = reports_dir / f"{task_name}_deferred.md"
    repo_deferred = reports_dir / "deferred.md"
    _atomic_write_text(task_report_deferred, f"# Deferred findings: {task_name}\n\n{body}")
    _update_repo_deferred(repo_deferred, task_name, deferred_records)

    return {
        "task_deferred": str(task_deferred_path),
        "report_deferred": str(task_report_deferred),
        "repo_deferred": str(repo_deferred),
        "settled": str(settled_path),
        "deferred_count": len(deferred_records),
    }


def maybe_sync_finding_artifacts(
    store: Store, dag: Object, state: Object, request: Object
) -> Object | None:
    if not should_auto_sync(store, request):
        return None
    raw_td = request.get("task_dir")
    raw_pr = request.get("project_root")
    td = Path(str(raw_td)) if isinstance(raw_td, str) and raw_td else None
    pr = Path(str(raw_pr)) if isinstance(raw_pr, str) and raw_pr else None
    return sync_finding_artifacts(store, dag, state, task_dir=td, project_root=pr)


def findings_sync_command(
    store: Store,
    *,
    task_dir: Path | None = None,
    project_root: Path | None = None,
) -> Object:
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        return sync_finding_artifacts(
            store, dag, state, task_dir=task_dir, project_root=project_root
        )
