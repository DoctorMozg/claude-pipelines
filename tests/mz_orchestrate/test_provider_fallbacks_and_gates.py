from __future__ import annotations

from typing import cast

from tests.mz_orchestrate.test_execution import Execution, Json, Object
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture


def test_scoped_provider_fallback_authorizations_precedence_and_expiry(
    execution: Execution,
) -> None:
    # 1. Without any authorization, resolve returns matched=False
    unauth = execution.request(
        "resolve-none",
        {
            "from_provider": "codex",
            "role": "reviews",
            "review_id": "review-0001",
            "unit_id": "A_Unit",
            "shipment_id": "S1_Main",
            "now": "2026-12-19T16:00:00Z",
        },
    )
    out0 = cast(Object, execution.run("provider-fallback-resolve", "--request", unauth))
    assert out0["matched"] is False
    assert out0["target"] is None

    # 2. Authorize all 5 scopes: run, until_available, shipment, unit, review
    for idx, payload in enumerate(
        [
            {
                "id": "fb-run",
                "from_provider": "codex",
                "to_target": "antigravity/gemini-4-carbon",
                "scope": "run",
                "role": "any",
                "expires_at": "2026-12-19T22:00:00Z",
                "now": "2026-12-19T16:00:00Z",
            },
            {
                "id": "fb-until",
                "from_provider": "codex",
                "to_target": "claude/claude-opus-4-6",
                "scope": "until_available",
                "role": "workers",
                "expires_at": "2026-12-19T20:00:00Z",
                "now": "2026-12-19T16:01:00Z",
            },
            {
                "id": "fb-ship",
                "from_provider": "codex",
                "to_target": "antigravity/gemini-4-neon",
                "scope": "shipment",
                "shipment_id": "S1_Main",
                "role": "workers",
                "expires_at": "2026-12-19T19:00:00Z",
                "now": "2026-12-19T16:02:00Z",
            },
            {
                "id": "fb-unit",
                "from_provider": "codex",
                "to_target": "claude/claude-sonnet-4-6",
                "scope": "unit",
                "unit_id": "A_Unit",
                "role": "workers",
                "expires_at": "2026-12-19T17:00:00Z",
                "now": "2026-12-19T16:03:00Z",
            },
            {
                "id": "fb-review",
                "from_provider": "codex",
                "to_target": "antigravity/gemini-4-pro",
                "scope": "review",
                "review_id": "review-0001",
                "role": "reviews",
                "expires_at": "2026-12-19T16:30:00Z",
                "now": "2026-12-19T16:04:00Z",
            },
        ]
    ):
        req = execution.request(f"auth-{idx}", cast(Object, payload))
        execution.run("provider-fallback-authorize", "--request", req)

    # Review scope beats run scope for review-0001 before 16:30
    r_rev = execution.request(
        "res-rev",
        {
            "from_provider": "codex",
            "role": "reviews",
            "review_id": "review-0001",
            "shipment_id": "S1_Main",
            "now": "2026-12-19T16:15:00Z",
        },
    )
    out_rev = cast(Object, execution.run("provider-fallback-resolve", "--request", r_rev))
    assert out_rev["matched"] is True
    assert out_rev["target"] == "antigravity/gemini-4-pro"

    # After 16:30, review-0001 fallback has expired -> falls back to run scope!
    r_rev_exp = execution.request(
        "res-rev-exp",
        {
            "from_provider": "codex",
            "role": "reviews",
            "review_id": "review-0001",
            "shipment_id": "S1_Main",
            "now": "2026-12-19T16:35:00Z",
        },
    )
    out_rev_exp = cast(Object, execution.run("provider-fallback-resolve", "--request", r_rev_exp))
    assert out_rev_exp["matched"] is True
    assert out_rev_exp["target"] == "antigravity/gemini-4-carbon"
    assert "fb-review" in cast(list[str], out_rev_exp["expired_ids"])

    # Unit scope beats shipment/until_available/run for A_Unit before 17:00
    r_unit = execution.request(
        "res-unit",
        {
            "from_provider": "codex",
            "role": "workers",
            "unit_id": "A_Unit",
            "shipment_id": "S1_Main",
            "now": "2026-12-19T16:45:00Z",
        },
    )
    assert (
        cast(Object, execution.run("provider-fallback-resolve", "--request", r_unit))["target"]
        == "claude/claude-sonnet-4-6"
    )

    # For B_Unit in S1_Main at 17:30 (unit doesn't match), shipment scope wins
    r_ship = execution.request(
        "res-ship",
        {
            "from_provider": "codex",
            "role": "workers",
            "unit_id": "B_Unit",
            "shipment_id": "S1_Main",
            "now": "2026-12-19T17:30:00Z",
        },
    )
    assert (
        cast(Object, execution.run("provider-fallback-resolve", "--request", r_ship))["target"]
        == "antigravity/gemini-4-neon"
    )

    # For C_Unit in S2_Other at 19:30, until_available wins while primary_available is False
    r_until_off = execution.request(
        "res-until-off",
        {
            "from_provider": "codex",
            "role": "workers",
            "unit_id": "C_Unit",
            "shipment_id": "S2_Other",
            "primary_available": False,
            "now": "2026-12-19T19:30:00Z",
        },
    )
    assert (
        cast(Object, execution.run("provider-fallback-resolve", "--request", r_until_off))["target"]
        == "claude/claude-opus-4-6"
    )

    # Once primary_available is True, until_available stops matching (primary recovers!)
    r_until_back = execution.request(
        "res-until-back",
        {
            "from_provider": "codex",
            "role": "workers",
            "unit_id": "C_Unit",
            "shipment_id": "S2_Other",
            "primary_available": True,
            "now": "2026-12-19T19:35:00Z",
        },
    )
    out_back = cast(Object, execution.run("provider-fallback-resolve", "--request", r_until_back))
    assert out_back["matched"] is False
    assert out_back["action"] == "use_primary"


