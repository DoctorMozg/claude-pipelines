from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from tests.mz_orchestrate.test_execution import SCRIPT, Execution, Object, ready_ids
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture
SCRIPTS_DIR = SCRIPT.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import execution_budget as eb  # noqa: E402
from execution_state import ExecutionError, Json, Store  # noqa: E402


def _make_dag(tmp_path: Path) -> tuple[Path, Path, Store]:
    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    dag: dict[str, Any] = {
        "schema_version": 1,
        "task": "stage-c-budgets",
        "project": "test-proj",
        "delivery": "local",
        "start_branch": "main",
        "shipments": [{"id": "ship-1", "title": "Ship 1", "status": "running"}],
        "units": [
            {
                "id": "u-main",
                "title": "Main unit",
                "kind": "change",
                "skill": "mz-dev-pipe:build",
                "shipment": "ship-1",
                "repo": str(tmp_path),
                "estimate_minutes": 20,
                "budget_breakdown": {
                    "implementation_minutes": 14,
                    "verification_minutes": 6,
                },
                "status": "running",
                "attempts": 1,
                "owns": ["src/**"],
                "verify": "true",
                "depends_on": [],
            }
        ],
    }
    dag_path.write_text(json.dumps(dag, indent=2) + "\n", encoding="utf-8")
    return dag_path, state_path, Store(dag_path, state_path)


def _run_exec(dag_path: Path, state_path: Path, *args: str) -> dict[str, Any]:
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--dag",
            str(dag_path),
            "--state",
            str(state_path),
            *args,
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, f"EXEC {args} failed ({proc.returncode}): {proc.stderr}"
    return cast(dict[str, Any], json.loads(proc.stdout))


