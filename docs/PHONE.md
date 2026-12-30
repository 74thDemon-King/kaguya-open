# Phone presence view

Shows Kaguya's animated core on a phone on the same Wi-Fi. It is a picture of what Kaguya is doing, not a mobile version of the interface.

**Not yet tested on a real phone.** The page has been checked in headless Chrome at phone sizes, and the listener on `127.0.0.1` only. Safari on an iPhone, Chrome on Android and a real Wi-Fi network are unverified.

## Use it

```sh
python3 -m kaguya_desktop --phone-core          # add --open and --data-dir as usual
```

1. Join the Mac and the phone to the same **trusted** Wi-Fi.
2. Run the command. The terminal prints the usual desktop address, then the phone's:
   `http://<the Mac's private address>:<port>/phone-core/<token>/`
3. Type or send that address to the phone and open it in Safari or Chrome. Treat it like a password for the next hour.
4. Press Ctrl-C in the terminal to stop the desktop and the phone view together.

macOS may ask whether Python may accept incoming connections. The phone can connect only if you allow it.

If the Mac is on more than one private network, Kaguya does not choose for you. It lists the addresses and stops. Run it again with `--phone-address ADDRESS`.

Without `--phone-core` nothing changes: no phone view exists and the desktop listens on `127.0.0.1` only. With it, the desktop still listens on `127.0.0.1` only. The phone view is a second, separate listener.

## What the phone can see

The page holds the core, the name Kaguya, the state in words, and whether the Mac is reachable. It asks for the state once a second while it is visible, one request at a time. The reply has two fields and never any other:

```json
{"state": "thinking", "sequence": 12}
```

| Field | Values |
| --- | --- |
| `state` | `idle`, `listening`, `thinking`, `speaking`, `confirming`, `paused` or `error` |
| `sequence` | a whole number that rises when the state changes |

- The states are the voice session's own (`kaguya/voice.py`), taken from the events that already drive the desktop's core. **They follow voice requests.** A question typed in Ask shows on the phone only if its answer is spoken.
- `paused` means that Secretary Mode is off or cannot be read, or that speech is on hold.
- An error stays for 3 seconds, so that it can be seen. No reason for it is sent.
- There is no progress value, because the state contract has no measured progress.

The state itself says something: someone with the address can tell when you are talking to Kaguya.

## What it cannot do

There is no chat, text input, microphone, speaker, model, source, project, commitment, fact, action, setting, privacy or audit route on this listener, and none of the desktop's routes. It accepts `GET` for these paths only:

| Path | Answer |
| --- | --- |
| `/phone-core/<token>` | redirect to the same address with a final `/` |
| `/phone-core/<token>/` | the page |
| `/phone-core/<token>/phone.css`, `phone.js`, `gl.js`, `core.js`, `core-mark.svg` | the page's own files |
| `/phone-core/<token>/state` | the two fields above |

Everything else is refused: 403 without the right token, 404 with it. The files are read once at launch from a fixed list, so a request can never name, list or open another file.

## Token and lifetime

- The token is 256 random bits, new at every launch, kept in memory only and compared in constant time.
- It ends after 60 minutes, or when Kaguya stops. It cannot be renewed; start Kaguya again for a new one.
- Kaguya logs no phone request. The address is printed once, in your terminal, and nothing is written to the data directory. The phone's browser may keep the address in its history; it is useless once the token has ended.

## Security limits

- **The connection is plain HTTP.** Others on the same Wi-Fi may be able to read the address and the state as they pass. Use it only on a network you trust, never on public or guest Wi-Fi.
- Anyone on that network who has the address can watch the state until the token ends. There is no list of allowed phones.
- The listener binds to one private address of one Ethernet or Wi-Fi interface, never `0.0.0.0`. It drops clients outside that interface's network and refuses any other `Host`. It cannot tell whether a private network is trustworthy, or whether your router forwards ports to it.
- If there is no such address, or on a system other than macOS, Kaguya explains why and does not start at all.
- It allows 12 connections, 8 KiB and 5 seconds per request, all on one thread. Someone on the network could still keep it busy. The desktop does not depend on it.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| "Disconnected from Kaguya … Trying again" | The phone cannot reach the Mac. Check that the Mac is awake, Kaguya is running and both are on the same Wi-Fi. The page reconnects by itself. |
| "Disconnected from Kaguya … This link has ended" | The token expired. Stop Kaguya, start it again and open the new address. |
| `{"error":"refused"}` instead of the page | The address is incomplete, or from an earlier launch. Use the newest one. |
| The page never loads | Allow incoming connections for Python in the macOS firewall. Guest networks and some routers keep devices apart; use another trusted network. A VPN on either device can also block it. |
| It worked, then the Mac changed network | The view stays on its first address. Start Kaguya again. |
| "The phone view did not start" | Follow the sentence after it: join a Wi-Fi network, or choose an address. |
| The phone's screen turns off | The page does not keep the phone awake. Change Auto-Lock on the phone if you want it to stay on. |
| The core stands still | It rests while Kaguya is paused or disconnected, and when the phone asks for reduced motion. The words still change. |

## How it works

`kaguya_desktop/phone.py` holds the listener and `Mirror`, which keeps one word out of each presentation event. `kaguya_desktop/phone/` holds the page. It uses the desktop's own renderer files (`static/core/gl.js` and `core.js`), so there is no second renderer and no second state machine.

The listener uses one fixed thread and waits without a timer. That matters: the model and speech guards refuse a result when a thread appeared during the call, so a thread for each phone request could spoil an answer.

Tests: `tests/test_phone_core.py` ([TESTING.md](TESTING.md)).
