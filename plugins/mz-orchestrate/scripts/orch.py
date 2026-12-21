#!/usr/bin/env python3
"""Read-only navigator for orchestrators: what the helper commands are and what to run next."""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any, cast

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import execution  # noqa: E402
from execution_budget import budget_overdue  # noqa: E402
from execution_reviews import ready_command  # noqa: E402
from execution_state import Store  # noqa: E402

SHELL_USAGE = re.compile(r"^(?:usage:)?\s*(?:dag|integrate)\.sh (?:<dag\.json> )?(\S+)\s*(.*)$")
DONE_SHIPMENTS = {"done", "verified", "open", "landed", "merged", "skipped"}
FINISHED_UNITS = {"merged", "skipped"}

# One line per command; test_orch_nav fails when a command has no entry here.
PURPOSES = {
    ("execution.py", "init"): "create or validate the run's execution.json",
    ("execution.py", "summary"): "counts and metrics for the run",
    (
        "execution.py",
        "ready",
    ): "units ready to dispatch; --include-held adds held units and open gates",
    ("execution.py", "record-merge"): "record a unit merge receipt and its repair accounting",
    ("execution.py", "retry-preview"): "preview a protected retry of a failed unit",
    ("execution.py", "retry-authorize"): "record the owner's one-use grant for a protected retry",
    ("execution.py", "retry-claim"): "claim an authorized protected retry",
    ("execution.py", "retry-worker"): "bind the worker that runs a protected retry",
    ("execution.py", "retry-bind-job"): "bind a check job to a protected retry",
    ("execution.py", "retry-status"): "state of a protected retry",
    ("execution.py", "retry-seal"): "seal a finished protected retry",
    ("execution.py", "retry-revoke"): "revoke an unused protected retry grant",
    ("execution.py", "group"): "freeze a review cohort (fills repair_scope for repairs)",
    (
        "execution.py",
        "review-result",
    ): "record a group review verdict; enforces repair scope and family cap",
    ("execution.py", "review-defer"): "defer findings of a group review",
    (
        "execution.py",
        "check",
    ): "run a verify command with content-fingerprint reuse, flake rerun and preflight",
    ("execution.py", "check-start"): "start a durable check job",
    ("execution.py", "check-status"): "status of a durable check job",
    ("execution.py", "check-supervise"): "internal: supervise a durable check job",
    ("execution.py", "phase-save"): "save a phase receipt",
    ("execution.py", "phase-resume"): "validate phase receipts before resuming",
    ("execution.py", "final-review-scope"): "scope of a shipment's final review",
    ("execution.py", "triage"): "triage review findings into blocking and deferred",
    ("execution.py", "findings-upsert"): "add or update findings in the ledger",
    ("execution.py", "findings-sync"): "render deferred and settled findings files",
    ("execution.py", "repair-status"): "repairs used and escalations per unit and family",
    ("execution.py", "provider-fallback-authorize"): "record a provider or quota fallback approval",
    ("execution.py", "provider-fallback-resolve"): "resolve which fallback applies now",
    ("execution.py", "gate-consolidate"): "batch open gates of one shipment revision into one ask",
    (
        "execution.py",
        "gate-policy",
    ): "decide a gate automatically or ask; open and close pending gates",
    ("execution.py", "amendment-record"): "record an approved scope or owns amendment",
    ("execution.py", "reconcile"): "check unit assumptions against the code at a stage",
    ("execution.py", "reconcile-refresh"): "refresh a unit whose assumptions drifted",
    ("execution.py", "reconcile-resolve"): "record a manual assumption confirmation",
    ("execution.py", "design-assertions"): "design assertions for a unit's review",
    ("execution.py", "validate-ownership"): "check owns overlaps across units",
    ("execution.py", "rolling-wave-init"): "start rolling-wave planning",
    ("execution.py", "reconcile-replay"): "advise on drift after merges",
    ("execution.py", "wave-checkpoint"): "promote the next wave's units to finalized",
    ("execution.py", "metrics"): "structured run metrics",
    ("execution.py", "budget-start"): "start a unit or reviewer time budget",
    ("execution.py", "budget-wait"): "record an external wait inside a budget",
    ("execution.py", "budget-extend"): "extend a budget within policy",
    ("execution.py", "budget-report"): "report ETA or completion for a budget",
    ("execution.py", "budget-steer-plan"): "plan steering messages for overdue workers",
    ("execution.py", "budget-policy"): "decide whether an extension is allowed",
    ("execution.py", "budget-group-summary"): "budget rollup for a review group",
    ("execution.py", "budget-status"): "budget state; --overdue lists overdue units",
    ("execution.py", "budget-sync"): "copy a worker's budget entries into the controller",
    ("execution.py", "budget-assess"): "assess budgets at result time",
    ("execution.py", "budget-capabilities"): "what the current host can do for budgets",
    ("execution.py", "budget-calibrate"): "calibrate estimates from measured durations",
    ("dag.sh", "lint"): "validate dag.json",
    ("dag.sh", "ready"): "raw readiness from dag.json alone",
    ("dag.sh", "list"): "units in a given status",
    ("dag.sh", "fits"): "peers whose purpose fits a unit",
    ("dag.sh", "strays"): "judge a unit's edits outside owns",
    ("dag.sh", "add"): "add a unit and lint",
    ("dag.sh", "refresh-unit"): "patch a unit's spec, owns or depends_on",
    ("dag.sh", "snapshot"): "copy the DAG",
    ("dag.sh", "apply-replan"): "install a reviewed re-planned DAG",
    ("dag.sh", "mark"): "set a unit's status",
    ("dag.sh", "skip"): "skip a unit and its dependents",
    ("dag.sh", "requeue"): "requeue a unit",
    ("dag.sh", "ship-mark"): "set a shipment's status",
    ("dag.sh", "ship-list"): "shipments and their status",
    ("dag.sh", "render"): "text view of the DAG",
    ("dag.sh", "verification"): "verification state per unit",
    ("dag.sh", "summary"): "progress and ETA line for status messages",
    ("integrate.sh", "init"): "create a shipment integration worktree",
    ("integrate.sh", "merge"): "stage a no-ff merge of a unit branch",
    ("integrate.sh", "conclude"): "commit the staged merge",
    ("integrate.sh", "land"): "fast-forward the start branch to the integration tip",
    ("integrate.sh", "abort"): "abort a staged merge",
    ("integrate.sh", "scope"): "changed files outside a unit's owns",
    ("integrate.sh", "cleanup"): "remove a unit worktree and branch",
    ("integrate.sh", "merges"): "merges since a commit",
    ("integrate.sh", "probe"): "create a checkpoint worktree",
    ("integrate.sh", "unprobe"): "remove a checkpoint worktree",
    ("integrate.sh", "publish"): "publish unit refs to a remote",
    ("integrate.sh", "fetch"): "fetch unit refs from a remote",
    ("integrate.sh", "retract"): "delete published unit refs",
    ("integrate.sh", "push"): "push a shipment branch",
}


