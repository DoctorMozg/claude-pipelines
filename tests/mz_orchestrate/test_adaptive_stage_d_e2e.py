from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import cast

import yaml

from tests.mz_orchestrate.test_execution import SCRIPT, Json, Object

SCRIPTS_DIR = SCRIPT.parent
DAG_SH = SCRIPTS_DIR / "dag.sh"
INTEGRATE_SH = SCRIPTS_DIR / "integrate.sh"
DAG_VIEW = SCRIPTS_DIR / "dag_view.py"
FIXTURES_PATH = Path(__file__).resolve().parent / "fixtures/anonymized_historical_runs.json"
EVAL_CASE_DIR = SCRIPT.parents[3] / "evals/mz-orchestrate/adaptive-dag-reconcile"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _git_env(home: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "GIT_AUTHOR_NAME": "e2e",
        "GIT_AUTHOR_EMAIL": "e2e@example.invalid",
        "GIT_COMMITTER_NAME": "e2e",
        "GIT_COMMITTER_EMAIL": "e2e@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_exec_any(dag_path: Path, state_path: Path, *args: str, code: int = 0) -> Json:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--dag", str(dag_path), "--state", str(state_path), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == code, (
        f"expected {code}, got {proc.returncode}: {proc.stdout}\n{proc.stderr}"
    )
    return cast(Json, json.loads(proc.stdout))


def _run_exec(dag_path: Path, state_path: Path, *args: str, code: int = 0) -> Object:
    return cast(Object, _run_exec_any(dag_path, state_path, *args, code=code))


def _init_git_repo(repo: Path, env: dict[str, str], files: dict[str, str]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], env=env, check=True)
    (repo / ".gitignore").write_text(".mz/\n")
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    subprocess.run(["git", "-C", str(repo), "add", "."], env=env, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], env=env, check=True)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _commit_merge_and_pass_group(
    repo: Path,
    dag_path: Path,
    state_path: Path,
    *,
    unit_id: str,
    base_sha: str,
    updates: dict[str, str],
    env: dict[str, str],
    round_num: int,
    minor_findings: list[Object] | None = None,
) -> str:
    branch = f"orch/e2e/{unit_id}.{round_num}"
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "-B", branch, base_sha],
        env=env,
        check=True,
    )
    for rel, content in updates.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        subprocess.run(["git", "-C", str(repo), "add", rel], env=env, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", unit_id], env=env, check=True)
    u_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], env=env, check=True)
    subprocess.run(
        ["git", "-C", str(repo), "merge", "-q", "--no-ff", branch, "-m", f"merge {unit_id}"],
        env=env,
        check=True,
    )
    m_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(
        [
            "bash",
            str(DAG_SH),
            str(dag_path),
            "mark",
            unit_id,
            "merged",
            f"base_commit={base_sha}",
            f"head_commit={u_head}",
            f"branch={branch}",
        ],
        check=True,
    )
    _run_exec(
        dag_path,
        state_path,
        "record-merge",
        "--unit",
        unit_id,
        "--worktree",
        str(repo),
        "--commit",
        m_sha,
    )
    snap = repo / f".mz/snapshots/g_{round_num}"
    g = _run_exec(
        dag_path, state_path, "group", "--worktree", str(repo), "--snapshot-path", str(snap)
    )
    art = repo / f".mz/task/rev_{round_num}.md"
    art.parent.mkdir(parents=True, exist_ok=True)
    art.write_text("Minor advisory.\nVERDICT: FAIL\n" if minor_findings else "VERDICT: PASS\n")

    if minor_findings:
        triage_req = repo / f".mz/task/triage_{round_num}.json"
        triage_req.write_text(
            json.dumps(
                {
                    "mode": "auto",
                    "stage": "grouped",
                    "round": g["id"],
                    "shipment": g["shipment"],
                    "units": g["units"],
                    "raw_verdict": "FAIL",
                    "isolation": "qualified",
                    "checks_ok": True,
                    "coverage_complete": True,
                    "findings": cast(list[Json], minor_findings),
                }
            )
        )
        triage_res = _run_exec(dag_path, state_path, "triage", "--request", str(triage_req))
        ev_payload: Object = {
            "group": g["id"],
            "base": g["base"],
            "head": g["head"],
            "units": g["units"],
            "coverage": g["units"],
            "raw_verdict": "FAIL",
            "verdict": "PASS",
            "disposition": triage_res["disposition"],
            "deferred": triage_res["deferred"],
            "isolation": "qualified",
            "roles": ["code", "design"],
            "artifacts": [{"path": str(art), "sha256": _sha256(art)}],
        }
    else:
        ev_payload = {
            "group": g["id"],
            "base": g["base"],
            "head": g["head"],
            "units": g["units"],
            "coverage": g["units"],
            "raw_verdict": "PASS",
            "verdict": "PASS",
            "disposition": "accepted",
            "isolation": "qualified",
            "roles": ["code", "design"],
            "artifacts": [{"path": str(art), "sha256": _sha256(art)}],
        }
    ev_path = repo / f".mz/task/ev_{round_num}.json"
    ev_path.write_text(json.dumps(ev_payload))
    _run_exec(
        dag_path, state_path, "review-result", "--group", str(g["id"]), "--evidence", str(ev_path)
    )
    return m_sha


