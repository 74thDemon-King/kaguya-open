"""Secretary Mode, reachable from the main screen in one confirmation.

The top bar always shows Secretary Mode (On or Paused). Its control opens a small inline
confirmation: one Confirm button and Cancel. Opening it prepares the change through the same
/api/action protocol every action uses (that first call writes nothing and returns the
prepared action id); Confirm sends that id back with "yes", so the dispatcher checks, carries
out and audits the change exactly as from the Privacy overlay, which keeps its detailed
explanation. Cancel, Escape and a click elsewhere send nothing. The static tests always run;
the browser tests drive the real page against a temporary data directory in headless Chrome
when KAGUYA_BROWSER_TESTS=1.
"""

import json
import re
import subprocess
import sys
import unittest
import urllib.request
from pathlib import Path

from kaguya.audit import EventType

from . import test_desktop_interface as desktop_ui, test_live_core as live
from .test_desktop_interface import CSS, HTML, Page, media_block
from .helpers import temp_dir
from .test_render_study import BROWSER

JS = live.JS   # (the modules, not their test classes, so their tests run only where they live)


def function(name):
    start = JS.index(f"function {name}(")
    depth, i = 0, JS.index("{", JS.index(")", start))
    for j in range(i, len(JS)):
        depth += {"{": 1, "}": -1}.get(JS[j], 0)
        if depth == 0:
            return JS[start:j + 1]
    raise AssertionError(name)


PRIVACY = "Privacy and permissions"       # beside the question: opens the panel, sends nothing


