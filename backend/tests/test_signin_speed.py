"""Sign-in speed fixes (2026-12-29): lighter Argon2 parameters with
transparent rehash-on-login, so warm sign-in stops costing seconds
of throttled free-tier CPU."""

from argon2 import PasswordHasher

import security
from conftest import make_user
from database import SessionLocal
import models


def test_new_hashes_use_owasp_parameters():
    hashed = security.hash_password("test-password-123")
    # Argon2 encoded form carries its parameters: m=19456,t=2,p=1.
    assert "m=19456,t=2,p=1" in hashed
    assert security.verify_password("test-password-123", hashed)
    assert not security.needs_rehash(hashed)


def test_dummy_hash_matches_current_parameters():
    # Timing equalisation only works if the dummy verify costs the
    # same as a real one.
    assert "m=19456,t=2,p=1" in security.DUMMY_HASH


def test_old_parameter_hash_still_verifies_and_needs_rehash():
    old = PasswordHasher().hash("test-password-123")  # library defaults
    assert "m=65536,t=3,p=4" in old
    assert security.verify_password("test-password-123", old)
    assert security.needs_rehash(old)


def test_login_upgrades_old_hash(client):
    user_id, _ = make_user(client, "Old Hash", "oldhash@example.com")
    # Simulate an account created before the parameter change.
    db = SessionLocal()
    user = db.query(models.User).filter(models.User.id == user_id).first()
    user.password_hash = PasswordHasher().hash("test-password-123")
    db.commit()
    db.close()

    response = client.post("/auth/login", json={
        "email": "oldhash@example.com", "password": "test-password-123",
    })
    assert response.status_code == 200, response.text

    db = SessionLocal()
    user = db.query(models.User).filter(models.User.id == user_id).first()
    assert "m=19456,t=2,p=1" in user.password_hash
    db.close()

    # And the upgraded hash keeps working for the next sign-in.
    response = client.post("/auth/login", json={
        "email": "oldhash@example.com", "password": "test-password-123",
    })
    assert response.status_code == 200, response.text
