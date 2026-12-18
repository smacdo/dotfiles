"""Leak guard: a pure scanning core (rules, denylist and diff parsing, line scanning), then the
git plumbing and CLI behind bin/leak-guard and the githooks/ wrappers."""

from __future__ import annotations

import argparse
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from _pydotlib.sentinel import END_OF_CONFIG_FILES, lines_after_sentinel
from _pydotlib.xdg import xdg_config_dir

ALLOW_MARKER = "leak-guard: allow"
SHARED_DENYLIST = "githooks/denylist"
# Path -> the one rule source that doesn't apply to it: the shared denylist can't match itself,
# but every other rule still covers it.
PATH_ALLOWLIST: Mapping[str, str] = MappingProxyType({SHARED_DENYLIST: SHARED_DENYLIST})
HOME_NAME_ALLOWLIST: frozenset[str] = frozenset({"testuser", "user", "username", "runner", "Shared", "linuxbrew", "me", "example", "u"})

_SECRET_HINT = "remove the secret and rotate it"
_PATH_HINT = "move machine-specific config to ~/.gitconfig or ~/.config/dotfiles/my_*.sh"


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    hint: str
    # Matches whose first capture group is in this set are ignored.
    allowed_captures: frozenset[str] = field(default_factory=frozenset)
    # The denylist a rule came from; empty for built-in rules.
    source: str = ""


@dataclass(frozen=True)
class Hit:
    path: str
    line: int
    rule: str
    text: str
    hint: str


@dataclass(frozen=True)
class AddedLine:
    path: str
    line: int
    text: str


