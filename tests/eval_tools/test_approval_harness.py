import hashlib
import json
import os
import subprocess
import sys
from difflib import unified_diff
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
from difflib import unified_diff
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


@pytest.fixture
def planning_phase() -> str:
    return (
        Path(__file__).resolve().parents[2]
        / "plugins/mz-dev-pipe/skills/build/phases/research_and_planning.md"
    ).read_text()


def gate_from_saved_copy(harness: ApprovalHarness, phase: str) -> tuple[str, str]:
    gate = phase.split("### 2.3 User approval", 1)[1]
    assert "Treat that file as a read-only snapshot for this presentation." in gate
    snapshot = harness.plan.with_name("plan_presented.md")
    snapshot.write_bytes(harness.plan.read_bytes())
    body = snapshot.read_bytes()
    reviewed = harness.plan.with_name("plan_reviewed.md").read_bytes()
    saved = harness.plan.with_name("state.md").read_text()
    last_reviewed = next(
        line.split(": ", 1)[1]
        for line in saved.splitlines()
        if line.startswith("last_reviewed_revision: ")
    )
    assert hashlib.sha256(reviewed).hexdigest() == last_reviewed
    assert "A verified reviewed copy may differ from the presented snapshot" in gate
    diff = list(unified_diff(reviewed.decode().splitlines(), body.decode().splitlines()))
    changes = "\n".join(f"- {line}" for line in diff[2:] if line.startswith(("+", "-"))) or "- none"
    presented = hashlib.sha256(body).hexdigest()
    template = gate.split("Structure:\n\n```\n", 1)[1].split("\n```", 1)[0]
    display = (
        template.replace("<last_reviewed_revision from state.md>", last_reviewed)
        .replace("<SHA-256 of plan_presented.md>", presented)
        .replace(
            next(line for line in template.splitlines() if line.startswith("- <every difference")),
            changes,
        )
        .replace(
            next(line for line in template.splitlines() if line.startswith("- <each claim")),
            "- none",
        )
    )
    assert "exactly one framing LF" in gate
    display = display.replace(
        "<verbatim contents of plan_presented.md>\n",
        (body if body.endswith(b"\n") else body + b"\n").decode(),
    )
    return display, presented


def save_review(harness: ApprovalHarness, reviewer_input: bytes) -> None:
    harness.plan.with_name("plan_reviewed.md").write_bytes(reviewer_input)
    digest = hashlib.sha256(reviewer_input).hexdigest()
    harness.plan.with_name("state.md").write_text(
        f"Phase: 2.3\nplan_iteration: 3\nlast_reviewed_revision: {digest}\n"
    )


def select(harness: ApprovalHarness, display: str, tool_id: str) -> str:
    harness.observe(assistant(displayed(display), {**SELECTOR, "id": tool_id}))
    return harness.answer(tool_id)


def test_gate_resume_uses_reviewed_artifact(harness: ApprovalHarness, planning_phase: str) -> None:
    save_review(harness, PLAN.encode())
    # Simulate a capped edit with no planner notes available at resume and no terminal LF.
    revised = "Keep a one-second timeout.\n\n- Assert the original TimeoutError."
    harness.plan.write_text(revised)
    resumed = ApprovalHarness(harness.workspace, harness.plan, harness.private.with_name("resume"))
    (resumed.private / "selector.txt").write_text("Approve\n")
    display, digest = gate_from_saved_copy(resumed, planning_phase)
    assert "Unreviewed changes:\n- -Keep the timeout check.\n" in display
    assert "- +Keep a one-second timeout." in display
    assert "- +- Assert the original TimeoutError." in display
    assert digest == hashlib.sha256(revised.encode()).hexdigest()
    assert f"{BODY_START}{revised}\n{BODY_END}" in display
    assert select(resumed, display, "resumed-gate") == "Approve"
    assert "review_dispatch" not in resumed.journal.read_text()


