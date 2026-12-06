"""Discover service links from Python endpoints, Compose names, and Git submodules."""

from __future__ import annotations

import ast
import configparser
import logging
import re
import warnings
from collections import defaultdict
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from workspace_inventory import Connection, Edge

LOGGER = logging.getLogger(__name__)
COMPOSE_NAMES = {"compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml"}
SERVICE_KEY = re.compile(r"""(?P<quote>['"]?)(?P<name>[a-zA-Z0-9][\w.-]*)(?P=quote):\s*(?:#.*)?$""")
ENDPOINT_SETTING = re.compile(r"([A-Z][A-Z0-9_]*?)_(?:SERVICE|API)_(?:BASE_)?URL")
SERVICE_SUFFIXES = {"service", "api"}
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "options", "head"}
ROUTE_MARKER = re.compile(rb"@\s*[\w.]+\.(?:get|post|put|patch|delete|options|head)\s*\(")
NONPRODUCTION_DIRS = {
    "__pycache__",
    "dist",
    "examples",
    "generated",
    "migrations",
    "node_modules",
    "test",
    "tests",
    "vendor",
    "venv",
}


def signal_path(filename: str) -> bool:
    """Use Git's candidate set, then exclude generated and nonproduction files."""
    path = PurePosixPath(filename)
    if filename == ".gitmodules":
        return True
    if any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in filename):
        return False
    if any(part.startswith(".") or part.lower() in NONPRODUCTION_DIRS for part in path.parts):
        return False
    if path.name in COMPOSE_NAMES:
        return True
    if path.suffix in {".yml", ".yaml", ".json", ".toml"}:
        words = set(re.split(r"[-_.]", path.stem.lower())) | set(path.parts[:-1])
        return not words & {"lock", "lockfile", "fixture", "fixtures", "secret", "secrets"}
    if path.name == "Makefile" or path.suffix in {".rs", ".sh"}:
        return True
    return (
        path.suffix in {".py", ".proto"}
        and not path.name.startswith(("test_", "conftest."))
        and not path.name.endswith(("_test.py", "_pb2.py", "_pb2_grpc.py"))
    )


def _label(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _compose_names(content: bytes) -> list[str]:
    names: list[str] = []
    service_indent: int | None = None
    in_services = False
    for line in content.decode(errors="replace").splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if not indent:
            in_services = re.fullmatch(r"services:\s*(?:#.*)?", line) is not None
            service_indent = None
        elif in_services:
            if service_indent is None:
                service_indent = indent
            match = SERVICE_KEY.fullmatch(stripped)
            if indent == service_indent and match:
                names.append(_label(match["name"]))
    return names


def _submodule_slugs(content: bytes, path: str) -> list[str]:
    config = configparser.ConfigParser(interpolation=None, delimiters=("=",), strict=False)
    try:
        config.read_string(content.decode())
    except (configparser.Error, UnicodeError):
        LOGGER.debug("Could not parse submodule declarations in %s", path)
        return []
    return [
        re.split(r"[/:]", url.strip().strip('"').rstrip("/"))[-1].removesuffix(".git").lower()
        for section in config.sections()
        if section.startswith('submodule "') and config.has_option(section, "path")
        if (url := config.get(section, "url", fallback=""))
    ]


def _service_stem(label: str) -> str:
    parts = label.split("-")
    if len(parts) > 1 and parts[-1] in {"python", "typescript"}:
        parts.pop()
    if len(parts) > 1 and parts[-1] in SERVICE_SUFFIXES:
        parts.pop()
    return "-".join(parts)


class ServiceNames:
    def __init__(self) -> None:
        self.hosts: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        self.settings: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        self.slugs: dict[str, set[str]] = defaultdict(set)

    def add_checkout(self, repo: str, relative: str) -> None:
        for name in {repo, PurePosixPath(relative).name}:
            self.slugs[name.lower()].add(repo)
            label = _label(name)
            self.hosts[label].setdefault(repo, set())
            self.settings[_service_stem(label)].setdefault(repo, set())

    def add_compose(self, repo: str, path: str, content: bytes) -> None:
        for name in _compose_names(content):
            self.hosts[name][repo].add(path)
            stem = _service_stem(name)
            self.settings[stem][repo].add(path)
            # Deployment names often prefix the service label with a project name.
            if "-" in stem and name.rsplit("-", 1)[-1] in SERVICE_SUFFIXES:
                self.settings[stem.split("-", 1)[1]][repo].add(path)


def _host(value: str) -> tuple[str, bool] | None:
    if not value.startswith(("http://", "https://")):
        return None
    try:
        host = urlsplit(value).hostname
    except ValueError:
        return None
    if host is None:
        return None
    labels = host.rstrip(".").split(".")
    if labels[2:] in (["svc"], ["svc", "cluster", "local"]):
        return _label(labels[0]), True
    if len(labels) == 1 and re.fullmatch(r"[a-z0-9][a-z0-9-]*", host):
        return host, False
    return None


def _endpoint_setting(node: ast.AST) -> str | None:
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.ctx, ast.Load)
        and isinstance(node.value, ast.Name)
        and node.value.id in {"settings", "config"}
        and ENDPOINT_SETTING.fullmatch(node.attr)
    ):
        return node.attr
    return None


