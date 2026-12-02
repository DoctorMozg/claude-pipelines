from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGINS = ROOT / "plugins"


def test_lean_build_has_explicit_profile_branch_before_full_setup() -> None:
    skill = (PLUGINS / "mz-dev-pipe/skills/build/SKILL.md").read_text()
    assert "approved-unit-v1" in skill
    assert skill.index("approved_unit.md") < skill.index("### Phase 0: Setup")
    lean = (PLUGINS / "mz-dev-pipe/skills/build/phases/approved_unit.md").read_text()
    assert "test_author" in lean
    assert "test_review" in lean
    assert "red" in lean
    assert "implementation" in lean
    assert "verification" in lean


def test_worker_transport_documentation_smoke_names_execution_identity() -> None:
    for relative in [
        "scripts/codex.sh",
        "skills/orchestrate-worker/references/protocol.md",
        "skills/orchestrate-worker/SKILL.md",
    ]:
        source = (PLUGINS / "mz-orchestrate" / relative).read_text()
        assert "execution-profile" in source, relative
        assert "execution-contract" in source, relative
    codex = (PLUGINS / "mz-orchestrate/scripts/codex.sh").read_text()
    assert "approved-unit-v1" in codex


def test_controller_documentation_smoke_names_execution_gates() -> None:
    source = (PLUGINS / "mz-orchestrate/skills/orchestrate/phases/run.md").read_text()
    assert "execution.py" in source
    assert "record-merge" in source
    assert "review-result" in source
    assert "group" in source
    assert "ready" in source


def test_unit_sizing_prefers_outcomes_over_size_thresholds() -> None:
    orchestrate = PLUGINS / "mz-orchestrate"
    schema = (orchestrate / "skills/orchestrate/references/dag-schema.md").read_text()
    reviewer = (orchestrate / "agents/orchestrate-dag-reviewer.md").read_text()
    readme = (orchestrate / "README.md").read_text()
    assert "one independently verifiable outcome" in schema
    assert "10 files and 400 changed lines are review prompts" in schema
    assert "size alone is insufficient" in reviewer
    assert "independently verifiable outcome" in readme
    assert "400 changed lines at most" not in readme


def test_build_plan_compiler_preserves_requirements_when_combining_headings() -> None:
    compiler = (PLUGINS / "mz-orchestrate/agents/orchestrate-plan-compiler.md").read_text()
    assert "each `### WU-N` becomes a unit" not in compiler
    assert "Combine headings" in compiler
    assert "explicitly required unit boundaries" in compiler
    assert "remap incoming and outgoing dependencies" in compiler
    assert "retain every required verification command" in compiler
    assert "any required check failure fails `verify`" in compiler


def test_targeted_verification_preserves_approved_checks_and_full_suite_gates() -> None:
    orchestrate = PLUGINS / "mz-orchestrate"
    schema = (orchestrate / "skills/orchestrate/references/dag-schema.md").read_text()
    run = (orchestrate / "skills/orchestrate/phases/run.md").read_text()
    final = (orchestrate / "skills/orchestrate/phases/final.md").read_text()
    assert "Default to a targeted command" in schema
    assert "full suite when targeted coverage is uncertain" in schema
    assert "Use the exact approved command" in run
    assert "full suite on a fixed commit" in run
    assert "final-tests-<base>-<final_round>" in final


def test_early_design_and_review_recovery_keep_independent_evidence() -> None:
    orchestrate = PLUGINS / "mz-orchestrate"
    run = (orchestrate / "skills/orchestrate/phases/run.md").read_text()
    group = (orchestrate / "skills/orchestrate/phases/review_groups.md").read_text()
    assert run.index("### Design decisions before dispatch") < run.index(
        "mark <id> running base_commit"
    )
    assert "retry: test-review-findings" in run
    assert "retry-evidence:" in run
    assert "MAX_AUTO_RETRIES" in run
    assert "independent snapshot review" in group
    for gate in ("orchestrate/phases/plan.md", "orchestrate-plan/phases/gate_handoff.md"):
        assert "Design decisions before dispatch" in (orchestrate / "skills" / gate).read_text()
