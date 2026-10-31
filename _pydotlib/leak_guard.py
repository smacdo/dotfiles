"""Pure scanning core for the leak guard: rules, denylist parsing, diff parsing, line scanning."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

ALLOW_MARKER = "leak-guard: allow"
PATH_ALLOWLIST: frozenset[str] = frozenset({"_pydotlib/tests/test_leak_guard.py", "githooks/denylist"})
HOME_NAME_ALLOWLIST: frozenset[str] = frozenset({"testuser", "user", "username", "runner", "Shared", "linuxbrew"})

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
    Rule("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), _SECRET_HINT),
    Rule("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,})\b"), _SECRET_HINT),
    Rule("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), _SECRET_HINT),
    Rule("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), _SECRET_HINT),
    Rule("credential-path", re.compile(r"/var/[^/\s]+/credentials/"), _PATH_HINT),
    Rule("home-path", re.compile(r"(?:/home|/Users)/([A-Za-z0-9._-]+)/"), _PATH_HINT, HOME_NAME_ALLOWLIST),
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
        rules.append(Rule(f"denylist:{source}:{lineno}", pattern, "remove the private term, or edit the denylist if it is a false positive"))
    return rules


_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def parse_added_lines(diff_text: str) -> list[AddedLine]:
    """Extracts added lines (with new-side line numbers) from `git diff`/`git log -p` -U0 output."""
    out: list[AddedLine] = []
    path: str | None = None
    lineno = 0
    in_hunk = False
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            path, in_hunk = None, False
        elif in_hunk and line.startswith("+"):
            if path is not None:
                out.append(AddedLine(path, lineno, line[1:]))
            lineno += 1
        elif in_hunk and (line.startswith("-") or line.startswith("\\")):
            continue
        elif line.startswith("+++ "):
            in_hunk = False
            target = line[4:]
            path = target[2:] if target.startswith("b/") else None
        elif (m := _HUNK_RE.match(line)) is not None:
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
