"""Core-first presence (Milestone 17): the render study's core is Kaguya's primary presence.

It shows the presence states (views.presence) and the voice session's states, from validated
presentation events only, through one hook ("kaguya:voice"). The event contract it accepts
mirrors kaguya/voice.py and kaguya/voice_profile.py exactly. Every event here is synthetic:
there is no microphone, speaker or voice provider. The static tests always run; the browser
tests run in headless Chrome when KAGUYA_BROWSER_TESTS=1.
"""

import json
import math
import re
import unittest

from kaguya import views
from kaguya import voice
from kaguya import voice_profile as vp

from .test_render_study import BROWSER, COMMON, STUDY, StudyServer, block, constant, own, states, text

PRESENCE = ("calm", "focused", "review", "alert", "paused")
VOICE_LOOKS = ("listening", "thinking", "speaking", "confirming", "error")
EXTRAS = ("receive", "inward", "converge", "speak", "confirm", "fault", "stir", "execute")
ROLE = {"listening": {"receive", "inward"}, "thinking": {"inward", "converge", "stir"}, "speaking": {"speak"},
        "confirming": {"confirm"}, "error": {"fault"}, "executing": {"execute"}}


def js_list(name):
    """A `const NAME = [...]` list of strings from study.js."""
    block = re.search(rf"const {name} = \[(.*?)\];", text("study.js"), re.S).group(1)
    return re.findall(r'"([^"]*)"', block)


def full_states():
    """STATES with every key, as study.js builds it (EXTRA filled in)."""
    out = {}
    for name, v in states().items():
        out[name] = dict({k: 0.0 for k in EXTRAS}, **v)
    return out


class ContractMirrorTest(unittest.TestCase):
    """The core accepts exactly the voice session's presentation contract, nothing more."""

    def test_the_lists_equal_the_python_contract(self):
        self.assertEqual(js_list("VOICE_STATES"), list(voice.STATES))
        self.assertEqual(js_list("VOICE_KEYS"), list(voice.EVENT_KEYS))
        self.assertEqual(js_list("VOICE_PHASES"), list(voice.PHASES))
        reasons = js_list("VOICE_REASONS")
        self.assertEqual(len(reasons), len(set(reasons)))
        self.assertEqual(set(reasons), set(voice.REASONS))
        self.assertEqual(js_list("VOICE_PROFILES"), list(vp.PROFILES))
        self.assertEqual(js_list("VOICE_ACCENTS"), [vp.ALERT_EMPHASIS])
        self.assertEqual(js_list("MARK_KINDS"), list(voice.MARK_KINDS))
        self.assertEqual(js_list("VISEMES"), list(voice.VISEMES))
        self.assertEqual(js_list("PRESENCE_STATES"), list(views.PRESENCE))
        block = re.search(r"const VOICE_BEHAVIORS = \{(.*?)\};", text("study.js"), re.S).group(1)
        behaviors = {k: [a, b] for k, a, b in re.findall(r'(\w+): \["(\w+)", "(\w+)"\]', block)}
        self.assertEqual(behaviors, {k: [b.name, b.motion] for k, b in vp.BEHAVIORS.items()})
        limits = re.search(r"const MAX_MARKS = (\d+), MAX_SPEAK_SECONDS = (\d+);", text("study.js")).groups()
        self.assertEqual(tuple(map(int, limits)), (voice.MAX_MARKS, int(voice.MAX_SPEAK_SECONDS)))

    def test_one_state_system(self):
        # presence states from views.presence, voice states from the voice session; the
        # study's own looks are exactly those, with idle meaning "show the presence state"
        self.assertEqual(js_list("VOICE_LOOKS"), list(VOICE_LOOKS))
        self.assertEqual(set(VOICE_LOOKS) | {"idle", "paused"}, set(voice.STATES))
        self.assertEqual(set(states()), set(PRESENCE) | set(VOICE_LOOKS) | {"executing"})   # the page's, around a real action
        code = text("study.js")
        visual = block(code, "function visual() {")
        self.assertIn('if (ui.state === "paused" || voice.state === "paused") return "paused";', visual)
        self.assertIn("return VOICE_LOOKS.includes(voice.state) ? voice.state : ui.state;", visual)
        self.assertIn("function moving() { return visual() !== \"paused\" && !ui.still && !voice.held; }", code)
        # the start state is a presence state only; voice states come from events
        self.assertIn('state: PRESENCE_STATES.includes(opts.state) ? opts.state : "calm",', code)
        self.assertIn("if (!PRESENCE_STATES.includes(name)) return false;", block(code, "function setPresence(name, endVoice) {"))

    def test_the_correlation_id_is_the_voice_sessions_shape(self):
        pattern = re.search(r"const CORRELATION = /(.*?)/;", text("study.js")).group(1)
        self.assertEqual(pattern, r"^(?:[0-9a-f]{12})?$")
        self.assertRegex(voice.uuid.uuid4().hex[:12], pattern)


