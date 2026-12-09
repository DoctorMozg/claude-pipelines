import re

import pytest

from tests.mz_creative.conftest import ScanReport, TextChecks, WriteText, read_pattern_table

COLUMNS = ["family", "tier", "era", "pattern", "acceptable", "target", "note"]
KEBAB = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
EXTRA_HEADER = "\t".join(COLUMNS)

type Row = dict[str, str]


TABLE = [cells for _, cells in read_pattern_table()]
ROWS: list[Row] = [dict(zip(COLUMNS, cells, strict=False)) for cells in TABLE[1:]]


@pytest.fixture(scope="module")
def table() -> list[list[str]]:
    return TABLE


@pytest.fixture(scope="module")
def rows() -> list[Row]:
    return ROWS


def rows_matching(rows: list[Row], text: str) -> list[Row]:
    return [row for row in rows if re.search(row["pattern"], text, re.IGNORECASE)]


class TestShape:
    def test_header_columns_exact(self, table: list[list[str]]) -> None:
        assert table[0] == COLUMNS

    def test_every_row_has_seven_columns(self, table: list[list[str]]) -> None:
        assert len(table) > 1
        assert [cells for cells in table[1:] if len(cells) != len(COLUMNS)] == []

    def test_tiers_and_eras_are_known(self, rows: list[Row]) -> None:
        assert {row["tier"] for row in rows} <= {"1", "2", "3", "report"}
        assert {row["era"] for row in rows} <= {"2023", "2025", "2026", "timeless"}

    def test_families_are_kebab_case(self, rows: list[Row]) -> None:
        assert [row["family"] for row in rows if not KEBAB.fullmatch(row["family"])] == []

    @pytest.mark.parametrize("row", ROWS, ids=lambda row: row.get("pattern"))
    def test_every_pattern_compiles(self, row: Row) -> None:
        re.compile(row["pattern"], re.IGNORECASE)

    def test_flagging_tiers_carry_a_target(self, rows: list[Row]) -> None:
        missing = [row["pattern"] for row in rows if row["tier"] != "report" and not row["target"]]
        assert missing == []

    def test_no_duplicate_patterns(self, rows: list[Row]) -> None:
        patterns = [row["pattern"] for row in rows]
        assert len(patterns) == len(set(patterns))

    def test_planned_families_are_present(self, rows: list[Row]) -> None:
        planned = {
            "claude-2026",
            "contrastive",
            "comma-not",
            "not-because",
            "no-x-no-y",
            "command-closer",
            "source-hedge",
            "false-range",
            "summary-opener",
            "analogy-opener",
            "rather-opener",
            "imagine-opener",
            "less-more",
            "x-meets-y",
            "honest-aside",
            "real-question",
            "bug-feature",
            "comma-splice",
            "chatbot-artifact",
            "title-template",
            "pseudo-rigor",
            "vague-connection",
            "copula-avoidance",
            "participial-tail",
            "nominalization",
            "false-agency",
            "abstract-metaphor",
            "concept-label",
            "false-suspense",
            "fiction-name",
            "fiction-setting",
            "fiction-stock",
            "pseudo-cleft",
            "medium-email",
            "medium-social",
        }
        assert planned <= {row["family"] for row in rows}

    @pytest.mark.parametrize("family", ["fiction-name", "fiction-setting"])
    def test_fiction_families_are_report_only(self, rows: list[Row], family: str) -> None:
        assert {row["tier"] for row in rows if row["family"] == family} == {"report"}


class TestRowContent:
    @pytest.mark.parametrize(
        "text",
        [
            "In today's fast-paced world",
            "In today's fast paced world",
            "the digital landscape",
            "to unlock its full potential",
            "Moreover, the van",
            "we delve into it",
            "tools that empower teams",
        ],
    )
    def test_graded_phrases_have_tier1_rows(self, rows: list[Row], text: str) -> None:
        assert "1" in {row["tier"] for row in rows_matching(rows, text)}

    @pytest.mark.parametrize(
        "text",
        [
            "This matters.",
            "Here is why it matters.",
            "Here is why this really matters.",
            "It matters because the bus is late.",
            "rather than simply waiting",
            "rather than merely waiting",
            "every single time",
            "less like a chore, more like a game",
            "this tool can help you",
        ],
    )
    def test_claude_2026_phrases_are_tier1_era_2026(self, rows: list[Row], text: str) -> None:
        assert ("1", "2026") in {(row["tier"], row["era"]) for row in rows_matching(rows, text)}

    def test_delve_is_a_2023_tier1_row(self, rows: list[Row]) -> None:
        assert {(row["tier"], row["era"]) for row in rows_matching(rows, "delve")} == {
            ("1", "2023")
        }

    @pytest.mark.parametrize(
        "word",
        [
            "robust",
            "scalable",
            "ecosystem",
            "landscape",
            "throughput",
            "iteration",
            "agile",
            "optimize",
            "dynamic",
            "leverage",
        ],
    )
    def test_technical_words_are_tier3_with_acceptable(self, rows: list[Row], word: str) -> None:
        matching = rows_matching(rows, word)
        assert matching
        assert all(row["tier"] == "3" and row["acceptable"] for row in matching)


