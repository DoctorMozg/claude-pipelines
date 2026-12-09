from __future__ import annotations

import json
import logging
import math
import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

import text_metrics
import text_patterns
from text_patterns import Era, PatternRow, Tier
from text_prose import Document, InputError, Sentence, VoiceArgs, write_json

if TYPE_CHECKING:
    from text_voice import VoiceJson

logger = logging.getLogger(__name__)

# One contrast is a writer's choice; a second makes it a habit, so the cap replaces the tier rule.
ONE_PER_DOCUMENT_FAMILIES = frozenset({"contrastive"})
# Chatbot artifacts sit inside URLs and quotes, which the mask would blank.
UNMASKED_FAMILIES = frozenset({"chatbot-artifact"})
TIER_RANK: dict[Tier, int] = {"1": 0, "2": 1, "3": 2, "report": 3}
TIER2_PARAGRAPH_HITS = 2
# Tier-3 threshold max(3, floor(words x 0.03)) comes from avoid-ai-writing.
TIER3_MIN_HITS = 3
TIER3_HITS_PER_100_WORDS = 3

# Below 20 sentences A_n is too unstable to compare.
MIN_RHYTHM_SENTENCES = 20
BAND_MIN_WORDS = 8
BAND_MAX_WORDS = 20
# Noise allowances for the before/after compare, not targets a rewrite should aim at.
RHYTHM_TOLERANCE = 0.05
BAND_RISE_TOLERANCE = 0.10
COMMA_PERIOD_RISE_TOLERANCE = 0.10
COMMA_PERIOD_BREAKS_RE = re.compile(r"[:()?!]")
DIGIT_RE = re.compile(r"\d")

OPENER_MIN_REPEATS = 3
STACCATO_MAX_WORDS = 4
STACCATO_MIN_RUN = 3
SELF_ANSWER_MAX_WORDS = 6
CLOSER_MAX_WORDS = 8
# "This isn't about X. It's about Y." and "Not because X. Because Y." across two sentences.
SPLIT_DENIAL_RE = re.compile(
    r"\b(?:(?:is|are|was|were|does|do|did)(?:n['\u2019]t| not)|not) "
    r"(?:about|just|only|merely|because|mean|means)\b",
    re.IGNORECASE,
)
SPLIT_ASSERTION_RE = re.compile(
    r"^\W*(?:(?:it|they|this|that)(?:['\u2019]s| is| are| was| were| means?)\b|because\b)",
    re.IGNORECASE,
)
# "No meetings. No tickets." opens a "No X. No Y. Just Z." run.
NEGATOR_OPENER_RE = re.compile(r"^\W*(no|not|never|zero)\b", re.IGNORECASE)
NEGATOR_MAX_WORDS = 6
CLOSER_MIN_SENTENCES = 3
CLOSER_MIN_PARAGRAPHS = 2
COMPUTED_TARGETS = {
    "opener-repeat": "start these sentences differently, or merge them",
    "staccato-run": "join the short sentences, or keep the one that matters",
    "self-answered": "state the answer without posing the question",
    "aphoristic-closer": "end on the paragraph's last concrete point",
    "split-negation": "state the real point once, without the denied one",
    "negator-run": "say what it is; drop the denied items",
}
# Shape rules count words, not meaning, so the agent judges these hits.
COMPUTED_ACCEPTABLE = {
    "opener-repeat": "the shared opener is the name or label each sentence describes",
    "aphoristic-closer": "the sentence states a concrete fact, step or result, not a general truth",
}


class FamilyJson(TypedDict):
    hits: int
    flagged: int


class FindingJson(TypedDict):
    id: str
    family: str
    tier: Tier
    era: Era
    line: int
    span: str
    sentence: str
    target: str
    acceptable: str


class RhythmJson(TypedDict):
    sentences: int
    burstiness: float | None
    band_8_20_share: float | None
    median: float | None
    p90: float | None


class StyleJson(TypedDict):
    contraction_ratio: float | None
    commas_per_100_words: float
    question_rate: float
    comma_period_share: float | None


class BaselineJson(TypedDict):
    file: str
    pattern_density_before: float
    findings_before: int
    introduced: list[str]
    rhythm_regressed: bool
    reasons: list[str]
    burstiness_before: float | None
    band_8_20_share_before: float | None
    clean_kept: int
    clean_total: int


