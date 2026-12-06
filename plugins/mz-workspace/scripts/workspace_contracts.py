"""Find API contract definitions and their evidenced use in checkouts."""

from __future__ import annotations

import configparser
import json
import logging
import posixpath
import re
import shlex
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from workspace_inventory import Connection

LOGGER = logging.getLogger(__name__)
FORMATS = {".json", ".yaml", ".yml"}
PROTOCOLS = ("openapi", "asyncapi")
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
VERSION = re.compile(r"[1-9][0-9]*\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?")
DOCUMENT_MARKER = re.compile(
    rb"""(?m)^(?:\xef\xbb\xbf)?["']?(?:openapi|asyncapi)["']?\s*:|"(?:openapi|asyncapi)"\s*:"""
)
YAML_KEY = re.compile(
    r"""^(?P<indent> *)(?P<list>- +)?(?P<key>"[^"]+"|'[^']+'|[^#:\s].*?)"""
    r":(?=[ \t]|$)[ \t]*(?P<value>.*)$"
)
GENERATORS = {
    "datamodel-codegen": ("--input",),
    "openapi-generator": ("--input-spec", "-i"),
    "openapi-generator-cli": ("--input-spec", "-i"),
    "swagger-codegen": ("--input-spec", "-i"),
}


@dataclass
class Document:
    protocol: str
    operations: set[str] = field(default_factory=set)
    servers: set[str] = field(default_factory=set)
    references: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class ContractKey:
    owner: str
    protocol: str
    name: str


def _json_object(content: bytes) -> dict[str, object]:
    try:
        data: object = json.loads(content)
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _json_references(data: object) -> set[str]:
    references: set[str] = set()
    nodes = [data]
    while nodes:
        node = nodes.pop()
        if isinstance(node, dict):
            if isinstance(reference := node.get("$ref"), str):
                references.add(reference)
            nodes.extend(node.values())
        elif isinstance(node, list):
            nodes.extend(node)
    return references


def _read_json_document(content: bytes) -> Document | None:
    data = _json_object(content)
    protocols = [
        name
        for name in PROTOCOLS
        if isinstance(version := data.get(name), str) and VERSION.fullmatch(version)
    ]
    if len(protocols) != 1 or not isinstance(data.get("info"), dict):
        return None
    document = Document(protocols[0], references=_json_references(data))
    if document.protocol == "openapi":
        if isinstance(paths := data.get("paths"), dict):
            for route, item in paths.items():
                if route.startswith("/") and isinstance(item, dict):
                    document.operations.update(
                        f"{method.upper()} {route}" for method in HTTP_METHODS & item.keys()
                    )
        if isinstance(servers := data.get("servers"), list):
            document.servers.update(
                url
                for server in servers
                if isinstance(server, dict) and isinstance(url := server.get("url"), str)
            )
    return document


def _scalar(value: str) -> str:
    value = value.strip()
    if value.startswith("#"):
        return ""
    if value.startswith(("'", '"')):
        quoted = re.match(r"""^(['"])(.*?)\1(?:\s*(?:#.*)?)$""", value)
        return quoted[2] if quoted else ""
    return re.split(r"\s+#", value, maxsplit=1)[0].rstrip()


def _read_yaml_document(content: bytes) -> Document | None:
    try:
        source = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    roots: dict[str, str] = {}
    operations: set[str] = set()
    references: set[str] = set()
    servers: set[str] = set()
    section = route = ""
    block_indent: int | None = None
    route_indent: int | None = None
    method_indent: int | None = None
    server_key_indent: int | None = None
    for line in source.splitlines():
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        if not stripped or stripped.startswith("#"):
            continue
        if block_indent is not None and indent > block_indent:
            continue
        block_indent = None
        match = YAML_KEY.match(line)
        if match is None:
            continue
        key, value = _scalar(match["key"]), _scalar(match["value"])
        if value.startswith(("|", ">")):
            block_indent = indent
        if not indent and not match["list"]:
            section = key
            roots[key] = value
            route, route_indent, method_indent = "", None, None
            server_key_indent = None
        elif section == "paths":
            if route_indent is None:
                route_indent = indent
            if indent == route_indent:
                route = key if key.startswith("/") else ""
                method_indent = None
            elif route:
                if method_indent is None:
                    method_indent = indent
                if indent == method_indent and key in HTTP_METHODS:
                    operations.add(f"{key.upper()} {route}")
        elif section == "servers":
            if marker := match["list"]:
                server_key_indent = indent + len(marker)
            if key == "url" and (match["list"] or indent == server_key_indent):
                servers.add(value)
        if key == "$ref" and value:
            references.add(value)
    protocols = [key for key in PROTOCOLS if VERSION.fullmatch(roots.get(key, ""))]
    info = roots.get("info")
    if len(protocols) != 1 or info is None or (info and not info.startswith("{")):
        return None
    return Document(protocols[0], operations, servers, references)


