from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from mozg_pipelines.inventory import (
    build_codex_package_spec,
    discover_packages,
    load_migration_plan,
)
from mozg_pipelines.models import (
    ExactTransformSpec,
    HookEvent,
    HookEventMapping,
    HookScriptAdapter,
    HookSpec,
    RoleResourceSpec,
    ScriptSpec,
)
from mozg_pipelines.rendering import (
    CodexPackageSpec,
    RenderError,
    RenderFailure,
    render_codex_package,
)
from mozg_pipelines.validation import validate_package
from tests.mz_base.test_question_review import assert_review_inputs

if TYPE_CHECKING:
    from tests.codex_migration.conftest import SourceTree


def test_question_review_inputs(tmp_path: Path) -> None:
    repository = Path(__file__).parents[2]
    plan = load_migration_plan(repository / "data/codex_migration.toml")
    package = next(
        item for item in discover_packages(plan, repository) if item.plan.name == "mz-base"
    )
    target = tmp_path / "mz-base"
    render_codex_package(build_codex_package_spec(package, repository, target))
    for skill in ("construct-skill", "using-mozg-pipelines"):
        assert_review_inputs(target, target / f"skills/{skill}/references/roles", "${PLUGIN_ROOT}")


def test_renderer_builds_portable_plugin_and_embedded_role_resources(
    tmp_path: Path,
    package_spec_factory: Callable[[Path, str], CodexPackageSpec],
    write_role: Callable[[Path], None],
) -> None:
    spec = package_spec_factory(tmp_path, "0.49.0")
    catalog = spec.catalog.model_copy(
        update={
            "transforms": (
                ExactTransformSpec(
                    source="plugins/mz-dev-pipe/skills/ask/phases/research.md",
                    match="Research the requested topic.",
                    replacement="Review the user's request.",
                ),
            ),
            "role_resources": (
                RoleResourceSpec(
                    role="pipeline-researcher",
                    skill="ask",
                    target="skills/ask/references/roles/pipeline-researcher.md",
                ),
            ),
        }
    )
    spec = spec.model_copy(update={"catalog": catalog})
    skill_root = spec.source_root / spec.catalog.skills[0].source
    skill_root.mkdir(parents=True)
    (skill_root / "SKILL.md").write_text(
        """---
name: ask
description: Research a codebase question.
argument-hint: <question>
model: sonnet
allowed-tools: Agent, Read, TaskCreate
---

Use $ARGUMENTS. AskUserQuestion before TaskCreate.
Use WebSearch and WebFetch. Read ${CLAUDE_PLUGIN_ROOT}, CLAUDE.md, and .claude/rules.
Bundled files live under ${CLAUDE_SKILL_DIR}/references.
Coordinate Agent(s), then delegate through Agent(pipeline-researcher).
Under T3, load `mcp__t3-code__send_to_user` with ToolSearch.
""",
        encoding="utf-8",
    )
    phase_path = skill_root / "phases/research.md"
    phase_path.parent.mkdir()
    phase_path.write_text(
        "Research the requested topic.\n"
        "Run the review (model: **opus**, as pinned).\n"
        "Run the research (model: `sonnet`, overriding its opus pin).\n"
        "Run the checks (model: haiku).\n"
        "Use model **opus** for the second review.\n"
        "Keep the role's Claude alias and provider ID: sonnet, claude-sonnet-5-5.\n",
        encoding="utf-8",
    )
    write_role(spec.source_root / spec.catalog.roles[0].source)

    result = render_codex_package(spec)

    assert result.package_root == spec.package_root
    assert result.skill_paths == (Path("skills/ask/SKILL.md"),)
    assert result.role_resource_paths == (
        Path("skills/ask/references/roles/pipeline-researcher.md"),
    )
    manifest: object = json.loads((spec.package_root / "plugin.json").read_text(encoding="utf-8"))
    assert manifest == {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name": "mozg-pipelines",
        "version": "0.49.0",
        "description": "Provider-native development and research pipelines for Codex.",
        "author": {"name": "DoctorMozg"},
        "extensions": {
            "com.openai": {
                "interface": {
                    "displayName": "Mozg Pipelines",
                    "shortDescription": "Use Mozg Pipelines skills in Codex.",
                    "longDescription": (
                        "Provider-native development and research pipelines for Codex."
                    ),
                    "developerName": "DoctorMozg",
                    "category": "Developer Tools",
                    "capabilities": ["Interactive", "Write"],
                    "defaultPrompt": ["Help me choose a Mozg pipeline."],
                }
            }
        },
    }
    rendered_skill = (spec.package_root / result.skill_paths[0]).read_text(encoding="utf-8")
    assert rendered_skill.startswith(
        '---\nname: "ask"\ndescription: "Research a codebase question."\n---\n'
    )
    assert "argument-hint" not in rendered_skill
    assert "model: sonnet" not in rendered_skill
    assert "allowed-tools" not in rendered_skill
    assert (spec.package_root / "skills/ask/phases/research.md").read_text(encoding="utf-8") == (
        "Review the user's request.\n"
        "Run the review (model: **gpt-6.2-sol**, as pinned).\n"
        "Run the research (model: `gpt-6.1-terra`, overriding its opus pin).\n"
        "Run the checks (model: gpt-6-luna).\n"
        "Use model **gpt-6.2-sol** for the second review.\n"
        "Keep the role's Claude alias and provider ID: sonnet, claude-sonnet-5-5.\n"
    )
    assert "the user's request" in rendered_skill
    assert "ask the user directly" in rendered_skill
    assert "record the task in the active goal" in rendered_skill
    assert "web search" in rendered_skill
    assert "web fetch" in rendered_skill
    assert "${PLUGIN_ROOT}" in rendered_skill
    assert "<directory containing this SKILL.md>/references" in rendered_skill
    assert "AGENTS.md" in rendered_skill
    assert ".codex/rules" in rendered_skill
    assert "Coordinate Codex subagent(s)" in rendered_skill
    assert (
        "delegate to a Codex subagent using the pipeline-researcher role prompt" in rendered_skill
    )
    assert "$ARGUMENTS" not in rendered_skill
    assert "AskUserQuestion" not in rendered_skill
    assert "TaskCreate" not in rendered_skill
    assert "WebSearch" not in rendered_skill
    assert "WebFetch" not in rendered_skill
    assert "${CLAUDE_PLUGIN_ROOT}" not in rendered_skill
    assert "${CLAUDE_SKILL_DIR}" not in rendered_skill
    assert "CLAUDE.md" not in rendered_skill
    assert ".claude/rules" not in rendered_skill
    assert "Agent(pipeline-researcher)" not in rendered_skill
    assert "Under T3, load `send_to_user` with tool search." in rendered_skill
    assert "mcp__t3-code__" not in rendered_skill
    assert (spec.package_root / result.role_resource_paths[0]).read_text(
        encoding="utf-8"
    ) == "Research the repository and return evidence-backed findings.\n"
    assert not (spec.package_root / "agents").exists()
    assert validate_package(spec.catalog, spec.policy, spec.package_root).is_valid is True


