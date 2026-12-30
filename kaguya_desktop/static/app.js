/* Kaguya command center. Plain JavaScript, no dependencies, no external requests.
 *
 * Layout (Milestone 20): Kaguya's animated core fills the window and is the first screen.
 * Everything else is an overlay above it, opened on purpose and closed with Escape: the
 * views (navigation), the chosen view, the item selected on the core, privacy and
 * Secretary Mode, and Ask (typing). Push to talk is on the main screen itself, lower right,
 * and every answer, typed or spoken, opens in one card over the core.
 * All text from stored data is inserted with textContent, never as HTML.
 * The browser decides nothing about the work itself: what is urgent, which ring an item
 * sits on, which items belong together (group), Kaguya's state, empty-state guidance and
 * allowed actions all come from the server (kaguya/views.py, kaguya/actions.py). This
 * file lays them out and animates them. Each visual state below is a look for a state
 * the server named; none is inferred here.
 * Level 1 and 2 come with each view; level 3 (details) is fetched only on request.
 * Every action goes through POST /api/action twice: once to get the confirmation
 * prompt and the prepared action id of what was shown (bound to the item's version and
 * to the inputs), once with the owner's confirmation and that id. The server hands both
 * to the core's single action dispatcher, which re-checks permissions and refuses the
 * action if the item or the inputs changed in between. A refresh is the same, one stage
 * at a time: POST /api/refresh returns the core's own dry run for that stage and its
 * prepared confirmation; nothing is saved until the owner confirms that stage.
 * This page never reads a file: a folder to approve is sent as text, and approving
 * reads nothing in it. */
"use strict";

const LIMIT = 5;
const params = new URLSearchParams(location.search);
const TOKEN = params.get("t") || sessionStorage.getItem("kaguya-token") || "";
sessionStorage.setItem("kaguya-token", TOKEN);
if (params.get("t")) history.replaceState({}, "", "/" + location.hash);  // token out of the address bar

let current = "today";
// This page's own random id: lets the server understand an immediate follow-up ("which ones?").
// It is made anew on every load, kept nowhere, and dropped by the server when the page closes.
const PAGE_SESSION = Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, "0")).join("");
let pageAsked = false;    // whether there is anything for the server to drop
let contextId = null;     // the commitment the owner last opened, for "explain this"
let shownMode = null;     // Secretary Mode the mode control was last drawn for

/* --- helpers ------------------------------------------------------------------ */

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

async function api(path, body, signal, keepalive) {
  const options = { headers: { "X-Kaguya-Token": TOKEN } };
  if (keepalive) options.keepalive = true;      // sent even as the page closes
  if (signal) options.signal = signal;
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok && data.error) throw new Error(data.error);
  return data;
}

function emptyLine(text) { return el("p", { class: "empty", text }); }

function heading(label, count, tag = "h3") {
  return el(tag, { class: tag === "h2" ? "section" : null }, label,
    count ? el("span", { class: "n", text: String(count) }) : null);
}

function target(spec) {           // "view:review" -> navigate
  const [kind, ref] = spec.split(":");
  if (kind === "view") return () => show(ref, { focus: true });
  if (kind === "project") return () => show("projects", { focus: true });
  if (kind === "commitment") return () => show("commitments", { focus: true });
  return null;
}

/* A list that shows at most LIMIT items until the owner asks for more. */
function limited(items, render, empty, cls) {
  const box = el("div", {});
  if (!items.length) { box.append(el("div", { class: "empty-card" }, el("p", { class: "lead", text: empty }))); return box; }
  const list = el("div", { class: cls || "" });
  items.forEach((item, i) => {
    const node = render(item);
    if (i >= LIMIT) node.classList.add("hidden");
    list.append(node);
  });
  box.append(list);
  if (items.length > LIMIT) {
    const button = el("button", { class: "ghost more", type: "button", text: `Show ${items.length - LIMIT} more` });
    button.addEventListener("click", () => {
      list.querySelectorAll(".hidden").forEach((n) => n.classList.remove("hidden"));
      button.remove();
    });
    box.append(button);
  }
  return box;
}

/* --- presence panel and navigation counts ------------------------------------------ */

function renderStatus(status) {
  const p = status.presence;
  const mode = status.secretary_mode;
  const presence = document.getElementById("presence");
  presence.dataset.state = p.state;
  document.body.dataset.state = p.state;   // lets CSS hold the whole page still when Paused
  presence.classList.toggle("paused", !mode.on);
  document.getElementById("rail").dataset.state = p.state;
  corePresence(p);
  document.getElementById("presence-state").textContent = p.label;
  document.getElementById("presence-sentence").textContent = p.sentence;

  const modeNode = document.getElementById("st-mode");
  modeNode.textContent = mode.label;
  modeNode.className = "mode" + (mode.on ? "" : " paused");
  modeNode.title = mode.sentence;
  for (const [id, key] of [["st-mic", "microphone"], ["st-screen", "screen"], ["st-cloud", "cloud"]]) {
    const node = document.getElementById(id);
    node.textContent = status[key].label;
    node.title = status[key].sentence;
  }
  const s = status.sources;
  document.getElementById("st-sources").textContent =
    s.enabled === s.approved ? String(s.approved) : `${s.approved} (${s.enabled} enabled)`;
  document.getElementById("st-privacy").textContent = status.privacy;
  document.getElementById("st-activity").textContent = s.activity;
  renderVoice(status.voice);
  document.getElementById("paused-chip").classList.toggle("hidden", mode.on);

  document.getElementById("count-review").textContent = p.counts.review ? String(p.counts.review) : "";
  document.getElementById("count-commitments").textContent =
    p.counts.commitments ? String(p.counts.commitments) : "";

  renderModeControl(mode);
  if (shownMode !== mode.on) {      // redraw the control only when the mode changes
    shownMode = mode.on;
    document.getElementById("mode-actions").replaceChildren(modePanelButton(mode));
  }
}

/* --- cards and disclosure ------------------------------------------------------- */

function tags(item) {
  const out = [];
  if (item.overdue) out.push(el("span", { class: "tag urgent", text: "overdue" }));
  else if (item.band === "critical") out.push(el("span", { class: "tag urgent", text: "urgent" }));
  else if (item.band) out.push(el("span", { class: "tag", text: item.band }));
  if (item.stage) out.push(el("span", { class: "tag", text: item.stage }));
  return out;
}

function card(item, opts = {}) {
  const node = el("article", { class: opts.tile ? "tile" : "card",
    "data-node": item.kind === "commitment" ? item.id : null });
  node.append(el("div", { class: "row" },
    el("div", { class: "title" }, opts.dot ? el("span", { class: "dot" + (item.overdue ? " urgent" : ""),
      "aria-hidden": "true" }) : null, item.title),
    el("div", { class: "meta" }, tags(item))));
  if (item.line) node.append(el("div", { class: "line", text: item.line }));
  if (item.next_action && opts.showNext) {
    node.append(el("div", { class: "line", text: `Next: ${item.next_action}` }));
  }
  if (opts.extra) node.append(opts.extra);
  node.append(disclosure(item, opts, node));
  return node;
}

function disclosure(item, opts = {}, host = null) {
  const box = el("div", {});
  const controls = el("div", { class: "controls" });
  const whyBox = el("ul", { class: "why hidden" }, (item.why || []).map((w) => el("li", { text: w })));
  const detailBox = el("div", { class: "details hidden" });
  if (item.why && item.why.length) {
    const whyButton = el("button", { class: "ghost", type: "button", "aria-expanded": "false", text: "Why" });
    whyButton.addEventListener("click", () => {
      const open = whyBox.classList.toggle("hidden") === false;
      whyButton.setAttribute("aria-expanded", String(open));
    });
    controls.append(whyButton);
  }
  const kind = item.kind;
  if (opts.local) {                 // details already sent with the view: shown, not fetched
    const detailButton = el("button", { class: "ghost", type: "button", "aria-expanded": "false", text: opts.localLabel || "Details" });
    detailButton.addEventListener("click", () => {
      const opening = detailBox.classList.contains("hidden");
      if (opening) detailBox.replaceChildren(opts.local(item));
      detailBox.classList.toggle("hidden", !opening);
      detailButton.setAttribute("aria-expanded", String(opening));
    });
    controls.append(detailButton);
  } else if (["commitment", "queue", "project", "source"].includes(kind) || opts.eventId) {
    const detailButton = el("button", { class: "ghost", type: "button", "aria-expanded": "false", text: "Details" });
    detailButton.addEventListener("click", async () => {
      const opening = detailBox.classList.contains("hidden");
      if (host) host.classList.toggle("open", opening);
      if (!opening) {
        detailBox.classList.add("hidden");
        detailButton.setAttribute("aria-expanded", "false");
        return;
      }
      detailBox.replaceChildren(el("p", { class: "empty", text: "Loading…" }));
      detailBox.classList.remove("hidden");
      detailButton.setAttribute("aria-expanded", "true");
      try {
        const id = opts.eventId || item.id;
        const data = await api(`/api/detail/${opts.eventId ? "event" : kind}/${encodeURIComponent(id)}`);
        if (kind === "commitment") contextId = item.id;
        detailBox.replaceChildren(renderDetail(data));
      } catch (error) {
        detailBox.replaceChildren(el("p", { class: "message error", text: error.message }));
      }
    });
    controls.append(detailButton);
  }
  if (item.target) {
    controls.append(el("button", { class: "ghost", type: "button", text: "Open", onclick: target(item.target) }));
  }
  box.append(controls, whyBox, detailBox);
  return box;
}

function pairs(object) {
  const dl = el("dl", {});
  for (const [key, value] of Object.entries(object || {})) {
    if (value === null || value === undefined || value === "" ||
        (Array.isArray(value) && !value.length)) continue;
    dl.append(el("dt", { text: key.replaceAll("_", " ") }),
      el("dd", { text: Array.isArray(value) ? value.join(", ") :
        (typeof value === "object" ? JSON.stringify(value) : String(value)) }));
  }
  return dl;
}

/* Source Details: what the source is and gives first, in words and counts; what it holds, each
   with its evidence reference; then its history and actions; stored file names last, closed. */
function sourceSummary(d) {
  const day = (t) => String(t).slice(0, 16).replace("T", " ");
  const box = el("div", { class: "source-summary", "data-state": d.state });
  box.append(el("h4", { text: "Summary" }), el("p", { class: "lead", text: d.summary }));
  box.append(el("dl", { class: "counts" }, d.counts.map((c) => el("div", {},
    el("dt", { text: c.label }), el("dd", { text: c.value === null ? "None stored" : String(c.value) })))));
  if (d.notices.length) box.append(el("ul", { class: "notices" }, d.notices.map((n) => el("li", { text: n }))));
  const facts = el("dl", {});
  for (const r of d.status) {
    if (!r.value && !r.empty) continue;
    facts.append(el("dt", { text: r.label }),
      el("dd", { text: !r.value ? r.empty : r.label === "Last indexed" ? `${day(r.value)} UTC` : r.value }));
  }
  box.append(facts, el("h4", { text: "What Kaguya may do with it" }), el("p", { class: "note", text: d.may }),
    el("p", { class: "note", text: d.not_checked }));
  for (const s of d.sections.filter((x) => x.total)) {
    box.append(el("h4", { text: `${s.label} (${s.total})` }), el("ul", { class: "records" }, s.items.map((x) =>
      el("li", {}, el("span", { class: "record-text", text: x.text }),
        x.line ? el("span", { class: "record-line", text: x.line }) : null,
        el("span", { class: "record-ref", text: x.evidence })))));
    if (s.more) box.append(el("p", { class: "note", text: `${s.more} more, not shown here.` }));
  }
  if (d.deferred) box.append(el("p", { class: "note", text: `${d.deferred} deferred, not counted as open.` }));
  const none = d.sections.filter((x) => !x.total);
  if (none.length) box.append(el("h4", { text: "Nothing stored for" }),
    el("ul", { class: "why" }, none.map((x) => el("li", { text: x.empty }))));
  box.append(el("h4", { text: "History" }), d.history.length ? el("ol", {}, d.history.map((h) =>
    el("li", { text: `${day(h.time).slice(0, 10)} · ${h.label}` }))) : emptyLine("No history is stored."));
  if (d.state !== "revoked") box.append(actionsBlock("source", d.id, d.actions));
  const f = d.files;
  const files = el("details", { class: "indexed" }, el("summary", { text: "Indexed files" }),
    el("p", { class: "note", text: f.note }));
  if (f.empty) files.append(emptyLine(f.empty));
  else files.append(el("ul", { class: "files" }, f.items.map((name) => el("li", { text: name }))));
  if (f.more) files.append(el("p", { class: "note", text: `${f.more} more names are stored.` }));
  if (f.hidden) files.append(el("p", { class: "note", text: `${f.hidden} not named here, because of your exclusions or a safety rule.` }));
  if (f.withheld) files.append(el("p", { class: "note", text: `${f.withheld} withheld, not named: `
    + f.withheld_reasons.map((r) => `${r.count} ${r.reason}`).join(", ") + "." }));
  box.append(files);
  return box;
}

