"""Command center layout (Milestone 20: the full-screen core and its overlays), accessibility,
responsive overlays, truthful text, no network use in the page, and (where Chrome is installed)
a real headless render."""

import json
import os
import re
import shutil
import subprocess
import threading
import unittest
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path

from kaguya_desktop import server as desktop

from .helpers import temp_dir
from .test_briefing import candidate
from .test_views import ViewCase

STATIC = Path(desktop.__file__).resolve().parent / "static"
HTML = (STATIC / "index.html").read_text()
CSS = (STATIC / "app.css").read_text()
JS = (STATIC / "app.js").read_text()
CORE_JS = (STATIC / "core" / "core.js").read_text()   # the animated core (Milestone 18)
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
NAV = ["Today", "Projects", "Commitments", "Review Queue", "Initiatives", "Sources", "Actions",
       "Activity"]


class Page(HTMLParser):
    """Records every element with its attributes, its text and its ancestors."""

    VOID = {"meta", "link", "img", "input", "br", "hr"}

    def __init__(self, html):
        super().__init__()
        self.elements, self.stack = [], []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": dict(attrs), "text": "", "parents": list(self.stack)}
        self.elements.append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        while self.stack:
            if self.stack.pop()["tag"] == tag:
                break

    def handle_data(self, data):
        for node in self.stack:
            node["text"] += data

    def find(self, **attrs):
        return [e for e in self.elements
                if all((e["tag"] if k == "tag" else e["attrs"].get(k)) == v for k, v in attrs.items())]

    def one(self, **attrs):
        found = self.find(**attrs)
        assert len(found) == 1, (attrs, len(found))
        return found[0]


def media_block(css, query):
    start = css.index(f"@media ({query})")
    depth, i = 0, css.index("{", start)
    for j in range(i, len(css)):
        depth += {"{": 1, "}": -1}.get(css[j], 0)
        if depth == 0:
            return css[i:j]
    raise AssertionError(query)


