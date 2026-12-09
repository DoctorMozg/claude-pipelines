import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
from text_scan import BaselineJson

from tests.mz_creative.conftest import (
    FIRST_WORDS,
    Findings,
    ScanReport,
    TextChecks,
    WriteText,
    as_doc,
    filler_doc,
    make_sentence,
)

type ScanPair = Callable[..., subprocess.CompletedProcess[str]]
type Report = Findings

# Words the plan files as tier-3 rows (GPT-6-era vocabulary), absent from the migrated lists.
TIER3_WORDS = ["steady", "practical", "quietly", "clearer", "echoed", "universally"]
# 6 sentences ending in a plain period and 14 carrying a colon: comma_period_share 0.30.
COMMA_PERIOD = [
    "The ferry left at nine, so we walked.",
    "Our neighbour waved, then went back inside.",
    "Rain fell all night, and the yard flooded.",
    "Grandpa fixed the fence, slowly and with care.",
    "Two goats escaped, but they came home.",
    "Lunch was cold, so we ate bread.",
]
COLON = [
    "Ask Dana: she knows the route.",
    "Bring boots: the path is muddy.",
    "Check the map: it shows the bridge.",
    "Dinner is simple: soup and bread.",
    "Every spring we do one thing: paint the shed.",
    "Fresh eggs come from one place: the farm.",
    "Grab a coat: the wind is sharp.",
    "Here is the plan: walk to town.",
    "Inside the barn: hay, tools and a cart.",
    "Just one rule: close the gate.",
    "Keep left: the right lane is closed.",
    "Leave early: the bus fills up fast.",
    "Mind the step: it is loose.",
    "Nobody came: the road was blocked.",
]
STYLE_SENTENCES = (
    ["We have fixed the build, then we left."] * 10
    + ["Did it pass?"] * 5
    + ["Note: it's done."] * 5
)


def flagged(report: Report) -> int:
    return sum(family["flagged"] for family in report["families"].values())


def hits(report: Report) -> int:
    return sum(family["hits"] for family in report["families"].values())


def families_found(report: Report) -> set[str]:
    return {finding["family"] for finding in report["findings"]}


def rhythm_lines(stdout: str) -> list[str]:
    return [line for line in stdout.splitlines() if line.startswith("rhythm ")]


def filler(count: int, length: int = 12, offset: int = 0) -> list[str]:
    return [make_sentence(FIRST_WORDS[offset + i], length) for i in range(count)]


def colon_to_comma(changed: int) -> list[str]:
    return COMMA_PERIOD + [s.replace(": ", ", ") for s in COLON[:changed]] + COLON[changed:]


@pytest.fixture
def scan_pair(text_checks: TextChecks, write_text: WriteText) -> ScanPair:
    """Scan `before` into before.json, then scan `after` against it with --baseline."""

    def compare(before: str, after: str, *args: str) -> subprocess.CompletedProcess[str]:
        write_text(before, "before.md")
        first = text_checks("scan", "before.md", "--out", "before.json")
        assert first.returncode == 0, first.stderr
        write_text(after, "after.md")
        return text_checks(
            "scan", "after.md", "--out", "after.json", "--baseline", "before.json", *args
        )

    return compare


def read_json(path: Path) -> Report:
    return cast(Report, json.loads(path.read_text(encoding="utf-8")))


def read_baseline(path: Path) -> BaselineJson:
    baseline = read_json(path)["baseline"]
    assert baseline is not None
    return baseline


