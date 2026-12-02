import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from text_voice import VoiceJson

from tests.mz_creative.conftest import (
    FIRST_WORDS,
    Findings,
    ScanReport,
    TextChecks,
    WriteText,
    as_doc,
    make_sentence,
)

type Profile = Callable[..., dict[str, Any]]
type Register = dict[str, Any]

PROSE_SAMPLE = (
    "We have shipped the fix today. It's live for all users, and nothing broke. "
    "Can you check the dashboard? I don't see errors.\n"
)
CHAT_SAMPLE = "ok sounds good\nRunning late, sorry :)\ncan you grab coffee?\nsee you there\n"
EXEMPLAR = "I'll grab coffee before the standup on Monday morning.\n"
PROFILE_WITH_REGISTERS = """# Voice profile: Sam

## Constants
- emoji, seen in 4/4 samples, rate 1.0/100 words

## Register: friends
Evidence: 4 samples, 900 words, 300 units (ok)
- Sentence length: median 4, p90 9 words
Markers:
- `lol`, seen in 3/4 samples, rate 0.5/100 words

## Register: client
Evidence: 3 samples, 1200 words, 80 units (ok)
Markers:
- exclamation, seen in 1/3 samples, rate 0.1/100 words
"""
PROFILE_WITHOUT_REGISTERS = """# Voice profile: Sam

Markers:
- `lol`, seen in 2/2 samples, rate 0.5/100 words
"""


def doc_with(total_words: int, *marked: str) -> str:
    """`total_words` prose words in 10-word sentences; each `marked` word ends one sentence."""
    count = total_words // 10
    return as_doc(
        [
            make_sentence(FIRST_WORDS[i], 10, *([marked[i]] if i < len(marked) else []))
            for i in range(count)
        ]
    )


def register(report: dict[str, Any], name: str) -> Register:
    found: list[Register] = [entry for entry in report["registers"] if entry["name"] == name]
    assert len(found) == 1, f"register {name!r}: {found}"
    return found[0]


def marker(entry: Register, name: str) -> dict[str, Any]:
    found: list[dict[str, Any]] = [item for item in entry["markers"] if item["marker"] == name]
    assert len(found) == 1, f"marker {name!r}: {found}"
    return found[0]


def voice_of(report: Findings) -> VoiceJson:
    voice = report["voice"]
    assert voice is not None
    return voice


@pytest.fixture
def profile(text_checks: TextChecks, write_text: WriteText, tmp_path: Path) -> Profile:
    """Write each `(register, name, text)` sample, run `profile` and return its JSON."""

    def run_profile(*samples: tuple[str, str, str], expect: int = 0) -> dict[str, Any]:
        for _, name, text in samples:
            write_text(text, name)
        specs = [f"{reg}={name}" for reg, name, _ in samples]
        result = text_checks("profile", "--sample", *specs, "--out", "profile.json")
        assert result.returncode == expect, result.stderr
        report: dict[str, Any] = json.loads((tmp_path / "profile.json").read_text(encoding="utf-8"))
        report["_stdout"] = result.stdout
        return report

    return run_profile


