import importlib
import json
import logging
import os
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

tomllib: Any
try:
    tomllib = importlib.import_module("tomllib")
except ModuleNotFoundError:
    tomllib = None

TOMLLIB_AVAILABLE = tomllib is not None

from _pydotlib import bootstrap
from _pydotlib.bootstrap import (
    _CTS,
    CLAUDE_TMUX_STATE_HOOKS,
    CLAUDE_TMUX_STATE_MARKER,
    CODEX_STATUS_LINE,
    DENYLIST_TEMPLATE,
    _ConfigMergeError,
    _ConfigWriteError,
    LEGACY_MARKER_PREFIX,
    STUB_HEADER,
    StubResult,
    _detect_real_editor,
    _gitconfig_include_paths,
    _gitconfig_includes,
    _hermetic_git_env,
    _include_path_for,
    _legacy_marker,
    _merge_claude_tmux_hooks,
    _merge_codex_config,
    _write_config_text,
    _render_gitconfig_stub,
    _validate_stub,
    configure_claude_code,
    configure_codex,
    configure_leak_guard,
    configure_vcs_author,
    configure_weather_location,
    create_backup_filename,
    create_dirs,
    download_file,
    download_files,
    find_dotfiles_root,
    git_clone,
    git_clone_repos,
    initialize_vim_plugin_manager,
    install_gitconfig_stub,
    install_shell_stub,
    is_dotfiles_root,
    resolve_codex_config_path,
    safe_symlink,
)


class TestIsDotfilesRoot(unittest.TestCase):
    def test_returns_true_when_marker_file_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            marker = tmp_path / ".__dotfiles_root__"
            marker.touch()

            self.assertTrue(is_dotfiles_root(tmp_path))

    def test_returns_false_when_marker_file_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            self.assertFalse(is_dotfiles_root(tmp_path))


