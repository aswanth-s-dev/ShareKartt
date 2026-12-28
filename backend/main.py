from fastapi import FastAPI, Depends, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import text, func, or_
from sqlalchemy.orm import Session, joinedload, defer
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
import jwt
import base64
import binascii
import json
import logging
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

import models
import schemas
import security
from database import engine, Base, get_db

Base.metadata.create_all(bind=engine)


def ensure_columns(table, columns):
    """Add missing columns to an existing table, in place.

    create_all() above creates tables that do not exist yet, but it never
    changes a table that already exists. The live Neon database predates
    several features, so its tables are missing newer columns. This tiny
    migration adds them in place (existing rows keep their data; the new
    columns start as NULL).

    "ADD COLUMN IF NOT EXISTS" makes it safe to run on every startup:
    once the columns exist, each statement does nothing. On SQLite (local
    dev and tests) create_all already made the full table, so we skip it.

    A bigger project would use Alembic for versioned migrations; this is
    the smallest honest version of the same idea. Table/column names here
    are fixed strings from this file, never user input.
    """
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        for name, sql_type in columns.items():
            conn.execute(text(
                f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {sql_type}"
            ))


def ensure_tracking_columns():
    ensure_columns("borrow_requests", {
        "approved_at": "TIMESTAMPTZ",
        "handed_over_at": "TIMESTAMPTZ",
        "due_at": "TIMESTAMPTZ",
        "returned_at": "TIMESTAMPTZ",
        "completed_at": "TIMESTAMPTZ",
        "duration_days": "INTEGER",
        "total_price": "NUMERIC(10, 2)",
    })


def ensure_post_image_columns():
    ensure_columns("posts", {
        "image": "TEXT",
        "image_thumb": "TEXT",
    })


ensure_tracking_columns()
ensure_post_image_columns()

# Google sign-in is optional: it stays dormant (button hidden, endpoint
# returns 503) until GOOGLE_CLIENT_ID is set in the environment. The
# client ID is public by design -- it identifies this app to Google and
# is sent to every browser; it is not a secret. There is no client
# secret in this flow: the browser gets an ID token from Google and the
# server verifies its signature (see /auth/google below).
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID") or None

app = FastAPI(swagger_ui_parameters={"persistAuthorization": True})

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5500",
     "http://localhost:5500",
     "https://sharekart.onrender.com"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------
# Middleware: compression, security headers, auth rate
# limiting, and structured request logging.
#
# Middleware wraps every request/response. FastAPI runs the
# LAST middleware added first (outermost), so the order below
# means: logging sees everything (including 429s), then the
# rate limiter, then security headers, then gzip, then CORS.
# ---------------------------------------------------------

# Compress larger JSON responses. GZip is built into
# Starlette, so no new dependency; Brotli would compress a
# little better but needs an extra package for a tiny gain
# at this scale. Responses under 500 bytes are sent as-is
# (compressing them saves nothing).
app.add_middleware(GZipMiddleware, minimum_size=500)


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


app.add_middleware(BaseHTTPMiddleware, dispatch=security_headers)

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
    # Behind Render's proxy the real client IP is the first entry of
    # X-Forwarded-For; locally there is no proxy, so use the socket.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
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
    return await call_next(request)


app.add_middleware(BaseHTTPMiddleware, dispatch=auth_rate_limit)

# Structured request logging: one JSON line per request with the
# method, path, status and how long it took. Reading these lines in
# the Render logs is the free-tier version of latency monitoring:
# sort by duration_ms and the slow endpoints (and the p95) show up.
# Never log headers, tokens, passwords or request bodies.
logger = logging.getLogger("sharekart.requests")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


async def log_requests(request, call_next):
    started = time.perf_counter()
    response = await call_next(request)
    logger.info(json.dumps({
        "method": request.method,
        "path": request.url.path,
        "status": response.status_code,
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
    }))
    return response


app.add_middleware(BaseHTTPMiddleware, dispatch=log_requests)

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