class TestReportShape:
    def test_findings_json_keys(self, scan_report: ScanReport) -> None:
        report = scan_report(
            as_doc(["I hope this helps.", "We delve into the old ferry logs each spring again."])
        )
        assert set(report) == {
            "file",
            "words",
            "sentences",
            "paragraphs",
            "pattern_density",
            "families",
            "findings",
            "rhythm",
            "style",
            "clean_sentences",
            "baseline",
            "voice",
        }
        assert (report["baseline"], report["voice"]) == (None, None)
        assert [finding["id"] for finding in report["findings"]] == ["F1", "F2"]
        assert all(
            set(finding)
            == {"id", "family", "tier", "era", "line", "span", "sentence", "target", "acceptable"}
            for finding in report["findings"]
        )
        assert set(report["rhythm"]) == {
            "sentences",
            "burstiness",
            "band_8_20_share",
            "median",
            "p90",
        }
        assert set(report["style"]) == {
            "contraction_ratio",
            "commas_per_100_words",
            "question_rate",
            "comma_period_share",
        }

    def test_finding_span_sits_in_its_sentence(self, scan_report: ScanReport) -> None:
        sentence = "We delve into the old ferry logs each spring again."
        report = scan_report(as_doc([make_sentence("Anna", 12), sentence]))
        [finding] = report["findings"]
        assert finding["sentence"] == sentence
        assert finding["span"].lower() == "delve"
        assert finding["line"] == 3

    def test_summary_line(self, text_checks: TextChecks, write_text: WriteText) -> None:
        write_text(
            as_doc(
                [*filler(9, length=10), "This matters to every rider who takes the morning ferry."]
            )
        )
        result = text_checks("scan", "doc.md", "--out", "f.json")
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[0] in {
            "Pattern density: 20.0 per 1,000 words (1 finding, 100 words)",
            "Pattern density: 20.0 per 1,000 words (1 findings, 100 words)",
        }


