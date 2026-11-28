from app.auth import can_review, hash_password, verify_password
from app.models import Role


def test_can_review_supervisor_true():
    assert can_review(Role.SUPERVISOR) is True


def test_can_review_worker_false():
    assert can_review(Role.WORKER) is False


def test_password_hash_round_trip():
    hashed = hash_password("demo1234")
    assert verify_password("demo1234", hashed) is True


def test_password_hash_rejects_wrong_password():
    hashed = hash_password("demo1234")
    assert verify_password("wrong-password", hashed) is False
