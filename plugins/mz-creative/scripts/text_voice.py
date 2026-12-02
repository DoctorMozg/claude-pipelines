from __future__ import annotations

import logging
import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

import text_metrics
from text_prose import NON_PROSE_KINDS, Block, Document, InputError, Sample, write_json

logger = logging.getLogger(__name__)

MARKER_RES: dict[str, re.Pattern[str]] = {
    "emoji": re.compile("[\U0001f300-\U0001faff☀-➿]"),
    "emoticon": re.compile(r"(?<!\w)[:;]-?[)(DPp](?!\w)"),
    "exclamation": re.compile("!"),
}
MARKER_LINE_RE = re.compile(
    r"^- (?:`(?P<lit>[^`]+)`|(?P<cat>emoji|emoticon|exclamation)), "
    r"seen in (?P<n>\d+)/(?P<m>\d+) samples, rate (?P<rate>\d+(?:\.\d+)?)/100 words"
)
SECTION_RE = re.compile(r"^##[ \t]+(.*?)[ \t]*$")
REGISTER_SECTION_RE = re.compile(r"Register:[ \t]*(.+)")
ALPHA_RE = re.compile(r"[^\W\d_]")

COPY_RUN_WORDS = 6
CHAT_LINE_WORDS = 12
# Sample floors: below these the register numbers are noise.
MIN_SAMPLES = 2
MIN_PROSE_WORDS = 500
MIN_CHAT_WORDS = 150
MIN_CHAT_LINES = 30
CANDIDATE_MAX_WORDS = 3
CANDIDATE_MIN_COUNT = 3
CANDIDATE_MIN_SAMPLES = 2
CANDIDATE_LIMIT = 30
STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "her",
        "his",
        "i",
        "if",
        "in",
        "is",
        "it",
        "its",
        "me",
        "my",
        "no",
        "not",
        "of",
        "on",
        "or",
        "our",
        "she",
        "so",
        "that",
        "the",
        "their",
        "them",
        "they",
        "this",
        "to",
        "too",
        "up",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "with",
        "you",
        "your",
    ]
)


class SentenceLengthJson(TypedDict):
    median: float
    p90: float


class MarkerStatsJson(TypedDict):
    marker: str
    samples_seen: int
    samples: int
    rate_per_100_words: float


class CandidateJson(TypedDict):
    phrase: str
    count: int
    samples_seen: int
    samples: int
    rate_per_100_words: float


class RegisterJson(TypedDict):
    name: str
    samples: int
    words: int
    units: int
    chat_shaped: bool
    low_evidence: list[str]
    sentence_length: SentenceLengthJson
    commas_per_100_words: float
    contraction_ratio: float | None
    final_period_rate: float
    question_rate: float
    capitalized_line_start_rate: float
    markers: list[MarkerStatsJson]
    candidates: list[CandidateJson]


class ProfileReport(TypedDict):
    registers: list[RegisterJson]


class MarkerCheckJson(TypedDict):
    marker: str
    cap: float
    rate: float
    count: int
    allowed: int
    over: bool


class VoiceJson(TypedDict):
    register: str | None
    markers: list[MarkerCheckJson]


@dataclass(frozen=True)
class VoiceCheck:
    """Marker rates of one file against a voice profile; `text_scan.run` merges it into findings."""

    register: str | None
    markers: list[MarkerCheckJson]

    @property
    def exit_code(self) -> int:
        return 1 if any(marker["over"] for marker in self.markers) else 0

    def to_json(self) -> VoiceJson:
        return {"register": self.register, "markers": self.markers}

    def lines(self) -> list[str]:
        return [
            f"marker over {marker['marker']}: {marker['rate']:.1f}/100 words, "
            f"profile {marker['cap']:.1f} ({marker['count']} found, {marker['allowed']} allowed)"
            for marker in self.markers
            if marker["over"]
        ]


@dataclass(frozen=True)
class CopiedRun:
    span: str
    line: int


@dataclass(frozen=True)
class CopyReport:
    runs: list[CopiedRun]

    @property
    def exit_code(self) -> int:
        return 1 if self.runs else 0

    def lines(self) -> list[str]:
        return [f"Copied runs: {len(self.runs)}"] + [
            f'copied: "{run.span}" (line {run.line})' for run in self.runs
        ]