def _endpoint_owners(node: ast.AST, names: ServiceNames) -> dict[str, set[str]]:
    setting = _endpoint_setting(node)
    if setting and (match := ENDPOINT_SETTING.fullmatch(setting)):
        stem = _label(match[1])
        return names.settings.get(stem) or names.settings.get(f"{stem}s", {})
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        address = _host(node.value)
        if address:
            label, cluster_local = address
            owners = names.hosts.get(label, {})
            if cluster_local:
                return owners
            return {repo: paths for repo, paths in owners.items() if paths}
    return {}


def _http_repo(url: str, names: ServiceNames) -> str | None:
    address = _host(url)
    if address:
        label, cluster_local = address
        owners = names.hosts.get(label, {})
        resolved = {repo for repo, paths in owners.items() if cluster_local or paths}
        if len(resolved) == 1:
            return next(iter(resolved))
    return None


def _literal_prefix(call: ast.Call) -> str | None:
    for keyword in call.keywords:
        if keyword.arg == "prefix":
            value = keyword.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                prefix: str = value.value
                if (
                    not prefix or (prefix.startswith("/") and not prefix.startswith("//"))
                ) and not any(ord(char) < 32 for char in prefix):
                    return prefix.rstrip("/")
            return None
    return ""


def _module_path(path: str) -> str:
    return path.removeprefix("src/").removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def _python_tree(content: bytes, path: str) -> ast.Module | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            return ast.parse(content, filename=path)
    except (SyntaxError, ValueError, RecursionError):
        LOGGER.debug("Could not parse endpoint references in %s", path)
        return None


