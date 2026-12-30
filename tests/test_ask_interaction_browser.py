"""The Ask request lifecycle in the real page (headless Chrome, where installed).

Each script submits as the owner would and records what the page shows at each moment:
the question at once, the field and button locked, the quiet "considering" line, one
request only, then the reply exactly as the server gave it, or a plain error, and the
field always restored. Failures are simulated in the page by answering /api/ask with a
stub (server error, refusal, malformed reply, rejected request, timeout); the success
path uses the real server and its real reply. Nothing here changes stored data."""

import json
import os
import unittest

from . import test_command_center_browser as cc
from .test_desktop_interface import CHROME

QUESTION = "What should I focus on today?"

# Shared by every script: a fetch layer that can delay the real reply or replace it for
# /api/ask, a live-region recorder, and one snapshot of the page's Ask state.
ASK = cc.COMMON + r"""
  out.status = [];
  const statusNode = document.getElementById("ask-status");
  new MutationObserver(() => { if (statusNode.textContent) out.status.push(statusNode.textContent); })
    .observe(statusNode, { childList: true, characterData: true, subtree: true });
  let stub = null;            // (init) => Promise<Response>, replaces /api/ask
  let delay = 0;              // ms to hold the real reply
  const inner = window.fetch;
  window.fetch = (url, init) => {
    if (String(url) === "/api/ask") {
      out.askCalls = (out.askCalls || 0) + 1;
      if (stub) return stub(init);
      if (delay) return new Promise((ok, no) => setTimeout(() => inner(url, init).then(ok, no), delay));
    }
    return inner(url, init);
  };
  // Milestone 20: Ask is an overlay above the core, opened from the top bar.
  document.querySelector('.opener[data-overlay="ask"]').click();
  const form = document.getElementById("ask-form");
  const input = document.getElementById("ask-input");
  const send = form.querySelector('button[type="submit"]');
  const region = document.getElementById("answer");
  const snap = () => {
    const asked = region.querySelector(".asked");
    const pending = region.querySelector(".answer.pending");
    const box = region.querySelector(".answer:not(.pending)");
    const mark = region.querySelector(".considering-mark");
    return {
      asked: asked ? asked.textContent : null,
      pending: pending ? pending.textContent : null,
      pendingHidden: pending ? pending.getAttribute("aria-hidden") : null,
      markAnimation: mark ? getComputedStyle(mark).animationName : null,
      failed: !!region.querySelector(".answer.failed"),
      lead: box ? box.querySelector(".lead").textContent : null,
      error: box && box.querySelector(".message.error") ? box.querySelector(".message.error").textContent : null,
      context: box ? [...box.querySelectorAll(".context > li")].map((li) => li.textContent) : [],
      hiddenLists: box ? [...box.querySelectorAll(".fold.hidden > ul")].map((ul) =>
        [...ul.querySelectorAll("li")].map((li) => li.textContent)) : [],
      toggles: box ? [...box.querySelectorAll(".controls button")].map((b) => b.textContent) : [],
      assistance: box && box.querySelector(".assistance") ? box.querySelector(".assistance").textContent : null,
      inputDisabled: input.disabled, sendDisabled: send.disabled, value: input.value,
      busy: region.getAttribute("aria-busy"), formBusy: form.getAttribute("aria-busy"),
      status: statusNode.textContent, focusOnInput: document.activeElement === input,
      voice: document.getElementById("st-voice").textContent,
      pageState: document.body.dataset.state || null,
    };
  };
  const json = (status, body) => Promise.resolve(new Response(
    typeof body === "string" ? body : JSON.stringify(body),
    { status, headers: { "Content-Type": "application/json" } }));
  const ask = (text) => { input.focus(); input.value = text; form.requestSubmit(); };
  const settled = () => region.getAttribute("aria-busy") === "false" &&
    region.querySelector(".asked") && !region.querySelector(".answer.pending");
"""