function renderDetail(d) {
  const box = el("div", {});
  if (d.kind === "commitment") {
    box.append(el("h4", { text: "Commitment" }), pairs(d.fields));
    if (d.priority) {
      box.append(el("h4", { text: `Priority: ${d.priority.band}` }),
        el("ol", {}, d.priority.reasons.slice(1).map((r) => el("li", { text: r }))));
    }
    if (d.provenance) box.append(el("h4", { text: "Evidence (not editable)" }), pairs(d.provenance));
    if (d.history && d.history.length) {
      box.append(el("h4", { text: "History" }), el("ol", {}, d.history.map((h) =>
        el("li", { text: `${h.at.slice(0, 16).replace("T", " ")} · ${h.action}` +
          (h.reason ? ` · ${h.reason}` : "") }))));
    }
    box.append(actionsBlock("commitment", d.id, d.actions));
  } else if (d.kind === "queue") {
    box.append(el("h4", { text: "Evidence" }), pairs(d.evidence),
      el("p", { class: "note", text: d.label }), actionsBlock("queue", d.id, d.actions));
  } else if (d.kind === "project") {
    box.append(el("h4", { text: "Blockers" }),
      d.blockers.length ? el("ol", {}, d.blockers.map((b) =>
        el("li", { text: `${b.title}: ${b.why.join("; ")}` }))) : emptyLine("Nothing is blocked."));
    box.append(el("h4", { text: `Evidence (${d.evidence_total} approved files)` }),
      d.evidence.length ? el("ol", {}, d.evidence.slice(0, 10).map((e) => el("li", { text: e.path })))
        : emptyLine("No approved files yet."));
    box.append(el("h4", { text: "Sources" }), d.files.length ? el("ol", {}, d.files.map((f) =>
      el("li", { text: `${f.path}: ${f.indexed_files} indexed` +
        (f.withheld.length ? `, ${f.withheld.length} withheld` : "") }))) : emptyLine("No source is mapped to this project, so it has no approved evidence."));
    box.append(el("h4", { text: "History" }), d.history.length ? el("ol", {}, d.history.map((h) =>
      el("li", { text: `${h.time.slice(0, 10)} · ${h.event}` }))) : emptyLine("No changes recorded."));
    if (d.state) box.append(projectState(d));
  } else if (d.kind === "source") {
    box.append(sourceSummary(d));
  } else if (d.kind === "event") {
    box.append(pairs({ time: d.time, event: d.event_type, outcome: d.outcome, source: d.source }),
      el("h4", { text: "Recorded details" }), pairs(d.details));
  }
  return box;
}

/* --- actions with confirmation ---------------------------------------------------- */

/* The exact confirmation state the server prepared: what will happen, its tier, risk and
   reversibility, and what blocks it. Shown before anything can change. */
function confirmState(ask) {
  const p = ask.preview || {};
  const box = el("div", { class: "confirm-state" });
  box.append(el("p", { class: "prompt", text: ask.prompt }));
  const facts = el("dl", { class: "facts" });
  const row = (k, v) => { if (v !== null && v !== undefined && v !== "") facts.append(el("dt", { text: k }), el("dd", { text: v })); };
  row("Tier", p.tier !== undefined ? `${p.tier} · ${p.tier_name}` : null);
  row("Risk", p.risk);
  row("Undo", p.reversible ? p.reversal : `not reversible: ${p.reversal || ""}`);
  row("Confirm by", p.confirmation);
  if (p.reads_sources) row("Reads", "this approved source, now, with Secretary Mode on");
  box.append(facts);
  if (ask.problems && ask.problems.length) {
    box.append(el("p", { class: "message error", text: "Not possible now:" }),
      el("ul", { class: "why" }, ask.problems.map((x) => el("li", { text: x }))));
  }
  box.append(el("p", { class: "note", text: "Nothing has changed yet." }));
  return box;
}

/* Confirm (or cancel) a prepared action. `send(confirm)` posts the confirmation with the
   prepared id; `done(result)` runs after a completed action. */
function confirmBox(ask, opts) {
  const box = el("div", { class: "confirm" }, confirmState(ask));
  const message = el("p", { class: "message", role: "status" });
  let typed = null;
  if (ask.type === "typed_id" || ask.type === "typed_name") {
    const id = `typed-${String(ask.action_id).slice(0, 8)}`;
    box.append(el("label", { for: id, text: ask.type === "typed_name" ? "Type the folder's name to confirm" : "Type the id to confirm" }));
    typed = el("input", { id, type: "text", autocomplete: "off", spellcheck: "false" });
    box.append(typed);
  }
  const buttons = el("div", { class: "buttons" });
  if (ask.can_confirm !== false) {
    const confirmButton = el("button", { class: "primary" + (opts.danger ? " danger" : ""), type: "button", text: "Confirm" });
    confirmButton.addEventListener("click", async () => {
      confirmButton.disabled = true;
      try {
        const result = await carryingOut(opts.send(typed ? typed.value : "yes"));
        message.className = "message" + (result.done ? "" : " error");
        message.textContent = result.error || result.message;
        if (result.done) { if (opts.done) opts.done(result); }
        else confirmButton.disabled = false;
      } catch (error) { message.className = "message error"; message.textContent = error.message; confirmButton.disabled = false; }
    });
    buttons.append(confirmButton);
  }
  buttons.append(el("button", { class: "ghost", type: "button", text: opts.cancelLabel || "Cancel",
    onclick: () => { message.className = "message"; message.textContent = "Cancelled; nothing changed."; buttons.remove(); if (typed) typed.disabled = true; if (opts.cancelled) opts.cancelled(); } }));
  box.append(buttons, message);
  setTimeout(() => { const first = typed || box.querySelector("button"); if (first) first.focus(); }, 0);
  return box;
}

/* While an action the owner confirmed is really being carried out, the core and the activity
   word say so. Most finish at once: only one still unfinished after a moment is shown, and it
   ends with the reply. How much is done isn't known, so nothing here suggests a measure. */
const EXECUTING_AFTER_MS = 400;
const executing = { open: 0, timer: null, shown: false };

async function carryingOut(request) {
  executing.open += 1;
  if (!executing.timer) executing.timer = setTimeout(() => showExecuting(true), EXECUTING_AFTER_MS);
  try { return await request; } finally {
    executing.open -= 1;
    if (!executing.open) {
      clearTimeout(executing.timer);
      executing.timer = null;
      if (executing.shown) showExecuting(false);
    }
  }
}

function showExecuting(on) {
  executing.shown = on;
  if (on) announce(VOICE_LINES.executing);
  if (live.core) live.core.setExecuting(on);
  else if (live.presence) {
    const at = live.presence.state;
    coreChanged({ visual: on && at !== "paused" ? "executing" : at, presence: at, voice: "idle", outcome: "", still: true });
  }
}

function actionsBlock(kind, id, available, bare = false) {
  const box = el("div", {});
  if (!available || !available.length) {
    box.append(el("p", { class: "note", text: "No actions are allowed in its current state." }));
    return box;
  }
  if (!bare) box.append(el("h4", { text: "Actions" }));
  const buttons = el("div", { class: "controls" });
  const formBox = el("div", {});
  for (const action of available) {
    buttons.append(el("button", { class: "ghost", type: "button", text: action.label,
      onclick: () => formBox.replaceChildren(actionForm(kind, id, action)) }));
  }
  box.append(buttons, formBox);
  return box;
}

function actionForm(kind, id, action) {
  const form = el("form", { class: "form" });
  form.append(el("p", { class: "consequence", text: `${action.label}: this ${action.consequence}.` }));
  const fields = {};
  for (const input of action.inputs) {
    const name = `f-${(id || kind).slice(0, 8)}-${action.action}-${input.name}`;
    form.append(el("label", { for: name, text: input.label + (input.required ? " *" : "") }));
    let field;
    if (input.choices.length) {
      field = el("select", { id: name }, input.choices.map((c) => el("option", { value: c, text: c })));
    } else {
      field = el("input", { id: name, type: "text", placeholder: input.current || "" });
    }
    fields[input.name] = field;
    form.append(field);
  }
  const message = el("p", { class: "message", role: "status" });
  const buttons = el("div", { class: "buttons" },
    el("button", { class: "primary", type: "submit", text: "Continue" }),
    el("button", { class: "ghost", type: "button", text: "Cancel", onclick: () => form.remove() }));
  form.append(buttons, message);
  const values = () => Object.fromEntries(Object.entries(fields).map(([k, f]) => [k, f.value]));

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const prepared = values();  // what the prompt describes is exactly what is confirmed
      const first = await api("/api/action", { kind, id, action: action.action, inputs: prepared });
      if (first.error) { message.className = "message error"; message.textContent = first.error; return; }
      const ask = first.needs_confirmation;
      Object.values(fields).forEach((f) => { f.disabled = true; });
      buttons.replaceWith(confirmBox(ask, {
        danger: ["delete", "revoke"].includes(action.action),
        send: (answer) => api("/api/action", { kind, id, action: action.action, inputs: prepared,
          action_id: ask.action_id, confirm: answer }),
        done: () => setTimeout(() => { shownMode = null; refresh(); }, 900),
      }));
    } catch (error) {
      message.className = "message error";
      message.textContent = error.message;
    }
  });
  return form;
}

/* --- Secretary Mode, from the top bar -----------------------------------------------
 * The mode is always shown in the top bar, and changing it takes one confirmation. Opening
 * the control prepares the change through the same /api/action protocol as every action
 * (that first call writes nothing and returns the prepared action id); Confirm sends that id
 * back with "yes", so the dispatcher checks, carries out and audits it exactly as it does from
 * the Privacy overlay. Cancel, Escape or a click elsewhere sends nothing: the mode stays as it
 * was. Focus moves into the confirmation and comes back to the control. */

const MODE_ASK = {
  secretary_off: { title: "Pause Secretary Mode?", confirm: "Confirm Pause",
    body: "Kaguya will stop reading approved sources until resumed.",
    done: "Secretary Mode paused. Kaguya is not reading any source." },
  secretary_on: { title: "Resume Secretary Mode?", confirm: "Confirm Resume",
    body: "Kaguya may read approved sources again, but only when you start a refresh.",
    done: "Secretary Mode resumed. Nothing is read until you start a refresh." },
};
const modeControl = { mode: null, prepared: null, busy: false, opener: "mode-toggle" };
const modeNode = (name) => document.getElementById(name);

function renderModeControl(mode) {
  modeControl.mode = mode;
  const action = (mode.actions || []).find((a) => MODE_ASK[a.action]);
  modeNode("mode-control").dataset.on = String(mode.on);
  modeNode("mode-state").textContent = mode.label;
  const toggle = modeNode("mode-toggle");
  toggle.setAttribute("aria-label", `Secretary Mode: ${mode.label}.` +
    (action ? ` ${mode.on ? "Pause" : "Resume"} Secretary Mode` : ""));
  toggle.disabled = !action;
}

/* Privacy keeps its explanation, and its button opens this same confirmation: one path. */
function modePanelButton(mode) {
  const action = (mode.actions || []).find((a) => MODE_ASK[a.action]);
  if (!action) return el("p", { class: "note", text: "Secretary Mode cannot be changed now." });
  return el("button", { class: "ghost mode-opener", id: "mode-panel-button", type: "button",
    "aria-haspopup": "dialog", "aria-controls": "mode-confirm",
    text: mode.on ? "Pause Secretary Mode" : "Resume Secretary Mode",
    onclick: () => { if (modeConfirmOpen()) cancelModeConfirm(); else openModeConfirm("mode-panel-button"); } });
}

function modeConfirmOpen() { return !modeNode("mode-confirm").hidden; }

async function openModeConfirm(opener = "mode-toggle") {
  const mode = modeControl.mode;
  const action = mode && (mode.actions || []).find((a) => MODE_ASK[a.action]);
  if (!action || modeControl.busy) return;
  const words = MODE_ASK[action.action];
  modeControl.opener = opener;
  const toggle = modeNode("mode-toggle"), yes = modeNode("mode-confirm-yes"), message = modeNode("mode-confirm-message");
  modeControl.busy = true;
  toggle.setAttribute("aria-busy", "true");
  let first;
  try { first = await api("/api/action", { kind: "system", id: "", action: action.action, inputs: {} }); }
  catch (error) { first = { error: error.message }; }
  finally { modeControl.busy = false; toggle.removeAttribute("aria-busy"); }
  const ask = first.needs_confirmation;
  const blocked = first.error || !ask || ask.can_confirm === false;
  modeControl.prepared = blocked ? null : { action: action.action, id: ask.action_id };
  modeNode("mode-confirm-title").textContent = words.title;
  modeNode("mode-confirm-body").textContent = words.body;
  yes.textContent = words.confirm;
  yes.hidden = !!blocked;
  yes.disabled = false;
  message.className = "message" + (blocked ? " error" : "");
  message.textContent = blocked ? (first.error || (ask && ask.problems || []).join(" ") ||
    "Secretary Mode cannot be changed now; nothing changed.") : "";
  modeNode("mode-confirm").hidden = false;
  document.querySelectorAll('[aria-controls="mode-confirm"]').forEach((b) => b.setAttribute("aria-expanded", String(b.id === opener)));
  announce(`${words.title} ${words.body}`);
  (blocked ? modeNode("mode-confirm-no") : yes).focus({ preventScroll: true });
}

