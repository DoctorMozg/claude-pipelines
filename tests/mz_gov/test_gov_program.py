import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "plugins/mz-gov/scripts/gov-program.sh"
BASH = shutil.which("bash") or "/bin/bash"
HEADER = "| ADR | Decision | Status | Covers | Body hash |\n| --- | --- | --- | --- | --- |\n"

type Run = Callable[..., subprocess.CompletedProcess[str]]


def adr(
    status: str, part_of: str = "../design/0001-arch.md", body: str = "We use Postgres."
) -> str:
    links = f"\n## Links\n\n- Part of: [Design 0001]({part_of})\n" if part_of else ""
    return (
        "# 0001. Store\n\n<!-- mz-gov:agdr start -->\nstatus: accepted\n"
        "<!-- mz-gov:agdr end -->\n\n"
        f"## Status\n\n{status}\n\n## Context\n\nc\n\n## Decision\n\n{body}\n\n"
        f"## Consequences\n\nq\n{links}"
    )


def design(*rows: str) -> str:
    return "# Arch\n\n## Givens\n\n- G1\n\n## Decision index\n\n" + HEADER + "".join(rows) + "\n"


def row(name: str, hash_: str = "-", status: str = "proposed") -> str:
    return f"| [ADR-{name[:4]}](../decisions/{name}) | Store | {status} | data | {hash_} |\n"


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    for sub in ("decisions", "design"):
        (tmp_path / "docs" / sub).mkdir(parents=True)
    return tmp_path / "docs"


@pytest.fixture
def run() -> Run:
    def _run(*args: str | Path, code: int = 0) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [BASH, str(SCRIPT), *map(str, args)], capture_output=True, text=True, check=False
        )
        assert result.returncode == code, result.stdout + result.stderr
        return result

    return _run


@pytest.fixture
def program(docs: Path, run: Run) -> Path:
    """A recorded program: one accepted ADR, indexed and stamped."""
    (docs / "decisions/0001-store.md").write_text(adr("Accepted."))
    doc = docs / "design/0001-arch.md"
    doc.write_text(design(row("0001-store.md")))
    run("stamp", doc)
    return doc


class TestReserve:
    def test_continues_after_the_highest_number(self, docs: Path, run: Run) -> None:
        for name in ("0001-a.md", "0004-b.md", "notes.md"):
            (docs / "decisions" / name).write_text("x")

        assert run("reserve", docs / "decisions", "3").stdout.split() == ["0005", "0006", "0007"]

    def test_an_empty_directory_starts_at_one(self, docs: Path, run: Run) -> None:
        assert run("reserve", docs / "decisions", "1").stdout.split() == ["0001"]

    def test_refuses_a_count_that_is_not_positive(self, docs: Path, run: Run) -> None:
        assert "not a positive" in run("reserve", docs / "decisions", "0", code=1).stderr


class TestResolve:
    def test_replaces_tokens_with_links_relative_to_each_file(
        self, docs: Path, run: Run, tmp_path: Path
    ) -> None:
        (docs / "decisions/0001-store.md").write_text("- Part of: {{gov:design}}\n")
        (docs / "design/0001-arch.md").write_text("| {{gov:D1}} | Store |\n")
        mapping = tmp_path / "map.tsv"
        mapping.write_text("D1\tdocs/decisions/0001-store.md\ndesign\tdocs/design/0001-arch.md\n")

        run(
            "resolve",
            tmp_path,
            mapping,
            docs / "decisions/0001-store.md",
            docs / "design/0001-arch.md",
        )

        assert (docs / "decisions/0001-store.md").read_text() == (
            "- Part of: [Design 0001](../design/0001-arch.md)\n"
        )
        assert (docs / "design/0001-arch.md").read_text() == (
            "| [ADR-0001](../decisions/0001-store.md) | Store |\n"
        )

    def test_a_token_with_no_map_entry_fails_and_leaves_the_file(
        self, docs: Path, run: Run, tmp_path: Path
    ) -> None:
        target = docs / "design/0001-arch.md"
        target.write_text("see {{gov:D9}}\n")
        mapping = tmp_path / "map.tsv"
        mapping.write_text("design\tdocs/design/0001-arch.md\n")

        assert "{{gov:D9}}" in run("resolve", tmp_path, mapping, target, code=1).stderr
        assert target.read_text() == "see {{gov:D9}}\n"


class TestHash:
    def test_ignores_status_and_provenance_but_not_the_decision(self, docs: Path, run: Run) -> None:
        path = docs / "decisions/0001-store.md"
        path.write_text(adr("Proposed."))
        before = run("hash", path).stdout
        path.write_text(adr("Accepted.").replace("status: accepted", "status: executed"))
        assert run("hash", path).stdout == before

        path.write_text(adr("Accepted.", body="We use SQLite."))
        assert run("hash", path).stdout != before


