"""Sign in with Coppr: the loopback callback, token renewal (near expiry and after a 401, with the rotated
refresh token kept), reuse of a Coppr CLI / Desktop sign-in in the engine's credentials.json format, the
organization rule, sign-out, config compatibility, both credentials' headers on every call, and masking.
No test reaches the network: Coppr Cloud is a fake transport and the API a local mock server."""
from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

from plugins.coppr_kicad import auth
from plugins.coppr_kicad.api import CopprApiClient, CopprApiError
from plugins.coppr_kicad.config import AUTH_MODE_API_KEY, AUTH_MODE_SESSION, CopprConfig, load_config, save_config
from plugins.coppr_kicad.signin_page import PAGE as ENGINE_PAGE

SUPABASE = "https://project.example.supabase.co"
KEY = "sb_publishable_test"
USER = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
ORG = "11111111-1111-4111-8111-111111111111"
ORG2 = "22222222-2222-4222-8222-222222222222"
API_KEY = "cpr_testkey_valid_0000000000000000000000000000000"


class FakeCloud:
    """Coppr Cloud's auth and RPC endpoints; every call is recorded, every refresh rotates both tokens."""

    def __init__(self, organizations: Optional[List[Dict[str, Any]]] = None) -> None:
        self.calls: List[Tuple[str, str, Dict[str, str], Optional[Dict[str, Any]]]] = []
        self.organizations = organizations if organizations is not None else [
            {"id": ORG, "name": "Acme Hardware", "is_default": True},
            {"id": ORG2, "name": "Side Project", "is_default": False},
        ]
        self.valid_access = {"access-0"}
        self.valid_refresh = {"refresh-0"}
        self.rotation = 0
        self.refresh_status = 200
        self.logout_status = 204

    def __call__(self, method: str, url: str, headers: Dict[str, str], body: Optional[bytes],
                 timeout: float) -> Tuple[int, bytes]:
        parsed = json.loads(body.decode("utf-8")) if body else None
        self.calls.append((method, url, dict(headers), parsed))
        assert url.startswith(SUPABASE), url
        assert headers.get("apikey") == KEY
        path = url[len(SUPABASE):]
        bearer = (headers.get("Authorization") or "")[7:]
        if path == "/auth/v1/token?grant_type=refresh_token":
            if self.refresh_status != 200:
                return self.refresh_status, b'{"error_description":"Invalid Refresh Token: Already Used"}'
            if parsed["refresh_token"] not in self.valid_refresh:
                return 400, b'{"error_description":"Invalid Refresh Token: Already Used"}'
            self.valid_refresh.discard(parsed["refresh_token"])
            self.rotation += 1
            access, refresh = f"access-{self.rotation}", f"refresh-{self.rotation}"
            self.valid_access.add(access)
            self.valid_refresh.add(refresh)
            return 200, json.dumps({"access_token": access, "refresh_token": refresh, "expires_in": 3600,
                                    "user": {"id": USER, "email": "ada@example.com"}}).encode()
        if path == "/auth/v1/user":
            if bearer not in self.valid_access:
                return 401, b'{"msg":"invalid JWT"}'
            return 200, json.dumps({"id": USER, "email": "ada@example.com"}).encode()
        if path == "/auth/v1/logout?scope=local":
            return self.logout_status, b""
        if path == "/rest/v1/rpc/copper_list_my_organizations":
            if bearer not in self.valid_access:
                return 401, b'{"message":"JWT expired"}'
            return 200, json.dumps(self.organizations).encode()
        return 404, b"{}"

    def paths(self) -> List[str]:
        return [url[len(SUPABASE):] for _, url, _, _ in self.calls]


def _engine_bytes(fields: Dict[str, Any]) -> bytes:
    """What serde_json::to_vec_pretty writes for the engine's StoredSession (written out by hand here)."""
    lines = []
    for key in ("access_token", "refresh_token", "expires_at", "user_id", "email", "supabase_url"):
        if key not in fields:
            continue
        value = fields[key]
        lines.append(f'  "{key}": {value}' if isinstance(value, int) else f'  "{key}": "{value}"')
    return ("{\n" + ",\n".join(lines) + "\n}").encode("utf-8")