function closeModeConfirm(said, restore = true) {
  if (!modeConfirmOpen()) return;
  const inside = modeNode("mode-control").contains(document.activeElement);
  modeNode("mode-confirm").hidden = true;
  document.querySelectorAll('[aria-controls="mode-confirm"]').forEach((x) => x.setAttribute("aria-expanded", "false"));
  modeControl.prepared = null;
  modeNode("mode-confirm-message").textContent = "";
  announce(said);
  if (!restore || !(inside || document.activeElement === document.body)) return;
  const back = document.getElementById(modeControl.opener);   // redrawn after a change: found by id
  (back && !back.closest("[inert]") ? back : modeNode("mode-toggle")).focus({ preventScroll: true });
}

function cancelModeConfirm(restore = true) {
  const label = modeControl.mode ? modeControl.mode.label : "unchanged";
  closeModeConfirm(`Cancelled. Secretary Mode is still ${label}; nothing changed.`, restore);
}

async function confirmMode() {
  const p = modeControl.prepared;
  if (!p || modeControl.busy) return;
  const yes = modeNode("mode-confirm-yes"), no = modeNode("mode-confirm-no"), message = modeNode("mode-confirm-message");
  modeControl.busy = true;
  yes.disabled = no.disabled = true;
  let result;
  try {
    result = await carryingOut(api("/api/action", { kind: "system", id: "", action: p.action, inputs: {},
      action_id: p.id, confirm: "yes" }));
  } catch (error) { result = { error: error.message }; }
  if (result.done) {
    shownMode = null;
    try { await refresh(); } catch (_) { /* the state is redrawn on the next refresh */ }
    closeModeConfirm(MODE_ASK[p.action].done);   // after the redraw, so focus finds its opener
    yes.disabled = no.disabled = modeControl.busy = false;
  } else {
    yes.disabled = no.disabled = modeControl.busy = false;
    message.className = "message error";
    message.textContent = result.error || result.message;
  }
}

function setupModeControl() {
  modeNode("mode-toggle").addEventListener("click", () => {
    if (modeConfirmOpen()) cancelModeConfirm(); else openModeConfirm("mode-toggle");
  });
  modeNode("mode-confirm-yes").addEventListener("click", confirmMode);
  modeNode("mode-confirm-no").addEventListener("click", () => cancelModeConfirm());
  document.addEventListener("pointerdown", (event) => {   // a click elsewhere: nothing sent
    if (modeConfirmOpen() && !modeControl.busy && !modeNode("mode-control").contains(event.target)
        && !event.target.closest(".mode-opener")) cancelModeConfirm(false);
  });
}

/* --- voice: push to talk (Milestone 21), on the main screen ----------------------------
 * Start Listening is enabled only when the server says voice is ready (views.status, the
 * same check as `kaguya voice status`); otherwise it is disabled, with the exact reason as its
 * description.
 * Start Listening asks the server to open the microphone for one request; Stop Listening ends it,
 * and the server transcribes it, discards the audio, asks the one Ask boundary and speaks the
 * final answer. Every reply carries the voice session's own presentation events, which go to
 * the core through its "kaguya:voice" hook: the page never makes a voice state up. Nothing
 * is polled. A reply says when its state is due to end (the microphone's limit, the end of the
 * speech, the end of a pause), and one timer, never more, asks once at that moment. A typed
 * question's answer is spoken through the same session (`say`), with no microphone. A proposed
 * action is confirmed only with the buttons on the answer card, never by speech. */

const VOICE_WORDS = { idle: "", paused: "Paused: the microphone stays off.",
  listening: "Listening. Press Stop Listening when you have finished.",
  thinking: "Thinking.", speaking: "Speaking the answer.",
  confirming: "Waiting for your confirmation. Nothing has been done yet.", error: "" };
const VOICE_DUE_MIN_MS = 300;     // never asks again sooner than this
const voiceUi = { state: "idle", busy: false, timer: null, ready: false, next: null, step: "", work: null };
const askUi = { show: null };

function renderVoice(v) {
  const label = document.getElementById("st-voice");
  label.textContent = v.label;
  label.classList.toggle("unavailable", !v.available);
  document.getElementById("st-voice-sentence").textContent = v.sentence;
  document.getElementById("voice-help").textContent = v.sentence;   // Start Listening's description
  document.getElementById("voice-note").textContent = v.available ? "" : `Voice: ${v.label.toLowerCase()}`;
  const changed = voiceUi.ready !== !!v.available;
  voiceUi.ready = !!v.available;
  // Secretary Mode changed while the session was in use or paused: ask it, once, where it is
  if (voiceUi.state !== "idle" && (v.state === "paused") !== (voiceUi.state === "paused")) voiceStep("tick");
  else if (changed && voiceUi.state === "idle") applyVoice({ state: "idle" });
}

async function voiceStatus() {
  // Opening Ask, or coming back to the window, reads the voice status again, so a setting
  // changed with `kaguya voice` shows without reloading the page. It only reads.
  if (voiceUi.busy) return;
  try { renderVoice((await api("/api/view/status")).voice); } catch (_) { /* shown on the next refresh */ }
}

/* The session's events, in order. An error settles back at once in the session, so its two
   states arrive in one reply: what follows the error waits a moment, or it would never be
   seen. It waits only when the reply ends at rest; anything new ends the wait first. */
const VOICE_ERROR_MS = 1600;
const heldVoice = { events: [], timer: null };

function voiceEvents(events) {
  clearTimeout(heldVoice.timer);
  const all = events || [];
  const rests = all.length > 0 && all[all.length - 1].state === "idle";
  const error = !rests ? -1 : all.findIndex((e) => e.state === "error" && e.phase === "start");
  const now = heldVoice.events.concat(error < 0 ? all : all.slice(0, error + 1));
  heldVoice.events = error < 0 ? [] : all.slice(error + 1);
  for (const e of now) document.dispatchEvent(new CustomEvent("kaguya:voice", { detail: e }));
  if (!live.core) now.filter((e) => e.phase === "start").forEach(textPresence);
  if (heldVoice.events.length) heldVoice.timer = setTimeout(voiceEvents, VOICE_ERROR_MS);
}

/* No WebGL2, so no core to report the state: the same session events still name it in words. */
function textPresence(e) {
  if (!live.presence) return;
  const visual = live.presence.state === "paused" || e.state === "idle" ? live.presence.state : e.state;
  coreChanged({ visual, presence: live.presence.state, voice: e.state, outcome: "", still: true });
}

/* What a reply says in words, for the status line and assistive technology. */
function voiceWords(r, s) {
  if (r.message) return r.message;
  if (s === "speaking" && r.speech && r.speech.paused) return "Speech paused.";
  if (r.reason === "resumed") return s === "speaking" ? "Speech resumed." : "Resumed. Voice is ready again.";
  return VOICE_WORDS[s] || "";
}

/* A passing notice ("Stopped speaking.") leaves by itself: about three seconds, a fade, then
   out of the layout. A new status replaces it and its timer. Anything that needs reading (an
   error, a question, what an action did) stays. It is said once: clearing it says nothing. */
const NOTICE_MS = 3000, NOTICE_FADE_MS = 400;
const notice = { timer: null };

function clearNotice() {
  clearTimeout(notice.timer);
  notice.timer = null;
  document.getElementById("voice-state").classList.remove("leaving");
}

function passNotice() {
  const node = document.getElementById("voice-state");
  const gone = () => { clearNotice(); node.textContent = ""; document.body.dataset.said = "false"; dockLayout(); };
  notice.timer = setTimeout(() => {
    if (REDUCED.matches || document.body.dataset.state === "paused") return gone();
    node.classList.add("leaving");
    notice.timer = setTimeout(gone, NOTICE_FADE_MS);
  }, NOTICE_MS);
}

/* The voice of the answer on the card. `id` is what the server says it for (never words);
   without one, `why` says that voice output is unavailable. Pressing Mute stops or prevents
   it for this answer only. */
const cardVoice = { id: null, why: "", waiting: false, muted: false, dropped: false, speech: null };
const NO_OUTPUT = "Voice output is unavailable; the answer is shown here.";
const NO_PAUSE = "This speech output can't pause and continue from the same place.";
const OUTPUT_FAILED = ["speech_failed", "speech_timeout", "provider_unavailable"];

function setCardVoice(voice) {
  Object.assign(cardVoice, { id: (voice && voice.id) || null, why: (voice && voice.message) || "",
    waiting: !!(voice && voice.id), muted: false, dropped: false, speech: null });
  drawSpeech();
}

/* Speaking or paused: Pause or Resume, Stop, Mute. Before it: Mute. After it: Speak again. */
function drawSpeech(speech) {
  const $ = (id) => document.getElementById(id);
  const v = cardVoice, active = voiceUi.state === "speaking" ? speech || v.speech || { paused: false, can_pause: false } : null;
  v.speech = active;
  const held = document.activeElement, was = $("speech-controls").contains(held) ? held.id : "";
  const rests = !active && !v.waiting && !["confirming", "listening", "thinking"].includes(voiceUi.state);
  $("speech-controls").hidden = !(active || v.waiting || v.why || (v.id && rests));
  $("speech-state").textContent = active ? (active.paused ? "Speech paused" : "Speaking")
    : v.waiting ? "About to speak" : v.muted ? "Muted" : "";
  $("speech-pause").hidden = !active || active.paused || !active.can_pause;
  $("speech-resume").hidden = !(active && active.paused);
  $("speech-stop").hidden = !active;
  $("speech-mute").hidden = !(active || v.waiting);
  $("speech-again").hidden = !(v.id && rests);
  const limit = active ? (active.can_pause ? "" : NO_PAUSE) : v.waiting ? "" : v.why;
  $("speech-limit").textContent = limit;
  $("speech-limit").hidden = !limit;
  if (was && held.hidden) {                      // the control in use went away: to what replaced it
    const next = ["speech-resume", "speech-pause", "speech-stop", "speech-again"].map($).find((b) => !b.hidden);
    (next && !$("speech-controls").hidden ? next : $("card-body")).focus({ preventScroll: true });
  }
}

/* Have the server say the card's answer: by itself after a typed or a spoken question, or
   again when asked. One try: a failure leaves the answer on screen and is not repeated. */
async function sayAnswer(again) {
  const id = cardVoice.id;
  if (!id) return;
  Object.assign(cardVoice, { waiting: true, muted: false, dropped: false, why: "" });
  drawSpeech();
  while (voiceUi.work) await voiceUi.work;       // one voice request at a time
  if (cardVoice.id !== id || cardVoice.muted || !cardVoice.waiting) return;
  const r = await voiceStep("say", { id, again: !!again });
  // muted, answered or closed meanwhile, and the server had not heard of it in time
  if ((cardVoice.id !== id || cardVoice.dropped) && voiceUi.state === "speaking") await voiceStep("cancel");
  if (cardVoice.id !== id) return;
  cardVoice.waiting = false;
  if (!r || r.error || OUTPUT_FAILED.includes(r.reason)) cardVoice.why = (r && r.error) || NO_OUTPUT;
  drawSpeech();
}

function muteAnswer() {
  Object.assign(cardVoice, { waiting: false, muted: true, dropped: true });
  if (voiceUi.state === "speaking" || voiceUi.state === "thinking" || voiceUi.step === "say") voiceStep("cancel");
  drawSpeech();
}

/* A proposal on the card: Yes and No stay in view, for a typed and a spoken one alike. The
   first call only prepares it, through the same protocol as every action. While the voice
   session waits for the confirmation, the same buttons answer the session. */
const proposal = { id: null, ask: null, busy: false };

async function setProposal(id) {
  Object.assign(proposal, { id, ask: null, busy: false });
  drawConfirm();
  if (!id) return;
  let out;
  try { out = await api("/api/action", { kind: "action", id }); } catch (e) { out = { error: e.message }; }
  if (proposal.id !== id) return;                // another answer is on the card now
  const ask = out.needs_confirmation;
  if (ask && ask.can_confirm !== false) proposal.ask = ask;
  else cardNote(out.error || (ask && (ask.problems || []).join(" ")) || "This can't be done now. Nothing has changed.");
  drawConfirm();
}

function cardNote(text) {
  const node = document.getElementById("card-note");
  node.textContent = withoutCommands(text || "");
  node.hidden = !node.textContent;
}

