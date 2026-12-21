from __future__ import annotations

import fnmatch
import re
import time
from typing import cast

from execution_amendments import record_amendment
from execution_providers import SEPARATE_CONFIRMATION_APPROVALS
from execution_redact import redact_text
from execution_state import ExecutionError, Json, Object, Store, obj, strings, text

# dag.sh strays carries the same test and protected patterns; a test keeps the two equal.
TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|fixtures?|testdata|golden|snapshots|__snapshots__)/"
    r"|(^|/)test_[^/]*$|_test\.[^/]*$|\.(test|spec)\.[^/]*$|\.(snap|golden)$|(^|/)conftest\.py$"
)
PROTECTED_PATH = re.compile(
    r"(^|/)(migrations?|alembic)/|(^|/)([^/]+\.lock|package-lock\.json|pnpm-lock\.yaml|go\.sum)$"
)
BINARY_PATH = re.compile(
    r"\.(png|jpe?g|gif|webp|ico|pdf|zip|gz|tar|bin|so|dll|exe|woff2?|ttf|wasm|mp[34]|mov)$"
)

GATE_MODES = ("auto", "ask-all")
UNMERGED_DONE = frozenset({"merged", "skipped"})
NARROW_REPAIR_MAX_ATTEMPT = 3
MAX_DEADLINE_EXTENSIONS = 1
MAX_AUTO_TEST_REVIEW_RETRIES = 1
MAX_AUTO_NARROW_REPAIRS = 1


def _ask(rule: str, reason: str) -> Object:
    return {"decision": "ask", "action": "present_gate", "rule": rule, "reason": reason}


def _auto(rule: str, action: str, reason: str, **extra: Json) -> Object:
    return {"decision": "auto", "action": action, "rule": rule, "reason": reason, **extra}


def _flag(request: Object, name: str, *, default: bool | None = None) -> bool:
    value = request.get(name, default)
    if not isinstance(value, bool):
        raise ExecutionError(f"gate-policy {name} must be a boolean, got {value!r}")
    return value


