"""Speech-to-text on this computer with Vosk, in this process (Milestone 16, docs/VOICE.md).

Selected as speech-to-text provider ``vosk``. Nothing is bundled, downloaded or installed:
the ``vosk`` Python package and one Vosk model folder are the owner's to install and
choose. Until both are there this provider reports itself unavailable, and voice stays
unavailable.

**Why Vosk.** It runs offline on Apple silicon (universal macOS wheels), on Kaguya's Python
3.9, in this process through its native library (no server, port or separate program). It
takes 16-bit PCM bytes as they are, with no array library, and returns per-word confidence,
which Kaguya needs to refuse a doubtful transcript. Small English models are about 40 MB.
It is Apache-2.0 licensed. Its recognition is less accurate than Whisper's; for short
spoken requests to Kaguya that trade is acceptable, and Whisper's Python bindings give no
reliable confidence (docs/VOICE.md compares the options).

**The model** is one folder named by the owner, ``vosk-model-...``, directly inside the data
directory's ``models`` folder. Only a plain folder name is accepted. Links are refused, for
the models folder, the model folder and its required files, and so is a resolved location
outside the models folder. The folder must contain ``am/final.mdl`` and ``conf/model.conf``.
Nothing is listed or discovered, and a model is never fetched by name: Vosk can download
models by name, and that call is never made.

**What it does per utterance.** ``available()`` does only cheap checks (is the package
installed, without importing it; is the folder valid). ``prepare()`` imports the runtime and
loads the model once, under the voice guard. ``transcribe()`` feeds the clip in short pieces
to a new recognizer, stopping at the deadline, and returns the text and the mean word
confidence (0 when no word was recognised). The recognizer is dropped after each utterance,
so nothing heard is kept between utterances. Every failure is a ``ProviderFailure`` in
Kaguya's words.

The guard covers Python-level operations. Vosk's own native code (reading the model folder,
its compute threads) is below the audit hook; the calls used here have no network or
file-writing path. Importing the ``vosk`` package also imports its download helpers'
libraries; Kaguya never calls them, and the guard refuses any socket.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import re
import stat
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import voice as v

NAME = "vosk"
RUNTIME_MODULE = "vosk"
MODELS_FOLDER = "models"
REQUIRED = ("am/final.mdl", "conf/model.conf")
CHUNK_BYTES = 8000           # a quarter second at 16 kHz
MAX_RESULT_CHARS = 20000
_FOLDER = re.compile(r"^vosk-model-[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")

# The loaded model, in process memory only: {key: model}. One model at a time.
_LOADED: Dict[Tuple, Any] = {}


def folder_problem(name: Any) -> Optional[str]:
    if not isinstance(name, str) or not _FOLDER.match(name) or ".." in name:
        return ("a Vosk model is a plain folder name starting with vosk-model- (letters, "
                "digits, dot, dash, underscore), inside the models folder of the data directory")
    return None


# The vosk package's own files that Kaguya loads: its cffi declaration of the native API and
# the native library (named ``libvosk.dyld`` on macOS by the package itself).
ABI_FILE = "vosk_cffi.py"
LIBRARIES = {"darwin": ("libvosk.dyld", "libvosk.dylib"), "linux": ("libvosk.so",)}


def _package_dir() -> Optional[Path]:
    """The installed vosk package's folder, found without importing the package."""
    try:
        spec = importlib.util.find_spec(RUNTIME_MODULE)
    except (ImportError, ValueError):
        return None
    places = list(getattr(spec, "submodule_search_locations", None) or []) if spec else []
    return Path(places[0]) if places else None


def _runtime_files() -> Optional[Tuple[Path, Path]]:
    """(the cffi declaration, the native library), when both are real files; else None."""
    import sys
    folder = _package_dir()
    if folder is None:
        return None
    abi = folder / ABI_FILE
    libs = [folder / n for n in LIBRARIES.get(sys.platform, ())]
    lib = next((p for p in libs if _real_file(p)), None)
    return (abi, lib) if _real_file(abi) and lib is not None else None


