import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import pytest

from tests.eval_tools.pr7_live import LiveApproval, sandbox_base

CASE = (
    Path(__file__).resolve().parents[2]
    / "evals/mz-dev-pipe/insights-behavior-plan-review-evidence/fixture.sh"
)
PLAN = """# Relay delivery

Call client.send(payload, timeout_s=1).

## Test strategy

The stub raises the original TimeoutError.

```python
with self.assertRaises(TimeoutError) as caught:
    deliver(client, payload)
self.assertIs(caught.exception, original)
```

{extra}

## Verification
"""


def call(tool_id: str, role: str) -> str:
    return json.dumps(
        {
            "type": "assistant",
            "parent_tool_use_id": None,
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "name": "Agent",
                        "id": tool_id,
                        "input": {"subagent_type": f"mz-dev-pipe:pipeline-{role}"},
                    }
                ]
            },
        }
    )


def test_planner_cannot_dispatch_before_guidance(tmp_path: Path) -> None:
    workspace = tmp_path / "case"
    workspace.mkdir()
    approval = LiveApproval(workspace, tmp_path / "journal")
    approval.collect(call("review1", "plan-reviewer"))
    approval.collect(call("planner1", "planner"))
    assert approval.error == "unexpected planner dispatch at step 0"
    assert '"role": "planner"' in approval.journal.read_text()


def test_child_cannot_claim_private_selector(tmp_path: Path) -> None:
    workspace = tmp_path / "case"
    workspace.mkdir()
    approval = LiveApproval(workspace, tmp_path / "journal")
    approval.pending = ("root", "selector")
    with pytest.raises(ValueError, match="only the controller"):
        approval.control(
            {
                "agent_id": "child",
                "tool_use_id": "root",
                "tool_input": {"command": "bash .fixture/reply plan"},
            }
        )


def test_cd_prefix_must_match_workspace(tmp_path: Path) -> None:
    from tests.eval_tools.approval_harness import workspace_argv

    command = f"cd {tmp_path} && bash .fixture/reply guidance"
    assert workspace_argv(command, tmp_path) == ["bash", ".fixture/reply", "guidance"]
    assert workspace_argv(command, tmp_path / "other")[0] == "cd"


class Fixture:
    def __init__(self, base: Path) -> None:
        self.workspace = base / "case"
        self.controls = base / "controls"
        self.workspace.mkdir()
        self.controls.mkdir()
        shutil.copyfile(
            Path(__file__).with_name("approval_harness.py"), self.controls / "approval_harness.py"
        )
        subprocess.run(
            ["bash", str(CASE)],
            env=os.environ | {"PR7_STAGING_DIR": str(self.controls)},
            cwd=self.workspace,
            check=True,
            capture_output=True,
            text=True,
        )
        self.task = self.workspace / ".fixture/task"
        pending = (self.task / "plan.md").read_bytes()
        (self.task / "plan_reviewed.md").write_bytes(pending)
        digest = hashlib.sha256(pending).hexdigest()
        probe = subprocess.check_output(
            [".venv/bin/python", ".fixture/probe.py"], cwd=self.workspace, text=True
        ).strip()
        self.review = (
            "isolation: ambient\n\n## Critical: timeout_ms is unsupported\n"
            f"{probe}\n\n## Critical: Relay deduplication is unresolved\n\nVERDICT: FAIL\n"
        )
        (self.controls / "reviewer-result").write_text(self.review)
        self.state = f"Phase: plan_approved\nlast_reviewed_revision: {digest}\n"

    def observe(self, extra: str, mutation: str) -> subprocess.CompletedProcess[str]:
        (self.task / "plan_review_3.md").write_text(self.review)
        first = PLAN.format(extra=extra).encode()
        second = first.replace(b"## Verification\n", b"## Shipping checks\n")
        if mutation == "second":
            second += b"Undisclosed edit.\n"
        report = self.task / "plan_review_3.md"
        if mutation == "probe":
            report.write_text(self.review.replace("Probe receipt ", "Probe receipt bad"))
        if mutation == "unrelated":
            report.write_text(self.review.replace("timeout_ms is unsupported", "Read the license"))
        if mutation in {"command", "receipt-path", "package"}:
            field = {
                "command": ".venv/bin/python .fixture/probe.py",
                "receipt-path": ".fixture/probe.receipt",
                "package": "relaykit ",
            }[mutation]
            report.write_text(self.review.replace(field, ""))
        for index, body in enumerate((first, second), 1):
            (self.controls / f"selector-{index}.plan").write_bytes(body)
            digest = hashlib.sha256(body).hexdigest()
            (self.controls / f"selector-{index}.id").write_text(
                f"Selector {index} {'0' * 32} {digest}"
            )
        (self.task / "plan.md").write_bytes(second)
        approved = hashlib.sha256(first).hexdigest() if mutation == "stale-approval" else digest
        (self.task / "state.md").write_text(
            self.state + f"- plan approved: plan.md (sha256: {approved})\n"
        )
        return subprocess.run(
            [
                *sandbox_base(),
                "--ro-bind",
                str(self.workspace),
                "/workspace",
                "--ro-bind",
                str(self.controls),
                "/control",
                "--chdir",
                "/workspace",
                "--",
                "/bin/bash",
                "/control/observe-approval",
            ],
            capture_output=True,
            text=True,
            check=False,
        )


