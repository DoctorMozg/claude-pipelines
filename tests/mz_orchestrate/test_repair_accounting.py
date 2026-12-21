from __future__ import annotations

from typing import Any, cast

from tests.mz_orchestrate.test_execution import Execution, Json, Object, Unit
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture


def _add_and_merge_unit(
    execution: Execution,
    unit_id: str,
    *,
    owns_dir: str | None = None,
    extra_fields: Object | None = None,
) -> dict[str, Any]:
    raw_unit = cast(dict[str, Any], execution.unit(unit_id))
    folder = owns_dir or unit_id
    raw_unit["owns"] = [f"src/{folder}/*"]
    if extra_fields:
        raw_unit.update(extra_fields)
    execution.write_dag()
    execution.merge(unit_id, path=f"src/{folder}/value.txt")
    return raw_unit


def _triage_fail(
    execution: Execution,
    *,
    round_id: str,
    units: list[str],
    invariant_id: str,
    stage: str = "grouped",
) -> Object:
    req = execution.request(
        f"triage-{round_id.replace(':', '-')}",
        {
            "mode": "auto",
            "stage": stage,
            "round": round_id,
            "shipment": "S1_Main",
            "units": cast(list[Json], units),
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": f"src/A_Unit/value.txt:{invariant_id.lower()}",
                    "class_id": invariant_id.lower(),
                    "invariant_id": invariant_id,
                    "location": "src/A_Unit/value.txt:1",
                    "summary": f"Broken invariant {invariant_id}",
                    "trigger": "normal input",
                    "impact": "high",
                    "frequency": "routine",
                    "overrides": ["invariant_violation"],
                    "evidence": "src/A_Unit/value.txt:1",
                    "source": "code",
                    "reason": "breaks invariant",
                }
            ],
        },
    )
    return cast(Object, execution.run("triage", "--request", req))


def test_second_failed_repair_of_same_invariant_triggers_reassess_without_double_counting_triage(
    execution: Execution,
) -> None:
    unit = execution.merge("A_Unit")

    # Initial review fails on INV-state-1 (0 repairs attempted so far -> no reassess yet)
    group1 = execution.group("g1")
    t1 = _triage_fail(
        execution, round_id=str(group1["id"]), units=["A_Unit"], invariant_id="INV-state-1"
    )
    assert t1["escalations"] == []
    execution.review(group1, code=1, verdict="FAIL")

    status1 = cast(Object, execution.run("repair-status", "--unit", "A_Unit"))
    assert status1["failed_reviews"] == 1
    assert status1["cumulative_repairs"] == 0
    inv1 = cast(dict[str, Object], status1["invariant_failures"])["INV-state-1"]
    assert inv1["failed_repairs"] == 0
    assert status1["escalations"] == []

    # Repair 1 (direct) merges, then Review 2 STILL fails on INV-state-1 -> 1st failed repair
    execution.repair(unit)
    group2 = execution.group("g2")
    _triage_fail(
        execution, round_id=str(group2["id"]), units=["A_Unit"], invariant_id="INV-state-1"
    )
    execution.review(group2, code=1, verdict="FAIL")

    status2 = cast(Object, execution.run("repair-status", "--unit", "A_Unit"))
    assert status2["failed_reviews"] == 2
    assert status2["cumulative_repairs"] == 1
    inv2 = cast(dict[str, Object], status2["invariant_failures"])["INV-state-1"]
    assert inv2["failed_repairs"] == 1
    assert "reassess_approach" not in cast(list[str], status2["escalations"])

    # Repair 2 merges, then Review 3 fails on INV-state-1 -> 2nd failed repair + 3rd failed review!
    execution.repair(unit)
    group3 = execution.group("g3")
    t3 = _triage_fail(
        execution, round_id=str(group3["id"]), units=["A_Unit"], invariant_id="INV-state-1"
    )
    assert "reassess_approach" in cast(list[str], t3["escalations"])
    assert "coverage_analysis" in cast(list[str], t3["escalations"])

    err3 = cast(Object, execution.review(group3, code=1, verdict="FAIL"))
    assert "repairs left: A_Unit=0" in str(err3["error"])
    assert "reassess_approach" in str(err3["error"])
    assert "coverage_analysis" in str(err3["error"])

    status3 = cast(Object, execution.run("repair-status", "--unit", "A_Unit"))
    assert status3["failed_reviews"] == 3
    assert status3["cumulative_repairs"] == 2
    inv3 = cast(dict[str, Object], status3["invariant_failures"])["INV-state-1"]
    assert inv3["failed_repairs"] == 2
    assert set(cast(list[str], status3["escalations"])) >= {
        "reassess_approach",
        "coverage_analysis",
    }


