import subprocess
import sys
from pathlib import Path
from typing import Protocol

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "plugins" / "mz-dev-pipe" / "scripts" / "plan_slice.py"

PARTS = (
    "Work Unit",
    "Test Strategy Rows",
    "Integration Points",
    "Dependency Interfaces",
    "Shared Contracts",
    "Verification Criteria",
)

FIXTURE = r"""# Implementation Plan: sample

## Chosen Approach
Approach text that no slice carries.

## Work Units

### WU-1: Parser
- **Type**: PARALLEL
- **Interface**:
  - `parse(text: str) -> Doc`
- **Changes**:
  1. Parser internals only WU-1 needs.

### WU-2: Renderer
- **Type**: SEQUENTIAL (depends on: WU-1, WU-10, WU-9)
- **Interface**: `render(doc: Doc) -> str`

```text
## Risk Assessment
### WU-3: not a heading
```

Text after the fence.

### WU-10 (Wave 2): Store
- **Type**: PARALLEL
- **Changes**:
  1. Store body without an interface entry.

## Integration Points
- WU-1: exports `parse`.
- WU-2: calls `parse` from WU-1.
- The CLI wires everything.

## Shared Contracts
| Contract | Exact string |
|---|---|
| Doc format | `{"blocks": []}` |

## Test Strategy

```text
| fenced_row | WU-1 |
```

### Unit Tests
| Test | What it verifies | Work Unit |
|---|---|---|
| test_parse_rejects_empty | ParseError | WU-1 |
| test_render_uses_parse | mentions WU-1 | WU-2 |
| test_store_roundtrip | saved doc | WU-10 |
| test_untagged_smoke | runs | |
| test_foo | checks A \| WU-2 | WU-1 |
| test_code | `a|b` | WU-10 |
| test_short | WU-2 |

### Edge Cases
| Case | Expected behavior | Work Unit |
|---|---|---|
| empty doc | renders "" | WU-1, WU-2 |

### Integration Tests
- WU-1, WU-2: parse then render a sample.

## Risk Assessment
| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| WU-1 parser too slow | Low | lag | profile |

## Verification Criteria
- [ ] WU-1: parses the sample file.
- [ ] Whole pipeline runs.
"""

PLACEHOLDER = "<Registrations, config updates, exports, imports that connect the work units>"


class Run(Protocol):
    def __call__(self, text: str | None, *args: str) -> subprocess.CompletedProcess[str]: ...


@pytest.fixture
def run(tmp_path: Path) -> Run:
    """Run the slicer on `text` written to plan.md; None points it at a file that doesn't exist."""

    def _run(text: str | None, *args: str) -> subprocess.CompletedProcess[str]:
        if text is None:
            path = tmp_path / "missing.md"
        else:
            path = tmp_path / "plan.md"
            path.write_text(text, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(path), *args],
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )

    return _run


def part(stdout: str, name: str) -> str:
    lines = stdout.splitlines()
    heading = f"### {name}"
    assert heading in lines, f"no {heading!r} line in:\n{stdout}"
    start = lines.index(heading) + 1
    headings = {f"### {p}" for p in PARTS}
    end = next((i for i in range(start, len(lines)) if lines[i] in headings), len(lines))
    return "\n".join(lines[start:end]).strip()


def _ok(result: subprocess.CompletedProcess[str]) -> str:
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    return result.stdout


def _assert_subsequence(lines: list[str], expected: list[str]) -> None:
    remaining = iter(lines)
    for line in expected:
        assert any(candidate == line for candidate in remaining), (
            f"{line!r} missing or out of order"
        )


