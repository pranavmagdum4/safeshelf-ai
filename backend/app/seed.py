from datetime import date, timedelta

from sqlmodel import Session, select

from app.auth import hash_password
from app.db import engine, init_db
from app.models import Category, POLine, POStatus, Product, PurchaseOrder, Role, Store, Supplier, User

STORES = [
    ("Demo Dark Store HSR", "BLR-HSR-01"),
    ("Demo Dark Store Koramangala", "BLR-KOR-02"),
]

# (username, role, store_code) - all seeded with the same demo password.
USERS = [
    ("worker1", Role.WORKER, "BLR-HSR-01"),
    ("super1", Role.SUPERVISOR, "BLR-HSR-01"),
    ("worker2", Role.WORKER, "BLR-KOR-02"),
    ("super2", Role.SUPERVISOR, "BLR-KOR-02"),
]
SEED_PASSWORD = "demo1234"

SUPPLIERS = [
    ("Amul Distribution", "AMUL"),
    ("Mother Dairy Foods", "MDF"),
    ("Britannia Industries", "BRIT"),
    ("Nestlé India", "NESTLE"),
    ("PepsiCo Foods", "PEPSICO"),
]

PRODUCTS = [
    # key, sku_code, name, brand, category, shelf_life_days
    ("milk", "AMUL-MILK-500", "Taaza Toned Milk 500ml", "Amul", Category.DAIRY, 4),
    ("dahi", "AMUL-DAHI-400", "Masti Dahi 400g", "Amul", Category.DAIRY, 15),
    ("paneer", "MD-PANEER-200", "Malai Paneer 200g", "Mother Dairy", Category.DAIRY, 20),
    ("bread", "BRIT-BREAD-400", "Whole Wheat Bread 400g", "Britannia", Category.BAKERY, 6),
    ("maggi", "MAGGI-NDL-70", "Masala Noodles 70g", "Nestlé", Category.PACKAGED, 270),
    ("lays", "LAYS-CLASSIC-52", "Classic Salted 52g", "PepsiCo", Category.SNACK, 120),
    ("juice", "REAL-JUICE-1L", "Mixed Fruit Juice 1L", "PepsiCo", Category.BEVERAGE, 180),
]


def seed() -> None:
    init_db()
    with Session(engine) as session:
        if session.exec(select(Supplier)).first():
            print("Seed data already present — skipping.")
            return

        stores = {code: Store(name=name, code=code) for name, code in STORES}
        session.add_all(stores.values())
        session.flush()

        users = [
            User(username=username, password_hash=hash_password(SEED_PASSWORD), role=role, store_id=stores[store_code].id)
            for username, role, store_code in USERS
        ]
        session.add_all(users)
        session.flush()

        # Suppliers and the SKU master are shared reference data, not store-scoped.
        suppliers = {code: Supplier(name=name, code=code) for name, code in SUPPLIERS}
        session.add_all(suppliers.values())
        session.flush()

        products = {
            key: Product(
                sku_code=sku_code,
                name=name,
                brand=brand,
                category=category,
                default_shelf_life_days=shelf_life_days,
            )
            for key, sku_code, name, brand, category, shelf_life_days in PRODUCTS
        }
        session.add_all(products.values())
        session.flush()

        today = date.today()
        store1_id = stores["BLR-HSR-01"].id

        # All existing demo POs belong to store 1; store 2 starts empty to
        # demonstrate store isolation cleanly.
        po_amul = PurchaseOrder(po_number="PO-1001", supplier_id=suppliers["AMUL"].id, store_id=store1_id, expected_delivery_date=today, status=POStatus.OPEN)
        po_britannia = PurchaseOrder(po_number="PO-1002", supplier_id=suppliers["BRIT"].id, store_id=store1_id, expected_delivery_date=today, status=POStatus.OPEN)
        po_pepsico = PurchaseOrder(po_number="PO-1003", supplier_id=suppliers["PEPSICO"].id, store_id=store1_id, expected_delivery_date=today, status=POStatus.OPEN)
        session.add_all([po_amul, po_britannia, po_pepsico])
        session.flush()

        def expiry_line(po, product, qty, batch_prefix, mfg_offset_days, expiry_error_days=0):
            mfg = today - timedelta(days=mfg_offset_days)
            correct_expiry = mfg + timedelta(days=product.default_shelf_life_days)
            return POLine(
                po_id=po.id,
                product_id=product.id,
                expected_qty=qty,
                expected_batch=f"{batch_prefix}{mfg.strftime('%y%m%d')}",
                expected_mfg_date=mfg,
                expected_expiry_date=correct_expiry + timedelta(days=expiry_error_days),
            )

        lines = [
            expiry_line(po_amul, products["milk"], 200, "AMLK", mfg_offset_days=2),
            expiry_line(po_amul, products["dahi"], 100, "ADHI", mfg_offset_days=12),
            expiry_line(po_britannia, products["bread"], 150, "BRD", mfg_offset_days=4),
            expiry_line(po_pepsico, products["lays"], 300, "LAYS", mfg_offset_days=60),
            # Deliberately wrong expected_expiry_date (+34 days off) to trigger
            # EXPIRY_MISMATCH once the reconciliation engine lands in Phase 3.
            expiry_line(po_pepsico, products["juice"], 120, "RJC", mfg_offset_days=75, expiry_error_days=34),
        ]
        session.add_all(lines)
        session.commit()

        print(
            f"Seeded {len(stores)} stores, {len(users)} users, {len(suppliers)} suppliers, "
            f"{len(products)} products, 3 POs, {len(lines)} PO lines."
        )


if __name__ == "__main__":
    seed()