class SecretaryControlStructureTest(unittest.TestCase):
    """The control is in the top bar, outside every overlay, and has one confirmation."""

    def setUp(self):
        self.page = Page(HTML)

    def test_the_control_is_in_the_top_bar_not_inside_an_overlay(self):
        toggle = self.page.one(id="mode-toggle")
        parents = [p["attrs"].get("id") for p in toggle["parents"]]
        self.assertIn("topbar", parents)
        for overlay in ("rail", "sheet", "details", "panel", "ask"):
            self.assertNotIn(overlay, parents)
        self.assertEqual(toggle["tag"], "button")
        self.assertEqual(toggle["attrs"]["aria-haspopup"], "dialog")
        self.assertEqual(toggle["attrs"]["aria-controls"], "mode-confirm")
        self.assertEqual(toggle["attrs"]["aria-expanded"], "false")
        self.assertIn('id="mode-state"', HTML)

    def test_the_confirmation_is_one_inline_step(self):
        box = self.page.one(id="mode-confirm")
        self.assertEqual((box["attrs"]["role"], box["attrs"]["aria-modal"]), ("dialog", "false"))
        self.assertIn("hidden", box["attrs"])
        self.assertEqual(box["attrs"]["aria-labelledby"], "mode-confirm-title")
        self.assertEqual(box["attrs"]["aria-describedby"], "mode-confirm-body")
        inside = [e for e in self.page.elements if box in e["parents"]]
        buttons = [e["attrs"]["id"] for e in inside if e["tag"] == "button"]
        self.assertEqual(buttons, ["mode-confirm-yes", "mode-confirm-no", "mode-privacy"])   # the last only opens Privacy
        self.assertEqual([e for e in inside if e["tag"] in ("form", "input", "select")], [])
        message = self.page.one(id="mode-confirm-message")
        self.assertEqual(message["attrs"]["role"], "status")

    def test_the_wording_is_fixed(self):
        for text in ('"Pause Secretary Mode?"', '"Confirm Pause"',
                     '"Kaguya will stop reading approved sources until resumed."',
                     '"Resume Secretary Mode?"', '"Confirm Resume"'):
            self.assertIn(text, JS)

    def test_it_uses_the_same_two_call_protocol_and_no_other_path(self):
        opening, confirming = function("openModeConfirm"), function("confirmMode")
        # opening prepares (no confirm, no id); Confirm sends the prepared id with "yes"
        self.assertIn('api("/api/action", { kind: "system", id: "", action: action.action, inputs: {} })', opening)
        self.assertNotIn("confirm:", opening)
        self.assertIn("action_id: p.id, confirm: \"yes\"", confirming)
        # the action names come from the server's own list for the current state
        self.assertIn("mode.actions", opening)
        self.assertEqual(set(re.findall(r"secretary_(?:on|off)", JS)), {"secretary_on", "secretary_off"})
        # cancelling sends nothing
        for name in ("cancelModeConfirm", "closeModeConfirm"):
            self.assertNotIn("api(", function(name))
        # no second settings path: no other endpoint and no direct state change in the page
        self.assertNotIn("/api/secretary", JS)
        self.assertNotIn("set_secretary_mode", JS)

    def test_escape_cancels_it_first_and_the_status_draws_it(self):
        setup = function("setupOverlays")
        escape = setup[setup.index('"Escape"'):]
        self.assertLess(escape.index("modeConfirmOpen()"), escape.index("coreSelected()"))
        self.assertIn("renderModeControl(mode);", function("renderStatus"))
        self.assertIn("setupModeControl();", JS)
        self.assertIn("announce(", function("openModeConfirm"))
        self.assertIn("announce(said)", function("closeModeConfirm"))
        close = function("closeModeConfirm")
        self.assertIn("document.getElementById(modeControl.opener)", close)   # back to what opened it
        self.assertIn('modeNode("mode-toggle")).focus(', close)

    def test_privacy_explains_and_opens_the_same_confirmation(self):
        self.assertIn('id="mode-actions"', HTML)
        # the old Privacy-only path (an action button, then Continue, then Confirm) is gone
        self.assertNotIn('actionsBlock("system"', JS)
        self.assertIn('replaceChildren(modePanelButton(mode))', function("renderStatus"))
        panel = function("modePanelButton")
        self.assertIn('openModeConfirm("mode-panel-button")', panel)
        self.assertNotIn("api(", panel)
        self.assertNotIn("actionForm", panel)
        # one place prepares a Secretary Mode change and one place confirms it
        self.assertEqual(JS.count('kind: "system"'), 2)

    def test_narrow_and_reduced_motion_styles(self):
        narrow = media_block(CSS, "max-width: 720px")
        self.assertIn(".mode-confirm { position: fixed;", narrow)
        self.assertIn("left: var(--gap); right: var(--gap)", narrow)
        self.assertNotIn("animation", CSS[CSS.index(".mode-control"):CSS.index(".mode-confirm .message {")])
        self.assertNotIn("transition", CSS[CSS.index(".mode-control"):CSS.index(".mode-confirm .message {")])
        self.assertIn(".mode-confirm[hidden] { display: none; }", CSS)