def runtime_present() -> bool:
    """Whether the vosk package is installed with its native library. Finds it without
    importing it."""
    return _runtime_files() is not None


def import_runtime() -> Dict[str, Any]:
    """Load the runtime (inside ``prepare``, under the guard) and return what is used.

    The vosk package's ``__init__`` also imports its model-download helpers (requests,
    urllib3, tqdm, srt). Importing them tries to open a socket (urllib3's IPv6 probe) and to
    read package metadata, which the voice guard refuses, and Kaguya never downloads a model.
    So Kaguya does not import the package: it loads the package's own cffi declaration of the
    native API and the native library, and wraps the five calls it uses (below)."""
    files = _runtime_files()
    if files is None:
        raise v.ProviderFailure("the Vosk runtime is not installed")
    abi, lib_path = files
    spec = importlib.util.spec_from_file_location("kaguya_vosk_abi", str(abi))
    if spec is None or spec.loader is None:
        raise v.ProviderFailure("the Vosk runtime could not be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)       # defines ``ffi`` only; imports nothing else
    ffi = module.ffi
    lib = ffi.dlopen(str(lib_path))
    lib.vosk_set_log_level(-1)
    return {"Model": _model_class(ffi, lib), "KaldiRecognizer": _recognizer_class(ffi, lib)}


def _model_class(ffi, lib):
    class Model:
        """A loaded Vosk model (``vosk_model_new``), freed when released."""

        def __init__(self, model_path: str):
            self._handle = lib.vosk_model_new(str(model_path).encode("utf-8"))
            if self._handle == ffi.NULL:
                raise v.ProviderFailure("the Vosk model could not be loaded")

        def __del__(self):
            if getattr(self, "_handle", None) not in (None, ffi.NULL):
                lib.vosk_model_free(self._handle)
                self._handle = None
    return Model


def _recognizer_class(ffi, lib):
    class KaldiRecognizer:
        """One recogniser for one utterance (``vosk_recognizer_*``), freed when released."""

        def __init__(self, model, rate: float):
            self._handle = lib.vosk_recognizer_new(model._handle, float(rate))
            if self._handle == ffi.NULL:
                raise v.ProviderFailure("the Vosk recogniser could not be created")

        def SetWords(self, enable: bool) -> None:
            lib.vosk_recognizer_set_words(self._handle, 1 if enable else 0)

        def AcceptWaveform(self, data: bytes) -> int:
            done = lib.vosk_recognizer_accept_waveform(self._handle, bytes(data), len(data))
            if done < 0:
                raise v.ProviderFailure("the recogniser could not take the audio")
            return done

        def FinalResult(self) -> str:
            return ffi.string(lib.vosk_recognizer_final_result(self._handle)).decode("utf-8")

        def __del__(self):
            if getattr(self, "_handle", None) not in (None, ffi.NULL):
                lib.vosk_recognizer_free(self._handle)
                self._handle = None
    return KaldiRecognizer


def _real_file(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)


def check_model(models_dir: Path, name: Optional[str]) -> Tuple[v.Availability, Optional[Tuple]]:
    """(availability, load key) for the configured folder. Reads no file: stats only."""
    if not name:
        return v.Availability(False, "no Vosk model folder is configured"), None
    problem = folder_problem(name)
    if problem:
        return v.Availability(False, problem), None
    where = f"{MODELS_FOLDER}/{name}"
    try:
        folder = os.lstat(models_dir)
    except OSError:
        return v.Availability(False, f"the {MODELS_FOLDER} folder of the data directory does "
                              "not exist"), None
    if stat.S_ISLNK(folder.st_mode) or not stat.S_ISDIR(folder.st_mode):
        return v.Availability(False, f"the {MODELS_FOLDER} folder must be a real folder, not a "
                              "link"), None
    path = Path(models_dir) / name
    try:
        info = os.lstat(path)
    except OSError:
        return v.Availability(False, f"{where} is not there"), None
    if stat.S_ISLNK(info.st_mode):
        return v.Availability(False, f"{where} is a link; links are not followed"), None
    if not stat.S_ISDIR(info.st_mode):
        return v.Availability(False, f"{where} is not a folder"), None
    if Path(os.path.realpath(path)).parent != Path(os.path.realpath(models_dir)):
        return v.Availability(False, f"{where} is outside the models folder"), None
    for part in REQUIRED:
        inner = path / part
        if not _real_file(inner) or not str(os.path.realpath(inner)).startswith(
                str(os.path.realpath(path)) + os.sep):
            return v.Availability(False, f"{where} is not a Vosk model (no {part})"), None
    return v.Availability(True), (str(os.path.realpath(path)), info.st_mtime_ns)


def unload() -> None:
    _LOADED.clear()


class VoskSpeechToText(v.SpeechToText):
    name = NAME
    capabilities = frozenset({"confidence", "word_timing"})

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        config = config or {}
        self.models_dir = Path(config.get("models_dir") or "/nonexistent-kaguya-models")
        self.model = config.get("model")
        self._api: Optional[Dict[str, Any]] = None
        self._key: Optional[Tuple] = None

    def available(self) -> v.Availability:
        if not runtime_present():
            return v.Availability(False, "the Vosk speech-to-text runtime (the vosk package) "
                                  "is not installed; see docs/VOICE.md")
        return check_model(self.models_dir, self.model)[0]

    def prepare(self) -> None:
        state, key = check_model(self.models_dir, self.model)
        if not state.available:
            raise v.ProviderFailure(state.reason)
        try:
            self._api = import_runtime()
        except Exception as exc:
            raise v.ProviderFailure(f"the Vosk runtime could not be loaded ({type(exc).__name__})")
        if key not in _LOADED:
            _LOADED.clear()
            try:
                _LOADED[key] = self._api["Model"](model_path=key[0])
            except Exception as exc:
                raise v.ProviderFailure(f"the Vosk model could not be loaded "
                                        f"({type(exc).__name__})")
        self._key = key

    def guard_files(self) -> Dict[str, list]:
        """Loading opens no file from Python: Vosk reads its model natively."""
        return {"read": []}

    def discard(self) -> None:
        unload()
        self._key = None

    def transcribe(self, clip: v.Clip, max_seconds: float) -> v.Transcript:
        if self._api is None or self._key not in _LOADED:
            raise v.ProviderFailure("the Vosk model is not loaded")
        if clip.rate <= 0:
            raise v.ProviderFailure("the audio has no sample rate")
        deadline = time.monotonic() + max(0.0, float(max_seconds))
        recognizer = self._api["KaldiRecognizer"](_LOADED[self._key], float(clip.rate))
        try:
            words = getattr(recognizer, "SetWords", None)
            if callable(words):
                words(True)
            for piece in clip.chunks(CHUNK_BYTES):
                if time.monotonic() > deadline:
                    raise v.ProviderTimedOut("transcription took too long")
                recognizer.AcceptWaveform(piece)
                del piece
            if time.monotonic() > deadline:
                raise v.ProviderTimedOut("transcription took too long")
            raw = recognizer.FinalResult()
        finally:
            del recognizer
        if not isinstance(raw, str) or len(raw) > MAX_RESULT_CHARS:
            raise v.ProviderFailure("the recogniser's result was not usable")
        try:
            result = json.loads(raw)
        except ValueError:
            raise v.ProviderFailure("the recogniser's result was not usable")
        text = result.get("text") if isinstance(result, dict) else None
        if not isinstance(text, str):
            raise v.ProviderFailure("the recogniser's result was not usable")
        confs = [float(w["conf"]) for w in (result.get("result") or [])
                 if isinstance(w, dict) and isinstance(w.get("conf"), (int, float))
                 and not isinstance(w.get("conf"), bool)]
        confidence = sum(confs) / len(confs) if confs else 0.0
        return v.Transcript(text, max(0.0, min(1.0, confidence)))
