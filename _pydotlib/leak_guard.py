"""Pure scanning core for the leak guard: rules, denylist parsing, diff parsing, line scanning."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

ALLOW_MARKER = "leak-guard: allow"
PATH_ALLOWLIST: frozenset[str] = frozenset({"_pydotlib/tests/test_leak_guard.py", "githooks/denylist"})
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
    Rule("credential-path", re.compile(r"/var/[^/\s]+/credentials/"), _PATH_HINT),
    Rule("home-path", re.compile(r"(?:/home|/Users)/([A-Za-z0-9._-]+)"), _PATH_HINT, HOME_NAME_ALLOWLIST),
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
        rules.append(Rule(f"denylist:{source}:{lineno}", pattern, "move it to a local override, or edit the denylist if it's a false positive"))
    return rules


_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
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

    Raises DiffParseError if a hunk adds lines under a `+++` header whose path can't be parsed.
    """
    out: list[AddedLine] = []
    path: str | None = None
    bad_header: str | None = None
    lineno = 0
    in_hunk = False
    for line in diff_text.split("\n"):
        line = line.removesuffix("\r")
        if line.startswith("diff --git "):
            path, bad_header, in_hunk = None, None, False
        elif in_hunk and line.startswith("+"):
            if path is not None:
                out.append(AddedLine(path, lineno, line[1:]))
            lineno += 1
        elif in_hunk and (line.startswith("-") or line.startswith("\\")):
            continue
        elif line.startswith("+++ "):
            in_hunk = False
            target = line[4:]
            path = _new_path(target)
            bad_header = target if path is None and target.removesuffix("\t") != "/dev/null" else None
        elif (m := _HUNK_RE.match(line)) is not None:
            if path is None and bad_header is not None and m.group(2) != "0":
                raise DiffParseError(f"cannot parse file header {line!r} after '+++ {bad_header}'")
            in_hunk = path is not None
            lineno = int(m.group(1))
        else:
            in_hunk = False
    return out


def _rule_matches(rule: Rule, text: str) -> bool:
    if not rule.allowed_captures:
        return rule.pattern.search(text) is not None
    return any(m.group(1) not in rule.allowed_captures for m in rule.pattern.finditer(text))


def scan_lines(lines: Iterable[AddedLine], rules: Sequence[Rule]) -> list[Hit]:
    """Returns one Hit per matching rule per added line, skipping allowlisted paths and marked lines."""
    hits: list[Hit] = []
    for added in lines:
        if added.path in PATH_ALLOWLIST or ALLOW_MARKER in added.text:
            continue
        hits.extend(Hit(added.path, added.line, r.name, added.text, r.hint) for r in rules if _rule_matches(r, added.text))
    return hits