class _TempEnv(unittest.TestCase):
    """Every test gets its own config folder and credentials file; the real ones are never touched."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.config_path = self.tmp / "coppr-kicad" / "config.json"
        self.credentials = self.tmp / "home" / ".copper" / "credentials.json"
        self._env = mock.patch.dict(os.environ, {
            "COPPR_KICAD_CONFIG_PATH": str(self.config_path),
            "COPPER_CREDENTIALS_FILE": str(self.credentials),
            "COPPER_SUPABASE_URL": SUPABASE,
            "COPPER_SUPABASE_KEY": KEY,
        })
        self._env.start()
        self.cloud = FakeCloud()
        self.cloud_auth = auth.CloudAuth(transport=self.cloud)

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def session(self, **kwargs: Any) -> auth.CopprSession:
        return auth.CopprSession(self.config_path, auth=self.cloud_auth, **kwargs)

    def stored(self, *, access: str = "access-0", refresh: str = "refresh-0", seconds_left: int = 3600,
               email: Optional[str] = "ada@example.com") -> auth.StoredSession:
        return auth.StoredSession(access_token=access, refresh_token=refresh,
                                  expires_at=int(time.time()) + seconds_left, user_id=USER, email=email,
                                  supabase_url=SUPABASE)


# -- the loopback callback --------------------------------------------------------------------------------------
class CallbackParsingTests(unittest.TestCase):
    STATE = "0123456789abcdef0123456789abcdef"

    def _post(self, **fields: Any) -> bytes:
        return json.dumps(fields).encode("utf-8")

    def test_good_post_yields_both_tokens(self) -> None:
        got = auth.parse_callback(self._post(state=self.STATE, access_token="a", refresh_token="r", expires_in=900),
                                  self.STATE)
        self.assertEqual((got.access_token, got.refresh_token, got.expires_in), ("a", "r", 900))
        default = auth.parse_callback(self._post(state=self.STATE, access_token="a", refresh_token="r"), self.STATE)
        self.assertEqual(default.expires_in, 3600)

    def test_state_mismatch_is_refused_but_does_not_end_the_wait(self) -> None:
        for body in (self._post(state="guess", access_token="a", refresh_token="r"),
                     self._post(access_token="a", refresh_token="r")):
            with self.assertRaises(auth.CallbackRejected) as ctx:
                auth.parse_callback(body, self.STATE)
            self.assertEqual(ctx.exception.status, 403)
            self.assertFalse(ctx.exception.fatal)

    def test_error_param_with_the_right_state_ends_the_sign_in(self) -> None:
        with self.assertRaises(auth.CallbackRejected) as ctx:
            auth.parse_callback(self._post(state=self.STATE, error="access_denied",
                                           error_description="The person declined"), self.STATE)
        self.assertTrue(ctx.exception.fatal)
        self.assertIn("The person declined", ctx.exception.message)
        # an error from another page (wrong state) cannot end it
        with self.assertRaises(auth.CallbackRejected) as ctx:
            auth.parse_callback(self._post(state="other", error="access_denied"), self.STATE)
        self.assertFalse(ctx.exception.fatal)

    def test_incomplete_or_malformed_posts_are_refused(self) -> None:
        for body in (b"", b"not json", b"[]", self._post(state=self.STATE, access_token="a"),
                     self._post(state=self.STATE, access_token="", refresh_token="r")):
            with self.assertRaises(auth.CallbackRejected) as ctx:
                auth.parse_callback(body, self.STATE)
            self.assertEqual(ctx.exception.status, 400)
            self.assertFalse(ctx.exception.fatal)


class LoginServerTests(_TempEnv):
    def _post(self, server: auth.LoginServer, payload: Dict[str, Any],
              origin: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
        req = urllib.request.Request(f"http://127.0.0.1:{server.port}/callback",
                                     data=json.dumps(payload).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", **({"Origin": origin} if origin else {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def _wait_in_thread(self, server: auth.LoginServer, **kwargs: Any) -> Dict[str, Any]:
        box: Dict[str, Any] = {}

        def run() -> None:
            try:
                box["session"] = server.wait(**kwargs)
            except Exception as exc:  # noqa: BLE001
                box["error"] = exc
        box["thread"] = threading.Thread(target=run, daemon=True)
        box["thread"].start()
        return box

    def test_the_page_is_served_and_only_its_own_post_with_the_state_signs_in(self) -> None:
        server = auth.LoginServer(self.cloud_auth)
        self.assertTrue(server.url.startswith(f"http://127.0.0.1:{server.port}/?cli=1&state="))
        self.assertEqual(len(server.state), 32)
        box = self._wait_in_thread(server, timeout_s=20)
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/?cli=1&state={server.state}", timeout=5) as r:
            page = r.read().decode("utf-8")
        self.assertIn("Continue here to sign Coppr for KiCad in to Coppr Cloud.", page)
        self.assertIn(SUPABASE, page)                         # pointed at this project
        self.assertNotIn(auth.DEFAULT_SUPABASE_URL, page)

        # another page on this computer: wrong origin, then a guessed state; the wait goes on
        self.assertEqual(self._post(server, {"state": server.state, "access_token": "access-0",
                                             "refresh_token": "refresh-0"}, origin="http://evil.example")[0], 403)
        self.assertEqual(self._post(server, {"state": "guess", "access_token": "access-0",
                                             "refresh_token": "refresh-0"})[0], 403)
        # a token Coppr Cloud does not recognise is not kept
        self.assertEqual(self._post(server, {"state": server.state, "access_token": "forged",
                                             "refresh_token": "r"})[0], 401)
        self.assertTrue(box["thread"].is_alive())

        status, body = self._post(server, {"state": server.state, "access_token": "access-0",
                                           "refresh_token": "refresh-0", "expires_in": 3600},
                                  origin=f"http://127.0.0.1:{server.port}")
        self.assertEqual((status, body), (200, {"ok": True, "email": "ada@example.com"}))
        box["thread"].join(5)
        session = box["session"]
        self.assertEqual((session.access_token, session.refresh_token, session.user_id, session.email),
                         ("access-0", "refresh-0", USER, "ada@example.com"))
        self.assertEqual(session.supabase_url, SUPABASE)
        # single use: the port is closed once the session is in
        with self.assertRaises(urllib.error.URLError):
            urllib.request.urlopen(f"http://127.0.0.1:{server.port}/", timeout=2)

    def test_timeout_and_cancel_end_the_wait_and_close_the_port(self) -> None:
        server = auth.LoginServer(self.cloud_auth)
        started = time.monotonic()
        with self.assertRaises(auth.AuthError) as ctx:
            server.wait(timeout_s=1)
        self.assertIn("Timed out", str(ctx.exception))
        self.assertLess(time.monotonic() - started, 5)
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(auth.SignInCancelled):
            auth.LoginServer(self.cloud_auth).wait(timeout_s=30, cancel=cancel)

    def test_a_reported_failure_ends_the_wait_with_its_message(self) -> None:
        server = auth.LoginServer(self.cloud_auth)
        box = self._wait_in_thread(server, timeout_s=20)
        status, _ = self._post(server, {"state": server.state, "error": "access_denied",
                                        "error_description": "Google sign-in was cancelled"})
        self.assertEqual(status, 400)
        box["thread"].join(5)
        self.assertIsInstance(box.get("error"), auth.AuthError)
        self.assertIn("Google sign-in was cancelled", str(box["error"]))

    def test_the_server_never_logs_a_request(self) -> None:
        server = auth.LoginServer(self.cloud_auth)
        box = self._wait_in_thread(server, timeout_s=20)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self._post(server, {"state": server.state, "access_token": "access-0", "refresh_token": "refresh-0"})
            box["thread"].join(5)
        self.assertEqual(err.getvalue(), "")

    def test_every_kicad_wording_change_applies_to_the_engine_page(self) -> None:
        for old, _new in auth.PAGE_WORDING:
            self.assertIn(old, ENGINE_PAGE, f"the engine page no longer says {old!r}: update PAGE_WORDING")
        page = auth.sign_in_page(SUPABASE, KEY)
        for _old, new in auth.PAGE_WORDING:
            self.assertIn(new, page)
        self.assertIn('fetch("/callback"', page)
        self.assertIn(KEY, page)


# -- the plugin's own session ------------------------------------------------------------------------------------
class PluginSessionTests(_TempEnv):
    def test_browser_sign_in_keeps_the_session_and_the_billed_organization(self) -> None:
        sess = self.session()

        def fake_browser(url: str) -> None:
            state = url.split("state=", 1)[1]
            port = int(url.split(":")[2].split("/")[0])

            def post() -> None:
                time.sleep(0.2)
                req = urllib.request.Request(f"http://127.0.0.1:{port}/callback", method="POST",
                                             data=json.dumps({"state": state, "access_token": "access-0",
                                                              "refresh_token": "refresh-0"}).encode())
                urllib.request.urlopen(req, timeout=5).read()
            threading.Thread(target=post, daemon=True).start()

        status = sess.sign_in_with_browser(open_browser=fake_browser, timeout_s=20)
        self.assertTrue(status.signed_in)
        self.assertEqual((status.email, status.organization_id, status.organization_name),
                         ("ada@example.com", ORG, "Acme Hardware"))
        self.assertEqual(status.badge, "ada@example.com · Acme Hardware")
        self.assertEqual(sess.organization_id, ORG)
        stored = json.loads(auth.session_path(self.config_path).read_text(encoding="utf-8"))
        self.assertEqual(stored["source"], auth.SOURCE_PLUGIN)
        self.assertEqual(auth.session_path(self.config_path).parent, self.config_path.parent)
        if os.name != "nt":
            self.assertEqual(auth.session_path(self.config_path).stat().st_mode & 0o777, 0o600)

    def test_access_token_far_from_expiry_makes_no_call(self) -> None:
        sess = self.session()
        sess.complete_sign_in(self.stored(seconds_left=3600))
        self.cloud.calls.clear()
        self.assertEqual(sess.access_token(), "access-0")
        self.assertEqual(self.cloud.calls, [])

    def test_access_token_near_expiry_is_renewed_and_the_rotation_kept(self) -> None:
        sess = self.session()
        sess.complete_sign_in(self.stored(seconds_left=60))
        self.assertEqual(sess.access_token(), "access-1")
        kept = json.loads(auth.session_path(self.config_path).read_text(encoding="utf-8"))["session"]
        self.assertEqual((kept["access_token"], kept["refresh_token"]), ("access-1", "refresh-1"))
        self.assertGreater(kept["expires_at"], time.time() + 3000)
        # the next call uses the kept token; the spent refresh token is never sent again
        self.assertEqual(sess.access_token(), "access-1")
        self.assertEqual(self.cloud.paths().count("/auth/v1/token?grant_type=refresh_token"), 1)
        self.assertFalse(auth.session_path(self.config_path).with_suffix(".lock").exists())

    def test_refresh_after_401_renews_once_and_a_dead_refresh_token_signs_out(self) -> None:
        sess = self.session()
        sess.complete_sign_in(self.stored(seconds_left=3600))
        self.assertEqual(sess.refresh_after_401("access-0"), "access-1")
        # a stale refusal of a token already replaced returns the current one without spending another refresh
        self.assertEqual(sess.refresh_after_401("access-0"), "access-1")
        self.assertEqual(self.cloud.rotation, 1)
        self.cloud.refresh_status = 400
        self.assertIsNone(sess.refresh_after_401("access-1"))
        self.assertFalse(sess.signed_in)
        with self.assertRaises(auth.SessionExpired):
            sess.access_token()

    def test_sign_out_ends_the_session_on_the_server_and_always_forgets_it(self) -> None:
        sess = self.session()
        sess.complete_sign_in(self.stored())
        self.assertIsNone(sess.sign_out())
        method, url, headers, _ = self.cloud.calls[-1]
        self.assertEqual((method, url), ("POST", f"{SUPABASE}/auth/v1/logout?scope=local"))
        self.assertEqual(headers["Authorization"], "Bearer access-0")
        self.assertFalse(sess.signed_in)

        sess.complete_sign_in(self.stored())
        self.cloud.logout_status = 500
        warning = sess.sign_out()
        self.assertIn("removed anyway", warning or "")
        self.assertFalse(auth.session_path(self.config_path).exists())

    def test_organization_rule_default_else_only_else_refused(self) -> None:
        O = auth.Organization
        self.assertEqual(auth.billed_organization([O("a", "A"), O("b", "B", True)]).id, "b")
        self.assertEqual(auth.billed_organization([O("a", "A")]).id, "a")
        with self.assertRaises(auth.AuthError) as ctx:
            auth.billed_organization([O("a", "A"), O("b", "B")])
        self.assertEqual(str(ctx.exception), auth.CHOOSE_DEFAULT)
        with self.assertRaises(auth.AuthError):
            auth.billed_organization([])
        # several and none the default: still signed in, no organization header, and the reason shown
        self.cloud.organizations = [{"id": ORG, "name": "A"}, {"id": ORG2, "name": "B"}]
        status = self.session().complete_sign_in(self.stored())
        self.assertTrue(status.signed_in)
        self.assertIsNone(status.organization_id)
        self.assertEqual(status.message, auth.CHOOSE_DEFAULT)


# -- reuse of the Coppr CLI / Desktop sign-in --------------------------------------------------------------------
class CopperLoginReuseTests(_TempEnv):
    def write_credentials(self, *, seconds_left: int, email: Optional[str] = "ada@example.com",
                          supabase_url: str = SUPABASE) -> Dict[str, Any]:
        fields: Dict[str, Any] = {"access_token": "access-0", "refresh_token": "refresh-0",
                                  "expires_at": int(time.time()) + seconds_left, "user_id": USER,
                                  "supabase_url": supabase_url}
        if email is not None:
            fields["email"] = email
        self.credentials.parent.mkdir(parents=True, exist_ok=True)
        self.credentials.write_bytes(_engine_bytes(fields))
        return fields

    def test_engine_format_round_trips_byte_for_byte(self) -> None:
        for email in ("ada@example.com", None):
            fields = self.write_credentials(seconds_left=3600, email=email)
            original = self.credentials.read_bytes()
            loaded = auth.load_credentials(self.credentials)
            self.assertIsNotNone(loaded)
            auth.save_credentials(loaded, self.credentials)
            self.assertEqual(self.credentials.read_bytes(), original)
            self.assertEqual(json.loads(original), fields)
        self.assertIsNone(auth.load_credentials(self.tmp / "missing.json"))
        (self.tmp / "partial.json").write_text('{"access_token": "a"}', encoding="utf-8")
        self.assertIsNone(auth.load_credentials(self.tmp / "partial.json"))

    def test_reuse_is_offered_only_for_this_coppr_cloud(self) -> None:
        sess = self.session()
        self.assertFalse(sess.copper_login_available())
        self.write_credentials(seconds_left=3600, supabase_url="https://other.supabase.co")
        self.assertFalse(sess.copper_login_available())
        self.write_credentials(seconds_left=3600)
        self.assertTrue(sess.copper_login_available())

    def test_linked_sign_in_renews_into_the_same_file_in_the_engine_format(self) -> None:
        self.write_credentials(seconds_left=3600)
        sess = self.session()
        status = sess.use_copper_login()
        self.assertTrue(status.signed_in)
        self.assertEqual((status.source, status.organization_id), (auth.SOURCE_COPPER_LOGIN, ORG))
        state = json.loads(auth.session_path(self.config_path).read_text(encoding="utf-8"))
        self.assertNotIn("session", state)                  # the CLI's tokens stay in the CLI's file only
        self.assertNotIn("access-0", json.dumps(state))

        # near expiry: renewed under credentials.lock and written straight back, rotated
        before = json.loads(self.credentials.read_text(encoding="utf-8"))
        before["expires_at"] = int(time.time()) + 30
        self.credentials.write_bytes(_engine_bytes(before))
        self.assertEqual(sess.access_token(), "access-1")
        after = json.loads(self.credentials.read_text(encoding="utf-8"))
        self.assertEqual(list(after), ["access_token", "refresh_token", "expires_at", "user_id", "email",
                                       "supabase_url"])
        self.assertEqual((after["access_token"], after["refresh_token"]), ("access-1", "refresh-1"))
        self.assertEqual(self.credentials.read_bytes(), _engine_bytes(after))
        self.assertFalse(self.credentials.with_suffix(".lock").exists())
        self.assertEqual([p.name for p in self.credentials.parent.iterdir()], ["credentials.json"])

        # a 401 renews once more, again into the same file
        self.assertEqual(sess.refresh_after_401("access-1"), "access-2")
        self.assertEqual(json.loads(self.credentials.read_text(encoding="utf-8"))["refresh_token"], "refresh-2")

    def test_a_renewal_by_the_cli_meanwhile_is_picked_up_not_repeated(self) -> None:
        self.write_credentials(seconds_left=3600)
        sess = self.session()
        sess.use_copper_login()
        # the CLI renewed and rewrote the file after the plugin's token was refused
        rotated = json.loads(self.credentials.read_text(encoding="utf-8"))
        rotated.update(access_token="access-cli", refresh_token="refresh-cli")
        self.credentials.write_bytes(_engine_bytes(rotated))
        calls = len(self.cloud.calls)
        self.assertEqual(sess.refresh_after_401("access-0"), "access-cli")
        self.assertEqual(len(self.cloud.calls), calls)        # no refresh token spent

    def test_lock_held_by_another_process_is_waited_for_and_a_stale_one_taken_over(self) -> None:
        self.write_credentials(seconds_left=30)
        sess = self.session()
        state = {"source": auth.SOURCE_COPPER_LOGIN, "credentials_file": str(self.credentials), "user_id": USER}
        lock = self.credentials.with_suffix(".lock")
        lock.write_text("", encoding="utf-8")
        old = time.time() - 120
        os.utime(lock, (old, old))                            # its holder died long ago
        self.assertEqual(sess._linked_token(state, refused=None), "access-1")
        self.assertFalse(lock.exists())
        lock.write_text("", encoding="utf-8")                 # a live holder that never lets go
        held = auth.FileLock(self.credentials, wait_s=0.3)
        self.assertFalse(held.acquire())
        lock.unlink()

    def test_signing_the_plugin_out_never_ends_the_cli_session(self) -> None:
        self.write_credentials(seconds_left=3600)
        sess = self.session()
        sess.use_copper_login()
        self.assertIsNone(sess.sign_out())
        self.assertNotIn("/auth/v1/logout?scope=local", self.cloud.paths())
        self.assertTrue(self.credentials.exists())
        self.assertFalse(sess.signed_in)

    def test_a_different_account_in_the_file_is_not_used(self) -> None:
        self.write_credentials(seconds_left=3600)
        sess = self.session()
        sess.use_copper_login()
        other = json.loads(self.credentials.read_text(encoding="utf-8"))
        other["user_id"] = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        self.credentials.write_bytes(_engine_bytes(other))
        self.assertFalse(sess.status().signed_in)
        with self.assertRaises(auth.SessionExpired):
            sess.access_token()


# -- config compatibility -------------------------------------------------------------------------------------------
class ConfigAuthModeTests(_TempEnv):
    def test_old_and_unknown_auth_modes_read_as_api_key_and_session_round_trips(self) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps({"api_url": "https://api.copprlab.com", "api_key": API_KEY}),
                                    encoding="utf-8")
        self.assertEqual(load_config(self.config_path).auth_mode, AUTH_MODE_API_KEY)
        self.assertEqual(load_config(self.config_path).api_key, API_KEY)
        self.config_path.write_text(json.dumps({"api_key": API_KEY, "auth_mode": "oauth-magic"}), encoding="utf-8")
        self.assertEqual(load_config(self.config_path).auth_mode, AUTH_MODE_API_KEY)
        save_config(CopprConfig(api_key=API_KEY, auth_mode=AUTH_MODE_SESSION), self.config_path)
        loaded = load_config(self.config_path, strict=True)
        self.assertEqual((loaded.auth_mode, loaded.api_key), (AUTH_MODE_SESSION, API_KEY))
        self.assertEqual(CopprConfig().auth_mode, AUTH_MODE_API_KEY)

    def test_connection_label_for_both_credentials(self) -> None:
        self.assertEqual(auth.connection_label(AUTH_MODE_API_KEY, "", None), ("● Not configured", False))
        label, ok = auth.connection_label(AUTH_MODE_API_KEY, API_KEY, None)
        self.assertTrue(ok)
        self.assertNotIn(API_KEY, label)
        self.assertEqual(auth.connection_label(AUTH_MODE_SESSION, API_KEY, auth.SessionStatus(False)),
                         ("● Not signed in", False))
        signed = auth.SessionStatus(True, email="ada@example.com", organization_name="Acme Hardware")
        self.assertEqual(auth.connection_label(AUTH_MODE_SESSION, "", signed),
                         ("● Signed in · ada@example.com · Acme Hardware", True))
        self.assertFalse(auth.has_cloud_credential(AUTH_MODE_SESSION, API_KEY, self.config_path))
        self.assertTrue(auth.has_cloud_credential(AUTH_MODE_API_KEY, API_KEY, self.config_path))


# -- the API client's headers in both modes ---------------------------------------------------------------------------
class _RecordingApi:
    """A local stand-in for the Parser API: records each call's credential headers; refuses stale tokens."""

    def __init__(self) -> None:
        self.seen: List[Tuple[str, str, Optional[str], Optional[str]]] = []
        self.accepted_tokens = {API_KEY, "access-0"}
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                bearer = (self.headers.get("Authorization") or "")[7:]
                owner.seen.append((self.command, self.path.split("?")[0], bearer or None,
                                   self.headers.get("X-Coppr-Organization")))
                if self.path == "/health":
                    body, status = b'{"status":"ok","version":"test"}', 200
                elif bearer not in owner.accepted_tokens:
                    body, status = b'{"detail":"invalid session","reason":"invalid"}', 401
                elif self.path.startswith("/v1/reviews") and self.command == "POST":
                    body, status = b'{"review_id":"rev_1","status":"queued"}', 202
                elif self.path.startswith("/v1/jobs") and self.command == "POST":
                    body, status = b'{"job_id":"job_1","status":"queued"}', 202
                elif self.path.startswith("/v1/jobs"):
                    body, status = b'{"jobs":[],"count":0}', 200
                else:
                    body, status = b'{"mpn":"X"}', 200
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _handle  # noqa: N815

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class ApiHeadersTests(_TempEnv):
    def setUp(self) -> None:
        super().setUp()
        self.api = _RecordingApi()

    def tearDown(self) -> None:
        self.api.close()
        super().tearDown()

    def _exercise(self, client: CopprApiClient) -> None:
        client.get_part("X")
        client.list_jobs(limit=1, include_cost=False)
        pdf = self.tmp / "ds.pdf"
        pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        client.submit_job_pdf(pdf_path=pdf, manufacturer="TI", mpn="X")
        zip_path = self.tmp / "board.zip"
        zip_path.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        client.submit_review(zip_path, mode="full")

    def test_api_key_mode_sends_the_key_and_no_organization_header(self) -> None:
        cfg = CopprConfig(api_url=self.api.url, api_key=API_KEY)
        client = CopprApiClient.from_config(cfg, config_path=self.config_path, max_retries=0)
        self.assertIsNone(client.session)
        self._exercise(client)
        self.assertEqual({(b, o) for _, _, b, o in self.api.seen}, {(API_KEY, None)})
        self.assertEqual(len(self.api.seen), 4)

    def test_session_mode_sends_the_token_and_the_organization_on_every_call(self) -> None:
        self.session().complete_sign_in(self.stored())
        cfg = CopprConfig(api_url=self.api.url, api_key=API_KEY, auth_mode=AUTH_MODE_SESSION)
        client = CopprApiClient.from_config(cfg, config_path=self.config_path, max_retries=0)
        self.assertTrue(client.has_credentials)
        client.session.auth = self.cloud_auth
        self._exercise(client)
        self.assertEqual({(b, o) for _, _, b, o in self.api.seen}, {("access-0", ORG)})
        self.assertEqual({p for _, p, _, _ in self.api.seen}, {"/v1/parts", "/v1/jobs", "/v1/reviews"})

    def test_a_401_is_answered_by_one_renewal_and_one_retry(self) -> None:
        sess = self.session()
        sess.complete_sign_in(self.stored())
        self.api.accepted_tokens = {"access-1"}               # the server already refuses access-0
        client = CopprApiClient(self.api.url, session=sess, max_retries=0)
        zip_path = self.tmp / "board.zip"
        zip_path.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        client.submit_review(zip_path, mode="full")           # a POST that is never retried for 5xx
        self.assertEqual([b for _, _, b, _ in self.api.seen], ["access-0", "access-1"])
        kept = json.loads(auth.session_path(self.config_path).read_text(encoding="utf-8"))["session"]
        self.assertEqual(kept["refresh_token"], "refresh-1")

        # refused again after the renewal: one renewal only, then the person is asked to sign in again
        self.api.accepted_tokens = set()
        self.api.seen.clear()
        with self.assertRaises(CopprApiError) as ctx:
            client.get_part("X")
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("Sign in again", ctx.exception.friendly_message)
        self.assertEqual(len(self.api.seen), 2)
        for secret in ("access-1", "access-2", "refresh-1", "refresh-2"):
            self.assertNotIn(secret, str(ctx.exception))

    def test_session_mode_without_a_sign_in_refuses_before_sending(self) -> None:
        cfg = CopprConfig(api_url=self.api.url, auth_mode=AUTH_MODE_SESSION)
        client = CopprApiClient.from_config(cfg, config_path=self.config_path, max_retries=0)
        self.assertFalse(client.has_credentials)
        with self.assertRaises(CopprApiError) as ctx:
            client.get_part("X")
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(self.api.seen, [])
        self.assertIn("not signed in", client.test_connection()["message"])


