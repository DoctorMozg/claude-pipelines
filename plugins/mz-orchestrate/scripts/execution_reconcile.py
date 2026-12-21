from __future__ import annotations

import ast
import copy
import glob as glob_mod
import json
import re
import subprocess
import tempfile
import time
from contextlib import suppress
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, cast

from execution_amendments import (
    AMENDMENT_REASONS,
    ensure_reconcile_state,
    record_amendment,
    record_invalidated_effort,
    record_refresh_telemetry,
    record_stale_detection,
)
from execution_redact import redact_text
from execution_retry import protected_retry
from execution_state import (
    PHASES,
    PROCEDURE,
    ExecutionError,
    Json,
    Object,
    Store,
    ancestor,
    dependency_identity,
    digest,
    file_hash,
    file_identity,
    git,
    obj,
    phase_binding,
    read_design_assertions,
    strings,
    text,
    unit_digest,
    validate_unit_assumptions,
    write_design_assertions,
)

FRESHNESS_STATES = ("current", "needs_check", "needs_refresh", "blocked")
RECONCILE_STAGES = ("ready", "dispatch", "pre_integration", "checkpoint", "propagate")

PROTECTED_SECTION_RE = re.compile(
    r"^(goal|acceptance|acceptance criteria|requirements|tests"
    r"|test strategy|verification|invariants|out of scope)\b",
    re.IGNORECASE,
)
WEAKENING_MARKERS_RE = re.compile(
    r"(\bpytest\.mark\.skip\b|\bpytest\.mark\.xfail\b|@unittest\.skip\b|\bxfail\b|\bTODO:\s*skip\b)",
    re.IGNORECASE,
)
SPEC_WRITE_DIRECTIVE_RE = re.compile(
    r"\b(?:register|regenerate|generate|append to|add entry to)\b"
    r"[^\n`]*`([A-Za-z0-9_./-]+\.[A-Za-z0-9_.-]+)`",
    re.IGNORECASE,
)
KNOWN_FILE_EXTENSIONS = frozenset(
    {
        "py",
        "pyi",
        "json",
        "yaml",
        "yml",
        "toml",
        "md",
        "txt",
        "rst",
        "ts",
        "tsx",
        "js",
        "jsx",
        "mjs",
        "cjs",
        "rs",
        "go",
        "sh",
        "bash",
        "zsh",
        "sql",
        "proto",
        "graphql",
        "gql",
        "html",
        "css",
        "scss",
        "xml",
        "svg",
        "ini",
        "cfg",
        "conf",
        "lock",
        "env",
        "csv",
        "c",
        "cc",
        "cpp",
        "h",
        "hpp",
        "java",
        "kt",
        "swift",
        "rb",
        "php",
    }
)


def _norm_ws(value: str) -> str:
    return " ".join(value.split())


def _glob_prefix(pattern: str) -> str:
    return re.sub(r"[*?\[{].*$", "", pattern)


def _expand_braces(pattern: str) -> list[str]:
    match = re.search(r"\{([^{}]+)\}", pattern)
    if match is None:
        return [pattern]
    prefix = pattern[: match.start()]
    suffix = pattern[match.end() :]
    out: list[str] = []
    for choice in match.group(1).split(","):
        out.extend(_expand_braces(f"{prefix}{choice}{suffix}"))
    return out


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    parts: list[str] = ["^"]
    idx = 0
    n = len(pattern)
    while idx < n:
        if pattern.startswith("**/", idx):
            parts.append("(?:.*/)?")
            idx += 3
            continue
        if pattern.startswith("/**", idx) and idx + 3 == n:
            parts.append("(?:/.*)?")
            idx += 3
            continue
        if pattern.startswith("**", idx):
            parts.append(".*")
            idx += 2
            continue
        ch = pattern[idx]
        if ch == "*":
            parts.append(".*")
            idx += 1
        elif ch == "?":
            parts.append(".")
            idx += 1
        elif ch == "[":
            end = pattern.find("]", idx + 1)
            if end == -1:
                parts.append(re.escape(ch))
                idx += 1
            else:
                cls_body = pattern[idx + 1 : end]
                if cls_body.startswith("!"):
                    cls_body = "^" + cls_body[1:]
                parts.append(f"[{cls_body}]")
                idx = end + 1
        else:
            parts.append(re.escape(ch))
            idx += 1
    parts.append("$")
    return re.compile("".join(parts))


def _glob_matches_path(path: str, pattern: str) -> bool:
    if path == pattern:
        return True
    if pattern.endswith("/") and _glob_prefix(pattern) == pattern and path.startswith(pattern):
        return True
    return any(
        _glob_to_regex(expanded).match(path) is not None for expanded in _expand_braces(pattern)
    )


def paths_overlap(a: str, b: str) -> bool:
    if _glob_matches_path(a, b) or _glob_matches_path(b, a):
        return True
    pa, pb = _glob_prefix(a), _glob_prefix(b)
    if pa == a and pb == b:
        return (
            a == b or (a.endswith("/") and b.startswith(a)) or (b.endswith("/") and a.startswith(b))
        )
    if pa == a:
        return _glob_matches_path(a, b) or (
            b.endswith(("/*", "/**")) and a.startswith(pb.rstrip("/"))
        )
    if pb == b:
        return _glob_matches_path(b, a) or (
            a.endswith(("/*", "/**")) and b.startswith(pa.rstrip("/"))
        )
    return pa.startswith(pb) or pb.startswith(pa) or fnmatchcase(a, b) or fnmatchcase(b, a)


def path_covered_by_owns(path: str, owns: list[str]) -> bool:
    return any(_glob_matches_path(path, pattern) for pattern in owns)


def _looks_like_repo_file_path(candidate: str) -> bool:
    if (
        not candidate
        or candidate.startswith("/")
        or "(" in candidate
        or ")" in candidate
        or ".." in Path(candidate).parts
    ):
        return False
    base = candidate.rsplit("/", 1)[-1]
    if "." not in base:
        return False
    ext = base.rsplit(".", 1)[-1].lower()
    return ext in KNOWN_FILE_EXTENSIONS


def _unit_satisfied(unit: Object) -> bool:
    st = str(unit.get("status") or "pending")
    return st == "merged" or (st == "done" and unit.get("kind") != "change")


def _closure_map(units: dict[str, Object]) -> dict[str, set[str]]:
    direct = {uid: set(strings(u.get("depends_on", []))) for uid, u in units.items()}
    result: dict[str, set[str]] = {}
    for uid in units:
        seen: set[str] = set()
        front = list(direct.get(uid, set()))
        while front:
            cur = front.pop()
            if cur in seen:
                continue
            seen.add(cur)
            front.extend(direct.get(cur, set()) - seen)
        result[uid] = seen
    return result


def _shipment_ancestors(dag: Object) -> tuple[dict[str, Object], dict[str, set[str]]]:
    raw_ships = dag.get("shipments")
    ships: dict[str, Object] = {}
    if isinstance(raw_ships, list):
        for s in raw_ships:
            if isinstance(s, dict) and isinstance(s.get("id"), str):
                ships[str(s["id"])] = obj(s)
    anc: dict[str, set[str]] = {}
    for sid, s in ships.items():
        seen: set[str] = set()
        cur = s.get("parent")
        while isinstance(cur, str) and cur in ships and cur not in seen:
            seen.add(cur)
            cur = ships[cur].get("parent")
        anc[sid] = seen
    return ships, anc


def _related_shipments(anc: dict[str, set[str]], a: str, b: str) -> bool:
    return a == b or b in anc.get(a, set()) or a in anc.get(b, set())


def has_adaptive_features(dag: Object, state: Object) -> bool:
    if isinstance(state.get("reconcile"), dict) or isinstance(state.get("amendments"), list):
        return True
    raw_units = dag.get("units")
    if isinstance(raw_units, list):
        for u in raw_units:
            if not isinstance(u, dict):
                continue
            if (
                u.get("assumptions")
                or u.get("planning_tier") not in (None, "finalized")
                or u.get("generated_paths")
                or u.get("registry_paths")
            ):
                return True
    return False


def ensure_spec_baseline(state: Object, unit: Object) -> Object:
    rec = ensure_reconcile_state(state)
    history_map = obj(rec.setdefault("spec_history", {}), "reconcile.spec_history")
    uid = text(unit.get("id"), "unit.id")
    existing = history_map.get(uid)
    if isinstance(existing, dict):
        existing.setdefault("invalidated_head_commits", [])
        return obj(existing)
    current_dig = unit_digest(unit)
    entry: Object = {
        "unit": uid,
        "original_spec": str(unit.get("spec") or ""),
        "original_spec_digest": current_dig,
        "original_verify": unit.get("verify"),
        "original_owns": copy.deepcopy(unit.get("owns", [])),
        "original_risk": unit.get("risk"),
        "original_invariants": copy.deepcopy(unit.get("invariants")),
        "original_assumptions": copy.deepcopy(unit.get("assumptions")),
        "current_spec_digest": current_dig,
        "invalidated_head_commits": [],
        "revisions": [],
    }
    history_map[uid] = entry
    return entry


def _shipment_branch_name(dag: Object, shipment_id: str) -> str | None:
    if not shipment_id:
        return None
    raw_ships = dag.get("shipments")
    if isinstance(raw_ships, list):
        for item in raw_ships:
            if isinstance(item, dict) and item.get("id") == shipment_id:
                br = item.get("branch")
                if isinstance(br, str) and br:
                    return br
                task_name = dag.get("task")
                if isinstance(task_name, str) and task_name:
                    return f"orchestrate/{task_name}/{shipment_id}"
    return None


def _find_branch_worktree(repo_dir: Path, branch: str | None) -> Path | None:
    if not branch or not repo_dir.is_dir():
        return None
    try:
        out = git(repo_dir, "worktree", "list", "--porcelain")
    except ExecutionError:
        return None
    cur_wt: str | None = None
    target_ref = f"branch refs/heads/{branch}"
    for raw_line in out.splitlines():
        line = raw_line.strip()
        if not line:
            cur_wt = None
            continue
        if line.startswith("worktree "):
            cur_wt = line.removeprefix("worktree ").strip()
        elif line == target_ref and cur_wt:
            cand = Path(cur_wt)
            if cand.is_dir():
                return cand.resolve()
    return None


def _resolve_integration_worktree(
    dag: Object,
    state: Object,
    unit: Object,
    explicit_worktree: Path | None = None,
) -> Path | None:
    if explicit_worktree is not None:
        resolved = explicit_worktree.resolve()
        return resolved if resolved.is_dir() else None
    merges = obj(state.get("merges", {}))
    own_ship = str(unit.get("shipment") or "")
    for m_val in merges.values():
        if isinstance(m_val, dict) and m_val.get("shipment") == own_ship:
            wt = m_val.get("integration_worktree")
            if isinstance(wt, str) and Path(wt).is_dir():
                return Path(wt).resolve()
    repo_raw = unit.get("repo")
    repo_dir = (
        Path(repo_raw).resolve() if isinstance(repo_raw, str) and Path(repo_raw).is_dir() else None
    )
    if repo_dir is not None and own_ship:
        own_wt = _find_branch_worktree(repo_dir, _shipment_branch_name(dag, own_ship))
        if own_wt is not None:
            return own_wt
    ships, _ = _shipment_ancestors(dag)
    cur_parent = ships.get(own_ship, {}).get("parent")
    visited_ships: set[str] = set()
    while isinstance(cur_parent, str) and cur_parent in ships and cur_parent not in visited_ships:
        visited_ships.add(cur_parent)
        for m_val in merges.values():
            if isinstance(m_val, dict) and m_val.get("shipment") == cur_parent:
                wt = m_val.get("integration_worktree")
                if isinstance(wt, str) and Path(wt).is_dir():
                    return Path(wt).resolve()
        if repo_dir is not None:
            parent_wt = _find_branch_worktree(repo_dir, _shipment_branch_name(dag, cur_parent))
            if parent_wt is not None:
                return parent_wt
        cur_parent = ships[cur_parent].get("parent")
    for dep_id in strings(unit.get("depends_on", [])):
        m_dep = merges.get(dep_id)
        if isinstance(m_dep, dict):
            wt = m_dep.get("integration_worktree")
            if isinstance(wt, str) and Path(wt).is_dir():
                return Path(wt).resolve()
    return repo_dir


def _resolve_evidence_files(worktree: Path, rel_paths: list[str]) -> tuple[list[Path], list[str]]:
    found: list[Path] = []
    missing: list[str] = []
    root = worktree.resolve()
    for rel in rel_paths:
        has_wild = any(ch in rel for ch in "*?[")
        if has_wild:
            matches = sorted(Path(p) for p in glob_mod.glob(str(root / rel), recursive=True))
            valid_matches = []
            for m in matches:
                try:
                    rm = m.resolve()
                except OSError:
                    continue
                if rm.is_relative_to(root) and rm.is_file():
                    valid_matches.append(rm)
            if valid_matches:
                found.extend(valid_matches)
            else:
                missing.append(rel)
        else:
            candidate = root / rel
            try:
                rc = candidate.resolve()
            except OSError:
                missing.append(rel)
                continue
            if not rc.is_relative_to(root) or not rc.is_file():
                missing.append(rel)
            else:
                found.append(rc)
    unique_found = list(dict.fromkeys(found))
    return unique_found, missing


