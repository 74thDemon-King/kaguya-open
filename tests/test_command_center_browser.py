"""Milestone 12 in the real page (headless Chrome, where installed): the refresh stepper,
folder approval and keyboard navigation, each confirmed as the owner would, and each
going through the prepared id the server gave."""

import json
import os
import re
import shutil
import subprocess
import unittest

from kaguya_desktop import server as desktop

from .helpers import temp_dir
from .test_command_center import NAME, CommandCase
from .test_desktop_interface import CHROME, HTML

COMMON = r"""
  const out = { posts: [], steps: [] };
  const realFetch = window.fetch;
  window.fetch = async (url, init) => {
    const res = await realFetch(url, init);
    if (init && init.method === "POST") {
      const copy = res.clone();
      out.posts.push({ url: String(url), body: JSON.parse(init.body), reply: await copy.json() });
    }
    return res;
  };
  const done = () => { const pre = document.createElement("pre"); pre.id = "harness";
    pre.textContent = JSON.stringify(out); document.body.append(pre); };
  const wait = (find, then, n) => { const v = find(); if (v) then(v);
    else if ((n || 0) < 400) setTimeout(() => wait(find, then, (n || 0) + 1), 20);
    else { out.timeout = (out.timeout || "") + " " + out.steps.join(">"); done(); } };
  const button = (root, text) => [...root.querySelectorAll("button")].find((b) => b.textContent === text && !b.disabled);
"""

REFRESH = "(function () {" + COMMON + r"""
  wait(() => button(document, "Refresh"), (refresh) => {
    out.steps.push("refresh"); refresh.click();
    wait(() => button(document, "Preview") && document.activeElement.tagName === "H4"
               ? button(document, "Preview") : null, (preview) => {
      out.focusOnStage = document.activeElement.tagName;
      out.steps.push("preview"); preview.click();
      wait(() => button(document, "Confirm"), (confirm) => {
        out.state = document.querySelector(".confirm-state").textContent;
        out.steps.push("confirm"); confirm.click();
        wait(() => button(document, "Next stage"), () => {
          out.message = document.querySelector(".refresh .confirm .message").textContent;
          out.current = document.querySelector('.stages [aria-current="step"]').dataset.stage;
          done();
        });
      });
    });
  });
})();"""

APPROVE = "(function () {" + COMMON + r"""
  wait(() => button(document, "Approve a folder"), (open) => {
    open.click();
    wait(() => document.getElementById("folder-path"), (path) => {
      out.focused = document.activeElement === path;
      path.value = %(path)s;
      path.form.requestSubmit();
      wait(() => document.querySelector('.confirm input[type="text"]'), (typed) => {
        out.scope = document.querySelector(".scope").textContent;
        out.locked = path.disabled;
        out.focusOnTyped = document.activeElement === typed;
        typed.value = %(name)s;
        button(document, "Confirm").click();
        wait(() => { const m = document.querySelector(".confirm .message"); return m && m.textContent ? m : null; },
          (m) => { out.message = m.textContent; done(); });
      });
    });
  });
})();"""

KEYBOARD = "(function () {" + COMMON + r"""
  // Milestone 20: the views are an overlay, opened from the top bar.
  const rail = [...document.querySelectorAll(".rail button[data-view]")];
  document.querySelector('.opener[data-overlay="rail"]').click();
  const key = (k) => document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true }));
  wait(() => document.getElementById("title").textContent === "Good morning." ||
             document.getElementById("title").textContent.startsWith("Good") ? true : null, () => {
    rail[0].focus();
    key("ArrowDown"); key("ArrowDown"); key("ArrowDown"); key("ArrowDown");
    out.afterFour = document.activeElement.dataset.view;
    document.activeElement.click();
    wait(() => document.getElementById("title").textContent === "Initiatives" ? true : null, () => {
      out.titleFocused = document.activeElement.id === "title";
      rail[4].focus(); key("ArrowDown"); key("ArrowDown");
      out.afterSix = document.activeElement.dataset.view;
      document.activeElement.click();
      wait(() => document.getElementById("title").textContent === "Actions" ? true : null, () => {
        out.titleFocusedAgain = document.activeElement.id === "title";
        rail[6].focus(); key("End"); out.end = document.activeElement.dataset.view;
        out.actionsText = document.getElementById("view").textContent.slice(0, 4000);
        done();
      });
    });
  });
})();"""


