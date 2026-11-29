from collections.abc import Callable
from pathlib import Path

import pytest

from mozg_pipelines.models import RoleResourceSpec
from mozg_pipelines.rendering import (
    CodexPackageSpec,
    RenderError,
    RenderFailure,
    render_codex_package,
)

ROLE_BODY = "Review only the supplied evidence and return the seeded defect.\n"
ISOLATION_REQUIREMENTS = (
    'Use fork_turns="none" for a new reviewer instance.',
    "Fresh history does not exclude ambient instructions, memory or hooks.",
    "If the required input boundary cannot be verified, report isolation: unavailable.",
    "Never issue VERDICT: PASS when a mandatory review has isolation: unavailable.",
)
type RolePackage = Callable[[str], CodexPackageSpec]


@pytest.fixture
def role_package(
    tmp_path: Path,
    package_spec_factory: Callable[[Path, str], CodexPackageSpec],
    write_skill: Callable[[Path, str], None],
) -> RolePackage:
    def create(extra_frontmatter: str) -> CodexPackageSpec:
        spec = package_spec_factory(tmp_path, "0.65.0")
        resource = RoleResourceSpec(
            role="pipeline-researcher",
            skill="ask",
            target="skills/ask/references/roles/pipeline-researcher.md",
        )
        spec = spec.model_copy(
            update={"catalog": spec.catalog.model_copy(update={"role_resources": (resource,)})}
        )
        write_skill(
            spec.source_root / spec.catalog.skills[0].source / "SKILL.md",
            "Delegate through Agent(pipeline-researcher).\n",
        )
        role = spec.source_root / spec.catalog.roles[0].source
        role.parent.mkdir(parents=True, exist_ok=True)
        role.write_text(
            "---\nname: pipeline-researcher\n"
            "description: Reviews evidence for defects.\n"
            f"{extra_frontmatter}---\n\n{ROLE_BODY}",
            encoding="utf-8",
        )
        return spec

    return create


def test_codex_role_keeps_required_isolation_after_frontmatter_is_removed(
    role_package: RolePackage,
) -> None:
    spec = role_package("omitClaudeMd: true\n")

    result = render_codex_package(spec)

    rendered = (spec.package_root / result.role_resource_paths[0]).read_text(encoding="utf-8")
    assert ROLE_BODY in rendered
    for requirement in ISOLATION_REQUIREMENTS:
        assert requirement in rendered
    assert "omitClaudeMd: true" not in rendered


@pytest.mark.parametrize("extra", ["", "omitClaudeMd: false\n", "memory: project\n"])
def test_context_aware_roles_remain_body_only(role_package: RolePackage, extra: str) -> None:
    spec = role_package(extra)

    result = render_codex_package(spec)

    rendered = (spec.package_root / result.role_resource_paths[0]).read_text(encoding="utf-8")
    assert rendered == ROLE_BODY


@pytest.mark.parametrize("scope", ["project", "user", "local"])
def test_isolated_role_with_persistent_memory_is_rejected(
    role_package: RolePackage, scope: str
) -> None:
    spec = role_package(f"omitClaudeMd: true\nmemory: {scope}\n")

    with pytest.raises(RenderError) as caught:
        render_codex_package(spec)

    assert caught.value.kind is RenderFailure.INVALID_FRONTMATTER
    assert not spec.package_root.exists()


@pytest.mark.parametrize("value", ['"true"', '"false"', "1", "0", "null", "[]"])
def test_ambiguous_omission_flags_cannot_silently_weaken_isolation(
    role_package: RolePackage, value: str
) -> None:
    spec = role_package(f"omitClaudeMd: {value}\n")

    with pytest.raises(RenderError) as caught:
        render_codex_package(spec)

    assert caught.value.kind is RenderFailure.INVALID_FRONTMATTER
    assert not spec.package_root.exists()


def test_isolated_role_cannot_preload_skills_from_unlisted_context(
    role_package: RolePackage,
) -> None:
    spec = role_package("omitClaudeMd: true\nskills: [project-history]\n")

    with pytest.raises(RenderError) as caught:
        render_codex_package(spec)

    assert caught.value.kind is RenderFailure.INVALID_FRONTMATTER


def test_malformed_frontmatter_cannot_drop_isolation_in_required_field_fallback(
    role_package: RolePackage,
) -> None:
    spec = role_package("omitClaudeMd: true\ninvalid: [unfinished\n")

    with pytest.raises(RenderError) as caught:
        render_codex_package(spec)

    assert caught.value.kind is RenderFailure.INVALID_FRONTMATTER
    assert not spec.package_root.exists()


@pytest.mark.parametrize(
    "key",
    ["'omitClaudeMd'", '"omitClaudeMd"', r'"omit\u0043laudeMd"', r'"omit\x43laudeMd"'],
)
def test_quoted_isolation_key_cannot_disappear_during_malformed_yaml_recovery(
    role_package: RolePackage, key: str
) -> None:
    spec = role_package(f"{key}: true\ninvalid: [unfinished\n")

    with pytest.raises(RenderError) as caught:
        render_codex_package(spec)

    assert caught.value.kind is RenderFailure.INVALID_FRONTMATTER
    assert not spec.package_root.exists()


@pytest.mark.parametrize(
    ("first_key", "second_key"),
    [
        ("omitClaudeMd", "omitClaudeMd"),
        ('"omitClaudeMd"', "'omitClaudeMd'"),
        ("'omitClaudeMd'", "omitClaudeMd"),
        ("omitClaudeMd", '"omitClaudeMd"'),
    ],
)
@pytest.mark.parametrize(("first", "second"), [("true", "false"), ("false", "true")])
def test_duplicate_isolation_keys_cannot_override_the_required_boundary(
    role_package: RolePackage, first_key: str, second_key: str, first: str, second: str
) -> None:
    spec = role_package(f"{first_key}: {first}\n{second_key}: {second}\n")

    with pytest.raises(RenderError) as caught:
        render_codex_package(spec)

    assert caught.value.kind is RenderFailure.INVALID_FRONTMATTER
    assert not spec.package_root.exists()


@pytest.mark.parametrize(
    "duplicates",
    [
        "memory: project\nmemory: null\n",
        "\"memory\": project\n'memory': null\n",
        "skills: [private-history]\nskills: []\n",
        "\"skills\": [private-history]\n'skills': []\n",
    ],
)
def test_duplicate_context_keys_cannot_hide_isolated_role_conflicts(
    role_package: RolePackage, duplicates: str
) -> None:
    spec = role_package(f"omitClaudeMd: true\n{duplicates}")

    with pytest.raises(RenderError) as caught:
        render_codex_package(spec)

    assert caught.value.kind is RenderFailure.INVALID_FRONTMATTER
    assert not spec.package_root.exists()
