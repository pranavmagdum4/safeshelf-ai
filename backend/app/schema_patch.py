"""Additive schema patches - hand-written, idempotent, run on demand.

This project has no migration tool. Schema creation is `SQLModel.metadata.
create_all()` (see app/db.py), which only ever ADDS MISSING TABLES - it can
never alter an existing one. So a column added to a model after its table
already exists silently never reaches the database, and the model and the
live schema drift apart with nothing to detect it.

This module is the minimal, deliberate substitute: an ordered list of
additive-only DDL statements, each written with `ADD COLUMN IF NOT EXISTS`,
so running the whole script twice is a no-op the second time. Safe to run
before or after `create_all()`, and safe to run repeatedly.

Deliberately NOT a migration framework: no version table, no down-migrations,
no autogeneration, no dependency graph. Additive changes only - never a DROP,
never a type change, never a rename. That restriction is enforced in code
(see the guard in apply_patches), not just by convention: anything
non-additive is a real decision that needs a real tool and a real backup,
and this file should not be able to express one by accident.

Workflow when adding a column from here on:
  1. add the field to the model in app/models.py
  2. append the matching `ADD COLUMN IF NOT EXISTS` statement to PATCHES below
  3. run `python -m app.schema_patch` from backend/

Run from backend/:  python -m app.schema_patch
"""

import logging

from sqlalchemy import text

from app.db import engine

logger = logging.getLogger("schema_patch")

# (label, statement). Order is apply-order. Append new entries at the end -
# never edit or remove a statement that has already been applied to a real
# database, since this script has no notion of history and the only record
# that a patch ran is the column itself already existing.
PATCHES: list[tuple[str, str]] = [
    (
        # Stabilization pass: a human-set hold flag, so a batch can be pulled
        # out of normal FEFO/disposition handling pending a decision without
        # deleting it or faking its status. Default false = no behaviour
        # change for any existing row.
        "batch.quarantined",
        "ALTER TABLE batch ADD COLUMN IF NOT EXISTS quarantined BOOLEAN NOT NULL DEFAULT FALSE",
    ),
    (
        # Per-field confidence guard: which extracted fields were blanked as
        # unverified. NULL on older rows reads as "none".
        "scanevent.unverified_fields",
        "ALTER TABLE scanevent ADD COLUMN IF NOT EXISTS unverified_fields JSON",
    ),
]

# Every statement must contain this. It is what makes the script both
# additive-only and re-runnable, and it is the one invariant that keeps this
# file from quietly becoming a way to drop or rewrite a column.
_REQUIRED_CLAUSE = "ADD COLUMN IF NOT EXISTS"


def apply_patches() -> None:
    """Applies every statement in PATCHES inside one transaction. Postgres
    DDL is transactional, so a failure part-way leaves the schema untouched
    rather than half-patched.
    """
    for label, statement in PATCHES:
        if _REQUIRED_CLAUSE not in statement.upper():
            raise ValueError(
                f"refusing to run non-additive patch {label!r}: every statement must use "
                f"{_REQUIRED_CLAUSE!r} so this script stays additive-only and re-runnable"
            )

    with engine.begin() as conn:
        for label, statement in PATCHES:
            logger.info("applying %s: %s", label, statement)
            conn.execute(text(statement))
            logger.info("ok %s", label)

    logger.info("%d patch(es) applied", len(PATCHES))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    apply_patches()