def _extract_python_symbols(source: str) -> dict[str, dict[str, Any]]:
    """Extract deterministic AST signatures, assignments, and raised errors from Python source."""
    symbols: dict[str, dict[str, Any]] = {}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return symbols

    def format_func(node: ast.FunctionDef | ast.AsyncFunctionDef, prefix: str = "") -> None:
        args_src = ast.unparse(node.args)
        ret_src = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
        kw = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        sig = f"{kw} {node.name}({args_src}){ret_src}"
        raises: list[str] = []
        for sub in ast.walk(node):
            if isinstance(sub, ast.Raise) and sub.exc is not None:
                if isinstance(sub.exc, ast.Call) and isinstance(sub.exc.func, ast.Name):
                    raises.append(sub.exc.func.id)
                elif isinstance(sub.exc, ast.Name):
                    raises.append(sub.exc.id)
        full_name = f"{prefix}{node.name}" if prefix else node.name
        info = {
            "kind": "function",
            "name": full_name,
            "short_name": node.name,
            "signature": sig,
            "args_signature": f"({args_src}){ret_src}",
            "raises": sorted(set(raises)),
            "body_unparsed": ast.unparse(node),
        }
        symbols[full_name] = info
        if prefix:
            symbols.setdefault(node.name, info)

    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            format_func(node)
        elif isinstance(node, ast.ClassDef):
            bases = f"({', '.join(ast.unparse(b) for b in node.bases)})" if node.bases else ""
            init_sig = ""
            class_Assigns: list[str] = []
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    format_func(item, prefix=f"{node.name}.")
                    if item.name == "__init__":
                        init_args = copy.copy(item.args)
                        if init_args.posonlyargs:
                            init_args.posonlyargs = init_args.posonlyargs[1:]
                        elif init_args.args:
                            init_args.args = init_args.args[1:]
                        total_pos = len(init_args.posonlyargs) + len(init_args.args)
                        if len(init_args.defaults) > total_pos:
                            init_args.defaults = (
                                init_args.defaults[-total_pos:] if total_pos else []
                            )
                        init_sig = f"class {node.name}({ast.unparse(init_args)})"
                elif isinstance(item, ast.Assign):
                    class_Assigns.append(ast.unparse(item))
            symbols[node.name] = {
                "kind": "class",
                "name": node.name,
                "short_name": node.name,
                "signature": f"class {node.name}{bases}",
                "init_signature": init_sig,
                "assigns": class_Assigns,
                "body_unparsed": ast.unparse(node),
            }
        elif isinstance(node, ast.Assign):
            unp = ast.unparse(node)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    symbols[target.id] = {
                        "kind": "assign",
                        "name": target.id,
                        "short_name": target.id,
                        "signature": unp,
                        "body_unparsed": unp,
                    }
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            unp = ast.unparse(node)
            symbols[node.target.id] = {
                "kind": "assign",
                "name": node.target.id,
                "short_name": node.target.id,
                "signature": unp,
                "body_unparsed": unp,
            }
    return symbols


_CONFIG_PAIR_RE = re.compile(r"^\s*[\"']?([\w.\-]+)[\"']?\s*[:=]\s*(\S.*?)\s*,?\s*$")


def _config_value(raw: str) -> str:
    return re.sub(r"\s+#.*$", "", raw).strip().strip("\"'")


def _evaluate_config_assumption(base: Object, joined: str) -> Object:
    """Compare a declared `key: value` against YAML/TOML/JSON-ish text, else ask once."""
    declared = _CONFIG_PAIR_RE.match(text(base.get("expected")).strip())
    observed: str | None = None
    if declared:
        key = declared.group(1).rsplit(".", 1)[-1]
        for line in joined.splitlines():
            found = _CONFIG_PAIR_RE.match(line)
            if found and found.group(1) == key:
                observed = _config_value(found.group(2))
                break
        if observed is not None and observed == _config_value(declared.group(2)):
            return base | {
                "matched": True,
                "freshness": "current",
                "reason": "",
                "mismatch_code": "",
                "observed": text(base.get("expected")),
                "requires_semantic_review": False,
            }
    if declared and observed is not None:
        code, shown = "config_value_changed", f"{declared.group(1)}: {observed}"
    else:
        # A resolution keyed on the evidence digest settles this without asking again.
        code, shown = "config_manual_confirm", "no comparable key/value in the config evidence"
    return base | {
        "matched": False,
        "freshness": "needs_check",
        "reason": "manual_confirm"
        if code == "config_manual_confirm"
        else "upstream_contract_changed",
        "mismatch_code": code,
        "observed": shown[:400],
        "requires_semantic_review": True,
    }


def _evaluate_single_assumption(
    unit: Object,
    assumption: Object,
    worktree: Path,
) -> Object:
    aid = text(assumption.get("id"))
    dep = text(assumption.get("dependency"))
    subject = text(assumption.get("subject"))
    expected = text(assumption.get("expected"))
    kind = str(assumption.get("kind") or "contract")
    ev_paths = strings(assumption.get("evidence_paths", []))

    files, missing = _resolve_evidence_files(worktree, ev_paths)
    if not files:
        is_reg = kind == "registry" or any(
            "registry" in p.lower()
            or p.endswith(("__init__.py", "marketplace.json", "plugin.json"))
            for p in ev_paths
        )
        sev_fresh = "blocked" if (kind in {"storage", "registry"} or is_reg) else "needs_refresh"
        return {
            "assumption_id": aid,
            "dependency": dep,
            "subject": subject,
            "expected": expected,
            "kind": kind,
            "matched": False,
            "freshness": sev_fresh,
            "reason": "ownership_incomplete" if is_reg else "upstream_contract_changed",
            "mismatch_code": "missing_registry" if is_reg else "missing_evidence",
            "observed": f"missing evidence path(s): {', '.join(missing or ev_paths)}",
            "requires_semantic_review": False,
            "evidence_paths": cast(list[Json], ev_paths),
        }

    combined_texts: list[str] = []
    py_symbols: dict[str, dict[str, Any]] = {}
    evidence_hashes: list[Json] = []
    for fpath in files:
        rel_str = str(fpath.relative_to(worktree.resolve()))
        raw_text = fpath.read_text(encoding="utf-8", errors="replace")
        combined_texts.append(raw_text)
        evidence_hashes.append({"path": rel_str, "sha256": file_hash(fpath)})
        if fpath.suffix == ".py":
            py_symbols.update(_extract_python_symbols(raw_text))

    joined = "\n".join(combined_texts)
    norm_joined = _norm_ws(joined)
    norm_expected = _norm_ws(expected)

    # 1. Exact/normalized substring match with subject present
    if subject in joined and norm_expected in norm_joined:
        return {
            "assumption_id": aid,
            "dependency": dep,
            "subject": subject,
            "expected": expected,
            "kind": kind,
            "matched": True,
            "freshness": "current",
            "reason": "",
            "mismatch_code": "",
            "observed": expected,
            "requires_semantic_review": False,
            "evidence": evidence_hashes,
            "evidence_paths": cast(list[Json], ev_paths),
        }

    if kind == "config":
        return _evaluate_config_assumption(
            {
                "assumption_id": aid,
                "dependency": dep,
                "subject": subject,
                "expected": expected,
                "kind": kind,
                "evidence": evidence_hashes,
                "evidence_paths": cast(list[Json], ev_paths),
            },
            joined,
        )

    # 2. AST symbol inspection for Python evidence
    sym = py_symbols.get(subject)
    if sym is not None:
        candidates_to_match = [
            _norm_ws(str(sym.get("signature") or "")),
            _norm_ws(str(sym.get("init_signature") or "")),
            _norm_ws(str(sym.get("body_unparsed") or "")),
        ]
        # Quote normalization (' vs ")
        norm_exp_quotes = norm_expected.replace("'", '"')
        if any(
            norm_expected in cand or norm_exp_quotes in cand.replace("'", '"')
            for cand in candidates_to_match
            if cand
        ):
            return {
                "assumption_id": aid,
                "dependency": dep,
                "subject": subject,
                "expected": expected,
                "kind": kind,
                "matched": True,
                "freshness": "current",
                "reason": "",
                "mismatch_code": "",
                "observed": str(sym.get("signature") or expected),
                "requires_semantic_review": False,
                "evidence": evidence_hashes,
                "evidence_paths": cast(list[Json], ev_paths),
            }

        if sym.get("kind") == "class" and sym.get("init_signature") and "(" in expected:
            observed_sig = str(sym["init_signature"])
        else:
            observed_sig = str(sym.get("signature") or sym.get("body_unparsed") or "")
        if kind == "storage":
            return {
                "assumption_id": aid,
                "dependency": dep,
                "subject": subject,
                "expected": expected,
                "kind": kind,
                "matched": False,
                "freshness": "blocked",
                "reason": "new_product_requirement",
                "mismatch_code": "storage_decision_escalation",
                "observed": observed_sig[:400],
                "requires_semantic_review": False,
                "evidence": evidence_hashes,
                "evidence_paths": cast(list[Json], ev_paths),
            }
        if kind == "error_semantics":
            raises_list = sym.get("raises", [])
            observed_err = f"{observed_sig}; raises={raises_list}"
            spec_text = str(unit.get("spec") or "")
            # If unit acceptance/invariants pin old error semantics, block instead of weakening
            has_inv = bool(unit.get("invariants"))
            if has_inv or (
                "## Acceptance" in spec_text
                and any(
                    tok in spec_text
                    for tok in expected.split()
                    if "Error" in tok or "Exception" in tok
                )
            ):
                return {
                    "assumption_id": aid,
                    "dependency": dep,
                    "subject": subject,
                    "expected": expected,
                    "kind": kind,
                    "matched": False,
                    "freshness": "blocked",
                    "reason": "acceptance_gap",
                    "mismatch_code": "error_semantics_conflict",
                    "observed": observed_err[:400],
                    "requires_semantic_review": True,
                    "evidence": evidence_hashes,
                    "evidence_paths": cast(list[Json], ev_paths),
                }
            return {
                "assumption_id": aid,
                "dependency": dep,
                "subject": subject,
                "expected": expected,
                "kind": kind,
                "matched": False,
                "freshness": "needs_check",
                "reason": "upstream_contract_changed",
                "mismatch_code": "error_semantics_changed",
                "observed": observed_err[:400],
                "requires_semantic_review": True,
                "evidence": evidence_hashes,
                "evidence_paths": cast(list[Json], ev_paths),
            }

        is_decl_expectation = (
            expected.lstrip().startswith(("def ", "async def ", "class ")) or "=" in expected
        )
        if not is_decl_expectation:
            return {
                "assumption_id": aid,
                "dependency": dep,
                "subject": subject,
                "expected": expected,
                "kind": kind,
                "matched": False,
                "freshness": "needs_check",
                "reason": "upstream_contract_changed",
                "mismatch_code": "behavioral_assumption_needs_check",
                "observed": str(sym.get("body_unparsed") or observed_sig)[:500],
                "requires_semantic_review": True,
                "evidence": evidence_hashes,
                "evidence_paths": cast(list[Json], ev_paths),
            }

        return {
            "assumption_id": aid,
            "dependency": dep,
            "subject": subject,
            "expected": expected,
            "kind": kind,
            "matched": False,
            "freshness": "needs_refresh",
            "reason": "upstream_contract_changed",
            "mismatch_code": "signature_changed",
            "observed": observed_sig[:400],
            "requires_semantic_review": False,
            "evidence": evidence_hashes,
            "evidence_paths": cast(list[Json], ev_paths),
        }

    # 3. Subject missing from evidence files
    if kind == "storage":
        return {
            "assumption_id": aid,
            "dependency": dep,
            "subject": subject,
            "expected": expected,
            "kind": kind,
            "matched": False,
            "freshness": "blocked",
            "reason": "new_product_requirement",
            "mismatch_code": "storage_decision_escalation",
            "observed": f"subject {subject!r} absent in {', '.join(ev_paths)}",
            "requires_semantic_review": False,
            "evidence": evidence_hashes,
            "evidence_paths": cast(list[Json], ev_paths),
        }

    replacement_symbol = ""
    replacement_sig = ""
    if py_symbols:
        expected_args = ""
        if "(" in expected:
            expected_args = _norm_ws(expected[expected.index("(") :])
        unique_funcs = list(
            {
                str(info["name"]): info
                for info in py_symbols.values()
                if info.get("kind") == "function"
            }.values()
        )
        matching_sigs: list[dict[str, Any]] = []
        if expected_args:
            if "." in subject:
                cls_prefix = subject.split(".", 1)[0] + "."
                same_cls = [
                    info
                    for info in unique_funcs
                    if str(info.get("name", "")).startswith(cls_prefix)
                    and _norm_ws(str(info.get("args_signature") or "")) == expected_args
                ]
                matching_sigs = (
                    same_cls
                    if len(same_cls) == 1
                    else [
                        info
                        for info in unique_funcs
                        if _norm_ws(str(info.get("args_signature") or "")) == expected_args
                    ]
                )
            else:
                matching_sigs = [
                    info
                    for info in unique_funcs
                    if _norm_ws(str(info.get("args_signature") or "")) == expected_args
                ]
        if len(matching_sigs) == 1:
            replacement_symbol = (
                str(matching_sigs[0]["name"])
                if "." in subject
                else str(matching_sigs[0]["short_name"])
            )
            replacement_sig = str(matching_sigs[0]["signature"])
        available = ", ".join(str(v.get("signature") or k) for k, v in list(py_symbols.items())[:8])
        observed_desc = f"subject {subject!r} not found; available: {available}"
    else:
        observed_desc = f"subject {subject!r} not found in {', '.join(ev_paths)}"

    result: Object = {
        "assumption_id": aid,
        "dependency": dep,
        "subject": subject,
        "expected": expected,
        "kind": kind,
        "matched": False,
        "freshness": "needs_refresh",
        "reason": "upstream_contract_changed",
        "mismatch_code": "symbol_missing_or_renamed",
        "observed": observed_desc[:500],
        "requires_semantic_review": False,
        "evidence": evidence_hashes,
        "evidence_paths": cast(list[Json], ev_paths),
    }
    if replacement_symbol:
        result["replacement_symbol"] = replacement_symbol
        result["replacement_signature"] = replacement_sig
    return result