# The success path against the real server, held 400 ms so the loading state is visible,
# with every duplicate route tried while it runs.
SUCCESS = "(function () {" + ASK + r"""
  wait(() => document.getElementById("title").textContent && document.body.dataset.state ? true : null, () => {
    delay = 400;
    ask(%(question)s);
    out.at = snap();                                    // the same tick as the submit
    send.click();                                       // a second click
    form.requestSubmit();                               // Enter, or a script, again
    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", repeat: true, bubbles: true }));
    form.dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
    setTimeout(() => { out.mid = snap(); }, 380);
    wait(settled, () => {
      out.after = snap();
      out.reply = out.posts.filter((p) => p.url === "/api/ask").map((p) => p.reply);
      done();
    });
  });
})();"""

# One failure per script; %(stub)s is the replacement for /api/ask.
FAILURE = "(function () {" + ASK + r"""
  wait(() => document.getElementById("title").textContent && document.body.dataset.state ? true : null, () => {
    %(setup)s
    stub = %(stub)s;
    ask(%(question)s);
    out.at = snap();
    wait(settled, () => {
      out.after = snap();
      // the field works again: a second question goes through to the real server
      stub = null;
      ask("What is waiting on me?");
      wait(() => settled() && region.querySelector(".asked").textContent.includes("waiting") ? true : null, () => {
        out.again = snap();
        done();
      });
    });
  });
})();"""

STUBS = {
    "server_error": ("", '() => json(500, { error: "internal error" })'),
    "refused": ("", '() => json(200, { done: false, error: "Secretary Mode is paused.", '
                    'message: "Secretary Mode is paused." })'),
    "malformed": ("", '() => json(200, { answer: 7, context: "nope" })'),
    "not_json": ("", '() => Promise.resolve(new Response("<html>oops</html>", { status: 200 }))'),
    "rejected": ("", '() => Promise.reject(new TypeError("Failed to fetch"))'),
    "timeout": ('form.dataset.timeoutMs = "250";',
                '(init) => new Promise((ok, no) => init.signal.addEventListener("abort", '
                '() => no(new DOMException("aborted", "AbortError"))))'),
}


