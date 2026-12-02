from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Literal, TypedDict

import text_metrics
from text_prose import CODE_SPAN_RE, QUOTE_RE, URL_RE, Block, Document, write_json

logger = logging.getLogger(__name__)

FactKind = Literal[
    "code", "url", "version", "date", "quote", "number", "name", "negation", "qualifier"
]
KINDS: tuple[FactKind, ...] = (
    "code",
    "url",
    "version",
    "date",
    "quote",
    "number",
    "name",
    "negation",
    "qualifier",
)
# Negations and hedges change meaning by count, so dropping one of two `not`s is a loss.
MULTISET_KINDS = frozenset({"negation", "qualifier"})
WHOLE_CODE_BLOCKS = frozenset({"code", "frontmatter"})
QUOTE_MIN_WORDS = 3
LABEL_WIDTH = 80

MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTH_NUMBERS = {name: index for index, name in enumerate(MONTHS, 1)} | {
    name[:3]: index for index, name in enumerate(MONTHS, 1)
}
MONTH_NUMBERS["Sept"] = 9
MONTH_PATTERN = "|".join(sorted(MONTH_NUMBERS, key=len, reverse=True))
DAY_PATTERN = r"(3[01]|[12]\d|0?[1-9])(?:st|nd|rd|th)?"

LINK_TARGET_RE = re.compile(r"\]\(\s*<?([^)\s>]+)")
VERSION_RE = re.compile(
    r"(?<![\w.])(?:[vV]?\d+(?:\.\d+){2,}(?:-[\w.]*\w)?|[vV]\d+(?:\.\d+)+)(?!\w)"
)
ISO_DATE_RE = re.compile(r"(?<![\w-])(\d{4})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?![\w-])")
MONTH_DAY_RE = re.compile(rf"\b({MONTH_PATTERN})\b\.?\s+{DAY_PATTERN}\b(?:,?\s+(\d{{4}})\b)?")
DAY_MONTH_RE = re.compile(rf"\b{DAY_PATTERN}\s+({MONTH_PATTERN})\b(?:\s+(\d{{4}})\b)?")

SMALL_NUMBERS = {
    word: value
    for value, word in enumerate(
        [
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
            "thirteen",
            "fourteen",
            "fifteen",
            "sixteen",
            "seventeen",
            "eighteen",
            "nineteen",
        ],
        1,
    )
} | {
    word: value * 10
    for value, word in enumerate(
        ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], 2
    )
}
SCALES = {"hundred": 100, "dozen": 12, "thousand": 10**3, "million": 10**6, "billion": 10**9}
SUFFIXES = {"k": 10**3, "K": 10**3, "M": 10**6, "B": 10**9}
PERCENT = r"\s*(?:%|[Pp]ercent\b|[Pp]er cent\b)"
DIGIT_NUMBER_RE = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?"
    rf"(?:({PERCENT})|([kKMB])\b|\s+({'|'.join(SCALES)})\b)?"
)
NUMBER_WORD = "|".join(sorted([*SMALL_NUMBERS, *SCALES], key=len, reverse=True))
WORD_NUMBER_RE = re.compile(
    rf"\b(?:{NUMBER_WORD})(?:[\s-]+(?:{NUMBER_WORD}))*\b({PERCENT})?", re.IGNORECASE
)

NEGATIONS = ("not", "cannot", "no", "never", "none", "nobody", "nothing", "neither", "nor")
NEGATION_RE = re.compile(
    rf"\b(?:\w+n['\u2019]t|{'|'.join((*NEGATIONS, 'without'))})\b", re.IGNORECASE
)
# These read as negations but don't negate, so a rewrite may cut them freely.
NEGATION_IDIOM_RE = re.compile(
    r"\b(?:without\s+a\s+doubt|no\s+doubt|not\s+only|no\s+matter)\b", re.IGNORECASE
)
QUALIFIERS = (
    "may",
    "might",
    "could",
    "possibly",
    "probably",
    "likely",
    "unlikely",
    "perhaps",
    "nearly",
    "almost",
    "approximately",
    "roughly",
    "often",
    "usually",
    "typically",
    "generally",
    "sometimes",
    "rarely",
    "seldom",
    "always",
    "must",
    "should",
)
QUALIFIER_RE = re.compile(rf"\b(?:{'|'.join(QUALIFIERS)})\b", re.IGNORECASE)

