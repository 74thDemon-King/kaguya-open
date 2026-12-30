"""Render study: isolated, self-contained, sample data only, served under the same CSP.

Study 03 removed the torii and the platform, made the core turnable through 360 degrees
(pointer, touch and keyboard) and gave it one coordinated breath per state. Study 04
replaced the planet-like orb at the centre with a runic construct: magic circles, tilted
rings of invented glyphs, seals, an energy axis and an inner lattice, built only from
lines and small points of light. Study 05 enriched the construct with a hierarchy of primary,
secondary and distant circles and glyph rings, removed the paper talismans, and fixed the
long-session defects found by soaking it in a real GPU browser: render targets leaked on
every resize, a lost WebGL context was never restored, accumulators and shader clocks grew
without bound, and two shaders relied on pow() of a negative base. The static tests always
run; the browser tests run in headless Chrome when KAGUYA_BROWSER_TESTS=1.
"""

import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from kaguya_desktop import server as desktop

from .helpers import temp_dir

STATIC = Path(desktop.__file__).resolve().parent / "static"
STUDY = STATIC / "render-study"
CORE = STATIC / "core"   # the shared renderer (Milestone 18): the live page and the study load it
FILES = ("index.html", "study.css", "study.js", "README.md")
SHARED = ("gl.js", "core.js")
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
BROWSER = bool(os.environ.get("KAGUYA_BROWSER_TESTS")) and Path(CHROME).exists()


def text(name):
    """A study file. "study.js" is the study's behaviour: the shared core (core/core.js) and the
    study's own page script; "gl.js" is the shared toolkit (core/gl.js)."""
    if name == "study.js":
        return (CORE / "core.js").read_text(encoding="utf-8") + "\n" + own("study.js")
    if name in SHARED:
        return (CORE / name).read_text(encoding="utf-8")
    return own(name)


def block(code, opener):
    """The body of the block that opens on a line starting with `opener`, up to the brace that
    closes it at the same indentation (the core's functions sit inside create())."""
    at = re.search(r"\n([ \t]*)" + re.escape(opener), code)
    assert at, opener
    end = re.compile(r"\n" + at.group(1) + r"\}").search(code, at.end())
    return code[at.end():end.start()]


def own(name):
    """A file in the render-study folder itself."""
    return (STUDY / name).read_text(encoding="utf-8")


def states():
    """The STATES table of study.js, as {state: {key: number}} (numbers only)."""
    block = re.search(r"const STATES = \{(.*?)\n  \};", text("study.js"), re.S).group(1)
    out = {}
    for name, body in re.findall(r"(\w+): \{(.*?)\}(?:,|\s*$)", block, re.S):
        out[name] = {k: float(v) for k, v in re.findall(r"(\w+): (-?[\d.]+)(?=[,\s])", body)}
    return out


def constant(name):
    return re.search(rf"const {name} = ([^;]+);", text("study.js")).group(1).strip()


class RenderStudyFiles(unittest.TestCase):
    def test_the_study_is_complete_and_self_contained(self):
        for name in FILES:
            self.assertTrue((STUDY / name).is_file(), name)
        page = text("index.html")
        self.assertEqual(re.findall(r'<script src="([^"]+)"', page),
                         ["../core/gl.js", "../core/core.js", "study.js"])
        for name in SHARED:
            self.assertTrue((CORE / name).is_file(), name)
        self.assertEqual(re.findall(r'<link rel="stylesheet" href="([^"]+)"', page), ["study.css"])

    def test_page_has_no_inline_script_or_style(self):
        # The server's CSP allows only same-origin scripts and styles.
        page = text("index.html")
        self.assertNotRegex(page, r"<script(?![^>]*\bsrc=)[^>]*>")
        self.assertNotIn("<style", page)
        self.assertNotRegex(page, r"\sstyle=")
        self.assertNotRegex(page, r"\son[a-z]+=")

    def test_scripts_make_no_request_and_build_no_markup(self):
        for name in ("gl.js", "study.js"):
            code = text(name)
            for banned in ("fetch(", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon",
                           "importScripts", "localStorage", "sessionStorage", "indexedDB",
                           "document.cookie", "caches.", "/api", "innerHTML", "outerHTML",
                           "insertAdjacentHTML", "document.write", "eval(", "new Function",
                           "http://", "https://"):
                self.assertNotIn(banned, code, f"{name}: {banned}")
            # no file: URL either (the voice contract's `profile:` key is not one)
            self.assertNotRegex(code, r"\bfile:", name)
            self.assertNotRegex(code, r"\bimport\s*\(|^\s*import\s", name)

    def test_states_and_motion_controls_are_present(self):
        page, code = text("index.html"), text("study.js")
        for state in ("calm", "focused", "review", "alert", "paused"):
            self.assertIn(f'data-set-state="{state}"', page)
            self.assertIn(f"{state}: {{", code)
        self.assertIn("prefers-reduced-motion", code)
        self.assertIn('id="motion"', page)

    def test_still_labelled_as_a_sample_data_study(self):
        page = text("index.html").lower()
        self.assertIn("render study", page)
        self.assertIn("sample data only", page)
        self.assertIn("sample item. nothing here is read from your files.", page)

    def test_live_interface_does_not_load_the_study(self):
        for name in ("index.html", "app.js", "app.css"):
            self.assertNotIn("render-study", (STATIC / name).read_text(encoding="utf-8"), name)


