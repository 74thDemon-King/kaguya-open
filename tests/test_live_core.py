"""Milestone 18: the animated core is the live command center's primary visual presence.

The core is core/core.js, the renderer developed in the render study (which now loads it
too). On Today it shows the server's state (views.presence) and up to four of the items the
server placed on its rings; it reads nothing, decides nothing and acts on nothing. The static
tests always run. The browser tests draw the real page, with a temporary data directory, in
headless Chrome with software WebGL when KAGUYA_BROWSER_TESTS=1 (tests/test_desktop_interface.py
covers the same page without WebGL, where the core falls back to text and buttons).
"""

import json
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

from kaguya import voice
from kaguya_desktop import server as desktop

from .test_core_presence import python_events
from .test_desktop_interface import CHROME, HTML, STATIC, BrowserCase
from .test_render_study import BROWSER

JS = (STATIC / "app.js").read_text()
CORE_JS = (STATIC / "core" / "core.js").read_text()
PRESENCE = ("calm", "focused", "review", "alert", "paused")


def code(text):
    """The script without its comments: what it does, not what it says about itself."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?m)(^|[^:\\])//.*$", r"\1", text)


JS_CODE, CORE_CODE = code(JS), code(CORE_JS)


class LivePageStructureTest(unittest.TestCase):
    def test_the_page_loads_the_shared_core_and_no_study(self):
        self.assertEqual(re.findall(r'<script src="([^"]+)"', HTML),
                         ["/static/core/gl.js", "/static/core/core.js", "/static/app.js"])
        for text in (HTML, JS_CODE, CORE_CODE):
            self.assertNotIn("render-study", text)

    def test_the_old_illustration_is_gone(self):
        for gone in ("createSphere", "drawGate", "icosphere()", "hero-sphere", '"sphere"', "torii"):
            self.assertNotIn(gone, JS)
        self.assertNotIn(".sphere", (STATIC / "app.css").read_text())

    def test_the_core_takes_its_state_from_the_server_only(self):
        # one presence call, with the state the server named (Today's or any view's status)
        # and, when the server cannot be reached mid-request, its last named state again, which
        # only ends the voice state: nothing is made up
        self.assertEqual(sorted(re.findall(r"live\.core\.setPresence\(([^)]*)\)", JS)),
                         ["live.presence.state, true", "p.state"])
        show = JS[JS.index("function showCore(t) {"):]
        self.assertIn("const p = t.status.presence;", show[:200])
        self.assertIn("  corePresence(p);\n", JS[JS.index("function renderStatus(status) {"):])
        # the items are the server's, in its ring order: the page never ranks or filters them
        self.assertIn("const all = orbit.rings.flatMap((ring) => ring.items.map((item) => ({ item, ring })));", JS)
        self.assertEqual(re.search(r"const MAX_ORBITING = (\d+);", JS).group(1),
                         re.search(r"const MAX_NODES = (\d+);", CORE_JS).group(1))
        for decided in (".due", "Date.parse", "overdue_ids", "urgency"):
            self.assertNotIn(decided, JS[JS.index("/* --- the core"):JS.index("/* --- Today")])

    def test_no_voice_activity_is_made_up(self):
        # The page sends the core a voice event from one place only: it passes on the events of
        # the server's own voice session (Milestone 21), as each /api/voice reply carries them.
        # It never builds one, and it has no speech, microphone or audio API of its own.
        for made in (".present(", "speechSynthesis", "getUserMedia", "AudioContext",
                     "SpeechRecognition", "MediaRecorder", "webkitSpeech"):
            self.assertNotIn(made, JS_CODE)
        self.assertEqual(JS_CODE.count("dispatchEvent"), 1)
        self.assertEqual(JS_CODE.count("CustomEvent"), 1)
        self.assertEqual(JS_CODE.count('"kaguya:voice"'), 1)
        self.assertIn('  for (const e of now) document.dispatchEvent(new CustomEvent("kaguya:voice", { detail: e }));',
                      JS_CODE)
        self.assertEqual(re.findall(r"voiceEvents\(([^)]*)\)", JS_CODE), ["events", "r.events"])
        # one function takes every voice reply, whichever request it answers
        self.assertIn("function voiceReply(r) {\n  voiceEvents(r.events);", JS_CODE)
        self.assertIn("    const r = await api(`/api/voice/${step}`, { ...body, session: PAGE_SESSION });\n    return voiceReply(r);",
                      JS_CODE)
        self.assertIn('api("/api/voice/cancel", {}).then(voiceReply)', JS_CODE)
        self.assertIn('id="st-voice">Off<', HTML)
        # the core receives them only through its validated hook
        self.assertIn('if (opts.hook !== false) document.addEventListener("kaguya:voice", (e) => present(e.detail, false), on);', CORE_JS)

    def test_the_core_never_reads_acts_or_stores(self):
        for banned in ("fetch(", "/api", "XMLHttpRequest", "WebSocket", "sendBeacon", "localStorage",
                       "sessionStorage", "indexedDB", "setTimeout", "setInterval", "Worker(", "http://",
                       "https://", "/api/action", "dispatch(", "confirm(", "TOKEN"):
            self.assertNotIn(banned, CORE_CODE, banned)
        # one animation loop, and only the core runs one
        self.assertNotIn("requestAnimationFrame", JS)
        self.assertEqual(CORE_JS.count("requestAnimationFrame("), 2)

    def test_the_core_has_an_accessible_name_and_description(self):
        self.assertIn('"aria-roledescription": "3D core", "aria-label": "Kaguya\'s core", '
                      '"aria-describedby": "core-description core-hint" });', JS)
        self.assertIn('live.canvas.setAttribute("aria-label", `Kaguya\'s core: ${word}. ${line}`);', JS)
        self.assertIn("It shows Kaguya's state; it reads nothing and acts on nothing.", JS)
        self.assertIn("Drag to turn the core. With the core focused, arrow keys turn it and Home returns it.", JS)


# --- headless Chrome, with software WebGL --------------------------------------------------------

LIVE_COMMON = r"""
  const out = { captured: [], released: [] };
  const held = new Set();
  const realSet = Element.prototype.setPointerCapture, realRelease = Element.prototype.releasePointerCapture;
  Element.prototype.setPointerCapture = function (id) { out.captured.push(id); held.add(id); try { realSet.call(this, id); } catch (_) {} };
  Element.prototype.hasPointerCapture = function (id) { return held.has(id); };
  Element.prototype.releasePointerCapture = function (id) { out.released.push(id); held.delete(id); try { realRelease.call(this, id); } catch (_) {} };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const until = async (f, n) => { for (let i = 0; i < (n || 500); i++) { if (f()) return true; await sleep(20); } return false; };
  let b = null, c = null;   // the core's figure and canvas, once Today has drawn them
  const num = (k) => Number(b.dataset[k]);
  const ready = () => until(() => { b = document.querySelector("figure.core"); c = b && b.querySelector("canvas");
    return !!b && (b.dataset.ready === "true" || b.dataset.gl === "unavailable"); }, 1500);
  const rect = (e) => { const r = e.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; };
  const pe = (type, x, y) => c.dispatchEvent(new PointerEvent(type, { pointerId: 7, pointerType: "mouse",
    isPrimary: true, button: 0, buttons: type === "pointerup" ? 0 : 1, clientX: x, clientY: y, bubbles: true, cancelable: true }));
  const key = (k) => c.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true }));
  const drawn = async (before) => until(() => num("frames") > before);
  const lum = () => { const gl = c.getContext("webgl2"); const px = new Uint8Array(4 * 48 * 48);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.readPixels(Math.floor(gl.drawingBufferWidth / 2) - 24, Math.floor(gl.drawingBufferHeight / 2) - 24, 48, 48, gl.RGBA, gl.UNSIGNED_BYTE, px);
    let s = 0; for (let i = 0; i < px.length; i += 4) s += px[i] + px[i + 1] + px[i + 2]; return s / (3 * 48 * 48); };
  const send = (detail) => document.dispatchEvent(new CustomEvent("kaguya:voice", { detail }));
  const opened = (id) => document.getElementById(id).dataset.open === "true";
  const visible = (e) => !!e && getComputedStyle(e).visibility === "visible" && rect(e).w > 0;
  // an overlay's open or close transition has finished (none run with Paused or Reduce Motion)
  const settled = (id) => until(() => document.getElementById(id).getAnimations().length === 0, 150);
  const view = async (name) => {   // the views overlay, then a view: it opens over the core
    if (!opened("rail")) document.querySelector('.opener[data-overlay="rail"]').click();
    document.querySelector(`.rail [data-view="${name}"]`).click();
    await until(() => document.getElementById("view").dataset.shown === name && opened("sheet")); await sleep(60); };
  const done = () => { const pre = document.createElement("pre"); pre.id = "harness";
    pre.textContent = JSON.stringify(out); document.body.append(pre); new Image().src = "/static/release.gif"; };
  const fail = (why) => { out.timeout = why; done(); };
