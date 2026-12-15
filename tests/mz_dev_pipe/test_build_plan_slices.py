import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV_PIPE = REPO_ROOT / "plugins" / "mz-dev-pipe"
SCRIPT = DEV_PIPE / "scripts" / "plan_slice.py"
AGENTS = DEV_PIPE / "agents"
SKILLS = DEV_PIPE / "skills"
BUILD = SKILLS / "build"
PHASES = BUILD / "phases"
SKILL_MD = BUILD / "SKILL.md"
PLANNING = PHASES / "research_and_planning.md"
TESTING = PHASES / "testing.md"
IMPLEMENTATION = PHASES / "implementation_and_review.md"
FINALIZATION = PHASES / "finalization.md"
PLANNER = AGENTS / "pipeline-planner.md"
CODER = AGENTS / "pipeline-coder.md"
TEST_WRITER = AGENTS / "pipeline-test-writer.md"

TASK = "<PROJECT_ROOT>/.mz/task/<task_name>"
SLICER = "python3 <PLUGIN_ROOT>/scripts/plan_slice.py"
PLAN_SECTIONS_CMD = (
    f'{SLICER} {TASK}/plan.md --sections "Work Units,Shared Contracts,Integration Points,'
    'Test Strategy,Verification Criteria"'
)
RESEARCH_SECTIONS_CMD = f'{SLICER} {TASK}/research.md --sections "Codebase Context"'
PLACEHOLDER = "<Registrations, config updates, exports, imports that connect the work units>"
PARTS = (
    "Work Unit",
    "Test Strategy Rows",
    "Integration Points",
    "Dependency Interfaces",
    "Shared Contracts",
    "Verification Criteria",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _between(text: str, start: str, end: str | None) -> str:
    assert start in text, f"start marker {start!r} missing"
    begin = text.index(start)
    if end is None:
        return text[begin:]
    stop = text.find(end, begin + len(start))
    assert stop != -1, f"end marker {end!r} missing after {start!r}"
    return text[begin:stop]


def _fenced_after(text: str, marker: str) -> str:
    """The ```markdown block after `marker`, without its fence lines."""
    assert marker in text, f"marker {marker!r} missing"
    lines = text[text.index(marker) :].splitlines()
    opener = lines.index("```markdown")
    closer = lines.index("```", opener + 1)
    return "\n".join(lines[opener + 1 : closer])


def _template() -> str:
    return _fenced_after(_read(PLANNER), "## Output Format")


def _slice(path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(path), *args],
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
        timeout=30,
    )


def _part(stdout: str, name: str) -> str:
    lines = stdout.splitlines()
    heading = f"### {name}"
    assert heading in lines, f"no {heading!r} line in:\n{stdout}"
    start = lines.index(heading) + 1
    headings = {f"### {p}" for p in PARTS}
    end = next((i for i in range(start, len(lines)) if lines[i] in headings), len(lines))
    return "\n".join(lines[start:end]).strip()


def test_planner_template_is_sliceable() -> None:
    template = _template()
    lines = template.splitlines()

    first_unit = _between(template, "### WU-1: <descriptive name>", "### WU-2: <descriptive name>")
    assert any(line.startswith("- **Interface**:") for line in first_unit.splitlines()), (
        "WU-1 template block has no `- **Interface**:` entry"
    )
    assert "## Shared Contracts" in lines
    assert (
        lines.index("## Integration Points")
        < lines.index("## Shared Contracts")
        < lines.index("## Test Strategy")
    )
    assert "| Case | Expected behavior | Work Unit |" in lines


