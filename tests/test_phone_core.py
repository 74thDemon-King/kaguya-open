"""The phone presence view: opt-in, one private address, one token, one word of state.

Everything runs on 127.0.0.1 with a temporary data directory and synthetic voice providers; the
real network address is never listened on. The browser classes (KAGUYA_BROWSER_TESTS=1) show the
real page in a frame of a phone's size. None of this shows that a real phone works.
"""

import contextlib
import http.client
import io
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from kaguya import voice as V
from kaguya.permissions import SourcePolicy
from kaguya.store import Store
from kaguya_desktop import __main__ as launcher, phone, server as desktop

from .test_render_study import BROWSER, CHROME
from .test_views import ViewCase
from .test_voice import FakeOutput
from .test_voice_desktop import ServerCase as VoiceServerCase

LOOPBACK = phone.Interface("lo0", "127.0.0.1", ipaddress.ip_network("127.0.0.0/8"))
WIFI = phone.Interface("en0", "192.168.7.20", ipaddress.ip_network("192.168.7.0/24"))
WIRED = phone.Interface("en5", "10.0.0.4", ipaddress.ip_network("10.0.0.0/24"))
FILES = Path(phone.__file__).resolve().parent / "phone"
HTML, CSS, JS = ((FILES / n).read_text() for n in ("index.html", "phone.css", "phone.js"))
JS_CODE = re.sub(r"/\*.*?\*/|//[^\n]*", "", JS, flags=re.S)
ACTIVE = ("listening", "thinking", "speaking", "confirming", "error")


def event(state, phase="start", **more):
    return dict({"event": f"voice.{state}", "state": state, "phase": phase, "correlation": ""}, **more)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class PhoneCase(ViewCase):
    def setUp(self):
        super().setUp()
        self.policy.set_secretary_mode(True)
        self.view = self.serve()

    def serve(self, **kw):
        view = phone.PhoneServer(self.policy, kw.pop("mirror", phone.Mirror()), LOOPBACK, **kw).start()
        self.addCleanup(view.close)
        return view

    def request(self, path, view=None, method="GET", host=None, body=None):
        view = view or self.view
        conn = http.client.HTTPConnection("127.0.0.1", view.port, timeout=5)
        conn.request(method, path, body=body, headers={"Host": host or view.host})
        r = conn.getresponse()
        raw = r.read()
        conn.close()
        return r, raw

    def path(self, name="", view=None):
        return f"/phone-core/{(view or self.view).token}/{name}"

    def state(self, view=None):
        r, raw = self.request(self.path("state", view), view)
        self.assertEqual(r.status, 200)
        return json.loads(raw)


class AddressTest(unittest.TestCase):
    def test_one_private_interface_is_used_and_several_are_never_guessed(self):
        self.assertEqual(phone.choose(None, [WIFI]), WIFI)
        with self.assertRaisesRegex(phone.PhoneRefused, "more than one local network.*--phone-address"):
            phone.choose(None, [WIFI, WIRED])
        self.assertEqual(phone.choose(WIRED.address, [WIFI, WIRED]), WIRED)

    def test_no_network_or_another_address_is_refused(self):
        with self.assertRaisesRegex(phone.PhoneRefused, "no private Wi-Fi"):
            phone.choose(None, [])
        for bad in ("0.0.0.0", "", "127.0.0.1", "8.8.8.8", "::", "192.168.7.21"):
            with self.assertRaises(phone.PhoneRefused):
                phone.choose(bad, [WIFI])

    def test_the_listener_never_takes_a_broad_or_public_address(self):
        policy = SourcePolicy(Store(Path(tempfile.gettempdir()) / "kaguya-none"))
        for bad in ("0.0.0.0", "8.8.8.8", "169.254.3.4", "224.0.0.1"):
            with self.assertRaises(phone.PhoneRefused):
                phone.PhoneServer(policy, phone.Mirror(),
                                  phone.Interface("en0", bad, ipaddress.ip_network(f"{bad}/32")))

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_the_real_list_holds_only_private_ethernet_and_wifi(self):
        with mock.patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            for i in phone.interfaces():
                self.assertTrue(i.name.startswith("en"))
                self.assertTrue(any(ipaddress.ip_address(i.address) in p for p in phone.PRIVATE))
                self.assertIn(ipaddress.ip_address(i.address), i.network)

    def test_other_platforms_are_refused(self):
        with mock.patch.object(phone.sys, "platform", "linux"):
            with self.assertRaisesRegex(phone.PhoneRefused, "only on macOS"):
                phone.interfaces()


