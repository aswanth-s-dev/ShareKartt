from fastapi import FastAPI, Depends, HTTPException, Path, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import text, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, defer
from starlette.middleware.base import BaseHTTPMiddleware
import brotli
import gzip
import jwt
import base64
import binascii
import copy
import json
import logging
import math
import os
import re
import secrets
import threading
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from typing import Annotated
from datetime import datetime, timedelta, timezone

import models
import schemas
import security
from database import engine, Base, get_db

# Columns added after the live database was first created, with the
# SQL type to add them as. create_all() creates missing tables but
# never alters existing ones, so these are added in place at startup
# when missing (existing rows keep their data; new columns start
# NULL). A bigger project would use Alembic for versioned
# migrations; this is the smallest honest version of the same idea.
# Table/column names here are fixed strings from this file, never
# user input.
_ADDED_COLUMNS = {
    "borrow_requests": {
        "approved_at": "TIMESTAMPTZ",
        "handed_over_at": "TIMESTAMPTZ",
        "due_at": "TIMESTAMPTZ",
        "returned_at": "TIMESTAMPTZ",
        "completed_at": "TIMESTAMPTZ",
        "duration_days": "INTEGER",
        "requested_duration_days": "INTEGER",
        "pending_extension_days": "INTEGER",
        "extension_requested_at": "TIMESTAMPTZ",
        "approved_extension_days": "INTEGER",
        "total_price": "NUMERIC(12, 2)",
    },
    "posts": {
        "image": "TEXT",
        "image_thumb": "TEXT",
    },
    "users": {
        "google_sub": "VARCHAR(255)",
        "has_password": "BOOLEAN",
    },
    "user_profiles": {
        "share_location": "BOOLEAN DEFAULT FALSE",
        "approx_lat": "DOUBLE PRECISION",
        "approx_lng": "DOUBLE PRECISION",
        "location_updated_at": "TIMESTAMPTZ",
    },
}


def ensure_schema():
    """Create missing tables/columns, in as few round-trips as possible.

    This runs on every boot, and boot time is user-visible: the free
    Render service sleeps when idle, so the first visitor waits for
    startup before their request is even looked at. The database is
    in a different region from the API, so each statement here costs
    a cross-region round-trip. The old version ran create_all()
    (an existence check per table) plus four separate migration
    transactions issuing ~10 ALTER TABLE ... IF NOT EXISTS -- all to
    discover, on every single boot, that nothing needed changing.

    Now: one information_schema query lists every existing column.
    Only if a whole table is missing (fresh database) do we fall
    back to create_all(); only columns actually absent get an
    ALTER; and total_price is widened only if it is still narrow
    (it started as NUMERIC(10, 2), but a rental total is price x
    days and overflows 10 digits -- NUMERIC(12, 2) is the fix).
    On SQLite (local dev and tests) create_all already makes the
    full current schema, so there is nothing to migrate.
    """
    if engine.dialect.name != "postgresql":
        Base.metadata.create_all(bind=engine)
        return
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT table_name, column_name, numeric_precision "
            "FROM information_schema.columns "
            "WHERE table_schema = current_schema()"
        )).all()
        existing = {(table, column) for table, column, _ in rows}
        existing_tables = {table for table, _, _ in rows}
        if not set(Base.metadata.tables) <= existing_tables:
            # Fresh/partial database: let SQLAlchemy build what is
            # missing (it skips tables that already exist).
            Base.metadata.create_all(bind=conn)
            return
        for table, columns in _ADDED_COLUMNS.items():
            for name, sql_type in columns.items():
                if (table, name) not in existing:
                    conn.execute(text(
                        f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"
                    ))
        if ("users", "has_password") not in existing:
            # Backfill the new flag from the only signal available:
            # accounts never linked to Google registered with a real
            # password; Google-linked ones may be Google-created or
            # have had their password invalidated by the old linking
            # policy, so conservatively mark them as having none.
            # Limitation: someone who set a password via the profile
            # after linking (before this column existed) is marked
            # False -- their password still works, only the login
            # hint/profile wording is off until they set it again
            # (POST /me/password flips the flag to True).
            conn.execute(text(
                "UPDATE users SET has_password = (google_sub IS NULL) "
                "WHERE has_password IS NULL"
            ))
        for table, column, precision in rows:
            if (table, column) == ("borrow_requests", "total_price") \
                    and precision is not None and precision < 12:
                conn.execute(text(
                    "ALTER TABLE borrow_requests "
                    "ALTER COLUMN total_price TYPE NUMERIC(12, 2)"
                ))


ensure_schema()

# Google sign-in is optional: it stays dormant (button hidden, endpoint
# returns 503) until GOOGLE_CLIENT_ID is set in the environment. The
# client ID is public by design -- it identifies this app to Google and
# is sent to every browser; it is not a secret. There is no client
# secret in this flow: the browser gets an ID token from Google and the
# server verifies its signature (see /auth/google below).
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID") or None

app = FastAPI(swagger_ui_parameters={"persistAuthorization": True})

# Database ids are 32-bit integers. Without an upper bound, a path
# like /posts/99999999999999999999/image reaches the database driver,
# which overflows and turns a simple "not found" into a 500.
IdParam = Annotated[int, Path(ge=1, le=2147483647)]


# ---------------------------------------------------------
# Middleware: compression, security headers, auth rate
# limiting, and structured request logging.
#
# Middleware wraps every request/response. FastAPI runs the
# LAST middleware added first (outermost), so the order below
# means: logging sees everything (including 429s), then the
# rate limiter, then security headers, then compression,
# then CORS.
# ---------------------------------------------------------

# Reject oversized request bodies before parsing them. The largest
# legitimate body is a post with an item photo (~750 KB of base64);
# 1 MB leaves headroom and stops multi-MB JSON being parsed/hashed.
MAX_BODY_BYTES = 1024 * 1024


