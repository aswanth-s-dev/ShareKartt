# ShareKart

A community platform for lending, renting, and giving away items. People
post items they are willing to share, others request them, the two chat,
and the request is tracked from approval through handover to return (or,
for giveaways, completion). There are also communities (college, hostel,
department, club, neighbourhood) with their own member-only posts, and
"request" posts where people ask for help and others offer it.

Built as a BCA team project: plain HTML/CSS/JavaScript frontend, Python
FastAPI backend, PostgreSQL database.

**Live:** frontend <https://sharekart.onrender.com> ·
API <https://sharekart-api.onrender.com> (interactive docs at `/docs`)

## Architecture

```text
Browser (static HTML/CSS/JS, frontend/)
   |  fetch() with httpOnly session cookie (+ CSRF header)
   v
FastAPI API (backend/main.py)  -- SQLAlchemy -->  PostgreSQL (Neon)
```

- **Frontend** (`frontend/`): static pages — `index.html` (feed),
  `communities.html`, `messages.html` (chat per request/offer),
  `tracking.html` (borrowing / lending / history), `profile.html`,
  `login.html`, `register.html`. All logic is in `frontend/js/script.js`,
  organised in numbered sections, one per page. The session is an
  httpOnly cookie set by the API (see "Sessions" below); the page keeps
  only a non-sensitive "signed in" flag, never the token itself.
- **Backend** (`backend/`):
  - `main.py` — every API route, plus the request state machine
    (`TRANSITIONS`) and the startup column migration for tracking.
  - `models.py` — SQLAlchemy tables: users, communities, posts,
    community_members, borrow_requests, help_offers, messages,
    offer_messages, user_profiles.
  - `schemas.py` — Pydantic request/response shapes (validation).
  - `security.py` — Argon2 password hashing, JWT issuing (`SECRET_KEY`
    from the environment; the app refuses to start without it).
  - `database.py` — engine/session from `DATABASE_URL` (also required).
- **Database**: PostgreSQL on Neon in production; SQLite works locally
  and is what the tests use.

## Run it locally

Backend (Python 3.12):

```bash
cd backend
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # then edit .env (see below)
uvicorn main:app --reload --port 8000
```

Frontend: serve the `frontend/` folder with any static server, e.g.
VS Code Live Server (port 5500) or:

```bash
cd frontend
python -m http.server 5500
```

Then open <http://127.0.0.1:5500>. When the page is served from
localhost, `script.js` talks to the API at `http://127.0.0.1:8000`;
anywhere else it uses the deployed API. For local API development set
`ALLOW_LOCALHOST_CORS=1` in `backend/.env` so CORS allows the Live
Server origin; production allows only the deployed frontend origin
(localhost origins would let any process on a visitor's machine call
the API with their session cookie).

### Environment variables

Set in `backend/.env` locally, and in the Render dashboard in production.
See `backend/.env.example`. **Never commit real values.**

| Variable       | What it is                                                                 |
| -------------- | -------------------------------------------------------------------------- |
| `DATABASE_URL` | PostgreSQL connection string from Neon, or `sqlite:///./sharekart.db` locally |
| `SECRET_KEY`   | Signs login tokens (JWTs). Generate: `python -c "import secrets; print(secrets.token_hex(32))"`. Changing it logs everyone out |
| `GOOGLE_CLIENT_ID` | Optional. Enables "Continue with Google" (see below). Public by design, not a secret; unset = feature off |
| `ALLOW_LOCALHOST_CORS` | Local dev only (`1` in `backend/.env`). Never set in production |

The API fails fast at startup with a clear message if `DATABASE_URL` or
`SECRET_KEY` is missing. `GOOGLE_CLIENT_ID` is the only optional one.

## Sessions (secure cookies)

Login, register and Google sign-in set the session JWT as an
**httpOnly cookie** (`sharekart_session`, 60 minutes, `Path=/`), so
page JavaScript cannot read it and an XSS bug cannot steal it.
Frontend and API are different origins, so in production the cookie
is `SameSite=None; Secure` and CORS allows credentials from the
explicit frontend origins only (never `*`).

CSRF: browsers attach cookies to cross-site requests automatically,
so cookie-authenticated mutations must carry the custom header
`X-ShareKart-Client: web`, which a cross-site form cannot set; the
frontend's `api()` helper always sends it. Bearer tokens still work
for API clients and tests (login responses still return the token in
the body) and are exempt from the header check, since an attacker
site cannot attach an `Authorization` header either.

