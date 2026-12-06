"""Normalize connection evidence and project matching endpoints into repo edges."""

from collections import defaultdict
from collections.abc import Iterator

from workspace_inventory import Connection, Edge

INCOMING = {"serves", "subscribes", "provides", "defines"}
OUTGOING = {"calls", "publishes", "connects", "uses", "reads", "writes", "migrates"}
DEPENDENCY_ROLES = {
    "calls": ("serves", "api"),
    "subscribes": ("publishes", "api"),
    "connects": ("provides", "deployment"),
    "reads": ("provides", "deployment"),
    "writes": ("provides", "deployment"),
    "migrates": ("provides", "deployment"),
    "uses": ("defines", "api"),
}


def resource_key(row: Connection) -> tuple[str, str, str, str]:
    return row["kind"], row["protocol"], row["scope"], row["name"]


def merge_connections(rows: list[Connection]) -> list[Connection]:
    grouped: dict[tuple[str, str, str, str, str, str, bool], set[str]] = defaultdict(set)
    for row in rows:
        key = (*resource_key(row), row["repo"], row["role"], row["conditional"])
        grouped[key].update(row["evidence"])
    return [
        Connection(
            repo=repo,
            kind=kind,
            protocol=protocol,
            scope=scope,
            name=name,
            role=role,
            conditional=conditional,
            evidence=sorted(paths),
        )
        for (kind, protocol, scope, name, repo, role, conditional), paths in sorted(grouped.items())
    ]


def _pairs(rows: list[Connection]) -> Iterator[tuple[Connection, Connection, str]]:
    endpoints: dict[tuple[str, str, str, str], dict[str, list[Connection]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in rows:
        if row["scope"] and row["scope"] != "unresolved":
            endpoints[resource_key(row)][row["role"]].append(row)
    for roles in endpoints.values():
        for role, (other, kind) in DEPENDENCY_ROLES.items():
            providers = roles.get(other, [])
            if role == "calls" and len({row["repo"] for row in providers}) != 1:
                continue
            for row in roles.get(role, []):
                for provider in providers:
                    yield row, provider, kind


def connection_edges(rows: list[Connection]) -> list[Edge]:
    return [
        Edge(
            source=row["repo"],
            target=provider["repo"],
            kind=kind,
            evidence=sorted(set(row["evidence"]) | set(provider["evidence"])),
        )
        for row, provider, kind in _pairs(rows)
        if row["repo"] != provider["repo"]
    ]


def connection_peers(rows: list[Connection]) -> dict[int, set[str]]:
    peers: dict[int, set[str]] = defaultdict(set)
    for row, provider, _ in _pairs(rows):
        peers[id(row)].add(provider["repo"])
        peers[id(provider)].add(row["repo"])
    return peers
