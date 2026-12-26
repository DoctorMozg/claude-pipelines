import pytest

from .conftest import PLUGINS_DIR

# Skill phases spell the plugin root as a placeholder; agents use the env var.
REFERENCES = (
    "<PLUGIN_ROOT>/shared/settled-findings.md",
    "${CLAUDE_PLUGIN_ROOT}/shared/settled-findings.md",
)
CONSUMERS = (
    "mz-dev-pipe/skills/build/phases/research_and_planning.md",
    "mz-dev-pipe/skills/build/phases/implementation_and_review.md",
    "mz-dev-pipe/skills/build/phases/finalization.md",
    "mz-dev-pipe/skills/debug/phases/final_verification.md",
    "mz-dev-pipe/skills/polish/phases/fix_and_review.md",
    "mz-orchestrate/skills/orchestrate-plan/phases/research_plan.md",
    "mz-orchestrate/skills/orchestrate/phases/plan.md",
    "mz-orchestrate/skills/orchestrate/phases/review_groups.md",
    "mz-orchestrate/skills/orchestrate/phases/ship.md",
    "mz-dev-git/agents/branch-reviewer.md",
)
# Roles that review blind or produce findings; the ledger would leak earlier verdicts to them.
REVIEWER_GLOBS = (
    "*/agents/code-lens-*.md",
    "*/agents/pipeline-*reviewer.md",
    "*/agents/code-reviewer.md",
)


class TestSettledFindings:
    @pytest.mark.parametrize("consumer", CONSUMERS)
    def test_review_loop_applies_the_ledger(self, consumer: str) -> None:
        text = (PLUGINS_DIR / consumer).read_text(encoding="utf-8")
        assert any(ref in text for ref in REFERENCES), (
            f"{consumer} must point to the settled-findings contract"
        )
        assert "re-raised" in text, f"{consumer} must keep re-raised findings visible"

    def test_branch_report_lists_dropped_findings(self) -> None:
        template = PLUGINS_DIR / "mz-dev-git/references/branch_review_report.md"
        assert "## Settled Findings" in template.read_text(encoding="utf-8")

    def test_reviewers_never_read_the_ledger(self) -> None:
        reviewers = sorted({path for glob in REVIEWER_GLOBS for path in PLUGINS_DIR.glob(glob)})
        assert reviewers, "reviewer globs matched nothing"
        leaking = [
            path.relative_to(PLUGINS_DIR).as_posix()
            for path in reviewers
            if "settled-findings.md" in path.read_text(encoding="utf-8")
            or "settled.md" in path.read_text(encoding="utf-8")
        ]
        assert leaking == []
