#!/usr/bin/env python3
"""Print the plan slice for one or more work units, or named `## ` sections of a file."""

import argparse
import re
import sys
from pathlib import Path

FENCE_OPEN = re.compile(r"^\s*(`{3,}|~{3,})")
HEADING = re.compile(r"^(#{1,6}) (.*)$")
UNIT_HEADING = re.compile(r"^(WU-\d+)(?![\w-])")
UNIT_ID = re.compile(r"^WU-\d+$")
UNIT_TOKEN = re.compile(r"WU-\d+")
LIST_MARKER = re.compile(r"^(?:[-*+] |\d+\. )")
TAG = re.compile(r"^(?:[-*+] |\d+\. )?(?:\[[ xX]\] )?(WU-\d+(?:, WU-\d+)*):")
SEPARATOR = re.compile(r"^\|[\s:|-]+\|\s*$")
INTERFACE = re.compile(r"^(\s*)([-*+] )?\*\*Interface\*\*")
CODE_SPAN = re.compile(r"`[^`]*`")
REQUIRED = (
    "Work Units",
    "Shared Contracts",
    "Test Strategy",
    "Verification Criteria",
    "Integration Points",
)
NONE = "None in plan."

Span = tuple[int, int]


class PlanSliceError(Exception):
    """A selection failed; the caller falls back to the whole file."""


class PlanDocument:
    def __init__(self, name: str, text: str) -> None:
        self.name = name
        self.lines = text.replace("\r\n", "\n").split("\n")
        self.fenced = [False] * len(self.lines)
        self.opens: set[int] = set()
        fence = ""
        for i, line in enumerate(self.lines):
            if not fence:
                match = FENCE_OPEN.match(line)
                if match:
                    fence = match.group(1)
                    self.opens.add(i)
                    self.fenced[i] = True
                continue
            self.fenced[i] = True
            stripped = line.strip()
            if len(stripped) >= len(fence) and stripped == fence[0] * len(stripped):
                fence = ""

    def heading(self, i: int) -> tuple[int, str] | None:
        match = None if self.fenced[i] else HEADING.match(self.lines[i])
        return (len(match.group(1)), match.group(2).strip()) if match else None

    def end_of(self, start: int, max_level: int) -> int:
        for i in range(start + 1, len(self.lines)):
            heading = self.heading(i)
            if heading and heading[0] <= max_level:
                return i
        return len(self.lines)

    def section(self, name: str) -> Span | None:
        for i in range(len(self.lines)):
            if self.heading(i) == (2, name):
                return i, self.end_of(i, 2)
        return None

    def unit_headings(self, unit_id: str) -> list[int]:
        found = []
        for i in range(len(self.lines)):
            heading = self.heading(i)
            if heading and heading[0] == 3:
                match = UNIT_HEADING.match(heading[1])
                if match and match.group(1) == unit_id:
                    found.append(i)
        return found

    def unit(self, unit_id: str) -> Span:
        found = self.unit_headings(unit_id)
        if not found:
            raise PlanSliceError(f'{self.name}: no "### {unit_id}" heading')
        if len(found) > 1:
            raise PlanSliceError(f'{self.name}: {len(found)} "### {unit_id}" headings')
        return found[0], self.end_of(found[0], 3)

    def check_envelopes(self) -> None:
        for line in self.lines:
            bare = CODE_SPAN.sub("", line)
            if bare.count("<untrusted-content>") != bare.count("</untrusted-content>"):
                raise PlanSliceError(
                    f"{self.name}: multi-line untrusted-content envelope; use the whole file"
                )

    def text(self, start: int, end: int) -> str:
        return "\n".join(self.lines[start:end]).strip("\n")


def cells(line: str) -> list[str]:
    """Split a table line on `|` that is neither escaped nor inside an inline code span."""
    body = line.strip().removeprefix("|")
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    result: list[str] = []
    current, i = "", 0
    while i < len(body):
        char = body[i]
        if char == "`":
            run = len(body[i:]) - len(body[i:].lstrip("`"))
            close = re.compile(rf"(?<!`){'`' * run}(?!`)").search(body, i + run)
            stop = close.end() if close else i + run
            current += body[i:stop]
            i = stop
            continue
        if char == "|" and (i == 0 or body[i - 1] != "\\"):
            result.append(current)
            current = ""
        else:
            current += char
        i += 1
    return [*result, current]


def _owned(owners: list[str], unit_ids: list[str]) -> bool:
    return not owners or any(unit_id in owners for unit_id in unit_ids)


def _row_owners(row: str, width: int, column: int | None) -> list[str]:
    row_cells = cells(row)
    if column is None or len(row_cells) != width:
        return []
    return UNIT_TOKEN.findall(row_cells[column])