class SceneContentTest(unittest.TestCase):
    """The core is the only subject: no torii, no platform, every core layer kept."""

    def test_the_torii_is_gone_from_the_scene(self):
        for name in ("index.html", "study.css", "gl.js", "study.js"):
            code = text(name).lower()
            for word in ("torii", "kasagi", "shimaki", "nuki", "gakuzuka", "nemaki", "pillar",
                         "lacquer", "threshold", "plinth"):
                self.assertNotIn(word, code, f"{name}: {word}")
        code = text("study.js")
        for gone in ("toriiEmit", "VERMILION", "extrude(", "chamferRect(",
                     "cylinder(", "merge(", "u_pillars", "PILLAR_X"):
            self.assertNotIn(gone, code)
        self.assertNotRegex(text("gl.js"), r"function (extrude|chamferRect|cylinder|merge)\b")
        # Milestone 19 brought a lit solid program back, deliberately and only for the core's own
        # structure: three thin bands around the axis with their studs. It draws nothing else.
        self.assertEqual(code.count("drawStructure(P.solid,"), 1)
        uses = re.findall(r"P\.solid\.u|P\.solid\.p|drawStructure\(P\.\w+", code)
        self.assertTrue(uses)
        draws = block(code, "function drawStructure(prog, models) {")
        self.assertIn("for (const st of structure) {", draws)
        bands = re.search(r"const BANDS = \[(.*?)\];", code, re.S).group(1)
        self.assertEqual(re.findall(r"name: \"(\w+)\"", bands), ["gimbal", "keel", "collar"])
        for r in re.findall(r"\br0: ([\d.]+)", bands):
            self.assertLess(float(r), 1.3)   # bands about the axis, never a frame around the core

    def test_the_platform_floor_and_its_shadow_pass_are_gone(self):
        code = text("study.js")
        for gone in ("FLOOR_Y", "floorMesh", "FS_FLOOR", "u_floorY", "pedestal", "platform",
                     "horizon line", "shadowFbo", "FS_DEPTH", "FS_SKY"):
            self.assertNotIn(gone, code)
        # "floor" survives only as GLSL's floor() function, never as a surface
        self.assertNotRegex(code.lower(), r"floor(?!\()")
        # Milestone 19 added real shadow mapping, but the platform stays gone: the shadow map is
        # cast only by the core's structure bands, received only by those bands and sampled by
        # the light beam. Nothing below the core catches a shadow.
        self.assertEqual(code.count("drawStructure(P.cast, bandModels);"), 1)
        self.assertEqual(code.count("M.ortho("), 1)                 # the key light's view only
        self.assertIn("const lightVP = M.mul(M.ortho(", code)
        self.assertEqual(len(re.findall(r"sampler2DShadow u_shadowMap", code)), 2)  # solid, volume
        self.assertEqual(len(re.findall(r"bind\(3, feat\.shadow \? RT\.shadow\.tex", code)), 2)
        self.assertEqual(text("gl.js").count("ortho("), 1)          # defined once, used once
        # The backdrop is radial and noise-shaped: no vertical gradient that reads as a horizon.
        space = re.search(r"const FS_SPACE = .*?`;", code, re.S).group(0)
        self.assertNotIn("v_uv.y", space)
        self.assertIn("u_center", space)

    def test_the_planet_like_orb_is_gone(self):
        code, toolkit = text("study.js"), text("gl.js")
        for gone in ("displacedSphere", "facetShell", "FS_ROCK", "VS_ROCK", "FS_SHELL", "VS_SHELL",
                     "rock", "shellInner", "shellOuter", "seams", "innerDust", "fissure", "KEY_DIR",
                     "u_ember", "u_keyCol", "u_coreCol, u_ember"):
            self.assertNotIn(gone, code)
        for word in ("planet", "globe", "continent", "coast line", "coastline", "terrain", "crust"):
            self.assertNotIn(word, code.lower())
        self.assertNotRegex(toolkit, r"function (displacedSphere|facetShell)\b")
        # The required programs are lines, points and full-screen passes. Milestone 19 added
        # optional ones (each falls back when it will not compile): instanced glyphs, translucent
        # ribbons, the lit structure bands and their depth passes, AO and the light beam. None
        # draws a sphere: the solid ones draw only the bands (see the torii test).
        programs = block(code, "const createPrograms = () => {")
        self.assertEqual(set(re.findall(r"(\w+): program\(", programs)),
                         {"line", "sprite", "space", "bright", "blur", "copy", "composite"})
        self.assertEqual(set(re.findall(r"(\w+): tryProgram\(", programs)),
                         {"glyph", "ribbon", "solid", "cast", "gbuf", "ssao", "volume"})
        # The icosphere survives only as the edges of a tiny inner frame.
        self.assertEqual(re.findall(r"icosphere\((\d+)\)", code), ["0"])
        self.assertIn("V.scale(ico.pos[i], 0.22)", code)
        # The nucleus is a small point of light on the axis, not a sphere of glow.
        nucleus = re.findall(r"vertexAttrib4f\(ATTR\.a_i0, CORE\[0\], CORE\[1\], CORE\[2\], ([\d.]+) \* br\.halo\)", code)
        self.assertEqual(len(nucleus), 3, nucleus)
        self.assertLess(max(float(x) for x in nucleus), 1.0)

    def test_the_runic_construct_layers_are_drawn(self):
        code = text("study.js")
        for layer in ("c.lines.draw()", "c.sparks.draw()", "axis.draw()", "innerFrame.draw()",
                      "outerFrame.draw()", "network.draw()", "tethers.draw()", "cage.draw()",
                      "netPoints.draw()", "cagePoints.draw()", "orbits.draw()", "starMesh.draw()",
                      "arcs.draw()"):
            self.assertIn(layer, code)
        for model in ("coreModel", "cageModel", "innerModel", "octaModel", "arcModel"):
            # every layer of the construct sits inside the owner's turn
            self.assertRegex(code, rf"const {model} = M\.mul\(base,")
        # each ring sits in a pose written from `base`: the seals', the rings' or the swaying family's
        self.assertRegex(code, r"const ringFrame = .*\? \(spec\.tier === 3 \? POSE\.ring : POSE\.seal\)"
                               r"\s*:\s*M\.mul\(spec\.family \? POSE\.family : POSE\.ring,")
        self.assertEqual(len(re.findall(r"pose\(POSE\.(?:seal|ring|family), base, signature\.", code)), 3)
        self.assertIn("lines(base, 1.6, br.wave);", code)  # the axis follows the orientation
        # seals stacked along the axis, rings tilted into other planes, one carrying the path
        seals = re.search(r"const SEALS = \[(.*?)\];", code, re.S).group(1)
        rings = re.search(r"const RINGS = \[(.*?)\];", code, re.S).group(1)
        self.assertEqual(len(re.findall(r"name:", seals)), 11)   # Milestone 19: 8 -> 11
        self.assertEqual(len(re.findall(r"name:", rings)), 10)   # Milestone 19: 6 -> 10
        self.assertGreaterEqual(len(set(re.findall(r"\by: (-?[\d.]+)", seals))), 5)  # different depths
        self.assertEqual(len(set(re.findall(r"tilt: (-?[\d.]+)", rings))), 10)      # different planes
        speeds = [float(x) for x in re.findall(r"speed: (-?[\d.]+)", seals + rings)]
        self.assertEqual(len(speeds), 21)
        self.assertEqual(len(set(abs(v) for v in speeds)), 21, speeds)  # related, never the same
        self.assertNotIn(0.0, speeds)
        self.assertIn("path: true", rings)
        # sparks run along their rings, faster than the rings themselves turn
        self.assertGreater(float(constant("SPARK_RATE")), 1.5)
        self.assertIn("setSprite(cam, ringModel(c.spec, SPARK_RATE)", code)
        self.assertIn("M.rotY(spinA * spec.speed * rate + spec.seed", code)
        self.assertIn("+ Math.sign(spec.speed) * ((spec.family ? voiceAcc : 0) + signature.step)", code)
        for part in ("glyphs:", "ticks:", "star:", "inner:", "sparks:"):
            self.assertIn(part, seals + rings)

    def test_the_construct_has_a_hierarchy_not_a_uniform_multiplication(self):
        code = text("study.js")
        specs = re.search(r"const SEALS = \[(.*?)\];", code, re.S).group(1) + \
            re.search(r"const RINGS = \[(.*?)\];", code, re.S).group(1)
        entries = re.findall(r"\{ name: [^}]*\}", specs)
        self.assertEqual(len(entries), 21)
        tiers = [int(re.search(r"tier: (\d)", e).group(1)) for e in entries]
        self.assertEqual(sorted(set(tiers)), [1, 2, 3])          # primary, secondary, distant
        self.assertGreaterEqual(tiers.count(2), 4)
        self.assertGreaterEqual(tiers.count(3), 3)
        glyphs = sum(int(x) for x in re.findall(r"glyphs: (\d+)", specs))
        self.assertGreaterEqual(glyphs, 140)                      # was 60 in study 04
        # brightness and width fall from primary to distant
        tier = [float(x) for x in re.findall(r"\d: ([\d.]+)", constant("TIER"))]
        width = [float(x) for x in re.findall(r"\d: ([\d.]+)", constant("WIDTH"))]
        self.assertEqual(tier, sorted(tier, reverse=True)); self.assertEqual(tier[0], 1.0)
        self.assertEqual(width, sorted(width, reverse=True))
        self.assertIn("const y = spec.y || 0, out = [], k = TIER[spec.tier], primary = spec.tier === 1;", code)
        self.assertIn("const RG = primary ? GRP.RING : GRP.RING2, GG = primary ? GRP.GLYPH : GRP.GLYPH2;", code)
        self.assertIn("WIDTH[c.spec.tier]", code)
        # secondary glyphs respond less to emphasis than primary ones
        self.assertIn("[GRP.GLYPH2]: [glyphCol, (0.7 + 0.3 * look.glyph)", code)
        self.assertIn("[GRP.GLYPH]: [glyphCol, look.glyph * I * br.glyphs]", code)
        self.assertIn("blend(glyphCol, GLYPH_WHITE, look.core, ", code)  # white at rest
        # radii, scales and speeds vary
        radii = {float(x) for x in re.findall(r"\br: ([\d.]+)", specs)}
        self.assertGreaterEqual(len(radii), 11)
        # the new construction: nested ticks, spokes, polygons, arcs, the review marks
        for part in ("outerTicks:", "spokes:", "polygon:", "marks:", "dashes:"):
            self.assertIn(part, specs)
        self.assertEqual(code.count("arcBetween(th,"), 2)
        self.assertRegex(code, r"for \(let i = 0; i < 6; i\+\+\) \{\n\s+const th = \(i / 6\)")

    def test_no_charm_or_talisman_remains(self):
        for name in ("index.html", "study.css", "gl.js", "study.js"):
            body = text(name).lower()
            for word in ("ofuda", "talisman", "charm", "paper", "amulet", "token", "u_ink",
                         "halfsize", "vs_ofuda", "fs_ofuda"):
                self.assertNotIn(word, body, f"{name}: {word}")
        code = text("study.js")
        states_block = re.search(r"const STATES = \{(.*?)\n  \};", code, re.S).group(1)
        self.assertNotIn("ofuda", states_block)
        self.assertEqual(states_block.count("mark:"), 11)
        # the Review role is carried by abstract marks: two pending glyphs on the heart seal and
        # an angular corner marker (sprite kind 2) around the item, both only through look.mark
        self.assertIn("marks: [3, 11]", code)
        self.assertIn("if (n.review && look.mark > 0.01) {", code)
        self.assertIn("gl.vertexAttrib4f(ATTR.a_i1, (1.1 * look.mark) / Math.max(orbitGain[g], 0.2), 0.3, g, 2);", code)
        self.assertIn("if (v_kind > 1.5) { // an angular marker", code)
        # the README names them only where it says they are not drawn
        readme = text("README.md")
        removed = readme.index("### Not drawn: paper markers")
        for word in ("talisman", "ofuda", "charm"):
            for m in re.finditer(word, readme, re.I):
                self.assertGreater(m.start(), removed, word)
                self.assertLess(m.start(), readme.index("###", removed + 5), word)

    def test_the_glyphs_are_an_invented_procedural_alphabet(self):
        code = text("study.js")
        self.assertIn("function makeGlyphs(count, r)", code)
        self.assertIn("const GLYPHS = makeGlyphs(24, rand);", code)
        self.assertIn("const glyph = (i * 7 + spec.seed) % GLYPHS.length;", code)
        # no font, text rendering, image or texture file anywhere in the study
        for name in FILES[:4]:
            body = text(name)
            for banned in ("fillText", "strokeText", "@font-face", "FontFace", ".woff", ".ttf",
                           ".otf", ".png", ".jpg", ".svg", "url(", "new Image", "texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA"):
                self.assertNotIn(banned, body, f"{name}: {banned}")
        self.assertEqual(sorted(p.name for p in STUDY.iterdir() if p.is_file()), sorted(FILES))

    def test_the_canvas_is_described_without_the_torii(self):
        page = text("index.html")
        label = re.search(r'<canvas[^>]*aria-label="([^"]+)"', page).group(1)
        self.assertIn("core", label.lower())
        self.assertNotIn("torii", label.lower())


