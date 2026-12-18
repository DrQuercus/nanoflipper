"""Access control. nanoflipper keeps no password of its users: people are who CryoPlug says they are.

Three modes (``[auth] mode``):

* ``none`` — no login, on localhost only (development, a personal machine);
* ``cryoplug`` — the request carries CryoPlug's session cookie (browsers send it to every port of the same host
  name) or a CryoPlug API token in ``Authorization: Bearer`` (scripts, AI agents): nanoflipper forwards it to
  CryoPlug's "who am I" address (``GET /api/me``) and reads the account from the answer. One login and one token for
  both applications;
* ``local`` — only the rescue account below.

The **rescue account** (``[auth.rescue]``, a local administrator with a scrypt-hashed password) logs in on the
nanoflipper login page: the way in when CryoPlug is down.

What CryoPlug receives goes to its configured address only — directly, never through a proxy, never following a
redirection — and its answer is trusted for ``cache_seconds``. A token acts with fewer rights than a person at the
browser: it deletes nothing and does not touch the lanes. Requests that change something must come from the
nanoflipper page itself (Origin check), so that another web page open in the same browser cannot drive the API.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from string import Template
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from nanoflipper import __version__
from nanoflipper.config import AuthConfig, Config, ConfigError

log = logging.getLogger("nanoflipper.auth")

PUBLIC_PATHS = {"/login", "/logout", "/favicon.svg", "/css/app.css"}
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
TOKEN_REFUSED = ("/api/lanes",)  # with every DELETE: what an API token (script, AI agent) may not change
WILDCARD_HOSTS = {"", "0.0.0.0", "::"}
USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._@-]{0,63}")   # CryoPlug's user names
CREDENTIAL = re.compile(r"[!#-+\--:<-\[\]-~]{8,8192}")    # cookie-octets (RFC 6265): no space, quote, comma, ; or \
INVALID_SECONDS = 60       # a refused session or token is not asked about again before this
UNREACHABLE_SECONDS = 5    # nor when CryoPlug did not answer
FAILURES_PER_IP = 300      # refused credentials from one address within FAILURE_WINDOW, after which it is not asked
FAILURE_WINDOW = 600.0
MAX_ANSWER = 1_000_000
SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_MAXMEM = 2**14, 8, 1, 64 * 1024 * 1024

# Whoever opens nanoflipper in mode "none" (localhost, no login) owns the server.
OWNER: dict[str, Any] = {"username": "", "full_name": "", "email": "", "role": "admin", "via": "local", "builtin": True}


# ---------------------------------------------------------------- helpers
def is_loopback(host: str) -> bool:
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, maxmem=SCRYPT_MAXMEM, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = (stored or "").split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                                maxmem=SCRYPT_MAXMEM, dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def _secret_file(path: Path, nbytes: int = 32) -> str:
    """Read a random secret from ``path``, creating it (mode 600) on first use."""
    try:
        value = path.read_text().strip()
        if value:
            return value
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(nbytes)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(value + "\n")
    return value


def _request_host(request: Request) -> str:
    return urlsplit("//" + request.headers.get("host", "")).hostname or ""


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:  # not sent by scripts (curl); browsers send it on every POST
        return True
    netloc = urlsplit(origin).netloc.lower()
    allowed = {request.headers.get("host", "").lower(), request.headers.get("x-forwarded-host", "").lower()}
    return bool(netloc) and netloc in allowed


def _safe_next(target: str) -> str:
    if not target.startswith("/") or target.startswith("//") or "\\" in target or any(c in target for c in "\r\n"):
        return "/"
    return target


def current_user(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if user is None:  # pragma: no cover - the middleware answers 401 first
        raise HTTPException(401, "Authentication required")
    return user


def is_admin(user: dict[str, Any]) -> bool:
    return user.get("role") == "admin"


def require_admin(request: Request) -> dict[str, Any]:
    user = current_user(request)
    if not is_admin(user):
        raise HTTPException(403, "Only administrators can do this")
    return user


def public(user: dict[str, Any]) -> dict[str, Any]:
    """What the interface may know about who is logged in."""
    return {k: user.get(k) for k in ("username", "full_name", "email", "role", "via", "builtin")}


# ------------------------------------------------- asking CryoPlug who it is
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirection would carry the session elsewhere (urllib keeps Cookie and Authorization): refused."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class CryoPlugIdentity:
    """Whose CryoPlug session cookie or API token a request presents, asked to CryoPlug's ``GET /api/me``."""

    def __init__(self, settings: AuthConfig):
        self.settings = settings
        self._cache: dict[str, tuple[float, dict[str, Any] | None]] = {}
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
        self.last_error = ""

    def check(self, kind: str, value: str, ip: str = "") -> dict[str, Any] | None:
        """The account ({"username", "full_name", "email", "role"}) of a valid cookie or token, else None."""
        if not CREDENTIAL.fullmatch(value or ""):
            return None
        key = hashlib.sha256(f"{kind}\0{value}".encode()).hexdigest()
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] > now:
                return hit[1]
            if len([t for t in self._failures.get(ip, []) if now - t < FAILURE_WINDOW]) >= FAILURES_PER_IP:
                return None
        status, info = self._ask(kind, value)
        account = self.account(info) if info is not None else None
        with self._lock:
            if account is not None:
                self._remember(key, account, self.settings.cache_seconds)
            else:
                self._remember(key, None, UNREACHABLE_SECONDS if status == 0 else INVALID_SECONDS)
                if status != 0:
                    if len(self._failures) > 10_000:
                        self._failures = {k: v for k, v in self._failures.items() if v and now - v[-1] < FAILURE_WINDOW}
                    self._failures[ip] = [t for t in self._failures.get(ip, []) if now - t < FAILURE_WINDOW] + [now]
        return account

    def _remember(self, key: str, value: dict[str, Any] | None, seconds: float) -> None:
        now = time.monotonic()
        if len(self._cache) > 5000:
            self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
        if seconds > 0:
            self._cache[key] = (now + seconds, value)

    def _ask(self, kind: str, value: str) -> tuple[int, dict[str, Any] | None]:
        """(HTTP status, 0 when CryoPlug is unreachable; its answer when 200)."""
        headers = {"Accept": "application/json", "User-Agent": f"nanoflipper/{__version__}"}
        if kind == "cookie":
            headers["Cookie"] = f"{self.settings.cookie_name}={value}"
        else:
            headers["Authorization"] = f"Bearer {value}"
        try:
            with self._opener.open(urllib.request.Request(self.settings.me_url, headers=headers),
                                   timeout=self.settings.timeout) as resp:
                status, data = resp.status, resp.read(MAX_ANSWER + 1)
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code, None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            self.last_error = f"CryoPlug does not answer at {self.settings.me_url}: {exc}"
            log.warning(self.last_error)
            return 0, None
        if status != 200 or len(data) > MAX_ANSWER:
            return status, None
        try:
            info = json.loads(data)
        except ValueError:
            return status, None
        return (status, info) if isinstance(info, dict) else (status, None)

    def account(self, info: dict[str, Any]) -> dict[str, Any] | None:
        """The nanoflipper identity of CryoPlug's answer; None when it names nobody we may let in."""
        if info.get("builtin"):
            # CryoPlug without user accounts answers "the owner" to anybody who reaches it: that identifies nobody.
            self.last_error = "CryoPlug has no user accounts yet (create them in CryoPlug: Settings › Users)"
            log.error(self.last_error)
            return None
        username = info.get("username")
        username = username.strip().lower() if isinstance(username, str) else ""
        if not USERNAME_RE.fullmatch(username):
            return None
        if info.get("disabled") or info.get("must_change_password"):
            log.info("CryoPlug account %s not accepted: disabled, or its password must be changed first", username)
            return None
        admin = info.get("role") == "admin" or username in self.settings.admins
        return {"username": username, "full_name": str(info.get("full_name") or "")[:200],
                "email": str(info.get("email") or "")[:200], "role": "admin" if admin else "user"}


