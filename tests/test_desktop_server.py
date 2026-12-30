"""Desktop server: loopback only, token and Host checks, no writes on GET, same confirmations."""

import ast
import http.client
import json
import re
import threading
from pathlib import Path
from unittest import mock

from kaguya.commitments import CommitmentBook
from kaguya.models import CommitmentState as S
from kaguya_desktop import server as desktop

from .test_views import ViewCase

PACKAGE = Path(desktop.__file__).resolve().parent
OUTBOUND = {"urllib.request", "http.client", "requests", "httpx", "ssl", "smtplib", "ftplib",
            "socket", "subprocess", "asyncio", "telnetlib", "xmlrpc"}


TEXT_SUFFIXES = {".html", ".css", ".js", ".svg", ".json", ".md", ".txt"}


class ServerCase(ViewCase):
    def setUp(self):
        super().setUp()
        self.c = self.add("Send agenda", next_action="email the team", due="2027-01-09")
        self.srv = desktop.KaguyaServer(self.data_dir, 0, token="test-token")
        self.thread = threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def request(self, method, path, body=None, token="test-token", host=None,
                content_type="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        headers = {"Host": host or f"127.0.0.1:{self.srv.port}"}
        if token is not None:
            headers["X-Kaguya-Token"] = token
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = content_type
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp, raw

    def api(self, method, path, body=None, **kw):
        resp, raw = self.request(method, path, body, **kw)
        return resp.status, json.loads(raw)

    def data_bytes(self):
        return {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                if p.is_file() and p.name != ".lock"}


class BindingAndGuardsTest(ServerCase):
    def test_binds_loopback_only(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")
        self.assertTrue(self.srv.url.startswith(f"http://127.0.0.1:{self.srv.port}/?t="))

    def test_token_is_required_for_every_api_route(self):
        for token in (None, "", "wrong", "test-token "):
            status, body = self.api("GET", "/api/view/today", token=token)
            self.assertEqual(status, 403, token)
            self.assertNotIn("primary", body)
            status, _ = self.api("POST", "/api/action", {"kind": "commitment", "id": self.c.id,
                                                          "action": "start", "confirm": "yes"},
                                 token=token)
            self.assertEqual(status, 403)
        self.assertEqual(CommitmentBook(self.policy).get(self.c.id).state, S.OPEN)

    def test_unexpected_host_is_refused(self):
        for host in ("evil.example", f"127.0.0.1.evil.example:{self.srv.port}", "127.0.0.1"):
            status, _ = self.api("GET", "/api/view/status", host=host)
            self.assertEqual(status, 403, host)
            resp, _ = self.request("GET", "/", host=host)
            self.assertEqual(resp.status, 403)
        status, _ = self.api("GET", "/api/view/status", host=f"localhost:{self.srv.port}")
        self.assertEqual(status, 200)

    def test_static_files_cannot_escape_the_folder(self):
        for path in ("/static/../server.py", "/static/%2e%2e/server.py",
                     "/static/../../kaguya/store.py", "/static/nope.js", "/elsewhere"):
            resp, _ = self.request("GET", path)
            self.assertEqual(resp.status, 404, path)

    def test_security_headers(self):
        resp, _ = self.request("GET", "/")
        self.assertEqual(resp.status, 200)
        csp = resp.getheader("Content-Security-Policy")
        self.assertIn("default-src 'self'", csp)
        self.assertIn("connect-src 'self'", csp)
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")

    def test_post_needs_a_json_object(self):
        resp, _ = self.request("POST", "/api/action", {"x": 1}, content_type="text/plain")
        self.assertEqual(resp.status, 400)
        status, _ = self.api("POST", "/api/action", [1, 2])
        self.assertEqual(status, 400)


class ReadAndActTest(ServerCase):
    def test_views_and_details_read_without_writing(self):
        before = self.data_bytes()
        for name in desktop.VIEWS:
            status, body = self.api("GET", f"/api/view/{name}")
            self.assertEqual(status, 200, name)
            self.assertNotIn("error", body)
        status, body = self.api("GET", f"/api/detail/commitment/{self.c.id[:8]}")
        self.assertEqual(body["provenance"]["source_text"], "TODO: Send agenda")
        status, body = self.api("POST", "/api/ask", {"text": "what should I focus on today?"})
        self.assertEqual(body["kind"], "answer")
        self.assertEqual(self.data_bytes(), before)
        status, body = self.api("GET", "/api/detail/commitment/zzzzzzzz")
        self.assertEqual(status, 404)

    def test_action_round_trip_uses_the_confirmation_protocol(self):
        req = {"kind": "commitment", "id": self.c.id, "action": "start",
               "inputs": {"reason": "now"}}
        status, body = self.api("POST", "/api/action", req)
        self.assertFalse(body["done"])
        self.assertEqual(body["needs_confirmation"]["type"], "yes")
        action_id = body["needs_confirmation"]["action_id"]
        self.assertEqual(CommitmentBook(self.policy).get(self.c.id).state, S.OPEN)
        req = dict(req, action_id=action_id)
        status, body = self.api("POST", "/api/action", dict(req, confirm="no"))
        self.assertEqual(body["message"], "Cancelled; nothing changed.")
        status, body = self.api("POST", "/api/action", dict(req, confirm="yes"))
        self.assertTrue(body["done"])
        self.assertEqual(CommitmentBook(self.policy).get(self.c.id).state, S.IN_PROGRESS)

    def test_refusals_come_back_as_messages(self):
        req = {"kind": "commitment", "id": self.c.id, "action": "delete"}
        status, body = self.api("POST", "/api/action", req)
        action_id = body["needs_confirmation"]["action_id"]
        status, body = self.api("POST", "/api/action", dict(req, confirm="yes",
                                                            action_id=action_id))
        self.assertEqual(status, 200)
        self.assertFalse(body["done"])
        self.assertIn("not confirmed", body["error"])
        self.assertEqual(CommitmentBook(self.policy).get(self.c.id).state, S.OPEN)
        status, body = self.api("POST", "/api/action", {"kind": "commitment", "id": self.c.id,
                                                         "action": "resume", "confirm": "yes",
                                                         "action_id": action_id})
        self.assertIn("not allowed", body["error"])

    def test_api_requests_never_overlap(self):
        seen = []

        def probe(policy):
            seen.append(self.srv.lock.locked())
            return {}

        with mock.patch.dict(desktop.VIEWS, {"status": probe}):
            self.assertEqual(self.api("GET", "/api/view/status")[0], 200)
        with mock.patch("kaguya.ask.respond",
                        lambda *a, **k: probe(None)), \
                mock.patch("kaguya_desktop.server.actions.perform",
                           lambda *a, **k: (probe(None), mock.Mock(to_dict=dict))[1]):
            self.api("POST", "/api/ask", {"text": "x"})
            self.api("POST", "/api/action", {"kind": "commitment", "id": "x", "action": "y"})
        self.assertEqual(seen, [True, True, True])

    def test_server_never_creates_a_missing_data_directory(self):
        missing = self.tmp / "missing"
        srv = desktop.KaguyaServer(missing, 0, token="t")
        try:
            self.assertFalse(missing.exists())
        finally:
            srv.server_close()


class NoOutboundTest(ServerCase):
    def test_static_files_reference_no_external_resource(self):
        files = [f for f in (PACKAGE / "static").rglob("*") if f.suffix in TEXT_SUFFIXES]
        self.assertTrue(any(f.parent.name == "render-study" for f in files))  # subfolders too
        for f in files:
            text = f.read_text().replace("http://www.w3.org/2000/svg", "")  # SVG namespace
            self.assertIsNone(re.search(r"(https?:)?//[a-z0-9.-]+\.[a-z]{2,}", text, re.I)
                              if f.suffix != ".svg" else
                              re.search(r"https?://(?!www\.w3\.org/)", text), f.name)
            self.assertNotIn("@import", text)

    def test_desktop_package_imports_no_outbound_module(self):
        for f in PACKAGE.glob("*.py"):
            tree = ast.parse(f.read_text())
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
                for name in names:
                    self.assertNotIn(name, OUTBOUND, f"{f.name} imports {name}")
