# Testing

## Run

From the repository root, with no install step:

```sh
python3 -m unittest discover -s tests -t . -v
```

Browser tests run in headless Chrome when it is installed (`/Applications/Google Chrome.app`); they start a desktop server on 127.0.0.1 in a thread. Most browser classes are opt-in through `KAGUYA_BROWSER_TESTS=1`, because they drive the page in real time with software WebGL. They are sensitive to timing, so run them a few files at a time on a computer that is not busy. For example:

```sh
KAGUYA_BROWSER_TESTS=1 python3 -m unittest tests.test_render_study tests.test_core_presence tests.test_core_rendering tests.test_live_core -v
KAGUYA_BROWSER_TESTS=1 python3 -m unittest tests.test_voice_first tests.test_voice_output tests.test_state_signatures tests.test_core_bands -v
```

Without that variable they are reported as skipped. `grep -l KAGUYA_BROWSER_TESTS tests/*.py` lists the files.

## Synthetic tests and real-device checks

The standard suite proves the logic, not the devices. It uses synthetic projects, fake microphones, speakers and speech runtimes, and fake model providers. A pass does **not** show that the real microphone works, that Vosk understands the owner, or that the real Qwen3 model words conversation well.

Real checks are opt-in, run only by the owner, and are skipped otherwise:

| Variable | What it uses |
| --- | --- |
| `KAGUYA_VOICE_REAL_MIC=1` | the microphone, for about two seconds |
| `KAGUYA_VOICE_REAL_SPEAKER=1` | the speaker, for a short tone |
| `KAGUYA_VOICE_REAL_SPEECH=1` | macOS speech and the speaker |
| `KAGUYA_VOICE_REAL_TESTS=1` | the real speech runtimes |
| `KAGUYA_MODEL_SMOKE_DIR` and `KAGUYA_MODEL_SMOKE_FILE` | the real local model, on synthetic data |
| `KAGUYA_MODEL_DEADLINE_REAL=1`, with the two above | the real local model's time limit |

[VOICE.md](VOICE.md) and [MODEL.md](MODEL.md) say which of these have been run and what is still unverified.

To run one file or group:

```sh
python3 -m unittest tests.test_review_queue -v
python3 -m unittest tests.test_invariants.SecretaryModeTest -v
```

## Fixtures

`tests/helpers.py` builds a synthetic project tree in a fresh temporary directory for each test, and deletes it afterwards. Each fixture path is tagged with its expected outcome:

| Outcome | Examples |
| --- | --- |
| indexed | `README.md`, `notes/plan.md`, `src/app.py`, `src/tokenizer.py`, `notes/secret-santa.md` |
| withheld | `notes/leaked.md`, which contains AWS's published *example* access key |
| excluded | `.env`, `config/.env.local`, `config/secrets.yaml`, `keys/server.pem`, `keys/id_ed25519`, `aws_credentials.json`, `node_modules/…`, `dist/…`, `build/…`, `.venv/…`, `.git/config`, `.github/workflows/ci.yml`, `.DS_Store`, `private/diary.md` |

CLI tests always pass `--data-dir` pointing at the temporary directory. No test reads your project folders, notes, home folder or `~/.kaguya`. Tests that check approvals of `~` and `/` are refused touch nothing on disk.

Every secret in the tests is synthetic and assembled at runtime.

`tests/test_locking.py` starts real child processes (`python3 -I -c …`) that import this repository's code and work only in a temporary directory. They hold the lock, are killed with SIGKILL to simulate a crash, or write concurrently.

`tests/sample_projects.py` holds two invented projects, Northstar and Cedar Archive, for the tests that need more than one.

## What the tests cover

| Area | Modules |
| --- | --- |
| Approval, Secretary Mode, exclusions and the read gate | `test_invariants`, `test_cli`, `test_secretary_access` |
| Secrets scanner and owner exceptions | `test_secret_scan`, `test_exceptions` |
| Review queue, change detection, memory deletion and retention | `test_review_queue`, `test_change_detection`, `test_memory_and_retention` |
| Locking and concurrent writers | `test_locking` |
| Commitments, extraction, closures and priority | `test_commitments`, `test_extraction_rules`, `test_extraction_run`, `test_closures`, `test_priority` |
| Facts and projects | `test_facts`, `test_fact_lifecycle`, `test_projects` |
| Supervised refresh | `test_refresh` |
| Context, state, planning, briefing and initiatives | `test_intelligence`, `test_planning`, `test_briefing`, `test_secretary` |
| Actions, tiers, confirmation and the one dispatcher | `test_actions`, `test_automation`, `test_action_paths`, `test_screen` |
| Ask: answers, access questions, follow-ups and refusals | `test_ask`, `test_access_questions`, `test_project_interpretation`, `test_natural_conversation`, `test_conversation`, `test_continuity`, `test_presence`, `test_evaluation` |
| Optional model, always with a fake provider or runtime | `test_model`, `test_model_llama`, `test_model_deadline`, `test_language_boundary`, `test_free_conversation` |
| Voice, always with fake devices and runtimes | `test_voice`, `test_voice_audio`, `test_voice_behavior`, `test_voice_desktop`, `test_voice_loop`, `test_voice_output`, `test_voice_playback`, `test_voice_providers`, `test_voice_readiness` |
| Desktop server, read models and page | `test_desktop_server`, `test_desktop_interface`, `test_views`, `test_command_center`, `test_source_details` |
| Desktop page in headless Chrome | `test_command_center_browser`, `test_ask_interaction_browser`, `test_voice_first` |
| The animated core and its states | `test_live_core`, `test_core_presence`, `test_core_rendering`, `test_core_bands`, `test_state_signatures`, `test_render_study`, `test_study_isolation` |
| Phone view | `test_phone_core` |

## Rules the tests protect

A change that breaks one of these should fail the suite. Change the rule only on purpose, never by relaxing the test.

- A new data directory has no approved source, and nothing is indexed without explicit approval.
- With Secretary Mode paused, no source is read, the microphone does not open and nothing is spoken.
- Exclusions and the secrets scanner win over approval. Flagged files stay out unless the owner accepts one exact version.
- Nothing becomes a stored fact or commitment before the owner approves it.
- Every statement about the owner's work cites an approved record. Revoked and disabled sources do not count.
- Every change from the window goes through the one dispatcher, with a preview, a prepared id and a confirmation. A stale id or changed input is refused.
- A spoken "yes" confirms nothing.
- Model output never supplies evidence, state, permission or an action, and a rejected output leaves the deterministic answer in place.
- Prompts, model output, transcripts and audio are never stored.
- The desktop listens on 127.0.0.1 only, and checks its token and the Host header.
- The phone view is off by default and exposes one word of state, never records or controls.

## Adding a test

Use `tests/helpers.py`, invented names and a temporary data directory. Never point a test at real notes, a real data directory, a real model or a real device. A test that needs a real device must be opt-in through an environment variable.
