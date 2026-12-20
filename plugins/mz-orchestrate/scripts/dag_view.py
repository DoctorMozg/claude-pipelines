#!/usr/bin/env python3
"""Render dag.json, plus execution.json and state.md when present, as one HTML page."""

from __future__ import annotations

import argparse
import html
import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypedDict, cast
from urllib.parse import quote, urlparse

from dag_view_assets import APP, CSS, FONTS, THEME_RESTORE, THEME_TOGGLE
from dag_view_details import LEVEL, SEVERITY_SOURCE, FileRef, FileStore, MergeInfo, RunDetails
from execution_metrics import compute_eta_summary, compute_progress_metrics

log = logging.getLogger("dag_view")

# dag.json and execution.json are untrusted, schema-loose JSON: Any until checked at use.
Obj = dict[str, Any]

OPEN_STATUSES = ("pending", "running")
FINISHED_STATUSES = ("done", "merged")
SETTLED_STATUSES = ("done", "merged", "skipped")
UNIT_STATUSES = ("pending", "running", "done", "merged", "blocked", "failed", "skipped")
SHIP_STATUSES = (
    "pending",
    "running",
    "done",
    "verified",
    "open",
    "landed",
    "merged",
    "skipped",
    "blocked",
)


STATUS_ORDER = (
    "merged",
    "landed",
    "verified",
    "done",
    "running",
    "open",
    "pending",
    "blocked",
    "failed",
    "skipped",
)

NODE_W, NODE_H, ROW_GAP, LANE_PAD = 190, 58, 8, 12
COL_GAP, HEAD_H, EDGE_PAD = 56, 32, 16
CARD_W, CARD_H, INDENT, CARD_X = 232, 98, 20, 12
DOT, DOT_STEP = 7, 10
CHAR_SANS, CHAR_MONO = 6.6, 7.4
DASH_EDGE = 'stroke-dasharray="5 4"'
DASH_BOX = 'stroke-dasharray="4 3"'


class DagViewError(Exception):
    pass


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def status_class(status: str, known: tuple[str, ...]) -> str:
    return f"st-{status}" if status in known else "st-unknown"


def fmt_hm(seconds: float) -> str:
    """Same shape as `hm` in dag.sh summary: 45m, 1h20m."""
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h{minutes % 60:02d}m"


def fmt_span(seconds: float) -> str:
    whole = int(seconds)
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m {whole % 60:02d}s"
    return f"{whole // 3600}h {whole % 3600 // 60:02d}m"


def safe_link(url: object) -> str | None:
    """Only http(s) URLs may become links; PR titles and URLs come from outside."""
    if not isinstance(url, str):
        return None
    parsed = urlparse(url.strip())
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return url.strip()
    return None


def count_by(items: list[Obj], default: str = "pending") -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        key = str(item.get("status") or default)
        counts[key] = counts.get(key, 0) + 1
    return counts


def read_json(path: Path, what: str) -> Obj:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DagViewError(f"{what} not found: {path}") from None
    except (OSError, json.JSONDecodeError) as error:
        raise DagViewError(f"{what} is not readable JSON ({path}): {error}") from None
    if not isinstance(data, dict):
        raise DagViewError(f"{what} must be a JSON object: {path}")
    return cast(Obj, data)


@dataclass
class Dag:
    raw: Obj
    units: list[Obj]
    shipments: list[Obj]
    waves: dict[str, int] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> Dag:
        raw = read_json(path, "dag")
        units = cls._records(raw, "units", required=True)
        shipments = cls._records(raw, "shipments", required=True)
        if not units:
            raise DagViewError("dag has no units")
        dag = cls(raw, units, shipments)
        dag.waves = dag.open_waves()
        log.info("loaded dag: %d units, %d shipments", len(units), len(shipments))
        return dag

    @staticmethod
    def _records(raw: Obj, key: str, required: bool) -> list[Obj]:
        value = raw.get(key)
        if value is None and not required:
            return []
        if not isinstance(value, list):
            raise DagViewError(f"dag.{key} must be a list")
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                raise DagViewError(f"every entry of dag.{key} needs a string id")
            if item["id"] in seen:
                raise DagViewError(f"duplicate id in dag.{key}: {item['id']}")
            seen.add(item["id"])
        return cast(list[Obj], value)

    @staticmethod
    def status(item: Obj) -> str:
        return str(item.get("status") or "pending")

    def deps(self, unit: Obj) -> list[str]:
        deps = unit.get("depends_on") or []
        return [str(d) for d in deps] if isinstance(deps, list) else []

    def open_waves(self) -> dict[str, int]:
        """Wave of each unfinished unit as in dag.sh summary: 1 + its deepest open dependency."""
        open_units = [u for u in self.units if self.status(u) in OPEN_STATUSES]
        open_ids = {u["id"] for u in open_units}
        levels: dict[str, int] = {}
        while True:
            free = [
                u
                for u in open_units
                if u["id"] not in levels
                and all(d in levels or d not in open_ids for d in self.deps(u))
            ]
            if not free:
                return levels
            fresh = {
                u["id"]: 1 + max((levels.get(d, 0) for d in self.deps(u)), default=0) for u in free
            }
            levels.update(fresh)

    def depths(self) -> dict[str, int]:
        """Plan depth of every unit: longest dependency chain below it, status ignored."""
        depth = {u["id"]: 0 for u in self.units}
        for _ in range(len(self.units)):
            changed = False
            for unit in self.units:
                for dep in self.deps(unit):
                    if dep in depth and depth[dep] + 1 > depth[unit["id"]]:
                        depth[unit["id"]] = depth[dep] + 1
                        changed = True
            if not changed:
                break
        return depth

    def plan_waves(self) -> list[list[Obj]]:
        """Wave 1..N from the dependency graph alone, so the plan looks the same all run long."""
        depth = self.depths()
        waves: list[list[Obj]] = [[] for _ in range(max(depth.values()) + 1)]
        for unit in self.units:
            waves[depth[unit["id"]]].append(unit)
        return waves

    def wave_state(self, members: list[Obj]) -> str:
        states = [self.status(u) for u in members]
        if all(s in SETTLED_STATUSES for s in states):
            return "complete"
        if any(s != "pending" for s in states):
            return "in progress"
        return "not started"

    def current_wave(self) -> int | None:
        """1-based number of the first plan wave that still has unfinished units."""
        for number, members in enumerate(self.plan_waves(), 1):
            if self.wave_state(members) != "complete":
                return number
        return None

    def ship_base(self, ship: Obj) -> tuple[str, str]:
        """Short and full name of the branch a shipment's PR targets."""
        by_id = {s["id"]: s for s in self.shipments}
        parent = ship.get("parent")
        if parent in by_id:
            full = ship.get("base_branch") or by_id[parent].get("branch") or parent
            return str(parent), str(full)
        base = str(ship.get("base_branch") or self.raw.get("start_branch") or "main")
        return base, base

    def tree_order(self) -> list[Obj]:
        """Shipments parent-first, siblings in array order, as `dag.sh ship-list`."""
        ids = {s["id"] for s in self.shipments}
        ordered: list[Obj] = []
        seen: set[str] = set()

        def walk(parent: str | None) -> None:
            for ship in self.shipments:
                ship_parent = ship.get("parent")
                if ship["id"] in seen:
                    continue
                if ship_parent == parent or (parent is None and ship_parent not in ids):
                    seen.add(ship["id"])
                    ordered.append(ship)
                    walk(ship["id"])

        walk(None)
        ordered.extend(s for s in self.shipments if s["id"] not in seen)
        return ordered

    def depth(self, ship: Obj) -> int:
        by_id = {s["id"]: s for s in self.shipments}
        depth, current, hops = 0, ship, 0
        while current.get("parent") in by_id and hops < len(by_id):
            current = by_id[current["parent"]]
            depth += 1
            hops += 1
        return depth


