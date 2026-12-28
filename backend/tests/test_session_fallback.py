"""Bearer-token fallback for browsers that block the cross-site
session cookie (Safari/iOS): every sign-in flow must return a token
the frontend can store and send as Authorization, and Bearer auth
must work with no cookie at all."""

CREDS = {"name": "Fallback User", "email": "fallback@example.com",
         "password": "test-password-123"}


def test_register_returns_token_usable_without_cookie(client):
    client.cookies.clear()
    response = client.post("/auth/register", json=CREDS)
    assert response.status_code == 201
    body = response.json()
    # Old fields unchanged for API clients.
    assert body["email"] == CREDS["email"]
    assert body["name"] == CREDS["name"]
    token = body["access_token"]
    assert token and body["token_type"] == "bearer"

    # Simulate Safari: cookie never stored/sent, Bearer only.
    client.cookies.clear()
    me = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == CREDS["email"]

    # Mutation with Bearer only needs no CSRF header.
    post = client.post(
        "/posts",
        json={"title": "Fallback item", "description": "x",
              "terms": "lend"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert post.status_code in (200, 201)


def test_login_returns_token_usable_without_cookie(client):
    client.post("/auth/register", json=CREDS)
    client.cookies.clear()
    response = client.post("/auth/login", json={
        "email": CREDS["email"], "password": CREDS["password"]})
    assert response.status_code == 200
    token = response.json()["access_token"]
    client.cookies.clear()
    me = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200


def test_bearer_plus_cookie_mutation_without_csrf_header(client):
    # Frontend always sends the CSRF header, but pin the semantics:
    # Bearer takes precedence, so the cookie CSRF guard does not
    # fire when a valid Authorization header is present.
    response = client.post("/auth/register", json=CREDS)
    token = response.json()["access_token"]
    # Cookie jar still holds the session cookie from register.
    assert client.cookies.get("sharekart_session")
    post = client.post(
        "/posts",
        json={"title": "Both auths", "description": "x",
              "terms": "lend"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert post.status_code in (200, 201)
