from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import cast

from tests.mz_orchestrate.test_execution import SCRIPT, Json, Object

SCRIPTS_DIR = SCRIPT.parent
DAG_SH = SCRIPTS_DIR / "dag.sh"
DAG_VIEW = SCRIPTS_DIR / "dag_view.py"
INTEGRATE_SH = SCRIPTS_DIR / "integrate.sh"


def _git_env(home: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }


def _init_repo(repo: Path, env: dict[str, str]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], env=env, check=True)
    (repo / ".gitignore").write_text(".mz/\n")
    (repo / "src").mkdir(parents=True)
    (repo / "src/w1.py").write_text("def step_one(x: int) -> int:\n    return x + 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], env=env, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], env=env, check=True)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _run_exec_any(dag_path: Path, state_path: Path, *args: str, code: int = 0) -> Json:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--dag", str(dag_path), "--state", str(state_path), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == code, (
        f"expected {code}, got {proc.returncode}: {proc.stdout}\n{proc.stderr}"
    )
    return cast(Json, json.loads(proc.stdout))


def _run_exec(dag_path: Path, state_path: Path, *args: str, code: int = 0) -> Object:
    return cast(Object, _run_exec_any(dag_path, state_path, *args, code=code))


def test_m4_and_m5_rolling_wave_blocks_preliminary_activates_parallel_and_promotes_at_checkpoint(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_repo(repo, env)

    task_name = "2026_12_19_rolling_wave"
    task_dir = repo / ".mz/task" / task_name
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    # 3-wave chain in S1_Chain + independent sibling shipment S2_Parallel:
    # Complete architecture, dependency graph, acceptance criteria and estimates on ALL units.
    dag_obj: Object = {
        "task": task_name,
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Chain",
                "title": "Three-wave chain",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Three-wave pipeline works standalone",
            },
            {
                "id": "S2_Parallel",
                "title": "Independent parallel shipment",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Independent audit export works standalone",
            },
        ],
        "units": [
            {
                "id": "U1_Wave1_Core",
                "title": "Wave 1 core",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nBuild step_one.\n\n## Acceptance\n- Returns incremented int.",
                "owns": ["src/w1.py"],
                "verify": "pytest tests/test_w1.py -q",
                "depends_on": [],
                "shipment": "S1_Chain",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U2_Wave2_Service",
                "title": "Wave 2 service",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nBuild service.\n\n"
                    "## Given by U1_Wave1_Core\nCalls `step_one(x: int) -> int`.\n\n"
                    "## Acceptance\n- Service doubles step_one output."
                ),
                "owns": ["src/w2.py"],
                "verify": "pytest tests/test_w2.py -q",
                "depends_on": ["U1_Wave1_Core"],
                "assumptions": [
                    {
                        "id": "A_W1",
                        "kind": "api",
                        "dependency": "U1_Wave1_Core",
                        "subject": "step_one",
                        "expected": "def step_one(x: int) -> int",
                        "evidence_paths": ["src/w1.py"],
                    }
                ],
                "shipment": "S1_Chain",
                "estimate_minutes": 15,
                "status": "pending",
            },
            {
                "id": "U3_Wave3_Cli",
                "title": "Wave 3 CLI",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nCLI wrapper.\n\n## Acceptance\n- Prints service result to stdout."
                ),
                "owns": ["src/w3.py"],
                "verify": "pytest tests/test_w3.py -q",
                "depends_on": ["U2_Wave2_Service"],
                "shipment": "S1_Chain",
                "estimate_minutes": 15,
                "status": "pending",
            },
            {
                "id": "U4_Parallel_Export",
                "title": "Independent sibling export",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nExport CSV.\n\n## Acceptance\n- Writes valid header row.",
                "owns": ["src/export.py"],
                "verify": "pytest tests/test_export.py -q",
                "depends_on": [],
                "shipment": "S2_Parallel",
                "estimate_minutes": 12,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    # 1. Initialize rolling-wave tiers:
    #    Wave 1 roots across BOTH independent shipments -> finalized
    #    Wave 2 -> partial
    #    Wave 3 -> preliminary
    init_tiers = _run_exec(dag_path, state_path, "rolling-wave-init")
    tiers = cast(dict[str, str], init_tiers["tiers"])
    assert tiers == {
        "U1_Wave1_Core": "finalized",
        "U2_Wave2_Service": "partial",
        "U3_Wave3_Cli": "preliminary",
        "U4_Parallel_Export": "finalized",
    }

    # 2. Both independent shipments S1_Chain and S2_Parallel activate in parallel after base sync;
    #    preliminary/partial units CANNOT be dispatched or marked running!
    ready_initial = cast(list[Object], _run_exec_any(dag_path, state_path, "ready"))
    assert [str(u["id"]) for u in ready_initial] == ["U1_Wave1_Core", "U4_Parallel_Export"]

    bad_mark = subprocess.run(
        ["bash", str(DAG_SH), str(dag_path), "mark", "U3_Wave3_Cli", "running"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_mark.returncode != 0
    assert "planning_tier" in bad_mark.stderr

    # Even if U1 merges with a renamed API `compute_step_one`, U2_Wave2_Service is STILL `partial`
    # so ready withholds it until the bounded wave-checkpoint refreshes and promotes it!
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "-B", "orch/rw/U1", base_sha],
        env=env,
        check=True,
    )
    (repo / "src/w1.py").write_text("def compute_step_one(x: int) -> int:\n    return x + 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "src/w1.py"], env=env, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "U1"], env=env, check=True)
    u1_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], env=env, check=True)
    subprocess.run(
        ["git", "-C", str(repo), "merge", "-q", "--no-ff", "orch/rw/U1", "-m", "merge U1"],
        env=env,
        check=True,
    )
    merge_sha = subprocess.run(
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
            "U1_Wave1_Core",
            "merged",
            f"base_commit={base_sha}",
            f"head_commit={u1_head}",
            "branch=orch/rw/U1",
        ],
        check=True,
    )
    _run_exec(
        dag_path,
        state_path,
        "record-merge",
        "--unit",
        "U1_Wave1_Core",
        "--worktree",
        str(repo),
        "--commit",
        merge_sha,
    )
    g1 = _run_exec(
        dag_path,
        state_path,
        "group",
        "--worktree",
        str(repo),
        "--snapshot-path",
        str(tmp_path / "snap1"),
    )
    art = task_dir / "g1.md"
    art.write_text("VERDICT: PASS\n")
    import hashlib

    ev = task_dir / "ev1.json"
    ev.write_text(
        json.dumps(
            {
                "group": g1["id"],
                "base": g1["base"],
                "head": g1["head"],
                "units": g1["units"],
                "coverage": g1["units"],
                "raw_verdict": "PASS",
                "verdict": "PASS",
                "disposition": "accepted",
                "isolation": "qualified",
                "roles": ["code", "design"],
                "artifacts": [
                    {"path": str(art), "sha256": hashlib.sha256(art.read_bytes()).hexdigest()}
                ],
            }
        )
    )
    _run_exec(
        dag_path, state_path, "review-result", "--group", str(g1["id"]), "--evidence", str(ev)
    )

    # Before wave-checkpoint, U2 is still partial -> only U4_Parallel_Export is ready
    ready_pre_ckpt = cast(list[Object], _run_exec_any(dag_path, state_path, "ready"))
    assert [str(u["id"]) for u in ready_pre_ckpt] == ["U4_Parallel_Export"]

    # U2's only dependency is merged and reviewed, so the hold is auto-promotable; U3 is not listed.
    pre_held = cast(
        list[Object], _run_exec(dag_path, state_path, "ready", "--include-held")["held"]
    )
    assert [(h["unit"], h["action"], h["auto"]) for h in pre_held] == [
        ("U2_Wave2_Service", "wave_checkpoint", True)
    ]

    # 3. Bounded wave-checkpoint checks contracts, ownership, verification, ordering,
    #    refreshes U2's spec to compute_step_one, promotes U2 -> finalized and U3 -> partial,
    #    and emits a compact report!
    ckpt = _run_exec(
        dag_path,
        state_path,
        "wave-checkpoint",
        "--shipment",
        "S1_Chain",
        "--worktree",
        str(repo),
    )
    assert cast(int, ckpt["contracts_checked"]) >= 1
    assert ckpt["ownership_ok"] is True
    assert ckpt["verification_ok"] is True
    assert ckpt["ordering_ok"] is True
    assert "U2_Wave2_Service" in cast(list[str], ckpt["refreshed_units"])
    promoted = cast(dict[str, str], ckpt["promoted"])
    assert promoted["U2_Wave2_Service"] == "finalized"
    assert promoted["U3_Wave3_Cli"] == "partial"
    compact = str(ckpt["compact_report"])
    assert "Wave checkpoint" in compact
    assert len(compact.splitlines()) <= 6

    # Now U2_Wave2_Service is finalized & fresh -> ready returns BOTH U2 and U4_Parallel_Export,
    # while U3_Wave3_Cli (partial) stays gated!
    ready_post_ckpt = cast(list[Object], _run_exec_any(dag_path, state_path, "ready"))
    assert [str(u["id"]) for u in ready_post_ckpt] == [
        "U2_Wave2_Service",
        "U4_Parallel_Export",
    ]

    # 4. Verify CLI text drift indicator and HTML dashboard drift indicators (<script count == 4!)
    sum_out = subprocess.run(
        ["bash", str(DAG_SH), str(dag_path), "summary", "45", "3", str(state_path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert "Drift:" in sum_out
    assert "refreshes 1" in sum_out
    assert "tiers 3fin/1part/0pre" in sum_out

    out_html = task_dir / "dag.html"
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
        check=True,
    )
    html_text = out_html.read_text(encoding="utf-8")
    assert html_text.count("<script") == 4
    assert "Adaptive" in html_text
    assert "partial" in html_text


def test_m9_advisory_thresholds_and_replay_validation_before_intervention(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    _init_repo(repo, env)

    task_dir = repo / ".mz/task/t_adv"
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    # Build 5 units: U1 upstream, U2/U3/U4 consumers of U1's step_one, U5 stalled unit
    dag_obj: Object = {
        "task": "2026_12_19_advisories",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Main",
                "title": "Main",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Works standalone",
            }
        ],
        "units": cast(
            list[Json],
            [
                {
                    "id": "U1_Upstream",
                    "title": "Upstream",
                    "kind": "change",
                    "repo": str(repo),
                    "skill": "mz-dev-pipe:build",
                    "spec": "Upstream",
                    "owns": ["src/w1.py"],
                    "verify": "true",
                    "depends_on": [],
                    "shipment": "S1_Main",
                    "estimate_minutes": 10,
                    "status": "merged",
                    "head_commit": "1111111111111111111111111111111111111111",
                },
                *[
                    {
                        "id": f"U{idx}_Consumer",
                        "title": f"Consumer {idx}",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": f"## Goal\nConsumer {idx}.\n\n## Acceptance\n- Works.",
                        "owns": [f"src/c{idx}.py"],
                        "verify": "true",
                        "depends_on": ["U1_Upstream"],
                        "assumptions": [
                            {
                                "id": "A_Step",
                                "kind": "api",
                                "dependency": "U1_Upstream",
                                "subject": "step_one",
                                "expected": "def step_one(x: int) -> int",
                                "evidence_paths": ["src/w1.py"],
                            }
                        ],
                        "shipment": "S1_Main",
                        "estimate_minutes": 10,
                        "status": "pending",
                    }
                    for idx in (2, 3, 4)
                ],
            ],
        ),
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    # Mutate src/w1.py so step_one is missing -> reconcile U2 and U3 (2 units same mismatch!)
    (repo / "src/w1.py").write_text(
        "def step_one_v2(x: int, scale: int) -> int:\n    return x * scale\n"
    )
    _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U2_Consumer",
        "--worktree",
        str(repo),
    )
    _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U3_Consumer",
        "--worktree",
        str(repo),
    )

    # Record 2 ownership amendments (including a duplicate replay!) -> recalculate_ownership
    for rev in ("rev-o1", "rev-o1", "rev-o2"):
        req = task_dir / f"own_{rev}.json"
        req.write_text(
            json.dumps(
                {
                    "reason": "ownership_incomplete",
                    "revision": rev,
                    "source": "strays",
                    "affected_unit": "U2_Consumer",
                    "approval": "owner_approved",
                    "resulting_work": "replan",
                    "paths": ["src/shared_registry.py"],
                }
            )
        )
        _run_exec(dag_path, state_path, "amendment-record", "--request", str(req))

    # Record 3 consecutive contract repairs -> reconcile_after_contract_repairs
    for idx in (1, 2, 3):
        req = task_dir / f"crep_{idx}.json"
        req.write_text(
            json.dumps(
                {
                    "reason": "upstream_contract_changed",
                    "revision": f"rev-c{idx}",
                    "source": f"review-000{idx}",
                    "affected_unit": "U2_Consumer",
                    "approval": "owner_approved",
                    "resulting_work": "repair",
                }
            )
        )
        _run_exec(dag_path, state_path, "amendment-record", "--request", str(req))

    # Mark all remaining pending units blocked in reconcile to trigger escalate_no_progress
    _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U4_Consumer",
        "--worktree",
        str(repo),
    )
    state_data = cast(Object, json.loads(state_path.read_text()))
    rec_units = cast(Object, cast(Object, state_data["reconcile"])["units"])
    for uid in ("U2_Consumer", "U3_Consumer", "U4_Consumer"):
        cast(Object, rec_units[uid])["freshness"] = "blocked"
    state_path.write_text(json.dumps(state_data))

    # Validate via replay before intervention!
    replay = _run_exec(dag_path, state_path, "reconcile-replay")
    assert replay["replay_validated"] is True
    codes = {
        str(cast(Object, a)["kind"])
        for a in cast(list[Json], replay["advisories"])
        if cast(Object, a).get("intervention_ready") is True
    }
    assert "inspect_remaining_consumers" in codes
    assert "recalculate_ownership" in codes
    assert "reconcile_after_contract_repairs" in codes
    assert "escalate_no_progress" in codes

    # Verify inspect_remaining_consumers identified remaining consumer U4 when U2 & U3 hit mismatch
    inspect_adv = next(
        cast(Object, a)
        for a in cast(list[Json], replay["advisories"])
        if cast(Object, a)["kind"] == "inspect_remaining_consumers"
    )
    assert set(cast(list[str], inspect_adv["triggering_units"])) >= {"U2_Consumer", "U3_Consumer"}
    assert "U4_Consumer" in cast(list[str], inspect_adv["remaining_consumers"])
