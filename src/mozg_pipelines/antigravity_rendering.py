"""Render canonical Claude Code plugins into native Antigravity plugin bundles."""

import json
import logging
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from pydantic import model_validator

from mozg_pipelines.manifest import AntigravityManifest, NonEmptyText
from mozg_pipelines.models import (
    HookEvent,
    HookSpec,
    Provider,
    RepositoryPath,
)
from mozg_pipelines.render_common import (
    MarkdownDocument,
    PackageSpec,
    RenderError,
    RenderFailure,
    RenderResult,
    SourceFrontmatter,
    copy_source_tree,
    read_markdown,
    render_dependency_contract,
)
from mozg_pipelines.validation import validate_catalog, validate_package

logger = logging.getLogger(__name__)

_PROVIDER_LABEL = "Antigravity"

_COMMON_ANTIGRAVITY_TRANSFORMS = (
    ("~/.claude/CLAUDE.md", "~/.gemini/config/AGENTS.md"),
    (".claude/CLAUDE.md", ".agents/AGENTS.md"),
    (".claude/agent-memory", ".mz/agent-memory"),
    (".claude/rules", ".agents/rules"),
    (".claude/skills", ".agents/skills"),
    (".claude-plugin/plugin.json", "plugin.json"),
    ("CLAUDE.md", "AGENTS.md"),
    ("${CLAUDE_PLUGIN_ROOT}", "${PLUGIN_ROOT}"),
    ("${CLAUDE_SKILL_DIR}", "<directory containing this SKILL.md>"),
    ("$ARGUMENTS", "the user's request"),
    ("AskUserQuestion", "ask_question"),
    ("TaskCreate", "update_steps"),
    ("TaskUpdate", "update_steps"),
    ("TaskGet", "the active step checklist"),
    ("TaskList", "the active step checklist"),
    ("TaskStop", "stop the active task"),
    ("WebSearch", "search_web"),
    ("WebFetch", "web fetch"),
    ("ToolSearch", "tool_search"),
    ("SendMessage", "send_message"),
    ("run_in_background: false", "wait for each subagent to complete before ending the turn"),
    ("run_in_background: true", "run subagents concurrently in the background"),
    ('isolation: "worktree"', 'Workspace: "branch"'),
    ("isolation: worktree", 'Workspace: "branch"'),
    ("Agent(s)", "Antigravity subagent(s)"),
)

_AGENT_CALL = re.compile(r"Agent\((?P<role>[a-z0-9][a-z0-9-]*)\)")
_TOOL_SPLIT = re.compile(r",(?![^(]*\))")
_AGENT_TOOL_TOKEN = re.compile(r"^Agent(?:\((?P<targets>[^)]*)\))?$")
_T3_TOOL = re.compile(r"mcp__t3-code__(?P<tool>[a-z0-9_]+|<[a-z0-9_]+>|\*)")
# Model tiers from plugins/mz-base/shared/host-t3.md (Gemini / Antigravity column).
_ANTIGRAVITY_MODEL_BY_CLAUDE_PIN = {
    "fable": "gemini-4-carbon",
    "opus": "gemini-4-neon",
    "sonnet": "gemini-4-hydrogen",
    "haiku": "gemini-4-hydrogen",
}
_AGENT_MODEL_BY_CLAUDE_PIN = {
    "fable": "pro",
    "opus": "pro",
    "sonnet": "inherit",
    "haiku": "flash",
}
_CLAUDE_MODEL_PIN = re.compile(
    r"(?P<prefix>\bmodel(?::[ \t]*|[ \t]+)(?:\*\*|`)?)(?P<pin>fable|opus|sonnet|haiku)(?![\w-])",
    re.I,
)
_CLAUDE_TO_ANTIGRAVITY_TOOLS: dict[str, tuple[str, ...]] = {
    "Read": ("read_file",),
    "Glob": ("read_file",),
    "Grep": ("read_file",),
    "Write": ("write_file",),
    "Edit": ("edit_file",),
    "Bash": ("run_command", "manage_task"),
    "WebSearch": ("search_web",),
    "WebFetch": ("search_web",),
    "SendMessage": ("send_message",),
    "ToolSearch": (),
    "Skill": (),
    "TaskCreate": (),
    "TaskUpdate": (),
    "TaskGet": (),
    "TaskList": (),
    "TaskStop": (),
}
_PIPELINE_ONLY_MARKERS = (
    "pipeline-only",
    "never user-triggered",
    "do not dispatch standalone",
)
_FLAT_HOOK_EVENTS = frozenset(
    {
        HookEvent.SESSION_START,
        HookEvent.PRE_INVOCATION,
        HookEvent.POST_INVOCATION,
        HookEvent.STOP,
    }
)
_GROUPED_HOOK_EVENTS = frozenset(
    {
        HookEvent.PRE_TOOL_USE,
        HookEvent.POST_TOOL_USE,
    }
)
_SUPPORTED_ANTIGRAVITY_HOOK_MOVES = frozenset(
    {
        (HookEvent.POST_TOOL_USE, HookEvent.PRE_INVOCATION),
        (HookEvent.USER_PROMPT_SUBMIT, HookEvent.PRE_INVOCATION),
        (HookEvent.SESSION_END, HookEvent.STOP),
    }
)
_ANTIGRAVITY_HOOK_HANDLER_FIELDS = frozenset({"type", "command", "timeout"})
_PLUGIN_ROOT_CMD_PREFIX = re.compile(
    r'^(?:"?\$\{(?:CLAUDE_)?PLUGIN_ROOT\}"?/|\$(?:CLAUDE_)?PLUGIN_ROOT/)'
)

