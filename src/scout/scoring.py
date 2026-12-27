"""Pure rules: headcount band from gathered evidence, and the ICP fit score (0–100)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

BANDS = ["1–10", "11–50", "51–200", "201–500", "500+"]
_BAND_MAX = [10, 50, 200, 500]


def band_for(count: int) -> str:
    for band, top in zip(BANDS, _BAND_MAX, strict=False):
        if count <= top:
            return band
    return BANDS[-1]


def band_index(band: str | None) -> int | None:
    return BANDS.index(band) if band in BANDS else None


# --- Headcount ------------------------------------------------------------


@dataclass(frozen=True)
class SizeEvidence:
    band: str
    method: str          # short label shown in the UI, e.g. "from team page"
    confidence: str      # high, medium, low
    detail: str = ""     # quote or numbers behind it, for logs


@dataclass
class SizeInputs:
    stated: int | None = None          # headcount the website states
    stated_quote: str = ""
    team_count: int | None = None      # names counted on the team page (a lower bound)
    evidence: list[SizeEvidence] = field(default_factory=list)


STAGE_BANDS = {
    "pre-seed": "1–10", "seed": "11–50", "series-a": "11–50", "series-b": "51–200",
    "series-c": "201–500",
}
MODEL_METHOD = "model estimate"


def estimate_size(inp: SizeInputs) -> SizeEvidence | None:
    """From the company's own pages only: a stated headcount wins, else the team page.

    None when neither says anything: enrich then asks the balanced model (see
    stages/company_size.py). Job counts are not used: a search source only shows the roles
    it matched, which says nothing about headcount.
    """
    ev: list[SizeEvidence] = []
    if inp.stated:
        ev.append(SizeEvidence(band_for(inp.stated), "stated on website", "medium",
                               inp.stated_quote))
    if inp.team_count and inp.team_count >= 3:
        ev.append(SizeEvidence(band_for(inp.team_count), "from team page", "low",
                               f"{inp.team_count} people listed"))
    inp.evidence = ev
    if not ev:
        return None
    chosen, others = ev[0], ev[1:]
    idx = BANDS.index(chosen.band)
    agree = [e for e in others if BANDS.index(e.band) == idx]
    # A team page lists a subset of staff, so a smaller team-page band is no conflict.
    conflict = [e for e in others if BANDS.index(e.band) - idx >= 2]
    confidence = chosen.confidence
    if agree and not conflict:
        confidence = "high" if confidence == "medium" else "medium"
    if conflict:
        confidence = "low"
    method = chosen.method + ("; evidence conflicts" if conflict else "")
    return SizeEvidence(chosen.band, method, confidence, chosen.detail)


def size_from_stage(stage: str | None) -> SizeEvidence | None:
    """Last resort when the model does not know the company: the funding stage."""
    if stage in STAGE_BANDS:
        return SizeEvidence(STAGE_BANDS[stage], "from funding stage", "low", stage or "")
    return None


# --- ICP score ------------------------------------------------------------

STAGE_SCORE = {"pre-seed": 0.6, "seed": 0.9, "series-a": 1.0, "series-b": 0.8,
               "undisclosed": 0.6}  # unnamed round under the configured amount
SIZE_SCORE = {"1–10": 0.6, "11–50": 1.0, "51–200": 0.9, "201–500": 0.4, "500+": 0.0}
UNKNOWN = 0.4


@dataclass
class ICPInputs:
    stage: str | None
    size_band: str | None
    last_signal_date: str | None   # ISO date of the newest funding round or PM posting
    pm_roles: int
    sector_match: bool | None      # None when no sectors are configured
    lookback_months: int = 12
    allowed_stages: tuple[str, ...] = ("pre-seed", "seed", "series-a", "series-b")


def _months_ago(iso: str, now: datetime) -> float:
    dt = datetime.fromisoformat(iso[:19] if "T" in iso else iso[:10])
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return max(0.0, (now - dt).days / 30.44)


def icp_components(inp: ICPInputs, now: datetime | None = None) -> dict[str, float]:
    now = now or datetime.now(UTC)
    if inp.stage is None:
        stage = UNKNOWN
    elif inp.stage in inp.allowed_stages or inp.stage == "undisclosed":
        stage = STAGE_SCORE.get(inp.stage, 0.7)
    else:
        stage = 0.0
    size = SIZE_SCORE.get(inp.size_band or "", UNKNOWN)
    if inp.last_signal_date:
        try:
            months = _months_ago(inp.last_signal_date, now)
            recency = max(0.0, 1.0 - months / max(inp.lookback_months, 1))
        except ValueError:
            recency = UNKNOWN
    else:
        recency = UNKNOWN
    pm = 0.0 if inp.pm_roles <= 0 else 0.7 if inp.pm_roles == 1 else 0.85 if inp.pm_roles == 2 \
        else 1.0
    sector = 0.5 if inp.sector_match is None else (1.0 if inp.sector_match else 0.2)
    return {"stage": stage, "size": size, "recency": recency, "pm_roles": pm, "sector": sector}


def icp_score(inp: ICPInputs, weights: dict[str, float], now: datetime | None = None) -> int:
    comps = icp_components(inp, now)
    total_w = sum(weights.get(k, 0.0) for k in comps) or 1.0
    raw = sum(weights.get(k, 0.0) * v for k, v in comps.items()) / total_w
    return round(100 * raw)