class RealRouteTest(desktop_ui.ViewCase):
    """The page the real launcher serves at / is this repository's page, uncached, with the
    top-bar control: started exactly as `python3 -m kaguya_desktop`, on a temporary data
    directory and without --open (so no browser is launched)."""

    def test_the_launcher_serves_the_current_files_with_the_top_bar_control(self):
        root = Path(__file__).resolve().parent.parent
        proc = subprocess.Popen([sys.executable, "-m", "kaguya_desktop", "--data-dir", str(self.data_dir)],
                                cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            proc.stdout.readline()
            url = proc.stdout.readline().strip()
            base = url.split("/?")[0]
            served = {}
            for path in ("/", "/static/app.js", "/static/app.css"):
                with urllib.request.urlopen(base + path, timeout=10) as resp:
                    served[path] = (resp.read(), resp.headers.get("Cache-Control"))
        finally:
            proc.terminate()
            proc.wait(10)
            proc.stdout.close()
        static = desktop_ui.STATIC
        for path, name in (("/", "index.html"), ("/static/app.js", "app.js"), ("/static/app.css", "app.css")):
            body, cache = served[path]
            self.assertEqual(body, (static / name).read_bytes(), path)   # no other copy is served
            self.assertEqual(cache, "no-store", path)                     # and nothing is cached
        page = served["/"][0].decode()
        topbar = page[page.index('<header class="topbar"'):page.index("</header>")]
        self.assertIn('id="mode-toggle"', topbar)
        self.assertIn('id="mode-confirm"', topbar)
        self.assertNotIn("Continue", page)

    def test_only_one_page_and_script_can_be_the_command_center(self):
        static = desktop_ui.STATIC
        pages = sorted(str(p.relative_to(static)) for p in static.rglob("index.html"))
        self.assertEqual(pages, ["index.html", "render-study/index.html"])
        self.assertIn('<script src="/static/app.js"></script>', HTML)
        self.assertIn('<link rel="stylesheet" href="/static/app.css">', HTML)
        self.assertNotIn("/static/render-study/", HTML)


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class LivePageTest(desktop_ui.BrowserCase):
    """The real / route and handler, unchanged (no test script), rendered in headless Chrome."""

    def test_the_rendered_page_has_the_control_and_no_continue_step(self):
        self.make_state("focused")
        dom = self.render()
        toggle = re.search(r'<button[^>]*id="mode-toggle"[^>]*>(.*?)</button>', dom, re.S)
        self.assertIsNotNone(toggle, dom[:3000])
        self.assertEqual(re.sub(r"<[^>]+>|\s+", " ", toggle.group(1)).split(), ["Secretary", "Mode", ":", "On"])
        self.assertIn('aria-label="Secretary Mode: On. Pause Secretary Mode"', toggle.group(0))
        self.assertIn('data-on="true"', dom)
        panel = dom[dom.index('id="mode-actions"'):]
        panel = panel[:panel.index("</section>")]
        self.assertIn('id="mode-panel-button"', panel)
        self.assertIn(">Pause Secretary Mode</button>", panel)
        self.assertNotIn("Continue", dom)                      # no old step anywhere on the page
        self.assertNotIn('class="form"', panel)

    def test_paused_shows_resume_in_both_places(self):
        self.make_state("paused")
        dom = self.render()
        self.assertIn('aria-label="Secretary Mode: Paused. Resume Secretary Mode"', dom)
        self.assertIn(">Resume Secretary Mode</button>", dom)
        self.assertNotIn("Continue", dom)


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class SecretaryControlBrowserTest(desktop_ui.BrowserCase):
    """The real page against a temporary data directory: pause, resume, cancel, Escape."""

    play = live.LiveCoreBrowserTest.play
    seed = live.LiveCoreBrowserTest.seed

    COMMON = r"""
  if (!(await ready())) return fail("ready");
  const t = document.getElementById("mode-toggle"), box = document.getElementById("mode-confirm");
  const yes = document.getElementById("mode-confirm-yes"), no = document.getElementById("mode-confirm-no");
  const shown = () => !box.hidden && visible(box);
  const esc = () => document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
  const posts = () => performance.getEntriesByType("resource").filter((e) => e.name.includes("/api/action")).length;
  const label = () => t.textContent.replace(/\s+/g, " ").trim();
  const state = () => ({ label: label(), aria: t.getAttribute("aria-label"), on: document.getElementById("mode-control").dataset.on,
    presence: document.getElementById("presence-state").textContent, body: document.body.dataset.state });
  const read = () => ({ title: document.getElementById("mode-confirm-title").textContent,
    body: document.getElementById("mode-confirm-body").textContent, yes: yes.textContent, yesShown: !yes.hidden,
    focus: document.activeElement.id, expanded: t.getAttribute("aria-expanded"),
    announce: document.getElementById("announce").textContent,
    buttons: [...box.querySelectorAll("button")].filter((b) => !b.hidden).map((b) => b.textContent) });
  await until(() => document.getElementById("mode-state").textContent !== "…");
"""

    def actions(self):
        return [r for r in self.requests if r.startswith("POST")]

    def mode_events(self):
        return [e.event_type for e in self.store.audit.read_all()
                if e.event_type in (EventType.SECRETARY_MODE_ON, EventType.SECRETARY_MODE_OFF)]

    def test_pause_from_the_main_screen_in_one_confirmation(self):
        self.seed("focused", more=True)
        events = self.mode_events()
        h, _ = self.play(self.COMMON + r"""
  out.before = state();
  out.overlays = ["rail", "sheet", "details", "panel", "ask"].map(opened);   // nothing open: the main screen
  t.focus(); t.click();
  await until(shown);
  out.opened = read(); out.postsAtOpen = posts();
  yes.click();
  await until(() => box.hidden && document.getElementById("mode-control").dataset.on === "false");
  await until(() => document.body.dataset.state === "paused");
  out.after = state(); out.closed = read(); out.posts = posts();
  done();""")
        self.assertEqual(h["before"]["label"], "Secretary Mode: On")
        self.assertEqual(h["before"]["aria"], "Secretary Mode: On. Pause Secretary Mode")
        self.assertEqual(h["overlays"], [False] * 5)
        o = h["opened"]
        self.assertEqual((o["title"], o["body"]), ("Pause Secretary Mode?",
                         "Kaguya will stop reading approved sources until resumed."))
        self.assertEqual(o["buttons"], ["Confirm Pause", "Cancel", PRIVACY])          # one confirmation, no Continue
        self.assertEqual((o["focus"], o["expanded"]), ("mode-confirm-yes", "true"))
        self.assertEqual(o["announce"], "Pause Secretary Mode? Kaguya will stop reading approved sources until resumed.")
        self.assertEqual(h["postsAtOpen"], 1)                                  # prepared, nothing changed
        self.assertEqual(h["posts"], 2)                                        # and one confirmation
        self.assertEqual(self.actions(), ["POST /api/action"] * 2)
        a = h["after"]
        self.assertEqual((a["label"], a["on"], a["presence"], a["body"]),
                         ("Secretary Mode: Paused", "false", "Paused", "paused"))
        self.assertEqual(h["closed"]["focus"], "mode-toggle")                  # focus back on the control
        self.assertEqual(h["closed"]["expanded"], "false")
        self.assertEqual(h["closed"]["announce"], "Secretary Mode paused. Kaguya is not reading any source.")
        self.assertFalse(self.policy.secretary_mode)
        self.assertEqual(self.mode_events(), events + [EventType.SECRETARY_MODE_OFF])   # audited once
        self.store.audit.verify()

    def test_resume_from_the_main_screen_in_one_confirmation(self):
        self.seed("paused", more=True)
        events = self.mode_events()
        h, _ = self.play(self.COMMON + r"""
  out.before = state();
  t.click(); await until(shown);
  out.opened = read();
  yes.click();
  await until(() => box.hidden && document.getElementById("mode-control").dataset.on === "true");
  out.after = state(); out.closed = read(); out.posts = posts();
  done();""")
        self.assertEqual(h["before"]["label"], "Secretary Mode: Paused")
        self.assertEqual(h["before"]["aria"], "Secretary Mode: Paused. Resume Secretary Mode")
        o = h["opened"]
        self.assertEqual(o["title"], "Resume Secretary Mode?")
        self.assertEqual(o["buttons"], ["Confirm Resume", "Cancel", PRIVACY])
        self.assertEqual(o["focus"], "mode-confirm-yes")
        self.assertEqual(h["posts"], 2)
        self.assertEqual(h["after"]["label"], "Secretary Mode: On")
        self.assertNotEqual(h["after"]["body"], "paused")
        self.assertEqual(h["closed"]["focus"], "mode-toggle")
        self.assertTrue(self.policy.secretary_mode)
        self.assertEqual(self.mode_events(), events + [EventType.SECRETARY_MODE_ON])

    def test_cancel_escape_and_a_click_elsewhere_change_nothing(self):
        self.seed("focused")
        before = self.data_bytes()
        h, _ = self.play(self.COMMON + r"""
  out.runs = [];
  for (const how of ["cancel", "escape", "toggle", "outside"]) {
    t.focus(); t.click(); await until(shown);
    const focusIn = document.activeElement.id;
    if (how === "cancel") no.click();
    else if (how === "escape") esc();
    else if (how === "toggle") t.click();
    else document.getElementById("main").dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    await until(() => box.hidden); await sleep(80);
    out.runs.push({ how, focusIn, hidden: box.hidden, focus: document.activeElement.id, state: state(),
      announce: document.getElementById("announce").textContent, overlays: ["rail", "sheet", "details", "panel", "ask"].map(opened) });
  }
  out.posts = posts();
  done();""")
        for run in h["runs"]:
            with self.subTest(how=run["how"]):
                self.assertEqual(run["focusIn"], "mode-confirm-yes")
                self.assertTrue(run["hidden"])
                self.assertEqual(run["state"]["label"], "Secretary Mode: On")
                self.assertEqual(run["announce"], "Cancelled. Secretary Mode is still On; nothing changed.")
                self.assertEqual(run["overlays"], [False] * 5)   # Escape closed only the confirmation
                if run["how"] != "outside":
                    self.assertEqual(run["focus"], "mode-toggle")
        self.assertEqual(h["posts"], 4)                          # four preparations, no confirmation
        self.assertEqual(self.data_bytes(), before)              # nothing stored, nothing audited
        self.assertTrue(self.policy.secretary_mode)

    def test_escape_closes_the_confirmation_before_an_open_overlay(self):
        self.seed("focused")
        h, _ = self.play(self.COMMON + r"""
  document.querySelector('.opener[data-overlay="panel"]').click(); await sleep(60);
  t.focus(); t.click(); await until(shown);
  esc(); await until(() => box.hidden); await sleep(60);
  out.first = [box.hidden, opened("panel"), document.activeElement.id];
  document.querySelector('.opener[data-overlay="panel"]').focus(); esc(); await sleep(60);
  out.second = opened("panel");
  done();""")
        self.assertEqual(h["first"], [True, True, "mode-toggle"])
        self.assertFalse(h["second"])

    def test_privacy_opens_the_same_single_confirmation(self):
        self.seed("focused")
        events = self.mode_events()
        h, _ = self.play(self.COMMON + r"""
  document.querySelector('.opener[data-overlay="panel"]').click(); await sleep(80);
  const pb = () => document.getElementById("mode-panel-button");
  out.panelText = pb().textContent;
  pb().focus(); pb().click(); await until(shown);
  out.opened = read(); out.panelExpanded = pb().getAttribute("aria-expanded");
  out.continue = [...document.querySelectorAll("button")].some((b) => b.textContent.trim() === "Continue");
  // Escape: cancelled, focus back on the Privacy button, Privacy still open
  esc(); await until(() => box.hidden); await sleep(60);
  out.cancelled = [document.activeElement.id, opened("panel"), posts()];
  pb().click(); await until(shown); yes.click();
  await until(() => box.hidden && document.getElementById("mode-control").dataset.on === "false");
  await until(() => pb() && pb().textContent === "Resume Secretary Mode");
  await sleep(60);
  out.after = [state().label, pb().textContent, document.activeElement.id, posts()];
  done();""")
        self.assertEqual(h["panelText"], "Pause Secretary Mode")
        self.assertEqual(h["opened"]["buttons"], ["Confirm Pause", "Cancel", PRIVACY])
        self.assertEqual(h["opened"]["focus"], "mode-confirm-yes")
        self.assertEqual(h["panelExpanded"], "true")
        self.assertFalse(h["continue"])
        self.assertEqual(h["cancelled"], ["mode-panel-button", True, 1])
        self.assertEqual(h["after"], ["Secretary Mode: Paused", "Resume Secretary Mode", "mode-panel-button", 3])
        self.assertEqual(self.mode_events(), events + [EventType.SECRETARY_MODE_OFF])
        self.assertFalse(self.policy.secretary_mode)

    def test_keyboard_only(self):
        self.seed("focused")
        h, _ = self.play(self.COMMON + r"""
  // a real keyboard press through the browser: Enter on the focused control is a click
  t.focus(); out.focusable = document.activeElement === t && t.tabIndex === 0;
  t.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })); t.click();
  await until(shown);
  out.order = [document.activeElement.id];
  no.focus(); out.order.push(document.activeElement.id);
  no.click(); await until(() => box.hidden);
  out.back = document.activeElement.id;
  done();""")
        self.assertTrue(h["focusable"])
        self.assertEqual(h["order"], ["mode-confirm-yes", "mode-confirm-no"])
        self.assertEqual(h["back"], "mode-toggle")

    def test_a_refused_preparation_shows_why_and_offers_only_cancel(self):
        self.seed("focused")
        h, _ = self.play(self.COMMON + r"""
  const real = window.fetch;
  window.fetch = (url, o) => url.includes("/api/action")
    ? Promise.resolve(new Response(JSON.stringify({ done: false, message: "", error: "tier 1 is turned off; nothing changed" }),
        { status: 200, headers: { "Content-Type": "application/json" } }))
    : real(url, o);
  t.click(); await until(shown);
  out.opened = read(); out.message = document.getElementById("mode-confirm-message").textContent;
  done();""")
        self.assertFalse(h["opened"]["yesShown"])
        self.assertEqual(h["opened"]["buttons"], ["Cancel", PRIVACY])
        self.assertEqual(h["opened"]["focus"], "mode-confirm-no")
        self.assertIn("nothing changed", h["message"])

    def test_paused_blocks_source_reads_after_pausing_here(self):
        self.seed("focused")
        folder = temp_dir(self, "kaguya-test-source-")      # a temporary approved folder, never a real one
        (folder / "note.md").write_text("# Plan\n- [ ] Draft the outline\n")
        source = self.policy.approve_source(str(folder))
        approvals = [(x.id, x.path, x.enabled) for x in self.policy.sources()]
        h, _ = self.play(self.COMMON + r"""
  t.click(); await until(shown); yes.click();
  await until(() => document.getElementById("mode-control").dataset.on === "false");
  const r = await fetch("/api/refresh", { method: "POST", headers: { "X-Kaguya-Token": "render-token",
    "Content-Type": "application/json" }, body: JSON.stringify({ source: "SOURCE_ID", stage: "index" }) });
  out.refresh = await r.json();
  out.after = state();
  await sleep(1200); out.later = state();                  // no auto-resume
  done();""".replace("SOURCE_ID", source.id))
        self.assertIn("Secretary Mode is paused", str(h["refresh"]))
        self.assertEqual([(x.id, x.path, x.enabled) for x in self.policy.sources()], approvals)   # approvals unchanged
        self.assertEqual(h["later"]["label"], "Secretary Mode: Paused")
        self.assertFalse(self.policy.secretary_mode)

    def test_narrow_layout_and_reduced_motion(self):
        self.seed("focused")
        for size, reduced in (("600,1000", True), ("1440,900", True), ("600,1000", False)):
            with self.subTest(size=size, reduced=reduced):
                h, _ = self.play(self.COMMON + r"""
  const r = (e) => e.getBoundingClientRect();
  out.toggle = (() => { const q = r(t); return q.left >= 0 && q.right <= innerWidth + 1 && q.height > 0; })();
  t.click(); await until(shown);
  const q = r(box);
  out.inside = q.left >= -1 && q.right <= innerWidth + 1 && q.bottom <= innerHeight + 1 && q.top >= 0;
  out.buttons = [yes, no].every((b) => { const x = r(b); return x.left >= q.left && x.right <= q.right + 1 && x.width > 0; });
  out.anims = box.getAnimations().length;
  out.transition = getComputedStyle(box).transitionDuration;
  out.width = Math.round(q.width);
  done();""", size=size, reduced=reduced)
                self.assertTrue(h["toggle"])
                self.assertTrue(h["inside"])
                self.assertTrue(h["buttons"])
                self.assertEqual(h["anims"], 0)
                self.assertEqual(h["transition"], "0s")
                if size.startswith("600"):
                    self.assertGreaterEqual(h["width"], 560)        # the full width, below the bar


if __name__ == "__main__":
    unittest.main()