class LauncherTest(ViewCase):
    """The real ``main``, with the loop replaced so that it returns at once."""

    def launch(self, *args, during=lambda: None, found=(LOOPBACK,)):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(launcher.voice_mainloop.MainLoop, "serve", lambda _self: during()), \
                mock.patch.object(phone, "interfaces", lambda: list(found)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = launcher.main(["--data-dir", str(self.data_dir), *args])
        return code, out.getvalue(), err.getvalue()

    def test_the_default_launch_has_no_phone_view(self):
        with mock.patch.object(phone, "PhoneServer", side_effect=AssertionError("not asked for")), \
                mock.patch.object(phone, "choose", side_effect=AssertionError("not asked for")):
            code, out, _ = self.launch()
        self.assertEqual(code, 0)
        self.assertNotIn("phone", out.lower())
        self.assertRegex(out, r"http://127\.0\.0\.1:\d+/\?t=")

    def test_opted_in_prints_the_address_and_ends_everything_with_the_process(self):
        seen, made = {}, []
        real = phone.PhoneServer

        def keep(*a, **kw):
            made.append(real(*a, **kw))
            return made[-1]

        def during():
            view = made[0]
            seen.update(url=view.url, port=view.port,
                        threads=[t.name for t in threading.enumerate() if t.name == "kaguya-phone"])
            conn = http.client.HTTPConnection("127.0.0.1", view.port, timeout=5)
            conn.request("GET", view.url.split(view.host)[1])
            seen["status"] = conn.getresponse().status
            conn.close()
        with mock.patch.object(phone, "PhoneServer", keep):
            code, out, _ = self.launch("--phone-core", during=during)
        self.assertEqual((code, seen["status"], seen["threads"]), (0, 200, ["kaguya-phone"]))
        self.assertIn(seen["url"], out)
        self.assertRegex(seen["url"], r"^http://127\.0\.0\.1:\d+/phone-core/[\w-]{43}/$")
        self.assertRegex(out, r"http://127\.0\.0\.1:\d+/\?t=")       # the desktop is still local
        self.assertIsNone(made[0].token)
        self.assertNotIn("kaguya-phone", [t.name for t in threading.enumerate()])
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", seen["port"]), timeout=1)

    def test_with_no_safe_address_nothing_starts(self):
        with mock.patch.object(launcher, "serve", side_effect=AssertionError("started")):
            for found, said in (((), "Join the Wi-Fi"), ((WIFI, WIRED), "more than one")):
                code, out, err = self.launch("--phone-core", found=found)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(said, err)

    def test_a_real_process_stops_cleanly(self):
        """The real command in its own process, given the loopback address instead of the Wi-Fi's."""
        code = ("import ipaddress, signal, sys; signal.signal(signal.SIGINT, signal.default_int_handler); "
                "from kaguya_desktop import __main__, phone; phone.interfaces = lambda: [phone.Interface("
                "'lo0', '127.0.0.1', ipaddress.ip_network('127.0.0.0/8'))]; sys.exit(__main__.main(sys.argv[1:]))")
        for sign, ends in ((signal.SIGINT, 0), (signal.SIGTERM, -signal.SIGTERM)):
            p = subprocess.Popen([sys.executable, "-u", "-c", code, "--data-dir", str(self.data_dir), "--phone-core"],
                                 cwd=str(FILES.parents[1]), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                lines = []
                while not lines or "Ctrl-C." not in lines[-1] or "phone-core" not in "".join(lines):
                    lines.append(p.stdout.readline())
                    self.assertTrue(lines[-1], p.poll())
                port, path = re.search(r"http://127\.0\.0\.1:(\d+)(/phone-core/\S+)", "".join(lines)).groups()
                conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=5)
                conn.request("GET", path + "state")
                self.assertEqual(set(json.loads(conn.getresponse().read())), {"state", "sequence"})
                conn.close()
                time.sleep(0.3)
                p.send_signal(sign)
                _, err = p.communicate(timeout=15)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.communicate()
            self.assertEqual((p.returncode, err), (ends, ""))
            with self.assertRaises(OSError):
                socket.create_connection(("127.0.0.1", int(port)), timeout=1)

    def test_an_address_needs_the_mode(self):
        with self.assertRaises(SystemExit):
            self.launch("--phone-address", WIFI.address)


class TokenTest(PhoneCase):
    def test_each_run_has_its_own_strong_token(self):
        tokens = {self.view.token, self.serve().token, self.serve().token}
        self.assertEqual(len(tokens), 3)
        for t in tokens:
            self.assertRegex(t, r"^[\w-]{43}$")          # 256 bits

    def test_every_refusal_is_the_same_and_tells_nothing(self):
        t = self.view.token
        paths = ["/", "/phone-core", "/phone-core/", "/phone-core//", "/phone-core//state",
                 "/phone-core/wrong/", f"/phone-core/{t[:-1]}/", f"/phone-core/{t}x/state",
                 f"/phone-core/{t.swapcase()}/", f"/other-core/{t}/", f"/phone-core/{t}?x=1",
                 f"/phone-core/%20{t}/", f"//phone-core/{t}/", "/phone-core/None/", "/phone-core/None/state"]
        replies = set()
        for p in paths:
            r, raw = self.request(p)
            self.assertEqual(r.status, 403, p)
            replies.add((raw, tuple(sorted(r.getheaders()))))
        self.assertEqual(len(replies), 1)
        self.assertNotIn(t.encode(), next(iter(replies))[0])

    def test_the_comparison_is_constant_time(self):
        with mock.patch.object(phone.hmac, "compare_digest", return_value=False) as compare:
            r, _ = self.request(self.path("state"))
        self.assertEqual((r.status, compare.call_count), (403, 1))

    def test_the_token_expires_by_either_clock_and_for_good(self):
        for which in ("clock", "wall"):                  # a sleeping Mac's monotonic clock stops
            clock = Clock()
            view = self.serve(lifetime=60, **{which: clock})
            path = self.path("state", view)
            clock.now += 59
            self.assertEqual(self.request(path, view)[0].status, 200)
            clock.now += 1
            for p in (path, path[:-5], path[:-5] + "core.js"):
                self.assertEqual(self.request(p, view)[0].status, 403)
            clock.now -= 30
            self.assertEqual(self.request(path, view)[0].status, 403)
            self.assertIsNone(view.token)
        self.assertLessEqual(phone.LIFETIME, 3600)

    def test_another_host_or_network_is_refused(self):
        for host in ("evil.example", f"localhost:{self.view.port}", "127.0.0.1"):
            self.assertEqual(self.request(self.path(), host=host)[0].status, 403)
        view = phone.PhoneServer(self.policy, phone.Mirror(), LOOPBACK._replace(network=WIFI.network)).start()
        self.addCleanup(view.close)
        with self.assertRaises((http.client.HTTPException, OSError)):
            self.request(self.path(view=view), view)

    def test_nothing_is_printed(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.request(self.path())
            self.request("/phone-core/wrong/")
            with socket.create_connection(("127.0.0.1", self.view.port), timeout=5) as s:
                s.sendall(b"\xff\xfe nonsense\r\n\r\n")
                self.assertIn(b"403", s.recv(200))
        self.assertEqual(out.getvalue(), "")


class RouteTest(PhoneCase):
    def test_exactly_the_page_its_files_and_the_state(self):
        self.assertEqual(set(phone.ASSETS), {"", "phone.css", "phone.js", "gl.js", "core.js", "core-mark.svg"})
        for name, (file, kind) in phone.ASSETS.items():
            r, raw = self.request(self.path(name))
            self.assertEqual((r.status, raw, r.getheader("Content-Type")), (200, file.read_bytes(), kind))
            self.assertEqual(r.getheader("Cache-Control"), "no-store")
            self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
        r, raw = self.request(self.path()[:-1])
        self.assertEqual((r.status, r.getheader("Location"), raw), (308, self.path(), b""))

    def test_no_desktop_chat_voice_model_source_or_action_route(self):
        gone = ["api/ask", "api/ask/close", "api/action", "api/refresh", "api/voice/listen", "api/voice/say",
                "api/view/today", "api/view/sources", "api/view/status", "api/detail/commitment/x",
                "static/app.js", "static/index.html", "app.js", "index.html", "model", "settings", "state/", "State"]
        for name in gone:
            self.assertEqual(self.request(self.path(name))[0].status, 404, name)
            for prefix in ("/", "/phone-core/"):
                self.assertEqual(self.request(prefix + name)[0].status, 403, name)

    def test_only_get(self):
        for method in ("POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"):
            r, _ = self.request(self.path("state"), method=method)
            self.assertEqual(r.status, 403, method)

    def test_no_listing_and_no_other_file(self):
        for name in ("..", "../", "../server.py", "%2e%2e/server.py", "..%2f__main__.py", "./core.js", "/etc/passwd",
                     "//etc/passwd", "core.js/", "core.js%00", "phone/", ".", "gl.js?x", "..\\server.py"):
            r, raw = self.request(self.path(name))
            self.assertEqual((r.status, raw), (404, b'{"error":"not found"}'), name)

    def test_a_request_opens_no_asset(self):
        opened = []
        real = Path.read_bytes
        with mock.patch.object(Path, "read_bytes", lambda p: opened.append(p) or real(p)):
            for name in phone.ASSETS:
                self.request(self.path(name))
        self.assertEqual(opened, [])

    def test_the_desktop_has_no_phone_route(self):
        srv = desktop.KaguyaServer(self.data_dir, 0, token="t")
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.assertEqual((srv.server_address[0], srv.mirror), ("127.0.0.1", None))
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", self.path())
        self.assertEqual(conn.getresponse().status, 404)
        conn.close()


class ListenerTest(PhoneCase):
    def test_slow_idle_and_too_many_connections_do_not_stop_it(self):
        with mock.patch.object(phone, "REQUEST_SECONDS", 0.4):
            idle = [socket.create_connection(("127.0.0.1", self.view.port), timeout=5) for _ in range(6)]
            idle[0].sendall(b"GET /phone-core/")
            self.assertEqual(self.state()["state"], "idle")      # the others don't hold it up
            for s in idle:
                self.assertEqual(s.recv(10), b"")                 # dropped at the limit
                s.close()
        self.assertEqual(len(self.view._open), 0)
        many = [socket.create_connection(("127.0.0.1", self.view.port), timeout=5)
                for _ in range(phone.MAX_CONNECTIONS + 5)]
        time.sleep(0.2)
        self.assertLessEqual(len(self.view._open), phone.MAX_CONNECTIONS)
        for s in many:
            s.close()
        time.sleep(0.2)
        self.assertEqual(self.state()["state"], "idle")

    def test_an_endless_request_is_dropped(self):
        with socket.create_connection(("127.0.0.1", self.view.port), timeout=5) as s:
            with contextlib.suppress(OSError):
                s.sendall(b"GET /" + b"a" * 3 * phone.MAX_REQUEST)
                self.assertEqual(s.recv(10), b"")
        self.assertEqual(self.state()["state"], "idle")

    def test_no_thread_process_or_write_comes_from_a_request(self):
        before, threads = self.files(), len(sys._current_frames())
        boom = mock.Mock(side_effect=AssertionError("not allowed"))
        with mock.patch.object(threading.Thread, "start", boom), mock.patch.object(subprocess, "Popen", boom), \
                mock.patch.object(socket.socket, "connect", socket.socket.connect):
            for _ in range(20):
                self.state()
                self.request(self.path("core.js"))
                self.assertEqual(len(sys._current_frames()), threads)
        self.assertEqual(self.files(), before)

    def files(self):
        return {p.name: p.read_bytes() for p in self.data_dir.iterdir() if p.is_file()}

    def test_at_rest_it_waits_without_a_timeout(self):
        waits = []
        real = phone.selectors.DefaultSelector

        class Seen(real):
            def select(self, timeout=None):
                waits.append(timeout)
                return super().select(timeout)
        with mock.patch.object(phone.selectors, "DefaultSelector", Seen):
            view = self.serve()
            time.sleep(0.5)
            view.close()
        self.assertEqual(waits, [None])

    def test_closing_ends_the_token_the_thread_and_the_port(self):
        held = socket.create_connection(("127.0.0.1", self.view.port), timeout=5)
        time.sleep(0.1)
        port, thread = self.view.port, self.view._thread
        self.view.close()
        self.view.close()
        self.assertFalse(thread.is_alive())
        self.assertTrue(self.view.expired())
        self.assertEqual(held.recv(1), b"")
        held.close()
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1)


class MirrorTest(PhoneCase):
    def test_each_state_in_order_with_a_rising_number(self):
        clock = Clock()
        m = phone.Mirror(clock)
        seen = [m.read(True)]
        for s in ("listening", "thinking", "speaking", "confirming", "idle"):
            m.note(event(s))
            seen.append(m.read(True))
            self.assertEqual(m.read(True), seen[-1])       # reading changes nothing
        self.assertEqual([x["state"] for x in seen],
                         ["idle", "listening", "thinking", "speaking", "confirming", "idle"])
        self.assertEqual([x["sequence"] for x in seen], list(range(1, 7)))

    def test_an_error_is_held_long_enough_to_be_seen(self):
        clock = Clock()
        m = phone.Mirror(clock)
        m.note(event("error"))
        m.note(event("error", "end"))
        m.note(event("idle"))
        self.assertEqual(m.read(True)["state"], "error")
        clock.now += phone.ERROR_SECONDS
        self.assertEqual(m.read(True)["state"], "idle")
        m.note(event("error"))
        m.note(event("idle"))
        m.note(event("listening"))
        self.assertEqual(m.read(True)["state"], "listening")

    def test_paused_wins_and_held_speech_is_shown_as_paused(self):
        m = phone.Mirror(Clock())
        m.note(event("speaking"))
        self.assertEqual(m.read(False)["state"], "paused")
        self.assertEqual(m.read(True)["state"], "speaking")
        m.note(event("speaking", "progress", reason="paused"))
        self.assertEqual(m.read(True)["state"], "paused")
        m.note(event("speaking", "progress", reason="resumed"))
        self.assertEqual(m.read(True)["state"], "speaking")
        m.note(event("paused"))
        self.assertEqual(m.read(False)["state"], "paused")
        self.assertEqual(m.read(True)["state"], "idle")

    def test_nothing_else_of_an_event_can_come_out(self):
        m = phone.Mirror(Clock())
        m.note(event("thinking", reason="PRIVATE", correlation="PRIVATE", answer="PRIVATE", timing=["PRIVATE"]))
        m.note({"state": "PRIVATE", "phase": "start"})
        m.note({})
        self.assertEqual(m.read(True), {"state": "thinking", "sequence": 2})
        self.assertNotIn("PRIVATE", repr(vars(m)))

    def test_the_words_are_the_session_s_own(self):
        self.assertEqual(set(phone.STATES), set(V.STATES))
        words = re.search(r"const WORDS = \{(.*?)\}", JS_CODE, re.S).group(1)
        self.assertEqual(set(re.findall(r"(\w+): \"", words)), set(V.STATES))

    def test_secretary_mode_is_read_and_unreadable_means_paused(self):
        self.assertEqual(self.state()["state"], "idle")
        self.policy.set_secretary_mode(False)
        self.assertEqual(self.state()["state"], "paused")
        self.policy.set_secretary_mode(True)
        self.assertEqual(self.state()["state"], "idle")
        (self.data_dir / "config.json").write_text("{ not json")
        self.assertEqual(self.state()["state"], "paused")


class VoiceMirrorTest(VoiceServerCase):
    """A synthetic voice request through the real desktop, watched from the phone's listener."""

    def setUp(self):
        super().setUp()
        self.srv.mirror = phone.Mirror()
        self.view = phone.PhoneServer(SourcePolicy(Store(self.data_dir)), self.srv.mirror, LOOPBACK).start()
        self.addCleanup(self.view.close)
        self.raw = b""

    def step(self, name, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        conn.request("POST", f"/api/voice/{name}", json.dumps(body or {}), {
            "Host": f"127.0.0.1:{self.srv.port}", "X-Kaguya-Token": "voice-token", "Content-Type": "application/json"})
        reply = json.loads(conn.getresponse().read())
        conn.close()
        return reply

    def seen(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.view.port, timeout=5)
        conn.request("GET", f"/phone-core/{self.view.token}/state")
        raw = conn.getresponse().read()
        conn.close()
        self.raw += raw
        got = json.loads(raw)
        self.assertEqual(set(got), {"state", "sequence"})
        return got["state"]

    def test_the_phone_follows_a_whole_request_and_hears_none_of_it(self):
        during, ask, told = [], threading.Event(), threading.Event()
        self.fakes(output=FakeOutput())
        real = self.stt.transcribe

        def watcher():           # another device: the guard lets the provider's own thread open nothing
            if ask.wait(20):
                during.append(self.seen())
            told.set()

        def transcribe(*a):      # asked while the desktop is busy: the phone never waits for it
            ask.set()
            told.wait(10)
            return real(*a)
        self.stt.transcribe = transcribe
        watching = threading.Thread(target=watcher)
        watching.start()
        self.addCleanup(watching.join)
        self.addCleanup(ask.set)
        self.assertEqual(self.seen(), "idle")
        self.step("listen")
        self.assertEqual(self.seen(), "listening")
        self.step("close")
        reply = self.step("stop")
        self.assertEqual(during, ["thinking"])
        self.assertTrue(reply["heard"] and reply["answer"]["answer"])
        self.assertEqual(self.seen(), "speaking")
        self.step("cancel")
        self.assertEqual(self.seen(), "idle")
        for private in (reply["heard"], reply["answer"]["answer"], "Hello", str(self.data_dir), "voice-token"):
            self.assertNotIn(private.encode(), self.raw)

    def test_polling_never_spoils_a_guarded_call(self):
        """The provider guard refuses a call during which a thread appeared."""
        self.fakes(output=FakeOutput())
        stop, answers = threading.Event(), []

        def poll():
            while not stop.is_set():
                answers.append(self.seen())
        poller = threading.Thread(target=poll)
        idle = [socket.create_connection(("127.0.0.1", self.view.port), timeout=5) for _ in range(3)]
        poller.start()
        try:
            for _ in range(15):
                self.step("listen")
                self.step("close")
                reply = self.step("stop")
                self.assertEqual((reply["reason"], reply["state"]), ("answered", "speaking"), reply["problem"])
                self.step("cancel")
        finally:
            stop.set()
            poller.join()
            for s in idle:
                s.close()
        self.assertGreater(len(answers), 15)


class PageTest(unittest.TestCase):
    def test_only_the_core_a_label_and_the_connection(self):
        body = HTML.split("<body")[1]
        for tag in ("<input", "<textarea", "<form", "<button", "<a ", "<audio", "<video", "<iframe", "<select", "<nav"):
            self.assertNotIn(tag, body)
        self.assertEqual(re.findall(r'<script src="([^"]+)"', HTML), ["gl.js", "core.js", "phone.js"])
        self.assertNotRegex(HTML, r"<script>|<style|\son\w+=|style=")
        self.assertIn('id="state" role="status" aria-live="polite"', HTML)
        self.assertIn('<html lang="en">', HTML)

    def test_nothing_remote_stored_heard_or_sent(self):
        for text in (HTML, CSS, JS):
            self.assertNotRegex(text, r"(?:https?:)?//[a-z0-9.-]+\.[a-z]{2,}")
        for banned in ("Storage", "cookie", "indexedDB", "innerHTML", "eval(", "WebSocket", "EventSource", "sendBeacon",
                       "getUserMedia", "AudioContext", "speechSynthesis", "SpeechRecognition", "Worker", "/api",
                       "POST", "method:", "body:", "import(", "setInterval", "requestAnimationFrame", "console."):
            self.assertNotIn(banned, JS_CODE, banned)
        self.assertEqual(re.findall(r'fetch\("([^"]*)"', JS_CODE), ["state"])

    def test_one_question_at_a_time_and_one_renderer(self):
        self.assertEqual(JS_CODE.count("fetch("), 1)
        self.assertEqual(JS_CODE.count("KaguyaCore.create("), 1)
        self.assertEqual(JS_CODE.count("setTimeout("), 2)         # the next question; the limit of this one
        self.assertEqual(JS_CODE.count("addEventListener("), 4)
        self.assertIn("hook: false", JS_CODE)
        self.assertGreaterEqual(int(re.search(r"EVERY = (\d+)", JS_CODE).group(1)), 1000)

    def test_phone_layout(self):
        self.assertIn("viewport-fit=cover", HTML)
        self.assertNotIn("user-scalable=no", HTML)
        for side in ("top", "right", "bottom", "left"):
            self.assertIn(f"env(safe-area-inset-{side})", CSS)
        self.assertIn("orientation: landscape", CSS)
        self.assertIn("prefers-reduced-motion: reduce", CSS)
        self.assertNotIn("animation", CSS)

    def test_contrast(self):
        def light(h):
            c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
            return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
        ground = light("#03050c")
        for ink in set(re.findall(r"[^-]color: (#[0-9a-f]{6})", CSS)):
            self.assertGreaterEqual((light(ink) + 0.05) / (ground + 0.05), 7, ink)


GIF = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
HARNESS = r"""
const out = {}, frame = document.getElementById("phone");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const doc = () => frame.contentDocument, id = (n) => doc().getElementById(n);
const data = (k) => id("core").dataset[k], num = (k) => Number(data(k));
const text = (n) => id(n).textContent;
async function until(f, limit = 60000) { const t = Date.now(); while (!f()) { if (Date.now() - t > limit) { out.timeout = String(f); break; } await sleep(30); } }
const set = (s) => fetch("/test/set?" + s);
const connection = () => doc().body.dataset.connection;
const look = () => ({ state: data("state"), presence: data("presence"), word: text("state"), link: text("link"),
  connection: connection(), loop: data("loop"), quality: data("quality"), frames: num("frames"), error: data("error") || "",
  rejected: data("rejected"), breath: num("breath"), disp: num("disp") });
function done() { const p = document.createElement("pre"); p.id = "harness"; p.textContent = JSON.stringify(out);
  document.body.append(p); const g = new Image(); g.src = "/test/release.gif"; }
"""


@unittest.skipUnless(BROWSER, "opt-in: KAGUYA_BROWSER_TESTS=1, with Google Chrome")
class PhoneBrowserTest(PhoneCase):
    """The real page and listener's answers, in a frame of a phone's size, in Chrome. A test-only
    front adds the frame, holds the page open and can cut the line."""

    def play(self, script, size=(390, 844), reduced=False, shot=None):
        case, view, mirror = self, self.view, self.view.mirror
        case.asked, case.down, released = [], False, threading.Event()
        w, h = size
        outer = (f"<!DOCTYPE html><link rel=icon href='data:,'><body style='margin:0;background:#03050c'><iframe id=phone src='{self.path()}' "
                 f"style='border:0;display:block;width:{w}px;height:{h}px'></iframe><script src=/test/harness.js></script>"
                 "<img src=/test/hold.gif hidden>")

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def plain(self, body, kind):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                if self.path == "/test/":
                    return self.plain(outer.encode(), "text/html")
                if self.path == "/test/harness.js":
                    code = ("(async function () {" + HARNESS + "try { await until(() => frame.contentDocument && id('core') && "
                            "num('frames') > 0);" + script + "} catch (e) { out.failed = String(e && e.stack || e); } done(); })();")
                    return self.plain(code.encode(), "text/javascript")
                if self.path.endswith("hold.gif"):
                    released.wait(200)
                    return self.plain(GIF, "image/gif")
                if self.path.endswith("release.gif"):
                    released.set()
                    return self.plain(GIF, "image/gif")
                if self.path.startswith("/test/set?"):
                    word = self.path.split("?")[1]
                    if word in ("down", "up"):
                        case.down = word == "down"
                    elif word in ("off", "on"):
                        case.policy.set_secretary_mode(word == "on")
                    elif word == "expire":
                        view.token = None
                    else:
                        mirror.note(event(word))
                    return self.plain(b"ok", "text/plain")
                if case.down:
                    self.close_connection = True
                    return None
                case.asked.append(self.path.rpartition("/")[2])
                reply = view.answer(f"GET {self.path} HTTP/1.1\r\nHost: {view.host}".encode())
                self.wfile.write(reply.replace(b"frame-ancestors 'none'", b"frame-ancestors 'self'"))
                self.close_connection = True

        front = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        front.daemon_threads = True
        threading.Thread(target=front.serve_forever, args=(0.05,), daemon=True).start()
        profile = tempfile.mkdtemp(prefix="kaguya-phone-chrome-")
        try:
            dom = subprocess.run(
                [CHROME, "--headless=new", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run",
                 "--disable-background-networking", "--disable-sync", "--disable-component-update",
                 "--no-default-browser-check", f"--user-data-dir={profile}",
                 f"--window-size={max(w, 520)},{h + 200}"]
                + (["--force-prefers-reduced-motion"] if reduced else [])
                + ([f"--screenshot={shot}"] if shot else ["--dump-dom"])
                + [f"http://127.0.0.1:{front.server_address[1]}/test/"],
                capture_output=True, text=True, timeout=280, stdin=subprocess.DEVNULL).stdout
        finally:
            released.set()
            front.shutdown()
            front.server_close()
            shutil.rmtree(profile, ignore_errors=True)
        if shot:
            return None
        found = re.search(r'<pre id="harness">(.*?)</pre>', dom, re.S)
        self.assertIsNotNone(found, dom[-1500:])
        got = json.loads(found.group(1).replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"))
        self.assertNotIn("timeout", got, got)
        self.assertNotIn("failed", got, got)
        return got

    WALK = r"""
  await until(() => connection() === "live"); out.first = look(); out.steps = {};
  for (const s of ["listening", "thinking", "speaking", "confirming", "idle", "error"]) {
    await set(s); await until(() => data("state") === (s === "idle" ? "calm" : s)); await sleep(400);
    out.steps[s] = look();
  }
  await set("idle"); await until(() => text("state") === "Idle"); await set("off");
  await until(() => data("state") === "paused"); await sleep(300); const p = look(); await sleep(700);
  out.paused = p; out.pausedMore = num("frames") - p.frames;
"""
    BOX = r"""
  const d = doc().documentElement, r = (n) => { const b = id(n).getBoundingClientRect(); return [b.left, b.top, b.right, b.bottom]; };
  out.box = { w: d.clientWidth, h: d.clientHeight, sw: d.scrollWidth, sh: d.scrollHeight, core: r("core"), caption: r("caption") };
"""

    def test_every_state_in_portrait_and_landscape(self):
        for size in ((390, 844), (844, 390), (320, 568)):
            with self.subTest(size=size):
                self.policy.set_secretary_mode(True)
                self.view = self.serve()
                got = self.play(self.WALK + self.BOX, size=size)
                words = dict(listening="Listening", thinking="Thinking", speaking="Speaking", idle="Idle",
                             confirming="Waiting for approval", error="Something went wrong")
                for s, x in got["steps"].items():
                    self.assertEqual((x["word"], x["connection"], x["loop"], x["rejected"], x["error"]),
                                     (words[s], "live", "running", "0", ""), s)
                    self.assertLessEqual(x["disp"], 0.05)
                self.assertEqual((got["paused"]["word"], got["paused"]["loop"], got["pausedMore"]), ("Paused", "still", 0))
                b, (w, h) = got["box"], size
                self.assertEqual((b["w"], b["h"], b["sw"], b["sh"]), (w, h, w, h))      # nothing scrolls
                core, cap = b["core"], b["caption"]
                self.assertTrue(core[0] >= 0 and core[1] >= 0 and core[2] <= w and core[3] <= h, core)
                self.assertTrue(cap[2] <= w and cap[3] <= h, cap)
                self.assertTrue(core[3] <= cap[1] + 1 or core[2] <= cap[0] + 1, (core, cap))
                self.assertGreater(min(core[2] - core[0], core[3] - core[1]), 0.55 * min(w, h))
                self.assertLessEqual(set(self.asked), {"", "phone.css", "phone.js", "gl.js", "core.js", "core-mark.svg", "state"})

    def test_disconnected_rests_says_so_and_comes_back(self):
        got = self.play(r"""
  await until(() => connection() === "live"); await set("speaking"); await until(() => data("state") === "speaking");
  await set("down"); await until(() => connection() === "lost"); await sleep(300);
  const a = look(); await sleep(1500); out.lost = a; out.more = num("frames") - a.frames;
  await set("thinking"); await set("up"); await until(() => connection() === "live"); await until(() => data("state") === "thinking"); out.back = look();
  await set("expire"); await until(() => connection() === "lost"); out.ended = look();
""")
        self.assertEqual((got["lost"]["state"], got["lost"]["word"], got["lost"]["loop"], got["more"]),
                         ("calm", "Disconnected from Kaguya", "still", 0))
        self.assertIn("Trying again", got["lost"]["link"])
        self.assertEqual((got["back"]["word"], got["back"]["loop"]), ("Thinking", "running"))
        self.assertEqual(got["ended"]["word"], "Disconnected from Kaguya")
        self.assertIn("This link has ended", got["ended"]["link"])

    def test_an_ended_link_is_not_asked_again_and_asking_stays_slow(self):
        got = self.play(r"""
  await until(() => connection() === "live"); await sleep(5000);
  await set("expire"); await until(() => connection() === "lost"); await sleep(3000); out.end = look();
""")
        self.assertEqual(got["end"]["state"], "calm")
        self.assertLessEqual(self.asked.count("state"), 8)        # about one a second, then none

    def test_a_reply_outside_the_contract_is_never_shown(self):
        real = self.view.mirror.read
        self.view.mirror.read = lambda mode: dict(real(mode), state="<b>private</b>")
        got = self.play('await until(() => connection() === "lost"); await sleep(200); out.x = look();')
        self.assertEqual((got["x"]["state"], got["x"]["word"]), ("calm", "Disconnected from Kaguya"))

    def test_reduce_motion_names_each_state_and_stands_still(self):
        got = self.play(r"""
  await until(() => connection() === "live"); out.steps = [];
  for (const s of ["listening", "thinking", "speaking", "confirming", "error"]) {
    await set(s); await until(() => data("state") === s); await sleep(300);
    const a = look(); await sleep(500); out.steps.push([s, a.word, a.loop, num("frames") - a.frames]);
  }""", reduced=True)
        self.assertEqual(len({x[1] for x in got["steps"]}), 5)
        for s, _, loop, more in got["steps"]:
            self.assertEqual((loop, more), ("still", 0), s)

    def test_one_loop_and_one_listener_after_many_changes_and_hidings(self):
        got = self.play(r"""
  await until(() => connection() === "live");
  const w = frame.contentWindow, d = doc(); let pending = 0; const real = w.requestAnimationFrame.bind(w), stop = w.cancelAnimationFrame.bind(w), open = new Set(); let most = 0;
  w.requestAnimationFrame = (f) => { const n = real((t) => { open.delete(n); f(t); }); open.add(n); most = Math.max(most, open.size); return n; };
  w.cancelAnimationFrame = (n) => { open.delete(n); stop(n); };
  let hidden = false; Object.defineProperty(d, "hidden", { get: () => hidden, configurable: true });
  const flip = (v) => { hidden = v; d.dispatchEvent(new w.Event("visibilitychange")); };
  for (let i = 0; i < 6; i++) { flip(true); await sleep(20); flip(false); await sleep(20); }
  for (const s of ["listening", "thinking", "speaking", "idle"]) { await set(s); await sleep(1300); }
  out.most = most; const seen = []; const f = w.fetch.bind(w); let flying = 0, together = 0;
  w.fetch = (...a) => { flying += 1; together = Math.max(together, flying); seen.push(Date.now()); return f(...a).finally(() => { flying -= 1; }); };
  await sleep(4200); out.asked = seen.length; out.together = together;
  flip(true); const n = seen.length; out.hiddenWord = text("state"); await sleep(2500); out.whileHidden = seen.length - n;
  flip(false); await until(() => connection() === "live"); out.after = look();
""")
        self.assertLessEqual(got["most"], 1)
        self.assertTrue(2 <= got["asked"] <= 5, got)
        self.assertEqual((got["together"], got["whileHidden"], got["hiddenWord"]), (1, 0, "Connecting"))

    @unittest.skipUnless(os.environ.get("KAGUYA_PHONE_SHOTS"), "writes screenshots to that folder")
    def test_screenshots(self):
        folder = Path(os.environ["KAGUYA_PHONE_SHOTS"])
        steps = [("idle", "idle", "Idle"), ("listening", "listening", "Listening"), ("thinking", "thinking", "Thinking"),
                 ("speaking", "speaking", "Speaking"), ("confirming", "confirming", "Waiting for approval"),
                 ("error", "error", "Something went wrong"), ("paused", "off", "Paused"), ("disconnected", "down", "Disconnected from Kaguya")]
        for name, size in (("portrait", (390, 844)), ("landscape", (844, 390))):
            for label, step, word in steps:
                self.policy.set_secretary_mode(True)
                self.view = self.serve()
                self.play(f'await until(() => connection() === "live"); await set("{step}"); '
                          f'await until(() => text("state") === "{word}"); await sleep(1400);',
                          size=size, shot=folder / f"{name}-{label}.png")


if __name__ == "__main__":
    unittest.main()