# ------------------------------------------------------------ the login page
LOGIN_PAGE = Template("""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>nanoflipper · Log in</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/css/app.css">
<script>try { const t = localStorage.getItem('nanoflipper.theme'); if (t) document.documentElement.setAttribute('data-theme', t); } catch (e) {}</script>
</head>
<body>
<main class="login-page">
  <div class="login-card">
    <div class="login-brand">
      <img src="/favicon.svg" alt="" width="34" height="34">
      <div><h1>nanoflipper</h1><div class="muted small">$host</div></div>
    </div>
    $error
    $cryoplug
    $rescue
  </div>
</main>
</body>
</html>
""")

CRYOPLUG_BLOCK = Template("""<p class="login-hint">nanoflipper uses your CryoPlug account: log in to CryoPlug, then come back to this page.</p>
    <a class="btn primary login-external" href="$url" target="_blank" rel="noopener">Log in with CryoPlug</a>
    <a class="btn" href="$next">I am logged in: continue</a>""")

RESCUE_FORM = Template("""<details class="login-rescue"$open>
      <summary>Rescue administrator</summary>
      <form method="post" action="/login">
        <div class="field"><label for="username">User name</label>
          <input id="username" name="username" type="text" autocomplete="username" autocapitalize="none" spellcheck="false" required></div>
        <div class="field"><label for="password">Password</label>
          <input id="password" name="password" type="password" autocomplete="current-password" required></div>
        <input type="hidden" name="next" value="$next">
        <button class="btn" type="submit">Log in</button>
      </form>
    </details>""")


