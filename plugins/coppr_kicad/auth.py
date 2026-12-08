"""Sign in with Coppr: a Coppr Cloud session for the plugin, beside the API key (stdlib only).

The flow mirrors the Coppr engine's ``copper login`` (``copper-cloud/src/auth.rs``):

* **Sign-in.** The plugin listens on ``127.0.0.1`` on a free port and opens the Coppr sign-in page it serves
  there (``/?cli=1&state=<128-bit nonce>``). The page signs in against Coppr Cloud in the browser (email and
  password, or Google with PKCE, both done by the page) and posts the session to ``/callback`` on the same
  origin. The plugin accepts one post: same origin, the exact state, both tokens, and an access token Coppr
  Cloud recognises (``GET /auth/v1/user``). Tokens never appear in a URL, a redirect or the browser history.
  The wait ends after five minutes, or when the person cancels.
* **Refresh.** An access token is renewed two minutes before it expires, and once more after a 401. Coppr
  Cloud rotates the refresh token on every use, so each renewal happens under a lock file and the rotated
  pair is written back at once; a second process waits, re-reads, and finds the first one's tokens.
* **Sign-out.** The plugin's own session is ended on the server (``/auth/v1/logout?scope=local``: this
  computer only) and its file removed, whatever the server says.
* **Organization.** The organization billed is the person's default organization, else their only one
  (``copper_list_my_organizations``); several with none the default is refused in words, never guessed.
  Session calls carry it as ``X-Coppr-Organization``.

**Reusing a Coppr CLI / Desktop sign-in.** When ``~/.copper/credentials.json`` (``copper login``) holds a
session for the same Coppr Cloud project, the plugin can use it instead of signing in again. That file is
read and written exactly as the engine does (same fields and order, same lock file, same atomic replace), so
a renewal by the plugin keeps the rotated tokens there and never signs the CLI out. Signing the plugin out
only forgets the link; it never ends the CLI's session.

The plugin's own state lives in ``session.json`` beside ``config.json`` in the user config folder (0600 on
POSIX), never inside a KiCad project. Nothing here logs or returns a token in a summary.
"""
from __future__ import annotations

import dataclasses
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import default_config_path
from .signin_page import PAGE as _ENGINE_SIGN_IN_PAGE
from .version import __version__

# The Coppr Cloud project and its publishable key (public by design: the sign-in page carries them), as the
# engine's copper-cloud crate defines them; COPPER_SUPABASE_URL / COPPER_SUPABASE_KEY point both at another.
DEFAULT_SUPABASE_URL = "https://nfyhhinszpieazzmsdqq.supabase.co"
DEFAULT_PUBLISHABLE_KEY = "sb_publishable_sC9KdiNgPvNZHwmOpYu6qQ_zjmHkMNA"

REFRESH_MARGIN_SECONDS = 120
LOGIN_TIMEOUT_S = 300
LOCK_WAIT_S = 15.0
LOCK_STALE_S = 30.0
MAX_CALLBACK_BYTES = 64 * 1024
SESSION_FILE_NAME = "session.json"

SOURCE_PLUGIN = "coppr_kicad"
SOURCE_COPPER_LOGIN = "copper_login"

CHOOSE_DEFAULT = "Choose a default organization at copprlab.com/console"
NO_ORGANIZATION = (
    "Your Coppr account belongs to no organization, so there is no one to bill. "
    "Create one at copprlab.com/console"
)
SIGN_IN_AGAIN = "Your Coppr sign-in has expired. Sign in again in Settings."

Transport = Callable[[str, str, Dict[str, str], Optional[bytes], float], Tuple[int, bytes]]


class AuthError(RuntimeError):
    """A sign-in, renewal or organization lookup that did not succeed (the message is safe to show)."""


class SessionExpired(AuthError):
    """The session cannot be renewed: the person must sign in again."""


class SignInCancelled(AuthError):
    """The person cancelled the browser sign-in."""


def cloud_project() -> Tuple[str, str]:
    """The Coppr Cloud project URL and publishable key (the engine's defaults, or its environment overrides)."""
    url = (os.environ.get("COPPER_SUPABASE_URL") or "").strip().rstrip("/") or DEFAULT_SUPABASE_URL
    key = (os.environ.get("COPPER_SUPABASE_KEY") or "").strip() or DEFAULT_PUBLISHABLE_KEY
    return url, key