def test_m8_separate_durations_evidenced_only_nested_waits_and_verification_cli(
    tmp_path: Path,
) -> None:
    """M8: Separate active/wall/wait/verification/parallel-review durations;
    exclude ONLY evidenced waits; nested/overlapping waits safe; real check span tracking."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "t@example.com"], check=True
    )
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test"], check=True)
    (repo_dir / "README.md").write_text("hi\n", encoding="utf-8")
    (repo_dir / ".gitignore").write_text(".mz/\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "README.md", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "init"], check=True)

    dag_path, state_path, store = _make_dag(tmp_path)
    clock = eb.FakeClock(
        utc_epoch=1_800_000_000.0, monotonic_seconds=100.0, process_token="m8-proc"
    )

    started = eb.budget_start(store, {"unit": "u-main", "worktree": str(repo_dir)}, clock=clock)
    bid = str(started["budget_id"])

    # 1. Advance 3m active, then start an UNEVIDENCED wait for 4m -> must NOT pause or exclude!
    clock.advance(180.0)
    eb.budget_wait(
        store,
        {"budget_id": bid, "action": "start", "wait_id": "w-unev", "kind": "unspecified"},
        clock=clock,
    )
    clock.advance(240.0)  # t = 7m wall
    eb.budget_wait(store, {"budget_id": bid, "action": "end", "wait_id": "w-unev"}, clock=clock)
    st_after_unev = eb.budget_status(store, budget_id=bid, clock=clock)
    d1 = cast(dict[str, Any], st_after_unev["durations"])
    assert d1["wall_seconds"] == pytest.approx(420.0)
    assert d1["wait_seconds"] == pytest.approx(0.0)
    assert d1["unexcluded_wait_seconds"] == pytest.approx(240.0)
    assert d1["active_seconds"] == pytest.approx(420.0)

    # 2. Nested & overlapping EVIDENCED waits:
    #    w-outer:  [t=7m,  t=17m] (10m quota_wait)
    #    w-nested: [t=9m,  t=12m] (3m gate_wait wholly inside w-outer)
    #    w-overlap:[t=14m, t=20m] (6m shared_lock_wait overlapping end of w-outer)
    #    Union of evidenced waits = [7m, 20m] = 13m (780s), NEVER 10+3+6 = 19m!
    eb.budget_wait(
        store,
        {
            "budget_id": bid,
            "action": "start",
            "wait_id": "w-outer",
            "kind": "quota_wait",
            "evidence": "rate-limit retry-after=600s receipt#1",
        },
        clock=clock,
    )
    clock.advance(120.0)  # t = 9m
    # While evidenced wait is open, status is paused and no reminder fires even past wall 16m.
    eb.budget_wait(
        store,
        {
            "budget_id": bid,
            "action": "start",
            "wait_id": "w-nested",
            "kind": "gate_wait",
            "evidence": "owner gate pending prompt#2",
        },
        clock=clock,
    )
    clock.advance(180.0)  # t = 12m
    eb.budget_wait(store, {"budget_id": bid, "action": "end", "wait_id": "w-nested"}, clock=clock)
    clock.advance(120.0)  # t = 14m
    eb.budget_wait(
        store,
        {
            "budget_id": bid,
            "action": "start",
            "wait_id": "w-overlap",
            "kind": "shared_lock_wait",
            "evidence": "cargo build lock held by sibling worktree",
        },
        clock=clock,
    )
    clock.advance(180.0)  # t = 17m (wall = 17m > 16m warn_80, but active is still 7m!)
    paused_mid = eb.budget_status(store, budget_id=bid, clock=clock)
    assert paused_mid["status"] == "paused"
    assert paused_mid["reminder_due"] is False
    eb.budget_wait(store, {"budget_id": bid, "action": "end", "wait_id": "w-outer"}, clock=clock)
    clock.advance(180.0)  # t = 20m
    eb.budget_wait(store, {"budget_id": bid, "action": "end", "wait_id": "w-overlap"}, clock=clock)

    st_resumed = eb.budget_status(store, budget_id=bid, clock=clock)
    d2 = cast(dict[str, Any], st_resumed["durations"])
    assert st_resumed["status"] == "active"
    assert d2["wall_seconds"] == pytest.approx(1200.0)  # 20m wall
    assert d2["wait_seconds"] == pytest.approx(780.0)  # 13m unioned evidenced wait
    assert d2["active_seconds"] == pytest.approx(420.0)  # 7m active!

    # 3. Record mandatory verification span (both via record_verification_span and real EXEC check)
    ver_start = clock.utc_epoch()
    clock.advance(300.0)  # +5m verification -> wall=25m, active=12m
    eb.record_verification_span(
        store,
        unit_id="u-main",
        started_epoch=ver_start,
        ended_epoch=clock.utc_epoch(),
        check_id="pytest-suite",
    )
    check_req = tmp_path / "check-req.json"
    check_req.write_text(
        json.dumps(
            {
                "id": "unit-verify",
                "unit": "u-main",
                "worktree": str(repo_dir),
                "command": "python3 -c 'import time; time.sleep(0.05)'",
                "timeout_seconds": 30,
                "cache_context": None,
            }
        ),
        encoding="utf-8",
    )
    worker_state_path = repo_dir / ".mz/orchestrate/execution.json"
    chk_out = _run_exec(dag_path, worker_state_path, "check", "--request", str(check_req))
    assert chk_out["exit_code"] == 0
    assert "budget" in chk_out
    eb.budget_sync(store, worker_state_path)

    st_ver = eb.budget_status(store, budget_id=bid, clock=clock)
    d3 = cast(dict[str, Any], st_ver["durations"])
    assert d3["verification_seconds"] >= 300.0
    assert d3["implementation_active_seconds"] == pytest.approx(
        d3["active_seconds"] - d3["verification_seconds"], abs=0.2
    )

    # 4. Parallel review group durations: union wall vs active sum
    rev_clock = eb.FakeClock(
        utc_epoch=1_800_010_000.0, monotonic_seconds=500.0, process_token="m8-rev"
    )
    eb.budget_start(
        store, {"review_id": "review-0001", "role": "code", "round": 1}, clock=rev_clock
    )
    rev_clock.advance(60.0)  # t = +1m: design starts
    eb.budget_start(
        store, {"review_id": "review-0001", "role": "design", "round": 1}, clock=rev_clock
    )
    rev_clock.advance(120.0)  # t = +3m: design enters 1m evidenced quota wait
    eb.budget_wait(
        store,
        {
            "review_id": "review-0001",
            "budget_id": "review:review-0001:design:round:1",
            "action": "start",
            "wait_id": "des-q",
            "kind": "quota_wait",
            "evidence": "429 backoff 60s",
        },
        clock=rev_clock,
    )
    rev_clock.advance(60.0)  # t = +4m: design wait ends
    eb.budget_wait(
        store,
        {
            "budget_id": "review:review-0001:design:round:1",
            "action": "end",
            "wait_id": "des-q",
        },
        clock=rev_clock,
    )
    rev_clock.advance(60.0)  # t = +5m: code completes (5m active)
    eb.budget_report(
        store,
        {
            "budget_id": "review:review-0001:code:round:1",
            "status": "completed",
            "reviewed_scope": ["src/main.py"],
            "unreviewed_scope": [],
        },
        clock=rev_clock,
    )
    rev_clock.advance(120.0)  # t = +7m: design completes (6m wall - 1m wait = 5m active)
    eb.budget_report(
        store,
        {
            "budget_id": "review:review-0001:design:round:1",
            "status": "completed",
            "reviewed_scope": ["src/main.py"],
            "unreviewed_scope": [],
        },
        clock=rev_clock,
    )

    grp_sum = _run_exec(dag_path, state_path, "budget-group-summary", "--group", "review-0001")
    assert grp_sum["reviewer_count"] == 2
    assert grp_sum["parallel_wall_seconds"] == pytest.approx(420.0)  # [0m, 7m] union
    assert grp_sum["cumulative_active_seconds"] == pytest.approx(600.0)  # 5m + 5m
    assert grp_sum["cumulative_wait_seconds"] == pytest.approx(60.0)
    assert grp_sum["all_coverage_complete"] is True


def test_m9_bounded_extensions_overrun_policy_and_immutable_protected_grants(
    tmp_path: Path,
) -> None:
    """M9: Bounded authorized extensions, distinguish mandatory verification vs stalled progress,
    redirect optional work, and NEVER waive checks, expand scope, terminate productive work, or
    mutate protected grants."""
    dag_path, state_path, store = _make_dag(tmp_path)
    clock = eb.FakeClock(utc_epoch=1_800_020_000.0, monotonic_seconds=10.0, process_token="m9-proc")
    started = eb.budget_start(store, {"unit": "u-main"}, clock=clock)
    bid = str(started["budget_id"])

    # Seed a protected_retry grant in state["retries"] and verify byte-for-byte immutability
    protected_grant = {
        "u-main": {
            "unit": "u-main",
            "status": "authorized",
            "launch": "launch-tok-123",
            "spec_digest": "sha256:immutable",
        }
    }
    with store.locked():
        st = store.read(store.dag())
        st["retries"] = cast(Json, copy.deepcopy(protected_grant))
        store.save_locked(st)

    # Advance to 22m active (2m overdue on 20m target) during mandatory verification
    clock.advance(22 * 60.0)
    eb.budget_report(
        store,
        {
            "budget_id": bid,
            "phase": "verification",
            "eta_minutes": 4,
            "what_remains": ["finish full pytest suite"],
            "redirected_optional": ["optional benchmark chart polish"],
        },
        clock=clock,
    )

    pol_req = tmp_path / "pol-ver.json"
    pol_req.write_text(
        json.dumps(
            {
                "budget_id": bid,
                "active_check_running": True,
                "files_or_phase_advanced": True,
                "stalled_checkins": 0,
            }
        ),
        encoding="utf-8",
    )
    pol_ver = _run_exec(dag_path, state_path, "budget-policy", "--request", str(pol_req))
    assert pol_ver["classification"] == "mandatory_verification_in_progress"
    assert pol_ver["recommended_action"] == "allow_bounded_extension"
    assert pol_ver["extension_eligible"] is True
    assert pol_ver["terminate_allowed"] is False
    assert pol_ver["terminate_productive_work"] is False
    assert pol_ver["waive_quality_checks"] is False
    assert pol_ver["expand_scope"] is False

    # Productive implementation overrun -> redirect optional work, never terminate
    pol_prod_req = tmp_path / "pol-prod.json"
    pol_prod_req.write_text(
        json.dumps(
            {
                "budget_id": bid,
                "phase": "implementation",
                "active_check_running": False,
                "files_or_phase_advanced": True,
                "stalled_checkins": 1,
            }
        ),
        encoding="utf-8",
    )
    pol_prod = _run_exec(dag_path, state_path, "budget-policy", "--request", str(pol_prod_req))
    assert pol_prod["classification"] == "productive_progress"
    assert pol_prod["recommended_action"] == "redirect_optional_and_request_eta"
    assert pol_prod["terminate_allowed"] is False

    # Stalled worker with 2 dead check-ins, no active check, no file/phase movement -> escalate
    pol_stall_req = tmp_path / "pol-stall.json"
    pol_stall_req.write_text(
        json.dumps(
            {
                "budget_id": bid,
                "phase": "implementation",
                "active_check_running": False,
                "files_or_phase_advanced": False,
                "stalled_checkins": 2,
            }
        ),
        encoding="utf-8",
    )
    pol_stall = _run_exec(dag_path, state_path, "budget-policy", "--request", str(pol_stall_req))
    assert pol_stall["classification"] == "stalled_progress"
    assert pol_stall["recommended_action"] == "escalate_stalled"
    assert pol_stall["extension_eligible"] is False
    assert pol_stall["terminate_allowed"] is True

    # Every forbidden M9 mutation/waiver flag must be rejected
    for bad_payload in (
        {"waive_checks": True},
        {"waive_quality_checks": True},
        {"skip_verify": True},
        {"skip_review": True},
        {"expand_scope": True},
        {"extra_owns": ["docs/**"]},
        {"override_verify": "true"},
        {"terminate_productive": True},
        {"mutate_protected_grant": True},
        {"stalled": True},
        {"add_minutes": 20},  # exceeds 15m single auto cap
    ):
        req: Object = {
            "budget_id": bid,
            "add_minutes": 5,
            "reason": "test",
            "evidence": "pytest running",
            "authorized_by": "controller",
            **cast(Object, bad_payload),
        }
        with pytest.raises(ExecutionError):
            eb.budget_extend(store, req, clock=clock)

    # Authorized bounded extension (+5m -> effective target 25m) succeeds
    ext1 = eb.budget_extend(
        store,
        {
            "budget_id": bid,
            "add_minutes": 5,
            "reason": "mandatory integration test suite",
            "evidence": "EXEC check unit-verify active pid=4321",
            "authorized_by": "controller",
        },
        clock=clock,
    )
    assert ext1["effective_target_seconds"] == pytest.approx(1500.0)

    # Second +10m succeeds (15m total auto cap), third auto extension is rejected without owner!
    eb.budget_extend(
        store,
        {
            "budget_id": bid,
            "add_minutes": 10,
            "reason": "second suite shard",
            "evidence": "shard 2/2 running",
            "authorized_by": "controller",
        },
        clock=clock,
    )
    with pytest.raises(ExecutionError, match="owner authorization required"):
        eb.budget_extend(
            store,
            {
                "budget_id": bid,
                "add_minutes": 2,
                "reason": "third auto attempt",
                "evidence": "still running",
                "authorized_by": "controller",
            },
            clock=clock,
        )

    # Owner extension with explicit decision_ref succeeds
    ext_owner = eb.budget_extend(
        store,
        {
            "budget_id": bid,
            "add_minutes": 10,
            "reason": "owner approved extended benchmark suite",
            "evidence": "gate approval",
            "authorized_by": "owner",
            "decision_ref": "owner-gate-2026-12-20#1",
        },
        clock=clock,
    )
    assert ext_owner["extensions_count"] == 3
    assert ext_owner["effective_target_seconds"] == pytest.approx(2700.0)  # 45m

    # Protected retry grant remained byte-for-byte untouched!
    after_state = store.read(store.dag())
    assert after_state["retries"] == protected_grant
    entry = cast(dict[str, Any], cast(dict[str, Any], after_state["budgets"])["entries"][bid])
    assert entry["redirected_optional"] == ["optional benchmark chart polish"]


def test_m10_reviewer_budget_coverage_gate_and_shipment_focus_preservation(
    execution: Execution,
) -> None:
    """M10: Incomplete reviewer coverage under time budget blocks false PASS (exit 4 / unavailable),
    whereas over-budget complete review with auto-deferred minor items passes and preserves
    shipment focus."""
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    group = execution.group()
    gid = str(group["id"])

    # Start parallel code (5m) and design (5m) review budgets for this group
    code_start = execution.request(
        "b-code-start",
        {
            "review_id": gid,
            "role": "code",
            "round": 1,
            "now_utc": "2026-12-20T01:00:00Z",
        },
    )
    design_start = execution.request(
        "b-design-start",
        {
            "review_id": gid,
            "role": "design",
            "round": 1,
            "now_utc": "2026-12-20T01:00:00Z",
        },
    )
    execution.run("budget-start", "--request", code_start)
    execution.run("budget-start", "--request", design_start)

    # Code reviewer hits 6m (>5m budget) with incomplete coverage (unreviewed file left)
    code_partial = execution.request(
        "b-code-partial",
        {
            "budget_id": f"review:{gid}:code:round:1",
            "now_utc": "2026-12-20T01:06:00Z",
            "reviewed_scope": ["src/A_Unit/part1.txt"],
            "unreviewed_scope": ["src/A_Unit/value.txt"],
            "coverage_complete": False,
            "shipment_focus_preserved": True,
        },
    )
    design_done = execution.request(
        "b-design-done",
        {
            "budget_id": f"review:{gid}:design:round:1",
            "now_utc": "2026-12-20T01:04:00Z",
            "reviewed_scope": ["src/A_Unit/value.txt"],
            "unreviewed_scope": [],
            "coverage_complete": True,
            "shipment_focus_preserved": True,
            "status": "completed",
        },
    )
    execution.run("budget-report", "--request", code_partial)
    execution.run("budget-report", "--request", design_done)

    # Attempting to pass group review while code reviewer reported unreviewed_scope MUST fail (4)!
    execution.review(group, code=4, verdict="PASS")
    blocked_rec = cast(dict[str, Object], execution.state()["groups"])[gid]
    assert blocked_rec["status"] == "unavailable"
    assert blocked_rec["disposition"] == "blocked"
    assert blocked_rec["raw_verdict"] == "INCOMPLETE"
    assert "coverage" in str(blocked_rec.get("failure", "")).lower()
    assert ready_ids(execution) == []

    # Now code reviewer finishes inspecting the remaining file at 7m (over 5m target, but complete!)
    # and defers 1 minor cosmetic item under shipment focus.
    code_complete = execution.request(
        "b-code-complete",
        {
            "budget_id": f"review:{gid}:code:round:1",
            "now_utc": "2026-12-20T01:07:00Z",
            "reviewed_scope": ["src/A_Unit/part1.txt", "src/A_Unit/value.txt"],
            "unreviewed_scope": [],
            "coverage_complete": True,
            "shipment_focus_preserved": True,
            "deferred_minor_count": 1,
            "status": "completed",
        },
    )
    execution.run("budget-report", "--request", code_complete)

    execution.review(
        group,
        verdict="PASS",
        raw_verdict="FAIL",
        deferred=[{"key": "src/A_Unit/value.txt:minor-naming", "reason": "shipment-focus defer"}],
        deferred_by="triage",
    )
    passed_rec = cast(dict[str, Object], execution.state()["groups"])[gid]
    assert passed_rec["status"] == "passed"
    assert passed_rec["disposition"] == "accepted_with_deferrals"
    rev_budgets = cast(dict[str, Any], passed_rec["review_budgets"])
    assert rev_budgets["all_coverage_complete"] is True
    assert rev_budgets["shipment_focus_preserved"] is True
    assert rev_budgets["reviewer_count"] == 2
    assert rev_budgets["over_budget_reviewers"] == [f"review:{gid}:code:round:1"]
    assert ready_ids(execution) == ["B_Unit"]


class TestControllerSideOverdue:
    """Overdue flags come from the controller's own start time, without any child report."""

    @pytest.fixture
    def started(self, tmp_path: Path) -> tuple[Path, Store, eb.FakeClock]:
        dag_path, _state, store = _make_dag(tmp_path)
        clock = eb.FakeClock(utc_epoch=1_800_000_000.0, process_token="overdue-proc")
        eb.budget_start(store, {"unit": "u-main"}, clock=clock)
        return dag_path, store, clock

    def test_running_unit_is_listed_only_after_its_target(
        self, started: tuple[Path, Store, eb.FakeClock]
    ) -> None:
        _dag_path, store, clock = started
        clock.advance(60.0)
        assert eb.budget_overdue(store, clock=clock)["count"] == 0

        clock.advance(40 * 60.0)
        report = eb.budget_overdue(store, clock=clock)

        assert report["count"] == 1
        item = cast(list[dict[str, Any]], report["overdue"])[0]
        assert item["unit"] == "u-main"
        assert item["overrun_seconds"] > 0

    def test_completed_budget_or_closed_unit_is_not_overdue(
        self, started: tuple[Path, Store, eb.FakeClock]
    ) -> None:
        dag_path, store, clock = started
        clock.advance(40 * 60.0)
        dag = json.loads(dag_path.read_text(encoding="utf-8"))
        dag["units"][0]["status"] = "done"
        dag_path.write_text(json.dumps(dag), encoding="utf-8")

        assert eb.budget_overdue(store, clock=clock)["count"] == 0

    def test_cli_flag_reports_overdue(self, started: tuple[Path, Store, eb.FakeClock]) -> None:
        dag_path, store, clock = started
        late = eb.format_utc_timestamp(clock.utc_epoch() + 40 * 60.0)

        out = _run_exec(dag_path, store.state_path, "budget-status", "--overdue", "--now-utc", late)

        assert out["count"] == 1