NAME_TOKEN_RE = re.compile(r"[^\W\d_]+(?:['\u2019-][^\W\d_]+)*")
POSSESSIVE_RE = re.compile(r"['\u2019]s$")
I_FORM_RE = re.compile(r"I(?:['\u2019].*)?")
# RFC-style MUST/NOT stay hedges and negations, so they never become names.
NOT_NAMES = frozenset(
    {*MONTHS, *WEEKDAYS}
    | {word.upper() for word in (*NEGATIONS, "without", *QUALIFIERS)}
    | {word.capitalize() for word in (*NEGATIONS, "without", *QUALIFIERS)}
)
# Characters skipped when looking back for a sentence start, and the marks that start one.
NAME_TRANSPARENT = "*_~(["
SENTENCE_LEADS = '.?!:|…"“„«\u2018'
CURLY_TO_STRAIGHT = str.maketrans(
    {"“": '"', "”": '"', "„": '"', "«": '"', "»": '"', "\u2018": "'", "\u2019": "'"}
)


class UnitJson(TypedDict):
    kind: FactKind
    key: str
    text: str
    line: int
    count: int


class FactsJson(TypedDict):
    input: str
    output: str | None
    units: list[UnitJson]
    total: int
    preserved: int | None
    dropped: list[UnitJson]
    added: list[UnitJson]


@dataclass(frozen=True)
class Occurrence:
    kind: FactKind
    key: str
    text: str
    line: int


@dataclass(frozen=True)
class Hit:
    """A span to blank in the working text, with the key and text it records."""

    start: int
    end: int
    key: str
    text: str

    @classmethod
    def of(cls, match: re.Match[str], key: str) -> Hit:
        return cls(match.start(), match.end(), key, match.group())


@dataclass(frozen=True)
class FactUnit:
    kind: FactKind
    key: str
    text: str
    line: int
    count: int
    # Every (line, text) of the key, so a count diff can point at the line that lost one.
    occurrences: tuple[tuple[int, str], ...] = field(default=(), compare=False, repr=False)

    @property
    def weight(self) -> int:
        return self.count if self.kind in MULTISET_KINDS else 1

    @property
    def label(self) -> str:
        flat = " ".join(self.text.split())
        return flat if len(flat) <= LABEL_WIDTH else flat[: LABEL_WIDTH - 1] + "…"

    def to_json(self) -> UnitJson:
        return {
            "kind": self.kind,
            "key": self.key,
            "text": self.text,
            "line": self.line,
            "count": self.count,
        }


@dataclass(frozen=True)
class FactDiff:
    total: int
    dropped: list[FactUnit]
    added: list[FactUnit]

    @property
    def preserved(self) -> int:
        return self.total - sum(unit.weight for unit in self.dropped)


@dataclass
class Region:
    """A prose block and a working copy in which every unit already taken is blanked."""

    block: Block
    work: str

    @property
    def raw(self) -> str:
        return self.block.text

    def line(self, offset: int) -> int:
        return self.block.line + self.raw.count("\n", 0, offset)

    def blank(self, start: int, end: int) -> None:
        hidden = re.sub(r"[^\n]", " ", self.work[start:end])
        self.work = self.work[:start] + hidden + self.work[end:]


@dataclass(frozen=True)
class Token:
    start: int
    end: int
    word: str
    bare: str
    initial: bool


def url_key(url: str) -> str:
    base, mark, rest = url.partition("?")
    if not mark:
        return url
    query, hash_mark, fragment = rest.partition("#")
    kept = [pair for pair in query.split("&") if not pair.lower().startswith("utm_")]
    return base + ("?" + "&".join(kept) if kept else "") + hash_mark + fragment


def decimal_key(value: Decimal) -> str:
    # `f` formatting keeps normalize() from writing 1000 as 1E+3.
    return format(value.normalize(), "f")


def word_number(phrase: str) -> int:
    total = current = 0
    for word in re.split(r"[\s-]+", phrase.lower()):
        if word in SMALL_NUMBERS:
            current += SMALL_NUMBERS[word]
        elif word in ("hundred", "dozen"):
            current = (current or 1) * SCALES[word]
        else:
            total += (current or 1) * SCALES[word]
            current = 0
    return total + current


def is_sentence_initial(text: str, start: int) -> bool:
    """A line start counts too: chat messages and greeting lines often end without a period."""
    index = start - 1
    while index >= 0 and (text[index].isspace() or text[index] in NAME_TRANSPARENT):
        if text[index] == "\n":
            return True
        index -= 1
    return index < 0 or text[index] in SENTENCE_LEADS


def is_acronym(word: str) -> bool:
    return len(word) >= 2 and word.isupper()