class TestTiers:
    def test_tier1_every_hit(self, scan_report: ScanReport) -> None:
        report = scan_report("I hope this helps.\n")
        [finding] = report["findings"]
        assert (finding["family"], finding["tier"], finding["line"]) == ("chatbot-artifact", "1", 1)
        assert finding["target"]

    def test_tier1_flags_a_lone_hit_in_each_paragraph(self, scan_report: ScanReport) -> None:
        report = scan_report(
            as_doc(["I hope this helps.", *filler(2), "Again, I hope this helps."])
        )
        assert report["families"]["chatbot-artifact"] == {"hits": 2, "flagged": 2}

    @pytest.mark.parametrize(
        ("sentences", "expected_hits", "expected_flagged"),
        [
            (["Anna was genuinely glad to see the old bus today."], 1, 0),
            (["Anna was genuinely glad to see the dependable old bus today."], 2, 2),
            (
                [
                    "Anna was genuinely glad to see the bus.",
                    "Boris found the old bus dependable in winter.",
                ],
                2,
                0,
            ),
        ],
        ids=["one-hit", "two-in-a-paragraph", "two-in-different-paragraphs"],
    )
    def test_tier2_needs_two_per_paragraph(
        self,
        scan_report: ScanReport,
        sentences: list[str],
        expected_hits: int,
        expected_flagged: int,
    ) -> None:
        report = scan_report(as_doc(sentences))
        assert (hits(report), flagged(report)) == (expected_hits, expected_flagged)

    @pytest.mark.parametrize(
        ("sentence_count", "tier3_hits", "expected_flagged"),
        [(10, 2, 0), (10, 3, 3), (20, 5, 0), (20, 6, 6)],
        ids=["100w-2", "100w-3", "200w-5", "200w-6"],
    )
    def test_tier3_density_threshold(
        self, scan_report: ScanReport, sentence_count: int, tier3_hits: int, expected_flagged: int
    ) -> None:
        # Threshold is max(3, floor(words * 0.03)): 3 at 100 words, 6 at 200.
        tails = [TIER3_WORDS[i : i + 1] if i < tier3_hits else [] for i in range(sentence_count)]
        sentences = [make_sentence(FIRST_WORDS[i], 10, *tail) for i, tail in enumerate(tails)]
        report = scan_report(as_doc(sentences))
        assert report["words"] == sentence_count * 10
        assert (hits(report), flagged(report)) == (tier3_hits, expected_flagged)

    def test_contrastive_single_hit_is_not_flagged(self, scan_report: ScanReport) -> None:
        report = scan_report(
            as_doc(["The new van is not just fast, but cheap to run.", *filler(3)])
        )
        assert report["families"]["contrastive"] == {"hits": 1, "flagged": 0}
        assert "contrastive" not in families_found(report)

    def test_contrastive_second_hit_flags_both(self, scan_report: ScanReport) -> None:
        report = scan_report(
            as_doc(
                [
                    "The new van is not just fast, but cheap to run.",
                    *filler(3),
                    "Boris says the bus is not just old, but slow in snow.",
                ]
            )
        )
        assert report["families"]["contrastive"] == {"hits": 2, "flagged": 2}

    def test_lone_contrastive_does_not_hide_an_overlapping_tell(
        self, scan_report: ScanReport
    ) -> None:
        report = scan_report("This should be treated as a guide rather than simply a rule.\n")
        assert report["families"]["contrastive"] == {"hits": 1, "flagged": 0}
        assert [(f["family"], f["span"]) for f in report["findings"]] == [
            ("claude-2026", "rather than simply")
        ]

    @pytest.mark.parametrize(
        "sentence",
        [
            "The van is a tool, not a toy.",
            "Pick the bus; not the train.",
            "We fixed the leak \u2014 not the roof.",
            "Treat it as a draft, Not a promise.",
        ],
    )
    def test_comma_not_flags_a_single_hit(self, scan_report: ScanReport, sentence: str) -> None:
        report = scan_report(as_doc([sentence, *filler(3)]))
        assert report["families"]["comma-not"] == {"hits": 1, "flagged": 1}

    def test_comma_not_flags_every_hit(self, scan_report: ScanReport) -> None:
        report = scan_report(
            as_doc(["The van is a tool, not a toy.", *filler(3), "Boris walked, not ran."])
        )
        assert report["families"]["comma-not"] == {"hits": 2, "flagged": 2}

    @pytest.mark.parametrize(
        "sentence",
        [
            "We go whether or not it rains.",
            "Everyone came, not least the goats.",
            "She stayed, not because she wanted to.",
            "It took an hour, not even close to the record.",
            "The roof did not leak.",
        ],
    )
    def test_comma_not_skips_other_negations(self, scan_report: ScanReport, sentence: str) -> None:
        report = scan_report(as_doc([sentence, *filler(3)]))
        assert "comma-not" not in report["families"]

    @pytest.mark.parametrize(
        ("sentence", "family"),
        [
            (
                "She left early, not because she was tired, but because the bus was due.",
                "not-because",
            ),
            ("The team wants no meetings, no tickets, just code.", "no-x-no-y"),
            ("Let that sink in.", "command-closer"),
            ("While specific details are limited, the plant opened in spring.", "source-hedge"),
            ("The figure is an estimate based on available information.", "source-hedge"),
            ("The survey does not by itself establish a trend.", "source-hedge"),
            ("Here's where it gets interesting for the goats.", "false-suspense"),
            ("Here's what nobody told the village about the dam.", "false-suspense"),
            ("We went from sketches to prototypes to a full product line.", "false-range"),
            ("In conclusion, the bridge held through the winter.", "summary-opener"),
            ("Think of it as a mailbox for the whole farm.", "analogy-opener"),
            ("Rather than repaint the barn, Dana replaced the boards.", "rather-opener"),
            ("Imagine a world where every bus runs on time.", "imagine-opener"),
            ("The new shed means less clutter, more room.", "less-more"),
            ("Tinder meets LinkedIn.", "x-meets-y"),
            ("And honestly? The van was fine.", "honest-aside"),
            ("The real question is who pays for the fence.", "real-question"),
            ("The slow gate is not a bug, it's a feature.", "bug-feature"),
        ],
    )
    def test_shape_rows_flag_one_hit(
        self, scan_report: ScanReport, sentence: str, family: str
    ) -> None:
        report = scan_report(as_doc([sentence, *filler(3)]))
        assert report["families"][family]["flagged"] >= 1

    @pytest.mark.parametrize(
        "sentence",
        [
            "The council meets every Tuesday at the old school hall.",
            "Here's how to replace the fuse in the barn.",
            "Prices rose from May to June.",
            "Think about the route before you leave.",
        ],
    )
    def test_shape_rows_skip_plain_sentences(self, scan_report: ScanReport, sentence: str) -> None:
        report = scan_report(as_doc([sentence, *filler(3)]))
        assert flagged(report) == 0, report["findings"]

    @pytest.mark.parametrize(
        "pair",
        [
            ["This isn't about speed.", "It's about trust between the two villages."],
            ["The delay does not mean the bridge failed.", "It means the crew ran out of bolts."],
            ["Dana stayed, not because she liked the job.", "Because the goats needed her."],
        ],
    )
    def test_split_negation_flags_the_denial(
        self, scan_report: ScanReport, pair: list[str]
    ) -> None:
        report = scan_report(as_doc([" ".join(pair), *filler(3)]))
        assert report["families"]["split-negation"] == {"hits": 1, "flagged": 1}

    def test_split_negation_skips_a_plain_negation(self, scan_report: ScanReport) -> None:
        report = scan_report(
            as_doc(["The roof did not leak in the storm. It held through the night.", *filler(3)])
        )
        assert "split-negation" not in report["families"]

    def test_comma_splices_flag_at_the_tier3_threshold(self, scan_report: ScanReport) -> None:
        splices = [
            "The meeting ran long, nobody took notes, the decision slipped.",
            "The bus came late, the driver shrugged, we walked home.",
            "The rain stopped, the goats came out, the yard dried.",
        ]
        report = scan_report(as_doc([*splices, *filler(3)]))
        assert report["families"]["comma-splice"] == {"hits": 3, "flagged": 3}

    def test_comma_splice_skips_a_list_with_and(self, scan_report: ScanReport) -> None:
        report = scan_report(
            as_doc(["We packed the bread, the cheese, and the apples.", *filler(3)])
        )
        assert "comma-splice" not in report["families"]

    def test_negator_run_flags_both_sentences(self, scan_report: ScanReport) -> None:
        report = scan_report(
            as_doc(
                [
                    "No meetings at all. No tickets either. We just wrote the code all week.",
                    *filler(3),
                ]
            )
        )
        assert report["families"]["negator-run"] == {"hits": 2, "flagged": 2}

    def test_negator_run_skips_long_sentences(self, scan_report: ScanReport) -> None:
        report = scan_report(
            as_doc(
                [
                    "No one on the farm expected the river to rise that fast."
                    " No warning came from the station upstream either.",
                    *filler(3),
                ]
            )
        )
        assert "negator-run" not in report["families"]

    def test_one_added_contrastive_is_not_introduced(self, scan_pair: ScanPair) -> None:
        before = as_doc(filler(4))
        after = as_doc([*filler(4), "The new van is not just fast, but cheap to run."])
        result = scan_pair(before, after)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Introduced: none" in result.stdout.splitlines()

    def test_report_tier_excluded_from_density(self, scan_report: ScanReport) -> None:
        report = scan_report("Elara walked to the shore at dusk with her dog.\n")
        assert [(f["family"], f["tier"]) for f in report["findings"]] == [
            ("fiction-name", "report")
        ]
        assert report["pattern_density"] == 0.0


