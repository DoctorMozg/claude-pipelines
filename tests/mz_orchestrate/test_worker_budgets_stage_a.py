from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from tests.mz_orchestrate.test_execution import SCRIPT, Json, Object

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SCRIPT.parent
DAG_SH = SCRIPTS_DIR / "dag.sh"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _make_dag(
    repo: Path,
    units: list[Object] | None = None,
    *,
    extra: Object | None = None,
) -> Object:
    default_units: list[Object] = [
        {
            "id": "U1_Auth_Token",
            "title": "Auth token service",
            "kind": "change",
            "repo": str(repo),
            "skill": "mz-dev-pipe:build",
            "spec": "Implement token validation in src/auth.py",
            "owns": ["src/auth.py", "tests/test_auth.py"],
            "verify": "pytest tests/test_auth.py -q",
            "depends_on": [],
            "shipment": "S1_Auth",
            "estimate_minutes": 20,
            "status": "running",
            "attempts": 1,
        }
    ]
    dag: Object = {
        "task": "2026_12_20_worker_budgets_stage_a",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Auth",
                "title": "Auth shipment",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Auth token service works standalone",
            }
        ],
        "units": cast(list[Json], units if units is not None else default_units),
    }
    if extra:
        dag.update(extra)
    return dag


def _run_dag_lint(dag_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(DAG_SH), str(dag_path), "lint"],
        capture_output=True,
        text=True,
        check=False,
    )


def _run_exec(
    dag_path: Path,
    state_path: Path,
    *args: str,
    code: int = 0,
    env_over: dict[str, str] | None = None,
) -> Object:
    env = dict(os.environ)
    if env_over:
        env.update(env_over)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--dag", str(dag_path), "--state", str(state_path), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == code, f"rc={proc.returncode} out={proc.stdout} err={proc.stderr}"
    return cast(Object, json.loads(proc.stdout))


def _collect_keys_recursive(value: Json) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for k, v in value.items():
            found.add(k)
            found |= _collect_keys_recursive(v)
    elif isinstance(value, list):
        for item in value:
            found |= _collect_keys_recursive(item)
    return found


