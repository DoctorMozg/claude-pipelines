import os
import shlex
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2] / "plugins" / "mz-orchestrate" / "scripts" / "integrate.sh"
)
BASH = shutil.which("bash") or "/bin/bash"
ENV = os.environ | {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
}

INTEGRATION = "orchestrate/t/S1_Core"

type Run = Callable[..., subprocess.CompletedProcess[str]]


def git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *args], cwd=cwd, env=ENV, capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


def fields(stdout: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in stdout.splitlines())


@pytest.fixture
def run() -> Run:
    def _run(
        *args: str | Path, code: int = 0, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [BASH, str(SCRIPT), *map(str, args)], env=ENV, cwd=cwd, capture_output=True, text=True
        )
        assert result.returncode == code, result.stderr
        return result

    return _run


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "app"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / "shared.txt").write_text("one\ntwo\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "base")
    return path


@pytest.fixture
def integration(repo: Path, tmp_path: Path, run: Run) -> Path:
    worktree = tmp_path / "integration"
    run("init", repo, "t", "S1_Core", "main", worktree)
    return worktree


@pytest.fixture
def session_worktree(repo: Path) -> Path:
    """The worktree a `claude --bg` session isolates into, locked the way Claude Code locks it."""
    path = repo / ".claude" / "worktrees" / "s"
    git(repo, "worktree", "add", "-q", "-b", "worktree-s", str(path))
    git(repo, "worktree", "lock", "--reason", "claude session s (pid 1 start 2)", str(path))
    return path


def unit_branch(repo: Path, tmp_path: Path, name: str, files: dict[str, str]) -> Path:
    """Commits files on orch/t/<name> in its own worktree, branched from the integration tip."""
    worktree = tmp_path / f"unit-{name}"
    git(
        repo,
        "worktree",
        "add",
        "-q",
        "-b",
        f"orch/t/{name}",
        str(worktree),
        INTEGRATION,
    )
    for rel, text in files.items():
        (worktree / rel).parent.mkdir(parents=True, exist_ok=True)
        (worktree / rel).write_text(text)
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "-m", f"orch {name}")
    return worktree


class TestInit:
    def test_creates_the_integration_worktree_from_head(
        self, repo: Path, tmp_path: Path, run: Run
    ) -> None:
        out = fields(run("init", repo, "t", "S1_Core", "main", tmp_path / "integration").stdout)

        assert out["start_branch"] == "main"
        assert out["start_checkout"] == str(repo)
        assert out["integration_branch"] == INTEGRATION
        assert out["tip"] == git(repo, "rev-parse", "HEAD")
        assert out["dirty"] == "no"
        assert git(tmp_path / "integration", "branch", "--show-current") == INTEGRATION

    def test_running_again_reuses_it(self, repo: Path, integration: Path, run: Run) -> None:
        out = fields(run("init", repo, "t", "S1_Core", "main", integration).stdout)

        assert out["worktree"] == str(integration)

    def test_reports_uncommitted_edits_it_leaves_behind(
        self, repo: Path, tmp_path: Path, run: Run
    ) -> None:
        (repo / "shared.txt").write_text("edited\n")
        out = fields(run("init", repo, "t", "S1_Core", "main", tmp_path / "integration").stdout)

        assert out["dirty"] == "yes"
        assert (tmp_path / "integration" / "shared.txt").read_text() == "one\ntwo\n"

    def test_a_claude_session_worktree_starts_from_the_checkout_it_left(
        self, repo: Path, session_worktree: Path, tmp_path: Path, run: Run
    ) -> None:
        (repo / "later.txt").write_text("later\n")
        git(repo, "add", "later.txt")
        git(repo, "commit", "-q", "-m", "later")
        out = fields(
            run("init", session_worktree, "t", "S1_Core", "main", tmp_path / "integration").stdout
        )

        assert out["start_branch"] == "main"
        assert out["start_checkout"] == str(repo)
        assert out["tip"] == git(repo, "rev-parse", "main")
        assert out["dirty"] == "unknown"

    def test_a_worktree_without_a_session_lock_keeps_its_own_branch(
        self, repo: Path, tmp_path: Path, run: Run
    ) -> None:
        own = repo / ".claude" / "worktrees" / "mine"
        git(repo, "worktree", "add", "-q", "-b", "feature", str(own))
        out = fields(run("init", own, "t", "S1_Core", "main", tmp_path / "integration").stdout)

        assert out["start_branch"] == "feature"
        assert out["start_checkout"] == str(own)