def urllib_transport(method: str, url: str, headers: Dict[str, str], body: Optional[bytes],
                     timeout: float) -> Tuple[int, bytes]:
    """One HTTPS call: (status, body). An HTTP error status is returned, not raised."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read() or b""
        except OSError:
            raw = b""
        return int(exc.code), raw
    except (urllib.error.URLError, OSError) as exc:
        raise AuthError(f"Could not reach Coppr Cloud: {getattr(exc, 'reason', exc)}") from None


# -- the stored session (the engine's StoredSession) ------------------------------------------------------------
@dataclasses.dataclass
class StoredSession:
    access_token: str = dataclasses.field(repr=False)
    refresh_token: str = dataclasses.field(repr=False)
    expires_at: int
    user_id: str
    email: Optional[str]
    supabase_url: str

    def seconds_left(self, now: Optional[float] = None) -> float:
        return self.expires_at - (time.time() if now is None else now)

    def to_engine_dict(self) -> Dict[str, Any]:
        """The fields in the engine's order; ``email`` is omitted when unknown (serde ``skip_serializing_if``)."""
        out: Dict[str, Any] = {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": int(self.expires_at),
            "user_id": self.user_id,
        }
        if self.email is not None:
            out["email"] = self.email
        out["supabase_url"] = self.supabase_url
        return out

    @classmethod
    def from_dict(cls, raw: Any) -> Optional["StoredSession"]:
        """The session a JSON object holds, or None when it lacks a required field (as serde would refuse)."""
        if not isinstance(raw, dict):
            return None
        try:
            strings = {k: raw[k] for k in ("access_token", "refresh_token", "user_id", "supabase_url")}
            expires_at = raw["expires_at"]
        except KeyError:
            return None
        if not all(isinstance(v, str) for v in strings.values()):
            return None
        if isinstance(expires_at, bool) or not isinstance(expires_at, int):
            return None
        email = raw.get("email")
        if email is not None and not isinstance(email, str):
            return None
        return cls(expires_at=expires_at, email=email, **strings)


def engine_json(session: StoredSession) -> str:
    """The bytes ``serde_json::to_vec_pretty`` writes for a StoredSession (two-space indent, no trailing newline)."""
    return json.dumps(session.to_engine_dict(), indent=2, ensure_ascii=False)


def credentials_path() -> Path:
    """``~/.copper/credentials.json`` (``copper login``), or ``COPPER_CREDENTIALS_FILE``, as the engine finds it."""
    override = (os.environ.get("COPPER_CREDENTIALS_FILE") or "").strip()
    if override:
        return Path(override)
    home = os.environ.get("USERPROFILE") or os.environ.get("HOME") or "."
    return Path(home) / ".copper" / "credentials.json"


