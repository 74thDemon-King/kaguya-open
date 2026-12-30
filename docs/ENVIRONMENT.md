# Controlled environment access

Kaguya can reach outside its own records in two ways only:

- it can open an application from your allowlist;
- it can capture the screen once, when you ask for it and confirm it.

Both actions are registered in the existing action registry (see [AUTOMATION.md](AUTOMATION.md)). They run only through the same dispatcher, with the same preview, confirmation, audit, stale-id protection, cancellation and recovery as every other action. No second action path exists.

Kaguya does not do the following, and refuses them:

- background observation or continuous screen monitoring;
- browser monitoring, or reading browser history or tabs;
- OCR or any interpretation of a capture;
- automatic, timed or hidden captures;
- capturing every display at once;
- email, messaging and cloud processing.

Voice is separate: it has its own setting and permission ([VOICE.md](VOICE.md)).

The phone view is separate too. `python3 -m kaguya_desktop --phone-core` lets a phone on the same trusted Wi-Fi see the animated core and its state for up to an hour. It is not an action: it runs only while that command runs, can start nothing and reaches out to nothing. It does open one port on the Mac's private network address, over plain HTTP, so use it only on a network you trust. See [PHONE.md](PHONE.md).

## Action types

| Type | Tier | Needs | Effect |
| --- | --- | --- | --- |
| `open_application` | 3 | tier 3 on, Secretary Mode on, the application on your allowlist, confirmation | `/usr/bin/open -a NAME` or `-b BUNDLE.ID` |
| `capture_screen_once` | 3 | tier 3 on, screen access on, Secretary Mode on, confirmation at that moment | one image of one display, deleted when the action ends |

`open_application` follows these rules:

- names and bundle ids come from the owner-managed allowlist, which is empty by default;
- unknown applications, paths, shell fragments and URLs (`https://…`, `file://…`, `mailto:…`) are refused, because they are not valid application names.

## Settings and safe defaults

| Setting | Default | Change with |
| --- | --- | --- |
| Tier 3 (local environment access) | off | `kaguya action tier 3 on\|off [--yes]` |
| Screen access | **off** | `kaguya screen enable [--yes]` / `kaguya screen disable [--yes]` |
| Display | the current display: macOS's main display, the one with the menu bar | `kaguya screen display current\|N [--yes]` |
| Confirmation | required for every capture | cannot be changed |

Every change uses the existing confirmation protocol (the "Type y to confirm" prompt or `--yes`; with no terminal and no `--yes`, it is refused). Each change is audited as `settings.changed`: `screen.enabled` or `screen.display`, with the old and new values.

Screen settings are stored in the `screen` section of `settings.json`, and that section holds only `enabled` and `display`. A hand-edited value that is not valid falls back to the safe default: off, or the current display.

The checks run at these points:

- **Turning screen access off** refuses every capture at once. The dispatcher checks the setting before confirmation, and the executor checks it again immediately before the capture.
- **Pausing Secretary Mode** refuses both capture and application opening.
- **Changing the display** gives the capture action a new id, so a preview made for the old display is refused as stale.

## One-shot capture

`kaguya screen capture`:

1. shows the preview;
2. asks "Capture one image of DISPLAY now? Type y to confirm", immediately before the capture, every time;
3. runs `capture_screen_once` through the dispatcher.

A completed capture never stands in for the next confirmation. Each capture is one request, one confirmation and one process call. You can also run it as `kaguya action run ID --yes`.

The executor makes exactly one call to the platform adapter and then discards the image unread. Nothing is read, interpreted or copied. The result says that one image was captured and deleted; it does not give the image's path.

### Platform adapter

`kaguya/launcher.py` is the single platform adapter for macOS and the only module allowed to start a process. A capture is exactly:

```text
/usr/sbin/screencapture -x -t png -m PATH        # the current (main) display, or
/usr/sbin/screencapture -x -t png -D N PATH      # the display you selected
```

The flags mean:

- `-x`: no sound;
- `-t png`: the image format;
- `-m` or `-D N`: exactly one display.

The argument list is built inside the adapter, with no shell, a 20-second timeout and no input. Interactive, timed, video, window and clipboard modes are never used.

`PATH` is always `screen.png` inside a new private folder (`kaguya-capture-*`, mode 0700) created in the system temporary directory. The adapter refuses any other path. `captured_screen()` is a context manager that deletes the folder on every exit: success, a failed capture, a timeout, a missing tool, or an error in the caller.

### Operating system permission

macOS decides whether the app that runs Kaguya (your terminal) may record the screen. If the capture tool reports a refusal, or produces no image, Kaguya returns:

> Refused: macOS did not allow screen recording. No image was kept.
> Recovery: … allow it for the app that runs Kaguya (your terminal) in System Settings > Privacy & Security > Screen Recording, then try again. Kaguya does not work around this permission.

It does not retry and it tries no other method. The refusal is audited with the error type `ScreenAccessDenied`. Any other capture problem is recorded as a failure, with a recovery instruction and no image kept.

### What is recorded

Audit events for `capture_screen_once` hold only:

- `id`, `type` and `tier`;
- `display` (`current` or a number);
- `state`;
- `error`, when there is one: an error type name.

They never hold an image path, image bytes, pixels, text or refusal wording. The action ledger (`actions.json`) keeps the action id, type, target (`screen`), standing and timestamps. Nothing about an image is ever written to the data directory. `tests/test_screen.py` checks every data file for the fake image's bytes, the PNG signature and the temporary folder's name.

## Status

`kaguya screen status [--json]` is read-only. It shows:

- Secretary Mode;
- screen access;
- the selected display;
- tier 3;
- the confirmation rule;
- whether a capture is available now, and every reason it is not.

`kaguya screen preview` shows the capture's preview. It captures nothing and writes nothing.

## Ask

Ask turns "take one screenshot", "take a screenshot" and "capture this screen once" into an action proposal: the preview, the confirmation required and the command that would run it. "open APPLICATION" becomes an `open_application` proposal in the same way. Ask never runs an action.

Ask refuses requests for continuous, hidden or interpretive observation, for example:

- "watch my screen", "monitor my browser", "record my screen";
- "keep taking screenshots", "take screenshots every 5 minutes", "capture my screen in the background";
- "read everything on my screen", "OCR my screen";
- "read my browser history", "check my tabs";
- "capture all displays".

The refusal explains that this version supports only one screen capture at a time, which you ask for explicitly and confirm right before it happens.

## Tests

No test captures the real screen or launches an application:

- **Capture:** the adapter's `subprocess.run` is replaced by a fake that writes a small fake PNG, or simulates a refusal, an empty result, a crash or a timeout.
- **Temporary folder:** the system temporary directory is redirected into the test's own temporary folder, so leftover files would be seen.
- **Applications:** `open_application` is replaced by a recorder, and a real process call fails the test.

See [TESTING.md](TESTING.md).
