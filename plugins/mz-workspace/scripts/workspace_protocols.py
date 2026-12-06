"""Find service dependencies supported by client and server source code."""

from __future__ import annotations

import ast
import logging
import re
import warnings
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from workspace_inventory import Connection

LOGGER = logging.getLogger(__name__)
GRPC_SUFFIX = "_pb2_grpc"
REGISTRATION_PREFIX = "add_"
REGISTRATION_SUFFIX = "Servicer_to_server"
PROTO_IDENTIFIER = r"[A-Za-z_]\w*"
PROTO_TYPE = rf"\.?(?:{PROTO_IDENTIFIER}\.)*{PROTO_IDENTIFIER}"
PROTO_COMMENT_OR_STRING = re.compile(
    r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""
)
PROTO_PACKAGE = re.compile(rf"\bpackage\s+({PROTO_TYPE})\s*;")
PROTO_STRUCTURE = re.compile(
    rf"\bservice\s+(?P<service>{PROTO_IDENTIFIER})\s*\{{"
    rf"|\brpc\s+(?P<rpc>{PROTO_IDENTIFIER})\s*"
    rf"\(\s*(?P<request>(?:stream\s+)?{PROTO_TYPE})\s*\)\s*"
    rf"returns\s*\(\s*(?P<response>(?:stream\s+)?{PROTO_TYPE})\s*\)"
    r"|(?P<brace>[{}])"
)


@dataclass(frozen=True)
class GrpcUse:
    module: str
    service: str
    registration: bool


@dataclass(frozen=True)
class ProtoService:
    package: str
    name: str
    methods: tuple[str, ...]


@dataclass(frozen=True)
class GrpcEvidence:
    repo: str
    use: GrpcUse
    paths: frozenset[str]
    proto: ProtoService | None = None
    proto_path: str | None = None


def _qualified_name(expression: ast.expr) -> str:
    parts: list[str] = []
    while isinstance(expression, ast.Attribute):
        parts.append(expression.attr)
        expression = expression.value
    if not isinstance(expression, ast.Name):
        return ""
    return ".".join([expression.id, *reversed(parts)])


def _module_imports(tree: ast.Module, nodes: list[ast.AST]) -> dict[str, str]:
    imports: dict[str, set[str]] = defaultdict(set)
    top_level = set(tree.body)
    shadowed: set[str] = set()
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            prefix = node.module if isinstance(node, ast.ImportFrom) else None
            for alias in node.names:
                name = alias.asname or alias.name
                if node in top_level:
                    imports[name].add(f"{prefix}.{alias.name}" if prefix else alias.name)
                else:
                    shadowed.add(name.split(".", 1)[0])
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            shadowed.add(node.id)
        elif isinstance(node, ast.arg):
            shadowed.add(node.arg)
        elif (
            isinstance(
                node,
                (
                    ast.ClassDef,
                    ast.FunctionDef,
                    ast.AsyncFunctionDef,
                    ast.ExceptHandler,
                    ast.MatchAs,
                    ast.MatchStar,
                ),
            )
            and node.name
        ):
            shadowed.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            shadowed.add(node.rest)
    return {
        name: next(iter(targets))
        for name, targets in imports.items()
        if len(targets) == 1 and name.split(".", 1)[0] not in shadowed
    }


def _grpc_use(reference: str, imports: dict[str, str]) -> GrpcUse | None:
    imported = imports.get(reference)
    if imported is None:
        owner, _, member = reference.rpartition(".")
        if owner not in imports:
            return None
        imported = f"{imports[owner]}.{member}"
    module, _, member = imported.rpartition(".")
    if not module.endswith(GRPC_SUFFIX):
        return None
    if member.endswith("Stub") and len(member) > len("Stub"):
        return GrpcUse(module.removesuffix(GRPC_SUFFIX), member.removesuffix("Stub"), False)
    if member.startswith(REGISTRATION_PREFIX) and member.endswith(REGISTRATION_SUFFIX):
        service = member.removeprefix(REGISTRATION_PREFIX).removesuffix(REGISTRATION_SUFFIX)
        if service:
            return GrpcUse(module.removesuffix(GRPC_SUFFIX), service, True)
    return None


def _grpc_uses(content: bytes) -> set[GrpcUse]:
    if b"_pb2_grpc" not in content or not (b"Stub" in content or b"Servicer_to_server" in content):
        return set()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(content)
    except (SyntaxError, ValueError, RecursionError):
        return set()
    nodes = list(ast.walk(tree))
    imports = _module_imports(tree, nodes)
    return {
        usage
        for node in nodes
        if isinstance(node, ast.Call)
        and (usage := _grpc_use(_qualified_name(node.func), imports)) is not None
    }


