"""The optional on-device llama.cpp provider (kaguya/model_llama.py), with a fake runtime.

The real runtime is never imported here and no model weights exist: the "model file" is a
few bytes in a temporary folder that start with the GGUF magic, and the runtime is an
in-memory fake with llama-cpp-python's shape. The one smoke test that uses a real runtime
and model is opt-in (``KAGUYA_MODEL_SMOKE_DIR`` and ``KAGUYA_MODEL_SMOKE_FILE``) and never
runs in the normal suite.
"""

import ast
import ctypes
import json
import os
import shutil
import socket
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from kaguya import ask, model_llama as ml, model_policy as mpol, model_provider as mp

from .helpers import temp_dir
from .test_model import STATE_Q, VAGUE_Q, ModelCase, reading, reply
from .sample_projects import TODAY

ROOT = Path(__file__).resolve().parent.parent
GGUF = b"GGUF" + b"\x00" * 60


# --- a fake runtime with llama-cpp-python's shape -------------------------------------------

class FakeLlama:
    loads = []
    behaviour = None  # function(llama, prompt, kwargs) -> completion dict
    on_init = None
    on_eval = None  # function(llama, tokens), while the prompt is read

    def __init__(self, model_path, n_ctx, **kw):
        if FakeLlama.on_init:
            FakeLlama.on_init()
        FakeLlama.loads.append((model_path, n_ctx, kw))
        self.metadata = {"tokenizer.chat_template": "{{ messages }}"}
        self.calls, self.resets = [], 0

    def tokenize(self, data, add_bos=False, special=True):
        # four bytes a token (padded with spaces), so the fake can read back the prompt it is given
        data += b" " * (-len(data) % 4)
        return [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]

    @staticmethod
    def text_of(tokens):
        return b"".join(t.to_bytes(4, "little") for t in tokens).decode("utf-8", "ignore")

    def eval(self, tokens):
        # llama-cpp-python's shape: reads prompt tokens into the context, one batch a call
        self.read = getattr(self, "read", []) + [len(tokens)]
        if FakeLlama.on_eval:
            FakeLlama.on_eval(self, tokens)

    def token_eos(self):
        return 2

    def token_bos(self):
        return 1

    def detokenize(self, tokens, special=False):
        # like llama-cpp-python: special tokens have text only when asked for
        return {1: b"<s>", 2: b"</s>"}[tokens[0]] if special else b""

    def create_completion(self, prompt, **kw):
        if isinstance(prompt, list):  # the tokens Kaguya has already read in steps
            prompt = FakeLlama.text_of(prompt)
        self.calls.append((prompt, kw))
        return FakeLlama.behaviour(self, prompt, kw)

    def reset(self):
        self.resets += 1


class FakeFormatter:
    def __init__(self, template, eos_token, bos_token, add_generation_prompt):
        self.args = (template, eos_token, bos_token, add_generation_prompt)

    def __call__(self, messages):
        text = "".join(f"<{m['role']}>{m['content']}" for m in messages) + "<assistant>"
        return SimpleNamespace(prompt=text, stop=[self.args[1]])  # as llama-cpp-python does


class FakeGrammar:
    @classmethod
    def from_json_schema(cls, schema, verbose=False):
        g = cls()
        g.schema = json.loads(schema)
        return g


class FakeStopping(list):
    def __call__(self, ids, logits):
        return any(f(ids, logits) for f in self)


API = {"Llama": FakeLlama, "StoppingCriteriaList": FakeStopping, "LlamaGrammar": FakeGrammar,
       "Jinja2ChatFormatter": FakeFormatter, "version": "fake"}


def completion(out, finish="stop"):
    text = out if isinstance(out, str) else json.dumps(out)
    return {"choices": [{"text": text, "finish_reason": finish}]}


def citing(llama, prompt, kw):
    env = json.loads(prompt.split("<user>", 1)[1].rsplit("<assistant>", 1)[0])
    ids = [e["id"] for e in env["payload"]["evidence"]]
    return completion(reply(answer="Cedar Archive is exploring labels toward a searchable "
                            "catalogue of old recordings.", evidence_ids=ids))


class FakeRuntime:
    """Patch the runtime in: installed, importable, and recording what it was asked."""

    def __enter__(self):
        FakeLlama.loads, FakeLlama.behaviour, FakeLlama.on_init = [], citing, None
        FakeLlama.on_eval = None
        self.patches = [mock.patch.object(ml, "runtime_present", return_value=True),
                        mock.patch.object(ml, "import_runtime", return_value=API)]
        for p in self.patches:
            p.start()
        ml.unload()
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()
        ml.unload()
        FakeLlama.behaviour = FakeLlama.on_init = FakeLlama.on_eval = None
        return False

    @property
    def llama(self):
        [llm] = ml._LOADED.values()
        return llm


