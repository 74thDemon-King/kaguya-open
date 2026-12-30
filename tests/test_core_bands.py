"""The core's two large structural bands: each moves on its own, and each state moves them its way.

- **Code**: every angle, speed, size and light is bounded in every mixture of states; the bands
  are nested, so no angle makes them cut through each other; one loop, no timer, no new listener,
  nothing allocated for them each frame.
- **Browser** (KAGUYA_BROWSER_TESTS=1): the motion of each state as drawn, the smooth return to
  rest, and complete stillness for Paused and Reduce Motion.
"""

import json
import math
import re
import unittest

from . import test_live_core as live
from .test_desktop_interface import BrowserCase
from .test_live_core import CORE_CODE
from .test_render_study import BROWSER
from .test_state_signatures import COMMON, apart, number

STATES = ("receive", "converge", "speak", "confirm", "execute", "fault")


def rows():
    text = CORE_CODE[CORE_CODE.index("const BAND_ROWS = {") + len("const BAND_ROWS = "):]
    text = re.sub(r"(\w+):", r'"\1":', text[:text.index("\n  };") + 4])
    return json.loads(re.sub(r",(\s*})", r"\1", text))


def body(name):
    text = CORE_CODE[CORE_CODE.index(f"function {name}("):]
    return text[:text.index("\n    }\n")]


class BandCodeTest(unittest.TestCase):
    def test_every_speed_angle_size_and_light_is_bounded(self):
        r = rows()
        self.assertEqual(set(r), {"rest", *STATES})
        limits = {"turn": (-0.5, 0.5), "roll": (-0.75, 0.75), "tilt": (0, 1.3), "open": (0.92, 1.09),
                  "run": (-0.3, 0.3), "glow": (0, 1), "edge": (0, 0.42)}
        for state, row in r.items():
            self.assertEqual(set(row), set(limits), state)
            for key, pair in row.items():
                self.assertEqual(len(pair), 2)
                for v in pair:
                    self.assertTrue(limits[key][0] <= v <= limits[key][1], (state, key, v))
        for line in ("w.tilt = bounded(", "w.open = bounded(", "w.glow = bounded(", "w.edge = bounded("):
            self.assertEqual(CORE_CODE.count(line), 1, line)
        self.assertLessEqual(number("NOD"), 0.15)

    def test_the_two_bands_are_nested_in_every_state(self):
        spec = {n: [float(x) for x in re.search(rf'name: "{n}", swing: \d, r0: ([\d.]+), r1: ([\d.]+)', CORE_CODE).groups()]
                for n in ("gimbal", "keel")}
        reach = spec["keel"][1] + 0.04                     # the inner band's studs stand out this far
        for state, row in rows().items():                  # linear in the mixture, so true of every mixture
            self.assertGreater(spec["gimbal"][0] * row["open"][0], reach * row["open"][1], state)

    def test_each_state_has_its_own_motion(self):
        r = rows()
        rest = r["rest"]
        self.assertNotEqual(rest["turn"][0], rest["turn"][1])
        self.assertTrue(all(0 < v < 0.2 for v in rest["turn"]))
        self.assertTrue(all(a < b for a, b in zip(r["receive"]["turn"], rest["turn"])))       # slower
        self.assertTrue(all(v > 1 for v in r["receive"]["open"]))                              # outward
        self.assertLess(r["converge"]["turn"][0] * r["converge"]["turn"][1], 0)                # opposite ways
        self.assertTrue(all(a < b - 0.4 for a, b in zip(r["converge"]["tilt"], rest["tilt"])))  # inward
        self.assertGreater(r["speak"]["turn"][0], 3 * r["speak"]["turn"][1])                   # one is faster
        self.assertEqual(r["confirm"]["tilt"][0], r["confirm"]["tilt"][1])                     # aligned
        self.assertEqual(r["confirm"]["run"], [0, 0])
        self.assertEqual(r["execute"]["turn"], [0, 0])                                         # steps only
        self.assertEqual(r["fault"]["glow"], [1, 0])                                           # one band marked
        self.assertTrue(0 < number("FOLLOW") < 1)

    def test_one_loop_and_nothing_new_each_frame(self):
        self.assertEqual(CORE_CODE.count("requestAnimationFrame("), 2)
        for call in ("swingBands(dt);", "poseBands(base);", "easeBands(target, k);"):
            self.assertEqual(CORE_CODE.count(call), 1, call)
        for name in ("mixed", "easeBands", "swingBands", "poseBands", "column", "stepAt", "bandLight"):
            text = body(name)
            self.assertNotRegex(text, r"\bnew |= \[|= \{|=> |\.map\(|\.slice\(|addEventListener|setTimeout|setInterval|fetch\(|Storage|Math\.random|Date\b", name)
        tick = body("tick")
        moving = tick[tick.index("if (moving()) {"):]
        self.assertIn("swingBands(dt);", moving[:moving.index("\n      }\n")])                  # only while motion is allowed
        self.assertIn('if (visual() === "paused") return;', body("easeBands"))                 # Paused keeps the pose