class TestStamp:
    def test_fills_status_and_hash_from_the_linked_adr(
        self, docs: Path, run: Run, program: Path
    ) -> None:
        stamped = program.read_text()
        expected = run("hash", docs / "decisions/0001-store.md").stdout.strip()

        assert f"| accepted | data | {expected} |" in stamped
        assert stamped.startswith("# Arch\n\n## Givens\n")


class TestCheck:
    def test_a_stamped_program_with_back_links_is_clean(self, run: Run, program: Path) -> None:
        assert run("check", program).stdout == "ok: 1 index rows, no findings\n"

    def test_a_changed_adr_is_stale(self, docs: Path, run: Run, program: Path) -> None:
        (docs / "decisions/0001-store.md").write_text(adr("Accepted.", body="We use SQLite."))

        assert "stale: ADR-0001 changed since" in run("check", program, code=3).stdout

    @pytest.mark.parametrize(
        "status", ["Superseded by ADR-0002.", "Superseded by [ADR-0002](0002-queue.md)."]
    )
    def test_a_superseded_adr_left_in_the_index_is_stale(
        self, docs: Path, run: Run, program: Path, status: str
    ) -> None:
        (docs / "decisions/0001-store.md").write_text(adr(status))

        out = run("check", program, code=3).stdout
        assert "stale: ADR-0001 is superseded by adr-0002, but the index still lists it" in out

    def test_a_part_of_adr_missing_from_the_index_is_stale(
        self, docs: Path, run: Run, program: Path
    ) -> None:
        (docs / "decisions/0002-queue.md").write_text(adr("Accepted."))
        (docs / "decisions/0003-old.md").write_text(adr("Rejected."))

        out = run("check", program, code=3).stdout
        assert "stale: ADR-0002 is Part of this design doc but missing from its index" in out
        assert "ADR-0003" not in out

    @pytest.mark.parametrize(
        ("adr_text", "doc_rows", "finding"),
        [
            (adr("Accepted.", part_of=""), None, "ADR-0001 has no Part of: link back"),
            (
                adr("Accepted."),
                row("0009-gone.md"),
                "index row links ../decisions/0009-gone.md, which",
            ),
            (adr("Accepted."), row("0001-store.md"), "ADR-0001 has no body hash"),
            (adr("Accepted.") + "{{gov:D2}}\n", None, "ADR-0001 has unresolved link tokens"),
        ],
        ids=["no-back-link", "dangling-row", "never-stamped", "unresolved-token"],
    )
    def test_broken_links_are_reported(
        self, docs: Path, run: Run, program: Path, adr_text: str, doc_rows: str | None, finding: str
    ) -> None:
        (docs / "decisions/0001-store.md").write_text(adr_text)
        if doc_rows:
            program.write_text(design(doc_rows))

        assert f"broken: {finding}" in run("check", program, code=3).stdout

    def test_a_design_doc_without_an_index_is_broken(self, docs: Path, run: Run) -> None:
        doc = docs / "design/0002-bare.md"
        doc.write_text("# Bare\n\nNo index.\n")

        assert "broken: no decision index" in run("check", doc, code=3).stdout


class TestQuotes:
    @pytest.fixture
    def root(self, tmp_path: Path) -> Path:
        (tmp_path / "adr.md").write_text("We will use **Postgres**\nfor `runs` and waits.\n")
        return tmp_path

    def test_a_verbatim_quote_is_found_despite_line_breaks_and_emphasis(
        self, run: Run, root: Path
    ) -> None:
        rows = root / "rows.tsv"
        rows.write_text(
            "id\tverdict\tsource\tquote\n"
            "C1\tsupported\tadr.md\twe will\n"
            "C2\tsupported\tadr.md\tuse Postgres for runs and\n"
            "C3\tabsent\t-\t\n"
        )

        out = run("quotes", root, rows, code=3).stdout
        assert out.splitlines() == [
            "missing: C1 (supported) quotes text that isn't in adr.md",
            "1 of 2 quotes not found",
        ]

    def test_all_quotes_found(self, run: Run, root: Path) -> None:
        rows = root / "rows.tsv"
        rows.write_text("C2\tsupported\tadr.md\tuse Postgres for runs and\n")

        assert run("quotes", root, rows).stdout == "ok: 1 quotes found\n"

    def test_a_missing_source_file_is_reported(self, run: Run, root: Path) -> None:
        rows = root / "rows.tsv"
        rows.write_text("Q1\tanswered\tnope.md\tanything\n")

        assert "nofile: Q1 cites nope.md" in run("quotes", root, rows, code=3).stdout


def record(title: str, status: str, *links: str) -> str:
    body = f"# {title}\n\n## Status\n\n{status}\n\n## Context\n\nc\n"
    return body + ("\n## Links\n\n" + "".join(f"- {line}\n" for line in links) if links else "")