def test_renderer_refuses_to_replace_an_existing_target(
    tmp_path: Path,
    package_spec_factory: Callable[[Path, str], CodexPackageSpec],
) -> None:
    spec = package_spec_factory(tmp_path, "0.49.0")
    spec.package_root.mkdir(parents=True)

    with pytest.raises(RenderError) as caught:
        render_codex_package(spec)

    assert caught.value.kind is RenderFailure.TARGET_EXISTS


type HookPackageBuilder = Callable[
    [tuple[HookEventMapping, ...], dict[str, object]], CodexPackageSpec
]

_MEMORY_SCRIPT_SOURCES = {
    "journal-capture.sh": "legacy journal script\n",
    "memory-inject.sh": 'echo "${CLAUDE_PLUGIN_ROOT}"\n',
}


def _command(script: str) -> dict[str, object]:
    return {"command": f"${{CLAUDE_PLUGIN_ROOT}}/scripts/{script}", "type": "command"}


@pytest.fixture
def hook_package(
    tmp_path: Path,
    package_spec_factory: Callable[[Path, str], CodexPackageSpec],
    write_role: Callable[[Path], None],
    write_skill: Callable[[Path, str], None],
) -> HookPackageBuilder:
    def build(
        events: tuple[HookEventMapping, ...], source_hooks: dict[str, object]
    ) -> CodexPackageSpec:
        spec = package_spec_factory(tmp_path, "0.49.0")
        hook = HookSpec(
            source="plugins/mz-memory/hooks/hooks.json",
            target="hooks/hooks.json",
            events=events,
        )
        scripts = (
            ScriptSpec(
                source="plugins/mz-memory/scripts/journal-capture.sh",
                target="scripts/journal-capture.sh",
                adapter=HookScriptAdapter.USER_PROMPT_JOURNAL,
            ),
            ScriptSpec(
                source="plugins/mz-memory/scripts/memory-inject.sh",
                target="scripts/memory-inject.sh",
            ),
        )
        catalog = spec.catalog.model_copy(update={"hooks": (hook,), "scripts": scripts})
        spec = spec.model_copy(update={"catalog": catalog})
        write_skill(
            spec.source_root / spec.catalog.skills[0].source / "SKILL.md",
            "Use provider-neutral execution.\n",
        )
        write_role(spec.source_root / spec.catalog.roles[0].source)

        source_hook = spec.source_root / hook.source
        source_hook.parent.mkdir(parents=True)
        source_hook.write_text(json.dumps({"hooks": source_hooks}), encoding="utf-8")
        scripts_dir = spec.source_root / "plugins/mz-memory/scripts"
        scripts_dir.mkdir(parents=True)
        for script, contents in _MEMORY_SCRIPT_SOURCES.items():
            path = scripts_dir / script
            path.write_text(contents, encoding="utf-8")
            path.chmod(0o755)
        return spec

    return build


