"""The phone presence view: Kaguya's core on a phone, and nothing else (opt-in, read-only).

``python3 -m kaguya_desktop --phone-core`` starts the usual desktop on 127.0.0.1 and, beside it,
this second, much smaller listener on one private address of the Mac. The desktop itself is
never opened to the network: the two share no route, token, handler or socket.

Routes, all of them (GET only)::

    /phone-core/<token>            redirects to the same address with a final slash
    /phone-core/<token>/           the page
    /phone-core/<token>/<asset>    one of the five files in ``ASSETS``
    /phone-core/<token>/state      {"state": one of STATES, "sequence": a rising number}

- **Files** are read once, at start, from a fixed list. A request never opens, names or lists a
  file, so there is no path to escape from.
- **The state** comes from ``Mirror``, which keeps one word out of the presentation events the
  voice session already sends to the desktop's core. It keeps no other field of an event.
- **The token** is made for one run, lasts ``LIFETIME`` seconds and is compared in constant time.
  Nothing is logged, and every refusal looks the same.
- **The address** must be a private IPv4 address of a real network interface. A client outside
  that interface's own network is dropped, and so is a request for another Host.

**One thread, for its whole life.** ``model_provider.Guard`` counts the process's threads around
every model and speech call and refuses a result when one was added. A thread per request, as in
the desktop's own server, would let a phone's request spoil an answer. So this listener serves
all its connections itself, on one thread, and waits without a timeout when there is none.
"""

from __future__ import annotations

import ctypes
import hmac
import ipaddress
import json
import os
import secrets
import selectors
import sys
import threading
import time
from pathlib import Path
from socketserver import TCPServer
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from kaguya import voice as voice_layer
from kaguya.permissions import SourcePolicy

PREFIX = "/phone-core/"
LIFETIME = 60 * 60.0        # the token's life, in seconds
ERROR_SECONDS = 3.0         # an error is over at once in the session; long enough here to be seen
MAX_CONNECTIONS = 12
MAX_REQUEST = 8 * 1024      # a whole request head
REQUEST_SECONDS = 5.0       # to send a request and take its answer; then the connection is dropped
STATES = (voice_layer.IDLE, voice_layer.LISTENING, voice_layer.THINKING, voice_layer.SPEAKING,
          voice_layer.CONFIRMING, voice_layer.PAUSED, voice_layer.ERROR)

HERE = Path(__file__).resolve().parent
ASSETS: Dict[str, Tuple[Path, str]] = {
    "": (HERE / "phone" / "index.html", "text/html; charset=utf-8"),
    "phone.css": (HERE / "phone" / "phone.css", "text/css; charset=utf-8"),
    "phone.js": (HERE / "phone" / "phone.js", "text/javascript; charset=utf-8"),
    "gl.js": (HERE / "static" / "core" / "gl.js", "text/javascript; charset=utf-8"),
    "core.js": (HERE / "static" / "core" / "core.js", "text/javascript; charset=utf-8"),
    "core-mark.svg": (HERE / "static" / "core-mark.svg", "image/svg+xml; charset=utf-8"),
}
JSON = "application/json; charset=utf-8"
HEADERS = (
    "Cache-Control: no-store",
    "Connection: close",
    "X-Content-Type-Options: nosniff",
    "Referrer-Policy: no-referrer",
    "Permissions-Policy: camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'",
)
WORDS = {200: "OK", 308: "Permanent Redirect", 403: "Forbidden", 404: "Not Found"}


class PhoneRefused(Exception):
    """The phone view can't start safely; the message says why and what to do."""


# --- which address -----------------------------------------------------------------------------

class Interface(NamedTuple):
    name: str
    address: str
    network: ipaddress.IPv4Network


PRIVATE = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_UP, _LOOPBACK, _POINT_TO_POINT = 0x1, 0x8, 0x10
_AF_INET = 2


class _Ifaddrs(ctypes.Structure):
    pass


