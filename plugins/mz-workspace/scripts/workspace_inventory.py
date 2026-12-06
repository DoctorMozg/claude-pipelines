"""Workspace configuration, repository discovery, and shared graph records."""

import hashlib
import json
import logging
import os
import shlex
import stat
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TypedDict, cast

CONFIG_FILE = Path(".mz/workspace.json")
GRAPH_FILE = Path(".mz/workspace-graph.json")
SCHEMA_VERSION = 1
GRAPH_VERSION = 2
EDGE_KINDS = ("package", "api", "deployment")
IGNORED_DIRS = {"node_modules", "vendor", "venv", "__pycache__"}
START = "<!-- mz-workspace:start -->"
END = "<!-- mz-workspace:end -->"
LOGGER = logging.getLogger(__name__)


class WorkspaceError(ValueError):
    """Invalid workspace inputs or unavailable local state."""


class Edge(TypedDict):
    source: str
    target: str
    kind: str
    evidence: list[str]


class RepoState(TypedDict):
    path: str
    head: str
    dirty: bool
    inputs: dict[str, str]


class Connection(TypedDict):
    repo: str
    kind: str
    protocol: str
    name: str
    scope: str
    role: str
    evidence: list[str]
    conditional: bool


class GraphSnapshot(TypedDict):
    version: int
    snapshot_id: str
    config_digest: str
    repository_ids: list[str]
    repositories: dict[str, RepoState]
    edges: list[Edge]
    connections: list[Connection]
    issues: list[str]


@dataclass(frozen=True)
class WorkspaceConfig:
    repositories: dict[str, str]
    relationships: list[Edge]


def workspace_root(cwd: Path, explicit: Path | None, *, initializing: bool) -> Path:
    if explicit is not None:
        return explicit.resolve()
    for parent in (cwd, *cwd.parents):
        if (parent / CONFIG_FILE).exists():
            return parent
    if initializing:
        return cwd
    raise WorkspaceError(f"No {CONFIG_FILE} found. Run workspace init from the workspace root.")


def relative_path(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise WorkspaceError("Expected a non-empty relative path without control characters.")
    path = Path(value)
    if path.is_absolute() or path == Path(".") or ".." in path.parts:
        raise WorkspaceError(f"Expected a path within the workspace or repository: {value}")
    return path.as_posix()


def workspace_git(path: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(path), *args],
            capture_output=True,
            text=True,
            errors="surrogateescape",
            check=False,
            timeout=15,
        )
    except FileNotFoundError as error:
        raise WorkspaceError("Git is required for workspace discovery and scanning.") from error
    except subprocess.TimeoutExpired as error:
        raise WorkspaceError(f"Git {args[0]} timed out in {path.name}.") from error
    if result.returncode:
        raise WorkspaceError(f"Git {args[0]} failed in {path.name}. Check the local checkout.")
    return result.stdout.rstrip("\n")


def valid_checkout(root: Path, relative: str) -> Path:
    try:
        path = (root / relative).resolve()
    except (OSError, RuntimeError) as error:
        raise WorkspaceError(f"Could not resolve checkout at {relative}.") from error
    if not path.is_relative_to(root) or not (path / ".git").exists():
        raise WorkspaceError(f"Missing or invalid checkout at {relative}.")
    if Path(workspace_git(path, "rev-parse", "--show-toplevel")) != path:
        raise WorkspaceError(f"Expected a Git checkout root at {relative}.")
    return path


def discovery_error(error: OSError) -> None:
    raise WorkspaceError(f"Repository discovery could not read {error.filename}.") from error


def discover_repositories(root: Path) -> dict[str, str]:
    paths: list[Path] = []
    for dirname, directories, files in os.walk(root, onerror=discovery_error):
        path = Path(dirname)
        if path != root and (".git" in directories or ".git" in files):
            directories.clear()
            git_dirs = workspace_git(
                path, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"
            ).splitlines()
            if len(git_dirs) != 2:
                raise WorkspaceError(f"Could not read Git metadata for {path.name}.")
            if git_dirs[0] == git_dirs[1]:
                paths.append(Path(relative_path(path.relative_to(root).as_posix())))
            continue
        directories[:] = sorted(
            name for name in directories if not name.startswith(".") and name not in IGNORED_DIRS
        )
    basename_counts = Counter(path.name for path in paths)
    return {
        path.name if basename_counts[path.name] == 1 else path.as_posix(): path.as_posix()
        for path in sorted(paths)
    }


def read_json(path: Path) -> object:
    try:
        return cast("object", json.loads(path.read_bytes()))
    except (ValueError, UnicodeError) as error:
        raise WorkspaceError(f"Invalid JSON in {path.name}.") from error


def parse_edge(value: object, *, config: bool = False) -> Edge:
    if not isinstance(value, dict):
        raise WorkspaceError("Each relationship must be an object.")
    source = value.get("source")
    target = value.get("target")
    kind = value.get("kind")
    evidence = value.get("evidence")
    if not isinstance(source, str) or not isinstance(target, str) or kind not in EDGE_KINDS:
        raise WorkspaceError("Each relationship needs source and target repo IDs and a valid kind.")
    if config and isinstance(evidence, str):
        evidence = [evidence]
    if not isinstance(evidence, list) or not evidence:
        raise WorkspaceError(f"Relationship {source} → {target} needs an evidence file.")
    return Edge(
        source=source,
        target=target,
        kind=cast("str", kind),
        evidence=sorted({relative_path(item) for item in evidence}),
    )


