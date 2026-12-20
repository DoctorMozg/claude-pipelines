from __future__ import annotations

import importlib
from pathlib import Path
from typing import cast

import pytest

from tests.mz_orchestrate.test_execution import SCRIPT, Execution, Json, Object, ready_ids
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture
ROOT = Path(__file__).resolve().parents[2]
ORCHESTRATE_SKILL = ROOT / "plugins/mz-orchestrate/skills/orchestrate"


def triage_call(execution: Execution, payload: Object, *, code: int = 0) -> Object:
    req = execution.request("triage", payload)
    return cast(Object, execution.run("triage", "--request", req, code=code))


def test_low_and_cosmetic_auto_defer_across_all_modes_stages_and_frequencies(
    execution: Execution,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    triage_mod = importlib.import_module("execution_triage")
    for mode in ("manual", "auto", "resume"):
        for stage in ("grouped", "repair", "shipment"):
            for impact in ("cosmetic", "low"):
                for frequency in ("routine", "occasional", "rare", "exceptional"):
                    result = cast(
                        Object,
                        triage_mod.evaluate_triage(
                            {
                                "mode": mode,
                                "stage": stage,
                                "round": "review-0001",
                                "shipment": "S1_Main",
                                "units": ["A_Unit"],
                                "raw_verdict": "FAIL",
                                "checks_ok": True,
                                "isolation": "qualified",
                                "coverage_complete": True,
                                "findings": [
                                    {
                                        "key": "src/a.py:log-wording",
                                        "location": "src/a.py:12",
                                        "summary": "Verbose warning phrasing",
                                        "trigger": "invalid input warning",
                                        "impact": impact,
                                        "frequency": frequency,
                                        "evidence": "src/a.py:12",
                                        "reason": "non-functional diagnostic",
                                    }
                                ],
                            }
                        ),
                    )
                    assert result["verdict"] == "PASS"
                    assert result["raw_verdict"] == "FAIL"
                    assert result["disposition"] == "accepted_with_deferrals"
                    assert result["consumes_gate"] is False
                    assert result["consumes_retry"] is False
                    assert result["consumes_repair"] is False
                    items = cast(list[Object], result["findings"])
                    assert items[0]["action"] == "auto_defer"
                    assert items[0]["effective_severity"] == "Minor"

    # Also verify CLI subcommand round-trip
    cli_res = triage_call(
        execution,
        {
            "mode": "resume",
            "stage": "repair",
            "round": "review-0002",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/a.py:nit",
                    "impact": "low",
                    "frequency": "routine",
                }
            ],
        },
    )
    assert cli_res["disposition"] == "accepted_with_deferrals"
    assert cli_res["consumes_repair"] is False


@pytest.mark.parametrize(
    ("impact", "frequency", "expected_action"),
    [
        ("moderate", "rare", "auto_defer"),
        ("moderate", "exceptional", "auto_defer"),
        ("moderate", "routine", "block"),
        ("high", "routine", "block"),
        ("high", "occasional", "block"),
        ("high", "rare", "block"),
        ("critical", "exceptional", "block"),
    ],
)
def test_matrix_auto_defers_moderate_rare_exceptional_and_blocks_routine_or_high_rare(
    execution: Execution,
    impact: str,
    frequency: str,
    expected_action: str,
) -> None:
    result = triage_call(
        execution,
        {
            "mode": "auto",
            "stage": "grouped",
            "round": "review-0001",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "checks_ok": True,
            "isolation": "qualified",
            "coverage_complete": True,
            "findings": [
                {
                    "key": f"src/a.py:{impact}-{frequency}",
                    "location": "src/a.py:20",
                    "summary": "Defect candidate",
                    "trigger": "specific input",
                    "impact": impact,
                    "frequency": frequency,
                    "evidence": "diff hunk",
                    "reason": "triage check",
                }
            ],
        },
    )
    items = cast(list[Object], result["findings"])
    assert items[0]["action"] == expected_action
    if expected_action == "auto_defer":
        assert result["disposition"] == "accepted_with_deferrals"
        assert result["verdict"] == "PASS"
        assert result["consumes_repair"] is False
    else:
        assert result["disposition"] == "repair_required"
        assert result["verdict"] == "FAIL"
        assert result["consumes_repair"] is True


@pytest.mark.parametrize(
    ("impact", "frequency"), [("moderate", "occasional"), ("high", "exceptional")]
)
def test_moderate_occasional_and_high_exceptional_assess_exposure_and_recovery(
    execution: Execution,
    impact: str,
    frequency: str,
) -> None:
    base_finding: Object = {
        "key": f"src/a.py:assess-{impact}-{frequency}",
        "location": "src/a.py:44",
        "summary": "Borderline condition",
        "trigger": "unusual clock jump",
        "impact": impact,
        "frequency": frequency,
        "evidence": "retry recovers on next tick",
        "reason": "bounded single-tick retry",
    }
    # Without bounded exposure/recovery assessment, it must stay blocking
    unassessed = triage_call(
        execution,
        {
            "mode": "manual",
            "stage": "shipment",
            "round": "S1_Main:final-1",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [base_finding],
        },
    )
    assert unassessed["disposition"] == "repair_required"
    assert cast(list[Object], unassessed["findings"])[0]["action"] == "block"
    assert cast(list[Object], unassessed["findings"])[0]["assessed"] is True

    # With bounded exposure + recoverable recovery + concrete evidence, assessment defers cleanly
    bounded = triage_call(
        execution,
        {
            "mode": "manual",
            "stage": "shipment",
            "round": "S1_Main:final-1",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [base_finding | {"exposure": "bounded", "recovery": "recoverable"}],
        },
    )
    assert bounded["disposition"] == "accepted_with_deferrals"
    assert bounded["verdict"] == "PASS"
    assert bounded["consumes_gate"] is False
    assert bounded["consumes_repair"] is False
    assert cast(list[Object], bounded["findings"])[0]["action"] == "auto_defer"

    # Wide exposure or irreversible recovery blocks
    costly = triage_call(
        execution,
        {
            "mode": "manual",
            "stage": "shipment",
            "round": "S1_Main:final-1",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [base_finding | {"exposure": "wide", "recovery": "irreversible"}],
        },
    )
    assert costly["disposition"] == "repair_required"
    assert cast(list[Object], costly["findings"])[0]["action"] == "block"