class TestMerge:
    def test_a_clean_merge_is_staged_until_concluded(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        unit_branch(repo, tmp_path, "A", {"a.txt": "a\n"})
        before = git(integration, "rev-parse", "HEAD")

        assert run("merge", integration, "orch/t/A", "orch merge A").stdout == "state=staged\n"
        assert git(integration, "rev-parse", "HEAD") == before
        assert (integration / "a.txt").read_text() == "a\n"

        tip = fields(run("conclude", integration).stdout)["tip"]
        assert tip == git(integration, "rev-parse", "HEAD")
        assert len(git(integration, "rev-list", "--parents", "-n1", "HEAD").split()) == 3
        assert git(integration, "log", "-1", "--format=%s") == "orch merge A"

    def test_a_branch_with_nothing_new_is_up_to_date(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        git(repo, "branch", "orch/t/R", INTEGRATION)
        out = fields(run("merge", integration, "orch/t/R", "orch merge R").stdout)

        assert out == {"state": "up-to-date", "tip": git(integration, "rev-parse", "HEAD")}

    def test_a_conflict_exits_3_and_leaves_the_merge_open(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        unit_branch(repo, tmp_path, "A", {"shared.txt": "one\nA\n"})
        unit_branch(repo, tmp_path, "B", {"shared.txt": "one\nB\n"})
        run("merge", integration, "orch/t/A", "orch merge A")
        run("conclude", integration)
        result = run("merge", integration, "orch/t/B", "orch merge B", code=3)

        assert result.stdout == "conflicted=shared.txt\n"
        blocked = run("merge", integration, "orch/t/C", "again", code=1)
        assert "already in progress" in blocked.stderr

    def test_a_merge_git_refuses_reports_why(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        unit_branch(repo, tmp_path, "A", {"a.txt": "a\n"})
        (integration / "a.txt").write_text("in the way\n")
        result = run("merge", integration, "orch/t/A", "orch merge A", code=1)

        assert "untracked working tree files would be overwritten" in result.stderr
        assert (integration / "a.txt").read_text() == "in the way\n"

    def test_abort_restores_the_tip(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        unit_branch(repo, tmp_path, "A", {"shared.txt": "one\nA\n"})
        unit_branch(repo, tmp_path, "B", {"shared.txt": "one\nB\n"})
        run("merge", integration, "orch/t/A", "orch merge A")
        run("conclude", integration)
        tip = git(integration, "rev-parse", "HEAD")
        run("merge", integration, "orch/t/B", "orch merge B", code=3)
        run("abort", integration)

        assert git(integration, "rev-parse", "HEAD") == tip
        assert git(integration, "status", "--porcelain") == ""

    def test_conclude_commits_a_resolved_merge(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        unit_branch(repo, tmp_path, "A", {"shared.txt": "one\nA\n"})
        unit_branch(repo, tmp_path, "B", {"shared.txt": "one\nB\n"})
        run("merge", integration, "orch/t/A", "orch merge A")
        run("conclude", integration)
        run("merge", integration, "orch/t/B", "orch merge B", code=3)
        (integration / "shared.txt").write_text("one\nA\nB\n")
        git(integration, "add", "shared.txt")
        tip = fields(run("conclude", integration).stdout)["tip"]

        assert tip == git(integration, "rev-parse", "HEAD")
        assert git(integration, "log", "-1", "--format=%s") == "orch merge B"

    @pytest.mark.parametrize(
        ("resolution", "stage", "message"),
        [
            ("one\n<<<<<<< HEAD\nA\n=======\nB\n>>>>>>> orch/t/B\n", True, "conflict markers"),
            ("one\nA\nB\n", False, "still unmerged: shared.txt"),
        ],
        ids=["markers-left", "not-staged"],
    )
    def test_conclude_refuses_an_unfinished_resolution(
        self,
        repo: Path,
        tmp_path: Path,
        integration: Path,
        run: Run,
        resolution: str,
        stage: bool,
        message: str,
    ) -> None:
        unit_branch(repo, tmp_path, "A", {"shared.txt": "one\nA\n"})
        unit_branch(repo, tmp_path, "B", {"shared.txt": "one\nB\n"})
        run("merge", integration, "orch/t/A", "orch merge A")
        run("conclude", integration)
        run("merge", integration, "orch/t/B", "orch merge B", code=3)
        (integration / "shared.txt").write_text(resolution)
        if stage:
            git(integration, "add", "shared.txt")

        assert message in run("conclude", integration, code=1).stderr


class TestLand:
    def test_fast_forwards_the_start_branch_to_the_integration_tip(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        unit_branch(repo, tmp_path, "A", {"a.txt": "a\n"})
        run("merge", integration, "orch/t/A", "orch merge A")
        tip = fields(run("conclude", integration).stdout)["tip"]

        assert fields(run("land", repo, "main", INTEGRATION).stdout) == {"tip": tip}
        assert (repo / "a.txt").read_text() == "a\n"

    def test_lands_only_the_approved_commit_if_the_integration_ref_moves(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        unit_branch(repo, tmp_path, "A", {"a.txt": "approved\n"})
        run("merge", integration, "orch/t/A", "orch merge A")
        approved_tip = fields(run("conclude", integration).stdout)["tip"]
        (integration / "a.txt").write_text("later\n")
        git(integration, "add", "a.txt")
        git(integration, "commit", "-q", "-m", "later unreviewed change")

        assert fields(run("land", repo, "main", approved_tip).stdout) == {"tip": approved_tip}
        assert (repo / "a.txt").read_text() == "approved\n"
        assert (integration / "a.txt").read_text() == "later\n"

    def test_refuses_until_the_start_branch_is_merged_in(
        self, repo: Path, integration: Path, run: Run
    ) -> None:
        (repo / "later.txt").write_text("later\n")
        git(repo, "add", "later.txt")
        git(repo, "commit", "-q", "-m", "later")
        main = git(repo, "rev-parse", "main")

        assert (
            "merge main into orchestrate/t/S1_Core first"
            in run("land", repo, "main", INTEGRATION, code=1).stderr
        )
        assert git(repo, "rev-parse", "main") == main

    def test_refuses_a_checkout_on_another_branch(
        self, repo: Path, integration: Path, run: Run
    ) -> None:
        git(repo, "checkout", "-q", "-b", "other")

        assert "is on other, not main" in run("land", repo, "main", INTEGRATION, code=1).stderr

    def test_keeps_uncommitted_edits_it_would_overwrite(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        unit_branch(repo, tmp_path, "A", {"shared.txt": "one\nA\n"})
        run("merge", integration, "orch/t/A", "orch merge A")
        run("conclude", integration)
        (repo / "shared.txt").write_text("mine\n")
        main = git(repo, "rev-parse", "main")

        run("land", repo, "main", INTEGRATION, code=1)
        assert git(repo, "rev-parse", "main") == main
        assert (repo / "shared.txt").read_text() == "mine\n"

    def test_a_session_worktree_may_not_land_in_the_checkout_it_left(
        self, repo: Path, session_worktree: Path, tmp_path: Path, run: Run
    ) -> None:
        integration = tmp_path / "integration"
        run("init", session_worktree, "t", "S1_Core", "main", integration)
        unit_branch(repo, tmp_path, "A", {"a.txt": "a\n"})
        run("merge", integration, "orch/t/A", "orch merge A")
        run("conclude", integration)
        main = git(repo, "rev-parse", "main")

        result = run("land", repo, "main", INTEGRATION, code=1, cwd=session_worktree)
        assert f"git -C {repo} merge --ff-only orchestrate/t/S1_Core" in result.stderr
        assert git(repo, "rev-parse", "main") == main


class TestScope:
    def test_lists_only_files_outside_owns(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        base = git(integration, "rev-parse", "HEAD")
        files = {"src/api/v1/routes.py": "", "src/api.py": "", "shared.txt": "x\n"}
        unit_branch(repo, tmp_path, "A", files)
        out = run("scope", repo, base, "orch/t/A", "src/api/*", "tests/*").stdout

        assert out.splitlines() == ["3\tshared.txt", "0\tsrc/api.py"]

    def test_counts_changed_lines_and_marks_binary_files(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        base = git(integration, "rev-parse", "HEAD")
        unit_branch(repo, tmp_path, "A", {"shared.txt": "one\nTWO\nthree\n", "logo.bin": "\0\1"})
        out = run("scope", repo, base, "orch/t/A", "src/*").stdout

        assert sorted(out.splitlines()) == ["-\tlogo.bin", "3\tshared.txt"]


class TestCleanup:
    @pytest.fixture
    def locked_worktree(self, repo: Path, integration: Path, t3_worktree: Path) -> Path:
        git(t3_worktree, "checkout", "-q", "-B", "orch/t/A", INTEGRATION)
        git(repo, "worktree", "lock", "--reason", "worker recovery", str(t3_worktree))
        return t3_worktree

    @pytest.mark.parametrize(
        ("state", "filename", "status"),
        [
            ("staged", "shared.txt", "M  shared.txt"),
            ("unstaged", "shared.txt", " M shared.txt"),
            ("untracked", "notes.txt", "?? notes.txt"),
            ("ignored", "worker.log", "!! worker.log"),
        ],
        ids=["staged", "unstaged", "untracked", "ignored"],
    )
    def test_keeps_a_locked_worktree_with_uncommitted_files(
        self, repo: Path, locked_worktree: Path, run: Run, state: str, filename: str, status: str
    ) -> None:
        if state == "ignored":
            (repo / ".git" / "info" / "exclude").write_text("worker.log\n")
        sentinel = locked_worktree / filename
        content = b"worker edits\n"
        sentinel.write_bytes(content)
        if state == "staged":
            git(locked_worktree, "add", filename)
        worktrees = git(repo, "worktree", "list", "--porcelain")
        tip = git(repo, "rev-parse", INTEGRATION)

        result = run("cleanup", repo, locked_worktree, "orch/t/A", INTEGRATION, code=1)

        assert "did not report a clean status" in result.stderr
        assert sentinel.read_bytes() == content
        assert git(locked_worktree, "status", "--porcelain", "--ignored") == status.lstrip()
        assert git(repo, "rev-parse", "refs/heads/orch/t/A") == tip
        assert git(repo, "worktree", "list", "--porcelain") == worktrees

    @pytest.mark.parametrize("flag", ["assume-unchanged", "skip-worktree"])
    def test_preserves_edits_hidden_from_status(
        self, repo: Path, locked_worktree: Path, run: Run, flag: str
    ) -> None:
        git(locked_worktree, "update-index", f"--{flag}", "shared.txt")
        sentinel = locked_worktree / "shared.txt"
        sentinel.write_bytes(b"local worker edits\n")
        assert git(locked_worktree, "status", "--porcelain", "--ignored") == ""
        index_flags = git(locked_worktree, "ls-files", "-v", "shared.txt")
        worktrees = git(repo, "worktree", "list", "--porcelain")
        branch_tip = git(repo, "rev-parse", "refs/heads/orch/t/A")

        result = run("cleanup", repo, locked_worktree, "orch/t/A", INTEGRATION, code=1)

        assert "index flags" in result.stderr
        assert sentinel.read_bytes() == b"local worker edits\n"
        assert git(locked_worktree, "ls-files", "-v", "shared.txt") == index_flags
        assert git(repo, "rev-parse", "refs/heads/orch/t/A") == branch_tip
        assert git(repo, "worktree", "list", "--porcelain") == worktrees

    @pytest.mark.parametrize("checkout", ["detached", "another-branch"])
    def test_keeps_a_worktree_off_its_named_branch(
        self, repo: Path, locked_worktree: Path, run: Run, checkout: str
    ) -> None:
        if checkout == "detached":
            git(locked_worktree, "switch", "--detach")
        else:
            git(locked_worktree, "switch", "-c", "other")
        commit_in(locked_worktree, {"recovered.txt": "worker commit\n"})
        worker_head = git(locked_worktree, "rev-parse", "HEAD")
        named_tip = git(repo, "rev-parse", "orch/t/A")
        worktrees = git(repo, "worktree", "list", "--porcelain")

        result = run("cleanup", repo, locked_worktree, "orch/t/A", INTEGRATION, code=1)

        assert "expected branch" in result.stderr
        assert (locked_worktree / "recovered.txt").read_text() == "worker commit\n"
        assert git(locked_worktree, "rev-parse", "HEAD") == worker_head
        assert git(repo, "rev-parse", "orch/t/A") == named_tip
        assert git(repo, "worktree", "list", "--porcelain") == worktrees

    def test_removes_a_clean_locked_worktree_at_its_base(
        self, repo: Path, locked_worktree: Path, run: Run
    ) -> None:
        run("cleanup", repo, locked_worktree, "orch/t/A", INTEGRATION)

        assert not locked_worktree.exists()
        assert git(repo, "branch", "--list", "orch/t/A") == ""

    def test_keeps_a_worktree_when_git_cannot_inspect_its_index(
        self, repo: Path, locked_worktree: Path, run: Run
    ) -> None:
        index = Path(
            git(locked_worktree, "rev-parse", "--path-format=absolute", "--git-path", "index")
        )
        corrupt_index = b"invalid index header\n"
        index.write_bytes(corrupt_index)
        with pytest.raises(subprocess.CalledProcessError):
            git(locked_worktree, "status", "--porcelain")
        worktrees = git(repo, "worktree", "list", "--porcelain")
        tip = git(repo, "rev-parse", INTEGRATION)

        result = run("cleanup", repo, locked_worktree, "orch/t/A", INTEGRATION, code=1)

        assert "could not inspect files" in result.stderr
        assert index.read_bytes() == corrupt_index
        assert (locked_worktree / "shared.txt").read_bytes() == b"one\ntwo\n"
        assert git(repo, "rev-parse", "refs/heads/orch/t/A") == tip
        assert git(repo, "worktree", "list", "--porcelain") == worktrees

    def test_keeps_a_foreign_repository_at_a_registered_worktree_path(
        self, repo: Path, locked_worktree: Path, run: Run
    ) -> None:
        shutil.rmtree(locked_worktree)
        locked_worktree.mkdir()
        git(locked_worktree, "init", "-q", "-b", "main")
        commit_in(locked_worktree, {"foreign.txt": "foreign checkout\n"})
        foreign_tip = git(locked_worktree, "rev-parse", "HEAD")
        worktrees = git(repo, "worktree", "list", "--porcelain")
        tip = git(repo, "rev-parse", INTEGRATION)

        result = run("cleanup", repo, locked_worktree, "orch/t/A", INTEGRATION, code=1)

        assert "is not a linked worktree" in result.stderr
        assert (locked_worktree / "foreign.txt").read_bytes() == b"foreign checkout\n"
        assert git(locked_worktree, "rev-parse", "HEAD") == foreign_tip
        assert git(repo, "rev-parse", "refs/heads/orch/t/A") == tip
        assert git(repo, "worktree", "list", "--porcelain") == worktrees

    def test_removes_a_merged_branch_without_a_worktree(
        self, repo: Path, integration: Path, run: Run
    ) -> None:
        git(repo, "branch", "orch/t/A", INTEGRATION)
        git(integration, "commit", "-q", "--allow-empty", "-m", "advance integration")
        worktrees = git(repo, "worktree", "list", "--porcelain")

        run("cleanup", repo, "none", "orch/t/A", INTEGRATION)

        assert git(repo, "branch", "--list", "orch/t/A") == ""
        assert git(repo, "worktree", "list", "--porcelain") == worktrees

    def test_keeps_branch_that_advances_during_cleanup(
        self,
        repo: Path,
        integration: Path,
        run: Run,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        branch = "refs/heads/orch/t/A"
        base = git(integration, "rev-parse", "HEAD")
        git(repo, "branch", "orch/t/A", base)
        new_tip = git(
            repo, "commit-tree", f"{base}^{{tree}}", "-p", base, "-m", "new worker commit"
        )
        real_git = shutil.which("git")
        assert real_git is not None
        shim = tmp_path / "git"
        shim.write_text(
            "#!/bin/bash\n"
            "if [[ $3 == worktree && $4 == prune ]]; then\n"
            f'  {shlex.quote(real_git)} -C "$2" update-ref {branch} {new_tip} {base} || exit\n'
            "fi\n"
            f'exec {shlex.quote(real_git)} "$@"\n'
        )
        shim.chmod(0o755)
        monkeypatch.setitem(ENV, "PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

        result = run("cleanup", repo, "none", "orch/t/A", INTEGRATION, code=1)

        assert "changed or could not be deleted" in result.stderr
        assert git(repo, "rev-parse", branch) == new_tip

    def test_keeps_a_branch_checked_out_elsewhere(
        self, repo: Path, locked_worktree: Path, run: Run
    ) -> None:
        worktrees = git(repo, "worktree", "list", "--porcelain")
        branch_tip = git(locked_worktree, "rev-parse", "HEAD")

        run("cleanup", repo, "none", "orch/t/A", INTEGRATION, code=1)

        assert git(repo, "rev-parse", "refs/heads/orch/t/A") == branch_tip
        assert git(repo, "worktree", "list", "--porcelain") == worktrees

    def test_keeps_branch_being_rebased_in_another_worktree(
        self,
        repo: Path,
        tmp_path: Path,
        integration: Path,
        run: Run,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        worktree = unit_branch(repo, tmp_path, "A", {"a.txt": "worker commit\n"})
        branch_tip = git(worktree, "rev-parse", "HEAD")
        run("merge", integration, "orch/t/A", "merge A")
        run("conclude", integration)
        monkeypatch.setitem(ENV, "GIT_SEQUENCE_EDITOR", "sed -i '1i break'")
        git(worktree, "rebase", "-i", "HEAD^")
        with pytest.raises(subprocess.CalledProcessError):
            git(worktree, "symbolic-ref", "-q", "HEAD")

        result = run("cleanup", repo, "none", "orch/t/A", INTEGRATION, code=1)

        assert "in-progress operation" in result.stderr
        assert git(repo, "rev-parse", "refs/heads/orch/t/A") == branch_tip
        assert worktree.is_dir()

    def test_keeps_ignored_worker_state_after_a_successful_merge(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        worktree = unit_branch(repo, tmp_path, "A", {"a.txt": "worker commit\n"})
        (repo / ".git" / "info" / "exclude").write_text(".mz/\n")
        receipt = worktree / ".mz" / "worker.json"
        receipt.parent.mkdir()
        receipt.write_bytes(b"worker evidence\n")
        run("merge", integration, "orch/t/A", "merge A")
        run("conclude", integration)
        branch_tip = git(worktree, "rev-parse", "HEAD")
        registrations = git(repo, "worktree", "list", "--porcelain")

        result = run("cleanup", repo, worktree, "orch/t/A", INTEGRATION, code=1)

        assert "did not report a clean status" in result.stderr
        assert receipt.read_bytes() == b"worker evidence\n"
        assert git(repo, "rev-parse", "refs/heads/orch/t/A") == branch_tip
        assert git(repo, "worktree", "list", "--porcelain") == registrations

    def test_removes_a_merged_unit(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        worktree = unit_branch(repo, tmp_path, "A", {"a.txt": "a\n"})
        git(repo, "worktree", "lock", str(worktree))
        run("merge", integration, "orch/t/A", "orch merge A")
        run("conclude", integration)
        run("cleanup", repo, worktree, "orch/t/A", INTEGRATION)

        assert not worktree.exists()
        assert git(repo, "branch", "--list", "orch/t/A") == ""

    def test_keeps_an_unmerged_unit(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        worktree = unit_branch(repo, tmp_path, "A", {"a.txt": "a\n"})
        result = run("cleanup", repo, worktree, "orch/t/A", INTEGRATION, code=1)

        assert "not merged" in result.stderr
        assert worktree.exists()
        assert git(repo, "branch", "--list", "orch/t/A") != ""


def merge_unit(repo: Path, tmp_path: Path, integration: Path, run: Run, name: str) -> str:
    unit_branch(repo, tmp_path, name, {f"{name}.txt": f"{name}\n"})
    run("merge", integration, f"orch/t/{name}", f"orch merge {name}: unit {name}")
    return fields(run("conclude", integration).stdout)["tip"]


class TestCheckpoint:
    def test_merges_lists_each_merge_since_a_commit_oldest_first(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        start = git(integration, "rev-parse", "HEAD")
        tip_a = merge_unit(repo, tmp_path, integration, run, "A")
        tip_b = merge_unit(repo, tmp_path, integration, run, "B")

        lines = run("merges", integration, start).stdout.splitlines()

        assert lines == [f"{tip_a} orch merge A: unit A", f"{tip_b} orch merge B: unit B"]
        assert run("merges", integration, tip_b).stdout == ""

    def test_probe_checks_out_a_commit_apart_from_the_integration_worktree(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        start = git(integration, "rev-parse", "HEAD")
        tip = merge_unit(repo, tmp_path, integration, run, "A")
        probe = tmp_path / "probe"

        assert fields(run("probe", repo, probe, start).stdout)["commit"] == start
        assert not (probe / "A.txt").exists()

        (probe / "build.log").write_text("left by a test run\n")
        (probe / "shared.txt").write_text("edited by a test run\n")
        run("probe", repo, probe, tip)
        assert git(probe, "rev-parse", "HEAD") == tip
        assert (probe / "A.txt").read_text() == "A\n"
        assert (probe / "shared.txt").read_text() == "one\ntwo\n"
        assert git(integration, "rev-parse", "HEAD") == tip

    def test_unprobe_removes_the_probe(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        probe = tmp_path / "probe"
        run("probe", repo, probe, "HEAD")
        run("unprobe", repo, probe)

        assert not probe.exists()
        assert str(probe) not in git(repo, "worktree", "list")


@pytest.fixture
def t3_worktree(repo: Path, tmp_path: Path) -> Path:
    """A checkout the way T3 prepares one for a child: outside the repo, on a branch of its own."""
    path = tmp_path / "home" / ".t3" / "worktrees" / "app" / "t3-4f2a9c"
    git(repo, "worktree", "add", "-q", "-b", "t3/4f2a9c", str(path), INTEGRATION)
    return path


def commit_in(worktree: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (worktree / rel).parent.mkdir(parents=True, exist_ok=True)
        (worktree / rel).write_text(text)
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "-m", "orch A")


class TestT3Worktree:
    @pytest.fixture(autouse=True)
    def _branch(self, repo: Path, integration: Path, t3_worktree: Path) -> None:
        # What the worker does in the prepared checkout before it starts.
        git(t3_worktree, "checkout", "-q", "-B", "orch/t/A", INTEGRATION)
        commit_in(t3_worktree, {"src/a.py": "a\n"})

    def test_merges_and_checks_scope_of_a_branch_made_there(
        self, repo: Path, integration: Path, run: Run
    ) -> None:
        base = git(integration, "rev-parse", "HEAD")

        assert run("scope", repo, base, "orch/t/A", "src/*").stdout == ""
        assert run("merge", integration, "orch/t/A", "orch merge A").stdout == "state=staged\n"
        run("conclude", integration)
        assert (integration / "src" / "a.py").read_text() == "a\n"

    def test_cleanup_removes_the_worktree_and_the_merged_branch(
        self, repo: Path, integration: Path, t3_worktree: Path, run: Run
    ) -> None:
        run("merge", integration, "orch/t/A", "orch merge A")
        run("conclude", integration)
        run("cleanup", repo, t3_worktree, "orch/t/A", INTEGRATION)

        assert not t3_worktree.exists()
        assert git(repo, "branch", "--list", "orch/t/A") == ""

    def test_cleanup_tolerates_a_worktree_t3_already_removed(
        self, repo: Path, integration: Path, t3_worktree: Path, run: Run
    ) -> None:
        run("merge", integration, "orch/t/A", "orch merge A")
        run("conclude", integration)
        shutil.rmtree(t3_worktree)
        run("cleanup", repo, t3_worktree, "orch/t/A", INTEGRATION)

        assert git(repo, "branch", "--list", "orch/t/A") == ""

    def test_cleanup_still_keeps_an_unmerged_branch(
        self, repo: Path, t3_worktree: Path, run: Run
    ) -> None:
        result = run("cleanup", repo, t3_worktree, "orch/t/A", INTEGRATION, code=1)

        assert "not merged" in result.stderr
        assert t3_worktree.exists()


@pytest.fixture
def remote(tmp_path: Path, repo: Path) -> Path:
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    return bare


@pytest.fixture
def peer_clone(tmp_path: Path, remote: Path, repo: Path) -> Path:
    """The linked machine's own clone of the project."""
    git(repo, "push", "-q", "origin", "main")
    clone = tmp_path / "laptop"
    git(tmp_path, "clone", "-q", "-b", "main", str(remote), str(clone))
    return clone


class TestLinkedMachine:
    def test_publish_pushes_the_base_under_its_own_name(
        self, repo: Path, integration: Path, remote: Path, run: Run
    ) -> None:
        tip = git(integration, "rev-parse", "HEAD")
        run("publish", repo, "origin", tip, "orch-base/t/A")

        assert git(remote, "rev-parse", "refs/heads/orch-base/t/A") == tip
        assert git(remote, "branch", "--list", "main", INTEGRATION) == ""

    @pytest.mark.parametrize(
        "ref",
        [
            "main",
            INTEGRATION,
            "orch/t",
            "orch/t/../main",
            "orch/t/A.lock",
            "refs/heads/orch/t/A",
        ],
    )
    def test_publish_refuses_a_ref_that_is_not_a_unit_ref(
        self, repo: Path, integration: Path, remote: Path, run: Run, ref: str
    ) -> None:
        result = run("publish", repo, "origin", "HEAD", ref, code=1)

        assert "not a unit ref" in result.stderr
        assert git(remote, "branch", "--list") == ""

    def test_publish_never_forces(
        self, repo: Path, integration: Path, remote: Path, peer_clone: Path, run: Run
    ) -> None:
        run("publish", repo, "origin", "HEAD", "orch-base/t/A")
        git(repo, "commit", "-q", "--allow-empty", "-m", "diverge", "--amend")
        result = run("publish", repo, "origin", "HEAD", "orch-base/t/A", code=1)

        assert "rejected" in result.stderr or "non-fast-forward" in result.stderr

    def test_publish_names_a_missing_remote(self, repo: Path, run: Run) -> None:
        result = run("publish", repo, "origin", "HEAD", "orch-base/t/A", code=1)

        assert "no remote origin" in result.stderr

    def test_fetch_brings_the_branch_a_linked_machine_pushed(
        self,
        repo: Path,
        tmp_path: Path,
        integration: Path,
        remote: Path,
        peer_clone: Path,
        run: Run,
    ) -> None:
        git(peer_clone, "checkout", "-q", "-b", "orch/t/A")
        commit_in(peer_clone, {"src/a.py": "a\n"})
        git(peer_clone, "push", "-q", "origin", "orch/t/A")
        out = fields(run("fetch", repo, "origin", "orch/t/A").stdout)

        assert out["tip"] == git(peer_clone, "rev-parse", "HEAD")
        assert git(repo, "rev-parse", "orch/t/A") == out["tip"]
        base = git(repo, "rev-parse", "main")
        assert run("scope", repo, base, "orch/t/A", "src/*").stdout == ""

    def test_fetch_refuses_to_move_an_existing_local_branch(
        self, repo: Path, tmp_path: Path, remote: Path, peer_clone: Path, run: Run
    ) -> None:
        git(peer_clone, "checkout", "-q", "-b", "orch/t/A")
        commit_in(peer_clone, {"src/a.py": "a\n"})
        git(peer_clone, "push", "-q", "origin", "orch/t/A")
        git(repo, "branch", "orch/t/A", "main")
        result = run("fetch", repo, "origin", "orch/t/A", code=1)

        assert "already exists at" in result.stderr

    def test_fetch_names_a_branch_that_was_never_pushed(
        self, repo: Path, remote: Path, run: Run
    ) -> None:
        result = run("fetch", repo, "origin", "orch/t/A", code=1)

        assert "origin has no orch/t/A" in result.stderr

    def test_fetch_refuses_a_ref_that_is_not_a_unit_ref(
        self, repo: Path, remote: Path, run: Run
    ) -> None:
        result = run("fetch", repo, "origin", "main", code=1)

        assert "not a unit ref" in result.stderr

    def test_retract_deletes_only_a_unit_ref(
        self, repo: Path, integration: Path, remote: Path, peer_clone: Path, run: Run
    ) -> None:
        run("publish", repo, "origin", "HEAD", "orch-base/t/A")
        run("retract", repo, "origin", "orch-base/t/A")
        refused = run("retract", repo, "origin", "main", code=1)

        assert git(remote, "branch", "--list", "orch-base/t/A") == ""
        assert git(remote, "branch", "--list", "main") != ""
        assert "not a unit ref" in refused.stderr


CHILD = "orchestrate/t/S2_Child"


def init_shipment(repo: Path, tmp_path: Path, run: Run, shipment: str, base: str = "main") -> Path:
    worktree = tmp_path / f"ship-{shipment}"
    run("init", repo, "t", shipment, base, worktree)
    return worktree


def ship_commit(worktree: Path, files: dict[str, str]) -> str:
    commit_in(worktree, files)
    return git(worktree, "rev-parse", "HEAD")


class TestStackedInit:
    def test_a_stacked_shipment_starts_from_its_parent_branch(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        parent_tip = ship_commit(integration, {"p.txt": "p\n"})
        out = fields(run("init", repo, "t", "S2_Child", INTEGRATION, tmp_path / "child").stdout)

        assert out["integration_branch"] == CHILD
        assert out["start_branch"] == "main"
        assert out["tip"] == parent_tip
        assert git(tmp_path / "child", "branch", "--show-current") == CHILD

    def test_rerunning_a_stacked_init_reuses_the_branch(
        self, repo: Path, tmp_path: Path, integration: Path, run: Run
    ) -> None:
        ship_commit(integration, {"p.txt": "p\n"})
        run("init", repo, "t", "S2_Child", INTEGRATION, tmp_path / "child")
        out = fields(run("init", repo, "t", "S2_Child", INTEGRATION, tmp_path / "child").stdout)

        assert out["worktree"] == str(tmp_path / "child")

    @pytest.mark.parametrize("shipment", ["NoUnderscore", "S1/../x", "S1_a b", "S1_" + "x" * 30])
    def test_rejects_a_malformed_shipment_id(
        self, repo: Path, tmp_path: Path, run: Run, shipment: str
    ) -> None:
        result = run("init", repo, "t", shipment, "main", tmp_path / "w", code=1)

        assert "shipment id" in result.stderr
        assert not (tmp_path / "w").exists()

    def test_rejects_a_base_ref_that_does_not_resolve(
        self, repo: Path, tmp_path: Path, run: Run
    ) -> None:
        result = run("init", repo, "t", "S2_Child", "orchestrate/t/Nope", tmp_path / "w", code=1)

        assert "orchestrate/t/Nope does not resolve" in result.stderr
        assert git(repo, "branch", "--list", "orchestrate/*") == ""


class TestSyncParent:
    @pytest.fixture
    def child(self, repo: Path, tmp_path: Path, integration: Path, run: Run) -> Path:
        ship_commit(integration, {"p.txt": "p\n"})
        child = init_shipment(repo, tmp_path, run, "S2_Child", INTEGRATION)
        ship_commit(child, {"c.txt": "c\n"})
        return child

    def test_merging_a_moved_parent_branch_into_the_child(
        self, integration: Path, child: Path, run: Run
    ) -> None:
        ship_commit(integration, {"p2.txt": "p2\n"})

        assert run("merge", child, INTEGRATION, "orch sync S1_Core").stdout == "state=staged\n"
        tip = fields(run("conclude", child).stdout)["tip"]
        assert (child / "p2.txt").read_text() == "p2\n"
        assert (child / "c.txt").read_text() == "c\n"
        assert git(child, "log", "-1", "--format=%s", tip) == "orch sync S1_Core"

    def test_an_unmoved_parent_is_up_to_date(self, child: Path, run: Run) -> None:
        assert fields(run("merge", child, INTEGRATION, "orch sync").stdout)["state"] == "up-to-date"

    def test_a_parent_conflict_exits_3_and_leaves_the_merge_open(
        self, integration: Path, child: Path, run: Run
    ) -> None:
        ship_commit(child, {"shared.txt": "one\nchild\n"})
        ship_commit(integration, {"shared.txt": "one\nparent\n"})

        assert (
            run("merge", child, INTEGRATION, "orch sync", code=3).stdout
            == "conflicted=shared.txt\n"
        )
        assert "already in progress" in run("merge", child, INTEGRATION, "x", code=1).stderr


class TestPush:
    def test_pushes_a_shipment_branch_without_force(
        self, repo: Path, integration: Path, remote: Path, run: Run
    ) -> None:
        sha = ship_commit(integration, {"p.txt": "p\n"})
        out = run("push", repo, "origin", INTEGRATION).stdout

        assert out == f"pushed={INTEGRATION} sha={sha}\n"
        assert git(remote, "rev-parse", f"refs/heads/{INTEGRATION}") == sha

    @pytest.mark.parametrize(
        "ref",
        [
            "main",
            "orch/t/A",
            "orchestrate/t",
            "orchestrate/t/../main",
            "orchestrate/t/S1.lock",
            "+orchestrate/t/S1_Core",
            "refs/heads/orchestrate/t/S1_Core",
        ],
    )
    def test_refuses_a_ref_that_is_not_a_shipment_branch(
        self, repo: Path, integration: Path, remote: Path, run: Run, ref: str
    ) -> None:
        result = run("push", repo, "origin", ref, code=1)

        assert "not a shipment branch" in result.stderr
        assert git(remote, "branch", "--list") == ""

    def test_a_non_fast_forward_is_rejected_and_the_remote_keeps_its_commit(
        self, repo: Path, integration: Path, remote: Path, run: Run
    ) -> None:
        run("push", repo, "origin", INTEGRATION)
        pushed = git(remote, "rev-parse", f"refs/heads/{INTEGRATION}")
        git(integration, "commit", "-q", "--allow-empty", "--amend", "-m", "rewritten")
        git(integration, "commit", "-q", "--allow-empty", "-m", "more")
        result = run("push", repo, "origin", INTEGRATION, code=1)

        assert "rejected" in result.stderr
        assert git(remote, "rev-parse", f"refs/heads/{INTEGRATION}") == pushed

    def test_names_a_missing_remote_and_a_missing_branch(
        self, repo: Path, integration: Path, remote: Path, run: Run
    ) -> None:
        assert "no remote nope" in run("push", repo, "nope", INTEGRATION, code=1).stderr
        assert "no branch" in run("push", repo, "origin", "orchestrate/t/Gone", code=1).stderr


class TestLandSiblingShipments:
    def test_two_siblings_land_in_order_into_the_start_branch(
        self, repo: Path, tmp_path: Path, run: Run
    ) -> None:
        first = init_shipment(repo, tmp_path, run, "S1_A")
        second = init_shipment(repo, tmp_path, run, "S2_B")
        first_tip = ship_commit(first, {"a.txt": "a\n"})
        ship_commit(second, {"b.txt": "b\n"})

        assert fields(run("land", repo, "main", "orchestrate/t/S1_A").stdout) == {"tip": first_tip}
        blocked = run("land", repo, "main", "orchestrate/t/S2_B", code=1)
        assert "merge main into orchestrate/t/S2_B first" in blocked.stderr

        run("merge", second, "main", "orch sync main")
        second_tip = fields(run("conclude", second).stdout)["tip"]
        assert fields(run("land", repo, "main", "orchestrate/t/S2_B").stdout) == {"tip": second_tip}
        assert (repo / "a.txt").read_text() == "a\n"
        assert (repo / "b.txt").read_text() == "b\n"
        assert git(repo, "rev-parse", "main") == second_tip


class TestStackAfterSquashMerge:
    def test_child_syncs_with_the_remote_main_and_pushes_without_force(
        self, repo: Path, tmp_path: Path, integration: Path, remote: Path, run: Run
    ) -> None:
        git(repo, "push", "-q", "origin", "main")
        ship_commit(integration, {"p.txt": "p\n"})
        run("push", repo, "origin", INTEGRATION)
        child = init_shipment(repo, tmp_path, run, "S2_Child", INTEGRATION)
        ship_commit(child, {"c.txt": "c\n"})
        run("push", repo, "origin", CHILD)

        # The forge squash-merged the parent: one new commit on main with the parent's tree.
        git(repo, "merge", "--squash", INTEGRATION)
        git(repo, "commit", "-q", "-m", "squash S1_Core")
        git(repo, "push", "-q", "origin", "main")
        git(repo, "fetch", "-q", "origin")

        assert run("merge", child, "origin/main", "orch sync main").stdout == "state=staged\n"
        tip = fields(run("conclude", child).stdout)["tip"]
        out = run("push", repo, "origin", CHILD).stdout

        assert out == f"pushed={CHILD} sha={tip}\n"
        assert git(remote, "rev-parse", f"refs/heads/{CHILD}") == tip
        assert (child / "p.txt").read_text() == "p\n"
        assert (child / "c.txt").read_text() == "c\n"
