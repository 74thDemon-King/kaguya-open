"""Local desktop interface server: loopback only, token-protected, no business rules.

Routes:

    GET  /                         the page (static/index.html)
    GET  /static/<file>            CSS, JS, SVG (no external assets)
    GET  /api/view/<name>          today | projects | commitments | review | sources
                                   | initiatives | actions | activity | status
    GET  /api/detail/<kind>/<id>   level-3 details for one item, on request
    POST /api/action               {"kind", "id", "action", "inputs", "confirm",
                                    "action_id"}; kind "action" with "id" an action id
                                   previews or runs a registered action by its id
    POST /api/refresh              {"source", "stage"}: one stage's preview (the core's
                                   dry run) and, if it would save anything, its prepared
                                   confirmation. Saves nothing
    POST /api/ask                  {"text", "context_id", "session"}; "session" is a random
                                   id the page made for itself, so an immediate follow-up
                                   can be understood (kaguya.continuity: names in memory)
                                   The reply's "voice" says whether its answer can be spoken:
                                   an "id" for the ``say`` step, or why not
    POST /api/ask/close            {"session"}: the page is closing; its continuity is dropped
    POST /api/voice/<step>         push to talk (Milestone 21): listen | close | stop |
                                   say {"id", "again"} | cancel | pause | resume | tick |
                                   confirm {"answer"} | decline. Each is one explicit
                                   call into the one voice session (kaguya.voice); between
                                   calls nothing runs: no thread, timer or loop

Every /api request must carry the per-launch token in ``X-Kaguya-Token`` and a
Host of ``127.0.0.1:<port>`` or ``localhost:<port>``. GET routes only read
stored data through ``kaguya.views`` and never open a source. POST /api/action goes through
``kaguya.actions`` to the bounded automation dispatcher (``automation.run``), the
single mutation path: permission tiers, Secretary Mode, stale-target re-checks,
confirmation, audit and the action ledger, with the core's own rules underneath.
The first call (no ``confirm``) writes nothing and returns the prompt and the
prepared ``action_id`` of what was shown, bound to the target's version and to
the inputs; a confirmation must send that id back, so an item or inputs that
changed in between are refused rather than acted on. POST /api/refresh is the
only route that reads a source, and only through the core's own dry runs, with
Secretary Mode on and the source approved and enabled. The browser never reads
files; it sends a folder path only as text for approval, which reads nothing.
"""

from __future__ import annotations

import hmac
import json
import mimetypes
import secrets
import threading

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import unquote, urlsplit

from kaguya import actions, continuity, views
from kaguya import voice as voice_layer, voice_config
from kaguya.errors import KaguyaError
from kaguya.permissions import SourcePolicy
from kaguya.store import Store

STATIC = Path(__file__).resolve().parent / "static"
HOST = "127.0.0.1"
MAX_BODY = 64 * 1024
VIEWS = {
    "today": lambda p: views.today(p),
    "projects": lambda p: views.projects(p),
    "commitments": lambda p: views.commitments(p),
    "review": lambda p: views.review(p),
    "sources": lambda p: views.sources(p),
    "initiatives": lambda p: views.initiatives(p),
    "actions": lambda p: views.actions_overview(p),
    "activity": lambda p: views.activity(p),
    "status": lambda p: views.status(p),
}


class KaguyaServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, data_dir: Path, port: int = 0, token: Optional[str] = None):
        super().__init__((HOST, port), Handler)
        self.policy = SourcePolicy(Store(Path(data_dir)))
        self.token = token or secrets.token_urlsafe(24)
        # One API request at a time. The core's FileLock serialises processes, not threads
        # (its re-entrancy count is per object), so threads here must not overlap.
        self.lock = threading.Lock()
        # Voice (Milestone 21): one session, made from the owner's settings when first used
        # and remade when they change. ``voice_providers`` replaces them in tests only.
        self.voice: Optional[voice_layer.VoiceSession] = None
        self.voice_key: Optional[str] = None
        self.voice_providers: Optional[voice_layer.Providers] = None
        self.voice_outbox: list = []
        # Told of each presentation event, for the opt-in phone view only (phone.Mirror).
        self.mirror: Optional[Any] = None
        self.sessions = continuity.Sessions()   # one per open page, in memory only
        # The checked line of the last answer, so it can be spoken, and spoken again: in memory
        # only, one at a time, dropped when its page closes. Never a question or evidence.
        self.line: Optional[Dict[str, Any]] = None

    def voice_session(self) -> "voice_layer.VoiceSession":
        """The one voice session (call with ``lock`` held)."""
        s = voice_config.settings(self.policy.store)
        key = json.dumps(s, sort_keys=True) + ("|test" if self.voice_providers else "")
        if self.voice is None or key != self.voice_key:
            if self.voice is not None:
                self.voice.end()          # a changed setting closes the old one first
            chosen = self.voice_providers or voice_config.providers(self.policy.store, s)
            self.voice = voice_layer.VoiceSession(self.policy, chosen, audit=self.policy.store.audit,
                                                  sink=self._voice_event)
            self.voice_key = key
        return self.voice

    def _voice_event(self, event: Dict[str, Any]) -> None:
        self.voice_outbox.append(event)
        if self.mirror is not None:
            self.mirror.note(event)

    def offer_voice(self, result: Any, session: Any) -> Dict[str, Any]:
        """Whether an answer can be spoken now (call with ``lock`` held): the ``id`` that the
        ``say`` step takes, or a fixed sentence. The page never sends words to be spoken."""
        self.line = None
        line, why = voice_layer.line_for(self.policy, result)
        if not self.policy.secretary_mode:
            return {"id": None, "message": f"{voice_config.NO_OUTPUT} Secretary Mode is paused."}
        if line is None:
            return {"id": None, "message": voice_config.recovery(why)}
        if not (voice_config.settings(self.policy.store)["enabled"] or self.voice_providers):
            return {"id": None, "message": f"{voice_config.NO_OUTPUT} Voice is off."}
        if self.voice_session().output_reasons():
            return {"id": None, "message": voice_config.NO_OUTPUT}
        self.line = {"id": secrets.token_hex(8), "session": session, "line": line}
        return {"id": self.line["id"], "message": ""}

    def forget_line(self, session: Any) -> None:
        if self.line is not None and self.line["session"] == session:
            self.line = None

    def voice_pause_if_off(self) -> None:
        """Secretary Mode paused: an open microphone or a playing answer stops now. On again:
        the paused session is idle again; nothing opens or plays because of it."""
        if self.voice is None:
            return
        if not self.policy.secretary_mode:
            self.voice.pause()
        elif self.voice.state == voice_layer.PAUSED:
            self.voice.resume()

    @staticmethod
    def voice_settle(s) -> None:
        """Playback that has ended ends speaking: every frame played, or why it did not."""
        s.expire()
        if s.state != voice_layer.SPEAKING:
            return
        output = s.providers.output
        if output.is_playing():
            return
        failure = getattr(output, "failure", "")
        if failure:
            s.speech_failed(failure)
        else:
            s.speech_finished()

    def service_actions(self) -> None:
        """Called by the server's own loop, about twice a second. When a voice deadline has
        passed and no page asked (its tab was closed), the session is settled here: the
        microphone closes and the audio is dropped. No thread or timer is added, and at rest
        this only compares two values. While a voice deadline is open it also reads Secretary
        Mode, so a pause from the terminal closes the microphone or stops speech at once. Pages whose continuity has ended are forgotten too."""
        if len(self.sessions) and self.lock.acquire(blocking=False):
            try:
                self.sessions.purge()
            finally:
                self.lock.release()
        s = self.voice
        due = s.deadline if s is not None else None
        if due is None:
            return
        if not self.policy.secretary_mode and self.lock.acquire(blocking=False):
            try:                          # paused from the terminal, with no page asking
                self.voice_pause_if_off()
            finally:
                self.lock.release()
            return
        if s.state == voice_layer.SPEAKING:
            due -= 1.0                    # a second after the last word: ended, not timed out
        if s.clock() <= due:
            return
        if not self.lock.acquire(blocking=False):
            return                        # a request is in progress and enforces it itself
        try:
            self.voice_settle(s)
        except Exception:                 # never end the server over it; tried again next turn
            pass
        finally:
            self.lock.release()

    def server_close(self) -> None:
        if self.voice is not None:        # stopping the desktop leaves nothing open
            try:
                self.voice.end()
            except Exception:
                pass
        self.sessions.clear()
        self.line = None
        super().server_close()

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}/?t={self.token}"


