"""Collect scoped database, cache, and message broker connections."""

from __future__ import annotations

import ast
import ipaddress
import json
import logging
import re
import tomllib
import warnings
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from urllib.parse import parse_qs, unquote, urlsplit

from workspace_inventory import Connection
from workspace_services import COMPOSE_NAMES

LOGGER = logging.getLogger(__name__)
LABEL = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}\Z")
YAML_FIELD = re.compile(r"(?P<key>[\w.-]+):(?:[ \t]+(?P<value>.*))?$")
CONNECTION_SETTINGS = {
    "DATABASE_URL": "sql",
    "DATABASE_URI": "sql",
    "DATABASE_DSN": "sql",
    "DB_URL": "sql",
    "DB_DSN": "sql",
    "SQLALCHEMY_DATABASE_URL": "sql",
    "SQLALCHEMY_DATABASE_URI": "sql",
    "POSTGRES_URL": "postgresql",
    "POSTGRES_DSN": "postgresql",
    "POSTGRESQL_URL": "postgresql",
    "MYSQL_URL": "mysql",
    "REDIS_URL": "redis",
    "REDIS_HOST": "redis",
    "CACHE_URL": "redis",
    "BROKER_URL": "broker",
    "CELERY_BROKER_URL": "broker",
    "AMQP_URL": "amqp",
    "AMQP_DSN": "amqp",
    "RABBITMQ_URL": "amqp",
    "NATS_URL": "nats",
    "MQTT_URL": "mqtt",
}
CALL_PROTOCOLS = {
    "sqlalchemy.create_engine": "sql",
    "sqlalchemy.ext.asyncio.create_async_engine": "sql",
    "asyncpg.connect": "postgresql",
    "asyncpg.create_pool": "postgresql",
    "psycopg.connect": "postgresql",
    "psycopg2.connect": "postgresql",
    "redis.from_url": "redis",
    "redis.Redis.from_url": "redis",
    "redis.asyncio.from_url": "redis",
    "redis.asyncio.Redis.from_url": "redis",
    "aio_pika.connect": "amqp",
    "aio_pika.connect_robust": "amqp",
}
REDIS_CLIENTS = {"redis.Redis", "redis.StrictRedis", "redis.asyncio.Redis"}


@dataclass(frozen=True)
class Protocol:
    name: str
    kind: str
    port: int


POSTGRES = Protocol("postgresql", "database", 5432)
MYSQL = Protocol("mysql", "database", 3306)
REDIS = Protocol("redis", "cache", 6379)
AMQP = Protocol("amqp", "broker", 5672)
NATS = Protocol("nats", "broker", 4222)
MQTT = Protocol("mqtt", "broker", 1883)
PROTOCOLS = {
    "postgresql": POSTGRES,
    "postgres": POSTGRES,
    "mysql": MYSQL,
    "redis": REDIS,
    "rediss": REDIS,
    "amqp": AMQP,
    "amqps": replace(AMQP, port=5671),
    "nats": NATS,
    "mqtt": MQTT,
    "mqtts": replace(MQTT, port=8883),
}
IMAGES = {
    "postgres": POSTGRES,
    "mysql": MYSQL,
    "redis": REDIS,
    "rabbitmq": AMQP,
    "nats": NATS,
    "eclipse-mosquitto": MQTT,
}


@dataclass(frozen=True)
class Resource:
    kind: str
    protocol: str
    name: str
    scope: str
    conditional: bool = False


@dataclass(frozen=True)
class ComposeService:
    name: str
    fields: dict[str, str]
    environment: dict[str, str]

    def protocol(self) -> Protocol | None:
        image = self.fields.get("image", "").split("@", 1)[0].split(":", 1)[0]
        return IMAGES.get(image.removeprefix("docker.io/").removeprefix("library/"))


def _yaml_value(text: str) -> str:
    # Only plain and simply quoted scalars are relevant to these facts.
    quoted = re.fullmatch(r"(['\"])(.*?)\1(?:[ \t]+#.*)?", text)
    return quoted[2] if quoted else text.split(" #", 1)[0].strip()


