"""Discover Kafka dependencies from statically identifiable Faust topics."""

import ast
import logging
import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TypeVar

from workspace_inventory import Connection

LOGGER = logging.getLogger(__name__)
TOPIC_MARKERS = (b".topic", b".agent", b".send", b".produce", b".default", b"_topic")
Function = ast.FunctionDef | ast.AsyncFunctionDef
Definition = TypeVar("Definition")


@dataclass(frozen=True)
class Module:
    path: str
    name: str
    tree: ast.Module

    def references(self, definitions: dict[tuple[str, str], Definition]) -> dict[str, Definition]:
        references = {
            name: definition
            for (module, name), definition in definitions.items()
            if module == self.name
        }
        for statement in self.tree.body:
            if isinstance(statement, ast.ImportFrom) and statement.module and not statement.level:
                for imported in statement.names:
                    definition = definitions.get((statement.module, imported.name))
                    if definition is not None:
                        references[imported.asname or imported.name] = definition
        return references


@dataclass(frozen=True)
class Topic:
    name: str
    scope: str
    path: str
    send_method: str
    backend: str = ""
    conditional: bool = False


@dataclass(frozen=True)
class Producer:
    path: str
    default_conditional: bool | None


def scope_nodes(node: ast.AST) -> Iterator[ast.AST]:
    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        yield child
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(child))


def calls(node: ast.AST) -> list[ast.Call]:
    return [child for child in scope_nodes(node) if isinstance(child, ast.Call)]


def simple_assignments(node: ast.AST, *, ignore_none: bool = False) -> dict[str, ast.expr]:
    assignments: dict[str, list[ast.expr]] = defaultdict(list)
    for child in scope_nodes(node):
        if isinstance(child, ast.Assign) and len(child.targets) == 1:
            target = child.targets[0]
            if isinstance(target, ast.Name):
                assignments[target.id].append(child.value)
        elif (
            isinstance(child, ast.AnnAssign)
            and isinstance(child.target, ast.Name)
            and child.value is not None
        ):
            assignments[child.target.id].append(child.value)
    if ignore_none:
        for name, values in assignments.items():
            assignments[name] = [
                expr
                for expr in values
                if not (isinstance(expr, ast.Constant) and expr.value is None)
            ]
    return {key: values[0] for key, values in assignments.items() if len(values) == 1}


def functions(nodes: list[ast.stmt]) -> list[Function]:
    return [node for node in nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]


def faust_apps(module: Module, function: Function | None) -> set[str]:
    app_types = {
        alias.asname or alias.name
        for statement in module.tree.body
        if isinstance(statement, ast.ImportFrom) and statement.module == "faust"
        for alias in statement.names
        if alias.name == "App"
    }
    if not app_types:
        return set()
    apps = {
        name
        for name, expr in simple_assignments(module.tree, ignore_none=True).items()
        if isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Name)
        and expr.func.id in app_types
    }
    if function is not None:
        apps.update(
            arg.arg
            for arg in function.args.posonlyargs + function.args.args + function.args.kwonlyargs
            if isinstance(arg.annotation, ast.Name) and arg.annotation.id in app_types
        )
        apps.update(
            name
            for name, expr in simple_assignments(function, ignore_none=True).items()
            if isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Name)
            and expr.func.id in app_types
        )
    return apps


def argument(call: ast.Call, name: str) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None) or (
        call.args[0] if call.args else None
    )


def topic_name(arg: ast.expr | None) -> tuple[str, str] | None:
    if isinstance(arg, ast.Attribute) and re.fullmatch(r"KAFKA_[A-Z0-9_]+_TOPIC", arg.attr):
        return arg.attr, "configuration"
    if (
        isinstance(arg, ast.Constant)
        and isinstance(arg.value, str)
        and re.fullmatch(r"[a-zA-Z0-9._-]{1,249}", arg.value)
        and arg.value not in {".", ".."}
    ):
        return arg.value, "unresolved"
    return None


