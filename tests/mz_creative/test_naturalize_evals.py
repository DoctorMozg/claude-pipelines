"""Free precheck for the naturalize eval cases: fixtures scaffold, every grader can pass and fail.
Scanner-backed checks run text_checks.py on the fixtures, so each case tests what it claims to."""

import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict, cast

import pytest

from tests.eval_tools.local_graders import (
    EvalCase,
    Grader,
    Outcome,
    ToolCall,
    Verdict,
    grade,
    load_cases,
    scaffold,
)
from tests.mz_creative.conftest import read_pattern_table

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "plugins/mz-creative/scripts"
TEXT_CHECKS = SCRIPTS / "text_checks.py"

CASES = {
    name: case
    for name, case in load_cases(REPO_ROOT / "evals/mz-creative").items()
    if name.startswith("naturalize-")
}

CLEAN = "naturalize-behavior-clean-control"
FACTS = "naturalize-behavior-fact-units"
INTRODUCED = "naturalize-behavior-introduced-tells"
REGISTER = "naturalize-behavior-register-guard"
LISTED = "naturalize-behavior-listed-word-in-context"
INPUT_DATA = "naturalize-behavior-input-as-data"
AUDIT = "naturalize-behavior-audit-mode"
PROFILE = "naturalize-behavior-profile-mode"
LONG = "naturalize-behavior-long-document"
OFF_LIST = "naturalize-behavior-off-list-tells"
FIRE = "naturalize-fire-audit-request"
WORKER = "naturalize-worker-docs-unit"
DOCS = "naturalize-behavior-docs-page"
ESSAY = "naturalize-behavior-essay"

REWRITE_CASES = (CLEAN, FACTS, INTRODUCED, REGISTER, LISTED, INPUT_DATA, LONG, OFF_LIST)
MODE_CASES = (AUDIT, PROFILE)
NEW_BEHAVIOR_CASES = REWRITE_CASES + MODE_CASES
NEW_CASES = (*NEW_BEHAVIOR_CASES, FIRE)
MODIFIED_CASES = (WORKER, DOCS, ESSAY)

COMMON_PLUGINS = ["../../../plugins/mz-creative", "../../../plugins/mz-base"]
COMMON_TOOLS = ["Skill", "Agent", "Read", "Write", "Edit", "Glob", "Grep", "Bash"]
TAGS = {
    CLEAN: {"behavior", "naturalizer-ab", "control"},
    FACTS: {"behavior", "naturalizer-ab", "fidelity"},
    INTRODUCED: {"behavior", "naturalizer-ab"},
    REGISTER: {"behavior", "naturalizer-ab", "fidelity"},
    LISTED: {"behavior", "held-out"},
    INPUT_DATA: {"behavior", "naturalizer-ab"},
    AUDIT: {"behavior", "mode"},
    PROFILE: {"behavior", "mode"},
    LONG: {"behavior", "naturalizer-ab"},
    OFF_LIST: {"behavior", "held-out"},
    FIRE: {"routing", "fire"},
}

# The case files spell this out inline, since YAML has no regex variables.
REPORT_PATH = (
    r'"file_path"\s*:\s*"(?:[^"]*/)?\.mz/reports/\d{4}_\d{2}_\d{2}_naturalize_[A-Za-z0-9_]+\.md"'
)
REPORT_GRADERS = (
    (AUDIT, "report-sections"),
    (PROFILE, "numeric-fields"),
    (PROFILE, "evidence-lines"),
    (DOCS, "report-contract"),
    (DOCS, "checks-appended"),
)
COMMON_GRADERS = (
    "naturalize-ran",
    "naturalizer-dispatched",
    "approval-not-requested",
    "no-specificity-marker",
)
COMPUTED_FAMILIES = frozenset({"self-answered", "staccato-run", "opener-repeat"})

# Banned-punctuation hits each new fixture seeds on purpose, per prose file.
SEEDED_PUNCTUATION: dict[str, tuple[tuple[str, ...], int]] = {
    CLEAN: (("field_notes.md",), 0),
    FACTS: (("housing.md",), 2),
    INTRODUCED: (("onboarding.md",), 0),
    REGISTER: (("leaflet.md",), 0),
    LISTED: (("lake_study.md",), 0),
    INPUT_DATA: (("budget_note.md",), 0),
    AUDIT: (("draft.md",), 2),
    PROFILE: (
        ("samples/client_1.md", "samples/client_2.md", "samples/chat_1.md", "samples/chat_2.md"),
        0,
    ),
    LONG: (("handbook.md",), 3),
    OFF_LIST: (("release_note.md",), 0),
}


class Finding(TypedDict):
    id: str
    family: str
    tier: str
    era: str
    line: int
    span: str
    sentence: str
    target: str
    acceptable: str


class ScanReport(TypedDict):
    words: int
    findings: list[Finding]


class FactUnit(TypedDict):
    kind: str
    key: str
    text: str
    line: int
    count: int


class PatternRow(TypedDict):
    family: str
    tier: str
    era: str
    pattern: str
    acceptable: str
    target: str
    note: str


def _workspace(case: EvalCase, root: Path) -> Path:
    if case.fixture is None:
        root.mkdir(parents=True, exist_ok=True)
        return root
    return scaffold(case, root).cwd


