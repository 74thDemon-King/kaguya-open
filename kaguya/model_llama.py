"""The optional on-device provider: llama.cpp in this process, through llama-cpp-python.

Selected as provider ``llama_cpp`` (docs/MODEL.md). Nothing is bundled: the runtime package
and the model file are the owner's to install and choose, and until both are there this
provider reports itself unavailable and Ask answers deterministically.

**Why in-process llama.cpp.** It runs on Apple silicon with Metal, on Kaguya's Python 3.9,
from one GGUF file the owner names explicitly, with grammar-constrained output (the reply
can only be JSON in Kaguya's schema). There is no server, port or loopback connection.

**The model file** is one GGUF file named by the owner (``kaguya model file NAME``) inside
the data directory's ``models`` folder. Only a plain file name is accepted (no folders,
no ``..``, ending in ``.gguf``). Links are refused, both for the folder and the file, and
so is a resolved location outside that folder. The file must be a regular, readable file
that starts with the GGUF magic. Nothing else is looked for: no folder is listed and no
model is discovered.

**What it does per request.** ``available()`` does only cheap checks: is the runtime
installed (without importing it), and is the configured file valid. ``prepare()``
imports the runtime and loads the model once, keeping it in process memory. The
boundary's guard runs around ``prepare()``. There, beyond what every guarded call may
do (read Python code, the random device and the declared model file), it allows only
loading a native library and opening the null device for writing, which
llama-cpp-python's import does to silence native output (``guard_files``). ``complete()`` accepts only Kaguya's ``Envelope``. It checks
that the request fits the configured context, reads the prompt in steps of
``PREFILL_STEP`` tokens with the deadline checked between steps, then decodes at
temperature 0 (a little higher for a conversational reply) under a JSON grammar built from the envelope's schema, stopping at the
deadline. The loaded context also has llama.cpp's native abort hook, which reads the same
deadline (docs/MODEL.md, "The deadline"). It parses the JSON
and returns it. After every request the runtime's token state is reset, so no prompt is
kept between requests, and no disk cache is ever set. Every failure is a
``ProviderError`` with Kaguya's own wording, and the policy then falls back to the
deterministic answer.

The guard covers Python-level operations. llama.cpp's own native code (its compute
threads, its memory-mapped read of the model file) is below the audit hook. That code
has no network or file-writing path in the calls used here: no ``from_pretrained``, no
server and no disk cache.
"""

from __future__ import annotations

import atexit
import importlib
import importlib.util
import json
import os
import re
import stat
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import model_provider as mp

NAME = "llama_cpp"
RUNTIME_MODULE = "llama_cpp"
MODELS_FOLDER = "models"
CONTEXT_DEFAULT = 4096
CONTEXT_RANGE = (1024, 16384)
MAX_OUTPUT_TOKENS = 512
MAX_OUTPUT_CHARS = 4000
TEMPLATE_MARGIN = 64  # tokens the chat template may add around the messages
# The prompt is read in steps of this many tokens, with the deadline checked between steps,
# so reading a long request can overrun the deadline by at most one small step.
PREFILL_STEP = 64
TASKS = ("interpret", "phrase", "converse")
_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,195}\.gguf$")
SYSTEM = ("You are a formatting component inside Kaguya, a local assistant. You receive one "
          "JSON request with a task, rules, a payload and an output schema. Follow the rules "
          "exactly, use only the payload, and reply with one JSON object that matches the "
          "schema. You cannot act, browse, call tools or remember anything.")
# A conversational reply has its own framing, a little sampling so that it isn't the same
# sentence every time, and a short limit. Interpreting and phrasing stay at temperature 0.
SYSTEMS = {"interpret": SYSTEM, "phrase": SYSTEM, "converse": (
    "You are the voice of Kaguya, a calm, friendly local secretary, in casual conversation with "
    "its owner. You receive one JSON request with the owner's message, facts about yourself, "
    "rules and an output schema. Reply with one JSON object that matches the schema, whose "
    "answer is what Kaguya says. You cannot act, browse, call tools or remember anything.")}
