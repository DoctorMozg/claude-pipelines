from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import text_metrics

logger = logging.getLogger(__name__)

BlockKind = Literal[
    "heading", "paragraph", "list_item", "blockquote", "code", "table", "frontmatter"
]
NON_PROSE_KINDS = frozenset({"code", "table", "frontmatter"})

FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
THEMATIC_BREAK_RE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
LIST_ITEM_RE = re.compile(r"^[ \t]*(?:([-*+])|(\d{1,9})[.)])[ \t]+(.*)$")
BLOCKQUOTE_RE = re.compile(r"^ {0,3}> ?(.*)$")
TABLE_RE = re.compile(r"^[ \t]*\|")
FRONTMATTER_END = frozenset({"---", "..."})

CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)", re.DOTALL)
# Trailing sentence punctuation stays outside the URL so it can still end the sentence.
URL_RE = re.compile(r"(?:https?://|mailto:)[^\s<>]*[^\s<>.,;:!?'\")\]]", re.IGNORECASE)
QUOTE_RE = re.compile(
    '"[^"]*"'
    "|\N{LEFT DOUBLE QUOTATION MARK}[^\N{RIGHT DOUBLE QUOTATION MARK}]*"
    "\N{RIGHT DOUBLE QUOTATION MARK}"
    "|\N{DOUBLE LOW-9 QUOTATION MARK}"
    "[^\N{LEFT DOUBLE QUOTATION MARK}\N{RIGHT DOUBLE QUOTATION MARK}]*"
    "[\N{LEFT DOUBLE QUOTATION MARK}\N{RIGHT DOUBLE QUOTATION MARK}]"
    "|\N{LEFT-POINTING DOUBLE ANGLE QUOTATION MARK}"
    "[^\N{RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK}]*"
    "\N{RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK}"
)
# Closing quotes and brackets may sit between the end mark and the whitespace (`"Go." Then`).
BOUNDARY_RE = re.compile(
    "[.?!][\"'\N{RIGHT DOUBLE QUOTATION MARK}\N{RIGHT SINGLE QUOTATION MARK}"
    "\N{RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK})\\]]*(\\s+)"
)
OPENING_QUOTES = (
    "\"'\N{LEFT DOUBLE QUOTATION MARK}\N{LEFT SINGLE QUOTATION MARK}"
    "\N{LEFT-POINTING DOUBLE ANGLE QUOTATION MARK}\N{DOUBLE LOW-9 QUOTATION MARK}"
)


class InputError(Exception):
    """Unusable input or arguments; the message is the single line shown to the user."""


def read_text(path: Path) -> str:
    """Read a UTF-8 file; an unreadable or non-UTF-8 file is an InputError."""
    try:
        data = path.read_bytes()
    except OSError as error:
        logger.debug("reading %s failed: %s", path, error)
        raise InputError(f"cannot read {path}") from error
    try:
        # utf-8-sig drops a leading byte-order mark that would otherwise glue onto word one.
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise InputError(f"{path} is not UTF-8 text") from error


def write_json(path: Path, data: object) -> None:
    """Write `data` as indented UTF-8 JSON; an unwritable path is an InputError."""
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as error:
        logger.debug("writing %s failed: %s", path, error)
        raise InputError(f"cannot write {path}") from error


@dataclass(frozen=True)
class VoiceArgs:
    profile: Path
    register: str | None


@dataclass(frozen=True)
class Sample:
    register: str
    path: Path


@dataclass(frozen=True)
class Block:
    kind: BlockKind
    text: str
    line: int


@dataclass(frozen=True)
class Sentence:
    text: str
    masked: str
    line: int
    block: int
    words: int
    is_heading: bool


def _blank(text: str, *patterns: re.Pattern[str]) -> str:
    for pattern in patterns:
        text = pattern.sub(lambda match: re.sub(r"[^\n]", " ", match.group()), text)
    return text


def mask(text: str) -> str:
    """Blank inline code, URLs and double-quoted spans to spaces of the same length."""
    return _blank(text, CODE_SPAN_RE, URL_RE, QUOTE_RE)