def test_m11_additive_resume_old_dag_lazy_baseline_running_merged_protected_retry_and_history(
    tmp_path: Path,
) -> None:
    import execution_state

    env = _git_env(tmp_path)
    repo = tmp_path / "anon_repo"
    base_sha = _init_git_repo(repo, env, {"README.md": "Anon\n"})

    # Create U1 commit & merge on main, plus U2 running branch
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "-B", "orch/u1", base_sha], env=env, check=True
    )
    (repo / "src/core").mkdir(parents=True)
    (repo / "src/core/base.py").write_text("VALUE = 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], env=env, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "u1"], env=env, check=True)
    u1_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], env=env, check=True)
    subprocess.run(
        ["git", "-C", str(repo), "merge", "-q", "--no-ff", "orch/u1", "-m", "merge u1"],
        env=env,
        check=True,
    )
    merge1_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    snap1 = repo / ".mz/snapshots/review-0001"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(snap1), merge1_sha],
        env=env,
        check=True,
    )
    snap_tree = subprocess.run(
        ["git", "-C", str(snap1), "rev-parse", "HEAD^{tree}"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    task_dir = repo / ".mz/task/2026_11_15_anon_legacy_pipeline"
    task_dir.mkdir(parents=True)
    art1 = task_dir / "g1.md"
    art1.write_text("Minor doc nit.\nVERDICT: FAIL\n")

    raw_fixtures = FIXTURES_PATH.read_text(encoding="utf-8")
    # Ensure portable anonymized fixture contains zero hardcoded home paths
    assert "/home/" not in raw_fixtures
    fixtures = cast(Object, json.loads(raw_fixtures))
    leg = cast(Object, fixtures["legacy_pre_adaptive_run"])

    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"
    protected_hash = "f" * 64

    replacements = {
        "@REPO_ROOT@": str(repo.resolve()),
        "@DAG_PATH@": str(dag_path.resolve()),
        "@BASE_SHA@": base_sha,
        "@U1_HEAD@": u1_head,
        "@MERGE1_SHA@": merge1_sha,
        "@SNAPSHOT_1@": str(snap1.resolve()),
        "@SNAPSHOT_TREE_1@": snap_tree,
        "@ART_1@": str(art1.resolve()),
        "@ART_1_SHA@": _sha256(art1),
        "@PROTECTED_DIGEST@": protected_hash,
    }
    dag_text = json.dumps(leg["dag"])
    for k, v in replacements.items():
        dag_text = dag_text.replace(k, v)
    dag_obj = cast(Object, json.loads(dag_text))
    u1_digest = execution_state.unit_digest(cast(list[Object], dag_obj["units"])[0])
    replacements["@U1_DIGEST@"] = u1_digest

    exec_text = json.dumps(leg["execution"])
    for k, v in replacements.items():
        exec_text = exec_text.replace(k, v)
    exec_obj = cast(Object, json.loads(exec_text))
    # Simulate an active approved protected retry grant freezing the DAG
    exec_obj["retry_grants"] = {
        "U3_Anon_Protected": [
            {
                "decision_ref": "t3:anon-thread:msg-1",
                "status": "approved",
                "binding": {"unit": "U3_Anon_Protected"},
            }
        ]
    }
    dag_path.write_text(json.dumps(dag_obj, sort_keys=True))
    state_path.write_text(json.dumps(exec_obj, sort_keys=True))
    dag_bytes_before = dag_path.read_bytes()

    # 1. Resume init + ready + metrics on legacy pre-adaptive DAG
    _run_exec(dag_path, state_path, "init")
    ready_units = cast(list[Object], _run_exec_any(dag_path, state_path, "ready"))
    assert [str(u["id"]) for u in ready_units] == ["U4_Anon_Next"]

    # Protected retry DAG bytes remain 100% immutable!
    assert dag_path.read_bytes() == dag_bytes_before

    # Attempting rolling-wave-init while protected retry grant is active leaves DAG bytes untouched
    _run_exec(dag_path, state_path, "rolling-wave-init")
    assert dag_path.read_bytes() == dag_bytes_before

    # Review/deferral/fallback history stays intact and unrecorded historical values stay "unknown"
    resumed_state = cast(Object, json.loads(state_path.read_text()))
    assert (
        cast(Object, cast(Object, resumed_state["groups"])["review-0001"])["disposition"]
        == "accepted_with_deferrals"
    )
    assert (
        cast(Object, cast(Object, resumed_state["findings"])["src/core/base.py:doc-nit"])[
            "lifecycle"
        ]
        == "owner_deferred"
    )
    assert len(cast(list[Json], resumed_state["provider_fallbacks"])) == 1

    # Lazy baseline pre-integration check on running unit U2_Anon_InFlight (no assumptions) passes
    pre_u2 = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "pre_integration",
        "--unit",
        "U2_Anon_InFlight",
        "--worktree",
        str(repo),
    )
    assert pre_u2["can_integrate"] is True
    assert pre_u2["freshness"] == "current"


def test_m12_historical_replay_with_portable_anonymized_fixtures(tmp_path: Path) -> None:
    from execution_amendments import record_amendment, record_stale_detection

    fixtures = cast(Object, json.loads(FIXTURES_PATH.read_text(encoding="utf-8")))
    trace = cast(Object, fixtures["historical_contract_drift_trace"])

    repo = tmp_path / "replay_repo"
    repo.mkdir()
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    dag_str = json.dumps(trace["dag"]).replace("@REPO_ROOT@", str(repo.resolve()))
    dag_obj = cast(Object, json.loads(dag_str))
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    state_obj = cast(Object, json.loads(state_path.read_text()))
    for ev_raw in cast(list[Object], trace["events"]):
        if ev_raw["type"] == "stale":
            record_stale_detection(
                state_obj,
                unit=str(ev_raw["unit"]),
                stage=str(ev_raw["stage"]),
                reason=str(ev_raw["reason"]),
                assumption_id=str(ev_raw["assumption_id"]),
            )
        elif ev_raw["type"] == "amendment":
            req = {k: v for k, v in ev_raw.items() if k != "type"}
            record_amendment(state_obj, dag_obj, req)
    state_path.write_text(json.dumps(state_obj))

    # Replay twice to prove idempotence and deduplication
    rep1 = _run_exec(dag_path, state_path, "reconcile-replay")
    rep2 = _run_exec(dag_path, state_path, "reconcile-replay")
    assert rep1 == rep2
    assert rep1["deduplicated_stale_events"] == 2
    assert rep1["deduplicated_amendments"] == 5

    adv_by_kind = {
        str(cast(Object, a)["kind"]): cast(Object, a) for a in cast(list[Json], rep1["advisories"])
    }
    assert "inspect_remaining_consumers" in adv_by_kind
    assert adv_by_kind["inspect_remaining_consumers"]["remaining_consumers"] == ["U4_Route_C"]
    assert "recalculate_ownership" in adv_by_kind
    assert "reconcile_after_contract_repairs" in adv_by_kind


def test_m12_e2e_error_semantics_storage_escalation_missing_registry_and_interruption_idempotence(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(
        repo,
        env,
        {
            "src/store.py": (
                "STORAGE_ENGINE = 'json_file'\n\n"
                "class DuplicateKeyError(Exception):\n    pass\n\n"
                "def save_record(key: str, data: dict) -> bool:\n"
                "    if not key:\n"
                "        raise DuplicateKeyError('bad')\n"
                "    return True\n"
            )
        },
    )
    task_dir = repo / ".mz/task/t_e2e_cases"
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    dag_obj: Object = {
        "task": "2026_12_19_e2e_cases",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Data",
                "title": "Data layer",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Data layer works standalone",
            }
        ],
        "units": [
            {
                "id": "U1_Store",
                "title": "Store",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Update store",
                "owns": ["src/store.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1_Data",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U2_Error_Consumer",
                "title": "Error semantics consumer",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nHandle save_record errors.\n\n"
                    "## Acceptance\n- Maps conflict errors cleanly."
                ),
                "owns": ["src/err_handler.py"],
                "verify": "true",
                "depends_on": ["U1_Store"],
                "assumptions": [
                    {
                        "id": "A_Err",
                        "kind": "error_semantics",
                        "dependency": "U1_Store",
                        "subject": "save_record",
                        "expected": "raises DuplicateKeyError on duplicate key",
                        "evidence_paths": ["src/store.py"],
                    }
                ],
                "shipment": "S1_Data",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U3_Storage_Consumer",
                "title": "Storage engine consumer",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nBackup json_file store.\n\n## Acceptance\n- Copies JSON snapshot."
                ),
                "owns": ["src/backup.py"],
                "verify": "true",
                "depends_on": ["U1_Store"],
                "assumptions": [
                    {
                        "id": "A_Storage",
                        "kind": "storage",
                        "dependency": "U1_Store",
                        "subject": "STORAGE_ENGINE",
                        "expected": "STORAGE_ENGINE = 'json_file'",
                        "evidence_paths": ["src/store.py"],
                    }
                ],
                "shipment": "S1_Data",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U4_Missing_Registry",
                "title": "Registry consumer",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nLoad plugin registry.\n\n## Acceptance\n- Parses registry entries."
                ),
                "owns": ["src/loader.py"],
                "verify": "true",
                "depends_on": ["U1_Store"],
                "assumptions": [
                    {
                        "id": "A_Reg",
                        "kind": "registry",
                        "dependency": "U1_Store",
                        "subject": "PLUGINS",
                        "expected": "PLUGINS = []",
                        "evidence_paths": ["src/registry/plugins_registry.py"],
                    }
                ],
                "shipment": "S1_Data",
                "estimate_minutes": 10,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    # U1_Store changes STORAGE_ENGINE -> 'sqlite_wal', changes exception to RecordConflictError,
    # and never creates src/registry/plugins_registry.py!
    _commit_merge_and_pass_group(
        repo,
        dag_path,
        state_path,
        unit_id="U1_Store",
        base_sha=base_sha,
        updates={
            "src/store.py": (
                "STORAGE_ENGINE = 'sqlite_wal'\n\n"
                "class RecordConflictError(Exception):\n    pass\n\n"
                "def save_record(key: str, data: dict) -> bool:\n"
                "    if not key:\n"
                "        raise RecordConflictError('conflict')\n"
                "    return True\n"
            )
        },
        env=env,
        round_num=1,
    )

    # 1. Error semantics -> needs_check with focused scope, then resolved via reconcile-resolve
    err_rec = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U2_Error_Consumer",
        "--worktree",
        str(repo),
    )
    assert err_rec["freshness"] == "needs_check"
    assert err_rec["semantic_review_scope"] is not None

    res_req = task_dir / "resolve_err.json"
    res_req.write_text(
        json.dumps(
            {
                "unit": "U2_Error_Consumer",
                "decision": "refresh_implementation",
                "worktree": str(repo),
                "agent_calls": 1,
                "tokens": 410,
                "duration_seconds": 0.45,
                "implementation_notes": "Catch RecordConflictError from src/store.py",
                "updated_assumptions": [
                    {
                        "id": "A_Err",
                        "kind": "error_semantics",
                        "dependency": "U1_Store",
                        "subject": "save_record",
                        "expected": "raise RecordConflictError('conflict')",
                        "evidence_paths": ["src/store.py"],
                    }
                ],
            }
        )
    )
    res_out = _run_exec(dag_path, state_path, "reconcile-resolve", "--request", str(res_req))
    assert res_out["freshness"] == "current"

    # 2. Storage decision escalation -> blocked (auto-refresh refuses silent storage change!)
    st_rec = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U3_Storage_Consumer",
        "--worktree",
        str(repo),
    )
    assert st_rec["freshness"] == "blocked"
    m0 = cast(list[Object], st_rec["mismatches"])[0]
    assert m0["mismatch_code"] == "storage_decision_escalation"

    # 3. Missing registry -> blocked with missing_registry
    reg_rec = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U4_Missing_Registry",
        "--worktree",
        str(repo),
    )
    assert reg_rec["freshness"] == "blocked"
    assert cast(list[Object], reg_rec["mismatches"])[0]["mismatch_code"] == "missing_registry"

    # 4. Interruption idempotence: re-running ready, reconcile-resolve, and wave-checkpoint produces
    #    identical state without duplicating amendments or losing original_spec!
    _run_exec(dag_path, state_path, "reconcile-resolve", "--request", str(res_req))
    ckpt1 = _run_exec(dag_path, state_path, "wave-checkpoint", "--worktree", str(repo))
    ckpt2 = _run_exec(dag_path, state_path, "wave-checkpoint", "--worktree", str(repo))
    assert ckpt1["blocked_units"] == ckpt2["blocked_units"]

    metrics = _run_exec(dag_path, state_path, "metrics")
    ad = cast(Object, metrics["adaptive"])
    assert cast(Object, ad["amendments_by_cause"])["total"] == 1  # Deduplicated!
    assert cast(Object, ad["refresh"])["tokens"] == 410


