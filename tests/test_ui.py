"""Streamlit AppTest: pages load and read from the right services."""

from pathlib import Path

import pytest
import streamlit as st
from sqlmodel import Session
from streamlit.testing.v1 import AppTest

from scout.db.models import Company, JobPosting
from scout.settings import get_settings

APP = str(Path(__file__).parents[1] / "src" / "scout" / "ui" / "app.py")


@pytest.fixture
def ui_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    import scout.db.session as sess

    sess._engines.clear()
    st.cache_resource.clear()
    yield
    get_settings.cache_clear()
    sess._engines.clear()


def test_results_empty_state(ui_env) -> None:
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert at.title[0].value == "Results"
    assert "No results yet" in at.info[0].value


def test_results_shows_hiring_rows(ui_env) -> None:
    from scout.db.session import migrate

    engine = migrate()
    with Session(engine) as s:
        c = Company(name="Acme Pay", market="SG", careers_url="https://boards.greenhouse.io/acme")
        s.add(c)
        s.commit()
        s.add(JobPosting(company_id=c.id, source="greenhouse", external_id="1",
                         title="Product Manager", job_url="https://x/1", is_pm=True,
                         location="Singapore"))
        s.commit()
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    df = at.dataframe[0].value
    assert df["Company"].tolist() == ["Acme Pay"]
    assert df["Hiring"].tolist() == ["Product Manager"]
    assert df["Careers page"].tolist() == ["https://boards.greenhouse.io/acme"]


def test_run_and_offer_pages_load(ui_env) -> None:
    at = AppTest.from_file(APP, default_timeout=30)
    at.switch_page(str(Path(APP).parent / "pages" / "run.py")).run()
    assert not at.exception
    assert at.title[0].value == "Run a search"
    assert at.button[0].label == "Run"
    at.switch_page(str(Path(APP).parent / "pages" / "offer.py")).run()
    assert not at.exception
    assert at.title[0].value == "Your offer"


def test_offer_page_save_and_restore(ui_env) -> None:
    from scout.db.session import migrate
    from scout.drafting import offer as offer_mod

    at = AppTest.from_file(APP, default_timeout=30)
    at.switch_page(str(Path(APP).parent / "pages" / "offer.py")).run()
    assert not at.exception
    area = at.text_area(key="offer_text")
    assert area.label == "offer.md" and area.value.startswith("# My offer")
    area.input("# My offer\n\nPM hiring help.\n")
    next(b for b in at.button if b.label == "Save").click().run()
    assert not at.exception
    assert at.success[0].value == "Saved"
    engine = migrate()
    data = get_settings().data_dir
    assert (data / "offer.md").read_text() == "# My offer\n\nPM hiring help.\n"
    assert len(offer_mod.versions(engine)) == 2

    restore = next(b for b in at.button if b.label == "Restore")
    restore.click().run()
    assert not at.exception
    assert at.text_area(key="offer_text").value.startswith("# My offer\n\n## Who I help")


def test_run_page_resume_budget_and_cost(ui_env) -> None:
    from scout.db.models import LLMCall, Run, RunStage
    from scout.db.session import migrate

    engine = migrate()
    with Session(engine) as s:
        s.add(Company(id=7, name="Acme Pay"))
        s.add(Run(id=1, status="interrupted", cost_usd=0.1234, input_tokens=900,
                  output_tokens=100, params_json='{"markets": ["SG"], "signals": ["hiring"]}'))
        s.commit()
        s.add(RunStage(run_id=1, stage="enrich", status="interrupted", done=3, total=9,
                       cost_usd=0.1234))
        s.add(LLMCall(run_id=1, stage="enrich", item_key="7", model="m", input_tokens=900,
                      output_tokens=100, cost_usd=0.1234))
        s.commit()
    at = AppTest.from_file(APP, default_timeout=30)
    at.switch_page(str(Path(APP).parent / "pages" / "run.py")).run()
    assert not at.exception
    assert "Resume" in [b.label for b in at.button]
    caption = " ".join(c.value for c in at.caption)
    assert "USD 0.12 of 5.00 budget" in caption and "1,000 tokens" in caption
    assert any("Interrupted at 3/9" in m.value for m in at.markdown)
    cost = at.dataframe[0].value
    assert cost["Company"].tolist() == ["Acme Pay"] and cost["Calls"].tolist() == [1]