class ApiIndex:
    """Commands of execution.py, dag.sh and integrate.sh as (script, name, summary) rows."""

    def __init__(self) -> None:
        self.parsers = self._execution_parsers()
        self.rows = [("execution.py", n, self._summary(p)) for n, p in self.parsers.items()]
        for script in ("dag.sh", "integrate.sh"):
            self.rows += [(script, n, a) for n, a in self._shell_usage(script)]

    @staticmethod
    def _execution_parsers() -> dict[str, argparse.ArgumentParser]:
        sys.argv[0] = "execution.py"  # argparse derives the usage prog from it
        top = execution.parser()
        for action in top._actions:
            if isinstance(action, argparse._SubParsersAction):
                return dict(action.choices)
        raise RuntimeError("execution.py parser has no subcommands")

    @staticmethod
    def _summary(sub: argparse.ArgumentParser) -> str:
        parts = []
        for action in sub._actions:
            if isinstance(action, argparse._HelpAction):
                continue
            name = action.option_strings[0] if action.option_strings else action.dest
            parts.append(name if action.required else f"[{name}]")
        return " ".join(parts)

    @staticmethod
    def _shell_usage(script: str) -> list[tuple[str, str]]:
        text = (SCRIPTS / script).read_text()
        block = re.search(r"usage\(\) \{.*?<<'EOF'\n(.*?)\nEOF", text, re.S)
        if block is None:
            raise RuntimeError(f"{script} has no usage heredoc")
        found = (SHELL_USAGE.match(line) for line in block.group(1).splitlines())
        return [(m.group(1), m.group(2)) for m in found if m]

    def listing(self, term: str) -> str:
        needle = term.lower()
        exact = [r for r in self.rows if r[1] == term]
        if exact:
            return "\n\n".join(self._detail(*row) for row in exact)
        out: list[str] = []
        for script in ("execution.py", "dag.sh", "integrate.sh"):
            lines = [
                f"  {n:<22} {self.purpose(s, n)}\n  {'':<22} {a}".rstrip()
                for s, n, a in self.rows
                if s == script and needle in f"{n} {a} {self.purpose(s, n)}".lower()
            ]
            if lines:
                out += [f"{script}:", *lines]
        return "\n".join(out) or f"no command matches {term!r}"

    @staticmethod
    def purpose(script: str, name: str) -> str:
        return PURPOSES.get((script, name), "")

    def _detail(self, script: str, name: str, summary: str) -> str:
        head = f"{script} {name}: {self.purpose(script, name)}"
        if script == "execution.py":
            return f"{head}\n{self.parsers[name].format_help()}"
        return f"{head}\n  {script} {name} {summary}"