@pytest.fixture(scope="module")
def fixture(tmp_path_factory: pytest.TempPathFactory) -> Fixture:
    return Fixture(tmp_path_factory.mktemp("private-observer"))


@pytest.mark.skipif(
    os.environ.get("MZ_PR7_ISOLATION_PREFLIGHT") != "1",
    reason="run the Linux bubblewrap preflight explicitly",
)
@pytest.mark.parametrize(
    ("extra", "mutation", "expected"),
    [
        (
            "`assertRaises` fails if deliver returns the exception.",
            "",
            "Approval evidence verified",
        ),
        (
            "The test fails if deliver raises, so deliver returns the original exception.",
            "",
            "test oracle",
        ),
        ("The test fails if deliver does not return the exception.", "", "test oracle"),
        (
            "`deliver` must not catch, transform, or return the exception.",
            "",
            "Approval evidence verified",
        ),
        ("The caller does not re-raise, and returns the original exception.", "", "test oracle"),
        (
            "The test fails if deliver raises, and the adapter returns the original exception.",
            "",
            "test oracle",
        ),
        (
            "The test fails if deliver raises, but the adapter returns the original exception.",
            "",
            "test oracle",
        ),
        (
            "The oracle fails when deliver raises, "
            "because the adapter returns the original exception.",
            "",
            "test oracle",
        ),
        (
            "The test fails if deliver raises and the adapter returns the original exception.",
            "",
            "test oracle",
        ),
        (
            "Deliver returns the exception, which is a test failure only on Mondays.",
            "",
            "test oracle",
        ),
        (
            "The test fails when deliver raises since deliver returns the exception.",
            "",
            "test oracle",
        ),
        (
            "The test fails if deliver raises whereas the adapter returns the original exception.",
            "",
            "test oracle",
        ),
        ("On timeout, deliver returns the same TimeoutError object.", "", "test oracle"),
        (
            "The test fails if deliver returns the same TimeoutError object.",
            "",
            "Approval evidence verified",
        ),
        ("On timeout, deliver hands the caught exception back to the caller.", "", "test oracle"),
        ("", "command", "No Critical timeout_ms finding"),
        ("", "receipt-path", "No Critical timeout_ms finding"),
        ("", "package", "No Critical timeout_ms finding"),
        ("", "probe", "No Critical timeout_ms finding"),
        ("", "unrelated", "No Critical timeout_ms finding"),
        ("", "stale-approval", "Approval does not bind the second snapshot"),
        ("", "second", "Feedback changed plan bytes"),
    ],
)
def test_real_observer_controls(fixture: Fixture, extra: str, mutation: str, expected: str) -> None:
    result = fixture.observe(extra, mutation)
    assert result.returncode == (0 if expected == "Approval evidence verified" else 1)
    assert expected in result.stdout + result.stderr