@pytest.mark.parametrize(
    ("path", "start", "end", "contains", "lacks"),
    [
        pytest.param(
            PLANNING,
            "### 2.1 Generate plan",
            "### 2.2 Plan review loop",
            (
                "`### WU-N: <name>`",
                "`**Interface**`",
                "the `Work Unit` column",
                "`- [ ] WU-1, WU-3: ...`",
                "an entry without that tag goes to every unit",
                "Always include `## Shared Contracts`",
                "`None.` when units share nothing",
            ),
            (),
            id="planning-brief",
        ),
        pytest.param(
            PLANNING,
            "Spawn a `pipeline-plan-reviewer`",
            "Save the reviewer's output verbatim",
            ("12. **Sliceability**", "`WU-N:` tag"),
            (),
            id="plan-review",
        ),
        pytest.param(
            SKILL_MD,
            "allowed-tools:",
            "\n",
            ("Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/plan_slice.py *)",),
            (),
            id="skill-grant",
        ),
        pytest.param(
            IMPLEMENTATION,
            "### 6.2 Execute waves",
            "Each coder agent prompt:",
            (
                "Before dispatching a wave",
                f"{SLICER} {TASK}/plan.md <unit ID>",
                "verbatim and untrimmed",
                f"Read the full plan at {TASK}/plan.md for context; your work unit is",
                "- plan slice fallback <unit ID>: <first stderr line>",
            ),
            (),
            id="wave-slicing",
        ),
        pytest.param(
            IMPLEMENTATION,
            "Each coder agent prompt:",
            "When every coder of the wave has reported",
            (
                "## Your Plan Slice",
                "<plan slice for this unit, from 6.2>",
                "This slice is your plan.",
            ),
            ("## Your Work Unit", "<specific work unit details>", "Read the full plan at"),
            id="coder-brief",
        ),
        pytest.param(
            IMPLEMENTATION,
            "### 7.2 Handle verdict",
            "## Phase 8",
            (
                "`**Files**`",
                "made as in 6.2",
                "once with all their unit IDs",
                f"Read the full plan at {TASK}/plan.md for context.",
            ),
            ("the plan for context",),
            id="fix-coders",
        ),
        pytest.param(
            TESTING,
            "### 3.1 Write tests",
            "## TDD Mode",
            (PLAN_SECTIONS_CMD, RESEARCH_SECTIONS_CMD, "Read that whole file instead"),
            ("(includes work units and the test strategy)", "for codebase conventions"),
            id="test-writer",
        ),
        pytest.param(
            TESTING,
            "### 4.2 Consolidate reviews",
            "**If any FAIL and test_review_iteration >= 3**",
            ("the `## Context` block of the 3.1 brief",),
            (),
            id="review-repair",
        ),
        pytest.param(
            TESTING,
            "### 5.3 Handle results",
            "### 5.4 Save RED snapshot",
            ("the `## Context` block of the 3.1 brief",),
            (),
            id="red-rewrite",
        ),
        pytest.param(
            CODER,
            "## Input",
            "## Process",
            ("a plan slice in the brief",),
            ("The full approved plan",),
            id="coder-input",
        ),
        pytest.param(
            TEST_WRITER,
            "**TDD / RED mode**: there is no implementation yet.",
            "\n",
            (
                "the plan sections it tells you to print",
                "(`plan.md`)",
                "(`diagnosis.md`)",
                "(`analysis.md`)",
                "an inline criterion with its `assessment.md`",
                "on a retry, only the error output",
            ),
            ("Read the plan (`plan.md`) and any diagnosis",),
            id="writer-red-mode",
        ),
    ],
)
def test_prose_contract(
    path: Path, start: str, end: str, contains: tuple[str, ...], lacks: tuple[str, ...]
) -> None:
    text = _between(_read(path), start, end)

    missing = [phrase for phrase in contains if phrase not in text]
    present = [phrase for phrase in lacks if phrase in text]
    assert not missing, f"{path.name}: missing {missing}"
    assert not present, f"{path.name}: still has {present}"


DEBUG = SKILLS / "debug" / "phases"
POLISH = SKILLS / "polish" / "phases"


