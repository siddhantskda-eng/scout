import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel

from scout.db.models import Company, Person


def test_migrations_match_models(engine) -> None:
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), SQLModel.metadata)
    assert diff == []


def test_wal_and_view(engine) -> None:
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert conn.execute(text("SELECT COUNT(*) FROM v_results")).scalar() == 0


def test_person_unique_case_insensitive(engine) -> None:
    with Session(engine) as s:
        c = Company(name="Acme", domain="acme.sg")
        s.add(c)
        s.commit()
        s.add(Person(company_id=c.id, full_name="Priya Raman", first_name="priya",
                     evidence_quote="q", source_url="https://acme.sg/about"))
        s.commit()
        s.add(Person(company_id=c.id, full_name="priya raman", first_name="priya",
                     evidence_quote="q", source_url="https://acme.sg/about"))
        with pytest.raises(IntegrityError):
            s.commit()