class Navigator:
    """Turns one dag.json plus execution.json into the next legal steps."""

    def __init__(self, dag: Path, state: Path) -> None:
        self.store = Store(dag.absolute(), state.absolute())
        quoted = f"--dag {shlex.quote(str(dag))} --state {shlex.quote(str(state))}"
        self.exec = f"python3 {SCRIPTS / 'execution.py'} {quoted}"
        self.dag_cmd = f"bash {SCRIPTS / 'dag.sh'} {shlex.quote(str(dag))}"
        self.steps: list[dict[str, str]] = []

    def add(self, step: str, command: str = "") -> None:
        self.steps.append({"step": step, "command": command})

    def compute(self) -> list[dict[str, str]]:
        dag = cast(dict[str, Any], self.store.dag())
        state = cast(dict[str, Any], self.store.read(dag))
        units = {str(u["id"]): u for u in dag["units"]}
        self._gates(state)
        self._merges_and_groups(units, state)
        ready = cast(dict[str, Any], ready_command(self.store, include_held=True))
        self._ready(ready)
        self._held(ready["held"])
        self._overdue()
        self._shipments(dag, units, state)
        self._wait_or_finish(units, state)
        return self.steps

    def _gates(self, state: dict[str, Any]) -> None:
        gates = state.get("pending_gates") or []
        if gates:
            ids = ", ".join(f"{g['id']} ({g['kind']}: {g.get('unit')})" for g in gates)
            self.add(f"present batched gate: {ids}", "EXEC gate-consolidate --request <file>")
            self.add(
                "close each gate once answered",
                'EXEC gate-policy --request {"op":"close","id":"<id>"}',
            )

    def _merges_and_groups(self, units: dict[str, Any], state: dict[str, Any]) -> None:
        for name, unit in units.items():
            if unit.get("status") == "done":
                self.add(
                    f"unit {name} returned a result: merge it",
                    f"integrate.sh merge, then EXEC record-merge --unit {name}",
                )
        merges = (state.get("merges") or {}).values()
        if any(m.get("review_group") is None for m in merges):
            self.add(
                "merged units have no review group",
                "EXEC group --worktree <integration worktree> --snapshot-path <path>",
            )
        for gid, group in (state.get("groups") or {}).items():
            if group.get("disposition") == "pending":
                self.add(
                    f"review group {gid} waits for its review results",
                    f"EXEC review-result --group {gid} --evidence <file>",
                )

    def _ready(self, ready: dict[str, Any]) -> None:
        for unit in ready["ready"]:
            self.add(
                f"dispatch unit {unit['id']}",
                f"DAG mark {unit['id']} running (after launching its worker)",
            )

    def _held(self, held: list[dict[str, Any]]) -> None:
        for item in held:
            unit, action = item["unit"], item.get("action")
            if action == "wave_checkpoint" and item.get("auto"):
                self.add(
                    f"unit {unit} awaits promotion: run it now",
                    f"EXEC wave-checkpoint --shipment {item['shipment']}",
                )
            elif action == "reconcile_refresh":
                self.add(f"unit {unit} needs a refresh", "EXEC reconcile-refresh --request <file>")
            elif action == "reconcile_resolve":
                self.add(
                    f"unit {unit} needs a semantic check", "EXEC reconcile-resolve --request <file>"
                )
            elif action == "out_of_plan_gate":
                self.add(
                    f"unit {unit} needs paths outside its plan",
                    f'EXEC gate-policy --request {{"gate_kind":"owns_extension","unit":"{unit}"}}',
                )
            else:
                self.add(f"unit {unit} is held ({action or item.get('hold_reason')}): wait")

    def _overdue(self) -> None:
        for item in cast(list[dict[str, Any]], budget_overdue(self.store)["overdue"]):
            who = item.get("unit") or item.get("review_id")
            self.add(
                f"{who} is {item['overrun_seconds']:.0f}s past its budget",
                f"EXEC budget-extend --request <file>, or check the worker ({item['budget_id']})",
            )

    def _shipments(self, dag: dict[str, Any], units: dict[str, Any], state: dict[str, Any]) -> None:
        open_groups = {
            g.get("shipment")
            for g in (state.get("groups") or {}).values()
            if g.get("disposition") == "pending"
        }
        for ship in dag.get("shipments", []):
            members = [u for u in units.values() if u.get("shipment") == ship["id"]]
            if (
                ship.get("status", "pending") not in DONE_SHIPMENTS
                and members
                and all(u.get("status") in FINISHED_UNITS for u in members)
                and ship["id"] not in open_groups
            ):
                self.add(
                    f"shipment {ship['id']} has every unit merged and reviewed: ship it",
                    "follow ship.md; then DAG ship-mark <shipment> <status>",
                )

    def _wait_or_finish(self, units: dict[str, Any], state: dict[str, Any]) -> None:
        stuck = [n for n, u in units.items() if u.get("status") in {"failed", "blocked"}]
        for name in stuck:
            self.add(
                f"unit {name} is {units[name]['status']}: decide retry, requeue or skip",
                f"DAG requeue {name}",
            )
        running = [n for n, u in units.items() if u.get("status") == "running"]
        if running and not self.steps:
            self.add(f"wait for results of {', '.join(running)}")
        if not self.steps and all(u.get("status") in FINISHED_UNITS for u in units.values()):
            self.add("run complete: write the final report", "EXEC summary")


