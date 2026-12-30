"""python3 -m kaguya_desktop [--data-dir DIR] [--port N] [--open] [--phone-core]"""

from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path

from kaguya import voice_mainloop
from kaguya.cli import default_data_dir
from kaguya.permissions import SourcePolicy
from kaguya.store import Store

from . import phone
from .server import serve


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="kaguya_desktop",
                                     description="Kaguya desktop interface (local only)")
    parser.add_argument("--data-dir", type=Path, help="where Kaguya keeps its records")
    parser.add_argument("--port", type=int, default=0, help="loopback port (default: random)")
    parser.add_argument("--open", action="store_true", help="open it in the default browser")
    parser.add_argument("--phone-core", action="store_true",
                        help="also show the animated core, and only it, to a phone on the same "
                             "trusted Wi-Fi, for one hour")
    parser.add_argument("--phone-address", metavar="ADDRESS",
                        help="with --phone-core: which of this Mac's private addresses to use")
    args = parser.parse_args(argv)
    if args.phone_address and not args.phone_core:
        parser.error("--phone-address needs --phone-core")
    data_dir = args.data_dir or default_data_dir()
    try:                    # before anything is served: no safe address, no start
        interface = phone.choose(args.phone_address) if args.phone_core else None
        server = serve(data_dir, args.port)
        view = None
        if interface is not None:
            server.mirror = phone.Mirror()
            try:            # its own store: the two servers' threads never share a file lock
                view = phone.PhoneServer(SourcePolicy(Store(Path(data_dir))), server.mirror,
                                         interface)
            except phone.PhoneRefused:
                server.server_close()
                raise
    except phone.PhoneRefused as exc:
        print(f"The phone view did not start. {exc}", file=sys.stderr)
        return 2
    print("Kaguya is available only on this Mac, at this private address:")
    print(f"  {server.url}")
    print("It reads stored data; it never reads source folders. Press Ctrl-C to stop.", flush=True)
    if view is not None:
        view.start()
        print("\nPhone view of the core, on this network only:")
        print(f"  {view.url}")
        print("Open it on a phone on the same trusted Wi-Fi. It shows the core and its state, "
              "nothing else.\nAnyone on this network who has the address can see that. It stops "
              f"working after {int(phone.LIFETIME // 60)} minutes,\nor when you press Ctrl-C.",
              flush=True)
    if args.open:
        import webbrowser  # opens the local address only
        webbrowser.open(server.url)
    # The HTTP server runs on its own thread; the main thread lends its run loop to one
    # speech render at a time (macOS delivers AVSpeech's render to the main run loop only)
    # and otherwise waits, idle. See kaguya/voice_mainloop.py and docs/VOICE.md.
    loop = voice_mainloop.MainLoop().install()
    serving = threading.Thread(target=_serve, args=(server, loop), name="kaguya-http", daemon=True)
    serving.start()
    try:
        loop.serve()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        if view is not None:
            view.close()
        loop.uninstall()
        server.shutdown()
        server.server_close()
    return 0


def _serve(server, loop) -> None:
    try:
        server.serve_forever()
    finally:
        loop.stop()          # the server stopped on its own: the main thread ends too


if __name__ == "__main__":
    sys.exit(main())