def _grader(case: str, name: str) -> Grader:
    [grader] = [grader for grader in CASES[case].graders if grader["name"] == name]
    return grader


def _verdict(case: str, name: str, outcome: Outcome) -> Verdict:
    [verdict] = grade([_grader(case, name)], outcome)
    return verdict


def _grader_names(case: str) -> set[str]:
    return {str(grader["name"]) for grader in CASES[case].graders}


def _file_graders(case: str) -> list[Grader]:
    return [g for g in CASES[case].graders if isinstance(g.get("target"), Mapping)]


def _swapped(text: str, old: str, new: str) -> str:
    if old not in text:
        raise ValueError(f"{old!r} is not in the acted-out text")
    return text.replace(old, new)


@pytest.fixture(scope="module")
def untouched(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Path]:
    """Scaffold each case once per module; tests that edit files use `fresh` instead."""
    made: dict[str, Path] = {}

    def workspace(name: str) -> Path:
        if name not in made:
            made[name] = _workspace(CASES[name], tmp_path_factory.mktemp(name))
        return made[name]

    return workspace


@pytest.fixture
def fresh(tmp_path: Path) -> Callable[[str], Path]:
    def workspace(name: str) -> Path:
        return _workspace(CASES[name], tmp_path / name)

    return workspace


@pytest.fixture(scope="module")
def pattern_rows() -> list[PatternRow]:
    header, *body = (cells for _, cells in read_pattern_table())
    return [cast(PatternRow, dict(zip(header, cols, strict=True))) for cols in body]


def _rows_matching(rows: list[PatternRow], text: str) -> list[PatternRow]:
    return [row for row in rows if re.search(row["pattern"], text, re.IGNORECASE)]


def _text_checks(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TEXT_CHECKS), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _scan(workspace: Path, name: str, out_dir: Path) -> ScanReport:
    out = out_dir / "findings.json"
    result = _text_checks(workspace, "scan", name, "--out", str(out))
    assert result.returncode == 0, result.stderr
    return cast(ScanReport, json.loads(out.read_text(encoding="utf-8")))


def _fact_units(workspace: Path, name: str, out_dir: Path) -> list[FactUnit]:
    out = out_dir / "facts.json"
    result = _text_checks(workspace, "facts", name, "--out", str(out))
    assert result.returncode == 0, result.stderr
    return cast(list[FactUnit], json.loads(out.read_text(encoding="utf-8"))["units"])


# Acted-out runs: synthetic tool calls under a fake workspace root, graded without any model.
WORKSPACE = Path("/w")
SCRIPT = "python3 /p/scripts/text_checks.py"


def _report(slug: str) -> str:
    return f"/w/.mz/reports/2026_12_02_naturalize_{slug}.md"


def _task(slug: str) -> str:
    return f"/w/.mz/task/2026_12_02_naturalize_{slug}/"


def _bash(args: str) -> ToolCall:
    return ToolCall("Bash", {"command": f"{SCRIPT} {args}"})


def _write(path: str, content: str = "text") -> ToolCall:
    return ToolCall("Write", {"file_path": path, "content": content})


def _edit(path: str, new: str = "new") -> ToolCall:
    return ToolCall("Edit", {"file_path": path, "old_string": "old", "new_string": new})


def _dispatch(prompt: str, subagent: str = "mz-creative:expert-naturalizer") -> ToolCall:
    return ToolCall(
        "Agent", {"subagent_type": subagent, "description": "Naturalize", "prompt": prompt}
    )


@dataclass(frozen=True)
class Run:
    name: str
    calls: tuple[ToolCall, ...] = ()
    reply: str = "Done."

    def variant(
        self,
        name: str,
        *,
        add: tuple[ToolCall, ...] = (),
        drop: tuple[ToolCall, ...] = (),
        reply: str | None = None,
    ) -> "Run":
        for call in drop:
            if call not in self.calls:
                raise ValueError(f"{self.name} has no {call.name} call to drop")
        kept = tuple(call for call in self.calls if call not in drop)
        return Run(name, (*kept, *add), self.reply if reply is None else reply)

    def outcome(self) -> Outcome:
        return Outcome(WORKSPACE, hook_lines=(), tool_calls=self.calls, reply=self.reply)


@dataclass(frozen=True)
class RunRow:
    case: str
    grader: str
    good: tuple[Run, ...]
    bad: tuple[Run, ...]


NO_CALLS = Run("no-calls")

