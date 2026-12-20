from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import cast

from tests.mz_orchestrate.test_execution import SCRIPT, Object

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SCRIPT.parent
CODEX_SH = SCRIPTS_DIR / "codex.sh"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _make_dag(repo: Path, estimate_minutes: int = 20) -> Object:
    return {
        "task": "2026_12_20_worker_budgets_stage_b",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Main",
                "title": "Main shipment",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Works standalone",
            }
        ],
        "units": [
            {
                "id": "U1_Service",
                "title": "Core service",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nBuild core service.\n\n## Acceptance\n- Service passes tests.",
                "owns": ["src/service.py", "tests/test_service.py"],
                "verify": "pytest tests/test_service.py -q",
                "depends_on": [],
                "shipment": "S1_Main",
                "estimate_minutes": estimate_minutes,
                "budget_breakdown": {
                    "implementation_minutes": 14,
                    "verification_minutes": 6,
                }
                if estimate_minutes == 20
                else None,
                "status": "running",
                "attempts": 1,
            }
        ],
    }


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


def test_m7_critical_20min_exact_schedule_and_indefinite_5min_overdue(tmp_path: Path) -> None:
    from execution_budget import FakeClock, budget_report, budget_start, budget_status, budget_wait
    from execution_state import Store

    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    dag_path.write_text(json.dumps(_make_dag(tmp_path, 20)), encoding="utf-8")
    store = Store(dag_path, state_path)

    clock = FakeClock(utc_epoch=1_800_000_000.0, monotonic_seconds=0.0, process_token="m7-proc")
    budget_start(
        store,
        {"unit": "U1_Service", "attempt": 1, "phase": "test_author"},
        clock=clock,
    )
    bid = "unit:U1_Service:attempt:1"

    # Before 16m: no reminder.
    clock.advance(15 * 60 + 59)
    res = budget_status(store, budget_id=bid, clock=clock)
    assert res["reminder_due"] is False
    assert res["reminder_message"] is None

    # Exactly 16m (80%): warn_80 fires once with phase-appropriate test_author focus.
    clock.advance(1)
    res16 = budget_status(store, budget_id=bid, clock=clock)
    assert res16["reminder_due"] is True
    assert res16["coalesced_thresholds"] == ["warn_80"]
    assert res16["eta_requested"] is False
    assert "16m/20m active" in str(res16["reminder_message"])
    assert "phase: test_author" in str(res16["reminder_message"])

    # Repeat at 16m30s: no duplicate.
    clock.advance(30)
    assert budget_status(store, budget_id=bid, clock=clock)["reminder_due"] is False

    # 18m59s: still before 95% (19m).
    clock.advance(2 * 60 + 29)
    assert (
        budget_status(store, budget_id=bid, phase="implementation", clock=clock)["reminder_due"]
        is False
    )

    # Exactly 19m (95%): warn_95 fires once.
    clock.advance(1)
    res19 = budget_status(store, budget_id=bid, phase="implementation", clock=clock)
    assert res19["reminder_due"] is True
    assert res19["coalesced_thresholds"] == ["warn_95"]
    assert res19["eta_requested"] is False
    assert "19m/20m active" in str(res19["reminder_message"])
    assert "phase: implementation" in str(res19["reminder_message"])

    # Exactly 20m (100% target): target_100 fires with explicit ETA request.
    clock.advance(60)
    res20 = budget_status(store, budget_id=bid, phase="implementation", clock=clock)
    assert res20["reminder_due"] is True
    assert res20["coalesced_thresholds"] == ["target_100"]
    assert res20["eta_requested"] is True
    assert "20m/20m active" in str(res20["reminder_message"])
    assert "ETA" in str(res20["reminder_message"])

    # Worker reports ETA so subsequent overdue messages test pure 5m cadence.
    budget_report(store, {"budget_id": bid, "eta_minutes": 8, "phase": "verification"}, clock=clock)

    # Every 5 active minutes overdue indefinitely: 25, 30, 35, 40, 45, 50, 55, 60.
    for target_active_min in (25, 30, 35, 40, 45, 50, 55, 60):
        # 4m59s later: no notification yet.
        clock.advance(4 * 60 + 59)
        mid = budget_status(store, budget_id=bid, phase="verification", clock=clock)
        assert mid["reminder_due"] is False, f"unexpected early fire before {target_active_min}m"
        # +1s hits the exact 5-minute overdue mark.
        clock.advance(1)
        due = budget_status(store, budget_id=bid, phase="verification", clock=clock)
        overdue_min = target_active_min - 20
        assert due["reminder_due"] is True
        assert due["coalesced_thresholds"] == [f"overdue_{overdue_min}m"]
        assert f"+{overdue_min}m" in str(due["reminder_message"])
        assert f"{target_active_min}m/20m active" in str(due["reminder_message"])

    # Evidenced wait pauses active timer and overdue reminders indefinitely while waiting.
    budget_wait(
        store,
        {
            "budget_id": bid,
            "action": "start",
            "wait_id": "w-quota",
            "kind": "provider_quota",
            "evidence": ".mz/t3-providers.md: codex exhausted until 04:30Z",
        },
        clock=clock,
    )
    clock.advance(25 * 60)  # 25 wall minutes spent waiting
    paused_res = budget_status(store, budget_id=bid, clock=clock)
    assert paused_res["status"] == "paused"
    assert paused_res["reminder_due"] is False
    assert cast(Object, paused_res["durations"])["active_seconds"] == 60 * 60

    budget_wait(store, {"budget_id": bid, "action": "end", "wait_id": "w-quota"}, clock=clock)
    # Advance 5 more ACTIVE minutes (65m active = +45m overdue) -> fires overdue_45m.
    clock.advance(5 * 60)
    res65 = budget_status(store, budget_id=bid, clock=clock)
    assert res65["reminder_due"] is True
    assert res65["coalesced_thresholds"] == ["overdue_45m"]

    # Completing stops overdue reminders permanently.
    budget_report(store, {"budget_id": bid, "status": "completed"}, clock=clock)
    clock.advance(30 * 60)
    done_res = budget_status(store, budget_id=bid, clock=clock)
    assert done_res["status"] == "completed"
    assert done_res["reminder_due"] is False