def test_renderer_adapts_hook_events_and_scripts_for_codex(
    hook_package: HookPackageBuilder,
) -> None:
    spec = hook_package(
        (
            HookEventMapping(
                source_event=HookEvent.POST_TOOL_USE,
                target_event=HookEvent.USER_PROMPT_SUBMIT,
            ),
            HookEventMapping(source_event=HookEvent.PRE_COMPACT, target_event=None),
        ),
        {
            "PostToolUse": [
                {"matcher": "AskUserQuestion", "hooks": [_command("journal-capture.sh")]}
            ],
            "PreCompact": [{"hooks": [_command("handover.sh")]}],
            "SessionStart": [
                {
                    "matcher": "startup|clear|compact",
                    "hooks": [{**_command("memory-inject.sh"), "once": True}],
                }
            ],
        },
    )

    result = render_codex_package(spec)

    assert result.hook_paths == (Path("hooks/hooks.json"),)
    assert result.script_paths == (
        Path("scripts/journal-capture.sh"),
        Path("scripts/memory-inject.sh"),
    )
    rendered_hooks: object = json.loads(
        (spec.package_root / "hooks/hooks.json").read_text(encoding="utf-8")
    )
    assert rendered_hooks == {
        "hooks": {
            "UserPromptSubmit": [
                {
                    "hooks": [
                        {
                            "command": "${PLUGIN_ROOT}/scripts/journal-capture.sh",
                            "type": "command",
                        }
                    ]
                }
            ],
            "SessionStart": [
                {
                    "matcher": "startup|clear|compact",
                    "hooks": [
                        {
                            "command": "${PLUGIN_ROOT}/scripts/memory-inject.sh",
                            "type": "command",
                        }
                    ],
                }
            ],
        }
    }
    journal_script = (spec.package_root / "scripts/journal-capture.sh").read_text(encoding="utf-8")
    assert "UserPromptSubmit" in journal_script
    assert ".prompt" in journal_script
    assert "AskUserQuestion" not in journal_script
    assert (spec.package_root / "scripts/memory-inject.sh").read_text(encoding="utf-8") == (
        'echo "${PLUGIN_ROOT}"\n'
    )
    assert validate_package(spec.catalog, spec.policy, spec.package_root).is_valid is True