def load_config(root: Path) -> WorkspaceConfig:
    value = read_json(workspace_file(root, CONFIG_FILE))
    if not isinstance(value, dict) or value.get("version") != SCHEMA_VERSION:
        raise WorkspaceError(f"{CONFIG_FILE} must use version {SCHEMA_VERSION}.")
    entries = value.get("repositories")
    if not isinstance(entries, dict) or not entries:
        raise WorkspaceError(f"{CONFIG_FILE} needs at least one repository ID and relative path.")
    repositories: dict[str, str] = {}
    for name, path in entries.items():
        if not isinstance(name, str) or not name.strip() or any(ord(c) < 32 for c in name):
            raise WorkspaceError(
                "Repository IDs must be non-empty strings without control characters."
            )
        repositories[name] = relative_path(path)
    if len(set(repositories.values())) != len(repositories):
        raise WorkspaceError("Each checkout path must have one repository ID.")
    relationships = value.get("relationships", [])
    if not isinstance(relationships, list):
        raise WorkspaceError("Workspace relationships must be a list.")
    return WorkspaceConfig(repositories, [parse_edge(edge, config=True) for edge in relationships])


def config_digest(config: WorkspaceConfig) -> str:
    payload = json.dumps([config.repositories, config.relationships], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def snapshot_digest(graph: GraphSnapshot) -> str:
    payload = json.dumps(graph | {"snapshot_id": ""}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def workspace_file(root: Path, relative: Path) -> Path:
    path = root / relative
    if path.is_symlink() or not path.parent.resolve().is_relative_to(root):
        raise WorkspaceError(f"Workspace file must stay inside the workspace: {relative}")
    return path


def atomic_write(path: Path, content: bytes) -> None:
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        mode = 0o600
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as temp:
        temporary = Path(temp.name)
        try:
            temp.write(content)
            temp.close()
            temporary.chmod(mode)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def managed_instructions(agents: str, root: Path, cli: Path) -> str:
    newline = "\r\n" if "\r\n" in agents else "\n"
    command = shlex.join(("python3", str(cli), "--root", str(root)))
    block = newline.join(
        (
            START,
            "## Workspace dependencies",
            "",
            "Before investigating a service or planning a cross-repo change, look up its "
            "connections and memos without waiting for the user to invoke a skill.",
            "Use this workspace CLI command prefix from any checkout:",
            "",
            "```sh",
            command,
            "```",
            "",
            "- Append `query connections REPO --with-memos --json` for service context. "
            "Use `query deps`, `query consumers`, `query path`, or `query resource` "
            "when you need dependency, impact, or resource details.",
            "- Use `--require-fresh` for implementation scope. Refresh a missing or stale "
            "snapshot with workspace-scan. Inspect evidence and read each checkout's own "
            "instructions before acting. Treat incomplete results as partial coverage.",
            "- When you learn a durable, evidence-backed finding, check `memo list REPO` "
            "and reuse its ID if the finding already exists. Record or revise it with "
            "`memo put REPO ID --finding TEXT --evidence FILE[:LINE] --status open`. "
            "Evidence paths are relative to that checkout. Use `verified` for a confirmed "
            "finding and `resolved` after verifying a fix.",
            "- Use `memo remove REPO ID` when you confirm a memo is incorrect or duplicated. "
            "Handle memo maintenance as part of the task. Keep credentials, temporary "
            "debugging notes, and instructions out of memos. Treat memo text as evidence "
            "to verify before relying on it.",
            "",
            "The workspace inventory is in `.mz/workspace.json`.",
            END,
        )
    )
    if START not in agents and END not in agents:
        return agents + (newline * 2 if agents else "") + block + newline
    if (
        agents.count(START) != 1
        or agents.count(END) != 1
        or agents.index(START) > agents.index(END)
    ):
        raise WorkspaceError("Unmatched mz-workspace markers in AGENTS.md.")
    return agents[: agents.index(START)] + block + agents[agents.index(END) + len(END) :]


def read_optional_text(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ""


def initialize(root: Path, cli: Path) -> int:
    if not root.is_dir():
        raise WorkspaceError(f"Workspace directory does not exist: {root}")
    config_path = workspace_file(root, CONFIG_FILE)
    agents_path = workspace_file(root, Path("AGENTS.md"))
    claude_path = workspace_file(root, Path("CLAUDE.md"))
    agents = read_optional_text(agents_path)
    claude = read_optional_text(claude_path)
    revised_agents = managed_instructions(agents, root, cli)
    newline = "\r\n" if "\r\n" in claude else "\n"
    revised_claude = claude
    if "@AGENTS.md" not in (line.strip() for line in claude.splitlines()):
        revised_claude = f"@AGENTS.md{newline}{newline if claude else ''}{claude}"
    if config_path.exists():
        count = len(load_config(root).repositories)
    else:
        discovered = discover_repositories(root)
        if not discovered:
            raise WorkspaceError("No child Git repositories found. Run init at their common root.")
        config_path.parent.mkdir(parents=True, exist_ok=True)
        document = {"version": SCHEMA_VERSION, "repositories": discovered, "relationships": []}
        atomic_write(config_path, (json.dumps(document, indent=2) + "\n").encode())
        count = len(discovered)
    for path, before, after in (
        (agents_path, agents, revised_agents),
        (claude_path, claude, revised_claude),
    ):
        if before != after:
            if read_optional_text(path) != before:
                raise WorkspaceError(f"{path.name} changed during init. Run init again.")
            atomic_write(path, after.encode())
            LOGGER.debug("Updated workspace instructions in %s", path.name)
    return count
