"""Static contract between the naturalizer agent, its dispatching skills and the pattern table."""

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.mz_creative.conftest import read_pattern_table
from tests.plugin_lint.conftest import parse_frontmatter, split_tool_list

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN = REPO_ROOT / "plugins/mz-creative"
AGENT = "agents/expert-naturalizer.md"
TECH_WRITER = "agents/expert-technical-writer.md"
COPYWRITER = "agents/expert-copywriter.md"
NATURALIZE = "skills/naturalize"
STRUCTURAL_REFERENCE = f"{NATURALIZE}/references/structural-patterns.md"
PATTERN_TABLE = "scripts/slop_patterns.tsv"
README = "README.md"
SKILLS = ("naturalize", "document", "copywrite")
NEW_PHASES = ("scanning.md", "checking.md", "audit.md", "profile.md")
NATURALIZE_PHASES = ("rewriting.md", *NEW_PHASES)
WRITING_PHASES = ("skills/document/phases/writing.md", "skills/copywrite/phases/writing.md")
TEXT_CHECKS_GRANT = "Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/text_checks.py *)"
SUBCOMMANDS = frozenset({"facts", "scan", "copy", "profile"})
DISPATCH_FIELDS = ("Findings file:", "Fact inventory:", "Structural reference:")
DETECTOR_WORDS = ("AI probability", "detector score", "undetectable", "burstiness estimate")
# Spelled by name because ruff flags a literal en dash as a confusable hyphen.
EN_DASH = "\N{EN DASH}"

_FRONTMATTER = re.compile(r"\A---\n(?P<yaml>.*?)\n---\n(?P<body>.*)\Z", re.DOTALL)
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_HEADING = re.compile(r"^(#{1,6})\s")
_INVOCATION = re.compile(r"(?:text_checks\.py|<TEXT_CHECKS>) ([A-Za-z][\w-]*)")
_REGEX_META = re.compile(r"[.^$*+?{}\[\]\\|()]")


def read(relative: str) -> str:
    path = PLUGIN / relative
    assert path.is_file(), f"plugins/mz-creative/{relative} is missing"
    return path.read_text(encoding="utf-8")


@dataclass(frozen=True)
class SplitDoc:
    frontmatter: dict[str, object]
    body: str


def split_frontmatter(relative: str) -> SplitDoc:
    match = _FRONTMATTER.match(read(relative))
    assert match is not None, f"plugins/mz-creative/{relative} has no frontmatter block"
    return SplitDoc(frontmatter=parse_frontmatter(match["yaml"]), body=match["body"])


def section(text: str, heading: str) -> str | None:
    """Body under an exact heading, up to the next same-or-higher heading outside fences."""
    level = len(heading) - len(heading.lstrip("#"))
    collected: list[str] | None = None
    in_fence = False
    for line in text.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
        heading_match = None if in_fence else _HEADING.match(line)
        if collected is None:
            if heading_match is not None and line.strip() == heading:
                collected = []
            continue
        if heading_match is not None and len(heading_match[1]) <= level:
            break
        collected.append(line)
    return None if collected is None else "\n".join(collected)


def required_section(relative: str, text: str, heading: str) -> str:
    found = section(text, heading)
    assert found is not None, f"plugins/mz-creative/{relative} has no `{heading}` section"
    return found


def skill_texts(skill: str) -> dict[str, str]:
    """SKILL.md plus every phase file of one skill, keyed by path."""
    files = [f"skills/{skill}/SKILL.md"]
    files += sorted(
        p.relative_to(PLUGIN).as_posix() for p in (PLUGIN / f"skills/{skill}/phases").glob("*.md")
    )
    return {relative: read(relative) for relative in files}


def matching_lines(texts: dict[str, str], needle: re.Pattern[str]) -> list[str]:
    return [
        f"{relative}:{number}: {line.strip()}"
        for relative, text in texts.items()
        for number, line in enumerate(text.splitlines(), start=1)
        if needle.search(line)
    ]


