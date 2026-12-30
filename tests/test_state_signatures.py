"""Each voice state has a signature of its own: colour, ring size, sway, seal pulse, turn and lift.

- **Code**: every amount is bounded, eased by the one table of looks, drawn by the one loop, with
  no timer, listener or per-frame object of its own.
- **Browser** (KAGUYA_BROWSER_TESTS=1): the states differ pair by pair as drawn, return smoothly
  to rest, and stand still for Paused and Reduce Motion; the text label comes from the same report.
"""

import re
import unittest

from . import test_live_core as live
from .test_desktop_interface import CSS, HTML, JS, BrowserCase
from .test_live_core import CORE_CODE, JS_CODE
from .test_render_study import BROWSER


def number(name):
    return float(re.search(rf"\b{name} = (-?[\d.]+)", CORE_CODE).group(1))


def colour(state):
    return [float(x) for x in re.search(rf"\b{state}: \{{ core: \[([^\]]+)\]", CORE_CODE).group(1).split(",")]


def apart(a, b):
    return sum(abs(x - y) for x, y in zip(a, b))


class SignatureCodeTest(unittest.TestCase):
    def test_the_amounts_are_visible_and_bounded(self):
        for name, low, high in (("OPEN", 0.06, 0.1), ("GATHER", 0.12, 0.2), ("TIGHTEN", 0.08, 0.15),
                                ("SEAL_VOICE", 0.06, 0.12), ("SETTLE", 0.3, 0.45), ("SWAY", 0.4, 0.7),
                                ("SWAY_RATE", 0.5, 1.2), ("SPEAK_TURN", 0.15, 0.35), ("THINK_TURN", 0.2, 0.45),
                                ("SWEEP", 0.4, 0.9), ("SWEEP_RATE", 2, 6), ("SWEEP_WIDTH", 2, 5),
                                ("STEP_SECONDS", 1, 3), ("EXECUTE_CYCLE", 4, 10), ("EXECUTE_GOLD", 0.5, 0.9)):
            self.assertTrue(low <= number(name) <= high, (name, number(name)))
        for line in ("signature.reach = bounded(", "signature.seal = bounded(", "signature.sway = bounded(",
                     "signature.step = stepAt(stepAcc)", "signature.sweep = bounded("):
            self.assertEqual(CORE_CODE.count(line), 1, line)
        step = CORE_CODE[CORE_CODE.index("function stepAt("):][:300]    # shared with the two bands
        self.assertIn("return bounded(", step[:step.index("\n    }\n")])
        # no flash: a ring takes well over a third of a second to brighten or to fade
        self.assertGreater(number("SWEEP_WIDTH") / number("SWEEP_RATE"), 0.5)
        self.assertGreater(1 - 0.55 - number("SETTLE"), 0)       # aligned, never turned inside out

    def test_the_colours_differ_and_are_not_only_brightness(self):
        states = ("calm", "listening", "thinking", "speaking", "confirming", "executing", "error")
        c = {s: colour(s) for s in states}
        for a, b in zip(states, states[1:]):
            self.assertGreater(apart(c[a], c[b]), 0.25, (a, b))
        self.assertGreater(c["listening"][1], c["listening"][0] + 0.3)     # cyan
        self.assertGreater(c["thinking"][2], c["thinking"][1] + 0.3)       # violet-blue
        self.assertGreater(c["confirming"][0], c["confirming"][2] + 0.2)   # gold

    def test_no_loop_timer_listener_or_new_pose_each_frame(self):
        self.assertEqual(CORE_CODE.count("requestAnimationFrame("), 2)
        for banned in ("setInterval(", "setTimeout("):
            self.assertNotIn(banned, CORE_CODE)
        self.assertEqual(CORE_CODE.count('addEventListener("kaguya:voice"'), 1)
        for name in ("function pose(", "function blend("):
            body = CORE_CODE[CORE_CODE.index(name):][:420].split("\n    }\n")[0]
            self.assertNotRegex(body, r"new |\[\]|=> \[")
        self.assertEqual(CORE_CODE.count("swayAcc = ("), 1)               # moves only in the loop
        self.assertRegex(CORE_CODE, r"swayAcc = \(swayAcc \+ dt \* SWAY_RATE \* look\.converge\) % \(Math\.PI \* 2\)")

    def test_the_label_and_the_look_have_one_source(self):
        self.assertEqual(JS_CODE.count("showActivity(i);"), 1)
        changed = JS_CODE[JS_CODE.index("function coreChanged(i)"):]
        self.assertIn("showActivity(i);", changed[:changed.index("\n}\n")])
        self.assertIn('<span class="sr-only">Activity: </span><span id="activity-word">Idle</span>', HTML)
        self.assertIn('announce("Kaguya is idle.")', JS)
        self.assertNotRegex(CSS, r"\.activity[^{]*\{[^}]*(?:display: none|visibility: hidden)")