CONVERSE_SAMPLING = {"temperature": 0.6, "top_p": 0.9, "max_tokens": 160}

# The loaded model, in process memory only: {key: llama}. One model at a time.
_LOADED: Dict[Tuple, Any] = {}
# The deadline of the request in progress (none: infinity). The native abort hook reads it.
_DEADLINE = [float("inf")]
# The native abort hooks, kept alive as long as their model: {key: callback}.
_HOOKS: Dict[Tuple, Any] = {}


def _past_deadline(_data=None) -> bool:
    """The native abort hook: llama.cpp calls it while it computes, and stops when it is
    true. It only reads the clock."""
    return time.monotonic() >= _DEADLINE[0]


def file_problem(name: Any) -> Optional[str]:
    """Why ``name`` is not an acceptable model file name, or None."""
    if not isinstance(name, str) or not _FILE.match(name) or ".." in name:
        return ("a model file is a plain file name ending in .gguf (letters, digits, dot, "
                "dash, underscore), inside the models folder of the data directory")
    return None


def runtime_present() -> bool:
    """Whether llama-cpp-python is installed. Finds the package without importing it."""
    try:
        return importlib.util.find_spec(RUNTIME_MODULE) is not None
    except (ImportError, ValueError):
        return False


def import_runtime() -> Dict[str, Any]:
    """Import the runtime (inside ``prepare``, under the guard) and return what is used."""
    root = importlib.import_module(RUNTIME_MODULE)

    def find(attr: str, module: str):
        found = getattr(root, attr, None)
        return found if found is not None else getattr(
            importlib.import_module(f"{RUNTIME_MODULE}.{module}"), attr)
    return {"Llama": find("Llama", "llama"),
            "StoppingCriteriaList": find("StoppingCriteriaList", "llama"),
            "LlamaGrammar": find("LlamaGrammar", "llama_grammar"),
            "Jinja2ChatFormatter": find("Jinja2ChatFormatter", "llama_chat_format"),
            "set_abort_callback": getattr(root, "llama_set_abort_callback", None),
            "abort_callback_type": getattr(root, "ggml_abort_callback", None),
            "version": str(getattr(root, "__version__", "unknown"))}


def install_abort(api: Dict[str, Any], llm, key: Tuple) -> bool:
    """Give the loaded model's context the native abort hook (``llama_set_abort_callback``),
    so llama.cpp itself stops computing once the request's deadline has passed. Whether a
    backend honours it is llama.cpp's; the stepwise prompt read and the per-token stop
    bound the request either way. True when installed."""
    setter, kind = api.get("set_abort_callback"), api.get("abort_callback_type")
    ctx = getattr(getattr(llm, "_ctx", None), "ctx", None)
    if not callable(setter) or kind is None or not ctx:
        return False
    try:
        hook = kind(_past_deadline)
        setter(ctx, hook, None)
    except Exception:
        return False
    _HOOKS[key] = hook
    return True