def _combine_freshness(statuses: list[str]) -> str:
    if "blocked" in statuses:
        return "blocked"
    if "needs_refresh" in statuses:
        return "needs_refresh"
    if "needs_check" in statuses:
        return "needs_check"
    return "current"


def _dependency_snapshot_for_cache(units: dict[str, Object], unit: Object) -> Object:
    snap: Object = {}
    for dep_name in strings(unit.get("depends_on", [])):
        dep_unit = units.get(dep_name)
        if dep_unit is None:
            continue
        entry: Object = {
            "spec_digest": unit_digest(dep_unit),
            "status": dep_unit.get("status") or "pending",
        }
        if isinstance(dep_unit.get("head_commit"), str):
            entry["head_commit"] = dep_unit["head_commit"]
        if dep_unit.get("kind") == "context" and isinstance(dep_unit.get("result"), str):
            res_path = Path(str(dep_unit["result"]))
            if res_path.is_file():
                entry["result_sha256"] = file_hash(res_path)
        snap[dep_name] = entry
    return snap


def _is_explicit_owner_approval(approval: Json) -> bool:
    if isinstance(approval, str):
        norm = approval.strip().lower()
        if not norm or norm.startswith("pending"):
            return False
        return norm not in {
            "auto",
            "auto_refresh",
            "automatic",
            "none",
            "null",
            "false",
            "no",
            "rejected",
            "denied",
            "unapproved",
            "blocked",
        }
    if isinstance(approval, dict) and approval:
        if approval.get("approved") is False:
            return False
        if approval.get("approved") is True:
            return True
        inner = approval.get("status") or approval.get("by") or approval.get("decision_ref")
        return _is_explicit_owner_approval(inner)
    return False


def _assumption_worktrees_for_unit(
    dag: Object,
    state: Object,
    unit: Object,
    default_wt: Path,
    *,
    allow_cross_shipment_fallback: bool,
) -> dict[str, Path]:
    assumptions = validate_unit_assumptions(dag, unit)
    mapping: dict[str, Path] = {}
    merges = obj(state.get("merges", {}))
    for asm in assumptions:
        aid = text(asm.get("id"))
        dep_id = text(asm.get("dependency"))
        chosen = default_wt
        if allow_cross_shipment_fallback:
            m_dep = merges.get(dep_id)
            if isinstance(m_dep, dict):
                wt_raw = m_dep.get("integration_worktree")
                m_commit = str(m_dep.get("merge_commit") or "")
                if isinstance(wt_raw, str) and Path(wt_raw).is_dir():
                    dep_wt = Path(wt_raw).resolve()
                    if (
                        dep_wt != default_wt
                        and m_commit
                        and not ancestor(default_wt, m_commit, "HEAD")
                    ):
                        chosen = dep_wt
        mapping[aid] = chosen
    return mapping


def _unit_resolution_key(
    dag: Object,
    units_map: dict[str, Object],
    unit: Object,
    default_wt: Path | None,
    asm_wts: dict[str, Path],
    design_md: Path,
    design_info: Object,
) -> str:
    uid = text(unit.get("id"))
    assumptions = validate_unit_assumptions(dag, unit)
    rel_ev: list[Json] = []
    if default_wt is not None:
        for asm in assumptions:
            aid = text(asm.get("id"))
            target_wt = asm_wts.get(aid, default_wt).resolve()
            ev_paths = strings(asm.get("evidence_paths", []))
            files, missing = _resolve_evidence_files(target_wt, ev_paths)
            rel_ev.append(
                {
                    "id": aid,
                    "files": [
                        {"path": str(p.relative_to(target_wt)), "sha256": file_hash(p)}
                        for p in files
                    ],
                    "missing": cast(list[Json], sorted(missing)),
                }
            )
    design_sha = (
        file_hash(design_md)
        if design_info.get("exists") is True
        and design_info.get("structured") is True
        and design_md.is_file()
        else None
    )
    return digest(
        {
            "unit": uid,
            "spec_digest": unit_digest(unit),
            "deps": _dependency_snapshot_for_cache(units_map, unit),
            "evidence": rel_ev,
            "design_sha256": design_sha,
        }
    )