def _read_document(path: str, content: bytes) -> Document | None:
    suffix = PurePosixPath(path).suffix
    if suffix not in FORMATS or not DOCUMENT_MARKER.search(content):
        return None
    if suffix == ".json":
        return _read_json_document(content)
    return _read_yaml_document(content)


def _mounts(content: bytes, slugs: dict[str, set[str]]) -> dict[str, str]:
    mounts: dict[str, set[str]] = defaultdict(set)
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",), strict=False)
    try:
        parser.read_string(content.decode())
    except (configparser.Error, UnicodeError):
        return {}
    for section in parser.sections():
        if not section.startswith('submodule "'):
            continue
        mount = parser.get(section, "path", fallback="").strip().strip('"')
        url = parser.get(section, "url", fallback="").strip().strip('"')
        slug = re.split(r"[/:]", url.rstrip("/"))[-1].removesuffix(".git").lower()
        owners = slugs.get(slug, set())
        path = PurePosixPath(mount)
        if path.parts and not path.is_absolute() and ".." not in path.parts:
            mounts[path.as_posix()].update(owners)
    return {path: next(iter(owners)) for path, owners in mounts.items() if len(owners) == 1}


def _generator_arguments(line: str) -> list[str]:
    try:
        args = shlex.split(line.lstrip().lstrip("@+-"), comments=True)
    except ValueError:
        return []
    if args[:2] in (["poetry", "run"], ["uv", "run"], ["npm", "exec"]):
        args = args[2:]
    elif args and args[0] == "npx":
        args = args[1:]
    return args


def _generator_inputs(content: bytes, path: str) -> set[str]:
    if path == "package.json":
        scripts = _json_object(content).get("scripts")
        lines = (
            [script for script in scripts.values() if isinstance(script, str)]
            if isinstance(scripts, dict)
            else []
        )
    elif path.endswith(".sh") or PurePosixPath(path).name == "Makefile":
        lines = content.decode(errors="replace").replace("\\\n", " ").splitlines()
    else:
        return set()
    inputs: set[str] = set()
    for line in lines:
        args = _generator_arguments(line)
        if not args:
            continue
        tool = args[0]
        if tool == "openapi-typescript" and len(args) >= 2:
            inputs.add(args[1])
        if tool == "asyncapi" and args[1:3] == ["generate", "fromTemplate"] and len(args) >= 4:
            inputs.add(args[3])
        for index, arg in enumerate(args[1:], 1):
            flag, equals, value = arg.partition("=")
            if flag in GENERATORS.get(tool, ()):
                if equals:
                    inputs.add(value)
                elif index + 1 < len(args):
                    inputs.add(args[index + 1])
    return inputs


def _normalize_path(base: str, reference: str) -> str | None:
    try:
        uri = urlsplit(reference)
    except ValueError:
        return None
    if uri.scheme or uri.netloc or uri.query or not uri.path or uri.path.startswith("/"):
        return None
    path = posixpath.normpath(posixpath.join(base, unquote(uri.path)))
    if path in {".", ".."} or path.startswith(("../", "/")):
        return None
    return path


def _operations_index(
    documents: dict[ContractKey, Document], slugs: dict[str, set[str]]
) -> dict[tuple[str, str], set[ContractKey]]:
    operations: dict[tuple[str, str], set[ContractKey]] = defaultdict(set)
    for key, document in documents.items():
        if document.protocol != "openapi":
            continue
        if not document.servers:
            for operation in document.operations:
                operations[(key.owner, operation)].add(key)
        for server in document.servers:
            try:
                url = urlsplit(server)
                hostname = url.hostname
                port = url.port
            except ValueError:
                continue
            if url.scheme not in {"http", "https"} or hostname is None:
                continue
            host_scope = f"host:{hostname}:{port}" if port is not None else f"host:{hostname}"
            scopes = {host_scope}
            labels = hostname.split(".")
            if len(labels) == 1 or labels[2:] in (["svc"], ["svc", "cluster", "local"]):
                owners = slugs.get(labels[0], set()) | slugs.get(labels[0].replace("-", "_"), set())
                if len(owners) == 1:
                    scopes.update(owners)
            for operation in document.operations:
                method, _, route = operation.partition(" ")
                for scope in scopes:
                    operations[(scope, f"{method} {url.path.rstrip('/')}{route}")].add(key)
    return operations