def topic_getters(module: Module, producers: dict[str, Producer]) -> dict[tuple[str, str], Topic]:
    if not producers and not any(
        isinstance(statement, ast.ImportFrom) and statement.module == "faust"
        for statement in module.tree.body
    ):
        return {}
    topics: dict[str, Topic] = {}
    for function in [None, *functions(module.tree.body)]:
        scope = function or module.tree
        global_names = {
            name
            for node in scope_nodes(scope)
            if isinstance(node, ast.Global)
            for name in node.names
        }
        apps = faust_apps(module, function)
        for name, declaration in simple_assignments(scope, ignore_none=True).items():
            if (function is not None and name not in global_names) or not isinstance(
                declaration, ast.Call
            ):
                continue
            identity = topic_name(argument(declaration, "topic"))
            if identity is None:
                continue
            topic, topic_scope = identity
            callee = declaration.func
            if isinstance(callee, ast.Attribute) and isinstance(callee.value, ast.Name):
                if callee.attr == "topic" and callee.value.id in apps:
                    topics[name] = Topic(topic, topic_scope, module.path, "send")
                if (
                    callee.attr == "default"
                    and (producer := producers.get(callee.value.id)) is not None
                    and producer.default_conditional is not None
                ):
                    topics[name] = Topic(
                        topic,
                        topic_scope,
                        module.path,
                        "produce",
                        producer.path,
                        producer.default_conditional,
                    )
            elif (
                isinstance(callee, ast.Name) and (producer := producers.get(callee.id)) is not None
            ):
                topics[name] = Topic(topic, topic_scope, module.path, "produce", producer.path)
    getters = {(module.name, name): topic for name, topic in topics.items()}
    for function in functions(module.tree.body):
        for node in function.body:
            if (
                isinstance(node, ast.Return)
                and isinstance(node.value, ast.Name)
                and node.value.id in topics
            ):
                getters[module.name, function.name] = topics[node.value.id]
    return getters


def topic_reference(node: ast.expr, references: dict[str, Topic]) -> Topic | None:
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and not node.args
        and not node.keywords
    ):
        return references.get(node.func.id)
    if isinstance(node, ast.Name):
        return references.get(node.id)
    return None


def function_topics(function: Function, references: dict[str, Topic]) -> dict[str, Topic]:
    local = references.copy()
    for name, expr in simple_assignments(function).items():
        local.pop(name, None)
        if topic := topic_reference(expr, references):
            local[name] = topic
    return local


def registration_calls(owner: ast.AST, apps: set[str]) -> list[ast.Call]:
    active = [call.func for call in calls(owner) if isinstance(call.func, ast.Call)]
    active.extend(
        decorator
        for node in (owner, *scope_nodes(owner))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        for decorator in node.decorator_list
        if isinstance(decorator, ast.Call)
    )
    return [
        call
        for call in active
        if isinstance(call.func, ast.Attribute)
        and call.func.attr == "agent"
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id in apps
        and call.args
    ]


def dispatched_topics(
    function: Function, references: dict[str, Topic], apps: set[str], globals_: dict[str, ast.expr]
) -> set[tuple[Topic, bool]]:
    assignments = globals_ | simple_assignments(function)
    topics: set[tuple[Topic, bool]] = set()
    for node in scope_nodes(function):
        if not isinstance(node, ast.For) or not isinstance(node.target, ast.Tuple):
            continue
        fields = node.target.elts
        iterator = node.iter
        if (
            len(fields) != 2
            or not isinstance(fields[1], ast.Tuple)
            or len(fields[1].elts) != 2
            or not isinstance(getter := fields[1].elts[0], ast.Name)
            or not isinstance(handler := fields[1].elts[1], ast.Name)
            or not isinstance(iterator, ast.Call)
            or not isinstance(iterator.func, ast.Attribute)
            or iterator.func.attr != "items"
            or not isinstance(iterator.func.value, ast.Name)
            or not isinstance(mapping := assignments.get(iterator.func.value.id), ast.Dict)
        ):
            continue
        bindings = simple_assignments(node)
        registrations = set(registration_calls(node, apps))
        dispatched = False
        for invocation in calls(node):
            if (
                not isinstance(invocation.func, ast.Call)
                or invocation.func not in registrations
                or not invocation.args
                or not is_name(invocation.args[0], handler.id)
            ):
                continue
            arg = invocation.func.args[0]
            if isinstance(arg, ast.Name):
                arg = bindings.get(arg.id, arg)
            if isinstance(arg, ast.Call) and is_name(arg.func, getter.id):
                dispatched = True
                break
        if not dispatched:
            continue
        guarded = any(isinstance(child, ast.If) for child in scope_nodes(node))
        for entry in mapping.values:
            if (
                isinstance(entry, ast.Tuple)
                and len(entry.elts) == 2
                and (topic := topic_reference(entry.elts[0], references))
                and topic.send_method == "send"
            ):
                topics.add((topic, guarded))
    return topics


