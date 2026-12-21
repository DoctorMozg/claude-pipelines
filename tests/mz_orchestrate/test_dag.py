import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path

import pytest

DAG = Path(__file__).resolve().parents[2] / "plugins" / "mz-orchestrate" / "scripts" / "dag.sh"
FINAL_PHASE = DAG.parent.parent / "skills" / "orchestrate" / "phases" / "ship.md"
BASH = shutil.which("bash") or "/bin/bash"
REPO = "/work/app"

type Unit = dict[str, object]
type Run = Callable[..., subprocess.CompletedProcess[str]]
type Write = Callable[..., None]
type Strays = Callable[[str], subprocess.CompletedProcess[str]]


def unit(uid: str, *deps: str, **over: object) -> Unit:
    base: Unit = {
        "id": uid,
        "title": f"Unit {uid}",
        "kind": "change",
        "repo": REPO,
        "skill": "mz-dev-pipe:build",
        "spec": "do it",
        "owns": [f"src/{uid.split('_')[0].lower()}/*"],
        "verify": "make test",
        "depends_on": list(deps),
        "shipment": "S1_Main",
        "estimate_minutes": 10,
    }
    return base | over


def ship(sid: str, **over: object) -> Unit:
    base: Unit = {
        "id": sid,
        "title": f"Shipment {sid}",
        "repo": REPO,
        "parent": None,
        "shared": [],
        "standalone": "works merged alone",
    }
    return base | over


def diamond() -> list[Unit]:
    return [
        unit("A_Unit"),
        unit("B_Unit", "A_Unit"),
        unit("C_Unit", "A_Unit"),
        unit(
            "D_Unit", "B_Unit", "C_Unit", kind="review", skill="mz-dev-git:review-branch", owns=[]
        ),
    ]


@pytest.fixture
def dag_path(tmp_path: Path) -> Path:
    return tmp_path / "dag.json"


@pytest.fixture
def write(dag_path: Path) -> Write:
    def _write(units: list[Unit], shipments: list[Unit] | None = None, **top: object) -> None:
        if shipments is None:
            # One shipment per name the units use, in the repo of its first unit.
            repos: dict[str, object] = {}
            for u in units:
                repos.setdefault(str(u["shipment"]), u["repo"])
            shipments = [ship(sid, repo=repo) for sid, repo in repos.items()]
        dag = {"task": "t", "project": REPO, "delivery": "pr", "shipments": shipments}
        dag_path.write_text(json.dumps(dag | top | {"units": units}))

    return _write


@pytest.fixture
def run(dag_path: Path) -> Run:
    def _run(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [BASH, str(DAG), str(dag_path), *args], capture_output=True, text=True, check=False
        )
        if check:
            assert result.returncode == 0, result.stderr
        return result

    return _run


def status(dag_path: Path) -> dict[str, str]:
    units = json.loads(dag_path.read_text())["units"]
    return {u["id"]: u.get("status", "pending") for u in units}


@pytest.mark.parametrize(
    "change", ["valid", "running", "merged", "attempts", "delivery", "stale", "unreviewed", "cycle"]
)
def test_apply_replan_only_installs_reviewed_changes_to_editable_units(
    write: Write, run: Run, dag_path: Path, tmp_path: Path, change: str
) -> None:
    write(
        [
            unit("A_Unit", status="merged", head_commit="old-head"),
            unit("B_Unit", status="failed", attempts=2),
            unit("C_Unit", status="running"),
        ]
    )
    original = tmp_path / "original.json"
    run("snapshot", str(original))
    proposed = json.loads(original.read_text())
    failed = proposed["units"][1]
    failed.update(status="pending", owns=["src/b/*", "src/required.py"])
    proposed["units"].append(unit("D_Unit", "B_Unit", owns=["tests/required.py"]))
    if change == "running":
        proposed["units"][2]["spec"] = "replace an active unit"
    elif change == "merged":
        proposed["units"][0]["status"] = "pending"
    elif change == "attempts":
        failed["attempts"] = 0
    elif change == "delivery":
        proposed["delivery"] = "local"
    elif change == "stale":
        run("mark", "C_Unit", "done")
    elif change == "cycle":
        failed["depends_on"] = ["D_Unit"]
    candidate = tmp_path / "candidate.json"
    candidate.write_text(json.dumps(proposed))
    reviewed = sha256(candidate.read_bytes()).hexdigest()
    if change == "unreviewed":
        candidate.write_bytes(candidate.read_bytes() + b"\n")
    editable = tmp_path / "editable.json"
    editable.write_text(json.dumps(["B_Unit"]))
    before = dag_path.read_bytes()

    result = run(
        "apply-replan", str(candidate), reviewed, str(original), str(editable), check=False
    )

    if change == "valid":
        assert result.returncode == 0, result.stderr
        assert json.loads(dag_path.read_bytes()) == proposed
        assert status(dag_path)["D_Unit"] == "pending"
    else:
        assert result.returncode != 0
        diagnostics = {
            "running": "protected DAG data",
            "merged": "protected DAG data",
            "attempts": "protected DAG data",
            "delivery": "protected DAG data",
            "stale": "live DAG changed",
            "unreviewed": "differs from reviewed bytes",
            "cycle": "cycle through",
        }
        assert diagnostics[change] in result.stderr
        assert dag_path.read_bytes() == before


def test_verification_groups_only_repeated_pending_commands_in_the_same_repo(
    write: Write, run: Run, dag_path: Path
) -> None:
    command = "make test\nmake lint"
    write(
        [
            unit("A_Unit", verify=command),
            unit("B_Unit", verify=command, status="pending"),
            unit("C_Unit", verify=command, repo="/other/app"),
            unit("D_Unit", verify=command, status="running"),
            unit("E_Unit", verify=command, status="merged"),
            unit("F_Review", verify=command, kind="review"),
            unit("G_Context", verify=command, kind="context"),
            unit("H_Unit", verify=command + " "),
        ]
    )
    before = dag_path.read_bytes()

    assert json.loads(run("verification").stdout) == [
        {"repo": REPO, "verify": command, "units": ["A_Unit", "B_Unit"], "duration_seconds": None}
    ]
    assert dag_path.read_bytes() == before


def test_verification_uses_latest_successful_timing_for_exact_repo_and_command(
    write: Write, run: Run, tmp_path: Path
) -> None:
    write([unit("A_Unit"), unit("B_Unit")])
    receipt = {
        "repo": REPO,
        "command": "make test",
        "duration_seconds": 2.5,
        "finished_at": 2,
        "exit_code": 0,
    }
    state = tmp_path / "execution.json"
    state.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "checks": {
                    "older": receipt | {"finished_at": 1, "duration_seconds": 1},
                    "match": receipt,
                    "other-repo": receipt | {"repo": "/else/app", "finished_at": 3},
                    "other-command": receipt | {"command": "make test && true", "finished_at": 4},
                    "failed": receipt | {"exit_code": 1, "finished_at": 5},
                    "legacy": {"command": "make test", "worktree": REPO, "exit_code": 0},
                },
            }
        )
    )

    (group,) = json.loads(run("verification", str(state)).stdout)
    assert group["duration_seconds"] == 2.5