**Safari fallback:** `sharekart.onrender.com` and
`sharekart-api.onrender.com` are different *sites* (`onrender.com`
is a public suffix), so the session cookie is third-party and
Safari/iOS (ITP) blocks it. After login/register/Google the
frontend probes `GET /me` with the cookie only; if that fails it
stores the token from the response body in `localStorage`
(`sharekart_token`) and sends it as `Authorization: Bearer` on
every API call. Cookie mode stores no token. Trade-off: a token in
`localStorage` is readable by page JavaScript, so an XSS bug could
steal it — mitigated by systematic output escaping and the
60-minute expiry, and accepted only where the cookie cannot work.
The proper fix is a custom domain (e.g. `app.example.com` +
`api.example.com`, same-site), after which the cookie becomes
first-party and the fallback never triggers.

Sign-out is `POST /auth/logout`, which clears the cookie; the
frontend also drops any fallback token locally. The JWT is
stateless, so it cannot be revoked server-side; it expires within
the hour regardless. Local development over plain http falls back to
`SameSite=Lax` without `Secure` (browsers reject `SameSite=None`
without it) — serve the frontend from `http://127.0.0.1:5500` so it
is same-site with the API on `127.0.0.1:8000`.

## Profile pictures

Users can upload a profile picture from Edit profile. The browser
centre-crops and shrinks it to 256×256 WebP/JPEG (typically 10–40 KB) before
uploading, and the API re-validates the type, size (max 150 KB decoded)
and actual image bytes before storing it as a data URL in
`user_profiles.avatar`. Why not files on disk? The free Render
filesystem is ephemeral — uploads would vanish on every restart. A small
data URL in PostgreSQL survives and needs no extra service. The
scale-up path is object storage (S3/Cloudinary) with only the URL kept
in the same column — which is exactly how Google sign-in pictures are
stored (an `https://` URL from Google). The upload endpoint accepts
data URLs only, never arbitrary URLs.

## Item photos

An offer (or community request) can carry one optional photo. The
browser centre-crops it to 4:3 and produces two WebP/JPEG images
(WebP where the browser supports encoding it, JPEG otherwise) before upload:
a thumbnail (~400×300, shown on cards and Tracking) and a full image
(~900×675, shown in the item detail sheet). Both are stored as data
URLs in `posts.image_thumb` / `posts.image`, for the same reason as
profile pictures: the free Render disk is ephemeral, and small data
URLs in PostgreSQL survive restarts with no extra service. The API
re-validates type, decoded size (thumbnail max 80 KB, full max
350 KB) and magic bytes, and accepts data URLs only, never arbitrary
URLs.

Payload discipline: list endpoints return only `image_thumb`, and the
full-image column is deferred so it is not even read from the database
for a feed page. The detail sheet shows the thumbnail instantly, then
fetches the full image from `GET /posts/{id}/image` (authenticated;
community items require active membership, same as their listing) and
caches it for the session. At ~30–100 KB per photo, even 1,000 items
is roughly 100 MB — fine on the free database. The scale-up path is
object storage (S3/Cloudinary) with URLs in the same columns. There
is no image moderation yet; that is future work before any public
launch beyond a college demo.

## Profile location and distance sorting

Location lives on the **profile**, marketplace-style (like a seller
location on OLX) — there is no map page and no Nearby tab, but a
profile can carry a small approximate-area map (below). Two
separate things, both user-controlled:

- **Location label (public text).** The user types an area/city
  ("Naduvannur, Kozhikode") in Profile → Location. It is stored in
  `user_profiles.location` (the original column, reused — no duplicate
  column), validated to at most 80 characters with whitespace
  collapsed, exposed as `location_label` on profile payloads and
  `author_location_label` on post payloads, and escaped wherever it
  is rendered. It shows with a pin icon on the public profile, on
  item cards (home, community, profile) and in the item detail
  sheet. On someone else's profile header the label is joined by
  "~X km away" when both viewer and owner opted into distance
  sharing (`distance_km` on the profile payload, null otherwise).
  Empty means nothing is shown — no clutter. Clearing the
  field removes it; omitting it from `PATCH /me/profile` leaves it
  unchanged.
