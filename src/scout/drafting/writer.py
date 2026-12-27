"""Draft writer: one context block per founder, two angles (funding, hiring), each checked.

The system prompt, the offer and the style examples come first and stay byte-identical
across calls in a run (prompt caching); the per-founder context comes last. The signature
and opt-out line are appended by code so every draft carries them.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from sqlmodel import Session, col, select

from scout.db.models import Company, Draft, JobPosting, Person, Signal
from scout.drafting.checker import CheckResult, check
from scout.drafting.offer import Offer
from scout.emails.generate import normalize_token
from scout.llm.client import LLM, Tier
from scout.llm.prompts import Prompt, load
from scout.llm.schemas import EmailDraft
from scout.settings import MARKET_NAMES, SenderCfg

OPT_OUT = 'Not relevant? Reply "no" and I won\'t follow up.'
VARIANTS = ("funding", "hiring")
ROUND_LABELS = {"pre-seed": "pre-seed", "seed": "seed", "series-a": "Series A",
                "series-b": "Series B", "series-c": "Series C", "other": "funding",
                "undisclosed": "funding"}


def greeting_name(full_name: str, first_name: str) -> str:
    """'Tan Wei Ming' + 'weiming' -> 'Wei Ming'; falls back to the first word."""
    words = [w for w in re.split(r"\s+", full_name.strip()) if w]
    norm = [normalize_token(w) for w in words]
    for i in range(len(words)):
        for j in range(i + 1, len(words) + 1):
            if "".join(norm[i:j]) == first_name:
                return " ".join(words[i:j])
    return words[0] if words else first_name.title()


@dataclass
class DraftContext:
    person_id: int
    founder: str
    greeting: str
    title: str | None
    founder_source: str
    evidence: str
    company: str
    domain: str | None
    market: str | None
    funding: list[tuple[str, str | None, str]] = field(default_factory=list)  # summary, date, url
    roles: list[tuple[str, str]] = field(default_factory=list)                 # title, url
    careers_url: str | None = None
    role: str = "founder"  # founder | ceo (named CEO; not confirmed as a founder)

    @property
    def allowed_urls(self) -> set[str]:
        urls = {self.founder_source, *(u for _, _, u in self.funding), *(u for _, u in self.roles)}
        if self.careers_url:
            urls.add(self.careers_url)
        if self.domain:
            urls |= {f"https://{self.domain}", f"https://{self.domain}/"}
        return urls

    def has(self, variant: str) -> bool:
        return bool(self.funding) if variant == "funding" else bool(self.roles)

    def block(self) -> str:
        lines = [f'<company name="{self.company}" website="https://{self.domain or ""}" '
                 f'market="{MARKET_NAMES.get(self.market or "", self.market or "")}">']
        for summary, date, url in self.funding:
            lines.append(f'  <funding date="{date or ""}" source="{url}">{summary}</funding>')
        if self.roles:
            for title, url in self.roles:
                lines.append(f'  <open_role source="{url}">{title}</open_role>')
            if self.careers_url:
                lines.append(f'  <careers_page source="{self.careers_url}"/>')
        role = "founder" if self.role == "founder" else "CEO, not confirmed as a founder"
        lines.append(f'  <founder name="{self.founder}" given_name="{self.greeting}" '
                     f'title="{self.title or ""}" role="{role}" source="{self.founder_source}">'
                     f"{self.evidence}</founder>")
        lines.append("</company>")
        return "\n".join(lines)


def load_context(session: Session, person_id: int) -> DraftContext | None:
    person = session.get(Person, person_id)
    if person is None:
        return None
    company = session.get(Company, person.company_id)
    if company is None:
        return None
    funding = session.exec(
        select(Signal).where(Signal.company_id == company.id, Signal.type == "funding")
        .order_by(col(Signal.date).desc())
    ).all()
    roles = session.exec(
        select(JobPosting).where(JobPosting.company_id == company.id,
                                 JobPosting.is_pm == True,  # noqa: E712
                                 col(JobPosting.closed_at).is_(None))
        .order_by(col(JobPosting.posted_at).desc())
    ).all()
    assert person.id is not None
    return DraftContext(
        person_id=person.id, founder=person.full_name,
        greeting=greeting_name(person.full_name, person.first_name),
        title=person.title, founder_source=person.source_url, evidence=person.evidence_quote,
        company=company.name, domain=company.domain, market=company.market,
        funding=[(f.summary or "", f.date, f.source_url) for f in funding[:2]],
        roles=[(j.title, j.job_url) for j in roles[:3]], careers_url=company.careers_url,
        role=person.role,
    )


def style_examples(session: Session, limit: int = 3) -> list[tuple[str, str]]:
    rows = session.exec(
        select(Draft).where(col(Draft.status).in_(["approved", "exported"]))
        .order_by(col(Draft.updated_at).desc()).limit(limit)
    ).all()
    return [(d.subject, d.edited_body or d.body) for d in rows]


def system_prompt(offer: Offer, sender: SenderCfg, examples: list[tuple[str, str]]) -> Prompt:
    base = load("draft_writer")
    parts = [base.text, "", "<offer>", offer.text.strip(), "</offer>", "",
             f"Sender: {sender.name}"]
    if examples:
        parts += ["", "Approved past emails (style examples only, not facts):"]
        for subject, body in examples:
            parts += ["<example>", f"Subject: {subject}", body.strip(), "</example>"]
    return Prompt(name=base.name, version=base.version, text="\n".join(parts))


def signature(sender: SenderCfg) -> str:
    lines = [sender.name.strip()] if sender.name.strip() else []
    if sender.contact.strip():
        lines.append(sender.contact.strip())
    return "\n".join(lines)


def finalize(body: str, sender: SenderCfg) -> str:
    sig = signature(sender)
    return body.strip() + (f"\n\n{sig}" if sig else "") + f"\n\n{OPT_OUT}"


@dataclass
class WrittenDraft:
    variant: str
    subject: str
    body: str           # with signature and opt-out
    facts: list[dict[str, str]]
    check: CheckResult
    attempts: int


async def write_variant(llm: LLM, prompt: Prompt, ctx: DraftContext, variant: str,
                        sender: SenderCfg) -> WrittenDraft:
    """Write, check, and retry once with the checker's feedback."""
    feedback = ""
    draft: EmailDraft | None = None
    result: CheckResult | None = None
    attempts = 0
    for _ in (1, 2):
        attempts += 1
        user = f"{ctx.block()}\n\nAngle: {variant}"
        if feedback:
            user += f"\n\nYour previous draft was rejected. Fix these problems:\n{feedback}"
        draft = await llm.parse(tier=Tier.BALANCED, prompt=prompt, input=user,
                                schema=EmailDraft, max_output_tokens=1200)
        result = await check(llm, ctx.block(), ctx.allowed_urls, draft)
        if result.passed:
            break
        feedback = "\n".join(f"- {p}" for p in result.problems)
    assert draft is not None and result is not None
    return WrittenDraft(
        variant=variant, subject=draft.subject.strip(), body=finalize(draft.body, sender),
        facts=[f.model_dump() for f in draft.facts], check=result, attempts=attempts,
    )


def facts_json(facts: list[dict[str, str]]) -> str:
    return json.dumps(facts, ensure_ascii=False)
