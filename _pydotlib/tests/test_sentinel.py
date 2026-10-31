import unittest

from _pydotlib.sentinel import END_OF_CONFIG_FILES, END_OF_CONFIG_SENTINEL, lines_after_sentinel


class TestLinesAfterSentinel(unittest.TestCase):
    def test_clean_file_has_no_violations(self):
        text = f"export A=1\n{END_OF_CONFIG_SENTINEL}\n"
        self.assertEqual(lines_after_sentinel(text), [])

    def test_content_after_sentinel_is_reported_with_one_based_line_number(self):
        text = f"export A=1\n{END_OF_CONFIG_SENTINEL}\nexport B=2\n"
        self.assertEqual(lines_after_sentinel(text), [(3, "export B=2")])

    def test_blank_lines_after_sentinel_are_ignored(self):
        text = f"{END_OF_CONFIG_SENTINEL}\n\n   \n"
        self.assertEqual(lines_after_sentinel(text), [])

    def test_missing_sentinel_returns_single_zero_entry(self):
        result = lines_after_sentinel("export A=1\n")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][0], 0)
        self.assertIn("sentinel not found", result[0][1])

    def test_last_sentinel_wins(self):
        text = f"{END_OF_CONFIG_SENTINEL}\nfoo\n{END_OF_CONFIG_SENTINEL}\n"
        self.assertEqual(lines_after_sentinel(text), [])

    def test_custom_sentinel(self):
        self.assertEqual(lines_after_sentinel("# end\nx\n", "# end"), [(2, "x")])

    def test_constants(self):
        self.assertEqual(END_OF_CONFIG_FILES, [".bashrc", ".zshrc"])
