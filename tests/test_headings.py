import unittest

from text_style import is_subheading, renumber_headings, tone_down_emojis


class HeadingTests(unittest.TestCase):
    def test_parenthesis(self):
        for line in ("3) 준비물", "12) 여행 계획", "💡 1) 팁"):
            self.assertTrue(is_subheading(line), line)

    def test_existing_formats(self):
        for line in ("1. 준비물", "TIP 2. 준비물", "tip3:팁"):
            self.assertTrue(is_subheading(line), line)

    def test_body(self):
        for line in ("3)준비물", "3)", "100) 준비물", "1) 확인해요.", "2) " + "가" * 58):
            self.assertFalse(is_subheading(line), line)

    def test_heading_does_not_consume_body_emoji(self):
        _, lines = tone_down_emojis("", ["💡 3) 준비물", "본문 😊"], 0, 1)
        self.assertEqual(lines, ["3) 준비물", "본문 😊"])

    def test_numbering(self):
        lines = ["9) 준비물", "TIP 5. 팁", "2) 확인해요.", "7. 일정", "{n}) 비용"]
        self.assertEqual(renumber_headings(lines),
                         ["1) 준비물", "TIP 1. 팁", "2) 확인해요.", "2. 일정", "3) 비용"])