# A prompt the server marks as not confirmable (tier 3 is off) must offer no Confirm button.
REFUSED = "(function () {" + COMMON + r"""
  wait(() => document.getElementById("title").textContent === "Actions" ? true : null, async () => {
    const v = await api("/api/view/actions");
    const screen = v.runnable.find((a) => a.type === "capture_screen_once");
    const first = await api("/api/action", { kind: "action", id: screen.id });
    const box = confirmBox(first.needs_confirmation, { send: async () => { out.sent = true; return {}; } });
    document.body.append(box);
    out.canConfirm = first.needs_confirmation.can_confirm;
    out.buttons = [...box.querySelectorAll("button")].map((b) => b.textContent);
    out.text = box.textContent;
    done();
  });
})();"""


# Deleting a commitment in the page needs its typed 8-character id; a wrong one is refused.
DELETE = "(function () {" + COMMON + r"""
  const box = () => [...document.querySelectorAll("article")].find((t) => t.textContent.includes(%(title)s));
  wait(() => box() && button(box(), "Details"), (details) => {
    details.click();
    wait(() => button(box(), "Delete"), (del) => {
      del.click();
      wait(() => button(box(), "Continue"), (cont) => { cont.click();
      wait(() => box().querySelector(".confirm input[type=text]"), (input) => {
        out.prompt = box().querySelector(".confirm").textContent;
        input.value = "00000000";
        button(box().querySelector(".confirm"), "Confirm").click();
        wait(() => { const m = box().querySelector(".confirm .message.error"); return m && m.textContent ? m : null; }, (m) => {
          out.wrong = m.textContent;
          input.value = %(typed)s;
          wait(() => button(box().querySelector(".confirm"), "Confirm"), (again) => {
            again.click();
            wait(() => { const m2 = box().querySelector(".confirm .message"); return m2 && m2.textContent && !m2.classList.contains("error") ? m2 : null; },
              (m2) => { out.message = m2.textContent; done(); });
          });
        });
      }); });
    });
  });
})();"""


def handler_with(script):
    class Harness(desktop.Handler):
        """Test only: the real page plus a script that acts as the owner would."""

        def _static(self, name):
            if name == "harness.js":
                return self._send(200, script.encode(), "application/javascript; charset=utf-8")
            if name == "index.html":
                page = HTML.replace('<script src="/static/app.js"></script>',
                                    '<script src="/static/app.js"></script>'
                                    '<script src="/static/harness.js"></script>')
                return self._send(200, page.encode(), "text/html; charset=utf-8")
            return super()._static(name)
    return Harness


