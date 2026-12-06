"""Collect dependency evidence and verify the inputs behind a saved graph."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import stat
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from workspace_connections import connection_edges, merge_connections
from workspace_contracts import contract_connections
from workspace_infrastructure import infrastructure_connections
from workspace_inventory import (
    GRAPH_VERSION,
    Edge,
    GraphSnapshot,
    RepoState,
    WorkspaceConfig,
    WorkspaceError,
    config_digest,
    snapshot_digest,
    valid_checkout,
    workspace_git,
)
from workspace_kafka import kafka_connections
from workspace_protocols import protocol_connections
from workspace_services import discover_services, signal_path

LOGGER = logging.getLogger(__name__)
NPM_INPUT = "package.json"
PYTHON_INPUT = "pyproject.toml"
PYTHON_NAME = r"[a-zA-Z0-9](?:[a-zA-Z0-9._-]*[a-zA-Z0-9])?"
PYTHON_REQUIREMENT = re.compile(rf"^\s*({PYTHON_NAME})(?=[\s\[(@=<>!~;]|$)")
NPM_ALIAS = re.compile(r"npm:((?:@[^/@]+/)?[^/@\s]+)(?:@.+)?")


@dataclass(frozen=True)
class Package:
    manifest: str
    name: str | None
    dependencies: set[str]
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Checkout:
    path: Path
    head: str


def _read_checkout(root: Path, relative: str, repo: str, seen: dict[Path, str]) -> Checkout:
    checkout = valid_checkout(root, relative)
    info = workspace_git(
        checkout, "rev-parse", "--path-format=absolute", "--git-common-dir", "--verify", "HEAD"
    ).splitlines()
    if len(info) != 2:
        raise WorkspaceError("could not identify Git checkout and HEAD")
    identity = Path(info[0]).resolve()
    if identity in seen:
        raise WorkspaceError(f"duplicate Git checkout identity shared with {seen[identity]}")
    seen[identity] = repo
    return Checkout(checkout, info[1])


def _read_input(checkout: Path, relative: str) -> bytes | None:
    path = checkout / relative
    try:
        target = path.resolve()
        if not target.is_relative_to(checkout) or ".git" in target.relative_to(checkout).parts:
            raise WorkspaceError(f"{relative} resolves outside the checkout's source files")
        if not stat.S_ISREG(target.stat().st_mode):
            raise WorkspaceError(f"{relative} is not a regular file")
        return target.read_bytes()
    except FileNotFoundError:
        return None
    except (OSError, RuntimeError) as exc:
        raise WorkspaceError(f"could not read {relative}") from exc


def _read_inputs(checkout: Path, evidence: set[str], issues: list[str]) -> dict[str, bytes]:
    required = evidence | {NPM_INPUT, PYTHON_INPUT}
    try:
        paths = workspace_git(
            checkout,
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            "*.py",
            "*.proto",
            "*.rs",
            "*.sh",
            "*.yml",
            "*.yaml",
            "*.toml",
            "*.json",
            "Makefile",
            "*/Makefile",
            ".gitmodules",
        ).split("\0")
    except WorkspaceError as exc:
        issues.append(str(exc))
        paths = []
    automatic = {path for path in paths if signal_path(path)}
    inputs: dict[str, bytes] = {}
    for filename in sorted(required | automatic):
        try:
            if filename not in required and (checkout / filename).is_symlink():
                continue
            content = _read_input(checkout, filename)
        except WorkspaceError as exc:
            issues.append(str(exc))
        else:
            if content is not None:
                inputs[filename] = content
            elif filename in evidence:
                issues.append(f"missing declared evidence {filename}")
    return inputs


def _fingerprints(inputs: dict[str, bytes]) -> dict[str, str]:
    return {path: hashlib.sha256(content).hexdigest() for path, content in inputs.items()}


def _npm_package(content: bytes) -> Package:
    root: object = json.loads(content)
    if not isinstance(root, dict):
        raise ValueError("expected a JSON object")
    name = root.get("name")
    if "name" in root and (not isinstance(name, str) or not name.strip()):
        raise ValueError("name must be a nonempty string")
    dependencies: set[str] = set()
    for field in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        entries = root.get(field, {})
        if not isinstance(entries, dict):
            raise ValueError(f"{field} must be an object")
        for dependency, specifier in entries.items():
            if not dependency.strip() or not isinstance(specifier, str):
                raise ValueError(f"{field} must map package names to dependency specifiers")
            if specifier.startswith("npm:"):
                alias = NPM_ALIAS.fullmatch(specifier)
                if alias is None:
                    raise ValueError(f"{field} contains an invalid npm alias")
                dependency = alias[1]
            dependencies.add(dependency)
    return Package(NPM_INPUT, name, dependencies)


def _python_names(requirements: object) -> set[str]:
    if not isinstance(requirements, list):
        raise ValueError("dependencies must be an array of requirement strings")
    names: set[str] = set()
    for requirement in requirements:
        match = PYTHON_REQUIREMENT.match(requirement) if isinstance(requirement, str) else None
        if match is None:
            raise ValueError("expected a distribution name at the start of a requirement")
        names.add(_normalize_python_name(match[1]))
    return names


def _normalize_python_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _table(value: object, field: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be a table")
    return cast("dict[str, object]", value)


def _poetry_names(dependencies: object) -> set[str]:
    entries = _table(dependencies, "Poetry dependencies")
    for name in entries:
        if re.fullmatch(PYTHON_NAME, name) is None:
            raise ValueError("Poetry dependencies must use distribution names")
    return {_normalize_python_name(name) for name in entries if name.lower() != "python"}


def _python_package(content: bytes) -> Package:
    root = tomllib.loads(content.decode())
    project = _table(root.get("project", {}), "project")
    tool = _table(root.get("tool", {}), "tool")
    poetry = _table(tool.get("poetry", {}), "tool.poetry")
    name = project.get("name", poetry.get("name"))
    if name is not None:
        if not isinstance(name, str) or re.fullmatch(PYTHON_NAME, name) is None:
            raise ValueError("project name must be a distribution name")
        name = _normalize_python_name(name)
    elif "project" in root or (poetry and poetry.get("package-mode") is not False):
        raise ValueError("project.name or tool.poetry.name is required")

    dynamic = project.get("dynamic", [])
    if not isinstance(dynamic, list) or not all(isinstance(item, str) for item in dynamic):
        raise ValueError("project.dynamic must be an array of metadata names")
    optional = _table(project.get("optional-dependencies", {}), "project.optional-dependencies")
    dependencies = _python_names(project.get("dependencies", []))
    for requirements in optional.values():
        dependencies.update(_python_names(requirements))
    # PEP 621 governs published metadata, with Poetry supplying explicitly dynamic dependencies.
    poetry_main = "project" not in root or "dependencies" in dynamic
    if poetry_main:
        dependencies.update(_poetry_names(poetry.get("dependencies", {})))
    dependencies.update(_poetry_names(poetry.get("dev-dependencies", {})))
    for group in _table(poetry.get("group", {}), "tool.poetry.group").values():
        group_deps = _table(group, "Poetry dependency group").get("dependencies", {})
        dependencies.update(_poetry_names(group_deps))
    notes = tuple(
        f"project.{field} is dynamic and needs workspace declarations for internal edges"
        for field in ("dependencies", "optional-dependencies")
        if field in dynamic and not (field == "dependencies" and "dependencies" in poetry)
    )
    return Package(PYTHON_INPUT, name, dependencies, notes)


def _collect_packages(inputs: dict[str, bytes], issues: list[str]) -> list[Package]:
    packages: list[Package] = []
    for filename, read in ((NPM_INPUT, _npm_package), (PYTHON_INPUT, _python_package)):
        if filename not in inputs:
            continue
        try:
            package = read(inputs[filename])
        except (ValueError, RecursionError) as exc:
            issues.append(f"{filename} could not be parsed ({exc!s})")
        else:
            packages.append(package)
            issues.extend(f"{filename}: {note}" for note in package.notes)
    return packages


def _repo_inputs(config: WorkspaceConfig) -> dict[str, set[str]]:
    evidence: dict[str, set[str]] = defaultdict(set)
    for edge in config.relationships:
        evidence[edge["source"]].update(edge["evidence"])
    return evidence


def _edges(
    config: WorkspaceConfig,
    repositories: dict[str, RepoState],
    manifests: dict[str, list[Package]],
    discoveries: list[Edge],
    issues: list[str],
) -> list[Edge]:
    providers: dict[tuple[str, str], list[str]] = defaultdict(list)
    for repo, packages in manifests.items():
        for package in packages:
            if package.name is not None:
                providers[(package.manifest, package.name)].append(repo)
    for (manifest, name), owners in sorted(providers.items()):
        if len(owners) > 1:
            issues.append(f"{manifest} has ambiguous ownership of {name}: {', '.join(owners)}")

    relationships: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for source, packages in manifests.items():
        for package in packages:
            for dependency in package.dependencies:
                owners = providers.get((package.manifest, dependency), [])
                if len(owners) == 1 and owners[0] != source:
                    target = owners[0]
                    relationships[(source, target, "package")].update(
                        (Path(config.repositories[repo]) / package.manifest).as_posix()
                        for repo in (source, target)
                    )

    for edge in discoveries:
        relationships[(edge["source"], edge["target"], edge["kind"])].update(edge["evidence"])

    for edge in config.relationships:
        source, target = edge["source"], edge["target"]
        unknown = sorted({source, target} - config.repositories.keys())
        if unknown:
            issues.append(
                f"relationship {source} → {target} uses unknown repos: {', '.join(unknown)}"
            )
            continue
        if source not in repositories or target not in repositories:
            continue
        if all(path in repositories[source]["inputs"] for path in edge["evidence"]):
            relationships[(source, target, edge["kind"])].update(
                (Path(config.repositories[source]) / path).as_posix() for path in edge["evidence"]
            )
    return [
        Edge(source=source, target=target, kind=kind, evidence=sorted(paths))
        for (source, target, kind), paths in sorted(relationships.items())
    ]


def scan_workspace(root: Path, config: WorkspaceConfig) -> GraphSnapshot:
    """Read selected working trees and build a deterministic graph of local evidence."""
    evidence = _repo_inputs(config)
    repositories: dict[str, RepoState] = {}
    manifests: dict[str, list[Package]] = {}
    sources: dict[str, dict[str, bytes]] = {}
    issues: list[str] = []
    seen: dict[Path, str] = {}
    for repo, relative in sorted(config.repositories.items()):
        try:
            checkout = _read_checkout(root, relative, repo, seen)
        except WorkspaceError as exc:
            issues.append(f"{repo}: {exc}")
            continue
        repo_issues: list[str] = []
        try:
            dirty = bool(
                workspace_git(checkout.path, "status", "--porcelain=v1", "--untracked-files=normal")
            )
        except WorkspaceError as exc:
            repo_issues.append(str(exc))
            dirty = True
        inputs = _read_inputs(checkout.path, evidence.get(repo, set()), repo_issues)
        repositories[repo] = RepoState(
            path=relative, head=checkout.head, dirty=dirty, inputs=_fingerprints(inputs)
        )
        manifests[repo] = _collect_packages(inputs, repo_issues)
        sources[repo] = {path: content for path, content in inputs.items() if signal_path(path)}
        issues.extend(f"{repo}: {issue}" for issue in repo_issues)

    discovered, connections = discover_services(sources, config.repositories)
    connections.extend(protocol_connections(sources, config.repositories))
    connections.extend(infrastructure_connections(sources, config.repositories))
    connections.extend(contract_connections(sources, config.repositories, connections))
    connections.extend(kafka_connections(sources, config.repositories))
    connections = merge_connections(connections)
    discovered.extend(connection_edges(connections))
    edges = _edges(config, repositories, manifests, discovered, issues)
    graph = GraphSnapshot(
        version=GRAPH_VERSION,
        snapshot_id="",
        config_digest=config_digest(config),
        repository_ids=sorted(config.repositories),
        repositories=repositories,
        edges=edges,
        connections=connections,
        issues=issues,
    )
    graph["snapshot_id"] = snapshot_digest(graph)
    LOGGER.debug("Scanned %d repositories and found %d edges", len(repositories), len(edges))
    return graph


def check_freshness(root: Path, config: WorkspaceConfig, graph: GraphSnapshot) -> list[str]:
    """Compare the present checkout revisions and evidence bytes with the recorded inputs."""
    if config_digest(config) != graph["config_digest"]:
        return ["workspace inventory or declared relationships changed"]
    evidence = _repo_inputs(config)
    changes: list[str] = []
    known_issues = set(graph["issues"])
    seen: dict[Path, str] = {}
    for repo, relative in sorted(config.repositories.items()):
        previous = graph["repositories"].get(repo)
        try:
            checkout = _read_checkout(root, relative, repo, seen)
        except WorkspaceError as exc:
            if previous is not None:
                changes.append(f"{repo}: checkout unavailable ({exc})")
            continue
        if previous is None:
            changes.append(f"{repo}: checkout became available")
            continue
        if checkout.head != previous["head"]:
            changes.append(f"{repo}: HEAD changed")
        repo_issues: list[str] = []
        inputs = _fingerprints(_read_inputs(checkout.path, evidence.get(repo, set()), repo_issues))
        changes.extend(
            f"{repo}: {issue}" for issue in repo_issues if f"{repo}: {issue}" not in known_issues
        )
        before = previous["inputs"]
        changed_paths = sorted(
            path for path in before.keys() | inputs.keys() if before.get(path) != inputs.get(path)
        )
        if changed_paths:
            examples = ", ".join(changed_paths[:8])
            remaining = len(changed_paths) - 8
            if remaining > 0:
                examples += f", and {remaining} more"
            changes.append(f"{repo}: graph inputs changed ({examples})")
    LOGGER.debug("Found %d changes since the workspace scan", len(changes))
    return changes
