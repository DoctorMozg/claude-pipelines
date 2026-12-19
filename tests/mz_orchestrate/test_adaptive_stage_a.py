from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from tests.mz_orchestrate.test_execution import SCRIPT, Json, Object

SCRIPTS_DIR = SCRIPT.parent
DAG_SH = SCRIPTS_DIR / "dag.sh"
CODEX_SH = SCRIPTS_DIR / "codex.sh"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _base_two_unit_dag(
    repo: Path,
    *,
    u1_over: Object | None = None,
    u2_over: Object | None = None,
) -> Object:
    u1: Object = {
        "id": "U1_Invoice_Model",
        "title": "Invoice model",
        "kind": "change",
        "repo": str(repo),
        "skill": "mz-dev-pipe:build",
        "spec": "Create Invoice model in src/invoices/model.py",
        "owns": ["src/invoices/model.py", "tests/test_model.py"],
        "verify": "pytest tests/test_model.py -q",
        "depends_on": [],
        "shipment": "S1_Billing",
        "estimate_minutes": 15,
        "status": "pending",
    }
    u2: Object = {
        "id": "U2_Invoice_Api",
        "title": "Invoice API",
        "kind": "change",
        "repo": str(repo),
        "skill": "mz-dev-pipe:build",
        "spec": "Expose create_invoice endpoint using Invoice model",
        "owns": ["src/invoices/api.py", "tests/test_api.py"],
        "verify": "pytest tests/test_api.py -q",
        "depends_on": ["U1_Invoice_Model"],
        "shipment": "S1_Billing",
        "estimate_minutes": 20,
        "status": "pending",
    }
    if u1_over:
        u1.update(u1_over)
    if u2_over:
        u2.update(u2_over)
    return {
        "task": "2026_12_19_adaptive_stage_a",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Billing",
                "title": "Billing",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Invoice model and API work end to end",
            }
        ],
        "units": [u1, u2],
    }


def _run_dag_lint(dag_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(DAG_SH), str(dag_path), "lint"],
        capture_output=True,
        text=True,
        check=False,
    )


def _run_exec(dag_path: Path, state_path: Path, *args: str, code: int = 0) -> Object:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--dag", str(dag_path), "--state", str(state_path), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == code, (
        f"expected {code}, got {proc.returncode}: {proc.stdout}\n{proc.stderr}"
    )
    return cast(Object, json.loads(proc.stdout))


