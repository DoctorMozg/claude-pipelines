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
from typing import Any, cast
from urllib.parse import urlparse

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

NODE_W, NODE_H, ROW_GAP, LANE_PAD = 190, 44, 8, 12
COL_GAP, HEAD_H, EDGE_PAD = 56, 32, 16
CARD_W, CARD_H, INDENT, CARD_X = 232, 84, 20, 12
CHAR_SANS, CHAR_MONO = 6.6, 7.4
DASH_EDGE = 'stroke-dasharray="5 4"'
DASH_BOX = 'stroke-dasharray="4 3"'


FONTS = (
    '<link rel="preconnect" href="https://fonts.googleapis.com">'
    '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
    '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght'
    "@62..125,100..900&family=Readex+Pro:wght@160..700&family=JetBrains+Mono:wght@400;500"
    '&display=swap">'
)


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


def link_or_text(url: object, label: str) -> str:
    target = safe_link(url)
    if target is None:
        return esc(label)
    return f'<a href="{esc(target)}" rel="noopener noreferrer" target="_blank">{esc(label)}</a>'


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

    def ordered_units(self) -> list[Obj]:
        """Plan order: wave by wave, ties in array order."""
        index = {u["id"]: i for i, u in enumerate(self.units)}
        depth = self.depths()
        return sorted(self.units, key=lambda u: (depth[u["id"]], index[u["id"]]))


@dataclass(frozen=True)
class Timing:
    spent_seconds: int
    eta_seconds: int
    left_waves: int
    basis: str

    @classmethod
    def compute(cls, dag: Dag, deadline_minutes: int, workers: int, now: int) -> Timing:
        """Mirror of `dag.sh summary`: measured durations of finished units win over estimates."""
        units = dag.units
        open_units = [u for u in units if dag.status(u) in OPEN_STATUSES]
        left = max(dag.waves.values(), default=0)
        took = [
            u["ended_at"] - u["started_at"]
            for u in units
            if dag.status(u) in FINISHED_STATUSES
            and isinstance(u.get("started_at"), int | float)
            and isinstance(u.get("ended_at"), int | float)
        ]
        average = int(sum(took) / len(took)) if took else None
        fallback = deadline_minutes * 60

        def duration(unit: Obj) -> int:
            if average is not None:
                return average
            estimate = unit.get("estimate_minutes")
            if (
                isinstance(estimate, int | float)
                and not isinstance(estimate, bool)
                and estimate > 0
            ):
                return int(estimate * 60)
            return fallback

        total = 0
        for wave in range(1, left + 1):
            members = [u for u in open_units if dag.waves.get(u["id"]) == wave]
            parallel = [duration(u) for u in members if u.get("exclusive") is not True]
            alone = sum(duration(u) for u in members if u.get("exclusive") is True)
            rounds = (len(parallel) + workers - 1) // workers
            total += rounds * max(parallel, default=0) + alone

        running = [u for u in open_units if dag.status(u) == "running"]
        spent_in_round = 0
        if running:
            durations = [duration(u) for u in running]
            rests = [
                max(d - (now - int(u.get("started_at") or now)), 0)
                for d, u in zip(durations, running, strict=True)
            ]
            spent_in_round = max(durations) - max(rests)
        eta = max(total - spent_in_round, 0)

        spent = 0
        for unit in units:
            started, ended = unit.get("started_at"), unit.get("ended_at")
            if isinstance(started, int | float) and isinstance(ended, int | float):
                spent += max(int(ended - started), 0)
            elif isinstance(started, int | float) and dag.status(unit) == "running":
                spent += max(now - int(started), 0)

        if took:
            basis = f"a unit has taken {fmt_hm(average or 0)} on average over {len(took)}"
        else:
            basis = "no unit has finished yet, so the estimates"
        return cls(spent, eta, left, basis)