@dataclass(frozen=True)
class Timing:
    spent_seconds: int
    eta_seconds: int
    eta_label: str
    left_waves: int
    basis: str

    @classmethod
    def compute(cls, dag: Dag, deadline_minutes: int, workers: int, now: int) -> Timing:
        """Mirror of `dag.sh summary`: measured durations of finished units win over estimates."""
        info = compute_eta_summary(
            dag.units,
            deadline_minutes=deadline_minutes,
            workers=workers,
            now=now,
        )
        return cls(
            spent_seconds=int(info["spent_seconds"]),
            eta_seconds=int(info["point_seconds"]),
            eta_label=str(info["label"]),
            left_waves=int(info["left_waves"]),
            basis=str(info["basis"]),
        )


def clip(text: str, px: float, char_w: float) -> str:
    """Cut text to what fits in px with an ellipsis; SVG can't measure, so widths are estimated."""
    limit = max(int(px // char_w), 1)
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass
class Lane:
    ship: Obj | None
    depth: int = 0
    top: int = 0
    height: int = 0

    @property
    def key(self) -> str:
        return self.ship["id"] if self.ship else ""


@dataclass
class Layout:
    lanes: list[Lane]
    pos: dict[str, tuple[int, int]]
    col_x: list[int]
    width: int
    height: int


Run = tuple[str, str]


class UnitData(TypedDict):
    title: str
    status: str
    cls: str
    kind: str
    skill: str
    backend: str
    attempts: int
    timing: str
    wave: int
    shipment: str
    deps: list[str]
    dependents: list[str]
    owns: str
    verify: str
    base: str
    head: str
    note: str
    spec: str
    verdict: str | None
    groups: list[str]
    checks: list[str]
    merge: MergeInfo | None
    files: list[FileRef]
    planning_tier: str
    freshness: str | None
    spec_revisions: int
    serialized_behind: list[str]
    budget: Obj | None


class ShipData(TypedDict):
    title: str
    status: str
    cls: str
    pr_label: str
    pr_url: str | None
    base: str
    branch: str
    standalone: str
    diff_lines: int | None
    oversize_reason: str
    landed: str
    note: str
    units: list[str]
    groups: list[str]
    checks: list[str]
    files: list[FileRef]


class WaveData(TypedDict):
    state: str
    cls: str
    current: bool
    units: list[str]


def script_json(data: object) -> str:
    """JSON safe inside <script>: no tag, comment or line-separator characters survive."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for char, code in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026")):
        text = text.replace(char, code)
    return text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


class GraphView:
    """Inline SVG: lanes are shipments in tree order, columns are plan waves, PR cards at left.

    Every unit, card and wave head carries `data-k`, which the page script opens in the panel.
    """

    def __init__(
        self, dag: Dag, runs: dict[str, list[Run]], units_meta: dict[str, UnitData] | None = None
    ) -> None:
        self.dag = dag
        self.runs = runs
        self.units_meta = units_meta or {}

    def layout(self) -> Layout:
        dag = self.dag
        depth = dag.depths()
        known = {s["id"] for s in dag.shipments}
        lanes = [Lane(s, dag.depth(s)) for s in dag.tree_order()]
        if any(u.get("shipment") not in known for u in dag.units):
            lanes.append(Lane(None))
        by_key = {lane.key: lane for lane in lanes}

        slots: dict[tuple[str, int], list[Obj]] = {}
        for unit in dag.units:
            key = unit["shipment"] if unit.get("shipment") in known else ""
            slots.setdefault((str(key), depth[unit["id"]]), []).append(unit)

        gutter = CARD_X * 2 + CARD_W + INDENT * max(lane.depth for lane in lanes)
        columns = max(depth.values()) + 1
        col_x = [gutter + COL_GAP + c * (NODE_W + COL_GAP) for c in range(columns)]

        y = HEAD_H
        for lane in lanes:
            rows = max((len(m) for (k, _c), m in slots.items() if k == lane.key), default=1)
            stack = rows * NODE_H + (rows - 1) * ROW_GAP
            lane.top = y
            lane.height = 2 * LANE_PAD + max(stack, CARD_H if lane.ship else 0)
            y += lane.height

        index = {u["id"]: i for i, u in enumerate(dag.units)}
        pos: dict[str, tuple[int, int]] = {}

        def center(unit: Obj) -> float:
            ys = [pos[d][1] + NODE_H / 2 for d in dag.deps(unit) if d in pos]
            return sum(ys) / len(ys) if ys else float("inf")

        for column in range(columns):
            for lane in lanes:
                members = slots.get((lane.key, column), [])
                for k, unit in enumerate(
                    sorted(members, key=lambda u: (center(u), index[u["id"]]))
                ):
                    pos[unit["id"]] = (
                        col_x[column],
                        by_key[lane.key].top + LANE_PAD + k * (NODE_H + ROW_GAP),
                    )
        return Layout(lanes, pos, col_x, col_x[-1] + NODE_W + EDGE_PAD, y + 4)

    def status_mark(self, right: int, base: int, label: str, cls: str) -> str:
        """Square plus caps word, right-aligned; SVG can't measure, so the width is estimated."""
        width = len(label) * 6.4
        return (
            f'<g class="{cls}"><rect class="p-mark" x="{right - width - 13:.0f}" y="{base - 7}" '
            f'width="7" height="7"/><text class="p-tx" x="{right}" y="{base}" '
            f'text-anchor="end">{esc(label)}</text></g>'
        )

    def dots(self, key: str, x: int, y: int, room: float) -> str:
        """One square per review run, oldest first; overflow keeps the latest runs and a +N."""
        runs = self.runs.get(key, [])
        if not runs:
            return ""
        fit = max(int(room // DOT_STEP), 3)
        out: list[str] = []
        shown = runs
        if len(runs) > fit:
            shown = runs[-(fit - 2) :]
            out.append(
                f'<text class="n-more" x="{x}" y="{y + DOT}">+{len(runs) - len(shown)}</text>'
            )
            x += 2 * DOT_STEP
        for number, (group, status) in enumerate(shown):
            target = f' data-g="{esc(group)}"' if group else ""
            out.append(
                f'<rect class="rv rv-{esc(status)}"{target} x="{x + number * DOT_STEP + 0.5}" '
                f'y="{y + 0.5}" width="{DOT - 1}" height="{DOT - 1}">'
                f"<title>{esc(group or 'verdict')}: {esc(status)}</title></rect>"
            )
        return "".join(out)

    def card(self, ship: Obj, x: int, y: int) -> str:
        dag = self.dag
        status = dag.status(ship)
        number = ship.get("pr_number")
        local = dag.raw.get("delivery") == "local"
        short, full = dag.ship_base(ship)
        head = (
            f"PR #{number}" if number is not None else ("Local landing" if local else "Planned PR")
        )
        target = f"→ {short}"
        if number is None and ship.get("landed"):
            target += f"  {str(ship['landed'])[:7]}"
        diff = f"{ship['diff_lines']} lines" if ship.get("diff_lines") is not None else ""
        head_svg = f'<text class="c-head" x="{x + 12}" y="{y + 22}">{esc(head)}</text>'
        url = safe_link(ship.get("pr_url")) if number is not None else None
        if url:
            head_svg = f'<a href="{esc(url)}" rel="noopener noreferrer">{head_svg}</a>'
        ship_class = status_class(status, SHIP_STATUSES)
        inner = CARD_W - 24
        diff_w = len(diff) * 6 + 8
        tip = f"{head}: {ship['id']} {ship.get('title', '')}; base {full}; {status}"
        return (
            f'<g data-k="s:{esc(ship["id"])}" tabindex="0" role="button" '
            f'aria-label="Shipment {esc(ship["id"])}, {esc(status)}"><title>{esc(tip)}</title>'
            f'<rect class="c-box{"" if number is not None else " planned"}" x="{x}" y="{y}" '
            f'width="{CARD_W}" height="{CARD_H}" rx="2"/>'
            f"{head_svg}"
            f"{self.status_mark(x + CARD_W - 12, y + 22, status, ship_class)}"
            f'<text class="mono" x="{x + 12}" y="{y + 41}">'
            f"{esc(clip(ship['id'], inner, CHAR_MONO))}</text>"
            f'<text class="dim" x="{x + 12}" y="{y + 57}">'
            f"{esc(clip(str(ship.get('title') or ''), inner, CHAR_SANS))}</text>"
            f'<text class="mono dim" x="{x + 12}" y="{y + 74}" style="font-size:11px">'
            f"{esc(clip(target, inner - diff_w, 6.8))}</text>"
            f'<text class="dim" x="{x + CARD_W - 12}" y="{y + 74}" text-anchor="end" '
            f'style="font-size:11px">{esc(diff)}</text>'
            f"{self.dots('s:' + ship['id'], x + 12, y + 84, inner)}</g>"
        )

    def node(self, unit: Obj, x: int, y: int) -> str:
        dag = self.dag
        status = dag.status(unit)
        kind = str(unit.get("kind") or "")
        meta = self.units_meta.get(str(unit["id"]))
        tier = str(unit.get("planning_tier") or "finalized")
        freshness = meta["freshness"] if meta is not None else None
        u_budget = meta["budget"] if meta is not None else None
        badge_label = ""
        if status not in ("merged", "skipped") and freshness in (
            "needs_refresh",
            "needs_check",
            "blocked",
        ):
            badge_label = {"needs_refresh": "refresh", "needs_check": "check", "blocked": "drift"}[
                freshness
            ]
        elif tier in ("partial", "preliminary"):
            badge_label = "prelim" if tier == "preliminary" else "partial"
        elif (
            status not in ("merged", "skipped")
            and isinstance(u_budget, dict)
            and u_budget.get("badge") in ("overdue", "paused")
        ):
            badge_label = str(u_budget["badge"])
        elif kind in ("review", "context"):
            badge_label = kind
        tag = ""
        title_px = NODE_W - 22
        id_px = NODE_W - 22 - (len(status) * 6.4 + 8)
        if badge_label:
            width = len(badge_label) * 5 + 10
            title_px -= width + 4
            tag = (
                f'<rect class="n-kind" x="{x + NODE_W - 8 - width}" y="{y + 24}" width="{width}" '
                f'height="15" rx="1"/><text class="n-kind-t" '
                f'x="{x + NODE_W - 8 - width / 2:.0f}" '
                f'y="{y + 35}" text-anchor="middle">{esc(badge_label)}</text>'
            )
        attempts = unit.get("attempts")
        tries = ""
        room = NODE_W - 22
        if isinstance(attempts, int) and not isinstance(attempts, bool) and attempts > 1:
            tries = (
                f'<text class="n-more" x="{x + NODE_W - 8}" y="{y + NODE_H - 7}" '
                f'text-anchor="end">try {attempts}</text>'
            )
            room -= 44
        extra_cls = " tier-unfinalized" if tier in ("partial", "preliminary") else ""
        tip = f"{unit['id']}: {unit.get('title', '')} [{status}]"
        if tier != "finalized":
            tip += f" ({tier})"
        if freshness and freshness != "current":
            tip += f" [freshness: {freshness}]"
        if isinstance(u_budget, dict) and u_budget.get("status"):
            tip += f" [budget: {u_budget['status']}]"
        cls_name = f"node {status_class(status, UNIT_STATUSES)}{extra_cls}"
        return (
            f'<g class="{cls_name}" data-k="u:{esc(unit["id"])}" '
            f'tabindex="0" role="button" aria-label="Unit {esc(unit["id"])}, {esc(status)}">'
            f"<title>{esc(tip)}</title>"
            f'<rect class="n-base" x="{x}" y="{y}" width="{NODE_W}" height="{NODE_H}" rx="2"/>'
            f'<rect class="n-bar" x="{x}" y="{y}" width="3" height="{NODE_H}"/>'
            f'<text class="n-id" x="{x + 14}" y="{y + 19}">'
            f"{esc(clip(unit['id'], id_px, CHAR_MONO))}</text>"
            f'<text class="n-st" x="{x + NODE_W - 8}" y="{y + 18}" text-anchor="end">'
            f"{esc(status)}</text>"
            f"{tag}"
            f'<text class="n-title" x="{x + 14}" y="{y + 35}">'
            f"{esc(clip(str(unit.get('title') or ''), title_px, CHAR_SANS))}</text>"
            f"{self.dots('u:' + unit['id'], x + 14, y + NODE_H - 15, room)}{tries}</g>"
        )

    def edges(self, lay: Layout) -> list[str]:
        by_id = {u["id"]: u for u in self.dag.units}
        out = []
        for unit in self.dag.units:
            for dep_id in self.dag.deps(unit):
                if dep_id not in lay.pos:
                    continue
                x1, top1 = lay.pos[dep_id]
                x2, top2 = lay.pos[unit["id"]]
                x1, y1, y2 = x1 + NODE_W, top1 + NODE_H // 2, top2 + NODE_H // 2
                cross = by_id[dep_id].get("shipment") != unit.get("shipment")
                bend = max((x2 - x1) // 2, 24)
                out.append(
                    f'<path class="edge{" cross" if cross else ""}" marker-end="url(#arrow)" '
                    f'data-a="{esc(dep_id)}" data-b="{esc(unit["id"])}" '
                    f'd="M{x1} {y1} C{x1 + bend} {y1} {x2 - bend - 2} {y2} {x2 - 2} {y2}"/>'
                )
        return out

    def gutter(self, lay: Layout) -> list[str]:
        cards: dict[str, tuple[int, int]] = {}
        out = []
        for lane in lay.lanes:
            if lane.ship is None:
                out.append(
                    f'<text class="dim" x="{CARD_X}" y="{lane.top + 24}">(no shipment)</text>'
                )
                continue
            cards[lane.key] = (CARD_X + lane.depth * INDENT, lane.top + LANE_PAD)
            out.append(self.card(lane.ship, *cards[lane.key]))
        for lane in lay.lanes:
            parent = lane.ship.get("parent") if lane.ship else None
            if parent not in cards:
                continue
            px, py = cards[parent]
            cx, cy = cards[lane.key]
            trunk, mid = px + 10, cy + CARD_H // 2
            out.append(
                f'<path class="stack-link" d="M{trunk} {py + CARD_H} V{mid - 8} '
                f'Q{trunk} {mid} {trunk + 8} {mid} H{cx}"/>'
            )
        return out

    def render(self) -> str:
        lay = self.layout()
        out = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{lay.width}" height="{lay.height}" '
            f'viewBox="0 0 {lay.width} {lay.height}" role="group" '
            'aria-label="Plan waves by shipment, with pull request cards">',
            '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" '
            'markerUnits="userSpaceOnUse" markerWidth="8" markerHeight="8" orient="auto">'
            '<path class="arrow" d="M0 1L10 5L0 9z"/>'
            "</marker></defs>",
        ]
        current = self.dag.current_wave()
        for number, x in enumerate(lay.col_x, 1):
            if number == current:
                out.append(
                    f'<rect class="col-band" x="{x - COL_GAP // 2}" y="0" '
                    f'width="{NODE_W + COL_GAP}" height="{lay.height}"/>'
                )
        out.extend(
            f'<line class="lane-rule" x1="0" y1="{lane.top}" x2="{lay.width}" y2="{lane.top}"/>'
            for lane in lay.lanes
        )
        for number, x in enumerate(lay.col_x, 1):
            head = f'<text class="col-head" x="{x}" y="20">Wave {number}</text>'
            if number == current:
                pin = f'<rect class="col-pin" x="{x - 14}" y="13" width="7" height="7"/>'
                head = f'<g class="now">{pin}{head}</g>'
            out.append(
                f'<line class="grid" x1="{x - COL_GAP // 2}" y1="{HEAD_H - 8}" '
                f'x2="{x - COL_GAP // 2}" y2="{lay.height}"/>'
                f'<g class="wave-k" data-k="w:{number}" tabindex="0" role="button" '
                f'aria-label="Wave {number}"><rect x="{x - 16}" y="4" width="{NODE_W}" '
                f'height="{HEAD_H - 8}" fill="transparent"/>{head}</g>'
            )
        out.extend(self.gutter(lay))
        out.extend(self.edges(lay))
        for unit in self.dag.units:
            out.append(self.node(unit, *lay.pos[unit["id"]]))
        out.append("</svg>")
        return "".join(out)

    def key(self) -> str:
        def swatch(status: str, label: str) -> str:
            return f'<span class="pin st-{status}">{esc(label)}</span>'

        def run(status: str, label: str) -> str:
            return f'<span><span class="runs"><i class="rv-{status}"></i></span>{esc(label)}</span>'

        def line(extra: str) -> str:
            return (
                '<svg width="28" height="8"><line x1="0" y1="4" x2="28" y2="4" '
                f'stroke="currentColor" stroke-width="1.5" {extra}/></svg>'
            )

        def box(extra: str) -> str:
            return (
                '<svg width="20" height="12"><rect x="1" y="1" width="18" height="10" rx="2" '
                f'fill="none" stroke="currentColor" {extra}/></svg>'
            )

        return (
            '<div class="key">'
            + swatch("merged", "merged or done")
            + swatch("running", "running")
            + swatch("pending", "pending")
            + swatch("blocked", "blocked")
            + swatch("failed", "failed")
            + swatch("skipped", "skipped")
            + f"<span>{line('')}same shipment</span>"
            + f"<span>{line(DASH_EDGE)}across shipments</span>"
            + f"<span>{box('')}open PR</span>"
            + f"<span>{box(DASH_BOX)}planned PR</span>"
            + "</div>"
            + '<div class="key" style="margin-top:8px">'
            + "<span>Review runs:</span>"
            + run("passed", "passed")
            + run("failed", "failed")
            + run("unavailable", "unavailable")
            + run("pending", "pending")
            + "</div>"
        )


class PageRenderer:
    def __init__(
        self,
        dag: Dag,
        details: RunDetails,
        state: Obj,
        timing: Timing,
        files_dir: str,
        metrics: Obj | None = None,
    ) -> None:
        self.dag = dag
        self.details = details
        self.state = state
        self.timing = timing
        self.files_dir = files_dir
        self.metrics = metrics or {}

    def progress(self, items: list[Obj], known: tuple[str, ...]) -> str:
        counts = count_by(items)
        keys = sorted(
            counts,
            key=lambda s: (STATUS_ORDER.index(s) if s in STATUS_ORDER else len(STATUS_ORDER), s),
        )
        bar = "".join(
            f'<span class="seg {status_class(s, known)}" style="flex:{counts[s]}" '
            f'title="{counts[s]} {esc(s)}"></span>'
            for s in keys
        )
        legend = "".join(
            f'<li><i class="dot {status_class(s, known)}"></i>{counts[s]} {esc(s)}</li>'
            for s in keys
        )
        return f'<div class="bar">{bar}</div><ul class="legend">{legend}</ul>'

    def review_stat(self) -> str:
        """Run-wide review tally; it opens the run panel, which lists every run and check."""
        groups = list(self.details.groups.values())
        if not groups and not self.details.checks:
            return ""
        passed = sum(1 for g in groups if g["status"] == "passed")
        counts: dict[str, int] = {}
        for group in groups:
            counts[group["status"]] = counts.get(group["status"], 0) + 1
        bar = "".join(
            f'<span class="seg rv-{esc(s)}" style="flex:{n}" title="{n} {esc(s)}"></span>'
            for s, n in sorted(counts.items())
        )
        legend = "".join(
            f'<li><span class="runs"><i class="rv-{esc(s)}"></i></span>{n} {esc(s)}</li>'
            for s, n in sorted(counts.items())
        )
        failed_checks = sum(1 for c in self.details.checks.values() if not c["ok"])
        checks = f"{len(self.details.checks)} checks, {failed_checks} failed"
        return (
            '<button class="stat" type="button" data-k="r:">'
            '<span class="k">Reviews and checks</span>'
            f"<b>{passed} of {len(groups)} passed</b>"
            f'<span class="bar">{bar}</span><ul class="legend">{legend}</ul>'
            f'<span class="sub">{esc(checks)}; open for every run</span></button>'
        )

    def focus_stat(self) -> str:
        if not self.details.execution or not self.metrics:
            return ""
        m = self.metrics
        clean = m.get("accepted_clean", 0)
        deferred = m.get("accepted_deferred", 0)
        rounds = m.get("review_rounds", 0)
        fp = m.get("first_pass", 0)
        rep = m.get("repeats", 0)
        blk = m.get("open_blockers", 0)
        auto_d = m.get("auto_deferrals", 0)
        own_d = m.get("owner_deferrals", 0)
        reop = m.get("reopened", 0)
        v_raw = m.get("verification")
        w_raw = m.get("waiting")
        v: Obj = v_raw if isinstance(v_raw, dict) else {}
        w: Obj = w_raw if isinstance(w_raw, dict) else {}
        saved = v.get("time_saved_label", "0s")
        hits = v.get("cache_hits", 0)
        w_units = w.get("units_waiting", 0)
        gates_raw = w.get("awaiting_gates")
        w_gates = len(gates_raw) if isinstance(gates_raw, list) else 0
        return (
            '<div class="stat"><span class="k">Shipment focus</span>'
            f"<b>{clean} clean · {deferred} deferred</b>"
            f'<span class="sub">{rounds} rounds ({fp} first-pass, {rep} repeats) · '
            f"{blk} blockers</span>"
            f'<span class="sub">{auto_d} auto / {own_d} owner deferred · {reop} reopened</span>'
            f'<span class="sub">cache {hits} hits (saved {esc(saved)}) · '
            f"waiting {w_units}u / {w_gates}g</span></div>"
        )

    def adaptive_stat(self) -> str:
        ad_raw = self.metrics.get("adaptive")
        ad: Obj = ad_raw if isinstance(ad_raw, dict) else {}
        tiers_raw = ad.get("planning_tiers")
        tiers: Obj = tiers_raw if isinstance(tiers_raw, dict) else {}
        has_tiers = (
            int(tiers.get("partial", 0) or 0) > 0 or int(tiers.get("preliminary", 0) or 0) > 0
        )
        if not ad.get("instrumented") and not has_tiers:
            return ""
        fr_raw = ad.get("freshness")
        fr: Obj = fr_raw if isinstance(fr_raw, dict) else {}
        ref_raw = ad.get("refresh")
        ref: Obj = ref_raw if isinstance(ref_raw, dict) else {}
        amd_raw = ad.get("amendments_by_cause")
        amd: Obj = amd_raw if isinstance(amd_raw, dict) else {}
        adv_raw = ad.get("advisories")
        adv_cnt = (
            sum(
                1
                for item in adv_raw
                if isinstance(item, dict) and item.get("intervention_ready") is not False
            )
            if isinstance(adv_raw, list)
            else 0
        )
        ref_cnt = ref.get("count", 0)
        amd_cnt = amd.get("total", 0)
        fin_c = tiers.get("finalized", 0)
        part_c = tiers.get("partial", 0)
        pre_c = tiers.get("preliminary", 0)
        return (
            '<div class="stat"><span class="k">Adaptive &amp; drift</span>'
            f"<b>{esc(ref_cnt)} refreshed · {esc(amd_cnt)} amended</b>"
            f'<span class="sub">fresh {fr.get("current", 0)} ok / '
            f"{fr.get('needs_check', 0)} check / {fr.get('needs_refresh', 0)} refresh / "
            f"{fr.get('blocked', 0)} blocked</span>"
            f'<span class="sub">waves {fin_c} finalized · {part_c} partial · '
            f"{pre_c} preliminary</span>"
            f'<span class="sub">{adv_cnt} active '
            f"advisor{'y' if adv_cnt == 1 else 'ies'}</span></div>"
        )

    def budget_stat(self) -> str:
        b_raw = self.metrics.get("budgets")
        b: Obj = b_raw if isinstance(b_raw, dict) else {}
        if not b.get("instrumented"):
            return ""
        tot_raw = b.get("totals")
        tot: Obj = tot_raw if isinstance(tot_raw, dict) else {}
        crit_raw = b.get("critical_path")
        crit: Obj = crit_raw if isinstance(crit_raw, dict) else {}
        act_c = int(tot.get("active_count", 0) or 0)
        pau_c = int(tot.get("paused_count", 0) or 0)
        ovd_c = int(tot.get("overdue_count", 0) or 0)
        comp_ovd_c = int(tot.get("completed_overrun_count", 0) or 0)
        act_over_s = float(tot.get("active_overrun_seconds") or 0.0)
        comp_over_s = float(tot.get("completed_overrun_seconds") or 0.0)
        over_s = float(tot.get("total_overrun_seconds") or 0.0)
        if ovd_c > 0:
            ovd_txt = f"{ovd_c} overdue (+{esc(fmt_hm(act_over_s or over_s))})"
            if comp_ovd_c > 0 and comp_over_s > 0:
                ovd_txt += f" · {comp_ovd_c} done (+{esc(fmt_hm(comp_over_s))})"
        elif comp_ovd_c > 0 or over_s > 0:
            done_lbl = f"{comp_ovd_c} done " if comp_ovd_c > 0 else "done "
            ovd_txt = f"0 overdue ({done_lbl}+{esc(fmt_hm(comp_over_s or over_s))})"
        else:
            ovd_txt = "0 overdue"
        wait_s = float(tot.get("total_wait_seconds") or 0.0)
        ext_s = float(tot.get("total_extension_seconds") or 0.0)
        ext_c = tot.get("extensions_granted_count", 0)
        deliv_tot = tot.get("deliveries_total", 0)
        ch_raw = tot.get("deliveries_by_channel")
        ch_map: Obj = ch_raw if isinstance(ch_raw, dict) else {}
        ch_txt = ", ".join(f"{k}:{v}" for k, v in sorted(ch_map.items())) if ch_map else "none"
        crit_lbl = str(crit.get("eta_label") or "0m")
        path_raw = crit.get("path_units")
        path_list = [str(p) for p in path_raw] if isinstance(path_raw, list) else []
        path_txt = " → ".join(path_list) if path_list else "none"
        return (
            '<button class="stat" type="button" data-k="r:">'
            '<span class="k">Time budgets</span>'
            f"<b>crit-ETA {esc(crit_lbl)}</b>"
            f'<span class="sub">{act_c} active · {pau_c} paused · {ovd_txt}</span>'
            f'<span class="sub">waits {esc(fmt_hm(wait_s))} · '
            f"extensions +{esc(fmt_hm(ext_s))} ({ext_c})</span>"
            f'<span class="sub">deliveries {deliv_tot} ({esc(ch_txt)}) · '
            f"path {esc(path_txt)}</span></button>"
        )

    def header(self) -> str:
        dag, t = self.dag, self.timing
        units, ships = dag.units, dag.shipments
        meta = [
            f"<span>delivery <b>{esc(dag.raw.get('delivery', 'unknown'))}</b></span>",
            f'<span>project <b class="mono">{esc(dag.raw.get("project", ""))}</b></span>',
        ]
        for key in ("status", "phase"):
            if key in self.state:
                meta.append(f"<span>{esc(key)}: <b>{esc(self.state[key])}</b></span>")
        for role, target in self.state.get("providers", {}).items():
            meta.append(f'<span>{esc(role)} <b class="mono">{esc(target)}</b></span>')
        total_waves = len(dag.plan_waves())
        current = dag.current_wave()
        position = (
            f"wave {current} of {total_waves}" if current else f"all {total_waves} waves complete"
        )
        left = "nothing left to run" if t.left_waves == 0 else f"about {t.eta_label}"
        remaining = f"{t.left_waves} wave{'' if t.left_waves == 1 else 's'} left"
        settled = sum(1 for u in units if dag.status(u) in SETTLED_STATUSES)
        shipped = sum(1 for s in ships if dag.status(s) in ("merged", "landed"))
        return (
            f'<div class="top"><h1>{esc(dag.raw.get("task", "unnamed task"))}</h1>'
            '<button class="theme" type="button" hidden>Dark theme</button></div>'
            f'<div class="meta">{"".join(meta)}</div>'
            '<div class="stats">'
            f'<div class="stat"><span class="k">Time left</span><b>{esc(left)}</b>'
            f'<span class="sub">{esc(position)}</span>'
            f'<span class="sub">{esc(remaining)} to run; {esc(t.basis)}</span></div>'
            f'<div class="stat"><span class="k">Time spent</span>'
            f"<b>{esc(fmt_hm(t.spent_seconds))}</b>"
            '<span class="sub">measured unit time</span></div>'
            f'<div class="stat"><span class="k">Units</span><b>{settled} of {len(units)}</b>'
            f"{self.progress(units, UNIT_STATUSES)}</div>"
            f'<div class="stat"><span class="k">Shipments</span><b>{shipped} of {len(ships)}</b>'
            f"{self.progress(ships, SHIP_STATUSES)}</div>"
            f"{self.review_stat()}"
            f"{self.focus_stat()}"
            f"{self.adaptive_stat()}"
            f"{self.budget_stat()}"
            "</div>"
        )

    def pr_label(self, ship: Obj) -> str:
        number, (short, _full) = ship.get("pr_number"), self.dag.ship_base(ship)
        if number is not None:
            return f"PR #{number} → {short}"
        what = "Local landing" if self.dag.raw.get("delivery") == "local" else "Planned PR"
        return f"{what} → {short}"

    def timing_cell(self, unit: Obj) -> str:
        estimate = unit.get("estimate_minutes")
        est = (
            f"{estimate:g}m"
            if isinstance(estimate, int | float) and not isinstance(estimate, bool)
            else "?"
        )
        started, ended = unit.get("started_at"), unit.get("ended_at")
        if isinstance(started, int | float) and isinstance(ended, int | float):
            return f"{est} / {fmt_span(ended - started)}"
        if isinstance(started, int | float) and self.dag.status(unit) == "running":
            return f"{est} / {fmt_span(max(time.time() - started, 0))}…"
        return f"{est} / -"

    def unit_data(self, unit: Obj, wave: int, dependents: list[str]) -> UnitData:
        details, uid = self.details, unit["id"]
        status = self.dag.status(unit)
        owns = unit.get("owns") or []
        files = details.unit_files(uid)
        attempts = unit.get("attempts")
        tier = str(unit.get("planning_tier") or "finalized")
        rec_raw = self.details.execution.get("reconcile")
        rec: Obj = rec_raw if isinstance(rec_raw, dict) else {}
        rec_units = rec.get("units")
        u_rec: Obj = (
            rec_units[uid]
            if isinstance(rec_units, dict) and isinstance(rec_units.get(uid), dict)
            else {}
        )
        freshness_val = u_rec.get("freshness")
        freshness = str(freshness_val) if isinstance(freshness_val, str) else None
        ser_raw = u_rec.get("serialized_behind")
        serialized = [str(s) for s in ser_raw] if isinstance(ser_raw, list) else []
        spec_hist = rec.get("spec_history")
        u_hist: Obj = (
            spec_hist[uid]
            if isinstance(spec_hist, dict) and isinstance(spec_hist.get(uid), dict)
            else {}
        )
        revs_raw = u_hist.get("revisions")
        spec_revisions = len(revs_raw) if isinstance(revs_raw, list) else 0
        b_all = self.metrics.get("budgets")
        b_units = b_all.get("units") if isinstance(b_all, dict) else None
        ub: Obj | None = (
            b_units.get(uid)
            if isinstance(b_units, dict) and isinstance(b_units.get(uid), dict)
            else None
        )
        unit_budget_panel: Obj | None = None
        if ub is not None:
            ub_st = str(ub.get("status") or "active")
            is_ovd = bool(ub.get("is_overdue"))
            over_s = float(ub.get("overrun_seconds") or 0.0)
            rem_s = float(ub.get("remaining_seconds") or 0.0)
            act_s = float(ub.get("active_seconds") or 0.0)
            wall_s = float(ub.get("wall_seconds") or 0.0)
            wait_s = float(ub.get("wait_seconds") or 0.0)
            ver_s = float(ub.get("verification_seconds") or 0.0)
            base_s = float(ub.get("base_target_seconds") or 0.0)
            ext_s = float(ub.get("extension_seconds") or 0.0)
            eff_s = float(ub.get("effective_target_seconds") or 0.0)
            ext_cnt = int(ub.get("extensions_count") or 0)
            ch_map = ub.get("deliveries_by_channel")
            ch_str = (
                ", ".join(f"{k}:{v}" for k, v in sorted(ch_map.items()))
                if isinstance(ch_map, dict) and ch_map
                else "none"
            )
            w_eta = ub.get("worker_eta_seconds")
            st_display = (
                f"{ub_st} (overdue +{fmt_span(over_s)})"
                if is_ovd
                else f"{ub_st} ({fmt_span(rem_s)} remaining)"
            )
            badge = "paused" if ub_st == "paused" else ("overdue" if is_ovd else "")
            unit_budget_panel = {
                "badge": badge,
                "status": st_display,
                "target": (
                    f"{fmt_hm(eff_s)} (base {fmt_hm(base_s)} + ext {fmt_hm(ext_s)})"
                    if ext_s > 0
                    else fmt_hm(base_s)
                ),
                "durations": (
                    f"active {fmt_span(act_s)} · wall {fmt_span(wall_s)} · verify {fmt_span(ver_s)}"
                ),
                "waits": f"{fmt_span(wait_s)} excluded" if wait_s > 0 else "0s",
                "extensions": f"+{fmt_hm(ext_s)} ({ext_cnt})" if ext_cnt > 0 else "none",
                "deliveries": f"{ub.get('reminders_delivered', 0)} ({ch_str})",
                "eta": fmt_span(float(w_eta)) if isinstance(w_eta, int | float) else "",
            }
        return {
            "title": str(unit.get("title") or ""),
            "status": status,
            "cls": status_class(status, UNIT_STATUSES),
            "kind": str(unit.get("kind") or ""),
            "skill": str(unit.get("skill") or ""),
            "backend": str(unit.get("backend_used") or unit.get("backend") or "auto"),
            "attempts": attempts if isinstance(attempts, int) else 0,
            "timing": self.timing_cell(unit),
            "wave": wave,
            "shipment": str(unit.get("shipment") or ""),
            "deps": self.dag.deps(unit),
            "dependents": dependents,
            "owns": ", ".join(str(o) for o in owns) if isinstance(owns, list) else str(owns),
            "verify": str(unit.get("verify") or ""),
            "base": str(unit.get("base_commit") or ""),
            "head": str(unit.get("head_commit") or ""),
            "note": str(unit.get("note") or ""),
            "spec": str(unit.get("spec") or ""),
            "verdict": details.unit_verdict(files) if unit.get("kind") == "review" else None,
            "groups": details.unit_groups(uid),
            "checks": details.unit_checks(uid),
            "merge": details.merge(uid),
            "files": files,
            "planning_tier": tier,
            "freshness": freshness,
            "spec_revisions": spec_revisions,
            "serialized_behind": serialized,
            "budget": unit_budget_panel,
        }

    def ship_data(self, ship: Obj) -> ShipData:
        details, sid = self.details, ship["id"]
        status = self.dag.status(ship)
        _short, full = self.dag.ship_base(ship)
        diff = ship.get("diff_lines")
        return {
            "title": str(ship.get("title") or ""),
            "status": status,
            "cls": status_class(status, SHIP_STATUSES),
            "pr_label": self.pr_label(ship),
            "pr_url": safe_link(ship.get("pr_url")) if ship.get("pr_number") is not None else None,
            "base": full,
            "branch": str(ship.get("branch") or ""),
            "standalone": str(ship.get("standalone") or "not stated"),
            "diff_lines": diff if isinstance(diff, int) else None,
            "oversize_reason": str(ship.get("oversize_reason") or ""),
            "landed": str(ship.get("landed") or ""),
            "note": str(ship.get("note") or ""),
            "units": [u["id"] for u in self.dag.units if u.get("shipment") == sid],
            "groups": details.ship_groups(sid),
            "checks": details.ship_checks(sid),
            "files": details.ship_files(sid),
        }

    def data(self) -> tuple[Obj, dict[str, list[Run]]]:
        """Panel data for the page script, plus the review runs each graph element shows."""
        dag, details = self.dag, self.details
        depth = dag.depths()
        dependents: dict[str, list[str]] = {u["id"]: [] for u in dag.units}
        for unit in dag.units:
            for dep in dag.deps(unit):
                if dep in dependents:
                    dependents[dep].append(unit["id"])
        units = {
            u["id"]: self.unit_data(u, depth[u["id"]] + 1, dependents[u["id"]]) for u in dag.units
        }
        ships = {s["id"]: self.ship_data(s) for s in dag.tree_order()}
        current = dag.current_wave()
        waves: list[WaveData] = []
        for number, members in enumerate(dag.plan_waves(), 1):
            state = dag.wave_state(members)
            waves.append(
                {
                    "state": state,
                    "cls": {"complete": "st-merged", "in progress": "st-running"}.get(
                        state, "st-pending"
                    ),
                    "current": number == current,
                    "units": [u["id"] for u in members],
                }
            )

        def statuses(ids: list[str]) -> list[Run]:
            return [(g, details.groups[g]["status"]) for g in ids]

        runs: dict[str, list[Run]] = {}
        for uid, record in units.items():
            verdict = record["verdict"]
            own: list[Run] = [("", "passed" if verdict == "PASS" else "failed")] if verdict else []
            runs[f"u:{uid}"] = statuses(record["groups"]) or own
        for sid, ship in ships.items():
            runs[f"s:{sid}"] = statuses(ship["groups"])
        data: Obj = {
            "task": str(dag.raw.get("task") or "unnamed task"),
            "filesDir": self.files_dir,
            "units": units,
            "ships": ships,
            "waves": waves,
            "groups": details.groups,
            "checks": details.checks,
            "metrics": self.metrics,
            "severity": SEVERITY_SOURCE,
            "levels": LEVEL,
        }
        return data, runs

    def render(self) -> str:
        dag = self.dag
        data, runs = self.data()
        graph = GraphView(dag, runs, cast(dict[str, UnitData], data["units"]))
        title = f"DAG {dag.raw.get('task', '')}".strip()
        coord = f"{len(dag.units)} units / {len(dag.shipments)} shipments"
        sources = "dag.json" + (", execution.json" if self.details.execution else "")
        return (
            '<!doctype html><html lang="en" data-theme="auto"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{esc(title)}</title>{FONTS}<style>{CSS}</style>{THEME_RESTORE}</head>\n"
            f'<body><main class="page">{self.header()}'
            '<h2>Graph</h2><div class="tools">'
            '<input id="find" type="search" placeholder="Find a unit" aria-label="Find a unit">'
            '<span class="hint">Click a unit, shipment card or wave for its details, '
            "review runs and findings; click a review square to jump to that run.</span></div>"
            f'<figure class="frame" data-coord="{esc(coord)}">'
            f'<div class="graph">{graph.render()}</div></figure>{graph.key()}'
            f"<footer>Generated {esc(time.strftime('%Y-%m-%d %H:%M:%S'))}. Source: {sources}. "
            f"File texts load on demand from {esc(self.files_dir)}/ next to this page.</footer>"
            "</main>"
            '<aside id="panel" class="panel" aria-label="Details"><div class="p-head">'
            '<div class="p-row"><div class="p-head-body"></div>'
            '<button class="btn p-close" type="button" aria-label="Close details">Close</button>'
            '</div></div><div class="p-body"></div></aside>'
            f'<script type="application/json" id="dag-data">{script_json(data)}</script>'
            f"<script>{APP}</script>{THEME_TOGGLE}</body></html>\n"
        )


def read_state(path: Path | None) -> Obj:
    """Pull `Status`, `Phase` and the `## Providers` role lines from state.md."""
    if path is None:
        return {}
    if not path.exists():
        log.info("state file not found, skipping: %s", path)
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    found: Obj = {}
    for line in lines[:40]:
        match = re.match(r"^(Status|Phase):\s*(.+?)\s*$", line)
        if match and match.group(1).lower() not in found:
            found[match.group(1).lower()] = match.group(2)
    providers: dict[str, str] = {}
    in_section = False
    for line in lines:
        if line.startswith("## "):
            in_section = line.strip() == "## Providers"
            continue
        match = re.match(r"^- ([\w.-]+):\s*(.+?)\s*$", line) if in_section else None
        if match:
            providers[match.group(1)] = match.group(2)
    if providers:
        found["providers"] = providers
    return found


def read_execution(path: Path | None) -> Obj | None:
    if path is None:
        return None
    if not path.exists():
        log.info("execution file not found, skipping: %s", path)
        return None
    return read_json(path, "execution")


@dataclass(frozen=True)
class PageRequest:
    dag: Path
    execution: Path | None
    state: Path | None
    out: Path
    unit_deadline: int
    workers: int


def build_page(request: PageRequest) -> str:
    """Render the page; file texts go to `<out stem>.files/` beside it, loaded on demand."""
    dag = Dag.load(request.dag)
    execution = read_execution(request.execution)
    now_ts = int(time.time())
    timing = Timing.compute(dag, request.unit_deadline, request.workers, now_ts)
    state_text = (
        request.state.read_text(encoding="utf-8")
        if request.state is not None and request.state.is_file()
        else ""
    )
    metrics = cast(
        Obj,
        compute_progress_metrics(
            dag.raw,
            execution,
            state_text=state_text,
            deadline_minutes=request.unit_deadline,
            workers=request.workers,
            now=now_ts,
        ),
    )
    folder = request.out.parent / f"{request.out.stem}.files"
    store = FileStore(request.dag.parent, folder)
    details = RunDetails(dag.units, dag.shipments, execution, store)
    page = PageRenderer(
        dag, details, read_state(request.state), timing, quote(folder.name), metrics=metrics
    )
    html_page = page.render()
    store.prune()
    return html_page


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Render a DAG progress page as one HTML file")
    result.add_argument("--dag", type=Path, required=True)
    result.add_argument("--execution", type=Path)
    result.add_argument("--state", type=Path)
    result.add_argument("--out", type=Path, required=True)
    result.add_argument(
        "--unit-deadline", type=int, default=45, help="minutes for a unit with no estimate"
    )
    result.add_argument("--workers", type=int, default=5, help="parallel worker slots")
    return result


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="dag_view.py: %(message)s")
    args = parser().parse_args(argv)
    if args.unit_deadline < 1 or args.workers < 1:
        print(
            "dag_view.py: --unit-deadline and --workers must be positive whole numbers",
            file=sys.stderr,
        )
        return 2
    try:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        page = build_page(
            PageRequest(
                args.dag, args.execution, args.state, args.out, args.unit_deadline, args.workers
            )
        )
        args.out.write_text(page, encoding="utf-8")
    except (DagViewError, OSError) as error:
        print(f"dag_view.py: {error}", file=sys.stderr)
        return 2
    print(args.out.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
