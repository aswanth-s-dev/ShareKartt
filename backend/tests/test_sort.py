"""Feed sort options: price sorts behind the Sort sheet."""

from conftest import make_post, make_user


def titles(client, headers, **params):
    response = client.get("/posts", params=params, headers=headers)
    assert response.status_code == 200, response.text
    return [p["title"] for p in response.json()]


def seed(client):
    _, owner = make_user(client, "Owner", "o@example.com")
    _, viewer = make_user(client, "Viewer", "v@example.com")
    make_post(client, owner, terms="rent", price=300, title="Pricey")
    make_post(client, owner, terms="lend", title="Free lend")
    make_post(client, owner, terms="rent", price=100, title="Cheap")
    make_post(client, owner, terms="giveaway", title="Free giveaway")
    make_post(client, owner, terms="rent", price=200, title="Mid")
    return viewer


def test_price_asc_free_first_then_cheapest(client):
    viewer = seed(client)
    # Free items (no price) count as 0 and lead, newest of the
    # free pair first; then rent ascending.
    assert titles(client, viewer, sort="price_asc") == [
        "Free giveaway", "Free lend", "Cheap", "Mid", "Pricey"]


def test_price_desc_priciest_first_free_last(client):
    viewer = seed(client)
    assert titles(client, viewer, sort="price_desc") == [
        "Pricey", "Mid", "Cheap", "Free giveaway", "Free lend"]


def test_price_sort_with_terms_filter(client):
    viewer = seed(client)
    assert titles(client, viewer, sort="price_asc", terms="rent") == [
        "Cheap", "Mid", "Pricey"]


def test_invalid_sort_still_422(client):
    viewer = seed(client)
    assert client.get("/posts", params={"sort": "price"},
                      headers=viewer).status_code == 422
