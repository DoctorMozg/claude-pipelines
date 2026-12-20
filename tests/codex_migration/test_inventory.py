import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from mozg_pipelines.inventory import (
    MigrationInventoryError,
    MigrationPlanLoadError,
    MigrationPlanLoadFailure,
    build_codex_package_spec,
    discover_packages,
    load_migration_plan,
    validate_migration_plan,
)
from mozg_pipelines.models import (
    HookEvent,
    HookScriptAdapter,
    MigrationPlan,
    PackageDisposition,
    PackagePlanSpec,
)
from mozg_pipelines.rendering import render_codex_package

_REPOSITORY_ROOT = Path(__file__).parents[2]
_PLAN_PATH = _REPOSITORY_ROOT / "data/codex_migration.toml"
# set_versions.sh writes one version everywhere, so a bump must not break these tests.
_MARKETPLACE_VERSION = json.loads(
    (_REPOSITORY_ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8")
)["metadata"]["version"]
# Each dependent package names the packages that own the agents and files it dispatches.
_EXPECTED_DEPENDENCIES = {
    "mz-dev-pipe": ("mz-base",),
    "mz-research-pipe": ("mz-base", "mz-dev-pipe"),
    "mz-dev-git": ("mz-base",),
    "mz-creative": ("mz-base",),
    "mz-gov": ("mz-base",),
    "mz-design": ("mz-base",),
}


def test_migration_plan_covers_the_canonical_marketplace() -> None:
    plan = load_migration_plan(_PLAN_PATH)

    report = validate_migration_plan(plan, _REPOSITORY_ROOT)
    packages = discover_packages(plan, _REPOSITORY_ROOT)

    assert report.is_valid is True
    assert tuple(package.plan.name for package in packages) == (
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
    assert sum(len(package.skill_sources) for package in packages) == 55
    assert sum(len(package.role_sources) for package in packages) == 107
    assert {
        package.plan.name
        for package in packages
        if package.plan.disposition is PackageDisposition.BLOCKED
    } == {"mz-rules", "mz-orchestrate"}
    assert {
        package.plan.name: package.plan.dependencies
        for package in packages
        if package.plan.disposition is PackageDisposition.DEPENDENT
    } == _EXPECTED_DEPENDENCIES
    assert {package.source_manifest.version for package in packages} == {_MARKETPLACE_VERSION}


def test_migration_plan_rejects_marketplace_membership_drift() -> None:
    plan = load_migration_plan(_PLAN_PATH)
    changed_plan = plan.model_copy(update={"packages": plan.packages[1:]})

    report = validate_migration_plan(changed_plan, _REPOSITORY_ROOT)

    assert tuple(issue.code for issue in report.issues) == ("marketplace-plan-mismatch",)


def test_migration_plan_excludes_skills_that_cannot_run_under_codex() -> None:
    plan = load_migration_plan(_PLAN_PATH)

    packages = discover_packages(plan, _REPOSITORY_ROOT)

    assert {
        package.plan.name: package.plan.excluded_skills
        for package in packages
        if package.plan.excluded_skills
    } == {"mz-dev-pipe": ("optimize",)}
    # init-rules lives alone in mz-rules, which is blocked from rendering instead.
    renderable_skill_names = {
        Path(source).parent.name
        for package in packages
        if package.plan.disposition is not PackageDisposition.BLOCKED
        for source in package.skill_sources
    }
    assert renderable_skill_names.isdisjoint({"init-rules", "optimize"})


def test_migration_plan_rejects_unknown_excluded_skill() -> None:
    plan = load_migration_plan(_PLAN_PATH)
    stale_package = plan.packages[0].model_copy(update={"excluded_skills": ("no-such-skill",)})
    changed_plan = plan.model_copy(update={"packages": (stale_package, *plan.packages[1:])})

    report = validate_migration_plan(changed_plan, _REPOSITORY_ROOT)

    assert tuple(issue.code for issue in report.issues) == ("unknown-excluded-skill",)
    with pytest.raises(MigrationInventoryError, match="no-such-skill"):
        discover_packages(changed_plan, _REPOSITORY_ROOT)


def test_package_plan_rejects_duplicate_excluded_skills() -> None:
    with pytest.raises(ValidationError, match="duplicate excluded skill: optimize"):
        PackagePlanSpec(
            name="mz-dev-pipe",
            disposition=PackageDisposition.READY,
            excluded_skills=("optimize", "optimize"),
        )


def _write_marketplace(root: Path, *names: str) -> MigrationPlan:
    (root / ".claude-plugin").mkdir()
    plugins = [{"name": name, "source": f"./{name}"} for name in names]
    (root / ".claude-plugin/marketplace.json").write_text(
        json.dumps({"owner": {"name": "Owner"}, "plugins": plugins}), encoding="utf-8"
    )
    for name in names:
        manifest_dir = root / name / ".claude-plugin"
        manifest_dir.mkdir(parents=True)
        (manifest_dir / "plugin.json").write_text(
            json.dumps({"name": name, "version": "1.0.0", "description": "Example."}),
            encoding="utf-8",
        )
    return MigrationPlan(
        schema_version=1,
        source_marketplace=".claude-plugin/marketplace.json",
        packages=tuple(
            PackagePlanSpec(name=name, disposition=PackageDisposition.READY) for name in names
        ),
    )


def test_migration_plan_reads_manifest_only_from_claude_plugin_dir(tmp_path: Path) -> None:
    plan = _write_marketplace(tmp_path, "mz-x")
    manifest = tmp_path / "mz-x/.claude-plugin/plugin.json"
    legacy_manifest = manifest.rename(tmp_path / "mz-x/plugin.json")

    legacy_report = validate_migration_plan(plan, tmp_path)
    legacy_manifest.rename(manifest)
    packages = discover_packages(plan, tmp_path)

    assert tuple(issue.code for issue in legacy_report.issues) == ("invalid-package-manifest",)
    assert packages[0].source_manifest.version == "1.0.0"


def _dependent(name: str, *dependencies: str) -> PackagePlanSpec:
    return PackagePlanSpec(
        name=name, disposition=PackageDisposition.DEPENDENT, dependencies=dependencies
    )


class TestPackageDependencies:
    def test_manifest_dependencies_must_match_the_codex_plan(self, tmp_path: Path) -> None:
        ready_plan = _write_marketplace(tmp_path, "mz-base", "mz-x")
        manifest_path = tmp_path / "mz-x/.claude-plugin/plugin.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_path.write_text(
            json.dumps({**manifest, "dependencies": ["mz-base"]}), encoding="utf-8"
        )
        dependent_plan = MigrationPlan(
            schema_version=1,
            source_marketplace=ready_plan.source_marketplace,
            packages=(ready_plan.packages[0], _dependent("mz-x", "mz-base")),
        )

        report = validate_migration_plan(ready_plan, tmp_path)

        assert tuple(issue.code for issue in report.issues) == ("manifest-dependency-mismatch",)
        assert "mz-x" in report.issues[0].message
        assert validate_migration_plan(dependent_plan, tmp_path).is_valid is True

    def test_dependency_order_does_not_count_as_drift(self, tmp_path: Path) -> None:
        base_plan = _write_marketplace(tmp_path, "mz-base", "mz-y", "mz-x")
        manifest_path = tmp_path / "mz-x/.claude-plugin/plugin.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_path.write_text(
            json.dumps({**manifest, "dependencies": ["mz-y", "mz-base"]}), encoding="utf-8"
        )
        plan = MigrationPlan(
            schema_version=1,
            source_marketplace=base_plan.source_marketplace,
            packages=(*base_plan.packages[:2], _dependent("mz-x", "mz-base", "mz-y")),
        )

        assert validate_migration_plan(plan, tmp_path).is_valid is True

    def test_plan_rejects_a_dependency_cycle(self) -> None:
        with pytest.raises(
            ValidationError, match=r"dependency cycle: (mz-a -> mz-b -> mz-a|mz-b -> mz-a -> mz-b)"
        ):
            MigrationPlan(
                schema_version=1,
                source_marketplace=".claude-plugin/marketplace.json",
                packages=(_dependent("mz-a", "mz-b"), _dependent("mz-b", "mz-a")),
            )


