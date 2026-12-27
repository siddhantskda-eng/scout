"""Draft: two angles (funding, hiring) per founder with an address, each fact-checked.
The hiring angle is written only while job search is on (config signals.hiring).

Item key is "<person_id>:<offer_version_id>", so editing the offer makes new work and a
re-run with the same offer does nothing. Founders who are approved, exported, skipped or on
the do-not-contact list are left alone unless Redraft names them (RunParams.person_ids).
"""

from __future__ import annotations

from sqlmodel import Session, col, select

from scout.db import repo
from scout.db.models import Company, Draft, EmailAddress, Person, utcnow
from scout.drafting import offer as offer_mod
from scout.drafting.writer import (
    VARIANTS,
    facts_json,
    load_context,
    style_examples,
    system_prompt,
    write_variant,
)
from scout.llm.prompts import Prompt
from scout.log import get_logger
from scout.stages.base import ItemKey, StageContext, StageResult
from scout.stages.enrich import Enrich


class DraftStage:
    name = "draft"
    version = "1"
    depends_on = ["emails"]
    uses_llm = True

    def __init__(self) -> None:
        self._prompt: Prompt | None = None
        self._prompt_offer = 0

    def pending(self, ctx: StageContext) -> list[ItemKey]:
        offer = offer_mod.current(ctx.engine, ctx.settings.data_dir)
        wanted = ctx.params.person_ids
        with Session(ctx.engine) as s:
            rows = s.exec(
                select(Person, EmailAddress, Company)
                .join(EmailAddress, col(EmailAddress.person_id) == col(Person.id))
                .join(Company, col(Company.id) == col(Person.company_id))
            ).all()
            done_this_offer = set(s.exec(
                select(Draft.person_id).where(Draft.offer_version_id == offer.version_id)
            ).all())
            dnc = {p.id for p, e, c in rows if repo.is_dnc(s, e.address, c.domain)}
        status = repo.person_review_status(ctx.engine)

        skip = set(ctx.settings.founders.skip_size_bands)  # no drafts at 500+ companies
        people = [(p.id, p.company_id) for p, _, c in rows
                  if p.id is not None and p.id not in dnc and c.size_band not in skip]
        if wanted:  # Redraft: exactly these founders, unless already exported
            ids = [pid for pid, _ in people if pid in set(wanted) and status.get(pid) != "exported"]
        else:
            company_ids = {int(i) for i in Enrich().pending(ctx)}
            ids = [pid for pid, cid in people
                   if cid in company_ids and pid not in done_this_offer
                   and status.get(pid) not in ("approved", "exported", "skipped")]
        return [f"{pid}:{offer.version_id}" for pid in ids]

    def _system_prompt(self, ctx: StageContext, offer_version_id: int) -> Prompt:
        # Built once per run so the prefix stays byte-identical (prompt caching). The offer
        # comes from the item's version, so saving offer.md mid-run cannot mislabel drafts.
        if self._prompt is None or self._prompt_offer != offer_version_id:
            offer = offer_mod.get(ctx.engine, offer_version_id)
            with Session(ctx.engine) as s:
                examples = style_examples(s)
            self._prompt = system_prompt(offer, ctx.settings.sender, examples)
            self._prompt_offer = offer_version_id
        return self._prompt

    async def process(self, item: ItemKey, ctx: StageContext) -> StageResult:
        log = get_logger(run_id=ctx.run_id, stage=self.name, item_key=item)
        reason = ctx.llm_ready()
        if reason is not None or ctx.llm is None:
            return StageResult("failed", error=f"cannot draft: {reason}")
        person_id, offer_version_id = (int(x) for x in item.split(":"))
        with Session(ctx.engine) as s:
            dc = load_context(s, person_id)
        if dc is None:
            return StageResult("skipped", error="founder no longer exists")
        allowed = ctx.settings.active_signals(list(VARIANTS))  # no hiring angle when off
        variants = [v for v in VARIANTS if dc.has(v) and v in allowed]
        if not variants:
            return StageResult("skipped", error="no funding round or open PM role to cite")

        prompt = self._system_prompt(ctx, offer_version_id)
        written = [await write_variant(ctx.llm, prompt, dc, v, ctx.settings.sender)
                   for v in variants]

        with Session(ctx.engine) as s:
            for w in written:
                row = s.exec(select(Draft).where(
                    Draft.person_id == person_id, Draft.offer_version_id == offer_version_id,
                    Draft.variant == w.variant)).first()
                row = row or Draft(person_id=person_id, offer_version_id=offer_version_id,
                                   variant=w.variant, subject="", body="")
                row.subject, row.body = w.subject, w.body
                row.facts_json, row.check_passed = facts_json(w.facts), w.check.passed
                row.status, row.edited_body = "drafted", None
                row.prompt_version, row.updated_at = prompt.version, utcnow()
                s.add(row)
            s.commit()

        failed = sum(not w.check.passed for w in written)
        log.info("drafted", variants=variants, check_failed=failed)
        return StageResult("ok", {"drafts": len(written), "check_failed": failed,
                                  "retried": sum(w.attempts > 1 for w in written)})