_Ifaddrs._fields_ = [("next", ctypes.POINTER(_Ifaddrs)), ("name", ctypes.c_char_p),
                     ("flags", ctypes.c_uint), ("addr", ctypes.c_void_p),
                     ("netmask", ctypes.c_void_p), ("dstaddr", ctypes.c_void_p),
                     ("data", ctypes.c_void_p)]


def _ipv4(pointer: Optional[int]) -> Optional[str]:
    """The address in a macOS ``sockaddr``: length, family, port, four bytes. A netmask may be
    cut short, and what is missing is zero."""
    if not pointer:
        return None
    length = ctypes.string_at(pointer, 1)[0]
    raw = ctypes.string_at(pointer, min(length, 8)).ljust(8, b"\0")
    return ".".join(str(b) for b in raw[4:8])


def interfaces() -> List[Interface]:
    """This Mac's Ethernet and Wi-Fi interfaces that are up and have a private IPv4 address.
    It asks the system for its own list: no request leaves the computer. A VPN, a
    virtual interface and the loopback are not among them."""
    if sys.platform != "darwin":
        raise PhoneRefused("The phone view runs only on macOS, where Kaguya can tell which "
                           "network interface it would use.")
    libc = ctypes.CDLL(None, use_errno=True)
    head = ctypes.POINTER(_Ifaddrs)()
    if libc.getifaddrs(ctypes.byref(head)) != 0:
        raise PhoneRefused("macOS did not list its network interfaces.")
    found: List[Interface] = []
    try:
        item = head
        while item:
            i = item.contents
            item = i.next
            name = (i.name or b"").decode("ascii", "replace")
            if (not i.addr or not name.startswith("en") or not i.flags & _UP
                    or i.flags & (_LOOPBACK | _POINT_TO_POINT)
                    or ctypes.string_at(i.addr, 2)[1] != _AF_INET):
                continue
            address, mask = _ipv4(i.addr), _ipv4(i.netmask)
            try:
                network = ipaddress.ip_network(f"{address}/{mask}", strict=False)
            except ValueError:
                continue
            if any(ipaddress.ip_address(address) in p for p in PRIVATE):
                found.append(Interface(name, address, network))
    finally:
        libc.freeifaddrs(head)
    return found


def choose(wanted: Optional[str] = None, found: Optional[List[Interface]] = None) -> Interface:
    """The one interface to listen on, or ``PhoneRefused``: never a guess between several, and
    never every interface."""
    found = interfaces() if found is None else found
    if not found:
        raise PhoneRefused("This Mac has no private Wi-Fi or Ethernet address now. Join the "
                           "Wi-Fi network your phone uses, then try again.")
    listed = ", ".join(f"{i.address} ({i.name})" for i in found)
    if wanted is not None:
        for i in found:
            if i.address == wanted:
                return i
        raise PhoneRefused(f"{wanted} is not a private Wi-Fi or Ethernet address of this Mac. "
                           f"It has: {listed}.")
    if len(found) > 1:
        raise PhoneRefused("This Mac is on more than one local network, and Kaguya won't guess "
                           f"which one your phone uses: {listed}. Start again with "
                           "--phone-address and one of these addresses.")
    return found[0]


# --- what the core shows -------------------------------------------------------------------------

