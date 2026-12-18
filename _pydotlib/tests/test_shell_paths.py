"""Tests for PATH de-duplication in shell_profile/paths.sh and .zshenv."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PATHS_SH = REPO_ROOT / "shell_profile" / "paths.sh"


def _run(argv: list[str], home: str, extra_env: dict[str, str] | None = None) -> str:
    env = {"HOME": home, "PATH": "/usr/bin:/bin"}
    env.update(extra_env or {})
    result = subprocess.run(
        argv, env=env, capture_output=True, text=True, check=True, cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL,
    )
    return result.stdout


class DedupePathTests(unittest.TestCase):
    def setUp(self):
        self._home = tempfile.TemporaryDirectory()
        self.home = self._home.name

    def tearDown(self):
        self._home.cleanup()

    def _dedupe(self, shell: str, path: str) -> str:
        script = f'. "{PATHS_SH}"; PATH="{path}"; dedupe_path; printf %s "$PATH"'
        return _run([shell, "-c", script], self.home)

    def test_keeps_first_occurrence_under_sh(self):
        self.assertEqual(self._dedupe("sh", "/a:/b:/a:/c:/b"), "/a:/b:/c")

    @unittest.skipUnless(shutil.which("bash"), "bash not installed")
    def test_keeps_first_occurrence_under_bash(self):
        self.assertEqual(self._dedupe("bash", "/a:/b:/a:/c:/b"), "/a:/b:/c")

    def test_unique_path_is_unchanged(self):
        self.assertEqual(self._dedupe("sh", "/x:/y:/z"), "/x:/y:/z")

    def test_literal_globs_and_empty_entries(self):
        for shell in ("sh", "bash"):
            if shutil.which(shell):
                with self.subTest(shell=shell):
                    self.assertEqual(self._dedupe(shell, ":bin/*:/a b::bin/*:"), ":bin/*:/a b")
                    self.assertEqual(self._dedupe(shell, "/a:/a:"), "/a:")

    def test_restores_ifs(self):
        script = (
            f'. "{PATHS_SH}"; PATH="/a:/a"; before="$IFS"; dedupe_path; '
            '[ "$IFS" = "$before" ] && printf same'
        )
        self.assertEqual(_run(["sh", "-c", script], self.home), "same")


@unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
class ZshenvUniquePathTests(unittest.TestCase):
    def test_later_assignments_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as home:
            out = _run(
                ["zsh", "-c", "PATH=/x:/y:/x:/y; print -r -- $PATH"],
                home,
                {"ZDOTDIR": str(REPO_ROOT), "S_DOTFILE_ROOT": str(REPO_ROOT)},
            )
        self.assertEqual(out.strip(), "/x:/y")
