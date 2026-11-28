"""One-off FSSAI / Legal Metrology compliance corpus seed (Phase 25).

Run manually, once, from backend/ with the venv active:

    .venv/Scripts/python -m app.seed_fssai_corpus

Not run automatically at startup or in tests - same convention as
app/seed.py. Embeds each chunk locally via app.embeddings (zero API cost)
and inserts into FssaiChunk. Idempotent: clears any existing rows first, so
re-running after editing CHUNKS below doesn't leave stale duplicates.

SOURCING (per explicit instruction: keep this small and clearly-sourced -
10 trustworthy chunks beats 500 sketchy ones):

Every chunk below is a REAL, independently-checkable regulation, not
AI-recalled text taken on faith. Each was located via live web search
(WebSearch/WebFetch) against the source shown in source_ref, in this
session, and cross-checked against at least one other independent mirror
before being included here:

- FSS (Packaging and Labelling) Regulations, 2011 definitions/clauses:
  primary source https://www.fssai.gov.in/upload/uploadfiles/files/Packaging_Labelling_Regulations.pdf
  (official FSSAI PDF); wording cross-checked against
  https://www.legitquest.com/act/food-safety-and-standards-packaging-and-labelling-regulations-2011/ccb7 .
  CAVEAT: the official PDF is a scanned/compressed document this
  environment could not OCR directly, so the sub-clause numbers here
  (e.g. "Regulation 1.2.1(1)") come from the legitquest.com mirror's own
  extraction, not a direct read of the primary PDF - the regulation NAME
  and the definitional TEXT are corroborated across multiple independent
  sources and are high-confidence; treat the exact sub-clause numbering as
  best-effort, not pixel-perfect legal citation.
- Legal Metrology (Packaged Commodities) Rules, 2011, Rule 6: sourced
  directly from https://indiankanoon.org/doc/38209662/ (a primary Indian
  legal-text repository, not a paraphrase site) - higher confidence on
  exact wording and rule number.
- Food Safety and Standards Act, 2006, Section 26(2): sourced directly
  from https://indiankanoon.org/doc/1777905/ , same repository.

If you expand this corpus later, keep this same discipline: real source,
checkable URL, and flag any uncertainty about exact clause numbering rather
than presenting a guess as verified.
"""

from sqlmodel import Session, select

from app.db import engine, init_db
from app.embeddings import embed_text
from app.models import FssaiChunk

CHUNKS = [
    {
        "title": "\"Best before\" date - definition",
        "source_ref": "FSS (Packaging and Labelling) Regulations, 2011, Regulation 1.2.1(1) "
        "(https://www.fssai.gov.in/upload/uploadfiles/files/Packaging_Labelling_Regulations.pdf)",
        "chunk_text": (
            "\"Best before\" means the date which signifies the end of the period under any stated storage "
            "conditions during which the food shall remain fully marketable and shall retain any specific "
            "qualities for which tacit or express claims have been made. Beyond that date, the food may still "
            "be perfectly safe to consume, though its quality may have diminished. However, the food shall not "
            "be sold if at any stage the product becomes unsafe."
        ),
    },
    {
        "title": "\"Use by date\" / \"Expiry date\" - definition and sale prohibition",
        "source_ref": "FSS (Packaging and Labelling) Regulations, 2011, Regulation 1.2.1(10) "
        "(https://www.fssai.gov.in/upload/uploadfiles/files/Packaging_Labelling_Regulations.pdf)",
        "chunk_text": (
            "\"Use by date\", \"Recommended last consumption date\", or \"Expiry date\" means the date which "
            "signifies the end of the estimated period under any stated storage conditions, after which the "
            "food probably will not have the quality and safety attributes normally expected by the consumers, "
            "and the food shall not be sold."
        ),
    },
    {
        "title": "Batch/Lot/Code number - definition and mandatory declaration",
        "source_ref": "FSS (Packaging and Labelling) Regulations, 2011, Regulations 1.2.1(5) and 2.2.2(8) "
        "(https://www.fssai.gov.in/upload/uploadfiles/files/Packaging_Labelling_Regulations.pdf)",
        "chunk_text": (
            "Lot number, code number, or batch number means the number, in numerals or alphabets or a "
            "combination, representing the lot/code/batch, preceded by the words \"Lot No\", \"Lot\", \"Code "
            "number\", \"Code\", \"Batch No\", \"Batch\", or a similar distinguishing prefix, by which the food "
            "can be traced in manufacture and identified in distribution. A batch number or code number or lot "
            "number, being a mark of identification by which the food can be traced in manufacture and "
            "identified in distribution, shall be given on the label."
        ),
    },
    {
        "title": "Manufacturer/packer/importer name and address - mandatory declaration",
        "source_ref": "Legal Metrology (Packaged Commodities) Rules, 2011, Rule 6(a) (https://indiankanoon.org/doc/38209662/)",
        "chunk_text": (
            "Every package shall bear the name and address of the manufacturer; and where the manufacturer is "
            "not the packer, the name and address of the manufacturer and packer; and for any imported package, "
            "the name and address of the importer, shall be mentioned on the package."
        ),
    },
    {
        "title": "Net quantity - mandatory declaration",
        "source_ref": "Legal Metrology (Packaged Commodities) Rules, 2011, Rule 6(c) (https://indiankanoon.org/doc/38209662/)",
        "chunk_text": (
            "The net quantity, in terms of the standard unit of weight or measure, of the commodity contained "
            "in the package, or, where the commodity is packed or sold by number, the number of the commodity "
            "contained in the package, shall be mentioned on the package."
        ),
    },
    {
        "title": "Date of manufacture/packing - mandatory declaration",
        "source_ref": "Legal Metrology (Packaged Commodities) Rules, 2011, Rule 6(d) (https://indiankanoon.org/doc/38209662/)",
        "chunk_text": (
            "The month and year in which the commodity is manufactured, or pre-packed, or imported, shall be "
            "mentioned on the package."
        ),
    },
    {
        "title": "Maximum Retail Price (MRP) - mandatory declaration",
        "source_ref": "Legal Metrology (Packaged Commodities) Rules, 2011, Rule 6(e) (https://indiankanoon.org/doc/38209662/)",
        "chunk_text": (
            "The retail sale price of the package shall clearly indicate that it is the maximum retail price, "
            "inclusive of all taxes, and the price in rupees and paise shall be rounded off to the nearest "
            "rupee or fifty paise."
        ),
    },
    {
        "title": "Prohibition on selling unsafe or misbranded food",
        "source_ref": "Food Safety and Standards Act, 2006, Section 26(2)(i)-(ii) (https://indiankanoon.org/doc/1777905/)",
        "chunk_text": (
            "No food business operator shall himself or by any person on his behalf manufacture, store, sell "
            "or distribute any article of food which is unsafe; or which is misbranded or sub-standard or "
            "contains extraneous matter."
        ),
    },
]


def seed_fssai_corpus() -> None:
    init_db()
    with Session(engine) as session:
        existing = session.exec(select(FssaiChunk)).all()
        for chunk in existing:
            session.delete(chunk)
        session.commit()

        for entry in CHUNKS:
            embedding = embed_text(entry["chunk_text"])
            session.add(
                FssaiChunk(
                    title=entry["title"],
                    source_ref=entry["source_ref"],
                    chunk_text=entry["chunk_text"],
                    embedding=embedding,
                )
            )
        session.commit()

    print(f"Seeded {len(CHUNKS)} FssaiChunk rows (embeddings computed locally, zero API cost).")


if __name__ == "__main__":
    seed_fssai_corpus()
