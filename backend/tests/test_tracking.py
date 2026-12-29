"""Tracking lifecycle tests: timestamps, due dates, prices, permissions.

Run from the backend folder:
    pip install -r requirements.txt -r requirements-dev.txt
    python -m pytest tests/ -v
"""

from datetime import datetime, timedelta, timezone

import main
import models
from conftest import act, make_post, make_request, make_user
from database import SessionLocal


def parse(iso):
    """Parse an API timestamp into an aware UTC datetime."""
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def post_status(post_id):
    db = SessionLocal()
    try:
        return db.get(models.Post, post_id).status
    finally:
        db.close()


def setup_request(client, terms="lend", price=None):
    """Owner + borrower + post + pending request. Returns everything."""
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, borrower = make_user(client, "Borrower", "borrower@example.com")
    post = make_post(client, owner, terms=terms, price=price)
    request = make_request(client, borrower, post["id"])
    return owner, borrower, post, request


# ---------------------------------------------------------------- health

def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_tracking_migration_is_safe_to_rerun(client):
    # On SQLite this is create_all; on PostgreSQL it checks
    # information_schema and only ALTERs what is missing. Either
    # way, calling it again must never raise.
    main.ensure_schema()
    main.ensure_schema()


# ---------------------------------------------------------------- lend

def test_lend_happy_path_stamps_every_stage(client):
    owner, borrower, post, request = setup_request(client, terms="lend")

    # Fresh request: no tracking fields yet, old fields still present.
    assert request["status"] == "pending"
    assert request["approved_at"] is None
    assert request["due_at"] is None
    assert request["is_overdue"] is False
    assert request["i_am_owner"] is False
    assert request["other_name"] == "Owner"

    approved = act(client, owner, request["id"], "approve", duration_days=5)
    assert approved.status_code == 200, approved.text
    data = approved.json()
    assert data["status"] == "approved"
    assert data["approved_at"] is not None
    assert data["duration_days"] == 5
    assert data["total_price"] is None       # lending is free
    assert data["due_at"] is None            # clock starts at handover
    assert post_status(post["id"]) == "reserved"

    handed = act(client, owner, request["id"], "handover")
    assert handed.status_code == 200, handed.text
    data = handed.json()
    assert data["status"] == "active"
    assert data["handed_over_at"] is not None
    # Due exactly duration_days after handover.
    assert parse(data["due_at"]) - parse(data["handed_over_at"]) == timedelta(days=5)
    assert data["is_overdue"] is False
    assert post_status(post["id"]) == "lent"

    returned = act(client, owner, request["id"], "return")
    assert returned.status_code == 200, returned.text
    data = returned.json()
    assert data["status"] == "returned"
    assert data["returned_at"] is not None
    assert data["completed_at"] is None      # completed is giveaway-only
    assert post_status(post["id"]) == "open"  # item can be borrowed again


def test_approve_without_duration_uses_default(client):
    # The messages page approves with no duration_days; it must keep
    # working and get the server default.
    owner, borrower, post, request = setup_request(client, terms="lend")
    data = act(client, owner, request["id"], "approve").json()
    assert data["duration_days"] == main.DEFAULT_DURATION_DAYS == 7


def test_duration_days_must_be_1_to_90(client):
    owner, borrower, post, request = setup_request(client, terms="lend")
    assert act(client, owner, request["id"], "approve", duration_days=0).status_code == 422
    assert act(client, owner, request["id"], "approve", duration_days=91).status_code == 422
    # Failed validation must not have changed the request.
    rows = client.get("/me/requests", headers=owner).json()
    assert rows[0]["status"] == "pending"


# ---------------------------------------------------------------- rent

def test_rent_snapshots_total_price_at_approval(client):
    owner, borrower, post, request = setup_request(client, terms="rent", price=100)
    data = act(client, owner, request["id"], "approve", duration_days=3).json()
    assert data["duration_days"] == 3
    assert data["total_price"] == 300.0      # 100/day x 3 days, frozen now

    data = act(client, owner, request["id"], "handover").json()
    assert data["total_price"] == 300.0
    assert parse(data["due_at"]) - parse(data["handed_over_at"]) == timedelta(days=3)


# ---------------------------------------------------------------- giveaway

