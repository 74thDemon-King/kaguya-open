"""The core's rendering upgrade (Milestone 19): what is really rendered, and how it falls back.

Each capability the render study and the interface docs claim is checked here twice: in the
code (the shader stage exists, its inputs are bounded, and the frame actually uses it) and,
when KAGUYA_BROWSER_TESTS=1, in headless Chrome with software WebGL (the pass ran, as the
core reports it on the page's <body>). Shader failures are forced with a stub that runs
before the toolkit, so the fallbacks are exercised rather than assumed.
"""

import json
import re
import unittest

from .test_render_study import BROWSER, COMMON, CORE, StudyServer, block, constant, text


def core():
    return (CORE / "core.js").read_text(encoding="utf-8")


def toolkit():
    return (CORE / "gl.js").read_text(encoding="utf-8")


def obj(name, code=None):
    """A `const NAME = { ... };` table, as Python numbers: {key: number or [numbers]}."""
    body = re.search(rf"const {name} = \{{(.*?)\}};", code or core(), re.S).group(1)
    out = {}
    for k, v in re.findall(r"(\w+):\s*(\[[^\]]*\]|-?[\d.]+)", body):
        out[k] = json.loads(v) if v.startswith("[") else float(v)
    return out


def materials():
    body = re.search(r"const MATERIALS = \{(.*?)\n  \};", core(), re.S).group(1)
    out = {}
    for name, inner in re.findall(r"(\w+): \{([^}]*)\}", body):
        out[name] = {k: (json.loads(v) if v.startswith("[") else float(v))
                     for k, v in re.findall(r"(\w+):\s*(\[[^\]]*\]|-?[\d.]+)", inner)}
    return out


def shader(name):
    m = re.search(rf"const {name} = (.*?)`;", core(), re.S)
    assert m, name
    return m.group(1)


