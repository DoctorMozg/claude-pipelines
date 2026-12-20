from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

from tests.mz_orchestrate.test_dag import BASH
from tests.mz_orchestrate.test_execution import SCRIPT, Execution, ready_ids
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SCRIPT.parent
CODEX_SH = SCRIPTS_DIR / "codex.sh"
DAG_VIEW = SCRIPTS_DIR / "dag_view.py"
CLAUDE_HOOK_SH = REPO_ROOT / "plugins/mz-base/scripts/worker-budget-hook.sh"
HOOK_PY = REPO_ROOT / "plugins/mz-base/scripts/worker_budget_hook.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import execution_budget as eb  # noqa: E402
from execution_state import ExecutionError, Store  # noqa: E402


def _load_hook_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("worker_budget_hook_under_test", HOOK_PY)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    (repo / ".gitignore").write_text("/.mz/\n", encoding="utf-8")
    (repo / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _write_simple_dag(
    dag_path: Path,
    repo: Path,
    *,
    task: str = "2026_12_20_reg_test",
    units: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    dag_obj: dict[str, Any] = {
        "schema_version": 1,
        "task": task,
        "project": str(repo),
        "delivery": "local",
        "shipments": [{"id": "S1", "title": "S1", "repo": str(repo), "status": "running"}],
        "units": units
        or [
            {
                "id": "U1",
                "title": "Primary unit",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Implement feature",
                "owns": ["src/**"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1",
                "estimate_minutes": 20,
                "status": "running",
                "attempts": 1,
            }
        ],
    }
    dag_path.write_text(json.dumps(dag_obj, indent=2) + "\n", encoding="utf-8")
    return dag_obj


def _exec_cli(dag_path: Path, state_path: Path, *args: str) -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--dag", str(dag_path), "--state", str(state_path), *args],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"EXEC {args} failed ({proc.returncode}): {proc.stdout} {proc.stderr}"
    )
    return cast(dict[str, Any], json.loads(proc.stdout))


def test_item1_controller_budget_start_worktree_compatible_with_approved_unit_cli(
    tmp_path: Path,
) -> None:
    """P0 #1: Controller `budget-start --worktree` must not break `approved-unit-v1` worker
    `phase-save` / `check` / `phase-resume` called with `--dag <ctrl_dag>`."""
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)
    wt = tmp_path / "wt-u1"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "orch/t/U1", str(wt), base_sha],
        check=True,
    )

    ctrl_dag = tmp_path / "ctrl_dag.json"
    ctrl_state = tmp_path / "ctrl_execution.json"
    _write_simple_dag(ctrl_dag, repo)
    ctrl_store = Store(ctrl_dag, ctrl_state)

    eb.budget_start(ctrl_store, {"unit": "U1", "worktree": str(wt)})
    worker_state = wt / ".mz/orchestrate/execution.json"
    assert worker_state.is_file()

    # 1. Direct Store(ctrl_dag, worker_state).read() must succeed
    loaded = Store(ctrl_dag, worker_state).read()
    assert "unit:U1:attempt:1" in cast(dict[str, Any], loaded["budgets"])["entries"]

    # 2. Real CLI approved-unit-v1 phase-save, check, and phase-resume with --dag <ctrl_dag>
    brief = wt / ".mz/orchestrate/unit.md"
    brief.write_text("# Unit U1\n", encoding="utf-8")
    phase_req = tmp_path / "phase-save.json"
    phase_req.write_text(
        json.dumps(
            {
                "unit": "U1",
                "phase": "test_author",
                "worktree": str(wt),
                "status": "complete",
                "procedure_version": "v1",
                "dependency_identity": {},
                "inputs": [str(brief)],
                "artifacts": [str(brief)],
            }
        ),
        encoding="utf-8",
    )
    saved = _exec_cli(ctrl_dag, worker_state, "phase-save", "--request", str(phase_req))
    assert saved["phase"] == "test_author"
    assert "budget" in saved

    resumed = _exec_cli(
        ctrl_dag,
        worker_state,
        "phase-resume",
        "--unit",
        "U1",
        "--phase",
        "test_author",
        "--worktree",
        str(wt),
    )
    assert resumed["status"] == "complete"
    assert "budget" in resumed

    chk_req = tmp_path / "chk.json"
    chk_req.write_text(
        json.dumps(
            {
                "id": "unit-verify-U1",
                "worktree": str(wt),
                "command": "true",
                "timeout_seconds": 30,
                "cache_context": None,
            }
        ),
        encoding="utf-8",
    )
    chk = _exec_cli(ctrl_dag, worker_state, "check", "--request", str(chk_req))
    assert chk["exit_code"] == 0

    # 3. Worker hook using budget-context.json (dag.snapshot.json) also succeeds cleanly
    env = os.environ | {"CLAUDE_PLUGIN_ROOT": str(REPO_ROOT / "plugins/mz-base")}
    hook_proc = subprocess.run(
        [BASH, str(CLAUDE_HOOK_SH)],
        input=json.dumps({"hook_event_name": "SessionStart", "cwd": str(wt)}),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert "Worker time budget active" in hook_proc.stdout

    # 4. A genuinely different DAG (different task) is STILL rejected
    foreign_dag = tmp_path / "foreign_dag.json"
    _write_simple_dag(foreign_dag, repo, task="2026_12_20_different_task")
    with pytest.raises(ExecutionError, match="different DAG"):
        Store(foreign_dag, worker_state).read()


def test_item2_post_extension_every_five_active_minutes_overdue_reminders(
    tmp_path: Path,
) -> None:
    """P0 #2: Post-extension 5-minute overdue reminders must resume every 5 active minutes
    past extended target even after pre-extension overdue_5m/10m have already fired."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    wt = tmp_path / "wt"
    wt.mkdir()
    dag_path = tmp_path / "dag.json"
    ctrl_state = tmp_path / "ctrl_execution.json"
    _write_simple_dag(dag_path, repo)
    store = Store(dag_path, ctrl_state)
    clock = eb.FakeClock(utc_epoch=1_800_000_000.0, monotonic_seconds=0.0, process_token="p0-ext")

    eb.budget_start(store, {"unit": "U1", "worktree": str(wt)}, clock=clock)

    # 1. Advance to 25m active -> crosses warn_80, warn_95, target_100, overdue_5m
    clock.advance(25 * 60.0)
    s25 = eb.budget_status(store, unit_id="U1", clock=clock)
    assert s25["reminder_due"] is True
    assert "overdue_5m" in cast(list[str], s25["coalesced_thresholds"])

    # 2. Grant +10m controller extension -> effective target = 30m
    eb.budget_extend(
        store,
        {
            "unit": "U1",
            "add_minutes": 10,
            "reason": "mandatory test suite",
            "evidence": "pytest running",
            "authorized_by": "controller",
        },
        clock=clock,
    )

    # 3. Insert an evidenced 10m wait from 25m..35m wall (still 25m active) -> paused, no reminder
    eb.budget_wait(
        store,
        {"unit": "U1", "action": "start", "wait_id": "q1", "kind": "quota_wait", "evidence": "429"},
        clock=clock,
    )
    clock.advance(10 * 60.0)
    assert eb.budget_status(store, unit_id="U1", clock=clock)["reminder_due"] is False
    eb.budget_wait(store, {"unit": "U1", "action": "end", "wait_id": "q1"}, clock=clock)

    # 4. Advance +5m active -> 30m active -> emits extended_target_30m
    clock.advance(5 * 60.0)
    s30 = eb.budget_status(store, unit_id="U1", clock=clock)
    assert s30["reminder_due"] is True
    assert s30["coalesced_thresholds"] == ["extended_target_30m"]

    # 5. Advance +5m active -> 35m active (+5m overdue past 30m extended target) -> MUST FIRE!
    clock.advance(5 * 60.0)
    s35 = eb.budget_status(store, unit_id="U1", clock=clock)
    assert s35["reminder_due"] is True
    assert len(cast(list[str], s35["coalesced_thresholds"])) == 1
    assert "overdue +5m" in str(s35["reminder_message"])

    # 6. Advance +5m active -> 40m active (+10m overdue past 30m extended target) -> MUST FIRE!
    clock.advance(5 * 60.0)
    s40 = eb.budget_status(store, unit_id="U1", clock=clock)
    assert s40["reminder_due"] is True
    assert "overdue +10m" in str(s40["reminder_message"])

    # 7. Second extension (+10m -> 40m target) + 5m active (45m active, +5m past 40m) -> MUST FIRE!
    eb.budget_extend(
        store,
        {
            "unit": "U1",
            "add_minutes": 10,
            "reason": "final integration suite",
            "evidence": "suite phase 2",
            "authorized_by": "controller",
        },
        clock=clock,
    )
    clock.advance(5 * 60.0)  # 45m active = +5m overdue past 40m target
    s45 = eb.budget_status(store, unit_id="U1", clock=clock)
    assert s45["reminder_due"] is True
    assert "overdue +5m" in str(s45["reminder_message"])

    # 8. Also verify worker_budget_hook._fallback_eval fires post-extension overdue reminders
    hook_mod = _load_hook_module()
    ctx = json.loads((wt / ".mz/orchestrate/budget-context.json").read_text(encoding="utf-8"))
    # Simulate worker local state at 25m active -> overdue_5m -> extended +10m -> 35m active
    w_state_path = Path(ctx["state_path"])
    w_data = json.loads(w_state_path.read_text(encoding="utf-8"))
    w_entry = w_data["budgets"]["entries"]["unit:U1:attempt:1"]
    base_ep = eb.parse_utc_timestamp(w_entry["started_at_utc"])
    w_entry["emitted_thresholds"] = [
        "warn_80",
        "warn_95",
        "target_100",
        "overdue_5m",
        "extended_target_30m",
    ]
    w_entry["extension_seconds"] = 600.0
    w_state_path.write_text(json.dumps(w_data), encoding="utf-8")
    old_fake = os.environ.get("MZ_BUDGET_FAKE_NOW_UTC")
    os.environ["MZ_BUDGET_FAKE_NOW_UTC"] = str(base_ep + 35 * 60.0)
    try:
        fb_res = hook_mod._fallback_eval(
            {"state_path": str(w_state_path), "budget_id": "unit:U1:attempt:1"}, consume=True
        )
    finally:
        if old_fake is None:
            os.environ.pop("MZ_BUDGET_FAKE_NOW_UTC", None)
        else:
            os.environ["MZ_BUDGET_FAKE_NOW_UTC"] = old_fake
    assert fb_res is not None
    assert fb_res["reminder_due"] is True


def test_item3_exec_check_records_verification_spans_resolves_context_and_skips_reused(
    tmp_path: Path,
) -> None:
    """P0 #3: `EXEC check` and `EXEC check-status` must record verification spans without
    manual `record_verification_span`, resolve `unit` from `budget-context.json` when omitted,
    and skip recording cached (`reused: True`) hits."""
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)
    wt = tmp_path / "wt-check"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "orch/t/U1", str(wt), base_sha],
        check=True,
    )
    dag_path = tmp_path / "dag.json"
    ctrl_state = tmp_path / "ctrl_execution.json"
    _write_simple_dag(dag_path, repo)
    eb.budget_start(Store(dag_path, ctrl_state), {"unit": "U1", "worktree": str(wt)})
    worker_state = wt / ".mz/orchestrate/execution.json"

    # Worker check omitting "unit" and using arbitrary id "pytest-main" (per approved_unit.md)
    req_file = tmp_path / "pytest-req.json"
    req_payload = {
        "id": "pytest-main",
        "worktree": str(wt),
        "command": "python3 -c 'import time; time.sleep(0.12)'",
        "timeout_seconds": 30,
        "cache_context": {"complete": True, "toolchain": "py3", "extra_inputs": []},
    }
    req_file.write_text(json.dumps(req_payload), encoding="utf-8")

    out1 = _exec_cli(dag_path, worker_state, "check", "--request", str(req_file))
    assert out1["exit_code"] == 0
    assert out1["reused"] is False

    w_raw1 = json.loads(worker_state.read_text(encoding="utf-8"))
    entry1 = w_raw1["budgets"]["entries"]["unit:U1:attempt:1"]
    assert len(entry1["verification_intervals"]) == 1
    assert entry1["recorded_check_seconds"] >= 0.1
    st1 = eb.budget_status(Store(dag_path, worker_state), unit_id="U1", peek=True)
    assert cast(dict[str, Any], st1["durations"])["verification_seconds"] >= 0.1

    # Re-run identical cacheable check -> cache hit (reused: True) must NOT add duplicate span
    out2 = _exec_cli(dag_path, worker_state, "check", "--request", str(req_file))
    assert out2["reused"] is True
    w_raw2 = json.loads(worker_state.read_text(encoding="utf-8"))
    entry2 = w_raw2["budgets"]["entries"]["unit:U1:attempt:1"]
    assert len(entry2["verification_intervals"]) == 1

    # Also test durable check-start / check-status records verification span once (idempotent)
    durable_req = tmp_path / "durable-req.json"
    durable_req.write_text(
        json.dumps(
            {
                "id": "durable-verify",
                "worktree": str(wt),
                "command": "python3 -c 'import time; time.sleep(0.08)'",
                "timeout_seconds": 30,
                "cache_context": None,
            }
        ),
        encoding="utf-8",
    )
    _exec_cli(dag_path, worker_state, "check-start", "--request", str(durable_req))
    import time as _time

    for _ in range(30):
        st_chk = _exec_cli(dag_path, worker_state, "check-status", "--request", str(durable_req))
        if st_chk.get("status") == "complete":
            break
        _time.sleep(0.05)
    assert st_chk.get("status") == "complete"
    # Poll check-status a second time after completion -> must NOT duplicate the span
    _exec_cli(dag_path, worker_state, "check-status", "--request", str(durable_req))
    w_raw3 = json.loads(worker_state.read_text(encoding="utf-8"))
    assert len(w_raw3["budgets"]["entries"]["unit:U1:attempt:1"]["verification_intervals"]) == 2


def test_item4_multi_round_review_group_supersedes_prior_incomplete_round_and_requires_report(
    execution: Execution,
) -> None:
    """P0 #4: Round 2 complete coverage must supersede Round 1 incomplete coverage so
    `review-result` passes, and a started reviewer with `coverage_report: None` fails coverage."""
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    group = execution.group()
    gid = str(group["id"])

    # Round 1: design completes, code starts
    execution.run(
        "budget-start",
        "--request",
        execution.request(
            "r1-code",
            {"review_id": gid, "role": "code", "round": 1, "now_utc": "2026-12-20T01:00:00Z"},
        ),
    )
    execution.run(
        "budget-start",
        "--request",
        execution.request(
            "r1-design",
            {"review_id": gid, "role": "design", "round": 1, "now_utc": "2026-12-20T01:00:00Z"},
        ),
    )
    execution.run(
        "budget-report",
        "--request",
        execution.request(
            "r1-design-rep",
            {
                "budget_id": f"review:{gid}:design:round:1",
                "now_utc": "2026-12-20T01:03:00Z",
                "reviewed_scope": ["src/A_Unit/value.txt"],
                "unreviewed_scope": [],
                "coverage_complete": True,
                "status": "completed",
            },
        ),
    )

    # Before code reports ANY coverage (`coverage_report is None`), coverage MUST be incomplete!
    pre_rep_sum = cast(dict[str, Any], execution.run("budget-group-summary", "--group", gid))
    assert pre_rep_sum["all_coverage_complete"] is False
    assert f"review:{gid}:code:round:1" in cast(
        list[str], pre_rep_sum["incomplete_coverage_reviewers"]
    )

    # Round 1 code reports incomplete coverage -> review-result fails with exit 4
    execution.run(
        "budget-report",
        "--request",
        execution.request(
            "r1-code-partial",
            {
                "budget_id": f"review:{gid}:code:round:1",
                "now_utc": "2026-12-20T01:06:00Z",
                "reviewed_scope": [],
                "unreviewed_scope": ["src/A_Unit/value.txt"],
                "coverage_complete": False,
                "status": "completed",
            },
        ),
    )
    execution.review(group, code=4, verdict="PASS")

    # Dispatch Round 2 for code reviewer -> completes with 100% coverage
    execution.run(
        "budget-start",
        "--request",
        execution.request(
            "r2-code",
            {"review_id": gid, "role": "code", "round": 2, "now_utc": "2026-12-20T01:07:00Z"},
        ),
    )
    execution.run(
        "budget-report",
        "--request",
        execution.request(
            "r2-code-done",
            {
                "budget_id": f"review:{gid}:code:round:2",
                "now_utc": "2026-12-20T01:10:00Z",
                "reviewed_scope": ["src/A_Unit/value.txt"],
                "unreviewed_scope": [],
                "coverage_complete": True,
                "status": "completed",
            },
        ),
    )

    r2_sum = cast(dict[str, Any], execution.run("budget-group-summary", "--group", gid))
    assert r2_sum["all_coverage_complete"] is True
    assert r2_sum["incomplete_coverage_reviewers"] == []

    execution.review(group, verdict="PASS")
    passed_rec = cast(dict[str, Any], execution.state()["groups"])[gid]
    assert passed_rec["status"] == "passed"
    assert ready_ids(execution) == ["B_Unit"]


def test_item5_historical_calibration_from_real_store_execution_json_files(
    tmp_path: Path,
) -> None:
    """P0 #5: `load_historical_budget_samples` + `calibrate_budgets` must resolve unit metadata
    from real `Store` `execution.json` files (via `dag_path`), distinguish `small` vs `complex`,
    and exclude active/paused and group-review entries."""
    repo = tmp_path / "repo"
    repo.mkdir()
    hist_paths: list[Path] = []

    for idx, (small_mins, complex_mins) in enumerate([(8, 32), (9, 36), (10, 40), (11, 44)]):
        run_dir = tmp_path / f"hist_{idx}"
        run_dir.mkdir()
        h_dag = run_dir / "dag.json"
        h_state = run_dir / "execution.json"
        _write_simple_dag(
            h_dag,
            repo,
            task=f"hist_task_{idx}",
            units=[
                {
                    "id": "U_Small",
                    "title": "Small unit",
                    "kind": "change",
                    "repo": str(repo),
                    "skill": "mz-dev-pipe:build",
                    "spec": "Small",
                    "owns": ["a.py"],
                    "verify": "true",
                    "depends_on": [],
                    "shipment": "S1",
                    "estimate_minutes": 10,
                    "status": "merged",
                    "attempts": 1,
                },
                {
                    "id": "U_Complex",
                    "title": "Complex unit",
                    "kind": "change",
                    "repo": str(repo),
                    "skill": "mz-dev-pipe:build",
                    "spec": "Complex",
                    "owns": ["a.py", "b.py", "c.py"],
                    "risk": "high",
                    "verify": "true",
                    "depends_on": [],
                    "shipment": "S1",
                    "estimate_minutes": 30,
                    "status": "merged",
                    "attempts": 1,
                },
                {
                    "id": "U_StillActive",
                    "title": "Still active older unit",
                    "kind": "change",
                    "repo": str(repo),
                    "skill": "mz-dev-pipe:build",
                    "spec": "Active",
                    "owns": ["x.py"],
                    "verify": "true",
                    "depends_on": [],
                    "shipment": "S1",
                    "estimate_minutes": 10,
                    "status": "running",
                    "attempts": 1,
                },
            ],
        )
        st = Store(h_dag, h_state)
        clk = eb.FakeClock(utc_epoch=1_790_000_000.0 + idx * 10000, monotonic_seconds=0.0)
        eb.budget_start(st, {"unit": "U_Small"}, clock=clk)
        eb.budget_start(st, {"unit": "U_Complex"}, clock=clk)
        eb.budget_start(st, {"unit": "U_StillActive"}, clock=clk)
        eb.budget_start(
            st,
            {"review_id": "review-0001", "role": "size", "unit": "U_Small", "round": 1},
            clock=clk,
        )

        clk.advance(3 * 60.0)
        eb.budget_report(
            st,
            {"review_id": "review-0001", "role": "size", "unit": "U_Small", "status": "completed"},
            clock=clk,
        )
        clk.advance((small_mins - 3) * 60.0)
        eb.budget_report(st, {"unit": "U_Small", "status": "completed"}, clock=clk)
        clk.advance((complex_mins - small_mins) * 60.0)
        eb.budget_report(st, {"unit": "U_Complex", "status": "completed"}, clock=clk)
        # Note: U_StillActive stays status="active" in execution.json!
        hist_paths.append(h_state)

    target_dag_path = tmp_path / "target_dag.json"
    target_dag = _write_simple_dag(
        target_dag_path,
        repo,
        task="new_plan",
        units=[
            {
                "id": "New_Small",
                "title": "New small",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "S",
                "owns": ["one.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1",
                "estimate_minutes": 10,
            },
            {
                "id": "New_Complex",
                "title": "New complex",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "C",
                "owns": ["1.py", "2.py"],
                "risk": "high",
                "verify": "true",
                "depends_on": [],
                "shipment": "S1",
                "estimate_minutes": 30,
            },
        ],
    )

    samples = eb.load_historical_budget_samples(hist_paths)
    cal = eb.calibrate_budgets(target_dag, historical_records=samples)
    assert cal["clean_sample_count"] == 8  # 4 small + 4 complex (0 active, 0 size reviews!)
    cal_units = cast(dict[str, Any], cal["units"])
    assert cal_units["New_Small"]["source"] == "historical"
    assert cal_units["New_Small"]["complexity"] == "small"
    assert cal_units["New_Small"]["sample_count"] == 4
    assert 8.0 <= cal_units["New_Small"]["observed_median_active_minutes"] <= 11.0

    assert cal_units["New_Complex"]["source"] == "historical"
    assert cal_units["New_Complex"]["complexity"] == "complex"
    assert cal_units["New_Complex"]["sample_count"] == 4
    assert 35.0 <= cal_units["New_Complex"]["observed_median_active_minutes"] <= 42.0


def test_item6_controller_waits_visible_to_worker_and_budget_sync_closes_open_waits(
    tmp_path: Path,
) -> None:
    """P0 #6: Controller-recorded waits & completions must pause/stop worker hooks and
    `_fallback_eval`, and `budget_sync` across open->closed transitions must close waits."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    wt = tmp_path / "wt"
    wt.mkdir()
    dag_path = tmp_path / "dag.json"
    ctrl_state = tmp_path / "ctrl_execution.json"
    _write_simple_dag(dag_path, repo)
    ctrl_store = Store(dag_path, ctrl_state)

    t0 = 1_800_100_000.0
    clock = eb.FakeClock(utc_epoch=t0, monotonic_seconds=0.0, process_token="p0-split")
    eb.budget_start(ctrl_store, {"unit": "U1", "worktree": str(wt)}, clock=clock)

    ctx = json.loads((wt / ".mz/orchestrate/budget-context.json").read_text(encoding="utf-8"))
    worker_store = Store(Path(ctx["dag_path"]), Path(ctx["state_path"]))

    # 1. Advance 5m active, then controller records open quota_wait in ctrl_state; advance 15m wall
    clock.advance(5 * 60.0)
    eb.budget_wait(
        ctrl_store,
        {
            "unit": "U1",
            "action": "start",
            "wait_id": "ctrl-q1",
            "kind": "quota_wait",
            "evidence": "429",
        },
        clock=clock,
    )
    clock.advance(15 * 60.0)  # 20m wall, still 5m active!

    w_status = eb.budget_status(
        worker_store,
        budget_id="unit:U1:attempt:1",
        transport="worker_hook",
        controller_state_path=ctrl_state,
        clock=clock,
    )
    assert w_status["status"] == "paused"
    assert cast(dict[str, Any], w_status["durations"])["active_seconds"] == pytest.approx(300.0)
    assert w_status["reminder_due"] is False

    # Also check worker_budget_hook._fallback_eval while paused on controller wait!
    hook_mod = _load_hook_module()
    old_fake = os.environ.get("MZ_BUDGET_FAKE_NOW_UTC")
    os.environ["MZ_BUDGET_FAKE_NOW_UTC"] = str(clock.utc_epoch())
    try:
        fb_paused = hook_mod._fallback_eval(ctx, consume=True)
    finally:
        if old_fake is None:
            os.environ.pop("MZ_BUDGET_FAKE_NOW_UTC", None)
        else:
            os.environ["MZ_BUDGET_FAKE_NOW_UTC"] = old_fake
    assert fb_paused is not None
    assert fb_paused["status"] == "paused"
    assert fb_paused["reminder_due"] is False

    # Controller ends wait; +11m active -> 16m active -> _fallback_eval fires warn_80 + delivery_log
    eb.budget_wait(ctrl_store, {"unit": "U1", "action": "end", "wait_id": "ctrl-q1"}, clock=clock)
    clock.advance(11 * 60.0)
    os.environ["MZ_BUDGET_FAKE_NOW_UTC"] = str(clock.utc_epoch())
    try:
        fb_fire = hook_mod._fallback_eval(ctx, consume=True)
    finally:
        if old_fake is None:
            os.environ.pop("MZ_BUDGET_FAKE_NOW_UTC", None)
        else:
            os.environ["MZ_BUDGET_FAKE_NOW_UTC"] = old_fake
    assert fb_fire is not None
    assert fb_fire["reminder_due"] is True
    w_raw = json.loads(Path(ctx["state_path"]).read_text(encoding="utf-8"))
    assert len(w_raw["budgets"]["entries"]["unit:U1:attempt:1"]["delivery_log"]) >= 1

    # 2. Stale open wait on budget_sync: worker opens w7 -> sync -> closes w7 -> sync -> +10m
    eb.budget_wait(
        worker_store,
        {
            "unit": "U1",
            "action": "start",
            "wait_id": "w7",
            "kind": "gate_wait",
            "evidence": "gate#7",
        },
        clock=clock,
    )
    eb.budget_sync(ctrl_store, Path(ctx["state_path"]))
    clock.advance(60.0)
    eb.budget_wait(worker_store, {"unit": "U1", "action": "end", "wait_id": "w7"}, clock=clock)
    eb.budget_sync(ctrl_store, Path(ctx["state_path"]))

    clock.advance(10 * 60.0)
    c_after = eb.budget_status(ctrl_store, unit_id="U1", peek=True, clock=clock)
    assert c_after["status"] == "active"
    assert cast(dict[str, Any], c_after["durations"])["active_seconds"] == pytest.approx(26 * 60.0)


def test_item7_concurrent_review_identity_lookup_and_ambiguity_rejection(
    tmp_path: Path,
) -> None:
    """P1 #7: `budget_wait`/`budget_extend`/`budget_policy_command` must forward `role`, `vendor`,
    and `unit`; sort rounds numerically (`10 > 2`); and reject ambiguous multi-reviewer lookups."""
    repo = tmp_path / "repo"
    repo.mkdir()
    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    _write_simple_dag(
        dag_path,
        repo,
        units=[
            {
                "id": "U1",
                "title": "U1",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "S1",
                "owns": ["a.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1",
                "estimate_minutes": 20,
            },
            {
                "id": "U2",
                "title": "U2",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "S2",
                "owns": ["b.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1",
                "estimate_minutes": 20,
            },
        ],
    )
    store = Store(dag_path, state_path)
    clk = eb.FakeClock(utc_epoch=1_800_200_000.0, monotonic_seconds=0.0)

    for r_num in (1, 2, 10):
        eb.budget_start(
            store,
            {"review_id": "review-0002", "role": "code", "vendor": "claude", "round": r_num},
            clock=clk,
        )
    eb.budget_start(
        store, {"review_id": "review-0002", "role": "size", "unit": "U1", "round": 1}, clock=clk
    )
    eb.budget_start(
        store, {"review_id": "review-0002", "role": "size", "unit": "U2", "round": 1}, clock=clk
    )

    # 1. Forwarding role + vendor selects code:claude:round:10 (numerical round 10 > 2!)
    w_code = eb.budget_wait(
        store,
        {
            "review_id": "review-0002",
            "role": "code",
            "vendor": "claude",
            "action": "start",
            "wait_id": "w-claude",
            "kind": "quota_wait",
            "evidence": "429",
        },
        clock=clk,
    )
    assert w_code["budget_id"] == "review:review-0002:code:claude:round:10"

    ext_code = eb.budget_extend(
        store,
        {
            "review_id": "review-0002",
            "role": "code",
            "vendor": "claude",
            "add_minutes": 3,
            "reason": "large diff",
            "evidence": "reviewing remaining files",
        },
        clock=clk,
    )
    assert ext_code["budget_id"] == "review:review-0002:code:claude:round:10"

    pol_code = eb.budget_policy_command(
        store, {"review_id": "review-0002", "role": "code", "vendor": "claude"}, clock=clk
    )
    assert pol_code["budget_id"] == "review:review-0002:code:claude:round:10"

    # 2. Per-unit size reviews distinguish U1 vs U2
    w_u1 = eb.budget_wait(
        store,
        {
            "review_id": "review-0002",
            "role": "size",
            "unit": "U1",
            "action": "start",
            "wait_id": "w-u1",
            "kind": "quota_wait",
            "evidence": "429",
        },
        clock=clk,
    )
    assert w_u1["budget_id"] == "review:review-0002:size:U1:round:1"

    # 3. Ambiguous lookup (multiple distinct reviewers in review-0002) raises ExecutionError
    with pytest.raises(ExecutionError, match="ambiguous"):
        eb.budget_wait(
            store,
            {
                "review_id": "review-0002",
                "action": "start",
                "wait_id": "w-ambig",
                "kind": "quota_wait",
                "evidence": "429",
            },
            clock=clk,
        )


def test_item8_codex_sh_controller_state_repair_budget_posix_brief_and_wrapper_telemetry(
    tmp_path: Path,
) -> None:
    """P1 #8: `codex.sh` must propagate `budget-controller-state`, honor `budget-minutes` override
    (e.g. 10m repair on a 20m unit), emit POSIX `/bin/sh`-compatible `brief`, and refresh
    `$out/worker-execution.json` AFTER wrapper `approved-unit-v1` verification."""
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)
    dag_path = tmp_path / "dag.json"
    ctrl_state = tmp_path / "ctrl_execution.json"
    spec_text = "Fix regression in calc.py."
    dag_obj = _write_simple_dag(
        dag_path,
        repo,
        units=[
            {
                "id": "U1",
                "title": "Calc unit",
                "kind": "change",
                "repo": str(repo),
                "base_commit": base_sha,
                "skill": "mz-dev-pipe:polish",
                "spec": spec_text,
                "owns": ["calc.py"],
                "verify": "python3 -c 'import time; time.sleep(0.05)'",
                "depends_on": [],
                "shipment": "S1",
                "estimate_minutes": 20,
                "status": "running",
                "attempts": 1,
            }
        ],
    )

    # Part A: 10m repair envelope via `codex.sh brief` executed under POSIX `/bin/sh -c`
    repair_env = tmp_path / "repair.envelope"
    repair_env.write_text(
        "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
        "task: 2026_12_20_reg_test\n"
        "unit: U1\n"
        "title: Calc unit\n"
        "kind: change\n"
        "skill: direct\n"
        f"repo: {repo}\n"
        f"base-commit: {base_sha}\n"
        "branch: orch/reg/U1-repair\n"
        "owns: calc.py\n"
        "verify: true\n"
        "budget-minutes: 10\n"
        "budget-id: unit:U1:attempt:2\n"
        f"budget-dag: {dag_path}\n"
        f"budget-controller-state: {ctrl_state}\n"
        f"--- spec ---\n{spec_text}\nEND ORCH-UNIT\n",
        encoding="utf-8",
    )
    brief_proc = subprocess.run(
        [BASH, str(CODEX_SH), "brief", str(repair_env)],
        text=True,
        capture_output=True,
        check=True,
    )
    init_lines = [
        ln
        for ln in brief_proc.stdout.splitlines()
        if "Initialize local worker budget state by running:" in ln
    ]
    assert len(init_lines) == 1
    sh_cmd = init_lines[0].split("Initialize local worker budget state by running:", 1)[1].strip()
    assert "<(" not in sh_cmd  # Must be POSIX /bin/sh compatible (no bash process substitution)

    sh_wt = tmp_path / "sh-wt"
    sh_wt.mkdir()
    subprocess.run(["/bin/sh", "-c", sh_cmd], cwd=sh_wt, check=True)
    sh_ctx = json.loads((sh_wt / ".mz/orchestrate/budget-context.json").read_text(encoding="utf-8"))
    assert sh_ctx["target_minutes"] == pytest.approx(10.0)
    assert sh_ctx["controller_state_path"] == str(ctrl_state.resolve())
    assert Path(sh_ctx["dag_path"]).name == "dag.snapshot.json"

    # Part B: Full `codex.sh` `approved-unit-v1` -> `$out/worker-execution.json` has check spans
    plan_md = tmp_path / "plan.md"
    tooling_md = tmp_path / "tooling.md"
    plan_md.write_text("# Plan\n", encoding="utf-8")
    tooling_md.write_text("# Tooling\n", encoding="utf-8")
    contract_path = tmp_path / "contract.json"
    contract_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "procedure_version": "v1",
                "approved": True,
                "task": "2026_12_20_reg_test",
                "unit_id": "U1",
                "helper_path": str(SCRIPT),
                "dag_path": str(dag_path),
                "source_plan": str(plan_md),
                "tooling": str(tooling_md),
                "reading_list": ["README.md"],
                "test_strategy": "run verify",
                "time_budget": {
                    "target_minutes": 20,
                    "budget_id": "unit:U1:attempt:1",
                    "budget_breakdown": None,
                },
                "units": dag_obj["units"],
            }
        ),
        encoding="utf-8",
    )
    approved_env = tmp_path / "approved.envelope"
    approved_env.write_text(
        "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
        "task: 2026_12_20_reg_test\n"
        "unit: U1\n"
        "title: Calc unit\n"
        "kind: change\n"
        "skill: mz-dev-pipe:polish\n"
        f"repo: {repo}\n"
        f"base-commit: {base_sha}\n"
        "branch: orch/reg/U1\n"
        "owns: calc.py\n"
        "verify: python3 -c 'import time; time.sleep(0.05)'\n"
        "budget-minutes: 20\n"
        "budget-id: unit:U1:attempt:1\n"
        f"budget-dag: {dag_path}\n"
        f"budget-controller-state: {ctrl_state}\n"
        "execution-profile: approved-unit-v1\n"
        f"execution-contract: {contract_path}\n"
        f"--- spec ---\n{spec_text}\nEND ORCH-UNIT\n",
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_codex = bin_dir / "codex"
    fake_codex.write_text(
        "\n".join(
            [
                "#!/usr/bin/env bash",
                "set -euo pipefail",
                'if [ "${1:-} ${2:-}" = "plugin list" ]; then',
                "  printf 'mz-dev-pipe@mozg-pipelines installed, enabled 0.59.0 /x\\n'",
                "  exit 0",
                "fi",
                "dir= last=",
                "while [ $# -gt 0 ]; do",
                "  case $1 in -C) dir=$2; shift ;; -o) last=$2; shift ;; esac",
                "  shift",
                "done",
                'cd "$dir"',
                "printf 'x = 1\\n' > calc.py",
                "for ph in red implementation local_verification; do",
                '  jq -nc --arg wt "$dir" --arg ph "$ph" '
                '\'{unit:"U1",phase:$ph,worktree:$wt,status:"complete",procedure_version:"v1",'
                "dependency_identity:{},"
                'inputs:[($wt + "/.mz/orchestrate/unit.md")],artifacts:[($wt + "/calc.py")]}\' '
                '> ".mz/orchestrate/ph-$ph.json"',
                f'  python3 "{SCRIPT}" --dag "{dag_path}" --state ".mz/orchestrate/execution.json" '
                'phase-save --request ".mz/orchestrate/ph-$ph.json" >/dev/null',
                "done",
                'printf "Polished.\\nSTATUS: DONE\\n" > "$last"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    fake_codex.chmod(0o755)

    out_dir = tmp_path / "codex_out"
    run_proc = subprocess.run(
        [BASH, str(CODEX_SH), str(repo), "wt-u1-approved", str(approved_env), str(out_dir)],
        env=os.environ | {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        text=True,
        capture_output=True,
        check=True,
    )
    assert "status: DONE" in run_proc.stdout
    assert "verify: pass" in run_proc.stdout

    wt_created = repo / ".claude/worktrees/wt-u1-approved"
    wt_ctx = json.loads(
        (wt_created / ".mz/orchestrate/budget-context.json").read_text(encoding="utf-8")
    )
    assert wt_ctx["controller_state_path"] == str(ctrl_state.resolve())
    assert Path(wt_ctx["dag_path"]).name == "dag.snapshot.json"

    copied_exec = json.loads((out_dir / "worker-execution.json").read_text(encoding="utf-8"))
    assert "U1:verification" in copied_exec["phases"]
    b_entry = copied_exec["budgets"]["entries"]["unit:U1:attempt:1"]
    assert len(b_entry["verification_intervals"]) >= 1


def test_item9_backward_utc_jump_in_process_and_report_status_invariants(
    tmp_path: Path,
) -> None:
    """P1 #9: Backward wall-UTC jump must not corrupt `budget_wait` timestamps or erase prior active
    time; re-calling `budget_start` preserves monotonic elapsed time; `budget_report` validates
    `paused` and clears `completed_at_utc` on `active`."""
    repo = tmp_path / "repo"
    repo.mkdir()
    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    _write_simple_dag(dag_path, repo)
    store = Store(dag_path, state_path)

    clock = eb.FakeClock(
        utc_epoch=1_800_000_000.0, monotonic_seconds=100.0, process_token="ntp-proc"
    )
    eb.budget_start(store, {"unit": "U1"}, clock=clock)

    # 1. Advance 150s monotonic, then re-call budget_start -> must NOT lose the 150s elapsed time!
    clock.advance(150.0)
    eb.budget_start(store, {"unit": "U1", "phase": "implementation"}, clock=clock)

    # 2. Advance another 150s monotonic (total 300s active) WITH -600s backward NTP UTC jump!
    clock.advance(monotonic_delta=150.0, utc_delta=-600.0)
    w_res = eb.budget_wait(
        store,
        {
            "unit": "U1",
            "action": "start",
            "wait_id": "ntp-w1",
            "kind": "quota_wait",
            "evidence": "429",
        },
        clock=clock,
    )
    durs_at_wait = cast(dict[str, Any], w_res["durations"])
    assert durs_at_wait["wall_seconds"] == pytest.approx(300.0)
    assert durs_at_wait["active_seconds"] == pytest.approx(300.0)
    assert durs_at_wait["wait_seconds"] == pytest.approx(0.0)

    clock.advance(monotonic_delta=120.0, utc_delta=120.0)
    w_end = eb.budget_wait(store, {"unit": "U1", "action": "end", "wait_id": "ntp-w1"}, clock=clock)
    durs_after = cast(dict[str, Any], w_end["durations"])
    assert durs_after["active_seconds"] == pytest.approx(300.0)
    assert durs_after["wait_seconds"] == pytest.approx(120.0)

    # 3. budget_report(status="paused") without open evidenced wait must fail
    with pytest.raises(ExecutionError, match="paused"):
        eb.budget_report(store, {"unit": "U1", "status": "paused"}, clock=clock)

    # 4. budget_report(status="completed") -> budget_report(status="active") unfreezes clock
    eb.budget_report(store, {"unit": "U1", "status": "completed"}, clock=clock)
    eb.budget_report(store, {"unit": "U1", "status": "active"}, clock=clock)
    clock.advance(60.0)
    st_resumed = eb.budget_status(store, unit_id="U1", peek=True, clock=clock)
    assert st_resumed["status"] == "active"
    assert cast(dict[str, Any], st_resumed["durations"])["active_seconds"] == pytest.approx(360.0)


def test_item10_controller_exec_check_does_not_consume_worker_reminders(
    tmp_path: Path,
) -> None:
    """P1 #10: Controller-side `EXEC check` against controller `execution.json` (no local
    `budget-context.json`) must not consume threshold reminders or log `worker_cli` deliveries."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    wt = tmp_path / "wt"
    wt.mkdir()
    dag_path = tmp_path / "dag.json"
    ctrl_state = tmp_path / "ctrl_execution.json"
    _write_simple_dag(dag_path, repo)
    store = Store(dag_path, ctrl_state)

    eb.budget_start(
        store,
        {"unit": "U1", "worktree": str(wt), "now_utc": "2026-12-20T00:00:00Z"},
    )

    chk_req = tmp_path / "merge-chk.json"
    chk_req.write_text(
        json.dumps(
            {
                "id": "merge-U1",
                "worktree": str(repo),
                "command": "true",
                "timeout_seconds": 30,
                "cache_context": None,
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--dag",
            str(dag_path),
            "--state",
            str(ctrl_state),
            "check",
            "--request",
            str(chk_req),
        ],
        env=os.environ | {"MZ_BUDGET_FAKE_NOW_UTC": "2026-12-20T00:21:00Z"},
        text=True,
        capture_output=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert "budget" not in out

    ctrl_raw = json.loads(ctrl_state.read_text(encoding="utf-8"))
    c_entry = ctrl_raw["budgets"]["entries"]["unit:U1:attempt:1"]
    assert c_entry["emitted_thresholds"] == []
    assert c_entry["delivery_log"] == []


def test_item11_recorded_check_seconds_does_not_defeat_wait_overlap_subtraction(
    tmp_path: Path,
) -> None:
    """P2 #11: Verification interval overlapping an evidenced wait must subtract the wait overlap
    instead of letting raw `recorded_check_seconds` override `active_ver_seconds`."""
    repo = tmp_path / "repo"
    repo.mkdir()
    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    _write_simple_dag(dag_path, repo)
    store = Store(dag_path, state_path)

    t0 = 1_800_300_000.0
    clk = eb.FakeClock(utc_epoch=t0, monotonic_seconds=0.0)
    eb.budget_start(store, {"unit": "U1"}, clock=clk)

    # 60s impl, then 300s check [t0+60, t0+360] overlapping 200s evidenced wait [t0+100, t0+300]
    clk.advance(100.0)
    eb.budget_wait(
        store,
        {
            "unit": "U1",
            "action": "start",
            "wait_id": "lock-1",
            "kind": "shared_lock_wait",
            "evidence": "cargo lock",
        },
        clock=clk,
    )
    clk.advance(200.0)
    eb.budget_wait(store, {"unit": "U1", "action": "end", "wait_id": "lock-1"}, clock=clk)
    clk.advance(60.0)  # t = 360s wall, wait = 200s, active = 160s

    eb.record_verification_span(
        store,
        unit_id="U1",
        started_epoch=t0 + 60.0,
        ended_epoch=t0 + 360.0,
        check_id="check-overlap",
    )
    st = eb.budget_status(store, unit_id="U1", peek=True, clock=clk)
    durs = cast(dict[str, Any], st["durations"])
    assert durs["wall_seconds"] == pytest.approx(360.0)
    assert durs["wait_seconds"] == pytest.approx(200.0)
    assert durs["active_seconds"] == pytest.approx(160.0)
    assert durs["verification_seconds"] == pytest.approx(100.0)
    assert durs["implementation_active_seconds"] == pytest.approx(60.0)


def test_item12_dashboard_overrun_summary_merged_unit_cap_and_review_budgets(
    tmp_path: Path,
) -> None:
    """P2 #12: Rollup & `dag_view.py` must not show contradictory `0 overdue (+5m)`, must cap
    merged units with `completed_at_utc: None` at `ended_at`, and must keep review entries separate
    from unit counts while rendering review budgets in the dashboard."""
    base_ep = 1_800_400_000.0
    repo = tmp_path / "repo"
    repo.mkdir()
    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    out_html = tmp_path / "dag.html"

    dag_obj = _write_simple_dag(
        dag_path,
        repo,
        units=[
            {
                "id": "U1_MergedOver",
                "title": "Merged over budget",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "S1",
                "owns": ["u1.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1",
                "estimate_minutes": 10,
                "status": "merged",
                "attempts": 1,
                "started_at": int(base_ep),
                "ended_at": int(base_ep + 15 * 60),  # 15m on 10m budget -> +5m completed overrun
            },
            {
                "id": "U2_RunningOk",
                "title": "Running within budget",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "S2",
                "owns": ["u2.py"],
                "verify": "true",
                "depends_on": ["U1_MergedOver"],
                "shipment": "S1",
                "estimate_minutes": 20,
                "status": "running",
                "attempts": 1,
                "started_at": int(base_ep + 15 * 60),
            },
        ],
    )
    store = Store(dag_path, state_path)
    c1 = eb.FakeClock(utc_epoch=base_ep, monotonic_seconds=0.0)
    # U1 started at base_ep, never got budget_report(status="completed"), so completed_at_utc=None
    eb.budget_start(store, {"unit": "U1_MergedOver"}, clock=c1)

    c2 = eb.FakeClock(utc_epoch=base_ep + 15 * 60.0, monotonic_seconds=0.0)
    eb.budget_start(store, {"unit": "U2_RunningOk"}, clock=c2)
    eb.budget_start(store, {"review_id": "review-0001", "role": "code", "round": 1}, clock=c2)

    # Evaluate rollup at base_ep + 20m (U2 has 5m active of 20m; U1 ended at base_ep + 15m!)
    now_ep = base_ep + 20 * 60.0
    rollup, _ = eb.compute_budget_rollup_and_critical_path(dag_obj, store.read(), now_epoch=now_ep)
    totals = cast(dict[str, Any], rollup["totals"])
    u1_sum = cast(dict[str, Any], cast(dict[str, Any], rollup["units"])["U1_MergedOver"])

    # 1. U1 active duration is capped at ended_at (15m = 900s), NOT now (20m = 1200s)!
    assert u1_sum["active_seconds"] == pytest.approx(900.0)
    assert u1_sum["overrun_seconds"] == pytest.approx(300.0)

    # 2. Unit counts exclude the active review entry!
    assert totals["active_count"] == 1
    assert totals["completed_count"] == 1
    assert totals["overdue_count"] == 0
    assert totals["review_active_count"] == 1

    # 3. Render dag_view.py and check no contradictory `0 overdue (+5m)`
    subprocess.run(
        [
            sys.executable,
            str(DAG_VIEW),
            "--dag",
            str(dag_path),
            "--execution",
            str(state_path),
            "--out",
            str(out_html),
        ],
        env=os.environ | {"MZ_BUDGET_FAKE_NOW_UTC": eb.format_utc_timestamp(now_ep)},
        check=True,
    )
    html = out_html.read_text(encoding="utf-8")
    assert "0 overdue (+5m)" not in html
    assert "Review budgets" in html


def test_item13_minor_sizing_band_policy_and_sparse_calibration_consistency() -> None:
    """P2 #13: `<10m` band != 'preferred'; non-overdue stalled worker sets
    `terminate_allowed: False`; `sparse_default` rounds `<0.5m` to >=1m and uses `default_min`."""
    # 1. 5m unit is below preferred [10, 25], so band must not claim "preferred"
    assessed = eb.assess_unit_budget({"id": "U_Tiny", "kind": "change", "estimate_minutes": 5})
    assert assessed["in_preferred_band"] is False
    assert assessed["band"] != "preferred"

    # 2. Stalled checkins while NOT overdue must have terminate_allowed: False
    pol = eb.evaluate_overrun_policy(
        {"phase": "implementation", "base_target_seconds": 1200.0, "extension_seconds": 0.0},
        durations={"active_seconds": 600.0},
        active_check_running=False,
        files_or_phase_advanced=False,
        stalled_checkins=2,
    )
    assert pol["overdue"] is False
    assert pol["terminate_allowed"] is False

    # 3. sparse_default fractional < 0.5m never rounds to 0, and unestimated unit uses default_min
    cal = eb.calibrate_budgets(
        {
            "units": [
                {
                    "id": "U_Frac",
                    "kind": "change",
                    "skill": "mz-dev-pipe:build",
                    "estimate_minutes": 0.25,
                },
                {"id": "U_Unest", "kind": "context", "skill": "mz-research-pipe:research"},
            ]
        },
        historical_records=[],
    )
    u_cal = cast(dict[str, Any], cal["units"])
    assert u_cal["U_Frac"]["recommended_target_minutes"] >= 1
    assert u_cal["U_Unest"]["recommended_target_minutes"] == eb.DEFAULT_BUDGET_MINUTES["research"]


def test_delivery_b1_worktree_boundary_and_subagent_blind_reviewer_isolation(
    tmp_path: Path,
) -> None:
    """neon-delivery B1: Subagents/blind reviewers in the same worktree must never receive or
    consume the parent worker's budget reminders, foreign sessions must not steal reminders after
    owner binding, and worker-budget-hook.sh must stop at .git worktree boundaries while still
    finding budget-context.json from deep subdirectories inside the worktree."""
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)
    wt_u1 = repo / ".claude/worktrees/orch-t3-U1"
    wt_u2 = repo / ".claude/worktrees/orch-t3-U2"
    wt_u1.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "orch/t3/U1", str(wt_u1), base_sha],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "orch/t3/U2", str(wt_u2), base_sha],
        check=True,
    )

    dag_path = tmp_path / "dag.json"
    ctrl_state = tmp_path / "ctrl_execution.json"
    _write_simple_dag(dag_path, repo)
    store = Store(dag_path, ctrl_state)
    t0 = 1_800_500_000.0
    clk = eb.FakeClock(utc_epoch=t0, monotonic_seconds=0.0)

    # Seed budget-context.json in BOTH root repo and wt_u1, leaving sibling wt_u2 unbudgeted!
    eb.budget_start(store, {"unit": "U1", "worktree": str(repo)}, clock=clk)
    eb.budget_start(store, {"unit": "U1", "worktree": str(wt_u1)}, clock=clk)

    hook_env = os.environ | {
        "CLAUDE_PLUGIN_ROOT": str(REPO_ROOT / "plugins/mz-base"),
        "CLAUDE_PROJECT_DIR": str(repo),
        "MZ_BUDGET_FAKE_NOW_UTC": eb.format_utc_timestamp(t0 + 25 * 60.0),
    }

    # 1. Sibling unbudgeted worktree wt_u2 (both root and nested) MUST NOT climb out into repo!
    leak_root = subprocess.run(
        [BASH, str(CLAUDE_HOOK_SH)],
        input=json.dumps(
            {"hook_event_name": "PostToolUse", "cwd": str(wt_u2), "session_id": "u2-worker"}
        ),
        cwd=wt_u2,
        env=hook_env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert leak_root.stdout.strip() == ""

    u2_sub = wt_u2 / "src/nested"
    u2_sub.mkdir(parents=True)
    leak_proc = subprocess.run(
        [BASH, str(CLAUDE_HOOK_SH)],
        input=json.dumps(
            {"hook_event_name": "PostToolUse", "cwd": str(u2_sub), "session_id": "u2-worker"}
        ),
        cwd=u2_sub,
        env=hook_env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert leak_proc.stdout.strip() == ""

    # Even when .cwd is omitted from stdin JSON and CLAUDE_PROJECT_DIR points to parent repo:
    leak_no_cwd = subprocess.run(
        [BASH, str(CLAUDE_HOOK_SH)],
        input=json.dumps({"hook_event_name": "PostToolUse", "session_id": "u2-worker"}),
        cwd=u2_sub,
        env=hook_env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert leak_no_cwd.stdout.strip() == ""

    # 2. Blind reviewer / subagent inside wt_u1 MUST NOT receive or consume overdue_5m!
    for sub_payload in (
        {
            "hook_event_name": "PostToolUse",
            "cwd": str(wt_u1),
            "session_id": "subagent-test-reviewer-1",
            "agent_type": "test-reviewer",
        },
        {
            "hook_event_name": "PostToolUse",
            "cwd": str(wt_u1),
            "session_id": "worker-parent-1",
            "agent_id": "agent-blind-99",
            "agent_type": "mz-dev-pipe:pipeline-test-reviewer",
        },
        {
            "hook_event_name": "PostToolUse",
            "cwd": str(wt_u1),
            "session_id": "worker-parent-1",
            "transcript_path": "/tmp/claude/worker-parent-1/subagents/agent-99.jsonl",
        },
    ):
        sub_proc = subprocess.run(
            [BASH, str(CLAUDE_HOOK_SH)],
            input=json.dumps(sub_payload),
            env=hook_env,
            text=True,
            capture_output=True,
            check=True,
        )
        assert sub_proc.stdout.strip() == ""

    # 3. Deep subdirectory (7 levels deep inside wt_u1) from owning worker session MUST receive it!
    deep_dir = wt_u1 / "a/b/c/d/e/f/g"
    deep_dir.mkdir(parents=True)
    parent_proc = subprocess.run(
        [BASH, str(CLAUDE_HOOK_SH)],
        input=json.dumps(
            {
                "hook_event_name": "PostToolUse",
                "cwd": str(deep_dir),
                "session_id": "worker-parent-1",
            }
        ),
        env=hook_env,
        text=True,
        capture_output=True,
        check=True,
    )
    parent_json = json.loads(parent_proc.stdout)
    assert "overdue +5m" in parent_json["hookSpecificOutput"]["additionalContext"]

    # 4. At t=30m, a foreign session/subagent conversationId in wt_u1 MUST NOT steal overdue_10m!
    hook_env_30 = hook_env | {"MZ_BUDGET_FAKE_NOW_UTC": eb.format_utc_timestamp(t0 + 30 * 60.0)}
    foreign_proc = subprocess.run(
        [BASH, str(CLAUDE_HOOK_SH)],
        input=json.dumps(
            {
                "hook_event_name": "PostToolUse",
                "cwd": str(wt_u1),
                "session_id": "foreign-session-2",
            }
        ),
        env=hook_env_30,
        text=True,
        capture_output=True,
        check=True,
    )
    assert foreign_proc.stdout.strip() == ""

    owner_30 = subprocess.run(
        [BASH, str(CLAUDE_HOOK_SH)],
        input=json.dumps(
            {
                "hook_event_name": "PostToolUse",
                "cwd": str(wt_u1),
                "session_id": "worker-parent-1",
            }
        ),
        env=hook_env_30,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "overdue +10m" in json.loads(owner_30.stdout)["hookSpecificOutput"]["additionalContext"]


def test_delivery_b2_sandbox_bwrap_masked_controller_snapshot_sync(
    tmp_path: Path,
) -> None:
    """neon-delivery B2: When $coordinator is masked (e.g. bwrap --tmpfs), controller waits,
    extensions, and completions must sync through worktree-local controller-budget.snapshot.json
    without exposing private protected_retry grants."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    wt = tmp_path / "wt-bwrap"
    wt.mkdir()
    coordinator = tmp_path / "private_coordinator"
    coordinator.mkdir()
    ctrl_dag = coordinator / "dag.json"
    ctrl_state = coordinator / "execution.json"
    _write_simple_dag(ctrl_dag, repo)
    ctrl_store = Store(ctrl_dag, ctrl_state)

    t0 = 1_800_600_000.0
    clk = eb.FakeClock(utc_epoch=t0, monotonic_seconds=0.0)
    eb.budget_start(ctrl_store, {"unit": "U1", "worktree": str(wt)}, clock=clk)

    # Inject private protected_retry data into controller execution.json
    with ctrl_store.locked():
        st = ctrl_store.read()
        st["retries"] = {"U1": {"secret_grant": "do-not-leak-into-worktree"}}
        ctrl_store.save_locked(st)

    # Controller records an open quota_wait at t=5m
    clk.advance(5 * 60.0)
    eb.budget_wait(
        ctrl_store,
        {
            "unit": "U1",
            "action": "start",
            "wait_id": "bw-q1",
            "kind": "quota_wait",
            "evidence": "429",
        },
        clock=clk,
    )

    snap_file = wt / ".mz/orchestrate/controller-budget.snapshot.json"
    assert snap_file.is_file()
    assert "do-not-leak-into-worktree" not in snap_file.read_text(encoding="utf-8")

    # Simulate bwrap --tmpfs "$coordinator": move coordinator files aside while hook runs!
    masked = tmp_path / "masked_backup"
    coordinator.rename(masked)
    try:
        assert not ctrl_state.exists()
        assert not ctrl_dag.exists()
        hook_env = os.environ | {
            "CLAUDE_PLUGIN_ROOT": str(REPO_ROOT / "plugins/mz-base"),
            "MZ_BUDGET_FAKE_NOW_UTC": eb.format_utc_timestamp(t0 + 22 * 60.0),
        }
        # At t=22m wall during open quota_wait -> MUST be paused (no reminder!)
        paused_proc = subprocess.run(
            [BASH, str(CLAUDE_HOOK_SH)],
            input=json.dumps(
                {"hook_event_name": "PostToolUse", "cwd": str(wt), "session_id": "bwrap-worker"}
            ),
            env=hook_env,
            text=True,
            capture_output=True,
            check=True,
        )
        assert paused_proc.stdout.strip() == ""
    finally:
        masked.rename(coordinator)

    # Controller ends wait at t=15m wall (10m wait) and grants +10m extension (effective target 30m)
    clk.advance(10 * 60.0)  # t=15m wall, 5m active
    eb.budget_wait(ctrl_store, {"unit": "U1", "action": "end", "wait_id": "bw-q1"}, clock=clk)
    eb.budget_extend(
        ctrl_store,
        {"unit": "U1", "add_minutes": 10, "reason": "suite", "evidence": "pytest"},
        clock=clk,
    )

    # Mask coordinator again and run hook at t=40m wall (30m active -> extended_target_30m!)
    coordinator.rename(masked)
    try:
        ext_proc = subprocess.run(
            [BASH, str(CLAUDE_HOOK_SH)],
            input=json.dumps(
                {"hook_event_name": "PostToolUse", "cwd": str(wt), "session_id": "bwrap-worker"}
            ),
            env=os.environ
            | {
                "CLAUDE_PLUGIN_ROOT": str(REPO_ROOT / "plugins/mz-base"),
                "MZ_BUDGET_FAKE_NOW_UTC": eb.format_utc_timestamp(t0 + 40 * 60.0),
            },
            text=True,
            capture_output=True,
            check=True,
        )
        ext_msg = json.loads(ext_proc.stdout)["hookSpecificOutput"]["additionalContext"]
        assert "30m/30m active" in ext_msg

        # Verify _fallback_eval inside masked coordinator sees +10m extension at t=45m (+5m overdue)
        hook_mod = _load_hook_module()
        ctx_bwrap = json.loads(
            (wt / ".mz/orchestrate/budget-context.json").read_text(encoding="utf-8")
        )
        old_fake = os.environ.get("MZ_BUDGET_FAKE_NOW_UTC")
        os.environ["MZ_BUDGET_FAKE_NOW_UTC"] = eb.format_utc_timestamp(t0 + 45 * 60.0)
        try:
            fb_bwrap = hook_mod._fallback_eval(ctx_bwrap, consume=True)
        finally:
            if old_fake is None:
                os.environ.pop("MZ_BUDGET_FAKE_NOW_UTC", None)
            else:
                os.environ["MZ_BUDGET_FAKE_NOW_UTC"] = old_fake
        assert fb_bwrap is not None
        assert fb_bwrap["reminder_due"] is True
        assert "overdue +5m" in str(fb_bwrap["reminder_message"])
    finally:
        masked.rename(coordinator)


def test_delivery_b4_repair_contract_target_handling_in_both_codex_sh_and_session_sh(
    tmp_path: Path,
) -> None:
    """neon-delivery B4: Both codex.sh and session.sh must accept approved-unit-v1 repair contracts
    with time_budget.target_minutes matching envelope budget-minutes (e.g. 10m repair on a 20m unit
    with a 15+5 breakdown), reject mismatched target_minutes, and codex.sh brief without budget-dag
    must initialize budget-context.json cleanly under POSIX /bin/sh."""
    import hashlib

    session_sh = SCRIPTS_DIR / "session.sh"
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)
    ctrl_dir = tmp_path / "ctrl"
    ctrl_dir.mkdir()
    dag_path = ctrl_dir / "dag.json"
    spec_text = "Repair edge case in calc.py."
    dag_obj = _write_simple_dag(
        dag_path,
        repo,
        units=[
            {
                "id": "U1",
                "title": "Calc unit",
                "kind": "change",
                "repo": str(repo),
                "base_commit": base_sha,
                "skill": "mz-dev-pipe:build",
                "spec": spec_text,
                "owns": ["calc.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1",
                "estimate_minutes": 20,
                "budget_breakdown": {"implementation_minutes": 15, "verification_minutes": 5},
                "status": "running",
                "attempts": 2,
            }
        ],
    )

    plan_md = ctrl_dir / "plan.md"
    tooling_md = ctrl_dir / "tooling.md"
    plan_md.write_text("# Plan\n", encoding="utf-8")
    tooling_md.write_text("# Tooling\n", encoding="utf-8")

    def _make_contract(path: Path, target_min: int, bid: str = "unit:U1:attempt:2") -> None:
        path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "procedure_version": "v1",
                    "approved": True,
                    "task": "2026_12_20_reg_test",
                    "unit_id": "U1",
                    "helper_path": str(SCRIPT),
                    "dag_path": str(dag_path),
                    "source_plan": str(plan_md),
                    "tooling": str(tooling_md),
                    "reading_list": ["README.md"],
                    "test_strategy": "run verify",
                    "time_budget": {
                        "target_minutes": target_min,
                        "budget_id": bid,
                        "budget_breakdown": None,
                    },
                    "units": dag_obj["units"],
                }
            ),
            encoding="utf-8",
        )

    good_contract = ctrl_dir / "repair_contract.json"
    _make_contract(good_contract, 10)
    bad_contract = ctrl_dir / "bad_repair_contract.json"
    _make_contract(bad_contract, 15)

    # 1. codex.sh finish on 10m repair contract of 20m unit -> MUST SUCCEED (not REFUSED!)
    wt_codex = repo / ".claude/worktrees/orch-repair-codex"
    wt_codex.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "worktree",
            "add",
            "-q",
            "-b",
            "orch/reg/U1.2",
            str(wt_codex),
            base_sha,
        ],
        check=True,
    )
    (wt_codex / ".mz/orchestrate").mkdir(parents=True, exist_ok=True)
    (wt_codex / ".mz/orchestrate/unit.md").write_text("# Unit U1\n", encoding="utf-8")
    (wt_codex / "calc.py").write_text("x = 2\n", encoding="utf-8")
    for ph in ("test_author", "test_review", "red", "implementation", "local_verification"):
        ph_req = tmp_path / f"ph-{ph}.json"
        ph_req.write_text(
            json.dumps(
                {
                    "unit": "U1",
                    "phase": ph,
                    "worktree": str(wt_codex),
                    "status": "complete",
                    "procedure_version": "v1",
                    "dependency_identity": {},
                    "inputs": [str(wt_codex / ".mz/orchestrate/unit.md")],
                    "artifacts": [str(wt_codex / "calc.py")],
                }
            ),
            encoding="utf-8",
        )
        _exec_cli(
            dag_path,
            wt_codex / ".mz/orchestrate/execution.json",
            "phase-save",
            "--request",
            str(ph_req),
        )

    def _make_env(
        path: Path, contract_file: Path, branch: str, auth_path: Path | None = None
    ) -> None:
        lines = [
            "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)",
            "task: 2026_12_20_reg_test",
            "unit: U1",
            "title: Calc unit",
            "kind: change",
            "skill: mz-dev-pipe:build",
            f"repo: {repo}",
            f"base-commit: {base_sha}",
            f"branch: {branch}",
            "owns: calc.py",
            "verify: true",
            "budget-minutes: 10",
            "budget-id: unit:U1:attempt:2",
            "execution-profile: approved-unit-v1",
            f"execution-contract: {contract_file}",
        ]
        if auth_path is not None:
            lines.append(f"connectivity-authorization: {auth_path}")
        lines.extend(["--- spec ---", spec_text, "END ORCH-UNIT"])
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    codex_good_env = tmp_path / "codex_repair_good.envelope"
    _make_env(codex_good_env, good_contract, "orch/reg/U1.2")
    last_msg = tmp_path / "last.txt"
    last_msg.write_text("Fixed.\nSTATUS: DONE\n", encoding="utf-8")

    fin_good = subprocess.run(
        [
            BASH,
            str(CODEX_SH),
            "finish",
            str(wt_codex),
            str(codex_good_env),
            str(tmp_path / "out_good"),
            str(last_msg),
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    assert "status: DONE" in fin_good.stdout
    assert "verify: pass" in fin_good.stdout

    # Mismatched target_minutes (15 vs envelope 10) MUST still be REFUSED by codex.sh
    codex_bad_env = tmp_path / "codex_repair_bad.envelope"
    _make_env(codex_bad_env, bad_contract, "orch/reg/U1.2")
    fin_bad = subprocess.run(
        [
            BASH,
            str(CODEX_SH),
            "finish",
            str(wt_codex),
            str(codex_bad_env),
            str(tmp_path / "out_bad"),
            str(last_msg),
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    assert "status: REFUSED" in fin_bad.stdout

    # 2. session.sh recovery-entry on 10m repair contract -> succeeds, and rejects mismatched 15m!
    wt_sess = repo / ".claude/worktrees/orch-repair-sess"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "worktree",
            "add",
            "-q",
            "-b",
            "orch/reg/U1.2s",
            str(wt_sess),
            base_sha,
        ],
        check=True,
    )
    good_auth = ctrl_dir / "good_auth.json"
    good_auth.write_text(
        json.dumps(
            {
                "kind": "connectivity-v1",
                "task": "2026_12_20_reg_test",
                "unit": "U1",
                "repo": str(repo),
                "worktree": str(wt_sess),
                "branch": "orch/reg/U1.2s",
                "base_commit": base_sha,
                "skill": "mz-dev-pipe:build",
                "contract_sha256": hashlib.sha256(good_contract.read_bytes()).hexdigest(),
                "error_code": "ECONNRESET",
                "launch_id": "launch-good-1",
                "account_fingerprint": "a" * 64,
            }
        ),
        encoding="utf-8",
    )
    sess_good_env = tmp_path / "sess_good.envelope"
    _make_env(sess_good_env, good_contract, "orch/reg/U1.2s", auth_path=good_auth)

    sess_ok = subprocess.run(
        [BASH, str(session_sh), "recovery-entry"],
        cwd=wt_sess,
        env=os.environ
        | {
            "MZ_ORCHESTRATE_CLAUDE": "true",
            "MZ_ORCHESTRATE_RECOVERY_ENVELOPE": str(sess_good_env),
            "MZ_ORCHESTRATE_CONNECTIVITY_AUTHORIZATION": str(good_auth),
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert sess_ok.returncode == 0, sess_ok.stderr
    assert sess_ok.stdout.strip() == "phase=test_author"

    bad_auth = ctrl_dir / "bad_auth.json"
    bad_auth.write_text(
        json.dumps(
            {
                "kind": "connectivity-v1",
                "task": "2026_12_20_reg_test",
                "unit": "U1",
                "repo": str(repo),
                "worktree": str(wt_sess),
                "branch": "orch/reg/U1.2s",
                "base_commit": base_sha,
                "skill": "mz-dev-pipe:build",
                "contract_sha256": hashlib.sha256(bad_contract.read_bytes()).hexdigest(),
                "error_code": "ECONNRESET",
                "launch_id": "launch-bad-1",
                "account_fingerprint": "a" * 64,
            }
        ),
        encoding="utf-8",
    )
    sess_bad_env = tmp_path / "sess_bad.envelope"
    _make_env(sess_bad_env, bad_contract, "orch/reg/U1.2s", auth_path=bad_auth)
    sess_fail = subprocess.run(
        [BASH, str(session_sh), "recovery-entry"],
        cwd=wt_sess,
        env=os.environ
        | {
            "MZ_ORCHESTRATE_CLAUDE": "true",
            "MZ_ORCHESTRATE_RECOVERY_ENVELOPE": str(sess_bad_env),
            "MZ_ORCHESTRATE_CONNECTIVITY_AUTHORIZATION": str(bad_auth),
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert sess_fail.returncode != 0

    # 3. codex.sh brief with budget-minutes: 10 and NO budget-dag must still bootstrap budget-start
    no_dag_env = tmp_path / "no_dag_repair.envelope"
    no_dag_env.write_text(
        "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
        "task: 2026_12_20_reg_test\n"
        "unit: U1\n"
        "title: Calc unit\n"
        "kind: change\n"
        "skill: direct\n"
        f"repo: {repo}\n"
        f"base-commit: {base_sha}\n"
        "branch: orch/reg/U1.nodag\n"
        "owns: calc.py\n"
        "verify: true\n"
        "budget-minutes: 10\n"
        "budget-id: unit:U1:attempt:2\n"
        f"--- spec ---\n{spec_text}\nEND ORCH-UNIT\n",
        encoding="utf-8",
    )
    brief_nodag = subprocess.run(
        [BASH, str(CODEX_SH), "brief", str(no_dag_env)],
        text=True,
        capture_output=True,
        check=True,
    )
    assert "Time budget: 10m active" in brief_nodag.stdout
    init_lines = [
        ln
        for ln in brief_nodag.stdout.splitlines()
        if "Initialize local worker budget state by running:" in ln
    ]
    assert len(init_lines) == 1
    nodag_wt = tmp_path / "nodag_wt"
    nodag_wt.mkdir()
    sh_cmd = init_lines[0].split("Initialize local worker budget state by running:", 1)[1].strip()
    subprocess.run(["/bin/sh", "-c", sh_cmd], cwd=nodag_wt, check=True)
    nodag_ctx = json.loads(
        (nodag_wt / ".mz/orchestrate/budget-context.json").read_text(encoding="utf-8")
    )
    assert nodag_ctx["target_minutes"] == pytest.approx(10.0)
    assert nodag_ctx["budget_id"] == "unit:U1:attempt:2"


def test_delivery_m1_no_post_worker_consumption_and_no_phase_rewind(
    tmp_path: Path,
) -> None:
    """neon-delivery M1: phase-resume must never rewind entry['phase'] backwards after a later
    phase is saved, and post-worker codex.sh wrapper verification must not consume thresholds or
    append phantom worker_cli deliveries after the worker has exited."""
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)
    wt = repo / ".claude/worktrees/orch-m1-U1"
    wt.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "orch/m1/U1", str(wt), base_sha],
        check=True,
    )
    dag_path = tmp_path / "dag.json"
    ctrl_state = tmp_path / "ctrl_exec.json"
    spec_text = "Implement calc."
    dag_obj = _write_simple_dag(
        dag_path,
        repo,
        units=[
            {
                "id": "U1",
                "title": "M1 unit",
                "kind": "change",
                "repo": str(repo),
                "base_commit": base_sha,
                "skill": "mz-dev-pipe:polish",
                "spec": spec_text,
                "owns": ["calc.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1",
                "estimate_minutes": 20,
                "status": "running",
                "attempts": 1,
            }
        ],
    )
    t0_iso = "2026-12-20T01:00:00Z"
    eb.budget_start(
        Store(dag_path, ctrl_state),
        {"unit": "U1", "worktree": str(wt), "now_utc": t0_iso},
    )
    local_state = wt / ".mz/orchestrate/execution.json"
    (wt / ".mz/orchestrate/unit.md").write_text("# Unit U1\n", encoding="utf-8")
    (wt / "calc.py").write_text("x = 1\n", encoding="utf-8")

    # Worker saves red, implementation, local_verification at t=5m (no threshold crossed yet)
    env_5m = os.environ | {"MZ_BUDGET_FAKE_NOW_UTC": "2026-12-20T01:05:00Z"}
    for ph in ("red", "implementation", "local_verification"):
        ph_req = tmp_path / f"m1-{ph}.json"
        ph_req.write_text(
            json.dumps(
                {
                    "unit": "U1",
                    "phase": ph,
                    "worktree": str(wt),
                    "status": "complete",
                    "procedure_version": "v1",
                    "dependency_identity": {},
                    "inputs": [str(wt / ".mz/orchestrate/unit.md")],
                    "artifacts": [str(wt / "calc.py")],
                }
            ),
            encoding="utf-8",
        )
        subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--dag",
                str(dag_path),
                "--state",
                str(local_state),
                "phase-save",
                "--request",
                str(ph_req),
            ],
            env=env_5m,
            check=True,
            capture_output=True,
        )

    # 1. Direct phase-resume --phase red at t=6m must not rewind phase from local_verification!
    res_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--dag",
            str(dag_path),
            "--state",
            str(local_state),
            "phase-resume",
            "--unit",
            "U1",
            "--phase",
            "red",
            "--worktree",
            str(wt),
        ],
        env=os.environ | {"MZ_BUDGET_FAKE_NOW_UTC": "2026-12-20T01:06:00Z"},
        text=True,
        capture_output=True,
        check=True,
    )
    res_out = json.loads(res_proc.stdout)
    assert res_out["budget"]["phase"] == "local_verification"
    raw_after_resume = json.loads(local_state.read_text(encoding="utf-8"))
    assert (
        raw_after_resume["budgets"]["entries"]["unit:U1:attempt:1"]["phase"] == "local_verification"
    )

    # 2. Worker exits; codex.sh finish runs at t=17m (past warn_80!) -> MUST NOT consume warn_80!
    plan_md = tmp_path / "plan.md"
    tooling_md = tmp_path / "tooling.md"
    plan_md.write_text("# Plan\n", encoding="utf-8")
    tooling_md.write_text("# Tooling\n", encoding="utf-8")
    contract_path = tmp_path / "m1_contract.json"
    contract_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "procedure_version": "v1",
                "approved": True,
                "task": "2026_12_20_reg_test",
                "unit_id": "U1",
                "helper_path": str(SCRIPT),
                "dag_path": str(dag_path),
                "source_plan": str(plan_md),
                "tooling": str(tooling_md),
                "reading_list": ["README.md"],
                "test_strategy": "run verify",
                "time_budget": {
                    "target_minutes": 20,
                    "budget_id": "unit:U1:attempt:1",
                    "budget_breakdown": None,
                },
                "units": dag_obj["units"],
            }
        ),
        encoding="utf-8",
    )
    env_file = tmp_path / "m1.envelope"
    env_file.write_text(
        "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
        "task: 2026_12_20_reg_test\n"
        "unit: U1\n"
        "title: M1 unit\n"
        "kind: change\n"
        "skill: mz-dev-pipe:polish\n"
        f"repo: {repo}\n"
        f"base-commit: {base_sha}\n"
        "branch: orch/m1/U1\n"
        "owns: calc.py\n"
        "verify: true\n"
        "budget-minutes: 20\n"
        "budget-id: unit:U1:attempt:1\n"
        f"budget-dag: {dag_path}\n"
        "execution-profile: approved-unit-v1\n"
        f"execution-contract: {contract_path}\n"
        f"--- spec ---\n{spec_text}\nEND ORCH-UNIT\n",
        encoding="utf-8",
    )
    last_msg = tmp_path / "m1_last.txt"
    last_msg.write_text("Done.\nSTATUS: DONE\n", encoding="utf-8")

    fin_proc = subprocess.run(
        [
            BASH,
            str(CODEX_SH),
            "finish",
            str(wt),
            str(env_file),
            str(tmp_path / "m1_out"),
            str(last_msg),
        ],
        env=os.environ | {"MZ_BUDGET_FAKE_NOW_UTC": "2026-12-20T01:17:00Z"},
        text=True,
        capture_output=True,
        check=True,
    )
    assert "status: DONE" in fin_proc.stdout
    final_worker_state = json.loads(
        (tmp_path / "m1_out/worker-execution.json").read_text(encoding="utf-8")
    )
    entry_end = final_worker_state["budgets"]["entries"]["unit:U1:attempt:1"]
    assert entry_end["emitted_thresholds"] == []
    assert entry_end["delivery_log"] == []
    assert len(entry_end["verification_intervals"]) >= 1


