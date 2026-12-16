import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "plugins" / "mz-orchestrate" / "scripts" / "codex.sh"
BASH = shutil.which("bash") or "/bin/bash"

# Answers `plugin list` from env; for `exec`, logs its arguments, copies the brief, writes
# FAKE_FILES (space-separated paths) into the worktree and FAKE_LAST to the -o file.
FAKE_CODEX = """#!/usr/bin/env bash
if [ "$1 $2" = "plugin list" ]; then printf '%s\\n' "${FAKE_PLUGINS:-}"; exit 0; fi
printf '%s\\n' "$@" > "$FAKE_LOG.args"
dir= last=
while [ $# -gt 0 ]; do
  case $1 in -C) dir=$2; shift ;; -o) last=$2; shift ;; esac
  shift
done
cp "$dir/.mz/orchestrate/unit.md" "$FAKE_LOG.brief"
cd "$dir"
for f in ${FAKE_FILES:-}; do mkdir -p "$(dirname "$f")"; echo changed > "$f"; done
printf '%s' "${FAKE_LAST:-}" > "$last"
exit "${FAKE_EXIT:-0}"
"""
INSTALLED = "mz-dev-pipe@mozg-pipelines       installed, enabled  0.59.0   /x/mz-dev-pipe"
DONE = "Added calc/mul.py.\nSTATUS: DONE"

type Run = Callable[..., subprocess.CompletedProcess[str]]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "app"
    (path / "calc").mkdir(parents=True)
    (path / "calc" / "ops.py").write_text("def add(a, b):\n    return a + b\n")
    git(path.parent, "init", "-q", str(path))
    git(path, "config", "user.name", "t")
    git(path, "config", "user.email", "t@example.invalid")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "base")
    return path


@pytest.fixture
def envelope(tmp_path: Path, repo: Path) -> Callable[..., Path]:
    def _envelope(
        kind: str = "change", skill: str = "mz-dev-pipe:build", verify: str = "true"
    ) -> Path:
        path = tmp_path / "unit.envelope"
        path.write_text(
            "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
            f"task: t1\nunit: WU-1\ntitle: mul module\nkind: {kind}\nskill: {skill}\n"
            f"repo: {repo}\nbase-commit: {git(repo, 'rev-parse', 'HEAD')}\n"
            f"branch: orch/t1/WU-1\nowns: calc/mul.py, tests/test_mul.py\nverify: {verify}\n"
            "deadline: 2026-11-23T12:00:00Z\n--- spec ---\nAdd mul(a, b).\nEND ORCH-UNIT\n"
        )
        return path

    return _envelope


