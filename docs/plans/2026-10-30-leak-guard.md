# Leak Guard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use 10x-engineer:subagent-driven-development (recommended) or 10x-engineer:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Block commits and pushes from this public repo when added content (or a commit message) contains secrets, credential paths, home paths, widely public employer domains, personal denylist terms, or lines below the rc-file end-of-config sentinel.

**Architecture:** Pure scanning logic in `_pydotlib/leak_guard.py` (rules, denylist parsing, diff parsing, matching), git plumbing and a CLI in the same module behind thin wrappers `bin/leak-guard` and `githooks/{pre-commit,commit-msg,pre-push}`. A shared tracked denylist lives at `githooks/denylist`; a personal untracked one at `$XDG_CONFIG_HOME/dotfiles/commit-denylist`. Bootstrap points `core.hooksPath` at `githooks` and seeds the personal denylist template. The sentinel check moves from `lint_all.py` to `_pydotlib/sentinel.py` so lint and the guard share it.

**Tech Stack:** Python 3 stdlib (`re`, `subprocess`, `argparse`, `dataclasses`, `pathlib`), git CLI, `unittest`.

**Spec:** `docs/plans/2026-10-28-leak-guard-design.md`

## Global Constraints

- Public repo: no internal tool names, hostnames, or paths anywhere except the four owner-approved employer domains, which appear only in `githooks/denylist` and the guard's own test file (both in `PATH_ALLOWLIST`). The controller supplies them in the Task 3 dispatch; they are deliberately not written in this plan. Read every added line of `git diff --cached` before each commit.
- Python stdlib only; type hints in the repo style; `_pydotlib/` modules non-executable; `bin/` and `githooks/` entrypoints executable, no extension, python shebang.
- Commits: author = configured identity only; no Co-Authored-By or AI attribution; stage explicit paths; never `git commit -a`.
- Every git subprocess in tests runs in a temp repo with `HOME=<tmp>`, `XDG_CONFIG_HOME` unset, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, and `user.name`/`user.email` set locally in the temp repo.
- Every rule match blocks (exit 1). A missing personal denylist warns and continues. Any unexpected exception blocks with a message naming the `--no-verify` bypass (fail closed).
- Agent shell gotchas for implementers: zsh with `noclobber` (use `>|`), `mv`/`rm` aliased interactive (`command mv -f`/`command rm -rf`), `XDG_CONFIG_HOME` exported to the real home, no word splitting of unquoted `$var`, and a heredoc ends an `&&` chain.

## Review Focus

1. Diff entries for binary files, deletions (`+++ /dev/null`), renames, and `\ No newline at end of file` lines: parsed without crashing or false hits (test in Task 2).
2. Non-UTF-8 bytes in staged content or commit messages: decoded with `errors="replace"`, never a crash (test in Task 3).
3. Pre-push with a new remote branch, an existing branch, and a branch deletion; a line added then removed inside the range is still caught (test in Task 3).
4. `commit-msg`: git comment lines (`#...`) and the scissors section are ignored; real message lines are scanned (test in Task 3).
5. Hooks resolve the repo from their own path, not `S_DOTFILE_ROOT` (which may point at a different checkout) (test in Task 3).

---

### Task 1: Shared sentinel helper

**Files:**
- Create: `_pydotlib/sentinel.py`
- Modify: `lint_all.py` (import the constants/helper; keep `check_sentinel_is_last(file_path, sentinel)` as a thin file-reading wrapper so existing callers and tests keep working)
- Test: `_pydotlib/tests/test_sentinel.py`