def is_name(node: ast.AST | None, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def field_name(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Attribute) and is_name(node.value, "self"):
        return node.attr
    return None


def constructor_fields(methods: list[Function]) -> dict[str, ast.expr]:
    for method in methods:
        if method.name == "__init__":
            return {
                attr: node.value
                for node in scope_nodes(method)
                if isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and (attr := field_name(node.targets[0])) is not None
            }
    return {}


def producer_wrapper(module: Module, node: ast.ClassDef) -> Producer | None:
    confluent_classes = {
        alias.asname or alias.name
        for stmt in module.tree.body
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "confluent_kafka"
        for alias in stmt.names
        if alias.name in {"Producer", "SerializingProducer"}
    }
    if not confluent_classes:
        return None
    methods = functions(node.body)
    fields = constructor_fields(methods)
    backend_fields = {
        field
        for field, expr in fields.items()
        if isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Name)
        and expr.func.id in confluent_classes
    }
    topic_fields = {name for name, expr in fields.items() if is_name(expr, "topic")}
    if not any(
        isinstance(call.func, ast.Attribute)
        and call.func.attr == "produce"
        and field_name(call.func.value) in backend_fields
        and field_name(argument(call, "topic")) in topic_fields
        for method in methods
        if method.name == "produce"
        for call in calls(method)
    ):
        return None
    for method in methods:
        if method.name != "default" or not any(
            is_name(decorator, "classmethod") for decorator in method.decorator_list
        ):
            continue
        returned_calls = [
            child.value
            for child in scope_nodes(method)
            if isinstance(child, ast.Return) and isinstance(child.value, ast.Call)
        ]
        if any(
            is_name(call.func, "cls") and is_name(argument(call, "topic"), "topic")
            for call in returned_calls
        ):
            guarded = len(returned_calls) > 1 or any(
                isinstance(child, ast.If) for child in scope_nodes(method)
            )
            return Producer(module.path, guarded)
    return Producer(module.path, None)


@dataclass(frozen=True)
class Sender:
    path: str
    registry_keys: set[str]
    fields: dict[str, str]


def sender_class(module: Module, node: ast.ClassDef) -> Sender | None:
    methods = functions(node.body)
    fields = constructor_fields(methods)
    published = {
        expr.id: call.func.attr
        for method in methods
        for call in calls(method)
        if isinstance(call.func, ast.Attribute)
        and call.func.attr in {"send", "produce"}
        and (field := field_name(call.func.value)) is not None
        and isinstance(expr := fields.get(field), ast.Name)
    }
    keys = (
        registry_sends(node) if is_name(fields.get("_topic_registry"), "topic_registry") else set()
    )
    return Sender(module.path, keys, published) if keys or published else None


def registry_key(expr: ast.expr) -> str | None:
    if (
        isinstance(expr, ast.Subscript)
        and isinstance(expr.value, ast.Attribute)
        and expr.value.attr == "_topic_registry"
        and isinstance(expr.value.value, ast.Name)
        and expr.value.value.id == "self"
        and isinstance(expr.slice, ast.Constant)
        and isinstance(expr.slice.value, str)
    ):
        return expr.slice.value
    return None


def registry_sends(class_node: ast.ClassDef) -> set[str]:
    sent: set[str] = set()
    methods = functions(class_node.body)
    helpers = {
        function.name
        for function in methods
        if len(function.args.args) > 1
        and function.args.args[1].arg == "topic"
        and any(
            isinstance(call.func, ast.Attribute)
            and call.func.attr == "send"
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id == "topic"
            for call in calls(function)
        )
    }
    for function in methods:
        for call in calls(function):
            if not isinstance(call.func, ast.Attribute):
                continue
            if call.func.attr == "send" and (key := registry_key(call.func.value)):
                sent.add(key)
            if (
                call.func.attr in helpers
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "self"
            ):
                arguments = call.args[:1] + [kw.value for kw in call.keywords if kw.arg == "topic"]
                sent.update(key for argument in arguments if (key := registry_key(argument)))
    return sent