def test_m12_e2e_large_independent_dag_deep_chain_repeated_minor_findings_and_overhead(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)

    # Part A: Large independent DAG — 24 units across 4 independent shipments (0 LLM calls)
    large_repo = tmp_path / "large_repo"
    _init_git_repo(large_repo, env, {"README.md": "Large\n"})
    large_dir = large_repo / ".mz/task/t_large"
    large_dir.mkdir(parents=True)
    large_dag_path = large_dir / "dag.json"
    large_state_path = large_dir / "execution.json"

    shipments: list[Json] = [
        {
            "id": f"S{s}_Module_{s}",
            "title": f"Module {s}",
            "repo": str(large_repo),
            "parent": None,
            "shared": [],
            "standalone": f"Module {s} works standalone",
            "oversize_reason": "Cohesive 6-part module benchmark",
        }
        for s in range(1, 5)
    ]
    large_units: list[Json] = []
    for s in range(1, 5):
        for k in range(1, 7):
            uid = f"U{s}{k}_Mod{s}_Part{k}"
            deps = [] if k <= 3 else [f"U{s}{k - 3}_Mod{s}_Part{k - 3}"]
            large_units.append(
                {
                    "id": uid,
                    "title": f"Shipment {s} unit {k}",
                    "kind": "change",
                    "repo": str(large_repo),
                    "skill": "mz-dev-pipe:build",
                    "spec": f"## Goal\nBuild {uid}.\n\n## Acceptance\n- Passes {uid} check.",
                    "owns": [f"src/s{s}/p{k}.py"],
                    "verify": f"pytest tests/s{s}/test_p{k}.py -q",
                    "depends_on": cast(list[Json], deps),
                    "shipment": f"S{s}_Module_{s}",
                    "estimate_minutes": 10,
                    "status": "pending",
                }
            )
    large_dag_path.write_text(
        json.dumps(
            {
                "task": "2026_12_19_large_dag",
                "project": str(large_repo),
                "delivery": "local",
                "shipments": shipments,
                "units": large_units,
            }
        )
    )
    _run_exec(large_dag_path, large_state_path, "init")

    t0 = time.perf_counter()
    rw_large = _run_exec(large_dag_path, large_state_path, "rolling-wave-init")
    t_rw_ms = (time.perf_counter() - t0) * 1000.0

    # All 4 independent shipments activate in parallel (12 root units ready!)
    assert len(cast(list[Json], rw_large["activated_shipments"])) == 4
    t1 = time.perf_counter()
    ready_large = cast(list[Object], _run_exec_any(large_dag_path, large_state_path, "ready"))
    t_ready_ms = (time.perf_counter() - t1) * 1000.0
    assert len(ready_large) == 12
    # Deterministic local helper overhead stays bounded without LLM calls
    assert t_rw_ms < 5000.0
    assert t_ready_ms < 3000.0

    # Part B: Deep 6-wave chain with rolling-wave promotion + repeated minor findings (no repairs!)
    deep_repo = tmp_path / "deep_repo"
    base_sha = _init_git_repo(
        deep_repo,
        env,
        {"src/layer0.py": "def fn_0(v: int) -> int:\n    return v\n"},
    )
    deep_dir = deep_repo / ".mz/task/t_deep"
    deep_dir.mkdir(parents=True)
    deep_dag_path = deep_dir / "dag.json"
    deep_state_path = deep_dir / "execution.json"

    deep_units: list[Json] = []
    for d in range(1, 7):
        uid = f"W{d}_Layer_{d}"
        deps = [] if d == 1 else [f"W{d - 1}_Layer_{d - 1}"]
        asms: list[Json] = (
            []
            if d == 1
            else [
                {
                    "id": f"A_L{d - 1}",
                    "kind": "api",
                    "dependency": f"W{d - 1}_Layer_{d - 1}",
                    "subject": f"fn_{d - 1}",
                    "expected": f"def fn_{d - 1}(v: int) -> int",
                    "evidence_paths": [f"src/layer{d - 1}.py"],
                }
            ]
        )
        deep_units.append(
            {
                "id": uid,
                "title": f"Layer {d}",
                "kind": "change",
                "repo": str(deep_repo),
                "skill": "mz-dev-pipe:build",
                "spec": f"## Goal\nImplement fn_{d}.\n\n## Acceptance\n- Returns int.",
                "owns": [f"src/layer{d}.py"],
                "verify": f"pytest tests/test_layer{d}.py -q",
                "depends_on": cast(list[Json], deps),
                "assumptions": asms,
                "shipment": "S1_Deep",
                "estimate_minutes": 10,
                "status": "pending",
            }
        )
    deep_dag_path.write_text(
        json.dumps(
            {
                "task": "2026_12_19_deep_chain",
                "project": str(deep_repo),
                "delivery": "local",
                "shipments": [
                    {
                        "id": "S1_Deep",
                        "title": "Deep chain",
                        "repo": str(deep_repo),
                        "parent": None,
                        "shared": [],
                        "standalone": "6-layer chain works standalone",
                        "oversize_reason": "6-layer sequential pipeline chain",
                    }
                ],
                "units": deep_units,
            }
        )
    )
    _run_exec(deep_dag_path, deep_state_path, "init")
    _run_exec(deep_dag_path, deep_state_path, "rolling-wave-init")

    cur_base = base_sha
    for d in range(1, 7):
        uid = f"W{d}_Layer_{d}"
        # Only current wave's single finalized unit is ready — never future waves!
        ready_now = cast(list[Object], _run_exec_any(deep_dag_path, deep_state_path, "ready"))
        assert [str(u["id"]) for u in ready_now] == [uid]

        # Merge wave d with a minor cosmetic finding in every wave
        cur_base = _commit_merge_and_pass_group(
            deep_repo,
            deep_dag_path,
            deep_state_path,
            unit_id=uid,
            base_sha=cur_base,
            updates={f"src/layer{d}.py": f"def fn_{d}(v: int) -> int:\n    return v + {d}\n"},
            env=env,
            round_num=d,
            minor_findings=[
                {
                    "key": f"src/layer{d}.py:minor-doc-{d}",
                    "class_id": "minor-doc",
                    "role": "code",
                    "location": f"src/layer{d}.py:1",
                    "summary": "Docstring could mention units",
                    "trigger": "reading code",
                    "impact": "cosmetic",
                    "frequency": "rare",
                    "evidence": f"src/layer{d}.py:1",
                    "reason": "cosmetic docstring note",
                }
            ],
        )
        ckpt_deep = _run_exec(
            deep_dag_path,
            deep_state_path,
            "wave-checkpoint",
            "--shipment",
            "S1_Deep",
            "--worktree",
            str(deep_repo),
        )
        assert ckpt_deep["verification_ok"] is True

    deep_metrics = _run_exec(deep_dag_path, deep_state_path, "metrics")
    assert deep_metrics["accepted_deferred"] == 6
    assert deep_metrics["first_pass"] == 6
    assert deep_metrics["repeats"] == 0
    assert cast(Object, deep_metrics["waiting"])["awaiting_gates"] == []

    ad_deep = cast(Object, deep_metrics["adaptive"])
    by_depth = cast(Object, ad_deep["by_depth"])
    for depth_idx in range(6):
        d_bucket = cast(Object, by_depth[str(depth_idx)])
        assert d_bucket["first_pass"] == 1
        assert d_bucket["repairs"] == 0
    # Repeated minor findings triggered ZERO contract-repair or no-progress advisories!
    assert ad_deep["advisories"] == []