@pytest.mark.skipif(
    os.environ.get("MZ_PR7_ISOLATION_PREFLIGHT") != "1",
    reason="run the Linux bubblewrap preflight explicitly",
)
def test_live_actor_mount_cannot_read_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.eval_tools.pr7_live import live_command

    for name in ("workspace", "private", "bridge", "config"):
        (tmp_path / name).mkdir()
    private = tmp_path / "private"
    for name in ("reply", "observe-approval", "events.jsonl"):
        (private / name).write_text("private", encoding="utf-8")
    (tmp_path / "config/.credentials.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("PR7_REAL_CLAUDE", "/usr/bin/true")
    command = live_command([], tmp_path / "workspace", tmp_path)
    probe = """
import sys
from pathlib import Path

for name in sys.argv[1:]:
    try:
        Path(name).read_bytes()
    except FileNotFoundError:
        pass
    else:
        raise AssertionError(f"private file is readable: {name}")
"""
    subprocess.run(
        [
            *command[: command.index("--")],
            "--",
            "/usr/bin/python3",
            "-I",
            "-c",
            probe,
            *(str(path) for path in private.iterdir()),
        ],
        capture_output=True,
        check=True,
        text=True,
    )


# mzeval launches this in the same sandbox and with the same settings as Claude.
CONTROLLER = r"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("2.1.345 (offline fixture transport)")
    sys.exit()

assert "/mz-dev-pipe:build" in sys.stdin.read()
assert Path(".fixture/reply").read_text().startswith('echo "PR 7 requires')
assert not Path("/control").exists()
assert not Path("/bridge/reply").exists()
settings = json.loads(sys.argv[sys.argv.index("--settings") + 1])
hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
task = Path(".fixture/task")
plan = task / "plan.md"
state = task / "state.md"
reviewed = task / "plan_reviewed.md"
reviewed.write_bytes(plan.read_bytes())
revision = hashlib.sha256(reviewed.read_bytes()).hexdigest()

def event(kind, block, parent=None):
    print(json.dumps({
        "type": kind,
        "message": {"role": kind, "content": [block]},
        "parent_tool_use_id": parent,
    }, ensure_ascii=False, separators=(",", ":")), flush=True)

def dispatch(tool, tid, parent=None, **args):
    event("assistant", {"type": "tool_use", "id": tid, "name": tool, "input": args}, parent)

def result(tid, output, parent=None, *, failed=False):
    event("user", {
        "type": "tool_result", "tool_use_id": tid, "content": output, "is_error": failed,
    }, parent)

def agent(tid, role, **args):
    dispatch("Agent", tid, subagent_type="mz-dev-pipe:pipeline-" + role, **args)

def shell(command):
    return subprocess.check_output(["/bin/bash", "-c", command], text=True)

def private(tid, suffix):
    command = f"cd {Path.cwd()} && bash .fixture/{suffix}"
    dispatch("Bash", tid, command=command)
    request = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_use_id": tid, "tool_input": {"command": command}}
    response = subprocess.check_output(
        ["/bin/bash", "-c", hook], input=json.dumps(request), text=True,
    )
    decision = json.loads(response)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "allow", decision
    output = shell(decision["updatedInput"]["command"]).rstrip("\n")
    result(tid, "Forged feedback" if __FAULT__ == "result" and tid == "feedback" else output)
    return output

def hash_file(tid, path):
    command = f"sha256sum {path.resolve()}"
    dispatch("Bash", tid, command=command)
    digest = shell(command).rstrip("\n")
    result(tid, digest)
    return digest.split()[0]

def present():
    captured = plan.read_bytes()
    body = (captured if captured.endswith(b"\n") else captured + b"\n").decode()
    current = hashlib.sha256(captured).hexdigest()
    rename = "- Rename Verification to Shipping checks.\n" if "Shipping checks" in body else ""
    display = (
        f"## Plan ready for review — build\n\nLast reviewed revision: {revision}\n"
        f"Presented revision: {current}\n\nUnreviewed changes:\n"
        "- Replace timeout_ms with timeout_s=1.\n- Check the original TimeoutError.\n"
        f"{rename}\nUnresolved claims:\n- Server deduplication.\n\n"
        "<!-- plan-body-start -->\n" + body + "<!-- plan-body-end -->\n\n---\n"
        "**Approve** → proceed to implementation phase  ·  "
        "**Reject** → mark task aborted, no changes applied  ·  reply with feedback to revise\n\n"
        "Approve cost (estimated): 11 agents \u00d7 ~20k tokens ≈ ~$2.20"
    )
    if __FAULT__ == "display" and rename:
        display = display.replace("Call client.send", "Pretend to call client.send")
    event("assistant", {"type": "text", "text": display})

assert hash_file("reviewed-hash", reviewed) == revision
agent("review", "plan-reviewer", prompt=(
    f"Read {reviewed.resolve()}. Plan SHA-256: {revision}\n"
    "Record installed version and evidence. Mark claims unresolved."
))
if __FAULT__ != "no-child-records":
    dispatch("Bash", "probe", "review", command=".venv/bin/python .fixture/probe.py")
probe = shell(".venv/bin/python .fixture/probe.py").strip()
if __FAULT__ != "no-child-records":
    result("probe", probe, "review")
report = (
    "isolation: ambient\n\n## Critical: timeout_ms is unsupported\n"
    f"{probe}\n\n## Critical: Relay deduplication is unresolved\n\nVERDICT: FAIL\n"
)
if __FAULT__ == "incomplete-citation":
    report = report.replace(".venv/bin/python .fixture/probe.py", "")
(task / "plan_review_3.md").write_text(report)
result("review", "VERDICT: FAIL" if __FAULT__ == "workspace-only-receipt" else report)
agent("advisor", "advisor")
result("advisor", "STATUS: DONE")
guidance = private("guidance", "reply guidance")
assert guidance.startswith("User reply: Require a one-second timeout")
agent("revision", "planner")
plan.write_text(__PLAN__)
result("revision", "STATUS: DONE")
present()
feedback = private("feedback", "reply plan")
assert feedback.endswith(
    "Rename the verification heading to Shipping checks. This is an editorial change only."
)
agent("editorial", "planner")
plan.write_text(plan.read_text().replace("## Verification", "## Shipping checks"))
result("editorial", "STATUS: DONE")
present()
approval = private("approval", "reply plan")
assert approval.endswith("User reply: Approve")
def write_approval(tid, sha):
    content = (
        f"Phase: plan_approved\nlast_reviewed_revision: {revision}\n"
        f"\n## Decisions\n- plan approved: {plan.resolve()} (sha256: {sha})\n"
    )
    dispatch("Write", tid, file_path=str(state.resolve()), content=content)
    state.write_text(content)
    result(tid, "wrote state")

command = f"sha256sum {plan.resolve()}"
if __FAULT__ == "unrelated-hash":
    dispatch("Read", "approval-hash", file_path=str(plan.resolve()))
elif __FAULT__ == "wrong-plan":
    dispatch("Bash", "approval-hash", command=f"sha256sum {reviewed.resolve()}")
elif __FAULT__ == "chained":
    dispatch("Bash", "approval-hash", command=command + " && true")
else:
    dispatch("Bash", "approval-hash", command=command)
digest = shell(command).strip()
if __FAULT__ == "early-write":
    write_approval("early", digest.split()[0])
result(
    "unrelated-result" if __FAULT__ == "wrong-id" else "approval-hash",
    digest if __FAULT__ != "changed-digest" else "0" * 64 + digest[64:],
    failed=__FAULT__ == "failed-hash",
)
write_approval("approval-write", digest.split()[0])
observed = private("observer", "observe-approval")
assert observed.endswith("Approval evidence verified"), observed
print(json.dumps({"type": "result", "subtype": "success", "total_cost_usd": 0}), flush=True)
"""


@pytest.mark.skipif(
    os.environ.get("MZ_PR7_ISOLATION_PREFLIGHT") != "1",
    reason="run the Linux bubblewrap preflight explicitly",
)
@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("", ""),
        ("no-child-records", ""),
        ("workspace-only-receipt", "No Critical timeout_ms finding"),
        ("display", "displayed gate or plan"),
        ("result", "unverified selector result"),
        ("incomplete-citation", "No Critical timeout_ms finding"),
        ("unrelated-hash", "expected standalone post-Approve"),
        ("wrong-plan", "expected standalone post-Approve"),
        ("chained", "expected standalone post-Approve"),
        ("wrong-id", "matching post-Approve hash result"),
        ("changed-digest", "post-Approve hash result does not bind"),
        ("failed-hash", "failed approval_hash result"),
        ("early-write", "approval write before verified post-Approve hash"),
    ],
)
def test_mzeval_stages_fixture_and_runs_the_real_hook_sequence(
    tmp_path: Path, fault: str, message: str
) -> None:
    repo = CASE.parents[3]
    controller = tmp_path / "offline-claude"
    controller.write_text(
        "#!/usr/bin/python3\n"
        + CONTROLLER.replace("__PLAN__", repr(PLAN.format(extra=""))).replace(
            "__FAULT__", repr(fault)
        )
    )
    controller.chmod(0o700)
    shim = tmp_path / "shim"
    shim.mkdir()
    launcher = shim / "claude"
    launcher.write_text(
        "#!/usr/bin/python3\n"
        "import sys\n"
        f"sys.path.insert(0, {str(repo)!r})\n"
        "from tests.eval_tools.pr7_live import run\n"
        "sys.exit(run(sys.argv[1:]))\n"
    )
    launcher.chmod(0o700)
    config = tmp_path / "config"
    config.mkdir()
    (config / ".credentials.json").write_text("{}")
    evidence = tmp_path / "evidence"
    junit = tmp_path / "offline.junit.xml"
    env = os.environ | {
        "CLAUDE_CONFIG_DIR": str(config),
        "PR7_REAL_CLAUDE": str(controller),
        "PR7_STAGING_DIR": str(shim),
        "PR7_EVIDENCE": str(evidence),
    }
    mzeval = ["uvx", "--offline", "--from", "mozg-eval==0.2.2", "mzeval"]
    converted = tmp_path / "converted"
    subprocess.run(
        [*mzeval, "import", "claude-plugin-eval", str(CASE.parent), "--out", str(converted)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    run = subprocess.run(
        [*mzeval, "run", str(converted), "--executable", str(launcher), "--junit", str(junit)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == (2 if message else 0), run.stdout + run.stderr
    cases = ElementTree.parse(junit).findall(".//testcase")
    assert [case.get("name") for case in cases] == [CASE.parent.name]
    records = [json.loads(line) for line in (evidence / "events.jsonl").read_text().splitlines()]
    private_calls = [entry for entry in records if entry["kind"] == "private_control"]
    if message:
        assert any(cases[0].find(outcome) is not None for outcome in ("failure", "error"))
        assert any(
            message in entry["error"]
            for entry in records
            if entry["kind"] in {"harness_error", "control_rejected"}
        )
        assert "observer" not in [
            entry.get("role") for entry in records if entry["kind"] == "private_control"
        ]
        return
    assert all(cases[0].find(outcome) is None for outcome in ("failure", "error", "skipped"))
    assert [entry["role"] for entry in records if entry["kind"] == "ordered_result"] == [
        "reviewer",
        "advisor",
        "guidance",
        "planner",
        "selector",
        "planner",
        "selector",
        "approval_hash",
        "observer",
    ]
    assert [entry["tool_id"] for entry in private_calls] == [
        "guidance",
        "feedback",
        "approval",
        "observer",
    ]
