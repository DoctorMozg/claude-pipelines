#!/usr/bin/env python3
"""Build and query a dependency snapshot for sibling Git repositories."""

import argparse
import fcntl
import json
import logging
import sys
from collections import defaultdict, deque
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from workspace_connections import INCOMING, OUTGOING, connection_peers, resource_key
from workspace_inventory import (
    EDGE_KINDS,
    GRAPH_FILE,
    GRAPH_VERSION,
    Connection,
    Edge,
    GraphSnapshot,
    WorkspaceError,
    atomic_write,
    initialize,
    load_config,
    parse_edge,
    read_json,
    relative_path,
    snapshot_digest,
    workspace_file,
    workspace_root,
)
from workspace_memos import Memo, list_memos, memo_arguments, run_memo

LOGGER = logging.getLogger(__name__)
CONNECTION_QUERIES = {"connections", "resource"}


class QueriedConnection(Connection):
    peers: list[str]


class QueryResult(TypedDict):
    status: str
    freshness: str
    snapshot_id: str
    revisions: dict[str, str]
    matches: list[str]
    edges: list[Edge]
    issues: list[str]
    connections: NotRequired[list[QueriedConnection]]
    memos: NotRequired[list[Memo]]


def valid_connection(row: object, repositories: set[str]) -> bool:
    if not isinstance(row, dict):
        return False
    for field in ("repo", "kind", "name", "protocol", "scope", "role"):
        value = row.get(field)
        if not isinstance(value, str) or not value or any(ord(char) < 32 for char in value):
            return False
    evidence = row.get("evidence")
    return (
        row["repo"] in repositories
        and row["role"] in INCOMING | OUTGOING
        and isinstance(row.get("conditional"), bool)
        and isinstance(evidence, list)
        and bool(evidence)
        and all(relative_path(path) == path for path in evidence)
    )


def required_snapshot(root: Path) -> GraphSnapshot:
    path = workspace_file(root, GRAPH_FILE)
    try:
        raw = read_json(path)
    except FileNotFoundError as error:
        raise WorkspaceError(f"No {GRAPH_FILE} found. Run workspace scan first.") from error

    if (
        not isinstance(raw, dict)
        or raw.get("version") != GRAPH_VERSION
        or not isinstance(raw.get("snapshot_id"), str)
        or not isinstance(raw.get("config_digest"), str)
        or not isinstance(raw.get("repositories"), dict)
        or not isinstance(raw.get("edges"), list)
        or not isinstance(raw.get("connections"), list)
        or not isinstance(raw.get("issues"), list)
        or not isinstance(raw.get("repository_ids"), list)
        or not all(isinstance(item, str) for item in raw["issues"] + raw["repository_ids"])
    ):
        raise WorkspaceError("Invalid or incompatible workspace snapshot. Run workspace scan.")
    repository_ids = set(raw["repository_ids"])
    for name, state in raw["repositories"].items():
        if (
            name not in repository_ids
            or not isinstance(state, dict)
            or not isinstance(state.get("path"), str)
            or not isinstance(state.get("head"), str)
            or not isinstance(state.get("dirty"), bool)
            or not isinstance(state.get("inputs"), dict)
            or not all(
                isinstance(key, str) and isinstance(digest, str)
                for key, digest in state["inputs"].items()
            )
        ):
            raise WorkspaceError("Invalid repository state in snapshot. Run workspace scan.")
    graph = cast("GraphSnapshot", raw)
    if snapshot_digest(graph) != graph["snapshot_id"]:
        raise WorkspaceError("Workspace snapshot integrity check failed. Run workspace scan.")
    if repository_ids != raw["repositories"].keys() and not raw["issues"]:
        raise WorkspaceError("Missing coverage information in snapshot. Run workspace scan.")
    raw["edges"] = [parse_edge(edge) for edge in raw["edges"]]
    for edge in raw["edges"]:
        if edge["source"] not in raw["repositories"] or edge["target"] not in raw["repositories"]:
            raise WorkspaceError("Snapshot edge refers to an unscanned repo. Run workspace scan.")
    scanned = set(graph["repositories"])
    if not all(valid_connection(row, scanned) for row in graph["connections"]):
        raise WorkspaceError("Invalid connection in snapshot. Run workspace scan.")
    return graph