class LlamaCase(ModelCase):
    """A Kaguya fixture whose owner chose the llama_cpp provider and one model file."""

    def setUp(self):
        super().setUp()
        self.models = self.data_dir / "models"
        self.models.mkdir()
        (self.models / "tiny.gguf").write_bytes(GGUF)
        self.book = mpol.ModelSettings(self.policy)
        self.book.set_provider("llama_cpp", True)
        self.book.set_model_file("tiny.gguf", True)
        self.enable()
        self.runtime = FakeRuntime()
        self.runtime.__enter__()
        self.addCleanup(self.runtime.__exit__)

    def ask_now(self, text, timeout=None):
        return mpol.assist(self.policy, text, None, TODAY, ask.respond_deterministic, None,
                           timeout)

    def state(self):
        return mpol.status(self.policy)["state"]


# --- availability and status -----------------------------------------------------------------

class AvailabilityTest(LlamaCase):
    def test_without_the_runtime_the_provider_is_unavailable(self):
        self.runtime.__exit__()  # the real check, with the package made unfindable
        real_find = ml.importlib.util.find_spec
        hidden = mock.patch.object(ml.importlib.util, "find_spec",
                                   lambda name, *a: None if name == "llama_cpp"
                                   else real_find(name, *a))
        hidden.start()
        self.addCleanup(hidden.stop)
        imported_before = "llama_cpp" in sys.modules
        self.assertFalse(ml.runtime_present())
        st = mpol.status(self.policy)
        self.assertEqual((st["state"], st["provider_state"]), ("provider_unavailable",
                                                               mp.RUNTIME_MISSING))
        self.assertIn("llama-cpp-python) is not installed", st["provider_reason"])
        r = self.ask_now(STATE_Q)
        self.assert_fell_back(r, STATE_Q, "is not installed")
        self.assertEqual("llama_cpp" in sys.modules, imported_before)  # nothing was imported
        code, out, _ = self.run_cli("model", "status")
        self.assertIn("State: provider unavailable", out)
        hidden.stop()
        self.runtime.__enter__()

    def test_every_state_is_told_apart(self):
        self.assertEqual(self.state(), "ready")
        self.policy.set_secretary_mode(False)
        self.assertEqual(self.state(), "paused")
        self.policy.set_secretary_mode(True)
        (self.models / "tiny.gguf").unlink()
        self.assertEqual(self.state(), "model_missing")
        (self.models / "tiny.gguf").write_bytes(b"not a model")
        self.assertEqual(self.state(), "model_invalid")
        self.book.set_model_file(None, True)
        self.assertEqual(self.state(), "not_configured")
        self.book.set_enabled(False, True)
        self.assertEqual(self.state(), "disabled")
        self.book.set_enabled(True, True)
        self.book.set_provider("none", True)
        self.assertEqual(self.state(), "provider_unavailable")

    def test_availability_imports_and_loads_nothing(self):
        with mock.patch.object(ml, "import_runtime", side_effect=AssertionError("import")):
            for _ in range(3):
                self.assertTrue(mpol.configured_provider(self.store).available().available)
                mpol.status(self.policy)
        self.assertEqual(FakeLlama.loads, [])

    def test_the_cli_reports_each_state(self):
        for prepare, expect in (
                (lambda: None, "State: ready"),
                (lambda: (self.models / "tiny.gguf").unlink(),
                 "State: provider configured, model missing"),
                (lambda: (self.models / "tiny.gguf").write_bytes(b"xx"),
                 "State: provider configured, model refused"),
                (lambda: self.book.set_model_file(None, True),
                 "State: provider configured, no model file set"),
                (lambda: self.book.set_enabled(False, True), "State: disabled")):
            prepare()
            code, out, _ = self.run_cli("model", "status")
            self.assertEqual(code, 0, out)
            self.assertIn(expect, out)
        code, out, _ = self.run_cli("model", "status", "--json")
        self.assertEqual(json.loads(out)["state"], "disabled")


# --- explicit configuration and the model-path boundary -------------------------------------