_ANTIGRAVITY_REVIEW_ISOLATION = """## Required review isolation

The orchestrator must read the plugin's shared/review-isolation.md and qualify the
execution profile before dispatching this role.

Invoke this agent via a fresh invoke_subagent call with inheritCustomizations: false.
Supply only the role's explicitly allowed inputs; never resume an existing reviewer
conversation with send_message.
If the required input boundary cannot be verified, report isolation: unavailable.
Finish the other independent reviews before reporting the unavailable review.
Never issue VERDICT: PASS when a mandatory review has isolation: unavailable.

"""

_ANTIGRAVITY_PRE_INVOCATION_JOURNAL = """#!/usr/bin/env bash
set -euo pipefail

# PreInvocation (invocationNum == 0): appends the user's prompt to <cwd>/.mz/journal.md.
# Logging only; prints {} and always exits 0.

INPUT=$(cat || true)
INV_NUM=$(jq -r '.invocationNum // 0' <<<"$INPUT" 2>/dev/null || echo "0")
if [[ "$INV_NUM" != "0" ]]; then
  printf '{}\\n'
  exit 0
fi

PROMPT=$(jq -r '.lastUserInput // .prompt // empty' <<<"$INPUT" 2>/dev/null || true)
if [[ -z "$PROMPT" ]]; then
  printf '{}\\n'
  exit 0
fi

HOOK_CWD=$(jq -r '.cwd // .workspacePaths[0] // empty' <<<"$INPUT" 2>/dev/null || true)
[[ -z "$HOOK_CWD" ]] || export CLAUDE_PROJECT_DIR="$HOOK_CWD"

PLUGIN_DIR="${PLUGIN_ROOT:-$(pwd)}"
# shellcheck source=lib/common.sh
source "${PLUGIN_DIR}/scripts/lib/common.sh"

PROJECT_DIR=$(find_project_root)
JOURNAL_FILE="${PROJECT_DIR}/.mz/journal.md"
TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
SESSION=$(
  jq -r '.conversationId // .session_id // "unknown"' <<<"$INPUT" 2>/dev/null || echo "unknown"
)

ENTRY=$(printf '### %s · session %s · PreInvocation\\n\\nprompt (verbatim):\\n%s' \\
  "$TIMESTAMP" "$SESSION" "$PROMPT")
printf '%s' "$ENTRY" | journal_append "$JOURNAL_FILE" 2>/dev/null || true
printf '{}\\n'
exit 0
"""


class AgentFrontmatter(SourceFrontmatter):
    tools: str | tuple[str, ...] | None = None
    model: NonEmptyText | None = None
    isolation: str | None = None


class AntigravityPackageSpec(PackageSpec):
    display_name: NonEmptyText | None = None
    homepage: str | None = None
    repository: str | None = None
    license: NonEmptyText | None = None
    keywords: tuple[NonEmptyText, ...] = ()
    icon_path: RepositoryPath | None = None
    readme_path: RepositoryPath | None = None

    @model_validator(mode="after")
    def policy_matches_catalog(self) -> "AntigravityPackageSpec":
        if self.policy.provider is not Provider.ANTIGRAVITY:
            raise ValueError(
                "Antigravity package rendering requires an Antigravity provider policy"
            )
        if self.policy.plugin_name != self.catalog.suite_name:
            raise ValueError("provider plugin_name must match catalog suite_name")
        return self


def render_antigravity_package(spec: AntigravityPackageSpec) -> RenderResult:
    logger.info(
        "Rendering Antigravity package %s with %d skills and %d agents to %s",
        spec.catalog.suite_name,
        len(spec.catalog.skills),
        len(spec.catalog.roles),
        spec.package_root,
    )
    if spec.package_root.exists():
        raise RenderError(
            spec.package_root,
            RenderFailure.TARGET_EXISTS,
            "target already exists; renderer never overwrites packages",
            provider_label=_PROVIDER_LABEL,
        )

    source_report = validate_catalog(spec.catalog, spec.source_root)
    if not source_report.is_valid:
        messages = "; ".join(issue.message for issue in source_report.issues)
        raise RenderError(
            spec.source_root,
            RenderFailure.INVALID_SOURCE,
            messages,
            provider_label=_PROVIDER_LABEL,
        )

    try:
        spec.package_root.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(
            prefix=f".{spec.policy.plugin_name}-",
            dir=spec.package_root.parent,
        ) as temporary_directory:
            staging_root = Path(temporary_directory) / spec.policy.plugin_name
            staging_root.mkdir(parents=True, exist_ok=True)
            skill_paths = _render_skills(spec, staging_root)
            agent_paths = _render_agents(spec, staging_root)
            hook_paths = _render_hooks(spec, staging_root)
            script_paths = _render_scripts(spec, staging_root)
            shared_path = _render_shared(spec, staging_root)
            _render_references(spec, staging_root)
            logo_rel = _render_icon(spec, staging_root)
            _render_readme(spec, staging_root)
            dependency_contract_path = render_dependency_contract(
                spec.catalog.dependencies,
                spec.catalog.suite_name,
                staging_root,
                provider_label=_PROVIDER_LABEL,
            )
            _write_manifest(spec, staging_root, logo_rel=logo_rel)

            package_report = validate_package(spec.catalog, spec.policy, staging_root)
            if not package_report.is_valid:
                messages = "; ".join(issue.message for issue in package_report.issues)
                raise RenderError(
                    staging_root,
                    RenderFailure.INVALID_PACKAGE,
                    messages,
                    provider_label=_PROVIDER_LABEL,
                )

            staging_root.replace(spec.package_root)
    except RenderError:
        raise
    except OSError as error:
        logger.exception("Antigravity package rendering failed at %s", spec.package_root)
        raise RenderError(
            spec.package_root,
            RenderFailure.IO_ERROR,
            str(error),
            provider_label=_PROVIDER_LABEL,
        ) from error

    result = RenderResult(
        package_root=spec.package_root,
        skill_paths=skill_paths,
        role_resource_paths=(),
        hook_paths=hook_paths,
        script_paths=script_paths,
        shared_path=shared_path,
        dependency_contract_path=dependency_contract_path,
        agent_paths=agent_paths,
    )
    logger.info("Rendered Antigravity package successfully at %s", result.package_root)
    return result