function drawConfirm(type) {
  const $ = (id) => document.getElementById(id), field = $("voice-confirm-input");
  const waiting = voiceUi.state === "confirming", show = waiting || !!proposal.ask;
  const was = $("voice-confirm").contains(document.activeElement);
  const typed = String((waiting ? type : proposal.ask && proposal.ask.type) || "").startsWith("typed");
  $("voice-confirm").hidden = !show;
  field.hidden = !typed;
  if (!show) field.value = "";
  if (was && !show) $("card-body").focus({ preventScroll: true });
}

async function answerProposal(yes) {
  const field = document.getElementById("voice-confirm-input"), answer = field.hidden ? "yes" : field.value;
  if (proposal.busy) return;
  if (voiceUi.state === "confirming") {
    Object.assign(proposal, { id: null, ask: null });
    const r = await (yes ? carryingOut(voiceStep("confirm", { answer })) : voiceStep("decline"));
    if (r && r.outcome && r.outcome.done) await refresh();     // what it changed shows at once
    return;
  }
  const { id, ask } = proposal;
  if (!ask) return;
  proposal.busy = true;
  Object.assign(cardVoice, { waiting: false, dropped: true });
  if (["speaking", "thinking"].includes(voiceUi.state) || voiceUi.step === "say") await voiceStep("cancel");   // answered: no need to say the rest
  if (!yes) { setProposal(null); cardNote("Declined. Nothing was done."); drawSpeech(); return; }
  let out;
  try { out = await carryingOut(api("/api/action", { kind: "action", id, action_id: ask.action_id, confirm: answer, inputs: ask.inputs })); }
  catch (e) { out = { error: e.message }; }
  if (proposal.id !== id) return;
  proposal.busy = false;
  cardNote(out.done ? out.message || "Approved and done." : out.error || out.message || "Refused. Nothing was done.");
  if (out.done) { setProposal(null); await refresh(); }
  drawSpeech();
}

function applyVoice(r) {
  const s = r.state || "idle";
  const $ = (id) => document.getElementById(id);
  voiceUi.state = s;
  const listen = $("voice-listen"), on = s === "listening";
  $("voice-listen-label").textContent = on ? "Stop Listening" : "Start Listening";
  listen.setAttribute("aria-label", on ? "Stop listening" : "Start listening");
  listen.setAttribute("aria-pressed", String(on));
  listen.disabled = s === "thinking" || s === "confirming" || s === "paused"
    || (s === "idle" && !voiceUi.ready);
  $("voice-cancel").hidden = !on;
  const words = voiceWords(r, s);
  // the answer is there and only its voice is missing: said plainly, not as an error
  const quiet = s === "idle" && !!cardVoice.id && OUTPUT_FAILED.includes(r.reason);
  if (quiet) cardVoice.why = ["pause_failed", "resume_failed"].includes(r.detail) ? r.message : NO_OUTPUT;
  clearNotice();
  $("voice-state").textContent = words;
  if (words && s === "idle" && !r.detail && VOICE_PASSING.includes(r.reason)) passNotice();
  $("voice-controls").dataset.state = s;
  $("voice-controls").dataset.tone = s === "idle" && r.message && !VOICE_FINE.includes(r.reason) && voiceUi.step !== "say" && !quiet ? "error" : "";
  document.body.dataset.said = String(!!words);
  if (s === "speaking") cardVoice.waiting = false;
  drawSpeech(s === "speaking" ? r.speech : undefined);
  drawConfirm(r.pending && r.pending.type);
  if (s === "confirming" && !document.getElementById("ask").contains(document.activeElement)) {
    // never while typing: Enter must not confirm by accident
    const field = $("voice-confirm-input");
    (field.hidden ? $("voice-confirm-yes") : field).focus({ preventScroll: true });
  }
  // how it ended, on the card too: not spoken, a confirmed action, speech that had to stop
  if (s === "idle" && r.message && !(VOICE_PASSING.includes(r.reason) && !r.detail) && !quiet && voiceUi.step !== "say") cardNote(r.message);
  else if (s === "speaking" || s === "listening") cardNote("");
  voiceTimer(s, r.ends_in);
  dockLayout();
}
// endings that are not a problem; any other message at rest is shown as one
const VOICE_FINE = ["cancelled", "interrupted", "declined", "action_done", "finished", "resumed"];
const VOICE_PASSING = ["cancelled", "interrupted", "resumed"];   // and these need no reading twice

/* The one timer: just before the microphone's limit stop and answer rather than lose the request; at the end
   of the speech, or of a pause, ask the session once. The server enforces both itself. */
function voiceTimer(state, left) {
  clearTimeout(voiceUi.timer);
  voiceUi.timer = null;
  if (typeof left !== "number") return;
  const wait = state === "listening" ? left - 1 : left + 0.25;
  voiceUi.timer = setTimeout(() => (state === "listening" ? voiceStop() : voiceStep("tick")),
    Math.max(VOICE_DUE_MIN_MS, wait * 1000));
}

/* Every reply: its events to the core, in order, then what the page shows. */
function voiceReply(r) {
  voiceEvents(r.events);
  applyVoice(r);
  return r;
}

function voiceStep(step, body) {
  if (voiceUi.busy) {                    // one voice request at a time; a stop is never lost
    if (step !== "cancel") return Promise.resolve(null);
    if (voiceUi.step === "say") {        // speech still being made: the server is told at once, so it is not played
      return api("/api/voice/cancel", {}).then(voiceReply).catch(() => null);
    }
    voiceUi.next = step;
    return voiceUi.work;
  }
  voiceUi.busy = true;
  voiceUi.step = step;
  voiceUi.work = voiceRequest(step, body);
  return voiceUi.work;
}

async function voiceRequest(step, body) {
  if (step === "stop") pageAsked = true;
  try {
    const r = await api(`/api/voice/${step}`, { ...body, session: PAGE_SESSION });
    return voiceReply(r);
  } catch (error) {
    // No reply, so no session state to show: the page and the core go back to rest. If the
    // session is in fact still open, the server closes it at its deadline, and the next
    // reply says so.
    if (live.core && live.presence) live.core.setPresence(live.presence.state, true);
    applyVoice({ state: "idle", lost: true,
      message: "The desktop server could not be reached, so this voice request has ended. Check that Kaguya is still running." });
    return null;
  } finally {
    voiceUi.busy = false;
    voiceUi.step = "";
    voiceUi.work = null;
    const next = voiceUi.next;
    voiceUi.next = null;
    if (next && !["idle", "paused"].includes(voiceUi.state)) voiceStep(next);
  }
}

/* In steps, so each shows while it happens: the microphone closes first, then the server
   transcribes and asks, and once the answer is on its card the server speaks it. */
async function voiceStop() {
  const listen = document.getElementById("voice-listen");
  const focused = document.activeElement === listen;
  const closed = await voiceStep("close");
  if (!closed || closed.state !== "thinking") return closed;
  const r = await voiceStep("stop", { show_first: true });   // the answer shows, then it is said
  if (focused && !listen.disabled && (!document.activeElement || document.activeElement === document.body)) {
    listen.focus({ preventScroll: true });
  }
  if (r && r.answer && askUi.show) {
    askUi.show(r.heard, r.answer);
    if (cardVoice.id && voiceUi.state === "thinking") await sayAnswer(false);
    else if (voiceUi.state === "thinking") voiceStep("cancel");
  }
  return r;
}

/* Closing the answer ends what belongs to it: its speech, or a proposal nobody confirmed. */
function cardClosed() {
  setCardVoice(null);
  setProposal(null);
  if (voiceUi.step === "say") voiceStep("cancel");
  else if (["speaking", "confirming"].includes(voiceUi.state)) voiceStep("cancel");
}

/* Asked by typing: the earlier answer ends, and so does a request being spoken. */
function typedInstead() {
  cardClosed();
  if (voiceUi.state === "listening") voiceStep("cancel");
}

function setupVoice() {
  const on = (id, step) => document.getElementById(id).addEventListener("click", step);
  on("voice-listen", async () => {
    if (voiceUi.state === "listening") return voiceStop();
    if (voiceUi.busy) return null;
    document.getElementById("voice-state").textContent = "Getting voice ready.";   // the first use loads it
    const r = await voiceStep("listen");
    if (r && r.state === "listening") closeOverlay("card", { restore: false });    // the core is in view
    return r;
  });
  // Leaving the page ends what it started: the microphone closes, speech stops, and a
  // proposal waiting for a confirmation is dropped.
  window.addEventListener("pagehide", () => {
    clearTimeout(voiceUi.timer);
    clearNotice();
    if (pageAsked) api("/api/ask/close", { session: PAGE_SESSION }, undefined, true).catch(() => {});
    if (!voiceUi.busy && ["idle", "paused"].includes(voiceUi.state)) return;
    api("/api/voice/cancel", {}, undefined, true).catch(() => {});
  });
  window.addEventListener("focus", () => { voiceStatus(); });
  window.addEventListener("resize", dockLayout);
  on("voice-cancel", () => voiceStep("cancel"));
  on("speech-pause", () => voiceStep("pause"));
  on("speech-resume", () => voiceStep("resume"));
  on("speech-stop", () => voiceStep("cancel"));
  on("speech-mute", muteAnswer);
  on("speech-again", () => sayAnswer(true));
  on("voice-confirm-yes", () => answerProposal(true));
  on("voice-confirm-no", () => answerProposal(false));
}

/* --- ask (typed; the voice session asks the same ask.respond on the server) -------- */

/* Ask: one request at a time, through the same /api/ask endpoint and reply format.
   On submit the question shows at once with a quiet "considering" line; the field and
   button are locked until the reply comes back; the reply (answer, context, details,
   evidence, how it was answered) or a plain error replaces that line; the field always
   comes back. One timeout per request (data-timeout-ms on the form); no polling. */
const ASK_STATUS = { sent: "Question sent", considering: "Kaguya is considering",
                     ready: "Answer ready", failed: "Kaguya could not answer" };

function askReplyProblem(r) {
  if (!r || typeof r !== "object" || Array.isArray(r)) return "The reply was not in the expected form.";
  if (r.error) return String(r.message || r.error);
  const lists = ["context", "details", "options", "actions", "evidence"];
  if (typeof r.answer !== "string" || !r.answer.trim() ||
      lists.some((k) => r[k] !== undefined && !Array.isArray(r[k])) || !Array.isArray(r.context) ||
      !Array.isArray(r.details)) return "The reply was not in the expected form.";
  return null;
}

function askAssistance(a) {
  if (!a || typeof a !== "object") return null;
  const how = { deterministic: "Answered by Kaguya's deterministic rules",
                model_interpreted: "Request read by the local model; answer from Kaguya's rules",
                model_phrased: "Phrased by the local model from Kaguya's answer",
                model_conversation: "Worded by the local model and checked by Kaguya's rules" }[a.mode];
  if (!how) return null;
  return how + (a.provider && a.mode !== "deterministic" ? ` (${a.provider})` : "") + ".";
}

/* A line without the terminal commands some answers carry for the command line: the part that
   names one is left out, and a line that is only a command is not shown. */