class CapabilityCodeTest(unittest.TestCase):
    """Every technique is in a shader stage that a draw call uses, with bounded inputs."""

    def setUp(self):
        self.code = core()

    def test_procedural_layers_are_explicit_and_removable(self):
        code = self.code
        layers = code[code.index("const LAYERS = [];"):code.index("const LAYER_IDS")]
        for kind in ("circle", "orbit", "lattice", "structure", "accent", "ribbon", "light", "detail"):
            self.assertIn(f'"{kind}"', layers)
        self.assertIn("const shown = (id) => !hidden.has(id);", code)
        # each drawn layer checks shown() before it is drawn
        self.assertGreaterEqual(len(re.findall(r"shown\(", code)), 15)
        self.assertIn("function setLayer(id, on) {", code)
        self.assertIn("if (!LAYER_IDS.includes(id)) return false;", code)
        seals = re.search(r"const SEALS = \[(.*?)\];", code, re.S).group(1)
        rings = re.search(r"const RINGS = \[(.*?)\];", code, re.S).group(1)
        self.assertGreaterEqual(len(re.findall(r"name:", seals)), 10)   # magic circles
        self.assertGreaterEqual(len(re.findall(r"name:", rings)), 10)   # orbital rings
        groups = [int(g) for g in re.findall(r"glyphs: (\d+)", seals + rings) if int(g) > 0]
        self.assertGreaterEqual(len(groups), 10)                           # rune groupings
        planes = set(re.findall(r"\by: (-?[\d.]+)", seals)) | set(re.findall(r"tilt: (-?[\d.]+)", rings))
        self.assertGreaterEqual(len(planes), 12)                           # across depth planes

    def test_noise_displacement_is_deterministic_and_bounded(self):
        code = self.code
        d = obj("DISPLACE")
        self.assertLessEqual(d["max"], 0.06)
        for k in ("lattice", "ribbon"):
            self.assertLessEqual(d[k], d["max"], k)
        self.assertLessEqual(d["lattice"] + d["stir"], 0.05)
        glsl = shader("DISPLACE_GLSL")
        self.assertIn("clamp(n, -1.0, 1.0) * u_disp", glsl)
        self.assertIn("if (u_disp <= 0.0) return p;", glsl)
        self.assertNotIn("random", glsl.lower())             # hashed value noise, no randomness
        self.assertIn("displaced(a_i0.xyz)", shader("VS_LINE"))
        self.assertIn("gl.uniform1f(P.line.u.u_disp, bounded(amount, 0, DISPLACE.max));", code)
        self.assertIn("bounded(DISPLACE.ribbon * (1 + look.stir), 0, DISPLACE.max)", code)
        self.assertIn("displace(latticeDisp(), 1.7);", code)
        # the noise clock is a bounded triangle wave and stops with the scene
        self.assertEqual(constant("NOISE_SPAN"), "1800")
        self.assertIn("const ntime = () => NOISE_SPAN - Math.abs(noiseAcc - NOISE_SPAN);", code)
        self.assertIn("noiseAcc = (noiseAcc + dt * (1 + 1.5 * look.stir)) % (2 * NOISE_SPAN);", code)
        self.assertIn("runeAcc = (runeAcc + dt) % RUNE_WRAP;", code)
        self.assertNotRegex(code, r"(noiseAcc|runeAcc) \+=")
        # the CPU-side randomness is the seeded generator only
        self.assertNotIn("Math.random", code + toolkit())

    def test_instancing_is_built_once_and_capped(self):
        code = self.code
        gpu = block(code, "function createGPU() {")
        self.assertIn("c.glyphMesh = mesh(gl, { a_pos: [glyphBase, 3] }, null, { a_i0: [i0, 4], a_i1: [i1, 4], a_i2: [i2, 4] });", gpu)
        self.assertIn("STUD.idx, { a_i0: [st.studs.flat(), 4] }", gpu)
        self.assertIn("gl.drawArraysInstanced(", toolkit())
        self.assertIn("gl.drawElementsInstanced(", toolkit())
        # every mesh and texture is made in createGPU (or the targets), never while drawing
        # ... except the items' orbits, rebuilt (the old mesh freed first) only when the items change
        outside = code.replace(gpu, "").replace("if (!contextLost) { orbits.free(); orbits = lineMesh(orbitSegments()); }", "")
        for helper in ("function lineMesh(segments) {", "function spriteMesh("):
            outside = outside.replace(block(outside, helper), "")
        self.assertNotRegex(outside, r"[^.\w](mesh|dataTexture)\(gl|= (lineMesh|spriteMesh)\(")
        render = block(code, "function render(") if "\n    function render(" in code else ""
        for made in ("createBuffer", "createVertexArray", "createTexture", "new Float32Array", "new Uint8Array"):
            self.assertNotIn(made, render, made)
        caps = [int(x) for x in re.findall(r"\d+", constant("MAX_GLYPHS"))]
        self.assertTrue(caps and caps[0] <= 400)
        self.assertIn("c.glyphs = c.glyphs.slice(0, Math.max(0, glyphRoom));", code)
        self.assertIn("st.studs = st.studs.slice(0, Math.max(0, studRoom));", code)
        # the glyph program draws instanced runes; if it fails, the same runes as plain lines
        self.assertIn("else if (c.glyphs.length) c.glyphLines = lineMesh(glyphSegments(c.spec));", gpu)

    def test_materials_are_physically_bounded(self):
        mats = materials()
        self.assertEqual(set(mats), {"lattice", "ribbon", "structure", "accent"})
        for name, m in mats.items():
            self.assertEqual(set(m), {"base", "metallic", "roughness", "emissive", "opacity"}, name)
            self.assertTrue(all(0 <= x <= 1 for x in m["base"]), name)
            self.assertTrue(0 <= m["metallic"] <= 1 and 0.04 <= m["roughness"] <= 1, name)
            self.assertTrue(0 <= m["opacity"] <= 1 and 0 <= m["emissive"] <= 4, name)
        self.assertLess(mats["ribbon"]["opacity"], 0.5)                       # translucent
        self.assertLess(max(mats["structure"]["base"]), 0.4)                  # dark structure
        a = mats["accent"]["base"]
        self.assertGreater(a[0], 3 * max(a[1], a[2]))                         # vermilion
        self.assertEqual(mats["accent"]["emissive"], 0)                       # glows only by state
        self.assertIn("MATERIALS[k] = checkedMaterial(MATERIALS[k], MATERIALS[k]);", self.code)
        fs = shader("FS_SOLID")
        for term in ("float ggx(", "float smith(", "fr2 * fr2 * fr", "u_base[m]", "u_mat[m].x", "u_mat[m].y", "u_mat[m].z", "u_mat[m].w"):
            self.assertIn(term, fs, term)

    def test_normal_and_roughness_maps_are_procedural(self):
        code, kit = self.code, toolkit()
        self.assertIn("function surfaceMaps(w, h, height, rough, relief)", kit)
        self.assertIn("function dataTexture(gl, w, h, bytes)", kit)
        self.assertIn("const MAPS = surfaceMaps(MAP_W, MAP_H, engraving,", code)
        self.assertIn("normalMap = dataTexture(gl, MAP_W, MAP_H, MAPS.normal); roughMap = dataTexture(gl, MAP_W, MAP_H, MAPS.rough);", code)
        fs = shader("FS_SOLID")
        self.assertIn("u_normalMap", fs)
        self.assertIn("u_roughMap", fs)
        # bytes made here, never an image
        for banned in ("new Image", "texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA,", ".png", ".jpg", "url("):
            self.assertNotIn(banned, code + kit, banned)

    def test_shadow_mapping_is_real_and_bounded(self):
        code = self.code
        tiers = re.search(r"const QUALITY = \{(.*?)\n  \};", code, re.S).group(1)
        sizes = [int(x) for x in re.findall(r"shadow: (\d+)", tiers)]
        self.assertEqual(sizes, [1024, 512, 0])
        self.assertIn("function depthTarget(size) {", code)
        self.assertIn("gl.DEPTH_COMPONENT", block(code, "function depthTarget(size) {"))
        self.assertIn("TEXTURE_COMPARE_MODE", block(code, "function depthTarget(size) {"))
        self.assertEqual(shader("FS_CAST"), "`void main() {}")
        self.assertIn("gl.polygonOffset(", code)
        fs = shader("FS_SOLID")
        self.assertIn("for (int y = -1; y <= 1; y++)", fs)                     # 3x3 PCF
        self.assertIn("texture(u_shadowMap, vec3(c.xy, c.z - bias))", fs)
        self.assertIn("vis = texture(u_shadowMap,", shader("FS_VOLUME"))       # shafts through the bands
        self.assertIn("shadow: !!(RT && RT.shadow && P.cast && solid),", code)

    def test_shader_stages_fall_back_readably(self):
        code = self.code
        self.assertIn("function tryProgram(vs, fs, name) {", code)
        self.assertIn('status.dataset.shaders = shaderFailures.length ? `fallback: ${shaderFailures.join(" ")}` : "ok";', code)
        create = block(code, "const createPrograms = () => {")
        self.assertEqual(len(re.findall(r": tryProgram\(", create)), 7)
        # a required shader that fails makes create() return null: the page shows its fallback
        self.assertIn('status.dataset.gl = "failed";', code)
        # every optional pass is guarded by its program
        for guard in ("P.glyph", "P.ribbon", "P.solid", "P.cast", "P.gbuf", "P.ssao", "P.volume"):
            self.assertGreaterEqual(code.count(guard), 2, guard)
        # uniforms reach shaders through bounded() or fixed constants
        self.assertIn("function bounded(x, lo, hi) {", code)
        for k in ("u_family", "u_disp", "u_accentEmit"):
            self.assertRegex(code, rf"{k}, bounded\(|{k}, [^;]*bounded\(", k)

    def test_volumetric_light_is_marched_with_a_cheap_fallback(self):
        fs = shader("FS_VOLUME")
        self.assertIn("for (int i = 0; i < 32; i++) {", fs)
        self.assertIn("if (i >= u_steps) break;", fs)
        self.assertIn("if (u_steps <= 0) {", fs)                                # analytic chord
        self.assertIn("hg(", fs)
        self.assertIn("pow(max(1.0 + g2 - 2.0 * g * c, 1e-3), 1.5)", fs)
        self.assertIn('gl.uniform1i(u.u_steps, feat.volume === "march" ? Math.min(32, Q.volume) : 0);', self.code)
        beam = obj("BEAM")
        self.assertLessEqual(beam["gain"], 3); self.assertLess(beam["radius"], 1.0)
        self.assertIn("bounded(BEAM.gain * look.beam * (0.85 + 0.15 * br.b), 0, 1.5)", self.code)

    def test_bloom_tone_mapping_and_grading_do_not_clip(self):
        code = self.code
        bloom = obj("BLOOM")
        self.assertGreaterEqual(bloom["cut"], 0.4); self.assertLessEqual(bloom["gain"], 1.5)
        self.assertIn("Math.min(2, Math.max(0.2, Number(bloomOpt.cut)))", code)
        self.assertIn("Math.min(2, Math.max(0, Number(bloomOpt.gain)))", code)
        self.assertIn("u_knee", shader("FS_BRIGHT"))
        tone = shader("TONE_GLSL")
        for term in ("2.51", "0.03", "2.43", "0.59", "0.14"):                  # ACES (Narkowicz) fit
            self.assertIn(term, tone)
        self.assertIn("tone(", shader("FS_COMPOSITE"))
        t = obj("TONE")
        self.assertTrue(0 < t["keep"] <= 1)
        self.assertTrue(all(x < 0.01 for x in t["lift"]))                     # no grey wash
        self.assertTrue(all(0.9 <= x <= 1.05 for x in t["gain"]))
        self.assertIn("c = pow(max(min(c, 1.0), 0.0), vec3(1.0 / 2.2));", shader("FS_COMPOSITE"))

    def test_ambient_occlusion_with_a_local_fallback(self):
        code = self.code
        fs = shader("FS_SSAO")
        self.assertIn("for (int i = 0; i < 12; i++) {", fs)
        self.assertIn("u_kernel", fs)
        self.assertEqual(constant("KERNEL"), "new Float32Array(36)")          # 12 seeded samples
        self.assertIn("v_ao", shader("FS_SOLID"))                              # the local term
        self.assertIn('status.dataset.ao = feat.ao ? `ssao ${Q.ao}` : "local";', code)

    def test_depth_absorption_with_a_linear_fallback(self):
        glsl = shader("ABSORB_GLSL")
        self.assertIn("exp(-u_sigma", glsl)
        self.assertIn("u_absorb", glsl)
        self.assertIn("u_rear", glsl)
        for vs in ("VS_LINE", "VS_GLYPH", "VS_SPRITE", "VS_RIBBON"):
            self.assertIn("absorbAt(", shader(vs), vs)
        a = obj("ABSORB")
        self.assertGreater(a["sigma"][0], a["sigma"][2])                       # red first: navy depth
        self.assertIn("gl.uniform1f(prog.u.u_absorb, Q.absorb ? 1 : 0);", self.code)

    def test_quality_tiers_default_to_full_and_are_validated(self):
        code = self.code
        self.assertEqual(constant("QUALITY_NAMES"), '["full", "reduced", "fallback"]')
        self.assertIn('let tier = QUALITY_NAMES.includes(opts.quality) ? opts.quality : software ? "fallback" : "full", Q = QUALITY[tier];', code)
        # the software check keeps a yes-or-no only: the renderer's name is never reported
        self.assertNotRegex(code, r"dataset\.\w+ = [^;]*UNMASKED_RENDERER")
        self.assertIn("if (!QUALITY_NAMES.includes(name) || name === tier) return false;", code)
        # a software rasterizer draws the scene smaller and scales it up; a GPU draws at full size
        self.assertIn("const SOFTWARE_SCALE = 0.5;", code)
        self.assertIn("const SOFTWARE_PIXELS = 140000;", code)   # a full-window canvas draws no more
        self.assertIn("const rs = software ? Math.min(SOFTWARE_SCALE, Math.sqrt(SOFTWARE_PIXELS / (w * h))) : 1,", code)
        self.assertIn("gl.viewport(0, 0, dst ? dst.w : canvas.width, dst ? dst.h : canvas.height);", code)
        free = block(code, "function setQuality(name) {")
        self.assertIn("freeTargets();", free)

    def test_no_network_storage_process_or_timer_in_the_renderer(self):
        for name, body in (("core.js", core()), ("gl.js", toolkit())):
            for banned in ("fetch(", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon",
                           "localStorage", "sessionStorage", "indexedDB", "document.cookie", "caches.",
                           "http://", "https://", "Worker(", "setTimeout", "setInterval", "Date.now",
                           "performance.now", "importScripts", "postMessage", "navigator.mediaDevices"):
                self.assertNotIn(banned, body, f"{name}: {banned}")
            self.assertEqual(body.count("requestAnimationFrame("), 2 if name == "core.js" else 0, name)

    def test_the_identity_holds(self):
        code = core().lower()
        for word in ("planet", "avatar", "humanoid", "torii", "talisman", "platform"):
            self.assertNotIn(word, code, word)


