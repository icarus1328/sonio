import unittest

from textstats import most_common, words


class TextStatsTest(unittest.TestCase):
    def test_words_are_split_on_any_white_space(self) -> None:
        self.assertEqual(words("one two\nthree\tfour"), ["one", "two", "three", "four"])

    def test_punctuation_is_not_part_of_a_word(self) -> None:
        self.assertEqual(words("Hello, world! Hello."), ["hello", "world", "hello"])

    def test_ties_are_in_alphabetical_order(self) -> None:
        self.assertEqual(most_common("b a c a b c d", 3), [("a", 2), ("b", 2), ("c", 2)])


if __name__ == "__main__":
    unittest.main()
