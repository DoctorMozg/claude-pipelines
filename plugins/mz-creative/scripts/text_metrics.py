from __future__ import annotations

import math
import re
from collections.abc import Iterable

# Apostrophes, hyphens and digit separators join parts, so `don't`, `8-20` and `1,200` are one word.
WORD_RE = re.compile(r"[^\W_]+(?:(?:['\u2019-]|(?<=\d)[.,](?=\d))[^\W_]+)*")
CONTRACTION_RE = re.compile(
    r"(?i)\b(?:\w+n['\u2019]t"
    r"|(?:i|you|we|they|he|she|it|that|there|here|what|who|let)['\u2019](?:m|re|ve|ll|d|s))\b"
)
EXPANDABLE_RE = re.compile(
    r"(?i)\b(?:(?:is|are|was|were|do|does|did|has|have|had|could|would|should|will|can|must|need)"
    r" not|cannot|(?:i|you|we|they|he|she|it|that|there) (?:am|are|is|will|have|would))\b"
)
TRAILING_CLOSERS_RE = re.compile(r"[\s\"'”\u2019)\]]+$")
LETTER_RE = re.compile(r"[^\W\d_]")
ELLIPSIS = "\N{HORIZONTAL ELLIPSIS}"


def words(text: str) -> int:
    return len(WORD_RE.findall(text))


def contraction_counts(text: str) -> tuple[int, int]:
    """Contractions and expandable pairs (`do not`, `we have`) that could have been contracted."""
    return len(CONTRACTION_RE.findall(text)), len(EXPANDABLE_RE.findall(text))


def contraction_ratio(texts: Iterable[str]) -> float | None:
    """Share of contractible spots that were contracted; None when there are none."""
    contractions = expandable = 0
    for text in texts:
        found, missed = contraction_counts(text)
        contractions += found
        expandable += missed
    possible = contractions + expandable
    return round(contractions / possible, 3) if possible else None


def per_100_words(count: int, total_words: int) -> float:
    return round(count / total_words * 100, 3) if total_words else 0.0


def share(count: int, total: int) -> float:
    return round(count / total, 3) if total else 0.0


def nearest_rank_p90(values: list[int]) -> float:
    return float(sorted(values)[math.ceil(0.9 * len(values)) - 1]) if values else 0.0


def unit_end(text: str) -> str:
    """Last mark of a unit, ignoring closing quotes and brackets; an ellipsis reads as `…`."""
    stripped = TRAILING_CLOSERS_RE.sub("", text)
    if stripped.endswith(("...", ELLIPSIS)):
        return ELLIPSIS
    return stripped[-1:]


def starts_capitalized(text: str) -> bool:
    letter = LETTER_RE.search(text)
    return letter is not None and letter.group().isupper()