def _proto_services(content: bytes) -> list[ProtoService]:
    try:
        source = PROTO_COMMENT_OR_STRING.sub(" ", content.decode("utf-8"))
    except UnicodeDecodeError:
        return []
    package_match = PROTO_PACKAGE.search(source)
    package = package_match[1] if package_match else ""
    services: list[ProtoService] = []
    depth = 0
    service = ""
    methods: set[str] = set()
    for token in PROTO_STRUCTURE.finditer(source):
        if name := token["service"]:
            if depth == 0:
                service = name
            depth += 1
        elif method := token["rpc"]:
            if depth == 1 and service:
                request = " ".join(token["request"].split())
                response = " ".join(token["response"].split())
                methods.add(f"{method}({request}) returns ({response})")
        elif token["brace"] == "{":
            depth += 1
        elif token["brace"] == "}":
            depth -= 1
            if depth == 0 and service:
                if methods:
                    services.append(ProtoService(package, service, tuple(sorted(methods))))
                service = ""
                methods.clear()
    return services


def _repository_evidence(repo: str, sources: dict[str, bytes]) -> list[GrpcEvidence]:
    sites: dict[GrpcUse, set[str]] = defaultdict(set)
    for path, content in sources.items():
        if path.endswith(".py"):
            for use in _grpc_uses(content):
                sites[use].add(path)

    proto_modules = {use.module.rsplit(".", 1)[-1] for use in sites}
    contracts: dict[tuple[str, str], set[tuple[ProtoService, str]]] = defaultdict(set)
    for path, content in sources.items():
        if path.endswith(".proto") and (module := Path(path).stem) in proto_modules:
            for proto in _proto_services(content):
                contracts[(module, proto.name)].add((proto, path))

    evidence: list[GrpcEvidence] = []
    for use, paths in sites.items():
        candidates = contracts[(use.module.rsplit(".", 1)[-1], use.service)]
        if len(candidates) == 1:
            proto, proto_path_string = next(iter(candidates))
            evidence.append(GrpcEvidence(repo, use, frozenset(paths), proto, proto_path_string))
        else:
            evidence.append(GrpcEvidence(repo, use, frozenset(paths)))
    return evidence


def _service_name(endpoint: GrpcEvidence) -> str:
    if endpoint.proto is not None:
        return ".".join(part for part in (endpoint.proto.package, endpoint.proto.name) if part)
    return f"{endpoint.use.module}.{endpoint.use.service}"


def _connection(endpoint: GrpcEvidence, repository_path: str, name: str, scope: str) -> Connection:
    paths = set(endpoint.paths)
    if endpoint.proto_path is not None:
        paths.add(endpoint.proto_path)
    return Connection(
        repo=endpoint.repo,
        kind="service",
        protocol="grpc",
        name=name,
        scope=scope,
        role="serves" if endpoint.use.registration else "calls",
        evidence=sorted((Path(repository_path) / path).as_posix() for path in paths),
        conditional=scope == "unresolved" and not endpoint.use.registration,
    )


def protocol_connections(
    sources: dict[str, dict[str, bytes]], repositories: dict[str, str]
) -> list[Connection]:
    """Collect gRPC usage rows and resolve stub constructions to unique registrations."""
    providers: dict[tuple[str, str], set[GrpcEvidence]] = defaultdict(set)
    proto_providers: dict[ProtoService, set[GrpcEvidence]] = defaultdict(set)
    clients: list[GrpcEvidence] = []
    connections: list[Connection] = []
    for repo, repo_sources in sources.items():
        for endpoint in _repository_evidence(repo, repo_sources):
            if endpoint.use.registration:
                connections.append(
                    _connection(endpoint, repositories[repo], _service_name(endpoint), repo)
                )
                providers[(endpoint.use.module, endpoint.use.service)].add(endpoint)
                if endpoint.proto is not None:
                    proto_providers[endpoint.proto].add(endpoint)
            else:
                clients.append(endpoint)

    for client in clients:
        candidates = {
            provider
            for provider in providers[(client.use.module, client.use.service)]
            if client.proto is None or provider.proto is None
        }
        if client.proto is not None:
            candidates.update(proto_providers[client.proto])
        owners = {provider.repo for provider in candidates}
        if len(owners) != 1:
            connections.append(
                _connection(client, repositories[client.repo], _service_name(client), "unresolved")
            )
            continue
        owner = next(iter(owners))
        connections.extend(
            _connection(client, repositories[client.repo], name, owner)
            for name in sorted({_service_name(candidate) for candidate in candidates})
        )
    LOGGER.debug("Discovered %d Python gRPC connection records", len(connections))
    return connections
