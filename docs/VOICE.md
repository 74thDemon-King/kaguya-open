# Voice

Voice is push to talk: the owner presses Start Listening on the main screen, says one request, and Kaguya answers aloud and on a card over the animated core. Typed questions are answered aloud too when voice is ready. Everything runs on this computer.

- **Architecture:** a state machine, four provider interfaces, an explicit-utterance privacy model, the path from a transcript to Ask and back to speech, confirmation, and visual state events.
- **Speech adapters:** one local speech-to-text adapter (Vosk) and one local text-to-speech adapter (AVSpeechSynthesizer), final-answer-only speech rules, state-driven prosody profiles, a bounded and opt-in hum, and the behavior and timing contracts the core consumes.
- **Push to talk:** a microphone adapter and a speaker adapter (AVAudioEngine through PyObjC), and voice settings with a `kaguya voice` command. The desktop server runs one voice session and exposes it as `/api/voice/<step>`. The core shows the real session's own events.
- **Main screen:** the microphone button, and one card with the answer, its speech controls and any confirmation. Speech can be paused, resumed, stopped, muted and replayed, and typed questions can be answered aloud.

**Status.** Each part is at a different level of proof, and only the first row has run on real hardware, in one recorded check that has not been repeated since:

| Part | Proof |
| --- | --- |
| Speech (AVSpeech) and the speaker | Played to its end in a single check on one development Mac. **Not verified** on other computers. The opt-in check is under [Speech playback](#speech-playback-in-the-desktop-the-main-run-loop) |
| The whole loop: close, transcribe, Ask, speak, confirm, recover | Tested with synthetic devices, through the real server, page and core (`tests/test_voice_loop.py`) |
| Pause, resume, mute and replay | Tested with a fake audio runtime. **Not verified** on a real speaker |
| The real microphone, the real Vosk model, and Vosk understanding the owner's voice | **Not verified.** It needs the owner to speak, and to run the opt-in checks below |

Voice is **off by default**. With voice enabled but a runtime, model or permission missing, the desktop shows **Not ready** and says what is missing.

Everything here runs in the normal suite against fake, in-memory providers and a fake AVFoundation runtime:

- `tests/test_voice.py`, `tests/test_voice_providers.py` and `tests/test_voice_behavior.py`;
- `tests/test_voice_audio.py`, for the adapters, settings and command line;
- `tests/test_voice_desktop.py`, for the server and the page;
- `tests/test_voice_first.py`, `tests/test_voice_output.py`, `tests/test_voice_playback.py` and `tests/test_voice_readiness.py`, for the main screen, typed questions answered aloud, playback and readiness;
- `tests/test_voice_loop.py`, for the whole loop: how long each state shows, and what happens when a page, model or device goes away.

Opt-in tests against the real microphone, speaker and runtimes exist and never run by themselves. Do not count listening as working until the microphone checks pass on the owner's Mac (see [Owner setup and the first real test](#owner-setup-and-the-first-real-test)).

There is no wake word, continuous or background listening, cloud voice, lip-sync, avatar or emotional behavior.

The code:

- `kaguya/voice.py`: the state machine, interfaces, guard, final-answer rules, events and session;
- `kaguya/voice_profile.py`: profiles and behaviors;
- `kaguya/voice_vosk.py`: speech-to-text;
- `kaguya/voice_avspeech.py`: text-to-speech;
- `kaguya/voice_avaudio.py`: the microphone and speaker;
- `kaguya/voice_config.py`: the voice settings, their status and the recovery sentences;
- `kaguya/voice_mainloop.py`: the main thread's run loop, lent to one speech render at a time;
- `kaguya_desktop/server.py` (`/api/voice/<step>`) and the voice section of `kaguya_desktop/static/app.js`: push to talk in the desktop.

## The path

```text
explicit start (the owner)
→ bounded audio, in memory, for this one utterance
→ bounded transcript and confidence (speech-to-text returns nothing else)
→ the audio is overwritten and released
→ ask.respond(policy, transcript, context_id)        the one Ask boundary
    deterministic interpretation, evidence and safety checks
    optional local-model interpretation or phrasing, validated by model_policy
→ the final answer, made readable for speech (spoken_text)
→ text-to-speech: the final answer and a bounded presentation profile, nothing else
→ speaking, with visual state events and timing for the core
→ confirming, if Ask returned an action proposal
→ the owner's explicit answer → actions.run_by_id → automation.run (the dispatcher)
```

Voice has no question parser and no action path of its own. A speech provider never generates an answer.

## Provider selection

The selected providers had to run offline on a Mac (Apple silicon, macOS, Python 3.9), in Kaguya's own process, and under Kaguya's guard: no network, no separate process, no file writes. They also had to keep audio in memory and stop at a deadline. Nothing was installed for this comparison. Figures are approximate, from each project's published information.

### Speech to text

| | **Vosk (selected)** | whisper.cpp (pywhispercpp) | faster-whisper | Apple Speech (on-device) |
| --- | --- | --- | --- | --- |
| Offline | Yes | Yes | Yes | Only with on-device recognition required |
| Apple silicon | Universal macOS wheels | Yes, Metal and Core ML | CPU only | Yes |
| Python 3.9 | Yes | Yes (binary wheels vary) | Yes | Through PyObjC |
| Latency, short utterance | Low (streams as it is fed) | Low with tiny or base models | Moderate | Low |
| Model size | about 40 MB (small English); about 1.8 GB (large) | 75 MB (tiny) to 1.5 GB | 75 MB to 3 GB | System |
| Quality | Moderate | High | High | High |
| Privacy | Local | Local | Local | Local only if on-device is enforced |
| Licence | Apache-2.0 (code and most models) | MIT | MIT | macOS licence |
| Cancel and deadline | Kaguya feeds in pieces and stops at the deadline | Abort callback in the C API, not in the bindings | Between segments | Task cancel |
| Confidence | Per word | Not exposed by the bindings | Per word | Per segment |
| Word timing | Per word | Token timestamps | Per word | Per segment |
| How it runs | Native library in process (cffi) | Native extension in process | Native library in process | System framework in process |
| Within Kaguya's guard | Yes | Yes, but the bindings download a model when given a name | Yes, but heavy dependencies | No: needs a speech-recognition permission tied to an app bundle, which a Python process does not have |

**Selected: Vosk.** It takes 16-bit PCM bytes as they are and gives per-word confidence, which Kaguya needs to refuse a doubtful transcript (`MIN_CONFIDENCE`). It runs on Python 3.9 with no array library, and its small model is small. It is less accurate than Whisper, which is acceptable for short spoken requests. whisper.cpp is the natural upgrade once a binding exposes confidence and abort.

### Text to speech

| | **AVSpeechSynthesizer (selected)** | `say` | Piper | Kokoro (ONNX) | espeak-ng |
| --- | --- | --- | --- | --- | --- |
| Offline | Yes (system voices) | Yes | Yes | Yes | Yes |
| Apple silicon | Native | Native | onnxruntime, CPU | onnxruntime, CPU | Yes |
| Python 3.9 | Through PyObjC | Not Python | Older releases | Recent releases target newer Python | Bindings vary |
| Latency | Low | Low | Low | Moderate | Very low |
| Model size | None extra; enhanced voices are the owner's to add in System Settings | None | about 60 MB per voice | about 80 to 300 MB | Tiny |
| Quality | Good to very good | Same voices | Good | Very good | Robotic |
| Licence | PyObjC MIT; voices under the macOS licence | macOS | Original MIT (archived); current GPL-3.0; voices vary, some non-commercial | Apache-2.0 model; needs espeak-ng (GPL-3.0) | GPL-3.0 |
| Pause and cancel | Stop at once | Only by stopping its process | Between chunks | Between chunks | Yes |
| Prosody control | Rate, volume, pitch per utterance | Rate | Speed | Speed | Rate, pitch |
| Timing for lip-sync | Word and sentence marks (macOS 14+); phoneme marks exist but are not mapped | No | Phoneme alignment in newer releases only | Not exposed | Phonemes |
| How it runs | System framework in process | **Separate process** | Native runtime in process | Native runtime and native phonemizer | Process or library |
| Within Kaguya's guard | Yes (Python-level) | **No: refused** | Yes | Yes, with an extra GPL native library | — |

**Selected: AVSpeechSynthesizer**, through PyObjC's AVFoundation bindings. It needs no model download. Its parameters map onto the profile, it renders into memory without playing or writing anything, it stops at once, and it reports word positions, which the core uses for its speaking light.

**Not chosen: `say`.** It uses the same voices, but it runs as a separate process, which the guard refuses. Using it would need a dedicated adapter in `launcher.py`, the one module allowed to start a process. That adapter would need a fixed argument list, a validated voice name, no `-o` (which writes a file), and a stop at the deadline. It is documented here and **not built**. Kaguya does not bypass the guard.

### Audio input and output

| | AVAudioEngine through PyObjC (built) | sounddevice (PortAudio) | `rec`, `afplay`, `ffmpeg` |
| --- | --- | --- | --- |
| Offline, in process | Yes | Yes (cffi) | No: separate processes |
| Capture to memory, bounded | An input tap copied into a bounded buffer, stopped at the limit | A bounded callback buffer | Usually through files |
| Playback from memory, stop at once | A player node, stop | Stop | Only by killing the process |
| Permission | macOS microphone permission for the host app | Same | Same |
| Licence | MIT and macOS | MIT | Various |

`kaguya/voice_avaudio.py` uses AVAudioEngine, from the same `pyobjc-framework-AVFoundation` package as text to speech, so voice needs only two packages. AVAudioRecorder would need a file, and the command-line tools would need a process launch, which the guard refuses.

**The microphone (`MicrophoneInput`).**

- **Opening.** It opens only in `begin`, which the session calls only after the owner pressed Start Listening. There is no wake word, no background start and no timer.
- **Permission check.** First it reads macOS's microphone permission for the app running Kaguya. The permission is never granted for the owner.
  - *Refused or restricted:* it ends at once, with the event reason `input_failed` and the detail `microphone_denied`.
  - *Not yet decided:* it asks macOS to show its own prompt and ends with the detail `microphone_requested`. Nothing is captured until the owner answers and presses Start Listening again.
  - *No input device:* it ends with `no_microphone`.
- **Capture.** One tap on the input node collects the first channel and converts it to 16 kHz 16-bit PCM in one in-memory buffer. It stops collecting by itself at 15 seconds and at `MAX_AUDIO_BYTES`.
- **Closing.** `finish` stops the engine, removes the tap and hands the only copy to the session as a `Clip`. Its own buffer is overwritten with zeros, and the session overwrites the clip once the transcript is made, before Ask is called. `abort` (cancel, pause, error, timeout) does the same and drops the audio.
- **Limits.** One utterance per `begin`: a second `begin` while open is refused. No audio file is ever made.

**The speaker (`SpeakerOutput`).**

- **Input.** It receives only the `Speech` that text to speech rendered from the session's final, validated spoken text. It is refused if it is empty or longer than `MAX_SPEAK_SECONDS`.
- **Playback.** It copies the PCM into one AVAudioPCMBuffer and plays it on a player node on the default output. It registers no completion callback. Start and end are judged by the player's own render clock (`playerTimeForNodeTime_(lastRenderTime())`, the frames really played), because `isPlaying` stays true after the buffer ends.
  - `start` returns only once the render clock has passed its first frame. Speaking, and its animation, begin then. Device start-up measured about 0.15 to 0.6 s here.
  - If nothing renders within 1.5 s, there is no usable output device: `speech_failed` with the detail `output_not_started`, and the session never enters Speaking.
  - Playback is complete when every frame has played.
  - If it has not completed 1.5 s past the speech's length, the output stalled: `speech_failed` with the detail `output_stalled`.
- **Stopping.** `stop` (cancel, interrupt, pause, timeout) stops the player and engine at once and drops the buffer.
- **Failure.** If playback cannot start, the session reports `speech_failed` with the detail `output_failed`. It never enters `speaking`, and the answer stays on screen.

**Why details are not event reasons.** The details (`voice.DETAILS`) are kept apart from the presentation event's fixed reasons. The core and the render study mirror that event contract exactly, and it is unchanged. The server sends a detail only in its reply, to choose the recovery sentence.

### Installing the selected providers (the owner's choice; Kaguya does none of this)

See [Owner setup and the first real test](#owner-setup-and-the-first-real-test). Better macOS voices are added in System Settings → Accessibility → Spoken Content.

### How each adapter behaves

- **`voice_vosk`.**
  - `available()` finds the package without importing it, and checks the model folder with `lstat` only. Links, other names, and folders outside the models folder are refused.
  - `prepare()` loads the runtime and the model once, under the guard. It does **not** import the `vosk` package: the package's `__init__` also imports its model-download helpers (`requests`, `urllib3`, `tqdm`, `srt`). Importing those tries to open a socket (urllib3's IPv6 probe) and to read package metadata, which the guard refuses, and Kaguya never downloads a model. Instead it loads the package's own cffi declaration (`vosk/vosk_cffi.py`) and its native library, and wraps the five native calls it uses: model new and free, and recogniser new, set words, accept waveform, final result and free. `available()` requires both files to be real files, not links.
  - `transcribe()` creates a new recognizer per utterance and feeds the clip in quarter-second pieces, each a short-lived copy, stopping at the deadline. It returns the text and the mean word confidence, which is 0 when no word was recognised.
  - Nothing heard is kept between utterances.
- **`voice_avspeech`.**
  - `available()` checks for macOS and the bindings without importing them, and checks the configured voice identifier or language code.
  - `prepare()` creates the synthesizer and voice once.
  - `synthesize(text, max_seconds, profile)` splits only at sentence ends, so every word is kept in order. It renders each sentence into memory with `writeUtterance`, waiting for the audio in short steps up to the deadline. A sentence is done when an empty buffer arrives (older macOS), or when buffers have arrived and none has come for 0.4 s. macOS 27 sends no empty buffer, and rendering runs much faster than real time. That wait is bounded inside the one call; it is not a background loop. It then converts the audio to 16-bit PCM, and adds the profile's onset delay and sentence pauses as silence.
  - It returns word and sentence marks as times only. It plays nothing and writes nothing.
  - It does **not** apply pitch range, emphasis, humming or visemes (see below).

The guard covers Python-level operations. Each runtime's own native code is below Python's audit hook: Vosk reading its model, the speech framework's synthesis threads and voice assets. The calls used have no network or file-writing path. Kaguya does not import the `vosk` package, so its model-download helper is never loaded; the guard refuses any socket regardless.

## The state machine

| State | Meaning |
| --- | --- |
| `paused` | Secretary Mode is off, or the owner paused voice. Nothing is captured, transcribed, synthesized, played, hummed or run. |
| `idle` | Ready. The input is closed. The only sound allowed is the opt-in hum below. |
| `listening` | Capturing one utterance, only because the owner started it. |
| `thinking` | The microphone is closed. The utterance is being transcribed, asked and turned into speech. |
| `speaking` | The final answer is playing. This state starts only once playback has started. |
| `confirming` | Ask returned an action proposal that can run; waiting for the owner's explicit answer. |
| `error` | Something failed. Always followed at once by `idle` or `paused`. |

Allowed transitions (`voice.TRANSITIONS`). Any other transition is refused with `VoiceRefused`, and nothing changes:

| From | To |
| --- | --- |
| `paused` | `idle` (resume, only with Secretary Mode on) |
| `idle` | `listening` (explicit start), `thinking` (a checked answer to say, no microphone), `paused` |
| `listening` | `thinking` (the microphone closed), `idle` (cancelled), `error`, `paused` |
| `thinking` | `speaking` (playback started), `idle` (cancelled), `error`, `paused` |
| `speaking` | `idle` (finished or interrupted), `confirming` (a proposal), `error`, `paused` |
| `confirming` | `idle` (answered, declined or cancelled), `paused` |
| `error` | `idle`, `paused` |

Secretary Mode off always means `paused`, and it is checked at every call. Before `error` returns to `idle` or `paused`, the input is closed, the output stopped, every audio buffer zeroed, any proposal dropped and the deadline cleared. The session has no thread, timer or loop. A deadline that passes between calls (listening, a closed utterance never answered, playback or a hum that ran too long) is enforced on the next call to the session (`expire()`, which every call runs first). In the desktop, the server's own loop also makes that call, so an abandoned page cannot leave a microphone open (see [Push to talk](#push-to-talk-in-the-desktop)).

## Explicit listening

1. The owner starts listening (`start_listening()`). With Secretary Mode off, nothing opens. Providers are loaded first, under the guard, so a load failure never leaves a microphone open.
2. Audio is captured for that utterance only: at most 15 s, as 16-bit mono PCM at 16 kHz.
3. `close_microphone()` closes the input, and the state is `thinking` from here. An input that is still open afterwards is a violation. The audio waits in memory for at most 5 s (`HOLD_SECONDS`), then it is dropped.
4. `stop_listening()` does the rest. It closes the microphone first if that was not done. The audio is transcribed, then zeroed and released **before** Ask is called.
5. The transcript is checked:

   | Problem | Reason | Result |
   | --- | --- | --- |
   | Empty | `empty_transcript` | `error` → `idle`; nothing is asked or spoken |
   | Confidence below 0.6, or outside 0 to 1 | `low_confidence` | same |
   | Longer than 300 characters | `transcript_too_long` | same; refused, never cut |
   | Over the 10 s deadline | `transcription_timeout` | same |
   | Provider failure | `transcription_failed` | same |
   | Cancelled | `cancelled` | to `idle`, not an error |

6. Known names are written as the owner writes them (`spell_names`). A recogniser writes lowercase words and splits names it doesn't know, so "north star" becomes Northstar. Only an exact match counts, ignoring spaces and case, against the owner's project names. A similar name is never changed: Ask says it doesn't know it.
7. The transcript goes to `ask.respond` and is not stored.

There is no wake word, no always-on microphone and no background listener.

## Push to talk in the desktop

The desktop server keeps **one** voice session (`KaguyaServer.voice_session`, built from the voice settings). It is the only voice path. The server drives it with explicit `POST /api/voice/<step>` calls; there is no other way in:

| Step | What happens |
| --- | --- |
| `listen` | Refused unless voice is enabled. Opens the microphone for one request (Start Listening). While Kaguya is speaking, it interrupts first. |
| `close` | Closes the microphone (Stop Listening) and replies at once with `thinking`, so the core shows Thinking while the answer is prepared. |
| `stop` | Sent right after `close` (or alone, when it closes the microphone too). The server transcribes, overwrites the audio, calls `ask.respond` once with the transcript and validates the final answer. With `show_first` (what the page sends) the answer comes back unspoken and the session stays `thinking` until `say`, for a limited time; without it, speaking starts here. The reply carries the Ask result and the transcript for the screen only; the server then forgets both. |
| `say` | Speaks the answer on the card, by the `id` the server gave with it. The page never sends words. It is used for a typed question, a spoken one, and (with `again`) **Speak again**. |
| `cancel` | Stops listening, speaking or confirming. Nothing is sent, spoken or changed. While speech is still being made, the server is told before it finishes, so that speech is never played. |
| `pause`, `resume` | Hold the answer being spoken and go on from the same place ([below](#pause-resume-and-stop)). Neither is Secretary Mode. |
| `tick` | While listening or speaking only: ends at the time limits and finishes speaking when the audio is done. |
| `confirm`, `decline` | The on-screen answer to a proposal. A typed confirmation is checked by the dispatcher as before. |

**What each reply carries.** Every reply has the session's state, the presentation events it emitted during that call (passed unchanged to the core), the last fixed reason, the detail when a real adapter refused, and a recovery sentence. `ends_in` is the number of seconds until the state is next due to change, and `speech` says whether speech is paused and whether the output can pause.

**Timing and pausing.**

- Before every step, the server checks Secretary Mode. If it is paused, an open microphone or a playing answer stops at once.
- Turning Secretary Mode off from the top bar or Privacy closes the session too.
- The page does not poll. It sets one timer from `ends_in` and asks once at that moment: just before the microphone's limit, at the end of the speech, or at the end of a pause. At rest there is no timer.
- Because it does not poll, a page left open learns of a pause made in the terminal when its window gets focus again, or when that one timer fires. The server does not wait for the page: while the microphone or speech is active, its own loop reads Secretary Mode about twice a second and closes them itself.
- When Secretary Mode is turned on again, the paused session returns to idle. Nothing opens or plays because of it.
- One second before the 15-second limit the page stops listening itself, so the request is answered rather than lost. The time counts from when the microphone opened, not from the click.
- An error stays on the core for 1.6 s. The session itself returns to idle at once, and Start Listening is usable throughout.
- When the page closes, it sends `cancel`. If that never arrives, the server's own loop (`service_actions`, about twice a second, no added thread or timer) settles a session whose deadline has passed: the microphone closes and the audio is dropped. Stopping the desktop does the same.
- If the server can't be reached, the page and the core return to rest and say so.

**Typed questions are spoken too.** How a request comes in and how it is answered are separate. `/api/ask` replies with the usual answer plus `voice`: an `id` when the answer can be spoken, or one fixed sentence saying why not.

- The card opens first. Then the page asks for `say` by itself, for a typed and a spoken question alike.
- Both use `voice.line_for`, so the same answer gives the same spoken line. Only that line is spoken: never the details, evidence, references, commands or list of questions.
- The server keeps one checked line, for the last answer, in memory. It is dropped when its page closes. An older id is refused.
- Speaking a typed answer never opens the microphone, and needs only speech output to be ready.
- **Without voice output** the answer stays as it is, and the card says "Voice output is unavailable; the answer is shown here." It is tried once and not repeated. The answer is not treated as failed.

**The controls.** The microphone button is on the main screen, lower right, so no overlay has to be opened to speak:

- Start Listening, which becomes Stop Listening while the microphone is open (an icon button with the same accessible name at 960 px or less);
- Cancel, while listening;
- a status line with the voice state or the recovery sentence.

The answer opens in one card over the core ([INTERFACE_ARCHITECTURE.md](INTERFACE_ARCHITECTURE.md#the-answer-card)). The card has the speech controls and, for a proposal, the question with **Yes, go ahead** and **No, leave it**, plus a field when the confirmation must be typed.

Start Listening is enabled only when the server says voice is ready. A transcript never confirms anything: only those buttons do.

**First test phrase.** "Hello, what is your name?" should go Listening → Thinking → Speaking → idle, and speak only "Hello. I'm Kaguya, your local-first secretary."

### Pause, resume and stop

While an answer is spoken, its card shows **Pause**, **Stop** and **Mute this answer**.

- **Pause** holds the output where it is. The session stays in its speaking state: there is no extra state. The core gets a progress event with the reason `paused`, stands still and says "Speech paused".
- **Resume** goes on from that position, in the same session only. Held time counts towards no limit.
- **Stop**, closing the card or closing the page ends speech at once and releases the audio. Speech never continues after a restart.
- **Mute this answer** is there before speech starts as well as during it. It prevents or stops speech for this answer only; the next answer is spoken as usual.
- **Speak again** appears once speech has ended or was muted. It replays the same checked line. It never repeats a proposal's confirmation.
- "Stopped speaking." and the other passing notices show for about three seconds, fade, and leave the layout (at once, with no fade, under Reduce Motion). A newer status replaces them. Errors, questions and what an action did stay.
- A pause lasts at most 120 seconds (`MAX_HOLD_SECONDS`). After that the speech is dropped, and the page says so.
- If holding or resuming fails, speech ends with an explanation. The answer stays on screen.

**What the output must support.** An output declares the `pause` capability only if it can hold playback and continue from exactly the same position. `SpeakerOutput` does this with AVAudioPlayerNode's own `pause` and `play`, which keep the scheduled buffer and its position. For an output without it, the card shows no Pause button and says why.

*Not yet verified:* pause, resume, mute and replay have been tested only with a fake AVFoundation runtime, not on a real speaker.

These controls change no record, add no audit entry and can't trigger an action.

## Settings and the `kaguya voice` command

Voice settings live in the `voice` section of the settings file. They hold names only: never audio, transcripts, speech or model output.

```sh
python3 -m kaguya voice status [--json]   # each role, the microphone permission, what is missing
python3 -m kaguya voice enable --yes      # or: disable --yes
python3 -m kaguya voice stt vosk --yes    # or: none
python3 -m kaguya voice vosk-model vosk-model-small-en-us-0.15 --yes   # or: --clear
python3 -m kaguya voice tts avspeech --yes                             # or: none
python3 -m kaguya voice tts-voice IDENTIFIER --yes                     # optional; or: --clear
```

**How changes are made.** Every change needs confirmation (`--yes`, or the prompt) and is audited as `settings.changed` or `settings.refused`, with the setting's name and its old and new value only.

**Model folder rules.** The Vosk model folder is validated like the Qwen3 model file:

- it is a plain folder name inside the data directory's `models` folder: no path, no `..`, no link;
- it must hold `am/final.mdl` and `conf/model.conf` as regular files;
- nothing is listed, discovered or downloaded.

`status` reads macOS's microphone permission setting. It never asks for it and never opens the microphone.

## Speech playback in the desktop: the main run loop

**Why.** macOS delivers AVSpeechSynthesizer's in-memory render (`writeUtterance`) to the **main thread's** run loop, whichever thread starts the render. The desktop server answers each request on a worker thread.

- **Before.** The main thread sat in `serve_forever` and never ran a run loop, so no buffer ever arrived. The worker's own run loop has no sources and returns at once, so the wait used up its step budget in milliseconds. It reported `speech_timeout` ("Speaking took too long and was stopped.") before the speaker was even started.
- **Now.** `python3 -m kaguya_desktop` runs the HTTP server on a thread named `kaguya-http`. The main thread waits in `voice_mainloop.MainLoop.serve`, blocked on an event, with no timer and no polling.

**How a render borrows it.**

1. A render on a worker thread borrows the main loop (`lend`), one render at a time.
2. For that render only, the main thread turns its run loop in 20 ms steps, until the render finishes or reaches its deadline.
3. Then it waits again. The render ends only once the main thread has stopped turning the loop, so no callback can run afterwards.

**What stays the same.**

- The render and its voice guard stay on the worker thread. The main thread only turns the run loop and runs the render's own buffer callback.
- No thread is started for speech, and the guard is not changed.

**Failure cases.**

- Without a lent loop, such as a worker thread in another program, a render fails at once with "speech can only be rendered on the main thread or where the main run loop is lent". It never waits out a false timeout.
- A render that gets no buffer for 4 s fails with "the macOS speech framework sent no audio".
- Both show as `speech_failed` with the detail `render_failed` and that reason. The answer stays on screen.

**Lifecycle, now.**

1. Final answer → `spoken_text`.
2. Render into memory, with the main loop lent.
3. `start`: the output's render clock passes its first frame, and Speaking starts.
4. One `tick` from the page, when the speech is due to end: `is_playing` is false once every frame has played. If it is still playing, the reply says when to ask again.
5. `finished`, then idle (or confirming, for a proposal).

Cancel, interrupt and pause stop the player and engine at once. A stall or a missing device ends with its own reason, and a later request works normally.

**Checking it with the real speaker.** `KAGUYA_VOICE_REAL_SPEECH=1 python3 -m unittest tests.test_voice_playback.RealSpeechSmokeTest` speaks "Kaguya voice check." It is opt-in, run only by the owner and never part of the normal suite.

## Readiness: one check, and what Start Listening adds

`kaguya voice status` and the desktop (`views.status`, served at `/api/view/status`) call the same function, `voice_config.status`, on the same data directory and settings file. So they always give the same state, label, sentence and roles, and the same microphone permission. With voice on, both read macOS's microphone permission setting. Reading it never opens the microphone or asks. A refused or restricted permission makes the microphone unavailable, with that reason. Not yet decided stays ready, because macOS asks on the first press. Status imports no runtime, loads no model and opens no device.

On the main screen, Start Listening is always shown. It is enabled only when that status says ready. Otherwise it is disabled, a short label beside it names the state, and its accessible description gives the reason. Returning to the window or opening Ask reads the status again, so a setting changed with `kaguya voice` shows without reloading the page or restarting the server. The server rebuilds its voice session when the settings change.

**Loading under the guard.** Pressing Start Listening first loads each runtime, under the voice guard. Loading may use the model layer's one allowance, `model_provider.PREPARE_ALLOWS`: a native library may be loaded while a provider prepares, and only then. PyObjC loads AVFoundation through `ctypes.dlopen`. Everything else stays refused, and any other voice call is refused a library load.

Three details keep real runtimes loading under the guard, so that a ready status and Start Listening agree:

- the voice session uses that one allowance;
- Kaguya does not import the `vosk` package, because that import tries to open a socket. It loads the package's native library directly;
- speech synthesis does not depend on an end buffer, which macOS 27 never sends.

A failed load names the provider and what it tried, not only `provider_unavailable`.

## Failure recovery

Every failure ends in `idle` (or `paused`), with nothing open or playing, and a fixed sentence on screen (`voice_config.RECOVERY`). Pressing Start Listening again is always safe.

| Cause | What the owner sees |
| --- | --- |
| Microphone permission off (`microphone_denied`) | Turn it on in System Settings → Privacy & Security → Microphone for the app running Kaguya, then press Start Listening again. |
| Not yet asked (`microphone_requested`) | Answer macOS's prompt, then press Start Listening again. Nothing was recorded. |
| No input device (`no_microphone`) | Connect or choose one in System Settings → Sound. |
| Speaker failure (`output_failed`), `speech_failed`, `speech_timeout`, `unsafe_answer` | The answer stays on screen, unspoken. |
| `empty_transcript`, `low_confidence`, `transcript_too_long`, `audio_too_long`, `listening_timeout`, transcription failure or timeout | Nothing was sent; try again. |
| `provider_unavailable`, detail `not_ready` | The same reasons `kaguya voice status` gives, role by role. For example "Speech to text: the Vosk model folder … is missing", or the microphone permission being off. |
| `provider_unavailable`, detail `load_failed` | Which provider could not be loaded, and why in Kaguya's words. For example "text to speech could not be loaded: it tried to use socket.__new__". Never a path or a runtime's own text. |
| The page was closed or lost the server | The microphone closes at the latest at the 15-second limit. The next request works. |
| `secretary_mode_off` | The microphone stays off until Secretary Mode is on. |
| `provider_violation` | The guard refused something a provider did. Nothing was kept; press again. |

**Known limitations.**

- Cancel and pause take effect at once while listening, speaking or confirming. While Kaguya is thinking they wait for the step in progress (transcription, the local model or rendering), each with its own deadline.
- A voice that fails to *load* never opened the microphone, so the core stays at idle. The reason appears in the status line.
- Vosk's small model mishears uncommon names. Only names it splits or lowercases are repaired. Anything else is asked about or refused, never guessed.

The guard counts threads by the interpreter's frame table while a provider call runs. A native audio callback thread, or a second desktop request arriving at the same moment, can rarely be counted as a new thread and end that call with `provider_violation`. The page sends one voice request at a time to keep this rare. The result is always a refusal, never a leak.

## Owner setup and the first real test

Kaguya never installs, downloads, grants permissions or starts recording by itself. These steps are the owner's.

1. **Install the runtimes**, for the Python that runs Kaguya (for example the Command Line Tools Python 3.9, `/usr/bin/python3`). A virtual environment does not see them: in a terminal where a `.venv` is active, plain `python3` is another Python, and voice and the local model show as unavailable. There, run Kaguya with `/usr/bin/python3`, or run `deactivate` first.

   ```sh
   python3 -m pip install --user vosk pyobjc-framework-AVFoundation
   ```

2. **Place a Vosk model.** Download an English model, such as `vosk-model-small-en-us-0.15`, by hand from the Vosk project's model page (alphacephei.com/vosk/models). Unzip it into the data directory's `models` folder, for example `~/.kaguya/models/vosk-model-small-en-us-0.15/`. It must be a real folder, not a link, and contain `am/final.mdl` and `conf/model.conf`.
3. **Configure voice:** `voice enable`, `voice stt vosk`, `voice vosk-model vosk-model-small-en-us-0.15`, `voice tts avspeech`, each with `--yes`. Then run `voice status`: every role should be ready.
4. **Microphone permission.** macOS asks the first time Start Listening is pressed. The permission belongs to the app that runs Python, such as Terminal or the editor. If it was refused before, turn it on in System Settings → Privacy & Security → Microphone, then restart that app.
5. **Start Kaguya:** `python3 -m kaguya_desktop --open`. Turn Secretary Mode on. The microphone button is at the lower right of the main screen.
6. **Test.** Press Start Listening, say "Hello, what is your name?", and press Stop Listening. The core should show Listening, Thinking and Speaking, and the speaker should say only "Hello. I'm Kaguya, your local-first secretary."
7. **Stop:** Cancel stops at any point. `python3 -m kaguya voice disable --yes` turns voice off.

**Opt-in real-device tests.** They never run in the normal suite and are skipped when a runtime is missing:

- `KAGUYA_VOICE_REAL_MIC=1`: opens the microphone for about two seconds, then discards the audio.
- `KAGUYA_VOICE_REAL_SPEAKER=1`: plays a short tone.
- `KAGUYA_VOICE_REAL_SPEECH=1`: speaks one short fixed sentence.
- `KAGUYA_VOICE_REAL_TESTS=1`: the speech runtime tests in `tests/test_voice_providers.py`.

## Final-answer-only speech

`spoken_text(result)` decides what may be said. The rules:

- **Only Ask's answer, of one of Ask's kinds:** `answer`, `clarification`, `unknown`, `action_proposal` or `conversation` (a greeting's fixed reply, [INTELLIGENCE.md](INTELLIGENCE.md#4-ask)).
  - The result must carry Ask's own `assistance` marker, in a known mode (`deterministic`, `model_interpreted`, `model_phrased` or `model_conversation`) with nothing stored. A result without that marker is never spoken, so raw model output never reaches speech.
  - A model-phrased answer or conversational reply is spoken only as Ask returned it, after `model_policy` validated it: typed and spoken conversation share one validator.
  - When a model wording was rejected, Kaguya speaks the rules' answer. The rejection code and the "local model was not used" line stay in the context, which is never spoken.
- **Never** context, details, evidence, prompts or rejection codes. An answer containing text from its own hidden details is not spoken. Neither is an answer containing a link, shell or code text (backticks, `$(`, `snake_case` identifiers, braces or angle brackets, which also covers `<think>` tags), or anything the secrets scanner flags. These end in `error` with `unsafe_answer`, and the answer is still on screen.
- **Made readable, never reworded** (`readable`):
  - Compact references such as `[notes/status.md:101 · approved … · commitment e21c4a4a]` are dropped.
  - An id with its title, such as `e21c4a4a (Draft memo)`, is said as the title, `Draft memo`.
  - Bare record ids are dropped.
  - A folder path is said as "the path shown on screen".

  All of them stay on screen.
- **Refusals and clarifications are spoken** in Kaguya's fixed words. For example: "Did you mean Draft report or Draft memo?"
- **Proposals:** Ask's words ("Proposed, not done: …") are followed by the fixed "Nothing has been done yet. Do you want to go ahead? Confirm or decline on screen." Nothing implies that the action happened.
- **Voice-layer failures are not spoken.** They appear as `voice.error` events for the screen.

### The five answer kinds

Every Ask result carries `response` (one of `conversational`, `grounded`, `clarification`, `refusal` or `proposal`) and `speech`. `speech` is exactly what `spoken_text` returns for it, or an empty string when it may not be spoken. The voice session still calls `spoken_text` on the result itself, so voice and `speech` share one rule. Tests show that for all five kinds:

- the spoken text is the final answer made readable (in a session, one of the fixed openings and invitations of [INTELLIGENCE.md](INTELLIGENCE.md), section 15, may stand before and after it, if there is room);
- a proposal adds only the fixed confirmation notice;
- no context, details, evidence, rejection code or unused model wording is spoken.

The catalogue of request types is never spoken, even when the owner asks for it. The list stays on screen, and the voice says one fixed summary instead (`conversation.SPOKEN`): "I can answer questions about your focus, projects, commitments, decisions, blockers, priorities, sources and current work state. The full list is shown on screen." It passes the same checks as any spoken answer.

## Confirmation

Before a proposal is spoken, voice asks the dispatcher for its own preview (`actions.run_by_id(policy, id)`, which writes and runs nothing). It keeps the prepared, version-bound id, and enters `confirming` when playback finishes.

- `confirm(answer)` passes the owner's explicit answer (`yes`, or the typed id or name the tier asks for) to `actions.run_by_id`. The dispatcher then re-checks the type, tier, Secretary Mode, target version and confirmation, and records its own `action.*` audit events. Any other answer cancels with nothing changed, and a target that changed since the proposal is refused.
- **A transcript is never a confirmation.** While `confirming`, the session refuses to listen. Confirmation comes only from a deliberate act in the interface.
- Declining, cancelling, interrupting, ending the session and Secretary Mode off each drop the proposal.

## Prosody: presentation profiles

A profile (`voice_profile.Profile`) is a set of bounded numbers that say *how* the final answer is delivered. It has no field that could carry words, and the words are fixed before a profile is chosen. Profiles are chosen by fixed rules from Kaguya's existing state (`views.presence`) and the voice state. They are presentation, not emotion: Kaguya does not feel calm or alarmed.

| Profile | When | Rate | Pitch range | Volume | Pause (s) | Emphasis | Onset (s) | Visual | Gesture | Idle hum |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `calm` | Nothing needs you | 0.92 | 0.12 | 0.60 | 0.45 | 0.10 | 0.30 | 0.30 | 0.20 | allowed |
| `focused` | One clear focus | 1.00 | 0.15 | 0.70 | 0.30 | 0.20 | 0.20 | 0.50 | 0.30 | no |
| `review` | Suggestions await a decision | 0.95 | 0.12 | 0.65 | 0.50 | 0.15 | 0.25 | 0.45 | 0.25 | no |
| `alert` | Something overdue or critical | 1.05 | 0.18 | 0.75 | 0.25 | 0.25 | 0.10 | 0.70 | 0.35 | no |
| `paused` | Secretary Mode off | — | 0 | 0 | 0 | 0 | 0 | 0 | 0 | no; and no speech |
| `confirming` | An action proposal | 0.95 | 0.10 | 0.70 | 0.40 | 0.15 | 0.15 | 0.55 | 0.40 | no |
| `error` | A voice-layer failure (visual only) | 0.92 | 0.05 | 0.60 | 0.35 | 0 | 0.10 | 0.25 | 0.10 | no |

Bounds for every profile (`BOUNDS`):

| Parameter | Range |
| --- | --- |
| rate | 0.85 to 1.10 times the provider's normal rate |
| pitch range | 0 to 0.3 |
| volume | at most 0.9 |
| pause | at most 0.6 s |
| emphasis | at most 0.4 |
| onset | at most 0.5 s |
| visual | 0 to 1 |
| gesture | at most 0.6 |

The text-to-speech adapter refuses a profile outside the bounds.

**Uncertainty is never delivered confidently.** An answer is delivered *tempered* when Kaguya's own answer marks itself as uncertain: a clarification, an unknown request, an unresolved name, a reasoning line labelled `Uncertain:` or `Missing:`, or evidence of 0 approved items. Tempered means emphasis at most 0.05, pitch range at most 0.08, and a pace never faster than normal.

AVSpeechSynthesizer applies rate and volume, and Kaguya adds the onset delay and pauses as silence. It does not apply pitch range or emphasis, because it has no per-word stress or pitch-range control. Kaguya keeps the voice's natural pitch rather than imitate either. A provider declares what it supports in `capabilities`.

## Humming

- **Off by default** (`VoiceSession(hum_enabled=False)`). The owner must turn it on for a session.
- When on, `hum()` may produce one hum of at most 1.5 s. The session must be `idle`, with Secretary Mode on, the `calm` profile, and a text-to-speech provider that declares `hum` with a `hum(seconds, profile)` method, which takes no text. A hum is never generated from model or answer text.
- Any change of state stops it first. Listening stops it before the microphone opens, so it cannot interfere with recognition. Pause, cancel and end stop it too, and so does reaching its time limit (enforced on the next call). There is no hum while listening, thinking, speaking, confirming, paused or after an error. Thinking is silent.
- It implies nothing about consciousness or feeling. It is a presence sound, bounded like any other.
- **No shipped provider can hum.** AVSpeechSynthesizer speaks words, and a hum would have to be faked from text, which Kaguya does not do. So the profile allows it, the rules and tests exist, and the sound is **deferred**.

## Visual behavior contract

The animated core uses this contract today. A future avatar could use the same one.

Every transition emits the end of the old state and the start of the new one. Speaking also emits `progress` events when the output reports its position (`speech_progress(seconds)`), and a hum emits `idle` progress events.

```json
{"event": "voice.speaking", "state": "speaking", "phase": "start", "correlation": "3f9c0a1b2d4e",
 "speaking": true, "duration": 2.4, "profile": "focused", "behavior": "speaking_motion",
 "motion": "speaking", "intensity": 0.5, "reason": "answered",
 "timing": [{"t": 0.2, "kind": "word"}, {"t": 0.51, "kind": "word"}, {"t": 0.2, "kind": "sentence"}]}
{"event": "voice.speaking", "state": "speaking", "phase": "progress", "speaking": true, "progress": 0.5, …}
{"event": "voice.speaking", "state": "speaking", "phase": "end", "speaking": false, "duration": 2.4, "reason": "finished", …}
```

The events are `voice.idle`, `voice.listening`, `voice.thinking`, `voice.speaking`, `voice.confirming`, `voice.paused` and `voice.error`.

**Allowed fields** (`EVENT_KEYS`):

| Field | Content |
| --- | --- |
| `event`, `state` | The state |
| `phase` | `start`, `progress` or `end` |
| `correlation` | 12 hex characters per utterance |
| `speaking` | Whether audio is playing |
| `duration` | The speech length on start; time spent on end |
| `progress` | 0 to 1 |
| `profile` | The profile name |
| `behavior`, `motion`, `intensity`, `accent` | Presentation for the core, or a later avatar |
| `timing` | Times and fixed kinds only |
| `hum` | Whether a hum is playing |
| `reason` | A fixed word |

They never contain audio, transcripts, answers, source text, prompts, model output, hidden evidence, record ids or paths.

**Behaviors** (`voice_profile.BEHAVIORS`). They are names for a renderer to read. The core maps the state to its own motion; the last column is what they would mean for a later avatar:

| Voice state | Behavior | Motion | Meaning for the avatar |
| --- | --- | --- | --- |
| `idle` | `idle_presence` | `breathing` | Idle animation, with subtle breathing or presence motion, looping in the renderer |
| `listening` | `listening_attention` | `attentive` | Turn attention to the owner |
| `thinking` | `thinking_pulse` | `pulse` | A soft pulse |
| `speaking` | `speaking_motion` | `speaking` | Speaking motion, synchronized to `timing` |
| `confirming` | `confirmation_gesture` | `gesture` | One clear, still gesture that a decision is waiting |
| `error` | `error_settle` | `settle` | Settle back calmly; no dramatic sound |
| `paused` | `paused_stillness` | `still` | Complete stillness, intensity 0 |

`intensity` comes from the profile's visual value: 0 when paused. With the `alert` profile an `accent: "alert_emphasis"` is added, and never while paused. Gesture intensity is in the profile for the avatar to read.

## Synchronization and the future lip-sync timing contract

- **Speaking starts with the audio.** The `speaking` state and its start event are emitted only after the output has started playback. If playback fails to start, there is no speaking state and no animation, and the session goes `error` → `idle`.
- **Speaking ends with the audio.** On finish, cancel, interrupt, pause, error or timeout, the output is stopped and a `speaking` end event with `speaking: false` is emitted in the same call. No state is left stuck after a provider failure, and the last event is always `idle` or `paused`.
- **Timing** comes only from what a provider really reports (`safe_marks`). Word and sentence marks are times only, without words, and only from a provider that declares `word_timing`. AVSpeechSynthesizer supplies them from macOS 14. Viseme marks are accepted only from a provider that declares `visemes`, and only from the fixed set `rest`, `open`, `closed`, `round`, `wide`, `teeth` and `tongue`. No shipped provider does. AVSpeechSynthesizer's phoneme marks are not mapped, because lip positions are never guessed from text. Marks out of order, outside the speech, of unknown kind or over 400 in number are dropped.
- **Without timing**, the avatar gets speaking start (with duration), progress and end only.

## Audit and storage

By default a voice session writes nothing: no data file changes and the audit log does not grow. An interface may pass `audit=store.audit`, and then each utterance adds one `voice.utterance` event with `{correlation, reason, states}` only. A confirmed action is audited by the dispatcher. The desktop server passes `audit=store.audit`, so each push-to-talk request adds that one metadata event. Voice setting changes are audited as settings.

No audio, transcript, answer or speech is ever written to a file.

## How voice connects to the core, and later the avatar

The animated core, not an avatar, is Kaguya's primary visual presence. It fills the desktop window (`kaguya_desktop/static/core/core.js`, shared with the render study). The humanoid avatar is deferred.

**The live hook carries only the real session's events.** The page sends a `kaguya:voice` event from one place only. Each `/api/voice/<step>` reply carries the events the server's voice session emitted during that call, and the page passes each one to the hook unchanged. It never builds a voice state. With voice off, or with no session running, no event is sent, so the core never shows Listening or Speaking unless a real session is in that state.

The core then shows the session's states:

| Session state | Core |
| --- | --- |
| Listening | the receiving circle and the outer rings widen and draw back; pulses travel inward |
| Thinking | the rings converge inward |
| Speaking | the voice pulse, from the speech's real timing or a bounded rhythm, in lavender and pale gold; a light passes along the runes |
| Confirming | a steady warm state, with the confirmation on screen |
| Paused | complete stillness: no audio and no motion |
| Error | restrained, then back to idle |

[INTERFACE_ARCHITECTURE.md](INTERFACE_ARCHITECTURE.md) describes each state's full look.

The core (`kaguya_desktop/static/core/core.js`; "Core-first presence" in the render study's README) consumes this contract. It receives one presentation event at a time through a `kaguya:voice` hook and validates it against `EVENT_KEYS` and the fixed words above. `tests/test_core_presence.py` keeps the core's copy of the contract equal to this module's. The core then:

- shows listening, thinking, speaking, confirming and error over the presence state, and Paused over everything;
- uses word and sentence `timing` for a speaking envelope on its own light, or a bounded rhythm without timing;
- reports visemes but never draws them.

It rejects any event with any other field, so it never receives audio, transcripts, answers, source text, prompts, model output, evidence or paths. In the render study every event is synthetic and no voice session runs. On the live page the events come only from the server's real session.

A future avatar would be another consumer of the same events, and it would map:

- `behavior` and `motion` to its animations;
- `intensity` and the profile's gesture value to how strongly it moves;
- `timing` to its own motion while `speaking` is true.

It would stop everything when `speaking` turns false or the state becomes `paused`. Neither the core nor an avatar needs, or gets, access to what was said. The answer's words, references and evidence stay on the screen layer, through the same Ask result.

## Intentionally unsupported, and why

| Not supported | Why |
| --- | --- |
| `say` and other separate programs | The guard refuses process starts. A dedicated, fixed-argument adapter in `launcher.py` would be needed; it is documented, not built. |
| Wake word, always-on or background listening | They need an open microphone and a background loop, which Kaguya refuses. Voice is push to talk: one request per press. |
| Speaking an answer's references, evidence or reasons | Only the final answer, readable for speech, is spoken; everything else stays on screen. |
| Cloud voice | Audio and transcripts would leave the computer. |
| Spoken confirmation | A misheard "yes" must never run an action. |
| Voice history or stored transcripts | Nothing about an utterance is kept. Keeping any would need a later, explicit owner decision. |
| Humming sound | No selected provider can hum without faking it from text. |
| Pitch range and emphasis | AVSpeechSynthesizer has no per-word stress or pitch-range control. |
| Visemes and lip-sync | No provider supplies documented visemes; lip positions are never guessed. |
| Avatar | Deferred. The animated core is the primary presence, and it consumes the behavior and timing contracts above, from the real push-to-talk session's events only. |
| Emotions | Profiles are presentation chosen by fixed rules from Kaguya's state, not feelings. |