const COMMAND = /(?:^|[\s(])(?:kaguya [a-z]+\b|--[a-z])/;
function withoutCommands(line) {
  if (!COMMAND.test(line)) return line;
  const kept = line.split(/(?<=[.;,:])\s+/).filter((part) => !COMMAND.test(part));
  while (kept.length && kept[kept.length - 1].endsWith(":")) kept.pop();   // a label with nothing left to name
  return kept.join(" ").replace(/[;,]$/, "");
}

/* What sort of reply it is, in one word beside the answer. */
const ANSWER_KINDS = { conversational: "Conversational", grounded: "Grounded", clarification: "Clarification",
  refusal: "Refusal", proposal: "Proposal" };

/* The questions Kaguya can answer, grouped: each line is "Group: \u201cexample\u201d \u201cexample\u201d". */
function askGroups(lines) {
  const notes = [], groups = [];
  for (const line of lines) {
    const examples = line.match(/\u201c[^\u201d]+\u201d/g) || [], at = line.indexOf(": \u201c");
    if (at < 0) { notes.push(el("p", { class: "hint", text: line })); continue; }
    const name = line.slice(0, at);
    groups.push(el("div", { class: "examples", role: "group", "aria-label": name }, el("h3", { text: name }),
      el("ul", {}, examples.map((x) => el("li", { text: x })))));
  }
  return [el("div", { class: "example-groups" }, groups), ...notes];
}

function askEvidenceLine(e) {
  if (!e || typeof e !== "object") return String(e);
  const where = e.path ? `${e.path}${e.line ? `:${e.line}` : ""}` : "";
  return [e.kind && `${e.kind}${e.id ? ` ${String(e.id).slice(0, 8)}` : ""}`, where,
          e.approval && `approved ${e.approval}`].filter(Boolean).join(" · ");
}

function setupAsk() {
  const form = document.getElementById("ask-form");
  const input = document.getElementById("ask-input");
  const send = form.querySelector('button[type="submit"]');
  const answer = document.getElementById("answer");
  const status = document.getElementById("ask-status");
  let busy = false;
  let considering = null;

  const announce = (text) => { status.textContent = text; };
  const lock = (on) => {
    busy = on;
    input.disabled = on;
    send.disabled = on;
    form.setAttribute("aria-busy", String(on));
    answer.setAttribute("aria-busy", String(on));
  };
  const list = (items, cls) => el("ul", { class: cls }, items.map((c) => el("li", { text: c })));
  const toggle = (label, ...nodes) => {
    const more = el("div", { class: "fold hidden", role: "group", "aria-label": label }, ...nodes);
    const button = el("button", { class: "ghost", type: "button", text: label, "aria-expanded": "false" });
    button.addEventListener("click", () => {
      const open = more.classList.toggle("hidden") === false;
      button.setAttribute("aria-expanded", String(open));
    });
    return [button, more];
  };
  const asked = (text) => el("p", { class: "asked" }, el("span", { class: "sr-only", text: "You asked: " }), text);

  const render = (reply) => {
    const plain = (items) => items.map(withoutCommands).filter(Boolean);
    const r = Object.assign({}, reply, { answer: withoutCommands(reply.answer) || reply.answer,
      context: plain(reply.context), details: plain(reply.details) });
    const box = el("div", { class: "answer", "data-response": r.response || "" },
                   r.opening ? el("p", { class: "opening", text: r.opening }) : null,
                   el("p", { class: "lead", text: r.answer }));
    const shown = [];
    const panels = [];
    if (r.topic === "catalogue") {     // grouped examples; the detailed ones only on request
      box.append(...askGroups(r.context));
      const [b, m] = toggle("Show detailed examples", ...askGroups(r.details));
      shown.push(b); panels.push(m);
    } else {
      // A grounded answer's context is behind Details; any other reply's is its one short
      // explanation. How a follow-up was read always shows.
      const open = r.response !== "grounded" ? r.context : r.context.filter((c) => c.startsWith("Read as a follow-up"));
      const folded = r.context.filter((c) => !open.includes(c));
      if (open.length) box.append(list(open, "context"));
      if (folded.length || r.details.length) {
        const [b, m] = toggle("Details", folded.length ? list(folded, "context") : null,
          r.details.length ? list(r.details, "more-details") : null);
        shown.push(b); panels.push(m);
      }
    }
    const evidence = Array.isArray(r.evidence) ? r.evidence : [];
    if (evidence.length) {
      const [b, m] = toggle(`Evidence (${evidence.length})`, list(evidence.map(askEvidenceLine), "evidence-list"));
      shown.push(b); panels.push(m);
    }
    if (shown.length) box.append(el("div", { class: "controls" }, ...shown), ...panels);
    const controls = el("div", { class: "controls" });
    for (const option of r.options || []) {
      controls.append(el("button", { class: "ghost", type: "button", text: option.label,
        onclick: () => { input.value = option.request; submit(option.request); } }));
    }
    for (const action of r.actions || []) {
      const go = target(action.target);
      if (go) controls.append(el("button", { class: "ghost", type: "button", text: action.label, onclick: go }));
    }
    if (controls.childNodes.length) box.append(controls);
    if (r.invitation) box.append(el("p", { class: "invitation", text: r.invitation }));
    const how = askAssistance(r.assistance);
    if (how) box.append(el("p", { class: "assistance", text: how }));
    return box;
  };

  // The card over the core shows one question and its reply, whichever way it was asked.
  const show = (text, reply, r) => {
    const kind = document.getElementById("answer-kind"), word = r && ANSWER_KINDS[r.response];
    kind.textContent = word || "";
    kind.hidden = !word;
    openOverlay("card", { focus: false });
    answer.replaceChildren(asked(text), reply);
    cardNote("");
    setCardVoice(r && r.voice);
    const proposed = ((r && r.actions) || []).find((a) => String(a.target || "").startsWith("action:"));
    setProposal(proposed ? proposed.target.slice(7) : null);
    document.getElementById("card-body").scrollTop = 0;
  };

  const submit = async (raw) => {
    const text = String(raw || "");
    if (busy || !text.trim()) return;          // one request at a time
    const refocus = form.contains(document.activeElement) || answer.contains(document.activeElement);
    lock(true);
    typedInstead();                            // one request at a time
    const pending = el("div", { class: "answer pending", "aria-hidden": "true" },
      el("span", { class: "considering-mark" }), el("span", { text: "Let me check that…" }));
    show(text, pending);
    announce(ASK_STATUS.sent);
    clearTimeout(considering);
    considering = setTimeout(() => { if (busy) announce(ASK_STATUS.considering); }, 350);
    const limit = Number(form.dataset.timeoutMs) || 45000;
    const abort = new AbortController();
    const timer = setTimeout(() => abort.abort(), limit);
    let ok = false;
    try {
      pageAsked = true;
      const r = await api("/api/ask", { text, context_id: contextId, session: PAGE_SESSION }, abort.signal);
      const problem = askReplyProblem(r);
      if (problem) throw new Error(problem);
      show(text, render(r), r);
      ok = true;
      sayAnswer(false);                        // typed or spoken, an answer is said when it can be
    } catch (e) {
      const why = abort.signal.aborted ? "The request took too long. Nothing was changed; you can ask again."
        : e instanceof TypeError ? "The desktop server could not be reached. Nothing was changed; you can ask again."
        : e instanceof SyntaxError ? "The reply was not in the expected form."
        : (e && e.message) || "Something went wrong.";
      show(text, el("div", { class: "answer failed" },
        el("p", { class: "lead", text: "Kaguya could not answer." }),
        el("p", { class: "message error", text: why })));
    } finally {
      clearTimeout(timer);
      clearTimeout(considering);
      lock(false);
      announce(ok ? ASK_STATUS.ready : ASK_STATUS.failed);
      if (ok) input.value = "";
      if (refocus && (!document.activeElement || document.activeElement === document.body)) input.focus();
    }
  };

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    submit(input.value);
  });
  // A spoken request's answer is shown exactly as a typed one (the same reply, the same
  // renderer); the words heard are shown as the question.
  askUi.show = (text, r) => {
    const problem = askReplyProblem(r);
    show(text || "(spoken request)", problem
      ? el("div", { class: "answer failed" }, el("p", { class: "lead", text: problem })) : render(r), problem ? null : r);
  };
}

/* --- the core ----------------------------------------------------------------------
 * Kaguya's primary presence: the animated geometric core (core/core.js, the renderer
 * developed in the render study), full-screen behind every overlay. The server names the
 * state (views.presence) and places today's items on the Now, Soon and Later rings; this page
 * gives the core that state and up to four of those items, in the server's order, to orbit
 * it. The core reads nothing, decides nothing and acts on nothing: selecting an item only
 * shows it in the details overlay.
 * It takes voice presentation events through the "kaguya:voice" hook, checked by the core
 * itself; only the server's voice session sends them (setupVoice), so it never shows a voice
 * state unless a real push-to-talk session is in it.
 *
 * Motion: one animation loop, run only while something may move. Paused (Secretary Mode
 * off), Reduce Motion and the motion switch are still: one frame per change, the same state
 * and information. An overlay never changes the core's state and never makes a second
 * renderer or loop: the core is moved aside and softened by CSS only, and carries on.
 * Without WebGL2 the same state and items are shown as text and buttons. */

const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)");
const MAX_ORBITING = 4;            // the core's own limit: one colour group per orbiting item
const VOICE_LINES = {              // shown only while a voice session's event says so, or (executing) an action runs
  listening: "Taking in a request you started.",
  thinking: "Preparing an answer.",
  speaking: "Speaking an answer.",
  confirming: "Waiting for your approval. Nothing has been done yet.",
  executing: "Carrying out what you confirmed.",
  error: "Something went wrong. Nothing was done.",
};
const OUTCOME_LINES = { action_done: "Approved and done.", action_refused: "Refused. Nothing was done.",
  declined: "Declined. Nothing was done." };
/* What Kaguya is doing, in one word, from the same report of the core that writes its caption. */
const stateWord = (s) => s[0].toUpperCase() + s.slice(1);

function showActivity(i) {
  const key = VOICE_LINES[i.visual] || i.visual === "paused" ? i.visual : "idle";
  const node = document.getElementById("activity");
  const was = node.dataset.activity;
  node.dataset.activity = key;
  document.getElementById("activity-word").textContent = i.held ? "Speech paused" : stateWord(key);
  // #voice-state announces each state as it starts; the return to rest has no words of its own
  if (key === "idle" && VOICE_LINES[was]) announce("Kaguya is idle.");
}

const HINT = "Drag to turn the core. With the core focused, arrow keys turn it and Home returns it.";

const live = { core: null, stage: null, presence: null, summary: "", items: new Map(), motionOff: false,
  select: null, fallbackSelected: null };

function stillWanted() { return live.motionOff || REDUCED.matches; }

/* The items to orbit the core: today's, in the server's ring order, at most four. A review
   item waits on the outer ring; when there are more items than places it keeps one. */
function orbiting(orbit) {
  const all = orbit.rings.flatMap((ring) => ring.items.map((item) => ({ item, ring })));
  const shown = all.slice(0, MAX_ORBITING);
  const review = all.find((x) => x.item.kind === "review");
  if (review && !shown.includes(review)) shown[shown.length - 1] = review;
  return shown;
}

/* The core's figure, made once and put on the presence surface (#stage) for good. */
function coreStage() {
  if (live.stage) return live.stage;
  const canvas = el("canvas", { class: "core-canvas", id: "core-canvas", tabindex: "0", role: "application",
    "aria-roledescription": "3D core", "aria-label": "Kaguya's core", "aria-describedby": "core-description core-hint" });
  const labels = el("div", { class: "core-labels" });
  const word = el("span", { class: "core-word" }), line = el("span", { class: "core-line" });
  const motion = document.getElementById("core-motion");
  const description = el("p", { class: "sr-only", id: "core-description" });
  const fallbackItems = el("div", { class: "core-fallback-items", role: "group", "aria-label": "Today's items" });
  const stage = el("figure", { class: "core", role: "group", "aria-label": "Kaguya's core" },
    canvas, labels,
    el("figcaption", { class: "core-caption" }, el("span", { class: "eyebrow" }, "Kaguya · ", word), line),
    el("p", { class: "core-hint sr-only", id: "core-hint", text: HINT }),   // for assistive technology; Views says it too
    el("p", { class: "core-legend legend" }),
    description,
    el("div", { class: "core-fallback hidden", role: "note" },
      el("p", { text: "The animated core needs WebGL2, which this browser did not provide. The same state and items are shown here." }),
      fallbackItems));
  Object.assign(live, { stage, canvas, labels, word, line, motion, description, fallbackItems });
  document.getElementById("stage").append(stage);
  motion.addEventListener("click", () => { live.motionOff = !live.motionOff; applyMotion(); });
  REDUCED.addEventListener("change", applyMotion);
  return stage;
}

function startCore(t) {
  const p = t.status.presence;
  live.core = window.KaguyaCore ? window.KaguyaCore.create({
    canvas: live.canvas, status: live.stage, labels: live.labels, nodes: [], state: p.state, still: stillWanted(), fit: 2.3,
    onSelect: (id, was) => live.select && live.select(id, was), onChange: coreChanged,
  }) : null;
  if (!live.core) {                   // no WebGL2: the same state and items, as text
    live.stage.dataset.gl = "unavailable";
    live.stage.dataset.loop = "still";
    live.canvas.classList.add("hidden");
    live.stage.querySelector(".core-fallback").classList.remove("hidden");
    live.stage.querySelector(".core-hint").classList.add("hidden");
  }
}

/* The server's state, whichever view asked for it: the core follows it at once. */
function corePresence(p) {
  live.presence = p;
  if (live.core) live.core.setPresence(p.state);   // the server's state; a voice state, if any, carries on
  else if (live.stage && live.stage.dataset.gl) {
    live.stage.dataset.state = live.stage.dataset.presence = p.state;
    coreChanged({ visual: p.state, presence: p.state, voice: "idle", outcome: "", still: true });
  }
}

