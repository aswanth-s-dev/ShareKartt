"""Profile location: public label, opt-in approximate point,
distance sorting, profile mini map (GET /nearby remains).

Privacy properties under test: only coarse (~1 km grid)
coordinates are ever stored or returned, the coarse point
appears on a profile only when its owner opted in (it draws
the approximate-area mini map), opt-out deletes, non-opted-in
users never appear, and the caller never sees themselves.
"""

from conftest import make_post, make_user

# Calicut-ish points. Exact inputs have many decimals on
# purpose: stored/returned values must be the 2-decimal grid.
ME = (11.258753, 75.780411)        # -> 11.26, 75.78
NEAR = (11.271234, 75.791234)      # -> 11.27, 75.79  (~1.6 km)
FARTHER = (11.301234, 75.821234)   # -> 11.30, 75.82  (~6.3 km)
OUTSIDE = (11.601234, 76.101234)   # -> 11.60, 76.10  (~51 km)


def share(client, headers, point):
    response = client.put("/me/location", headers=headers, json={
        "share": True, "lat": point[0], "lng": point[1]})
    assert response.status_code == 200, response.text
    return response.json()


def test_opt_in_stores_coarsened_only(client):
    _, headers = make_user(client, "Me", "me@example.com")
    saved = share(client, headers, ME)
    assert saved["share_location"] is True
    assert saved["approx_lat"] == 11.26
    assert saved["approx_lng"] == 75.78
    assert saved["location_updated_at"] is not None

    fetched = client.get("/me/location", headers=headers).json()
    assert fetched == saved

    # Own profile shows the coarse point. So does another
    # member's view -- opting in consents to the approximate
    # area showing on a map on your profile -- but only the
    # rounded grid values, never the exact input.
    me_id = client.get("/me", headers=headers).json()["id"]
    own = client.get(f"/users/{me_id}", headers=headers).json()
    assert own["approx_lat"] == 11.26 and own["share_location"] is True
    _, other = make_user(client, "Other", "other@example.com")
    seen = client.get(f"/users/{me_id}", headers=other).json()
    assert seen["approx_lat"] == 11.26 and seen["approx_lng"] == 75.78
    assert seen["share_location"] is True
    assert seen["location_updated_at"] is None


def test_opt_out_deletes_coordinates(client):
    _, headers = make_user(client, "Me", "me@example.com")
    share(client, headers, ME)
    off = client.put("/me/location", headers=headers,
                     json={"share": False}).json()
    assert off == {"share_location": False, "approx_lat": None,
                   "approx_lng": None, "location_updated_at": None}
    # And the user no longer appears in nearby results.
    _, seeker = make_user(client, "Seeker", "seeker@example.com")
    results = client.get("/nearby", headers=seeker,
                         params={"lat": ME[0], "lng": ME[1]}).json()
    assert results == []


def test_nearby_sorted_radius_and_exclusions(client):
    _, me = make_user(client, "Me", "me@example.com")
    share(client, me, ME)
    near_id, near = make_user(client, "Near", "near@example.com")
    share(client, near, NEAR)
    make_post(client, near, title="Near drill")
    make_post(client, near, title="Near ladder")
    far_id, far = make_user(client, "Farther", "far@example.com")
    share(client, far, FARTHER)
    _, outside = make_user(client, "Outside", "out@example.com")
    share(client, outside, OUTSIDE)
    make_user(client, "Hidden", "hidden@example.com")   # never opted in

    results = client.get("/nearby", headers=me,
                         params={"radius_km": 10}).json()
    assert [r["user_id"] for r in results] == [near_id, far_id]
    assert results[0]["distance_km"] < results[1]["distance_km"]
    assert results[0]["approx_lat"] == 11.27
    assert results[0]["open_item_count"] == 2
    assert [i["title"] for i in results[0]["items"]] == [
        "Near ladder", "Near drill"]
    assert results[1]["open_item_count"] == 0

    # Tighter radius drops the farther user; wider includes outside.
    tight = client.get("/nearby", headers=me,
                       params={"radius_km": 2}).json()
    assert [r["user_id"] for r in tight] == [near_id]
    wide = client.get("/nearby", headers=me,
                      params={"radius_km": 50}).json()
    assert len(wide) == 2     # outside is ~51 km: still excluded


def test_nearby_explicit_centre_not_stored(client):
    _, me = make_user(client, "Me", "me@example.com")
    near_id, near = make_user(client, "Near", "near@example.com")
    share(client, near, NEAR)
    # Caller passes coordinates without opting in: works, and
    # nothing is stored for the caller.
    results = client.get("/nearby", headers=me,
                         params={"lat": ME[0], "lng": ME[1]}).json()
    assert [r["user_id"] for r in results] == [near_id]
    assert client.get("/me/location", headers=me).json()[
        "share_location"] is False
    # No centre and no saved point: clear 422, not a silent default.
    assert client.get("/nearby", headers=me).status_code == 422
    # Half a point is a 422 too.
    assert client.get("/nearby", headers=me,
                      params={"lat": ME[0]}).status_code == 422