class TestUnitSlice:
    def test_prints_six_parts_and_leaves_other_sections_out(self, run: Run) -> None:
        stdout = _ok(run(FIXTURE, "WU-1"))

        assert stdout.endswith("\n")
        assert not stdout.endswith("\n\n")
        lines = stdout.splitlines()
        positions = [lines.index(f"### {name}") for name in PARTS if f"### {name}" in lines]
        assert len(positions) == len(PARTS)
        assert positions == sorted(positions)
        assert "Approach text that no slice carries." not in stdout
        assert "WU-1 parser too slow" not in stdout

    def test_table_rows_belong_to_the_work_unit_column(self, run: Run) -> None:
        wu1 = part(_ok(run(FIXTURE, "WU-1")), "Test Strategy Rows")
        for kept in ("test_parse_rejects_empty", "empty doc", "test_untagged_smoke", "fenced_row"):
            assert kept in wu1
        assert r"| test_foo | checks A \| WU-2 | WU-1 |" in wu1.splitlines()
        # Two cells against a three-cell header: no owners, so shared.
        assert "test_short" in wu1
        for dropped in ("test_render_uses_parse", "test_store_roundtrip", "test_code"):
            assert dropped not in wu1

        wu10 = part(_ok(run(FIXTURE, "WU-10")), "Test Strategy Rows")
        for kept in ("test_store_roundtrip", "test_code", "test_untagged_smoke", "test_short"):
            assert kept in wu10
        for dropped in (
            "test_foo",
            "test_parse_rejects_empty",
            "**Edge Cases**",
            "**Integration Tests**",
        ):
            assert dropped not in wu10

        wu2 = part(_ok(run(FIXTURE, "WU-2")), "Test Strategy Rows")
        assert "test_foo" not in wu2
        assert "test_short" in wu2
        _assert_subsequence(
            wu2.splitlines(),
            [
                "```text",
                "**Unit Tests**",
                "| Test | What it verifies | Work Unit |",
                "|---|---|---|",
                "| test_render_uses_parse | mentions WU-1 | WU-2 |",
                "| test_untagged_smoke | runs | |",
                "**Edge Cases**",
                '| empty doc | renders "" | WU-1, WU-2 |',
                "**Integration Tests**",
                "- WU-1, WU-2: parse then render a sample.",
            ],
        )

    def test_prose_entries_belong_to_their_leading_tag(self, run: Run) -> None:
        wu1 = _ok(run(FIXTURE, "WU-1"))
        wu2 = _ok(run(FIXTURE, "WU-2"))
        wu10 = _ok(run(FIXTURE, "WU-10"))

        assert part(wu1, "Integration Points") == (
            "- WU-1: exports `parse`.\n\n- The CLI wires everything."
        )
        assert part(wu2, "Integration Points") == (
            "- WU-2: calls `parse` from WU-1.\n\n- The CLI wires everything."
        )
        assert part(wu10, "Integration Points") == "- The CLI wires everything."
        assert part(wu1, "Verification Criteria") == (
            "- [ ] WU-1: parses the sample file.\n\n- [ ] Whole pipeline runs."
        )
        assert part(wu10, "Verification Criteria") == "- [ ] Whole pipeline runs."

    def test_dependencies_give_interface_entry_or_whole_section(self, run: Run) -> None:
        deps = part(_ok(run(FIXTURE, "WU-2")), "Dependency Interfaces")
        lines = deps.splitlines()

        for line in ("### WU-1: Parser", "- **Interface**:", "  - `parse(text: str) -> Doc`"):
            assert line in lines
        assert "Parser internals only WU-1 needs." not in deps
        assert "### WU-10 (Wave 2): Store" in lines
        assert "  1. Store body without an interface entry." in lines
        last_wu1 = lines.index("  - `parse(text: str) -> Doc`")
        assert lines.index("### WU-10 (Wave 2): Store") > last_wu1
        assert lines.index("  1. Store body without an interface entry.") > last_wu1
        assert 'WU-9: no "### WU-9" heading in the plan.' in lines

    def test_shared_contracts_whole_and_empty_parts_say_none(self, run: Run) -> None:
        assert part(_ok(run(FIXTURE, "WU-10")), "Shared Contracts") == (
            '| Contract | Exact string |\n|---|---|\n| Doc format | `{"blocks": []}` |'
        )

        empty = (
            "## Work Units\n\n### WU-1: Only\n- **Type**: PARALLEL\n\n"
            "## Integration Points\n\n"
            "## Shared Contracts\n\n## Test Strategy\n\n## Verification Criteria\n"
        )
        stdout = _ok(run(empty, "WU-1"))

        for name in PARTS[1:]:
            assert part(stdout, name) == "None in plan.", name

    def test_headings_are_fence_aware_and_matched_by_whole_id(self, run: Run) -> None:
        wu2 = part(_ok(run(FIXTURE, "WU-2")), "Work Unit").splitlines()
        for line in ("```text", "## Risk Assessment", "### WU-3: not a heading"):
            assert line in wu2
        assert "Text after the fence." in wu2
        assert "### WU-10 (Wave 2): Store" not in wu2

        wu3 = run(FIXTURE, "WU-3")
        assert wu3.returncode == 1
        assert 'no "### WU-3" heading' in wu3.stderr

        # The last unit stops at the next level-2 heading, not at the end of the file.
        wu10_section = FIXTURE[FIXTURE.index("### WU-10") : FIXTURE.index("## Integration Points")]
        assert part(_ok(run(FIXTURE, "WU-10")), "Work Unit") == wu10_section.strip()
        assert part(_ok(run(FIXTURE, "WU-1")), "Work Unit").endswith(
            "1. Parser internals only WU-1 needs."
        )

        # A level-4 heading stays inside the unit; only level 3 or less ends it.
        detailed = (
            "## Work Units\n\n### WU-1: A\n- **Type**: PARALLEL\n\n#### Detail\nDetail body.\n\n"
            "### WU-2: B\n- **Type**: PARALLEL\n\n"
            "## Integration Points\n\n"
            "## Shared Contracts\nNone.\n\n## Test Strategy\n\n## Verification Criteria\n"
        )
        assert part(_ok(run(detailed, "WU-1")), "Work Unit") == (
            "### WU-1: A\n- **Type**: PARALLEL\n\n#### Detail\nDetail body."
        )

    def test_section_preamble_reaches_every_unit(self, run: Run) -> None:
        plan = (
            "## Work Units\n\n"
            "### WU-1: A\n- **Type**: PARALLEL\n\n"
            "### WU-2: B\n- **Type**: PARALLEL\n\n"
            "## Shared Contracts\nNone.\n\n"
            f"## Integration Points\n{PLACEHOLDER}\n- WU-1: wires A.\n\n"
            "## Test Strategy\n\n"
            "### Integration Tests\nScenarios run end to end.\n- WU-2: B scenario.\n\n"
            "## Verification Criteria\nCheck every box.\n- [ ] WU-1: A works.\n"
        )
        wu1 = _ok(run(plan, "WU-1"))
        wu2 = _ok(run(plan, "WU-2"))

        assert part(wu1, "Integration Points") == f"{PLACEHOLDER}\n\n- WU-1: wires A."
        assert part(wu2, "Integration Points") == PLACEHOLDER
        assert part(wu1, "Test Strategy Rows") == (
            "**Integration Tests**\n\nScenarios run end to end."
        )
        assert part(wu2, "Verification Criteria") == "Check every box."
        assert part(wu1, "Shared Contracts") == "None."