class TestSharedFolderDiscovery:
    def test_real_and_linked_shared_folders_reach_the_catalog(self, tmp_path: Path) -> None:
        plan = _write_marketplace(tmp_path, "mz-base", "mz-x")
        (tmp_path / "mz-base/shared").mkdir()
        (tmp_path / "mz-base/shared/scope.md").write_text("Scope.\n", encoding="utf-8")
        (tmp_path / "mz-x/shared").symlink_to("../mz-base/shared", target_is_directory=True)

        packages = discover_packages(plan, tmp_path)
        specs = tuple(
            build_codex_package_spec(package, tmp_path, tmp_path / "out" / package.plan.name)
            for package in packages
        )

        assert tuple(package.shared_root for package in packages) == (
            "mz-base/shared",
            "mz-x/shared",
        )
        assert tuple(spec.catalog.shared_root for spec in specs) == (
            "mz-base/shared",
            "mz-x/shared",
        )

    def test_plugin_without_shared_folder_has_no_shared_root(self, tmp_path: Path) -> None:
        plan = _write_marketplace(tmp_path, "mz-x")

        package = discover_packages(plan, tmp_path)[0]
        spec = build_codex_package_spec(package, tmp_path, tmp_path / "out")

        assert package.shared_root is None
        assert spec.catalog.shared_root is None

    def test_dangling_shared_link_is_kept_for_the_validator_to_reject(self, tmp_path: Path) -> None:
        plan = _write_marketplace(tmp_path, "mz-x")
        (tmp_path / "mz-x/shared").symlink_to("../mz-base/shared", target_is_directory=True)

        assert discover_packages(plan, tmp_path)[0].shared_root == "mz-x/shared"

    def test_shared_file_in_place_of_a_folder_is_ignored(self, tmp_path: Path) -> None:
        plan = _write_marketplace(tmp_path, "mz-x")
        (tmp_path / "mz-x/shared").write_text("not a folder\n", encoding="utf-8")

        assert discover_packages(plan, tmp_path)[0].shared_root is None


