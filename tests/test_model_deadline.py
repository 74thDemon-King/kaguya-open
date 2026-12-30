"""The model call's wall-clock deadline (Milestone 22, part 1).

The hang this fixes: llama-cpp-python's ``create_completion`` reads the whole prompt in one
uninterrupted ``eval`` before its first stopping check, so a long request ran far past the
deadline, and the first request's model load was not counted at all. Now the provider reads
the prompt itself in steps of ``PREFILL_STEP`` tokens with the deadline checked between
steps, gives the native context an abort hook that reads the same deadline, keeps the
per-token stop, and the boundary counts loading inside the one budget.

Everything here uses the fake runtime of ``test_model_llama``. The one test with the real
runtime and model is opt-in: ``KAGUYA_MODEL_DEADLINE_REAL=1`` together with
``KAGUYA_MODEL_SMOKE_DIR`` and ``KAGUYA_MODEL_SMOKE_FILE``.
"""

import os
import time
import unittest
from pathlib import Path

from kaguya import model_llama as ml, model_policy as mpol, model_provider as mp

from .test_model import STATE_Q
from .test_model_llama import FakeLlama, LlamaCase, citing

REAL = os.environ.get("KAGUYA_MODEL_DEADLINE_REAL") == "1"
SMOKE_DIR = os.environ.get("KAGUYA_MODEL_SMOKE_DIR")
SMOKE_FILE = os.environ.get("KAGUYA_MODEL_SMOKE_FILE")


def slow_read(seconds):
    def read(llama, tokens):
        time.sleep(seconds)
    return read


class PrefillTest(LlamaCase):
    def test_the_prompt_is_read_in_small_steps_and_then_sampled_from_the_cache(self):
        r = self.ask_now(STATE_Q)
        self.assertEqual(r["assistance"]["mode"], "model_phrased", r["assistance"])
        llm = self.runtime.llama
        self.assertGreater(len(llm.read), 1)
        self.assertTrue(all(n <= ml.PREFILL_STEP for n in llm.read))
        [(prompt, kw)] = llm.calls
        self.assertEqual(sum(llm.read), len(llm.tokenize(prompt.encode())))
        self.assertIn("stopping_criteria", kw)

    def test_a_slow_prompt_read_stops_at_the_deadline(self):
        FakeLlama.on_eval = slow_read(0.05)
        start = time.monotonic()
        r = self.ask_now(STATE_Q, timeout=0.2)
        took = time.monotonic() - start
        self.assert_fell_back(r, STATE_Q, "no answer within 0.2 seconds")
        self.assertLess(took, 0.2 + 0.05 * 3)  # at most about one step past the deadline
        llm = self.runtime.llama
        self.assertEqual(llm.calls, [])  # sampling never started
        self.assertGreaterEqual(llm.resets, 1)  # the prompt's tokens were dropped
        self.assertEqual(ml._DEADLINE, [float("inf")])

    def test_a_native_abort_past_the_deadline_is_a_timeout(self):
        def aborted(llama, tokens):  # llama_decode returning 2 once the hook said stop
            time.sleep(0.12)
            raise RuntimeError("llama_decode returned 2")
        FakeLlama.on_eval = aborted
        r = self.ask_now(STATE_Q, timeout=0.1)
        self.assert_fell_back(r, STATE_Q, "no answer within 0.1 seconds")

    def test_a_read_failure_before_the_deadline_is_a_provider_error(self):
        def broken(llama, tokens):
            raise RuntimeError("llama_decode returned -1 /secret/path")
        FakeLlama.on_eval = broken
        r = self.ask_now(STATE_Q)
        self.assert_fell_back(r, STATE_Q, "could not read the request (RuntimeError)")
        self.assertNotIn("secret", str(r))

    def test_an_abort_during_sampling_is_a_timeout(self):
        def aborts(llama, prompt, kw):
            time.sleep(0.12)
            raise RuntimeError("llama_decode returned 2")
        FakeLlama.behaviour = aborts
        r = self.ask_now(STATE_Q, timeout=0.1)
        self.assert_fell_back(r, STATE_Q, "no answer within 0.1 seconds")

    def test_requests_after_a_timeout_recover(self):
        FakeLlama.on_eval = slow_read(0.05)
        self.assert_fell_back(self.ask_now(STATE_Q, timeout=0.1), STATE_Q, "no answer within")
        FakeLlama.on_eval = None
        for _ in range(2):
            r = self.ask_now(STATE_Q)
            self.assertEqual(r["assistance"]["mode"], "model_phrased", r["assistance"])
        self.assertEqual(len(FakeLlama.loads), 1)  # the model stayed loaded; nothing reloaded

    def test_a_runtime_that_cannot_read_in_steps_is_not_used(self):
        self.addCleanup(setattr, FakeLlama, "eval", FakeLlama.eval)
        del FakeLlama.eval
        r = self.ask_now(STATE_Q)
        self.assert_fell_back(r, STATE_Q, "cannot read a request step by step")