"""

GIF = (b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04"
       b"\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;")


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class LiveCoreBrowserTest(BrowserCase):
    """The real command center at /, its core drawn with WebGL, against a temporary data dir."""

    def play(self, script, size="1440,900", reduced=False, before=None):
        requests, released = [], threading.Event()
        page = HTML.replace('<script src="/static/app.js"></script>',
                            '<script src="/static/app.js"></script><script src="/static/harness.js"></script>'
                            '<img src="/static/hold.gif" alt="" hidden>')
        if before:   # a test-only script that runs before the core's own
            page = page.replace('<script src="/static/core/gl.js"></script>',
                                '<script src="/static/before.js"></script><script src="/static/core/gl.js"></script>')
        harness = "(async function () {" + LIVE_COMMON + script + "\n})().catch((e) => { out.error = String(e && e.stack || e); done(); });"

        class Harness(desktop.Handler):
            def do_GET(self):  # noqa: N802
                requests.append("GET " + self.path.split("?")[0])
                return super().do_GET()

            def do_POST(self):  # noqa: N802
                requests.append("POST " + self.path)
                return super().do_POST()

            def _static(self, name):
                if name == "index.html":
                    return self._send(200, page.encode(), "text/html; charset=utf-8")
                if name == "harness.js":
                    return self._send(200, harness.encode(), "application/javascript")
                if name == "before.js" and before:
                    return self._send(200, before.encode(), "application/javascript")
                if name == "hold.gif":
                    released.wait(200)
                    return self._send(200, GIF, "image/gif")
                if name == "release.gif":
                    released.set()
                    return self._send(200, GIF, "image/gif")
                return super()._static(name)
        self.srv.RequestHandlerClass = Harness
        profile = tempfile.mkdtemp(prefix="kaguya-live-core-chrome-")
        try:
            dom = subprocess.run(
                [CHROME, "--headless=new", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                 "--no-first-run", "--disable-background-networking", "--disable-sync",
                 "--disable-component-update", "--no-default-browser-check", f"--user-data-dir={profile}",
                 f"--window-size={size}"] + (["--force-prefers-reduced-motion"] if reduced else [])
                + ["--dump-dom", f"http://127.0.0.1:{self.srv.port}/?t=render-token"],
                capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL).stdout
        finally:
            shutil.rmtree(profile, ignore_errors=True)
        found = re.search(r'<pre id="harness">(.*?)</pre>', dom, re.S)
        self.assertIsNotNone(found, dom[-2000:])
        h = json.loads(found.group(1).replace("&quot;", '"').replace("&amp;", "&")
                       .replace("&lt;", "<").replace("&gt;", ">"))
        self.assertNotIn("timeout", h, h)
        self.assertNotIn("error", h, h)
        self.requests = requests
        return h, dom

    def assert_read_only(self, before):
        """Viewing and turning the core changed no stored or audit file, and the page asked the
        server only for its own files and views: no POST, no detail it was not shown."""
        self.assertEqual(self.data_bytes(), before)
        self.assertEqual([r for r in self.requests if r.startswith("POST")], [])
        for r in self.requests:
            path = r.split(" ", 1)[1]
            self.assertTrue(path == "/" or path.startswith("/static/") or path.startswith("/api/view/"), r)

    def seed(self, state, more=False):
        self.make_state(state)
        if more:   # more items to orbit, due far enough out to leave the state as it was
            self.add("Prepare the quarterly report", due=self.soon(9))
            self.add("Review the venue contract", due=self.soon(12))

    def test_the_first_screen_is_the_full_screen_core(self):
        self.seed("alert", more=True)
        before = self.data_bytes()
        h, dom = self.play(r"""
  if (!(await ready())) return fail("ready");
  out.gl = b.dataset.gl; out.presence = b.dataset.presence; out.state = b.dataset.state;
  out.voice = b.dataset.voice; out.nodes = b.dataset.nodes.split(" ").filter(Boolean);
  out.labels = [...b.querySelectorAll(".core-labels .node-label")].map((l) => l.dataset.node);
  out.onStage = document.getElementById("stage").contains(b) && document.getElementById("main").contains(b);
  out.old = [!!document.querySelector(".hero"), !!document.querySelector(".sphere"), !!document.querySelector(".hero-sphere"),
    document.querySelectorAll("canvas").length, document.querySelectorAll("img:not([hidden])").length];
  const cr = rect(c);
  out.fills = cr.x <= 1 && cr.y <= 1 && cr.w >= innerWidth - 1 && cr.h >= innerHeight - 1;
  out.closed = ["rail", "sheet", "details", "panel", "ask"].map((id) => [opened(id), document.getElementById(id).inert,
    visible(document.getElementById(id))]);
  // what covers the middle of the window is the core itself, not a card
  const hit = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
  out.centre = hit === c || c.contains(hit) || b.contains(hit);
  const f0 = num("frames"); await sleep(2400); out.framesGained = num("frames") - f0;   // software GL, full window
  out.loop = b.dataset.loop; out.lum = lum();
  out.word = b.querySelector(".core-word").textContent; out.line = b.querySelector(".core-line").textContent;
  out.sentence = document.getElementById("presence-sentence").textContent;
  out.aria = c.getAttribute("aria-label"); out.tab = c.tabIndex;
  out.described = c.getAttribute("aria-describedby").split(" ").map((id) => !!document.getElementById(id));
  out.description = document.getElementById("core-description").textContent;
  out.bar = ["presence-state", "core-motion"].map((id) => visible(document.getElementById(id)));
  out.barText = document.getElementById("presence-state").textContent;
  // privacy and Secretary Mode, then Ask: visible once opened
  document.querySelector('.opener[data-overlay="panel"]').click(); await sleep(450);
  out.panel = ["st-mode", "st-privacy", "st-sources", "st-mic", "st-cloud"].map((id) => visible(document.getElementById(id)));
  document.querySelector('.opener[data-overlay="ask"]').click(); await sleep(450);
  out.ask = ["st-voice", "ask-input"].map((id) => visible(document.getElementById(id)));
  out.sections = [...document.querySelectorAll("section[aria-label]")].map((s) => s.getAttribute("aria-label"));
  out.resources = performance.getEntriesByType("resource").map((e) => e.name).filter((n) => !n.startsWith(location.origin));
  done();""")
        self.assertEqual((h["gl"], h["presence"], h["state"], h["voice"]), ("webgl2", "alert", "alert", "idle"))
        self.assertTrue(h["onStage"])
        self.assertEqual(h["old"], [False, False, False, 1, 0])   # no card, no sphere, no portrait: one canvas
        self.assertTrue(h["fills"])                               # the core fills the window
        self.assertEqual(h["closed"], [[False, True, False]] * 5)  # every overlay closed at first
        self.assertTrue(h["centre"])
        self.assertEqual(h["loop"], "running")
        self.assertGreater(h["framesGained"], 3)
        self.assertGreater(h["lum"], 20)                     # it is drawn, bright at its centre
        self.assertEqual(sorted(h["labels"]), sorted(h["nodes"]))
        self.assertTrue(1 <= len(h["nodes"]) <= 4)
        self.assertEqual(h["word"], "Alert")
        self.assertIn("overdue", h["line"])
        self.assertEqual(h["line"], h["sentence"])            # the server's sentence, as the panel shows it
        self.assertEqual(h["aria"], "Kaguya's core: Alert. " + h["sentence"])
        self.assertEqual(h["tab"], 0)
        self.assertEqual(h["described"], [True, True])
        self.assertIn("Focus: Send the agenda.", h["description"])
        self.assertIn("it reads nothing and acts on nothing", h["description"])
        self.assertEqual((h["bar"], h["barText"]), ([True, True], "Alert"))   # the state, in the top bar
        self.assertEqual(h["panel"], [True] * 5)              # privacy and Secretary Mode, once opened
        self.assertEqual(h["ask"], [True, True])              # the voice row and the typed Ask
        for section in ("Focus for today", "Urgent and upcoming", "Pending discoveries", "Privacy", "Secretary Mode"):
            self.assertIn(section, h["sections"])
        self.assertEqual(h["resources"], [])                 # nothing from another origin
        self.assert_read_only(before)

    def test_overlays_open_close_with_escape_and_leave_the_core_as_it_was(self):
        self.seed("focused", more=True)
        before = self.data_bytes()
        h, _ = self.play(r"""
  if (!(await ready())) return fail("ready");
  const announce = document.getElementById("announce");
  // turn the core first: no overlay may reset it
  c.focus(); let f0 = num("frames"); key("ArrowRight"); await drawn(f0); key("ArrowRight"); await sleep(300);
  const yaw0 = b.dataset.yaw, state0 = b.dataset.state;
  out.rows = [];
  for (const id of ["rail", "panel", "ask"]) {
    // Privacy has no button in the bar: it opens from the end of Views
    const views = document.querySelector('.opener[data-overlay="rail"]');
    const opener = id === "panel" ? document.querySelector(".rail-privacy") : document.querySelector(`.opener[data-overlay="${id}"]`);
    if (id === "panel") { views.click(); await sleep(420); if (!visible(opener)) return fail("views"); }
    opener.focus(); opener.click(); await sleep(420);
    const node = document.getElementById(id);
    const row = { id, open: opened(id), shown: visible(node), expanded: opener.getAttribute("aria-expanded"),
      focusInside: node.contains(document.activeElement), said: announce.textContent,
      state: b.dataset.state, loop: b.dataset.loop, active: b.dataset.active };
    f0 = num("frames"); await sleep(1000); row.drawing = num("frames") - f0 > 1;   // the core carries on behind
    document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    await until(() => !visible(node), 100);
    Object.assign(row, { closed: !opened(id), hidden: !visible(node), back: document.activeElement === opener,
      expandedAfter: opener.getAttribute("aria-expanded"), saidAfter: announce.textContent });
    out.rows.push(row);
    if (id === "panel") { views.click(); await until(() => !opened("rail"), 100); }
  }
  // a view over the core: the core stays interactive beside it, and its labels still select
  await view("commitments");
  out.sheet = [opened("sheet"), document.getElementById("title").textContent, b.dataset.state];
  const r = rect(c), x = r.x + r.w * 0.5, y = r.y + r.h * 0.55;
  const yaw1 = Number(b.dataset.yaw);
  f0 = num("frames"); pe("pointerdown", x, y);
  for (let i = 1; i <= 4; i++) { const g = num("frames"); pe("pointermove", x + i * 10, y); await drawn(g); }
  pe("pointerup", x + 40, y);
  out.turnedBehind = Number(b.dataset.yaw) !== yaw1;
  const label = b.querySelector(".core-labels .node-label");
  label.click(); await sleep(120);
  out.details = [opened("details"), opened("sheet"), document.querySelector("#details .focus").dataset.mode];
  document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
  await sleep(120);
  out.afterDetails = [opened("details"), opened("sheet"), b.dataset.selected, document.activeElement === label];  // the view comes back
  document.getElementById("title").focus();
  document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
  await sleep(420);
  out.afterSheet = [opened("sheet"), location.hash, b.dataset.state];
  out.end = [b.dataset.state === state0, b.dataset.loop, document.querySelectorAll("canvas").length];
  out.yaw0 = yaw0;
  done();""")
        for row in h["rows"]:
            with self.subTest(overlay=row["id"]):
                self.assertTrue(row["open"] and row["shown"] and row["focusInside"], row)
                self.assertEqual(row["expanded"], "true")
                self.assertTrue(row["said"].endswith("opened."), row)
                self.assertEqual((row["state"], row["loop"], row["active"]), ("focused", "running", "true"))
                self.assertTrue(row["drawing"])
                self.assertTrue(row["closed"] and row["hidden"] and row["back"], row)   # Escape; focus returns
                self.assertEqual(row["expandedAfter"], "false")
                self.assertTrue(row["saidAfter"].endswith("closed."), row)
        self.assertEqual(h["sheet"], [True, "Commitments", "focused"])
        self.assertTrue(h["turnedBehind"])
        self.assertEqual(h["details"], [True, False, "selected"])
        self.assertEqual(h["afterDetails"], [False, True, "", True])
        self.assertEqual(h["afterSheet"], [False, "", "focused"])
        self.assertEqual(h["end"], [True, "running", 1])
        self.assert_read_only(before)

    def test_each_server_state_maps_to_the_core(self):
        script = r"""
  if (!(await ready())) return fail("ready");
  out.presence = b.dataset.presence; out.state = b.dataset.state; out.loop = b.dataset.loop;
  out.word = b.querySelector(".core-word").textContent; out.label = document.getElementById("presence-state").textContent;
  out.body = document.body.dataset.state; out.hero = document.querySelector(".today-focus").dataset.state;
  const f0 = num("frames"), t0 = b.dataset.time; await sleep(2400);   // software GL, full window
  out.framesGained = num("frames") - f0; out.timeMoved = b.dataset.time !== t0;
  out.voice = [b.dataset.voice, b.dataset.accepted, b.dataset.rejected];
  out.motion = document.querySelector(".core-motion").textContent;
  done();"""
        for state in PRESENCE:
            with self.subTest(state=state):
                self.seed(state)
                h, _ = self.play(script, size="1100,800")
                self.assertEqual((h["presence"], h["state"], h["hero"], h["body"]), (state,) * 4)
                self.assertEqual(h["word"], state.capitalize())
                self.assertEqual(h["label"], state.capitalize())
                self.assertEqual(h["voice"], ["idle", "0", "0"])       # no voice activity made up
                if state == "paused":   # Paused overrides all motion: not one frame more
                    self.assertEqual((h["loop"], h["framesGained"], h["timeMoved"]), ("still", 0, False))
                    self.assertEqual(h["motion"], "Motion: Still (Paused)")
                else:
                    self.assertEqual(h["loop"], "running")
                    self.assertGreater(h["framesGained"], 3)
                    self.assertTrue(h["timeMoved"])
                self.tearDown()
                self.setUp()

    STILL_SCRIPT = r"""
  if (!(await ready())) return fail("ready");
  await sleep(150);
  let f0 = num("frames"); const t0 = [b.dataset.time, b.dataset.spin, b.dataset.breath];
  await sleep(1500);
  out.idle = { gained: num("frames") - f0, same: JSON.stringify(t0) === JSON.stringify([b.dataset.time, b.dataset.spin, b.dataset.breath]),
    loop: b.dataset.loop, state: b.dataset.state, motion: b.dataset.motion, word: b.querySelector(".core-word").textContent,
    button: [document.querySelector(".core-motion").textContent, document.querySelector(".core-motion").disabled] };
  // hovering and turning still draw, one frame each, and nothing starts to move
  const label = b.querySelector(".core-labels .node-label");
  f0 = num("frames"); label.dispatchEvent(new PointerEvent("pointerenter")); await drawn(f0);
  out.hover = [b.dataset.hover, num("frames") - f0];
  label.dispatchEvent(new PointerEvent("pointerleave"));
  const r = rect(c), x = r.x + r.w * 0.5, y = r.y + r.h * 0.5;
  f0 = num("frames"); pe("pointerdown", x, y); pe("pointermove", x + 40, y); await drawn(f0);
  f0 = num("frames"); pe("pointerup", x + 40, y); await drawn(f0);
  out.dragged = [Number(b.dataset.yaw), b.dataset.drag];
  await sleep(600); f0 = num("frames"); await sleep(800);
  out.after = { gained: num("frames") - f0, loop: b.dataset.loop, time: b.dataset.time === t0[0] };
  done();"""

    def test_paused_stops_all_motion(self):
        self.seed("paused")
        before = self.data_bytes()
        h, _ = self.play(self.STILL_SCRIPT)
        i = h["idle"]
        self.assertEqual((i["gained"], i["same"], i["loop"], i["state"]), (0, True, "still", "paused"))
        self.assertEqual(i["word"], "Paused")
        self.assertEqual(i["button"], ["Motion: Still (Paused)", True])
        self.assertEqual(h["hover"][1], 1)
        self.assertGreater(h["dragged"][0], 10)                # turned at once, without a coast
        self.assertEqual(h["dragged"][1], "idle")
        self.assertEqual(h["after"], {"gained": 0, "loop": "still", "time": True})
        self.assert_read_only(before)

    def test_reduce_motion_stops_all_motion_and_keeps_the_state(self):
        self.seed("alert")
        h, _ = self.play(self.STILL_SCRIPT, reduced=True)
        i = h["idle"]
        self.assertEqual((i["gained"], i["same"], i["loop"], i["state"], i["motion"]), (0, True, "still", "alert", "still"))
        self.assertEqual(i["word"], "Alert")                     # the same state and information
        self.assertEqual(i["button"], ["Motion: Off (Reduce Motion)", True])
        self.assertEqual(h["hover"][1], 1)
        self.assertEqual(h["after"]["gained"], 0)

    def test_drag_keys_home_selection_and_the_motion_switch(self):
        self.seed("focused", more=True)
        before = self.data_bytes()
        h, _ = self.play(r"""
  if (!(await ready())) return fail("ready");
  // the motion switch holds the core still, and gives motion back
  const sw = document.querySelector(".core-motion");
  sw.click(); await sleep(100);
  let f0 = num("frames"); await sleep(900);
  out.switchedOff = [b.dataset.motion, b.dataset.loop, num("frames") - f0, sw.textContent, sw.getAttribute("aria-pressed")];
  // drag turns the core; arrows turn it 15 degrees; Home brings it back
  const r = rect(c), x = r.x + r.w * 0.5, y = r.y + r.h * 0.55;
  f0 = num("frames"); pe("pointerdown", x, y);
  for (let i = 1; i <= 6; i++) { const g = num("frames"); pe("pointermove", x + i * 12, y + i * 3); await drawn(g); }
  pe("pointerup", x + 72, y + 18);
  out.drag = [Number(b.dataset.turns), Number(b.dataset.pitch), out.captured.length > 0, out.released.length > 0];
  c.focus(); out.canvasFocused = document.activeElement === c;
  f0 = num("frames"); key("Home"); await drawn(f0);
  out.home = [b.dataset.yaw, b.dataset.pitch];
  f0 = num("frames"); key("ArrowRight"); await drawn(f0); out.right = b.dataset.yaw;
  f0 = num("frames"); key("ArrowUp"); await drawn(f0); out.up = b.dataset.pitch;
  f0 = num("frames"); key("Home"); await drawn(f0); out.home2 = [b.dataset.yaw, b.dataset.pitch];
  // an item's label selects it; the item opens in the details overlay; Escape and Return come back
  const focus = document.querySelector("#details .focus");
  const label = b.querySelector(".core-labels .node-label");
  out.labelName = label.getAttribute("aria-label");
  label.focus(); label.click(); await sleep(60);
  out.selected = [b.dataset.selected === label.dataset.node, label.getAttribute("aria-pressed"), focus.dataset.mode,
    focus.textContent.includes("orbit · selected"), document.activeElement.classList.contains("return"), opened("details")];
  document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  await sleep(60);
  out.escaped = [b.dataset.selected, focus.dataset.mode, document.activeElement === label, label.getAttribute("aria-pressed"), opened("details")];
  label.click(); await sleep(60); focus.querySelector(".return").click(); await sleep(60);
  out.returned = [b.dataset.selected, focus.dataset.mode, document.activeElement === label];
  // hovering a card in Today lights its item on the core
  await view("today");
  const card = [...document.querySelectorAll("#view .steps [data-node]")].find((n) => b.dataset.nodes.split(" ").includes(n.dataset.node));
  if (card) { card.dispatchEvent(new MouseEvent("mouseover", { bubbles: true })); out.cardHover = [card.dataset.node, b.dataset.hover];
    card.dispatchEvent(new MouseEvent("mouseout", { bubbles: true })); }
  // (Today and the views are open over the core here: software GL draws it more slowly)
  sw.click(); await sleep(100); f0 = num("frames"); await sleep(1500);
  out.gainedOn = num("frames") - f0;
  out.switchedOn = [b.dataset.motion, b.dataset.loop, num("frames") - f0 > 2, sw.textContent];
  done();""")
        self.assertEqual(h["switchedOff"], ["still", "still", 0, "Motion: Off", "false"])
        turns, pitch, captured, released = h["drag"]
        self.assertAlmostEqual(turns, 72 * 0.0085 * 180 / 3.141592653589793, delta=0.5)
        self.assertAlmostEqual(pitch, 18 * 0.0085 * 180 / 3.141592653589793, delta=0.5)
        self.assertTrue(captured and released)
        self.assertTrue(h["canvasFocused"])
        self.assertEqual(h["home"], ["0.0", "0.0"])
        self.assertEqual(h["right"], "15.0")
        self.assertEqual(h["up"], "-15.0")
        self.assertEqual(h["home2"], ["0.0", "0.0"])
        self.assertIn("orbit", h["labelName"])
        self.assertEqual(h["selected"], [True, "true", "selected", True, True, True])
        self.assertEqual(h["escaped"], ["", "default", True, "false", False])
        self.assertEqual(h["returned"], ["", "default", True])
        if "cardHover" in h:
            self.assertEqual(h["cardHover"][0], h["cardHover"][1])
        self.assertEqual(h["switchedOn"], ["on", "running", True, "Motion: On"], h["gainedOn"])
        self.assert_read_only(before)

    def test_views_and_state_changes_never_duplicate_loops_listeners_or_gpu_objects(self):
        self.seed("review", more=True)
        before = self.data_bytes()
        h, _ = self.play(r"""
  // frames asked for and not yet drawn or cancelled: one loop never has more than one
  const pending = new Set(); let rafMax = 0;
  const raf = window.requestAnimationFrame.bind(window), caf = window.cancelAnimationFrame.bind(window);
  window.requestAnimationFrame = (cb) => { const id = raf((t) => { pending.delete(id); cb(t); });
    pending.add(id); rafMax = Math.max(rafMax, pending.size); return id; };
  window.cancelAnimationFrame = (id) => { pending.delete(id); return caf(id); };
  const added = { document: 0, window: 0 };
  const dae = document.addEventListener.bind(document), wae = window.addEventListener.bind(window);
  document.addEventListener = (...a) => { added.document++; return dae(...a); };
  window.addEventListener = (...a) => { added.window++; return wae(...a); };
  const live = { Buffer: 0, VertexArray: 0, Texture: 0, Framebuffer: 0, Renderbuffer: 0, Program: 0 };
  const proto = WebGL2RenderingContext.prototype;
  for (const k of Object.keys(live)) {
    const mk = proto["create" + k], rm = proto["delete" + k];
    proto["create" + k] = function (...a) { live[k]++; return mk.apply(this, a); };
    proto["delete" + k] = function (o) { if (o) live[k]--; return rm.call(this, o); };
  }
  if (!(await ready())) return fail("ready");
  await sleep(200);
  const first = { added: Object.assign({}, added), gpu: Object.assign({}, live) };
  for (let i = 0; i < 6; i++) {
    await view(i % 2 ? "commitments" : "projects");
    out.behind = out.behind || [b.dataset.active, document.contains(c), b.dataset.state];
    const f = num("frames"); await sleep(300); out.drawnBehind = Math.min(out.drawnBehind || 99, num("frames") - f);
    await view("today");
    const label = b.querySelector(".core-labels .node-label");
    if (label) { label.dispatchEvent(new PointerEvent("pointerenter")); label.dispatchEvent(new PointerEvent("pointerleave")); }
  }
  await sleep(400);
  out.rafMax = rafMax;
  out.added = [added.document - first.added.document, added.window - first.added.window];
  out.gpu = Object.keys(live).map((k) => [k, live[k] - first.gpu[k]]);
  out.canvases = document.querySelectorAll("canvas").length;
  out.cores = document.querySelectorAll("figure.core").length;
  out.labels = b.querySelectorAll(".core-labels .node-label").length;
  out.nodes = b.dataset.nodes.split(" ").filter(Boolean).length;
  out.active = b.dataset.active; out.loop = b.dataset.loop; out.state = b.dataset.state;
  done();""")
        self.assertEqual(h["rafMax"], 1)                                 # one loop, one pending frame
        self.assertEqual(h["added"], [0, 0])                             # no listener added twice
        self.assertEqual(h["gpu"], [[k, 0] for k in ("Buffer", "VertexArray", "Texture", "Framebuffer",
                                                      "Renderbuffer", "Program")])
        # behind every view the core is the same one, still drawing, in the server's state
        self.assertEqual(h["behind"], ["true", True, "review"])
        self.assertGreater(h["drawnBehind"], 0)
        self.assertEqual((h["canvases"], h["cores"]), (1, 1))
        self.assertEqual(h["labels"], h["nodes"])
        self.assertEqual((h["active"], h["loop"], h["state"]), ("true", "running", "review"))
        self.assert_read_only(before)

    def test_without_webgl2_the_same_state_and_items_are_shown(self):
        self.seed("alert")
        before = self.data_bytes()
        stub = ("const realGet = HTMLCanvasElement.prototype.getContext;"
                "HTMLCanvasElement.prototype.getContext = function (kind, o) {"
                " return kind === 'webgl2' ? null : realGet.call(this, kind, o); };"
                "let rafCalls = 0; const realRaf = window.requestAnimationFrame.bind(window);"
                "window.requestAnimationFrame = (cb) => { rafCalls++; return realRaf(cb); };"
                "window.__raf = () => rafCalls;")
        h, _ = self.play(r"""
  if (!(await ready())) return fail("ready");
  await sleep(300);
  const items = [...b.querySelectorAll(".core-fallback .node-label")];
  out.fallback = [b.dataset.gl, b.dataset.loop, b.dataset.state, !b.querySelector(".core-fallback").classList.contains("hidden"),
    c.classList.contains("hidden")];
  out.items = items.map((x) => [x.dataset.node, x.classList.contains("is-alert")]);
  out.word = b.querySelector(".core-word").textContent;
  out.button = [document.querySelector(".core-motion").textContent, document.querySelector(".core-motion").disabled];
  items[0].click();
  out.selected = [b.dataset.selected, document.querySelector("#details .focus").dataset.mode, opened("details")];
  out.raf = window.__raf();
  done();""", before=stub)
        self.assertEqual(h["fallback"], ["unavailable", "still", "alert", True, True])
        self.assertTrue(h["items"])
        self.assertEqual(h["word"], "Alert")
        self.assertEqual(h["button"], ["Motion: Off (no WebGL2)", True])
        self.assertEqual(h["selected"], [h["items"][0][0], "selected", True])
        self.assertEqual(h["raf"], 0)                                    # no loop without a renderer
        self.assert_read_only(before)

    LAYOUT_SCRIPT = r"""
  if (!(await ready())) return fail("ready");
  await sleep(400);
  const s = rect(b);
  out.stage = [Math.round(s.y), Math.round(s.h), Math.round(s.w)];
  out.inside = [...b.querySelectorAll(".core-labels .node-label")].map((l) => { const r = rect(l);
    return r.x >= s.x - 1 && r.x + r.w <= s.x + s.w + 1 && r.y >= s.y - 1 && r.y + r.h <= s.y + s.h + 1; });
  out.overlap = (() => { const ls = [...b.querySelectorAll(".core-labels .node-label")].map(rect);
    for (let i = 0; i < ls.length; i++) for (let j = 0; j < i; j++) { const a = ls[i], d = ls[j];
      if (a.x < d.x + d.w && d.x < a.x + a.w && a.y < d.y + d.h && d.y < a.y + a.h) return true; } return false; })();
  out.fills = (() => { const r = rect(c); return r.w >= innerWidth - 1 && r.h >= innerHeight - 1; })();
  out.bar = (() => { const r = rect(document.getElementById("topbar")); return r.w <= innerWidth + 1 &&
    [...document.querySelectorAll(".topbar-tools button")].every((x) => { const q = rect(x); return q.x >= 0 && q.x + q.w <= innerWidth + 1; }); })();
  // each overlay, opened: on screen, inside the window, scrolling within itself, and the core still shows
  out.visible = [];
  out.overlays = {};
  for (const [id, ids] of [["panel", ["st-mode", "st-privacy"]], ["ask", ["st-voice", "ask-input"]], ["rail", ["count-review"]]]) {
    document.querySelector(`.opener[data-overlay="${id}"]`).click(); await sleep(60); await settled(id);
    const o = rect(document.getElementById(id)); out.rects = out.rects || {}; out.rects[id] = [o, innerWidth, innerHeight];
    out.overlays[id] = { inside: o.x >= -1 && o.y >= -1 && o.x + o.w <= innerWidth + 1 && o.y + o.h <= innerHeight + 1,
      leaves: (o.w * o.h) / (innerWidth * innerHeight) < 0.75, width: Math.round(o.w) };
    for (const x of ids) out.visible.push(visible(document.getElementById(x)) || x === "count-review");
    document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    await sleep(420);
  }
  await view("review"); await settled("sheet");
  const sh = rect(document.getElementById("sheet"));
  out.overlays.sheet = { inside: sh.x >= -1 && sh.y >= -1 && sh.x + sh.w <= innerWidth + 1 && sh.y + sh.h <= innerHeight + 1,
    leaves: (sh.w * sh.h) / (innerWidth * innerHeight) < 0.75, width: Math.round(sh.w) };
  out.sections = [...document.querySelectorAll("section[aria-label]")].map((x) => x.getAttribute("aria-label"));
  out.scrollX = document.documentElement.scrollWidth <= innerWidth + 1 && document.documentElement.scrollHeight <= innerHeight + 1;
  out.caption = rect(b.querySelector(".core-caption")).y + rect(b.querySelector(".core-caption")).h <= s.y + s.h + 1;
  done();"""

    def test_every_width_keeps_the_full_screen_core_and_every_overlay_reachable(self):
        self.seed("review", more=True)
        for size in ("1440,900", "1280,800", "1000,900", "600,1000"):
            with self.subTest(size=size):
                width = int(size.split(",")[0])
                h, _ = self.play(self.LAYOUT_SCRIPT, size=size)
                top, height, _ = h["stage"]
                self.assertLessEqual(top, 1)                          # the core is the first screen
                self.assertTrue(h["fills"])
                self.assertTrue(h["bar"])                             # every top-bar control on screen
                self.assertTrue(all(h["inside"]), h["inside"])        # no label cut off at the edge
                self.assertFalse(h["overlap"])
                self.assertEqual(h["visible"], [True] * 5)            # privacy, Secretary Mode, Ask
                for name, o in h["overlays"].items():
                    self.assertTrue(o["inside"], (name, o, h.get("rects")))   # nothing essential clipped
                    self.assertTrue(o["leaves"], (name, o))           # the core still shows
                    if width <= 720:                                   # bottom sheets, full width
                        self.assertGreaterEqual(o["width"], width - 20, (name, o))
                for section in ("View", "Privacy", "Secretary Mode", "Type to Kaguya", "Kaguya's answer"):
                    self.assertIn(section, h["sections"])
                self.assertTrue(h["scrollX"])                          # no sideways scrolling
                self.assertTrue(h["caption"])

    def test_the_voice_hook_takes_only_valid_events_and_none_is_made_up(self):
        self.seed("review")
        before = self.data_bytes()
        real = [e for e in python_events() if e["state"] in ("listening", "confirming") or e["state"] == "idle"]
        listening = next(e for e in real if e["state"] == "listening" and e["phase"] == "start")
        corr = listening["correlation"]
        confirm_start = voice.VoiceEvent("confirming", "start", corr, None, "proposal", "confirming").to_dict()
        confirm_end = voice.VoiceEvent("confirming", "end", corr, None, "action_done", "confirming").to_dict()
        script = r"""
  if (!(await ready())) return fail("ready");
  await sleep(1500);   // nothing sends the core a voice event on its own
  out.quiet = [b.dataset.voice, b.dataset.accepted, b.dataset.rejected, b.dataset.state,
    b.querySelector(".core-line").textContent, document.getElementById("st-voice").textContent];
  const good = { event: "voice.speaking", state: "speaking", phase: "start", correlation: "0123456789ab", speaking: true };
  const bad = [Object.assign({}, good, { transcript: "SECRET-TRANSCRIPT" }), Object.assign({}, good, { path: "/Users/x/SECRET-PATH" }),
    Object.assign({}, good, { reason: "SECRET-REASON" }), Object.assign({}, good, { timing: [{ t: 0.1, kind: "word", word: "SECRET-WORD" }] }),
    "SECRET-STRING", null, [good]];
  for (const e of bad) send(e);
  out.rejected = [b.dataset.rejected, b.dataset.accepted, b.dataset.voice, b.dataset.state];
  out.leaked = (document.documentElement.outerHTML.match(/SECRET[-A-Z]*/g) || []);
  send(__LISTEN__); await sleep(100);
  out.listening = [b.dataset.state, b.dataset.presence, b.querySelector(".core-word").textContent,
    b.querySelector(".core-line").textContent, c.getAttribute("aria-label")];
  send(__CONFIRM_START__); await sleep(100);
  out.confirming = [b.dataset.state, b.querySelector(".core-line").textContent];
  send(__CONFIRM_END__); await sleep(100);
  out.ended = [b.dataset.state, b.dataset.voice, b.dataset.outcome, b.querySelector(".core-line").textContent];
  out.accepted = b.dataset.accepted;
  // the server's next Today keeps its own state under the voice outcome
  await view("projects"); await view("today");
  out.afterView = [b.dataset.state, b.dataset.presence];
  done();"""
        script = (script.replace("__LISTEN__", json.dumps(listening))
                  .replace("__CONFIRM_START__", json.dumps(confirm_start))
                  .replace("__CONFIRM_END__", json.dumps(confirm_end)))
        h, _ = self.play(script, size="1100,800")
        self.assertEqual(h["quiet"][:4], ["idle", "0", "0", "review"])
        self.assertEqual(h["quiet"][4], "1 suggestion awaits your decision.")
        self.assertEqual(h["quiet"][5], "Off")
        self.assertEqual(h["rejected"], ["7", "0", "idle", "review"])
        self.assertEqual(h["leaked"], [])
        self.assertEqual(h["listening"][:4], ["listening", "review", "Listening", "Taking in a request you started."])
        self.assertEqual(h["listening"][4], "Kaguya's core: Listening. Taking in a request you started.")
        self.assertEqual(h["confirming"], ["confirming", "Waiting for your approval. Nothing has been done yet."])
        self.assertEqual(h["ended"], ["review", "idle", "action_done", "Approved and done."])
        self.assertEqual(h["accepted"], "3")
        self.assertEqual(h["afterView"], ["review", "review"])
        self.assert_read_only(before)

    def test_a_60_second_session_stays_stable(self):
        self.seed("alert")
        before = self.data_bytes()
        corr = "00000000c0de"
        events = [voice.VoiceEvent(s, "start", corr, 3.0 if s == "speaking" else None, "started", "alert",
                                   speaking=s == "speaking").to_dict()
                  for s in ("listening", "thinking", "speaking", "confirming", "error", "idle")]
        h, _ = self.play(r"""
  // frames asked for and not yet drawn or cancelled: one loop never has more than one
  const pending = new Set(); let rafMax = 0;
  const raf = window.requestAnimationFrame.bind(window), caf = window.cancelAnimationFrame.bind(window);
  window.requestAnimationFrame = (cb) => { const id = raf((t) => { pending.delete(id); cb(t); });
    pending.add(id); rafMax = Math.max(rafMax, pending.size); return id; };
  window.cancelAnimationFrame = (id) => { pending.delete(id); return caf(id); };
  const live = { Buffer: 0, VertexArray: 0, Texture: 0, Framebuffer: 0, Renderbuffer: 0 };
  const proto = WebGL2RenderingContext.prototype;
  for (const k of Object.keys(live)) {
    const mk = proto["create" + k], rm = proto["delete" + k];
    proto["create" + k] = function (...a) { live[k]++; return mk.apply(this, a); };
    proto["delete" + k] = function (o) { if (o) live[k]--; return rm.call(this, o); };
  }
  if (!(await ready())) return fail("ready");
  await sleep(300);
  const events = __EVENTS__;
  const gpu0 = Object.assign({}, live), heap0 = performance.memory ? performance.memory.usedJSHeapSize : 0;
  const t0 = Date.now(), f0 = num("frames");
  out.lums = []; out.finite = []; out.states = new Set(); let step = 0, last = Date.now(), gap = 0;
  while (Date.now() - t0 < 60000) {
    const now = Date.now(); gap = Math.max(gap, now - last); last = now;
    const k = Math.floor((now - t0) / 4000);
    if (k !== step) {
      step = k;
      if (k % 4 === 3) await view("today");                       // the server's Today again
      else send(events[k % events.length]);                       // a session's presentation event
    }
    out.lums.push(Math.round(lum())); out.finite.push(b.dataset.finite); out.states.add(b.dataset.state);
    await sleep(250);
  }
  out.frames = num("frames") - f0; out.seconds = (Date.now() - t0) / 1000; out.rafMax = rafMax;
  out.gpu = Object.keys(live).map((k) => [k, live[k] - gpu0[k]]);
  out.heapMB = performance.memory ? (performance.memory.usedJSHeapSize - heap0) / 1048576 : 0;
  out.states = [...out.states].sort(); out.steps = step;
  out.yaw = b.dataset.turns; out.loop = b.dataset.loop; out.spin = Number(b.dataset.spin);
  done();""".replace("__EVENTS__", json.dumps(events)), size="900,700")
        self.assertGreaterEqual(h["seconds"], 60)
        self.assertGreaterEqual(h["steps"], 14)
        self.assertGreater(h["frames"], 60 * 5)                            # it kept drawing all along
        self.assertEqual(h["rafMax"], 1)
        self.assertNotIn("false", h["finite"])                            # no NaN or Infinity, ever
        self.assertEqual(h["gpu"], [[k, 0] for k in ("Buffer", "VertexArray", "Texture", "Framebuffer", "Renderbuffer")])
        self.assertLess(h["heapMB"], 30)
        self.assertGreater(min(h["lums"]), 10)                             # never blank
        self.assertLess(max(h["lums"]), 250)                               # never blown out
        self.assertTrue({"alert", "listening", "thinking", "speaking", "confirming", "error"} <= set(h["states"]), h["states"])
        self.assertLess(abs(h["spin"]), 360 * 20 + 1)                      # the ambient turn wraps
        self.assertEqual(h["loop"], "running")
        self.assert_read_only(before)


if __name__ == "__main__":
    unittest.main()
