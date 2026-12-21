from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from tests.mz_orchestrate.test_execution import Execution, Object
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture

ORCH = Path(__file__).resolve().parents[2] / "plugins/mz-orchestrate/scripts/orch.py"
_spec = importlib.util.spec_from_file_location("orch_nav", ORCH)
assert _spec is not None
assert _spec.loader is not None
orch_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(orch_module)


def orch(*args: str | Path) -> str:
    result = subprocess.run(
        [sys.executable, str(ORCH), *map(str, args)],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return result.stdout


def next_steps(execution: Execution) -> list[Object]:
    out = orch("next", "--dag", execution.dag, "--state", execution.sidecar, "--json")
    return cast(list[Object], json.loads(out)["steps"])


def lines(steps: list[Object]) -> str:
    return "\n".join(f"{s['step']} {s['command']}" for s in steps)


class TestApi:
    def test_lists_commands_of_all_three_scripts(self) -> None:
        out = orch("api")
        for known in (
            "execution.py:",
            "wave-checkpoint",
            "dag.sh:",
            "ship-mark",
            "integrate.sh:",
            "retract",
        ):
            assert known in out

    def test_term_filters_by_substring(self) -> None:
        out = orch("api", "gate")
        assert "gate-policy" in out
        assert "wave-checkpoint" not in out

    def test_exact_command_prints_full_help(self) -> None:
        out = orch("api", "wave-checkpoint")
        assert "--shipment" in out
        assert "--no-auto-refresh" in out

    def test_exact_name_shared_by_two_scripts_shows_both(self) -> None:
        out = orch("api", "ready")
        assert "--include-held" in out
        assert "dag.sh ready" in out

    def test_every_command_has_a_purpose(self) -> None:
        index = orch_module.ApiIndex()
        missing = [(s, n) for s, n, _ in index.rows if not index.purpose(s, n)]
        assert missing == []

    def test_term_also_matches_purpose_text(self) -> None:
        out = orch("api", "overdue")
        assert "budget-status" in out
        assert "lists overdue units" in out

    def test_unknown_term_says_so(self) -> None:
        assert "no command matches" in orch("api", "zzz-nothing")


class TestNext:
    def test_fresh_run_dispatches_ready_units(self, execution: Execution) -> None:
        execution.unit("A_Unit")
        execution.unit("B_Unit", "A_Unit")
        text = lines(next_steps(execution))
        assert "dispatch unit A_Unit" in text
        assert "B_Unit" not in text

    def test_open_gate_withholds_the_unit_and_dependents_only(self, execution: Execution) -> None:
        execution.unit("A_Unit")
        execution.unit("B_Unit", "A_Unit")
        execution.unit("C_Unit")
        request = execution.request(
            "open", {"op": "open", "gate_kind": "owns_extension", "unit": "A_Unit"}
        )
        execution.run("gate-policy", "--request", request)
        text = lines(next_steps(execution))
        assert "present batched gate: GATE-0001" in text
        assert "dispatch unit C_Unit" in text
        assert "dispatch unit A_Unit" not in text
        assert "B_Unit" not in text

    def test_auto_wave_checkpoint_names_the_command(self, execution: Execution) -> None:
        unit = execution.unit("A_Unit")
        unit["planning_tier"] = "partial"  # type: ignore[typeddict-unknown-key]
        execution.write_dag()
        text = lines(next_steps(execution))
        assert "wave-checkpoint --shipment S1_Main" in text
        assert "dispatch unit A_Unit" not in text

    def test_overdue_worker_is_flagged(self, execution: Execution) -> None:
        unit = execution.unit("A_Unit")
        unit["status"] = "running"
        execution.write_dag()
        request = execution.request(
            "budget",
            {"unit": "A_Unit", "attempt": 1, "phase": "work", "now_utc": "2020-01-01T00:00:00Z"},
        )
        execution.run("budget-start", "--request", request)
        text = lines(next_steps(execution))
        assert "A_Unit is" in text
        assert "past its budget" in text

    def test_running_units_alone_mean_wait(self, execution: Execution) -> None:
        unit = execution.unit("A_Unit")
        unit["status"] = "running"
        execution.write_dag()
        assert "wait for results of A_Unit" in lines(next_steps(execution))

    def test_returned_result_is_merged_first(self, execution: Execution) -> None:
        unit = execution.unit("A_Unit")
        unit["status"] = "done"
        execution.write_dag()
        assert "unit A_Unit returned a result" in lines(next_steps(execution))

    def test_all_merged_and_reviewed_ships(self, execution: Execution) -> None:
        execution.merge("A_Unit")
        group = execution.group()
        pending = lines(next_steps(execution))
        assert f"review group {group['id']} waits" in pending
        assert "ship it" not in pending
        execution.review(group)
        assert "shipment S1_Main has every unit merged and reviewed" in lines(next_steps(execution))

    def test_finished_run_reports_complete(self, execution: Execution) -> None:
        execution.merge("A_Unit")
        execution.review(execution.group())
        dag = json.loads(execution.dag.read_text())
        dag["shipments"][0]["status"] = "landed"
        execution.dag.write_text(json.dumps(dag))
        assert [s["step"] for s in next_steps(execution)] == [
            "run complete: write the final report"
        ]

    def test_task_dir_finds_both_files(self, execution: Execution, tmp_path: Path) -> None:
        execution.unit("A_Unit")
        (tmp_path / "execution.json").write_bytes(execution.sidecar.read_bytes())
        text = orch("next", "--task-dir", tmp_path)
        assert "dispatch unit A_Unit" in text
        assert text.startswith("EXEC = ")

    def test_missing_paths_is_an_error(self) -> None:
        with pytest.raises(subprocess.CalledProcessError):
            orch("next")
