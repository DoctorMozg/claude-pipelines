from __future__ import annotations

import math
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from execution_amendments import AMENDMENT_REASONS
from execution_budget import compute_budget_rollup_and_critical_path
from execution_redact import redact_text
from execution_reviews import classify_group_record
from execution_state import Json, Object, Store

OPEN_UNIT_STATUSES = ("pending", "running")
FINISHED_UNIT_STATUSES = ("done", "merged")


def fmt_hm(seconds: float) -> str:
    minutes = int(max(seconds, 0) // 60)
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h{minutes % 60:02d}m"


def fmt_compact_seconds(seconds: float) -> str:
    whole = round(max(seconds, 0.0))
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        rem = whole % 60
        return f"{whole // 60}m{rem:02d}s" if rem else f"{whole // 60}m"
    return f"{whole // 3600}h{(whole % 3600) // 60:02d}m"


def parse_state_waiting(state_text: str) -> tuple[list[str], list[str]]:
    if not state_text:
        return [], []
    awaiting_gates: list[str] = []
    quota_waits: list[str] = []
    in_what_remains = False
    for line in state_text.splitlines():
        if re.match(r"^what_remains:\s*(?:\[\s*\])?\s*$", line):
            in_what_remains = "[" not in line
            continue
        if in_what_remains:
            item_match = re.match(r"^\s*-\s+(.+?)\s*$", line)
            if item_match:
                item = redact_text(item_match.group(1))
                lowered = item.lower()
                if "awaiting approval" in lowered or "gate" in lowered:
                    awaiting_gates.append(item)
                elif lowered.startswith("quota:"):
                    quota_waits.append(item)
                continue
            if line.strip() and not line.startswith(" "):
                in_what_remains = False
    return awaiting_gates, quota_waits


def _open_waves(units: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    open_units = [u for u in units if str(u.get("status") or "pending") in OPEN_UNIT_STATUSES]
    open_ids = {str(u.get("id")) for u in open_units}
    levels: dict[str, int] = {}
    while True:
        free: list[Mapping[str, Any]] = []
        for u in open_units:
            uid = str(u.get("id"))
            if uid in levels:
                continue
            raw_deps = u.get("depends_on")
            deps = [str(d) for d in raw_deps] if isinstance(raw_deps, list) else []
            if all(d in levels or d not in open_ids for d in deps):
                free.append(u)
        if not free:
            return levels
        fresh: dict[str, int] = {}
        for u in free:
            uid = str(u.get("id"))
            raw_deps = u.get("depends_on")
            deps = [str(d) for d in raw_deps] if isinstance(raw_deps, list) else []
            fresh[uid] = 1 + max((levels.get(d, 0) for d in deps), default=0)
        levels.update(fresh)


def _schedule_eta(
    open_units: Sequence[Mapping[str, Any]],
    waves: dict[str, int],
    *,
    left_waves: int,
    workers: int,
    now: int,
    fixed_duration: int | None,
    fallback_seconds: int,
) -> int:
    def unit_dur(u: Mapping[str, Any]) -> int:
        if fixed_duration is not None:
            return fixed_duration
        est = u.get("estimate_minutes")
        if isinstance(est, int | float) and not isinstance(est, bool) and est > 0:
            return int(est * 60)
        return fallback_seconds

    total = 0
    for wave in range(1, left_waves + 1):
        members = [u for u in open_units if waves.get(str(u.get("id"))) == wave]
        parallel = [unit_dur(u) for u in members if u.get("exclusive") is not True]
        alone = sum(unit_dur(u) for u in members if u.get("exclusive") is True)
        rounds = (len(parallel) + workers - 1) // workers
        total += rounds * max(parallel, default=0) + alone

    running = [u for u in open_units if str(u.get("status") or "pending") == "running"]
    spent_in_round = 0
    if running:
        durs = [unit_dur(u) for u in running]
        rests: list[int] = []
        for d, u in zip(durs, running, strict=True):
            sa = u.get("started_at")
            started_int = (
                int(sa) if isinstance(sa, int | float) and not isinstance(sa, bool) else now
            )
            rests.append(max(d - (now - started_int), 0))
        spent_in_round = max(durs) - max(rests)
    return max(total - spent_in_round, 0)


def compute_eta_summary(
    units: Sequence[Mapping[str, Any]],
    *,
    deadline_minutes: int,
    workers: int,
    now: int,
) -> dict[str, Any]:
    waves = _open_waves(units)
    left_waves = max(waves.values(), default=0)
    open_units = [u for u in units if str(u.get("status") or "pending") in OPEN_UNIT_STATUSES]
    took = sorted(
        int(float(u["ended_at"]) - float(u["started_at"]))
        for u in units
        if str(u.get("status") or "pending") in FINISHED_UNIT_STATUSES
        and isinstance(u.get("started_at"), int | float)
        and not isinstance(u.get("started_at"), bool)
        and isinstance(u.get("ended_at"), int | float)
        and not isinstance(u.get("ended_at"), bool)
        and float(u["ended_at"]) >= float(u["started_at"])
    )
    fallback_seconds = deadline_minutes * 60
    avg_dur = int(sum(took) / len(took)) if took else None
    point_eta = _schedule_eta(
        open_units,
        waves,
        left_waves=left_waves,
        workers=workers,
        now=now,
        fixed_duration=avg_dur,
        fallback_seconds=fallback_seconds,
    )

    spent = 0
    for u in units:
        started, ended = u.get("started_at"), u.get("ended_at")
        if (
            isinstance(started, int | float)
            and not isinstance(started, bool)
            and isinstance(ended, int | float)
            and not isinstance(ended, bool)
        ):
            spent += max(int(float(ended) - float(started)), 0)
        elif (
            isinstance(started, int | float)
            and not isinstance(started, bool)
            and str(u.get("status") or "pending") == "running"
        ):
            spent += max(now - int(float(started)), 0)

    range_available = False
    low_eta = point_eta
    high_eta = point_eta
    if left_waves > 0 and len(took) >= 2 and took[0] < took[-1]:
        low_idx = max(0, math.floor(0.25 * (len(took) - 1)))
        high_idx = min(len(took) - 1, math.ceil(0.75 * (len(took) - 1)))
        low_dur = took[low_idx]
        high_dur = took[high_idx]
        if low_dur < high_dur:
            low_eta = _schedule_eta(
                open_units,
                waves,
                left_waves=left_waves,
                workers=workers,
                now=now,
                fixed_duration=low_dur,
                fallback_seconds=fallback_seconds,
            )
            high_eta = _schedule_eta(
                open_units,
                waves,
                left_waves=left_waves,
                workers=workers,
                now=now,
                fixed_duration=high_dur,
                fallback_seconds=fallback_seconds,
            )
            if low_eta < high_eta:
                range_available = True

    if left_waves == 0:
        label = "0m"
    elif range_available and fmt_hm(low_eta) != fmt_hm(high_eta):
        label = f"{fmt_hm(low_eta)}-{fmt_hm(high_eta)}"
    else:
        label = fmt_hm(point_eta)

    if took:
        basis = f"a unit has taken {fmt_hm(avg_dur or 0)} on average over {len(took)}"
    elif any(
        not (
            isinstance(u.get("estimate_minutes"), int | float)
            and not isinstance(u.get("estimate_minutes"), bool)
        )
        for u in open_units
    ):
        basis = (
            "no unit has finished yet, so the estimates, "
            f"{fmt_hm(fallback_seconds)} for a unit without one"
        )
    else:
        basis = "no unit has finished yet, so the estimates"

    return {
        "spent_seconds": spent,
        "point_seconds": point_eta,
        "low_seconds": low_eta,
        "high_seconds": high_eta,
        "range_available": range_available,
        "left_waves": left_waves,
        "label": label,
        "basis": basis,
    }


def _compute_unit_depths(units: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    depths = {str(u.get("id")): 0 for u in units if isinstance(u.get("id"), str)}
    for _ in range(len(units)):
        changed = False
        for u in units:
            uid = str(u.get("id"))
            if uid not in depths:
                continue
            raw_deps = u.get("depends_on")
            deps = [str(d) for d in raw_deps] if isinstance(raw_deps, list) else []
            for dep in deps:
                if dep in depths and depths[dep] + 1 > depths[uid]:
                    depths[uid] = depths[dep] + 1
                    changed = True
        if not changed:
            break
    return depths


def _compute_adaptive_metrics(
    units: Sequence[Mapping[str, Any]],
    exec_map: Mapping[str, Any],
    *,
    merges: dict[str, dict[str, Any]],
    groups: dict[str, dict[str, Any]],
    unit_round_counts: dict[str, int],
) -> tuple[Object, str]:
    depths = _compute_unit_depths(units)
    raw_reconcile = exec_map.get("reconcile")
    has_reconcile = isinstance(raw_reconcile, Mapping)
    reconcile: Mapping[str, Any] = raw_reconcile if isinstance(raw_reconcile, Mapping) else {}

    raw_amendments = exec_map.get("amendments")
    has_amendments = isinstance(raw_amendments, list)
    amendments: list[Mapping[str, Any]] = (
        [a for a in raw_amendments if isinstance(a, Mapping)]
        if isinstance(raw_amendments, list)
        else []
    )
    instrumented = has_reconcile or has_amendments

    raw_acct = exec_map.get("repair_accounting")
    lineages: Mapping[str, Any] = (
        raw_acct.get("lineages", {})
        if isinstance(raw_acct, Mapping) and isinstance(raw_acct.get("lineages"), Mapping)
        else {}
    )
    unit_to_lineage: Mapping[str, Any] = (
        raw_acct.get("unit_to_lineage", {})
        if isinstance(raw_acct, Mapping) and isinstance(raw_acct.get("unit_to_lineage"), Mapping)
        else {}
    )

    max_depth = max(depths.values(), default=-1)
    by_depth: Object = {}
    counted_roots: set[str] = set()
    for d in range(max_depth + 1):
        d_units = [u for u in units if depths.get(str(u.get("id")), 0) == d]
        merged_changes = [
            u
            for u in d_units
            if u.get("kind") == "change" and str(u.get("status") or "pending") == "merged"
        ]
        fp_known = 0
        fp_unknown = 0
        rep_known = 0
        rep_unknown = 0

        for u in d_units:
            uid = str(u.get("id"))
            m = merges.get(uid)
            is_merged_change = (
                u.get("kind") == "change" and str(u.get("status") or "pending") == "merged"
            )
            if is_merged_change:
                if m is None:
                    fp_unknown += 1
                else:
                    rg = m.get("review_group")
                    attempts = m.get("review_attempts")
                    attempt_len = len(attempts) if isinstance(attempts, list) else 1
                    if isinstance(rg, str) and rg in groups:
                        classified = classify_group_record(groups[rg])
                        if classified["disposition"] == "unknown":
                            fp_unknown += 1
                        elif (
                            groups[rg].get("status") == "passed"
                            and attempt_len <= 1
                            and m.get("repair_scope") is None
                            and unit_round_counts.get(uid, 0) <= 1
                        ):
                            fp_known += 1
                    elif attempt_len > 1 or m.get("repair_scope") is not None:
                        pass
                    else:
                        fp_unknown += 1

            root = str(unit_to_lineage.get(uid, uid))
            if root in lineages and isinstance(lineages[root], Mapping):
                if root not in counted_roots:
                    counted_roots.add(root)
                    cum = lineages[root].get("cumulative_repairs", 0)
                    if isinstance(cum, int) and not isinstance(cum, bool):
                        rep_known += cum
            elif m is not None:
                attempts = m.get("review_attempts")
                if isinstance(attempts, list):
                    rep_known += max(len(attempts) - 1, 0)
                elif m.get("repair_scope") is not None:
                    rep_known += 1
            elif is_merged_change:
                rep_unknown += 1

        first_pass_val: Json = "unknown" if (merged_changes and fp_unknown > 0) else fp_known
        repairs_val: Json = "unknown" if (merged_changes and rep_unknown > 0) else rep_known
        by_depth[str(d)] = {
            "units_total": len(d_units),
            "merged_changes": len(merged_changes),
            "first_pass": first_pass_val,
            "known_first_pass": fp_known,
            "unknown_first_pass_units": fp_unknown,
            "repairs": repairs_val,
            "known_repairs": rep_known,
            "unknown_repair_units": rep_unknown,
        }

    if not has_reconcile:
        stale_detections: Object = {
            "pre_dispatch": "unknown",
            "pre_integration": "unknown",
            "implementation": "unknown",
            "review": "unknown",
            "implementation_or_review": "unknown",
        }
    else:
        raw_stale = reconcile.get("stale_events")
        stale_events = (
            [e for e in raw_stale if isinstance(e, Mapping)] if isinstance(raw_stale, list) else []
        )
        pre_disp = sum(1 for e in stale_events if e.get("stage") == "pre_dispatch")
        pre_int = sum(1 for e in stale_events if e.get("stage") == "pre_integration")
        impl = sum(1 for e in stale_events if e.get("stage") == "implementation")
        rev = sum(1 for e in stale_events if e.get("stage") == "review")
        stale_detections = {
            "pre_dispatch": pre_disp,
            "pre_integration": pre_int,
            "implementation": impl,
            "review": rev,
            "implementation_or_review": impl + rev,
        }

    if not instrumented:
        amendments_by_cause: Object = {
            "total": "unknown",
            **dict.fromkeys(AMENDMENT_REASONS, "unknown"),
        }
    else:
        cause_counts: dict[str, int] = dict.fromkeys(AMENDMENT_REASONS, 0)
        unknown_causes = 0
        for item in amendments:
            r = str(item.get("reason") or "")
            if r in cause_counts:
                cause_counts[r] += 1
            else:
                unknown_causes += 1
        amendments_by_cause = {
            "total": len(amendments),
            **{k: v for k, v in cause_counts.items()},
        }
        if unknown_causes:
            amendments_by_cause["unknown_cause"] = unknown_causes

    if not has_reconcile:
        refresh_summary: Object = {
            "count": "unknown",
            "duration_seconds": "unknown",
            "agent_calls": "unknown",
            "tokens": "unknown",
            "cache_hits": "unknown",
            "cache_misses": "unknown",
        }
        invalidated_effort: Object = {
            "invalidated_units": "unknown",
            "invalidated_attempts": "unknown",
            "invalidated_duration_seconds": "unknown",
            "preserved_units": "unknown",
        }
    else:
        raw_ref = reconcile.get("refresh_events")
        ref_events = (
            [e for e in raw_ref if isinstance(e, Mapping)] if isinstance(raw_ref, list) else []
        )
        dur_known = True
        dur_sum = 0.0
        calls_known = True
        calls_sum = 0
        tokens_known = True
        tokens_sum = 0
        for ev in ref_events:
            dv = ev.get("duration_seconds")
            if isinstance(dv, int | float) and not isinstance(dv, bool):
                dur_sum += float(dv)
            else:
                dur_known = False
            cv = ev.get("agent_calls")
            if isinstance(cv, int) and not isinstance(cv, bool):
                calls_sum += cv
                tv = ev.get("tokens")
                if cv == 0 and tv is None:
                    pass
                elif isinstance(tv, int) and not isinstance(tv, bool):
                    tokens_sum += tv
                else:
                    tokens_known = False
            else:
                calls_known = False
                tokens_known = False
        ch = reconcile.get("cache_hits")
        cm = reconcile.get("cache_misses")
        refresh_summary = {
            "count": len(ref_events),
            "duration_seconds": round(dur_sum, 6) if dur_known else "unknown",
            "agent_calls": calls_sum if calls_known else "unknown",
            "tokens": tokens_sum if tokens_known else "unknown",
            "cache_hits": ch if isinstance(ch, int) and not isinstance(ch, bool) else "unknown",
            "cache_misses": cm if isinstance(cm, int) and not isinstance(cm, bool) else "unknown",
        }

        raw_inv = reconcile.get("invalidated_events")
        inv_events = (
            [e for e in raw_inv if isinstance(e, Mapping)] if isinstance(raw_inv, list) else []
        )
        inv_units = {str(e.get("unit")) for e in inv_events if isinstance(e.get("unit"), str)}
        preserved_units = {
            str(e.get("unit"))
            for e in inv_events
            if isinstance(e.get("unit"), str) and e.get("preserved") is True
        }
        raw_pres_map = reconcile.get("preserved_work")
        if isinstance(raw_pres_map, Mapping):
            preserved_units |= {str(k) for k in raw_pres_map}
        inv_attempts = sum(
            int(e["attempts"])
            if isinstance(e.get("attempts"), int) and not isinstance(e.get("attempts"), bool)
            else 1
            for e in inv_events
        )
        inv_dur_known = True
        inv_dur_sum = 0.0
        for ev in inv_events:
            dv = ev.get("duration_seconds")
            if isinstance(dv, int | float) and not isinstance(dv, bool):
                inv_dur_sum += float(dv)
            else:
                inv_dur_known = False
        invalidated_effort = {
            "invalidated_units": len(inv_units),
            "invalidated_attempts": inv_attempts,
            "invalidated_duration_seconds": round(inv_dur_sum, 3) if inv_dur_known else "unknown",
            "preserved_units": len(preserved_units),
        }

    unit_status_by_id = {str(u.get("id")): str(u.get("status") or "pending") for u in units}
    rec_units_raw = reconcile.get("units")
    rec_units = rec_units_raw if isinstance(rec_units_raw, Mapping) else {}
    freshness_counts = {"current": 0, "needs_check": 0, "needs_refresh": 0, "blocked": 0}
    for u_key, val in rec_units.items():
        if unit_status_by_id.get(str(u_key)) in {"merged", "skipped"}:
            continue
        if isinstance(val, Mapping):
            fr = str(val.get("freshness") or "")
            if fr in freshness_counts:
                freshness_counts[fr] += 1

    tier_counts = {"finalized": 0, "partial": 0, "preliminary": 0}
    has_explicit_tier = False
    for u in units:
        tier = u.get("planning_tier")
        if isinstance(tier, str) and tier in tier_counts:
            tier_counts[tier] += 1
            if tier != "finalized":
                has_explicit_tier = True
        else:
            tier_counts["finalized"] += 1

    raw_adv = reconcile.get("advisories")
    all_advisories: list[Json] = (
        [cast(Json, dict(a)) for a in raw_adv if isinstance(a, Mapping)]
        if isinstance(raw_adv, list)
        else []
    )
    advisories: list[Json] = [
        a
        for a in all_advisories
        if isinstance(a, dict) and a.get("intervention_ready") is not False
    ]

    drift_line = ""
    if instrumented or has_explicit_tier:
        ref_cnt = refresh_summary.get("count", 0)
        amd_cnt = len(amendments)
        adv_cnt = len(advisories)
        parts = [
            f"fresh {freshness_counts['current']}ok/"
            f"{freshness_counts['needs_check']}chk/"
            f"{freshness_counts['needs_refresh']}ref/"
            f"{freshness_counts['blocked']}blk",
            f"refreshes {ref_cnt}",
            f"amendments {amd_cnt}",
        ]
        if has_explicit_tier:
            parts.append(
                f"tiers {tier_counts['finalized']}fin/"
                f"{tier_counts['partial']}part/"
                f"{tier_counts['preliminary']}pre"
            )
        if adv_cnt:
            parts.append(f"advisories {adv_cnt}")
        drift_line = "Drift: " + ", ".join(parts)

    adaptive: Object = {
        "instrumented": instrumented,
        "by_depth": by_depth,
        "stale_detections": stale_detections,
        "amendments_by_cause": amendments_by_cause,
        "refresh": refresh_summary,
        "invalidated_effort": invalidated_effort,
        "freshness": cast(Object, freshness_counts),
        "planning_tiers": cast(Object, tier_counts),
        "advisories": advisories,
        "drift_summary": drift_line,
    }
    return adaptive, drift_line


def compute_progress_metrics(
    dag: Mapping[str, Any],
    execution: Mapping[str, Any] | None,
    *,
    state_text: str = "",
    deadline_minutes: int = 45,
    workers: int = 5,
    now: int | None = None,
) -> Object:
    now_epoch = int(time.time()) if now is None else now
    raw_units = dag.get("units")
    units: list[Mapping[str, Any]] = (
        [u for u in raw_units if isinstance(u, dict)] if isinstance(raw_units, list) else []
    )
    exec_map: Mapping[str, Any] = execution if isinstance(execution, Mapping) else {}

    raw_groups = exec_map.get("groups")
    groups = (
        {str(k): v for k, v in raw_groups.items() if isinstance(v, dict)}
        if isinstance(raw_groups, Mapping)
        else {}
    )
    raw_merges = exec_map.get("merges")
    merges = (
        {str(k): v for k, v in raw_merges.items() if isinstance(v, dict)}
        if isinstance(raw_merges, Mapping)
        else {}
    )
    raw_findings = exec_map.get("findings")
    findings = (
        {str(k): v for k, v in raw_findings.items() if isinstance(v, dict)}
        if isinstance(raw_findings, Mapping)
        else {}
    )
    raw_checks = exec_map.get("checks")
    checks = (
        {str(k): v for k, v in raw_checks.items() if isinstance(v, dict)}
        if isinstance(raw_checks, Mapping)
        else {}
    )
    raw_cache_decisions = exec_map.get("cache_decisions")
    cache_decisions = (
        [d for d in raw_cache_decisions if isinstance(d, dict)]
        if isinstance(raw_cache_decisions, list)
        else []
    )

    accepted_clean = 0
    accepted_deferred = 0
    active_failed_groups = 0
    distinct_rounds: set[str] = set()
    unit_round_counts: dict[str, int] = {}

    for gid, g in groups.items():
        distinct_rounds.add(gid)
        classified = classify_group_record(g)
        disp = classified["disposition"]
        superseded = bool(classified["superseded"])
        if not superseded:
            if disp == "accepted":
                accepted_clean += 1
            elif disp == "accepted_with_deferrals":
                accepted_deferred += 1
            elif disp in {"repair_required", "blocked"}:
                active_failed_groups += 1
        g_units = g.get("units")
        if isinstance(g_units, list):
            for uid in g_units:
                if isinstance(uid, str):
                    unit_round_counts[uid] = unit_round_counts.get(uid, 0) + 1

    open_finding_blockers = 0
    auto_deferrals = 0
    owner_deferrals = 0
    reopened = 0
    for f in findings.values():
        lifecycle = str(f.get("lifecycle") or "")
        if lifecycle in {"open", "reopened"}:
            open_finding_blockers += 1
        elif lifecycle == "auto_deferred":
            auto_deferrals += 1
        elif lifecycle == "owner_deferred":
            owner_deferrals += 1
        reop_cnt = f.get("reopened_count", 0)
        if lifecycle == "reopened" or (
            isinstance(reop_cnt, int) and not isinstance(reop_cnt, bool) and reop_cnt > 0
        ):
            reopened += 1
        f_rounds = f.get("rounds")
        if isinstance(f_rounds, list):
            for r in f_rounds:
                if isinstance(r, str) and r.strip():
                    distinct_rounds.add(r.strip())

    # Legacy fallback for deferrals when findings dict was not populated
    if not findings:
        for g in groups.values():
            ev = g.get("evidence")
            if isinstance(ev, dict) and isinstance(ev.get("deferred"), list):
                by_user = ev.get("deferred_by") == "user"
                for d_item in ev["deferred"]:
                    if (isinstance(d_item, dict) and d_item.get("by") == "user") or by_user:
                        owner_deferrals += 1
                    else:
                        auto_deferrals += 1

    first_pass = 0
    for uid, m in merges.items():
        rg = m.get("review_group")
        attempts = m.get("review_attempts")
        attempt_len = len(attempts) if isinstance(attempts, list) else 1
        if (
            isinstance(rg, str)
            and rg in groups
            and groups[rg].get("status") == "passed"
            and attempt_len <= 1
            and m.get("repair_scope") is None
            and unit_round_counts.get(uid, 0) <= 1
        ):
            first_pass += 1

    review_rounds = len(distinct_rounds)
    repeats = sum(
        1
        for g in groups.values()
        if g.get("repair_scope") is not None
        or g.get("superseded") is True
        or g.get("outcome") == "superseded"
    )
    extra_final_repeats = sum(
        1 for r in distinct_rounds if ":final-" in r and not r.endswith(":final-1")
    )
    repeats += extra_final_repeats

    blocked_units = sum(
        1 for u in units if str(u.get("status") or "pending") in {"blocked", "failed"}
    )
    open_blockers = max(open_finding_blockers, active_failed_groups) + blocked_units

    checks_total = len(checks)
    checks_passed = 0
    checks_failed = 0
    checks_flaky = 0
    verify_duration = 0.0
    fallback_saved = 0.0
    fallback_hits = 0
    for c in checks.values():
        timed_out = c.get("timed_out") is True
        ok = c.get("exit_code") == 0 and not timed_out
        if ok:
            checks_passed += 1
            checks_flaky += c.get("flaky") is True
        else:
            checks_failed += 1
        dur = c.get("duration_seconds")
        if isinstance(dur, int | float) and not isinstance(dur, bool):
            verify_duration += float(dur)
        saved_c = c.get("time_saved_seconds")
        if isinstance(saved_c, int | float) and not isinstance(saved_c, bool):
            fallback_saved += float(saved_c)
        rc = c.get("reuse_count")
        if isinstance(rc, int) and not isinstance(rc, bool) and rc > 0:
            fallback_hits += rc
        elif c.get("reused") is True:
            fallback_hits += 1

    if cache_decisions:
        cache_hits = sum(1 for d in cache_decisions if d.get("decision") == "hit")
        cache_misses = sum(1 for d in cache_decisions if d.get("decision") == "miss")
        time_saved = sum(
            float(d["time_saved_seconds"])
            for d in cache_decisions
            if isinstance(d.get("time_saved_seconds"), int | float)
            and not isinstance(d.get("time_saved_seconds"), bool)
        )
    else:
        cache_hits = fallback_hits
        cache_misses = max(checks_total - fallback_hits, 0)
        time_saved = fallback_saved

    units_waiting = sum(1 for u in units if str(u.get("status") or "pending") == "pending")
    units_running = sum(1 for u in units if str(u.get("status") or "pending") == "running")
    awaiting_gates, quota_waits = parse_state_waiting(state_text)

    eta_info = compute_eta_summary(
        units,
        deadline_minutes=deadline_minutes,
        workers=workers,
        now=now_epoch,
    )

    adaptive_info, drift_line = _compute_adaptive_metrics(
        units,
        exec_map,
        merges=merges,
        groups=groups,
        unit_round_counts=unit_round_counts,
    )
    budgets_info, budget_line = compute_budget_rollup_and_critical_path(
        dag,
        exec_map,
        workers=workers,
        now_epoch=float(now_epoch),
    )

    saved_str = fmt_compact_seconds(time_saved)
    focus_line = (
        f"Focus: accepted {accepted_clean} clean/{accepted_deferred} deferred, "
        f"rounds {review_rounds} (1st-pass {first_pass}, repeats {repeats}), "
        f"blockers {open_blockers}, deferrals {auto_deferrals} auto/{owner_deferrals} owner, "
        f"reopened {reopened}, verify {checks_passed}/{checks_total} "
        f"(cache {cache_hits} hits, saved {saved_str}), "
        f"waiting {units_waiting}u/{len(awaiting_gates)}g/{len(quota_waits)}q"
    )
    if drift_line:
        focus_line = f"{focus_line} | {drift_line}"
    if budget_line:
        focus_line = f"{focus_line} | {budget_line}"

    return {
        "accepted_clean": accepted_clean,
        "accepted_deferred": accepted_deferred,
        "review_rounds": review_rounds,
        "first_pass": first_pass,
        "repeats": repeats,
        "open_blockers": open_blockers,
        "auto_deferrals": auto_deferrals,
        "owner_deferrals": owner_deferrals,
        "reopened": reopened,
        "verification": {
            "checks_total": checks_total,
            "checks_passed": checks_passed,
            "checks_failed": checks_failed,
            "checks_flaky": checks_flaky,
            "duration_seconds": round(verify_duration, 3),
            "cache_hits": cache_hits,
            "cache_misses": cache_misses,
            "time_saved_seconds": round(time_saved, 3),
            "time_saved_label": saved_str,
        },
        "waiting": {
            "units_waiting": units_waiting,
            "units_running": units_running,
            "awaiting_gates": cast(list[Json], awaiting_gates),
            "quota_waits": cast(list[Json], quota_waits),
        },
        "eta": {
            "spent_seconds": int(eta_info["spent_seconds"]),
            "point_seconds": int(eta_info["point_seconds"]),
            "low_seconds": int(eta_info["low_seconds"]),
            "high_seconds": int(eta_info["high_seconds"]),
            "range_available": bool(eta_info["range_available"]),
            "left_waves": int(eta_info["left_waves"]),
            "label": str(eta_info["label"]),
            "basis": str(eta_info["basis"]),
        },
        "adaptive": adaptive_info,
        "budgets": budgets_info,
        "text_summary": focus_line,
    }


def metrics_command(
    store: Store,
    *,
    deadline_minutes: int = 45,
    workers: int = 5,
    state_md: Path | None = None,
) -> Object:
    dag = store.dag()
    state = store.read(dag)
    resolved_md = state_md or (store.state_path.resolve().parent / "state.md")
    md_text = resolved_md.read_text(encoding="utf-8") if resolved_md.is_file() else ""
    return compute_progress_metrics(
        dag,
        state,
        state_text=md_text,
        deadline_minutes=deadline_minutes,
        workers=workers,
    )