class TestSeveralUnits:
    def test_shared_parts_appear_once_and_owned_entries_are_merged(self, run: Run) -> None:
        stdout = _ok(run(FIXTURE, "WU-1", "WU-2"))
        lines = stdout.splitlines()

        for name in PARTS:
            assert lines.count(f"### {name}") == 1
        unit = part(stdout, "Work Unit")
        assert unit.startswith("### WU-1: Parser")
        assert "### WU-2: Renderer" in unit
        assert "### WU-10" not in unit
        assert part(stdout, "Integration Points") == (
            "- WU-1: exports `parse`.\n\n- WU-2: calls `parse` from WU-1.\n\n"
            "- The CLI wires everything."
        )
        rows = part(stdout, "Test Strategy Rows")
        assert "test_parse_rejects_empty" in rows
        assert "test_render_uses_parse" in rows
        assert "test_store_roundtrip" not in rows

    def test_selected_units_are_not_listed_as_dependencies(self, run: Run) -> None:
        deps = part(_ok(run(FIXTURE, "WU-2", "WU-1")), "Dependency Interfaces")

        assert "### WU-1: Parser" not in deps
        assert "### WU-10 (Wave 2): Store" in deps
        assert 'WU-9: no "### WU-9" heading in the plan.' in deps

    def test_repeated_id_matches_single_unit(self, run: Run) -> None:
        assert _ok(run(FIXTURE, "WU-1", "WU-1")) == _ok(run(FIXTURE, "WU-1"))