@pytest.mark.parametrize(
    "override",
    [
        "supported_regression",
        "acceptance_violation",
        "invariant_violation",
        "data_loss",
        "privacy_security_risk",
        "broken_core_workflow",
    ],
)
def test_mandatory_overrides_always_block_even_for_low_or_exceptional_cases(
    execution: Execution,
    override: str,
) -> None:
    result = triage_call(
        execution,
        {
            "mode": "auto",
            "stage": "repair",
            "round": "review-0002",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": f"src/a.py:{override}",
                    "location": "src/a.py:99",
                    "summary": f"Defect with {override}",
                    "trigger": "exceptional UTF-8 path",
                    "impact": "low",
                    "frequency": "exceptional",
                    "exposure": "bounded",
                    "recovery": "easy",
                    "overrides": [cast(Json, override)],
                    "evidence": "repro test",
                    "reason": "must block",
                }
            ],
        },
    )
    assert result["verdict"] == "FAIL"
    assert result["disposition"] == "repair_required"
    assert result["consumes_repair"] is True
    item = cast(list[Object], result["findings"])[0]
    assert item["action"] == "block"
    assert item["effective_severity"] == "Critical"


@pytest.mark.parametrize(
    ("non_waivable", "patch"),
    [
        ("checks", {"checks_ok": False}),
        ("coverage", {"coverage_complete": False}),
        ("isolation", {"isolation": "unavailable"}),
        ("required_isolation", {"isolation": "unqualified", "isolation_required": True}),
    ],
)
def test_triage_never_waives_checks_isolation_or_coverage(
    execution: Execution,
    non_waivable: str,
    patch: Object,
) -> None:
    payload = cast(
        Object,
        {
            "mode": "auto",
            "stage": "grouped",
            "round": "review-0001",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "PASS",
            "checks_ok": True,
            "isolation": "qualified",
            "coverage_complete": True,
            "findings": [
                {
                    "key": "src/a.py:cosmetic",
                    "location": "src/a.py:1",
                    "summary": "Cosmetic typo",
                    "trigger": "always",
                    "impact": "cosmetic",
                    "frequency": "routine",
                    "evidence": "line 1",
                    "reason": "typo",
                }
            ],
        }
        | patch,
    )
    result = triage_call(execution, payload)
    assert result["verdict"] == "FAIL", non_waivable
    assert result["disposition"] == "blocked", non_waivable


def test_minor_auto_deferred_review_result_releases_dependents_and_consumes_zero_repairs(
    execution: Execution,
) -> None:
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    group = execution.group()

    triage_out = triage_call(
        execution,
        {
            "mode": "manual",
            "stage": "grouped",
            "round": str(group["id"]),
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/A_Unit/value.txt:rare-warning",
                    "location": "src/A_Unit/value.txt:1",
                    "summary": "Rare warning formatting",
                    "trigger": "non-UTF8 locale",
                    "impact": "moderate",
                    "frequency": "exceptional",
                    "evidence": "line 1",
                    "reason": "rare warning only",
                }
            ],
        },
    )
    execution.review(
        group,
        verdict=str(triage_out["verdict"]),
        raw_verdict=str(triage_out["raw_verdict"]),
        disposition=str(triage_out["disposition"]),
        deferred=triage_out["deferred"],
        deferred_by="triage",
    )
    assert ready_ids(execution) == ["B_Unit"]
    merges = cast(dict[str, Object], execution.state()["merges"])
    assert len(cast(list[str], merges["A_Unit"].get("review_attempts", ["one"]))) == 1


def test_controller_docs_enforce_shipment_focus_in_all_modes_and_stages() -> None:
    triage_doc = (ORCHESTRATE_SKILL / "references/review-triage.md").read_text()
    group_doc = (ORCHESTRATE_SKILL / "phases/review_groups.md").read_text()
    ship_doc = (ORCHESTRATE_SKILL / "phases/ship.md").read_text()
    for token in (
        "manual",
        "auto",
        "resume",
        "grouped",
        "repair",
        "shipment",
        "privacy",
        "security",
        "core workflow",
        "exposure",
        "recovery",
        "consume no",
    ):
        assert token in triage_doc.lower(), token
    assert "triage" in group_doc.lower()
    assert "scope rule" in ship_doc.lower()