@dataclass(frozen=True)
class PatternRow:
    tier: str
    pattern: str
    line: int


def load_pattern_rows() -> list[PatternRow]:
    path = PLUGIN / PATTERN_TABLE
    assert path.is_file(), f"plugins/mz-creative/{PATTERN_TABLE} is missing"
    lines = read_pattern_table(path)
    assert lines, f"plugins/mz-creative/{PATTERN_TABLE} has no header row"
    header = lines[0][1]
    for column in ("tier", "pattern"):
        assert column in header, f"{PATTERN_TABLE} header lacks the {column} column: {header}"
    tier_at, pattern_at = header.index("tier"), header.index("pattern")
    rows: list[PatternRow] = []
    for number, cells in lines[1:]:
        assert len(cells) == len(header), (
            f"{PATTERN_TABLE} line {number}: {len(cells)} columns, header has {len(header)}"
        )
        rows.append(PatternRow(tier=cells[tier_at], pattern=cells[pattern_at], line=number))
    return rows


def literal_patterns(rows: list[PatternRow]) -> list[PatternRow]:
    """Tier-1/2 rows whose pattern is plain text once `\\b` is stripped, carrying that text."""
    literals: list[PatternRow] = []
    for row in rows:
        if row.tier not in {"1", "2"}:
            continue
        stripped = row.pattern.replace(r"\b", "").strip()
        if stripped and not _REGEX_META.search(stripped):
            literals.append(PatternRow(tier=row.tier, pattern=stripped, line=row.line))
    return literals


@pytest.fixture(scope="module")
def agent_body() -> str:
    return split_frontmatter(AGENT).body


@pytest.fixture(scope="module")
def tsv_literals() -> list[PatternRow]:
    literals = literal_patterns(load_pattern_rows())
    assert literals, (
        f"{PATTERN_TABLE} has no literal tier-1/2 pattern; the no-list check would be vacuous"
    )
    return literals


class TestObsoleteContentGone:
    @pytest.mark.parametrize(
        "obsolete",
        [
            "Burstiness estimate",
            "burstiness estimate",
            f"0.6{EN_DASH}1.2",
            f"0.2{EN_DASH}0.4",
            f"5{EN_DASH}8",
            f"15{EN_DASH}25",
            f"25{EN_DASH}35",
            "Cut at least 15%",
            "AI overwrites",
            "concrete detail per paragraph",
            "Hedges are rare",
            "2026-04",
            "working pass list",
            "chatbot cue",
            "Severity classification",
            "Single-word avoid list",
            "Light AI",
            "Heavy AI",
            "≥ 0.6",
        ],
    )
    def test_naturalizer_drops_estimated_metrics_and_recipes(self, obsolete: str) -> None:
        hits = matching_lines({AGENT: read(AGENT)}, re.compile(re.escape(obsolete)))
        assert not hits, f"obsolete {obsolete!r} still in the naturalizer:\n" + "\n".join(hits)

    @pytest.mark.parametrize(
        ("obsolete", "flags"),
        [
            ("burstiness estimate", re.IGNORECASE),
            ("Severity:", 0),
            ("Strategy:", 0),
            ("Word-count target", 0),
            ("Extra patterns:", 0),
            ("Embedded list", 0),
            ("runs its own pattern detection", 0),
        ],
    )
    def test_skill_dispatches_drop_old_fields(self, obsolete: str, flags: int) -> None:
        files = sorted(
            p.relative_to(PLUGIN).as_posix()
            for p in (PLUGIN / NATURALIZE).rglob("*")
            if p.is_file()
        )
        texts = {relative: read(relative) for relative in [*files, *WRITING_PHASES]}
        hits = matching_lines(texts, re.compile(re.escape(obsolete), flags))
        assert not hits, f"obsolete {obsolete!r} still in a skill file:\n" + "\n".join(hits)

    @pytest.mark.parametrize("obsolete", ["low burstiness", "Its one script"])
    def test_readme_drops_old_naturalize_description(self, obsolete: str) -> None:
        hits = matching_lines({README: read(README)}, re.compile(re.escape(obsolete)))
        assert not hits, f"obsolete {obsolete!r} still in the plugin README:\n" + "\n".join(hits)

    def test_no_plan_annotation_in_plugin_files(self) -> None:
        texts = {
            p.relative_to(PLUGIN).as_posix(): p.read_text(encoding="utf-8")
            for p in sorted(PLUGIN.rglob("*"))
            if p.is_file() and p.suffix in {".md", ".py", ".sh", ".tsv", ".json", ".txt"}
        }
        hits = matching_lines(texts, re.compile(r"\(#\d+\)"))
        assert not hits, "plan annotations `(#N)` leaked into plugin files:\n" + "\n".join(hits)