class TestDensity:
    @pytest.mark.parametrize(
        ("sentence", "expected"),
        [
            ("This matters to every rider who takes the morning ferry.", 20.0),
            ("We delve into the old ferry logs each spring again.", 5.0),
        ],
        ids=["era-2026", "era-2023"],
    )
    def test_era_weights(self, scan_report: ScanReport, sentence: str, expected: float) -> None:
        report = scan_report(as_doc([*filler(9, length=10), sentence]))
        assert report["words"] == 100
        assert report["pattern_density"] == expected

    def test_empty_document_has_zero_density(self, scan_report: ScanReport) -> None:
        report = scan_report("")
        assert (report["words"], report["pattern_density"], report["findings"]) == (0, 0.0, [])


class TestExemptions:
    @pytest.mark.parametrize(
        "text",
        [
            'Words like "delve" mark AI text.',
            "Words like \N{LEFT DOUBLE QUOTATION MARK}delve\N{RIGHT DOUBLE QUOTATION MARK} mark AI"
            " text.",
            "Avoid `delve` in the release notes.",
            "> We delve into the old ferry logs each spring.",
        ],
        ids=["straight-quotes", "curly-quotes", "inline-code", "blockquote"],
    )
    def test_quoted_tell_is_not_a_finding(self, scan_report: ScanReport, text: str) -> None:
        assert scan_report(text + "\n")["findings"] == []