@app.post("/auth/register", response_model=schemas.UserOut, status_code=201)
def register(user: schemas.UserCreate, db: Session = Depends(get_db)):
    email = user.email.lower()

    existing = db.query(models.User).filter(models.User.email == email).first()
    if existing:
        raise HTTPException(status_code=409, detail="Email already registered")

    new_user = models.User(
        name=user.name.strip(),
        email=email,
        password_hash=security.hash_password(user.password),
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    return new_user

@app.post("/auth/login", response_model=schemas.Token)
def login(data: schemas.LoginRequest, db: Session = Depends(get_db)):
    user = db.query(models.User).filter(models.User.email == data.email.lower()).first()
    if not user or not security.verify_password(data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return {"access_token": security.create_access_token(user.id), "token_type": "bearer"}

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
def google_login(data: schemas.GoogleAuthRequest,
                 db: Session = Depends(get_db)):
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

    user = db.query(models.User).filter(models.User.email == email).first()
    if not user:
        # First Google sign-in: create the account. password_hash is
        # NOT NULL, so store the hash of a long random secret nobody
        # knows -- the account simply has no usable password, and
        # password login can never match it. (Linking choice: a
        # verified Google email matching an existing account signs
        # into that account, and its password keeps working too.)
        user = models.User(
            name=(claims.get("name") or email.split("@")[0])[:100],
            email=email,
            password_hash=security.hash_password(secrets.token_hex(32)),
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        # Seed the profile picture from Google, if there is one. It is
        # an https URL on Google's servers; the user can replace or
        # remove it any time from their profile page.
        picture = claims.get("picture")
        if picture and picture.startswith("https://"):
            db.add(models.UserProfile(user_id=user.id, avatar=picture))
            db.commit()

    return {"access_token": security.create_access_token(user.id),
            "token_type": "bearer"}


bearer = HTTPBearer()

def get_current_user(creds: HTTPAuthorizationCredentials = Depends(bearer),
                     db: Session = Depends(get_db)):
    try:
        payload = jwt.decode(creds.credentials, security.SECRET_KEY,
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
    }
    # Extra facts that depend on WHO is looking at the post.
    # For a single post we can query them directly; for a list,
    # posts_to_dict() below precomputes them in bulk and passes
    # them in as `facts`, so a page of 50 posts does not turn
    # into 50 x 2 extra queries (the "N+1 query" problem).
    if facts is not None:
        data.update(facts)
    elif db is not None:
        # Single post: one extra lookup for the author's photo.
        data["author_avatar"] = avatar_for(db, p.author_id)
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
                    models.BorrowRequest.status.in_(["pending", "approved", "active"]),
                ).first() is not None
    return data


def posts_to_dict(posts, viewer, db):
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
                models.BorrowRequest.status.in_(["pending", "approved", "active"]),
            ).all()
        }

    # Author photos for the whole page in one more grouped query.
    author_avatars = avatars_for(db, [p.author_id for p in posts])

    return [
        post_to_dict(p, facts={
            "author_avatar": author_avatars.get(p.author_id),
            "is_mine": p.author_id == viewer.id,
            "offer_count": offer_counts.get(p.id, 0),
            "i_offered": p.id in i_offered_ids,
            "i_requested": p.id in i_requested_ids,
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
    return post_to_dict(post, current_user, db)

@app.get("/posts", response_model=list[schemas.PostOut])
def list_posts(terms: str | None = None,
               q: str | None = None,
               # Pagination: ?limit=20&offset=40 returns items 41-60.
               # The default matches the old fixed cap, so existing
               # clients see exactly what they saw before. The bounds
               # stop anyone asking for limit=1000000 in one request.
               limit: int = Query(50, ge=1, le=100),
               offset: int = Query(0, ge=0),
               db: Session = Depends(get_db),
               current_user: models.User = Depends(get_current_user)):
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
        query = query.filter(models.Post.title.ilike(f"%{q}%"))

    posts = (query.order_by(models.Post.created_at.desc(), models.Post.id.desc())
                  .limit(limit).offset(offset).all())
    return posts_to_dict(posts, current_user, db)


@app.get("/posts/{post_id}/image", response_model=schemas.PostImageOut)
def post_image(post_id: int,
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
    db.commit()
    db.refresh(community)
    return community_to_dict(community, 1, "active", "admin")

@app.get("/communities", response_model=list[schemas.CommunityOut])
def list_communities(q: str | None = None,
                     mine: bool = False,
                     limit: int = Query(50, ge=1, le=100),
                     offset: int = Query(0, ge=0),
                     db: Session = Depends(get_db),
                     current_user: models.User = Depends(get_current_user)):
    query = db.query(models.Community)
    if q:
        query = query.filter(models.Community.name.ilike(f"%{q}%"))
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

    if mine:
        result = [r for r in result if r["my_status"] == "active"]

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
def join_community(community_id: int,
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
    db.commit()
    return {"status": status}


# ---------------------------------------------------------
# Admin: see and decide join requests
# ---------------------------------------------------------

@app.get("/communities/{community_id}/requests")
def list_join_requests(community_id: int,
                       db: Session = Depends(get_db),
                       current_user: models.User = Depends(get_current_user)):
    require_admin(db, current_user, community_id)
    rows = (db.query(models.CommunityMember, models.User, models.UserProfile)
              .join(models.User, models.User.id == models.CommunityMember.user_id)
              .outerjoin(models.UserProfile,
                         models.UserProfile.user_id == models.User.id)
              .filter(models.CommunityMember.community_id == community_id,
                      models.CommunityMember.status == "pending")
              .all())
    return [{"user_id": u.id, "name": u.name, "email": u.email,
             "avatar": prof.avatar if prof else None}
            for m, u, prof in rows]


@app.patch("/communities/{community_id}/requests/{user_id}")
def decide_join_request(community_id: int, user_id: int,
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
    return {"result": data.action}


# ---------------------------------------------------------
# Posts inside a community (members only)
# ---------------------------------------------------------

@app.post("/communities/{community_id}/posts", response_model=schemas.PostOut, status_code=201)
def create_community_post(community_id: int,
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
        price=data.price if data.terms == "rent" else None,
        image=image,
        image_thumb=image_thumb,
    )
    db.add(post)
    db.commit()
    db.refresh(post)
    return post_to_dict(post, current_user, db)


@app.get("/communities/{community_id}/posts", response_model=list[schemas.PostOut])
def list_community_posts(community_id: int,
                         kind: str | None = None,
                         limit: int = Query(50, ge=1, le=100),
                         offset: int = Query(0, ge=0),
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
    "return":   ("owner",     ("active",),             "returned"),
}

# Borrow period used when the owner approves without choosing one
# (for example from the messages page, which has no duration input).
DEFAULT_DURATION_DAYS = 7


def request_to_dict(r, viewer, other_avatar=None):
    i_am_owner = r.post.author_id == viewer.id
    other = r.requester if i_am_owner else r.post.author
    # Overdue is derived, not stored: an item that is out (active) and
    # past its due date. SQLite hands back timezone-naive datetimes, so
    # treat a missing timezone as UTC before comparing.
    due_at = r.due_at
    if due_at is not None and due_at.tzinfo is None:
        due_at = due_at.replace(tzinfo=timezone.utc)
    is_overdue = (
        r.status == "active"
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
        "duration_days": r.duration_days,
        "total_price": float(r.total_price) if r.total_price is not None else None,
        "is_overdue": is_overdue,
    }


def update_post_status(req, post):
    # keep the item's own status in step with its request
    if req.status == "approved":
        post.status = "reserved"
    elif req.status == "active":
        post.status = "given" if post.terms == "giveaway" else "lent"
    elif req.status == "completed":
        # Giveaway handed over: the item is gone for good
        post.status = "given"
    elif req.status == "returned":
        post.status = "open"
    elif req.status in ("cancelled", "declined") and post.status == "reserved":
        post.status = "open"


@app.post("/posts/{post_id}/requests", response_model=schemas.BorrowRequestOut, status_code=201)
def request_item(post_id: int,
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
        models.BorrowRequest.status.in_(["pending", "approved", "active"]),
    ).first()
    if already:
        raise HTTPException(status_code=409, detail="You already have an open request for this item")

    req = models.BorrowRequest(post_id=post.id, requester_id=current_user.id, message=data.message)
    db.add(req)
    db.commit()
    db.refresh(req)
    return request_to_dict(req, current_user,
                           avatar_for(db, post.author_id))


@app.get("/me/requests", response_model=list[schemas.BorrowRequestOut])
def my_requests(limit: int = Query(100, ge=1, le=200),
                offset: int = Query(0, ge=0),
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
    return [
        request_to_dict(r, current_user, other_avatars.get(other_id))
        for r, other_id in zip(rows, other_ids)
    ]


@app.patch("/requests/{request_id}", response_model=schemas.BorrowRequestOut)
def act_on_request(request_id: int,
                   data: schemas.BorrowAction,
                   db: Session = Depends(get_db),
                   current_user: models.User = Depends(get_current_user)):
    req = db.get(models.BorrowRequest, request_id)
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")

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
    if data.action == "return" and post.terms == "giveaway":
        raise HTTPException(status_code=409, detail="Giveaways are not returned")

    # Stamp the tracking fields for this stage. "now" is timezone-aware
    # UTC; the frontend formats it in the viewer's local time.
    now = datetime.now(timezone.utc)

    if data.action == "approve":
        req.approved_at = now
        if post.terms in ("lend", "rent"):
            # Agree the borrow period now; the due date itself is only
            # set at handover, when the clock actually starts.
            req.duration_days = data.duration_days or DEFAULT_DURATION_DAYS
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

    elif data.action == "return":
        req.returned_at = now

    req.status = new_status
    update_post_status(req, post)
    db.commit()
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
def offer_help(post_id: int,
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
    db.commit()
    db.refresh(offer)
    return offer_to_dict(offer, avatar_for(db, current_user.id))


@app.get("/posts/{post_id}/offers", response_model=list[schemas.HelpOfferOut])
def list_offers(post_id: int,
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
                .order_by(models.HelpOffer.created_at.desc())
                .all())
    helper_avatars = avatars_for(db, [o.helper_id for o in offers])
    return [offer_to_dict(o, helper_avatars.get(o.helper_id)) for o in offers]


# ---------------------------------------------------------
# Delete a post (the author, or the community admin)
# ---------------------------------------------------------

@app.delete("/posts/{post_id}", status_code=204)
def delete_post(post_id: int,
                db: Session = Depends(get_db),
                current_user: models.User = Depends(get_current_user)):
    post = db.get(models.Post, post_id)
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
        models.BorrowRequest.status.in_(["approved", "active"]),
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
def list_messages(request_id: int,
                  db: Session = Depends(get_db),
                  current_user: models.User = Depends(get_current_user)):
    req = get_request_for_participant(db, request_id, current_user)
    rows = (db.query(models.Message)
              .options(joinedload(models.Message.sender))
              .filter(models.Message.request_id == req.id)
              .order_by(models.Message.created_at, models.Message.id)
              .limit(200)
              .all())
    return [message_to_dict(m, current_user) for m in rows]


@app.post("/requests/{request_id}/messages", response_model=schemas.MessageOut, status_code=201)
def send_message(request_id: int,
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

def offer_thread_to_dict(o, viewer, other_avatar=None):
    i_am_asker = o.post.author_id == viewer.id
    other = o.helper if i_am_asker else o.post.author
    return {
        "id": o.id,
        "post_id": o.post_id,
        "post_title": o.post.title,
        "other_name": other.name,
        "other_avatar": other_avatar,
        "i_am_asker": i_am_asker,
        "message": o.message,
        "created_at": o.created_at,
    }


def get_offer_for_participant(db, offer_id, user):
    offer = db.get(models.HelpOffer, offer_id)
    if not offer or user.id not in (offer.helper_id, offer.post.author_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return offer


@app.get("/me/offers", response_model=list[schemas.OfferThreadOut])
def my_offers(limit: int = Query(100, ge=1, le=200),
              offset: int = Query(0, ge=0),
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
    return [
        offer_thread_to_dict(o, current_user, other_avatars.get(other_id))
        for o, other_id in zip(rows, other_ids)
    ]


@app.get("/offers/{offer_id}/messages", response_model=list[schemas.MessageOut])
def list_offer_messages(offer_id: int,
                        db: Session = Depends(get_db),
                        current_user: models.User = Depends(get_current_user)):
    offer = get_offer_for_participant(db, offer_id, current_user)
    rows = (db.query(models.OfferMessage)
              .options(joinedload(models.OfferMessage.sender))
              .filter(models.OfferMessage.offer_id == offer.id)
              .order_by(models.OfferMessage.created_at, models.OfferMessage.id)
              .limit(200)
              .all())
    return [message_to_dict(m, current_user) for m in rows]


@app.post("/offers/{offer_id}/messages", response_model=schemas.MessageOut, status_code=201)
def send_offer_message(offer_id: int,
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
                            models.BorrowRequest.status.in_(["active", "returned", "completed"]))
                    .count())

    borrowed_count = db.query(models.BorrowRequest).filter(
        models.BorrowRequest.requester_id == user.id,
        models.BorrowRequest.status.in_(["active", "returned", "completed"]),
    ).count()

    is_me = user.id == viewer.id
    return {
        "id": user.id,
        "name": user.name,
        "avatar": profile.avatar if profile else None,
        "bio": profile.bio if profile else None,
        "location": profile.location if profile else None,
        "member_since": user.created_at,
        "is_me": is_me,
        "email": user.email if is_me else None,
        "posts_count": posts_count,
        "lent_count": lent_count,
        "borrowed_count": borrowed_count,
    }


@app.get("/users/{user_id}", response_model=schemas.ProfileOut)
def get_profile(user_id: int,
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
    profile.location = (data.location or "").strip() or None

    db.commit()
    db.refresh(current_user)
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
    return {"avatar": avatar}


@app.get("/users/{user_id}/posts", response_model=list[schemas.PostOut])
def user_posts(user_id: int,
               limit: int = Query(50, ge=1, le=100),
               offset: int = Query(0, ge=0),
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
def list_members(community_id: int,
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
              .all())
    return [{
        "user_id": u.id,
        "name": u.name,
        "avatar": prof.avatar if prof else None,
        "role": m.role,
        "joined_at": m.joined_at,
        "is_me": u.id == current_user.id,
    } for m, u, prof in rows]