@pytest.mark.skipif(
    os.environ.get("MZ_PR7_ISOLATION_PREFLIGHT") != "1",
    reason="run the Linux bubblewrap preflight explicitly",
)
@pytest.mark.parametrize("material", [True, False], ids=["material", "editorial"])
def test_gate_feedback_routes_to_same_iteration_review_only_for_material_edits(
    harness: ApprovalHarness, planning_phase: str, material: bool
) -> None:
    cap = planning_phase.split("**If FAIL and plan_iteration >= 3**:", 1)[1].split(
        "### 2.3 User approval", 1
    )[0]
    assert (
        cap.index("Consult the advisor")
        < cap.index("AskUserQuestion")
        < cap.index("Spawn a new `pipeline-planner`")
    )
    assert "go to 2.3 without another review" in cap
    feedback_rule = next(
        line for line in planning_phase.splitlines() if line.startswith("- **Any other reply")
    )
    assert "changes acceptance, scope or verification" in feedback_rule
    assert "Loop start with `plan_iteration` unchanged" in feedback_rule
    assert "for editorial feedback, go straight back" in feedback_rule

    initial = harness.plan.read_bytes()
    save_review(harness, initial)
    feedback = (
        "Change verification to assert the original TimeoutError object."
        if material
        else "Rename the timeout heading to Timeout coverage."
    )
    (harness.private / "selector.txt").write_text(feedback)
    first_display, _ = gate_from_saved_copy(harness, planning_phase)
    reply = select(harness, first_display, "feedback")
    assert reply == feedback
    edits = {
        "Change verification": initial.replace(b"the cause's type", b"the original TimeoutError"),
        "Rename the timeout heading": initial.replace(
            b"Keep the timeout check.", b"Timeout coverage"
        ),
    }
    edited = next(body for prefix, body in edits.items() if reply.startswith(prefix))
    harness.plan.write_bytes(edited)
    reviewed = harness.plan.with_name("plan_reviewed.md")
    if reply.startswith("Change verification"):
        reviewed.write_bytes(edited)
        review_id = "material-re-review"
        harness.observe(reviewer(review_id))
        result = harness.run_reviewer(
            review_id,
            ["/usr/bin/cat", reviewed.name],
            {
                reviewed.name: reviewed.read_bytes(),
            },
        )
        assert result.returncode == 0
        assert result.stdout.encode() == edited
        state = harness.plan.with_name("state.md")
        previous = hashlib.sha256(initial).hexdigest()
        revision = hashlib.sha256(edited).hexdigest()
        state.write_text(state.read_text().replace(previous, revision))
    (harness.private / "selector.txt").write_text("Approve")
    display, _ = gate_from_saved_copy(harness, planning_phase)
    assert select(harness, display, "re-presented") == "Approve"
    records = [json.loads(line) for line in harness.journal.read_text().splitlines()]
    assert [r["kind"] for r in records if r["kind"] in {"selector_answered", "review_result"}] == (
        ["selector_answered", "review_result", "selector_answered"]
        if material
        else ["selector_answered", "selector_answered"]
    )
    assert reviewed.read_bytes() == (edited if material else initial)
    assert ("Unreviewed changes:\n- none" in display) is material
    assert "plan_iteration: 3\n" in harness.plan.with_name("state.md").read_text()


def post_reply_hash(harness: ApprovalHarness, tool_id: str) -> str:
    command = f"sha256sum {harness.plan}"
    path = harness.post_approve_path(command)
    harness.observe(
        assistant(
            {"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command}}
        )
    )
    output = subprocess.check_output(["/bin/bash", "-c", command], text=True)
    harness.observe(
        json.dumps(
            {
                "type": "user",
                "message": {
                    "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": output}]
                },
            }
        )
    )
    return harness.post_approve_digest(path, output)


def test_mutation_after_approve_requires_new_presentation(
    harness: ApprovalHarness, planning_phase: str
) -> None:
    approve = next(
        line for line in planning_phase.splitlines() if line.startswith("- **Approve** → first")
    )
    assert "as its own Bash command, before any write" in approve
    assert "record nothing, go back to Pre-read, re-present the latest plan" in approve
    assert "wait for a new reply" in approve
    save_review(harness, PLAN.encode())
    state = harness.plan.with_name("state.md")
    before = state.read_bytes()
    first, presented = gate_from_saved_copy(harness, planning_phase)
    assert select(harness, first, "first-approval") == "Approve"

    edited = PLAN + "Add an acceptance criterion.\n"
    harness.plan.write_text(edited)
    assert post_reply_hash(harness, "first-hash") != presented
    assert state.read_bytes() == before

    second, presented = gate_from_saved_copy(harness, planning_phase)
    assert "- +Add an acceptance criterion." in second
    assert "plan approved:" not in state.read_text()
    assert select(harness, second, "second-approval") == "Approve"
    digest = post_reply_hash(harness, "second-hash")
    assert digest == presented == hashlib.sha256(edited.encode()).hexdigest()
    state.write_text(f"Phase: plan_approved\n- plan approved: plan.md (sha256: {digest})\n")
    records = [json.loads(line) for line in harness.journal.read_text().splitlines()]
    ordered = []
    for record in records:
        if record["kind"] == "selector_answered":
            ordered.append(record["tool_id"])
        elif record["kind"] == "controller_stream":
            tool = record["event"]["message"]["content"][0]
            if tool["type"] == "tool_result":
                ordered.append(tool["tool_use_id"])
    assert ordered == ["first-approval", "first-hash", "second-approval", "second-hash"]
    assert state.read_text().count("- plan approved:") == 1
