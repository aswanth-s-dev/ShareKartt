"""Manual email/password sign-in, Google-linked accounts, and
setting a password from the profile.

Policy (Aswanth's call, like regular websites): linking Google to
an account that registered with a password KEEPS that password --
both sign-in methods work. Only Google-created accounts have no
password until the owner sets one in their profile; manual login
on those explains itself instead of a generic failure.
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


def test_google_link_keeps_existing_password(client, monkeypatch):
    # Registered with a password, then linked Google: BOTH methods
    # keep working, like regular websites.
    make_user(client, "Linked", "linked@example.com")
    headers = google_sign_in(client, monkeypatch)

    client.cookies.clear()
    response = client.post("/auth/login", json={
        "email": "linked@example.com", "password": "test-password-123",
    })
    assert response.status_code == 200, response.text
    assert response.json()["access_token"]

    # Wrong password on an account that HAS one stays generic --
    # no hint that the account is Google-linked.
    wrong = client.post("/auth/login", json={
        "email": "linked@example.com", "password": "wrong-password",
    })
    assert wrong.status_code == 401
    assert wrong.json()["detail"] == "Invalid email or password"

    # Own profile reports both flags so the UI wording is accurate.
    me = client.get("/me", headers=headers).json()
    profile = client.get(f"/users/{me['id']}", headers=headers).json()
    assert profile["uses_google"] is True
    assert profile["has_password"] is True


def test_google_created_account_gets_clear_message(client, monkeypatch):
    google_sign_in(client, monkeypatch, email="fresh@example.com",
                   sub="google-sub-fresh")
    response = client.post("/auth/login", json={
        "email": "fresh@example.com", "password": "whatever-123",
    })
    assert response.status_code == 401
    assert "Google sign-in" in response.json()["detail"]


def test_set_password_then_manual_login_works(client, monkeypatch):
    # Google-created account: no password until set in the profile.
    headers = google_sign_in(client, monkeypatch)

    # Profile tells the UI: Google account, no password yet
    # (own profile only)
    me = client.get("/me", headers=headers).json()
    profile = client.get(f"/users/{me['id']}", headers=headers).json()
    assert profile["uses_google"] is True
    assert profile["has_password"] is False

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

    # Wrong password is generic now that a password exists, and the
    # profile flag has flipped.
    wrong = client.post("/auth/login", json={
        "email": "linked@example.com", "password": "wrong-password",
    })
    assert wrong.json()["detail"] == "Invalid email or password"
    profile = client.get(f"/users/{me['id']}", headers=headers).json()
    assert profile["has_password"] is True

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