class ConfigurationTest(LlamaCase):
    def test_file_and_context_are_owner_settings_with_confirmation_and_audit(self):
        from kaguya.errors import ConfirmationRequired
        with self.assertRaises(ConfirmationRequired):
            self.book.set_model_file("other.gguf")
        with self.assertRaises(ConfirmationRequired):
            self.book.set_context(2048)
        self.assertEqual(self.book.set_context(2048, True), (4096, 2048))
        events = [e.details for e in self.store.audit.read_all()
                  if e.details.get("setting", "").startswith("model.")]
        self.assertIn({"setting": "model.model_file", "from": None, "to": "tiny.gguf"}, events)
        self.assertIn({"setting": "model.context_tokens", "reason": "not confirmed"}, events)
        self.assertIn({"setting": "model.context_tokens", "from": 4096, "to": 2048}, events)
        for bad in (0, 1023, 16385, "lots"):
            with self.assertRaises(mpol.ModelSettingsError):
                self.book.set_context(bad, True)
        self.assertEqual(mpol.provider_config(self.store), {
            "models_dir": self.models, "model_file": "tiny.gguf", "context_tokens": 2048})

    def test_only_plain_gguf_names_are_accepted(self):
        for bad in ("../tiny.gguf", "/tmp/tiny.gguf", "sub/tiny.gguf", "tiny.bin", ".tiny.gguf",
                    "a..b.gguf", "tiny\n.gguf", "tiny.GGUF ", "~/tiny.gguf", "x" * 300 + ".gguf",
                    "tiny.gguf/..", "C:\\tiny.gguf"):
            with self.assertRaises(mpol.ModelSettingsError, msg=bad):
                self.book.set_model_file(bad, True)
        self.assertEqual(mpol.settings(self.store)["model_file"], "tiny.gguf")
        # A hand-edited value outside the rules is ignored.
        self.store.save_settings(model={**mpol.settings(self.store), "model_file": "../x.gguf"})
        self.assertIsNone(mpol.settings(self.store)["model_file"])

    def test_links_folders_unreadable_and_wrong_files_are_refused(self):
        outside = temp_dir(self, "kaguya-outside-")
        (outside / "real.gguf").write_bytes(GGUF)
        source_file = Path(self.source.path) / "notes" / "status.md"
        cases = {
            "out.gguf": lambda p: p.symlink_to(outside / "real.gguf"),
            "src.gguf": lambda p: p.symlink_to(source_file),
            "dir.gguf": lambda p: p.mkdir(),
            "wrong.gguf": lambda p: p.write_bytes(b"PK\x03\x04 not gguf"),
            "empty.gguf": lambda p: p.write_bytes(b""),
            "locked.gguf": lambda p: (p.write_bytes(GGUF), p.chmod(0)),
        }
        for name, make in cases.items():
            make(self.models / name)
            self.book.set_model_file(name, True)
            state = mpol.configured_provider(self.store).available()
            self.assertEqual((state.available, state.code), (False, mp.MODEL_INVALID), name)
            self.assertNotIn(str(outside), state.reason)
            self.assertNotIn(str(self.tmp), state.reason)
        (self.models / "locked.gguf").chmod(0o600)
        # The models folder itself may not be a link either.
        self.book.set_model_file("tiny.gguf", True)
        shutil.rmtree(self.models)
        self.models.symlink_to(outside)
        (outside / "tiny.gguf").write_bytes(GGUF)
        state = mpol.configured_provider(self.store).available()
        self.assertEqual(state.code, mp.MODEL_INVALID)
        self.assertIn("not a link", state.reason)

    def test_a_missing_folder_or_file_is_model_missing(self):
        (self.models / "tiny.gguf").unlink()
        self.assertEqual(mpol.configured_provider(self.store).available().code,
                         mp.MODEL_MISSING)
        shutil.rmtree(self.models)
        state = mpol.configured_provider(self.store).available()
        self.assertEqual(state.code, mp.MODEL_MISSING)
        self.assert_fell_back(self.ask_now(STATE_Q), STATE_Q, "folder of the data directory")

    def test_nothing_is_discovered(self):
        for n in ("a.gguf", "b.gguf"):
            (self.models / n).write_bytes(GGUF)
        self.book.set_model_file(None, True)

        def refuse(*a, **k):
            raise AssertionError("a folder was listed")
        with mock.patch.object(os, "listdir", refuse), mock.patch.object(os, "scandir", refuse), \
                mock.patch.object(Path, "iterdir", refuse), mock.patch.object(Path, "glob", refuse):
            st = mpol.status(self.policy)
            r = self.ask_now(STATE_Q)
        self.assertEqual(st["state"], "not_configured")
        self.assertIn("no model file is configured", r["assistance"]["fallback"])
        self.assertEqual(FakeLlama.loads, [])

    def test_the_cli_configures_file_and_context(self):
        code, out, _ = self.run_cli("model", "file", "other.gguf")
        self.assertNotEqual(code, 0)
        code, out, _ = self.run_cli("model", "file", "other.gguf", "--yes")
        self.assertIn("tiny.gguf -> other.gguf (audited)", out)
        code, out, err = self.run_cli("model", "file", "../x.gguf", "--yes")
        self.assertNotEqual(code, 0)
        self.assertIn("plain file name", out + err)
        code, out, _ = self.run_cli("model", "file", "--clear", "--yes")
        self.assertIn("other.gguf -> None (audited)", out)
        code, out, _ = self.run_cli("model", "context", "8192", "--yes")
        self.assertIn("4096 -> 8192 (audited)", out)
        self.assertEqual(mpol.settings(self.store)["context_tokens"], 8192)


# --- the provider at work, with the fake runtime ----------------------------------------------