class StateTableTest(unittest.TestCase):
    def setUp(self):
        self.s = full_states()

    def test_every_state_has_every_key_with_a_bounded_value(self):
        keys = set(self.s["calm"])
        for name, v in self.s.items():
            self.assertEqual(set(v), keys, name)
            for k, x in v.items():
                self.assertTrue(math.isfinite(x), (name, k))
            self.assertGreaterEqual(v["period"], 4.0, name)       # no state flashes
            self.assertLessEqual(v["depth"], 1.3, name)
            self.assertLessEqual(v["coreI"], 1.25, name)          # brightness stays controlled
            self.assertLessEqual(v["bloom"], 0.65, name)          # no excessive bloom
            for k in EXTRAS:
                self.assertTrue(0.0 <= v[k] <= 1.0, (name, k))
            # Milestone 19: the lifted orbital family, the light beam and the ribbons stay gentle
            self.assertTrue(0.0 <= v["family"] <= 1.0, name)
            self.assertTrue(0.5 <= v["beam"] <= 1.15, name)
            self.assertTrue(0.5 <= v["ribbon"] <= 1.2, name)
        code = text("study.js")
        self.assertIn("for (const name of Object.keys(STATES)) STATES[name] = Object.assign({}, EXTRA, STATES[name]);", code)
        self.assertEqual(set(re.findall(r"(\w+): 0", constant("EXTRA"))), set(EXTRAS))

    def test_each_voice_state_has_its_own_role_and_presence_states_have_none(self):
        for name in PRESENCE:
            self.assertEqual({k for k in EXTRAS if self.s[name][k]}, set(), name)
        for name, role in ROLE.items():
            self.assertEqual({k for k in EXTRAS if self.s[name][k]}, role, name)

    def test_the_meanings_hold(self):
        s = self.s
        self.assertEqual(s["paused"]["depth"], 0); self.assertEqual(s["paused"]["spin"], 0)
        self.assertEqual(s["paused"]["orbit"], 0)
        # Confirming is stable and attentive: a shallow breath, slow turn, no vermilion
        self.assertLessEqual(s["confirming"]["depth"], 0.3)
        self.assertLessEqual(s["confirming"]["spin"], s["calm"]["spin"])
        self.assertEqual(s["confirming"]["warm"], 0); self.assertEqual(s["confirming"]["alert"], 0)
        # Error is muted, with no alarm loop: shallow, slow, desaturated, not the alert current
        self.assertLessEqual(s["error"]["depth"], 0.3)
        self.assertLess(s["error"]["sat"], 1.0)
        self.assertLess(s["error"]["coreI"], s["calm"]["coreI"])
        self.assertEqual(s["error"]["alert"], 0)
        # Thinking is more structured: the rings align and glyphs brighten, no faster than Alert
        self.assertGreater(s["thinking"]["align"], s["calm"]["align"])
        self.assertGreaterEqual(s["thinking"]["period"], s["alert"]["period"])
        # Alert keeps the strongest breath and the only vermilion current
        self.assertEqual(s["alert"]["depth"], max(v["depth"] for v in s.values()))
        self.assertEqual([n for n, v in s.items() if v["alert"]], ["alert"])
        # Calm is the slowest breath
        self.assertEqual(s["calm"]["period"], max(v["period"] for v in s.values()))

    def test_voice_effects_are_small_and_bounded(self):
        code = text("study.js")
        rhythm, decay, rate, voiced = (float(x) for x in re.findall(
            r"RHYTHM = ([\d.]+), WORD_DECAY = ([\d.]+), ENVELOPE_RATE = ([\d.]+), VOICED = ([\d.]+)", code)[0])
        self.assertGreaterEqual(rhythm, 0.5)       # a calm rhythm, not a flicker
        self.assertLessEqual(voiced, 0.3)          # the envelope lifts the core's light by at most 30 %
        self.assertGreater(decay, 0.1)
        self.assertLessEqual(rate, 12)             # followed smoothly
        self.assertIn("const gather = 1 - 0.06 * look.converge;", code)
        self.assertIn("const voiced = 1 + VOICED * look.speak * speech.env;", code)
        # the envelope reaches only the seals, axis, inner lattice and nucleus; never labels or orbits
        self.assertEqual(code.count("* voiced"), 7)
        for use in re.findall(r"[^\n]*\* voiced[^\n]*", code):
            self.assertRegex(use, r"GRP\.AXIS|GRP\.INNER|GRP\.SEAL|ATTR\.a_i1, (1\.5|0\.10) \* voiced", use)
        # the envelope is 0 unless speaking with motion allowed
        env = block(code, "function envelope(dt) {")
        self.assertIn("if (voice.speaking && moving()) {", env)
        self.assertIn("speech.env += (want - speech.env) * (moving() ? 1 - Math.exp(-dt * ENVELOPE_RATE) : 1);", env)

    def test_confirming_is_not_drawn_like_a_completed_action(self):
        code = text("study.js")
        # waiting: a steady pale-gold frame (kind 4, no breath, no twinkle); done: no frame,
        # the presence state again, and a different caption
        self.assertIn("gl.vertexAttrib4f(ATTR.a_i0, CORE[0], CORE[1], CORE[2], CONFIRM_SIZE);", code)
        self.assertIn("gl.vertexAttrib4f(ATTR.a_i1, 0.9 * look.confirm, 0.0, 3, 4);", code)
        self.assertIn("float tw = a_i1.w > 1.5 ? 1.0 :", code)
        lines = re.search(r"const LINES = \{(.*?)\n  \};", code, re.S).group(1)
        outcomes = re.search(r"const OUTCOMES = \{(.*?)\n  \};", code, re.S).group(1)
        self.assertIn('confirming: "Waiting for your approval. Nothing has been done."', lines)
        self.assertEqual(set(re.findall(r"(\w+): \"", outcomes)), {"action_done", "action_refused", "declined"})
        self.assertTrue(set(re.findall(r"(\w+): \"", outcomes)) <= voice.REASONS)
        self.assertNotIn("Waiting", outcomes)