BUILTIN_RULES: tuple[Rule, ...] = (
    Rule("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----"), _SECRET_HINT),
    Rule("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,})\b"), _SECRET_HINT),
    Rule("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), _SECRET_HINT),
    Rule("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), _SECRET_HINT),
    Rule("credential-path", re.compile(r"/var/[^/\s<>]+/credentials/"), _PATH_HINT),
    Rule("home-path", re.compile(r"(?:(?<![\w.~-])|(?<=/mnt/[a-z])|(?<=/var)|(?<=/Data))(?:/home|/Users)/([A-Za-z0-9._-]+)"), _PATH_HINT, HOME_NAME_ALLOWLIST),
)


class DenylistError(Exception):
    """Raised for a malformed denylist entry; the message names the source and line."""


def parse_denylist(text: str, source: str) -> list[Rule]:
    """Parses denylist text into case-insensitive rules (`re:<regex>` or a literal substring)."""
    rules: list[Rule] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        entry = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
        if not entry or entry.startswith("#"):
            continue
        body = entry[3:] if entry.startswith("re:") else re.escape(entry)
        try:
            pattern = re.compile(body, re.IGNORECASE)
        except re.error as e:
            raise DenylistError(f"{source}:{lineno}: invalid regex {body!r}: {e}") from e
        if pattern.search("") is not None:
            raise DenylistError(f"{source}:{lineno}: pattern matches the empty string, so it would flag every line")
        hint = "move it to a local override, or edit the denylist if it's a false positive"
        rules.append(Rule(f"denylist:{source}:{lineno}", pattern, hint, source=source))
    return rules


_HUNK_RE = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_C_ESCAPES = {"t": 9, "n": 10, "r": 13, "a": 7, "b": 8, "f": 12, "v": 11, '"': 34, "\\": 92}


class DiffParseError(Exception):
    """Raised when a diff has added lines under a file header that can't be parsed."""


def _c_unquote(quoted: str) -> str:
    """Decodes a git C-style quoted path (including the surrounding double quotes)."""
    body = quoted[1:-1] if quoted.endswith('"') and len(quoted) >= 2 else quoted[1:]
    out = bytearray()
    i = 0
    while i < len(body):
        ch = body[i]
        if ch != "\\" or i + 1 >= len(body):
            out += ch.encode()
            i += 1
        elif body[i + 1] in "01234567":
            j = i + 1
            while j < min(i + 4, len(body)) and body[j] in "01234567":
                j += 1
            out.append(int(body[i + 1 : j], 8) & 0xFF)
            i = j
        else:
            esc = body[i + 1]
            out += bytes([_C_ESCAPES[esc]]) if esc in _C_ESCAPES else esc.encode()
            i += 2
    return out.decode("utf-8", errors="replace")


def _new_path(header: str) -> str | None:
    """Returns the repo-relative path from a `+++ ` line's target, or None if unparseable."""
    target = header.removesuffix("\t")
    if target.startswith('"'):
        target = _c_unquote(target)
    return target[2:] if target.startswith("b/") else None


def parse_added_lines(diff_text: str) -> list[AddedLine]:
    """Extracts added lines (with new-side line numbers) from `git diff`/`git log -p` -U0 output.

    A hunk ends once the line counts in its `@@` header are used up. Raises DiffParseError if a
    hunk adds lines under a `+++` header whose path can't be parsed, or if an unfinished hunk
    contains a line that isn't `+`, `-`, context, `\\`, or a new header.
    """
    out: list[AddedLine] = []
    path: str | None = None
    bad_header: str | None = None
    lineno = old_left = new_left = 0
    in_hunk = False
    for line in diff_text.split("\n"):
        line = line.removesuffix("\r")
        if line.startswith("diff --git "):
            path, bad_header, in_hunk = None, None, False
            continue
        m = _HUNK_RE.match(line)
        if in_hunk and m is None:
            kind = line[:1]
            if kind == "+":
                if path is not None:
                    out.append(AddedLine(path, lineno, line[1:]))
                lineno += 1
                new_left -= 1
            elif kind == "-":
                old_left -= 1
            elif kind in (" ", ""):  # context; empty under diff.suppressBlankEmpty
                lineno += 1
                old_left -= 1
                new_left -= 1
            elif kind != "\\":
                raise DiffParseError(f"unexpected line {line!r} inside a hunk of {path!r}")
            in_hunk = old_left > 0 or new_left > 0
        elif line.startswith("+++ "):
            in_hunk = False
            target = line[4:]
            path = _new_path(target)
            bad_header = target if path is None and target.removesuffix("\t") != "/dev/null" else None
        elif m is not None:
            old_left = 1 if m.group(1) is None else int(m.group(1))
            new_left = 1 if m.group(3) is None else int(m.group(3))
            if path is None and bad_header is not None and new_left != 0:
                raise DiffParseError(f"cannot parse file header {line!r} after '+++ {bad_header}'")
            in_hunk = path is not None
            lineno = int(m.group(2))
        else:
            in_hunk = False
    return out


def _rule_matches(rule: Rule, text: str) -> bool:
    if not rule.allowed_captures:
        return rule.pattern.search(text) is not None
    return any(m.group(1) not in rule.allowed_captures for m in rule.pattern.finditer(text))


def scan_lines(lines: Iterable[AddedLine], rules: Sequence[Rule]) -> list[Hit]:
    """Returns one Hit per matching rule per added line, skipping marked lines and PATH_ALLOWLIST pairs."""
    hits: list[Hit] = []
    for added in lines:
        if ALLOW_MARKER in added.text:
            continue
        exempt = PATH_ALLOWLIST.get(added.path)
        applicable = (r for r in rules if not (exempt and r.source == exempt))
        hits.extend(Hit(added.path, added.line, r.name, added.text, r.hint) for r in applicable if _rule_matches(r, added.text))
    return hits


# Git plumbing and CLI. Two repos are in play: the guard checkout (`guard_root`, where the module
# and the shared denylist live) and the repo being scanned (`repo_root`, the caller's checkout).

GUARD_ROOT = Path(__file__).resolve().parent.parent
SCISSORS_BODY = " ------------------------ >8 ------------------------"
# The characters git may pick for `core.commentChar=auto`.
GIT_AUTO_COMMENT_CHARS = "#;@!$%^&|:"
BYPASS = "bypass (deliberate exceptions only): git commit --no-verify / git push --no-verify"
SENTINEL_RULE = "end-of-config-sentinel"
HOOK_NAMES = ("pre-commit", "commit-msg", "pre-push")
# AddedLine.line for an added file's path, which is scanned like a line of content.
FILE_NAME_LINE = 0

_SENTINEL_HINT = "keep the end-of-config sentinel last; put additions above it or in ~/.config/dotfiles/my_*.sh"
_MAX_TEXT = 160
_BINARY_PROBE_BYTES = 8192
_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# Pinned so user config (diff.noprefix, diff.mnemonicPrefix, diff.renames, diff.interHunkContext,
# diff.ignoreSubmodules, textconv, external diff tools, color) can't change what git reports or the
# format parse_added_lines reads.
_DIFF_FLAGS = (
    "-U0",
    "--inter-hunk-context=0",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--text",
    "--no-renames",
    "--no-relative",
    "--submodule=short",
    "--ignore-submodules=none",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)


class GitError(Exception):
    """Raised when a git command exits non-zero."""


def _git(repo: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "-c", "core.quotePath=false", *args], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True, check=False
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"`git {' '.join(args)}` failed (exit {result.returncode}): {detail}")
    return result.stdout


