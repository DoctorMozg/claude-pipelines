import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
from text_facts import FactsJson

from tests.mz_creative.conftest import TextChecks, WriteText

type FactsDiff = Callable[[str, str], subprocess.CompletedProcess[str]]
type FactsInventory = Callable[[str], FactsJson]


@pytest.fixture
def facts_diff(text_checks: TextChecks, write_text: WriteText) -> FactsDiff:
    def diff(before: str, after: str) -> subprocess.CompletedProcess[str]:
        write_text(before, "in.md")
        write_text(after, "out.md")
        return text_checks("facts", "in.md", "out.md")

    return diff


@pytest.fixture
def facts_inventory(
    text_checks: TextChecks, write_text: WriteText, tmp_path: Path
) -> FactsInventory:
    def inventory(text: str) -> FactsJson:
        write_text(text, "in.md")
        result = text_checks("facts", "in.md", "--out", "facts.json")
        assert result.returncode == 0, result.stderr
        return cast(FactsJson, json.loads((tmp_path / "facts.json").read_text(encoding="utf-8")))

    return inventory


def keys_of(report: FactsJson, kind: str) -> list[str]:
    return sorted(unit["key"] for unit in report["units"] if unit["kind"] == kind)


def assert_same_units(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, result.stdout + result.stderr
    assert not [
        line for line in result.stdout.splitlines() if line.startswith(("dropped", "added"))
    ]


class TestNumbers:
    def test_thousands_separator_is_the_same_value(self, facts_diff: FactsDiff) -> None:
        result = facts_diff("In 2019, 1,000 users signed up.\n", "In 2019, 1000 users signed up.\n")
        assert_same_units(result)
        assert result.stdout.splitlines()[0] == "Units preserved: 2/2"

    def test_spelled_number_change_is_reported(self, facts_diff: FactsDiff) -> None:
        result = facts_diff(
            "She worked there for two decades.\n", "She worked there for twenty years.\n"
        )
        assert result.returncode == 1
        lines = result.stdout.splitlines()
        assert "dropped number: two (line 1)" in lines
        assert "added number: twenty (line 1)" in lines

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            ("The ratio stayed at 1.0 all year.", "The ratio stayed at 1 all year."),
            ("We sold 1k mugs at the fair.", "We sold 1,000 mugs at the fair."),
            ("Turnout rose 40% last year.", "Turnout rose 40 percent last year."),
        ],
    )
    def test_equivalent_forms(self, facts_diff: FactsDiff, before: str, after: str) -> None:
        assert_same_units(facts_diff(before + "\n", after + "\n"))

    def test_percent_is_not_a_bare_number(self, facts_diff: FactsDiff) -> None:
        result = facts_diff("Turnout rose 40% last year.\n", "Turnout rose 40 last year.\n")
        assert result.returncode == 1

    def test_pronoun_one_is_not_a_unit(self, facts_diff: FactsDiff) -> None:
        result = facts_diff(
            "This is one of the reasons we moved.\n", "This is a reason we moved.\n"
        )
        assert_same_units(result)

    def test_inventory_summary_counts_kinds(
        self, text_checks: TextChecks, write_text: WriteText
    ) -> None:
        write_text("In 2019, 1,000 users signed up.\n", "in.md")
        result = text_checks("facts", "in.md")
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[0] == "Units: 2 (number 2)"


class TestDatesVersionsUrls:
    def test_day_month_order_is_the_same_date(self, facts_diff: FactsDiff) -> None:
        assert_same_units(
            facts_diff(
                "The fair opens on March 14 this year.\n", "The fair opens on 14 March this year.\n"
            )
        )

    def test_shortened_version_is_dropped(self, facts_diff: FactsDiff) -> None:
        result = facts_diff("Upgrade to 2.7.0 before Friday.\n", "Upgrade to 2.7 before Friday.\n")
        assert result.returncode == 1
        assert "dropped version: 2.7.0 (line 1)" in result.stdout.splitlines()

    def test_removing_utm_tracking_keeps_the_url(self, facts_diff: FactsDiff) -> None:
        result = facts_diff(
            "See https://example.com/guide?utm_source=chatgpt.com for details.\n",
            "See https://example.com/guide for details.\n",
        )
        assert_same_units(result)

    def test_trailing_period_is_not_part_of_the_url(self, facts_inventory: FactsInventory) -> None:
        report = facts_inventory("Docs live at https://example.com/docs.\n")
        assert keys_of(report, "url") == ["https://example.com/docs"]


