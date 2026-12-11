"""Shared primitives for rendering canonical plugins into provider-specific packages."""

import json
import logging
import shutil
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from mozg_pipelines.manifest import NonEmptyText, SemanticVersion
from mozg_pipelines.models import Catalog, ProviderPolicy

logger = logging.getLogger(__name__)

TEXT_SUFFIXES = frozenset(
    {
        "",
        ".bash",
        ".js",
        ".json",
        ".jsx",
        ".md",
        ".py",
        ".sh",
        ".toml",
        ".ts",
        ".tsx",
        ".yaml",
        ".yml",
    }
)
DEPENDENCY_CONTRACT_PATH = Path("mozg-dependencies.json")


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SourceFrontmatter(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    name: NonEmptyText
    description: NonEmptyText
    omit_claude_md: bool = Field(default=False, alias="omitClaudeMd", strict=True)
    memory: str | None = None
    skills: tuple[str, ...] | str | None = None
    disable_model_invocation: bool = Field(
        default=False, alias="disable-model-invocation", strict=True
    )

    @model_validator(mode="after")
    def isolated_roles_have_no_ambient_context(self) -> "SourceFrontmatter":
        if self.omit_claude_md and (self.memory is not None or self.skills):
            raise ValueError("isolated roles cannot enable persistent memory or preload skills")
        return self


class MarkdownDocument[FrontmatterT: SourceFrontmatter](FrozenModel):
    frontmatter: FrontmatterT
    body: str


class PackageSpec(FrozenModel):
    catalog: Catalog
    policy: ProviderPolicy
    source_root: Path
    package_root: Path
    version: SemanticVersion
    description: NonEmptyText
    author_name: NonEmptyText


class RenderResult(FrozenModel):
    package_root: Path
    skill_paths: tuple[Path, ...]
    role_resource_paths: tuple[Path, ...]
    hook_paths: tuple[Path, ...]
    script_paths: tuple[Path, ...]
    shared_path: Path | None
    dependency_contract_path: Path | None
    agent_paths: tuple[Path, ...] = ()


class RenderFailure(StrEnum):
    TARGET_EXISTS = "target-exists"
    INVALID_SOURCE = "invalid-source"
    INVALID_FRONTMATTER = "invalid-frontmatter"
    INVALID_PACKAGE = "invalid-package"
    IO_ERROR = "io-error"


class RenderError(RuntimeError):
    def __init__(
        self,
        path: Path,
        kind: RenderFailure,
        message: str,
        *,
        provider_label: str = "Codex",
    ) -> None:
        super().__init__(f"Cannot render {provider_label} package at {path}: {message}")
        self.path = path
        self.kind = kind


def read_markdown[FrontmatterT: SourceFrontmatter](
    path: Path,
    frontmatter_type: type[FrontmatterT],
    *,
    strict_yaml: bool = False,
    provider_label: str = "Codex",
) -> MarkdownDocument[FrontmatterT]:
    try:
        contents = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        logger.error("Cannot read provider source %s: %s", path, error)
        raise RenderError(
            path, RenderFailure.IO_ERROR, str(error), provider_label=provider_label
        ) from error

    closing_marker = contents.find("\n---\n", 4) if contents.startswith("---\n") else -1
    if closing_marker < 0:
        raise RenderError(
            path,
            RenderFailure.INVALID_FRONTMATTER,
            "markdown must start with closed YAML frontmatter",
            provider_label=provider_label,
        )

    frontmatter_text = contents[4:closing_marker]
    try:
        node = yaml.compose(frontmatter_text)
        if isinstance(node, yaml.MappingNode):
            seen_policy_keys: set[str] = set()
            for key_node, _ in node.value:
                if isinstance(key_node, yaml.ScalarNode) and key_node.value in {
                    "omitClaudeMd",
                    "memory",
                    "skills",
                }:
                    if key_node.value in seen_policy_keys:
                        logger.error(
                            "Duplicate review policy field in %s: %s", path, key_node.value
                        )
                        raise RenderError(
                            path,
                            RenderFailure.INVALID_FRONTMATTER,
                            f"duplicate review policy field: {key_node.value}",
                            provider_label=provider_label,
                        )
                    seen_policy_keys.add(key_node.value)
        payload: object = yaml.safe_load(frontmatter_text)
    except yaml.YAMLError as error:
        if strict_yaml:
            logger.error("Cannot preserve role policy from malformed frontmatter in %s", path)
            raise RenderError(
                path,
                RenderFailure.INVALID_FRONTMATTER,
                "role frontmatter must be strict YAML",
                provider_label=provider_label,
            ) from error
        logger.warning(
            "Provider frontmatter is not strict YAML in %s; extracting required fields: %s",
            path,
            error,
        )
        payload = required_frontmatter_fields(frontmatter_text)

    try:
        frontmatter = frontmatter_type.model_validate(payload)
    except ValidationError as error:
        logger.error("Invalid provider frontmatter in %s: %s", path, error)
        raise RenderError(
            path, RenderFailure.INVALID_FRONTMATTER, str(error), provider_label=provider_label
        ) from error

    body = contents[closing_marker + len("\n---\n") :].lstrip("\n")
    return MarkdownDocument[FrontmatterT](frontmatter=frontmatter, body=body)


def required_frontmatter_fields(frontmatter_text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in frontmatter_text.splitlines():
        key, separator, value = line.partition(":")
        if separator and key in {"name", "description"}:
            fields[key] = value.strip()
    return fields


def copy_source_tree(
    source_root: Path,
    target_root: Path,
    adapt_text: Callable[[Path, str], str],
    *,
    provider_label: str = "Codex",
) -> None:
    """Copy a directory tree, dereferencing symlinks and adapting text files."""
    target_root.mkdir(parents=True, exist_ok=True)
    for source_path in sorted(source_root.iterdir()):
        target_path = target_root / source_path.name
        if source_path.is_symlink():
            logger.debug("Dereferencing %s -> %s", source_path, source_path.resolve())
        if source_path.is_dir():
            copy_source_tree(source_path, target_path, adapt_text, provider_label=provider_label)
        elif source_path.is_file():
            copy_source_file(source_path, target_path, adapt_text, provider_label=provider_label)
        else:
            raise RenderError(
                source_path,
                RenderFailure.INVALID_SOURCE,
                "source is not a file or directory",
                provider_label=provider_label,
            )


def copy_source_file(
    source_path: Path,
    target_path: Path,
    adapt_text: Callable[[Path, str], str],
    *,
    provider_label: str = "Codex",
) -> None:
    if source_path.suffix.lower() not in TEXT_SUFFIXES:
        shutil.copy2(source_path, target_path)
        return
    try:
        contents = source_path.read_text(encoding="utf-8")
        target_path.write_text(adapt_text(source_path, contents), encoding="utf-8")
    except (OSError, UnicodeError) as error:
        logger.error("Cannot adapt provider source %s: %s", source_path, error)
        raise RenderError(
            source_path, RenderFailure.IO_ERROR, str(error), provider_label=provider_label
        ) from error


def render_dependency_contract(
    dependencies: tuple[str, ...],
    suite_name: str,
    staging_root: Path,
    *,
    provider_label: str,
) -> Path | None:
    if not dependencies:
        return None

    contract_path = staging_root / DEPENDENCY_CONTRACT_PATH
    contract_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "requires": [
                    {
                        "plugin": dependency,
                        "installation": (
                            f"Install and enable {dependency} before starting a new "
                            f"{provider_label} session."
                        ),
                    }
                    for dependency in dependencies
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    logger.info(
        "Rendered %d explicit dependency contract entries for %s",
        len(dependencies),
        suite_name,
    )
    return DEPENDENCY_CONTRACT_PATH
