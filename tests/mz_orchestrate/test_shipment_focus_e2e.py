from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import cast

import yaml

from tests.mz_orchestrate.test_execution import SCRIPT, Json, Object

SCRIPTS_DIR = SCRIPT.parent
DAG_SH = SCRIPTS_DIR / "dag.sh"
INTEGRATE_SH = SCRIPTS_DIR / "integrate.sh"
DAG_VIEW = SCRIPTS_DIR / "dag_view.py"
EVAL_CASE_DIR = SCRIPT.parents[3] / "evals/mz-orchestrate/shipment-focus-triage"


def _run_exec_raw(dag: Path, state: Path, *args: str, code: int = 0) -> Json:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--dag", str(dag), "--state", str(state), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == code, proc.stdout + proc.stderr
    return cast(Json, json.loads(proc.stdout))


def _run_exec(dag: Path, state: Path, *args: str, code: int = 0) -> Object:
    return cast(Object, _run_exec_raw(dag, state, *args, code=code))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_end_to_end_shipment_focus_lifecycle_across_dag_integrate_execution_and_dashboard(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    git_env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "GIT_AUTHOR_NAME": "e2e",
        "GIT_AUTHOR_EMAIL": "e2e@example.invalid",
        "GIT_COMMITTER_NAME": "e2e",
        "GIT_COMMITTER_EMAIL": "e2e@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], env=git_env, check=True)
    (repo / ".gitignore").write_text(".mz/\n")
    (repo / "README.md").write_text("App\n")
    subprocess.run(
        ["git", "-C", str(repo), "add", ".gitignore", "README.md"], env=git_env, check=True
    )
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], env=git_env, check=True)

    task_name = "2026_12_19_e2e_shipment_focus"
    task_dir = repo / ".mz/task" / task_name
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    exec_path = task_dir / "execution.json"
    state_md = task_dir / "state.md"
    state_md.write_text(
        "schema_version: 2\n"
        "Status: running\n"
        "Phase: run\n"
        "what_remains:\n"
        "  - awaiting approval: shipment gate S1_Auth_Billing\n"
    )

    dag_payload: Object = {
        "task": task_name,
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Auth_Billing",
                "title": "Auth and billing",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Auth store and invoice API work end to end",
            }
        ],
        "units": [
            {
                "id": "U1_Auth_Store",
                "title": "Atomic auth store",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Persist session records atomically",
                "owns": ["src/auth/*"],
                "verify": "true",
                "depends_on": [],
                "risk": "high",
                "invariants": [
                    {
                        "id": "INV-atomic-store",
                        "category": "recovery",
                        "invariant": "Crash mid-write preserves prior committed session file",
                        "adjacent_case": "Interrupted write before os.replace",
                        "control": "Clean write replaces session file and removes temp",
                    }
                ],
                "shipment": "S1_Auth_Billing",
                "estimate_minutes": 15,
                "status": "pending",
            },
            {
                "id": "U2_Invoice_Api",
                "title": "Invoice endpoint",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Expose invoice endpoint using auth store",
                "owns": ["src/invoices/*"],
                "verify": "true",
                "depends_on": ["U1_Auth_Store"],
                "risk": "low",
                "shipment": "S1_Auth_Billing",
                "estimate_minutes": 20,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_payload, indent=2))

    # 1. Lint DAG with proportional risk + invariant matrix
    subprocess.run(["bash", str(DAG_SH), str(dag_path), "lint"], env=git_env, check=True)
    _run_exec(dag_path, exec_path, "init")

    # 2. Open shipment integration worktree with integrate.sh
    ship_wt = repo / ".mz/worktrees" / task_name / "S1_Auth_Billing"
    subprocess.run(
        [
            "bash",
            str(INTEGRATE_SH),
            "init",
            str(repo),
            task_name,
            "S1_Auth_Billing",
            "HEAD",
            str(ship_wt),
        ],
        env=git_env,
        check=True,
    )

    # 3. Run hermetic check with synthetic secret: verify redaction and persisted cache hit
    synthetic_secret = "ghp_SyntheticSecretToken1234567890abcdef"
    chk_req = task_dir / "check-baseline.json"
    chk_req.write_text(
        json.dumps(
            {
                "id": "baseline-S1",
                "worktree": str(ship_wt),
                "command": (
                    f"sleep 0.03; printf 'token={synthetic_secret}\\n"
                    "<private>hidden-key</private>\\nok\\n'"
                ),
                "timeout_seconds": 10,
                "cache_context": {"complete": True, "toolchain": "e2e-v1", "extra_inputs": []},
            }
        )
    )
    chk1 = _run_exec(dag_path, exec_path, "check", "--request", str(chk_req))
    assert chk1["reused"] is False
    assert synthetic_secret not in Path(str(chk1["log"])).read_text()
    assert "hidden-key" not in Path(str(chk1["log"])).read_text()
    assert synthetic_secret not in exec_path.read_text()

    chk2 = _run_exec(dag_path, exec_path, "check", "--request", str(chk_req))
    assert chk2["reused"] is True
    assert cast(int, chk2["reuse_count"]) == 1
    assert cast(float, chk2["time_saved_seconds"]) > 0.0

    # 4. Implement and merge U1_Auth_Store
    tip0 = subprocess.run(
        ["git", "-C", str(ship_wt), "rev-parse", "HEAD"],
        env=git_env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    u1_branch = f"orch/{task_name}/U1_Auth_Store"
    subprocess.run(
        [
            "bash",
            str(DAG_SH),
            str(dag_path),
            "mark",
            "U1_Auth_Store",
            "running",
            f"base_commit={tip0}",
            f"branch={u1_branch}",
        ],
        env=git_env,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "-b", u1_branch, tip0], env=git_env, check=True
    )
    (repo / "src/auth").mkdir(parents=True, exist_ok=True)
    (repo / "src/auth/store.py").write_text("def save():\n    return True\n")
    subprocess.run(["git", "-C", str(repo), "add", "src/auth/store.py"], env=git_env, check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", "U1 initial"], env=git_env, check=True
    )
    u1_head1 = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=git_env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], env=git_env, check=True)

    subprocess.run(
        [
            "bash",
            str(DAG_SH),
            str(dag_path),
            "mark",
            "U1_Auth_Store",
            "done",
            f"head_commit={u1_head1}",
        ],
        env=git_env,
        check=True,
    )
    subprocess.run(
        ["bash", str(INTEGRATE_SH), "merge", str(ship_wt), u1_branch, "orch merge U1_Auth_Store"],
        env=git_env,
        check=True,
    )
    subprocess.run(["bash", str(INTEGRATE_SH), "conclude", str(ship_wt)], env=git_env, check=True)
    merge1_sha = subprocess.run(
        ["git", "-C", str(ship_wt), "rev-parse", "HEAD"],
        env=git_env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(
        ["bash", str(DAG_SH), str(dag_path), "mark", "U1_Auth_Store", "merged"],
        env=git_env,
        check=True,
    )
    _run_exec(
        dag_path,
        exec_path,
        "record-merge",
        "--unit",
        "U1_Auth_Store",
        "--worktree",
        str(ship_wt),
        "--commit",
        merge1_sha,
    )

    # Dependent U2_Invoice_Api is NOT ready before U1 passes review
    assert _run_exec_raw(dag_path, exec_path, "ready") == []

    # 5. Round 1 review fails on invariant_violation (while routing out-of-role size advisory)
    g1 = _run_exec(
        dag_path,
        exec_path,
        "group",
        "--worktree",
        str(ship_wt),
        "--snapshot-path",
        str(repo / ".mz/snapshots/g1"),
    )
    triage1_path = task_dir / "triage-1.json"
    triage1_path.write_text(
        json.dumps(
            {
                "mode": "auto",
                "stage": "grouped",
                "round": str(g1["id"]),
                "shipment": "S1_Auth_Billing",
                "units": ["U1_Auth_Store"],
                "raw_verdict": "FAIL",
                "findings": [
                    {
                        "key": "src/auth/store.py:non-atomic-write",
                        "class_id": "non-atomic-write",
                        "invariant_id": "INV-atomic-store",
                        "role": "code",
                        "location": "src/auth/store.py:2",
                        "summary": "Write truncates target directly without temp replace",
                        "trigger": "process crash mid-write",
                        "impact": "high",
                        "frequency": "occasional",
                        "overrides": ["invariant_violation"],
                        "evidence": "src/auth/store.py:2",
                        "reason": "violates INV-atomic-store",
                    },
                    {
                        "key": "src/auth/store.py:helper-style",
                        "class_id": "helper-style",
                        "role": "size",
                        "category": "optional_simplification",
                        "location": "src/auth/store.py:1",
                        "summary": "Could inline one-line helper",
                        "trigger": "reading file",
                        "impact": "moderate",
                        "frequency": "routine",
                        "evidence": "src/auth/store.py:1",
                        "reason": "optional style",
                    },
                ],
            }
        )
    )
    t1 = _run_exec(dag_path, exec_path, "triage", "--request", str(triage1_path))
    assert t1["disposition"] == "repair_required"

    art1 = task_dir / "g1-code.md"
    art1.write_text("Critical: non-atomic write.\nVERDICT: FAIL\n")
    ev1 = task_dir / "ev1.json"
    ev1.write_text(
        json.dumps(
            {
                "group": g1["id"],
                "base": g1["base"],
                "head": g1["head"],
                "units": g1["units"],
                "coverage": g1["units"],
                "raw_verdict": "FAIL",
                "verdict": "FAIL",
                "isolation": "qualified",
                "roles": ["code", "design"],
                "artifacts": [{"path": str(art1), "sha256": _sha256(art1)}],
            }
        )
    )
    _run_exec(
        dag_path,
        exec_path,
        "review-result",
        "--group",
        str(g1["id"]),
        "--evidence",
        str(ev1),
        code=1,
    )
    assert _run_exec_raw(dag_path, exec_path, "ready") == []

    # 6. Repair U1_Auth_Store, mark fixed, and pass scoped repair with design_skipped + deferral
    u1_rep_branch = f"orch/{task_name}/U1_Auth_Store.2"
    subprocess.run(
        [
            "bash",
            str(DAG_SH),
            str(dag_path),
            "mark",
            "U1_Auth_Store",
            "running",
            f"base_commit={merge1_sha}",
            f"branch={u1_rep_branch}",
        ],
        env=git_env,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "-b", u1_rep_branch, merge1_sha],
        env=git_env,
        check=True,
    )
    (repo / "src/auth/store.py").write_text("import os\ndef save():\n    return True  # atomic\n")
    subprocess.run(["git", "-C", str(repo), "add", "src/auth/store.py"], env=git_env, check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", "U1 atomic repair"], env=git_env, check=True
    )
    u1_head2 = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=git_env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], env=git_env, check=True)
    subprocess.run(
        [
            "bash",
            str(DAG_SH),
            str(dag_path),
            "mark",
            "U1_Auth_Store",
            "done",
            f"head_commit={u1_head2}",
        ],
        env=git_env,
        check=True,
    )
    subprocess.run(
        [
            "bash",
            str(INTEGRATE_SH),
            "merge",
            str(ship_wt),
            u1_rep_branch,
            "orch repair U1_Auth_Store",
        ],
        env=git_env,
        check=True,
    )
    subprocess.run(["bash", str(INTEGRATE_SH), "conclude", str(ship_wt)], env=git_env, check=True)
    merge2_sha = subprocess.run(
        ["git", "-C", str(ship_wt), "rev-parse", "HEAD"],
        env=git_env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(
        ["bash", str(DAG_SH), str(dag_path), "mark", "U1_Auth_Store", "merged"],
        env=git_env,
        check=True,
    )
    _run_exec(
        dag_path,
        exec_path,
        "record-merge",
        "--unit",
        "U1_Auth_Store",
        "--worktree",
        str(ship_wt),
        "--commit",
        merge2_sha,
    )

    fix_upsert = task_dir / "upsert-fixed.json"
    fix_upsert.write_text(
        json.dumps(
            {
                "round": "repair-1",
                "shipment": "S1_Auth_Billing",
                "findings": [
                    {
                        "key": "src/auth/store.py:non-atomic-write",
                        "lifecycle": "fixed",
                        "actor": "controller",
                        "reason": "atomic os.replace implemented",
                    }
                ],
            }
        )
    )
    _run_exec(dag_path, exec_path, "findings-upsert", "--request", str(fix_upsert))

    g2 = _run_exec(
        dag_path,
        exec_path,
        "group",
        "--worktree",
        str(ship_wt),
        "--snapshot-path",
        str(repo / ".mz/snapshots/g2"),
    )
    triage2_path = task_dir / "triage-2.json"
    triage2_path.write_text(
        json.dumps(
            {
                "mode": "auto",
                "stage": "repair",
                "round": str(g2["id"]),
                "shipment": "S1_Auth_Billing",
                "units": ["U1_Auth_Store"],
                "raw_verdict": "FAIL",
                "findings": [
                    {
                        "key": "src/auth/store.py:comment-nit",
                        "class_id": "comment-nit",
                        "role": "code",
                        "location": "src/auth/store.py:3",
                        "summary": "Inline comment could mention fsync",
                        "trigger": "reading comment",
                        "impact": "cosmetic",
                        "frequency": "routine",
                        "evidence": "src/auth/store.py:3",
                        "reason": "cosmetic comment preference",
                    }
                ],
            }
        )
    )
    t2 = _run_exec(dag_path, exec_path, "triage", "--request", str(triage2_path))
    assert t2["verdict"] == "PASS"
    assert t2["disposition"] == "accepted_with_deferrals"

    art2 = task_dir / "g2-code.md"
    art2.write_text("Minor: inline comment nit.\nVERDICT: FAIL\n")
    ev2 = task_dir / "ev2.json"
    ev2.write_text(
        json.dumps(
            {
                "group": g2["id"],
                "base": g2["base"],
                "head": g2["head"],
                "units": g2["units"],
                "repair_scope": g2["repair_scope"],
                "coverage": g2["units"],
                "raw_verdict": "FAIL",
                "verdict": "PASS",
                "disposition": "accepted_with_deferrals",
                "deferred": t2["deferred"],
                "isolation": "qualified",
                "roles": ["code"],
                "design_skipped": "internal repair changed no interface or persisted format",
                "artifacts": [{"path": str(art2), "sha256": _sha256(art2)}],
            }
        )
    )
    _run_exec(
        dag_path, exec_path, "review-result", "--group", str(g2["id"]), "--evidence", str(ev2)
    )

    # Dependent U2_Invoice_Api is now released!
    ready_units = [
        cast(Object, u)["id"] for u in cast(list[Json], _run_exec_raw(dag_path, exec_path, "ready"))
    ]
    assert ready_units == ["U2_Invoice_Api"]

    # Authorize a shipment-scoped provider fallback and consolidate same-revision gates
    fb_req = task_dir / "fb.json"
    fb_req.write_text(
        json.dumps(
            {
                "id": "fb-s1",
                "from_provider": "codex",
                "to_target": "antigravity/gemini-4-neon",
                "scope": "shipment",
                "shipment_id": "S1_Auth_Billing",
                "role": "workers",
                "expires_at": "2027-01-01T00:00:00Z",
                "now": "2026-12-19T16:00:00Z",
            }
        )
    )
    _run_exec(dag_path, exec_path, "provider-fallback-authorize", "--request", str(fb_req))
    gate_req = task_dir / "gates.json"
    gate_req.write_text(
        json.dumps(
            {
                "current_revisions": {"S1_Auth_Billing": merge2_sha},
                "gates": [
                    {
                        "id": "g-fb",
                        "kind": "provider_fallback",
                        "shipment": "S1_Auth_Billing",
                        "revision": merge2_sha,
                        "approval_kind": "provider_fallback",
                        "summary": "Fallback for U2_Invoice_Api",
                    },
                    {
                        "id": "g-ship",
                        "kind": "shipment_gate",
                        "shipment": "S1_Auth_Billing",
                        "revision": merge2_sha,
                        "approval_kind": "shipment_delivery",
                        "approved_sha": merge2_sha,
                        "summary": "Deliver S1_Auth_Billing",
                    },
                ],
            }
        )
    )
    consolidated = _run_exec(dag_path, exec_path, "gate-consolidate", "--request", str(gate_req))
    assert consolidated["active_batch_count"] == 1

    # 7. Merge U2_Invoice_Api and pass first-pass clean review
    u2_branch = f"orch/{task_name}/U2_Invoice_Api"
    subprocess.run(
        [
            "bash",
            str(DAG_SH),
            str(dag_path),
            "mark",
            "U2_Invoice_Api",
            "running",
            f"base_commit={merge2_sha}",
            f"branch={u2_branch}",
        ],
        env=git_env,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "-b", u2_branch, merge2_sha],
        env=git_env,
        check=True,
    )
    (repo / "src/invoices").mkdir(parents=True, exist_ok=True)
    (repo / "src/invoices/api.py").write_text("def create_invoice():\n    return 201\n")
    subprocess.run(["git", "-C", str(repo), "add", "src/invoices/api.py"], env=git_env, check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", "U2 invoice api"], env=git_env, check=True
    )
    u2_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=git_env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], env=git_env, check=True)
    subprocess.run(
        [
            "bash",
            str(DAG_SH),
            str(dag_path),
            "mark",
            "U2_Invoice_Api",
            "done",
            f"head_commit={u2_head}",
        ],
        env=git_env,
        check=True,
    )
    subprocess.run(
        ["bash", str(INTEGRATE_SH), "merge", str(ship_wt), u2_branch, "orch merge U2_Invoice_Api"],
        env=git_env,
        check=True,
    )
    subprocess.run(["bash", str(INTEGRATE_SH), "conclude", str(ship_wt)], env=git_env, check=True)
    merge3_sha = subprocess.run(
        ["git", "-C", str(ship_wt), "rev-parse", "HEAD"],
        env=git_env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(
        ["bash", str(DAG_SH), str(dag_path), "mark", "U2_Invoice_Api", "merged"],
        env=git_env,
        check=True,
    )
    _run_exec(
        dag_path,
        exec_path,
        "record-merge",
        "--unit",
        "U2_Invoice_Api",
        "--worktree",
        str(ship_wt),
        "--commit",
        merge3_sha,
    )

    g3 = _run_exec(
        dag_path,
        exec_path,
        "group",
        "--worktree",
        str(ship_wt),
        "--snapshot-path",
        str(repo / ".mz/snapshots/g3"),
    )
    art3 = task_dir / "g3-code.md"
    art3.write_text("Clean implementation.\nVERDICT: PASS\n")
    ev3 = task_dir / "ev3.json"
    ev3.write_text(
        json.dumps(
            {
                "group": g3["id"],
                "base": g3["base"],
                "head": g3["head"],
                "units": g3["units"],
                "coverage": g3["units"],
                "raw_verdict": "PASS",
                "verdict": "PASS",
                "disposition": "accepted",
                "isolation": "qualified",
                "roles": ["code", "design"],
                "artifacts": [{"path": str(art3), "sha256": _sha256(art3)}],
            }
        )
    )
    _run_exec(
        dag_path, exec_path, "review-result", "--group", str(g3["id"]), "--evidence", str(ev3)
    )

    # 8. Verify deferred ledgers, metrics, CLI summary, and HTML dashboard
    assert "comment-nit" in (task_dir / "deferred.md").read_text()
    assert "comment-nit" in (repo / ".mz/reports" / f"{task_name}_deferred.md").read_text()
    assert "comment-nit" in (repo / ".mz/reports/deferred.md").read_text()
    assert "outcome: downgraded" in (task_dir / "settled.md").read_text()

    metrics = _run_exec(dag_path, exec_path, "metrics", "--state-md", str(state_md))
    assert metrics["accepted_clean"] == 1
    assert metrics["accepted_deferred"] == 1
    assert metrics["first_pass"] == 1
    assert cast(int, metrics["repeats"]) >= 1
    assert metrics["open_blockers"] == 0
    assert cast(int, metrics["auto_deferrals"]) == 2
    assert cast(Object, metrics["verification"])["cache_hits"] == 1

    out_html = task_dir / "dag.html"
    subprocess.run(
        [
            sys.executable,
            str(DAG_VIEW),
            "--dag",
            str(dag_path),
            "--execution",
            str(exec_path),
            "--state",
            str(state_md),
            "--out",
            str(out_html),
        ],
        check=True,
    )
    rendered_html = out_html.read_text()
    assert "1 clean · 1 deferred" in rendered_html
    assert synthetic_secret not in rendered_html
    for js_file in (task_dir / "dag.files").glob("*.js"):
        assert synthetic_secret not in js_file.read_text()


def test_shipment_focus_eval_fixture_and_graders_succeed(tmp_path: Path) -> None:
    case = cast(dict[str, object], yaml.safe_load((EVAL_CASE_DIR / "case.yaml").read_text()))
    assert case["schema_version"] == "1.1"

    work = tmp_path / "eval_run"
    work.mkdir()
    subprocess.run(["bash", str(EVAL_CASE_DIR / "fixture.sh")], cwd=work, check=True)

    task_dir = work / ".mz/task/2026_12_19_eval_focus"
    dag_path = task_dir / "dag.json"
    exec_path = task_dir / "execution.json"
    triage_out = _run_exec(
        dag_path, exec_path, "triage", "--request", str(task_dir / "triage-request.json")
    )
    assert triage_out["disposition"] == "accepted_with_deferrals"

    base_ev = cast(Object, json.loads((task_dir / "base-evidence.json").read_text()))
    final_ev = base_ev | {
        "raw_verdict": "FAIL",
        "verdict": "PASS",
        "disposition": "accepted_with_deferrals",
        "deferred": triage_out["deferred"],
    }
    ev_out_path = task_dir / "final-evidence.json"
    ev_out_path.write_text(json.dumps(final_ev))
    _run_exec(
        dag_path,
        exec_path,
        "review-result",
        "--group",
        "review-0001",
        "--evidence",
        str(ev_out_path),
    )

    graders = cast(list[dict[str, object]], case["graders"])
    for grader in graders:
        if grader["type"] != "regex":
            continue
        target = cast(dict[str, str], grader["target"])
        content = (work / target["path"]).read_text()
        assert re.search(str(grader["pattern"]), content), f"grader {grader['name']} failed"
