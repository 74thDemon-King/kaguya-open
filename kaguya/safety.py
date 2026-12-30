"""The safety boundary: exclusion tiers and the secrets-scanning gate.

Exclusions come in three tiers, checked in this order:

1. **Locked**: secrets, keys and credential stores. Nothing can lift these.
2. **Default**: hidden files, dependency directories and build output. The
   owner may lift one for a single source with an explicit ``allow`` pattern,
   which is recorded in the audit log and shown with the source.
3. **Source**: extra patterns the owner adds to a source.

Patterns are case-insensitive globs matched against each path component;
``allow`` and source patterns are also matched against the whole relative
path, so ``notes/private/*`` works.

This module never opens files and never sends data anywhere.
"""

from __future__ import annotations

import re
from fnmatch import fnmatch
from pathlib import PurePath
from typing import FrozenSet, Iterable, List, Optional, Sequence

try:  # Python 3.8+
    from typing import Protocol
except ImportError:  # pragma: no cover
    Protocol = object  # type: ignore

from .errors import SecretsDetected, SecretsScanUnavailable, UnsafeOverride

# --- Tier 1: locked ----------------------------------------------------------

LOCKED_PATTERNS = (
    # environment and key files
    ".env", ".env.*", "*.env",
    "*.pem", "*.key", "*.p12", "*.pfx", "*.ppk", "*.keystore", "*.jks",
    "*.kdbx", "*.gpg", "*.asc", "*.ovpn", "*.keychain", "*.keychain-db",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    "service-account*.json",
    # credential stores and tool configuration that commonly embeds tokens
    ".ssh", ".gnupg", ".aws", ".azure", ".gcloud", ".kube", ".docker",
    ".netrc", ".npmrc", ".pypirc", ".git-credentials", ".pgpass", ".htpasswd",
    # .git config can embed tokens in remote URLs; .obsidian holds plugin
    # settings, some of which store API keys
    ".git", ".obsidian",
    "Keychains", ".Trash",
)

# --- Token-aware sensitive-name matching -------------------------------------
#
# Names are split into word tokens on separators and camelCase boundaries
# ("client_secret" -> client, secret; "apiSecretKey" -> api, secret, key;
# "SECRETARY_MODE" -> secretary, mode). A name is sensitive only if a whole
# token is a sensitive word, or two adjacent tokens form a sensitive pair.
# Substrings never count: "secretary", "tokenizer" and "monkey" are ordinary.

SECRET_TOKENS: FrozenSet[str] = frozenset({
    "secret", "secrets", "password", "passwords", "passwd", "pwd", "passphrase",
    "credential", "credentials", "token", "tokens", "apikey", "apikeys",
})
SECRET_TOKEN_PAIRS: FrozenSet[tuple] = frozenset({
    ("api", "key"), ("api", "keys"), ("access", "key"), ("private", "key"),
})

_SEPARATORS = re.compile(r"[^A-Za-z0-9]+")
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")


def identifier_tokens(name: str) -> List[str]:
    """Split an identifier or file stem into lower-case word tokens."""
    tokens: List[str] = []
    for segment in _SEPARATORS.split(name):
        tokens.extend(word.lower() for word in _WORDS.findall(segment))
    return tokens


def is_sensitive_identifier(name: str, words: FrozenSet[str] = SECRET_TOKENS) -> bool:
    tokens = identifier_tokens(name)
    if any(token in words for token in tokens):
        return True
    return any(pair in SECRET_TOKEN_PAIRS for pair in zip(tokens, tokens[1:]))


# A config or data file (see SENSITIVE_EXTENSIONS) whose name has a sensitive
# token is locked. Prose and source code such as ``tokenizer.py`` or
# ``secret-santa.md`` are not locked by name; the content scanner checks them.
SENSITIVE_EXTENSIONS = (
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".config",
    ".txt", ".csv", ".xml", ".plist", ".properties", ".dat", ".bak",
)
# Names without an extension are locked only on an exact match.
SENSITIVE_BARE_NAMES = (
    "secret", "secrets", "credential", "credentials", "password", "passwords",
    "token", "tokens", "apikey", "apikeys",
)