class TestCodeAndQuotes:
    def test_renamed_inline_code_is_dropped_and_added(self, facts_diff: FactsDiff) -> None:
        result = facts_diff(
            "Set `CACHE_TTL` to a small value.\n", "Set `cache_ttl` to a small value.\n"
        )
        assert result.returncode == 1
        assert any(
            line.startswith("dropped code:") and "CACHE_TTL" in line
            for line in result.stdout.splitlines()
        )
        assert any(
            line.startswith("added code:") and "cache_ttl" in line
            for line in result.stdout.splitlines()
        )

    def test_curly_and_straight_quotes_are_equal(self, facts_diff: FactsDiff) -> None:
        result = facts_diff(
            'She said "we ship on time" and left.\n',
            "She said \N{LEFT DOUBLE QUOTATION MARK}we ship on time"
            "\N{RIGHT DOUBLE QUOTATION MARK} and left.\n",
        )
        assert_same_units(result)

    def test_two_word_quote_is_not_a_unit(self, facts_inventory: FactsInventory) -> None:
        report = facts_inventory('He called it "pretty good" twice.\n')
        assert keys_of(report, "quote") == []

    def test_changed_quote_word_drops_the_quote(self, facts_diff: FactsDiff) -> None:
        result = facts_diff(
            'She said "we ship on time" and left.\n', 'She said "we ship on schedule" and left.\n'
        )
        assert result.returncode == 1
        assert any(line.startswith("dropped quote:") for line in result.stdout.splitlines())

    def test_edited_fenced_block_drops_the_code(self, facts_diff: FactsDiff) -> None:
        result = facts_diff(
            "Run this:\n\n```\nmake build\n```\n", "Run this:\n\n```\nmake all\n```\n"
        )
        assert result.returncode == 1
        assert any(line.startswith("dropped code:") for line in result.stdout.splitlines())


class TestNames:
    def test_replaced_name_is_dropped(self, facts_diff: FactsDiff) -> None:
        result = facts_diff(
            "We rented a room from Dona Fátima last spring.\n",
            "We rented a room from my landlady last spring.\n",
        )
        assert result.returncode == 1
        assert "dropped name: Dona Fátima (line 1)" in result.stdout.splitlines()

    def test_pronoun_for_a_repeated_name_is_not_a_drop(self, facts_diff: FactsDiff) -> None:
        result = facts_diff(
            "We met Ana at noon, and later Ana cleaned the yard.\n",
            "We met Ana at noon, and later she cleaned the yard.\n",
        )
        assert_same_units(result)

    def test_sentence_initial_word_is_not_a_name(self, facts_inventory: FactsInventory) -> None:
        report = facts_inventory("Slowly the tide came in over the flats.\n")
        assert keys_of(report, "name") == []

    def test_line_initial_word_after_an_unpunctuated_line_is_not_a_name(
        self, facts_inventory: FactsInventory
    ) -> None:
        report = facts_inventory("Hi Ana,\nThank you for the logs\nProd is fine, no rollback\n")
        assert keys_of(report, "name") == ["Ana"]

    def test_heading_words_are_not_names(self, facts_inventory: FactsInventory) -> None:
        report = facts_inventory("# Release Notes\n\nThe build passed after lunch.\n")
        assert keys_of(report, "name") == []

    def test_acronyms_are_names(self, facts_inventory: FactsInventory) -> None:
        report = facts_inventory("Open a PR and wait for CI to pass.\n")
        assert keys_of(report, "name") == ["CI", "PR"]


class TestNegationsQualifiers:
    def test_dropped_hedge_is_reported(self, facts_diff: FactsDiff) -> None:
        result = facts_diff("This drug may cause drowsiness.\n", "This drug causes drowsiness.\n")
        assert result.returncode == 1
        assert "dropped qualifier: may (line 1)" in result.stdout.splitlines()

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            ("Please do not feed the goats.", "Please don't feed the goats."),
            ("The van is not only fast but also cheap.", "The van is fast and cheap."),
            (
                "It was, without a doubt, the best pie at the fair.",
                "It was the best pie at the fair.",
            ),
        ],
    )
    def test_equivalent_negations_and_idioms_pass(
        self, facts_diff: FactsDiff, before: str, after: str
    ) -> None:
        assert_same_units(facts_diff(before + "\n", after + "\n"))

    def test_dropped_never_is_reported(self, facts_diff: FactsDiff) -> None:
        result = facts_diff(
            "Never leave the gate open at night.\n", "Leave the gate shut at night.\n"
        )
        assert result.returncode == 1
        assert any(
            line.lower().startswith("dropped negation: never")
            for line in result.stdout.splitlines()
        )

    def test_negations_compare_by_count(self, facts_diff: FactsDiff) -> None:
        result = facts_diff(
            "It is not cheap and it is not fast.\n", "It is not cheap and it is fast.\n"
        )
        assert result.returncode == 1
        lines = result.stdout.splitlines()
        assert lines[0] == "Units preserved: 1/2"
        assert any(line.startswith("dropped negation: not") for line in lines)


class TestInventory:
    def test_json_schema(self, facts_inventory: FactsInventory) -> None:
        report = facts_inventory("In 2019, 1,000 users signed up.\n")
        assert set(report) == {"input", "output", "units", "total", "preserved", "dropped", "added"}
        assert report["output"] is None
        assert report["preserved"] is None
        assert report["total"] == 2
        assert report["units"]
        assert all(
            set(unit) == {"kind", "key", "text", "line", "count"} for unit in report["units"]
        )

    def test_diff_json_lists_dropped_units(
        self, text_checks: TextChecks, write_text: WriteText, tmp_path: Path
    ) -> None:
        write_text("She worked there for two decades.\n", "in.md")
        write_text("She worked there for many years.\n", "out.md")
        result = text_checks("facts", "in.md", "out.md", "--out", "facts.json")
        assert result.returncode == 1
        report = json.loads((tmp_path / "facts.json").read_text(encoding="utf-8"))
        assert (report["total"], report["preserved"]) == (1, 0)
        assert [(unit["kind"], unit["key"], unit["line"]) for unit in report["dropped"]] == [
            ("number", "2", 1)
        ]
        assert report["added"] == []
