#!/usr/bin/env python3

"""
Author: Scott MacDonald <root@smacdo.com>

This script will configure the dotfiles repo for the current user to use.
"""

import argparse
import logging
import os
import sys
from pathlib import Path

from _pydotlib.bootstrap import (
    configure_claude_code,
    configure_codex,
    configure_leak_guard,
    configure_vcs_author,
    configure_weather_location,
    create_dirs,
    download_files,
    find_dotfiles_root,
    git_clone_repos,
    StubResult,
    initialize_vim_plugin_manager,
    resolve_codex_config_path,
    install_gitconfig_stub,
    install_shell_stub,
    safe_symlink,
)
from _pydotlib.cli import ColoredLogFormatter
from _pydotlib.xdg import xdg_config_dir, xdg_data_dir, xdg_state_dir

GITCONFIG_PATH = Path.home() / ".gitconfig"
WEATHER_LOCATION_PATH = xdg_config_dir() / "dotfiles" / "weather_location"


def apply_dotfile_symlinks(
    dotfiles_dir: Path, dry_run: bool, files: list[tuple[str, Path]]
) -> None:
    for source, target in files:
        safe_symlink(
            source=dotfiles_dir.joinpath(source),
            target=target,
            dry_run=dry_run,
            dotfiles_root=dotfiles_dir,
        )


def main() -> int:
    # Argument parsing.
    args_parser = argparse.ArgumentParser()
    args_parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose output (DEBUG level logging)",
    )
    args_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print actions but do not perform any changes",
    )
    args_parser.add_argument(
        "--git-name", type=str, help="Name to use for git user.name in ~/.gitconfig"
    )
    args_parser.add_argument(
        "--git-email", type=str, help="Email to use for git user.email in ~/.gitconfig"
    )
    args_parser.add_argument(
        "--weather-location",
        type=str,
        help="Location to use for weather-status (e.g. 'Seattle')",
    )

    args = args_parser.parse_args()

    # Set up more verbose logging if the user requested it.
    log_handler = logging.StreamHandler(sys.stdout)
    log_handler.setFormatter(ColoredLogFormatter())

    logging.getLogger().addHandler(log_handler)
    logging.getLogger().setLevel(logging.DEBUG if args.verbose else logging.INFO)

    # Locate the dotfiles checkout by walking up from cwd looking for the
    # `.__dotfiles_root__` marker. No git dependency — the marker is the
    # canonical identity, and avoiding `git rev-parse` here means rootless
    # podman bind mounts (which confuse git's safe.directory check) just work.
    dotfiles_root = find_dotfiles_root(Path(os.getcwd()))
    logging.debug(f"dotfiles root: {dotfiles_root}")

    if dotfiles_root is None:
        logging.error(f"{__file__} must be run from within a dotfiles checkout")
        return 1

    # Run installation commands.
    home_dir = Path.home()

    create_dirs(
        dry_run=args.dry_run,
        dirs=[
            xdg_state_dir() / "vim/backups",
            xdg_state_dir() / "vim/tmp",
        ],
    )

    apply_dotfile_symlinks(
        dotfiles_dir=dotfiles_root,
        dry_run=args.dry_run,
        files=[
            (".vim", home_dir / ".vim"),
            (".bash_profile", home_dir / ".bash_profile"),
            (".zshenv", home_dir / ".zshenv"),
            (".p10k.zsh", home_dir / ".p10k.zsh"),
            ("zsh_files", home_dir / ".zsh"),
            (".dircolors", home_dir / ".dircolors"),
            (".tmux.conf", home_dir / ".tmux.conf"),
            (".inputrc", home_dir / ".inputrc"),
            (".profile", home_dir / ".profile"),
            # Neovim should share most of its configs with vim to reduce duplication since I can't
            # always be sure if neovim is installed on the local machine.
            ("settings/nvim/init.vim", home_dir / ".vimrc"),
            ("settings/nvim/init.vim", xdg_config_dir() / "nvim/init.vim"),
            ("settings/nvim/site/plugin", xdg_data_dir() / "nvim/site/plugin"),
            ("settings/ghostty/config", xdg_config_dir() / "ghostty/config"),
            ("settings/wezterm/wezterm.lua", xdg_config_dir() / "wezterm/wezterm.lua"),
        ],
    )

    for name in (".bashrc", ".zshrc"):
        try:
            result = install_shell_stub(home_dir / name, dotfiles_root / name, dry_run=args.dry_run)
        except OSError as e:
            logging.error(f"Failed to install ~/{name}: {e}")
            return 1
        if result is StubResult.FAILED:
            return 1

    try:
        stub_result = install_gitconfig_stub(
            home_dir / ".gitconfig",
            dotfiles_root / ".gitconfig",
            home_dir / ".my_gitconfig",
            dry_run=args.dry_run,
        )
    except UnicodeDecodeError as e:
        logging.error(f"Failed to install ~/.gitconfig stub: it is not valid UTF-8 ({e})")
        return 1
    except OSError as e:
        logging.error(f"Failed to install ~/.gitconfig stub: {e}")
        return 1
    if stub_result is StubResult.FAILED:
        return 1

    download_files(
        dry_run=args.dry_run,
        urls=[
            (
                "https://raw.githubusercontent.com/junegunn/vim-plug/master/plug.vim",
                xdg_data_dir() / "vim/site/autoload/plug.vim",
            ),
            (
                "https://raw.githubusercontent.com/junegunn/vim-plug/master/plug.vim",
                xdg_data_dir() / "nvim/site/autoload/plug.vim",
            ),
        ],
    )

    git_clone_repos(
        dry_run=args.dry_run,
        depth=1,
        repos=[
            (
                "https://github.com/romkatv/powerlevel10k.git",
                xdg_data_dir() / "powerlevel10k",
            ),
        ],
    )

    initialize_vim_plugin_manager(dry_run=args.dry_run)
    if stub_result is StubResult.READY:
        configure_vcs_author(
            gitconfig_path=GITCONFIG_PATH,
            name=args.git_name,
            email=args.git_email,
            dry_run=args.dry_run,
        )
    configure_leak_guard(
        dotfiles_root,
        xdg_config_dir() / "dotfiles" / "commit-denylist",
        dry_run=args.dry_run,
    )
    configure_weather_location(
        location_path=WEATHER_LOCATION_PATH,
        location=args.weather_location,
        dry_run=args.dry_run,
    )
    configure_claude_code(
        settings_path=home_dir / ".claude" / "settings.json",
        dry_run=args.dry_run,
    )
    configure_codex(
        config_path=resolve_codex_config_path(
            home_dir,
            os.environ.get("CODEX_HOME"),
        ),
        dry_run=args.dry_run,
    )

    return 0


if __name__ == "__main__":
    sys.exit(main())
