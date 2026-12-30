# Getting started with Kaguya

Kaguya is a local-first, privacy-preserving secretary prototype. It runs entirely on your own computer. This guide takes you from a fresh copy to a running desktop window, then through the optional parts: a local language model, voice, and the core on your phone.

Kaguya never downloads a model, installs a package or opens a folder on its own. Every such step below is one you run yourself.

## What you need

| | |
| --- | --- |
| Computer | A Mac. Development and testing happen on macOS only. Linux is untested, and Windows is not supported |
| Python | 3.9 or later. Tested with 3.9 |
| Browser | A current browser with WebGL2 for the animated core. Without WebGL2, the page still works and shows a plain view |
| Packages | None for Kaguya itself. The local model and voice each need optional packages |

## Install and check

```sh
git clone https://github.com/74thDemon-King/kaguya-open kaguya
cd kaguya
python3 -m kaguya --help
```

Run the tests:

```sh
python3 -m unittest discover -s tests -t . -v
```

They use invented data in temporary folders, fake audio devices and fake models. They don't touch your own Kaguya data. Tests that need Google Chrome or real devices are skipped unless you turn them on. To run the browser tests, with Chrome in `/Applications`:

```sh
KAGUYA_BROWSER_TESTS=1 python3 -m unittest discover -s tests -t . -v
```

## First launch

```sh
python3 -m kaguya init              # creates your private data folder, ~/.kaguya
python3 -m kaguya_desktop --open    # opens Kaguya in your default browser
```

The terminal prints an address that works only on this Mac. It contains a private token that changes at every launch, so don't share it. Press Ctrl-C in the terminal to stop.

For a short tour with a made-up project, follow [Try it with invented notes](../README.md#try-it-with-invented-notes). To look around an empty Kaguya without creating `~/.kaguya`, use a temporary folder:

```sh
DEMO="$(mktemp -d)"
python3 -m kaguya --data-dir "$DEMO" init
python3 -m kaguya_desktop --data-dir "$DEMO" --open
```

## Give Kaguya something to know

Kaguya starts with access to nothing. You approve one folder at a time, and you review what it finds before it keeps anything. Begin with a small folder of Markdown notes that holds nothing sensitive.

```sh
python3 -m kaguya source approve ~/path/to/notes   # records your approval; reads nothing
python3 -m kaguya mode on                          # Secretary Mode: allows reading approved folders
python3 -m kaguya refresh ~/path/to/notes          # previews each stage and asks before saving
python3 -m kaguya queue                            # what is waiting for your review
python3 -m kaguya mode off                         # stops all reading
```

`python3 -m kaguya source revoke ~/path/to/notes` withdraws the approval. [REFRESH.md](REFRESH.md) explains each stage.

## Optional: a local language model

Without a model, Kaguya answers from fixed rules. A model only helps with language: it can recognise unfamiliar wording, rephrase an answer that already has evidence, and word small talk. It cannot approve, decide or run anything.

You supply the model. Qwen3-4B in GGUF format (`Q4_K_M`, about 2.5 GB) is the one used in development.

1. Install the runtime for the same Python that runs Kaguya. It may need Apple's Xcode Command Line Tools.

   ```sh
   python3 -m pip install --user llama-cpp-python
   ```

2. Download a GGUF file yourself from its publisher. Read its license and compare its published checksum.
3. Put it in Kaguya's private models folder. It must be the real file, not a link.

   ```sh
   mkdir -p -m 700 ~/.kaguya/models
   mv ~/Downloads/YOUR-MODEL.gguf ~/.kaguya/models/
   ```

4. Turn it on:

   ```sh
   python3 -m kaguya model provider llama_cpp --yes
   python3 -m kaguya model file YOUR-MODEL.gguf --yes
   python3 -m kaguya model enable --yes
   python3 -m kaguya model status
   ```

`python3 -m kaguya model disable --yes` turns it off. [MODEL.md](MODEL.md) has the details.

## Optional: voice

Voice is push to talk. There is no wake word and no background listening. Vosk turns speech into text, and macOS's own voices speak the answers. Both run on your Mac.

1. Install the runtimes:

   ```sh
   python3 -m pip install --user vosk pyobjc-framework-AVFoundation
   ```

2. Download an English model, such as `vosk-model-small-en-us-0.15`, from the Vosk project's website. Check its license, unzip it, and move the whole folder into `~/.kaguya/models/`.
3. Turn voice on:

   ```sh
   python3 -m kaguya voice enable --yes
   python3 -m kaguya voice stt vosk --yes
   python3 -m kaguya voice vosk-model vosk-model-small-en-us-0.15 --yes
   python3 -m kaguya voice tts avspeech --yes
   python3 -m kaguya voice status
   ```

4. Start the desktop, turn Secretary Mode on and press **Start Listening**. macOS asks for microphone permission the first time. The permission belongs to the app that runs Python, such as Terminal.

To use spoken answers without a microphone, skip Vosk and set only `voice enable` and `voice tts avspeech`. [VOICE.md](VOICE.md) covers problems and recovery.

**If the model or voice shows as unavailable,** the packages are probably installed for a different Python. A virtual environment usually doesn't see packages installed with `--user`.

## Optional: the core on your phone

```sh
python3 -m kaguya_desktop --open --phone-core
```

The terminal prints a second address for a phone on the same Wi-Fi. The phone shows the animated core and its state, and nothing else: no chat, notes, microphone or controls. The address stops working after an hour, or when you press Ctrl-C.

> **Use this only on Wi-Fi you trust.** The connection is plain HTTP. Anyone on the network who has the address can watch the core's state, and others may be able to read the traffic. Never use it on public, guest or shared Wi-Fi.

macOS may ask whether Python may accept incoming connections. The phone view has not yet been tested on a real phone. See [PHONE.md](PHONE.md).

## Your data

- **Where it is.** Everything Kaguya keeps is in `~/.kaguya`, or the folder you give with `--data-dir`. Only your user account can read it. It is not encrypted by Kaguya, so use FileVault if you want it encrypted on disk.
- **What it holds.** Settings, approved folders, reviewed facts and commitments, short excerpts you approved, and an audit log.
- **What is never stored.** Audio, transcripts, model prompts, model output and screen captures.
- **What leaves your Mac.** Nothing is sent to a cloud service. The phone view is the only part that listens on your network, and only while you run it with `--phone-core`.
- **Keep it out of Git.** Never put the data folder, model files or your own notes inside this repository.
- **Removing it.** Quit Kaguya, then delete the data folder yourself. This cannot be undone.

## Known limitations

- Kaguya answers a bounded set of questions about your approved notes. It is not general intelligence. It does not act on its own, learn from use or change itself.
- It understands plain Markdown patterns such as checkboxes, `Status:` and `Decision:` lines. It misses information written in other ways.
- English only.
- Real microphones, speech recognition accuracy, the wording quality of a real model and real phones have had little or no systematic testing. The test suite uses fakes for all of them.
- On a computer without a GPU, the core uses a simpler look and a lower frame rate.

## Reporting a problem

Please reproduce the problem with a temporary data folder and invented notes, as shown under [First launch](#first-launch). Then include:

- your macOS, Python and browser versions;
- the command you ran, and what you expected;
- the error message, after you have read it for private details. `KAGUYA_DEBUG=1` prints a full traceback, which contains folder paths.

**Do not attach** anything from `~/.kaguya`, the audit log, your notes, recordings, model files, a desktop or phone address with its token, or a screenshot that shows your own projects. If you find a security problem, don't post the details publicly. Ask the maintainer for a private way to send them.