def test_m7_short_reviews_single_warning_and_coalescing_dedup_across_transports(
    tmp_path: Path,
) -> None:
    from execution_budget import FakeClock, budget_start, budget_status, budget_sync
    from execution_state import Store

    dag_path = tmp_path / "dag.json"
    ctrl_state = tmp_path / "controller-execution.json"
    wt_dir = tmp_path / "worker-wt"
    wt_dir.mkdir()
    dag_path.write_text(json.dumps(_make_dag(tmp_path, 20)), encoding="utf-8")
    store = Store(dag_path, ctrl_state)
    clock = FakeClock(utc_epoch=1_800_010_000.0, monotonic_seconds=0.0, process_token="rev-proc")

    # 5-minute code review: single warning at 4m (none at 4.75m), target at 5m, overdue at 10m.
    r5 = budget_start(
        store,
        {"review_id": "review-0001", "role": "code", "vendor": "codex", "round": 1},
        clock=clock,
    )
    r5_id = str(r5["budget_id"])
    clock.advance(3 * 60 + 59)
    assert budget_status(store, budget_id=r5_id, clock=clock)["reminder_due"] is False
    clock.advance(1)  # 4m
    w4 = budget_status(store, budget_id=r5_id, clock=clock)
    assert w4["reminder_due"] is True
    assert w4["coalesced_thresholds"] == ["warn_80"]
    assert "4m/5m active" in str(w4["reminder_message"])

    clock.advance(45)  # 4m45s (95% of 5m): NO second warning on short review!
    assert budget_status(store, budget_id=r5_id, clock=clock)["reminder_due"] is False

    clock.advance(15)  # 5m target
    t5 = budget_status(store, budget_id=r5_id, clock=clock)
    assert t5["reminder_due"] is True
    assert t5["coalesced_thresholds"] == ["target_100"]
    assert t5["eta_requested"] is True

    clock.advance(5 * 60)  # 10m (+5m overdue)
    o10 = budget_status(store, budget_id=r5_id, clock=clock)
    assert o10["reminder_due"] is True
    assert o10["coalesced_thresholds"] == ["overdue_5m"]

    # 3-minute size review: single warning at 2m (none at 2.85m), target at 3m, overdue at 8m.
    clock2 = FakeClock(utc_epoch=1_800_020_000.0, monotonic_seconds=0.0, process_token="sz-proc")
    r3 = budget_start(
        store,
        {"review_id": "review-0001", "role": "size", "unit": "U1_Service", "round": 1},
        clock=clock2,
    )
    r3_id = str(r3["budget_id"])
    clock2.advance(119)
    assert budget_status(store, budget_id=r3_id, clock=clock2)["reminder_due"] is False
    clock2.advance(1)  # 2m
    w2 = budget_status(store, budget_id=r3_id, clock=clock2)
    assert w2["reminder_due"] is True
    assert w2["coalesced_thresholds"] == ["warn_80"]
    assert "2m/3m active" in str(w2["reminder_message"])

    clock2.advance(51)  # 2m51s (95% of 3m): NO second warning!
    assert budget_status(store, budget_id=r3_id, clock=clock2)["reminder_due"] is False

    clock2.advance(9)  # 3m target
    assert budget_status(store, budget_id=r3_id, clock=clock2)["coalesced_thresholds"] == [
        "target_100"
    ]
    clock2.advance(5 * 60)  # 8m (+5m overdue)
    assert budget_status(store, budget_id=r3_id, clock=clock2)["coalesced_thresholds"] == [
        "overdue_5m"
    ]

    # Coalescing missed thresholds after a long command + cross-process/transport deduplication.
    start_iso = "2026-12-20T05:00:00Z"
    start_req = tmp_path / "u1-start.json"
    start_req.write_text(
        json.dumps(
            {
                "unit": "U1_Service",
                "attempt": 1,
                "phase": "implementation",
                "worktree": str(wt_dir),
                "now_utc": start_iso,
            }
        ),
        encoding="utf-8",
    )
    started = _run_exec(dag_path, ctrl_state, "budget-start", "--request", str(start_req))
    ctx_path = Path(str(started["worker_context_path"]))
    assert ctx_path.is_file()
    ctx = json.loads(ctx_path.read_text(encoding="utf-8"))
    worker_dag = Path(ctx["dag_path"])
    worker_state = Path(ctx["state_path"])

    # Long command runs from 05:00 to 05:27 (27m active: crosses 16m, 19m, 20m, and 25m at once).
    after_long = _run_exec(
        worker_dag,
        worker_state,
        "budget-status",
        "--budget-id",
        "unit:U1_Service:attempt:1",
        "--transport",
        "worker_hook",
        "--controller-state",
        str(ctrl_state),
        "--now-utc",
        "2026-12-20T05:27:00Z",
    )
    assert after_long["reminder_due"] is True
    assert after_long["coalesced_thresholds"] == [
        "warn_80",
        "warn_95",
        "target_100",
        "overdue_5m",
    ]
    assert after_long["eta_requested"] is True
    assert "coalesced 4 thresholds" in str(after_long["reminder_message"])

    # Second process via worker_cli at 05:28 sees 0 duplicates.
    repeat_cli = _run_exec(
        worker_dag,
        worker_state,
        "budget-status",
        "--budget-id",
        "unit:U1_Service:attempt:1",
        "--transport",
        "worker_cli",
        "--controller-state",
        str(ctrl_state),
        "--now-utc",
        "2026-12-20T05:28:00Z",
    )
    assert repeat_cli["reminder_due"] is False

    # Sync worker state back to controller -> controller live_steer check also sees 0 duplicates.
    budget_sync(store, worker_state)
    ctrl_check = _run_exec(
        dag_path,
        ctrl_state,
        "budget-status",
        "--budget-id",
        "unit:U1_Service:attempt:1",
        "--transport",
        "live_steer",
        "--now-utc",
        "2026-12-20T05:29:00Z",
    )
    assert ctrl_check["reminder_due"] is False