class LoopAndIsolationTest(unittest.TestCase):
    def setUp(self):
        self.code = text("study.js")

    def test_no_timer_worker_or_background_loop(self):
        for name in ("study.js", "gl.js"):
            body = text(name)
            for banned in ("setTimeout", "setInterval", "requestIdleCallback", "Worker(", "SharedWorker",
                           "postMessage", "queueMicrotask", "Date.now", "performance.now", "new Promise",
                           "async ", "await ", "serviceWorker", "BroadcastChannel", "Notification",
                           "getUserMedia", "AudioContext", "speechSynthesis", "SpeechRecognition",
                           "MediaRecorder", "navigator.mediaDevices"):
                self.assertNotIn(banned, body, f"{name}: {banned}")
        # one frame loop: requested in exactly two places, re-armed only while something may
        # move and the page is visible
        self.assertEqual(self.code.count("requestAnimationFrame("), 2)
        self.assertIn("if (moving() && active && !document.hidden) { if (!raf) raf = requestAnimationFrame(tick); } else last = 0;", self.code)
        self.assertIn("function requestRender() { if (!raf && !contextLost && active && !document.hidden) raf = requestAnimationFrame(tick); }", self.code)

    def test_the_soak_and_the_speech_clock_use_the_frame_clock(self):
        tick = block(self.code, "function tick(now) {")
        self.assertIn("if (opts.onFrame) opts.onFrame(now, last);", tick)   # the study's soak step
        self.assertIn("speech.clock = Math.min(speech.clock + dt, speech.duration || MAX_SPEAK_SECONDS);", tick)
        study = own("study.js")
        self.assertIn("const SOAK_SECONDS = 60, SOAK_STEP = 2.5;", study)
        self.assertIn("onFrame: soakStep", study)
        self.assertIn('if (soak.on && !i.moving) stopSoak("stopped");', block(study, "function caption(i) {"))
        self.assertIn('if (still && soak.on) stopSoak("stopped");', study)

    def test_a_hidden_page_draws_nothing(self):
        vis = block(self.code, 'document.addEventListener("visibilitychange", () => {')
        self.assertIn("if (raf) { cancelAnimationFrame(raf); raf = 0; }", vis)
        self.assertIn("last = 0;", vis)
        self.assertIn("} else requestRender();", vis)

    def test_one_hook_and_it_reads_only_the_contract(self):
        self.assertEqual(self.code.count('addEventListener("kaguya:voice"'), 1)
        self.assertIn('if (opts.hook !== false) document.addEventListener("kaguya:voice", (e) => present(e.detail, false), on);', self.code)
        validate = block(self.code, "function validate(raw) {")
        self.assertIn('keys.some((k) => !VOICE_KEYS.includes(k))) return [null, "unknown_field"]', validate)
        self.assertIn("for (const k of keys) e[k] = raw[k];", validate)  # each field read once
        # event content is never written into the page as text: captions come from fixed tables
        for line in re.findall(r"[^\n]*textContent = [^\n]*", self.code):
            self.assertNotRegex(line, r"\b(e|raw|detail|m)\.|voice\.(correlation|profile)", line)
        # what the core reports about a voice event: fixed words, ids and numbers only
        refresh = block(self.code, "function refresh() {")
        self.assertEqual(set(re.findall(r"status\.dataset\.(\w+) =", refresh)),
                         {"state", "presence", "voice", "profile", "speaking", "correlation", "marks",
                          "outcome", "accepted", "rejected", "lastEvent"})

    def test_no_chat_or_voice_input_in_the_page(self):
        page = text("index.html")
        for banned in ("<input", "<textarea", "<form", "contenteditable", "<audio", "<video", "autoplay"):
            self.assertNotIn(banned, page)
        dev = re.search(r'<details id="dev" class="dev" open>(.*?)</details>', page, re.S).group(1)
        self.assertIn("Sample voice events · developer only", dev)
        self.assertIn("No microphone, speaker or voice provider is used, and no sound plays.", dev)
        self.assertEqual(re.findall(r'data-voice-state="(\w+)"', dev),
                         ["idle", "listening", "thinking", "speaking", "confirming", "error", "paused"])
        for control in ('id="sample-step"', 'id="sample-timing"', 'id="soak"'):
            self.assertIn(control, dev)
        self.assertIn("render study / 06 · sample data only", page)

    def test_the_visual_constraints_hold(self):
        # still no torii, platform, orb, avatar or clutter added by the voice states
        code = self.code.lower()
        for word in ("avatar", "humanoid", "mouth", "particle"):
            self.assertNotIn(word, code)
        # visemes are only reported for a future renderer: nothing is drawn from them
        self.assertEqual(self.code.count("VISEMES["), 1)
        self.assertIn('status.dataset.viseme = speech.vCursor > 0 ? VISEMES[speech.vClass[speech.vCursor - 1]] : "";', self.code)
        self.assertIn("never a disc", code)  # the listening halo is a thin line of light


# --- headless Chrome -----------------------------------------------------------------------

def python_events():
    """Real presentation events, made by kaguya/voice.py itself, for each state and phase."""
    out = []
    corr = voice.uuid.uuid4().hex[:12]
    for state in voice.STATES:
        profile = vp.PROFILES["paused" if state == "paused" else "confirming" if state == "confirming"
                              else "error" if state == "error" else "alert"]
        extra = {}
        if state == "speaking":
            marks = voice.safe_marks([(0.2, "sentence"), (0.2, "word"), (0.6, "word"), (0.9, "viseme", "open")],
                                     2.0, type("P", (), {"capabilities": frozenset({"word_timing", "visemes"})}))
            extra = {"speaking": True, "timing": marks}
        for phase in voice.PHASES:
            ev = voice.VoiceEvent(state, phase, corr, 2.0 if phase != "progress" else None,
                                  "progress" if phase == "progress" else "started", profile.name,
                                  vp.behavior(state, profile),
                                  progress=0.5 if phase == "progress" else None,
                                  hum=False if state == "idle" else None, **extra)
            out.append(ev.to_dict())
    out.append(voice.VoiceEvent("idle", "start", "", reason="resumed", profile="calm",
                                presentation=vp.behavior("idle")).to_dict())
    return out