def repo_toplevel(cwd: Path) -> Path:
    """Returns the top-level directory of the git checkout containing `cwd`."""
    return Path(os.fsdecode(_git(cwd, "rev-parse", "--show-toplevel").rstrip(b"\n")))


def default_personal_denylist() -> Path:
    """Returns the untracked per-machine denylist path."""
    return xdg_config_dir() / "dotfiles" / "commit-denylist"


def _read_denylist(path: Path, source: str) -> list[Rule]:
    """Parses a denylist file; raises FileNotFoundError if it's absent."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise DenylistError(f"{path}: not valid UTF-8: {e}") from e
    return parse_denylist(text, source)


def load_rules(guard_root: Path, personal_path: Path) -> tuple[list[Rule], list[str]]:
    """Returns built-in, shared (`<guard_root>/githooks/denylist`) and personal rules, plus warnings."""
    rules = list(BUILTIN_RULES)
    warnings: list[str] = []
    shared = guard_root / SHARED_DENYLIST
    try:
        rules += _read_denylist(shared, SHARED_DENYLIST)
    except FileNotFoundError:
        warnings.append(f"shared denylist not found at {shared}")
    try:
        personal = _read_denylist(personal_path, str(personal_path))
    except FileNotFoundError:
        warnings.append(f"personal denylist not found at {personal_path}; run bootstrap.py to create it")
    else:
        if not personal:
            warnings.append(f"personal denylist {personal_path} has no entries; add private terms to protect them")
        rules += personal
    return rules, warnings


def message_lines(text: str, source: str, comment_markers: Sequence[str] = ("#",)) -> list[AddedLine]:
    """Returns the commit message lines before the scissors line (`<marker>` + SCISSORS_BODY),
    minus comment lines (those starting with any of `comment_markers`).

    Under `-m`, `-F` or `--cleanup=verbatim|whitespace` git keeps comment lines; pre-push scans
    the final message, so it catches those.
    """
    markers = tuple(comment_markers)
    scissors = {m + SCISSORS_BODY for m in markers}
    out: list[AddedLine] = []
    for lineno, raw in enumerate(text.split("\n"), start=1):
        line = raw.removesuffix("\r")
        if line in scissors:
            break
        if not line.startswith(markers):
            out.append(AddedLine(source, lineno, line))
    return out


def _git_config(repo: Path, key: str) -> str | None:
    """Returns the value of `key` as git sees it from `repo`, or None if it's unset."""
    result = subprocess.run(["git", "config", "--get", key], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        raise GitError(f"`git config --get {key}` failed (exit {result.returncode}): {result.stderr.strip()}")
    return result.stdout.rstrip("\n")


def comment_markers(repo: Path) -> tuple[str, ...]:
    """Returns the prefixes git treats as commit message comments.

    Git reads core.commentChar and core.commentString as one setting, so the last one set wins.
    """
    key_re = r"^core\.comment(char|string)$"
    result = subprocess.run(
        ["git", "config", "-z", "--get-regexp", key_re], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False
    )
    if result.returncode not in (0, 1):
        raise GitError(f"`git config --get-regexp {key_re}` failed (exit {result.returncode}): {result.stderr.strip()}")
    entries = [e for e in result.stdout.split("\0") if e]
    value = entries[-1].partition("\n")[2] if entries else ""
    if not value:
        return ("#",)
    return tuple(GIT_AUTO_COMMENT_CHARS) if value == "auto" else (value,)


def _added_names(raw: bytes) -> list[AddedLine]:
    """Returns a FILE_NAME_LINE entry for each path in NUL-separated `--name-only -z` output."""
    names = (n.decode("utf-8", errors="replace") for n in raw.split(b"\0") if n)
    return [AddedLine(name, FILE_NAME_LINE, name) for name in names]


def staged_added_lines(repo_root: Path) -> list[AddedLine]:
    """Returns the paths of files the index adds and the lines it adds, relative to HEAD in `repo_root`."""
    names = _git(repo_root, "diff", "--cached", *_DIFF_FLAGS, "--name-only", "-z", "--diff-filter=A")
    raw = _git(repo_root, "diff", "--cached", *_DIFF_FLAGS)
    return _added_names(names) + parse_added_lines(raw.decode("utf-8", errors="replace"))


def staged_sentinel_hits(repo_root: Path) -> list[Hit]:
    """Returns a Hit for each line below the end-of-config sentinel in staged shell rc files."""
    raw = _git(repo_root, "diff", "--cached", "--name-only", "-z", "--no-renames", "--no-relative", "--diff-filter=d", "--", *END_OF_CONFIG_FILES)
    staged = {os.fsdecode(name) for name in raw.split(b"\0") if name}
    hits: list[Hit] = []
    for path in END_OF_CONFIG_FILES:
        if path in staged:
            text = _git(repo_root, "cat-file", "blob", f":{path}").decode("utf-8", errors="replace")
            hits.extend(Hit(path, lineno, SENTINEL_RULE, line, _SENTINEL_HINT) for lineno, line in lines_after_sentinel(text))
    return hits


def _has_commit(repo_root: Path, sha: str) -> bool:
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=repo_root, stdin=subprocess.DEVNULL, capture_output=True, check=False
    )
    return result.returncode == 0