class LayoutStructureTest(unittest.TestCase):
    """Milestone 20: the core fills the window; a top bar and five overlays sit above it."""

    def setUp(self):
        self.page = Page(HTML)

    def top_level(self):
        body = self.page.one(tag="body")
        return [e for e in self.page.elements if e["parents"] and e["parents"][-1] is body]

    def test_the_core_surface_comes_first_then_the_overlays(self):
        regions = [(e["tag"], e["attrs"].get("id")) for e in self.top_level()
                   if e["tag"] not in ("script", "a", "p")]
        self.assertEqual(regions, [("header", "topbar"), ("main", "main"), ("nav", "rail"),
                                   ("section", "sheet"), ("aside", "details"), ("aside", "panel"),
                                   ("section", "card"), ("section", "ask"), ("div", "voice-controls")])
        stage = self.page.one(id="stage")
        self.assertIs(stage["parents"][-1], self.page.one(id="main"))   # main holds only the core
        self.assertEqual(self.page.one(id="rail")["attrs"]["aria-label"], "Views")
        self.assertEqual(self.page.one(id="panel")["attrs"]["aria-label"],
                         "Kaguya presence and privacy")

    def test_every_overlay_starts_closed(self):
        for overlay in ("rail", "sheet", "details", "panel", "ask", "card"):
            node = self.page.one(id=overlay)
            self.assertIn("overlay", node["attrs"]["class"].split())
            self.assertEqual(node["attrs"]["data-open"], "false", overlay)
        self.assertIn("for (const id of Object.keys(OVERLAYS)) setOpen(id, false);", JS)
        self.assertIn("node.inert = !open;", JS)        # a closed overlay takes no focus or clicks
        self.assertIn('.overlay[data-open="true"] { visibility: visible; opacity: 1;', CSS)

    def test_the_top_bar_names_kaguya_its_state_and_opens_the_overlays(self):
        bar = self.page.one(id="topbar")
        inside = [e for e in self.page.elements if bar in e["parents"]]
        ids = {e["attrs"].get("id") for e in inside}
        self.assertTrue({"presence-state", "paused-chip", "core-motion"} <= ids, ids)
        openers = [e for e in inside if "opener" in e["attrs"].get("class", "").split()]
        self.assertEqual([(b["attrs"]["data-overlay"], b["attrs"]["aria-controls"], b["attrs"]["aria-expanded"])
                          for b in openers],
                         [("panel", "panel", "false"), ("rail", "rail", "false"), ("ask", "ask", "false")])
        # no Privacy button in the bar itself: it is inside the Secretary Mode question
        self.assertEqual([b["text"] for b in openers], ["Privacy and permissions", "Views", "Ask"])
        self.assertIn(self.page.one(id="mode-confirm"), openers[0]["parents"])
        rail = [e for e in self.page.elements if self.page.one(id="rail") in e["parents"]
                and "opener" in e["attrs"].get("class", "").split()]
        self.assertEqual([b["text"] for b in rail], ["Privacy and Secretary Mode"])
        self.assertIn("Kaguya", self.page.one(tag="p", **{"class": "wordmark"})["text"])

    def test_navigation_labels_and_buttons(self):
        buttons = self.page.find(tag="button")
        nav = [b for b in buttons if "data-view" in b["attrs"]]
        self.assertEqual([b["text"].split("  ")[0].strip() for b in nav], NAV)
        self.assertTrue(all(b["attrs"].get("type") == "button" for b in nav))
        self.assertTrue(all(self.page.one(id="rail") in b["parents"] for b in nav))
        self.assertEqual([b["attrs"]["data-view"] for b in nav],
                         ["today", "projects", "commitments", "review", "initiatives", "sources",
                          "actions", "activity"])

    def test_presence_panel_has_every_truthful_row(self):
        for node_id in ("presence-state", "st-mode", "st-mic", "st-screen", "st-cloud",
                        "st-sources", "st-privacy", "st-voice", "paused-chip"):
            self.page.one(id=node_id)
        self.assertEqual(self.page.one(id="presence-state")["attrs"]["role"], "status")
        self.assertEqual(self.page.one(id="st-voice")["text"], "Off")
        labels = [e["text"] for e in self.page.find(tag="dt")]
        self.assertEqual(labels, ["Microphone", "Screen", "Cloud processing", "Approved sources"])
        mode = self.page.one(tag="section", **{"aria-label": "Secretary Mode"})
        self.assertIn("Secretary Mode", mode["text"])
        self.assertTrue(any(e["attrs"].get("id") == "st-mode" for e in self.page.elements
                            if mode in e["parents"]))
        panel = self.page.one(id="panel")
        for node_id in ("st-mode", "st-privacy", "st-mic", "st-cloud", "st-sources"):
            self.assertIn(panel, self.page.one(id=node_id)["parents"])

    def test_no_portrait_and_no_gate_on_the_live_page(self):
        # The core is Kaguya's presence: no portrait on the page, no torii glyph anywhere.
        self.assertEqual(self.page.find(tag="img"), [])
        self.assertNotRegex(HTML + CSS + JS, r"\.(?:png|jpe?g|webp|gif)\b")
        self.assertNotIn("presence-mark", HTML + CSS)
        self.assertNotIn('class="gate"', HTML)
        for text in (HTML, CSS, JS, (STATIC / "core-mark.svg").read_text()):
            self.assertNotIn("torii", text.lower())
            self.assertNotIn("shrine", text.lower())

    def test_accessibility_labels_and_skip_link(self):
        self.assertEqual(self.page.one(tag="a")["attrs"]["href"], "#main")
        self.assertEqual(self.page.one(id="main")["attrs"]["tabindex"], "-1")
        # every text field has its own label: the Ask box, and the voice confirmation's typed answer
        labels = {e["attrs"]["for"] for e in self.page.find(tag="label")}
        self.assertEqual(labels, {"ask-input", "voice-confirm-input"})
        for field in labels:
            self.page.one(id=field)
        self.assertEqual(self.page.one(tag="html")["attrs"]["lang"], "en")
        for section in self.page.find(tag="section") + self.page.find(tag="aside"):
            self.assertTrue(section["attrs"].get("aria-label"), section)
        announce = self.page.one(id="announce")
        self.assertEqual((announce["attrs"]["role"], announce["attrs"]["aria-live"]), ("status", "polite"))
        for close in self.page.find(tag="button"):
            if "data-close" in close["attrs"]:
                self.assertTrue(close["attrs"]["aria-label"].startswith("Close"), close)
        self.assertIn(":focus-visible", CSS)
        self.assertIn(".skip:focus", CSS)

    def test_ask_has_a_status_live_region_and_one_timeout(self):
        status = self.page.one(id="ask-status")
        self.assertEqual((status["attrs"]["role"], status["attrs"]["aria-live"]), ("status", "polite"))
        self.assertIn("sr-only", status["attrs"]["class"])
        self.assertEqual(self.page.one(id="answer")["attrs"]["aria-busy"], "false")
        self.assertEqual(self.page.one(id="ask-form")["attrs"]["data-timeout-ms"], "45000")
        self.assertEqual(self.page.one(id="st-voice")["text"].strip(), "Off")
        self.assertIn(self.page.one(id="ask"), self.page.one(id="ask-form")["parents"])
        for said in ("Question sent", "Kaguya is considering", "Answer ready", "Kaguya could not answer"):
            self.assertIn(f'"{said}"', JS)
        self.assertEqual(JS.count('api("/api/ask"'), 1)  # the one existing endpoint
        self.assertNotIn("setInterval", JS[JS.index("function setupAsk"):])  # no polling

    def test_keyboard_navigation_in_the_rail_and_escape_for_overlays(self):
        for key in ("ArrowDown", "ArrowUp", "Home", "End", "Escape"):
            self.assertIn(key, JS)
        self.assertIn('getElementById("title").focus()', JS)
        self.assertIn('setAttribute("aria-current", "page")', JS)
        # Escape first returns a selected item to orbit, then closes the last overlay opened,
        # and focus goes back to what opened it.
        escape = JS[JS.index('if (event.key !== "Escape"'):]
        self.assertLess(escape.index("coreSelect(null)"), escape.index("closeOverlay(top"))
        self.assertIn("const back = overlay.openers[id];", JS)
        self.assertIn('announce(`${overlayName(id)} opened.`);', JS)
        self.assertIn('announce(`${overlayName(id)} closed.`);', JS)