def prose_blocks(doc: Document) -> list[Block]:
    return [block for block in doc.blocks if block.kind not in NON_PROSE_KINDS]


def prose_text(doc: Document) -> str:
    return "\n".join(block.text for block in prose_blocks(doc))


def token_key(token: str) -> str:
    return token.lower().replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")


class VoiceProfiler:
    """Measures one register over all of its samples."""

    def __init__(self, name: str, documents: list[Document]) -> None:
        self.name = name
        self.documents = documents
        self.words = sum(doc.prose_words for doc in documents)
        lines = [line for doc in documents for line in self._lines(doc)]
        line_words = [text_metrics.words(line) for line in lines]
        self.chat_shaped = bool(lines) and statistics.median(line_words) <= CHAT_LINE_WORDS
        self.units_by_doc = [self._units(doc) for doc in documents]
        self.units = [unit for units in self.units_by_doc for unit in units]
        logger.debug(
            "register %s: %d samples, %d words, chat_shaped=%s",
            name,
            len(documents),
            self.words,
            self.chat_shaped,
        )

    @staticmethod
    def _lines(doc: Document) -> list[str]:
        return [
            line.strip()
            for block in prose_blocks(doc)
            for line in block.text.split("\n")
            if line.strip()
        ]

    def _units(self, doc: Document) -> list[str]:
        if self.chat_shaped:
            return self._lines(doc)
        return [sentence.text for sentence in doc.sentences if not sentence.is_heading]

    def measure(self) -> RegisterJson:
        units = self.units
        unit_words = [text_metrics.words(unit) for unit in units]
        ends = [text_metrics.unit_end(unit) for unit in units]
        return {
            "name": self.name,
            "samples": len(self.documents),
            "words": self.words,
            "units": len(units),
            "chat_shaped": self.chat_shaped,
            "low_evidence": self._low_evidence(),
            "sentence_length": {
                "median": round(float(statistics.median(unit_words)), 3) if unit_words else 0.0,
                "p90": text_metrics.nearest_rank_p90(unit_words),
            },
            "commas_per_100_words": text_metrics.per_100_words(
                sum(unit.count(",") for unit in units), sum(unit_words)
            ),
            "contraction_ratio": text_metrics.contraction_ratio(units),
            "final_period_rate": text_metrics.share(ends.count("."), len(units)),
            "question_rate": text_metrics.share(ends.count("?"), len(units)),
            "capitalized_line_start_rate": text_metrics.share(
                sum(text_metrics.starts_capitalized(unit) for unit in units), len(units)
            ),
            "markers": self._markers(),
            "candidates": self._candidates(),
        }

    def _low_evidence(self) -> list[str]:
        reasons = []
        if len(self.documents) < MIN_SAMPLES:
            reasons.append(f"fewer than {MIN_SAMPLES} samples")
        if self.chat_shaped:
            if self.words < MIN_CHAT_WORDS:
                reasons.append(f"fewer than {MIN_CHAT_WORDS} words")
            if len(self.units) < MIN_CHAT_LINES:
                reasons.append(f"fewer than {MIN_CHAT_LINES} lines")
        elif self.words < MIN_PROSE_WORDS:
            reasons.append(f"fewer than {MIN_PROSE_WORDS} words")
        if reasons:
            logger.info("register %s is low evidence: %s", self.name, "; ".join(reasons))
        return reasons

    def _markers(self) -> list[MarkerStatsJson]:
        texts = [prose_text(doc) for doc in self.documents]
        stats: list[MarkerStatsJson] = []
        for name, pattern in MARKER_RES.items():
            counts = [len(pattern.findall(text)) for text in texts]
            stats.append(
                {
                    "marker": name,
                    "samples_seen": sum(1 for count in counts if count),
                    "samples": len(self.documents),
                    "rate_per_100_words": text_metrics.per_100_words(sum(counts), self.words),
                }
            )
        return stats

    def _candidates(self) -> list[CandidateJson]:
        per_doc = [self._ngrams(units) for units in self.units_by_doc]
        totals: Counter[str] = Counter()
        seen: Counter[str] = Counter()
        for counts in per_doc:
            totals.update(counts)
            seen.update(counts.keys())
        kept = [
            phrase
            for phrase, count in totals.items()
            if count >= CANDIDATE_MIN_COUNT and seen[phrase] >= CANDIDATE_MIN_SAMPLES
        ]
        kept.sort(key=lambda phrase: (-totals[phrase], phrase))
        return [
            {
                "phrase": phrase,
                "count": totals[phrase],
                "samples_seen": seen[phrase],
                "samples": len(self.documents),
                "rate_per_100_words": text_metrics.per_100_words(totals[phrase], self.words),
            }
            for phrase in kept[:CANDIDATE_LIMIT]
        ]

    @staticmethod
    def _ngrams(units: list[str]) -> Counter[str]:
        counts: Counter[str] = Counter()
        for unit in units:
            tokens = [token_key(token) for token in text_metrics.WORD_RE.findall(unit)]
            for size in range(1, CANDIDATE_MAX_WORDS + 1):
                for start in range(len(tokens) - size + 1):
                    gram = tokens[start : start + size]
                    # A phrase of only function words or numbers says nothing about the writer.
                    if all(token in STOPWORDS or not ALPHA_RE.search(token) for token in gram):
                        continue
                    counts[" ".join(gram)] += 1
        return counts