class CompositionCodeTest(unittest.TestCase):
    """The refinement pass: a larger, deeper core in a quiet background (no diagram rings)."""

    def setUp(self):
        self.code = core()

    def test_the_background_has_no_full_dotted_circles(self):
        code = self.code
        build = code[code.index("const wideSegs = [], farSegs = [[], []];"):code.index("const stars = [];")]
        self.assertNotRegex(build, r"if \(i % \d+ === \d+\) continue;")            # no dashes
        self.assertEqual(build.count("openArc("), 2)                               # the wide ring; the far traces, in one loop
        spans = [float(x) for x in re.findall(r"\w+: \[([\d.]+), [\d.]+\]", constant("FAR_ARC"))]
        self.assertEqual(len(spans), 3)
        self.assertTrue(all(sp <= 0.4 for sp in spans), spans)                      # open arcs, never circles
        brights = [float(x) for x in re.findall(r"\w+: \[[\d.]+, ([\d.]+)\]", constant("FAR_ARC"))]
        self.assertTrue(all(b <= 0.3 for b in brights), brights)
        self.assertIn("const fade = Math.sin(Math.PI * (t0 + t1) / 2);", build)    # fades out at both ends
        # the far traces are smaller than before and well behind the core
        radii = [float(x) for x in re.findall(r"\{ r: ([\d.]+), tilt", build)]
        self.assertTrue(radii and max(radii) <= 4.5, radii)
        # the background is procedural: no texture, image or URL in the space pass
        space = shader("FS_SPACE")
        for banned in ("sampler", "texture(", "url(", "http"):
            self.assertNotIn(banned, space)
        self.assertIn("fbm(", space)
        self.assertIn("darker corners", code)
        self.assertIn("gl.uniform1f(P.space.u.u_detail, Q.maps ? 1 : 0);", code)            # dust skipped in fallback

    def test_the_core_is_framed_larger(self):
        near = float(re.search(r"CAMERA_NEAR = ([\d.]+);", self.code).group(1))
        self.assertTrue(5.5 <= near <= 6.6, near)                                  # was 8.0
        self.assertIn("Math.max(CAMERA_NEAR, fit / (Math.tan(FOV / 2) * aspect))", self.code)
        self.assertIn("Number(opts.fit) : 2.9;", self.code)

    def test_depth_hierarchy_and_open_rings(self):
        code = self.code
        tier = [float(x) for x in re.findall(r"\d: ([\d.]+)", constant("TIER"))]
        self.assertEqual(tier, sorted(tier, reverse=True))
        self.assertLessEqual(tier[2], 0.25)
        specs = re.search(r"const SEALS = \[(.*?)\];", code, re.S).group(1) + re.search(r"const RINGS = \[(.*?)\];", code, re.S).group(1)
        arcs = re.findall(r"name: \"\w+\", arc: ([\d.]+)", specs)
        self.assertGreaterEqual(len(arcs), 5)                                      # not every ring fully lit
        self.assertTrue(all(0.3 <= float(a) <= 0.7 for a in arcs), arcs)
        self.assertIn("k * arcWeight(spec, at)", code)                             # their runes fade with them
        a = obj("ABSORB")
        self.assertGreaterEqual(a["sigma"][0], 0.5)
        self.assertLessEqual(a["rear"], 0.3)

    def test_materials_light_and_grading(self):
        mats, light = materials(), obj("LIGHT")
        self.assertLessEqual(max(mats["structure"]["base"]), 0.2)                  # weightier, darker
        self.assertGreaterEqual(light["intensity"] / light["fillIntensity"], 4)   # shadow separation
        self.assertIn("u_rimCol * rim * rim * rim * ao", shader("FS_SOLID"))      # a cool rim on the bands
        self.assertLessEqual(mats["ribbon"]["opacity"], 0.2)
        bloom = obj("BLOOM")
        self.assertGreaterEqual(bloom["cut"], 0.65)
        self.assertLessEqual(bloom["gain"], 0.8)
        self.assertGreaterEqual(obj("TONE")["keep"], 0.7)                          # hues kept as they brighten
        red = json.loads(re.search(r"EMBER_RED = (\[[^\]]*\])", self.code).group(1))
        self.assertLessEqual(red[1], 0.25 * red[0])                                # deep red-orange, not peach
        self.assertLessEqual(red[2], 0.1 * red[0])
        self.assertIn("bounded(look.alert * (1.0 + 0.5 * br.b) + 0.9 * look.fault, 0, 2)", self.code)


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class RenderingBrowserTest(StudyServer, unittest.TestCase):
    """The passes as software WebGL ran them (headless Chrome, SwiftShader)."""

    def report(self, query, **kw):
        _, body = self.chrome(query, **kw)
        self.assertEqual(body.get("data-gl"), "webgl2", body)
        self.assertEqual(body.get("data-ready"), "true", body)
        self.assertNotIn("data-error", body)
        return body

    def test_each_tier_reports_its_passes(self):
        default = self.report("state=calm&motion=still&t=12")
        self.assertEqual(default["data-quality"], "fallback")                      # SwiftShader: no GPU
        self.assertEqual(default["data-quality-default"], "software")
        full = self.report("state=calm&motion=still&t=12&quality=full")
        self.assertEqual(full["data-quality"], "full")
        self.assertEqual(full["data-quality-default"], "chosen")
        self.assertEqual(full["data-shaders"], "ok")
        self.assertEqual(full["data-shadow"], "1024")
        self.assertIn(full["data-ao"], ("ssao 12", "local"))                     # ssao needs float targets
        if full["data-hdr"] == "float":
            self.assertEqual(full["data-ao"], "ssao 12")
        self.assertEqual(full["data-volume"], "march 28")
        self.assertEqual(full["data-maps"], "normal roughness")
        self.assertEqual(full["data-absorb"], "beer")
        self.assertEqual(full["data-glyphs"], "instanced")
        self.assertEqual(full["data-solid"], "pbr")
        self.assertEqual(full["data-tone"], "aces")
        self.assertEqual(full["data-finite"], "true")
        counts = dict(re.findall(r"([a-z-]+) (\d+)", full["data-layers"]))
        self.assertGreaterEqual(int(counts["orbit"]), 10)
        self.assertGreaterEqual(int(counts["circle"]), 10)
        self.assertGreaterEqual(int(counts["glyph-groups"]), 10)
        self.assertGreaterEqual(int(counts["lattice"]), 3)
        inst = dict(re.findall(r"([a-z]+) (\d+)", full["data-instances"]))
        self.assertTrue(0 < int(inst["glyph"]) <= 400)
        self.assertTrue(0 < int(inst["stud"]) <= 80)

        reduced = self.report("state=calm&motion=still&t=12&quality=reduced")
        self.assertEqual(reduced["data-quality"], "reduced")
        self.assertEqual(reduced["data-shadow"], "512")
        self.assertEqual(reduced["data-ao"], "local")
        self.assertEqual(reduced["data-volume"], "march 10")

        fallback = self.report("state=calm&motion=still&t=12&quality=fallback")
        self.assertEqual(fallback["data-quality"], "fallback")
        self.assertEqual(fallback["data-shadow"], "off")
        self.assertEqual(fallback["data-ao"], "local")
        self.assertEqual(fallback["data-volume"], "analytic")
        self.assertEqual(fallback["data-maps"], "off")
        self.assertEqual(fallback["data-absorb"], "linear")
        self.assertEqual(fallback["data-layers"], full["data-layers"])          # same geometry

        bad = self.report("state=calm&motion=still&t=12&quality=ultra&hide=nothing,beam")
        self.assertEqual(bad["data-quality"], "fallback")                         # unknown tier: the default
        self.assertEqual(bad["data-hidden"], "beam")                              # unknown layer ignored
        self.assertEqual(bad["data-volume"], "off")
        # bloom's controls are clamped: brightness cut at least 0.2, gain at most 2
        cut, gain, _ = self.report("state=calm&motion=still&quality=full&bloom=9&cut=-4")["data-bloom"].split()
        if full["data-hdr"] == "float":
            self.assertEqual(cut, "0.20")
        self.assertLessEqual(float(gain), 2.0)
        self.assertGreater(float(gain), float(full["data-bloom"].split()[1]))
        self.assert_isolated()

    def test_a_failing_optional_shader_falls_back_and_a_required_one_shows_the_page_fallback(self):
        h, body = self.chrome("state=calm&quality=full&motion=still&t=12&fail=u_strokes", FAIL_SCRIPT, before=FAIL_STUB)
        self.assertEqual(body["data-shaders"], "fallback: glyph")
        self.assertEqual(body["data-glyphs"], "lines")
        self.assertIn("stubbed", body["data-shader-error"])
        self.assertEqual(body["data-ready"], "true")
        self.assertGreater(h["lum"], 3)
        self.assertGreaterEqual(h["failed"], 1)
        self.assertTrue(h["deletedAtLeastFailed"], h)                             # failed ones deleted

        h, body = self.chrome("state=calm&quality=full&motion=still&t=12&fail=sampler2DShadow", FAIL_SCRIPT, before=FAIL_STUB)
        self.assertEqual(body["data-shaders"], "fallback: solid volume")
        self.assertEqual(body["data-solid"], "off")
        self.assertEqual(body["data-shadow"], "off")
        self.assertEqual(body["data-volume"], "off")
        self.assertEqual(body["data-glyphs"], "instanced")
        self.assertGreater(h["lum"], 3)

        h, body = self.chrome("state=calm&motion=still&fail=void%20main", FAIL_SCRIPT, before=FAIL_STUB)
        self.assertEqual(body["data-gl"], "failed")
        self.assertIn("stubbed", body["data-error"])
        self.assertFalse(h["fallbackHidden"])                                      # readable fallback
        self.assert_isolated()

    def test_still_frames_are_deterministic_and_never_clip_to_white(self):
        a, _ = self.chrome("state=calm&quality=full&motion=still&t=12", PIXEL_SCRIPT)
        b, _ = self.chrome("state=calm&quality=full&motion=still&t=12", PIXEL_SCRIPT)
        c, _ = self.chrome("state=calm&quality=full&motion=still&t=31", PIXEL_SCRIPT)
        self.assertEqual(a["hash"], b["hash"])                                     # same time, same pixels
        self.assertNotEqual(a["hash"], c["hash"])                                  # the noise moves with time
        for h in (a, c):
            self.assertLess(h["white"], 0.003, h)                                 # no white overexposure
            self.assertGreater(h["mean"], 2, h)
        alert, _ = self.chrome("state=alert&quality=full&motion=still&t=12", PIXEL_SCRIPT)
        self.assertLess(alert["white"], 0.003, alert)
        self.assertLess(a["warm"], 0.0001)                                        # Calm: no vermilion lit
        self.assertGreater(alert["warm"], 0.0005)                                 # Alert's accents and current

    def test_states_drive_the_new_layers_and_still_stops_shader_time(self):
        h, _ = self.chrome("state=calm&motion=still&t=12", STATES_SCRIPT)
        s = h["states"]
        self.assertEqual(float(s["focused"]["family"]), 1.0)                       # one family lifted
        for name in ("calm", "review", "alert", "paused", "listening", "speaking", "error"):
            self.assertEqual(float(s[name]["family"]), 0.0, name)
        self.assertEqual(float(s["thinking"]["stir"]), 1.0)                        # displacement stirred
        self.assertGreater(float(s["thinking"]["disp"]), float(s["calm"]["disp"]))
        self.assertLessEqual(float(s["thinking"]["disp"]), 0.05)   # stronger, still small
        warm, alert, mark = map(float, s["alert"]["accent"].split())
        self.assertGreater(alert, 0.5)
        self.assertGreater(float(s["review"]["accent"].split()[2]), 0.5)          # gold proposal
        self.assertLess(float(s["paused"]["beam"]), float(s["calm"]["beam"]))
        self.assertGreater(float(s["listening"]["receive"]), 0.5)
        self.assertGreater(float(s["confirming"]["confirm"]), 0.5)
        self.assertGreater(float(s["error"]["fault"]), 0.5)
        for name, snap in s.items():
            self.assertEqual(snap["finite"], "true", name)
        # still: no frame advances the shader clocks
        self.assertEqual(h["stillClocks"][0], h["stillClocks"][1])
        self.assertEqual(h["pausedClocks"][0], h["pausedClocks"][1])
        self.assertNotEqual(h["movingClocks"][0], h["movingClocks"][1])

    def test_reduced_motion_keeps_the_scene_still(self):
        h, body = self.chrome("state=thinking", CLOCK_SCRIPT, reduced=True)
        self.assertEqual(body["data-loop"], "still")
        self.assertEqual(h["clocks"][0], h["clocks"][1])
        self.assertEqual(body["data-solid"], "pbr")                                # same geometry and passes

    def test_quality_and_layer_changes_leak_nothing_and_survive_context_loss(self):
        h, body = self.chrome("state=calm&quality=full", CYCLE_SCRIPT)
        self.assertEqual(h["live"]["after"], h["live"]["before"], h["live"])     # no GPU growth
        self.assertEqual(h["qualities"], ["reduced", "fallback", "full", "reduced", "full"])
        self.assertEqual(h["pressed"], "full")
        self.assertEqual(h["rafMax"], 1)
        self.assertEqual(h["listeners"], 0)
        self.assertEqual(h["glErrors"], [])
        self.assertEqual(h["restored"]["gl"], "webgl2")
        self.assertEqual(h["restored"]["shaders"], "ok")
        self.assertEqual(h["restored"]["solid"], "pbr")
        self.assertGreater(h["restored"]["lum"], 3)
        self.assertEqual(body["data-finite"], "true")

    def test_the_core_fills_the_frame_in_a_quiet_dark_background(self):
        for size in ("1280,800", "1440,900", "1000,760", "600,800"):
            with self.subTest(size=size):
                h, _ = self.chrome("state=calm&quality=full&motion=still&t=12", FRAME_SCRIPT, size=size)
                self.assertGreater(h["coreHeight"], 0.6, h)                        # large: of the shorter side
                self.assertLess(h["coreHeight"], 0.97, h)                          # with breathing room
                self.assertLess(abs(h["coreCenter"][0] - 0.5), 0.08, h)
                self.assertLess(h["corners"], 22, h)                               # near-black navy corners (sRGB)
                self.assertLess(h["outerBright"], 0.002, h)                        # no silver rings out there
                self.assertLess(h["white"], 0.003, h)
        h, _ = self.chrome("state=alert&quality=full&motion=still&t=12", FRAME_SCRIPT)
        self.assertGreater(h["deepRed"], 0.0002, h)                                # vermilion, not peach
        self.assertLess(h["deepRed"], 0.05, h)                                     # localized, not a flood


    def test_narrow_screens_still_render_the_core(self):
        h, body = self.chrome("state=focused&quality=full&motion=still&t=12", PIXEL_SCRIPT, size="360,720")
        self.assertEqual(body["data-ready"], "true")
        self.assertGreater(h["mean"], 2)
        self.assertLess(h["white"], 0.003)
        w, _ = map(int, body["data-size"].split("x"))
        self.assertLessEqual(w, 360 * 2)