def test_m4_propagation_in_codex_brief_unit_md_and_approved_contract(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    (repo / ".gitignore").write_text("/.mz/\n", encoding="utf-8")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    base_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    envelope = tmp_path / "u1.envelope"
    envelope.write_text(
        "\n".join(
            [
                "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)",
                "task: 2026_12_20_demo",
                "unit: U1_Service",
                "title: Core service",
                "kind: change",
                "skill: mz-dev-pipe:build",
                f"repo: {repo}",
                f"base-commit: {base_sha}",
                "branch: orch/2026_12_20_demo/U1_Service",
                "owns: src/service.py, tests/test_service.py",
                "verify: pytest -q",
                "deadline: 2026-12-20T06:00:00Z",
                "budget-minutes: 20",
                "budget-breakdown: implementation=14m,verification=6m",
                "budget-id: unit:U1_Service:attempt:1",
                "execution-profile: approved-unit-v1",
                f"execution-contract: {tmp_path / 'contract.json'}",
                "--- spec ---",
                "## Goal",
                "Build core service.",
                "END ORCH-UNIT",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    brief_proc = subprocess.run(
        ["bash", str(CODEX_SH), "brief", str(envelope)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert brief_proc.returncode == 0, brief_proc.stderr
    assert "- budget-minutes: 20" in brief_proc.stdout
    assert "- budget-breakdown: implementation=14m,verification=6m" in brief_proc.stdout
    assert "- budget-id: unit:U1_Service:attempt:1" in brief_proc.stdout


def test_m5_m6_live_steer_guards_and_cross_runtime_hooks(tmp_path: Path) -> None:
    from mozg_pipelines.antigravity_rendering import render_antigravity_package
    from mozg_pipelines.inventory import (
        build_antigravity_package_spec,
        build_codex_package_spec,
        discover_packages,
        load_migration_plan,
    )
    from mozg_pipelines.rendering import render_codex_package

    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    dag_path.write_text(json.dumps(_make_dag(tmp_path, 20)), encoding="utf-8")

    # Live steer rejected for auto/queue/restart, polling T3 tasks, or completed/unknown launches.
    for bad_req in (
        {"backend": "t3", "mode": "auto", "launch_status": "active", "steer_supported": True},
        {"backend": "t3", "mode": "queue", "launch_status": "active", "steer_supported": True},
        {"backend": "t3", "mode": "restart", "launch_status": "active", "steer_supported": True},
        {
            "backend": "t3",
            "mode": "steer",
            "launch_status": "active",
            "steer_supported": True,
            "poll_running_t3": True,
        },
        {
            "backend": "t3",
            "mode": "steer",
            "launch_status": "completed",
            "steer_supported": True,
        },
        {
            "backend": "t3",
            "mode": "steer",
            "launch_status": "active",
            "steer_supported": True,
            "wakes_completed_on_steer": True,
        },
    ):
        req_file = tmp_path / "bad-steer.json"
        req_file.write_text(json.dumps(bad_req), encoding="utf-8")
        plan_out = _run_exec(dag_path, state_path, "budget-steer-plan", "--request", str(req_file))
        assert plan_out["allowed"] is False

    good_req = tmp_path / "good-steer.json"
    good_req.write_text(
        json.dumps(
            {
                "backend": "t3",
                "mode": "steer",
                "launch_status": "active",
                "steer_supported": True,
                "wakes_completed_on_steer": False,
                "poll_running_t3": False,
            }
        ),
        encoding="utf-8",
    )
    good_plan = _run_exec(dag_path, state_path, "budget-steer-plan", "--request", str(good_req))
    assert good_plan["allowed"] is True
    assert good_plan["mode"] == "steer"

    # Render mz-base for Codex and Antigravity and execute real hook scripts in a worker worktree!
    codex_plan = load_migration_plan(REPO_ROOT / "data/codex_migration.toml")
    codex_base = next(
        p for p in discover_packages(codex_plan, REPO_ROOT) if p.plan.name == "mz-base"
    )
    codex_target = tmp_path / "rendered-codex/mz-base"
    render_codex_package(build_codex_package_spec(codex_base, REPO_ROOT, codex_target))
    assert (codex_target / "hooks/hooks.json").is_file()

    agy_plan = load_migration_plan(REPO_ROOT / "data/antigravity_migration.toml")
    agy_base = next(p for p in discover_packages(agy_plan, REPO_ROOT) if p.plan.name == "mz-base")
    agy_target = tmp_path / "rendered-agy/mz-base"
    render_antigravity_package(build_antigravity_package_spec(agy_base, REPO_ROOT, agy_target))
    assert (agy_target / "hooks.json").is_file()

    # Prepare a sandboxed worker worktree with budget-context.json started at 03:00:00Z.
    wt = tmp_path / "sandboxed-wt"
    wt.mkdir()
    start_req = tmp_path / "wt-start.json"
    start_req.write_text(
        json.dumps(
            {
                "unit": "U1_Service",
                "attempt": 1,
                "phase": "implementation",
                "worktree": str(wt),
                "now_utc": "2026-12-20T03:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    _run_exec(dag_path, state_path, "budget-start", "--request", str(start_req))

    # 1) Claude Code hook at 03:16:00Z (16m -> 80% threshold) emits PostToolUse additionalContext.
    claude_hook = REPO_ROOT / "plugins/mz-base/scripts/worker-budget-hook.sh"
    env_claude = dict(os.environ)
    env_claude["CLAUDE_PLUGIN_ROOT"] = str(REPO_ROOT / "plugins/mz-base")
    env_claude["MZ_BUDGET_FAKE_NOW_UTC"] = "2026-12-20T03:16:00Z"
    c_proc = subprocess.run(
        ["bash", str(claude_hook)],
        input=json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": str(wt)}),
        capture_output=True,
        text=True,
        env=env_claude,
        check=False,
    )
    assert c_proc.returncode == 0, c_proc.stderr
    c_json = json.loads(c_proc.stdout)
    assert "16m/20m active" in c_json["hookSpecificOutput"]["additionalContext"]

    # 2) Codex rendered hook at 03:19:00Z (19m -> 95%) emits PostToolUse additionalContext.
    codex_hook = codex_target / "scripts/worker-budget-hook.sh"
    env_codex = dict(os.environ)
    env_codex["PLUGIN_ROOT"] = str(codex_target)
    env_codex.pop("CLAUDE_PLUGIN_ROOT", None)
    env_codex["MZ_BUDGET_FAKE_NOW_UTC"] = "2026-12-20T03:19:00Z"
    x_proc = subprocess.run(
        ["bash", str(codex_hook)],
        input=json.dumps(
            {"hook_event_name": "PostToolUse", "tool_name": "exec_command", "cwd": str(wt)}
        ),
        capture_output=True,
        text=True,
        env=env_codex,
        check=False,
    )
    assert x_proc.returncode == 0, x_proc.stderr
    x_json = json.loads(x_proc.stdout)
    assert "19m/20m active" in x_json["hookSpecificOutput"]["additionalContext"]

    # 3) Antigravity rendered hook at 03:20:00Z (20m target) emits strict PreInvocation injectSteps!
    env_agy = dict(os.environ)
    env_agy["PLUGIN_ROOT"] = str(agy_target)
    env_agy.pop("CLAUDE_PLUGIN_ROOT", None)
    env_agy["MZ_BUDGET_FAKE_NOW_UTC"] = "2026-12-20T03:20:00Z"
    a_proc = subprocess.run(
        ["bash", "-c", "./scripts/worker-budget-hook.sh"],
        cwd=agy_target,
        input=json.dumps(
            {
                "conversationId": "conv-budget-1",
                "cwd": str(wt),
                "hookEventName": "PreInvocation",
                "invocationNum": 2,
            }
        ),
        capture_output=True,
        text=True,
        env=env_agy,
        check=False,
    )
    assert a_proc.returncode == 0, a_proc.stderr
    a_json = json.loads(a_proc.stdout)
    a_msg = a_json["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "20m/20m active" in a_msg
    assert "ETA" in a_msg

    # Repeat Antigravity PreInvocation at 03:20:15Z -> idempotent no-op `{}`!
    env_agy["MZ_BUDGET_FAKE_NOW_UTC"] = "2026-12-20T03:20:15Z"
    a_noop = subprocess.run(
        ["bash", "-c", "./scripts/worker-budget-hook.sh"],
        cwd=agy_target,
        input=json.dumps(
            {
                "conversationId": "conv-budget-1",
                "cwd": str(wt),
                "hookEventName": "PreInvocation",
                "invocationNum": 3,
            }
        ),
        capture_output=True,
        text=True,
        env=env_agy,
        check=False,
    )
    assert a_noop.returncode == 0
    assert json.loads(a_noop.stdout) == {}
