"""Second checklist pass: TTL cache, Brotli, request IDs, and
httpOnly cookie sessions with the CSRF header guard.
"""

import main
from conftest import make_post, make_request, make_user

CSRF = {"X-ShareKart-Client": "web"}


# ---------------------------------------------------------
# In-process TTL cache (the free-tier stand-in for Redis)
# ---------------------------------------------------------

def test_feed_cache_serves_repeats_and_invalidates_on_write(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, viewer = make_user(client, "Viewer", "viewer@example.com")
    make_post(client, owner, title="First item")

    first = client.get("/posts", headers=viewer).json()
    assert [p["title"] for p in first] == ["First item"]
    hits_before = main.cache.hits
    second = client.get("/posts", headers=viewer).json()
    assert second == first
    assert main.cache.hits > hits_before, "repeat read should hit the cache"

    # A new post must appear immediately, not after the TTL.
    make_post(client, owner, title="Second item")
    titles = [p["title"] for p in client.get("/posts", headers=viewer).json()]
    assert titles == ["Second item", "First item"]


def test_feed_cache_is_per_viewer_and_request_invalidates(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, borrower = make_user(client, "Borrower", "borrower@example.com")
    post = make_post(client, owner)

    # Warm both viewers' cached feeds.
    owner_view = client.get("/posts", headers=owner).json()
    borrower_view = client.get("/posts", headers=borrower).json()
    assert owner_view[0]["is_mine"] is True
    assert borrower_view[0]["is_mine"] is False
    assert borrower_view[0]["i_requested"] is False

    make_request(client, borrower, post["id"])
    refreshed = client.get("/posts", headers=borrower).json()
    assert refreshed[0]["i_requested"] is True


def test_community_list_cache_invalidates_on_join(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, member = make_user(client, "Member", "member@example.com")
    community = client.post("/communities", json={
        "name": "Test College", "kind": "college",
    }, headers=owner).json()

    before = client.get("/communities", headers=member).json()
    assert before[0]["member_count"] == 1
    assert before[0]["my_status"] is None
    hits_before = main.cache.hits
    client.get("/communities", headers=member)
    assert main.cache.hits > hits_before

    client.post(f"/communities/{community['id']}/join", headers=member)
    after = client.get("/communities", headers=member).json()
    assert after[0]["member_count"] == 2
    assert after[0]["my_status"] == "active"


def test_ttl_cache_expiry_and_prefix_invalidation():
    cache = main.TTLCache()
    cache.set("posts:1", [1], ttl=60)
    cache.set("posts:2", [2], ttl=-1)      # already expired
    cache.set("communities:1", [3], ttl=60)
    assert cache.get("posts:1") == [1]
    assert cache.get("posts:2") is None
    cache.invalidate("posts:")
    assert cache.get("posts:1") is None
    assert cache.get("communities:1") == [3]
    # Mutating a returned value must not poison the cached copy.
    cache.get("communities:1").append(99)
    assert cache.get("communities:1") == [3]


# ---------------------------------------------------------
# Brotli (with gzip fallback)
# ---------------------------------------------------------

def _big_feed(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    for i in range(8):
        make_post(client, owner,
                  title=f"A reasonably long item title number {i} for size")
    return owner


def test_brotli_compression(client):
    owner = _big_feed(client)
    response = client.get("/posts", headers={
        **owner, "Accept-Encoding": "br",
    })
    assert response.status_code == 200
    assert response.headers.get("content-encoding") == "br"
    # httpx decompresses transparently; the data is intact.
    assert len(response.json()) == 8


def test_brotli_preferred_and_gzip_fallback(client):
    owner = _big_feed(client)
    both = client.get("/posts", headers={
        **owner, "Accept-Encoding": "gzip, deflate, br",
    })
    assert both.headers.get("content-encoding") == "br"
    gzip_only = client.get("/posts", headers={
        **owner, "Accept-Encoding": "gzip",
    })
    assert gzip_only.headers.get("content-encoding") == "gzip"
    assert len(gzip_only.json()) == 8


def test_small_responses_uncompressed(client):
    response = client.get("/healthz", headers={"Accept-Encoding": "br"})
    assert response.status_code == 200
    assert "content-encoding" not in response.headers


# ---------------------------------------------------------
# Request IDs (correlation, tracing-lite)
# ---------------------------------------------------------

def test_request_id_generated_and_echoed(client):
    response = client.get("/healthz")
    request_id = response.headers.get("X-Request-ID")
    assert request_id and len(request_id) >= 16
    # Each request gets its own.
    other = client.get("/healthz").headers.get("X-Request-ID")
    assert other != request_id


def test_request_id_incoming_honoured_and_garbage_replaced(client):
    response = client.get("/healthz",
                          headers={"X-Request-ID": "demo-123_abc"})
    assert response.headers["X-Request-ID"] == "demo-123_abc"
    # Header-injection-shaped values are not echoed back.
    response = client.get("/healthz",
                          headers={"X-Request-ID": "bad id with spaces!"})
    assert response.headers["X-Request-ID"] != "bad id with spaces!"


# ---------------------------------------------------------
# httpOnly cookie sessions + CSRF header guard
# ---------------------------------------------------------

def _register(client, email="cookie@example.com"):
    return client.post("/auth/register", json={
        "name": "Cookie User", "email": email,
        "password": "test-password-123",
    })


def test_register_and_login_set_httponly_cookie(client):
    client.cookies.clear()
    response = _register(client)
    assert response.status_code == 201
    set_cookie = response.headers.get("set-cookie", "")
    assert "sharekart_session=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "Path=/" in set_cookie
    assert "Max-Age=3600" in set_cookie

    # Behind Render's TLS proxy the cookie is cross-site grade.
    client.cookies.clear()
    response = client.post("/auth/login", json={
        "email": "cookie@example.com", "password": "test-password-123",
    }, headers={"X-Forwarded-Proto": "https"})
    assert response.status_code == 200
    set_cookie = response.headers.get("set-cookie", "")
    assert "HttpOnly" in set_cookie
    assert "Secure" in set_cookie
    assert "SameSite=none" in set_cookie.lower().replace("samesite=none", "SameSite=none")


def test_cookie_auth_and_csrf_header_guard(client):
    client.cookies.clear()
    _register(client)   # sets the cookie in the client's jar

    # Cookie alone authenticates reads.
    me = client.get("/me")
    assert me.status_code == 200
    assert me.json()["email"] == "cookie@example.com"

    # Cookie-authenticated mutation WITHOUT the client header: CSRF.
    blocked = client.post("/posts", json={
        "title": "CSRF attempt", "terms": "lend",
    })
    assert blocked.status_code == 403

    # With the header (what the real frontend sends): allowed.
    allowed = client.post("/posts", json={
        "title": "Legit post", "terms": "lend",
    }, headers=CSRF)
    assert allowed.status_code == 201


def test_bearer_auth_still_works_without_csrf_header(client):
    _, headers = make_user(client, "Bearer", "bearer@example.com")
    client.cookies.clear()   # prove the header alone carries it
    assert client.get("/me", headers=headers).status_code == 200
    created = client.post("/posts", json={
        "title": "Bearer post", "terms": "lend",
    }, headers=headers)
    assert created.status_code == 201


def test_logout_clears_cookie_and_needs_csrf_header(client):
    client.cookies.clear()
    _register(client, "logout@example.com")
    assert client.get("/me").status_code == 200

    # Another site must not be able to sign you out.
    assert client.post("/auth/logout").status_code == 403
    assert client.get("/me").status_code == 200

    response = client.post("/auth/logout", headers=CSRF)
    assert response.status_code == 200
    assert "sharekart_session=" in response.headers.get("set-cookie", "")
    assert client.get("/me").status_code == 401


def test_google_login_sets_cookie(client, monkeypatch):
    monkeypatch.setattr(main, "GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(main, "verify_google_credential", lambda c: {
        "iss": "https://accounts.google.com",
        "email": "googler@example.com",
        "email_verified": True,
        "name": "Googler",
        "sub": "google-sub-googler",
    })
    client.cookies.clear()
    response = client.post("/auth/google", json={"credential": "fake"})
    assert response.status_code == 200
    assert "sharekart_session=" in response.headers.get("set-cookie", "")
    assert "HttpOnly" in response.headers["set-cookie"]
    # The cookie alone now authenticates.
    assert client.get("/me").json()["email"] == "googler@example.com"


def test_unauthenticated_still_401(client):
    client.cookies.clear()
    assert client.get("/me").status_code == 401
    assert client.get("/posts").status_code == 401
