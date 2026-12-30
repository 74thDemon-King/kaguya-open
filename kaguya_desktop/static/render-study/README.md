# Kaguya render study

An isolated 3D rendering study of the Kaguya presence: a suspended runic construct, built from luminous rings, invented glyphs, geometric seals and an inner energy axis, inside its network lattice, alone in deep space. You can turn it through 360 degrees. It breathes with one coordinated pulse per state, and once per breath a band of light travels out through its rings.

It uses sample content only. It reads no Kaguya data, no project folders, no notes and no `~/.kaguya`, and it makes no network request. The live command center (`/`) does not load this study. The two share one renderer, in `static/core/` (`gl.js`, `core.js`): the live page draws its core with it from the server's data, and this study loads the same files with its sample data. The study is kept for reference.

- The core is the only subject: a runic construct drawn with lines and small points of light, plus three thin, dark, lit bands of structure around the axis. There is no closed surface, sphere or floor.
- Primary, secondary and distant circles and glyph rings form a hierarchy. Review is shown with abstract marks.
- The rendering has layered depth, shader-driven light and real fallbacks. See [Rendering](#rendering).
- The core shows the voice session's states and accepts its presentation events through a validated hook. The study adds developer-only sample events, page-visibility handling and a 60-second soak mode (see [Core-first presence](#core-first-presence)).
- Long sessions are checked for leaks, invalid values and lost contexts (see [Long sessions](#long-sessions)).

## Core-first presence

The animated core is Kaguya's primary visual presence. The humanoid avatar is deferred, and nothing in this study is a face, figure or avatar. The core shows Kaguya's state through its breath and pulse band, ring and glyph motion, controlled brightness, orbit travel and small changes of scale and alignment. This page is still a study with sample data. The live command center draws its core with the same renderer, from the server's state.

### One state system

There is no second state system. The core shows two existing contracts:

- the **presence state** from `views.presence`: `calm`, `focused`, `review`, `alert` or `paused` (the header buttons, or `?state=`);
- the **voice state** from the voice session's presentation events (`kaguya/voice.py`): `paused`, `idle`, `listening`, `thinking`, `speaking`, `confirming` or `error`.

The rules for what the core shows are fixed (`visual()`):

1. It shows **Paused** whenever either contract says paused (Secretary Mode off).
2. Otherwise it shows the **voice state** while one is active.
3. Otherwise (voice `idle`) it shows the **presence state**.

Listening, thinking and speaking keep the accents of the answer's profile, or of the presence state beneath them. So an overdue item keeps its vermilion current while Kaguya speaks about it. Confirming and error carry only their own accent. Choosing a presence state in the header also ends any sample voice state.

### State-to-animation mapping

| State | Breath (period, depth) | What moves and changes |
| --- | --- | --- |
| Calm | 8 s, 1.0 | Slow breath, gentle ring drift, sparse low glyph emphasis, ice-blue palette, all orbits even. |
| Focused | 5 s, 0.85, tighter peak | The tilted rings align and the glyphs brighten. One orbit leads (Observatory Core, or the selected item) while the others recede. The core is slightly brighter and the camera slightly closer. |
| Review | 6.5 s, 0.75 | The seals warm toward pale gold, and the two pending glyph marks light. An angular corner marker frames the item awaiting a decision, and the rings align a little. Nothing flashes. |
| Alert | 4.4 s, 1.3 | A shorter, clearer pulse. A restrained vermilion current runs the dashed ring. The overdue item's satellite is the one focus marker, with a ring that rises and falls with the breath. No shaking, no extra bloom. |
| Paused | none | Everything stops: no breath, band, ring, glyph, spark, orbit, parallax or coast. The core stays visible: dimmer, desaturated, still readable. |
| Listening | 5.5 s, 0.7 | The band travels outward with each breath. A faint, thin receptive circle just outside the rim widens slightly with it, drawn as a line of light, never a disc. The camera draws a little closer. Nothing spins faster. |
| Thinking | 5.2 s, 0.8 | Layered pulses: on one breath the band travels outward, on the next inward, turning only between breaths, where its strength is 0. The orbits draw in by up to 6 %, the rings align halfway and the glyphs brighten: processing, nothing more. It all eases away when the state ends. |
| Speaking | 6 s, 0.6 | The voice envelope lifts the core's own light (axis, inner lattice and nucleus) by at most 30 %. The labels and orbits are left alone (see [The speaking envelope](#the-speaking-envelope)). |
| Confirming | 8 s, 0.25 | Stable and attentive: a shallow breath and a slow turn. The seals warm to pale gold, and a steady pale-gold frame of thin corner strokes surrounds the heart seal. The frame does not breathe or twinkle. The caption says "Waiting for your approval. Nothing has been done." |
| Error | 8 s, 0.2 | Muted: lower light, less saturation, and a faint steady vermilion veil at the nucleus. No alarm loop. It settles back to the presence state when the error ends (the voice session always follows an error at once with idle or paused). |

**Waiting versus done.** While confirming, the pale-gold frame is shown and the caption says nothing has been done. When the confirmation ends, the frame eases away, the core returns to its presence state, and the caption gives the outcome from the event's fixed reason: `action_done` "Approved and done.", `action_refused` "Refused. Nothing was done." or `declined` "Declined. Nothing was done.". The study itself never runs an action.

All of these ease in and out, settling within about a second (a time constant of about 0.4 s). No state breathes faster than once every 4 seconds.

### The voice-event hook

The voice session presents one event at a time:

```js
document.dispatchEvent(new CustomEvent("kaguya:voice", { detail: {
  event: "voice.speaking", state: "speaking", phase: "start", correlation: "3f9c0a1b2d4e",
  speaking: true, duration: 2.4, profile: "focused",
  timing: [{ t: 0.2, kind: "sentence" }, { t: 0.2, kind: "word" }, { t: 0.51, kind: "word" }] } }));
```

`present()` validates every event against the voice session's contract. The lists in `core.js` mirror `kaguya/voice.py` and `kaguya/voice_profile.py`, and `tests/test_core_presence.py` keeps them equal. The whole event is rejected (nothing changes, nothing is drawn, and `data-last-event` gives the reason code) if any of these hold:

- it is not a plain object;
- it has any field outside the contract's `EVENT_KEYS`;
- `state`, `phase`, `profile`, `reason`, `behavior`, `motion` or `accent` is not one of the contract's fixed words, or `event` is not `voice.<state>`;
- `correlation` is not empty or 12 hexadecimal characters;
- `speaking` or `hum` is not a boolean;
- `progress` or `intensity` is outside 0 to 1, or `duration` is outside 0 to 60 s;
- `timing` is not a list of at most 400 marks, each exactly `{t, kind}` (or `{t, kind, viseme}` with a known viseme class), in order, within 60 s.

There is nowhere for audio, a transcript, source text, a prompt, model output, evidence or a file path to go. Each field is read once, into a clean copy. A field that throws when read rejects the event. Event content is never written into the page as text: captions come from the study's own fixed tables.

What the core uses:

- a `start` enters its state;
- a speaking `progress` moves the speech clock to `progress × duration`;
- an `end` of the current state returns the core to the presence state;
- events for a state that is not current are accepted and change nothing.

The study does not enforce the voice session's transitions; the session already does.

### The speaking envelope

- **With timing from the provider** (word and sentence marks, from macOS 14 with AVSpeechSynthesizer): the core's light rises softly at each mark and decays over about 0.2 s. Sentence marks rise a little more.
- **Without timing:** a bounded, calm rhythm (one rise every 0.8 s).
- **Either way:** the envelope is followed smoothly, never jumps, and stays between 0 and 1. It is 0 past the end of the speech, after `speaking` turns false, while Paused and under reduced motion.
- **Visemes:** marks from a provider that declares them are kept and reported (`data-viseme`) for a future renderer. They are never drawn, and lip positions are never guessed.
- **Amplitude:** a future amplitude or phoneme source would plug in at `envelope()`. The contract has no amplitude field today.

### Sample events versus real events

No voice provider runs here. There is no microphone, speaker, audio or speech in this page; the real push-to-talk session runs only in the live command center ([VOICE.md](../../../docs/VOICE.md)). The developer-only panel ("Sample voice events · developer only") sends deterministic synthetic events, shaped exactly like a voice session's:

- a button per voice state;
- "Step sample sequence": one request heard, answered with a proposal, approved and done, then a request that fails;
- "Timing": whether sample speech carries timing marks;
- "Soak 60 s".

These pass through the same `present()` as hook events. Captions for them begin "Sample event.". The panel is a development aid for this study, not product UI: there is no chat box and no voice control.

### Paused and reduced motion

The render loop never runs in Paused (presence or voice), with `prefers-reduced-motion`, with the Motion button set to Still, or with `?motion=still`. In those cases:

- every state, event, hover, selection and turn is shown as one still frame;
- the band, envelope, coast and parallax are 0;
- every state still reads through colour, brightness, alignment, the halo, the frame and the caption.

A hidden page (`visibilitychange`) keeps no frame pending and draws nothing. Shown again, it continues where it was.

### Not implemented, on purpose

- **Real voice:** no microphone, speech recognition, speech synthesis, playback or wake word. All voice events here are synthetic.
- **No lip-sync, visemes drawn, face, figure or humanoid avatar.**
- **No emotional expression:** the states are presentation of Kaguya's state, not feelings.
- **No connection to Kaguya data, views, review or permissions:** the content is sample data.
- **No live session on this page.** The live command center shares the renderer, but this page never connects to it.

### How the live command center uses the core

1. The core's renderer (the scene, states, `present()`, interaction and the loop) is in `static/core/core.js`, as `KaguyaCore.create(options)`, with its WebGL2 toolkit in `static/core/gl.js`. There is one renderer; this study and the live page both load it. `create` returns `null` without WebGL2, and the page shows its own fallback.
2. The live page passes `/api/view/today`'s `presence.state` to `setPresence`, unchanged.
3. It passes up to four of the items `views.today()` placed on the Now, Soon and Later rings to `setNodes`, in the server's order, with each one's overdue tone (`alert`) and the review node (`review`).
4. The core listens on the same `kaguya:voice` hook and validates each event. The live page passes the server's real voice session events to this hook unchanged.

The options for sharing: `status` (the element that reports the `data-*` attributes below; the study passes `<body>`, the live page its figure), `labels`, `nodes`, `fit` (how much of the scene fills the canvas: 3.3 here, 2.3 on the live page), `onSelect`, `onChange` and `onFrame` (the study's soak uses it). Labels are kept inside the canvas and moved apart when they would overlap, so none is clipped at the edge of a narrow window.

## Rendering

The core's identity is deep navy space, a pale blue-white geometric core, vermilion only as a state accent, and slow, calm motion. Each technique below runs in the shared renderer (`../core/core.js`, `../core/gl.js`), the page reports it on `<body>`, and `tests/test_core_rendering.py` checks it in the code and in headless Chrome.

### What is really rendered

| Technique | How | Fallback | Reported as |
| --- | --- | --- | --- |
| Procedural layers | A registry (`LAYERS`) of every circle, orbit, lattice shell, band, ribbon, light and detail layer. Each is drawn only if shown, and can be hidden (`hide=`, `setLayer`) | none needed | `data-layers`, `data-hidden` |
| Noise displacement | Vertex stage: hashed value noise moves the lattice shells and the ribbons along their normals. Amplitude at most 0.05 view units (`DISPLACE`), set through `bounded()`, on a clock that runs forward for 30 minutes and then back | amplitude 0 | `data-disp`, `data-ntime` |
| Instancing | Runes (248) and studs (52) are instanced, built once in `createGPU()`, capped at 400 and 80 | runes drawn as plain lines if their program fails | `data-instances`, `data-glyphs` |
| PBR materials | Four checked materials (base colour, metallic, roughness, emissive, opacity): lattice, translucent ribbon, dark structure, vermilion accent. The structure is shaded with Cook–Torrance (GGX, Smith, Schlick), a key light, a fill light and the nucleus as a point light | unlit | `data-solid` |
| Normal and roughness maps | Generated in code from an engraving of the rune alphabet (512×32 RGBA8, `surfaceMaps`), applied to the band faces | flat normals (fallback tier) | `data-maps` |
| Shadow mapping | One key light with an orthographic depth map (1024 full, 512 reduced) and 3×3 PCF on the full tier. The bands cast shadows onto each other and into the light beam | no shadow (fallback tier, or no solid program) | `data-shadow` |
| Explicit shader stages | Vertex: displacement, rune shimmer, absorption, state lift. Fragment: emissive glow, translucency, PBR, state accents. Seven optional programs compile with `tryProgram`; any that fails is named and its pass is skipped | the basic line and point renderer; if a basic shader fails, the page's own fallback text | `data-shaders`, `data-shader-error` |
| Volumetric light | A ray-marched shaft of the key light around the core (28 steps full, 10 reduced, up to 32), with Henyey–Greenstein scattering and shadow-map visibility, at half or quarter resolution | an analytic chord through the shaft | `data-volume` |
| Bloom and grading | A bright pass with a brightness cut and a soft knee (each tap capped, so one spike cannot smear), blurred at half and quarter size; restrained lift, gain and saturation | one bloom level (reduced, fallback) | `data-bloom` (cut, gain, levels) |
| Ambient occlusion | Screen-space AO on the structure (12 seeded samples, half resolution, blurred) | a local AO term baked per vertex | `data-ao` |
| ACES tone mapping | ACES fit, mixed with a hue-preserving version (`TONE.keep`), so state colours keep their hue as they brighten; gamma on a clamped base | same | `data-tone` |
| Depth absorption | Beer–Lambert through a sphere of the core's size, per channel, on lines, runes, points and ribbons. Red is absorbed most, so depth reads navy; the hue shift is held to half | a linear rear dimming (fallback tier) | `data-absorb` |

Only the three structure bands and their studs are lit, cast shadows and receive shadows and AO. The lines, runes, points and ribbons are additive emissive light: they cannot receive shadows. The shadow reaches them only as gaps in the light beam behind the bands.

### Quality tiers

`full` is the default on a GPU: rich but safe. When WebGL reports a software rasterizer (SwiftShader, llvmpipe) and no tier was asked for, the core uses `fallback` and draws its scene at half the canvas size, scaled up in the composite (`SOFTWARE_SCALE`), so it stays responsive without a GPU. Labels and the canvas size are unchanged. Only that yes-or-no is used (`data-quality-default`: `full`, `software` or `chosen`); the renderer's name is not reported. `reduced` halves the shadow map, turns off PCF and SSAO, and marches 10 steps at quarter size. `fallback` turns off shadows, AO, maps, absorption, multisampling (`data-msaa` 0), the background dust and fine haze, and draws the beam analytically. Every tier draws the same layers in the same states. Choose one with `quality=` or the Quality buttons in the developer panel. An unknown name is ignored. Changing tier frees the render targets and rebuilds them once.

### Layers

Drawn in Calm (`data-layers`):
- 13 orbital layers: 10 tilted rings and 3 far traces;
- 11 magic circles stacked along the axis;
- 5 lattice shells;
- 4 structure layers: 3 bands and the studs;
- 1 accent set (3 vermilion studs on the gimbal);
- 4 ribbons;
- 1 light beam;
- 4 details: axis, arcs, sparks, stars.

12 of these layers carry runes, across 12 depth planes. The hierarchy runs from bright to faint: primary circles first, then secondary (0.42), then distant (0.2). Six distant rings and circles (rim, drift, corona, outer, ecliptic, trace) are open: only part of each turn is lit (`arc`, 40–62%). The rest fades to a faint ghost, runes included. The lit arc turns with its ring, so each one emerges from the dark and sinks back. The lattice web is fainter still, so the seal and axis lead.

### Composition

These choices keep the core large, deep and uncluttered:
- **Scale:** the camera's nearest distance on wide screens is `CAMERA_NEAR` 6.3, and the default fit is 2.9. The core's light spans about three quarters of the view's height at 1280×800 and 1440×900, and more than 60% of the width at 600 px. Labels and orbits keep their room.
- **Background:**
  - The wide ring and both far traces are not full dashed circles: each is one solid open arc (a sixth to a third of a turn) that fades out at both ends (`FAR_ARC`).
  - The far traces are small and far back.
  - The items' orbits are quiet and not dotted.
  - The space pass has a near-black navy base, a soft light behind the core, faint low-frequency dust, and darker corners.
  - Stars sit at two depths (640 in all, a third of them nearer).
  - All of it is procedural: no texture, image or URL.
- **Depth:** strong Beer–Lambert absorption (`sigma` 0.62/0.50/0.40, rear 0.24), so far layers fall into navy; thin, faint ribbons; a dim, low-contrast lattice.
- **Materials and light:**
  - The structure is dark and metallic (base 0.13–0.20).
  - The key light is strong against a weak fill (3.2 to 0.55), for clear shadow separation, and the bands have a cool rim light.
  - Vermilion is a deep red-orange (linear 0.92/0.14/0.035), reached in full by the alert path and current, with a low accent emission.
- **Bloom and grading:** brightness cut 0.72, gain 0.72, and a strong hue-preserving share in the tone curve (0.75), so rune strokes and depth edges stay readable.
- **Fallback beam:** the analytic beam fades toward its ends and absorbs itself, as the march does, so it does not show as a bright column.

### State to rendering

| State | What changes in the rendering |
| --- | --- |
| Calm | Slow drift, the breath's subtle depth pulse, lattice displacement at its resting amplitude |
| Focused | One orbital family (script, meridian, cipher) and its key runes lifted (`family` 1); beam slightly stronger |
| Review | Gold proposal circles and marks; the veil ribbon turns pale gold |
| Alert | The vermilion current ribbon brightens and the three accent studs glow, breathing with the state |
| Listening | The halo ribbon and receiving circle open around the outer edge; the rings widen and draw back; every other pulse band travels inward |
| Thinking | Rings converge inward; the lattice displacement rises from 0.014 to 0.05 and its noise clock runs 2.5 times faster (`stir` 1); bounded at 0.05 |
| Speaking | Emissive response to the speech envelope (unchanged contract: `* voiced`); pale gold runes and seals; the passing light |
| Executing | Not a voice state (`setExecuting`, the live page only): rings turn in resting steps, the passing light, blue to gold and back (`execute` 1) |
| Confirming | A steady central seal and the warm frame; ribbons quieter |
| Paused | Every accumulator and shader clock stops; one still frame |
| Error | Dim and desaturated; the accents hold a steady, faint warning |
| Reduce Motion / `motion=still` | Same geometry, passes and state; no continuous animation, shader clocks frozen |

The two large structure bands move on their own (`BAND_ROWS` in `core.js`): each leans from the axis and carries that lean round it at its own speed.

| State | The two bands |
| --- | --- |
| At rest | Slow turn at two speeds, a small slow nod, a restrained cool rim |
| Listening | Open outward and slow down; a pale cyan highlight travels along them |
| Thinking | Lean in toward the seal and turn opposite ways; violet-blue |
| Speaking | The outer one turns much faster; a lavender and pale gold highlight follows the speech envelope |
| Confirming | Settle level, aligned and almost still, in warm gold |
| Executing | Turn in resting steps, the outer leading and the inner following; blue to gold |
| Error | Dim, with one steady vermilion mark on the outer band |
| Paused, Reduce Motion | Completely still. Paused keeps the angles they had |

They are nested, so no angle makes one cut through the other. Every value is clamped to `BAND_LIMIT`.

### Performance (real GPU, headless Chrome on Metal, 1280×800, full tier)

A 60-second soak through every state ran:
- **Frame time:** p50 16.7 ms and p95 16.8 ms; the slowest 1% took 33 ms (one missed vsync), and none took longer. Without a GPU (SwiftShader), the fallback tier draws about 5–8 frames a second at 1100×800.
- **Resources:** no GPU objects or listeners left behind, no GL errors, a constant DOM, and every value finite.
- **JS heap:** grew by 2–4 MB (7.6 to 9.6 MB in the last run) without a forced collection, because small matrix temporaries are still allocated each frame. Garbage collection reclaims them; the soak did not prove the heap flat.

One animation loop drives everything. Nothing is created per frame on the GPU, and there are no timers, polling, workers, network or storage.

### Why it is not a planet or an avatar

There is no sphere, surface, terrain or atmosphere. The only solids are three open bands and their studs. The construct reads as a mechanism of circles, runes and light. A humanoid avatar is deferred and is not part of this scene.

### Voice events

On the live page the real voice session drives Listening, Thinking, Speaking and Confirming through the same validated events. Speaking's envelope reaches the emissive response.

### Deferred

- Shadows on the additive layers.
- Screen-space reflections, temporal anti-aliasing, and a per-frame-allocation-free matrix path.
- A humanoid avatar.

## How to view it

Through the Kaguya desktop server, so the page runs under the real Content Security Policy:

```
python3 -m kaguya_desktop --data-dir "$(mktemp -d)"
```

Then open `http://127.0.0.1:<port>/static/render-study/index.html`, using the port the server prints. Static files need no token, and the page calls no API, so the data directory is never used. An empty temporary one keeps it that way. An already running Kaguya server serves the same page at the same path.

The page also opens straight from disk (`file://`): it uses classic scripts, not modules, and loads nothing else.

It needs WebGL2: current Chrome, Edge, Firefox and Safari all have it. Without it, the page says so instead of drawing.

### Query parameters (for review and screenshots)

| Parameter | Effect |
| --- | --- |
| `state=calm\|focused\|review\|alert\|paused` | Initial presence state |
| `voice=listening\|thinking\|speaking\|confirming\|error\|paused` | Start with one sample voice event |
| `timing=none` | Sample speech without timing marks |
| `soak` | Start the 60-second soak (needs motion) |
| `select=observatory\|memory\|rhythm\|vault` | Open one sample item |
| `hover=<id>` | Show the hover state of one item |
| `motion=still` | Draw single still frames, as with reduced motion |
| `pointer=x,y` | Fixed parallax offset, each from -1 to 1 |
| `orient=yaw,pitch` | Start turned, in degrees (pitch is clamped to ±60°) |
| `t=<seconds>` | Start the scene at that moment |
| `quality=full\|reduced\|fallback` | Rendering tier (default `full`) |
| `hide=<layer>,<layer>` | Hide layers by id, such as `beam`, `halo` or `gimbal` (unknown ids are ignored) |
| `bloom=<gain>`, `cut=<brightness>` | Bloom strength (0–2) and where it begins (0.2–2) |

The core reports its status on the element it is given; this page gives it `<body>`:

| Attribute | Meaning |
| --- | --- |
| `data-gl` | `webgl2` or `unavailable` |
| `data-hdr` | `float` or `ldr` |
| `data-msaa` | Multisample count |
| `data-state` | The state the core shows (see [One state system](#one-state-system)) |
| `data-presence`, `data-voice` | The presence state and the voice state |
| `data-profile`, `data-speaking`, `data-correlation`, `data-marks` | From the latest accepted voice event: profile name, speaking flag, correlation id, number of timing marks |
| `data-outcome` | How the last confirmation ended (`action_done`, `action_refused`, `declined`), or empty |
| `data-accepted`, `data-rejected`, `data-last-event` | Voice events accepted and rejected, and `accepted` or the last rejection's reason code |
| `data-receive`, `data-inward`, `data-converge`, `data-speak`, `data-confirm`, `data-fault`, `data-execute` | The voice states' eased effects, 0 to 1 |
| `data-accent` | The warm, alert and mark accents of the current look; listening, thinking and speaking keep those of the profile or presence state beneath them |
| `data-envelope`, `data-clock`, `data-viseme` | The speaking envelope, the speech clock in seconds, and the current viseme class if a provider supplied visemes |
| `data-finite` | `true` if every look value was finite in the last frame |
| `data-visibility` | `visible` or `hidden` |
| `data-soak` and `data-soak-*` | `running`, `done` or `stopped`, and the soak's steps, frames, longest frame gap (ms), invalid values and states seen |
| `data-loop` | `running` or `still` |
| `data-frames` | Frames drawn so far |
| `data-time` | Scene time |
| `data-hover`, `data-selected` | The hovered and selected items |
| `data-yaw`, `data-pitch` | Your orientation in degrees; yaw is wrapped to 0–360 |
| `data-turns` | Unwrapped yaw, so full turns are visible |
| `data-spin` | The ambient turn in degrees, separate from yours |
| `data-drag` | `idle`, `dragging` or `coasting` |
| `data-breath` | The current breath, from 0 to the state's depth |
| `data-wave`, `data-radius` | The travelling band's strength (0 when nothing may move) and its radius |
| `data-align` | How far the tilted rings are drawn into line (1 in Focused) |
| `data-glyph` | Glyph emphasis |
| `data-period`, `data-depth` | The state's breath period and depth |
| `data-size` | Drawing buffer size |
| `data-builds` | How many times the render targets were built (once per size or pixel-ratio change) |
| `data-restored` | How many times a lost WebGL context was restored |
| `data-error` | Present only if a frame failed, or if WebGL2 was available but a required shader failed (`data-gl` is then `failed`) |
| `data-quality`, `data-quality-default` | Rendering tier, and why: `full` (GPU default), `software` (no GPU, so fallback) or `chosen` (asked for) |
| `data-shaders`, `data-shader-error` | `ok`, or `fallback:` and the optional programs that failed, with the first error |
| `data-shadow`, `data-ao`, `data-volume`, `data-maps`, `data-absorb`, `data-glyphs`, `data-solid`, `data-tone` | Each pass as this GPU ran it (see [What is really rendered](#what-is-really-rendered)) |
| `data-bloom` | Bloom's brightness cut, its gain in this state, and its levels |
| `data-disp`, `data-ntime`, `data-rtime`, `data-stir` | Displacement amplitude, the noise and rune clocks, Thinking's stir |
| `data-family`, `data-beam`, `data-ribbon` | The state's lifted orbital family, beam strength and ribbon strength |
| `data-gimbal`, `data-keel` | The outer and inner band: turn, lean, roll, size, the highlight's place and strength, then the rim's and the highlight's colours |
| `data-instances`, `data-layers`, `data-hidden` | Instance counts, drawn layers by kind, and hidden layer ids |

## Files

- `index.html`: markup only. No inline script or style.
- `study.css`: the interface layer (header, state control, labels, detail panel, the turn hint). System fonts only.
- `../core/gl.js`: a small WebGL2 toolkit written for this study: matrices (including the light's orthographic view and an inverse), shader programs (deleted if they fail), instanced buffers (freed when the items change), an icosphere, band, box and strip geometry, and procedural normal and roughness maps. Shared with the live page.
- `../core/core.js`: the scene, the glyph alphabet, shaders, render passes, states, breath, the voice hook and interaction. Shared with the live page.
- `study.js`: this page's host: the sample nodes, the state and sample-event controls, captions, the detail panel and the soak.

No dependencies were added. Three.js was considered and set aside, because it would have meant vendoring a large third-party file into a repository that so far has none.

## How it is drawn

### The construct

Every part is generated in `core.js` from numbers. No font, texture, image or other file is used.

1. **Glyph alphabet.** Each of 24 invented runes is a stem plus one to three angled branches, with an optional crossbar, on a 3 × 4 grid. They come from a fixed seed. They are angular, abstract marks, not letters from any script or copies of existing glyph artwork. They are laid around a ring's band, upright toward the ring's edge.
2. **Hierarchy.** Every circle and ring has a tier, which sets the brightness of its strokes and the width they are drawn at:

   | Tier | Brightness | Width | Role |
   | --- | --- | --- | --- |
   | Primary | 1.0 | 1.15 px | the brightest, clearest circles |
   | Secondary | 0.55 | 0.85 px | thinner, dimmer circles between them |
   | Distant | 0.3 | 0.7 px | quiet outer glyph rings |

   Secondary and distant glyphs respond less to glyph emphasis than primary ones. The network lattice is dimmer still, and the satellites and labels stay readable but subordinate.
3. **Seal stack: eight magic circles along the axis**, each turning about it at its own rate.

   | Seal | Tier | Height | Radius | Carries | Turn |
   | --- | --- | --- | --- | --- | --- |
   | Heart | primary | centre | 0.76 | 16 glyphs (two of them the Review marks), 72 ticks plus a nested row of 144 outside the border, a twelve-pointed star, 12 radial construction lines, two inner circles, four sparks | 1.0 |
   | Crown | primary | above | 0.42 | 12 glyphs, 36 ticks, an eight-pointed star, an inner circle, a spark | −1.6 |
   | Root | primary | below | 0.42 | 12 glyphs, 36 ticks, a hexagram, an inner circle, a spark | 2.1 |
   | Pupil | secondary | centre | 0.40 | an inner band of 10 small glyphs and a square whose edges run past its corners | −2.6 |
   | Upper | secondary | top | 0.24 | 12 ticks, a hexagram, a spark | 3.0 |
   | Lower | secondary | bottom | 0.24 | 12 ticks, a five-pointed star, a spark | −2.4 |
   | Rim | distant | centre | 1.22 | a quiet outer band of 40 glyphs and 120 ticks | 0.3 |
   | Drift | distant | slightly above | 0.90 | a dashed circle with 60 ticks | −0.55 |

4. **Tilted rings, each in its own plane, each turning about its own normal.**

   | Ring | Tier | What it carries | Turn |
   | --- | --- | --- | --- |
   | Script | primary | a band of 20 glyphs and three sparks | 0.7 |
   | Current | primary | dashed; carries the Alert path | −1.1 |
   | Measure | secondary | 48 ticks | 1.4 |
   | Meridian | secondary | nearly upright; 8 glyphs and two sparks | −0.9 |
   | Fine | secondary | a plain circle with five sparks | 1.9 |
   | Outer | distant | a band of 30 small glyphs | 0.45 |
5. **Connecting arcs.** Eighteen restrained curves join the rims of the seal stack, each in a plane through the axis: heart to crown, heart to root, crown to upper and root to lower. Rims are circles, so the arcs stay joined while the seals turn.
6. **Inner lattice.** A small icosahedral wire frame and a larger octahedral one around the nucleus, turning against each other.
7. **Energy axis.** A narrow vertical beam through the stack, brightest at the nucleus and fading toward the diamond terminals at each end. It is drawn twice: a wide, faint sheath, then the narrow beam. It follows your orientation.
8. **Nucleus.** A small, tight point of light on the axis. Its widest glow is less than the heart seal's radius, so no sphere of light forms.
9. **Sparks.** Heads with fading trails, on the seals and rings listed above. They run six times faster than their ring turns; on secondary rings they are dimmer.
10. **The pulse band.** Once per breath, a band of light leaves the nucleus and expands to radius 1.5. On its way it brightens each glyph, seal, tick, lattice edge and the axis as it passes. Its strength follows the breath, it is scaled by the state's depth, and it is 0 whenever nothing may move. It never reaches the orbits, satellites or stars.

The construct rests leaning slightly toward the viewer (`LEAN`), so its circles read as circles rather than lines. The lean sits inside the orientation, so `data-pitch` still reports only your own turn.

### Network lattice

About 180 nodes sit on a loose shell around the construct, each linked to its three nearest neighbours. Faint tethers run from a few nodes in toward the nucleus. An outer polyhedron cage has bright vertices. The lattice is dimmer than the construct, so the construct stays the focal element.

Lines and points are camera-facing quads, blended additively. Their brightness falls off with view-space depth behind the core's centre, so rear geometry reads dimmer than front geometry.

### Orbits

- One tilted ring per sample item, and a wide dashed ring.
- Each satellite is a glowing body, with a ring when it is hovered, selected or on alert.
- Orbits stay in world space while you turn the core, so the items keep their places.

### Space

There is no floor, platform, pedestal or horizon. The backdrop is a full-screen pass:
- a deep blue-black volume;
- a wide, distant light field centred on the core's screen position;
- two layers of slow fbm haze, thicker near the core;
- one colder light far off.

Everything in it is radial or noise-shaped, never a vertical gradient, so nothing reads as ground. Two short, faint open arcs sit far behind the core as far-field traces, and the depth falloff dims them further. Faint low-frequency dust and darker corners frame the core without becoming a second subject. Stars cover the full sphere, not only the sky above an implied horizon.

### Light and bloom

The scene renders into a 4× multisampled half-float buffer (8-bit if float buffers are unavailable). It then goes through:
1. a bright pass;
2. separable blurs at half and quarter resolution;
3. a composite with exposure, ACES tone mapping, saturation, vignette and dither.

Bloom is low, so the glyph strokes stay sharp. There is also a light beam pass, a soft knee and capped taps in the bright pass, a hue-preserving tone curve and restrained grading (see [Rendering](#rendering)).

### Not drawn: paper markers

Review uses no paper talismans (ofuda) or other paper slips. Abstract marks carry that role:
- two pending glyphs on the heart seal, each with a short bar under it, which warm to pale gold;
- an angular corner marker, four strokes of a square, framing the satellite of the item awaiting a decision.

### Not drawn: a planet-like orb

There is no rocky or faceted sphere, great-circle seam, ball of inner dust or large spherical halo, because these read as a planet with coastlines.

### Not drawn: a gate or floor

There is no gate, floor, reflection or horizon fog, so the core stays the only subject. The shadow map serves only the core's own structure bands and the light beam.

## Turning the core

Your orientation sits outside every layer's ambient turn. The seals, rings, sparks, inner lattice, network and cage keep their relative motion while the whole construct turns, and the axis tilts with it. Yaw turns about the construct's axis; pitch turns about the screen's horizontal axis.

- **Drag (mouse, pen or touch).**
  - Horizontal drag turns the core around its axis, with no limit, so full turns are possible.
  - Vertical drag tilts it, clamped to ±60° so it can never turn upside down.
  - The canvas takes pointer capture on press and releases it on release, cancel or loss.
  - `touch-action: none` keeps a finger drag from scrolling the page.
- **Click versus drag.**
  - Movement under 6 px is a click: hover and selection behave as before.
  - A longer movement is a drag. It clears the hover, never selects, and the click that follows its release is ignored.
- **Inertia.** A drag that is still moving when released coasts on, at most 6 rad/s, and slows exponentially to rest. It never bounces, and the pitch stops at its limit. Taking hold of the core stops the coast.
- **Ambient turn.** The ambient turn pauses while you hold the core and resumes when you let go.
- **Keyboard.** The canvas is focusable (Tab).
  - The arrow keys turn the core by 15°: left and right turn it, up and down tilt it, within the same clamp.
  - **Home** returns it to the default orientation, the short way.
  - Escape still closes the detail panel.
  - A hint under the caption says this, and the canvas describes itself with it.
- **Resizing** rebuilds the render targets only; the orientation is kept.
- **Paused and still.** Nothing turns by itself, and nothing coasts. A drag or arrow key still turns the core directly, one still frame per input.

## The breath

One breath value `b`, from 0 to 1, is a smooth raised cosine shaped by the state's `shape` (above 1 tightens the peak) and scaled by its `depth`. It drives every layer together, by a small amount each:

| Layer | Change at full breath |
| --- | --- |
| Scale | 1.8 % |
| Core light | 18 % |
| Rings | 24 % |
| Glyphs | 30 % |
| Seals | 22 % |
| Axis | 35 % |
| Network lines | 20 % |
| Nodes | 20 % |
| Nucleus radius | 12 % |
| Sparks | 30 % |
| Cage | 10 % |

The pulse band rides the same beat (see the construct above).

| State | Period | Depth | Shape | Character |
| --- | --- | --- | --- | --- |
| Calm | 8 s | 1.0 | 1.0 | slow, quiet |
| Focused | 5 s | 0.85 | 2.2 | tighter and brighter |
| Review | 6.5 s | 0.75 | 1.5 | attentive, controlled |
| Alert | 4.4 s | 1.3 | 1.2 | stronger; a vermilion veil around the nucleus and in the backdrop's core light rises and falls with the breath, never flashing |
| Paused | — | 0 | — | completely still |

No state breathes faster than once every 4 seconds. A state change eases the period, depth, shape, alignment and glyph emphasis, so nothing jumps.

## States

| State | What changes |
| --- | --- |
| Calm | Ice-blue construct, slow ring rotation, an 8 s breath and a low pulse band. All orbits are even. |
| Focused | The tilted rings are drawn toward the seal stack's plane (tighter alignment), the glyphs brighten, and the breath tightens. The primary orbit (Observatory Core, or the selected item) leads, the others recede, and the camera moves slightly closer. |
| Review | The seals (stars and inner circles) warm toward pale gold and brighten, and the rings align a little. Two pending marks on the heart seal light pale gold, one per sample proposal. An angular corner marker frames the item awaiting a decision. |
| Alert | A restrained vermilion current runs along the dashed current ring: the ring warms and three sparks with trails travel it. The overdue sample item's satellite and orbit turn vermilion, with a pulsing ring, and a faint vermilion veil breathes around the nucleus. Ice and white remain the base. |
| Paused | Dim, desaturated, lower exposure, glyphs subdued. The render loop stops completely: no ring, seal, spark, lattice, orbit, breath, band or parallax moves. A hover, selection or direct turn draws one still frame. |

Rotation, orbit travel and breath phase accumulate over time, so a state change never makes the scene jump. Leaving Paused continues from exactly where it stopped.

**Reduced motion.** The loop never runs when any of these is true:
- `prefers-reduced-motion` is set;
- the Motion button is switched to Still;
- `?motion=still` is given.

Every state, hover, selection and turn is then shown as a single still frame. Pointer parallax, inertia and the pulse band are off. The state still shows through colour, glyph emphasis, alignment and the breath's level.

## Long sessions

The page was soaked in headless Chrome on a real GPU (ANGLE on Metal), at 60 fps and for at least 60 s per case. The cases were:
- each state, and reduced motion;
- repeated flings;
- state and motion cycling;
- hover and selection cycling;
- resizes and pixel-ratio changes;
- a resize on every frame;
- a lost and restored context.

Each run recorded:
- WebGL errors, and non-finite uniforms and matrices;
- NaN and Inf in the HDR buffers;
- created and deleted GPU objects;
- listener and animation-frame counts, and DOM size;
- frame intervals and frame-to-frame change, heap size, and brightness over time.

What was found and fixed:

| Defect | Evidence | Fix |
| --- | --- | --- |
| Render targets leaked on every resize or pixel-ratio change | 354 framebuffers, 295 textures and 118 renderbuffers created in 60 s of resizing, none deleted; resizing on every frame created 1,254 framebuffers and dropped the page to about 7 fps, with frames up to 1.3 s apart | The old set is deleted before a new one is built (`freeTargets`); live objects stay constant |
| A lost WebGL context was never restored | after a simulated loss and restore the canvas stayed black, the loop kept drawing with dead resources and logged `INVALID_OPERATION` | The loop stops on loss; on restore every GPU resource is built again from the plain geometry data (`createGPU`), and the scene continues in the same state and orientation |
| Accumulators and shader clocks grew without bound | `spinAcc`, `orbitAcc` and the breath phase only ever grew, and the shaders received the raw scene time as a 32-bit float, which loses precision as it grows | Every ambient rate is a multiple of 0.05, so the ambient turn and orbit travel wrap after 20 turns with no visible jump. The breath phase wraps per breath. The twinkle clock wraps on whole periods, and the haze clock drifts back and forth over an hour |
| Two shaders took `pow()` of a negative base, which GLSL ES leaves undefined | no NaN was seen on the development GPU or in SwiftShader, but some GPUs return NaN, which bloom would spread into blocks | Both are squared directly; the remaining gamma `pow` has a clamped base |
| Per-frame palette arrays | the JS heap rose about 0.33 MB/s until collected; no visible hitch on the development machine | The palette reuses two typed arrays |

No NaN, Inf, WebGL error, non-finite transform, listener growth, duplicate loop, DOM growth or brightness drift was found in any other case. Brightness rises and falls only with the breath.

**Soak mode.** The soak mode steps through every moving state for 60 seconds of wall-clock time, 2.5 s per step:
- calm, focused, review and alert;
- listening, thinking, confirming and error;
- speaking, both with and without timing.

It runs on the animation frames' own clock (no timer) and stops if motion stops. Paused is not part of it, because Paused stops the loop; that is tested on its own.

`tests/test_core_presence.py` runs it in headless Chrome (software WebGL), counting:
- GPU objects, listeners, pending animation frames and DOM elements;
- WebGL errors and non-finite look values;
- the core's brightness every second.

The first run found one defect:

| Defect | Evidence | Fix |
| --- | --- | --- |
| A state change made during a frame (by the soak, or by an event handled inside a frame) asked for a new frame, and the end of the frame asked again, so a second loop started | up to 24 animation frames pending at once after 24 soak steps | The end of a frame asks for the next only if none is pending; the soak then kept exactly one |

After the fix, the soak runs all 9 moving states with:
- no WebGL error, invalid value, added GPU object, listener or DOM element;
- never more than one pending frame;
- brightness steady within the breath's range, ending in Calm.

It was also run once on the real GPU (headless Chrome, ANGLE on Metal), with the same checks:

| Measure | Result |
| --- | --- |
| Duration | 60.2 s |
| Steps | 24 |
| Frames | 3,598 (about 60 fps) |
| Longest frame gap | 83 ms, 0.1 s in, while the shaders warmed up; a first run had 183 ms |
| Heap growth | 2.4 MB |
| Centre brightness | between 154 and 230 of 255, following the states |
| `data-soak-gap-at` | where the longest gap happened |

## Other interaction

- **Pointer parallax:** the camera turns slightly toward the pointer, smoothed; not while dragging.
- **Hover:** labels and satellites respond to hover. Satellites are picked on the canvas within 30 px of their projected position.
- **Selection:**
  - Clicking a label or a satellite opens the detail panel.
  - Clicking it again, clicking the core or empty space, the × button, or Escape closes it, and focus returns to the label.
- Labels follow their satellites every frame, and dim when the satellite is behind the core.
- All text is set with `textContent`.

## Limits

- This is a rendering study, not the interface. Its content is fixed sample data, and nothing in it is connected to `kaguya/views.py`, review or permissions. Its voice events are synthetic: no microphone, speaker, speech recognition, speech synthesis or voice provider is used.
- The listening halo and the confirming frame are camera-facing, so they stay round and square however the core is turned.
- Software WebGL draws slowly, so the browser tests check motion against the scene's own clock. The real-GPU run above measured frame timing and stability, not how the motion looks; the new states' look was judged from still frames.
- Every line, rune, point and ribbon is additive light. Only the three structure bands write depth, so the light behind them is hidden there. Elsewhere, orbits behind the construct show through it, dimmed by depth absorption. The additive layers receive no shadows.
- The construct is dense near the nucleus. At some angles the inner seals, the pupil and the lattice overlap into a bright knot. With 10 rings and 11 circles it is busy there; the open distant rings and the fainter lattice reduce, but do not remove, the knot.
- The light beam is deliberately faint. Against the lines it reads as a soft vertical haze, and its shadow gaps show only where the bands cross it.
- Where the current crosses the pale lines, the additive blend lifts vermilion toward salmon.
- The fallback tier has no absorption, so it looks flatter and brighter than the full tier.
- Glyph strokes are screen-space lines of fixed pixel width. On very small windows the glyphs blur together, and seen edge-on a seal reduces to a bright line.
- There is no figure or avatar in this scene.
- In headless Chrome with software rendering (SwiftShader), the page draws at a few frames per second, and animation frames are not delivered under virtual time. A real GPU is needed to judge the motion.
