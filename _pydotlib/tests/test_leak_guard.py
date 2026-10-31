"""Tests for _pydotlib.leak_guard (pure scanning core)."""

import unittest

from _pydotlib import leak_guard as lg
from _pydotlib.leak_guard import AddedLine, DenylistError, DiffParseError


def scan_one(text: str, path: str = "a.txt", rules=None) -> list[lg.Hit]:
    rules = lg.BUILTIN_RULES if rules is None else rules
    return lg.scan_lines([AddedLine(path, 1, text)], rules)


class TestBuiltinRules(unittest.TestCase):
    def assert_rule(self, hit_line: str, rule: str, miss_line: str) -> None:
        hits = scan_one(hit_line)
        self.assertEqual([h.rule for h in hits], [rule])
        self.assertEqual(scan_one(miss_line), [])

    def test_private_key(self) -> None:
        self.assert_rule(
            "-----BEGIN " + "RSA PRIVATE KEY-----",
            "private-key",
            "-----BEGIN PUBLIC KEY-----",
        )

    def test_github_token(self) -> None:
        self.assert_rule("t=" + "gh" + "p_" + "a" * 36, "github-token", "ghp_short")

    def test_github_pat(self) -> None:
        self.assert_rule(
            "github" + "_pat_" + "A" * 30, "github-token", "github_pat_short"
        )

    def test_aws_key(self) -> None:
        self.assert_rule("k " + "AKI" + "A" + "B" * 16, "aws-access-key", "AKIAshort")

    def test_slack_token(self) -> None:
        self.assert_rule("x" + "oxb-" + "1234567890-abc", "slack-token", "xoxb-1")

    def test_credential_path(self) -> None:
        self.assert_rule(
            "/var/" + "svc/credentials/x", "credential-path", "/var/log/x"
        )

    def test_home_path(self) -> None:
        self.assert_rule("/home/" + "alice/x", "home-path", "/home/testuser/x")
        self.assertEqual(scan_one("/home/user/x"), [])
        self.assertEqual(scan_one("/Users/Shared/x"), [])
        self.assertEqual([h.rule for h in scan_one("/Users/" + "bob/x")], ["home-path"])

    def test_home_path_mixed_allowed_and_not(self) -> None:
        hits = scan_one("/home/testuser/a /home/" + "alice/b")
        self.assertEqual([h.rule for h in hits], ["home-path"])

    def test_pgp_private_key(self) -> None:
        self.assertEqual(
            [h.rule for h in scan_one("-----BEGIN " + "PGP PRIVATE KEY BLOCK-----")],
            ["private-key"],
        )

    def test_home_path_without_trailing_slash(self) -> None:
        for line in ("export HOME=/home/" + "alice", '"/Users/' + 'alice"', "PATH=/home/" + "alice:/bin"):
            self.assertEqual([h.rule for h in scan_one(line)], ["home-path"], line)
        for line in ("/home/testuser", "/home/user", "/home/me/x", "/home/example/x", "/home/u/x"):
            self.assertEqual(scan_one(line), [], line)

    def test_hint_present(self) -> None:
        for r in lg.BUILTIN_RULES:
            self.assertTrue(r.hint)


class TestParseDenylist(unittest.TestCase):
    def test_comments_blank_and_trailing(self) -> None:
        rules = lg.parse_denylist(
            "# c\n\nexample-codename  # why\nre:corp-host[0-9]+\n", "dl"
        )
        self.assertEqual(
            [r.name for r in rules], ["denylist:dl:3", "denylist:dl:4"]
        )
        self.assertEqual(len(scan_one("see EXAMPLE-CODENAME", rules=rules)), 1)
        self.assertEqual(scan_one("# why", rules=rules), [])

    def test_literal_case_insensitive_and_escaped(self) -> None:
        rules = lg.parse_denylist("Example.Corp\n", "dl")
        self.assertEqual(len(scan_one("at example.corp", rules=rules)), 1)
        self.assertEqual(scan_one("exampleXcorp", rules=rules), [])

    def test_regex(self) -> None:
        rules = lg.parse_denylist("re:corp-host[0-9]+\n", "dl")
        self.assertEqual(len(scan_one("CORP-HOST42", rules=rules)), 1)
        self.assertEqual(scan_one("corp-host", rules=rules), [])

    def test_empty_matching_regex_rejected(self) -> None:
        for bad in ("re:", "re:a*", "re:.*", "re:|x", "re:^"):
            with self.assertRaises(DenylistError, msg=bad) as cm:
                lg.parse_denylist("ok\n" + bad + "\n", "dl")
            self.assertIn("dl:2", str(cm.exception))
        lg.parse_denylist("re:.\nre:\\b\n", "dl")

    def test_hint(self) -> None:
        rule = lg.parse_denylist("x\n", "dl")[0]
        self.assertEqual(rule.hint, "move it to a local override, or edit the denylist if it's a false positive")

    def test_malformed_regex(self) -> None:
        with self.assertRaises(DenylistError) as cm:
            lg.parse_denylist("ok\nre:(\n", "mylist")
        self.assertIn("mylist", str(cm.exception))
        self.assertIn("2", str(cm.exception))