def _registered_operations(
    documents: dict[ContractKey, Document],
    slugs: dict[str, set[str]],
    connections: list[Connection],
) -> dict[tuple[str, str], dict[ContractKey, set[str]]]:
    registrations: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in connections:
        if row["kind"] == "http-route" and row["role"] == "serves" and not row["conditional"]:
            registrations[(row["repo"], row["name"])].update(row["evidence"])
    matches: dict[tuple[str, str], dict[ContractKey, set[str]]] = defaultdict(dict)
    for key, document in documents.items():
        if document.protocol != "openapi" or document.servers:
            continue
        path = PurePosixPath(key.name)
        candidates = {
            repo
            for part in (*path.parts[:-1], path.stem)
            for alias in (part, part.replace("-", "_"), part.replace("_", "-"))
            for repo in slugs.get(alias.lower(), ())
        }
        if len(candidates) != 1 or key.owner in candidates:
            continue
        provider = next(iter(candidates))
        for operation in document.operations:
            registration = (provider, operation)
            if evidence := registrations.get(registration):
                matches[registration][key] = evidence
    return matches


def contract_connections(
    sources: dict[str, dict[str, bytes]],
    repositories: dict[str, str],
    connections: list[Connection],
) -> list[Connection]:
    """Build contract definition/use rows from local API specs and explicit references."""
    documents: dict[ContractKey, Document] = {}
    paths: dict[str, ContractKey] = {}
    slugs: dict[str, set[str]] = defaultdict(set)
    bundles: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for repo, files in sources.items():
        root = repositories[repo]
        for label in {repo, PurePosixPath(root).name}:
            slugs[label.lower()].add(repo)
        for filename, content in files.items():
            if (document := _read_document(filename, content)) is not None:
                workspace_path = f"{root}/{filename}"
                key = ContractKey(repo, document.protocol, filename)
                documents[key] = document
                paths[workspace_path] = key
                bundles[repo][document.protocol].add(workspace_path)

    records: dict[tuple[str, ContractKey, str], set[str]] = defaultdict(set)
    for path, key in paths.items():
        records[(key.owner, key, "defines")].add(path)
    for owner, protocols in bundles.items():
        for protocol, evidence in protocols.items():
            records[(owner, ContractKey(owner, protocol, "."), "defines")].add(min(evidence))

    for repo, files in sources.items():
        root = repositories[repo]
        mount_path = f"{root}/.gitmodules"
        mounts = _mounts(files.get(".gitmodules", b""), slugs)
        for owner in set(mounts.values()) - {repo}:
            for protocol in bundles.get(owner, {}):
                records[(repo, ContractKey(owner, protocol, "."), "uses")].add(mount_path)
        for filename, content in files.items():
            file_path = f"{root}/{filename}"
            references = {(root, path) for path in _generator_inputs(content, filename)}
            if (document_key := paths.get(file_path)) is not None:
                base = posixpath.dirname(file_path)
                references.update((base, path) for path in documents[document_key].references)
            for base, reference in references:
                normalized = _normalize_path(base, reference)
                if normalized is None:
                    continue
                if (target := paths.get(normalized)) is not None and target.owner != repo:
                    records[(repo, target, "uses")].add(file_path)
                for mount, owner in mounts.items():
                    prefix = f"{root}/{mount}/"
                    if normalized.startswith(prefix):
                        target = paths.get(f"{repositories[owner]}/{normalized[len(prefix) :]}")
                        if target is not None and target.owner != repo:
                            records[(repo, target, "uses")].update((file_path, mount_path))

    operations = _operations_index(documents, slugs)
    groups: dict[str, set[ContractKey]] = defaultdict(set)
    for (provider, operation), matching_specs in _registered_operations(
        documents, slugs, connections
    ).items():
        if len(matching_specs) != 1:
            continue
        key, evidence = next(iter(matching_specs.items()))
        operations[(provider, operation)].add(key)
        group = ContractKey(key.owner, key.protocol, f"api:{provider}")
        groups[provider].add(group)
        group_evidence = records[(key.owner, group, "defines")]
        group_evidence.update(records[(key.owner, key, "defines")])
        group_evidence.update(evidence)

    for connection in connections:
        if connection["kind"] == "http-route" and not connection["conditional"]:
            matching = operations.get((connection["scope"], connection["name"]), set())
        elif (
            connection["kind"] == "service"
            and connection["protocol"] == "http"
            and connection["scope"] == "workspace"
            and connection["role"] == "calls"
            and connection["repo"] != connection["name"]
        ):
            matching = groups.get(connection["name"], set())
        else:
            continue
        if len(matching) == 1:
            key = next(iter(matching))
            if key.owner != connection["repo"]:
                records[(connection["repo"], key, "uses")].update(connection["evidence"])

    LOGGER.debug(
        "Found %d API contract files and %d contract records", len(documents), len(records)
    )
    return [
        Connection(
            repo=repo,
            kind="contract",
            protocol=key.protocol,
            name=key.name,
            scope=key.owner,
            role=role,
            evidence=sorted(evidence),
            conditional=role == "uses" and key.name.startswith("api:"),
        )
        for (repo, key, role), evidence in sorted(
            records.items(),
            key=lambda item: (
                item[0][0],
                item[0][1].owner,
                item[0][1].protocol,
                item[0][1].name,
                item[0][2],
            ),
        )
    ]
