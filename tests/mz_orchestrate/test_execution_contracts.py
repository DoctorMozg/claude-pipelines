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
