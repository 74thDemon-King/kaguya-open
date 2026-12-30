"""Shared test fixtures. All data lives in temporary directories."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from kaguya.permissions import SourcePolicy
from kaguya.review import ReviewQueue
from kaguya.store import Store

INDEXED, EXCLUDED, WITHHELD = "indexed", "excluded", "withheld"

# AWS's published documentation example key: matches the pattern, grants nothing.
FAKE_AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"

# A synthetic project tree: relative path -> expected outcome.
FIXTURE_FILES = {
    "README.md": INDEXED,
    "notes/plan.md": INDEXED,
    "src/app.py": INDEXED,
    "src/tokenizer.py": INDEXED,  # name contains "token" but is source code
    "notes/secret-santa.md": INDEXED,  # name contains "secret" but is prose
    "notes/leaked.md": WITHHELD,  # content contains a likely secret
    ".env": EXCLUDED,
    "config/.env.local": EXCLUDED,
    "config/secrets.yaml": EXCLUDED,
    "keys/server.pem": EXCLUDED,
    "keys/id_ed25519": EXCLUDED,
    "aws_credentials.json": EXCLUDED,
    "node_modules/lib/index.js": EXCLUDED,
    "dist/bundle.js": EXCLUDED,
    "build/output.o": EXCLUDED,
    ".venv/lib/site.py": EXCLUDED,
    ".git/config": EXCLUDED,
    ".github/workflows/ci.yml": EXCLUDED,  # hidden: default tier, liftable
    ".DS_Store": EXCLUDED,
    "private/diary.md": EXCLUDED,  # source-specific pattern
}

SPECIAL_CONTENT = {
    "notes/leaked.md": f"aws key {FAKE_AWS_KEY}\n",
}


TEMP_PREFIX = "kaguya-"


def remove_tree(path) -> bool:
    """Remove one test folder completely, even one holding files a test made unreadable.

    Refuses anything that is not a ``kaguya-*`` folder directly inside the system
    temporary directory, so a mistake can never reach other files. True if it is gone."""
    path = Path(path)
    root = Path(os.path.realpath(tempfile.gettempdir()))
    real = Path(os.path.realpath(path))
    if real.parent != root or not real.name.startswith(TEMP_PREFIX) or path.is_symlink():
        raise ValueError(f"refusing to remove {path}: not a Kaguya test folder")
    if not real.exists():
        return True

    _unlock(str(real))
    shutil.rmtree(real, ignore_errors=True)
    return not real.exists()


def _unlock(folder: str) -> None:
    """Give the owner access again to everything a test locked, top-down, never following
    links (a link inside a test folder could point anywhere)."""
    try:
        os.chmod(folder, 0o700)
        entries = list(os.scandir(folder))
    except OSError:
        return
    for entry in entries:
        if entry.is_symlink():
            continue
        if entry.is_dir(follow_symlinks=False):
            _unlock(entry.path)
        else:
            try:
                os.chmod(entry.path, 0o600)
            except OSError:
                pass


def temp_dir(case: unittest.TestCase, prefix: str = "kaguya-test-") -> Path:
    """A fresh temporary folder whose removal is registered at once with ``addCleanup``,
    so it is removed even when ``setUp`` fails part-way or ``tearDown`` never runs."""
    if not prefix.startswith(TEMP_PREFIX):
        raise ValueError("test folders are named kaguya-*")
    path = Path(tempfile.mkdtemp(prefix=prefix))
    case.addCleanup(remove_tree, path)
    return path


def paths_with(outcome):
    return sorted(p for p, o in FIXTURE_FILES.items() if o == outcome)


class FixtureCase(unittest.TestCase):
    def setUp(self):
        self.tmp = temp_dir(self)  # removed by addCleanup, even if setUp fails below
        self._tmp = str(self.tmp)
        self.data_dir = self.tmp / "data"
        self.fixture_root = self.tmp / "fixture_project"
        for rel in FIXTURE_FILES:
            self.write(rel, SPECIAL_CONTENT.get(rel, f"fixture content for {rel}\n"))
        self.store = Store(self.data_dir)
        self.policy = SourcePolicy(self.store)
        self.queue = ReviewQueue(self.policy)

    def tearDown(self):
        pass  # the folder is removed by the cleanup registered in setUp

    def write(self, rel, text):
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def approve_fixture(self, **kwargs):
        kwargs.setdefault("exclusions", ["private"])
        return self.policy.approve_source(str(self.fixture_root), **kwargs)

    def data_files(self):
        if not self.data_dir.exists():
            return []
        return sorted(os.listdir(self.data_dir))