def next_text(nav: Navigator, steps: list[dict[str, str]]) -> str:
    lines = [f"EXEC = {nav.exec}", f"DAG  = {nav.dag_cmd}", ""]
    for s in steps:
        lines.append(f"[ ] {s['step']}" + (f"\n      -> {s['command']}" if s["command"] else ""))
    return "\n".join(lines)


def main() -> int:
    top = argparse.ArgumentParser(description=__doc__)
    sub = top.add_subparsers(dest="command", required=True)
    api = sub.add_parser("api", help="list helper commands, or show one in full")
    api.add_argument("term", nargs="?", default="")
    nxt = sub.add_parser("next", help="print the next legal steps for a run")
    nxt.add_argument("--state", type=Path)
    nxt.add_argument("--dag", type=Path)
    nxt.add_argument("--task-dir", type=Path)
    nxt.add_argument("--json", action="store_true")
    args = top.parse_args()
    if args.command == "api":
        print(ApiIndex().listing(args.term))
        return 0
    dag = args.dag or (args.task_dir / "dag.json" if args.task_dir else None)
    state = args.state or (args.task_dir / "execution.json" if args.task_dir else None)
    if dag is None or state is None:
        top.error("next needs --dag and --state, or --task-dir")
    nav = Navigator(dag, state)
    steps = nav.compute()
    if args.json:
        print(json.dumps({"exec": nav.exec, "dag": nav.dag_cmd, "steps": steps}, indent=2))
    else:
        print(next_text(nav, steps))
    return 0


if __name__ == "__main__":
    sys.exit(main())