class TestNoListsInRewritePrompts:
    @staticmethod
    def _rewrite_prompt(target: str) -> str:
        if target == "naturalizer body":
            return split_frontmatter(AGENT).body
        if target == "structural reference":
            return read(STRUCTURAL_REFERENCE)
        if target == "technical writer baseline":
            return required_section(TECH_WRITER, read(TECH_WRITER), "### 13. Baseline prose habits")
        return required_section(COPYWRITER, read(COPYWRITER), "### 11. Baseline prose habits")

    @pytest.mark.parametrize(
        "target",
        [
            "naturalizer body",
            "structural reference",
            "technical writer baseline",
            "copywriter baseline",
        ],
    )
    def test_no_tier_one_or_two_literal_in_prompt(
        self, target: str, tsv_literals: list[PatternRow]
    ) -> None:
        text = self._rewrite_prompt(target)
        hits = [
            f"{row.pattern!r} (TSV line {row.line})"
            for row in tsv_literals
            if re.search(rf"(?<!\w){re.escape(row.pattern)}(?!\w)", text, re.IGNORECASE)
        ]
        assert not hits, (
            f"{target} names pattern-table words, which primes the rewriter:\n" + "\n".join(hits)
        )


class TestDispatchContract:
    @pytest.mark.parametrize("field", DISPATCH_FIELDS)
    @pytest.mark.parametrize("skill", SKILLS)
    def test_skill_dispatch_names_field(self, skill: str, field: str) -> None:
        texts = skill_texts(skill)
        assert any(field in text for text in texts.values()), (
            f"no file of skills/{skill} names `{field}`: {list(texts)}"
        )

    @pytest.mark.parametrize("field", DISPATCH_FIELDS)
    def test_agent_reads_dispatch_field(self, agent_body: str, field: str) -> None:
        assert field in agent_body, f"{AGENT} never names the dispatch field `{field}`"

    @pytest.mark.parametrize("mode", ["standalone rewrite", "in-place rewrite"])
    def test_agent_names_rewrite_mode(self, agent_body: str, mode: str) -> None:
        assert mode in agent_body, f"{AGENT} never names the `{mode}` mode"

    @pytest.mark.parametrize("mode", ["fix", "audit", "profile"])
    def test_agent_names_single_word_mode(self, agent_body: str, mode: str) -> None:
        # A bare word like "profile" is everywhere, so the mode must be marked as one.
        marked = rf"(?i)(?:Mode:\s*{mode}\b|`{mode}`|\*\*{mode}\*\*|\b{mode}\s+mode\b)"
        assert re.search(marked, agent_body), f"{AGENT} never names `{mode}` as a dispatch mode"

    @pytest.mark.parametrize(
        ("skill", "expected"),
        [
            ("naturalize", SUBCOMMANDS),
            ("document", {"facts", "scan"}),
            ("copywrite", {"facts", "scan"}),
        ],
    )
    def test_text_checks_invocations_use_known_subcommands(
        self, skill: str, expected: set[str]
    ) -> None:
        texts = skill_texts(skill)
        used = {m[1] for text in texts.values() for m in _INVOCATION.finditer(text)}
        assert used <= SUBCOMMANDS, (
            f"skills/{skill} calls unknown text_checks.py subcommands: {sorted(used - SUBCOMMANDS)}"
        )
        assert used >= expected, (
            f"skills/{skill} never runs text_checks.py {sorted(expected - used)}"
        )

    @pytest.mark.parametrize("skill", SKILLS)
    def test_skill_grants_text_checks_and_no_bare_python(self, skill: str) -> None:
        tools = split_tool_list(
            split_frontmatter(f"skills/{skill}/SKILL.md").frontmatter.get("allowed-tools")
        )
        assert TEXT_CHECKS_GRANT in tools, (
            f"skills/{skill}/SKILL.md allowed-tools lacks {TEXT_CHECKS_GRANT}"
        )
        bare = [tool for tool in tools if re.fullmatch(r"Bash\(python3?(?:\s*\*|:\*)?\)", tool)]
        assert not bare, f"skills/{skill}/SKILL.md grants bare python: {bare}"


