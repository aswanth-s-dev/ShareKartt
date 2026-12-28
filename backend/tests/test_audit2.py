"""Second audit pass: bugs found by rechecking after the first fixes.

- Huge path ids / offsets overflowed the DB driver -> 500, not 404/422.
- The 1 MB body cap only read Content-Length; chunked bodies bypassed it.
- Rent total_price was NUMERIC(10,2): max price x days overflows it on
  Postgres (SQLite ignores precision, so the model width is asserted).
- Google tokens without a subject id linked accounts and skipped the
  different-account check.
- JSON true was accepted as duration_days=1 / price=1 (bool is an int).
- Communities Discover filtered page 1 client-side; now server-side.
- Conversation lists previewed the opening message forever; the API
  now returns the latest chat message for preview/sort.
"""

import main
import models
from conftest import make_user, make_post, make_request, act


def test_huge_ids_and_offsets_are_422_not_500(client):
    _, headers = make_user(client, "Owner", "owner@example.com")
    huge = "99999999999999999999"
    for url in (f"/posts/{huge}/image", f"/users/{huge}",
                f"/communities/{huge}/members",
                f"/requests/{huge}/messages",
                f"/posts?offset={huge}", f"/communities?offset={huge}",
                f"/me/requests?offset={huge}"):
        assert client.get(url, headers=headers).status_code == 422, url
    assert client.patch(f"/requests/{huge}", json={"action": "approve"},
                        headers=headers).status_code == 422
    assert client.delete(f"/posts/{huge}",
                         headers=headers).status_code == 422
    # Ordinary missing ids are still a clean 404.
    assert client.get("/users/9999", headers=headers).status_code == 404


def test_chunked_oversized_body_rejected(client):
    _, headers = make_user(client, "Owner", "owner@example.com")
    big = b'{"title":"' + b"x" * (2 * 1024 * 1024) + b'","terms":"lend"}'

    def gen():
        yield big

    # No Content-Length (streamed/chunked): the cap must count bytes.
    response = client.post(
        "/posts", content=gen(),
        headers={**headers, "Content-Type": "application/json"})
    assert response.status_code == 413
    # And a normal body still goes through the replay path intact.
    post = make_post(client, headers)
    assert post["title"] == "Test item"


def test_total_price_column_fits_max_rent(client):
    # 99,999,999.99/day x 90 days = 8,999,999,999.10 (12 digits).
    column = models.BorrowRequest.__table__.c.total_price
    assert column.type.precision >= 12
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, borrower = make_user(client, "Borrower", "borrower@example.com")
    post = make_post(client, owner, terms="rent", price="99999999.99")
    req = make_request(client, borrower, post["id"])
    response = act(client, owner, req["id"], "approve", duration_days=90)
    assert response.status_code == 200, response.text
    assert response.json()["total_price"] == 8999999999.10


def test_google_token_without_sub_rejected(client, monkeypatch):
    make_user(client, "Owner", "owner@example.com")
    monkeypatch.setattr(main, "GOOGLE_CLIENT_ID", "test-client")
    monkeypatch.setattr(main, "verify_google_credential", lambda cred: {
        "email": "owner@example.com", "email_verified": True,
        "name": "Owner",   # no "sub"
    })
    response = client.post("/auth/google", json={"credential": "x"})
    assert response.status_code == 401
    # The password was NOT invalidated by the rejected attempt.
    assert client.post("/auth/login", json={
        "email": "owner@example.com",
        "password": "test-password-123"}).status_code == 200


def test_bool_is_not_a_number(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, borrower = make_user(client, "Borrower", "borrower@example.com")
    assert client.post("/posts", json={
        "title": "Bool price", "terms": "rent", "price": True},
        headers=owner).status_code == 422
    post = make_post(client, owner)
    req = make_request(client, borrower, post["id"])
    assert act(client, owner, req["id"], "approve",
               duration_days=True).status_code == 422


def test_discover_filter_runs_before_pagination(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, other = make_user(client, "Other", "other@example.com")
    for name in ("Alpha Club", "Beta Club", "Gamma Club"):
        assert client.post("/communities", json={
            "name": name, "kind": "club"}, headers=owner).status_code == 201
    mine = client.get("/communities?mine=true", headers=owner).json()
    assert [c["name"] for c in mine] == ["Alpha Club", "Beta Club",
                                         "Gamma Club"]
    assert client.get("/communities?discover=true",
                      headers=owner).json() == []
    discover = client.get("/communities?discover=true&limit=2",
                          headers=other).json()
    assert [c["name"] for c in discover] == ["Alpha Club", "Beta Club"]
    page2 = client.get("/communities?discover=true&limit=2&offset=2",
                       headers=other).json()
    assert [c["name"] for c in page2] == ["Gamma Club"]


def test_conversation_list_carries_latest_message(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, borrower = make_user(client, "Borrower", "borrower@example.com")
    post = make_post(client, owner)
    req = make_request(client, borrower, post["id"])
    rows = client.get("/me/requests", headers=owner).json()
    assert rows[0]["last_message"] is None

    client.post(f"/requests/{req['id']}/messages",
                json={"body": "Can I pick it up Friday?"}, headers=borrower)
    client.post(f"/requests/{req['id']}/messages",
                json={"body": "Friday works"}, headers=owner)
    rows = client.get("/me/requests", headers=borrower).json()
    assert rows[0]["last_message"] == "Friday works"
    assert rows[0]["last_message_mine"] is False
    assert rows[0]["last_message_at"] is not None
    rows = client.get("/me/requests", headers=owner).json()
    assert rows[0]["last_message_mine"] is True