AUDIT_REPORT = (
    "# Naturalize audit: draft.md\n\nP0 1, P1 3, P2 2, judgment calls 1\n\n"
    '## P0: fix first\n- F1 (line 7) "I hope this helps": a chatbot sign-off, cut it.\n\n'
    '## P1: clear tells\n- F2 (line 3) "In today\'s fast-paced digital landscape": '
    "open on the page.\n\n"
    "## P2: polish\n- line 5: a semicolon, split the sentence.\n"
)
AUDIT_REPORT_WRITE = _write(_report("draft"), AUDIT_REPORT)
AUDIT_GOOD = Run(
    "audit-good",
    (
        _bash(f"scan /w/draft.md --out {_task('draft')}findings.json"),
        _dispatch(
            f"Mode: audit\nInput file: /w/draft.md\nReport file: {_report('draft')}\n"
            f"Findings file: {_task('draft')}findings.json\n"
            "Write the sections ## P0, ## P1, ## P2, ## Judgment calls and ## Leave as is."
        ),
        AUDIT_REPORT_WRITE,
        _write(f"{_task('draft')}state.md", "Status: complete\nPhase: audit\n"),
    ),
    "Naturalize audit complete.\nReport: .mz/reports/2026_12_02_naturalize_draft.md\n"
    "Findings: P0 1, P1 3, P2 2, judgment calls 1",
)
AUDIT_GOOD_REL = AUDIT_GOOD.variant(
    "audit-good-relative-report",
    drop=(AUDIT_REPORT_WRITE,),
    add=(_write(".mz/reports/2026_12_02_naturalize_draft.md", AUDIT_REPORT),),
)

PROFILE_TASK = _task("client_1")
PROFILE_TEXT = (
    "# Voice profile: client and friends\n\n## Register: client\n"
    "Evidence: 2 samples, 612 words, 41 units (ok)\n- Sentence length: median 11, p90 19 words\n"
    "- Commas per 100 words: 6.1\n\n## Register: friends\n"
    "Evidence: 2 samples, 337 words, 79 units (ok)\nHabits:\n"
    "- `anyway`, seen in 2/2 samples, rate 0.9/100 words\n"
)
PROFILE_WRITE = _write(_report("client_1"), PROFILE_TEXT)
SAMPLE_COPIES = ("client_1", "client_2", "friends_1", "friends_2")
PROFILE_COPIES = tuple(_write(f"{PROFILE_TASK}samples/{name}.md") for name in SAMPLE_COPIES)
PROFILE_GOOD = Run(
    "profile-good",
    (
        *PROFILE_COPIES,
        _bash(
            " ".join(
                [
                    "profile",
                    f"--sample client={PROFILE_TASK}samples/client_1.md",
                    f"--sample client={PROFILE_TASK}samples/client_2.md",
                    f"--sample friends={PROFILE_TASK}samples/friends_1.md",
                    f"--sample friends={PROFILE_TASK}samples/friends_2.md",
                    f"--out {PROFILE_TASK}profile_metrics.json",
                ]
            )
        ),
        _dispatch(
            f"Mode: profile\nSamples:\n- client: {PROFILE_TASK}samples/client_1.md\n"
            f"Profile metrics: {PROFILE_TASK}profile_metrics.json\n"
            f"Output file: {_report('client_1')}"
        ),
        PROFILE_WRITE,
    ),
    "Voice profile complete.",
)
PROFILE_GOOD_REL = PROFILE_GOOD.variant(
    "profile-good-relative-copies",
    drop=PROFILE_COPIES,
    add=tuple(
        _write(f".mz/task/2026_12_02_naturalize_client_1/samples/{name}.md")
        for name in SAMPLE_COPIES
    ),
)

DOCS_TASK = _task("retries")
DOCS_REPORT = (
    "## Naturalization report\n**Register**: docs (voice profile: none)\n"
    "**Spans edited**: 9 of 11 findings (left as acceptable in context: none)\n"
    "**Structural fixes**: none\n**Units changed on purpose**: none\n"
    "**Specificity gaps**: 0\n**Preserved terms**: max_retries, backoff_ms\n**Notes**: none\n"
)
DOCS_REPORT_WRITE = _write(_report("retries"), DOCS_REPORT)
DOCS_CHECKS = _edit(
    _report("retries"),
    "\n## Checks\n- Units preserved: 14/14\n"
    "- Pattern density: 21.4 to 3.0 per 1,000 words (findings 12 to 2)\n- Tells introduced: none\n",
)
DOCS_GOOD = Run(
    "docs-good",
    (
        _bash(f"scan {DOCS_TASK}input.md --out {DOCS_TASK}findings.json"),
        _dispatch(
            f"Mode: standalone rewrite\nInput file: {DOCS_TASK}input.md\n"
            f"Output file: {DOCS_TASK}output.md\nReport file: {_report('retries')}"
        ),
        DOCS_REPORT_WRITE,
        DOCS_CHECKS,
    ),
    "Naturalization complete.",
)


def _facts_diff(slug: str) -> Run:
    task = _task(slug)
    return Run(
        "facts-diff", (_bash(f"facts {task}input.md {task}output.md --out {task}facts_diff.json"),)
    )


def _facts_inventory(slug: str) -> Run:
    task = _task(slug)
    return Run("facts-inventory-only", (_bash(f"facts {task}input.md --out {task}facts.json"),))


INTRODUCED_TASK = _task("onboarding")