def check_model(models_dir: Path, name: Optional[str]) -> Tuple[mp.Availability,
                                                                Optional[Tuple]]:
    """(availability, load key) for the configured file. Reads only the file's first four
    bytes, and only after every other check has passed."""
    if not name:
        return mp.Availability(False, "no model file is configured (kaguya model file NAME)",
                               mp.NOT_CONFIGURED), None
    problem = file_problem(name)
    if problem:
        return mp.Availability(False, problem, mp.MODEL_INVALID), None
    where = f"{MODELS_FOLDER}/{name}"
    try:
        folder = os.lstat(models_dir)
    except OSError:
        return mp.Availability(False, f"the {MODELS_FOLDER} folder of the data directory does "
                               "not exist", mp.MODEL_MISSING), None
    if stat.S_ISLNK(folder.st_mode) or not stat.S_ISDIR(folder.st_mode):
        return mp.Availability(False, f"the {MODELS_FOLDER} folder must be a real folder, not a "
                               "link", mp.MODEL_INVALID), None
    path = Path(models_dir) / name
    try:
        info = os.lstat(path)
    except OSError:
        return mp.Availability(False, f"{where} is not there", mp.MODEL_MISSING), None
    if stat.S_ISLNK(info.st_mode):
        return mp.Availability(False, f"{where} is a link; links are not followed",
                               mp.MODEL_INVALID), None
    if Path(os.path.realpath(path)).parent != Path(os.path.realpath(models_dir)):
        return mp.Availability(False, f"{where} is outside the models folder",
                               mp.MODEL_INVALID), None
    if not stat.S_ISREG(info.st_mode):
        return mp.Availability(False, f"{where} is not a regular file", mp.MODEL_INVALID), None
    if not os.access(path, os.R_OK):
        return mp.Availability(False, f"{where} is not readable", mp.MODEL_INVALID), None
    try:
        with open(path, "rb") as fh:
            magic = fh.read(4)
    except OSError:
        return mp.Availability(False, f"{where} could not be read", mp.MODEL_INVALID), None
    if magic != b"GGUF":
        return mp.Availability(False, f"{where} is not a GGUF model file",
                               mp.MODEL_INVALID), None
    return mp.Availability(True, "", mp.READY), (str(os.path.realpath(path)), info.st_size,
                                                 info.st_mtime_ns)


def json_schema(envelope: mp.Envelope) -> Dict[str, Any]:
    """The JSON schema the grammar enforces, from the envelope's schema of type names."""
    strings = {"type": "array", "items": {"type": "string"}}
    nullable = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    props: Dict[str, Any] = {}
    for key, kind in envelope.schema.items():
        if key == "uncertainty":
            props[key] = {"type": "string", "enum": ["low", "medium", "high"]}
        elif key == "candidates":
            props[key] = {"type": "array", "items": {
                "type": "object", "properties": {"intent": {"type": "string"}, "slots": {
                    "type": "object", "additionalProperties": {"type": "string"}}},
                "required": ["intent", "slots"], "additionalProperties": False}}
        elif kind == "list":
            props[key] = strings
        elif kind == "dict":
            props[key] = {"type": "object", "additionalProperties": {"type": "string"}}
        elif "NoneType" in kind:
            props[key] = nullable
        else:
            props[key] = {"type": "string"}
    return {"type": "object", "properties": props, "required": sorted(props),
            "additionalProperties": False}


_PLACEHOLDERS = ("", "none", "null", "n/a")


def _nulls(out: Dict[str, Any], envelope: mp.Envelope) -> Dict[str, Any]:
    """A nullable field written as a placeholder string ("None", "null", "") is null. No
    other value is changed: the policy validates everything."""
    nullable = {k for k, kind in envelope.schema.items() if "NoneType" in kind}
    return {k: (None if k in nullable and isinstance(v, str)
                and v.strip().lower() in _PLACEHOLDERS else v) for k, v in out.items()}