- **Approximate point (opt-in, for distance + profile map).** "Use my
  current location" in the same card shares a coarse point so cards
  can show "~2.3 km away", the feed can sort Nearest, and the user's
  profile shows a mini map of the approximate area (a ~800 m circle
  on Leaflet/OpenStreetMap, lazy-loaded only on the profile page
  when a map is needed; the owner sees the same map as a preview in
  their Location card). The Location card and privacy policy state
  this plainly before the user opts in. Privacy is enforced
  on the server, not just promised in the UI:
  - **Off by default, opt-in only.** Nothing is stored until the user
    turns sharing on. The browser is asked for device location only
    on a tap, never on page load.
  - **Coarse only.** Coordinates are rounded to 2 decimal places
    (a ~1 km grid) in the browser and again on the server before
    storage (`user_profiles.approx_lat/approx_lng`). Exact device
    coordinates are never stored and never returned by any endpoint;
    the coarse point is returned on a profile only when its owner
    opted in (that is what draws the mini map), and is null otherwise.
    Turning sharing off **deletes** the stored point. The label is
    independent: turning distance sharing off does not clear it.
  - **Caller coordinates are not stored.** The feed's
    `sort=nearest` coarsens the caller's point the same way and uses
    it only for that request; without coordinates it falls back to
    the caller's saved point, and with neither it returns 422 rather
    than guessing. On the default Newest sort, a saved point still
    produces distance badges on cards (ordering unchanged).
  - **Distances are haversine** on the coarse points, rounded to
    0.1 km — approximate by design. Owners without a shared area
    sort last under Nearest.

`GET /nearby` remains as an API (opted-in users near a point, with
coarse point, distance, location label and item summaries) even
though the full map page was removed: the distance machinery is the
same, keeping it costs nothing, and a future client can build on it.
Leaflet 1.9.4 (pinned + SRI) and OpenStreetMap tiles are used only
for the profile mini map, loaded lazily; if the CDN is unreachable
the map card is dropped and the location label line remains.

- **Scale-up path:** PostGIS `geography` column + GiST index and
  `ST_DWithin`/`ST_Distance` server-side, replacing the
  bounding-box + Python haversine. The API shape would not change.

## Trust score

Lending runs on trust, so every member carries a reputation score
**derived from their completed transaction history** — never a
stored counter that can drift from what actually happened
(`trust_for_users` in `backend/main.py`). Only transactions both
sides confirmed count: a lend/rent finishes when the owner confirms
the return (`returned`), a giveaway when the owner marks the
handover (`completed`). Points:

| Event | Who | Points |
|---|---|---|
| Completed lend/rent | lender and borrower | +10 each |
| On-time return (borrower's mark-returned time ≤ due date) | borrower | +5 |
| Approved extension, loan then completed | borrower | +3 |
| Giveaway completed | giver / receiver | +15 / +5 |
| Late return | borrower | −5, once per loan |
| Profile complete (photo + area label) | — | +5 once |
| Google-linked (verified email) | — | +5 once |

**Anti-farming:** per pair of users, only their **first** completed
transaction earns transaction points — lending the same book back
and forth to a friend cannot inflate a score, in either direction.
The late penalty is the one exception: it always applies, because
being late is late whoever it was to. Starter points are unaffected
by the pair rule, and the total never goes below zero.

**Levels** (badge label; points are the detail): 🌱 New member
0–19, ⭐ Trusted 20–49, 🛡 Highly trusted 50–99, 👑 Community
pillar 100+. A brand-new user is a "New member", never low-trust —
no history is not bad history, which avoids the cold-start trap
where newcomers can never get chosen.

**Where it shows:** badge next to the owner's name on item cards,
owner trust line in the item detail sheet, and on the profile
header with the record behind it ("35 trust points · 4 completed
shares · 100% on-time returns"). Payloads carry
`author_trust_points`/`author_trust_level` on posts and
`trust_points`/`trust_level`/`completed_count`/`on_time_rate` on
profiles. The feed sort is a Flipkart/Amazon-style **Sort** chip blended
into the All/Lend/Rent/Giveaway filter-chip row (same size and
shape, icon + "Sort", a dot marks a non-default sort or item
type); it opens a bottom sheet on phones / dropdown on desktop
with two radio sections — **Item type** (All/Lend/Rent/Giveaway,
synced two-way with the filter chips) and **Sort by** — **Newest**,
**Nearest**, **Most trusted** (`GET /posts?sort=trusted`, owner
score descending, newest breaking ties), **Price: Low to High**
and **Price: High to Low** (`sort=price_asc|price_desc`; lend and
giveaway posts have no price and count as free). The sort choice
persists across visits. In Messages, tapping a person's avatar or
name (list or chat header) opens their profile — payloads carry
`other_id` for this — while the rest of the row opens the chat.
Communities switch with a segmented My communities / Discover
control (sliding thumb, count badges). Scores are computed
in a constant number of grouped queries per page (no N+1); at real
scale this becomes a materialised score updated on transaction
completion, with the same formula.

This is the Airbnb/eBay reputation idea adapted to lending:
two-sided confirmation makes the underlying events hard to fake,
the pair rule stops collusion farming, and generosity (giveaways)
is weighted highest because it is the behaviour the community most
wants to reward.

## Google sign-in

Optional and dormant until configured: without `GOOGLE_CLIENT_ID` the
login/register pages show no Google button and `POST /auth/google`
returns 503. To switch it on:

1. Go to [Google Cloud Console](https://console.cloud.google.com/) and
   create a project (any name, e.g. "ShareKart").
2. **APIs & Services → OAuth consent screen**: choose **External**, fill
   in the app name and your email, save. (While the app is in "Testing"
   mode only listed test users can sign in; publish it when ready —
   basic profile/email scopes need no Google verification review.)
3. **APIs & Services → Credentials → Create credentials → OAuth client
   ID**, application type **Web application**.
4. Under **Authorized JavaScript origins** add both:
   - `https://sharekart.onrender.com`
   - `http://localhost:5500` (for local development)
5. No redirect URI is needed — this uses the Google Identity Services
   button flow, not a redirect flow.
6. Copy the **Client ID** and set it as `GOOGLE_CLIENT_ID` in the
   Render dashboard for the `sharekart-api` service (Environment tab),
   then redeploy/restart the API. Locally, put it in `backend/.env`.

The Client ID is public by design — it identifies the app to Google and
is sent to every browser. There is **no client secret** in this flow;
never create or share one for ShareKart. How it works: Google's button
gives the browser an ID token, the browser sends it to
`POST /auth/google`, and the server verifies the signature, audience
(our client ID), issuer and expiry with the `google-auth` library
before trusting the verified email. A verified email matching an
existing account signs into that account and records Google's
subject id (`google_sub`) on first link — and, like regular
websites, the existing password keeps working, so both sign-in
methods work on the same account. Honest trade-off: registration
does not verify email, so if someone pre-registered an address
that is not theirs, their password still works after the real
owner links Google. Regular sites prevent that with email
verification at signup; that is future work here, and this
usability-first behaviour was a deliberate choice. A new email
creates an account with no usable password (`has_password` false)
and the Google profile picture as its avatar. Manual login on
such an account says so ("This account uses Google sign-in…")
instead of a generic "invalid password", and the owner can add
email/password sign-in any time: sign in with Google, then set a
password in Profile → Account settings (collapsed row at the
bottom of your own profile; `POST /me/password`,
session-authenticated, rate-limited). After that, either sign-in
method works.

## Tests

```bash
cd backend
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests/ -v
```

Tests run the real app (FastAPI `TestClient`) against a throwaway SQLite
database and cover the tracking lifecycle, permissions, invalid
transitions, pagination, rate limiting, and response headers. No production data or secrets are touched.

## Deployment (Render + Neon)

Two Render services, described in `render.yaml`:

| Service         | Type   | Source      | Build / start                                                        |
| --------------- | ------ | ----------- | -------------------------------------------------------------------- |
| `sharekart`     | static | `frontend/` | publish as-is, no build step                                          |
| `sharekart-api` | Python | `backend/`  | `pip install -r requirements.txt`, then `uvicorn main:app --host 0.0.0.0 --port $PORT` |

- The API needs `DATABASE_URL` (Neon) and `SECRET_KEY` set in its Render
  **Environment** tab. `/healthz` is the health-check path.
- The live services were created by hand in the dashboard; `render.yaml`
  documents them. Don't apply it as a fresh Blueprint while they exist,
  or Render creates duplicates.
- **Database changes:** `create_all()` creates missing tables but never
  alters existing ones. The `ensure_*` helpers in `main.py` run at
  startup and add newer columns (`borrow_requests` tracking fields,
  `posts` image fields, `users.google_sub`, `users.has_password` —
  backfilled as `google_sub IS NULL`, so Google-linked accounts
  conservatively start as "no password"; anyone who had set one
  after linking under the old policy is mislabelled until they set
  it again, though the password itself keeps working) with
  `ADD COLUMN IF NOT EXISTS`, and widen `total_price` to
  `NUMERIC(12, 2)` once (PostgreSQL only, safe to re-run, no data
  loss). Future schema changes should follow the same pattern or move
  to Alembic.
- **Frontend caching:** pages load `js/script.js?v=<version>` and
  versioned CSS the same way. Bump that version string on every page
  whenever `script.js` or a stylesheet changes, or browsers may keep
  serving the old file.

## Tracking state machine

Every borrow request (`borrow_requests` row) moves through these stages.
Only the named person may perform each action; anything else is rejected
(403 wrong person, 409 wrong stage).

```text
                 approve (owner)        handover (owner)
  pending  ───────────────────▶ approved ─────────────▶ active
     │                             │                        │  ▲
     │ decline (owner)             │ cancel (requester)     │  │ request/approve/
     ▼                             ▼                        │  │ decline/cancel
  declined                      cancelled                   │  │ extension
                                                           ▼  │
                              mark_returned (borrower)  return_pending
                              active ──────────────────▶     │
                                                           │ confirm_return (owner)
                              return (owner, one-step)     ▼
                              active ──────────────────▶ returned

  Giveaway: approved ──handover (owner)──▶ completed   (nothing to return)
```

Each stage stamps a timestamp used by the tracking page timeline:
`approved_at`, `handed_over_at`, `due_at`, `returned_at`, `completed_at`.

- **Request** (lend/rent): the borrower proposes
  `requested_duration_days` (1–90) and sees the live rent total.
  Giveaways have no period.
- **Approve** (lend/rent): the owner may counter with `duration_days`;
  without one, the borrower's proposal stands (default 7 for old
  requests). For rent, `total_price = price × duration_days` is frozen
  at approval. If the owner adjusted the days, Tracking shows both the
  requested and agreed periods — there is no separate borrower
  accept step (deliberate simplification; borrower can cancel before
  handover).
- **Handover** (lend/rent): `due_at = handed_over_at + duration_days`.
  Giveaways go straight to `completed`.
- **Extension**: on an active loan the borrower requests
  `extension_days` (1–90, one pending at a time, total loan capped at
  180 days); the owner approves (due date and rent total grow) or
  declines; the borrower can cancel a pending request.
- **Two-step return**: borrower `mark_returned` → `return_pending`
  (item still `lent`), owner `confirm_return` → `returned` (item
  `open` again). The owner also keeps one-step `return` from `active`
  for items handed back offline.
- **Overdue** is derived, not stored: `is_overdue` is true when a
  request is `active`/`return_pending` and `due_at` is in the past.
  Tracking cards show the due countdown and extension state; there is
  no notifications backend, so due-soon/overdue surface in Tracking
  (and Messages status), not push/email.
- The post's own status follows along: `open → reserved` (approved) →
  `lent`/`given` (handed over) → `open` again (returned), and back to
  `open` if an approved request is cancelled.

## Main API endpoints

Auth: `POST /auth/register`, `POST /auth/login`, `POST /auth/logout`,
`GET /auth/config`, `POST /auth/google` (503 until configured),
`GET /me` (all other endpoints need the session cookie or a Bearer
token; cookie-authenticated mutations also need the
`X-ShareKart-Client: web` header).

| Area        | Endpoints |
| ----------- | --------- |
| Health      | `GET /healthz`, `GET /db-check` |
| Posts       | `POST /posts`, `GET /posts?terms=&q=&sort=newest\|nearest\|trusted\|price_asc\|price_desc`, `GET /posts/{id}/image`, `DELETE /posts/{id}` |
| Communities | `POST/GET /communities`, `POST /communities/{id}/join`, `GET/PATCH /communities/{id}/requests`, `POST/GET /communities/{id}/posts`, `GET /communities/{id}/members` |
| Requests    | `POST /posts/{id}/requests` (`requested_duration_days`), `GET /me/requests`, `PATCH /requests/{id}` with `{"action": "approve\|decline\|handover\|return\|cancel\|mark_returned\|confirm_return\|request_extension\|approve_extension\|decline_extension\|cancel_extension", "duration_days": 7, "extension_days": 3}` |
| Help offers | `POST/GET /posts/{id}/offers`, `GET /me/offers` |
| Chat        | `GET/POST /requests/{id}/messages`, `GET/POST /offers/{id}/messages` |
| Profiles    | `GET /users/{id}`, `PATCH /me/profile`, `PUT /me/avatar`, `POST /me/password`, `GET /users/{id}/posts` |
| Location    | `PATCH /me/profile` (`location_label`), `GET/PUT /me/location`, `GET /nearby?lat=&lng=&radius_km=`, `GET /posts?sort=nearest&lat=&lng=` |

Full interactive documentation is at `/docs` on the running API.

## Production checklist: what is done, what is platform, what is future

ShareKart runs on one free Render instance with a Neon database.
The 32-item "production ready" checklist was worked through item by
item; the full audit lives with the project documentation. Summary
of the interesting decisions:

**Done in code**

- **Caching (#1, honest equivalent):** no Redis service exists on
  this setup, so the feed's first page and the community list are
  served from a small in-process TTL cache (45 s) behind a
  get/set/invalidate interface — that interface is the seam where
  Redis/Upstash drops in if the API ever runs on several instances.
  Keys include the viewer (payloads carry viewer-specific fields)
  and every relevant write invalidates immediately, so a new post
  appears at once. It is an in-memory cache, not Redis, and resets
  on restart like the rate limiter.
- **WebP photos (#4)** where the browser can encode it, JPEG
  fallback; **lazy-loaded** images throughout (#3).
- **Brotli compression (#7)** when the browser offers it, gzip
  fallback, small responses uncompressed.
- **Optimistic UI (#9)** on tracking/message actions and chat send,
  with exact rollback + error toast on failure; **page transitions
  (#13)** via CSS View Transitions with a reduced-motion opt-out.
- **Secure cookies (#19):** httpOnly session cookie + CSRF header
  guard, with a Bearer-token fallback only where the browser
  blocks the cross-site cookie (Safari; see "Sessions" above).
- **Request IDs (#28/#32 lite):** every response carries
  `X-Request-ID` (incoming honoured, else generated) and every JSON
  log line includes it with `duration_ms` — correlation and p95
  reading from logs, honestly not OpenTelemetry.
- **Timeouts (#24/#29):** 60 s frontend fetch timeout; server-side
  DB connect timeout (10 s), pool timeout (10 s) and a 15 s
  per-transaction `statement_timeout` via `SET LOCAL` (the safe form
  behind Neon's PgBouncer transaction pooling, where plain `SET`
  leaks between clients and `options=-c` can be refused).

**Platform features, not app code (concrete paths)**

- **Backups (#26):** Neon point-in-time restore / branching in the
  Neon console (restore window depends on plan). Nothing to build;
  the app's job is not corrupting data in the first place.
- **Rollbacks (#31):** Render keeps deploy history — redeploy the
  previous deploy from the service's Events page, or revert the
  commit in GitHub and let auto-deploy run. Automated rollback
  (health-gated promotion) needs paid pipeline machinery.
- **Horizontal scaling + load balancing (#20/#23):** Render paid
  plans run multiple instances behind its load balancer
  automatically. The app is ready for it: stateless sessions
  (signed cookie JWT, no server session store), `/healthz`, and
  structured logs. The two per-instance exceptions — rate limiter
  and TTL cache — become Redis-backed at that point (see above).
- **Job queue (#21):** there is no heavy background work (no email
  sending, image processing or reports; resizing happens in the
  browser). When such work exists, a queue (e.g. a Render background
  worker + Redis) is the path; building one now would be ceremony.
- **Circuit breakers (#24):** the only request-time dependency is
  Neon; `pool_pre_ping`, connect/statement timeouts and `/db-check`
  cover failing fast. A breaker library earns its place when there
  are third-party APIs to protect against.
- **OpenTelemetry (#28):** needs a collector and trace storage the
  free tier cannot host; request IDs + structured logs cover the
  debugging need at this traffic.

**Still future work:** image moderation, email verification /
password reset, formal RBAC framework (role/ownership checks already
enforced server-side), idempotency keys (duplicate requests/offers
already rejected by uniqueness checks), object storage for photos.
