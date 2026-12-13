"""Process-wide UI bootstrapping: settings, logging, migrations, engine."""

from __future__ import annotations

import streamlit as st
from sqlalchemy.engine import Engine

from scout import pipeline
from scout.db.session import migrate
from scout.log import configure
from scout.settings import Settings, get_settings


@st.cache_resource
def _boot() -> Engine:
    settings = get_settings()
    settings.ensure_dirs()
    configure(settings.data_dir / "logs")
    engine = migrate()
    pipeline.mark_interrupted(engine)
    return engine


def boot() -> Engine:
    return _boot()


def engine() -> Engine:
    return _boot()


def settings() -> Settings:
    return get_settings()


def page_header(title: str, subtitle: str) -> None:
    st.title(title)
    st.markdown(f'<p class="scout-sub">{subtitle}</p>', unsafe_allow_html=True)