class FactExtractor:
    """Takes each kind in a fixed order and blanks it, so no span is counted twice."""

    def __init__(self, doc: Document) -> None:
        self.doc = doc
        self.found: list[Occurrence] = []

    def extract(self) -> list[FactUnit]:
        regions = []
        for block in self.doc.blocks:
            if block.kind in WHOLE_CODE_BLOCKS:
                self.code_block(block)
            else:
                regions.append(Region(block, block.text))
        for region in regions:
            self.code(region)
            self.url(region)
            self.version(region)
            self.date(region)
            self.quote(region)
            self.number(region)
        self.name(regions)
        for region in regions:
            self.negation(region)
            self.qualifier(region)
        units = collect(self.found)
        logger.debug("%s: %d fact units", self.doc.path, len(units))
        return units

    def take(self, region: Region, kind: FactKind, hit: Hit) -> None:
        self.found.append(Occurrence(kind, hit.key, hit.text, region.line(hit.start)))
        region.blank(hit.start, hit.end)

    def code_block(self, block: Block) -> None:
        if block.text.strip():
            self.found.append(Occurrence("code", block.text, block.text, block.line))

    def code(self, region: Region) -> None:
        for match in CODE_SPAN_RE.finditer(region.work):
            fence = len(match.group(1))
            inner = match.group()[fence:-fence].strip()
            if inner:
                self.take(region, "code", Hit(match.start(), match.end(), inner, inner))

    def url(self, region: Region) -> None:
        for match in LINK_TARGET_RE.finditer(region.work):
            target = match.group(1).rstrip(".,;:")
            start = match.start(1)
            self.take(region, "url", Hit(start, start + len(target), url_key(target), target))
        for match in URL_RE.finditer(region.work):
            self.take(region, "url", Hit.of(match, url_key(match.group())))

    def version(self, region: Region) -> None:
        for match in VERSION_RE.finditer(region.work):
            key = match.group().lower().removeprefix("v")
            self.take(region, "version", Hit.of(match, key))

    def date(self, region: Region) -> None:
        for match in ISO_DATE_RE.finditer(region.work):
            year, month, day = match.groups()
            self.take(region, "date", Hit.of(match, f"{year}-{month}-{day}"))
        for pattern, month_group, day_group in ((MONTH_DAY_RE, 1, 2), (DAY_MONTH_RE, 2, 1)):
            for match in pattern.finditer(region.work):
                month_number = MONTH_NUMBERS[match.group(month_group)]
                key = f"{month_number:02}-{int(match.group(day_group)):02}"
                if match.group(3):
                    key = f"{match.group(3)}-{key}"
                self.take(region, "date", Hit.of(match, key))

    def quote(self, region: Region) -> None:
        if region.block.kind == "blockquote":
            offset = 0
            for line in region.raw.split("\n"):
                if text_metrics.words(line) >= QUOTE_MIN_WORDS:
                    key = " ".join(line.translate(CURLY_TO_STRAIGHT).split())
                    self.take(region, "quote", Hit(offset, offset + len(line), key, line))
                offset += len(line) + 1
        for match in QUOTE_RE.finditer(region.work):
            inner = region.raw[match.start() + 1 : match.end() - 1]
            if text_metrics.words(inner) >= QUOTE_MIN_WORDS:
                key = " ".join(inner.translate(CURLY_TO_STRAIGHT).split())
                self.take(region, "quote", Hit(match.start(), match.end(), key, inner))

    def number(self, region: Region) -> None:
        for match in DIGIT_NUMBER_RE.finditer(region.work):
            whole, fraction, percent, suffix, scale = match.groups()
            value = Decimal(whole.replace(",", "") + (fraction or ""))
            if suffix:
                value *= SUFFIXES[suffix]
            elif scale:
                value *= SCALES[scale]
            key = decimal_key(value) + ("%" if percent else "")
            self.take(region, "number", Hit.of(match, key))
        for match in WORD_NUMBER_RE.finditer(region.work):
            percent = match.group(1)
            phrase = match.group()[: len(match.group()) - len(percent or "")]
            # `one` alone is usually a pronoun ("one of the reasons"), not a count.
            if phrase.lower() == "one" and not percent:
                continue
            key = str(word_number(phrase)) + ("%" if percent else "")
            self.take(region, "number", Hit.of(match, key))

    def name(self, regions: list[Region]) -> None:
        prose = [region for region in regions if region.block.kind != "heading"]
        runs = [(region, run) for region in prose for run in self.name_runs(region)]
        mid_sentence = {token.bare for _, run in runs for token in run if not token.initial}
        for region, run in runs:
            first = run[0]
            # Every sentence starts capitalised, so only a word seen capitalised elsewhere counts.
            if first.initial and not is_acronym(first.bare) and first.bare not in mid_sentence:
                run = run[1:]
            if run:
                key = " ".join([token.word for token in run[:-1]] + [run[-1].bare])
                self.take(region, "name", Hit(run[0].start, run[-1].end, key, key))

    @staticmethod
    def name_runs(region: Region) -> list[list[Token]]:
        runs: list[list[Token]] = []
        open_run = False
        for match in NAME_TOKEN_RE.finditer(region.work):
            word = match.group()
            bare = POSSESSIVE_RE.sub("", word)
            if not word[0].isupper() or bare in NOT_NAMES or I_FORM_RE.fullmatch(word):
                open_run = False
                continue
            token = Token(
                match.start(),
                match.end(),
                word,
                bare,
                is_sentence_initial(region.raw, match.start()),
            )
            if open_run and not region.raw[runs[-1][-1].end : token.start].strip():
                runs[-1].append(token)
            else:
                runs.append([token])
            open_run = True
        return runs

    def negation(self, region: Region) -> None:
        for match in NEGATION_IDIOM_RE.finditer(region.work):
            region.blank(match.start(), match.end())
        for match in NEGATION_RE.finditer(region.work):
            word = match.group().lower()
            key = "not" if word == "cannot" or word.endswith(("n't", "n\u2019t")) else word
            self.take(region, "negation", Hit.of(match, key))

    def qualifier(self, region: Region) -> None:
        for match in QUALIFIER_RE.finditer(region.work):
            key = match.group().lower()
            self.take(region, "qualifier", Hit.of(match, key))


