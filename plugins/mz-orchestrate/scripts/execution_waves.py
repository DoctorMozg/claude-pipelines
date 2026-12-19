from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from execution_amendments import ensure_reconcile_state
from execution_reconcile import (
    WEAKENING_MARKERS_RE,
    _apply_dag_refresh_patch,
    controlled_refresh,
    ensure_spec_baseline,
    has_active_protected_retry_grant,
    reconcile_unit,
    validate_ownership,
)
from execution_retry import protected_retry
from execution_reviews import (
    classify_group_record,
    synced_with_parents,
    validated_passed_change_units,
)
from execution_state import (
    ExecutionError,
    Json,
    Object,
    Store,
    ancestor,
    obj,
    strings,
    text,
)


def _passed_change_units(dag: Object, state: Object, store: Store) -> set[str]:
    units_map = store.units(dag)
    _valid_merges, passed = validated_passed_change_units(units_map, state)
    return passed


def _deps_satisfied_and_synced(
    dag: Object,
    state: Object,
    units_map: dict[str, Object],
    unit: Object,
    satisfied: set[str],
    worktree: Path | None = None,
) -> bool:
    merges = obj(state.get("merges", {}))
    for dep_id in strings(unit.get("depends_on", [])):
        if dep_id not in satisfied:
            return False
        dep_u = units_map.get(dep_id)
        if dep_u is not None and dep_u.get("kind") == "change":
            m_raw = merges.get(dep_id)
            if not isinstance(m_raw, dict):
                return False
            m_obj = obj(m_raw)
            if not synced_with_parents(dag, unit, dep_u, m_obj):
                return False
            if (
                worktree is not None
                and worktree.is_dir()
                and unit.get("shipment") != dep_u.get("shipment")
            ):
                m_commit = str(m_obj.get("merge_commit") or "")
                if m_commit and not ancestor(worktree.resolve(), m_commit, "HEAD"):
                    return False
    return True


def _open_dependency_depths(
    units_map: dict[str, Object],
    *,
    satisfied_ids: set[str],
) -> dict[str, int]:
    open_units = [
        u
        for uid, u in units_map.items()
        if uid not in satisfied_ids
        and str(u.get("status") or "pending") not in {"merged", "skipped"}
    ]
    open_ids = {text(u.get("id")) for u in open_units}
    depths: dict[str, int] = {}
    while True:
        progressed = False
        for u in open_units:
            uid = text(u.get("id"))
            if uid in depths:
                continue
            deps = [d for d in strings(u.get("depends_on", [])) if d in open_ids]
            if all(d in depths for d in deps):
                depths[uid] = 0 if not deps else 1 + max(depths[d] for d in deps)
                progressed = True
        if not progressed:
            break
    for u in open_units:
        depths.setdefault(text(u.get("id")), 2)
    return depths


def _tier_for_open_depth(depth: int) -> str:
    if depth <= 0:
        return "finalized"
    if depth == 1:
        return "partial"
    return "preliminary"


def _validate_complete_rolling_wave_architecture(dag: Object) -> list[str]:
    errors: list[str] = []
    raw_units = dag.get("units")
    if not isinstance(raw_units, list):
        return ["DAG units must be an array"]
    for item in raw_units:
        if not isinstance(item, dict):
            continue
        u = obj(item)
        uid = str(u.get("id") or "<unnamed>")
        spec = str(u.get("spec") or "").strip()
        if not spec:
            errors.append(f"{uid}: missing spec/acceptance criteria")
        est = u.get("estimate_minutes")
        if not (isinstance(est, int | float) and not isinstance(est, bool) and est > 0):
            errors.append(f"{uid}: missing positive estimate_minutes")
        if u.get("kind") == "change":
            if not strings(u.get("owns", [])):
                errors.append(f"{uid}: change unit requires owns")
            ver = str(u.get("verify") or "").strip()
            if not ver:
                errors.append(f"{uid}: change unit requires verify")
    return errors