class ResponsiveTest(unittest.TestCase):
    def test_wide_layout_is_one_surface_with_side_overlays(self):
        self.assertNotIn("grid-template-areas", CSS)        # no columns: the core is the page
        self.assertIn("main { position: fixed; inset: 0;", CSS)
        self.assertIn(".core { position: absolute; inset: 0;", CSS)
        self.assertNotIn(".column", CSS)
        self.assertNotIn(".column", HTML)
        self.assertNotIn(".hero", CSS)
        # a side overlay moves the core into the free space (CSS only; the canvas keeps its size)
        self.assertIn('transform: translate(calc((var(--lx, 0px) - var(--rx, 0px)) / 2), var(--ly, 0px));', CSS)

    def test_medium_narrows_the_overlays(self):
        block = media_block(CSS, "max-width: 1100px")
        self.assertIn("--right: min(460px, 46vw)", block)

    def test_narrow_overlays_are_full_width_bottom_sheets(self):
        block = media_block(CSS, "max-width: 720px")
        self.assertIn(".overlay.left, .overlay.right, .overlay.bottom {", block)
        self.assertIn("left: var(--gap); right: var(--gap); bottom: calc(var(--gap) + var(--strip)); width: auto;", block)
        self.assertIn("max-height: 66vh;", block)
        self.assertIn('const NARROW = window.matchMedia("(max-width: 720px)");', JS)