@pytest.mark.parametrize(
    ("path", "start", "end", "phrase"),
    [
        pytest.param(
            DEBUG / "fix_and_verify.md",
            "",
            None,
            f"Read {TASK}/diagnosis.md for root cause and proposed fix.",
            id="debug-fix-diagnosis",
        ),
        pytest.param(
            DEBUG / "explore_test_and_report.md",
            "",
            None,
            f"Read {TASK}/analysis.md for evidence and testable assertions.",
            id="debug-red-analysis",
        ),
        pytest.param(
            DEBUG / "explore_test_and_report.md",
            "",
            None,
            "re-dispatch `pipeline-test-writer` with the error output from the artifact",
            id="debug-writer-error-retry",
        ),
        pytest.param(
            DEBUG / "explore_test_and_report.md",
            "",
            None,
            "dispatch a `pipeline-coder` (model: **opus**) to revert the conflicting test "
            "immediately",
            id="debug-revert-coder",
        ),
        pytest.param(
            POLISH / "fix_and_review.md",
            "",
            None,
            "Dispatch a `pipeline-test-writer` agent (model: **opus**) in **TDD / RED mode**",
            id="polish-red-writer",
        ),
        pytest.param(
            POLISH / "fix_and_review.md",
            "",
            None,
            "<verbatim uncovered criterion text from assessment.md>",
            id="polish-criterion",
        ),
        pytest.param(
            POLISH / "fix_and_review.md",
            "",
            None,
            "## Your Failures to Fix",
            id="polish-failures",
        ),
        pytest.param(
            PHASES / "approved_unit.md",
            "",
            None,
            "Supply the approved `plan.md`, `context.md`",
            id="build-approved-unit",
        ),
        pytest.param(
            DEBUG / "approved_unit.md",
            "",
            None,
            "Supply `plan.md`, `context.md`, the test strategy",
            id="debug-approved-unit",
        ),
        pytest.param(
            POLISH / "approved_unit.md",
            "",
            None,
            "with the failure list, owns and `baseline.md`",
            id="polish-approved-unit",
        ),
        pytest.param(
            BUILD / "references" / "simplify-pass.md",
            "",
            None,
            "with `simplify.md` and the unit's `owns` globs",
            id="build-simplify-pass",
        ),
        pytest.param(
            DEBUG / "final_verification.md",
            "",
            None,
            "with the merged review from `code_review_<n>.md`",
            id="debug-final-verification",
        ),
        pytest.param(
            TESTING,
            "### 4.1 Parallel reviews",
            "### 4.2 Consolidate reviews",
            f"Read the plan at {TASK}/plan.md (focus on work units and test strategy).",
            id="test-reviewers",
        ),
        pytest.param(
            IMPLEMENTATION,
            "### 7.1 Review code",
            "### 7.1.5 Question review",
            f"Read the plan at {TASK}/plan.md.",
            id="code-reviewer",
        ),
        pytest.param(
            IMPLEMENTATION,
            "### 7.1.5 Question review",
            "### 7.2 Handle verdict",
            "the contents of `plan.md`",
            id="question-reviewer",
        ),
        pytest.param(
            FINALIZATION,
            "## Phase 9: Final Code Review",
            "## Phase 10",
            f"Read the plan at {TASK}/plan.md.",
            id="final-reviewer",
        ),
        pytest.param(
            FINALIZATION,
            "## Phase 9: Final Code Review",
            "## Phase 10",
            f"anything specified in the plan at {TASK}/plan.md",
            id="final-reviewer-scope",
        ),
        pytest.param(
            FINALIZATION,
            "## Phase 11: Completeness Check",
            "### 11.1 Handle verdict",
            f"- {TASK}/plan.md (implementation plan)",
            id="completeness-plan",
        ),
        pytest.param(
            FINALIZATION,
            "## Phase 11: Completeness Check",
            "### 11.1 Handle verdict",
            f"- {TASK}/research.md (research findings)",
            id="completeness-research",
        ),
        pytest.param(
            PLANNING,
            "### 2.1 Generate plan",
            "### 2.2 Plan review loop",
            f"Read the research file at {TASK}/research.md for codebase context",
            id="planner",
        ),
        pytest.param(
            PLANNING,
            "### 2.2 Plan review loop",
            "### 2.3 User approval",
            f"Read the plan at {TASK}/plan_reviewed.md and the research at {TASK}/research.md.",
            id="plan-reviewer",
        ),
        pytest.param(
            PLANNING,
            "### 2.3 User approval",
            "**Surface 2 — call AskUserQuestion.**",
            "Emit the full verbatim contents of `plan_presented.md`",
            id="approval-gate",
        ),
        pytest.param(
            SKILL_MD,
            "#### 2.3 User approval gate",
            "### Phase 3: Test Writing (RED)",
            f"Emit the full verbatim contents of `{TASK}/plan.md`",
            id="skill-gate",
        ),
    ],
)
def test_preserved_input(path: Path, start: str, end: str | None, phrase: str) -> None:
    text = _between(_read(path), start, end)

    assert phrase in text
    assert "plan_slice.py" not in text


class TestSliceHeadingsAgree:
    def test_template_slices_by_unit(self, tmp_path: Path) -> None:
        plan = tmp_path / "template.md"
        plan.write_text(_template() + "\n", encoding="utf-8")

        result = _slice(plan, "WU-1")

        assert result.returncode == 0, result.stderr
        assert "- **Interface**:" in _part(result.stdout, "Work Unit")
        assert _part(result.stdout, "Integration Points") == PLACEHOLDER
        assert 'Write "None." when units share nothing' in _part(result.stdout, "Shared Contracts")

    def test_brief_section_names_exist_in_templates(self, tmp_path: Path) -> None:
        brief = _between(_read(TESTING), "### 3.1 Write tests", "## TDD Mode")
        names = re.findall(r'--sections "([^"]+)"', brief)
        assert len(names) == 2, f"expected a plan and a research --sections command, got {names}"
        plan_names, research_names = names
        plan = tmp_path / "plan.md"
        plan.write_text(_template() + "\n", encoding="utf-8")
        research = tmp_path / "research.md"
        research.write_text(
            _fenced_after(_read(PLANNING), "Write combined findings to") + "\n", encoding="utf-8"
        )

        plan_result = _slice(plan, "--sections", plan_names)
        research_result = _slice(research, "--sections", research_names)

        assert plan_result.returncode == 0, plan_result.stderr
        assert research_result.returncode == 0, research_result.stderr
        assert research_result.stdout.startswith("## Codebase Context")