def test_renderer_keeps_only_codex_handler_fields(hook_package: HookPackageBuilder) -> None:
    handler = {
        **_command("memory-inject.sh"),
        "if": "Write(//**/*.md)",
        "once": True,
        "timeout": 5,
        "statusMessage": "Injecting",
    }
    spec = hook_package((), {"PostToolUse": [{"matcher": "Write", "hooks": [handler]}]})

    render_codex_package(spec)

    rendered: dict[str, Any] = json.loads(
        (spec.package_root / "hooks/hooks.json").read_text(encoding="utf-8")
    )
    assert rendered["hooks"]["PostToolUse"] == [
        {
            "matcher": "apply_patch",
            "hooks": [
                {
                    "command": "${PLUGIN_ROOT}/scripts/memory-inject.sh",
                    "type": "command",
                    "timeout": 5,
                    "statusMessage": "Injecting",
                }
            ],
        }
    ]


def test_renderer_rejects_unsupported_hook_event_move(
    hook_package: HookPackageBuilder,
) -> None:
    spec = hook_package(
        (
            HookEventMapping(
                source_event=HookEvent.POST_COMPACT, target_event=HookEvent.SESSION_START
            ),
        ),
        {"PostCompact": [{"hooks": [_command("memory-inject.sh")]}]},
    )

    with pytest.raises(RenderError, match="PostCompact -> SessionStart") as caught:
        render_codex_package(spec)

    assert caught.value.kind is RenderFailure.INVALID_SOURCE
    assert not spec.package_root.exists()


def test_renderer_ships_scripts_of_a_package_without_hooks(
    tmp_path: Path,
    package_spec_factory: Callable[[Path, str], CodexPackageSpec],
    write_role: Callable[[Path], None],
    write_skill: Callable[[Path, str], None],
) -> None:
    spec = package_spec_factory(tmp_path, "0.49.0")
    script = ScriptSpec(source="plugins/mz-creative/scripts/check.sh", target="scripts/check.sh")
    spec = spec.model_copy(
        update={"catalog": spec.catalog.model_copy(update={"scripts": (script,)})}
    )
    write_skill(spec.source_root / spec.catalog.skills[0].source / "SKILL.md", "Run the check.\n")
    write_role(spec.source_root / spec.catalog.roles[0].source)
    source = spec.source_root / script.source
    source.parent.mkdir(parents=True)
    source.write_text('exec "${CLAUDE_PLUGIN_ROOT}/lib.sh"\n', encoding="utf-8")
    source.chmod(0o755)

    result = render_codex_package(spec)

    rendered = spec.package_root / script.target
    assert (result.hook_paths, result.script_paths) == ((), (Path("scripts/check.sh"),))
    assert rendered.read_text(encoding="utf-8") == 'exec "${PLUGIN_ROOT}/lib.sh"\n'
    assert rendered.stat().st_mode & 0o111
    assert validate_package(spec.catalog, spec.policy, spec.package_root).is_valid is True


def test_renderer_writes_dependency_contract_for_external_role_guidance(
    tmp_path: Path,
    package_spec_factory: Callable[[Path, str], CodexPackageSpec],
    write_role: Callable[[Path], None],
    write_skill: Callable[[Path, str], None],
) -> None:
    spec = package_spec_factory(tmp_path, "0.49.0")
    spec = spec.model_copy(
        update={"catalog": spec.catalog.model_copy(update={"dependencies": ("mz-dev-pipe",)})}
    )
    skill_root = spec.source_root / spec.catalog.skills[0].source
    write_skill(skill_root / "SKILL.md", "Delegate through Agent(external-researcher).\n")
    write_role(spec.source_root / spec.catalog.roles[0].source)

    result = render_codex_package(spec)

    assert result.dependency_contract_path == Path("mozg-dependencies.json")
    contract: object = json.loads(
        (spec.package_root / result.dependency_contract_path).read_text(encoding="utf-8")
    )
    assert contract == {
        "schema_version": 1,
        "requires": [
            {
                "plugin": "mz-dev-pipe",
                "installation": (
                    "Install and enable mz-dev-pipe before starting a new Codex session."
                ),
            }
        ],
    }
    rendered_skill = (spec.package_root / result.skill_paths[0]).read_text(encoding="utf-8")
    assert "external-researcher task" in rendered_skill
    assert "mozg-dependencies.json" in rendered_skill
    assert "Agent(external-researcher)" not in rendered_skill