# --- harness scripts ----------------------------------------------------------------------------

# Runs before the toolkit: any shader whose source contains ?fail= reports a compile failure.
FAIL_STUB = r"""(function () {
  const marker = new URLSearchParams(location.search).get("fail");
  const P = WebGL2RenderingContext.prototype, src = new WeakMap();
  const ss = P.shaderSource, gp = P.getShaderParameter, log = P.getShaderInfoLog, cs = P.createShader, ds = P.deleteShader;
  window.__shaders = { made: 0, deleted: 0, failed: 0 };
  P.createShader = function (t) { window.__shaders.made++; return cs.call(this, t); };
  P.deleteShader = function (s) { if (s) window.__shaders.deleted++; return ds.call(this, s); };
  P.shaderSource = function (s, t) { src.set(s, t); return ss.call(this, s, t); };
  const bad = (s) => !!marker && (src.get(s) || "").includes(marker);
  P.getShaderParameter = function (s, k) {
    if (k === this.COMPILE_STATUS && bad(s)) { window.__shaders.failed++; return false; }
    return gp.call(this, s, k);
  };
  P.getShaderInfoLog = function (s) { return bad(s) ? "stubbed failure" : log.call(this, s); };
})();"""

FAIL_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true" || b.dataset.gl === "failed"))) return fail("ready");
  out.fallbackHidden = document.getElementById("fallback").hidden;
  if (b.dataset.gl !== "failed") {
    await drawn(num("frames") - 1);
    const gl = c.getContext("webgl2");
    const px = new Uint8Array(4 * 64 * 64); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.readPixels(Math.floor(gl.drawingBufferWidth / 2) - 32, Math.floor(gl.drawingBufferHeight / 2) - 32, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
    let s = 0; for (let i = 0; i < px.length; i += 4) s += (px[i] + px[i + 1] + px[i + 2]) / 3; out.lum = s / (64 * 64);
  }
  const sh = window.__shaders;
  // a failed program deletes the shaders it made; working ones keep theirs attached
  out.liveShaders = sh.made - sh.deleted; out.failed = sh.failed;
  out.deletedAtLeastFailed = sh.deleted >= sh.failed;
  done();
})();"""

PIXEL_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  await drawn(num("frames") - 1);
  const gl = c.getContext("webgl2"), w = gl.drawingBufferWidth, h = gl.drawingBufferHeight;
  const px = new Uint8Array(4 * w * h); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, px);
  let hash = 2166136261, white = 0, sum = 0, warm = 0;
  for (let i = 0; i < px.length; i += 4) {
    const r = px[i], g = px[i + 1], bl = px[i + 2];
    hash = Math.imul(hash ^ r ^ (g << 8) ^ (bl << 16), 16777619) >>> 0;
    if (r > 250 && g > 250 && bl > 250) white++;
    if (r > g + 12 && r > bl + 12) warm++; // warmer than the navy and pale blue palette
    sum += (r + g + bl) / 3;
  }
  const n = w * h;
  out.hash = hash; out.white = white / n; out.mean = sum / n; out.warm = warm / n;
  done();
})();"""