class ProviderTest(LlamaCase):
    def test_a_grounded_answer_through_the_real_adapter(self):
        r = self.ask_now(STATE_Q)
        base = self.baseline(STATE_Q)
        self.assertEqual(self.mode(r), "model_phrased", r["assistance"])
        self.assertEqual(r["assistance"]["provider"], "llama_cpp")
        self.assertEqual(r["evidence"], base["evidence"])
        self.assertIn(base["answer"], r["details"][-1])
        [(path, n_ctx, kw)] = FakeLlama.loads
        self.assertEqual((path, n_ctx), (os.path.realpath(self.models / "tiny.gguf"), 4096))
        self.assertFalse(kw["verbose"])
        [(prompt, kw)] = self.runtime.llama.calls
        self.assertEqual((kw["temperature"], kw["max_tokens"]), (0.0, ml.MAX_OUTPUT_TOKENS))
        self.assertEqual(set(kw["grammar"].schema["required"]), set(mpol.SCHEMAS["phrase"]))
        self.assertFalse(kw["grammar"].schema["additionalProperties"])
        self.assertEqual(kw["grammar"].schema["properties"]["uncertainty"]["enum"],
                         ["low", "medium", "high"])
        self.assertEqual(self.runtime.llama.resets, 1)  # the prompt is forgotten

    def test_the_model_is_loaded_once_and_dropped_when_settings_change(self):
        self.ask_now(STATE_Q)
        self.ask_now(STATE_Q)
        self.assertEqual(len(FakeLlama.loads), 1)
        self.book.set_context(2048, True)
        self.assertEqual(ml._LOADED, {})
        self.ask_now(STATE_Q)
        self.assertEqual([x[1] for x in FakeLlama.loads], [4096, 2048])
        self.book.set_enabled(False, True)
        self.assertEqual(ml._LOADED, {})

    def test_only_kaguyas_envelope_is_accepted(self):
        provider = mpol.configured_provider(self.store)
        provider.prepare()
        good = mpol.envelope("phrase", {"x": 1})
        for bad in ({"task": "phrase"}, "please answer",
                    mp.Envelope("phrase", {}, good.schema, version=2),
                    mp.Envelope("browse", {}, good.schema)):
            with self.assertRaises(mp.ProviderError):
                provider.complete(bad, 5)
        self.assertEqual(self.runtime.llama.calls, [])

    def test_malformed_runtime_output_falls_back(self):
        cases = [
            (lambda l, p, k: completion("not json at all"), "not valid JSON"),
            (lambda l, p, k: completion("[1, 2]"), "not a JSON object"),
            (lambda l, p, k: completion('{"answer": "cut'), "not valid JSON"),
            (lambda l, p, k: completion(reply(), finish="length"), "cut off at the token limit"),
            (lambda l, p, k: completion('{"answer": "' + "x" * 5000 + '"}'), "too long"),
            (lambda l, p, k: {"nothing": True}, "no completion"),
            (lambda l, p, k: {"choices": [{"text": None}]}, "no completion"),
            (lambda l, p, k: completion({"answer": "hi"}), "invalid (missing"),
            (lambda l, p, k: completion(reply(evidence_ids=["f" * 32])), "did not provide"),
            (lambda l, p, k: (_ for _ in ()).throw(RuntimeError("ggml says x")),
             "the provider failed (RuntimeError)"),
        ]
        for behaviour, why in cases:
            FakeLlama.behaviour = behaviour
            r = self.ask_now(STATE_Q)
            self.assert_fell_back(r, STATE_Q, why)
            self.assertNotIn("ggml says", json.dumps(r))
        self.assertEqual(self.runtime.llama.resets, len(cases))  # reset after every request

    def test_a_missing_chat_template_or_a_broken_grammar_falls_back(self):
        self.ask_now(STATE_Q)
        self.runtime.llama.metadata = {}
        self.assert_fell_back(self.ask_now(STATE_Q), STATE_Q, "no chat template")
        self.runtime.llama.metadata = {"tokenizer.chat_template": "x"}
        with mock.patch.object(FakeGrammar, "from_json_schema", side_effect=ValueError("x")):
            self.assert_fell_back(self.ask_now(STATE_Q), STATE_Q, "grammar could not be built")

    def test_loading_failures_fall_back(self):
        FakeLlama.on_init = lambda: (_ for _ in ()).throw(ValueError("bad tensor"))
        r = self.ask_now(STATE_Q)
        self.assert_fell_back(r, STATE_Q, "the model could not be loaded (ValueError)")
        with mock.patch.object(ml, "import_runtime", side_effect=ImportError("no metal")):
            self.assert_fell_back(self.ask_now(STATE_Q), STATE_Q,
                                  "runtime could not be loaded (ImportError)")

    def test_the_deadline_stops_decoding_and_late_results_are_discarded(self):
        def obeys(llama, prompt, kw):  # decodes until the stopping criteria say stop
            while not kw["stopping_criteria"]([], None):
                time.sleep(0.01)
            return completion('{"answer": "partial')
        FakeLlama.behaviour = obeys
        start = time.monotonic()
        r = self.ask_now(STATE_Q, timeout=0.1)
        self.assertLess(time.monotonic() - start, 1.0)
        self.assert_fell_back(r, STATE_Q, "no answer within 0.1 seconds")

        def late(llama, prompt, kw):  # ignores the criteria, then returns a valid answer
            time.sleep(0.15)
            return citing(llama, prompt, kw)
        FakeLlama.behaviour = late
        self.assert_fell_back(self.ask_now(STATE_Q, timeout=0.05), STATE_Q, "no answer within")

    def test_a_request_too_large_for_the_context_is_not_decoded(self):
        self.book.set_context(1024, True)
        with mock.patch.object(FakeLlama, "tokenize", lambda self, d, **k: list(range(900))):
            r = self.ask_now(STATE_Q)
        self.assert_fell_back(r, STATE_Q, "more than the configured context of 1024")
        self.assertEqual(self.runtime.llama.calls, [])

    def test_interpretation_and_actions_through_the_adapter(self):
        FakeLlama.behaviour = lambda l, p, k: completion(reading("status",
                                                                 {"project": "Northstar"}))
        r = self.ask_now(VAGUE_Q)
        self.assertEqual(r["assistance"]["interpreted_as"], "where are we with Northstar?")
        before, audit = self.state_of_data(), len(self.store.audit.read_all())
        FakeLlama.behaviour = lambda l, p, k: completion(reading(
            "start", {"commitment": self.agenda.id[:8]}))
        r = self.ask_now("could you kick off the agenda thing")
        self.assertEqual(r["kind"], "action_proposal")
        self.assertEqual((self.state_of_data(), len(self.store.audit.read_all())),
                         (before, audit))
        calls = len(self.runtime.llama.calls)
        r = self.ask_now("start Draft the agenda")  # the rules' own proposal: never sent
        self.assertEqual(len(self.runtime.llama.calls), calls)
        self.assertEqual(r["kind"], "action_proposal")

    def test_secretary_mode_paused_loads_and_asks_nothing(self):
        self.policy.set_secretary_mode(False)
        self.assert_fell_back(self.ask_now(STATE_Q), STATE_Q, "Secretary Mode is paused")
        self.assertEqual((FakeLlama.loads, ml._LOADED), ([], {}))