class InteractionCodeTest(unittest.TestCase):
    def test_the_pitch_is_clamped_short_of_upside_down(self):
        limit = float(constant("PITCH_LIMIT"))
        self.assertGreater(limit, 0.6)
        self.assertLess(limit, 1.5707)  # less than 90 degrees: the core never flips

    def test_drag_threshold_inertia_and_key_step_are_sane(self):
        self.assertGreaterEqual(float(constant("DRAG_PX")), 4)
        self.assertGreater(float(constant("COAST")), 0)
        self.assertLessEqual(float(constant("MAX_SPIN")), 8)
        self.assertIn("Math.PI / 12", constant("KEY_STEP"))

    def test_pointer_capture_touch_and_keyboard_are_wired(self):
        code, page, css = text("study.js"), text("index.html"), text("study.css")
        for needed in ("setPointerCapture", "releasePointerCapture", '"pointercancel"',
                       '"lostpointercapture"', "suppressClick", "ArrowLeft:", "ArrowRight:",
                       "ArrowUp:", "ArrowDown:", '"Home"', '"Escape"'):
            self.assertIn(needed, code)
        self.assertIn("touch-action: none", css)
        canvas = re.search(r"<canvas[^>]*>", page).group(0)
        self.assertIn('tabindex="0"', canvas)
        self.assertIn('aria-describedby="turn-hint"', canvas)
        self.assertIn('id="turn-hint"', page)


class PulseTableTest(unittest.TestCase):
    def setUp(self):
        self.s = states()

    def test_each_state_breathes_differently(self):
        keys = {name: (v["period"], v["depth"], v["shape"]) for name, v in self.s.items()}
        self.assertEqual(set(keys), {"calm", "focused", "review", "alert", "paused", "listening",
                                     "thinking", "speaking", "confirming", "executing", "error"})
        moving = [keys[n] for n in keys if n != "paused"]
        self.assertEqual(len(set(moving)), 10, keys)

    def test_the_meanings_hold(self):
        s = self.s
        self.assertEqual(s["calm"]["period"], max(v["period"] for v in s.values()))  # slowest
        self.assertLess(s["focused"]["period"], s["calm"]["period"])                  # tighter
        self.assertGreater(s["focused"]["shape"], s["calm"]["shape"])
        self.assertGreater(s["focused"]["coreI"], s["calm"]["coreI"])                 # brighter
        self.assertLess(s["review"]["depth"], s["calm"]["depth"])                     # controlled
        self.assertEqual(s["alert"]["depth"], max(v["depth"] for v in s.values()))   # strongest
        self.assertGreater(s["alert"]["warm"], 0)                                     # vermilion
        for name in ("calm", "focused", "review", "paused"):
            self.assertEqual(s[name]["warm"], 0, name)
        self.assertEqual(s["paused"]["depth"], 0)                                     # still
        self.assertEqual(s["paused"]["spin"], 0)
        self.assertEqual(s["paused"]["orbit"], 0)

    def test_the_construct_responds_to_each_state(self):
        s = self.s
        self.assertEqual(s["focused"]["align"], max(v["align"] for v in s.values()))  # aligned
        self.assertEqual(s["calm"]["align"], 0)
        self.assertEqual(s["focused"]["glyph"], max(v["glyph"] for v in s.values()))  # glyphs lit
        self.assertGreater(s["focused"]["glyph"], s["calm"]["glyph"])
        self.assertEqual(s["paused"]["glyph"], min(v["glyph"] for v in s.values()))
        self.assertEqual(s["review"]["mark"], 1)                                      # seals warm
        for name in s:
            if name == "review":
                continue
            self.assertEqual(s[name]["mark"], 0, name)
            self.assertEqual(s[name]["alert"], 0 if name != "alert" else 1, name)
        code = text("study.js")
        self.assertIn("const sealCol = V.lerp(tinted, PALE_GOLD, Math.max(look.mark, 0.7 * look.confirm,", code)
        self.assertIn("[GRP.MARK]: [V.lerp(GLYPH_WHITE, PALE_GOLD, look.mark)", code)
        self.assertIn("[GRP.PATH]: [V.lerp(ringCol, V.scale(EMBER_RED, 0.9), look.alert", code)
        self.assertIn("[GRP.PATH]: [V.lerp([0.88, 0.96, 1.0], EMBER_RED, look.alert)", code)
        self.assertIn("const lean = 1 - 0.55 * look.align - SETTLE * look.confirm;", code)
        self.assertIn("[GRP.GLYPH]: [glyphCol, look.glyph", code)
        # vermilion is used for Alert only: every use of EMBER_RED is scaled by an alert term
        for use in re.findall(r"[^\n]*EMBER_RED[^\n]*", code):
            if "const ICE" in use:
                continue
            self.assertRegex(use, r"look\.(alert|warm|fault)", use)

    def test_the_pulse_band_follows_the_breath(self):
        code = text("study.js")
        wave = constant("WAVE")
        self.assertRegex(wave, r"from: [\d.]+, to: [\d.]+, width: [\d.]+, gain: [\d.]+")
        self.assertLessEqual(float(re.search(r"gain: ([\d.]+)", wave).group(1)), 1.5)
        # its strength is the state's breath depth, and nothing when the scene may not move
        self.assertIn("const strength = moving() ? look.depth * WAVE.gain", code)
        self.assertIn("const phase = ((beat / (Math.PI * 2)) % 1 + 1) % 1;", code)
        # it reaches the construct and the lattice, never the orbits, satellites or stars
        self.assertEqual(code.count("lines(orbitModel, 1.1, NO_WAVE);"), 1)
        self.assertEqual(code.count("setSprite(cam, ident, cz, 1e6, 1.0, NO_WAVE);"), 2)
        self.assertEqual(code.count("setSprite(cam, ident, cz, 1.7, 1.0, NO_WAVE);"), 1)
        for draw in ("lines(coreModel, 0.9, br.wave);", "lines(cageModel, 1.0, br.wave);",
                     "lines(ringModel(c.spec, 1), WIDTH[c.spec.tier] * (c.spec.dashes ? 1.12 : 1), br.wave,",
                     "lines(arcModel, 0.8, br.wave);",
                     "lines(innerModel, 1.0, br.wave);", "lines(octaModel, 0.9, br.wave);",
                     "lines(base, 7.0, br.wave);", "lines(base, 1.6, br.wave);",
                     "setSprite(cam, ringModel(c.spec, SPARK_RATE), cz, 1.7, 1.0, br.wave);"):
            self.assertIn(draw, code)  # the band passes through every layer of the construct
        for shader in ("VS_LINE", "VS_SPRITE"):
            self.assertRegex(code, rf"const {shader} = WAVE_GLSL \+")
        self.assertIn("waveAt(", code)

    def test_no_state_flashes(self):
        for name, v in self.s.items():
            self.assertGreaterEqual(v["period"], 4.0, name)  # one breath takes seconds
        breath = constant("BREATH")
        amounts = [float(x) for x in re.findall(r":\s*([\d.]+)", breath)]
        self.assertTrue(amounts and max(amounts) <= 0.4, breath)
        code = text("study.js")
        for channel in ("scale", "light", "rings", "glyphs", "seals", "axis", "network", "nodes",
                        "halo", "sparks", "cage"):
            self.assertIn(channel, breath)
            self.assertIn(f"br.{channel}", code)  # the breath reaches that layer when drawn
        halo = re.findall(r"vertexAttrib4f\(ATTR\.a_i0, CORE\[0\], CORE\[1\], CORE\[2\], ([^\n]+)\);", code)
        self.assertEqual(len(halo), 5, halo)
        # the three nucleus sprites breathe; the listening circle widens with the breath; the
        # confirming frame holds still
        self.assertEqual(sum("br.halo" in size for size in halo), 3, halo)
        self.assertIn("RECEIVE_SIZE * (1 + 0.14 * br.b)", halo)
        self.assertIn("CONFIRM_SIZE", halo)


