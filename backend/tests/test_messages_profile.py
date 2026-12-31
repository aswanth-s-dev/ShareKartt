"""Messages payloads carry the other person's id.

The conversation list and chat header link the avatar/name to
profile.html#<id>, so /me/requests and /me/offers must say who
the other person is -- for borrow chats and help-offer chats,
from both sides.
"""

from conftest import make_post, make_request, make_user


def test_borrow_conversation_other_id_both_sides(client):
    owner_id, owner = make_user(client, "Owner", "owner@example.com")
    borrower_id, borrower = make_user(client, "Borrower", "b@example.com")
    post = make_post(client, owner)
    make_request(client, borrower, post["id"])

    mine = client.get("/me/requests", headers=borrower).json()
    assert mine[0]["other_id"] == owner_id
    theirs = client.get("/me/requests", headers=owner).json()
    assert theirs[0]["other_id"] == borrower_id


def test_offer_conversation_other_id_both_sides(client):
    asker_id, asker = make_user(client, "Asker", "asker@example.com")
    helper_id, helper = make_user(client, "Helper", "helper@example.com")
    # A community request-kind post the helper can offer on.
    community = client.post("/communities", json={
        "name": "Test Community", "kind": "college",
        "description": "For tests", "join_mode": "open",
    }, headers=asker)
    assert community.status_code == 201, community.text
    cid = community.json()["id"]
    joined = client.post(f"/communities/{cid}/join", headers=helper)
    assert joined.status_code in (200, 201), joined.text
    post = client.post(f"/communities/{cid}/posts", json={
        "title": "Need a ladder", "description": "For a day",
        "kind": "request",
    }, headers=asker)
    assert post.status_code == 201, post.text
    offer = client.post(f"/posts/{post.json()['id']}/offers",
                        json={"message": "I have one"}, headers=helper)
    assert offer.status_code == 201, offer.text

    mine = client.get("/me/offers", headers=asker).json()
    assert mine[0]["other_id"] == helper_id
    theirs = client.get("/me/offers", headers=helper).json()
    assert theirs[0]["other_id"] == asker_id
