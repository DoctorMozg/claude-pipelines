from pathlib import Path

import pytest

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


LEAN_PHASES = {
    "debug": (
        "test_author",
        "test_review",
        "red",
        "implementation",
        "local_verification",
        "verification",
    ),
    "polish": ("red", "implementation", "local_verification", "verification"),
}


@pytest.mark.parametrize("skill", sorted(LEAN_PHASES))
def test_lean_debug_and_polish_have_profile_branch_before_full_setup(skill: str) -> None:
    text = (PLUGINS / f"mz-dev-pipe/skills/{skill}/SKILL.md").read_text()
    assert "approved-unit-v1" in text
    assert text.index("approved_unit.md") < text.index("### Phase 0: Setup")
    lean = (PLUGINS / f"mz-dev-pipe/skills/{skill}/phases/approved_unit.md").read_text()
    for phase in LEAN_PHASES[skill]:
        assert f"`{phase}`" in lean, phase
    assert "skills/build/phases/approved_unit.md" in lean
    assert "pipeline-researcher" in lean
    assert "Never dispatch" in lean or "never dispatch" in lean


def test_polish_lean_has_no_test_review_phases() -> None:
    lean = (PLUGINS / "mz-dev-pipe/skills/polish/phases/approved_unit.md").read_text()
    assert "no `test_author` or `test_review` receipt" in lean


def test_lean_test_writer_runs_at_medium_effort() -> None:
    for skill in ("build", "debug"):
        lean = (PLUGINS / f"mz-dev-pipe/skills/{skill}/phases/approved_unit.md").read_text()
        assert "effort: medium" in lean, skill


def test_validators_name_the_same_skills_and_phase_lists() -> None:
    codex = (PLUGINS / "mz-orchestrate/scripts/codex.sh").read_text()
    assert (
        "mz-dev-pipe:build | mz-dev-pipe:debug) "
        'lean_phases="test_author test_review red implementation local_verification"' in codex
    )
    assert 'mz-dev-pipe:polish) lean_phases="red implementation local_verification"' in codex


def test_connectivity_worker_finishes_local_checks_before_wrapper() -> None:
    worker = (PLUGINS / "mz-orchestrate/skills/orchestrate-worker/SKILL.md").read_text()
    assert '`phase=local_verification`, enter the skill\'s "verification and return"' in worker
    assert (
        "`phase=verification` or `phase=complete`, proceed directly to wrapper verification "
        "because the entry gate validated `local_verification`" in worker
    )


def test_worker_mode_rules_cover_lean_and_full_profile_substitutions() -> None:
    rules = (PLUGINS / "mz-base/shared/worker-mode.md").read_text()
    assert "`mz-dev-pipe:build`, `mz-dev-pipe:debug` and `mz-dev-pipe:polish`" in rules
    assert "required substitutions, not skipped checks" in rules
    assert "`pipeline-tooling-detector`, `pipeline-test-runner` or `pipeline-lint-runner`" in rules
    assert "at most 10 lines" in rules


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
    final = (orchestrate / "skills/orchestrate/phases/ship.md").read_text()
    assert "Default to a targeted command" in schema
    assert "full suite when targeted coverage is uncertain" in schema
    assert "Use the exact approved command" in run
    assert "full suite on a fixed commit" in run
    assert "final-tests-<s>-<final_round>" in final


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


def test_orchestrate_supports_multi_vendor_review_panels() -> None:
    orchestrate = PLUGINS / "mz-orchestrate/skills/orchestrate/phases"
    providers = (orchestrate / "providers.md").read_text()
    review_groups = (orchestrate / "review_groups.md").read_text()
    ship = (orchestrate / "ship.md").read_text()
    backends = (orchestrate / "backends.md").read_text()
    assert "multiSelect: true" in providers
    assert "multi-vendor review panel" in providers
    assert "multi-vendor review panel" in review_groups
    assert "<group>.code_review.<providerInstanceId>.md" in review_groups
    assert "FR<final_round>-<ship_index>_<providerInstanceId>_Review" in ship
    assert "corroborated by multiple vendors" in ship
    assert "invoke_subagent" in backends


FULL_PROFILE_SIMPLIFY = {
    "build": "SKILL.md",
    "debug": "phases/final_verification.md",
    "polish": "SKILL.md",
}


@pytest.mark.parametrize("skill", sorted(FULL_PROFILE_SIMPLIFY))
def test_change_units_run_the_simplify_pass_on_both_profiles(skill: str) -> None:
    pointer = "<PLUGIN_ROOT>/skills/build/references/simplify-pass.md"
    root = PLUGINS / f"mz-dev-pipe/skills/{skill}"
    assert pointer in (root / "phases/approved_unit.md").read_text()
    assert pointer in (root / FULL_PROFILE_SIMPLIFY[skill]).read_text()
    procedure = (PLUGINS / "mz-dev-pipe/skills/build/references/simplify-pass.md").read_text()
    assert "code-lens-over-engineering" in procedure
    assert "repair" in procedure


def test_review_triage_precedes_group_and_shipment_decisions() -> None:
    skill = PLUGINS / "mz-orchestrate/skills/orchestrate"
    group = (skill / "phases/review_groups.md").read_text()
    ship = (skill / "phases/ship.md").read_text()
    policy = "<SKILL_DIR>/references/review-triage.md"
    assert group.index(policy) < group.index("EXEC review-result --group")
    assert "from **any** panel reviewer fails the cohort" not in group
    assert ship.index(policy) < ship.index("No open items")
    assert "Fix reproducible failures and confirmed findings" not in ship
    triage = (skill / "references/review-triage.md").read_text()
    for case in ("invalid UTF-8", "data loss", "regression", "equivalent inputs", "downgraded"):
        assert case in triage


def test_deferred_findings_reach_the_gate_and_the_final_report() -> None:
    skill = PLUGINS / "mz-orchestrate/skills/orchestrate"
    run = (skill / "phases/run.md").read_text()
    ship = (skill / "phases/ship.md").read_text()
    group = (skill / "phases/review_groups.md").read_text()
    assert "**Defer**" in run
    assert "EXEC review-defer --group" in run
    assert "options are **Retry**, **Defer**, **Re-plan** and **Abort**" in run
    assert "`design_skipped:" in group
    assert "lines the repair changed" in group
    report = ship[ship.index("## Step 8") :]
    assert "**Deferred findings**" in report
    assert "<task_name>_deferred.md" in report
    triage = (skill / "references/review-triage.md").read_text()
    assert "<TASK_DIR>/deferred.md" in triage
    assert "by: user" in triage