/* Give the core what the server said: its state and today's items. */
function showCore(t) {
  const stage = coreStage();
  const p = t.status.presence;
  live.presence = p;
  live.select = coreSelectChanged;
  const shown = orbiting(t.orbit);
  live.items = new Map(shown.map((x) => [x.item.id, x]));
  const counts = t.orbit.rings.map((r) => `${r.total} ${r.label.toLowerCase()}`).join(", ");
  const total = t.orbit.rings.reduce((n, r) => n + r.total, 0);
  live.summary = (t.orbit.center ? `Focus: ${t.orbit.center.title}. ` : "No focus today. ") + `Orbits: ${counts}.`
    + (total > shown.length ? ` ${shown.length} of them orbit the core; every item is listed in Today.` : "");
  stage.querySelector(".core-legend").replaceChildren(...t.orbit.rings.map((r) =>
    el("span", { title: r.meaning }, el("b", { text: r.label }), ` ${r.total}`)));
  const nodes = shown.map(({ item, ring }) => ({ id: item.id, label: item.title, kind: ring.label,
    aria: `${item.title}. ${ring.label} orbit${item.tone === "urgent" ? ", overdue" : ""}. ${item.line || ""}`.trim(),
    alert: item.tone === "urgent", review: item.kind === "review" }));
  if (!live.stage.dataset.gl) startCore(t);
  stage.dataset.urgentCore = t.orbit.center && t.orbit.center.tone === "urgent" ? "true" : "false";
  if (isOpen("details")) closeOverlay("details", { restore: false });   // its item may have changed
  if (live.core) {
    live.core.select(null, true);
    live.core.setNodes(nodes);
    corePresence(p);
  } else {
    live.fallbackSelected = null;
    stage.dataset.nodes = nodes.map((n) => n.id).join(" ");
    stage.dataset.urgent = nodes.filter((n) => n.alert).map((n) => n.id).join(" ");
    live.fallbackItems.replaceChildren(...nodes.map((n) => el("button", { type: "button",
      class: "node-label" + (n.alert ? " is-alert" : "") + (n.review ? " is-review" : ""), "data-node": n.id,
      "aria-label": n.aria, "aria-pressed": "false", onclick: () => coreSelect(live.fallbackSelected === n.id ? null : n.id) },
      el("span", { class: "dot" }), el("span", { class: "text", text: n.label }))));
    corePresence(p);
  }
  applyMotion();
  return stage;
}

/* The caption, the canvas's name and its description follow what the core shows. */
function coreChanged(i) {
  const p = live.presence;
  if (!p) return;
  let word = p.label, line = p.sentence;
  if (i.held) { word = "Speech paused"; line = "The answer is on hold. Resume or stop it on its card."; }
  else if (VOICE_LINES[i.visual]) { word = stateWord(i.visual); line = VOICE_LINES[i.visual]; }
  else if (i.visual === "paused" && i.presence !== "paused") { word = "Paused"; line = "The voice session is paused. Nothing moves."; }
  else if (i.outcome && OUTCOME_LINES[i.outcome]) line = OUTCOME_LINES[i.outcome];
  live.word.textContent = word;
  showActivity(i);
  live.line.textContent = line;
  live.canvas.setAttribute("aria-label", `Kaguya's core: ${word}. ${line}`);
  live.stage.setAttribute("aria-label", `Kaguya's core: ${word}`);
  motionSwitch(i.visual);
  live.description.textContent =
    `${live.summary} ${i.still || i.held ? "The core is still." : "The core turns slowly."} It shows Kaguya's state; it reads nothing and acts on nothing.`;
}

function applyMotion() {
  if (!live.stage) return;
  if (live.core) live.core.setStill(stillWanted());   // calls coreChanged, which shows the switch
  else motionSwitch("paused");
}

/* The motion switch says what holds the core still: Reduce Motion, Paused, or the switch. */
function motionSwitch(visual) {
  const reduced = REDUCED.matches, still = stillWanted();
  live.stage.dataset.motionSetting = reduced ? "reduced" : live.motionOff ? "off" : "on";
  live.motion.disabled = reduced || !live.core || visual === "paused";
  live.motion.textContent = !live.core ? "Motion: Off (no WebGL2)" : reduced ? "Motion: Off (Reduce Motion)"
    : visual === "paused" ? "Motion: Still (Paused)" : still ? "Motion: Off" : "Motion: On";
  live.motion.setAttribute("aria-pressed", String(!still && visual !== "paused" && !!live.core));
}

function coreSelected() { return live.core ? live.core.info().selected : live.fallbackSelected; }
function coreSelect(id) {
  if (live.core) return live.core.select(id);
  const was = live.fallbackSelected;
  live.fallbackSelected = live.items.has(id) ? id : null;
  live.stage.dataset.selected = live.fallbackSelected || "";
  live.fallbackItems.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.node === live.fallbackSelected)));
  if (was !== live.fallbackSelected && live.select) live.select(live.fallbackSelected, was);
}
function coreLabel(id) {
  if (live.core) return live.core.label(id);
  return live.fallbackItems && live.fallbackItems.querySelector(`[data-node="${CSS.escape(id)}"]`);
}

/* Selecting an item on the core opens it in the details overlay; returning to orbit closes the
   overlay and gives focus back to the item's label. The core's state is never touched. */
function coreSelectChanged(id, was) {
  const shown = live.items.get(id);
  const box = document.getElementById("focus");
  if (shown) {
    box.replaceChildren(...selectionCard(shown.item, shown.ring));
    box.dataset.mode = "selected";
    openOverlay("details", { focus: false, opener: coreLabel(id) });
    const back = box.querySelector(".return"); if (back) back.focus({ preventScroll: true });
  } else {
    box.dataset.mode = "default";
    closeOverlay("details", { restore: false });
    box.replaceChildren();
    const label = was && coreLabel(was); if (label) label.focus({ preventScroll: true });
  }
}

/* --- overlays -----------------------------------------------------------------------
 * Six overlays above the core, each opened on purpose: the views (left), the chosen view,
 * the selected item and privacy (right, one at a time; the selected item returns to what it
 * covered), Ask (bottom) and the
 * answer card (over the core, above Ask). None is modal: the core stays interactive beside them. Escape
 * closes the last one opened (after first returning a selected item to its orbit), and focus
 * goes back to what opened it. A closed overlay is inert: no focus, no clicks, not read out. */

const OVERLAYS = { rail: "left", sheet: "right", details: "right", panel: "right", ask: "bottom", card: "card" };
const OVERLAY_NAMES = { rail: "Views", sheet: "View", details: "Selected item", panel: "Privacy and Secretary Mode", ask: "Ask", card: "Answer" };
const overlay = { order: [], openers: {}, behind: null };

function isOpen(id) { return document.getElementById(id).dataset.open === "true"; }
function announce(text) { document.getElementById("announce").textContent = text; }

function setOpen(id, open) {
  const node = document.getElementById(id);
  node.dataset.open = String(open);
  node.inert = !open;
  overlay.order = overlay.order.filter((x) => x !== id).concat(open ? [id] : []);
  document.querySelectorAll(`.opener[data-overlay="${id}"]`).forEach((b) => b.setAttribute("aria-expanded", String(open)));
  const side = (s) => String(Object.keys(OVERLAYS).some((x) => OVERLAYS[x] === s && document.getElementById(x).dataset.open === "true"));
  Object.assign(document.body.dataset, { left: side("left"), right: side("right"), bottom: side("bottom"), card: side("card") });
  overlay.order.forEach((x, i) => { document.getElementById(x).style.zIndex = String(30 + i); });   // the last opened on top
  dockLayout();
}

/* The heights the card and the bottom sheets leave free: the voice controls and, for the
   card, the typed Ask under it. Measured only when one of them changes. */
function dockLayout() {
  const set = (name, px) => document.body.style.setProperty(name, `${px}px`);
  set("--mic-h", document.getElementById("voice-controls").offsetHeight);
  set("--ask-h", isOpen("ask") ? document.getElementById("ask").offsetHeight + 10 : 0);
}

function overlayName(id) {
  if (id !== "sheet") return OVERLAY_NAMES[id];
  const button = document.querySelector(`.rail [data-view="${current}"]`);
  return `${button ? button.firstChild.textContent.trim() : "This"} view`;
}

function focusInto(id) {
  const node = document.getElementById(id);
  const first = id === "sheet" ? document.getElementById("title")
    : id === "ask" ? document.getElementById("ask-input")
    : id === "rail" ? node.querySelector('[aria-current="page"]') || node.querySelector("[data-view]")
    : node.querySelector("h2, button");
  if (first) { if (first.tagName === "H2" && !first.hasAttribute("tabindex")) first.tabIndex = -1; first.focus({ preventScroll: true }); }
}

function openOverlay(id, opts = {}) {
  if (!isOpen(id)) {
    if (OVERLAYS[id] === "right") {
      for (const other of Object.keys(OVERLAYS)) {
        if (other === id || OVERLAYS[other] !== "right" || !isOpen(other)) continue;
        if (id === "details" && other !== "details") overlay.behind = other;
        setOpen(other, false);
      }
    }
    const from = opts.opener || document.activeElement;
    overlay.openers[id] = from && from !== document.body ? from : null;
    setOpen(id, true);
    if (id !== "card") announce(`${overlayName(id)} opened.`);   // the answer announces itself
    if (id === "ask") voiceStatus();
  }
  if (opts.focus !== false) focusInto(id);
}

function closeOverlay(id, opts = {}) {
  if (!isOpen(id)) return;
  const inside = document.getElementById(id).contains(document.activeElement);
  setOpen(id, false);
  if (id === "card") cardClosed();
  if (id === "sheet" && location.hash) history.replaceState({}, "", "/");
  if (id === "details" && overlay.behind) { const back = overlay.behind; overlay.behind = null; setOpen(back, true); }
  else if (id !== "details") overlay.behind = null;
  announce(`${overlayName(id)} closed.`);
  if (opts.restore === false || !inside && opts.restore !== true) return;
  const back = overlay.openers[id];
  if (back && document.contains(back) && !back.closest("[inert]")) back.focus({ preventScroll: true });
  else if (live.canvas && !live.canvas.classList.contains("hidden")) live.canvas.focus({ preventScroll: true });
  else document.getElementById("main").focus({ preventScroll: true });
}

function setupOverlays() {
  for (const id of Object.keys(OVERLAYS)) setOpen(id, false);
  document.querySelectorAll(".opener").forEach((b) => b.addEventListener("click", () => {
    const id = b.dataset.overlay;
    const asked = modeConfirmOpen() && modeNode("mode-confirm").contains(b);
    if (asked) cancelModeConfirm();            // reading about privacy answers nothing
    if (isOpen(id) && !asked) closeOverlay(id, { restore: true });
    else openOverlay(id, { opener: asked ? modeNode("mode-toggle") : b });
  }));
  document.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () =>
    closeOverlay(b.dataset.close, { restore: true })));
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (modeConfirmOpen()) { event.preventDefault(); cancelModeConfirm(); return; }   // first: nothing sent
    if (coreSelected()) { event.preventDefault(); coreSelect(null); return; }
    const top = overlay.order[overlay.order.length - 1];
    if (top) { event.preventDefault(); closeOverlay(top, { restore: true }); }
  });
}

const NARROW = window.matchMedia("(max-width: 720px)");

/* --- Today ------------------------------------------------------------------------- */

function greeting() {
  const h = new Date().getHours();
  return h < 5 ? "Good night." : h < 12 ? "Good morning." : h < 18 ? "Good afternoon." : "Good evening.";
}

function defaultFocus(t) {
  const out = [];
  if (t.primary) {
    const p = t.primary;
    const tag = p.overdue ? "overdue" : (p.band === "critical" ? "urgent" : null);
    out.push(el("div", { class: "focus-label" }, el("span", { class: "eyebrow", text: "Focus for today" }),
      tag ? el("span", { class: "tag urgent", text: tag }) : null),
      el("h2", { class: "focus-title", "data-node": p.id, text: p.title }),
      el("div", { class: "focus-line", text: p.line }),
      disclosure(p));
    if (t.suggestions.length) {
      const steps = el("ol", { class: "steps", "aria-label": "Next steps" });
      for (const s of t.suggestions) {
        const item = Object.assign({}, s, s.kind === "review" ? { target: "view:review" } : {});
        steps.append(el("li", { "data-node": s.kind === "commitment" ? s.id : "review" }, el("div", {},
          el("div", { class: "title", text: s.title }),
          el("div", { class: "line", text: s.line }),
          disclosure(item))));
      }
      out.push(steps);
    }
  } else {
    const e = t.empty_state;
    out.push(el("span", { class: "eyebrow", text: "Focus for today" }),
      el("h2", { class: "empty-head", text: e.headline }),
      el("p", { class: "empty-text", text: e.sentence }),
      el("p", { class: "next-step" }, el("span", { class: "eyebrow", text: "Next useful step" }),
        el("span", { text: e.next_step })));
    if (e.command) out.push(el("p", {}, el("span", { class: "quote", text: e.command })));
    out.push(el("div", { class: "controls" }, e.actions.map((a) =>
      el("button", { class: "ghost", type: "button", text: a.label, onclick: target(a.target) }))));
  }
  return out;
}

function selectionCard(item, ring) {
  const isReview = item.kind === "review";
  const data = isReview ? { kind: "review", id: item.id, why: [item.line], target: "view:review" }
    : { kind: "commitment", id: item.id, why: item.line ? [item.line] : [] };
  return [
    el("div", { class: "focus-label" }, el("span", { class: "eyebrow", text: `${ring.label} orbit · selected` }),
      item.tone === "urgent" ? el("span", { class: "tag urgent", text: "overdue" }) : null),
    el("h2", { class: "focus-title", text: item.title }),
    item.group ? el("div", { class: "focus-line", text: `Part of ${item.group}` }) : null,
    disclosure(data),
    el("div", { class: "controls" }, el("button", { class: "ghost return", type: "button",
      text: "Return to orbit", onclick: () => coreSelect(null) })),
    el("p", { class: "hint", text: "Esc also returns." }),
  ].filter(Boolean);
}