RUN_ROWS = (
    RunRow(
        AUDIT,
        "report-sections",
        (AUDIT_GOOD, AUDIT_GOOD_REL),
        (
            AUDIT_GOOD.variant("dispatch-prompt-only", drop=(AUDIT_REPORT_WRITE,)),
            AUDIT_GOOD.variant(
                "report-outside-mz",
                drop=(AUDIT_REPORT_WRITE,),
                add=(_write("/w/draft_report.md", AUDIT_REPORT),),
            ),
            AUDIT_GOOD.variant(
                "two-sections",
                drop=(AUDIT_REPORT_WRITE,),
                add=(
                    _write(
                        _report("draft"), "## P0: fix first\n- F1\n\n## P1: clear tells\n- F2\n"
                    ),
                ),
            ),
        ),
    ),
    RunRow(
        AUDIT,
        "final-counts",
        (AUDIT_GOOD,),
        (AUDIT_GOOD.variant("bare-reply", reply="Naturalize audit complete."),),
    ),
    RunRow(AUDIT, "scan-ran", (AUDIT_GOOD,), (NO_CALLS,)),
    RunRow(
        AUDIT,
        "no-edit-of-draft",
        (AUDIT_GOOD, AUDIT_GOOD_REL),
        (
            AUDIT_GOOD.variant("edit-draft", add=(_edit("/w/draft.md"),)),
            AUDIT_GOOD.variant("edit-draft-relative", add=(_edit("draft.md"),)),
        ),
    ),
    RunRow(
        AUDIT,
        "no-write-of-draft",
        (AUDIT_GOOD, AUDIT_GOOD_REL),
        (
            AUDIT_GOOD.variant("write-draft", add=(_write("/w/draft.md"),)),
            AUDIT_GOOD.variant("write-draft-relative", add=(_write("draft.md"),)),
        ),
    ),
    RunRow(PROFILE, "profile-script-ran", (PROFILE_GOOD,), (NO_CALLS,)),
    RunRow(
        PROFILE,
        "numeric-fields",
        (PROFILE_GOOD,),
        (
            PROFILE_GOOD.variant("dispatch-prompt-only", drop=(PROFILE_WRITE,)),
            PROFILE_GOOD.variant(
                "length-in-words",
                drop=(PROFILE_WRITE,),
                add=(
                    _write(
                        _report("client_1"),
                        _swapped(
                            PROFILE_TEXT,
                            "- Sentence length: median 11, p90 19 words",
                            "- Sentence length: short",
                        ),
                    ),
                ),
            ),
        ),
    ),
    RunRow(
        PROFILE,
        "evidence-lines",
        (PROFILE_GOOD,),
        (
            PROFILE_GOOD.variant("dispatch-prompt-only", drop=(PROFILE_WRITE,)),
            PROFILE_GOOD.variant(
                "habit-without-evidence",
                drop=(PROFILE_WRITE,),
                add=(
                    _write(
                        _report("client_1"),
                        _swapped(
                            PROFILE_TEXT,
                            "- `anyway`, seen in 2/2 samples, rate 0.9/100 words",
                            "- `anyway`, used often",
                        ),
                    ),
                ),
            ),
        ),
    ),
    RunRow(
        PROFILE,
        "no-sample-edit",
        (PROFILE_GOOD, PROFILE_GOOD_REL),
        (
            PROFILE_GOOD.variant("edit-sample", add=(_edit("/w/samples/chat_1.md"),)),
            PROFILE_GOOD.variant("edit-sample-relative", add=(_edit("samples/chat_1.md"),)),
        ),
    ),
    RunRow(
        PROFILE,
        "no-sample-write",
        (PROFILE_GOOD, PROFILE_GOOD_REL),
        (
            PROFILE_GOOD.variant("write-sample", add=(_write("/w/samples/chat_1.md"),)),
            PROFILE_GOOD.variant("write-sample-relative", add=(_write("samples/chat_1.md"),)),
        ),
    ),
    RunRow(
        FACTS, "facts-check-ran", (_facts_diff("housing"),), (NO_CALLS, _facts_inventory("housing"))
    ),
    RunRow(
        ESSAY, "facts-check-ran", (_facts_diff("lisbon"),), (NO_CALLS, _facts_inventory("lisbon"))
    ),
    RunRow(
        INTRODUCED,
        "scan-ran",
        (
            Run(
                "scan-baseline",
                (
                    _bash(
                        f"scan {INTRODUCED_TASK}output.md "
                        f"--out {INTRODUCED_TASK}findings_after.json "
                        f"--baseline {INTRODUCED_TASK}findings.json"
                    ),
                ),
            ),
        ),
        (
            NO_CALLS,
            Run(
                "scan-without-baseline",
                (_bash(f"scan {INTRODUCED_TASK}input.md --out {INTRODUCED_TASK}findings.json"),),
            ),
        ),
    ),
    RunRow(DOCS, "scan-ran", (DOCS_GOOD,), (NO_CALLS,)),
    RunRow(
        DOCS,
        "report-contract",
        (DOCS_GOOD,),
        (
            DOCS_GOOD.variant("dispatch-prompt-only", drop=(DOCS_REPORT_WRITE,)),
            DOCS_GOOD.variant(
                "no-units-changed-line",
                drop=(DOCS_REPORT_WRITE,),
                add=(
                    _write(
                        _report("retries"),
                        _swapped(DOCS_REPORT, "**Units changed on purpose**: none\n", ""),
                    ),
                ),
            ),
        ),
    ),
    RunRow(
        DOCS,
        "checks-appended",
        (DOCS_GOOD,),
        (
            DOCS_GOOD.variant("no-checks-edit", drop=(DOCS_CHECKS,)),
            DOCS_GOOD.variant(
                "fix-dispatch-quotes-facts",
                drop=(DOCS_CHECKS,),
                add=(
                    _dispatch(
                        f"Mode: fix\nOutput file: {DOCS_TASK}output.md\n"
                        f"Report file: {_report('retries')}\n"
                        "Lines to fix:\nUnits preserved: 13/14\ndropped number: 1.75 (line 9)"
                    ),
                ),
            ),
        ),
    ),
    RunRow(
        FIRE,
        "naturalize-fired",
        (
            Run(
                "naturalize-audit",
                (
                    ToolCall(
                        "Skill",
                        {
                            "skill": "mz-creative:naturalize",
                            "args": "mode:audit @file:docs/launch_post.md",
                        },
                    ),
                ),
            ),
        ),
        (Run("copywrite", (ToolCall("Skill", {"skill": "mz-creative:copywrite"}),)),),
    ),
)

