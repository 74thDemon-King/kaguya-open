/* Kaguya render study: the core, Kaguya's primary visual presence, alone in deep space with
 * sample content. The renderer is the live command center's own (../core/core.js); this page
 * gives it sample items, its own captions and developer controls. Nothing is fetched or read.
 * Study 06: the core shows the presence states and the voice session's states, from
 * validated presentation events only (see present() in core.js). */
"use strict";

(function () {
  const { VOICE_LOOKS, VOICE_STATES, VOICE_BEHAVIORS, PRESENCE_STATES } = window.KaguyaCore;

  /* --- sample content ------------------------------------------------------------------- */
  const NODES = [
    { id: "observatory", label: "Observatory Core", kind: "Project",
      line: "Interface architecture and state transitions.",
      rows: [["Open commitments", "3"], ["Source", "Local Vault"]] },
    { id: "memory", label: "Local Memory Graph", kind: "Project", alert: true, review: true,
      line: "On-device entity linking and recall boundaries.",
      rows: [["Pending reviews", "2"], ["Overdue", "1"]] },
    { id: "rhythm", label: "Daily Rhythm", kind: "Routine",
      line: "Morning briefing cadence and quiet hours.",
      rows: [["Next", "Morning briefing"], ["Source", "Calendar Index (manual)"]] },
    { id: "vault", label: "Local Vault", kind: "Source",
      line: "An approved folder. Read only when you ask.",
      rows: [["Access", "Read-only"], ["Last indexed", "14 min ago"]] },
  ];
  for (const n of NODES) n.aria = `${n.label}, ${n.kind.toLowerCase()} (sample)`;
  const DEFAULT_FOCUS = "observatory";

  const LINES = {
    calm: "Nothing needs you. The rings turn slowly.",
    focused: "The rings align. One orbit leads.",
    review: "Two sample proposals wait for your decision. Their marks warm on the rings.",
    alert: "One sample commitment is overdue. A vermilion current runs its ring.",
    paused: "Everything is still. No source is read.",
    listening: "Listening to one request you started. The core turns its attention to you.",
    thinking: "Preparing an answer. The rings draw in and the pulse travels in and out.",
    speaking: "Speaking the answer. The core's light follows the speech.",
    confirming: "Waiting for your approval. Nothing has been done.",
    error: "Something failed. The core settles back.",
  };
  // After a confirmation ends, the caption says how it ended: approved and done is never
  // shown the same way as waiting for approval.
  const OUTCOMES = {
    action_done: "Approved and done.",
    action_refused: "Refused. Nothing was done.",
    declined: "Declined. Nothing was done.",
  };

  /* --- page state -------------------------------------------------------------------------------- */
  const params = new URLSearchParams(location.search);
  const body = document.body;
  const canvas = document.getElementById("scene");
  const reduceQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
  const stateButtons = Array.from(document.querySelectorAll("[data-set-state]"));
  const voiceButtons = Array.from(document.querySelectorAll("[data-voice-state]"));
  const motionButton = document.getElementById("motion");
  const timingButton = document.getElementById("sample-timing");
  const soakButton = document.getElementById("soak"), devStatus = document.getElementById("dev-status");
  const panel = document.getElementById("panel");

  // The soak and the sample timing are this page's; the core only reports to it.
  const SOAK_SECONDS = 60, SOAK_STEP = 2.5;
  const SOAK_PLAN = ["calm", "listening", "thinking", "speaking", "confirming", "focused", "review", "alert",
    "listening", "error", "thinking", "speaking-untimed"];
  const soak = { on: false, start: 0, index: -1, steps: 0, frames: 0, gap: 0, gapAt: 0, nonFinite: 0, seen: {} };
  let sampleId = 0, sampleStep = 0, sampleTiming = params.get("timing") !== "none";

  const core = window.KaguyaCore.create({
    canvas, status: body, labels: document.getElementById("labels"), nodes: NODES, focus: DEFAULT_FOCUS,
    state: params.get("state"), still: params.get("motion") === "still" || reduceQuery.matches,
    time: Number(params.get("t")) || 0,
    orient: params.get("orient") ? params.get("orient").split(",") : null, // degrees
    pointer: params.get("pointer") ? params.get("pointer").split(",") : null,
    // rendering review: quality=full|reduced|fallback, hide=layer,layer, bloom=gain, cut=brightness
    quality: params.get("quality"), hide: params.get("hide") ? params.get("hide").split(",") : [],
    bloom: { gain: params.has("bloom") ? Number(params.get("bloom")) : undefined,
      cut: params.has("cut") ? Number(params.get("cut")) : undefined },
    onSelect: showPanel, onChange: caption, onFrame: soakStep,
  });
  if (!core) {
    document.getElementById("fallback").hidden = false;
    return;
  }

  // The caption follows the state the core shows.
  function caption(i) {
    const v = i.visual;
    const sample = i.sample && (VOICE_LOOKS.includes(i.voice) || i.voice === "paused" || i.outcome);
    let line = LINES[v];
    if (v === i.presence && i.outcome) line = OUTCOMES[i.outcome];
    document.getElementById("state-word").textContent = v[0].toUpperCase() + v.slice(1);
    document.getElementById("state-line").textContent = (sample ? "Sample event. " : "") + line;
    voiceButtons.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.voiceState === i.voice)));
    if (soak.on && !i.moving) stopSoak("stopped"); // Paused or still: the soak cannot go on
  }

  function showPanel(id) {
    const n = NODES.find((x) => x.id === id);
    panel.hidden = !n;
    if (!n) return;
    document.getElementById("panel-kind").textContent = n.kind;
    document.getElementById("panel-title").textContent = n.label;
    document.getElementById("panel-line").textContent = n.line;
    const rows = document.getElementById("panel-rows");
    rows.replaceChildren(...n.rows.flatMap(([k, v]) => {
      const dt = document.createElement("dt"); dt.textContent = k;
      const dd = document.createElement("dd"); dd.textContent = v;
      return [dt, dd];
    }));
  }
  function closePanel() {
    const was = core.info().selected;
    core.select(null);
    if (was && core.label(was)) core.label(was).focus();
  }
  document.getElementById("panel-close").addEventListener("click", closePanel);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && core.info().selected) closePanel();
  });

  // Choosing a presence state here also ends any voice state, as if the session were idle.
  function setState(name) {
    core.setPresence(name, true);
    stateButtons.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.setState === name)));
  }
  stateButtons.forEach((b) => b.addEventListener("click", () => setState(b.dataset.setState)));

  /* --- sample voice events: developer controls, no microphone or voice provider ----------------- */
  // Deterministic synthetic events, shaped exactly like a voice session's: the same fields,
  // fixed reasons, sample timing marks and a counter for the correlation id.
  const SAMPLE_REASON = { idle: "finished", listening: "started", thinking: "transcribed", speaking: "answered",
    confirming: "proposal", error: "speech_failed", paused: "secretary_mode_off" };
  const SAMPLE_DURATION = 3.6;
  const SAMPLE_MARKS = [[0.30, "sentence"], [0.30, "word"], [0.62, "word"], [0.95, "word"], [1.30, "word"],
    [1.58, "word"], [2.02, "sentence"], [2.02, "word"], [2.40, "word"], [2.71, "word"], [3.10, "word"]];
  // One sample request: heard, answered with a proposal, approved, then a failed second one.
  const SAMPLE_STEPS = [["listening", "started"], ["thinking", "transcribed"], ["speaking", "proposal"],
    ["confirming", "proposal"], ["idle", "action_done"], ["listening", "started"],
    ["error", "transcription_failed"], ["idle", "transcription_failed"]];
  const hex12 = (n) => ("00000000000" + n.toString(16)).slice(-12);
  function sampleProfile(state) {
    const presence = core.info().presence;
    if (presence === "paused" || state === "paused") return "paused";
    return state === "confirming" || state === "error" ? state : presence;
  }
  function sampleEvent(state, phase, reason, extra, correlation) {
    const [behavior, motion] = VOICE_BEHAVIORS[state];
    return Object.assign({ event: `voice.${state}`, state, phase,
      correlation: correlation === undefined ? core.info().correlation : correlation,
      speaking: false, reason, profile: sampleProfile(state), behavior, motion }, extra || {});
  }
  // Leave the current state and enter the next, as the voice session's transitions do.
  function sendSample(state, reason) {
    const why = reason || SAMPLE_REASON[state];
    const now = core.info().voice;
    if (now !== state) core.present(sampleEvent(now, "end", why), true);
    const correlation = state === "listening" ? hex12((sampleId += 1)) : core.info().correlation;
    const extra = state !== "speaking" ? null : Object.assign({ speaking: true, duration: SAMPLE_DURATION },
      sampleTiming ? { timing: SAMPLE_MARKS.map(([t, kind]) => ({ t, kind })) } : null);
    core.present(sampleEvent(state, "start", why, extra, correlation), true);
  }
  voiceButtons.forEach((b) => b.addEventListener("click", () => sendSample(b.dataset.voiceState)));
  document.getElementById("sample-step").addEventListener("click", () => {
    const [state, reason] = SAMPLE_STEPS[sampleStep];
    sampleStep = (sampleStep + 1) % SAMPLE_STEPS.length;
    sendSample(state, reason);
  });
  function setTiming(on) {
    sampleTiming = on;
    timingButton.textContent = on ? "Timing: marks" : "Timing: none";
    timingButton.setAttribute("aria-pressed", String(on));
  }
  timingButton.addEventListener("click", () => setTiming(!sampleTiming));

  /* --- soak: 60 s of every moving state, for long-session stability ------------------------------ */
  // It runs on the animation frames' own clock (the core's onFrame), so it adds no timer, and
  // stops if motion stops. Paused is not part of it: Paused stops the loop, which is checked
  // on its own.
  function startSoak() {
    if (!core.info().moving) { devStatus.textContent = "The soak needs motion: turn Motion on and leave Paused."; return; }
    Object.assign(soak, { on: true, start: 0, index: -1, steps: 0, frames: 0, gap: 0, gapAt: 0,
      nonFinite: core.info().nonFinite, seen: {} });
    body.dataset.soak = "running";
    soakButton.setAttribute("aria-pressed", "true");
    devStatus.textContent = "Soak running: 60 s of sample states.";
    core.requestRender();
  }
  function stopSoak(how) {
    soak.on = false;
    const invalid = core.info().nonFinite - soak.nonFinite;
    body.dataset.soak = how;
    soakButton.setAttribute("aria-pressed", "false");
    body.dataset.soakSteps = String(soak.steps);
    body.dataset.soakFrames = String(soak.frames);
    body.dataset.soakGap = String(Math.round(soak.gap));
    body.dataset.soakGapAt = soak.gapAt.toFixed(1); // seconds into the soak
    body.dataset.soakNonfinite = String(invalid);
    body.dataset.soakSeen = Object.keys(soak.seen).sort().join(" ");
    devStatus.textContent = how === "done"
      ? `Soak done: ${soak.steps} steps, ${soak.frames} frames, longest gap ${Math.round(soak.gap)} ms, `
        + `${invalid ? invalid + " invalid values" : "no invalid values"}.`
      : "Soak stopped.";
  }
  function soakStep(now, prev) {
    if (!soak.on) return;
    const i = core.info();
    if (!i.moving) return stopSoak("stopped");
    if (!soak.start) soak.start = now;
    if (prev && now - prev > soak.gap) { soak.gap = now - prev; soak.gapAt = (now - soak.start) / 1000; }
    soak.frames += 1;
    const elapsed = (now - soak.start) / 1000;
    if (elapsed >= SOAK_SECONDS) {
      stopSoak("done");
      setTiming(true);
      setState("calm");
      return;
    }
    const index = Math.floor(elapsed / SOAK_STEP);
    if (index !== soak.index) {
      soak.index = index; soak.steps += 1;
      const name = SOAK_PLAN[index % SOAK_PLAN.length];
      if (PRESENCE_STATES.includes(name)) setState(name);
      else {
        setTiming(name !== "speaking-untimed");
        sendSample(name === "speaking-untimed" ? "speaking" : name);
      }
      soak.seen[core.info().visual] = true;
    } else if (i.speaking && elapsed - index * SOAK_STEP > 1.2 && i.clock < 1.0) {
      core.present(sampleEvent("speaking", "progress", "progress", { speaking: true, progress: 0.4 }), true);
    }
  }
  soakButton.addEventListener("click", () => (soak.on ? stopSoak("stopped") : startSoak()));

  function setStill(still) {
    if (still && soak.on) stopSoak("stopped");
    core.setStill(still);
    motionButton.textContent = still ? "Motion: Still" : "Motion: On";
    motionButton.setAttribute("aria-pressed", String(!still));
  }
  motionButton.addEventListener("click", () => setStill(!core.info().still));

  // The rendering tier, for review: the same scene with fewer passes (see core.js QUALITY).
  const qualityButtons = Array.from(document.querySelectorAll("[data-quality]"));
  function showQuality() {
    const q = core.info().quality;
    qualityButtons.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.quality === q)));
  }
  qualityButtons.forEach((b) => b.addEventListener("click", () => { core.setQuality(b.dataset.quality); showQuality(); }));
  reduceQuery.addEventListener("change", (e) => setStill(e.matches || params.get("motion") === "still"));

  // Start.
  setStill(core.info().still);
  setTiming(sampleTiming);
  showQuality();
  setState(PRESENCE_STATES.includes(params.get("state")) ? params.get("state") : "calm");
  if (VOICE_STATES.includes(params.get("voice")) && params.get("voice") !== "idle") sendSample(params.get("voice"));
  if (NODES.some((n) => n.id === params.get("select"))) core.select(params.get("select"));
  if (NODES.some((n) => n.id === params.get("hover"))) core.hover(params.get("hover"));
  if (params.has("soak")) startSoak();
})();
