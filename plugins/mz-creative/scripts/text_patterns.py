from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from text_prose import InputError, read_text

logger = logging.getLogger(__name__)

SHIPPED_TABLE = Path(__file__).resolve().parent / "slop_patterns.tsv"
COLUMNS = ("family", "tier", "era", "pattern", "acceptable", "target", "note")
TIERS = frozenset({"1", "2", "3", "report"})
# Newer tells weigh more in the density figure; the era column is the only input.
ERA_WEIGHTS = {"2026": 2.0, "2025": 1.0, "2023": 0.5, "timeless": 1.0}
FAMILY_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

Tier = Literal["1", "2", "3", "report"]
Era = Literal["2023", "2025", "2026", "timeless"]


@dataclass(frozen=True)
class PatternRow:
    family: str
    tier: Tier
    era: Era
    pattern: str
    regex: re.Pattern[str]
    acceptable: str
    target: str
    note: str
    source: Path
    line: int


def _table_lines(path: Path) -> Iterator[tuple[int, list[str]]]:
    """Numbered cell lists for the header and data rows; comments and blank lines skipped."""
    text = read_text(path).replace("\r\n", "\n").replace("\r", "\n")
    for number, line in enumerate(text.split("\n"), start=1):
        if line.strip() and not line.startswith("#"):
            yield number, line.split("\t")


def _parse_row(path: Path, number: int, cells: list[str]) -> PatternRow:
    where = f"{path} line {number}"
    if len(cells) != len(COLUMNS):
        raise InputError(f"{where}: wrong column count ({len(cells)}, expected {len(COLUMNS)})")
    family, tier, era, pattern, acceptable, target, note = cells
    if not FAMILY_RE.fullmatch(family):
        raise InputError(f"{where}: bad family '{family}' (expected kebab-case)")
    if tier not in TIERS:
        raise InputError(f"{where}: unknown tier '{tier}'")
    if era not in ERA_WEIGHTS:
        raise InputError(f"{where}: unknown era '{era}'")
    # Huge repeat counts overflow and deep nesting recurses; both are bad rows, not crashes.
    try:
        regex = re.compile(pattern, re.IGNORECASE)
    except (re.error, OverflowError, RecursionError) as error:
        raise InputError(f"{where}: bad regex '{pattern}': {error}") from error
    if tier != "report" and not target:
        raise InputError(f"{where}: missing target")
    return PatternRow(
        family,
        cast(Tier, tier),
        cast(Era, era),
        pattern,
        regex,
        acceptable,
        target,
        note,
        path,
        number,
    )


def load_table(path: Path) -> list[PatternRow]:
    lines = _table_lines(path)
    header = next(lines, None)
    if header is None:
        raise InputError(f"{path} has no header row")
    number, cells = header
    if tuple(cells) != COLUMNS:
        raise InputError(f"{path} line {number}: bad header (expected {' '.join(COLUMNS)})")
    rows = [_parse_row(path, number, cells) for number, cells in lines]
    logger.debug("%s: %d pattern rows", path, len(rows))
    return rows


def load(paths: list[Path]) -> list[PatternRow]:
    """The shipped table, then each extra table; a repeated pattern keeps its first row."""
    rows: dict[str, PatternRow] = {}
    for path in [SHIPPED_TABLE, *paths]:
        for row in load_table(path):
            if row.pattern in rows:
                first = rows[row.pattern]
                logger.debug(
                    "%s line %d repeats %s line %d, kept the first",
                    path,
                    row.line,
                    first.source,
                    first.line,
                )
                continue
            rows[row.pattern] = row
    return list(rows.values())