def _count(request: Object, name: str, *, default: int | None = None) -> int:
    value = request.get(name, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ExecutionError(f"gate-policy {name} must be a non-negative integer, got {value!r}")
    return value


def _paths(request: Object, name: str) -> list[str]:
    values = strings(request.get(name), f"gate-policy {name}")
    if not values or any(not value.strip() for value in values):
        raise ExecutionError(f"gate-policy {name} must list at least one path")
    return values


def path_class(path: str) -> str:
    """Return `test` for a path an out-of-plan grant may cover, else why it may not."""
    if path.startswith("/") or ".." in path.split("/") or re.search(r"[*?\[{]", path):
        return "not a plain relative path"
    if PROTECTED_PATH.search(path):
        return "lockfile or migration"
    if BINARY_PATH.search(path):
        return "binary file"
    return "test" if TEST_PATH.search(path) else "not a test, fixture or snapshot path"


def _prefix(glob: str) -> str:
    return re.split(r"[*?\[{]", glob, maxsplit=1)[0]


def _overlaps(path: str, glob: str) -> bool:
    prefix = _prefix(glob)
    return path.startswith(prefix) or prefix.startswith(path)


def _owners_of(dag: Object, unit: str, path: str) -> list[str]:
    owners: list[str] = []
    for value in cast(list[Json], dag.get("units", [])):
        other = obj(value)
        if other.get("kind") != "change" or other.get("id") == unit:
            continue
        if str(other.get("status") or "pending") in UNMERGED_DONE:
            continue
        owns = other.get("owns")
        if isinstance(owns, list) and any(
            isinstance(glob, str) and _overlaps(path, glob) for glob in owns
        ):
            owners.append(str(other.get("id")))
    return owners


def _unit_from(dag: Object, name: str) -> Object | None:
    for value in cast(list[Json], dag.get("units", [])):
        if isinstance(value, dict) and value.get("id") == name:
            return value
    return None


def _history_count(history: list[Json], rule: str, unit: str) -> int:
    return sum(
        1
        for item in history
        if isinstance(item, dict) and item.get("rule") == rule and item.get("unit") == unit
    )


def _replan_owns_only(request: Object) -> Object:
    added = _paths(request, "added_paths")
    blockers = [
        label
        for label, count in (
            ("owns removed", _count(request, "owns_removed", default=0)),
            ("units added", _count(request, "units_added", default=0)),
            ("units removed", _count(request, "units_removed", default=0)),
            ("new depends_on", _count(request, "depends_on_added", default=0)),
            ("DAG review Critical findings", _count(request, "review_critical")),
        )
        if count
    ]
    if _flag(request, "provider_changed", default=False):
        blockers.append("provider change")
    if _flag(request, "size_grown", default=False):
        blockers.append("a unit grew in size")
    if not _flag(request, "lint_ok"):
        blockers.append("DAG lint failed")
    if blockers:
        return _ask(
            "replan_owns_only", "re-plan is more than owns additions: " + ", ".join(blockers)
        )
    return _auto(
        "replan_owns_only",
        "approve_replan",
        f"re-plan only adds {len(added)} owned path(s); lint ok, DAG review 0 Critical",
    )


def _owns_extension(request: Object, dag: Object) -> Object:
    unit = text(request.get("unit"), "gate-policy unit")
    paths = _paths(request, "paths")
    for path in paths:
        verdict = path_class(path)
        if verdict != "test":
            return _ask("owns_extension", f"{path}: {verdict}")
    if not _flag(request, "verify_green"):
        return _ask("owns_extension", f"{unit} verify is not green")
    for path in paths:
        owners = _owners_of(dag, unit, path)
        if owners:
            return _ask("owns_extension", f"{path} is owned by unmerged {', '.join(owners)}")
    current = _unit_from(dag, unit)
    owns = [g for g in cast(list[Json], (current or {}).get("owns", [])) if isinstance(g, str)]
    return _auto(
        "owns_extension",
        "extend_owns",
        f"{len(paths)} test or fixture path(s), verify green, no other unmerged owner",
        owns_patch={"owns": cast(list[Json], owns + [p for p in paths if p not in owns])},
    )


def _test_review_cap(request: Object, history: list[Json]) -> Object:
    unit = text(request.get("unit"), "gate-policy unit")
    findings = request.get("open_findings")
    if not isinstance(findings, list) or not findings:
        raise ExecutionError("gate-policy open_findings must list the open findings")
    if _flag(request, "coverage_cap_hit", default=False):
        return _ask("test_review_cap", "the coverage cap is spent")
    for raw in findings:
        finding = obj(raw, "open_finding")
        if finding.get("kind") != "test_coverage":
            return _ask("test_review_cap", f"open finding is not test coverage: {finding}")
    if _history_count(history, "test_review_cap", unit) >= MAX_AUTO_TEST_REVIEW_RETRIES:
        return _ask("test_review_cap", f"{unit} already had its automatic test-review retry")
    return _auto(
        "test_review_cap",
        "retry_test_review",
        f"first cap for {unit}; {len(findings)} open finding(s), all test coverage",
    )


def _within_owns(path: str, owns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, glob) for glob in owns)


def _narrow_repair(request: Object, dag: Object, history: list[Json]) -> Object:
    unit = text(request.get("unit"), "gate-policy unit")
    attempt = _count(request, "attempt")
    if attempt > NARROW_REPAIR_MAX_ATTEMPT:
        return _ask("narrow_repair", f"attempt {attempt} is past {NARROW_REPAIR_MAX_ATTEMPT}")
    if _flag(request, "family_capped", default=False):
        return _ask("narrow_repair", "the finding family is capped")
    if _flag(request, "critical_recurring"):
        return _ask("narrow_repair", "a Critical finding recurs from the previous attempt")
    files = strings(request.get("blocking_files"), "gate-policy blocking_files")
    if not files:
        return _ask("narrow_repair", "no blocking finding names a file")
    raw_owns = request.get("owns")
    owns = strings(raw_owns, "gate-policy owns") if raw_owns is not None else []
    if raw_owns is None:
        owns = [
            g
            for g in cast(list[Json], (_unit_from(dag, unit) or {}).get("owns", []))
            if isinstance(g, str)
        ]
    outside = [path for path in files if not _within_owns(path, owns)]
    if outside:
        return _ask("narrow_repair", f"finding outside owns: {outside[0]}")
    if _history_count(history, "narrow_repair", unit) >= MAX_AUTO_NARROW_REPAIRS:
        return _ask("narrow_repair", f"{unit} already had its automatic extra repair")
    return _auto(
        "narrow_repair",
        "approve_extra_repair",
        f"attempt {attempt}; {len(files)} blocking file(s), all inside owns",
        approved_repair_reason="auto:narrow_repair",
    )


