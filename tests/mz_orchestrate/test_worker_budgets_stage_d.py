from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from tests.mz_orchestrate.test_dag import BASH, DAG
from tests.mz_orchestrate.test_execution import SCRIPT

SCRIPTS_DIR = SCRIPT.parent
DAG_VIEW = SCRIPTS_DIR / "dag_view.py"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import execution_budget as eb  # noqa: E402
from execution_state import Store  # noqa: E402


def _extract_dag_data(html: str) -> dict[str, Any]:
    match = re.search(r'<script type="application/json" id="dag-data">(.*?)</script>', html, re.S)
    assert match, "dag-data JSON missing in rendered HTML"
    return cast(dict[str, Any], json.loads(match.group(1)))


def test_m11_cli_metrics_dag_summary_dashboard_critical_path_eta_and_zero_spam(
    tmp_path: Path,
) -> None:
    """M11: CLI (EXEC metrics, EXEC summary, dag.sh summary) and DAG dashboard report budget
    status, remaining, overruns, waits, extensions, delivery channels, and dependency critical-path
    ETA without mutating state or spamming user reminders."""
    base_epoch = 1_800_100_000.0
    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    out_html = tmp_path / "dag.html"

    dag_data: dict[str, Any] = {
        "schema_version": 1,
        "task": "stage-d-dashboard",
        "project": str(tmp_path),
        "delivery": "pr",
        "start_branch": "main",
        "shipments": [
            {
                "id": "S1_Core",
                "title": "Core budgets shipment",
                "repo": str(tmp_path),
                "status": "running",
            }
        ],
        "units": [
            {
                "id": "U1_Done",
                "title": "Completed foundation",
                "kind": "change",
                "repo": str(tmp_path),
                "skill": "mz-dev-pipe:build",
                "spec": "Foundation",
                "owns": ["src/u1/*"],
                "verify": "pytest tests/u1",
                "depends_on": [],
                "shipment": "S1_Core",
                "estimate_minutes": 10,
                "status": "merged",
                "attempts": 1,
                "started_at": int(base_epoch - 1800),
                "ended_at": int(base_epoch - 1200),
            },
            {
                "id": "U2_Overdue",
                "title": "Running overdue with wait & extension",
                "kind": "change",
                "repo": str(tmp_path),
                "skill": "mz-dev-pipe:build",
                "spec": "Overdue unit",
                "owns": ["src/u2/*"],
                "verify": "pytest tests/u2",
                "depends_on": ["U1_Done"],
                "shipment": "S1_Core",
                "estimate_minutes": 20,
                "status": "running",
                "attempts": 1,
                "started_at": int(base_epoch),
            },
            {
                "id": "U3_Paused",
                "title": "Running paused on gate wait",
                "kind": "change",
                "repo": str(tmp_path),
                "skill": "mz-dev-pipe:build",
                "spec": "Paused unit",
                "owns": ["src/u3/*"],
                "verify": "pytest tests/u3",
                "depends_on": ["U1_Done"],
                "shipment": "S1_Core",
                "estimate_minutes": 15,
                "status": "running",
                "attempts": 1,
                "started_at": int(base_epoch),
            },
            {
                "id": "U4_CritLeaf",
                "title": "Critical path dependent",
                "kind": "change",
                "repo": str(tmp_path),
                "skill": "mz-dev-pipe:build",
                "spec": "Critical dependent",
                "owns": ["src/u4/*"],
                "verify": "pytest tests/u4",
                "depends_on": ["U2_Overdue"],
                "shipment": "S1_Core",
                "estimate_minutes": 20,
                "status": "pending",
            },
            {
                "id": "U5_ShortLeaf",
                "title": "Short branch dependent",
                "kind": "change",
                "repo": str(tmp_path),
                "skill": "mz-dev-pipe:polish",
                "spec": "Short dependent",
                "owns": ["src/u5/*"],
                "verify": "pytest tests/u5",
                "depends_on": ["U3_Paused"],
                "shipment": "S1_Core",
                "estimate_minutes": 10,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_data, indent=2) + "\n", encoding="utf-8")
    store = Store(dag_path, state_path)

    clock = eb.FakeClock(utc_epoch=base_epoch, monotonic_seconds=0.0, process_token="m11-seed")
    # U2_Overdue: 20m base + 5m authorized extension = 25m effective target.
    # Wall elapsed = 38m, evidenced quota_wait = 10m -> active = 28m (3m overdue!),
    # worker reported remaining ETA = 6m at active=28m -> U2 remaining = 6m, U4 = 20m => 26m chain!
    eb.budget_start(store, {"unit": "U2_Overdue"}, clock=clock)
    eb.budget_start(store, {"unit": "U3_Paused"}, clock=clock)

    clock.advance(5 * 60.0)  # t = 5m
    eb.budget_wait(
        store,
        {
            "unit": "U2_Overdue",
            "action": "start",
            "wait_id": "q1",
            "kind": "quota_wait",
            "evidence": "429 retry-after 600s",
        },
        clock=clock,
    )
    # U3 enters open gate wait at t=5m (5m active of 15m target -> 10m remaining; + U5 10m = 20m)
    eb.budget_wait(
        store,
        {
            "unit": "U3_Paused",
            "action": "start",
            "wait_id": "g1",
            "kind": "gate_wait",
            "evidence": "waiting on owner gate",
        },
        clock=clock,
    )
    clock.advance(10 * 60.0)  # t = 15m: U2 quota wait ends (10m wait excluded)
    eb.budget_wait(store, {"unit": "U2_Overdue", "action": "end", "wait_id": "q1"}, clock=clock)

    clock.advance(11 * 60.0)  # t = 26m wall -> 16m active on U2 (warn_80 via worker_hook)
    s16 = eb.budget_status(store, unit_id="U2_Overdue", transport="worker_hook", clock=clock)
    assert s16["reminder_due"] is True

    clock.advance(4 * 60.0)  # t = 30m wall -> 20m active on U2 (target_100 via worker_cli)
    s20 = eb.budget_status(store, unit_id="U2_Overdue", transport="worker_cli", clock=clock)
    assert s20["reminder_due"] is True

    eb.budget_extend(
        store,
        {
            "unit": "U2_Overdue",
            "add_minutes": 5,
            "reason": "mandatory integration verification",
            "evidence": "pytest running",
            "authorized_by": "controller",
        },
        clock=clock,
    )
    clock.advance(8 * 60.0)  # t = 38m wall -> 28m active (3m overdue vs 25m effective target)
    eb.budget_report(
        store,
        {
            "unit": "U2_Overdue",
            "phase": "verification",
            "eta_minutes": 6,
            "what_remains": ["finish integration checks"],
        },
        clock=clock,
    )

    # Snapshot state hash BEFORE read-only CLI/dashboard calls to prove zero mutation / zero spam
    now_iso = eb.format_utc_timestamp(clock.utc_epoch())
    env_now = {
        **dict(__import__("os").environ),
        "MZ_BUDGET_FAKE_NOW_UTC": now_iso,
    }
    before_bytes = state_path.read_bytes()
    before_sha = hashlib.sha256(before_bytes).hexdigest()

    # 1. EXEC metrics
    m_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--dag",
            str(dag_path),
            "--state",
            str(state_path),
            "metrics",
            "--workers",
            "3",
        ],
        env=env_now,
        text=True,
        capture_output=True,
        check=True,
    )
    metrics = cast(dict[str, Any], json.loads(m_proc.stdout))
    b_roll = cast(dict[str, Any], metrics["budgets"])
    assert b_roll["instrumented"] is True
    totals = cast(dict[str, Any], b_roll["totals"])
    assert totals["active_count"] == 1
    assert totals["paused_count"] == 1
    assert totals["overdue_count"] == 1
    assert totals["total_overrun_seconds"] == pytest.approx(180.0)  # 3m overdue on U2
    assert totals["total_extension_seconds"] == pytest.approx(300.0)  # +5m extension
    assert totals["deliveries_by_channel"]["worker_hook"] == 1
    assert totals["deliveries_by_channel"]["worker_cli"] == 1
    assert totals["user_reminder_spam_count"] == 0

    crit = cast(dict[str, Any], b_roll["critical_path"])
    # Critical path: U2_Overdue (6m worker-reported ETA) -> U4_CritLeaf (20m) = 26m (1560s)
    # vs U3_Paused (10m remaining) -> U5_ShortLeaf (10m) = 20m (1200s).
    assert crit["path_units"] == ["U2_Overdue", "U4_CritLeaf"]
    assert crit["dependency_chain_seconds"] == pytest.approx(26 * 60.0)
    assert "Budgets:" in str(metrics["text_summary"])

    # 2. dag.sh summary includes budget rollup line without emitting reminder prompts
    sum_proc = subprocess.run(
        [BASH, str(DAG), str(dag_path), "summary", "45", "3", str(state_path)],
        env=env_now,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "Budgets:" in sum_proc.stdout
    assert "Report remaining ETA" not in sum_proc.stdout

    # 3. dag_view.py renders HTML dashboard with budget stat card, unit budget facts, and crit path
    view_proc = subprocess.run(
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
        env=env_now,
        text=True,
        capture_output=True,
        check=True,
    )
    assert view_proc.returncode == 0
    html = out_html.read_text(encoding="utf-8")
    assert "Time budgets" in html
    assert "U2_Overdue" in html
    assert "Report remaining ETA" not in html  # zero worker reminder spam leaked to user dashboard

    d_json = _extract_dag_data(html)
    u2_panel = cast(dict[str, Any], d_json["units"]["U2_Overdue"])
    assert u2_panel["budget"] is not None
    assert "overdue" in str(u2_panel["budget"]["status"]).lower()
    assert "10m" in str(u2_panel["budget"]["waits"])
    assert "5m" in str(u2_panel["budget"]["extensions"])
    assert "worker_hook" in str(u2_panel["budget"]["deliveries"])

    # Verify byte-for-byte immutability of execution.json across metrics + dag.sh + dag_view.py!
    after_sha = hashlib.sha256(state_path.read_bytes()).hexdigest()
    assert after_sha == before_sha


def test_m12_historical_calibration_p50_p80_sparse_defaults_and_outage_exclusion(
    tmp_path: Path,
) -> None:
    """M12: Calibrate from comparable historical active durations using median (p50) and upper
    percentile (p80), fall back safely under sparse samples, exclude outages, and distinguish
    observed active duration vs planned target."""
    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    dag_data: dict[str, Any] = {
        "schema_version": 1,
        "task": "stage-d-calibrate",
        "project": str(tmp_path),
        "delivery": "local",
        "shipments": [{"id": "s1", "title": "S1", "status": "pending"}],
        "units": [
            {
                "id": "u-std-build",
                "title": "Comparable build unit",
                "kind": "change",
                "skill": "mz-dev-pipe:build",
                "shipment": "s1",
                "repo": str(tmp_path),
                "estimate_minutes": 15,
                "owns": ["src/a.py", "src/b.py", "src/c.py"],
                "verify": "pytest",
                "depends_on": [],
            },
            {
                "id": "u-sparse-doc",
                "title": "Sparse creative unit",
                "kind": "change",
                "skill": "mz-creative:document",
                "shipment": "s1",
                "repo": str(tmp_path),
                "estimate_minutes": 12,
                "owns": ["docs/guide.md"],
                "verify": "true",
                "depends_on": [],
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_data, indent=2) + "\n", encoding="utf-8")

    # Historical sample file 1: 4 clean comparable samples (12m, 16m, 20m, 24m, 28m with file 2)
    # plus 3 outage/quota samples (90m rate_limit, 120m ECONNRESET, 85m explicit outage=True)
    # plus 1 sparse document sample (only 1 sample < MIN_CALIBRATION_SAMPLES=3 -> sparse_default).
    hist_samples_path = tmp_path / "history_samples.json"
    hist_samples_path.write_text(
        json.dumps(
            {
                "samples": [
                    {
                        "kind": "change",
                        "skill": "mz-dev-pipe:build",
                        "complexity": "standard",
                        "observed_active_seconds": 12 * 60,
                        "target_seconds": 15 * 60,
                    },
                    {
                        "kind": "change",
                        "skill": "mz-dev-pipe:build",
                        "complexity": "standard",
                        "observed_active_seconds": 16 * 60,
                        "target_seconds": 15 * 60,
                    },
                    {
                        "kind": "change",
                        "skill": "mz-dev-pipe:build",
                        "complexity": "standard",
                        "observed_active_seconds": 20 * 60,
                        "target_seconds": 15 * 60,
                    },
                    {
                        "kind": "change",
                        "skill": "mz-dev-pipe:build",
                        "complexity": "standard",
                        "observed_active_seconds": 24 * 60,
                        "target_seconds": 20 * 60,
                    },
                    # Outages that MUST be excluded so they don't skew p50/p80:
                    {
                        "kind": "change",
                        "skill": "mz-dev-pipe:build",
                        "complexity": "standard",
                        "observed_active_seconds": 90 * 60,
                        "error_code": "rate_limit",
                    },
                    {
                        "kind": "change",
                        "skill": "mz-dev-pipe:build",
                        "complexity": "standard",
                        "observed_active_seconds": 120 * 60,
                        "status": "failed",
                        "note": "Provider ECONNRESET during turn",
                    },
                    {
                        "kind": "change",
                        "skill": "mz-dev-pipe:build",
                        "complexity": "standard",
                        "observed_active_seconds": 85 * 60,
                        "outage": True,
                    },
                    # Sparse sample (n=1 < 3)
                    {
                        "kind": "change",
                        "skill": "mz-creative:document",
                        "complexity": "small",
                        "observed_active_seconds": 9 * 60,
                        "target_seconds": 10 * 60,
                    },
                ]
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # Historical file 2: an actual execution.json with 48m wall time MINUS 20m evidenced quota_wait
    # -> 28m active duration! Proves load_historical_budget_samples uses active duration, not wall!
    hist_exec_path = tmp_path / "prior_execution.json"
    hist_exec_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "units": [
                    {
                        "id": "old-u",
                        "kind": "change",
                        "skill": "mz-dev-pipe:build",
                        "owns": ["a", "b", "c"],
                    }
                ],
                "budgets": {
                    "schema_version": 1,
                    "entries": {
                        "unit:old-u:attempt:1": {
                            "budget_id": "unit:old-u:attempt:1",
                            "unit": "old-u",
                            "role": "worker",
                            "status": "completed",
                            "base_target_seconds": 1200.0,
                            "started_at_utc": "2026-12-19T10:00:00Z",
                            "completed_at_utc": "2026-12-19T10:48:00Z",
                            "last_observed_wall_seconds": 2880.0,
                            "wait_intervals": [
                                {
                                    "wait_id": "q-wait",
                                    "kind": "quota_wait",
                                    "evidence": "429 wait",
                                    "evidenced": True,
                                    "started_at_utc": "2026-12-19T10:10:00Z",
                                    "ended_at_utc": "2026-12-19T10:30:00Z",
                                }
                            ],
                        }
                    },
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    cal_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--dag",
            str(dag_path),
            "--state",
            str(state_path),
            "budget-calibrate",
            "--history",
            str(hist_samples_path),
            str(hist_exec_path),
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    cal = cast(dict[str, Any], json.loads(cal_proc.stdout))
    assert cal["excluded_outage_count"] == 3
    assert cal["clean_sample_count"] == 6  # 5 build + 1 sparse doc

    # 5 comparable build samples: [12, 16, 20, 24, 28] minutes
    # Median (p50) = 20.0m; Upper p80 (pos = 0.8 * 4 = 3.2 -> 24 + 0.2*(28-24) = 24.8m) -> rec 25m
    u_build = cast(dict[str, Any], cal["units"]["u-std-build"])
    assert u_build["source"] == "historical"
    assert u_build["sample_count"] == 5
    assert u_build["planned_target_minutes"] == 15.0
    assert u_build["observed_median_active_minutes"] == pytest.approx(20.0)
    assert u_build["observed_upper_p80_active_minutes"] == pytest.approx(24.8)
    assert u_build["recommended_target_minutes"] == 25
    assert u_build["delta_vs_planned_minutes"] == pytest.approx(10.0)

    # Sparse doc unit (n=1 < 3) keeps sparse_default without overfitting to 1 sample!
    u_doc = cast(dict[str, Any], cal["units"]["u-sparse-doc"])
    assert u_doc["source"] == "sparse_default"
    assert u_doc["sample_count"] == 1
    assert u_doc["planned_target_minutes"] == 12.0
    assert u_doc["observed_median_active_minutes"] == pytest.approx(9.0)
    assert u_doc["recommended_target_minutes"] == 12
