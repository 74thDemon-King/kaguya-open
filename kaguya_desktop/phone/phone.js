/* The phone view. It asks the Mac for one word, the core's state, and gives it to the same
 * renderer the desktop uses. It sends nothing, stores nothing and has no control. When the Mac
 * can't be reached it says so and the core rests: it never guesses what Kaguya is doing. */
"use strict";

(function () {
  const EVERY = 1000;              // ms between an answer and the next question, while visible
  const SLOWEST = 5000;            // ...and at most, while the Mac can't be reached
  const PATIENCE = 4000;           // ms before a question counts as unanswered
  const WORDS = { idle: "Idle", listening: "Listening", thinking: "Thinking", speaking: "Speaking",
    confirming: "Waiting for approval", paused: "Paused", error: "Something went wrong" };
  const ACTIVE = ["listening", "thinking", "speaking", "confirming", "error"];

  const canvas = document.getElementById("core");
  const word = document.getElementById("state"), link = document.getElementById("link");
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const core = window.KaguyaCore ? window.KaguyaCore.create({
    canvas, nodes: [], state: "calm", still: true, fit: 2.1, hook: false }) : null;
  if (!core) {
    canvas.hidden = true;
    document.getElementById("plain").hidden = false;
  } else if (core.info().quality === "full") core.setQuality("reduced"); // a phone's heat and battery

  let connection = "connecting", shown = null, sequence = 0;
  let timer = 0, asking = null, wait = EVERY, over = false;

  const say = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const settle = () => { if (core) core.setStill(connection !== "live" || reduced.matches); };

  function show(state) {
    if (core && state !== shown) {
      core.setPresence(state === "paused" ? "paused" : "calm", true);
      if (ACTIVE.includes(state)) {
        core.present({ event: `voice.${state}`, state, phase: "start", correlation: "",
          speaking: state === "speaking" });
      }
    }
    shown = state;
    say(word, WORDS[state]);
  }

  function connected(answer) {
    if (connection !== "live") {
      connection = document.body.dataset.connection = "live";
      say(link, "Connected to your Mac");
      settle();
    }
    if (shown === null || answer.sequence !== sequence) show(answer.state);
    sequence = answer.sequence;
  }

  function lost(why) {
    connection = document.body.dataset.connection = "lost";
    if (core) core.setPresence("calm", true);
    settle();
    shown = null;
    say(word, "Disconnected from Kaguya");
    say(link, why);
  }

  const valid = (a) => !!a && Object.prototype.hasOwnProperty.call(WORDS, a.state)
    && Number.isSafeInteger(a.sequence) && a.sequence > 0;

  // One question at a time: the next is set only once this one has ended, and none while hidden.
  async function ask() {
    timer = 0;
    if (asking || over || document.hidden) return;
    const mine = asking = new AbortController();
    const limit = setTimeout(() => mine.abort(), PATIENCE);
    try {
      const reply = await fetch("state", { cache: "no-store", credentials: "omit", redirect: "error", signal: mine.signal });
      if (asking !== mine) return;
      if (reply.status === 403) {
        over = true;
        lost("This link has ended. Start the phone view again on your Mac.");
        return;
      }
      const answer = reply.ok ? await reply.json() : null;
      if (asking !== mine) return;
      if (!valid(answer)) throw new Error("not a state");
      wait = EVERY;
      connected(answer);
    } catch (_) {
      if (asking !== mine) return;
      wait = Math.min(SLOWEST, wait * 2);
      lost("Trying again. Check that your Mac is awake and on this Wi-Fi.");
    } finally {
      clearTimeout(limit);
      if (asking === mine) {
        asking = null;
        if (!over) timer = setTimeout(ask, wait);
      }
    }
  }

  function rest() {                // hidden or closed: nothing is asked and nothing is pending
    clearTimeout(timer); timer = 0;
    const mine = asking;
    asking = null;
    if (mine) mine.abort();
    if (over) return;
    connection = document.body.dataset.connection = "connecting"; // the last word may be old by then
    if (core) core.setPresence("calm", true);
    settle();
    shown = null;
    say(word, "Connecting");
    say(link, "Connecting to your Mac");
  }
  function wake() {
    if (document.hidden || over || asking) return;
    clearTimeout(timer);
    wait = EVERY;
    ask();
  }

  document.addEventListener("visibilitychange", () => (document.hidden ? rest() : wake()));
  window.addEventListener("pagehide", rest);
  window.addEventListener("pageshow", (e) => { if (e.persisted) wake(); });
  reduced.addEventListener("change", settle);
  ask();
})();
