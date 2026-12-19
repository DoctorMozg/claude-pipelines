from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import cast

from tests.mz_orchestrate.test_execution import Execution, Object
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture

DAG_SH = Path(__file__).resolve().parents[2] / "plugins/mz-orchestrate/scripts/dag.sh"
CODEX_SH = Path(__file__).resolve().parents[2] / "plugins/mz-orchestrate/scripts/codex.sh"


def _base_dag(repo: Path, unit_overrides: Object | None = None) -> Object:
    unit: Object = {
        "id": "U1_State_Sync",
        "title": "State sync",
        "kind": "change",
        "repo": str(repo),
        "skill": "mz-dev-pipe:build",
        "spec": "Persist state atomically",
        "owns": ["src/state/*"],
        "verify": "pytest -q",
        "depends_on": [],
        "shipment": "S1_Core",
        "estimate_minutes": 15,
        "status": "pending",
    }
    if unit_overrides:
        unit.update(unit_overrides)
    return {
        "task": "2026_12_19_risk_matrix",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Core",
                "title": "Core",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "State sync works standalone",
            }
        ],
        "units": [unit],
    }


def test_dag_lint_supports_proportional_risk_and_validates_invariant_matrices_when_present(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    # 1. Low-risk unit with NO invariants array passes lint without boilerplate
    low_dag = tmp_path / "low_dag.json"
    low_dag.write_text(json.dumps(_base_dag(repo, {"risk": "low"})))
    res_low = subprocess.run(
        ["bash", str(DAG_SH), str(low_dag), "lint"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_low.returncode == 0, res_low.stderr

    # 2. High-risk unit with well-formed invariant matrix (adjacent_case + control) passes lint
    high_dag = tmp_path / "high_dag.json"
    high_dag.write_text(
        json.dumps(
            _base_dag(
                repo,
                {
                    "risk": "high",
                    "invariants": [
                        {
                            "id": "INV-atomic-replace",
                            "category": "recovery",
                            "invariant": "Interrupted save leaves previous committed file intact",
                            "adjacent_case": "Crash after temp write before os.replace",
                            "control": "Clean save replaces target and removes temp file",
                            "test_target": "tests/test_state.py::test_atomic_replace_recovery",
                        }
                    ],
                },
            )
        )
    )
    res_high = subprocess.run(
        ["bash", str(DAG_SH), str(high_dag), "lint"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_high.returncode == 0, res_high.stderr

    # 3. Invalid risk level fails lint
    bad_risk_dag = tmp_path / "bad_risk.json"
    bad_risk_dag.write_text(json.dumps(_base_dag(repo, {"risk": "extreme"})))
    res_bad_risk = subprocess.run(
        ["bash", str(DAG_SH), str(bad_risk_dag), "lint"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_bad_risk.returncode != 0
    assert "risk" in res_bad_risk.stderr

    # 4. Invariant matrix entry missing adjacent_case or control fails lint
    bad_inv_dag = tmp_path / "bad_inv.json"
    bad_inv_dag.write_text(
        json.dumps(
            _base_dag(
                repo,
                {
                    "risk": "high",
                    "invariants": [
                        {
                            "id": "INV-incomplete",
                            "category": "state",
                            "invariant": "State stays valid",
                        }
                    ],
                },
            )
        )
    )
    res_bad_inv = subprocess.run(
        ["bash", str(DAG_SH), str(bad_inv_dag), "lint"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_bad_inv.returncode != 0
    assert "invariants" in res_bad_inv.stderr


def test_high_risk_level_forces_individual_group_review_while_low_risk_groups_together(
    execution: Execution,
) -> None:
    u_low1 = cast(dict[str, object], execution.unit("A_Low"))
    u_low1["risk"] = "low"
    u_low2 = cast(dict[str, object], execution.unit("B_Low"))
    u_low2["risk"] = "low"
    u_high = cast(dict[str, object], execution.unit("C_High"))
    u_high["risk"] = "high"
    u_low3 = cast(dict[str, object], execution.unit("D_Low"))
    u_low3["risk"] = "low"
    execution.write_dag()

    execution.merge("A_Low")
    execution.merge("B_Low")
    execution.merge("C_High")
    execution.merge("D_Low")

    # A_Low and B_Low batch into one cohort; C_High stops batching and reviews alone!
    g1 = execution.group("g1")
    assert g1["units"] == ["A_Low", "B_Low"]
    g2 = execution.group("g2")
    assert g2["units"] == ["C_High"]
    g3 = execution.group("g3")
    assert g3["units"] == ["D_Low"]


def test_codex_approved_unit_contract_validates_invariant_matrix_when_supplied(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "t@example.invalid"], check=True
    )
    (repo / "README.md").write_text("hi\n")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_codex = bin_dir / "codex"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = "plugin" ]; then\n'
        "  echo 'mz-dev-pipe@1.0.0  installed, enabled'\n"
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    fake_codex.chmod(0o755)

    plan_path = tmp_path / "plan.md"
    plan_path.write_text("# Plan\n")
    tooling_path = tmp_path / "tooling.md"
    tooling_path.write_text("# Tooling\n")
    dag_path = tmp_path / "dag.json"

    dag_obj = _base_dag(
        repo,
        {
            "base_commit": base,
            "risk": "high",
            "invariants": [
                {
                    "id": "INV-lock-release",
                    "category": "resource",
                    "invariant": "File lock fd closes on exception",
                    "adjacent_case": "OSError raised while holding flock",
                    "control": "Normal lock acquisition and unlock succeeds",
                }
            ],
        },
    )
    dag_path.write_text(json.dumps(dag_obj))
    helper_path = CODEX_SH.parent / "execution.py"

    # Malformed invariant_matrix in contract.json (missing control) must be REFUSED
    bad_contract = tmp_path / "bad_contract.json"
    bad_contract.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "procedure_version": "v1",
                "approved": True,
                "task": "2026_12_19_risk_matrix",
                "unit_id": "U1_State_Sync",
                "units": dag_obj["units"],
                "source_plan": str(plan_path),
                "tooling": str(tooling_path),
                "reading_list": [str(plan_path)],
                "test_strategy": "Test lock release on error and normal control",
                "risk_level": "high",
                "invariant_matrix": [
                    {
                        "id": "INV-lock-release",
                        "category": "resource",
                        "invariant": "File lock fd closes on exception",
                        "adjacent_case": "OSError raised while holding flock",
                    }
                ],
                "helper_path": str(helper_path),
                "dag_path": str(dag_path),
            }
        )
    )
    env_file = tmp_path / "env.txt"
    env_file.write_text(
        "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
        "task: 2026_12_19_risk_matrix\n"
        "unit: U1_State_Sync\n"
        "title: State sync\n"
        "kind: change\n"
        "skill: mz-dev-pipe:build\n"
        f"repo: {repo}\n"
        f"base-commit: {base}\n"
        "branch: orch/2026_12_19_risk_matrix/U1_State_Sync\n"
        "owns: src/state/*\n"
        "verify: pytest -q\n"
        "deadline: 2026-12-19T20:00:00Z\n"
        "execution-profile: approved-unit-v1\n"
        f"execution-contract: {bad_contract}\n"
        "--- spec ---\n"
        "Persist state atomically\n"
        "END ORCH-UNIT\n"
    )
    out_bad = tmp_path / "out_bad"
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)}
    proc_bad = subprocess.run(
        ["bash", str(CODEX_SH), str(repo), "u1-bad", str(env_file), str(out_bad)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "status: REFUSED" in proc_bad.stdout

    # Valid invariant_matrix with id, category, invariant, adjacent_case, and control passes check
    good_contract = tmp_path / "good_contract.json"
    good_contract.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "procedure_version": "v1",
                "approved": True,
                "task": "2026_12_19_risk_matrix",
                "unit_id": "U1_State_Sync",
                "units": dag_obj["units"],
                "source_plan": str(plan_path),
                "tooling": str(tooling_path),
                "reading_list": [str(plan_path)],
                "test_strategy": "Test lock release on error and normal control",
                "risk_level": "high",
                "invariant_matrix": [
                    {
                        "id": "INV-lock-release",
                        "category": "resource",
                        "invariant": "File lock fd closes on exception",
                        "adjacent_case": "OSError raised while holding flock",
                        "control": "Normal lock acquisition and unlock succeeds",
                    }
                ],
                "helper_path": str(helper_path),
                "dag_path": str(dag_path),
            }
        )
    )
    env_good = tmp_path / "env_good.txt"
    env_good.write_text(env_file.read_text().replace(str(bad_contract), str(good_contract)))
    out_good = tmp_path / "out_good"
    proc_good = subprocess.run(
        ["bash", str(CODEX_SH), str(repo), "u1-good", str(env_good), str(out_good)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "status: REFUSED" not in proc_good.stdout