class FindingsJson(TypedDict):
    file: str
    words: int
    sentences: int
    paragraphs: int
    pattern_density: float
    families: dict[str, FamilyJson]
    findings: list[FindingJson]
    rhythm: RhythmJson
    style: StyleJson
    clean_sentences: list[str]
    baseline: BaselineJson | None
    voice: VoiceJson | None


@dataclass(frozen=True)
class Hit:
    """One match in one sentence; `start`/`end` index both `Sentence.text` and `masked`."""

    family: str
    tier: Tier
    era: Era
    target: str
    acceptable: str
    sentence: int
    start: int
    end: int
    rank: int = 0

    @classmethod
    def of_row(cls, row: PatternRow, sentence: int, match: re.Match[str], rank: int) -> Hit:
        return cls(
            row.family,
            row.tier,
            row.era,
            row.target,
            row.acceptable,
            sentence,
            match.start(),
            match.end(),
            rank,
        )

    @property
    def weight(self) -> float:
        return text_patterns.ERA_WEIGHTS[self.era]

    def overlaps(self, other: Hit) -> bool:
        return self.start < other.end and other.start < self.end


def without_overlaps(hits: list[Hit]) -> list[Hit]:
    """Keep one hit per overlapping span: the higher tier, then the earlier row.

    Capped families dedupe only among themselves: a lone one is unflagged and would hide a tell.
    """
    kept: list[Hit] = []
    for hit in sorted(hits, key=lambda hit: (TIER_RANK[hit.tier], hit.rank, hit.start)):
        capped = hit.family in ONE_PER_DOCUMENT_FAMILIES
        if any(
            hit.overlaps(other) and (other.family in ONE_PER_DOCUMENT_FAMILIES) == capped
            for other in kept
        ):
            logger.debug("dropped %s hit overlapping a kept span", hit.family)
            continue
        kept.append(hit)
    return sorted(kept, key=lambda hit: hit.start)


def row_hits(doc: Document, rows: list[PatternRow]) -> list[Hit]:
    hits: list[Hit] = []
    for index, sentence in enumerate(doc.sentences):
        found = [
            Hit.of_row(row, index, match, rank)
            for rank, row in enumerate(rows)
            for match in row.regex.finditer(
                sentence.text if row.family in UNMASKED_FAMILIES else sentence.masked
            )
        ]
        hits += without_overlaps(found)
    return hits


