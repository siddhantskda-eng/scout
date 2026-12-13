"""Emails: first_name@domain for every founder, plus an MX check. No LLM, no finder services.

Collision: two founders at one company with the same address are both flagged for manual
review. `email_address.address` is unique, so the first keeps the address and the second
gets no address until someone reviews it (reported as a skipped item).
"""

from __future__ import annotations

from sqlmodel import Session, select

from scout.db.models import Company, EmailAddress, Person, utcnow
from scout.emails.generate import RULE, address, email_domain
from scout.emails.mx import MXChecker
from scout.log import get_logger
from scout.stages.base import ItemKey, StageContext, StageResult
from scout.stages.enrich import Enrich


class Emails:
    name = "emails"
    version = "1"
    depends_on = ["founders"]
    uses_llm = False

    def pending(self, ctx: StageContext) -> list[ItemKey]:
        company_ids = {int(i) for i in Enrich().pending(ctx)}
        skip = set(ctx.settings.founders.skip_size_bands)
        with Session(ctx.engine) as s:
            people = s.exec(select(Person)).all()
            large = {c.id for c in s.exec(select(Company)).all() if c.size_band in skip}
        # No addresses for founders at companies the founder search skips (500+).
        return [str(p.id) for p in people
                if p.company_id in company_ids and p.company_id not in large]

    async def process(self, item: ItemKey, ctx: StageContext) -> StageResult:
        log = get_logger(run_id=ctx.run_id, stage=self.name, item_key=item)
        with Session(ctx.engine) as s:
            person = s.get(Person, int(item))
            if person is None:
                return StageResult("skipped", error="person no longer exists")
            company = s.get(Company, person.company_id)
            if company is None or not company.domain:
                return StageResult("skipped", error="company has no domain")
            addr = address(person.full_name, None, company.domain,
                           local=person.first_name or None)
            domain = email_domain(company.domain)
        if not addr or not domain:
            return StageResult("skipped", error="could not build an address")

        mx_ok = await MXChecker(ctx.settings.data_dir / "cache").has_mx(domain)

        with Session(ctx.engine) as s:
            owner = s.exec(select(EmailAddress).where(EmailAddress.address == addr)).first()
            mine = s.exec(select(EmailAddress).where(EmailAddress.person_id == int(item))).first()
            if owner is not None and owner.person_id != int(item):
                other = s.get(Person, owner.person_id)
                if other is not None and other.company_id == person.company_id:
                    owner.collision_flag = True
                    s.add(owner)
                    s.commit()
                    log.info("collision", address=addr, with_person=owner.person_id)
                    return StageResult("skipped", {"collisions": 1},
                                       error=f"collision: {addr} already belongs to "
                                             f"{other.full_name}; review manually")
                return StageResult("skipped", error=f"{addr} belongs to another company")
            row = mine or EmailAddress(person_id=int(item), address=addr)
            row.address, row.rule, row.mx_ok, row.generated_at = addr, RULE, mx_ok, utcnow()
            s.add(row)
            s.commit()

        counts = {"emails": 1, "no_mx": 1 if mx_ok is False else 0,
                  "mx_unknown": 1 if mx_ok is None else 0}
        log.info("email", address=addr, mx_ok=mx_ok)
        return StageResult("ok", counts)
