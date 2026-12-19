from __future__ import annotations

from typing import cast

from tests.mz_orchestrate.test_execution import Execution, Json, Object
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture


def test_size_findings_outside_role_mandate_are_routed_to_controller_triage(
    execution: Execution,
) -> None:
    req = execution.request(
        "triage-size-boundaries",
        {
            "mode": "auto",
            "stage": "grouped",
            "round": "review-0001",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/A_Unit/value.txt:dup-helper",
                    "role": "size",
                    "category": "helper_duplication",
                    "location": "src/A_Unit/value.txt:10",
                    "summary": "Two 6-line helpers could share a generic wrapper",
                    "trigger": "reading module",
                    "impact": "high",
                    "frequency": "routine",
                    "evidence": "src/A_Unit/value.txt:10-24",
                    "reason": "over-engineering reviewer suggested helper consolidation",
                },
                {
                    "key": "src/A_Unit/value.txt:edge-utf8",
                    "role": "size",
                    "category": "edge_case",
                    "location": "src/A_Unit/value.txt:30",
                    "summary": "Size reviewer noticed rare non-UTF8 warning edge case",
                    "trigger": "corrupt locale env",
                    "impact": "moderate",
                    "frequency": "rare",
                    "evidence": "src/A_Unit/value.txt:30",
                    "reason": "outside size mandate; rare diagnostic quirk",
                },
            ],
        },
    )
    out = cast(Object, execution.run("triage", "--request", req))
    assert out["verdict"] == "PASS"
    assert out["disposition"] == "accepted_with_deferrals"

    findings = [cast(Object, item) for item in cast(list[Json], out["findings"])]
    assert all(f["out_of_role"] is True for f in findings)
    assert all(f["origin_role"] == "size" for f in findings)
    assert all(f["routed_to"] == "controller_triage" for f in findings)
    assert all(f["role_mandate_block_allowed"] is False for f in findings)

    persisted = cast(dict[str, Object], execution.state()["findings"])
    assert persisted["src/A_Unit/value.txt:dup-helper"]["out_of_role"] is True
    assert persisted["src/A_Unit/value.txt:dup-helper"]["routed_to"] == "controller_triage"
    assert persisted["src/A_Unit/value.txt:dup-helper"]["lifecycle"] == "auto_deferred"


def test_in_role_size_violation_and_routed_mandatory_override_still_block_appropriately(
    execution: Execution,
) -> None:
    # 1. In-role responsibility_bloat from size reviewer blocks under role gate
    req_in_role = execution.request(
        "triage-in-role-size",
        {
            "mode": "manual",
            "stage": "grouped",
            "round": "review-0001",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/A_Unit/god_module.py:responsibility-bloat",
                    "role": "size",
                    "category": "responsibility_bloat",
                    "location": "src/A_Unit/god_module.py:1",
                    "summary": (
                        "900-line module mixes HTTP transport, SQL migrations, and CLI rendering"
                    ),
                    "trigger": "adding any endpoint",
                    "impact": "high",
                    "frequency": "routine",
                    "evidence": "src/A_Unit/god_module.py:1-900",
                    "reason": "breaks architectural responsibility boundary",
                }
            ],
        },
    )
    out_in_role = cast(Object, execution.run("triage", "--request", req_in_role))
    assert out_in_role["verdict"] == "FAIL"
    assert out_in_role["disposition"] == "repair_required"
    f_in = cast(Object, cast(list[Json], out_in_role["findings"])[0])
    assert f_in["out_of_role"] is False
    assert f_in["routed_to"] == "role_gate"
    assert f_in["role_mandate_block_allowed"] is True

    # 2. Out-of-role functional data-loss bug spotted by size routes to controller_triage and blocks
    req_routed_crit = execution.request(
        "triage-routed-crit",
        {
            "mode": "manual",
            "stage": "grouped",
            "round": "review-0002",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/A_Unit/store.py:truncate-before-fsync",
                    "role": "size",
                    "category": "functional_defect",
                    "location": "src/A_Unit/store.py:55",
                    "summary": "Truncates state file in-place before writing backup",
                    "trigger": "crash mid-write",
                    "impact": "critical",
                    "frequency": "occasional",
                    "overrides": ["data_loss"],
                    "evidence": "src/A_Unit/store.py:55",
                    "reason": "data loss on crash",
                }
            ],
        },
    )
    out_routed = cast(Object, execution.run("triage", "--request", req_routed_crit))
    assert out_routed["verdict"] == "FAIL"
    assert out_routed["disposition"] == "repair_required"
    f_routed = cast(Object, cast(list[Json], out_routed["findings"])[0])
    assert f_routed["out_of_role"] is True
    assert f_routed["origin_role"] == "size"
    assert f_routed["routed_to"] == "controller_triage"
    assert f_routed["role_mandate_block_allowed"] is False


