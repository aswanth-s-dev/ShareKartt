"""Tests for the engineering-checklist pass: pagination, rate
limiting, gzip, security headers, and the N+1 fix.

The point of several of these is backward compatibility: list
responses must keep exactly the same shape as before, so the
existing frontend keeps working unchanged.
"""

from sqlalchemy import event

import main
from conftest import make_post, make_request, make_user
from database import engine

POST_KEYS = {
    "id", "kind", "title", "description", "terms", "price", "status",
    "created_at", "author_name", "author_avatar", "author_id", "community_id",
    "is_mine", "offer_count", "i_offered", "i_requested", "distance_km", "image_thumb",
    "author_location_label", "author_trust_points", "author_trust_level",
}


def test_pagination_limit_offset_and_shape(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, viewer = make_user(client, "Viewer", "viewer@example.com")
    ids = [make_post(client, owner, title=f"Item number {i}")["id"]
           for i in range(5)]

    # Default page: everything, newest first, same keys as before
    response = client.get("/posts", headers=viewer)
    assert response.status_code == 200
    posts = response.json()
    assert [p["id"] for p in posts] == list(reversed(ids))
    assert set(posts[0].keys()) == POST_KEYS
    assert posts[0]["author_name"] == "Owner"
    assert posts[0]["is_mine"] is False
    assert posts[0]["i_requested"] is False

    # limit/offset slice the same ordered list
    page1 = client.get("/posts?limit=2&offset=0", headers=viewer).json()
    page2 = client.get("/posts?limit=2&offset=2", headers=viewer).json()
    page3 = client.get("/posts?limit=2&offset=4", headers=viewer).json()
    assert [p["id"] for p in page1 + page2 + page3] == list(reversed(ids))

    # Out-of-bounds values are rejected, not silently accepted
    assert client.get("/posts?limit=0", headers=viewer).status_code == 422
    assert client.get("/posts?limit=1000", headers=viewer).status_code == 422
    assert client.get("/posts?offset=-1", headers=viewer).status_code == 422


def test_my_requests_pagination(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, borrower = make_user(client, "Borrower", "borrower@example.com")
    for i in range(3):
        post = make_post(client, owner, title=f"Thing {i}")
        make_request(client, borrower, post["id"])

    all_rows = client.get("/me/requests", headers=borrower).json()
    assert len(all_rows) == 3
    first = client.get("/me/requests?limit=1", headers=borrower).json()
    rest = client.get("/me/requests?limit=2&offset=1", headers=borrower).json()
    assert [r["id"] for r in first + rest] == [r["id"] for r in all_rows]
    assert client.get("/me/requests?limit=0",
                      headers=borrower).status_code == 422


def test_post_list_query_count_is_constant(client):
    """The N+1 regression test: listing posts must not cost more
    queries just because there are more posts."""
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, viewer = make_user(client, "Viewer", "viewer@example.com")
    for i in range(10):
        make_post(client, owner, title=f"Gadget {i}")

    statements = []

    def count(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        response = client.get("/posts", headers=viewer)
    finally:
        event.remove(engine, "before_cursor_execute", count)

    assert response.status_code == 200
    assert len(response.json()) == 10
    # A constant handful: auth, saved point, posts-with-authors,
    # batched i_requested, author card info, and trust scores
    # (starter flags + completed transactions, both grouped).
    # The old code needed 1 + 10 (authors) + 10 (i_requested)
    # = 21 for this page, growing with every post.
    assert len(statements) <= 8, statements


def test_auth_rate_limit(client, monkeypatch):
    monkeypatch.setattr(main, "AUTH_RATE_LIMIT_MAX", 3)
    main.reset_auth_rate_limits()

    bad_login = {"email": "nobody@example.com", "password": "wrong-password"}
    for _ in range(3):
        assert client.post("/auth/login", json=bad_login).status_code == 401

    response = client.post("/auth/login", json=bad_login)
    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) >= 1
    assert "Too many attempts" in response.json()["detail"]

    # Register shares the same per-IP budget
    assert client.post("/auth/register", json={
        "name": "Late", "email": "late@example.com",
        "password": "test-password-123",
    }).status_code == 429

    # Non-auth endpoints are not rate limited
    assert client.get("/healthz").status_code == 200

    # After the window is forgotten, auth works again
    main.reset_auth_rate_limits()
    assert client.post("/auth/login", json=bad_login).status_code == 401


def test_security_headers(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    # HSTS only over HTTPS; the test client speaks plain HTTP
    assert "Strict-Transport-Security" not in response.headers

    # Behind Render's TLS proxy the header appears
    response = client.get("/healthz",
                          headers={"X-Forwarded-Proto": "https"})
    assert "max-age=" in response.headers["Strict-Transport-Security"]


def test_gzip_compression(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    # Enough content that the JSON body passes the 500-byte minimum
    for i in range(8):
        make_post(client, owner,
                  title=f"A reasonably long item title number {i} for size")

    response = client.get("/posts", headers={
        **owner, "Accept-Encoding": "gzip",
    })
    assert response.status_code == 200
    assert response.headers.get("content-encoding") == "gzip"
    # httpx decompresses transparently; the data is intact
    assert len(response.json()) == 8