class TestHeadings:
    def test_title_template(self, scan_report: ScanReport) -> None:
        report = scan_report(
            "# The Ultimate Guide to Caching\n\n" + make_sentence("Anna", 12) + "\n"
        )
        assert [(f["family"], f["line"]) for f in report["findings"]] == [("title-template", 1)]


class TestComputed:
    def test_staccato_run(self, scan_report: ScanReport) -> None:
        text = (
            "We left. It rained. Roads flooded. Then the bus finally came around noon to go home.\n"
        )
        assert "staccato-run" in families_found(scan_report(text))

    def test_two_short_sentences_are_not_a_run(self, scan_report: ScanReport) -> None:
        text = "We left. It rained. Then the bus finally came around noon to go home.\n"
        assert "staccato-run" not in families_found(scan_report(text))

    def test_self_answered_question(self, scan_report: ScanReport) -> None:
        report = scan_report("The upshot? Simpler builds.\n")
        computed = [f for f in report["findings"] if f["family"] == "self-answered"]
        assert [(f["tier"], f["era"]) for f in computed] == [("1", "timeless")]

    def test_long_question_is_not_self_answered(self, scan_report: ScanReport) -> None:
        text = (
            "Why did the ferry stop running last spring at all? Nobody knows the full story yet.\n"
        )
        assert "self-answered" not in families_found(scan_report(text))

    def test_opener_repeat_in_one_paragraph(self, scan_report: ScanReport) -> None:
        text = (
            "This van is older than my brother. This road runs past the old mill. "
            "This town sleeps through most of the winter.\n"
        )
        assert "opener-repeat" in families_found(scan_report(text))

    def test_shared_first_word_across_paragraphs_is_fine(self, scan_report: ScanReport) -> None:
        text = as_doc(
            [
                "This van is older than my brother.",
                "This road runs past the old mill.",
                "This town sleeps through most of the winter.",
            ]
        )
        assert "opener-repeat" not in families_found(scan_report(text))

    def test_opener_repeat_of_two_words_across_the_document(self, scan_report: ScanReport) -> None:
        text = as_doc(
            [
                "The ferry left early on the first cold morning.",
                "The ferry carried two brown goats across the river.",
                "The ferry docked late because the wind turned.",
            ]
        )
        assert "opener-repeat" in families_found(scan_report(text))

    def test_aphoristic_closers_in_every_eligible_paragraph(self, scan_report: ScanReport) -> None:
        closers = ["Some roads never end.", "The sea keeps its own counsel."]
        text = (
            "Anna walked past the old mill and saw two brown goats. "
            "Boris fixed the wooden gate near the river before lunch. "
            f"{closers[0]}\n\n"
            "Clara rowed across the lake on a cold autumn morning. "
            "Dmitri waited by the dock with their grey dog. "
            f"{closers[1]}\n"
        )
        report = scan_report(text)
        assert {
            f["sentence"] for f in report["findings"] if f["family"] == "aphoristic-closer"
        } == set(closers)
        assert all(
            f["acceptable"] for f in report["findings"] if f["family"] == "aphoristic-closer"
        )

    def test_one_closer_in_three_paragraphs_is_not_flagged(self, scan_report: ScanReport) -> None:
        text = (
            "Anna walked past the old mill and saw two brown goats. "
            "Boris fixed the wooden gate near the river before lunch. "
            "Some roads never end.\n\n"
            "Clara rowed across the lake on a cold autumn morning. "
            "Dmitri waited by the dock with their grey dog. "
            "Emil watched the ferry until it turned behind the far island.\n\n"
            "Fiona packed the van before dawn on Sunday. "
            "Greta drove the first stretch of the road north. "
            "The bus came at 9 sharp.\n"
        )
        assert "aphoristic-closer" not in families_found(scan_report(text))


