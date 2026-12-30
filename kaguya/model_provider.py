"""The provider boundary for an optional local language model (docs/MODEL.md).

Kaguya's deterministic core decides everything that matters: permissions, source
eligibility, provenance, facts and commitments, priority, approval, action
authorization, confirmation, audit and privacy. A model may only help interpret a request
or phrase an answer, and only through this boundary.

**The interface.** A provider is any object with:

- ``name``: a short, fixed identifier;
- ``available() -> Availability``: whether it can answer now, and why not. It must not
  load anything heavy, start anything or touch the network;
- optionally ``discard()``: drop whatever ``prepare`` loaded; called when loading was
  refused or failed;
- optionally ``prepare()``: load what ``complete`` needs (a runtime library, a model held
  in memory). It runs under the same guard, except that loading a native library
  (``ctypes.dlopen``) is allowed here and only here (``PREPARE_ALLOWS``);
- ``complete(envelope, max_seconds) -> dict``: one bounded request. It receives exactly
  one ``Envelope`` (no history, no conversation memory) and returns one JSON-compatible
  dict. It must stop by itself within ``max_seconds``.

**The call** (``call``) is the only way Kaguya talks to a provider. It:

- checks availability first, and never calls an unavailable provider;
- passes the deterministic envelope (canonical JSON, with a digest) and the deadline;
- watches the call with ``Guard``: while the provider runs, any socket, DNS lookup,
  process launch, ``os.system``, fork, exec, file write, rename or removal is refused and
  recorded (``sys.addaudithook``; the hook does nothing outside a call). A thread still
  running after the call counts as a violation too. Any violation discards the output;
- measures the time. A result that arrives after the deadline is discarded as a timeout.
  There is no preemption: that would need a thread or a process, which Kaguya does not
  start. A provider that ignores the deadline delays the answer, but never changes it;
- maps ``ProviderTimeout`` to ``timeout`` and ``ProviderError`` (a failure whose wording
  Kaguya wrote) to ``error`` with that wording; any other exception is reported by type;
- returns a ``ProviderResult``: ``ok`` with the output, or ``unavailable``, ``timeout``,
  ``error`` or ``refused`` with a short reason. Nothing is raised to the caller.

Nothing here stores, logs or audits the envelope or the output: they live only in memory
for the one request. The only provider shipped is ``NullProvider`` ("no local model is
configured") and the optional in-process llama.cpp adapter in ``model_llama`` ("llama_cpp"),
which is unavailable until the owner installs the runtime and configures a model file.
Adapters are in-process only: none may open a network connection, even to this computer.
A factory receives the owner's explicit configuration (``create(name, config)``).
"""

from __future__ import annotations

import _thread
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

ENVELOPE_VERSION = 1
OK, UNAVAILABLE, TIMEOUT, ERROR, REFUSED = "ok", "unavailable", "timeout", "error", "refused"


# Availability codes, for status: why a provider can or cannot answer.
READY, NOT_CONFIGURED, RUNTIME_MISSING, MODEL_MISSING, MODEL_INVALID = (
    "ready", "not_configured", "runtime_missing", "model_missing", "model_invalid")


@dataclass(frozen=True)
class Availability:
    available: bool
    reason: str = ""
    code: str = ""


class ProviderError(Exception):
    """A provider failure whose message Kaguya wrote (never model or runtime text), safe to
    show as the fallback reason."""


class ProviderTimeout(ProviderError):
    """The provider stopped itself at its deadline."""


