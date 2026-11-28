from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.auth import hash_password
from app.db import engine
from app.main import app
from app.models import Batch, BatchStatus, Category, Product, Role, Store, Supplier, User


@pytest.fixture
def worklist_store():
    with Session(engine) as session:
        store = Store(name="Worklist Test Store", code="TEST-WORKLIST-01")
        supplier = Supplier(name="Worklist Test Supplier", code="WL-SUP-1")
        product = Product(
            sku_code="WL-SKU-1", name="Worklist Test Product", brand="TestBrand",
            category=Category.PACKAGED, default_shelf_life_days=30,
        )
        session.add_all([store, supplier, product])
        session.commit()
        session.refresh(store)
        session.refresh(supplier)
        session.refresh(product)

        store_id, supplier_id, product_id = store.id, supplier.id, product.id

        user = User(
            username="wl_test_super", password_hash=hash_password("demo1234"),
            role=Role.SUPERVISOR, store_id=store_id,
        )
        session.add(user)
        session.commit()

        yield store, supplier, product

    # Plain ints, not the (now-detached) ORM objects - the commit above
    # expires their attributes, and nothing in the test body is guaranteed
    # to touch them again before teardown re-attaches a fresh session.
    with Session(engine) as session:
        for batch in session.exec(select(Batch).where(Batch.store_id == store_id)).all():
            session.delete(batch)
        user_row = session.exec(select(User).where(User.username == "wl_test_super")).first()
        if user_row:
            session.delete(user_row)
        session.commit()
        session.delete(session.get(Product, product_id))
        session.delete(session.get(Supplier, supplier_id))
        session.delete(session.get(Store, store_id))
        session.commit()


def _login(client: TestClient, username: str, password: str = "demo1234") -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def test_worklist_buckets_batches_correctly_and_exposes_received_date(worklist_store):
    store, supplier, product = worklist_store
    received = date(2031, 5, 1)

    with Session(engine) as session:
        pull_now = Batch(
            store_id=store.id, product_id=product.id, supplier_id=supplier.id,
            batch_code="PN1", printed_expiry=date(2031, 5, 2), received_date=received,
            unit_count=5, remaining_life_days=0, status=BatchStatus.ACTIVE, source_scan_id=1,
        )
        watch = Batch(
            store_id=store.id, product_id=product.id, supplier_id=supplier.id,
            batch_code="W1", printed_expiry=date(2031, 5, 15), received_date=received,
            unit_count=8, remaining_life_days=10, status=BatchStatus.ACTIVE, source_scan_id=1,
        )
        ok = Batch(
            store_id=store.id, product_id=product.id, supplier_id=supplier.id,
            batch_code="OK1", printed_expiry=date(2031, 6, 1), received_date=received,
            unit_count=12, remaining_life_days=25, status=BatchStatus.ACTIVE, source_scan_id=1,
        )
        # An inactive (already-pulled) batch must not appear at all.
        pulled = Batch(
            store_id=store.id, product_id=product.id, supplier_id=supplier.id,
            batch_code="PULLED1", printed_expiry=date(2031, 5, 2), received_date=received,
            unit_count=3, remaining_life_days=0, status=BatchStatus.PULLED, source_scan_id=1,
        )
        session.add_all([pull_now, watch, ok, pulled])
        session.commit()

    with TestClient(app) as client:
        token = _login(client, "wl_test_super")
        res = client.get("/api/worklist", headers={"Authorization": f"Bearer {token}"})

    assert res.status_code == 200
    body = res.json()
    assert [item["batch_code"] for item in body["pull_now"]] == ["PN1"]
    assert [item["batch_code"] for item in body["watch"]] == ["W1"]
    assert [item["batch_code"] for item in body["ok"]] == ["OK1"]
    assert body["counts"] == {"pull_now": 1, "watch": 1, "ok": 1}

    all_items = body["pull_now"] + body["watch"] + body["ok"]
    assert all(item["received_date"] == "2031-05-01" for item in all_items)


def test_worklist_is_store_scoped(worklist_store):
    store, _supplier, _product = worklist_store
    with TestClient(app) as client:
        token = _login(client, "wl_test_super")
        res = client.get("/api/worklist", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    body = res.json()
    # The fresh test store has no batches of its own yet - real batches from
    # the seeded demo store (worker1/super1) must not leak in.
    assert body["pull_now"] == []
    assert body["watch"] == []
    assert body["ok"] == []