class TestRhythm:
    def test_below_20_sentences_is_null(self, scan_report: ScanReport) -> None:
        rhythm = scan_report(filler_doc([5] * 10 + [15] * 9))["rhythm"]
        assert rhythm == {
            "sentences": 19,
            "burstiness": None,
            "band_8_20_share": None,
            "median": None,
            "p90": None,
        }

    def test_equal_lengths_is_minus_one(self, scan_report: ScanReport) -> None:
        rhythm = scan_report(filler_doc([7] * 20))["rhythm"]
        assert (rhythm["burstiness"], rhythm["band_8_20_share"]) == (-1.0, 0.0)

    def test_known_value(self, scan_report: ScanReport) -> None:
        # r = 5/10 = 0.5 and n = 20 give A_n = -0.366 (Kim & Jo, Eq. 22).
        rhythm = scan_report(filler_doc([5] * 10 + [15] * 10))["rhythm"]
        assert rhythm["burstiness"] is not None
        assert round(rhythm["burstiness"], 3) == -0.366
        assert (rhythm["band_8_20_share"], rhythm["median"], rhythm["p90"]) == (0.5, 10, 15)

    def test_code_and_tables_not_sentences(self, scan_report: ScanReport) -> None:
        base = filler_doc([5] * 10 + [15] * 10)
        fence = "```\n" + "The cat sat. Then it slept for a long time.\n" * 30 + "```\n"
        table = "| Name | Note |\n| --- | --- |\n| Anna | The ferry left. It came back. |\n"
        plain = scan_report(base, out="plain.json")
        mixed = scan_report(f"{base}\n{fence}\n{table}", out="mixed.json")
        assert (mixed["sentences"], mixed["words"], mixed["rhythm"]) == (
            plain["sentences"],
            plain["words"],
            plain["rhythm"],
        )

    def test_headings_are_not_rhythm_sentences(self, scan_report: ScanReport) -> None:
        base = filler_doc([5] * 10 + [15] * 10)
        plain = scan_report(base, out="plain.json")
        headed = scan_report(f"# Ferry notes\n\n{base}", out="headed.json")
        assert headed["rhythm"] == plain["rhythm"]


class TestStyle:
    def test_style_block(self, scan_report: ScanReport) -> None:
        # C 5 (it's), E 10 (we have); 10 commas in 110 words; 5 questions; 10 plain endings.
        report = scan_report(as_doc(STYLE_SENTENCES))
        assert report["style"] == {
            "contraction_ratio": 0.333,
            "commas_per_100_words": 9.091,
            "question_rate": 0.25,
            "comma_period_share": 0.5,
        }

    def test_comma_period_share_null_below_20(self, scan_report: ScanReport) -> None:
        style = scan_report(as_doc(STYLE_SENTENCES[:19]))["style"]
        assert style["comma_period_share"] is None
        assert style["question_rate"] == 0.263

    def test_colons_break_the_comma_period_shape(self, scan_report: ScanReport) -> None:
        assert scan_report(as_doc(COMMA_PERIOD + COLON))["style"]["comma_period_share"] == 0.3

    def test_no_contractions_or_pairs_is_null(self, scan_report: ScanReport) -> None:
        style = scan_report(filler_doc([10] * 3))["style"]
        assert style["contraction_ratio"] is None


