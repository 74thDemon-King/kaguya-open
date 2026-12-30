# Interface architecture

> Kaguya absorbs complexity privately and presents the smallest useful view of it.

The desktop opens on a full-screen animated core, with a voice-first main screen and one answer card. The daily workflows run in overlays above the core, and every action goes through the one dispatcher.

## Decision

**A local web interface served by the Python standard library on the loopback address, opened in the owner's browser.** It lives in a separate package, `kaguya_desktop`, on top of the unchanged core.

```sh
python3 -m kaguya_desktop            # prints a private http://127.0.0.1:<port>/?t=<token> address
python3 -m kaguya_desktop --open     # and opens it in the default browser
```

### Options considered

| Option | Verdict |
| --- | --- |
| **Tkinter** (standard library) | Rejected. macOS system Python ships Tk 8.5, which Apple has deprecated; it renders unreliably on current macOS and cannot carry the calm, editorial typography the design needs. |
| **Local web UI** (`http.server` on 127.0.0.1, HTML/CSS/JS with no dependencies) | **Chosen.** Standard library only, runs on the stock Mac Python, full control over typography and layout, easy to test, and the same JSON endpoints serve the voice session and could later serve a native window. |
| **Native SwiftUI app** calling the CLI | Deferred. Needs Xcode and a second language, and would tempt duplicate logic. Possible later as a thin shell around the same endpoints. |
| **Electron or pywebview** | Rejected for now: third-party dependencies and a bundled browser engine. |

On macOS 14 or later, Safari's **File › Add to Dock** can turn the local address into a dock app with its own window. This is optional and needs no code.

## Layers

```text
 browser (kaguya_desktop/static: index.html, app.css, app.js)
      │   GET /api/view/<name>   GET /api/detail/<kind>/<id>
      │   POST /api/action       POST /api/ask           (token header required)
      │   POST /api/voice/<step>  (push to talk and spoken answers)
      │   POST /api/refresh  (one stage preview; reads only after Secretary Mode and permissions allow)
      ▼
 kaguya_desktop/server.py   HTTP only: routing, token and Host checks, JSON encoding
      ▼
 kaguya/views.py            read models for the eight views, the presence state and Today's
                            orbit (rings, groups, reasons), project state and empty-state
                            guidance (read-only)
 kaguya/actions.py          offered actions, forms and prompts → automation.run (the single
                            dispatcher) → core methods
 kaguya/ask.py              text requests → layered answers (typed and spoken alike)
      ▼
 existing core: briefing, priority, commitments, review, permissions, store, audit
```