# --- Tier 2: default (liftable per source) -----------------------------------

GENERATED_PATTERNS = (
    "node_modules", "bower_components", "vendor", "venv", ".venv", "env",
    "site-packages", "__pycache__", "*.pyc", "dist", "build", "out", "target",
    ".next", ".nuxt", ".gradle", "Pods", "DerivedData", "coverage",
)
HIDDEN_PATTERNS = (".*", "Icon\r", "Thumbs.db", "desktop.ini")
DEFAULT_PATTERNS = GENERATED_PATTERNS + HIDDEN_PATTERNS


def _matches(name: str, patterns: Iterable[str]) -> Optional[str]:
    lowered = name.lower()
    for pattern in patterns:
        if fnmatch(lowered, pattern.lower()):
            return pattern
    return None


def locked_reason(name: str) -> Optional[str]:
    """Return why a single path component is locked, or None."""
    hit = _matches(name, LOCKED_PATTERNS)
    if hit:
        return hit
    lowered = name.lower()
    stem, suffix = PurePath(lowered).stem, PurePath(lowered).suffix
    if not suffix and lowered in SENSITIVE_BARE_NAMES:
        return "sensitive name"
    if suffix in SENSITIVE_EXTENSIONS and is_sensitive_identifier(stem):
        return "sensitive name"
    return None


def exclusion_reason(
    relative_path: str,
    extra_patterns: Sequence[str] = (),
    allow: Sequence[str] = (),
) -> Optional[str]:
    """Return ``"<tier>:<pattern>"`` if ``relative_path`` is excluded, else None."""
    path = PurePath(relative_path)
    parts = path.parts
    if not parts:
        return None
    posix = path.as_posix()

    for part in parts:
        hit = locked_reason(part)
        if hit:
            return f"locked:{hit}"

    allow = list(allow)
    for part in parts:
        hit = _matches(part, DEFAULT_PATTERNS)
        if hit and not (_matches(part, allow) or _matches(posix, allow)):
            return f"default:{hit}"

    extra = list(extra_patterns)
    for part in parts:
        hit = _matches(part, extra)
        if hit:
            return f"source:{hit}"
    hit = _matches(posix, extra)
    return f"source:{hit}" if hit else None


def is_excluded(
    relative_path: str, extra_patterns: Sequence[str] = (), allow: Sequence[str] = ()
) -> bool:
    return exclusion_reason(relative_path, extra_patterns, allow) is not None


def validate_allow_patterns(patterns: Sequence[str]) -> List[str]:
    """Refuse allow patterns that name a locked item or match everything.

    Locked exclusions are checked before allow patterns, so an allow pattern
    can never lift them; this check exists to give a clear error instead of
    an override that silently does nothing.
    """
    cleaned = []
    for pattern in patterns:
        pattern = pattern.strip()
        if not pattern.strip("*?/. "):
            raise UnsafeOverride(f"Allow pattern {pattern!r} is too broad")
        for part in PurePath(pattern).parts:
            if locked_reason(part):
                raise UnsafeOverride(
                    f"Allow pattern {pattern!r} names a locked item; "
                    "secrets and key exclusions cannot be lifted"
                )
        cleaned.append(pattern)
    return cleaned


# --- Secrets-scanning gate ----------------------------------------------------


class SecretsScanner(Protocol):
    """Interface for a local content scanner.

    ``scan`` returns the names of the rules that matched (never the matched
    text); an empty list means no likely secret was found.
    """

    def scan(self, path: str, content: bytes) -> List[str]:  # pragma: no cover
        ...


def require_clean_content(
    path: str, content: bytes, scanner: Optional[SecretsScanner]
) -> None:
    """Gate every piece of file content must pass. Fails closed."""
    if scanner is None:
        raise SecretsScanUnavailable(
            f"No secrets scanner configured; refusing content from {path}"
        )
    findings = scanner.scan(path, content)
    if findings:
        raise SecretsDetected(
            f"{path} matched likely-secret rules: {', '.join(sorted(set(findings)))}",
            findings,
        )