class TestLint:
    def test_a_diamond_passes(self, write: Write, run: Run) -> None:
        write(diamond())

        assert run("lint").stdout == "lint: ok (4 units)\n"

    def test_a_codex_unit_may_work_in_another_repo(self, write: Write, run: Run) -> None:
        write([unit("A_Unit", repo="/other", backend="codex")])

        assert run("lint").stdout == "lint: ok (1 units)\n"

    @pytest.mark.parametrize(
        ("units", "message"),
        [
            ([unit("A_Unit", "B_Unit"), unit("B_Unit", "A_Unit")], "cycle through: A_Unit, B_Unit"),
            ([unit("A_Unit", "Z_Unit")], "A_Unit: depends on unknown unit Z_Unit"),
            ([unit("A_Unit", "A_Unit")], "A_Unit: depends on itself"),
            ([unit("A_Unit"), unit("A_Unit", owns=["x/*"])], "A_Unit: duplicate id"),
            ([unit("A_Unit", owns=[])], "A_Unit: a change unit needs owns globs"),
            ([unit("A_Unit", verify="")], "A_Unit: a change unit needs a verify command"),
            ([unit("A_Unit", kind="refactor")], "A_Unit: kind must be change, review or context"),
            (
                [unit("C_Unit", kind="context", owns=["x/*"]), unit("A_Unit", "C_Unit")],
                "C_Unit: a context unit owns nothing",
            ),
            (
                [unit("C_Unit", kind="context", owns=[])],
                "C_Unit: no unit depends on this context unit",
            ),
            (
                [unit("A_Unit", skill="mz-dev-pipe:optimize")],
                "A_Unit: an optimize unit needs exclusive: true",
            ),
            ([unit("A_Unit", repo="app")], "A_Unit: repo must be an absolute path"),
            ([unit("A_Unit", backend="cloud")], "A_Unit: unknown backend cloud"),
            (
                [unit("A_Unit", repo="/other", backend="subagent")],
                "A_Unit: a subagent can only work",
            ),
            ([unit("Q3a")], "Q3a: id must be a plan reference and a name"),
            ([unit("Q3a_Vector Lookup")], "Q3a_Vector Lookup: id must be"),
            ([unit("Q3a_" + "Long" * 8)], f"Q3a_{'Long' * 8}: id must be"),
        ],
    )
    def test_bad_dags_fail_with_the_reason(
        self, write: Write, run: Run, units: list[Unit], message: str
    ) -> None:
        write(units)
        result = run("lint", check=False)

        assert result.returncode == 1
        assert message in result.stderr

    def test_parallel_units_owning_one_path_clash(self, write: Write, run: Run) -> None:
        write([unit("A_Unit"), unit("B_Unit", owns=["src/a/models.py"])])
        result = run("lint", check=False)

        assert result.returncode == 1
        assert (
            "A_Unit, B_Unit: can run in parallel but both own src/a/* ~ src/a/models.py"
            in result.stderr
        )

    @pytest.mark.parametrize(
        "second",
        [
            unit("B_Unit", "A_Unit", owns=["src/a/models.py"]),
            unit("B_Unit", owns=["src/a/*"], repo="/work/other", shipment="S2_Other"),
            unit("B_Unit", owns=["src/ab/*"]),
        ],
        ids=["ordered-by-a-dependency", "other-repo", "sibling-directory"],
    )
    def test_shared_paths_are_fine_when_units_cannot_collide(
        self, write: Write, run: Run, second: Unit
    ) -> None:
        write([unit("A_Unit", owns=["src/a/*"]), second])

        assert run("lint").returncode == 0


class TestLintPeerRoles:
    @pytest.fixture
    def peers(self, tmp_path: Path) -> Path:
        role = {"kinds": ["review"], "repos": "any", "paths": ["web/**"], "skills": "any"}
        registry = tmp_path / "peers.json"
        registry.write_text(json.dumps({"peers": [{"name": "rev", "role": role}]}))
        return registry

    def test_a_unit_inside_the_role_passes(self, write: Write, run: Run, peers: Path) -> None:
        write([unit("A_Unit", kind="review", owns=["web/app.ts"], backend="peer:rev")])

        assert run("lint", str(peers)).returncode == 0

    @pytest.mark.parametrize(
        ("over", "message"),
        [
            ({"backend": "peer:ghost"}, "names peer ghost, which is not attached"),
            ({"owns": ["web/*"]}, "kind change is outside the role of rev"),
            ({"kind": "review", "owns": ["src/x.py"]}, "owns src/x.py, outside the paths of rev"),
        ],
    )
    def test_a_pinned_unit_outside_the_role_fails(
        self,
        write: Write,
        run: Run,
        peers: Path,
        over: Unit,
        message: str,
    ) -> None:
        write([unit("A_Unit", **({"backend": "peer:rev"} | over))])
        result = run("lint", str(peers), check=False)

        assert result.returncode == 1
        assert message in result.stderr


class TestFits:
    @pytest.fixture
    def peers(self, tmp_path: Path) -> Path:
        anything = {"kinds": "any", "repos": "any", "paths": "any", "skills": "any"}
        review = anything | {"kinds": ["review"]}
        registry = tmp_path / "peers.json"
        registry.write_text(
            json.dumps(
                {
                    "peers": [
                        {"name": "any", "status": "attached", "role": anything},
                        {"name": "rev", "status": "attached", "role": review},
                        {"name": "gone", "status": "detached", "role": anything},
                    ]
                }
            )
        )
        return registry

    @pytest.mark.parametrize(
        ("over", "expected"),
        [({}, ["any"]), ({"kind": "review", "owns": []}, ["any", "rev"])],
        ids=["change", "review"],
    )
    def test_lists_attached_peers_whose_role_covers_the_unit(
        self,
        write: Write,
        run: Run,
        peers: Path,
        over: Unit,
        expected: list[str],
    ) -> None:
        write([unit("A_Unit", **over)])

        assert run("fits", "A_Unit", str(peers)).stdout.split() == expected

    def test_a_peer_running_a_unit_is_not_free(self, write: Write, run: Run, peers: Path) -> None:
        write([unit("A_Unit"), unit("B_Unit", owns=["src/other/*"])])
        run("mark", "B_Unit", "running", "backend_used=peer:any")

        assert run("fits", "A_Unit", str(peers)).stdout.split() == []


class TestStrays:
    @pytest.fixture(autouse=True)
    def dag(self, write: Write) -> None:
        # B runs in parallel with A; C runs after A.
        write([unit("A_Unit"), unit("B_Unit"), unit("C_Unit", "A_Unit")])

    @pytest.fixture
    def strays(self, dag_path: Path) -> Strays:
        def _strays(scope: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [BASH, str(DAG), str(dag_path), "strays", "A_Unit"],
                input=scope,
                capture_output=True,
                text=True,
                check=False,
            )

        return _strays

    def test_no_edits_outside_owns_pass_silently(self, strays: Strays) -> None:
        result = strays("")
        assert (result.returncode, result.stdout) == (0, "")

    def test_a_small_edit_is_accepted(self, strays: Strays) -> None:
        result = strays("3\tsrc/c/x.py\n17\tREADME.md\n")
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == ["accepted\t3\tsrc/c/x.py", "accepted\t17\tREADME.md"]

    @pytest.mark.parametrize(
        ("scope", "reason"),
        [
            ("1\ta\n1\tb\n1\tc\n", "3 files outside owns, more than 2"),
            ("21\tREADME.md\n", "21 changed lines outside owns, more than 20"),
            ("-\tlogo.png\n", "logo.png is binary"),
            ("1\tuv.lock\n", "uv.lock is a lockfile or migration"),
            (
                "4\tapp/migrations/0002_add.py\n",
                "app/migrations/0002_add.py is a lockfile or migration",
            ),
            ("2\tsrc/b/x.py\n", "src/b/x.py is owned by B_Unit, which can run in parallel"),
        ],
        ids=["files", "lines", "binary", "lockfile", "migration", "parallel-owner"],
    )
    def test_a_big_or_risky_edit_goes_to_the_gate(
        self, strays: Strays, scope: str, reason: str
    ) -> None:
        result = strays(scope)
        assert result.returncode == 3, result.stderr
        assert result.stdout.splitlines() == [f"gate: {reason}"]

    def test_test_and_fixture_files_stand_past_the_caps(self, strays: Strays) -> None:
        scope = "90\ttests/test_a.py\n40\ttests/fixtures/in.json\n5\tsrc/c/x.snap\n7\tREADME.md\n"
        result = strays(scope)
        assert result.returncode == 0, result.stderr
        assert len(result.stdout.splitlines()) == 4

    def test_the_caps_still_count_the_files_that_are_not_tests(self, strays: Strays) -> None:
        result = strays("1\ttests/test_a.py\n1\ta\n1\tb\n1\tc\n")
        assert result.stdout.splitlines() == ["gate: 3 files outside owns, more than 2"]

    @pytest.mark.parametrize(
        ("scope", "reason"),
        [
            ("-\ttests/fixtures/logo.png\n", "tests/fixtures/logo.png is binary"),
            (
                "3\ttests/fixtures/uv.lock\n",
                "tests/fixtures/uv.lock is a lockfile or migration",
            ),
            (
                "3\ttests/migrations/0002_add.py\n",
                "tests/migrations/0002_add.py is a lockfile or migration",
            ),
            (
                "3\tsrc/b/test_b.py\n",
                "src/b/test_b.py is owned by B_Unit, which can run in parallel",
            ),
        ],
        ids=["binary", "lockfile", "migration", "parallel-owner"],
    )
    def test_a_risky_test_path_still_goes_to_the_gate(
        self, strays: Strays, scope: str, reason: str
    ) -> None:
        result = strays(scope)
        assert result.returncode == 3, result.stderr
        assert result.stdout.splitlines() == [f"gate: {reason}"]

    def test_a_skipped_parallel_owner_no_longer_blocks(self, run: Run, strays: Strays) -> None:
        run("skip", "B_Unit")
        assert strays("2\tsrc/b/x.py\n").returncode == 0

    def test_a_malformed_scope_line_is_an_error(self, strays: Strays) -> None:
        result = strays("junk\n")
        assert result.returncode not in (0, 3)
        assert "bad scope line: junk" in result.stderr