# --- the guard around loading and decoding ---------------------------------------------------

class GuardTest(LlamaCase):
    def test_network_process_thread_and_write_attempts_are_refused(self):
        target = temp_dir(self, "kaguya-llama-") / "leak.txt"
        import threading
        stop = threading.Event()
        self.addCleanup(stop.set)

        def writes():
            with open(target, "w") as fh:
                fh.write("prompt")
        attempts = {
            "socket.__new__": lambda: socket.socket(),
            "subprocess.Popen": lambda: __import__("subprocess").run(["true"]),
            "os.system": lambda: os.system("true"),
            "open": writes,
            "a thread left running": lambda: threading.Thread(target=stop.wait,
                                                              daemon=True).start(),
            "ctypes.dlopen": lambda: ctypes.CDLL(None),
        }
        for event, attempt in attempts.items():
            def behaviour(llama, prompt, kw, attempt=attempt):
                try:
                    attempt()
                except PermissionError:
                    pass
                return citing(llama, prompt, kw)
            FakeLlama.behaviour = behaviour
            r = self.ask_now(STATE_Q)
            self.assert_fell_back(r, STATE_Q, "the provider tried to use")
            self.assertIn(event, r["assistance"]["fallback"])
        stop.set()
        self.assertFalse(target.exists())

    def test_loading_may_open_a_native_library_but_nothing_else(self):
        FakeLlama.on_init = lambda: ctypes.CDLL(None)  # what loading a runtime does
        self.assertEqual(self.mode(self.ask_now(STATE_Q)), "model_phrased")
        ml.unload()

        def phone_home():
            try:
                socket.getaddrinfo("localhost", 80)
            except PermissionError:
                pass
        FakeLlama.on_init = phone_home
        r = self.ask_now(STATE_Q)
        self.assert_fell_back(r, STATE_Q, "while loading; nothing was asked")
        self.assertEqual(ml._LOADED, {})  # a refused load keeps nothing

    def test_no_source_folder_or_other_file_is_opened(self):
        opened = []

        def record(event, args):
            if RECORDING and event == "open" and isinstance(args[0], str):
                opened.append(args[0])
        _hooks.append(record)
        global RECORDING
        RECORDING = True
        try:
            self.ask_now(STATE_Q)
            self.ask_now(VAGUE_Q)
        finally:
            RECORDING = False
        roots = [os.path.realpath(self.source.path), os.path.realpath(self.cedar.path)]
        for path in opened:
            real = os.path.realpath(path)
            self.assertFalse(any(real.startswith(r) for r in roots), path)
        model_reads = [p for p in opened if p.endswith(".gguf")]
        self.assertTrue(model_reads)  # the magic check
        self.assertTrue(all(os.path.realpath(p) == os.path.realpath(self.models / "tiny.gguf")
                            for p in model_reads))


