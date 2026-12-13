"""Streamlit entry point: sidebar nav (Run, Results, Offer). Results is the landing page."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from scout.ui.state import boot

HERE = Path(__file__).parent

st.set_page_config(page_title="Scout", page_icon="🔭", layout="wide")
boot()

CSS = """
<style>
html, body, [class*="css"] { font-family: Inter, system-ui, -apple-system, sans-serif; }
.block-container { padding: 28px 32px 32px 32px; max-width: 100%; }
h1 { font-size: 24px !important; font-weight: 700 !important; padding-bottom: 0 !important; }
.scout-sub { color: #5B6270; font-size: 14px; margin: -6px 0 18px 0; }
.scout-muted { color: #5B6270; font-size: 13px; }
[class*="st-key-card"] { background: #FFFFFF; border: 1px solid #E2E5EA; border-radius: 10px; }
.stButton button, .stDownloadButton button, .stFormSubmitButton button { min-height: 44px; }
section[data-testid="stSidebar"] { min-width: 220px !important; max-width: 220px !important; }
.scout-brand { color: #FFFFFF; font-size: 20px; font-weight: 700; margin: 4px 0 0 4px; }
.scout-brand-sub { color: #9CA3AF; font-size: 13px; margin: 0 0 18px 4px; }
section[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"] { padding: 8px 10px; }
section[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"] span { color: #D1D5DB; }
section[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"][aria-current="page"] {
  background: #1F2937; }
section[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"][aria-current="page"] span {
  color: #FFFFFF; font-weight: 700; }
[class*="st-key-dnc_"] button { border: 1px solid #DC2626 !important; color: #DC2626 !important; }
.scout-dot { display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:8px; }
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)

pages = {
    "Run": st.Page(str(HERE / "pages" / "run.py"), title="Run", url_path="run"),
    "Results": st.Page(
        str(HERE / "pages" / "results.py"), title="Results", url_path="results", default=True
    ),
    "Offer": st.Page(str(HERE / "pages" / "offer.py"), title="Offer", url_path="offer"),
}
nav = st.navigation(list(pages.values()), position="hidden")

with st.sidebar:
    st.markdown(
        '<div class="scout-brand">Scout</div><div class="scout-brand-sub">Startup outreach</div>',
        unsafe_allow_html=True,
    )
    for page in pages.values():
        st.page_link(page, label=page.title)

nav.run()