class TestFindDotfilesRoot(unittest.TestCase):
    def test_returns_path_when_marker_in_start_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / ".__dotfiles_root__").touch()
            self.assertEqual(find_dotfiles_root(root), root.resolve())

    def test_walks_up_to_find_marker(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / ".__dotfiles_root__").touch()
            deep = root / "a" / "b" / "c"
            deep.mkdir(parents=True)
            self.assertEqual(find_dotfiles_root(deep), root.resolve())

    def test_returns_none_when_no_marker_in_ancestry(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertIsNone(find_dotfiles_root(Path(tmpdir)))

    def test_stops_at_filesystem_root_without_infinite_loop(self):
        # Sanity: a deeply nested path with no marker anywhere terminates.
        with tempfile.TemporaryDirectory() as tmpdir:
            deep = Path(tmpdir) / "x" / "y" / "z"
            deep.mkdir(parents=True)
            self.assertIsNone(find_dotfiles_root(deep))


class TestConfigureVcsAuthor(unittest.TestCase):
    @patch(
        "_pydotlib.bootstrap.input_field",
        side_effect=lambda *_, **kw: kw.get("default"),
    )
    def test_adds_missing_email_when_arg_provided(self, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / ".my_gitconfig"
            path.write_text("[user]\n\tname = Alice\n")

            configure_vcs_author(path, email="alice@example.com")

            content = path.read_text()
            self.assertIn("name = Alice", content)
            self.assertIn("email = alice@example.com", content)

    def test_creates_file_with_provided_args(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / ".my_gitconfig"

            configure_vcs_author(path, name="Bob", email="bob@example.com")

            content = path.read_text()
            self.assertIn("name = Bob", content)
            self.assertIn("email = bob@example.com", content)

    def test_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "target"
            target.write_text("[user]\n\tname = Keep\n")
            link = Path(tmpdir) / ".gitconfig"
            link.symlink_to(target)

            with self.assertLogs(level="WARNING") as logs:
                configure_vcs_author(link, name="A", email="a@x")

            self.assertTrue(link.is_symlink())
            self.assertEqual(link.readlink(), target)
            self.assertEqual(target.read_text(), "[user]\n\tname = Keep\n")
            self.assertIn(str(link), "\n".join(logs.output))

    def test_refuses_broken_symlink_creates_nothing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "missing"
            link = Path(tmpdir) / ".gitconfig"
            link.symlink_to(target)

            with self.assertLogs(level="WARNING"):
                configure_vcs_author(link, name="A", email="a@x")

            self.assertFalse(target.exists())
            self.assertTrue(link.is_symlink())

    def test_dry_run_symlink_logs_info_not_warning(self):
        # On the upgrade path a dry run leaves ~/.gitconfig a symlink, though the
        # real run would have replaced it with the stub before this step.
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "target"
            target.write_text("[user]\n\tname = Keep\n")
            link = Path(tmpdir) / ".gitconfig"
            link.symlink_to(target)

            with self.assertLogs(level="INFO") as logs:
                configure_vcs_author(link, name="A", email="a@x", dry_run=True)

            self.assertFalse(any(line.startswith("WARNING") for line in logs.output))
            self.assertIn("would write git author config", "\n".join(logs.output))
            self.assertTrue(link.is_symlink())
            self.assertEqual(target.read_text(), "[user]\n\tname = Keep\n")

    def test_dry_run_does_not_create_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / ".my_gitconfig"

            configure_vcs_author(path, name="Bob", email="bob@example.com", dry_run=True)

            self.assertFalse(path.exists())

    def test_dry_run_does_not_modify_existing_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / ".my_gitconfig"
            original = "[user]\n\tname = Alice\n"
            path.write_text(original)

            configure_vcs_author(path, email="alice@example.com", dry_run=True)

            self.assertEqual(path.read_text(), original)


class TestCreateBackupFilename(unittest.TestCase):
    def test_creates_original_suffix(self):
        target = Path("/home/user/.bashrc")
        backup = create_backup_filename(target)

        self.assertEqual(backup, Path("/home/user/.bashrc.ORIGINAL"))

    def test_adds_timestamp_if_original_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            target = tmp_path / ".bashrc"
            original = tmp_path / ".bashrc.ORIGINAL"
            original.touch()

            backup = create_backup_filename(target)

            self.assertTrue(str(backup).startswith(str(tmp_path / ".bashrc_")))
            self.assertTrue(str(backup).endswith(".ORIGINAL"))
            self.assertNotEqual(backup, original)

            filename = backup.name
            self.assertRegex(filename, r"\.bashrc_\d+\.ORIGINAL")


class TestCreateDirs(unittest.TestCase):
    def test_creates_missing_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "nested" / "dir"
            create_dirs(dry_run=False, dirs=[target])
            self.assertTrue(target.is_dir())

    def test_noop_when_directory_already_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir)
            mtime_before = target.stat().st_mtime
            create_dirs(dry_run=False, dirs=[target])
            self.assertEqual(target.stat().st_mtime, mtime_before)

    def test_logs_error_when_path_is_a_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "afile"
            target.touch()
            with self.assertLogs(level="ERROR") as logs:
                create_dirs(dry_run=False, dirs=[target])
            self.assertTrue(any("expected" in m for m in logs.output))
            self.assertTrue(target.is_file())

    def test_dry_run_does_not_create(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "nested" / "dir"
            create_dirs(dry_run=True, dirs=[target])
            self.assertFalse(target.exists())


class TestSafeSymlink(unittest.TestCase):
    def test_replaces_broken_symlink(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            source = tmp_path / "source"
            source.touch()
            target = tmp_path / "target"

            target.symlink_to(tmp_path / "nonexistent")
            self.assertTrue(target.is_symlink())
            self.assertFalse(target.exists())

            safe_symlink(source, target, dry_run=False)

            self.assertTrue(target.is_symlink())
            self.assertEqual(target.resolve(), source.resolve())

    def test_creates_new_symlink(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            source = tmp / "source"
            source.touch()
            target = tmp / "target"

            safe_symlink(source, target, dry_run=False)

            self.assertTrue(target.is_symlink())
            self.assertEqual(target.resolve(), source.resolve())

    def test_noop_when_target_already_symlinked_to_source(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            source = tmp / "source"
            source.touch()
            target = tmp / "target"
            target.symlink_to(source)
            mtime_before = target.lstat().st_mtime

            safe_symlink(source, target, dry_run=False)

            self.assertTrue(target.is_symlink())
            self.assertEqual(target.lstat().st_mtime, mtime_before)

    @patch("_pydotlib.bootstrap.confirm", return_value=True)
    def test_backs_up_existing_file_when_confirmed(self, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            source = tmp / "source"
            source.write_text("new")
            target = tmp / "target"
            target.write_text("old")

            safe_symlink(source, target, dry_run=False)

            self.assertTrue(target.is_symlink())
            self.assertEqual(target.resolve(), source.resolve())
            backup = tmp / "target.ORIGINAL"
            self.assertTrue(backup.exists())
            self.assertEqual(backup.read_text(), "old")

    @patch("_pydotlib.bootstrap.confirm", return_value=False)
    def test_skips_when_backup_declined(self, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            source = tmp / "source"
            source.write_text("new")
            target = tmp / "target"
            target.write_text("old")

            safe_symlink(source, target, dry_run=False)

            # Target untouched, no symlink, no backup.
            self.assertFalse(target.is_symlink())
            self.assertEqual(target.read_text(), "old")
            self.assertFalse((tmp / "target.ORIGINAL").exists())

    def test_raises_when_source_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            with self.assertRaises(FileNotFoundError):
                safe_symlink(tmp / "nope", tmp / "target", dry_run=False)

    def test_dry_run_does_not_modify_filesystem(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            source = tmp / "source"
            source.touch()
            target = tmp / "subdir" / "target"

            safe_symlink(source, target, dry_run=True)

            # Neither the target nor its parent dir should have been created.
            self.assertFalse(target.exists())
            self.assertFalse(target.parent.exists())

    @patch("_pydotlib.bootstrap.confirm", return_value=True)
    def test_backs_up_existing_directory(self, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            source = tmp / "source_dir"
            source.mkdir()
            (source / "marker").write_text("from_source")

            target = tmp / "target_dir"
            target.mkdir()
            (target / "old_file").write_text("from_target")

            safe_symlink(source, target, dry_run=False)

            self.assertTrue(target.is_symlink())
            self.assertEqual(target.resolve(), source.resolve())
            backup = tmp / "target_dir.ORIGINAL"
            self.assertTrue(backup.is_dir())
            self.assertEqual((backup / "old_file").read_text(), "from_target")

    @patch("_pydotlib.bootstrap.confirm")
    def test_auto_updates_stale_dotfiles_symlink(self, mock_confirm):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            dotfiles = tmp / "dotfiles"
            dotfiles.mkdir()
            old_source = dotfiles / "old_path"
            old_source.touch()
            new_source = dotfiles / "new_path"
            new_source.touch()
            target = tmp / "target"
            target.symlink_to(old_source)

            safe_symlink(new_source, target, dry_run=False, dotfiles_root=dotfiles)

            self.assertTrue(target.is_symlink())
            self.assertEqual(target.resolve(), new_source.resolve())
            self.assertFalse((tmp / "target.ORIGINAL").exists())
            mock_confirm.assert_not_called()

    @patch("_pydotlib.bootstrap.confirm", return_value=True)
    def test_does_not_auto_update_when_symlink_points_outside_dotfiles(self, mock_confirm):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            dotfiles = tmp / "dotfiles"
            dotfiles.mkdir()
            source = dotfiles / "source"
            source.touch()

            external = tmp / "external"
            external.touch()
            target = tmp / "target"
            target.symlink_to(external)

            safe_symlink(source, target, dry_run=False, dotfiles_root=dotfiles)

            # Falls through to backup-prompt path (confirm called, .ORIGINAL created).
            mock_confirm.assert_called_once()
            self.assertTrue(target.is_symlink())
            self.assertEqual(target.resolve(), source.resolve())
            self.assertTrue((tmp / "target.ORIGINAL").is_symlink())

    @patch("_pydotlib.bootstrap.confirm", return_value=True)
    def test_does_not_auto_update_when_dotfiles_root_not_provided(self, mock_confirm):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            dotfiles = tmp / "dotfiles"
            dotfiles.mkdir()
            old_source = dotfiles / "old_path"
            old_source.touch()
            new_source = dotfiles / "new_path"
            new_source.touch()
            target = tmp / "target"
            target.symlink_to(old_source)

            # No dotfiles_root passed — falls back to backup prompt.
            safe_symlink(new_source, target, dry_run=False)

            mock_confirm.assert_called_once()
            self.assertTrue((tmp / "target.ORIGINAL").exists())


class TestDownloadFile(unittest.TestCase):
    def test_dry_run_returns_true_without_writing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "out" / "file"
            self.assertTrue(download_file("https://example.com/x", dest, dry_run=True))
            self.assertFalse(dest.exists())
            self.assertFalse(dest.parent.exists())

    @patch("urllib.request.urlopen")
    def test_urllib_happy_path(self, mock_urlopen):
        mock_urlopen.return_value.__enter__.return_value.read.return_value = b"payload"

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "nested" / "out"
            self.assertTrue(download_file("https://example.com/x", dest, dry_run=False))
            self.assertEqual(dest.read_bytes(), b"payload")

    @patch("subprocess.run")
    @patch("urllib.request.urlopen", side_effect=urllib.error.URLError("nope"))
    def test_falls_back_to_curl_on_urllib_error(self, _, mock_run):
        def curl_run(command, **_kwargs):
            Path(command[2]).write_bytes(b"payload")
            return MagicMock(returncode=0)

        mock_run.side_effect = curl_run
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "out"
            self.assertTrue(download_file("https://example.com/x", dest, dry_run=False))
            self.assertEqual(dest.read_bytes(), b"payload")
            mock_run.assert_called_once()
            args = mock_run.call_args[0][0]
            self.assertEqual(args[0], "curl")
            self.assertIn("https://example.com/x", args)
            self.assertNotIn(str(dest), args)

    @patch("subprocess.run")
    @patch("urllib.request.urlopen", side_effect=ssl.SSLError("bad cert"))
    def test_falls_back_to_curl_on_ssl_error(self, _, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "out"
            self.assertTrue(download_file("https://example.com/x", dest, dry_run=False))
            mock_run.assert_called_once()

    @patch("subprocess.run")
    @patch("urllib.request.urlopen", side_effect=urllib.error.URLError("nope"))
    def test_returns_false_when_curl_fails(self, _, mock_run):
        def curl_run(command, **_kwargs):
            Path(command[2]).write_bytes(b"partial")
            raise subprocess.CalledProcessError(
                22, command, stderr=b"server returned 404"
            )

        mock_run.side_effect = curl_run
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "out"
            dest.write_bytes(b"original")
            self.assertFalse(download_file("https://example.com/x", dest, dry_run=False))
            self.assertEqual(dest.read_bytes(), b"original")
            self.assertEqual(list(Path(tmpdir).iterdir()), [dest])

    @patch("subprocess.run", side_effect=FileNotFoundError("curl"))
    @patch("urllib.request.urlopen", side_effect=urllib.error.URLError("nope"))
    def test_returns_false_when_curl_missing(self, _urlopen, _run):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "out"
            self.assertFalse(download_file("https://example.com/x", dest, dry_run=False))


class TestDownloadFiles(unittest.TestCase):
    @patch("_pydotlib.bootstrap._has_internet", return_value=True)
    @patch("_pydotlib.bootstrap.download_file")
    def test_skips_when_target_exists(self, mock_download, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "out"
            target.touch()
            download_files([("https://x", target)], dry_run=False)
            mock_download.assert_not_called()

    @patch("_pydotlib.bootstrap._has_internet", return_value=True)
    @patch("_pydotlib.bootstrap.download_file")
    def test_downloads_when_target_missing(self, mock_download, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "out"
            download_files([("https://x", target)], dry_run=False)
            mock_download.assert_called_once_with(url="https://x", dest=target, dry_run=False)

    @patch("_pydotlib.bootstrap._has_internet", return_value=True)
    @patch("_pydotlib.bootstrap.download_file")
    def test_redownloads_when_skip_disabled(self, mock_download, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "out"
            target.touch()
            download_files(
                [("https://x", target)], dry_run=False, skip_if_dest_exists=False
            )
            mock_download.assert_called_once()

    @patch("_pydotlib.bootstrap._has_internet", return_value=False)
    @patch("_pydotlib.bootstrap.download_file")
    def test_skips_all_when_offline(self, mock_download, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            download_files([("https://x", Path(tmpdir) / "out")], dry_run=False)
            mock_download.assert_not_called()


class TestGitClone(unittest.TestCase):
    @patch("subprocess.run")
    def test_clones_repo_to_dest(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "repo"
            result = git_clone("https://example.com/repo.git", dest, dry_run=False)

            self.assertTrue(result)
            mock_run.assert_called_once_with(
                ["git", "clone", "https://example.com/repo.git", str(dest)],
                check=True,
                capture_output=True,
            )

    @patch("subprocess.run")
    def test_clones_with_depth(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "repo"
            result = git_clone(
                "https://example.com/repo.git", dest, dry_run=False, depth=1
            )

            self.assertTrue(result)
            mock_run.assert_called_once_with(
                [
                    "git",
                    "clone",
                    "--depth",
                    "1",
                    "https://example.com/repo.git",
                    str(dest),
                ],
                check=True,
                capture_output=True,
            )

    @patch("subprocess.run")
    def test_dry_run_skips_clone(self, mock_run):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "repo"
            result = git_clone("https://example.com/repo.git", dest, dry_run=True)

            self.assertTrue(result)
            mock_run.assert_not_called()

    @patch("subprocess.run")
    def test_returns_false_on_error(self, mock_run):
        mock_run.side_effect = subprocess.CalledProcessError(
            returncode=128,
            cmd=["git", "clone"],
            stderr=b"fatal: repository not found",
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "repo"
            result = git_clone("https://example.com/repo.git", dest, dry_run=False)

            self.assertFalse(result)

    @patch("_pydotlib.bootstrap._has_internet", return_value=True)
    @patch("subprocess.run")
    def test_git_clone_repos_skips_existing_dest(self, mock_run, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "existing"
            dest.mkdir()

            git_clone_repos(
                [("https://example.com/repo.git", dest)], dry_run=False
            )

            mock_run.assert_not_called()

    @patch("_pydotlib.bootstrap._has_internet", return_value=True)
    @patch("subprocess.run")
    def test_git_clone_repos_clones_when_dest_missing(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0)

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "repo"

            git_clone_repos(
                [("https://example.com/repo.git", dest)], dry_run=False
            )

            mock_run.assert_called_once()


class TestInitializeVimPluginManager(unittest.TestCase):
    @patch("_pydotlib.bootstrap._has_internet", return_value=True)
    @patch("subprocess.check_call")
    @patch("shutil.which", return_value="/usr/bin/nvim")
    def test_runs_plug_install_for_nvim(self, _which, mock_check_call, _net):
        initialize_vim_plugin_manager(dry_run=False)
        mock_check_call.assert_called_once()
        cmd = mock_check_call.call_args[0][0]
        self.assertEqual(cmd[0], "nvim")
        self.assertIn("PlugInstall --sync", cmd)

    @patch("_pydotlib.bootstrap._has_internet", return_value=True)
    @patch("subprocess.check_call")
    @patch("shutil.which", return_value="/usr/bin/anything")
    def test_never_invokes_vim_even_when_present(self, _which, mock_check_call, _net):
        # Regression guard: vim has no plug#begin, so it must never be invoked
        # even though it's "installed". Catches reintroducing the editor loop.
        initialize_vim_plugin_manager(dry_run=False)
        invoked = [c.args[0][0] for c in mock_check_call.call_args_list]
        self.assertEqual(invoked, ["nvim"])

    @patch("_pydotlib.bootstrap._has_internet", return_value=True)
    @patch("subprocess.check_call")
    @patch("shutil.which", return_value="/usr/bin/nvim")
    def test_dry_run_does_not_invoke_editor(self, _which, mock_check_call, _net):
        initialize_vim_plugin_manager(dry_run=True)
        mock_check_call.assert_not_called()

    @patch("_pydotlib.bootstrap._has_internet", return_value=True)
    @patch("subprocess.check_call")
    @patch("shutil.which", return_value=None)
    def test_skips_when_nvim_not_installed(self, _which, mock_check_call, _net):
        initialize_vim_plugin_manager(dry_run=False)
        mock_check_call.assert_not_called()

    @patch("_pydotlib.bootstrap._has_internet", return_value=False)
    @patch("subprocess.check_call")
    @patch("shutil.which", return_value="/usr/bin/nvim")
    def test_skips_when_offline(self, _which, mock_check_call, _net):
        initialize_vim_plugin_manager(dry_run=False)
        mock_check_call.assert_not_called()


class TestWriteConfigText(unittest.TestCase):
    def test_creates_private_file_without_backup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "nested" / "settings.json"

            changed = _write_config_text(
                path,
                "new\n",
                expected_content=None,
                dry_run=False,
                description="test settings",
            )

            self.assertTrue(changed)
            self.assertEqual(path.read_text(), "new\n")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertFalse(Path(str(path) + ".ORIGINAL").exists())
            self.assertEqual(
                {entry.name for entry in path.parent.iterdir()},
                {"settings.json"},
            )

    def test_existing_file_keeps_mode_and_one_time_backup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "settings.json"
            path.write_text("original\n")
            path.chmod(0o640)

            _write_config_text(
                path,
                "first update\n",
                expected_content="original\n",
                dry_run=False,
                description="test settings",
            )
            _write_config_text(
                path,
                "second update\n",
                expected_content="first update\n",
                dry_run=False,
                description="test settings",
            )

            self.assertEqual(path.read_text(), "second update\n")
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
            self.assertEqual(
                Path(str(path) + ".ORIGINAL").read_text(),
                "original\n",
            )
            self.assertEqual(
                {entry.name for entry in path.parent.iterdir()},
                {"settings.json", "settings.json.ORIGINAL"},
            )

    def test_unchanged_file_does_not_touch_filesystem(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "settings.json"
            path.write_text("same\n")
            before = {entry.name: entry.read_bytes() for entry in path.parent.iterdir()}

            with (
                patch("_pydotlib.bootstrap.os.replace") as replace,
                patch("_pydotlib.bootstrap.shutil.copy2") as copy2,
            ):
                changed = _write_config_text(
                    path,
                    "same\n",
                    expected_content="same\n",
                    dry_run=False,
                    description="test settings",
                )

            self.assertFalse(changed)
            replace.assert_not_called()
            copy2.assert_not_called()
            after = {entry.name: entry.read_bytes() for entry in path.parent.iterdir()}
            self.assertEqual(after, before)

    def test_dry_run_leaves_missing_tree_unchanged(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            path = root / "nested" / "settings.json"

            changed = _write_config_text(
                path,
                "new\n",
                expected_content=None,
                dry_run=True,
                description="test settings",
            )

            self.assertTrue(changed)
            self.assertEqual(list(root.iterdir()), [])

    def test_replace_failure_preserves_live_file_and_cleans_temp(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "settings.json"
            path.write_text("original\n")

            before_entries = {entry.name for entry in path.parent.iterdir()}
            with (
                patch(
                    "_pydotlib.bootstrap.os.replace",
                    side_effect=OSError("replace failed"),
                ) as replace,
                self.assertRaisesRegex(OSError, "replace failed"),
            ):
                _write_config_text(
                    path,
                    "updated\n",
                    expected_content="original\n",
                    dry_run=False,
                    description="test settings",
                )

            self.assertEqual(path.read_text(), "original\n")
            self.assertEqual(
                Path(str(path) + ".ORIGINAL").read_text(),
                "original\n",
            )
            temp_path = Path(replace.call_args.args[0])
            self.assertFalse(temp_path.exists())
            self.assertEqual(
                {entry.name for entry in path.parent.iterdir()} - before_entries,
                {"settings.json.ORIGINAL"},
            )

    def test_cleanup_failure_does_not_mask_replace_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "settings.json"
            path.write_text("original\n")

            with (
                patch(
                    "_pydotlib.bootstrap.os.replace",
                    side_effect=OSError("primary replace failure"),
                ),
                patch.object(
                    Path,
                    "unlink",
                    side_effect=OSError("secondary cleanup failure"),
                ),
                self.assertLogs(level="WARNING") as logs,
                self.assertRaisesRegex(OSError, "primary replace failure"),
            ):
                _write_config_text(
                    path,
                    "updated\n",
                    expected_content="original\n",
                    dry_run=False,
                    description="test settings",
                )

            self.assertTrue(any("secondary cleanup failure" in line for line in logs.output))
            self.assertEqual(path.read_text(), "original\n")

    def test_stale_expected_content_is_not_overwritten_or_backed_up(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "settings.json"
            path.write_text("concurrent update\n")
            before = {entry.name: entry.read_bytes() for entry in path.parent.iterdir()}

            with (
                patch("_pydotlib.bootstrap.os.replace") as replace,
                self.assertRaisesRegex(_ConfigWriteError, "changed"),
            ):
                _write_config_text(
                    path,
                    "generated update\n",
                    expected_content="stale original\n",
                    dry_run=False,
                    description="test settings",
                )

            replace.assert_not_called()
            after = {entry.name: entry.read_bytes() for entry in path.parent.iterdir()}
            self.assertEqual(after, before)

    def test_change_during_temp_write_is_not_overwritten_or_backed_up(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "settings.json"
            path.write_text("original\n")
            before = {entry.name: entry.read_bytes() for entry in path.parent.iterdir()}

            with (
                patch.object(
                    Path,
                    "read_text",
                    side_effect=["original\n", "concurrent update\n"],
                ) as read_text,
                patch("_pydotlib.bootstrap.os.replace") as replace,
                self.assertRaisesRegex(_ConfigWriteError, "being written"),
            ):
                _write_config_text(
                    path,
                    "generated update\n",
                    expected_content="original\n",
                    dry_run=False,
                    description="test settings",
                )

            self.assertEqual(read_text.call_count, 2)
            replace.assert_not_called()
            after = {entry.name: entry.read_bytes() for entry in path.parent.iterdir()}
            self.assertEqual(after, before)

    def test_symlink_is_preserved_and_target_is_not_changed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            target = root / "owned-elsewhere.toml"
            target.write_text("original\n")
            path = root / "config.toml"
            path.symlink_to(target)

            with self.assertRaisesRegex(_ConfigWriteError, "symlink"):
                _write_config_text(
                    path,
                    "updated\n",
                    expected_content="original\n",
                    dry_run=False,
                    description="test settings",
                )

            self.assertTrue(path.is_symlink())
            self.assertEqual(target.read_text(), "original\n")
            self.assertFalse(Path(str(path) + ".ORIGINAL").exists())


@unittest.skipUnless(TOMLLIB_AVAILABLE, "tomllib requires Python 3.11")
class TestMergeCodexConfig(unittest.TestCase):
    def test_empty_config_adds_valid_tui_table(self):
        updated, changed = _merge_codex_config("")

        self.assertTrue(changed)
        self.assertEqual(
            tomllib.loads(updated),
            {"tui": {"status_line": list(CODEX_STATUS_LINE)}},
        )

    def test_inserts_into_existing_tui_without_reformatting(self):
        source = (
            "# Keep this Unicode comment: café\n"
            'model = "example"\n'
            "\n"
            "[tui]\n"
            'alternate_screen = "auto"\n'
            "\n"
            "[projects.\"/tmp/example\"]\n"
            'trust_level = "trusted"\n'
        )

        updated, changed = _merge_codex_config(source)

        inserted = f"status_line = {json.dumps(list(CODEX_STATUS_LINE))}\n"
        self.assertTrue(changed)
        self.assertEqual(updated.replace(inserted, "", 1), source)
        parsed = tomllib.loads(updated)
        self.assertEqual(parsed["tui"]["status_line"], list(CODEX_STATUS_LINE))
        self.assertEqual(parsed["model"], "example")
        self.assertEqual(
            parsed["projects"]["/tmp/example"]["trust_level"],
            "trusted",
        )

    def test_new_tui_table_is_not_nested_under_last_project(self):
        source = (
            "[projects.\"/tmp/example\"]\n"
            'trust_level = "trusted"\n'
        )
        inserted = (
            f"\n[tui]\nstatus_line = {json.dumps(list(CODEX_STATUS_LINE))}\n"
        )

        updated, changed = _merge_codex_config(source)

        self.assertTrue(changed)
        self.assertEqual(updated.replace(inserted, "", 1), source)
        self.assertEqual(
            tomllib.loads(updated),
            {
                "projects": {"/tmp/example": {"trust_level": "trusted"}},
                "tui": {"status_line": list(CODEX_STATUS_LINE)},
            },
        )

    def test_extends_root_dotted_tui_key_without_reformatting(self):
        source = (
            'tui.alternate_screen = "auto"\n'
            'model = "example"\n'
        )
        inserted = f"tui.status_line = {json.dumps(list(CODEX_STATUS_LINE))}\n"

        updated, changed = _merge_codex_config(source)

        self.assertTrue(changed)
        self.assertEqual(updated.removeprefix(inserted), source)
        self.assertEqual(
            tomllib.loads(updated),
            {
                "tui": {
                    "status_line": list(CODEX_STATUS_LINE),
                    "alternate_screen": "auto",
                },
                "model": "example",
            },
        )

    def test_extends_implicit_tui_parent_despite_fake_header_in_string(self):
        source = (
            'message = """\n'
            "[tui]\n"
            'not_a_real_table = true\n"""\n'
            "[tui.keymap]\n"
            'binding = "ctrl-a"\n'
        )
        inserted = f"tui.status_line = {json.dumps(list(CODEX_STATUS_LINE))}\n"

        updated, changed = _merge_codex_config(source)

        self.assertTrue(changed)
        self.assertEqual(updated.removeprefix(inserted), source)
        parsed = tomllib.loads(updated)
        self.assertEqual(parsed["message"], "[tui]\nnot_a_real_table = true\n")
        self.assertEqual(parsed["tui"]["keymap"], {"binding": "ctrl-a"})
        self.assertEqual(parsed["tui"]["status_line"], list(CODEX_STATUS_LINE))

    def test_uses_real_tui_header_after_fake_header_in_string(self):
        source = (
            'message = """\n'
            "[tui]\n"
            'not_a_real_table = true\n"""\n'
            "[tui]\n"
            'alternate_screen = "auto"\n'
        )
        inserted = f"status_line = {json.dumps(list(CODEX_STATUS_LINE))}\n"

        updated, changed = _merge_codex_config(source)

        self.assertTrue(changed)
        self.assertEqual(updated.replace(inserted, "", 1), source)
        parsed = tomllib.loads(updated)
        self.assertEqual(parsed["message"], "[tui]\nnot_a_real_table = true\n")
        self.assertEqual(parsed["tui"]["alternate_screen"], "auto")
        self.assertEqual(parsed["tui"]["status_line"], list(CODEX_STATUS_LINE))

    def test_preserves_crlf_line_endings(self):
        source = "[tui]\r\nalternate_screen = \"auto\"\r\n"

        updated, changed = _merge_codex_config(source)

        self.assertTrue(changed)
        self.assertNotIn("\n", updated.replace("\r\n", ""))
        self.assertEqual(
            tomllib.loads(updated)["tui"]["status_line"],
            list(CODEX_STATUS_LINE),
        )

    def test_existing_table_status_line_is_exact_noop(self):
        source = '[tui]\nstatus_line = ["model"]\n'

        updated, changed = _merge_codex_config(source)

        self.assertFalse(changed)
        self.assertEqual(updated, source)

    def test_existing_dotted_status_line_is_exact_noop(self):
        source = (
            'tui.status_line = ["model"]\n'
            "\n"
            "[projects.\"/tmp/example\"]\n"
            'trust_level = "trusted"\n'
        )

        updated, changed = _merge_codex_config(source)

        self.assertFalse(changed)
        self.assertEqual(updated, source)

    def test_second_merge_is_byte_identical_noop(self):
        first, changed = _merge_codex_config('model = "example"\n')
        second, changed_again = _merge_codex_config(first)

        self.assertTrue(changed)
        self.assertFalse(changed_again)
        self.assertEqual(second, first)

    def test_rejects_scalar_tui(self):
        with self.assertRaisesRegex(_ConfigMergeError, "not a table"):
            _merge_codex_config('tui = "custom"\n')

    def test_rejects_unsupported_inline_tui(self):
        with self.assertRaisesRegex(_ConfigMergeError, "unsupported TOML form"):
            _merge_codex_config('tui = { alternate_screen = "auto" }\n')

    def test_rejects_malformed_toml(self):
        with self.assertRaisesRegex(_ConfigMergeError, "invalid TOML"):
            _merge_codex_config("[tui\n")


class TestResolveCodexConfigPath(unittest.TestCase):
    def test_defaults_to_dot_codex_under_home(self):
        self.assertEqual(
            resolve_codex_config_path(Path("/home/example"), None),
            Path("/home/example/.codex/config.toml"),
        )

    def test_honors_custom_codex_home(self):
        self.assertEqual(
            resolve_codex_config_path(
                Path("/home/example"),
                "/tmp/custom-codex-home",
            ),
            Path("/tmp/custom-codex-home/config.toml"),
        )

    def test_empty_codex_home_uses_default(self):
        self.assertEqual(
            resolve_codex_config_path(Path("/home/example"), ""),
            Path("/home/example/.codex/config.toml"),
        )


class TestConfigureCodexWithoutTomllib(unittest.TestCase):
    def test_missing_tomllib_leaves_existing_config_untouched(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            original = 'model = "example"\n'
            config_path.write_text(original)

            with (
                patch.dict(sys.modules, {"tomllib": None}),
                self.assertLogs(level="WARNING") as logs,
            ):
                configure_codex(config_path, dry_run=False)

            self.assertTrue(any("Python 3.11" in line for line in logs.output))
            self.assertEqual(config_path.read_text(), original)
            self.assertFalse(Path(str(config_path) + ".ORIGINAL").exists())


@unittest.skipUnless(TOMLLIB_AVAILABLE, "tomllib requires Python 3.11")
class TestConfigureCodex(unittest.TestCase):
    def test_creates_config_from_scratch(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / ".codex" / "config.toml"

            configure_codex(config_path, dry_run=False)

            config = tomllib.loads(config_path.read_text())
            self.assertEqual(config["tui"]["status_line"], list(CODEX_STATUS_LINE))
            self.assertFalse(Path(str(config_path) + ".ORIGINAL").exists())

    def test_existing_config_is_backed_up_and_preserved(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            original = '# user comment\nmodel = "example"\n'
            config_path.write_text(original)

            configure_codex(config_path, dry_run=False)

            self.assertEqual(Path(str(config_path) + ".ORIGINAL").read_text(), original)
            config = tomllib.loads(config_path.read_text())
            self.assertEqual(config["model"], "example")
            self.assertEqual(config["tui"]["status_line"], list(CODEX_STATUS_LINE))

    def test_custom_status_line_is_not_rewritten_or_backed_up(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            original = '[tui]\nstatus_line = ["model"]\n'
            config_path.write_text(original)

            with patch("_pydotlib.bootstrap._write_config_text") as write:
                configure_codex(config_path, dry_run=False)

            write.assert_not_called()
            self.assertEqual(config_path.read_text(), original)
            self.assertFalse(Path(str(config_path) + ".ORIGINAL").exists())

    def test_malformed_config_is_untouched_without_artifacts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            original = "[tui\n"
            config_path.write_text(original)
            before_entries = {entry.name for entry in config_path.parent.iterdir()}

            configure_codex(config_path, dry_run=False)

            self.assertEqual(config_path.read_text(), original)
            self.assertEqual(
                {entry.name for entry in config_path.parent.iterdir()},
                before_entries,
            )

    def test_invalid_utf8_config_is_untouched_without_artifacts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            original = b"model = \xff\n"
            config_path.write_bytes(original)
            before_entries = {entry.name for entry in config_path.parent.iterdir()}

            with self.assertLogs(level="WARNING") as logs:
                configure_codex(config_path, dry_run=False)

            self.assertTrue(any("Could not read" in line for line in logs.output))
            self.assertEqual(config_path.read_bytes(), original)
            self.assertEqual(
                {entry.name for entry in config_path.parent.iterdir()},
                before_entries,
            )

    def test_dry_run_leaves_existing_tree_unchanged(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            original = 'model = "example"\n'
            config_path.write_text(original)
            before = {entry.name: entry.read_bytes() for entry in config_path.parent.iterdir()}

            configure_codex(config_path, dry_run=True)

            after = {entry.name: entry.read_bytes() for entry in config_path.parent.iterdir()}
            self.assertEqual(after, before)

    def test_second_run_does_not_reach_writer(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            configure_codex(config_path, dry_run=False)

            with patch("_pydotlib.bootstrap._write_config_text") as write:
                configure_codex(config_path, dry_run=False)

            write.assert_not_called()

    def test_symlinked_config_and_target_are_untouched(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            target = root / "managed-elsewhere.toml"
            original = 'model = "example"\n'
            target.write_text(original)
            config_path = root / "config.toml"
            config_path.symlink_to(target)

            with self.assertLogs(level="WARNING") as logs:
                configure_codex(config_path, dry_run=False)

            self.assertTrue(any("symlink" in line for line in logs.output))
            self.assertTrue(config_path.is_symlink())
            self.assertEqual(target.read_text(), original)
            self.assertFalse(Path(str(config_path) + ".ORIGINAL").exists())


class TestConfigureClaudeCode(unittest.TestCase):
    @patch("_pydotlib.bootstrap._detect_real_editor", return_value="test-editor")
    def test_creates_settings_from_scratch(self, _detect_editor):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / ".claude" / "settings.json"
            configure_claude_code(settings_path, dry_run=False)

            settings = json.loads(settings_path.read_text())
            self.assertEqual(settings["env"]["EDITOR"], "claude-editor")
            self.assertEqual(settings["env"]["REAL_EDITOR"], "test-editor")
            self.assertEqual(settings["statusLine"], {"type": "command", "command": "claude-status"})

    def test_preserves_existing_keys(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            settings_path.write_text(
                json.dumps({"hooks": {"Stop": [{"hooks": [{"command": "mine.sh"}]}]}})
            )

            configure_claude_code(settings_path, dry_run=False)

            settings = json.loads(settings_path.read_text())
            # The pre-existing Stop hook survives alongside our merged-in one.
            stop_cmds = [
                h["command"]
                for g in settings["hooks"]["Stop"]
                for h in g["hooks"]
            ]
            self.assertIn("mine.sh", stop_cmds)
            self.assertEqual(settings["env"]["EDITOR"], "claude-editor")

    def test_preserves_existing_env_keys(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            settings_path.write_text(json.dumps({"env": {"FOO": "bar"}}))

            configure_claude_code(settings_path, dry_run=False)

            settings = json.loads(settings_path.read_text())
            self.assertEqual(settings["env"]["FOO"], "bar")
            self.assertEqual(settings["env"]["EDITOR"], "claude-editor")

    def test_second_run_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            # First run fully configures (editor, statusLine, hooks)...
            configure_claude_code(settings_path, dry_run=False)
            first = settings_path.read_text()

            # ...a second run must not even reach the filesystem writer.
            with patch("_pydotlib.bootstrap._write_config_text") as write:
                configure_claude_code(settings_path, dry_run=False)

            write.assert_not_called()
            self.assertEqual(settings_path.read_text(), first)

    def test_sets_statusline_when_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            real_editor = _detect_real_editor()
            existing = {"env": {"EDITOR": "claude-editor", "REAL_EDITOR": real_editor}}
            settings_path.write_text(json.dumps(existing))

            configure_claude_code(settings_path, dry_run=False)

            settings = json.loads(settings_path.read_text())
            self.assertEqual(settings["statusLine"], {"type": "command", "command": "claude-status"})

    def test_does_not_overwrite_existing_statusline(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            existing = {"statusLine": {"type": "command", "command": "my_custom_status"}}
            settings_path.write_text(json.dumps(existing))

            configure_claude_code(settings_path, dry_run=False)

            settings = json.loads(settings_path.read_text())
            self.assertEqual(settings["statusLine"]["command"], "my_custom_status")

    def test_skips_malformed_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            settings_path.write_text("{invalid json")

            configure_claude_code(settings_path, dry_run=False)

            self.assertEqual(settings_path.read_text(), "{invalid json")

    def test_skips_invalid_utf8(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            original = b'{"value": "\xff"}'
            settings_path.write_bytes(original)
            before_entries = {entry.name for entry in settings_path.parent.iterdir()}

            with self.assertLogs(level="WARNING") as logs:
                configure_claude_code(settings_path, dry_run=False)

            self.assertTrue(any("Could not read or parse" in line for line in logs.output))
            self.assertEqual(settings_path.read_bytes(), original)
            self.assertEqual(
                {entry.name for entry in settings_path.parent.iterdir()},
                before_entries,
            )

    def test_skips_non_object_top_level(self):
        # Valid JSON whose top level isn't an object must be left untouched, not crash.
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            settings_path.write_text("[1, 2, 3]")

            configure_claude_code(settings_path, dry_run=False)

            self.assertEqual(settings_path.read_text(), "[1, 2, 3]")

    def test_null_hooks_does_not_crash(self):
        # "hooks": null is valid JSON but the wrong shape; merge is skipped, other
        # config still applies, and the run does not raise.
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            settings_path.write_text(json.dumps({"hooks": None}))

            configure_claude_code(settings_path, dry_run=False)

            settings = json.loads(settings_path.read_text())
            # statusLine/env still get configured; the malformed hooks is left as-is.
            self.assertEqual(settings["statusLine"], {"type": "command", "command": "claude-status"})
            self.assertIsNone(settings["hooks"])

    def test_does_not_merge_tmux_hooks(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            settings_path.write_text(json.dumps({"hooks": {"Stop": "bogus"}}))

            configure_claude_code(settings_path, dry_run=False)

            settings = json.loads(settings_path.read_text())
            self.assertEqual(settings["hooks"], {"Stop": "bogus"})

    def test_backs_up_existing_settings_once(self):
        # First modification of an existing file captures the pre-dotfiles
        # original as <name>.ORIGINAL; later modifications never overwrite it.
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            original = json.dumps({"env": {"FOO": "bar"}})
            settings_path.write_text(original)
            backup = Path(str(settings_path) + ".ORIGINAL")

            configure_claude_code(settings_path, dry_run=False)
            self.assertTrue(backup.exists())
            self.assertEqual(backup.read_text(), original)

            # Clobber the live file and re-run: the one-time backup is preserved.
            settings_path.write_text(json.dumps({"env": {"FOO": "changed"}}))
            configure_claude_code(settings_path, dry_run=False)
            self.assertEqual(backup.read_text(), original)

    def test_no_backup_for_new_settings_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / ".claude" / "settings.json"
            configure_claude_code(settings_path, dry_run=False)

            self.assertTrue(settings_path.exists())
            self.assertFalse(Path(str(settings_path) + ".ORIGINAL").exists())

    def test_dry_run_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / ".claude" / "settings.json"
            configure_claude_code(settings_path, dry_run=True)

            self.assertFalse(settings_path.exists())

    def test_dry_run_does_not_write_existing_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / "settings.json"
            real_editor = _detect_real_editor()
            existing = {"env": {"EDITOR": "claude-editor", "REAL_EDITOR": real_editor}}
            settings_path.write_text(json.dumps(existing))
            before = {entry.name: entry.read_bytes() for entry in settings_path.parent.iterdir()}

            configure_claude_code(settings_path, dry_run=True)

            after = {entry.name: entry.read_bytes() for entry in settings_path.parent.iterdir()}
            self.assertEqual(after, before)

    @patch("shutil.which", return_value=None)
    @patch.dict(os.environ, {"EDITOR": "nano"})
    def test_writes_real_editor_from_env_when_no_vim(self, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = Path(tmpdir) / ".claude" / "settings.json"
            configure_claude_code(settings_path, dry_run=False)

            settings = json.loads(settings_path.read_text())
            self.assertEqual(settings["env"]["REAL_EDITOR"], "nano")


class TestMergeClaudeTmuxHooks(unittest.TestCase):
    def test_merges_all_specs_into_empty(self):
        settings: dict = {}
        changed = _merge_claude_tmux_hooks(settings)
        self.assertTrue(changed)
        commands = [
            h["command"]
            for groups in settings["hooks"].values()
            for g in groups
            for h in g["hooks"]
        ]
        self.assertEqual(len(commands), len(CLAUDE_TMUX_STATE_HOOKS))
        for spec in CLAUDE_TMUX_STATE_HOOKS:
            self.assertIn(spec.command, commands)

    def test_second_merge_is_noop(self):
        settings: dict = {}
        _merge_claude_tmux_hooks(settings)
        self.assertFalse(_merge_claude_tmux_hooks(settings))

    def test_preserves_unrelated_hooks(self):
        settings = {
            "hooks": {
                "Stop": [{"hooks": [{"type": "command", "command": "other.sh"}]}],
                "PostToolUse": [
                    {
                        "matcher": "Edit",
                        "hooks": [{"type": "command", "command": "fmt.sh"}],
                    }
                ],
            }
        }
        _merge_claude_tmux_hooks(settings)
        stop_cmds = [h["command"] for g in settings["hooks"]["Stop"] for h in g["hooks"]]
        self.assertIn("other.sh", stop_cmds)
        post_cmds = [
            h["command"] for g in settings["hooks"]["PostToolUse"] for h in g["hooks"]
        ]
        self.assertIn("fmt.sh", post_cmds)

    def test_notification_gets_only_permission_matcher_group(self):
        # idle_prompt no longer maps to a state; permission_prompt is the lone
        # Notification matcher left.
        settings: dict = {}
        _merge_claude_tmux_hooks(settings)
        matchers = {g.get("matcher") for g in settings["hooks"]["Notification"]}
        self.assertEqual(matchers, {"permission_prompt"})

    def test_ask_user_question_drives_needs_input(self):
        # needs-input is driven by the AskUserQuestion tool, not idle_prompt:
        # PreToolUse sets it and PostToolUse clears it back to busy.
        settings: dict = {}
        _merge_claude_tmux_hooks(settings)

        def cmds(event, matcher):
            return [
                h["command"]
                for g in settings["hooks"][event]
                if (g.get("matcher") or "") == matcher
                for h in g["hooks"]
            ]

        self.assertTrue(
            any(c.endswith("needs-input") for c in cmds("PreToolUse", "AskUserQuestion"))
        )
        self.assertTrue(
            any(c.endswith("busy") for c in cmds("PostToolUse", "AskUserQuestion"))
        )
        notif_matchers = {g.get("matcher") for g in settings["hooks"]["Notification"]}
        self.assertNotIn("idle_prompt", notif_matchers)

    def test_matcherless_events_omit_matcher_key(self):
        settings: dict = {}
        _merge_claude_tmux_hooks(settings)
        for group in settings["hooks"]["Stop"]:
            self.assertNotIn("matcher", group)

    def test_updates_changed_command_in_place(self):
        settings = {
            "hooks": {
                "Stop": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": f"old/{CLAUDE_TMUX_STATE_MARKER} idle",
                            }
                        ]
                    }
                ]
            }
        }
        changed = _merge_claude_tmux_hooks(settings)
        self.assertTrue(changed)
        marker_cmds = [
            h["command"]
            for g in settings["hooks"]["Stop"]
            for h in g["hooks"]
            if CLAUDE_TMUX_STATE_MARKER in h["command"]
        ]
        self.assertEqual(len(marker_cmds), 1)
        self.assertTrue(marker_cmds[0].startswith("~/.dotfiles/bin/"))

    def test_prunes_orphaned_marker_hook(self):
        # An existing install with a now-removed mapping (the old
        # idle_prompt -> needs-input) must have that marker hook pruned on
        # re-merge, leaving no stale producer behind, then settle to a no-op.
        settings = {
            "hooks": {
                "Notification": [
                    {
                        "matcher": "idle_prompt",
                        "hooks": [
                            {
                                "type": "command",
                                "command": f"old/{CLAUDE_TMUX_STATE_MARKER} needs-input",
                            }
                        ],
                    }
                ]
            }
        }
        changed = _merge_claude_tmux_hooks(settings)
        self.assertTrue(changed)
        notif_matchers = {g.get("matcher") for g in settings["hooks"]["Notification"]}
        self.assertNotIn("idle_prompt", notif_matchers)
        self.assertFalse(_merge_claude_tmux_hooks(settings))

    def test_prune_keeps_foreign_hook_in_orphaned_group(self):
        # Only the marker hook is pruned from an orphaned (event, matcher); a
        # foreign hook sharing that group is preserved.
        settings = {
            "hooks": {
                "Notification": [
                    {
                        "matcher": "idle_prompt",
                        "hooks": [
                            {"type": "command", "command": "foreign.sh"},
                            {
                                "type": "command",
                                "command": f"old/{CLAUDE_TMUX_STATE_MARKER} needs-input",
                            },
                        ],
                    }
                ]
            }
        }
        _merge_claude_tmux_hooks(settings)
        idle_groups = [
            g
            for g in settings["hooks"]["Notification"]
            if g.get("matcher") == "idle_prompt"
        ]
        self.assertEqual(len(idle_groups), 1)
        self.assertEqual(
            [h["command"] for h in idle_groups[0]["hooks"]], ["foreign.sh"]
        )

    def test_full_upgrade_from_old_install_reconciles(self):
        # Headline path: a complete pre-change install (idle_prompt -> needs-input,
        # no AskUserQuestion groups) re-merges to BOTH add the AskUserQuestion
        # groups and prune idle_prompt in one pass, then settles to a no-op.
        def cmd(state):
            return {"hooks": [{"type": "command", "command": f"{_CTS} {state}"}]}

        def cmd_m(matcher, state):
            group = cmd(state)
            group["matcher"] = matcher
            return group

        settings = {
            "hooks": {
                "SessionStart": [cmd_m("startup", "present")],
                "UserPromptSubmit": [cmd("busy")],
                "PreToolUse": [cmd_m("Bash", "running")],
                "PostToolUse": [cmd_m("Bash", "busy")],
                "Notification": [
                    cmd_m("idle_prompt", "needs-input"),
                    cmd_m("permission_prompt", "needs-perm"),
                ],
                "Stop": [cmd("idle")],
                "StopFailure": [cmd("idle")],
                "SessionEnd": [cmd("clear")],
            }
        }
        self.assertTrue(_merge_claude_tmux_hooks(settings))

        def matchers(event):
            return {g.get("matcher") for g in settings["hooks"][event]}

        self.assertEqual(matchers("Notification"), {"permission_prompt"})
        self.assertEqual(matchers("PreToolUse"), {"Bash", "AskUserQuestion"})
        self.assertEqual(matchers("PostToolUse"), {"Bash", "AskUserQuestion"})
        self.assertFalse(_merge_claude_tmux_hooks(settings))

    def test_coexists_with_foreign_same_matcher_group_without_dupe(self):
        settings = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "audit.sh"}],
                    }
                ]
            }
        }
        _merge_claude_tmux_hooks(settings)
        _merge_claude_tmux_hooks(settings)
        bash_marker_cmds = [
            h["command"]
            for g in settings["hooks"]["PreToolUse"]
            if (g.get("matcher") or "") == "Bash"
            for h in g["hooks"]
            if CLAUDE_TMUX_STATE_MARKER in h["command"]
        ]
        self.assertEqual(len(bash_marker_cmds), 1)
        all_cmds = [
            h["command"] for g in settings["hooks"]["PreToolUse"] for h in g["hooks"]
        ]
        self.assertIn("audit.sh", all_cmds)


class TestConfigureWeatherLocation(unittest.TestCase):
    def test_writes_file_when_location_arg_provided(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "dotfiles" / "weather_location"
            configure_weather_location(path, location="Seattle", dry_run=False)
            self.assertEqual(path.read_text(), "Seattle\n")

    @patch("_pydotlib.bootstrap.input_field", return_value="Portland")
    def test_writes_file_when_user_enters_value(self, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "weather_location"
            configure_weather_location(path, dry_run=False)
            self.assertEqual(path.read_text(), "Portland\n")

    @patch("_pydotlib.bootstrap.input_field")
    def test_preserves_existing_value_when_input_blank(self, mock_input):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "weather_location"
            path.write_text("Redmond\n")
            mtime_before = path.stat().st_mtime

            # input_field returns the default when input is blank — simulate that
            # by returning whatever default was passed.
            mock_input.side_effect = lambda message, default=None: default

            configure_weather_location(path, dry_run=False)

            self.assertEqual(path.read_text(), "Redmond\n")
            self.assertEqual(path.stat().st_mtime, mtime_before)

    @patch("_pydotlib.bootstrap.input_field", return_value=None)
    def test_skips_write_when_no_value_and_no_existing(self, _):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "weather_location"
            configure_weather_location(path, dry_run=False)
            self.assertFalse(path.exists())

    def test_dry_run_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "dotfiles" / "weather_location"
            configure_weather_location(path, location="Seattle", dry_run=True)
            self.assertFalse(path.exists())

    @patch("_pydotlib.bootstrap.input_field")
    @patch.dict(os.environ, {"WEATHER_LOCATION": "FromEnv"}, clear=False)
    def test_falls_back_to_env_var_when_no_file(self, mock_input):
        captured = {}

        def capture_default(message, default=None):
            captured["default"] = default
            return default

        mock_input.side_effect = capture_default

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "weather_location"
            configure_weather_location(path, dry_run=False)

            self.assertEqual(captured["default"], "FromEnv")
            self.assertEqual(path.read_text(), "FromEnv\n")

    def test_no_rewrite_when_arg_matches_existing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "weather_location"
            path.write_text("Seattle\n")
            mtime_before = path.stat().st_mtime

            configure_weather_location(path, location="Seattle", dry_run=False)

            self.assertEqual(path.read_text(), "Seattle\n")
            self.assertEqual(path.stat().st_mtime, mtime_before)

    def test_empty_location_arg_skips_write(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "weather_location"
            configure_weather_location(path, location="", dry_run=False)
            self.assertFalse(path.exists())

    def test_dry_run_does_not_modify_existing_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "weather_location"
            path.write_text("Redmond\n")
            mtime_before = path.stat().st_mtime

            configure_weather_location(path, location="Seattle", dry_run=True)

            self.assertEqual(path.read_text(), "Redmond\n")
            self.assertEqual(path.stat().st_mtime, mtime_before)


class TestDetectRealEditor(unittest.TestCase):
    @patch("shutil.which", side_effect=lambda cmd: "/usr/bin/nvim" if cmd == "nvim" else None)
    def test_prefers_nvim(self, _):
        self.assertEqual(_detect_real_editor(), "nvim")

    @patch("shutil.which", side_effect=lambda cmd: "/usr/bin/vim" if cmd == "vim" else None)
    def test_falls_back_to_vim(self, _):
        self.assertEqual(_detect_real_editor(), "vim")

    @patch("shutil.which", return_value=None)
    @patch.dict(os.environ, {"EDITOR": "nano"})
    def test_falls_back_to_env_editor(self, _):
        self.assertEqual(_detect_real_editor(), "nano")

    @patch("shutil.which", return_value=None)
    @patch.dict(os.environ, {}, clear=True)
    def test_falls_back_to_vi(self, _):
        self.assertEqual(_detect_real_editor(), "vi")


class TestGitconfigHelpers(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()

    def _write(self, rel: str, text: str) -> Path:
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_hermetic_env_strips_xdg_and_global(self):
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": "/somewhere/else"}):
            env = _hermetic_git_env(self.tmp)
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], "/dev/null")
        self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(env["HOME"], str(self.tmp))
        self.assertNotIn("XDG_CONFIG_HOME", env)

    def test_hermetic_env_drops_git_dir_and_work_tree(self):
        with patch.dict(os.environ, {"GIT_DIR": "/x/.git", "GIT_WORK_TREE": "/x"}):
            env = _hermetic_git_env(self.tmp)
        self.assertFalse("GIT_DIR" in env)
        self.assertFalse("GIT_WORK_TREE" in env)

    def test_helpers_work_next_to_broken_gitfile(self):
        (self.tmp / "repo").mkdir()
        (self.tmp / "repo/.git").write_text("gitdir: /nonexistent/path\n")
        repo_file = self._write("repo/.gitconfig", "[user]\n\tname = x\n")
        self._write("repo/rel.inc", "[core]\n\tpager = less\n")
        cfg = self._write("repo/stub", f"[include]\n\tpath = rel.inc\n\tpath = {repo_file}\n")
        self.assertEqual(
            _gitconfig_include_paths(cfg), [self.tmp / "repo/rel.inc", repo_file]
        )
        self.assertTrue(_validate_stub(cfg, repo_file)[0])

    def test_include_paths_relative_file_argument(self):
        # A relative `path` argument still resolves against the process cwd,
        # even though git itself runs from outside any repo.
        self._write("sub/x", "")
        self._write("cfg", "[include]\n\tpath = sub/x\n")
        old = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, old)
        self.assertEqual(_gitconfig_include_paths(Path("cfg")), [self.tmp / "sub/x"])
        self.assertEqual(_validate_stub(Path("cfg"), Path("sub/x")), (True, ""))

    def test_include_paths_expands_tilde_and_case(self):
        self._write("repo/.gitconfig", "")
        cfg = self._write(
            "stub", "[Include]\n\tPath = ~/repo/.gitconfig ; comment\n"
        )
        self.assertEqual(
            _gitconfig_include_paths(cfg), [self.tmp / "repo/.gitconfig"]
        )

    def test_include_paths_multiple_and_relative(self):
        cfg = self._write(
            "stub",
            f"[include]\n\tpath = sub/x\n\tpath = {self.tmp}/abs/y\n",
        )
        self.assertEqual(
            _gitconfig_include_paths(cfg),
            [self.tmp / "sub/x", self.tmp / "abs/y"],
        )

    def test_include_paths_home_override(self):
        cfg = self._write("repo/.gitconfig", "[include]\n\tpath = ~/repo/.gitconfig\n")
        self.assertEqual(
            _gitconfig_include_paths(cfg), [self.tmp / "repo/repo/.gitconfig"]
        )
        self.assertEqual(
            _gitconfig_include_paths(cfg, home=self.tmp), [self.tmp / "repo/.gitconfig"]
        )
        self.assertTrue(_gitconfig_includes(cfg, cfg, home=self.tmp))
        self.assertFalse(_gitconfig_includes(cfg, cfg))

    def test_include_paths_none_returns_empty(self):
        cfg = self._write("stub", "[user]\n\tname = x\n")
        self.assertEqual(_gitconfig_include_paths(cfg), [])

    def test_includes_true_for_absolute_or_tilde_form(self):
        repo_file = self._write("repo/.gitconfig", "")
        tilde = self._write("tilde", "[include]\n\tpath = ~/repo/.gitconfig\n")
        absolute = self._write(
            "absolute", f"[include]\n\tpath = {repo_file}\n"
        )
        self.assertTrue(_gitconfig_includes(tilde, repo_file))
        self.assertTrue(_gitconfig_includes(absolute, repo_file))

    def test_include_path_for_under_home(self):
        repo = self._write("repo/.gitconfig", "")
        self.assertEqual(_include_path_for(repo, self.tmp), "~/repo/.gitconfig")

    def test_include_path_for_symlinked_home(self):
        real = self.tmp / "real"
        real.mkdir()
        link = self.tmp / "link"
        link.symlink_to(real)
        repo = self._write("real/repo/.gitconfig", "")
        self.assertEqual(_include_path_for(repo, link), "~/repo/.gitconfig")

    def test_include_path_for_outside_home(self):
        home = self.tmp / "home"
        home.mkdir()
        repo = self._write("elsewhere/.gitconfig", "")
        self.assertEqual(_include_path_for(repo, home), str(repo.resolve()))

    def test_render_stub_exact(self):
        self.assertEqual(
            _render_gitconfig_stub("~/repo/.gitconfig"),
            STUB_HEADER + "[include]\n\tpath = ~/repo/.gitconfig\n",
        )

    def test_legacy_marker_changes_with_content(self):
        a = self.tmp / "a"
        b = self.tmp / "b"
        a.write_bytes(b"one")
        b.write_bytes(b"two")
        self.assertNotEqual(_legacy_marker(a), _legacy_marker(b))
        b.write_bytes(b"one")
        self.assertEqual(_legacy_marker(a), _legacy_marker(b))
        self.assertTrue(_legacy_marker(a).startswith(LEGACY_MARKER_PREFIX))

    def test_validate_stub_detects_cycle(self):
        repo_file = self._write("repo/.gitconfig", "")
        repo_file.write_text(f"[include]\n\tpath = {repo_file}\n")
        stub = self._write("stub", f"[include]\n\tpath = {repo_file}\n")
        ok, reason = _validate_stub(stub, repo_file)
        self.assertFalse(ok)
        self.assertIn("exceeded maximum include depth", reason)

    def test_validate_stub_detects_missing_include_target(self):
        repo_file = self.tmp / "repo/.gitconfig"
        stub = self._write("stub", f"[include]\n\tpath = {repo_file}\n")
        ok, reason = _validate_stub(stub, repo_file)
        self.assertFalse(ok)
        self.assertIn(str(repo_file), reason)

    def test_validate_stub_reports_missing_include(self):
        repo_file = self._write("repo/.gitconfig", "")
        stub = self._write("stub", "[user]\n\tname = x\n")
        self.assertEqual(
            _validate_stub(stub, repo_file), (False, f"{stub} does not include {repo_file}")
        )

    def test_validate_stub_ok(self):
        repo_file = self._write("repo/.gitconfig", "[user]\n\tname = x\n")
        stub = self._write("stub", f"[include]\n\tpath = {repo_file}\n")
        self.assertEqual(_validate_stub(stub, repo_file), (True, ""))


class TestInstallShellStub(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.repo = self.home / ".dotfiles"
        self.repo.mkdir()
        self.stub = self.home / ".bashrc"
        self.shared = self.repo / ".bashrc"
        self.shared.write_text("value=shared\n")

    def test_upgrade_append_and_rerun(self):
        for shell in ("bash", "zsh"):
            with self.subTest(shell=shell):
                stub = self.home / f".{shell}rc"
                shared = self.repo / stub.name
                shared.write_text("value=shared\n")
                stub.symlink_to(shared.relative_to(self.home))
                self.assertIs(install_shell_stub(stub, shared, dry_run=True), StubResult.READY)
                self.assertTrue(stub.is_symlink())
                self.assertIs(install_shell_stub(stub, shared), StubResult.READY)
                self.assertFalse(stub.is_symlink())
                self.assertEqual(stat.S_IMODE(stub.stat().st_mode), 0o600)
                with stub.open("a") as f:
                    f.write("value=$value-local\n")
                self.assertEqual(shared.read_text(), "value=shared\n")
                before = stub.read_bytes()
                with patch("_pydotlib.bootstrap.confirm", side_effect=AssertionError):
                    self.assertIs(install_shell_stub(stub, shared), StubResult.READY)
                self.assertEqual(stub.read_bytes(), before)
                self.assertFalse((self.home / f"{stub.name}.ORIGINAL").exists())
                if shutil.which(shell):
                    shared.write_text("value=updated\n")
                    self.assertEqual(self._source(shell, stub), "updated-local")

    def _source(self, shell, stub):
        return subprocess.check_output(
            [shell, "-f", "-c", '. "$1"; printf %s "$value"', "test", str(stub)],
            env={"HOME": str(self.home), "PATH": os.environ["PATH"]}, text=True,
        )

    def test_custom_checkout_is_quoted(self):
        shared = self.home / "repo with ' and $variables" / ".bashrc"
        shared.parent.mkdir()
        shared.write_text("value=loaded\n")
        self.assertIs(install_shell_stub(self.stub, shared), StubResult.READY)
        self.assertEqual(self._source("sh", self.stub), "loaded")

    def test_backup_preserves_bytes_and_decline_is_safe(self):
        original = b"# original\xff\n"
        self.stub.write_bytes(original)
        backup = self.home / ".bashrc.ORIGINAL"
        with patch("_pydotlib.bootstrap.confirm", return_value=False):
            self.assertIs(install_shell_stub(self.stub, self.shared), StubResult.SKIPPED)
        self.assertEqual(self.stub.read_bytes(), original)
        self.assertFalse(backup.exists())
        with patch("_pydotlib.bootstrap.confirm", return_value=True):
            install_shell_stub(self.stub, self.shared, dry_run=True)
            self.assertFalse(backup.exists())
            self.assertEqual(self.stub.read_bytes(), original)
            self.assertIs(install_shell_stub(self.stub, self.shared), StubResult.READY)
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(self._source("sh", self.stub), "shared")

    def test_skip_unrelated_and_broken_links(self):
        other = self.home / "other"
        self.stub.symlink_to(other)
        for exists in (False, True):
            if exists:
                other.write_text("mine")
            self.assertIs(install_shell_stub(self.stub, self.shared), StubResult.SKIPPED)
            self.assertEqual(os.readlink(self.stub), str(other))

    def test_missing_source_and_self_reference_fail_safely(self):
        self.assertIs(install_shell_stub(self.stub, self.home / "missing"), StubResult.FAILED)
        self.assertFalse(self.stub.exists())
        self.assertIs(install_shell_stub(self.shared, self.shared), StubResult.FAILED)
        self.assertEqual(self.shared.read_text(), "value=shared\n")

    def test_failed_replace_keeps_link(self):
        self.stub.symlink_to(self.shared)
        with patch("os.replace", side_effect=OSError), self.assertRaises(OSError):
            install_shell_stub(self.stub, self.shared)
        self.assertTrue(self.stub.is_symlink())
        self.assertEqual(self.shared.read_text(), "value=shared\n")


class TestInstallGitconfigStub(unittest.TestCase):
    REPO_CONTENT = "[log]\n\tdate = relative\n"
    LEGACY_CONTENT = "[user]\n\tname = Old\n[x]\n\ty = 1\n"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name).resolve()
        self.repo = self.home / "repo" / ".gitconfig"
        self.repo.parent.mkdir()
        self.repo.write_text(self.REPO_CONTENT)
        self.stub = self.home / ".gitconfig"
        self.legacy = self.home / ".my_gitconfig"
        self.rendered = _render_gitconfig_stub("~/repo/.gitconfig")

        patcher = patch("_pydotlib.bootstrap.confirm")
        self.confirm = patcher.start()
        self.addCleanup(patcher.stop)
        self.confirm.side_effect = AssertionError("unexpected prompt")

    def _answer(self, *answers: bool) -> None:
        self.confirm.side_effect = list(answers)

    def _run(self, dry_run: bool = False) -> StubResult:
        return install_gitconfig_stub(self.stub, self.repo, self.legacy, dry_run=dry_run)

    def _git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.home,
            env=_hermetic_git_env(self.home),
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()

    def _snapshot(self) -> dict[str, bytes | str]:
        snap: dict[str, bytes | str] = {}
        for path in sorted(self.home.iterdir()):
            if path.is_symlink():
                snap[path.name] = "-> " + os.readlink(path)
            elif path.is_file():
                snap[path.name] = path.read_bytes()
            else:
                snap[path.name] = "dir"
        return snap

    def test_missing_writes_stub(self):
        self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(self.stub.read_text(), self.rendered)

    def test_symlink_to_repo_replaced(self):
        self.stub.symlink_to(self.repo)
        self.assertIs(self._run(), StubResult.READY)
        self.assertFalse(self.stub.is_symlink())
        self.assertEqual(self.stub.read_text(), self.rendered)
        self.assertEqual(self.repo.read_text(), self.REPO_CONTENT)

    def test_already_stub_is_noop(self):
        self.assertIs(self._run(), StubResult.READY)
        os.utime(self.stub, (1_000_000_000, 1_000_000_000))
        before = self.stub.stat().st_mtime_ns
        self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(self.stub.read_text(), self.rendered)
        self.assertEqual(self.stub.stat().st_mtime_ns, before)

    def test_regular_file_converted_with_backup(self):
        original = b"[alias]\n\tst = status"
        self.stub.write_bytes(original)
        backup = self.home / ".gitconfig.ORIGINAL"
        real_write = bootstrap._atomic_write_text

        def write_after_backup(path: Path, content: str) -> None:
            self.assertEqual(backup.read_bytes(), original)
            self.assertEqual(path.read_bytes(), original)
            real_write(path, content)

        self._answer(True)
        with patch(
            "_pydotlib.bootstrap._atomic_write_text", side_effect=write_after_backup
        ) as write:
            self.assertIs(self._run(), StubResult.READY)
        write.assert_called_once()
        self.assertEqual(
            self.stub.read_text(), self.rendered + "\n" + original.decode() + "\n"
        )
        self.assertTrue(backup.exists())
        self.assertEqual(backup.read_bytes(), original)

    def test_conversion_preserves_file_mode(self):
        self.stub.write_text("[alias]\n\tst = status\n")
        self.stub.chmod(0o600)
        self._answer(True)
        self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(self.stub.stat().st_mode & 0o777, 0o600)

    def test_regular_file_declined_skipped(self):
        original = b"[alias]\n\tst = status\n"
        self.stub.write_bytes(original)
        self._answer(False)
        self.assertIs(self._run(), StubResult.SKIPPED)
        self.assertEqual(self.stub.read_bytes(), original)
        self.assertFalse((self.home / ".gitconfig.ORIGINAL").exists())

    def test_foreign_symlink_skipped(self):
        other = self.home / "other"
        other.write_text("[core]\n\tpager = less\n")
        self.stub.symlink_to(other)
        with self.assertLogs(level="WARNING"):
            self.assertIs(self._run(), StubResult.SKIPPED)
        self.assertEqual(os.readlink(self.stub), str(other))
        self.assertEqual(other.read_text(), "[core]\n\tpager = less\n")

    def test_broken_symlink_skipped(self):
        target = self.home / "missing"
        self.stub.symlink_to(target)
        with self.assertLogs(level="WARNING"):
            self.assertIs(self._run(), StubResult.SKIPPED)
        self.assertEqual(os.readlink(self.stub), str(target))
        self.assertFalse(target.exists())

    def test_recursion_guard_fails_without_changes(self):
        self.repo.write_text(f"[include]\n\tpath = {self.repo}\n")
        self.stub.symlink_to(self.repo)
        with self.assertLogs(level="ERROR") as logs:
            self.assertIs(self._run(), StubResult.FAILED)
        self.assertIn("GIT_CONFIG_GLOBAL=/dev/null git -C", "\n".join(logs.output))
        self.assertTrue(self.stub.is_symlink())
        self.assertEqual(os.readlink(self.stub), str(self.repo))

    def test_recursion_guard_detects_tilde_form(self):
        self.repo.write_text(self.rendered)
        repo_bytes = self.repo.read_bytes()
        self.stub.symlink_to(self.repo)
        with patch("_pydotlib.bootstrap._atomic_write_text") as write:
            with self.assertLogs(level="ERROR") as logs:
                self.assertIs(self._run(), StubResult.FAILED)
        write.assert_not_called()
        self.assertIn("GIT_CONFIG_GLOBAL=/dev/null git -C", "\n".join(logs.output))
        self.assertTrue(self.stub.is_symlink())
        self.assertEqual(os.readlink(self.stub), str(self.repo))
        self.assertEqual(self.repo.read_bytes(), repo_bytes)

    def test_legacy_folded_once(self):
        self.legacy.write_text(self.LEGACY_CONTENT)
        marker = _legacy_marker(self.legacy)
        self._answer(True)
        self.assertIs(self._run(), StubResult.READY)
        folded = self.stub.read_text()
        self.assertEqual(
            folded, self.rendered + "\n" + marker + "\n" + self.LEGACY_CONTENT
        )
        self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(self.stub.read_text(), folded)
        self.assertEqual(self.confirm.call_count, 1)

    def test_legacy_fold_hashes_the_bytes_it_folds(self):
        # The legacy file changes right after it is read: the marker and the
        # folded content must both come from that one read.
        self.legacy.write_text(self.LEGACY_CONTENT)
        marker = _legacy_marker(self.legacy)
        real_read_bytes = Path.read_bytes

        def read_then_edit(path: Path) -> bytes:
            data = real_read_bytes(path)
            if path == self.legacy:
                path.write_text("[user]\n\tname = Concurrent\n")
            return data

        self._answer(True)
        with patch.object(Path, "read_bytes", autospec=True, side_effect=read_then_edit):
            self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(
            self.stub.read_text(), self.rendered + "\n" + marker + "\n" + self.LEGACY_CONTENT
        )

    def test_legacy_not_refolded_after_value_rewrite(self):
        self.legacy.write_text(self.LEGACY_CONTENT)
        self._answer(True)
        self.assertIs(self._run(), StubResult.READY)
        self._git("config", "--file", str(self.stub), "user.name", "New")
        rewritten = self.stub.read_text()
        self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(self.stub.read_text(), rewritten)
        self.assertEqual(
            self._git("config", "--file", str(self.stub), "--includes", "--get", "user.name"),
            "New",
        )

    def test_legacy_refolded_after_legacy_edit(self):
        self.legacy.write_text(self.LEGACY_CONTENT)
        old_marker = _legacy_marker(self.legacy)
        self._answer(True, True)
        self.assertIs(self._run(), StubResult.READY)
        first = self.stub.read_text()
        self.legacy.write_text("[user]\n\tname = Edited\n")
        new_marker = _legacy_marker(self.legacy)
        self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(
            self.stub.read_text(),
            first + "\n" + new_marker + "\n" + "[user]\n\tname = Edited\n",
        )
        self.assertIn(old_marker, self.stub.read_text().splitlines())

    def test_synced_stub_with_other_marker_still_folds(self):
        other = LEGACY_MARKER_PREFIX + "0" * 64
        synced = self.rendered + "\n" + other + "\n[user]\n\tname = Elsewhere\n"
        self.stub.write_text(synced)
        self.legacy.write_text(self.LEGACY_CONTENT)
        marker = _legacy_marker(self.legacy)
        self._answer(True)
        self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(
            self.stub.read_text(), synced + "\n" + marker + "\n" + self.LEGACY_CONTENT
        )

    def test_legacy_left_on_disk(self):
        self.legacy.write_text(self.LEGACY_CONTENT)
        self._answer(True)
        self.assertIs(self._run(), StubResult.READY)
        self.assertTrue(self.legacy.exists())
        self.assertEqual(self.legacy.read_text(), self.LEGACY_CONTENT)

    def test_old_file_including_legacy_still_folds(self):
        old = "[include]\n\tpath = ~/.my_gitconfig\n"
        self.stub.write_text(old)
        self.legacy.write_text(self.LEGACY_CONTENT)
        marker = _legacy_marker(self.legacy)
        self._answer(True, True)
        self.assertIs(self._run(), StubResult.READY)
        content = self.stub.read_text()
        self.assertEqual(
            content,
            self.rendered + "\n" + old + "\n" + marker + "\n" + self.LEGACY_CONTENT,
        )
        self.assertIn("\tpath = ~/.my_gitconfig", content.splitlines())
        self.assertEqual((self.home / ".gitconfig.ORIGINAL").read_text(), old)
        self.assertEqual(list(self.home.glob(".gitconfig_*")), [])

    def test_dry_run_returns_ready_without_validation(self):
        with patch("_pydotlib.bootstrap._validate_stub") as validate:
            self.assertIs(self._run(dry_run=True), StubResult.READY)
        validate.assert_not_called()
        self.assertFalse(self.stub.exists())
        self.assertFalse(self.stub.is_symlink())

    def test_validation_failure_restores(self):
        original = b"[alias]\n\tst = status\n"
        self.stub.write_bytes(original)
        self._answer(True)
        with patch("_pydotlib.bootstrap._validate_stub", return_value=(False, "boom")):
            with self.assertLogs(level="ERROR"):
                self.assertIs(self._run(), StubResult.FAILED)
        self.assertEqual(self.stub.read_bytes(), original)

    def test_validation_failure_logs_git_reason(self):
        self.stub.write_text(self.rendered + "[include]\n\tpath = ~/.gitconfig\n")
        with self.assertLogs(level="ERROR") as logs:
            self.assertIs(self._run(), StubResult.FAILED)
        output = "\n".join(logs.output)
        self.assertIn("include cycle, syntax error", output)
        self.assertIn("exceeded maximum include depth", output)

    def test_validation_failure_restores_symlink(self):
        self.stub.symlink_to(self.repo)
        with patch("_pydotlib.bootstrap._validate_stub", return_value=(False, "boom")):
            with self.assertLogs(level="ERROR"):
                self.assertIs(self._run(), StubResult.FAILED)
        self.assertTrue(self.stub.is_symlink())
        self.assertEqual(os.readlink(self.stub), str(self.repo))

    def test_validation_failure_removes_new_stub(self):
        with patch("_pydotlib.bootstrap._validate_stub", return_value=(False, "boom")):
            with self.assertLogs(level="ERROR"):
                self.assertIs(self._run(), StubResult.FAILED)
        self.assertFalse(self.stub.exists())

    def test_validation_failure_without_write_leaves_file(self):
        self.stub.write_text(self.rendered)
        with patch("_pydotlib.bootstrap._validate_stub", return_value=(False, "boom")):
            with self.assertLogs(level="ERROR"):
                self.assertIs(self._run(), StubResult.FAILED)
        self.assertEqual(self.stub.read_text(), self.rendered)
        self.assertEqual(list(self.home.glob(".gitconfig*.ORIGINAL")), [])

    def test_git_missing_fails_cleanly(self):
        with self.subTest("git errors with FileNotFoundError"):
            with patch(
                "_pydotlib.bootstrap.subprocess.run", side_effect=FileNotFoundError("git")
            ):
                with self.assertLogs(level="ERROR"):
                    self.assertIs(self._run(), StubResult.FAILED)
            self.assertFalse(self.stub.exists())
        with self.subTest("git not on PATH"):
            with patch("_pydotlib.bootstrap.shutil.which", return_value=None):
                with self.assertLogs(level="ERROR") as logs:
                    self.assertIs(self._run(), StubResult.FAILED)
            self.assertIn("git", "\n".join(logs.output))
            self.assertFalse(self.stub.exists())

    def test_unreadable_legacy_warns_and_continues(self):
        if os.geteuid() == 0:
            self.skipTest("root can read a mode-000 file")
        self.legacy.write_text(self.LEGACY_CONTENT)
        self.legacy.chmod(0)
        self.addCleanup(self.legacy.chmod, 0o600)
        with self.assertLogs(level="WARNING") as logs:
            self.assertIs(self._run(), StubResult.READY)
        self.assertTrue(any("WARNING" in line for line in logs.output))
        self.assertEqual(self.stub.read_text(), self.rendered)
        self.assertNotIn(LEGACY_MARKER_PREFIX, self.stub.read_text())

    def test_existing_backup_preserved(self):
        older = self.home / ".gitconfig.ORIGINAL"
        older.write_bytes(b"older backup\n")
        original = b"[alias]\n\tst = status\n"
        self.stub.write_bytes(original)
        self._answer(True)
        self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(older.read_bytes(), b"older backup\n")
        backups = list(self.home.glob(".gitconfig_*.ORIGINAL"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)

    def test_dry_run_writes_nothing(self):
        self.stub.write_text("[alias]\n\tst = status\n")
        self.legacy.write_text(self.LEGACY_CONTENT)
        before = self._snapshot()
        self._answer(True, True)
        self.assertIs(self._run(dry_run=True), StubResult.READY)
        self.assertEqual(self._snapshot(), before)

    def test_empty_legacy_appends_marker_only(self):
        self.legacy.write_text("")
        marker = _legacy_marker(self.legacy)
        self._answer(True)
        self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(self.stub.read_text(), self.rendered + "\n" + marker + "\n")

    def test_legacy_log_line_once_when_marked(self):
        self.legacy.write_text(self.LEGACY_CONTENT)
        self._answer(True)
        with self.assertLogs(level="INFO") as logs:
            self.assertIs(self._run(), StubResult.READY)
        lines = [line for line in logs.output if "is no longer used" in line]
        self.assertEqual(len(lines), 1)
        self.assertIn("INFO", lines[0])
        self.assertIn("bin/dotfiles-cleanup", lines[0])

    def _stray_temps(self) -> list[Path]:
        return sorted(self.home.glob(".gitconfig.*.tmp"))

    def test_preexisting_tmp_file_survives(self):
        user_tmp = self.home / ".gitconfig.tmp"
        user_tmp.write_bytes(b"user data, not ours\n")
        with self.subTest("fresh stub"):
            self.assertIs(self._run(), StubResult.READY)
            self.assertEqual(user_tmp.read_bytes(), b"user data, not ours\n")
        with self.subTest("conversion"):
            self.stub.write_text("[alias]\n\tst = status\n")
            self._answer(True)
            self.assertIs(self._run(), StubResult.READY)
            self.assertEqual(user_tmp.read_bytes(), b"user data, not ours\n")
        with self.subTest("restore after validation failure"):
            self.stub.write_text("[alias]\n\tst = status\n")
            self._answer(True)
            with patch("_pydotlib.bootstrap._validate_stub", return_value=(False, "boom")):
                with self.assertLogs(level="ERROR"):
                    self.assertIs(self._run(), StubResult.FAILED)
            self.assertEqual(self.stub.read_text(), "[alias]\n\tst = status\n")
            self.assertEqual(user_tmp.read_bytes(), b"user data, not ours\n")
        self.assertEqual(self._stray_temps(), [])

    def _with_umask(self, mask: int) -> None:
        old = os.umask(mask)
        self.addCleanup(os.umask, old)

    def test_new_stub_is_private(self):
        self._with_umask(0o022)
        self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(stat.S_IMODE(self.stub.lstat().st_mode), 0o600)

    def test_stub_replacing_symlink_is_private(self):
        self._with_umask(0o022)
        self.repo.chmod(0o644)
        self.stub.symlink_to(self.repo)
        self.assertIs(self._run(), StubResult.READY)
        self.assertFalse(self.stub.is_symlink())
        self.assertEqual(stat.S_IMODE(self.stub.lstat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.repo.stat().st_mode), 0o644)

    def test_conversion_keeps_0640(self):
        self.stub.write_text("[alias]\n\tst = status\n")
        self.stub.chmod(0o640)
        self._answer(True)
        self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(stat.S_IMODE(self.stub.stat().st_mode), 0o640)

    def test_restore_keeps_original_mode(self):
        self.stub.write_text("[alias]\n\tst = status\n")
        self.stub.chmod(0o640)
        self._answer(True)
        with patch("_pydotlib.bootstrap._validate_stub", return_value=(False, "boom")):
            with self.assertLogs(level="ERROR"):
                self.assertIs(self._run(), StubResult.FAILED)
        self.assertEqual(stat.S_IMODE(self.stub.stat().st_mode), 0o640)

    def test_replace_failure_leaves_no_temp_file(self):
        for label, setup in (
            ("missing", lambda: None),
            ("symlink", lambda: self.stub.symlink_to(self.repo)),
        ):
            with self.subTest(label):
                setup()
                before = self._snapshot()
                with patch(
                    "_pydotlib.bootstrap.os.replace", side_effect=OSError("replace failed")
                ):
                    with self.assertRaises(OSError):
                        self._run()
                self.assertEqual(self._stray_temps(), [])
                self.assertEqual(self._snapshot(), before)
                self.stub.unlink(missing_ok=True)
        # The user's pre-existing temp-named file is never the one cleaned up.
        user_tmp = self.home / ".gitconfig.tmp"
        user_tmp.write_bytes(b"keep\n")
        with patch("_pydotlib.bootstrap.os.replace", side_effect=OSError("replace failed")):
            with self.assertRaises(OSError):
                self._run()
        self.assertEqual(user_tmp.read_bytes(), b"keep\n")
        self.assertEqual(self._stray_temps(), [])

    def test_broken_gitfile_in_repo_dir(self):
        # A worktree's .git gitfile can point at a host path that doesn't exist
        # (e.g. inside a container); git run with cwd there exits 128.
        (self.repo.parent / ".git").write_text("gitdir: /nonexistent/path\n")
        self.stub.symlink_to(self.repo)
        self.assertIs(self._run(), StubResult.READY)
        self.assertFalse(self.stub.is_symlink())
        self.assertEqual(self.stub.read_text(), self.rendered)

    def test_broken_gitfile_recursion_guard_still_fires(self):
        (self.repo.parent / ".git").write_text("gitdir: /nonexistent/path\n")
        self.repo.write_text(f"[include]\n\tpath = {self.repo}\n")
        self.stub.symlink_to(self.repo)
        with self.assertLogs(level="ERROR") as logs:
            self.assertIs(self._run(), StubResult.FAILED)
        self.assertIn("includes itself", "\n".join(logs.output))
        self.assertTrue(self.stub.is_symlink())

    def test_legacy_declined_not_folded_and_no_log_line(self):
        self.legacy.write_text(self.LEGACY_CONTENT)
        self._answer(False)
        with self.assertLogs(level="INFO") as logs:
            self.assertIs(self._run(), StubResult.READY)
        self.assertEqual(self.stub.read_text(), self.rendered)
        self.assertFalse(any("is no longer used" in line for line in logs.output))


class TestConfigureLeakGuard(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.denylist = self.tmp / "xdg" / "dotfiles" / "commit-denylist"
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        }

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            env=self.env, capture_output=True, text=True, check=False,
        )

    def _init_repo(self) -> None:
        self.assertEqual(self._git("init", "-q").returncode, 0)
        self._git("config", "--local", "user.name", "T")
        self._git("config", "--local", "user.email", "t@example.com")

    def _hooks_path(self) -> str:
        return self._git("config", "--local", "--get", "core.hooksPath").stdout.strip()

    def _run(self, dry_run: bool = False) -> None:
        with patch.dict(os.environ, self.env, clear=True):
            configure_leak_guard(self.repo, self.denylist, dry_run=dry_run)

    def test_sets_hooks_path_when_unset(self) -> None:
        self._init_repo()
        self._run()
        self.assertEqual(self._hooks_path(), "githooks")

    def test_idempotent(self) -> None:
        self._init_repo()
        self._run()
        with self.assertLogs(level="WARNING") as cm:
            logging.warning("sentinel")
            self._run()
        self.assertEqual(len(cm.records), 1)
        self.assertEqual(self._hooks_path(), "githooks")

    def test_foreign_value_left_alone_and_warned(self) -> None:
        self._init_repo()
        self._git("config", "--local", "core.hooksPath", ".husky")
        with self.assertLogs(level="WARNING") as cm:
            self._run()
        self.assertEqual(self._hooks_path(), ".husky")
        self.assertIn(".husky", "\n".join(r.getMessage() for r in cm.records))

    def test_global_hooks_are_not_shadowed(self) -> None:
        self._init_repo()
        self.env["GIT_CONFIG_GLOBAL"] = str(self.home / ".gitconfig")
        self.assertEqual(self._git("config", "--global", "core.hooksPath", ".hooks").returncode, 0)
        with self.assertLogs(level="WARNING"):
            self._run()
        self.assertEqual(self._hooks_path(), "")
        self.assertEqual(self._git("config", "--get", "core.hooksPath").stdout.strip(), ".hooks")

    def test_no_git_dir_still_writes_template(self) -> None:
        with self.assertNoLogs(level="ERROR"):
            self._run()
        self.assertEqual(self.denylist.read_text(), DENYLIST_TEMPLATE)

    def test_gitfile_is_detected(self) -> None:
        self._init_repo()
        wt = self.tmp / "wt"
        wt.mkdir()
        (wt / ".git").write_text(f"gitdir: {self.repo / '.git'}\n")
        self.assertTrue((wt / ".git").is_file())
        with patch.dict(os.environ, self.env, clear=True):
            configure_leak_guard(wt, self.denylist)
        out = subprocess.run(
            ["git", "-C", str(wt), "config", "--local", "--get", "core.hooksPath"],
            env=self.env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(out.stdout.strip(), "githooks")

    def test_git_failure_warns_once_and_template_still_written(self) -> None:
        (self.repo / ".git").mkdir()
        failed = subprocess.CompletedProcess([], 128, "", "fatal: dubious ownership")
        with patch("_pydotlib.bootstrap.subprocess.run", return_value=failed):
            with self.assertLogs(level="WARNING") as cm:
                configure_leak_guard(self.repo, self.denylist)
        self.assertEqual(len(cm.records), 1)
        self.assertTrue(self.denylist.exists())

    def test_git_oserror_warns_and_continues(self) -> None:
        (self.repo / ".git").mkdir()
        with patch("_pydotlib.bootstrap.subprocess.run", side_effect=OSError("no git")):
            with self.assertLogs(level="WARNING") as cm:
                configure_leak_guard(self.repo, self.denylist)
        self.assertEqual(len(cm.records), 1)
        self.assertTrue(self.denylist.exists())

    def test_invalid_git_dir_inside_parent_repo_leaves_parent_alone(self) -> None:
        self._init_repo()
        child = self.repo / "child"
        (child / ".git").mkdir(parents=True)
        config = self.repo / ".git" / "config"
        before = config.read_bytes()
        with patch.dict(os.environ, self.env, clear=True):
            with self.assertLogs(level="WARNING") as cm:
                configure_leak_guard(child, self.denylist)
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(len(cm.records), 1)
        self.assertIn(str(child), cm.records[0].getMessage())
        self.assertEqual(self.denylist.read_text(), DENYLIST_TEMPLATE)

    def _locked_dir(self) -> Path:
        locked = self.tmp / "locked"
        locked.mkdir()
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        return locked

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_unreadable_repo_parent_warns_once(self) -> None:
        repo = self._locked_dir() / "repo"
        with patch.dict(os.environ, self.env, clear=True):
            with self.assertLogs(level="WARNING") as cm:
                configure_leak_guard(repo, self.denylist)
        self.assertEqual(len(cm.records), 1)
        self.assertEqual(self.denylist.read_text(), DENYLIST_TEMPLATE)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_unreadable_denylist_parent_warns_once(self) -> None:
        self._init_repo()
        denylist = self._locked_dir() / "dotfiles" / "commit-denylist"
        with patch.dict(os.environ, self.env, clear=True):
            with self.assertLogs(level="WARNING") as cm:
                configure_leak_guard(self.repo, denylist)
        self.assertEqual(len(cm.records), 1)
        self.assertEqual(self._hooks_path(), "githooks")

    def test_existing_template_is_never_overwritten(self) -> None:
        self.denylist.parent.mkdir(parents=True)
        self.denylist.write_bytes(b"secret-word\n")
        self._run()
        self.assertEqual(self.denylist.read_bytes(), b"secret-word\n")

    def test_dry_run_writes_and_changes_nothing(self) -> None:
        self._init_repo()
        self._run(dry_run=True)
        self.assertEqual(self._hooks_path(), "")
        self.assertFalse(self.denylist.exists())
        self.assertFalse(self.denylist.parent.exists())

    def test_template_content(self) -> None:
        for needle in ("leak-guard", "re:", "--no-verify", "leak-guard scan", "[#]",
                       "example-codename", "re:corp-host[0-9]+"):
            self.assertIn(needle, DENYLIST_TEMPLATE)
        for line in DENYLIST_TEMPLATE.splitlines():
            if "example-codename" in line or "corp-host" in line:
                self.assertTrue(line.startswith("#"), line)

    def test_template_parses_to_zero_rules(self) -> None:
        from _pydotlib.leak_guard import parse_denylist
        self.assertEqual(parse_denylist(DENYLIST_TEMPLATE, "t"), [])


class TestBootstrapMain(unittest.TestCase):
    REPO_ROOT = Path(__file__).resolve().parents[2]

    def test_non_utf8_gitconfig_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir)
            gitconfig = home / ".gitconfig"
            gitconfig.write_bytes(b"[user]\n\tname = \xff\xfe\n")
            env = dict(os.environ, HOME=str(home))
            for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
                env.pop(var, None)
            result = subprocess.run(
                [sys.executable, str(self.REPO_ROOT / "bootstrap.py")],
                cwd=self.REPO_ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertIn("not valid UTF-8", result.stdout)
            self.assertEqual(gitconfig.read_bytes(), b"[user]\n\tname = \xff\xfe\n")
