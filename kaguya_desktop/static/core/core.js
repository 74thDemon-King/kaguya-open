/* Kaguya core: the suspended runic construct, a living knowledge mechanism, inside its
 * network lattice, in WebGL2. Mostly lines and points of light; since Milestone 19 also
 * instanced runes, translucent ribbons and three thin lit bands of dark structure with
 * their studs (PBR shading, shadow map, AO, normal and roughness maps), a ray-marched light
 * beam, Beer-Lambert absorption, bloom and ACES tone mapping. Quality tiers full, reduced
 * and fallback; every optional program falls back when it will not compile.
 *
 * This is the one renderer for Kaguya's primary visual presence. The live command center
 * (/, app.js) shows it with the server's state and today's items; the render study
 * (render-study/) shows it with sample content, for development and reference. It was
 * developed in that study (studies 01-06) and moved here unchanged in behaviour.
 *
 * It draws what it is given and nothing else: a presence state the server named, up to
 * four items to orbit the core, and validated presentation events from a voice session.
 * It reads no file and no source, makes no request, stores nothing, creates no action and
 * decides nothing about the work. It never infers a state.
 *
 *   const core = KaguyaCore.create({ canvas, status, labels, nodes, state, still, ... });
 *
 * returns null when WebGL2 is unavailable or a required shader fails, so the page can
 * show its fallback. */
"use strict";