# Enamel is the brand's dark theme; it applies when chosen or when the system asks for dark.
DARK = """
  color-scheme:dark;
  --bg:#0e0f12;
  --bg-alt:#131519;
  --surface:#1a1c21;
  --sunk:#0a0b0d;
  --rule:#2c2f36;
  --rule-strong:#3d424b;
  --edge:#7c818a;
  --ink:#f3f4f2;
  --ink-soft:#c9ced3;
  --ink-dim:#9aa0a9;
  --signal:#cba344;
  --signal-text:#cba344;
  --signal-tint:#2a2618;
  --read:#6fb3c4;
  --read-text:#6fb3c4;
  --idle:#6b717b;
  --ok:#84d5af;
  --warn:#edb77d;
  --danger:#f08a78;
  --focus:#cba344;
  --selection:#4a3f1c;
"""
DARK_RULES = (
    f':root[data-theme="enamel"]{{{DARK}}}\n'
    f'@media (prefers-color-scheme:dark){{:root[data-theme="auto"]{{{DARK}}}}}\n'
)

# The page is regenerated on every liveness step, so the theme choice lives in localStorage.
THEME_RESTORE = (
    "<script>try{var t=localStorage.getItem('dag-view-theme');"
    "if(t==='paper'||t==='enamel')document.documentElement.dataset.theme=t}catch(e){}</script>"
)
THEME_TOGGLE = (
    "<script>(function(){var r=document.documentElement,b=document.querySelector('.theme'),"
    "m=matchMedia('(prefers-color-scheme: dark)');"
    "function dark(){return r.dataset.theme==='enamel'||(r.dataset.theme==='auto'&&m.matches)}"
    "function label(){b.textContent=dark()?'Light theme':'Dark theme'}"
    "b.addEventListener('click',function(){r.dataset.theme=dark()?'paper':'enamel';"
    "try{localStorage.setItem('dag-view-theme',r.dataset.theme)}catch(e){}label()});"
    "m.addEventListener('change',label);label();b.hidden=false})()</script>"
)