def test_script_sources_skip_python_bytecode_caches(tmp_path: Path) -> None:
    plan = _write_marketplace(tmp_path, "mz-x")
    cache = tmp_path / "mz-x/scripts/__pycache__"
    cache.mkdir(parents=True)
    (tmp_path / "mz-x/scripts/check.py").write_text("print('ok')\n", encoding="utf-8")
    (cache / "check.cpython-314.pyc").write_bytes(b"\xe3\x00\xff")

    assert discover_packages(plan, tmp_path)[0].script_sources == ("mz-x/scripts/check.py",)


def test_load_migration_plan_reports_missing_file(tmp_path: Path) -> None:
    missing_plan = tmp_path / "missing.toml"

    with pytest.raises(MigrationPlanLoadError) as caught:
        load_migration_plan(missing_plan)

    assert caught.value.path == missing_plan
    assert caught.value.kind is MigrationPlanLoadFailure.MISSING


def test_renderable_packages_build_complete_codex_specs(tmp_path: Path) -> None:
    plan = load_migration_plan(_PLAN_PATH)
    packages = discover_packages(plan, _REPOSITORY_ROOT)
    renderable_packages = tuple(
        package
        for package in packages
        if package.plan.disposition is not PackageDisposition.BLOCKED
    )

    specs = tuple(
        build_codex_package_spec(package, _REPOSITORY_ROOT, tmp_path / package.plan.name)
        for package in renderable_packages
    )

    assert tuple(spec.catalog.suite_name for spec in specs) == (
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
        "mz-workspace",
    )
    for package, spec in zip(renderable_packages, specs, strict=True):
        role_names = tuple(Path(source).stem for source in package.role_sources)

        assert spec.source_root == _REPOSITORY_ROOT
        assert spec.package_root == tmp_path / package.plan.name
        assert spec.version == _MARKETPLACE_VERSION
        assert spec.description == package.source_manifest.description
        assert spec.author_name == "Stanislav Gonorovskii"
        assert tuple(role.name for role in spec.catalog.roles) == role_names
        assert all(skill.roles == role_names for skill in spec.catalog.skills)
        assert len(spec.catalog.role_resources) == len(spec.catalog.skills) * len(role_names)

    assert {
        spec.catalog.suite_name: spec.catalog.dependencies
        for spec in specs
        if spec.catalog.dependencies
    } == _EXPECTED_DEPENDENCIES

    hook_specs = {
        spec.catalog.suite_name: spec.catalog.hooks[0] for spec in specs if spec.catalog.hooks
    }
    assert tuple(hook_specs) == ("mz-base", "mz-memory", "mz-handoff", "mz-knowledge")
    memory_hook = hook_specs["mz-memory"]
    assert tuple(
        (mapping.source_event, mapping.target_event) for mapping in memory_hook.events
    ) == ((HookEvent.POST_TOOL_USE, HookEvent.USER_PROMPT_SUBMIT),)
    memory_scripts = next(
        spec.catalog.scripts for spec in specs if spec.catalog.suite_name == "mz-memory"
    )
    assert HookScriptAdapter.USER_PROMPT_JOURNAL in {script.adapter for script in memory_scripts}