def _render_skills(spec: AntigravityPackageSpec, staging_root: Path) -> tuple[Path, ...]:
    rendered_paths: list[Path] = []
    for skill in sorted(spec.catalog.skills, key=lambda item: item.name):
        source_root = spec.source_root / skill.source
        target_root = staging_root / "skills" / skill.name
        document = read_markdown(
            source_root / "SKILL.md",
            SourceFrontmatter,
            provider_label=_PROVIDER_LABEL,
        )
        if document.frontmatter.name != skill.name:
            raise RenderError(
                source_root / "SKILL.md",
                RenderFailure.INVALID_FRONTMATTER,
                f"frontmatter name {document.frontmatter.name!r} does not match {skill.name!r}",
                provider_label=_PROVIDER_LABEL,
            )

        copy_source_tree(
            source_root,
            target_root,
            lambda path, text: _adapt_contents(spec, path, text),
            provider_label=_PROVIDER_LABEL,
        )
        target_path = target_root / "SKILL.md"
        target_path.write_text(
            _render_skill_markdown(spec, source_root / "SKILL.md", document),
            encoding="utf-8",
        )
        rendered_paths.append(target_path.relative_to(staging_root))
    return tuple(rendered_paths)


def _render_agents(spec: AntigravityPackageSpec, staging_root: Path) -> tuple[Path, ...]:
    rendered_paths: list[Path] = []
    for role in sorted(spec.catalog.roles, key=lambda item: item.name):
        source_path = spec.source_root / role.source
        document = read_markdown(
            source_path,
            AgentFrontmatter,
            strict_yaml=True,
            provider_label=_PROVIDER_LABEL,
        )
        if document.frontmatter.name != role.name:
            raise RenderError(
                source_path,
                RenderFailure.INVALID_FRONTMATTER,
                f"frontmatter name {document.frontmatter.name!r} does not match {role.name!r}",
                provider_label=_PROVIDER_LABEL,
            )

        target_path = staging_root / "agents" / f"{role.name}.md"
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(
            _render_agent_markdown(spec, source_path, document),
            encoding="utf-8",
        )
        rendered_paths.append(target_path.relative_to(staging_root))
    return tuple(rendered_paths)


def _render_agent_markdown(
    spec: AntigravityPackageSpec,
    source_path: Path,
    document: MarkdownDocument[AgentFrontmatter],
) -> str:
    frontmatter = document.frontmatter
    mapped_tools, has_bash, inherit_mcp, allowed_subagents = _map_agent_tools(
        source_path, frontmatter.tools
    )
    model_tier = _map_agent_model(source_path, frontmatter.model)
    description = _adapt_contents(spec, source_path, frontmatter.description)
    is_pipeline_only = any(marker in description.lower() for marker in _PIPELINE_ONLY_MARKERS)

    if not has_bash:
        command_policy = "off"
    elif frontmatter.omit_claude_md:
        command_policy = "sandbox"
    else:
        command_policy = "auto"

    header_payload: dict[str, object] = {
        "name": frontmatter.name,
        "description": description,
        "model": model_tier,
        "mainAgent": not is_pipeline_only,
        "subagent": True,
        "inheritCustomizations": not frontmatter.omit_claude_md,
        "inheritMcp": inherit_mcp,
        "commandExecutionPolicy": command_policy,
    }
    if mapped_tools:
        header_payload["tools"] = list(mapped_tools)

    yaml_header = yaml.safe_dump(
        header_payload,
        sort_keys=False,
        allow_unicode=True,
        width=100,
    ).rstrip("\n")

    body = _adapt_contents(spec, source_path, document.body)
    preambles: list[str] = []
    if frontmatter.omit_claude_md:
        preambles.append(_ANTIGRAVITY_REVIEW_ISOLATION)
    if allowed_subagents:
        targets = ", ".join(allowed_subagents)
        preambles.append(
            "## Allowed subagent targets\n\n"
            f"When calling `invoke_subagent`, delegate only to these roles: {targets}.\n\n"
        )
    full_body = "".join(preambles) + body
    return f"---\n{yaml_header}\n---\n\n{full_body}"