# -- masking ------------------------------------------------------------------------------------------------------------
class MaskingTests(_TempEnv):
    def test_no_token_appears_in_any_summary_or_log_output(self) -> None:
        stored = self.stored(access="access-SECRET", refresh="refresh-SECRET")
        self.assertNotIn("SECRET", repr(stored))
        self.assertNotIn("SECRET", repr(auth.CallbackSession(access_token="access-SECRET",
                                                             refresh_token="refresh-SECRET")))
        sess = self.session()
        self.cloud.valid_access.add("access-SECRET")
        status = sess.complete_sign_in(stored)
        for text in (repr(status), status.badge, str(auth.connection_label(AUTH_MODE_SESSION, "", status))):
            self.assertNotIn("SECRET", text)
        cfg = CopprConfig(api_key=API_KEY, auth_mode=AUTH_MODE_SESSION)
        self.assertNotIn(API_KEY, json.dumps(cfg.safe_summary()))
        for status_code in (400, 500):
            self.cloud.refresh_status = status_code
            with self.assertRaises(auth.AuthError) as ctx:
                auth.CloudAuth(transport=self.cloud).refresh(stored)
            self.assertNotIn("SECRET", str(ctx.exception))
        self.cloud.refresh_status = 400
        self.assertIsNone(sess.refresh_after_401("access-SECRET"))