class Mirror:
    """The state the desktop's core shows for the voice session, as one word. Its ``note`` is
    called with each event the session emits; it keeps the word and forgets the event."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()      # held for a few assignments only
        self._state = voice_layer.IDLE
        self._error_until = 0.0
        self._shown = voice_layer.IDLE
        self._sequence = 1

    def note(self, event: Dict[str, Any]) -> None:
        state, phase, reason = event.get("state"), event.get("phase"), event.get("reason")
        if state not in STATES:
            return
        with self._lock:
            if phase == "start":
                if state == voice_layer.ERROR:
                    self._error_until = self._clock() + ERROR_SECONDS
                    self._state = voice_layer.IDLE
                else:
                    if state not in (voice_layer.IDLE, voice_layer.PAUSED):
                        self._error_until = 0.0      # a new request ends the error's look
                    # a paused session is Secretary Mode's doing, which ``read`` is told itself
                    self._state = voice_layer.IDLE if state == voice_layer.PAUSED else state
            elif phase == "progress" and state == voice_layer.SPEAKING:
                if reason == "paused":               # speech held part-way: nothing moves
                    self._state = voice_layer.PAUSED
                elif reason == "resumed":
                    self._state = voice_layer.SPEAKING
            self._show(self._now())

    def _now(self) -> str:
        if self._state == voice_layer.IDLE and self._clock() < self._error_until:
            return voice_layer.ERROR
        return self._state

    def _show(self, state: str) -> None:
        if state != self._shown:
            self._shown = state
            self._sequence += 1

    def read(self, secretary_mode: bool) -> Dict[str, Any]:
        """Everything the phone is ever told."""
        with self._lock:
            self._show(self._now() if secretary_mode else voice_layer.PAUSED)
            return {"state": self._shown, "sequence": self._sequence}


# --- the listener ----------------------------------------------------------------------------------

class _Connection:
    __slots__ = ("sock", "received", "reply", "until")

    def __init__(self, sock, until: float):
        self.sock, self.until = sock, until
        self.received = b""
        self.reply: Optional[memoryview] = None


class PhoneServer:
    """The restricted listener. ``start`` runs it on its one thread; ``close`` ends it, its
    connections and its token."""

    def __init__(self, policy: SourcePolicy, mirror: Mirror, interface: Interface, port: int = 0,
                 lifetime: float = LIFETIME, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time):
        address = ipaddress.ip_address(interface.address)
        if address.version != 4 or not (address.is_loopback or any(address in p for p in PRIVATE)):
            raise PhoneRefused(f"{interface.address} is not a private address of this Mac.")
        self.policy, self.mirror, self.interface = policy, mirror, interface
        self.clock, self.wall = clock, wall
        self.files = {name: (path.read_bytes(), kind) for name, (path, kind) in ASSETS.items()}
        try:
            # only bound and listening: TCPServer's own request loop and handler are not used
            self._listener = TCPServer((interface.address, port), None)  # type: ignore[arg-type]
        except OSError as exc:
            raise PhoneRefused(f"Kaguya could not listen on {interface.address} "
                               f"({exc.strerror or 'refused by macOS'}).")
        self._listener.socket.setblocking(False)
        self.token: Optional[str] = secrets.token_urlsafe(32)
        # both clocks: a Mac's monotonic clock stands still while it sleeps
        self._ends = (clock() + lifetime, wall() + lifetime)
        self._wake_read, self._wake_write = os.pipe()
        self._stopping = False
        self._open: Dict[int, _Connection] = {}
        self._thread: Optional[threading.Thread] = None

    @property
    def port(self) -> int:
        return self._listener.server_address[1]

    @property
    def host(self) -> str:
        return f"{self.interface.address}:{self.port}"

    @property
    def url(self) -> str:
        return f"http://{self.host}{PREFIX}{self.token}/"

    def expired(self) -> bool:
        if self.token is not None and (self.clock() >= self._ends[0] or self.wall() >= self._ends[1]):
            self.token = None               # for good: a clock set back doesn't revive it
        return self.token is None

    # --- one request ------------------------------------------------------------------------------

    def answer(self, head: bytes) -> bytes:
        """The whole reply to one request head. Every refusal before the token is known to be
        right is the same, so nothing can be learned from it."""
        refused = self._reply(403, b'{"error":"refused"}', JSON)
        try:
            lines = head.decode("ascii").split("\r\n")
            method, target, version = lines[0].split(" ")
        except ValueError:                  # not ASCII, or not a request line
            return refused
        hosts = [v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:]) if k.lower() == "host"]
        if method != "GET" or not version.startswith("HTTP/1.") or hosts != [self.host]:
            return refused
        given, slash, name = target[len(PREFIX):].partition("/")
        expected = "" if self.expired() else str(self.token)
        right = hmac.compare_digest(given.encode(), expected.encode())
        if not (right and expected and target.startswith(PREFIX)):
            return refused
        if not slash:                       # so that the page's own files resolve beneath it
            return self._reply(308, b"", "text/plain", f"Location: {PREFIX}{expected}/")
        if name == "state":
            body = json.dumps(self.mirror.read(self._secretary_mode())).encode()
            return self._reply(200, body, JSON)
        if name in self.files:
            return self._reply(200, *self.files[name])
        return self._reply(404, b'{"error":"not found"}', JSON)

    def _secretary_mode(self) -> bool:
        try:
            return self.policy.secretary_mode
        except Exception:
            return False                    # unreadable: shown as paused, never as active

    @staticmethod
    def _reply(status: int, body: bytes, kind: str, *extra: str) -> bytes:
        head = [f"HTTP/1.1 {status} {WORDS[status]}", f"Content-Type: {kind}",
                f"Content-Length: {len(body)}", *HEADERS, *extra]
        return ("\r\n".join(head) + "\r\n\r\n").encode("ascii") + body

    # --- the one loop -----------------------------------------------------------------------------

    def start(self) -> "PhoneServer":
        self._thread = threading.Thread(target=self.serve, name="kaguya-phone", daemon=True)
        self._thread.start()
        return self

    def serve(self) -> None:
        """Serve until ``close``. With no connection open it waits without a timeout."""
        with selectors.DefaultSelector() as ready:
            ready.register(self._listener.socket, selectors.EVENT_READ)
            ready.register(self._wake_read, selectors.EVENT_READ)
            while not self._stopping:
                soonest = min((c.until for c in self._open.values()), default=None)
                wait = None if soonest is None else max(0.0, soonest - time.monotonic())
                for key, _ in ready.select(wait):
                    if key.fileobj is self._listener.socket:
                        self._accept(ready)
                    elif key.fd in self._open:
                        self._step(ready, self._open[key.fd])
                for c in [c for c in self._open.values() if c.until <= time.monotonic()]:
                    self._drop(ready, c)
            for c in list(self._open.values()):
                self._drop(ready, c)

    def _accept(self, ready) -> None:
        try:
            sock, peer = self._listener.socket.accept()
        except OSError:
            return
        if (len(self._open) >= MAX_CONNECTIONS
                or ipaddress.ip_address(peer[0]) not in self.interface.network):
            sock.close()
            return
        sock.setblocking(False)
        self._open[sock.fileno()] = _Connection(sock, time.monotonic() + REQUEST_SECONDS)
        ready.register(sock, selectors.EVENT_READ)

    def _step(self, ready, c: _Connection) -> None:
        """Take or send what is ready now; never wait."""
        try:
            if c.reply is None:
                data = c.sock.recv(MAX_REQUEST)
                c.received += data
                if not data or len(c.received) > MAX_REQUEST:
                    return self._drop(ready, c)
                if b"\r\n\r\n" not in c.received:
                    return
                c.reply = memoryview(self.answer(c.received.partition(b"\r\n\r\n")[0]))
                c.received = b""
                ready.modify(c.sock, selectors.EVENT_WRITE)
            c.reply = c.reply[c.sock.send(c.reply):]
            if not c.reply:
                self._drop(ready, c)
        except BlockingIOError:
            return
        except Exception:                   # this connection only; nothing is printed or kept
            self._drop(ready, c)

    def _drop(self, ready, c: _Connection) -> None:
        self._open.pop(c.sock.fileno(), None)
        ready.unregister(c.sock)
        c.sock.close()

    def close(self) -> None:
        """End the token, the loop and every connection. Safe to call twice."""
        self.token = None
        if self._stopping:
            return
        self._stopping = True
        os.write(self._wake_write, b"x")
        if self._thread is not None:
            self._thread.join(REQUEST_SECONDS)
        self._listener.server_close()
        os.close(self._wake_read)
        os.close(self._wake_write)