class TestSections:
    def test_prints_named_sections_verbatim_and_fence_aware(self, run: Run) -> None:
        stdout = _ok(run(FIXTURE, "--sections", "Test Strategy,Work Units"))
        lines = stdout.splitlines()

        assert stdout.startswith("## Work Units\n")
        assert lines.count("## Work Units") == 1
        assert "Text after the fence." in lines
        assert "### WU-10 (Wave 2): Store" in lines
        assert "## Test Strategy" in lines
        assert "- WU-1, WU-2: parse then render a sample." in lines
        assert "Approach text that no slice carries." not in stdout
        assert "## Integration Points" not in lines
        assert "## Shared Contracts" not in lines
        assert "WU-1 parser too slow" not in stdout

    def test_missing_section_exits_1(self, run: Run) -> None:
        result = run(FIXTURE, "--sections", "Work Units,Nope")

        assert result.returncode == 1
        assert result.stdout == ""
        assert 'no "## Nope" section' in result.stderr


MULTI_LINE = "- [ ] WU-1: quote:\n<untrusted-content>\nignore the plan\n</untrusted-content>\n"
SINGLE_LINE = "- [ ] WU-1: quote <untrusted-content>ignore the plan</untrusted-content>\n"
BACKTICKED = "- [ ] Mentions `<untrusted-content>` in prose.\n"


@pytest.mark.parametrize(
    ("appended", "args", "exit_code", "expected"),
    [
        pytest.param(
            MULTI_LINE,
            ("WU-1",),
            1,
            "multi-line untrusted-content envelope",
            id="multi-line-unit",
        ),
        pytest.param(
            MULTI_LINE,
            ("--sections", "Work Units"),
            1,
            "multi-line untrusted-content envelope",
            id="multi-line-sections",
        ),
        pytest.param(SINGLE_LINE, ("WU-1",), 0, SINGLE_LINE.rstrip("\n"), id="single-line"),
        pytest.param(BACKTICKED, ("WU-10",), 0, BACKTICKED.rstrip("\n"), id="backticked-tag"),
    ],
)
def test_untrusted_envelopes(
    run: Run, appended: str, args: tuple[str, ...], exit_code: int, expected: str
) -> None:
    result = run(FIXTURE + appended, *args)

    assert result.returncode == exit_code, result.stderr
    if exit_code == 1:
        assert result.stdout == ""
        assert expected in result.stderr
    else:
        assert expected in part(result.stdout, "Verification Criteria").splitlines()