@unittest.skipUnless(os.path.exists(CHROME), "Google Chrome is not installed")
class CommandCenterBrowserTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.profile = str(temp_dir(self, "kaguya-chrome-"))

    def tearDown(self):
        shutil.rmtree(self.profile, ignore_errors=True)
        super().tearDown()

    def drive(self, script, view, reduced=True):
        self.srv.RequestHandlerClass = handler_with(script)
        url = f"http://127.0.0.1:{self.srv.port}/?t=cc-token#{view}"
        dom = subprocess.run(
            [CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
             "--disable-background-networking", "--disable-component-update", "--disable-sync",
             "--no-default-browser-check", f"--user-data-dir={self.profile}",
             "--window-size=1440,1000", "--virtual-time-budget=15000"]
            + (["--force-prefers-reduced-motion"] if reduced else []) + ["--dump-dom", url],
            capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL).stdout
        found = re.search(r'<pre id="harness">(.*?)</pre>', dom, re.S)
        self.assertIsNotNone(found, dom[-2000:])
        out = json.loads(found.group(1).replace("&quot;", '"').replace("&amp;", "&")
                         .replace("&lt;", "<").replace("&gt;", ">"))
        self.assertNotIn("timeout", out, out)
        return out, dom

    def test_one_refresh_stage_previewed_and_confirmed_in_the_page(self):
        source = self.approved()
        out, _ = self.drive(REFRESH, "sources")
        refresh = [p for p in out["posts"] if p["url"] == "/api/refresh"]
        confirm = [p for p in out["posts"] if p["url"] == "/api/action"]
        self.assertEqual(len(refresh), 1)
        self.assertEqual(refresh[0]["body"], {"source": source.id, "stage": "index"})
        ask = refresh[0]["reply"]["needs_confirmation"]
        (sent,) = confirm
        self.assertEqual((sent["body"]["action_id"], sent["body"]["inputs"], sent["body"]["confirm"]),
                         (ask["action_id"], ask["inputs"], "yes"))
        self.assertTrue(sent["reply"]["done"], sent)
        self.assertIn("Nothing has changed yet", out["state"])
        self.assertIn("Tier", out["state"])
        self.assertEqual(out["focusOnStage"], "H4")  # keyboard focus follows the stepper
        self.assertIn("Committed the index", out["message"])
        self.assertEqual(out["current"], "index")
        self.assertIsNotNone(self.store.snapshot(source.id))

    def test_a_folder_approved_from_the_page_with_its_typed_name(self):
        script = APPROVE % {"path": json.dumps(self.path), "name": json.dumps(NAME)}
        out, _ = self.drive(script, "sources")
        first, second = [p for p in out["posts"] if p["url"] == "/api/action"]
        self.assertNotIn("confirm", first["body"])
        ask = first["reply"]["needs_confirmation"]
        self.assertEqual((second["body"]["action_id"], second["body"]["confirm"]),
                         (ask["action_id"], NAME))
        self.assertTrue(out["focused"] and out["focusOnTyped"] and out["locked"])
        self.assertIn("Approving reads", out["scope"])
        self.assertTrue(second["reply"]["done"], second)
        self.assertEqual([s.path for s in self.policy.sources()], [self.path])

    def test_keyboard_reaches_the_new_views_and_they_write_nothing(self):
        self.approved()
        before = self.data_bytes(skip=(".lock",))
        out, dom = self.drive(KEYBOARD, "today")
        self.assertEqual((out["afterFour"], out["afterSix"], out["end"]),
                         ("initiatives", "actions", "activity"))
        self.assertTrue(out["titleFocused"] and out["titleFocusedAgain"])
        self.assertIn("Permission tiers", out["actionsText"])
        self.assertIn("Every action type", out["actionsText"])
        self.assertEqual([p for p in out["posts"]], [])  # browsing posts nothing
        self.assertEqual(self.data_bytes(skip=(".lock",)), before)

    def test_paused_views_are_still_and_say_why(self):
        self.approved()
        self.policy.set_secretary_mode(False)
        dom = subprocess.run(
            [CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
             "--disable-background-networking", f"--user-data-dir={self.profile}",
             "--window-size=1440,1000", "--virtual-time-budget=6000", "--dump-dom",
             f"http://127.0.0.1:{self.srv.port}/?t=cc-token#sources"],
            capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL).stdout
        self.assertIn('data-state="paused"', dom)
        self.assertIn("Refresh unavailable: Secretary Mode is paused", dom)
        self.assertNotIn(">Refresh</button>", dom)

    def test_deleting_in_the_page_needs_the_typed_id(self):
        from kaguya.models import Commitment
        source = self.approved()
        c = Commitment(title="Send the summary", next_action="write it", source_id=source.id,
                       source_path="notes/plan.md", line=1, source_text="TODO: Send the summary",
                       rule="marker:todo")
        c.approve()
        self.policy.store.save_commitment(c)
        out, _ = self.drive(DELETE % {"title": json.dumps(c.title), "typed": json.dumps(c.id[:8])},
                            "commitments")
        self.assertNotIn("timeout", out, out)
        self.assertIn(f"Type {c.id[:8]} to confirm", out["prompt"])
        self.assertTrue(out["wrong"])
        confirms = [p["body"].get("confirm") for p in out["posts"] if p["url"] == "/api/action"
                    and p["body"].get("confirm")]
        self.assertEqual(confirms, ["00000000", c.id[:8]])
        [kept] = [x for x in self.policy.store.commitments() if x.id == c.id]
        self.assertEqual(kept.state, "deleted")  # a content-free tombstone

    def test_a_refused_prompt_offers_no_confirm_button(self):
        out, _ = self.drive(REFUSED, "actions")
        self.assertIs(out["canConfirm"], False)
        self.assertEqual(out["buttons"], ["Cancel"])
        self.assertIn("Not possible now", out["text"])
        self.assertIn("tier 3", out["text"])
        self.assertNotIn("sent", out)
