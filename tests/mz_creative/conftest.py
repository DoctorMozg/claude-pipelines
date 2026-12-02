import json
import subprocess
import sys
from collections.abc import Callable
from itertools import cycle, islice
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "plugins/mz-creative/scripts"
SCRIPT = SCRIPTS_DIR / "text_checks.py"
PATTERN_TABLE = SCRIPTS_DIR / "slop_patterns.tsv"

# Module-level tests (text_metrics) import the script modules by name.
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

if TYPE_CHECKING:
    from text_scan import FindingsJson

# Distinct first words keep the computed opener-repeat family quiet in rhythm fixtures.
FIRST_WORDS = [
    "Anna",
    "Boris",
    "Clara",
    "Dmitri",
    "Emil",
    "Fiona",
    "Greta",
    "Hugo",
    "Ilse",
    "Jonas",
    "Karl",
    "Lena",
    "Milo",
    "Nadia",
    "Oskar",
    "Petra",
    "Quinn",
    "Rosa",
    "Sven",
    "Tomas",
    "Ursula",
    "Viktor",
    "Wanda",
    "Yuri",
    "Zoe",
    "Bram",
    "Cora",
    "Dana",
    "Edda",
    "Floris",
    "Gus",
    "Hilde",
]
# Plain words that no slop pattern row targets.
FILLER = [
    "walked",
    "past",
    "the",
    "old",
    "mill",
    "and",
    "saw",
    "two",
    "brown",
    "goats",
    "by",
    "a",
    "wooden",
    "gate",
    "near",
    "the",
    "river",
    "on",
    "a",
    "cold",
    "morning",
    "in",
    "late",
    "autumn",
    "with",
    "her",
    "younger",
    "brother",
    "and",
    "their",
    "grey",
    "dog",
]

type TextChecks = Callable[..., subprocess.CompletedProcess[str]]
type WriteText = Callable[..., Path]
type Findings = FindingsJson
type ScanReport = Callable[..., Findings]


def read_pattern_table(path: Path = PATTERN_TABLE) -> list[tuple[int, list[str]]]:
    """Numbered cell lists of the header and data rows; `#` comments and blank lines skipped."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return [
        (number, line.split("\t"))
        for number, line in enumerate(lines, start=1)
        if line.strip() and not line.startswith("#")
    ]


def make_sentence(first: str, length: int, *tail: str) -> str:
    """A sentence of exactly `length` words: `first`, filler, then the `tail` words."""
    fill = list(islice(cycle(FILLER), length - 1 - len(tail)))
    return " ".join([first, *fill, *tail]) + "."


def as_doc(sentences: list[str]) -> str:
    """One sentence per paragraph, so paragraph-level computed families stay quiet."""
    return "\n\n".join(sentences) + "\n"


def filler_doc(lengths: list[int]) -> str:
    return as_doc([make_sentence(FIRST_WORDS[i], n) for i, n in enumerate(lengths)])


@pytest.fixture
def text_checks(tmp_path: Path) -> TextChecks:
    def run_text_checks(*args: str | Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    return run_text_checks


@pytest.fixture
def write_text(tmp_path: Path) -> WriteText:
    def write_file(text: str, name: str = "doc.md") -> Path:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    return write_file


@pytest.fixture
def scan_report(text_checks: TextChecks, write_text: WriteText, tmp_path: Path) -> ScanReport:
    """Scan `text` and return findings.json, after checking the exit code."""

    def scan(
        text: str, *args: str, expect: int = 0, name: str = "doc.md", out: str = "findings.json"
    ) -> Findings:
        write_text(text, name)
        result = text_checks("scan", name, "--out", out, *args)
        assert result.returncode == expect, result.stderr or result.stdout
        return cast(Findings, json.loads((tmp_path / out).read_text(encoding="utf-8")))

    return scan