class BodySizeLimitMiddleware:
    """Reject request bodies over MAX_BODY_BYTES, counted for real.

    Checking only the Content-Length header (the first version) was
    bypassable: a chunked body carries no length header, so a
    multi-megabyte JSON body was parsed in full. This pure-ASGI
    middleware buffers the body up to the cap, rejects past it, and
    replays the buffered bytes to the app. Buffering is bounded by
    the cap itself, so memory stays flat however much is sent.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") not in (
                "POST", "PATCH", "PUT", "DELETE"):
            await self.app(scope, receive, send)
            return
        body = b""
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            body += message.get("body", b"")
            if len(body) > MAX_BODY_BYTES:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "Request body too large"})
                await response(scope, receive, send)
                return
            if not message.get("more_body"):
                break

        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body,
                        "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


# Validation errors must not echo the submitted input back: FastAPI's
# default 422 body includes it, which reflected passwords and whole
# image payloads into responses (and any log that captured them).
@app.exception_handler(RequestValidationError)
async def validation_error_handler(request, exc):
    errors = [
        {"type": error.get("type"), "loc": error.get("loc"),
         "msg": error.get("msg")}
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})


@app.exception_handler(Exception)
async def unhandled_error_handler(request, exc):
    # Generic body (no internals), but still logged with the request
    # id by the logging middleware, which now wraps this handler.
    logger.exception("unhandled error")
    return JSONResponse(status_code=500,
                        content={"detail": "Internal server error"})


# Compress larger responses: Brotli when the browser offers it
# (Accept-Encoding: br -- every modern browser does, and it beats
# gzip by ~15-25% on JSON), gzip otherwise. Responses under 500
# bytes are sent as-is (compressing them saves nothing), and so
# are already-encoded or non-text bodies. This is a tiny pure-ASGI
# middleware: buffer the body, compress once, fix the headers.
# (Starlette's GZipMiddleware does the gzip half; it has no Brotli
# option, hence this.)
class CompressionMiddleware:
    def __init__(self, app, minimum_size=500):
        self.app = app
        self.minimum_size = minimum_size

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        accept = ""
        for name, value in scope.get("headers", []):
            if name == b"accept-encoding":
                accept = value.decode("latin-1").lower()
                break
        # Parse Accept-Encoding properly: "br;q=0" means the client
        # REFUSES Brotli, and a substring match would send it anyway.
        offered = {}
        for part in accept.split(","):
            name, _, params = part.strip().partition(";")
            quality = 1.0
            for param in params.split(";"):
                param = param.strip()
                if param.startswith("q="):
                    try:
                        quality = float(param[2:])
                    except ValueError:
                        quality = 0.0
            if name:
                offered[name] = quality
        if offered.get("br", 0) > 0:
            encoding = "br"
        elif offered.get("gzip", 0) > 0:
            encoding = "gzip"
        else:
            await self.app(scope, receive, send)
            return

        start = None
        chunks = []

        async def capture(message):
            nonlocal start
            if message["type"] == "http.response.start":
                start = message
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if message.get("more_body"):
                    return
                body = b"".join(chunks)
                headers = [(k, v) for k, v in start.get("headers", [])]
                header_map = {k.lower(): v for k, v in headers}
                compressible = (
                    len(body) >= self.minimum_size
                    and b"content-encoding" not in header_map
                    and header_map.get(b"content-type", b"").startswith(
                        (b"application/json", b"text/"))
                )
                if compressible:
                    body = (brotli.compress(body, quality=4)
                            if encoding == "br"
                            else gzip.compress(body))
                    headers = [(k, v) for k, v in headers
                               if k.lower() != b"content-length"]
                    headers.append((b"content-encoding",
                                    encoding.encode("latin-1")))
                    headers.append((b"content-length",
                                    str(len(body)).encode("latin-1")))
                    headers.append((b"vary", b"Accept-Encoding"))
                    start = {**start, "headers": headers}
                await send(start)
                await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, capture)


app.add_middleware(CompressionMiddleware, minimum_size=500)
app.add_middleware(BodySizeLimitMiddleware)


async def security_headers(request, call_next):
    """Add the standard protective headers to every response."""
    response = await call_next(request)
    # Browsers must not guess a different content type than declared
    response.headers["X-Content-Type-Options"] = "nosniff"
    # This API should never be framed inside another site (clickjacking)
    response.headers["X-Frame-Options"] = "DENY"
    # Do not leak API URLs to other sites via the Referer header
    response.headers["Referrer-Policy"] = "no-referrer"
    # The API needs no camera/microphone/location access
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    # HSTS: "only ever talk to me over HTTPS". Only send it when the
    # request actually arrived over HTTPS (Render terminates TLS and
    # sets X-Forwarded-Proto); sending it over plain HTTP in local
    # dev would make browsers refuse http://localhost later.
    # No Content-Security-Policy here: this service returns JSON, and
    # a strict CSP would break the Swagger UI at /docs (inline scripts
    # + CDN assets). Framing is already covered by X-Frame-Options.
    if (request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto") == "https"):
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response



# Rate limiting for the auth endpoints only. Login and register are
# the endpoints an attacker would hammer (password guessing, fake
# accounts), so each IP address gets a budget of attempts per minute.
#
# Honest limitation: the counters live in this process's memory.
# That is correct for ONE instance (our free Render service) but
# would not be shared if the API ever ran on several instances, and
# they reset on restart. The multi-instance answer is a shared
# store such as Redis; that is future work, not needed yet.
AUTH_RATE_LIMIT_MAX = 30        # attempts per window, per IP
AUTH_RATE_LIMIT_WINDOW = 60     # window length in seconds
_auth_attempts = defaultdict(deque)   # ip -> deque of attempt times


def reset_auth_rate_limits():
    """Forget all recorded auth attempts (used by the tests)."""
    _auth_attempts.clear()


def _client_ip(request):
    # Behind Render's proxy, X-Forwarded-For is "client-supplied
    # entries..., real client IP": the proxy APPENDS the address it
    # saw, so the LAST entry is the trustworthy one. Taking the first
    # entry (the old code) let anyone rotate a fake header to bypass
    # the rate limit, or spoof a victim's IP to lock them out.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


async def auth_rate_limit(request, call_next):
    if request.method == "POST" and request.url.path in ("/auth/login", "/auth/register", "/auth/google"):
        now = time.monotonic()
        attempts = _auth_attempts[_client_ip(request)]
        # Drop attempts that have aged out of the window
        while attempts and attempts[0] <= now - AUTH_RATE_LIMIT_WINDOW:
            attempts.popleft()
        if len(attempts) >= AUTH_RATE_LIMIT_MAX:
            retry_after = max(1, int(AUTH_RATE_LIMIT_WINDOW - (now - attempts[0])) + 1)
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many attempts. Please wait a minute and try again."},
                headers={"Retry-After": str(retry_after)},
            )
        attempts.append(now)
        # Bound memory: spoofed/rotating IPs must not grow this dict
        # forever. Past the cap, drop entries whose window expired.
        if len(_auth_attempts) > 10000:
            for ip in [ip for ip, dq in _auth_attempts.items()
                       if not dq or dq[-1] <= now - AUTH_RATE_LIMIT_WINDOW]:
                del _auth_attempts[ip]
    return await call_next(request)


app.add_middleware(BaseHTTPMiddleware, dispatch=auth_rate_limit)
app.add_middleware(BaseHTTPMiddleware, dispatch=security_headers)

# Structured request logging: one JSON line per request with the
# method, path, status, how long it took, and a request ID. Reading
# these lines in the Render logs is the free-tier version of latency
# monitoring: sort by duration_ms and the slow endpoints (and the
# p95) show up.
#
# The request ID is correlation, not full tracing: an incoming
# X-Request-ID is honoured (so a caller can follow one request end
# to end), otherwise we generate one; it is echoed in the response
# header and the log line, so "this request failed" can be matched
# to exactly one log entry. OpenTelemetry would add spans, a
# collector and dashboards -- infrastructure this free tier cannot
# host and this traffic does not justify yet.
# Never log headers, tokens, passwords or request bodies.
logger = logging.getLogger("sharekart.requests")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


async def log_requests(request, call_next):
    incoming = request.headers.get("x-request-id", "")
    request_id = (incoming if _REQUEST_ID_RE.match(incoming)
                  else uuid.uuid4().hex)
    request.state.request_id = request_id
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    logger.info(json.dumps({
        "request_id": request_id,
        "method": request.method,
        "path": request.url.path,
        "status": response.status_code,
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
    }))
    return response


app.add_middleware(BaseHTTPMiddleware, dispatch=log_requests)

# CORS outermost so even 429/500 responses carry CORS headers the
# browser will let the frontend read. Dev origins are opt-in via
# ALLOW_LOCALHOST_CORS=1 (local .env only): in production, allowing
# localhost would let any process on a visitor's machine call this
# API with their cookie and read the responses.
_cors_origins = ["https://sharekart.onrender.com"]
if os.getenv("ALLOW_LOCALHOST_CORS") == "1":
    _cors_origins += ["http://127.0.0.1:5500", "http://localhost:5500"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    # The session cookie is cross-site (frontend and API are different
    # origins), so credentialed CORS is required -- and only safe
    # because the origin list above is explicit, never "*".
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------
# In-process TTL cache (the honest free-tier "Redis")
#
# The checklist says "add Redis caching". There is no Redis
# service on this free setup, and one instance does not need a
# shared cache -- it needs the repeated-read cost taken off
# Neon. So: a small thread-safe TTL cache in this process,
# behind a get/set/invalidate interface. That interface is the
# seam: if the API ever runs on several instances, a Redis (or
# Upstash) client drops in behind the same three methods and
# the call sites do not change. Until then this is honestly an
# in-memory cache, not Redis -- it resets on restart and is
# per-instance, exactly like the rate limiter above.
#
# Correctness rules, because a stale feed is worse than a slow
# one:
#  * Short TTL (45s): even a missed invalidation self-heals.
#  * Keys include the viewer where the payload contains
#    viewer-specific fields (is_mine, i_requested, my_status),
#    so one user can never be served another's view.
#  * Every write that can change a cached list invalidates it
#    immediately (post create/delete, request actions, avatar
#    or name change, community create/join/decide), so a new
#    post appears in the feed at once, not 45s later.
# ---------------------------------------------------------

class TTLCache:
    """Thread-safe in-memory cache with per-entry expiry.

    get(key) -> value or None; set(key, value, ttl); invalidate
    drops every key starting with a prefix ("posts:", ...).
    Values are deep-copied in and out so callers can never mutate
    a cached payload that another request will be served.
    """

    def __init__(self):
        self._store = OrderedDict()  # key -> (expires_at, value), LRU order
        self.max_entries = 500
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key):
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None or entry[0] <= now:
                self._store.pop(key, None)
                self.misses += 1
                return None
            self.hits += 1
            self._store.move_to_end(key)
            return copy.deepcopy(entry[1])

    def set(self, key, value, ttl=45):
        with self._lock:
            self._store[key] = (time.monotonic() + ttl,
                                copy.deepcopy(value))
            self._store.move_to_end(key)
            # Cap memory: keys embed viewer + search text, so an
            # authenticated user could otherwise fill RAM with
            # unique searches. Evict least-recently-used entries.
            while len(self._store) > self.max_entries:
                self._store.popitem(last=False)

    def invalidate(self, prefix):
        with self._lock:
            for key in [k for k in self._store if k.startswith(prefix)]:
                del self._store[key]

    def clear(self):
        with self._lock:
            self._store.clear()
            self.hits = 0
            self.misses = 0


cache = TTLCache()
CACHE_TTL_SECONDS = 45


def like_pattern(text_value):
    """Substring pattern for ILIKE with wildcards escaped, so a
    search for "%" finds a literal percent, not everything."""
    escaped = (text_value.replace("\\", "\\\\")
                         .replace("%", "\\%").replace("_", "\\_"))
    return f"%{escaped}%"


def invalidate_feed_cache():
    cache.invalidate("posts:")


def invalidate_community_cache():
    cache.invalidate("communities:")


@app.get("/")
def home():
    return {"message": "ShareKart is running"}

@app.get("/healthz")
def healthz():
    # Liveness check for Render/monitoring: is the process up?
    # (Use /db-check to verify the database connection separately.)
    return {"status": "ok"}

@app.get("/about")
def about():
    return {"name": "Sharekart", "description": "Community item sharing"}
@app.get("/db-check")
def db_check():
    with engine.connect() as conn:
        result = conn.execute(text("SELECT 1"))
        return {"database": "connected", "result": result.scalar()}

# ---------------------------------------------------------
# Session cookie (checklist: secure cookies)
#
# The JWT used to live in localStorage, where any XSS bug could
# read it. Now the same signed JWT is delivered as an httpOnly
# cookie the page's JavaScript cannot read at all. Bearer tokens
# still work for API clients and tests; the browser never stores
# the token.
#
# Frontend (sharekart.onrender.com) and API
# (sharekart-api.onrender.com) are different origins, so the
# cookie must be SameSite=None; Secure to be sent cross-site --
# which is exactly why CORS above lists explicit origins with
# allow_credentials, never "*".
#
# CSRF: a cross-site form can make the browser SEND the cookie,
# but it cannot set custom headers. So cookie-authenticated
# mutating requests must carry "X-ShareKart-Client: web" (the
# frontend's api() helper always sends it); without it they are
# rejected in get_current_user. Bearer requests are exempt --
# an attacker site cannot attach an Authorization header either.
#
# Local dev over plain http: Secure cookies are refused by the
# browser, and SameSite=None requires Secure, so on http we fall
# back to SameSite=Lax without Secure. Serve the frontend from
# http://127.0.0.1:5500 (same site as the API on 127.0.0.1:8000)
# and login works locally exactly as in production.
# ---------------------------------------------------------

SESSION_COOKIE = "sharekart_session"
CSRF_HEADER = "x-sharekart-client"
CSRF_HEADER_VALUE = "web"


def _cookie_flags(request):
    """(secure, samesite) for this request's scheme."""
    https = (request.url.scheme == "https"
             or request.headers.get("x-forwarded-proto") == "https")
    return (True, "none") if https else (False, "lax")


def set_session_cookie(response, request, user_id):
    """Attach the session cookie; return the token for Bearer clients."""
    token = security.create_access_token(user_id)
    secure, samesite = _cookie_flags(request)
    response.set_cookie(
        SESSION_COOKIE, token,
        max_age=security.ACCESS_TOKEN_MINUTES * 60,
        path="/", httponly=True, secure=secure, samesite=samesite,
    )
    return token


@app.post("/auth/register", response_model=schemas.RegisteredUserOut, status_code=201)
def register(user: schemas.UserCreate, request: Request,
             response: Response, db: Session = Depends(get_db)):
    email = user.email.lower()

    existing = db.query(models.User).filter(models.User.email == email).first()
    if existing:
        raise HTTPException(status_code=409, detail="Email already registered")

    new_user = models.User(
        name=user.name.strip(),
        email=email,
        password_hash=security.hash_password(user.password),
        has_password=True,
    )
    db.add(new_user)
    try:
        db.commit()
    except IntegrityError:
        # Two registrations for the same email raced; the unique
        # constraint caught the loser. That is a 409, not a 500.
        db.rollback()
        raise HTTPException(status_code=409, detail="Email already registered")
    db.refresh(new_user)
    # Registering signs you straight in: session cookie for the
    # browser, token in the body for Bearer clients and for
    # browsers that block the cross-site cookie (Safari fallback).
    token = set_session_cookie(response, request, new_user.id)
    return {"id": new_user.id, "name": new_user.name,
            "email": new_user.email, "avatar": None,
            "access_token": token, "token_type": "bearer"}

@app.post("/auth/login", response_model=schemas.Token)
def login(data: schemas.LoginRequest, request: Request,
          response: Response, db: Session = Depends(get_db)):
    user = db.query(models.User).filter(models.User.email == data.email.lower()).first()
    if not user:
        # Verify against a dummy hash so "no such account" takes as
        # long as "wrong password" (timing must not enumerate emails).
        security.verify_password(data.password, security.DUMMY_HASH)
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if not security.verify_password(data.password, user.password_hash):
        if user.google_sub and not user.has_password:
            # Google-created accounts have no usable password until
            # the owner sets one in their profile. A generic
            # "invalid" here left the real owner thinking manual
            # login was broken. Accounts that registered with a
            # password keep it when Google is linked (both methods
            # work, like regular websites), so a wrong password on
            # those stays generic below. The verify above already
            # ran, so timing matches the wrong-password path; the
            # trade-off is that this confirms the email has a
            # Google-created account.
            raise HTTPException(
                status_code=401,
                detail="This account uses Google sign-in. Continue "
                       "with Google below, or sign in with Google "
                       "and set a password in your profile.")
        raise HTTPException(status_code=401, detail="Invalid email or password")
    # Transparent hash upgrade: hashes made with the old, slower
    # Argon2 parameters are re-made with the current ones now that
    # the plaintext is at hand. Best-effort -- a failed upgrade must
    # never fail a correct sign-in; it simply retries next login.
    if security.needs_rehash(user.password_hash):
        try:
            user.password_hash = security.hash_password(data.password)
            db.commit()
        except Exception:
            db.rollback()
    # Cookie for the browser, token in the body for Bearer clients.
    token = set_session_cookie(response, request, user.id)
    return {"access_token": token, "token_type": "bearer"}


@app.post("/auth/logout")
def logout(request: Request, response: Response):
    """Clear the session cookie.

    The JWT itself is stateless and cannot be revoked server-side;
    clearing the cookie is what signs the browser out (the token
    also expires on its own within the hour). A cookie-bearing
    logout still needs the CSRF header, so another site cannot
    sign you out behind your back.
    """
    if (request.cookies.get(SESSION_COOKIE)
            and request.headers.get(CSRF_HEADER) != CSRF_HEADER_VALUE):
        raise HTTPException(status_code=403,
                            detail="Missing client header")
    secure, samesite = _cookie_flags(request)
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True,
                           secure=secure, samesite=samesite)
    return {"status": "signed out"}

@app.get("/auth/config", response_model=schemas.AuthConfigOut)
def auth_config():
    # The login/register pages ask this first and only load Google's
    # sign-in button when a client ID comes back.
    return {"google_client_id": GOOGLE_CLIENT_ID}


def verify_google_credential(credential):
    """Verify a Google ID token and return its claims.

    The google-auth library checks the signature against Google's
    published certificates, that the token was issued for THIS app
    (audience == our client ID), the issuer, and the expiry. Anything
    the browser claims about itself is ignored -- only this verified
    result is trusted. Raises ValueError if the token is not genuine.
    Kept as its own function so tests can substitute a fake.
    """
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token as google_id_token

    claims = google_id_token.verify_oauth2_token(
        credential, google_requests.Request(), GOOGLE_CLIENT_ID)
    if claims.get("iss") not in ("accounts.google.com",
                                 "https://accounts.google.com"):
        raise ValueError("Token was not issued by Google")
    return claims


