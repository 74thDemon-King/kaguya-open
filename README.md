# Kaguya

Kaguya is a local-first, privacy-preserving secretary prototype that runs on your Mac. It reads only the folders you approve, keeps only the facts and commitments you have reviewed, answers questions about them with references, and acts only after you confirm.

Its answers are deterministic and grounded in evidence by default. A language model that you install locally can help with wording, but it is optional and never decides anything. The repository contains no model weights, voice models or personal data.

It is written in Python using only the standard library, with a command line and a desktop interface that opens on an animated 3D core.

**[Get started →](docs/GETTING_STARTED.md)**

## What it does

**Works from evidence**

- You approve one folder at a time. Kaguya reads it only during a refresh that you start.
- Fixed rules find tasks, deadlines, decisions and status lines in your Markdown notes. Nothing is kept until you approve it.
- Every statement about your work points to the approved line it came from. With no evidence, Kaguya says so.

**Helps you see what matters**

- It ranks open commitments and gives a plain reason for each rank.
- It shows what is blocked, waiting, overdue, uncertain or in conflict in each project.
- It suggests next actions and a short daily brief. It never carries them out on its own.

**Talks, if you want it to**

- An optional language model, running on your Mac, helps with unfamiliar wording and natural phrasing.
- Optional push-to-talk voice uses Vosk for listening and macOS voices for speaking.
- Both are off by default. You supply the models; none is included or downloaded.

**Shows its state**

- The animated WebGL core looks different when Kaguya is idle, listening, thinking, speaking, confirming, carrying out an action, paused or reporting an error. The state is always shown in words too.
- Pausing Kaguya, or turning on Reduce Motion, stops all movement.
- An opt-in phone view shows the core, and nothing else, on a phone on the same trusted Wi-Fi for up to an hour.

## How it stays in bounds

| Question | Answer |
| --- | --- |
| Who decides what is true? | Fixed rules, working from evidence you approved. They compute the answer first, every time |
| What can the language model do? | Only language. Its output is checked, and the rules' answer is used if a check fails |
| Can the model act or approve? | No |
| How does an action run? | From a fixed list, after a preview and your explicit confirmation. Deleting asks for the item's typed ID, unless you confirm with a command-line flag that is documented for that command. A spoken "yes" never confirms |
| How do I stop it? | Pause Secretary Mode. Kaguya then reads no folder, opens no microphone and speaks nothing |
| What is recorded? | A local audit log of what was approved, read, proposed and done. Audio, transcripts, prompts and model output are never stored |
| Does anything leave my Mac? | Kaguya uses no cloud service. The desktop listens only on your Mac. The phone view, when you start it, is visible on your Wi-Fi |

## What it is not

- **It is not general intelligence.** It answers a bounded set of questions about approved notes.
- **It is not autonomous, self-learning or self-modifying.** It starts nothing on its own, does not learn from use and cannot change its own rules or code.
- **It has no avatar.** Its presence is an animated geometric core, with no face, figure or lip-sync.
- It does not track links between projects. It says so instead of guessing.
- It has no wake word, continuous listening, background work or scheduled jobs.
- It is developed and tested on macOS only.
- The test suite uses invented data, fake audio devices and fake models. It checks the logic and the safety rules, not how well real microphones, speech recognition, models or phones perform. The phone view has not been tested on a real phone.

This repository contains no integrations with other tools or services.

## Quick start

You need a Mac with Python 3.9 or later. The core has nothing else to install.

```sh
python3 -m kaguya init              # creates your private data folder, ~/.kaguya
python3 -m kaguya_desktop --open    # opens Kaguya in your browser
```

## Try it with invented notes

This demo uses a temporary folder and a made-up project, so it touches neither your notes nor `~/.kaguya`. Run it from the repository folder.

```sh
DEMO="$(mktemp -d)"
mkdir "$DEMO/notes"
cat > "$DEMO/notes/plan.md" <<'EOF'
# Harbor Survey

Status: field work is under way
Decision: use the north pier as the reference point
Blocker: waiting for the boat permit

- [ ] Book the survey boat
- [ ] Write the tide table summary
EOF

python3 -m kaguya --data-dir "$DEMO/data" init
python3 -m kaguya --data-dir "$DEMO/data" source approve "$DEMO/notes"
python3 -m kaguya --data-dir "$DEMO/data" project add "Harbor Survey" --source "$DEMO/notes"
python3 -m kaguya --data-dir "$DEMO/data" mode on
python3 -m kaguya --data-dir "$DEMO/data" refresh "$DEMO/notes"
```

The refresh asks you to type the folder name, `notes`, and then to confirm each stage with `y`. It ends with two tasks and three facts waiting for your review. Open the desktop:

```sh
python3 -m kaguya_desktop --data-dir "$DEMO/data" --open
```

Approve the items in the Review Queue, then ask "What is blocking Harbor Survey?". The answer cites the line in `plan.md`. Press Ctrl-C to stop, and delete the temporary folder when you are done.

## Optional parts

All three are off until you turn them on. [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) has the steps.

| Part | What you supply | What it adds |
| --- | --- | --- |
| [Local model](docs/GETTING_STARTED.md#optional-a-local-language-model) | `llama-cpp-python` and a GGUF model file, such as Qwen3-4B | Help with unfamiliar wording and natural phrasing |
| [Voice](docs/GETTING_STARTED.md#optional-voice) | Vosk with an English model, and `pyobjc-framework-AVFoundation` | Push to talk and spoken answers. Spoken answers to typed questions also work without a microphone |
| [Phone view](docs/GETTING_STARTED.md#optional-the-core-on-your-phone) | A phone on the same trusted Wi-Fi | The animated core and its state, started with `--phone-core` |

The guide also covers approving a folder, the optional model and voice, the phone view, privacy and reporting problems.

## Tests

```sh
python3 -m unittest discover -s tests -t . -v
```

## License

Kaguya is licensed under the [Apache License 2.0](LICENSE). Models, voices and packages that you install yourself have their own licenses.
