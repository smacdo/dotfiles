# AGENTS.md

This file provides guidance to coding agents working in this repository.

## Confidentiality

This is a personal, publicly-visible repository. It must never contain proprietary or confidential information from any employer, past or present. When generating, editing, or copying content into this repo, refuse to include:

- Source code, configs, or documentation from internal repositories
- Secrets, credentials, tokens, API keys, or private SSH/GPG material
- Internal hostnames, URLs, network topology, or infrastructure details
- Names of internal tools, services, systems, or codenames
- Internal repository paths, build targets, or directory layouts
- Project codenames, team names, or org structure
- Coworker names, employee usernames, or internal contact info
- Customer, employee, or business data of any kind

If a task would require committing any of the above, stop and warn the user before writing anything to disk. For machine- or work-specific content that legitimately needs to exist locally, use the per-machine override files (`~/.config/dotfiles/`, `~/.my_*`) or untracked agent instructions (`CLAUDE.local.md` for Claude Code or `~/.codex/AGENTS.md` for Codex) — never the tracked repo.

### Not in scope

The rules above cover *work-internal* content. Public, third-party, and standard
conventions are not confidentiality leaks and don't need to be flagged:

- Standard third-party tool conventions: `~/.local/bin/env` (uv), `~/.cargo/env`
  (Rust), `~/.npmrc`, `~/.gnupg/`, etc.
- Standard XDG / cross-platform paths: `$XDG_CONFIG_HOME`, `~/.config/`,
  `~/.local/share/`, `~/Library/Application Support/`.
- Names of public software / OSS projects depended on (vim, tmux, zsh, fzf,
  uv, podman, etc.).
- Generic Unix paths: `/etc/profile`, `/usr/local/`, `/var/log/`, etc.

When in doubt: would a stranger on the internet recognize this as a standard
pattern, or as a private detail? If the former, it's fine.

### Enforcement

Before writing any file, staging changes, or creating a commit in this repo, audit the diff against the rules above. If anything matches — even ambiguously — you must:

1. **Stop.** Do not write, stage, or commit.
2. **Show the exact violation.** Quote the offending lines with file path and line number, and name which category they fall under.
3. **Wait for explicit permission.** Do not proceed on implicit consent or general task approval. The user must explicitly say to include the flagged content.

This check applies to every write, not just commits — content can leak through `Write`, `Edit`, generated scripts, comments, commit messages, and PR descriptions alike. Err on the side of flagging: a false positive costs a sentence; a false negative is unrecoverable once pushed.

## Commands

```bash
# Install/bootstrap (symlinks configs, sets up vim plugins, configures git author)
./bootstrap.py              # --dry-run and --verbose supported

# Lint all shell and Python files
python3 lint_all.py         # requires: shellcheck, uv (for ruff + ty)

# Run unit tests + Docker integration tests
python3 run_tests.py
```

## Workflow

- **Always run `python3 lint_all.py` after finishing a change and before every commit.** Do not commit if lint fails. (`lint_all.py` discovers files itself — no need to track which paths it covers.)
- Run `python3 run_tests.py` after changes to `bootstrap.py`, `_pydotlib/`, or a `bin/` script with a `--run-tests` self-test.
- On macOS, include `--native` to run host-level smoke tests: `python3 run_tests.py --native`. This exercises macOS-specific shell init, platform detection, and symlink verification against your live setup.
- If your environment routes external HTTP through a forward proxy, set `HTTP_PROXY` and `HTTPS_PROXY` in a per-machine override (e.g., `~/.config/dotfiles/my_shell_profile.sh`) before running `lint_all.py` or `bootstrap.py`. `uv` and `pip` honor those env vars; without them, package fetches will fail with DNS errors.

## Architecture

### Shell Configuration Loading

Supports **zsh** (primary) and **bash**. Shared vendor-neutral modules live in `shell_profile/`; zsh-specific config in `zsh_files/`.