class StabilityCodeTest(unittest.TestCase):
    """Long-session safeguards found by the study 05 soak."""

    def setUp(self):
        self.code = text("study.js")

    def test_accumulators_wrap_without_a_visible_jump(self):
        code = self.code
        self.assertEqual(constant("WRAP"), "Math.PI * 2 * 20")
        for line in ("spinAcc = (spinAcc + dt * look.spin) % WRAP;",
                     "orbitAcc = (orbitAcc + dt * look.orbit * 3.0) % WRAP;",
                     "const next = beat + (dt * Math.PI * 2) / look.period;",
                     "beat = next % (Math.PI * 2);",
                     "let spinAcc = (time * STATES[ui.state].spin) % WRAP,",
                     "orbitAcc = (time * STATES[ui.state].orbit * 3.0) % WRAP;",
                     "let beat = ((time * Math.PI * 2) / STATES[ui.state].period) % (Math.PI * 2);"):
            self.assertIn(line, code)
        self.assertNotRegex(code, r"(spinAcc|orbitAcc|beat) \+=")
        # wrapping after 20 turns is invisible only if every rate times 20 is a whole number
        specs = re.search(r"const SEALS = \[(.*?)\];", code, re.S).group(1) + \
            re.search(r"const RINGS = \[(.*?)\];", code, re.S).group(1)
        nodes = re.search(r"const ORBITS = \[(.*?)\];", code, re.S).group(1)   # the items' orbits
        rates = [float(x) for x in re.findall(r"speed: (-?[\d.]+)", specs + nodes)]
        rates += [float(x) for x in re.findall(r"spinA \* (-?[\d.]+)", code)]
        rates.append(float(constant("SPARK_RATE")))
        self.assertGreater(len(rates), 20)
        for r in rates:
            self.assertAlmostEqual(r * 20, round(r * 20), places=9, msg=r)
        # spark travel multiplies ring speed by SPARK_RATE: still whole after 20 turns
        self.assertEqual(float(constant("SPARK_RATE")), int(float(constant("SPARK_RATE"))))

    def test_shaders_get_bounded_clocks(self):
        code = self.code
        self.assertIn("gl.uniform1f(P.sprite.u.u_time, time % TWINKLE_WRAP);", code)
        self.assertIn("gl.uniform1f(P.space.u.u_time, HAZE_SPAN - Math.abs((time % (2 * HAZE_SPAN)) - HAZE_SPAN));", code)
        self.assertEqual(re.findall(r"u_time, ([^;]+)\);", code).__len__(), 2)
        self.assertNotRegex(code, r"u_time, time\)")
        # the twinkle wraps on a whole number of its own periods (sin(u_time * 1.3 + ...))
        self.assertIn("sin(u_time * 1.3 +", code)
        self.assertEqual(constant("TWINKLE_WRAP"), "(Math.PI * 2 * 1000) / 1.3")

    def test_no_shader_relies_on_pow_of_a_negative_base(self):
        for name in ("study.js", "gl.js"):
            # only the composite's gamma, on an explicitly clamped base
            self.assertNotRegex(text(name), r"(?<!Math\.)\bpow\((?!\)|max\()", name)
        self.assertIn("c = pow(max(min(c, 1.0), 0.0), vec3(1.0 / 2.2));", text("study.js"))
        # the beam's phase function raises an explicitly positive base too
        self.assertIn("pow(max(1.0 + g2 - 2.0 * g * c, 1e-3), 1.5)", text("study.js"))
        self.assertEqual(len(re.findall(r"(?<!Math\.)\bpow\((?!\))", text("study.js"))), 2)

    def test_render_targets_are_freed_before_rebuilding(self):
        code = self.code
        build = block(code, "function buildTargets(w, h) {")
        self.assertTrue(build.strip().startswith("freeTargets();"))
        free = block(code, "function freeTargets() {")
        for call in ("gl.deleteTexture(t.tex)", "gl.deleteFramebuffer(t.fbo)", "gl.deleteRenderbuffer(rb)",
                     "gl.deleteFramebuffer(RT.msFbo)"):
            self.assertIn(call, free)
        self.assertIn("const renderbuffers = direct ? [color, depth, direct] : [color, depth];", code)
        self.assertIn("for (const t of [RT.scene, RT.halfA, RT.halfB, RT.quarterA, RT.quarterB, "
                      "RT.shadow, RT.gbuf, RT.aoA, RT.aoB, RT.volume])", free)
        # the quality tier's targets are made in buildTargets and freed with the rest
        made = block(code, "function buildTargets(w, h) {").split("RT = {", 1)[1].split("};", 1)[0]
        for t in ("shadow", "gbuf", "aoA", "aoB", "volume"):
            self.assertRegex(made, rf"\b{t}\b")
            self.assertIn("RT." + t, free)

    def test_a_lost_context_stops_the_loop_and_is_rebuilt_on_restore(self):
        code = self.code
        self.assertIn("e.preventDefault(); // ask the browser to restore the context",
                      block(code, 'canvas.addEventListener("webglcontextlost", (e) => {'))
        restored = block(code, 'canvas.addEventListener("webglcontextrestored", () => {')
        self.assertIn("contextLost = false;", restored)
        self.assertIn("createGPU();", restored)
        self.assertIn("requestRender();", restored)
        self.assertRegex(code, r"raf = 0;\n\s+if \(contextLost\) return;")
        self.assertIn("if (!raf && !contextLost && active && !document.hidden) raf = requestAnimationFrame(tick);", code)
        # every GPU resource is made in createGPU(), from plain data kept for a rebuild
        gpu = block(code, "function createGPU() {")
        for made in ("createPrograms();", "single = mesh(", "emptyVao = gl.createVertexArray();",
                     "c.lines = lineMesh(c.segs)", "orbits = lineMesh(orbitSegments())", "starMesh = spriteMesh(stars)",
                     'gl.getExtension("EXT_color_buffer_float")'):
            self.assertIn(made, gpu)
        outside = code.replace(gpu, "")
        # the one exception: the items' orbits, rebuilt when the items change, the old ones
        # given back first (and built again by createGPU() after a restore)
        self.assertIn("if (!contextLost) { orbits.free(); orbits = lineMesh(orbitSegments()); }", outside)
        outside = outside.replace("orbits = lineMesh(orbitSegments());", "")
        self.assertNotRegex(outside, r"= (lineMesh|spriteMesh|mesh)\(gl|= (lineMesh|spriteMesh)\(")

    def test_per_frame_palette_reuses_its_arrays(self):
        code = self.code
        self.assertIn("const PAL_COLOR = new Float32Array(60), PAL_GAIN = new Float32Array(20);", code)
        pal = block(code, "function palette(prog, entries, rear) {")
        self.assertNotIn("new Float32Array", pal)