class TestReportContract:
    @pytest.mark.parametrize(
        "label",
        [
            "## Naturalization report",
            "**Spans edited**",
            "**Units changed on purpose**",
            "**Register**",
            "**Specificity gaps**",
            "**Preserved terms**",
        ],
    )
    def test_agent_output_format_holds_label(self, agent_body: str, label: str) -> None:
        output_format = required_section(AGENT, agent_body, "## Output Format")
        assert label in output_format, f"{AGENT} Output Format lacks `{label}`"

    @pytest.mark.parametrize(
        "label",
        [
            "## Checks",
            "Units preserved:",
            "Pattern density:",
            "Tells introduced:",
            "Rhythm:",
            "Clean sentences kept:",
            "Punctuation:",
            "Voice markers:",
            "Copied from exemplars:",
        ],
    )
    def test_checking_phase_writes_checks_label(self, label: str) -> None:
        relative = f"{NATURALIZE}/phases/checking.md"
        assert label in read(relative), f"{relative} lacks the `## Checks` label `{label}`"

    @pytest.mark.parametrize("label", ["**Spans edited**", "**Units changed on purpose**"])
    @pytest.mark.parametrize("relative", WRITING_PHASES)
    def test_in_place_skill_reads_report_label(self, relative: str, label: str) -> None:
        assert label in read(relative), (
            f"{relative} never reads `{label}` from naturalize_report.md"
        )

    @pytest.mark.parametrize("relative", WRITING_PHASES)
    def test_labels_parsed_in_validation_come_from_agent_format(
        self, relative: str, agent_body: str
    ) -> None:
        text = read(relative)
        heading = re.search(r"^### 3\.3\b.*$", text, re.MULTILINE)
        assert heading is not None, f"{relative} has no `### 3.3` validation step"
        validate = required_section(relative, text, heading[0].strip())
        parsed = set(re.findall(r"\*\*[^*\n]+\*\*", validate))
        assert parsed, f"{relative} 3.3 parses no `**<label>**` from naturalize_report.md"
        output_format = required_section(AGENT, agent_body, "## Output Format")
        missing = sorted(label for label in parsed if label not in output_format)
        assert not missing, (
            f"{relative} 3.3 parses labels the agent's Output Format lacks: {missing}"
        )

    def test_agent_keeps_report_format_in_place(self, agent_body: str) -> None:
        paragraphs = re.split(r"\n\s*\n", agent_body)
        stated = [
            p
            for p in paragraphs
            if "in-place rewrite" in p
            and re.search(r"\bsame\b", p, re.IGNORECASE)
            and re.search(r"\breport", p, re.IGNORECASE)
        ]
        assert stated, (
            f"{AGENT} never states the report format is the same in `in-place rewrite` mode"
        )

    @pytest.mark.parametrize(
        "relative",
        [
            AGENT,
            f"{NATURALIZE}/SKILL.md",
            *(f"{NATURALIZE}/phases/{name}" for name in NATURALIZE_PHASES),
            README,
        ],
    )
    def test_no_detector_claims(self, relative: str) -> None:
        pattern = re.compile("|".join(re.escape(word) for word in DETECTOR_WORDS), re.IGNORECASE)
        hits = matching_lines({relative: read(relative)}, pattern)
        assert not hits, f"{relative} makes a detector or probability claim:\n" + "\n".join(hits)