def _log_added_lines(repo_root: Path, revs: Sequence[str]) -> list[AddedLine]:
    """Returns added file paths, added lines and message lines for each commit in `revs`."""
    # A per-run random tag keeps file content from forging commit boundaries.
    tag = f"leak-guard-{secrets.token_hex(8)}"
    start, end = f"\0{tag}-start ", f"\0{tag}-end\n"
    fmt = f"--format=%x00{tag}-start %H%n%B%x00{tag}-end"
    # Include edits made during a merge. Keep walking all parents so a
    # change introduced and reverted on a side branch is still scanned.
    log_flags = ("--root", "--diff-merges=first-parent", "--no-show-signature", *_DIFF_FLAGS)
    raw = _git(repo_root, "log", "-p", *log_flags, fmt, *revs, "--")
    names = _git(repo_root, "log", *log_flags, "--name-only", "-z", "--diff-filter=A", "--format=", *revs, "--")
    out = _added_names(names)
    for chunk in raw.decode("utf-8", errors="replace").split(start)[1:]:
        header, found, diff = chunk.partition(end)
        if not found:
            raise DiffParseError(f"git log output is missing a commit trailer near {chunk[:60]!r}")
        sha, _, body = header.partition("\n")
        source = f"commit:{sha[:7]}"
        out.extend(AddedLine(source, n, line.removesuffix("\r")) for n, line in enumerate(body.split("\n"), start=1) if line)
        out.extend(parse_added_lines(diff))
    return out


def _short_ref(ref: str) -> str:
    for prefix in ("refs/tags/", "refs/heads/", "refs/"):
        if ref.startswith(prefix):
            return ref[len(prefix) :]
    return ref


def _text_lines(source: str, data: bytes) -> list[AddedLine]:
    """Returns every line of `data` as an AddedLine, or nothing if it looks binary."""
    if b"\0" in data[:_BINARY_PROBE_BYTES]:
        return []
    text = data.decode("utf-8", errors="replace")
    return [AddedLine(source, n, line.removesuffix("\r")) for n, line in enumerate(text.split("\n"), start=1)]


def _peel_tags(repo_root: Path, sha: str, source: str) -> tuple[str, str, list[AddedLine]]:
    """Follows a (possibly nested) annotated tag; returns the final (sha, type) and the tag messages."""
    lines: list[AddedLine] = []
    kind = "tag"
    while kind == "tag":
        text = _git(repo_root, "cat-file", "tag", sha).decode("utf-8", errors="replace")
        header, _, message = text.partition("\n\n")
        fields = dict(h.split(" ", 1) for h in header.split("\n") if " " in h)
        sha, kind = fields["object"], fields["type"]
        lines.extend(AddedLine(source, n, line) for n, line in enumerate(message.split("\n"), start=1) if line)
    return sha, kind, lines