class TestProfile:
    def test_prose_register_numbers(self, profile: Profile) -> None:
        client = register(profile(("client", "a.md", PROSE_SAMPLE)), "client")
        assert {
            key: client[key]
            for key in client
            if key not in {"markers", "candidates", "low_evidence"}
        } == {
            "name": "client",
            "samples": 1,
            "words": 23,
            "units": 4,
            "chat_shaped": False,
            "sentence_length": {"median": 5.5, "p90": 8},
            "commas_per_100_words": 4.348,
            "contraction_ratio": 0.667,
            "final_period_rate": 0.75,
            "question_rate": 0.25,
            "capitalized_line_start_rate": 1.0,
        }

    def test_chat_register_numbers(self, profile: Profile) -> None:
        friends = register(profile(("friends", "b.md", CHAT_SAMPLE)), "friends")
        assert {
            key: friends[key]
            for key in friends
            if key not in {"markers", "candidates", "low_evidence"}
        } == {
            "name": "friends",
            "samples": 1,
            "words": 13,
            "units": 4,
            "chat_shaped": True,
            "sentence_length": {"median": 3.0, "p90": 4},
            "commas_per_100_words": 7.692,
            "contraction_ratio": None,
            "final_period_rate": 0.0,
            "question_rate": 0.25,
            "capitalized_line_start_rate": 0.25,
        }
        emoticon = marker(friends, "emoticon")
        assert (emoticon["samples_seen"], emoticon["samples"], emoticon["rate_per_100_words"]) == (
            1,
            1,
            7.692,
        )

    def test_registers_are_kept_apart(self, profile: Profile) -> None:
        report = profile(("client", "a.md", PROSE_SAMPLE), ("friends", "b.md", CHAT_SAMPLE))
        assert sorted(entry["name"] for entry in report["registers"]) == ["client", "friends"]
        assert (register(report, "client")["words"], register(report, "friends")["words"]) == (
            23,
            13,
        )

    def test_one_sample_is_low_evidence(self, profile: Profile) -> None:
        client = register(profile(("client", "a.md", PROSE_SAMPLE)), "client")
        assert "fewer than 2 samples" in client["low_evidence"]

    def test_short_chat_register_is_low_evidence(self, profile: Profile) -> None:
        # Two samples of 20 three-word lines: 40 lines but only 120 words.
        lines = "see you soon\n" * 20
        report = profile(("friends", "b1.md", lines), ("friends", "b2.md", lines))
        friends = register(report, "friends")
        assert (friends["chat_shaped"], friends["words"]) == (True, 120)
        assert friends["low_evidence"] == ["fewer than 150 words"]
        assert (
            "Registers: friends (2 samples, 120 words, low evidence: fewer than 150 words)"
            in report["_stdout"].splitlines()
        )

    def test_enough_prose_is_not_low_evidence(self, profile: Profile) -> None:
        # 20 thirteen-word lines per sample: median line above 12 words, 520 words of prose.
        text = "\n".join(make_sentence(FIRST_WORDS[i], 13) for i in range(20)) + "\n"
        client = register(profile(("client", "a1.md", text), ("client", "a2.md", text)), "client")
        assert (client["chat_shaped"], client["words"], client["low_evidence"]) == (False, 520, [])

    def test_markers_and_candidates(self, profile: Profile) -> None:
        first = (
            "anyway see you soon :)\nlunch was nice\nanyway the end of the road\n"
            "zebra zebra zebra here\n"
        )
        second = "anyway the bus is late :)\nback at the end of the day\nout of the van now\n"
        friends = register(
            profile(("friends", "b1.md", first), ("friends", "b2.md", second)), "friends"
        )
        emoticon = marker(friends, "emoticon")
        assert (emoticon["samples_seen"], emoticon["samples"]) == (2, 2)
        phrases = {item["phrase"]: item for item in friends["candidates"]}
        assert (phrases["anyway"]["count"], phrases["anyway"]["samples_seen"]) == (3, 2)
        assert "of the" not in phrases
        assert "zebra" not in phrases

    @pytest.mark.parametrize("name", ["Client!", "Client", "1st", "my_reg"])
    def test_bad_register_name(
        self, text_checks: TextChecks, write_text: WriteText, name: str
    ) -> None:
        write_text(PROSE_SAMPLE, "a.md")
        result = text_checks("profile", "--sample", f"{name}=a.md", "--out", "p.json")
        assert result.returncode == 2
        assert result.stderr.splitlines() == [f"text_checks.py: bad register name '{name}'"]


class TestCopy:
    @pytest.fixture
    def exemplar(self, write_text: WriteText) -> Path:
        return write_text(EXEMPLAR, "exemplar.md")

    def test_six_word_run_is_copied(
        self, text_checks: TextChecks, write_text: WriteText, exemplar: Path
    ) -> None:
        write_text("Let's grab coffee before the standup on Friday.\n", "out.md")
        result = text_checks("copy", "out.md", "--against", exemplar.name)
        assert result.returncode == 1
        assert result.stdout.splitlines() == [
            "Copied runs: 1",
            'copied: "grab coffee before the standup on" (line 1)',
        ]

    def test_five_word_run_is_not_copied(
        self, text_checks: TextChecks, write_text: WriteText, exemplar: Path
    ) -> None:
        write_text("Let's grab coffee before the standup at noon.\n", "out.md")
        result = text_checks("copy", "out.md", "--against", exemplar.name)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == ["Copied runs: 0"]

    def test_run_also_in_input_is_not_copied(
        self, text_checks: TextChecks, write_text: WriteText, exemplar: Path
    ) -> None:
        write_text("Let's grab coffee before the standup on Friday.\n", "out.md")
        write_text("We always grab coffee before the standup on weekdays.\n", "in.md")
        result = text_checks("copy", "out.md", "--against", exemplar.name, "--input", "in.md")
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == ["Copied runs: 0"]

    def test_overlapping_runs_merge_into_one_span(
        self, text_checks: TextChecks, write_text: WriteText, exemplar: Path
    ) -> None:
        write_text("Let's grab coffee before the standup on Monday.\n", "out.md")
        result = text_checks("copy", "out.md", "--against", exemplar.name)
        assert result.returncode == 1
        assert result.stdout.splitlines() == [
            "Copied runs: 1",
            'copied: "grab coffee before the standup on Monday" (line 1)',
        ]

    def test_every_against_file_is_checked(
        self, text_checks: TextChecks, write_text: WriteText, exemplar: Path
    ) -> None:
        write_text("The goats slept by the wooden gate all night.\n", "other.md")
        write_text("Later the goats slept by the wooden gate again.\n", "out.md")
        result = text_checks("copy", "out.md", "--against", exemplar.name, "other.md")
        assert result.returncode == 1
        assert 'copied: "the goats slept by the wooden gate" (line 1)' in result.stdout.splitlines()