@app.post("/auth/google", response_model=schemas.Token)
def google_login(data: schemas.GoogleAuthRequest, request: Request,
                 response: Response, db: Session = Depends(get_db)):
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(
            status_code=503,
            detail="Google sign-in is not configured on this server")
    try:
        claims = verify_google_credential(data.credential)
    except Exception:
        # Bad signature, wrong audience, expired, malformed: one plain
        # message, no detail an attacker could learn from.
        raise HTTPException(status_code=401,
                            detail="Google sign-in could not be verified")

    email = (claims.get("email") or "").strip().lower()
    if not email or claims.get("email_verified") is not True:
        raise HTTPException(
            status_code=401,
            detail="Your Google account email is not verified")

    google_sub = claims.get("sub")
    if not google_sub:
        # Every genuine Google ID token carries a subject id. Without
        # one there is nothing stable to bind the account to, and the
        # different-account check below could be skipped entirely.
        raise HTTPException(status_code=401,
                            detail="Google sign-in could not be verified")
    user = db.query(models.User).filter(models.User.email == email).first()
    if user and user.google_sub and user.google_sub != google_sub:
        # This email was linked to a different Google account before;
        # an email reassignment must not inherit the account.
        raise HTTPException(status_code=401,
                            detail="This account is linked to a different Google account")
    if user and not user.google_sub:
        # First Google link to an existing (password) account: record
        # the Google subject id and KEEP the existing password, so
        # both sign-in methods work from now on, like regular
        # websites. Trade-off, chosen deliberately: registration
        # does not verify email, so if someone pre-registered this
        # address, their password keeps working after linking.
        # Regular sites avoid that with email verification at
        # signup, which is future work here (see README).
        user.google_sub = google_sub
        db.commit()
    if not user:
        # First Google sign-in: create the account. There is no
        # password to keep, and we cannot invent one the user knows:
        # password_hash is NOT NULL, so store the hash of a long
        # random secret nobody knows and mark has_password False.
        # The owner can set a real password in their profile, after
        # which manual login works too. (Linking an existing
        # password account is handled above: its password is kept.)
        user = models.User(
            name=(claims.get("name") or email.split("@")[0])[:100],
            email=email,
            password_hash=security.hash_password(secrets.token_hex(32)),
            google_sub=google_sub,
            has_password=False,
        )
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            user = db.query(models.User).filter(
                models.User.email == email).first()
            if not user:
                raise HTTPException(status_code=409,
                                    detail="Account already exists; try again")
            # A registration for this email raced the Google create
            # and won. Apply the same first-link rule as above: bind
            # the Google subject and keep the registered password,
            # so both sign-in methods work.
            if user.google_sub and user.google_sub != google_sub:
                raise HTTPException(
                    status_code=401,
                    detail="This account is linked to a different Google account")
            if not user.google_sub:
                user.google_sub = google_sub
                db.commit()
        db.refresh(user)

        # Seed the profile picture from Google, if there is one. It is
        # an https URL on Google's servers; the user can replace or
        # remove it any time from their profile page.
        picture = claims.get("picture")
        if picture and picture.startswith("https://"):
            db.add(models.UserProfile(user_id=user.id, avatar=picture))
            db.commit()

    token = set_session_cookie(response, request, user.id)
    return {"access_token": token, "token_type": "bearer"}


# auto_error=False: the token may arrive as a Bearer header OR as
# the httpOnly session cookie, so "no header" is not an error here.
bearer = HTTPBearer(auto_error=False)

def get_current_user(request: Request,
                     creds: HTTPAuthorizationCredentials | None = Depends(bearer),
                     db: Session = Depends(get_db)):
    token = creds.credentials if creds else None
    via_cookie = False
    if not token:
        token = request.cookies.get(SESSION_COOKIE)
        via_cookie = token is not None
    if not token:
        raise HTTPException(status_code=401, detail="Not signed in")

    # CSRF guard: browsers attach cookies to cross-site requests
    # automatically, so a cookie-authenticated mutation must prove
    # it came from our own frontend by carrying a custom header a
    # cross-site form cannot set. Bearer requests are exempt (an
    # attacker site cannot attach an Authorization header either).
    if (via_cookie
            and request.method in ("POST", "PATCH", "PUT", "DELETE")
            and request.headers.get(CSRF_HEADER) != CSRF_HEADER_VALUE):
        raise HTTPException(status_code=403,
                            detail="Missing client header")

    try:
        payload = jwt.decode(token, security.SECRET_KEY,
                             algorithms=[security.ALGORITHM])
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    user = db.get(models.User, user_id)
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    return user

# ---------------------------------------------------------
# Profile pictures
#
# Uploaded photos are resized in the browser to 256x256 and stored
# as a small data URL (typically 15-40 KB of text) in
# user_profiles.avatar. Why not files? The free Render filesystem is
# ephemeral -- anything written to disk vanishes on restart/redeploy.
# A small data URL in Postgres survives, needs no extra service, and
# is plenty at avatar size. The scale-up path is object storage
# (S3/Cloudinary) with just the URL stored here -- which is also how
# Google sign-in pictures arrive (an https URL from Google).
# ---------------------------------------------------------

# Decoded-size caps for uploaded images. The browser resizes before
# sending (avatar ~15-40 KB, item thumbnail ~10-30 KB, item full image
# ~60-150 KB); the caps leave generous headroom while stopping anyone
# stuffing megabytes of text into the database through these endpoints.
AVATAR_MAX_BYTES = 150 * 1024
ITEM_THUMB_MAX_BYTES = 80 * 1024
ITEM_IMAGE_MAX_BYTES = 350 * 1024

# First bytes of each allowed image type ("magic bytes"). Checking the
# actual bytes -- not just the declared type -- stops a renamed
# non-image (or a different image type) being stored and later served
# back to browsers as a "photo".
_AVATAR_MAGIC = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/webp": (b"RIFF",),   # + "WEBP" at offset 8, checked below
}


def validate_image_data_url(value, label, max_bytes):
    """Return the data URL if it is a small real image, else raise 422.

    Only data URLs are accepted here -- never an arbitrary https URL,
    which would let someone point every viewer's browser at a server
    they control (tracking / SSRF-flavoured abuse). Google picture
    URLs enter through the verified Google sign-in path instead.
    `label` names the upload in error messages ("Profile picture",
    "Item photo", ...).
    """
    header, comma, payload = value.partition(",")
    if not comma or not header.startswith("data:") \
            or not header.endswith(";base64"):
        raise HTTPException(
            status_code=422,
            detail=f"{label} must be an uploaded image")
    media_type = header[len("data:"):-len(";base64")]
    if media_type not in _AVATAR_MAGIC:
        raise HTTPException(
            status_code=422,
            detail=f"{label} must be a JPEG, PNG or WebP image")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=422,
                            detail=f"{label} data is not valid")
    if len(raw) > max_bytes:
        raise HTTPException(
            status_code=422,
            detail=f"{label} is too large "
                   f"(max {max_bytes // 1024} KB after resizing)")
    if not any(raw.startswith(magic) for magic in _AVATAR_MAGIC[media_type]):
        raise HTTPException(
            status_code=422,
            detail=f"{label} bytes do not match its image type")
    if media_type == "image/webp" and raw[8:12] != b"WEBP":
        raise HTTPException(
            status_code=422,
            detail=f"{label} bytes do not match its image type")
    return value


def validate_avatar_data_url(value):
    return validate_image_data_url(value, "Profile picture", AVATAR_MAX_BYTES)


def validate_post_images(data):
    """Validate an optional item photo pair; return (image, thumb).

    Both sizes or neither: a thumbnail without the full image (or the
    reverse) means a broken client, and storing half a photo would
    show blurry cards or an empty detail sheet.
    """
    if (data.image is None) != (data.image_thumb is None):
        raise HTTPException(
            status_code=422,
            detail="Item photo needs both a thumbnail and a full image")
    if data.image is None:
        return None, None
    return (
        validate_image_data_url(data.image, "Item photo",
                                ITEM_IMAGE_MAX_BYTES),
        validate_image_data_url(data.image_thumb, "Item photo thumbnail",
                                ITEM_THUMB_MAX_BYTES),
    )


# ---------------------------------------------------------
# Profile location + approximate distance
#
# Privacy rules, enforced here on the server because anything
# the browser sends can be faked:
#  * Opt-in only. Nothing is stored until the user turns
#    sharing on; turning it off deletes the coordinates.
#  * Coordinates are coarsened to a ~1 km grid (2 decimal
#    places) BEFORE storage. Exact device coordinates are
#    never stored and never returned by any endpoint.
#  * The caller's own coordinates on /nearby and the feed are
#    coarsened the same way and not stored at all.
# Distances are haversine on the coarse points, so they are
# approximate by design ("~2.3 km away", not an address).
# At real scale this becomes a PostGIS geography column with
# a GiST index; at college scale a bounding-box prefilter
# plus haversine in Python is honest and dependency-free.
# ---------------------------------------------------------

def coarsen(value):
    """Round a coordinate to the ~1 km grid (2 decimal places)."""
    rounded = round(float(value), 2)
    return 0.0 if rounded == 0 else rounded   # avoid -0.0


def haversine_km(lat1, lng1, lat2, lng2):
    """Great-circle distance in km between two points."""
    radius = 6371.0088
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = (math.sin(d_phi / 2) ** 2
         + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2)
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def coarse_point(lat, lng):
    """Validate + coarsen a caller-supplied point, or 422."""
    if lat is None or lng is None:
        raise HTTPException(status_code=422,
                            detail="Both lat and lng are required")
    if not (math.isfinite(lat) and math.isfinite(lng)):
        raise HTTPException(status_code=422, detail="Invalid coordinates")
    return coarsen(lat), coarsen(lng)


def saved_point(db, user_id):
    """The user's stored coarse point, or None if not sharing."""
    profile = db.get(models.UserProfile, user_id)
    if (profile and profile.share_location
            and profile.approx_lat is not None
            and profile.approx_lng is not None):
        return profile.approx_lat, profile.approx_lng
    return None


def resolve_centre(db, user, lat, lng):
    """Search centre: explicit coords (coarsened, not stored),
    else the caller's saved point, else a clear 422."""
    if lat is not None or lng is not None:
        return coarse_point(lat, lng)
    point = saved_point(db, user.id)
    if point is None:
        raise HTTPException(
            status_code=422,
            detail="Share your approximate location or pass lat/lng")
    return point


# Location updates are cheap to spam and each one invalidates
# the feed cache, so cap them per user (in-memory, like the
# auth limiter; resets on restart).
_location_updates = defaultdict(deque)
_location_lock = threading.Lock()
LOCATION_UPDATE_LIMIT = 30        # per minute per user


def check_location_rate(user_id):
    now = time.monotonic()
    with _location_lock:
        stamps = _location_updates[user_id]
        while stamps and stamps[0] <= now - 60:
            stamps.popleft()
        if len(stamps) >= LOCATION_UPDATE_LIMIT:
            raise HTTPException(
                status_code=429,
                detail="Too many location updates. Try again in a minute.")
        stamps.append(now)
        if len(_location_updates) > 10000:   # bound memory
            for uid in [u for u, d in _location_updates.items() if not d]:
                del _location_updates[uid]


def location_to_dict(profile):
    if not profile or not profile.share_location:
        return {"share_location": False, "approx_lat": None,
                "approx_lng": None, "location_updated_at": None}
    return {"share_location": True,
            "approx_lat": profile.approx_lat,
            "approx_lng": profile.approx_lng,
            "location_updated_at": profile.location_updated_at}



def avatar_for(db, user_id):
    """One user's avatar (data URL / https URL / None)."""
    profile = db.get(models.UserProfile, user_id)
    return profile.avatar if profile else None


def avatars_for(db, user_ids):
    """Avatars for many users in ONE query: {user_id: avatar}.

    List endpoints use this so showing a photo next to every post,
    member or conversation does not become one query per row (N+1).
    """
    ids = {uid for uid in user_ids if uid is not None}
    if not ids:
        return {}
    rows = (db.query(models.UserProfile.user_id, models.UserProfile.avatar)
              .filter(models.UserProfile.user_id.in_(ids))
              .all())
    return {user_id: avatar for user_id, avatar in rows}


def author_card_info_for(db, user_ids):
    """{user_id: (avatar, location_label)} in ONE query, so item
    cards get both profile bits without an extra round-trip."""
    ids = {uid for uid in user_ids if uid is not None}
    if not ids:
        return {}
    rows = (db.query(models.UserProfile.user_id,
                     models.UserProfile.avatar,
                     models.UserProfile.location)
              .filter(models.UserProfile.user_id.in_(ids))
              .all())
    return {user_id: (avatar, label)
            for user_id, avatar, label in rows}