def test_location_validation_and_auth(client):
    _, headers = make_user(client, "Me", "me@example.com")
    client.cookies.clear()   # drop the register session cookie
    assert client.put("/me/location",
                      json={"share": True, "lat": 1, "lng": 2}
                      ).status_code == 401
    assert client.get("/nearby").status_code == 401
    for body in ({"share": True},                      # missing coords
                 {"share": True, "lat": 91, "lng": 0},
                 {"share": True, "lat": 0, "lng": -181},
                 {"share": True, "lat": True, "lng": 0}):
        assert client.put("/me/location", headers=headers,
                          json=body).status_code == 422, body
    for params in ({"radius_km": 0}, {"radius_km": 51},
                   {"limit": 0}, {"limit": 101},
                   {"lat": 100, "lng": 0}):
        assert client.get("/nearby", headers=headers,
                          params=params).status_code == 422, params


def test_feed_nearest_sort_and_distance(client):
    _, me = make_user(client, "Me", "me@example.com")
    share(client, me, ME)
    _, near = make_user(client, "Near", "near@example.com")
    share(client, near, NEAR)
    _, far = make_user(client, "Farther", "far@example.com")
    share(client, far, FARTHER)
    _, hidden = make_user(client, "Hidden", "hidden@example.com")
    # Created far -> near -> hidden, so newest-first differs.
    make_post(client, far, title="Far item")
    make_post(client, near, title="Near item")
    make_post(client, hidden, title="Hidden item")
    make_post(client, me, title="My item")

    nearest = client.get("/posts", headers=me,
                         params={"sort": "nearest"}).json()
    titles = [p["title"] for p in nearest]
    assert titles[0] == "Near item"
    assert titles[1] == "Far item"
    # No-location owners (hidden, and my own posts) go last.
    assert set(titles[2:]) == {"Hidden item", "My item"}
    by_title = {p["title"]: p for p in nearest}
    assert 0 < by_title["Near item"]["distance_km"] < \
        by_title["Far item"]["distance_km"]
    assert by_title["Hidden item"]["distance_km"] is None
    assert by_title["My item"]["distance_km"] is None

    # Default feed: newest first, but distance badges still show
    # because the viewer has a saved approximate point.
    newest = client.get("/posts", headers=me).json()
    assert newest[0]["title"] == "My item"
    by_title = {p["title"]: p for p in newest}
    assert by_title["Near item"]["distance_km"] is not None
    assert by_title["Hidden item"]["distance_km"] is None
    assert by_title["My item"]["distance_km"] is None


def test_feed_nearest_needs_a_centre(client):
    _, me = make_user(client, "Me", "me@example.com")
    make_post(client, me, title="Item")
    assert client.get("/posts", headers=me,
                      params={"sort": "nearest"}).status_code == 422
    ok = client.get("/posts", headers=me, params={
        "sort": "nearest", "lat": ME[0], "lng": ME[1]})
    assert ok.status_code == 200
    assert client.get("/posts", headers=me,
                      params={"sort": "bogus"}).status_code == 422


def test_feed_cache_isolated_by_centre_and_viewer(client):
    _, me = make_user(client, "Me", "me@example.com")
    _, near = make_user(client, "Near", "near@example.com")
    share(client, near, NEAR)
    make_post(client, near, title="Near item")

    # Prime the cache from my centre, then ask from far away:
    # distances must reflect the second centre, not the cache.
    first = client.get("/posts", headers=me, params={
        "sort": "nearest", "lat": ME[0], "lng": ME[1]}).json()
    second = client.get("/posts", headers=me, params={
        "sort": "nearest", "lat": OUTSIDE[0], "lng": OUTSIDE[1]}).json()
    assert first[0]["distance_km"] < 5
    assert second[0]["distance_km"] > 40

    # Another viewer's cached page must not leak my distances
    # into their plain feed (or vice versa).
    _, other = make_user(client, "Other", "other@example.com")
    plain = client.get("/posts", headers=other).json()
    assert plain[0]["distance_km"] is None
    assert plain[0]["is_mine"] is False


def set_label(client, headers, name, label):
    return client.patch("/me/profile", headers=headers, json={
        "name": name, "location_label": label})