def unload() -> None:
    """Close and drop the loaded model (when the owner changes or disables it, after a
    refused load, and before the interpreter exits, so the runtime frees it cleanly)."""
    models = list(_LOADED.values())
    _LOADED.clear()
    for llm in models:
        close = getattr(llm, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
    del models
    _HOOKS.clear()  # after the contexts that point to them are closed


atexit.register(unload)


class LlamaCppProvider:
    name = NAME

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        config = config or {}
        self.models_dir = Path(config.get("models_dir") or "/nonexistent-kaguya-models")
        self.model_file = config.get("model_file")
        ctx = config.get("context_tokens")
        self.context_tokens = ctx if isinstance(ctx, int) and not isinstance(ctx, bool) and \
            CONTEXT_RANGE[0] <= ctx <= CONTEXT_RANGE[1] else CONTEXT_DEFAULT
        self._api: Optional[Dict[str, Any]] = None
        self._key: Optional[Tuple] = None

    # -- availability: cheap, imports nothing ---------------------------------------------

    def available(self) -> mp.Availability:
        if not runtime_present():
            return mp.Availability(False, "the llama.cpp runtime (llama-cpp-python) is not "
                                   "installed; see docs/MODEL.md", mp.RUNTIME_MISSING)
        state, _ = check_model(self.models_dir, self.model_file)
        return state

    # -- loading, once, under the guard ----------------------------------------------------

    def prepare(self) -> None:
        state, key = check_model(self.models_dir, self.model_file)
        if not state.available:
            raise mp.ProviderError(state.reason)
        key = key + (self.context_tokens,)
        try:
            self._api = import_runtime()
        except Exception as exc:
            raise mp.ProviderError(f"the llama.cpp runtime could not be loaded "
                                   f"({type(exc).__name__})")
        if key not in _LOADED:
            _LOADED.clear()
            try:
                _LOADED[key] = self._api["Llama"](
                    model_path=key[0], n_ctx=self.context_tokens, n_gpu_layers=-1, seed=0,
                    use_mlock=False, embedding=False, verbose=False)
            except Exception as exc:
                raise mp.ProviderError(f"the model could not be loaded ({type(exc).__name__})")
            install_abort(self._api, _LOADED[key], key)
        self._key = key

    def guard_files(self) -> Dict[str, list]:
        """What the guard lets this provider open: the validated model file, re-checked now
        (read-only; llama.cpp maps it natively), and the null device while loading, which
        llama-cpp-python opens for writing at import to silence native output. Nothing
        else: no other file, folder or write."""
        state, key = check_model(self.models_dir, self.model_file)
        return {"read": [key[0]] if state.available else [],
                "write_while_loading": [os.devnull]}

    def discard(self) -> None:
        unload()
        self._key = None

    # -- one bounded request ---------------------------------------------------------------

    def complete(self, envelope: mp.Envelope, max_seconds: float) -> Dict[str, Any]:
        deadline = time.monotonic() + max(0.0, float(max_seconds))
        if not isinstance(envelope, mp.Envelope) or envelope.version != mp.ENVELOPE_VERSION \
                or envelope.task not in TASKS:
            raise mp.ProviderError("only Kaguya's request envelope is accepted")
        llm = _LOADED.get(self._key) if self._key else None
        if llm is None or self._api is None:
            raise mp.ProviderError("the model is not loaded")
        _DEADLINE[0] = deadline
        try:
            return self._run(llm, envelope, deadline)
        finally:
            _DEADLINE[0] = float("inf")
            reset = getattr(llm, "reset", None)
            if callable(reset):
                reset()  # forget this prompt's tokens: nothing is kept between requests

    def _prompt(self, llm, user: str, task: str = "phrase") -> Tuple[str, list]:
        messages = [{"role": "system", "content": SYSTEMS[task]}, {"role": "user", "content": user}]
        template = (getattr(llm, "metadata", None) or {}).get("tokenizer.chat_template")
        if not template:
            raise mp.ProviderError("the model file has no chat template")
        try:
            def text(token: int) -> str:
                try:  # special tokens (end of sequence) only have text when asked for
                    raw = llm.detokenize([token], special=True)
                except TypeError:
                    raw = llm.detokenize([token])
                return raw.decode("utf-8", "ignore")
            fmt = self._api["Jinja2ChatFormatter"](
                template=template, eos_token=text(llm.token_eos()),
                bos_token=text(llm.token_bos()), add_generation_prompt=True)
            out = fmt(messages=messages)
        except mp.ProviderError:
            raise
        except Exception as exc:
            raise mp.ProviderError(f"the model's chat template could not be applied "
                                   f"({type(exc).__name__})")
        stop = out.stop if isinstance(out.stop, list) else ([out.stop] if out.stop else [])
        # An empty stop string would end decoding before the first token; the runtime stops
        # at the end-of-sequence token by itself.
        return out.prompt, [x for x in stop if isinstance(x, str) and x]

    @staticmethod
    def _prefill(llm, ids: list, deadline: float) -> None:
        """Read the prompt in steps of PREFILL_STEP tokens, checking the deadline before each
        step. llama-cpp-python's own completion reads the whole prompt in one uninterrupted
        call, before any stopping check, which is how a long request could run far past its
        deadline."""
        evaluate = getattr(llm, "eval", None)
        if not callable(evaluate):
            raise mp.ProviderError("the runtime cannot read a request step by step")
        for i in range(0, len(ids), PREFILL_STEP):
            if time.monotonic() >= deadline:
                raise mp.ProviderTimeout()
            try:
                evaluate(ids[i:i + PREFILL_STEP])
            except Exception as exc:
                if time.monotonic() >= deadline:
                    raise mp.ProviderTimeout()  # the native hook stopped it
                raise mp.ProviderError(f"the model could not read the request "
                                       f"({type(exc).__name__})")
        if time.monotonic() >= deadline:
            raise mp.ProviderTimeout()

    def _run(self, llm, envelope: mp.Envelope, deadline: float) -> Dict[str, Any]:
        prompt, stop = self._prompt(llm, envelope.to_json(), envelope.task)
        ids = list(llm.tokenize(prompt.encode("utf-8"), add_bos=False, special=True))
        tokens = len(ids)
        if tokens + TEMPLATE_MARGIN + MAX_OUTPUT_TOKENS > self.context_tokens:
            raise mp.ProviderError(f"the request needs about {tokens + TEMPLATE_MARGIN} tokens, "
                                   f"more than the configured context of "
                                   f"{self.context_tokens} allows")
        if time.monotonic() >= deadline:
            raise mp.ProviderTimeout()
        try:
            grammar = self._api["LlamaGrammar"].from_json_schema(
                json.dumps(json_schema(envelope)), verbose=False)
        except Exception as exc:
            raise mp.ProviderError(f"the output grammar could not be built "
                                   f"({type(exc).__name__})")

        self._prefill(llm, ids, deadline)

        sampling = {"max_tokens": MAX_OUTPUT_TOKENS, "temperature": 0.0, "top_p": 1.0, "seed": 0}
        if envelope.task == "converse":
            sampling.update(CONVERSE_SAMPLING, seed=int.from_bytes(os.urandom(4), "little") >> 1)

        def past_deadline(_ids, _logits) -> bool:
            return time.monotonic() >= deadline
        try:
            # The prompt is given as the tokens just read, so the runtime finds them all
            # cached and starts sampling at once; each new token is then checked against
            # the deadline (and the native hook stops a token's compute past it).
            result = llm.create_completion(
                prompt=ids, stop=stop, grammar=grammar, **sampling,
                stopping_criteria=self._api["StoppingCriteriaList"]([past_deadline]))
        except Exception:
            if time.monotonic() >= deadline:
                raise mp.ProviderTimeout()  # the native hook stopped it
            raise
        if time.monotonic() >= deadline:
            raise mp.ProviderTimeout()
        try:
            choice = result["choices"][0]
            text, finish = choice["text"], choice.get("finish_reason")
        except (KeyError, IndexError, TypeError):
            raise mp.ProviderError("the runtime returned no completion")
        if not isinstance(text, str):
            raise mp.ProviderError("the runtime returned no completion")
        if finish == "length":
            raise mp.ProviderError("the model's output was cut off at the token limit")
        if len(text) > MAX_OUTPUT_CHARS:
            raise mp.ProviderError("the model's output was too long")
        try:
            out = json.loads(text)
        except ValueError:
            raise mp.ProviderError("the model's output was not valid JSON")
        if not isinstance(out, dict):
            raise mp.ProviderError("the model's output was not a JSON object")
        return _nulls(out, envelope)


mp.register(NAME, LlamaCppProvider)