# ---------------------------------------------------------
# Trust score
#
# Lending runs on trust, so reputation is derived from the
# transaction history itself -- never a stored counter that
# can drift from what actually happened. Only transactions
# both sides confirmed count: lend/rent finishes when the
# owner confirms the return ("returned"), a giveaway when
# the owner marks the handover ("completed").
#
#   completed lend/rent   lender +10, borrower +10
#   on-time return        borrower +5 (mark-returned time
#                         is what counts, not owner confirm)
#   extension honoured    borrower +3 (approved extension,
#                         loan then completed)
#   giveaway completed    giver +15, receiver +5
#   late return           borrower -5, once per loan
#   profile complete      +5 once (photo + area label)
#   Google-linked         +5 once (verified email)
#
# Anti-farming: per pair of users, only their FIRST completed
# transaction earns transaction points -- lending the same
# book back and forth to a friend cannot inflate a score.
# The late penalty is the one exception: it always applies,
# because being late is late whoever it was to. Starter
# points (profile/Google) are unaffected by the pair rule.
# The total never goes below zero, and a brand-new user is
# labelled "New member", not low-trust: no history is not
# bad history.
# ---------------------------------------------------------

TRUST_LEVELS = ((100, "Community pillar"), (50, "Highly trusted"),
                (20, "Trusted"), (0, "New member"))


def trust_level(points):
    for threshold, label in TRUST_LEVELS:
        if points >= threshold:
            return label
    return "New member"