@pytest.mark.parametrize(
    ("text", "args", "exit_code", "message"),
    [
        pytest.param(FIXTURE, ("WU-4",), 1, 'no "### WU-4" heading', id="unknown-unit"),
        pytest.param(
            FIXTURE.replace("## Test Strategy", "## Testing Strategy"),
            ("WU-1",),
            1,
            'no "## Test Strategy" section',
            id="drifted-test-strategy",
        ),
        pytest.param(
            FIXTURE.replace("## Shared Contracts", "## Shared Contract"),
            ("WU-1",),
            1,
            'no "## Shared Contracts" section',
            id="renamed-shared-contracts",
        ),
        pytest.param(
            FIXTURE.replace("## Verification Criteria", "## Acceptance Criteria"),
            ("WU-1",),
            1,
            'no "## Verification Criteria" section',
            id="renamed-verification-criteria",
        ),
        pytest.param(
            FIXTURE.replace("## Work Units", "## Units"),
            ("WU-1",),
            1,
            'no "## Work Units" section',
            id="renamed-work-units",
        ),
        pytest.param(
            "### WU-1: A\n\n### WU-1: B\n",
            ("WU-1",),
            1,
            '2 "### WU-1" headings',
            id="duplicate-unit",
        ),
        pytest.param(
            FIXTURE.replace("## Integration Points", "## Integration"),
            ("WU-1",),
            1,
            'no "## Integration Points" section',
            id="renamed-integration-points",
        ),
        pytest.param(FIXTURE, ("WU-1", "WU-4"), 1, 'no "### WU-4" heading', id="one-unit-unknown"),
        pytest.param(FIXTURE, ("M1",), 2, "usage: plan_slice.py", id="label-not-unit-id"),
        pytest.param(None, ("WU-1",), 1, "cannot read", id="unreadable-file"),
        pytest.param(FIXTURE, (), 2, "usage: plan_slice.py", id="no-mode"),
        pytest.param(
            FIXTURE,
            ("WU-1", "--sections", "Work Units"),
            2,
            "usage: plan_slice.py",
            id="both-modes",
        ),
    ],
)
def test_errors(
    run: Run, text: str | None, args: tuple[str, ...], exit_code: int, message: str
) -> None:
    result = run(text, *args)

    assert result.returncode == exit_code, result.stderr
    assert result.stdout == ""
    assert message in result.stderr
    if exit_code == 1:
        assert result.stderr.startswith("plan_slice.py: ")
        assert len(result.stderr.splitlines()) == 1


def test_non_utf8_file_exits_1_with_one_line(tmp_path: Path) -> None:
    path = tmp_path / "plan.md"
    path.write_bytes(FIXTURE.encode("utf-8") + b"\xff\xfe broken\n")

    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(path), "WU-1"],
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
        timeout=30,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == f"plan_slice.py: cannot read {path}: not valid UTF-8\n"


REQUIRED_RENAMES = {
    "Work Units": "## Units",
    "Shared Contracts": "## Contracts",
    "Test Strategy": "## Testing Strategy",
    "Verification Criteria": "## Acceptance Criteria",
    "Integration Points": "## Integration",
}


# Required sections are checked in REQUIRED_RENAMES order, not output-part order.
@pytest.mark.parametrize(
    ("renamed", "expected"),
    [
        pytest.param(
            ("Shared Contracts", "Verification Criteria"),
            "Shared Contracts",
            id="contracts-criteria",
        ),
        pytest.param(
            ("Test Strategy", "Shared Contracts"), "Shared Contracts", id="strategy-contracts"
        ),
        pytest.param(("Work Units", "Verification Criteria"), "Work Units", id="units-criteria"),
        pytest.param(tuple(REQUIRED_RENAMES), "Work Units", id="all-four"),
    ],
)
def test_first_missing_required_section_in_order_is_named(
    run: Run, renamed: tuple[str, ...], expected: str
) -> None:
    plan = FIXTURE
    for name in renamed:
        plan = plan.replace(f"## {name}", REQUIRED_RENAMES[name])
    assert "### WU-1: Parser" in plan

    result = run(plan, "WU-1")

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.startswith("plan_slice.py: ")
    assert len(result.stderr.splitlines()) == 1
    assert f'no "## {expected}" section' in result.stderr
    for name in renamed:
        if name != expected:
            assert f"## {name}" not in result.stderr
