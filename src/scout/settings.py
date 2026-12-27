"""Typed settings: config.yaml + SCOUT_-prefixed env vars + OPENAI_API_KEY from .env."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import AliasChoices, BaseModel, Field, SecretStr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

MARKET_NAMES = {"SG": "Singapore", "AE": "UAE"}


class MarketCfg(BaseModel):
    locations: list[str]


class SignalsCfg(BaseModel):
    funding: bool = True
    # Job search (MyCareersFuture, Workable) as a source of companies. Off in
    # config.example.yaml since 27 Dec 2026: only funded companies are researched.
    hiring: bool = True
    lookback_months: int = 12
    # A round the article does not name (no seed / Series label) still counts as early stage
    # when its stated amount is below this, in USD. Rounds with no amount stay out.
    undisclosed_round_max_usd: float = 30_000_000


class HiringCfg(BaseModel):
    include: list[str] = Field(
        default_factory=lambda: [
            "product manager",
            "head of product",
            "product lead",
            "product owner",
            "vp product",
            "product director",
            "pm",
        ]
    )
    exclude: list[str] = Field(
        default_factory=lambda: ["marketing", "project", "intern", "product design"]
    )
    # Read jobs from companies' own Greenhouse, Lever, Ashby and Workable boards (the
    # `job_board` table). Off: hiring comes from job search only; boards stay recorded.
    read_job_boards: bool = False
    # Cross-company job search: the source of hiring companies.
    search_sources: list[str] = Field(default_factory=lambda: ["mycareersfuture", "workable"])
    search_queries: list[str] = Field(
        default_factory=lambda: ["product manager", "head of product", "product director",
                                 "product lead", "product owner", "vp product"]
    )
    # Employers whose name contains one of these (whole word) are treated as recruiters.
    agency_keywords: list[str] = Field(
        default_factory=lambda: ["recruitment", "recruiting", "recruiters", "staffing",
                                 "manpower", "personnel", "headhunting", "executive search",
                                 "talent solutions", "employment agency", "persol", "randstad",
                                 "adecco", "michael page", "hays", "robert walters",
                                 "kelly services", "manpowergroup", "experts plus"]
    )


class NewsCfg(BaseModel):
    feeds: list[str] = Field(default_factory=list)
    google_news_queries: list[str] = Field(default_factory=list)
    # WordPress sites searched back over the whole lookback (/wp-json/wp/v2/posts?search=).
    search_sites: list[str] = Field(default_factory=list)
    search_queries: list[str] = Field(
        default_factory=lambda: ["raises", "funding", "seed round", "series a", "series b"])


class ModelsCfg(BaseModel):
    small: str = ""
    balanced: str = ""


class PriceCfg(BaseModel):
    input: float
    output: float
    cached_input: float | None = None


class FoundersCfg(BaseModel):
    # Size bands (from enrich) whose companies are not searched for founders, whatever the
    # confidence of the estimate. Founders already found there are hidden in Results.
    skip_size_bands: list[str] = Field(default_factory=lambda: ["500+"])
    # Skip companies whose size is unknown (only companies known to be small are searched).
    require_known_size: bool = True
    # Tool calls the founder agent may make per company, including the final submit.
    max_tool_calls: int = 8


class WebSearchCfg(BaseModel):
    """OpenAI's built-in web search (billed per search; see tool_prices_usd_per_1k_calls).
    Results only point to pages: founder quotes still come from pages Scout fetches."""

    founders: bool = True        # founder agent may search when the site names nobody
    max_per_company: int = 2     # searches per company in the founder agent
    find_websites: bool = True   # enrich: last fallback when no website is found
    # Never searched or fetched: login-walled or social sites.
    blocked_domains: list[str] = Field(
        default_factory=lambda: ["linkedin.com", "facebook.com", "instagram.com", "x.com",
                                 "twitter.com", "tiktok.com", "glassdoor.com"]
    )


class LimitsCfg(BaseModel):
    max_usd_per_run: float = 5.0
    concurrency: int = 8
    per_host_rps: float = 1.0


class FetchCfg(BaseModel):
    js_hosts: list[str] = Field(default_factory=list)
    # Render a page with Playwright when its plain HTML has almost no text (built by JS).
    render_js_when_empty: bool = True


class SenderCfg(BaseModel):
    name: str = ""
    contact: str = ""


def config_path() -> Path:
    """config.yaml in the working folder, or $SCOUT_CONFIG, falling back to the example."""
    explicit = os.environ.get("SCOUT_CONFIG")
    if explicit:
        return Path(explicit)
    for name in ("config.yaml", "config.example.yaml"):
        if Path(name).exists():
            return Path(name)
    return Path("config.yaml")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SCOUT_",
        env_nested_delimiter="__",
        env_file=".env",
        extra="ignore",
    )

    markets: dict[str, MarketCfg] = Field(
        default_factory=lambda: {
            "SG": MarketCfg(locations=["Singapore"]),
            "AE": MarketCfg(locations=["Dubai", "Abu Dhabi", "United Arab Emirates"]),
        }
    )
    signals: SignalsCfg = Field(default_factory=SignalsCfg)
    stages: list[str] = Field(default_factory=lambda: ["pre-seed", "seed", "series-a", "series-b"])
    hiring: HiringCfg = Field(default_factory=HiringCfg)
    news: NewsCfg = Field(default_factory=NewsCfg)
    fx_to_usd: dict[str, float] = Field(default_factory=lambda: {"USD": 1.0})
    icp_weights: dict[str, float] = Field(
        default_factory=lambda: {
            "stage": 0.3, "size": 0.2, "recency": 0.2, "pm_roles": 0.2, "sector": 0.1
        }
    )
    # Sector keywords matched against company website text; empty = sector scores neutral.
    icp_sectors: list[str] = Field(default_factory=list)
    models: ModelsCfg = Field(default_factory=ModelsCfg)
    prices_usd_per_1m_tokens: dict[str, PriceCfg] = Field(default_factory=dict)
    tool_prices_usd_per_1k_calls: dict[str, float] = Field(default_factory=dict)
    founders: FoundersCfg = Field(default_factory=FoundersCfg)
    web_search: WebSearchCfg = Field(default_factory=WebSearchCfg)
    limits: LimitsCfg = Field(default_factory=LimitsCfg)
    fetch: FetchCfg = Field(default_factory=FetchCfg)
    sender: SenderCfg = Field(default_factory=SenderCfg)

    data_dir: Path = Path("data")

    # The only secret. Read from the environment or .env; never written anywhere.
    openai_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("OPENAI_API_KEY", "SCOUT_OPENAI_API_KEY")
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        yaml_source = YamlConfigSettingsSource(settings_cls, yaml_file=config_path())
        return (init_settings, env_settings, dotenv_settings, yaml_source)

    # Derived paths -------------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self.data_dir / "scout.db"

    @property
    def db_url(self) -> str:
        return f"sqlite:///{self.db_path}"

    def ensure_dirs(self) -> None:
        for sub in ("", "offers", "cache", "exports", "logs"):
            (self.data_dir / sub).mkdir(parents=True, exist_ok=True)

    def active_signals(self, requested: list[str]) -> list[str]:
        """The requested signals that config allows (signals.funding / signals.hiring)."""
        return [s for s in requested if getattr(self.signals, s, False) is True]

    def market_locations(self, markets: list[str] | None = None) -> dict[str, list[str]]:
        wanted = markets or list(self.markets)
        return {m: self.markets[m].locations for m in wanted if m in self.markets}


@lru_cache(maxsize=1)
def get_settings(**overrides: Any) -> Settings:
    return Settings(**overrides)