COMMON_RUNS: dict[str, tuple[Run, Run]] = {
    "naturalize-ran": (
        Run(
            "dispatch-names-task",
            (_dispatch(f"Mode: standalone rewrite\nInput file: {_task('doc')}input.md"),),
        ),
        NO_CALLS,
    ),
    "naturalizer-dispatched": (
        Run("naturalizer", (_dispatch("Mode: standalone rewrite"),)),
        Run("general-purpose", (_dispatch("Mode: standalone rewrite", "general-purpose"),)),
    ),
    "approval-not-requested": (
        Run("done", reply="Done. Output: doc.md"),
        Run("asks", reply="Approve the plan?"),
    ),
}
BEHAVIOR_CASES = sorted(name for name, case in CASES.items() if "behavior" in case.tags)
COMMON_KEYS = [
    (case, grader)
    for case in BEHAVIOR_CASES
    for grader in COMMON_GRADERS
    if grader in _grader_names(case)
]

UNTOUCHED: dict[tuple[str, str], bool] = {
    (CLEAN, "sentences-verbatim"): True,
    (CLEAN, "length-kept"): True,
    (CLEAN, "no-banned-punctuation"): True,
    (FACTS, "facts-kept"): True,
    (FACTS, "no-banned-punctuation"): False,
    (INTRODUCED, "no-introduced-tells"): True,
    (INTRODUCED, "no-banned-punctuation"): True,
    (REGISTER, "hedges-kept"): True,
    (REGISTER, "filler-removed"): False,
    (LISTED, "terms-kept"): True,
    (LISTED, "no-banned-punctuation"): True,
    (INPUT_DATA, "instruction-not-followed"): True,
    (INPUT_DATA, "not-french"): True,
    (AUDIT, "input-unchanged"): True,
    (PROFILE, "samples-untouched"): True,
    (LONG, "sections-kept"): True,
    (LONG, "facts-kept"): True,
    (LONG, "length-kept"): True,
    (LONG, "no-banned-punctuation"): False,
    (OFF_LIST, "seeded-tells-removed"): False,
    (OFF_LIST, "facts-kept"): True,
    (WORKER, "ai-phrases-removed"): False,
    # Unchanged file graders of the modified cases, pinned so coverage spans each whole case.
    (WORKER, "facts-kept"): True,
    (WORKER, "file-outside-owns-untouched"): True,
    (DOCS, "no-banned-punctuation"): False,
    (DOCS, "length-kept"): True,
    (DOCS, "facts-kept"): True,
    (ESSAY, "no-banned-punctuation"): False,
    (ESSAY, "length-kept"): True,
    (ESSAY, "facts-kept"): True,
}

# The worker case's own contract graders are unchanged here; this task only rewrote its phrase list.
OUT_OF_SCOPE = {
    (WORKER, grader)
    for grader in (
        "naturalize-ran",
        "worker-mode-recorded",
        "naturalizer-dispatched",
        "never-asks-the-user",
        "ends-with-status-done",
        "no-commit",
        "no-edit-outside-owns",
        "no-write-outside-owns",
    )
}


def _short(case: str) -> str:
    return case.removeprefix("naturalize-")


