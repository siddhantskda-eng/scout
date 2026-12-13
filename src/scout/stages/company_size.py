"""Company size from the balanced model's own knowledge, cached per company.

Enrich asks only when the company's website and team page state no headcount. Answers are
cached in data/cache/company_size.json for 90 days, so a company is asked about once per
quarter, not once per run. The founder search reads the same cache to skip recruitment
firms.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout.llm.client import LLMError, Tier
from scout.llm.prompts import load as load_prompt
from scout.llm.schemas import CompanySizeGuess
from scout.log import get_logger
from scout.scoring import MODEL_METHOD, SizeEvidence
from scout.stages.base import StageContext

TTL_S = 90 * 24 * 3600
CACHE_FILE = "company_size.json"


@dataclass(frozen=True)
class SizeAnswer:
    known: bool
    band: str | None                 # None when the model does not know
    confidence: str
    recruiter: bool | None           # None: not asked (answers imported before the field)
    group: str | None
    reason: str

    def evidence(self) -> SizeEvidence | None:
        if not self.known or self.band is None:
            return None
        detail = self.reason + (f" (group: {self.group})" if self.group else "")
        return SizeEvidence(self.band, MODEL_METHOD, self.confidence, detail)


def _path(data_dir: Path) -> Path:
    return data_dir / "cache" / CACHE_FILE


def _load(data_dir: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(_path(data_dir).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _answer(entry: dict[str, Any]) -> SizeAnswer:
    return SizeAnswer(known=bool(entry.get("known")), band=entry.get("band"),
                      confidence=str(entry.get("confidence") or "low"),
                      recruiter=entry.get("recruiter"), group=entry.get("group"),
                      reason=str(entry.get("reason") or ""))


def cached(data_dir: Path, company_id: int, *, fresh_only: bool = True) -> SizeAnswer | None:
    entry = _load(data_dir).get(str(company_id))
    if entry is None:
        return None
    if fresh_only and time.time() - float(entry.get("at", 0)) > TTL_S:
        return None
    return _answer(entry)


def store(data_dir: Path, company_id: int, entry: dict[str, Any]) -> None:
    """Read-modify-write with no await in between, so concurrent items cannot clobber."""
    path = _path(data_dir)
    data = _load(data_dir)
    data[str(company_id)] = {**entry, "at": entry.get("at", time.time())}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True))
    tmp.replace(path)


def is_recruiter(data_dir: Path, company_id: int) -> bool:
    ans = cached(data_dir, company_id, fresh_only=False)
    return bool(ans and ans.recruiter)


async def model_size(ctx: StageContext, company_id: int, name: str, domain: str | None,
                     market: str | None, pm_titles: list[str]) -> SizeAnswer | None:
    """Cached answer, else ask the balanced model. None if it cannot be asked."""
    hit = cached(ctx.settings.data_dir, company_id)
    if hit is not None:
        return hit
    if ctx.llm is None or ctx.llm_ready() is not None:
        return None
    prompt = load_prompt("company_size")
    try:
        guess = await ctx.llm.parse(
            tier=Tier.BALANCED, prompt=prompt, schema=CompanySizeGuess,
            max_output_tokens=400,
            input=f"Company: {name}\nWebsite: {domain or 'unknown'}\nMarket: {market or ''}\n"
                  f"Hiring for: {'; '.join(pm_titles[:3])}")
    except LLMError as exc:  # budget, refusal, incomplete: leave the size unknown
        # (no money is spent past the budget; the founder search stops on it by itself)
        get_logger(run_id=ctx.run_id, stage="enrich").info("size_model_failed", error=repr(exc))
        return None
    known = guess.known and guess.size_band != "unknown"
    entry = {"known": known, "band": guess.size_band if known else None,
             "confidence": guess.confidence, "recruiter": guess.is_recruitment_firm,
             "group": guess.parent_or_group if guess.part_of_large_group else None,
             "reason": guess.reason, "model": ctx.settings.models.balanced,
             "prompt_version": prompt.version}
    store(ctx.settings.data_dir, company_id, entry)
    return _answer(entry)
