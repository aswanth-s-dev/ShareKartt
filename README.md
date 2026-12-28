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
   |  fetch() with Authorization: Bearer <JWT>
   v
FastAPI API (backend/main.py)  -- SQLAlchemy -->  PostgreSQL (Neon)
```

- **Frontend** (`frontend/`): static pages — `index.html` (feed),
  `communities.html`, `messages.html` (chat per request/offer),
  `tracking.html` (borrowing / lending / history), `profile.html`,
  `login.html`, `register.html`. All logic is in `frontend/js/script.js`,
  organised in numbered sections, one per page. The login token (JWT) is
  kept in `localStorage` and sent as a Bearer header by the `api()`
  helper.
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
anywhere else it uses the deployed API. CORS in `main.py` allows the
Live Server origins and the deployed frontend.

### Environment variables

Set in `backend/.env` locally, and in the Render dashboard in production.
See `backend/.env.example`. **Never commit real values.**

| Variable       | What it is                                                                 |
| -------------- | -------------------------------------------------------------------------- |
| `DATABASE_URL` | PostgreSQL connection string from Neon, or `sqlite:///./sharekart.db` locally |
| `SECRET_KEY`   | Signs login tokens (JWTs). Generate: `python -c "import secrets; print(secrets.token_hex(32))"`. Changing it logs everyone out |
| `GOOGLE_CLIENT_ID` | Optional. Enables "Continue with Google" (see below). Public by design, not a secret; unset = feature off |

The API fails fast at startup with a clear message if `DATABASE_URL` or
`SECRET_KEY` is missing. `GOOGLE_CLIENT_ID` is the only optional one.

## Profile pictures

Users can upload a profile picture from Edit profile. The browser
centre-crops and shrinks it to 256×256 JPEG (typically 15–40 KB) before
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
browser centre-crops it to 4:3 and produces two JPEGs before upload:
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
existing account signs into that account (password login keeps
working); a new email creates an account with no usable password and
the Google profile picture as its avatar.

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
  alters existing ones. `ensure_tracking_columns()` and
  `ensure_post_image_columns()` in `main.py` run at startup and add
  newer columns (`borrow_requests` tracking fields, `posts` image
  fields) with `ADD COLUMN IF NOT EXISTS` (PostgreSQL only, safe to
  re-run, no data loss). Future schema changes should follow the same
  pattern or move to Alembic.
- **Frontend caching:** pages load `js/script.js?v=<version>`. Bump that
  version string on every page whenever `script.js` changes, or browsers
  may keep serving the old file.

## Tracking state machine

Every borrow request (`borrow_requests` row) moves through these stages.
Only the named person may perform each action; anything else is rejected
(403 wrong person, 409 wrong stage).

```text
                 approve (owner)        handover (owner)       return (owner)
  pending  ───────────────────▶ approved ─────────────▶ active ─────────────▶ returned
     │                             │                        (lend/rent)
     │ decline (owner)             │ cancel (requester)
     ▼                             ▼
  declined                      cancelled

  Giveaway: approved ──handover (owner)──▶ completed   (nothing to return)
```

Each stage stamps a timestamp used by the tracking page timeline:
`approved_at`, `handed_over_at`, `due_at`, `returned_at`, `completed_at`.

- **Approve** (lend/rent): the owner picks `duration_days` (1–90,
  default 7). For rent, `total_price = price × duration_days` is frozen
  at approval, so later post edits can't change an agreed rental.
- **Handover** (lend/rent): `due_at = handed_over_at + duration_days`.
  Giveaways go straight to `completed`.
- **Overdue** is derived, not stored: `is_overdue` is true when a request
  is `active` and `due_at` is in the past.
- The post's own status follows along: `open → reserved` (approved) →
  `lent`/`given` (handed over) → `open` again (returned), and back to
  `open` if an approved request is cancelled.

## Main API endpoints

Auth: `POST /auth/register`, `POST /auth/login`, `GET /auth/config`,
`POST /auth/google` (503 until configured), `GET /me`
(all other endpoints need the Bearer token).

| Area        | Endpoints |
| ----------- | --------- |
| Health      | `GET /healthz`, `GET /db-check` |
| Posts       | `POST /posts`, `GET /posts?terms=&q=`, `GET /posts/{id}/image`, `DELETE /posts/{id}` |
| Communities | `POST/GET /communities`, `POST /communities/{id}/join`, `GET/PATCH /communities/{id}/requests`, `POST/GET /communities/{id}/posts`, `GET /communities/{id}/members` |
| Requests    | `POST /posts/{id}/requests`, `GET /me/requests`, `PATCH /requests/{id}` with `{"action": "approve\|decline\|handover\|return\|cancel", "duration_days": 7}` |
| Help offers | `POST/GET /posts/{id}/offers`, `GET /me/offers` |
| Chat        | `GET/POST /requests/{id}/messages`, `GET/POST /offers/{id}/messages` |
| Profiles    | `GET /users/{id}`, `PATCH /me/profile`, `PUT /me/avatar`, `GET /users/{id}/posts` |

Full interactive documentation is at `/docs` on the running API.

## Deliberately not included / future work

ShareKart runs on one free Render instance with a Neon database, so
some common "production checklist" items were considered and
intentionally skipped. Knowing *why* matters more than ticking boxes:

- **Redis caching, horizontal scaling, load balancing, job queues,
  circuit breakers, OpenTelemetry tracing** — these solve problems of
  traffic and many instances. There is one free instance and a college
  project's traffic; each would add cost and moving parts for no
  measurable gain. The API is already stateless (JWT auth, no server
  sessions), so scaling out later is possible if it is ever needed.
- **Rate limiting is in-memory** (per IP, auth endpoints only). Correct
  for one instance; a shared store such as Redis is the answer if the
  API ever runs on several instances.
- **httpOnly secure cookies instead of a localStorage JWT** — the
  frontend and API are on different origins, so cookies would need
  `SameSite=None; Secure` plus CSRF protection. The current trade-off:
  a 60-minute token in `localStorage`, with all user text HTML-escaped
  in the frontend to prevent XSS token theft. Moving to cookies is
  future work if the two are ever served from one domain.
- **Image lazy-loading / WebP** — done in substance: profile pictures
  and item photos are resized/compressed in the browser before upload
  and rendered with `loading="lazy"`; item full images load only when
  the detail sheet opens. WebP encoding and object storage are the
  next step if photo volume ever makes data URLs in Postgres heavy.
  Image moderation is also future work.
- **Automated backups and rollbacks** — these are platform features
  (Neon point-in-time restore on paid plans; Render deploy history).
  Manual rollback today: in Render, open the service's Events/Deploys
  and redeploy the previous commit, or revert the commit in GitHub and
  let auto-deploy pick it up.
- **Optimistic UI and page transitions** — nice polish, but they add
  state-reconciliation complexity and risk for little user value now.
- **Formal RBAC framework** — authorization is already role- and
  ownership-based checks (community admin/member, post owner, request
  participant) enforced on the server. A framework would be ceremony
  at this size.
- **Idempotency keys** — duplicate borrow requests and help offers are
  already rejected by server-side uniqueness checks, which covers the
  double-submit case for this app's write endpoints.
- **Brotli compression** — GZip (built into Starlette) is enabled
  instead; Brotli's extra saving is small at this response size.