class TestShippedRowsFire:
    @pytest.mark.parametrize(
        "sentence",
        [
            "It is important to note that the ferry runs late.",
            "The shop sells a plethora of hats.",
            "Let's dive in and look at the ferry.",
            "# The Ultimate Guide to Ferries",
            "The old link ended in utm_source=chatgpt.com again.",
            "This matters to every rider on the ferry.",
        ],
    )
    def test_shipped_row_gives_a_finding(self, scan_report: ScanReport, sentence: str) -> None:
        assert scan_report(sentence + "\n")["findings"]


class TestExtraPatterns:
    def test_extra_row_gives_a_finding(
        self, scan_report: ScanReport, write_text: WriteText
    ) -> None:
        write_text(
            f"{EXTRA_HEADER}\ncustom-test\t1\ttimeless\tzorblax\t\tcut the word\t\n", "extra.tsv"
        )
        report = scan_report(
            "The zorblax sat on the shelf all winter.\n", "--patterns", "extra.tsv"
        )
        assert [(f["family"], f["target"]) for f in report["findings"]] == [
            ("custom-test", "cut the word")
        ]

    def test_rows_from_several_files_apply(
        self, scan_report: ScanReport, write_text: WriteText
    ) -> None:
        write_text(f"{EXTRA_HEADER}\ncustom-one\t1\ttimeless\tzorblax\t\tcut it\t\n", "one.tsv")
        write_text(f"{EXTRA_HEADER}\ncustom-two\t1\ttimeless\tquuxle\t\tcut it\t\n", "two.tsv")
        report = scan_report(
            "The zorblax sat on the quuxle shelf all winter.\n",
            "--patterns",
            "one.tsv",
            "--patterns",
            "two.tsv",
        )
        assert sorted(f["family"] for f in report["findings"]) == ["custom-one", "custom-two"]

    def test_duplicate_pattern_keeps_the_first_row(
        self, scan_report: ScanReport, write_text: WriteText
    ) -> None:
        write_text(
            f"{EXTRA_HEADER}\n"
            "custom-first\t1\ttimeless\tzorblax\t\tcut it\t\n"
            "custom-second\t1\ttimeless\tzorblax\t\tdrop it\t\n",
            "extra.tsv",
        )
        report = scan_report(
            "The zorblax sat on the shelf all winter.\n", "--patterns", "extra.tsv"
        )
        assert [f["family"] for f in report["findings"]] == ["custom-first"]

    def test_bad_tier_exits_2(self, text_checks: TextChecks, write_text: WriteText) -> None:
        write_text("The zorblax sat on the shelf all winter.\n")
        write_text(f"{EXTRA_HEADER}\ncustom-test\t7\ttimeless\tzorblax\t\tcut it\t\n", "extra.tsv")
        result = text_checks("scan", "doc.md", "--out", "f.json", "--patterns", "extra.tsv")
        assert result.returncode == 2
        assert result.stderr.splitlines() == ["text_checks.py: extra.tsv line 2: unknown tier '7'"]

    @pytest.mark.parametrize(
        ("row", "message"),
        [
            ("custom-test\t1\t1999\tzorblax\t\tcut it\t", "unknown era"),
            ("custom-test\t1\ttimeless\tzor(blax\t\tcut it\t", "bad regex"),
            ("custom-test\t1\ttimeless\tzorblax\t\t\t", "missing target"),
            ("custom-test\t1\ttimeless\tzorblax", "wrong column count"),
            ("Custom_Test\t1\ttimeless\tzorblax\t\tcut it\t", ""),
        ],
    )
    def test_bad_row_names_its_file_line(
        self, text_checks: TextChecks, write_text: WriteText, row: str, message: str
    ) -> None:
        write_text("The zorblax sat on the shelf all winter.\n")
        # The comment line shifts the bad row to line 3: errors count file lines, not rows.
        write_text(f"{EXTRA_HEADER}\n# local rows\n{row}\n", "extra.tsv")
        result = text_checks("scan", "doc.md", "--out", "f.json", "--patterns", "extra.tsv")
        assert result.returncode == 2
        [line] = result.stderr.splitlines()
        assert line.startswith(f"text_checks.py: extra.tsv line 3: {message}")

    @pytest.mark.parametrize(
        "pattern", ["a{99999999999}", "(" * 1000 + ")" * 1000], ids=["overflow", "recursion"]
    )
    def test_uncompilable_regex_is_a_bad_regex(
        self, text_checks: TextChecks, write_text: WriteText, pattern: str
    ) -> None:
        write_text("The zorblax sat on the shelf all winter.\n")
        write_text(
            f"{EXTRA_HEADER}\ncustom-test\t1\ttimeless\t{pattern}\t\tcut it\t\n", "extra.tsv"
        )
        result = text_checks("scan", "doc.md", "--out", "f.json", "--patterns", "extra.tsv")
        assert result.returncode == 2
        [line] = result.stderr.splitlines()
        assert line.startswith("text_checks.py: extra.tsv line 2: bad regex")

    def test_report_tier_needs_no_target(
        self, scan_report: ScanReport, write_text: WriteText
    ) -> None:
        write_text(f"{EXTRA_HEADER}\ncustom-test\treport\ttimeless\tzorblax\t\t\t\n", "extra.tsv")
        report = scan_report(
            "The zorblax sat on the shelf all winter.\n", "--patterns", "extra.tsv"
        )
        assert [f["tier"] for f in report["findings"]] == ["report"]