COMMON = r"""
  if (!(await ready())) return fail("ready");
  const ev = (state, phase, extra) => Object.assign({ event: "voice." + state, state, phase, correlation: "", speaking: false }, extra || {});
  const pill = () => ({ key: document.getElementById("activity").dataset.activity, text: document.getElementById("activity").textContent });
  const rgb = (k) => (b.dataset[k] || "").split(" ").map(Number);
  const look = () => ({ state: b.dataset.state, reach: num("reach"), seal: num("seal"), sway: num("sway"), turn: num("turn"),
    tint: rgb("tint"), runes: rgb("runes"), loop: b.dataset.loop, disp: num("disp"), envelope: num("envelope"), pill: pill(),
    caption: document.querySelector(".core").innerText, name: c.getAttribute("aria-label") });
  const marks = []; for (let i = 0; i < 60; i++) marks.push({ t: 0.2 + i * 0.3, kind: i % 4 ? "word" : "sentence" });
  const speech = { speaking: true, duration: 30, timing: marks };
  const start = (s) => send(ev(s, "start", s === "speaking" ? speech : {}));
"""


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class SignatureBrowserTest(BrowserCase):
    play = live.LiveCoreBrowserTest.play
    assert_read_only = live.LiveCoreBrowserTest.assert_read_only

    def test_each_state_is_drawn_apart_and_returns_smoothly(self):
        self.make_state("focused")
        before = self.data_bytes()
        h, _ = self.play(COMMON + r"""
  out.rest = look(); out.states = {}; out.said = [];
  const said = document.getElementById("announce");
  for (const s of ["listening", "thinking", "speaking", "confirming", "error"]) {
    start(s); const t0 = num("time"), seen = [];
    await until(() => num("time") - t0 > 2.2, 900);
    const t1 = num("time");
    await until(() => { seen.push(look()); return num("time") - t1 > (s === "thinking" ? 4 : 2); }, 900);
    out.states[s] = { last: look(), seals: seen.map((x) => x.seal), sways: seen.map((x) => x.sway),
      turns: seen.map((x) => x.turn), reaches: seen.map((x) => x.reach), runes: seen.map((x) => x.runes) };
  }
  send(ev("idle", "start", {})); const back = [], t2 = num("time"); out.idleSaid = said.textContent;
  await until(() => { back.push(look()); return num("time") - t2 > 4; }, 900);
  out.back = back.map((x) => [x.reach, x.seal, x.sway, ...x.runes]); out.end = look();
  done();""", size="1280,800")
        s, rest = h["states"], h["rest"]
        last = {k: v["last"] for k, v in s.items()}
        words = {"listening": "Listening", "thinking": "Thinking", "speaking": "Speaking",
                 "confirming": "Confirming", "error": "Error"}
        for k, v in last.items():      # colour is never the only sign: label, caption and name agree
            self.assertEqual((v["state"], v["pill"]["key"], v["pill"]["text"]), (k, k, f"Activity: {words[k]}"))
            self.assertIn(words[k], v["name"])
            self.assertIn(words[k].upper(), v["caption"].upper())
        self.assertEqual(rest["pill"]["text"], "Activity: Idle")
        self.assertEqual((rest["reach"], rest["seal"], rest["sway"]), (1, 1, 0))
        # idle and listening: the rings open and the runes turn cyan
        reaches = s["listening"]["reaches"]
        self.assertGreater(max(reaches), 1.05)
        self.assertGreater(min(reaches), 1.02)
        self.assertGreater(apart(rest["runes"], last["listening"]["runes"]), 0.3)
        # listening and thinking: drawn in, swaying, turning back, the seals tightening
        self.assertLess(last["thinking"]["reach"], 0.85)
        self.assertGreater(max(s["thinking"]["sways"]) - min(s["thinking"]["sways"]), 0.3)
        self.assertLess(min(s["thinking"]["seals"]), 0.96)
        self.assertGreater(last["thinking"]["disp"], 1.5 * last["listening"]["disp"])   # matter moves
        self.assertLessEqual(last["thinking"]["disp"], 0.05)
        steps = [b - a for a, b in zip(s["thinking"]["turns"], s["thinking"]["turns"][1:])]
        self.assertLessEqual(max(x for x in steps if abs(x) < 3), 0)
        # thinking and speaking: open again, the seals and runes follow the voice, turning on
        self.assertAlmostEqual(last["speaking"]["reach"], 1, delta=0.01)
        self.assertGreater(max(s["speaking"]["seals"]) - min(s["speaking"]["seals"]), 0.02)
        steps = [b - a for a, b in zip(s["speaking"]["turns"], s["speaking"]["turns"][1:])]
        self.assertGreaterEqual(min(x for x in steps if abs(x) < 3), 0)
        self.assertGreater(apart(last["thinking"]["runes"], last["speaking"]["runes"]), 0.3)
        # speaking and confirming: the seals hold still, in gold
        self.assertLess(max(s["confirming"]["seals"]) - min(s["confirming"]["seals"]), 0.005)
        gold = last["confirming"]["runes"]
        self.assertGreater(gold[0], gold[2] + 0.2)
        # confirming and error: the gold and the light go
        self.assertGreater(apart(gold, last["error"]["runes"]), 0.5)
        # smooth, bounded, finite, and back where it began
        for a, b in zip(h["back"], h["back"][1:]):
            self.assertLess(max(abs(x - y) for x, y in zip(a, b)), 0.35)
        for key, low, high in (("reach", 0.83, 1.09), ("seal", 0.88, 1.09), ("sway", -0.55, 0.55)):
            for k, v in s.items():
                for x in v[{"reach": "reaches", "seal": "seals", "sway": "sways"}[key]]:
                    self.assertTrue(low - 0.001 <= x <= high + 0.001, (k, key, x))
        self.assertAlmostEqual(h["end"]["reach"], 1, delta=0.01)
        self.assertLess(apart(h["end"]["runes"], rest["runes"]), 0.05)
        self.assertEqual(h["end"]["pill"]["text"], "Activity: Idle")
        self.assertEqual(h["idleSaid"], "Kaguya is idle.")
        self.assert_read_only(before)

    STILL = COMMON + r"""
  out.steps = [];
  for (const s of ["listening", "thinking", "speaking", "confirming", "error", "idle"]) {
    const f = num("frames"); start(s); await drawn(f); await sleep(250);
    const a = look(), n = num("frames"), t = b.dataset.time; await sleep(400); const z = look();
    out.steps.push({ s, a, same: JSON.stringify(a) === JSON.stringify(z), more: num("frames") - n, moved: b.dataset.time !== t });
  }
  done();"""

    def test_reduce_motion_shows_each_signature_without_moving(self):
        self.make_state("focused")
        h, _ = self.play(self.STILL, size="1280,800", reduced=True)
        for x in h["steps"]:
            self.assertEqual((x["same"], x["more"], x["moved"], x["a"]["loop"]), (True, 0, False, "still"), x)
            self.assertEqual(x["a"]["pill"]["key"], x["s"])
        by = {x["s"]: x["a"] for x in h["steps"]}
        self.assertGreater(by["listening"]["reach"], by["thinking"]["reach"] + 0.15)
        self.assertGreater(apart(by["confirming"]["runes"], by["error"]["runes"]), 0.5)

    def test_paused_is_still_and_named_in_words(self):
        self.make_state("paused")
        for size in ("1440,900", "600,900"):
            h, _ = self.play(self.STILL, size=size)
            for x in h["steps"]:
                self.assertEqual((x["same"], x["more"], x["moved"], x["a"]["loop"]), (True, 0, False, "still"), x)
                self.assertEqual((x["a"]["pill"]["text"], x["a"]["reach"], x["a"]["sway"]), ("Activity: Paused", 1, 0))

    def test_the_label_fits_beside_the_controls_at_every_size(self):
        self.make_state("focused")
        for size in ("1440,900", "1280,800", "600,900"):
            h, _ = self.play(COMMON + r"""
  out.r = [];
  for (const s of ["listening", "confirming", "idle"]) {
    start(s); await until(() => pill().key === s); await sleep(120);
    const p = rect(document.getElementById("activity"));
    const others = [...document.querySelectorAll("header button, #presence-state")].filter((e) => visible(e)).map(rect);
    out.r.push({ s, w: p.w, inside: p.x >= 0 && p.x + p.w <= innerWidth,
      clash: others.filter((o) => p.x < o.x + o.w - 1 && o.x < p.x + p.w - 1 && p.y < o.y + o.h - 1 && o.y < p.y + p.h - 1).length,
      wide: document.documentElement.scrollWidth - innerWidth }); }
  done();""", size=size)
            for r in h["r"]:
                self.assertGreater(r["w"], 20, (size, r))
                self.assertEqual((r["inside"], r["clash"]), (True, 0), (size, r))
                self.assertLessEqual(r["wide"], 0, (size, r))


if __name__ == "__main__":
    unittest.main()