class TestModes:
    @pytest.mark.parametrize("token", ["mode:audit|profile", "register:"])
    def test_argument_hint_offers_token(self, token: str) -> None:
        hint = split_frontmatter(f"{NATURALIZE}/SKILL.md").frontmatter.get("argument-hint")
        assert isinstance(hint, str), f"{NATURALIZE}/SKILL.md argument-hint is {hint!r}"
        assert token in hint, f"{NATURALIZE}/SKILL.md argument-hint lacks `{token}`: {hint}"

    @pytest.mark.parametrize("mode", ["mode:audit", "mode:profile"])
    def test_input_lists_mode(self, mode: str) -> None:
        body = split_frontmatter(f"{NATURALIZE}/SKILL.md").body
        assert mode in required_section(f"{NATURALIZE}/SKILL.md", body, "## Input"), (
            f"SKILL.md Input lacks `{mode}`"
        )

    @pytest.mark.parametrize("mode", ["mode:audit", "mode:profile"])
    def test_worker_mode_blocks_mode(self, mode: str) -> None:
        body = split_frontmatter(f"{NATURALIZE}/SKILL.md").body
        worker = required_section(f"{NATURALIZE}/SKILL.md", body, "## Worker Mode")
        blockers = [line for line in worker.splitlines() if line.startswith("- **Blockers.**")]
        assert blockers, f"{NATURALIZE}/SKILL.md Worker Mode has no `- **Blockers.**` bullet"
        assert mode in blockers[0], (
            f"{NATURALIZE}/SKILL.md Worker Mode blockers don't name `{mode}`"
        )

    @pytest.mark.parametrize("phase", NEW_PHASES)
    def test_phase_file_exists_and_is_linked(self, phase: str) -> None:
        read(f"{NATURALIZE}/phases/{phase}")
        assert f"phases/{phase}" in read(f"{NATURALIZE}/SKILL.md"), (
            f"{NATURALIZE}/SKILL.md never links phases/{phase}"
        )

    @pytest.mark.parametrize("mode", ["mode:audit", "mode:profile"])
    def test_readme_documents_mode(self, mode: str) -> None:
        assert mode in read(README), f"plugins/mz-creative/{README} never documents `{mode}`"


class TestAgentSize:
    def test_naturalizer_body_under_3000_words(self, agent_body: str) -> None:
        words = len(agent_body.split())
        assert words < 3000, f"{AGENT} body has {words} words; the limit is under 3,000"


class TestRulesMatchScripts:
    """Rules the agent states in prose and the scripts enforce in code must not drift apart."""

    def test_marker_allowance_is_rate_times_words_rounded_up(self, agent_body: str) -> None:
        from text_voice import allowed_occurrences

        assert "rate \N{MULTIPLICATION SIGN} words / 100, rounded up" in agent_body
        assert (allowed_occurrences(0.5, 50), allowed_occurrences(0.5, 300)) == (1, 2)
        assert allowed_occurrences(0, 1000) == 0

    @pytest.mark.parametrize(
        "relative",
        [AGENT, f"{NATURALIZE}/phases/checking.md", *WRITING_PHASES],
    )
    def test_unexcused_kinds_are_fact_kinds(self, relative: str) -> None:
        from text_facts import KINDS

        text = read(relative)
        assert re.search(r"code`?, `?url`? or `?version", text, re.IGNORECASE), relative
        assert {"code", "url", "version"} <= set(KINDS)
