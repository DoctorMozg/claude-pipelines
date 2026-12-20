import json
import re
import shutil
from pathlib import Path

import pytest

from mozg_pipelines.antigravity_install import validate_with_agy
from mozg_pipelines.antigravity_rendering import render_antigravity_package
from mozg_pipelines.inventory import (
    MigrationInventoryError,
    build_antigravity_package_spec,
    discover_packages,
    load_migration_plan,
    validate_migration_plan,
)
from mozg_pipelines.manifest import load_antigravity_manifest
from mozg_pipelines.models import PackageDisposition

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAN_PATH = REPO_ROOT / "data/antigravity_migration.toml"

_EXPECTED_ORDER = (
    "mz-base",
    "mz-dev-pipe",
    "mz-research-pipe",
    "mz-dev-git",
    "mz-creative",
    "mz-funny",
    "mz-memory",
    "mz-handoff",
    "mz-design",
    "mz-knowledge",
    "mz-gov",
    "mz-rules",
    "mz-orchestrate",
    "mz-workspace",
)
_EXPECTED_DEPENDENCIES = {
    "mz-dev-pipe": ("mz-base",),
    "mz-research-pipe": ("mz-base", "mz-dev-pipe"),
    "mz-dev-git": ("mz-base",),
    "mz-creative": ("mz-base",),
    "mz-design": ("mz-base",),
    "mz-gov": ("mz-base",),
    "mz-orchestrate": ("mz-base", "mz-creative", "mz-dev-git", "mz-dev-pipe", "mz-research-pipe"),
}


def test_antigravity_plan_matches_marketplace_and_counts() -> None:
    plan = load_migration_plan(PLAN_PATH)
    report = validate_migration_plan(plan, REPO_ROOT)
    assert report.is_valid, [issue.message for issue in report.issues]

    packages = discover_packages(plan, REPO_ROOT)
    assert tuple(pkg.plan.name for pkg in packages) == _EXPECTED_ORDER
    assert {
        pkg.plan.name: pkg.plan.dependencies for pkg in packages if pkg.plan.dependencies
    } == _EXPECTED_DEPENDENCIES
    assert {
        pkg.plan.name for pkg in packages if pkg.plan.disposition is PackageDisposition.BLOCKED
    } == {"mz-rules", "mz-orchestrate"}

    total_skills = sum(len(pkg.skill_sources) for pkg in packages)
    total_roles = sum(len(pkg.role_sources) for pkg in packages)
    assert total_skills == 56
    assert total_roles == 107


def test_blocked_packages_refuse_antigravity_spec(tmp_path: Path) -> None:
    plan = load_migration_plan(PLAN_PATH)
    by_name = {pkg.plan.name: pkg for pkg in discover_packages(plan, REPO_ROOT)}
    for name in ("mz-rules", "mz-orchestrate"):
        with pytest.raises(MigrationInventoryError, match="blocked from Antigravity rendering"):
            build_antigravity_package_spec(by_name[name], REPO_ROOT, tmp_path / name)


def test_full_repo_render_and_agy_validate(tmp_path: Path) -> None:
    plan = load_migration_plan(PLAN_PATH)
    packages = discover_packages(plan, REPO_ROOT)
    has_agy = shutil.which("agy") is not None
    claude_pin = re.compile(
        r"\bmodel(?::[ \t]*|[ \t]+)(?:\*\*|`)?(?:fable|opus|sonnet|haiku)\b", re.I
    )

    rendered_names: list[str] = []
    for pkg in packages:
        if pkg.plan.disposition is PackageDisposition.BLOCKED:
            continue
        target = tmp_path / pkg.plan.name
        spec = build_antigravity_package_spec(pkg, REPO_ROOT, target)
        result = render_antigravity_package(spec)
        rendered_names.append(pkg.plan.name)

        manifest = load_antigravity_manifest(target / "plugin.json")
        assert manifest.name == pkg.plan.name
        assert manifest.logo == "assets/logo.png"
        assert (target / "assets/logo.png").is_file()
        assert len(result.agent_paths) == len(pkg.role_sources)

        for md_file in target.rglob("*.md"):
            text = md_file.read_text(encoding="utf-8")
            assert "Agent(" not in text, f"Unconverted Agent( in {md_file}"
            assert not claude_pin.search(text), f"Unconverted Claude model pin in {md_file}"

        if has_agy:
            check = validate_with_agy(target, strict=True)
            assert check.passed, f"agy validate failed for {pkg.plan.name}: {check}"

    assert len(rendered_names) == 12
    # optimize is enabled natively on Antigravity (unlike Codex).
    assert (tmp_path / "mz-dev-pipe/skills/optimize/SKILL.md").is_file()
    # disable-model-invocation is preserved on workspace-init.
    workspace_init = (tmp_path / "mz-workspace/skills/workspace-init/SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "disable-model-invocation: true" in workspace_init
    assert "@AGENTS.md" not in workspace_init
    # Native root hooks.json generated for all 4 hook plugins.
    for hook_plugin in ("mz-base", "mz-memory", "mz-knowledge", "mz-handoff"):
        hooks = json.loads((tmp_path / hook_plugin / "hooks.json").read_text(encoding="utf-8"))
        assert hook_plugin in hooks
    assert (
        "Stop"
        not in json.loads((tmp_path / "mz-handoff/hooks.json").read_text(encoding="utf-8"))[
            "mz-handoff"
        ]
    )