def _compose(content: bytes) -> list[ComposeService]:
    services: list[ComposeService] = []
    service_indent = property_indent = 0
    service: ComposeService | None = None
    in_services = in_environment = False
    for line in content.decode(errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            in_services = stripped == "services:"
            service_indent = 0
        elif in_services:
            service_indent = service_indent or indent
            field = YAML_FIELD.fullmatch(stripped)
            if indent == service_indent:
                service = None
                property_indent = 0
                if field and not field["value"]:
                    service = ComposeService(field["key"], {}, {})
                    services.append(service)
            elif service is not None:
                property_indent = property_indent or indent
                if indent == property_indent:
                    in_environment = bool(field and field["key"] == "environment")
                    if field and field["value"]:
                        service.fields[field["key"]] = _yaml_value(field["value"])
                elif in_environment:
                    if field and field["value"]:
                        service.environment[field["key"]] = _yaml_value(field["value"])
                    elif stripped.startswith("- "):
                        key, separator, value = _yaml_value(stripped[2:]).partition("=")
                        if separator:
                            service.environment[key] = value
    return services


class RepositoryResources:
    def __init__(self, repo: str, relative: str, files: dict[str, bytes]) -> None:
        self.repo = repo
        self.relative = PurePosixPath(relative)
        self.evidence: dict[tuple[Resource, str], set[str]] = defaultdict(set)
        self.compose = {
            path: _compose(content)
            for path, content in files.items()
            if PurePosixPath(path).name in COMPOSE_NAMES
        }
        counts = Counter(service.name for services in self.compose.values() for service in services)
        self.local_services = {
            (service.name, protocol.port): protocol.name
            for services in self.compose.values()
            for service in services
            if counts[service.name] == 1 and (protocol := service.protocol()) is not None
        }

    def add(self, resource: Resource | None, path: str, role: str = "connects") -> None:
        if resource is not None:
            self.evidence[resource, role].add((self.relative / path).as_posix())

    def unresolved(self, protocol: str, setting: str) -> Resource:
        known = PROTOCOLS.get(protocol)
        kind = known.kind if known else "database" if protocol == "sql" else "broker"
        return Resource(kind, protocol, setting, f"repo:{self.repo}", conditional=True)

    def endpoint(self, protocol: Protocol, host: str, port: int) -> tuple[str, bool] | None:
        if not 0 < port <= 65535:
            return None
        host = host.lower().removesuffix(".")
        try:
            address = ipaddress.ip_address(host)
            local = address.is_loopback or address.is_unspecified or address.is_link_local
            host = f"[{address}]" if address.version == 6 else str(address)
        except ValueError:
            if not LABEL.fullmatch(host):
                return None
            local = "." not in host or host.endswith(".localhost")
        if self.local_services.get((host, port)) == protocol.name:
            return f"compose:{self.repo}:{host}:{port}", False
        return (
            (f"repo:{self.repo}:{host}:{port}", True)
            if local
            else (f"endpoint:{host}:{port}", False)
        )

    def uri(
        self, value: str, expected: str | None = None, *, redis_db: str = "0"
    ) -> Resource | None:
        if any(character.isspace() for character in value):
            return None
        try:
            parsed = urlsplit(value)
            protocol = PROTOCOLS.get(parsed.scheme.split("+", 1)[0])
            if protocol is None or parsed.hostname is None:
                return None
            if expected is not None and expected not in {
                protocol.name,
                {"database": "sql", "broker": "broker"}.get(protocol.kind),
            }:
                return None
            port = parsed.port if parsed.port is not None else protocol.port
            endpoint = self.endpoint(protocol, parsed.hostname, port)
        except ValueError:
            return None
        if endpoint is None:
            return None

        scope, conditional = endpoint
        query = parse_qs(parsed.query, keep_blank_values=True)
        name = unquote(parsed.path.removeprefix("/"))
        if protocol.kind == "database" and (
            not name or query.keys() & {"dbname", "host", "port", "database"}
        ):
            return self.unresolved(protocol.name, "database")
        if protocol.name == "redis":
            name = query.get("db", [name or redis_db])[0]
            if not name.isascii() or not name.isdecimal() or len(name) > 6:
                return None
            name = str(int(name))
        if protocol.name == "amqp":
            name = name or "/"
        if protocol.kind == "broker":
            name = name or "default"
        if LABEL.fullmatch(name) or (protocol.name == "amqp" and name == "/"):
            return Resource(protocol.kind, protocol.name, name, scope, conditional)
        return None

    def compose_connections(self) -> None:
        for path, services in self.compose.items():
            for service in services:
                self.config(service.environment, path)
                protocol = service.protocol()
                if protocol is None or (service.name, protocol.port) not in self.local_services:
                    continue
                scope = f"compose:{self.repo}:{service.name}:{protocol.port}"
                setting = {
                    "postgresql": "POSTGRES_DB",
                    "mysql": "MYSQL_DATABASE",
                    "amqp": "RABBITMQ_DEFAULT_VHOST",
                }.get(protocol.name, "")
                default = {"redis": "0", "amqp": "/"}.get(protocol.name, "default")
                name = service.environment.get(
                    setting, "" if protocol.kind == "database" else default
                )
                if LABEL.fullmatch(name) or (protocol.name == "amqp" and name == "/"):
                    self.add(Resource(protocol.kind, protocol.name, name, scope), path, "provides")
                else:
                    self.add(self.unresolved(protocol.name, setting or "default"), path, "provides")

    def config(self, values: dict[str, object] | dict[str, str], path: str) -> None:
        for key, value in values.items():
            protocol = CONNECTION_SETTINGS.get(key.upper())
            if protocol is not None and isinstance(value, str):
                self.add(self.uri(value, protocol), path)

    def records(self) -> list[Connection]:
        return [
            Connection(
                repo=self.repo,
                kind=resource.kind,
                protocol=resource.protocol,
                name=resource.name,
                scope=resource.scope,
                conditional=resource.conditional,
                role=role,
                evidence=sorted(paths),
            )
            for (resource, role), paths in self.evidence.items()
        ]


def _config_values(path: PurePosixPath, content: bytes) -> dict[str, object]:
    excluded = {"example", "examples", "sample", "template", "readme", "schema"}
    if excluded.intersection(re.split(r"[_.-]", path.stem.lower())):
        return {}
    if not ({"config", "settings"} & set(path.parts[:-1]) or path.stem in {"config", "settings"}):
        return {}
    if path.suffix == ".toml":
        return tomllib.loads(content.decode())
    if path.suffix == ".json":
        value: object = json.loads(content)
        if isinstance(value, dict):
            return {key: item for key, item in value.items() if isinstance(key, str)}
    if path.suffix in {".yml", ".yaml"}:
        return {
            field["key"]: _yaml_value(field["value"])
            for line in content.decode().splitlines()
            if (field := YAML_FIELD.fullmatch(line)) and field["value"]
        }
    return {}


def _dotted(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (parent := _dotted(node.value)):
        return f"{parent}.{node.attr}"
    return ""


def _argument(call: ast.Call, index: int, *keys: str) -> ast.expr | None:
    for keyword in call.keywords:
        if keyword.arg in keys:
            return keyword.value
    return call.args[index] if index < len(call.args) else None


def _integer(node: ast.expr | None, default: int) -> int | None:
    if node is None:
        return default
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    return None


class PythonConnections(ast.NodeVisitor):
    def __init__(self, repo: RepositoryResources, path: str) -> None:
        self.repo = repo
        self.path = path
        self.imports: dict[str, str] = {}
        self.strings: dict[str, str] = {}
        self.brokers: dict[str, Resource] = {}
        self.channels: dict[str, Resource] = {}

    def _call_name(self, node: ast.expr) -> str:
        base, *parts = _dotted(node).split(".")
        return ".".join([self.imports[base], *parts]) if base in self.imports else ""

    def _string(self, node: ast.expr | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return self.strings.get(node.id) if isinstance(node, ast.Name) else None

    def _setting(self, node: ast.expr | None) -> str | None:
        if isinstance(node, ast.Call):
            name = self._call_name(node.func)
            possible = (
                self._string(_argument(node, 0, "key"))
                if name in {"os.getenv", "os.environ.get"}
                else None
            )
        elif isinstance(node, ast.Subscript) and self._call_name(node.value) == "os.environ":
            possible = self._string(node.slice)
        elif isinstance(node, ast.expr):
            possible = _dotted(node).rsplit(".", 1)[-1].upper()
        else:
            possible = None
        return possible if possible in CONNECTION_SETTINGS else None

    def _resource(
        self, node: ast.expr | None, protocol: str, *, redis_db: str = "0"
    ) -> Resource | None:
        value = self._string(node)
        if value is not None:
            return self.repo.uri(value, protocol, redis_db=redis_db)
        setting = self._setting(node)
        if setting is None:
            return None
        selected = CONNECTION_SETTINGS[setting] if protocol in {"sql", "broker"} else protocol
        return self.repo.unresolved(selected, setting)

    def _pika(self, call: ast.Call) -> Resource | None:
        params = _argument(call, 0, "parameters")
        if isinstance(params, ast.Call) and self._call_name(params.func) == "pika.URLParameters":
            return self._resource(_argument(params, 0, "url"), "amqp")
        return None

    def _redis(self, call: ast.Call) -> Resource | None:
        argument = _argument(call, 0, "host")
        host = self._string(argument)
        if host is None:
            setting = self._setting(argument)
            return self.repo.unresolved("redis", setting) if setting else None
        port = _integer(_argument(call, 1, "port"), REDIS.port)
        db = _integer(_argument(call, 2, "db"), 0)
        if port is None or db is None or db < 0:
            return None
        endpoint = self.repo.endpoint(REDIS, host, port)
        if endpoint is None:
            return None
        scope, conditional = endpoint
        return Resource("cache", "redis", str(db), scope, conditional)

    def _queue(self, call: ast.Call) -> None:
        if not isinstance(call.func, ast.Attribute) or not isinstance(call.func.value, ast.Name):
            return
        broker = self.channels.get(call.func.value.id)
        if broker is None or broker.scope == f"repo:{self.repo.repo}":
            return
        if call.func.attr == "basic_publish" and self._string(_argument(call, 0, "exchange")) == "":
            name = self._string(_argument(call, 1, "routing_key"))
            role = "publishes"
        elif call.func.attr == "basic_consume":
            name = self._string(_argument(call, 0, "queue"))
            role = "subscribes"
        else:
            return
        if name and LABEL.fullmatch(name):
            self.repo.add(
                replace(
                    broker, kind="queue", name=name, scope=f"{broker.scope}/vhost:{broker.name}"
                ),
                self.path,
                role,
            )

    def visit_Import(self, node: ast.Import) -> None:
        for name in node.names:
            self.imports[name.asname or name.name.split(".", 1)[0]] = (
                name.name if name.asname else name.name.split(".", 1)[0]
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module and node.level == 0:
            for name in node.names:
                self.imports[name.asname or name.name] = f"{node.module}.{name.name}"

    def visit_Call(self, node: ast.Call) -> None:
        name = self._call_name(node.func)
        if (protocol := CALL_PROTOCOLS.get(name)) is not None:
            db = _integer(_argument(node, 1, "db"), 0) if protocol == "redis" else 0
            redis_db = str(db) if db is not None else ""
            resource = self._resource(_argument(node, 0, "url", "dsn"), protocol, redis_db=redis_db)
            self.repo.add(resource, self.path)
        elif name == "pika.BlockingConnection":
            self.repo.add(self._pika(node), self.path)
        elif name in REDIS_CLIENTS:
            self.repo.add(self._redis(node), self.path)
        else:
            self._queue(node)
        self.generic_visit(node)

    def _bind(self, target: ast.expr, value: ast.expr | None) -> None:
        if not isinstance(target, ast.Name):
            return
        resource = channel = None
        literal = self._string(value)
        if isinstance(value, ast.Call):
            if self._call_name(value.func) == "pika.BlockingConnection":
                resource = self._pika(value)
            elif isinstance(value.func, ast.Attribute) and value.func.attr == "channel":
                receiver = value.func.value
                if isinstance(receiver, ast.Name):
                    channel = self.brokers.get(receiver.id)
        self.imports.pop(target.id, None)
        self.brokers.pop(target.id, None)
        self.channels.pop(target.id, None)
        self.strings.pop(target.id, None)
        if channel is not None:
            self.channels[target.id] = channel
        if resource is not None:
            self.brokers[target.id] = resource
        if literal is not None:
            self.strings[target.id] = literal
            self.repo.config({target.id: literal}, self.path)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        for target in node.targets:
            self._bind(target, node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.generic_visit(node)
        self._bind(node.target, node.value)

    def _nested(self, body: list[ast.stmt], params: list[ast.arg]) -> None:
        visitor = PythonConnections(self.repo, self.path)
        visitor.imports = self.imports.copy()
        visitor.strings = self.strings.copy()
        visitor.brokers = self.brokers.copy()
        visitor.channels = self.channels.copy()
        for param in params:
            visitor.imports.pop(param.arg, None)
            visitor.strings.pop(param.arg, None)
            visitor.brokers.pop(param.arg, None)
            visitor.channels.pop(param.arg, None)
        for statement in body:
            visitor.visit(statement)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        args = node.args
        self._nested(
            node.body,
            [
                *args.posonlyargs,
                *args.args,
                *args.kwonlyargs,
                *filter(None, (args.vararg, args.kwarg)),
            ],
        )

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._nested(node.body, [])


RUST_TOKEN = re.compile(
    r'(?P<comment>//[^\n]*|/\*)|r(?P<hashes>\#*)"(?P<raw>.*?)"(?P=hashes)'
    r'|"(?P<string>(?:\\.|[^"\\])*)"'
    r"|'(?:\\.|[^'\\\n])'",
    re.DOTALL,
)
RUST_COMMENT_MARKER = re.compile(r"/\*|\*/")
RUST_CONNECT = re.compile(
    r"(?<!:)\b(?P<qualified>sqlx\s*::\s*(?:(?:postgres|mysql)\s*::\s*)?)?"
    r"\b(?P<pool>PgPool|MySqlPool)(?:\s*::\s*connect(?:_lazy)?|"
    r"Options\s*::\s*new\s*\(\)(?:\s*\.\s*\w+\s*\([^()]*\))*?\s*\.\s*connect(?:_lazy)?)\s*\("
)
RUST_ENV = re.compile(r"\s*&?\s*(?:std\s*::\s*)?env\s*::\s*var\s*\(")
RUST_VARIABLE = re.compile(r"\s*&?\s*(?P<name>\w+)\s*(?:[),]|\.as_str\(\))")
RUST_DEADPOOL_IMPORT = re.compile(r"\buse\s+deadpool_postgres\s*::([^;]+);")
RUST_POSTGRES_CONFIG = re.compile(
    r"\blet\s+(?P<config>\w+)\s*:\s*(?P<qualified>tokio_postgres\s*::\s*)?Config\b\s*="
    r"\s*(?P<setting>\w+)\s*\.\s*parse\s*\(\)"
)
RUST_BRACE = re.compile(r"[{}]")
WHITESPACE = re.compile(r"\s*")


def _rust_literals(source: str) -> tuple[str, dict[int, str]]:
    parts: list[str] = []
    literals: dict[int, str] = {}
    position = 0
    while match := RUST_TOKEN.search(source, position):
        parts.append(source[position : match.start()])
        position = match.end()
        if match[0] == "/*":
            depth = 1
            while depth and (delimiter := RUST_COMMENT_MARKER.search(source, position)):
                depth += 1 if delimiter[0] == "/*" else -1
                position = delimiter.end()
            if depth:
                position = len(source)
        elif (literal := match["raw"]) is not None or (
            (literal := match["string"]) is not None and "\\" not in literal
        ):
            literals[match.start()] = literal
        parts.append(" " * (position - match.start()))
    parts.append(source[position:])
    return "".join(parts), literals


def _rust_value(source: str, literals: dict[int, str], position: int) -> str | None:
    after_space = WHITESPACE.match(source, position)
    assert after_space is not None
    return literals.get(after_space.end())


def _rust_block_end(source: str, position: int) -> int:
    depth = 1
    for token in RUST_BRACE.finditer(source, position):
        depth += 1 if token[0] == "{" else -1
        if depth == 0:
            return token.start()
    return len(source)


def _deadpool_connections(repo: RepositoryResources, path: str, source: str) -> None:
    imported = {
        symbol
        for statement in RUST_DEADPOOL_IMPORT.finditer(source)
        for symbol in re.findall(r"\b(?:Manager|Pool)\b(?!\s+as\b)", statement[1])
    }
    if imported != {"Manager", "Pool"}:
        return
    config_imported = re.search(r"\buse\s+tokio_postgres\s*::\s*Config\s*;", source)
    for declaration in RUST_POSTGRES_CONFIG.finditer(source):
        setting = declaration["setting"].upper()
        if setting not in CONNECTION_SETTINGS or not (declaration["qualified"] or config_imported):
            continue
        remaining = source[declaration.end() : _rust_block_end(source, declaration.end())]
        config = declaration["config"]
        manager = re.search(
            rf"\blet\s+(\w+)\s*=\s*Manager\s*::\s*from_config\(\s*{config}\s*,",
            remaining,
        )
        if manager and re.search(
            rf"\bPool\s*::\s*builder\(\s*{manager[1]}\s*\)", remaining[manager.end() :]
        ):
            repo.add(repo.unresolved("postgresql", setting), path)


def _rust_connections(repo: RepositoryResources, path: str, content: bytes) -> None:
    source = content.decode(errors="replace")
    masked, literals = _rust_literals(source)
    if "deadpool_postgres" in masked:
        _deadpool_connections(repo, path, masked)
    for call in RUST_CONNECT.finditer(masked):
        pool = call["pool"]
        if not call["qualified"] and not re.search(
            rf"\buse\s+sqlx\s*::[^;]*\b{pool}(?:Options)?\b", masked
        ):
            continue
        protocol = "postgresql" if pool == "PgPool" else "mysql"
        value = _rust_value(source, literals, call.end())
        if value is not None:
            repo.add(repo.uri(value, protocol), path)
        else:
            env = RUST_ENV.match(masked, call.end())
            variable = RUST_VARIABLE.match(masked, call.end())
            setting = _rust_value(source, literals, env.end()) if env else None
            if setting is None and variable:
                setting = variable["name"].upper()
            if setting is not None and setting in CONNECTION_SETTINGS:
                repo.add(repo.unresolved(protocol, setting), path)


def infrastructure_connections(
    sources: dict[str, dict[str, bytes]], repositories: dict[str, str]
) -> list[Connection]:
    """Build local connection facts without persisting raw URLs or config values."""
    records: list[Connection] = []
    for name, files in sorted(sources.items()):
        repo = RepositoryResources(name, repositories[name], files)
        repo.compose_connections()
        for filename, content in files.items():
            path = PurePosixPath(filename)
            if path.name in COMPOSE_NAMES:
                continue
            try:
                if path.suffix == ".py" and any(
                    marker in content
                    for marker in (b"://", b"sqlalchemy", b"asyncpg", b"psycopg", b"redis", b"pika")
                ):
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", SyntaxWarning)
                        tree = ast.parse(content)
                    PythonConnections(repo, filename).visit(tree)
                elif path.suffix == ".rs" and (
                    b"sqlx" in content or b"deadpool_postgres" in content
                ):
                    _rust_connections(repo, filename, content)
                elif path.suffix in {".toml", ".yaml", ".yml", ".json"}:
                    repo.config(_config_values(path, content), filename)
            except (SyntaxError, ValueError, RecursionError):
                LOGGER.debug("Could not parse infrastructure evidence in %s/%s", name, filename)
        records.extend(repo.records())
    LOGGER.debug("Found %d infrastructure connections", len(records))
    return sorted(
        records,
        key=lambda item: (
            item["repo"],
            item["kind"],
            item["protocol"],
            item["scope"],
            item["name"],
            item["role"],
        ),
    )