STATES_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  const press = (sel) => document.querySelector(sel).click();
  const KEYS = ["family", "beam", "ribbon", "stir", "disp", "accent", "receive", "confirm", "fault", "finite", "ntime", "rtime"];
  const snap = () => { const o = {}; for (const k of KEYS) o[k] = b.dataset[k]; return o; };
  out.states = {};
  const step = async (sel, name) => { const f = num("frames"); press(sel); await drawn(f); out.states[name] = snap(); };
  for (const s of ["calm", "focused", "review", "alert", "paused"]) await step(`[data-set-state="${s}"]`, s);
  await step('[data-set-state="calm"]', "calm");
  for (const s of ["listening", "thinking", "speaking", "confirming", "error"]) {
    await step(`[data-voice-state="${s}"]`, s);
    press('[data-voice-state="idle"]'); await drawn(num("frames"));
  }
  const clocks = () => [b.dataset.ntime, b.dataset.rtime].join(" ");
  // still: the clocks hold across frames and time
  const a = clocks(); await sleep(400); press('[data-set-state="focused"]'); await drawn(num("frames"));
  out.stillClocks = [a, clocks()];
  // motion on, then Paused: everything stops again
  press("#motion"); press('[data-set-state="calm"]');
  await until(() => b.dataset.loop === "running");
  const m0 = clocks(); await sleep(600); out.movingClocks = [m0, clocks()];
  press('[data-set-state="paused"]'); await until(() => b.dataset.loop !== "running"); await sleep(200);
  const p0 = clocks(); await sleep(600); out.pausedClocks = [p0, clocks()];
  done();
})();"""

CLOCK_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  const clocks = () => [b.dataset.ntime, b.dataset.rtime, b.dataset.frames].join(" ");
  const a = clocks(); await sleep(1500); out.clocks = [a, clocks()];
  done();
})();"""