def test_consolidate_related_gates_at_same_revision_while_preserving_required_approvals(
    execution: Execution,
) -> None:
    req = execution.request(
        "consolidate-gates",
        {
            "current_revisions": {
                "S1_Main": "rev-aaa111",
                "S2_Child": "rev-bbb222",
            },
            "gates": [
                {
                    "id": "g-oop-a",
                    "kind": "out_of_plan",
                    "shipment": "S1_Main",
                    "revision": "rev-aaa111",
                    "approval_kind": "out_of_plan_decision",
                    "summary": "A_Unit repair budget spent",
                },
                {
                    "id": "g-quota-s1",
                    "kind": "provider_fallback",
                    "shipment": "S1_Main",
                    "revision": "rev-aaa111",
                    "approval_kind": "provider_fallback",
                    "summary": "codex out of quota for S1_Main reviews",
                },
                {
                    "id": "g-prot-retry",
                    "kind": "protected_retry",
                    "shipment": "S1_Main",
                    "revision": "rev-aaa111",
                    "approval_kind": "protected_retry",
                    "binding_digest": "f" * 64,
                    "summary": "Protected retry binding for Fix_Unit",
                },
                {
                    "id": "g-ship-push",
                    "kind": "shipment_gate",
                    "shipment": "S1_Main",
                    "revision": "rev-aaa111",
                    "approval_kind": "shipment_delivery",
                    "approved_sha": "rev-aaa111",
                    "summary": "Push and open PR for S1_Main",
                },
                {
                    "id": "g-stale",
                    "kind": "findings_gate",
                    "shipment": "S1_Main",
                    "revision": "rev-old000",
                    "approval_kind": "findings_decision",
                    "summary": "Stale findings gate from prior commit",
                },
                {
                    "id": "g-s2",
                    "kind": "findings_gate",
                    "shipment": "S2_Child",
                    "revision": "rev-bbb222",
                    "approval_kind": "findings_decision",
                    "summary": "S2_Child round 1 findings",
                },
            ],
        },
    )
    out = cast(Object, execution.run("gate-consolidate", "--request", req))

    stale = [cast(Object, g) for g in cast(list[Json], out["stale_gates"])]
    assert [g["id"] for g in stale] == ["g-stale"]

    batches = [cast(Object, b) for b in cast(list[Json], out["batches"])]
    assert len(batches) == 2
    s1_batch = next(b for b in batches if b["scope"] == "S1_Main")
    assert s1_batch["revision"] == "rev-aaa111"
    assert s1_batch["gate_ids"] == ["g-oop-a", "g-quota-s1", "g-prot-retry", "g-ship-push"]

    # Related operational prompts (g-oop-a + g-quota-s1) consolidate into one turn packet,
    # while ALL 4 distinct required approvals remain preserved and high-authority approvals
    # require explicit separate confirmation (cannot_blanket_approve=True)!
    req_approvals = [cast(Object, a) for a in cast(list[Json], s1_batch["required_approvals"])]
    assert [a["gate_id"] for a in req_approvals] == [
        "g-oop-a",
        "g-quota-s1",
        "g-prot-retry",
        "g-ship-push",
    ]
    by_id = {str(a["gate_id"]): a for a in req_approvals}
    assert by_id["g-prot-retry"]["separate_confirmation_required"] is True
    assert by_id["g-prot-retry"]["cannot_blanket_approve"] is True
    assert by_id["g-prot-retry"]["binding_digest"] == "f" * 64
    assert by_id["g-ship-push"]["separate_confirmation_required"] is True
    assert by_id["g-ship-push"]["cannot_blanket_approve"] is True
    assert by_id["g-oop-a"]["separate_confirmation_required"] is False
    assert by_id["g-quota-s1"]["separate_confirmation_required"] is False
