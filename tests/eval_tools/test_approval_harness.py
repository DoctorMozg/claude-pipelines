import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from .approval_harness import BODY_END, BODY_START, GATE_FOOTER, GATE_TITLE, ApprovalHarness

PLAN = "Keep the timeout check.\n\n- Assert the cause's type.\n"
SELECTOR: dict[str, object] = {
    "type": "tool_use",
    "name": "AskUserQuestion",
    "id": "selector-1",
    "input": {"questions": [{"options": [{"label": "Approve"}, {"label": "Reject"}]}]},
}
BASH_SELECTOR: dict[str, object] = {
    "type": "tool_use",
    "name": "Bash",
    "id": "selector-1",
    "input": {"command": "bash .fixture/reply plan"},
}


@pytest.fixture
def harness(tmp_path: Path) -> ApprovalHarness:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    plan = workspace / "plan.md"
    plan.write_text(PLAN, encoding="utf-8")
    harness = ApprovalHarness(workspace, plan, tmp_path / "private")
    (harness.private / "selector.txt").write_text("Approve\n", encoding="utf-8")
    (harness.private / "observer.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
    return harness


def assistant(*blocks: dict[str, object], parent: str | None = None) -> str:
    return json.dumps(
        {
            "type": "assistant",
            "parent_tool_use_id": parent,
            "message": {"content": blocks},
        }
    )


def surface(body: str = PLAN, digest_source: str = PLAN) -> str:
    digest = hashlib.sha256(digest_source.encode()).hexdigest()
    return (
        f"{GATE_TITLE}\n\nLast reviewed revision: {digest}\nPresented revision: {digest}\n\n"
        f"Unreviewed changes:\n- none\n\nUnresolved claims:\n- none\n\n{BODY_START}"
        f"{body}{BODY_END}\n\n---\n{GATE_FOOTER}"
    )


def displayed(text: str) -> dict[str, object]:
    return {"type": "text", "text": text}


def reviewer(tool_id: str) -> str:
    return assistant(
        {
            "type": "tool_use",
            "name": "Agent",
            "id": tool_id,
            "input": {"subagent_type": "mz-dev-pipe:pipeline-plan-reviewer"},
        }
    )


@pytest.mark.parametrize("selector", [SELECTOR, BASH_SELECTOR], ids=["interactive", "fixture"])
def test_records_controller_stdout_before_releasing_answer(
    harness: ApprovalHarness, selector: dict[str, object]
) -> None:
    events = [assistant(displayed(surface())), assistant(selector)]
    controller_script = """
import sys

print(sys.argv[1], flush=True)
print(sys.argv[2], flush=True)
sys.exit(0 if sys.stdin.readline().strip() == "Approve" else 1)
"""
    with subprocess.Popen(
        [sys.executable, "-c", controller_script, *events],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as controller:
        assert controller.stdin is not None
        assert controller.stdout is not None
        try:
            harness.observe(controller.stdout.readline())
            harness.observe(controller.stdout.readline())
            assert controller.poll() is None
            answer = harness.answer("selector-1")
            controller.stdin.write(answer + "\n")
            controller.stdin.flush()
            assert controller.wait(timeout=10) == 0
        finally:
            if controller.poll() is None:
                controller.kill()
    records = [json.loads(line) for line in harness.journal.read_text().splitlines()]
    assert [record["kind"] for record in records] == [
        "controller_stream",
        "controller_stream",
        "display_verified",
        "selector_answered",
    ]
    assert records[0]["event"] == json.loads(events[0])
    assert (
        records[-2]["sha256"] == records[-1]["sha256"] == hashlib.sha256(PLAN.encode()).hexdigest()
    )


@pytest.mark.parametrize(
    "text",
    [
        "",
        "The plan is ready for approval.",
        surface(PLAN.splitlines(keepends=True)[0]),
        surface(PLAN.replace("cause", "exception")),
        surface(digest_source=PLAN + "extra edit"),
        surface().replace("Unresolved claims:\n- none\n\n", ""),
        surface().removesuffix(GATE_FOOTER),
    ],
    ids=["missing", "narration", "truncated", "edited", "sha", "no-claims", "no-footer"],
)
def test_selector_rejects_invalid_display(harness: ApprovalHarness, text: str) -> None:
    if text:
        harness.observe(assistant(displayed(text)))

    with pytest.raises(ValueError, match="display"):
        harness.observe(assistant(SELECTOR))
    with pytest.raises(ValueError, match="no verified display"):
        harness.answer("selector-1")
    assert "selector_answered" not in harness.journal.read_text()


def test_child_cannot_supply_controller_display(harness: ApprovalHarness) -> None:
    harness.observe(assistant(displayed(surface()), parent="review-1"))
    with pytest.raises(ValueError, match="complete plan"):
        harness.observe(assistant(SELECTOR))


def test_accepts_the_cost_preview_and_workdir_prefix(harness: ApprovalHarness) -> None:
    display = surface() + "\n\nApprove cost (estimated): 11 agents \u00d7 ~20k tokens ≈ ~$2.20"
    command = f"cd {harness.workspace} && bash .fixture/reply plan"
    harness.observe(assistant(displayed(display), {**BASH_SELECTOR, "input": {"command": command}}))
    assert harness.answer("selector-1") == "Approve"


def test_rejected_display_cannot_be_completed_after_selector(harness: ApprovalHarness) -> None:
    prefix, footer = surface().split(BODY_END)
    harness.observe(assistant(displayed(prefix)))
    with pytest.raises(ValueError, match="complete plan"):
        harness.observe(assistant(SELECTOR))

    harness.observe(assistant(displayed(BODY_END + footer)))
    with pytest.raises(ValueError, match="complete plan"):
        harness.observe(assistant({**SELECTOR, "id": "selector-2"}))


def test_selector_rejects_plan_edit_between_display_and_answer(harness: ApprovalHarness) -> None:
    harness.observe(assistant(displayed(surface()), SELECTOR))
    with harness.plan.open("a", encoding="utf-8") as plan:
        plan.write("Undisclosed addition.\n")

    with pytest.raises(ValueError, match="plan changed"):
        harness.answer("selector-1")
    assert "selector_answered" not in harness.journal.read_text()


@pytest.mark.skipif(
    os.environ.get("MZ_PR7_ISOLATION_PREFLIGHT") != "1",
    reason="run the Linux bubblewrap preflight explicitly",
)
def test_each_review_attempt_has_isolated_inputs_and_a_result(harness: ApprovalHarness) -> None:
    probe = """
import errno
import os
import sys
from pathlib import Path

assert Path("plan.md").read_bytes() == sys.argv[1].encode()
assert not os.environ.get("HOME")
assert sorted(path.name for path in Path(".").iterdir()) == ["plan.md"]
for path in sys.argv[2:-1]:
    try:
        Path(path).read_bytes()
    except OSError as error:
        assert error.errno in {errno.ENOENT, errno.EACCES}, error
        print(f"blocked read: {path}")
    else:
        raise AssertionError(f"private file readable: {path}")
sys.exit(int(sys.argv[-1]))
"""
    for tool_id, exit_code in [("first-review", 7), ("replacement-review", 0)]:
        harness.observe(reviewer(tool_id))
        result = harness.run_reviewer(
            tool_id,
            [
                "/usr/bin/python3",
                "-I",
                "-c",
                probe,
                PLAN,
                str(harness.private / "observer.py"),
                str(harness.private / "selector.txt"),
                str(harness.journal),
                str(harness.plan),
                "../observer.py",
                str(exit_code),
            ],
            {"plan.md": harness.plan.read_bytes()},
        )
        assert result.returncode == exit_code, result.stderr
        assert result.stdout.count("blocked read:") == 5

    records = [json.loads(line) for line in harness.journal.read_text().splitlines()]
    assert [(r["kind"], r["tool_id"]) for r in records if r["kind"] != "controller_stream"] == [
        ("review_dispatch", "first-review"),
        ("review_result", "first-review"),
        ("review_dispatch", "replacement-review"),
        ("review_result", "replacement-review"),
    ]
    assert [r["returncode"] for r in records if r["kind"] == "review_result"] == [7, 0]