def injected_topics(
    function: Function, references: dict[str, Topic], senders: dict[str, Sender]
) -> set[tuple[Topic, str]]:
    assignments = simple_assignments(function)
    topics: set[tuple[Topic, str]] = set()
    for call in calls(function):
        if not isinstance(call.func, ast.Name) or call.func.id not in senders:
            continue
        sender = senders[call.func.id]
        for keyword in call.keywords:
            if keyword.arg in sender.fields:
                topic = topic_reference(keyword.value, references)
                if topic is not None and topic.send_method == sender.fields[keyword.arg]:
                    topics.add((topic, sender.path))
            mapping = keyword.value
            if keyword.arg != "topic_registry" or not sender.registry_keys:
                continue
            if isinstance(mapping, ast.Name):
                bound = assignments.get(mapping.id)
                if bound is None:
                    continue
                mapping = bound
            if isinstance(mapping, ast.Dict):
                for key, value in zip(mapping.keys, mapping.values, strict=True):
                    if (
                        isinstance(key, ast.Constant)
                        and isinstance(key.value, str)
                        and key.value in sender.registry_keys
                        and (topic := topic_reference(value, references))
                        and topic.send_method == "send"
                    ):
                        topics.add((topic, sender.path))
    return topics


def collect_modules(files: dict[str, bytes], directory: str) -> list[Module]:
    if not any(
        path.endswith(".py")
        and (
            (b"faust" in content and b".topic" in content)
            or (b"confluent_kafka" in content and b".produce" in content)
        )
        for path, content in files.items()
    ):
        return []
    modules = []
    for path, content in files.items():
        if not path.endswith(".py") or not any(marker in content for marker in TOPIC_MARKERS):
            continue
        try:
            tree = ast.parse(content)
        except (SyntaxError, ValueError, RecursionError):
            LOGGER.debug("Could not parse Kafka source %s/%s", directory, path)
            continue
        parts = PurePosixPath(path).with_suffix("").parts
        name = ".".join(parts).removeprefix("src.")
        modules.append(Module((PurePosixPath(directory) / path).as_posix(), name, tree))
    return modules


def repo_connections(repo: str, files: dict[str, bytes], directory: str) -> list[Connection]:
    modules = collect_modules(files, directory)
    producers: dict[tuple[str, str], Producer] = {}
    senders: dict[tuple[str, str], Sender] = {}
    for module in modules:
        for node in module.tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            if wrapper := producer_wrapper(module, node):
                producers[module.name, node.name] = wrapper
            if sender := sender_class(module, node):
                senders[module.name, node.name] = sender

    getters = {
        key: topic
        for module in modules
        for key, topic in topic_getters(module, module.references(producers)).items()
    }
    observations: dict[tuple[str, str, str, bool], set[str]] = defaultdict(set)

    def record(
        role: str, topic: Topic, paths: tuple[str, ...], *, conditional: bool = False
    ) -> None:
        guarded = conditional or topic.conditional or topic.scope == "configuration"
        evidence = observations[role, topic.scope, topic.name, guarded]
        evidence.update((topic.path, *paths))
        if topic.backend:
            evidence.add(topic.backend)

    for module in modules:
        references = module.references(getters)
        if not references:
            continue
        local_senders = module.references(senders)
        globals_ = simple_assignments(module.tree)
        for function in functions(module.tree.body):
            local = function_topics(function, references)
            for call in calls(function):
                if (
                    isinstance(call.func, ast.Attribute)
                    and call.func.attr in {"send", "produce"}
                    and (topic := topic_reference(call.func.value, local))
                    and call.func.attr == topic.send_method
                ):
                    record("publishes", topic, (module.path,))
            if local_senders:
                for topic, sender_path in injected_topics(function, local, local_senders):
                    record("publishes", topic, (module.path, sender_path))
            if not (apps := faust_apps(module, function)):
                continue
            for call in registration_calls(function, apps):
                topic = topic_reference(call.args[0], local)
                if topic is not None and topic.send_method == "send":
                    record("subscribes", topic, (module.path,))
            for topic, guarded in dispatched_topics(function, local, apps, globals_):
                record("subscribes", topic, (module.path,), conditional=guarded)
    return [
        Connection(
            repo=repo,
            kind="topic",
            protocol="kafka",
            name=topic,
            scope=scope,
            role=role,
            evidence=sorted(paths),
            conditional=conditional,
        )
        for (role, scope, topic, conditional), paths in sorted(observations.items())
    ]


def kafka_connections(
    sources: dict[str, dict[str, bytes]], repositories: dict[str, str]
) -> list[Connection]:
    """Record statically observed Kafka publishes and subscriptions with source evidence."""
    return [
        item
        for repo, files in sorted(sources.items())
        for item in repo_connections(repo, files, repositories[repo])
    ]
