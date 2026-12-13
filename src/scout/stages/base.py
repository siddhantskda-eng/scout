"""Stage protocol and the context/result types shared by all stages."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from sqlalchemy.engine import Engine

from scout.connectors.base import Http
from scout.llm.client import LLM
from scout.settings import Settings

ItemKey = str


@dataclass
class RunParams:
    markets: list[str] = field(default_factory=lambda: ["SG", "AE"])
    signals: list[str] = field(default_factory=lambda: ["funding", "hiring"])
    lookback_months: int = 12
    person_ids: list[int] | None = None  # draft only these founders (Redraft)
    stop_after: str | None = None        # e.g. "enrich": review sizes before the founder search

    def to_dict(self) -> dict[str, Any]:
        return {
            "markets": self.markets,
            "signals": self.signals,
            "lookback_months": self.lookback_months,
            "person_ids": self.person_ids,
            "stop_after": self.stop_after,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RunParams:
        return cls(
            markets=list(d.get("markets", ["SG", "AE"])),
            signals=list(d.get("signals", ["funding", "hiring"])),
            lookback_months=int(d.get("lookback_months", 12)),
            person_ids=[int(x) for x in d["person_ids"]] if d.get("person_ids") else None,
            stop_after=d.get("stop_after") or None,
        )


@dataclass
class StageContext:
    settings: Settings
    engine: Engine
    http: Http
    run_id: int
    params: RunParams
    is_cancelled: Callable[[], bool] = lambda: False
    llm: LLM | None = None  # bound to the run and stage by the runner

    def llm_ready(self) -> str | None:
        """None when LLM calls can be made, else the reason they can't."""
        return self.llm.ready() if self.llm is not None else "no LLM client"


@dataclass
class StageResult:
    status: Literal["ok", "skipped", "failed"]
    counts: dict[str, int] = field(default_factory=dict)
    error: str | None = None


class Stage(Protocol):
    name: str
    version: str
    depends_on: list[str]
    uses_llm: bool

    def pending(self, ctx: StageContext) -> Iterable[ItemKey]: ...

    async def process(self, item: ItemKey, ctx: StageContext) -> StageResult: ...