def test_m12_adaptive_dag_eval_fixture_and_graders_succeed(tmp_path: Path) -> None:
    case = cast(dict[str, object], yaml.safe_load((EVAL_CASE_DIR / "case.yaml").read_text()))
    assert case["schema_version"] == "1.1"

    work = tmp_path / "eval_adaptive_run"
    work.mkdir()
    subprocess.run(["bash", str(EVAL_CASE_DIR / "fixture.sh")], cwd=work, check=True)

    task_dir = work / ".mz/task/2026_12_19_eval_adaptive"
    dag_path = task_dir / "dag.json"
    exec_path = task_dir / "execution.json"

    ckpt = _run_exec(
        dag_path,
        exec_path,
        "wave-checkpoint",
        "--shipment",
        "S1_Auth",
        "--worktree",
        str(work),
    )
    assert "U2_Token_Api" in cast(list[str], ckpt["refreshed_units"])
    ready_out = cast(list[Object], _run_exec_any(dag_path, exec_path, "ready"))
    assert [str(u["id"]) for u in ready_out] == ["U2_Token_Api"]

    graders = cast(list[dict[str, object]], case["graders"])
    for grader in graders:
        if grader["type"] != "regex":
            continue
        target = cast(dict[str, str], grader["target"])
        content = (work / target["path"]).read_text()
        assert re.search(str(grader["pattern"]), content), f"grader {grader['name']} failed"