class StudyServer:
    """A desktop server on a temporary data directory, and headless Chrome to load the study.

    Shared with test_core_presence; it is not a TestCase itself."""

    def setUp(self):
        self.data_dir = temp_dir(self, "kaguya-render-test-")
        self.srv = desktop.KaguyaServer(self.data_dir, 0, token="test-token")
        self.requests = []
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        conn.request("GET", path, headers={"Host": f"127.0.0.1:{self.srv.port}"})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        return resp, body

    # --- headless Chrome --------------------------------------------------------------------

    def chrome(self, query, script=None, reduced=False, budget=6000, size="640,420", before=None):
        """Load the study (with a harness script, if given) and return (harness, body attrs).

        Without a harness the page is dumped after a short virtual-time budget. With one,
        the scene must animate in real time (software WebGL delivers no animation frames
        under virtual time), so the page's load is held open by an image that is served
        only when the harness asks for release.gif; Chrome then dumps the finished page.
        `before` is a script run ahead of the shared toolkit (for example, a stub that makes
        a shader fail to compile); it needs a harness script.
        """
        requests = self.requests
        if script is not None:
            page = text("index.html").replace(
                '<script src="study.js"></script>',
                '<script src="study.js"></script><script src="harness.js"></script>'
                '<img src="hold.gif" alt="" hidden>')
            if before is not None:
                page = page.replace('<script src="../core/gl.js"></script>',
                                    '<script src="before.js"></script><script src="../core/gl.js"></script>')
            released = threading.Event()
            gif = (b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04"
                   b"\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;")

            class Harness(desktop.Handler):
                def _static(self, name):
                    requests.append(name)
                    if name == "render-study/harness.js":
                        return self._send(200, script.encode(), "application/javascript")
                    if name == "render-study/before.js" and before is not None:
                        return self._send(200, before.encode(), "application/javascript")
                    if name == "render-study/index.html":
                        return self._send(200, page.encode(), "text/html; charset=utf-8")
                    if name == "render-study/hold.gif":
                        released.wait(170)
                        return self._send(200, gif, "image/gif")
                    if name == "render-study/release.gif":
                        released.set()
                        return self._send(200, gif, "image/gif")
                    return super()._static(name)

                def do_POST(self):  # noqa: N802
                    requests.append("POST " + self.path)
                    return super().do_POST()
            self.srv.RequestHandlerClass = Harness
        profile = tempfile.mkdtemp(prefix="kaguya-render-chrome-")
        try:
            out = subprocess.run(
                [CHROME, "--headless=new", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                 "--no-first-run", "--disable-background-networking", "--disable-sync",
                 "--disable-component-update", f"--user-data-dir={profile}",
                 f"--window-size={size}"]
                + ([f"--virtual-time-budget={budget}"] if script is None else [])
                + (["--force-prefers-reduced-motion"] if reduced else [])
                + ["--dump-dom", f"http://127.0.0.1:{self.srv.port}/static/render-study/index.html?{query}"],
                capture_output=True, text=True, timeout=240, stdin=subprocess.DEVNULL).stdout
        finally:
            shutil.rmtree(profile, ignore_errors=True)
        body = dict(re.findall(r'(data-[a-z-]+)="([^"]*)"', re.search(r"<body([^>]*)>", out).group(1)))
        harness = None
        if script is not None:
            found = re.search(r'<pre id="harness">(.*?)</pre>', out, re.S)
            self.assertIsNotNone(found, out[-1500:])
            harness = json.loads(found.group(1).replace("&quot;", '"').replace("&amp;", "&")
                                 .replace("&lt;", "<").replace("&gt;", ">"))
            self.assertNotIn("timeout", harness, harness)
        return harness, body

    def assert_isolated(self):
        self.assertEqual(list(self.data_dir.iterdir()), [])
        self.assertFalse([r for r in self.requests if "api" in r or r.startswith("POST")],
                         self.requests)
        self.assertLessEqual(set(self.requests), {"render-study/" + n for n in (
            "index.html", "study.css", "study.js", "harness.js", "before.js", "hold.gif",
            "release.gif")} | {"core/" + n for n in SHARED})