def load_credentials(path: Optional[Path] = None) -> Optional[StoredSession]:
    target = Path(path) if path is not None else credentials_path()
    try:
        return StoredSession.from_dict(json.loads(target.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def save_credentials(session: StoredSession, path: Optional[Path] = None) -> Path:
    """Write the engine's file atomically, exactly as ``auth::save_session`` does: ``<file>.<pid>.tmp`` then
    a rename over it, 0600 on POSIX."""
    target = Path(path) if path is not None else credentials_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        with open(temporary, "w", encoding="utf-8", newline="") as handle:
            handle.write(engine_json(session))
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    except Exception:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    return target


class FileLock:
    """The engine's ``CredentialsLock``: a ``<name>.lock`` file created exclusively, waited on for up to
    fifteen seconds, and taken over when a holder that died left it older than thirty."""

    def __init__(self, guarded: Path, wait_s: float = LOCK_WAIT_S, stale_s: float = LOCK_STALE_S) -> None:
        self.path = Path(guarded).with_suffix(".lock")
        self.wait_s = wait_s
        self.stale_s = stale_s
        self._held = False

    def acquire(self) -> bool:
        deadline = time.monotonic() + self.wait_s
        while True:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(str(self.path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                os.close(fd)
                self._held = True
                return True
            except FileExistsError:
                try:
                    stale = time.time() - self.path.stat().st_mtime > self.stale_s
                except OSError:
                    stale = False
                if stale:
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.1)
            except OSError:
                return False

    def release(self) -> None:
        if self._held:
            self._held = False
            try:
                self.path.unlink()
            except OSError:
                pass

    def __enter__(self) -> "FileLock":
        if not self.acquire():
            raise AuthError("Another program is renewing this Coppr sign-in; try again in a moment.")
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.release()


# -- Coppr Cloud's auth and organization calls -------------------------------------------------------------------
@dataclasses.dataclass(frozen=True)
class Organization:
    id: str
    name: str
    is_default: bool = False


def billed_organization(organizations: List[Organization]) -> Organization:
    """The default organization, else the only one; several with none the default, or none, is refused."""
    for org in organizations:
        if org.is_default:
            return org
    if len(organizations) == 1:
        return organizations[0]
    raise AuthError(NO_ORGANIZATION if not organizations else CHOOSE_DEFAULT)


def _detail(raw: bytes) -> str:
    try:
        body = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return "no detail"
    if isinstance(body, dict):
        for key in ("error_description", "msg", "message", "error"):
            if isinstance(body.get(key), str):
                return body[key][:300]
    return "no detail"


class CloudAuth:
    """Coppr Cloud's auth endpoints and the organization RPC, called as the signed-in person."""

    def __init__(self, url: Optional[str] = None, publishable_key: Optional[str] = None, *,
                 transport: Optional[Transport] = None, timeout_s: float = 20.0) -> None:
        default_url, default_key = cloud_project()
        self.url = (url or default_url).rstrip("/")
        self.publishable_key = publishable_key or default_key
        self.transport = transport or urllib_transport
        self.timeout_s = timeout_s

    def _call(self, method: str, path: str, *, token: Optional[str] = None,
              body: Optional[Dict[str, Any]] = None) -> Tuple[int, bytes]:
        headers = {"apikey": self.publishable_key, "Accept": "application/json",
                   "User-Agent": f"coppr-kicad/{__version__}"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        return self.transport(method, f"{self.url}{path}", headers, data, self.timeout_s)

    def refresh(self, session: StoredSession) -> StoredSession:
        """Trade the refresh token for a new pair (the old refresh token is spent). A refusal from Coppr Cloud
        is SessionExpired; an unreachable server is AuthError."""
        status, raw = self._call("POST", "/auth/v1/token?grant_type=refresh_token",
                                 body={"refresh_token": session.refresh_token})
        if not 200 <= status < 300:
            if 400 <= status < 500:
                raise SessionExpired(f"{SIGN_IN_AGAIN} ({_detail(raw)})")
            raise AuthError(f"Coppr Cloud could not renew the sign-in (HTTP {status}): {_detail(raw)}")
        try:
            token = json.loads(raw.decode("utf-8"))
            access, refresh = token["access_token"], token["refresh_token"]
        except (ValueError, KeyError, TypeError):
            raise AuthError("Coppr Cloud answered the renewal with an unexpected body.") from None
        if not isinstance(access, str) or not isinstance(refresh, str):
            raise AuthError("Coppr Cloud answered the renewal with an unexpected body.")
        user = token.get("user") if isinstance(token.get("user"), dict) else {}
        expires_at = token.get("expires_at")
        if not isinstance(expires_at, int) or isinstance(expires_at, bool):
            expires_in = token.get("expires_in")
            expires_at = int(time.time()) + (expires_in if isinstance(expires_in, int) else 3600)
        return StoredSession(
            access_token=access,
            refresh_token=refresh,
            expires_at=int(expires_at),
            user_id=str(user.get("id") or session.user_id),
            email=user.get("email") if isinstance(user.get("email"), str) else session.email,
            supabase_url=session.supabase_url,
        )

    def fetch_user(self, access_token: str) -> Tuple[str, Optional[str]]:
        """Who an access token belongs to: (user id, email)."""
        status, raw = self._call("GET", "/auth/v1/user", token=access_token)
        if not 200 <= status < 300:
            raise AuthError(f"Coppr Cloud sign-in failed (HTTP {status}): {_detail(raw)}")
        try:
            user = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise AuthError("Coppr Cloud answered with an unexpected user body.") from None
        if not isinstance(user, dict) or not isinstance(user.get("id"), str):
            raise AuthError("the user response carried no id")
        return user["id"], user.get("email") if isinstance(user.get("email"), str) else None

    def revoke(self, session: StoredSession) -> None:
        """End this computer's session on the server (``scope=local``); a 401 means it already ended."""
        status, raw = self._call("POST", "/auth/v1/logout?scope=local", token=session.access_token)
        if not (200 <= status < 300 or status == 401):
            raise AuthError(f"Coppr Cloud did not confirm the sign-out (HTTP {status}): {_detail(raw)}")

    def organizations(self, access_token: str) -> List[Organization]:
        status, raw = self._call("POST", "/rest/v1/rpc/copper_list_my_organizations", token=access_token, body={})
        if not 200 <= status < 300:
            if status in (401, 403):
                raise SessionExpired(SIGN_IN_AGAIN)
            raise AuthError(f"Your Coppr organizations could not be read (HTTP {status}).")
        try:
            rows = json.loads(raw.decode("utf-8"))
        except ValueError:
            rows = None
        if not isinstance(rows, list):
            raise AuthError("copper_list_my_organizations returned something other than a list of organizations")
        out: List[Organization] = []
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                out.append(Organization(id=row["id"], name=str(row.get("name") or row["id"]),
                                        is_default=bool(row.get("is_default"))))
        return out


# -- the loopback sign-in ----------------------------------------------------------------------------------------
# The engine's page speaks to a terminal in its loopback mode; served by the plugin it speaks to KiCad.
PAGE_WORDING = (
    ("Coppr desktop · Coppr CLI", "Coppr desktop · Coppr CLI · Coppr for KiCad"),
    ("Keep the terminal open until it confirms", "Keep KiCad open until it confirms"),
    ("Continue here to sign the Coppr CLI in to Coppr Cloud.", "Continue here to sign Coppr for KiCad in to Coppr Cloud."),
    ("Sign up with Google for instant CLI login, or confirm your email and run copper login again.",
     "Sign up with Google for instant sign-in, or confirm your email and sign in again from KiCad."),
    ("Handing the session to your terminal…", "Handing the session to KiCad…"),
    ("). Run copper login again.", "). Sign in again from KiCad."),
    ("Return to your terminal", "Return to KiCad"),
    ("The Coppr CLI is signed in", "Coppr for KiCad is signed in"),
    ("Check your email and confirm the address, then run copper login again.",
     "Check your email and confirm the address, then sign in again from KiCad."),
    ("Your terminal receives it on this computer only", "KiCad receives it on this computer only"),
    ("Sign in — Coppr CLI", "Sign in — Coppr for KiCad"),
)


def sign_in_page(url: Optional[str] = None, publishable_key: Optional[str] = None) -> str:
    """The engine's sign-in page with KiCad wording, pointed at this project when it is not production."""
    page = _ENGINE_SIGN_IN_PAGE
    for old, new in PAGE_WORDING:
        page = page.replace(old, new)
    default_url, default_key = cloud_project()
    page = page.replace(DEFAULT_SUPABASE_URL, (url or default_url).rstrip("/"))
    return page.replace(DEFAULT_PUBLISHABLE_KEY, publishable_key or default_key)


@dataclasses.dataclass
class CallbackSession:
    access_token: str = dataclasses.field(repr=False)
    refresh_token: str = dataclasses.field(repr=False)
    expires_in: int = 3600


class CallbackRejected(Exception):
    """A post to /callback that is not accepted; ``fatal`` ends the sign-in (the page reported a failure)."""

    def __init__(self, status: int, message: str, *, fatal: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.fatal = fatal


def parse_callback(body: bytes, expected_state: str) -> CallbackSession:
    """The session the sign-in page posted, checked against the plugin's state (constant-time). A post with
    another state is refused and the wait goes on (another page on this computer cannot end it); a post with
    the right state that carries an ``error`` ends the sign-in with that error."""
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, ValueError):
        data = None
    if not isinstance(data, dict):
        raise CallbackRejected(400, "the session was incomplete")
    state = data.get("state")
    if not isinstance(state, str) or not hmac.compare_digest(state.encode("utf-8"), expected_state.encode("utf-8")):
        raise CallbackRejected(403, "this sign-in page is stale; sign in again from KiCad")
    error = data.get("error_description") or data.get("error")
    if error:
        raise CallbackRejected(400, f"Coppr Cloud sign-in failed: {str(error)[:300]}", fatal=True)
    access, refresh = data.get("access_token"), data.get("refresh_token")
    if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
        raise CallbackRejected(400, "the session was incomplete")
    expires_in = data.get("expires_in")
    if not isinstance(expires_in, int) or isinstance(expires_in, bool) or expires_in <= 0:
        expires_in = 3600
    return CallbackSession(access_token=access, refresh_token=refresh, expires_in=expires_in)


class LoginServer:
    """Serve the sign-in page on 127.0.0.1 until it posts one session, the timeout passes, or a cancel."""

    def __init__(self, auth: CloudAuth, port: int = 0) -> None:
        self.auth = auth
        self.state = secrets.token_hex(16)    # 128 bits from the operating system
        self._page = sign_in_page(auth.url, auth.publishable_key).encode("utf-8")
        self._result: Optional[StoredSession] = None
        self._failure: Optional[str] = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "coppr-kicad"
            sys_version = ""

            def log_message(self, *_args: Any) -> None:    # never log a request (a body may hold tokens)
                return

            def _send(self, status: int, content_type: str, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, status: int, payload: Dict[str, Any]) -> None:
                self._send(status, "application/json", json.dumps(payload).encode("utf-8"))

            def do_GET(self) -> None:  # noqa: N802 - http.server's naming
                if urllib.parse.urlsplit(self.path).path == "/":
                    self._send(200, "text/html; charset=utf-8", owner._page)
                else:
                    self._send(404, "text/plain", b"not found")

            def do_POST(self) -> None:  # noqa: N802
                if urllib.parse.urlsplit(self.path).path != "/callback":
                    self._send(404, "text/plain", b"not found")
                    return
                status, payload = owner._accept(self.headers.get("Origin"), self._body())
                self._json(status, payload)

            def _body(self) -> bytes:
                try:
                    length = min(int(self.headers.get("Content-Length") or 0), MAX_CALLBACK_BYTES)
                except ValueError:
                    length = 0
                return self.rfile.read(length) if length > 0 else b""

        self._server = HTTPServer(("127.0.0.1", port), Handler)
        self._server.timeout = 0.2

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?cli=1&state={self.state}"

    def _accept(self, origin: Optional[str], body: bytes) -> Tuple[int, Dict[str, Any]]:
        if self._result is not None or self._failure is not None:
            return 409, {"error": "this sign-in is already finished"}
        # same origin only: another page on this computer can reach a loopback port, not claim its origin
        if origin and origin not in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"):
            return 403, {"error": "wrong origin"}
        try:
            posted = parse_callback(body, self.state)
        except CallbackRejected as exc:
            if exc.fatal:
                self._failure = exc.message
            return exc.status, {"error": exc.message}
        try:
            user_id, email = self.auth.fetch_user(posted.access_token)    # prove the token is real first
        except AuthError as exc:
            return 401, {"error": str(exc)}
        self._result = StoredSession(
            access_token=posted.access_token,
            refresh_token=posted.refresh_token,
            expires_at=int(time.time()) + posted.expires_in,
            user_id=user_id,
            email=email,
            supabase_url=self.auth.url,
        )
        return 200, {"ok": True, "email": email}

    def wait(self, timeout_s: float = LOGIN_TIMEOUT_S, cancel: Optional[threading.Event] = None) -> StoredSession:
        """The session the page posted. Single use: the port is closed when this returns or raises."""
        deadline = time.monotonic() + max(1.0, float(timeout_s))
        try:
            while True:
                if self._result is not None:
                    return self._result
                if self._failure is not None:
                    raise AuthError(self._failure)
                if cancel is not None and cancel.is_set():
                    raise SignInCancelled("Sign-in cancelled.")
                if time.monotonic() >= deadline:
                    raise AuthError(
                        f"Timed out after {int(timeout_s)} s waiting for the browser sign-in; sign in again."
                    )
                self._server.handle_request()
        finally:
            self.close()

    def close(self) -> None:
        try:
            self._server.server_close()
        except OSError:
            pass


# -- the plugin's session --------------------------------------------------------------------------------------
@dataclasses.dataclass(frozen=True)
class SessionStatus:
    """What Settings shows: never a token."""
    signed_in: bool
    source: Optional[str] = None
    email: Optional[str] = None
    user_id: Optional[str] = None
    organization_id: Optional[str] = None
    organization_name: Optional[str] = None
    message: str = ""

    @property
    def badge(self) -> str:
        if not self.signed_in:
            return "Not signed in"
        who = self.email or self.user_id or "signed in"
        org = self.organization_name or "no organization"
        return f"{who} · {org}"


def session_path(config_path: Optional[Path] = None) -> Path:
    """``session.json`` beside the plugin's ``config.json`` in the user config folder."""
    return Path(config_path if config_path is not None else default_config_path()).parent / SESSION_FILE_NAME


def _write_private_json(target: Path, payload: Dict[str, Any]) -> None:
    existed_dir = target.parent.is_dir()
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt" and not existed_dir:
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass
    fd, tmp_name = tempfile.mkstemp(prefix=".session-", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


class CopprSession:
    """The plugin's Coppr Cloud session: its own sign-in, or a link to the Coppr CLI / Desktop sign-in.

    ``session.json`` holds ``{"version": 1, "source": "coppr_kicad", "session": {...}, "organization": ...}``
    for the plugin's own sign-in, or ``{"version": 1, "source": "copper_login", "credentials_file": ...,
    "user_id": ..., "organization": ...}`` for a linked CLI sign-in (whose tokens stay in that file only)."""

    def __init__(self, config_path: Optional[Path] = None, *, auth: Optional[CloudAuth] = None,
                 credentials_file: Optional[Path] = None, clock: Callable[[], float] = time.time) -> None:
        self.path = session_path(config_path)
        self.auth = auth or CloudAuth()
        self._credentials_file = Path(credentials_file) if credentials_file is not None else None
        self._clock = clock

    # -- the session file -----------------------------------------------------------------------------------
    def _read(self) -> Optional[Dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict) or raw.get("source") not in (SOURCE_PLUGIN, SOURCE_COPPER_LOGIN):
            return None
        return raw

    def _write(self, payload: Dict[str, Any]) -> None:
        _write_private_json(self.path, {"version": 1, **payload})

    def _forget(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def credentials_file(self) -> Path:
        return self._credentials_file or credentials_path()

    def _linked_file(self, state: Dict[str, Any]) -> Path:
        linked = state.get("credentials_file")
        return Path(linked) if isinstance(linked, str) and linked else self.credentials_file()

    # -- what is signed in ----------------------------------------------------------------------------------
    def status(self) -> SessionStatus:
        state = self._read()
        if state is None:
            return SessionStatus(signed_in=False)
        org = state.get("organization") if isinstance(state.get("organization"), dict) else {}
        message = str(state.get("organization_message") or "")
        if state["source"] == SOURCE_PLUGIN:
            stored = StoredSession.from_dict(state.get("session"))
            if stored is None:
                return SessionStatus(signed_in=False, message=SIGN_IN_AGAIN)
            email, user_id = stored.email, stored.user_id
        else:
            linked = load_credentials(self._linked_file(state))
            if linked is None or linked.user_id != state.get("user_id"):
                return SessionStatus(signed_in=False, source=SOURCE_COPPER_LOGIN,
                                     message="The Coppr CLI / Desktop sign-in is gone; sign in again.")
            email, user_id = linked.email, linked.user_id
        return SessionStatus(signed_in=True, source=state["source"], email=email, user_id=user_id,
                             organization_id=org.get("id"), organization_name=org.get("name"), message=message)

    @property
    def signed_in(self) -> bool:
        return self.status().signed_in

    @property
    def organization_id(self) -> Optional[str]:
        state = self._read() or {}
        org = state.get("organization")
        return org.get("id") if isinstance(org, dict) and isinstance(org.get("id"), str) else None

    def copper_login_available(self) -> bool:
        """A ``copper login`` session for this Coppr Cloud project exists on this computer."""
        stored = load_credentials(self.credentials_file())
        return stored is not None and stored.supabase_url.rstrip("/") == self.auth.url

    # -- tokens ---------------------------------------------------------------------------------------------
    def access_token(self) -> str:
        """A token with more than two minutes left, renewed (and the rotation written back) when needed."""
        state = self._read()
        if state is None:
            raise SessionExpired("Not signed in to Coppr. Sign in in Settings.")
        if state["source"] == SOURCE_COPPER_LOGIN:
            return self._linked_token(state, refused=None)
        stored = StoredSession.from_dict(state.get("session"))
        if stored is None:
            raise SessionExpired(SIGN_IN_AGAIN)
        if stored.seconds_left(self._clock()) > REFRESH_MARGIN_SECONDS:
            return stored.access_token
        return self._own_token(refused=None)

    def refresh_after_401(self, refused: str) -> Optional[str]:
        """One renewal after the API refused ``refused``: a different token, or None (sign in again)."""
        state = self._read()
        if state is None:
            return None
        try:
            if state["source"] == SOURCE_COPPER_LOGIN:
                token = self._linked_token(state, refused=refused)
            else:
                token = self._own_token(refused=refused)
        except AuthError:
            return None
        return token if token != refused else None

    def _own_token(self, refused: Optional[str]) -> str:
        with FileLock(self.path):
            state = self._read()
            if state is None or state.get("source") != SOURCE_PLUGIN:
                raise SessionExpired("Not signed in to Coppr. Sign in in Settings.")
            stored = StoredSession.from_dict(state.get("session"))
            if stored is None:
                raise SessionExpired(SIGN_IN_AGAIN)
            if refused is None and stored.seconds_left(self._clock()) > REFRESH_MARGIN_SECONDS:
                return stored.access_token          # another thread or process renewed it meanwhile
            if refused is not None and stored.access_token != refused:
                return stored.access_token
            try:
                renewed = self.auth.refresh(stored)
            except SessionExpired:
                self._forget()                      # the refresh token is dead: this sign-in is over
                raise
            self._write({**state, "session": renewed.to_engine_dict()})
            return renewed.access_token

    def _linked_token(self, state: Dict[str, Any], refused: Optional[str]) -> str:
        path = self._linked_file(state)
        stored = load_credentials(path)
        self._check_linked(stored, state)
        assert stored is not None
        if refused is None and stored.seconds_left(self._clock()) > REFRESH_MARGIN_SECONDS:
            return stored.access_token
        with FileLock(path):
            stored = load_credentials(path)         # the engine re-reads under its lock, and so do we
            self._check_linked(stored, state)
            assert stored is not None
            if refused is None and stored.seconds_left(self._clock()) > REFRESH_MARGIN_SECONDS:
                return stored.access_token
            if refused is not None and stored.access_token != refused:
                return stored.access_token
            renewed = self.auth.refresh(stored)
            save_credentials(renewed, path)         # the rotated pair goes back at once, in the engine's format
            return renewed.access_token

    def _check_linked(self, stored: Optional[StoredSession], state: Dict[str, Any]) -> None:
        if stored is None:
            raise SessionExpired("The Coppr CLI / Desktop sign-in is gone; sign in again in Settings.")
        if stored.supabase_url.rstrip("/") != self.auth.url:
            raise SessionExpired("The Coppr CLI / Desktop sign-in is for another Coppr Cloud; sign in again.")
        if stored.user_id != state.get("user_id"):
            raise SessionExpired("The Coppr CLI / Desktop sign-in changed to another account; link it again.")

    # -- signing in and out ---------------------------------------------------------------------------------
    def _organization(self, token: str) -> Tuple[Optional[Dict[str, str]], str]:
        try:
            org = billed_organization(self.auth.organizations(token))
        except SessionExpired:
            raise
        except AuthError as exc:
            return None, str(exc)
        return {"id": org.id, "name": org.name}, ""

    def complete_sign_in(self, stored: StoredSession) -> SessionStatus:
        """Keep a session the browser handed over (its organization looked up) as the plugin's own."""
        org, message = self._organization(stored.access_token)
        self._write({"source": SOURCE_PLUGIN, "session": stored.to_engine_dict(), "organization": org,
                     "organization_message": message})
        return self.status()

    def sign_in_with_browser(self, *, open_browser: Callable[[str], Any] = webbrowser.open,
                             timeout_s: float = LOGIN_TIMEOUT_S, cancel: Optional[threading.Event] = None,
                             on_url: Optional[Callable[[str], None]] = None) -> SessionStatus:
        """The browser loopback sign-in; blocks until it completes (run it off the UI thread)."""
        server = LoginServer(self.auth)
        try:
            if on_url is not None:
                on_url(server.url)
            try:
                open_browser(server.url)
            except Exception:  # noqa: BLE001 - the address is still shown for the person to open
                pass
            stored = server.wait(timeout_s, cancel)
        finally:
            server.close()
        previous = self._read()
        status = self.complete_sign_in(stored)
        if previous and previous.get("source") == SOURCE_PLUGIN:
            old = StoredSession.from_dict(previous.get("session"))
            if old is not None and old.refresh_token != stored.refresh_token:
                try:
                    self.auth.revoke(old)           # the replaced sign-in ends; best effort
                except AuthError:
                    pass
        return status

    def use_copper_login(self) -> SessionStatus:
        """Link the Coppr CLI / Desktop sign-in (``copper login``) instead of signing in again."""
        path = self.credentials_file()
        stored = load_credentials(path)
        if stored is None:
            raise AuthError("No Coppr CLI / Desktop sign-in was found on this computer (run copper login).")
        state = {"source": SOURCE_COPPER_LOGIN, "credentials_file": str(path), "user_id": stored.user_id}
        self._check_linked(stored, state)
        token = self._linked_token(state, refused=None)
        org, message = self._organization(token)
        self._write({**state, "organization": org, "organization_message": message})
        return self.status()

    def refresh_organization(self) -> SessionStatus:
        """Look the billed organization up again (after the person changed their default)."""
        state = self._read()
        if state is None:
            return SessionStatus(signed_in=False)
        org, message = self._organization(self.access_token())
        state = self._read() or state
        self._write({**{k: v for k, v in state.items() if k != "version"}, "organization": org,
                     "organization_message": message})
        return self.status()

    def sign_out(self) -> Optional[str]:
        """Sign the plugin out. Its own session ends on the server (best effort) and its file goes whatever the
        server says; a linked CLI / Desktop sign-in is only forgotten, never ended. Returns a warning, if any."""
        state = self._read()
        self._forget()
        if not state or state.get("source") != SOURCE_PLUGIN:
            return None
        stored = StoredSession.from_dict(state.get("session"))
        if stored is None:
            return None
        try:
            self.auth.revoke(stored)
        except AuthError as exc:
            return f"The server did not confirm the sign-out ({exc}); the stored session was removed anyway."
        return None


# -- what the UI shows (pure, testable without wx) ------------------------------------------------------------------
def connection_label(auth_mode: str, api_key: str, status: Optional[SessionStatus]) -> Tuple[str, bool]:
    """The header pill's text and whether a Cloud credential is in force, for either credential."""
    from .config import AUTH_MODE_SESSION, mask_api_key  # noqa: PLC0415

    if auth_mode == AUTH_MODE_SESSION:
        if status is not None and status.signed_in:
            return f"● Signed in · {status.badge}", True
        return "● Not signed in", False
    if api_key:
        return f"● Connected · {mask_api_key(api_key)}", True
    return "● Not configured", False


def has_cloud_credential(auth_mode: str, api_key: str, config_path: Optional[Path] = None) -> bool:
    """Whether Cloud calls can be made: an API key, or (session mode) a signed-in session."""
    from .config import AUTH_MODE_SESSION  # noqa: PLC0415

    if auth_mode == AUTH_MODE_SESSION:
        return CopprSession(config_path).status().signed_in
    return bool(api_key)