DIFF = """\
diff --git a/one.txt b/one.txt
index 111..222 100644
--- a/one.txt
+++ b/one.txt
@@ -1,0 +2,2 @@
+added a
+added b
@@ -10 +12 @@
-old
+new c
\\ No newline at end of file
diff --git a/two.txt b/two.txt
new file mode 100644
index 000..333
--- /dev/null
+++ b/two.txt
@@ -0,0 +1 @@
+two line
diff --git a/gone.txt b/gone.txt
deleted file mode 100644
index 444..000
--- a/gone.txt
+++ /dev/null
@@ -1,2 +0,0 @@
-x
-y
diff --git a/img.png b/img.png
index 1..2 100644
Binary files a/img.png and b/img.png differ
diff --git a/old/path b/new/path
similarity index 90%
rename from old/path
rename to new/path
index 5..6 100644
--- a/old/path
+++ b/new/path
@@ -3,0 +4 @@
+renamed add
"""


class TestParseAddedLines(unittest.TestCase):
    def test_parse(self) -> None:
        got = [(a.path, a.line, a.text) for a in lg.parse_added_lines(DIFF)]
        self.assertEqual(
            got,
            [
                ("one.txt", 2, "added a"),
                ("one.txt", 3, "added b"),
                ("one.txt", 12, "new c"),
                ("two.txt", 1, "two line"),
                ("new/path", 4, "renamed add"),
            ],
        )

    def test_empty(self) -> None:
        self.assertEqual(lg.parse_added_lines(""), [])

    def test_log_headers_ignored(self) -> None:
        text = (
            "commit abc\nAuthor: x\n\n    +++ b/fake\n    msg\n\n"
            "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -0,0 +1 @@\n+real\n"
            "commit def\nAuthor: y\n\n    +not content\n"
        )
        got = [(a.path, a.line, a.text) for a in lg.parse_added_lines(text)]
        self.assertEqual(got, [("f", 1, "real")])

    def test_unicode_line_separators_do_not_end_hunk(self) -> None:
        for sep in ("\x0c", "\u2028", "\x85", "\x1c"):
            text = f"diff --git a/f b/f\n+++ b/f\n@@ -0,0 +1,3 @@\n+x{sep}y\n+second\n+third\n"
            got = [(a.line, a.text) for a in lg.parse_added_lines(text)]
            self.assertEqual(got, [(1, f"x{sep}y"), (2, "second"), (3, "third")])

    def test_crlf_stripped(self) -> None:
        text = "diff --git a/f b/f\r\n+++ b/f\r\n@@ -0,0 +1 @@\r\n+hi\r\n"
        self.assertEqual([a.text for a in lg.parse_added_lines(text)], ["hi"])

    def test_quoted_non_ascii_path(self) -> None:
        text = 'diff --git "a/caf\\303\\251.txt" "b/caf\\303\\251.txt"\n+++ "b/caf\\303\\251.txt"\n@@ -0,0 +1 @@\n+x\n'
        self.assertEqual([(a.path, a.text) for a in lg.parse_added_lines(text)], [("caf\u00e9.txt", "x")])

    def test_quoted_escapes(self) -> None:
        text = 'diff --git a/x b/x\n+++ "b/a\\"b\\\\c\\td.txt"\n@@ -0,0 +1 @@\n+x\n'
        self.assertEqual([a.path for a in lg.parse_added_lines(text)], ['a"b\\c\td.txt'])

    def test_path_with_space_and_trailing_tab(self) -> None:
        text = "diff --git a/sp ace.txt b/sp ace.txt\n+++ b/sp ace.txt\t\n@@ -0,0 +1 @@\n+x\n"
        self.assertEqual([a.path for a in lg.parse_added_lines(text)], ["sp ace.txt"])

    def test_unparseable_header_fails_closed(self) -> None:
        text = "diff --git a/f b/f\n+++ weird/f\n@@ -0,0 +1 @@\n+x\n"
        with self.assertRaises(DiffParseError) as cm:
            lg.parse_added_lines(text)
        self.assertIn("weird/f", str(cm.exception))

    def test_deletion_only_unparseable_ok(self) -> None:
        text = "diff --git a/f b/f\n+++ weird/f\n@@ -1 +0,0 @@\n-x\n"
        self.assertEqual(lg.parse_added_lines(text), [])

    def test_plusplus_content_line(self) -> None:
        text = "diff --git a/f b/f\n+++ b/f\n@@ -0,0 +1,2 @@\n+++ x\n+y\n"
        got = [(a.line, a.text) for a in lg.parse_added_lines(text)]
        self.assertEqual(got, [(1, "++ x"), (2, "y")])


class TestScanLines(unittest.TestCase):
    def test_allow_marker(self) -> None:
        tok = "gh" + "p_" + "a" * 36
        self.assertEqual(scan_one(f"{tok} # {lg.ALLOW_MARKER}"), [])

    def test_path_allowlist(self) -> None:
        tok = "gh" + "p_" + "a" * 36
        for p in lg.PATH_ALLOWLIST:
            self.assertEqual(scan_one(tok, path=p), [])

    def test_multiple_rules_one_line(self) -> None:
        line = "AKI" + "A" + "B" * 16 + " /home/" + "alice/x"
        hits = scan_one(line)
        self.assertEqual(
            sorted(h.rule for h in hits), ["aws-access-key", "home-path"]
        )

    def test_hit_fields(self) -> None:
        hit = scan_one("/home/" + "alice/x", path="p")[0]
        self.assertEqual((hit.path, hit.line), ("p", 1))
        self.assertEqual(hit.text, "/home/" + "alice/x")


if __name__ == "__main__":
    unittest.main()