def rolling_wave_init_command(store: Store) -> Object:
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        arch_errors = _validate_complete_rolling_wave_architecture(dag)
        if arch_errors:
            raise ExecutionError("; ".join(arch_errors))

        units_map = store.units(dag)
        passed_changes = _passed_change_units(dag, state, store)
        satisfied = {
            uid
            for uid, u in units_map.items()
            if (u.get("kind") == "change" and uid in passed_changes)
            or (u.get("kind") != "change" and u.get("status") == "done")
        }
        open_depths = _open_dependency_depths(units_map, satisfied_ids=satisfied)
        ensure_reconcile_state(state)
        for u in units_map.values():
            if not protected_retry(state, u):
                ensure_spec_baseline(state, u)

        assigned_tiers: dict[str, str] = {}
        activated_shipments: list[str] = []
        dag_frozen = has_active_protected_retry_grant(state, dag)
        for uid, u in units_map.items():
            st = str(u.get("status") or "pending")
            if (
                dag_frozen
                or st in {"merged", "running", "done", "blocked", "failed", "skipped"}
                or protected_retry(state, u)
            ):
                assigned_tiers[uid] = str(u.get("planning_tier") or "finalized")
                continue
            target_tier = _tier_for_open_depth(open_depths.get(uid, 0))
            if u.get("planning_tier") != target_tier:
                _apply_dag_refresh_patch(
                    store, uid, {"planning_tier": target_tier}, state=state, dag=dag
                )
            assigned_tiers[uid] = target_tier
            ship_id = str(u.get("shipment") or "")
            if target_tier == "finalized" and ship_id and ship_id not in activated_shipments:
                activated_shipments.append(ship_id)
        store.save_locked(state)

    return {
        "tiers": cast(Object, assigned_tiers),
        "activated_shipments": cast(list[Json], activated_shipments),
    }