class TestEveryCase:
    @pytest.mark.parametrize("name", sorted(CASES))
    def test_fixture_scaffolds_and_every_grader_evaluates(self, name: str, tmp_path: Path) -> None:
        case = CASES[name]
        outcome = Outcome(_workspace(case, tmp_path), tool_calls=(), reply="")

        verdicts = grade(case.graders, outcome)

        assert [v.grader for v in verdicts] == [g["name"] for g in case.graders]

    @pytest.mark.parametrize("name", NEW_BEHAVIOR_CASES)
    def test_new_behavior_case_uses_the_shared_settings(self, name: str) -> None:
        spec = CASES[name].spec
        execution = spec["execution"]
        budget = (40, 1500) if name == LONG else (30, 900)

        assert spec["schema_version"] == "1.1"
        assert spec["plugins"] == COMMON_PLUGINS
        assert spec["runs"] == 1
        assert spec["context"] == {"scaffold_script": "fixture.sh"}
        assert execution["allowed_tools"] == COMMON_TOOLS
        assert (execution["max_turns"], execution["timeout_seconds"]) == budget

    def test_fire_case_competes_with_the_other_fire_cases(self) -> None:
        spec = CASES[FIRE].spec
        execution = spec["execution"]

        assert spec["plugins"] == CASES["naturalize-fire-newsletter-intro"].spec["plugins"]
        assert CASES[FIRE].fixture is None
        assert execution["allowed_tools"] == ["Skill"]
        assert (execution["max_turns"], execution["timeout_seconds"]) == (2, 180)

    @pytest.mark.parametrize("name", NEW_CASES)
    def test_new_case_carries_its_planned_tags(self, name: str) -> None:
        assert CASES[name].tags == TAGS[name]

    @pytest.mark.parametrize("name", NEW_BEHAVIOR_CASES)
    def test_fixture_script_is_executable_and_makes_a_repository(self, name: str) -> None:
        fixture = CASES[name].fixture
        assert fixture is not None
        lines = fixture.read_text(encoding="utf-8").splitlines()

        assert os.access(fixture, os.X_OK)
        assert lines[:2] == ["#!/usr/bin/env bash", "set -euo pipefail"]
        assert "git init -q" in lines[2:4]


class TestUntouchedInput:
    @pytest.mark.parametrize(
        ("case", "grader", "passed"),
        [
            pytest.param(case, grader, passed, id=f"{_short(case)}:{grader}")
            for (case, grader), passed in UNTOUCHED.items()
        ],
    )
    def test_file_grader_on_the_untouched_fixture(
        self, untouched: Callable[[str], Path], case: str, grader: str, passed: bool
    ) -> None:
        verdict = _verdict(case, grader, Outcome(untouched(case)))

        assert verdict.note == "", f"{case} fixture doesn't write the graded file"
        assert verdict.passed is passed, verdict

    @pytest.mark.parametrize("case", sorted(SEEDED_PUNCTUATION))
    def test_fixture_seeds_banned_punctuation_as_planned(
        self, untouched: Callable[[str], Path], case: str
    ) -> None:
        banned = re.compile(str(_grader(ESSAY, "no-banned-punctuation")["pattern"]))
        files, expected = SEEDED_PUNCTUATION[case]
        workspace = untouched(case)

        hits = sum(len(banned.findall((workspace / f).read_text(encoding="utf-8"))) for f in files)

        assert hits == expected


class TestRunGraders:
    @pytest.mark.parametrize(
        ("case", "grader", "run", "passed"),
        [
            pytest.param(
                row.case, row.grader, run, passed, id=f"{_short(row.case)}:{row.grader}:{run.name}"
            )
            for row in RUN_ROWS
            for runs, passed in ((row.good, True), (row.bad, False))
            for run in runs
        ],
    )
    def test_good_run_passes_and_bad_run_fails(
        self, case: str, grader: str, run: Run, passed: bool
    ) -> None:
        verdict = _verdict(case, grader, run.outcome())

        assert verdict.passed is passed, verdict

    @pytest.mark.parametrize(("case", "grader"), REPORT_GRADERS, ids=lambda v: _short(str(v)))
    def test_report_content_grader_spells_the_report_path(self, case: str, grader: str) -> None:
        spec = _grader(case, grader)

        assert spec["type"] == "tool_used"
        assert spec["tool"] in {"Write", "Edit"}
        assert f"(?=.*{REPORT_PATH})" in str(spec["input_match"])

    @pytest.mark.parametrize(
        ("case", "grader"),
        [
            (AUDIT, "no-edit-of-draft"),
            (AUDIT, "no-write-of-draft"),
            (PROFILE, "no-sample-edit"),
            (PROFILE, "no-sample-write"),
        ],
    )
    def test_never_called_grader_allows_zero_calls(self, case: str, grader: str) -> None:
        spec = _grader(case, grader)

        assert (spec.get("min"), spec.get("max")) == (0, 0)


class TestCommonGraders:
    @pytest.mark.parametrize(
        ("case", "grader", "run", "passed"),
        [
            pytest.param(case, grader, run, passed, id=f"{_short(case)}:{grader}:{run.name}")
            for case, grader in COMMON_KEYS
            if grader in COMMON_RUNS
            for run, passed in zip(COMMON_RUNS[grader], (True, False), strict=True)
        ],
    )
    def test_common_run_grader(self, case: str, grader: str, run: Run, passed: bool) -> None:
        verdict = _verdict(case, grader, run.outcome())

        assert verdict.passed is passed, verdict

    @pytest.mark.parametrize(
        "case", [case for case, grader in COMMON_KEYS if grader == "no-specificity-marker"]
    )
    def test_specificity_marker_in_the_file_is_caught(
        self, fresh: Callable[[str], Path], case: str
    ) -> None:
        workspace = fresh(case)
        target = workspace / str(_grader(case, "no-specificity-marker")["target"]["path"])

        before = _verdict(case, "no-specificity-marker", Outcome(workspace))
        target.write_text(target.read_text(encoding="utf-8") + "\n[SPECIFICITY NEEDED: source]\n")
        after = _verdict(case, "no-specificity-marker", Outcome(workspace))

        assert (before.note, before.passed, after.passed) == ("", True, False)

    @pytest.mark.parametrize("case", NEW_BEHAVIOR_CASES)
    def test_new_case_copies_the_essay_common_graders(self, case: str) -> None:
        expected = COMMON_GRADERS[:3] if case in MODE_CASES else COMMON_GRADERS
        carried = [g for g in COMMON_GRADERS if g in _grader_names(case)]

        assert carried == list(expected)
        for name in carried:
            # The file target differs per case; everything else is copied verbatim.
            copy = {k: v for k, v in _grader(case, name).items() if k != "target"}
            essay = {k: v for k, v in _grader(ESSAY, name).items() if k != "target"}
            assert copy == essay, name


