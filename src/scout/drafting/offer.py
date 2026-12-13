"""The user's offer (offer.md): load, save, version, restore.

`data/offer.md` is the live file. Every save writes it atomically, copies it to
`data/offers/offer-<UTC timestamp>.md` and records an `offer_version` row keyed by SHA-256,
so identical saves are no-ops. Restoring copies an old version back as a new save.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from scout.db.models import OfferVersion

EXAMPLE = Path("offer.example.md")


@dataclass(frozen=True)
class Offer:
    text: str
    version_id: int
    saved_at: str


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now() -> str:
    # Microseconds: "latest version" is decided by saved_at, and saves can be seconds apart.
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _paths(data_dir: Path) -> tuple[Path, Path]:
    return data_dir / "offer.md", data_dir / "offers"


def save(engine: Engine, data_dir: Path, text: str) -> Offer:
    """Write offer.md and record a version. Saving identical text returns that version."""
    live, versions_dir = _paths(data_dir)
    versions_dir.mkdir(parents=True, exist_ok=True)
    text = text.replace("\r\n", "\n")
    digest = _sha(text)
    with Session(engine) as s:
        existing = s.exec(select(OfferVersion).where(OfferVersion.sha256 == digest)).first()
    _atomic_write(live, text)
    if existing is not None:
        assert existing.id is not None
        # Restoring an identical old version makes it current again.
        with Session(engine) as s:
            row = s.get(OfferVersion, existing.id)
            assert row is not None
            row.saved_at = _now()
            s.add(row)
            s.commit()
            s.refresh(row)
            assert row.id is not None
            return Offer(text, row.id, row.saved_at)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    copy = versions_dir / f"offer-{stamp}.md"
    _atomic_write(copy, text)
    with Session(engine) as s:
        row = OfferVersion(sha256=digest, path=str(copy), saved_at=_now())
        s.add(row)
        s.commit()
        s.refresh(row)
        assert row.id is not None
        return Offer(text, row.id, row.saved_at)


def current(engine: Engine, data_dir: Path) -> Offer:
    """The live offer. First use seeds it from offer.example.md."""
    live, _ = _paths(data_dir)
    if not live.exists():
        seed = EXAMPLE.read_text(encoding="utf-8") if EXAMPLE.exists() else "# My offer\n"
        return save(engine, data_dir, seed)
    text = live.read_text(encoding="utf-8").replace("\r\n", "\n")
    with Session(engine) as s:
        latest = s.exec(select(OfferVersion).order_by(col(OfferVersion.saved_at).desc(),
                                                      col(OfferVersion.id).desc())).first()
    if latest is not None and latest.sha256 == _sha(text):
        assert latest.id is not None
        return Offer(text, latest.id, latest.saved_at)
    # A hand edit of offer.md becomes a new version the next time it is read.
    return save(engine, data_dir, text)


def versions(engine: Engine) -> list[OfferVersion]:
    with Session(engine) as s:
        return list(s.exec(select(OfferVersion).order_by(col(OfferVersion.saved_at).desc(),
                                                         col(OfferVersion.id).desc())).all())


def get(engine: Engine, version_id: int) -> Offer:
    """A saved version, read from its copy in data/offers."""
    with Session(engine) as s:
        row = s.get(OfferVersion, version_id)
    if row is None:
        raise ValueError(f"no offer version {version_id}")
    return Offer(Path(row.path).read_text(encoding="utf-8"), version_id, row.saved_at)


def restore(engine: Engine, data_dir: Path, version_id: int) -> Offer:
    return save(engine, data_dir, get(engine, version_id).text)


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