class TestExclusive:
    @pytest.fixture(autouse=True)
    def _units(self, write: Write) -> None:
        write([unit("A_Unit"), unit("O_Unit", exclusive=True), unit("B_Unit")])

    def test_a_ready_exclusive_unit_holds_back_the_rest(self, run: Run) -> None:
        assert run("ready").stdout.split() == ["O_Unit"]

    def test_it_waits_until_nothing_runs(self, run: Run) -> None:
        run("mark", "A_Unit", "running")

        assert run("ready").stdout.split() == []

    def test_nothing_starts_beside_it(self, run: Run) -> None:
        run("mark", "O_Unit", "running")

        assert run("ready").stdout.split() == []

    def test_the_rest_go_once_it_has_run(self, run: Run) -> None:
        run("mark", "O_Unit", "merged")

        assert run("ready").stdout.split() == ["A_Unit", "B_Unit"]


class TestScheduling:
    @pytest.fixture(autouse=True)
    def _diamond(self, write: Write) -> None:
        write(diamond())

    def test_only_roots_are_ready_at_the_start(self, run: Run) -> None:
        assert run("ready").stdout.split() == ["A_Unit"]

    def test_merging_a_unit_releases_its_dependents(self, run: Run) -> None:
        run("mark", "A_Unit", "merged")

        assert run("ready").stdout.split() == ["B_Unit", "C_Unit"]

    def test_a_failed_dependency_holds_its_dependents(self, run: Run) -> None:
        run("mark", "A_Unit", "merged")
        run("mark", "B_Unit", "failed")
        run("mark", "C_Unit", "merged")

        assert run("ready").stdout.split() == []

    def test_blocked_shipment_and_its_descendants_do_not_hold_up_other_work(
        self, write: Write, run: Run
    ) -> None:
        write(
            [
                unit("A_Unit", shipment="S1_Root", exclusive=True),
                unit("B_Unit", shipment="S2_Child"),
                unit("C_Unit", shipment="S3_Independent"),
            ],
            [ship("S1_Root"), ship("S2_Child", parent="S1_Root"), ship("S3_Independent")],
        )
        run("ship-mark", "S1_Root", "blocked", "note=missing review")

        assert run("ready").stdout.split() == ["C_Unit"]
        assert run("ship-list", "blocked").stdout.split() == ["S1_Root", "S2_Child"]
        assert run("ship-list", "pending").stdout.split() == ["S3_Independent"]

    def test_a_finished_review_counts_as_satisfied(self, write: Write, run: Run) -> None:
        write([unit("R_Unit", kind="review", owns=[]), unit("F_Unit", "R_Unit")])
        run("mark", "R_Unit", "done")

        assert run("ready").stdout.split() == ["F_Unit"]

    def test_a_finished_context_unit_counts_as_satisfied(self, write: Write, run: Run) -> None:
        write([unit("C_Unit", kind="context", owns=[]), unit("F_Unit", "C_Unit")])
        run("mark", "C_Unit", "done")

        assert run("ready").stdout.split() == ["F_Unit"]

    def test_list_prints_the_units_in_one_status(self, run: Run) -> None:
        run("mark", "A_Unit", "running")

        assert run("list", "running").stdout.split() == ["A_Unit"]
        assert run("list", "pending").stdout.split() == ["B_Unit", "C_Unit", "D_Unit"]

    def test_requeue_does_not_count_the_lost_attempt(self, run: Run, dag_path: Path) -> None:
        run("mark", "A_Unit", "running")
        run("requeue", "A_Unit")
        run("mark", "A_Unit", "running")

        a = json.loads(dag_path.read_text())["units"][0]
        assert (a["status"], a["attempts"]) == ("running", 1)

    def test_requeue_refuses_a_branch_held_by_a_retained_worktree(
        self, write: Write, run: Run, dag_path: Path, tmp_path: Path
    ) -> None:
        repo, retained, retry = (tmp_path / name for name in ("repo", "retained", "retry"))
        branch = "orch/t/A_Unit"
        subprocess.run(["git", "init", "-qb", "main", str(repo)], check=True)
        git = ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.com"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "Base"], check=True)
        (repo / ".git/info/exclude").write_text("worker.log\n")
        subprocess.run([*git, "worktree", "add", "-qb", branch, str(retained)], check=True)
        sentinel = retained / "worker.log"
        sentinel.write_bytes(b"worker evidence\n")
        cleanup = subprocess.run(
            [
                BASH,
                str(DAG.with_name("integrate.sh")),
                "cleanup",
                str(repo),
                str(retained),
                branch,
                "main",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert cleanup.returncode == 1
        assert "did not report a clean status" in cleanup.stderr
        write([unit("A_Unit", repo=str(repo), status="failed", attempts=1, branch=branch)])
        before = dag_path.read_bytes()

        result = run("requeue", "A_Unit", check=False)

        assert result.returncode == 1
        assert branch in result.stderr
        assert dag_path.read_bytes() == before
        retry_branch = branch + ".2"
        run("mark", "A_Unit", "pending")
        run("mark", "A_Unit", "running", f"branch={retry_branch}")
        subprocess.run([*git, "worktree", "add", "-qb", retry_branch, str(retry)], check=True)
        assert json.loads(dag_path.read_text())["units"][0]["attempts"] == 2
        assert sentinel.read_bytes() == b"worker evidence\n"

    def test_mark_running_records_fields_and_counts_attempts(
        self, run: Run, dag_path: Path
    ) -> None:
        run("mark", "A_Unit", "running", "base_commit=abc", "branch=orch/t/A_Unit")
        run("mark", "A_Unit", "running", "note=verifying")
        assert json.loads(dag_path.read_text())["units"][0]["attempts"] == 1

        run("mark", "A_Unit", "pending")
        run("mark", "A_Unit", "running")
        a = json.loads(dag_path.read_text())["units"][0]
        assert (a["status"], a["base_commit"], a["note"], a["attempts"]) == (
            "running",
            "abc",
            "verifying",
            2,
        )

    def test_mark_times_each_attempt(self, run: Run, dag_path: Path) -> None:
        run("mark", "A_Unit", "running")
        run("mark", "A_Unit", "running", "note=verifying")
        a = json.loads(dag_path.read_text())["units"][0]
        assert "ended_at" not in a

        run("mark", "A_Unit", "done")
        a = json.loads(dag_path.read_text())["units"][0]
        assert 0 <= a["ended_at"] - a["started_at"] <= 5

        run("mark", "A_Unit", "running")
        assert "ended_at" not in json.loads(dag_path.read_text())["units"][0]

    def test_mark_extended_leaves_the_session_note_alone(self, run: Run, dag_path: Path) -> None:
        run(
            "mark",
            "A_Unit",
            "running",
            "note=ab12cd34 uds:/x.sock",
            "deadline=2026-01-01T00:00:00Z",
        )
        run("mark", "A_Unit", "running", "deadline=2026-01-01T00:22:30Z", "extended=yes")

        a = json.loads(dag_path.read_text())["units"][0]
        assert (a["note"], a["deadline"], a["extended"]) == (
            "ab12cd34 uds:/x.sock",
            "2026-01-01T00:22:30Z",
            "yes",
        )

    @pytest.mark.parametrize(
        ("args", "message"),
        [
            (("A_Unit", "busy"), "unknown status 'busy'"),
            (("A_Unit", "merged", "status=done"), "mark cannot set 'status'"),
            (("Z_Unit", "merged"), "no unit 'Z_Unit'"),
        ],
    )
    def test_mark_rejects_bad_input_and_keeps_the_dag(
        self, run: Run, dag_path: Path, args: tuple[str, ...], message: str
    ) -> None:
        before = dag_path.read_text()
        result = run("mark", *args, check=False)

        assert result.returncode != 0
        assert message in result.stderr
        assert dag_path.read_text() == before

    def test_skip_drops_the_unit_and_everything_downstream(self, run: Run, dag_path: Path) -> None:
        run("skip", "B_Unit")

        assert status(dag_path) == {
            "A_Unit": "pending",
            "B_Unit": "skipped",
            "C_Unit": "pending",
            "D_Unit": "skipped",
        }


class TestAdd:
    @pytest.fixture(autouse=True)
    def _diamond(self, write: Write) -> None:
        write(diamond())

    def add(self, tmp_path: Path, run: Run, new: Unit) -> subprocess.CompletedProcess[str]:
        path = tmp_path / "unit.json"
        path.write_text(json.dumps(new))
        return run("add", str(path), check=False)

    def test_appends_a_pending_unit_that_becomes_ready(
        self, tmp_path: Path, run: Run, dag_path: Path
    ) -> None:
        for uid in ("A_Unit", "B_Unit", "C_Unit"):
            run("mark", uid, "merged")
        run("mark", "D_Unit", "done")
        review = unit(
            "FR-1_Final_Review",
            kind="review",
            skill="mz-dev-git:review-branch",
            owns=[],
            verify="true",
        )

        assert self.add(tmp_path, run, review).stdout == "lint: ok (5 units)\n"
        assert status(dag_path)["FR-1_Final_Review"] == "pending"
        assert run("ready").stdout == "FR-1_Final_Review\n"

    @pytest.mark.parametrize(
        ("new", "message"),
        [
            (unit("A_Unit"), "A_Unit: duplicate id"),
            (unit("E_Unit", "Z_Unit"), "E_Unit: depends on unknown unit Z_Unit"),
            (unit("E_Unit", owns=["src/a/x.py"]), "A_Unit, E_Unit: can run in parallel"),
        ],
        ids=["duplicate", "unknown-dep", "overlap"],
    )
    def test_a_unit_that_breaks_lint_leaves_the_dag_alone(
        self, tmp_path: Path, run: Run, dag_path: Path, new: Unit, message: str
    ) -> None:
        before = dag_path.read_text()
        result = self.add(tmp_path, run, new)

        assert result.returncode == 1
        assert message in result.stderr
        assert dag_path.read_text() == before
        assert not list(tmp_path.glob("dag.json.*"))


class TestFinalReviewTemplate:
    @pytest.fixture
    def template(self) -> str:
        match = re.search(r'`(\{"id": "FR[^\n]+\})`', FINAL_PHASE.read_text())
        assert match is not None, "ship.md must provide the final-review unit JSON"
        return match.group(1)

    @pytest.fixture
    def review_pattern(self) -> str:
        match = re.search(r"`(FR<final_round>[^`]*\*[^`]*)`", FINAL_PHASE.read_text())
        assert match is not None, "ship.md must identify its final-review units"
        return match.group(1).replace("<final_round>", "1")

    @pytest.mark.parametrize("basename", ["app", "api.v2-prod", "long-repository-name-" * 3])
    def test_prescribed_review_unit_can_be_added_and_dispatched(
        self,
        basename: str,
        template: str,
        review_pattern: str,
        write: Write,
        run: Run,
        tmp_path: Path,
        dag_path: Path,
    ) -> None:
        # A shipment needs a unit to pass lint, so each repo starts with one merged change.
        write(
            [
                unit(
                    f"P{i}_Prior",
                    repo=f"/work/{i}/{basename}",
                    shipment=f"S{i}_Repo",
                    status="merged",
                )
                for i in (1, 2)
            ]
        )
        review_ids: list[str] = []
        for repo_index in (1, 2):
            replacements = {
                "<final_round>": "1",
                "<ship_index>": str(repo_index),
                "<shipment>": f"S{repo_index}_Repo",
                "<repo>": f"/work/{repo_index}/{basename}",
                "<spec>": "Base branch: main. Review every change.",
            }
            rendered = template
            for placeholder, value in replacements.items():
                rendered = rendered.replace(placeholder, value)
            review: Unit = json.loads(rendered)
            review_id = str(review["id"])
            path = tmp_path / "review.json"
            path.write_text(json.dumps(review))

            result = run("add", str(path), check=False)

            assert result.returncode == 0, result.stderr
            assert status(dag_path)[review_id] == "pending"
            assert fnmatchcase(review_id, review_pattern)
            review_ids.append(review_id)
        assert run("ready").stdout.splitlines() == review_ids


class TestRender:
    def test_prints_a_table_counts_and_a_mermaid_graph(self, write: Write, run: Run) -> None:
        write([unit("WU-1_Add", title='Add "x" | y'), unit("WU-2_Use", "WU-1_Add")])
        run("mark", "WU-1_Add", "merged")
        out = run("render").stdout

        assert (
            '| WU-1_Add | Add "x" \\| y | change | mz-dev-pipe:build | app | auto | - | merged |'
            in out
        )
        assert "merged: 1, pending: 1" in out
        assert "  WU_1_Add[\"WU-1_Add: Add 'x' | y\"]" in out
        assert "  WU_1_Add --> WU_2_Use" in out

    @pytest.fixture
    def stacked(self, write: Write) -> None:
        write(
            [
                unit("A_Model", shipment="S1_Auth_Model"),
                unit("B_Api", "A_Model", shipment="S2_Auth_Api", owns=["src/api/*"]),
                unit("C_Ui", shipment="S3_Billing_Ui", owns=["src/ui/*"]),
            ],
            [
                ship("S1_Auth_Model", title="Auth model", standalone="model and migration, tested"),
                ship(
                    "S3_Billing_Ui",
                    title="Billing UI",
                    standalone="page behind the menu",
                    shared=["go.mod"],
                ),
                ship(
                    "S2_Auth_Api",
                    title="Auth API",
                    parent="S1_Auth_Model",
                    standalone="endpoints on the model",
                    oversize_reason="one API surface",
                ),
            ],
        )

    @pytest.mark.usefixtures("stacked")
    def test_groups_units_under_the_shipment_tree(self, run: Run) -> None:
        run("ship-mark", "S1_Auth_Model", "open", "pr_number=12", "pr_url=https://x.test/pull/12")
        out = run("render").stdout.splitlines()

        assert out[:4] == [
            "Delivery: pr",
            "",
            "### S1_Auth_Model: Auth model",
            "Parent: none | Status: open | PR: #12 https://x.test/pull/12",
        ]
        headers = [line for line in out if line.startswith("### ")]
        assert headers == [
            "### S1_Auth_Model: Auth model",
            "### \u21b3 S2_Auth_Api: Auth API",
            "### S3_Billing_Ui: Billing UI",
        ]
        assert "Standalone: endpoints on the model" in out
        assert "Oversize: one API surface" in out
        assert "Shared: go.mod" in out
        assert "Parent: S1_Auth_Model | Status: pending" in out
        # Each unit sits in the table of its own shipment.
        second = out.index("### \u21b3 S2_Auth_Api: Auth API")
        assert any(line.startswith("| B_Api |") for line in out[second : second + 9])
        assert not any(line.startswith("| A_Model |") for line in out[second : second + 9])
        assert "Shipments: open: 1, pending: 2" in out

    @pytest.mark.usefixtures("stacked")
    def test_nests_a_stacked_shipment_in_its_parent_in_the_graph(self, run: Run) -> None:
        graph = run("render").stdout.split("```mermaid\n")[1]

        assert graph.splitlines()[:8] == [
            "graph TD",
            '  subgraph ship_S1_Auth_Model["S1_Auth_Model: Auth model"]',
            '    A_Model["A_Model: Unit A_Model"]',
            '    subgraph ship_S2_Auth_Api["S2_Auth_Api: Auth API"]',
            '      B_Api["B_Api: Unit B_Api"]',
            "    end",
            "  end",
            '  subgraph ship_S3_Billing_Ui["S3_Billing_Ui: Billing UI"]',
        ]
        assert "  A_Model --> B_Api" in graph

    @pytest.mark.usefixtures("stacked")
    def test_omits_pr_and_oversize_lines_when_unset(self, run: Run) -> None:
        out = run("render").stdout

        assert "PR:" not in out
        assert out.count("Oversize:") == 1


class TestShipmentLint:
    @pytest.mark.parametrize(
        ("top", "message"),
        [
            ({"delivery": "svn"}, "dag: delivery must be pr or local"),
            ({"delivery": None}, "dag: delivery must be pr or local"),
            ({"shipments": []}, "dag: shipments must be an array with at least one shipment"),
        ],
        ids=["bad-delivery", "no-delivery", "empty-shipments"],
    )
    def test_top_level_fields_are_required(
        self, write: Write, run: Run, top: dict[str, object], message: str
    ) -> None:
        write([unit("A_Unit")], **top)
        result = run("lint", check=False)

        assert result.returncode == 1
        assert message in result.stderr

    def test_a_dag_without_the_shipments_key_fails(
        self, write: Write, run: Run, dag_path: Path
    ) -> None:
        write([unit("A_Unit")])
        dag = json.loads(dag_path.read_text())
        del dag["shipments"]
        dag_path.write_text(json.dumps(dag))
        result = run("lint", check=False)

        assert result.returncode == 1
        assert "dag: shipments must be an array with at least one shipment" in result.stderr
        assert "A_Unit: unknown shipment S1_Main" in result.stderr

    @pytest.mark.parametrize("delivery", ["pr", "local"])
    def test_both_delivery_modes_pass(self, write: Write, run: Run, delivery: str) -> None:
        write([unit("A_Unit")], delivery=delivery)

        assert run("lint").returncode == 0

    @pytest.mark.parametrize(
        ("shipment", "message"),
        [
            (ship("S1"), "S1: shipment id must be a plan reference and a name"),
            (ship("S1_" + "Long" * 8), "shipment id must be a plan reference"),
            (ship("A_Unit"), "A_Unit: shipment id collides with a unit id"),
            (ship("S1_Main", title=""), "S1_Main: missing title"),
            (ship("S1_Main", repo="app"), "S1_Main: repo must be an absolute path"),
            (ship("S1_Main", standalone=""), "S1_Main: standalone must say why"),
            (ship("S1_Main", standalone="  "), "S1_Main: standalone must say why"),
            (ship("S1_Main", standalone=None), "S1_Main: standalone must say why"),
            (ship("S1_Main", oversize_reason=5), "S1_Main: oversize_reason must be a string"),
            (ship("S1_Main", parent="S9_Gone"), "S1_Main: parent S9_Gone is not a shipment"),
            (ship("S1_Main", parent=7), "S1_Main: parent must be null or a shipment id"),
            (ship("S1_Main", parent="S1_Main"), "shipment parents form a cycle through: S1_Main"),
            (ship("S1_Main", shared="go.mod"), "S1_Main: shared must be an array"),
            (
                ship("S1_Main", shared=["a", "b", "c", "d"]),
                "S1_Main: shared lists 4 paths, at most 3",
            ),
            (ship("S1_Main", shared=["src/*.py"]), 'shared entry "src/*.py" must be a literal'),
            (ship("S1_Main", shared=["src/a?.py"]), 'shared entry "src/a?.py" must be a literal'),
            (ship("S1_Main", shared=["src/[ab].py"]), "must be a literal relative path"),
            (ship("S1_Main", shared=["/etc/hosts"]), "must be a literal relative path"),
            (ship("S1_Main", shared=[""]), "must be a literal relative path"),
        ],
    )
    def test_a_bad_shipment_fails_with_the_reason(
        self, write: Write, run: Run, shipment: Unit, message: str
    ) -> None:
        write([unit("A_Unit", shipment=shipment["id"])], [shipment])
        result = run("lint", check=False)

        assert result.returncode == 1
        assert message in result.stderr

    def test_a_shipment_id_may_not_repeat(self, write: Write, run: Run) -> None:
        write([unit("A_Unit")], [ship("S1_Main"), ship("S1_Main")])

        assert "S1_Main: duplicate shipment id" in run("lint", check=False).stderr

    def test_a_missing_parent_key_means_a_root(self, write: Write, run: Run) -> None:
        root = ship("S1_Main")
        del root["parent"]
        write([unit("A_Unit")], [root])

        assert run("lint").returncode == 0

    def test_three_literal_shared_paths_pass(self, write: Write, run: Run) -> None:
        write([unit("A_Unit")], [ship("S1_Main", shared=["a.lock", "b.lock", "src/c.toml"])])

        assert run("lint").returncode == 0

    def test_a_parent_in_another_repo_fails(self, write: Write, run: Run) -> None:
        write(
            [unit("A_Unit"), unit("B_Unit", repo="/work/other", shipment="S2_Other")],
            [ship("S1_Main"), ship("S2_Other", repo="/work/other", parent="S1_Main")],
        )

        assert "S2_Other: parent S1_Main is in another repo" in run("lint", check=False).stderr

    def test_a_parent_cycle_fails(self, write: Write, run: Run) -> None:
        write(
            [unit("A_Unit"), unit("B_Unit", shipment="S2_Other")],
            [ship("S1_Main", parent="S2_Other"), ship("S2_Other", parent="S1_Main")],
        )

        assert (
            "shipment parents form a cycle through: S1_Main, S2_Other"
            in run("lint", check=False).stderr
        )

    def test_a_tree_of_stacked_shipments_passes(self, write: Write, run: Run) -> None:
        write(
            [
                unit("A_Unit"),
                unit("B_Unit", "A_Unit", shipment="S2_Mid", owns=["src/b/*"]),
                unit("C_Unit", "B_Unit", shipment="S3_Top", owns=["src/c/*"]),
            ],
            [
                ship("S1_Main"),
                ship("S2_Mid", parent="S1_Main"),
                ship("S3_Top", parent="S2_Mid"),
            ],
        )

        assert run("lint").stdout == "lint: ok (3 units)\n"

    @pytest.mark.parametrize(
        ("over", "message"),
        [
            ({"shipment": None}, "A_Unit: missing shipment"),
            ({"shipment": ""}, "A_Unit: missing shipment"),
            ({"shipment": "S9_Gone"}, "A_Unit: unknown shipment S9_Gone"),
            (
                {"repo": "/work/other"},
                "A_Unit: repo /work/other differs from the repo of shipment S1_Main",
            ),
            ({"estimate_minutes": None}, "A_Unit: estimate_minutes must be a positive number"),
            ({"estimate_minutes": 0}, "A_Unit: estimate_minutes must be a positive number"),
            ({"estimate_minutes": -5}, "A_Unit: estimate_minutes must be a positive number"),
            ({"estimate_minutes": "10"}, "A_Unit: estimate_minutes must be a positive number"),
        ],
    )
    def test_a_unit_needs_a_known_shipment_in_its_repo_and_an_estimate(
        self, write: Write, run: Run, over: Unit, message: str
    ) -> None:
        write([unit("A_Unit", **over)], [ship("S1_Main")])
        result = run("lint", check=False)

        assert result.returncode == 1
        assert message in result.stderr

    def test_a_fractional_estimate_passes(self, write: Write, run: Run) -> None:
        write([unit("A_Unit", estimate_minutes=2.5)])

        assert run("lint").returncode == 0

    def _crowd(self, count: int, **ship_over: object) -> tuple[list[Unit], list[Unit]]:
        units = [unit(f"U{i}_Part", owns=[f"src/u{i}/*"]) for i in range(count)]
        return units, [ship("S1_Main", **ship_over)]

    def test_five_change_units_need_no_reason(self, write: Write, run: Run) -> None:
        write(*self._crowd(5))

        assert run("lint").returncode == 0

    def test_six_change_units_need_an_oversize_reason(self, write: Write, run: Run) -> None:
        write(*self._crowd(6))

        assert (
            "S1_Main: 6 change units, more than 5, and no oversize_reason"
            in run("lint", check=False).stderr
        )

    @pytest.mark.parametrize("reason", ["", "   "])
    def test_a_blank_oversize_reason_does_not_count(
        self, write: Write, run: Run, reason: str
    ) -> None:
        write(*self._crowd(6, oversize_reason=reason))

        assert "no oversize_reason" in run("lint", check=False).stderr

    def test_an_oversize_reason_allows_six_change_units(self, write: Write, run: Run) -> None:
        write(*self._crowd(6, oversize_reason="one schema change touches all six"))

        assert run("lint").returncode == 0

    def test_review_and_context_units_do_not_count_toward_the_cap(
        self, write: Write, run: Run
    ) -> None:
        units, ships = self._crowd(5)
        units.append(unit("R_Review", "U0_Part", kind="review", owns=[]))
        units.append(unit("X_Context", kind="context", owns=[]))
        units.append(unit("Y_Reader", "X_Context", owns=["src/y/*"]))
        units[-1]["shipment"] = "S2_Other"
        ships.append(ship("S2_Other", parent="S1_Main"))
        write(units, ships)

        assert run("lint").returncode == 0

    def test_a_shipment_without_units_fails(self, write: Write, run: Run) -> None:
        write([unit("A_Unit")], [ship("S1_Main"), ship("S2_Empty")])

        assert "S2_Empty: shipment has no units" in run("lint", check=False).stderr


class TestShipmentDependencies:
    def stack(self, write: Write, *units: Unit) -> None:
        write(
            list(units),
            [
                ship("S1_Base"),
                ship("S2_Child", parent="S1_Base"),
                ship("S3_Sibling"),
                ship("S4_Grandchild", parent="S2_Child"),
            ],
        )

    def test_a_unit_may_depend_on_its_own_shipment_and_every_ancestor(
        self, write: Write, run: Run
    ) -> None:
        self.stack(
            write,
            unit("A_Base", shipment="S1_Base"),
            unit("B_Child", "A_Base", shipment="S2_Child", owns=["src/b/*"]),
            unit("C_Child", "B_Child", shipment="S2_Child", owns=["src/c/*"]),
            unit("D_Grand", "A_Base", "C_Child", shipment="S4_Grandchild", owns=["src/d/*"]),
            unit("E_Sibling", shipment="S3_Sibling", owns=["src/e/*"]),
        )

        assert run("lint").returncode == 0

    @pytest.mark.parametrize(
        ("dependent", "dependency"),
        [("E_Sibling", "A_Base"), ("A_Base", "B_Child"), ("B_Child", "E_Sibling")],
        ids=["sibling-on-root", "parent-on-child", "child-on-sibling-tree"],
    )
    def test_a_change_unit_in_a_non_ancestor_shipment_is_rejected(
        self, write: Write, run: Run, dependent: str, dependency: str
    ) -> None:
        units = {
            "A_Base": unit("A_Base", shipment="S1_Base"),
            "B_Child": unit("B_Child", shipment="S2_Child", owns=["src/b/*"]),
            "E_Sibling": unit("E_Sibling", shipment="S3_Sibling", owns=["src/e/*"]),
        }
        units[dependent]["depends_on"] = [dependency]
        self.stack(write, *units.values())
        result = run("lint", check=False)

        assert result.returncode == 1
        assert (
            f"{dependent}: depends on {dependency} of shipment {units[dependency]['shipment']}, "
            f"which is neither {units[dependent]['shipment']} nor one of its ancestors"
        ) in result.stderr

    def test_context_and_review_units_may_cross_shipments(self, write: Write, run: Run) -> None:
        write(
            [
                unit("A_Facts", kind="context", owns=[], shipment="S1_Base"),
                unit("B_Use", "A_Facts", shipment="S3_Sibling", owns=["src/b/*"]),
                unit("C_Look", kind="review", owns=[], shipment="S1_Base"),
                unit("D_Use", "C_Look", shipment="S3_Sibling", owns=["src/d/*"]),
                unit("E_Seen", shipment="S1_Base", owns=["src/e/*"]),
            ],
            [ship("S1_Base"), ship("S3_Sibling")],
        )

        assert run("lint").returncode == 0


class TestShipmentOverlap:
    def pair(self, write: Write, a: Unit, b: Unit, **ships: list[str]) -> None:
        write(
            [a, b],
            [
                ship("S1_Left", shared=ships.get("left", [])),
                ship("S2_Right", shared=ships.get("right", [])),
            ],
        )

    def left(self, **over: object) -> Unit:
        return unit("A_Unit", **({"shipment": "S1_Left", "owns": ["src/x.py"]} | over))

    def right(self, **over: object) -> Unit:
        return unit("B_Unit", **({"shipment": "S2_Right", "owns": ["src/x.py"]} | over))

    def test_siblings_may_not_own_one_path(self, write: Write, run: Run) -> None:
        self.pair(write, self.left(), self.right())
        result = run("lint", check=False)

        assert result.returncode == 1
        assert (
            "A_Unit, B_Unit: in sibling shipments S1_Left and S2_Right but both own "
            "src/x.py ~ src/x.py" in result.stderr
        )
        assert "can run in parallel" not in result.stderr

    def test_a_path_in_both_shared_lists_is_allowed(self, write: Write, run: Run) -> None:
        self.pair(write, self.left(), self.right(), left=["src/x.py"], right=["src/x.py"])

        assert run("lint").returncode == 0

    @pytest.mark.parametrize(
        ("left", "right"),
        [(["src/x.py"], []), ([], ["src/x.py"]), (["src/y.py"], ["src/x.py"])],
        ids=["only-left", "only-right", "different-paths"],
    )
    def test_a_path_shared_by_one_side_only_is_rejected(
        self, write: Write, run: Run, left: list[str], right: list[str]
    ) -> None:
        self.pair(write, self.left(), self.right(), left=left, right=right)

        assert "in sibling shipments" in run("lint", check=False).stderr

    def test_a_glob_overlap_is_rejected_even_when_the_literal_is_shared(
        self, write: Write, run: Run
    ) -> None:
        self.pair(
            write,
            unit("A_Unit", shipment="S1_Left", owns=["src/*"]),
            self.right(),
            left=["src/x.py"],
            right=["src/x.py"],
        )

        assert "src/* ~ src/x.py" in run("lint", check=False).stderr

    def test_a_dependency_does_not_excuse_sibling_overlap(self, write: Write, run: Run) -> None:
        self.pair(write, self.left(), self.right(depends_on=["A_Unit"]))
        result = run("lint", check=False).stderr

        assert "in sibling shipments" in result
        assert "B_Unit: depends on A_Unit of shipment S1_Left" in result

    def test_siblings_with_disjoint_paths_pass(self, write: Write, run: Run) -> None:
        self.pair(write, self.left(), self.right(owns=["src/y.py"]))

        assert run("lint").returncode == 0

    def test_review_units_do_not_count_as_owners(self, write: Write, run: Run) -> None:
        self.pair(write, self.left(), self.right(kind="review", owns=[]))

        assert run("lint").returncode == 0

    def test_units_in_one_shipment_keep_the_parallel_rule(self, write: Write, run: Run) -> None:
        write(
            [unit("A_Unit", owns=["src/x.py"]), unit("B_Unit", owns=["src/x.py"])],
            [ship("S1_Main", shared=["src/x.py"])],
        )

        assert "can run in parallel but both own" in run("lint", check=False).stderr

    def test_units_in_stacked_shipments_keep_the_parallel_rule(
        self, write: Write, run: Run
    ) -> None:
        write(
            [
                unit("A_Unit", shipment="S1_Left", owns=["src/x.py"]),
                unit("B_Unit", shipment="S2_Right", owns=["src/x.py"]),
            ],
            [ship("S1_Left"), ship("S2_Right", parent="S1_Left")],
        )
        result = run("lint", check=False).stderr

        assert "A_Unit, B_Unit: can run in parallel but both own" in result
        assert "sibling" not in result

    def test_a_dependency_orders_units_in_stacked_shipments(self, write: Write, run: Run) -> None:
        write(
            [
                unit("A_Unit", shipment="S1_Left", owns=["src/x.py"]),
                unit("B_Unit", "A_Unit", shipment="S2_Right", owns=["src/x.py"]),
            ],
            [ship("S1_Left"), ship("S2_Right", parent="S1_Left")],
        )

        assert run("lint").returncode == 0

    def test_separate_trees_in_one_repo_are_siblings(self, write: Write, run: Run) -> None:
        write(
            [
                unit("A_Unit", shipment="S1_Root", owns=["src/x.py"]),
                unit("B_Unit", shipment="S3_Leaf", owns=["src/x.py"]),
                unit("C_Unit", shipment="S2_Other", owns=["src/z.py"]),
            ],
            [ship("S1_Root"), ship("S2_Other"), ship("S3_Leaf", parent="S2_Other")],
        )

        assert (
            "A_Unit, B_Unit: in sibling shipments S1_Root and S3_Leaf"
            in run("lint", check=False).stderr
        )


class TestShipments:
    @pytest.fixture(autouse=True)
    def _tree(self, write: Write) -> None:
        write(
            [
                unit("A_Unit", shipment="S3_Child"),
                unit("B_Unit", shipment="S1_Root", owns=["src/b/*"]),
                unit("C_Unit", shipment="S2_Other", owns=["src/c/*"]),
            ],
            [ship("S3_Child", parent="S1_Root"), ship("S1_Root"), ship("S2_Other")],
        )

    @staticmethod
    def stored(dag_path: Path, sid: str) -> dict[str, object]:
        ships = json.loads(dag_path.read_text())["shipments"]
        return next(entry for entry in ships if entry["id"] == sid)

    def test_ship_list_puts_parents_before_children_then_follows_the_array(self, run: Run) -> None:
        assert run("ship-list").stdout.split() == ["S1_Root", "S3_Child", "S2_Other"]

    def test_ship_list_filters_by_status(self, run: Run) -> None:
        run("ship-mark", "S3_Child", "done")

        assert run("ship-list", "pending").stdout.split() == ["S1_Root", "S2_Other"]
        assert run("ship-list", "done").stdout.split() == ["S3_Child"]
        assert run("ship-list", "merged").stdout == ""

    def test_ship_list_rejects_an_unknown_status(self, run: Run) -> None:
        result = run("ship-list", "shipped", check=False)

        assert result.returncode == 2
        assert "unknown shipment status 'shipped'" in result.stderr

    def test_ship_mark_sets_the_status_and_runtime_fields(self, run: Run, dag_path: Path) -> None:
        run(
            "ship-mark", "S1_Root", "open",
            "branch=orchestrate/t/S1_Root", "base_branch=main", "pr_number=11",
            "pr_url=https://x.test/pull/11", "diff_lines=420", "note=ready = yes",
        )  # fmt: skip
        stored = self.stored(dag_path, "S1_Root")

        assert stored["status"] == "open"
        assert stored["branch"] == "orchestrate/t/S1_Root"
        assert stored["base_branch"] == "main"
        assert stored["pr_number"] == 11
        assert stored["diff_lines"] == 420
        assert stored["pr_url"] == "https://x.test/pull/11"
        assert stored["note"] == "ready = yes"
        assert stored["standalone"] == "works merged alone"
        assert self.stored(dag_path, "S2_Other").get("status") is None

    def test_ship_mark_keeps_earlier_fields_and_records_a_landing(
        self, run: Run, dag_path: Path
    ) -> None:
        run("ship-mark", "S2_Other", "running", "branch=b1")
        run("ship-mark", "S2_Other", "landed", "landed=abc123")
        stored = self.stored(dag_path, "S2_Other")

        assert (stored["status"], stored["branch"], stored["landed"]) == ("landed", "b1", "abc123")

    @pytest.mark.parametrize(
        "status",
        [
            "pending",
            "running",
            "done",
            "verified",
            "open",
            "landed",
            "merged",
            "skipped",
            "blocked",
        ],
    )
    def test_ship_mark_accepts_every_lifecycle_status(
        self, run: Run, dag_path: Path, status: str
    ) -> None:
        run("ship-mark", "S1_Root", status)

        assert self.stored(dag_path, "S1_Root")["status"] == status

    @pytest.mark.parametrize(
        ("args", "message"),
        [
            (("S1_Root", "failed"), "unknown shipment status 'failed'"),
            (("S9_Gone", "done"), "no shipment 'S9_Gone'"),
            (("A_Unit", "done"), "no shipment 'A_Unit'"),
            (("S1_Root", "open", "title=x"), "ship-mark cannot set 'title'"),
            (("S1_Root", "open", "status=done"), "ship-mark cannot set 'status'"),
            (("S1_Root", "open", "pr_number=abc"), "whole number for pr_number"),
            (("S1_Root", "open", "diff_lines=1.5"), "whole number for diff_lines"),
            (("S1_Root", "open", "branch"), "usage:"),
        ],
    )
    def test_ship_mark_rejects_bad_input_and_keeps_the_dag(
        self, run: Run, dag_path: Path, args: tuple[str, ...], message: str
    ) -> None:
        before = dag_path.read_text()
        result = run("ship-mark", *args, check=False)

        assert result.returncode != 0
        assert message in result.stderr
        assert dag_path.read_text() == before
        assert not list(dag_path.parent.glob("dag.json.*"))

    def test_ship_mark_leaves_units_and_the_lint_result_alone(
        self, run: Run, dag_path: Path
    ) -> None:
        units = json.loads(dag_path.read_text())["units"]
        run("ship-mark", "S1_Root", "merged", "landed=deadbeef")

        assert json.loads(dag_path.read_text())["units"] == units
        assert run("lint").returncode == 0


class TestSummary:
    def timed(self, uid: str, *deps: str, took: int, **over: object) -> Unit:
        end = int(time.time()) - 60
        return unit(uid, *deps, status="merged", started_at=end - took, ended_at=end, **over)

    def test_counts_waves_and_time_left_from_the_finished_units(
        self, write: Write, run: Run
    ) -> None:
        # B has run 10 of the 30 minutes A took; C and D wait on B and share one round.
        started = int(time.time()) - 600 + 30
        write(
            [
                self.timed("A_Unit", took=1800),
                unit("B_Unit", "A_Unit", status="running", started_at=started),
                unit("C_Unit", "B_Unit"),
                unit("D_Unit", "B_Unit", owns=["src/other/*"]),
                unit("E_Unit", "C_Unit", status="blocked"),
            ]
        )

        assert run("summary", "45", "3").stdout == (
            "Run: 1 of 5 units done, 1 running, 2 waiting, 1 blocked; 2 waves left, "
            "about 50m to go (a unit has taken 30m on average over 1) | Shipments: 1, 1 pending\n"
        )
        assert "about 1h20m to go" in run("summary", "45", "1").stdout

    def test_an_exclusive_unit_takes_a_round_alone(self, write: Write, run: Run) -> None:
        write([unit("A_Unit"), unit("O_Unit", exclusive=True), unit("B_Unit")])

        assert run("summary", "45", "3").stdout == (
            "Run: 0 of 3 units done, 0 running, 3 waiting; 1 wave left, "
            "about 20m to go (no unit has finished yet, so the estimates)"
            " | Shipments: 1, 1 pending\n"
        )

    def test_without_measurements_units_take_their_estimates(self, write: Write, run: Run) -> None:
        # Wave 1 is one 30m unit, wave 2 two units sharing a round: the slower one sets it.
        write(
            [
                unit("A_Unit", estimate_minutes=30),
                unit("B_Unit", "A_Unit", estimate_minutes=20),
                unit("C_Unit", "A_Unit", estimate_minutes=40),
            ]
        )

        assert (
            "about 1h10m to go (no unit has finished yet, so the estimates)"
            in run("summary", "45", "3").stdout
        )

    def test_a_unit_without_an_estimate_takes_the_deadline(self, write: Write, run: Run) -> None:
        write(
            [unit("A_Unit", estimate_minutes=30), unit("B_Unit", "A_Unit", estimate_minutes=None)]
        )

        assert (
            "about 1h15m to go (no unit has finished yet, so the estimates, "
            "45m for a unit without one)" in run("summary", "45", "3").stdout
        )

    def test_measured_durations_win_over_estimates(self, write: Write, run: Run) -> None:
        write(
            [
                self.timed("A_Unit", took=600),
                unit("B_Unit", "A_Unit", estimate_minutes=90),
            ]
        )

        assert (
            "about 10m to go (a unit has taken 10m on average over 1)"
            in run("summary", "45", "3").stdout
        )

    def test_counts_shipments_by_status(self, write: Write, run: Run) -> None:
        write(
            [
                unit("A_Unit"),
                unit("B_Unit", shipment="S2_Other"),
                unit("C_Unit", shipment="S3_More"),
            ]
        )
        run("ship-mark", "S2_Other", "open")
        run("ship-mark", "S3_More", "open")

        assert run("summary", "45", "3").stdout.endswith(" | Shipments: 3, 2 open, 1 pending\n")

    def test_a_finished_run_has_nothing_left(self, write: Write, run: Run) -> None:
        write([self.timed("A_Unit", took=600), unit("B_Unit", "A_Unit", status="skipped")])

        assert run("summary", "45", "3").stdout == (
            "Run: 1 of 2 units done, 0 running, 0 waiting, 1 skipped; nothing left to run"
            " | Shipments: 1, 1 pending\n"
        )

    def test_rejects_counts_that_are_not_whole_numbers(self, write: Write, run: Run) -> None:
        write([unit("A_Unit")])
        result = run("summary", "45m", "3", check=False)

        assert result.returncode == 2
        assert "whole numbers" in result.stderr


class TestT3Backend:
    @pytest.mark.parametrize(
        "over",
        [
            {"backend": "t3"},
            {"backend": "t3:codex/gpt-6.2-sol"},
            {"backend": "t3:claudeAgent/claude-opus-5-5"},
            {"backend": "t3", "env": "env-laptop"},
            {"env": "env-laptop"},
        ],
    )
    def test_t3_backends_and_an_environment_pass(self, write: Write, run: Run, over: Unit) -> None:
        write([unit("A_Unit", **over)])

        assert run("lint").stdout == "lint: ok (1 units)\n"

    @pytest.mark.parametrize(
        ("over", "message"),
        [
            ({"backend": "t3:codex"}, "A_Unit: unknown backend t3:codex"),
            ({"backend": "t3:/gpt"}, "A_Unit: unknown backend t3:/gpt"),
            ({"backend": "t3:codex/"}, "A_Unit: unknown backend t3:codex/"),
            ({"backend": "t3:a b/c"}, "A_Unit: unknown backend t3:a b/c"),
            ({"backend": "codex", "env": "e1"}, "A_Unit: env needs backend auto, t3 or t3:"),
            ({"backend": "session", "env": "e1"}, "A_Unit: env needs backend auto, t3 or t3:"),
            ({"env": ""}, "A_Unit: env must be a non-empty string"),
            ({"env": 5}, "A_Unit: env must be a non-empty string"),
            ({"env": "e1", "kind": "review", "owns": []}, "A_Unit: env needs a change unit"),
        ],
    )
    def test_bad_t3_fields_fail_with_the_reason(
        self, write: Write, run: Run, over: Unit, message: str
    ) -> None:
        write([unit("A_Unit", **over)])
        result = run("lint", check=False)

        assert result.returncode == 1
        assert message in result.stderr

    @pytest.mark.parametrize("over", [{"backend": "t3"}, {"backend": "t3:codex/m"}, {"env": "e1"}])
    def test_a_t3_child_runs_in_the_project_repo_only(
        self, write: Write, run: Run, over: Unit
    ) -> None:
        write([unit("A_Unit", repo="/other", **over)])
        result = run("lint", check=False)

        assert result.returncode == 1
        assert "A_Unit: a T3 child can only work in the project repo" in result.stderr

    @pytest.fixture
    def peers(self, tmp_path: Path) -> Path:
        registry = tmp_path / "peers.json"
        role = {"kinds": "any", "repos": "any", "paths": "any", "skills": "any"}
        registry.write_text(
            json.dumps({"peers": [{"name": "any", "status": "attached", "role": role}]})
        )
        return registry

    @pytest.mark.parametrize("over", [{"backend": "t3"}, {"backend": "t3:codex/m"}, {"env": "e1"}])
    def test_no_peer_fits_a_unit_that_names_t3_or_an_environment(
        self, write: Write, run: Run, peers: Path, over: Unit
    ) -> None:
        write([unit("A_Unit", **over)])

        assert run("fits", "A_Unit", str(peers)).stdout == ""

    def test_mark_records_the_t3_task_and_thread(
        self, write: Write, run: Run, dag_path: Path
    ) -> None:
        write([unit("A_Unit", env="e1")])
        run("mark", "A_Unit", "running", "backend_used=t3", "task_id=tsk-1", "thread_id=thr-1")
        stored = json.loads(dag_path.read_text())["units"][0]

        assert (stored["backend_used"], stored["task_id"], stored["thread_id"], stored["env"]) == (
            "t3",
            "tsk-1",
            "thr-1",
            "e1",
        )

    def test_render_lists_the_units_that_push_to_the_remote(self, write: Write, run: Run) -> None:
        write([unit("A_Unit", env="env-laptop"), unit("B_Unit")])
        out = run("render").stdout

        assert "Linked machines exchange branches through the remote:" in out
        assert (
            "- A_Unit on env-laptop: fetches orch-base/<task>/A_Unit, pushes orch/<task>/A_Unit"
            in out
        )
        assert "B_Unit on" not in out

    def test_render_stays_silent_without_linked_machines(self, write: Write, run: Run) -> None:
        write([unit("A_Unit")])

        assert "Linked machines" not in run("render").stdout