def shortest_path(
    outgoing: dict[str, list[Edge]], source: str, target: str
) -> tuple[list[str], list[Edge]]:
    queue = deque([source])
    parents: dict[str, Edge] = {}
    seen = {source}
    while queue:
        current = queue.popleft()
        if current == target:
            break
        for edge in outgoing.get(current, []):
            neighbor = edge["target"]
            if neighbor not in seen:
                seen.add(neighbor)
                parents[neighbor] = edge
                queue.append(neighbor)
    if target not in seen:
        return [], []
    path = [target]
    edges: list[Edge] = []
    while path[-1] != source:
        edge = parents[path[-1]]
        edges.append(edge)
        path.append(edge["source"])
    return path[::-1], edges[::-1]


def neighbors(
    adjacency: dict[str, list[Edge]], start: str, *, reverse: bool, transitive: bool
) -> tuple[list[str], list[Edge]]:
    pending = deque([start])
    seen = {start}
    edges: list[Edge] = []
    while pending:
        current = pending.popleft()
        for edge in adjacency.get(current, []):
            neighbor = edge["source"] if reverse else edge["target"]
            if neighbor == start:
                continue
            edges.append(edge)
            if neighbor not in seen:
                seen.add(neighbor)
                if transitive:
                    pending.append(neighbor)
    return sorted(seen - {start}), edges


def query_graph(root: Path, args: argparse.Namespace) -> QueryResult:
    graph = required_snapshot(root)
    result = QueryResult(
        status="incomplete" if graph["issues"] else "ok",
        freshness="unchecked",
        snapshot_id=graph["snapshot_id"],
        revisions={name: state["head"] for name, state in graph["repositories"].items()},
        matches=[],
        edges=[],
        issues=graph["issues"].copy(),
    )
    if args.operation in CONNECTION_QUERIES:
        result["connections"] = []
    if args.require_fresh:
        from workspace_scan import check_freshness

        changed = check_freshness(root, load_config(root), graph)
        if changed:
            result["status"] = result["freshness"] = "stale"
            result["issues"].extend(changed)
            return result
        result["freshness"] = "verified"
        if result["status"] == "incomplete":
            return result

    if args.operation in CONNECTION_QUERIES:
        if args.operation == "connections" and args.repository not in graph["repository_ids"]:
            raise WorkspaceError(f"Unknown repository ID in snapshot: {args.repository}")
        roles = {"incoming": INCOMING, "outgoing": OUTGOING}.get(args.direction)
        by_repo = args.operation == "connections"
        rows = [
            row
            for row in graph["connections"]
            if (row["repo"] if by_repo else row["name"]) == args.repository
            and (args.protocol is None or row["protocol"] == args.protocol)
            and (args.scope is None or row["scope"] == args.scope)
            and (roles is None or row["role"] in roles)
        ]
        keys = {resource_key(row) for row in rows}
        peers = connection_peers([row for row in graph["connections"] if resource_key(row) in keys])
        result["connections"] = [
            QueriedConnection(**row, peers=sorted(peers.get(id(row), ()))) for row in rows
        ]
        result["matches"] = sorted({row["name"] if by_repo else row["repo"] for row in rows})
        return result

    names = [args.repository] if args.target is None else [args.repository, args.target]
    for name in names:
        if name not in graph["repository_ids"]:
            raise WorkspaceError(f"Unknown repository ID in snapshot: {name}")

    reverse = args.operation == "consumers"
    adjacency: dict[str, list[Edge]] = defaultdict(list)
    for edge in graph["edges"]:
        if args.kind is None or edge["kind"] == args.kind:
            key = edge["target"] if reverse else edge["source"]
            adjacency[key].append(edge)
    if args.repository not in graph["repositories"] or (
        args.target is not None and args.target not in graph["repositories"]
    ):
        return result
    if args.operation == "path":
        matches, edges = shortest_path(adjacency, args.repository, args.target)
    else:
        matches, edges = neighbors(
            adjacency, args.repository, reverse=reverse, transitive=args.transitive
        )
    result["matches"] = matches
    result["edges"] = edges
    return result


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="Use this workspace directory.")
    parser.add_argument("--verbose", action="store_true", help="Report scan and query diagnostics.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Discover repos and install workspace guidance.")
    commands.add_parser("scan", help="Refresh the dependency snapshot.")
    memo_arguments(commands.add_parser("memo", help="Manage durable repository findings."))
    query = commands.add_parser("query", help="Query the saved snapshot.")
    query.add_argument(
        "operation", choices=("deps", "consumers", "path", "connections", "resource")
    )
    query.add_argument("repository")
    query.add_argument("target", nargs="?")
    query.add_argument("--transitive", action="store_true", help="Follow all reachable edges.")
    query.add_argument("--kind", choices=EDGE_KINDS, help="Include only edges of this kind.")
    query.add_argument("--direction", choices=("incoming", "outgoing"), help="Filter by role.")
    query.add_argument("--protocol", help="Filter connection records by transport or protocol.")
    query.add_argument("--scope", help="Filter connection records by resource scope.")
    query.add_argument("--json", action="store_true", help="Emit structured output.")
    query.add_argument("--require-fresh", action="store_true", help="Verify local scan inputs.")
    query.add_argument("--with-memos", action="store_true", help="Include active repository memos.")
    return parser