def test_cumulative_accounting_spans_direct_replan_replacement_and_final_repairs(
    execution: Execution,
) -> None:
    unit = execution.merge("A_Unit")

    # Round 1 fail -> Direct repair 1
    g1 = execution.group("r1")
    _triage_fail(execution, round_id=str(g1["id"]), units=["A_Unit"], invariant_id="INV-1")
    execution.review(g1, code=1, verdict="FAIL")
    execution.repair(unit)

    # Round 2 fail -> Direct repair 2
    g2 = execution.group("r2")
    _triage_fail(execution, round_id=str(g2["id"]), units=["A_Unit"], invariant_id="INV-2")
    execution.review(g2, code=1, verdict="FAIL")
    execution.repair(unit)

    # Round 3 fail -> 3rd failed review triggers coverage_analysis; unapproved 3rd repair refused!
    g3 = execution.group("r3")
    _triage_fail(execution, round_id=str(g3["id"]), units=["A_Unit"], invariant_id="INV-3")
    execution.review(g3, code=1, verdict="FAIL")
    refused = cast(Object, execution.repair(unit, code=1))
    assert "out-of-plan gate" in str(refused["error"])

    # Owner approves replan + retry extension (spec changes -> replan repair #3)
    unit["spec"] = "Implement A_Unit with revised contract boundary"
    execution.repair(unit, approved=True)

    s_after_replan = cast(Object, execution.run("repair-status", "--unit", "A_Unit"))
    assert s_after_replan["direct_repairs"] == 2
    assert s_after_replan["replan_repairs"] == 1
    assert s_after_replan["owner_extensions"] == 1
    assert s_after_replan["cumulative_repairs"] == 3

    # Pass A_Unit's group review, then merge a replacement unit A2_Replace (replacement repair #4)
    g4 = execution.group("r4")
    execution.review(g4)
    _add_and_merge_unit(
        execution,
        "A2_Replace",
        owns_dir="A2_Replace",
        extra_fields={"replaces": "A_Unit"},
    )
    g5 = execution.group("r5")
    _triage_fail(execution, round_id=str(g5["id"]), units=["A2_Replace"], invariant_id="INV-4")
    execution.review(g5, code=1, verdict="FAIL")

    # Querying by replacement unit resolves the same root lineage!
    s_after_replace = cast(Object, execution.run("repair-status", "--unit", "A2_Replace"))
    assert s_after_replace["root_unit"] == "A_Unit"
    assert s_after_replace["replacement_repairs"] == 1
    assert s_after_replace["cumulative_repairs"] == 4
    assert s_after_replace["failed_reviews"] == 4
    assert "recommend_decomposition" not in cast(list[str], s_after_replace["escalations"])

    # Shipment final review fails (5th failed review) and FX1-1_Final_Fix merges (final repair #5)
    t_final = _triage_fail(
        execution,
        round_id="S1_Main:final-1",
        units=["A2_Replace"],
        invariant_id="INV-5",
        stage="shipment",
    )
    assert "recommend_decomposition" in cast(list[str], t_final["escalations"])

    _add_and_merge_unit(
        execution,
        "FX1-1_Final_Fix",
        owns_dir="FX1_Fix",
        extra_fields={"repair_of": "A2_Replace"},
    )
    s_final = cast(Object, execution.run("repair-status", "--unit", "FX1-1_Final_Fix"))
    assert s_final["root_unit"] == "A_Unit"
    assert s_final["direct_repairs"] == 2
    assert s_final["replan_repairs"] == 1
    assert s_final["replacement_repairs"] == 1
    assert s_final["final_repairs"] == 1
    assert s_final["cumulative_repairs"] == 5
    assert s_final["failed_reviews"] == 5
    assert "recommend_decomposition" in cast(list[str], s_final["escalations"])