def test_delivery_m3_hook_path_fallback_without_plugin_root_env(
    tmp_path: Path,
) -> None:
    """neon-delivery M3: Claude, rendered Codex, and rendered Antigravity worker-budget-hook.sh
    must exit 0 when CLAUDE_PLUGIN_ROOT and PLUGIN_ROOT are unset, and rendered Codex/Antigravity
    packages must self-locate worker_budget_hook.py and deliver due reminders."""
    from mozg_pipelines.antigravity_rendering import render_antigravity_package
    from mozg_pipelines.inventory import (
        build_antigravity_package_spec,
        build_codex_package_spec,
        discover_packages,
        load_migration_plan,
    )
    from mozg_pipelines.rendering import render_codex_package

    codex_plan = load_migration_plan(REPO_ROOT / "data/codex_migration.toml")
    codex_base = next(
        p for p in discover_packages(codex_plan, REPO_ROOT) if p.plan.name == "mz-base"
    )
    codex_dir = tmp_path / "codex_mz_base"
    render_codex_package(build_codex_package_spec(codex_base, REPO_ROOT, codex_dir))

    agy_plan = load_migration_plan(REPO_ROOT / "data/antigravity_migration.toml")
    agy_base = next(p for p in discover_packages(agy_plan, REPO_ROOT) if p.plan.name == "mz-base")
    agy_dir = tmp_path / "agy_mz_base"
    render_antigravity_package(build_antigravity_package_spec(agy_base, REPO_ROOT, agy_dir))

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    wt_codex = tmp_path / "wt_codex"
    wt_codex.mkdir()
    wt_agy = tmp_path / "wt_agy"
    wt_agy.mkdir()
    dag_path = tmp_path / "dag.json"
    _write_simple_dag(dag_path, repo)

    eb.budget_start(
        Store(dag_path, tmp_path / "c1.json"),
        {"unit": "U1", "worktree": str(wt_codex), "now_utc": "2026-12-20T00:00:00Z"},
    )
    eb.budget_start(
        Store(dag_path, tmp_path / "c2.json"),
        {"unit": "U1", "worktree": str(wt_agy), "now_utc": "2026-12-20T00:00:00Z"},
    )

    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"CLAUDE_PLUGIN_ROOT", "PLUGIN_ROOT", "MZ_BUDGET_HOOK_FORMAT"}
    }
    clean_env["MZ_BUDGET_FAKE_NOW_UTC"] = "2026-12-20T00:16:00Z"

    # 1. Claude source hook without CLAUDE_PLUGIN_ROOT/PLUGIN_ROOT from arbitrary cwd -> exits 0!
    c_proc = subprocess.run(
        [BASH, str(CLAUDE_HOOK_SH)],
        cwd=tmp_path,
        env=clean_env,
        input=json.dumps({"hook_event_name": "PostToolUse", "cwd": str(wt_codex)}),
        text=True,
        capture_output=True,
        check=False,
    )
    assert c_proc.returncode == 0, c_proc.stderr

    # 2. Rendered Codex hook without PLUGIN_ROOT from arbitrary cwd -> exits 0 AND delivers 80%!
    x_proc = subprocess.run(
        [BASH, str(codex_dir / "scripts/worker-budget-hook.sh")],
        cwd=tmp_path,
        env=clean_env,
        input=json.dumps(
            {"hook_event_name": "PostToolUse", "cwd": str(wt_codex), "session_id": "codex-s1"}
        ),
        text=True,
        capture_output=True,
        check=False,
    )
    assert x_proc.returncode == 0, x_proc.stderr
    assert "16m/20m" in json.loads(x_proc.stdout)["hookSpecificOutput"]["additionalContext"]

    # 3. Rendered Antigravity hook without PLUGIN_ROOT from arbitrary cwd -> exits 0 & delivers 80%!
    a_proc = subprocess.run(
        [BASH, str(agy_dir / "scripts/worker-budget-hook.sh")],
        cwd=tmp_path,
        env=clean_env,
        input=json.dumps(
            {"hookEventName": "PreInvocation", "cwd": str(wt_agy), "conversationId": "agy-c1"}
        ),
        text=True,
        capture_output=True,
        check=False,
    )
    assert a_proc.returncode == 0, a_proc.stderr
    assert (
        "16m/20m" in json.loads(a_proc.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
    )


def test_delivery_lim1_lim2_startup_prompt_and_concurrent_per_reviewer_delivery_without_blind_leak(
    tmp_path: Path,
) -> None:
    """Platform limits 1 & 2: Startup budget prompt is delivered in Turn 1 brief even when
    SessionStart ran before budget-start, and concurrent read-only reviewers in a shared snapshot
    receive per-reviewer reminders at supported hook boundaries (Read/PreInvocation) without
    access expansion or leaking to unbudgeted blind readers or ambiguous callers."""
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)
    snapshot = tmp_path / "review_snapshot"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(snapshot), base_sha],
        check=True,
    )
    dag_path = tmp_path / "dag.json"
    ctrl_state = tmp_path / "ctrl_exec.json"
    _write_simple_dag(
        dag_path,
        repo,
        units=[
            {
                "id": "U1",
                "title": "U1",
                "kind": "change",
                "repo": str(repo),
                "base_commit": base_sha,
                "skill": "mz-dev-pipe:build",
                "spec": "S1",
                "owns": ["a.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1",
                "estimate_minutes": 20,
                "status": "merged",
                "attempts": 1,
            },
            {
                "id": "U2",
                "title": "U2",
                "kind": "change",
                "repo": str(repo),
                "base_commit": base_sha,
                "skill": "mz-dev-pipe:build",
                "spec": "S2",
                "owns": ["b.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1",
                "estimate_minutes": 20,
                "status": "merged",
                "attempts": 1,
            },
        ],
    )

    # 1. Startup prompt block appears in `codex.sh brief` EVEN WHEN `budget-dag` IS provided!
    env_with_dag = tmp_path / "with_dag.envelope"
    env_with_dag.write_text(
        "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
        "task: 2026_12_20_reg_test\n"
        "unit: U1\n"
        "title: U1\n"
        "kind: change\n"
        "skill: mz-dev-pipe:build\n"
        f"repo: {repo}\n"
        f"base-commit: {base_sha}\n"
        "branch: orch/t/U1\n"
        "owns: a.py\n"
        "verify: true\n"
        "budget-minutes: 20\n"
        "budget-id: unit:U1:attempt:1\n"
        f"budget-dag: {dag_path}\n"
        "--- spec ---\nS1\nEND ORCH-UNIT\n",
        encoding="utf-8",
    )
    brief_out = subprocess.run(
        [BASH, str(CODEX_SH), "brief", str(env_with_dag)],
        text=True,
        capture_output=True,
        check=True,
    ).stdout
    assert "Time budget: 20m active" in brief_out
    assert "budget-start" in brief_out

    # 2. Start 4 concurrent review budgets in the SAME shared snapshot worktree!
    store = Store(dag_path, ctrl_state)
    t0 = 1_800_700_000.0
    clk = eb.FakeClock(utc_epoch=t0, monotonic_seconds=0.0)
    r_code = eb.budget_start(
        store,
        {"review_id": "review-0001", "role": "code", "round": 1, "worktree": str(snapshot)},
        clock=clk,
    )
    r_design = eb.budget_start(
        store,
        {"review_id": "review-0001", "role": "design", "round": 1, "worktree": str(snapshot)},
        clock=clk,
    )
    r_size_u1 = eb.budget_start(
        store,
        {
            "review_id": "review-0001",
            "role": "size",
            "unit": "U1",
            "round": 1,
            "worktree": str(snapshot),
        },
        clock=clk,
    )
    r_size_u2 = eb.budget_start(
        store,
        {
            "review_id": "review-0001",
            "role": "size",
            "unit": "U2",
            "round": 1,
            "worktree": str(snapshot),
        },
        clock=clk,
    )

    rev_reg_file = snapshot / ".mz/orchestrate/review-budgets.json"
    assert rev_reg_file.is_file()
    rev_reg = json.loads(rev_reg_file.read_text(encoding="utf-8"))
    assert set(rev_reg["entries"].keys()) == {
        r_code["budget_id"],
        r_design["budget_id"],
        r_size_u1["budget_id"],
        r_size_u2["budget_id"],
    }

    def _call_hook(offset_min: float, payload: dict[str, Any], *, is_agy: bool = False) -> str:
        env = os.environ | {
            "CLAUDE_PLUGIN_ROOT": str(REPO_ROOT / "plugins/mz-base"),
            "MZ_BUDGET_FAKE_NOW_UTC": eb.format_utc_timestamp(t0 + offset_min * 60.0),
        }
        if is_agy:
            env["MZ_BUDGET_HOOK_FORMAT"] = "antigravity"
        p = subprocess.run(
            [BASH, str(CLAUDE_HOOK_SH)],
            input=json.dumps(payload),
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        return p.stdout.strip()

    # A) Unbudgeted blind readers & identity-less callers in snapshot receive NOTHING!
    assert (
        _call_hook(
            4.5,
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Read",
                "cwd": str(snapshot),
                "session_id": "parent-s",
                "agent_id": "blind-1",
                "agent_type": "mz-base:pipeline-blind-reviewer",
            },
        )
        == ""
    )
    assert (
        _call_hook(
            4.5,
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Read",
                "cwd": str(snapshot),
                "session_id": "parent-s",
                "agent_id": "test-rev-1",
                "agent_type": "mz-dev-pipe:pipeline-test-reviewer",
            },
        )
        == ""
    )
    # Missing caller identity completely -> safe no-op!
    assert (
        _call_hook(
            4.5,
            {"hook_event_name": "PostToolUse", "tool_name": "Read", "cwd": str(snapshot)},
        )
        == ""
    )
    # Ambiguous two unbound `size` reviewers without prompt/transcript budget_id -> safe no-op!
    assert (
        _call_hook(
            2.2,
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Read",
                "cwd": str(snapshot),
                "session_id": "parent-s",
                "agent_id": "ambig-size",
                "agent_type": "mz-base:code-lens-over-engineering",
            },
        )
        == ""
    )

    # B) Disambiguated `size:U1` via subagent transcript user prompt (and Antigravity lastUserInput)
    u1_transcript = tmp_path / "agent-size-u1.jsonl"
    u1_transcript.write_text(
        json.dumps(
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": f"Review U1 size.\n{r_size_u1['prompt_block']}",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    size_u1_out = _call_hook(
        2.0,
        {
            "hook_event_name": "PostToolUse",
            "tool_name": "Read",
            "cwd": str(snapshot),
            "session_id": "parent-s",
            "agent_id": "ag-size-u1",
            "agent_type": "mz-base:code-lens-over-engineering",
            "transcript_path": str(u1_transcript),
        },
    )
    assert "2m/3m active" in json.loads(size_u1_out)["hookSpecificOutput"]["additionalContext"]

    # Antigravity concurrent `size:U2` via PreInvocation + lastUserInput
    size_u2_out = _call_hook(
        2.0,
        {
            "hookEventName": "PreInvocation",
            "cwd": str(snapshot),
            "conversationId": "agy-size-u2",
            "lastUserInput": f"Review U2 size.\n{r_size_u2['prompt_block']}",
        },
        is_agy=True,
    )
    assert (
        "2m/3m active"
        in json.loads(size_u2_out)["injectSteps"][0]["systemMessage"]["systemMessage"]
    )

    # C) Concurrent read-only `code` and `design` reviewers each receive their own 4m/5m warnings!
    code_out = _call_hook(
        4.0,
        {
            "hook_event_name": "PostToolUse",
            "tool_name": "Read",
            "cwd": str(snapshot),
            "session_id": "parent-s",
            "agent_id": "ag-code-1",
            "agent_type": "mz-dev-pipe:pipeline-code-reviewer",
        },
    )
    assert "4m/5m active" in json.loads(code_out)["hookSpecificOutput"]["additionalContext"]
    assert "role: code" in json.loads(code_out)["hookSpecificOutput"]["additionalContext"]

    design_out = _call_hook(
        4.0,
        {
            "hook_event_name": "PostToolUse",
            "tool_name": "Read",
            "cwd": str(snapshot),
            "session_id": "parent-s",
            "agent_id": "ag-design-1",
            "agent_type": "mz-base:pipeline-design-questioner",
        },
    )
    assert "4m/5m active" in json.loads(design_out)["hookSpecificOutput"]["additionalContext"]
    assert "role: design" in json.loads(design_out)["hookSpecificOutput"]["additionalContext"]


def test_delivery_lim3_t3_safe_non_waking_fallback_and_advisory_soft_targets() -> None:
    """Platform limit 3 & advisory policy: T3 evaluate_live_steer defaults fail-closed to
    worker_side_only whenever wakes_completed_on_steer is omitted (no live messages, no polling),
    and overdue targets stay strictly advisory without authorizing stopping productive work."""
    # 1. Omitting wakes_completed_on_steer on T3 MUST fail closed to worker_side_only!
    t3_omitted = eb.evaluate_live_steer(
        {
            "backend": "t3:codex/gpt-6.2-sol",
            "mode": "steer",
            "launch_status": "active",
            "steer_supported": True,
        }
    )
    assert t3_omitted["allowed"] is False
    assert t3_omitted["delivery_channel"] == "worker_side_only"

    # 2. Productive overdue work MUST NEVER authorize termination, even after prior stalled checkins
    pol_prod = eb.evaluate_overrun_policy(
        {"phase": "implementation", "base_target_seconds": 1200.0, "extension_seconds": 0.0},
        durations={"active_seconds": 1800.0},
        active_check_running=False,
        files_or_phase_advanced=True,
        stalled_checkins=3,
    )
    assert pol_prod["overdue"] is True
    assert pol_prod["classification"] == "productive_progress"
    assert pol_prod["terminate_productive_work"] is False
    assert pol_prod["terminate_allowed"] is False

    # 3. Overdue worker & reviewer reminders keep soft targets advisory (continue productive work)
    w_msg = eb.build_reminder_message(
        entry={"unit": "U1", "role": "worker", "phase": "implementation"},
        highest_threshold_id="overdue_5m",
        coalesced_ids=["overdue_5m"],
        active_seconds=1500.0,
        effective_target_seconds=1200.0,
        eta_requested=True,
    )
    assert "advisory" in w_msg.lower() or "continue productive" in w_msg.lower()

    r_msg = eb.build_reminder_message(
        entry={"review_id": "review-0001", "role": "code", "phase": "review"},
        highest_threshold_id="overdue_5m",
        coalesced_ids=["overdue_5m"],
        active_seconds=600.0,
        effective_target_seconds=300.0,
        eta_requested=True,
    )
    assert "mandatory" in r_msg.lower() or "coverage" in r_msg.lower()
