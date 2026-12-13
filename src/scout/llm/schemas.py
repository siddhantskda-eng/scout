"""Pydantic output models for OpenAI Structured Outputs (strict: every field required)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class FundingEvent(BaseModel):
    is_funding_round: bool
    company: str | None
    website: str | None
    round: str | None = Field(description="pre-seed, seed, series-a, series-b, series-c, other")
    amount: float | None = Field(description="Amount in the stated currency units, e.g. 3000000")
    currency: str | None
    announced_on: str | None = Field(description="ISO date YYYY-MM-DD")
    city: str | None
    investors: list[str]
    evidence_quote: str = Field(description="Verbatim sentence from the article")


class PMRoleCheck(BaseModel):
    is_product_management_role: bool
    reason: str


class SizeEstimate(BaseModel):
    band: Literal["1–10", "11–50", "51–200", "201–500", "500+"]
    method: str = Field(description="Short label, e.g. 'stated on website'")
    confidence: Literal["high", "medium", "low"]
    evidence_quote: str = Field(description="The evidence line relied on, copied verbatim")


class CompanySizeGuess(BaseModel):
    """Headcount from the model's own knowledge (no source): used only when the company's
    website and team page state nothing."""

    known: bool = Field(description="True only if you recognise this specific company")
    size_band: Literal["1–10", "11–50", "51–200", "201–500", "500+", "unknown"]
    part_of_large_group: bool
    parent_or_group: str | None
    is_recruitment_firm: bool = Field(
        description="True if the company is a recruitment, staffing or executive-search firm")
    confidence: Literal["high", "medium", "low"]
    reason: str = Field(description="One short sentence")


class Founder(BaseModel):
    full_name: str = Field(description="Name exactly as written in the source")
    given_name: str = Field(
        description="The person's given (first) name. For family-name-first names such as "
        "'Tan Wei Ming' this is 'Wei Ming'."
    )
    title: str | None = Field(description="Title as written, e.g. 'Co-founder & CEO'")
    is_founder: bool = Field(description="True only if the source says founder or co-founder")
    is_ceo: bool = Field(
        description="True if the source names this person the company's CEO, chief executive "
        "or managing director"
    )
    evidence_quote: str = Field(
        description="A short verbatim quote from the page that names this person as founder "
        "(or, for a CEO, that gives their name and CEO / managing director title)"
    )
    source_url: str = Field(description="URL of the page the quote was copied from")


class FounderList(BaseModel):
    founders: list[Founder]


class Fact(BaseModel):
    claim: str
    source_url: str


class EmailDraft(BaseModel):
    subject: str
    body: str
    facts: list[Fact]


class FactCheck(BaseModel):
    passed: bool
    unsupported_claims: list[str]