**Zsh:** `.zshenv` (sets `S_DOTFILE_ROOT`, loads `paths.sh`, `env.sh`) → `.zshrc` (loads `xdg.sh`, all `shell_profile/*.sh`, all `zsh_files/*.zsh`, then p10k/fzf/iterm2)

**Bash:** `.bash_profile` (sources `.bashrc`) → `.bashrc` (loads all `shell_profile/*.sh`)

### Key Directories

- **`shell_profile/`** — Vendor-neutral modules shared by bash and zsh: `paths.sh`, `env.sh`, `functions.sh`, `aliases.sh`, `xdg.sh`
- **`zsh_files/`** — Zsh-only config (symlinked to `~/.zsh/`): keybindings, zsh functions
- **`bin/`** — Custom scripts on `$PATH` via `shell_profile/paths.sh`
- **`githooks/`** — Git hooks (pre-commit, commit-msg, pre-push) that run the leak guard; bootstrap enables them via `core.hooksPath`. Also holds the shared `denylist`.
- **`settings/`** — Editor/tool configs (nvim, VSCode, Ghostty, Wezterm, clang-format)
- **`_pydotlib/`** — Python utility library for repo scripts (top-level `bootstrap.py`, `lint_all.py`, `run_tests.py`, and `tools/`). `bin/` scripts may import it freely (see *`bin/` script policy* below).
- **`.vim/`** — Vim configs (colorschemes, ftplugins, spell files, native packages)
- **`tools/`** — Post-bootstrap install scripts for external dependencies (Nerd Fonts, uv, p10k, VS Code)
- **`tests/docker/`** — Container-based integration tests exercising `bootstrap.py` on debian/ubuntu/fedora. `Dockerfile.<flavor>` per distro; post-bootstrap verification lives in `_pydotlib/integration_checks.py`. See *Integration test policy* below.
- **`vendor/`** — Vendored third-party shell integrations (iterm2, bash, zsh completions); do not edit
- **`fonts/`** — Local font files installed by `tools/install_nerd_fonts.sh`

### Bootstrap System

`bootstrap.py` uses `safe_symlink()` for most files in `$HOME` and `~/.config/`. Three files are local stubs. `~/.gitconfig` includes the repo `.gitconfig`, and `~/.bashrc` and `~/.zshrc` source the corresponding shared files. Keep the end-of-config sentinels in the tracked files. Local stubs can have installer additions after the source line. The repo root is identified by `.__dotfiles_root__`. Configs use `S_DOTFILE_ROOT` (default `~/.dotfiles`) to locate it.

### Per-Machine Overrides

Not checked in. Loaded automatically at shell startup:
- `~/.config/dotfiles/my_shell_profile.sh` or `~/.my_shell_profile.sh` — post-load, both shells
- `~/.config/dotfiles/0_my_shell_profile.sh` or `~/.0_my_shell_profile.sh` — pre-load, both shells
- `~/.config/dotfiles/my_bashrc.sh` or `~/.my_bashrc.sh` — bash-specific post-load
- `~/.config/dotfiles/my_zshrc.sh` or `~/.my_zshrc.sh` — zsh-specific post-load

Git reads `~/.gitconfig` itself (not at shell startup): a local stub that includes the repo `.gitconfig` and holds machine-specific git author name/email plus anything tools write via `git config --global`.

### Platform Detection

`shell_profile/functions.sh`:`detect_os()` sets `DOT_OS` (macos/linux/unknown), `DOT_DIST` (ubuntu/debian/redhat/fedora/darwin), and `DOT_ARCH`. Predicate helpers: `is_osx`, `is_linux`, `is_wsl`, etc.

**Supported platforms.** This repo targets recent versions of macOS, Windows (via WSL), and the Linux distros Red Hat / Fedora / Debian / Ubuntu. Don't add branches for distros outside that list (Arch, openSUSE, Alpine for runtime use, etc.) — file a TODO instead. Also skip platforms where a feature doesn't make sense (e.g., installing VS Code under WSL — users install it on the Windows side and connect via Remote).

## Policies