def _map_agent_tools(
    source_path: Path,
    raw_tools: str | tuple[str, ...] | None,
) -> tuple[tuple[str, ...], bool, bool, tuple[str, ...]]:
    if raw_tools is None:
        return (), False, False, ()
    if isinstance(raw_tools, str):
        tokens = [token.strip() for token in _TOOL_SPLIT.split(raw_tools) if token.strip()]
    else:
        tokens = [token.strip() for token in raw_tools if token.strip()]

    mapped: list[str] = []
    seen: set[str] = set()
    has_bash = False
    inherit_mcp = False
    allowed_subagents: list[str] = []

    def add_tool(name: str) -> None:
        if name not in seen:
            seen.add(name)
            mapped.append(name)

    for token in tokens:
        if token == "Bash" or token.startswith("Bash("):
            has_bash = True
            for tool_name in _CLAUDE_TO_ANTIGRAVITY_TOOLS["Bash"]:
                add_tool(tool_name)
            continue
        if token.startswith("mcp__"):
            inherit_mcp = True
            for tool_name in ("call_mcp_tool", "list_resources", "read_resource"):
                add_tool(tool_name)
            continue
        agent_match = _AGENT_TOOL_TOKEN.fullmatch(token)
        if agent_match is not None:
            add_tool("invoke_subagent")
            targets_text = agent_match.group("targets")
            if targets_text:
                for target in targets_text.split(","):
                    cleaned = target.strip()
                    if cleaned and cleaned not in allowed_subagents:
                        allowed_subagents.append(cleaned)
            continue
        mapped_for_token = _CLAUDE_TO_ANTIGRAVITY_TOOLS.get(token)
        if mapped_for_token is None:
            raise RenderError(
                source_path,
                RenderFailure.INVALID_FRONTMATTER,
                f"unmapped Claude tool in agent frontmatter: {token!r}",
                provider_label=_PROVIDER_LABEL,
            )
        for tool_name in mapped_for_token:
            add_tool(tool_name)

    return tuple(mapped), has_bash, inherit_mcp, tuple(allowed_subagents)


def _map_agent_model(source_path: Path, model: str | None) -> str:
    if model is None:
        return "inherit"
    mapped = _AGENT_MODEL_BY_CLAUDE_PIN.get(model.lower())
    if mapped is None:
        raise RenderError(
            source_path,
            RenderFailure.INVALID_FRONTMATTER,
            f"unsupported model in agent frontmatter: {model!r}",
            provider_label=_PROVIDER_LABEL,
        )
    return mapped


def _render_shared(spec: AntigravityPackageSpec, staging_root: Path) -> Path | None:
    if spec.catalog.shared_root is None:
        return None
    target = Path("shared")
    copy_source_tree(
        spec.source_root / spec.catalog.shared_root,
        staging_root / target,
        lambda path, text: _adapt_contents(spec, path, text),
        provider_label=_PROVIDER_LABEL,
    )
    return target


def _render_references(spec: AntigravityPackageSpec, staging_root: Path) -> None:
    if spec.catalog.references_root is None:
        return
    copy_source_tree(
        spec.source_root / spec.catalog.references_root,
        staging_root / "references",
        lambda path, text: _adapt_contents(spec, path, text),
        provider_label=_PROVIDER_LABEL,
    )


def _render_icon(spec: AntigravityPackageSpec, staging_root: Path) -> str | None:
    if spec.icon_path is None:
        return None
    source_icon = spec.source_root / spec.icon_path
    if not source_icon.is_file():
        return None
    target_icon = staging_root / "assets" / f"logo{source_icon.suffix.lower()}"
    target_icon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_icon, target_icon)
    return target_icon.relative_to(staging_root).as_posix()


def _render_readme(spec: AntigravityPackageSpec, staging_root: Path) -> None:
    if spec.readme_path is None:
        return
    source_readme = spec.source_root / spec.readme_path
    if not source_readme.is_file():
        return
    contents = source_readme.read_text(encoding="utf-8")
    (staging_root / "README.md").write_text(
        _adapt_contents(spec, source_readme, contents),
        encoding="utf-8",
    )


def _render_hooks(spec: AntigravityPackageSpec, staging_root: Path) -> tuple[Path, ...]:
    hook_paths: list[Path] = []
    for hook in sorted(spec.catalog.hooks, key=lambda item: item.target):
        source_hook_path = spec.source_root / hook.source
        target_hook_path = staging_root / hook.target
        target_hook_path.parent.mkdir(parents=True, exist_ok=True)
        target_hook_path.write_text(
            _adapt_hook_config(spec, hook, source_hook_path),
            encoding="utf-8",
        )
        hook_paths.append(target_hook_path.relative_to(staging_root))
    return tuple(hook_paths)