class UnscannableObjectError(Exception):
    """Raised when a push publishes an object type the guard can't scan."""


def pushed_added_lines(repo_root: Path, ref_lines: Iterable[str]) -> list[AddedLine]:
    """Returns added, commit message, tag message, and blob lines for everything a push would publish.

    `ref_lines` are pre-push stdin lines: `<local ref> <local sha> <remote ref> <remote sha>`.
    """
    out: list[AddedLine] = []
    for raw in ref_lines:
        fields = raw.split()
        if not fields:
            continue
        if len(fields) != 4 or not all(_SHA_RE.fullmatch(f) for f in (fields[1], fields[3])):
            raise ValueError(f"unexpected pre-push input line: {raw.rstrip()!r}")
        local_ref, local_sha, remote_sha = fields[0], fields[1], fields[3]
        if set(local_sha) == {"0"}:
            continue
        sha = local_sha
        kind = _git(repo_root, "cat-file", "-t", sha).decode().strip()
        if kind == "tag":
            sha, kind, tag_lines = _peel_tags(repo_root, sha, f"tag:{_short_ref(local_ref)}")
            out.extend(tag_lines)
        if kind == "blob":
            out.extend(_text_lines(f"blob:{sha[:7]}", _git(repo_root, "cat-file", "blob", sha)))
        elif kind == "tree":
            raise UnscannableObjectError(f"pushing a tree object ({local_ref}) isn't scanned; use --no-verify if intentional")
        elif kind != "commit":
            raise UnscannableObjectError(f"pushing a {kind} object ({local_ref}) isn't scanned; use --no-verify if intentional")
        elif set(remote_sha) != {"0"} and _has_commit(repo_root, remote_sha):
            out.extend(_log_added_lines(repo_root, [f"{remote_sha}..{sha}"]))
        else:
            out.extend(_log_added_lines(repo_root, [sha, "--not", "--remotes"]))
    return list(dict.fromkeys(out))


def _truncate(text: str) -> str:
    return text if len(text) <= _MAX_TEXT else text[: _MAX_TEXT - 3] + "..."


def _location(hit: Hit) -> str:
    # The sentinel check reports a missing sentinel as line 0 too; that one isn't a file name.
    return "(file name)" if hit.line == FILE_NAME_LINE and hit.rule != SENTINEL_RULE else str(hit.line)


def format_report(hits: Sequence[Hit]) -> list[str]:
    """Returns the report lines for `hits`: one per hit, then deduplicated fixes, then the bypass."""
    lines = [f"{h.path}:{_location(h)}: [{h.rule}] {_truncate(h.text)}" for h in hits]
    lines += [f"fix: {hint}" for hint in dict.fromkeys(h.hint for h in hits)]
    lines.append(BYPASS)
    return lines


def _err(message: str) -> None:
    print(message, file=sys.stderr)


def _report(hits: Sequence[Hit]) -> int:
    if not hits:
        return 0
    for line in format_report(hits):
        _err(line)
    return 1


def _scan(paths: Sequence[str], rules: Sequence[Rule]) -> int:
    if paths:
        missing = [p for p in paths if not (os.path.islink(p) or os.path.isfile(p))]
        if missing:
            _err(f"leak-guard: not a file: {', '.join(missing)}")
            return 2
        targets = [(p, Path(p)) for p in paths]
    else:
        repo = repo_toplevel(Path.cwd())
        names = [os.fsdecode(n) for n in _git(repo, "ls-files", "-z").split(b"\0") if n]
        targets = [(n, repo / n) for n in names]

    lines: list[AddedLine] = []
    scanned = binary = 0
    for label, path in targets:
        if path.is_symlink():
            data = os.fsencode(os.readlink(path))
        elif path.is_file():
            data = path.read_bytes()
        else:
            continue  # tracked but missing from the worktree, or a submodule
        scanned += 1
        if b"\0" in data[:_BINARY_PROBE_BYTES]:
            binary += 1
            continue
        lines.extend(_text_lines(label, data))

    hits = scan_lines(lines, rules)
    code = _report(hits)
    _err(f"leak-guard: scanned {scanned} files ({binary} binary skipped): {len(hits)} hits")
    return code