### `bin/` script policy

Scripts in `bin/` ship and run as part of this repo, so they may freely depend on
`_pydotlib/` (shared logging via `cli.py`, `colors`, `git`, etc.). There is **no
copy-one-file-out portability requirement** — if you ever want a script to live outside
the repo, extract it and its dependencies by hand.

Two shapes, both with the executable entrypoint in `bin/`:

- **Self-contained** — the whole script is one `bin/` file. Best for simple or one-off
  tools. Short commands may be POSIX sh; reach for Python once the logic is non-trivial.
- **Module-backed** — non-trivial logic lives in a `_pydotlib/<name>.py` module (imported
  via the `_pydotlib.` package, unit-tested by normal `import`) behind a thin executable
  wrapper in `bin/` that resolves the repo root, adds it to `sys.path`, and calls in. Use
  this when the logic is non-trivial, shared across commands, or you want the
  implementation hidden (non-executable, off `$PATH`) and unit-tested. A family of
  commands (e.g. `ccopy`/`cpaste`) can share one module via several wrappers.

Start self-contained; promote to module-backed when the logic grows or a second command
needs it. Cross-cutting helpers (logging, colors, git) belong in `_pydotlib/`. Python uses
the standard library only — no `pip` deps.

Naming and form:

- **No file suffixes** (`.py`, `.sh`) on entrypoints — invoke as `weather`, not
  `weather.py`; use a shebang. (Library modules under `_pydotlib/` keep their `.py`.)
- **Kebab-case** filenames (`next-meeting`, not `next_meeting` or `nextMeeting`).
- **Always `chmod +x`** entrypoints — directly executable from `$PATH`. Modules under
  `_pydotlib/` stay non-executable.

Self-tests: a self-contained Python `bin/` script exposes its unit tests via a
`--run-tests` hook in its `__main__` block (`sys.argv.remove("--run-tests"); unittest.main()`),
with the `TestCase` classes in the same file. `run_tests.py` auto-discovers any `bin/`
script containing that marker and runs its suite in a subprocess — no hardcoded list, no
registration. (Module-backed scripts test the `_pydotlib/<name>.py` module the normal way,
via `_pydotlib/tests/test_<name>.py`.)

### Integration test policy

Container integration tests live in `tests/docker/` plus
`_pydotlib/integration_checks.py`. The runner (`run_tests.py`) builds one
container per `tests/docker/Dockerfile.<flavor>`, execs `bootstrap.py`
inside it, then runs the Python check suite from
`integration_checks.BOOTSTRAP_CHECKS`.

Rules for `_pydotlib/integration_checks.py`:

- **Must NOT import from `_pydotlib.bootstrap`** (or any other module the
  tests are validating). It only observes container state via a provided
  `exec_fn` plus stdlib types. The reason: checks must reflect what an
  external observer sees, not what the implementation thinks it did.
- **Each check is a pure function `(exec_fn: ExecFn) -> CheckResult`.**
  Use the `check_symlink` / `check_dir_exists` / `check_file_contains`
  helpers as templates when adding new ones. A check returns a
  `CheckResult` with a descriptive `name` and (on failure) a `detail`
  string showing expected vs. actual.
- **Register new checks in `BOOTSTRAP_CHECKS`** — that's the canonical
  post-bootstrap suite the runner iterates.
- **Add unit tests in `_pydotlib/tests/test_integration_checks.py`** for
  every new check function. Mock `exec_fn` with `MagicMock` returning
  crafted `subprocess.CompletedProcess` values; cover the pass path and
  each distinct failure path.

Rules for `tests/docker/`:

- One `Dockerfile.<flavor>` per distro, flat in `tests/docker/`. No
  per-target subdirectory. Container user is `testuser`; repo is
  read-only mounted at `/home/testuser/.dotfiles`.
- New distros: drop in `Dockerfile.<name>` and the runner picks it up
  automatically via `discover_flavors()`. Match the existing
  Dockerfiles' shape (install `git python3`, create `testuser`,
  `USER testuser`, `WORKDIR /home/testuser`).