class Handler(BaseHTTPRequestHandler):
    server: KaguyaServer
    server_version = "Kaguya"
    sys_version = ""

    def log_message(self, fmt, *args):  # keep the terminal quiet; nothing is logged to disk
        return

    # --- guards ---------------------------------------------------------------------

    def _host_ok(self) -> bool:
        allowed = {f"{HOST}:{self.server.port}", f"localhost:{self.server.port}"}
        return self.headers.get("Host", "") in allowed

    def _token_ok(self) -> bool:
        given = self.headers.get("X-Kaguya-Token", "")
        return hmac.compare_digest(given.encode(), self.server.token.encode())

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                         "script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: Dict[str, Any]) -> None:
        self._send(status, json.dumps(payload, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _refuse(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    # --- routing ----------------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            return self._refuse(403, "unexpected host")
        path = urlsplit(self.path).path
        if path == "/":
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if not path.startswith("/api/"):
            return self._refuse(404, "not found")
        if not self._token_ok():
            return self._refuse(403, "missing or wrong token")
        parts = [unquote(p) for p in path.split("/")[2:]]
        try:
            with self.server.lock:
                if len(parts) == 2 and parts[0] == "view" and parts[1] in VIEWS:
                    payload = VIEWS[parts[1]](self.server.policy)
                elif len(parts) == 3 and parts[0] == "detail":
                    payload = views.detail(self.server.policy, parts[1], parts[2])
                else:
                    payload = None
        except KaguyaError as exc:
            return self._json(404, {"error": str(exc)})
        if payload is None:
            return self._refuse(404, "not found")
        return self._json(200, payload)

    def do_POST(self) -> None:  # noqa: N802
        if not self._host_ok():
            return self._refuse(403, "unexpected host")
        if not self._token_ok():
            return self._refuse(403, "missing or wrong token")
        path = urlsplit(self.path).path
        body, error = self._body()
        if error:
            return self._refuse(400, error)
        inputs = body.get("inputs") or {}
        if not isinstance(inputs, dict) or not all(
                isinstance(v, (str, int, float)) for v in inputs.values()):
            return self._refuse(400, "inputs must be an object of text values")
        inputs = {str(k): str(v) for k, v in inputs.items()}
        try:
            if path == "/api/action":
                confirm = None if body.get("confirm") is None else str(body["confirm"])
                action_id = str(body.get("action_id") or "")
                kind = str(body.get("kind", ""))
                if confirm is not None and len(action_id.split("-")) != 3:
                    # a prepared id has three parts: action, target version, inputs
                    return self._json(200, {"done": False, "message": "", "error":
                                            "confirm the action from its prompt (the request "
                                            "has no prepared action id); nothing changed"})
                with self.server.lock:
                    if kind == "action":
                        done = actions.run_by_id(self.server.policy,
                                                 action_id or str(body.get("id", "")), inputs, confirm)
                        self.server.voice_pause_if_off()
                        return self._json(200, done)
                    result = actions.perform(
                        self.server.policy, kind, str(body.get("id", "")),
                        str(body.get("action", "")), inputs, confirm, action_id or None)
                    self.server.voice_pause_if_off()
                return self._json(200, result.to_dict())
            if path == "/api/refresh":
                with self.server.lock:
                    return self._json(200, actions.prepare_stage(
                        self.server.policy, str(body.get("source", "")),
                        str(body.get("stage", ""))))
            if path.startswith("/api/voice/"):
                if path == "/api/voice/cancel" and self.server.voice is not None:
                    self.server.voice.hush = True   # before the lock: speech being made is not played
                with self.server.lock:
                    return self._json(200, self._voice(path[len("/api/voice/"):], body))
            if path == "/api/ask":
                with self.server.lock:
                    answer = continuity.respond(
                        self.server.policy, str(body.get("text", "")),
                        self.server.sessions.get(body.get("session")),
                        body.get("context_id") or None)
                    answer = dict(answer, voice=self.server.offer_voice(answer, body.get("session")))
                return self._json(200, answer)
            if path == "/api/ask/close":
                with self.server.lock:
                    self.server.sessions.close(body.get("session"))
                    self.server.forget_line(body.get("session"))
                return self._json(200, {"closed": True})
        except KaguyaError as exc:
            return self._json(200, {"done": False, "error": str(exc), "message": str(exc)})
        return self._refuse(404, "not found")

    # --- voice: push to talk (Milestone 21) -------------------------------------------------

    VOICE_STEPS = ("listen", "close", "stop", "say", "cancel", "pause", "resume", "tick", "confirm",
                   "decline")

    def _voice(self, step: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """One explicit step of the one voice session. The reply carries the session's own
        presentation events (for the core), its state, and a fixed recovery sentence; after
        ``stop`` also the Ask result and the words heard, for the screen only."""
        if step not in self.VOICE_STEPS:
            return {"error": "unknown voice step", "state": None, "events": []}
        server = self.server
        enabled = voice_config.settings(server.policy.store)["enabled"] or server.voice_providers
        s = server.voice_session()
        server.voice_pause_if_off()       # paused: nothing open or playing, before any step
        extra: Dict[str, Any] = {}
        error = None
        try:
            if step == "listen":
                if not enabled:
                    error = "Voice is off. Turn it on with kaguya voice enable."
                else:
                    s.start_listening()
            elif step == "close":
                s.close_microphone()       # thinking from here; ``stop`` then answers
            elif step == "stop":
                # the page's own continuity, the same one its typed requests use
                s.continuity = server.sessions.get(body.get("session"))
                try:
                    # "show_first": the answer comes back before anything is heard; ``say`` follows
                    r = s.stop_listening(speak=not body.get("show_first"))
                finally:
                    s.continuity = None
                if s.result is not None and isinstance(s.result, dict):
                    offer = server.offer_voice(s.result, body.get("session"))
                    extra["answer"] = dict(s.result, voice=offer)
                extra["heard"] = s.heard
                extra["spoken"] = bool(r.get("spoken"))
                s.heard = None             # handed to the screen once; not kept
                s.result = None
            elif step == "say":            # by id only: the words are the server's own
                kept = server.line
                if not enabled or kept is None or body.get("id") != kept["id"]:
                    error = "That answer can no longer be spoken. It is still shown here."
                else:
                    extra["spoken"] = bool(s.say(kept["line"], confirm=not body.get("again"))["spoken"])
            elif step == "cancel":
                s.hush = False             # this is the stop it was set for
                s.interrupt() if s.state == voice_layer.SPEAKING else s.cancel()
            elif step == "pause":          # the answer being spoken, not Secretary Mode
                s.pause_speech()
                server.voice_settle(s)     # it may have ended just before
            elif step == "resume":
                s.resume_speech()
            elif step == "tick":
                server.voice_settle(s)
                if s.state == voice_layer.SPEAKING:
                    s.speech_progress(s.speech_position())
            elif step == "confirm":
                outcome = s.confirm(str(body.get("answer", "")))
                extra["outcome"] = {k: outcome.get(k) for k in ("done", "message", "error")}
            elif step == "decline":
                s.decline()
        except (voice_layer.VoiceRefused, KaguyaError) as exc:
            error = str(exc)
        events = list(server.voice_outbox)
        del server.voice_outbox[:]
        reasons = [e.get("reason") for e in events if e.get("reason")]
        reason = reasons[-1] if reasons else None
        if step == "stop" and "answer" not in extra:
            extra.pop("heard", None)
        failed = reason in ("input_failed", "speech_failed", "provider_unavailable",
                            "speech_timeout")
        detail = s.detail if failed or s.detail == "pause_expired" else ""
        if s.detail == "pause_expired":
            s.detail = ""                  # said once
        problem = s.problem if failed else ""
        if step in ("close", "stop") and reason == "listening_timeout":
            error = None                   # the limit came first: its own sentence says so
        message = error or voice_config.recovery(reason, detail)
        if problem and not error:
            message = f"{message} {problem}"
        reply = {"state": s.state, "events": events, "reason": reason, "detail": detail or None,
                 "problem": problem or None, "message": message,
                 "error": error, "max_seconds": voice_layer.MAX_LISTEN_SECONDS,
                 # when to look again (one timer, no polling) and what the speech controls may do
                 "ends_in": s.ends_in(),
                 "speech": {"paused": s.speech_paused, "can_pause": s.can_pause_speech()}
                 if s.state == voice_layer.SPEAKING else None,
                 "pending": {"type": s.pending.get("type")} if s.pending else None}
        reply.update(extra)
        return reply

    def _body(self) -> Tuple[Dict[str, Any], Optional[str]]:
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return {}, "expected application/json"
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return {}, "request too large"
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}, "invalid JSON"
        return (data, None) if isinstance(data, dict) else ({}, "expected a JSON object")

    def _static(self, name: str) -> None:
        target = (STATIC / name).resolve()
        if STATIC not in target.parents or not target.is_file():
            return self._refuse(404, "not found")
        kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if kind.startswith("text/") or kind in ("application/javascript", "image/svg+xml"):
            kind += "; charset=utf-8"
        self._send(200, target.read_bytes(), kind)


def serve(data_dir: Path, port: int = 0) -> KaguyaServer:
    return KaguyaServer(data_dir, port)