def flag(hits: list[Hit], doc: Document) -> list[Hit]:
    """Hits that become findings under the tier rules; report-tier hits are always listed."""
    capped = Counter(hit.family for hit in hits if hit.family in ONE_PER_DOCUMENT_FAMILIES)
    tiered = [hit for hit in hits if hit.family not in ONE_PER_DOCUMENT_FAMILIES]
    tier2_by_paragraph = Counter(
        doc.sentences[hit.sentence].block for hit in tiered if hit.tier == "2"
    )
    tier3_hits = sum(1 for hit in tiered if hit.tier == "3")
    tier3_threshold = max(TIER3_MIN_HITS, doc.prose_words * TIER3_HITS_PER_100_WORDS // 100)
    tier3_on = tier3_hits >= tier3_threshold
    logger.debug(
        "tier-3 hits %d against threshold %d: %s",
        tier3_hits,
        tier3_threshold,
        "flagged" if tier3_on else "not flagged",
    )

    def flagged(hit: Hit) -> bool:
        if hit.family in ONE_PER_DOCUMENT_FAMILIES:
            return capped[hit.family] > 1
        if hit.tier == "2":
            return tier2_by_paragraph[doc.sentences[hit.sentence].block] >= TIER2_PARAGRAPH_HITS
        if hit.tier == "3":
            return tier3_on
        return True

    return [hit for hit in hits if flagged(hit)]


class ShapeRules:
    """Sentence-shape tells no single row can see; each fires as a tier-1 timeless finding."""

    def __init__(self, doc: Document) -> None:
        self.doc = doc
        self.paragraphs: dict[int, list[int]] = defaultdict(list)
        for index, sentence in enumerate(doc.sentences):
            # Headings are labels and blockquotes are someone else's words.
            if not sentence.is_heading and doc.blocks[sentence.block].kind != "blockquote":
                self.paragraphs[sentence.block].append(index)

    def hits(self) -> list[Hit]:
        return [
            *self.opener_repeat(),
            *self.staccato_run(),
            *self.self_answered(),
            *self.aphoristic_closer(),
            *self.split_negation(),
            *self.negator_run(),
        ]

    def _hit(self, family: str, index: int, span: tuple[int, int] | None = None) -> Hit:
        start, end = span or (0, len(self.doc.sentences[index].text))
        acceptable = COMPUTED_ACCEPTABLE.get(family, "")
        return Hit(family, "1", "timeless", COMPUTED_TARGETS[family], acceptable, index, start, end)

    def _opener(self, index: int, count: int) -> tuple[str, tuple[int, int]] | None:
        found = list(text_metrics.WORD_RE.finditer(self.doc.sentences[index].text))[:count]
        if len(found) < count:
            return None
        key = " ".join(match.group().lower() for match in found)
        return key, (found[0].start(), found[-1].end())

    def _repeated(self, members: list[int], count: int) -> dict[int, tuple[int, int]]:
        groups: dict[str, list[tuple[int, tuple[int, int]]]] = defaultdict(list)
        for index in members:
            if opener := self._opener(index, count):
                groups[opener[0]].append((index, opener[1]))
        return {
            index: span
            for group in groups.values()
            if len(group) >= OPENER_MIN_REPEATS
            for index, span in group
        }

    def opener_repeat(self) -> list[Hit]:
        spans: dict[int, tuple[int, int]] = {}
        for members in self.paragraphs.values():
            spans.update(self._repeated(members, 1))
        everywhere = [index for members in self.paragraphs.values() for index in members]
        spans.update(self._repeated(everywhere, 2))
        return [self._hit("opener-repeat", index, span) for index, span in sorted(spans.items())]

    def staccato_run(self) -> list[Hit]:
        hits: list[Hit] = []
        for members in self.paragraphs.values():
            run: list[int] = []
            for index in [*members, -1]:
                if index >= 0 and self.doc.sentences[index].words <= STACCATO_MAX_WORDS:
                    run.append(index)
                    continue
                if len(run) >= STACCATO_MIN_RUN:
                    hits += [self._hit("staccato-run", member) for member in run]
                run = []
        return hits

    def self_answered(self) -> list[Hit]:
        hits: list[Hit] = []
        for members in self.paragraphs.values():
            for question, answer in pairwise(members):
                asked = self.doc.sentences[question]
                if (
                    asked.words <= SELF_ANSWER_MAX_WORDS
                    and text_metrics.unit_end(asked.text) == "?"
                    and text_metrics.unit_end(self.doc.sentences[answer].text) != "?"
                ):
                    hits.append(self._hit("self-answered", question))
        return hits

    def _is_closer(self, index: int) -> bool:
        sentence = self.doc.sentences[index]
        return sentence.words <= CLOSER_MAX_WORDS and not DIGIT_RE.search(sentence.text)

    def aphoristic_closer(self) -> list[Hit]:
        eligible = [m for m in self.paragraphs.values() if len(m) >= CLOSER_MIN_SENTENCES]
        closers = [members[-1] for members in eligible if self._is_closer(members[-1])]
        if len(eligible) < CLOSER_MIN_PARAGRAPHS or 2 * len(closers) < len(eligible):
            return []
        logger.debug("aphoristic closers in %d of %d paragraphs", len(closers), len(eligible))
        return [self._hit("aphoristic-closer", index) for index in closers]

    def split_negation(self) -> list[Hit]:
        hits: list[Hit] = []
        for members in self.paragraphs.values():
            for denial, assertion in pairwise(members):
                if SPLIT_DENIAL_RE.search(self.doc.sentences[denial].masked) and (
                    SPLIT_ASSERTION_RE.match(self.doc.sentences[assertion].masked)
                ):
                    hits.append(self._hit("split-negation", denial))
        return hits

    def negator_run(self) -> list[Hit]:
        flagged: set[int] = set()
        for members in self.paragraphs.values():
            for first, second in pairwise(members):
                a, b = self.doc.sentences[first], self.doc.sentences[second]
                if (
                    max(a.words, b.words) <= NEGATOR_MAX_WORDS
                    and (word := _negator(a.text)) is not None
                    and word == _negator(b.text)
                ):
                    flagged |= {first, second}
        return [self._hit("negator-run", index) for index in sorted(flagged)]


def _negator(text: str) -> str | None:
    match = NEGATOR_OPENER_RE.match(text)
    return match.group(1).lower() if match else None


def burstiness(lengths: list[int]) -> float:
    """Kim & Jo corrected burstiness A_n (Eq. 22) of sentence word counts."""
    n = len(lengths)
    ratio = statistics.pstdev(lengths) / statistics.mean(lengths)
    root_up, root_down = math.sqrt(n + 1), math.sqrt(n - 1)
    return (root_up * ratio - root_down) / ((root_up - 2) * ratio + root_down)


def rhythm(lengths: list[int]) -> RhythmJson:
    n = len(lengths)
    if n < MIN_RHYTHM_SENTENCES:
        return {
            "sentences": n,
            "burstiness": None,
            "band_8_20_share": None,
            "median": None,
            "p90": None,
        }
    in_band = sum(1 for length in lengths if BAND_MIN_WORDS <= length <= BAND_MAX_WORDS)
    return {
        "sentences": n,
        "burstiness": round(burstiness(lengths), 3),
        "band_8_20_share": round(in_band / n, 3),
        "median": round(float(statistics.median(lengths)), 3),
        "p90": text_metrics.nearest_rank_p90(lengths),
    }


def is_comma_period(text: str) -> bool:
    """Ends in `.` with no colon, parenthesis or inner `?`/`!`; banned marks are neutral."""
    if text_metrics.unit_end(text) != ".":
        return False
    body = text_metrics.TRAILING_CLOSERS_RE.sub("", text)[:-1]
    return not COMMA_PERIOD_BREAKS_RE.search(body)


def style(sentences: list[Sentence]) -> StyleJson:
    n = len(sentences)
    words = sum(sentence.words for sentence in sentences)
    texts = [sentence.text for sentence in sentences]
    commas = sum(text.count(",") for text in texts)
    questions = sum(text_metrics.unit_end(text) == "?" for text in texts)
    comma_period = sum(is_comma_period(text) for text in texts)
    return {
        "contraction_ratio": text_metrics.contraction_ratio(texts),
        "commas_per_100_words": text_metrics.per_100_words(commas, words),
        "question_rate": text_metrics.share(questions, n),
        "comma_period_share": round(comma_period / n, 3) if n >= MIN_RHYTHM_SENTENCES else None,
    }


@dataclass(frozen=True)
class ScanReport:
    doc: Document
    pattern_density: float
    families: dict[str, FamilyJson]
    findings: list[FindingJson]
    rhythm: RhythmJson
    style: StyleJson
    clean_sentences: list[str]

    def to_json(self, baseline: BaselineJson | None, voice: VoiceJson | None) -> FindingsJson:
        return {
            "file": str(self.doc.path),
            "words": self.doc.prose_words,
            "sentences": len(self.doc.sentences),
            "paragraphs": len({s.block for s in self.doc.sentences if not s.is_heading}),
            "pattern_density": self.pattern_density,
            "families": self.families,
            "findings": self.findings,
            "rhythm": self.rhythm,
            "style": self.style,
            "clean_sentences": self.clean_sentences,
            "baseline": baseline,
            "voice": voice,
        }

    def summary_line(self) -> str:
        count = len(self.findings)
        return (
            f"Pattern density: {self.pattern_density:,.1f} per 1,000 words "
            f"({count} finding{'' if count == 1 else 's'}, {self.doc.prose_words:,} words)"
        )


def finding_json(doc: Document, hit: Hit, number: int) -> FindingJson:
    sentence = doc.sentences[hit.sentence]
    return {
        "id": f"F{number}",
        "family": hit.family,
        "tier": hit.tier,
        "era": hit.era,
        "line": sentence.line,
        "span": sentence.text[hit.start : hit.end],
        "sentence": sentence.text,
        "target": hit.target,
        "acceptable": hit.acceptable,
    }


def scan(doc: Document, rows: list[PatternRow]) -> ScanReport:
    hits = [*row_hits(doc, rows), *ShapeRules(doc).hits()]
    flagged = sorted(flag(hits, doc), key=lambda hit: (hit.sentence, hit.start, hit.family))
    counts: dict[str, FamilyJson] = {}
    for hit in hits:
        counts.setdefault(hit.family, {"hits": 0, "flagged": 0})["hits"] += 1
    for hit in flagged:
        counts[hit.family]["flagged"] += 1
    edited = [hit for hit in flagged if hit.tier != "report"]
    words = doc.prose_words
    density = round(sum(hit.weight for hit in edited) / words * 1000, 3) if words else 0.0
    marked = {hit.sentence for hit in edited}
    rhythm_sentences = [sentence for sentence in doc.sentences if not sentence.is_heading]
    logger.debug(
        "%s: %d hits, %d flagged, density %.3f", doc.path, len(hits), len(flagged), density
    )
    return ScanReport(
        doc,
        density,
        dict(sorted(counts.items())),
        [finding_json(doc, hit, number) for number, hit in enumerate(flagged, start=1)],
        rhythm([sentence.words for sentence in rhythm_sentences]),
        style(rhythm_sentences),
        [sentence.text for index, sentence in enumerate(doc.sentences) if index not in marked],
    )


@dataclass(frozen=True)
class BaselineDelta:
    before: FindingsJson
    after: ScanReport
    introduced: list[FindingJson]
    rhythm_skipped: bool
    reasons: list[str]
    clean_kept: int

    @property
    def exit_code(self) -> int:
        return 1 if self.introduced or self.reasons else 0

    def to_json(self) -> BaselineJson:
        return {
            "file": self.before["file"],
            "pattern_density_before": self.before["pattern_density"],
            "findings_before": len(self.before["findings"]),
            "introduced": [finding["id"] for finding in self.introduced],
            "rhythm_regressed": bool(self.reasons),
            "reasons": self.reasons,
            "burstiness_before": self.before["rhythm"]["burstiness"],
            "band_8_20_share_before": self.before["rhythm"]["band_8_20_share"],
            "clean_kept": self.clean_kept,
            "clean_total": len(self.before["clean_sentences"]),
        }

    def lines(self) -> list[str]:
        lines = [
            f"Pattern density: {self.before['pattern_density']:,.1f} to "
            f"{self.after.pattern_density:,.1f} per 1,000 words",
            f"Findings: {len(self.before['findings'])} to {len(self.after.findings)}",
            f"Introduced: {len(self.introduced) or 'none'}",
        ]
        lines += [
            f'introduced {finding["family"]}: "{finding["span"]}" (line {finding["line"]})'
            for finding in self.introduced
        ]
        before, after = self.before["rhythm"]["burstiness"], self.after.rhythm["burstiness"]
        if self.rhythm_skipped or before is None or after is None:
            lines.append(f"Rhythm: skipped (fewer than {MIN_RHYTHM_SENTENCES} sentences)")
        else:
            lines.append(f"Rhythm: burstiness {before:.3f} to {after:.3f}")
        lines += [f"rhythm {reason}" for reason in self.reasons]
        lines.append(
            f"Clean sentences kept: {self.clean_kept}/{len(self.before['clean_sentences'])}"
        )
        return lines


def family_rose(before: dict[str, FamilyJson], family: str, after: FamilyJson) -> bool:
    """More flagged and more raw hits; a flagged rise alone can come from a shorter text."""
    counts = before.get(family, {"hits": 0, "flagged": 0})
    return after["flagged"] > counts["flagged"] and after["hits"] > counts["hits"]


def rhythm_reasons(after: ScanReport, before: FindingsJson) -> list[str]:
    reasons = []
    burst_before, burst_after = before["rhythm"]["burstiness"], after.rhythm["burstiness"]
    if (
        burst_before is not None
        and burst_after is not None
        and burst_after < burst_before - RHYTHM_TOLERANCE
    ):
        reasons.append("burstiness fell")
    band_before, band_after = before["rhythm"]["band_8_20_share"], after.rhythm["band_8_20_share"]
    if (
        band_before is not None
        and band_after is not None
        and band_after > band_before + BAND_RISE_TOLERANCE
    ):
        reasons.append("more sentences in the 8-20 word band")
    share_before = before["style"]["comma_period_share"]
    share_after = after.style["comma_period_share"]
    # Rounded first, so a 0.30 -> 0.40 rise counts as exactly the tolerance.
    if (
        share_before is not None
        and share_after is not None
        and round(share_after - share_before, 3) >= COMMA_PERIOD_RISE_TOLERANCE
    ):
        reasons.append("comma-and-period monotone")
    return reasons


def compare(after: ScanReport, before: FindingsJson) -> BaselineDelta:
    seen = {(finding["family"], finding["span"].lower()) for finding in before["findings"]}
    # Unflagged input hits are listed in neither findings nor spans, but their sentences
    # are: an unchanged sentence can't carry a tell the rewrite added.
    input_sentences = {*before["clean_sentences"], *(f["sentence"] for f in before["findings"])}
    rose = {
        family
        for family, counts in after.families.items()
        if family_rose(before["families"], family, counts)
    }
    introduced = [
        finding
        for finding in after.findings
        if finding["family"] in rose
        and (finding["family"], finding["span"].lower()) not in seen
        and finding["sentence"] not in input_sentences
    ]
    skipped = min(after.rhythm["sentences"], before["rhythm"]["sentences"]) < MIN_RHYTHM_SENTENCES
    reasons = [] if skipped else rhythm_reasons(after, before)
    after_sentences = {sentence.text for sentence in after.doc.sentences}
    after_text = " ".join(after.doc.text.split())
    kept = sum(
        1 for text in before["clean_sentences"] if text in after_sentences or text in after_text
    )
    if introduced or reasons:
        logger.info("%s: %d introduced, rhythm %s", after.doc.path, len(introduced), reasons)
    return BaselineDelta(before, after, introduced, skipped, reasons, kept)


def is_number(value: object, nullable: bool = False) -> bool:
    if value is None:
        return nullable
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def is_findings(data: object) -> bool:
    """Checks the fields `compare` reads, so a stray JSON file fails here and not mid-compare."""
    if not isinstance(data, dict):
        return False
    findings, families = data.get("findings"), data.get("families")
    rhythm, style, clean = data.get("rhythm"), data.get("style"), data.get("clean_sentences")
    return (
        isinstance(data.get("file"), str)
        and is_number(data.get("pattern_density"))
        and isinstance(findings, list)
        and all(
            isinstance(item, dict)
            and isinstance(item.get("family"), str)
            and isinstance(item.get("span"), str)
            for item in findings
        )
        and isinstance(families, dict)
        and all(
            isinstance(item, dict)
            and isinstance(item.get("hits"), int)
            and isinstance(item.get("flagged"), int)
            for item in families.values()
        )
        and isinstance(rhythm, dict)
        and isinstance(rhythm.get("sentences"), int)
        and all(
            key in rhythm and is_number(rhythm[key], nullable=True)
            for key in ("burstiness", "band_8_20_share")
        )
        and isinstance(style, dict)
        and "comma_period_share" in style
        and is_number(style["comma_period_share"], nullable=True)
        and isinstance(clean, list)
        and all(isinstance(text, str) for text in clean)
    )


def load_baseline(path: Path) -> FindingsJson:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        logger.debug("reading %s failed: %s", path, error)
        raise InputError(f"cannot read {path}") from error
    except ValueError as error:
        logger.debug("%s is not JSON: %s", path, error)
        raise InputError(f"{path} is not a findings JSON file") from error
    if not is_findings(data):
        raise InputError(f"{path} is not a findings JSON file")
    return cast(FindingsJson, data)


def run(
    file: Path, patterns: list[Path], baseline: Path | None, out: Path, voice: VoiceArgs | None
) -> int:
    doc = Document.load(file)
    rows = text_patterns.load(patterns)
    before = load_baseline(baseline) if baseline is not None else None
    report = scan(doc, rows)
    delta = compare(report, before) if before is not None else None
    check = None
    if voice is not None:
        # Loaded on demand, like the CLI's subcommand modules: a plain scan needs no profile code.
        import text_voice

        check = text_voice.marker_check(doc, voice.profile, voice.register)
    write_json(
        out,
        report.to_json(
            delta.to_json() if delta is not None else None,
            check.to_json() if check is not None else None,
        ),
    )
    lines = delta.lines() if delta is not None else [report.summary_line()]
    if check is not None:
        lines += check.lines()
    print("\n".join(lines))
    return max(
        delta.exit_code if delta is not None else 0, check.exit_code if check is not None else 0
    )