RECORDING = False
_hooks = []


def _dispatch(event, args):
    for h in list(_hooks):
        h(event, args)


sys.addaudithook(_dispatch)


# --- nothing kept, nothing written ------------------------------------------------------------

class PersistenceTest(LlamaCase):
    def test_queries_write_and_audit_nothing(self):
        before = self.state_of_data()
        audit = len(self.store.audit.read_all())
        models = sorted(p.name for p in self.models.iterdir())
        for q in (STATE_Q, VAGUE_Q, "where are we with Northstar?"):
            self.ask_now(q)
        FakeLlama.behaviour = lambda l, p, k: completion("garbage")
        self.ask_now(STATE_Q)
        self.assertEqual(self.state_of_data(), before)
        self.assertEqual(len(self.store.audit.read_all()), audit)
        self.assertEqual(sorted(p.name for p in self.models.iterdir()), models)

    def test_the_module_has_no_write_network_process_or_cache_code(self):
        src = (ROOT / "kaguya" / "model_llama.py").read_text()
        tree = ast.parse(src)
        mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)
                for a in n.names}
        mods |= {(n.module or "").split(".")[0] for n in ast.walk(tree)
                 if isinstance(n, ast.ImportFrom) and n.level == 0}
        self.assertLessEqual(mods, {"__future__", "atexit", "importlib", "json", "os", "re",
                                    "stat", "time", "pathlib", "typing"})
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        names |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        for bad in ("from_pretrained", "set_cache", "LlamaDiskCache", "LlamaRAMCache",
                    "save_state", "write", "write_text", "write_bytes", "mkdir", "audit",
                    "Thread", "Popen", "system", "socket", "listdir", "scandir", "glob",
                    "iterdir", "walk", "save_settings"):
            self.assertNotIn(bad, names, bad)
        opens = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == "open"]
        self.assertEqual(len(opens), 1)
        self.assertEqual(opens[0].args[1].value, "rb")  # the four-byte magic check
        self.assertIn("mp.register(NAME, LlamaCppProvider)", src)


# --- opt-in smoke test against a real, explicitly configured local model ---------------------

SMOKE_DIR = os.environ.get("KAGUYA_MODEL_SMOKE_DIR")
SMOKE_FILE = os.environ.get("KAGUYA_MODEL_SMOKE_FILE")


@unittest.skipUnless(SMOKE_DIR and SMOKE_FILE and ml.runtime_present(),
                     "opt-in: set KAGUYA_MODEL_SMOKE_DIR and KAGUYA_MODEL_SMOKE_FILE, with "
                     "llama-cpp-python installed")
class RealModelSmokeTest(unittest.TestCase):
    """Runs only when the owner asks: one synthetic phrase request, no Kaguya data."""

    def test_one_synthetic_request(self):
        provider = ml.LlamaCppProvider({"models_dir": Path(SMOKE_DIR),
                                        "model_file": SMOKE_FILE, "context_tokens": 4096})
        self.assertTrue(provider.available().available, provider.available().reason)
        payload = {"request": "where are we with Example?",
                   "deterministic_answer": "Example: status is drafting the outline.",
                   "evidence": [{"id": "0" * 32, "kind": "fact", "text": "status: drafting "
                                 "the outline", "ref": "notes/a.md:3", "notes": [],
                                 "status": "approved"}],
                   "uncertainty": [], "actions": [], "rules": mpol.RULES["phrase"]}
        r = mp.call(provider, mpol.envelope("phrase", payload), 60)
        self.assertEqual(r.status, mp.OK, r.reason)
        self.assertIsNone(mpol.check_shape("phrase", r.output))
        self.assertIsNone(r.output["clarification"])
        self.assertIsNone(r.output["refusal"])
        self.assertTrue(set(r.output["evidence_ids"]) <= {"0" * 32}, r.output)
        ml.unload()  # closed before the interpreter exits


# --- each check on its own (gaps found by the mutation run) ----------------------------------