**Interfaces:**
- Produces:
  - `END_OF_CONFIG_SENTINEL: str` (moved verbatim from `lint_all.py`)
  - `END_OF_CONFIG_FILES: list[str]` = `[".bashrc", ".zshrc"]`
  - `lines_after_sentinel(text: str, sentinel: str = END_OF_CONFIG_SENTINEL) -> list[tuple[int, str]]`: 1-based line numbers of non-empty lines after the LAST sentinel line; `[(0, "sentinel not found: ...")]` when absent (same contract as today's `check_sentinel_is_last`).

- [ ] **Step 1: Failing tests** `test_sentinel.py`: clean file → `[]`; content after sentinel → `[(n, text)]` with correct 1-based n; blank lines after sentinel ignored; missing sentinel → one `(0, ...)` entry; multiple sentinel lines use the last.
- [ ] **Step 2: Run** `python3 -m unittest _pydotlib.tests.test_sentinel -v` → FAIL (module missing).
- [ ] **Step 3: Implement** `_pydotlib/sentinel.py`; make `lint_all.check_sentinel_is_last` read the file and delegate; `lint_all` imports the constants from `_pydotlib.sentinel`.
- [ ] **Step 4: Run** `python3 -m unittest _pydotlib.tests.test_sentinel _pydotlib.tests.test_lint_all -v`, then `python3 lint_all.py` and `python3 run_tests.py --no-docker` → all pass.
- [ ] **Step 5: Commit** `_pydotlib/sentinel.py _pydotlib/tests/test_sentinel.py lint_all.py` — "share the end-of-config sentinel check between lint and other tools".

---

### Task 2: Scanning core (pure functions)

**Files:**
- Create: `_pydotlib/leak_guard.py` (pure part only in this task)
- Test: `_pydotlib/tests/test_leak_guard.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Rule: name: str; pattern: re.Pattern[str]; hint: str`
  - `@dataclass(frozen=True) class Hit: path: str; line: int; rule: str; text: str; hint: str`
  - `ALLOW_MARKER = "leak-guard: allow"`
  - `PATH_ALLOWLIST: frozenset[str]` = `{"_pydotlib/tests/test_leak_guard.py", "githooks/denylist"}` (repo-relative)
  - `HOME_NAME_ALLOWLIST: frozenset[str]` = `{"testuser", "user", "username", "runner", "Shared", "linuxbrew"}`
  - `BUILTIN_RULES: tuple[Rule, ...]` with names exactly: `private-key` (`-----BEGIN [A-Z ]*PRIVATE KEY-----`), `github-token` (`\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,})\b`), `aws-access-key` (`\bAKIA[0-9A-Z]{16}\b`), `slack-token` (`\bxox[abprs]-[A-Za-z0-9-]{10,}`), `credential-path` (`/var/[^/\s]+/credentials/`), `home-path` (`(?:/home|/Users)/([A-Za-z0-9._-]+)/`, a hit only when the captured name is not in `HOME_NAME_ALLOWLIST`). Hints: secrets → "remove the secret and rotate it"; paths/domains → "move machine-specific config to ~/.gitconfig or ~/.config/dotfiles/my_*.sh".
  - `class DenylistError(Exception)` (carries file and line number in its message)
  - `parse_denylist(text: str, source: str) -> list[Rule]`: one entry per line; blank lines and lines starting with `#` ignored; a trailing ` #...` comment (whitespace then `#`) stripped; `re:<regex>` compiles case-insensitively; anything else is a case-insensitive literal substring (`re.escape`). Rule name `denylist:<source>:<lineno>`. Malformed regex → `DenylistError`.
  - `@dataclass(frozen=True) class AddedLine: path: str; line: int; text: str`
  - `parse_added_lines(diff_text: str) -> list[AddedLine]`: from `git diff`/`git log -p` output with `-U0`; tracks the file from `+++ b/<path>` (skips `+++ /dev/null`), new-side line numbers from `@@ -a,b +c,d @@`, yields only `+` content lines (not `+++`), skips `Binary files ... differ` and `\ No newline at end of file`.
  - `scan_lines(lines: Iterable[AddedLine], rules: Sequence[Rule]) -> list[Hit]`: skips paths in `PATH_ALLOWLIST` and lines containing `ALLOW_MARKER`; applies every rule (home-path with the allowlist logic); case-insensitive matching for denylist rules (built-ins as specified).

- [ ] **Step 1: Failing tests** (fixture secrets built by string concatenation, e.g. `"gh" + "p_" + "a"*36`, so the test file never contains a literal token):
  - each built-in rule: one matching line → one `Hit` with the exact rule name; one near-miss line → no hit (e.g. `ghp_short`, `/home/testuser/x`, `/home/user/x`, `-----BEGIN PUBLIC KEY-----`).
  - `parse_denylist`: comments, blank lines, trailing comment stripped, literal is case-insensitive (`Example.Corp` matches `example.corp`), `re:` regex works, malformed `re:(` raises `DenylistError` naming source and line.
  - `parse_added_lines`: two files, correct new-side line numbers across two hunks, deletion-only file yields nothing, binary marker skipped, `\ No newline` skipped, rename (`+++ b/new/path`) uses the new path.
  - `scan_lines`: allow marker exempts the line; `PATH_ALLOWLIST` path exempt; multiple hits on one line reported per rule.
- [ ] **Step 2: Run** `python3 -m unittest _pydotlib.tests.test_leak_guard -v` → FAIL.
- [ ] **Step 3: Implement** the interfaces above.
- [ ] **Step 4: Run** the tests → PASS; `python3 lint_all.py` passes.
- [ ] **Step 5: Commit** `_pydotlib/leak_guard.py _pydotlib/tests/test_leak_guard.py` — "add leak-guard scanning rules and diff parsing".

---

### Task 3: Hook modes, CLI, wrappers, shared denylist

**Files:**
- Modify: `_pydotlib/leak_guard.py` (git plumbing + CLI)
- Create: `bin/leak-guard`, `githooks/pre-commit`, `githooks/commit-msg`, `githooks/pre-push`, `githooks/denylist`
- Modify: `lint_all.py` (lint `githooks/` Python entrypoints as required, like `bin/`)
- Test: `_pydotlib/tests/test_leak_guard.py` (temp git repos)

**Interfaces:**
- Consumes: Task 1 `lines_after_sentinel`, `END_OF_CONFIG_FILES`; Task 2 everything.
- Produces:
  - `load_rules(repo_root: Path, personal_path: Path) -> tuple[list[Rule], list[str]]`: built-ins + `githooks/denylist` + personal list; returns warnings (e.g. personal list missing: "personal denylist not found at <path>; run bootstrap.py to create it").
  - `default_personal_denylist() -> Path`: `xdg_config_dir() / "dotfiles" / "commit-denylist"` (reuse `_pydotlib.xdg`).
  - `staged_added_lines(repo_root: Path) -> list[AddedLine]`: `git diff --cached -U0 --no-color --no-ext-diff --text`, decoded `errors="replace"`.
  - `staged_sentinel_hits(repo_root: Path) -> list[Hit]`: for each of `END_OF_CONFIG_FILES` that is staged, `git show :<path>` → `lines_after_sentinel` → `Hit(rule="end-of-config-sentinel", ...)`.
  - `message_lines(text: str, source: str) -> list[AddedLine]`: message lines excluding git comment lines (`#...`) and everything from the `# ------------------------ >8 ------------------------` scissors line on; `path=source`.
  - `pushed_added_lines(repo_root: Path, ref_lines: Iterable[str]) -> list[AddedLine]`: parse `<local ref> <local sha> <remote ref> <remote sha>` lines; skip deletions (local sha all zeros); range `remote_sha..local_sha` when remote sha is non-zero, else `local_sha --not --remotes`; per-commit `git log -p -U0 --no-color --text --format=%x00COMMIT %H%n%B%x00` (or equivalent) so both diffs and commit messages are scanned; path for message lines `commit:<sha7>`.
  - `main(argv: list[str]) -> int` with subcommands:
    - `hook pre-commit` → staged lines + sentinel hits
    - `hook commit-msg <file>` → `message_lines`
    - `hook pre-push <remote> [url]` → refs from stdin
    - `scan [PATH...]` → whole files (default `git ls-files`), every line as an `AddedLine`
    - `status` → prints whether `core.hooksPath` is `githooks`, which denylists loaded (with rule counts), and warnings; exit 0
  - Output on hits (stderr): one line per hit `path:line: [rule] text` (text truncated to 160 chars), then `fix: <hint>` lines (deduplicated) and `bypass (deliberate exceptions only): git commit --no-verify / git push --no-verify`. Exit 1 on hits or `DenylistError`; 0 otherwise. Warnings go to stderr and don't change the exit code.
  - Fail closed: `main` wraps dispatch in `except Exception` → message naming `--no-verify`, exit 1.
- Wrappers: `githooks/*` resolve the repo root from `Path(__file__).resolve().parent.parent` (NOT `S_DOTFILE_ROOT`), insert it in `sys.path`, call `leak_guard.main(["hook", "<name>", *sys.argv[1:]])`; `bin/leak-guard` follows the `bin/ccopy` pattern. All executable, python shebang `#!/usr/bin/env python3`, no extension.
- `githooks/denylist` content, exactly:
  ```
  # Shared leak-guard denylist (tracked). Only widely public terms belong here;
  # private terms go in the untracked personal denylist
  # ($XDG_CONFIG_HOME/dotfiles/commit-denylist). Matching a parent domain also
  # covers its subdomains.
  <the four owner-approved domains, one per line, from the Task 3 dispatch>
  ```

- [ ] **Step 1: Failing tests** using a temp git repo fixture (hermetic env per Global Constraints) that copies nothing from the real repo except what each test writes:
  - pre-commit: staged home path → exit 1 and `[home-path]` in stderr; clean change → exit 0; deleting a bad line → exit 0; staged `.bashrc` with a line after the sentinel → `[end-of-config-sentinel]`; non-UTF-8 bytes staged → no crash.
  - commit-msg: message containing a shared-denylist domain → exit 1; same term only in a `#` comment line → exit 0.
  - pre-push: new branch with a bad commit → exit 1; bad line added then removed in two commits → still exit 1; deletion line (`(delete) 000… refs/heads/x <sha>`) → exit 0; bad commit message → exit 1.
  - missing personal denylist → warning in stderr, exit code determined by hits only.
  - malformed personal `re:(` → exit 1 naming the file and line.
  - fail closed: patch an internal function to raise → exit 1 and `--no-verify` in stderr.
  - `status` prints the hooks path state and rule counts.
  - wrapper resolution: run `githooks/pre-commit` from the temp repo with `S_DOTFILE_ROOT=/nonexistent` → still imports the module (via its own path).
- [ ] **Step 2: Run** `python3 -m unittest _pydotlib.tests.test_leak_guard -v` → new tests FAIL.
- [ ] **Step 3: Implement** the plumbing, CLI, wrappers, denylist, and add `githooks` to `lint_all.py`'s required Python script discovery (same treatment as `bin/` Python scripts).
- [ ] **Step 4: Run** tests → PASS; `python3 lint_all.py`; `python3 run_tests.py --no-docker`.
- [ ] **Step 5: Commit** `_pydotlib/leak_guard.py _pydotlib/tests/test_leak_guard.py bin/leak-guard githooks/pre-commit githooks/commit-msg githooks/pre-push githooks/denylist lint_all.py` — "add leak-guard git hooks and CLI".

---

### Task 4: Bootstrap integration

**Files:**
- Modify: `_pydotlib/bootstrap.py` (new `configure_leak_guard`), `bootstrap.py` (call it after `configure_vcs_author`)
- Modify: `_pydotlib/integration_checks.py` (+ tests)
- Test: `_pydotlib/tests/test_bootstrap.py`, `_pydotlib/tests/test_integration_checks.py`

**Interfaces:**
- Produces:
  - `DENYLIST_TEMPLATE: str` — self-explanatory, generic examples only: what the file is for; untracked and per-machine; every match blocks commits and pushes in the dotfiles repo; format (literal case-insensitive substring, `re:` regex, `#` comments); generic examples (`example-codename`, `re:corp-host[0-9]+`) commented out; test an entry with `leak-guard scan <file>`; deliberate exceptions via `--no-verify`.
  - `configure_leak_guard(repo_root: Path, denylist_path: Path, dry_run: bool = False) -> None`:
    1. If `repo_root/.git` exists (dir or gitfile): read `git -C repo_root config --local --get core.hooksPath`; if unset → set to `githooks`; if `githooks` → debug "already enabled"; otherwise warn naming the existing value and leave it.
    2. If `denylist_path` is missing → write `DENYLIST_TEMPLATE` (create parent dirs); never overwrite.
    3. Honor `dry_run` (log only). Any `OSError`/`subprocess` failure (no `.git`, read-only mount) logs a warning; never raises, never fails bootstrap.
- `bootstrap.py`: call `configure_leak_guard(dotfiles_root, xdg_config_dir() / "dotfiles" / "commit-denylist", dry_run=args.dry_run)` after the identity step.
- `integration_checks.py`: `BOOTSTRAP_CHECKS` gains `check_file_contains(f"{_HOME}/.config/dotfiles/commit-denylist", "leak-guard")`; `build_native_checks` gains the same for `{home}`.

- [ ] **Step 1: Failing tests** (`TestConfigureLeakGuard`, hermetic git env in a temp repo): sets `core.hooksPath=githooks` when unset; idempotent; leaves a foreign value and warns; no `.git` → no error, template still written; template written only when missing (existing file byte-identical after); dry-run writes nothing and changes no config; template contains "leak-guard", `re:`, `--no-verify`, and no real names. Integration-check tests: the new check is registered in both lists and fails when the file lacks the marker.
- [ ] **Step 2: Run** the focused tests → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python3 run_tests.py --no-docker`, `python3 lint_all.py` → pass.
- [ ] **Step 5: Commit** `_pydotlib/bootstrap.py bootstrap.py _pydotlib/integration_checks.py _pydotlib/tests/test_bootstrap.py _pydotlib/tests/test_integration_checks.py` — "enable the leak guard and seed the personal denylist from bootstrap".

---

### Task 5: Docs

**Files:** `AGENTS.md`, `README.md`, `CHANGELOG.md`

- [ ] **Step 1:** `AGENTS.md`: add `githooks/` to Key Directories ("git hooks enabled by bootstrap via `core.hooksPath`; run the leak guard"); add a short "Leak guard" note under Policies: what it blocks, where the two denylists live, that tracked lists may only name widely public terms, how to bypass deliberately, and `leak-guard scan`/`status`.
- [ ] **Step 2:** `README.md`: one line under setup noting bootstrap enables the leak guard and where to add private terms.
- [ ] **Step 3:** `CHANGELOG.md`: new `## 2026-10-30` bullet (section exists; add at top): **Added** leak guard; re-run `bootstrap.py` to enable it; add private terms to `~/.config/dotfiles/commit-denylist`.
- [ ] **Step 4:** Read every added line (no internal names); `python3 lint_all.py`.
- [ ] **Step 5: Commit** `AGENTS.md README.md CHANGELOG.md` — "document the leak guard".

---

### Task 6: Rollout on this devserver (owner-assisted; controller, not a subagent)

- [ ] Run `configure_leak_guard` for `~/.dotfiles` (or `bootstrap.py` steps), confirm `git config --local --get core.hooksPath` = `githooks` and the template exists.
- [ ] With the owner: add private terms to the personal denylist (local file only), including internal tool names that leaked or nearly leaked this session.
- [ ] `leak-guard status`; `leak-guard scan` over the repo (expect zero hits, or triage).
- [ ] Prove it blocks: stage a scratch file containing a home path → commit is refused; unstage and delete it.
- [ ] Owner pushes; CI runs the container checks.
