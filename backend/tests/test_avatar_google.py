"""Profile picture upload + Google sign-in (verification mocked).

No real Google credentials exist in tests: verify_google_credential
is replaced with a fake that returns chosen claims, which is exactly
the boundary the real google-auth library sits behind.
"""

import base64

import main
from conftest import make_post, make_request, make_user


def data_url(media_type, raw):
    return f"data:{media_type};base64," + base64.b64encode(raw).decode()


# Smallest byte strings with the right magic bytes. The endpoint
# checks type/size/magic, it does not decode the image.
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
WEBP = b"RIFF" + b"\x64\x00\x00\x00" + b"WEBP" + b"\x00" * 100


def test_avatar_upload_clear_and_payloads(client):
    owner_id, owner = make_user(client, "Owner", "owner@example.com")
    _, viewer = make_user(client, "Viewer", "viewer@example.com")

    # Starts empty everywhere
    assert client.get("/me", headers=owner).json()["avatar"] is None
    assert client.get(f"/users/{owner_id}",
                      headers=viewer).json()["avatar"] is None

    url = data_url("image/jpeg", JPEG)
    response = client.put("/me/avatar", json={"avatar": url}, headers=owner)
    assert response.status_code == 200, response.text
    assert response.json() == {"avatar": url}

    # Visible in /me, profile, and post payloads (author_avatar)
    assert client.get("/me", headers=owner).json()["avatar"] == url
    assert client.get(f"/users/{owner_id}",
                      headers=viewer).json()["avatar"] == url
    make_post(client, owner, title="Camera")
    posts = client.get("/posts", headers=viewer).json()
    assert posts[0]["author_avatar"] == url

    # ...and as other_avatar on a borrow request conversation
    request = make_request(client, viewer, posts[0]["id"])
    mine = client.get("/me/requests", headers=viewer).json()
    assert mine[0]["id"] == request["id"]
    assert mine[0]["other_avatar"] == url
    theirs = client.get("/me/requests", headers=owner).json()
    assert theirs[0]["other_avatar"] is None  # viewer has no photo

    # PNG and WebP are accepted too
    for media, raw in (("image/png", PNG), ("image/webp", WEBP)):
        u = data_url(media, raw)
        r = client.put("/me/avatar", json={"avatar": u}, headers=owner)
        assert r.status_code == 200, r.text
        assert client.get("/me", headers=owner).json()["avatar"] == u

    # Null removes it; initials come back
    response = client.put("/me/avatar", json={"avatar": None}, headers=owner)
    assert response.status_code == 200
    assert response.json() == {"avatar": None}
    assert client.get("/me", headers=owner).json()["avatar"] is None

    # Auth required
    assert client.put("/me/avatar",
                      json={"avatar": url}).status_code in (401, 403)


def test_avatar_validation_rejections(client):
    _, owner = make_user(client, "Owner", "owner@example.com")

    bad = [
        # Arbitrary URL instead of an upload (SSRF/tracking guard)
        "https://example.com/photo.jpg",
        # Wrong declared type
        data_url("image/gif", b"GIF89a" + b"\x00" * 50),
        data_url("text/html", b"<script>alert(1)</script>"),
        # Magic bytes do not match the declared type
        data_url("image/jpeg", PNG),
        data_url("image/png", JPEG),
        data_url("image/webp", b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 50),
        # Not base64 at all
        "data:image/jpeg;base64,!!!not-base64!!!",
        # Missing ;base64 marker
        "data:image/jpeg," + base64.b64encode(JPEG).decode(),
        # Oversized decoded image (>150 KB) despite valid magic bytes
        data_url("image/jpeg", b"\xff\xd8\xff" + b"\x00" * (151 * 1024)),
        # Empty string is not a removal (null is)
        "",
    ]
    for value in bad:
        response = client.put("/me/avatar", json={"avatar": value},
                              headers=owner)
        assert response.status_code == 422, (value[:60], response.text)

    # Nothing was stored by any rejected attempt
    assert client.get("/me", headers=owner).json()["avatar"] is None