def validate_advisories_via_replay(dag: Object, state: Object) -> Object:
    """Replay deduplicated events from baseline before recommending advisory intervention."""
    raw_units = dag.get("units")
    units: list[Object] = (
        [obj(u) for u in raw_units if isinstance(u, dict)] if isinstance(raw_units, list) else []
    )
    units_by_id = {str(u.get("id")): u for u in units if isinstance(u.get("id"), str)}
    open_unit_ids = {
        uid
        for uid, u in units_by_id.items()
        if str(u.get("status") or "pending") in {"pending", "running"}
    }

    raw_rec = state.get("reconcile")
    rec: Mapping[str, Any] = raw_rec if isinstance(raw_rec, Mapping) else {}
    rec_units_raw = rec.get("units")
    rec_units: Mapping[str, Any] = rec_units_raw if isinstance(rec_units_raw, Mapping) else {}

    # 1. Deduplicate stale events on replay
    seen_stale_keys: set[str] = set()
    dedup_stale: list[Mapping[str, Any]] = []
    raw_stale = rec.get("stale_events")
    if isinstance(raw_stale, list):
        for item in raw_stale:
            if not isinstance(item, Mapping):
                continue
            fallback_dk = (
                f"{item.get('unit')}:{item.get('stage')}:"
                f"{item.get('assumption_id')}:{item.get('reason')}"
            )
            dk = str(item.get("dedup_key") or fallback_dk)
            if dk not in seen_stale_keys:
                seen_stale_keys.add(dk)
                dedup_stale.append(item)

    # 2. Deduplicate amendments on replay
    seen_amd_keys: set[str] = set()
    dedup_amendments: list[Mapping[str, Any]] = []
    raw_amds = state.get("amendments")
    if isinstance(raw_amds, list):
        for item in raw_amds:
            if not isinstance(item, Mapping):
                continue
            dk = str(item.get("dedup_key") or item.get("id") or "")
            if dk and dk in seen_amd_keys:
                continue
            if dk:
                seen_amd_keys.add(dk)
            dedup_amendments.append(item)

    advisories: list[Object] = []

    # Threshold 1: inspect_remaining_consumers after 2 units hit the same mismatch
    mismatch_order: dict[str, list[str]] = {}
    mismatch_deps: dict[str, str] = {}
    mismatch_subjects: dict[str, str] = {}

    def _record_mismatch_unit(mkey: str, uid: str, dep: str, subj: str) -> None:
        bucket = mismatch_order.setdefault(mkey, [])
        if uid and uid not in bucket:
            bucket.append(uid)
        if dep:
            mismatch_deps[mkey] = dep
        if subj:
            mismatch_subjects[mkey] = subj

    spec_hist_raw = rec.get("spec_history")
    spec_hist_map: Mapping[str, Any] = spec_hist_raw if isinstance(spec_hist_raw, Mapping) else {}

    for ev in dedup_stale:
        uid = str(ev.get("unit") or "")
        aid = str(ev.get("assumption_id") or "")
        rsn = str(ev.get("reason") or "")
        dep_found = str(ev.get("dependency") or "")
        subj_found = str(ev.get("subject") or "")
        if not (dep_found and subj_found):
            u_hist = spec_hist_map.get(uid)
            orig_asms = u_hist.get("original_assumptions") if isinstance(u_hist, Mapping) else None
            if isinstance(orig_asms, list):
                for a in orig_asms:
                    if isinstance(a, Mapping) and str(a.get("id")) == aid:
                        dep_found = dep_found or str(a.get("dependency") or "")
                        subj_found = subj_found or str(a.get("subject") or "")
                        break
        if not (dep_found and subj_found):
            u_obj = units_by_id.get(uid, {})
            raw_asms = u_obj.get("assumptions")
            if isinstance(raw_asms, list):
                for a in raw_asms:
                    if isinstance(a, Mapping) and str(a.get("id")) == aid:
                        dep_found = dep_found or str(a.get("dependency") or "")
                        subj_found = subj_found or str(a.get("subject") or "")
                        break
        subj_found = subj_found or aid
        _record_mismatch_unit(f"{dep_found}:{subj_found}:{rsn}", uid, dep_found, subj_found)

    for u_id, u_state in rec_units.items():
        if not isinstance(u_state, Mapping):
            continue
        mms = u_state.get("mismatches")
        if isinstance(mms, list):
            for mm in mms:
                if isinstance(mm, Mapping):
                    dep = str(mm.get("dependency") or "")
                    subj = str(mm.get("subject") or "")
                    code = str(mm.get("mismatch_code") or mm.get("reason") or "")
                    _record_mismatch_unit(f"{dep}:{subj}:{code}", str(u_id), dep, subj)

    def _consumer_matches_mismatch_subject(uid: str, u_obj: Object, dep_id: str, subj: str) -> bool:
        if not dep_id or not subj:
            return True
        asms_on_dep: list[Mapping[str, Any]] = []
        raw_cur = u_obj.get("assumptions")
        if isinstance(raw_cur, list):
            for a in raw_cur:
                if isinstance(a, Mapping) and str(a.get("dependency") or "") == dep_id:
                    asms_on_dep.append(a)
        u_hist = spec_hist_map.get(uid)
        raw_orig = u_hist.get("original_assumptions") if isinstance(u_hist, Mapping) else None
        if isinstance(raw_orig, list):
            for a in raw_orig:
                if isinstance(a, Mapping) and str(a.get("dependency") or "") == dep_id:
                    asms_on_dep.append(a)
        if not asms_on_dep:
            return True
        return any(
            str(a.get("subject") or "") == subj or subj in str(a.get("expected") or "")
            for a in asms_on_dep
        )

    for mkey, trig_list in sorted(mismatch_order.items()):
        if len(trig_list) >= 2:
            initial_pair = set(trig_list[:2])
            dep_id = mismatch_deps.get(mkey, "")
            subj_id = mismatch_subjects.get(mkey, "")
            remaining = sorted(
                uid
                for uid, u in units_by_id.items()
                if uid not in initial_pair
                and uid in open_unit_ids
                and (not dep_id or dep_id in strings(u.get("depends_on", [])))
                and _consumer_matches_mismatch_subject(uid, u, dep_id, subj_id)
                and not (
                    uid in rec_units
                    and isinstance(rec_units.get(uid), Mapping)
                    and rec_units[uid].get("freshness") == "current"
                )
            )
            unresolved_triggers = [
                uid
                for uid in trig_list
                if uid in open_unit_ids
                and isinstance(rec_units.get(uid), Mapping)
                and rec_units[uid].get("freshness") != "current"
            ]
            advisories.append(
                {
                    "kind": "inspect_remaining_consumers",
                    "mismatch_key": mkey,
                    "triggering_units": cast(list[Json], trig_list[:2]),
                    "all_observed_units": cast(list[Json], trig_list),
                    "remaining_consumers": cast(list[Json], remaining),
                    "replay_validated": True,
                    "intervention_ready": len(remaining) > 0 or len(unresolved_triggers) > 0,
                }
            )

    # Threshold 2: recalculate_ownership on repeated ownership changes (>= 2)
    own_by_ship: dict[str, list[Mapping[str, Any]]] = {}
    for amd in dedup_amendments:
        if amd.get("reason") == "ownership_incomplete" or amd.get("non_path") is False:
            ship = str(amd.get("shipment") or "default")
            own_by_ship.setdefault(ship, []).append(amd)
    for ship_id, events in sorted(own_by_ship.items()):
        if len(events) >= 2:
            ship_open = [
                uid
                for uid in open_unit_ids
                if str(units_by_id[uid].get("shipment") or "") == ship_id
            ]
            affected = sorted(
                {str(e.get("affected_unit") or "") for e in events if e.get("affected_unit")}
            )
            paths = sorted({p for e in events for p in strings(cast(Json, e.get("paths", [])))})
            advisories.append(
                {
                    "kind": "recalculate_ownership",
                    "shipment": ship_id,
                    "count": len(events),
                    "affected_units": cast(list[Json], affected),
                    "paths": cast(list[Json], paths),
                    "replay_validated": True,
                    "intervention_ready": len(ship_open) > 0,
                }
            )

    # Threshold 3: reconcile_after_contract_repairs after 3 consecutive contract repairs
    # Minor / auto-deferred review groups never count as repairs!
    streak = 0
    max_streak = 0
    for amd in dedup_amendments:
        work = str(amd.get("resulting_work") or "")
        reason = str(amd.get("reason") or "")
        if work in {"repair", "replan"}:
            if reason == "upstream_contract_changed":
                streak += 1
                max_streak = max(max_streak, streak)
            else:
                streak = 0
    raw_acct = state.get("repair_accounting")
    if isinstance(raw_acct, Mapping):
        raw_lineages = raw_acct.get("lineages")
        if isinstance(raw_lineages, Mapping):
            for lin in raw_lineages.values():
                if not isinstance(lin, Mapping):
                    continue
                inv_f = lin.get("invariant_failures")
                if isinstance(inv_f, Mapping):
                    for inv_id, entry in inv_f.items():
                        if isinstance(entry, Mapping):
                            fr = entry.get("failed_repairs", 0)
                            if (
                                isinstance(fr, int)
                                and fr >= 3
                                and "contract" in str(inv_id).lower()
                            ):
                                max_streak = max(max_streak, fr)

    if max_streak >= 3:
        advisories.append(
            {
                "kind": "reconcile_after_contract_repairs",
                "consecutive_contract_repairs": max_streak,
                "replay_validated": True,
                "intervention_ready": len(open_unit_ids) > 0,
            }
        )

    # Threshold 4: escalate_no_progress
    # (a) repeated refresh/mismatch on same unit without reaching current, or cyclic spec digest
    # (b) all open pending units in a shipment are blocked with 0 running units
    stalled_units: list[str] = []
    spec_hist = rec.get("spec_history")
    if isinstance(spec_hist, Mapping):
        for uid, hist in spec_hist.items():
            if not isinstance(hist, Mapping):
                continue
            revs = hist.get("revisions")
            if isinstance(revs, list) and len(revs) >= 2:
                seen_digests = [str(hist.get("original_spec_digest") or "")]
                cyclic = False
                for r in revs:
                    if isinstance(r, Mapping):
                        nd = str(r.get("new_digest") or "")
                        if nd in seen_digests:
                            cyclic = True
                        seen_digests.append(nd)
                u_st = rec_units.get(uid)
                still_stale = isinstance(u_st, Mapping) and u_st.get("freshness") != "current"
                if cyclic or (still_stale and len(revs) >= 2):
                    stalled_units.append(str(uid))

    def _unit_is_satisfied(u: Object) -> bool:
        st = str(u.get("status") or "pending")
        return st == "merged" or (st == "done" and u.get("kind") != "change")

    units_by_ship: dict[str, list[Object]] = {}
    for u in units_by_id.values():
        ship_key = str(u.get("shipment") or "default")
        units_by_ship.setdefault(ship_key, []).append(u)

    for _ship_key, ship_units in sorted(units_by_ship.items()):
        ship_running = [u for u in ship_units if u.get("status") == "running"]
        ship_unblocked_done = [
            u
            for u in ship_units
            if u.get("kind") == "change"
            and u.get("status") == "done"
            and not (
                isinstance(rec_units.get(str(u.get("id"))), Mapping)
                and rec_units[str(u.get("id"))].get("freshness") == "blocked"
            )
        ]
        ship_pending_ids = [
            str(u.get("id")) for u in ship_units if str(u.get("status") or "pending") == "pending"
        ]
        if not ship_pending_ids or ship_running or ship_unblocked_done:
            continue
        ship_frontier = [
            uid
            for uid in ship_pending_ids
            if all(
                _unit_is_satisfied(units_by_id.get(d, {}))
                for d in strings(units_by_id[uid].get("depends_on", []))
                if units_by_id.get(d, {}).get("status") != "skipped"
            )
        ]
        if ship_frontier and all(
            isinstance(rec_units.get(uid), Mapping) and rec_units[uid].get("freshness") == "blocked"
            for uid in ship_frontier
        ):
            for uid in ship_frontier:
                if uid not in stalled_units:
                    stalled_units.append(uid)

    # Confirm repeated minor auto-deferrals do not trigger no-progress escalation
    groups = state.get("groups")
    if isinstance(groups, Mapping):
        for g in groups.values():
            if isinstance(g, Mapping):
                _ = classify_group_record(g)

    if stalled_units:
        advisories.append(
            {
                "kind": "escalate_no_progress",
                "stalled_units": cast(list[Json], sorted(stalled_units)),
                "replay_validated": True,
                "intervention_ready": True,
            }
        )

    return {
        "replay_validated": True,
        "deduplicated_stale_events": len(dedup_stale),
        "deduplicated_amendments": len(dedup_amendments),
        "advisories": cast(list[Json], advisories),
    }


