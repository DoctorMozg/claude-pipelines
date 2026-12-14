import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2] / "plugins" / "mz-orchestrate" / "scripts" / "session.sh"
)
BASH = shutil.which("bash") or "/bin/bash"

# Records a run's arguments, working directory and stdin; answers agents, stop and purge from env.
FAKE_CLAUDE = """#!/usr/bin/env bash
case $1 in
auth)
  printf '%s' '{"loggedIn":true,"email":"worker@example.invalid","orgId":"org-1",' \\
    '"configDirectory":"/account/config","apiProvider":"firstParty","authMethod":"claude.ai"}'
  exit 0
  ;;
agents) printf '%s' "${FAKE_AGENTS:-[]}"; exit 0 ;;
stop) echo "$2" >> "$FAKE_LOG.stopped"; exit "${FAKE_STOP_EXIT:-0}" ;;
purge) echo "$*" >> "$FAKE_LOG.purged"; echo "${FAKE_PURGE_OUT:-}"; exit "${FAKE_PURGE_EXIT:-0}" ;;
esac
printf '%s\\n' "$@" > "$FAKE_LOG.args"
pwd > "$FAKE_LOG.cwd"
printf '%s' "${MZ_ORCHESTRATE_CONNECTIVITY_AUTHORIZATION:-}" > "$FAKE_LOG.connectivity"
[ "$1" = --bg ] || cat > "$FAKE_LOG.stdin"
if [ -n "${FAKE_RECOVERY_ENTRY:-}" ]; then
  printf '%s' "${MZ_ORCHESTRATE_RECOVERY_ENVELOPE:-}" > "$FAKE_LOG.envelope"
  bash "$FAKE_RECOVERY_ENTRY" recovery-entry > "$FAKE_LOG.phase" || exit "$?"
fi
printf '%s' "$FAKE_OUTPUT"
exit "${FAKE_EXIT:-0}"
"""
SELF_PID = "100"
WORKER_PID = "200"

type Run = Callable[..., subprocess.CompletedProcess[str]]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "app"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


@pytest.fixture
def envelope(tmp_path: Path) -> Path:
    path = tmp_path / "unit.txt"
    path.write_text("ORCH-UNIT v1\nunit: WU-1\nEND ORCH-UNIT\n")
    return path


@pytest.fixture
def log(tmp_path: Path) -> Path:
    return tmp_path / "claude"


