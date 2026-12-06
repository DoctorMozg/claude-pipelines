from pathlib import Path

DEV_PIPE = Path(__file__).resolve().parents[2] / "plugins/mz-dev-pipe"


def test_approved_unit_does_not_promote_a_repair_to_review_pass() -> None:
    build = (DEV_PIPE / "skills/build/phases/approved_unit.md").read_text()
    review = build.split("## test_review\n", 1)[1].split("## red\n", 1)[0]

    assert "retry: test-review-findings" in review
    assert "test_review_followup.json" in review
    assert "existing unit retry budget" in review
    assert "reviewed and repaired" in review
    assert "fresh qualified" in review
    assert "reopen both full reviews" in review
    assert "both roles have current qualified coverage" in review
    assert "Save `test_review` receipt only after both pass" in review
    red = build.split("## red\n", 1)[1].split("## implementation\n", 1)[0]
    assert "Every test of new or corrected behavior must fail for its expected reason" in red
    assert "Report expected preservation passes separately" in red
    assert "zero unexpected outcomes and no infrastructure failures" in red


def test_scoped_followup_is_explicit_and_keeps_both_reviewer_lenses() -> None:
    for role, lens in [
        ("pipeline-test-reviewer", "behavior coverage"),
        ("pipeline-code-reviewer", "test craftsmanship"),
    ]:
        agent = (DEV_PIPE / "agents" / f"{role}.md").read_text()
        followup = agent.split("## Approved-unit finding follow-up\n", 1)[1]
        followup = followup.split("\n## ", 1)[0]

        assert "Mode: test-review-finding-followup" in followup
        assert "Skip the full inventory in this mode" in followup
        assert lens in followup
        assert "review-isolation.md" in agent
        assert "original reviewer report" in followup
        assert "cannot be bounded" in followup
        assert "STATUS: BLOCKED" in followup