def test_location_label_crud_and_public_profile(client):
    me_id, me = make_user(client, "Me", "me@example.com")
    # Starts empty everywhere.
    own = client.get(f"/users/{me_id}", headers=me).json()
    assert own["location_label"] is None and own["location"] is None

    saved = set_label(client, me, "Me", "  Naduvannur,   Kozhikode ")
    assert saved.status_code == 200, saved.text
    # Whitespace collapsed; both field names carry the same value.
    assert saved.json()["location_label"] == "Naduvannur, Kozhikode"
    assert saved.json()["location"] == "Naduvannur, Kozhikode"

    # Public: another member sees the label on the profile.
    _, other = make_user(client, "Other", "other@example.com")
    seen = client.get(f"/users/{me_id}", headers=other).json()
    assert seen["location_label"] == "Naduvannur, Kozhikode"

    # Omitting the label in a profile edit leaves it unchanged...
    renamed = client.patch("/me/profile", headers=me, json={
        "name": "Me Renamed", "bio": "hi"}).json()
    assert renamed["location_label"] == "Naduvannur, Kozhikode"
    # ...the original `location` field name still works...
    legacy = client.patch("/me/profile", headers=me, json={
        "name": "Me Renamed", "location": "Calicut"}).json()
    assert legacy["location_label"] == "Calicut"
    # ...and an empty string clears it.
    cleared = set_label(client, me, "Me Renamed", "   ").json()
    assert cleared["location_label"] is None


def test_location_label_validation_and_escaping_payload(client):
    _, me = make_user(client, "Me", "me@example.com")
    # Over the 80-char cap: 422, nothing stored.
    too_long = set_label(client, me, "Me", "x" * 81)
    assert too_long.status_code == 422
    ok = set_label(client, me, "Me", "x" * 80)
    assert ok.status_code == 200
    # HTML in the label is stored/returned as plain text; the
    # frontend escapes it on render (escapeHtml everywhere the
    # label is drawn), so it can never become markup.
    payload = '<img src=x onerror="alert(1)">'
    saved = set_label(client, me, "Me", payload)
    assert saved.status_code == 200
    assert saved.json()["location_label"] == payload


def test_cards_carry_author_location_label(client):
    _, me = make_user(client, "Me", "me@example.com")
    set_label(client, me, "Me", "Naduvannur, Kozhikode")
    make_post(client, me, title="Labelled drill")
    _, other = make_user(client, "Other", "other@example.com")
    make_post(client, other, title="Unlabelled ladder")

    feed = client.get("/posts", headers=other).json()
    by_title = {p["title"]: p for p in feed}
    assert by_title["Labelled drill"]["author_location_label"] == \
        "Naduvannur, Kozhikode"
    assert by_title["Unlabelled ladder"]["author_location_label"] is None

    # Single-post responses carry it too (detail sheet source),
    # and so do the author's profile item lists.
    created = make_post(client, me, title="Second drill")
    assert created["author_location_label"] == "Naduvannur, Kozhikode"
    me_id = client.get("/me", headers=me).json()["id"]
    mine = client.get(f"/users/{me_id}/posts", headers=other).json()
    assert all(p["author_location_label"] == "Naduvannur, Kozhikode"
               for p in mine)


def test_profile_distance_when_both_share(client):
    me_id, me = make_user(client, "Me", "me@example.com")
    share(client, me, ME)
    near_id, near = make_user(client, "Near", "near@example.com")
    share(client, near, NEAR)
    client.patch("/me/profile", headers=near, json={
        "name": "Near", "location_label": "Naduvannur, Kozhikode"})

    seen = client.get(f"/users/{near_id}", headers=me).json()
    assert seen["location_label"] == "Naduvannur, Kozhikode"
    assert seen["distance_km"] is not None
    assert 1.0 < seen["distance_km"] < 2.5     # ~1.6 km on the grid
    # The coarse point is present for the profile mini map,
    # rounded to the grid -- the exact input never appears.
    assert seen["approx_lat"] == 11.27 and seen["approx_lng"] == 75.79
    assert seen["share_location"] is True

    # Symmetric: Near viewing Me gets the same distance.
    back = client.get(f"/users/{me_id}", headers=near).json()
    assert back["distance_km"] == seen["distance_km"]

    # Own profile: no distance to yourself.
    own = client.get(f"/users/{me_id}", headers=me).json()
    assert own["distance_km"] is None


def test_profile_distance_null_cases(client):
    me_id, me = make_user(client, "Me", "me@example.com")
    near_id, near = make_user(client, "Near", "near@example.com")
    share(client, near, NEAR)

    # Viewer has no saved point: label still public, distance
    # null -- but the owner's coarse point still shows, since
    # the mini map depends on the owner's opt-in, not the
    # viewer's.
    seen = client.get(f"/users/{near_id}", headers=me).json()
    assert seen["distance_km"] is None
    assert seen["approx_lat"] == 11.27 and seen["approx_lng"] == 75.79
    assert seen["share_location"] is True

    # Viewer shares, owner stops sharing: distance null again,
    # and the label (independent) still shows.
    share(client, me, ME)
    client.patch("/me/profile", headers=near, json={
        "name": "Near", "location_label": "Calicut"})
    client.put("/me/location", headers=near, json={"share": False})
    seen = client.get(f"/users/{near_id}", headers=me).json()
    assert seen["distance_km"] is None
    assert seen["location_label"] == "Calicut"
    # Sharing off: no point, no map.
    assert seen["approx_lat"] is None and seen["approx_lng"] is None
    assert seen["share_location"] is False