class TestMarkerCap:
    @pytest.fixture
    def voice_profile(self, write_text: WriteText) -> Path:
        return write_text(PROFILE_WITH_REGISTERS, "voice.md")

    def test_marker_over_cap_fails(self, scan_report: ScanReport, voice_profile: Path) -> None:
        report = scan_report(
            doc_with(100, "lol", "lol"),
            "--profile",
            voice_profile.name,
            "--register",
            "friends",
            expect=1,
        )
        assert voice_of(report)["register"] == "friends"
        markers = {item["marker"]: item for item in voice_of(report)["markers"]}
        assert set(markers) == {"emoji", "lol"}
        assert markers["lol"] == {
            "marker": "lol",
            "cap": 0.5,
            "rate": 2.0,
            "count": 2,
            "allowed": 1,
            "over": True,
        }
        assert markers["emoji"]["over"] is False

    def test_marker_over_cap_line(
        self, text_checks: TextChecks, write_text: WriteText, voice_profile: Path
    ) -> None:
        write_text(doc_with(100, "lol", "lol"))
        result = text_checks(
            "scan",
            "doc.md",
            "--out",
            "f.json",
            "--profile",
            voice_profile.name,
            "--register",
            "friends",
        )
        assert result.returncode == 1
        assert (
            "marker over lol: 2.0/100 words, profile 0.5 (2 found, 1 allowed)"
            in result.stdout.splitlines()
        )

    def test_rate_equal_to_cap_is_within(
        self, scan_report: ScanReport, voice_profile: Path
    ) -> None:
        report = scan_report(
            doc_with(200, "lol"), "--profile", voice_profile.name, "--register", "friends"
        )
        markers = {item["marker"]: item for item in voice_of(report)["markers"]}
        assert (markers["lol"]["rate"], markers["lol"]["over"]) == (0.5, False)

    @pytest.mark.parametrize(
        ("rate_line", "marked", "expected_over"),
        [
            ("rate 0.5/100 words", ("lol",), False),
            ("rate 0.5/100 words", ("lol", "lol", "lol"), True),
            ("rate 0.0/100 words", ("lol",), True),
        ],
        ids=["one-within-cap", "three-over-cap", "zero-cap"],
    )
    def test_short_output_cap_counts_occurrences(
        self,
        scan_report: ScanReport,
        write_text: WriteText,
        rate_line: str,
        marked: tuple[str, ...],
        expected_over: bool,
    ) -> None:
        # 40 words at cap 0.5 allow ceil(0.2) = 1 occurrence; a rate check would fail even one.
        write_text(f"# Voice\n\n- `lol`, seen in 2/2 samples, {rate_line}\n", "voice.md")
        report = scan_report(
            doc_with(40, *marked), "--profile", "voice.md", expect=int(expected_over)
        )
        [item] = voice_of(report)["markers"]
        assert item["over"] is expected_over
        assert item["rate"] == round(len(marked) / 40 * 100, 3)

    def test_literal_marker_is_a_whole_word_any_case(
        self, scan_report: ScanReport, voice_profile: Path
    ) -> None:
        report = scan_report(
            doc_with(100, "LOL", "lol", "lollipop"),
            "--profile",
            voice_profile.name,
            "--register",
            "friends",
            expect=1,
        )
        markers = {item["marker"]: item for item in voice_of(report)["markers"]}
        assert markers["lol"]["rate"] == 2.0

    def test_absent_register_exits_2(
        self, text_checks: TextChecks, write_text: WriteText, voice_profile: Path
    ) -> None:
        write_text(doc_with(100, "lol"))
        result = text_checks(
            "scan",
            "doc.md",
            "--out",
            "f.json",
            "--profile",
            voice_profile.name,
            "--register",
            "work",
        )
        assert result.returncode == 2
        assert result.stderr.splitlines() == ["text_checks.py: register 'work' not in voice.md"]

    def test_omitted_register_checks_constants_only(
        self, scan_report: ScanReport, voice_profile: Path
    ) -> None:
        report = scan_report(doc_with(100, "lol", "lol"), "--profile", voice_profile.name)
        assert voice_of(report)["register"] is None
        assert [item["marker"] for item in voice_of(report)["markers"]] == ["emoji"]

    def test_profile_without_registers_counts_every_marker_line(
        self, scan_report: ScanReport, write_text: WriteText
    ) -> None:
        write_text(PROFILE_WITHOUT_REGISTERS, "voice.md")
        report = scan_report(doc_with(100, "lol", "lol"), "--profile", "voice.md", expect=1)
        assert [(item["marker"], item["over"]) for item in voice_of(report)["markers"]] == [
            ("lol", True)
        ]

    def test_free_form_profile_has_no_markers(
        self, scan_report: ScanReport, write_text: WriteText
    ) -> None:
        write_text("# Voice\n\nShe writes short, warm notes and says lol a lot.\n", "voice.md")
        report = scan_report(doc_with(100, "lol", "lol"), "--profile", "voice.md")
        assert report["voice"] == {"register": None, "markers": []}

    def test_register_needs_profile(self, text_checks: TextChecks, write_text: WriteText) -> None:
        write_text(doc_with(100))
        result = text_checks("scan", "doc.md", "--out", "f.json", "--register", "friends")
        assert result.returncode == 2
        assert result.stderr.splitlines() == ["text_checks.py: --register needs --profile"]