def _deadline_extension(request: Object, dag: Object, history: list[Json]) -> Object:
    unit = text(request.get("unit"), "gate-policy unit")
    if not _flag(request, "session_active"):
        return _ask("deadline_extension", f"{unit} worker session is not active")
    already = _history_count(history, "deadline_extension", unit)
    if (_unit_from(dag, unit) or {}).get("extended") or already >= MAX_DEADLINE_EXTENSIONS:
        return _ask("deadline_extension", f"{unit} already had its deadline extended")
    return _auto("deadline_extension", "extend_deadline", f"{unit} session active, first extension")


def _final_land(request: Object) -> Object:
    if _flag(request, "push"):
        return _ask("final_land", "the land pushes to a remote")
    blockers = []
    if not _flag(request, "fast_forward"):
        blockers.append("not a fast-forward")
    if not _flag(request, "checks_green"):
        blockers.append("checks are not green")
    if _count(request, "critical_open"):
        blockers.append("Critical findings are open")
    if blockers:
        return _ask("final_land", ", ".join(blockers))
    return _auto("final_land", "land_local", "local fast-forward, nothing pushed, checks green")


def _provider_fallback(request: Object) -> Object:
    family = text(request.get("from_family"), "gate-policy from_family")
    choice = request.get("choice")
    if choice is None:
        return _ask("provider_fallback", "no earlier owner choice to reuse")
    chosen = obj(choice, "gate-policy choice")
    target, to_family = text(chosen.get("to_target")), text(chosen.get("to_family"))
    if to_family != family:
        return _ask("provider_fallback", f"{to_family} is a different account family from {family}")
    return _auto(
        "provider_fallback",
        "use_fallback",
        f"reusing the owner's earlier choice {target} within {family}",
        target=target,
    )


KINDS = (
    "replan_owns_only",
    "owns_extension",
    "test_review_cap",
    "narrow_repair",
    "deadline_extension",
    "final_land",
    "provider_fallback",
)


def decide(request: Object, dag: Object, history: list[Json]) -> Object:
    kind = text(request.get("kind"), "gate-policy kind")
    mode = request.get("gates", "auto")
    if mode not in GATE_MODES:
        raise ExecutionError(
            f"gate-policy gates must be one of {', '.join(GATE_MODES)}, got {mode!r}"
        )
    approval = str(request.get("approval_kind") or kind)
    if kind in SEPARATE_CONFIRMATION_APPROVALS or approval in SEPARATE_CONFIRMATION_APPROVALS:
        return _ask("protected_confirmation", f"{approval} needs its own explicit confirmation")
    if mode == "ask-all":
        return _ask("gates_ask_all", "the run was started with gates: ask-all")
    if kind not in KINDS:
        return _ask("not_auto_eligible", f"{kind} is a decision the owner keeps")
    if kind == "replan_owns_only":
        return _replan_owns_only(request)
    if kind == "owns_extension":
        return _owns_extension(request, dag)
    if kind == "test_review_cap":
        return _test_review_cap(request, history)
    if kind == "narrow_repair":
        return _narrow_repair(request, dag, history)
    if kind == "deadline_extension":
        return _deadline_extension(request, dag, history)
    if kind == "final_land":
        return _final_land(request)
    return _provider_fallback(request)


def classify_paths(paths: list[str]) -> Object:
    """Split paths into those a worker may commit outside owns and the rest."""
    stageable = [p for p in paths if path_class(p) == "test"]
    return {
        "test_paths": cast(list[Json], stageable),
        "other": cast(list[Json], [p for p in paths if p not in stageable]),
    }