class BlockReader:
    """Splits markdown into blocks; a small subset of CommonMark, enough to find the prose."""

    def __init__(self, text: str) -> None:
        self.lines = text.split("\n") if text else []
        self.index = 0
        self.blocks: list[Block] = []

    def read(self) -> list[Block]:
        self._frontmatter()
        while self.index < len(self.lines):
            line = self.lines[self.index]
            if not line.strip() or THEMATIC_BREAK_RE.match(line):
                self.index += 1
            elif fence := FENCE_RE.match(line):
                self._code(fence.group(1))
            elif heading := HEADING_RE.match(line):
                self._add("heading", (heading.group(1) or "").strip(), 1)
            elif TABLE_RE.match(line):
                self._table()
            elif quote := BLOCKQUOTE_RE.match(line):
                self._continued("blockquote", quote.group(1))
            elif item := LIST_ITEM_RE.match(line):
                self._continued("list_item", item.group(3))
            else:
                self._continued("paragraph", line)
        return self.blocks

    def _add(self, kind: BlockKind, text: str, consumed: int) -> None:
        self.blocks.append(Block(kind, text, self.index + 1))
        self.index += consumed

    def _frontmatter(self) -> None:
        if not self.lines or self.lines[0].strip() != "---":
            return
        for end in range(1, len(self.lines)):
            if self.lines[end].strip() in FRONTMATTER_END:
                self._add("frontmatter", "\n".join(self.lines[1:end]), end + 1)
                return

    def _code(self, fence: str) -> None:
        closing = re.compile(rf"^[ \t]*{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$")
        end = self.index + 1
        while end < len(self.lines) and not closing.match(self.lines[end]):
            end += 1
        if end == len(self.lines):
            logger.debug("unclosed code fence at line %d runs to the end", self.index + 1)
        self._add("code", "\n".join(self.lines[self.index + 1 : end]), end + 1 - self.index)

    def _table(self) -> None:
        end = self.index
        while end < len(self.lines) and TABLE_RE.match(self.lines[end]):
            end += 1
        self._add("table", "\n".join(self.lines[self.index : end]), end - self.index)

    def _continued(self, kind: BlockKind, first: str) -> None:
        parts = [first.strip()]
        end = self.index + 1
        while end < len(self.lines):
            line = self.lines[end]
            if kind == "blockquote" and (quote := BLOCKQUOTE_RE.match(line)):
                parts.append(quote.group(1).strip())
            elif self._starts_block(line):
                break
            else:
                parts.append(line.strip())
            end += 1
        self._add(kind, "\n".join(parts), end - self.index)

    @staticmethod
    def _starts_block(line: str) -> bool:
        if not line.strip() or THEMATIC_BREAK_RE.match(line):
            return True
        if FENCE_RE.match(line) or HEADING_RE.match(line) or TABLE_RE.match(line):
            return True
        if BLOCKQUOTE_RE.match(line):
            return True
        item = LIST_ITEM_RE.match(line)
        # As in CommonMark, only `1.` starts an ordered list mid-paragraph, so a wrapped
        # line beginning with a year (`2019. Then`) stays in its sentence.
        return item is not None and (item.group(1) is not None or item.group(2) == "1")


def split_sentences(text: str) -> Iterator[tuple[int, str]]:
    """Yield (offset, sentence) pairs; boundaries inside inline code or URLs are ignored."""
    guarded = _blank(text, CODE_SPAN_RE, URL_RE)
    start = 0
    for boundary in BOUNDARY_RE.finditer(guarded):
        after = boundary.end()
        following = text[after : after + 1]
        if following and (
            following.isupper() or following.isdigit() or following in OPENING_QUOTES
        ):
            yield start, text[start : boundary.start(1)]
            start = after
    yield start, text[start:]


def block_sentences(block: Block, index: int) -> list[Sentence]:
    if block.kind in NON_PROSE_KINDS:
        return []
    pieces: Iterable[tuple[int, str]] = (
        [(0, block.text)] if block.kind == "heading" else split_sentences(block.text)
    )
    sentences = []
    for offset, piece in pieces:
        text = " ".join(piece.split())
        count = text_metrics.words(text)
        if not count:
            continue
        lead = len(piece) - len(piece.lstrip())
        line = block.line + block.text.count("\n", 0, offset + lead)
        # Quoted material is someone else's words, so the scanner sees nothing in a blockquote.
        masked = " " * len(text) if block.kind == "blockquote" else mask(text)
        sentences.append(
            Sentence(text, masked, line, index, count, is_heading=block.kind == "heading")
        )
    return sentences


@dataclass(frozen=True)
class Document:
    path: Path
    text: str
    blocks: list[Block]
    sentences: list[Sentence]

    @property
    def prose_words(self) -> int:
        return sum(sentence.words for sentence in self.sentences)

    @classmethod
    def parse(cls, path: Path, text: str) -> Document:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        blocks = BlockReader(text).read()
        sentences = [
            sentence
            for index, block in enumerate(blocks)
            for sentence in block_sentences(block, index)
        ]
        logger.debug("%s: %d blocks, %d sentences", path, len(blocks), len(sentences))
        return cls(path, text, blocks, sentences)

    @classmethod
    def load(cls, path: Path) -> Document:
        return cls.parse(path, read_text(path))
