"""Regression tests for the 2026-12-28 audit fixes.

Each test pins a defect that was reproduced against the pre-fix code:
double-booking via declining a pending request, spoofable
X-Forwarded-For rate limiting, Google account squatting, unbounded
cache, chat truncation, mine-filter pagination, price/whitespace
validation, 422 input echo, search wildcards, compression q-values,
429 responses without CORS headers, and oversized bodies.
"""

import main
import models
from conftest import act, make_post, make_request, make_user
from database import SessionLocal

CSRF = {"X-ShareKart-Client": "web"}


def test_declining_pending_request_does_not_reopen_reserved_item(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, a = make_user(client, "A", "a@example.com")
    _, b = make_user(client, "B", "b@example.com")
    _, d = make_user(client, "D", "d@example.com")
    post = make_post(client, owner)
    req_a = make_request(client, a, post["id"])
    req_b = make_request(client, b, post["id"])

    assert act(client, owner, req_a["id"], "approve").status_code == 200
    # Declining B's still-pending request must not release A's item.
    assert act(client, owner, req_b["id"], "decline").status_code == 200

    feed = client.get("/posts", headers=d).json()
    assert post["id"] not in [p["id"] for p in feed]
    assert client.post(f"/posts/{post['id']}/requests",
                       json={"message": "me too"},
                       headers=d).status_code == 409
    # And cancelling the APPROVED request does release it.
    assert act(client, a, req_a["id"], "cancel").status_code == 200
    feed = client.get("/posts", headers=d).json()
    assert post["id"] in [p["id"] for p in feed]


def test_rate_limit_uses_last_forwarded_for_entry(client):
    make_user(client, "Victim", "victim@example.com")
    main.reset_auth_rate_limits()
    # Rotating the client-supplied first entry must not bypass: the
    # proxy-appended last entry is the real (here: same) address.
    codes = []
    for i in range(35):
        response = client.post(
            "/auth/login",
            json={"email": "victim@example.com", "password": "wrong"},
            headers={"X-Forwarded-For": f"1.2.3.{i}, 9.9.9.9"})
        codes.append(response.status_code)
    assert codes.count(429) == 5
    # 429 responses carry CORS headers so the browser can read them.
    response = client.post(
        "/auth/login",
        json={"email": "victim@example.com", "password": "wrong"},
        headers={"X-Forwarded-For": "9.9.9.9",
                 "Origin": "https://sharekart.onrender.com"})
    assert response.status_code == 429
    assert response.headers.get("access-control-allow-origin") == \
        "https://sharekart.onrender.com"
    assert response.headers.get("x-request-id")
    main.reset_auth_rate_limits()


def test_google_link_keeps_password_and_binds_sub(client, monkeypatch):
    # Policy changed at Aswanth's request (like regular websites):
    # linking Google keeps the existing password. Known trade-off
    # pinned here: without email verification at signup, someone
    # who pre-registered the victim's email keeps password access
    # after linking. Email verification is the future fix.
    make_user(client, "Squatter", "victim@gmail.com")
    claims = {"iss": "https://accounts.google.com",
              "email": "victim@gmail.com", "email_verified": True,
              "name": "Victim", "sub": "victim-sub"}
    monkeypatch.setattr(main, "GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(main, "verify_google_credential",
                        lambda credential: claims)
    assert client.post("/auth/google",
                       json={"credential": "fake"}).status_code == 200
    # The pre-existing password still works alongside Google.
    assert client.post("/auth/login", json={
        "email": "victim@gmail.com",
        "password": "test-password-123"}).status_code == 200
    # A different Google account with the same email is rejected.
    claims["sub"] = "someone-else"
    assert client.post("/auth/google",
                       json={"credential": "fake"}).status_code == 401


def test_cache_is_capped(client):
    cache = main.TTLCache()
    cache.max_entries = 10
    for i in range(50):
        cache.set(f"posts:1::{i}", [i])
    assert len(cache._store) == 10
    assert cache.get("posts:1::49") == [49]


def test_chat_returns_latest_200_messages(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    borrower_id, borrower = make_user(client, "B", "b@example.com")
    post = make_post(client, owner)
    req = make_request(client, borrower, post["id"])
    db = SessionLocal()
    for i in range(205):
        db.add(models.Message(request_id=req["id"],
                              sender_id=borrower_id, body=f"m{i}"))
    db.commit()
    db.close()
    messages = client.get(f"/requests/{req['id']}/messages",
                          headers=owner).json()
    assert len(messages) == 200
    assert messages[0]["body"] == "m5"
    assert messages[-1]["body"] == "m204"


def test_mine_filter_applies_before_pagination(client):
    _, creator = make_user(client, "Creator", "creator@example.com")
    _, joiner = make_user(client, "Joiner", "joiner@example.com")
    for i in range(55):
        client.post("/communities",
                    json={"name": f"Aaa {i:02d}", "kind": "club"},
                    headers=creator)
    zzz = client.post("/communities",
                      json={"name": "Zzz club", "kind": "club"},
                      headers=creator).json()
    client.post(f"/communities/{zzz['id']}/join", headers=joiner)
    mine = client.get("/communities?mine=true&limit=50",
                      headers=joiner).json()
    assert [c["name"] for c in mine] == ["Zzz club"]


def test_price_and_whitespace_validation(client):
    _, headers = make_user(client, "Owner", "owner@example.com")
    for price in (0, -5, 1e20, 19.999):
        response = client.post("/posts", json={
            "title": "Bike", "terms": "rent", "price": price},
            headers=headers)
        assert response.status_code == 422, (price, response.text)
    assert client.post("/posts", json={
        "title": "   ", "terms": "lend"},
        headers=headers).status_code == 422
    assert client.post("/auth/register", json={
        "name": "   ", "email": "blank@example.com",
        "password": "test-password-123"}).status_code == 422
    ok = client.post("/posts", json={
        "title": "Bike", "terms": "rent", "price": 19.99},
        headers=headers)
    assert ok.status_code == 201
    assert ok.json()["price"] == 19.99


def test_validation_errors_do_not_echo_input(client):
    secret = "x" * 129
    response = client.post("/auth/register", json={
        "name": "A", "email": "a@example.com", "password": secret})
    assert response.status_code == 422
    assert secret not in response.text


def test_search_wildcards_are_literal(client):
    _, headers = make_user(client, "Owner", "owner@example.com")
    make_post(client, headers, title="Plain drill")
    assert client.get("/posts?q=%25", headers=headers).json() == []
    assert len(client.get("/posts?q=drill", headers=headers).json()) == 1


def test_compression_respects_q_zero(client):
    response = client.get("/openapi.json", headers={
        "Accept-Encoding": "br;q=0, gzip;q=0"})
    assert "content-encoding" not in response.headers
    response = client.get("/openapi.json", headers={
        "Accept-Encoding": "br;q=0, gzip"})
    assert response.headers.get("content-encoding") == "gzip"


def test_oversized_body_rejected(client):
    response = client.post("/auth/login", content=b"x" * (1024 * 1024 + 1),
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 413


def test_logout_requires_csrf_header_even_with_authorization(client):
    make_user(client, "Owner", "owner@example.com")
    login = client.post("/auth/login", json={
        "email": "owner@example.com", "password": "test-password-123"})
    assert login.status_code == 200
    # Cookie is in the jar; a garbage Authorization header must not
    # exempt the CSRF check.
    response = client.post("/auth/logout",
                           headers={"Authorization": "Bearer garbage"})
    assert response.status_code == 403
    assert client.post("/auth/logout", headers=CSRF).status_code == 200