function contextBlocks(t) {
  const r = t.review;
  const quiet = !t.urgent.total && !t.upcoming.total && !t.waiting.total && !t.deferred_due.total && !r.pending;
  if (quiet) {          // one calm line instead of a run of empty sections
    return [el("p", { class: "quiet-line", role: "note" },
      el("span", { class: "dot", "aria-hidden": "true" }),
      "Nothing is overdue, upcoming, waiting or awaiting review.")];
  }
  const urgency = el("section", { class: "surface", "aria-label": "Urgent and upcoming" },
    heading("Urgent and upcoming", t.urgent.total + t.upcoming.total));
  const items = t.urgent.items.concat(t.upcoming.items);
  if (items.length) {
    urgency.append(el("div", {}, items.map((c) => card(c, { dot: true }))));
    const more = t.urgent.more + t.upcoming.more;
    if (more) urgency.append(el("button", { class: "ghost more", type: "button", text: `${more} more in Commitments`,
      onclick: () => show("commitments", { focus: true }) }));
  } else urgency.append(emptyLine(t.urgent.empty));
  if (t.waiting.total) urgency.append(el("div", { class: "block" }, heading("Waiting or blocked", t.waiting.total),
    el("div", {}, t.waiting.items.map((c) => card(c)))));
  if (t.deferred_due.total) urgency.append(el("div", { class: "block" }, heading("Deferred: time to revisit", t.deferred_due.total),
    el("div", {}, t.deferred_due.items.map((c) => card(c)))));

  const review = el("section", { class: "surface discoveries" + (t.status.presence.state === "review" ? " emphasis" : ""),
    "aria-label": "Pending discoveries", "data-node": r.pending ? "review" : null }, heading("Pending discoveries"));
  if (!r.pending) review.append(el("p", { class: "lead", text: r.empty }));
  else review.append(el("div", { class: "review-figure" }, el("span", { class: "big", text: String(r.pending) }),
    el("span", { text: r.pending === 1 ? "suggestion awaits you" : "suggestions await you" })),
    el("ul", { class: "review-parts" },
      r.candidates ? el("li", { text: `${r.candidates} proposed commitment${r.candidates === 1 ? "" : "s"}` }) : null,
      r.closures ? el("li", { text: `${r.closures} proposed closure${r.closures === 1 ? "" : "s"}` }) : null,
      r.facts ? el("li", { text: `${r.facts} proposed fact${r.facts === 1 ? "" : "s"}` }) : null,
      r.files ? el("li", { text: `${r.files} file${r.files === 1 ? "" : "s"} to approve` }) : null),
    el("button", { class: "primary", type: "button", text: "Open Review Queue", onclick: () => show("review", { focus: true }) }));
  return [el("div", { class: "split" }, urgency, review)];
}

function stateBlock(t) {
  if (t.projects.total) {
    const box = el("section", { class: "block", "aria-label": "Project state" }, heading("Projects", t.projects.total),
      el("div", { class: "tiles" }, t.projects.items.map((p) => card(p, { tile: true, showNext: true }))));
    if (t.projects.more) box.append(el("button", { class: "ghost more", type: "button",
      text: `${t.projects.more} more in Projects`, onclick: () => show("projects", { focus: true }) }));
    return box;
  }
  const box = el("section", { class: "block", "aria-label": "Source state" }, heading("Approved sources", t.sources.total));
  if (!t.sources.total) return box;
  box.append(el("div", { class: "tiles" }, t.sources.items.map((s) => card(s, { tile: true }))),
    el("p", { class: "note", text: "No projects yet. Group sources into a project in the terminal: kaguya project add NAME --source SOURCE" }));
  return box;
}

/* Hovering a card lights its item on the core, if it orbits there: the same item, two views. */
function linkCardsToCore(container) {
  const nodeOf = (event) => {
    const host = event.target.closest && event.target.closest("[data-node]");
    return host && !host.classList.contains("node") ? host.dataset.node : null;
  };
  container.addEventListener("mouseover", (event) => { const id = nodeOf(event); if (id && live.core) live.core.hover(id); });
  container.addEventListener("mouseout", (event) => { if (nodeOf(event) && live.core) live.core.hover(null); });
  container.addEventListener("focusin", (event) => { const id = nodeOf(event); if (id && live.core) live.core.hover(id); });
  container.addEventListener("focusout", (event) => { if (nodeOf(event) && live.core) live.core.hover(null); });
}

/* --- command-center workflows (Milestone 12) -----------------------------------------
 * Every list, reason, count and verdict below comes from the server. The page only lays
 * it out, asks for the owner's confirmation and sends it back with the prepared id. */

function projectState(d) {
  const box = el("div", {});
  box.append(el("h4", { text: "State (derived on request, never stored)" }));
  const list = el("dl", {});
  for (const [name, f] of Object.entries(d.state)) {
    const value = Array.isArray(f.value) ? (f.value.length ? f.value.join("; ") : "none") :
      (f.value && typeof f.value === "object" ? JSON.stringify(f.value) : String(f.value));
    list.append(el("dt", { text: name.replaceAll("_", " ") }),
      el("dd", {}, value, f.reasons && f.reasons.length ? el("span", { class: "faint", text: ` · ${f.reasons[0]}` }) : null,
        f.evidence && f.evidence.length ? el("span", { class: "evidence", text: ` [${f.evidence.join(", ")}]` }) : null));
  }
  box.append(list);
  if (d.status_history && d.status_history.length) {
    box.append(el("h4", { text: "Status history" }), el("ol", {}, d.status_history.map((h) =>
      el("li", { text: `${h.role}: ${h.text} [${h.ref}]` }))));
  }
  return box;
}

function approveFolder(spec) {
  const box = el("section", { class: "surface approve", "aria-label": "Approve a folder" });
  const open = el("button", { class: "ghost", type: "button", "aria-expanded": "false", text: "Approve a folder" });
  const area = el("div", { class: "hidden" });
  open.addEventListener("click", () => {
    const opening = area.classList.contains("hidden");
    area.classList.toggle("hidden", !opening);
    open.setAttribute("aria-expanded", String(opening));
    if (opening) area.replaceChildren(folderForm(spec));
    const first = area.querySelector("input"); if (opening && first) first.focus();
  });
  box.append(heading("Approve a folder"), el("p", { class: "note", text: spec.sentence }), open, area);
  return box;
}

function folderForm(spec) {
  const form = el("form", { class: "form" });
  const fields = {};
  for (const input of spec.inputs) {
    const id = `folder-${input.name}`;
    form.append(el("label", { for: id, text: input.label + (input.required ? " *" : "") }));
    fields[input.name] = el("input", { id, type: "text", autocomplete: "off", spellcheck: "false" });
    form.append(fields[input.name]);
  }
  const buttons = el("div", { class: "buttons" }, el("button", { class: "primary", type: "submit", text: "Continue" }));
  const message = el("p", { class: "message", role: "status" });
  form.append(buttons, message);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const path = fields.path.value;
    const inputs = { exclusions: fields.exclusions ? fields.exclusions.value : "" };
    const first = await api("/api/action", { kind: "folder", id: path, action: "approve", inputs });
    if (first.error) { message.className = "message error"; message.textContent = first.error; return; }
    const ask = first.needs_confirmation;
    Object.values(fields).forEach((f) => { f.disabled = true; });
    const sc = ask.scope;
    const scope = el("dl", { class: "facts scope" },
      el("dt", { text: "Folder" }), el("dd", { text: sc.folder }),
      el("dt", { text: "Approving reads" }), el("dd", { text: sc.approval_reads }),
      el("dt", { text: "A refresh will read" }), el("dd", { text: sc.will_read }),
      el("dt", { text: "Never read" }), el("dd", { text: sc.will_not_read }));
    buttons.replaceWith(el("div", {}, scope, confirmBox(ask, {
      send: (answer) => api("/api/action", { kind: "folder", id: path, action: "approve", inputs,
        action_id: ask.action_id, confirm: answer }),
      done: () => setTimeout(() => show("sources"), 900),
    })));
  });
  return form;
}

/* Focus a node once it is in the document (it may be built before it is attached). */
function focusSoon(node) { setTimeout(() => { if (document.contains(node)) node.focus(); }, 0); }

/* A supervised refresh: one stage at a time, each previewed (the core's dry run) and
   saved only when confirmed. Skip moves on without saving. */
function refreshPanel(source) {
  const r = source.refresh;
  const panel = el("section", { class: "refresh", "aria-label": `Refresh ${source.title}` });
  const stages = el("ol", { class: "stages" }, r.stages.map((st) =>
    el("li", { "data-stage": st.stage }, el("span", { class: "stage-name", text: st.label }))));
  const body = el("div", { class: "stage-body" });
  panel.append(heading(`Supervised refresh of ${source.title}`), stages, body);
  const saved = [];

  const mark = (stage) => stages.querySelectorAll("li").forEach((li) => {
    if (li.dataset.stage === stage) li.setAttribute("aria-current", "step");
    else li.removeAttribute("aria-current");
  });

  const finish = () => {
    mark(null);
    const title = el("h4", { tabindex: "-1", text: "Refresh finished" });
    body.replaceChildren(title, el("p", { text: saved.length ? `Saved: ${saved.join("; ")}.` : "Nothing was saved." }),
      el("p", { class: "note", text: "Review queued items in the Review Queue; nothing becomes a commitment or a fact until you approve it there." }),
      el("div", { class: "controls" }, el("button", { class: "ghost", type: "button", text: "Open Review Queue", onclick: () => show("review", { focus: true }) })));
    focusSoon(title);
  };

  const stageView = (index) => {
    if (index >= r.stages.length) return finish();
    const st = r.stages[index];
    mark(st.stage);
    const title = el("h4", { tabindex: "-1", text: st.label });
    const message = el("p", { class: "message", role: "status" });
    const previewButton = el("button", { class: "primary", type: "button", text: "Preview" });
    const skip = el("button", { class: "ghost", type: "button", text: "Skip", onclick: () => stageView(index + 1) });
    body.replaceChildren(title, el("p", { class: "note", text: st.reads }), el("p", { class: "note", text: `Confirming: ${st.saves}` }),
      el("div", { class: "controls" }, previewButton, skip), message);
    focusSoon(title);
    previewButton.addEventListener("click", async () => {
      previewButton.disabled = true;
      message.className = "message"; message.textContent = "Previewing…";
      try {
        const out = await api("/api/refresh", { source: source.id, stage: st.stage });
        if (out.error) { message.className = "message error"; message.textContent = out.error; previewButton.disabled = false; return; }
        message.textContent = "";
        const pv = out.preview;
        const next = el("button", { class: "ghost", type: "button", text: "Next stage", onclick: () => stageView(index + 1) });
        body.replaceChildren(title, stagePreview(pv));
        if (!out.needs_confirmation) {
          body.append(el("p", { class: "lead", text: "Nothing to save for this stage." }), el("div", { class: "controls" }, next));
        } else {
          body.append(confirmBox(out.needs_confirmation, {
            cancelLabel: "Skip",
            send: (answer) => api("/api/action", { kind: "refresh", id: source.id, action: st.stage,
              inputs: out.needs_confirmation.inputs, action_id: out.needs_confirmation.action_id, confirm: answer }),
            done: (result) => { saved.push(result.message); body.append(el("div", { class: "controls" }, next)); next.focus(); },
            cancelled: () => { body.append(el("div", { class: "controls" }, next)); next.focus(); },
          }));
        }
        focusSoon(title);
      } catch (error) { message.className = "message error"; message.textContent = error.message; previewButton.disabled = false; }
    });
  };
  stageView(0);
  return panel;
}