CSS = (
    """
:root{
  color-scheme:light;
  --bg:#f3f4f2;
  --bg-alt:#e9eceb;
  --surface:#ffffff;
  --sunk:#eceeed;
  --rule:#dce0e2;
  --rule-strong:#c3c9ce;
  --edge:#7c818a;
  --ink:#0e0f12;
  --ink-soft:#3f4650;
  --ink-dim:#5a626c;
  --signal:#cba344;
  --signal-text:#7a5e14;
  --signal-tint:#fbf6e8;
  --read:#2b7a8c;
  --read-text:#236878;
  --idle:#8f98a3;
  --ok:#1b6b46;
  --warn:#895217;
  --danger:#a3301c;
  --focus:#0e0f12;
  --selection:#e2c878;
  --font-display:Archivo,"Readex Pro",system-ui,sans-serif;
  --font-body:"Readex Pro",system-ui,sans-serif;
  --font-code:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace;
  --r-hair:1px;
  --r-print:2px;
  --maxw-app:1640px;
  --gutter:clamp(16px,3.2vw,32px);
}
"""
    + DARK_RULES
    + """*,*::before,*::after{box-sizing:border-box}
html{font-family:var(--font-body);font-size:100%;line-height:20px;background:var(--bg);
color:var(--ink);font-variant-numeric:tabular-nums;font-synthesis:none;
-webkit-font-smoothing:antialiased;-webkit-text-size-adjust:100%}
body{margin:0;font-size:14px;line-height:20px}
::selection{background:var(--selection)}
.page{max-width:var(--maxw-app);margin:0 auto;padding:32px var(--gutter) 64px}
h1,h2,h3{font-family:var(--font-display);margin:0}
h1{font-size:clamp(28px,3.2vw,40px);line-height:1.1;font-weight:800;letter-spacing:-.025em;
margin-bottom:12px;overflow-wrap:anywhere}
h2{font-size:20px;line-height:28px;font-weight:700;letter-spacing:-.015em;margin:48px 0 16px}
h3{font-size:16px;line-height:24px;font-weight:700;letter-spacing:-.01em}
a{color:var(--read-text);text-decoration:none}
a:hover{text-decoration:underline}
a:focus-visible,summary:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
code,.mono{font-family:var(--font-code);font-size:13px}
.muted{color:var(--ink-dim)}
.top{display:flex;flex-wrap:wrap;align-items:flex-start;justify-content:space-between;
gap:0 16px}
.top h1{flex:1 1 280px}
.theme{flex:none;margin:6px 0 12px;font:500 13px/20px var(--font-body);color:var(--ink);
background:transparent;border:1px solid var(--rule-strong);border-radius:var(--r-print);
padding:4px 12px;cursor:pointer;transition:border-color 180ms}
.theme:hover{border-color:var(--ink)}
.theme:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.meta{display:flex;flex-wrap:wrap;gap:4px 24px;color:var(--ink-dim)}
.meta b{color:var(--ink);font-weight:600}
.k,.kv dt,.th .cell,.tag,.pill{font-family:var(--font-display);font-size:12px;line-height:16px;
font-weight:600;letter-spacing:.08em;text-transform:uppercase;font-variation-settings:"wdth" 88}
.k,.kv dt,.th .cell{color:var(--ink-dim)}
.st-pending,.st-unknown,.st-skipped{--s:var(--idle);--st:var(--ink-dim)}
.st-running,.st-open{--s:var(--read);--st:var(--read-text)}
.st-done,.st-verified,.st-merged,.st-landed{--s:var(--ok);--st:var(--ok)}
.st-blocked{--s:var(--warn);--st:var(--warn)}
.st-failed{--s:var(--danger);--st:var(--danger)}
.pill{display:inline-flex;align-items:center;gap:8px;color:var(--st);white-space:nowrap}
.pill::before{content:"";width:7px;height:7px;background:var(--s);flex:none}
.tag{display:inline-block;color:var(--ink-dim);border:1px solid var(--rule-strong);
border-radius:var(--r-hair);padding:0 4px;font-size:11px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:32px;
margin:24px 0 0}
.stat{border-top:2px solid var(--ink);padding-top:12px;min-width:0}
.stat .k{display:block}
.stat b{display:block;font-family:var(--font-display);font-size:clamp(24px,2.4vw,32px);
line-height:1.1;font-weight:800;letter-spacing:-.02em;margin:8px 0 4px}
.stat .sub{display:block;color:var(--ink-dim);font-size:13px;line-height:20px}
.bar{display:flex;height:8px;gap:2px;margin:12px 0 8px;background:var(--sunk)}
.seg{background:var(--s);min-width:4px}
.seg.st-pending,.seg.st-skipped,.seg.st-unknown{opacity:.6}
.legend{display:flex;flex-wrap:wrap;gap:0 16px;list-style:none;margin:0;padding:0;
color:var(--ink-dim);font-size:13px}
.legend li{display:flex;align-items:center;gap:6px;white-space:nowrap}
.dot{display:inline-block;width:7px;height:7px;background:var(--s)}
.frame{--tick:12px;--tick-color:var(--ink);position:relative;margin:0 0 40px;padding:8px;
background:
linear-gradient(var(--tick-color) 0 0) top left/var(--tick) 1px,
linear-gradient(var(--tick-color) 0 0) top left/1px var(--tick),
linear-gradient(var(--tick-color) 0 0) top right/var(--tick) 1px,
linear-gradient(var(--tick-color) 0 0) top right/1px var(--tick),
linear-gradient(var(--tick-color) 0 0) bottom left/var(--tick) 1px,
linear-gradient(var(--tick-color) 0 0) bottom left/1px var(--tick),
linear-gradient(var(--tick-color) 0 0) bottom right/var(--tick) 1px,
linear-gradient(var(--tick-color) 0 0) bottom right/1px var(--tick);
background-repeat:no-repeat}
.frame[data-coord]::after{content:attr(data-coord);position:absolute;bottom:-24px;right:0;
font-family:var(--font-display);font-size:11px;font-weight:600;letter-spacing:.08em;
text-transform:uppercase;font-variation-settings:"wdth" 78;color:var(--ink-dim);white-space:nowrap}
.graph{overflow-x:auto}
.graph svg{display:block}
.pin{display:inline-flex;align-items:center;gap:6px;padding:3px 6px;
font-family:var(--font-display);font-size:12px;line-height:16px;font-weight:600;
letter-spacing:.08em;text-transform:uppercase;font-variation-settings:"wdth" 88;
color:var(--ink);white-space:nowrap}
.pin::before{content:"";width:7px;height:7px;background:var(--pin-color,var(--ink));flex:none}
svg text{font-family:var(--font-display);font-size:12px;font-weight:500;fill:var(--ink)}
svg .mono{font-family:var(--font-code)}
svg .dim{fill:var(--ink-dim)}
svg .lane-rule{stroke:var(--rule);stroke-width:1}
svg .grid{stroke:var(--rule);stroke-width:1}
svg .col-band{fill:var(--signal-tint)}
svg .col-pin{fill:var(--signal)}
svg .col-head{font-size:11px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;
font-variation-settings:"wdth" 88;fill:var(--ink-dim)}
svg .now .col-head{fill:var(--ink)}
svg .n-base{fill:var(--surface);stroke:var(--rule-strong);stroke-width:1}
svg .n-bar{fill:var(--s)}
svg .n-id{font-family:var(--font-code);font-size:12px;font-weight:500}
svg .n-st,svg .p-tx{font-size:10px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;
font-variation-settings:"wdth" 78;fill:var(--st)}
svg .n-title{fill:var(--ink-dim)}
svg .n-kind{fill:none;stroke:var(--edge)}
svg .n-kind-t{font-size:10px;fill:var(--ink-dim)}
svg .st-skipped .n-id,svg .st-skipped .n-title{text-decoration:line-through}
svg .st-skipped .n-base{stroke-dasharray:3 3}
svg .edge{fill:none;stroke:var(--ink-dim);stroke-width:1.25}
svg .edge.cross{stroke-dasharray:5 4}
svg .arrow{fill:var(--ink-dim)}
svg .c-box{fill:var(--surface);stroke:var(--ink-dim);stroke-width:1}
svg .c-box.planned{stroke-dasharray:4 3}
svg .c-head{font-size:13px;font-weight:700}
svg a .c-head{fill:var(--read-text)}
svg a:hover .c-head{text-decoration:underline}
svg .p-mark{fill:var(--s)}
svg .stack-link{fill:none;stroke:var(--ink-dim);stroke-width:1.5}
.key{display:flex;flex-wrap:wrap;align-items:center;gap:8px 24px;margin:0;color:var(--ink-dim);
font-size:13px}
.key>span{display:inline-flex;align-items:center;gap:8px}
.key .pin{--pin-color:var(--s);padding:0;color:var(--ink-dim)}
.key svg{overflow:visible}
.ships{border-top:2px solid var(--ink)}
.ship{padding:16px 0 16px calc(var(--d) * 24px);border-bottom:1px solid var(--rule)}
.ship-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 12px}
.ship-head .title{color:var(--ink-dim)}
.kv{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:4px 24px;margin:12px 0 0}
.kv dt{align-self:baseline}
.kv dd{margin:0;min-width:0;overflow-wrap:anywhere}
.chips{display:flex;flex-wrap:wrap;gap:4px}
.chip{display:inline-flex;align-items:center;gap:6px;font:12px/16px var(--font-code);
padding:1px 6px;border:1px solid var(--rule-strong);border-radius:var(--r-hair);
background:var(--surface);overflow-wrap:anywhere}
.chip::before{content:"";width:7px;height:7px;background:var(--s);flex:none}
.branch{margin-top:12px;color:var(--ink-dim);overflow-wrap:anywhere}
@media (max-width:600px){
.kv{grid-template-columns:minmax(0,1fr);gap:0}
.kv dt{margin-top:8px}
.ship{padding-left:calc(var(--d) * 12px)}}
.tbl{--cols:32px minmax(160px,1.2fr) minmax(200px,2fr) minmax(130px,1fr) 88px minmax(140px,1fr)
72px 88px 40px 128px;border-top:2px solid var(--ink);overflow-x:auto}
.th,details.unit>summary{display:grid;grid-template-columns:var(--cols);gap:0 16px;
padding:8px 16px;min-width:1258px;align-items:baseline}
.th{border-bottom:1px solid var(--rule-strong)}
details.unit{border-bottom:1px solid var(--rule);min-width:1258px}
details.unit>summary{cursor:pointer;list-style:none}
details.unit>summary::-webkit-details-marker{display:none}
details.unit>summary:hover{background:var(--bg-alt)}
details.unit[open]>summary{background:var(--sunk)}
details.unit>summary:focus-visible{outline-offset:-2px}
.cell{min-width:0;overflow-wrap:anywhere}
.c-n{color:var(--ink-dim)}
details.unit>summary .c-n::before{content:"";display:inline-block;width:5px;height:5px;
border-right:1.5px solid currentColor;border-bottom:1.5px solid currentColor;
transform:translateY(-2px) rotate(-45deg);margin-right:8px}
details.unit[open]>summary .c-n::before{transform:translateY(-2px) rotate(45deg)}
.detail{position:sticky;left:0;width:min(720px,calc(100vw - 2 * var(--gutter)));
padding:12px 16px 16px}
.kv dd.mono{font-size:13px}
pre.spec{margin:12px 0 0;padding:12px;background:var(--sunk);border:1px solid var(--rule);
border-radius:var(--r-print);font:13px/20px var(--font-code);white-space:pre-wrap;
overflow-wrap:anywhere}
.waves{list-style:none;margin:0;padding:0;border-top:2px solid var(--ink)}
.wave{padding:12px 0;border-bottom:1px solid var(--rule)}
.wave.current .tag{color:var(--ink);border-color:var(--ink)}
.wave-head{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin-bottom:8px}
ol.order{margin:8px 0 0;padding-left:24px}
h3.sub{margin:32px 0 8px}
footer{margin-top:48px;color:var(--ink-dim);font-size:13px}
"""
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


class GraphView:
    """Inline SVG: lanes are shipments in tree order, columns are plan waves, PR cards at left."""

    def __init__(self, dag: Dag) -> None:
        self.dag = dag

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
            f"<g><title>{esc(tip)}</title>"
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
            f'style="font-size:11px">{esc(diff)}</text></g>'
        )

    def node(self, unit: Obj, x: int, y: int) -> str:
        dag = self.dag
        status = dag.status(unit)
        kind = str(unit.get("kind") or "")
        tag = ""
        title_px = NODE_W - 22
        id_px = NODE_W - 22 - (len(status) * 6.4 + 8)
        if kind in ("review", "context"):
            width = len(kind) * 5 + 10
            title_px -= width + 4
            tag = (
                f'<rect class="n-kind" x="{x + NODE_W - 8 - width}" y="{y + 24}" width="{width}" '
                f'height="15" rx="1"/><text class="n-kind-t" '
                f'x="{x + NODE_W - 8 - width / 2:.0f}" '
                f'y="{y + 35}" text-anchor="middle">{esc(kind)}</text>'
            )
        tip = f"{unit['id']}: {unit.get('title', '')} [{status}]"
        return (
            f'<g class="{status_class(status, UNIT_STATUSES)}"><title>{esc(tip)}</title>'
            f'<rect class="n-base" x="{x}" y="{y}" width="{NODE_W}" height="{NODE_H}" rx="2"/>'
            f'<rect class="n-bar" x="{x}" y="{y}" width="3" height="{NODE_H}"/>'
            f'<text class="n-id" x="{x + 14}" y="{y + 19}">'
            f"{esc(clip(unit['id'], id_px, CHAR_MONO))}</text>"
            f'<text class="n-st" x="{x + NODE_W - 8}" y="{y + 18}" text-anchor="end">'
            f"{esc(status)}</text>"
            f"{tag}"
            f'<text class="n-title" x="{x + 14}" y="{y + 35}">'
            f"{esc(clip(str(unit.get('title') or ''), title_px, CHAR_SANS))}</text></g>"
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
            f'viewBox="0 0 {lay.width} {lay.height}" role="img" '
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
                f'x2="{x - COL_GAP // 2}" y2="{lay.height}"/>{head}'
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
        )