def _hooks_state(repo_root: Path) -> str:
    value = _git_config(repo_root, "core.hooksPath")
    if value is None:
        return "hooks: not enabled (core.hooksPath is unset; run bootstrap.py)"
    value = value.strip()
    hooks_dir = (repo_root / "githooks").resolve()
    if Path(repo_root, value).resolve() != hooks_dir:
        return f"hooks: not enabled (core.hooksPath={value})"
    problems: list[str] = []
    for hook in HOOK_NAMES:
        path = hooks_dir / hook
        if not path.is_file():
            problems.append(f"githooks/{hook} is missing")
        elif not os.access(path, os.X_OK):
            problems.append(f"githooks/{hook} is not executable")
    if problems:
        return f"hooks: not enabled (core.hooksPath={value}, but {'; '.join(problems)})"
    return f"hooks: enabled (core.hooksPath={value})"


def _describe_denylist(path: Path, source: str) -> str:
    try:
        return f"{len(_read_denylist(path, source))} rules"
    except FileNotFoundError:
        return "not found"


def _status() -> int:
    try:
        print(_hooks_state(repo_toplevel(Path.cwd())))
    except GitError:
        print("hooks: not in a git repository")
    shared = GUARD_ROOT / SHARED_DENYLIST
    personal = default_personal_denylist()
    print(f"built-in rules: {len(BUILTIN_RULES)}")
    print(f"shared denylist: {shared} ({_describe_denylist(shared, SHARED_DENYLIST)})")
    print(f"personal denylist: {personal} ({_describe_denylist(personal, str(personal))})")
    for warning in load_rules(GUARD_ROOT, personal)[1]:
        _err(f"warning: {warning}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="leak-guard",
        description="Block commits and pushes that add secrets, home paths, or denylisted names.",
        epilog=f"{BYPASS}\nPersonal denylist: $XDG_CONFIG_HOME/dotfiles/commit-denylist (untracked).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    hook = sub.add_parser("hook", help="run as a git hook (called by githooks/*)")
    hooks = hook.add_subparsers(dest="hook", required=True)
    hooks.add_parser("pre-commit", help="scan staged changes")
    msg = hooks.add_parser("commit-msg", help="scan the commit message being written")
    msg.add_argument("file")
    push = hooks.add_parser("pre-push", help="scan outgoing commits (refs on stdin)")
    push.add_argument("remote")
    push.add_argument("url", nargs="?")
    scan = sub.add_parser("scan", help="scan whole files (default: every tracked file)")
    scan.add_argument("paths", nargs="*", metavar="PATH")
    sub.add_parser("status", help="show whether the hooks are enabled and which denylists are loaded")
    return parser


def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "status":
        return _status()
    rules, warnings = load_rules(GUARD_ROOT, default_personal_denylist())
    for warning in warnings:
        _err(f"warning: {warning}")
    if args.command == "scan":
        return _scan(args.paths, rules)
    if args.hook == "commit-msg":
        text = Path(args.file).read_bytes().decode("utf-8", errors="replace")
        return _report(scan_lines(message_lines(text, "commit-msg", comment_markers(Path.cwd())), rules))
    repo = repo_toplevel(Path.cwd())
    if args.hook == "pre-commit":
        return _report(scan_lines(staged_added_lines(repo), rules) + staged_sentinel_hits(repo))
    return _report(scan_lines(pushed_added_lines(repo, sys.stdin), rules))


def main(argv: list[str]) -> int:
    """Runs the leak-guard CLI; any failure blocks (exit 1) and names the bypass."""
    args = _parser().parse_args(argv)
    try:
        return _dispatch(args)
    except DenylistError as e:
        _err(f"leak-guard: bad denylist entry: {e}")
    except DiffParseError as e:
        _err(f"leak-guard: could not parse git output, blocking to be safe: {e}")
    except UnscannableObjectError as e:
        _err(f"leak-guard: {e}")
    except Exception as e:
        _err(f"leak-guard: internal error, blocking to be safe: {type(e).__name__}: {e}")
    _err(BYPASS)
    return 1