class AbortHookTest(LlamaCase):
    def api(self, calls):
        def setter(ctx, hook, data):
            calls.append((ctx, hook, data))

        class Kind:
            def __init__(self, fn):
                self.fn = fn

            def __call__(self, data):
                return self.fn(data)
        return {"set_abort_callback": setter, "abort_callback_type": Kind}

    def test_the_hook_reads_only_the_request_deadline(self):
        calls = []
        llm = type("L", (), {})()
        llm._ctx = type("C", (), {"ctx": 1234})()
        self.assertTrue(ml.install_abort(self.api(calls), llm, ("k",)))
        [(ctx, hook, data)] = calls
        self.assertEqual((ctx, data), (1234, None))
        self.assertIs(ml._HOOKS[("k",)], hook)
        self.assertFalse(hook(None))  # no request in progress
        ml._DEADLINE[0] = time.monotonic() - 1
        try:
            self.assertTrue(hook(None))
        finally:
            ml._DEADLINE[0] = float("inf")
        ml.unload()
        self.assertEqual(ml._HOOKS, {})

    def test_without_the_native_api_nothing_is_installed(self):
        llm = type("L", (), {})()
        self.assertFalse(ml.install_abort({}, llm, ("k",)))
        self.assertFalse(ml.install_abort(self.api([]), llm, ("k",)))  # no context
        self.assertEqual(ml._HOOKS, {})

    def test_the_deadline_is_cleared_after_every_request(self):
        FakeLlama.behaviour = lambda *a: (_ for _ in ()).throw(ValueError("boom"))
        self.ask_now(STATE_Q)
        self.assertEqual(ml._DEADLINE, [float("inf")])
        FakeLlama.behaviour = citing
        self.ask_now(STATE_Q)
        self.assertEqual(ml._DEADLINE, [float("inf")])


class Loading:
    """A provider whose first load is slow; it records the time it was given."""
    name = "loading"

    def __init__(self, load_seconds):
        self.load_seconds, self.given, self.loaded = load_seconds, [], False

    def available(self):
        return mp.Availability(True)

    def prepare(self):
        if not self.loaded:
            time.sleep(self.load_seconds)
            self.loaded = True

    def complete(self, envelope, max_seconds):
        self.given.append(max_seconds)
        return {"answer": "x"}


class BudgetTest(unittest.TestCase):
    def test_a_slow_first_load_uses_the_budget_and_the_next_call_answers(self):
        p = Loading(0.2)
        start = time.monotonic()
        r = mp.call(p, mpol.envelope("phrase", {}), 0.1)
        self.assertLess(time.monotonic() - start, 0.5)
        self.assertEqual(r.status, mp.TIMEOUT)
        self.assertIn("the model was still loading", r.reason)
        self.assertEqual(p.given, [])  # not asked: no time was left
        r = mp.call(p, mpol.envelope("phrase", {}), 5)
        self.assertEqual(r.status, mp.OK)

    def test_the_provider_gets_what_is_left_of_the_budget(self):
        p = Loading(0.1)
        r = mp.call(p, mpol.envelope("phrase", {}), 1.0)
        self.assertEqual(r.status, mp.OK)
        [given] = p.given
        self.assertLess(given, 0.95)
        self.assertGreaterEqual(r.elapsed, 0.1)  # elapsed counts the load


@unittest.skipUnless(REAL and SMOKE_DIR and SMOKE_FILE and ml.runtime_present(),
                     "opt-in: set KAGUYA_MODEL_DEADLINE_REAL=1, KAGUYA_MODEL_SMOKE_DIR and "
                     "KAGUYA_MODEL_SMOKE_FILE, with llama-cpp-python installed")
class RealModelDeadlineTest(unittest.TestCase):
    """The owner's model, synthetic data only: a long request with a short budget stops on
    time, and the next request answers."""

    def test_timeout_then_recovery(self):
        provider = ml.LlamaCppProvider({"models_dir": Path(SMOKE_DIR),
                                        "model_file": SMOKE_FILE, "context_tokens": 4096})
        self.assertTrue(provider.available().available, provider.available().reason)
        self.addCleanup(ml.unload)
        evidence = [{"id": f"{i:032x}", "kind": "fact", "status": "approved", "notes": [],
                     "ref": f"notes/n{i}.md:1",
                     "text": f"Example item {i} is drafting part {i} of the outline."}
                    for i in range(40)]
        long = {"request": "where are we with Example?",
                "deterministic_answer": "Example: status is drafting the outline.",
                "evidence": evidence, "uncertainty": [], "actions": [],
                "rules": mpol.RULES["phrase"]}
        mp.call(provider, mpol.envelope("phrase", long), 0.001)  # loads; not asked
        start = time.monotonic()
        r = mp.call(provider, mpol.envelope("phrase", long), 1.0)
        took = time.monotonic() - start
        self.assertEqual(r.status, mp.TIMEOUT, r.reason)
        self.assertLess(took, 3.0, "the deadline was not kept")
        short = dict(long, evidence=evidence[:1])
        r = mp.call(provider, mpol.envelope("phrase", short), 60)
        self.assertEqual(r.status, mp.OK, r.reason)
        self.assertIsNone(mpol.check_shape("phrase", r.output))


if __name__ == "__main__":
    unittest.main()
