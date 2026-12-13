"""Draft checker: code rules first, then a small-model fact check against the context.

A draft passes only when it has at least one sourced fact, every fact cites a URL from the
context, the body is under the word limit, and the model finds no unsupported claim.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from scout.llm.client import LLM, Tier
from scout.llm.prompts import load
from scout.llm.schemas import EmailDraft, FactCheck

MAX_WORDS = 120


def word_count(text: str) -> int:
    return len(re.findall(r"\b[\w'’-]+\b", text))


@dataclass
class CheckResult:
    passed: bool
    problems: list[str] = field(default_factory=list)


def rule_problems(draft: EmailDraft, allowed_urls: set[str]) -> list[str]:
    problems = []
    n = word_count(draft.body)
    if n >= MAX_WORDS:
        problems.append(f"body is {n} words; keep it under {MAX_WORDS}")
    if not draft.facts:
        problems.append("no sourced fact about the company: cite one from the context")
    norm = {u.rstrip("/") for u in allowed_urls}
    for f in draft.facts:
        if f.source_url.rstrip("/") not in norm:
            problems.append(f'fact "{f.claim}" cites {f.source_url}, which is not in the context')
    if "!" in draft.body:
        problems.append("no exclamation marks")
    return problems


async def check(llm: LLM, context_block: str, allowed_urls: set[str],
                draft: EmailDraft) -> CheckResult:
    problems = rule_problems(draft, allowed_urls)
    fc = await llm.parse(
        tier=Tier.SMALL, prompt=load("fact_check"), schema=FactCheck, max_output_tokens=600,
        input=f"<context>\n{context_block}\n</context>\n\n<email>\nSubject: {draft.subject}\n\n"
              f"{draft.body}\n</email>",
    )
    if not fc.passed:
        problems += [f'unsupported claim: "{c}"' for c in fc.unsupported_claims] or \
                    ["fact check failed"]
    return CheckResult(passed=not problems, problems=problems)