def _is_valid_commit(repo_wt: Path, rev: str) -> bool:
    if not rev or rev in {"working-tree", "uncommitted", "semantic-check"}:
        return False
    proc = subprocess.run(
        ["git", "-C", str(repo_wt), "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
        capture_output=True,
        check=False,
    )
    return proc.returncode == 0


def _evaluate_candidate_binding_mismatches(
    store: Store,
    state: Object,
    unit: Object,
    *,
    integration_worktree: Path,
    candidate_worktree: Path | None,
    prev_u_rec: Object | None,
    baseline: Object,
) -> tuple[list[Object], str, Path | None]:
    uid = text(unit.get("id"))
    cur_dig = unit_digest(unit)
    mismatches: list[Object] = []

    if candidate_worktree is not None and not candidate_worktree.is_dir():
        mismatches.append(
            {
                "assumption_id": "candidate_worktree_binding",
                "dependency": "",
                "subject": uid,
                "expected": "existing candidate worktree directory",
                "kind": "contract",
                "matched": False,
                "freshness": "blocked",
                "reason": "integration_regression",
                "mismatch_code": "missing_candidate_worktree",
                "observed": f"candidate worktree missing: {candidate_worktree}",
                "requires_semantic_review": False,
                "evidence_paths": [],
            }
        )
        return mismatches, "", None

    wt_str = (
        str(candidate_worktree.resolve())
        if candidate_worktree is not None and candidate_worktree.is_dir()
        else str(unit.get("worktree") or "")
    )
    cand_wt = Path(wt_str).resolve() if wt_str and Path(wt_str).is_dir() else None
    unit_head = str(unit.get("head_commit") or "")
    unit_base = str(unit.get("base_commit") or "")
    cand_head = ""
    if cand_wt is not None:
        try:
            cand_head = git(cand_wt, "rev-parse", "HEAD")
        except ExecutionError:
            cand_head = ""
        if unit_head and cand_head and cand_head != unit_head:
            mismatches.append(
                {
                    "assumption_id": "candidate_head_binding",
                    "dependency": "",
                    "subject": uid,
                    "expected": unit_head,
                    "kind": "contract",
                    "matched": False,
                    "freshness": "blocked",
                    "reason": "integration_regression",
                    "mismatch_code": "candidate_head_mismatch",
                    "observed": (
                        f"candidate worktree HEAD {cand_head} != unit head_commit {unit_head}"
                    ),
                    "requires_semantic_review": False,
                    "evidence_paths": [],
                }
            )
    if not cand_head:
        cand_head = unit_head

    git_target = cand_wt or integration_worktree
    if (
        unit_base
        and cand_head
        and _is_valid_commit(git_target, unit_base)
        and _is_valid_commit(git_target, cand_head)
        and not ancestor(git_target, unit_base, cand_head)
    ):
        mismatches.append(
            {
                "assumption_id": "candidate_base_binding",
                "dependency": "",
                "subject": uid,
                "expected": f"descendant of base_commit {unit_base}",
                "kind": "contract",
                "matched": False,
                "freshness": "blocked",
                "reason": "integration_regression",
                "mismatch_code": "candidate_base_mismatch",
                "observed": f"candidate commit {cand_head} does not descend from {unit_base}",
                "requires_semantic_review": False,
                "evidence_paths": [],
            }
        )

    invalidated_heads = set(strings(baseline.get("invalidated_head_commits", [])))
    needs_rebuild = bool(
        isinstance(prev_u_rec, dict) and prev_u_rec.get("needs_candidate_rebuild") is True
    )
    if (cand_head and cand_head in invalidated_heads) or (
        needs_rebuild and (not cand_head or cand_head in invalidated_heads)
    ):
        mismatches.append(
            {
                "assumption_id": "candidate_commit_binding",
                "dependency": "",
                "subject": uid,
                "expected": f"new candidate commit built against spec_digest {cur_dig}",
                "kind": "contract",
                "matched": False,
                "freshness": "needs_refresh",
                "reason": "upstream_contract_changed",
                "mismatch_code": "stale_candidate_commit",
                "observed": (
                    f"candidate commit {cand_head or '<none>'} was built before spec refresh"
                    " and not rebuilt"
                ),
                "requires_semantic_review": False,
                "evidence_paths": [],
            }
        )

    revs = baseline.get("revisions")
    if cand_head and isinstance(revs, list) and revs and _is_valid_commit(git_target, cand_head):
        for r_item in revs:
            if not isinstance(r_item, dict):
                continue
            rev_at_ref = str(r_item.get("revision") or "")
            if _is_valid_commit(git_target, rev_at_ref) and not ancestor(
                git_target, rev_at_ref, cand_head
            ):
                if not any(m.get("mismatch_code") == "stale_candidate_commit" for m in mismatches):
                    mismatches.append(
                        {
                            "assumption_id": "candidate_refresh_revision_binding",
                            "dependency": "",
                            "subject": uid,
                            "expected": (
                                f"candidate commit descending from refresh revision {rev_at_ref}"
                            ),
                            "kind": "contract",
                            "matched": False,
                            "freshness": "needs_refresh",
                            "reason": "upstream_contract_changed",
                            "mismatch_code": "stale_candidate_commit",
                            "observed": (
                                f"candidate commit {cand_head} predates"
                                f" refresh revision {rev_at_ref}"
                            ),
                            "requires_semantic_review": False,
                            "evidence_paths": [],
                        }
                    )
                break

    # Verify phase receipt unit_digest bindings in controller sidecar and worker-local sidecar
    phase_sources: list[dict[str, Any]] = []
    ctrl_phases = state.get("phases")
    if isinstance(ctrl_phases, dict):
        phase_sources.append(ctrl_phases)
    if cand_wt is not None:
        local_exec = cand_wt / ".mz/orchestrate/execution.json"
        if local_exec.is_file():
            try:
                local_data = json.loads(local_exec.read_text(encoding="utf-8"))
                if isinstance(local_data, dict) and isinstance(local_data.get("phases"), dict):
                    phase_sources.append(local_data["phases"])
            except (OSError, ValueError):
                pass
    for p_map in phase_sources:
        for p_key, p_val in p_map.items():
            if isinstance(p_key, str) and p_key.startswith(f"{uid}:") and isinstance(p_val, dict):
                p_bind = p_val.get("binding")
                if isinstance(p_bind, dict):
                    b_dig = p_bind.get("unit_digest")
                    if isinstance(b_dig, str) and b_dig and b_dig != cur_dig:
                        mismatches.append(
                            {
                                "assumption_id": "candidate_phase_spec_binding",
                                "dependency": "",
                                "subject": p_key,
                                "expected": cur_dig,
                                "kind": "contract",
                                "matched": False,
                                "freshness": "needs_refresh",
                                "reason": "upstream_contract_changed",
                                "mismatch_code": "stale_candidate_spec_digest",
                                "observed": f"phase {p_key} bound to old unit_digest {b_dig}",
                                "requires_semantic_review": False,
                                "evidence_paths": [],
                            }
                        )
                        break
    _ = store
    return mismatches, cand_head, cand_wt


def reconcile_unit(
    store: Store,
    dag: Object,
    state: Object,
    unit: Object,
    *,
    stage: str = "ready",
    worktree: Path | None = None,
    candidate_worktree: Path | None = None,
    apply_resolutions: bool = True,
) -> Object:
    if stage not in RECONCILE_STAGES:
        raise ExecutionError(f"unsupported reconcile stage: {stage}")
    uid = text(unit.get("id"))
    if protected_retry(state, unit):
        return {
            "unit": uid,
            "freshness": "current",
            "can_dispatch": True,
            "can_integrate": True,
            "cache_hit": False,
            "agent_calls": 0,
            "protected_retry": True,
            "mismatches": [],
        }

    rec = ensure_reconcile_state(state)
    baseline = ensure_spec_baseline(state, unit)
    prev_raw = obj(rec["units"]).get(uid)
    prev_u_rec = obj(prev_raw) if isinstance(prev_raw, dict) else None
    units_map = store.units(dag)
    assumptions = validate_unit_assumptions(dag, unit)
    resolved_wt = _resolve_integration_worktree(
        dag,
        state,
        unit,
        None if stage == "propagate" else worktree,
    )
    if resolved_wt is None and worktree is not None and worktree.is_dir():
        resolved_wt = worktree.resolve()

    task_units_dir = store.dag_path.resolve().parent / "units"
    design_md = task_units_dir / f"{uid}.design.md"
    design_info: Object = (
        read_design_assertions(design_md, store=store, unit=unit)
        if design_md.is_file()
        else {"exists": False, "structured": False, "stale": False, "assertions": []}
    )

    if resolved_wt is None:
        unit_rec: Object = {
            "unit": uid,
            "freshness": "current",
            "spec_digest": unit_digest(unit),
            "checked_stage": stage,
            "mismatches": [],
            "agent_calls": 0,
            "cache_hit": False,
        }
        if prev_u_rec is not None and prev_u_rec.get("needs_pre_merge_check") is True:
            unit_rec["needs_pre_merge_check"] = stage != "pre_integration"
        obj(rec["units"])[uid] = unit_rec
        return unit_rec | {"can_dispatch": True, "can_integrate": True}

    asm_wts = _assumption_worktrees_for_unit(
        dag,
        state,
        unit,
        resolved_wt,
        allow_cross_shipment_fallback=(stage == "propagate"),
    )
    if stage == "propagate" and worktree is not None and worktree.is_dir():
        src_wt = worktree.resolve()
        merges = obj(state.get("merges", {}))
        for asm in assumptions:
            aid = text(asm.get("id"))
            dep_id = text(asm.get("dependency"))
            m_dep = merges.get(dep_id)
            if (
                isinstance(m_dep, dict)
                and Path(str(m_dep.get("integration_worktree") or "")).resolve() == src_wt
            ):
                m_commit = str(m_dep.get("merge_commit") or "")
                if m_commit and not ancestor(resolved_wt, m_commit, "HEAD"):
                    asm_wts[aid] = src_wt

    # Filter assumptions to evaluate:
    # - In ready/propagate, evaluate assumptions whose dependency is already satisfied
    # - In dispatch/pre_integration/checkpoint, evaluate all against actual integration tree
    active_assumptions = [
        asm
        for asm in assumptions
        if stage in {"dispatch", "pre_integration", "checkpoint"}
        or _unit_satisfied(units_map.get(text(asm.get("dependency")), {}))
    ]

    evidence_id: list[Json] = []
    for asm in active_assumptions:
        aid = text(asm.get("id"))
        target_wt = asm_wts.get(aid, resolved_wt)
        r_files, r_missing = _resolve_evidence_files(
            target_wt, strings(asm.get("evidence_paths", []))
        )
        evidence_id.extend(file_identity(p) for p in r_files)
        if r_missing:
            evidence_id.append({"id": aid, "missing": cast(list[Json], r_missing)})
    if design_md.is_file() and design_info.get("structured") is True:
        evidence_id.append(file_identity(design_md))

    cache_key = digest(
        {
            "unit": uid,
            "spec_digest": unit_digest(unit),
            "deps": _dependency_snapshot_for_cache(units_map, unit),
            "active_assumption_ids": [asm["id"] for asm in active_assumptions],
            "evidence": evidence_id,
        }
    )

    cache_map = obj(rec.setdefault("cache", {}), "reconcile.cache")
    cached_val = cache_map.get(cache_key)
    cache_hit = False
    if isinstance(cached_val, dict) and stage != "pre_integration":
        cache_hit = True
        prev_hits = rec.get("cache_hits", 0)
        rec["cache_hits"] = (prev_hits if isinstance(prev_hits, int) else 0) + 1
        eval_results = cast(list[Object], copy.deepcopy(cached_val.get("results", [])))
    else:
        prev_misses = rec.get("cache_misses", 0)
        rec["cache_misses"] = (prev_misses if isinstance(prev_misses, int) else 0) + 1
        eval_results = [
            _evaluate_single_assumption(unit, asm, asm_wts.get(text(asm.get("id")), resolved_wt))
            for asm in active_assumptions
        ]
        cache_map[cache_key] = {"results": cast(list[Json], eval_results)}

    mismatches = [r for r in eval_results if r.get("matched") is not True]

    # Check unsatisfied upstream dependencies whose exported contract changed or became blocked
    if stage in {"ready", "propagate", "checkpoint"}:
        ack_raw = (
            prev_u_rec.get("acknowledged_upstream_digests") if prev_u_rec is not None else None
        )
        ack_digests = obj(ack_raw) if isinstance(ack_raw, dict) else {}
        for asm in assumptions:
            dep_id = text(asm.get("dependency"))
            dep_u = units_map.get(dep_id, {})
            if _unit_satisfied(dep_u):
                continue
            dep_rec_raw = obj(rec["units"]).get(dep_id)
            if not isinstance(dep_rec_raw, dict):
                continue
            dep_rec = obj(dep_rec_raw)
            dep_cur_dig = unit_digest(dep_u) if dep_u else ""
            if (
                dep_rec.get("exported_contract_changed") is True
                and ack_digests.get(dep_id) != dep_cur_dig
            ):
                mismatches.append(
                    {
                        "assumption_id": asm["id"],
                        "dependency": dep_id,
                        "subject": asm["subject"],
                        "expected": asm["expected"],
                        "kind": str(asm.get("kind") or "contract"),
                        "matched": False,
                        "freshness": "needs_check",
                        "reason": "upstream_contract_changed",
                        "mismatch_code": "upstream_exported_contract_changed",
                        "observed": f"pending upstream {dep_id} refreshed its exported contract",
                        "requires_semantic_review": True,
                        "evidence_paths": asm.get("evidence_paths", []),
                    }
                )
            elif dep_rec.get("freshness") == "blocked":
                mismatches.append(
                    {
                        "assumption_id": asm["id"],
                        "dependency": dep_id,
                        "subject": asm["subject"],
                        "expected": asm["expected"],
                        "kind": str(asm.get("kind") or "contract"),
                        "matched": False,
                        "freshness": "needs_check",
                        "reason": "upstream_contract_changed",
                        "mismatch_code": "upstream_dependency_blocked",
                        "observed": f"upstream dependency {dep_id} is blocked",
                        "requires_semantic_review": True,
                        "evidence_paths": asm.get("evidence_paths", []),
                    }
                )

    if design_info.get("exists") is True and design_info.get("stale") is True:
        mismatches.append(
            {
                "assumption_id": "design_assertions",
                "dependency": "",
                "subject": f"{uid}.design.md",
                "expected": "current spec_digest and dependency_identity",
                "kind": "contract",
                "matched": False,
                "freshness": "needs_refresh",
                "reason": "upstream_contract_changed",
                "mismatch_code": "stale_design_assertions",
                "observed": "design.md spec_digest or dependency_identity is stale",
                "requires_semantic_review": False,
                "evidence_paths": [str(design_md)],
            }
        )

    res_key = _unit_resolution_key(
        dag, units_map, unit, resolved_wt, asm_wts, design_md, design_info
    )
    semantic_resolution: Object | None = None
    blocked_reason: str | None = None

    if apply_resolutions:
        res_map = obj(rec.setdefault("resolutions", {}), "reconcile.resolutions")
        res_raw = res_map.get(uid)
        if isinstance(res_raw, dict) and res_raw.get("resolution_key") == res_key:
            res_entry = obj(res_raw)
            r_kind = str(res_entry.get("kind") or "semantic")
            r_dec = str(res_entry.get("decision") or "")
            if r_kind == "semantic" and r_dec == "compatible":
                resolved_ids = set(strings(res_entry.get("resolved_assumption_ids", [])))
                mismatches = [
                    m
                    for m in mismatches
                    if not (
                        (resolved_ids and str(m.get("assumption_id") or "") in resolved_ids)
                        or (
                            not resolved_ids
                            and (
                                m.get("requires_semantic_review") is True
                                or m.get("freshness") == "needs_check"
                            )
                        )
                    )
                ]
                semantic_resolution = {
                    "decision": "compatible",
                    "notes": str(res_entry.get("notes") or ""),
                }
            elif r_kind == "semantic" and r_dec == "escalate_blocker":
                blocked_reason = str(
                    res_entry.get("blocked_reason") or "escalated by focused semantic review"
                )
                semantic_resolution = {
                    "decision": "escalate_blocker",
                    "notes": str(res_entry.get("notes") or ""),
                }
            elif r_kind == "boundary_block":
                blocked_reason = str(
                    res_entry.get("blocked_reason") or "blocked at refresh boundary"
                )
            elif r_kind == "needs_check_downgrade":
                downgraded: list[Object] = []
                for m in mismatches:
                    if m.get("freshness") == "needs_refresh":
                        downgraded.append(
                            dict(m) | {"freshness": "needs_check", "requires_semantic_review": True}
                        )
                    else:
                        downgraded.append(m)
                mismatches = downgraded

    assumption_statuses = [str(m.get("freshness") or "current") for m in mismatches]
    if blocked_reason is not None:
        assumption_statuses.append("blocked")
    assumption_freshness = _combine_freshness(assumption_statuses)

    candidate_mismatches: list[Object] = []
    cand_head = ""
    cand_wt: Path | None = None
    if stage == "pre_integration":
        candidate_mismatches, cand_head, cand_wt = _evaluate_candidate_binding_mismatches(
            store,
            state,
            unit,
            integration_worktree=resolved_wt,
            candidate_worktree=candidate_worktree,
            prev_u_rec=prev_u_rec,
            baseline=baseline,
        )
        mismatches.extend(candidate_mismatches)

    all_statuses = [str(m.get("freshness") or "current") for m in mismatches]
    if blocked_reason is not None:
        all_statuses.append("blocked")
    freshness = _combine_freshness(all_statuses)

    rev_sha = ""
    try:
        rev_sha = git(resolved_wt, "rev-parse", "HEAD")
    except ExecutionError:
        rev_sha = ""

    semantic_scope: list[Json] = [
        {
            "assumption_id": m.get("assumption_id"),
            "subject": m.get("subject"),
            "expected": m.get("expected"),
            "observed": m.get("observed"),
            "evidence_paths": m.get("evidence_paths"),
        }
        for m in mismatches
        if m.get("requires_semantic_review") is True
    ]

    stale_stage = (
        "pre_integration"
        if stage == "pre_integration"
        else (
            "pre_dispatch"
            if stage in {"ready", "dispatch", "checkpoint", "propagate"}
            else "implementation"
        )
    )
    for m in mismatches:
        record_stale_detection(
            state,
            unit=uid,
            stage=stale_stage,
            reason=str(m.get("mismatch_code") or m.get("reason") or "assumption_mismatch"),
            revision=rev_sha,
            assumption_id=str(m.get("assumption_id") or ""),
            dependency=str(m.get("dependency") or ""),
            subject=str(m.get("subject") or ""),
        )

    can_dispatch = assumption_freshness == "current"
    can_integrate = freshness == "current" and len(candidate_mismatches) == 0

    result_obj: Object = {
        "unit": uid,
        "freshness": freshness,
        "spec_digest": unit_digest(unit),
        "checked_stage": stage,
        "checked_worktree": str(resolved_wt),
        "checked_revision": rev_sha,
        "cache_hit": cache_hit,
        "cache_key": cache_key,
        "resolution_key": res_key,
        "agent_calls": 0,
        "mismatches": cast(list[Json], mismatches),
        "semantic_review_scope": semantic_scope if semantic_scope else None,
        "can_dispatch": can_dispatch,
        "can_integrate": can_integrate,
    }
    if semantic_resolution is not None:
        result_obj["semantic_resolution"] = semantic_resolution
    if blocked_reason is not None:
        result_obj["blocked_reason"] = blocked_reason
    if prev_u_rec is not None:
        for carry_key in (
            "exported_contract_changed",
            "exported_contract_digest",
            "acknowledged_upstream_digests",
            "needs_candidate_rebuild",
        ):
            if carry_key in prev_u_rec:
                result_obj[carry_key] = prev_u_rec[carry_key]
        if prev_u_rec.get("needs_pre_merge_check") is True:
            result_obj["needs_pre_merge_check"] = not (stage == "pre_integration" and can_integrate)
    if stage == "pre_integration":
        result_obj["candidate_head"] = cand_head or None
        result_obj["candidate_worktree"] = str(cand_wt) if cand_wt is not None else None
        if can_integrate and cand_head:
            result_obj["needs_candidate_rebuild"] = False

    if stage == "pre_integration" and not can_integrate:
        preserved = _preserve_running_worker_work(
            store,
            state,
            unit=unit,
            integration_worktree=resolved_wt,
            integration_head=rev_sha,
            candidate_worktree=candidate_worktree,
            mismatches=mismatches,
        )
        result_obj["preserved_work"] = preserved

    obj(rec["units"])[uid] = result_obj
    return result_obj


def _preserve_running_worker_work(
    store: Store,
    state: Object,
    *,
    unit: Object,
    integration_worktree: Path,
    integration_head: str,
    candidate_worktree: Path | None,
    mismatches: list[Object],
) -> Object:
    uid = text(unit.get("id"))
    rec = ensure_reconcile_state(state)
    wt_str = (
        str(candidate_worktree.resolve())
        if candidate_worktree is not None and candidate_worktree.is_dir()
        else str(unit.get("worktree") or "")
    )
    cand_wt = Path(wt_str) if wt_str and Path(wt_str).is_dir() else None
    base_sha = str(unit.get("base_commit") or "")
    head_sha = str(unit.get("head_commit") or "")
    branch = str(unit.get("branch") or "")

    git_target = cand_wt or integration_worktree
    changed_files: list[str] = []
    if base_sha and (head_sha or branch):
        ref = head_sha or branch
        try:
            diff_out = git(git_target, "diff", "--no-renames", "--name-only", base_sha, ref)
            changed_files = [line.strip() for line in diff_out.splitlines() if line.strip()]
        except ExecutionError:
            changed_files = []

    broken_subjects = [str(m.get("subject") or "") for m in mismatches if m.get("subject")]
    broken_ev_paths = {p for m in mismatches for p in strings(m.get("evidence_paths", []))}

    usable_files: list[str] = []
    affected_files: list[str] = []
    for rel in changed_files:
        file_affected = rel in broken_ev_paths
        if not file_affected and cand_wt is not None and (cand_wt / rel).is_file():
            content = (cand_wt / rel).read_text(encoding="utf-8", errors="replace")
            if any(subj and subj in content for subj in broken_subjects):
                file_affected = True
        if file_affected:
            affected_files.append(rel)
        else:
            usable_files.append(rel)

    affected_abs = (
        {str((cand_wt / rel).resolve()) for rel in affected_files} if cand_wt is not None else set()
    )
    reusable_phases: list[str] = []
    invalidated_phases: list[str] = []
    if cand_wt is not None:
        local_exec = cand_wt / ".mz/orchestrate/execution.json"
        if local_exec.is_file():
            try:
                local_data = json.loads(local_exec.read_text(encoding="utf-8"))
                if isinstance(local_data, dict) and isinstance(local_data.get("phases"), dict):
                    phases_map = local_data["phases"]
                    chain_broken = False
                    for phase_name in PHASES:
                        key = f"{uid}:{phase_name}"
                        val = phases_map.get(key)
                        if not isinstance(val, dict) or val.get("status") != "complete":
                            continue
                        if chain_broken:
                            invalidated_phases.append(phase_name)
                            continue
                        valid_receipt = False
                        try:
                            p_obj = obj(val)
                            p_paths = {
                                str(Path(p).resolve())
                                for p in [
                                    *strings(p_obj.get("inputs", [])),
                                    *strings(p_obj.get("artifacts", [])),
                                ]
                                if Path(p).exists()
                            }
                            valid_receipt = (
                                p_obj.get("procedure_version") == PROCEDURE
                                and str(cand_wt.resolve()) == p_obj.get("worktree")
                                and not (p_paths & affected_abs)
                                and phase_binding(store, p_obj) == p_obj.get("binding")
                            )
                        except (ExecutionError, OSError, RuntimeError):
                            valid_receipt = False
                        if valid_receipt:
                            reusable_phases.append(phase_name)
                        else:
                            chain_broken = True
                            invalidated_phases.append(phase_name)
            except (OSError, ValueError):
                pass

    started = unit.get("started_at")
    ended = unit.get("ended_at")
    duration: float | None = None
    if (
        isinstance(started, int | float)
        and not isinstance(started, bool)
        and isinstance(ended, int | float)
        and not isinstance(ended, bool)
        and float(ended) >= float(started)
    ):
        duration = float(ended) - float(started)

    reason_summary = "; ".join(
        f"{m.get('assumption_id')}:{m.get('mismatch_code')}" for m in mismatches
    )
    record_invalidated_effort(
        state,
        unit=uid,
        attempts=1,
        duration_seconds=duration,
        preserved=True,
        revision=integration_head,
        reason=reason_summary,
    )

    preserved_entry: Object = {
        "unit": uid,
        "worktree": wt_str or None,
        "branch": branch or None,
        "base_commit": base_sha or None,
        "head_commit": head_sha or None,
        "integration_head": integration_head,
        "changed_files": cast(list[Json], changed_files),
        "usable_files": cast(list[Json], usable_files),
        "affected_files": cast(list[Json], affected_files),
        "reusable_phases": cast(list[Json], reusable_phases),
        "invalidated_phases": cast(list[Json], invalidated_phases),
        "keep_checkout": True,
        "reason": redact_text(reason_summary),
    }
    obj(rec.setdefault("preserved_work", {}))[uid] = preserved_entry
    return preserved_entry


def propagate_contract_changes(
    store: Store,
    dag: Object,
    state: Object,
    *,
    source_unit: str,
    worktree: Path | None = None,
    exported_contract_changed: bool = True,
    changed_subjects: set[str] | None = None,
) -> Object:
    """Propagate contract changes to affected pending consumers selectively."""
    units_map = store.units(dag)
    if source_unit not in units_map:
        raise ExecutionError(f"unknown source unit for propagation: {source_unit}")

    rec = ensure_reconcile_state(state)
    affected_pending: list[str] = []
    unaffected_pending: list[str] = []
    flagged_running: list[str] = []

    queue: list[tuple[str, set[str]]] = (
        [(source_unit, set(changed_subjects or ()))] if exported_contract_changed else []
    )
    visited: set[str] = set()

    while queue:
        upstream, up_subjects = queue.pop(0)
        if upstream in visited:
            continue
        visited.add(upstream)

        direct_consumers = [
            u for u in units_map.values() if upstream in strings(u.get("depends_on", []))
        ]
        for consumer in direct_consumers:
            cid = text(consumer.get("id"))
            st = str(consumer.get("status") or "pending")
            if st in {"merged", "skipped"} or protected_retry(state, consumer):
                continue
            if st in {"running", "done"}:
                u_rec = obj(
                    obj(rec["units"]).setdefault(cid, {"unit": cid, "freshness": "needs_check"})
                )
                u_rec["needs_pre_merge_check"] = True
                if cid not in flagged_running:
                    flagged_running.append(cid)
                continue

            consumer_asms = validate_unit_assumptions(dag, consumer)
            asms_on_upstream = [asm for asm in consumer_asms if asm.get("dependency") == upstream]
            if not asms_on_upstream:
                if cid not in unaffected_pending and cid not in affected_pending:
                    unaffected_pending.append(cid)
                continue

            eval_res = reconcile_unit(
                store, dag, state, consumer, stage="propagate", worktree=worktree
            )
            if eval_res.get("freshness") == "current":
                if cid not in unaffected_pending:
                    unaffected_pending.append(cid)
                continue

            if cid not in affected_pending:
                affected_pending.append(cid)

            cid_rec_raw = obj(rec["units"]).get(cid)
            cid_rec = obj(cid_rec_raw) if isinstance(cid_rec_raw, dict) else {}
            cid_broken_subjects = up_subjects | {
                str(obj(m).get("subject") or "")
                for m in cast(list[Json], eval_res.get("mismatches", []))
                if isinstance(m, dict) and m.get("subject")
            }
            downstream_touches_broken = any(
                cid in strings(other.get("depends_on", []))
                and any(
                    a.get("dependency") == cid
                    and any(
                        bs and (bs == a.get("subject") or bs in str(a.get("expected") or ""))
                        for bs in cid_broken_subjects
                    )
                    for a in validate_unit_assumptions(dag, other)
                )
                for other in units_map.values()
                if str(other.get("status") or "pending") == "pending"
            )
            if (
                eval_res.get("freshness") == "blocked"
                or cid_rec.get("exported_contract_changed") is True
                or downstream_touches_broken
            ):
                queue.append((cid, cid_broken_subjects))

    return {
        "source_unit": source_unit,
        "affected_pending": cast(list[Json], affected_pending),
        "unaffected_pending": cast(list[Json], unaffected_pending),
        "flagged_running": cast(list[Json], flagged_running),
    }


def _parse_protected_sections(spec: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current_heading: str | None = None
    for raw_line in spec.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("## "):
            heading = stripped[3:].strip()
            key = heading.lower()
            current_heading = key if PROTECTED_SECTION_RE.match(heading) else None
            if current_heading is not None:
                sections.setdefault(current_heading, [])
            continue
        if current_heading is not None and stripped:
            sections[current_heading].append(_norm_ws(stripped))
    return sections


def _non_footer_lines(spec: str) -> list[str]:
    lines: list[str] = []
    for raw_line in spec.splitlines():
        stripped = raw_line.strip()
        if (
            stripped.startswith("## ")
            and stripped[3:].strip().lower() == "reconciled upstream implementation details"
        ):
            break
        if stripped:
            lines.append(_norm_ws(stripped))
    return lines


def _apply_renames(value: str, renames: dict[str, str]) -> str:
    updated = value
    for old_sym, new_sym in renames.items():
        if old_sym and new_sym:
            updated = re.sub(rf"\b{re.escape(old_sym)}\b", new_sym, updated)
    return updated


def _validate_refresh_boundaries(
    unit: Object,
    baseline: Object,
    request: Object,
    proposed_spec: str,
    protected_renames: dict[str, str],
) -> None:
    if (
        "verify" in request
        and request["verify"] is not None
        and request["verify"] != unit.get("verify")
    ):
        raise ExecutionError(
            "controlled refresh cannot change or weaken verify command; use out-of-plan approval",
            1,
        )
    if "risk" in request and request["risk"] is not None and request["risk"] != unit.get("risk"):
        raise ExecutionError("controlled refresh cannot change risk level", 1)
    if (
        "invariants" in request
        and request["invariants"] is not None
        and request["invariants"] != unit.get("invariants")
    ):
        raise ExecutionError("controlled refresh cannot alter or weaken invariants", 1)
    for boundary_key in ("kind", "repo", "shipment", "backend", "env", "exclusive"):
        if (
            boundary_key in request
            and request[boundary_key] is not None
            and request[boundary_key] != unit.get(boundary_key)
        ):
            raise ExecutionError(f"controlled refresh cannot change {boundary_key}", 1)
    explicit_approved = _is_explicit_owner_approval(request.get("approval"))
    if (
        "owns" in request
        and request["owns"] is not None
        and request["owns"] != unit.get("owns")
        and not explicit_approved
    ):
        raise ExecutionError(
            "controlled refresh cannot expand owns without explicit approval",
            1,
        )

    original_spec = str(baseline.get("original_spec") or unit.get("spec") or "")
    if WEAKENING_MARKERS_RE.search(proposed_spec) and not WEAKENING_MARKERS_RE.search(
        original_spec
    ):
        raise ExecutionError(
            "controlled refresh cannot introduce test skip or xfail markers",
            1,
        )

    orig_sections = _parse_protected_sections(original_spec)
    new_sections = _parse_protected_sections(proposed_spec)
    if orig_sections:
        for heading, orig_lines in orig_sections.items():
            if heading not in new_sections:
                raise ExecutionError(
                    f"controlled refresh cannot drop protected section '## {heading}'",
                    1,
                )
            new_lines = new_sections[heading]
            if len(new_lines) < len(orig_lines):
                raise ExecutionError(
                    f"controlled refresh cannot remove requirements from '## {heading}'",
                    1,
                )
            for orig_line in orig_lines:
                renamed_orig = _norm_ws(_apply_renames(orig_line, protected_renames))
                if orig_line not in new_lines and renamed_orig not in new_lines:
                    raise ExecutionError(
                        f"controlled refresh cannot alter requirement in '## {heading}':"
                        f" {orig_line}",
                        1,
                    )
    elif original_spec.strip() and not explicit_approved:
        orig_body = _non_footer_lines(original_spec)
        new_body = _non_footer_lines(proposed_spec)
        if len(new_body) < len(orig_body):
            raise ExecutionError(
                "controlled refresh cannot remove requirements from headingless spec",
                1,
            )
        for orig_line in orig_body:
            renamed_orig = _norm_ws(_apply_renames(orig_line, protected_renames))
            if orig_line not in new_body and renamed_orig not in new_body:
                raise ExecutionError(
                    f"controlled refresh cannot alter requirement in headingless spec: {orig_line}",
                    1,
                )


def _build_auto_refreshed_spec(
    current_spec: str,
    *,
    renames: dict[str, str],
    evidence_summary: list[str],
    implementation_notes: str,
) -> str:
    lines_out: list[str] = []
    in_protected = False
    in_reconciled_footer = False
    for line in current_spec.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            heading = stripped[3:].strip()
            if heading.lower() == "reconciled upstream implementation details":
                in_reconciled_footer = True
                continue
            in_reconciled_footer = False
            in_protected = bool(PROTECTED_SECTION_RE.match(heading))
            lines_out.append(line)
            continue
        if in_reconciled_footer:
            continue
        if in_protected:
            lines_out.append(line)
        else:
            lines_out.append(_apply_renames(line, renames))

    footer_items = [note for note in evidence_summary if note]
    if implementation_notes.strip():
        footer_items.append(implementation_notes.strip())
    body = "\n".join(lines_out).rstrip()
    if footer_items:
        bullets = "\n".join(f"- {item}" for item in footer_items)
        return f"{body}\n\n## Reconciled Upstream Implementation Details\n{bullets}\n"
    return body


def has_active_protected_retry_grant(state: Object, dag: Object | None = None) -> bool:
    raw_grants = state.get("retry_grants")
    if isinstance(raw_grants, dict):
        for history in raw_grants.values():
            if isinstance(history, list) and history:
                latest = history[-1]
                if isinstance(latest, dict) and latest.get("status") in {
                    "approved",
                    "claiming",
                    "claimed",
                    "sealed",
                }:
                    return True
    if dag is not None:
        raw_units = dag.get("units")
        if isinstance(raw_units, list):
            for item in raw_units:
                if (
                    isinstance(item, dict)
                    and "protected_retry" in item
                    and item.get("protected_retry") is not None
                    and str(item.get("status") or "pending") not in {"merged", "skipped"}
                ):
                    return True
    return False


def _apply_dag_refresh_patch(
    store: Store,
    unit_id: str,
    patch: Object,
    state: Object | None = None,
    dag: Object | None = None,
    peers_path: Path | None = None,
) -> None:
    if state is not None and has_active_protected_retry_grant(state, dag):
        raise ExecutionError(
            "cannot mutate DAG while an active protected retry grant is in flight",
            3,
        )
    dag_sh = Path(__file__).with_name("dag.sh")
    with tempfile.NamedTemporaryFile(
        "w",
        suffix=".json",
        dir=store.state_path.parent,
        delete=False,
        encoding="utf-8",
    ) as tmp:
        json.dump(patch, tmp, sort_keys=True)
        patch_path = Path(tmp.name)
    try:
        cmd = ["bash", str(dag_sh), str(store.dag_path), "refresh-unit", unit_id, str(patch_path)]
        if peers_path is not None:
            cmd.append(str(peers_path))
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise ExecutionError(f"dag.sh refresh-unit failed: {proc.stderr.strip()}", 1)
    finally:
        patch_path.unlink(missing_ok=True)


def _verify_rename_against_evidence(
    dag: Object,
    unit: Object,
    baseline: Object,
    resolved_wt: Path | None,
    old_sym: str,
    new_sym: str,
) -> bool:
    if not old_sym or not new_sym or resolved_wt is None:
        return False
    declared: list[Object] = list(validate_unit_assumptions(dag, unit))
    raw_orig = baseline.get("original_assumptions")
    if isinstance(raw_orig, list):
        for item in raw_orig:
            if isinstance(item, dict):
                declared.append(obj(item))
    matching_asms = [a for a in declared if str(a.get("subject") or "") == old_sym]
    if not matching_asms:
        return False
    for asm in matching_asms:
        files, _ = _resolve_evidence_files(resolved_wt, strings(asm.get("evidence_paths", [])))
        for fp in files:
            content = fp.read_text(encoding="utf-8", errors="replace")
            if fp.suffix == ".py":
                syms = _extract_python_symbols(content)
                if new_sym in syms and old_sym not in syms:
                    return True
            elif new_sym in content and old_sym not in content:
                return True
    return False


def controlled_refresh(store: Store, request: Object) -> Object:
    started = time.monotonic()
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        uid = text(request.get("unit"), "refresh.unit")
        units_map = store.units(dag)
        if uid not in units_map:
            raise ExecutionError(f"unknown unit: {uid}")
        unit = units_map[uid]
        if protected_retry(state, unit) or has_active_protected_retry_grant(state, dag):
            raise ExecutionError(f"cannot refresh while protected retry freezes DAG ({uid})", 3)
        unit_status = str(unit.get("status") or "pending")
        if unit_status in {"merged", "running"}:
            raise ExecutionError(f"cannot refresh running or merged unit {uid}", 3)

        rec = ensure_reconcile_state(state)
        baseline = ensure_spec_baseline(state, unit)
        old_digest = unit_digest(unit)

        trigger = redact_text(text(request.get("trigger") or "pre_dispatch_reconcile"))
        reason = text(request.get("reason") or "upstream_contract_changed").strip()
        if reason not in AMENDMENT_REASONS:
            raise ExecutionError(f"refresh reason must be one of {', '.join(AMENDMENT_REASONS)}")

        raw_renames = request.get("symbol_renames")
        renames: dict[str, str] = (
            {
                str(k): str(v)
                for k, v in raw_renames.items()
                if isinstance(k, str) and isinstance(v, str)
            }
            if isinstance(raw_renames, dict)
            else {}
        )
        verified_renames: dict[str, str] = {}

        wt_raw = request.get("worktree")
        resolved_wt = _resolve_integration_worktree(
            dag,
            state,
            unit,
            Path(wt_raw) if isinstance(wt_raw, str) and wt_raw else None,
        )
        for old_s, new_s in renames.items():
            if _verify_rename_against_evidence(dag, unit, baseline, resolved_wt, old_s, new_s):
                verified_renames[old_s] = new_s

        task_units_dir = store.dag_path.resolve().parent / "units"
        design_md = task_units_dir / f"{uid}.design.md"
        design_info_before: Object = (
            read_design_assertions(design_md, store=store, unit=unit)
            if design_md.is_file()
            else {"exists": False, "structured": False, "stale": False, "assertions": []}
        )
        asm_wts_before = (
            _assumption_worktrees_for_unit(
                dag, state, unit, resolved_wt, allow_cross_shipment_fallback=False
            )
            if resolved_wt is not None
            else {}
        )
        res_key_before = _unit_resolution_key(
            dag, units_map, unit, resolved_wt, asm_wts_before, design_md, design_info_before
        )

        rev_sha = str(request.get("revision") or "")
        if not rev_sha and resolved_wt is not None:
            try:
                rev_sha = git(resolved_wt, "rev-parse", "HEAD")
            except ExecutionError:
                rev_sha = "working-tree"
        rev_sha = rev_sha or "uncommitted"

        caller_supplied_fix = (
            ("updated_assumptions" in request and request["updated_assumptions"] is not None)
            or (
                isinstance(request.get("proposed_spec"), str) and bool(request.get("proposed_spec"))
            )
            or bool(str(request.get("implementation_notes") or "").strip())
            or ("owns" in request and isinstance(request.get("owns"), list))
        )

        # Auto-derive symbol renames & updated assumptions from current mismatches if omitted
        updated_assumptions: list[Json] | None = None
        unresolved_auto_mismatches: list[Object] = []
        if "updated_assumptions" in request and request["updated_assumptions"] is not None:
            temp_unit = dict(unit) | {"assumptions": request["updated_assumptions"]}
            validated_asms = validate_unit_assumptions(dag, temp_unit)
            updated_assumptions = cast(list[Json], validated_asms)
        elif resolved_wt is not None and unit.get("assumptions"):
            current_eval = reconcile_unit(
                store,
                dag,
                state,
                unit,
                stage="dispatch",
                worktree=resolved_wt,
                apply_resolutions=False,
            )
            cur_asms = validate_unit_assumptions(dag, unit)
            mismatch_by_id = {
                str(obj(m).get("assumption_id")): obj(m)
                for m in cast(list[Json], current_eval.get("mismatches", []))
                if isinstance(m, dict)
            }
            rebuilt: list[Json] = []
            for asm in cur_asms:
                aid = text(asm.get("id"))
                mm = mismatch_by_id.get(aid)
                if mm is not None:
                    if mm.get("freshness") == "blocked":
                        obj(rec["units"])[uid] = current_eval | {"freshness": "blocked"}
                        store.save_locked(state)
                        raise ExecutionError(
                            f"unit {uid} blocked at approval boundary: {mm.get('mismatch_code')}",
                            1,
                        )
                    rep_sym = mm.get("replacement_symbol")
                    rep_sig = mm.get("replacement_signature")
                    if (
                        isinstance(rep_sym, str)
                        and rep_sym
                        and isinstance(rep_sig, str)
                        and rep_sig
                    ):
                        old_subj = text(asm.get("subject"))
                        renames.setdefault(old_subj, rep_sym)
                        verified_renames.setdefault(old_subj, rep_sym)
                        rebuilt.append(asm | {"subject": rep_sym, "expected": rep_sig})
                        continue
                    obs = mm.get("observed")
                    if (
                        mm.get("mismatch_code") == "signature_changed"
                        and isinstance(obs, str)
                        and obs
                    ):
                        rebuilt.append(asm | {"expected": obs})
                        continue
                    unresolved_auto_mismatches.append(mm)
                rebuilt.append(asm)
            updated_assumptions = rebuilt

        impl_notes = str(request.get("implementation_notes") or "")
        proposed_raw = request.get("proposed_spec")
        evidence_records: list[Json] = []
        evidence_notes: list[str] = []
        asms_for_ev = (
            [obj(a) for a in updated_assumptions]
            if updated_assumptions is not None
            else validate_unit_assumptions(dag, unit)
        )
        if resolved_wt is not None:
            for asm in asms_for_ev:
                files, _missing = _resolve_evidence_files(
                    resolved_wt, strings(asm.get("evidence_paths", []))
                )
                for fp in files:
                    rel_p = str(fp.relative_to(resolved_wt))
                    evidence_records.append(
                        {
                            "assumption_id": asm.get("id"),
                            "path": rel_p,
                            "sha256": file_hash(fp),
                            "expected": asm.get("expected"),
                        }
                    )
                evidence_notes.append(
                    f"{asm.get('dependency')}: `{asm.get('subject')}` -> `{asm.get('expected')}`"
                )
        if not evidence_records:
            evidence_records.append({"revision": rev_sha, "trigger": trigger})

        if isinstance(proposed_raw, str) and proposed_raw:
            proposed_spec = proposed_raw
        else:
            proposed_spec = _build_auto_refreshed_spec(
                str(unit.get("spec") or ""),
                renames=renames,
                evidence_summary=evidence_notes,
                implementation_notes=impl_notes,
            )

        protected_renames = (
            renames if _is_explicit_owner_approval(request.get("approval")) else verified_renames
        )
        try:
            _validate_refresh_boundaries(unit, baseline, request, proposed_spec, protected_renames)
        except ExecutionError as exc:
            blocked_msg = redact_text(str(exc))
            obj(rec.setdefault("resolutions", {}))[uid] = {
                "kind": "boundary_block",
                "resolution_key": res_key_before,
                "spec_digest": old_digest,
                "blocked_reason": blocked_msg,
            }
            u_rec = obj(obj(rec["units"]).setdefault(uid, {"unit": uid}))
            u_rec["freshness"] = "blocked"
            u_rec["can_dispatch"] = False
            u_rec["can_integrate"] = False
            u_rec["blocked_reason"] = blocked_msg
            store.save_locked(state)
            raise

        # If auto-refresh could not resolve all assumption mismatches, do NOT mutate dag.json
        # or record spurious revisions/amendments; downgrade to needs_check!
        if not caller_supplied_fix and unresolved_auto_mismatches:
            obj(rec.setdefault("resolutions", {}))[uid] = {
                "kind": "needs_check_downgrade",
                "resolution_key": res_key_before,
                "spec_digest": old_digest,
            }
            downgraded_eval = (
                reconcile_unit(store, dag, state, unit, stage="dispatch", worktree=resolved_wt)
                if resolved_wt is not None
                else {
                    "unit": uid,
                    "freshness": "needs_check",
                    "can_dispatch": False,
                    "can_integrate": False,
                }
            )
            store.save_locked(state)
            return {
                "status": "needs_check",
                "unit": uid,
                "freshness": str(downgraded_eval.get("freshness") or "needs_check"),
                "old_digest": old_digest,
                "new_digest": old_digest,
                "amendment_id": None,
                "amendment_deduplicated": False,
                "unresolved_mismatches": cast(list[Json], unresolved_auto_mismatches),
                "propagation": {
                    "source_unit": uid,
                    "affected_pending": [],
                    "unaffected_pending": [],
                    "flagged_running": [],
                },
            }

        # Record any existing worker candidate commit as invalidated by this spec refresh
        inv_heads = set(strings(baseline.get("invalidated_head_commits", [])))
        if isinstance(unit.get("head_commit"), str) and unit["head_commit"]:
            inv_heads.add(str(unit["head_commit"]))
        pres_map = obj(rec.get("preserved_work", {}))
        if isinstance(pres_map.get(uid), dict):
            p_head = obj(pres_map[uid]).get("head_commit")
            if isinstance(p_head, str) and p_head:
                inv_heads.add(p_head)
        if (
            isinstance(unit.get("worktree"), str)
            and unit["worktree"]
            and Path(str(unit["worktree"])).is_dir()
        ):
            with suppress(ExecutionError):
                inv_heads.add(git(Path(str(unit["worktree"])), "rev-parse", "HEAD"))
        had_prior_commit = len(inv_heads) > 0
        baseline["invalidated_head_commits"] = cast(list[Json], sorted(inv_heads))

        patch: Object = {"spec": proposed_spec}
        if updated_assumptions is not None:
            patch["assumptions"] = updated_assumptions
        if "owns" in request and isinstance(request.get("owns"), list):
            patch["owns"] = request["owns"]

        peers_raw = request.get("peers")
        peers_p = Path(peers_raw) if isinstance(peers_raw, str) and peers_raw else None
        _apply_dag_refresh_patch(store, uid, patch, state=state, dag=dag, peers_path=peers_p)

        requeued = False
        if unit_status == "done":
            dag_sh = Path(__file__).with_name("dag.sh")
            proc_mark = subprocess.run(
                ["bash", str(dag_sh), str(store.dag_path), "mark", uid, "pending"],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc_mark.returncode != 0:
                raise ExecutionError(
                    f"dag.sh mark {uid} pending failed: {proc_mark.stderr.strip()}", 1
                )
            requeued = True

        obj(rec.setdefault("resolutions", {})).pop(uid, None)
        updated_dag = store.dag()
        updated_unit = store.units(updated_dag)[uid]
        new_digest = unit_digest(updated_unit)

        # Refresh structured .design.md assertions alongside unit spec refresh
        raw_req_assertions = request.get("design_assertions")
        if isinstance(raw_req_assertions, list) or (
            design_info_before.get("exists") is True
            and design_info_before.get("structured") is True
        ):
            try:
                dep_id_now = dependency_identity(store, updated_unit)
            except ExecutionError:
                dep_id_now = _dependency_snapshot_for_cache(store.units(updated_dag), updated_unit)
            src_assertions: list[Object] = (
                [obj(a) for a in raw_req_assertions if isinstance(a, dict)]
                if isinstance(raw_req_assertions, list)
                else [
                    {
                        "id": str(obj(a).get("id") or f"DA-{idx + 1}"),
                        "evidence": str(obj(a).get("evidence") or ""),
                        "expected": _apply_renames(
                            str(obj(a).get("expected") or ""), verified_renames
                        ),
                    }
                    for idx, a in enumerate(
                        cast(list[Json], design_info_before.get("assertions", []))
                    )
                    if isinstance(a, dict)
                ]
            )
            write_design_assertions(
                design_md,
                unit=updated_unit,
                dependency_id=dep_id_now,
                assertions=src_assertions,
            )

        exported_changed = request.get("exported_contract_changed") is True
        ack_map: Object = {}
        for dep_name in strings(updated_unit.get("depends_on", [])):
            dep_obj = store.units(updated_dag).get(dep_name)
            if dep_obj is not None:
                ack_map[dep_name] = unit_digest(dep_obj)

        prev_unit_state = obj(obj(rec["units"]).setdefault(uid, {"unit": uid}))
        prev_unit_state["acknowledged_upstream_digests"] = ack_map
        if exported_changed:
            prev_unit_state["exported_contract_changed"] = True
            prev_unit_state["exported_contract_digest"] = new_digest
        if had_prior_commit or requeued:
            prev_unit_state["needs_candidate_rebuild"] = True

        # Verify refreshed assumptions actually hold against integration tree when available
        if resolved_wt is not None:
            post_eval = reconcile_unit(
                store, updated_dag, state, updated_unit, stage="dispatch", worktree=resolved_wt
            )
            freshness_after = str(post_eval.get("freshness") or "current")
        else:
            freshness_after = "current"
            obj(rec["units"])[uid] = prev_unit_state | {
                "unit": uid,
                "freshness": "current",
                "spec_digest": new_digest,
                "checked_stage": "refresh",
                "mismatches": [],
                "can_dispatch": True,
                "can_integrate": not (had_prior_commit or requeued),
            }

        revisions = list(cast(list[Json], baseline.get("revisions", [])))
        already_recorded = old_digest == new_digest or any(
            isinstance(r, dict)
            and r.get("old_digest") == old_digest
            and r.get("new_digest") == new_digest
            for r in revisions
        )
        if already_recorded:
            store.save_locked(state)
            return {
                "status": "refreshed",
                "unit": uid,
                "freshness": freshness_after,
                "old_digest": old_digest,
                "new_digest": new_digest,
                "requeued": requeued,
                "amendment_id": None,
                "amendment_deduplicated": True,
                "propagation": {
                    "source_unit": uid,
                    "affected_pending": [],
                    "unaffected_pending": [],
                    "flagged_running": [],
                },
            }

        revisions.append(
            {
                "revision_number": len(revisions) + 1,
                "old_digest": old_digest,
                "new_digest": new_digest,
                "revision": rev_sha,
                "trigger": trigger,
                "evidence": evidence_records,
                "reason": reason,
                "recorded_at": time.time(),
            }
        )
        baseline["revisions"] = revisions
        baseline["current_spec_digest"] = new_digest

        raw_calls = request.get("agent_calls", 0)
        agent_calls = (
            raw_calls if isinstance(raw_calls, int) and not isinstance(raw_calls, bool) else 0
        )
        raw_tokens = request.get("tokens")
        tokens: int | None
        if isinstance(raw_tokens, int) and not isinstance(raw_tokens, bool):
            tokens = raw_tokens
        elif agent_calls == 0 and raw_tokens is None:
            tokens = 0
        else:
            tokens = None

        raw_dur = request.get("duration_seconds")
        if (
            isinstance(raw_dur, int | float)
            and not isinstance(raw_dur, bool)
            and float(raw_dur) >= 0.0
        ):
            duration = float(raw_dur)
        else:
            duration = time.monotonic() - started
        record_refresh_telemetry(
            state,
            unit=uid,
            duration_seconds=duration,
            agent_calls=agent_calls,
            tokens=tokens,
            old_digest=old_digest,
            new_digest=new_digest,
            trigger=trigger,
        )
        amendment_rec, dedup = record_amendment(
            state,
            updated_dag,
            {
                "reason": reason,
                "revision": rev_sha,
                "source": trigger,
                "affected_unit": uid,
                "approval": request.get("approval") or "auto_refresh",
                "resulting_work": "spec_refresh",
                "non_path": "owns" not in patch,
                "paths": patch.get("owns", []),
                "old_spec_digest": old_digest,
                "new_spec_digest": new_digest,
                "summary": f"Controlled spec refresh on {uid} ({trigger})",
            },
        )

        # Transitive propagation ONLY if this refresh explicitly altered uid's exported contract
        prop = propagate_contract_changes(
            store,
            updated_dag,
            state,
            source_unit=uid,
            worktree=resolved_wt,
            exported_contract_changed=exported_changed,
            changed_subjects=set(renames.keys()) | set(renames.values()),
        )

        store.save_locked(state)
        return {
            "status": "refreshed",
            "unit": uid,
            "freshness": freshness_after,
            "old_digest": old_digest,
            "new_digest": new_digest,
            "requeued": requeued,
            "amendment_id": amendment_rec.get("id"),
            "amendment_deduplicated": dedup,
            "propagation": prop,
        }


def effective_owned_paths(unit: Object) -> list[str]:
    owns = strings(unit.get("owns", []))
    gen = (
        strings(unit.get("generated_paths", [])) if unit.get("generated_paths") is not None else []
    )
    reg = strings(unit.get("registry_paths", [])) if unit.get("registry_paths") is not None else []
    return list(dict.fromkeys([*owns, *gen, *reg]))


def _extract_unowned_write_targets(dag: Object, unit: Object) -> list[str]:
    owns = strings(unit.get("owns", []))
    missing: list[str] = []
    for extra_key in ("generated_paths", "registry_paths"):
        raw_extra = unit.get(extra_key)
        if isinstance(raw_extra, list):
            for p in strings(raw_extra):
                if not path_covered_by_owns(p, owns) and p not in missing:
                    missing.append(p)

    # Check explicit registration/generation directives outside Given-by/Out-of-scope
    upstream_owns: list[str] = []
    raw_units = dag.get("units")
    dep_ids = set(strings(unit.get("depends_on", [])))
    if isinstance(raw_units, list):
        for other in raw_units:
            if isinstance(other, dict) and str(other.get("id")) in dep_ids:
                upstream_owns.extend(strings(other.get("owns", [])))
    for asm in validate_unit_assumptions(dag, unit):
        upstream_owns.extend(strings(asm.get("evidence_paths", [])))

    in_ignored_section = False
    for raw_line in str(unit.get("spec") or "").splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("## "):
            h = stripped[3:].strip().lower()
            in_ignored_section = h.startswith(("given by", "context from", "out of scope"))
            continue
        if in_ignored_section:
            continue
        for match in SPEC_WRITE_DIRECTIVE_RE.finditer(stripped):
            candidate_path = match.group(1)
            if (
                _looks_like_repo_file_path(candidate_path)
                and not path_covered_by_owns(candidate_path, owns)
                and not path_covered_by_owns(candidate_path, upstream_owns)
                and candidate_path not in missing
            ):
                missing.append(candidate_path)
    return missing


def _overlap_is_authorized(
    ships: dict[str, Object],
    anc: dict[str, set[str]],
    state: Object,
    unit_a: Object,
    unit_b: Object,
    overlapping_pairs: list[tuple[str, str]],
) -> tuple[bool, str]:
    ship_a = str(unit_a.get("shipment") or "")
    ship_b = str(unit_b.get("shipment") or "")
    siblings = bool(ship_a and ship_b and not _related_shipments(anc, ship_a, ship_b))
    if siblings:
        shared_a = set(strings(ships.get(ship_a, {}).get("shared", [])))
        shared_b = set(strings(ships.get(ship_b, {}).get("shared", [])))
        if all(
            g == h and _glob_prefix(g) == g and g in shared_a and g in shared_b
            for g, h in overlapping_pairs
        ):
            return True, "shipment.shared"

    # Check approved scope amendments or authorized_overlaps in execution.json
    rec = state.get("reconcile")
    if isinstance(rec, dict):
        raw_auth = rec.get("authorized_overlaps")
        if isinstance(raw_auth, list):
            pair_ids = {str(unit_a.get("id")), str(unit_b.get("id"))}
            for entry in raw_auth:
                if (
                    isinstance(entry, dict)
                    and set(strings(entry.get("units", []))) == pair_ids
                    and (
                        "approval" not in entry
                        or _is_explicit_owner_approval(entry.get("approval"))
                    )
                ):
                    return True, str(entry.get("approval") or "authorized_overlap")

    amendments = state.get("amendments")
    if isinstance(amendments, list):
        involved = {str(unit_a.get("id")), str(unit_b.get("id"))}
        covered_paths = {p for pair in overlapping_pairs for p in pair}
        for amd in amendments:
            if not isinstance(amd, dict):
                continue
            amd_paths = strings(amd.get("paths", []))
            if (
                str(amd.get("affected_unit")) in involved
                and amd.get("resulting_work") != "blocked"
                and _is_explicit_owner_approval(amd.get("approval"))
                and amd_paths
                and all(path_covered_by_owns(p, amd_paths) for p in covered_paths)
            ):
                return True, f"amendment:{amd.get('id')}"
    return False, ""


def validate_ownership(
    store: Store,
    dag: Object | None = None,
    state: Object | None = None,
) -> Object:
    if dag is None:
        dag = store.dag()
    if state is None:
        state = store.read(dag)

    units_map = store.units(dag)
    closures = _closure_map(units_map)
    ships, anc = _shipment_ancestors(dag)

    issues: list[Json] = []
    authorized_overlaps: list[Json] = []
    running_conflicts: list[Json] = []

    change_units = [
        u
        for u in units_map.values()
        if u.get("kind") == "change" and str(u.get("status") or "pending") != "skipped"
    ]

    for u in change_units:
        uid = text(u.get("id"))
        for missing_path in _extract_unowned_write_targets(dag, u):
            issues.append(
                {
                    "unit": uid,
                    "reason": "ownership_incomplete",
                    "path": missing_path,
                    "detail": (
                        f"{uid} references generated/registry path {missing_path} outside owns"
                    ),
                }
            )

    for i in range(len(change_units)):
        for j in range(i + 1, len(change_units)):
            ua, ub = change_units[i], change_units[j]
            if ua.get("repo") != ub.get("repo"):
                continue
            ida, idb = text(ua.get("id")), text(ub.get("id"))
            sta = str(ua.get("status") or "pending")
            stb = str(ub.get("status") or "pending")
            if sta == "merged" and stb == "merged":
                continue

            overlaps: list[tuple[str, str]] = [
                (ga, gb)
                for ga in effective_owned_paths(ua)
                for gb in effective_owned_paths(ub)
                if paths_overlap(ga, gb)
            ]
            if not overlaps:
                continue

            ordered = idb in closures.get(ida, set()) or ida in closures.get(idb, set())
            authorized, auth_source = _overlap_is_authorized(ships, anc, state, ua, ub, overlaps)
            overlap_strs = [f"{ga} ~ {gb}" for ga, gb in overlaps]

            if (sta in {"running", "done"} and stb == "pending") or (
                stb in {"running", "done"} and sta == "pending"
            ):
                active_id = ida if sta in {"running", "done"} else idb
                pending_id = idb if active_id == ida else ida
                running_conflicts.append(
                    {
                        "pending_unit": pending_id,
                        "active_unit": active_id,
                        "paths": cast(list[Json], overlap_strs),
                        "authorized": authorized or ordered,
                    }
                )

            if ordered:
                continue
            if authorized:
                authorized_overlaps.append(
                    {
                        "units": [ida, idb],
                        "paths": cast(list[Json], overlap_strs),
                        "authorization": auth_source,
                        "serialize_concurrent": True,
                    }
                )
            else:
                issues.append(
                    {
                        "unit": idb,
                        "peer_unit": ida,
                        "reason": "missing_dependency_ordering",
                        "paths": cast(list[Json], overlap_strs),
                        "detail": (
                            f"{ida} and {idb} overlap on {', '.join(overlap_strs)} "
                            "without depends_on ordering or authorization"
                        ),
                    }
                )

    return {
        "ok": len(issues) == 0,
        "issues": issues,
        "authorized_overlaps": authorized_overlaps,
        "running_conflicts": running_conflicts,
    }


def filter_and_serialize_ready_candidates(
    store: Store,
    dag: Object,
    state: Object,
    candidates: list[Json],
    *,
    worktree: Path | None = None,
    has_protected_exclusive_fence: bool = False,
) -> tuple[list[Json], list[Object], bool]:
    """Filter ready candidates by freshness, running conflicts, and exclusive/overlap fences."""
    if not candidates:
        return [], [], False
    if has_protected_exclusive_fence and not any(
        protected_retry(state, obj(item)) for item in candidates
    ):
        return [], [], False

    adaptive_active = has_adaptive_features(dag, state)
    units_map = store.units(dag)
    any_running = any(str(u.get("status") or "pending") == "running" for u in units_map.values())
    if any(
        str(u.get("status") or "pending") == "running" and u.get("exclusive") is True
        for u in units_map.values()
    ):
        return [], [], False

    active_units = [
        u
        for u in units_map.values()
        if u.get("kind") == "change" and str(u.get("status") or "pending") in {"running", "done"}
    ]

    dispatchable: list[Json] = []
    selected_change_objs: list[Object] = []
    held: list[Object] = []
    mutated_state = False

    for item in candidates:
        unit = obj(item)
        uid = text(unit.get("id"))
        tier = str(unit.get("planning_tier") or "finalized")
        if tier != "finalized":
            held.append(
                {
                    "unit": uid,
                    "shipment": unit.get("shipment"),
                    "freshness": "current",
                    "hold_reason": "unfinalized_planning_tier",
                    "planning_tier": tier,
                    "action": "wave_checkpoint",
                    # Candidates only exist once their own dependencies are merged and
                    # reviewed, so the controller can promote the unit at once.
                    "auto": True,
                }
            )
            continue
        if protected_retry(state, unit):
            dispatchable.append(item)
            continue

        # 1. Check assumptions against actual integration tree when adaptive features are active
        if adaptive_active:
            eval_res = reconcile_unit(store, dag, state, unit, stage="ready", worktree=worktree)
            mutated_state = True
            fr = str(eval_res.get("freshness") or "current")
            if fr != "current":
                action = (
                    "reconcile_refresh"
                    if fr == "needs_refresh"
                    else ("reconcile_resolve" if fr == "needs_check" else "out_of_plan_gate")
                )
                held.append(
                    {
                        "unit": uid,
                        "shipment": unit.get("shipment"),
                        "freshness": fr,
                        "hold_reason": fr,
                        "action": action,
                        "mismatches": eval_res.get("mismatches", []),
                        "semantic_review_scope": eval_res.get("semantic_review_scope"),
                        "blocked_reason": eval_res.get("blocked_reason"),
                    }
                )
                continue

        # 2. Check ownership completeness & conflicts with active running/done units
        if unit.get("kind") == "change":
            if adaptive_active:
                unowned = _extract_unowned_write_targets(dag, unit)
                if unowned:
                    rec = ensure_reconcile_state(state)
                    u_rec = obj(obj(rec["units"]).setdefault(uid, {"unit": uid}))
                    u_rec["freshness"] = "blocked"
                    u_rec["ownership_incomplete"] = True
                    mutated_state = True
                    held.append(
                        {
                            "unit": uid,
                            "shipment": unit.get("shipment"),
                            "freshness": "blocked",
                            "hold_reason": "ownership_incomplete",
                            "action": "out_of_plan_gate",
                            "missing_paths": cast(list[Json], unowned),
                        }
                    )
                    continue

            my_paths = effective_owned_paths(unit)
            my_repo = unit.get("repo")

            conflict_active = [
                text(act.get("id"))
                for act in active_units
                if act.get("id") != uid
                and act.get("repo") == my_repo
                and any(
                    paths_overlap(pa, pb) for pa in my_paths for pb in effective_owned_paths(act)
                )
            ]
            if conflict_active:
                if adaptive_active:
                    rec = ensure_reconcile_state(state)
                    u_rec = obj(
                        obj(rec["units"]).setdefault(uid, {"unit": uid, "freshness": "current"})
                    )
                    u_rec["serialized_behind"] = cast(list[Json], conflict_active)
                    mutated_state = True
                held.append(
                    {
                        "unit": uid,
                        "shipment": unit.get("shipment"),
                        "freshness": "current",
                        "hold_reason": "serialized_behind",
                        "action": "wait_for_active_overlap",
                        "serialized_behind": cast(list[Json], conflict_active),
                    }
                )
                continue

            # 3. Serialize overlapping concurrent candidates in the same dispatch batch
            conflict_batch = [
                text(prev.get("id"))
                for prev in selected_change_objs
                if prev.get("repo") == my_repo
                and any(
                    paths_overlap(pa, pb) for pa in my_paths for pb in effective_owned_paths(prev)
                )
            ]
            if conflict_batch:
                if adaptive_active:
                    rec = ensure_reconcile_state(state)
                    u_rec = obj(
                        obj(rec["units"]).setdefault(uid, {"unit": uid, "freshness": "current"})
                    )
                    u_rec["serialized_behind"] = cast(list[Json], conflict_batch)
                    mutated_state = True
                held.append(
                    {
                        "unit": uid,
                        "shipment": unit.get("shipment"),
                        "freshness": "current",
                        "hold_reason": "serialized_behind",
                        "action": "wait_for_batch_overlap",
                        "serialized_behind": cast(list[Json], conflict_batch),
                    }
                )
                continue

            selected_change_objs.append(unit)

        dispatchable.append(item)

    # 4. Enforce exclusive rule ONLY among actually dispatchable units so non-current exclusive
    #    units never starve independent ready units!
    excl_candidates = [item for item in dispatchable if obj(item).get("exclusive") is True]
    if excl_candidates:
        lead_excl = excl_candidates[0]
        lead_id = text(obj(lead_excl).get("id"))
        if any_running:
            for item in dispatchable:
                u = obj(item)
                held.append(
                    {
                        "unit": u.get("id"),
                        "shipment": u.get("shipment"),
                        "freshness": "current",
                        "hold_reason": "waiting_exclusive_drain",
                        "action": "wait_for_running_units",
                    }
                )
            selected: list[Json] = []
        else:
            selected = [lead_excl]
            for item in dispatchable:
                if item is not lead_excl:
                    u = obj(item)
                    held.append(
                        {
                            "unit": u.get("id"),
                            "shipment": u.get("shipment"),
                            "freshness": "current",
                            "hold_reason": "serialized_behind_exclusive",
                            "action": "wait_for_exclusive_unit",
                            "serialized_behind": [lead_id],
                        }
                    )
    else:
        selected = dispatchable

    if adaptive_active:
        rec = ensure_reconcile_state(state)
        rec["held_frontier"] = cast(list[Json], held)
        mutated_state = True

    return selected, held, mutated_state


def reconcile_command(
    store: Store,
    *,
    stage: str,
    unit_id: str | None,
    worktree: Path | None,
    candidate_worktree: Path | None,
    auto_refresh: bool = False,
) -> Object:
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        units_map = store.units(dag)
        targets = (
            [units_map[unit_id]]
            if unit_id is not None and unit_id in units_map
            else [
                u
                for u in units_map.values()
                if str(u.get("status") or "pending") in {"pending", "running", "done"}
            ]
        )
        if unit_id is not None and unit_id not in units_map:
            raise ExecutionError(f"unknown unit: {unit_id}")

        results: list[Object] = []
        for u in targets:
            res = reconcile_unit(
                store,
                dag,
                state,
                u,
                stage=stage,
                worktree=worktree,
                candidate_worktree=candidate_worktree,
            )
            results.append(res)
        store.save_locked(state)

    if auto_refresh:
        for idx, res in enumerate(results):
            uid = text(res.get("unit"))
            if (
                res.get("freshness") == "needs_refresh"
                and str(units_map[uid].get("status") or "pending") == "pending"
            ):
                try:
                    ref = controlled_refresh(
                        store,
                        {
                            "unit": uid,
                            "worktree": str(worktree) if worktree is not None else None,
                            "trigger": f"auto_reconcile:{stage}",
                            "reason": "upstream_contract_changed",
                        },
                    )
                    with store.locked():
                        latest_dag = store.dag()
                        latest_state = store.read(latest_dag)
                        post_rec_raw = obj(ensure_reconcile_state(latest_state)["units"]).get(uid)
                        post_rec = (
                            obj(post_rec_raw) if isinstance(post_rec_raw, dict) else dict(res)
                        )
                    did_refresh = bool(
                        ref.get("status") == "refreshed"
                        and ref.get("old_digest") != ref.get("new_digest")
                    )
                    post_fr = str(ref.get("freshness") or post_rec.get("freshness") or "current")
                    new_dig = str(ref.get("new_digest") or post_rec.get("spec_digest") or "")
                    results[idx] = post_rec | {
                        "freshness": post_fr,
                        "spec_digest": new_dig,
                        "new_digest": new_dig,
                        "auto_refreshed": did_refresh,
                        "can_dispatch": bool(post_rec.get("can_dispatch", post_fr == "current")),
                        "can_integrate": bool(post_rec.get("can_integrate", post_fr == "current")),
                    }
                except ExecutionError as exc:
                    err_msg = redact_text(str(exc))
                    with store.locked():
                        err_dag = store.dag()
                        err_state = store.read(err_dag)
                        err_rec = ensure_reconcile_state(err_state)
                        u_err = obj(obj(err_rec["units"]).setdefault(uid, dict(res)))
                        u_err["freshness"] = "blocked"
                        u_err["can_dispatch"] = False
                        u_err["can_integrate"] = False
                        u_err["blocked_reason"] = err_msg
                        store.save_locked(err_state)
                    results[idx] = dict(u_err) | {"auto_refreshed": False}

    if unit_id is not None and len(results) == 1:
        return results[0]
    return {
        "stage": stage,
        "units_checked": len(results),
        "results": cast(list[Json], results),
    }


def validate_ownership_command(store: Store) -> tuple[Object, int]:
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        report = validate_ownership(store, dag, state)
        code = 0 if report.get("ok") is True else 1
        return report, code


def reconcile_resolve_command(store: Store, request: Object) -> Object:
    """Resolve a focused semantic review (needs_check) into current, needs_refresh, or blocked."""
    uid = text(request.get("unit"), "resolve.unit")
    decision = text(request.get("decision"), "resolve.decision").strip()
    if decision not in {"compatible", "refresh_implementation", "escalate_blocker"}:
        raise ExecutionError(
            "resolve.decision must be compatible, refresh_implementation or escalate_blocker"
        )
    raw_calls = request.get("agent_calls", 1)
    agent_calls = raw_calls if isinstance(raw_calls, int) and not isinstance(raw_calls, bool) else 1
    raw_tokens = request.get("tokens")
    tokens = (
        raw_tokens if isinstance(raw_tokens, int) and not isinstance(raw_tokens, bool) else None
    )
    raw_dur = request.get("duration_seconds")
    dur = (
        float(raw_dur)
        if isinstance(raw_dur, int | float) and not isinstance(raw_dur, bool)
        else None
    )
    notes = redact_text(str(request.get("notes") or ""))

    if decision == "refresh_implementation":
        refresh_req = dict(request)
        refresh_req["agent_calls"] = agent_calls
        refresh_req["tokens"] = tokens
        if dur is not None:
            refresh_req["duration_seconds"] = dur
        refresh_req.setdefault("trigger", "focused_semantic_review")
        return controlled_refresh(store, refresh_req)

    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        units_map = store.units(dag)
        if uid not in units_map:
            raise ExecutionError(f"unknown unit: {uid}")
        unit = units_map[uid]
        rec = ensure_reconcile_state(state)
        u_rec = obj(obj(rec["units"]).setdefault(uid, {"unit": uid}))
        cur_dig = unit_digest(unit)

        wt_req = request.get("worktree")
        explicit_wt: Path | None = None
        if isinstance(wt_req, str) and wt_req:
            explicit_wt = Path(wt_req)
        elif (
            isinstance(u_rec.get("checked_worktree"), str)
            and Path(str(u_rec["checked_worktree"])).is_dir()
        ):
            explicit_wt = Path(str(u_rec["checked_worktree"]))
        resolved_wt = _resolve_integration_worktree(dag, state, unit, explicit_wt)

        raw_eval = reconcile_unit(
            store,
            dag,
            state,
            unit,
            stage="dispatch",
            worktree=resolved_wt,
            apply_resolutions=False,
        )
        task_units_dir = store.dag_path.resolve().parent / "units"
        design_md = task_units_dir / f"{uid}.design.md"
        design_info: Object = (
            read_design_assertions(design_md, store=store, unit=unit)
            if design_md.is_file()
            else {"exists": False, "structured": False, "stale": False, "assertions": []}
        )
        asm_wts = (
            _assumption_worktrees_for_unit(
                dag, state, unit, resolved_wt, allow_cross_shipment_fallback=False
            )
            if resolved_wt is not None
            else {}
        )
        res_key = _unit_resolution_key(
            dag, units_map, unit, resolved_wt, asm_wts, design_md, design_info
        )

        record_refresh_telemetry(
            state,
            unit=uid,
            duration_seconds=dur,
            agent_calls=agent_calls,
            tokens=tokens,
            old_digest=cur_dig,
            new_digest=cur_dig,
            trigger="focused_semantic_review",
        )
        res_map = obj(rec.setdefault("resolutions", {}), "reconcile.resolutions")
        if decision == "compatible":
            req_ids = (
                strings(request.get("assumption_ids"))
                if isinstance(request.get("assumption_ids"), list)
                else [
                    str(obj(m).get("assumption_id") or "")
                    for m in cast(list[Json], raw_eval.get("mismatches", []))
                    if isinstance(m, dict)
                    and (
                        m.get("requires_semantic_review") is True
                        or m.get("freshness") == "needs_check"
                    )
                ]
            )
            res_map[uid] = {
                "kind": "semantic",
                "decision": "compatible",
                "resolution_key": res_key,
                "spec_digest": cur_dig,
                "notes": notes,
                "resolved_assumption_ids": cast(list[Json], [rid for rid in req_ids if rid]),
            }
            final_rec = reconcile_unit(
                store, dag, state, unit, stage="dispatch", worktree=resolved_wt
            )
        else:
            blocked_msg = notes or "escalated by focused semantic review"
            res_map[uid] = {
                "kind": "semantic",
                "decision": "escalate_blocker",
                "resolution_key": res_key,
                "spec_digest": cur_dig,
                "notes": notes,
                "blocked_reason": blocked_msg,
            }
            final_rec = reconcile_unit(
                store, dag, state, unit, stage="dispatch", worktree=resolved_wt
            )
            rev = str(final_rec.get("checked_revision") or "semantic-check")
            record_amendment(
                state,
                dag,
                {
                    "reason": str(request.get("reason") or "acceptance_gap"),
                    "revision": rev,
                    "source": "focused_semantic_review",
                    "affected_unit": uid,
                    "approval": "pending_owner_gate",
                    "resulting_work": "blocked",
                    "non_path": True,
                    "decision": notes or "semantic_escalation",
                    "summary": notes or f"Semantic check escalated {uid}",
                },
            )
        store.save_locked(state)
        return dict(final_rec)


def design_assertions_command(store: Store, request: Object) -> Object:
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        units_map = store.units(dag)
        uid = text(request.get("unit"), "design_assertions.unit")
        if uid not in units_map:
            raise ExecutionError(f"unknown unit: {uid}")
        unit = units_map[uid]
        raw_path = request.get("path")
        target = (
            Path(raw_path).resolve()
            if isinstance(raw_path, str) and raw_path
            else (store.dag_path.resolve().parent / "units" / f"{uid}.design.md")
        )
        raw_assertions = request.get("assertions", [])
        if not isinstance(raw_assertions, list):
            raise ExecutionError("design_assertions.assertions must be an array")
        assertions = [obj(a, "assertion") for a in raw_assertions]
        try:
            dep_id = dependency_identity(store, unit)
        except ExecutionError:
            dep_id = _dependency_snapshot_for_cache(units_map, unit)
        _ = state
        return write_design_assertions(
            target,
            unit=unit,
            dependency_id=dep_id,
            assertions=assertions,
        )