def test_m1_dag_lint_validates_typed_assumptions_references_duplicates_and_evidence_paths(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    # 1. Omitted assumptions remain valid without boilerplate
    plain_dag = tmp_path / "plain.json"
    plain_dag.write_text(json.dumps(_base_two_unit_dag(repo)))
    res_plain = _run_dag_lint(plain_dag)
    assert res_plain.returncode == 0, res_plain.stderr

    # 2. Valid typed assumptions pass lint
    valid_assumptions: list[Json] = [
        {
            "id": "A1_Model_Class",
            "dependency": "U1_Invoice_Model",
            "subject": "Invoice",
            "expected": "class Invoice(id: str, amount_cents: int)",
            "evidence_paths": ["src/invoices/model.py"],
        },
        {
            "id": "A2_Create_Helper",
            "kind": "api",
            "dependency": "U1_Invoice_Model",
            "subject": "build_invoice",
            "expected": "def build_invoice(amount_cents: int) -> Invoice",
            "evidence_paths": ["src/invoices/model.py", "tests/test_model.py"],
        },
    ]
    good_dag = tmp_path / "good.json"
    good_dag.write_text(
        json.dumps(_base_two_unit_dag(repo, u2_over={"assumptions": valid_assumptions}))
    )
    res_good = _run_dag_lint(good_dag)
    assert res_good.returncode == 0, res_good.stderr

    # 3. Duplicate assumption IDs within a unit fail lint
    dup_dag = tmp_path / "dup.json"
    dup_dag.write_text(
        json.dumps(
            _base_two_unit_dag(
                repo,
                u2_over={
                    "assumptions": [
                        valid_assumptions[0],
                        cast(Object, valid_assumptions[1]) | {"id": "A1_Model_Class"},
                    ]
                },
            )
        )
    )
    res_dup = _run_dag_lint(dup_dag)
    assert res_dup.returncode != 0
    assert "duplicate" in res_dup.stderr.lower()
    assert "A1_Model_Class" in res_dup.stderr

    # 4. Assumption referencing unknown unit or unit outside depends_on fails lint
    unknown_dep_dag = tmp_path / "unknown_dep.json"
    unknown_dep_dag.write_text(
        json.dumps(
            _base_two_unit_dag(
                repo,
                u2_over={
                    "assumptions": [
                        cast(Object, valid_assumptions[0]) | {"dependency": "U99_Missing"}
                    ]
                },
            )
        )
    )
    res_unknown = _run_dag_lint(unknown_dep_dag)
    assert res_unknown.returncode != 0
    assert "U99_Missing" in res_unknown.stderr

    not_in_deps_dag = tmp_path / "not_in_deps.json"
    not_in_deps_dag.write_text(
        json.dumps(
            _base_two_unit_dag(
                repo,
                u1_over={
                    "assumptions": [
                        {
                            "id": "A_Undeclared",
                            "dependency": "U2_Invoice_Api",
                            "subject": "api",
                            "expected": "exists",
                            "evidence_paths": ["src/invoices/api.py"],
                        }
                    ]
                },
            )
        )
    )
    res_undeclared = _run_dag_lint(not_in_deps_dag)
    assert res_undeclared.returncode != 0
    assert "depends_on" in res_undeclared.stderr

    # 5. Missing/invalid evidence_paths (empty, absolute path, or parent traversal) fail lint
    for bad_paths in ([], ["/abs/path.py"], ["../escape.py"]):
        bad_path_dag = tmp_path / "bad_paths.json"
        bad_path_dag.write_text(
            json.dumps(
                _base_two_unit_dag(
                    repo,
                    u2_over={
                        "assumptions": [
                            cast(Object, valid_assumptions[0])
                            | {"evidence_paths": cast(list[Json], bad_paths)}
                        ]
                    },
                )
            )
        )
        res_bad_path = _run_dag_lint(bad_path_dag)
        assert res_bad_path.returncode != 0
        assert "evidence_paths" in res_bad_path.stderr


def test_m1_reuses_spec_digests_dependency_identities_and_design_assertions(
    tmp_path: Path,
) -> None:
    import execution_state

    repo = tmp_path / "repo"
    repo.mkdir()
    task_dir = tmp_path / "task"
    (task_dir / "units").mkdir(parents=True)

    dag_obj = _base_two_unit_dag(
        repo,
        u1_over={"status": "merged", "head_commit": "1111111111111111111111111111111111111111"},
    )
    units_list = cast(list[Object], dag_obj["units"])
    u2_without = dict(units_list[1])
    legacy_digest = execution_state.unit_digest(u2_without)

    u2_with = dict(u2_without)
    u2_with["assumptions"] = [
        {
            "id": "A1_Invoice",
            "dependency": "U1_Invoice_Model",
            "subject": "Invoice",
            "expected": "class Invoice",
            "evidence_paths": ["src/invoices/model.py"],
        }
    ]
    with_digest = execution_state.unit_digest(u2_with)
    assert with_digest != legacy_digest

    # Omitting assumptions preserves exact legacy unit_digest
    u2_none = dict(u2_without)
    u2_none["assumptions"] = None
    assert execution_state.unit_digest(u2_none) == legacy_digest

    dag_obj["units"] = cast(list[Json], [units_list[0], u2_with])
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"
    dag_path.write_text(json.dumps(dag_obj))

    store = execution_state.Store(dag_path, state_path)
    validated = execution_state.validate_unit_assumptions(dag_obj, u2_with)
    assert len(validated) == 1
    assert validated[0]["id"] == "A1_Invoice"

    dep_id = execution_state.dependency_identity(store, u2_with)
    assert "U1_Invoice_Model" in dep_id

    # Design assertions file (.design.md) reuses spec_digest and dependency_identity
    design_md = task_dir / "units/U2_Invoice_Api.design.md"
    execution_state.write_design_assertions(
        design_md,
        unit=u2_with,
        dependency_id=dep_id,
        assertions=[
            {
                "id": "DA-1",
                "evidence": "src/invoices/model.py",
                "expected": "Invoice uses integer amount_cents",
            }
        ],
    )
    parsed = execution_state.read_design_assertions(design_md, store=store, unit=u2_with)
    assert parsed["stale"] is False
    assert parsed["spec_digest"] == with_digest
    assert len(cast(list[Json], parsed["assertions"])) == 1

    # When upstream head_commit changes, existing design assertions become stale automatically
    units_list[0]["head_commit"] = "2222222222222222222222222222222222222222"
    dag_path.write_text(json.dumps(dag_obj))
    parsed_after = execution_state.read_design_assertions(design_md, store=store, unit=u2_with)
    assert parsed_after["stale"] is True


def test_m8_records_all_scope_amendment_reasons_incl_non_path_decisions_and_deduplicates_replay(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"

    dag_obj = _base_two_unit_dag(repo)
    cast(list[Json], dag_obj["units"]).append(
        {
            "id": "U3_Invoice_Cli",
            "title": "Invoice CLI",
            "kind": "change",
            "repo": str(repo),
            "skill": "mz-dev-pipe:build",
            "spec": "CLI calling Invoice API",
            "owns": ["src/invoices/cli.py"],
            "verify": "pytest tests/test_cli.py -q",
            "depends_on": ["U2_Invoice_Api"],
            "shipment": "S1_Billing",
            "estimate_minutes": 15,
            "status": "pending",
        }
    )
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    all_reasons = (
        "upstream_contract_changed",
        "missing_planned_dependency",
        "ownership_incomplete",
        "acceptance_gap",
        "review_discovery",
        "integration_regression",
        "new_product_requirement",
    )

    for idx, reason in enumerate(all_reasons):
        req_path = tmp_path / f"amend_{idx}.json"
        payload: Object = {
            "reason": reason,
            "revision": f"rev-{idx:02d}",
            "source": "U1_Invoice_Model" if idx == 0 else f"review-{idx:04d}",
            "affected_unit": "U3_Invoice_Cli" if idx % 2 else "U2_Invoice_Api",
            "approval": "auto_refresh" if idx == 0 else "owner_approved",
            "resulting_work": "spec_refresh" if idx == 0 else "replan",
            "non_path": idx in {0, 3, 6},
            "decision": f"decision-{reason}" if idx in {0, 3, 6} else "",
            "paths": [] if idx in {0, 3, 6} else ["src/invoices/registry.py"],
            "summary": f"Recorded {reason}",
        }
        req_path.write_text(json.dumps(payload))
        out = _run_exec(dag_path, state_path, "amendment-record", "--request", str(req_path))
        assert out["deduplicated"] is False
        rec = cast(Object, out["amendment"])
        assert rec["reason"] == reason
        assert rec["shipment"] == "S1_Billing"
        expected_depth = 2 if idx % 2 else 1
        assert rec["depth"] == expected_depth

        # Replay of the exact same amendment deduplicates cleanly
        replay_out = _run_exec(dag_path, state_path, "amendment-record", "--request", str(req_path))
        assert replay_out["deduplicated"] is True
        assert cast(Object, replay_out["amendment"])["id"] == rec["id"]

    # Invalid reason fails with code 2
    bad_req = tmp_path / "bad_amend.json"
    bad_req.write_text(
        json.dumps(
            {
                "reason": "invented_reason",
                "revision": "rev-99",
                "source": "U1_Invoice_Model",
                "affected_unit": "U2_Invoice_Api",
                "approval": "owner_approved",
                "resulting_work": "replan",
            }
        )
    )
    _run_exec(dag_path, state_path, "amendment-record", "--request", str(bad_req), code=2)

    saved = cast(Object, json.loads(state_path.read_text()))
    amendments = cast(list[Object], saved["amendments"])
    assert len(amendments) == len(all_reasons)


def test_m10_metrics_instrument_depth_stale_amendments_refresh_and_preserve_historical_unknowns(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    # Part A: Historical sidecar without adaptive telemetry preserves "unknown" instead of fake 0s
    hist_dag = tmp_path / "hist_dag.json"
    hist_state = tmp_path / "hist_exec.json"
    hist_dag_obj = _base_two_unit_dag(
        repo,
        u1_over={"status": "merged"},
        u2_over={"status": "merged"},
    )
    hist_dag.write_text(json.dumps(hist_dag_obj))
    hist_state.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "dag_path": str(hist_dag.resolve()),
                "task": "2026_12_19_adaptive_stage_a",
                "merges": {},
                "groups": {},
                "checks": {},
                "phases": {},
            }
        )
    )
    hist_metrics = _run_exec(hist_dag, hist_state, "metrics")
    hist_adaptive = cast(Object, hist_metrics["adaptive"])
    hist_stale = cast(Object, hist_adaptive["stale_detections"])
    assert hist_stale["pre_dispatch"] == "unknown"
    assert hist_stale["implementation_or_review"] == "unknown"
    hist_refresh = cast(Object, hist_adaptive["refresh"])
    assert hist_refresh["duration_seconds"] == "unknown"
    assert hist_refresh["agent_calls"] == "unknown"
    assert hist_refresh["tokens"] == "unknown"
    assert hist_refresh["cache_hits"] == "unknown"
    hist_inv = cast(Object, hist_adaptive["invalidated_effort"])
    assert hist_inv["invalidated_units"] == "unknown"
    hist_by_depth = cast(Object, hist_adaptive["by_depth"])
    # Merged units in historical run with no merge/group records remain "unknown", not 0
    assert cast(Object, hist_by_depth["0"])["first_pass"] == "unknown"
    assert cast(Object, hist_by_depth["0"])["repairs"] == "unknown"

    # Part B: Instrumented adaptive run reports exact per-depth, stale, amendment & effort metrics
    act_dag = tmp_path / "act_dag.json"
    act_state = tmp_path / "act_exec.json"
    act_dag_obj = _base_two_unit_dag(
        repo,
        u1_over={"status": "merged"},
        u2_over={"status": "merged"},
    )
    act_dag.write_text(json.dumps(act_dag_obj))
    act_state.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "dag_path": str(act_dag.resolve()),
                "task": "2026_12_19_adaptive_stage_a",
                "merges": {
                    "U1_Invoice_Model": {
                        "unit": "U1_Invoice_Model",
                        "shipment": "S1_Billing",
                        "review_attempts": ["c1"],
                        "review_group": "review-0001",
                    },
                    "U2_Invoice_Api": {
                        "unit": "U2_Invoice_Api",
                        "shipment": "S1_Billing",
                        "review_attempts": ["c2a", "c2b"],
                        "review_group": "review-0003",
                        "repair_scope": {"paths": ["src/invoices/api.py"]},
                    },
                },
                "groups": {
                    "review-0001": {
                        "id": "review-0001",
                        "shipment": "S1_Billing",
                        "units": ["U1_Invoice_Model"],
                        "status": "passed",
                        "disposition": "accepted",
                        "evidence": {"verdict": "PASS"},
                    },
                    "review-0002": {
                        "id": "review-0002",
                        "shipment": "S1_Billing",
                        "units": ["U2_Invoice_Api"],
                        "status": "failed",
                        "outcome": "superseded",
                        "superseded": True,
                        "previous_disposition": "repair_required",
                    },
                    "review-0003": {
                        "id": "review-0003",
                        "shipment": "S1_Billing",
                        "units": ["U2_Invoice_Api"],
                        "status": "passed",
                        "disposition": "accepted",
                        "repair_scope": {"paths": ["src/invoices/api.py"]},
                        "evidence": {"verdict": "PASS"},
                    },
                },
                "checks": {},
                "phases": {},
                "amendments": [
                    {
                        "id": "AMD-0001",
                        "reason": "upstream_contract_changed",
                        "revision": "c1",
                        "source": "U1_Invoice_Model",
                        "affected_unit": "U2_Invoice_Api",
                        "depth": 1,
                        "shipment": "S1_Billing",
                        "approval": "auto_refresh",
                        "resulting_work": "spec_refresh",
                        "non_path": True,
                    },
                    {
                        "id": "AMD-0002",
                        "reason": "review_discovery",
                        "revision": "c2a",
                        "source": "review-0002",
                        "affected_unit": "U2_Invoice_Api",
                        "depth": 1,
                        "shipment": "S1_Billing",
                        "approval": "owner_approved",
                        "resulting_work": "repair",
                        "non_path": False,
                    },
                ],
                "reconcile": {
                    "units": {},
                    "stale_events": [
                        {"unit": "U2_Invoice_Api", "stage": "pre_dispatch", "reason": "renamed"},
                        {"unit": "U2_Invoice_Api", "stage": "pre_dispatch", "reason": "signature"},
                        {"unit": "U2_Invoice_Api", "stage": "review", "reason": "edge_case"},
                    ],
                    "refresh_events": [
                        {
                            "unit": "U2_Invoice_Api",
                            "duration_seconds": 0.125,
                            "agent_calls": 0,
                            "tokens": 0,
                        },
                        {
                            "unit": "U2_Invoice_Api",
                            "duration_seconds": 1.5,
                            "agent_calls": 1,
                            "tokens": 840,
                        },
                    ],
                    "cache_hits": 4,
                    "cache_misses": 2,
                    "invalidated_events": [
                        {
                            "unit": "U2_Invoice_Api",
                            "attempts": 1,
                            "duration_seconds": 320.0,
                            "preserved": True,
                        }
                    ],
                },
            }
        )
    )
    act_metrics = _run_exec(act_dag, act_state, "metrics")
    adaptive = cast(Object, act_metrics["adaptive"])

    by_depth = cast(Object, adaptive["by_depth"])
    d0 = cast(Object, by_depth["0"])
    d1 = cast(Object, by_depth["1"])
    assert d0["first_pass"] == 1
    assert d0["repairs"] == 0
    assert d1["first_pass"] == 0
    assert d1["repairs"] == 1

    stale = cast(Object, adaptive["stale_detections"])
    assert stale["pre_dispatch"] == 2
    assert stale["review"] == 1
    assert stale["implementation_or_review"] == 1

    causes = cast(Object, adaptive["amendments_by_cause"])
    assert causes["total"] == 2
    assert causes["upstream_contract_changed"] == 1
    assert causes["review_discovery"] == 1
    assert causes["ownership_incomplete"] == 0

    ref = cast(Object, adaptive["refresh"])
    assert ref["count"] == 2
    assert pytest.approx(cast(float, ref["duration_seconds"]), rel=1e-3) == 1.625
    assert ref["agent_calls"] == 1
    assert ref["tokens"] == 840
    assert ref["cache_hits"] == 4
    assert ref["cache_misses"] == 2

    effort = cast(Object, adaptive["invalidated_effort"])
    assert effort["invalidated_units"] == 1
    assert effort["invalidated_attempts"] == 1
    assert effort["invalidated_duration_seconds"] == 320.0
    assert effort["preserved_units"] == 1

    # Part C: Agent-backed refresh missing token telemetry preserves tokens == "unknown"
    unmeasured = cast(Object, json.loads(act_state.read_text()))
    rec_obj = cast(Object, unmeasured["reconcile"])
    rec_obj["refresh_events"] = [
        {"unit": "U2_Invoice_Api", "duration_seconds": 0.9, "agent_calls": 1, "tokens": None}
    ]
    act_state.write_text(json.dumps(unmeasured))
    part_c = _run_exec(act_dag, act_state, "metrics")
    ref_c = cast(Object, cast(Object, part_c["adaptive"])["refresh"])
    assert ref_c["agent_calls"] == 1
    assert ref_c["tokens"] == "unknown"