class TestBaseline:
    def test_introduced_tell_fails(self, scan_pair: ScanPair, tmp_path: Path) -> None:
        result = scan_pair(as_doc(filler(6)), as_doc([*filler(6), "This matters."]))
        assert result.returncode == 1, result.stderr
        lines = result.stdout.splitlines()
        assert "Introduced: 1" in lines
        assert any(line.startswith('introduced claude-2026: "This matters"') for line in lines)
        baseline = read_baseline(tmp_path / "after.json")
        assert set(baseline) == {
            "file",
            "pattern_density_before",
            "findings_before",
            "introduced",
            "rhythm_regressed",
            "reasons",
            "burstiness_before",
            "band_8_20_share_before",
            "clean_kept",
            "clean_total",
        }
        assert len(baseline["introduced"]) == 1

    @pytest.mark.parametrize(
        ("added", "expected_code", "expected_introduced"),
        [([], 0, []), (["This matters."], 1, ["claude-2026"])],
        ids=["shrink-only", "shrink-plus-added-tell"],
    )
    def test_shrinking_does_not_introduce_existing_tells(
        self,
        scan_pair: ScanPair,
        added: list[str],
        expected_code: int,
        expected_introduced: list[str],
    ) -> None:
        # 3 tier-3 hits sit under the 200-word threshold of 6, then flag at 100 words (threshold 3).
        sentences = [
            make_sentence(FIRST_WORDS[i], 10, *TIER3_WORDS[i : i + 1] if i < 3 else [])
            for i in range(20)
        ]
        result = scan_pair(as_doc(sentences), as_doc([*sentences[:10], *added]))
        assert result.returncode == expected_code, result.stdout + result.stderr
        lines = result.stdout.splitlines()
        assert f"Introduced: {len(expected_introduced) or 'none'}" in lines
        introduced = [line.split(":")[0] for line in lines if line.startswith("introduced ")]
        assert introduced == [f"introduced {family}" for family in expected_introduced]

    def test_unchanged_input_hits_are_not_introduced(self, scan_pair: ScanPair) -> None:
        # 3 unflagged tier-3 hits in the input; 3 more in new sentences flag the family.
        kept = [
            make_sentence(FIRST_WORDS[i], 10, *TIER3_WORDS[i : i + 1] if i < 3 else [])
            for i in range(20)
        ]
        added = [make_sentence(FIRST_WORDS[i], 10, TIER3_WORDS[i - 17]) for i in range(20, 23)]
        result = scan_pair(as_doc(kept), as_doc([*kept, *added]))
        assert result.returncode == 1, result.stdout + result.stderr
        lines = result.stdout.splitlines()
        assert "Introduced: 3" in lines
        spans = [line.split('"')[1] for line in lines if line.startswith("introduced ")]
        assert sorted(spans) == sorted(TIER3_WORDS[3:6])

    def test_removed_tells_pass(self, scan_pair: ScanPair) -> None:
        before = as_doc(
            [
                "We delve into the old ferry logs each spring again.",
                "I hope this helps.",
                *filler(4),
            ]
        )
        after = as_doc(["We read the old ferry logs each spring again.", *filler(4)])
        result = scan_pair(before, after)
        assert result.returncode == 0, result.stdout + result.stderr
        lines = result.stdout.splitlines()
        [density] = [line for line in lines if line.startswith("Pattern density:")]
        assert density.endswith(" to 0.0 per 1,000 words")
        assert float(density.split()[2].replace(",", "")) > 0
        assert "Findings: 2 to 0" in lines
        assert "Introduced: none" in lines

    def test_burstiness_fall_is_a_regression(self, scan_pair: ScanPair) -> None:
        # 25-word sentences sit outside the 8-20 band, so only the burstiness rule fires.
        result = scan_pair(filler_doc([5] * 10 + [15] * 10), filler_doc([25] * 20))
        assert result.returncode == 1, result.stderr
        assert rhythm_lines(result.stdout) == ["rhythm burstiness fell"]
        assert "Introduced: none" in result.stdout.splitlines()

    def test_band_rise_is_a_regression(self, scan_pair: ScanPair) -> None:
        # Band share 0.1 -> 0.3 while burstiness rises (-0.177 -> -0.116).
        result = scan_pair(
            filler_doc([5] * 8 + [15] * 2 + [40] * 10), filler_doc([5] * 7 + [15] * 6 + [45] * 7)
        )
        assert result.returncode == 1, result.stderr
        assert rhythm_lines(result.stdout) == ["rhythm more sentences in the 8-20 word band"]

    def test_short_documents_skip_rhythm(self, scan_pair: ScanPair) -> None:
        result = scan_pair(filler_doc([5] * 10 + [15] * 9), filler_doc([25] * 19))
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Rhythm: skipped (fewer than 20 sentences)" in result.stdout.splitlines()
        assert rhythm_lines(result.stdout) == []

    @pytest.mark.parametrize(
        ("changed", "expected_code"),
        [(3, 1), (2, 1), (1, 0)],
        ids=["share-0.45", "share-0.40-boundary", "share-0.35"],
    )
    def test_comma_period_monotone(
        self, scan_pair: ScanPair, changed: int, expected_code: int
    ) -> None:
        result = scan_pair(as_doc(COMMA_PERIOD + COLON), as_doc(colon_to_comma(changed)))
        assert result.returncode == expected_code, result.stdout + result.stderr
        assert "Introduced: none" in result.stdout.splitlines()
        expected = ["rhythm comma-and-period monotone"] if expected_code else []
        assert rhythm_lines(result.stdout) == expected

    def test_dash_fix_is_neutral(self, scan_pair: ScanPair, tmp_path: Path) -> None:
        dashed = [s.replace(", ", " \N{EM DASH} ") for s in COMMA_PERIOD[:4]] + COMMA_PERIOD[4:]
        result = scan_pair(as_doc(dashed + COLON), as_doc(COMMA_PERIOD + COLON))
        assert result.returncode == 0, result.stdout + result.stderr
        before = read_json(tmp_path / "before.json")["style"]["comma_period_share"]
        after = read_json(tmp_path / "after.json")["style"]["comma_period_share"]
        assert (before, after) == (0.3, 0.3)

    def test_clean_sentences_kept(self, scan_pair: ScanPair, tmp_path: Path) -> None:
        clean = filler(4)
        rewritten = make_sentence(FIRST_WORDS[10], 12)
        result = scan_pair(as_doc(["I hope this helps.", *clean]), as_doc([*clean[:3], rewritten]))
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Clean sentences kept: 3/4" in result.stdout.splitlines()
        baseline = read_baseline(tmp_path / "after.json")
        assert (baseline["clean_kept"], baseline["clean_total"]) == (3, 4)

    @pytest.mark.parametrize("content", ["nope", "[1, 2]"])
    def test_bad_baseline_exits_2(
        self, text_checks: TextChecks, write_text: WriteText, content: str
    ) -> None:
        write_text(make_sentence("Anna", 12) + "\n")
        write_text(content, "base.json")
        result = text_checks("scan", "doc.md", "--out", "f.json", "--baseline", "base.json")
        assert result.returncode == 2
        assert result.stderr.splitlines() == [
            "text_checks.py: base.json is not a findings JSON file"
        ]