def _aware(value):
    """SQLite hands back naive datetimes; Postgres aware ones.
    Normalise so comparisons never mix the two."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def trust_for_users(db, user_ids):
    """{user_id: {trust_points, trust_level, completed_count,
    on_time_rate}} for many users in a constant number of
    queries (transactions + starter flags), however many
    cards/profiles are being rendered."""
    ids = {uid for uid in user_ids if uid is not None}
    result = {uid: {"trust_points": 0, "completed_count": 0,
                    "_on_time": 0, "_borrowed_done": 0}
              for uid in ids}
    if not ids:
        return {}

    # Starter points: Google-linked (verified email) and a
    # complete profile (photo + public area label), one query.
    for user, profile in (db.query(models.User, models.UserProfile)
                            .outerjoin(models.UserProfile,
                                       models.UserProfile.user_id
                                       == models.User.id)
                            .filter(models.User.id.in_(ids)).all()):
        if user.google_sub:
            result[user.id]["trust_points"] += 5
        if profile and profile.avatar and profile.location:
            result[user.id]["trust_points"] += 5

    # Every completed transaction touching these users, oldest
    # first, so "first transaction per pair" is well-defined.
    # One query with the post joined for owner + terms.
    rows = (db.query(models.BorrowRequest, models.Post.author_id,
                     models.Post.terms)
              .join(models.Post,
                    models.Post.id == models.BorrowRequest.post_id)
              .filter(models.BorrowRequest.status.in_(
                          ["returned", "completed"]),
                      or_(models.Post.author_id.in_(ids),
                          models.BorrowRequest.requester_id.in_(ids)))
              .all())
    rows.sort(key=lambda row: (
        _aware(row[0].completed_at or row[0].returned_at
               or row[0].created_at) or datetime.min.replace(
                   tzinfo=timezone.utc),
        row[0].id))

    seen_pairs = set()
    for req, owner_id, terms in rows:
        borrower_id = req.requester_id
        pair = frozenset((owner_id, borrower_id))
        first_for_pair = pair not in seen_pairs
        seen_pairs.add(pair)

        giveaway = terms == "giveaway" or req.status == "completed"
        returned_at = _aware(req.returned_at)
        due_at = _aware(req.due_at)
        late = (not giveaway and returned_at is not None
                and due_at is not None and returned_at > due_at)
        on_time = (not giveaway and returned_at is not None
                   and due_at is not None and returned_at <= due_at)

        for uid in (owner_id, borrower_id):
            if uid in result:
                result[uid]["completed_count"] += 1

        if borrower_id in result and not giveaway \
                and returned_at is not None and due_at is not None:
            result[borrower_id]["_borrowed_done"] += 1
            if on_time:
                result[borrower_id]["_on_time"] += 1

        if first_for_pair:
            if giveaway:
                if owner_id in result:
                    result[owner_id]["trust_points"] += 15
                if borrower_id in result:
                    result[borrower_id]["trust_points"] += 5
            else:
                if owner_id in result:
                    result[owner_id]["trust_points"] += 10
                if borrower_id in result:
                    result[borrower_id]["trust_points"] += 10
                    if on_time:
                        result[borrower_id]["trust_points"] += 5
                    if req.approved_extension_days:
                        result[borrower_id]["trust_points"] += 3
        # Late penalty always applies, pair rule or not.
        if late and borrower_id in result:
            result[borrower_id]["trust_points"] -= 5

    for entry in result.values():
        entry["trust_points"] = max(0, entry["trust_points"])
        entry["trust_level"] = trust_level(entry["trust_points"])
        done = entry.pop("_borrowed_done")
        on_time = entry.pop("_on_time")
        entry["on_time_rate"] = (round(100 * on_time / done)
                                 if done else None)
    return result


def post_to_dict(p, viewer=None, db=None, facts=None):
    data = {
        "id": p.id,
        "kind": p.kind,
        "title": p.title,
        "description": p.description,
        "terms": p.terms,
        "price": float(p.price) if p.price is not None else None,
        "status": p.status,
        "created_at": p.created_at,
        "author_name": p.author.name,
        "author_avatar": None,   # filled below / by posts_to_dict
        # Card-sized photo only. The full image is never in list
        # payloads; the detail sheet fetches it separately.
        "image_thumb": p.image_thumb,
        "author_id": p.author_id,
        "community_id": p.community_id,
        "is_mine": False,
        "offer_count": 0,
        "i_offered": False,
        "i_requested": False,
        "distance_km": None,
        "author_location_label": None,  # filled below / in bulk
        "author_trust_points": 0,
        "author_trust_level": "New member",
    }
    # Extra facts that depend on WHO is looking at the post.
    # For a single post we can query them directly; for a list,
    # posts_to_dict() below precomputes them in bulk and passes
    # them in as `facts`, so a page of 50 posts does not turn
    # into 50 x 2 extra queries (the "N+1 query" problem).
    if facts is not None:
        data.update(facts)
    elif db is not None:
        # Single post: one extra lookup for the author's profile
        # bits shown on the card (photo + public location label).
        author_profile = db.get(models.UserProfile, p.author_id)
        data["author_avatar"] = (author_profile.avatar
                                 if author_profile else None)
        data["author_location_label"] = (author_profile.location
                                         if author_profile else None)
        trust = trust_for_users(db, [p.author_id]).get(p.author_id, {})
        data["author_trust_points"] = trust.get("trust_points", 0)
        data["author_trust_level"] = trust.get("trust_level", "New member")
        if viewer is not None:
            data["is_mine"] = p.author_id == viewer.id
            if p.kind == "request":
                data["offer_count"] = db.query(models.HelpOffer).filter(
                    models.HelpOffer.post_id == p.id).count()
                data["i_offered"] = db.query(models.HelpOffer).filter(
                    models.HelpOffer.post_id == p.id,
                    models.HelpOffer.helper_id == viewer.id).first() is not None
            else:
                data["i_requested"] = db.query(models.BorrowRequest).filter(
                    models.BorrowRequest.post_id == p.id,
                    models.BorrowRequest.requester_id == viewer.id,
                    models.BorrowRequest.status.in_(["pending", "approved", "active", "return_pending"]),
                ).first() is not None
    return data


def posts_to_dict(posts, viewer, db, distances=None):
    """Convert a list of posts to dicts in a constant number of queries.

    The naive version asks the database about every post one by one
    (offer count? did I offer? did I request?), so 50 posts cost
    about 100 extra queries. Here three grouped queries answer those
    questions for the whole page at once, however big the page is.
    Callers should also eager-load Post.author (joinedload) so the
    author name does not lazy-load per post either.
    """
    if not posts:
        return []
    request_ids = [p.id for p in posts if p.kind == "request"]
    offer_ids = [p.id for p in posts if p.kind != "request"]

    offer_counts = {}
    i_offered_ids = set()
    if request_ids:
        offer_counts = dict(
            db.query(models.HelpOffer.post_id, func.count(models.HelpOffer.id))
              .filter(models.HelpOffer.post_id.in_(request_ids))
              .group_by(models.HelpOffer.post_id)
              .all()
        )
        i_offered_ids = {
            row[0] for row in db.query(models.HelpOffer.post_id).filter(
                models.HelpOffer.post_id.in_(request_ids),
                models.HelpOffer.helper_id == viewer.id,
            ).all()
        }

    i_requested_ids = set()
    if offer_ids:
        i_requested_ids = {
            row[0] for row in db.query(models.BorrowRequest.post_id).filter(
                models.BorrowRequest.post_id.in_(offer_ids),
                models.BorrowRequest.requester_id == viewer.id,
                models.BorrowRequest.status.in_(["pending", "approved", "active", "return_pending"]),
            ).all()
        }

    # Author photos + location labels for the whole page in one
    # grouped query; trust scores likewise in constant queries.
    author_info = author_card_info_for(db, [p.author_id for p in posts])
    trust = trust_for_users(db, [p.author_id for p in posts])

    return [
        post_to_dict(p, facts={
            "author_avatar": author_info.get(p.author_id, (None, None))[0],
            "is_mine": p.author_id == viewer.id,
            "offer_count": offer_counts.get(p.id, 0),
            "i_offered": p.id in i_offered_ids,
            "i_requested": p.id in i_requested_ids,
            "distance_km": (distances or {}).get(p.author_id),
            "author_location_label": author_info.get(p.author_id, (None, None))[1],
            "author_trust_points": trust.get(p.author_id, {}).get(
                "trust_points", 0),
            "author_trust_level": trust.get(p.author_id, {}).get(
                "trust_level", "New member"),
        })
        for p in posts
    ]

@app.post("/posts", response_model=schemas.PostOut, status_code=201)
def create_post(data: schemas.PostCreate,
                db: Session = Depends(get_db),
                current_user: models.User = Depends(get_current_user)):
    if data.terms == "rent" and data.price is None:
        raise HTTPException(status_code=422, detail="Rentals need a price")
    image, image_thumb = validate_post_images(data)

    post = models.Post(
        author_id=current_user.id,
        kind="offer",
        terms=data.terms,
        title=data.title.strip(),
        description=data.description,
        price=data.price if data.terms == "rent" else None,
        image=image,
        image_thumb=image_thumb,
    )
    db.add(post)
    db.commit()
    db.refresh(post)
    invalidate_feed_cache()   # the new post shows up immediately
    return post_to_dict(post, current_user, db)

@app.get("/posts", response_model=list[schemas.PostOut])
def list_posts(terms: str | None = Query(None, pattern="^(lend|rent|giveaway)$"),
               q: str | None = Query(None, max_length=100),
               # sort=nearest orders by approximate distance to the
               # owner (owners who do not share a location go last).
               # lat/lng is the caller's point: coarsened server-side
               # and never stored; without it, the caller's saved
               # point is used, and with neither it is a 422.
               # sort=trusted orders by the owner's trust score,
               # newest breaking ties. sort=price_asc/price_desc
               # order by rent price per day; lend/giveaway posts
               # have no price and count as free (0), so they lead
               # price_asc and trail price_desc.
               sort: str = Query(
                   "newest",
                   pattern="^(newest|nearest|trusted|price_asc|price_desc)$"),
               lat: float | None = Query(None, ge=-90, le=90),
               lng: float | None = Query(None, ge=-180, le=180),
               # Pagination: ?limit=20&offset=40 returns items 41-60.
               # The default matches the old fixed cap, so existing
               # clients see exactly what they saw before. The bounds
               # stop anyone asking for limit=1000000 in one request.
               limit: int = Query(50, ge=1, le=100),
               offset: int = Query(0, ge=0, le=100000),
               db: Session = Depends(get_db),
               current_user: models.User = Depends(get_current_user)):
    centre = None
    if sort == "nearest" or lat is not None or lng is not None:
        centre = resolve_centre(db, current_user, lat, lng)
    else:
        # Newest sort still shows distance badges when the viewer
        # has a saved approximate point (OLX-style card info);
        # ordering stays newest-first.
        centre = saved_point(db, current_user.id)
    # First page of the feed is the hot read; serve repeats from
    # the TTL cache. The key includes the viewer because the
    # payload carries viewer-specific fields (is_mine/i_requested),
    # and the sort + coarse centre because distances/order depend
    # on them. Coarse centre only -- exact coords never key anything.
    cache_key = None
    if offset == 0:
        centre_key = f"{centre[0]:.2f},{centre[1]:.2f}" if centre else ""
        cache_key = (f"posts:{current_user.id}:{terms or ''}:"
                     f"{(q or '').lower()}:{limit}:{sort}:{centre_key}")
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    query = (db.query(models.Post)
               .options(joinedload(models.Post.author),
                        defer(models.Post.image))
               .filter(
                   models.Post.community_id.is_(None),
                   models.Post.status == "open",
               ))
    if terms:
        query = query.filter(models.Post.terms == terms)
    if q:
        query = query.filter(models.Post.title.ilike(like_pattern(q), escape="\\"))

    distances = None
    if centre is not None or sort in ("trusted", "price_asc", "price_desc"):
        # Distance (haversine on coarse points) and trust scores
        # are computed in Python, so ordering happens before
        # pagination here: fetch the matching set, sort, then
        # slice the page. Fine at college scale; PostGIS / a
        # materialised score is the scale-up path.
        posts = query.all()
        if centre is not None:
            owner_points = {
                row.user_id: (row.approx_lat, row.approx_lng)
                for row in db.query(models.UserProfile)
                    .filter(models.UserProfile.share_location.is_(True),
                            models.UserProfile.approx_lat.isnot(None),
                            models.UserProfile.approx_lng.isnot(None))
                    .all()
            }
            distances = {}
            for post in posts:
                point = owner_points.get(post.author_id)
                if point is not None and post.author_id != current_user.id:
                    distances[post.author_id] = round(
                        haversine_km(centre[0], centre[1],
                                     point[0], point[1]), 1)
        if sort == "nearest":
            # Nearest first; no-location owners last; newest breaks
            # ties so the order is stable between pages.
            posts.sort(key=lambda post: (
                distances.get(post.author_id) is None,
                distances.get(post.author_id) or 0.0,
                -(post.created_at.timestamp() if post.created_at else 0),
                -post.id,
            ))
        elif sort in ("price_asc", "price_desc"):
            # Free (no price) counts as 0; newest breaks ties.
            sign = 1 if sort == "price_asc" else -1
            posts.sort(key=lambda post: (
                sign * float(post.price or 0),
                -(post.created_at.timestamp() if post.created_at else 0),
                -post.id,
            ))
        elif sort == "trusted":
            # Most trusted owner first; newest breaks ties.
            trust = trust_for_users(db, [p.author_id for p in posts])
            posts.sort(key=lambda post: (
                -trust.get(post.author_id, {}).get("trust_points", 0),
                -(post.created_at.timestamp() if post.created_at else 0),
                -post.id,
            ))
        else:
            posts.sort(key=lambda post: (
                -(post.created_at.timestamp() if post.created_at else 0),
                -post.id,
            ))
        posts = posts[offset:offset + limit]
    else:
        posts = (query.order_by(models.Post.created_at.desc(),
                                models.Post.id.desc())
                      .limit(limit).offset(offset).all())
    result = posts_to_dict(posts, current_user, db, distances=distances)
    if cache_key is not None:
        cache.set(cache_key, result, ttl=CACHE_TTL_SECONDS)
    return result


@app.get("/posts/{post_id}/image", response_model=schemas.PostImageOut)
def post_image(post_id: IdParam,
               db: Session = Depends(get_db),
               current_user: models.User = Depends(get_current_user)):
    """Full-size item photo, fetched only when the detail sheet opens.

    List payloads carry just the thumbnail, so a feed of 50 items does
    not ship 50 full images. Visibility matches the listings: public
    posts are visible to any signed-in user; a community post's photo
    needs active membership, same as its listing (403 otherwise).
    """
    post = db.get(models.Post, post_id)
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    if post.community_id is not None:
        require_active_member(db, current_user, post.community_id)
    return {"image": post.image}


@app.get("/me", response_model=schemas.UserOut)
def me(current_user: models.User = Depends(get_current_user),
       db: Session = Depends(get_db)):
    return {
        "id": current_user.id,
        "name": current_user.name,
        "email": current_user.email,
        "avatar": avatar_for(db, current_user.id),
    }


# Setting a password is a credential change: cap it per user
# (in-memory, like the other limiters; resets on restart).
_password_sets = defaultdict(deque)
_password_set_lock = threading.Lock()
PASSWORD_SET_LIMIT = 10         # per minute per user


def check_password_set_rate(user_id):
    now = time.monotonic()
    with _password_set_lock:
        stamps = _password_sets[user_id]
        while stamps and stamps[0] <= now - 60:
            stamps.popleft()
        if len(stamps) >= PASSWORD_SET_LIMIT:
            raise HTTPException(
                status_code=429,
                detail="Too many attempts. Try again in a minute.")
        stamps.append(now)
        if len(_password_sets) > 10000:   # bound memory
            for uid in [u for u, d in _password_sets.items() if not d]:
                del _password_sets[uid]


@app.post("/me/password")
def set_password(data: schemas.PasswordSet,
                 db: Session = Depends(get_db),
                 current_user: models.User = Depends(get_current_user)):
    """Set/change your password while signed in.

    Google-created accounts start with no usable password, so
    this is how their owner adds manual email/password sign-in:
    sign in with Google, set a password here, then either works.
    Accounts that registered with a password keep it when Google
    is linked; here they can simply change it.
    The current session (cookie or Bearer, CSRF-checked by
    get_current_user) is the proof of identity -- there is no
    email reset flow to lean on instead.
    """
    check_password_set_rate(current_user.id)
    if data.password != data.confirm_password:
        raise HTTPException(status_code=422,
                            detail="Passwords do not match")
    current_user.password_hash = security.hash_password(data.password)
    current_user.has_password = True
    db.commit()
    return {"detail": "Password set. You can now sign in with "
                      "your email and password."}

def community_to_dict(c, member_count, my_status, my_role):
    return {
        "id": c.id,
        "name": c.name,
        "kind": c.kind,
        "description": c.description,
        "join_mode": c.join_mode,
        "member_count": member_count,
        "my_status": my_status,
        "my_role": my_role,
    }

@app.post("/communities", response_model=schemas.CommunityOut, status_code=201)
def create_community(data: schemas.CommunityCreate,
                     db: Session = Depends(get_db),
                     current_user: models.User = Depends(get_current_user)):
    name = data.name.strip()

    exists = db.query(models.Community).filter(
        func.lower(models.Community.name) == name.lower()
    ).first()
    if exists:
        raise HTTPException(status_code=409, detail="A community with this name already exists")

    community = models.Community(
        name=name,
        kind=data.kind,
        description=data.description,
        join_mode=data.join_mode,
    )
    db.add(community)
    db.flush()

    db.add(models.CommunityMember(
        user_id=current_user.id,
        community_id=community.id,
        role="admin",
        status="active",
    ))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409,
                            detail="A community with this name already exists")
    db.refresh(community)
    invalidate_community_cache()
    return community_to_dict(community, 1, "active", "admin")

@app.get("/communities", response_model=list[schemas.CommunityOut])
def list_communities(q: str | None = Query(None, max_length=100),
                     mine: bool = False,
                     discover: bool = False,
                     limit: int = Query(50, ge=1, le=100),
                     offset: int = Query(0, ge=0, le=100000),
                     db: Session = Depends(get_db),
                     current_user: models.User = Depends(get_current_user)):
    # Cached like the feed; key includes the viewer because
    # my_status/my_role are viewer-specific.
    cache_key = (f"communities:{current_user.id}:{(q or '').lower()}:"
                 f"{int(mine)}:{int(discover)}:{limit}:{offset}")
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    query = db.query(models.Community)
    if mine:
        # Filter BEFORE pagination, or a joined community that sorts
        # beyond page 1 silently disappears from "mine".
        query = (query.join(models.CommunityMember,
                            models.CommunityMember.community_id
                            == models.Community.id)
                      .filter(models.CommunityMember.user_id == current_user.id,
                              models.CommunityMember.status == "active"))
    if discover:
        # Communities the viewer is NOT an active member of, filtered
        # in SQL before pagination (the frontend used to filter page
        # 1 client-side, hiding everything beyond it).
        member_of = (db.query(models.CommunityMember.community_id)
                       .filter(models.CommunityMember.user_id == current_user.id,
                               models.CommunityMember.status == "active"))
        query = query.filter(~models.Community.id.in_(member_of))
    if q:
        query = query.filter(models.Community.name.ilike(like_pattern(q), escape="\\"))
    communities = (query.order_by(models.Community.name)
                        .limit(limit).offset(offset).all())

    # Member counts and my own membership for the whole page in two
    # grouped queries, instead of two queries per community (N+1).
    ids = [c.id for c in communities]
    member_counts = {}
    my_rows = {}
    if ids:
        member_counts = dict(
            db.query(models.CommunityMember.community_id,
                     func.count(models.CommunityMember.id))
              .filter(models.CommunityMember.community_id.in_(ids),
                      models.CommunityMember.status == "active")
              .group_by(models.CommunityMember.community_id)
              .all()
        )
        my_rows = {
            m.community_id: m
            for m in db.query(models.CommunityMember).filter(
                models.CommunityMember.community_id.in_(ids),
                models.CommunityMember.user_id == current_user.id,
            ).all()
        }

    result = []
    for c in communities:
        my_row = my_rows.get(c.id)
        result.append(community_to_dict(
            c,
            member_counts.get(c.id, 0),
            my_row.status if my_row else None,
            my_row.role if my_row else None,
        ))

    cache.set(cache_key, result, ttl=CACHE_TTL_SECONDS)
    return result


# ---------------------------------------------------------
# Membership helpers: "is this person in the community?"
# ---------------------------------------------------------

def get_membership(db, user_id, community_id):
    return db.query(models.CommunityMember).filter(
        models.CommunityMember.user_id == user_id,
        models.CommunityMember.community_id == community_id,
    ).first()


def require_active_member(db, user, community_id):
    m = get_membership(db, user.id, community_id)
    if not m or m.status != "active":
        raise HTTPException(status_code=403, detail="Join this community first")
    return m


def require_admin(db, user, community_id):
    m = require_active_member(db, user, community_id)
    if m.role != "admin":
        raise HTTPException(status_code=403, detail="Admins only")
    return m


# ---------------------------------------------------------
# Join a community (instantly, or as a pending request)
# ---------------------------------------------------------

@app.post("/communities/{community_id}/join")
def join_community(community_id: IdParam,
                   db: Session = Depends(get_db),
                   current_user: models.User = Depends(get_current_user)):
    community = db.get(models.Community, community_id)
    if not community:
        raise HTTPException(status_code=404, detail="Community not found")
    if get_membership(db, current_user.id, community_id):
        raise HTTPException(status_code=409, detail="You already joined or requested this community")

    status = "active" if community.join_mode == "open" else "pending"
    db.add(models.CommunityMember(
        user_id=current_user.id, community_id=community_id,
        role="member", status=status))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409,
                            detail="You already joined or requested this community")
    invalidate_community_cache()   # member count / my_status changed
    return {"status": status}


# ---------------------------------------------------------
# Admin: see and decide join requests
# ---------------------------------------------------------

@app.get("/communities/{community_id}/requests")
def list_join_requests(community_id: IdParam,
                       limit: int = Query(200, ge=1, le=500),
                       offset: int = Query(0, ge=0, le=100000),
                       db: Session = Depends(get_db),
                       current_user: models.User = Depends(get_current_user)):
    require_admin(db, current_user, community_id)
    rows = (db.query(models.CommunityMember, models.User, models.UserProfile)
              .join(models.User, models.User.id == models.CommunityMember.user_id)
              .outerjoin(models.UserProfile,
                         models.UserProfile.user_id == models.User.id)
              .filter(models.CommunityMember.community_id == community_id,
                      models.CommunityMember.status == "pending")
              .order_by(models.CommunityMember.joined_at,
                        models.CommunityMember.id)
              .limit(limit).offset(offset)
              .all())
    return [{"user_id": u.id, "name": u.name, "email": u.email,
             "avatar": prof.avatar if prof else None}
            for m, u, prof in rows]


@app.patch("/communities/{community_id}/requests/{user_id}")
def decide_join_request(community_id: IdParam, user_id: IdParam,
                        data: schemas.RequestDecision,
                        db: Session = Depends(get_db),
                        current_user: models.User = Depends(get_current_user)):
    require_admin(db, current_user, community_id)
    row = get_membership(db, user_id, community_id)
    if not row or row.status != "pending":
        raise HTTPException(status_code=404, detail="No pending request from this user")

    if data.action == "approve":
        row.status = "active"
    else:
        db.delete(row)
    db.commit()
    invalidate_community_cache()
    return {"result": data.action}


# ---------------------------------------------------------
# Posts inside a community (members only)
# ---------------------------------------------------------

@app.post("/communities/{community_id}/posts", response_model=schemas.PostOut, status_code=201)
def create_community_post(community_id: IdParam,
                          data: schemas.CommunityPostCreate,
                          db: Session = Depends(get_db),
                          current_user: models.User = Depends(get_current_user)):
    require_active_member(db, current_user, community_id)

    if data.kind == "offer" and data.terms is None:
        raise HTTPException(status_code=422, detail="Offers need terms: lend, rent or giveaway")
    if data.kind == "offer" and data.terms == "rent" and data.price is None:
        raise HTTPException(status_code=422, detail="Rentals need a price")
    image, image_thumb = validate_post_images(data)

    post = models.Post(
        author_id=current_user.id,
        community_id=community_id,
        kind=data.kind,
        terms=data.terms if data.kind == "offer" else None,
        title=data.title.strip(),
        description=data.description,
        price=(data.price if data.kind == "offer" and data.terms == "rent"
               else None),
        image=image,
        image_thumb=image_thumb,
    )
    db.add(post)
    db.commit()
    db.refresh(post)
    invalidate_feed_cache()
    return post_to_dict(post, current_user, db)


@app.get("/communities/{community_id}/posts", response_model=list[schemas.PostOut])
def list_community_posts(community_id: IdParam,
                         kind: str | None = Query(None, pattern="^(offer|request)$"),
                         limit: int = Query(50, ge=1, le=100),
                         offset: int = Query(0, ge=0, le=100000),
                         db: Session = Depends(get_db),
                         current_user: models.User = Depends(get_current_user)):
    require_active_member(db, current_user, community_id)
    query = (db.query(models.Post)
               .options(joinedload(models.Post.author),
                        defer(models.Post.image))
               .filter(
                   models.Post.community_id == community_id,
                   models.Post.status == "open",
               ))
    if kind:
        query = query.filter(models.Post.kind == kind)
    posts = (query.order_by(models.Post.created_at.desc(), models.Post.id.desc())
                  .limit(limit).offset(offset).all())
    return posts_to_dict(posts, current_user, db)

# ---------------------------------------------------------
# Borrow requests
# ---------------------------------------------------------

# action -> (who may do it, stages it is allowed from, stage it moves to)
# One exception: handing over a giveaway moves to "completed", not
# "active", because there is nothing to return. See act_on_request.
TRANSITIONS = {
    "approve":  ("owner",     ("pending",),            "approved"),
    "decline":  ("owner",     ("pending",),            "declined"),
    "cancel":   ("requester", ("pending", "approved"), "cancelled"),
    "handover": ("owner",     ("approved",),           "active"),
    # Two-step return: borrower marks it returned, owner confirms.
    # The owner also keeps the one-step "return" for items handed
    # back offline before the borrower could mark anything.
    "mark_returned":  ("requester", ("active",),         "return_pending"),
    "confirm_return": ("owner",     ("return_pending",), "returned"),
    "return":   ("owner",     ("active",),             "returned"),
    # Extensions keep the loan "active"; only the pending fields move.
    "request_extension": ("requester", ("active",), "active"),
    "approve_extension": ("owner",     ("active",), "active"),
    "decline_extension": ("owner",     ("active",), "active"),
    "cancel_extension":  ("requester", ("active",), "active"),
}

# Borrow period used when neither side chose one (old requests made
# before borrowers proposed a duration, approved from Messages).
DEFAULT_DURATION_DAYS = 7
# A loan may be extended repeatedly, but not forever.
MAX_TOTAL_DURATION_DAYS = 180


def latest_messages(db, model, fk, ids, viewer_id):
    """Latest chat message per conversation: {fk: (body, at, mine)}.

    One grouped query for the max message id per conversation, one
    fetch for those rows -- the conversation list can then preview
    and sort by real chat activity instead of the opening message.
    """
    if not ids:
        return {}
    latest_ids = (db.query(func.max(model.id))
                    .filter(fk.in_(ids))
                    .group_by(fk)
                    .all())
    rows = (db.query(model)
              .filter(model.id.in_([row[0] for row in latest_ids]))
              .all())
    return {
        getattr(m, fk.key): (m.body, m.created_at, m.sender_id == viewer_id)
        for m in rows
    }


def request_to_dict(r, viewer, other_avatar=None, last_message=None):
    i_am_owner = r.post.author_id == viewer.id
    other = r.requester if i_am_owner else r.post.author
    # Overdue is derived, not stored: an item that is out (active) and
    # past its due date. SQLite hands back timezone-naive datetimes, so
    # treat a missing timezone as UTC before comparing.
    due_at = r.due_at
    if due_at is not None and due_at.tzinfo is None:
        due_at = due_at.replace(tzinfo=timezone.utc)
    is_overdue = (
        r.status in ("active", "return_pending")
        and due_at is not None
        and due_at < datetime.now(timezone.utc)
    )
    return {
        "id": r.id,
        "post_id": r.post_id,
        "post_title": r.post.title,
        "post_image_thumb": r.post.image_thumb,
        "terms": r.post.terms,
        "status": r.status,
        "message": r.message,
        "other_id": other.id,
        "other_name": other.name,
        "other_avatar": other_avatar,
        "i_am_owner": i_am_owner,
        "created_at": r.created_at,
        # Tracking fields for the timeline (null until that stage happens)
        "approved_at": r.approved_at,
        "handed_over_at": r.handed_over_at,
        "due_at": r.due_at,
        "returned_at": r.returned_at,
        "completed_at": r.completed_at,
        "requested_duration_days": r.requested_duration_days,
        "duration_days": r.duration_days,
        "pending_extension_days": r.pending_extension_days,
        "extension_requested_at": r.extension_requested_at,
        "total_price": float(r.total_price) if r.total_price is not None else None,
        "is_overdue": is_overdue,
        "last_message": last_message[0] if last_message else None,
        "last_message_at": last_message[1] if last_message else None,
        "last_message_mine": last_message[2] if last_message else False,
    }


def update_post_status(req, post, previous_status=None):
    # keep the item's own status in step with its request
    if req.status == "approved":
        post.status = "reserved"
    elif req.status in ("active", "return_pending"):
        post.status = "given" if post.terms == "giveaway" else "lent"
    elif req.status == "completed":
        # Giveaway handed over: the item is gone for good
        post.status = "given"
    elif req.status == "returned":
        post.status = "open"
    elif (req.status in ("cancelled", "declined")
            and previous_status == "approved"
            and post.status == "reserved"):
        # Only the request that RESERVED the item can release it.
        # Declining/cancelling some other pending request must not
        # reopen an item promised to someone else (that allowed a
        # second approval and double handover).
        post.status = "open"


@app.post("/posts/{post_id}/requests", response_model=schemas.BorrowRequestOut, status_code=201)
def request_item(post_id: IdParam,
                 data: schemas.BorrowRequestCreate,
                 db: Session = Depends(get_db),
                 current_user: models.User = Depends(get_current_user)):
    post = db.get(models.Post, post_id)
    if not post or post.kind != "offer":
        raise HTTPException(status_code=404, detail="Offer not found")
    if post.author_id == current_user.id:
        raise HTTPException(status_code=400, detail="You cannot request your own item")
    if post.community_id is not None:
        require_active_member(db, current_user, post.community_id)
    if post.status != "open":
        raise HTTPException(status_code=409, detail="This item is not available right now")

    already = db.query(models.BorrowRequest).filter(
        models.BorrowRequest.post_id == post.id,
        models.BorrowRequest.requester_id == current_user.id,
        models.BorrowRequest.status.in_(["pending", "approved", "active", "return_pending"]),
    ).first()
    if already:
        raise HTTPException(status_code=409, detail="You already have an open request for this item")

    req = models.BorrowRequest(
        post_id=post.id, requester_id=current_user.id, message=data.message,
        # Giveaways have no period; ignore any days sent for them.
        requested_duration_days=(
            data.requested_duration_days
            if post.terms in ("lend", "rent") else None),
    )
    db.add(req)
    db.commit()
    db.refresh(req)
    invalidate_feed_cache()   # i_requested flips on the card
    return request_to_dict(req, current_user,
                           avatar_for(db, post.author_id))


@app.get("/me/requests", response_model=list[schemas.BorrowRequestOut])
def my_requests(limit: int = Query(100, ge=1, le=200),
                offset: int = Query(0, ge=0, le=100000),
                db: Session = Depends(get_db),
                current_user: models.User = Depends(get_current_user)):
    # joinedload fetches each request's post, the post's author and
    # the requester in the same query; without it request_to_dict
    # lazy-loads them one row at a time (another N+1).
    rows = (db.query(models.BorrowRequest)
              .options(joinedload(models.BorrowRequest.post)
                           .joinedload(models.Post.author),
                       joinedload(models.BorrowRequest.post)
                           .defer(models.Post.image),
                       joinedload(models.BorrowRequest.requester))
              .join(models.Post, models.Post.id == models.BorrowRequest.post_id)
              .filter(or_(models.BorrowRequest.requester_id == current_user.id,
                          models.Post.author_id == current_user.id))
              .order_by(models.BorrowRequest.created_at.desc(),
                        models.BorrowRequest.id.desc())
              .limit(limit).offset(offset)
              .all())
    # Photos of the other person in each conversation, one query total.
    other_ids = [
        r.requester_id if r.post.author_id == current_user.id else r.post.author_id
        for r in rows
    ]
    other_avatars = avatars_for(db, other_ids)
    last = latest_messages(db, models.Message,
                           models.Message.request_id,
                           [r.id for r in rows], current_user.id)
    return [
        request_to_dict(r, current_user, other_avatars.get(other_id),
                        last.get(r.id))
        for r, other_id in zip(rows, other_ids)
    ]


@app.patch("/requests/{request_id}", response_model=schemas.BorrowRequestOut)
def act_on_request(request_id: IdParam,
                   data: schemas.BorrowAction,
                   db: Session = Depends(get_db),
                   current_user: models.User = Depends(get_current_user)):
    req = db.get(models.BorrowRequest, request_id)
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    if engine.dialect.name == "postgresql":
        # Lock the request + post rows so two concurrent actions
        # (approve in two tabs) cannot both pass the status checks.
        req = (db.query(models.BorrowRequest)
                 .filter(models.BorrowRequest.id == request_id)
                 .with_for_update().first())
        db.query(models.Post).filter(
            models.Post.id == req.post_id).with_for_update().first()
        db.refresh(req)

    post = req.post
    is_owner = post.author_id == current_user.id
    is_requester = req.requester_id == current_user.id
    if not (is_owner or is_requester):
        raise HTTPException(status_code=404, detail="Request not found")

    who, allowed_from, new_status = TRANSITIONS[data.action]

    if (who == "owner" and not is_owner) or (who == "requester" and not is_requester):
        raise HTTPException(status_code=403, detail="You are not allowed to do this")
    if req.status not in allowed_from:
        raise HTTPException(status_code=409, detail=f"Cannot {data.action} a request that is {req.status}")
    if data.action == "approve" and post.status != "open":
        raise HTTPException(status_code=409, detail="This item is no longer available")
    if data.action in ("return", "mark_returned", "confirm_return",
                       "request_extension", "approve_extension",
                       "decline_extension", "cancel_extension") \
            and post.terms == "giveaway":
        raise HTTPException(status_code=409, detail="Giveaways are not returned")
    if data.action == "request_extension":
        if not data.extension_days:
            raise HTTPException(status_code=422,
                                detail="extension_days is required")
        if req.pending_extension_days:
            raise HTTPException(
                status_code=409,
                detail="An extension request is already pending")
        if (req.duration_days or DEFAULT_DURATION_DAYS) \
                + data.extension_days > MAX_TOTAL_DURATION_DAYS:
            raise HTTPException(
                status_code=409,
                detail=f"A loan cannot exceed {MAX_TOTAL_DURATION_DAYS} days in total")
    if data.action in ("approve_extension", "decline_extension",
                       "cancel_extension") and not req.pending_extension_days:
        raise HTTPException(status_code=409,
                            detail="No extension request is pending")

    # Stamp the tracking fields for this stage. "now" is timezone-aware
    # UTC; the frontend formats it in the viewer's local time.
    now = datetime.now(timezone.utc)

    if data.action == "approve":
        req.approved_at = now
        if post.terms in ("lend", "rent"):
            # Agree the borrow period now; the due date itself is only
            # set at handover, when the clock actually starts.
            # Borrower proposed, owner may counter: explicit owner
            # value wins, then the proposal, then the default.
            req.duration_days = (data.duration_days
                                 or req.requested_duration_days
                                 or DEFAULT_DURATION_DAYS)
            if post.terms == "rent" and post.price is not None:
                # Snapshot the total (price per day x days) so editing
                # the post later cannot change an agreed rental.
                req.total_price = post.price * req.duration_days
        # Giveaways have no period, no due date and no price.

    elif data.action == "handover":
        req.handed_over_at = now
        if post.terms == "giveaway":
            # Nothing comes back, so the transaction ends here.
            new_status = "completed"
            req.completed_at = now
        else:
            # Requests approved before tracking existed have no agreed
            # period; fall back to the default so they still get a due date.
            if not req.duration_days:
                req.duration_days = DEFAULT_DURATION_DAYS
                if post.terms == "rent" and req.total_price is None and post.price is not None:
                    req.total_price = post.price * req.duration_days
            req.due_at = now + timedelta(days=req.duration_days)

    elif data.action == "request_extension":
        req.pending_extension_days = data.extension_days
        req.extension_requested_at = now

    elif data.action == "approve_extension":
        extra = req.pending_extension_days
        if not req.duration_days:
            req.duration_days = DEFAULT_DURATION_DAYS
        req.duration_days += extra
        base = req.due_at
        if base is not None and base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
        req.due_at = (base or now) + timedelta(days=extra)
        # Remember an extension was approved, so completing the
        # loan can earn the borrower's extension-honoured trust
        # points (pending fields are cleared here).
        req.approved_extension_days = (
            (req.approved_extension_days or 0) + extra)
        if post.terms == "rent" and post.price is not None:
            req.total_price = (req.total_price or 0) + post.price * extra
        req.pending_extension_days = None
        req.extension_requested_at = None

    elif data.action in ("decline_extension", "cancel_extension"):
        req.pending_extension_days = None
        req.extension_requested_at = None

    elif data.action == "mark_returned":
        # Borrower says it is back; owner confirmation closes it.
        # returned_at is the borrower-claimed time until then.
        req.returned_at = now
        req.pending_extension_days = None
        req.extension_requested_at = None

    elif data.action == "confirm_return":
        pass  # returned_at already stamped by the borrower

    elif data.action == "return":
        req.returned_at = now
        req.pending_extension_days = None
        req.extension_requested_at = None

    previous_status = req.status
    req.status = new_status
    update_post_status(req, post, previous_status)
    db.commit()
    invalidate_feed_cache()   # item may leave/return to the feed
    db.refresh(req)
    other_id = req.requester_id if is_owner else post.author_id
    return request_to_dict(req, current_user, avatar_for(db, other_id))


# ---------------------------------------------------------
# Offer help on a request post
# ---------------------------------------------------------

def offer_to_dict(o, helper_avatar=None):
    return {
        "id": o.id,
        "post_id": o.post_id,
        "helper_name": o.helper.name,
        "helper_avatar": helper_avatar,
        "message": o.message,
        "created_at": o.created_at,
    }


@app.post("/posts/{post_id}/offers", response_model=schemas.HelpOfferOut, status_code=201)
def offer_help(post_id: IdParam,
               data: schemas.HelpOfferCreate,
               db: Session = Depends(get_db),
               current_user: models.User = Depends(get_current_user)):
    post = db.get(models.Post, post_id)
    if not post or post.kind != "request":
        raise HTTPException(status_code=404, detail="Request not found")
    if post.author_id == current_user.id:
        raise HTTPException(status_code=400, detail="You cannot offer help on your own request")
    if post.community_id is not None:
        require_active_member(db, current_user, post.community_id)
    if post.status != "open":
        raise HTTPException(status_code=409, detail="This request is closed")

    already = db.query(models.HelpOffer).filter(
        models.HelpOffer.post_id == post.id,
        models.HelpOffer.helper_id == current_user.id,
    ).first()
    if already:
        raise HTTPException(status_code=409, detail="You already offered help on this request")

    offer = models.HelpOffer(post_id=post.id, helper_id=current_user.id,
                             message=(data.message or "").strip() or None)
    db.add(offer)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409,
                            detail="You already offered help on this request")
    db.refresh(offer)
    return offer_to_dict(offer, avatar_for(db, current_user.id))


@app.get("/posts/{post_id}/offers", response_model=list[schemas.HelpOfferOut])
def list_offers(post_id: IdParam,
                limit: int = Query(100, ge=1, le=200),
                offset: int = Query(0, ge=0, le=100000),
                db: Session = Depends(get_db),
                current_user: models.User = Depends(get_current_user)):
    post = db.get(models.Post, post_id)
    if not post or post.kind != "request":
        raise HTTPException(status_code=404, detail="Request not found")
    # Only the person who asked can see who offered
    if post.author_id != current_user.id:
        raise HTTPException(status_code=403, detail="Only the person who asked can see the offers")
    offers = (db.query(models.HelpOffer)
                .options(joinedload(models.HelpOffer.helper))
                .filter(models.HelpOffer.post_id == post.id)
                .order_by(models.HelpOffer.created_at.desc(),
                          models.HelpOffer.id.desc())
                .limit(limit).offset(offset)
                .all())
    helper_avatars = avatars_for(db, [o.helper_id for o in offers])
    return [offer_to_dict(o, helper_avatars.get(o.helper_id)) for o in offers]


# ---------------------------------------------------------
# Delete a post (the author, or the community admin)
# ---------------------------------------------------------

@app.delete("/posts/{post_id}", status_code=204)
def delete_post(post_id: IdParam,
                db: Session = Depends(get_db),
                current_user: models.User = Depends(get_current_user)):
    post = db.get(models.Post, post_id)
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    if engine.dialect.name == "postgresql":
        # Serialize with act_on_request, which locks request+post:
        # without this, delete could pass the busy check against a
        # pending request while approve was committing, then delete
        # the now-approved request and the post.
        post = (db.query(models.Post)
                  .filter(models.Post.id == post_id)
                  .with_for_update().first())
        if not post:
            raise HTTPException(status_code=404, detail="Post not found")

    is_author = post.author_id == current_user.id
    is_admin = False
    if post.community_id is not None:
        m = get_membership(db, current_user.id, post.community_id)
        is_admin = bool(m and m.status == "active" and m.role == "admin")
    if not (is_author or is_admin):
        raise HTTPException(status_code=403, detail="You can only delete your own posts")

    # Do not delete an item that is promised or currently with someone
    busy = db.query(models.BorrowRequest).filter(
        models.BorrowRequest.post_id == post.id,
        models.BorrowRequest.status.in_(["approved", "active", "return_pending"]),
    ).first()
    if busy:
        raise HTTPException(status_code=409,
                            detail="This item is reserved or lent out. Finish or cancel that first.")

    # Remove things that point at this post, then the post itself
    # (chat messages first, because they point at requests and offers)
    request_ids = [row[0] for row in db.query(models.BorrowRequest.id)
                                       .filter(models.BorrowRequest.post_id == post.id).all()]
    if request_ids:
        db.query(models.Message).filter(
            models.Message.request_id.in_(request_ids)
        ).delete(synchronize_session=False)

    offer_ids = [row[0] for row in db.query(models.HelpOffer.id)
                                     .filter(models.HelpOffer.post_id == post.id).all()]
    if offer_ids:
        db.query(models.OfferMessage).filter(
            models.OfferMessage.offer_id.in_(offer_ids)
        ).delete(synchronize_session=False)

    db.query(models.HelpOffer).filter(models.HelpOffer.post_id == post.id).delete()
    db.query(models.BorrowRequest).filter(models.BorrowRequest.post_id == post.id).delete()
    db.delete(post)
    db.commit()
    invalidate_feed_cache()
    return Response(status_code=204)


# ---------------------------------------------------------
# Messages (one conversation per borrow request)
# ---------------------------------------------------------

def get_request_for_participant(db, request_id, user):
    req = db.get(models.BorrowRequest, request_id)
    if not req or user.id not in (req.requester_id, req.post.author_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return req


def message_to_dict(m, viewer):
    return {
        "id": m.id,
        "body": m.body,
        "sender_name": m.sender.name,
        "mine": m.sender_id == viewer.id,
        "created_at": m.created_at,
    }


@app.get("/requests/{request_id}/messages", response_model=list[schemas.MessageOut])
def list_messages(request_id: IdParam,
                  db: Session = Depends(get_db),
                  current_user: models.User = Depends(get_current_user)):
    req = get_request_for_participant(db, request_id, current_user)
    rows = (db.query(models.Message)
              .options(joinedload(models.Message.sender))
              .filter(models.Message.request_id == req.id)
              # Latest 200, then flipped back to reading order --
              # oldest-first with LIMIT made newer messages
              # unreachable once a chat passed 200.
              .order_by(models.Message.created_at.desc(),
                        models.Message.id.desc())
              .limit(200)
              .all())
    return [message_to_dict(m, current_user) for m in reversed(rows)]


@app.post("/requests/{request_id}/messages", response_model=schemas.MessageOut, status_code=201)
def send_message(request_id: IdParam,
                 data: schemas.MessageCreate,
                 db: Session = Depends(get_db),
                 current_user: models.User = Depends(get_current_user)):
    req = get_request_for_participant(db, request_id, current_user)

    body = data.body.strip()
    if not body:
        raise HTTPException(status_code=422, detail="Message cannot be empty")

    message = models.Message(request_id=req.id, sender_id=current_user.id, body=body)
    db.add(message)
    db.commit()
    db.refresh(message)
    return message_to_dict(message, current_user)


# ---------------------------------------------------------
# Chats about help offers (one conversation per offer)
# ---------------------------------------------------------

def offer_thread_to_dict(o, viewer, other_avatar=None, last_message=None):
    i_am_asker = o.post.author_id == viewer.id
    other = o.helper if i_am_asker else o.post.author
    return {
        "id": o.id,
        "post_id": o.post_id,
        "post_title": o.post.title,
        "other_id": other.id,
        "other_name": other.name,
        "other_avatar": other_avatar,
        "i_am_asker": i_am_asker,
        "message": o.message,
        "created_at": o.created_at,
        "last_message": last_message[0] if last_message else None,
        "last_message_at": last_message[1] if last_message else None,
        "last_message_mine": last_message[2] if last_message else False,
    }


def get_offer_for_participant(db, offer_id, user):
    offer = db.get(models.HelpOffer, offer_id)
    if not offer or user.id not in (offer.helper_id, offer.post.author_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return offer


@app.get("/me/offers", response_model=list[schemas.OfferThreadOut])
def my_offers(limit: int = Query(100, ge=1, le=200),
              offset: int = Query(0, ge=0, le=100000),
              db: Session = Depends(get_db),
              current_user: models.User = Depends(get_current_user)):
    rows = (db.query(models.HelpOffer)
              .options(joinedload(models.HelpOffer.post)
                           .joinedload(models.Post.author),
                       joinedload(models.HelpOffer.post)
                           .defer(models.Post.image),
                       joinedload(models.HelpOffer.post)
                           .defer(models.Post.image_thumb),
                       joinedload(models.HelpOffer.helper))
              .join(models.Post, models.Post.id == models.HelpOffer.post_id)
              .filter(or_(models.HelpOffer.helper_id == current_user.id,
                          models.Post.author_id == current_user.id))
              .order_by(models.HelpOffer.created_at.desc(),
                        models.HelpOffer.id.desc())
              .limit(limit).offset(offset)
              .all())
    other_ids = [
        o.helper_id if o.post.author_id == current_user.id else o.post.author_id
        for o in rows
    ]
    other_avatars = avatars_for(db, other_ids)
    last = latest_messages(db, models.OfferMessage,
                           models.OfferMessage.offer_id,
                           [o.id for o in rows], current_user.id)
    return [
        offer_thread_to_dict(o, current_user, other_avatars.get(other_id),
                             last.get(o.id))
        for o, other_id in zip(rows, other_ids)
    ]


@app.get("/offers/{offer_id}/messages", response_model=list[schemas.MessageOut])
def list_offer_messages(offer_id: IdParam,
                        db: Session = Depends(get_db),
                        current_user: models.User = Depends(get_current_user)):
    offer = get_offer_for_participant(db, offer_id, current_user)
    rows = (db.query(models.OfferMessage)
              .options(joinedload(models.OfferMessage.sender))
              .filter(models.OfferMessage.offer_id == offer.id)
              .order_by(models.OfferMessage.created_at.desc(),
                        models.OfferMessage.id.desc())
              .limit(200)
              .all())
    return [message_to_dict(m, current_user) for m in reversed(rows)]


@app.post("/offers/{offer_id}/messages", response_model=schemas.MessageOut, status_code=201)
def send_offer_message(offer_id: IdParam,
                       data: schemas.MessageCreate,
                       db: Session = Depends(get_db),
                       current_user: models.User = Depends(get_current_user)):
    offer = get_offer_for_participant(db, offer_id, current_user)

    body = data.body.strip()
    if not body:
        raise HTTPException(status_code=422, detail="Message cannot be empty")

    message = models.OfferMessage(offer_id=offer.id, sender_id=current_user.id, body=body)
    db.add(message)
    db.commit()
    db.refresh(message)
    return message_to_dict(message, current_user)


# ---------------------------------------------------------
# Profiles and community members
# ---------------------------------------------------------

def profile_to_dict(user, viewer, db):
    profile = db.get(models.UserProfile, user.id)

    posts_count = db.query(models.Post).filter(
        models.Post.author_id == user.id,
        models.Post.community_id.is_(None),
        models.Post.status == "open",
    ).count()

    lent_count = (db.query(models.BorrowRequest)
                    .join(models.Post, models.Post.id == models.BorrowRequest.post_id)
                    .filter(models.Post.author_id == user.id,
                            models.BorrowRequest.status.in_(["active", "return_pending", "returned", "completed"]))
                    .count())

    borrowed_count = db.query(models.BorrowRequest).filter(
        models.BorrowRequest.requester_id == user.id,
        models.BorrowRequest.status.in_(["active", "return_pending", "returned", "completed"]),
    ).count()

    is_me = user.id == viewer.id

    # OLX-style seller distance on someone else's profile:
    # only when BOTH sides opted into approximate sharing.
    # The owner's coarse (~1 km grid) point itself is also
    # returned when they opted in, so their profile can show
    # a mini map of the approximate area -- that is what the
    # opt-in consents to, and the exact location is never
    # stored, so it can never be returned.
    sharing = bool(profile and profile.share_location
                   and profile.approx_lat is not None
                   and profile.approx_lng is not None)
    distance_km = None
    if not is_me and sharing:
        viewer_point = saved_point(db, viewer.id)
        if viewer_point is not None:
            distance_km = round(haversine_km(
                viewer_point[0], viewer_point[1],
                profile.approx_lat, profile.approx_lng), 1)

    return {
        "id": user.id,
        "name": user.name,
        "avatar": profile.avatar if profile else None,
        "bio": profile.bio if profile else None,
        "location": profile.location if profile else None,
        "location_label": profile.location if profile else None,
        "distance_km": distance_km,
        "member_since": user.created_at,
        "is_me": is_me,
        "email": user.email if is_me else None,
        "uses_google": bool(is_me and user.google_sub),
        "has_password": bool(is_me and user.has_password),
        "posts_count": posts_count,
        "lent_count": lent_count,
        "borrowed_count": borrowed_count,
        **trust_for_users(db, [user.id]).get(user.id, {
            "trust_points": 0, "trust_level": "New member",
            "completed_count": 0, "on_time_rate": None}),
        # Location sharing: own profile gets the full state;
        # other viewers get the coarse point only when the
        # owner opted in (for the profile mini map), never
        # the update timestamp.
        **(location_to_dict(profile) if is_me else {
            "share_location": sharing,
            "approx_lat": profile.approx_lat if sharing else None,
            "approx_lng": profile.approx_lng if sharing else None,
            "location_updated_at": None}),
    }


@app.get("/users/{user_id}", response_model=schemas.ProfileOut)
def get_profile(user_id: IdParam,
                db: Session = Depends(get_db),
                current_user: models.User = Depends(get_current_user)):
    user = db.get(models.User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return profile_to_dict(user, current_user, db)


@app.patch("/me/profile", response_model=schemas.ProfileOut)
def update_profile(data: schemas.ProfileUpdate,
                   db: Session = Depends(get_db),
                   current_user: models.User = Depends(get_current_user)):
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name cannot be empty")

    current_user.name = name

    profile = db.get(models.UserProfile, current_user.id)
    if not profile:
        profile = models.UserProfile(user_id=current_user.id)
        db.add(profile)

    profile.bio = (data.bio or "").strip() or None
    # Public location label: accept either field name, collapse
    # whitespace, empty clears it. Length is capped in the
    # schema; it is plain text and escaped wherever rendered.
    raw_label = (data.location_label if data.location_label is not None
                 else data.location)
    if raw_label is not None:   # omitted = leave the label as-is
        profile.location = " ".join(raw_label.split()) or None

    db.commit()
    db.refresh(current_user)
    invalidate_feed_cache()   # author name on cards may have changed
    return profile_to_dict(current_user, current_user, db)


@app.put("/me/avatar")
def update_avatar(data: schemas.AvatarUpdate,
                  db: Session = Depends(get_db),
                  current_user: models.User = Depends(get_current_user)):
    """Set or remove your own profile picture.

    The browser resizes the photo to 256x256 and sends it as a data
    URL; validate_avatar_data_url() re-checks type, size and actual
    image bytes here, because anything the browser sends can be faked.
    Sending {"avatar": null} removes the photo (initials come back).
    There is no user_id in the URL on purpose: you can only ever
    change your own picture.
    """
    avatar = (validate_avatar_data_url(data.avatar)
              if data.avatar is not None else None)

    profile = db.get(models.UserProfile, current_user.id)
    if not profile:
        profile = models.UserProfile(user_id=current_user.id)
        db.add(profile)
    profile.avatar = avatar
    db.commit()
    invalidate_feed_cache()   # author photo on cards changed
    return {"avatar": avatar}


@app.get("/me/location", response_model=schemas.LocationOut)
def get_my_location(db: Session = Depends(get_db),
                    current_user: models.User = Depends(get_current_user)):
    """Your own location-sharing state (coarse point only)."""
    return location_to_dict(db.get(models.UserProfile, current_user.id))


@app.put("/me/location", response_model=schemas.LocationOut)
def update_my_location(data: schemas.LocationUpdate,
                       db: Session = Depends(get_db),
                       current_user: models.User = Depends(get_current_user)):
    """Turn approximate-location sharing on or off.

    On: the supplied coordinates are coarsened to a ~1 km grid
    before storage -- the exact point never reaches the database.
    Off: stored coordinates are deleted, not just hidden.
    """
    check_location_rate(current_user.id)
    profile = db.get(models.UserProfile, current_user.id)
    if not profile:
        profile = models.UserProfile(user_id=current_user.id)
        db.add(profile)
    if not data.share:
        profile.share_location = False
        profile.approx_lat = None
        profile.approx_lng = None
        profile.location_updated_at = None
    else:
        lat, lng = coarse_point(data.lat, data.lng)
        profile.share_location = True
        profile.approx_lat = lat
        profile.approx_lng = lng
        profile.location_updated_at = datetime.now(timezone.utc)
    db.commit()
    invalidate_feed_cache()   # distances/order on cards may change
    return location_to_dict(profile)


@app.get("/nearby", response_model=list[schemas.NearbyUserOut])
def nearby_users(lat: float | None = Query(None, ge=-90, le=90),
                 lng: float | None = Query(None, ge=-180, le=180),
                 radius_km: float = Query(10, gt=0, le=50),
                 limit: int = Query(50, ge=1, le=100),
                 db: Session = Depends(get_db),
                 current_user: models.User = Depends(get_current_user)):
    """Opted-in users near a point, nearest first.

    The centre is the caller's coordinates (coarsened, not
    stored) or their saved point. Only users who turned sharing
    on appear, with coarse coordinates and approximate distance;
    the caller never sees themselves.
    """
    centre_lat, centre_lng = resolve_centre(db, current_user, lat, lng)
    # Bounding-box prefilter so haversine runs on candidates,
    # not the whole table. 1 degree of latitude ~= 111 km;
    # longitude degrees shrink towards the poles.
    lat_span = radius_km / 111.0
    lng_span = radius_km / max(1.0, 111.0 * math.cos(math.radians(centre_lat)))
    rows = (db.query(models.UserProfile, models.User)
              .join(models.User,
                    models.User.id == models.UserProfile.user_id)
              .filter(models.UserProfile.share_location.is_(True),
                      models.UserProfile.approx_lat.isnot(None),
                      models.UserProfile.approx_lng.isnot(None),
                      models.UserProfile.user_id != current_user.id,
                      models.UserProfile.approx_lat.between(
                          centre_lat - lat_span, centre_lat + lat_span),
                      models.UserProfile.approx_lng.between(
                          centre_lng - lng_span, centre_lng + lng_span))
              .all())
    found = []
    for profile, user in rows:
        distance = haversine_km(centre_lat, centre_lng,
                                profile.approx_lat, profile.approx_lng)
        if distance <= radius_km:
            found.append((distance, profile, user))
    found.sort(key=lambda entry: (entry[0], entry[2].name))
    found = found[:limit]

    # Their open public items: count + up to 3 samples each, in
    # one query for the whole page.
    user_ids = [user.id for _, _, user in found]
    items_by_user = {}
    counts = {}
    if user_ids:
        item_rows = (db.query(models.Post)
                       .options(defer(models.Post.image))
                       .filter(models.Post.author_id.in_(user_ids),
                               models.Post.community_id.is_(None),
                               models.Post.status == "open")
                       .order_by(models.Post.created_at.desc(),
                                 models.Post.id.desc())
                       .all())
        for post in item_rows:
            counts[post.author_id] = counts.get(post.author_id, 0) + 1
            bucket = items_by_user.setdefault(post.author_id, [])
            if len(bucket) < 3:
                bucket.append({
                    "id": post.id, "title": post.title,
                    "terms": post.terms,
                    "price": float(post.price) if post.price is not None else None,
                    "image_thumb": post.image_thumb,
                })
    return [{
        "user_id": user.id,
        "name": user.name,
        "avatar": profile.avatar,
        "location_label": profile.location,
        "approx_lat": profile.approx_lat,
        "approx_lng": profile.approx_lng,
        "distance_km": round(distance, 1),
        "open_item_count": counts.get(user.id, 0),
        "items": items_by_user.get(user.id, []),
    } for distance, profile, user in found]


@app.get("/users/{user_id}/posts", response_model=list[schemas.PostOut])
def user_posts(user_id: IdParam,
               limit: int = Query(50, ge=1, le=100),
               offset: int = Query(0, ge=0, le=100000),
               db: Session = Depends(get_db),
               current_user: models.User = Depends(get_current_user)):
    posts = (db.query(models.Post)
               .options(joinedload(models.Post.author),
                        defer(models.Post.image))
               .filter(models.Post.author_id == user_id,
                       models.Post.community_id.is_(None),
                       models.Post.status == "open")
               .order_by(models.Post.created_at.desc(), models.Post.id.desc())
               .limit(limit).offset(offset)
               .all())
    return posts_to_dict(posts, current_user, db)


@app.get("/communities/{community_id}/members", response_model=list[schemas.MemberOut])
def list_members(community_id: IdParam,
                 limit: int = Query(200, ge=1, le=500),
                 offset: int = Query(0, ge=0, le=100000),
                 db: Session = Depends(get_db),
                 current_user: models.User = Depends(get_current_user)):
    require_active_member(db, current_user, community_id)
    rows = (db.query(models.CommunityMember, models.User, models.UserProfile)
              .join(models.User, models.User.id == models.CommunityMember.user_id)
              .outerjoin(models.UserProfile,
                         models.UserProfile.user_id == models.User.id)
              .filter(models.CommunityMember.community_id == community_id,
                      models.CommunityMember.status == "active")
              .order_by(models.CommunityMember.role, models.User.name)
              .limit(limit).offset(offset)
              .all())
    return [{
        "user_id": u.id,
        "name": u.name,
        "avatar": prof.avatar if prof else None,
        "role": m.role,
        "joined_at": m.joined_at,
        "is_me": u.id == current_user.id,
    } for m, u, prof in rows]