class Auth:
    def __init__(self, config: Config):
        self.config = config
        self.settings = config.auth
        self.mode = self.settings.mode
        if self.mode == "none" and not is_loopback(config.host):
            raise ConfigError(f"[server] host = \"{config.host}\" opens nanoflipper to other computers: set [auth] mode "
                              "to \"cryoplug\" (or \"local\"); mode \"none\" is for localhost")
        self.cookie_name = f"nanoflipper_session_{config.port}"
        self.cryoplug = CryoPlugIdentity(self.settings) if self.mode == "cryoplug" else None
        self._key: bytes | None = None
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------- the rescue account
    def _sign(self, message: str) -> str:
        if self._key is None:
            secret = _secret_file(self.config.data_dir / "session_secret")
            # A new rescue password ends the sessions opened with the old one.
            self._key = hashlib.sha256(f"{secret}:{self.settings.rescue_password_hash}".encode()).digest()
        return hmac.new(self._key, message.encode(), hashlib.sha256).hexdigest()

    def new_session(self) -> str:
        expires = str(int(time.time() + self.settings.session_days * 86400))
        return f"{expires}.{self._sign(expires)}"

    def valid_session(self, value: str | None) -> bool:
        if not self.settings.rescue_username:
            return False
        expires, _, signature = (value or "").partition(".")
        if not expires.isdigit() or not hmac.compare_digest(signature.encode(), self._sign(expires).encode()):
            return False
        return int(expires) > time.time()

    def rescue_user(self) -> dict[str, Any]:
        return {"username": self.settings.rescue_username, "full_name": "Rescue administrator", "email": "",
                "role": "admin", "via": "rescue"}

    def locked_out(self, ip: str) -> float:
        """Seconds this address still waits after 5 wrong rescue passwords within 10 minutes."""
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._attempts.get(ip, []) if now - t < 600]
            self._attempts[ip] = recent
            return max(0.0, recent[-1] + 300 - now) if len(recent) >= 5 else 0.0

    def check_rescue(self, username: str, password: str, ip: str) -> bool:
        s = self.settings
        ok = bool(s.rescue_username) and verify_password(password, s.rescue_password_hash) \
            and hmac.compare_digest(username.strip().lower().encode(), s.rescue_username.encode())
        if not ok:
            with self._lock:
                self._attempts.setdefault(ip, []).append(time.monotonic())
        return ok

    # ------------------------------------------------------------ requests
    def identify(self, request: Request) -> dict[str, Any] | None:
        """Who sends the request (None: nobody we know). May wait for CryoPlug: not on the event loop."""
        if self.valid_session(request.cookies.get(self.cookie_name)):
            return self.rescue_user()
        if self.cryoplug is None:
            return None
        ip = client_ip(request)
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            account = self.cryoplug.check("bearer", value.strip(), ip)
            return {**account, "via": "token"} if account else None
        cookie = request.cookies.get(self.settings.cookie_name, "")
        if cookie:
            account = self.cryoplug.check("cookie", cookie, ip)
            return {**account, "via": "session"} if account else None
        return None

    def login_page(self, target: str, error: str = "", status: int = 200) -> HTMLResponse:
        target = _safe_next(target)
        s = self.settings
        cryoplug = ""
        if self.mode == "cryoplug":
            url = s.cryoplug_login_url or s.cryoplug_url
            cryoplug = CRYOPLUG_BLOCK.substitute(url=html.escape(url, quote=True), next=html.escape(target, quote=True))
        rescue = RESCUE_FORM.substitute(next=html.escape(target, quote=True), open="" if cryoplug and not error else " open") \
            if s.rescue_username else ""
        page = LOGIN_PAGE.substitute(
            host=html.escape(socket.gethostname()), cryoplug=cryoplug, rescue=rescue,
            error=f'<div class="alert error" role="alert">{html.escape(error)}</div>' if error else "")
        return HTMLResponse(page, status_code=status, headers={"Cache-Control": "no-store"})