def test_giveaway_handover_completes_and_cannot_be_returned(client):
    owner, borrower, post, request = setup_request(client, terms="giveaway")

    # Even if a duration is sent, a giveaway gets no period or price.
    data = act(client, owner, request["id"], "approve", duration_days=10).json()
    assert data["duration_days"] is None
    assert data["total_price"] is None

    data = act(client, owner, request["id"], "handover").json()
    assert data["status"] == "completed"
    assert data["handed_over_at"] is not None
    assert data["completed_at"] == data["handed_over_at"]
    assert data["due_at"] is None
    assert post_status(post["id"]) == "given"

    # A completed giveaway cannot be "returned".
    assert act(client, owner, request["id"], "return").status_code == 409


# ---------------------------------------------------------------- overdue

def test_overdue_is_derived_from_due_date(client):
    owner, borrower, post, request = setup_request(client, terms="lend")
    act(client, owner, request["id"], "approve", duration_days=2)
    act(client, owner, request["id"], "handover")

    rows = client.get("/me/requests", headers=borrower).json()
    assert rows[0]["is_overdue"] is False

    # Move the due date into the past, as if time had passed.
    db = SessionLocal()
    row = db.get(models.BorrowRequest, request["id"])
    row.due_at = datetime.now(timezone.utc) - timedelta(days=1)
    db.commit()
    db.close()

    rows = client.get("/me/requests", headers=borrower).json()
    assert rows[0]["status"] == "active"
    assert rows[0]["is_overdue"] is True

    # Once returned, it is history, not overdue.
    act(client, owner, request["id"], "return")
    rows = client.get("/me/requests", headers=borrower).json()
    assert rows[0]["is_overdue"] is False


# ---------------------------------------------------------------- permissions

def test_wrong_actor_is_forbidden(client):
    owner, borrower, post, request = setup_request(client, terms="lend")
    _, outsider = make_user(client, "Outsider", "outsider@example.com")

    # Borrower cannot approve/decline/hand over their own request.
    assert act(client, borrower, request["id"], "approve").status_code == 403
    assert act(client, borrower, request["id"], "decline").status_code == 403
    # Owner cannot cancel on the borrower's behalf.
    assert act(client, owner, request["id"], "cancel").status_code == 403
    # A third person does not even learn the request exists.
    assert act(client, outsider, request["id"], "approve").status_code == 404

    act(client, owner, request["id"], "approve")
    assert act(client, borrower, request["id"], "handover").status_code == 403
    act(client, owner, request["id"], "handover")
    assert act(client, borrower, request["id"], "return").status_code == 403


def test_invalid_transitions_are_rejected(client):
    owner, borrower, post, request = setup_request(client, terms="lend")

    # Cannot hand over or return something not yet approved/active.
    assert act(client, owner, request["id"], "handover").status_code == 409
    assert act(client, owner, request["id"], "return").status_code == 409

    act(client, owner, request["id"], "approve")
    # Cannot approve twice, decline after approval, or return before handover.
    assert act(client, owner, request["id"], "approve").status_code == 409
    assert act(client, owner, request["id"], "decline").status_code == 409
    assert act(client, owner, request["id"], "return").status_code == 409

    act(client, owner, request["id"], "handover")
    # Borrower cannot cancel once the item is with them.
    assert act(client, borrower, request["id"], "cancel").status_code == 409

    act(client, owner, request["id"], "return")
    # Returned is final.
    assert act(client, owner, request["id"], "return").status_code == 409
    assert act(client, owner, request["id"], "handover").status_code == 409


def test_decline_and_cancel_free_the_item(client):
    owner, borrower, post, request = setup_request(client, terms="lend")
    act(client, owner, request["id"], "approve")
    assert post_status(post["id"]) == "reserved"
    data = act(client, borrower, request["id"], "cancel").json()
    assert data["status"] == "cancelled"
    assert post_status(post["id"]) == "open"

    # After cancelling, the borrower may ask again; owner may decline.
    request2 = make_request(client, borrower, post["id"])
    data = act(client, owner, request2["id"], "decline").json()
    assert data["status"] == "declined"
    assert post_status(post["id"]) == "open"


def test_duplicate_open_request_is_blocked(client):
    owner, borrower, post, request = setup_request(client, terms="lend")
    response = client.post(
        f"/posts/{post['id']}/requests",
        json={"message": "Me again"},
        headers=borrower,
    )
    assert response.status_code == 409