class RenderStudyServed(StudyServer, unittest.TestCase):
    def test_served_without_token_under_the_csp_and_writes_nothing(self):
        for name in ("render-study/index.html", "render-study/study.css", "render-study/study.js",
                     "core/gl.js", "core/core.js"):
            resp, body = self.get(f"/static/{name}")
            self.assertEqual(resp.status, 200, name)
            self.assertIn("script-src 'self'", resp.getheader("Content-Security-Policy"))
            self.assertEqual(body, (STATIC / name).read_bytes())
        self.assertEqual(list(self.data_dir.iterdir()), [])

    @unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
    def test_renders_in_headless_chrome_and_paused_is_one_still_frame(self):
        _, body = self.chrome("state=paused")
        self.assertEqual(body["data-gl"], "webgl2")
        self.assertEqual(body["data-ready"], "true")
        self.assertEqual(body["data-loop"], "still")
        self.assertEqual(body["data-frames"], "1")
        self.assertEqual(body["data-breath"], "0.000")
        self.assertEqual(body["data-wave"], "0.000")
        self.assertNotIn("data-error", body)

    @unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
    def test_reduced_motion_draws_one_still_frame_in_every_state(self):
        _, body = self.chrome("state=alert&t=2", reduced=True)
        self.assertEqual(body["data-loop"], "still")
        self.assertEqual(body["data-frames"], "1")
        self.assertEqual(body["data-drag"], "idle")
        self.assertEqual(body["data-wave"], "0.000")        # no band frozen mid-flight
        self.assertGreater(float(body["data-breath"]), 0)   # the state still shows in the light
        self.assertNotIn("data-error", body)

    @unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
    def test_drag_click_keyboard_clamp_and_resize_while_still(self):
        harness, body = self.chrome("state=calm&motion=still", STILL_SCRIPT)
        h = harness
        # pointer capture is taken on press and given back on release
        self.assertTrue(h["captured"] and h["released"], h)
        self.assertLessEqual(set(h["captured"]), {7, 9})
        # a click without a drag keeps hover and selection behaviour
        self.assertEqual(h["clickSelected"], "observatory")
        self.assertEqual(h["clickTurns"], 0.0)
        self.assertEqual(h["jitterSelected"], "")  # 3 px is still a click: it toggled off
        self.assertEqual(h["jitterTurns"], 0.0)
        # a drag turns the core and never selects, even when released on a satellite
        self.assertEqual(h["dragSelected"], "")
        self.assertAlmostEqual(h["dragTurns"], 200 * 0.0085 * 180 / 3.141592653589793, delta=0.6)
        self.assertEqual(h["dragState"], "idle")     # still: no coast
        # vertical drag is clamped, both ways
        self.assertAlmostEqual(h["pitchDown"], 60.2, delta=0.1)
        self.assertAlmostEqual(h["pitchUp"], -60.2, delta=0.1)
        # full horizontal turns are allowed; the wrapped yaw stays in 0..360
        self.assertGreater(h["fullTurns"], 360)
        self.assertLess(h["fullYaw"], 360)
        # keyboard: focusable, 15 degree steps, Home returns, pitch clamped
        self.assertTrue(h["canvasFocused"])
        self.assertAlmostEqual(h["afterRight"] - h["beforeKeys"], 15.0, delta=0.11)
        self.assertAlmostEqual(h["afterLeft"], h["beforeKeys"], delta=0.11)
        self.assertEqual((h["homeYaw"], h["homePitch"]), ("0.0", "0.0"))
        self.assertAlmostEqual(h["keysPitch"], 60.2, delta=0.1)
        self.assertTrue(h["arrowPrevented"])
        # Escape still closes the panel and returns focus to the label
        self.assertEqual(h["escapeSelected"], "")
        self.assertTrue(h["escapeFocus"])
        # touch input turns the core too (a finger dragged left turns it back)
        self.assertAlmostEqual(h["touchTurned"], -80 * 0.0085 * 180 / 3.141592653589793, delta=0.6)
        self.assertEqual(h["touchSelected"], "")
        self.assertIn(9, h["captured"])
        self.assertEqual(h["clickAfterTouch"], "observatory")
        self.assertEqual(h["hoverBefore"], "observatory")
        self.assertEqual(h["hoverDuringDrag"], "")
        for ending in ("lostpointercapture", "pointercancel"):
            # only the 40 px before the pointer was lost turned the core
            self.assertAlmostEqual(h[ending]["turned"], 40 * 0.0085 * 180 / 3.141592653589793,
                                   delta=0.6, msg=ending)
            self.assertEqual(h[ending]["drag"], "idle", ending)
            self.assertEqual(h[ending]["selected"], "", ending)
        # resizing keeps the orientation
        self.assertNotEqual(h["sizeBefore"], h["sizeAfter"])
        self.assertEqual(h["yawBeforeResize"], h["yawAfterResize"])
        self.assertNotEqual(h["yawBeforeResize"], "0.0")
        self.assertEqual(h["pitchBeforeResize"], h["pitchAfterResize"])
        # still: only input draws; nothing runs on its own
        self.assertEqual(h["idleFrames"], 0)
        self.assertEqual(body["data-loop"], "still")
        self.assertNotIn("data-error", body)
        self.assert_isolated()

    @unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
    def test_inertia_breath_and_paused_stillness_in_motion(self):
        harness, body = self.chrome("state=calm", MOTION_SCRIPT)
        h = harness
        # the breath rises and falls in Calm, on its own 8 s period
        self.assertEqual(h["calmPeriod"], "8.00")
        self.assertGreater(max(h["breaths"]) - min(h["breaths"]), 0.01, h["breaths"])
        self.assertLessEqual(max(h["breaths"]), 1.0)
        # the band travels outward through the rings and comes and goes with the breath
        self.assertGreater(max(h["waves"]), 0.05, h["waves"])
        self.assertLessEqual(max(h["waves"]), 1.1)
        self.assertGreater(len(set(h["radii"])), 4, h["radii"])
        # a released fling coasts on, then comes to rest
        self.assertEqual(h["afterRelease"], "coasting")
        self.assertGreater(h["coastedBy"], 3.0)
        # capped at 6 rad/s: about 107 degrees of coast, plus up to about 30 from slow software
        # frames (0.05 s steps) and the last drag segment; uncapped, this fling coasts ~180
        self.assertLess(h["coastedBy"], 140.0)
        self.assertAlmostEqual(h["flungPitch"], 60.2, delta=0.1)  # drawn pitch settles on the limit
        # the ambient spin waits while the core is held, and resumes after
        self.assertEqual(h["spinWhileHeld"][0], h["spinWhileHeld"][1])
        self.assertGreater(float(h["spinAfter"]), float(h["spinWhileHeld"][1]))
        # Paused in the middle of a coast: the coast ends, and a key turns exactly 15 degrees
        self.assertEqual(h["pausedMidCoast"]["drag"], "idle")
        self.assertEqual(h["pausedMidCoast"]["dragAfterKey"], "idle")
        self.assertAlmostEqual(h["pausedMidCoast"]["afterKey"] - h["pausedMidCoast"]["turns"],
                               15.0, delta=0.11)
        self.assertEqual(h["settled"], "idle")
        # each state has its own breath
        self.assertEqual(h["periods"], {"focused": "5.00", "review": "6.50", "alert": "4.40"})
        self.assertEqual(h["alertDepth"], "1.30")
        # Focused draws the rings into line and lights the glyphs; the others leave them
        self.assertGreater(float(h["aligns"]["focused"]), 0.95)
        self.assertAlmostEqual(float(h["aligns"]["review"]), 0.3, delta=0.03)
        self.assertLess(float(h["aligns"]["alert"]), 0.03)
        self.assertGreater(float(h["glyphs"]["focused"]), 1.3)
        # Paused: no loop, no breath, no coast, no frames on its own
        self.assertEqual(h["paused"]["loop"], "still")
        self.assertEqual(h["paused"]["breath"], "0.000")
        self.assertEqual(h["paused"]["wave"], "0.000")
        self.assertEqual(h["pauseClock"][0], h["pauseClock"][1])  # entering Paused moves nothing
        self.assertEqual(h["paused"]["framesGained"], 0)
        self.assertEqual(h["paused"]["dragAfter"], "idle")
        self.assertGreater(abs(h["paused"]["turned"]), 1.0)  # a direct turn still works
        self.assertEqual(h["paused"]["turnFrames"], h["paused"]["turnInputs"])
        # a direct turn moves only the orientation: rings, sparks and band stay where they are
        self.assertEqual(h["paused"]["clockBefore"], h["paused"]["clockAfter"])
        self.assertNotIn("data-error", body)
        self.assert_isolated()


    @unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
    def test_a_far_future_clock_stays_bounded_and_draws(self):
        # about 32 years of scene time: accumulators wrapped, nothing overflowed or failed
        _, body = self.chrome("state=alert&t=1000000000&motion=still")
        self.assertEqual(body["data-ready"], "true")
        self.assertNotIn("data-error", body)
        self.assertLess(abs(float(body["data-spin"])), 7200.0)      # 20 turns
        self.assertGreaterEqual(float(body["data-radius"]), 0.08)
        self.assertLessEqual(float(body["data-radius"]), 1.5)
        self.assertLessEqual(float(body["data-breath"]), 1.3)
        self.assertEqual(body["data-time"], "1000000000.000")

    @unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
    def test_long_session_resizes_cycles_and_context_restore_stay_stable(self):
        harness, body = self.chrome("state=calm&t=1000000000", STABILITY_SCRIPT, size="720,460")
        h = harness
        # render targets: rebuilt on every size or pixel-ratio change, never leaked
        self.assertGreaterEqual(h["builds"], 20)
        self.assertEqual(h["liveAfterResizes"], h["liveBefore"], h)
        self.assertEqual(h["sizeAtDpr2"], [1440, h["sizeAtDpr2"][1]])   # 720 CSS px at 2x
        self.assertEqual(h["sizeAtDpr1"][0], 720)
        # repeated state, motion, drag, hover and selection cycles add nothing that grows
        self.assertEqual(h["listenersAdded"], 0)
        self.assertLessEqual(h["rafMaxPending"], 1)                     # never two loops
        self.assertEqual(h["glErrors"], [])
        self.assertEqual(h["liveAfterCycles"], h["liveBefore"])
        self.assertEqual(h["labels"], 4)
        self.assertEqual(h["loopAfterCycles"], "running")
        self.assertLess(abs(h["spin"]), 7200.0)
        self.assertGreater(h["spinAdvanced"], 0)                       # still turning, far in the future
        self.assertGreater(h["lumAfterCycles"], 8)                      # the scene is there
        # a lost context stops the loop; a restored one is rebuilt and draws again
        self.assertEqual(h["lost"]["gl"], "lost")
        self.assertEqual(h["lost"]["framesWhileLost"], 0)
        self.assertEqual(h["restored"]["gl"], "webgl2")
        self.assertEqual(h["restored"]["count"], "1")
        self.assertGreater(h["restored"]["framesAfter"], 5)
        self.assertGreater(h["restored"]["lum"], 8)
        self.assertEqual(h["restored"]["yaw"], h["lost"]["yaw"])         # same orientation
        self.assertEqual(h["restored"]["glError"], 0)
        self.assertNotIn("data-error", body)
        self.assert_isolated()