def _literal_mounts(tree: ast.Module) -> list[tuple[str, str]]:
    mounts: list[tuple[str, str]] = []
    for statement in tree.body:
        if (
            isinstance(statement, ast.Expr)
            and isinstance(call := statement.value, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "include_router"
            and call.args
            and isinstance(router := call.args[0], ast.Name)
            and (prefix := _literal_prefix(call)) is not None
        ):
            mounts.append((router.id, prefix))
    return mounts


def _imported_mounts(files: dict[str, bytes]) -> dict[str, dict[str, set[tuple[str, str]]]]:
    modules: dict[str, list[str]] = defaultdict(list)
    for filename in files:
        if filename.endswith(".py"):
            modules[_module_path(filename)].append(filename)
    result: dict[str, dict[str, set[tuple[str, str]]]] = defaultdict(lambda: defaultdict(set))
    for filename, content in files.items():
        if not filename.endswith(".py") or b"include_router" not in content:
            continue
        tree = _python_tree(content, filename)
        if tree is None:
            continue
        imports: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for statement in tree.body:
            if not isinstance(statement, ast.ImportFrom):
                continue
            root = statement.module or ""
            if statement.level:
                package = _module_path(filename).split(".")
                if not filename.endswith("__init__.py"):
                    package.pop()
                if statement.level > len(package):
                    continue
                root = ".".join([*package[: len(package) + 1 - statement.level], root]).rstrip(".")
            for alias in statement.names:
                imports[alias.asname or alias.name].add((root, alias.name))
        for symbol, prefix in _literal_mounts(tree):
            bindings = imports.get(symbol, set())
            if len(bindings) == 1:
                module, router = next(iter(bindings))
                paths = modules.get(module, [])
                if len(paths) == 1 and paths[0] != filename:
                    result[paths[0]][router].add((prefix, filename))
    return result


def _router_prefixes(
    tree: ast.Module, imports: dict[str, set[tuple[str, str]]]
) -> dict[str, set[tuple[str, str]]]:
    declared: dict[str, str] = {}
    mounted: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for statement in tree.body:
        if (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and isinstance(target := statement.targets[0], ast.Name)
            and isinstance(call := statement.value, ast.Call)
            and (
                (isinstance(call.func, ast.Name) and call.func.id == "APIRouter")
                or (isinstance(call.func, ast.Attribute) and call.func.attr == "APIRouter")
            )
            and (prefix := _literal_prefix(call)) is not None
        ):
            declared[target.id] = prefix
    for router, prefix in _literal_mounts(tree):
        mounted[router].add((prefix, ""))
    return {
        router: {
            (f"{mount}{prefix}", evidence)
            for mount, evidence in (mounted.get(router, set()) | imports.get(router, set()))
        }
        or {(prefix, "")}
        for router, prefix in declared.items()
    }


def _route_connection(
    node: ast.Call, names: ServiceNames, repo: str, path: str, *, incoming: bool
) -> Connection | None:
    if not isinstance(node.func, ast.Attribute) or node.func.attr not in HTTP_METHODS:
        return None
    first = (
        node.args[0]
        if node.args
        else next((kw.value for kw in node.keywords if kw.arg in {"url", "path"}), None)
    )
    conditional = False
    if (
        not incoming
        and isinstance(first, ast.Call)
        and isinstance(first.func, ast.Name)
        and first.func.id == "urljoin"
        and len(first.args) == 2
        and isinstance(location := first.args[1], ast.Constant)
        and isinstance(location.value, str)
        and location.value.startswith("/")
        and not location.value.startswith("//")
    ):
        owners = _endpoint_owners(first.args[0], names)
        if len(owners) != 1:
            return None
        scope = next(iter(owners))
        route = urlsplit(location.value).path
        role, conditional = "calls", True
    else:
        if not isinstance(first, ast.Constant) or not isinstance(first.value, str):
            return None
        value = first.value
        if incoming:
            if not value.startswith("/") or value.startswith("//"):
                return None
            scope, route, role = repo, value, "serves"
        else:
            if not value.startswith(("https://", "http://")):
                return None
            try:
                url = urlsplit(value)
                if not url.hostname:
                    return None
                destination = _http_repo(value, names)
                scope = destination or f"host:{url.hostname}"
                if destination is None and url.port is not None:
                    scope = f"{scope}:{url.port}"
                route = url.path or "/"
            except ValueError:
                return None
            role = "calls"
            conditional = destination is None and _host(value) is not None
    if any(ord(char) < 32 for char in route + scope):
        return None
    return Connection(
        repo=repo,
        kind="http-route",
        protocol="http",
        name=f"{node.func.attr.upper()} {route}",
        scope=scope,
        role=role,
        evidence=[path],
        conditional=conditional,
    )


def discover_services(
    sources: dict[str, dict[str, bytes]], repositories: dict[str, str]
) -> tuple[list[Edge], list[Connection]]:
    names = ServiceNames()
    for repo, files in sources.items():
        relative = repositories[repo]
        names.add_checkout(repo, relative)
        for filename, content in files.items():
            if PurePosixPath(filename).name in COMPOSE_NAMES:
                names.add_compose(repo, f"{relative}/{filename}", content)

    edges: list[Edge] = []
    connections: list[Connection] = []
    route_sources: dict[str, set[str]] = defaultdict(set)
    compose_providers: set[str] = set()
    called_services: set[str] = set()
    for repo, files in sources.items():
        mounts = _imported_mounts(files)
        for filename, content in files.items():
            path = f"{repositories[repo]}/{filename}"
            if filename == ".gitmodules":
                for slug in _submodule_slugs(content, path):
                    slug_owners = names.slugs.get(slug, set())
                    if len(slug_owners) == 1 and repo not in slug_owners:
                        edges.append(
                            Edge(
                                source=repo,
                                target=next(iter(slug_owners)),
                                kind="package",
                                evidence=[path],
                            )
                        )
            if not filename.endswith(".py") or (
                not any(marker in content for marker in (b"_URL", b"http://", b"https://"))
                and not ROUTE_MARKER.search(content)
            ):
                continue
            tree = _python_tree(content, path)
            if tree is None:
                continue
            nodes = list(ast.walk(tree))
            docstrings = {
                node.body[0].value
                for node in nodes
                if isinstance(
                    node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
                )
                and node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
            }
            decorators = {
                decorator
                for node in nodes
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                for decorator in node.decorator_list
            }
            prefixes = _router_prefixes(tree, mounts.get(filename, {})) if decorators else {}
            evidence: dict[str, set[str]] = defaultdict(set)
            for node in nodes:
                if node in docstrings:
                    continue
                if isinstance(node, ast.Call):
                    route = _route_connection(node, names, repo, path, incoming=node in decorators)
                    if route is not None:
                        if route["role"] == "serves":
                            route_sources[repo].add(path)
                            if (
                                isinstance(node.func, ast.Attribute)
                                and isinstance(node.func.value, ast.Name)
                                and node.func.value.id in prefixes
                            ):
                                method, _, location = route["name"].partition(" ")
                                connections.extend(
                                    route
                                    | {
                                        "name": f"{method} {prefix}{location}",
                                        "evidence": sorted({path, f"{repositories[repo]}/{mount}"})
                                        if mount
                                        else [path],
                                    }
                                    for prefix, mount in sorted(prefixes[node.func.value.id])
                                )
                            else:
                                connections.append(route)
                        else:
                            connections.append(route)
                owners = _endpoint_owners(node, names)
                if len(owners) == 1:
                    target, provider_paths = next(iter(owners.items()))
                    evidence[target].update(provider_paths)
                elif setting := _endpoint_setting(node):
                    connections.append(
                        Connection(
                            repo=repo,
                            kind="service",
                            protocol="http",
                            name=setting,
                            scope="unresolved",
                            role="calls",
                            evidence=[path],
                            conditional=True,
                        )
                    )
            edges.extend(
                Edge(source=repo, target=target, kind="api", evidence=sorted({path, *paths}))
                for target, paths in evidence.items()
                if repo != target
            )
            for target, paths in evidence.items():
                called_services.add(target)
                connections.append(
                    Connection(
                        repo=repo,
                        kind="service",
                        protocol="http",
                        name=target,
                        scope="workspace",
                        role="calls",
                        evidence=[path],
                        conditional=True,
                    )
                )
                if paths:
                    compose_providers.add(target)
                    connections.append(
                        Connection(
                            repo=target,
                            kind="service",
                            protocol="http",
                            name=target,
                            scope="workspace",
                            role="serves",
                            evidence=sorted(paths),
                            conditional=True,
                        )
                    )
    for target in sorted(called_services - compose_providers):
        routes = route_sources.get(target)
        if routes:
            connections.append(
                Connection(
                    repo=target,
                    kind="service",
                    protocol="http",
                    name=target,
                    scope="workspace",
                    role="serves",
                    evidence=[min(routes)],
                    conditional=True,
                )
            )
    return edges, connections