- **`kaguya/views.py`** builds plain dictionaries from stored data, using `briefing_from_store`, `rank`, `ReviewQueue.list`, `SourcePolicy.sources`, snapshots and the audit log. It never writes stored data, never reads a source and never creates the data directory. (Reading the audit log takes the core's shared lock for a moment, which rewrites only the holder note in `.lock`.) Each view carries level 1 (what matters now) and level 2 (why). Level 3 (evidence, history, allowed actions) is served only by `detail()`, on request.
- **`kaguya/actions.py`** is the item protocol: it lists the actions an item offers (those whose registered action type in `automation.REGISTRY` applies to the item's state; commitment transitions come from the lifecycle `TRANSITIONS` table), with their input forms and confirmation prompts. It changes nothing itself. A first call without `confirm` writes nothing and returns the prompt and the `action_id` of what was shown. The confirmation carries that id to the bounded automation dispatcher (`automation.run`). The dispatcher refuses the action if the item changed in the meantime (stale), if its permission tier is off, or if its inputs are missing. It then runs the registered executor, which calls `CommitmentBook`, `ReviewQueue` or `SourcePolicy`, so every reason requirement, transition rule, provenance guard, refusal and core audit event is still the core's own, plus the dispatcher's `action.*` events and ledger record. Declining at the prompt cancels before the dispatcher, with nothing written. Secretary Mode switches are never refused by a tier, so pausing is always possible. The CLI's `item` command uses the same functions. See [ARCHITECTURE.md](ARCHITECTURE.md#mutation-paths).
- **`kaguya/ask.py`** turns a short text request into a layered response: answer, context, details and actions. It understands a fixed set of requests deterministically: focus today, where are we with a project, the status, decisions, blockers, milestones, plan or goals of a project, where something came from, explain a commitment, and open project context. Every statement drawn from an approved fact or commitment carries a compact `[path:line · approved DATE · fact|commitment ID]` reference, the response has an `evidence` list (which the browser ignores), raw source excerpts appear only in details, and absence of evidence is said plainly ([FACTS.md](FACTS.md)). It also answers current state, recent changes, next action, uncertainty and conflicts from the context layer ([INTELLIGENCE.md](INTELLIGENCE.md)); the window shows these only as Ask answers. If a request matches more than one thing, it asks one short clarifying question; if it matches nothing, it says what it can answer. The voice session transcribes speech and calls the same function.
- **`kaguya_desktop/server.py`** contains no business rules. It maps routes to those three modules and to the one voice session, and handles one API request at a time: the core's `FileLock` serialises processes, not threads, so the server's threads must not overlap.
- **`kaguya/projects.py`** (`ProjectBook`) holds owner-named projects with an optional stage. Projects are created and changed only with `kaguya project` in the terminal, and every change is audited.

These three core modules import no network module, so the core keeps its "never send data anywhere" test. Only `kaguya_desktop` opens a socket, and only a listening one: on 127.0.0.1, plus one private address when the owner starts the [phone view](PHONE.md).

## Layout: core first

Kaguya's animated core fills the window and is the first screen. Opening the window should feel like entering Kaguya's presence, not opening a dashboard. There are no columns, no permanent cards and no portrait. Everything else is an overlay above the core, opened on purpose and closed again.

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ Kaguya  Alert  [Paused] [Secretary Mode: Paused]   Motion  Views Ask         │  top bar
│                                                                              │
│                         the core (WebGL2), full window                       │
│                   state, breath, turn; up to 4 items orbit                   │
│                                                                              │
│ Now 1  Soon 2  Later 1        Kaguya · Alert                                 │
│                               1 commitment is overdue or critical.     [Mic] │
└──────────────────────────────────────────────────────────────────────────────┘

With overlays open (each one only when asked for):
┌──────────┬──────────────────────────────────┬─────────────────────────────┐
│ Views    │                                  │ the chosen view, or the     │
│ Today    │   the core, moved into the       │ selected item, or Privacy   │
│ Projects │   free space, still turning      │ and Secretary Mode          │
│ …        │   and still interactive          │ (one at a time)             │
│          │      ┌ Ask (bottom) ──────┐      │                             │
│          │      │ [Type to Kaguya ]  │      │                             │
│          │      └────────────────────┘ [Mic]│                             │
└──────────┴──────────────────────────────────┴─────────────────────────────┘
```

- **Top bar** (`<header id="topbar">`) holds:
  - the wordmark;
  - Kaguya's state in one word (`#presence-state`), a polite live region, so a state change is announced;
  - what Kaguya is doing, in one word (`#activity`: Idle, Listening, Thinking, Speaking, Confirming, Error, Paused). The core's own state report writes it, so it always matches the drawing. While Kaguya is paused it is kept for screen readers only, because the state word beside it already says Paused. It is not a live region: `#voice-state` announces each state, and the page announces "Kaguya is idle." when a voice state ends;
  - the "Secretary Mode paused" chip, whenever it is paused (hidden at 720 px and below, where the control beside it says the same);
  - the Secretary Mode control, **Secretary Mode: On** or **Secretary Mode: Paused**, always shown (see below);
  - the motion switch (**Motion: On/Off**, or why the core is still);
  - two openers: **Views** and **Ask**. Privacy has no button of its own here: it is in the Secretary Mode question (**Privacy and permissions**) and at the end of Views (**Privacy and Secretary Mode**). Each opener names the overlay it controls (`aria-controls`) and says whether it is open (`aria-expanded`).

  The bar is transparent where it has no control, so the core can still be dragged under it.

  **Secretary Mode from the top bar.** The control (`#mode-toggle`) changes the mode in one confirmation, without opening Privacy:

  ```text
  Secretary Mode: On     → Pause Secretary Mode?
                           Kaguya will stop reading approved sources until resumed.
                           [Confirm Pause] [Cancel]
  Secretary Mode: Paused → Resume Secretary Mode?
                           Kaguya may read approved sources again, but only when you start a refresh.
                           [Confirm Resume] [Cancel]
  ```

  - Pressing it prepares the change: it calls `POST /api/action` with `kind: "system"` and the action the server lists for the current state (`secretary_off` or `secretary_on`), which writes nothing and returns the prepared action id. The inline confirmation (`#mode-confirm`, a non-modal `role="dialog"` named by its question and described by its sentence) then opens beneath the control, with focus on Confirm.
  - **Confirm** sends that prepared id back with `confirm: "yes"`. The dispatcher checks the tier, carries out the change and audits it (`secretary_mode.off` or `secretary_mode.on`), exactly as from the Privacy overlay. Then focus returns to the control, and the new state is shown and announced.
  - **Privacy and permissions**, below the question, closes it and opens the Privacy overlay. It sends nothing.
  - **Cancel**, Escape, pressing the control again and a click elsewhere send nothing and leave the mode as it was ("Cancelled. Secretary Mode is still On; nothing changed."). Escape closes the confirmation before any overlay.
  - If the server refuses the preparation (a permission tier turned off, for example), the reason is shown and only Cancel is offered.
  - The opening question is announced through `#announce`. At 720 px and below, the confirmation spans the window under the bar. It has no animation or transition.

  The Privacy overlay keeps the explanation (what On and Paused mean). Its **Pause Secretary Mode** or **Resume Secretary Mode** button (`#mode-panel-button`) opens this same inline confirmation, with focus returning to that button afterwards. The old Privacy flow (an action button, then **Continue**, then **Confirm**) is gone, so there is one Secretary Mode path in the page and one dispatcher action behind it. Pausing still blocks every source read until the owner resumes.
- **The presence surface** (`<main id="main">`, which holds only `#stage`) is the core's figure, the full size of the window. The caption at the bottom gives "Kaguya · <state>", the server's sentence. How to turn the core is not shown there: it is a description for assistive technology, and a line at the end of Views. The legend at the lower left gives each ring's total.
- **Overlays.** Each starts closed (`data-open="false"`) and inert, so a closed overlay takes no focus or clicks and is not read out.

| Overlay | Element | Where | Opens when |
| --- | --- | --- | --- |
| Views | `nav#rail` (`aria-label="Views"`) | left | **Views** is pressed in the top bar |
| The chosen view | `section#sheet` (`h1#title`, `#view`) | right | a view is chosen in Views, a button opens one (for example **Open Review Queue**), or the address names one (`/#sources`) |
| Selected item | `aside#details` | right | an item on the core is selected |
| Privacy and Secretary Mode | `aside#panel` | right | **Privacy and permissions** is pressed in the Secretary Mode question, or **Privacy and Secretary Mode** in Views |
| Ask | `section#ask` | bottom | **Ask** is pressed in the top bar |
| The answer card | `section#card` | centred, lower third, above Ask and the microphone | a typed or spoken request is answered |

### The microphone on the main screen

`#voice-controls` sits at the lower right, outside every overlay. It moves left of a right-hand overlay, and at 720 px or less it is in a strip that the bottom sheets leave free.

- **Name and description.** The button is named "Start listening" ("Stop listening" while open). Its description explains push to talk, or says why it is disabled.
- **Keyboard.** It is a native button, so Tab, Enter and Space work. There is no shortcut of its own, which could clash with a browser or a screen reader.
- **Status.** `#voice-state` is a polite live region: listening, thinking, speaking, paused, resumed and errors are said in words. No state is shown by colour alone: listening also changes the icon, the label and the pressed state; disabled has a dashed outline and a label.

### The answer card

One card shows the question, the final answer, its kind (Conversational, Grounded, Clarification, Refusal or Proposal), and **Details** and **Evidence** when there are any.

- It is at most 46% of the window's height (58% at 720 px or less, as a bottom sheet) and scrolls inside itself, in one place only.
- The speech controls ([VOICE.md](VOICE.md#pause-resume-and-stop)) and a proposal's confirmation are below the scrolling part, so they are always visible.
- Terminal commands in an answer are left out. A proposal, typed or spoken, shows **Yes, go ahead** and **No, leave it** on the card. Showing them prepares the action through the usual protocol and writes nothing. While you are typing, focus stays in the Ask field, so Enter can't confirm by accident.
- Closing it stops speech and drops an unconfirmed proposal.
- With Ask open below it, the card is higher, so the core moves up to stay in view; at 720 px or less it moves up for every card.

### How the overlays behave

- **One right-hand overlay at a time.** Opening one closes the other two. The exception: when the selected item closes, its place goes back to the view it covered. The views, one right-hand overlay and Ask can be open together.
- **None is modal.** The core stays interactive beside them: it can still be turned and its items selected.
- **Opening.** An overlay fades and slides in over 350 ms. The core moves into the free space by half the overlay's width and softens slightly. Only the stage moves, by a CSS transform: the canvas keeps its size and nothing is drawn again. Ask leaves the core in place and fades the caption and legend.
- **Focus.** It moves into the overlay: to the view's title, the Ask field, or the current view in Views.
- **Closing.** Escape first returns a selected item to its orbit, then closes the overlay opened last. Focus goes back to what opened it, or to the core. Each overlay also has a **Close** button.
- **Announcements.** Opening and closing are announced in a polite live region (`#announce`), for example "Views opened." and "Commitments view closed."
- **Paused or Reduce Motion.** Overlays appear and disappear at once, with no transition.

### Responsive layout

Desktop is the primary target.

| Width | Layout |
| --- | --- |
| over 1100 px | views 264 px on the left; right-hand overlays up to 540 px (42% of the width); Ask up to 660 px, centred at the bottom |
| 721–1100 px | the same, narrower: views 236 px; right-hand overlays up to 460 px (46%) |
| 720 px or less | every overlay is a full-width bottom sheet, at most 66% of the height, scrolling inside itself; the core moves up into the space above it; choosing a view closes the views |

The page never scrolls. The core is one surface and each overlay scrolls inside itself, so nothing essential is clipped at any width. Item labels on the core are kept inside the window and moved apart when they would overlap. A label too long for a narrow window ends in an ellipsis; the full title is in its accessible name and in the details overlay.

## Today

Today is the core itself, plus the **Today** view, opened from Views (or `/#today`), which lists the same day in words:

1. **Date and greeting** (the view's title). The date comes from the server; the greeting follows the browser's clock.
2. **The core** (`static/core/core.js`, one `<canvas>` plus a layer of real buttons), behind every view. The animated geometric core is Kaguya's primary live presence. Its renderer is in `static/core/`, and the live page and the 3D render study load the same file; there is no second copy. It shows the state the server named (`status.presence.state`) and up to four of the items the server placed on its rings (`views._orbit`), in the server's order: **Now**, then **Soon**, then **Later**, keeping the review node when there is one. The legend gives each ring's total, and the figure's description says how many items orbit and that every item is listed in Today. Overdue items (tone `urgent`) are marked vermilion in Alert; the review node is marked pale gold in Review. Below the core: "Kaguya · <state>" and the server's sentence.
3. **Focus for today.** One primary focus with its line, Why and Details, then **next steps** numbered 2 and 3: at most three actions in total, primary included.
4. **Urgent and upcoming** beside **Pending discoveries**, or, when nothing is overdue, upcoming, waiting or awaiting review, one quiet line saying so instead of a run of empty sections.
5. **Project state.** Up to three project cards. With no projects, the approved sources instead, each with what is indexed and how many open commitments it holds.
6. **Empty state.** With no focus, the core stays (with no items to orbit) and the server's `empty_state` gives a headline, one sentence of why, and **one next useful step** with one button. In order: no source approved; suggestions await review; open work that cannot move now; sources indexed but nothing actionable ("Kaguya has indexed two approved sources (Kaguya and Thesis), but no actionable commitments were found."); sources approved but not indexed.

The core draws only what it is given. It reads no file or source, makes no request, stores nothing, and performs, decides or proposes no action: selecting an item only shows it in the details overlay, where its Why and Details are the same disclosure as every card. Whichever view is open, the core takes its state from that view's status, and Today's items from `/api/view/today`, loaded when the page opens.

### Interaction

| Owner does | Kaguya shows | How |
| --- | --- | --- |
| drags the core | it turns with the pointer and coasts briefly (no coast when still) | pointer capture on the canvas |
| focuses the core and presses arrow keys or Home | it turns 15° per key; Home returns it to its starting view | `turnBy`, `home` |
| hovers or focuses an item's label | the item and its orbit brighten | `core.hover`, class `is-hover` |
| hovers a card on the page | the same item lights on the core | `linkCardsToCore`, via `data-node` |
| selects an item's label (or clicks it on the core) | the item is lit and the details overlay opens with it ("Now orbit · selected", its project, Why, and Details with evidence, history and allowed actions); focus moves to **Return to orbit** | `core.select`, `selectionCard`, `openOverlay("details")`; the label reports `aria-pressed` |
| presses Escape or Return to orbit | the details overlay closes (the view it covered, if any, comes back); keyboard focus goes back to the label | `coreSelect(null)` |
| opens an overlay from the top bar, or presses Escape | the overlay opens or closes; the core keeps its state, orientation and motion | `openOverlay`, `closeOverlay` |
| presses **Motion: On/Off** | the core holds still, or moves again | `setStill`; disabled under Reduce Motion and Paused, which already hold it still |

The canvas is focusable (`role="application"`, roledescription "3D core"), its accessible name is "Kaguya's core: <state>. <sentence>", and it is described by a text summary of the focus and orbits and by the turning hint. Each label is a real button named "<title>. <ring> orbit[, overdue]. <reason>".

## Kaguya's state

`views.presence` derives one word from stored data; the first match wins, so **Paused overrides every other state**. The browser draws the state it is given and infers none: `app.js` passes `status.presence.state` to the core unchanged, and the core's Calm, Focused, Review, Alert and Paused looks are the ones the render study established.

| State | When | Core | Elsewhere |
| --- | --- | --- | --- |
| Paused | Secretary Mode is off (the sentence still mentions overdue work) | completely still: no breath, no turn, no orbit; dimmed and desaturated. It can still be turned by hand and items selected, one frame per change | state in vermilion and the paused chip in the top bar; no animation or transition anywhere on the page, overlays included |
| Alert | an open commitment is overdue or critical | warmer light, faster breath (4.4 s), overdue items and their orbits marked vermilion | state in vermilion in the top bar; the commitment count in Views turns vermilion |
| Review | suggestions await a decision | the review node and its orbit marked pale gold | Review Queue outlined in Views; Pending discoveries emphasised in Today |
| Focused | there is something you can act on now | brighter, closer, aligned core (5 s breath), unrelated items softened | — |
| Calm | nothing needs you | low-energy cool breath (8 s), slow turn | — |

### Source Details

**Sources → Details** (`source_summary.detail`, drawn by `sourceSummary`) describes one source from stored records only. In order:

1. a plain summary: approved or not, enabled or not, whether a refresh is possible now, what is indexed, and what the source contributes;
2. four counts: indexed files, withheld files, approved facts, open commitments. "None stored" means that no record holds the number; it is never shown as 0;
3. notices: not indexed, an empty index, no approved facts, withheld files, records whose file changed or is no longer in the index;
4. approval, state, refresh, Secretary Mode, last indexed and projects, then what Kaguya may do with the folder;
5. open commitments, blockers, decisions, milestones and other approved facts, each with its usual evidence reference;
6. history (dates and fixed words) and the source's actions;
7. **Indexed files**, closed: the stored names, as index metadata, and withheld files as counts with a plain reason.

Nothing here opens, lists or checks the folder, and the view says so. The folder's location, the exclusion patterns, withheld names, source excerpts and audit details are not included; the terminal shows the location and the patterns. A stored name that your current exclusions or the secret check would now refuse is counted, not named. A revoked source is listed under **No longer approved** while records you approved from it remain.

### Voice hook

The core listens for `kaguya:voice` presentation events (the contract in [VOICE.md](VOICE.md)) and validates each one: anything outside the contract is counted as rejected and never shown. A valid event shows the voice state (listening, thinking, speaking, confirming, error) over the presence state while it lasts, with a plain sentence ("Taking in a request you started.", "Waiting for your approval. Nothing has been done yet."), and the server's state returns when it ends. **Only the real push-to-talk session sends such events**: each `/api/voice/<step>` reply carries the events the server's one voice session emitted, and the page passes them on unchanged and builds none. With voice off (the default) or no session running, nothing is sent, so the core is never shown listening or speaking. Paused speech is still the speaking state: the core stops where it is and says "Speech paused". There is no lip-sync.

Each voice state has a signature of its own. All of them are values in the one table of looks, eased in the one loop, and drawn on the same geometry:

| State | Light | Shape and motion |
| --- | --- | --- |
| Idle | pale blue, white runes | the presence state's slow turn and breath |
| Listening | cyan; the outer rune rings brighten | a clear ring around the core widens and draws back with the breath; the outer rings open by up to 9% and draw back with it; every other pulse travels inward to the centre |
| Thinking | violet-blue | the rings draw in by 17%; one ring family turns the other way and sways; the seals slowly tighten and release; the matter stirs more |
| Speaking | lavender, with pale gold in the runes as the voice rises | the seals follow the speech envelope; the same ring family turns faster, forwards; a light passes along the rings and their runes in order |
| Confirming | pale gold | a still gold frame; the tilted rings settle towards one plane; the seals hold still |
| Executing | blue that slowly gives way to gold and back | every ring turns a twelfth of a circle, rests, and turns again; the same passing light |
| Error | the light, lattice and outer rings dim | a vermilion current on the marked ring only, for the time an error is shown (1.6 s) |
| Paused, Reduce Motion | the state's own light and contrast | nothing moves; under Reduce Motion each state's shape is taken at once and held |

The core reports what it drew (`data-reach`, `data-seal`, `data-sway`, `data-turn`, `data-step`, `data-sweep`, `data-tint`, `data-runes`).

**Executing** is not a voice state and no event carries it. The page asks the core for it (`setExecuting`) only around a request that carries out something the owner confirmed (`carryingOut` in `app.js`), and only when that request is still unfinished after 0.4 seconds. It ends with the reply. Most actions finish sooner, so it is rarely seen. The server doesn't report how far an action is, so the look and its words ("Carrying out what you confirmed.") never suggest a measure. Paused still wins.

 A typed question shows Thinking only while its speech is being made.

## Motion system

Every motion answers a state or an interaction. Nothing moves to suggest that Kaguya is observing.

| Motion | Timing | Where |
| --- | --- | --- |
| core breath | 4.4–8 s by state (none when Paused) | `STATES[state].period` in `core/core.js` |
| core turn and orbits | slow, by state (0 when Paused) | `STATES[state].spin`, `.orbit`; four preset `ORBITS` |
| state change | eased over about a second | the core blends from the old look to the new |
| hover and selection | one drawn frame when still | `requestRender` |
| overlay and detail transitions | 350 ms overlay (a fade, a short slide, the core moving aside), 320 ms detail reveal | `--t-panel`, `--t-detail` |
| view transition | 480 ms rise and fade | `.view.entering` |

**Paused is still by design.** The core stops its loop (`data-loop="still"`), and `body[data-state="paused"]` turns every CSS animation and transition off, so nothing on the page moves as if Kaguya were active. Turning Secretary Mode back on restores motion.

**Reduced motion.** With `prefers-reduced-motion: reduce`, the core is still (`data-motion="still"`) and redraws only on a turn, hover, selection, state change or resize; CSS turns every animation and transition off. The information is the same: the state word and sentence, the vermilion and gold marks, the legend and the labels all remain.

**Rendering never adds motion of its own.** The noise and rune clocks advance only while the core moves; Paused and reduced motion freeze them with everything else, and the displacement stays within 0.05 view units.

**One loop, and only while visible.** The core runs a single `requestAnimationFrame` loop, only while the page is visible and something moves. It is made once and stays on the page behind every overlay: opening an overlay never makes a second renderer or loop, never changes the core's state and never resets its orientation (`data-active` stays `true`). On a software rasterizer the scene is drawn at no more than 140,000 pixels and scaled up, so the full-window core costs no more there than the earlier hero-sized one; a GPU draws at full size. Its listeners share one `AbortController`; a resize is observed with `ResizeObserver` and redraws only when the size really changed; rebuilding Today's items frees the old GPU buffers. On a lost WebGL context it stops and rebuilds when the context is restored. The core reports its state on the figure as `data-*` (`state`, `presence`, `voice`, `loop`, `motion`, `frames`, `selected`, `finite`…) so tests can check it without reading pixels.

**Without WebGL2** the canvas is hidden and the figure shows the same state word and sentence with Today's items as buttons (`data-gl="unavailable"`); selecting one opens it in the details overlay exactly as on the core, and nothing animates. The fallback text stays inside the space the overlays leave.

## Views

| View | Shows (level 1) | Rules |
| --- | --- | --- |
| Today | see above | At most three actions in total, primary included. Nothing shown twice. |
| Projects | name, stage, "N open · M overdue · K waiting", next action | Next action comes from the highest-ranked commitment you can act on now. |
| Commitments | ranked cards with state, due date and owner | Ranking is display only. |
| Review Queue | closures, then candidates, then files: source, reason, confidence; filters by group | Approve, reject or defer through Details, with confirmation. |
| Initiatives | now, shown, held and set aside: title, band, reason, evidence | Acknowledge, snooze or dismiss through Details. Bands come from the server. |
| Sources | name, last index, whether it is enabled and may be read; Refresh, or why it is unavailable; [Source Details](#source-details); sources no longer approved; Approve a folder | The page never reads a folder. A refresh stage reads only on the server, on Preview, and saves only on Confirm. |
| Actions | tiers, the action catalogue with why each is allowed or refused, runnable applications and screen capture | Shown, not changed; tiers change only in the terminal. |
| Activity | audit events grouped as observed, inferred, proposed, approved, acted, discarded | Read from the audit log. |

Every section shows at most five cards and says how many more there are. A tile whose Details are open spans the full width. Views are addressed by URL hash (`#today`, `#review`, and so on).

The browser makes no decision about the work: urgency, ring placement, groups, reasons, Kaguya's state, empty-state guidance, counts and allowed actions all come from `kaguya/views.py` and `kaguya/actions.py`. `app.js` lays them out. The core's per-state look (`STATES` in `core/core.js`) is presentation keyed by the server's state word.

## Confirmation protocol

The UI uses the same rules as the CLI:

1. `POST /api/action` (or `POST /api/refresh` for a refresh stage) without `confirm` changes nothing and returns `needs_confirmation` with the prompt, the exact confirmation state (`can_confirm`, any problems that would refuse it) and the kind of confirmation: `yes` for most actions, `typed_id` for delete, or `typed_name` (the folder's name) for approving and revoking a source. It also returns a prepared action id, `TTTTTTTT-EEEEEE-IIIIII`: the type, the target's version and a key of the exact inputs.
2. The UI shows the prompt; the owner clicks Confirm, types the 8-character id for delete, or types the folder's name.
   The confirming request must carry that prepared id; the server refuses one without it. The dispatcher refuses the id when the target changed, the inputs differ, the source was disabled or revoked, Secretary Mode was paused, the tier was turned off, or (for a refresh stage) the preview digest no longer matches.
3. The second request carries `confirm`. For delete, anything other than the id goes to `CommitmentBook.delete(confirmed=False)`, which refuses and audits exactly as `commitment delete` does. For other actions, anything other than `yes` changes nothing.

Required reasons (defer, reopen, importance, override) and next actions (bare deadlines) are enforced by the core, not the UI.

## Local-only safety

- The desktop server binds to `127.0.0.1` only, with or without the phone view. The port is random unless `--port` is given.
- A random token is generated at each launch. Every `/api` request must carry it in the `X-Kaguya-Token` header. Other web pages cannot read the responses or send that header.
- Requests with a `Host` other than `127.0.0.1:<port>` or `localhost:<port>` are refused, which blocks DNS-rebinding tricks.
- No asset is loaded from the internet: no web fonts, CDNs or analytics. A test checks the static files for external URLs.
- The page never reads sources and makes no decision about urgency, state, provenance or permissions. Refresh stages run on the server through `kaguya/refresh.py` and the dispatcher (preview, then a confirmed save per stage); a preview writes only the core's read audit entry, and a stage is refused while Secretary Mode is off. Direct terminal commands remain the owner's lower-level path (see [COMMAND_CENTER.md](COMMAND_CENTER.md)).
- The launch token is moved from the address bar into the tab's `sessionStorage` on first load, so it does not stay in history or bookmarks.
- The data directory is never created by the UI. Opening it on a missing data directory shows calm empty states.

### Phone presence view

`python3 -m kaguya_desktop --phone-core` also starts a separate, read-only listener on one private address of the Mac, for a phone on the same trusted Wi-Fi. It is off by default and shares no route, token or handler with the desktop. It serves the core, its own page and `{"state", "sequence"}`, behind a token that ends after 60 minutes or when Kaguya stops.

The state is one word taken from the voice session's presentation events, with Secretary Mode off shown as `paused`. The page reuses `gl.js` and `core.js`, asks once a second while visible, and rests with "Disconnected from Kaguya" when it gets no valid answer. It has not been tested on a real phone. [PHONE.md](PHONE.md) has the routes, the limits and troubleshooting.

## Visual language

Kaguya's visual presence is the animated geometric core that fills the window: a runic construct of lines and points of light inside its network lattice, drawn with WebGL2. It is layered and lit:
- 10 tilted rings and 11 magic circles, with instanced runes;
- noise-displaced lattice shells and translucent ribbons;
- three thin dark bands of PBR-shaded structure with procedural normal and roughness maps, a shadow map and SSAO;
- a ray-marched light beam, Beer–Lambert depth absorption, bloom with a soft knee, and ACES tone mapping.

The live page uses the default tier: `full` on a GPU, `fallback` on a software rasterizer. Every optional shader falls back on its own, and a required one that fails shows the same no-WebGL view described above. The techniques, tiers, fallbacks, state mapping and measured performance are in the render study's README ("Rendering"). The core is not a planet or an orb (no sphere or surface), and not an avatar. The page has no portrait or picture file: the core is Kaguya's presence. Privacy is marked by a small vermilion square. Deep black-blue and graphite ground; cool white and ice-blue light; vermilion for urgency, privacy and state emphasis. Serif display type (New York, Iowan Old Style, Georgia) for titles, greetings and Kaguya's state; restrained system sans for labels. No web fonts or external libraries. The core is drawn by `static/core/`, with no library.

Progressive disclosure:

1. **Now:** a title, one line, and a state.
2. **Why:** the reasons, behind a "Why" control.
3. **Details:** evidence, provenance, history and actions, fetched only when "Details" is opened.

## Status truthfulness

The first rows below are in the **Privacy and Secretary Mode** overlay. Voice is on the main screen.

| Row | Shown as | Why |
| --- | --- | --- |
| State | Calm, Focused, Review, Alert or Paused | `views.presence`, from stored data |
| Secretary Mode | **On**, or **Paused** (vermilion), with a confirmed control to change it | Real state from `config.json`; the change goes through `actions.perform` to the dispatcher and is audited |
| Microphone | **Push to talk** when voice is ready, **Off** while Secretary Mode is paused, otherwise **Unavailable** | `views._microphone`, from the voice settings and macOS's permission setting. It is never open between requests ([VOICE.md](VOICE.md)) |
| Screen | **No access** (the default), or **One capture when you confirm**, or **Allowed, unavailable** with the reason | The real screen-access setting (`automation.capture_status`). Kaguya never watches the screen; with access on it captures one image only when you run it and confirm, and deletes it at once ([ENVIRONMENT.md](ENVIRONMENT.md)). In the window it is offered only in the Actions view, with the same confirmation |
| Cloud processing | None | No network code in the core |
| Approved sources | the count (and how many are enabled, if not all) | `config.json` |
| Privacy | where the data lives, and when folders can be read (never while paused) | Real state |
| Last read | time and source of the last recorded read, or "No source has been read" | From the audit log; reads happen only when you run a refresh |
| Voice | **Off** by default. When ready: Start Listening / Stop Listening, Cancel and a status line on the main screen, with speech controls and confirmation on the answer card | One request per press, through the server's one voice session and the same `ask.respond`. The core shows only that session's events. Tested with fakes; real microphone recognition is not verified |

The window says "Listening" only while the owner's own push-to-talk request has the microphone open. It never says "watching", "monitoring", "recording", "online" or "connected".

## The live interface and the visual studies

The live interface is the page at `/`: `static/index.html`, `app.js`, `app.css`, `core-mark.svg` (the favicon, a small drawing of the core), and `static/core/` (the core's renderer, `gl.js` and `core.js`). It is the only page that calls the API; `static/core/` itself calls nothing.

`static/render-study/` is an isolated design study. The same server serves it as plain static files at `/static/render-study/index.html`, but it uses sample content only, calls no API, reads no data and labels itself as a study. The live interface loads nothing from it. The study loads the shared renderer from `static/core/`, with its sample nodes, sample voice events and developer panel; the live page uses the same renderer with the server's data. `tests/test_study_isolation.py` checks these boundaries.

## Deferred design requirements

Not implemented:

- **Humanoid avatar and lip-sync:** a figure needs its own art direction, rigging and animation. No speech provider supplies lip positions, and Kaguya does not guess them. The core is Kaguya's presence.
