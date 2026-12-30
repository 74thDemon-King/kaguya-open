"""Inter-process locking of the data directory.

Contention tests start real child processes; they use only temporary
directories and the repository's own code.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from kaguya.errors import LockTimeout
from kaguya.locking import FileLock
from kaguya.models import Source
from kaguya.store import Store

REPO = str(Path(__file__).resolve().parent.parent)

HOLDER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from kaguya.locking import FileLock
lock = FileLock(sys.argv[2])
lock.acquire()
print("locked", flush=True)
time.sleep(60)
"""

WRITER = """
import sys
sys.path.insert(0, sys.argv[1])
from kaguya.store import Store
from kaguya.models import Project
store = Store(sys.argv[2], lock_timeout=60)
tag = sys.argv[3]
for n in range(int(sys.argv[4])):
    store.audit.append("test.write", tag, "success", {"n": n})
    store.save_project(Project(name=f"{tag}-{n}", id=f"{tag}-{n}"))
"""


class LockTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="kaguya-lock-")
        self.addCleanup(self._tmp.cleanup)  # runs even if setUp fails
        self.dir = Path(self._tmp.name) / "data"
        self.children = []

    def tearDown(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.wait()
            for stream in (child.stdout, child.stderr):
                if stream:
                    stream.close()
        self._tmp.cleanup()

    def spawn(self, script, *args):
        child = subprocess.Popen(
            [sys.executable, "-I", "-c", script, REPO, *map(str, args)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.children.append(child)
        return child

    def hold_lock(self):
        child = self.spawn(HOLDER, self.dir / ".lock")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.assertEqual(child.stdout.readline().strip(), "locked")
        return child


class NormalWriteTest(LockTestCase):
    def test_writes_create_owner_only_lock_and_release_it(self):
        store = Store(self.dir)
        store.save_config(False, [])
        lock_file = self.dir / ".lock"
        self.assertTrue(lock_file.exists())
        self.assertEqual(lock_file.stat().st_mode & 0o777, 0o600)
        self.assertFalse(store.lock.held)
        # Another lock object can take it immediately.
        with FileLock(lock_file, timeout=0.2):
            pass

    def test_lock_is_reentrant(self):
        lock = FileLock(self.dir / ".lock", timeout=0.2)
        with lock:
            with lock:
                self.assertTrue(lock.held)
            self.assertTrue(lock.held)
        self.assertFalse(lock.held)

    def test_reads_of_missing_data_dir_create_nothing(self):
        store = Store(self.dir)
        store.load_config()
        store.audit.read_all()
        store.queue_items()
        self.assertFalse(self.dir.exists())


class ContentionTest(LockTestCase):
    def test_held_lock_blocks_writers_without_changing_anything(self):
        self.hold_lock()
        store = Store(self.dir, lock_timeout=0.3)
        start = time.monotonic()
        with self.assertRaises(LockTimeout):
            store.save_config(True, [Source(path="/tmp/x")])
        self.assertGreaterEqual(time.monotonic() - start, 0.25)
        with self.assertRaises(LockTimeout):
            store.audit.append("x", "system", "success")
        self.assertFalse((self.dir / "config.json").exists())
        self.assertFalse((self.dir / "audit.jsonl").exists())

    def test_concurrent_writers_keep_audit_chain_and_records_intact(self):
        writers, per_writer = 4, 15
        children = [self.spawn(WRITER, self.dir, f"w{i}", per_writer) for i in range(writers)]
        for child in children:
            _, err = child.communicate(timeout=120)
            self.assertEqual(child.returncode, 0, err)
        store = Store(self.dir)
        count, _ = store.audit.verify()
        self.assertEqual(count, writers * per_writer)
        # Read-modify-write of projects.json lost no update.
        self.assertEqual(len(store.projects()), writers * per_writer)
        leftovers = [p for p in os.listdir(self.dir) if p.endswith(".tmp")]
        self.assertEqual(leftovers, [])


class StaleLockTest(LockTestCase):
    def test_leftover_lock_file_does_not_block(self):
        self.dir.mkdir(parents=True)
        (self.dir / ".lock").write_text("pid 999999 since 2020-01-01T00:00:00+00:00\n")
        store = Store(self.dir, lock_timeout=0.3)
        store.save_config(False, [])  # would raise LockTimeout if the file were trusted
        self.assertIn(str(os.getpid()), (self.dir / ".lock").read_text())

    def test_lock_of_killed_process_is_recovered(self):
        holder = self.hold_lock()
        store = Store(self.dir, lock_timeout=0.2)
        with self.assertRaises(LockTimeout):
            store.save_config(False, [])
        holder.send_signal(signal.SIGKILL)
        holder.wait(timeout=10)
        store.lock.timeout = 2
        store.save_config(True, [])
        self.assertTrue(store.load_config()["secretary_mode"])


class SafeRecoveryTest(LockTestCase):
    def test_failed_write_leaves_previous_file_and_releases_lock(self):
        store = Store(self.dir)
        store.save_config(True, [])
        before = (self.dir / "config.json").read_text()
        with mock.patch("kaguya.store.json.dump", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                store.save_config(False, [])
        self.assertEqual((self.dir / "config.json").read_text(), before)
        self.assertEqual([p for p in os.listdir(self.dir) if p.endswith(".tmp")], [])
        self.assertFalse(store.lock.held)
        store.save_config(False, [])
        self.assertFalse(json.loads((self.dir / "config.json").read_text())["secretary_mode"])


class CompoundOperationsHoldLockTest(unittest.TestCase):
    """Deterministic check: every read inside a read-modify-write holds the lock."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="kaguya-lock-")
        self.addCleanup(self._tmp.cleanup)  # runs even if setUp fails
        root = Path(self._tmp.name)
        self.folder = root / "project"
        self.folder.mkdir()
        (self.folder / "a.md").write_text("a\n")
        (self.folder / "b.md").write_text("b\n")
        self.store = Store(root / "data")
        self.seen = []
        for name in ("_load", "load_config"):
            original = getattr(self.store, name)

            def spy(*args, _original=original, **kwargs):
                self.seen.append(self.store.lock.held)
                return _original(*args, **kwargs)

            setattr(self.store, name, spy)

    def tearDown(self):
        self._tmp.cleanup()

    def check(self, label, operation):
        self.seen.clear()
        result = operation()
        self.assertTrue(self.seen, label)
        self.assertTrue(all(self.seen), f"{label} read state without holding the lock")
        return result

    def test_mutations_hold_the_lock(self):
        from kaguya.indexer import run_index
        from kaguya.models import Project
        from kaguya.permissions import SourcePolicy
        from kaguya.review import ReviewQueue

        policy = SourcePolicy(self.store)
        queue = ReviewQueue(policy)
        self.check("save_project", lambda: self.store.save_project(Project(name="p")))
        self.check("set_secretary_mode", lambda: policy.set_secretary_mode(True))
        source = self.check("approve_source", lambda: policy.approve_source(str(self.folder)))
        self.check("set_exclusions", lambda: policy.set_exclusions(source.id, ["x"]))
        run_index(policy, source.id, commit=True)
        a, b = queue.list()
        record = self.check("approve", lambda: queue.approve(a.id))
        self.check("reject", lambda: queue.reject(b.id))
        self.check("purge", lambda: queue.purge(confirmed=True))
        self.check("delete", lambda: self.store.delete_context_record(record.id, confirmed=True))
        self.check("revoke_source", lambda: policy.revoke_source(source.id))