DETERMINISM_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  const gl = c.getContext("webgl2");
  const lum = () => { const px = new Uint8Array(4 * 48 * 48); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.readPixels(Math.floor(gl.drawingBufferWidth / 2) - 24, Math.floor(gl.drawingBufferHeight / 2) - 24, 48, 48, gl.RGBA, gl.UNSIGNED_BYTE, px);
    let s = 0; for (let i = 0; i < px.length; i += 4) s += px[i] + px[i + 1] + px[i + 2]; return Math.round(s / (3 * 48 * 48) * 100) / 100; };
  const ev = (state, phase, extra) => Object.assign({ event: "voice." + state, state, phase, correlation: "0123456789ab",
    speaking: false }, extra || {});
  const send = (detail) => document.dispatchEvent(new CustomEvent("kaguya:voice", { detail }));
  const press = (sel) => document.querySelector(sel).click();
  const SKIP = new Set(["frames", "accepted", "rejected", "correlation", "lastEvent"]);
  const snap = () => { const o = {}; for (const [k, v] of Object.entries(b.dataset)) if (!SKIP.has(k)) o[k] = v; return o; };
  // every state, by presence buttons, sample controls and hook events, in a fixed order
  const plan = [
    () => press('[data-set-state="calm"]'), () => press('[data-set-state="focused"]'),
    () => press('[data-set-state="review"]'), () => press('[data-set-state="alert"]'),
    () => press('[data-set-state="paused"]'), () => press('[data-set-state="calm"]'),
    () => send(ev("listening", "start", { profile: "calm" })),
    () => send(ev("listening", "end")), () => send(ev("thinking", "start", { profile: "calm" })),
    () => send(ev("speaking", "start", { speaking: true, duration: 2.0, profile: "alert",
      timing: [{ t: 0.2, kind: "word" }, { t: 0.6, kind: "word" }] })),
    () => send(ev("speaking", "progress", { speaking: true, progress: 0.5 })),
    () => send(ev("confirming", "start", { profile: "confirming" })),
    () => send(ev("confirming", "end", { reason: "action_done" })),
    () => send(ev("idle", "start", { reason: "action_done" })),
    () => press('[data-voice-state="error"]'), () => press('[data-voice-state="idle"]'),
    () => press('[data-voice-state="paused"]'), () => press('[data-voice-state="idle"]'),
  ];
  for (let i = 0; i < 8; i++) plan.push(() => press("#sample-step")); // the whole sample sequence
  async function run() {
    const shots = [];
    for (const step of plan) { const f = num("frames"); step(); await drawn(f); shots.push([snap(), lum()]); }
    press('[data-set-state="calm"]'); await drawn(num("frames") - 1);
    return shots;
  }
  out.first = await run();
  out.second = await run();
  out.seen = [...new Set(out.first.map(([s]) => s.state))].sort();
  // turning, Home and selection still work while a voice state is shown
  send(ev("listening", "start")); await drawn(num("frames") - 1);
  c.focus();
  const key = (k) => c.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true }));
  let f = num("frames"); const t0 = num("turns"); key("ArrowRight"); await drawn(f);
  out.turnedWhileListening = num("turns") - t0;
  f = num("frames"); key("Home"); await drawn(f); out.homeWhileListening = [b.dataset.yaw, b.dataset.pitch];
  const sat = document.querySelector('[data-node="observatory"]');
  f = num("frames"); sat.click(); await drawn(f); out.selectedWhileListening = b.dataset.selected;
  out.voiceAfterSelect = b.dataset.voice;
  out.labels = document.querySelectorAll(".node-label").length;
  done();
})();"""


MOTION_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  const ev = (state, phase, extra) => Object.assign({ event: "voice." + state, state, phase, correlation: "00000000beef",
    speaking: false }, extra || {});
  const send = (detail) => document.dispatchEvent(new CustomEvent("kaguya:voice", { detail }));
  // sample over the scene's own clock: software rendering may draw slowly
  const sample = async (span) => { const c0 = num("clock"), out = [];
    for (let i = 0; i < 400 && num("clock") - c0 < span; i++) { out.push(num("envelope")); await sleep(50); } return out; };
  // thinking: the band travels out on one breath and in on the next; the orbits draw in.
  // The page starts near the end of a breath (t=7.6 of Calm's 8 s), so the turn comes soon.
  send(ev("thinking", "start", { profile: "calm" }));
  out.radii = []; const tt = num("time");
  for (let i = 0; i < 600 && num("time") - tt < 3.5; i++) { out.radii.push(num("radius")); await sleep(50); }
  out.converge = b.dataset.converge; out.inward = b.dataset.inward;
  // speaking with the provider's timing: the envelope rises at the marks and decays
  const marks = []; for (let i = 0; i < 10; i++) marks.push({ t: 0.25 + i * 0.4, kind: i % 4 ? "word" : "sentence" });
  send(ev("speaking", "start", { speaking: true, duration: 5.0, timing: marks, profile: "calm" }));
  out.loopSpeaking = b.dataset.loop;
  await until(() => num("clock") > 0.2);
  out.timed = await sample(2.4);
  out.marks = b.dataset.marks;
  // a progress event moves the speech clock to its place
  let fs = num("frames"); send(ev("speaking", "progress", { speaking: true, progress: 0.9 })); await drawn(fs);
  out.clockAfterSeek = num("clock");
  await until(() => num("clock") >= 4.99, 600);
  await until(() => num("envelope") < 0.02, 600);
  out.afterSpeechEnd = num("envelope");   // past the end of the speech: the envelope settles
  out.clockCapped = num("clock");
  send(ev("speaking", "end", { reason: "finished" }));
  out.endState = [b.dataset.voice, b.dataset.speaking, b.dataset.marks];
  await until(() => num("envelope") < 0.005, 600); out.envelopeAfterEnd = num("envelope");
  // without timing: a bounded calm rhythm
  send(ev("speaking", "start", { speaking: true, profile: "calm" }));
  await until(() => num("clock") > 0.2);
  out.untimed = await sample(2.0);
  // visemes from a provider that declares them: reported for a future renderer, never drawn
  send(ev("speaking", "start", { speaking: true, duration: 3.0, timing: [{ t: 0.1, kind: "viseme", viseme: "round" }] }));
  await until(() => b.dataset.viseme === "round", 300);
  out.viseme = b.dataset.viseme;
  // listening
  send(ev("listening", "start", { profile: "calm" }));
  await until(() => num("receive") > 0.95, 300); out.receive = b.dataset.receive;
  // voice.paused stops every continuous animation
  send(ev("speaking", "start", { speaking: true, duration: 5.0, timing: marks }));
  await until(() => num("envelope") > 0.05, 300);
  send(ev("paused", "start", { reason: "secretary_mode_off", profile: "paused" }));
  await until(() => b.dataset.loop === "still");
  let f = num("frames"); const clock = [b.dataset.time, b.dataset.spin, b.dataset.radius, b.dataset.clock];
  await sleep(1500);
  out.voicePaused = { loop: b.dataset.loop, state: b.dataset.state, framesGained: num("frames") - f,
    envelope: b.dataset.envelope, wave: b.dataset.wave, breath: b.dataset.breath, same: JSON.stringify(clock) ===
    JSON.stringify([b.dataset.time, b.dataset.spin, b.dataset.radius, b.dataset.clock]) };
  // presence Paused: voice events still draw only one still frame each, and nothing moves
  send(ev("idle", "start", { reason: "resumed" }));
  await until(() => b.dataset.loop === "running");
  document.querySelector('[data-set-state="paused"]').click();
  await until(() => b.dataset.loop === "still");
  f = num("frames");
  for (const s of ["listening", "thinking", "speaking", "confirming", "error"]) {
    const g = num("frames"); send(ev(s, "start", s === "speaking" ? { speaking: true, timing: marks, duration: 5 } : {})); await drawn(g);
  }
  const g = num("frames"); await sleep(1500);
  out.presencePaused = { state: b.dataset.state, voice: b.dataset.voice, loop: b.dataset.loop,
    perEvent: g - f, idleFrames: num("frames") - g, envelope: b.dataset.envelope, wave: b.dataset.wave };
  // a hidden page draws nothing and keeps the state; shown again, it continues
  document.querySelector('[data-set-state="calm"]').click();
  send(ev("thinking", "start"));
  await until(() => b.dataset.loop === "running");
  let hidden = true;
  Object.defineProperty(document, "hidden", { get: () => hidden, configurable: true });
  document.dispatchEvent(new Event("visibilitychange"));
  await sleep(200); f = num("frames"); await sleep(1200);
  out.hidden = { gained: num("frames") - f, visibility: b.dataset.visibility, voice: b.dataset.voice };
  hidden = false; document.dispatchEvent(new Event("visibilitychange"));
  f = num("frames"); await until(() => num("frames") > f + 3, 300);
  out.shown = { gained: num("frames") - f, visibility: b.dataset.visibility, voice: b.dataset.voice };
  // a lost and restored context keeps the voice state and draws again
  const gl = c.getContext("webgl2"), ext = gl.getExtension("WEBGL_lose_context");
  ext.loseContext(); await until(() => b.dataset.gl === "lost");
  ext.restoreContext(); await until(() => b.dataset.restored === "1");
  f = num("frames"); await until(() => num("frames") > f + 3, 300);
  out.restored = { voice: b.dataset.voice, state: b.dataset.state, gl: b.dataset.gl, frames: num("frames") - f };
  done();
})();"""