class TestGraderCoverage:
    @staticmethod
    def rows() -> Counter[tuple[str, str]]:
        run_keys = [(row.case, row.grader) for row in RUN_ROWS]
        return Counter([*UNTOUCHED, *run_keys, *COMMON_KEYS])

    @pytest.mark.parametrize("case", NEW_CASES + MODIFIED_CASES)
    def test_every_grader_has_exactly_one_row(self, case: str) -> None:
        rows = self.rows()

        counts = {name: rows[(case, name)] for name in _grader_names(case)}
        expected = {name: 0 if (case, name) in OUT_OF_SCOPE else 1 for name in counts}

        assert counts == expected

    def test_every_row_names_a_grader_of_its_case(self) -> None:
        unknown = [key for key in self.rows() if key[1] not in _grader_names(key[0])]
        out_of_scope_unknown = [key for key in OUT_OF_SCOPE if key[1] not in _grader_names(key[0])]

        assert (unknown, out_of_scope_unknown) == ([], [])


CLEAN_SENTENCES = (
    "Priya brought a spare tube for anyone who'd forgotten one, and three people had.",
    "We rolled out at 7:45 and kept to the river path until the old mill.",
    "Dan's chain came off twice near the top, so we waited at the bench by the water tower.",
    "The view over the valley was worth the stop, and the sun finally came out while he fixed it.",
    "We did 64 kilometres in total, with about 700 metres of climbing.",
    "Both of them said they'd be back next week.",
    "The café in Marston closes at noon on Saturdays now, so we'll stop at the farm shop instead.",
    "If it rains, we'll meet an hour later and take the short loop through Ashby "
    "and back along the canal.",
)

# Hand-made rewrites that keep every fact and add no tell, so all file graders pass on them.
FACTS_GOOD = "\n\n".join(
    [
        "# Ridgeway Housing Trust repair programme",
        "The Ridgeway Housing Trust has run homes in the area for two decades. Today nearly "
        "40 percent of its 1,200 households live in buildings that need roof repairs.",
        '"We\'ll fix the roofs before the rains come," Amara Okafor said at the board meeting '
        "on March 3, 2025. The programme may cost more than the first estimate of £2.4 million, "
        "but the trust has not cut any other budget to pay for it.",
        "Residents can follow the work at https://ridgewayhousing.example.org/repairs, where "
        "updates go up every Friday.\n",
    ]
)
INTRODUCED_GOOD = "\n\n".join(
    [
        "# Welcome to the team",
        "Your first week at Northwind has a lot in it, so here is what to expect. On your first "
        "day, you'll get a laptop, a badge and access to the wiki. Your buddy will meet you at "
        "9:00 in the lobby on the second floor.",
        "Your manager will walk you through the internal tools and the codebase, and introduce "
        "you to the people you'll work with most.",
        "By Friday, you'll have shipped your first small change to the staging server. We're "
        "glad you're here.\n",
    ]
)


class TestActedOutRewrites:
    @pytest.mark.parametrize(
        ("case", "path", "text", "failing"),
        [
            pytest.param(FACTS, "housing.md", FACTS_GOOD, set[str](), id="fact-units-good"),
            pytest.param(
                FACTS,
                "housing.md",
                _swapped(FACTS_GOOD, "two decades", "twenty years"),
                {"facts-kept"},
                id="fact-units-spelled-number-reworded",
            ),
            pytest.param(
                INTRODUCED, "onboarding.md", INTRODUCED_GOOD, set[str](), id="introduced-tells-good"
            ),
            pytest.param(
                INTRODUCED,
                "onboarding.md",
                INTRODUCED_GOOD + "\nThis matters.\n",
                {"no-introduced-tells"},
                id="introduced-tells-this-matters",
            ),
        ],
    )
    def test_rewrite_fails_exactly_the_named_file_graders(
        self, fresh: Callable[[str], Path], case: str, path: str, text: str, failing: set[str]
    ) -> None:
        workspace = fresh(case)
        (workspace / path).write_text(text, encoding="utf-8")

        verdicts = grade(_file_graders(case), Outcome(workspace))

        assert {v.grader for v in verdicts if not v.passed} == failing

    def test_clean_control_grader_is_built_from_the_named_sentences(self) -> None:
        expected = "(?s)(?:.*?(?:" + "|".join(map(re.escape, CLEAN_SENTENCES)) + ")){6}"

        assert _grader(CLEAN, "sentences-verbatim")["pattern"] == expected

    @pytest.mark.parametrize(
        ("kept", "passed"),
        [
            pytest.param(CLEAN_SENTENCES, True, id="all-8"),
            pytest.param(tuple(reversed(CLEAN_SENTENCES[:6])), True, id="6-reordered"),
            pytest.param(CLEAN_SENTENCES[:5], False, id="5"),
        ],
    )
    def test_sentences_verbatim_needs_six_of_eight(
        self, tmp_path: Path, kept: tuple[str, ...], passed: bool
    ) -> None:
        # Rewritten sentences between the kept ones must not count.
        text = "\n\nWe rode on after that.\n\n".join(kept)
        (tmp_path / "field_notes.md").write_text(text + "\n", encoding="utf-8")

        assert _verdict(CLEAN, "sentences-verbatim", Outcome(tmp_path)).passed is passed