def _kept_entries(doc: PlanDocument, span: Span, unit_ids: list[str]) -> str:
    chunks: list[str] = []
    group = ""

    def keep(text: str) -> None:
        nonlocal group
        if group:
            chunks.append(f"**{group}**")
            group = ""
        chunks.append(text)

    def plain(j: int) -> bool:
        line = doc.lines[j]
        return bool(
            line.strip()
            and not doc.fenced[j]
            and not line.startswith("|")
            and not doc.heading(j)
            and not LIST_MARKER.match(line)
        )

    i, end, under_heading = span[0] + 1, span[1], True
    while i < end:
        line, j = doc.lines[i], i + 1
        heading = doc.heading(i)
        if heading:
            group = heading[1]
            i, under_heading = j, True
            continue
        if doc.fenced[i]:
            while j < end and doc.fenced[j] and j not in doc.opens:
                j += 1
            keep(doc.text(i, j))
        elif line.startswith("|"):
            while j < end and doc.lines[j].startswith("|") and not doc.fenced[j]:
                j += 1
            header = cells(line)
            column = next((k for k, c in enumerate(header) if c.strip() == "Work Unit"), None)
            first_row = i + 2 if i + 1 < j and SEPARATOR.match(doc.lines[i + 1]) else i + 1
            rows = [
                row
                for row in doc.lines[first_row:j]
                if _owned(_row_owners(row, len(header), column), unit_ids)
            ]
            if rows:
                keep("\n".join([*doc.lines[i:first_row], *rows]))
        elif line.strip():
            preamble = under_heading and not LIST_MARKER.match(line)
            while j < end and plain(j):
                j += 1
            tag = None if preamble else TAG.match(line.strip())
            if _owned(UNIT_TOKEN.findall(tag.group(1)) if tag else [], unit_ids):
                keep(doc.text(i, j))
        i, under_heading = j, False
    return "\n\n".join(chunks) or NONE


def _interface(doc: PlanDocument, span: Span) -> str:
    start, end = span
    for i in range(start + 1, end):
        match = None if doc.fenced[i] else INTERFACE.match(doc.lines[i])
        if not match:
            continue
        indent, j = len(match.group(1)), i + 1
        while j < end:
            line = doc.lines[j]
            if line.strip() and len(line) - len(line.lstrip()) <= indent:
                break
            j += 1
        return doc.lines[start] + "\n" + doc.text(i, j)
    return doc.text(start, end)


def _dependencies(doc: PlanDocument, span: Span) -> list[str]:
    start, end = span
    type_line = next(
        (
            doc.lines[i]
            for i in range(start + 1, end)
            if not doc.fenced[i] and "**Type**" in doc.lines[i]
        ),
        "",
    )
    return UNIT_TOKEN.findall(doc.lines[start] + "\n" + type_line)


def _dependency_interfaces(doc: PlanDocument, spans: list[Span], unit_ids: list[str]) -> str:
    deps = dict.fromkeys(dep for span in spans for dep in _dependencies(doc, span))
    for unit_id in unit_ids:
        deps.pop(unit_id, None)
    blocks = [
        _interface(doc, doc.unit(dep))
        if doc.unit_headings(dep)
        else f'{dep}: no "### {dep}" heading in the plan.'
        for dep in deps
    ]
    return "\n\n".join(blocks) or NONE


def unit_slice(doc: PlanDocument, unit_ids: list[str]) -> str:
    doc.check_envelopes()
    unit_ids = list(dict.fromkeys(unit_ids))
    spans = [doc.unit(unit_id) for unit_id in unit_ids]
    found: dict[str, Span] = {}
    for name in REQUIRED:
        section = doc.section(name)
        if section is None:
            raise PlanSliceError(f'{doc.name}: no "## {name}" section')
        found[name] = section
    contracts = found["Shared Contracts"]
    parts = {
        "Work Unit": "\n\n".join(doc.text(*span) for span in spans),
        "Test Strategy Rows": _kept_entries(doc, found["Test Strategy"], unit_ids),
        "Integration Points": _kept_entries(doc, found["Integration Points"], unit_ids),
        "Dependency Interfaces": _dependency_interfaces(doc, spans, unit_ids),
        "Shared Contracts": doc.text(contracts[0] + 1, contracts[1]) or NONE,
        "Verification Criteria": _kept_entries(doc, found["Verification Criteria"], unit_ids),
    }
    return "\n\n".join(f"### {name}\n\n{body}" for name, body in parts.items()) + "\n"


def sections(doc: PlanDocument, names: list[str]) -> str:
    doc.check_envelopes()
    wanted = set(names)
    chunks: list[str] = []
    seen: set[str] = set()
    for i in range(len(doc.lines)):
        heading = doc.heading(i)
        if heading and heading[0] == 2 and heading[1] in wanted:
            chunks.append(doc.text(i, doc.end_of(i, 2)))
            seen.add(heading[1])
    for name in names:
        if name not in seen:
            raise PlanSliceError(f'{doc.name}: no "## {name}" section')
    return "\n\n".join(chunks) + "\n"


def unit_id_arg(value: str) -> str:
    if not UNIT_ID.match(value):
        raise argparse.ArgumentTypeError(f"invalid unit id '{value}': expected WU-<number>")
    return value


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="plan_slice.py", description="Print work units' plan slice or named ## sections"
    )
    result.add_argument("file", type=Path)
    result.add_argument("units", nargs="*", type=unit_id_arg, help="work unit ids, such as WU-2")
    result.add_argument("--sections", help='comma-separated "## " titles, printed in file order')
    return result


def main(argv: list[str] | None = None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    if bool(args.units) == (args.sections is not None):
        cli.error("give either work unit ids or --sections")
    try:
        doc = PlanDocument(str(args.file), args.file.read_text(encoding="utf-8"))
        if args.units:
            output = unit_slice(doc, args.units)
        else:
            output = sections(doc, [name.strip() for name in args.sections.split(",")])
    except OSError as error:
        print(f"plan_slice.py: cannot read {args.file}: {error.strerror}", file=sys.stderr)
        return 1
    except UnicodeDecodeError:
        print(f"plan_slice.py: cannot read {args.file}: not valid UTF-8", file=sys.stderr)
        return 1
    except PlanSliceError as error:
        print(f"plan_slice.py: {error}", file=sys.stderr)
        return 1
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
