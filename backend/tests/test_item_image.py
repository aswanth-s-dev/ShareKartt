"""Item photo upload: storage, payload discipline, visibility.

The browser sends two resized JPEG data URLs (thumbnail for cards,
full image for the detail sheet). Lists must carry only the
thumbnail; the full image comes from GET /posts/{id}/image, which
respects community membership like the listings do.
"""

import base64

import main
from conftest import make_post, make_request, make_user


def data_url(media_type, raw):
    return f"data:{media_type};base64," + base64.b64encode(raw).decode()


# Smallest byte strings with the right magic bytes (the endpoint
# checks type/size/magic, it does not decode the image). Distinct
# filler so thumb and full are tellable apart in payloads.
JPEG_THUMB = b"\xff\xd8\xff\xe0" + b"\x11" * 200
JPEG_FULL = b"\xff\xd8\xff\xe0" + b"\x22" * 2000
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100

THUMB = data_url("image/jpeg", JPEG_THUMB)
FULL = data_url("image/jpeg", JPEG_FULL)


def make_photo_post(client, headers, title="Camera"):
    response = client.post("/posts", json={
        "title": title, "description": "For tests", "terms": "lend",
        "image": FULL, "image_thumb": THUMB,
    }, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_item_photo_round_trip_and_payload_discipline(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, viewer = make_user(client, "Viewer", "viewer@example.com")

    created = make_photo_post(client, owner)
    # Create response and lists carry the thumbnail, never the full
    # image (that would make every feed page megabytes).
    assert created["image_thumb"] == THUMB
    assert "image" not in created

    posts = client.get("/posts", headers=viewer).json()
    assert posts[0]["image_thumb"] == THUMB
    assert FULL not in str(posts)

    # Full image only from the dedicated endpoint
    response = client.get(f"/posts/{created['id']}/image", headers=viewer)
    assert response.status_code == 200, response.text
    assert response.json() == {"image": FULL}

    # Tracking payload carries the thumbnail too
    make_request(client, viewer, created["id"])
    mine = client.get("/me/requests", headers=viewer).json()
    assert mine[0]["post_image_thumb"] == THUMB
    assert FULL not in str(mine)


def test_post_without_photo_unchanged(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    post = make_post(client, owner)
    assert post["image_thumb"] is None
    response = client.get(f"/posts/{post['id']}/image", headers=owner)
    assert response.status_code == 200
    assert response.json() == {"image": None}
    # Missing post and missing auth (clear the session cookie the
    # login set, or the request is authenticated by cookie)
    assert client.get("/posts/9999/image",
                      headers=owner).status_code == 404
    client.cookies.clear()
    assert client.get(f"/posts/{post['id']}/image").status_code in (401, 403)


def test_item_photo_validation_rejections(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    base = {"title": "Camera", "terms": "lend"}

    bad_bodies = [
        # Only one of the pair
        {**base, "image": FULL},
        {**base, "image_thumb": THUMB},
        # Arbitrary URL instead of an upload
        {**base, "image": "https://example.com/x.jpg", "image_thumb": THUMB},
        {**base, "image": FULL, "image_thumb": "https://example.com/x.jpg"},
        # Magic bytes do not match the declared type
        {**base, "image": data_url("image/jpeg", PNG), "image_thumb": THUMB},
        {**base, "image": FULL, "image_thumb": data_url("image/png", JPEG_THUMB)},
        # Oversized full image (>350 KB) / thumbnail (>80 KB)
        {**base,
         "image": data_url("image/jpeg", b"\xff\xd8\xff" + b"\x00" * (351 * 1024)),
         "image_thumb": THUMB},
        {**base, "image": FULL,
         "image_thumb": data_url("image/jpeg", b"\xff\xd8\xff" + b"\x00" * (81 * 1024))},
        # Not base64
        {**base, "image": "data:image/jpeg;base64,!!!nope!!!",
         "image_thumb": THUMB},
    ]
    for body in bad_bodies:
        response = client.post("/posts", json=body, headers=owner)
        assert response.status_code == 422, (body.keys(), response.text)

    # Nothing was created by the rejected attempts
    assert client.get("/posts", headers=owner).json() == []


def test_community_item_photo_visibility(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, member = make_user(client, "Member", "member@example.com")
    _, outsider = make_user(client, "Outsider", "outsider@example.com")

    community = client.post("/communities", json={
        "name": "Hostel Block A", "kind": "hostel", "join_mode": "open",
    }, headers=owner).json()
    cid = community["id"]
    assert client.post(f"/communities/{cid}/join",
                       headers=member).status_code == 200

    created = client.post(f"/communities/{cid}/posts", json={
        "title": "Drill", "kind": "offer", "terms": "lend",
        "image": FULL, "image_thumb": THUMB,
    }, headers=owner)
    assert created.status_code == 201, created.text
    post_id = created.json()["id"]
    assert created.json()["image_thumb"] == THUMB

    # Member sees thumbnail in the community list and can fetch full
    listed = client.get(f"/communities/{cid}/posts", headers=member).json()
    assert listed[0]["image_thumb"] == THUMB
    assert FULL not in str(listed)
    assert client.get(f"/posts/{post_id}/image",
                      headers=member).json() == {"image": FULL}

    # Non-member gets the same 403 as the community listing
    assert client.get(f"/posts/{post_id}/image",
                      headers=outsider).status_code == 403


def test_image_migration_is_safe_to_rerun(client):
    # On SQLite these are no-ops (create_all made the full table);
    # on Postgres they are ADD COLUMN IF NOT EXISTS. Either way,
    # calling them again must not raise.
    main.ensure_post_image_columns()
    main.ensure_post_image_columns()
    main.ensure_tracking_columns()
