import pytest
import text_metrics


class TestMetrics:
    def test_words(self) -> None:
        assert text_metrics.words("don't 8-20 1,200 2.5 :) —") == 4

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("", 0),
            ("it\N{RIGHT SINGLE QUOTATION MARK}s fine", 2),
            ("Ünïcode café menu", 3),
            ("Prices rose 3.5 percent, to 1,200.", 6),
            ("end. Next", 2),
        ],
    )
    def test_word_edges(self, text: str, expected: int) -> None:
        assert text_metrics.words(text) == expected

    def test_contraction_counts(self) -> None:
        text = "It's fine, we have time, but Amara's car can't wait."
        assert text_metrics.contraction_counts(text) == (2, 1)

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("I'm here, they're late, let's go.", (3, 0)),
            ("The van is not ready and we will wait.", (0, 2)),
            ("She cannot come and won\N{RIGHT SINGLE QUOTATION MARK}t call.", (1, 1)),
            ("The dog's bowl and Rosa's coat.", (0, 0)),
        ],
    )
    def test_contraction_edges(self, text: str, expected: tuple[int, int]) -> None:
        assert text_metrics.contraction_counts(text) == expected

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ('He said "go."', "."),
            ("Really?)", "?"),
            ("Wait...", "…"),
            ("Wait…", "…"),
            ("ok :)", ":"),
            ("Done.  \n", "."),
            ("see you there", "e"),
        ],
    )
    def test_unit_end(self, text: str, expected: str) -> None:
        assert text_metrics.unit_end(text) == expected

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("Running late, sorry", True),
            ("ok sounds good", False),
            ("2 Cats came home", True),
            ("«Hola», dijo", True),
            ("42", False),
        ],
    )
    def test_starts_capitalized(self, text: str, expected: bool) -> None:
        assert text_metrics.starts_capitalized(text) is expected
