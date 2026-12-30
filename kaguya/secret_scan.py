"""A minimal local secrets scanner built on ``re``.

The scanner reports rule names only, never the matched text, so a finding can
be logged without copying the secret. It errs toward false positives: a file
that looks like it holds a secret is withheld, and the owner can inspect it
by hand. See docs/ARCHITECTURE.md for known false positives.
"""

from __future__ import annotations

import re
from typing import FrozenSet, List, Pattern, Tuple

from .safety import SECRET_TOKENS, is_sensitive_identifier

# Files larger than this are not scanned and are therefore withheld.
MAX_SCAN_BYTES = 5 * 1024 * 1024

RULES: Tuple[Tuple[str, Pattern[bytes]], ...] = tuple(
    (name, re.compile(pattern, flags))
    for name, pattern, flags in (
        ("private-key-block", rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----", 0),
        ("aws-access-key-id", rb"\b(AKIA|ASIA)[0-9A-Z]{16}\b", 0),
        ("github-token", rb"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})", 0),
        ("slack-token", rb"\bxox[abposr]-[A-Za-z0-9-]{10,}", 0),
        ("api-key-sk", rb"\bsk-(ant-|proj-|live-)?[A-Za-z0-9_-]{20,}", 0),
        ("stripe-live-key", rb"\b[rs]k_live_[A-Za-z0-9]{16,}", 0),
        ("google-api-key", rb"\bAIza[0-9A-Za-z_-]{35}", 0),
        ("jwt", rb"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", 0),
        (
            "url-credentials",
            rb"\b[a-z][a-z0-9+.-]*://[^\s/:@'\"]+:[^\s/@'\"]{6,}@",
            re.IGNORECASE,
        ),
    )
)


# Assignment rules: the regex finds an assignment of a credential-like literal;
# the rule fires only if the assigned *name* contains a sensitive whole token
# (see safety.is_sensitive_identifier). "SECRETARY_MODE = ..." does not fire;
# "secret_key = ...", "api_secret: ...", "accessToken = ..." do.
# A name never starts inside a word ("ARY_MODE" in "SECRETARY_MODE"); it may
# follow "." or "-", as in "self.password" or "--password=".
_NAME_START = rb"(?<![A-Za-z0-9_])"

QUOTED_ASSIGNMENT = re.compile(
    _NAME_START + rb"(?P<name>[A-Za-z_][A-Za-z0-9_.-]*)['\"]?"
    rb"\s*[:=]\s*['\"][^'\"\s]{8,}['\"]"
)
ENV_ASSIGNMENT = re.compile(
    rb"(?m)^[ \t]*(?:export[ \t]+)?(?P<name>[A-Z_][A-Z0-9_]*)"
    rb"[ \t]*=[ \t]*[A-Za-z0-9_+/=.-]{8,}[ \t]*(?:#[^\r\n]*)?\r?$"
)
# Environment names: "KEY" alone counts (STRIPE_KEY); "PWD" does not, because
# the shell's PWD holds a directory path.
ENV_TOKENS: FrozenSet[str] = (SECRET_TOKENS - {"pwd"}) | {"key", "keys"}

ASSIGNMENT_RULES: Tuple[Tuple[str, Pattern[bytes], FrozenSet[str]], ...] = (
    ("quoted-secret-assignment", QUOTED_ASSIGNMENT, SECRET_TOKENS),
    ("env-secret-assignment", ENV_ASSIGNMENT, ENV_TOKENS),
)


def _assignment_matches(pattern: Pattern[bytes], content: bytes, words: FrozenSet[str]) -> bool:
    for match in pattern.finditer(content):
        if is_sensitive_identifier(match.group("name").decode("ascii"), words):
            return True
    return False


class RegexSecretsScanner:
    """Standard-library scanner. Satisfies ``safety.SecretsScanner``."""

    def scan(self, path: str, content: bytes) -> List[str]:
        if len(content) > MAX_SCAN_BYTES:
            return ["too-large-to-scan"]
        findings = [name for name, pattern in RULES if pattern.search(content)]
        findings += [
            name for name, pattern, words in ASSIGNMENT_RULES
            if _assignment_matches(pattern, content, words)
        ]
        return findings