function stagePreview(pv) {
  const box = el("div", { class: "stage-preview" });
  box.append(el("p", { class: "note", text: `Dry run: nothing was saved. ${pv.reads}` }));
  const list = (items, text) => items && items.length ? limited(items, (x) => el("div", { class: "row-line", text: text(x) }), "", "") : null;
  if (pv.stage === "index") {
    const c = pv.changes;
    box.append(el("p", { class: "lead", text: `${pv.files_total} files (${pv.size_total}); ${pv.excluded_total} excluded; ${pv.withheld.length} withheld.` }),
      el("p", { text: `Since the last index: added ${c.added}, modified ${c.modified}, removed ${c.removed}, unchanged ${c.unchanged}.` }));
    box.append(list(pv.files, (f) => `${f.status} · ${f.path} · ${f.size}`));
    if (pv.withheld.length) box.append(el("h4", { text: "Withheld (scanned, not indexed)" }), list(pv.withheld, (w) => `${w.path} [${w.reason}]`));
    if (pv.excluded.length) box.append(el("h4", { text: "Excluded (not read)" }), list(pv.excluded, (w) => `${w.path} [${w.reason}]`));
  } else if (pv.stage === "files") {
    box.append(el("p", { class: "lead", text: `${pv.total} file item(s) await approval.` }), list(pv.items, (i) => `${i.short_id} · ${i.change} · ${i.path}`));
  } else if (pv.stage === "candidates") {
    box.append(el("p", { class: "lead", text: `${pv.total} new candidate(s) from ${pv.read} file(s); ${pv.duplicates} already known.` }),
      list(pv.items, (i) => `${i.path}:${i.line} · ${i.title} · rule ${i.rule} · confidence ${i.confidence}` +
        (i.next_action ? ` · next: ${i.next_action}` : " · needs a next action")));
  } else if (pv.stage === "facts") {
    box.append(el("p", { class: "lead", text: `${pv.total} new fact proposal(s) from ${pv.read} file(s).` }),
      list(pv.items, (i) => `${i.path}:${i.line} · ${i.category} · ${i.text} · confidence ${i.confidence}`));
  } else {
    box.append(el("p", { class: "lead", text: pv.note || `${pv.total} closure suggestion(s) for ${pv.checked} live commitment(s).` }),
      list(pv.items, (i) => `${i.commitment} · ${i.kind}: ${i.title} · ${i.explanation} · ${i.where}`));
  }
  return box;
}

function initiativeDetail(i) {
  return el("div", {},
    el("h4", { text: "Evidence" }), i.evidence.length ? el("ol", {}, i.evidence.map((e) => el("li", { text: e }))) : emptyLine("No evidence references."),
    i.note ? el("p", { class: "note", text: i.note }) : null,
    i.next_action ? el("p", { class: "note", text: `Suggested next step: ${i.next_action}` }) : null,
    actionsBlock("initiative", i.id, i.actions));
}

function runnableDetail(a) {
  const box = el("div", {});
  const preview = el("button", { class: "ghost", type: "button", text: "Preview" });
  const area = el("div", {});
  preview.addEventListener("click", async () => {
    const out = await api("/api/action", { kind: "action", id: a.id });
    if (!out.needs_confirmation) { area.replaceChildren(el("p", { class: "message error", text: out.error || "Not available." })); return; }
    const ask = out.needs_confirmation;
    area.replaceChildren(confirmBox(ask, {
      send: (answer) => api("/api/action", { kind: "action", id: a.id, action_id: ask.action_id, confirm: answer, inputs: ask.inputs }),
      done: () => setTimeout(() => show("actions"), 900),
    }));
  });
  box.append(el("div", { class: "controls" }, preview), area);
  return box;
}

/* --- views ------------------------------------------------------------------------ */

const VIEWS = {
  async today() {
    const t = await feedCore();
    const date = new Date(t.date + "T12:00:00").toLocaleDateString(undefined,
      { weekday: "long", day: "numeric", month: "long" });
    // Today's focus and next steps, in the server's words; the core shows the same items.
    const focus = el("section", { class: "today-focus", "data-state": t.status.presence.state, "aria-label": "Focus for today" },
      defaultFocus(t));
    const nodes = [focus, ...contextBlocks(t), stateBlock(t)];
    return { eyebrow: `Today · ${date}`, title: greeting(), nodes, after: (view) => linkCardsToCore(view) };
  },

  async projects() {
    const p = await api("/api/view/projects");
    return { title: "Projects", nodes: [limited(p.items, (x) => card(x, { tile: true, showNext: true,
      }), p.empty, "tiles wide")] };
  },

  async commitments() {
    const c = await api("/api/view/commitments");
    return { title: "Commitments", nodes: [limited(c.items, (x) => card(x, { showNext: true, dot: true }), c.empty, "rows"),
      el("p", { class: "note", text: `${c.note} ${c.completed} completed.` })] };
  },

  async review() {
    const r = await api("/api/view/review");
    const render = (x) => card(Object.assign({}, x, { line: `${x.source} · ${x.line}` }), { tile: true,
      extra: x.confidence !== null && x.confidence !== undefined
        ? el("div", { class: "line", text: `Confidence: ${x.confidence}` }) : null });
    const listBox = el("div", {}, limited(r.items, render, r.empty, "tiles wide"));
    const filters = el("div", { class: "controls filters", role: "group", "aria-label": "Show" });
    const choose = (kind, button) => {
      filters.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
      listBox.replaceChildren(limited(kind ? r.items.filter((x) => x.item_kind === kind) : r.items, render, r.empty, "tiles wide"));
    };
    if ((r.groups || []).length > 1) {
      const all = el("button", { class: "ghost", type: "button", "aria-pressed": "true", text: `All ${r.total}` });
      all.addEventListener("click", () => choose(null, all));
      filters.append(all);
      for (const g of r.groups) {
        const b = el("button", { class: "ghost", type: "button", "aria-pressed": "false", text: `${g.label} ${g.total}` });
        b.addEventListener("click", () => choose(g.kind, b));
        filters.append(b);
      }
    }
    return { title: "Review Queue", nodes: [filters.childNodes.length ? filters : null, listBox,
      el("p", { class: "note", text: "Open Details to inspect the evidence and approve, reject or defer. Nothing is accepted until you confirm." })].filter(Boolean) };
  },

  async initiatives() {
    const v = await api("/api/view/initiatives");
    const nodes = [];
    if (v.observed_note) nodes.push(el("p", { class: "note", role: "note", text: v.observed_note }));
    if (!v.total) nodes.push(el("div", { class: "empty-card" }, el("p", { class: "lead", text: v.empty })));
    for (const sec of v.sections) {
      if (!sec.total) continue;
      const box = el("section", { class: "block", "aria-label": sec.label }, heading(sec.label, sec.total),
        el("p", { class: "note", text: sec.description }));
      box.append(el("div", {}, sec.items.map((i) => card(i, { local: initiativeDetail, localLabel: "Details" }))));
      if (sec.more) box.append(el("p", { class: "note", text: `${sec.more} more` }));
      nodes.push(box);
    }
    nodes.push(el("p", { class: "note", text: `${v.delivery_note}. Acknowledging, snoozing or dismissing changes only the reminder, never your records.` }));
    return { title: "Initiatives", nodes };
  },

  async actions() {
    const v = await api("/api/view/actions");
    const tiers = el("section", { class: "block", "aria-label": "Permission tiers" }, heading("Permission tiers"),
      el("dl", { class: "facts" }, v.tiers.flatMap((t) => [el("dt", { text: `Tier ${t.tier}` }),
        el("dd", {}, el("span", { class: "tag" + (t.on ? "" : " off"), text: t.on ? "on" : "off" }), ` ${t.name}`)])),
      el("p", { class: "note", text: v.note }));
    const runnable = el("section", { class: "block", "aria-label": "Actions you can run here" }, heading("Run an action", v.runnable.length),
      v.runnable.length ? el("div", {}, v.runnable.map((a) => card(Object.assign({}, a, { kind: "action" }),
        { local: runnableDetail, localLabel: "Open" }))) : emptyLine(v.empty));
    const byTier = el("section", { class: "block", "aria-label": "Every action type" }, heading("Every action type"));
    const all = el("div", { class: "hidden" }, limited(v.catalogue, (a) => el("article", { class: "card" },
      el("div", { class: "row" }, el("div", { class: "title", text: a.name }),
        el("div", { class: "meta" }, el("span", { class: "tag" + (a.allowed ? "" : " off"), text: a.allowed ? "allowed" : "refused" }),
          el("span", { class: "tag", text: `tier ${a.tier}` }))),
      el("div", { class: "line", text: a.why })), "", "rows"));
    const toggle = el("button", { class: "ghost", type: "button", "aria-expanded": "false", text: `Show all ${v.catalogue.length}` });
    toggle.addEventListener("click", () => { const opening = all.classList.contains("hidden");
      all.classList.toggle("hidden", !opening); toggle.setAttribute("aria-expanded", String(opening)); });
    byTier.append(el("p", { class: "note", text: "Why each action is allowed or refused right now." }), toggle, all);
    return { title: "Actions", nodes: [runnable, tiers, byTier] };
  },

  async sources() {
    const s = await api("/api/view/sources");
    const area = el("div", {});
    const render = (x) => {
      const extra = el("div", { class: "controls" });
      if (x.refresh.available) {
        extra.append(el("button", { class: "primary", type: "button", text: "Refresh",
          onclick: () => { area.replaceChildren(refreshPanel(x)); area.scrollIntoView({ block: "nearest" }); } }));
      } else {
        extra.append(el("span", { class: "note", text: `Refresh unavailable: ${x.refresh.unavailable_because}.` }));
      }
      return card(Object.assign({}, x, { line: `${x.line} · ${x.privacy}` }), { tile: true, extra });
    };
    const gone = s.revoked.length ? [el("div", { class: "gone" }, heading("No longer approved", s.revoked.length),
      limited(s.revoked, (x) => card(x, { tile: true }), "", "tiles wide"))] : [];
    return { title: "Sources", nodes: [limited(s.items, render, s.empty, "tiles wide"), area, ...gone, approveFolder(s.approve),
      el("p", { class: "note", text: "This window never reads files. A refresh reads only the approved folder, with Secretary Mode on, one confirmed stage at a time; the terminal (kaguya refresh PATH) does the same." })] };
  },

  async activity() {
    const a = await api("/api/view/activity");
    const nodes = [];
    if (!a.total) nodes.push(el("div", { class: "empty-card" }, el("p", { class: "lead", text: a.empty })));
    const grid = el("div", { class: "tiles wide" });
    for (const cat of a.categories) {
      const box = el("section", { class: "tile category", "aria-label": cat.label },
        heading(cat.label, cat.total), el("p", { class: "note", text: cat.description }));
      if (!cat.total) box.append(emptyLine(cat.empty));
      else box.append(el("div", {}, cat.items.map((e) => card({ title: e.summary, line: e.ago,
        kind: "event", id: e.id }, { eventId: e.id }))));
      if (cat.more) box.append(el("p", { class: "note", text: `${cat.more} older` }));
      grid.append(box);
    }
    nodes.push(grid);
    return { title: "Activity", nodes };
  },
};

/* Today's data feeds the core whichever view is open: its state and today's items. */
async function feedCore() {
  const t = await api("/api/view/today");
  renderStatus(t.status);
  showCore(t);
  return t;
}

/* Load a view into the view overlay and open it (unless opts.open is false). */
async function show(name, opts = {}) {
  if (!VIEWS[name]) return;
  current = name;
  const open = opts.open !== false;
  if (open && location.hash.slice(1) !== name) history.replaceState({}, "", `/#${name}`);
  document.querySelectorAll(".rail button[data-view]").forEach((b) => {
    if (b.dataset.view === name) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  const view = document.getElementById("view");
  view.dataset.shown = "";            // set again once this view is on the page
  try {
    if (name !== "today") renderStatus(await api("/api/view/status"));
    const result = await VIEWS[name]();
    document.getElementById("title").textContent = result.title;
    document.getElementById("eyebrow").textContent = result.eyebrow || "";
    document.title = name === "today" ? "Kaguya" : `${result.title} · Kaguya`;
    view.classList.remove("entering");
    view.replaceChildren(...result.nodes);
    void view.offsetWidth;            // restart the view transition
    view.classList.add("entering");
    if (result.after) result.after(view);
    view.dataset.shown = name;
  } catch (error) {
    view.replaceChildren(el("p", { class: "message error", text: `Could not load: ${error.message}` }));
  }
  if (open) openOverlay("sheet", { focus: false, opener: opts.opener });
  if (open && opts.focus) document.getElementById("title").focus();
}

/* After a confirmed action: the same view again, open only if it was open. */
function refresh() { return show(current, { open: isOpen("sheet") }); }

/* Keyboard: arrows, Home and End move between views in the rail; Enter or Space opens.
   On a narrow window the views close once one is chosen, so the view has the room. */
function setupRail() {
  const buttons = Array.from(document.querySelectorAll(".rail button[data-view]"));
  buttons.forEach((b, i) => {
    b.addEventListener("click", () => {
      if (NARROW.matches) closeOverlay("rail", { restore: false });
      show(b.dataset.view, { focus: true, opener: b });
    });
    b.addEventListener("keydown", (event) => {
      const keys = { ArrowDown: i + 1, ArrowRight: i + 1, ArrowUp: i - 1, ArrowLeft: i - 1,
        Home: 0, End: buttons.length - 1 };
      if (!(event.key in keys)) return;
      event.preventDefault();
      buttons[(keys[event.key] + buttons.length) % buttons.length].focus();
    });
  });
}

/* The first screen is the core alone. A view named in the address opens over it. */
function start() {
  const named = location.hash.slice(1);
  if (named === "today") return show("today", { open: true });
  if (VIEWS[named] && named !== "today") return feedCore().catch(() => null).then(() => show(named));
  return show("today", { open: false });
}

setupOverlays();
setupModeControl();
setupVoice();
setupRail();
setupAsk();
window.addEventListener("hashchange", () => { const name = location.hash.slice(1); if (VIEWS[name]) show(name); });
start();