def test_blocked_package_cannot_build_a_codex_spec(
    tmp_path: Path,
) -> None:
    plan = load_migration_plan(_PLAN_PATH)
    packages = discover_packages(plan, _REPOSITORY_ROOT)
    package = next(item for item in packages if item.plan.name == "mz-base")
    package = package.model_copy(
        update={
            "plan": package.plan.model_copy(
                update={"disposition": PackageDisposition.BLOCKED, "blockers": ("test",)}
            )
        }
    )

    with pytest.raises(MigrationInventoryError, match="blocked from Codex rendering"):
        build_codex_package_spec(package, _REPOSITORY_ROOT, tmp_path / package.plan.name)


def test_renderable_packages_render_from_canonical_sources(tmp_path: Path) -> None:
    plan = load_migration_plan(_PLAN_PATH)
    packages = discover_packages(plan, _REPOSITORY_ROOT)
    renderable_packages = tuple(
        package
        for package in packages
        if package.plan.disposition is not PackageDisposition.BLOCKED
    )

    results = tuple(
        render_codex_package(
            build_codex_package_spec(package, _REPOSITORY_ROOT, tmp_path / package.plan.name)
        )
        for package in renderable_packages
    )

    assert tuple(result.package_root.name for result in results) == tuple(
        package.plan.name for package in renderable_packages
    )
    assert sum(len(result.skill_paths) for result in results) == sum(
        len(package.skill_sources) for package in renderable_packages
    )
    assert sum(len(result.role_resource_paths) for result in results) == sum(
        len(package.skill_sources) * len(package.role_sources) for package in renderable_packages
    )
    assert sum(len(result.hook_paths) for result in results) == 4
    assert sum(len(result.script_paths) for result in results) == sum(
        len(package.script_sources) for package in renderable_packages
    )
    assert {
        result.package_root.name
        for result in results
        if result.dependency_contract_path is not None
    } == set(_EXPECTED_DEPENDENCIES)

    rendered_contents = "\n".join(
        file_path.read_text(encoding="utf-8")
        for result in results
        for file_path in result.package_root.rglob("*")
        if file_path.is_file() and file_path.suffix in {".json", ".md", ".sh"}
    )
    assert "Agent(" not in rendered_contents
    assert "Agent(s)" not in rendered_contents
    assert not re.search(
        r"\bmodel[: \t]+(?:\*\*|`)?(?:opus|sonnet|haiku)(?![\w-])", rendered_contents, re.I
    )

    rendered_hooks = {
        result.package_root.name: json.loads(
            (result.package_root / result.hook_paths[0]).read_text(encoding="utf-8")
        )["hooks"]
        for result in results
        if result.hook_paths
    }
    assert {
        package_name: {
            event: tuple(command["command"] for group in groups for command in group["hooks"])
            for event, groups in hooks.items()
        }
        for package_name, hooks in rendered_hooks.items()
    } == {
        "mz-base": {
            "PostToolUse": ('"${PLUGIN_ROOT}"/scripts/worker-budget-hook.sh',),
            "SessionStart": ('"${PLUGIN_ROOT}"/scripts/worker-budget-hook.sh',),
        },
        "mz-memory": {
            "SessionStart": ('"${PLUGIN_ROOT}"/scripts/memory-inject.sh',),
            "UserPromptSubmit": (
                '"${PLUGIN_ROOT}"/scripts/journal-capture.sh',
                '"${PLUGIN_ROOT}"/scripts/memory-prompt-inject.sh',
            ),
            "SessionEnd": ('"${PLUGIN_ROOT}"/scripts/memory-capture.sh',),
        },
        "mz-handoff": {
            "SessionStart": ('"${PLUGIN_ROOT}"/scripts/handoff-session.sh',),
            "Stop": ('"${PLUGIN_ROOT}"/scripts/handoff-stop.sh',),
        },
        "mz-knowledge": {
            "PostToolUse": ('"${PLUGIN_ROOT}"/scripts/frontmatter-normalize.sh',),
            "SessionStart": ('"${PLUGIN_ROOT}"/scripts/vault-context.sh',),
        },
    }
    assert rendered_hooks["mz-memory"]["SessionStart"][0]["matcher"] == "startup|clear|compact"
    assert [group["matcher"] for group in rendered_hooks["mz-knowledge"]["PostToolUse"]] == [
        "apply_patch",
    ]
    assert all(
        "once" not in handler and "if" not in handler
        for hooks in rendered_hooks.values()
        for groups in hooks.values()
        for group in groups
        for handler in group["hooks"]
    )