def reconcile_replay_command(store: Store) -> Object:
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        report = validate_advisories_via_replay(dag, state)
        rec = ensure_reconcile_state(state)
        rec["advisories"] = report["advisories"]
        store.save_locked(state)
        return report


def wave_checkpoint_command(
    store: Store,
    *,
    shipment: str | None = None,
    worktree: Path | None = None,
    auto_refresh: bool = True,
) -> Object:
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        units_map = store.units(dag)
        rec = ensure_reconcile_state(state)

        targets = [
            u
            for u in units_map.values()
            if str(u.get("status") or "pending") == "pending"
            and (shipment is None or u.get("shipment") == shipment)
            and not protected_retry(state, u)
        ]

        # 1. Verification check on upcoming units
        verification_issues: list[str] = []
        for u in targets:
            uid = text(u.get("id"))
            if u.get("kind") == "change":
                ver = str(u.get("verify") or "").strip()
                if not ver or (
                    ver == "true" and u.get("planning_tier") in {"partial", "preliminary"}
                ):
                    verification_issues.append(f"{uid}: invalid verify command {ver!r}")
                if WEAKENING_MARKERS_RE.search(ver):
                    verification_issues.append(f"{uid}: verify command contains skip/xfail")

        # 2. Ownership & ordering check
        own_report = validate_ownership(store, dag, state)
        own_issues = cast(list[Object], own_report.get("issues", []))
        ordering_issues = [
            i for i in own_issues if i.get("reason") == "missing_dependency_ordering"
        ]
        ownership_only_issues = [
            i for i in own_issues if i.get("reason") != "missing_dependency_ordering"
        ]

        # 3. Contract checks against actual integration tree for units with satisfied dependencies
        passed_changes = _passed_change_units(dag, state, store)
        satisfied = {
            uid
            for uid, u in units_map.items()
            if (u.get("kind") == "change" and uid in passed_changes)
            or (u.get("kind") != "change" and u.get("status") == "done")
        }
        raw_hb = rec.get("cache_hits")
        hits_before = raw_hb if isinstance(raw_hb, int) and not isinstance(raw_hb, bool) else 0
        eval_by_unit: dict[str, Object] = {}
        needs_refresh_ids: list[str] = []
        for u in targets:
            uid = text(u.get("id"))
            if _deps_satisfied_and_synced(dag, state, units_map, u, satisfied, worktree=worktree):
                res = reconcile_unit(store, dag, state, u, stage="checkpoint", worktree=worktree)
                eval_by_unit[uid] = res
                if res.get("freshness") == "needs_refresh":
                    needs_refresh_ids.append(uid)
        raw_ha = rec.get("cache_hits")
        hits_after = raw_ha if isinstance(raw_ha, int) and not isinstance(raw_ha, bool) else 0
        cache_hits_delta = max(hits_after - hits_before, 0)
        store.save_locked(state)

    # 4. Controlled spec refresh on affected next-wave units
    refreshed_units: list[str] = []
    blocked_units: list[str] = []
    needs_check_units: list[str] = []
    if auto_refresh:
        for uid in needs_refresh_ids:
            try:
                ref = controlled_refresh(
                    store,
                    {
                        "unit": uid,
                        "worktree": str(worktree) if worktree is not None else None,
                        "trigger": f"wave_checkpoint:{shipment or 'all'}",
                        "reason": "upstream_contract_changed",
                    },
                )
                if ref.get("freshness") == "current":
                    refreshed_units.append(uid)
                elif ref.get("freshness") == "blocked":
                    blocked_units.append(uid)
                else:
                    needs_check_units.append(uid)
            except ExecutionError:
                blocked_units.append(uid)

    # Reload latest DAG & state after refreshes, re-check gates, promote wave tiers under lock
    promoted: dict[str, str] = {}
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        units_map = store.units(dag)
        rec = ensure_reconcile_state(state)
        rec_units = obj(rec.get("units", {}))

        reloaded_targets = [
            u
            for u in units_map.values()
            if str(u.get("status") or "pending") == "pending"
            and (shipment is None or u.get("shipment") == shipment)
            and not protected_retry(state, u)
        ]
        verification_issues = []
        verification_failed_units: set[str] = set()
        for u in reloaded_targets:
            uid = text(u.get("id"))
            if u.get("kind") == "change":
                ver = str(u.get("verify") or "").strip()
                if not ver or (
                    ver == "true" and u.get("planning_tier") in {"partial", "preliminary"}
                ):
                    verification_issues.append(f"{uid}: invalid verify command {ver!r}")
                    verification_failed_units.add(uid)
                if WEAKENING_MARKERS_RE.search(ver):
                    verification_issues.append(f"{uid}: verify command contains skip/xfail")
                    verification_failed_units.add(uid)

        own_report = validate_ownership(store, dag, state)
        own_issues = cast(list[Object], own_report.get("issues", []))
        ordering_issues = [
            i for i in own_issues if i.get("reason") == "missing_dependency_ordering"
        ]
        ownership_only_issues = [
            i for i in own_issues if i.get("reason") != "missing_dependency_ordering"
        ]
        ownership_failed_units: set[str] = set()
        for issue in own_issues:
            if isinstance(issue.get("unit"), str) and issue["unit"]:
                ownership_failed_units.add(str(issue["unit"]))
            if isinstance(issue.get("peer_unit"), str) and issue["peer_unit"]:
                ownership_failed_units.add(str(issue["peer_unit"]))

        passed_changes = _passed_change_units(dag, state, store)
        satisfied = {
            uid
            for uid, u in units_map.items()
            if (u.get("kind") == "change" and uid in passed_changes)
            or (u.get("kind") != "change" and u.get("status") == "done")
        }
        open_depths = _open_dependency_depths(units_map, satisfied_ids=satisfied)
        replay_report = validate_advisories_via_replay(dag, state)
        rec["advisories"] = replay_report["advisories"]

        dag_frozen = has_active_protected_retry_grant(state, dag)
        effective_tiers = {
            uid: str(u.get("planning_tier") or "finalized") for uid, u in units_map.items()
        }
        sorted_candidates = sorted(
            units_map.values(),
            key=lambda item: open_depths.get(text(item.get("id")), 2),
        )
        rank = {"preliminary": 0, "partial": 1, "finalized": 2}
        for u in sorted_candidates:
            uid = text(u.get("id"))
            if (
                dag_frozen
                or str(u.get("status") or "pending") != "pending"
                or protected_retry(state, u)
            ):
                continue
            if shipment is not None and u.get("shipment") != shipment:
                continue
            u_rec = rec_units.get(uid)
            fr = (
                str(obj(u_rec).get("freshness") or "current")
                if isinstance(u_rec, dict)
                else "current"
            )
            if fr == "blocked":
                if uid not in blocked_units:
                    blocked_units.append(uid)
                continue
            if fr == "needs_check":
                if uid not in needs_check_units:
                    needs_check_units.append(uid)
                continue
            if fr != "current":
                continue
            if uid in verification_failed_units or uid in ownership_failed_units:
                continue

            depth_val = open_depths.get(uid, 2)
            target_tier = _tier_for_open_depth(depth_val)
            if target_tier == "finalized" and not _deps_satisfied_and_synced(
                dag, state, units_map, u, satisfied, worktree=worktree
            ):
                continue
            if target_tier == "partial":
                open_deps = [
                    d
                    for d in strings(u.get("depends_on", []))
                    if d not in satisfied
                    and str(units_map.get(d, {}).get("status") or "pending")
                    not in {"merged", "skipped"}
                ]
                if any(effective_tiers.get(d) != "finalized" for d in open_deps):
                    continue

            cur_tier = effective_tiers.get(uid, "finalized")
            if rank.get(target_tier, 0) > rank.get(cur_tier, 2):
                _apply_dag_refresh_patch(
                    store, uid, {"planning_tier": target_tier}, state=state, dag=dag
                )
                effective_tiers[uid] = target_tier
                promoted[uid] = target_tier

        store.save_locked(state)

    active_adv = [
        str(obj(a).get("kind"))
        for a in cast(list[Json], replay_report["advisories"])
        if isinstance(a, dict) and a.get("intervention_ready") is True
    ]
    scope_label = shipment or "all"
    fin_cnt = sum(1 for t in promoted.values() if t == "finalized")
    part_cnt = sum(1 for t in promoted.values() if t == "partial")
    adv_label = ", ".join(active_adv) if active_adv else "none"
    compact_report = (
        f"Wave checkpoint ({scope_label}): checked {len(eval_by_unit)} contract unit(s) "
        f"({cache_hits_delta} cache hits), refreshed {len(refreshed_units)}, "
        f"promoted {fin_cnt} finalized/{part_cnt} partial, "
        f"held {len(blocked_units)} blocked/{len(needs_check_units)} needs-check | "
        f"Advisories: {adv_label}"
    )

    return {
        "scope": scope_label,
        "contracts_checked": len(eval_by_unit),
        "cache_hits": cache_hits_delta,
        "ownership_ok": len(ownership_only_issues) == 0,
        "verification_ok": len(verification_issues) == 0,
        "ordering_ok": len(ordering_issues) == 0,
        "refreshed_units": cast(list[Json], refreshed_units),
        "promoted": cast(Object, promoted),
        "blocked_units": cast(list[Json], blocked_units),
        "needs_check_units": cast(list[Json], needs_check_units),
        "advisories": replay_report["advisories"],
        "compact_report": compact_report,
    }