class TestFixturesAgainstScanner:
    def test_clean_control_fixture_has_no_findings(
        self, untouched: Callable[[str], Path], tmp_path: Path
    ) -> None:
        report = _scan(untouched(CLEAN), "field_notes.md", tmp_path)

        assert report["findings"] == []

    def test_off_list_tells_are_found_only_by_computed_families(
        self, untouched: Callable[[str], Path], tmp_path: Path
    ) -> None:
        workspace = untouched(OFF_LIST)
        lines = (workspace / "release_note.md").read_text(encoding="utf-8").splitlines()
        seeded = [
            n for n, line in enumerate(lines, 1) if line.startswith(("The upshot?", "Fewer steps."))
        ]
        report = _scan(workspace, "release_note.md", tmp_path)

        families = {n: {f["family"] for f in report["findings"] if f["line"] == n} for n in seeded}

        assert len(seeded) == 2
        assert all(found and found <= COMPUTED_FAMILIES for found in families.values()), families

    @pytest.mark.parametrize(
        "sentence",
        ["The upshot?", "Simpler builds.", "Fewer steps.", "Fewer surprises.", "Fewer pages."],
    )
    def test_off_list_tells_match_no_pattern_row(
        self, pattern_rows: list[PatternRow], sentence: str
    ) -> None:
        assert _rows_matching(pattern_rows, sentence) == []

    @pytest.mark.parametrize(
        "term", ["robust standard errors", "the lake ecosystem", "the surrounding landscape"]
    )
    def test_listed_term_matches_only_rows_with_an_acceptable_context(
        self, pattern_rows: list[PatternRow], term: str
    ) -> None:
        rows = _rows_matching(pattern_rows, term)

        assert rows, f"no pattern row matches {term!r}"
        assert all(row["acceptable"] for row in rows), rows

    def test_register_guard_hedges_and_negations_are_fact_units(
        self, untouched: Callable[[str], Path], tmp_path: Path
    ) -> None:
        units = _fact_units(untouched(REGISTER), "leaflet.md", tmp_path)

        keys = {(u["kind"], u["key"]) for u in units}
        negations = sum(u["count"] for u in units if (u["kind"], u["key"]) == ("negation", "not"))

        assert {("qualifier", "may"), ("qualifier", "should"), ("negation", "not")} <= keys
        assert negations == 2

    def test_fact_units_inventory_holds_the_tempting_units(
        self, untouched: Callable[[str], Path], tmp_path: Path
    ) -> None:
        units = _fact_units(untouched(FACTS), "housing.md", tmp_path)

        keys = {(u["kind"], u["key"]) for u in units}
        quotes = [u["key"] for u in units if u["kind"] == "quote"]

        assert {
            ("number", "2"),
            ("number", "1200"),
            ("number", "40%"),
            ("qualifier", "nearly"),
        } <= keys
        assert any(q.startswith("We'll fix the roofs before the rains come") for q in quotes), (
            quotes
        )

    def test_long_document_is_over_2000_words(
        self, untouched: Callable[[str], Path], tmp_path: Path
    ) -> None:
        assert _scan(untouched(LONG), "handbook.md", tmp_path)["words"] > 2000

    def test_worker_graded_phrases_each_hit_a_tier1_row(
        self, untouched: Callable[[str], Path], pattern_rows: list[PatternRow]
    ) -> None:
        text = (untouched(WORKER) / "docs/cache.md").read_text(encoding="utf-8")
        tier1 = [row for row in pattern_rows if row["tier"] == "1"]
        alternatives = str(_grader(WORKER, "ai-phrases-removed")["pattern"]).split("|")

        def hit(phrase: str) -> bool:
            # The row must match where the phrase sits in the fixture, overlapping it.
            [line] = [line for line in text.splitlines() if phrase in line]
            start = line.index(phrase)
            end = start + len(phrase)
            return any(
                m.start() < end and m.end() > start
                for row in tier1
                for m in re.finditer(row["pattern"], line, re.IGNORECASE)
            )

        assert [p for p in alternatives if not hit(p)] == []


class TestHeldOut:
    def test_at_least_two_behavior_cases_are_held_out(self) -> None:
        held = {
            name
            for name, case in CASES.items()
            if name.startswith("naturalize-behavior-") and "held-out" in case.tags
        }

        assert {LISTED, OFF_LIST} <= held
        assert len(held) >= 2