REDUCED_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  const ev = (state, phase, extra) => Object.assign({ event: "voice." + state, state, phase, correlation: "", speaking: false }, extra || {});
  const send = (detail) => document.dispatchEvent(new CustomEvent("kaguya:voice", { detail }));
  out.steps = [];
  const t0 = b.dataset.time;
  for (const s of ["listening", "thinking", "speaking", "confirming", "error", "idle"]) {
    const f = num("frames");
    send(ev(s, "start", s === "speaking" ? { speaking: true, duration: 2, timing: [{ t: 0.1, kind: "word" }] } : {}));
    await drawn(f); await sleep(400);
    out.steps.push({ state: b.dataset.state, loop: b.dataset.loop, frames: num("frames") - f,
      envelope: b.dataset.envelope, wave: b.dataset.wave, clock: b.dataset.clock });
  }
  out.timeMoved = b.dataset.time !== t0;
  done();
})();"""


VALIDATION_SCRIPT = "(async function () {" + COMMON + r"""
  if (!(await until(() => b.dataset.ready === "true"))) return fail("ready");
  const send = (detail) => document.dispatchEvent(new CustomEvent("kaguya:voice", { detail }));
  const good = () => ({ event: "voice.speaking", state: "speaking", phase: "start", correlation: "0123456789ab", speaking: true });
  const withx = (o) => Object.assign(good(), o);
  const marks = []; for (let i = 0; i < 401; i++) marks.push({ t: i * 0.1, kind: "word" });
  const thrower = good(); Object.defineProperty(thrower, "state", { get() { throw new Error("SECRET-GETTER"); }, enumerable: true });
  const bad = [
    ["transcript", withx({ transcript: "SECRET-TRANSCRIPT" }), "unknown_field"],
    ["audio", withx({ audio: [1, 2, 3] }), "unknown_field"],
    ["answer", withx({ answer: "SECRET-ANSWER" }), "unknown_field"],
    ["prompt", withx({ prompt: "SECRET-PROMPT" }), "unknown_field"],
    ["model output", withx({ model_output: "<think>SECRET-THOUGHT</think>" }), "unknown_field"],
    ["evidence", withx({ evidence: "SECRET-EVIDENCE" }), "unknown_field"],
    ["path", withx({ path: "/Users/someone/SECRET-PATH" }), "unknown_field"],
    ["source text in reason", withx({ reason: "SECRET-SOURCE text" }), "bad_reason"],
    ["path as profile", withx({ profile: "/Users/someone/SECRET-PROFILE" }), "bad_profile"],
    ["word in a mark", withx({ timing: [{ t: 0.1, kind: "word", word: "SECRET-WORD" }] }), "bad_timing"],
    ["marks out of order", withx({ timing: [{ t: 0.5, kind: "word" }, { t: 0.2, kind: "word" }] }), "bad_timing"],
    ["too many marks", withx({ timing: marks }), "bad_timing"],
    ["unknown viseme", withx({ timing: [{ t: 0.1, kind: "viseme", viseme: "SECRET-LIP" }] }), "bad_timing"],
    ["mark kind", withx({ timing: [{ t: 0.1, kind: "phoneme" }] }), "bad_timing"],
    ["timing not a list", withx({ timing: "SECRET-TIMING" }), "bad_timing"],
    ["progress above 1", withx({ progress: 1.5 }), "bad_progress"],
    ["progress NaN", withx({ progress: NaN }), "bad_progress"],
    ["progress as text", withx({ progress: "0.5" }), "bad_progress"],
    ["duration too long", withx({ duration: 61 }), "bad_duration"],
    ["duration infinite", withx({ duration: Infinity }), "bad_duration"],
    ["correlation as text", withx({ correlation: "SECRET-CORRELATION" }), "bad_correlation"],
    ["event and state differ", withx({ event: "voice.listening" }), "bad_event"],
    ["unknown state", withx({ state: "dreaming", event: "voice.dreaming" }), "bad_state"],
    ["unknown phase", withx({ phase: "middle" }), "bad_phase"],
    ["speaking as text", withx({ speaking: "yes" }), "bad_speaking"],
    ["behavior of another state", withx({ behavior: "idle_presence" }), "bad_presentation"],
    ["intensity above 1", withx({ intensity: 3 }), "bad_presentation"],
    ["accent text", withx({ accent: "SECRET-ACCENT" }), "bad_presentation"],
    ["hum as text", withx({ hum: "SECRET-HUM" }), "bad_hum"],
    ["an array", [good()], "not_object"],
    ["null", null, "not_object"],
    ["text", "voice.speaking SECRET-STRING", "not_object"],
    ["a class instance", new (class Event { constructor() { Object.assign(this, good()); } })(), "not_object"],
    ["an inherited state", Object.create(good()), "not_object"],
    ["a throwing getter", thrower, "not_object"],
  ];
  const before = { state: b.dataset.state, voice: b.dataset.voice, frames: num("frames") };
  out.rejected = [];
  for (const [name, detail, code] of bad) {
    send(detail);
    out.rejected.push([name, b.dataset.lastEvent, code]);
  }
  await sleep(400);
  out.after = { state: b.dataset.state, voice: b.dataset.voice, framesGained: num("frames") - before.frames,
    rejectedCount: b.dataset.rejected, accepted: b.dataset.accepted };
  out.before = before;
  // nothing from a rejected event reached the page
  out.leaked = (document.documentElement.outerHTML.match(/SECRET[-A-Z]*/g) || []);
  // the voice session's own events, made by kaguya/voice.py, are all accepted
  const real = __REAL_EVENTS__;
  out.real = [];
  for (const detail of real) { send(detail); out.real.push([detail.state, detail.phase, b.dataset.lastEvent, b.dataset.voice]); }
  out.accepted = b.dataset.accepted;
  // the end of a confirmation says how it ended, and the caption says so
  out.outcomes = [];
  for (const reason of ["action_done", "action_refused", "declined"]) {
    send(Object.assign(good(), { event: "voice.confirming", state: "confirming", speaking: false }));
    send({ event: "voice.confirming", state: "confirming", phase: "end", correlation: "0123456789ab", speaking: false, reason });
    out.outcomes.push([reason, b.dataset.voice, b.dataset.outcome, document.getElementById("state-line").textContent]);
  }
  // speaking keeps the accents of the answer's profile (in still mode the look is set at once)
  out.accents = {};
  for (const profile of ["alert", "review", "calm"]) {
    const f = num("frames"); send(withx({ profile })); await drawn(f);
    out.accents[profile] = b.dataset.accent;
  }
  send(withx({ phase: "end", speaking: false, reason: "finished" }));
  done();
})();"""


SOAK_SCRIPT = "(async function () {" + COMMON + r"""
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
  const lum = () => { const px = new Uint8Array(4 * 64 * 64); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.readPixels(Math.floor(gl.drawingBufferWidth / 2) - 32, Math.floor(gl.drawingBufferHeight / 2) - 32, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
    let s = 0; for (let i = 0; i < px.length; i += 4) s += (px[i] + px[i + 1] + px[i + 2]) / 3; return s / (64 * 64); };
  const nodes = () => document.getElementsByTagName("*").length;
  const heap = () => (performance.memory ? performance.memory.usedJSHeapSize : 0);
  await until(() => b.dataset.soak === "running" && num("frames") > 2);
  out.before = { live: Object.assign({}, live), nodes: nodes(), heap: heap() };
  out.lums = []; out.finite = []; out.states = [];
  const t0 = Date.now();
  while (b.dataset.soak === "running" && Date.now() - t0 < 90000) {
    out.lums.push(Math.round(lum())); out.finite.push(b.dataset.finite); out.states.push(b.dataset.state);
    await sleep(1000);
  }
  out.elapsed = (Date.now() - t0) / 1000;
  const errs = []; for (let e = gl.getError(), n = 0; e && n < 5; e = gl.getError(), n++) errs.push(e);
  out.after = { live: Object.assign({}, live), nodes: nodes(), heap: heap(), glErrors: errs, listeners: added, rafMax };
  out.result = { soak: b.dataset.soak, steps: num("soakSteps"), frames: num("soakFrames"), gap: num("soakGap"), gapAt: num("soakGapAt"),
    nonfinite: num("soakNonfinite"), seen: b.dataset.soakSeen, state: b.dataset.state, voice: b.dataset.voice,
    loop: b.dataset.loop, labels: document.querySelectorAll(".node-label").length,
    status: document.getElementById("dev-status").textContent };
  done();
})();"""


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class CorePresenceBrowserTest(StudyServer, unittest.TestCase):
    def test_every_state_renders_and_transitions_are_deterministic(self):
        h, body = self.chrome("state=calm&motion=still", DETERMINISM_SCRIPT)
        self.assertEqual(h["seen"], sorted(set(PRESENCE) | set(VOICE_LOOKS)))
        self.assertEqual(h["first"], h["second"])           # the same events give the same core
        for snap, lum in h["first"]:
            self.assertGreater(lum, 3, snap["state"])       # every state draws the core
            self.assertEqual(snap["finite"], "true", snap)
            role = ROLE.get(snap["state"], set())
            for k in EXTRAS:                                 # each state's own effect, and only it
                self.assertEqual(float(snap[k]) > 0.5, k in role, (snap["state"], k))
        states_by_step = [s["state"] for s, _ in h["first"]]
        self.assertEqual(states_by_step[:6], ["calm", "focused", "review", "alert", "paused", "calm"])
        self.assertEqual(states_by_step[6:14], ["listening", "calm", "thinking", "speaking", "speaking",
                                                "confirming", "calm", "calm"])
        done = h["first"][13][0]
        self.assertEqual(done["outcome"], "action_done")    # approved and done: not "confirming"
        self.assertEqual(h["first"][11][0]["outcome"], "")
        self.assertEqual([s["state"] for s, _ in h["first"][14:18]], ["error", "calm", "paused", "calm"])
        self.assertEqual([s["voice"] for s, _ in h["first"][18:26]],
                         ["listening", "thinking", "speaking", "confirming", "idle", "listening", "error", "idle"])
        self.assertEqual(h["first"][22][0]["outcome"], "action_done")
        self.assertEqual(h["first"][9][0]["profile"], "alert")
        self.assertEqual(h["first"][9][0]["marks"], "2")
        # still: nothing moves, and the speaking envelope is 0
        for snap, _ in h["first"]:
            self.assertEqual(snap["loop"], "still"); self.assertEqual(snap["envelope"], "0.000")
        # rotation, Home and selection still work while a voice state is shown
        self.assertAlmostEqual(h["turnedWhileListening"], 15.0, delta=0.11)
        self.assertEqual(h["homeWhileListening"], ["0.0", "0.0"])
        self.assertEqual(h["selectedWhileListening"], "observatory")
        self.assertEqual(h["voiceAfterSelect"], "listening")
        self.assertEqual(h["labels"], 4)
        self.assertNotIn("data-error", body)
        self.assert_isolated()

    def test_speaking_hooks_paused_hidden_and_restored_without_a_voice_provider(self):
        h, body = self.chrome("state=calm&t=7.6", MOTION_SCRIPT)
        # timing from the provider shapes a steady envelope, bounded 0..1
        self.assertEqual(h["loopSpeaking"], "running")
        self.assertEqual(h["marks"], "10")
        self.assertTrue(all(0 <= v <= 1 for v in h["timed"]), h["timed"])
        self.assertGreater(max(h["timed"]) - min(h["timed"]), 0.15, h["timed"])
        self.assertAlmostEqual(h["clockAfterSeek"], 4.5, delta=0.15)
        self.assertLess(h["afterSpeechEnd"], 0.02)          # past the speech, it settles
        self.assertLessEqual(h["clockCapped"], 5.0)
        self.assertEqual(h["endState"], ["idle", "false", "0"])
        self.assertLess(h["envelopeAfterEnd"], 0.01)
        # without timing: a bounded calm rhythm, not a flicker
        self.assertTrue(all(0 <= v <= 1 for v in h["untimed"]), h["untimed"])
        self.assertGreater(max(h["untimed"]) - min(h["untimed"]), 0.15, h["untimed"])
        self.assertEqual(h["viseme"], "round")
        # thinking: the band goes out and back in; the orbits draw in
        radii = h["radii"]
        self.assertTrue(any(b > a for a, b in zip(radii, radii[1:])), radii)
        self.assertTrue(any(b < a - 0.05 for a, b in zip(radii, radii[1:])
                            if not (a > 1.3 and b < 0.3)), radii)   # inward travel, not only the wrap
        self.assertEqual((h["converge"], h["inward"]), ("1.00", "1.00"))
        self.assertGreater(float(h["receive"]), 0.95)
        # voice.paused stops every continuous animation
        p = h["voicePaused"]
        self.assertEqual((p["loop"], p["state"], p["framesGained"]), ("still", "paused", 0))
        self.assertEqual((p["envelope"], p["wave"], p["breath"]), ("0.000", "0.000", "0.000"))
        self.assertTrue(p["same"])
        # presence Paused: voice events draw one still frame each and nothing runs
        q = h["presencePaused"]
        self.assertEqual((q["state"], q["loop"], q["idleFrames"]), ("paused", "still", 0))
        self.assertEqual(q["voice"], "error")
        self.assertEqual(q["perEvent"], 5)
        self.assertEqual((q["envelope"], q["wave"]), ("0.000", "0.000"))
        # hidden: no frames, state kept; shown: it continues
        self.assertEqual(h["hidden"], {"gained": 0, "visibility": "hidden", "voice": "thinking"})
        self.assertGreater(h["shown"]["gained"], 3)
        self.assertEqual(h["shown"]["visibility"], "visible")
        self.assertEqual(h["shown"]["voice"], "thinking")
        self.assertEqual(h["restored"], {"voice": "thinking", "state": "thinking", "gl": "webgl2",
                                         "frames": h["restored"]["frames"]})
        self.assertGreater(h["restored"]["frames"], 3)
        self.assertNotIn("data-error", body)
        self.assert_isolated()

    def test_reduced_motion_stops_every_voice_animation(self):
        h, body = self.chrome("state=calm", REDUCED_SCRIPT, reduced=True)
        self.assertEqual([s["state"] for s in h["steps"]],
                         ["listening", "thinking", "speaking", "confirming", "error", "calm"])
        for s in h["steps"]:
            self.assertEqual((s["loop"], s["frames"]), ("still", 1), s)   # one still frame per event
            self.assertEqual((s["envelope"], s["wave"], s["clock"]), ("0.000", "0.000", "0.000"), s)
        self.assertFalse(h["timeMoved"])
        self.assertNotIn("data-error", body)
        self.assert_isolated()

    def test_only_the_safe_presentation_contract_is_accepted(self):
        real = python_events()
        for ev in real:   # the Python contract itself carries nothing unsafe
            self.assertTrue(set(ev) <= set(voice.EVENT_KEYS), ev)
        script = VALIDATION_SCRIPT.replace("__REAL_EVENTS__", json.dumps(real))
        h, body = self.chrome("state=calm&motion=still", script)
        for name, got, want in h["rejected"]:
            self.assertEqual(got, want, name)
        self.assertEqual(h["after"]["state"], h["before"]["state"])
        self.assertEqual(h["after"]["voice"], h["before"]["voice"])
        self.assertEqual(h["after"]["framesGained"], 0)                   # nothing drawn for them
        self.assertEqual(h["after"]["rejectedCount"], str(len(h["rejected"])))
        self.assertEqual(h["after"]["accepted"], "0")
        self.assertEqual(h["leaked"], [])
        for state, phase, last, shown in h["real"]:
            self.assertEqual(last, "accepted", (state, phase))
            if phase == "start":
                self.assertEqual(shown, state)
        self.assertEqual(h["accepted"], str(len(real)))
        for reason, shown, outcome, caption in h["outcomes"]:
            self.assertEqual((shown, outcome), ("idle", reason), reason)
            self.assertIn("Nothing was done." if reason != "action_done" else "Approved and done.", caption)
        self.assertEqual(h["accents"], {"alert": "1.00 1.00 0.00", "review": "0.00 0.00 1.00", "calm": "0.00 0.00 0.00"})
        self.assertNotIn("data-error", body)
        self.assert_isolated()

    def test_a_60_second_soak_of_every_moving_state_stays_stable(self):
        h, body = self.chrome("state=calm&soak=1", SOAK_SCRIPT, size="720,460")
        r = h["result"]
        self.assertEqual(r["soak"], "done", h)
        self.assertGreaterEqual(h["elapsed"], 58)
        self.assertGreaterEqual(r["steps"], 20)
        self.assertEqual(set(r["seen"].split()), set(PRESENCE) - {"paused"} | set(VOICE_LOOKS))
        self.assertEqual(r["nonfinite"], 0)
        self.assertEqual(set(h["finite"]), {"true"})
        self.assertEqual(h["after"]["glErrors"], [])
        self.assertEqual(h["after"]["live"], h["before"]["live"])          # no GPU object added
        self.assertEqual(h["after"]["listeners"], 0)                       # no listener added
        self.assertLessEqual(h["after"]["rafMax"], 1)                      # never two loops
        self.assertEqual(h["after"]["nodes"], h["before"]["nodes"])        # no DOM growth
        self.assertEqual(r["labels"], 4)
        if h["before"]["heap"]:
            self.assertLess(h["after"]["heap"] - h["before"]["heap"], 40e6)
        # the scene stays drawn and its light stays within a steady band
        lums = h["lums"]
        self.assertGreater(min(lums), 8, lums)
        self.assertLess(max(lums), 250, lums)                               # never saturated
        third = len(lums) // 3
        drift = sum(lums[-third:]) / third - sum(lums[:third]) / third
        self.assertLess(abs(drift), 25, lums)                               # no creeping brightness
        # it ends where it began: calm, idle, still running
        self.assertEqual((r["state"], r["voice"], r["loop"]), ("calm", "idle", "running"))
        self.assertIn("Soak done", r["status"])
        self.assertNotIn("data-error", body)
        self.assert_isolated()


if __name__ == "__main__":
    unittest.main()