def print_query(result: QueryResult, *, json_output: bool, operation: str) -> None:
    if json_output:
        print(json.dumps(result))
        return
    print(f"Snapshot {result['snapshot_id']} ({result['status']}, freshness {result['freshness']})")
    matches = result["matches"]
    if not matches:
        if result["status"] == "ok":
            print("No matches in the scanned graph.")
    elif operation == "path":
        print(" → ".join(matches))
    else:
        print(", ".join(matches))
    for edge in result["edges"]:
        evidence = ", ".join(edge["evidence"])
        print(f"  {edge['source']} → {edge['target']} ({edge['kind']}) — {evidence}")
    for row in result.get("connections", []):
        evidence = ", ".join(row["evidence"])
        qualifier = ", conditional" if row["conditional"] else ""
        peers = f" [{', '.join(row['peers'])}]" if row["peers"] else ""
        print(
            f"  {row['repo']} {row['role']} {row['name']} "
            f"({row['protocol']}, {row['scope']}{qualifier}){peers} — {evidence}"
        )
    for issue in result["issues"]:
        print(f"  {issue}")
    for memo in result.get("memos", []):
        print(f"  Memo {memo['repo']}/{memo['id']} ({memo['status']})")
        print(f"    {memo['finding']}")
        print(f"    Evidence: {', '.join(memo['evidence'])} at {memo['revision']}")


def publish_scan(root: Path) -> int:
    from workspace_scan import check_freshness, scan_workspace

    path = workspace_file(root, GRAPH_FILE)
    lock_path = workspace_file(root, GRAPH_FILE.with_suffix(".lock"))
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOGGER.warning("Another scan is running. Retry after it finishes.")
            return 3
        graph = scan_workspace(root, load_config(root))
        changed = check_freshness(root, load_config(root), graph)
        if changed:
            LOGGER.warning("Scan inputs changed. Run workspace scan again.")
            for issue in changed:
                LOGGER.warning("%s", issue)
            return 3
        atomic_write(path, (json.dumps(graph, sort_keys=True) + "\n").encode())

    count = len(graph["repositories"])
    edge_count = len(graph["edges"])
    connection_count = len(graph["connections"])
    print(
        f"Scanned {count} of {len(graph['repository_ids'])} repositories. "
        f"Found {edge_count} edges and {connection_count} connections."
    )
    for issue in graph["issues"]:
        LOGGER.warning("%s", issue)
    return 3 if graph["issues"] else 0


def main() -> int:
    parser = create_parser()
    args = parser.parse_args()
    if args.command == "query":
        if (args.operation == "path") != (args.target is not None):
            parser.error("path requires a target repo ID. deps and consumers take one repo ID.")
        if args.operation == "path" and args.transitive:
            parser.error("path already follows transitive dependencies.")
        if args.operation in CONNECTION_QUERIES:
            if args.transitive or args.kind is not None:
                parser.error("connection queries accept --direction, --protocol, and --scope.")
        elif args.direction is not None or args.protocol is not None or args.scope is not None:
            parser.error("--direction, --protocol, and --scope require a connection query.")
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING, format="%(message)s"
    )
    try:
        root = workspace_root(Path.cwd(), args.root, initializing=args.command == "init")
        if args.command == "init":
            count = initialize(root, Path(__file__).resolve())
            print(f"Workspace initialized with {count} repositories. Run workspace scan next.")
        elif args.command == "scan":
            return publish_scan(root)
        elif args.command == "memo":
            run_memo(root, args)
        else:
            result = query_graph(root, args)
            if args.with_memos:
                repos = (
                    set(result["matches"]) if args.operation == "resource" else {args.repository}
                )
                if args.target is not None:
                    repos.add(args.target)
                result["memos"] = list_memos(root, repos)
            print_query(result, json_output=args.json, operation=args.operation)
            if args.require_fresh and result["status"] != "ok":
                return 3
    except (WorkspaceError, OSError, UnicodeError) as error:
        LOGGER.error("workspace: %s", error)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
