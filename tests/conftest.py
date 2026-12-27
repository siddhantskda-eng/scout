from __future__ import annotations

import json
from pathlib import Path

import pytest

from scout.db.session import migrate
from scout.settings import LimitsCfg, Settings

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture(autouse=True)
def _no_real_openai_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never see the developer's real key (env or .env): no accidental API spend."""
    monkeypatch.setenv("OPENAI_API_KEY", "")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=tmp_path / "data", limits=LimitsCfg(per_host_rps=100),
        openai_api_key=None,
    )
    settings.hiring.search_sources = []  # job-search tests switch sources on explicitly
    settings.fetch.render_js_when_empty = False  # no real browser in tests
    settings.signals.hiring = True  # job-search tests; funding-only tests switch it off
    return settings


@pytest.fixture
def engine(settings: Settings):
    settings.ensure_dirs()
    return migrate(settings.db_url)