COMMON = r"""
  const out = { captured: [], released: [] };
  const held = new Set();
  const realSet = Element.prototype.setPointerCapture, realRelease = Element.prototype.releasePointerCapture;
  Element.prototype.setPointerCapture = function (id) { out.captured.push(id); held.add(id); try { realSet.call(this, id); } catch (_) {} };
  Element.prototype.hasPointerCapture = function (id) { return held.has(id); };
  Element.prototype.releasePointerCapture = function (id) { out.released.push(id); held.delete(id); try { realRelease.call(this, id); } catch (_) {} };
  const b = document.body, c = document.getElementById("scene");
  const num = (k) => Number(b.dataset[k]);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const until = async (f, n) => { for (let i = 0; i < (n || 500); i++) { if (f()) return true; await sleep(20); } return false; };
  const pe = (type, x, y, touch) => c.dispatchEvent(new PointerEvent(type, { pointerId: touch ? 9 : 7, pointerType: touch ? "touch" : "mouse",
    isPrimary: true, button: 0, buttons: type === "pointerup" ? 0 : 1, clientX: x, clientY: y, bubbles: true, cancelable: true }));
  const click = (x, y) => c.dispatchEvent(new MouseEvent("click", { clientX: x, clientY: y, bubbles: true, cancelable: true }));
  const drawn = async (before) => until(() => num("frames") > before);
  async function drag(x, y, dx, dy, steps, gap) {
    pe("pointerdown", x, y);
    for (let i = 1; i <= steps; i++) {
      const f = num("frames");
      pe("pointermove", x + (dx * i) / steps, y + (dy * i) / steps);
      if (gap) await sleep(gap); else await drawn(f);
    }
    pe("pointerup", x + dx, y + dy);
    click(x + dx, y + dy); // a browser sends this click after a press and release on one element
  }
  const done = () => { const pre = document.createElement("pre"); pre.id = "harness";
    pre.textContent = JSON.stringify(out); document.body.append(pre);
    new Image().src = "release.gif"; };
  const fail = (why) => { out.timeout = why; done(); };
"""

STILL_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  const sat = document.querySelector('[data-node="observatory"]');
  const sx = Number(sat.dataset.x), sy = Number(sat.dataset.y);
  // click: press and release in place
  let f = num("frames");
  pe("pointerdown", sx, sy); pe("pointerup", sx, sy); click(sx, sy);
  await drawn(f);
  out.clickSelected = b.dataset.selected; out.clickTurns = num("turns");
  // a 3 px wobble is still a click
  f = num("frames");
  pe("pointerdown", sx, sy); pe("pointermove", sx + 3, sy + 1); pe("pointerup", sx + 3, sy + 1); click(sx + 3, sy + 1);
  await drawn(f);
  out.jitterSelected = b.dataset.selected; out.jitterTurns = num("turns");
  // a drag that ends on a satellite turns the core and selects nothing (its click is dropped)
  await drag(sx - 200, sy, 200, 0, 10);
  await until(() => b.dataset.drag === "idle");
  out.dragSelected = b.dataset.selected; out.dragTurns = num("turns"); out.dragState = b.dataset.drag;
  // clamping
  await drag(300, 200, 0, 1000, 5); out.pitchDown = num("pitch");
  await drag(300, 200, 0, -3000, 5); out.pitchUp = num("pitch");
  // full turns
  await drag(100, 200, 800, 0, 8); out.fullTurns = num("turns"); out.fullYaw = num("yaw");
  // keyboard
  c.focus(); out.canvasFocused = document.activeElement === c;
  const key = (k) => { const e = new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true }); c.dispatchEvent(e); return e.defaultPrevented; };
  out.beforeKeys = num("turns");
  f = num("frames"); out.arrowPrevented = key("ArrowRight"); await drawn(f); out.afterRight = num("turns");
  f = num("frames"); key("ArrowLeft"); await drawn(f); out.afterLeft = num("turns");
  f = num("frames"); key("Home"); await drawn(f); out.homeYaw = b.dataset.yaw; out.homePitch = b.dataset.pitch;
  for (let i = 0; i < 6; i++) { f = num("frames"); key("ArrowDown"); await drawn(f); }
  out.keysPitch = num("pitch");
  // Escape closes the panel and returns focus to the label
  f = num("frames"); sat.click(); await drawn(f);
  document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  out.escapeSelected = b.dataset.selected; out.escapeFocus = document.activeElement === sat;
  // hovering a satellite, then dragging from it, clears the hover
  f = num("frames"); pe("pointermove", sx, sy); c.dispatchEvent(new PointerEvent("pointermove", { pointerId: 1, pointerType: "mouse", clientX: sx, clientY: sy, bubbles: true }));
  await drawn(f); out.hoverBefore = b.dataset.hover;
  pe("pointerdown", sx, sy); pe("pointermove", sx + 40, sy); out.hoverDuringDrag = b.dataset.hover;
  f = num("frames"); pe("pointerup", sx + 40, sy); click(sx + 40, sy); await drawn(f);
  // touch: a finger drag turns the core the same way
  const tb = num("turns");
  pe("pointerdown", 300, 200, true);
  for (let i = 1; i <= 5; i++) { f = num("frames"); pe("pointermove", 300 - 16 * i, 200, true); await drawn(f); }
  pe("pointerup", 220, 200, true);
  out.touchTurned = num("turns") - tb; out.touchSelected = b.dataset.selected;
  // a touch drag sends no click, so the next real click must still select
  f = num("frames"); pe("pointerdown", sx, sy); pe("pointerup", sx, sy); click(sx, sy); await drawn(f);
  out.clickAfterTouch = b.dataset.selected;
  f = num("frames"); pe("pointerdown", sx, sy); pe("pointerup", sx, sy); click(sx, sy); await drawn(f);
  // losing the pointer (capture lost, or cancelled) ends the drag where it was
  for (const ending of ["lostpointercapture", "pointercancel"]) {
    const t0 = num("turns");
    pe("pointerdown", 300, 200);
    f = num("frames"); pe("pointermove", 340, 200); await drawn(f);
    c.dispatchEvent(new PointerEvent(ending, { pointerId: 7, pointerType: "mouse", bubbles: true }));
    pe("pointermove", 440, 200); pe("pointerup", 440, 200); click(440, 200);
    f = num("frames"); c.focus(); key("ArrowLeft"); await drawn(f); key("ArrowRight"); await drawn(num("frames"));
    out[ending] = { turned: num("turns") - t0, drag: b.dataset.drag, selected: b.dataset.selected };
  }
  // resize keeps the orientation
  f = num("frames"); c.focus(); key("ArrowRight"); await drawn(f);
  out.sizeBefore = b.dataset.size; out.yawBeforeResize = b.dataset.yaw; out.pitchBeforeResize = b.dataset.pitch;
  f = num("frames"); c.style.height = "70%"; window.dispatchEvent(new Event("resize")); await drawn(f);
  out.sizeAfter = b.dataset.size; out.yawAfterResize = b.dataset.yaw; out.pitchAfterResize = b.dataset.pitch;
  // nothing draws by itself
  f = num("frames"); await sleep(1500); out.idleFrames = num("frames") - f;
  done();
})();"""

MOTION_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  await until(() => num("time") > 0.3);
  out.calmPeriod = b.dataset.period;
  out.breaths = [];
  out.waves = []; out.radii = [];
  for (let i = 0; i < 8; i++) { out.breaths.push(num("breath")); out.waves.push(num("wave")); out.radii.push(b.dataset.radius); await sleep(400); }
  // holding the core pauses its ambient spin; letting go resumes it
  pe("pointerdown", 200, 200);
  let g = num("frames"); pe("pointermove", 240, 200); await drawn(g);
  const heldSpin = b.dataset.spin; await sleep(800);
  out.spinWhileHeld = [heldSpin, b.dataset.spin];
  pe("pointerup", 240, 200); click(240, 200);
  await sleep(800); out.spinAfter = b.dataset.spin;
  await until(() => b.dataset.drag === "idle", 600);
  // a quick fling, released while still moving
  await drag(200, 200, 120, 0, 6, 16);
  await until(() => b.dataset.drag !== "dragging", 50);
  out.afterRelease = b.dataset.drag;
  const released = num("turns");
  await until(() => b.dataset.drag === "idle", 600);
  await sleep(600); // let the drawn orientation settle onto the goal
  out.settled = b.dataset.drag; out.coastedBy = num("turns") - released;
  // pausing in the middle of a coast stops it where it is
  await drag(200, 200, 120, 0, 6, 16);
  await until(() => b.dataset.drag === "coasting", 50);
  document.querySelector('[data-set-state="paused"]').click();
  await until(() => b.dataset.loop === "still");
  out.pausedMidCoast = { drag: b.dataset.drag, turns: num("turns") };
  g = num("frames"); c.focus(); c.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true, cancelable: true }));
  await drawn(g);
  out.pausedMidCoast.afterKey = num("turns"); out.pausedMidCoast.dragAfterKey = b.dataset.drag;
  document.querySelector('[data-set-state="calm"]').click();
  await until(() => b.dataset.loop === "running");
  // a vertical fling coasts into the limit and stops there
  await drag(200, 120, 0, 140, 6, 16);
  await until(() => b.dataset.drag === "idle", 600);
  // let the drawn pitch finish easing onto the goal (software rendering draws slowly)
  // (a pitch past the limit never comes back, so it is still caught)
  await until(() => num("pitch") >= 60.15, 600);
  out.flungPitch = num("pitch");
  // each state's breath
  out.periods = {}; out.aligns = {}; out.glyphs = {};
  for (const s of ["focused", "review", "alert"]) {
    document.querySelector(`[data-set-state="${s}"]`).click();
    await until(() => Math.abs(num("period") - { focused: 5, review: 6.5, alert: 4.4 }[s]) < 0.005, 600);
    out.periods[s] = b.dataset.period; out.aligns[s] = b.dataset.align; out.glyphs[s] = b.dataset.glyph;
    if (s === "alert") out.alertDepth = b.dataset.depth;
  }
  // Paused: the clock stops at the last running frame, not one frame later
  const timeBeforePause = b.dataset.time;
  document.querySelector('[data-set-state="paused"]').click();
  await until(() => b.dataset.loop === "still");
  out.pauseClock = [timeBeforePause, b.dataset.time];
  await sleep(300);
  const p = { loop: b.dataset.loop, breath: b.dataset.breath, wave: b.dataset.wave };
  let f = num("frames"); await sleep(1500); p.framesGained = num("frames") - f;
  const t0 = num("turns"); f = num("frames");
  p.clockBefore = [b.dataset.time, b.dataset.spin, b.dataset.radius];
  let inputs = 0;
  pe("pointerdown", 300, 200);
  for (let i = 1; i <= 4; i++) { const g = num("frames"); pe("pointermove", 300 + 30 * i, 200); inputs += 1; await drawn(g); await sleep(30); }
  pe("pointerup", 420, 200); click(420, 200); inputs += 1;
  await sleep(1200);
  p.turned = num("turns") - t0; p.turnFrames = num("frames") - f; p.turnInputs = inputs;
  p.dragAfter = b.dataset.drag;
  p.clockAfter = [b.dataset.time, b.dataset.spin, b.dataset.radius];
  out.paused = p;
  done();
})();"""