def _adapt_hook_config(spec: AntigravityPackageSpec, hook: HookSpec, source_path: Path) -> str:
    try:
        payload: object = json.loads(source_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RenderError(
            source_path,
            RenderFailure.INVALID_SOURCE,
            str(error),
            provider_label=_PROVIDER_LABEL,
        ) from error

    if not isinstance(payload, dict):
        raise RenderError(
            source_path,
            RenderFailure.INVALID_SOURCE,
            "hook configuration must be an object",
            provider_label=_PROVIDER_LABEL,
        )
    source_groups = payload.get("hooks")
    if not isinstance(source_groups, dict):
        raise RenderError(
            source_path,
            RenderFailure.INVALID_SOURCE,
            "hook configuration must contain a hooks object",
            provider_label=_PROVIDER_LABEL,
        )

    event_mappings = {mapping.source_event: mapping.target_event for mapping in hook.events}
    flat_events: dict[str, list[dict[str, object]]] = {}
    grouped_events: dict[str, list[dict[str, object]]] = {}

    for source_event_name, groups in source_groups.items():
        if not isinstance(source_event_name, str):
            raise RenderError(
                source_path,
                RenderFailure.INVALID_SOURCE,
                "hook event names must be strings",
                provider_label=_PROVIDER_LABEL,
            )
        try:
            source_event = HookEvent(source_event_name)
        except ValueError as error:
            raise RenderError(
                source_path,
                RenderFailure.INVALID_SOURCE,
                f"unsupported hook event: {source_event_name}",
                provider_label=_PROVIDER_LABEL,
            ) from error

        target_event = event_mappings.get(source_event, source_event)
        if target_event is None:
            logger.info(
                "Dropping unmapped Antigravity hook event %s from %s",
                source_event.value,
                source_path,
            )
            continue
        if (
            source_event is not target_event
            and (source_event, target_event) not in _SUPPORTED_ANTIGRAVITY_HOOK_MOVES
        ):
            raise RenderError(
                source_path,
                RenderFailure.INVALID_SOURCE,
                f"unsupported Antigravity hook event mapping: "
                f"{source_event.value} -> {target_event.value}",
                provider_label=_PROVIDER_LABEL,
            )
        if target_event not in _FLAT_HOOK_EVENTS and target_event not in _GROUPED_HOOK_EVENTS:
            raise RenderError(
                source_path,
                RenderFailure.INVALID_SOURCE,
                f"unsupported Antigravity target hook event: {target_event.value}",
                provider_label=_PROVIDER_LABEL,
            )
        if not isinstance(groups, list):
            raise RenderError(
                source_path,
                RenderFailure.INVALID_SOURCE,
                f"hook event groups must be a list: {source_event.value}",
                provider_label=_PROVIDER_LABEL,
            )

        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise RenderError(
                    source_path,
                    RenderFailure.INVALID_SOURCE,
                    "hook group must be an object with a hooks list",
                    provider_label=_PROVIDER_LABEL,
                )
            adapted_handlers = [
                _adapt_hook_handler(source_path, handler) for handler in group["hooks"]
            ]
            if target_event in _FLAT_HOOK_EVENTS:
                bucket = flat_events.setdefault(target_event.value, [])
                for handler in adapted_handlers:
                    if handler not in bucket:
                        bucket.append(handler)
            else:
                matcher = _adapt_tool_matcher(group.get("matcher"))
                bucket = grouped_events.setdefault(target_event.value, [])
                existing = next(
                    (entry for entry in bucket if entry.get("matcher") == matcher),
                    None,
                )
                if existing is None:
                    bucket.append({"matcher": matcher, "hooks": adapted_handlers})
                else:
                    existing_handlers = existing["hooks"]
                    assert isinstance(existing_handlers, list)
                    for handler in adapted_handlers:
                        if handler not in existing_handlers:
                            existing_handlers.append(handler)

    rendered_events: dict[str, object] = {}
    for event_name, handlers in flat_events.items():
        rendered_events[event_name] = handlers
    for event_name, groups_list in grouped_events.items():
        rendered_events[event_name] = groups_list

    rendered_payload = {spec.policy.plugin_name: rendered_events}
    return json.dumps(rendered_payload, ensure_ascii=False, indent=2) + "\n"


def _adapt_hook_handler(source_path: Path, handler: object) -> dict[str, object]:
    if not isinstance(handler, dict):
        raise RenderError(
            source_path,
            RenderFailure.INVALID_SOURCE,
            "hook handler must be an object",
            provider_label=_PROVIDER_LABEL,
        )
    if handler.get("type") != "command" or not isinstance(handler.get("command"), str):
        raise RenderError(
            source_path,
            RenderFailure.INVALID_SOURCE,
            "Antigravity hooks require command handlers",
            provider_label=_PROVIDER_LABEL,
        )
    if handler.get("args"):
        raise RenderError(
            source_path,
            RenderFailure.INVALID_SOURCE,
            "Separate hook args are unsupported; include arguments in command",
            provider_label=_PROVIDER_LABEL,
        )
    command = _PLUGIN_ROOT_CMD_PREFIX.sub("./", handler["command"].strip())
    adapted: dict[str, object] = {
        key: value for key, value in handler.items() if key in _ANTIGRAVITY_HOOK_HANDLER_FIELDS
    }
    adapted["type"] = "command"
    adapted["command"] = command
    adapted.setdefault("timeout", 15)
    return adapted


def _adapt_tool_matcher(matcher: object) -> str:
    if not isinstance(matcher, str) or not matcher:
        return "*"
    mapping = {
        "Write": "write_file|edit_file",
        "Edit": "write_file|edit_file",
        "Write|Edit": "write_file|edit_file",
        "Edit|Write": "write_file|edit_file",
        "Bash": "run_command",
        "Read": "read_file",
        "AskUserQuestion": "ask_question",
    }
    return mapping.get(matcher, matcher)


def _render_scripts(spec: AntigravityPackageSpec, staging_root: Path) -> tuple[Path, ...]:
    script_paths: list[Path] = []
    for script in sorted(spec.catalog.scripts, key=lambda item: item.target):
        source_script_path = spec.source_root / script.source
        target_script_path = staging_root / script.target
        try:
            source_contents = source_script_path.read_text(encoding="utf-8")
            source_mode = source_script_path.stat().st_mode
        except (OSError, UnicodeError) as error:
            raise RenderError(
                source_script_path,
                RenderFailure.IO_ERROR,
                str(error),
                provider_label=_PROVIDER_LABEL,
            ) from error

        target_script_path.parent.mkdir(parents=True, exist_ok=True)
        target_script_path.write_text(
            _adapt_script(spec, source_script_path, source_contents),
            encoding="utf-8",
        )
        target_script_path.chmod(source_mode)
        script_paths.append(target_script_path.relative_to(staging_root))
    return tuple(script_paths)


def _adapt_script(spec: AntigravityPackageSpec, source_path: Path, contents: str) -> str:
    relative = source_path.relative_to(spec.source_root).as_posix()
    if relative == "plugins/mz-memory/scripts/journal-capture.sh":
        return _ANTIGRAVITY_PRE_INVOCATION_JOURNAL

    rendered = _adapt_contents(spec, source_path, contents)
    if relative == "plugins/mz-base/scripts/worker-budget-hook.sh":
        rendered = _replace_required(
            source_path,
            rendered,
            "emit_noop() {",
            'export PLUGIN_ROOT="${PLUGIN_ROOT:-'
            '$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"\n'
            'export MZ_BUDGET_HOOK_FORMAT="antigravity"\n\n'
            "emit_noop() {",
        )
    elif relative == "plugins/mz-memory/scripts/memory-inject.sh":
        rendered = _adapt_memory_inject(source_path, rendered)
    elif relative == "plugins/mz-memory/scripts/memory-prompt-inject.sh":
        rendered = _adapt_memory_prompt_inject(source_path, rendered)
    elif relative == "plugins/mz-memory/scripts/memory-capture.sh":
        rendered = _adapt_memory_capture(source_path, rendered)
    elif relative == "plugins/mz-knowledge/scripts/vault-context.sh":
        rendered = _adapt_vault_context(source_path, rendered)
    elif relative == "plugins/mz-knowledge/scripts/frontmatter-normalize.sh":
        rendered = _adapt_frontmatter_normalize(source_path, rendered)
    elif relative == "plugins/mz-handoff/scripts/handoff-session.sh":
        rendered = _adapt_handoff_session(source_path, rendered)
    elif relative == "plugins/mz-handoff/scripts/handoff-facts.sh":
        rendered = _adapt_handoff_facts(source_path, rendered)
    elif relative == "plugins/mz-handoff/scripts/lib/handoff.sh":
        rendered = rendered.replace(
            '[[ "$comm" == "claude" || "$comm" == "node" ]]',
            '[[ "$comm" == "agy" || "$comm" == "claude" || "$comm" == "node" ]]',
        )
    return rendered


def _replace_required(source_path: Path, contents: str, old: str, new: str) -> str:
    if old not in contents:
        raise RenderError(
            source_path,
            RenderFailure.INVALID_SOURCE,
            f"expected hook pattern not found during Antigravity adaptation: {old!r}",
            provider_label=_PROVIDER_LABEL,
        )
    return contents.replace(old, new, 1)


def _adapt_memory_inject(source_path: Path, contents: str) -> str:
    prelude = (
        "HOOK_INPUT=$(cat || true)\n"
        "HOOK_CWD=$(jq -r '.cwd // .workspacePaths[0] // empty' <<<\"$HOOK_INPUT\" "
        "2>/dev/null || true)\n"
        '[[ -z "$HOOK_CWD" ]] || export CLAUDE_PROJECT_DIR="$HOOK_CWD"\n'
        'export PLUGIN_ROOT="${PLUGIN_ROOT:-$(pwd)}"\n'
    )
    contents = _replace_required(
        source_path,
        contents,
        'source "${PLUGIN_ROOT}/scripts/lib/common.sh"',
        prelude + 'source "${PLUGIN_ROOT}/scripts/lib/common.sh"',
    )
    contents = _replace_required(
        source_path,
        contents,
        '  jq -n --arg payload "$1" \\\n'
        '    \'{hookSpecificOutput: {hookEventName: "SessionStart", '
        "additionalContext: $payload}}'",
        '  jq -n --arg payload "$1" \\\n'
        "    '{injectSteps: [{systemMessage: {systemMessage: $payload}}]}'",
    )
    return contents


def _adapt_memory_prompt_inject(source_path: Path, contents: str) -> str:
    # Gate PreInvocation on invocationNum == 0, resolve workspace cwd, and read lastUserInput.
    hook_header = (
        "HOOK_INPUT=$(cat || true)\n"
        'INV_NUM=$(jq -r \'.invocationNum // 0\' <<<"$HOOK_INPUT" 2>/dev/null || echo "0")\n'
        'if [[ "$INV_NUM" != "0" ]]; then\n'
        "  printf '{}\\n'\n"
        "  exit 0\n"
        "fi\n"
        "HOOK_CWD=$(jq -r '.cwd // .workspacePaths[0] // empty' <<<\"$HOOK_INPUT\" "
        "2>/dev/null || true)\n"
        '[[ -z "$HOOK_CWD" ]] || export CLAUDE_PROJECT_DIR="$HOOK_CWD"\n'
        'export PLUGIN_ROOT="${PLUGIN_ROOT:-$(pwd)}"\n'
    )
    contents = _replace_required(
        source_path,
        contents,
        'source "${PLUGIN_ROOT}/scripts/lib/common.sh"',
        hook_header + 'source "${PLUGIN_ROOT}/scripts/lib/common.sh"',
    )
    contents = _replace_required(
        source_path,
        contents,
        'INPUT=""\nif [[ ! -t 0 ]]; then\n  INPUT=$(cat || true)\nfi',
        'INPUT="$HOOK_INPUT"',
    )
    contents = _replace_required(
        source_path,
        contents,
        "jq -r '.prompt // empty'",
        "jq -r '.lastUserInput // .prompt // empty'",
    )
    contents = _replace_required(
        source_path,
        contents,
        'jq -n --arg event "UserPromptSubmit" --arg ctx "$PAYLOAD" \\\n'
        "  '{hookSpecificOutput: {hookEventName: $event, additionalContext: $ctx}}'",
        'jq -n --arg ctx "$PAYLOAD" \\\n'
        "  '{injectSteps: [{systemMessage: {systemMessage: $ctx}}]}'",
    )
    return contents


def _adapt_memory_capture(source_path: Path, contents: str) -> str:
    prelude = (
        "HOOK_INPUT=$(cat || true)\n"
        'if [[ "$(jq -r \'.continuationActive // false\' <<<"$HOOK_INPUT" '
        '2>/dev/null || echo false)" == "true" ]]; then\n'
        "  printf '{}\\n'\n"
        "  exit 0\n"
        "fi\n"
        "HOOK_CWD=$(jq -r '.cwd // .workspacePaths[0] // empty' <<<\"$HOOK_INPUT\" "
        "2>/dev/null || true)\n"
        '[[ -z "$HOOK_CWD" ]] || export CLAUDE_PROJECT_DIR="$HOOK_CWD"\n'
        'export PLUGIN_ROOT="${PLUGIN_ROOT:-$(pwd)}"\n'
        'export MZ_MEMORY_CURATOR_BACKEND="${MZ_MEMORY_CURATOR_BACKEND:-agy}"\n'
    )
    contents = re.sub(r"(?m)^([ \t]*)exit 0$", r"\1printf '{}\\n'\n\1exit 0", contents)
    contents = _replace_required(
        source_path,
        contents,
        'source "${PLUGIN_ROOT}/scripts/lib/common.sh"',
        prelude + 'source "${PLUGIN_ROOT}/scripts/lib/common.sh"',
    )
    if not contents.rstrip().endswith("exit 0"):
        contents = contents.rstrip() + "\nprintf '{}\\n'\n"
    return contents


def _adapt_vault_context(source_path: Path, contents: str) -> str:
    return _replace_required(
        source_path,
        contents,
        'jq -n --arg context "$context" \\\n'
        "  '{hookSpecificOutput: {hookEventName: \"SessionStart\", additionalContext: $context}}'",
        'jq -n --arg context "$context" \\\n'
        "  '{injectSteps: [{systemMessage: {systemMessage: $context}}]}'",
    )


def _adapt_frontmatter_normalize(source_path: Path, contents: str) -> str:
    contents = _replace_required(
        source_path,
        contents,
        "file=$(jq -r '.tool_input.file_path // empty' 2>/dev/null) || exit 0",
        "INPUT=$(cat || true)\n"
        'export PLUGIN_ROOT="${PLUGIN_ROOT:-$(pwd)}"\n'
        "file=$(jq -r '.toolCall.args.Path // .toolCall.args.TargetFile // "
        '.tool_input.file_path // empty\' <<<"$INPUT" 2>/dev/null) || exit 0',
    )
    contents = _replace_required(
        source_path,
        contents,
        'jq -n --arg context "frontmatter-normalize: $changes in $rel. '
        'Re-read it before editing." \\\n'
        "  '{hookSpecificOutput: {hookEventName: \"PostToolUse\", additionalContext: $context}}'",
        "printf '{}\\n'",
    )
    return contents


def _adapt_handoff_session(source_path: Path, contents: str) -> str:
    prelude = 'export PLUGIN_ROOT="${PLUGIN_ROOT:-$(pwd)}"\n'
    contents = _replace_required(
        source_path,
        contents,
        'source "${PLUGIN_ROOT}/scripts/lib/handoff.sh"',
        prelude + 'source "${PLUGIN_ROOT}/scripts/lib/handoff.sh"',
    )
    contents = _replace_required(
        source_path,
        contents,
        "SOURCE=$(field source)\nSESSION_ID=$(field session_id)",
        "HOOK_CWD=$(jq -r '.cwd // .workspacePaths[0] // empty' <<<\"$INPUT\" "
        "2>/dev/null || true)\n"
        '[[ -z "$HOOK_CWD" ]] || export CLAUDE_PROJECT_DIR="$HOOK_CWD"\n'
        "SOURCE=$(field source)\n"
        '[[ -n "$SOURCE" ]] || SOURCE="startup"\n'
        "SESSION_ID=$(jq -r '.conversationId // .session_id // \"antigravity\"' "
        '<<<"$INPUT" 2>/dev/null || echo "antigravity")',
    )
    contents = _replace_required(
        source_path,
        contents,
        'jq -n --arg ctx "$text" '
        "'{hookSpecificOutput: {hookEventName: \"SessionStart\", additionalContext: $ctx}}'",
        "jq -n --arg ctx \"$text\" '{injectSteps: [{systemMessage: {systemMessage: $ctx}}]}'",
    )
    return contents


def _adapt_handoff_facts(source_path: Path, contents: str) -> str:
    # Support Antigravity transcript.jsonl records and graceful git-only fallback.
    contents = _replace_required(
        source_path,
        contents,
        '  [[ -n "${CLAUDE_CODE_SESSION_ID:-}" ]] || die '
        '"no transcript given and CLAUDE_CODE_SESSION_ID is unset"\n'
        '  SESSION_ID="$CLAUDE_CODE_SESSION_ID"\n'
        '  TRANSCRIPT=$(find "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects" '
        '-maxdepth 2 -name "${SESSION_ID}.jsonl" 2>/dev/null | head -n 1 || true)',
        '  SESSION_ID="${CONVERSATION_ID:-${ANTIGRAVITY_CONVERSATION_ID:-'
        '${CLAUDE_CODE_SESSION_ID:-antigravity}}}"\n'
        '  [[ "$SESSION_ID" =~ ^[A-Za-z0-9_-]+$ ]] || SESSION_ID="antigravity"\n'
        '  TRANSCRIPT=""',
    )
    normalizer = r"""fromjson?
    | . as $record
    | if .type == "USER_INPUT" then
        {timestamp: .created_at, type: "user", message: {content: (.content // "")}}
      elif .type == "PLANNER_RESPONSE" and ((.tool_calls | type) == "array") then
        .tool_calls[]
        | select(.name == "write_file" or .name == "edit_file")
        | ((.args.Path // .args.TargetFile // "") | tostring | gsub("^\"|\"$"; "")) as $path
        | select($path != "")
        | {timestamp: $record.created_at, type: "assistant", message: {content:
            [{type: "tool_use", name: "Write", input: {file_path: $path}}]}}
      else . end"""
    return contents.replace("fromjson?", normalizer)


def _write_manifest(
    spec: AntigravityPackageSpec,
    staging_root: Path,
    *,
    logo_rel: str | None,
) -> None:
    display_name = spec.display_name or " ".join(
        part.capitalize() for part in spec.catalog.suite_name.split("-")
    )
    payload: dict[str, object] = {
        "$schema": "https://antigravity.google/schemas/v1/plugin.json",
        "name": spec.policy.plugin_name,
        "displayName": display_name,
        "version": spec.version,
        "description": spec.description,
        "author": {"name": spec.author_name},
    }
    if logo_rel is not None:
        payload["logo"] = logo_rel
    if spec.homepage is not None:
        payload["homepage"] = spec.homepage
    if spec.repository is not None:
        payload["repository"] = spec.repository
    if spec.license is not None:
        payload["license"] = spec.license
    if spec.keywords:
        payload["keywords"] = list(spec.keywords)

    manifest = AntigravityManifest.model_validate(payload)
    manifest_path = staging_root / "plugin.json"
    manifest_path.write_text(
        json.dumps(
            manifest.model_dump(by_alias=True, exclude_defaults=True, exclude_none=True),
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _render_skill_markdown(
    spec: AntigravityPackageSpec,
    source_path: Path,
    document: MarkdownDocument[SourceFrontmatter],
) -> str:
    description = _adapt_contents(spec, source_path, document.frontmatter.description)
    lines = [
        "---",
        f"name: {json.dumps(document.frontmatter.name, ensure_ascii=False)}",
        f"description: {json.dumps(description, ensure_ascii=False)}",
    ]
    if document.frontmatter.disable_model_invocation:
        lines.append("disable-model-invocation: true")
    lines.extend(
        (
            "---",
            "",
            _adapt_contents(spec, source_path, document.body),
        )
    )
    return "\n".join(lines)


def _adapt_contents(spec: AntigravityPackageSpec, source_path: Path, contents: str) -> str:
    rendered_contents = contents
    relative_path = source_path.relative_to(spec.source_root).as_posix()
    for source_transform in spec.catalog.transforms:
        if source_transform.source == relative_path:
            rendered_contents = rendered_contents.replace(
                source_transform.match,
                source_transform.replacement,
            )
    for source, replacement in _COMMON_ANTIGRAVITY_TRANSFORMS:
        rendered_contents = rendered_contents.replace(source, replacement)
    if source_path.suffix.lower() == ".md":
        rendered_contents = _CLAUDE_MODEL_PIN.sub(
            lambda match: match["prefix"] + _ANTIGRAVITY_MODEL_BY_CLAUDE_PIN[match["pin"].lower()],
            rendered_contents,
        )
    rendered_contents = _T3_TOOL.sub(r"\g<tool>", rendered_contents)
    return _AGENT_CALL.sub(
        lambda match: _adapt_agent_call(spec, source_path, match), rendered_contents
    )


def _adapt_agent_call(
    spec: AntigravityPackageSpec,
    source_path: Path,
    match: re.Match[str],
) -> str:
    role_name = match.group("role")
    if role_name in {role.name for role in spec.catalog.roles}:
        return (
            f'invoke_subagent(TypeName="{role_name}") using the plugin\'s native '
            f"{role_name} agent; pass only the role's explicitly allowed inputs"
        )
    if not spec.catalog.dependencies:
        raise RenderError(
            source_path,
            RenderFailure.INVALID_SOURCE,
            f"Role {role_name!r} is neither local nor declared by a dependency contract",
            provider_label=_PROVIDER_LABEL,
        )
    dependency_names = ", ".join(spec.catalog.dependencies)
    return (
        f'invoke_subagent(TypeName="{role_name}") using the {role_name} agent '
        f"from installed dependency plugin(s) {dependency_names} "
        "(declared in mozg-dependencies.json); pass only the role's explicitly allowed inputs"
    )