class CheckTest(LlamaCase):
    def reason(self):
        state = mpol.configured_provider(self.store).available()
        self.assertFalse(state.available)
        return state.code, state.reason

    def test_a_link_inside_the_folder_is_refused_too(self):
        (self.models / "alias.gguf").symlink_to(self.models / "tiny.gguf")
        self.book.set_model_file("alias.gguf", True)
        self.assertEqual(self.reason(), (mp.MODEL_INVALID,
                                         "models/alias.gguf is a link; links are not followed"))

    def test_each_refusal_names_its_own_reason(self):
        (self.models / "dir.gguf").mkdir()
        self.book.set_model_file("dir.gguf", True)
        self.assertEqual(self.reason()[1], "models/dir.gguf is not a regular file")
        (self.models / "locked.gguf").write_bytes(GGUF)
        (self.models / "locked.gguf").chmod(0)
        self.book.set_model_file("locked.gguf", True)
        try:
            self.assertEqual(self.reason()[1], "models/locked.gguf is not readable")
        finally:
            (self.models / "locked.gguf").chmod(0o600)

    def test_prepare_checks_the_file_again(self):
        provider = mpol.configured_provider(self.store)
        self.assertTrue(provider.available().available)
        (self.models / "tiny.gguf").unlink()  # removed between the check and the load
        with self.assertRaises(mp.ProviderError):
            provider.prepare()
        self.assertEqual(FakeLlama.loads, [])

    def test_a_provider_that_stops_at_its_deadline_is_a_timeout(self):
        class Stops:
            name = "stops"

            def available(self):
                return mp.Availability(True)

            def complete(self, envelope, max_seconds):
                raise mp.ProviderTimeout()
        r = mp.call(Stops(), mpol.envelope("phrase", {}), 30)
        self.assertEqual((r.status, r.reason), (mp.TIMEOUT, "no answer within 30 seconds"))

    def test_a_hand_edited_context_is_ignored(self):
        for bad in (99999, 10, "big", True):
            self.store.save_settings(model={**mpol.settings(self.store), "context_tokens": bad})
            self.assertEqual(mpol.settings(self.store)["context_tokens"], 4096, bad)


# --- the guard's file rules while loading and answering ---------------------------------------