def dependents_of(dag: Object, unit: str) -> list[str]:
    """Every unit that depends on `unit`, directly or not."""
    deps = {
        str(u.get("id")): [
            d for d in cast(list[Json], u.get("depends_on") or []) if isinstance(d, str)
        ]
        for u in (obj(v) for v in cast(list[Json], dag.get("units", [])))
    }
    found: set[str] = set()
    frontier = {unit}
    while frontier:
        frontier = {
            uid for uid, needs in deps.items() if uid not in found and frontier & set(needs)
        }
        found |= frontier
    return sorted(found)


def withheld_by_gates(state: Object) -> set[str]:
    """Units that dispatch must skip because an open gate is about them or something they need."""
    held: set[str] = set()
    for value in cast(list[Json], state.get("pending_gates") or []):
        gate = obj(value, "pending gate")
        if isinstance(gate.get("unit"), str):
            held.add(str(gate["unit"]))
        held.update(strings(gate.get("blocks", []), "pending gate blocks"))
    return held


def _open_gate(state: Object, dag: Object, request: Object) -> Object:
    kind = text(request.get("gate_kind"), "gate-policy gate_kind")
    raw_unit = request.get("unit")
    unit = text(raw_unit, "gate-policy unit") if raw_unit is not None else None
    if unit is not None and _unit_from(dag, unit) is None:
        raise ExecutionError(f"gate-policy unit is not in the DAG: {unit}")
    extra = strings(request.get("blocks", []), "gate-policy blocks")
    blocks = sorted(set(extra) | set(dependents_of(dag, unit) if unit else []))
    gates = list(cast(list[Json], state.get("pending_gates") or []))
    for value in gates:
        if isinstance(value, dict) and value.get("unit") == unit and value.get("kind") == kind:
            return {"gate": value, "deduplicated": True}
    gate: Object = {
        "id": f"GATE-{len(gates) + 1:04d}",
        "unit": unit,
        "kind": kind,
        "created_at": time.time(),
        "blocks": cast(list[Json], blocks),
    }
    state["pending_gates"] = [*gates, gate]
    return {"gate": gate, "deduplicated": False}


def _close_gate(state: Object, request: Object) -> Object:
    gate_id = text(request.get("id"), "gate-policy id")
    gates = list(cast(list[Json], state.get("pending_gates") or []))
    kept = [g for g in gates if not (isinstance(g, dict) and g.get("id") == gate_id)]
    if len(kept) == len(gates):
        raise ExecutionError(f"no pending gate {gate_id}")
    state["pending_gates"] = kept
    return {"closed": gate_id, "pending": len(kept)}


def _record_auto(state: Object, dag: Object, request: Object, decision: Object) -> Object:
    history = list(cast(list[Json], state.get("auto_decisions") or []))
    entry: Object = {
        "id": f"AUTO-{len(history) + 1:04d}",
        "kind": str(request["kind"]),
        "unit": request.get("unit") if isinstance(request.get("unit"), str) else None,
        "rule": decision["rule"],
        "action": decision["action"],
        "reason": redact_text(str(decision["reason"])),
        "recorded_at": time.time(),
    }
    state["auto_decisions"] = [*history, entry]
    if decision["action"] == "extend_owns":
        amendment, _ = record_amendment(
            state,
            dag,
            {
                "reason": "ownership_incomplete",
                "revision": str(request.get("revision") or entry["id"]),
                "source": "gate-policy",
                "affected_unit": str(request["unit"]),
                "approval": f"auto:{decision['rule']}",
                "resulting_work": f"owns extended with {', '.join(strings(request['paths']))}",
                "paths": request["paths"],
            },
        )
        entry["amendment"] = str(amendment["id"])
    return entry


def gate_policy_command(store: Store, request: Object) -> Object:
    op = request.get("op", "decide")
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        if op == "classify":
            return classify_paths(_paths(request, "paths"))
        if op == "open":
            output = _open_gate(state, dag, request)
        elif op == "close":
            output = _close_gate(state, request)
        elif op == "decide":
            history = list(cast(list[Json], state.get("auto_decisions") or []))
            output = decide(request, dag, history)
            if output["decision"] == "auto" and _flag(request, "record", default=True):
                output["recorded"] = _record_auto(state, dag, request, output)
        else:
            raise ExecutionError(
                f"gate-policy op must be decide, open, close or classify, got {op!r}"
            )
        store.save_locked(state)
        return output