def test_renderer_tolerates_non_yaml_description_frontmatter(
    tmp_path: Path,
    package_spec_factory: Callable[[Path, str], CodexPackageSpec],
    write_role: Callable[[Path], None],
) -> None:
    spec = package_spec_factory(tmp_path, "0.49.0")
    skill_root = spec.source_root / spec.catalog.skills[0].source
    skill_root.mkdir(parents=True)
    (skill_root / "SKILL.md").write_text(
        """---
name: ask
description: Research a question. Triggers: \"ask\".
---

Use provider-neutral execution.
""",
        encoding="utf-8",
    )
    write_role(spec.source_root / spec.catalog.roles[0].source)

    result = render_codex_package(spec)

    assert (
        (spec.package_root / result.skill_paths[0])
        .read_text(encoding="utf-8")
        .startswith(
            '---\nname: "ask"\ndescription: "Research a question. Triggers: \\"ask\\"."\n---\n'
        )
    )


class TestSymlinkedSources:
    @pytest.fixture
    def spec(
        self,
        tmp_path: Path,
        source_tree: SourceTree,
        package_spec_factory: Callable[[Path, str], CodexPackageSpec],
    ) -> CodexPackageSpec:
        return package_spec_factory(tmp_path, "0.49.0")

    def test_linked_file_is_copied_as_adapted_content(
        self, spec: CodexPackageSpec, source_tree: SourceTree
    ) -> None:
        source_tree.link("references/scope.md", source_tree.shared / "scope.md")

        render_codex_package(spec)

        rendered = spec.package_root / "skills/ask/references/scope.md"
        assert not rendered.is_symlink()
        assert rendered.read_text(encoding="utf-8") == "Scope from ${PLUGIN_ROOT}.\n"

    def test_linked_directory_is_copied_as_a_real_tree(
        self, spec: CodexPackageSpec, source_tree: SourceTree
    ) -> None:
        source_tree.link("shared", source_tree.shared)

        render_codex_package(spec)

        rendered = spec.package_root / "skills/ask/shared"
        assert not rendered.is_symlink()
        assert (rendered / "nested/deep.md").read_text(encoding="utf-8") == "Deep reference.\n"

    def test_link_outside_the_marketplace_blocks_rendering(
        self, spec: CodexPackageSpec, source_tree: SourceTree, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside.md"
        outside.write_text("Outside.\n", encoding="utf-8")
        source_tree.link("references/outside.md", outside)

        with pytest.raises(RenderError, match="outside the source root") as caught:
            render_codex_package(spec)

        assert caught.value.kind is RenderFailure.INVALID_SOURCE
        assert not spec.package_root.exists()

    def test_link_to_missing_target_blocks_rendering(
        self, spec: CodexPackageSpec, source_tree: SourceTree
    ) -> None:
        source_tree.link("references/gone.md", source_tree.shared / "gone.md")

        with pytest.raises(RenderError, match="target does not exist") as caught:
            render_codex_package(spec)

        assert caught.value.kind is RenderFailure.INVALID_SOURCE
        assert not spec.package_root.exists()


class TestSharedFolder:
    @pytest.fixture
    def spec(
        self,
        tmp_path: Path,
        source_tree: SourceTree,
        package_spec_factory: Callable[[Path, str], CodexPackageSpec],
    ) -> CodexPackageSpec:
        return package_spec_factory(tmp_path, "0.49.0")

    def test_linked_shared_folder_renders_at_package_root(
        self, spec: CodexPackageSpec, source_tree: SourceTree
    ) -> None:
        shared_root = source_tree.link_plugin_shared("mz-dev-pipe")
        catalog = spec.catalog.model_copy(update={"shared_root": shared_root})

        result = render_codex_package(spec.model_copy(update={"catalog": catalog}))

        rendered = spec.package_root / "shared"
        assert result.shared_path == Path("shared")
        assert not rendered.is_symlink()
        assert (rendered / "scope.md").read_text(encoding="utf-8") == "Scope from ${PLUGIN_ROOT}.\n"
        assert (rendered / "nested/deep.md").is_file()

    def test_catalog_without_shared_root_renders_no_shared_folder(
        self, spec: CodexPackageSpec
    ) -> None:
        result = render_codex_package(spec)

        assert result.shared_path is None
        assert not (spec.package_root / "shared").exists()


class TestReferenceFolder:
    @pytest.fixture
    def spec(
        self,
        tmp_path: Path,
        source_tree: SourceTree,
        package_spec_factory: Callable[[Path, str], CodexPackageSpec],
    ) -> CodexPackageSpec:
        spec = package_spec_factory(tmp_path, "0.49.0")
        catalog = spec.catalog.model_copy(
            update={"references_root": "plugins/mz-dev-pipe/references"}
        )
        return spec.model_copy(update={"catalog": catalog})

    def test_linked_reference_folder_renders_adapted_files(
        self, spec: CodexPackageSpec, source_tree: SourceTree
    ) -> None:
        assert spec.catalog.references_root is not None
        references = spec.source_root / spec.catalog.references_root
        references.symlink_to(os.path.relpath(source_tree.shared, references.parent))

        render_codex_package(spec)

        rendered = spec.package_root / "references"
        assert not rendered.is_symlink()
        assert (rendered / "scope.md").read_text(encoding="utf-8") == "Scope from ${PLUGIN_ROOT}.\n"
        assert (rendered / "nested/deep.md").read_text(encoding="utf-8") == "Deep reference.\n"

    def test_reference_loop_uses_python_312_resolution_error(
        self, spec: CodexPackageSpec, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert spec.catalog.references_root is not None
        references = spec.source_root / spec.catalog.references_root
        references.symlink_to(references.name)
        resolve = Path.resolve

        def resolve_like_python_312(path: Path, strict: bool = False) -> Path:
            if path == references:
                # Python 3.12 reports symlink loops differently from Python 3.13+.
                raise RuntimeError(f"Symlink loop from {path}")
            return resolve(path, strict=strict)

        monkeypatch.setattr(Path, "resolve", resolve_like_python_312)

        with pytest.raises(RenderError) as caught:
            render_codex_package(spec)

        assert caught.value.kind is RenderFailure.INVALID_SOURCE
        assert not spec.package_root.exists()

    @pytest.mark.parametrize(
        "unsafe_source",
        [
            "root-outside",
            "root-missing",
            "root-loop",
            "file-outside",
            "file-missing",
            "directory-cycle",
        ],
    )
    def test_unsafe_reference_sources_block_rendering(
        self, spec: CodexPackageSpec, tmp_path: Path, unsafe_source: str
    ) -> None:
        assert spec.catalog.references_root is not None
        references = spec.source_root / spec.catalog.references_root
        if unsafe_source == "root-outside":
            outside = tmp_path / "outside"
            outside.mkdir()
            references.symlink_to(outside)
        elif unsafe_source == "root-loop":
            references.symlink_to(references.name)
        elif unsafe_source != "root-missing":
            references.mkdir()
            if unsafe_source == "file-outside":
                outside = tmp_path / "outside.md"
                outside.write_text("Outside.\n", encoding="utf-8")
                (references / "linked.md").symlink_to(outside)
            elif unsafe_source == "file-missing":
                (references / "linked.md").symlink_to("missing.md")
            else:
                (references / "cycle").symlink_to(".", target_is_directory=True)

        with pytest.raises(RenderError) as caught:
            render_codex_package(spec)

        assert caught.value.kind is RenderFailure.INVALID_SOURCE
        assert not spec.package_root.exists()


@pytest.fixture
def rendered_handoff(tmp_path: Path) -> Path:
    repository = Path(__file__).parents[2]
    plan = load_migration_plan(repository / "data/codex_migration.toml")
    package = next(
        item for item in discover_packages(plan, repository) if item.plan.name == "mz-handoff"
    )
    target = tmp_path / "handoff"
    render_codex_package(build_codex_package_spec(package, repository, target))
    return target


def test_handoff_facts_reads_codex_session_messages(rendered_handoff: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    (workspace / ".git").mkdir(parents=True)
    codex_home = tmp_path / "codex"
    sessions = codex_home / "sessions/2026/11/06"
    sessions.mkdir(parents=True)
    transcript = sessions / "rollout-2026-11-06T00-00-00-test-thread.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "timestamp": "2026-11-06T00:00:00Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "PRESERVE-MY-DECISION"}],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    environment = {
        **os.environ,
        "CODEX_THREAD_ID": "test-thread",
        "CODEX_HOME": str(codex_home),
        "CLAUDE_PROJECT_DIR": str(workspace),
    }
    environment.pop("CLAUDE_CODE_SESSION_ID", None)

    result = subprocess.run(
        ["bash", str(rendered_handoff / "scripts/handoff-facts.sh")],
        cwd=workspace,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "session_id: test-thread" in result.stdout
    assert "PRESERVE-MY-DECISION" in result.stdout


def test_handoff_counts_codex_compactions(rendered_handoff: Path, tmp_path: Path) -> None:
    transcript = tmp_path / "rollout.jsonl"
    transcript.write_text(
        '{"type": "compacted", "payload": {}}\n{"type":"compacted"}\n', encoding="utf-8"
    )
    library = rendered_handoff / "scripts/lib/handoff.sh"
    result = subprocess.run(
        ["bash", "-c", 'source "$1"; compaction_count "$2"', "bash", str(library), str(transcript)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "2"


@pytest.mark.parametrize("metadata_key", ["id", "session_id", "missing"])
def test_handoff_explicit_rollout_uses_session_metadata(
    rendered_handoff: Path, tmp_path: Path, metadata_key: str
) -> None:
    workspace = tmp_path / "workspace"
    (workspace / ".git").mkdir(parents=True)
    transcript = workspace / "rollout-2026-11-06T00-00-00-other-name.jsonl"
    metadata = {} if metadata_key == "missing" else {metadata_key: "actual-session"}
    transcript.write_text(
        json.dumps({"type": "session_meta", "payload": metadata}) + "\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        ["bash", str(rendered_handoff / "scripts/handoff-facts.sh"), str(transcript)],
        cwd=workspace,
        env={
            **os.environ,
            "CLAUDE_PROJECT_DIR": str(workspace),
            "CODEX_THREAD_ID": "current-thread",
        },
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    expected = "other-name" if metadata_key == "missing" else "actual-session"
    assert f"session_id: {expected}\n" in result.stdout


@pytest.mark.parametrize("input_shape", ["patch", "input", "command", "string"])
def test_frontmatter_hook_normalizes_all_files_from_codex_patch(
    tmp_path: Path, input_shape: str
) -> None:
    repository = Path(__file__).parents[2]
    plan = load_migration_plan(repository / "data/codex_migration.toml")
    package = next(
        item for item in discover_packages(plan, repository) if item.plan.name == "mz-knowledge"
    )
    target = tmp_path / "knowledge"
    render_codex_package(build_codex_package_spec(package, repository, target))
    vault = tmp_path / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    for name in ["first.md", "second note.md"]:
        (vault / name).write_text("---\ntags: test\n---\nBody.\n", encoding="utf-8")
    patch = (
        "*** Begin Patch\n*** Update File: first.md\n*** Add File: second note.md\n*** End Patch"
    )
    payload = {
        "tool_name": "apply_patch",
        "tool_input": patch if input_shape == "string" else {input_shape: patch},
    }

    result = subprocess.run(
        ["bash", str(target / "scripts/frontmatter-normalize.sh")],
        cwd=vault,
        env={**os.environ, "PLUGIN_ROOT": str(target)},
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    for name in ["first.md", "second note.md"]:
        frontmatter = (vault / name).read_text().split("---", 2)[1]
        assert yaml.safe_load(frontmatter)["tags"] == ["test"]
    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "first.md" in context
    assert "second note.md" in context


@pytest.mark.parametrize("reference_name", ["branch_review_wave_b.md", "branch_review_report.md"])
def test_branch_review_ships_its_plugin_root_references(
    tmp_path: Path, reference_name: str
) -> None:
    repository = Path(__file__).parents[2]
    source = repository / "plugins/mz-dev-git/references" / reference_name
    canonical = source.read_bytes()
    plan = load_migration_plan(repository / "data/codex_migration.toml")
    package = next(
        item for item in discover_packages(plan, repository) if item.plan.name == "mz-dev-git"
    )
    target = tmp_path / "dev-git"

    render_codex_package(build_codex_package_spec(package, repository, target))

    role = target / "skills/review-branch/references/roles/branch-reviewer.md"
    assert f"${{PLUGIN_ROOT}}/references/{reference_name}" in role.read_text(encoding="utf-8")
    reference = target / "references" / reference_name
    assert reference.is_file(), f"Branch review requires the missing reference {reference_name}"
    expected = canonical.decode("utf-8").replace("${CLAUDE_PLUGIN_ROOT}", "${PLUGIN_ROOT}")
    if reference_name == "branch_review_wave_b.md":
        assert "model **opus**" in expected
        expected = expected.replace("model **opus**", "model **gpt-6.2-sol**")
    assert reference.read_text(encoding="utf-8") == expected
    assert source.read_bytes() == canonical


def test_gov_init_reads_the_rendered_portable_manifest_version(tmp_path: Path) -> None:
    repository = Path(__file__).parents[2]
    source = repository / "plugins/mz-gov/skills/gov-init/phases/run.md"
    canonical = source.read_bytes()
    assert b"<PLUGIN_ROOT>/.claude-plugin/plugin.json" in canonical
    plan = load_migration_plan(repository / "data/codex_migration.toml")
    package = next(
        item for item in discover_packages(plan, repository) if item.plan.name == "mz-gov"
    )
    target = tmp_path / "gov"
    spec = build_codex_package_spec(package, repository, target)

    render_codex_package(spec)

    assert source.read_bytes() == canonical
    phase = (target / "skills/gov-init/phases/run.md").read_text(encoding="utf-8")
    instruction = next(line for line in phase.splitlines() if "**Version**:" in line)
    reference = instruction.split("read `", 1)[1].split("`", 1)[0]
    manifest_path = Path(reference.replace("<PLUGIN_ROOT>", str(target)))
    result = subprocess.run(
        ["jq", "-r", ".version", str(manifest_path)],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert manifest_path == target / "plugin.json"
    assert result.stdout.strip() == spec.version


def test_knowledge_frontmatter_hook_runs_once_for_native_patch_aliases(tmp_path: Path) -> None:
    repository = Path(__file__).parents[2]
    source = repository / "plugins/mz-knowledge/hooks/hooks.json"
    canonical = source.read_bytes()
    plan = load_migration_plan(repository / "data/codex_migration.toml")
    package = next(
        item for item in discover_packages(plan, repository) if item.plan.name == "mz-knowledge"
    )
    target = tmp_path / "knowledge"

    render_codex_package(build_codex_package_spec(package, repository, target))

    assert source.read_bytes() == canonical
    hooks: dict[str, Any] = json.loads((target / "hooks/hooks.json").read_text(encoding="utf-8"))
    aliases = ("apply_patch", "Write", "Edit")
    matching = [
        (group, handler)
        for group in hooks["hooks"]["PostToolUse"]
        if any(re.search(group.get("matcher", ".*"), alias) for alias in aliases)
        for handler in group["hooks"]
        if "frontmatter-normalize.sh" in handler["command"]
    ]
    assert len(matching) == 1
    group, handler = matching[0]
    assert re.search(group["matcher"], "apply_patch")
    assert handler["command"] == '"${PLUGIN_ROOT}"/scripts/frontmatter-normalize.sh'


def test_renderer_refuses_nonempty_separate_hook_arguments(
    hook_package: HookPackageBuilder,
) -> None:
    spec = hook_package(
        (),
        {
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "bash",
                            "args": ["${CLAUDE_PLUGIN_ROOT}/scripts/memory-inject.sh"],
                        }
                    ]
                }
            ]
        },
    )

    with pytest.raises(RenderError, match=r"(?i)(args|arguments).*command") as caught:
        render_codex_package(spec)

    assert caught.value.kind is RenderFailure.INVALID_SOURCE
    assert not spec.package_root.exists()