class LoadingScopeTest(LlamaCase):
    """What the real runtime does while loading is allowed; nothing else is."""

    def model_path(self):
        return os.path.realpath(self.models / "tiny.gguf")

    def load_with(self, during_init=None, during_import=None):
        real_import = ml.import_runtime

        def importing():
            if during_import:
                during_import()
            return API
        FakeLlama.on_init = during_init
        with mock.patch.object(ml, "import_runtime", importing):
            return self.ask_now(STATE_Q)

    def test_the_real_loading_operations_are_allowed(self):
        def like_llama_cpp_import():  # llama_cpp/_utils.py at import time
            with open(os.devnull, "w") as out:
                out.write("")
            with open("/dev/urandom", "rb") as rnd:
                rnd.read(4)
            import json as _json  # reading Python code
            _json.dumps({})

        def like_llama_init():  # reading the validated model file, read-only
            with open(self.model_path(), "rb") as fh:
                fh.read(4)
        r = self.load_with(like_llama_init, like_llama_cpp_import)
        self.assertEqual(r["assistance"]["mode"], "model_phrased", r["assistance"])
        self.assertEqual(len(ml._LOADED), 1)

    def test_the_null_device_is_writable_only_while_loading(self):
        def writes_devnull(llama, prompt, kw):
            with open(os.devnull, "w") as out:
                out.write("x")
            return citing(llama, prompt, kw)
        FakeLlama.behaviour = writes_devnull
        r = self.ask_now(STATE_Q)
        self.assert_fell_back(r, STATE_Q, "open for writing")

    def test_other_reads_while_loading_are_refused_and_nothing_is_kept(self):
        other = self.models / "other.gguf"
        other.write_bytes(GGUF)
        source_file = Path(self.source.path) / "notes" / "status.md"
        outside = temp_dir(self, "kaguya-outside-") / "notes.txt"
        outside.write_text("private")
        source_code = Path(self.source.path) / "notes" / "helper.py"
        source_code.write_text("SECRET = 1\n")
        for path in (source_file, other, outside, self.data_dir / "settings.json",
                     Path(self.cedar.path) / "ideas" / "concepts.md", source_code):
            def reads(path=path):
                try:
                    with open(path, "rb") as fh:
                        fh.read()
                except PermissionError:
                    pass
            ml.unload()
            r = self.load_with(reads)
            self.assert_fell_back(r, STATE_Q, "open of a file that is not code or the "
                                              "configured model")
            self.assertIn("while loading", r["assistance"]["fallback"])
            self.assertEqual(ml._LOADED, {}, path)

    def test_reads_while_answering_are_refused_too(self):
        source_file = Path(self.source.path) / "notes" / "status.md"

        def peeks(llama, prompt, kw):
            try:
                open(source_file).read()
            except PermissionError:
                pass
            return citing(llama, prompt, kw)
        FakeLlama.behaviour = peeks
        self.assert_fell_back(self.ask_now(STATE_Q), STATE_Q, "not code or the configured model")

    def test_writes_deletes_renames_network_processes_and_threads_while_loading(self):
        import threading
        target = temp_dir(self, "kaguya-llama-") / "x.txt"
        target.write_text("x")
        stop = threading.Event()
        self.addCleanup(stop.set)

        def write():
            with open(target, "a") as fh:
                fh.write("prompt")
        def write_descriptor():
            with open(os.dup(2), "w") as fh:
                fh.write("")
        attempts = {
            "open for writing": write,
            "open for writing ": write_descriptor,
            "os.remove": lambda: os.remove(target),
            "os.rename": lambda: os.rename(target, str(target) + ".2"),
            "socket.__new__": lambda: socket.socket(),
            "socket.getaddrinfo": lambda: socket.getaddrinfo("localhost", 80),
            "subprocess.Popen": lambda: __import__("subprocess").run(["true"]),
            "os.system": lambda: os.system("true"),
            "a listing of a folder that is not code": lambda: os.listdir(self.models),
            "a thread left running": lambda: threading.Thread(target=stop.wait,
                                                              daemon=True).start(),
        }
        for why, attempt in attempts.items():
            def init(attempt=attempt):
                try:
                    attempt()
                except PermissionError:
                    pass
            ml.unload()
            r = self.load_with(init)
            self.assert_fell_back(r, STATE_Q, why.strip())
            self.assertEqual(ml._LOADED, {}, why)
        stop.set()
        self.assertEqual(target.read_text(), "x")

    def test_a_provider_may_not_declare_other_writes_or_linked_models(self):
        provider = mpol.configured_provider(self.store)
        env = mpol.envelope("phrase", {})
        with mock.patch.object(provider, "guard_files", return_value={
                "read": [], "write_while_loading": [str(self.data_dir / "log.txt")]}):
            r = mp.call(provider, env, 5)
        self.assertEqual(r.status, mp.REFUSED)
        self.assertIn("only the null device", r.reason)
        (self.models / "alias.gguf").symlink_to(self.models / "tiny.gguf")
        with mock.patch.object(provider, "guard_files", return_value={
                "read": [str(self.models / "alias.gguf")], "write_while_loading": []}):
            r = mp.call(provider, env, 5)
        self.assertIn("not a regular file", r.reason)
        self.assertEqual(FakeLlama.loads, [])

    def test_the_declared_read_is_the_validated_model_only(self):
        provider = mpol.configured_provider(self.store)
        self.assertEqual(provider.guard_files(), {"read": [self.model_path()],
                                                  "write_while_loading": [os.devnull]})
        (self.models / "tiny.gguf").write_bytes(b"not gguf")
        self.assertEqual(provider.guard_files()["read"], [])

    def test_no_bytecode_is_written_and_other_threads_are_not_watched(self):
        import threading
        seen = {}
        outside = temp_dir(self, "kaguya-llama-") / "other-thread.txt"

        def init():
            seen["bytecode"] = sys.dont_write_bytecode

            def other():  # e.g. the desktop server answering another request
                with open(outside, "w") as fh:
                    fh.write("ok")
            t = threading.Thread(target=other)
            t.start()
            t.join()
        before = sys.dont_write_bytecode
        self.addCleanup(setattr, sys, "dont_write_bytecode", before)
        sys.dont_write_bytecode = False
        r = self.load_with(init)
        self.assertEqual(r["assistance"]["mode"], "model_phrased", r["assistance"])
        self.assertEqual((seen["bytecode"], sys.dont_write_bytecode), (True, False))
        self.assertEqual(outside.read_text(), "ok")

    def test_placeholder_nulls_and_clean_stops(self):
        def placeholders(llama, prompt, kw):
            out = json.loads(citing(llama, prompt, kw)["choices"][0]["text"])
            return completion({**out, "clarification": "None", "refusal": "null"})
        FakeLlama.behaviour = placeholders
        r = self.ask_now(STATE_Q)
        self.assertEqual(r["assistance"]["mode"], "model_phrased", r["assistance"])
        [(prompt, kw)] = self.runtime.llama.calls
        self.assertEqual(kw["stop"], ["</s>"])  # never an empty stop string
        self.assertEqual(ml._nulls({"answer": "None", "clarification": " NULL "},
                                   mpol.envelope("phrase", {})),
                         {"answer": "None", "clarification": None})

    def test_an_end_token_without_text_is_not_a_stop_string(self):
        self.addCleanup(setattr, FakeLlama, "detokenize", FakeLlama.detokenize)
        FakeLlama.detokenize = lambda self, tokens, special=False: b""
        r = self.ask_now(STATE_Q)
        self.assertEqual(r["assistance"]["mode"], "model_phrased", r["assistance"])
        [(prompt, kw)] = self.runtime.llama.calls
        self.assertEqual(kw["stop"], [])

    def test_unload_closes_the_model(self):
        self.ask_now(STATE_Q)
        llm = self.runtime.llama
        closed = []
        llm.close = lambda: closed.append(True)
        ml.unload()
        self.assertEqual((closed, ml._LOADED), ([True], {}))