def profile(samples: list[Sample]) -> ProfileReport:
    by_register: dict[str, list[Document]] = {}
    for sample in samples:
        by_register.setdefault(sample.register, []).append(Document.load(sample.path))
    return {
        "registers": [
            VoiceProfiler(name, documents).measure() for name, documents in by_register.items()
        ]
    }


def profile_summary(report: ProfileReport) -> str:
    parts = []
    for entry in report["registers"]:
        evidence = (
            f", low evidence: {'; '.join(entry['low_evidence'])}" if entry["low_evidence"] else ""
        )
        counts = f"{entry['samples']} samples, {entry['words']} words"
        parts.append(f"{entry['name']} ({counts}{evidence})")
    return "Registers: " + ", ".join(parts)


def run_profile(samples: list[Sample], out: Path) -> int:
    report = profile(samples)
    write_json(out, report)
    print(profile_summary(report))
    return 0


class CopyCheck:
    """Finds 6-word runs of an output that come from the exemplars but not from the input."""

    def __init__(self, against: list[Document], source: Document | None) -> None:
        self.against = set().union(*(self._grams(doc) for doc in against))
        self.source = self._grams(source) if source is not None else set()

    @staticmethod
    def _grams(doc: Document) -> set[tuple[str, ...]]:
        grams: set[tuple[str, ...]] = set()
        for block in prose_blocks(doc):
            keys = [token_key(token) for token in text_metrics.WORD_RE.findall(block.text)]
            grams.update(
                tuple(keys[start : start + COPY_RUN_WORDS])
                for start in range(len(keys) - COPY_RUN_WORDS + 1)
            )
        return grams

    def check(self, output: Document) -> CopyReport:
        runs = []
        for block in prose_blocks(output):
            tokens = list(text_metrics.WORD_RE.finditer(block.text))
            keys = [token_key(token.group()) for token in tokens]
            for first, last in self._copied_ranges(keys):
                start, end = tokens[first].start(), tokens[last - 1].end()
                runs.append(
                    CopiedRun(
                        " ".join(block.text[start:end].split()),
                        block.line + block.text.count("\n", 0, start),
                    )
                )
        logger.info("%s: %d copied runs", output.path, len(runs))
        return CopyReport(runs)

    def _copied_ranges(self, keys: list[str]) -> list[tuple[int, int]]:
        ranges: list[tuple[int, int]] = []
        for start in range(len(keys) - COPY_RUN_WORDS + 1):
            gram = tuple(keys[start : start + COPY_RUN_WORDS])
            if gram not in self.against or gram in self.source:
                continue
            end = start + COPY_RUN_WORDS
            if ranges and start < ranges[-1][1]:
                ranges[-1] = (ranges[-1][0], end)
            else:
                ranges.append((start, end))
        return ranges