def css_rules(css):
    """(selector, body) for every rule, with comments removed. Good enough for this file."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(m.group(1).strip(), m.group(2)) for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css)]


def seconds(value):
    return float(value[:-2]) / 1000 if value.endswith("ms") else float(value[:-1])


class MotionAndTruthTest(unittest.TestCase):
    def test_nothing_on_the_page_repeats_but_the_core_and_the_considering_mark(self):
        # The core is Kaguya's ambient presence (core/core.js); the page itself has no pulse.
        # Two CSS loops, each only while something is really happening. The ring around the
        # microphone button while the microphone is open (its pressed state), and the Ask "considering" mark, which exists only while a request
        # runs and is still when Paused or with reduced motion (tests/test_ask_interaction_browser.py).
        looping = [(sel, body) for sel, body in css_rules(CSS) if "infinite" in body]
        self.assertEqual([sel for sel, _ in looping], ['.mic[aria-pressed="true"]::after', ".considering-mark"])
        ring = re.search(r"animation:\s*receive\s+([\d.]+m?s)\s+ease-in-out", looping[0][1]).group(1)
        self.assertGreaterEqual(seconds(ring), 2.0)
        turn = re.search(r"animation:\s*consider\s+([\d.]+m?s)\s+linear", looping[1][1]).group(1)
        self.assertGreaterEqual(seconds(turn), 1.0)  # a slow turn, not a flicker
        self.assertNotIn("@keyframes pulse", CSS)
        self.assertNotRegex(CSS, r"animation:[^;]*alternate")

    def test_motion_timings_follow_the_system(self):
        root = next(body for sel, body in css_rules(CSS) if sel == ":root")
        timing = dict(re.findall(r"--t-(\w+):\s*([\d.]+m?s)", root))
        self.assertTrue(0.18 <= seconds(timing["hover"]) <= 0.24, timing)
        self.assertTrue(0.28 <= seconds(timing["panel"]) <= 0.42, timing)
        self.assertTrue(0.35 <= seconds(timing["view"]) <= 0.60, timing)
        self.assertIn(".view.entering > *", CSS)
        # the core breathes once every 4.4-8 s, per state; it never flashes
        looks = re.search(r"const STATES = \{(.*?)\n  \};", CORE_JS, re.S).group(1)
        periods = {name: float(v) for name, v in re.findall(r"(\w+): \{[^}]*?period: ([\d.]+)", looks)}
        self.assertEqual(set(periods) >= {"calm", "focused", "review", "alert", "paused"}, True)
        self.assertTrue(all(4.4 <= v <= 8 for v in periods.values()), periods)

    def test_reduced_motion_turns_everything_off_but_keeps_state(self):
        block = media_block(CSS, "prefers-reduced-motion: reduce")
        self.assertIn("animation: none !important", block)
        self.assertIn("transition: none !important", block)
        self.assertIn('matchMedia("(prefers-reduced-motion: reduce)")', JS)
        self.assertIn("function stillWanted() { return live.motionOff || REDUCED.matches; }", JS)
        self.assertIn('REDUCED.addEventListener("change", applyMotion);', JS)
        self.assertIn("if (live.core) live.core.setStill(stillWanted());", JS)
        self.assertNotIn("requestAnimationFrame", JS)       # the core runs the only loop
        for kept in ('.presence[data-state="alert"] .presence-state', '.today-focus[data-state="alert"]',
                     ".discoveries.emphasis", '.rail[data-state="review"]'):
            self.assertIn(kept, CSS)  # state still shown by colour, opacity, border and layout

    def test_paused_look_is_still_and_dim(self):
        paused = re.search(r"paused: \{([^}]*)\}", CORE_JS).group(1)
        for still in ("spin: 0,", "orbit: 0,", "depth: 0.0,", "warm: 0.0,", "alert: 0.0,"):
            self.assertIn(still, paused)             # no turn, no breath, no Alert emphasis
        self.assertIn('function moving() { return visual() !== "paused" && !ui.still && !voice.held; }', CORE_JS)
        self.assertNotIn("setInterval", JS)
        # the whole page holds still: no animation or transition anywhere while Paused
        rule = next(body for sel, body in css_rules(CSS) if sel.startswith('body[data-state="paused"] *'))
        self.assertIn("animation: none !important", rule)
        self.assertIn("transition: none !important", rule)
        self.assertIn("document.body.dataset.state = p.state", JS)
        # the core takes the server's state, Paused included; nothing eases while it is still
        self.assertIn("live.core.setPresence(p.state);", JS)
        self.assertIn("const k = moving() ? 1 - Math.exp(-dt * 2.4) : 1;", CORE_JS)
        for gone in ("drawGate", "torii", "createSphere"):
            self.assertNotIn(gone, JS)

    def test_alert_vermilion_follows_the_urgent_items(self):
        # only an item the server toned urgent is marked vermilion on the core
        self.assertIn('alert: item.tone === "urgent", review: item.kind === "review" }));', JS)
        self.assertIn("if (n.alert && look.alert > 0.01) return V.lerp(ICE, [1.0, 0.3, 0.16], look.alert);", CORE_JS)

    def test_no_text_claims_a_capability_kaguya_lacks(self):
        # "Listening" names only the real push-to-talk session (Milestone 21): outside the voice
        # section, once, as the key of the core caption's line; inside it, as the session's state
        # and the Start/Stop Listening control. Nothing says Kaguya listens on its own.
        start, end = JS.index("/* --- voice: push to talk"), JS.index("/* --- ask (")
        voice_js, rest = JS[start:end].lower(), JS[:start] + JS[end:]
        caption = '  listening: "Taking in a request you started.",'
        self.assertEqual(rest.count("listening"), 1)
        self.assertIn(caption, rest)
        for allowed in ('listening: "listening. press stop listening', "start listening",
                        "stop listening", '"listening"'):
            voice_js = voice_js.replace(allowed, "")
        self.assertNotIn("listening", voice_js)
        html = HTML.lower()
        for allowed in ("start listening",):
            html = html.replace(allowed, "")
        text = html + rest.replace(caption, "").lower() + voice_js
        for word in ("listening", "watching", "monitoring", "recording", "online", "connected",
                     "syncing", "cloud on"):
            self.assertNotIn(word, text)

    def test_page_script_makes_only_local_api_requests_and_injects_no_html(self):
        self.assertEqual(JS.count("fetch("), 1)  # only inside api()
        for path in re.findall(r'api\(\s*[`"]([^`"]+)', JS):
            self.assertTrue(path.startswith("/api/"), path)
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                       "new Function", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon",
                       "import(", "localStorage"):
            self.assertNotIn(banned, JS)
        # the core and its toolkit make no request at all
        for name in ("core.js", "gl.js"):
            code = (STATIC / "core" / name).read_text()
            for banned in ("fetch(", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "/api",
                           "localStorage", "sessionStorage", "indexedDB", "document.cookie", "http://",
                           "https://", "innerHTML", "eval(", "new Function", "import("):
                self.assertNotIn(banned, code, f"{name}: {banned}")

    def test_browser_makes_no_work_decisions(self):
        # urgency, ring placement, state and guidance arrive from kaguya/views.py
        for decided_by_server in (".due", "Date.parse", ".urgency", "> 2"):
            self.assertNotIn(decided_by_server, JS)
        for field in ("t.orbit", "t.empty_state", "p.state", "status.privacy", "p.counts.review"):
            self.assertIn(field, JS)


class BrowserCase(ViewCase):
    """Renders the real page in headless Chrome against a temporary data directory."""

    def setUp(self):
        super().setUp()
        self.srv = desktop.KaguyaServer(self.data_dir, 0, token="render-token")
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()
        self.profile = str(temp_dir(self, "kaguya-chrome-"))

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.profile, ignore_errors=True)
        super().tearDown()

    def render(self, view="", width=1440, reduced=False):
        """The page as first opened (no view named: the core alone), or with a view's overlay."""
        url = f"http://127.0.0.1:{self.srv.port}/?t=render-token" + (f"#{view}" if view else "")
        out = subprocess.run(
            [CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
             "--disable-background-networking", "--disable-component-update",
             "--disable-sync", "--no-default-browser-check", f"--user-data-dir={self.profile}",
             f"--window-size={width},1000", "--virtual-time-budget=6000"]
            + (["--force-prefers-reduced-motion"] if reduced else []) + ["--dump-dom", url],
            capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
        return out.stdout

    def core(self, dom):
        """The core's opening tag as a dict of its attributes. These pages run with
        --disable-gpu, so without WebGL2: the core's fallback, with the same state and items
        (tests/test_live_core.py draws the core itself, with WebGL)."""
        tag = re.search(r'<figure class="core"[^>]*>', dom)
        self.assertIsNotNone(tag, "no core on Today")
        return dict(re.findall(r'([\w-]+)="([^"]*)"', tag.group(0)))

    def data_bytes(self):
        return {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                if p.is_file() and p.name != ".lock"}

    def soon(self, days):
        return (date.today() + timedelta(days=days)).isoformat()

    def make_state(self, state):
        """Stored data that the server reads as one of Kaguya's five states."""
        if state == "focused":
            self.add("Draft the outline", due=self.soon(5))
        elif state == "review":
            self.enqueue(candidate("cand0001"))
        elif state in ("alert", "paused"):
            self.add("Send the agenda", due=self.soon(-3))
            self.enqueue(candidate("cand0002"))
        self.policy.set_secretary_mode(state != "paused")



@unittest.skipUnless(os.path.exists(CHROME), "Google Chrome is not installed")
class BrowserRenderTest(BrowserCase):
    def test_empty_and_populated_today_render_without_writing(self):
        before = self.data_bytes()
        dom = self.render()
        self.assertIn('id="presence-state" role="status" aria-live="polite">Paused<', dom)
        self.assertIn("approved but not indexed yet", dom)
        self.assertIn('class="paused-chip"', dom)  # visible: no "hidden" class
        self.assertRegex(dom, r'data-view="today" aria-current="page"')
        self.assertIn("Orbits: 0 now, 0 soon, 0 later.", dom)
        # the first screen is the core alone: every overlay closed, Today loaded behind its button
        for overlay in ("rail", "sheet", "details", "panel", "ask"):
            self.assertRegex(dom, f'id="{overlay}"[^>]*data-open="false"')
        self.assertRegex(dom, r'<main id="main" tabindex="-1">\s*<div class="stage" id="stage"><figure class="core"')
        self.assertNotIn('class="hero"', dom)
        self.assertNotIn("<img", dom)
        self.assertEqual(self.data_bytes(), before)

        late = self.add("Send the agenda", next_action="email the team", due="2026-01-01")
        self.enqueue(candidate("cand0001"))
        self.policy.set_secretary_mode(True)
        before = self.data_bytes()
        dom = self.render()
        self.assertIn("Send the agenda", dom)
        self.assertIn(">Alert<", dom)
        self.assertIn('class="paused-chip hidden"', dom)
        self.assertIn("suggestion awaits you", dom)
        self.assertIn(f"Focus: {late.title}.", dom)
        self.assertEqual(self.data_bytes(), before)

    def test_each_state_is_drawn_from_the_server(self):
        for state in ("calm", "focused", "review", "alert", "paused"):
            with self.subTest(state=state):
                self.make_state(state)
                before = self.data_bytes()
                dom = self.render()
                fig = self.core(dom)
                self.assertEqual((fig["data-state"], fig["data-presence"]), (state, state))
                self.assertEqual(fig["data-motion-setting"], "on")
                self.assertEqual(fig["role"], "group")
                self.assertEqual(fig["data-gl"], "unavailable")      # the text fallback
                self.assertIn(f"Kaguya's core: {state.capitalize()}", fig["aria-label"])
                self.assertRegex(dom, f'<section class="today-focus" data-state="{state}"')
                self.assertRegex(dom, f'id="presence" data-state="{state}"')
                self.assertRegex(dom, f'id="rail"[^>]*data-state="{state}"')
                label = re.search(r'id="presence-state"[^>]*>([^<]*)<', dom).group(1)
                self.assertEqual(label, state.capitalize())
                self.assertEqual(fig["data-loop"], "still")            # nothing animates without WebGL2
                self.assertIn('class="core-fallback" role="note"', dom)
                self.assertEqual(self.data_bytes(), before)
                if state == "focused":
                    self.assertIn("Focus: Draft the outline.", dom)
                if state == "review":
                    self.assertIn('class="surface discoveries emphasis"', dom)
                if state == "alert":
                    self.assertIn('<span class="tag urgent">overdue</span>', dom)
                self.tearDown()
                self.setUp()

    def test_paused_overrides_every_other_state(self):
        self.add("Send the agenda", due=self.soon(-3))            # would be Alert
        self.add("Draft the outline", due=self.soon(4))           # would be Focused
        self.enqueue(candidate("cand0001"))                       # would be Review
        dom = self.render()
        self.assertEqual(self.core(dom)["data-state"], "paused")
        self.assertIn('class="paused-chip"', dom)
        self.assertIn("Secretary Mode is paused, so Kaguya reads nothing.", dom)
        self.assertNotIn('class="surface discoveries emphasis"', dom)  # no Review emphasis

    def accents(self, dom):
        """What the core marks in vermilion, as the page reports it: the focus at its centre
        and the urgent items orbiting it, both only as the server toned them."""
        fig = self.core(dom)
        now = re.search(r'<span title="[^"]*"><b>Now</b> (\d+)</span>', dom)
        urgent = re.findall(r'<button type="button" class="node-label is-alert" data-node="([^"]+)"', dom)
        return {"core": fig["data-urgent-core"], "orbit": fig["data-urgent"].split(), "now": int(now.group(1)),
                "buttons": urgent}

    def test_alert_with_the_urgent_item_on_the_core_leaves_the_now_orbit_quiet(self):
        self.policy.set_secretary_mode(True)
        self.add("Send the agenda", due=self.soon(-3))
        self.add("Draft the outline", due=self.soon(6))
        dom = self.render()
        a = self.accents(dom)
        self.assertEqual(self.core(dom)["data-state"], "alert")
        self.assertEqual(a["core"], "true")
        self.assertEqual(a["now"], 0)
        self.assertEqual(a["orbit"], [])           # no item marked with nothing urgent orbiting
        self.assertEqual(a["buttons"], [])

    def test_alert_with_an_urgent_item_on_the_now_orbit_marks_that_item(self):
        self.policy.set_secretary_mode(True)
        self.add("Send the agenda", due=self.soon(-3))
        late = self.add("File the receipts", due=self.soon(-1))
        dom = self.render()
        a = self.accents(dom)
        self.assertEqual(a["core"], "true")
        self.assertGreaterEqual(a["now"], 1)
        self.assertEqual(a["orbit"], [late.id])
        self.assertEqual(a["buttons"], [late.id])
        self.assertIn('aria-label="File the receipts. Now orbit, overdue.', dom)

    def test_no_urgent_items_means_no_vermilion_emphasis(self):
        for state in ("calm", "focused", "review"):
            with self.subTest(state=state):
                self.make_state(state)
                a = self.accents(self.render())
                self.assertEqual((a["core"], a["orbit"], a["buttons"]), ("false", [], []))
                self.tearDown()
                self.setUp()

    def test_reduced_motion_alert_keeps_the_same_emphasis(self):
        self.policy.set_secretary_mode(True)
        self.add("Send the agenda", due=self.soon(-3))
        late = self.add("File the receipts", due=self.soon(-1))
        dom = self.render(reduced=True)
        a = self.accents(dom)
        fig = self.core(dom)
        self.assertEqual((fig["data-motion-setting"], fig["data-loop"], fig["data-state"]),
                         ("reduced", "still", "alert"))
        self.assertEqual((a["core"], a["orbit"]), ("true", [late.id]))
        self.assertIn(">Alert<", dom)

    def test_an_already_paused_page_opens_still(self):
        self.make_state("paused")
        dom = self.render()
        fig = self.core(dom)
        self.assertEqual((fig["data-state"], fig["data-loop"]), ("paused", "still"))
        self.assertRegex(dom, r'<body[^>]*data-state="paused"')
        self.assertEqual(self.accents(dom)["core"], "true")         # the item is still marked
        self.assertIn('class="privacy-mark"', dom)                  # privacy marker stays
        self.assertIn("Kaguya · <span class=\"core-word\">Paused</span>", dom)

    def test_reduced_motion_keeps_the_same_state(self):
        self.make_state("alert")
        dom = self.render(reduced=True)
        fig = self.core(dom)
        self.assertEqual((fig["data-motion-setting"], fig["data-loop"]), ("reduced", "still"))
        self.assertEqual(fig["data-state"], "alert")
        self.assertIn(">Alert<", dom)
        self.assertIn('<span class="tag urgent">overdue</span>', dom)

    def test_empty_today_is_the_sphere_and_one_next_step(self):
        self.policy.set_secretary_mode(True)
        dom = self.render()
        self.core(dom)
        self.assertIn("No focus today.", dom)
        self.assertEqual(dom.count('class="next-step"'), 1)
        self.assertIn("Run a supervised refresh to index it.", dom)
        self.assertIn('class="quiet-line"', dom)   # one line, not a run of empty sections
        self.assertNotIn('aria-label="Urgent and upcoming"', dom)
        self.assertNotIn('aria-label="Pending discoveries"', dom)

    def test_narrow_width_keeps_the_sphere_and_every_state_row(self):
        self.make_state("review")
        dom = self.render(width=600)
        self.assertEqual(self.core(dom)["data-state"], "review")
        for node_id in ("presence-state", "st-mode", "st-privacy", "st-mic", "st-voice"):
            self.assertIn(f'id="{node_id}"', dom)

    def test_titles_and_lines_cannot_inject_markup(self):
        self.policy.set_secretary_mode(True)
        self.add('<img src=x onerror="alert(1)"><b>bold</b>', due=self.soon(2))
        dom = self.render()
        self.assertNotIn('<img src="x"', dom)
        self.assertNotIn("<b>bold</b>", dom)
        self.assertIn("&lt;img src=x", dom)

    def test_every_view_renders_its_title(self):
        for view, title in (("projects", "Projects"), ("commitments", "Commitments"),
                            ("review", "Review Queue"), ("sources", "Sources"),
                            ("activity", "Activity")):
            dom = self.render(view)
            self.assertIn(f'<h1 id="title" tabindex="-1">{title}</h1>', dom, view)
            self.assertNotIn("Could not load", dom)


HARNESS = r"""
(function () {
  const out = {};
  const done = () => { const pre = document.createElement("pre"); pre.id = "harness";
    pre.textContent = JSON.stringify(out); document.body.append(pre); };
  const wait = (find, then, n) => { const v = find(); if (v) then(v);
    else if ((n || 0) < 300) setTimeout(() => wait(find, then, (n || 0) + 1), 20); else { out.timeout = true; done(); } };
  const ids = (sel) => [...document.querySelectorAll(sel)].map((b) => b.dataset.node).sort();
  // without WebGL2 the core's items are buttons in its fallback; selecting one works the same
  wait(() => document.querySelector('.core-fallback .node-label:not([data-node="review"])'), (node) => {
    const fig = document.querySelector(".core");
    const box = document.querySelector("#details .focus");
    const details = () => document.getElementById("details").dataset.open;
    out.id = node.dataset.node;
    out.gl = fig.dataset.gl;
    out.loop = fig.dataset.loop;
    out.nodes = ids(".core .node-label");
    out.tabbable = [...document.querySelectorAll(".core .node-label")].every((b) => b.tagName === "BUTTON" && b.tabIndex === 0);
    out.label = node.getAttribute("aria-label");
    // select expands the item beside the core
    node.focus();
    node.click();
    out.selected = [fig.dataset.selected, node.getAttribute("aria-pressed"), box.dataset.mode, details()];
    out.selectionText = box.textContent;
    out.returnFocused = document.activeElement && document.activeElement.classList.contains("return");
    // Escape returns to orbit and gives focus back to the item
    document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    out.afterEscape = [fig.dataset.selected, box.dataset.mode, document.activeElement === node,
      node.getAttribute("aria-pressed")];
    out.defaultBack = details() === "false" && box.textContent === "";
    // select again, then expand Details, then use the Return button
    node.click();
    const more = [...box.querySelectorAll("button")].find((b) => b.textContent === "Details");
    out.hasDetails = Boolean(more);
    if (more) more.click();
    wait(() => { const d = box.querySelector(".details:not(.hidden)");
                 return d && !d.textContent.includes("Loading") ? d : null; }, (d) => {
      out.details = d.textContent;
      box.querySelector(".return").click();
      out.afterReturn = [fig.dataset.selected, box.dataset.mode, document.activeElement === node, details()];
      out.loopAfter = fig.dataset.loop;
      done();
    });
  });
})();
"""


class HarnessHandler(desktop.Handler):
    """Test only: the real page plus one script that plays the owner's hovers and clicks."""

    def _static(self, name):
        if name == "harness.js":
            return self._send(200, HARNESS.encode(), "application/javascript; charset=utf-8")
        if name == "index.html":
            page = HTML.replace('<script src="/static/app.js"></script>',
                                '<script src="/static/app.js"></script>'
                                '<script src="/static/harness.js"></script>')
            return self._send(200, page.encode(), "text/html; charset=utf-8")
        return super()._static(name)


@unittest.skipUnless(os.path.exists(CHROME), "Google Chrome is not installed")
class CoreFallbackInteractionTest(BrowserCase):
    """Without WebGL2, the core's items are buttons: selection opens the details overlay;
    Details, Escape and Return work there,
    in Chrome (tests/test_live_core.py plays the same on the drawn core)."""

    def setUp(self):
        super().setUp()
        self.srv.RequestHandlerClass = HarnessHandler

    def play(self, reduced=True):
        dom = self.render(reduced=reduced)
        found = re.search(r'<pre id="harness">(.*?)</pre>', dom, re.S)
        self.assertIsNotNone(found, dom[-2000:])
        return json.loads(found.group(1).replace("&quot;", '"').replace("&lt;", "<")
                          .replace("&gt;", ">").replace("&amp;", "&"))

    def test_select_details_escape_and_return(self):
        self.policy.set_secretary_mode(True)
        self.add("Send the agenda", due=self.soon(1))
        near = self.add("Book the room", due=self.soon(2))
        self.enqueue(candidate("cand0001"))
        before = self.data_bytes()
        r = self.play()
        self.assertNotIn("timeout", r)
        self.assertEqual((r["gl"], r["loop"]), ("unavailable", "still"))
        self.assertEqual(r["id"], near.id)
        self.assertEqual(r["nodes"], sorted([near.id, "review"]))   # the focus is the core itself
        self.assertTrue(r["tabbable"])
        self.assertIn("Book the room. Now orbit.", r["label"])      # the server put it on Now
        self.assertEqual(r["selected"], [r["id"], "true", "selected", "true"])   # in the details overlay
        self.assertIn("orbit · selected", r["selectionText"])
        self.assertIn("Return to orbit", r["selectionText"])
        self.assertTrue(r["returnFocused"])
        self.assertEqual(r["afterEscape"], ["", "default", True, "false"])
        self.assertTrue(r["defaultBack"])
        self.assertTrue(r["hasDetails"])
        self.assertIn("notes/plan.md", r["details"])
        self.assertEqual(r["afterReturn"], ["", "default", True, "false"])
        self.assertEqual(self.data_bytes(), before)  # looking changes nothing

    def test_paused_selection_never_starts_motion(self):
        self.add("Send the agenda", due=self.soon(1))
        self.add("Book the room", due=self.soon(2))
        before = self.data_bytes()
        r = self.play(reduced=False)     # full motion allowed, but Secretary Mode is paused
        self.assertNotIn("timeout", r)
        self.assertEqual((r["loop"], r["loopAfter"]), ("still", "still"))
        self.assertEqual(r["selected"][1:], ["true", "selected", "true"])
        self.assertEqual(r["afterEscape"], ["", "default", True, "false"])
        self.assertEqual(self.data_bytes(), before)