def unit_order(unit: FactUnit) -> tuple[int, int]:
    return unit.line, KINDS.index(unit.kind)


def collect(found: list[Occurrence]) -> list[FactUnit]:
    grouped: dict[tuple[FactKind, str], list[Occurrence]] = {}
    for occurrence in found:
        grouped.setdefault((occurrence.kind, occurrence.key), []).append(occurrence)
    units = []
    for (kind, key), group in grouped.items():
        group.sort(key=lambda occurrence: occurrence.line)
        first = group[0]
        occurrences = tuple((occurrence.line, occurrence.text) for occurrence in group)
        units.append(FactUnit(kind, key, first.text, first.line, len(group), occurrences))
    return sorted(units, key=unit_order)


def extract(doc: Document) -> list[FactUnit]:
    return FactExtractor(doc).extract()


def missing_from(unit: FactUnit, other: FactUnit | None) -> FactUnit | None:
    """The part of `unit` that `other` (the same key on the other side) lacks, if any."""
    if unit.kind not in MULTISET_KINDS:
        return unit if other is None else None
    extra = unit.count - (other.count if other else 0)
    if extra <= 0:
        return None
    # Point at the first occurrence with no same-line match, the likeliest edit site.
    seen = Counter(line for line, _ in (other.occurrences if other else ()))
    unmatched = []
    for line, text in unit.occurrences:
        if seen[line]:
            seen[line] -= 1
        else:
            unmatched.append((line, text))
    line, text = unmatched[0]
    return replace(unit, line=line, text=text, count=extra)


def diff(before: list[FactUnit], after: list[FactUnit]) -> FactDiff:
    before_keys = {(unit.kind, unit.key): unit for unit in before}
    after_keys = {(unit.kind, unit.key): unit for unit in after}
    dropped = [
        part
        for unit in before
        if (part := missing_from(unit, after_keys.get((unit.kind, unit.key)))) is not None
    ]
    added = [
        part
        for unit in after
        if (part := missing_from(unit, before_keys.get((unit.kind, unit.key)))) is not None
    ]
    result = FactDiff(
        sum(unit.weight for unit in before),
        sorted(dropped, key=unit_order),
        sorted(added, key=unit_order),
    )
    logger.debug("facts diff: %d dropped, %d added", len(result.dropped), len(result.added))
    return result


def inventory_line(units: list[FactUnit]) -> str:
    counts: Counter[str] = Counter()
    for unit in units:
        counts[unit.kind] += unit.weight
    detail = ", ".join(f"{kind} {counts[kind]}" for kind in KINDS if counts[kind])
    total = sum(counts.values())
    return f"Units: {total} ({detail})" if detail else f"Units: {total}"


def diff_lines(result: FactDiff) -> list[str]:
    lines = [f"Units preserved: {result.preserved}/{result.total}"]
    lines += [f"dropped {unit.kind}: {unit.label} (line {unit.line})" for unit in result.dropped]
    lines += [f"added {unit.kind}: {unit.label} (line {unit.line})" for unit in result.added]
    return lines


def run(input_path: Path, output_path: Path | None, out: Path | None) -> int:
    before = extract(Document.load(input_path))
    after = extract(Document.load(output_path)) if output_path is not None else None
    result = diff(before, after) if after is not None else None
    if out is not None:
        report: FactsJson = {
            "input": str(input_path),
            "output": str(output_path) if output_path is not None else None,
            "units": [unit.to_json() for unit in before],
            "total": sum(unit.weight for unit in before),
            "preserved": result.preserved if result else None,
            "dropped": [unit.to_json() for unit in result.dropped] if result else [],
            "added": [unit.to_json() for unit in result.added] if result else [],
        }
        write_json(out, report)
    if result is None:
        print(inventory_line(before))
        return 0
    print("\n".join(diff_lines(result)))
    return 1 if result.dropped or result.added else 0