def install(app: FastAPI, config: Config) -> Auth:
    """Add the access-control middleware and the /login and /logout routes."""
    auth = Auth(config)

    @app.middleware("http")
    async def access_control(request: Request, call_next):
        if request.method in UNSAFE_METHODS and not _same_origin(request):
            return JSONResponse({"detail": "Cross-origin request refused"}, status_code=403)
        if auth.mode == "none":
            if not is_loopback(_request_host(request)):
                return JSONResponse({"detail": "nanoflipper answers on localhost only without a login: open it at "
                                               "http://localhost, or set [auth] mode"}, status_code=403)
            request.state.user = OWNER
            return await call_next(request)
        path = request.url.path
        if path in PUBLIC_PATHS:
            return await call_next(request)
        user = await run_in_threadpool(auth.identify, request)
        if user is not None:
            if user["via"] == "token" and (request.method == "DELETE" or (request.method in UNSAFE_METHODS and any(
                    path == p or path.startswith(p + "/") for p in TOKEN_REFUSED))):
                return JSONResponse({"detail": "Not allowed with an API token: deleting and the settings of the lanes "
                                               "are done by a person, in the web interface"}, status_code=403)
            request.state.user = user
            return await call_next(request)
        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            here = path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/login?{urlencode({'next': here})}", status_code=303)
        # The mode tells scripts and AI agents which credential to send.
        return JSONResponse({"detail": "Authentication required: a CryoPlug session, or a CryoPlug API token in "
                                       "Authorization: Bearer" if auth.mode == "cryoplug" else "Authentication required",
                             "auth": auth.mode}, status_code=401)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    @app.get("/login", include_in_schema=False)
    async def login_form(request: Request, next: str = "/") -> Response:
        if auth.mode == "none" or await run_in_threadpool(auth.identify, request) is not None:
            return RedirectResponse(_safe_next(next), status_code=303)
        return auth.login_page(next)

    @app.post("/login", include_in_schema=False)
    async def login(request: Request) -> Response:
        form = parse_qs((await request.body())[:10_000].decode(errors="replace"), keep_blank_values=True)
        target = _safe_next((form.get("next") or ["/"])[0])
        ip = client_ip(request)
        wait = auth.locked_out(ip)
        if wait > 0:
            return auth.login_page(target, f"Too many wrong passwords: try again in {int(wait // 60) + 1} min.", 429)
        username, password = (form.get("username") or [""])[0], (form.get("password") or [""])[0]
        if not await run_in_threadpool(auth.check_rescue, username, password, ip):
            return auth.login_page(target, "Wrong user name or password.", 401)
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(auth.cookie_name, auth.new_session(), max_age=auth.settings.session_days * 86400, path="/",
                            httponly=True, samesite="lax", secure=request.url.scheme == "https")
        return response

    @app.get("/logout", include_in_schema=False)
    async def logout() -> Response:
        """Ends a rescue session. A CryoPlug session is ended in CryoPlug."""
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(auth.cookie_name, path="/")
        return response

    return auth