@dataclass(frozen=True)
class Envelope:
    """One request to a provider: the task, the deliberately assembled payload, and the
    output schema it must follow. Deterministic: the same inputs give the same JSON."""

    task: str  # "interpret" | "phrase" | "converse"
    payload: Dict[str, Any]
    schema: Dict[str, Any]
    version: int = ENVELOPE_VERSION

    def to_json(self) -> str:
        return json.dumps({"version": self.version, "task": self.task,
                           "schema": self.schema, "payload": self.payload},
                          sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()[:16]

    @property
    def size(self) -> int:
        return len(self.to_json())


@dataclass
class ProviderResult:
    status: str
    output: Optional[Dict[str, Any]] = None
    reason: str = ""
    elapsed: float = 0.0
    violations: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == OK


class NullProvider:
    """The default: no local model is configured. Kaguya works as before."""

    name = "none"

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        pass

    def available(self) -> Availability:
        return Availability(False, "no local model is configured", NOT_CONFIGURED)

    def complete(self, envelope: Envelope, max_seconds: float) -> Dict[str, Any]:
        raise RuntimeError("no local model is configured")


# --- registry: in-process adapters only ------------------------------------------------------

_FACTORIES: Dict[str, Callable[[Dict[str, Any]], Any]] = {"none": NullProvider}


def register(name: str, factory: Callable[[Dict[str, Any]], Any]) -> None:
    """Make an in-process adapter selectable by name (``kaguya model provider NAME``). A
    registration lasts for this process only; nothing is written."""
    if not name or not name.replace("-", "").replace("_", "").isalnum() or len(name) > 32:
        raise ValueError("a provider name is a short plain word")
    _FACTORIES[name] = factory


def unregister(name: str) -> None:
    if name != "none":
        _FACTORIES.pop(name, None)


def names() -> List[str]:
    return sorted(_FACTORIES)


def create(name: Optional[str], config: Optional[Dict[str, Any]] = None):
    """The provider registered under ``name``, built from the owner's explicit ``config``,
    or the NullProvider (never an error)."""
    factory = _FACTORIES.get(name or "none")
    try:
        return factory(dict(config or {})) if factory else NullProvider()
    except Exception:
        return NullProvider()


# --- the guard: no network, process, write or background work during a call ----------------

_O_WRITE = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
BLOCKED_EVENTS = ("socket.__new__", "socket.connect", "socket.bind", "socket.getaddrinfo",
                  "socket.gethostbyname", "socket.sendto",
                  "subprocess.Popen", "os.system", "os.posix_spawn", "os.spawn", "os.exec",
                  "os.fork", "os.forkpty", "os.kill", "os.remove", "os.rename", "os.rmdir",
                  "os.mkdir", "os.truncate", "os.symlink", "os.link", "shutil.rmtree",
                  "shutil.move", "webbrowser.open", "urllib.Request", "http.client.connect",
                  "ftplib.connect", "smtplib.connect", "ctypes.dlopen", "sqlite3.connect")


# Loading a native runtime library is allowed only while a provider prepares.
PREPARE_ALLOWS = ("ctypes.dlopen",)

# Files a guarded call may open. Reads: Python code (what importing a module opens) under
# the interpreter's own folders and Kaguya's package, the random device, and the exact files
# the provider declares (its validated model). Writes: none, except the null device, and only
# while a provider loads and only if it declares it (llama-cpp-python opens it at import to
# silence native output). Directory listings: code folders and sys.path entries only.
CODE_SUFFIXES = (".py", ".pyc", ".so", ".dylib")
DEVNULL = os.path.realpath(os.devnull)
DEVICE_READS = frozenset(os.path.realpath(p) for p in ("/dev/urandom", "/dev/random"))
_ROOTS: List[str] = []


def code_roots() -> List[str]:
    """Where importable Python code lives: the standard library, site-packages (system and
    user) and Kaguya's own package. Computed once, outside any guarded call."""
    if not _ROOTS:
        import site
        import sysconfig
        found = [sysconfig.get_paths().get(k) for k in ("stdlib", "platstdlib", "purelib",
                                                          "platlib")]
        try:
            found += list(site.getsitepackages()) + [site.getusersitepackages()]
        except Exception:
            pass
        found += [os.path.dirname(os.path.abspath(__file__)),
                  getattr(sys, "pycache_prefix", None)]
        _ROOTS.extend(sorted({os.path.realpath(r) for r in found if r}))
    return list(_ROOTS)


def _within(path: str, roots) -> bool:
    return any(path == r or path.startswith(r.rstrip(os.sep) + os.sep) for r in roots)


def is_code(path: str) -> bool:
    """A Python code file under the interpreter's or Kaguya's own folders."""
    return path.endswith(CODE_SUFFIXES) and _within(path, code_roots())


class GuardViolation(PermissionError):
    """Raised inside a provider that tried to do something a model call may never do."""


class Guard:
    """Refuses forbidden operations while a provider runs. One audit hook per process,
    installed on first use; it is inert whenever no call is in progress."""

    _installed = False
    _active: Optional["Guard"] = None

    def __init__(self, allow: tuple = (), reads=(), writes=()):
        self.violations: List[str] = []
        self.threads_before = 0
        self.allow = frozenset(allow)
        self.reads = frozenset(os.path.realpath(p) for p in reads)
        self.writes = frozenset(os.path.realpath(p) for p in writes)
        self.thread = 0
        self.busy = False
        self.bytecode = False

    @classmethod
    def _hook(cls, event: str, args) -> None:
        guard = cls._active
        # Only the calling thread is watched: a provider may not start threads (checked on
        # exit), and other threads of the process (such as the desktop server's) go on.
        if guard is None or guard.busy or _thread.get_ident() != guard.thread:
            return
        if event in guard.allow:
            return
        problem = None
        if event in BLOCKED_EVENTS:
            problem = event
        elif event == "open":
            problem = guard._open_problem(args)
        elif event in ("os.listdir", "os.scandir"):
            problem = guard._listing_problem(args)
        if problem:
            guard.violations.append(problem)
            raise GuardViolation(f"a model call may not use {problem}")

    def _resolve(self, path) -> str:
        self.busy = True  # resolving a path must not re-enter the hook's checks
        try:
            return os.path.realpath(os.fsdecode(path))
        finally:
            self.busy = False

    def _open_problem(self, args) -> Optional[str]:
        try:
            path, _mode, _flags = args
        except (TypeError, ValueError):
            return "open (an unrecognised call)"
        writing = _writes(args)
        if isinstance(path, int):  # an already-open descriptor
            return "open for writing" if writing else None
        if not isinstance(path, (str, bytes)):
            return "open (an unrecognised call)"
        real = self._resolve(path)
        if writing:
            return None if real in self.writes else "open for writing"
        if real in self.reads or real in DEVICE_READS or is_code(real):
            return None
        return "open of a file that is not code or the configured model"

    def _listing_problem(self, args) -> Optional[str]:
        path = args[0] if args else None
        if isinstance(path, int):
            return "os.listdir of an open folder"
        real = self._resolve(path if path not in (None, "", b"") else ".")
        paths = [self._resolve(p or ".") for p in list(sys.path) if isinstance(p, str)]
        if real in paths or _within(real, code_roots()):
            return None
        return "a listing of a folder that is not code"

    def __enter__(self) -> "Guard":
        code_roots()  # computed before the hook is active
        if not Guard._installed:
            sys.addaudithook(Guard._hook)
            Guard._installed = True
        self.threads_before = len(sys._current_frames())
        self.thread = _thread.get_ident()
        # No bytecode cache is written while a provider runs (imports may still read it).
        self.bytecode = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        Guard._active = self
        return self

    def __exit__(self, *exc) -> bool:
        Guard._active = None
        sys.dont_write_bytecode = self.bytecode
        if len(sys._current_frames()) > self.threads_before:
            self.violations.append("a thread left running")
        return False


def _writes(args) -> bool:
    try:
        path, mode, flags = args
    except (TypeError, ValueError):
        return True  # unknown shape: refuse
    if isinstance(mode, str) and any(c in mode for c in "wax+"):
        return True
    return isinstance(flags, int) and bool(flags & _O_WRITE)


def _declared_files(provider) -> Dict[str, List[str]]:
    """The files a provider says it must open: ``read`` (its validated model) and
    ``write_while_loading``, which may only be the null device."""
    declare = getattr(provider, "guard_files", None)
    files = declare() if callable(declare) else {}
    reads = [str(p) for p in (files.get("read") or [])]
    writes = [str(p) for p in (files.get("write_while_loading") or [])]
    if any(os.path.realpath(p) != DEVNULL for p in writes):
        raise ProviderError("the provider asked to write to a file; only the null device is "
                            "allowed while loading")
    if any(not os.path.isfile(p) or os.path.islink(p) for p in reads):
        raise ProviderError("the provider declared a model file that is not a regular file")
    return {"read": reads, "write_while_loading": writes}


# --- the one bounded call -------------------------------------------------------------------

def call(provider, envelope: Envelope, max_seconds: float,
         clock: Callable[[], float] = time.monotonic) -> ProviderResult:
    """One bounded, guarded request. Never raises; never stores anything."""
    try:
        state = provider.available()
    except Exception:
        return ProviderResult(UNAVAILABLE, reason="the provider could not report availability")
    if not getattr(state, "available", False):
        return ProviderResult(UNAVAILABLE, reason=getattr(state, "reason", "") or "unavailable")
    try:
        files = _declared_files(provider)
    except ProviderError as exc:
        return ProviderResult(REFUSED, reason=str(exc))
    # One wall-clock budget for the whole call: a slow first load uses up the time, and
    # then the model is not asked this time (the loaded model is used from the next call).
    start = clock()
    prepare = getattr(provider, "prepare", None)
    if callable(prepare):
        guard = Guard(PREPARE_ALLOWS, reads=files["read"], writes=files["write_while_loading"])
        problem = ""
        try:
            with guard:
                prepare()
        except GuardViolation as exc:
            problem = str(exc)
        except ProviderError as exc:
            problem = str(exc) or "the model could not be loaded"
        except Exception as exc:
            problem = f"the model could not be loaded ({type(exc).__name__})"
        if guard.violations or problem:
            discard = getattr(provider, "discard", None)
            if callable(discard):
                discard()  # whatever a refused or failed load produced is not kept
        if guard.violations:
            return ProviderResult(REFUSED, reason="the provider tried to use "
                                  + ", ".join(sorted(set(guard.violations))) + " while "
                                  "loading; nothing was asked", violations=list(guard.violations))
        if problem:
            return ProviderResult(ERROR, reason=problem, elapsed=clock() - start)
    left = max_seconds - (clock() - start)
    if left <= 0:
        return ProviderResult(TIMEOUT, reason=f"no answer within {max_seconds:g} seconds "
                              "(the model was still loading)", elapsed=clock() - start)
    guard = Guard(reads=files["read"])
    output, problem, timed_out = None, "", False
    try:
        with guard:
            output = provider.complete(envelope, left)
    except GuardViolation as exc:
        problem = str(exc)
    except ProviderTimeout:
        timed_out = True
    except ProviderError as exc:  # wording Kaguya wrote
        problem = str(exc) or "the provider failed"
    except Exception as exc:  # the provider's own failure: reported by type only
        problem = f"the provider failed ({type(exc).__name__})"
    elapsed = clock() - start
    if guard.violations:
        return ProviderResult(REFUSED, reason="the provider tried to use "
                              + ", ".join(sorted(set(guard.violations))) + "; its output was "
                              "discarded", elapsed=elapsed, violations=list(guard.violations))
    if problem:
        return ProviderResult(ERROR, reason=problem, elapsed=elapsed)
    if timed_out or elapsed > max_seconds:
        return ProviderResult(TIMEOUT, reason=f"no answer within {max_seconds:g} seconds",
                              elapsed=elapsed)
    if not isinstance(output, dict):
        return ProviderResult(ERROR, reason="the output was not a structured object",
                              elapsed=elapsed)
    return ProviderResult(OK, output=output, elapsed=elapsed)
