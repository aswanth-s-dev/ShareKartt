"""Trust score: derived from completed transactions, pair-first
anti-farming, starter points, levels, trusted sort.

Transactions are driven through the real API (request -> approve
-> handover -> mark returned -> confirm), so the score is tested
against the same state machine users actually move through.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import event

import main
import models
from conftest import act, make_post, make_request, make_user
from database import SessionLocal, engine


def profile(client, headers, user_id):
    response = client.get(f"/users/{user_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def complete_loan(client, owner, borrower, title="Drill", terms="lend",
                  price=None, late=False, extension_days=None):
    """One full lend/rent lifecycle; returns the request id."""
    post = make_post(client, owner, terms=terms, price=price, title=title)
    req = make_request(client, borrower, post["id"])
    assert act(client, owner, req["id"], "approve").status_code == 200
    assert act(client, owner, req["id"], "handover").status_code == 200
    if extension_days:
        body = {"action": "request_extension",
                "extension_days": extension_days}
        assert client.patch(f"/requests/{req['id']}", json=body,
                            headers=borrower).status_code == 200
        assert act(client, owner, req["id"],
                   "approve_extension").status_code == 200
    if late:
        # Push the due date into the past so the return is late.
        db = SessionLocal()
        row = db.get(models.BorrowRequest, req["id"])
        row.due_at = datetime.now(timezone.utc) - timedelta(days=1)
        db.commit()
        db.close()
    assert act(client, borrower, req["id"],
               "mark_returned").status_code == 200
    assert act(client, owner, req["id"],
               "confirm_return").status_code == 200
    return req["id"]


def complete_giveaway(client, giver, receiver, title="Old chair"):
    post = make_post(client, giver, terms="giveaway", title=title)
    req = make_request(client, receiver, post["id"])
    assert act(client, giver, req["id"], "approve").status_code == 200
    assert act(client, giver, req["id"], "handover").status_code == 200
    return req["id"]


def test_new_member_label_and_zero_points(client):
    uid, headers = make_user(client, "New", "new@example.com")
    p = profile(client, headers, uid)
    assert p["trust_points"] == 0
    assert p["trust_level"] == "New member"
    assert p["completed_count"] == 0
    assert p["on_time_rate"] is None


def test_completed_loan_points_both_sides_on_time(client):
    owner_id, owner = make_user(client, "Owner", "o@example.com")
    borrower_id, borrower = make_user(client, "Borrower", "b@example.com")
    complete_loan(client, owner, borrower)
    # Lender +10; borrower +10 and +5 on-time bonus.
    assert profile(client, owner, owner_id)["trust_points"] == 10
    p = profile(client, borrower, borrower_id)
    assert p["trust_points"] == 15
    assert p["completed_count"] == 1
    assert p["on_time_rate"] == 100


def test_late_return_penalty_no_on_time_bonus(client):
    owner_id, owner = make_user(client, "Owner", "o@example.com")
    borrower_id, borrower = make_user(client, "Borrower", "b@example.com")
    complete_loan(client, owner, borrower, late=True)
    # Borrower +10 -5 late, no on-time bonus. Lender unaffected.
    p = profile(client, borrower, borrower_id)
    assert p["trust_points"] == 5
    assert p["on_time_rate"] == 0
    assert profile(client, owner, owner_id)["trust_points"] == 10


def test_giveaway_weights(client):
    giver_id, giver = make_user(client, "Giver", "g@example.com")
    receiver_id, receiver = make_user(client, "Receiver", "r@example.com")
    complete_giveaway(client, giver, receiver)
    assert profile(client, giver, giver_id)["trust_points"] == 15
    assert profile(client, receiver, receiver_id)["trust_points"] == 5


def test_extension_honoured_bonus(client):
    _, owner = make_user(client, "Owner", "o@example.com")
    borrower_id, borrower = make_user(client, "Borrower", "b@example.com")
    complete_loan(client, owner, borrower, extension_days=3)
    # 10 + 5 on-time + 3 extension honoured.
    assert profile(client, borrower, borrower_id)["trust_points"] == 18


def test_pair_first_only_second_and_third_earn_zero(client):
    owner_id, owner = make_user(client, "Owner", "o@example.com")
    borrower_id, borrower = make_user(client, "Borrower", "b@example.com")
    complete_loan(client, owner, borrower, title="One")
    complete_loan(client, owner, borrower, title="Two")
    complete_loan(client, owner, borrower, title="Three")
    # Only the first transaction between this pair earned points,
    # but all three count as completed shares.
    assert profile(client, owner, owner_id)["trust_points"] == 10
    p = profile(client, borrower, borrower_id)
    assert p["trust_points"] == 15
    assert p["completed_count"] == 3
    assert p["on_time_rate"] == 100


def test_different_pair_earns_again(client):
    owner_id, owner = make_user(client, "Owner", "o@example.com")
    _, borrower = make_user(client, "Borrower", "b@example.com")
    _, other = make_user(client, "Other", "other@example.com")
    complete_loan(client, owner, borrower, title="One")
    complete_loan(client, owner, other, title="Two")
    assert profile(client, owner, owner_id)["trust_points"] == 20
    assert profile(client, owner, owner_id)["trust_level"] == "Trusted"


def test_reverse_direction_same_pair_earns_zero(client):
    a_id, a = make_user(client, "A", "a@example.com")
    b_id, b = make_user(client, "B", "b@example.com")
    complete_loan(client, a, b, title="A lends to B")
    complete_loan(client, b, a, title="B lends to A")
    # Unordered pair: the second transaction earns nothing either way.
    assert profile(client, a, a_id)["trust_points"] == 10
    assert profile(client, b, b_id)["trust_points"] == 15


def test_late_penalty_applies_even_on_repeat_pair(client):
    _, owner = make_user(client, "Owner", "o@example.com")
    borrower_id, borrower = make_user(client, "Borrower", "b@example.com")
    complete_loan(client, owner, borrower, title="One")
    complete_loan(client, owner, borrower, title="Two", late=True)
    # First: 15. Second earns 0 but the -5 late penalty still lands.
    p = profile(client, borrower, borrower_id)
    assert p["trust_points"] == 10
    assert p["on_time_rate"] == 50


def test_points_floor_at_zero(client):
    _, owner = make_user(client, "Owner", "o@example.com")
    borrower_id, borrower = make_user(client, "Borrower", "b@example.com")
    # First transaction late: 10 - 5 = 5, then repeat late loans
    # keep subtracting but never below zero.
    complete_loan(client, owner, borrower, title="One", late=True)
    complete_loan(client, owner, borrower, title="Two", late=True)
    complete_loan(client, owner, borrower, title="Three", late=True)
    assert profile(client, borrower, borrower_id)["trust_points"] == 0


def test_starter_points_profile_and_google(client):
    uid, headers = make_user(client, "Starter", "s@example.com")
    # Area label alone is not a complete profile.
    response = client.patch("/me/profile", headers=headers, json={
        "name": "Starter", "location_label": "Naduvannur, Kozhikode"})
    assert response.status_code == 200, response.text
    assert profile(client, headers, uid)["trust_points"] == 0
    # Photo + label = +5.
    db = SessionLocal()
    prof = db.get(models.UserProfile, uid)
    prof.avatar = "https://example.com/avatar.jpg"
    db.commit()
    db.close()
    assert profile(client, headers, uid)["trust_points"] == 5
    # Google-linked = +5 more.
    db = SessionLocal()
    user = db.get(models.User, uid)
    user.google_sub = "google-subject-123"
    db.commit()
    db.close()
    assert profile(client, headers, uid)["trust_points"] == 10


def test_level_boundaries():
    assert main.trust_level(0) == "New member"
    assert main.trust_level(19) == "New member"
    assert main.trust_level(20) == "Trusted"
    assert main.trust_level(49) == "Trusted"
    assert main.trust_level(50) == "Highly trusted"
    assert main.trust_level(99) == "Highly trusted"
    assert main.trust_level(100) == "Community pillar"
    assert main.trust_level(250) == "Community pillar"


def test_card_payload_carries_author_trust(client):
    owner_id, owner = make_user(client, "Owner", "o@example.com")
    _, borrower = make_user(client, "Borrower", "b@example.com")
    _, viewer = make_user(client, "Viewer", "v@example.com")
    complete_loan(client, owner, borrower)
    make_post(client, owner, title="Fresh listing")
    posts = client.get("/posts", headers=viewer).json()
    fresh = [p for p in posts if p["title"] == "Fresh listing"][0]
    assert fresh["author_trust_points"] == 10
    assert fresh["author_trust_level"] == "New member"
    # Created-post response carries it too (detail sheet source).
    created = make_post(client, owner, title="Another")
    assert created["author_trust_points"] == 10


def test_sort_trusted_orders_by_owner_points(client):
    _, trusted_owner = make_user(client, "Trusted", "t@example.com")
    _, new_owner = make_user(client, "Newbie", "n@example.com")
    _, borrower = make_user(client, "Borrower", "b@example.com")
    _, viewer = make_user(client, "Viewer", "v@example.com")
    complete_loan(client, trusted_owner, borrower, title="History")
    # Newbie posts AFTER the trusted owner, so newest-first would
    # put Newbie first; trusted sort must flip that.
    make_post(client, trusted_owner, title="Trusted item")
    make_post(client, new_owner, title="Newbie item")
    newest = client.get("/posts", headers=viewer).json()
    assert newest[0]["title"] == "Newbie item"
    trusted = client.get("/posts", params={"sort": "trusted"},
                         headers=viewer).json()
    # The returned "History" item reopens into the feed too, also
    # owned by the trusted owner, so trusted-owned items lead and
    # the newbie's item is last despite being newest.
    assert trusted[0]["author_trust_points"] == 10
    assert trusted[-1]["title"] == "Newbie item"
    assert trusted[-1]["author_trust_points"] == 0
    # Invalid sort values are still rejected.
    assert client.get("/posts", params={"sort": "bogus"},
                      headers=viewer).status_code == 422


def test_feed_query_count_does_not_grow_with_posts(client):
    """Trust on cards must be batch-computed, not one query per post."""
    _, owner = make_user(client, "Owner", "o@example.com")
    _, borrower = make_user(client, "Borrower", "b@example.com")
    _, viewer = make_user(client, "Viewer", "v@example.com")
    complete_loan(client, owner, borrower)
    for i in range(10):
        make_post(client, owner, title=f"Item {i}")

    counts = {"n": 0}

    def count_queries(conn, cursor, statement, parameters, context,
                      executemany):
        counts["n"] += 1

    event.listen(engine, "before_cursor_execute", count_queries)
    try:
        response = client.get("/posts", params={"sort": "trusted"},
                              headers=viewer)
    finally:
        event.remove(engine, "before_cursor_execute", count_queries)
    assert response.status_code == 200
    # 10 new items + the returned history item, back in the feed.
    assert len(response.json()) == 11
    # Auth + posts + grouped facts + trust batches: a small
    # constant, nowhere near one-per-post.
    assert counts["n"] <= 12, counts