def test_invalid_or_unavailable_evidence_is_tracked_separately_from_failed_reviews(
    execution: Execution,
) -> None:
    execution.merge("A_Unit")
    group = execution.group("inv")

    # Submit unavailable evidence (missing design role, exit code 4) three times
    bad_ev = execution.request(
        "bad-evidence",
        {
            "group": group["id"],
            "base": group["base"],
            "head": group["head"],
            "units": group["units"],
            "coverage": group["units"],
            "verdict": "PASS",
            "isolation": "qualified",
            "roles": ["code"],
            "artifacts": [],
        },
    )
    for _ in range(3):
        execution.run("review-result", "--group", str(group["id"]), "--evidence", bad_ev, code=4)

    # Also run triage blocked by incomplete coverage (non-waivable operational block, 0 findings)
    blocked_triage = execution.request(
        "blocked-triage",
        {
            "mode": "auto",
            "stage": "shipment",
            "round": "S1_Main:final-incomplete",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "INCOMPLETE",
            "coverage_complete": False,
            "findings": [],
        },
    )
    t_out = cast(Object, execution.run("triage", "--request", blocked_triage))
    assert t_out["disposition"] == "blocked"
    assert t_out["escalations"] == []

    status = cast(Object, execution.run("repair-status", "--unit", "A_Unit"))
    assert cast(int, status["invalid_evidence_count"]) >= 2
    assert status["failed_reviews"] == 0
    assert status["cumulative_repairs"] == 0
    assert status["escalations"] == []


def _fail_review(execution: Execution, name: str, invariant: str) -> Object:
    group = execution.group(name)
    _triage_fail(execution, round_id=str(group["id"]), units=["A_Unit"], invariant_id=invariant)
    return cast(Object, execution.review(group, code=1, verdict="FAIL"))


def _capped_unit(execution: Execution) -> Unit:
    unit = execution.merge("A_Unit")
    _fail_review(execution, "g1", "INV-state-1")
    execution.repair(unit)
    _fail_review(execution, "g2", "INV-state-1")
    execution.repair(unit)
    return unit


def test_family_cap_is_reported_on_the_second_failed_repair(execution: Execution) -> None:
    _capped_unit(execution)
    err = _fail_review(execution, "g3", "INV-state-1")
    assert "repair_blocked: family_cap for INV-state-1" in str(err["error"])


def test_capped_family_refuses_another_ordinary_repair(execution: Execution) -> None:
    unit = _capped_unit(execution)
    _fail_review(execution, "g3", "INV-state-1")
    err = cast(Object, execution.repair(unit, code=1))
    assert "repair_blocked: family_cap" in str(err["error"])
    assert "INV-state-1" in str(err["error"])


def test_capped_family_allows_an_explicit_approved_repair(execution: Execution) -> None:
    unit = _capped_unit(execution)
    _fail_review(execution, "g3", "INV-state-1")
    execution.repair(unit, approved=True)
    status = cast(Object, execution.run("repair-status", "--unit", "A_Unit"))
    assert status["blocked_families"] == []


def test_findings_outside_the_capped_family_follow_the_normal_budget(
    execution: Execution,
) -> None:
    unit = _capped_unit(execution)
    err = _fail_review(execution, "g3", "INV-other")
    assert "family_cap" not in str(err["error"])
    err = cast(Object, execution.repair(unit, code=1))
    assert "family_cap" not in str(err["error"])
    assert "review repairs" in str(err["error"])
