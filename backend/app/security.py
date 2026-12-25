"""Who may talk to the server.

Login is optional: with ADMIN_PASSWORD unset the tool is open to this computer; with it set, every API call needs the
signed, expiring session cookie. Being on localhost is not protection by itself: any web page the user visits can send
requests to localhost. So, with or without a login, requests are only accepted for known host names (DNS rebinding) and
state-changing requests and WebSockets only from this application's own pages (cross-site requests)."""

import hmac
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

from app.config import settings

COOKIE = "session"
_signer = URLSafeTimedSerializer(settings.session_secret, salt="session")


def issue_token(username: str) -> str:
    return _signer.dumps(username)


def token_user(token: str | None, max_age: int | None = None) -> str | None:
    if not settings.login_required:
        return settings.admin_username
    if not token:
        return None
    try:
        user = _signer.loads(token, max_age=max_age or settings.session_max_age_s)
    except (BadSignature, SignatureExpired):
        return None
    return user if user == settings.admin_username else None


def check_password(username: str, password: str) -> bool:
    if not settings.admin_password:
        return False
    u = hmac.compare_digest(username.encode(), settings.admin_username.encode())
    p = hmac.compare_digest(password.encode(), settings.admin_password.encode())
    return u and p


class RateLimiter:
    """Sliding one-minute window per key."""

    def __init__(self, per_minute: int, clock=time.monotonic):
        self.per_minute, self.clock = per_minute, clock
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = self.clock()
        if len(self.hits) > 10_000:  # do not grow without bound when many addresses knock
            self.hits.clear()
        q = self.hits[key]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.per_minute:
            return False
        q.append(now)
        return True


login_limiter = RateLimiter(settings.login_attempts_per_minute)


def require_user(request: Request) -> str:
    user = token_user(request.cookies.get(COOKIE))
    if not user:
        raise HTTPException(401, "not logged in")
    return user


def allowed_hosts() -> set[str]:
    return {h.strip().lower() for h in settings.allowed_hosts.split(",") if h.strip()}


def host_name(value: str) -> str:
    """`localhost:8000` -> `localhost`, `[::1]:8000` -> `[::1]`."""
    value = value.strip().lower()
    return value[: value.index("]") + 1] if value.startswith("[") and "]" in value else value.split(":")[0]


def origin_ok(origin: str | None) -> bool:
    """Browsers send Origin with every cross-site POST/PUT/DELETE and WebSocket. Tools like curl send none."""
    if origin is None:
        return True
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and host_name(parts.netloc) in allowed_hosts()


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; "
    "connect-src 'self' ws: wss:; worker-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}


class Guard:
    """ASGI middleware: host and origin checks, a request size limit, and security headers."""

    def __init__(self, app, max_body: int):
        self.app, self.max_body = app, max_body

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        problem = None
        if host_name(headers.get("host", "")) not in allowed_hosts():
            problem = (400, "unknown host name; add it to ALLOWED_HOSTS in .env to serve the tool under it")
        elif (scope["type"] == "websocket" or scope["method"] not in ("GET", "HEAD", "OPTIONS")) and not origin_ok(headers.get("origin")):
            problem = (403, "cross-site request refused")
        elif scope["type"] == "http" and headers.get("content-length", "0").isdigit() and int(headers.get("content-length", "0")) > self.max_body:
            problem = (413, "request is too large")
        if problem:
            if scope["type"] == "websocket":
                await receive()  # the connect event
                return await send({"type": "websocket.close", "code": 4403})
            return await JSONResponse({"detail": problem[1]}, problem[0])(scope, receive, send)

        received = 0

        async def limited():  # chunked uploads carry no length
            nonlocal received
            msg = await receive()
            if msg["type"] == "http.request":
                received += len(msg.get("body", b""))
                if received > self.max_body:
                    raise HTTPException(413, "request is too large")
            return msg

        async def with_headers(msg):
            if msg["type"] == "http.response.start":
                h = MutableHeaders(scope=msg)
                for k, v in SECURITY_HEADERS.items():
                    h.setdefault(k, v)
            await send(msg)

        if scope["type"] == "websocket":
            return await self.app(scope, receive, send)
        await self.app(scope, limited, with_headers)