@unittest.skipUnless(os.path.exists(CHROME), "Google Chrome is not installed")
class AskInteractionBrowserTest(cc.CommandCenterBrowserTest):
    """Reuses the command-center harness; only the Ask tests run here."""

    def failure(self, name, reduced=True):
        setup, stub = STUBS[name]
        script = FAILURE % {"setup": setup, "stub": stub, "question": json.dumps(QUESTION)}
        return self.drive(script, "today", reduced=reduced)[0]

    def assertLockedWhileRunning(self, at):
        self.assertEqual(at["asked"], "You asked: " + QUESTION)  # shown at once
        self.assertEqual(at["pending"], "Let me check that…")
        self.assertEqual(at["pendingHidden"], "true")  # announced by the status region only
        self.assertTrue(at["inputDisabled"] and at["sendDisabled"])
        self.assertEqual((at["busy"], at["formBusy"]), ("true", "true"))
        self.assertEqual(at["status"], "Question sent")

    def assertRestored(self, after):
        self.assertFalse(after["inputDisabled"] or after["sendDisabled"])
        self.assertEqual((after["busy"], after["formBusy"]), ("false", "false"))
        self.assertIsNone(after["pending"])
        self.assertTrue(after["focusOnInput"])
        self.assertEqual(after["voice"], "Off")

    def test_success_shows_the_question_at_once_and_the_reply_as_given(self):
        before = self.data_bytes(skip=(".lock",))  # data and audit files
        out, _ = self.drive(SUCCESS % {"question": json.dumps(QUESTION)}, "today")
        self.assertLockedWhileRunning(out["at"])
        # every duplicate route was refused: one request reached the server
        self.assertEqual(out["askCalls"], 1)
        self.assertEqual(len(out["reply"]), 1)
        self.assertEqual(out["mid"]["status"], "Kaguya is considering")
        self.assertTrue(out["mid"]["inputDisabled"] and out["mid"]["sendDisabled"])
        (reply,) = out["reply"]
        after = out["after"]
        self.assertRestored(after)
        self.assertEqual(after["asked"], "You asked: " + QUESTION)
        self.assertEqual(after["lead"], reply["answer"])
        self.assertEqual(after["context"], reply["context"])
        hidden = after["hiddenLists"]
        if reply["details"]:
            self.assertIn("Details", after["toggles"])
            self.assertIn(reply["details"], hidden)
        if reply["evidence"]:
            self.assertIn(f"Evidence ({len(reply['evidence'])})", after["toggles"])
        self.assertEqual(reply["assistance"]["mode"], "deterministic")
        self.assertEqual(after["assistance"], "Answered by Kaguya's deterministic rules.")
        self.assertFalse(after["failed"])
        self.assertEqual(after["value"], "")
        self.assertEqual(out["status"], ["Question sent", "Kaguya is considering", "Answer ready"])
        self.assertEqual(self.data_bytes(skip=(".lock",)), before)

    def test_a_server_error_shows_an_error_and_restores_the_field(self):
        out = self.failure("server_error")
        self.assertLockedWhileRunning(out["at"])
        after = out["after"]
        self.assertRestored(after)
        self.assertTrue(after["failed"])
        self.assertEqual(after["lead"], "Kaguya could not answer.")
        self.assertEqual(after["error"], "internal error")
        self.assertEqual(after["value"], QUESTION)  # kept, to ask again
        self.assertEqual(after["status"], "Kaguya could not answer")
        self.assertEqual(out["askCalls"], 2)
        self.assertFalse(out["again"]["failed"])
        self.assertEqual(out["again"]["status"], "Answer ready")

    def test_a_refusal_in_a_200_reply_is_shown_as_an_error(self):
        after = self.failure("refused")["after"]
        self.assertTrue(after["failed"])
        self.assertEqual(after["error"], "Secretary Mode is paused.")
        self.assertRestored(after)

    def test_a_malformed_reply_is_an_error_not_a_broken_answer(self):
        for name in ("malformed", "not_json"):
            with self.subTest(name):
                out = self.failure(name)
                self.assertTrue(out["after"]["failed"])
                self.assertEqual(out["after"]["error"], "The reply was not in the expected form.")
                self.assertRestored(out["after"])
                self.assertEqual(out["again"]["status"], "Answer ready")

    def test_a_rejected_request_and_a_timeout_restore_the_field(self):
        rejected = self.failure("rejected")["after"]
        self.assertIn("could not be reached", rejected["error"])
        self.assertRestored(rejected)
        out = self.failure("timeout")
        self.assertIn("took too long", out["after"]["error"])
        self.assertRestored(out["after"])
        self.assertEqual(out["status"][:1], ["Question sent"])
        self.assertEqual(out["status"][-1], "Answer ready")  # the second question
        self.assertIn("Kaguya could not answer", out["status"])

    def test_the_considering_mark_turns_only_with_motion_allowed(self):
        moving = self.failure("timeout", reduced=False)["at"]
        self.assertEqual(moving["markAnimation"], "consider")
        still = self.failure("timeout", reduced=True)["at"]
        self.assertEqual(still["markAnimation"], "none")
        self.assertEqual(still["pending"], "Let me check that…")  # the words still say it

    def test_paused_keeps_the_considering_mark_still(self):
        self.policy.set_secretary_mode(False)
        out = self.failure("timeout", reduced=False)
        self.assertEqual(out["at"]["pageState"], "paused")
        self.assertEqual(out["at"]["markAnimation"], "none")
        self.assertLockedWhileRunning(out["at"])
        self.assertRestored(out["after"])


# The inherited command-center tests run in their own module, not again here.
for _name in [n for n in dir(cc.CommandCenterBrowserTest) if n.startswith("test_")]:
    setattr(AskInteractionBrowserTest, _name, None)