BANDS = COMMON + r"""
  const band = (k) => { const v = b.dataset[k].split(" ").map(Number);
    return { turn: v[0], tilt: v[1], roll: v[2], open: v[3], run: v[4], glow: v[5], edge: v.slice(6, 9), light: v.slice(9, 12) }; };
  const both = () => ({ t: num("time"), frames: num("frames"), env: num("envelope"), finite: b.dataset.finite, o: band("gimbal"), i: band("keel") });
  const begin = (s) => s === "executing" ? live.core.setExecuting(true) : start(s);
  const quiet = async () => { let f = -1; for (let i = 0; i < 40 && f !== num("frames"); i++) { f = num("frames"); await sleep(400); } };
  const settle = async (span) => { const t = num("time"); await until(() => num("time") - t > span, 1500); };
  const watch = async (span) => { const t = num("time"), seen = []; let f = -1;
    await until(() => { if (num("frames") !== f) { f = num("frames"); seen.push(both()); } return num("time") - t > span; }, 1500); return seen; };
"""


def rate(seen, band, key="turn", full=2 * math.pi):
    """The mean speed, a second of scene time, of an angle that wraps."""
    total = 0
    for a, b in zip(seen, seen[1:]):
        total += (b[band][key] - a[band][key] + full / 2) % full - full / 2
    return total / (seen[-1]["t"] - seen[0]["t"])


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class BandBrowserTest(BrowserCase):
    play = live.LiveCoreBrowserTest.play
    assert_read_only = live.LiveCoreBrowserTest.assert_read_only

    def assert_bounded(self, seen):
        for x in seen:
            self.assertEqual(x["finite"], "true")
            for w in (x["o"], x["i"]):
                self.assertTrue(0 <= w["tilt"] <= 1.4 and 0.9 <= w["open"] <= 1.12, w)
                self.assertTrue(0 <= w["glow"] <= 1.1 and 0 <= w["run"] <= 1, w)
                self.assertTrue(all(0 <= v <= 0.46 for v in w["edge"]), w)
                self.assertTrue(all(0 <= v <= 1.01 for v in w["light"]), w)
            self.assertGreater(1.115 * x["o"]["open"], 1.07 * x["i"]["open"])       # never touching

    def test_each_state_moves_the_bands_its_own_way(self):
        self.make_state("focused")
        before = self.data_bytes()
        h, _ = self.play(BANDS + r"""
  out.s = {}; await settle(1); out.s.idle = await watch(4);
  for (const s of ["listening", "thinking", "speaking", "confirming"]) { begin(s); await settle(2.5); out.s[s] = await watch(3); }
  begin("error"); await settle(2.5); out.s.error = await watch(2);
  send(ev("idle", "start", {})); out.back = await watch(4); out.s.after = await watch(2);
  done();""", size="1280,800")
        s = h["s"]
        for seen in s.values():
            self.assertGreater(len(seen), 4)
            self.assert_bounded(seen)
        mean = lambda st, band, key: sum(x[band][key] for x in s[st]) / len(s[st])
        # Calm: both turn slowly, at different speeds, and the lean drifts
        a, b = rate(s["idle"], "o"), rate(s["idle"], "i")
        self.assertTrue(0.05 < b < a < 0.2, (a, b))
        self.assertGreater(abs(s["idle"][0]["o"]["tilt"] - s["idle"][-1]["o"]["tilt"]), 0.005)
        self.assertGreater(mean("idle", "o", "tilt"), 0.7)
        # Listening: outward, slower, a cyan highlight travelling
        self.assertGreater(mean("listening", "o", "open"), 1.07)
        self.assertGreater(mean("listening", "i", "open"), 1.04)
        self.assertLess(rate(s["listening"], "o"), 0.6 * a)
        self.assertGreater(abs(rate(s["listening"], "o", "run", 1)), 0.08)
        cyan = s["listening"][-1]["o"]["light"]
        self.assertGreater(min(cyan[1], cyan[2]), cyan[0] + 0.2)
        # Thinking: drawn in, leaning toward the seal, turning opposite ways, violet-blue
        self.assertLess(mean("thinking", "o", "tilt"), mean("idle", "o", "tilt") - 0.2)
        self.assertLess(mean("thinking", "i", "tilt"), mean("idle", "i", "tilt") - 0.2)
        self.assertLess(mean("thinking", "o", "open"), 0.95)
        self.assertGreater(rate(s["thinking"], "o"), 0.3)
        self.assertLess(rate(s["thinking"], "i"), -0.25)
        violet = s["thinking"][-1]["o"]["edge"]
        self.assertGreater(violet[2], 1.5 * max(violet[0], violet[1]))
        # Speaking: one band much faster, a warm travelling light that follows the voice, no flash
        self.assertGreater(rate(s["speaking"], "o"), 3 * rate(s["speaking"], "i"))
        self.assertGreater(rate(s["speaking"], "o"), 2.5 * a)
        self.assertGreater(rate(s["speaking"], "o", "run", 1), 0.2)
        glow = [x["o"]["glow"] for x in s["speaking"]]
        env = [x["env"] for x in s["speaking"]]
        self.assertGreater(max(glow) - min(glow), 0.02)
        self.assertGreater(glow[env.index(max(env))], glow[env.index(min(env))])
        self.assertGreater(apart(s["speaking"][-1]["o"]["light"], violet), 0.4)
        self.assertGreater(s["speaking"][-1]["o"]["light"][0], s["speaking"][-1]["o"]["light"][1])
        # Confirming: aligned, gold, and all but still while it is pending
        for band in ("o", "i"):
            self.assertAlmostEqual(mean("confirming", band, "tilt"), 0.10, delta=0.05)
            self.assertLess(abs(rate(s["confirming"], band)), 0.04)
            self.assertLess(abs(rate(s["confirming"], band, "roll")), 0.03)
        gold = s["confirming"][-1]["o"]["edge"]
        self.assertGreater(gold[0], gold[2] + 0.08)
        self.assertLess(mean("confirming", "o", "glow"), 0.05)
        # Error: dim, with a vermilion mark on one band that stays where it is
        last = s["error"][-1]
        self.assertGreater(last["o"]["glow"], 0.8)
        self.assertLess(last["i"]["glow"], 0.1)
        self.assertGreater(last["o"]["light"][0], 2 * last["o"]["light"][2])
        self.assertLess(max(last["o"]["edge"]), 0.6 * max(s["idle"][-1]["o"]["edge"]))
        self.assertLess(abs(rate(s["error"], "o", "run", 1)), 0.02)
        # Smooth on the way back (no jump for the time that passed), and at rest again
        for x, y in zip(h["back"], h["back"][1:]):
            gap = y["t"] - x["t"]
            for band in ("o", "i"):
                self.assertLess(abs(x[band]["tilt"] - y[band]["tilt"]), 0.1 + 3 * gap)
                self.assertLess(abs(x[band]["open"] - y[band]["open"]), 0.02 + 0.4 * gap)
        self.assertAlmostEqual(rate(s["after"], "o"), a, delta=0.03)
        self.assertAlmostEqual(s["after"][-1]["o"]["open"], 1, delta=0.01)
        self.assertLess(apart(s["after"][-1]["o"]["edge"], s["idle"][-1]["o"]["edge"]), 0.05)
        self.assert_read_only(before)

    def test_executing_moves_in_steps_one_band_leading(self):
        self.make_state("focused")
        h, _ = self.play(BANDS + r"""
  begin("executing"); await settle(2.5); out.seen = await watch(6);
  live.core.setExecuting(false); await settle(3.5); out.after = await watch(2); done();""", size="1280,800")
        seen = h["seen"]
        self.assert_bounded(seen + h["after"])
        moves = {}
        for band in ("o", "i"):
            d = [((b[band]["turn"] - a[band]["turn"] + math.pi) % (2 * math.pi) - math.pi, b["t"] - a["t"])
                 for a, b in zip(seen, seen[1:])]
            self.assertGreaterEqual(min(x for x, _ in d), -0.01)
            self.assertLess(min(x / t for x, t in d if t), 0.06)          # it rests
            self.assertGreater(max(x / t for x, t in d if t), 0.4)        # and it moves
            moves[band] = sum(x for x, _ in d)
            self.assertAlmostEqual(moves[band], 4 * math.pi / 6, delta=math.pi / 6 + 0.1)
        lead = [((x["o"]["turn"] - x["i"]["turn"]) % (2 * math.pi)) for x in seen]
        self.assertGreater(max(lead) - min(lead), 0.3)                     # the other follows, later
        self.assertGreater(rate(h["after"], "o"), 0.05)                    # and back to the slow turn

    def test_paused_and_reduce_motion_hold_both_bands_still(self):
        still = BANDS + r"""
  out.steps = [];
  for (const s of ["listening", "thinking", "speaking", "confirming", "executing", "error", "idle"]) {
    if (s === "error") live.core.setExecuting(false);
    begin(s); await quiet();   // the one still frame has been drawn
    const x = both(); await sleep(400);
    out.steps.push({ s, x, y: both(), loop: b.dataset.loop, label: pill().text }); }
  done();"""
        self.make_state("focused")
        h, _ = self.play(still, size="1280,800", reduced=True)
        for x in h["steps"]:
            self.assertEqual((x["x"], x["loop"]), (x["y"], "still"), x["s"])
        self.assert_bounded([x["x"] for x in h["steps"]])
        by = {x["s"]: x["x"]["o"] for x in h["steps"]}                     # a still pose for each state
        self.assertGreater(by["listening"]["open"], by["thinking"]["open"] + 0.1)
        self.assertGreater(by["speaking"]["tilt"], by["confirming"]["tilt"] + 0.4)
        self.make_state("paused")
        h, _ = self.play(still, size="1280,800")
        for x in h["steps"]:
            self.assertEqual((x["x"], x["loop"], x["label"]), (x["y"], "still", "Activity: Paused"), x["s"])
            self.assertEqual(x["x"]["o"]["turn"], h["steps"][0]["x"]["o"]["turn"])
            self.assertLess(max(x["x"]["o"]["glow"], x["x"]["i"]["glow"]), 0.001)

    def test_turning_the_core_works_and_adds_no_loop_or_listener(self):
        self.make_state("focused")
        for size in ("1440,900", "600,900"):
            h, _ = self.play(BANDS + r"""
  let raf = 0; const real = window.requestAnimationFrame; window.requestAnimationFrame = (f) => { raf++; return real.call(window, f); };
  let added = 0; const add = EventTarget.prototype.addEventListener; EventTarget.prototype.addEventListener = function (...a) { added++; return add.apply(this, a); };
  for (const s of ["listening", "thinking", "speaking", "confirming"]) { begin(s); await settle(0.6); }
  out.added = added; const f0 = num("frames"), r0 = raf; await settle(1.5); out.frames = num("frames") - f0; out.raf = raf - r0;
  const r = rect(c), x = r.x + r.w / 2, y = r.y + r.h / 2, yaw = num("turns"); out.yaw = yaw;
  pe("pointerdown", x, y); for (let i = 1; i <= 12; i++) { pe("pointermove", x + i * 14, y); await sleep(30); } pe("pointerup", x + 168, y);
  await settle(0.4); out.dragged = num("turns"); c.focus(); key("ArrowRight"); key("ArrowRight"); await settle(1); out.keyed = num("turns");
  out.end = both(); out.wide = document.documentElement.scrollWidth - innerWidth; done();""", size=size)
            self.assertEqual(h["added"], 0)
            self.assertLessEqual(abs(h["raf"] - h["frames"]), 2, h)
            self.assertNotEqual(h["dragged"], h["yaw"])
            self.assertNotEqual(h["keyed"], h["dragged"])
            self.assertLessEqual(h["wide"], 0)
            self.assert_bounded([h["end"]])


if __name__ == "__main__":
    unittest.main()