def copy_check(output: Path, against: list[Path], input_path: Path | None) -> CopyReport:
    output_doc = Document.load(output)
    against_docs = [Document.load(path) for path in against]
    source = Document.load(input_path) if input_path is not None else None
    return CopyCheck(against_docs, source).check(output_doc)


def run_copy(output: Path, against: list[Path], input_path: Path | None) -> int:
    report = copy_check(output, against, input_path)
    print("\n".join(report.lines()))
    return report.exit_code


@dataclass(frozen=True)
class MarkerCap:
    marker: str
    pattern: re.Pattern[str]
    cap: float

    @classmethod
    def parse(cls, line: re.Match[str]) -> MarkerCap:
        rate = float(line.group("rate"))
        if literal := line.group("lit"):
            # Lowercased so `LOL` and `lol` lines share one pattern and merge.
            escaped = re.escape(literal.lower())
            return cls(literal, re.compile(rf"(?<!\w){escaped}(?!\w)", re.IGNORECASE), rate)
        category = line.group("cat")
        return cls(category, MARKER_RES[category], rate)


class MarkerCaps:
    """Marker lines of a voice profile, grouped by `## Constants` and `## Register:` section."""

    def __init__(self, text: str, source: str) -> None:
        self.source = source
        self.constants: list[MarkerCap] = []
        self.registers: dict[str, list[MarkerCap]] = {}
        self.everywhere: list[MarkerCap] = []
        section: list[MarkerCap] | None = None
        for line in text.split("\n"):
            if heading := SECTION_RE.match(line):
                section = self._section(heading.group(1))
            elif found := MARKER_LINE_RE.match(line):
                cap = MarkerCap.parse(found)
                self.everywhere.append(cap)
                if section is not None:
                    section.append(cap)
        logger.debug(
            "%s: %d marker lines, registers %s", source, len(self.everywhere), list(self.registers)
        )

    @classmethod
    def load(cls, path: Path) -> MarkerCaps:
        return cls(Document.load(path).text, str(path))

    def _section(self, title: str) -> list[MarkerCap] | None:
        if title == "Constants":
            return self.constants
        if register := REGISTER_SECTION_RE.fullmatch(title):
            return self.registers.setdefault(register.group(1).strip(), [])
        return None

    def select(self, register: str | None) -> list[MarkerCap]:
        if not self.registers:
            if register is not None:
                logger.warning(
                    "%s has no register sections; checking every marker line", self.source
                )
            return self._merged(self.everywhere)
        if register is None:
            # Constants hold across every register, so they are the safe subset without a name.
            return self._merged(self.constants)
        if register not in self.registers:
            raise InputError(f"register '{register}' not in {self.source}")
        return self._merged(self.constants + self.registers[register])

    @staticmethod
    def _merged(caps: list[MarkerCap]) -> list[MarkerCap]:
        # A later line for the same marker (the register's) overrides the earlier cap.
        merged: dict[str, MarkerCap] = {}
        for cap in caps:
            merged[cap.pattern.pattern] = cap
        return list(merged.values())


def allowed_occurrences(cap: float, words: int) -> int:
    """Rounded up so a short reply may use a marker once; a cap of 0 allows none."""
    # Rounded first so float noise (1.1 x 1000 / 100 = 11.000000000000002) can't add one.
    return math.ceil(round(cap * words / 100, 6))


def marker_check(doc: Document, profile_path: Path, register: str | None) -> VoiceCheck:
    caps = MarkerCaps.load(profile_path)
    selected = caps.select(register)
    if not selected:
        logger.info("%s has no marker lines to cap", profile_path)
    text = prose_text(doc)
    markers: list[MarkerCheckJson] = []
    for cap in selected:
        count = len(cap.pattern.findall(text))
        rate = text_metrics.per_100_words(count, doc.prose_words)
        allowed = allowed_occurrences(cap.cap, doc.prose_words)
        over = count > allowed
        if over:
            logger.info(
                "%s: marker %s at %.1f/100 words, cap %.1f", doc.path, cap.marker, rate, cap.cap
            )
        markers.append(
            {
                "marker": cap.marker,
                "cap": round(cap.cap, 3),
                "rate": rate,
                "count": count,
                "allowed": allowed,
                "over": over,
            }
        )
    return VoiceCheck(register if caps.registers else None, markers)
