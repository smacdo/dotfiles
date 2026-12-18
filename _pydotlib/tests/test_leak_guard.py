"""Tests for _pydotlib.leak_guard (scanning core, git plumbing, CLI)."""

from __future__ import annotations

import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _pydotlib import leak_guard as lg
from _pydotlib.leak_guard import AddedLine, DenylistError, DiffParseError
from _pydotlib.sentinel import END_OF_CONFIG_SENTINEL

ROOT = Path(__file__).resolve().parents[2]
LEAK_GUARD = ROOT / "bin" / "leak-guard"
HOOKS = ("pre-commit", "commit-msg", "pre-push")
SHARED_TERM = "fburl" + ".com"
BAD_HOME = "/home/" + "alice/notes"
ZERO = "0" * 40


def git_version() -> tuple[int, int]:
    out = subprocess.run(["git", "--version"], capture_output=True, text=True, check=True).stdout
    m = re.search(r"(\d+)\.(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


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

    def test_credential_path_placeholder_misses(self) -> None:
        self.assertEqual(scan_one("credential paths (`/var/<anything>/credentials/`)"), [])
        self.assertEqual([h.rule for h in scan_one("/var/" + "lib-svc.d/credentials/key")], ["credential-path"])

    def test_home_path_left_boundary(self) -> None:
        for line in ('says "set by /some/not/home/directory/file"', "https://site/home/x", "~/home/x", "./Users/x", "/home/testuser", "/Users/user"):
            self.assertEqual(scan_one(line), [], line)
        for line in ("file:///home/" + "alice/x", "HOME=/home/" + "alice", '"/Users/' + 'alice"', "(/home/" + "alice)"):
            self.assertEqual([h.rule for h in scan_one(line)], ["home-path"], line)

    def test_home_path_under_platform_prefixes(self) -> None:
        for line in (
            "export BROWSER=/mnt/c/Users/" + "alice/AppData/x",
            "/var/home/" + "alice/x",
            "/System/Volumes/Data/Users/" + "alice",
        ):
            self.assertEqual([h.rule for h in scan_one(line)], ["home-path"], line)
        for line in ("/mnt/c/Users/" + "user/x", "/var/home/testuser/x", "/mnt/cd/Users/x", "/variable/home/x"):
            self.assertEqual(scan_one(line), [], line)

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

    def test_context_lines_inside_hunk_keep_later_additions(self) -> None:
        text = "diff --git a/f b/f\n+++ b/f\n@@ -1,4 +1,4 @@\n-a\n+A\n b\n c\n-d\n+D\n@@ -9 +9,2 @@\n-i\n+I\n+J\n"
        got = [(a.line, a.text) for a in lg.parse_added_lines(text)]
        self.assertEqual(got, [(1, "A"), (4, "D"), (9, "I"), (10, "J")])

    def test_blank_context_line_from_suppress_blank_empty(self) -> None:
        text = "diff --git a/f b/f\n+++ b/f\n@@ -1,3 +1,3 @@\n-a\n+A\n\n-c\n+C\n"
        got = [(a.line, a.text) for a in lg.parse_added_lines(text)]
        self.assertEqual(got, [(1, "A"), (3, "C")])

    def test_no_newline_marker_mid_hunk(self) -> None:
        text = "diff --git a/f b/f\n+++ b/f\n@@ -1 +1 @@\n-old\n\\ No newline at end of file\n+new\n"
        self.assertEqual([(a.line, a.text) for a in lg.parse_added_lines(text)], [(1, "new")])

    def test_stray_line_inside_hunk_fails_closed(self) -> None:
        text = "diff --git a/f b/f\n+++ b/f\n@@ -0,0 +1,2 @@\n+x\ngarbage\n+y\n"
        with self.assertRaises(DiffParseError) as cm:
            lg.parse_added_lines(text)
        self.assertIn("garbage", str(cm.exception))

    def test_plusplus_content_line(self) -> None:
        text = "diff --git a/f b/f\n+++ b/f\n@@ -0,0 +1,2 @@\n+++ x\n+y\n"
        got = [(a.line, a.text) for a in lg.parse_added_lines(text)]
        self.assertEqual(got, [(1, "++ x"), (2, "y")])


class TestScanLines(unittest.TestCase):
    def test_allow_marker(self) -> None:
        tok = "gh" + "p_" + "a" * 36
        self.assertEqual(scan_one(f"{tok} # {lg.ALLOW_MARKER}"), [])

    def test_path_allowlist(self) -> None:
        shared = lg.parse_denylist("example-codename\n", lg.SHARED_DENYLIST)
        personal = lg.parse_denylist("example-codename\n", "/x/personal")
        tok = "gh" + "p_" + "a" * 36
        self.assertEqual(scan_one("example-codename", path=lg.SHARED_DENYLIST, rules=shared), [])
        self.assertEqual([h.rule for h in scan_one("example-codename", path=lg.SHARED_DENYLIST, rules=personal)], ["denylist:/x/personal:1"])
        self.assertEqual([h.rule for h in scan_one(tok, path=lg.SHARED_DENYLIST)], ["github-token"])
        self.assertEqual(len(scan_one("example-codename", path="_pydotlib/tests/test_leak_guard.py", rules=shared)), 1)
        self.assertEqual(len(scan_one("example-codename", path="other.txt", rules=shared)), 1)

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


BYPASS = "bypass (deliberate exceptions only): git commit --no-verify / git push --no-verify"


@contextlib.contextmanager
def _chdir(path: Path):
    old = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


class TestMessageLines(unittest.TestCase):
    def test_drops_comment_lines_and_stops_at_scissors(self) -> None:
        text = "subject\n# comment\nbody\n# ------------------------ >8 ------------------------\ndiff junk\n"
        self.assertEqual(lg.message_lines(text, "msg"), [AddedLine("msg", 1, "subject"), AddedLine("msg", 3, "body")])

    def test_scissors_and_comments_use_markers(self) -> None:
        semi = "a\n; c\n; ------------------------ >8 ------------------------\nb\n"
        self.assertEqual([x.text for x in lg.message_lines(semi, "m", (";",))], ["a"])
        self.assertEqual([x.text for x in lg.message_lines(semi, "m")], ["a", "; c", "; ------------------------ >8 ------------------------", "b", ""])
        self.assertEqual([x.text for x in lg.message_lines(semi, "m", ("#", ";"))], ["a"])
        slashes = "a\n/ not a comment\n// c\n// ------------------------ >8 ------------------------\nb\n"
        self.assertEqual([x.text for x in lg.message_lines(slashes, "m", ("//",))], ["a", "/ not a comment"])


class TestFormatReport(unittest.TestCase):
    def test_truncates_and_dedupes_hints(self) -> None:
        hits = [
            lg.Hit("p", 1, "r", "x" * 300, "hint one"),
            lg.Hit("p", 2, "r", "short", "hint one"),
            lg.Hit("q", 3, "s", "z", "hint two"),
        ]
        lines = lg.format_report(hits)
        self.assertEqual(lines[0], "p:1: [r] " + "x" * 157 + "...")
        self.assertEqual(len(lines[0]) - len("p:1: [r] "), 160)
        self.assertEqual(lines[1:3], ["p:2: [r] short", "q:3: [s] z"])
        self.assertEqual(lines[3:], ["fix: hint one", "fix: hint two", BYPASS])

    def test_line_zero_is_file_name_except_for_sentinel(self) -> None:
        lines = lg.format_report([lg.Hit("bin/x-tool.sh", 0, "r", "bin/x-tool.sh", "h"), lg.Hit(".zshrc", 0, lg.SENTINEL_RULE, "sentinel not found", "h")])
        self.assertEqual(lines[:2], ["bin/x-tool.sh:(file name): [r] bin/x-tool.sh", ".zshrc:0: [end-of-config-sentinel] sentinel not found"])


class GitRepoCase(unittest.TestCase):
    """Hermetic temp repo: no system/global git config, HOME and XDG in the temp dir."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        self.repo = self.tmp / "repo"
        self.home.mkdir()
        self.repo.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "XDG_CONFIG_HOME"}
        env.update(HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", S_DOTFILE_ROOT=str(ROOT))
        self.env = env
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.git("init", "-q", "-b", "main")
        self.git("config", "--local", "user.name", "Test User")
        self.git("config", "--local", "user.email", "test@example.com")
        self.git("config", "--local", "commit.gpgsign", "false")

    def git(self, *args: str) -> str:
        result = subprocess.run(["git", *args], cwd=self.repo, env=self.env, capture_output=True, text=True, check=True)
        return result.stdout.strip()

    def write(self, rel: str, content: str | bytes) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)

    def stage(self, rel: str, content: str | bytes) -> None:
        self.write(rel, content)
        self.git("add", "--", rel)

    def commit(self, rel: str, content: str | bytes, msg: str = "change") -> str:
        self.stage(rel, content)
        self.git("commit", "-q", "--no-verify", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def personal(self, text: str) -> Path:
        xdg = self.tmp / "xdg"
        path = xdg / "dotfiles" / "commit-denylist"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.env["XDG_CONFIG_HOME"] = str(xdg)
        os.environ["XDG_CONFIG_HOME"] = str(xdg)
        return path

    def run_cli(self, *args: str, stdin: str = "", env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(LEAK_GUARD), *args],
            cwd=self.repo,
            env=self.env if env is None else env,
            input=stdin,
            capture_output=True,
            text=True,
        )

    def assert_blocked(self, result: subprocess.CompletedProcess[str], *needles: str) -> None:
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        for needle in needles:
            self.assertIn(needle, result.stderr)

    def assert_passed(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class TestPreCommit(GitRepoCase):
    def test_staged_home_path_blocks(self) -> None:
        self.stage("notes.txt", f"ok\nsee {BAD_HOME}\n")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), "notes.txt:2: [home-path] see ", "fix: ", BYPASS)

    def test_clean_change_passes_silently(self) -> None:
        self.personal("example-codename\n")
        self.stage("notes.txt", "hello\n")
        result = self.run_cli("hook", "pre-commit")
        self.assert_passed(result)
        self.assertEqual(result.stderr, "")

    def test_deleting_bad_line_passes(self) -> None:
        self.commit("notes.txt", f"keep\n{BAD_HOME}\n")
        self.stage("notes.txt", "keep\n")
        self.assert_passed(self.run_cli("hook", "pre-commit"))

    def test_line_after_sentinel_blocks(self) -> None:
        self.stage(".bashrc", f"export A=1\n{END_OF_CONFIG_SENTINEL}\necho late\n")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), ".bashrc:3: [end-of-config-sentinel] echo late")

    def test_missing_sentinel_blocks(self) -> None:
        self.stage(".zshrc", "export A=1\n")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), ".zshrc:0: [end-of-config-sentinel] sentinel not found")

    def test_sentinel_ok_passes(self) -> None:
        self.stage(".bashrc", f"export A=1\n{END_OF_CONFIG_SENTINEL}\n")
        self.assert_passed(self.run_cli("hook", "pre-commit"))

    def test_non_utf8_bytes_do_not_crash(self) -> None:
        self.stage("latin1.txt", b"caf\xe9 \xff\xfe ok\n\x00bin\n")
        self.assert_passed(self.run_cli("hook", "pre-commit"))
        self.stage("latin1.txt", b"caf\xe9 " + BAD_HOME.encode() + b"\n")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), "latin1.txt:1: [home-path]")

    def test_prefix_and_quotepath_config_ignored(self) -> None:
        self.git("config", "--local", "diff.noprefix", "true")
        self.git("config", "--local", "diff.mnemonicPrefix", "true")
        self.git("config", "--local", "core.quotePath", "true")
        self.stage("café dir/nötes.txt", f"{BAD_HOME}\n")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), "café dir/nötes.txt:1: [home-path]")

    def test_renamed_allowlisted_file_is_scanned(self) -> None:
        self.git("config", "--local", "diff.renames", "true")
        self.commit("githooks/denylist", f"{BAD_HOME}\n")
        self.git("mv", "githooks/denylist", "moved.txt")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), "moved.txt:1: [home-path]")

    def test_inter_hunk_context_config_ignored(self) -> None:
        self.commit("notes.txt", "one\ntwo\nthree\nfour\nfive\n")
        self.git("config", "--local", "diff.interHunkContext", "10")
        self.stage("notes.txt", f"ONE\ntwo\nthree\n{BAD_HOME}\nfive\n")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), "notes.txt:4: [home-path]")

    def test_real_commit_through_hooks_path(self) -> None:
        self.git("config", "--local", "core.hooksPath", str(ROOT / "githooks"))
        self.commit("notes.txt", "clean\n")
        self.write("notes.txt", f"clean\n{BAD_HOME}\n")
        blocked = subprocess.run(["git", "commit", "-q", "-am", "x"], cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(blocked.returncode, 1, blocked.stderr)
        self.assertIn("notes.txt:2: [home-path]", blocked.stderr)
        self.write("notes.txt", "clean\nfine\n")
        ok = subprocess.run(["git", "commit", "-q", "-am", "y"], cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)


class TestCommitMsg(GitRepoCase):
    def run_msg(self, text: str) -> subprocess.CompletedProcess[str]:
        path = self.tmp / "COMMIT_EDITMSG"
        path.write_text(text)
        return self.run_cli("hook", "commit-msg", str(path))

    def test_shared_denylist_term_blocks(self) -> None:
        result = self.run_msg(f"add link\n\nsee https://{SHARED_TERM}/x\n")
        self.assert_blocked(result, "commit-msg:3: [denylist:githooks/denylist:")

    def test_term_in_comment_line_passes(self) -> None:
        self.assert_passed(self.run_msg(f"add link\n# {SHARED_TERM}\n"))

    def test_term_in_non_comment_line_blocks(self) -> None:
        self.assert_blocked(self.run_msg(f"add link\n# comment\n {SHARED_TERM}\n"), "commit-msg:3: [denylist:githooks/denylist:")

    def test_comment_markers_from_config(self) -> None:
        self.assertEqual(lg.comment_markers(self.repo), ("#",))
        self.git("config", "--local", "core.commentChar", ";")
        self.assertEqual(lg.comment_markers(self.repo), (";",))
        self.git("config", "--local", "core.commentString", "//")
        self.assertEqual(lg.comment_markers(self.repo), ("//",))
        self.git("config", "--local", "core.commentString", "auto")
        self.assertEqual(lg.comment_markers(self.repo), tuple("#;@!$%^&|:"))

    def test_comment_markers_last_setting_wins(self) -> None:
        self.git("config", "--local", "core.commentString", "%")
        self.git("config", "--local", "core.commentChar", ";")
        self.assertEqual(lg.comment_markers(self.repo), (";",))

    def git_commit(self, *args: str, editor: bool = False) -> subprocess.CompletedProcess[str]:
        env = dict(self.env)
        if editor:
            script = self.tmp / "editor.py"
            script.write_text(
                "import sys\npath = sys.argv[1]\ntext = open(path).read()\nopen(path, 'w').write('edit message\\n' + text)\n"
            )
            env["GIT_EDITOR"] = f'"{sys.executable}" "{script}"'
        return subprocess.run(["git", "commit", *args], cwd=self.repo, env=env, capture_output=True, text=True)

    def test_hash_message_passes_commit_msg_but_blocks_push(self) -> None:
        self.git("config", "--local", "core.hooksPath", str(ROOT / "githooks"))
        self.stage("a.txt", "clean\n")
        result = self.git_commit("-q", "-m", f"#{SHARED_TERM} hotfix")
        self.assertEqual(result.returncode, 0, result.stderr)
        head = self.git("rev-parse", "HEAD")
        push = self.run_cli("hook", "pre-push", "origin", stdin=f"refs/heads/main {head} refs/heads/main {ZERO}\n")
        self.assert_blocked(push, f"commit:{head[:7]}:1: [denylist:githooks/denylist:")

    def test_editor_commit_with_untracked_term_file_passes(self) -> None:
        self.personal("zorblax\n")
        self.git("config", "--local", "core.hooksPath", str(ROOT / "githooks"))
        self.write("zorblax-notes.txt", "untracked\n")
        self.stage("a.txt", "clean\n")
        result = self.git_commit(editor=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("log", "-1", "--format=%B"), "edit message")

    def test_editor_commit_uses_last_comment_setting(self) -> None:
        self.personal("zorblax\n")
        self.git("config", "--local", "core.hooksPath", str(ROOT / "githooks"))
        self.git("config", "--local", "core.commentString", "%")
        self.git("config", "--local", "core.commentChar", ";")
        self.write("zorblax-notes.txt", "untracked\n")
        self.stage("a.txt", "clean\n")
        result = self.git_commit(editor=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("log", "-1", "--format=%B"), "edit message")

    @unittest.skipIf(git_version() < (2, 45), "core.commentString needs git 2.45+")
    def test_comment_string_verbose_commit_deleting_term_line_passes(self) -> None:
        self.personal("zorblax\n")
        self.commit("notes.txt", "keep\nzorblax line\n")
        self.git("config", "--local", "core.hooksPath", str(ROOT / "githooks"))
        self.git("config", "--local", "core.commentString", "//")
        self.stage("notes.txt", "keep\n")
        result = self.git_commit("-v", editor=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("log", "-1", "--format=%B"), "edit message")

    def test_scissors_honors_comment_char(self) -> None:
        self.git("config", "--local", "core.commentChar", ";")
        semi = f"subject\n; ------------------------ >8 ------------------------\n{SHARED_TERM}\n"
        self.assert_passed(self.run_msg(semi))
        hashed = f"subject\n# ------------------------ >8 ------------------------\n{SHARED_TERM}\n"
        self.assert_blocked(self.run_msg(hashed), "commit-msg:3:")

    def test_scissors_with_auto_comment_char(self) -> None:
        self.git("config", "--local", "core.commentChar", "auto")
        for char in "#;":
            self.assert_passed(self.run_msg(f"subject\n{char} ------------------------ >8 ------------------------\n{SHARED_TERM}\n"))

    def test_term_below_scissors_passes(self) -> None:
        text = f"subject\n# ------------------------ >8 ------------------------\n+{SHARED_TERM}\n"
        self.assert_passed(self.run_msg(text))


class TestFileNames(GitRepoCase):
    TERM = "zorblax"

    def setUp(self) -> None:
        super().setUp()
        path = self.personal(self.TERM + "\n")
        self.rule = f"[denylist:{path}:1]"

    def push(self, local_sha: str, remote_sha: str = ZERO) -> subprocess.CompletedProcess[str]:
        stdin = f"refs/heads/main {local_sha} refs/heads/main {remote_sha}\n"
        return self.run_cli("hook", "pre-push", "origin", stdin=stdin)

    def test_empty_new_file_name_blocks_pre_commit(self) -> None:
        self.stage("zorblax-notes.txt", "")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), f"zorblax-notes.txt:(file name): {self.rule} zorblax-notes.txt")

    def test_odd_file_name_blocks_pre_commit(self) -> None:
        self.git("config", "--local", "core.quotePath", "true")
        self.stage("café dir/zorblax\tx.txt", "")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), f"café dir/zorblax\tx.txt:(file name): {self.rule}")

    def test_renamed_into_codename_path_blocks_pre_commit(self) -> None:
        self.git("config", "--local", "diff.renames", "true")
        self.commit("tool.sh", "echo hi\n")
        (self.repo / "bin").mkdir()
        self.git("mv", "tool.sh", "bin/zorblax-tool.sh")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), f"bin/zorblax-tool.sh:(file name): {self.rule}")

    def test_modified_file_name_not_rescanned(self) -> None:
        self.commit("zorblax-notes.txt", "one\n")
        self.stage("zorblax-notes.txt", "one\ntwo\n")
        self.assert_passed(self.run_cli("hook", "pre-commit"))

    def test_empty_new_file_name_blocks_pre_push(self) -> None:
        base = self.commit("a.txt", "clean\n")
        head = self.commit("zorblax-notes.txt", "")
        self.assert_blocked(self.push(head, remote_sha=base), f"zorblax-notes.txt:(file name): {self.rule}")
        self.assert_blocked(self.push(head), f"zorblax-notes.txt:(file name): {self.rule}")

    def test_gitlink_name_blocks_with_ignore_submodules_all(self) -> None:
        self.git("config", "--local", "diff.ignoreSubmodules", "all")
        base = self.commit("a.txt", "clean\n")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{base},zorblax-link")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), f"zorblax-link:(file name): {self.rule}")
        self.git("commit", "-q", "--no-verify", "-m", "link")
        head = self.git("rev-parse", "HEAD")
        self.assert_blocked(self.push(head, remote_sha=base), f"zorblax-link:(file name): {self.rule}")

    def test_renamed_into_codename_path_blocks_pre_push(self) -> None:
        self.git("config", "--local", "diff.renames", "true")
        base = self.commit("tool.sh", "echo hi\n")
        (self.repo / "bin").mkdir()
        self.git("mv", "tool.sh", "bin/zorblax-tool.sh")
        self.git("commit", "-q", "--no-verify", "-m", "move")
        head = self.git("rev-parse", "HEAD")
        self.assert_blocked(self.push(head, remote_sha=base), f"bin/zorblax-tool.sh:(file name): {self.rule}")


class TestPrePush(GitRepoCase):
    def push(self, local_sha: str, remote_sha: str = ZERO, ref: str = "refs/heads/main") -> subprocess.CompletedProcess[str]:
        stdin = f"{ref} {local_sha} {ref} {remote_sha}\n"
        return self.run_cli("hook", "pre-push", "origin", "https://example.com/r.git", stdin=stdin)

    def test_new_branch_with_bad_commit_blocks(self) -> None:
        self.commit("a.txt", "clean\n")
        head = self.commit("notes.txt", f"{BAD_HOME}\n")
        self.assert_blocked(self.push(head), "notes.txt:1: [home-path]", BYPASS)

    def test_merge_only_additions_are_scanned(self) -> None:
        base = self.commit("base.txt", "base\n")
        self.git("checkout", "-qb", "topic")
        self.commit("topic.txt", "topic\n")
        self.git("checkout", "-q", "main")
        self.git("merge", "--no-ff", "--no-commit", "topic")
        self.stage("notes.txt", f"{BAD_HOME}\n")
        self.stage(SHARED_TERM, "")
        self.git("commit", "-qm", "merge topic")
        self.assert_blocked(
            self.push(self.git("rev-parse", "HEAD"), remote_sha=base),
            "notes.txt:1: [home-path]", f"{SHARED_TERM}:(file name):",
        )

    def test_root_commit_scanned_despite_config(self) -> None:
        self.git("config", "--local", "log.showRoot", "false")
        self.git("config", "--local", "diff.noprefix", "true")
        head = self.commit("notes.txt", f"{BAD_HOME}\n")
        self.assert_blocked(self.push(head), "notes.txt:1: [home-path]")

    def test_added_then_removed_still_blocks(self) -> None:
        self.commit("a.txt", "clean\n")
        self.commit("notes.txt", f"x\n{BAD_HOME}\n")
        head = self.commit("notes.txt", "x\n")
        self.assert_blocked(self.push(head), "notes.txt:2: [home-path]")

    def test_deletion_passes(self) -> None:
        bad = self.commit("notes.txt", f"{BAD_HOME}\n")
        result = self.run_cli("hook", "pre-push", "origin", stdin=f"(delete) {ZERO} refs/heads/x {bad}\n")
        self.assert_passed(result)

    def test_bad_commit_message_blocks(self) -> None:
        head = self.commit("a.txt", "clean\n", msg=f"subject\n\nlink {SHARED_TERM}")
        self.assert_blocked(self.push(head), f"commit:{head[:7]}:3: [denylist:githooks/denylist:")

    def test_existing_remote_ref_scans_only_new_commits(self) -> None:
        base = self.commit("a.txt", "clean\n")
        bad = self.commit("notes.txt", f"{BAD_HOME}\n")
        head = self.commit("b.txt", "clean\n")
        self.assert_passed(self.push(head, remote_sha=bad))
        self.assert_blocked(self.push(head, remote_sha=base), "notes.txt:1: [home-path]")

    def test_new_ref_skips_commits_already_on_remotes(self) -> None:
        bad = self.commit("notes.txt", f"{BAD_HOME}\n")
        self.git("update-ref", "refs/remotes/origin/main", bad)
        head = self.commit("b.txt", "clean\n")
        self.assert_passed(self.push(head, ref="refs/heads/feature"))

    def test_unknown_remote_sha_falls_back_to_new_ref_range(self) -> None:
        head = self.commit("notes.txt", f"{BAD_HOME}\n")
        self.assert_blocked(self.push(head, remote_sha="1" * 40), "notes.txt:1: [home-path]")

    def test_malformed_input_fails_closed(self) -> None:
        self.commit("a.txt", "clean\n")
        self.assert_blocked(self.run_cli("hook", "pre-push", "origin", stdin="garbage\n"), "--no-verify")

    def test_inter_hunk_context_config_ignored(self) -> None:
        self.commit("notes.txt", "one\ntwo\nthree\nfour\nfive\n")
        self.git("config", "--local", "diff.interHunkContext", "10")
        head = self.commit("notes.txt", f"ONE\ntwo\nthree\n{BAD_HOME}\nfive\n")
        self.assert_blocked(self.push(head), "notes.txt:4: [home-path]")

    def push_ref(self, ref: str) -> subprocess.CompletedProcess[str]:
        sha = self.git("rev-parse", ref)
        return self.run_cli("hook", "pre-push", "origin", stdin=f"{ref} {sha} {ref} {ZERO}\n")

    def make_blob(self, content: str) -> str:
        self.write("blob-src", content)
        return self.git("hash-object", "-w", "blob-src")

    def test_annotated_tag_message_blocks(self) -> None:
        self.commit("a.txt", "clean\n")
        self.git("tag", "-a", "v1", "-m", f"release for {SHARED_TERM}")
        self.assert_blocked(self.push_ref("refs/tags/v1"), "tag:v1:1: [denylist:githooks/denylist:")

    def test_nested_tag_messages_scanned(self) -> None:
        self.commit("a.txt", "clean\n")
        self.git("tag", "-a", "inner", "-m", f"inner {SHARED_TERM}")
        self.git("tag", "-a", "outer", "-m", "outer clean", "inner")
        self.assert_blocked(self.push_ref("refs/tags/outer"), "tag:outer:1: [denylist:githooks/denylist:")

    def test_annotated_tag_peels_to_commit_range(self) -> None:
        self.commit("notes.txt", f"{BAD_HOME}\n")
        self.git("tag", "-a", "v1", "-m", "clean release")
        self.assert_blocked(self.push_ref("refs/tags/v1"), "notes.txt:1: [home-path]")

    def test_lightweight_tag_on_clean_commit_passes(self) -> None:
        self.commit("a.txt", "clean\n")
        self.git("tag", "v2")
        self.assert_passed(self.push_ref("refs/tags/v2"))

    def test_tag_on_blob_with_home_path_blocks(self) -> None:
        self.commit("a.txt", "clean\n")
        blob = self.make_blob(f"ok\n{BAD_HOME}\n")
        self.git("tag", "-a", "b1", "-m", "blob tag", blob)
        self.assert_blocked(self.push_ref("refs/tags/b1"), f"blob:{blob[:7]}:2: [home-path]")
        self.git("tag", "b2", blob)
        self.assert_blocked(self.push_ref("refs/tags/b2"), f"blob:{blob[:7]}:2: [home-path]")

    def test_tag_on_binary_blob_skipped(self) -> None:
        self.commit("a.txt", "clean\n")
        self.write("bin-src", b"\x00" + BAD_HOME.encode())
        blob = self.git("hash-object", "-w", "bin-src")
        self.git("tag", "bb", blob)
        self.assert_passed(self.push_ref("refs/tags/bb"))

    def test_tag_on_tree_fails_closed(self) -> None:
        self.commit("a.txt", "clean\n")
        self.git("tag", "-a", "t1", "-m", "tree tag", "HEAD^{tree}")
        self.assert_blocked(self.push_ref("refs/tags/t1"), "pushing a tree object", "--no-verify")

    def test_pushed_added_lines_paths_and_line_numbers(self) -> None:
        head = self.commit("f.txt", "x\ny\n", msg="subject\n\nbody")
        lines = lg.pushed_added_lines(self.repo, [f"refs/heads/main {head} refs/heads/main {ZERO}\n"])
        self.assertIn(AddedLine(f"commit:{head[:7]}", 1, "subject"), lines)
        self.assertIn(AddedLine(f"commit:{head[:7]}", 3, "body"), lines)
        self.assertIn(AddedLine("f.txt", 2, "y"), lines)


class TestRuleLoading(GitRepoCase):
    def test_load_rules_reads_shared_and_personal(self) -> None:
        guard = self.tmp / "guard"
        (guard / "githooks").mkdir(parents=True)
        (guard / "githooks" / "denylist").write_text("# c\nalpha\nbeta\n")
        personal = self.tmp / "personal"
        personal.write_text("gamma\n")
        rules, warnings = lg.load_rules(guard, personal)
        self.assertEqual(len(rules), len(lg.BUILTIN_RULES) + 3)
        self.assertEqual(warnings, [])

    def test_load_rules_missing_personal_warns(self) -> None:
        missing = self.tmp / "nope"
        rules, warnings = lg.load_rules(ROOT, missing)
        self.assertGreater(len(rules), len(lg.BUILTIN_RULES))
        self.assertEqual(warnings, [f"personal denylist not found at {missing}; run bootstrap.py to create it"])

    def test_load_rules_empty_personal_warns(self) -> None:
        personal = self.tmp / "personal"
        personal.write_text("# nothing private yet\n\n")
        rules, warnings = lg.load_rules(ROOT, personal)
        self.assertGreater(len(rules), len(lg.BUILTIN_RULES))
        self.assertEqual(warnings, [f"personal denylist {personal} has no entries; add private terms to protect them"])

    def test_default_personal_denylist_uses_xdg(self) -> None:
        xdg = self.tmp / "xdg"
        os.environ["XDG_CONFIG_HOME"] = str(xdg)
        self.assertEqual(lg.default_personal_denylist(), xdg / "dotfiles" / "commit-denylist")

    def test_missing_personal_warns_and_hits_decide_exit(self) -> None:
        self.stage("a.txt", "clean\n")
        result = self.run_cli("hook", "pre-commit")
        self.assert_passed(result)
        self.assertIn("warning: personal denylist not found at", result.stderr)
        self.stage("b.txt", f"{BAD_HOME}\n")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), "warning: personal denylist not found at", "[home-path]")

    def test_personal_term_blocks(self) -> None:
        path = self.personal("example-codename\n")
        self.stage("a.txt", "the EXAMPLE-CODENAME project\n")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), f"a.txt:1: [denylist:{path}:1]")

    def test_personal_term_in_guard_files_blocks(self) -> None:
        path = self.personal("example-codename\n")
        for rel in ("githooks/denylist", "_pydotlib/tests/test_leak_guard.py"):
            with self.subTest(rel=rel):
                self.git("reset", "-q")
                self.stage(rel, "example-codename\n")
                self.assert_blocked(self.run_cli("hook", "pre-commit"), f"{rel}:1: [denylist:{path}:1]")

    def test_home_path_in_shared_denylist_blocks(self) -> None:
        self.stage("githooks/denylist", f"{BAD_HOME}\n")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), "githooks/denylist:1: [home-path]")

    def test_shared_terms_in_shared_denylist_pass(self) -> None:
        self.stage("githooks/denylist", f"{SHARED_TERM}\n")
        self.assert_passed(self.run_cli("hook", "pre-commit"))
        self.stage("other.txt", f"{SHARED_TERM}\n")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), "other.txt:1: [denylist:githooks/denylist:")

    def test_guard_files_scan_clean(self) -> None:
        result = subprocess.run(
            [sys.executable, str(LEAK_GUARD), "scan", "githooks/denylist", "_pydotlib/tests/test_leak_guard.py"],
            cwd=ROOT, env=self.env, capture_output=True, text=True,
        )
        self.assert_passed(result)
        self.assertIn("scanned 2 files (0 binary skipped): 0 hits", result.stderr)

    def test_malformed_personal_fails_closed(self) -> None:
        path = self.personal("ok\nre:(\n")
        self.stage("a.txt", "clean\n")
        self.assert_blocked(self.run_cli("hook", "pre-commit"), f"{path}:2", "--no-verify")


class TestFailClosed(GitRepoCase):
    def run_main(self, *argv: str) -> tuple[int, str]:
        buf = io.StringIO()
        with _chdir(self.repo), contextlib.redirect_stderr(buf):
            code = lg.main(list(argv))
        return code, buf.getvalue()

    def test_internal_error_blocks(self) -> None:
        self.stage("a.txt", "clean\n")
        with patch.object(lg, "staged_added_lines", side_effect=RuntimeError("boom")):
            code, err = self.run_main("hook", "pre-commit")
        self.assertEqual(code, 1)
        self.assertIn("boom", err)
        self.assertIn("--no-verify", err)

    def test_diff_parse_error_blocks(self) -> None:
        self.stage("a.txt", "clean\n")
        with patch.object(lg, "staged_added_lines", side_effect=DiffParseError("cannot parse file header 'x'")):
            code, err = self.run_main("hook", "pre-commit")
        self.assertEqual(code, 1)
        self.assertIn("cannot parse file header", err)
        self.assertIn("--no-verify", err)


class TestStatus(GitRepoCase):
    def shared_count(self) -> int:
        return len(lg.parse_denylist((ROOT / "githooks" / "denylist").read_text(), "x"))

    def test_disabled(self) -> None:
        result = self.run_cli("status")
        self.assert_passed(result)
        self.assertIn("hooks: not enabled (core.hooksPath is unset; run bootstrap.py)", result.stdout)
        self.assertIn(f"built-in rules: {len(lg.BUILTIN_RULES)}", result.stdout)
        self.assertIn(f"shared denylist: {ROOT / 'githooks' / 'denylist'} ({self.shared_count()} rules)", result.stdout)
        self.assertIn("personal denylist: ", result.stdout)
        self.assertIn("(not found)", result.stdout)
        self.assertIn("warning: personal denylist not found at", result.stderr)

    def make_hook(self, name: str, mode: int = 0o755) -> None:
        path = self.repo / "githooks" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(mode)

    def test_enabled_with_personal(self) -> None:
        self.git("config", "--local", "core.hooksPath", "githooks")
        for hook in HOOKS:
            self.make_hook(hook)
        path = self.personal("alpha\nre:beta[0-9]\n")
        result = self.run_cli("status")
        self.assert_passed(result)
        self.assertIn("hooks: enabled (core.hooksPath=githooks)", result.stdout)
        self.assertIn(f"personal denylist: {path} (2 rules)", result.stdout)

    def test_hook_files_missing_or_not_executable(self) -> None:
        self.git("config", "--local", "core.hooksPath", "githooks")
        self.make_hook("pre-commit")
        self.make_hook("commit-msg", mode=0o644)
        result = self.run_cli("status")
        self.assert_passed(result)
        self.assertIn(
            "hooks: not enabled (core.hooksPath=githooks, but githooks/commit-msg is not executable; githooks/pre-push is missing)",
            result.stdout,
        )

    def test_foreign_hooks_path(self) -> None:
        self.git("config", "--local", "core.hooksPath", "/elsewhere/hooks")
        result = self.run_cli("status")
        self.assert_passed(result)
        self.assertIn("hooks: not enabled (core.hooksPath=/elsewhere/hooks)", result.stdout)


class TestScan(GitRepoCase):
    def test_default_scans_tracked_text_files(self) -> None:
        self.commit("a.txt", "clean\n")
        self.commit("sub/b.txt", f"first\n{BAD_HOME}\n")
        self.commit("bin.dat", b"\x00\x01" + BAD_HOME.encode())
        os.symlink(BAD_HOME, self.repo / "link")
        self.git("add", "link")
        self.write("untracked.txt", f"{BAD_HOME}\n")
        result = self.run_cli("scan")
        self.assert_blocked(result, "sub/b.txt:2: [home-path]", "link:1: [home-path]")
        self.assertNotIn("untracked.txt", result.stderr)
        self.assertNotIn("bin.dat", result.stderr)
        self.assertIn("leak-guard: scanned 4 files (1 binary skipped): 2 hits", result.stderr)

    def test_default_from_subdirectory_uses_repo_paths(self) -> None:
        self.commit("sub/b.txt", f"{BAD_HOME}\n")
        result = subprocess.run(
            [sys.executable, str(LEAK_GUARD), "scan"], cwd=self.repo / "sub", env=self.env, capture_output=True, text=True
        )
        self.assert_blocked(result, "sub/b.txt:1: [home-path]")

    def test_explicit_paths(self) -> None:
        self.write("u.txt", f"{BAD_HOME}\n")
        self.write("c.txt", "clean\n")
        self.assert_blocked(self.run_cli("scan", "u.txt"), "u.txt:1: [home-path]")
        clean = self.run_cli("scan", "c.txt")
        self.assert_passed(clean)
        self.assertIn("leak-guard: scanned 1 files (0 binary skipped): 0 hits", clean.stderr)


class TestWrappers(GitRepoCase):
    def test_entrypoints_executable(self) -> None:
        for path in [LEAK_GUARD, *(ROOT / "githooks" / h for h in HOOKS)]:
            self.assertTrue(os.access(path, os.X_OK), path)
            self.assertTrue(path.read_text().startswith("#!/usr/bin/env python3\n"), path)
        self.assertFalse(os.access(ROOT / "githooks" / "denylist", os.X_OK))

    def test_hooks_resolve_root_from_own_path(self) -> None:
        env = dict(self.env, S_DOTFILE_ROOT="/nonexistent")
        hooks = ROOT / "githooks"

        def run(hook: str, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.run([str(hooks / hook), *args], cwd=self.repo, env=env, input=stdin, capture_output=True, text=True)

        self.stage("a.txt", "clean\n")
        self.assert_passed(run("pre-commit"))
        self.stage("b.txt", f"{BAD_HOME}\n")
        self.assert_blocked(run("pre-commit"), "b.txt:1: [home-path]")

        msg = self.tmp / "MSG"
        msg.write_text(f"subject {SHARED_TERM}\n")
        self.assert_blocked(run("commit-msg", str(msg)), "commit-msg:1: [denylist:githooks/denylist:")

        self.assert_passed(run("pre-push", "origin", stdin=f"(delete) {ZERO} refs/heads/x {'1' * 40}\n"))


if __name__ == "__main__":
    unittest.main()