class TestGraph:
    def test_a_consistent_set_is_clean(self, docs: Path, run: Run) -> None:
        (docs / "decisions/0001-a.md").write_text(record("0001. A", "Superseded by ADR-0002."))
        (docs / "decisions/0002-b.md").write_text(
            record("0002. B", "Accepted.", "Supersedes: [ADR-0001](0001-a.md)")
        )
        (docs / "decisions/0003-c.md").write_text(
            record("0003. C", "Accepted.", "Depends on: [ADR-0002](0002-b.md)")
        )
        assert run("graph", docs).stdout == "ok: 3 records, no findings\n"

    def test_an_empty_set_has_nothing_to_check(self, docs: Path, run: Run) -> None:
        assert run("graph", docs).stdout == "ok: 0 records\n"

    def test_depending_on_a_superseded_record_is_critical(self, docs: Path, run: Run) -> None:
        (docs / "decisions/0001-a.md").write_text(record("0001. A", "Superseded by ADR-0002."))
        (docs / "decisions/0002-b.md").write_text(
            record("0002. B", "Accepted.", "Supersedes: [ADR-0001](0001-a.md)")
        )
        (docs / "decisions/0003-c.md").write_text(
            record("0003. C", "Accepted.", "Depends on: [ADR-0001](0001-a.md)")
        )
        out = run("graph", docs, code=3).stdout
        assert "cites-closed\tCritical\tdocs/decisions/0003-c.md\t" in out
        assert "points at ADR-0001, which is superseded by adr-0002" in out

    def test_a_link_to_a_missing_record_is_dangling(self, docs: Path, run: Run) -> None:
        (docs / "decisions/0001-a.md").write_text(
            record("0001. A", "Accepted.", "Depends on: [ADR-0009](0009-gone.md)")
        )
        out = run("graph", docs, code=3).stdout
        assert "dangling\tCritical\tdocs/decisions/0001-a.md\tADR-0001 links 0009-gone.md" in out

    def test_a_status_naming_a_missing_successor_is_dangling(self, docs: Path, run: Run) -> None:
        (docs / "decisions/0001-a.md").write_text(record("0001. A", "Superseded by ADR-0007."))
        out = run("graph", docs, code=3).stdout
        assert "dangling\tCritical\tdocs/decisions/0001-a.md\tADR-0001 links decisions/0007" in out

    def test_a_supersede_the_old_record_does_not_show_is_one_sided(
        self, docs: Path, run: Run
    ) -> None:
        (docs / "decisions/0001-a.md").write_text(record("0001. A", "Accepted."))
        (docs / "decisions/0002-b.md").write_text(
            record("0002. B", "Accepted.", "Supersedes: [ADR-0001](0001-a.md)")
        )
        out = run("graph", docs, code=3).stdout
        assert "one-sided\tWarning\tdocs/decisions/0001-a.md\tADR-0002 supersedes ADR-0001" in out

    def test_a_successor_without_a_supersedes_link_is_one_sided(self, docs: Path, run: Run) -> None:
        (docs / "decisions/0001-a.md").write_text(record("0001. A", "Superseded by ADR-0002."))
        (docs / "decisions/0002-b.md").write_text(record("0002. B", "Accepted."))
        out = run("graph", docs, code=3).stdout
        assert "one-sided\tWarning\tdocs/decisions/0002-b.md\t" in out
        assert "has no Supersedes link to it" in out

    def test_records_superseding_each_other_form_a_cycle(self, docs: Path, run: Run) -> None:
        (docs / "decisions/0001-a.md").write_text(
            record("0001. A", "Accepted.", "Supersedes: [ADR-0002](0002-b.md)")
        )
        (docs / "decisions/0002-b.md").write_text(
            record("0002. B", "Accepted.", "Supersedes: [ADR-0001](0001-a.md)")
        )
        out = run("graph", docs, code=3).stdout
        assert out.count("\tADR-0001 and ADR-0002 supersede each other") == 1

    def test_part_of_a_superseded_design_doc_reads_the_fence_status(
        self, docs: Path, run: Run
    ) -> None:
        (docs / "design/0001-arch.md").write_text(
            "# Arch\n\n<!-- mz-gov:agdr start -->\nstatus: superseded\n<!-- mz-gov:agdr end -->\n"
        )
        (docs / "rfcs").mkdir()
        (docs / "rfcs/0001-r.md").write_text(
            "---\nstate: published\n---\n\n# R\n\n"
            "- Part of: [Design 0001](../design/0001-arch.md)\n"
        )
        out = run("graph", docs, code=3).stdout
        assert "cites-closed\tCritical\tdocs/rfcs/0001-r.md\tRFD 0001 is published" in out
        assert "points at Design 0001, which is superseded" in out