(function () {
  const { rng, V, M, ATTR, program, mesh, icosphere, dataTexture, surfaceMaps, band, box, strip } = window.KGL;
  // Per-state look. Colours are linear RGB. The breath (period in seconds, depth, shape) is
  // one coordinated pulse: see BREATH below. `shape` above 1 tightens the peak. `align`
  // draws the tilted rings toward the seal stack's plane; `glyph` is glyph emphasis; `mark`
  // lights the two pending marks on the heart seal for Review.
  const STATES = {
    calm: { core: [0.55, 0.80, 1.0], coreI: 1.0, spin: 0.05, orbit: 0.06, period: 8.0, depth: 1.0,
      shape: 1.0, warm: 0.0, align: 0.0, glyph: 1.0, exposure: 1.0, bloom: 0.6, sat: 1.0,
      dim: 0.0, mark: 0.0, alert: 0.0, closer: 0.0, family: 0.0, beam: 1.0, ribbon: 1.0 },
    focused: { core: [0.72, 0.88, 1.0], coreI: 1.25, spin: 0.03, orbit: 0.035, period: 5.0, depth: 0.85,
      shape: 2.2, warm: 0.0, align: 1.0, glyph: 1.4, exposure: 1.05, bloom: 0.65, sat: 1.0,
      dim: 1.0, mark: 0.0, alert: 0.0, closer: 1.0, family: 1.0, beam: 1.05, ribbon: 1.1 },
    review: { core: [0.78, 0.80, 1.0], coreI: 1.05, spin: 0.04, orbit: 0.05, period: 6.5, depth: 0.75,
      shape: 1.5, warm: 0.0, align: 0.3, glyph: 1.0, exposure: 1.0, bloom: 0.62, sat: 1.0,
      dim: 0.0, mark: 1.0, alert: 0.0, closer: 0.0, family: 0.0, beam: 1.0, ribbon: 1.0 },
    alert: { core: [0.62, 0.78, 1.0], coreI: 1.1, spin: 0.045, orbit: 0.06, period: 4.4, depth: 1.3,
      shape: 1.2, warm: 1.0, align: 0.0, glyph: 1.0, exposure: 1.0, bloom: 0.65, sat: 1.0,
      dim: 0.0, mark: 0.0, alert: 1.0, closer: 0.0, family: 0.0, beam: 0.9, ribbon: 1.05 },
    paused: { core: [0.42, 0.52, 0.66], coreI: 0.6, spin: 0, orbit: 0, period: 8.0, depth: 0.0,
      shape: 1.0, warm: 0.0, align: 0.0, glyph: 0.7, exposure: 0.85, bloom: 0.35, sat: 0.35,
      dim: 0.0, mark: 0.0, alert: 0.0, closer: 0.0, family: 0.0, beam: 0.55, ribbon: 0.6 },
    // The voice session's states (study 06), shown over the presence state while they last.
    // `receive` is the listening halo, `inward` sends every other pulse band inward,
    // `converge` draws the orbits in, `speak` lets the voice envelope lift the core's light,
    // `confirm` is the steady pale-gold frame of a decision awaiting approval, `fault` the
    // muted vermilion of an error, `stir` the noise displacement's activity while thinking.
  // `family` lifts one orbital family and its key glyphs (Focused), `beam` scales the
  // volumetric light and `ribbon` the energy ribbons. None breathes faster than Alert, and
  // none flashes.
    listening: { core: [0.34, 0.88, 1.0], coreI: 1.1, spin: 0.035, orbit: 0.05, period: 5.5, depth: 0.7,
      shape: 1.3, warm: 0.0, align: 0.15, glyph: 1.1, exposure: 1.0, bloom: 0.62, sat: 1.0,
      dim: 0.0, mark: 0.0, alert: 0.0, closer: 0.5, family: 0.0, beam: 1.1, ribbon: 1.1, receive: 1.0, inward: 1.0 },
    thinking: { core: [0.50, 0.42, 1.0], coreI: 1.12, spin: 0.03, orbit: 0.04, period: 5.2, depth: 0.8,
      shape: 1.6, warm: 0.0, align: 0.5, glyph: 1.25, exposure: 1.0, bloom: 0.62, sat: 1.0,
      dim: 0.0, mark: 0.0, alert: 0.0, closer: 0.3, family: 0.4, beam: 1.0, ribbon: 1.1, inward: 1.0, converge: 1.0, stir: 1.0 },
    speaking: { core: [0.74, 0.58, 1.0], coreI: 1.18, spin: 0.04, orbit: 0.045, period: 6.0, depth: 0.6,
      shape: 1.4, warm: 0.0, align: 0.2, glyph: 1.15, exposure: 1.02, bloom: 0.64, sat: 1.0,
      dim: 0.0, mark: 0.0, alert: 0.0, closer: 0.4, family: 0.0, beam: 1.1, ribbon: 1.15, speak: 1.0 },
    confirming: { core: [1.0, 0.86, 0.60], coreI: 1.05, spin: 0.02, orbit: 0.025, period: 8.0, depth: 0.25,
      shape: 1.0, warm: 0.0, align: 0.6, glyph: 1.05, exposure: 1.0, bloom: 0.6, sat: 1.0,
      dim: 0.0, mark: 0.0, alert: 0.0, closer: 0.3, family: 0.2, beam: 1.0, ribbon: 0.9, confirm: 1.0 },
    error: { core: [0.46, 0.50, 0.62], coreI: 0.85, spin: 0.02, orbit: 0.025, period: 8.0, depth: 0.2,
      shape: 1.0, warm: 0.0, align: 0.0, glyph: 0.85, exposure: 0.92, bloom: 0.45, sat: 0.7,
      dim: 0.0, mark: 0.0, alert: 0.0, closer: 0.0, family: 0.0, beam: 0.6, ribbon: 0.7, fault: 1.0 },
    // Not a voice state: the page asks for it (setExecuting) only while an action the owner
    // confirmed is really being carried out. `execute` turns every ring in even, resting steps,
    // passes a light along them in order and lets blue give way to gold and back. It is a sign
    // that work is under way, never a measure of how much is done.
    executing: { core: [0.42, 0.66, 1.0], coreI: 1.12, spin: 0.02, orbit: 0.025, period: 7.0, depth: 0.45,
      shape: 1.2, warm: 0.0, align: 0.45, glyph: 1.15, exposure: 1.0, bloom: 0.62, sat: 1.0,
      dim: 0.0, mark: 0.0, alert: 0.0, closer: 0.3, family: 0.0, beam: 1.05, ribbon: 1.0, execute: 1.0 },
  };
  // Every state has every key, so easing between any two never meets an undefined value.
  const EXTRA = { receive: 0, inward: 0, converge: 0, speak: 0, confirm: 0, fault: 0, stir: 0, execute: 0 };
  for (const name of Object.keys(STATES)) STATES[name] = Object.assign({}, EXTRA, STATES[name]);

  /* --- the voice event contract (kaguya/voice.py, kaguya/voice_profile.py) ------------------ */
  // The core accepts only the presentation events a voice session emits, and only their safe
  // fields: state, phase, profile, the speaking flag, bounded progress and duration, timing
  // marks without words, a fixed reason and a correlation id. These lists mirror the Python
  // contract, and a test keeps them equal. There is no second state system: the presence
  // states come from views.presence, the voice states from the voice session.
  const PRESENCE_STATES = ["calm", "focused", "review", "alert", "paused"];
  const VOICE_STATES = ["paused", "idle", "listening", "thinking", "speaking", "confirming", "error"];
  const VOICE_LOOKS = ["listening", "thinking", "speaking", "confirming", "error"];
  const VOICE_KEYS = ["event", "state", "phase", "correlation", "duration", "reason", "profile",
    "behavior", "motion", "intensity", "accent", "speaking", "progress", "timing", "hum"];
  const VOICE_PHASES = ["start", "progress", "end"];
  const VOICE_REASONS = ["started", "stopped", "transcribed", "answered", "clarification", "proposal",
    "finished", "confirmed", "declined", "cancelled", "interrupted", "paused", "resumed",
    "secretary_mode_off", "provider_unavailable", "input_already_open", "empty_transcript",
    "low_confidence", "transcript_too_long", "audio_too_long", "listening_timeout",
    "transcription_timeout", "transcription_failed", "ask_failed", "empty_answer",
    "unsafe_answer", "speech_timeout", "speech_failed", "provider_violation",
    "input_failed", "action_done", "action_refused", "ended", "progress", "hum_started",
    "hum_stopped"];
  const VOICE_PROFILES = ["calm", "focused", "review", "alert", "paused", "confirming", "error"];
  const VOICE_BEHAVIORS = {
    idle: ["idle_presence", "breathing"], listening: ["listening_attention", "attentive"],
    thinking: ["thinking_pulse", "pulse"], speaking: ["speaking_motion", "speaking"],
    confirming: ["confirmation_gesture", "gesture"], error: ["error_settle", "settle"],
    paused: ["paused_stillness", "still"],
  };
  const VOICE_ACCENTS = ["alert_emphasis"];
  const MARK_KINDS = ["word", "sentence", "viseme"];
  const VISEMES = ["rest", "open", "closed", "round", "wide", "teeth", "tongue"];
  const MAX_MARKS = 400, MAX_SPEAK_SECONDS = 60;
  // How a confirmation ended: approved and done is never shown like waiting for approval.
  const OUTCOME_REASONS = ["action_done", "action_refused", "declined"];
  const CORRELATION = /^(?:[0-9a-f]{12})?$/; // empty before the first utterance
  // The speaking envelope: with timing, a soft rise at each word or sentence mark that
  // decays; without it, a bounded, calm rhythm. Either way it is followed smoothly.
  const RHYTHM = 0.8, WORD_DECAY = 0.22, ENVELOPE_RATE = 10, VOICED = 0.3;
  // How much faster one ring family turns while speaking, and how fast the same family turns
  // the other way while thinking (radians a second).
  const SPEAK_TURN = 0.34, THINK_TURN = 0.32;
  // While speaking, the core's light leans toward a pale violet (a part of the way, a little
  // more with the voice) and the lattice shells give slightly with it, within DISPLACE.max.
  const VOICE_TINT = [0.80, 0.62, 1.0], TINT_HOLD = 0.28, TINT_VOICE = 0.20, SPEAK_STIR = 0.019;
  // Each voice state's own shape, as parts of the construct's size, reached and left with the
  // same easing as every other value. Listening opens the rings, wider and
  // back with each breath; Thinking draws them in, sways
  // one family about the axis and slowly tightens the seals; Speaking lets the seals give with
  // the voice; Confirming brings the tilted rings close to one plane. A ring keeps at least
  // 1 - GATHER of its size, so nothing collapses.
  const OPEN = 0.09, GATHER = 0.17, TIGHTEN = 0.12, SEAL_VOICE = 0.09, SETTLE = 0.36;
  const SWAY = 0.55, SWAY_RATE = 0.9; // radians either way; radians a second of its phase
  // A light that passes over the rings in order, from the seals outward: while Speaking and while
  // an action is carried out. SWEEP is the most it lifts a ring, SWEEP_RATE rings a second, and
  // a ring brightens and fades over SWEEP_WIDTH rings either way (over half a second: no flash).
  const SWEEP = 0.75, SWEEP_RATE = 4.5, SWEEP_WIDTH = 3.5;
  // Executing: every ring turns one twelfth of a circle (its own way), rests, and turns again.
  // The gold comes and goes on its own slow cycle (seconds), no more than EXECUTE_GOLD of the way.
  const STEP = Math.PI / 6, STEP_SECONDS = 1.5, STEP_MOVE = 0.6, EXECUTE_CYCLE = 6.0, EXECUTE_GOLD = 0.75;
  // The two large structural bands, [outer, inner]. Each leans from the core's axis by its own
  // `tilt` and carries that lean round the axis (`turn`), so the crossed pose is never fixed; it
  // also rolls in its own plane (`roll`). `open` is its size, `run` how fast its highlight
  // travels (circuits a second), `glow` that highlight's strength and `edge` its rim light.
  // One row for rest and one for each voice state's effect, mixed by the eased effects
  // themselves. The bands are nested: in every row the inner one, studs included, stays inside
  // the outer one at any angle, so in every mixture of rows they cannot cut through each other.
  const BAND_ROWS = {
    rest: { turn: [0.13, 0.08], roll: [0.10, -0.16], tilt: [1.05, 1.21], open: [1.0, 1.0], run: [0.03, 0.04], glow: [0.0, 0.0], edge: [0.16, 0.13] },
    receive: { turn: [0.05, 0.03], roll: [0.04, -0.05], tilt: [1.16, 1.00], open: [1.09, 1.06], run: [0.12, -0.09], glow: [0.75, 0.6], edge: [0.24, 0.2] },
    converge: { turn: [0.46, -0.38], roll: [-0.30, 0.36], tilt: [0.56, 0.68], open: [0.92, 0.92], run: [0.18, -0.22], glow: [0.6, 0.6], edge: [0.4, 0.36] },
    speak: { turn: [0.44, 0.10], roll: [0.70, -0.12], tilt: [0.92, 1.12], open: [1.0, 1.0], run: [0.30, 0.10], glow: [0.4, 0.2], edge: [0.26, 0.2] },
    confirm: { turn: [0.012, 0.012], roll: [0.0, 0.0], tilt: [0.10, 0.10], open: [1.02, 1.0], run: [0.0, 0.0], glow: [0.0, 0.0], edge: [0.42, 0.38] },
    execute: { turn: [0.0, 0.0], roll: [0.0, 0.0], tilt: [0.80, 1.02], open: [1.0, 1.0], run: [0.16, 0.16], glow: [0.5, 0.35], edge: [0.28, 0.24] },
    fault: { turn: [0.03, 0.02], roll: [0.02, -0.02], tilt: [1.05, 1.21], open: [1.0, 1.0], run: [0.0, 0.0], glow: [1.0, 0.0], edge: [0.05, 0.04] },
  };
  const BAND_EFFECTS = ["receive", "converge", "speak", "confirm", "execute", "fault"];
  // Where each starts round the axis, and the slow nod of its lean (radians; radians a second).
  const BAND_START = [5.925, 3.046], NOD = 0.10, NOD_RATE = [0.35, 0.27];
  // The voice widens the outer band and brightens the highlight; the follower's delay, in steps.
  const BAND_VOICE = 0.02, BAND_VOICE_GLOW = 0.6, FOLLOW = 0.4;
  const BAND_LIMIT = { tilt: [0, 1.4], open: [0.9, 1.12], glow: 1.1, edge: 0.45, width: 0.13 };
  const BAND_RIM = [0.42, 0.60, 0.92], BAND_VIOLET = [0.44, 0.36, 1.0];
  // Sizes (view units) of the listening halo ring and the confirming frame around the core.
  const RECEIVE_SIZE = 2.2, CONFIRM_SIZE = 1.55;

  // Items orbiting the core: at most four, one colour group each (groups 0-3; 4-19 are the
  // construct's own). Each takes the next of these tilted orbits unless it brings its own.
  const MAX_NODES = 4;
  const ORBITS = [
    { r: 1.70, tilt: 0.30, roll: 0.10, phase: 0.6, speed: 1.0 },
    { r: 1.78, tilt: -0.44, roll: -0.16, phase: 2.3, speed: 0.8 },
    { r: 1.62, tilt: 0.60, roll: 0.24, phase: 4.1, speed: 1.25 },
    { r: 1.74, tilt: -0.18, roll: 0.05, phase: 5.4, speed: 0.65 },
  ];

  // How far one full breath (b = 1) moves each layer. Small on purpose: the construct
  // should breathe, never flash. Every layer follows the same b, so the cycle reads as one.
  const BREATH = { scale: 0.018, light: 0.18, rings: 0.24, glyphs: 0.30, seals: 0.22, axis: 0.35,
    network: 0.20, nodes: 0.20, halo: 0.12, sparks: 0.30, cage: 0.10 };
  const breathOf = (phase, shape) => Math.pow(0.5 - 0.5 * Math.cos(phase), shape); // 0..1, smooth
  // Once per breath a band of light expands from the nucleus out through the seals, glyphs
  // and rings (radius in construct units). Its strength follows the breath, so it is gone
  // when the breath is still.
  const WAVE = { from: 0.08, to: 1.5, width: 0.085, gain: 1.1 };

  // Long sessions. Every ambient turn rate (ring speeds, spark rate, lattice and orbit rates)
  // is a multiple of 0.05, so the ambient turn and orbit travel wrap after 20 full turns with
  // no visible jump, and the breath phase wraps after one breath. The shaders get bounded
  // clocks as well: a growing float32 time loses precision and would make motion step.
  const WRAP = Math.PI * 2 * 20;
  const TWINKLE_WRAP = (Math.PI * 2 * 1000) / 1.3; // 1000 periods of the sprite twinkle
  const HAZE_SPAN = 3600; // the haze drifts one way for an hour, then back, never without end

  const ICE = [0.62, 0.86, 1.0], EMBER_RED = [0.92, 0.14, 0.035]; // deep red-orange (linear; about #F5672F after gamma)
  const PALE_GOLD = [1.0, 0.84, 0.56], GLYPH_WHITE = [0.82, 0.93, 1.0], AXIS_WHITE = [0.86, 0.95, 1.0];
  // CAMERA_NEAR is the closest the camera comes on wide screens: it frames the core at about two
  // thirds of the view's height, with room for the items' orbits (was 8.0, a smaller core).
  const CORE = [0, 0.05, 0], CORE_SCALE = 1.2, FOV = 0.70, CAMERA_NEAR = 6.3;
  // The construct rests leaning toward you, so its circles read as circles, not lines.
  const LEAN = 0.42;

  // Colour groups shared by the line and sprite programs.
  const GRP = { FAR: 4, NET: 5, CAGE: 6, WHITE: 7, RING: 8, GLYPH: 9, SEAL: 10, AXIS: 11, SPARK: 12,
    PATH: 13, INNER: 14, TETHER: 15, RING2: 16, GLYPH2: 17, ARC: 18, MARK: 19 };
  // Visual hierarchy: primary circles brightest and clearest, secondary thinner and dimmer,
  // distant glyph rings quiet. Brightness is per segment; width is per draw.
  const TIER = { 1: 1.0, 2: 0.42, 3: 0.2 };
  const WIDTH = { 1: 1.15, 2: 0.85, 3: 0.7 };

  // Direct rotation of the core. The owner's orientation is applied outside every layer's
  // own ambient turn, so rings, seals, glyphs, axis and lattice keep their relative motion
  // while the whole construct turns. Yaw is unbounded (full turns); pitch is clamped so the
  // construct can never be turned upside down.
  const PITCH_LIMIT = 1.05;       // radians, about 60 degrees either way
  const DRAG_PX = 6;              // CSS pixels: less movement than this is a click, not a drag
  const DRAG_RATE = 0.0085;       // radians per CSS pixel
  const KEY_STEP = Math.PI / 12;  // 15 degrees per arrow key
  const COAST = 3.2;              // inertia decay per second after release
  const MAX_SPIN = 6.0;           // radians per second: a fling never spins wildly
  const REST = 0.01;              // below this angular speed the coast ends

  /* --- rendering quality, materials and light ------------------------------------------------ */
  // Three tiers. "full" is the default, and is meant for the target Mac: the shadow map, the
  // ray-marched light beam, screen-space ambient occlusion, generated normal and roughness maps,
  // depth absorption and two bloom levels. "reduced" keeps them at lower cost: a smaller shadow
  // map with one tap, fewer beam steps at quarter size, the local occlusion term instead of
  // SSAO and one bloom level. "fallback" draws the same layers and states with none of the
  // passes: no shadow map, an analytic beam, local occlusion, flat surfaces, the linear rear dim.
  const QUALITY = {
    full: { shadow: 1024, pcf: 1, volume: 28, volumeScale: 2, ao: 12, maps: 1, absorb: 1, bloomLevels: 2, msaa: 4 },
    reduced: { shadow: 512, pcf: 0, volume: 10, volumeScale: 4, ao: 0, maps: 1, absorb: 1, bloomLevels: 1, msaa: 4 },
    // fallback has no multisampling: it draws straight into the scene texture
    fallback: { shadow: 0, pcf: 0, volume: 0, volumeScale: 4, ao: 0, maps: 0, absorb: 0, bloomLevels: 1, msaa: 0 },
  };
  const QUALITY_NAMES = ["full", "reduced", "fallback"];

  // Physically based material parameters, linear RGB. The lattice and the ribbons are light:
  // their emission is what is seen, so metallic only shapes the ribbons' faint sheen. The
  // structure is dark anodised metal; the accents are a dielectric vermilion that glows only
  // in Alert and, dimly, in Error.
  const MATERIALS = {
    lattice: { base: [0.62, 0.86, 1.0], metallic: 0.0, roughness: 0.5, emissive: 1.0, opacity: 1.0 },
    ribbon: { base: [0.55, 0.80, 1.0], metallic: 0.0, roughness: 0.22, emissive: 0.45, opacity: 0.17 },
    structure: { base: [0.13, 0.15, 0.20], metallic: 0.8, roughness: 0.32, emissive: 0.3, opacity: 1.0 },
    accent: { base: [0.40, 0.045, 0.018], metallic: 0.0, roughness: 0.42, emissive: 0.0, opacity: 1.0 },
  };
  // Every material is checked once: each value finite and in range, or the default is kept.
  function checkedMaterial(m, d) {
    const num = (x, lo, hi, def) => (Number.isFinite(x) ? Math.min(hi, Math.max(lo, x)) : def);
    const base = Array.isArray(m.base) && m.base.length === 3 ? m.base.map((x, i) => num(x, 0, 1, d.base[i])) : d.base.slice();
    return { base, metallic: num(m.metallic, 0, 1, d.metallic), roughness: num(m.roughness, 0.04, 1, d.roughness),
      emissive: num(m.emissive, 0, 4, d.emissive), opacity: num(m.opacity, 0, 1, d.opacity) };
  }
  for (const k of Object.keys(MATERIALS)) MATERIALS[k] = checkedMaterial(MATERIALS[k], MATERIALS[k]);

  // One key light (it casts the shadows and the beam), one fill without shadows, and the
  // nucleus as a small point light on the structure's inner faces. The key comes from above
  // and behind the core, so the beam falls through it toward you.
  const LIGHT = { dir: [0.20, -0.88, 0.43], color: [0.80, 0.90, 1.0], intensity: 3.2,
    fill: [-0.55, 0.25, 0.80], fillColor: [0.30, 0.40, 0.62], fillIntensity: 0.55,
    core: 3.0, ambient: [0.008, 0.012, 0.024], rim: [0.30, 0.42, 0.62], rimGain: 0.5 };
  // The beam: a bounded shaft of the key light around the core (radius and half-length in view
  // units), its density, and the Henyey-Greenstein anisotropy of its scattering.
  const BEAM = { radius: 0.62, half: 2.6, density: 0.5, g: 0.55, gain: 2.4 };
  // Bloom: the brightness where bloom begins (`cut`), the width of its soft knee, its strength.
  const BLOOM = { cut: 0.72, knee: 0.4, gain: 0.72 };
  // Depth absorption through the core's medium (Beer-Lambert): per channel, per view unit.
  // Red is absorbed most, so depth reads navy, never grey. Bounded; a medium of the core's size.
  const ABSORB = { sigma: [0.62, 0.50, 0.40], radius: 1.85, rear: 0.24 };
  // Noise displacement of the lattice shells and the ribbons: amplitudes in view units. The
  // shells' radius is over 1.1, so even the largest never folds them through the core.
  const DISPLACE = { lattice: 0.014, stir: 0.036, ribbon: 0.018, max: 0.05 };
  const NOISE_SPAN = 1800; // the noise clock runs one way for half an hour, then back: bounded
  // Rune animation: a slow shimmer along the glyph rings and a glow travelling along the
  // engraved bands, both on a bounded clock.
  const RUNE = { rate: 0.6, gain: 0.16 };
  const RUNE_WRAP = (Math.PI * 2 * 1000) / 0.6; // 1000 shimmer periods
  // Caps: everything instanced is built once, at most this many.
  const MAX_GLYPHS = 400, MAX_STUDS = 80;

  /* --- shaders --------------------------------------------------------------------------------- */
  const NOISE = `
    float h31(vec3 p) { p = fract(p * 0.3183099 + 0.1); p *= 17.0; return fract(p.x * p.y * p.z * (p.x + p.y + p.z)); }
    float vnoise(vec3 x) {
      vec3 i = floor(x), f = fract(x); f = f * f * (3.0 - 2.0 * f);
      return mix(mix(mix(h31(i), h31(i + vec3(1, 0, 0)), f.x), mix(h31(i + vec3(0, 1, 0)), h31(i + vec3(1, 1, 0)), f.x), f.y),
                 mix(mix(h31(i + vec3(0, 0, 1)), h31(i + vec3(1, 0, 1)), f.x), mix(h31(i + vec3(0, 1, 1)), h31(i + vec3(1, 1, 1)), f.x), f.y), f.z);
    }
    float fbm(vec3 p) { float s = 0.0, a = 0.5; for (int i = 0; i < 4; i++) { s += a * vnoise(p); p *= 2.03; a *= 0.5; } return s; }`;

  // The breath's expanding band: x = radius, y = strength, z = width, in model units.
  const WAVE_GLSL = `
    uniform vec3 u_wave;
    // squared directly: pow() is undefined for a negative base in GLSL ES (NaN on some GPUs)
    float waveAt(vec3 m) { float d = (length(m) - u_wave.x) / u_wave.z; return u_wave.y * exp(-d * d); }`;

  // Depth absorption (Beer-Lambert). The core sits in a bounded medium, a sphere around it; a
  // point of light behind its front surface is seen through the medium for the length of that
  // path, and each channel is absorbed at its own rate. u_medium is the sphere in view space
  // (the eye at the origin). The fallback is the linear rear dim: dimmer behind the centre.
  const ABSORB_GLSL = `
    uniform vec4 u_medium; uniform vec3 u_sigma; uniform float u_absorb, u_rear;
    vec3 absorbAt(vec3 v, float front) {
      vec3 lin = vec3(mix(u_rear, 1.0, clamp(front, 0.0, 1.0)));
      if (u_absorb < 0.5) return lin;
      // a point at or behind the eye has no chord to the eye through the medium: unabsorbed
      if (v.z > -0.02) return vec3(1.0);
      float len = max(length(v), 0.02); vec3 d = v / len;
      float b = dot(d, u_medium.xyz), c = dot(u_medium.xyz, u_medium.xyz) - u_medium.w * u_medium.w;
      float disc = b * b - c;
      if (disc <= 0.0) return vec3(1.0);
      float path = clamp(len - max(b - sqrt(max(disc, 0.0)), 0.0), 0.0, 2.0 * u_medium.w);
      // the tint is held to half its hue shift: depth reads as deeper navy, and a bright point
      // far behind the core dims rather than turning a vivid blue
      vec3 t = clamp(exp(-u_sigma * path), 0.0, 1.0);
      return mix(vec3(dot(t, vec3(0.3333))), t, 0.5);
    }`;

  // Noise displacement of a lattice point, along its radius: seeded value noise on a bounded
  // clock, clamped to the amplitude, so a shell never folds or collapses.
  const DISPLACE_GLSL = `
    uniform float u_disp, u_ntime, u_seed;
    vec3 displaced(vec3 p) {
      if (u_disp <= 0.0) return p;
      float n = vnoise(p * 2.7 + vec3(u_seed, u_seed * 0.37, u_ntime * 0.09)) * 2.0 - 1.0;
      n += (vnoise(p * 6.1 + vec3(u_ntime * 0.05, u_seed, 0.0)) * 2.0 - 1.0) * 0.35;
      return p + normalize(p + vec3(1e-5)) * clamp(n, -1.0, 1.0) * u_disp;
    }`;

  // Screen-space thick lines between instanced endpoints, seen through the core's medium.
  const VS_LINE = WAVE_GLSL + NOISE + ABSORB_GLSL + DISPLACE_GLSL + `
    uniform mat4 u_vp, u_view, u_model; uniform vec2 u_px; uniform float u_width, u_cz, u_radius, u_lift;
    in vec3 a_pos; in vec4 a_i0; in vec4 a_i1;
    out float v_side; out float v_b; out vec3 v_T; flat out int v_group;
    void main() {
      vec3 p0 = displaced(a_i0.xyz), p1 = displaced(a_i1.xyz);
      vec4 w0 = u_model * vec4(p0, 1.0), w1 = u_model * vec4(p1, 1.0);
      vec4 c0 = u_vp * w0, c1 = u_vp * w1;
      vec2 s0 = c0.xy / c0.w / u_px, s1 = c1.xy / c1.w / u_px;
      vec2 dir = normalize(s1 - s0 + vec2(1e-5, 0.0));
      vec4 c = mix(c0, c1, a_pos.x);
      vec4 w = mix(w0, w1, a_pos.x);
      c.xy += vec2(-dir.y, dir.x) * a_pos.y * u_width * u_px * c.w;
      v_side = a_pos.y; v_group = int(a_i1.w + 0.5);
      v_b = a_i0.w * u_lift * (1.0 + waveAt(mix(a_i0.xyz, a_i1.xyz, a_pos.x)));
      vec3 vw = (u_view * w).xyz;
      v_T = absorbAt(vw, smoothstep(-1.0, 0.9, (vw.z - u_cz) / u_radius));
      gl_Position = c;
    }`;

  const GROUPS = `uniform vec3 u_groupColor[20]; uniform float u_groupGain[20];`;

  const FS_LINE = GROUPS + `
    in float v_side; in float v_b; in vec3 v_T; flat in int v_group;
    out vec4 o;
    void main() {
      float a = exp(-v_side * v_side * 2.2);
      o = vec4(u_groupColor[v_group] * u_groupGain[v_group] * a * v_b * v_T, 1.0);
    }`;

  // Instanced runes. One instance is one glyph: where it sits on its ring (radius, angle, band
  // height and width, the ring's plane height), its brightness, colour group, which glyph and
  // its phase. The glyph's strokes come from a table of the invented alphabet (u_strokes, five
  // slots a glyph; an empty slot has zero length and draws nothing). The vertex stage maps each
  // stroke onto the ring's band and animates it: a slow shimmer, the Focused family's key
  // glyphs lifted, the breath's band passing through.
  const VS_GLYPH = WAVE_GLSL + ABSORB_GLSL + `
    uniform mat4 u_vp, u_view, u_model; uniform vec2 u_px; uniform float u_width, u_cz, u_radius;
    uniform vec4 u_strokes[120]; uniform float u_rtime, u_shimmer, u_family, u_lift;
    in vec3 a_pos; in vec4 a_i0; in vec4 a_i1; in vec4 a_i2;
    out float v_side; out float v_b; out vec3 v_T; flat out int v_group;
    vec3 polar(float rad, float a, float y) { return vec3(rad * cos(a), y, rad * sin(a)); }
    void main() {
      vec4 st = u_strokes[int(a_i1.w + 0.5) * 5 + int(a_pos.z + 0.5)];
      float rc = a_i0.x, at = a_i0.y, h = a_i0.z, wd = a_i0.w, y = a_i1.x;
      vec3 m0 = polar(rc + st.y * h, at + st.x * wd / rc, y), m1 = polar(rc + st.w * h, at + st.z * wd / rc, y);
      vec4 w0 = u_model * vec4(m0, 1.0), w1 = u_model * vec4(m1, 1.0);
      vec4 c0 = u_vp * w0, c1 = u_vp * w1;
      vec2 s0 = c0.xy / c0.w / u_px, s1 = c1.xy / c1.w / u_px;
      vec2 dir = normalize(s1 - s0 + vec2(1e-5, 0.0));
      vec4 c = mix(c0, c1, a_pos.x);
      vec4 w = mix(w0, w1, a_pos.x);
      c.xy += vec2(-dir.y, dir.x) * a_pos.y * u_width * u_px * c.w;
      float empty = step(dot(st.xy - st.zw, st.xy - st.zw), 1e-8);
      float shimmer = 1.0 + u_shimmer * sin(u_rtime * 0.6 + a_i2.x * 6.2831853);
      v_side = a_pos.y; v_group = int(a_i1.z + 0.5);
      v_b = (1.0 - empty) * u_lift * a_i1.y * shimmer * (1.0 + 0.9 * u_family * a_i2.y) * (1.0 + waveAt(mix(m0, m1, a_pos.x)));
      vec3 vw = (u_view * w).xyz;
      v_T = absorbAt(vw, smoothstep(-1.0, 0.9, (vw.z - u_cz) / u_radius));
      gl_Position = c;
    }`;

  // Camera-facing glow points (nodes, satellites, sparks, stars); kind 1 draws a ring, kind 2
  // an angular corner marker, kind 3 a thin circle (the listening halo), kind 4 thin corner
  // strokes (the confirming frame).
  const VS_SPRITE = WAVE_GLSL + ABSORB_GLSL + `
    uniform mat4 u_proj, u_view, u_model; uniform float u_cz, u_radius, u_time, u_size;
    in vec3 a_pos; in vec4 a_i0; in vec4 a_i1;
    out vec2 v_c; out float v_b; out vec3 v_T; out float v_kind; flat out int v_group;
    void main() {
      vec4 vp = u_view * u_model * vec4(a_i0.xyz, 1.0);
      float front = smoothstep(-1.0, 0.9, (vp.z - u_cz) / u_radius);
      v_T = absorbAt(vp.xyz, front);
      // points twinkle; the angular markers (kind 2) hold steady, so a waiting decision never flickers
      float tw = a_i1.w > 1.5 ? 1.0 : 0.78 + 0.22 * sin(u_time * 1.3 + a_i1.y * 30.0);
      v_b = a_i1.x * tw * (1.0 + waveAt(a_i0.xyz)); v_kind = a_i1.w; v_group = int(a_i1.z + 0.5);
      vp.xy += a_pos.xy * a_i0.w * u_size * mix(0.62, 1.0, front);
      v_c = a_pos.xy;
      gl_Position = u_proj * vp;
    }`;

  const FS_SPRITE = GROUPS + `
    in vec2 v_c; in float v_b; in vec3 v_T; in float v_kind; flat in int v_group;
    out vec4 o;
    void main() {
      float d = length(v_c), shape;
      if (v_kind > 3.5) { // thin corner strokes of a square, like the construct's own lines
        vec2 a = abs(v_c);
        float e = (max(a.x, a.y) - 0.86) / 0.008;
        shape = exp(-e * e) * smoothstep(0.62, 0.68, min(a.x, a.y));
      } else if (v_kind > 2.5) { // a thin circle, a few pixels wide: a line of light, never a disc
        float r = (d - 0.92) / 0.006;
        shape = exp(-r * r);
      } else if (v_kind > 1.5) { // an angular marker: the four corner strokes of a square
        vec2 a = abs(v_c);
        float e = (max(a.x, a.y) - 0.8) / 0.05;
        shape = exp(-e * e) * smoothstep(0.38, 0.46, min(a.x, a.y));
      } else {
        if (d > 1.0) discard;
        float r = (d - 0.7) / 0.07; // squared directly: pow() is undefined for a negative base
        shape = v_kind > 0.5 ? exp(-r * r) : exp(-d * d * 16.0) + exp(-d * d * 3.2) * 0.25;
      }
      o = vec4(u_groupColor[v_group] * u_groupGain[v_group] * shape * v_b * v_T, 1.0);
    }`;

  // Energy ribbons: translucent bands of light along tilted circles. The vertex stage builds
  // the band from its base strip and displaces it with seeded noise (bounded clock, clamped
  // amplitude); the fragment stage gives it soft edges, slow streaks of flow, a faint GGX sheen
  // of the key light (its material's roughness) and its path through the medium. Additive, tested
  // against the structure's depth, so a band passing behind a gimbal is hidden by it.
  const VS_RIBBON = NOISE + ABSORB_GLSL + `
    uniform mat4 u_vp, u_view, u_model; uniform vec4 u_rib; uniform float u_ntime, u_cz, u_radius;
    in vec3 a_pos;
    out float v_u; out float v_v; out vec3 v_T; out vec3 v_world; out vec3 v_n;
    void main() {
      float a = a_pos.x * 6.2831853;
      vec3 radial = vec3(cos(a), 0.0, sin(a)), along = vec3(-sin(a), 0.0, cos(a));
      vec3 across = normalize(mix(vec3(0.0, 1.0, 0.0), radial, 0.55));
      vec3 nrm = normalize(cross(along, across));
      float n1 = vnoise(radial * 2.3 + vec3(u_rib.z, u_ntime * 0.07, 0.0)) - 0.5;
      float n2 = vnoise(radial * 4.1 + vec3(0.0, u_rib.z, u_ntime * 0.11)) - 0.5;
      vec3 disp = clamp((nrm * n1 + across * n2 * 0.5) * 2.0 * u_rib.w, vec3(-u_rib.w), vec3(u_rib.w));
      vec3 p = radial * u_rib.x + across * a_pos.y * u_rib.y + disp;
      vec4 w = u_model * vec4(p, 1.0);
      vec3 vw = (u_view * w).xyz;
      v_T = absorbAt(vw, smoothstep(-1.0, 0.9, (vw.z - u_cz) / u_radius));
      v_u = a_pos.x; v_v = a_pos.y; v_world = w.xyz; v_n = normalize(mat3(u_model) * nrm);
      gl_Position = u_vp * w;
    }`;

  const FS_RIBBON = NOISE + `
    uniform vec3 u_col, u_eye, u_lightDir, u_lightCol; uniform float u_gain, u_opacity, u_rough, u_flowT, u_seed;
    in float v_u; in float v_v; in vec3 v_T; in vec3 v_world; in vec3 v_n;
    out vec4 o;
    void main() {
      // varyings are held to their ranges: a ribbon passing beside the eye cannot overshoot
      float vv = clamp(v_v, -1.0, 1.0), edge = (1.0 - vv * vv); edge *= edge;
      float streak = 0.5 + 0.5 * vnoise(vec3(v_u * 46.0 - u_flowT, vv * 1.7, u_seed));
      vec3 toEye = u_eye - v_world; float near = smoothstep(0.15, 0.7, length(toEye)); // fades beside the eye
      vec3 V = toEye / max(length(toEye), 1e-3), L = -u_lightDir, H = normalize(L + V + vec3(0.0, 1e-4, 0.0));
      float nh = abs(dot(normalize(v_n), H)), a2 = u_rough * u_rough * u_rough * u_rough;
      float den = nh * nh * (a2 - 1.0) + 1.0, D = a2 / (3.14159265 * den * den);
      vec3 sheen = u_lightCol * min(D, 40.0) * 0.04 * 0.02;
      o = vec4((u_col * u_gain * streak + sheen) * edge * near * u_opacity * clamp(v_T, 0.0, 1.0), 1.0);
    }`;

  // The structure: lit, opaque, physically based. One program serves the bands (normal and
  // roughness mapped) and the studs (instanced: an angle, a radius, a height and a material
  // index each). It is drawn three ways: into the key light's shadow map (depth only), into the
  // normal-depth buffer that SSAO reads, and lit into the scene.
  const VS_SOLID = `
    uniform mat4 u_vp, u_model; uniform float u_inst;
    in vec3 a_pos; in vec3 a_nrm; in vec4 a_extra; in vec4 a_i0;
    out vec3 v_world; out vec3 v_n; out vec3 v_t; out vec2 v_uv; out float v_ao; out float v_face; flat out float v_mat;
    void main() {
      vec3 p = a_pos, n = a_nrm;
      if (u_inst > 0.5) { // a stud: turned about the band's axis to its angle and set on the band
        float c = cos(a_i0.x), s = sin(a_i0.x);
        vec3 q = vec3(p.x + a_i0.y, p.y + a_i0.z, p.z);
        p = vec3(c * q.x - s * q.z, q.y, s * q.x + c * q.z);
        n = vec3(c * n.x - s * n.z, n.y, s * n.x + c * n.z);
      }
      vec3 t = normalize(vec3(-p.z, 0.0, p.x) + vec3(1e-5, 0.0, 0.0));
      vec4 w = u_model * vec4(p, 1.0);
      v_world = w.xyz; v_n = normalize(mat3(u_model) * n); v_t = normalize(mat3(u_model) * t);
      v_uv = a_extra.xy; v_ao = a_extra.z; v_face = a_extra.w; v_mat = u_inst > 0.5 ? a_i0.w : 0.0;
      gl_Position = u_vp * w;
    }`;

  const FS_CAST = `void main() {}`; // depth only: the key light's shadow map

  const FS_GBUF = `
    uniform mat4 u_view;
    in vec3 v_world; in vec3 v_n; in vec3 v_t; in vec2 v_uv; in float v_ao; in float v_face; flat in float v_mat;
    out vec4 o;
    void main() { vec4 v = u_view * vec4(v_world, 1.0); o = vec4(normalize(mat3(u_view) * v_n), -v.z); }`;

  // Cook-Torrance (GGX distribution, Smith-Schlick geometry, Schlick Fresnel) for the key and
  // fill lights and the nucleus; the key light through its shadow map (3 x 3 PCF on full),
  // ambient light through SSAO (or the local occlusion term). The engraved runes in the
  // roughness map glow faintly with the core's light, a glow that travels along the band.
  const FS_SOLID = `
    uniform float u_inst;
    uniform vec3 u_base[2]; uniform vec4 u_mat[2]; // metallic, roughness, emissive, opacity
    uniform vec3 u_emit, u_accentEmit, u_eye, u_lightDir, u_lightCol, u_fillDir, u_fillCol, u_corePos, u_coreLight, u_ambient, u_rimCol;
    uniform float u_maps, u_useShadow, u_pcf, u_useAO, u_rtime, u_uvRepeat; uniform vec2 u_lit;
    uniform vec3 u_edgeCol, u_runCol, u_run; // a band's rim light; its highlight: place, width, strength
    uniform vec2 u_screen, u_shadowTexel;
    uniform mat4 u_lightVP;
    uniform sampler2D u_normalMap, u_roughMap, u_ao;
    uniform highp sampler2DShadow u_shadowMap;
    in vec3 v_world; in vec3 v_n; in vec3 v_t; in vec2 v_uv; in float v_ao; in float v_face; flat in float v_mat;
    out vec4 o;
    const float PI = 3.14159265;
    float ggx(float nh, float r) { float a2 = r * r * r * r, d = nh * nh * (a2 - 1.0) + 1.0; return a2 / (PI * d * d); }
    float smith(float nv, float nl, float r) { float k = (r + 1.0) * (r + 1.0) / 8.0;
      return (nv / (nv * (1.0 - k) + k)) * (nl / (nl * (1.0 - k) + k)); }
    vec3 brdf(vec3 n, vec3 v, vec3 l, vec3 base, float metal, float rough) {
      float nl = max(dot(n, l), 0.0), nv = max(dot(n, v), 1e-3);
      if (nl <= 0.0) return vec3(0.0);
      vec3 h = normalize(l + v), f0 = mix(vec3(0.04), base, metal);
      float fr = 1.0 - clamp(dot(h, v), 0.0, 1.0), fr2 = fr * fr; // Schlick, multiplied out: never pow() of a negative
      vec3 F = f0 + (1.0 - f0) * fr2 * fr2 * fr;
      vec3 spec = ggx(max(dot(n, h), 0.0), rough) * smith(nv, nl, rough) * F / (4.0 * nv * nl + 1e-4);
      vec3 diff = (1.0 - F) * (1.0 - metal) * base / PI;
      return (diff + spec) * nl;
    }
    float shadowAt(vec3 w, vec3 n) {
      if (u_useShadow < 0.5) return 1.0;
      vec4 l = u_lightVP * vec4(w + n * 0.012, 1.0);
      vec3 c = l.xyz / l.w * 0.5 + 0.5;
      if (c.x <= 0.0 || c.x >= 1.0 || c.y <= 0.0 || c.y >= 1.0 || c.z >= 1.0) return 1.0;
      float bias = 0.0015;
      if (u_pcf < 0.5) return texture(u_shadowMap, vec3(c.xy, c.z - bias));
      float s = 0.0;
      for (int x = -1; x <= 1; x++) for (int y = -1; y <= 1; y++)
        s += texture(u_shadowMap, vec3(c.xy + vec2(x, y) * u_shadowTexel, c.z - bias));
      return s / 9.0;
    }
    void main() {
      int m = int(v_mat + 0.5);
      vec3 base = u_base[m]; float metal = u_mat[m].x, rough = u_mat[m].y;
      vec3 n = normalize(v_n);
      vec2 uv = vec2(v_uv.x * u_uvRepeat, v_uv.y);
      float engraved = 0.0;
      if (u_maps > 0.5 && v_face < 0.5 && m == 0) { // the bands' flat faces: engraved and brushed
        vec3 t = normalize(v_t - n * dot(v_t, n)), b = cross(n, t);
        vec3 tn = texture(u_normalMap, uv).xyz * 2.0 - 1.0;
        n = normalize(t * tn.x + b * tn.y + n * tn.z);
        vec2 rm = texture(u_roughMap, uv).rg;
        rough = clamp(rough * (0.6 + 0.8 * rm.r), 0.04, 1.0); engraved = rm.g;
      }
      vec3 v = normalize(u_eye - v_world);
      if (dot(n, v) < 0.0) n = -n; // thin bands are seen from both sides
      vec3 c = brdf(n, v, -u_lightDir, base, metal, rough) * u_lightCol * shadowAt(v_world, n);
      c += brdf(n, v, -u_fillDir, base, metal, rough) * u_fillCol;
      vec3 toCore = u_corePos - v_world; float d2 = dot(toCore, toCore);
      c += brdf(n, v, toCore * inversesqrt(d2), base, metal, rough) * u_coreLight / (1.0 + 4.0 * d2);
      float ao = v_ao * (u_useAO > 0.5 ? texture(u_ao, gl_FragCoord.xy / u_screen).r : 1.0);
      c += u_ambient * base * ao * 4.0 + u_ambient * ao * 0.5;
      float rim = 1.0 - clamp(dot(n, v), 0.0, 1.0); c += u_rimCol * rim * rim * rim * ao; // a cool rim on the edges
      float travel = 0.55 + 0.45 * sin(uv.x * 6.2831853 * 0.5 - u_rtime * 0.6);
      c += u_emit * u_mat[m].z * smoothstep(0.35, 0.8, engraved) * travel;
      // A band's own light (never its studs'): along its borders, with a soft sheen on the metal,
      // and one highlight that travels round it. u_lit: how bright the metal is (an error dims
      // it), and how far its reflections take the state's colour. Reflections are held below
      // white on a band, whichever way it swings toward the light.
      c *= u_lit.x;
      if (u_inst < 0.5) {
        if (u_run.y > 0.0) {
          float lum = dot(c, vec3(0.2126, 0.7152, 0.0722));
          c = mix(c, lum * u_edgeCol / max(max(u_edgeCol.r, max(u_edgeCol.g, u_edgeCol.b)), 1e-3), u_lit.y) / (1.0 + 1.1 * lum);
        }
        float side = abs(v_uv.y * 2.0 - 1.0);
        float border = v_face > 0.5 ? 0.3 + 0.6 * side * side : smoothstep(0.5, 1.0, side) + 0.08;
        float away = abs(fract(v_uv.x - u_run.x + 0.5) - 0.5);
        c += (u_edgeCol + u_runCol * u_run.z * (1.0 - smoothstep(0.0, max(u_run.y, 1e-3), away))) * border;
      }
      c += u_accentEmit * float(m);
      o = vec4(c * u_mat[m].w, 1.0);
    }`;

  // Screen-space ambient occlusion over the structure's normal-depth buffer: a fixed, seeded
  // hemisphere kernel turned per pixel, a range check so distant layers never darken each other.
  const FS_SSAO = `
    uniform sampler2D u_g; uniform vec3 u_kernel[12]; uniform int u_samples; uniform vec2 u_tanHalf; uniform float u_aoRadius;
    in vec2 v_uv; out vec4 o;
    vec3 viewPos(vec2 uv, float z) { vec2 ndc = uv * 2.0 - 1.0; return vec3(ndc * u_tanHalf * z, -z); }
    void main() {
      vec4 g = texture(u_g, v_uv);
      if (g.w <= 0.0) { o = vec4(1.0); return; }
      vec3 n = normalize(g.xyz), p = viewPos(v_uv, g.w);
      float r0 = fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715)))) * 6.2831853;
      vec3 rv = vec3(cos(r0), sin(r0), 0.0);
      vec3 t = normalize(rv - n * dot(rv, n)), b = cross(n, t);
      float occ = 0.0;
      for (int i = 0; i < 12; i++) {
        if (i >= u_samples) break;
        vec3 sp = p + (t * u_kernel[i].x + b * u_kernel[i].y + n * u_kernel[i].z) * u_aoRadius;
        vec2 suv = (sp.xy / -sp.z) / u_tanHalf * 0.5 + 0.5;
        float sz = texture(u_g, suv).w;
        if (sz <= 0.0) continue;
        float range = smoothstep(0.0, 1.0, u_aoRadius / abs(g.w - sz));
        occ += (sz < -sp.z - 0.004 ? 1.0 : 0.0) * range;
      }
      float ao = 1.0 - 0.85 * occ / float(max(u_samples, 1));
      o = vec4(vec3(ao), 1.0);
    }`;

  // Volumetric light: the key light's shaft through the core, ray-marched in a bounded
  // cylinder around the core (radius, half-length), with the shadow map at each step, so the
  // gimbals cut their shadows into it, and Henyey-Greenstein forward scattering toward you. Each
  // ray ends at the structure's surface where there is one. With no steps (the fallback), the
  // same shaft is integrated analytically, without shadows or noise.
  const FS_VOLUME = NOISE + `
    uniform mat4 u_invVP, u_lightVP; uniform vec3 u_eye, u_lightDir, u_center, u_beamCol, u_camFwd;
    uniform vec4 u_beam; uniform int u_steps; uniform float u_ntime, u_useShadow, u_useDepth;
    uniform highp sampler2DShadow u_shadowMap; uniform sampler2D u_g;
    in vec2 v_uv; out vec4 o;
    float hg(float c, float g) { float g2 = g * g; return (1.0 - g2) / (12.566371 * pow(max(1.0 + g2 - 2.0 * g * c, 1e-3), 1.5)); }
    void main() {
      vec4 far = u_invVP * vec4(v_uv * 2.0 - 1.0, 1.0, 1.0);
      vec3 d = normalize(far.xyz / far.w - u_eye), L = normalize(u_lightDir), oc = u_eye - u_center;
      vec3 dp = d - L * dot(d, L), op = oc - L * dot(oc, L);
      float a = dot(dp, dp), bb = 2.0 * dot(dp, op), cc = dot(op, op) - u_beam.x * u_beam.x, disc = bb * bb - 4.0 * a * cc;
      if (disc <= 0.0 || a < 1e-6) { o = vec4(0.0, 0.0, 0.0, 1.0); return; }
      float sq = sqrt(disc), t0 = (-bb - sq) / (2.0 * a), t1 = (-bb + sq) / (2.0 * a);
      float s0 = dot(oc, L), sd = dot(d, L);
      if (abs(sd) > 1e-4) { float ta = (-u_beam.y - s0) / sd, tb = (u_beam.y - s0) / sd;
        t0 = max(t0, min(ta, tb)); t1 = min(t1, max(ta, tb)); }
      t0 = max(t0, 0.0);
      if (u_useDepth > 0.5) { float z = texture(u_g, v_uv).w; if (z > 0.0) t1 = min(t1, z / max(dot(d, u_camFwd), 1e-3)); }
      if (t1 <= t0) { o = vec4(0.0, 0.0, 0.0, 1.0); return; }
      float phase = hg(dot(L, -d), u_beam.w);
      if (u_steps <= 0) { // analytic: the chord's length through the shaft, at its middle's density
        vec3 m = u_eye + d * (0.5 * (t0 + t1)) - u_center; vec3 mp = m - L * dot(m, L);
        float prof = exp(-3.0 * dot(mp, mp) / (u_beam.x * u_beam.x));
        float s = clamp(dot(m, L) / u_beam.y, -1.0, 1.0), ends = (1.0 - s * s) * (1.0 - s * s); // fades out along the shaft, as the march does
        float len = (t1 - t0) * u_beam.z * prof, acc = len * exp(-len * 0.25);             // with the march's self-absorption
        o = vec4(u_beamCol * acc * ends * phase * 0.45, 1.0); return;
      }
      float dt = (t1 - t0) / float(u_steps);
      float j = fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715))));
      float T = 1.0; vec3 acc = vec3(0.0);
      for (int i = 0; i < 32; i++) {
        if (i >= u_steps) break;
        vec3 p = u_eye + d * (t0 + (float(i) + j) * dt), q = p - u_center;
        float s = dot(q, L) / u_beam.y; vec3 qp = q - L * dot(q, L);
        float dens = u_beam.z * exp(-3.0 * dot(qp, qp) / (u_beam.x * u_beam.x)) * (1.0 - s * s) * (1.0 - s * s);
        dens *= 0.6 + 0.4 * vnoise(p * 2.2 + vec3(0.0, u_ntime * 0.05, 0.0));
        float vis = 1.0;
        if (u_useShadow > 0.5) { vec4 l = u_lightVP * vec4(p, 1.0); vec3 c = l.xyz / l.w * 0.5 + 0.5;
          if (c.x > 0.0 && c.x < 1.0 && c.y > 0.0 && c.y < 1.0 && c.z < 1.0) vis = texture(u_shadowMap, vec3(c.xy, c.z - 0.002)); }
        acc += T * dens * vis * dt;
        T *= exp(-dens * dt * 0.5);
      }
      o = vec4(u_beamCol * acc * phase, 1.0);
    }`;

  const VS_FULL = `
    out vec2 v_uv;
    void main() {
      vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
      v_uv = p; gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
    }`;

  // Deep space around the core: a blue-black volume, a wide distant light field centred on
  // the core, slow layered haze and one colder light far off. Everything is radial or
  // noise-shaped: there is no gradient band, so there is no horizon and nothing to stand on.
  const FS_SPACE = NOISE + `
    uniform vec3 u_coreCol, u_warm; uniform float u_aspect, u_time, u_detail; uniform vec2 u_center, u_shift;
    in vec2 v_uv; out vec4 o;
    void main() {
      vec2 p = (v_uv - u_center) * vec2(u_aspect, 1.0);
      float r2 = dot(p, p);
      vec3 c = vec3(0.0009, 0.0013, 0.0032);                       // near-black navy
      c += vec3(0.0026, 0.0044, 0.0110) * exp(-r2 * 0.75);           // gentle central contrast
      c += u_coreCol * 0.012 * exp(-r2 * 3.2);                       // a soft light behind the core
      // faint distant dust: low-frequency nebula, slightly violet in its cores, never a subject
      vec2 nq = (v_uv + u_shift * 0.5) * vec2(u_aspect, 1.0);
      if (u_detail > 0.5) { // the dust and the fine haze are skipped in the fallback tier: each is a full-screen fbm
        float neb = fbm(vec3(nq * 0.9 + 11.0, u_time * 0.006));
        c += mix(vec3(0.0016, 0.0024, 0.0060), vec3(0.0030, 0.0022, 0.0060), smoothstep(0.55, 0.8, neb)) * smoothstep(0.45, 0.85, neb);
      }
      vec2 q = (v_uv + u_shift) * vec2(u_aspect, 1.0);
      float h1 = fbm(vec3(q * 1.6, u_time * 0.012));
      float h2 = u_detail > 0.5 ? fbm(vec3(q * 3.4 + 7.0, u_time * 0.020 + 3.0)) : 0.5;
      float haze = smoothstep(0.38, 0.85, h1) * 0.7 + smoothstep(0.50, 0.95, h2) * 0.3;
      float veil = exp(-r2 * 0.9) * 0.75 + 0.25;
      c += mix(vec3(0.0050, 0.0080, 0.0170), u_coreCol * 0.016, 0.35) * haze * veil;
      vec2 far = (v_uv - vec2(0.20, 0.80)) * vec2(u_aspect, 1.0);
      c += vec3(0.0022, 0.0034, 0.0080) * exp(-dot(far, far) * 2.0);
      c += u_warm * 0.014 * exp(-r2 * 3.5);
      o = vec4(c, 1.0);
    }`;

  // Bloom's bright pass: brightness above `cut` passes, through a soft knee of width `knee`.
  const FS_BRIGHT = `
    uniform sampler2D u_src; uniform vec2 u_texel; uniform float u_thresh, u_knee;
    in vec2 v_uv; out vec4 o;
    void main() {
      // each tap is capped, so no single spike of light is smeared into a halo by the blur
      vec3 c = (min(texture(u_src, v_uv + u_texel * vec2(-1, -1)).rgb, 16.0) + min(texture(u_src, v_uv + u_texel * vec2(1, -1)).rgb, 16.0)
              + min(texture(u_src, v_uv + u_texel * vec2(-1, 1)).rgb, 16.0) + min(texture(u_src, v_uv + u_texel * vec2(1, 1)).rgb, 16.0)) * 0.25;
      c = max(c, 0.0);
      float lum = max(c.r, max(c.g, c.b));
      o = vec4(c * smoothstep(u_thresh, u_thresh + u_knee, lum), 1.0);
    }`;

  const FS_BLUR = `
    uniform sampler2D u_src; uniform vec2 u_dir;
    in vec2 v_uv; out vec4 o;
    void main() {
      vec3 c = texture(u_src, v_uv).rgb * 0.227027;
      c += (texture(u_src, v_uv + u_dir * 1.3846).rgb + texture(u_src, v_uv - u_dir * 1.3846).rgb) * 0.316216;
      c += (texture(u_src, v_uv + u_dir * 3.2308).rgb + texture(u_src, v_uv - u_dir * 3.2308).rgb) * 0.070270;
      o = vec4(c, 1.0);
    }`;

  const FS_COPY = `uniform sampler2D u_src; in vec2 v_uv; out vec4 o; void main() { o = texture(u_src, v_uv); }`;

  // The composite: scene, bloom and the light beam; then ACES (Narkowicz's fit of the ACES
  // filmic curve), blended with a hue-preserving form of the same curve, so a colour keeps its
  // hue as it brightens (vermilion stays vermilion, pale glyphs stay pale rather than clipping
  // to white); then a restrained grade: shadows lifted toward navy, highlights cooled a touch,
  // saturation per state, a soft vignette, gamma and a little dither.
  const TONE_GLSL = `
    float acesC(float x) { return clamp((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0); }
    vec3 aces(vec3 x) { return clamp((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0); }
    vec3 tone(vec3 c, float keep) {
      float m = max(c.r, max(c.g, c.b));
      vec3 hue = m > 1e-5 ? c * (acesC(m) / m) : vec3(0.0);
      return mix(aces(c), hue, keep);
    }`;
  const TONE = { keep: 0.75, lift: [0.0004, 0.0007, 0.0016], gain: [0.98, 1.0, 1.03] };

  const FS_COMPOSITE = TONE_GLSL + `
    uniform sampler2D u_scene, u_bloomA, u_bloomB, u_volume;
    uniform float u_bloom, u_bloomB_on, u_exposure, u_sat, u_volumeGain, u_keep;
    uniform vec3 u_lift, u_gain;
    in vec2 v_uv; out vec4 o;
    void main() {
      vec3 c = texture(u_scene, v_uv).rgb;
      c += (texture(u_bloomA, v_uv).rgb * 0.6 + texture(u_bloomB, v_uv).rgb * u_bloomB_on) * u_bloom;
      c += texture(u_volume, v_uv).rgb * u_volumeGain;
      c = tone(c * u_exposure, u_keep);
      c = c * u_gain + u_lift * (1.0 - c);
      float l = dot(c, vec3(0.2126, 0.7152, 0.0722));
      c = mix(vec3(l), c, u_sat);
      vec2 q = v_uv - 0.5;
      c *= clamp(1.0 - dot(q, q) * 1.25, 0.0, 1.0); // darker corners
      c = pow(max(min(c, 1.0), 0.0), vec3(1.0 / 2.2)); // gamma, on a base that can never be negative
      float n = fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453);
      o = vec4(c + (n - 0.5) / 255.0, 1.0);
    }`;

  /* --- one core ---------------------------------------------------------------------------------- */
  // opts: canvas (required); status, the element that carries the core's data-* report
  // (default: the canvas); labels, a layer for the items' label buttons; nodes, [{ id, label,
  // kind, aria, alert, review, orbit }]; focus, the item Focused leads with; state, a presence
  // state; still; time; orient [yaw, pitch] and pointer [x, y] for review; hook (default true),
  // whether "kaguya:voice" events are received; onSelect(id, was), onChange(info) and
  // onFrame(now, previous) for the page.
  function create(opts) {
    const canvas = opts.canvas;
    const status = opts.status || canvas; // the core's report, for the page, review and tests
    const ui = { executing: false,
      // the presence state (views.presence); the voice state is kept apart, in `voice`
      state: PRESENCE_STATES.includes(opts.state) ? opts.state : "calm",
      still: !!opts.still,
      hover: null,
      selected: null,
    };
    let time = Number(opts.time) || 0;
    // How much of the scene a narrow frame keeps in view, in view units across half its width:
    // the study keeps its wide outer ring (3.3); the live page frames the core and its items.
    const fit = Number(opts.fit) > 0 ? Number(opts.fit) : 2.9;
    // Rotation and orbit travel accumulate, so changing state never makes anything jump.
    let spinAcc = (time * STATES[ui.state].spin) % WRAP, orbitAcc = (time * STATES[ui.state].orbit * 3.0) % WRAP;
    let voiceAcc = 0; // the extra turn speaking, or thinking the other way, gives one ring family
    let swayAcc = 0;  // the phase of that family's sway while thinking
    let sweepAcc = 0, stepAcc = 0, goldAcc = 0; // the passing light; the steps and the gold of Executing
    // The two large bands: their phases (moved only by the loop), what is drawn of each, and
    // their matrices, all written in place. `mix` is the eased share of each effect, kept
    // apart from the look so that Paused leaves the bands exactly as they stood.
    const swingAt = time * (STATES[ui.state].spin > 0 ? 1 : 0), FULL = Math.PI * 2;
    const swing = [0, 1].map((i) => ({
      turnAcc: (BAND_START[i] + swingAt * BAND_ROWS.rest.turn[i]) % FULL, rollAcc: 0, nodAcc: (swingAt * NOD_RATE[i]) % FULL, runAcc: 0,
      turn: 0, tilt: 0, open: 1, glow: 0, edge: 0, edgeCol: [0, 0, 0], runCol: [0, 0, 0], model: new Float32Array(16) }));
    const mix = { rest: 1, receive: 0, converge: 0, speak: 0, confirm: 0, execute: 0, fault: 0 };
    const bandModels = {};
    // Three poses of the construct, written in place each frame: the seals, the rings, and the
    // family that sways. `glyphCol` is the runes' and axis's light, also reused.
    const POSE = { seal: new Float32Array(16), ring: new Float32Array(16), family: new Float32Array(16) };
    const signature = { reach: 1, seal: 1, sway: 0, step: 0, sweep: 0, glyph: [0, 0, 0], tint: [0, 0, 0] };
    // out = m, turned by `a` about its own axis and scaled by `s`
    function pose(out, m, s, a) {
      const c = Math.cos(a) * s, d = Math.sin(a) * s;
      for (let i = 0; i < 4; i++) {
        out[i] = m[i] * c - m[8 + i] * d;
        out[4 + i] = m[4 + i] * s;
        out[8 + i] = m[i] * d + m[8 + i] * c;
        out[12 + i] = m[12 + i];
      }
    }
    function blend(out, from, to, t) { for (let i = 0; i < 3; i++) out[i] = from[i] + (to[i] - from[i]) * t; }
    let beat = ((time * Math.PI * 2) / STATES[ui.state].period) % (Math.PI * 2); // breath phase
    let frames = 0;
    // Shader clocks: the noise clock runs faster while Thinking stirs the lattice; both stop
    // with everything else when nothing may move, and both stay bounded.
    let noiseAcc = time % (2 * NOISE_SPAN), runeAcc = time % RUNE_WRAP;
    const ntime = () => NOISE_SPAN - Math.abs(noiseAcc - NOISE_SPAN);
    const latticeDisp = () => DISPLACE.lattice + DISPLACE.stir * look.stir + SPEAK_STIR * look.speak * speech.env;
    // Bloom's controls (opts.bloom: { cut, gain }), checked once.
    const bloomOpt = opts.bloom || {};
    const bloomCut = Number.isFinite(Number(bloomOpt.cut)) && bloomOpt.cut !== undefined
      ? Math.min(2, Math.max(0.2, Number(bloomOpt.cut))) : BLOOM.cut;
    const bloomGain = Number.isFinite(Number(bloomOpt.gain)) && bloomOpt.gain !== undefined
      ? Math.min(2, Math.max(0, Number(bloomOpt.gain))) : BLOOM.gain;
    let beatOdd = 0; // every other breath, for the thinking band's direction
    // The voice session's state, as its latest accepted event reported it. `sample` marks
    // events made by this page's sample controls rather than received through the hook.
    const voice = { held: false, state: "idle", profile: "", correlation: "", speaking: false, outcome: "",
      sample: false, accepted: 0, rejected: 0, last: "" };
    // Timing from the provider, if it gave any: times and fixed kinds only, never words. Kept
    // in fixed arrays, so a speech never allocates per frame. Visemes are kept for a future
    // renderer and reported, never drawn: lip positions are not guessed.
    const speech = { times: new Float32Array(MAX_MARKS), kinds: new Uint8Array(MAX_MARKS), count: 0,
      vTimes: new Float32Array(MAX_MARKS), vClass: new Uint8Array(MAX_MARKS), vCount: 0, vCursor: 0,
      clock: 0, duration: 0, cursor: 0, env: 0 };
    const look = Object.assign({}, STATES[ui.state], { core: STATES[ui.state].core.slice() });
    const parallax = { x: 0, y: 0, tx: 0, ty: 0 };
    if (opts.pointer) {
      const [px, py] = opts.pointer.map(Number);
      parallax.tx = parallax.x = px || 0; parallax.ty = parallax.y = py || 0;
    }
    const clampPitch = (p) => Math.max(-PITCH_LIMIT, Math.min(PITCH_LIMIT, p));
    // yaw/pitch are drawn; goalYaw/goalPitch are where the owner turned it; vy/vp is the coast.
    const orient = { yaw: 0, pitch: 0, goalYaw: 0, goalPitch: 0, vy: 0, vp: 0 };
    if (opts.orient) { // degrees, for review and screenshots
      const [oy, op] = opts.orient.map(Number);
      orient.yaw = orient.goalYaw = ((oy || 0) * Math.PI) / 180;
      orient.pitch = orient.goalPitch = clampPitch(((op || 0) * Math.PI) / 180);
    }
    const drag = { id: null, x0: 0, y0: 0, x: 0, y: 0, t: 0, moved: false, suppressClick: false };
    const projected = {}; // node id -> {x, y, front} in CSS pixels
    const nodeGain = {};  // eased highlight per node
    // The items, as the page gave them: copied, bounded and given their orbits.
    let nodes = [], defaultFocus = null;
    const stats = { nonFinite: 0 };
    function prepare(list) {
      return (Array.isArray(list) ? list : []).slice(0, MAX_NODES).map((n, i) => {
        const orbit = n.orbit || ORBITS[i];
        return { id: String(n.id), label: String(n.label || ""), kind: String(n.kind || ""),
          aria: String(n.aria || n.label || ""), alert: !!n.alert, review: !!n.review,
          orbit, basis: orbitBasis(orbit), world: CORE };
      });
    }

    const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, premultipliedAlpha: false,
      preserveDrawingBuffer: true, powerPreference: "high-performance" });
    if (!gl) {
      status.dataset.gl = "unavailable";
      return null;
    }
    status.dataset.gl = "webgl2";
    let floatOK = false, FMT = null; // set by createGPU(), again after a context restore
    // Every listener this core adds, so destroy() removes each of them, and none is added twice.
    const listening = new AbortController(), on = { signal: listening.signal };

    /* --- programs ----------------------------------------------------------------------------------- */
    // The basic programs are required (without them the core returns null and the page shows
    // its fallback). Each of the others is tried on its own: if one will not compile here, its
    // feature is left out, the core says which (data-shaders) and why (data-shader-error), and
    // the same layers are drawn the simpler way.
    let P = null;
    const shaderFailures = [];
    function tryProgram(vs, fs, name) {
      try { return program(gl, vs, fs, name); } catch (error) {
        shaderFailures.push(name);
        status.dataset.shaderError = String(error.message || error).slice(0, 300);
        return null;
      }
    }
    const createPrograms = () => {
      shaderFailures.length = 0;
      P = {
        line: program(gl, VS_LINE, FS_LINE, "line"),
        sprite: program(gl, VS_SPRITE, FS_SPRITE, "sprite"),
        space: program(gl, VS_FULL, FS_SPACE, "space"),
        bright: program(gl, VS_FULL, FS_BRIGHT, "bright"),
        blur: program(gl, VS_FULL, FS_BLUR, "blur"),
        copy: program(gl, VS_FULL, FS_COPY, "copy"),
        composite: program(gl, VS_FULL, FS_COMPOSITE, "composite"),
        glyph: tryProgram(VS_GLYPH, FS_LINE, "glyph"),
        ribbon: tryProgram(VS_RIBBON, FS_RIBBON, "ribbon"),
        solid: tryProgram(VS_SOLID, FS_SOLID, "solid"),
        cast: tryProgram(VS_SOLID, FS_CAST, "cast"),
        gbuf: tryProgram(VS_SOLID, FS_GBUF, "gbuf"),
        ssao: tryProgram(VS_FULL, FS_SSAO, "ssao"),
        volume: tryProgram(VS_FULL, FS_VOLUME, "volume"),
      };
      status.dataset.shaders = shaderFailures.length ? `fallback: ${shaderFailures.join(" ")}` : "ok";
      return P;
    };

    /* --- geometry ----------------------------------------------------------------------------------- */
    const rand = rng(20261222);
    const QUAD_LINE = [0, -1, 0, 1, -1, 0, 1, 1, 0, 0, -1, 0, 1, 1, 0, 0, 1, 0];
    const QUAD = [-1, -1, 0, 1, -1, 0, 1, 1, 0, -1, -1, 0, 1, 1, 0, -1, 1, 0];

    function lineMesh(segments) { // [[p0, p1, brightness, group], ...]
      const i0 = [], i1 = [];
      for (const [a, b, br, g] of segments) { i0.push(...a, br); i1.push(...b, g); }
      return mesh(gl, { a_pos: [QUAD_LINE, 3] }, null, { a_i0: [i0, 4], a_i1: [i1, 4] });
    }
    function spriteMesh(points) { // [[p, size, brightness, phase, group, kind], ...]
      const i0 = [], i1 = [];
      for (const [p, s, br, ph, g, k] of points) { i0.push(...p, s); i1.push(br, ph, g, k || 0); }
      return mesh(gl, { a_pos: [QUAD, 3] }, null, { a_i0: [i0, 4], a_i1: [i1, 4] });
    }
    let single = null; // the one-quad mesh for single sprites

    // --- the runic construct ---------------------------------------------------------------------
    // An invented runic alphabet: each glyph is a stem and one to three branches, hooks or a
    // crossbar between points of a 3 x 4 grid, generated from a fixed seed. Nothing is drawn
    // from a font or an existing script.
    function makeGlyphs(count, r) {
      const pt = (col, row) => [col / 2 - 0.5, row / 3 - 0.5]; // u across, v up the cell
      const glyphs = [];
      for (let i = 0; i < count; i++) {
        const stem = Math.floor(r() * 3);
        const strokes = [[pt(stem, 0), pt(stem, 3)]];
        const branches = 1 + Math.floor(r() * 3);
        for (let k = 0; k < branches; k++) {
          const row = Math.floor(r() * 4);
          const to = Math.min(3, Math.max(0, row + (r() < 0.5 ? -1 : 1)));
          strokes.push([pt(stem, row), pt((stem + 1 + Math.floor(r() * 2)) % 3, to)]);
        }
        if (r() < 0.3) { const row = 1 + Math.floor(r() * 2); strokes.push([pt(0, row), pt(2, row)]); }
        glyphs.push(strokes);
      }
      return glyphs;
    }
    const GLYPHS = makeGlyphs(24, rand);

    // Seals stacked along the axis (concentric magic circles at different depths; they turn
    // about the axis), and rings tilted into other planes (they turn about their own normals).
    // Every ring is built flat in its own x-z plane; its orientation is applied when drawn.
    const SEALS = [
      { name: "heart", y: 0.0, r: 0.76, band: 0.16, glyphs: 16, ticks: 72, outerTicks: 144, star: [12, 5],
        inner: [0.24, 0.32], spokes: [12, 0.42, 0.50], marks: [3, 11], speed: 1.0, seed: 1, sparks: 4, tier: 1 },
      { name: "crown", y: 0.42, r: 0.42, band: 0.09, glyphs: 12, ticks: 36, star: [4, 1], inner: [0.13],
        speed: -1.6, seed: 5, sparks: 1, tier: 1 },
      { name: "root", y: -0.42, r: 0.42, band: 0.09, glyphs: 12, ticks: 36, star: [3, 1], inner: [0.13],
        speed: 2.1, seed: 9, sparks: 1, tier: 1 },
      { name: "pupil", y: 0.0, r: 0.40, band: 0.05, glyphs: 10, polygon: [4, 0.21], speed: -2.6, seed: 25, tier: 2 },
      { name: "upper", y: 0.74, r: 0.24, ticks: 12, star: [3, 1], speed: 3.0, seed: 29, sparks: 1, tier: 2 },
      { name: "lower", y: -0.74, r: 0.24, ticks: 12, star: [5, 2], speed: -2.4, seed: 33, sparks: 1, tier: 2 },
      { name: "rim", arc: 0.62, y: 0.0, r: 1.22, band: 0.055, glyphs: 40, ticks: 120, speed: 0.3, seed: 37, tier: 3 },
      { name: "drift", arc: 0.5, y: 0.2, r: 0.9, dashes: 72, ticks: 60, speed: -0.55, seed: 41, tier: 3 },
      { name: "veil", y: 0.58, r: 0.58, band: 0.07, glyphs: 14, ticks: 28, star: [6, 1], speed: 1.25, seed: 73, tier: 2 },
      { name: "underveil", y: -0.58, r: 0.58, band: 0.07, glyphs: 14, polygon: [6, 0.44], speed: -1.35, seed: 77, tier: 2 },
      { name: "corona", arc: 0.55, y: 0.0, r: 1.52, band: 0.05, glyphs: 48, ticks: 96, speed: 0.2, seed: 81, tier: 3 },
    ];
    const RINGS = [
      { name: "script", r: 0.98, band: 0.12, glyphs: 20, tilt: 1.05, roll: 0.30, speed: 0.7, seed: 13, sparks: 3, tier: 1, family: true },
      { name: "current", r: 1.08, dashes: 120, tilt: -0.85, roll: -0.55, speed: -1.1, seed: 17, path: true, tier: 1 },
      { name: "measure", r: 0.84, ticks: 48, tilt: 0.40, roll: 1.30, speed: 1.4, seed: 21, tier: 2 },
      { name: "meridian", r: 0.62, band: 0.06, glyphs: 8, tilt: 1.45, roll: 0.0, speed: -0.9, seed: 49, sparks: 2, tier: 2, family: true },
      { name: "fine", r: 0.90, tilt: -0.35, roll: 0.95, speed: 1.9, seed: 53, sparks: 5, tier: 2 },
      { name: "outer", arc: 0.6, r: 1.32, band: 0.07, glyphs: 30, tilt: 0.62, roll: -1.05, speed: 0.45, seed: 45, tier: 3 },
      { name: "ecliptic", arc: 0.45, r: 1.46, dashes: 96, tilt: 1.25, roll: 0.75, speed: -0.35, seed: 85, tier: 3 },
      { name: "vector", r: 0.72, ticks: 36, tilt: -1.0, roll: 1.6, speed: 2.3, seed: 89, tier: 2 },
      { name: "cipher", r: 1.18, band: 0.08, glyphs: 24, tilt: 0.25, roll: -0.40, speed: -0.8, seed: 93, tier: 2, family: true },
      { name: "trace", arc: 0.4, r: 1.62, dashes: 140, tilt: -0.62, roll: -1.25, speed: 0.6, seed: 97, tier: 3 },
    ];

    function circle(r, y, steps, br, g, dashed) {
      const out = [];
      for (let i = 0; i < steps; i++) {
        if (dashed && i % 2) continue;
        const a0 = (i / steps) * Math.PI * 2, a1 = ((i + 1) / steps) * Math.PI * 2;
        out.push([[r * Math.cos(a0), y, r * Math.sin(a0)], [r * Math.cos(a1), y, r * Math.sin(a1)], br, g]);
      }
      return out;
    }
    // One ring's lines: borders, a band of glyphs, radial marks, construction lines and an
    // inscribed seal, all scaled by the ring's tier.
    // An open ring (spec.arc: the share of the turn that is lit) fades to a faint ghost outside
    // its lit arc. The arc turns with the ring, so the ring emerges from the dark and sinks back.
    function arcWeight(spec, a) {
      if (!spec.arc) return 1;
      const d = Math.abs(((a - spec.seed) % (Math.PI * 2) + Math.PI * 3) % (Math.PI * 2) - Math.PI); // 0..pi from the arc's middle
      const half = spec.arc * Math.PI, t = Math.min(1, Math.max(0, (d - half * 0.55) / (half * 0.45)));
      return 0.08 + 0.92 * (1 - t * t * (3 - 2 * t));
    }
    function ringSegments(spec) {
      const y = spec.y || 0, out = [], k = TIER[spec.tier], primary = spec.tier === 1;
      const RG = primary ? GRP.RING : GRP.RING2, GG = primary ? GRP.GLYPH : GRP.GLYPH2;
      const polar = (rad, a) => [rad * Math.cos(a), y, rad * Math.sin(a)];
      if (spec.dashes) out.push(...circle(spec.r, y, spec.dashes, 0.9 * k, spec.path ? GRP.PATH : RG, true));
      else out.push(...circle(spec.r, y, 160, 0.9 * k, RG));
      const rin = spec.band ? spec.r - spec.band : spec.r;
      if (spec.band) out.push(...circle(rin, y, 160, 0.75 * k, RG));
      if (spec.glyphs) { // the glyphs themselves are instanced (glyphInstances); a pending mark gets a bar
        const rc = spec.r - spec.band / 2, w = spec.band * 0.62 * 0.72;
        for (const i of spec.marks || []) {
          const at = (i / spec.glyphs) * Math.PI * 2;
          out.push([polar(rin + 0.012, at - (0.9 * w) / rc), polar(rin + 0.012, at + (0.9 * w) / rc), 0.9, GRP.MARK]);
        }
      }
      if (spec.ticks) {
        for (let i = 0; i < spec.ticks; i++) {
          const a = (i / spec.ticks) * Math.PI * 2, long = i % 4 === 0;
          out.push([polar(rin - 0.015, a), polar(rin - (long ? 0.065 : 0.035), a), (long ? 0.7 : 0.45) * k, GRP.SEAL]);
        }
      }
      if (spec.outerTicks) { // a finer, nested row just outside the border
        for (let i = 0; i < spec.outerTicks; i++) {
          const a = (i / spec.outerTicks) * Math.PI * 2;
          out.push([polar(spec.r + 0.012, a), polar(spec.r + (i % 6 === 0 ? 0.05 : 0.026), a), 0.35 * k, RG]);
        }
      }
      if (spec.spokes) { // radial construction lines
        const [n, r0, r1] = spec.spokes;
        for (let i = 0; i < n; i++) {
          const a = ((i + 0.5) / n) * Math.PI * 2;
          out.push([polar(r0, a), polar(r1, a), 0.4 * k, RG]);
        }
      }
      if (spec.polygon) { // a polygon whose edges run past its corners, like construction lines
        const [n, rp] = spec.polygon;
        for (let i = 0; i < n; i++) {
          const p0 = polar(rp, (i / n) * Math.PI * 2), p1 = polar(rp, ((i + 1) / n) * Math.PI * 2), d = V.sub(p1, p0);
          out.push([V.sub(p0, V.scale(d, 0.18)), V.add(p1, V.scale(d, 0.18)), 0.6 * k, GRP.SEAL]);
        }
      }
      if (spec.star) {
        const [n, step] = spec.star, rs = rin - 0.09;
        for (let i = 0; i < n; i++) {
          const a0 = (i / n) * Math.PI * 2, a1 = (((i + step) % n) / n) * Math.PI * 2;
          out.push([polar(rs, a0), polar(rs, a1), 0.8 * k, GRP.SEAL]);
          if (step === 1) out.push([polar(rs, a0 + Math.PI / n), polar(rs, a1 + Math.PI / n), 0.8 * k, GRP.SEAL]);
        }
        out.push(...circle(rs, y, 96, 0.5 * k, GRP.SEAL));
      }
      for (const r of spec.inner || []) out.push(...circle(r, y, 64, 0.65 * k, GRP.SEAL));
      return spec.arc ? out.map(([a, b, k, g]) => [a, b, k * arcWeight(spec, Math.atan2(a[2], a[0])), g]) : out;
    }
    // One ring's glyphs, as instances: [rc, angle, height, width], [plane height, brightness,
    // colour group, glyph], [phase, key]. Every fourth glyph of a Focused family ring is a key
    // glyph, lifted when Focused. A pending mark's glyph carries the mark's group.
    function glyphInstances(spec) {
      const out = [];
      if (!spec.glyphs) return out;
      const k = TIER[spec.tier], GG = spec.tier === 1 ? GRP.GLYPH : GRP.GLYPH2;
      const rc = spec.r - spec.band / 2, h = spec.band * 0.62, w = h * 0.72;
      for (let i = 0; i < spec.glyphs; i++) {
        const at = (i / spec.glyphs) * Math.PI * 2, marked = (spec.marks || []).includes(i);
        const glyph = (i * 7 + spec.seed) % GLYPHS.length;
        out.push([[rc, at, h, w], [spec.y || 0, k * arcWeight(spec, at), marked ? GRP.MARK : GG, glyph], [(i * 0.618 + spec.seed * 0.13) % 1, spec.family && i % 4 === 0 ? 1 : 0, 0, 0]]);
      }
      return out;
    }
    // The same glyphs as plain line segments, for a GPU that cannot compile the glyph program.
    function glyphSegments(spec) {
      const out = [], y = spec.y || 0, polar = (rad, a) => [rad * Math.cos(a), y, rad * Math.sin(a)];
      for (const [[rc, at, h, w], [, k, g, glyph]] of glyphInstances(spec)) {
        for (const [[u0, v0], [u1, v1]] of GLYPHS[glyph]) out.push([polar(rc + v0 * h, at + (u0 * w) / rc), polar(rc + v1 * h, at + (u1 * w) / rc), k, g]);
      }
      return out;
    }
    // The alphabet as the glyph program's stroke table: five slots a glyph, empty slots zero.
    const STROKES = new Float32Array(24 * 5 * 4);
    GLYPHS.forEach((strokes, g) => strokes.slice(0, 5).forEach(([[u0, v0], [u1, v1]], k) => STROKES.set([u0, v0, u1, v1], (g * 5 + k) * 4)));

    // Sparks that travel along a ring: a head and a fading trail behind it. They have their
    // own turn (faster than their ring), so they run along it. On the current ring they carry
    // the Alert path.
    const SPARK_RATE = 6.0; // how much faster than its ring's own turn a spark travels
    function sparkPoints(spec) {
      const out = [], heads = spec.path ? 3 : spec.sparks, trail = spec.path ? 9 : 4;
      const dir = Math.sign(spec.speed); // travel goes to decreasing angle for a positive turn
      for (let i = 0; i < heads; i++) {
        const at = (i / heads) * Math.PI * 2 + spec.seed;
        for (let k = 0; k < trail; k++) {
          const a = at + dir * k * 0.045;
          out.push([[spec.r * Math.cos(a), spec.y || 0, spec.r * Math.sin(a)], (spec.path ? 0.042 : 0.032) * Math.pow(0.9, k),
            1.6 * Math.pow(0.72, k) * (0.4 + 0.6 * TIER[spec.tier]), 0.5, spec.path ? GRP.PATH : GRP.SPARK]);
        }
      }
      return out;
    }
    const construct = SEALS.concat(RINGS).map((spec) => ({
      spec, segs: ringSegments(spec), sparkPts: spec.sparks || spec.path ? sparkPoints(spec) : null,
      glyphs: glyphInstances(spec), lines: null, sparks: null, glyphMesh: null, glyphLines: null, // made by createGPU()
    }));
    // Each ring's place in the passing light's order: by size, once.
    construct.slice().sort((a, b) => a.spec.r - b.spec.r).forEach((c, i) => { c.spec.order = i; });
    // The cap holds: a ring past it keeps only the glyphs that fit (none is made at draw time).
    let glyphRoom = MAX_GLYPHS;
    for (const c of construct) { c.glyphs = c.glyphs.slice(0, Math.max(0, glyphRoom)); glyphRoom -= c.glyphs.length; }

    // --- the structure: dark gimbal bands, studs and three vermilion accents -------------------
    // Opaque and lit: they catch the key light, cast shadows into the beam and onto each other,
    // and hide the light passing behind them. Open bands only, never a closed surface.
    const BANDS = [
      { name: "gimbal", swing: 0, r0: 1.115, r1: 1.165, t: 0.014, seed: 0.4, studs: 24, accents: [3, 11, 19] },
      { name: "keel", swing: 1, r0: 0.995, r1: 1.03, t: 0.012, seed: 1.9, studs: 16, accents: [] },
      { name: "collar", r0: 0.52, r1: 0.555, t: 0.02, speed: 0.15, seed: 2.7, studs: 12, accents: [] },
    ];
    const studFor = (spec, accent) => {
      const out = [];
      for (let i = 0; i < spec.studs; i++) {
        if (spec.accents.includes(i) !== accent) continue;
        out.push([(i / spec.studs) * Math.PI * 2 + spec.seed, spec.r1 + 0.012, 0, accent ? 1 : 0]);
      }
      return out;
    };
    const structure = BANDS.map((spec) => ({ spec, geo: band(spec.r0, spec.r1, spec.t, 256), studs: studFor(spec, false),
      accents: studFor(spec, true), mesh: null, studMesh: null, accentMesh: null }));
    let studRoom = MAX_STUDS;
    for (const st of structure) {
      st.accents = st.accents.slice(0, Math.max(0, studRoom)); studRoom -= st.accents.length;
      st.studs = st.studs.slice(0, Math.max(0, studRoom)); studRoom -= st.studs.length;
    }
    const STUD = box(0.012, 0.026, 0.009), ACCENT = box(0.015, 0.03, 0.012);

    // --- energy ribbons -------------------------------------------------------------------------------
    // Translucent bands of light along tilted circles, displaced by noise. One carries the
    // Review gold, one the Alert current, one widens with Listening.
    const RIBBONS = [
      { name: "stream", r: 1.03, w: 0.024, tilt: 0.70, roll: -0.95, speed: 0.55, seed: 3.1, flow: 1.2 },
      { name: "veilflow", r: 0.80, w: 0.02, tilt: -0.50, roll: 0.95, speed: -0.65, seed: 7.7, flow: -1.0, review: true },
      { name: "currentflow", r: 1.27, w: 0.024, tilt: -0.85, roll: -0.55, speed: -1.1, seed: 5.3, flow: 1.6, alert: true },
      { name: "halo", r: 1.40, w: 0.03, tilt: 0.10, roll: 0.0, speed: 0.15, seed: 11.3, flow: 0.6, listen: true },
    ];
    let ribbonMesh = null;

    // --- generated surface maps: engraved runes and brushing on the bands ------------------------
    // Height: the glyph alphabet engraved in a row of cells around the band, over fine brushing
    // along it. Roughness: rougher in the engraving, a little variation along the brushing.
    const MAP_W = 512, MAP_H = 32, MAP_CELLS = 32;
    function engraving(u, v) {
      const cell = Math.floor(u * MAP_CELLS), cu = (u * MAP_CELLS - cell) - 0.5, cv = (v - 0.5) * 1.6;
      let d = 1;
      for (const [[u0, v0], [u1, v1]] of GLYPHS[(cell * 5) % GLYPHS.length]) {
        const ax = u0 * 0.62, ay = v0 * 0.9, bx = u1 * 0.62, by = v1 * 0.9, dx = bx - ax, dy = by - ay;
        const t = Math.max(0, Math.min(1, ((cu - ax) * dx + (cv - ay) * dy) / (dx * dx + dy * dy || 1)));
        d = Math.min(d, Math.hypot(cu - ax - t * dx, cv - ay - t * dy));
      }
      const groove = Math.exp(-(d * d) / 0.0035);
      const brush = 0.04 * Math.sin(v * 220.0 + Math.sin(u * 40.0) * 2.0);
      return Math.min(1, groove * 0.9 + 0.05 + brush * 0.5);
    }
    const MAPS = surfaceMaps(MAP_W, MAP_H, engraving, (u, v) => 0.85 + 0.5 * engraving(u, v) + 0.06 * Math.sin(u * 900.0 + v * 13.0), 2.2);

    // --- every layer, by kind: each can be hidden on its own (opts.hide, setLayer) ---------------
    const LAYERS = [];
    for (const sp of SEALS) LAYERS.push({ id: sp.name, kind: "circle", glyphs: sp.glyphs || 0, plane: `y ${sp.y}` });
    for (const sp of RINGS) LAYERS.push({ id: sp.name, kind: "orbit", glyphs: sp.glyphs || 0, plane: `tilt ${sp.tilt}` });
    LAYERS.push({ id: "wide", kind: "orbit" }, { id: "far-near", kind: "orbit" }, { id: "far-deep", kind: "orbit" });
    for (const id of ["network", "tethers", "cage", "inner", "octa"]) LAYERS.push({ id, kind: "lattice" });
    for (const b of BANDS) LAYERS.push({ id: b.name, kind: "structure" });
    LAYERS.push({ id: "studs", kind: "structure" }, { id: "accents", kind: "accent" });
    for (const r of RIBBONS) LAYERS.push({ id: r.name, kind: "ribbon" });
    for (const id of ["axis", "arcs", "sparks", "stars", "beam"]) LAYERS.push({ id, kind: id === "beam" ? "light" : "detail" });
    const LAYER_IDS = LAYERS.map((l) => l.id);
    const hidden = new Set((Array.isArray(opts.hide) ? opts.hide : []).map(String).filter((id) => LAYER_IDS.includes(id)));
    const shown = (id) => !hidden.has(id);

    // Connecting arcs: a few restrained curves joining the rims of the seal stack, each in a
    // plane through the axis. Rims are circles, so the arcs stay joined while the seals turn.
    const arcSegs = [];
    function arcBetween(theta, [r0, y0], [rc, yc], [r1, y1]) {
      const at = (r, yy) => [r * Math.cos(theta), yy, r * Math.sin(theta)];
      let prev = at(r0, y0);
      for (let i = 1; i <= 16; i++) {
        const t = i / 16, u = 1 - t;
        const p = at(u * u * r0 + 2 * u * t * rc + t * t * r1, u * u * y0 + 2 * u * t * yc + t * t * y1);
        arcSegs.push([prev, p, 0.45, GRP.ARC]); prev = p;
      }
    }
    for (let i = 0; i < 6; i++) {
      const th = (i / 6) * Math.PI * 2 + Math.PI / 6;
      for (const s of [1, -1]) arcBetween(th, [0.42, 0.42 * s], [0.72, 0.32 * s], [0.76, 0]);
    }
    for (let i = 0; i < 3; i++) {
      const th = (i / 3) * Math.PI * 2;
      for (const s of [1, -1]) arcBetween(th, [0.24, 0.74 * s], [0.40, 0.66 * s], [0.42, 0.42 * s]);
    }

    // The central energy axis: a narrow vertical beam, brightest at the nucleus, with small
    // diamond terminals. It is drawn in the owner's orientation, so it tilts as you turn it.
    const axisSegs = [];
    for (let i = 0; i < 48; i++) {
      const y0 = -1.08 + (2.16 * i) / 48, y1 = -1.08 + (2.16 * (i + 1)) / 48, ym = (y0 + y1) / 2;
      axisSegs.push([[0, y0, 0], [0, y1, 0], 0.22 + 0.78 * Math.exp(-Math.abs(ym) * 2.4), GRP.AXIS]);
    }
    for (const s of [-1, 1]) {
      const y = s * 1.08, d = [[0.045, y, 0], [0, y + s * 0.08, 0], [-0.045, y, 0], [0, y - s * 0.06, 0]];
      for (let k = 0; k < 4; k++) axisSegs.push([d[k], d[(k + 1) % 4], 0.8, GRP.AXIS]);
    }

    // Inner rotating lattice: a small icosahedral frame inside an octahedral one.
    const innerSegs = [];
    const ico = icosphere(0), icoSeen = new Set();
    for (const [a, b, c] of ico.tri) {
      for (const [i, j] of [[a, b], [b, c], [c, a]]) {
        const k = i < j ? `${i}-${j}` : `${j}-${i}`;
        if (!icoSeen.has(k)) { icoSeen.add(k); innerSegs.push([V.scale(ico.pos[i], 0.22), V.scale(ico.pos[j], 0.22), 0.7, GRP.INNER]); }
      }
    }
    const OCTA = [[0.36, 0, 0], [-0.36, 0, 0], [0, 0.36, 0], [0, -0.36, 0], [0, 0, 0.36], [0, 0, -0.36]];
    const octaSegs = [];
    for (let i = 0; i < 6; i++) for (let j = i + 1; j < 6; j++) {
      if (Math.floor(i / 2) !== Math.floor(j / 2)) octaSegs.push([OCTA[i], OCTA[j], 0.5, GRP.INNER]);
    }

    // The surrounding network lattice: nodes on a loose shell around the construct, each
    // linked to its nearest neighbours, plus faint tethers running in toward the nucleus.
    const lump = (d) => 1.24 * (1 + 0.13 * Math.sin(d[0] * 3.1 + 0.4) * Math.cos(d[1] * 2.7 + 1.1)
      + 0.08 * Math.sin(d[2] * 4.3 + d[0] * 2.0));
    const netNodes = [];
    for (let i = 0; i < 180; i++) {
      const d = V.norm([rand() * 2 - 1, rand() * 2 - 1, rand() * 2 - 1]);
      netNodes.push(V.scale(d, lump(d) * (0.94 + rand() * 0.12)));
    }
    const netEdges = [], seen = new Set();
    netNodes.forEach((p, i) => {
      const near = netNodes.map((q, j) => [V.len(V.sub(p, q)), j]).filter(([, j]) => j !== i)
        .sort((a, b) => a[0] - b[0]).slice(0, 3);
      for (const [, j] of near) {
        const k = i < j ? `${i}-${j}` : `${j}-${i}`;
        if (!seen.has(k)) { seen.add(k); netEdges.push([p, netNodes[j], 0.18 + rand() * 0.22, GRP.NET]); }
      }
    });
    const tetherSegs = netNodes.filter((_, i) => i % 12 === 0)
      .map((p) => [p, V.scale(V.norm(p), 0.16), 0.5, GRP.TETHER]);
    // Outer polyhedron cage with long edges and bright vertices.
    const cageV = [];
    for (let i = 0; i < 11; i++) {
      const d = V.norm([rand() * 2 - 1, (rand() * 2 - 1) * 0.85, rand() * 2 - 1]);
      cageV.push(V.scale(d, 1.36 + rand() * 0.12));
    }
    const cageSegs = [], cageSeen = new Set();
    cageV.forEach((p, i) => {
      cageV.map((q, j) => [V.len(V.sub(p, q)), j]).filter(([, j]) => j !== i).sort((a, b) => a[0] - b[0])
        .slice(0, 3).forEach(([, j]) => {
          const k = i < j ? `${i}-${j}` : `${j}-${i}`;
          if (!cageSeen.has(k)) { cageSeen.add(k); cageSegs.push([p, cageV[j], 0.55, GRP.CAGE]); }
        });
    });
    const netPts = netNodes.map((p) => [p, 0.020 + rand() * 0.018, 0.6 + rand() * 0.8, rand(), GRP.NET]);
    const cagePts = cageV.map((p) => [p, 0.05, 1.6, rand(), GRP.WHITE]);

    // Orbits: a tilted ellipse per item and one wide dashed ring around the core. They stay
    // in world space while the owner turns the core, so the items keep their places.
    function orbitBasis(o) {
      const R = M.mul(M.rotZ(o.roll), M.rotX(o.tilt));
      return { u: M.apply(R, [1, 0, 0]).slice(0, 3), v: M.apply(R, [0, 0, 1]).slice(0, 3) };
    }
    const orbitPoint = (o, b, a, c) => V.add(c || CORE, V.add(V.scale(b.u, o.r * Math.cos(a)), V.scale(b.v, o.r * Math.sin(a))));
    // The items' orbits change with the items; the wide ring and the far traces are built once,
    // each its own layer.
    const wideSegs = [], farSegs = [[], []];
    function orbitSegments() {
      const out = [];
      nodes.forEach((n, g) => {
        for (let i = 0; i < 160; i++) {
          const a0 = (i / 160) * Math.PI * 2, a1 = ((i + 1) / 160) * Math.PI * 2;
          out.push([orbitPoint(n.orbit, n.basis, a0), orbitPoint(n.orbit, n.basis, a1), i % 2 ? 0.5 : 0.56, g]); // quiet, not dotted
        }
      });
      return out;
    }
    // The wide ring and the far traces are never full dotted circles: each is one solid, open
    // arc that fades out at both ends (FAR_ARC), so the background never frames the core like a
    // diagram. The far traces sit well behind the core and are barely there.
    const FAR_ARC = { wide: [0.34, 0.30], near: [0.20, 0.16], deep: [0.16, 0.12] }; // [span of a turn, brightness]
    const openArc = (o, b, c, [span, bright], start, n, out) => {
      for (let i = 0; i < n; i++) {
        const t0 = i / n, t1 = (i + 1) / n, a0 = start + t0 * span * Math.PI * 2, a1 = start + t1 * span * Math.PI * 2;
        const fade = Math.sin(Math.PI * (t0 + t1) / 2); // 0 at both ends, 1 in the middle
        out.push([orbitPoint(o, b, a0, c), orbitPoint(o, b, a1, c), bright * fade * fade, GRP.FAR]);
      }
    };
    const wide = { r: 2.45, tilt: 0.09, roll: -0.03 }, wideB = orbitBasis(wide);
    openArc(wide, wideB, null, FAR_ARC.wide, 3.6, 90, wideSegs);
    const FAR = V.add(CORE, [0, 0, -6.0]);
    [{ r: 3.6, tilt: 1.30, roll: 0.24, at: 0.7, arc: FAR_ARC.near }, { r: 4.4, tilt: 1.40, roll: -0.18, at: 3.9, arc: FAR_ARC.deep }].forEach((t, f) => {
      openArc(t, orbitBasis(t), FAR, t.arc, t.at, 80, farSegs[f]);
    });

    // Stars on a full sphere: no upper half, so no implied ground below the core.
    const stars = [];
    // Two depths: a sparse near shell, and a deeper, fainter, finer one. Bounded: 640 points.
    for (let i = 0; i < 640; i++) {
      const d = V.norm([rand() * 2 - 1, rand() * 2 - 1, rand() * 2 - 1 - 0.6]), deep = i % 3 !== 0;
      stars.push([V.scale(d, deep ? 70 : 42), deep ? 0.035 + rand() * 0.04 : 0.05 + rand() * 0.06,
        (deep ? 0.08 : 0.15) + rand() * rand() * (deep ? 0.6 : 1.1), rand(), GRP.WHITE]);
    }

    /* --- render targets -------------------------------------------------------------------------- */
    function target(w, h, nearest) {
      const tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, FMT.internal, w, h, 0, gl.RGBA, FMT.type, null);
      const filter = nearest ? gl.NEAREST : gl.LINEAR;
      for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, filter], [gl.TEXTURE_MAG_FILTER, filter],
        [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
      const fbo = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
      return { tex, fbo, w, h };
    }
    // The key light's shadow map: a depth texture read with hardware comparison (PCF).
    function depthTarget(size) {
      const tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT24, size, size, 0, gl.DEPTH_COMPONENT, gl.UNSIGNED_INT, null);
      for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR],
        [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE],
        [gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE], [gl.TEXTURE_COMPARE_FUNC, gl.LEQUAL]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
      const fbo = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, tex, 0);
      gl.drawBuffers([gl.NONE]); gl.readBuffer(gl.NONE);
      const ok = gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE;
      if (!ok) { gl.deleteTexture(tex); gl.deleteFramebuffer(fbo); return null; }
      return { tex, fbo, w: size, h: size };
    }
    let RT = null;
    // Free the previous set before a new one is made: a resize or a device-pixel-ratio change
    // used to leave every old set of targets alive on the GPU.
    function freeTargets() {
      if (!RT) return;
      for (const t of [RT.scene, RT.halfA, RT.halfB, RT.quarterA, RT.quarterB, RT.shadow, RT.gbuf, RT.aoA, RT.aoB, RT.volume]) {
        if (t) { gl.deleteTexture(t.tex); gl.deleteFramebuffer(t.fbo); }
      }
      for (const rb of RT.renderbuffers) gl.deleteRenderbuffer(rb);
      gl.deleteFramebuffer(RT.msFbo);
      RT = null;
    }
    let builds = 0;
    function buildTargets(w, h) {
      freeTargets();
      builds += 1;
      const samples = Math.max(1, Math.min(Q.msaa || 1, gl.getParameter(gl.MAX_SAMPLES)));
      const ms = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, ms);
      const color = gl.createRenderbuffer();
      gl.bindRenderbuffer(gl.RENDERBUFFER, color);
      gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, FMT.internal, w, h);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, color);
      const depth = gl.createRenderbuffer();
      gl.bindRenderbuffer(gl.RENDERBUFFER, depth);
      gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, gl.DEPTH_COMPONENT24, w, h);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, depth);
      const ok = Q.msaa > 0 && gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE;
      const scene = target(w, h);
      let direct = null;
      if (!ok) { // no multisampling: render straight into the scene texture with its own depth
        direct = gl.createRenderbuffer();
        gl.bindRenderbuffer(gl.RENDERBUFFER, direct);
        gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT24, w, h);
        gl.bindFramebuffer(gl.FRAMEBUFFER, scene.fbo);
        gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, direct);
      }
      const hw = Math.max(1, w >> 1), hh = Math.max(1, h >> 1), qw = Math.max(1, w >> 2), qh = Math.max(1, h >> 2);
      const renderbuffers = direct ? [color, depth, direct] : [color, depth];
      // The quality tier's own targets: the shadow map, the structure's normal-depth buffer and
      // its occlusion (half size), the light beam (half or quarter size).
      const shadow = Q.shadow && P.cast ? depthTarget(Q.shadow) : null;
      let gbuf = null, aoA = null, aoB = null;
      if (Q.ao && floatOK && P.gbuf && P.ssao) {
        gbuf = target(hw, hh, true);
        const gd = gl.createRenderbuffer();
        gl.bindRenderbuffer(gl.RENDERBUFFER, gd);
        gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT24, hw, hh);
        gl.bindFramebuffer(gl.FRAMEBUFFER, gbuf.fbo);
        gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, gd);
        renderbuffers.push(gd);
        aoA = target(hw, hh); aoB = target(hw, hh);
      }
      const vs = Q.volumeScale, volume = P.volume ? target(Math.max(1, Math.round(w / vs)), Math.max(1, Math.round(h / vs))) : null;
      RT = { w, h, ms: ok ? ms : null, msFbo: ms, renderbuffers,
        scene, halfA: target(hw, hh), halfB: target(hw, hh), quarterA: target(qw, qh), quarterB: target(qw, qh),
        shadow, gbuf, aoA, aoB, volume };
      status.dataset.msaa = ok ? String(samples) : "0";
    }

    // Every GPU resource, made from the plain data above. It runs at start, and again if the
    // browser restores a lost WebGL context (GPU reset, driver switch, memory pressure).
    let axis, innerFrame, outerFrame, arcs, network, tethers, cage, netPoints, cagePoints, orbits, wideRing, farTraces, starMesh, emptyVao;
    let normalMap = null, roughMap = null, blank = null, blankShadow = null;
    // A 1 x 1 stand-in for every sampler a pass may skip, so no sampler is ever left unbound.
    function stand(depth) {
      const tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      if (depth) {
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT24, 1, 1, 0, gl.DEPTH_COMPONENT, gl.UNSIGNED_INT, new Uint32Array([0xffffffff]));
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE);
      } else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([0, 0, 0, 255]));
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
      return tex;
    }
    // The SSAO kernel: twelve fixed directions in the hemisphere, nearer ones denser.
    const KERNEL = new Float32Array(36);
    for (let i = 0; i < 12; i++) {
      const d = V.norm([rand() * 2 - 1, rand() * 2 - 1, 0.15 + rand() * 0.85]), sc = 0.1 + 0.9 * Math.pow((i + 1) / 12, 2);
      KERNEL.set(V.scale(d, sc), i * 3);
    }
    let instanceCount = null;
    function createGPU() {
      floatOK = !!gl.getExtension("EXT_color_buffer_float");
      status.dataset.hdr = floatOK ? "float" : "ldr";
      FMT = floatOK ? { internal: gl.RGBA16F, type: gl.HALF_FLOAT } : { internal: gl.RGBA8, type: gl.UNSIGNED_BYTE };
      createPrograms();
      single = mesh(gl, { a_pos: [QUAD, 3] });
      emptyVao = gl.createVertexArray();
      const glyphBase = [];
      for (let slot = 0; slot < 5; slot++) for (let i = 0; i < QUAD_LINE.length; i += 3) glyphBase.push(QUAD_LINE[i], QUAD_LINE[i + 1], slot);
      for (const c of construct) {
        c.lines = lineMesh(c.segs); c.sparks = c.sparkPts ? spriteMesh(c.sparkPts) : null;
        c.glyphMesh = c.glyphLines = null;
        if (c.glyphs.length && P.glyph) {
          const i0 = [], i1 = [], i2 = [];
          for (const [a, b, d] of c.glyphs) { i0.push(...a); i1.push(...b); i2.push(...d); }
          c.glyphMesh = mesh(gl, { a_pos: [glyphBase, 3] }, null, { a_i0: [i0, 4], a_i1: [i1, 4], a_i2: [i2, 4] });
        } else if (c.glyphs.length) c.glyphLines = lineMesh(glyphSegments(c.spec)); // the glyph program failed
      }
      if (P.glyph) { gl.useProgram(P.glyph.p); gl.uniform4fv(P.glyph.u.u_strokes, STROKES); }
      if (P.ssao) { gl.useProgram(P.ssao.p); gl.uniform3fv(P.ssao.u.u_kernel, KERNEL); }
      axis = lineMesh(axisSegs); innerFrame = lineMesh(innerSegs); outerFrame = lineMesh(octaSegs); arcs = lineMesh(arcSegs);
      network = lineMesh(netEdges); tethers = lineMesh(tetherSegs); cage = lineMesh(cageSegs);
      netPoints = spriteMesh(netPts); cagePoints = spriteMesh(cagePts);
      orbits = lineMesh(orbitSegments()); wideRing = lineMesh(wideSegs); farTraces = farSegs.map(lineMesh);
      starMesh = spriteMesh(stars);
      for (const st of structure) {
        st.mesh = mesh(gl, { a_pos: [st.geo.pos, 3], a_nrm: [st.geo.nrm, 3], a_extra: [st.geo.extra, 4] }, st.geo.idx);
        st.studMesh = st.studs.length ? mesh(gl, { a_pos: [STUD.pos, 3], a_nrm: [STUD.nrm, 3], a_extra: [STUD.extra, 4] },
          STUD.idx, { a_i0: [st.studs.flat(), 4] }) : null;
        st.accentMesh = st.accents.length ? mesh(gl, { a_pos: [ACCENT.pos, 3], a_nrm: [ACCENT.nrm, 3], a_extra: [ACCENT.extra, 4] },
          ACCENT.idx, { a_i0: [st.accents.flat(), 4] }) : null;
      }
      const rib = strip(384);
      ribbonMesh = mesh(gl, { a_pos: [rib.pos, 3] }, rib.idx);
      normalMap = dataTexture(gl, MAP_W, MAP_H, MAPS.normal); roughMap = dataTexture(gl, MAP_W, MAP_H, MAPS.rough);
      blank = stand(false); blankShadow = stand(true);
      instanceCount = {
        glyph: construct.reduce((n, c) => n + c.glyphs.length, 0),
        stud: structure.reduce((n, st) => n + st.studs.length + st.accents.length, 0),
        line: [axisSegs, innerSegs, octaSegs, arcSegs, netEdges, tetherSegs, cageSegs, wideSegs, ...farSegs]
          .reduce((n, a) => n + a.length, construct.reduce((n, c) => n + c.segs.length, 0)),
        sprite: stars.length + netPts.length + cagePts.length + construct.reduce((n, c) => n + (c.sparkPts ? c.sparkPts.length : 0), 0),
      };
      RT = null; // render targets are made at the next frame's size
    }
    nodes = prepare(opts.nodes);
    // The default tier is full, but a software rasterizer (no GPU) gets the fallback tier: same
    // layers and states, far fewer passes, so it stays responsive. Only this yes-or-no is kept;
    // the renderer's name is neither reported nor stored. An explicit opts.quality always wins.
    const renderInfo = gl.getExtension("WEBGL_debug_renderer_info");
    const software = !!renderInfo && /swiftshader|llvmpipe|softpipe|software/i.test(String(gl.getParameter(renderInfo.UNMASKED_RENDERER_WEBGL)));
    let tier = QUALITY_NAMES.includes(opts.quality) ? opts.quality : software ? "fallback" : "full", Q = QUALITY[tier];
    const SOFTWARE_SCALE = 0.5;
    // ...and at most this many scene pixels: a full-window core (the live page, Milestone 20) on a
    // software rasterizer draws no more than the old hero-sized one did.
    const SOFTWARE_PIXELS = 140000;
    status.dataset.qualityDefault = QUALITY_NAMES.includes(opts.quality) ? "chosen" : software ? "software" : "full";
    try {
      createGPU();
    } catch (error) { // a basic program would not compile: the page shows its own fallback
      status.dataset.gl = "failed";
      status.dataset.error = String(error.message || error).slice(0, 300);
      return null;
    }


    /* --- per-frame state --------------------------------------------------------------------------- */
    // What the core shows: Paused whenever either the presence or the voice session is paused;
    // otherwise the voice state while one is active; otherwise the presence state.
    function visual() {
      if (ui.state === "paused" || voice.state === "paused") return "paused";
      if (ui.executing) return "executing";
      return VOICE_LOOKS.includes(voice.state) ? voice.state : ui.state;
    }
    // Held: speech paused part-way (the voice state is still speaking): everything stands still.
    function moving() { return visual() !== "paused" && !ui.still && !voice.held; }
    function focusId() { return visual() === "focused" ? (ui.selected || defaultFocus) : null; }
    function coasting() { return Math.abs(orient.vy) > REST || Math.abs(orient.vp) > REST; }

    /* the two large bands */
    function mixed(key, i) {
      let v = BAND_ROWS.rest[key][i] * mix.rest;
      for (const e of BAND_EFFECTS) v += BAND_ROWS[e][key][i] * mix[e];
      return v;
    }
    // The bands' share of each effect follows the state shown, as the look does. Paused changes
    // nothing: their geometry stays as it was.
    function easeBands(target, k) {
      if (visual() === "paused") return;
      let sum = 0;
      for (const e of BAND_EFFECTS) { mix[e] += (target[e] - mix[e]) * k; sum += mix[e]; }
      mix.rest = Math.max(0, 1 - sum);
    }
    // Once per moving frame: every phase wraps on a full turn, so nothing jumps or grows.
    function swingBands(dt) {
      for (let i = 0; i < 2; i++) {
        const w = swing[i];
        w.turnAcc = (w.turnAcc + dt * mixed("turn", i) + FULL) % FULL;
        w.rollAcc = (w.rollAcc + dt * mixed("roll", i) + FULL) % FULL;
        w.nodAcc = (w.nodAcc + dt * NOD_RATE[i] * (1 - mix.confirm)) % FULL;
        w.runAcc = (w.runAcc + dt * mixed("run", i) + 1) % 1;
      }
    }
    // Each band as it is drawn: angles, size and light, bounded. The light follows the look,
    // so a paused band keeps its place and loses its colour.
    function poseBands(base) {
      for (let i = 0; i < 2; i++) {
        const w = swing[i], still = 1 - mix.confirm;
        w.turn = w.turnAcc + (i ? stepAt(stepAcc + 12 - FOLLOW) : signature.step); // one leads, one follows
        w.tilt = bounded(mixed("tilt", i) * (1 - 0.25 * look.align * mix.rest) + NOD * still * Math.sin(w.nodAcc), BAND_LIMIT.tilt[0], BAND_LIMIT.tilt[1]);
        w.open = bounded(mixed("open", i) + (i ? 0 : BAND_VOICE * look.speak * speech.env), BAND_LIMIT.open[0], BAND_LIMIT.open[1]);
        const rest = Math.max(0, 1 - look.receive - look.converge - look.speak - look.confirm - look.execute - look.fault);
        let glow = 0, edge = BAND_ROWS.rest.edge[i] * rest * look.coreI;
        for (const e of BAND_EFFECTS) { glow += BAND_ROWS[e].glow[i] * look[e]; edge += BAND_ROWS[e].edge[i] * look[e]; }
        w.glow = bounded(glow + (BAND_VOICE_GLOW - 0.3 * i) * look.speak * speech.env, 0, BAND_LIMIT.glow);
        w.edge = bounded(edge, 0, BAND_LIMIT.edge);
        // its colour: cool metal at rest, then the state's own
        blend(w.edgeCol, BAND_RIM, look.core, bounded(look.receive, 0, 1));
        blend(w.edgeCol, w.edgeCol, BAND_VIOLET, bounded(look.converge, 0, 1));
        blend(w.edgeCol, w.edgeCol, VOICE_TINT, bounded(look.speak, 0, 1));
        blend(w.edgeCol, w.edgeCol, PALE_GOLD, bounded(look.confirm, 0, 1));
        blend(w.edgeCol, w.edgeCol, signature.tint, bounded(look.execute, 0, 1));
        blend(w.runCol, w.edgeCol, PALE_GOLD, bounded(look.speak * (0.45 + 0.4 * speech.env), 0, 0.85));
        blend(w.runCol, w.runCol, EMBER_RED, bounded(look.fault, 0, 1));
        for (let k = 0; k < 3; k++) w.edgeCol[k] *= w.edge;
        // out = base, carried round the axis, leaned, rolled in its own plane and sized
        const ct = Math.cos(w.turn), st = Math.sin(w.turn), cl = Math.cos(w.tilt), sl = Math.sin(w.tilt), cr = Math.cos(w.rollAcc), sr = Math.sin(w.rollAcc);
        column(w.model, base, 0, ct * cr - st * cl * sr, sl * sr, -st * cr - ct * cl * sr, w.open);
        column(w.model, base, 4, st * sl, cl, ct * sl, w.open);
        column(w.model, base, 8, ct * sr + st * cl * cr, -sl * cr, -st * sr + ct * cl * cr, w.open);
        for (let k = 12; k < 16; k++) w.model[k] = base[k];
      }
    }
    function column(out, m, at, x, y, z, s) {
      for (let k = 0; k < 4; k++) out[at + k] = (m[k] * x + m[4 + k] * y + m[8 + k] * z) * s;
    }
    // The angle after some steps: each moves smoothly, then rests.
    function stepAt(steps) {
      const at = steps % 12, into = Math.min(1, (at % 1) / STEP_MOVE);
      return bounded((Math.floor(at) + into * into * (3 - 2 * into)) * STEP, 0, Math.PI * 2);
    }

    // The look the core eases toward. Listening, thinking and speaking keep the accents of the
    // answer's profile, or of the presence state beneath them, so an overdue item stays marked
    // while Kaguya speaks. Confirming and error carry their own accent only.
    const COMPOSED = Object.assign({}, STATES.calm);
    function goal() {
      const v = visual(), t = STATES[v];
      if (v !== "listening" && v !== "thinking" && v !== "speaking") return t;
      const p = voice.profile;
      const base = STATES[PRESENCE_STATES.includes(p) && p !== "paused" ? p : ui.state];
      Object.assign(COMPOSED, t);
      COMPOSED.warm = base.warm; COMPOSED.alert = base.alert; COMPOSED.mark = base.mark;
      return COMPOSED;
    }

    function ease(dt) {
      const target = goal();
      const k = moving() ? 1 - Math.exp(-dt * 2.4) : 1;
      for (const key of Object.keys(target)) {
        if (Array.isArray(target[key])) look[key] = V.lerp(look[key], target[key], k);
        else look[key] += (target[key] - look[key]) * k;
      }
      easeBands(target, k);
      if (moving()) {
        const kp = 1 - Math.exp(-dt * 3.5);
        parallax.x += (parallax.tx - parallax.x) * kp;
        parallax.y += (parallax.ty - parallax.y) * kp;
      }
      for (const n of nodes) {
        const want = (n.id === ui.selected ? 1 : 0) + (n.id === ui.hover ? 0.6 : 0);
        nodeGain[n.id] += (want - nodeGain[n.id]) * (moving() ? 1 - Math.exp(-dt * 6) : 1);
      }
      turn(dt);
    }

    // The owner's orientation: a released drag coasts and slows to rest; the drawn
    // orientation follows the goal smoothly. When nothing may move by itself, there is no
    // coast and the drawn orientation is the goal at once.
    function turn(dt) {
      if (!moving()) {
        orient.vy = orient.vp = 0;
        orient.yaw = orient.goalYaw; orient.pitch = orient.goalPitch;
        return;
      }
      if (drag.id === null && coasting()) {
        orient.goalYaw += orient.vy * dt;
        const p = orient.goalPitch + orient.vp * dt;
        orient.goalPitch = clampPitch(p);
        if (orient.goalPitch !== p) orient.vp = 0; // stopped by the limit, not bounced
        const decay = Math.exp(-COAST * dt);
        orient.vy *= decay; orient.vp *= decay;
        if (!coasting()) orient.vy = orient.vp = 0;
      }
      const k = drag.id !== null ? 1 : 1 - Math.exp(-dt * 10);
      orient.yaw += (orient.goalYaw - orient.yaw) * k;
      orient.pitch += (orient.goalPitch - orient.pitch) * k;
    }

    function pulse() {
      const b = breathOf(beat, look.shape) * look.depth; // 0 when paused
      const out = { b };
      for (const key of Object.keys(BREATH)) out[key] = 1 + BREATH[key] * b;
      // The expanding band rides the same beat: it leaves the nucleus as the breath begins and
      // reaches the outer rings as it ends. A still frame has no band, only the breath's level.
      const phase = ((beat / (Math.PI * 2)) % 1 + 1) % 1;
      const strength = moving() ? look.depth * WAVE.gain * Math.pow(Math.sin(Math.PI * phase), 2) : 0;
      const outward = WAVE.from + phase * (WAVE.to - WAVE.from), inward = WAVE.to - phase * (WAVE.to - WAVE.from);
      // Thinking: every other breath the band travels inward, so the pulse goes out and comes
      // back. It turns only between breaths, where the band's strength is 0.
      out.wave = [outward + (inward - outward) * look.inward * beatOdd, strength, WAVE.width];
      return out;
    }

    // The speaking envelope, 0 to 1. With the provider's timing, a soft rise at each word or
    // sentence mark that decays; without timing, a bounded calm rhythm. It is 0 unless the
    // voice is speaking and motion is allowed, and it follows its target smoothly.
    function envelope(dt) {
      let want = 0;
      if (voice.speaking && moving()) {
        const end = speech.duration || MAX_SPEAK_SECONDS;
        if (speech.clock >= end) want = 0;
        else if (speech.count === 0) want = 0.5 - 0.5 * Math.cos((speech.clock / RHYTHM) * Math.PI * 2);
        else {
          while (speech.cursor + 1 < speech.count && speech.times[speech.cursor + 1] <= speech.clock) speech.cursor += 1;
          const since = speech.clock - speech.times[speech.cursor];
          if (since >= 0) want = Math.exp(-since / WORD_DECAY) * (speech.kinds[speech.cursor] === 1 ? 1.0 : 0.75);
        }
        while (speech.vCursor < speech.vCount && speech.vTimes[speech.vCursor] <= speech.clock) speech.vCursor += 1;
      }
      speech.env += (want - speech.env) * (moving() ? 1 - Math.exp(-dt * ENVELOPE_RATE) : 1);
      return speech.env;
    }

    // How much of the passing light is on the ring at one place in the order, 0 to 1.
    function passing(order) {
      const n = construct.length, away = Math.abs(((order - sweepAcc) % n + n * 1.5) % n - n / 2);
      return away >= SWEEP_WIDTH ? 0 : 0.5 + 0.5 * Math.cos((Math.PI * away) / SWEEP_WIDTH);
    }

    function camera(aspect) {
      const dist = Math.max(CAMERA_NEAR, fit / (Math.tan(FOV / 2) * aspect)) * (1 - 0.05 * look.closer);
      const yaw = parallax.x * 0.16, pitch = parallax.y * 0.07;
      const offset = M.apply(M.mul(M.rotY(yaw), M.rotX(-pitch)), [0, 0.55, dist]);
      const eye = V.add(CORE, offset.slice(0, 3));
      return { eye, view: M.lookAt(eye, CORE, [0, 1, 0]), proj: M.persp(FOV, aspect, 0.1, 120) };
    }

    // Upload one program's colour groups: entries maps a group id to [colour, gain]; groups
    // left out are black.
    const PAL_COLOR = new Float32Array(60), PAL_GAIN = new Float32Array(20); // reused every draw
    function palette(prog, entries, rear) {
      PAL_COLOR.fill(0); PAL_GAIN.fill(0);
      for (const g in entries) { const [c, gain] = entries[g]; PAL_COLOR.set(c, Number(g) * 3); PAL_GAIN[Number(g)] = gain; }
      gl.uniform3fv(prog.u.u_groupColor, PAL_COLOR);
      gl.uniform1fv(prog.u.u_groupGain, PAL_GAIN);
      gl.uniform1f(prog.u.u_rear, rear);
    }
    const NO_WAVE = [0, 0, 1];
    const L_DIR = V.norm(LIGHT.dir), FILL_DIR = V.norm(LIGHT.fill);
    // Every value a new pass sends to a shader goes through here: finite and in range, or the
    // low end (and the core counts it as non-finite).
    function bounded(x, lo, hi) {
      if (!Number.isFinite(x)) { stats.nonFinite += 1; return lo; }
      return Math.min(hi, Math.max(lo, x));
    }
    // The core's medium for depth absorption, in view space; Calm's breath deepens it slightly.
    function medium(prog, cam, br) {
      const c = M.apply(cam.view, CORE), k = bounded(1 - 0.10 * br.b, 0.8, 1);
      gl.uniform4f(prog.u.u_medium, c[0], c[1], c[2], ABSORB.radius * CORE_SCALE * br.scale);
      gl.uniform3f(prog.u.u_sigma, ABSORB.sigma[0] * k, ABSORB.sigma[1] * k, ABSORB.sigma[2] * k);
      gl.uniform1f(prog.u.u_absorb, Q.absorb ? 1 : 0);
    }
    // What this frame can draw: the tier's passes, less any program that would not compile here.
    function features() {
      const solid = !!P.solid;
      return {
        solid,
        shadow: !!(RT && RT.shadow && P.cast && solid),
        ao: !!(RT && RT.gbuf && RT.aoA && solid),
        volume: !shown("beam") || !P.volume || !RT || !RT.volume ? "off" : Q.volume ? "march" : "analytic",
        maps: !!(Q.maps && solid),
        absorb: Q.absorb ? "beer" : "linear",
        glyphs: P.glyph ? "instanced" : "lines",
      };
    }
    function drawStructure(prog, models) {
      for (const st of structure) {
        if (!shown(st.spec.name)) continue;
        gl.uniformMatrix4fv(prog.u.u_model, false, models[st.spec.name]);
        gl.uniform1f(prog.u.u_inst, 0);
        if (prog === P.solid) bandLight(prog.u, swing[st.spec.swing]);
        st.mesh.draw();
        gl.uniform1f(prog.u.u_inst, 1);
        if (st.studMesh && shown("studs")) st.studMesh.draw();
        if (st.accentMesh && shown("accents")) st.accentMesh.draw();
      }
    }
    function bandLight(u, w) {
      if (w) { gl.uniform3fv(u.u_edgeCol, w.edgeCol); gl.uniform3fv(u.u_runCol, w.runCol); }
      gl.uniform3f(u.u_run, w ? w.runAcc : 0, w ? BAND_LIMIT.width : 0, w ? w.glow : 0);
      if (!w) gl.uniform3f(u.u_edgeCol, 0, 0, 0);
      gl.uniform2f(u.u_lit, w ? 1 - 0.45 * look.fault : 1, // the metal's light, and its share of the state's colour
        w ? bounded(0.75 * look.confirm + 0.45 * (look.receive + look.converge + look.speak + look.execute), 0, 0.75) : 0);
    }
    const MAT_BASE = new Float32Array(6), MAT_PARAM = new Float32Array(8); // reused every frame
    const frame = { cam: null, vp: null, lightVP: null, feat: null, br: null, coreCol: null };

    /* --- one frame --------------------------------------------------------------------------------- */
    function render() {
      frames += 1;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = Math.max(1, Math.round(canvas.clientWidth * dpr)), h = Math.max(1, Math.round(canvas.clientHeight * dpr));
      drawnSize = `${canvas.clientWidth}x${canvas.clientHeight}`;
      // A software rasterizer draws the scene at SOFTWARE_SCALE of the canvas (less on a large
      // canvas, within SOFTWARE_PIXELS) and the composite scales it up: the same picture, a
      // fraction of the fill. A GPU draws at full size.
      const rs = software ? Math.min(SOFTWARE_SCALE, Math.sqrt(SOFTWARE_PIXELS / (w * h))) : 1, sw = Math.max(1, Math.round(w * rs)), sh = Math.max(1, Math.round(h * rs));
      if (canvas.width !== w || canvas.height !== h || !RT || RT.w !== sw || RT.h !== sh) {
        canvas.width = w; canvas.height = h; buildTargets(sw, sh);
      }
      const px = dpr * rs; // one CSS pixel, in scene pixels
      const aspect = w / h;
      const cam = camera(aspect);
      const vp = M.mul(cam.proj, cam.view);
      const br = pulse();
      const tinted = signature.tint;
      blend(tinted, look.core, VOICE_TINT, look.speak * (TINT_HOLD + TINT_VOICE * speech.env));
      blend(tinted, tinted, PALE_GOLD, bounded(look.execute * EXECUTE_GOLD * (0.5 - 0.5 * Math.cos(goldAcc)), 0, EXECUTE_GOLD));
      const coreCol = V.scale(tinted, look.coreI * br.light);
      const spinA = spinAcc;
      // The owner's turn (pitch about the screen's horizontal axis, yaw about the construct's
      // own axis) sits outside every layer's ambient turn.
      const base = M.mul(M.translate(...CORE), M.mul(M.scale(CORE_SCALE * br.scale),
        M.mul(M.rotX(orient.pitch + LEAN), M.rotY(orient.yaw))));
      // The voice states' shape (all 1 and 0 in the presence states). Pauses and Reduce Motion
      // hold it: the phases below move only in the loop.
      signature.reach = bounded(1 + OPEN * look.receive * (0.35 + 0.9 * br.b) - GATHER * look.converge, 1 - GATHER, 1 + OPEN);
      signature.seal = bounded(1 - TIGHTEN * look.converge * (0.5 - 0.5 * Math.cos(beat))
        + SEAL_VOICE * look.speak * speech.env, 1 - TIGHTEN, 1 + SEAL_VOICE);
      signature.sway = bounded(SWAY * look.converge * Math.sin(swayAcc), -SWAY, SWAY);
      signature.step = stepAt(stepAcc);
      poseBands(base);
      signature.sweep = bounded(SWEEP * Math.max(look.speak, look.execute), 0, SWEEP);
      pose(POSE.seal, base, signature.seal, 0);
      pose(POSE.ring, base, signature.reach, 0);
      pose(POSE.family, base, signature.reach, signature.sway);
      // Runes and axis: white at rest, the state's own light while it lasts, pale gold with the voice.
      const glyphCol = signature.glyph;
      blend(glyphCol, GLYPH_WHITE, look.core, bounded(0.9 * (look.receive + look.converge + look.confirm + look.fault), 0, 0.9));
      blend(glyphCol, glyphCol, PALE_GOLD, bounded(look.speak * (0.5 + 0.35 * speech.env), 0, 0.85));
      blend(glyphCol, glyphCol, tinted, bounded(look.execute, 0, 1));
      // Listening lights the outer glyph family; an error dims it with the lattice.
      const outer = 1 + 2.2 * look.receive - 0.75 * look.fault, quiet = 1 - 0.8 * look.fault;
      const liftOf = (spec) => (spec.family ? 1 + 0.6 * look.family : 1) * (spec.tier === 3 ? outer : 1)
        * (1 + signature.sweep * passing(spec.order));
      const coreModel = M.mul(base, M.mul(M.rotX(0.32), M.rotY(spinA)));          // network lattice
      const cageModel = M.mul(base, M.mul(M.rotZ(0.2), M.rotY(-spinA * 0.45 + 1.1)));
      const innerModel = M.mul(base, M.mul(M.rotX(0.5), M.rotY(spinA * 2.6)));    // icosahedral frame
      const octaModel = M.mul(base, M.mul(M.rotZ(0.3), M.rotY(-spinA * 1.8 + 0.7)));
      const arcModel = M.mul(base, M.rotY(spinA * 0.2));
      // Tilted rings lean toward the seal stack's plane as the state aligns them.
      const lean = 1 - 0.55 * look.align - SETTLE * look.confirm;
      const ringFrame = (spec) => (spec.tilt === undefined ? (spec.tier === 3 ? POSE.ring : POSE.seal)
        : M.mul(spec.family ? POSE.family : POSE.ring, M.mul(M.rotZ(spec.roll * lean), M.rotX(spec.tilt * lean))));
      const ringModel = (spec, rate) => M.mul(ringFrame(spec), M.rotY(spinA * spec.speed * rate + spec.seed
        + Math.sign(spec.speed) * ((spec.family ? voiceAcc : 0) + signature.step)));
      const coreView = M.apply(cam.view, CORE);
      const cz = coreView[2];
      const ident = M.ident();
      const coreClip = M.apply(vp, CORE);
      const warm = V.scale(EMBER_RED, look.warm * (0.6 + 0.4 * br.b) + 0.3 * look.fault); // error: muted, steady
      const I = look.coreI;
      // Speaking: the voice envelope lifts the core's own light (seals, axis, inner lattice, nucleus),
      // never the labels or orbits. It is 0 whenever nothing may move.
      const voiced = 1 + VOICED * look.speak * speech.env;
      // Thinking draws the orbits in toward the core, by at most 6 %.
      const gather = 1 - 0.06 * look.converge;
      const orbitModel = M.mul(M.translate(...CORE), M.mul(M.scale(gather), M.translate(-CORE[0], -CORE[1], -CORE[2])));

      // The large bands have their own motion (poseBands); the collar turns like a ring. The key light looks at the core from far away.
      for (const st of structure) bandModels[st.spec.name] = st.spec.swing !== undefined ? swing[st.spec.swing].model : M.mul(ringFrame(st.spec), M.rotY(spinA * st.spec.speed + st.spec.seed));
      const lightVP = M.mul(M.ortho(-2.3, 2.3, -2.3, 2.3, 0.5, 12), M.lookAt(V.sub(CORE, V.scale(L_DIR, 6)), CORE, [1, 0, 0]));
      const feat = features();
      Object.assign(frame, { cam, vp, lightVP, feat, br, coreCol });

      // Shadow pass: the structure's depth as the key light sees it.
      if (feat.shadow) {
        gl.bindFramebuffer(gl.FRAMEBUFFER, RT.shadow.fbo);
        gl.viewport(0, 0, RT.shadow.w, RT.shadow.h);
        gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LESS); gl.depthMask(true);
        gl.clear(gl.DEPTH_BUFFER_BIT);
        gl.enable(gl.POLYGON_OFFSET_FILL); gl.polygonOffset(1.5, 2.0);
        gl.useProgram(P.cast.p);
        gl.uniformMatrix4fv(P.cast.u.u_vp, false, lightVP);
        drawStructure(P.cast, bandModels);
        gl.disable(gl.POLYGON_OFFSET_FILL);
      }
      // Ambient occlusion: the structure's view normals and depth, then SSAO over them, blurred.
      if (feat.ao) {
        gl.bindFramebuffer(gl.FRAMEBUFFER, RT.gbuf.fbo);
        gl.viewport(0, 0, RT.gbuf.w, RT.gbuf.h);
        gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LESS); gl.depthMask(true);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
        gl.useProgram(P.gbuf.p);
        gl.uniformMatrix4fv(P.gbuf.u.u_vp, false, vp);
        gl.uniformMatrix4fv(P.gbuf.u.u_view, false, cam.view);
        drawStructure(P.gbuf, bandModels);
        gl.disable(gl.DEPTH_TEST);
        pass(P.ssao, RT.aoA, (u) => {
          bind(0, RT.gbuf.tex, u.u_g);
          gl.uniform1i(u.u_samples, Q.ao);
          gl.uniform2f(u.u_tanHalf, Math.tan(FOV / 2) * aspect, Math.tan(FOV / 2));
          gl.uniform1f(u.u_aoRadius, 0.12);
        });
        pass(P.blur, RT.aoB, (u) => { bind(0, RT.aoA.tex, u.u_src); gl.uniform2f(u.u_dir, 1 / RT.aoA.w, 0); });
        pass(P.blur, RT.aoA, (u) => { bind(0, RT.aoB.tex, u.u_src); gl.uniform2f(u.u_dir, 0, 1 / RT.aoB.h); });
      }

      gl.bindFramebuffer(gl.FRAMEBUFFER, RT.ms || RT.scene.fbo);
      gl.viewport(0, 0, sw, sh);
      gl.clearColor(0, 0, 0, 1);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);

      // Deep space: the volume, distant light field and haze.
      gl.disable(gl.DEPTH_TEST); gl.depthMask(false);
      gl.bindVertexArray(emptyVao);
      gl.useProgram(P.space.p);
      gl.uniform3fv(P.space.u.u_coreCol, coreCol);
      gl.uniform3fv(P.space.u.u_warm, warm);
      gl.uniform1f(P.space.u.u_aspect, aspect);
      gl.uniform1f(P.space.u.u_time, HAZE_SPAN - Math.abs((time % (2 * HAZE_SPAN)) - HAZE_SPAN)); // bounded, continuous
      gl.uniform1f(P.space.u.u_detail, Q.maps ? 1 : 0); // full and reduced: dust and fine haze
      gl.uniform2f(P.space.u.u_center, coreClip[0] * 0.5 + 0.5, coreClip[1] * 0.5 + 0.5);
      gl.uniform2f(P.space.u.u_shift, parallax.x * 0.015, -parallax.y * 0.01);
      gl.drawArrays(gl.TRIANGLES, 0, 3);

      // The structure: opaque and lit, physically based, written to depth.
      if (feat.solid) {
        gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LESS); gl.depthMask(true);
        gl.useProgram(P.solid.p);
        const u = P.solid.u, st = MATERIALS.structure, ac = MATERIALS.accent;
        MAT_BASE.set(st.base, 0); MAT_BASE.set(ac.base, 3);
        MAT_PARAM.set([st.metallic, st.roughness, st.emissive, st.opacity, ac.metallic, ac.roughness, ac.emissive, ac.opacity]);
        gl.uniform3fv(u.u_base, MAT_BASE); gl.uniform4fv(u.u_mat, MAT_PARAM);
        gl.uniformMatrix4fv(u.u_vp, false, vp);
        gl.uniformMatrix4fv(u.u_lightVP, false, lightVP);
        gl.uniform3fv(u.u_eye, cam.eye);
        gl.uniform3fv(u.u_lightDir, L_DIR);
        gl.uniform3fv(u.u_lightCol, V.scale(LIGHT.color, LIGHT.intensity * bounded(0.75 + 0.25 * look.coreI, 0.5, 1.2)));
        gl.uniform3fv(u.u_fillDir, FILL_DIR);
        gl.uniform3fv(u.u_fillCol, V.scale(LIGHT.fillColor, LIGHT.fillIntensity));
        gl.uniform3fv(u.u_corePos, CORE);
        gl.uniform3fv(u.u_coreLight, V.scale(coreCol, LIGHT.core));
        gl.uniform3fv(u.u_ambient, LIGHT.ambient);
        gl.uniform3f(u.u_rimCol, LIGHT.rim[0] * LIGHT.rimGain, LIGHT.rim[1] * LIGHT.rimGain, LIGHT.rim[2] * LIGHT.rimGain);
        gl.uniform3fv(u.u_emit, V.scale(coreCol, 0.6));
        // the accents: vermilion current in Alert, breathing; a steady dim warning in Error
        gl.uniform3fv(u.u_accentEmit, V.scale(EMBER_RED, bounded(look.alert * (1.0 + 0.5 * br.b) + 0.9 * look.fault, 0, 2)));
        gl.uniform1f(u.u_maps, feat.maps ? 1 : 0);
        gl.uniform1f(u.u_useShadow, feat.shadow ? 1 : 0);
        gl.uniform1f(u.u_pcf, Q.pcf);
        gl.uniform1f(u.u_useAO, feat.ao ? 1 : 0);
        gl.uniform1f(u.u_rtime, runeAcc);
        gl.uniform1f(u.u_uvRepeat, 2);
        gl.uniform2f(u.u_screen, sw, sh);
        gl.uniform2f(u.u_shadowTexel, feat.shadow ? 1 / RT.shadow.w : 0, feat.shadow ? 1 / RT.shadow.h : 0);
        bind(0, normalMap, u.u_normalMap);
        bind(1, roughMap, u.u_roughMap);
        bind(2, feat.ao ? RT.aoA.tex : blank, u.u_ao);
        bind(3, feat.shadow ? RT.shadow.tex : blankShadow, u.u_shadowMap);
        drawStructure(P.solid, bandModels);
      }

      // Everything else is light: additive, seen through the core's medium, and hidden where it
      // passes behind the structure (depth-tested, never written).
      gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LEQUAL); gl.depthMask(false);
      gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE);

      // Stars: far away, so they shift only slightly with the camera.
      gl.useProgram(P.sprite.p);
      medium(P.sprite, cam, br);
      setSprite(cam, ident, cz, 1e6, 1.0, NO_WAVE);
      palette(P.sprite, { [GRP.WHITE]: [[0.7, 0.8, 1.0], 0.55] }, 1.0);
      if (shown("stars")) starMesh.draw();

      const nodeColors = nodes.map((n) => {
        if (n.alert && look.alert > 0.01) return V.lerp(ICE, [1.0, 0.3, 0.16], look.alert);
        if (n.review && look.mark > 0.01) return V.lerp(ICE, PALE_GOLD, look.mark);
        return ICE;
      });
      const focus = focusId();
      const orbitGain = nodes.map((n) => {
        let g = 0.42 + nodeGain[n.id] * 0.9;
        if (focus) g *= n.id === focus ? 2.2 : 0.35 + 0.65 * (1 - look.dim);
        return g;
      });
      const orbitGroups = {};
      nodes.forEach((n, g) => { orbitGroups[g] = [nodeColors[g], orbitGain[g]]; });

      // The construct's colours. Ice and white throughout; seals and the two pending marks warm
      // toward pale gold for Review; the current ring and its sparks carry vermilion only in Alert.
      const ringCol = V.lerp(look.core, [1, 1, 1], 0.25);
      const sealCol = V.lerp(tinted, PALE_GOLD, Math.max(look.mark, 0.7 * look.confirm, look.speak * (0.25 + 0.3 * speech.env)) * 0.9); // Review, Confirming, the voice
      const lineGroups = Object.assign({}, orbitGroups, {
        [GRP.FAR]: [V.scale(ICE, 0.5), 0.3],
        [GRP.NET]: [V.scale(look.core, 0.75), 0.15 * br.network * quiet],
        [GRP.CAGE]: [V.scale(look.core, 0.8), 0.3 * br.cage * quiet],
        [GRP.RING]: [ringCol, 0.85 * I * br.rings],
        [GRP.GLYPH]: [glyphCol, look.glyph * I * br.glyphs],
        [GRP.SEAL]: [sealCol, (0.75 + 0.75 * Math.max(look.mark, 0.6 * look.confirm)) * I * br.seals * voiced],
        [GRP.AXIS]: [AXIS_WHITE, 1.3 * I * br.axis * voiced],
        [GRP.PATH]: [V.lerp(ringCol, V.scale(EMBER_RED, 0.9), look.alert + 0.85 * look.fault), (0.85 + 0.45 * look.alert + 0.75 * look.fault) * I * br.rings],
        [GRP.INNER]: [tinted, 0.5 * I * br.light * voiced],
        [GRP.TETHER]: [V.scale(look.core, 0.65), 0.12 * br.network * quiet],
        [GRP.RING2]: [ringCol, 0.85 * I * br.rings],
        [GRP.GLYPH2]: [glyphCol, (0.7 + 0.3 * look.glyph) * I * br.glyphs],
        [GRP.ARC]: [V.scale(look.core, 0.9), 0.5 * I * br.rings * quiet],
        [GRP.MARK]: [V.lerp(GLYPH_WHITE, PALE_GOLD, look.mark), look.glyph * (1 + 0.9 * look.mark) * I * br.glyphs],
      });

      gl.useProgram(P.line.p);
      medium(P.line, cam, br);
      gl.uniform1f(P.line.u.u_ntime, ntime());
      gl.uniformMatrix4fv(P.line.u.u_vp, false, vp);
      gl.uniformMatrix4fv(P.line.u.u_view, false, cam.view);
      gl.uniform2f(P.line.u.u_px, 2 / w, 2 / h);
      gl.uniform1f(P.line.u.u_cz, cz);
      gl.uniform1f(P.line.u.u_radius, 1.7);
      palette(P.line, lineGroups, 0.2);
      const lines = (model, width, wave, lift) => {
        gl.uniformMatrix4fv(P.line.u.u_model, false, model);
        gl.uniform1f(P.line.u.u_width, width * px);
        gl.uniform3fv(P.line.u.u_wave, wave);
        gl.uniform1f(P.line.u.u_lift, lift === undefined ? 1 : lift);
      };
      // Noise displacement, for the lattice shells only (0 for everything else). Thinking stirs it.
      const displace = (amount, seed) => {
        gl.uniform1f(P.line.u.u_disp, bounded(amount, 0, DISPLACE.max));
        gl.uniform1f(P.line.u.u_seed, seed);
      };
      displace(0, 0);
      lines(orbitModel, 1.1, NO_WAVE);
      orbits.draw();
      if (shown("wide")) wideRing.draw();
      if (shown("far-near")) farTraces[0].draw();
      if (shown("far-deep")) farTraces[1].draw();
      lines(coreModel, 0.9, br.wave);
      displace(latticeDisp(), 1.7);
      if (shown("network")) network.draw();
      if (shown("tethers")) tethers.draw();
      lines(cageModel, 1.0, br.wave);
      displace(latticeDisp() * 0.7, 4.3);
      if (shown("cage")) cage.draw();
      displace(0, 0);

      // The construct: seals and rings, each turning at its own related rate. Focused lifts one
      // orbital family (and, in the glyph pass, its key glyphs).
      palette(P.line, lineGroups, 0.32);
      for (const c of construct) {
        if (!shown(c.spec.name)) continue;
        lines(ringModel(c.spec, 1), WIDTH[c.spec.tier] * (c.spec.dashes ? 1.12 : 1), br.wave, liftOf(c.spec));
        c.lines.draw();
        if (c.glyphLines) c.glyphLines.draw(); // only when the glyph program could not be compiled
      }
      lines(innerModel, 1.0, br.wave);
      if (shown("inner")) innerFrame.draw();
      lines(octaModel, 0.9, br.wave);
      if (shown("octa")) outerFrame.draw();
      lines(arcModel, 0.8, br.wave);
      if (shown("arcs")) arcs.draw();
      // The energy axis: a wide faint sheath, then the narrow bright beam. It follows your turn.
      palette(P.line, { [GRP.AXIS]: [AXIS_WHITE, 0.16 * I * br.axis * voiced] }, 0.5);
      lines(base, 7.0, br.wave);
      if (shown("axis")) axis.draw();
      palette(P.line, { [GRP.AXIS]: [AXIS_WHITE, 1.3 * I * br.axis * voiced] }, 0.5);
      lines(base, 1.6, br.wave);
      if (shown("axis")) axis.draw();

      // The runes, instanced: one draw per ring, its glyphs animated in the vertex stage. The
      // heart seal's glyphs hold still while a decision waits (Confirming).
      if (P.glyph) {
        const g = P.glyph.u;
        gl.useProgram(P.glyph.p);
        medium(P.glyph, cam, br);
        gl.uniformMatrix4fv(g.u_vp, false, vp);
        gl.uniformMatrix4fv(g.u_view, false, cam.view);
        gl.uniform2f(g.u_px, 2 / w, 2 / h);
        gl.uniform1f(g.u_cz, cz);
        gl.uniform1f(g.u_radius, 1.7);
        gl.uniform1f(g.u_rtime, runeAcc);
        gl.uniform1f(g.u_family, bounded(look.family, 0, 1));
        palette(P.glyph, lineGroups, 0.32);
        for (const c of construct) {
          if (!c.glyphMesh || !shown(c.spec.name)) continue;
          gl.uniformMatrix4fv(g.u_model, false, ringModel(c.spec, 1));
          gl.uniform1f(g.u_width, WIDTH[c.spec.tier] * px);
          gl.uniform3fv(g.u_wave, br.wave);
          gl.uniform1f(g.u_lift, liftOf(c.spec));
          gl.uniform1f(g.u_shimmer, RUNE.gain * (c.spec.name === "heart" ? 1 - look.confirm : 1));
          c.glyphMesh.draw();
        }
      }

      // The energy ribbons: translucent, displaced, flowing; Review gold, the Alert current,
      // the Listening halo.
      if (P.ribbon) {
        const r = P.ribbon.u, mat = MATERIALS.ribbon;
        gl.useProgram(P.ribbon.p);
        medium(P.ribbon, cam, br);
        gl.uniformMatrix4fv(r.u_vp, false, vp);
        gl.uniformMatrix4fv(r.u_view, false, cam.view);
        gl.uniform1f(r.u_cz, cz);
        gl.uniform1f(r.u_radius, 1.7);
        gl.uniform1f(r.u_ntime, ntime());
        gl.uniform3fv(r.u_eye, cam.eye);
        gl.uniform3fv(r.u_lightDir, L_DIR);
        gl.uniform3fv(r.u_lightCol, V.scale(LIGHT.color, LIGHT.intensity));
        gl.uniform1f(r.u_rough, mat.roughness);
        gl.uniform1f(r.u_opacity, mat.opacity);
        for (const rb of RIBBONS) {
          if (!shown(rb.name)) continue;
          let col = mat.base;
          if (rb.review) col = V.lerp(col, PALE_GOLD, look.mark * 0.9);
          if (rb.alert) col = V.lerp(col, EMBER_RED, bounded(look.alert + look.fault * 0.85, 0, 1));
          const gain = mat.emissive * look.ribbon * I * br.rings * (rb.listen ? 1 + 0.8 * look.receive * (0.6 + 0.4 * br.b) : 1)
            * (rb.alert ? 1 + 0.6 * look.alert + 0.9 * look.fault : 1 - 0.5 * look.fault);
          gl.uniformMatrix4fv(r.u_model, false, M.mul(ringFrame(rb), M.rotY(spinA * rb.speed + rb.seed)));
          gl.uniform4f(r.u_rib, rb.r, rb.w, rb.seed, bounded(DISPLACE.ribbon * (1 + look.stir), 0, DISPLACE.max));
          gl.uniform3fv(r.u_col, col);
          gl.uniform1f(r.u_gain, bounded(gain, 0, 4));
          gl.uniform1f(r.u_flowT, ntime() * rb.flow * 0.5);
          gl.uniform1f(r.u_seed, rb.seed);
          ribbonMesh.draw();
        }
      }

      gl.useProgram(P.sprite.p);
      const spriteGroups = Object.assign({}, orbitGroups, {
        [GRP.NET]: [V.scale(look.core, 0.9), 0.5 * br.nodes * quiet],
        [GRP.WHITE]: [[0.85, 0.95, 1.0], 0.5 * I * br.cage * quiet],
        [GRP.SPARK]: [[0.88, 0.96, 1.0], I * br.sparks * quiet],
        [GRP.PATH]: [V.lerp([0.88, 0.96, 1.0], EMBER_RED, look.alert), (0.7 + 0.5 * look.alert) * I * br.sparks],
      });
      palette(P.sprite, spriteGroups, 0.25);
      setSprite(cam, coreModel, cz, 1.7, 1.0, br.wave);
      if (shown("network")) netPoints.draw();
      setSprite(cam, cageModel, cz, 1.7, 1.0, br.wave);
      if (shown("cage")) cagePoints.draw();
      // Sparks run along their rings, faster than the rings turn.
      for (const c of construct) {
        if (!c.sparks || !shown("sparks") || !shown(c.spec.name)) continue;
        setSprite(cam, ringModel(c.spec, SPARK_RATE), cz, 1.7, 1.0, br.wave);
        c.sparks.draw();
      }

      // Satellites: one glowing body per item, plus a ring when hovered or selected.
      setSprite(cam, ident, cz, 1.7, 1.0, NO_WAVE);
      nodes.forEach((n, g) => {
        const a = n.orbit.phase + orbitAcc * n.orbit.speed;
        n.world = V.add(CORE, V.scale(V.sub(orbitPoint(n.orbit, n.basis, a), CORE), gather)); // on its drawn orbit
        const lift = 1 + nodeGain[n.id] * 0.5 + (focus === n.id ? 0.4 : 0);
        const alertPulse = n.alert ? look.alert * br.b : 0;
        gl.vertexAttrib4f(ATTR.a_i0, n.world[0], n.world[1], n.world[2], 0.13 * lift);
        const recede = focus && focus !== n.id ? 1 - 0.55 * look.dim : 1;
        gl.vertexAttrib4f(ATTR.a_i1, (2.2 + alertPulse) * recede / Math.max(orbitGain[g], 0.2), 0.3, g, 0);
        single.draw();
        if (nodeGain[n.id] > 0.02 || (n.alert && look.alert > 0.01)) {
          gl.vertexAttrib4f(ATTR.a_i0, n.world[0], n.world[1], n.world[2], 0.24 + alertPulse * 0.06);
          gl.vertexAttrib4f(ATTR.a_i1, (1.2 * Math.max(nodeGain[n.id], look.alert * (n.alert ? 0.8 : 0)))
            / Math.max(orbitGain[g], 0.2), 0.3, g, 1);
          single.draw();
        }
        const s = M.apply(vp, n.world);
        projected[n.id] = { x: (s[0] * 0.5 + 0.5) * canvas.clientWidth, y: (0.5 - s[1] * 0.5) * canvas.clientHeight,
          front: M.apply(cam.view, n.world)[2] > cz };
        // Review: an angular corner marker frames the item with proposals awaiting a decision.
        if (n.review && look.mark > 0.01) {
          gl.vertexAttrib4f(ATTR.a_i0, n.world[0], n.world[1], n.world[2], 0.27);
          gl.vertexAttrib4f(ATTR.a_i1, (1.1 * look.mark) / Math.max(orbitGain[g], 0.2), 0.3, g, 2);
          single.draw();
        }
      });

      // The nucleus: a small, tight point of light on the axis, not a sphere of glow. In Alert
      // a faint vermilion veil sits around it, rising and falling with the same breath.
      setSprite(cam, ident, cz, 1e6, 1.0, NO_WAVE);
      palette(P.sprite, { 0: [V.lerp(coreCol, [1, 1, 1], 0.4), 1], 1: [warm, 1], 2: [ICE, 1], 3: [PALE_GOLD, 1] }, 1.0);
      gl.vertexAttrib4f(ATTR.a_i0, CORE[0], CORE[1], CORE[2], 0.20 * br.halo);
      gl.vertexAttrib4f(ATTR.a_i1, 1.5 * voiced, 0.0, 0, 0);
      single.draw();
      gl.vertexAttrib4f(ATTR.a_i0, CORE[0], CORE[1], CORE[2], 0.62 * br.halo);
      gl.vertexAttrib4f(ATTR.a_i1, 0.10 * voiced, 0.0, 0, 0);
      single.draw();
      // Listening: a faint receptive halo just outside the rim, widening and drawing back with the breath.
      if (look.receive > 0.01) {
        gl.vertexAttrib4f(ATTR.a_i0, CORE[0], CORE[1], CORE[2], RECEIVE_SIZE * (1 + 0.14 * br.b));
        gl.vertexAttrib4f(ATTR.a_i1, 0.42 * look.receive, 0.0, 2, 3);
        single.draw();
      }
      // Confirming: a steady pale-gold frame around the heart seal, a decision awaiting your
      // approval. It does not breathe or twinkle, and it is gone once the decision is made.
      if (look.confirm > 0.01) {
        gl.vertexAttrib4f(ATTR.a_i0, CORE[0], CORE[1], CORE[2], CONFIRM_SIZE);
        gl.vertexAttrib4f(ATTR.a_i1, 0.9 * look.confirm, 0.0, 3, 4);
        single.draw();
      }
      if (look.warm + look.fault > 0.01) {
        gl.vertexAttrib4f(ATTR.a_i0, CORE[0], CORE[1], CORE[2], 0.7 * br.halo);
        gl.vertexAttrib4f(ATTR.a_i1, 0.12, 0.0, 1, 0);
        single.draw();
      }

      gl.disable(gl.BLEND);
      gl.depthMask(true);

      postProcess();
      placeLabels();
      report(br, w, h);
    }

    // The core's status, on its status element, for the page, review and tests.
    function report(br, w, h) {
      const deg = (r) => (r * 180) / Math.PI;
      status.dataset.frames = String(frames);
      status.dataset.time = time.toFixed(3);
      status.dataset.loop = moving() ? "running" : "still";
      status.dataset.yaw = (((deg(orient.yaw) % 360) + 360) % 360).toFixed(1);
      status.dataset.turns = deg(orient.yaw).toFixed(1); // unwrapped, for full-turn checks
      status.dataset.pitch = deg(orient.pitch).toFixed(1);
      status.dataset.spin = deg(spinAcc).toFixed(2); // the ambient turn, separate from yours
      status.dataset.drag = drag.id !== null && drag.moved ? "dragging" : coasting() ? "coasting" : "idle";
      status.dataset.breath = br.b.toFixed(3);
      status.dataset.wave = br.wave[1].toFixed(3);      // the expanding band's strength
      status.dataset.radius = br.wave[0].toFixed(3);    // and where it is
      status.dataset.align = look.align.toFixed(2);
      status.dataset.glyph = look.glyph.toFixed(2);
      status.dataset.period = look.period.toFixed(2);
      status.dataset.depth = look.depth.toFixed(2);
      status.dataset.size = `${w}x${h}`;
      status.dataset.builds = String(builds);
      for (const key of Object.keys(EXTRA)) status.dataset[key] = look[key].toFixed(2);
      status.dataset.family = look.family.toFixed(2);
      status.dataset.beam = look.beam.toFixed(2);
      status.dataset.ribbon = look.ribbon.toFixed(2);
      status.dataset.accent = [look.warm, look.alert, look.mark].map((v) => v.toFixed(2)).join(" ");
      // each state's signature as drawn: ring size, seal size, sway, the family's own turn, light
      status.dataset.reach = signature.reach.toFixed(3);
      status.dataset.seal = signature.seal.toFixed(3);
      status.dataset.sway = signature.sway.toFixed(3);
      status.dataset.turn = voiceAcc.toFixed(3);
      status.dataset.step = signature.step.toFixed(3);
      // each large band: round the axis, lean, roll, size; then its highlight's place and strength, its rim
      for (let i = 0; i < 2; i++) {
        const w = swing[i];
        status.dataset[i ? "keel" : "gimbal"] = `${w.turn.toFixed(4)} ${w.tilt.toFixed(4)} ${w.rollAcc.toFixed(4)} ${w.open.toFixed(4)} ${w.runAcc.toFixed(4)} ${w.glow.toFixed(3)} ${w.edgeCol.map((v) => v.toFixed(3)).join(" ")} ${w.runCol.map((v) => v.toFixed(3)).join(" ")}`;
      }
      status.dataset.sweep = `${signature.sweep.toFixed(2)} ${sweepAcc.toFixed(2)}`;
      status.dataset.tint = signature.tint.map((v) => v.toFixed(2)).join(" ");
      status.dataset.runes = signature.glyph.map((v) => v.toFixed(2)).join(" ");
      status.dataset.envelope = speech.env.toFixed(3);
      status.dataset.clock = speech.clock.toFixed(3);
      status.dataset.viseme = speech.vCursor > 0 ? VISEMES[speech.vClass[speech.vCursor - 1]] : "";
      let finite = true;
      for (const key of Object.keys(look)) {
        const v = look[key];
        if (Array.isArray(v) ? !v.every(Number.isFinite) : !Number.isFinite(v)) finite = false;
      }
      for (const w of swing) if (!w.model.every(Number.isFinite)) finite = false;
      if (!finite) stats.nonFinite += 1;
      status.dataset.finite = String(finite);
      // What was rendered, and how: the tier, each pass as this GPU ran it, the layers drawn.
      const feat = frame.feat;
      status.dataset.quality = tier;
      status.dataset.shadow = feat.shadow ? String(RT.shadow.w) : "off";
      status.dataset.ao = feat.ao ? `ssao ${Q.ao}` : "local";
      status.dataset.volume = feat.volume === "march" ? `march ${Q.volume}` : feat.volume;
      status.dataset.maps = feat.maps ? "normal roughness" : "off";
      status.dataset.absorb = feat.absorb;
      status.dataset.glyphs = feat.glyphs;
      status.dataset.solid = feat.solid ? "pbr" : "off";
      status.dataset.bloom = `${(floatOK ? bloomCut : 0.35).toFixed(2)} ${bounded(look.bloom * bloomGain, 0, 2).toFixed(2)} ${Q.bloomLevels}`;
      status.dataset.tone = "aces";
      status.dataset.disp = latticeDisp().toFixed(4);
      status.dataset.ntime = ntime().toFixed(3);
      status.dataset.rtime = runeAcc.toFixed(3);
      status.dataset.instances = `glyph ${instanceCount.glyph} stud ${instanceCount.stud} line ${instanceCount.line} sprite ${instanceCount.sprite}`;
      status.dataset.layers = layerSummary();
      status.dataset.hidden = [...hidden].join(" ");
      status.dataset.ready = "true";
    }

    // The layers drawn, by kind; glyph groups are the drawn layers that carry glyphs.
    function layerSummary() {
      const count = {};
      let glyphGroups = 0;
      for (const l of LAYERS) {
        if (!shown(l.id)) continue;
        count[l.kind] = (count[l.kind] || 0) + 1;
        if (l.glyphs) glyphGroups += 1;
      }
      return ["orbit", "circle", "lattice", "structure", "ribbon", "accent", "light", "detail"]
        .map((k) => `${k} ${count[k] || 0}`).concat(`glyph-groups ${glyphGroups}`).join(" ");
    }

    function setSprite(cam, model, cz, radius, size, wave) {
      gl.uniformMatrix4fv(P.sprite.u.u_proj, false, cam.proj);
      gl.uniformMatrix4fv(P.sprite.u.u_view, false, cam.view);
      gl.uniformMatrix4fv(P.sprite.u.u_model, false, model);
      gl.uniform1f(P.sprite.u.u_cz, cz);
      gl.uniform1f(P.sprite.u.u_radius, radius);
      gl.uniform1f(P.sprite.u.u_time, time % TWINKLE_WRAP); // bounded, continuous
      gl.uniform1f(P.sprite.u.u_size, size);
      gl.uniform3fv(P.sprite.u.u_wave, wave);
    }

    function pass(prog, dst, setup) {
      gl.bindVertexArray(emptyVao);
      gl.bindFramebuffer(gl.FRAMEBUFFER, dst ? dst.fbo : null);
      gl.viewport(0, 0, dst ? dst.w : canvas.width, dst ? dst.h : canvas.height);
      gl.useProgram(prog.p);
      setup(prog.u);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }
    const bind = (unit, tex, loc) => { gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, tex); gl.uniform1i(loc, unit); };

    function postProcess() {
      if (RT.ms) {
        gl.bindFramebuffer(gl.READ_FRAMEBUFFER, RT.ms);
        gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, RT.scene.fbo);
        gl.blitFramebuffer(0, 0, RT.w, RT.h, 0, 0, RT.w, RT.h, gl.COLOR_BUFFER_BIT, gl.NEAREST);
      }
      gl.disable(gl.DEPTH_TEST);
      const { cam, vp, lightVP, feat, br, coreCol } = frame;
      // The light beam, at half or quarter size: ray-marched with the shadow map, or analytic.
      if (feat.volume !== "off") {
        pass(P.volume, RT.volume, (u) => {
          gl.uniformMatrix4fv(u.u_invVP, false, M.invert(vp));
          gl.uniformMatrix4fv(u.u_lightVP, false, lightVP);
          gl.uniform3fv(u.u_eye, cam.eye);
          gl.uniform3fv(u.u_lightDir, L_DIR);
          gl.uniform3fv(u.u_center, CORE);
          gl.uniform3fv(u.u_camFwd, V.norm(V.sub(CORE, cam.eye)));
          const gain = bounded(BEAM.gain * look.beam * (0.85 + 0.15 * br.b), 0, 1.5);
          gl.uniform3fv(u.u_beamCol, V.scale(V.lerp(LIGHT.color, coreCol, 0.3), gain));
          gl.uniform4f(u.u_beam, BEAM.radius * CORE_SCALE, BEAM.half, BEAM.density, BEAM.g);
          gl.uniform1i(u.u_steps, feat.volume === "march" ? Math.min(32, Q.volume) : 0);
          gl.uniform1f(u.u_ntime, ntime());
          gl.uniform1f(u.u_useShadow, feat.shadow ? 1 : 0);
          gl.uniform1f(u.u_useDepth, feat.ao ? 1 : 0);
          bind(3, feat.shadow ? RT.shadow.tex : blankShadow, u.u_shadowMap);
          bind(4, feat.ao ? RT.gbuf.tex : blank, u.u_g);
        });
      }
      pass(P.bright, RT.halfA, (u) => {
        bind(0, RT.scene.tex, u.u_src);
        gl.uniform2f(u.u_texel, 1 / RT.w, 1 / RT.h);
        gl.uniform1f(u.u_thresh, floatOK ? bloomCut : 0.35);
        gl.uniform1f(u.u_knee, BLOOM.knee);
      });
      const blur = (a, b) => {
        pass(P.blur, b, (u) => { bind(0, a.tex, u.u_src); gl.uniform2f(u.u_dir, 1 / a.w, 0); });
        pass(P.blur, a, (u) => { bind(0, b.tex, u.u_src); gl.uniform2f(u.u_dir, 0, 1 / b.h); });
      };
      blur(RT.halfA, RT.halfB);
      if (Q.bloomLevels > 1) {
        pass(P.copy, RT.quarterA, (u) => bind(0, RT.halfA.tex, u.u_src));
        blur(RT.quarterA, RT.quarterB);
        blur(RT.quarterA, RT.quarterB);
      }
      pass(P.composite, null, (u) => {
        bind(0, RT.scene.tex, u.u_scene);
        bind(1, RT.halfA.tex, u.u_bloomA);
        bind(2, RT.quarterA.tex, u.u_bloomB);
        bind(3, feat.volume !== "off" ? RT.volume.tex : blank, u.u_volume);
        gl.uniform1f(u.u_bloom, bounded(look.bloom * bloomGain, 0, 2));
        gl.uniform1f(u.u_bloomB_on, Q.bloomLevels > 1 ? 1 : 0);
        gl.uniform1f(u.u_exposure, bounded(look.exposure, 0.5, 1.5));
        gl.uniform1f(u.u_sat, bounded(look.sat, 0, 1.2));
        gl.uniform1f(u.u_volumeGain, feat.volume !== "off" ? 1 : 0);
        gl.uniform1f(u.u_keep, TONE.keep);
        gl.uniform3fv(u.u_lift, TONE.lift);
        gl.uniform3fv(u.u_gain, TONE.gain);
      });
      gl.enable(gl.DEPTH_TEST);
    }

    /* --- loop: runs only while something may move ------------------------------------------ */
    let raf = 0, last = 0, contextLost = false, active = true;
    function tick(now) {
      raf = 0;
      if (contextLost) return;
      const dt = last ? Math.min(0.05, (now - last) / 1000) : 0;
      if (opts.onFrame) opts.onFrame(now, last);
      last = now;
      if (moving()) {
        time += dt;
        if (drag.id === null) spinAcc = (spinAcc + dt * look.spin) % WRAP; // waits while you hold the core
        orbitAcc = (orbitAcc + dt * look.orbit * 3.0) % WRAP;
        noiseAcc = (noiseAcc + dt * (1 + 1.5 * look.stir)) % (2 * NOISE_SPAN);
        runeAcc = (runeAcc + dt) % RUNE_WRAP;
        voiceAcc = (voiceAcc + dt * (SPEAK_TURN * look.speak - THINK_TURN * look.converge)) % (Math.PI * 2);
        swayAcc = (swayAcc + dt * SWAY_RATE * look.converge) % (Math.PI * 2); // waits, in place, outside Thinking
        swingBands(dt);
        sweepAcc = (sweepAcc + dt * SWEEP_RATE * Math.max(look.speak, look.execute)) % construct.length;
        stepAcc = (stepAcc + (dt / STEP_SECONDS) * look.execute) % 12; // twelve steps are a full turn: no jump
        goldAcc = (goldAcc + (dt / EXECUTE_CYCLE) * Math.PI * 2 * look.execute) % (Math.PI * 2);
        const next = beat + (dt * Math.PI * 2) / look.period;
        if (next >= Math.PI * 2) beatOdd = 1 - beatOdd; // which way the thinking band travels
        beat = next % (Math.PI * 2);
        // the speech clock runs with the scene and never past the end of the speech
        if (voice.speaking) speech.clock = Math.min(speech.clock + dt, speech.duration || MAX_SPEAK_SECONDS);
      }
      envelope(dt);
      ease(dt);
      try {
        render();
      } catch (error) {
        status.dataset.error = String(error.message || error);
        throw error;
      }
      // A state change made during this frame (the soak, an event) may already have asked for
      // the next one: never ask twice, or two loops would run.
      if (moving() && active && !document.hidden) { if (!raf) raf = requestAnimationFrame(tick); } else last = 0;
    }
    // One frame at most is ever pending, and none while the page is hidden or the core is
    // not shown (setActive(false), as when the live page leaves Today).
    function requestRender() { if (!raf && !contextLost && active && !document.hidden) raf = requestAnimationFrame(tick); }

    /* --- the items' labels ------------------------------------------------------------------- */
    // One button per item, over the canvas: focusable, named and pressed when selected. Each is
    // kept inside the canvas, so a label on the left of a narrow core is never cut off.
    const labelLayer = opts.labels || null;
    const labels = {}, labelWidth = {}, labelHeight = {};
    function makeLabels() {
      for (const id of Object.keys(labels)) { labels[id].remove(); delete labels[id]; delete labelWidth[id]; delete labelHeight[id]; }
      if (!labelLayer) return;
      for (const n of nodes) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "node-label";
        b.dataset.node = n.id;
        b.setAttribute("aria-label", n.aria);
        const dot = document.createElement("span"); dot.className = "dot";
        const text = document.createElement("span"); text.className = "text"; text.textContent = n.label;
        b.append(dot, text);
        b.addEventListener("pointerenter", () => setHover(n.id));
        b.addEventListener("pointerleave", () => setHover(null));
        b.addEventListener("focus", () => setHover(n.id));
        b.addEventListener("blur", () => setHover(null));
        b.addEventListener("click", () => select(ui.selected === n.id ? null : n.id));
        labelLayer.append(b);
        labels[n.id] = b;
      }
    }

    // Labels that would overlap are moved apart vertically, nearest the top first.
    const placed = [];
    function placeLabels() {
      const cw = canvas.clientWidth, ch = canvas.clientHeight;
      placed.length = 0;
      for (const n of nodes) {
        const p = projected[n.id], b = labels[n.id];
        if (!p || !b) continue;
        const left = p.x < cw / 2;
        const w = labelWidth[n.id] || (labelWidth[n.id] = b.offsetWidth);
        const h = labelHeight[n.id] || (labelHeight[n.id] = b.offsetHeight || 24);
        placed.push({ n, b, p, w, h, x: Math.max(4, Math.min(cw - w - 4, left ? p.x - 18 - w : p.x + 18)), y: p.y - h / 2 });
      }
      placed.sort((a, b) => a.y - b.y);
      for (let i = 0; i < placed.length; i++) {
        for (let j = 0; j < i; j++) {
          const a = placed[j], c = placed[i];
          if (c.x < a.x + a.w && a.x < c.x + c.w && c.y < a.y + a.h + 4) c.y = a.y + a.h + 4;
        }
      }
      for (const { n, b, p, x, y, h } of placed) {
        b.style.transform = `translate(${Math.round(x)}px, ${Math.round(Math.max(4, Math.min(ch - h - 4, y)))}px)`;
        b.dataset.x = String(Math.round(p.x)); // the satellite's own position on the canvas
        b.dataset.y = String(Math.round(p.y));
        b.classList.toggle("is-rear", !p.front);
        b.classList.toggle("is-receded", !!focusId() && focusId() !== n.id);
        b.classList.toggle("is-hover", ui.hover === n.id);
        b.classList.toggle("is-selected", ui.selected === n.id);
        b.classList.toggle("is-alert", n.alert && goal().alert > 0.5);
        b.classList.toggle("is-review", n.review && goal().mark > 0.5);
        b.setAttribute("aria-pressed", String(ui.selected === n.id));
      }
    }

    function setHover(id) {
      const next = nodes.some((n) => n.id === id) ? id : null;
      if (ui.hover === next) return;
      ui.hover = next;
      status.dataset.hover = next || "";
      requestRender();
    }

    // Selecting an item lights it and its orbit; the page shows what it is (onSelect).
    function select(id, quiet) {
      const was = ui.selected;
      ui.selected = nodes.some((n) => n.id === id) ? id : null;
      status.dataset.selected = ui.selected || "";
      for (const id of Object.keys(labels)) labels[id].setAttribute("aria-pressed", String(ui.selected === id));
      if (opts.onSelect && !quiet && was !== ui.selected) opts.onSelect(ui.selected, was);
      requestRender();
    }

    // The items to orbit the core, as the page gives them (the live page: today's, from the
    // server). Only their orbits are rebuilt; the construct and its state carry on.
    function setNodes(list, focus) {
      nodes = prepare(list);
      const ids = new Set(nodes.map((n) => n.id));
      for (const id of Object.keys(nodeGain)) if (!ids.has(id)) delete nodeGain[id];
      for (const n of nodes) if (!(n.id in nodeGain)) nodeGain[n.id] = 0;
      for (const id of Object.keys(projected)) if (!ids.has(id)) delete projected[id];
      defaultFocus = ids.has(focus) ? focus : null;
      if (ui.hover && !ids.has(ui.hover)) setHover(null);
      if (ui.selected && !ids.has(ui.selected)) select(null, true);
      if (!contextLost) { orbits.free(); orbits = lineMesh(orbitSegments()); }
      makeLabels();
      status.dataset.nodes = nodes.map((n) => n.id).join(" ");
      status.dataset.urgent = nodes.filter((n) => n.alert).map((n) => n.id).join(" ");
      if (!moving()) ease(0);
      requestRender();
    }

    // A presence state, from the page (the live page: the server's). With endVoice, any voice
    // state ends as well, as if the session were idle (the study's state buttons do this).
    function setPresence(name, endVoice) {
      if (!PRESENCE_STATES.includes(name)) return false;
      ui.state = name;
      if (endVoice) {
        if (voice.state !== "idle") clearVoice("idle");
        voice.outcome = ""; voice.profile = "";
      }
      refresh();
      return true;
    }

    // An action the owner confirmed is being carried out, or no longer is. The page says so
    // around the real request; the core never infers it, and Paused stays Paused.
    function setExecuting(on) {
      if (ui.executing === !!on) return;
      ui.executing = !!on;
      refresh();
    }

    function info() {
      return { visual: visual(), presence: ui.state, voice: voice.state, profile: voice.profile,
        outcome: voice.outcome, sample: voice.sample, speaking: voice.speaking, correlation: voice.correlation,
        clock: speech.clock, moving: moving(), still: ui.still, held: voice.held, selected: ui.selected, hover: ui.hover,
        nonFinite: stats.nonFinite, quality: tier };
    }

    // The core's status follows the state it shows; the page writes its own caption (onChange).
    function refresh() {
      const v = visual();
      status.dataset.state = v;
      status.dataset.presence = ui.state;
      status.dataset.voice = voice.state;
      status.dataset.profile = voice.profile;
      status.dataset.speaking = String(voice.speaking);
      status.dataset.correlation = voice.correlation;
      status.dataset.marks = String(speech.count + speech.vCount);
      status.dataset.outcome = voice.outcome;
      status.dataset.accepted = String(voice.accepted);
      status.dataset.rejected = String(voice.rejected);
      status.dataset.lastEvent = voice.last;
      if (!moving()) ease(0); // still: take the new look at once, nothing animates
      if (opts.onChange) opts.onChange(info());
      requestRender();
    }

    /* --- voice: presentation events from a voice session ---------------------------------------- */
    const isNum = (v, lo, hi) => typeof v === "number" && Number.isFinite(v) && v >= lo && v <= hi;
    const plain = (o) => !!o && typeof o === "object" && !Array.isArray(o)
      && (Object.getPrototypeOf(o) === Object.prototype || Object.getPrototypeOf(o) === null);
    // Check one event against the contract. Any field outside it, or any value that is not one
    // of the contract's fixed words or bounded numbers, rejects the whole event: text such as
    // a transcript, an answer, a path or model output has nowhere to go. Each field is read
    // once, into a clean copy; the timing is copied into the fixed arrays only once it passed.
    function validate(raw) {
      if (!plain(raw)) return [null, "not_object"];
      const keys = Object.keys(raw);
      if (keys.length > VOICE_KEYS.length || keys.some((k) => !VOICE_KEYS.includes(k))) return [null, "unknown_field"];
      const e = {};
      for (const k of keys) e[k] = raw[k];
      if (!VOICE_STATES.includes(e.state)) return [null, "bad_state"];
      if (e.event !== `voice.${e.state}`) return [null, "bad_event"];
      if (!VOICE_PHASES.includes(e.phase)) return [null, "bad_phase"];
      if (typeof e.correlation !== "string" || !CORRELATION.test(e.correlation)) return [null, "bad_correlation"];
      if ("speaking" in e && typeof e.speaking !== "boolean") return [null, "bad_speaking"];
      if ("profile" in e && !VOICE_PROFILES.includes(e.profile)) return [null, "bad_profile"];
      if ("reason" in e && !VOICE_REASONS.includes(e.reason)) return [null, "bad_reason"];
      if ("progress" in e && !isNum(e.progress, 0, 1)) return [null, "bad_progress"];
      if ("duration" in e && !isNum(e.duration, 0, MAX_SPEAK_SECONDS)) return [null, "bad_duration"];
      if ("hum" in e && typeof e.hum !== "boolean") return [null, "bad_hum"];
      const shown = VOICE_BEHAVIORS[e.state];
      if (("behavior" in e && e.behavior !== shown[0]) || ("motion" in e && e.motion !== shown[1])
        || ("intensity" in e && !isNum(e.intensity, 0, 1)) || ("accent" in e && !VOICE_ACCENTS.includes(e.accent))) {
        return [null, "bad_presentation"];
      }
      if ("timing" in e) {
        if (!Array.isArray(e.timing) || e.timing.length > MAX_MARKS) return [null, "bad_timing"];
        const marks = [];
        let last = 0;
        for (const raw of e.timing) {
          if (!plain(raw)) return [null, "bad_timing"];
          const mk = Object.keys(raw), m = { t: raw.t, kind: raw.kind, viseme: raw.viseme };
          if (!MARK_KINDS.includes(m.kind) || !isNum(m.t, last, MAX_SPEAK_SECONDS)) return [null, "bad_timing"];
          const ok = m.kind === "viseme"
            ? mk.length === 3 && mk.includes("viseme") && VISEMES.includes(m.viseme)
            : mk.length === 2;
          if (!ok || !mk.includes("t") || !mk.includes("kind")) return [null, "bad_timing"];
          marks.push(m); last = m.t;
        }
        e.timing = marks;
      }
      return [e, null];
    }

    function clearVoice(state) {
      voice.state = state; voice.speaking = false; voice.held = false;
      speech.count = speech.vCount = speech.cursor = speech.vCursor = 0;
      speech.clock = speech.duration = 0;
      if (!moving()) speech.env = 0;
    }
    function seek(progress) {
      if (!(speech.duration > 0)) return;
      speech.clock = progress * speech.duration;
      speech.cursor = 0; speech.vCursor = 0; // the envelope finds its place again from the start
    }
    function enter(e) {
      clearVoice(e.state);
      voice.profile = e.profile || "";
      voice.correlation = e.correlation;
      voice.outcome = e.state === "idle" && OUTCOME_REASONS.includes(e.reason) ? e.reason : "";
      voice.speaking = e.state === "speaking" && e.speaking === true;
      if (!voice.speaking) return;
      speech.duration = e.duration || 0;
      for (const m of e.timing || []) {
        if (m.kind === "viseme") { speech.vTimes[speech.vCount] = m.t; speech.vClass[speech.vCount] = VISEMES.indexOf(m.viseme); speech.vCount += 1; }
        else { speech.times[speech.count] = m.t; speech.kinds[speech.count] = m.kind === "sentence" ? 1 : 0; speech.count += 1; }
      }
      if ("progress" in e) seek(e.progress);
    }
    // Receive one presentation event. A start enters its state; progress moves the speech
    // clock; an end returns the core to the presence state (an error always settles back).
    // An event for a state that is not the current one is accepted and changes nothing.
    function present(raw, sample) {
      let checked;
      try { checked = validate(raw); } catch (_) { checked = [null, "not_object"]; } // a hostile getter, a proxy
      const [e, why] = checked;
      if (!e) { // nothing changes and nothing is drawn; only the count says it was refused
        voice.rejected += 1; voice.last = why;
        status.dataset.rejected = String(voice.rejected);
        status.dataset.lastEvent = why;
        return false;
      }
      voice.accepted += 1; voice.last = "accepted"; voice.sample = !!sample;
      if (e.phase === "start") enter(e);
      else if (e.state === voice.state && e.phase === "progress") {
        // speech held part-way and continued: the same speaking state, standing still meanwhile
        if (e.state === "speaking" && (e.reason === "paused" || e.reason === "resumed")) {
          voice.held = e.reason === "paused"; voice.speaking = !voice.held;
        }
        if (e.state === "speaking" && "progress" in e) seek(e.progress);
      } else if (e.state === voice.state && e.state !== "idle") {
        if (e.state === "confirming" && OUTCOME_REASONS.includes(e.reason)) voice.outcome = e.reason;
        clearVoice("idle");
      }
      refresh();
      return true;
    }
    // The hook a voice session will use: a "kaguya:voice" event whose detail is one
    // presentation event. Nothing else is read from it. No voice session sends one yet.
    if (opts.hook !== false) document.addEventListener("kaguya:voice", (e) => present(e.detail, false), on);

    // Still: Reduce Motion or the page's own motion switch. The look is taken at once and
    // nothing moves by itself; turning and selection still draw, one frame each.
    function setStill(still) {
      ui.still = !!still;
      status.dataset.motion = ui.still ? "still" : "on";
      if (ui.still) ease(0);
      if (opts.onChange) opts.onChange(info());
      requestRender();
    }

    function nearest(x, y) {
      let best = null, bestD = 30;
      for (const n of nodes) {
        const p = projected[n.id];
        if (!p) continue;
        const d = Math.hypot(p.x - x, p.y - y);
        if (d < bestD) { bestD = d; best = n.id; }
      }
      return best;
    }

    /* --- turning the core: pointer, touch and keyboard -------------------------------------------- */
    function turnBy(dYaw, dPitch) {
      orient.goalYaw += dYaw;
      orient.goalPitch = clampPitch(orient.goalPitch + dPitch);
      if (!moving()) { orient.yaw = orient.goalYaw; orient.pitch = orient.goalPitch; }
      requestRender();
    }

    canvas.addEventListener("pointerdown", (e) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      drag.id = e.pointerId;
      drag.x0 = drag.x = e.clientX; drag.y0 = drag.y = e.clientY;
      drag.t = e.timeStamp; drag.moved = false; drag.suppressClick = false;
      orient.vy = orient.vp = 0; // taking hold of the core stops its coast
      try { canvas.setPointerCapture(e.pointerId); } catch (_) { /* the pointer is already gone */ }
    }, on);

    canvas.addEventListener("pointermove", (e) => {
      const r = canvas.getBoundingClientRect();
      const x = e.clientX - r.left, y = e.clientY - r.top;
      if (drag.id === e.pointerId) {
        if (!drag.moved && Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) < DRAG_PX) return;
        if (!drag.moved) { drag.moved = true; setHover(null); canvas.classList.add("is-dragging"); }
        const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
        const dt = Math.max(8, e.timeStamp - drag.t) / 1000; // events in one frame never divide by ~0
        const cap = (v) => Math.max(-MAX_SPIN, Math.min(MAX_SPIN, v));
        orient.vy = cap(orient.vy * 0.5 + ((dx * DRAG_RATE) / dt) * 0.5);
        orient.vp = cap(orient.vp * 0.5 + ((dy * DRAG_RATE) / dt) * 0.5);
        drag.x = e.clientX; drag.y = e.clientY; drag.t = e.timeStamp;
        turnBy(dx * DRAG_RATE, dy * DRAG_RATE);
        return;
      }
      if (moving()) { // pointer parallax; frozen when paused or still
        parallax.tx = (x / r.width) * 2 - 1;
        parallax.ty = (y / r.height) * 2 - 1;
      }
      setHover(nearest(x, y));
      canvas.style.cursor = ui.hover ? "pointer" : "";
    }, on);

    function endDrag(e, coast) {
      if (drag.id !== e.pointerId) return;
      const moved = drag.moved;
      drag.id = null;
      drag.moved = false;
      canvas.classList.remove("is-dragging");
      // A drag is never also a click: the click that follows its release is ignored.
      drag.suppressClick = moved;
      // Coast only after a real drag that was still moving when released, and only when
      // something may move by itself.
      const recent = e.timeStamp - drag.t < 90;
      if (!(coast && moved && recent && moving())) orient.vy = orient.vp = 0;
      try { if (canvas.hasPointerCapture(e.pointerId)) canvas.releasePointerCapture(e.pointerId); } catch (_) { /* gone */ }
      requestRender();
    }
    canvas.addEventListener("pointerup", (e) => endDrag(e, true), on);
    canvas.addEventListener("pointercancel", (e) => endDrag(e, false), on);
    canvas.addEventListener("lostpointercapture", (e) => endDrag(e, false), on);

    canvas.addEventListener("pointerleave", () => {
      if (drag.id !== null) return;
      setHover(null);
      if (moving()) { parallax.tx = 0; parallax.ty = 0; }
    }, on);
    canvas.addEventListener("click", (e) => {
      if (drag.suppressClick) { drag.suppressClick = false; return; }
      const r = canvas.getBoundingClientRect();
      const id = nearest(e.clientX - r.left, e.clientY - r.top);
      if (id) select(ui.selected === id ? null : id);
      else if (ui.selected) select(null);
    }, on);

    // Back to the default orientation the short way, however many full turns were made.
    function home() {
      orient.vy = orient.vp = 0;
      const turns = Math.round(orient.yaw / (Math.PI * 2)) * Math.PI * 2;
      orient.yaw -= turns;
      orient.goalYaw = 0; orient.goalPitch = 0;
      if (!moving()) { orient.yaw = 0; orient.pitch = 0; }
      requestRender();
    }

    // Keyboard: the canvas takes focus; arrows turn the core 15 degrees, Home returns it.
    const KEYS = { ArrowLeft: [-KEY_STEP, 0], ArrowRight: [KEY_STEP, 0], ArrowUp: [0, -KEY_STEP], ArrowDown: [0, KEY_STEP] };
    canvas.addEventListener("keydown", (e) => {
      if (KEYS[e.key]) {
        e.preventDefault();
        orient.vy = orient.vp = 0;
        turnBy(...KEYS[e.key]);
      } else if (e.key === "Home") {
        e.preventDefault();
        home();
      }
    }, on);

    // The canvas follows its box, wherever the page lays it out; orientation is kept, only the
    // render targets change.
    // Only a real change of size draws: observing the canvas reports its first size too.
    let drawnSize = "";
    const resized = new ResizeObserver(() => {
      if (`${canvas.clientWidth}x${canvas.clientHeight}` === drawnSize) return;
      for (const id of Object.keys(labelWidth)) { delete labelWidth[id]; delete labelHeight[id]; }
      requestRender();
    });
    resized.observe(canvas);
    // A hidden page draws nothing and keeps no frame pending; it continues where it was when
    // shown again (the first frame after has no time step, so nothing jumps).
    document.addEventListener("visibilitychange", () => {
      status.dataset.visibility = document.hidden ? "hidden" : "visible";
      if (document.hidden) {
        if (raf) { cancelAnimationFrame(raf); raf = 0; }
        last = 0;
      } else requestRender();
    }, on);
    // A lost context stops the loop. A restored one gets every GPU resource built again from
    // the plain data, and the scene carries on from the same state and orientation.
    canvas.addEventListener("webglcontextlost", (e) => {
      e.preventDefault(); // ask the browser to restore the context
      contextLost = true;
      status.dataset.gl = "lost";
      if (raf) { cancelAnimationFrame(raf); raf = 0; }
      last = 0; RT = null;
    }, on);
    canvas.addEventListener("webglcontextrestored", () => {
      contextLost = false;
      try {
        createGPU();
      } catch (error) {
        status.dataset.gl = "failed";
        status.dataset.error = String(error.message || error).slice(0, 300);
        return;
      }
      status.dataset.gl = "webgl2";
      status.dataset.restored = String(Number(status.dataset.restored || 0) + 1);
      requestRender();
    }, on);

    // Shown or not: a core that is not on screen (the live page off Today) draws nothing and
    // keeps no frame pending, and carries on from the same state when shown again.
    function setActive(shown) {
      active = !!shown;
      status.dataset.active = String(active);
      if (!active) { if (raf) { cancelAnimationFrame(raf); raf = 0; } last = 0; } else requestRender();
    }

    // The rendering tier: its passes' targets are made again at the next frame.
    function setQuality(name) {
      if (!QUALITY_NAMES.includes(name) || name === tier) return false;
      tier = name; Q = QUALITY[tier];
      freeTargets();
      requestRender();
      return true;
    }
    // Hide or show one layer; it keeps its own motion while hidden.
    function setLayer(id, on) {
      if (!LAYER_IDS.includes(id)) return false;
      if (on) hidden.delete(id); else hidden.add(id);
      requestRender();
      return true;
    }

    function destroy() {
      setActive(false);
      listening.abort();
      resized.disconnect();
      for (const id of Object.keys(labels)) { labels[id].remove(); delete labels[id]; }
    }

    // Start.
    setNodes(opts.nodes, opts.focus);
    setStill(ui.still);
    refresh();
    status.dataset.visibility = document.hidden ? "hidden" : "visible";
    status.dataset.active = "true";
    ease(0);
    requestRender();
    return {
      setPresence, setExecuting, present: (raw, sample) => present(raw, !!sample), setStill, setNodes, select,
      hover: setHover, turnBy, home, setActive, destroy, info, requestRender, setQuality, setLayer,
      layers: () => LAYERS.map((l) => Object.assign({}, l, { shown: shown(l.id) })),
      label: (id) => labels[id] || null,
    };
  }

  window.KaguyaCore = Object.freeze({
    create, PRESENCE_STATES: PRESENCE_STATES.slice(), VOICE_STATES: VOICE_STATES.slice(),
    VOICE_LOOKS: VOICE_LOOKS.slice(), VOICE_BEHAVIORS: JSON.parse(JSON.stringify(VOICE_BEHAVIORS)),
  });
})();