def test_avatar_in_community_members(client):
    owner_id, owner = make_user(client, "Owner", "owner@example.com")
    _, member = make_user(client, "Member", "member@example.com")
    url = data_url("image/png", PNG)
    client.put("/me/avatar", json={"avatar": url}, headers=owner)

    community = client.post("/communities", json={
        "name": "Test College", "kind": "college",
        "description": "x", "join_mode": "open",
    }, headers=owner).json()
    client.post(f"/communities/{community['id']}/join", headers=member)

    members = client.get(f"/communities/{community['id']}/members",
                         headers=member).json()
    by_id = {m["user_id"]: m for m in members}
    assert by_id[owner_id]["avatar"] == url
    assert by_id[[k for k in by_id if k != owner_id][0]]["avatar"] is None


def fake_claims(**overrides):
    claims = {
        "iss": "https://accounts.google.com",
        "email": "newperson@example.com",
        "email_verified": True,
        "name": "New Person",
        "sub": "google-sub-123",
        "picture": "https://lh3.googleusercontent.com/a/photo",
    }
    claims.update(overrides)
    return claims


def configure_google(monkeypatch, claims):
    monkeypatch.setattr(main, "GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(main, "verify_google_credential",
                        lambda credential: claims)


def test_google_unconfigured_is_dormant(client, monkeypatch):
    monkeypatch.setattr(main, "GOOGLE_CLIENT_ID", None)
    assert client.get("/auth/config").json() == {"google_client_id": None}
    response = client.post("/auth/google", json={"credential": "anything"})
    assert response.status_code == 503
    assert "not configured" in response.json()["detail"]


def test_google_new_user_created_with_picture(client, monkeypatch):
    configure_google(monkeypatch, fake_claims())
    assert client.get("/auth/config").json() == {
        "google_client_id": "test-client-id"}

    response = client.post("/auth/google", json={"credential": "fake"})
    assert response.status_code == 200, response.text
    headers = {"Authorization": "Bearer " + response.json()["access_token"]}

    me = client.get("/me", headers=headers).json()
    assert me["name"] == "New Person"
    assert me["email"] == "newperson@example.com"
    assert me["avatar"] == "https://lh3.googleusercontent.com/a/photo"

    # No usable password was created for this account
    login = client.post("/auth/login", json={
        "email": "newperson@example.com", "password": "whatever-123"})
    assert login.status_code == 401

    # Signing in again reuses the same account (no duplicate)
    again = client.post("/auth/google", json={"credential": "fake"})
    assert again.status_code == 200
    headers2 = {"Authorization": "Bearer " + again.json()["access_token"]}
    assert client.get("/me", headers=headers2).json()["id"] == me["id"]


def test_google_existing_user_links_by_verified_email(client, monkeypatch):
    user_id, _ = make_user(client, "Existing", "existing@example.com")
    configure_google(monkeypatch, fake_claims(
        email="Existing@Example.com", name="Different Name"))

    response = client.post("/auth/google", json={"credential": "fake"})
    assert response.status_code == 200, response.text
    headers = {"Authorization": "Bearer " + response.json()["access_token"]}
    me = client.get("/me", headers=headers).json()
    assert me["id"] == user_id
    assert me["name"] == "Existing"  # Google name does not overwrite

    # First Google link KEEPS the pre-existing password: both
    # sign-in methods work, like regular websites. (Trade-off:
    # registration does not verify email, so a squatter who
    # pre-registered the address would keep access -- email
    # verification at signup is the future fix, see README.)
    login = client.post("/auth/login", json={
        "email": "existing@example.com", "password": "test-password-123"})
    assert login.status_code == 200
    again = client.post("/auth/google", json={"credential": "fake"})
    assert again.status_code == 200


def test_google_rejections(client, monkeypatch):
    # Unverified email
    configure_google(monkeypatch, fake_claims(email_verified=False))
    response = client.post("/auth/google", json={"credential": "fake"})
    assert response.status_code == 401

    # Missing email
    configure_google(monkeypatch, fake_claims(email=None))
    response = client.post("/auth/google", json={"credential": "fake"})
    assert response.status_code == 401

    # Verification itself fails (bad signature / wrong audience / expired)
    monkeypatch.setattr(main, "GOOGLE_CLIENT_ID", "test-client-id")

    def boom(credential):
        raise ValueError("bad token")

    monkeypatch.setattr(main, "verify_google_credential", boom)
    response = client.post("/auth/google", json={"credential": "fake"})
    assert response.status_code == 401