def test_m1_additive_locked_state_by_unit_attempt_and_review_identity(tmp_path: Path) -> None:
    import execution_budget  # noqa: F401
    from execution_state import Store, unit_digest

    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    dag = _make_dag(tmp_path)
    base_unit = cast(Object, cast(list[Json], dag["units"])[0])
    original_digest = unit_digest(base_unit)

    base_unit["budget_breakdown"] = {
        "implementation_minutes": 14,
        "verification_minutes": 6,
    }
    base_unit["estimate_justification"] = "Includes integration token fixture suite"
    assert unit_digest(base_unit) == original_digest

    dag_path.write_text(json.dumps(dag), encoding="utf-8")
    _run_exec(dag_path, state_path, "init")

    req_u1_a1 = tmp_path / "start-u1-a1.json"
    req_u1_a1.write_text(
        json.dumps(
            {
                "unit": "U1_Auth_Token",
                "attempt": 1,
                "phase": "test_author",
                "now_utc": "2026-12-20T03:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    started_a1 = _run_exec(dag_path, state_path, "budget-start", "--request", str(req_u1_a1))
    assert started_a1["budget_id"] == "unit:U1_Auth_Token:attempt:1"
    assert started_a1["target_minutes"] == 20
    assert started_a1["target_seconds"] == 1200

    # Parallel reviews for the same cohort do not collide with unit attempt or each other.
    for role, vendor, expected_min in (
        ("code", "codex", 5),
        ("design", None, 5),
        ("size", None, 3),
    ):
        rev_req = tmp_path / f"rev-{role}.json"
        payload: Object = {
            "review_id": "review-0001",
            "role": role,
            "round": 1,
            "units": ["U1_Auth_Token"],
            "now_utc": "2026-12-20T03:22:00Z",
        }
        if vendor is not None:
            payload["vendor"] = vendor
        rev_req.write_text(json.dumps(payload), encoding="utf-8")
        rev_out = _run_exec(dag_path, state_path, "budget-start", "--request", str(rev_req))
        assert rev_out["target_minutes"] == expected_min
        assert str(rev_out["budget_id"]).startswith("review:review-0001:")

    # Starting attempt 2 creates a distinct entry and supersedes attempt 1 cleanly.
    base_unit["attempts"] = 2
    dag_path.write_text(json.dumps(dag), encoding="utf-8")
    req_u1_a2 = tmp_path / "start-u1-a2.json"
    req_u1_a2.write_text(
        json.dumps(
            {
                "unit": "U1_Auth_Token",
                "attempt": 2,
                "phase": "implementation",
                "now_utc": "2026-12-20T03:30:00Z",
            }
        ),
        encoding="utf-8",
    )
    started_a2 = _run_exec(dag_path, state_path, "budget-start", "--request", str(req_u1_a2))
    assert started_a2["budget_id"] == "unit:U1_Auth_Token:attempt:2"

    store = Store(dag_path, state_path)
    saved_state = store.read()
    assert saved_state["schema_version"] == 1
    assert (tmp_path / "execution.json.lock").exists()
    budgets = cast(Object, saved_state["budgets"])
    entries = cast(Object, budgets["entries"])
    assert "unit:U1_Auth_Token:attempt:1" in entries
    assert "unit:U1_Auth_Token:attempt:2" in entries
    assert cast(Object, entries["unit:U1_Auth_Token:attempt:1"])["status"] == "superseded"
    assert cast(Object, entries["unit:U1_Auth_Token:attempt:2"])["status"] == "active"
    assert len([k for k in entries if k.startswith("review:review-0001:")]) == 3

    # Verify ZERO redundant countdown state is persisted on disk.
    persisted_keys = _collect_keys_recursive(budgets)
    for forbidden in ("remaining_seconds", "remaining_minutes", "countdown", "countdown_seconds"):
        assert forbidden not in persisted_keys


def test_m1_monotonic_in_process_and_persisted_utc_resume_across_restarts(tmp_path: Path) -> None:
    from execution_budget import FakeClock, budget_start, budget_status
    from execution_state import Store

    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    dag_path.write_text(json.dumps(_make_dag(tmp_path)), encoding="utf-8")
    store = Store(dag_path, state_path)

    # In-process monotonic clock immune to backward wall-clock jumps.
    clock = FakeClock(utc_epoch=1_800_000_000.0, monotonic_seconds=100.0, process_token="proc-1")
    budget_start(
        store,
        {"unit": "U1_Auth_Token", "attempt": 1, "phase": "implementation"},
        clock=clock,
    )
    # Advance monotonic by 300s (5m), while wall UTC jumps BACKWARD by 600s!
    clock.advance(monotonic_delta=300.0, utc_delta=-600.0)
    in_proc = budget_status(
        store,
        budget_id="unit:U1_Auth_Token:attempt:1",
        peek=True,
        clock=clock,
    )
    durations = cast(Object, in_proc["durations"])
    assert durations["active_seconds"] == pytest.approx(300.0)
    assert in_proc["remaining_seconds"] == pytest.approx(900.0)

    # Simulate process restart ("proc-2"): resumes from persisted UTC start at +14m (840s).
    restarted_clock = FakeClock(
        utc_epoch=1_800_000_000.0 + 840.0,
        monotonic_seconds=5.0,
        process_token="proc-2",
    )
    resumed = budget_status(
        store,
        budget_id="unit:U1_Auth_Token:attempt:1",
        peek=False,
        clock=restarted_clock,
    )
    resumed_durations = cast(Object, resumed["durations"])
    assert resumed_durations["active_seconds"] == pytest.approx(840.0)
    assert resumed["remaining_seconds"] == pytest.approx(360.0)

    # Skewed wall UTC behind last observed 840s never moves runtime backward.
    skewed_restart = FakeClock(
        utc_epoch=1_800_000_000.0 + 500.0,
        monotonic_seconds=1.0,
        process_token="proc-3",
    )
    clamped = budget_status(
        store,
        budget_id="unit:U1_Auth_Token:attempt:1",
        peek=True,
        clock=skewed_restart,
    )
    assert cast(Object, clamped["durations"])["active_seconds"] == pytest.approx(840.0)


def test_m2_planner_defaults_authoritative_estimate_and_breakdown_validation(
    tmp_path: Path,
) -> None:
    from execution_budget import DEFAULT_BUDGET_MINUTES, resolve_budget_spec

    # Exact M2 role/complexity defaults.
    assert DEFAULT_BUDGET_MINUTES["small"] == 10
    assert DEFAULT_BUDGET_MINUTES["standard"] == 20
    assert DEFAULT_BUDGET_MINUTES["complex"] == 30
    assert DEFAULT_BUDGET_MINUTES["code"] == 5
    assert DEFAULT_BUDGET_MINUTES["design"] == 5
    assert DEFAULT_BUDGET_MINUTES["re_review"] == 5
    assert DEFAULT_BUDGET_MINUTES["size"] == 3
    assert DEFAULT_BUDGET_MINUTES["research"] == 10
    assert DEFAULT_BUDGET_MINUTES["repair"] == 10
    assert DEFAULT_BUDGET_MINUTES["planning"] == 15

    # Authoritative positive estimate_minutes overrides complexity defaults.
    spec = resolve_budget_spec(
        unit={
            "id": "U1_Custom",
            "kind": "change",
            "estimate_minutes": 18,
            "budget_breakdown": {"implementation_minutes": 13, "verification_minutes": 5},
        }
    )
    assert spec["target_minutes"] == 18
    assert spec["implementation_minutes"] == 13
    assert spec["verification_minutes"] == 5

    # Invalid breakdowns rejected by both Python controller and dag.sh lint.
    bad_cases: list[tuple[Object, str]] = [
        (
            {"implementation_minutes": 10, "verification_minutes": 5},
            "budget_breakdown",
        ),
        (
            {"implementation_minutes": 0, "verification_minutes": 20},
            "implementation_minutes",
        ),
        (
            {"implementation_minutes": 22, "verification_minutes": -2},
            "verification_minutes",
        ),
        (
            {"implementation_minutes": 14, "verification_minutes": 6, "extra": 1},
            "budget_breakdown",
        ),
    ]
    for bad_breakdown, expected_token in bad_cases:
        dag_path = tmp_path / f"bad-{abs(hash(json.dumps(bad_breakdown)))}.json"
        unit_obj: Object = {
            "id": "U1_Bad_Budget",
            "title": "Bad budget",
            "kind": "change",
            "repo": str(tmp_path),
            "skill": "mz-dev-pipe:build",
            "spec": "Spec",
            "owns": ["src/a.py"],
            "verify": "pytest -q",
            "depends_on": [],
            "shipment": "S1_Auth",
            "estimate_minutes": 20,
            "budget_breakdown": bad_breakdown,
            "status": "pending",
        }
        dag_path.write_text(json.dumps(_make_dag(tmp_path, [unit_obj])), encoding="utf-8")
        lint_res = _run_dag_lint(dag_path)
        assert lint_res.returncode == 1, lint_res.stdout
        assert expected_token in lint_res.stderr

    # Valid breakdown passes dag.sh lint.
    good_dag_path = tmp_path / "good-dag.json"
    good_unit: Object = {
        "id": "U1_Good_Budget",
        "title": "Good budget",
        "kind": "change",
        "repo": str(tmp_path),
        "skill": "mz-dev-pipe:build",
        "spec": "Spec",
        "owns": ["src/a.py"],
        "verify": "pytest -q",
        "depends_on": [],
        "shipment": "S1_Auth",
        "estimate_minutes": 20,
        "budget_breakdown": {"implementation_minutes": 14, "verification_minutes": 6},
        "status": "pending",
    }
    good_dag_path.write_text(json.dumps(_make_dag(tmp_path, [good_unit])), encoding="utf-8")
    assert _run_dag_lint(good_dag_path).returncode == 0


def test_m3_sizing_bands_split_assessment_and_justification_enforcement(tmp_path: Path) -> None:
    units: list[Object] = [
        {
            "id": "U1_Preferred",
            "title": "Preferred 20m unit",
            "kind": "change",
            "repo": str(tmp_path),
            "skill": "mz-dev-pipe:build",
            "spec": "Spec 1",
            "owns": ["src/u1.py"],
            "verify": "pytest tests/test_u1.py -q",
            "depends_on": [],
            "shipment": "S1_Auth",
            "estimate_minutes": 20,
            "status": "pending",
        },
        {
            "id": "U2_Assess_Split",
            "title": "30m unit needing split assessment",
            "kind": "change",
            "repo": str(tmp_path),
            "skill": "mz-dev-pipe:build",
            "spec": "Spec 2",
            "owns": ["src/u2.py"],
            "verify": "pytest tests/test_u2.py -q",
            "depends_on": [],
            "shipment": "S1_Auth",
            "estimate_minutes": 30,
            "status": "pending",
        },
        {
            "id": "U3_Over40_Unjustified",
            "title": "45m unit without justification",
            "kind": "change",
            "repo": str(tmp_path),
            "skill": "mz-dev-pipe:build",
            "spec": "Spec 3",
            "owns": ["src/u3.py"],
            "verify": "pytest tests/test_u3.py -q",
            "depends_on": [],
            "shipment": "S1_Auth",
            "estimate_minutes": 45,
            "status": "pending",
        },
        {
            "id": "U4_Over60_Split",
            "title": "75m unit without atomic justification",
            "kind": "change",
            "repo": str(tmp_path),
            "skill": "mz-dev-pipe:build",
            "spec": "Spec 4",
            "owns": ["src/u4.py"],
            "verify": "pytest tests/test_u4.py -q",
            "depends_on": [],
            "shipment": "S1_Auth",
            "estimate_minutes": 75,
            "estimate_justification": "Large feature work across several handlers",
            "status": "pending",
        },
        {
            "id": "U5_Over60_Atomic",
            "title": "70m atomic migration with expensive suite",
            "kind": "change",
            "repo": str(tmp_path),
            "skill": "mz-dev-pipe:build",
            "spec": "Spec 5",
            "owns": ["src/u5.py"],
            "verify": "pytest -q",
            "depends_on": [],
            "shipment": "S1_Auth",
            "estimate_minutes": 70,
            "estimate_justification": (
                "Atomic schema cutover with mandatory expensive verification suite (45m)"
            ),
            "status": "pending",
        },
    ]
    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    dag_path.write_text(json.dumps(_make_dag(tmp_path, units)), encoding="utf-8")

    # Advisory assessment reports bands accurately; --require-justification exits 1 on U3.
    assessed = _run_exec(
        dag_path,
        state_path,
        "budget-assess",
        "--require-justification",
        code=1,
    )
    by_unit = cast(dict[str, Object], assessed["units"])
    assert by_unit["U1_Preferred"]["band"] == "preferred"
    assert by_unit["U2_Assess_Split"]["band"] == "assess_split"
    assert by_unit["U2_Assess_Split"]["assess_split"] is True

    assert by_unit["U3_Over40_Unjustified"]["band"] == "justification_required"
    assert by_unit["U3_Over40_Unjustified"]["missing_justification"] is True

    assert by_unit["U4_Over60_Split"]["band"] == "recommend_split"
    assert by_unit["U4_Over60_Split"]["recommend_split"] is True
    assert by_unit["U4_Over60_Split"]["missing_justification"] is False

    assert by_unit["U5_Over60_Atomic"]["band"] == "atomic_or_expensive_verification"
    assert by_unit["U5_Over60_Atomic"]["recommend_split"] is False

    # Adding justification to U3 makes --require-justification pass (exit 0).
    units[2]["estimate_justification"] = "Coupled state machine transition and full matrix test"
    dag_path.write_text(json.dumps(_make_dag(tmp_path, units)), encoding="utf-8")
    passed = _run_exec(dag_path, state_path, "budget-assess", "--require-justification", code=0)
    assert passed["ok"] is True


def test_m2_m3_documented_in_schema_planner_compiler_and_reviewer() -> None:
    schema_txt = (
        REPO_ROOT / "plugins/mz-orchestrate/skills/orchestrate/references/dag-schema.md"
    ).read_text(encoding="utf-8")
    planner_txt = (REPO_ROOT / "plugins/mz-orchestrate/agents/orchestrate-planner.md").read_text(
        encoding="utf-8"
    )
    compiler_txt = (
        REPO_ROOT / "plugins/mz-orchestrate/agents/orchestrate-plan-compiler.md"
    ).read_text(encoding="utf-8")
    reviewer_txt = (
        REPO_ROOT / "plugins/mz-orchestrate/agents/orchestrate-dag-reviewer.md"
    ).read_text(encoding="utf-8")

    for doc_name, txt in (
        ("dag-schema.md", schema_txt),
        ("orchestrate-planner.md", planner_txt),
        ("orchestrate-plan-compiler.md", compiler_txt),
        ("orchestrate-dag-reviewer.md", reviewer_txt),
    ):
        assert "10" in txt, f"missing 10m in {doc_name}"
        assert "25" in txt, f"missing 25m in {doc_name}"
        assert "40" in txt, f"missing >40m justification rule in {doc_name}"
        assert "60" in txt, f"missing >60m split recommendation rule in {doc_name}"

    assert "budget_breakdown" in schema_txt
    assert "estimate_justification" in schema_txt
    for txt in (planner_txt, compiler_txt):
        assert "10" in txt
        assert "20" in txt
        assert "30" in txt
        assert "size" in txt
        assert "3" in txt