### Leak guard

This repo is public, so git hooks block leaks before they leave the machine. `_pydotlib/leak_guard.py` holds the logic; `githooks/` wraps it.

- **Blocks:** added lines, added file names and commit messages that match a secret pattern, a `/home/<user>` or `/Users/<user>` path, or a denylist entry. Pre-push rescans every outgoing commit, annotated tag message and tagged blob. Pre-commit also rejects lines below the end-of-config sentinel in the shell rc files.
- **Commit messages:** commit-msg skips git's comment lines (`core.commentString`/`core.commentChar`); pre-push scans the final message, so a kept `#` line is caught there.
- **Not scanned:** commit identity (author, committer) and ref names.
- **Shared denylist:** `githooks/denylist`, tracked. It may only hold widely public terms (such as public employer domains), never private ones. Its own entries don't apply to it; every other rule does.
- **Personal denylist:** `$XDG_CONFIG_HOME/dotfiles/commit-denylist` (usually `~/.config/dotfiles/commit-denylist`), untracked and per machine. Bootstrap writes a commented template. A missing or empty file is only a warning.
- **Fail closed:** a parse error, a malformed denylist entry, an unscannable pushed object (such as a tree) or a crash blocks and names `--no-verify`.
- **First push:** to a remote with no remote-tracking refs, pre-push scans the full history. That's slow and may hit old content; use `--no-verify` deliberately, or push from a clone that already tracks the remote.
- **Bypass:** append `leak-guard: allow` to a line to exempt it from the pattern and denylist rules (not the end-of-config sentinel check). Use `--no-verify` for a deliberate exception.
- **Commands:** `leak-guard scan [PATH...]` scans whole files (default: every tracked file). `leak-guard status` shows whether the hooks are on and which denylists loaded.
- **Enabling:** bootstrap sets `core.hooksPath=githooks` in this repo and leaves any other existing value alone. Re-run it on each machine.

### Migration / backwards-compat policy

**Bootstrap adds and overwrites-with-backup (`.ORIGINAL` suffix); never deletes or moves user data.** Cleanup is opt-in via `bin/dotfiles-cleanup`.

When moving where bootstrap puts a generated artifact (e.g. `~/.vim/plugged/` → `$XDG_DATA_HOME/vim/plugged/`):

1. Add the new code path; stop referencing the old one. Don't touch old data on disk.
2. If bootstrap can detect an old artifact at the prior path, log one line naming the new location and noting the old is safe to remove.
3. Add a `CHANGELOG.md` entry (format below).
4. Add a stanza to `bin/dotfiles-cleanup` for the orphaned path.
5. Add a pre-bootstrap seed step in `run_tests.py` that recreates the old layout, and assert bootstrap completes cleanly. Same suite covers idempotency: run bootstrap twice from clean → second run is no-op-or-quiet.

Any change a user with an existing install would notice → `CHANGELOG.md` entry.

### `CHANGELOG.md`

Reverse-chronological, one entry per noticeable change. Format:

```
## YYYY-MM-DD
- **Moved** old/path → new/path. Old location orphaned; `bin/dotfiles-cleanup` removes it.
- **Added** new/path. No action needed.
- **Removed** support for X. Safe to `rm path/to/x` locally.
```

### Top-level docs

- `README.md` — public-facing setup/forking guide; don't duplicate setup steps from AGENTS.md here.
- `NOTES.md` — personal scratch notes; don't reorganize without asking.
- `TODO.md` — personal backlog; confirm before checking off items unless the user explicitly tasked you with addressing a TODO.

## Conventions

- New shell scripts: generate from `bin/mksh <name>` (POSIX sh skeleton with `set -eu` and pipefail).
- `.bashrc` and `.zshrc` have an end-of-config sentinel line; never add content below it (lint enforces this).
- Vim/Neovim share `settings/nvim/init.vim`, symlinked to both `~/.vimrc` and `~/.config/nvim/init.vim`.