class DefaultTransportTests(unittest.TestCase):
    def test_urllib_transport_returns_error_statuses_and_wraps_network_failures(self) -> None:
        class Resp(io.BytesIO):
            status = 200

            def __enter__(self) -> "Resp":
                return self

            def __exit__(self, *exc: Any) -> None:
                return None

        seen: Dict[str, Any] = {}

        def fake_urlopen(request: urllib.request.Request, timeout: float) -> Resp:
            seen.update(url=request.full_url, method=request.get_method(), apikey=request.get_header("Apikey"))
            return Resp(b'{"ok":true}')

        with mock.patch.object(urllib.request, "urlopen", fake_urlopen):
            status, body = auth.urllib_transport("POST", f"{SUPABASE}/auth/v1/logout?scope=local",
                                                 {"apikey": KEY}, b"", 5)
        self.assertEqual((status, body, seen["method"], seen["apikey"]), (200, b'{"ok":true}', "POST", KEY))

        def refusing(request: urllib.request.Request, timeout: float) -> Any:
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"msg":"no"}'))

        with mock.patch.object(urllib.request, "urlopen", refusing):
            self.assertEqual(auth.urllib_transport("GET", f"{SUPABASE}/auth/v1/user", {}, None, 5),
                             (401, b'{"msg":"no"}'))

        def unreachable(request: urllib.request.Request, timeout: float) -> Any:
            raise urllib.error.URLError("no route to host")

        with mock.patch.object(urllib.request, "urlopen", unreachable):
            with self.assertRaises(auth.AuthError):
                auth.urllib_transport("GET", f"{SUPABASE}/auth/v1/user", {}, None, 5)


if __name__ == "__main__":
    unittest.main()