@pytest.fixture
def run(tmp_path: Path, repo: Path) -> Run:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "codex"
    fake.write_text(FAKE_CODEX)
    fake.chmod(0o755)

    def _run(
        envelope: Path, code: int = 0, env: dict[str, str] | None = None, name: str = "orch-t1-WU-1"
    ) -> subprocess.CompletedProcess[str]:
        full_env = os.environ | {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_LOG": str(tmp_path / "codex"),
            "FAKE_PLUGINS": INSTALLED,
            "FAKE_LAST": DONE,
            "FAKE_FILES": "calc/mul.py",
        }
        result = subprocess.run(
            [BASH, str(SCRIPT), str(repo), name, str(envelope), str(tmp_path / "out")],
            env=full_env | (env or {}),
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == code, result.stderr
        return result

    return _run


def fields(stdout: str) -> dict[str, str]:
    head = stdout.split("--- notes ---")[0]
    return dict(line.split(": ", 1) for line in head.splitlines()[1:] if ": " in line)


def notes(stdout: str) -> str:
    return stdout.split("--- notes ---\n")[1].split("\n--- report ---")[0]


@pytest.fixture
def approved_envelope(
    envelope: Callable[..., Path],
    repo: Path,
    tmp_path: Path,
) -> Callable[..., Path]:
    def _approved_envelope(
        *, invalid: str | None = None, skill: str = "mz-dev-pipe:build", verify: str = "true"
    ) -> Path:
        source_plan = tmp_path / "plan.md"
        tooling = tmp_path / "tooling.md"
        source_plan.write_text("Approved mul implementation.\n")
        tooling.write_text("test_command: pytest\nlint_command: pre-commit\n")
        selected = {
            "id": "WU-1",
            "title": "mul module",
            "kind": "change",
            "repo": str(repo),
            "skill": skill,
            "spec": "Add mul(a, b).",
            "owns": ["calc/mul.py", "tests/test_mul.py"],
            "verify": verify,
            "depends_on": [],
            "base_commit": git(repo, "rev-parse", "HEAD"),
            "status": "running",
            "shipment": "S1_Mul",
            "estimate_minutes": 10,
        }
        shipment: dict[str, object] = {
            "id": "S1_Mul",
            "title": "mul",
            "repo": str(repo),
            "parent": None,
            "shared": [],
            "standalone": "mul works merged alone",
        }
        dag = tmp_path / "dag.json"
        dag.write_text(
            json.dumps(
                {
                    "task": "t1",
                    "project": str(repo),
                    "delivery": "pr",
                    "shipments": [shipment],
                    "units": [selected],
                }
            )
        )
        data: dict[str, object] = {
            "schema_version": 1,
            "procedure_version": "v1",
            "approved": True,
            "task": "t1",
            "unit_id": "WU-1",
            "units": [selected.copy()],
            "source_plan": str(source_plan),
            "tooling": str(tooling),
            "reading_list": [str(repo / "calc/ops.py")],
            "test_strategy": "Run pytest for multiply including zero and negative operands",
            "helper_path": str(SCRIPT.parent / "execution.py"),
            "dag_path": str(dag),
        }
        if invalid == "schema":
            data["schema_version"] = 999
        elif invalid == "identity":
            data["unit_id"] = "another-unit"
        elif invalid == "approval":
            data["approved"] = False
        contract = tmp_path / "contract.json"
        contract.write_text(json.dumps(data))
        message = envelope(skill=skill, verify=verify)
        message.write_text(
            message.read_text().replace(
                "deadline:",
                f"execution-profile: approved-unit-v1\nexecution-contract: {contract}\ndeadline:",
                1,
            )
        )
        return message

    return _approved_envelope


class TestDispatch:
    def test_approved_profile_identity_reaches_actual_codex_brief(
        self, run: Run, approved_envelope: Callable[..., Path], tmp_path: Path
    ) -> None:
        contract = tmp_path / "contract.json"
        run(approved_envelope())
        brief = (tmp_path / "codex.brief").read_text()
        assert "execution-profile: approved-unit-v1" in brief
        assert f"execution-contract: {contract}" in brief

    @pytest.mark.parametrize("skill", ["mz-dev-pipe:debug", "mz-dev-pipe:polish"])
    def test_debug_and_polish_units_accept_the_approved_profile(
        self, run: Run, approved_envelope: Callable[..., Path], tmp_path: Path, skill: str
    ) -> None:
        run(approved_envelope(skill=skill))
        assert "execution-profile: approved-unit-v1" in (tmp_path / "codex.brief").read_text()

    def test_other_skills_stay_refused_for_the_approved_profile(
        self,
        run: Run,
        approved_envelope: Callable[..., Path],
        repo: Path,
        tmp_path: Path,
    ) -> None:
        result = run(approved_envelope(skill="mz-dev-pipe:optimize"))
        assert fields(result.stdout)["status"] == "REFUSED"
        assert not (tmp_path / "codex.args").exists()

    def test_contract_for_another_skill_is_refused(
        self, run: Run, approved_envelope: Callable[..., Path], tmp_path: Path
    ) -> None:
        message = approved_envelope(skill="mz-dev-pipe:debug")
        message.write_text(
            message.read_text().replace("skill: mz-dev-pipe:debug", "skill: mz-dev-pipe:polish")
        )
        assert fields(run(message).stdout)["status"] == "REFUSED"

    @pytest.mark.parametrize(
        ("skill", "first_phase"),
        [("mz-dev-pipe:debug", "test_author"), ("mz-dev-pipe:polish", "red")],
    )
    def test_each_skill_is_checked_against_its_own_phase_list(
        self,
        run: Run,
        approved_envelope: Callable[..., Path],
        skill: str,
        first_phase: str,
    ) -> None:
        result = run(approved_envelope(skill=skill))
        assert fields(result.stdout)["status"] == "BLOCKED"
        assert f"missing or stale {first_phase} evidence" in notes(result.stdout)

    @pytest.mark.parametrize("invalid", ["schema", "identity", "approval"])
    def test_invalid_selected_profile_is_refused_before_worktree_or_codex(
        self,
        run: Run,
        approved_envelope: Callable[..., Path],
        repo: Path,
        tmp_path: Path,
        invalid: str,
    ) -> None:
        result = run(approved_envelope(invalid=invalid))
        assert fields(result.stdout)["status"] == "REFUSED"
        assert not (repo / ".claude/worktrees/orch-t1-WU-1").exists()
        assert not (tmp_path / "codex.args").exists()

    def test_runs_the_skill_in_a_sandboxed_worktree_on_the_unit_branch(
        self, run: Run, envelope: Callable[..., Path], repo: Path, tmp_path: Path
    ) -> None:
        run(envelope())
        worktree = repo / ".claude" / "worktrees" / "orch-t1-WU-1"
        args = (tmp_path / "codex.args").read_text().splitlines()
        assert args[:7] == ["exec", "-C", str(worktree), "-s", "workspace-write", "--json", "-o"]
        assert "--ephemeral" not in args
        assert (
            "Use the mz-dev-pipe:build skill with the argument unit:.mz/orchestrate/unit.md"
            in args[-1]
        )
        assert git(worktree, "branch", "--show-current") == "orch/t1/WU-1"
        brief = (tmp_path / "codex.brief").read_text()
        assert "- owns: calc/mul.py, tests/test_mul.py" in brief
        assert brief.rstrip().endswith("## Spec\n\nAdd mul(a, b).")

    def test_a_direct_unit_gets_the_work_itself_without_a_plugin_check(
        self, run: Run, envelope: Callable[..., Path], tmp_path: Path
    ) -> None:
        out = run(envelope(skill="direct"), env={"FAKE_PLUGINS": ""})
        assert fields(out.stdout)["status"] == "DONE"
        assert (
            (tmp_path / "codex.args").read_text().splitlines()[-1].startswith("Carry out the unit")
        )

    def test_passes_extra_arguments_through(
        self, run: Run, envelope: Callable[..., Path], tmp_path: Path
    ) -> None:
        run(envelope(), env={"MZ_ORCHESTRATE_CODEX_ARGS": "-m gpt-test"})
        assert "-m\ngpt-test\n" in (tmp_path / "codex.args").read_text()


class TestChangeResult:
    def test_commits_only_owned_paths_and_reports_the_commit(
        self, run: Run, envelope: Callable[..., Path], repo: Path
    ) -> None:
        out = run(envelope(), env={"FAKE_FILES": "calc/mul.py stray.txt"})
        result = fields(out.stdout)
        worktree = repo / ".claude" / "worktrees" / "orch-t1-WU-1"
        assert result["status"] == "DONE"
        assert result["verify"] == "pass"
        assert result["files"] == "calc/mul.py"
        assert result["head-commit"] == git(worktree, "rev-parse", "HEAD")
        assert git(worktree, "log", "-1", "--format=%s") == "orch WU-1: mul module"
        assert git(worktree, "status", "--porcelain", "--untracked-files=all", "--", "stray.txt")

    def test_commits_a_fix_to_a_tracked_file_outside_owns(
        self, run: Run, envelope: Callable[..., Path], repo: Path
    ) -> None:
        out = run(envelope(), env={"FAKE_FILES": "calc/mul.py calc/ops.py"})
        assert fields(out.stdout)["files"] == "calc/mul.py,calc/ops.py"

    def test_hands_back_the_skill_decisions(self, run: Run, envelope: Callable[..., Path]) -> None:
        out = run(
            envelope(), env={"FAKE_FILES": "calc/mul.py .mz/task/2026_01_01_build_mul/decisions.md"}
        )
        assert out.stdout.split("--- decisions ---\n")[1] == "changed\nEND ORCH-RESULT\n"

    def test_no_decisions_file_sends_none(self, run: Run, envelope: Callable[..., Path]) -> None:
        out = run(envelope(), env={"FAKE_FILES": "calc/mul.py"})
        assert out.stdout.split("--- decisions ---\n")[1] == "none\nEND ORCH-RESULT\n"

    def test_a_failing_verify_is_reported_not_hidden(
        self, run: Run, envelope: Callable[..., Path]
    ) -> None:
        assert fields(run(envelope(verify="exit 1")).stdout)["verify"] == "fail"

    def test_no_changes_downgrades_done(self, run: Run, envelope: Callable[..., Path]) -> None:
        out = run(envelope(), env={"FAKE_FILES": ""})
        assert fields(out.stdout)["status"] == "DONE_WITH_CONCERNS"
        assert notes(out.stdout).startswith("no changes")

    @pytest.mark.parametrize(
        "env",
        [{"FAKE_LAST": "I gave up."}, {"FAKE_EXIT": "1", "FAKE_LAST": ""}],
        ids=["no-status-line", "codex-failed"],
    )
    def test_a_run_without_a_status_line_fails(
        self, run: Run, envelope: Callable[..., Path], env: dict[str, str]
    ) -> None:
        out = run(envelope(), env=env)
        assert fields(out.stdout)["status"] == "FAILED"
        assert "without a STATUS line" in notes(out.stdout)


class TestReviewResult:
    def test_returns_the_findings_without_committing(
        self, run: Run, envelope: Callable[..., Path], repo: Path
    ) -> None:
        last = "Critical: calc/ops.py:2 add ignores overflow.\nSTATUS: DONE_WITH_CONCERNS"
        out = run(
            envelope(kind="review", skill="mz-dev-git:review-branch"),
            env={
                "FAKE_LAST": last,
                "FAKE_FILES": "",
                "FAKE_PLUGINS": "mz-dev-git@m  installed, enabled  1 /x",
            },
        )
        result = fields(out.stdout)
        assert (result["status"], result["verify"], result["head-commit"]) == (
            "DONE_WITH_CONCERNS",
            "not-run",
            "none",
        )
        assert notes(out.stdout) == "Critical: calc/ops.py:2 add ignores overflow."


class TestContextResult:
    @pytest.mark.parametrize("named", [".mz/research/r.md", "`{wt}/.mz/research/r.md`"])
    def test_hands_back_the_named_report_in_full(
        self, run: Run, envelope: Callable[..., Path], repo: Path, named: str
    ) -> None:
        wt = repo / ".claude" / "worktrees" / "orch-t1-WU-1"
        last = f"Retry-After applies.\n## Report\n{named.format(wt=wt)}\nSTATUS: DONE"
        out = run(
            envelope(kind="context", skill="mz-research-pipe:deep-research"),
            env={
                "FAKE_LAST": last,
                "FAKE_FILES": ".mz/research/r.md",
                "FAKE_PLUGINS": "mz-research-pipe@m  installed, enabled  1 /x",
            },
        )
        result = fields(out.stdout)
        assert (result["status"], result["report"]) == ("DONE", f"{wt}/.mz/research/r.md")
        assert out.stdout.split("--- report ---\n")[1].startswith(
            "changed\n--- decisions ---\nnone\nEND ORCH-RESULT"
        )

    def test_a_missing_report_file_sends_none(
        self, run: Run, envelope: Callable[..., Path]
    ) -> None:
        out = run(
            envelope(kind="context", skill="mz-research-pipe:explain"),
            env={
                "FAKE_LAST": "## Report\n.mz/nowhere.md\nSTATUS: DONE",
                "FAKE_FILES": "",
                "FAKE_PLUGINS": "mz-research-pipe@m  installed, enabled  1 /x",
            },
        )
        assert fields(out.stdout)["report"] == "none"


class TestRefusal:
    def test_a_skill_missing_from_codex_is_refused_before_any_worktree(
        self, run: Run, envelope: Callable[..., Path], repo: Path, tmp_path: Path
    ) -> None:
        out = run(envelope(), env={"FAKE_PLUGINS": "mz-dev-pipe@m  not installed  /x"})
        result = fields(out.stdout)
        assert (result["status"], result["worktree"]) == ("REFUSED", "none")
        assert "skill not installed" in notes(out.stdout)
        assert not (tmp_path / "codex.args").exists()
        assert not (repo / ".claude").exists()

    def test_refuses_an_unsafe_worktree_name(self, run: Run, envelope: Callable[..., Path]) -> None:
        assert "worktree name" in run(envelope(), code=1, name="../x").stderr

    def test_fails_loudly_without_the_codex_cli(
        self, envelope: Callable[..., Path], repo: Path, tmp_path: Path
    ) -> None:
        git_dir = Path(shutil.which("git") or "/usr/bin/git").parent
        path = os.pathsep.join([str(git_dir), "/usr/bin", "/bin"])
        if shutil.which("codex", path=path):
            pytest.skip("a codex CLI is installed system-wide")
        result = subprocess.run(
            [BASH, str(SCRIPT), str(repo), "n", str(envelope()), str(tmp_path / "out")],
            env=os.environ | {"PATH": path},
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1
        assert "codex CLI is not on PATH" in result.stderr


def script(*args: object, code: int = 0) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [BASH, str(SCRIPT), *map(str, args)], capture_output=True, text=True, check=False
    )
    assert result.returncode == code, result.stderr
    return result


class TestBriefForAT3Child:
    def test_tells_the_child_to_branch_from_the_base_and_write_the_brief(
        self, envelope: Callable[..., Path], repo: Path
    ) -> None:
        text = script("brief", envelope()).stdout
        base = git(repo, "rev-parse", "HEAD")

        assert f"git checkout -B orch/t1/WU-1 {base}" in text
        assert "BEGIN unit.md\n# Unit WU-1: mul module\n" in text
        assert "- owns: calc/mul.py, tests/test_mul.py\n" in text
        assert "Add mul(a, b).\nEND unit.md" in text
        assert (
            "Use the mz-dev-pipe:build skill with the argument unit:.mz/orchestrate/unit.md" in text
        )
        assert "worktree: followed by the output of pwd" in text

    def test_a_direct_unit_is_carried_out_without_a_skill(
        self, envelope: Callable[..., Path]
    ) -> None:
        text = script("brief", envelope(skill="direct")).stdout

        assert "Carry out the unit in .mz/orchestrate/unit.md yourself" in text
        assert "Use the direct skill" not in text

    def test_needs_an_envelope_with_a_base(self, tmp_path: Path) -> None:
        bad = tmp_path / "bad.envelope"
        bad.write_text("ORCH-UNIT v1\ntask: t1\nrepo: /nowhere\nEND ORCH-UNIT\n")

        assert "is not a git repository" in script("brief", bad, code=1).stderr


class TestFinishForAT3Child:
    @pytest.fixture
    def child(self, tmp_path: Path, repo: Path) -> Path:
        """The checkout T3 prepared for a Codex child, after the child did the brief's steps."""
        path = tmp_path / ".t3" / "worktrees" / "app" / "t3-9d1e"
        git(repo, "worktree", "add", "-q", "-b", "t3/9d1e", str(path))
        git(path, "checkout", "-q", "-B", "orch/t1/WU-1", git(repo, "rev-parse", "HEAD"))
        (path / "calc" / "mul.py").write_text("def mul(a, b):\n    return a * b\n")
        (path / "stray.txt").write_text("x\n")
        return path

    def finish(
        self,
        tmp_path: Path,
        envelope: Callable[..., Path],
        child: Path,
        last: str = DONE,
        **kw: str,
    ) -> subprocess.CompletedProcess[str]:
        message = tmp_path / "last-message.txt"
        message.write_text(last)
        return script("finish", child, envelope(**kw), tmp_path / "out", message)

    def test_verifies_commits_the_owned_paths_and_reports_the_child_worktree(
        self, tmp_path: Path, envelope: Callable[..., Path], child: Path
    ) -> None:
        out = self.finish(tmp_path, envelope, child)
        result = fields(out.stdout)

        assert (result["status"], result["verify"]) == ("DONE", "pass")
        assert result["worktree"] == str(child)
        assert result["files"] == "calc/mul.py"
        assert result["head-commit"] == git(child, "rev-parse", "HEAD")
        assert git(child, "log", "-1", "--format=%s") == "orch WU-1: mul module"
        assert git(child, "status", "--porcelain", "--untracked-files=all", "--", "stray.txt")

    def test_a_failing_verify_is_reported(
        self, tmp_path: Path, envelope: Callable[..., Path], child: Path
    ) -> None:
        out = self.finish(tmp_path, envelope, child, verify="exit 1")

        assert fields(out.stdout)["verify"] == "fail"

    @pytest.fixture
    def finish_approved(
        self,
        tmp_path: Path,
        approved_envelope: Callable[..., Path],
        child: Path,
    ) -> Run:
        common = Path(git(child, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        (common / "info/exclude").write_text(".mz/\n")
        work = child / ".mz/orchestrate"
        work.mkdir(parents=True)
        (work / "unit.md").write_text("Approved multiply unit.\n")
        checks = work / "checks.md"
        checks.write_text("Local checks passed.\n")
        request = work / "phase.json"
        final = tmp_path / "last-message.txt"
        final.write_text(DONE)

        def run(
            skill: str = "build",
            local_receipt: str = "valid",
            verify: str = "touch .mz/wrapper-verified",
        ) -> subprocess.CompletedProcess[str]:
            message = approved_envelope(skill=f"mz-dev-pipe:{skill}", verify=verify)
            phases = ["test_author", "test_review"] if skill != "polish" else []
            phases.extend(["red", "implementation"])
            if local_receipt != "absent":
                phases.append("local_verification")
            for phase in phases:
                artifact = checks if phase == "local_verification" else work / "unit.md"
                request.write_text(
                    json.dumps(
                        {
                            "unit": "WU-1",
                            "phase": phase,
                            "worktree": str(child),
                            "inputs": [str(child / "calc/mul.py")],
                            "artifacts": [str(artifact)],
                            "status": "complete",
                            "procedure_version": "v1",
                            "dependency_identity": {},
                        }
                    )
                )
                subprocess.run(
                    [
                        sys.executable,
                        str(SCRIPT.with_name("execution.py")),
                        "--dag",
                        str(tmp_path / "dag.json"),
                        "--state",
                        str(work / "execution.json"),
                        "phase-save",
                        "--request",
                        str(request),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=15,
                )
            if local_receipt == "stale":
                checks.write_text("Changed after local checks.\n")
            return script("finish", child, message, tmp_path / "out", final)

        return run

    @pytest.mark.parametrize(
        ("skill", "local_receipt"),
        [("build", "absent"), ("debug", "absent"), ("polish", "absent"), ("build", "stale")],
    )
    def test_finish_requires_current_local_checks_before_verifying_or_committing(
        self, finish_approved: Run, child: Path, skill: str, local_receipt: str
    ) -> None:
        out = finish_approved(skill=skill, local_receipt=local_receipt)
        result = fields(out.stdout)

        assert (result["status"], result["verify"], result["head-commit"]) == (
            "BLOCKED",
            "not-run",
            "none",
        )
        assert "missing or stale local_verification evidence" in notes(out.stdout)
        assert not (child / ".mz/wrapper-verified").exists()
        assert git(child, "log", "-1", "--format=%s") == "base"

    def test_finish_verifies_and_commits_with_current_local_checks(
        self, finish_approved: Run, child: Path
    ) -> None:
        result = fields(finish_approved().stdout)
        assert (result["status"], result["verify"]) == ("DONE", "pass")
        assert (child / ".mz/wrapper-verified").exists()
        assert git(child, "log", "-1", "--format=%s") == "orch WU-1: mul module"

    def test_finish_blocks_commit_if_verify_invalidates_local_checks(
        self, finish_approved: Run, child: Path
    ) -> None:
        out = finish_approved(verify="echo changed > calc/mul.py")
        result = fields(out.stdout)

        assert (child / "calc/mul.py").read_text() == "changed\n"
        assert (result["status"], result["verify"], result["head-commit"]) == (
            "BLOCKED",
            "fail",
            "none",
        )
        assert "local_verification evidence became stale during verify" in notes(out.stdout)
        assert git(child, "log", "-1", "--format=%s") == "base"

    def test_a_message_without_a_status_line_fails(
        self, tmp_path: Path, envelope: Callable[..., Path], child: Path
    ) -> None:
        out = self.finish(tmp_path, envelope, child, last="I gave up.")

        assert fields(out.stdout)["status"] == "FAILED"
        assert "without a STATUS line" in notes(out.stdout)

    def test_a_blocked_child_commits_nothing(
        self, tmp_path: Path, envelope: Callable[..., Path], child: Path
    ) -> None:
        out = self.finish(tmp_path, envelope, child, last="Which API?\nSTATUS: BLOCKED")
        result = fields(out.stdout)

        assert (result["status"], result["head-commit"]) == ("BLOCKED", "none")
        assert git(child, "log", "-1", "--format=%s") == "base"

    def test_a_worktree_on_another_branch_is_refused(
        self, tmp_path: Path, envelope: Callable[..., Path], child: Path
    ) -> None:
        git(child, "checkout", "-q", "-b", "elsewhere")
        out = self.finish(tmp_path, envelope, child)

        assert fields(out.stdout)["status"] == "FAILED"
        assert "is not on branch orch/t1/WU-1" in notes(out.stdout)

    def test_a_branch_that_lost_the_base_is_refused(
        self, tmp_path: Path, envelope: Callable[..., Path], child: Path, repo: Path
    ) -> None:
        env = envelope()
        orphan = git(child, "commit-tree", "HEAD^{tree}", "-m", "unrelated")
        git(child, "checkout", "-q", "-B", "orch/t1/WU-1", orphan)
        message = tmp_path / "last-message.txt"
        message.write_text(DONE)
        out = script("finish", child, env, tmp_path / "out", message)

        assert "does not contain base-commit" in notes(out.stdout)


def test_json_verify_header_executes_later_lines(run: Run, envelope: Callable[..., Path]) -> None:
    message = envelope(skill="direct", verify="set -e")
    command = "set -e\nprintf 'later line\\n'\nfalse\n"
    message.write_text(
        message.read_text().replace("verify: set -e", f"verify-json: {json.dumps(command)}")
    )
    result = run(message)
    assert fields(result.stdout)["verify"] == "fail"
