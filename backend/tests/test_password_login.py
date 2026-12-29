"""Manual email/password sign-in, Google-linked accounts, and
setting a password from the profile.

Regression context: Aswanth reported manual login "not working"
while Google worked. His account is Google-linked, and first
Google linking invalidates any pre-existing password by design --
but the generic "Invalid email or password" never said so, and
there was no way to set a password again.
"""

import main
from conftest import make_user


def fake_claims(**overrides):
    claims = {
        "iss": "https://accounts.google.com",
        "email": "linked@example.com",
        "email_verified": True,
        "name": "Linked User",
        "sub": "google-sub-linked",
        "picture": None,
    }
    claims.update(overrides)
    return claims


def google_sign_in(client, monkeypatch, **overrides):
    monkeypatch.setattr(main, "GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(main, "verify_google_credential",
                        lambda credential: fake_claims(**overrides))
    response = client.post("/auth/google", json={"credential": "fake"})
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_password_login_round_trip(client):
    make_user(client, "Manual", "manual@example.com")
    client.cookies.clear()
    response = client.post("/auth/login", json={
        "email": "Manual@Example.com",   # case-insensitive
        "password": "test-password-123",
    })
    assert response.status_code == 200, response.text
    assert response.json()["access_token"]


def test_wrong_password_stays_generic_for_password_account(client):
    make_user(client, "Manual", "manual@example.com")
    response = client.post("/auth/login", json={
        "email": "manual@example.com", "password": "wrong-password",
    })
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid email or password"


def test_google_linked_account_gets_clear_message(client, monkeypatch):
    # Registered with a password, then linked Google: the old
    # password is invalidated, and manual login must say why.
    make_user(client, "Linked", "linked@example.com")
    google_sign_in(client, monkeypatch)

    response = client.post("/auth/login", json={
        "email": "linked@example.com", "password": "test-password-123",
    })
    assert response.status_code == 401
    assert "Google sign-in" in response.json()["detail"]
    assert "set a password" in response.json()["detail"]


def test_google_created_account_gets_clear_message(client, monkeypatch):
    google_sign_in(client, monkeypatch, email="fresh@example.com",
                   sub="google-sub-fresh")
    response = client.post("/auth/login", json={
        "email": "fresh@example.com", "password": "whatever-123",
    })
    assert response.status_code == 401
    assert "Google sign-in" in response.json()["detail"]


def test_set_password_then_manual_login_works(client, monkeypatch):
    make_user(client, "Linked", "linked@example.com")
    headers = google_sign_in(client, monkeypatch)

    # Profile tells the UI this is a Google account (own profile only)
    me = client.get("/me", headers=headers).json()
    profile = client.get(f"/users/{me['id']}", headers=headers).json()
    assert profile["uses_google"] is True

    response = client.post("/me/password", headers=headers, json={
        "password": "my-new-password-1",
        "confirm_password": "my-new-password-1",
    })
    assert response.status_code == 200, response.text

    client.cookies.clear()
    login = client.post("/auth/login", json={
        "email": "linked@example.com", "password": "my-new-password-1",
    })
    assert login.status_code == 200, login.text

    # Google sign-in still works alongside the password
    google_sign_in(client, monkeypatch)


def test_set_password_validation_and_auth(client):
    _, headers = make_user(client, "Manual", "manual@example.com")

    # Unauthenticated
    client.cookies.clear()
    assert client.post("/me/password", json={
        "password": "long-enough-1",
        "confirm_password": "long-enough-1",
    }).status_code == 401

    # Too short (schema) and mismatched (endpoint)
    assert client.post("/me/password", headers=headers, json={
        "password": "short", "confirm_password": "short",
    }).status_code == 422
    mismatch = client.post("/me/password", headers=headers, json={
        "password": "long-enough-1",
        "confirm_password": "long-enough-2",
    })
    assert mismatch.status_code == 422
    assert "do not match" in mismatch.json()["detail"]

    # The old password still works: failed attempts changed nothing
    assert client.post("/auth/login", json={
        "email": "manual@example.com", "password": "test-password-123",
    }).status_code == 200


def test_set_password_rate_limited(client):
    _, headers = make_user(client, "Manual", "manual@example.com")
    for _ in range(main.PASSWORD_SET_LIMIT):
        assert client.post("/me/password", headers=headers, json={
            "password": "long-enough-1",
            "confirm_password": "long-enough-1",
        }).status_code == 200
    assert client.post("/me/password", headers=headers, json={
        "password": "long-enough-1",
        "confirm_password": "long-enough-1",
    }).status_code == 429
