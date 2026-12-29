"""Test setup: run the real app against a throwaway SQLite database.

The environment variables must be set BEFORE importing main, because
database.py and security.py read them at import time (and now refuse to
start without them). A random SECRET_KEY is generated per test run, so
no secret value ever lives in the repo.
"""

import os
import secrets
import sys
import tempfile

# Make "import main" work no matter where pytest is started from.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

_tmpdir = tempfile.mkdtemp(prefix="sharekart-tests-")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmpdir, "test.db")
os.environ["SECRET_KEY"] = secrets.token_hex(32)

import pytest
from fastapi.testclient import TestClient

import main
from database import Base, engine


@pytest.fixture()
def client():
    """A fresh, empty database for every test."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    # The auth rate limiter counts per IP in memory, and every test
    # shares one IP, so forget previous attempts between tests.
    main.reset_auth_rate_limits()
    main._password_sets.clear()
    main._location_updates.clear()
    main.cache.clear()   # cached lists must not leak between tests
    with TestClient(main.app) as test_client:
        yield test_client


def make_user(client, name, email):
    """Register a user and return (user_id, auth_headers)."""
    response = client.post("/auth/register", json={
        "name": name, "email": email, "password": "test-password-123",
    })
    assert response.status_code == 201, response.text
    user_id = response.json()["id"]
    response = client.post("/auth/login", json={
        "email": email, "password": "test-password-123",
    })
    assert response.status_code == 200, response.text
    headers = {"Authorization": "Bearer " + response.json()["access_token"]}
    return user_id, headers


def make_post(client, headers, terms="lend", price=None, title="Test item"):
    body = {"title": title, "description": "For tests", "terms": terms}
    if price is not None:
        body["price"] = price
    response = client.post("/posts", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def make_request(client, headers, post_id):
    response = client.post(
        f"/posts/{post_id}/requests",
        json={"message": "Can I borrow this?"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def act(client, headers, request_id, action, duration_days=None):
    body = {"action": action}
    if duration_days is not None:
        body["duration_days"] = duration_days
    return client.patch(f"/requests/{request_id}", json=body, headers=headers)