def test_other_role_boundary_drift_and_retained_scoped_repair_design_skips(
    execution: Execution,
) -> None:
    # Out-of-role style/naming critique from design reviewer auto-defers via controller_triage
    req_drift = execution.request(
        "triage-design-drift",
        {
            "mode": "auto",
            "stage": "repair",
            "round": "review-0002",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/A_Unit/value.txt:local-var-naming",
                    "role": "design",
                    "category": "naming_style",
                    "location": "src/A_Unit/value.txt:4",
                    "summary": "Local variable idx could be named item_index",
                    "trigger": "reading function body",
                    "impact": "moderate",
                    "frequency": "routine",
                    "evidence": "src/A_Unit/value.txt:4",
                    "reason": "purely stylistic naming preference outside design contract role",
                }
            ],
        },
    )
    drift_out = cast(Object, execution.run("triage", "--request", req_drift))
    assert drift_out["verdict"] == "PASS"
    assert drift_out["disposition"] == "accepted_with_deferrals"
    drift_finding = cast(Object, cast(list[Json], drift_out["findings"])[0])
    assert drift_finding["out_of_role"] is True
    assert drift_finding["origin_role"] == "design"
    assert drift_finding["routed_to"] == "controller_triage"

    # Retain scoped repair & design_skipped on oversized repair, while rejecting unknown roles
    # and rejecting design_skipped when interface_changed is True
    unit = execution.merge("A_Unit", lines=420)
    g1 = execution.group("g1")
    execution.review(g1, code=1, verdict="FAIL", size_reviewed=True)

    execution.repair(unit)
    g2 = execution.group("g2")
    assert "repair_scope" in g2
    assert "size_alerts" in g2

    # Reject unknown role in review-result
    bad_role_ev = execution.evidence(
        g2,
        roles=["code", "design", "style_police"],
        size_reviewed=True,
    )
    bad_role_res = cast(
        Object,
        execution.run("review-result", "--group", str(g2["id"]), "--evidence", bad_role_ev, code=4),
    )
    assert "role" in str(bad_role_res["error"]).lower()

    # Reject design_skipped when interface_changed is True
    bad_skip_ev = execution.evidence(
        g2,
        roles=["code"],
        design_skipped="tried to skip despite signature change",
        interface_changed=True,
        size_reviewed=True,
    )
    bad_skip_res = cast(
        Object,
        execution.run("review-result", "--group", str(g2["id"]), "--evidence", bad_skip_ev, code=4),
    )
    assert "design" in str(bad_skip_res["error"]).lower()

    # Retain valid scoped repair with design_skipped and mandatory size_review artifact!
    good_skip_ev = execution.evidence(
        g2,
        roles=["code"],
        design_skipped="internal guard only; no interface, signature, or persisted format changed",
        size_reviewed=True,
    )
    passed = cast(
        Object,
        execution.run("review-result", "--group", str(g2["id"]), "--evidence", good_skip_ev),
    )
    assert passed["status"] == "passed"
    assert passed["disposition"] == "accepted"
