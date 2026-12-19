from __future__ import annotations

import math
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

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
    verify_duration = 0.0
    fallback_saved = 0.0
    fallback_hits = 0
    for c in checks.values():
        timed_out = c.get("timed_out") is True
        ok = c.get("exit_code") == 0 and not timed_out
        if ok:
            checks_passed += 1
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

    saved_str = fmt_compact_seconds(time_saved)
    focus_line = (
        f"Focus: accepted {accepted_clean} clean/{accepted_deferred} deferred, "
        f"rounds {review_rounds} (1st-pass {first_pass}, repeats {repeats}), "
        f"blockers {open_blockers}, deferrals {auto_deferrals} auto/{owner_deferrals} owner, "
        f"reopened {reopened}, verify {checks_passed}/{checks_total} "
        f"(cache {cache_hits} hits, saved {saved_str}), "
        f"waiting {units_waiting}u/{len(awaiting_gates)}g/{len(quota_waits)}q"
    )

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