class PageRenderer:
    def __init__(self, dag: Dag, execution: Obj | None, state: Obj, timing: Timing) -> None:
        self.dag = dag
        self.execution = execution
        self.state = state
        self.timing = timing
        self.by_id = {u["id"]: u for u in dag.units}

    def pill(self, status: str, known: tuple[str, ...]) -> str:
        return f'<span class="pill {status_class(status, known)}">{esc(status)}</span>'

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
        left = "nothing left to run" if t.left_waves == 0 else f"about {fmt_hm(t.eta_seconds)}"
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
            "</div>"
        )

    def pr_text(self, ship: Obj) -> str:
        number, (short, full) = ship.get("pr_number"), self.dag.ship_base(ship)
        if number is not None:
            link = link_or_text(ship.get("pr_url"), f"#{number} → {short}")
            return f'<span class="mono" title="{esc(full)}">{link}</span>'
        what = "Local landing" if self.dag.raw.get("delivery") == "local" else "Planned PR"
        base = f'<span class="mono" title="{esc(full)}">{esc(short)}</span>'
        landed = f" · landed {esc(str(ship['landed'])[:12])}" if ship.get("landed") else ""
        return f'<span class="muted">{what} → {base}{landed}</span>'

    def review_verdicts(self, ship: Obj) -> list[str]:
        if self.execution is None:
            return []
        members = {u["id"] for u in self.dag.units if u.get("shipment") == ship["id"]}
        groups = self.execution.get("groups")
        if not isinstance(groups, dict):
            return []
        verdicts = []
        for name, group in sorted(groups.items()):
            if not isinstance(group, dict) or not members & set(group.get("units") or []):
                continue
            evidence = group.get("evidence")
            verdict = evidence.get("verdict") if isinstance(evidence, dict) else None
            verdicts.append(f"{name}: {verdict or group.get('status') or 'pending'}")
        return verdicts

    def ship_row(self, ship: Obj) -> str:
        dag = self.dag
        members = [u for u in dag.units if u.get("shipment") == ship["id"]]
        chips = "".join(
            f'<span class="chip {status_class(dag.status(u), UNIT_STATUSES)}" '
            f'title="{esc(dag.status(u))}">{esc(u["id"])}</span>'
            for u in members
        )
        rows: list[tuple[str, str]] = [
            ("Pull request", self.pr_text(ship)),
            ("Standalone", esc(ship.get("standalone") or "not stated")),
        ]
        if ship.get("diff_lines") is not None:
            rows.append(("Diff", f"{esc(ship['diff_lines'])} lines"))
        if ship.get("oversize_reason"):
            rows.append(("Oversize", esc(ship["oversize_reason"])))
        rows.append(("Units", f'<div class="chips">{chips}</div>' if chips else "none"))
        verdicts = self.review_verdicts(ship)
        if verdicts:
            rows.append(("Review", esc("; ".join(verdicts))))
        if ship.get("note"):
            rows.append(("Note", esc(ship["note"])))
        body = "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in rows)
        branch = (
            f'<div class="branch mono">{esc(ship["branch"])}</div>' if ship.get("branch") else ""
        )
        return (
            f'<article class="ship" style="--d:{dag.depth(ship)}"><div class="ship-head">'
            f'<b class="mono">{esc(ship["id"])}</b>{self.pill(dag.status(ship), SHIP_STATUSES)}'
            f'<span class="title">{esc(ship.get("title", ""))}</span></div>'
            f'<dl class="kv">{body}</dl>{branch}</article>'
        )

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

    def unit_row(self, order: int, unit: Obj) -> str:
        status = self.dag.status(unit)
        owns = unit.get("owns") or []
        owns_text = ", ".join(str(o) for o in owns) if isinstance(owns, list) else str(owns)
        detail = [
            ("Depends on", ", ".join(self.dag.deps(unit)) or "none"),
            ("Verify", unit.get("verify") or "-"),
            ("Owns", owns_text or "-"),
            ("Base commit", unit.get("base_commit") or "-"),
            ("Head commit", unit.get("head_commit") or "-"),
        ]
        if unit.get("note"):
            detail.append(("Note", unit["note"]))
        dl = "".join(f'<dt>{esc(k)}</dt><dd class="mono">{esc(v)}</dd>' for k, v in detail)
        cells = [
            ("c-n", str(order)),
            ("", f'<b class="mono">{esc(unit["id"])}</b>'),
            ("", esc(unit.get("title", ""))),
            ("", f'<span class="mono">{esc(unit.get("shipment", ""))}</span>'),
            ("", f'<span class="tag">{esc(unit.get("kind", ""))}</span>'),
            ("", f'<span class="mono">{esc(unit.get("skill", ""))}</span>'),
            ("", esc(unit.get("backend_used") or unit.get("backend") or "auto")),
            ("", self.pill(status, UNIT_STATUSES)),
            ("", esc(unit.get("attempts") or 0)),
            ("", esc(self.timing_cell(unit))),
        ]
        head = "".join(f'<span class="cell {c}">{v}</span>' for c, v in cells)
        return (
            f'<details class="unit"><summary>{head}</summary><div class="detail">'
            f'<dl class="kv">{dl}</dl><pre class="spec">{esc(unit.get("spec", ""))}</pre>'
            "</div></details>"
        )

    def unit_table(self) -> str:
        names = [
            "#",
            "Unit",
            "Title",
            "Shipment",
            "Kind",
            "Skill",
            "Backend",
            "Status",
            "Tries",
            "Est / actual",
        ]
        head = "".join(f'<span class="cell">{esc(n)}</span>' for n in names)
        rows = "".join(self.unit_row(i, u) for i, u in enumerate(self.dag.ordered_units(), 1))
        return f'<div class="tbl"><div class="th">{head}</div>{rows}</div>'

    def merge_order(self) -> list[str]:
        merges = (self.execution or {}).get("merges")
        if not isinstance(merges, dict):
            return []
        recorded = [name for name in merges if name in self.by_id]

        def finished(name: str) -> tuple[float, str]:
            ended = self.by_id[name].get("ended_at")
            return (float(ended) if isinstance(ended, int | float) else float("inf"), name)

        return sorted(recorded, key=finished)

    def wave_item(self, number: int, members: list[Obj], current: int | None) -> str:
        dag = self.dag
        state = dag.wave_state(members)
        state_cls = {"complete": "st-merged", "in progress": "st-running"}.get(state, "st-pending")
        marker = ' <span class="tag">current</span>' if number == current else ""
        units = "".join(
            f'<span class="chip {status_class(dag.status(u), UNIT_STATUSES)}" '
            f'data-unit="{esc(u["id"])}" title="{esc(dag.status(u))}">{esc(u["id"])}</span>'
            for u in members
        )
        return (
            f'<li class="wave{" current" if number == current else ""}"><div class="wave-head">'
            f"<h3>Wave {number}</h3>"
            f'<span class="pill {state_cls}">{esc(state)}</span>{marker}</div>'
            f'<div class="chips">{units}</div></li>'
        )

    def order_section(self) -> str:
        dag = self.dag
        current = dag.current_wave()
        waves = "".join(
            self.wave_item(n, members, current) for n, members in enumerate(dag.plan_waves(), 1)
        )
        ship_items = "".join(f'<li class="mono">{esc(s["id"])}</li>' for s in dag.tree_order())
        merged = self.merge_order()
        merge_html = ""
        if merged:
            merge_items = "".join(f'<li class="mono">{esc(n)}</li>' for n in merged)
            merge_html = f'<h3 class="sub">Recorded merges</h3><ol class="order">{merge_items}</ol>'
        return (
            f'<h2>Order</h2><h3 class="sub" style="margin-top:0">Plan waves</h3>'
            f'<ol class="waves">{waves}</ol>'
            f'<h3 class="sub">Shipment merge order</h3><ol class="order">{ship_items}</ol>'
            f"{merge_html}"
        )

    def render(self) -> str:
        dag = self.dag
        ships = "".join(self.ship_row(s) for s in dag.tree_order())
        graph = GraphView(dag)
        title = f"DAG {dag.raw.get('task', '')}".strip()
        coord = f"{len(dag.units)} units / {len(dag.shipments)} shipments"
        return (
            '<!doctype html><html lang="en" data-theme="auto"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{esc(title)}</title>{FONTS}<style>{CSS}</style>{THEME_RESTORE}</head>\n"
            f'<body><main class="page">{self.header()}'
            f'<h2>Graph</h2><figure class="frame" data-coord="{esc(coord)}">'
            f'<div class="graph">{graph.render()}</div></figure>{graph.key()}'
            f'<h2>Shipments</h2><div class="ships">{ships}</div>'
            f"<h2>Units</h2>{self.unit_table()}{self.order_section()}"
            f"<footer>Generated {esc(time.strftime('%Y-%m-%d %H:%M:%S'))}. Source: dag.json"
            f"{', execution.json' if self.execution is not None else ''}.</footer>"
            f"</main>{THEME_TOGGLE}</body></html>\n"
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


def build_page(
    dag_path: Path,
    execution_path: Path | None,
    state_path: Path | None,
    deadline_minutes: int,
    workers: int,
) -> str:
    dag = Dag.load(dag_path)
    execution = read_execution(execution_path)
    timing = Timing.compute(dag, deadline_minutes, workers, int(time.time()))
    return PageRenderer(dag, execution, read_state(state_path), timing).render()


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
        page = build_page(args.dag, args.execution, args.state, args.unit_deadline, args.workers)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(page, encoding="utf-8")
    except (DagViewError, OSError) as error:
        print(f"dag_view.py: {error}", file=sys.stderr)
        return 2
    print(args.out.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