STABILITY_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  const gl = c.getContext("webgl2"); // the study's own context
  const live = { Framebuffer: 0, Texture: 0, Renderbuffer: 0 };
  for (const k of Object.keys(live)) {
    const mk = gl["create" + k].bind(gl), rm = gl["delete" + k].bind(gl);
    gl["create" + k] = (...a) => { live[k]++; return mk(...a); };
    gl["delete" + k] = (o) => { if (o) live[k]--; return rm(o); };
  }
  const snapshot = () => Object.assign({}, live);
  let pending = 0, rafMax = 0; const raf = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = (cb) => { pending++; rafMax = Math.max(rafMax, pending); return raf((t) => { pending--; cb(t); }); };
  let added = 0; const ael = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (...a) { added++; return ael.apply(this, a); };
  const lum = () => { const px = new Uint8Array(4 * 64 * 64);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.readPixels(Math.floor(gl.drawingBufferWidth / 2) - 32, Math.floor(gl.drawingBufferHeight / 2) - 32, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
    let s = 0; for (let i = 0; i < px.length; i += 4) s += (px[i] + px[i + 1] + px[i + 2]) / 3; return s / (64 * 64); };
  const frame = async () => { const f = num("frames"); await drawn(f); };
  await frame();
  out.liveBefore = snapshot();
  // resizes and device-pixel-ratio changes
  let dpr = 1;
  Object.defineProperty(window, "devicePixelRatio", { get: () => dpr, configurable: true });
  for (let i = 0; i < 24; i++) {
    dpr = [1, 1.5, 2, 1.25][i % 4];
    c.style.height = ["100%", "80%", "60%", "90%"][i % 3];
    window.dispatchEvent(new Event("resize")); await frame();
    if (dpr === 2 && !out.sizeAtDpr2) out.sizeAtDpr2 = b.dataset.size.split("x").map(Number);
  }
  dpr = 1; c.style.height = "100%"; window.dispatchEvent(new Event("resize")); await frame(); await frame();
  out.sizeAtDpr1 = b.dataset.size.split("x").map(Number);
  out.liveAfterResizes = snapshot(); out.builds = num("builds");
  // repeated state and motion changes, flings, hover and selection
  const states = ["calm", "focused", "review", "alert", "paused"];
  for (let i = 0; i < 15; i++) {
    document.querySelector(`[data-set-state="${states[i % 5]}"]`).click();
    if (i % 4 === 3) document.getElementById("motion").click();
    await frame();
  }
  if (b.dataset.motion === "still") document.getElementById("motion").click();
  document.querySelector('[data-set-state="calm"]').click();
  await until(() => b.dataset.loop === "running");
  for (let i = 0; i < 6; i++) { await drag(300, 200, i % 2 ? -150 : 180, i % 3 ? 40 : -60, 6, 16); await sleep(150); }
  await until(() => b.dataset.drag === "idle", 600);
  for (const id of ["observatory", "memory", "rhythm", "vault", "observatory"]) {
    const lab = document.querySelector(`[data-node="${id}"]`);
    c.dispatchEvent(new PointerEvent("pointermove", { pointerId: 1, pointerType: "mouse", clientX: +lab.dataset.x, clientY: +lab.dataset.y, bubbles: true }));
    await frame(); lab.click(); await frame();
  }
  document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  await frame();
  const errs = []; for (let e = gl.getError(), n = 0; e && n < 5; e = gl.getError(), n++) errs.push(e);
  out.glErrors = errs; out.listenersAdded = added; out.rafMaxPending = rafMax;
  out.liveAfterCycles = snapshot(); out.labels = document.querySelectorAll(".node-label").length;
  out.loopAfterCycles = b.dataset.loop; out.spin = num("spin");
  const s0 = num("spin"); await sleep(600); out.spinAdvanced = num("spin") - s0;
  out.lumAfterCycles = lum();
  // context loss and restore
  const ext = gl.getExtension("WEBGL_lose_context");
  ext.loseContext();
  await until(() => b.dataset.gl === "lost");
  const fLost = num("frames"); await sleep(500);
  out.lost = { gl: b.dataset.gl, framesWhileLost: num("frames") - fLost, yaw: b.dataset.yaw };
  ext.restoreContext();
  await until(() => b.dataset.restored === "1");
  const fBack = num("frames");
  await until(() => num("frames") > fBack + 6);
  out.restored = { gl: b.dataset.gl, count: b.dataset.restored, framesAfter: num("frames") - fBack,
    yaw: b.dataset.yaw, glError: gl.getError() };
  out.restored.lum = lum();
  done();
})();"""


if __name__ == "__main__":
    unittest.main()
