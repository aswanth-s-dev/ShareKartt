"""Tracking update: borrower proposes days, owner counters,
extensions, two-step return."""

from datetime import timedelta

import models
from conftest import act, make_post, make_user
from database import SessionLocal
from test_tracking import parse, post_status


def setup(client, terms="rent", price=100, requested=10):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, borrower = make_user(client, "Borrower", "borrower@example.com")
    post = make_post(client, owner, terms=terms, price=price)
    body = {"message": "hi"}
    if requested is not None:
        body["requested_duration_days"] = requested
    r = client.post(f"/posts/{post['id']}/requests", json=body, headers=borrower)
    assert r.status_code == 201, r.text
    return owner, borrower, post, r.json()


def patch(client, headers, rid, **body):
    return client.patch(f"/requests/{rid}", json=body, headers=headers)


def active_loan(client, **kw):
    owner, borrower, post, req = setup(client, **kw)
    act(client, owner, req["id"], "approve")
    data = act(client, owner, req["id"], "handover").json()
    return owner, borrower, post, req, data


def test_requested_duration_stored_and_used_at_approval(client):
    owner, borrower, post, req = setup(client, requested=10)
    assert req["requested_duration_days"] == 10
    assert req["duration_days"] is None
    # Owner approves without countering: proposal becomes agreement.
    data = act(client, owner, req["id"], "approve").json()
    assert data["duration_days"] == 10
    assert data["total_price"] == 1000.0


def test_owner_counter_changes_days_and_total(client):
    owner, borrower, post, req = setup(client, requested=10)
    data = act(client, owner, req["id"], "approve", duration_days=4).json()
    assert data["requested_duration_days"] == 10   # proposal still visible
    assert data["duration_days"] == 4              # counter wins
    assert data["total_price"] == 400.0
    # Borrower sees the final agreed terms.
    rows = client.get("/me/requests", headers=borrower).json()
    assert rows[0]["duration_days"] == 4 and rows[0]["total_price"] == 400.0


def test_requested_duration_validated(client):
    _, owner = make_user(client, "Owner", "owner@example.com")
    _, borrower = make_user(client, "Borrower", "borrower@example.com")
    post = make_post(client, owner, terms="lend")
    for bad in (0, 91, True):
        r = client.post(f"/posts/{post['id']}/requests",
                        json={"requested_duration_days": bad}, headers=borrower)
        assert r.status_code == 422, (bad, r.text)


def test_old_request_without_proposal_still_works(client):
    owner, borrower, post, req = setup(client, terms="lend", price=None,
                                       requested=None)
    assert req["requested_duration_days"] is None
    data = act(client, owner, req["id"], "approve").json()
    assert data["duration_days"] == 7   # default fallback


def test_giveaway_ignores_requested_days(client):
    owner, borrower, post, req = setup(client, terms="giveaway", price=None,
                                       requested=10)
    assert req["requested_duration_days"] is None
    act(client, owner, req["id"], "approve")
    data = act(client, owner, req["id"], "handover").json()
    assert data["status"] == "completed"
    assert patch(client, borrower, req["id"],
                 action="request_extension", extension_days=3).status_code == 409
    assert patch(client, borrower, req["id"],
                 action="mark_returned").status_code == 409


def test_extension_approve_extends_due_and_total(client):
    owner, borrower, post, req, handed = active_loan(client, requested=5)
    due_before = parse(handed["due_at"])
    r = patch(client, borrower, req["id"],
              action="request_extension", extension_days=3)
    assert r.status_code == 200, r.text
    assert r.json()["pending_extension_days"] == 3
    assert r.json()["extension_requested_at"] is not None
    # One pending at a time; owner cannot request, borrower cannot approve.
    assert patch(client, borrower, req["id"], action="request_extension",
                 extension_days=1).status_code == 409
    assert patch(client, owner, req["id"], action="request_extension",
                 extension_days=1).status_code == 403
    assert patch(client, borrower, req["id"],
                 action="approve_extension").status_code == 403

    data = patch(client, owner, req["id"], action="approve_extension").json()
    assert data["pending_extension_days"] is None
    assert data["duration_days"] == 8
    assert data["total_price"] == 800.0
    assert parse(data["due_at"]) - due_before == timedelta(days=3)
    # Nothing pending anymore.
    assert patch(client, owner, req["id"],
                 action="approve_extension").status_code == 409


def test_extension_decline_and_cancel(client):
    owner, borrower, post, req, handed = active_loan(client, requested=5)
    patch(client, borrower, req["id"], action="request_extension",
          extension_days=2)
    data = patch(client, owner, req["id"], action="decline_extension").json()
    assert data["pending_extension_days"] is None
    assert data["duration_days"] == 5 and data["total_price"] == 500.0

    patch(client, borrower, req["id"], action="request_extension",
          extension_days=2)
    assert patch(client, owner, req["id"],
                 action="cancel_extension").status_code == 403
    data = patch(client, borrower, req["id"], action="cancel_extension").json()
    assert data["pending_extension_days"] is None


def test_extension_cap_and_validation(client):
    owner, borrower, post, req, handed = active_loan(client, requested=90)
    # 90 + 90 = 180 is allowed; one more day is not.
    assert patch(client, borrower, req["id"], action="request_extension",
                 extension_days=90).status_code == 200
    patch(client, owner, req["id"], action="approve_extension")
    assert patch(client, borrower, req["id"], action="request_extension",
                 extension_days=1).status_code == 409
    for bad in (0, 91, True):
        assert patch(client, borrower, req["id"],
                     action="request_extension",
                     extension_days=bad).status_code == 422
    assert patch(client, borrower, req["id"],
                 action="request_extension").status_code == 422


def test_two_step_return_actor_matrix(client):
    owner, borrower, post, req, handed = active_loan(
        client, terms="lend", price=None, requested=5)
    # Owner cannot confirm before borrower marks; borrower cannot
    # use the owner's one-step return.
    assert patch(client, owner, req["id"],
                 action="confirm_return").status_code == 409
    assert act(client, borrower, req["id"], "return").status_code == 403
    assert patch(client, owner, req["id"],
                 action="mark_returned").status_code == 403

    data = patch(client, borrower, req["id"], action="mark_returned").json()
    assert data["status"] == "return_pending"
    assert data["returned_at"] is not None
    assert post_status(post["id"]) == "lent"      # not free until confirmed
    # No extension / re-mark while pending confirmation.
    assert patch(client, borrower, req["id"], action="request_extension",
                 extension_days=1).status_code == 409
    assert patch(client, borrower, req["id"],
                 action="mark_returned").status_code == 409
    assert patch(client, borrower, req["id"],
                 action="confirm_return").status_code == 403

    data = patch(client, owner, req["id"], action="confirm_return").json()
    assert data["status"] == "returned"
    assert post_status(post["id"]) == "open"


def test_owner_one_step_return_still_works(client):
    owner, borrower, post, req, handed = active_loan(
        client, terms="lend", price=None, requested=5)
    patch(client, borrower, req["id"], action="request_extension",
          extension_days=2)
    data = act(client, owner, req["id"], "return").json()
    assert data["status"] == "returned"
    assert data["pending_extension_days"] is None   # cleared on close
    assert post_status(post["id"]) == "open"