CYCLE_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  const gl = c.getContext("webgl2");
  const live = { Framebuffer: 0, Texture: 0, Renderbuffer: 0, Buffer: 0, VertexArray: 0, Program: 0 };
  for (const k of Object.keys(live)) {
    const mk = gl["create" + k].bind(gl), rm = gl["delete" + k].bind(gl);
    gl["create" + k] = (...a) => { live[k]++; return mk(...a); };
    gl["delete" + k] = (o) => { if (o) live[k]--; return rm(o); };
  }
  let pending = 0, rafMax = 0; const raf = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = (cb) => { pending++; rafMax = Math.max(rafMax, pending); return raf((t) => { pending--; cb(t); }); };
  let added = 0; const ael = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (...a) { added++; return ael.apply(this, a); };
  const frame = async () => { const f = num("frames"); await drawn(f); };
  const press = (sel) => document.querySelector(sel).click();
  await frame();
  const before = Object.assign({}, live);
  out.qualities = [];
  for (const q of ["reduced", "fallback", "full", "reduced", "full"]) {
    press(`[data-quality="${q}"]`); await frame(); await frame(); out.qualities.push(b.dataset.quality);
  }
  for (let i = 0; i < 3; i++) {
    for (const s of ["focused", "alert", "calm"]) { press(`[data-set-state="${s}"]`); await frame(); }
    window.dispatchEvent(new Event("resize")); await frame();
  }
  out.pressed = document.querySelector('[data-quality][aria-pressed="true"]').dataset.quality;
  out.live = { before, after: Object.assign({}, live) };
  const errs = []; for (let e = gl.getError(), n = 0; e && n < 5; e = gl.getError(), n++) errs.push(e);
  out.glErrors = errs; out.rafMax = rafMax; out.listeners = added;
  const ext = gl.getExtension("WEBGL_lose_context");
  ext.loseContext(); await until(() => b.dataset.gl === "lost");
  ext.restoreContext(); await until(() => b.dataset.restored === "1");
  const fb = num("frames"); await until(() => num("frames") > fb + 4);
  const px = new Uint8Array(4 * 64 * 64); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  gl.readPixels(Math.floor(gl.drawingBufferWidth / 2) - 32, Math.floor(gl.drawingBufferHeight / 2) - 32, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
  let s = 0; for (let i = 0; i < px.length; i += 4) s += (px[i] + px[i + 1] + px[i + 2]) / 3;
  out.restored = { gl: b.dataset.gl, shaders: b.dataset.shaders, solid: b.dataset.solid, lum: s / (64 * 64) };
  done();
})();"""


FRAME_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  for (let i = 0; i < 2; i++) await drawn(num("frames"));
  const gl = c.getContext("webgl2"), w = gl.drawingBufferWidth, h = gl.drawingBufferHeight;
  const px = new Uint8Array(4 * w * h); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, px);
  // rows and columns holding the core's light (luminance over 70), ignoring isolated stars
  const rows = new Uint32Array(h), cols = new Uint32Array(w);
  let corners = 0, cornerN = 0, outer = 0, outerN = 0, white = 0, deep = 0;
  const cw = Math.floor(w * 0.12), ch = Math.floor(h * 0.12), R = Math.min(w, h) * 0.48;
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const i = 4 * (y * w + x), r = px[i], g = px[i + 1], bl = px[i + 2], l = (r + g + bl) / 3;
    if (l > 70) { rows[y]++; cols[x]++; }
    if ((x < cw || x >= w - cw) && (y < ch || y >= h - ch)) { corners += l; cornerN++; }
    const dx = x - w / 2, dy = y - h / 2;
    if (dx * dx + dy * dy > R * R * 1.21) { outerN++; if (l > 90 && Math.abs(r - bl) < 40) outer++; }
    if (r > 250 && g > 250 && bl > 250) white++;
    if (r > 120 && g < 0.58 * r && bl < 0.48 * r) deep++; // bright, saturated red-orange
  }
  const span = (a, n) => { let lo = -1, hi = -1; for (let k = 0; k < n; k++) if (a[k] >= 3) { if (lo < 0) lo = k; hi = k; } return [lo, hi]; };
  const [y0, y1] = span(rows, h), [x0, x1] = span(cols, w);
  // the core's larger extent, as a share of the view's shorter side
  out.coreHeight = Math.max(y1 - y0, x1 - x0) / Math.min(w, h); out.coreCenter = [(x0 + x1) / 2 / w, (y0 + y1) / 2 / h];
  out.corners = corners / cornerN; out.outerBright = outerN ? outer / outerN : 0;
  out.white = white / (w * h); out.deepRed = deep / (w * h);
  done();
})();"""

if __name__ == "__main__":
    unittest.main()
