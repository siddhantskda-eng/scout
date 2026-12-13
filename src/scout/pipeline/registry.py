"""Ordered stage list. Stages not built yet are listed so the UI can show them greyed out."""

from __future__ import annotations

from dataclasses import dataclass

from scout.stages.base import Stage
from scout.stages.discover import Discover
from scout.stages.draft import DraftStage
from scout.stages.emails import Emails
from scout.stages.enrich import Enrich
from scout.stages.founders import Founders


@dataclass(frozen=True)
class StageInfo:
    name: str
    label: str
    description: str
    build_step: int
    pipeline: bool = True  # False: a manual step shown on the Run page, not run by the runner


STAGE_INFO: list[StageInfo] = [
    StageInfo("discover", "Discover", "funding news and job search", 2),
    StageInfo("enrich", "Enrich", "size, stage, ICP score", 3),
    StageInfo("founders", "Find founders", "cited from website and press", 4),
    StageInfo("emails", "Find emails", "first_name@domain + MX check", 4),
    StageInfo("draft", "Draft emails", "two angles per founder", 6),
    StageInfo("export", "Review", "approve, skip, export", 6, pipeline=False),
]


def build_stages() -> dict[str, Stage]:
    """Implemented stages, in run order."""
    return {"discover": Discover(), "enrich": Enrich(), "founders": Founders(),
            "emails": Emails(), "draft": DraftStage()}


def ordered_names() -> list[str]:
    implemented = build_stages()
    return [s.name for s in STAGE_INFO if s.name in implemented]