@pytest.fixture
def run(tmp_path: Path, log: Path) -> Run:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(0o755)

    def _run(
        *args: str | Path,
        code: int = 0,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        full_env = os.environ | {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_LOG": str(log),
            "FAKE_OUTPUT": json.dumps({"is_error": False, "result": "ORCH-RESULT v1"}),
        }
        result = subprocess.run(
            [BASH, str(SCRIPT), *map(str, args)],
            env=full_env | (env or {}),
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        assert result.returncode == code, result.stderr
        return result

    return _run


@pytest.fixture
def runtime() -> Iterator[Path]:
    # AF_UNIX paths are capped near 108 bytes, so the sockets live in a short temp dir.
    with tempfile.TemporaryDirectory(prefix="cc") as tmp:
        socks = Path(tmp) / "cc-socks"
        socks.mkdir()
        bound = []
        for pid in (SELF_PID, WORKER_PID):
            sock = socket.socket(socket.AF_UNIX)
            sock.bind(str(socks / f"{pid}.sock"))
            bound.append(sock)
        yield Path(tmp)
        for sock in bound:
            sock.close()


def agents(*rows: tuple[str, str, str, str]) -> str:
    keys = ("id", "sessionId", "pid", "status")
    return json.dumps([dict(zip(keys, row, strict=True)) for row in rows])


BG_ENV = {
    "CLAUDE_CODE_SESSION_ID": "self-sid",
    "FAKE_OUTPUT": "backgrounded · ab12cd34 · orch-t-WU-1\n  claude logs ab12cd34\n",
    "FAKE_AGENTS": agents(
        ("me", "self-sid", SELF_PID, "busy"), ("ab12cd34", "w-sid", WORKER_PID, "busy")
    ),
}


def fields(stdout: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in stdout.splitlines())


class TestRun:
    def test_starts_a_headless_worktree_session_with_the_envelope(
        self, run: Run, repo: Path, envelope: Path, log: Path, tmp_path: Path
    ) -> None:
        out = tmp_path / "out.json"
        result = fields(run("run", repo, "orch-t-WU-1", "mz-dev-pipe:build", envelope, out).stdout)

        args = log.with_suffix(".args").read_text().splitlines()
        assert args[:3] == ["-p", "-w", "orch-t-WU-1"]
        assert args[args.index("--permission-prompts") + 1] == "none"
        assert "Skill(mz-orchestrate:orchestrate-worker)" in args
        assert "Skill(mz-dev-pipe:build)" in args
        assert log.with_suffix(".cwd").read_text().strip() == str(repo)
        assert log.with_suffix(".stdin").read_text() == envelope.read_text()
        assert json.loads(out.read_text())["result"] == "ORCH-RESULT v1"
        assert result == {
            "worktree": f"{repo}/.claude/worktrees/orch-t-WU-1",
            "worktree_branch": "worktree-orch-t-WU-1",
            "exit": "0",
        }

    def test_a_direct_unit_approves_only_the_worker_skill(
        self, run: Run, repo: Path, envelope: Path, log: Path, tmp_path: Path
    ) -> None:
        run("run", repo, "orch-t-WU-1", "direct", envelope, tmp_path / "out.json")

        args = log.with_suffix(".args").read_text().splitlines()
        assert [a for a in args if a.startswith("Skill(")] == [
            "Skill(mz-orchestrate:orchestrate-worker)"
        ]

    def test_passes_development_arguments_through(
        self, run: Run, repo: Path, envelope: Path, log: Path, tmp_path: Path
    ) -> None:
        env = {"MZ_ORCHESTRATE_WORKER_ARGS": "--plugin-dir /p/a --model sonnet"}
        run("run", repo, "n", "direct", envelope, tmp_path / "out.json", env=env)

        args = log.with_suffix(".args").read_text().splitlines()
        assert args[-4:] == ["--plugin-dir", "/p/a", "--model", "sonnet"]

    def test_reports_the_session_exit_code_without_failing(
        self, run: Run, repo: Path, envelope: Path, tmp_path: Path
    ) -> None:
        out = run("run", repo, "n", "direct", envelope, tmp_path / "o.json", env={"FAKE_EXIT": "1"})

        assert fields(out.stdout)["exit"] == "1"

    @pytest.mark.parametrize(
        ("name", "message"),
        [("a b", "may hold only"), ("../x", "may hold only")],
    )
    def test_refuses_an_unsafe_worktree_name(
        self, run: Run, repo: Path, envelope: Path, tmp_path: Path, name: str, message: str
    ) -> None:
        result = run("run", repo, name, "direct", envelope, tmp_path / "o.json", code=1)

        assert message in result.stderr


class TestBg:
    def test_starts_a_bg_worktree_session_that_replies_to_this_one(
        self, run: Run, repo: Path, envelope: Path, log: Path, runtime: Path
    ) -> None:
        env = BG_ENV | {"XDG_RUNTIME_DIR": str(runtime)}
        result = fields(
            run("bg", repo, "orch-t-WU-1", "mz-dev-pipe:build", envelope, env=env).stdout
        )

        args = log.with_suffix(".args").read_text().splitlines()
        assert args[:5] == ["--bg", "--name", "orch-t-WU-1", "--worktree", "orch-t-WU-1"]
        assert args[args.index("--permission-prompts") + 1] == "none"
        assert "Skill(mz-dev-pipe:build)" in args
        reply_to = f"uds:{runtime}/cc-socks/{SELF_PID}.sock"
        # The fake logs one argument per line, so the multi-line prompt spans the rest of the log.
        assert "\n".join(args[args.index("--") + 1 :]) == (
            f"ORCH-UNIT v1\nreply-to: {reply_to}\nunit: WU-1\nEND ORCH-UNIT"
        )
        assert log.with_suffix(".cwd").read_text().strip() == str(repo)
        assert result == {
            "id": "ab12cd34",
            "address": f"uds:{runtime}/cc-socks/{WORKER_PID}.sock",
            "reply_to": reply_to,
            "worktree": f"{repo}/.claude/worktrees/orch-t-WU-1",
            "worktree_branch": "worktree-orch-t-WU-1",
        }

    def test_an_untrusted_repo_falls_back_with_exit_3(
        self, run: Run, repo: Path, envelope: Path, runtime: Path
    ) -> None:
        env = BG_ENV | {
            "XDG_RUNTIME_DIR": str(runtime),
            "FAKE_OUTPUT": "Workspace not trusted. Run `claude` in /x once.",
            "FAKE_EXIT": "1",
        }
        result = run("bg", repo, "n", "direct", envelope, code=3, env=env)

        assert "not a trusted workspace" in result.stderr

    def test_no_reply_address_falls_back_before_starting_anything(
        self, run: Run, repo: Path, envelope: Path, log: Path, runtime: Path
    ) -> None:
        env = BG_ENV | {"XDG_RUNTIME_DIR": str(runtime / "missing")}
        result = run("bg", repo, "n", "direct", envelope, code=3, env=env)

        assert "no socket for this session" in result.stderr
        assert not log.with_suffix(".args").exists()

    def test_any_other_start_failure_is_loud(
        self, run: Run, repo: Path, envelope: Path, runtime: Path
    ) -> None:
        env = BG_ENV | {
            "XDG_RUNTIME_DIR": str(runtime),
            "FAKE_OUTPUT": "daemon unreachable",
            "FAKE_EXIT": "1",
        }
        result = run("bg", repo, "n", "direct", envelope, code=1, env=env)

        assert "claude --bg failed: daemon unreachable" in result.stderr


class TestStateAndStop:
    @pytest.mark.parametrize(("sid", "expected"), [("ab12cd34", "busy"), ("zz", "gone")])
    def test_state_reports_the_listed_status_or_gone(
        self, run: Run, sid: str, expected: str
    ) -> None:
        assert run("state", sid, env=BG_ENV).stdout == f"{expected}\n"

    def test_stop_tolerates_a_session_that_already_ended(self, run: Run, log: Path) -> None:
        env = {"FAKE_STOP_EXIT": "1", "FAKE_AGENTS": "[]"}

        assert run("stop", "ab12cd34", env=env).stdout == "stopped ab12cd34\n"
        assert log.with_suffix(".stopped").read_text() == "ab12cd34\n"

    def test_stop_fails_when_the_session_keeps_running(self, run: Run) -> None:
        env = BG_ENV | {"FAKE_STOP_EXIT": "1"}

        assert "could not stop session ab12cd34" in run("stop", "ab12cd34", code=1, env=env).stderr


class TestForget:
    WORKTREE = "/r/app/.claude/worktrees/orch-t-WU-1_Add.2"

    def test_purges_the_sessions_of_a_worker_worktree(self, run: Run, log: Path) -> None:
        assert run("forget", f"{self.WORKTREE}/").stdout == f"forgot {self.WORKTREE}\n"
        assert log.with_suffix(".purged").read_text() == f"purge -y {self.WORKTREE}\n"

    def test_a_worktree_with_no_sessions_is_not_an_error(self, run: Run) -> None:
        env = {"FAKE_PURGE_EXIT": "1", "FAKE_PURGE_OUT": "No Claude Code project data found for x"}

        assert run("forget", self.WORKTREE, env=env).stdout.startswith("nothing to forget")

    def test_any_other_purge_failure_is_loud(self, run: Run) -> None:
        env = {"FAKE_PURGE_EXIT": "1", "FAKE_PURGE_OUT": "permission denied"}

        assert "permission denied" in run("forget", self.WORKTREE, code=1, env=env).stderr

    @pytest.mark.parametrize(
        "path",
        [
            "/r/app",
            "/r/app/.claude/worktrees/feature",
            "/r/app/.claude/worktrees/orch-t-WU-1/..",
            "/r/app/.claude/worktrees/orch-t-WU-1/sub",
        ],
    )
    def test_refuses_any_path_but_a_worker_worktree(self, run: Run, log: Path, path: str) -> None:
        assert "is not a worker worktree" in run("forget", path, code=1).stderr
        assert not log.with_suffix(".purged").exists()


class TestClaudeBinary:
    @pytest.fixture
    def wrapper(self, tmp_path: Path, log: Path) -> Path:
        path = tmp_path / "gnai-claude"
        path.write_text(f'#!/usr/bin/env bash\necho "$1" >> "{log}.wrapped"\nexec claude "$@"\n')
        path.chmod(0o755)
        return path

    def test_every_call_goes_through_the_named_wrapper(
        self, run: Run, repo: Path, envelope: Path, log: Path, tmp_path: Path, wrapper: Path
    ) -> None:
        env = {"MZ_ORCHESTRATE_CLAUDE": str(wrapper), "FAKE_AGENTS": "[]"}
        run("run", repo, "n", "direct", envelope, tmp_path / "out.json", env=env)
        run("stop", "ab12cd34", env=env)
        run("forget", "/r/app/.claude/worktrees/orch-t-WU-1", env=env)

        assert log.with_suffix(".wrapped").read_text().splitlines() == ["-p", "stop", "purge"]

    def test_a_missing_wrapper_fails_before_starting_anything(
        self, run: Run, repo: Path, envelope: Path, log: Path, tmp_path: Path
    ) -> None:
        env = {"MZ_ORCHESTRATE_CLAUDE": "no-such-claude"}
        result = run("run", repo, "n", "direct", envelope, tmp_path / "o.json", code=1, env=env)

        assert "'no-such-claude' is not on PATH" in result.stderr
        assert not log.with_suffix(".args").exists()


class TestResult:
    def test_prints_the_final_text(self, run: Run, tmp_path: Path) -> None:
        out = tmp_path / "out.json"
        out.write_text(json.dumps({"is_error": False, "result": "ORCH-RESULT v1\nEND"}))

        assert run("result", out).stdout == "ORCH-RESULT v1\nEND\n"

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            ("", "no session output"),
            ("not json", "is not the JSON"),
            (
                json.dumps({"is_error": True, "subtype": "error_max_turns"}),
                "ended without a result: error_max_turns",
            ),
        ],
        ids=["empty", "garbage", "error"],
    )
    def test_fails_loudly_without_a_result(
        self, run: Run, tmp_path: Path, body: str, message: str
    ) -> None:
        out = tmp_path / "out.json"
        out.write_text(body)

        assert message in run("result", out, code=1).stderr


GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
IMPLEMENTED = ("test_author", "test_review", "red", "implementation")


class TestRecover:
    @pytest.fixture
    def retained(self, repo: Path, envelope: Path) -> tuple[Path, Path]:
        subprocess.run(
            [*GIT, "-C", str(repo), "commit", "--allow-empty", "-qm", "base"], check=True
        )
        base = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
        ).strip()
        worktree = repo / ".claude/worktrees/orch-t-WU-1"
        worktree.parent.mkdir(parents=True)
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", "-qb", "orch/t/WU-1", str(worktree)],
            check=True,
        )
        evidence = worktree / ".mz/task/build/test_review_followup.json"
        evidence.parent.mkdir(parents=True)
        evidence.write_text("{}\n")
        envelope.write_text(
            "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
            "kind: change\nskill: mz-dev-pipe:build\n"
            f"repo: {repo}\nbase-commit: {base}\nbranch: orch/t/WU-1\n"
            "execution-profile: approved-unit-v1\n"
            f"recovery-evidence: {evidence}\n--- spec ---\nEND ORCH-UNIT\n"
        )
        return worktree, evidence

    @pytest.mark.parametrize("stamped", [True, False])
    def test_starts_fresh_in_exact_worktree_and_keeps_the_partial_change(
        self,
        run: Run,
        repo: Path,
        retained: tuple[Path, Path],
        envelope: Path,
        log: Path,
        stamped: bool,
    ) -> None:
        worktree, _ = retained
        if not stamped:
            _, _, body = envelope.read_text().partition("\n")
            envelope.write_text("ORCH-UNIT v1\n" + body)
        pending = worktree / "test.pending"
        pending.write_text("uncommitted test\n")
        out = envelope.with_suffix(".json")

        result = fields(run("recover", repo, worktree, "mz-dev-pipe:build", envelope, out).stdout)

        args = log.with_suffix(".args").read_text().splitlines()
        assert args[:3] == ["-p", "--output-format", "json"]
        assert log.with_suffix(".cwd").read_text().strip() == str(worktree)
        assert log.with_suffix(".stdin").read_text() == envelope.read_text()
        assert json.loads(out.read_text())["result"] == "ORCH-RESULT v1"
        assert pending.read_text() == "uncommitted test\n"
        assert result == {"worktree": str(worktree), "worktree_branch": "orch/t/WU-1", "exit": "0"}

    def test_debug_envelope_is_recoverable(
        self, run: Run, repo: Path, retained: tuple[Path, Path], envelope: Path, log: Path
    ) -> None:
        worktree, _ = retained
        envelope.write_text(envelope.read_text().replace("mz-dev-pipe:build", "mz-dev-pipe:debug"))
        out = envelope.with_suffix(".json")
        result = fields(run("recover", repo, worktree, "mz-dev-pipe:debug", envelope, out).stdout)
        assert result["exit"] == "0"

    @pytest.mark.parametrize(
        ("problem", "diagnostic"),
        [
            ("main", "separate linked worktree"),
            ("foreign", "separate linked worktree"),
            ("base", "branch or base"),
            ("profile", "approved build or debug envelope"),
            ("skill", "approved build or debug envelope"),
            ("escape", "existing finding receipt"),
            ("resume", "may not change"),
            ("footer", "closing marker"),
        ],
    )
    def test_rejects_invalid_recovery_before_claude_starts(
        self,
        run: Run,
        repo: Path,
        retained: tuple[Path, Path],
        envelope: Path,
        log: Path,
        problem: str,
        diagnostic: str,
    ) -> None:
        worktree, evidence = retained
        env = {}
        skill = "mz-dev-pipe:build"
        if problem == "main":
            worktree = repo
        elif problem == "foreign":
            original = repo
            repo = repo.with_name("foreign")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            envelope.write_text(envelope.read_text().replace(f"repo: {original}", f"repo: {repo}"))
        elif problem == "base":
            subprocess.run(
                [*GIT, "-C", str(worktree), "commit", "--allow-empty", "-qm", "newer"], check=True
            )
        elif problem == "profile":
            envelope.write_text(envelope.read_text().replace("approved-unit-v1", "full"))
        elif problem == "skill":
            text = envelope.read_text()
            envelope.write_text(text.replace("mz-dev-pipe:build", "mz-dev-pipe:polish"))
            skill = "mz-dev-pipe:polish"
        elif problem == "escape":
            external = envelope.with_name(evidence.name)
            evidence.rename(external)
            evidence.symlink_to(external)
        elif problem == "resume":
            env["MZ_ORCHESTRATE_WORKER_ARGS"] = "--resume last"
        else:
            envelope.write_text(envelope.read_text().replace("END ORCH-UNIT", ""))

        out = envelope.with_suffix(".json")
        result = run("recover", repo, worktree, skill, envelope, out, code=1, env=env)

        assert diagnostic in result.stderr
        assert not log.with_suffix(".args").exists()

    @pytest.fixture
    def connectivity(self, retained: tuple[Path, Path], envelope: Path, repo: Path) -> Path:
        worktree, receipt = retained
        receipt.unlink()
        base = subprocess.check_output(
            ["git", "-C", str(worktree), "rev-parse", "HEAD"], text=True, timeout=15
        ).strip()
        skill = "mz-dev-pipe:build"
        unit = {
            "id": "WU-1",
            "kind": "change",
            "skill": skill,
            "repo": str(repo),
            "base_commit": base,
            "spec": "Add test.pending.",
            "owns": ["test.pending"],
            "verify": "test -f test.pending",
            "depends_on": [],
        }
        contract = envelope.with_name("approved.contract.json")
        dag = envelope.with_name("dag.json")
        dag.write_text(json.dumps({"task": "t", "units": [unit]}))
        handoff = envelope.with_name("handoff.md")
        handoff.write_text("Add test.pending and verify with test -f test.pending.\n")
        contract.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "procedure_version": "v1",
                    "approved": True,
                    "task": "t",
                    "unit_id": "WU-1",
                    "units": [unit],
                    "source_plan": str(handoff),
                    "tooling": str(handoff),
                    "reading_list": [str(handoff)],
                    "test_strategy": "test -f test.pending",
                    "helper_path": str(SCRIPT.with_name("execution.py")),
                    "dag_path": str(dag),
                }
            )
        )
        authorization = envelope.with_name("connectivity.json")
        launcher = envelope.parent / "bin/claude"
        identity = '["worker@example.invalid","org-1","/account/config","firstParty","claude.ai"]'
        account = hashlib.sha256(f"{launcher}\n\n{identity}\n".encode()).hexdigest()
        authorization.write_text(
            json.dumps(
                {
                    "kind": "connectivity-v1",
                    "task": "t",
                    "unit": "WU-1",
                    "repo": str(repo),
                    "worktree": str(worktree),
                    "branch": "orch/t/WU-1",
                    "base_commit": base,
                    "skill": skill,
                    "contract_sha256": hashlib.sha256(contract.read_bytes()).hexdigest(),
                    "error_code": "ECONNRESET",
                    "launch_id": "original-launch-1",
                    "account_fingerprint": account,
                }
            )
        )
        envelope.write_text(
            "ORCH-UNIT v1\ntask: t\nunit: WU-1\ntitle: Test\nkind: change\n"
            f"skill: {skill}\nrepo: {repo}\nbase-commit: {base}\nbranch: orch/t/WU-1\n"
            "deadline: 2099-01-01T00:00:00Z\n"
            "owns: test.pending\nverify: test -f test.pending\n"
            f"execution-profile: approved-unit-v1\nexecution-contract: {contract}\n"
            f"connectivity-authorization: {authorization}\n"
            "--- spec ---\nAdd test.pending.\nEND ORCH-UNIT\n"
        )
        return authorization

    @pytest.mark.parametrize(
        ("error_code", "saved_phases", "stale_phase", "next_phase"),
        [
            ("ECONNRESET", ("test_author",), None, "test_review"),
            ("EAI_AGAIN", (), None, "test_author"),
            ("EAI_AGAIN", ("test_author",), "test_author", "test_author"),
            ("ECONNRESET", IMPLEMENTED, None, "local_verification"),
            ("ECONNRESET", (*IMPLEMENTED, "verification"), None, "local_verification"),
            ("ECONNRESET", (*IMPLEMENTED, "local_verification"), None, "verification"),
            (
                "ECONNRESET",
                (*IMPLEMENTED, "local_verification", "verification"),
                "local_verification",
                "local_verification",
            ),
            ("ECONNRESET", (*IMPLEMENTED, "local_verification", "verification"), None, "complete"),
        ],
    )
    def test_authorized_disconnect_starts_fresh_in_the_retained_checkout(
        self,
        run: Run,
        repo: Path,
        retained: tuple[Path, Path],
        envelope: Path,
        log: Path,
        connectivity: Path,
        error_code: str,
        saved_phases: tuple[str, ...],
        stale_phase: str | None,
        next_phase: str,
    ) -> None:
        worktree, receipt = retained
        data = json.loads(connectivity.read_text())
        connectivity.write_text(json.dumps(data | {"error_code": error_code}))
        pending = worktree / "test.pending"
        pending.write_bytes(b"staged\n")
        subprocess.run(["git", "-C", str(worktree), "add", pending.name], check=True, timeout=15)
        pending.write_bytes(b"unstaged\n")
        ignored = worktree / ".mz/phase-evidence"
        (repo / ".git/info/exclude").write_text(".mz/\n")
        ignored.write_bytes(b"local evidence\n")
        out = envelope.with_suffix(".json")
        for phase in saved_phases:
            artifact = ignored.with_name(f"{phase}.md")
            artifact.write_text(f"Completed {phase}.\n")
            request = envelope.with_name("phase-request.json")
            request.write_text(
                json.dumps(
                    {
                        "unit": "WU-1",
                        "phase": phase,
                        "worktree": str(worktree),
                        "inputs": [str(pending)],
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
                    str(envelope.with_name("dag.json")),
                    "--state",
                    str(worktree / ".mz/orchestrate/execution.json"),
                    "phase-save",
                    "--request",
                    str(request),
                ],
                check=True,
                capture_output=True,
                timeout=15,
            )
        if stale_phase is not None:
            ignored.with_name(f"{stale_phase}.md").write_text("Changed after phase save.\n")

        result = fields(
            run(
                "recover",
                repo,
                worktree,
                "mz-dev-pipe:build",
                envelope,
                out,
                env={"FAKE_RECOVERY_ENTRY": str(SCRIPT)},
            ).stdout
        )

        args = log.with_suffix(".args").read_text().splitlines()
        assert args[:3] == ["-p", "--output-format", "json"]
        assert {"-w", "--worktree", "-c", "--continue", "-r", "--resume"}.isdisjoint(args)
        assert log.with_suffix(".cwd").read_text().strip() == str(worktree)
        assert log.with_suffix(".stdin").read_bytes() == envelope.read_bytes()
        assert log.with_suffix(".connectivity").read_text() == str(connectivity)
        assert log.with_suffix(".envelope").read_text() == str(envelope)
        assert log.with_suffix(".phase").read_text().splitlines() == [f"phase={next_phase}"]
        if next_phase == "local_verification":
            state = json.loads((worktree / ".mz/orchestrate/execution.json").read_text())
            assert "WU-1:implementation" in state["phases"]
            assert "WU-1:verification" not in state["phases"]
        assert result == {"worktree": str(worktree), "worktree_branch": "orch/t/WU-1", "exit": "0"}
        assert not receipt.exists()
        assert pending.read_bytes() == b"unstaged\n"
        assert ignored.read_bytes() == b"local evidence\n"
        assert (
            subprocess.check_output(
                ["git", "-C", str(worktree), "show", ":test.pending"], timeout=15
            )
            == b"staged\n"
        )

    @pytest.mark.parametrize("marker", ["absent", "mismatched"])
    def test_worker_entry_refuses_unbound_launcher_marker(
        self, run: Run, retained: tuple[Path, Path], envelope: Path, connectivity: Path, marker: str
    ) -> None:
        worktree, _ = retained
        pending = worktree / "test.pending"
        pending.write_bytes(b"staged\n")
        subprocess.run(["git", "-C", str(worktree), "add", pending.name], check=True, timeout=15)
        pending.write_bytes(b"unstaged\n")
        wrong = envelope.with_name("copied-authorization.json")
        wrong.write_bytes(connectivity.read_bytes())
        result = run(
            "recovery-entry",
            code=1,
            cwd=worktree,
            env={
                "MZ_ORCHESTRATE_RECOVERY_ENVELOPE": str(envelope),
                "MZ_ORCHESTRATE_CONNECTIVITY_AUTHORIZATION": ""
                if marker == "absent"
                else str(wrong),
            },
        )

        assert "authorization" in result.stderr
        assert result.stdout == ""
        assert pending.read_bytes() == b"unstaged\n"
        assert (
            subprocess.check_output(
                ["git", "-C", str(worktree), "show", ":test.pending"], timeout=15
            )
            == b"staged\n"
        )
        assert not (worktree / ".mz/orchestrate/execution.json").exists()

    @pytest.mark.parametrize(
        "problem",
        [
            "absent",
            "missing-file",
            "both-kinds",
            "task",
            "unit",
            "repo",
            "worktree",
            "branch",
            "base_commit",
            "skill",
            "contract_sha256",
            "error_code",
            "launch_id",
            "account_fingerprint",
        ],
    )
    def test_rejects_invalid_connectivity_authorization(
        self,
        run: Run,
        repo: Path,
        retained: tuple[Path, Path],
        envelope: Path,
        log: Path,
        connectivity: Path,
        problem: str,
    ) -> None:
        worktree, receipt = retained
        line = f"connectivity-authorization: {connectivity}\n"
        if problem == "absent":
            envelope.write_text(envelope.read_text().replace(line, ""))
        elif problem == "missing-file":
            connectivity.unlink()
        elif problem == "both-kinds":
            receipt.write_text("{}\n")
            envelope.write_text(
                envelope.read_text().replace(line, f"{line}recovery-evidence: {receipt}\n")
            )
        else:
            data = json.loads(connectivity.read_text())
            value = "0" * 64 if problem.endswith(("sha256", "fingerprint")) else "other"
            connectivity.write_text(
                json.dumps(data | {problem: "" if problem == "launch_id" else value})
            )

        out = envelope.with_suffix(".json")
        result = run("recover", repo, worktree, "mz-dev-pipe:build", envelope, out, code=1)
        if problem == "absent":
            assert "recovery evidence" in result.stderr or "authorization" in result.stderr
        else:
            assert "authorization" in result.stderr
        assert not log.with_suffix(".args").exists()
        assert not out.exists()


UNIT_STATE = """schema_version: 2
Status: running
Phase: 3
PhaseName: implementation
worker_unit: .mz/orchestrate/units/WU-1.md
phase_complete: false
what_remains:
  - write the tests
  - run the review
"""


def write_state(worktree: Path, name: str, body: str) -> Path:
    path = worktree / ".mz" / "task" / name / "state.md"
    path.parent.mkdir(parents=True)
    path.write_text(body)
    return path


class TestProgress:
    @pytest.fixture
    def worktree(self, repo: Path) -> Path:
        (repo / "a.txt").write_text("a\n")
        (repo / ".gitignore").write_text(".mz/\n")
        subprocess.run([*GIT, "-C", str(repo), "add", "a.txt", ".gitignore"], check=True)
        subprocess.run([*GIT, "-C", str(repo), "commit", "-qm", "base"], check=True)
        return repo

    @pytest.fixture
    def base(self, worktree: Path) -> str:
        return subprocess.run(
            ["git", "-C", str(worktree), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def progress(self, run: Run, worktree: Path, base: str) -> dict[str, str]:
        lines = run("progress", worktree, base).stdout.splitlines()
        return dict(line.split(": ", 1) for line in lines)

    def test_reads_the_skill_state_that_names_a_worker_unit(
        self, run: Run, worktree: Path, base: str
    ) -> None:
        state = write_state(worktree, "2026_11_25_build_wu_1", UNIT_STATE)
        # The worker's own state has no worker_unit line and must not be picked.
        write_state(worktree, "2026_11_25_orchestrate_worker_wu_1", "Status: running\nPhase: x\n")
        os.utime(state, (1, 1))

        got = self.progress(run, worktree, base)

        assert got["state"] == str(state)
        assert got["phase"] == "3 implementation"
        assert got["what_remains"] == "write the tests; run the review"
        assert int(got["state_age"]) > 1_000_000

    def test_a_worktree_without_a_unit_state_reports_none(
        self, run: Run, worktree: Path, base: str
    ) -> None:
        write_state(worktree, "2026_11_25_orchestrate_worker_wu_1", "Status: running\n")

        got = self.progress(run, worktree, base)

        assert got == {"state": "none", "changed": "0", "last_commit": "none"}

    def test_counts_changed_files(self, run: Run, worktree: Path, base: str) -> None:
        (worktree / "a.txt").write_text("edited\n")
        (worktree / "b.txt").write_text("new\n")

        assert self.progress(run, worktree, base)["changed"] == "2"

    def test_names_the_head_commit_once_it_moves_past_the_base(
        self, run: Run, worktree: Path, base: str
    ) -> None:
        (worktree / "a.txt").write_text("edited\n")
        subprocess.run([*GIT, "-C", str(worktree), "commit", "-qam", "unit: edit a"], check=True)

        last = self.progress(run, worktree, base)["last_commit"]

        assert last.split(" ", 1)[1] == "unit: edit a"

    def test_a_missing_worktree_fails_loudly(self, run: Run, tmp_path: Path) -> None:
        result = run("progress", tmp_path / "gone", "abc", code=1)

        assert "no worktree at" in result.stderr
